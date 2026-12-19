"""Jobs from professional-body career boards such as ACCA Careers (jobs.accaglobal.com).

Many association job boards run on the same platform (Madgex). Each one answers a place lookup
(/location-lookup/?term=07990 -> [{"label", "value"}]) and publishes any search as an RSS feed
(/jobsrss/?Keywords=..&LocationId=..&RadialLocation=..&Page=n, 20 postings a page). The boards to read are listed in
profile/career_boards.json (The user can add more: {"name": "...", "host": "jobs.example.org"}). Rows come out shaped like
the search library's, so job_search treats them like any other board's. For the postings kept, each job page is read once for its
full description (its JSON-LD JobPosting) and the page its Apply button forwards to, the employer's own apply link."""
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from . import paths
from .company_boards import html_text

LIST = paths.CAREER_BOARDS
DEFAULT = [{"name": "ACCA Careers", "host": "jobs.accaglobal.com"}]
TIMEOUT = 12
MAX_PAGES = 15                   # 300 postings per keyword per board
MAX_DETAILS = 40                 # job pages read per search (descriptions + employer links)
CACHE_SECONDS = 30 * 60
MAX_BYTES = 5_000_000
HOST = re.compile(r"[a-z0-9][a-z0-9.-]{1,120}\.[a-z]{2,}")
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
STATE_ABBR = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
              "connecticut": "CT", "delaware": "DE", "district of columbia": "DC", "florida": "FL", "georgia": "GA",
              "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
              "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
              "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
              "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
              "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
              "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
              "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
              "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY"}
ABBR_STATE = {v: k for k, v in STATE_ABBR.items()}
PAY = re.compile(r"\bUSD\s*([\d,]+(?:\.\d+)?)(?:\s*-\s*([\d,]+(?:\.\d+)?))?\s*per\s*hour", re.I)

REFRESH = re.compile(r"""http-equiv=["']?refresh["']?[^>]*?url=\s*(?:&#39;|['"])?([^'">]+)""", re.I)
US = {"united states", "united states of america", "usa", "us"}

_cache, _places, _details = {}, {}, {}
_lock = threading.Lock()


def load_boards():
    """[{"name", "host"}] from profile/career_boards.json; ACCA Careers when the file is missing."""
    try:
        data = json.loads(LIST.read_text(encoding="utf-8"))
        items = data.get("boards") if isinstance(data, dict) else data
    except (OSError, ValueError):
        items = DEFAULT
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("off"):
            continue
        host = str(item.get("host") or "").strip().lower()
        host = re.sub(r"^https?://|/.*$", "", host)
        if HOST.fullmatch(host) and host not in {b["host"] for b in out}:
            out.append({"name": str(item.get("name") or host)[:60], "host": host})
    return out


def _get(url, redirects=True):
    """(status, final or redirect url, text). With redirects False, a 30x answer gives its Location and no text."""
    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(*([] if redirects else [Stop]))
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "en-US,en;q=0.9"})
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            body = r.read(MAX_BYTES + 1)
            return r.status, r.geturl(), body[:MAX_BYTES].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            return e.code, urllib.parse.urljoin(url, e.headers.get("Location") or ""), ""
        raise


def location_id(host, center, place):
    """The board's id for the searched place: the ZIP first, else the town in its state. None when unknown."""
    tries = []
    if re.fullmatch(r"\d{5}(?:-\d{4})?", place.strip()):
        tries.append((place.strip()[:5], None))
    if center and center.get("city"):
        tries.append((center["city"], center.get("state")))
    elif "," in place:
        town, state = [p.strip() for p in place.rsplit(",", 1)]
        tries.append((town, state.upper()[:2] if len(state) == 2 else STATE_ABBR.get(state.lower())))
    for term, state in tries:
        key = (host, term.lower(), state)
        with _lock:
            if key in _places:
                return _places[key]
        try:
            _, _, text = _get(f"https://{host}/location-lookup/?term={urllib.parse.quote(term)}")
            options = json.loads(text)
        except Exception:
            continue
        found = None
        for opt in options if isinstance(options, list) else []:
            label = str(opt.get("label") or "")
            if not label or "(US)" not in label and not re.match(r"\d{5}\b", label):
                continue
            if state and ABBR_STATE.get(state, "~").lower() not in label.lower() and not re.match(r"\d{5}\b", label):
                continue
            found = opt.get("value")
            break
        with _lock:
            _places[key] = found
        if found:
            return found
    return None


def _towns(where):
    """Every US town of a several-city posting: "Boston, Massachusetts/Princeton, New Jersey" -> ["Boston, MA", "Princeton, NJ"]."""
    towns, waiting = [], []
    for part in [p.strip() for p in re.split(r"[,;/]", where) if p.strip()]:
        state = STATE_ABBR.get(part.lower()) or (part if part in ABBR_STATE else None)
        if not state:
            waiting.append(part)
        else:
            towns += [f"{town}, {state}" for town in waiting]
            waiting = []
    return list(dict.fromkeys(towns))


def apply_link(host, path):
    """The employer's page behind a board's Apply button: the board answers with a redirect, or with a page of its own
    that forwards after a few seconds (meta refresh). "" when the application is on the board itself."""
    url = f"https://{host}{path}"
    for _ in range(4):
        status, where, page = _get(url, redirects=False)
        if not 300 <= status < 400:
            m = REFRESH.search(page)
            if not m:
                return ""
            where = urllib.parse.urljoin(url, html.unescape(m.group(1)).strip())
        target = urllib.parse.urlsplit(where)
        if target.scheme not in ("http", "https") or not target.hostname:
            return ""
        if not target.hostname.endswith(host.split(".", 1)[-1]):
            return where
        url = where
    return ""


def _item_rows(feed, board):
    rows = []
    for item in re.findall(r"(?s)<item>(.*?)</item>", feed):
        def tag(name):
            m = re.search(rf"(?s)<{name}>(.*?)</{name}>", item)
            return html.unescape(m.group(1)).strip() if m else ""
        link = re.sub(r"\?.*$", "", tag("link"))
        lines = [l.strip() for l in tag("description").splitlines() if l.strip()]
        title = tag("title")
        # description lines: "<salary>:" (some boards leave it out), "<company>:", snippet, location
        if lines and lines[0].endswith(":") and title.startswith(lines[0]):
            lines.insert(0, "")
        salary = lines[0].rstrip(":") if lines else ""
        company = lines[1].rstrip(":") if len(lines) > 1 else ""
        where = lines[-1] if len(lines) > 3 else ""
        if company and title.startswith(company + ":"):
            title = title[len(company) + 1:].strip()
        try:
            posted = parsedate_to_datetime(tag("pubDate")).astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError):
            posted = None
        parts = [p.strip() for p in where.split(",")]
        country = parts[-1] if parts else ""
        if len(parts) >= 3 and STATE_ABBR.get(parts[-2].lower()):
            location = f"{parts[-3]}, {STATE_ABBR[parts[-2].lower()]}"
        elif len(parts) == 2 and STATE_ABBR.get(parts[0].lower()):
            location = f"{parts[0]}, {STATE_ABBR[parts[0].lower()]}"
        elif len(parts) == 2 and (parts[1] in ABBR_STATE or STATE_ABBR.get(parts[1].lower())):   # no country named
            location = f"{parts[0]}, {STATE_ABBR.get(parts[1].lower(), parts[1])}"
        else:
            location = ", ".join(parts[:-1]) if len(parts) > 1 else where
        towns = _towns(where)
        if towns and country.lower() not in US:      # "Clifton, New Jersey; Princeton, New Jersey": no country is named
            country = "United States"
        pay = {}
        m = PAY.search(salary)
        if m:
            low = float(m.group(1).replace(",", ""))
            high = float(m.group(2).replace(",", "")) if m.group(2) else low
            pay = {"interval": "hourly", "currency": "USD", "min_amount": low, "max_amount": high}
        if not link or not title:
            continue
        rows.append({"site": "career_boards", "board_name": board["name"], "title": title, "company": company,
                     "job_url": link, "location": location, "_country": country, "_towns": towns,
                     "is_remote": bool(re.search(r"\bremote\b", where, re.I)), "posted": posted,
                     "date_posted": posted.date().isoformat() if posted else "", "job_type": "",
                     "description": "", **pay})
    return rows


def search_board(board, term, loc_id, radius):
    """All postings for one keyword on one board (up to MAX_PAGES pages), newest first, cached half an hour."""
    key = (board["host"], term.lower(), loc_id, radius)
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
    rows, total = [], None
    for page in range(1, MAX_PAGES + 1):
        query = {"Keywords": term, "LocationId": loc_id, "RadialLocation": radius, "Page": page} if loc_id else \
                {"Keywords": term, "Page": page}
        _, _, feed = _get(f"https://{board['host']}/jobsrss/?" + urllib.parse.urlencode(query))
        if total is None:
            m = re.search(r"totalResults>(\d+)<", feed)
            total = int(m.group(1)) if m else 0
        got = _item_rows(feed, board)
        rows += got
        if not got or len(rows) >= total:
            break
    with _lock:
        _cache[key] = (time.monotonic(), rows)
    return rows


def details(url, host):
    """(full description, employer apply link) of one job page; read once."""
    with _lock:
        if url in _details:
            return _details[url]
    text, direct = "", ""
    try:
        _, _, page = _get(url)
        for block in re.findall(r'(?s)<script type="application/ld\+json">(.*?)</script>', page):
            try:
                data = json.loads(block)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                text = html_text(data.get("description") or "")
                break
        m = re.search(r'href="(/apply/\d+/[^"]*)"', page)
        if m:
            direct = apply_link(host, html.unescape(m.group(1)))
    except Exception:
        pass
    with _lock:
        _details[url] = (text, direct)
    return text, direct


def is_board_link(url):
    """True for a job page on one of the listed career boards."""
    host = urllib.parse.urlsplit(str(url or "")).hostname or ""
    return "/job/" in str(url) and any(host == b["host"] for b in load_boards())


def search(terms, place, center, radius, since=None):
    """Rows from every listed board for the keywords near the place. Returns (rows, boards, failed, notes)."""
    boards = load_boards()
    rows, failed, notes = [], [], []

    def one(board):
        loc = location_id(board["host"], center, place) if place else None
        if place and not loc:
            return board, [], f"{board['name']} doesn't know {place}"
        out = []
        for term in terms:
            out += search_board(board, term, loc, radius)
        return board, out, None

    with ThreadPoolExecutor(max(1, min(6, len(boards)))) as pool:
        for future in [pool.submit(one, b) for b in boards]:
            try:
                board, got, note = future.result(timeout=45)
            except Exception:
                failed.append("a career board")
                continue
            if note:
                notes.append(note)
            rows += got
    seen, kept = set(), []
    for row in rows:
        if row["job_url"] in seen or row["_country"] and row["_country"].lower() not in US:
            continue
        if since and row["posted"] and row["posted"] < since:
            continue
        seen.add(row["job_url"])
        towns = row["_towns"]
        if len(towns) > 1:      # several cities: name one in the searched state (the board already checked the distance)
            here = [t for t in towns if center and t.endswith(", " + str(center.get("state")))]
            row = {**row, "location": f"{(here or towns)[0]} + {len(towns) - 1} more"}
        kept.append(row)
    return kept, boards, failed, notes


def add_details(rows):
    """Full descriptions and employer links for the first MAX_DETAILS rows (in place)."""
    first = rows[:MAX_DETAILS]
    hosts = [urllib.parse.urlsplit(r["job_url"]).hostname for r in first]
    with ThreadPoolExecutor(8) as pool:
        for row, (text, direct) in zip(first, pool.map(details, [r["job_url"] for r in first], hosts)):
            if text:
                row["description"] = text
            if direct:
                row["job_url_direct"] = direct
