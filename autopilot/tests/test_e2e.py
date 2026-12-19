"""End-to-end checks against the mock application site (and one existing fixture), with a stand-in Claude.

Run from the project folder:  python -m autopilot.tests.test_e2e        (HEADED=1 to watch the browser)
Uses a throwaway browser profile, answer bank, password vault and log folder, so nothing real is touched.
"""
import asyncio
import functools
import http.server
import json
from datetime import datetime
import os
import sys
import tempfile
import threading
import traceback
from pathlib import Path

from autopilot import answers, credentials, paths, profile_loader
from autopilot.runner import Runner

HERE = Path(__file__).parent
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def _tex_jobs():
    """(company, location, title, dates, bullets) for each job in the LaTeX resume's PROFESSIONAL EXPERIENCE."""
    import re
    tex = paths.BASE_TEX.read_text(encoding="utf-8")
    part = tex.split(r"\sect{PROFESSIONAL EXPERIENCE}", 1)[1].split(r"\sect{", 1)[0]
    clean = lambda s: re.sub(r"\\([$%&])", r"\1", s).strip()
    jobs = []
    for m in re.finditer(r"\\entry\{(.*?)\}\{(.*?)\}\{(.*?)\}\{(.*?)\}\s*\\begin\{itemize\}(.*?)\\end\{itemize\}", part, re.S):
        bullets = [clean(b) for b in re.findall(r"\\item\s+(.*)", m.group(5))]
        jobs.append((clean(m.group(1)), clean(m.group(2)), clean(m.group(3)), clean(m.group(4)), bullets))
    return jobs


def check_work_matches_resume():
    """Work history Apply fills must equal the resume, job for job, so it cannot drift again."""
    work = profile_loader.load()["work"]
    tex = _tex_jobs()
    check("W work history has one entry per resume job", len(work) == len(tex) and len(work) >= 4, (len(work), len(tex)))
    for job, (company, location, title, dates, bullets) in zip(work, tex):
        start, _, end = dates.partition(" - ")
        same = (job["company"] == company and job["location"] == location and job["title"] == title
                and job["start"] == profile_loader._mmyyyy(start)
                and job["end"] == ("" if end == "Present" else profile_loader._mmyyyy(end))
                and job["description"] == "\n".join("- " + b for b in bullets))
        check(f"W {company} title, dates and bullets match the LaTeX resume", same, job)


class FixtureHandler(http.server.SimpleHTTPRequestHandler):
    """Serves only the test fixtures, so the real resume, answers and .env are never reachable while tests run."""
    ALLOWED = ("/autopilot/tests/mock_site/", "/autopilot/tests/engine_pages/", "/fake/")

    def log_message(self, *a, **k):
        pass

    def send_head(self):
        path = self.path.split("?", 1)[0]
        if ".." in path or not path.startswith(self.ALLOWED):
            self.send_error(404)
            return None
        return super().send_head()


def serve():
    handler = functools.partial(FixtureHandler, directory=str(paths.ROOT))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class GmailStub:
    def __init__(self, link):
        self.link, self.calls = link, 0
        self.reset_link, self.reset_calls = None, 0

    def wait_for_reset(self, sent_at, recipient, suffixes, timeout):
        self.reset_calls += 1
        return self.reset_link

    def wait_for_verification(self, sent_at, recipient, suffixes, sender, timeout):
        self.calls += 1
        return "link", self.link

    code, code_calls = None, 0

    def find_code(self, sent_after, digits, employer_words):
        self.code_calls += 1
        return self.code


async def drive(runner, url, on_pause, dry=False):
    """Run one application; answer pauses with on_pause(event) (a coroutine). Returns (outcome, events)."""
    events = []
    queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    runner.emit = lambda ev: loop.call_soon_threadsafe(queue.put_nowait, ev)
    task = asyncio.create_task(runner.run(url, dry))
    while True:
        get = asyncio.create_task(queue.get())
        done, _ = await asyncio.wait({get, task}, timeout=240, return_when=asyncio.FIRST_COMPLETED)
        if get in done:
            ev = get.result()
            events.append(ev)
            if ev["type"] == "pause":
                print("   pause:", ev["text"][:110])
                if not await on_pause(ev):
                    runner.stop()
                runner.resume()
            continue
        get.cancel()
        if task in done:
            while not queue.empty():
                events.append(queue.get_nowait())
            return task.result(), events
        runner.stop()
        return "timeout", events


def calls(path):
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines()] if Path(path).exists() else []


async def main():
    srv, base = serve()
    tmp = Path(tempfile.mkdtemp(prefix="apply_e2e_"))
    paths.RUNS, paths.HISTORY = tmp / "runs", tmp / "history.json"
    store = answers.AnswerStore(tmp / "answers.json")
    vault = credentials.Vault(tmp / "creds.dat")
    calls_file = tmp / "claude_calls.jsonl"
    os.environ["FAKE_CLAUDE_CALLS"] = str(calls_file)
    runner = Runner(lambda e: None, store, vault, claude_command=[sys.executable, str(HERE / "fake_claude.py")],
                    browser_profile=tmp / "browser", headless=not os.environ.get("HEADED"))
    gmail = GmailStub(f"{base}/autopilot/tests/mock_site/activate.html")
    runner._gmail = lambda: gmail
    runner.settle_timeout = 6
    runner.unknown_path = tmp / "unknown_fields.jsonl"
    site = f"{base}/autopilot/tests/mock_site"
    try:
        # ---- A: posting -> create account -> verify email -> sign in -> 3 pages -> stop at Submit ----
        print("A. Full flow from a job posting (new account)")
        pauses = []

        async def answer_badge(ev):
            pauses.append(ev["text"])
            if "Badge number" in ev["text"]:
                await runner.page.fill("#badge", "B-1234")
                return True
            return False
        outcome, events = await drive(runner, f"{site}/posting.html", answer_badge)
        page = runner.page
        check("A reached the final page", outcome == "final page", outcome)
        check("A is on the Review page", page.url.split("?")[0].endswith("step3.html"), page.url)
        check("A did not submit", await page.evaluate("() => !localStorage.submitted"))
        s1 = json.loads(await page.evaluate("() => sessionStorage.step1 || '{}'"))
        s2 = json.loads(await page.evaluate("() => sessionStorage.step2 || '{}'"))
        resume = await page.evaluate("() => sessionStorage.resumeName")
        check("A page 1 contact filled", s1.get("fn") == "Alex" and s1.get("ln") == "Rivera" and s1.get("ph", "").replace("-", "").replace(" ", "").endswith(str(profile_loader.load()["contact"]["phone"])[-10:]), s1)
        check("A page 1 dropdowns filled", s1.get("st") == "New Jersey" and s1.get("src") == "LinkedIn", s1)
        check("A resume attached", resume == "Alex_Rivera_Resume.docx", resume)
        check("A work authorization Yes, sponsorship No", s2.get("auth") == "Yes" and s2.get("sp") == "No", s2)
        check("A free-text answers drafted by Claude", s2.get("proj", "").startswith("Test answer about: Describe")
              and s2.get("why", "").startswith("Test answer about: Why"), s2)
        check("A choice drafted by Claude", s2.get("team") == "FP&A", s2.get("team"))
        check("A paused only for the unknown required badge question",
              len(pauses) == 1 and "Badge number" in pauses[0], pauses)
        check("A Claude called once", len(calls(calls_file)) == 1, calls(calls_file))
        acct = vault.get("127.0.0.1")
        check("A account password saved (encrypted vault)", acct and acct["password"] and acct["status"] == "created + verified", acct and acct["status"])
        check("A vault file is not plain text", b"password" not in (tmp / "creds.dat").read_bytes())
        check("A verification email used once", gmail.calls == 1, gmail.calls)
        store.load()
        e = store.entries
        proj = next((v for v in e.values() if v["q"].startswith("Describe a project")), None)
        why = next((v for v in e.values() if v["q"].startswith("Why do you want")), None)
        badge = next((v for v in e.values() if v["q"].startswith("Badge number")), None)
        check("A essay saved for reuse, flagged for review", proj and proj.get("review") and proj.get("essay"), proj)
        check("A company essay saved for this company only", why and why.get("company") == "Acme Analytics" and "{company}" in why["q"], why)
        check("A Alex's typed badge answer learned on Next", badge and badge["v"] == "B-1234" and not badge.get("review"), badge)
        ai = [ev for ev in events if ev["type"] == "done"][0]["log"]["ai_answers"]
        check("A AI answers listed for review", len(ai) >= 3 and all(a["needs_review"] for a in ai), len(ai))
        check("A run log written", any(paths.RUNS.glob("*.json")))

        # ---- B: same job again: signs in with the saved password, no Claude call, no pause ----
        print("B. Same application again (existing account, saved answers)")
        before = len(calls(calls_file))
        pauses.clear()
        outcome, events = await drive(runner, f"{site}/posting.html", answer_badge)
        s2 = json.loads(await runner.page.evaluate("() => sessionStorage.step2 || '{}'"))
        check("B reached the final page", outcome == "final page", outcome)
        check("B no Claude call (answers reused)", len(calls(calls_file)) == before, calls(calls_file)[before:])
        check("B no pause", not pauses, pauses)
        check("B reused answers", s2.get("proj", "").startswith("Test answer") and s2.get("badge") == "B-1234"
              and s2.get("why", "").startswith("Test answer"), s2)
        check("B did not submit", await runner.page.evaluate("() => !localStorage.submitted"))

        # ---- C: CAPTCHA and a stuck Next ----
        print("C. CAPTCHA on page 2, then Next does not move once")
        kinds = []

        async def solve(ev):
            kinds.append(ev.get("kind"))
            if ev.get("kind") == "captcha":
                await runner.page.evaluate("() => document.getElementById('rc').remove()")
                return True
            if ev.get("kind") == "stuck":
                await runner.page.evaluate("() => { window.__unstick = true; }")
                return True
            return False
        outcome, events = await drive(runner, f"{site}/step1.html?captcha=1&stuck=1", solve)
        check("C paused for the CAPTCHA, then for the stuck page", kinds == ["captcha", "stuck"], kinds)
        check("C reached the final page after both", outcome == "final page", outcome)
        stuck_text = next((ev["text"] for ev in events if ev.get("kind") == "stuck"), "")
        check("C stuck pause quotes the page's error", "Something went wrong saving" in stuck_text, stuck_text[:120])

        # ---- G: Alex presses Continue without answering; Claude is not asked the same question twice ----
        print("G. Continue without answering a required question")
        for key, e in list(store.entries.items()):
            if e["q"].startswith("Badge number"):
                store.delete(key)
        before = len(calls(calls_file))
        seen = []

        async def skip_then_fill(ev):
            seen.append(ev.get("kind"))
            if ev.get("kind") == "stuck":
                await runner.page.fill("#badge", "B-9")
            return True
        outcome, events = await drive(runner, f"{site}/step2.html", skip_then_fill)
        check("G first pause names the question, then the page's own error stops Next", seen == ["pause", "stuck"], seen)
        check("G reached the final page", outcome == "final page", outcome)
        check("G declined question asked once only", len(calls(calls_file)) == before + 1, calls(calls_file)[before:])

        # ---- K: an "Apply" button that may send the application is never clicked ----
        print("K. Final page whose send button says Apply")
        await runner.page.evaluate("() => localStorage.removeItem('submitted')")
        for dry in (False, True):
            outcome, events = await drive(runner, f"{site}/final_apply.html", lambda ev: asyncio.sleep(0, False), dry=dry)
            check(f"K {'dry run ' if dry else ''}stops without clicking the final Apply", outcome in ("final page", "dry run") and
                  not await runner.page.evaluate("() => !!localStorage.submitted"), outcome)
            check(f"K {'dry run ' if dry else ''}logged no Apply click", not any(c["purpose"] == "apply" for c in runner.log["clicks"]), runner.log["clicks"])
        pauses = []
        outcome, events = await drive(runner, f"{site}/unclear_apply.html", lambda ev: asyncio.sleep(0, pauses.append(ev["text"]) or False))
        check("K an Apply with no sign of a posting is left to Alex", pauses and "cannot tell" in pauses[0] and
              not await runner.page.evaluate("() => !!localStorage.submitted"), pauses)

        # ---- LI: LinkedIn job pages: the employer link from the page, from Indeed, or after a one-time sign-in ----
        print("LI. LinkedIn job pages")
        from unittest.mock import patch
        from urllib.parse import quote
        from autopilot import job_search
        final = f"{site}/final_apply.html"
        signed_in_page = ('<html><head><title>Intern | DC Fabricators | LinkedIn</title></head><body><h1>Intern</h1>'
                          '<a href="https://www.linkedin.com/company/dcf">DC Fabricators</a>'
                          f'<a aria-label="Apply on company website" href="https://www.linkedin.com/safety/go/?url={quote(final, safe="")}'
                          '&urlhash=x">Apply</a></body></html>')
        guest_page = ('<html><head><title>DC Fabricators hiring Intern in Florence, NJ | LinkedIn</title></head><body>'
                      '<h1 class="top-card-layout__title">Intern</h1><a class="topcard__org-name-link" href="#">DC Fabricators</a>'
                      '<span class="topcard__flavor--bullet">Florence, NJ</span><button>Apply</button>'
                      '<div data-modal="apply-modal"><a href="https://www.linkedin.com/login">Sign in with Email</a></div></body></html>')
        li_pages, li_seen = {}, []

        async def li_route(route):
            li_seen.append(route.request.url)
            body = li_pages.get(route.request.url.split("?")[0], "<html><body><p>LinkedIn</p></body></html>")
            if body.startswith("redirect:"):     # what LinkedIn does with too many signed-out visits
                body = f"<html><script>location.replace({json.dumps(body[len('redirect:'):])})</script></html>"
            await route.fulfill(status=200, content_type="text/html", body=body)

        await runner.context.route("https://www.linkedin.com/**", li_route)
        job_search.DESCRIPTIONS, job_search._descriptions = tmp / "job_descriptions.json", None
        login_page = ('<html><body><h1>Sign in</h1><form><label for="u">Email or phone</label><input id="u" type="text">'
                      '<label for="p">Password</label><input id="p" type="password"><button type="submit">Sign in</button>'
                      '<button type="button" id="g">Continue with Google</button></form></body></html>')
        li_pages["https://www.linkedin.com/login"] = login_page
        li_pages["https://www.linkedin.com/authwall"] = (   # LinkedIn's wall is its Join (new account) form
            '<html><head><title>Sign Up | LinkedIn</title></head><body><h1>Join LinkedIn</h1><form>'
            '<label for="je">Email</label><input id="je" type="text"><label for="p">Password (6+ characters)</label>'
            '<input id="p" type="password"><button type="submit">Agree &amp; Join</button></form>'
            '<a href="https://www.linkedin.com/login">Sign in</a></body></html>')
        with patch.object(job_search, "linkedin_apply_link", return_value=""), \
             patch.object(job_search, "linkedin_job_facts", return_value={}) as public_facts, \
             patch.object(job_search, "elsewhere_link", return_value="") as elsewhere:
            li_pages["https://www.linkedin.com/jobs/view/111/"] = signed_in_page
            outcome, events = await drive(runner, "https://www.linkedin.com/jobs/view/111/", lambda ev: asyncio.sleep(0, False))
            check("LI a LinkedIn page's company link is opened", outcome == "final page" and runner.log.get("opened") == final,
                  (outcome, runner.log.get("opened")))
            check("LI the company link is kept for Open posting and Fill",
                  job_search._saved("https://www.linkedin.com/jobs/view/111").get("direct") == final)
            check("LI no Indeed lookup when the page has the link", not elsewhere.called)

            li_pages["https://www.linkedin.com/jobs/view/222/"] = guest_page
            elsewhere.return_value = final
            outcome, events = await drive(runner, "https://www.linkedin.com/jobs/view/222/", lambda ev: asyncio.sleep(0, False))
            check("LI signed out: the same job is found on Indeed and its company link opened",
                  outcome == "final page" and runner.log.get("opened") == final
                  and elsewhere.call_args.args == ("Intern", "DC Fabricators", "Florence, NJ"),
                  (outcome, runner.log.get("opened"), elsewhere.call_args))

            li_pages["https://www.linkedin.com/jobs/view/333/"] = guest_page
            elsewhere.return_value = ""
            seen = {}

            async def sign_in(ev):
                seen["text"], seen["url"] = ev["text"], runner.page.url
                await asyncio.sleep(2.5)
                seen["google hidden"] = not await runner.page.is_visible("#g")
                li_pages["https://www.linkedin.com/jobs/view/333/"] = signed_in_page
                await runner.context.add_cookies([{"name": "li_at", "value": "test", "domain": ".linkedin.com",
                                                   "path": "/", "secure": True}])
                await runner.page.goto("https://www.linkedin.com/feed/")
                await asyncio.sleep(3)
                seen["auto"] = runner.resume_event.is_set()
                return True

            outcome, events = await drive(runner, "https://www.linkedin.com/jobs/view/333/", sign_in)
            check("LI not on Indeed: opens LinkedIn's email sign-in, coming back to the job",
                  seen.get("url", "").startswith("https://www.linkedin.com/login?session_redirect=")
                  and "jobs%2Fview%2F333" in seen.get("url", "") and "email" in seen.get("text", ""), seen)
            check("LI carries on by itself once signed in", seen.get("auto"), seen)
            check("LI hides Continue with Google and says to use email and password",
                  seen.get("google hidden") and "LinkedIn password" in seen.get("text", ""), seen)
            check("LI after sign-in the job's company link is opened", outcome == "final page"
                  and runner.log.get("opened") == final, (outcome, runner.log.get("opened")))
            check("LI never signs in to LinkedIn itself", vault.get("www.linkedin.com") is None and vault.get("linkedin.com") is None)
            await runner.context.clear_cookies(name="li_at")

            # LinkedIn sends the job link straight to its sign-in wall: Indeed is asked before LinkedIn opens
            public_facts.return_value = {"title": "Intern", "company": "DC Fabricators", "location": "Florence, NJ"}
            elsewhere.reset_mock()
            elsewhere.return_value = final
            li_pages["https://www.linkedin.com/jobs/view/444/"] = "redirect:https://www.linkedin.com/authwall?trk=x"
            li_seen.clear()
            outcome, events = await drive(runner, "https://www.linkedin.com/jobs/view/444/", lambda ev: asyncio.sleep(0, False))
            check("LI signed out: the job's Indeed company link is used without opening LinkedIn",
                  outcome == "final page" and runner.log.get("opened") == final and not li_seen
                  and elsewhere.call_args.args == ("Intern", "DC Fabricators", "Florence, NJ"), (outcome, li_seen))

            # not on Indeed either: the wall is left to Alex, never signed in with a saved password
            elsewhere.return_value = ""
            vault.put("www.linkedin.com", "alex@example.com", "not-this", "ok")
            seen.clear()

            async def wall(ev):
                seen["text"], seen["url"] = ev["text"], runner.page.url
                seen["typed"] = await runner.page.evaluate("() => document.getElementById('p').value")
                li_pages["https://www.linkedin.com/jobs/view/444/"] = signed_in_page
                await runner.context.add_cookies([{"name": "li_at", "value": "test", "domain": ".linkedin.com",
                                                   "path": "/", "secure": True}])
                await runner.page.goto("https://www.linkedin.com/feed/")
                return True

            outcome, events = await drive(runner, "https://www.linkedin.com/jobs/view/444/", wall)
            check("LI the Join wall is swapped for the email sign-in page, back to the job, no saved password tried",
                  seen.get("url", "").startswith("https://www.linkedin.com/login?session_redirect=")
                  and "jobs%2Fview%2F444" in seen.get("url", "")
                  and seen.get("typed") == "" and "LinkedIn password" in seen.get("text", ""), seen)
            check("LI after signing in on the wall, the job's company link is opened",
                  outcome == "final page" and runner.log.get("opened") == final,
                  (outcome, runner.log.get("opened"), [e for e in events if e["type"] == "error"]))
        await runner.context.unroute("https://www.linkedin.com/**", li_route)
        await runner.context.clear_cookies(name="li_at")

        # ---- D: dry run fills nothing ----
        print("D. Dry run")
        outcome, events = await drive(runner, f"{site}/step1.html", lambda ev: asyncio.sleep(0, False), dry=True)
        filled = await runner.page.evaluate("() => document.getElementById('fn').value")
        check("D dry run outcome", outcome == "dry run", outcome)
        check("D dry run filled nothing", filled == "", filled)
        page_ev = next((ev for ev in events if ev["type"] == "page"), None)
        check("D dry run reported what it would fill", page_ev and sum(r["status"] == "filled" for r in page_ev["rows"]) >= 5,
              page_ev and [r["status"] for r in page_ev["rows"]])

        # ---- M: opened straight on the form: the posting above it is kept for Claude and the pay rule ----
        print("M. Posting text on a direct application form")
        outcome, events = await drive(runner, f"{site}/direct_form.html", lambda ev: asyncio.sleep(0, False))
        check("M stops on the final page without submitting", outcome == "final page"
              and not await runner.page.evaluate("() => !!localStorage.submitted"), outcome)
        check("M keeps the posting text it found above the form", "cash reports" in runner.posting_text
              and "$24 - $27" in runner.posting_pay, runner.posting_text[:120])

        # ---- E: an existing single-page fixture (Lever style) ----
        print("E. Single-page Lever-style form")
        outcome, events = await drive(runner, f"{base}/autopilot/tests/engine_pages/lever.html", lambda ev: asyncio.sleep(0, False))
        page_ev = next((ev for ev in events if ev["type"] == "page"), None)
        check("E stops on the single page with Submit", outcome == "final page", outcome)
        check("E filled fields", page_ev and sum(r["status"] in ("filled", "guessed") for r in page_ev["rows"]) >= 5,
              page_ev and [(r["label"][:30], r["status"]) for r in page_ev["rows"]])

        # ---- LV: Palantir's Lever form: a cookie banner that only fades out, and checkbox lists as one question ----
        print("LV. Lever cookie banner and checkbox lists")
        pauses.clear()

        async def lever_pause(ev):
            pauses.append(ev["text"])
            return False
        before = len(calls(calls_file))
        outcome, events = await drive(runner, f"{site}/lever_cookie.html", lever_pause)
        clicks = [c["text"] for c in runner.log["clicks"]]
        check("LV denies cookies, then clicks Apply itself", clicks == ["Deny", "Apply for this job"]
              and await runner.page.evaluate("() => localStorage.cc") == "Deny", (clicks, pauses))
        page_ev = next((ev for ev in events if ev["type"] == "page"), {"rows": []})
        rows = {r["label"]: r for r in page_ev["rows"]}
        ticked = await runner.page.evaluate("() => [...document.querySelectorAll('input[type=checkbox]:checked')].map((c) => c.value)")
        lang = rows.get("Language Skill(s) (Check all that apply)", {})
        check("LV the language list is one answered question, English only", lang.get("status") == "filled" and lang.get("required")
              and lang.get("value") == "English (ENG)" and [t for t in ticked if "(" in t] == ["English (ENG)"]
              and not any("(" in k and "Check all" not in k for k in rows), (lang, ticked, list(rows)))
        check("LV work authorization and how-heard come from the rules", next((r["rule"], r["value"]) for k, r in rows.items() if k.startswith("Are you legally")) == ("work authorization", "Yes")
              and next((r["rule"], r["value"]) for k, r in rows.items() if k.startswith("Please tell us how")) == ("heard about us", "LinkedIn"), rows)
        asked = [q for c in calls(calls_file)[before:] for q in c]
        standup = [r for k, r in rows.items() if "standup" in k]
        check("LV an unknown checkbox list is one row, not one per box", len(standup) == 1 and standup[0]["label"].startswith("Which standup")
              and standup[0]["value"] == "Morning standup" and len(asked) == 1, (standup, asked))
        check("LV did not submit", await runner.page.evaluate("() => !localStorage.submitted"))

        # ---- H: an older account with a different password: Forgot password, reset email, sign in, go on ----
        print("H. Sign-in fails, password reset through the email, then the fill goes on")
        reset_pw = "Reset-Test-Pw-9!"
        runner.reset_password_value = lambda: reset_pw
        gmail.reset_link = f"{site}/reset.html"
        await runner.page.goto(f"{site}/signin.html")
        await runner.page.evaluate("() => { const a = JSON.parse(localStorage.acct); a.p = 'someOldPassword1'; localStorage.acct = JSON.stringify(a); sessionStorage.clear(); }")
        pauses.clear()
        outcome, events = await drive(runner, f"{site}/signin.html", answer_badge)
        acct = vault.get("127.0.0.1")
        check("H reached the final page with no pause", outcome == "final page" and not pauses, (outcome, pauses))
        check("H asked Gmail for the reset email once", gmail.reset_calls == 1, gmail.reset_calls)
        check("H site password is now the .env one", await runner.page.evaluate("() => JSON.parse(localStorage.acct).p") == reset_pw)
        check("H vault saved the new password", acct["password"] == reset_pw and acct["status"] == "password reset", acct["status"])
        check("H did not submit", await runner.page.evaluate("() => !localStorage.submitted"))
        logged = json.dumps(events) + "".join(f.read_text(encoding="utf-8") for f in paths.RUNS.glob("*.json"))
        check("H password never shown or logged", reset_pw not in logged)

        # ---- I: no reset email arrives: falls back to today's pause ----
        print("I. Reset email never arrives: asks Alex")
        gmail.reset_link = None
        await runner.page.evaluate("() => { const a = JSON.parse(localStorage.acct); a.p = 'anotherOld1'; localStorage.acct = JSON.stringify(a); }")
        pauses.clear()
        outcome, events = await drive(runner, f"{site}/signin.html", lambda ev: asyncio.sleep(0, pauses.append(ev["text"]) or False))
        check("I paused with the sign-in message", pauses and "Sign-in did not work" in pauses[0], pauses)
        check("I tried the reset once only", gmail.reset_calls == 2, gmail.reset_calls)

        # ---- J: the site already has the .env password (an earlier reset): signs in with it, no reset ----
        print("J. Saved password is stale but the .env one works")
        await runner.page.evaluate("p => { const a = JSON.parse(localStorage.acct); a.p = p; localStorage.acct = JSON.stringify(a); sessionStorage.clear(); }", reset_pw)
        vault.put("127.0.0.1", vault.get("127.0.0.1")["email"], "stale-Password-1", "created")
        pauses.clear()
        before_resets = gmail.reset_calls
        outcome, events = await drive(runner, f"{site}/signin.html", answer_badge)
        check("J reached the final page with no pause and no reset", outcome == "final page" and not pauses and gmail.reset_calls == before_resets, (outcome, pauses))
        check("J vault now holds the .env password", vault.get("127.0.0.1")["password"] == reset_pw)

        # ---- L: Stop while the reset email is pending: the password is not changed ----
        print("L. Stop during the reset-mail wait")
        await runner.page.evaluate("() => { const a = JSON.parse(localStorage.acct); a.p = 'anotherOld2'; localStorage.acct = JSON.stringify(a); sessionStorage.clear(); }")
        vault.put("127.0.0.1", vault.get("127.0.0.1")["email"], "stale-Password-2", "created")
        loop = asyncio.get_running_loop()
        plain_wait, gmail.reset_link = gmail.wait_for_reset, f"{site}/reset.html"

        def slow_reset(*a, **k):
            loop.call_soon_threadsafe(runner.stop)  # Alex presses Stop while the mail is on its way
            __import__("time").sleep(2.5)
            return plain_wait(*a, **k)
        gmail.wait_for_reset = slow_reset
        runner.reset_password_value = lambda: reset_pw + "x"   # a value the site has not seen, so a reset would change it
        calls_before = gmail.reset_calls
        outcome, events = await drive(runner, f"{site}/signin.html", lambda ev: asyncio.sleep(0, False))
        await asyncio.sleep(3)
        check("L the reset email wait was reached", gmail.reset_calls == calls_before + 1, gmail.reset_calls - calls_before)
        gmail.wait_for_reset, runner.reset_password_value = plain_wait, (lambda: reset_pw)
        check("L site password unchanged after Stop", await runner.page.evaluate("() => JSON.parse(localStorage.acct).p") == "anotherOld2")
        check("L vault not marked as reset", vault.get("127.0.0.1")["status"] != "password reset", vault.get("127.0.0.1")["status"])
        check("L passwords go only to https pages (or this computer)",
              Runner.account_host("https://acme.wd5.myworkdayjobs.com/x") == "acme.wd5.myworkdayjobs.com" and
              Runner.account_host("http://evil.example.com/login") is None and Runner.account_host("http://127.0.0.1:8000/a") == "127.0.0.1")

        # ---- F: the safety guard ----
        print("N. One-time code page: the code comes from Gmail")
        gmail.code, gmail.code_calls = "858207", 0
        pauses = []

        async def note_pause(ev):
            pauses.append(ev["text"])
            return False
        outcome, events = await drive(runner, f"{site}/code.html", note_pause)
        typed = await runner.page.evaluate("() => sessionStorage.codeTyped || ''")
        check("N typed the Gmail code into the six boxes and pressed Verify", typed == "858207", typed)
        check("N went on to the next page without a pause", outcome == "final page" and not pauses, (outcome, pauses))
        check("N said where the code came from", any("code from Gmail" in str(e.get("text", "")) for e in events))
        check("N looked in Gmail once", gmail.code_calls == 1, gmail.code_calls)

        print("N2. No code email arrives: asks Alex, as before")
        gmail.code, gmail.code_calls = None, 0
        runner.gmail_wait, runner.code_poll = 2, 0.5
        pauses = []
        outcome, events = await drive(runner, f"{site}/code.html", note_pause)
        check("N2 paused for the code boxes", pauses and "verification code digit 1" in pauses[0], pauses)
        check("N2 said no code email came", any("No code email" in str(e.get("text", "")) for e in events))
        check("N2 typed nothing", await runner.page.evaluate("() => !sessionStorage.codeTyped && "
                                                             "[...document.querySelectorAll('input')].every(b => !b.value)"))
        runner.gmail_wait, runner.code_poll = 180, 5

        print("N3. Which email the code is taken from")
        from autopilot import mailbox
        atlantic = ("<img src='data:image/png;base64,iVBO858207123456AAA'>Hello ,<br/>You must confirm your identity "
                    "using the one-time pass code : 858207<br/>Note : This code will expire in 10 minutes.<br/>"
                    "Atlantic Health System Talent Acquisition Team")
        shop = "<style>.a{color:#112233}</style>Your Costco verification code is 491027. Order 123456 ships soon."

        class Box(mailbox._Base):
            def __init__(self, mails):
                self.mails = mails

            def fetch(self, since, recipient):
                return self.mails
        now = __import__("time").time()
        both = [("1", "no-reply@costco.com", shop, now - 10),
                ("2", "Atlantic Health Careers <recruitment@atlantichealthcareers.org>", atlantic, now - 30)]
        check("N3 code read from the email, not from its logo's data",
              mailbox.extract_code(atlantic) == "858207", mailbox.extract_code(atlantic))
        check("N3 a newer shop code is never used for a job",
              Box(both).find_code(now - 120, 6, ["atlantichealth"]) == "858207"
              and Box(both).find_code(now - 120, 6, []) == "858207")
        check("N3 only a shop code: none used", Box(both[:1]).find_code(now - 120, 6, []) is None)
        check("N3 an email older than the run is ignored", Box(both[1:]).find_code(now, 6, []) is None)
        check("N3 4-digit codes", mailbox.extract_code("Your sign-in code: 4821. Thanks for applying", 4) == "4821")

        print("O. Oracle-style page: a list that ignores made-up clicks, a resume box with no file input")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_like.html", note_pause)
        page = runner.page
        school = await page.evaluate("() => sessionStorage.oracleSchool || ''")
        resume = await page.evaluate("() => sessionStorage.oracleResume || ''")
        check("O school picked with a real click", school == "Northfield University-Eastport", school)
        check("O resume attached through the Upload Resume button", resume == "Alex_Rivera_Resume.docx", resume)
        check("O went on to the final page without a pause", outcome == "final page" and not pauses, (outcome, pauses))
        clicks = [c for ev in events if ev["type"] == "done" for c in ev["log"]["clicks"]]
        check("O cover letter button left alone", not any("cover" in c["text"].lower() for c in clicks), clicks)
        city = await page.evaluate("() => sessionStorage.oracleCity || ''")
        addr = await page.evaluate("() => sessionStorage.oracleAddr || ''")
        prof = profile_loader.load()
        check("O no look-alike address in another town picked", not await page.evaluate("() => sessionStorage.addrPick || ''")
              and "dayton" not in city.lower(), (addr, city))
        check("O address typed as plain text instead", addr.lower() == str(prof["address"]["street"]).lower(), addr)

        print("O2. The address list does offer the right town: that suggestion is picked")
        pauses = []
        town = str(prof["address"]["city"])
        outcome, events = await drive(runner, f"{site}/oracle_like.html?home={town}", note_pause)
        pick = await runner.page.evaluate("() => sessionStorage.addrPick || ''")
        check("O2 picked the suggestion in Alex's town", pick.lower().startswith(str(prof["address"]["street"]).lower())
              and town.lower() in pick.lower(), pick)
        check("O2 reached the final page", outcome == "final page" and not pauses, (outcome, pauses))

        print("P. Oracle-style town, county and ZIP lists (County already wrong, lists narrowed by County)")
        pauses = []
        before = len(calls(calls_file))
        outcome, events = await drive(runner, f"{site}/oracle_geo.html", note_pause)
        geo = json.loads(await runner.page.evaluate("() => sessionStorage.geo || '{}'"))
        prof = profile_loader.load()
        check("P county corrected to Alex's", geo.get("County", "").startswith(str(prof["address"]["county"])), geo)
        check("P town and ZIP chosen once the county was right",
              geo.get("City", "").startswith(str(prof["address"]["city"])) and geo.get("ZIP Code", "").startswith(str(prof["address"]["zip"])), geo)
        check("P ZIP Code Extension left empty", geo.get("ext") == "", geo)
        check("P no pause", outcome == "final page" and not pauses, (outcome, pauses))
        check("P Claude not asked about places", len(calls(calls_file)) == before, calls(calls_file)[before:])

        print("Q. Oracle-style Yes/No pill buttons")
        pauses = []

        async def answer_badge_pill(ev):
            pauses.append(ev["text"])
            if "badge" in ev["text"]:
                await runner.page.locator(".cx-question").nth(3).get_by_role("button", name="No").click()
                return True
            return False
        outcome, events = await drive(runner, f"{site}/oracle_pills.html", answer_badge_pill)
        picked = json.loads(await runner.page.evaluate("() => sessionStorage.pills || '{}'"))
        check("Q sponsorship pills answered No by the rule", picked.get("0") == "No" and picked.get("1") == "No", picked)
        check("Q other pill answered (saved answer or Claude) and kept on the re-check", picked.get("2") in ("Yes", "No"), picked)
        check("Q paused only for the question nobody could answer", len(pauses) == 1 and "badge" in pauses[0], pauses)
        check("Q reached the final page after Alex answered", outcome == "final page", outcome)

        print("R. Oracle-style ADD EXPERIENCE / ADD EDUCATION forms")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_entries.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.entries || '{}'"))
        work = profile_loader.engine_profile(profile_loader.load())["work"]
        exp, edu = got.get("exp", []), got.get("edu", [])
        check("R one experience entry per resume job, in order",
              [(e["employer"], e["title"]) for e in exp] == [(w["company"], w["title"]) for w in work], exp)
        check("R dates, current job and duties filled",
              all(e["start"] == w["start"] and (e["current"] if w["current"] else e["end"] == w["end"]) and e["resp"]
                  for e, w in zip(exp, work)), exp)
        prof = profile_loader.load()
        check("R one education entry with school, degree, major, GPA and grad date",
              len(edu) == 1 and edu[0]["school"] == prof["education"]["school"] and edu[0]["degree"] == "Bachelor's Degree"
              and edu[0]["major"] == prof["education"]["major"] and edu[0]["gpa"] == str(prof["education"]["gpa"])
              and edu[0]["end"].endswith(str(prof["education"]["grad_year"])), edu)
        check("R no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("R2. Oracle's real Experience form: Month/Year lists, Country then State, saved by a second ADD EXPERIENCE")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_entries2.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.entries || '{}'"))
        exp = got.get("exp", [])
        months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
        when = lambda d: f"{months[int(d[:2]) - 1]} {d[3:]}" if d else ""
        check("R2 every resume job added, employer and title in their own boxes",
              [(e["employer"], e["title"]) for e in exp] == [(w["company"], w["title"]) for w in work], exp)
        check("R2 start and end picked as month name + year", all(e["start"] == when(w["start"]) and e["end"] == when(w["end"])
                                                               for e, w in zip(exp, work)), exp)
        check("R2 country, state (full name) and city", all(e["country"] == "United States" and e["state"] in ("New Jersey", "New York")
                                                             and e["city"] == w["location"].split(",")[0] for e, w in zip(exp, work)), exp)
        check("R2 duties in the Responsibilities box", all(e["resp"] for e in exp), exp)
        check("R2 no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("R3. Oracle Education with Degree and Status buttons; lists that answer only real key presses (Hermès)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_edu_pills.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.edupills || '{}'"))
        edu = got.get("edu", [])
        check("R3 Degree button clicked and the school picked from its list by typing",
              len(edu) == 1 and edu[0]["degree"] == "4 - Bachelor's Degree"
              and edu[0]["school"] == "Northfield University - Eastport", got)
        check("R3 Status In Progress (graduation still ahead), major filled", edu and edu[0]["status"] == "In Progress"
              and edu[0]["major"] == prof["education"]["major"], edu)
        check("R3 both Country lists picked United States by typing", got.get("country") == "United States"
              and got.get("residence") == "United States", got)
        check("R3 no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("R4. Second try on Hermes's Oracle page: old entries and old PDF removed, everything added fresh")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_restart.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.restart || '{}'"))
        exp, edu = got.get("exp", []), got.get("edu", [])
        check("R4 old experience entries removed, each resume job added once",
              [(e["employer"], e["title"]) for e in exp] == [(w["company"], w["title"]) for w in work], exp)
        check("R4 one education entry: Eastport (not Westport, not the old 'Rutg')",
              len(edu) == 1 and edu[0]["school"] == "Northfield, The State University of New Jersey-Eastport"
              and edu[0]["degree"] == "4 - Bachelor's Degree", edu)
        check("R4 Country lists say exactly United States", got.get("country") == "United States"
              and got.get("residence") == "United States", got)
        check("R4 old PDF removed and the .docx uploaded", got.get("resume") == "Alex_Rivera_Resume.docx", got.get("resume"))
        check("R4 no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("R5. Oracle Cloud lists drawn by Oracle JET (Howmet, 2026-12-13): Country, then Postal Code / County / City /")
        print("    State that load only after it; Education's Degree and Major lists")
        for variant, why in [("", "plain"), ("?country=wrong&late=1", "wrong country left over, list loads late"),
                             ("?degrees=alt&majors=nofinance", "odd degree names, no exact Finance")]:
            pauses = []
            outcome, events = await drive(runner, f"{site}/oracle_jet.html{variant}", note_pause)
            got = json.loads(await runner.page.evaluate("() => sessionStorage.jet || '{}'"))
            edu = got.get("edu", [])
            check(f"R5 [{why}] Country exactly United States", got.get("country") == "United States", got)
            check(f"R5 [{why}] Postal Code, County, City, State picked after Country",
                  (got.get("postal"), got.get("county"), got.get("city"), got.get("state")) ==
                  (str(prof["address"]["zip"]), str(prof["address"]["county"]), str(prof["address"]["city"]), "New Jersey"), got)
            check(f"R5 [{why}] one education entry, Eastport", len(edu) == 1 and edu[0]["school"] == "Northfield University : Eastport", edu)
            check(f"R5 [{why}] Degree is the Bachelor's option, never Post-Bachelor's",
                  edu and edu[0]["degree"] == ("4-Year Degree (Bachelor's)" if "degrees=alt" in variant else "Bachelor's Degree"), edu)
            check(f"R5 [{why}] Major exactly Finance, or empty when the list has no Finance",
                  edu and edu[0]["major"] == ("" if "nofinance" in variant else "Finance"), edu)
            check(f"R5 [{why}] no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("S. Graduation date offered as ranges (May/June 2028, Spring 2028)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/grad_ranges.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.grad || '{}'"))
        check("S list box picks the range holding the grad month and year", got.get("combo") == "May/June 2028", got)
        check("S season list picks the season holding it", got.get("select") == "Spring 2028", got)
        check("S no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("U. Workday MM/DD/YYYY dates labelled only 'current value is MM/DD/YYYY' (S&P Global)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/workday_dates.html", note_pause)
        got = json.loads(await runner.page.evaluate("() => sessionStorage.dates || '{}'"))
        check("U graduation = first of the grad month", got.get("grad") == "05/01/2028", got)
        check("U full-time start = first of the month after graduation", got.get("fulltime") == "06/01/2028", got)
        check("U no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("T. Apply drawn as a styled box with a click handler, text 'APPLY NOW!' (Hermès)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/posting_ribbon.html", note_pause)
        check("T clicked the ribbon and reached the form", "direct_form.html" in runner.page.url and outcome == "final page", (runner.page.url, outcome))
        check("T no pause", not pauses, pauses)

        # ---- live bugs of 2026-12-13, on markup captured from the real pages ----
        print("V. Lever race question whose label lists every option (Belvedere): Asian, never White")
        pauses = []
        outcome, events = await drive(runner, f"{site}/lever_race.html", note_pause)
        race = await runner.page.evaluate("() => document.querySelector(\"select[name='eeo[race]']\").value")
        check("V race is Asian (Not Hispanic or Latino)", race == "Asian (Not Hispanic or Latino)", race)
        check("V did not submit", await runner.page.evaluate("() => !localStorage.submitted"))

        print("W. Greenhouse follow-up that repeats its parent's words, required, after No (Brex)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/greenhouse_followup.html", note_pause)
        got = await runner.page.evaluate("() => [document.getElementById('question_39538474002').value, document.getElementById('question_39538475002').value]")
        check("W parent No, follow-up N/A", got == ["No", "N/A"], got)
        check("W no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("X. Workday date that asks for today's date (S&P Global HiredScore notice)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/workday_today.html", note_pause)
        today = await runner.page.evaluate("() => sessionStorage.today || ''")
        check("X today's date entered", today == datetime.now().strftime("%m/%d/%Y"), today)
        check("X no pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("Y. ADP: email step, then a passcode box inside a web component on the same address")
        gmail.code, gmail.code_calls = "858207", 0
        pauses = []
        outcome, events = await drive(runner, f"{site}/adp_passcode.html", note_pause)
        typed = await runner.page.evaluate("() => sessionStorage.adpCode || ''")
        check("Y passcode from Gmail typed into the shadow-DOM box", typed == "858207", typed)
        check("Y reached the next page without a pause", outcome == "final page" and not pauses, (outcome, pauses))

        print("Z. Workday posting whose button reads 'Continue Application' (S&P Global)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/workday_continue.html", note_pause)
        check("Z clicked Continue Application and reached the form",
              "direct_form.html" in runner.page.url and outcome == "final page", (runner.page.url, outcome, pauses))
        from autopilot import mailbox as mb
        from autopilot.runner import ALREADY_APPLIED, apply_click_verdict as verdict
        check("Z code email from the site's own domain counts (ADP)",
              mb.from_employer("SecurityServices_NoReply@adp.com", "Verification code 881846", ["domain:adp.com"])
              and not mb.from_employer("noreply@evil-adp.com", "Verification code 1", ["domain:adp.com"]))
        check("Z 'You already applied for this job.' is recognized (Howmet)", bool(ALREADY_APPLIED.search("You already applied for this job. You may also view other jobs.")))
        from autopilot.runner import JOB_CLOSED
        check("Z 'This job is no longer available.' is recognized (JPMorgan)", bool(JOB_CLOSED.search("This job is no longer available. You may also VIEW ALL JOBS")))
        check("Z 'Apply without an Account' opens the form (Dayforce)",
              verdict({"fields": 0, "text": "Already Have an Account? Sign In"}, {"text": "Apply without an Account"}, 0) == "click")

        print("AA. Workday adapter: Workday's own fields by their fkit ids, real clicks and keys, read back")
        pauses = []
        outcome, events = await drive(runner, f"{site}/workday_adapter.html", note_pause)
        wd = json.loads(await runner.page.evaluate("() => sessionStorage.wd || '{}'"))
        job = profile_loader.engine_profile(profile_loader.load())["work"][0]
        check("AA reached the next page", outcome == "final page", (outcome, pauses))
        check("AA My Information: previous worker No, State, Mobile, +1 chip, LinkedIn",
              wd.get("previousWorker") == "false" and wd.get("state") == "New Jersey" and wd.get("phoneType") == "Mobile"
              and wd.get("phoneCode") == "United States of America (+1)" and wd.get("source") == "Linkedin", wd)
        check("AA work entry: title, current box, start date replaces the old 2009",
              wd.get("title") == job["title"] and wd.get("current") == bool(job.get("current"))
              and wd.get("start") == job["start"], (wd, job["start"]))
        check("AA education: Bachelor's level (never Post-Bachelor's), Field of Study exactly FINANCE",
              wd.get("degree") == "B.S." and wd.get("major") == "FINANCE", wd)

        print("AB. Greenhouse adapter: Greenhouse's own field ids and react-selects, read back")
        pauses = []
        outcome, events = await drive(runner, f"{site}/greenhouse_adapter.html", note_pause)
        gh = await runner.page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.select__container')].map(c =>
            [c.querySelector('input').id, (c.querySelector('.select__single-value') || {}).textContent || '']))""")
        check("AB reached the final page, nothing sent", outcome == "final page" and await runner.page.evaluate("() => !localStorage.submitted"), (outcome, pauses))
        us = await runner.page.evaluate("() => !!document.querySelector('#application-form .select__single-value .iti__flag.iti__us')")
        check("AB phone country is the United States +1 flag (never Minor Outlying Islands)", us and gh.get("country") == "+1", gh)
        check("AB location is Fairview, New Jersey (not Massachusetts, not the Township)",
              gh.get("candidate-location") == "Fairview, New Jersey, United States", gh)
        check("AB EEO answers", gh.get("gender") == "Female" and gh.get("hispanic_ethnicity") == "No"
              and gh.get("veteran_status") == "I am not a protected veteran", gh)

        print("AC. Lever adapter: Lever's own field names, its place search and EEO selects, read back")
        pauses = []
        outcome, events = await drive(runner, f"{site}/lever_adapter.html", note_pause)
        lv = await runner.page.evaluate("""() => ({ name: document.querySelector('[name=name]').value,
            place: document.getElementById('selected-location').value,
            gender: document.querySelector("[name='eeo[gender]']").value, race: document.querySelector("[name='eeo[race]']").value,
            vet: document.querySelector("[name='eeo[veteran]']").value, li: document.querySelector("[name='urls[LinkedIn]']").value })""")
        check("AC reached the final page, nothing sent", outcome == "final page" and await runner.page.evaluate("() => !localStorage.submitted"), (outcome, pauses))
        check("AC place is Fairview, NJ (not MA / VA)", json.loads(lv["place"] or "{}").get("name") == "Fairview, NJ", lv)
        check("AC name, LinkedIn, EEO by field name (race Asian)", lv["name"] == "Alex Rivera" and "linkedin.com" in lv["li"]
              and lv["gender"] == "Female" and lv["race"] == "Asian (Not Hispanic or Latino)" and lv["vet"] == "I am not a veteran", lv)

        role = profile_loader.load()["current_role"]
        check("AC the current role is the resume's first Present one", role == {"company": "Northfield Consulting Society",
              "title": "Vice President of Client Partnerships"}, role)
        org = await runner.page.evaluate("() => document.querySelector('[name=org]').value")
        check("AC an ended job Lever put in Current company is replaced", org == role["company"], org)
        check("AC no pause without a disability form", not pauses, pauses)
        pauses, seen = [], []

        async def sign(ev):
            pauses.append(ev["text"])
            seen.append(await runner.page.evaluate("() => ['eeo[disabilitySignature]', 'eeo[disabilitySignatureDate]'].map((n) => document.getElementsByName(n)[0].value)"))
            await runner.page.fill("[name='eeo[disabilitySignature]']", "Typed By Alex")
            await runner.page.fill("[name='eeo[disabilitySignatureDate]']", "01/02/2027")
            return len(pauses) < 3
        outcome, events = await drive(runner, f"{site}/lever_adapter.html?disability", sign)
        first = next((ev for ev in events if ev["type"] == "page"), {"rows": []})
        need = [r for r in first["rows"] if r["status"] == "unmatched" and r.get("required")]
        check("AC the disability name and date are left blank and flagged, one line each",
              [r["label"] for r in need] == ["Disability form: Name", "Disability form: Date"] and all(r.get("byHand") for r in need)
              and seen and seen[0] == ["", ""], (need, seen))
        after = await runner.page.evaluate("() => ['eeo[disabilitySignature]', 'eeo[disabilitySignatureDate]'].map((n) => document.getElementsByName(n)[0].value)")
        check("AC one pause for them, then the final page keeps what Alex typed", outcome == "final page" and len(pauses) == 1
              and after == ["Typed By Alex", "01/02/2027"] and await runner.page.evaluate("() => !localStorage.submitted"), (outcome, pauses, after))
        got = []
        for q in ("", "?short"):
            outcome, events = await drive(runner, f"{site}/current_role.html{q}", note_pause)
            got.append(await runner.page.evaluate("() => [document.getElementById('cc').value, document.getElementById('ct').value]"))
        check("AC Current employer / title on any site: the current role replaces an ended one, a short name for it stays",
              got == [[role["company"], role["title"]], ["Northfield Consulting", role["title"]]], got)

        print("AD. Oracle adapter: cx-select address block in order (Country brings the address boxes)")
        pauses = []
        outcome, events = await drive(runner, f"{site}/oracle_cx.html", note_pause)
        cx = json.loads(await runner.page.evaluate("() => sessionStorage.cx || '{}'"))
        check("AD reached the next page", outcome == "final page", (outcome, pauses))
        check("AD Country exactly United States, then street, ZIP, City, State, County",
              cx.get("country") == "United States" and cx.get("addressLine1") in ("12 Maple Street", "12 Maple Street") and cx.get("postalCode") == "07990"
              and cx.get("city", "").startswith("Fairview") and cx.get("region2") == "NJ" and cx.get("region1") == "Greene", cx)

        print("AE. Dayforce adapter: Ant Design lists by field id (rows drawn a few at a time); references stay empty")
        pauses = []
        outcome, events = await drive(runner, f"{site}/dayforce_adapter.html", note_pause)
        df = await runner.page.evaluate("""() => ({
            country: (document.querySelector('#countryItem .ant-select-selection-item') || {}).title || '',
            state: (document.querySelector('#stateItem .ant-select-selection-item') || {}).title || '',
            first: document.getElementById('jobPostingApplication_personalInfo_firstName').value,
            refFirst: document.getElementById('jobPostingApplication_reference_0_firstName').value,
            refEmail: document.getElementById('jobPostingApplication_reference_0_email').value })""")
        check("AE reached the final page, nothing sent", outcome == "final page" and await runner.page.evaluate("() => !localStorage.submitted"), (outcome, pauses))
        check("AE Country exactly United States of America (never Minor Outlying Islands), State New Jersey",
              df["country"] == "United States of America" and df["state"] == "New Jersey" and df["first"] == "Alex", df)
        check("AE reference rows never get Alex's own name or email", df["refFirst"] == "" and df["refEmail"] == "", df)

        print("AF. Type of employment follows the posting (Belvedere): Full-time on a full-time role, Internship on an internship")
        got = []
        for q in ("", "?intern=1"):
            pauses = []
            outcome, events = await drive(runner, f"{site}/employment_type.html{q}", note_pause)
            got.append(await runner.page.evaluate("() => document.getElementById('emp').value"))
        check("AF full-time posting -> Full-time, internship posting -> Internship", got == ["Full-time", "Internship"], got)

        print("AG. Workday government-employment questions (Maersk): 'majority' is not a major; Alex's answer is No for both")
        pauses = []
        outcome, events = await drive(runner, f"{site}/workday_government.html", note_pause)
        gov = json.loads(await runner.page.evaluate("() => sessionStorage.gov || '[]'"))
        check("AG both answered No, no pause", gov == ["No", "No"] and outcome == "final page" and not pauses, (gov, outcome, pauses))

        print("F. Safety guard and file checks")
        logged = runner.unknown_path.read_text(encoding="utf-8") if runner.unknown_path.exists() else ""
        check("F fix list logged the field that stopped a run (label only)", "Badge number" in logged and "B-9" not in logged, logged[:200])
        bank = answers.AnswerStore(tmp / "health.json")
        bank.entries = {
            "will you require sponsorship": {"q": "Will you require sponsorship?", "v": "No", "kind": "choice", "src": "typed", "at": ""},
            "will you ever require sponsorship": {"q": "Will you ever require sponsorship?", "v": "Yes", "kind": "choice", "src": "typed", "at": ""},
            "describe a project you led": {"q": "Describe a project you led", "v": "At Evercore I built a model.", "kind": "text", "src": "claude", "at": "", "review": True, "used": 2},
            "evercore why evercore": {"q": "Why {company}?", "v": "x", "kind": "text", "src": "claude", "at": "", "company": "Evercore"},
        }
        health = bank.health()
        check("F answer health: conflicting answers, used before review, another employer's name",
              any("conflicts" in m for m in health.get("will you require sponsorship", []))
              and any("before you approved" in m for m in health.get("describe a project you led", []))
              and any("Evercore" in m for m in health.get("describe a project you led", [])), health)
        from autopilot import mailbox
        from autopilot.runner import apply_click_verdict
        acme, _ = Runner._mail_rules("acme.wd5.myworkdayjobs.com")
        check("F reset email from another Workday employer is ignored",
              mailbox.on_portal("https://acme.wd5.myworkdayjobs.com/en-US/x/passwordreset?t=1", acme)
              and not mailbox.on_portal("https://globex.wd5.myworkdayjobs.com/en-US/x/passwordreset?t=1", acme)
              and not mailbox.on_portal("http://acme.wd5.myworkdayjobs.com/passwordreset", acme))
        shared, _ = Runner._mail_rules("wd3.myworkdaysite.com", "https://wd3.myworkdaysite.com/recruiting/acme/careers/login")
        check("F shared Workday host matches only this employer's path",
              mailbox.on_portal("https://wd3.myworkdaysite.com/recruiting/acme/careers/reset?t=1", shared)
              and not mailbox.on_portal("https://wd3.myworkdaysite.com/recruiting/globex/careers/reset?t=1", shared))
        posting = {"fields": 0, "text": "Qualifications and responsibilities", "job_posting": True}
        check("F a form's submit button called Apply is left to Alex",
              apply_click_verdict(posting, {"text": "Apply", "type": "submit", "submitsForm": True, "formFields": 0}, 0) == "ask")
        other = await runner.context.new_page()
        await other.goto(f"{site}/posting.html")
        leaked = await other.evaluate("async () => [await window.__autopilotResumeBridge(), await window.__autopilotAskClaudeBridge({questions: []})]")
        await other.close()
        check("F another tab cannot read the resume or saved answers", leaked[0] is None and leaked[1].get("error"), leaked)
        await runner.page.evaluate("() => sessionStorage.clear()")
        await runner.page.goto(f"{site}/step3.html")
        st = await runner.probe()
        sub = runner.find(st, __import__("re").compile("Submit application"))
        try:
            await runner.safe_click(sub[0], sub[1]["id"], "next")
            refused = False
        except RuntimeError:
            refused = True
        check("F safe_click refuses 'Submit application'", refused)
        refused = []
        for purpose in ("reset-set", "reset-request"):
            try:
                await runner.safe_click(sub[0], sub[1]["id"], purpose)
                refused.append(False)
            except RuntimeError:
                refused.append(True)
        check("F reset clicks refuse 'Submit application' on an application page", all(refused), refused)
        check("F page still not submitted", await runner.page.evaluate("() => !localStorage.submitted"))
        bad = tmp / "bad.yaml"
        bad.write_text("name:\n  first: Alex\n last: Rivera\n", encoding="utf-8")
        try:
            profile_loader.load(bad)
            msg = ""
        except profile_loader.ProfileError as e:
            msg = str(e)
        check("F profile typo gives a line number", "line" in msg, msg)
        data = profile_loader.yaml.safe_load(paths.PROFILE.read_text(encoding="utf-8"))
        data["education"]["gpa"] = "high"
        data["work"] = profile_loader.resume_work()
        data["work"][0]["start"] = "2026-09"
        problems = profile_loader.validate(data)
        check("F profile value errors are specific", any("gpa" in p for p in problems) and any("MM/YYYY" in p for p in problems), problems)
        check_work_matches_resume()
        badjson = answers.AnswerStore(tmp / "bad.json")
        (tmp / "bad.json").write_text('{"a": {"q": "x", "v": "y"},', encoding="utf-8")
        try:
            badjson.load()
            msg = ""
        except answers.AnswersError as e:
            msg = str(e)
        check("F broken answers file gives a line number and is not overwritten", "line" in msg and (tmp / "bad.json").read_text().endswith(","), msg)
    except Exception:
        traceback.print_exc()
        check("no crash", False)
    finally:
        await runner.shutdown()
        srv.shutdown()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
