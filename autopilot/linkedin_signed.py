"""LinkedIn's signed-in job search, read with the user's own LinkedIn sign-in from Apply's browser (The user's choice,
2026-12-13: faster and fuller than the public feed, which hands out ten postings at a time and then limits).

It opens the same search page the user would see (25 postings a page, LinkedIn's "related" picks included) in a
separate, unseen Chrome that carries only the LinkedIn cookies of Apply's browser profile. A few pages per keyword,
a couple of seconds apart, like a person paging through. Never signs in, never types anything, never clicks."""
import asyncio
import random
import re
from datetime import date, timedelta
from urllib.parse import urlencode

PAGE_SIZE = 25
MAX_PAGES = 4               # 100 postings per keyword
PAGE_GAP = (2.0, 4.0)       # seconds between pages, like a person paging through
SEARCH_URL = "https://www.linkedin.com/jobs/search-results/?"
CARDS_JS = """() => [...document.querySelectorAll('[componentkey^="job-card-component-ref-"]')]
  .filter((e) => !e.parentElement.closest('[componentkey^="job-card-component-ref-"]'))
  .map((e) => ({ id: e.getAttribute('componentkey').split('-').pop(), text: e.innerText }))"""
AGO = re.compile(r"\b(\d+)\s+(minute|hour|day|week|month)s?\s+ago\b", re.I)
WORKPLACE = re.compile(r"\s*\((?:hybrid|on-site|onsite|remote)\)\s*$", re.I)
_locks = {}


def profile_lock(loop=None):
    """One lock per event loop: Apply's browser profile is opened by one Chrome at a time."""
    loop = loop or asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


def search_url(term, hours=None, remote=False, start=0):
    params = {"keywords": term}
    if hours:
        params["f_TPR"] = f"r{int(hours) * 3600}"
    if remote:
        params["f_WT"] = "2"
    if start:
        params["start"] = str(start)
    return SEARCH_URL + urlencode(params)


def card_row(job_id, text, today=None):
    """One job card's text as a library-like row, or None. A card reads: title (twice when verified), company,
    place (workplace in brackets), then notes such as "Posted 2 days ago", "Viewed" or "Easy Apply"."""
    if not re.fullmatch(r"\d{5,}", str(job_id or "")):
        return None
    lines = [l.strip() for l in str(text or "").split("\n") if l.strip()]
    if len(lines) < 3:
        return None
    title = re.sub(r"\s*\(Verified job\)\s*$", "", lines[0]).strip()
    i = 1
    while i < len(lines) and lines[i].strip() == title:
        i += 1
    if i + 1 >= len(lines):
        return None
    company, place = lines[i], lines[i + 1]
    remote = bool(re.search(r"\(remote\)|^remote\b", place, re.I))
    posted = None
    for line in lines[i + 2:]:
        m = AGO.search(line)
        if m:
            n, unit = int(m.group(1)), m.group(2).lower()
            days = {"minute": 0, "hour": 0, "day": n, "week": 7 * n, "month": 30 * n}[unit]
            posted = ((today or date.today()) - timedelta(days=days)).isoformat()
            break
    return {"site": "linkedin", "title": title, "company": company, "location": WORKPLACE.sub("", place),
            "job_url": f"https://www.linkedin.com/jobs/view/{job_id}", "date_posted": posted,
            "is_remote": remote, "job_type": None, "_signed": True}


async def _cookies(runner, busy):
    """Apply's browser's LinkedIn cookies: from the open window, or from its profile opened unseen for a moment
    (only while nothing is filling). None when there's no LinkedIn sign-in."""
    async with profile_lock():
        context = runner.context
        if context is not None:
            try:
                cookies = await context.cookies("https://www.linkedin.com")
            except Exception:
                context, cookies = None, None
        if context is None:
            if busy():
                return None
            from playwright.async_api import async_playwright
            if not runner.pw:
                runner.pw = await async_playwright().start()
            runner.browser_profile.mkdir(parents=True, exist_ok=True)
            try:        # the same Chrome as Apply's window: its profile's cookies are sealed to it
                peek = await runner.pw.chromium.launch_persistent_context(str(runner.browser_profile), channel="chrome",
                                                                          headless=True)
            except Exception:
                peek = await runner.pw.chromium.launch_persistent_context(str(runner.browser_profile), headless=True)
            try:
                cookies = await peek.cookies("https://www.linkedin.com")
            finally:
                await peek.close()
    if not any(c.get("name") == "li_at" and c.get("value") for c in cookies or []):
        return None
    return cookies


async def search(runner, term, hours=None, remote=False, busy=lambda: False, pages=MAX_PAGES):
    """(rows, trouble): up to pages x 25 postings from the signed-in search. trouble is "" when it went well,
    "not signed in" when Apply's browser has no LinkedIn sign-in, else what went wrong (rows so far are kept)."""
    cookies = await _cookies(runner, busy)
    if not cookies:
        return [], "not signed in"
    if not runner.pw:
        from playwright.async_api import async_playwright
        runner.pw = await async_playwright().start()
    try:
        browser = await runner.pw.chromium.launch(channel="chrome", headless=True)
    except Exception:
        browser = await runner.pw.chromium.launch(headless=True)
    rows, seen, trouble = [], set(), ""
    try:
        agent = (await browser.new_page()).context
        ua = await (agent.pages[0]).evaluate("navigator.userAgent")
        await agent.close()
        context = await browser.new_context(user_agent=ua.replace("HeadlessChrome", "Chrome"),
                                            viewport={"width": 1400, "height": 1000}, locale="en-US")
        await context.add_cookies([{k: c[k] for k in ("name", "value", "domain", "path", "expires", "httpOnly",
                                                       "secure", "sameSite") if k in c} for c in cookies])
        page = await context.new_page()
        for n in range(pages):
            if n:
                await asyncio.sleep(random.uniform(*PAGE_GAP))
            await page.goto(search_url(term, hours, remote, n * PAGE_SIZE), wait_until="domcontentloaded", timeout=30000)
            if re.search(r"/(?:login|authwall|checkpoint|uas/)", page.url):
                trouble = "LinkedIn asked to sign in again" if not rows else "LinkedIn stopped the search part way"
                break
            try:
                await page.wait_for_selector('[componentkey^="job-card-component-ref-"]', timeout=15000)
            except Exception:
                break                                   # no cards: the end of the results (or an empty search)
            cards, last = [], -1
            for _ in range(10):                         # until the page stops adding cards
                cards = await page.evaluate(CARDS_JS)
                if len(cards) == last:
                    break
                last = len(cards)
                await asyncio.sleep(0.5)
            new = 0
            for card in cards:
                row = card_row(card.get("id"), card.get("text"))
                if row and row["job_url"] not in seen:
                    seen.add(row["job_url"])
                    rows.append(row)
                    new += 1
            if not new or len(cards) < PAGE_SIZE:
                break
    except Exception as e:
        trouble = str(e).split("\n")[0] or type(e).__name__
    finally:
        try:
            await browser.close()
        except Exception:
            pass
    return rows, trouble
