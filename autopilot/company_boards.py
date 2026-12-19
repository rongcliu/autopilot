"""Jobs straight from companies' own career sites (the idea behind Runway: fresher postings, direct apply links).

Many firms post their openings on Greenhouse, Lever or Ashby, which publish each company's job board as free, public
JSON for exactly this use. The companies to read are listed in profile/companies.json (The user can add or remove them).
Each search reads every listed board (kept for CACHE_SECONDS), keeps the titles that match the keywords, and turns
them into rows shaped like the search library's, so job_search treats them like any other board's results. Greenhouse leaves
descriptions out of its lists: one is read when its result is opened (greenhouse_text)."""
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone

from . import paths

COMPANIES = paths.COMPANIES
CACHE_SECONDS = 30 * 60          # a board read in the last half hour is not read again
TIMEOUT = 12
DEADLINE = 20                    # seconds a search waits for the boards; slower ones are named and skipped
MAX_BYTES = 20_000_000           # the most one board's answer may send
API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{id}/jobs",
    "lever": "https://api.lever.co/v0/postings/{id}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{id}?includeCompensation=true",
}
GREENHOUSE_JOB = "https://boards-api.greenhouse.io/v1/boards/{id}/jobs/{job}"
GREENHOUSE_DEPARTMENTS = "https://boards-api.greenhouse.io/v1/boards/{id}/departments"
# a Greenhouse posting's own link: job-boards.greenhouse.io/<board>/jobs/<job>
GREENHOUSE_LINK = re.compile(r"https://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9._-]+)/jobs/(\d+)", re.I)
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
# a careers link the user pastes: boards.greenhouse.io/<id>, job-boards.greenhouse.io/<id>, jobs.lever.co/<id>, jobs.ashbyhq.com/<id>
LINK = re.compile(r"https?://(?:(?:job-)?boards(?:\.eu)?\.greenhouse\.io|(?P<lever>jobs\.lever\.co)|(?P<ashby>jobs\.ashbyhq\.com))"
                  r"/(?P<id>[A-Za-z0-9._-]+)", re.I)

_cache = {}                      # (board, id) -> (time, jobs)
_cache_lock = threading.Lock()
_greenhouse_jobs = {}            # a Greenhouse result's link -> (board id, job id), for its description


def board_from_link(link):
    """'https://jobs.lever.co/acme/123' -> ('lever', 'acme'); None for any other link."""
    m = LINK.match(str(link or "").strip())
    if not m or m.group("id").lower() in ("embed", "v1"):
        return None
    return ("lever" if m.group("lever") else "ashby" if m.group("ashby") else "greenhouse"), m.group("id")


def load_companies():
    """The companies to read: [{"name", "board", "id"}], from profile/companies.json."""
    try:
        data = json.loads(COMPANIES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("companies") if isinstance(data, dict) else data
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        board, slug = item.get("board"), item.get("id")
        if item.get("link") and not (board and slug):
            board, slug = board_from_link(item["link"]) or (None, None)
        if board not in API or not isinstance(slug, str) or not SLUG.fullmatch(slug) or (board, slug.lower()) in seen:
            continue
        seen.add((board, slug.lower()))
        out.append({"name": str(item.get("name") or slug).strip()[:80], "board": board, "id": slug})
    return out


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Apply desktop", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("answer too large")
    return json.loads(body)


def html_text(markup):
    """A posting's HTML as plain text, with headings as '## ' and list items as '* ' (what "About the job" reads)."""
    text = html.unescape(str(markup or ""))
    if "&lt;" in text:                      # Greenhouse escapes its HTML once more
        text = html.unescape(text)
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<h[1-6][^>]*>", "\n\n## ", text)
    text = re.sub(r"(?i)</h[1-6]>", "\n\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n* ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|ul|ol|li|tr|table|section)>", "\n", text)
    text = re.sub(r"(?i)</?(strong|b)>", "**", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\*\*\s*\*\*", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _when(value):
    """ISO time, or milliseconds since 1970 (Lever) -> aware datetime, or None."""
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, timezone.utc)
        if isinstance(value, str) and value:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _pay(low, high, currency, hourly):
    return {"interval": "hourly", "currency": currency, "min_amount": low, "max_amount": high} if hourly else {}


def _greenhouse(company, data, departments=None):
    jobs = []
    for job in data.get("jobs") or []:
        # first_published only: updated_at changes whenever an old opening is edited
        jobs.append({"title": job.get("title"), "url": job.get("absolute_url"), "id": job.get("id"),
                     "locations": [(job.get("location") or {}).get("name") or ""],
                     "posted": _when(job.get("first_published")), "dept": (departments or {}).get(job.get("id"), ""),
                     "remote": None, "type": "", "desc": "", "pay": {}})
    return jobs


def _departments(data):
    """Greenhouse's departments answer -> {job id: 'Department'} (the nearest named department of each job)."""
    out = {}
    for dept in (data or {}).get("departments") or []:
        for job in dept.get("jobs") or []:
            if isinstance(job, dict) and dept.get("name"):
                out.setdefault(job.get("id"), str(dept["name"])[:80])
    return out


def _lever(company, data):
    jobs = []
    for job in data if isinstance(data, list) else []:
        cats = job.get("categories") or {}
        parts = [job.get("descriptionPlain") or ""]
        for block in job.get("lists") or []:
            items = re.findall(r"(?is)<li[^>]*>(.*?)</li>", block.get("content") or "")
            parts.append(f"## {block.get('text') or ''}\n" + "\n".join("* " + html_text(i) for i in items))
        parts.append(job.get("additionalPlain") or "")
        pay = job.get("salaryRange") or {}
        where = cats.get("allLocations") or [cats.get("location") or ""]
        jobs.append({"title": job.get("text"), "url": job.get("hostedUrl"), "locations": where,
                     "dept": " ".join(dict.fromkeys(str(cats.get(k) or "") for k in ("department", "team"))).strip(),
                     "countries": [job.get("country") or "" if w == cats.get("location") else "" for w in where],
                     "posted": _when(job.get("createdAt")),
                     "remote": (job.get("workplaceType") or "").lower() == "remote",
                     "type": cats.get("commitment") or "", "desc": "\n\n".join(p.strip() for p in parts if p.strip()),
                     "pay": _pay(pay.get("min"), pay.get("max"), pay.get("currency"),
                                 pay.get("interval") == "per-hour-wage")})
    return jobs


def _ashby(company, data):
    jobs = []
    for job in data.get("jobs") or []:
        if job.get("isListed") is False:
            continue
        places = [{"location": job.get("location"), "address": job.get("address")}] + list(job.get("secondaryLocations") or [])
        locations, countries = [], []
        for place in places:
            postal = ((place or {}).get("address") or {}).get("postalAddress") or {}
            city, region = postal.get("addressLocality"), postal.get("addressRegion")
            locations.append(f"{city}, {region}" if city and region else (place or {}).get("location") or "")
            countries.append(postal.get("addressCountry") or "")
        pay = {}
        for tier in ((job.get("compensation") or {}).get("compensationTiers") or [])[:1]:
            for part in tier.get("components") or []:
                if part.get("compensationType") == "Salary" and part.get("interval") == "1 HOUR":
                    pay = _pay(part.get("minValue"), part.get("maxValue"), part.get("currencyCode"), True)
        jobs.append({"title": (job.get("title") or "").strip(), "url": job.get("jobUrl"), "locations": locations,
                     "countries": countries, "posted": _when(job.get("publishedAt")),
                     "dept": " ".join(dict.fromkeys(str(job.get(k) or "") for k in ("department", "team"))).strip(),
                     "remote": bool(job.get("isRemote")) or (job.get("workplaceType") or "").lower() == "remote",
                     "type": job.get("employmentType") or "", "desc": html_text(job.get("descriptionHtml"))
                     or (job.get("descriptionPlain") or ""), "pay": pay})
    return jobs


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}


def fetch_board(company):
    """Every open job on one company's board (kept for CACHE_SECONDS). Raises when the board can't be read."""
    key = (company["board"], company["id"].lower())
    with _cache_lock:
        kept = _cache.get(key)
        if kept and time.time() - kept[0] < CACHE_SECONDS:
            return kept[1]
    slug = urllib.parse.quote(company["id"])
    data = _get_json(API[company["board"]].format(id=slug))
    if company["board"] == "greenhouse":
        try:                          # which department each job is in: a second sign of what the job is about
            jobs = _greenhouse(company, data, _departments(_get_json(GREENHOUSE_DEPARTMENTS.format(id=slug))))
        except Exception:
            jobs = _greenhouse(company, data)
    else:
        jobs = READERS[company["board"]](company, data)
    # a board's links must be web pages (https): anything else is dropped, not shown under the company's name
    jobs = [j for j in jobs if j.get("title") and isinstance(j.get("url"), str) and j["url"].lower().startswith("https://")]
    for job in jobs:
        job["company"] = company["name"]
        job["board"], job["board_id"] = company["board"], company["id"]
    with _cache_lock:
        _cache[key] = (time.time(), jobs)
        for job in jobs:
            if job["board"] == "greenhouse" and job.get("id"):
                _greenhouse_jobs[job["url"]] = (job["board_id"], job["id"])
    return jobs


def greenhouse_text(url):
    """The description of a Greenhouse result, read now (its list leaves them out): None when the link is not a
    Greenhouse job this app found, '' when it can't be read."""
    with _cache_lock:
        where = _greenhouse_jobs.get(url)
    link = GREENHOUSE_LINK.match(str(url or ""))
    if not where and link:
        where = link.group(1), link.group(2)
    if not where:
        return None
    try:
        data = _get_json(GREENHOUSE_JOB.format(id=urllib.parse.quote(where[0]), job=int(where[1])))
        return html_text(data.get("content"))[:20000]
    except Exception:
        return ""


# Places outside the US (Apply searches US jobs). A posting listed only there is left out.
ABROAD = re.compile(r"\b(?:canada|ontario|quebec|british columbia|alberta|toronto|montr[eé]al|vancouver|calgary|ottawa|"
                    r"united kingdom|uk|england|scotland|london|edinburgh|glasgow|manchester|bristol|ireland|dublin|"
                    r"germany|berlin|frankfurt|munich|d[uü]sseldorf|france|paris|amsterdam|netherlands|noord-holland|"
                    r"switzerland|z[uü]rich|geneva|zug|pf[aä]ffikon|spain|madrid|barcelona|italy|milan|poland|warsaw|"
                    r"india|bangalore|bengaluru|mumbai|hyderabad|chennai|pune|delhi|noida|gurgaon|gurugram|gift city|"
                    r"maharashtra|singapore|hong kong|s\.a\.r|china|shanghai|beijing|shenzhen|japan|tokyo|korea|seoul|"
                    r"sydney|melbourne|australia|new south wales|nsw|new zealand|auckland|brazil|s[aã]o paulo|mexico|"
                    r"argentina|buenos aires|colombia|bogot[aá]|chile|israel|tel aviv|dubai|abu dhabi|uae|qatar|doha|"
                    r"saudi|riyadh|bahrain|emea|apac|latam|europe|european union|luxembourg|belgium|brussels|sweden|"
                    r"stockholm|ume[aå]|denmark|copenhagen|aarhus|norway|oslo|finland|helsinki|portugal|lisbon|"
                    r"taiwan|taipei|philippines|manila|vietnam|malaysia|kuala lumpur|thailand|bangkok|indonesia|"
                    r"jakarta|turkey|istanbul|south africa|johannesburg|cape town|nigeria|lagos|kenya|nairobi|egypt|"
                    r"cyprus|malta|estonia|tallinn|latvia|lithuania|vilnius|slovenia|ljubljana|romania|bucharest|"
                    r"bulgaria|sofia|serbia|belgrade|czech|prague|hungary|budapest|greece|athens|austria|vienna|"
                    r"cayman|bermuda|ukraine|kyiv|armenia|georgia \(country\))\b", re.I)
US = re.compile(r"^(?:united states(?: of america)?|usa|u\.s\.a?\.?|us|america)$", re.I)
US_MARK = re.compile(r"\b(?:united states|usa|u\.s\.)|\bUS\b|\(us\)|^us-", re.I)
REMOTE = re.compile(r"\b(?:remote|virtual|anywhere)\b", re.I)
SKIP = re.compile(r"^(?:hybrid|on-?site|in-office|office|hq|headquarters|multiple locations|various|tbd|flexible)$", re.I)
# hubs often written without a state
HUBS = {"new york": "New York, NY", "new york city": "New York, NY", "nyc": "New York, NY", "manhattan": "New York, NY",
        "ny": "New York, NY", "chicago": "Chicago, IL", "chi": "Chicago, IL", "san francisco": "San Francisco, CA",
        "sf": "San Francisco, CA", "south san francisco": "South San Francisco, CA", "boston": "Boston, MA",
        "philadelphia": "Philadelphia, PA", "jersey city": "Jersey City, NJ", "hoboken": "Hoboken, NJ",
        "princeton": "Princeton, NJ", "newark": "Newark, NJ", "stamford": "Stamford, CT", "greenwich": "Greenwich, CT",
        "westport": "Westport, CT", "miami": "Miami, FL", "west palm beach": "West Palm Beach, FL", "austin": "Austin, TX",
        "dallas": "Dallas, TX", "houston": "Houston, TX", "seattle": "Seattle, WA", "sea": "Seattle, WA",
        "los angeles": "Los Angeles, CA", "la": "Los Angeles, CA", "denver": "Denver, CO", "atlanta": "Atlanta, GA",
        "atl": "Atlanta, GA", "charlotte": "Charlotte, NC", "washington dc": "Washington, DC", "dc": "Washington, DC",
        "salt lake city": "Salt Lake City, UT", "palo alto": "Palo Alto, CA", "menlo park": "Menlo Park, CA",
        "minneapolis": "Minneapolis, MN", "pittsburgh": "Pittsburgh, PA", "baltimore": "Baltimore, MD",
        "cleveland": "Cleveland, OH", "la jolla": "La Jolla, CA", "carteret": "Carteret, NJ", "summit": "Summit, NJ"}


def _state(token):
    """'NJ', 'New Jersey' or 'D.C.' -> its two letters, else None."""
    from .job_search import STATES, STATE_NAMES     # (job_search imports this module)
    plain = token.replace(".", "").strip()
    return plain.upper() if plain.upper() in STATES and len(plain) == 2 else STATE_NAMES.get(plain.lower())


def _spots(text, country=""):
    """One location string -> [(place, kind)], kind 'us' (a US or unknown place), 'abroad', 'remote' (in the US),
    'remote:NJ' (remote from one state only) or 'remote?' (remote, country not said)."""
    out = []
    foreign = bool(country) and not US.match(country.strip())      # the board's own country field says abroad
    for chunk in re.split(r"\s*(?:;|\||/|\s+or\s+|\s+and\s+|\s*&\s*|\n)\s*", str(text or ""), flags=re.I):
        tokens = [t for t in (re.sub(r"\s*\((?:hq|headquarters|office|onsite|on-site|hybrid|in-office)\)\s*", " ", t, flags=re.I)
                              .strip(" ()-") for t in re.split(r",|\s+-\s+", chunk)) if t]
        us = bool(US_MARK.search(chunk)) or (country and US.match(country.strip()) is not None)
        found, i = [], 0
        while i < len(tokens):
            tok = re.sub(r"^us-\s*", "", tokens[i], flags=re.I)
            tok = re.sub(r"(?:\s+|-)(?:office|hq|headquarters|campus|remote)$", "", tok, flags=re.I).strip() \
                if not REMOTE.fullmatch(tok) else tok
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            # another word of this place names a country or region abroad ("Newark, England", "Perth, WA, Australia")
            elsewhere = any(ABROAD.search(t) and not _state(t) for j, t in enumerate(tokens) if j != i)
            if REMOTE.search(tokens[i]):
                found.append(("Remote", "remote" if us else "abroad" if ABROAD.search(tokens[i]) else "remote?"))
                i += 1
                continue
            if not tok or SKIP.match(tok) or US.match(tok):
                i += 1
                continue
            spaced = re.fullmatch(r"(.+?)\s+([A-Za-z]{2})", tok)
            hub = HUBS.get(tok.lower())
            state = _state(nxt) if nxt else None
            if state and not elsewhere:          # a town and its state: the state decides ("Newark, DE", "Vancouver, WA")
                found.append((hub if hub and hub.endswith(", " + state) else f"{tok}, {state}", "us!"))
                i += 2
                continue
            if spaced and _state(spaced.group(2)) and spaced.group(2).isupper() and not elsewhere:
                found.append((f"{spaced.group(1)}, {_state(spaced.group(2))}", "us!"))
            elif hub and not elsewhere:
                found.append((hub, "us!"))
            elif _state(tok) and not elsewhere:
                found.append((tok, "state:" + _state(tok)))     # a state alone: in the US, town unknown
            elif ABROAD.search(tok) or elsewhere:
                found.append((tok, "abroad"))
            else:
                found.append((tok, "us"))
            i += 1
        states = [kind[6:] for _, kind in found if kind.startswith("state:")]
        if states and any(kind.startswith("remote") for _, kind in found):
            # "Remote - California": remote, but only from that state
            found = [("Remote", "remote:" + states[0]) if kind.startswith("remote") else (place, kind)
                     for place, kind in found if not kind.startswith("state:")]
        sure = us or any(kind == "us!" or kind.startswith(("state:", "remote:")) for _, kind in found)
        gone = foreign or (not sure and any(kind == "abroad" for _, kind in found))
        for place, kind in found:
            if gone and (kind in ("us", "us!", "remote?") or kind.startswith(("state:", "remote:"))):
                kind = "abroad"
            out.append((place, "us" if kind == "us!" or kind.startswith("state:") else kind))
    return out


def places(job):
    """A job's places, one per office: [(text, kind)] with kind 'remote', 'remote:NJ' (remote from one state),
    'abroad' or 'us' (US or unknown)."""
    countries = [str(c or "") for c in job.get("countries") or []]
    out = []
    for i, loc in enumerate(job.get("locations") or []):
        out += _spots(loc, countries[i] if i < len(countries) else "")
    if job.get("remote") and not any(kind.startswith("remote") for _, kind in out):
        out.append(("Remote", "remote?"))
    settled = any(kind == "us" or kind.startswith("remote:") for _, kind in out)
    abroad = any(kind == "abroad" for _, kind in out)
    # "Remote" with no country: abroad when every office named is abroad, else in the US
    out = [(t, ("abroad" if abroad and not settled else "remote") if k == "remote?" else k) for t, k in out]
    return list(dict.fromkeys(out))


def matching_jobs(matches, earliest=None, deadline=None):
    """Read every listed company's board in parallel, waiting at most deadline seconds (a slow board keeps loading
    in the background, so the next search has it). Returns (jobs that match(job), companies listed, failures,
    slow ones). With earliest, a job with no posting date is left out: it can't be shown to be recent."""
    companies = load_companies()
    if not companies:
        return [], 0, [], []
    found, failed, slow = [], [], []
    pool = ThreadPoolExecutor(min(16, len(companies)))
    futures = {pool.submit(fetch_board, company): company for company in companies}
    done, _ = wait(futures, timeout=deadline or DEADLINE)
    pool.shutdown(wait=False, cancel_futures=True)
    for future, company in futures.items():       # in the listed order
        if future not in done:
            slow.append(company["name"])
            continue
        if future.exception() is not None:          # one board down or renamed: the rest still count
            failed.append(company["name"])
            continue
        for job in future.result():
            if earliest and (not job.get("posted") or job["posted"] < earliest):
                continue
            if matches(job):
                found.append(job)
    return found, len(companies), failed, slow


def rows_for(jobs, near=None, home_state=None, remote_only=False, why=None, far="outside the search area"):
    """Library-shaped rows. near(text) says whether a US place is within the search radius (None: no place was given);
    home_state is the searched place's state, for jobs remote from one state only. A job is kept at its nearest
    listed office, or as remote; jobs only abroad, or with no office known to be within the radius, are left out.
    With remote_only, only jobs that can be done remotely are kept, shown as Remote. why, a Counter, gets the
    reason each posting was left out, once per link (far names the one for a job with no office known to be near)."""
    dropped, kept = {}, set()

    def drop(reason):
        dropped.setdefault(job["url"], reason)
    rows = []
    for job in jobs:
        spots = places(job)
        if spots and all(kind == "abroad" for _, kind in spots):
            drop("outside the US")
            continue
        home = [text for text, kind in spots if kind == "us"]
        remote = any(kind == "remote" or kind.startswith("remote:") and (not home_state or kind[7:] == home_state)
                     for _, kind in spots)
        if remote_only and not remote:
            drop("not remote")
            continue
        if remote_only:
            where = None
        elif near:
            where = next((text for text in home if near(text)), None)
            if where is None and not remote:
                drop(far)
                continue
        else:
            where = home[0] if home else None
        kind = (job.get("type") or "").lower()
        kept.add(job["url"])
        rows.append({"site": "companies", "title": job["title"], "company": job["company"], "job_url": job["url"],
                     "location": where or ("Remote" if remote else ""), "is_remote": remote,
                     "date_posted": job["posted"].date().isoformat() if job.get("posted") else "",
                     "job_type": "internship" if "intern" in kind else "parttime" if "part" in kind else "",
                     "description": job.get("desc") or "", **(job.get("pay") or {})})
    if why is not None:           # a posting listed once per office counts once, and not at all when one office is kept
        for url, reason in dropped.items():
            if url not in kept:
                why[reason] += 1
    return rows
