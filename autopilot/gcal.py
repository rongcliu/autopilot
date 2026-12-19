"""Read-only Google Calendar: events from the calendar's secret iCal address.

Set GCAL_ICAL_URL in .env (Google Calendar > Settings > your calendar > Integrate calendar >
"Secret address in iCal format"). Apply only downloads and reads it; nothing is ever written back to Google.
The address is a secret: it is never logged, returned to the page or stored anywhere but .env.
"""
import re
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import mailbox

CACHE_SECONDS = 600
MAX_BYTES = 8_000_000
MAX_PER_SERIES = 400
DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _unfold(text):
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def _unesc(s):
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s)


def _parse_dt(value, params):
    """-> (datetime in local naive time, all_day)"""
    v = value.strip()
    if "VALUE=DATE" in params.upper() or re.fullmatch(r"\d{8}", v):
        return datetime.strptime(v[:8], "%Y%m%d"), True
    utc = v.endswith("Z")
    dt = datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    m = re.search(r"TZID=([^;:]+)", params)
    zone = "UTC" if utc else (m.group(1).strip('"') if m else None)
    if zone:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.replace(tzinfo=ZoneInfo(zone)).astimezone().replace(tzinfo=None)
        except Exception:
            if utc:
                dt = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    return dt, False


def parse(text):
    """iCal text -> list of raw events (dicts with start, end, all_day, title, where, rrule, exdates)."""
    out, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {"exdates": set(), "rrule": ""}
        elif line == "END:VEVENT":
            if cur and cur.get("start"):
                cur.setdefault("end", cur["start"])
                out.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            head, _, val = line.partition(":")
            name, _, params = head.partition(";")
            name = name.upper()
            try:
                if name == "DTSTART":
                    cur["start"], cur["all_day"] = _parse_dt(val, params)
                elif name == "DTEND":
                    cur["end"], _ = _parse_dt(val, params)
                elif name == "SUMMARY":
                    cur["title"] = _unesc(val)
                elif name == "LOCATION":
                    cur["where"] = _unesc(val)
                elif name == "RRULE":
                    cur["rrule"] = val
                elif name == "STATUS":
                    cur["cancelled"] = val.strip().upper() == "CANCELLED"
                elif name == "RECURRENCE-ID":
                    cur["recurrence_id"] = _parse_dt(val, params)[0]
                elif name == "UID":
                    cur["uid"] = val
                elif name == "EXDATE":
                    for part in val.split(","):
                        cur["exdates"].add(_parse_dt(part, params)[0])
            except (ValueError, TypeError):
                pass
    return out


def _occurrences(ev, lo, hi):
    start, rule = ev["start"], ev["rrule"]
    if not rule:
        yield start
        return
    r = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    freq, step = r.get("FREQ", ""), max(1, int(r.get("INTERVAL", "1") or 1))
    count = int(r["COUNT"]) if r.get("COUNT", "").isdigit() else None
    until = None
    if r.get("UNTIL"):
        try:
            until = _parse_dt(r["UNTIL"], "")[0] + timedelta(days=1)
        except ValueError:
            pass
    byday = [DAYS[d[-2:]] for d in r.get("BYDAY", "").split(",") if d[-2:] in DAYS]
    n = 0
    t0 = start
    for i in range(5000):
        if freq == "DAILY":
            cands = [t0 + timedelta(days=i * step)]
        elif freq == "WEEKLY":
            base = t0 - timedelta(days=t0.weekday()) + timedelta(weeks=i * step)
            cands = [base + timedelta(days=d, hours=t0.hour, minutes=t0.minute) for d in (byday or [t0.weekday()])]
            cands = sorted(c for c in cands if c >= t0)
        elif freq in ("MONTHLY", "YEARLY"):
            months = i * step * (12 if freq == "YEARLY" else 1)
            y, mo = t0.year + (t0.month - 1 + months) // 12, (t0.month - 1 + months) % 12 + 1
            try:
                cands = [t0.replace(year=y, month=mo)]
            except ValueError:
                cands = []
        else:
            yield start
            return
        for c in cands:
            if until and c >= until:
                return
            n += 1
            if count and n > count:
                return
            if c > hi:
                return
            if c >= lo - timedelta(days=1):
                yield c
        if n > 20000:
            return


def expand(raw, lo, hi):
    """Raw events -> [{day, time, end_time, title, where, all_day}] for days lo..hi (dates), sorted."""
    lo_dt, hi_dt = datetime.combine(lo, datetime.min.time()), datetime.combine(hi, datetime.max.time())
    overridden = {(e.get("uid"), e["recurrence_id"]) for e in raw if e.get("recurrence_id")}
    res = []
    for ev in raw:
        if ev.get("cancelled"):
            continue
        length = ev["end"] - ev["start"]
        k = 0
        for occ in _occurrences(ev, lo_dt, hi_dt):
            if not ev.get("recurrence_id") and ((ev.get("uid"), occ) in overridden or occ in ev["exdates"]):
                continue
            k += 1
            if k > MAX_PER_SERIES:
                break
            last = occ + length
            if ev.get("all_day"):
                last -= timedelta(days=1)       # iCal all-day end is exclusive
            d = occ.date()
            while d <= max(last.date(), occ.date()):
                if lo <= d <= hi:
                    res.append({"day": d.isoformat(), "all_day": bool(ev.get("all_day")),
                                "time": "" if ev.get("all_day") else occ.strftime("%H:%M"),
                                "end_time": "" if ev.get("all_day") or length <= timedelta(0) else last.strftime("%H:%M"),
                                "title": (ev.get("title") or "(no title)")[:120], "where": (ev.get("where") or "")[:120]})
                d += timedelta(days=1)
                if (d - occ.date()).days > 31:
                    break
    res.sort(key=lambda e: (e["day"], e["time"], e["title"]))
    return res


class Calendar:
    def __init__(self, url_getter=None, fetcher=None):
        self.url_getter = url_getter or (lambda: mailbox.env_value("GCAL_ICAL_URL"))
        self.fetcher = fetcher or self._fetch
        self.lock = threading.Lock()
        self.cache = None            # (time, url_hash, raw events)

    @staticmethod
    def _fetch(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Apply-desktop"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read(MAX_BYTES).decode("utf-8", "replace")

    def events(self, days_back=45, days_ahead=150):
        url = self.url_getter()
        if not url:
            return {"configured": False, "events": []}
        if not url.startswith("https://"):
            return {"configured": True, "error": "GCAL_ICAL_URL must start with https://", "events": []}
        with self.lock:
            if not self.cache or time.time() - self.cache[0] > CACHE_SECONDS or self.cache[1] != hash(url):
                try:
                    text = self.fetcher(url)
                except Exception as e:      # never echo the URL (it is a secret)
                    return {"configured": True, "error": f"Google Calendar could not be read ({type(e).__name__}).", "events": []}
                if "BEGIN:VCALENDAR" not in text:
                    return {"configured": True, "error": "That address did not return a calendar. Use the Secret address in iCal format.", "events": []}
                self.cache = (time.time(), hash(url), parse(text))
            raw = self.cache[2]
        t = date.today()
        return {"configured": True, "events": expand(raw, t - timedelta(days=days_back), t + timedelta(days=days_ahead))}
