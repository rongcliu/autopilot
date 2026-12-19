"""On-demand job-board searches for the Jobs tab. Results live only in the search view."""
import json
import re
import math
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import career_boards, company_boards, paths


BOARDS = {"linkedin": "LinkedIn", "indeed": "Indeed", "glassdoor": "Glassdoor", "zip_recruiter": "ZipRecruiter",
          "companies": "Company sites", "career_boards": "Career boards"}
JOBSPY_BOARDS = ["linkedin", "indeed", "glassdoor", "zip_recruiter"]
BOARD_GROUPS = {"all": list(BOARDS), "both": ["linkedin", "indeed"]}
BROWSER_ONLY = ["glassdoor", "zip_recruiter"]   # skipped in "all boards"; their lines offer a browser search
PER_BOARD = 25
RETRY_BACKOFF = 3
LINKEDIN_RESULTS = 10   # one page: the first page answers the search, the rest load in the background
LINKEDIN_MAX = 250      # postings per keyword, at most (25 pages)
LINKEDIN_PAGE_GAP = 8   # seconds between LinkedIn's later pages
LINKEDIN_PAGE_BACKOFF = (30, 60, 120, 120, 120)   # LinkedIn lets ~3 quick pages through, then 429s for a minute or two
LINKEDIN_FIRST_WAIT = 20    # seconds a new search waits for later pages before it answers
LINKEDIN_IDLE = 90      # a background load stops when nobody has asked for it this long
LINKEDIN_KEEP = 3600    # a LinkedIn search loaded to its last page answers the same search at once for an hour
LINKEDIN_GAP = 12
LINKEDIN_COOLDOWNS = (300, 900, 1800)
LINKEDIN_CACHE_SECONDS = 600
RATE_LIMIT = re.compile(r"\b429\b|rate.?limit", re.I)
BLOCKED = re.compile(r"\b(?:403|307|blocked)\b", re.I)
TRANSIENT = re.compile(r"timed? ?out|timeout|\b5\d\d\b", re.I)
LINKEDIN_PAUSED = "paused after LinkedIn limited searches"
_linkedin_lock = threading.Lock()
_linkedin_last = None
_linkedin_cache = {}
_cooldown_lock = threading.Lock()   # job pages share the pause without waiting for a search
_cache_lock = threading.Lock()      # a saved search is read without waiting for a search
_linkedin_until = _linkedin_step = 0
_harvests = {}          # LinkedIn search -> its later pages, loading in the background
_harvest_lock = threading.Lock()
_search_gen = 0         # each new search (not a "more" poll) stops the background loads of older searches
_recent = {}            # other boards' answers, reused by "more" polls so they don't search again
_recent_lock = threading.Lock()
# The user's signed-in LinkedIn search (set by the server: (term, hours, remote) -> (rows, trouble)); None: public only
signed_search = None
SIGNED_KEEP = 3600      # a signed-in search's postings are reused this long (saved searches warm up hourly)
_signed_cache = {}
_signed_lock = threading.Lock()
_signed_pool = ThreadPoolExecutor(2, thread_name_prefix="linkedin-signed")
MAX_TERMS = 3           # "finance intern, accounting intern" runs each search and merges the results
MAX_RADIUS = 100        # miles; LinkedIn goes no wider
LINKEDIN_RADII = (5, 10, 25, 50, 100)   # LinkedIn ignores other distances and searches the whole country
PLACES = paths.LOCAL / "places.json"    # where towns and ZIP codes are, so results can be kept within the radius
PLACE_API = "https://api.zippopotam.us/us/"
STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
          "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
          "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
          "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
          "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
          "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
          "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
          "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
          "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
          "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"}
STATE_NAMES = {name.lower(): abbr for abbr, name in STATES.items()}
_places = None
_places_lock = threading.Lock()
LOCATION_OK = re.compile(r"[A-Za-z0-9 ,.'-]{0,80}")
POSTED_HOURS = {"", "6", "24", "72", "168"}
# banks call internships "Summer Analyst" or "Summer Associate" programs
INTERN_TITLE = re.compile(r"\b(?:interns?|internships?|co[- ]?op|summer (?:analysts?|associates?))\b", re.I)
PART_TIME_TITLE = re.compile(r"\bpart[-\s]?time\b", re.I)
# "About the job": Indeed always sends the description; Glassdoor sends 25 in one extra request, so the search asks
# for them. LinkedIn would need one page load per job, so its description loads when the user opens it.
DESCRIBED_BOARDS = {"glassdoor"}
DESCRIPTIONS = paths.LOCAL / "job_descriptions.json"
DESCRIPTION_KEEP = 1500         # newest descriptions kept on disk (by board link and by company link)
DESCRIPTION_MAX = 20000         # characters of one description
_descriptions = None
_descriptions_lock = threading.Lock()


def posting_url(value):
    if not isinstance(value, str) or len(value) > 2000 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None:
            return value
    except ValueError:
        pass
    return ""


def hourly_range(row):
    """Return the available endpoints of a reported USD hourly range."""
    if row.get("interval") != "hourly" or row.get("currency") != "USD":
        return None
    if row.get("salary_source") in ("estimated", "description"):
        return None
    low, high = row.get("min_amount"), row.get("max_amount")
    amounts = [amount for amount in (low, high) if amount is not None]
    if not amounts or any(not math.isfinite(amount) or amount <= 0 for amount in amounts):
        return None
    if low is not None and high is not None and high < low:
        return None
    return low, high


def listing_for(row, mode, minimum, remote_only, earliest, why=None):
    """One result row as a listing, or None. why, a Counter, gets the reason a row was left out."""
    def drop(reason):
        if why is not None:
            why[reason] += 1
        return None
    url = posting_url(row.get("job_url")) or posting_url(row.get("job_url_direct"))
    direct = posting_url(row.get("job_url_direct"))   # the employer's own page: the fill starts there, skipping the board
    title = row.get("title")
    if not url or not title:
        return drop("no link")
    posted = str(row.get("date_posted") or "")
    if earliest and posted:
        try:
            if date.fromisoformat(posted[:10]) < earliest:
                return drop("too old")
        except ValueError:
            posted = ""
    location = row.get("location") or ""
    remote = bool(row.get("is_remote")) and not re.search(r"\bhybrid\b", title + " " + location, re.I)
    if remote_only and not remote:
        return drop("not remote")
    types = (row.get("job_type") or "").split(", ")
    internship = "internship" in types or bool(INTERN_TITLE.search(title))
    part_time = "parttime" in types or bool(PART_TIME_TITLE.search(title))
    if mode == "internships" and not internship:
        return drop("not an internship")
    pay = hourly_range(row)
    if mode == "gigs":
        if internship:
            return drop("internship")
        if not part_time:
            return drop("not part-time")
        if not pay:
            return drop("no hourly pay listed")
        if (pay[1] or pay[0]) < minimum:
            return drop(f"under ${minimum:g}/hr")
    pay_text = ""
    if pay:
        low, high = pay
        if low is None:
            pay_text = f"Up to ${high:,.2f}/hr"
        elif high is None:
            pay_text = f"From ${low:,.2f}/hr"
        elif high == low:
            pay_text = f"${low:,.2f}/hr"
        else:
            pay_text = f"${low:,.2f}–${high:,.2f}/hr"
    return {"url": url, "direct": direct if direct != url else "", "title": title, "company": row.get("company") or "",
            "location": location, "posted": posted, "board": BOARDS.get(row.get("site"), ""), "pay": pay_text,
            "top_rate": (pay[1] or pay[0]) if pay else None, "remote": remote,
            "employment": "Internship" if internship else "Part-time" if part_time else "",
            "_desc": clean_description(row.get("description"))}


def clean_description(text):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\r", "").strip())
    return text[:DESCRIPTION_MAX]


def _load_descriptions():
    global _descriptions
    if _descriptions is None:
        try:
            data = json.loads(DESCRIPTIONS.read_text(encoding="utf-8"))
            _descriptions = {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("text"), str)} \
                if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _descriptions = {}
    return _descriptions


def remember_descriptions(found, links=None):
    """Keep descriptions (and LinkedIn's company apply links) by posting link, so a result opened later, or after
    a restart, shows its text and fills on the company's own site."""
    links = links or {}
    if not found and not links:
        return
    with _descriptions_lock:
        kept = _load_descriptions()
        now = time.time()
        for url in set(found) | set(links):
            entry = dict(kept.get(url) or {"text": ""}, at=now)
            if found.get(url):
                entry["text"] = found[url]
            if url in links:            # "" too: an Easy Apply job has no company link, so it is not asked again
                entry["direct"] = links[url]
            kept[url] = entry
        if len(kept) > DESCRIPTION_KEEP:
            for url in sorted(kept, key=lambda u: kept[u].get("at") or 0)[:len(kept) - DESCRIPTION_KEEP]:
                del kept[url]
        try:
            DESCRIPTIONS.parent.mkdir(parents=True, exist_ok=True)
            tmp = DESCRIPTIONS.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
            tmp.replace(DESCRIPTIONS)
        except OSError:
            pass


def _saved(url):
    with _descriptions_lock:
        return dict(_load_descriptions().get(url) or {})


LINKEDIN_JOB = re.compile(r"https?://(?:[a-z]+\.)?linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d+)")


def _reset_linkedin_state():
    global _linkedin_last, _linkedin_until, _linkedin_step
    with _harvest_lock:
        for harvest in _harvests.values():
            harvest.stop = True
        _harvests.clear()
    with _recent_lock:
        _recent.clear()
    with _signed_lock:
        _signed_cache.clear()
    with _linkedin_lock, _cooldown_lock, _cache_lock:
        _linkedin_cache.clear()
        _linkedin_last = None
        _linkedin_until = _linkedin_step = 0


def _linkedin_pause(limited=False, clean=False):
    """The pause message while LinkedIn is paused, else "". limited: LinkedIn just answered 429. A burst of 429s
    (a search and job pages at once) is one limit: only a 429 after the pause ended makes the next pause longer."""
    global _linkedin_until, _linkedin_step
    with _cooldown_lock:
        now = time.monotonic()
        if limited and now >= _linkedin_until:
            _linkedin_until = now + LINKEDIN_COOLDOWNS[_linkedin_step]
            _linkedin_step = min(_linkedin_step + 1, len(LINKEDIN_COOLDOWNS) - 1)
        if now < _linkedin_until:
            minutes = math.ceil((_linkedin_until - now) / 60)
            return f"{LINKEDIN_PAUSED}; try again in {minutes} min"
        if clean:
            _linkedin_step = 0
        return ""


def _failed_search(sites, message):
    import pandas as pd
    frame = pd.DataFrame()
    frame.attrs["errors"] = {site: message for site in sites}
    return frame


def _transient(error):
    """A failure worth one more try: a timeout or a server error, never a block or a rate limit."""
    error = str(error or "")
    return bool(TRANSIENT.search(error)) and not (BLOCKED.search(error) or RATE_LIMIT.search(error))


def _substantive(warnings):
    """The warnings that make a board's result partial. Not "job_type isn't supported, ignoring it" (the title check
    sorts that out) nor a missed description ("job details: ..."), which only leaves "About the job" empty."""
    items = warnings if isinstance(warnings, (list, tuple)) else [warnings] if warnings else []
    return [w for w in items if "ignoring it" not in str(w) and not str(w).startswith("job details")]


def _records(frame):
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def _dedupe_rows(rows):
    """Each board's posting once, by its link (the board's, else the employer's), keeping the copy with a title
    when the first copy lacks one. Rows with no link at all stay: they are counted and left out later."""
    kept, at = [], {}
    for row in rows:
        link = posting_url(row.get("job_url")) or posting_url(row.get("job_url_direct"))
        key = (row.get("site") or "", link)
        if not link:
            kept.append(row)
        elif key not in at:
            at[key] = len(kept)
            kept.append(row)
        elif not kept[at[key]].get("title") and row.get("title"):
            kept[at[key]] = row
    return kept


def _has_rows(frame, site):
    return not frame.empty and "site" in frame and bool((frame["site"] == site).any())


def _merge_retry(first, second, retried):
    """Both tries of one search as one frame: each posting once, and the retry's word on the boards it asked again.
    A board that failed again keeps the rows its first try sent, marked partial."""
    import pandas as pd
    frame = pd.DataFrame(_dedupe_rows(_records(first) + _records(second)))
    errors = {s: v for s, v in first.attrs.get("errors", {}).items() if s not in retried}
    as_list = lambda v: list(v) if isinstance(v, (list, tuple)) else [v] if v else []
    warnings = {s: as_list(v) for s, v in first.attrs.get("warnings", {}).items() if s not in retried}
    for site in retried:
        warnings[site] = as_list(second.attrs.get("warnings", {}).get(site))
        again = second.attrs.get("errors", {}).get(site)
        if not again:
            continue
        if _has_rows(frame, site):
            warnings[site].append(f"retry failed: {again}")
        else:
            errors[site] = again
    frame.attrs = {"errors": errors, "warnings": {s: w for s, w in warnings.items() if w}}
    return frame


def _copy_frame(frame):
    copy = frame.copy()
    copy.attrs = deepcopy(frame.attrs)
    return copy


def _linkedin_cached(key):
    """A copy of the same LinkedIn search from the last ten minutes, or None."""
    with _cache_lock:
        now = time.monotonic()
        for old, (expires, _) in list(_linkedin_cache.items()):
            if expires <= now:
                del _linkedin_cache[old]
        if key not in _linkedin_cache:
            return None
        frame = _copy_frame(_linkedin_cache[key][1])
        frame.attrs["saved"] = True          # not kept again: a saved search expires ten minutes after LinkedIn sent it
        return frame


def _linkedin_remember(key, frame):
    """Keep a finished LinkedIn search (both tries merged) for ten minutes, when it is whole: no error, no rate
    limit, no partial warning. A whole answer also ends the pause's escalation."""
    error = frame.attrs.get("errors", {}).get("linkedin")
    warnings = _substantive(frame.attrs.get("warnings", {}).get("linkedin"))
    if error or warnings or frame.attrs.get("saved"):
        return
    _linkedin_pause(clean=True)
    with _cache_lock:
        _linkedin_cache[key] = (time.monotonic() + LINKEDIN_CACHE_SECONDS, _copy_frame(frame))


def _linkedin_search(key, scrape):
    """One LinkedIn search: saved copy first (it costs LinkedIn nothing, so it shows even during a pause and never
    waits for another search), else one at a time, LINKEDIN_GAP seconds apart, unless LinkedIn is paused."""
    global _linkedin_last
    saved = _linkedin_cached(key)
    if saved is not None:
        return saved
    with _linkedin_lock:
        saved = _linkedin_cached(key)      # the search this one waited for may have been the same one
        if saved is not None:
            return saved
        pause = _linkedin_pause()
        if pause:
            return _failed_search(["linkedin"], pause)
        now = time.monotonic()
        if _linkedin_last is not None:
            wait = _linkedin_last + LINKEDIN_GAP - now
            if wait > 0:
                time.sleep(wait)
                pause = _linkedin_pause()   # a job page may have started a pause
                if pause:
                    return _failed_search(["linkedin"], pause)
        frame = scrape(["linkedin"])
        _linkedin_last = time.monotonic()
        error = frame.attrs.get("errors", {}).get("linkedin")
        warnings = frame.attrs.get("warnings", {}).get("linkedin")
        if RATE_LIMIT.search(f"{error} {warnings}"):
            pause = _linkedin_pause(limited=True)
            if error or frame.empty:
                frame = _copy_frame(frame)
                frame.attrs.setdefault("errors", {})["linkedin"] = pause
        return frame


def _linkedin_job(job_id):
    """LinkedIn's public page of one job: (description, the company's own apply link, trouble). The page hides
    the company link from people who are not signed in, but it is in the page's code (id="applyUrl").
    Easy Apply jobs have none: they can only be applied to on LinkedIn."""
    from bs4 import BeautifulSoup
    from jobspy.model import DescriptionFormat
    from jobspy.util import description_fields
    response = _linkedin_get(job_id)
    if response.status_code != 200:
        return "", "", [f"status {response.status_code}"]
    if not urlsplit(response.url).path.startswith("/jobs/view/"):
        return "", "", ["redirected"]
    soup = BeautifulSoup(response.text, "html.parser")
    text = ""
    markup = soup.find("div", class_="show-more-less-html__markup")
    if markup:
        markup.attrs.clear()
        text = clean_description(description_fields(markup.prettify(formatter="html"), DescriptionFormat.MARKDOWN)["description"])
    code = soup.find("code", id="applyUrl")
    # a whole-page search skips .../safety/go/ links: a description can link to anything that way
    direct = apply_link_in(code.decode_contents() if code else "") or apply_link_in(response.text, redirects=False)
    return text, direct, []


# Where LinkedIn's page code names the company's own apply page: the older public page's hidden <code id="applyUrl">
# (a .../jobs/view/externalApply/...?url= link), the "Apply on company website" link (.../safety/go/?url=) and the
# newer page's data ("offsiteApplyUrl":"https://...")
APPLY_IN_CODE = (re.compile(r"/(?:jobs/view/externalApply/\d+|safety/go)/?\?(?:[^\"'<>\s]*?&(?:amp;)?)?url=([^\"'&<>\s]+)"),
                 re.compile(r"(?:offsiteApplyUrl|companyApplyUrl)\\*\"\s*:\s*\\*\"(https?:.*?)\\*\""))


def apply_link_in(html, redirects=True):
    """The company's own application page named in LinkedIn's page code, or ''."""
    for i, pattern in enumerate(APPLY_IN_CODE):
        for found in pattern.finditer(str(html or "")):
            if not redirects and "/safety/go" in found.group(0):
                continue
            link = found.group(1)
            link = urllib.parse.unquote(link) if i == 0 else link.replace("\\u0026", "&").replace("\\/", "/")
            link = posting_url(link.replace("&amp;", "&"))
            if link and not (urlsplit(link).hostname or "").lower().endswith("linkedin.com"):
                return link
    return ""


def _indeed_same(title, company, location=""):
    """Indeed's rows for the same job (same title, same company, same town when both say), best first."""
    want_title, want_company = _norm(title), company_key(company)
    if not want_title or not want_company:
        return []
    from jobspy import scrape_jobs
    city = _norm(str(location or "").split(",")[0])
    frame = scrape_jobs(site_name=["indeed"], search_term=f"{title} {company}", location=location or None,
                        results_wanted=20, country_indeed="USA", verbose=0)
    same = []
    for row in frame.astype(object).where(frame.notna(), None).to_dict("records"):
        if not same_company(company_key(row.get("company")), want_company) or _norm(row.get("title")) != want_title:
            continue
        there = _norm(str(row.get("location") or "").split(",")[0])
        if city and there and there != city:
            continue
        same.append(row)
    return same


def _company_link(row):
    direct = posting_url(row.get("job_url_direct"))
    host = (urlsplit(direct).hostname or "").lower()
    return "" if not direct or "indeed." in host or host.endswith("linkedin.com") else direct


def elsewhere_link(title, company, location=""):
    """The company's own application page for a LinkedIn job, found through Indeed: LinkedIn shows the company link
    only to signed-in members, and Indeed's results carry it. '' when Indeed does not list the same job."""
    for row in _indeed_same(title, company, location):
        if _company_link(row):
            return _company_link(row)
    return ""


def elsewhere_text(title, company, location=""):
    """(description, company link) of the same job on Indeed, for when LinkedIn limits its own page."""
    for row in _indeed_same(title, company, location):
        text = clean_description(row.get("description"))
        if text:
            return text, _company_link(row)
    return "", ""


def _linkedin_get(job_id):
    """LinkedIn's public page of one job, as a signed-out visitor sees it."""
    if _linkedin_pause():
        return SimpleNamespace(status_code=429)
    from jobspy.linkedin.constant import headers
    from jobspy.model import ScraperInput
    from jobspy.util import RequestsRotating, create_session
    session = create_session(RequestsRotating(None, clear_cookies=True), ScraperInput(site_name=["linkedin"]), headers)
    try:
        response = session.get(f"https://www.linkedin.com/jobs/view/{job_id}", timeout=15)
    except Exception as e:
        if not RATE_LIMIT.search(str(e)):
            raise
        response = SimpleNamespace(status_code=429)
    if response.status_code == 429:
        _linkedin_pause(limited=True)
    return response


def heading_facts(facts, heading):
    """Fills missing title, company and place from a LinkedIn page title such as
    'DC Fabricators hiring Intern in Florence, NJ | LinkedIn'."""
    named = re.match(r"(.+?) hiring (.+?)(?: in (.+?))? \| LinkedIn", str(heading or "").strip())
    if named:
        facts["company"] = facts.get("company") or named.group(1)
        facts["title"] = facts.get("title") or named.group(2)
        facts["location"] = facts.get("location") or (named.group(3) or "")
    return facts


def linkedin_job_facts(url):
    """Title, company and place of a LinkedIn job from its public page (each '' when unknown): for finding the
    same job on Indeed when LinkedIn walls off its own page."""
    from bs4 import BeautifulSoup
    facts = {"title": "", "company": "", "location": ""}
    job = LINKEDIN_JOB.match(str(url or ""))
    if not job:
        return facts
    response = _linkedin_get(job.group(1))
    if response.status_code != 200:
        return facts
    soup = BeautifulSoup(response.text, "html.parser")

    def pick(*selectors):
        for selector in selectors:
            found = soup.select_one(selector)
            if found and found.get_text(strip=True):
                return re.sub(r"\s+", " ", found.get_text(" ", strip=True))[:200]
        return ""
    facts = {"title": pick("h1.top-card-layout__title", ".topcard__title", "h1"),
             "company": pick("a.topcard__org-name-link", ".topcard__org-name-link", ".topcard__flavor a"),
             "location": pick(".topcard__flavor--bullet")}
    return heading_facts(facts, soup.title.get_text(strip=True) if soup.title else "")


def linkedin_apply_link(url):
    """The company's own application page for a LinkedIn job link ('' when unknown or Easy Apply)."""
    job = LINKEDIN_JOB.match(str(url or ""))
    if not job:
        return ""
    plain = f"https://www.linkedin.com/jobs/view/{job.group(1)}"
    for key in (url, plain, plain + "/"):
        saved = _saved(key)
        if "direct" in saved:
            return saved["direct"]
    try:
        text, direct, _ = _linkedin_job(job.group(1))
    except Exception:
        return ""
    if text or direct:
        remember_descriptions({plain: text, **({direct: text} if direct else {})} if text else {}, {plain: direct})
    return direct


def _linkedin_about(url, job_id, saved, body):
    """A LinkedIn job's "About the job": the public page; when LinkedIn limits it (or leaves the text out), the
    same job's copy on Indeed. No retries around LinkedIn's limit."""
    try:
        text, direct, trouble = _linkedin_job(job_id)
    except Exception:
        text, direct, trouble = "", "", ["error"]
    limited = any("429" in str(t) for t in trouble)
    if text or direct:
        remember_descriptions({url: text, **({direct: text} if direct else {})} if text else {}, {url: direct})
    if text:
        return {"text": text, "direct": direct}
    try:
        i_text, i_direct = elsewhere_text(body.get("title"), body.get("company"), body.get("location") or "")
    except Exception:
        i_text, i_direct = "", ""
    if i_text:
        direct = direct or i_direct
        remember_descriptions({url: i_text}, {url: direct} if direct else None)
        return {"text": i_text, "direct": direct, "source": "Indeed"}
    if saved.get("text"):
        return {"text": saved["text"], "direct": direct or saved.get("direct", "")}
    if limited:
        return {"text": "", "direct": direct, "note": "LinkedIn is limiting requests from this computer, and Indeed doesn't list this "
                "job. Try again in a few minutes, or use Open posting."}
    return {"text": "", "direct": direct, "note": "LinkedIn did not send this job's description. Use Open posting to read it there."}


def saved_descriptions(body):
    """The saved descriptions and company links of many results at once (no new requests)."""
    urls = body.get("urls")
    if not isinstance(urls, list):
        return 400, {"error": "bad request"}
    with _descriptions_lock:
        kept = _load_descriptions()
        mine = {u: kept[u] for u in urls[:300] if isinstance(u, str) and u in kept}
    return 200, {"texts": {u: e["text"] for u, e in mine.items() if e.get("text")},
                 "links": {u: e["direct"] for u, e in mine.items() if e.get("direct")}}


def description(body):
    """The "About the job" text of one search result: saved from the search, or read from LinkedIn now.
    A LinkedIn result also gets the company's own apply link, so Open posting and Fill skip LinkedIn's sign-in."""
    url = posting_url(body.get("url"))
    if not url:
        return 400, {"error": "Choose a search result."}
    saved = _saved(url)
    job = LINKEDIN_JOB.match(url)
    if saved.get("text") and (not job or "direct" in saved or _linkedin_pause()):
        return 200, {"text": saved["text"], "direct": saved.get("direct", "")}
    if job:
        return 200, _linkedin_about(url, job.group(1), saved, body)
    if career_boards.is_board_link(url):            # a career board posting not read during the search
        text, direct = career_boards.details(url, urlsplit(url).hostname)
        if text or direct:
            remember_descriptions({url: text} if text else {}, {url: direct} if direct else None)
            return 200, {"text": text, "direct": direct}
        return 200, {"text": "", "note": "The career board did not send this job's description. Use Open posting to read it there."}
    text = company_boards.greenhouse_text(url)       # Greenhouse leaves descriptions out of its lists: read it now
    if text:
        remember_descriptions({url: text})
        return 200, {"text": text, "direct": ""}
    if text is not None:
        return 200, {"text": "", "note": "The company's site did not send this job's description. Use Open posting to read it there."}
    return 200, {"text": "", "note": "The job board did not include a description for this one. Search again to refresh it, or use Open posting."}


def _geo(path):
    """A US ZIP code ("07990") or town ("nj/fairview"): its middle, name and state, or None when unknown.
    Answers are kept, so each place is looked up once."""
    global _places
    with _places_lock:
        if _places is None:
            try:
                _places = json.loads(PLACES.read_text(encoding="utf-8"))
                if not isinstance(_places, dict):
                    _places = {}
            except (OSError, ValueError):
                _places = {}
        if path in _places:
            return _places[path]
    try:
        req = urllib.request.Request(PLACE_API + urllib.parse.quote(path), headers={"User-Agent": "Apply desktop"})
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
        spots = [(float(p["latitude"]), float(p["longitude"])) for p in data.get("places") or []]
        found = {"lat": sum(a for a, _ in spots) / len(spots), "lon": sum(b for _, b in spots) / len(spots),
                 "city": data.get("place name") or (data.get("places") or [{}])[0].get("place name") or "",
                 "state": data.get("state abbreviation") or (data.get("places") or [{}])[0].get("state abbreviation") or ""} \
            if spots else None
    except urllib.error.HTTPError as e:
        found = None
        if e.code != 404:
            return None        # a hiccup: try again next time
    except Exception:
        return None
    with _places_lock:
        _places[path] = found
        try:
            PLACES.parent.mkdir(parents=True, exist_ok=True)
            PLACES.write_text(json.dumps(_places), encoding="utf-8")
        except OSError:
            pass
    return found


def place_key(text):
    """'07990' -> '07990'; 'Eastport, NJ' or 'Miami, Florida, USA' -> 'nj/eastport'; else None."""
    text = str(text or "").strip()
    zip_code = re.fullmatch(r"(\d{5})(?:-\d{4})?", text)
    if zip_code:
        return zip_code.group(1)
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) < 2:
        return None
    state = parts[1].upper() if parts[1].upper() in STATES else STATE_NAMES.get(parts[1].lower())
    city = re.sub(r"\s+", " ", parts[0]).lower()
    return f"{state.lower()}/{city}" if state and re.fullmatch(r"[a-z .'-]{2,40}", city) else None


def miles(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def too_far(listings, center, radius):
    """The listings whose town is known to lie outside the radius (a little slack: a town's middle is not its edge).
    Remote jobs and towns that can't be looked up stay."""
    keys = {id(l): place_key(l["location"]) for l in listings if not l["remote"]}
    wanted = list(dict.fromkeys(k for k in keys.values() if k))[:120]
    with ThreadPoolExecutor(8) as pool:
        where = dict(zip(wanted, pool.map(_geo, wanted)))
    limit = radius + max(5, radius * 0.15)
    return [l for l in listings if where.get(keys.get(id(l))) and miles(center, where[keys[id(l)]]) > limit]


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower().replace("&", " and ")).strip()


COMPANY_FILLER = re.compile(r"\b(?:the|inc|incorporated|llc|llp|lp|ltd|limited|corp|corporation|co|company|group|plc|"
                            r"holdings?|us|usa|u s|n a|na|services|america|americas)\b")


def company_key(name):
    """'The Port Authority of NY and NJ (PANYNJ)' and 'Legend Biotech US' match their shorter names."""
    name = re.sub(r"\([^)]*\)", " ", str(name or "")).split(" - ")[0]
    return re.sub(r"\s+", " ", COMPANY_FILLER.sub(" ", _norm(name))).strip()


def same_job_key(listing):
    """Title and city, loosely: the same posting listed on two boards has the same key (companies compared apart)."""
    city = str(listing["location"] or "").split(",")[0]
    return _norm(listing["title"]), _norm(city)


def same_company(a, b):
    """One name is the other, or starts it: 'schindler' and 'schindler elevator'."""
    return a == b or (a and b and (a.startswith(b + " ") or b.startswith(a + " ")))


# Words that do not say what the job is about: a title without them still matches.
FILLER_WORDS = {"intern", "interns", "internship", "internships", "co", "op", "coop", "part", "time", "parttime",
                "job", "jobs", "role", "roles", "position", "and", "or", "the", "of", "in", "for", "a", "an", "to",
                "summer", "fall", "spring", "winter", "entry", "level", "student", "undergraduate", "remote"}
# A finance or accounting search also counts the titles of that field ("Treasury Intern", "Summer Analyst").
RELATED = {
    "financ": r"financ|fp ?a\b|treasur|invest|bank|capital|credit|equit|valuat|wealth|fund\b|asset|portfolio|"
              r"account|corporate develop|summer analyst|m ?a\b|economic|risk|loan|lend|underwrit|controll|budget|"
              r"trad(?:e|er|ers|ing)\b",
    "account": r"account|audit|tax\b|payable|receivable|payroll|revenue|reporting|bookkeep|controller|assurance",
}


# "Account Executive" sells: the word "account" alone is not accounting
SALES_ACCOUNT = re.compile(r"\baccounts? (?:executive|manager|management|director|lead|specialist|representative|rep|"
                           r"coordinator|development|strategist)\b|\b(?:national|key|strategic|major) accounts?\b")
# titles of other fields: a field's related words ("Summer Analyst") don't make "Software Engineering Summer Analyst"
# a finance job (its own words still count: "Finance Systems Engineer")
OFF_FIELD = re.compile(r"\b(?:software|engineer|engineering|developer|devops|data scien\w*|machine learning|ai|"
                       r"technology|marketing|designer|design|legal|counsel|recruit\w*|human resources|nurse|clinical|scientist)\b")
# word families a six-letter stem misses
FAMILIES = {"trade": "trad", "trades": "trad", "trader": "trad", "traders": "trad", "trading": "trad",
            "quant": "quant", "quants": "quant", "quantitative": "quant"}


def term_words(term):
    return [w for w in _norm(term.replace("&", "")).split() if w not in FILLER_WORDS]


def match_level(title, terms):
    """2: the title has every keyword of one search (or a word of its field), 1: some of them, 0: none."""
    text = SALES_ACCOUNT.sub("client", " ".join(_norm(title.replace("&", "")).split()))
    words = text.split()
    other_field = bool(OFF_FIELD.search(text))
    best = 0
    for term in terms:
        wanted = term_words(term)
        if not wanted:
            return 2
        hits = 0
        for word in wanted:
            stem = FAMILIES.get(word, word[:6])
            related = None if other_field else next(
                (pattern for key, pattern in RELATED.items() if stem.startswith(key) or key.startswith(stem) and len(stem) >= 5), None)
            if any(FAMILIES.get(w, w).startswith(stem) if len(word) > 4 or word in FAMILIES else w == word for w in words) or (
                    related and re.search(r"\b(?:" + related + ")", text)):
                hits += 1
        best = max(best, 2 if hits == len(wanted) else 1 if hits else 0)
    return best


class _Harvest:
    """A LinkedIn search's pages after the first: rows so far, where to go on, and whether it is still loading."""
    def __init__(self, first_rows):
        self.rows, self.next, self.complete, self.running, self.trouble = [], LINKEDIN_RESULTS, False, False, ""
        self.first = list(first_rows)
        self.links = {posting_url(r.get("job_url")) for r in first_rows}
        self.seen, self.gen, self.stop, self.scrape = time.monotonic(), _search_gen, False, None
        self.warm, self.done_at = False, None     # warm: a saved search loading ahead, for nobody yet
        self.cond = threading.Condition()

    def wanted(self):
        return not self.stop and (self.warm or self.gen == _search_gen) and time.monotonic() - self.seen < LINKEDIN_IDLE


def _someone_waiting(harvest):
    """Another load that the user is watching right now: a warm-up gives it LinkedIn's few pages first."""
    with _harvest_lock:
        return harvest.warm and any(h.running and not h.warm and h is not harvest for h in _harvests.values())


def _harvest_wait(harvest, seconds):
    """Sleep up to seconds, waking early when the load is no longer wanted. False: stop."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not harvest.wanted():
            return False
        time.sleep(min(1.0, max(0.0, end - time.monotonic())))
    return harvest.wanted()


def _harvest_run(harvest):
    """Load LinkedIn's later pages one at a time, LINKEDIN_PAGE_GAP apart; a 429 is waited out (longer each time)
    before giving up. Stops at the end of the results, at LINKEDIN_MAX, or when nobody asks for it any more."""
    global _linkedin_last
    limited = retried = 0
    try:
        while harvest.next < LINKEDIN_MAX and harvest.wanted():
            if _someone_waiting(harvest):
                time.sleep(1)
                continue
            with _linkedin_lock:
                pause = _linkedin_pause()
                if pause:
                    harvest.trouble = pause
                    break
                if _linkedin_last is not None:
                    wait = _linkedin_last + LINKEDIN_PAGE_GAP - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                frame = harvest.scrape(["linkedin"], harvest.next)
                _linkedin_last = time.monotonic()
            error = frame.attrs.get("errors", {}).get("linkedin")
            warnings = frame.attrs.get("warnings", {}).get("linkedin")
            rows = [r for r in _records(frame) if (r.get("site") or "linkedin") == "linkedin"]
            if not rows and RATE_LIMIT.search(f"{error} {warnings}"):
                if limited >= len(LINKEDIN_PAGE_BACKOFF):
                    harvest.trouble = f"LinkedIn limited page {harvest.next // LINKEDIN_RESULTS + 1}"
                    break
                if not _harvest_wait(harvest, LINKEDIN_PAGE_BACKOFF[limited]):
                    break
                limited += 1
                continue
            if not rows and error:
                if _transient(error) and not retried:
                    retried = 1
                    if not _harvest_wait(harvest, RETRY_BACKOFF):
                        break
                    continue
                harvest.trouble = str(error)
                break
            limited = retried = 0
            new = []
            for row in rows:
                link = posting_url(row.get("job_url"))
                if link and link not in harvest.links:
                    harvest.links.add(link)
                    new.append(row)
            with harvest.cond:
                harvest.rows += new
                harvest.next += LINKEDIN_RESULTS
                harvest.cond.notify_all()
            if not new or len(rows) < LINKEDIN_RESULTS - 2:     # a short page is the last one
                harvest.complete, harvest.done_at = True, time.monotonic()
                break
        else:
            if harvest.next >= LINKEDIN_MAX:
                harvest.complete, harvest.done_at = True, time.monotonic()
    except Exception as e:
        harvest.trouble = str(e) or type(e).__name__
    finally:
        with harvest.cond:
            harvest.running = False
            harvest.cond.notify_all()


def _linkedin_ready(key):
    """A LinkedIn search loaded to its last page within the hour, as one frame, else None."""
    with _harvest_lock:
        harvest = _harvests.get(key)
        if not harvest or not harvest.complete or time.monotonic() - harvest.done_at > LINKEDIN_KEEP:
            return None
        harvest.seen = time.monotonic()
        if not harvest.warm:
            harvest.gen = _search_gen
        rows = harvest.first + harvest.rows
    import pandas as pd
    frame = pd.DataFrame(_dedupe_rows(rows))
    frame.attrs = {"saved": True}
    return frame


def _linkedin_more(key, scrape, first, wait, warm=False):
    """The first page (frame) with the later pages loaded so far, and whether more are still loading. A first page
    with fewer than a full page of rows, or with any trouble, has no later pages."""
    rows = [r for r in _records(first) if r.get("site") == "linkedin"]
    if (len(rows) < LINKEDIN_RESULTS - 2 or first.attrs.get("errors", {}).get("linkedin")
            or _substantive(first.attrs.get("warnings", {}).get("linkedin"))):
        return first, False
    with _harvest_lock:
        now = time.monotonic()
        for old, h in list(_harvests.items()):
            if not h.running and (now - h.done_at > LINKEDIN_KEEP if h.complete else now - h.seen > LINKEDIN_CACHE_SECONDS):
                del _harvests[old]
        harvest = _harvests.get(key)
        if harvest is None:
            harvest = _harvests[key] = _Harvest(rows)
            harvest.warm = warm
        elif not warm:
            harvest.warm = False        # The user is looking at it now
        harvest.seen, harvest.gen = now, _search_gen
        harvest.scrape = scrape
        if not harvest.running and not harvest.complete and harvest.next < LINKEDIN_MAX:
            harvest.running, harvest.trouble, harvest.stop = True, "", False
            threading.Thread(target=_harvest_run, args=(harvest,), daemon=True, name="linkedin-pages").start()
    with harvest.cond:
        harvest.cond.wait_for(lambda: not harvest.running, timeout=wait)
        later, running, trouble = list(harvest.rows), harvest.running, harvest.trouble
    if not later and not trouble:
        return first, running
    import pandas as pd
    frame = pd.DataFrame(_dedupe_rows(_records(first) + later))
    frame.attrs = deepcopy(first.attrs)
    if trouble and not running:
        frame.attrs.setdefault("warnings", {}).setdefault("linkedin", [])
        frame.attrs["warnings"]["linkedin"] = list(frame.attrs["warnings"]["linkedin"]) + [f"later pages: {trouble}"]
    return frame, running


def _signed_rows(term, hours, remote, fetch=True):
    """(rows, trouble) from the user's signed-in LinkedIn search: saved for SIGNED_KEEP, else asked when fetch."""
    key = (term.lower(), hours, remote)
    with _signed_lock:
        saved = _signed_cache.get(key)
        if saved and time.monotonic() - saved[0] < SIGNED_KEEP:
            return saved[1], saved[2]
    if not fetch or signed_search is None:
        return [], ""
    try:
        rows, trouble = signed_search(term, hours, remote)
    except Exception as e:
        rows, trouble = [], str(e) or type(e).__name__
    if rows and not trouble:
        with _signed_lock:
            _signed_cache[key] = (time.monotonic(), rows, trouble)
    return rows, trouble


def _with_signed(frame, rows, trouble):
    """The public search's frame with the signed-in search's postings added (each posting once)."""
    if rows:
        import pandas as pd
        attrs = deepcopy(frame.attrs)
        frame = pd.DataFrame(_dedupe_rows(_records(frame) + [dict(r) for r in rows]))
        frame.attrs = attrs
    frame.attrs["signed"] = {"rows": len(rows), "trouble": trouble}
    return frame


def _recent_frame(key, make, reuse):
    """Another board's answer: the one from this search's first try when reuse (a "more" poll), else a new one."""
    with _recent_lock:
        now = time.monotonic()
        for old, (expires, _) in list(_recent.items()):
            if expires <= now:
                del _recent[old]
        if reuse and key in _recent:
            return _recent[key][1]
    value = make()
    with _recent_lock:
        _recent[key] = (time.monotonic() + LINKEDIN_CACHE_SECONDS, value)
    return value


def board_trouble(name, message):
    """A board's failure in plain words."""
    message = str(message or "")
    if message.startswith(LINKEDIN_PAUSED):
        return message
    if RATE_LIMIT.search(message):
        return f"{name} is limiting searches from this computer. Try it again in a few minutes."
    if BLOCKED.search(message):
        return f"{name} blocked the search."
    return f"{name} could not complete the search."


def board_status(message):
    """A board's failure, short, for its line under the search."""
    message = str(message or "")
    if message.startswith(LINKEDIN_PAUSED):
        return message
    if RATE_LIMIT.search(message):
        return "limiting searches from this computer; try again in a few minutes"
    if BLOCKED.search(message):
        return "blocked the search"
    return "could not complete the search"


def board_count(found, shown, why=None):
    """What one board sent and why postings were left out: "23 found, none shown: 15 not part-time, 8 no hourly pay
    listed", "2 shown of 23 found: 21 not part-time", or "4 shown"."""
    if not found:
        return "no postings"
    reasons = ", ".join(f"{n} {reason}" for reason, n in (why or Counter()).most_common() if n)
    reasons = f": {reasons}" if reasons else ""
    if shown:
        return f"{shown} shown" + (f" of {found} found{reasons}" if found > shown else "")
    return f"{found} found, none shown{reasons}"


def board_report(skipped, lines=()):
    """The per-board lines under a search, in the menu's order: boards left out first-hand (skipped) and searched ones."""
    report = [{"site": site, "board": BOARDS[site], "state": "skipped", "text": text, "notice": notice}
              for site, (text, notice) in skipped.items()] + list(lines)
    order = {site: i for i, site in enumerate(BOARD_GROUPS["all"])}
    return sorted(report, key=lambda line: order.get(line["site"], len(order)))


def search(body):
    mode = body.get("mode", "any")
    if mode not in ("internships", "gigs", "any"):
        return 400, {"error": "Choose a search type."}
    term = body.get("term", "")
    location = body.get("location", "")
    board = body.get("board", "all")
    if not isinstance(term, str) or len(term.strip()) > 150 or (mode != "gigs" and not term.strip()):
        return 400, {"error": "Enter a job title or keywords (up to 150 characters)."}
    if not isinstance(location, str) or not LOCATION_OK.fullmatch(location.strip()):
        return 400, {"error": "Enter the location as a city and state or a ZIP code (letters, numbers, spaces, commas, periods, hyphens)."}
    place = location.strip()
    if place and (re.fullmatch(r"[\d-]+", place) and not re.fullmatch(r"\d{5}(?:-\d{4})?", place)
                  or not re.fullmatch(r"[\d-]+", place) and len(re.findall(r"[A-Za-z]", place)) < 2):
        return 400, {"error": "Enter a city and state (like Eastport, NJ) or a 5-digit ZIP code."}
    if not isinstance(board, str) or (board not in BOARD_GROUPS and board not in BOARDS):
        return 400, {"error": "Choose a listed job board."}
    radius, hours = str(body.get("radius", "")).strip(), str(body.get("hours", ""))
    if radius and (not radius.isascii() or not radius.isdigit() or not 1 <= int(radius) <= MAX_RADIUS or not place):
        return 400, {"error": f"Enter a central location and a radius from 1 to {MAX_RADIUS} miles."}
    if hours not in POSTED_HOURS:
        return 400, {"error": "Choose a listed posting time."}
    remote = body.get("workplace", "any")
    if remote not in ("any", "remote"):
        return 400, {"error": "Choose a listed work setting."}
    minimum = 19.0
    if mode == "gigs":
        try:
            minimum = float(body.get("minimum", 19))
        except (TypeError, ValueError, OverflowError):
            minimum = 0
        if not math.isfinite(minimum) or minimum < 19:
            return 400, {"error": "Enter a minimum hourly rate of $19 or more."}
    more = body.get("more") is True      # a poll for the LinkedIn pages loaded since: other boards aren't asked again
    warm = body.get("warm") is True      # a saved search loading ahead in the background: other searches go on
    if not more and not warm:
        global _search_gen
        _search_gen += 1
    boards = BOARD_GROUPS.get(board, [board])
    notices, skipped = [], {}
    # ZipRecruiter and Glassdoor answer most automated searches with a Cloudflare challenge (403), so "all boards"
    # leaves them out and offers them in the browser; picked on their own, they're still tried.
    for site in BROWSER_ONLY:
        if board == "all" and site in boards:
            boards = [b for b in boards if b != site]
            skipped[site] = ("not searched (it blocks automated searches); search it in your browser", "")
    if mode == "gigs" and "companies" in boards:   # company sites list few part-time jobs with an hourly rate
        boards = [site for site in boards if site != "companies"]
        skipped["companies"] = ("not searched: they list internships, not part-time gigs", "")
        if not boards:
            return 200, {"listings": [], "notices": [], "unavailable": [], "report": board_report(skipped)}
    if hours == "6" and "glassdoor" in boards:
        notices.append("Glassdoor reports posting age in whole days. Choose 24 hours or longer to include it.")
        skipped["glassdoor"] = ("skipped: lists posting age in whole days (choose 24 hours or longer)", notices[-1])
        boards = [site for site in boards if site != "glassdoor"]
    if not boards:
        return 200, {"listings": [], "notices": notices, "unavailable": [], "report": board_report(skipped)}
    missing = []        # boards that can't be searched because the search library didn't load; company sites still are
    if any(site in JOBSPY_BOARDS for site in boards):
        try:
            from jobspy import scrape_jobs
        except ImportError:
            missing = [site for site in boards if site in JOBSPY_BOARDS]
            if len(missing) == len(boards):
                return 503, {"error": "The job-board search could not load. Install the packages in autopilot/requirements.txt.",
                             "notices": notices, "unavailable": missing, "report": board_report(skipped, (
                                 {"site": site, "board": BOARDS[site], "state": "trouble", "text": "The job-board search could not load"}
                                 for site in missing))}
    job_type = {"internships": "internship", "gigs": "parttime"}.get(mode)
    terms = list(dict.fromkeys(t.strip() for t in re.split(r"[,;]", term) if t.strip()))[:MAX_TERMS] or ["part time"]

    # LinkedIn searches apart: it needs a town (a bare ZIP code makes it search the whole country) and one of its
    # own distances. Boards that send descriptions cheaply search apart too (see DESCRIBED_BOARDS).
    distance = int(radius) if radius else 25
    # "NYC" or "Jersey City" alone: the usual town of that name
    home = place_key(place) or place_key(company_boards.HUBS.get(place.lower(), "")) if place else None
    center = _geo(home) if home else None
    place_state = home.split("/")[0].upper() if home and "/" in home else None
    spy = [b for b in boards if b in JOBSPY_BOARDS and b not in missing]
    groups = [g for g in ([b for b in spy if b == "linkedin"],
                          [b for b in spy if b != "linkedin" and b not in DESCRIBED_BOARDS],
                          [b for b in spy if b in DESCRIBED_BOARDS]) if g]

    def run(job):
        search_term, sites = job
        where, far = place or None, distance
        linkedin = sites == ["linkedin"]
        limit = LINKEDIN_RESULTS if linkedin else PER_BOARD
        if linkedin and place:
            if center and re.fullmatch(r"[\d-]+", place) and center.get("city") and center.get("state"):
                where = f"{center['city']}, {center['state']}"
            far = next(r for r in LINKEDIN_RADII if r >= distance)

        def scrape(group, offset=0):
            try:
                return scrape_jobs(site_name=group, search_term=search_term, location=where,
                                   job_type=job_type, distance=far,
                                   hours_old=int(hours) if hours else None, is_remote=remote == "remote",
                                   results_wanted=limit, country_indeed="USA", verbose=0,
                                   fetch_description=any(b in DESCRIBED_BOARDS for b in group),
                                   **({"offset": offset} if offset else {}))
            except Exception as e:
                return _failed_search(group, str(e) or type(e).__name__)

        key = (search_term, where, far, hours, remote, job_type, limit)

        def attempt(group):
            return _linkedin_search(key, scrape) if linkedin else scrape(group)

        def first_answer():
            frame = attempt(sites)
            retry = [site for site in sites if _transient(frame.attrs.get("errors", {}).get(site))]
            if retry:
                time.sleep(RETRY_BACKOFF)
                frame = _merge_retry(frame, attempt(retry), retry)
            return frame

        if not linkedin:
            return sites, _recent_frame(("board", tuple(sites)) + key, first_answer, more), False
        # the signed-in search runs beside the public one; a "more" poll only reuses what it found
        signed = _signed_pool.submit(_signed_rows, search_term, hours, remote == "remote", not more)
        ready = _linkedin_ready(key)
        if ready is not None:
            frame, loading = ready, False
        else:
            frame = first_answer()
            _linkedin_remember(key, frame)       # the finished answer, both tries merged
            frame, loading = _linkedin_more(key, scrape, frame, 0 if more or warm else LINKEDIN_FIRST_WAIT, warm)
        try:
            rows, trouble = signed.result(timeout=150)
        except Exception as e:
            rows, trouble = [], str(e) or type(e).__name__
        return sites, _with_signed(frame, rows, trouble), loading

    def wanted(job):
        """A company-site job the search asked for: its title matches, or a title naming no other field
        ("Summer Analyst 2028") sits in a matching department ("Investment Banking")."""
        title = job["title"]
        if mode == "internships" and not (INTERN_TITLE.search(title) or "intern" in (job.get("type") or "").lower()):
            return False
        if match_level(title, terms) == 2:
            return True
        return bool(job.get("dept")) and match_level(job["dept"], terms) == 2 and not OFF_FIELD.search(_norm(title))

    def companies():
        """Company career sites: matching jobs at offices within the radius (or remote)."""
        since = datetime.now(timezone.utc) - timedelta(hours=int(hours)) if hours else None
        found, listed, failed, slow = company_boards.matching_jobs(wanted, since)
        limit = distance + max(5, distance * 0.15)
        towns = list(dict.fromkeys(k for job in found for text, kind in company_boards.places(job) if kind == "us"
                                   for k in [place_key(text)] if k))[:150] if center else []
        with ThreadPoolExecutor(8) as pool:         # each town looked up once, side by side
            spots = dict(zip(towns, pool.map(_geo, towns)))

        def near(text):           # a town that can't be placed is not counted as near
            key = place_key(text)
            spot = (spots[key] if key in spots else _geo(key)) if key else None
            return bool(spot) and miles(center, spot) <= limit

        def in_state(text):       # the searched place couldn't be placed: offices in its state count as near
            return (place_key(text) or "").startswith(place_state.lower() + "/")
        test = near if center else in_state if place and place_state else None
        dropped = Counter()
        rows = company_boards.rows_for(found, test, center["state"] if center else place_state, remote == "remote",
                                       why=dropped, far=f"no office known within {distance} mi" if center else "outside the state")
        return rows, dropped, listed, failed, slow

    def careers():
        """Professional-body career boards (ACCA Careers and the like, profile/career_boards.json)."""
        since = datetime.now(timezone.utc) - timedelta(hours=int(hours)) if hours else None
        found, listed, failed, notes = career_boards.search(terms, place, center, distance, since)
        if mode == "internships":
            likely = [r for r in found if INTERN_TITLE.search(r["title"])]
        else:
            likely = [r for r in found if match_level(r["title"], terms) == 2] + \
                     [r for r in found if match_level(r["title"], terms) != 2]
        career_boards.add_details(likely)
        return found, listed, failed, notes

    company_rows, company_dropped, company_note = [], Counter(), None
    career_rows, errors_early = [], {}
    if place and not center and "companies" in boards:
        notices.append(f"Couldn't place {place} on the map, so Company sites show jobs anywhere in {STATES[place_state]}"
                       f" instead of within {distance} miles." if place_state else
                       f"Couldn't place {place} on the map, so the {distance}-mile radius wasn't applied to Company sites.")
    try:
        jobs = [(t, g) for t in terms for g in groups]
        with ThreadPoolExecutor(len(jobs) + 1) as pool:
            from_companies = pool.submit(_recent_frame, ("companies", tuple(terms), place, distance, hours, remote, mode),
                                         companies, more) if "companies" in boards else None
            from_careers = pool.submit(_recent_frame, ("career_boards", tuple(terms), place, distance, hours, mode),
                                       careers, more) if "career_boards" in boards else None
            answers = list(pool.map(run, jobs))
            if from_careers:
                try:
                    career_rows, listed, failed, notes = from_careers.result()
                    notices.extend(f"{n}, so it wasn't searched." for n in notes)
                    if not listed:
                        notices.append("No career boards are listed in profile/career_boards.json.")
                    elif len(failed) + len(notes) >= len(listed) and failed:
                        errors_early["career_boards"] = "could not read the career boards"
                except Exception:
                    errors_early["career_boards"] = "could not read the career boards"
            searched = [(sites, frame) for sites, frame, _ in answers]
            loading = any(more_coming for _, _, more_coming in answers)
            if from_companies:
                try:
                    company_rows, company_dropped, listed, failed, slow = from_companies.result()
                    if not listed:
                        company_note = "No companies are listed in profile/companies.json."
                    elif len(failed) + len(slow) == listed:
                        company_note = "failed"
                    else:
                        if failed:
                            notices.append(f"{len(failed)} of {listed} company sites didn't answer ({', '.join(failed[:3])}"
                                           f"{', …' if len(failed) > 3 else ''}).")
                        if slow:
                            notices.append(f"Skipped {len(slow)} slow company site{'s' if len(slow) != 1 else ''} "
                                           f"({', '.join(slow[:3])}{', …' if len(slow) > 3 else ''}). Search again in a "
                                           f"minute to include {'them' if len(slow) != 1 else 'it'}.")
                except Exception:
                    company_note = "failed"
    except Exception:
        report = board_report(skipped, ({"site": site, "board": BOARDS[site], "state": "trouble",
                                         "text": "could not complete the search"} for site in boards))
        return 502, {"error": "The job-board search could not complete. Try again or choose another board.",
                     "report": report, "notices": notices, "unavailable": list(boards)}
    frames = [frame for _, frame in searched]
    errors, warnings = dict(errors_early), {}
    if company_note == "failed":
        errors["companies"] = "could not read the company sites"
    elif company_note and board == "companies":
        notices.append(company_note)
    for site in spy:
        mine = [f for sites, f in searched if site in sites]
        failed = [f.attrs.get("errors", {}).get(site) for f in mine]
        if all(failed) and not any(_has_rows(f, site) for f in mine):
            errors[site] = failed[0]
        elif any(failed):             # some terms failed, or rows came with an error: what came still counts
            warnings[site] = "some searches failed"
        if any(_substantive(f.attrs.get("warnings", {}).get(site)) for f in mine):
            warnings.setdefault(site, "partial")
    for site in missing:
        errors[site] = "The job-board search could not load"

    earliest = (datetime.now(timezone.utc) - timedelta(hours=int(hours))).date() if hours else None
    # company sites first: when LinkedIn or Indeed lists the same job, the row keeps the company's own link
    rows = company_rows + career_rows + _dedupe_rows([row for frame in frames for row in _records(frame)])
    found, why = Counter(), {}                # per board: postings it sent (each once), and why some were left out
    found["companies"] += sum(company_dropped.values())
    if company_dropped:
        why["companies"] = Counter(company_dropped)
    # first, one entry per posting link: the very same link from two boards is one posting that names both
    posts, by_link = [], {}
    for row in rows:
        site = row.get("site") or ""
        found[site] += 1
        listing = listing_for(row, mode, minimum, remote == "remote", earliest, why.setdefault(site, Counter()))
        if not listing:
            continue
        if row.get("board_name"):               # a career board's own name ("ACCA Careers")
            listing["board"] = row["board_name"]
        first = by_link.get(listing["url"])
        if first:
            first["_sites"].add(site)
            if listing["board"] and listing["board"] not in first["boards"]:
                first["boards"].append(listing["board"])
                first["board"] = ", ".join(first["boards"])
            continue
        listing["boards"] = [listing["board"]] if listing["board"] else []
        listing["_sites"] = {site}
        by_link[listing["url"]] = listing
        posts.append(listing)
    # then one row per job: the same job under another link on another board (the company's name may differ a little
    # there) joins the first row. Never two postings of one board: those are two openings, such as two branches.
    listings, same, by_url = [], {}, {}
    for listing in posts:
        key, company = same_job_key(listing), company_key(listing["company"])
        apart = lambda l: not (l["_sites"] & listing["_sites"])
        # a board row whose company link is a company-site row's own link is that job, whatever its title says
        first = by_url.get(listing["direct"]) if listing["direct"] and listing["boards"] else None
        first = first if first and apart(first) else next(
            (l for l in same.get(key, []) if same_company(l["_company"], company) and apart(l)),
            None) if key[0] and company and listing["boards"] else None
        if first:
            first["_sites"] |= listing["_sites"]
            first["boards"] += [b for b in listing["boards"] if b not in first["boards"]]
            first["board"] = ", ".join(first["boards"])
            if first["boards"][0] != BOARDS["companies"]:    # a company-site row keeps its own link: never a board's
                first["direct"] = first["direct"] or listing["direct"]
            first["posted"] = max(first["posted"], listing["posted"])
            if len(listing["_desc"]) > len(first["_desc"]):
                first["_desc"] = listing["_desc"]
            continue
        listing["_company"] = company
        listing["match"] = match_level(listing["title"], terms) if mode != "gigs" or term.strip() else 2
        same.setdefault(key, []).append(listing)
        by_url[listing["url"]] = listing
        listings.append(listing)
    # newest first across all boards (the library groups rows by board); undated rows keep their order at the end
    listings.sort(key=lambda l: l["posted"][:10] or "0000", reverse=True)
    if center and place:
        far = too_far(listings, center, distance)
        if far:
            gone = {id(l) for l in far}
            listings = [l for l in listings if id(l) not in gone]
            for l in far:
                for site in l["_sites"]:
                    why.setdefault(site, Counter())[f"over {distance} mi away"] += 1
            notices.append(f"Left out {len(far)} posting{'s' if len(far) != 1 else ''} more than {distance} miles from {place}.")
    # by board link (About the job) and by company link (a fill that starts there gives Claude the whole posting)
    remember_descriptions({**{l["direct"]: l["_desc"] for l in listings if l["_desc"] and l["direct"]},
                           **{l["url"]: l["_desc"] for l in listings if l["_desc"]}})
    for listing in listings:          # a LinkedIn job seen before: its company link is already known
        if not listing["direct"] and LINKEDIN_JOB.match(listing["url"]):
            listing["direct"] = _saved(listing["url"]).get("direct") or ""
    shown = Counter(site for l in listings for site in l["_sites"])
    for listing in listings:
        listing.pop("boards", None)
        listing.pop("_sites", None)
        listing.pop("_company", None)
        listing.pop("_desc", None)

    # LinkedIn limited this search (any of its terms): its line names the pause and how long it has left
    limited = "linkedin" in spy and any(
        RATE_LIMIT.search(text) or LINKEDIN_PAUSED in text      # also "retry failed: paused after ..."
        for sites, f in searched if "linkedin" in sites
        for text in [str(f.attrs.get("errors", {}).get("linkedin") or ""),
                     " ".join(map(str, f.attrs.get("warnings", {}).get("linkedin") or []))])
    pause = _linkedin_pause() if limited else ""
    lines = []
    for site in boards:
        line = {"site": site, "board": BOARDS[site], "state": "ok"}
        if errors.get(site):
            message = pause if site == "linkedin" and pause else errors[site]
            line.update(state="trouble", notice=board_trouble(BOARDS[site], message))
            line["text"] = board_status(message)
            notices.append(line["notice"])
        else:
            line["text"] = board_count(found[site], shown[site], why.get(site))
            if site == "linkedin" and pause:
                line.update(state="partial", notice=pause[0].upper() + pause[1:] + ".")
                line["text"] += "; " + pause
                notices.append(line["notice"])
            elif site == "linkedin" and loading:
                line["text"] += "; loading more pages (LinkedIn sends them slowly)"
            if site == "linkedin" and signed_search is not None:
                infos = [f.attrs.get("signed") or {} for sites, f in searched if "linkedin" in sites]
                if sum(i.get("rows", 0) for i in infos):
                    line["text"] += f"; {sum(i.get('rows', 0) for i in infos)} from your LinkedIn sign-in"
                elif any(i.get("trouble") == "not signed in" for i in infos):
                    line["text"] += "; sign in to LinkedIn once in Apply's browser for LinkedIn's full list"
                elif any(i.get("trouble") for i in infos):
                    line["text"] += "; your signed-in LinkedIn search didn't work this time"
            elif warnings.get(site):
                line.update(state="partial", notice=f"{BOARDS[site]} may have returned partial results.")
                line["text"] += "; may be partial"
                notices.append(line["notice"])
        lines.append(line)
    report = board_report(skipped, lines)
    if not listings and all(errors.get(site) for site in boards):
        return 502, {"error": " ".join(notices) + " Try again later.", "report": report, "notices": notices,
                     "unavailable": list(errors)}
    return 200, {"listings": listings, "notices": notices, "unavailable": list(errors), "report": report,
                 "pending": loading}
