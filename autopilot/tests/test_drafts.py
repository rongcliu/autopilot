"""Answers drafted before a run (drafts.py) and how the fill finds them (answers.AnswerStore.lookup).

Run from the project folder:  python -m autopilot.tests.test_drafts
Uses a throwaway answer bank and state file and the stand-in Claude, so nothing real is touched and nothing is fetched.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

from autopilot import answers, drafts

HERE = Path(__file__).parent
FAKE = [sys.executable, str(HERE / "fake_claude.py")]
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def wait_done(d, key, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        with d.lock:
            if d.jobs.get(key, {}).get("status") not in ("queued", "drafting"):
                return d.jobs.get(key)
        time.sleep(0.2)
    return d.jobs.get(key)


def main():
    I = answers.intent_of
    check("D1 'Why Evercore?' asks why this firm", I("Why Evercore?", "Evercore Inc.") == "why_company")
    check("D1 'What draws you to Evercore?' asks why this firm", I("What draws you to Evercore?", "Evercore") == "why_company")
    check("D1 'Why are you interested in working for us?' asks why this firm", I("Why are you interested in working for us?", "X Co") == "why_company")
    check("D1 'Why are you interested in this position?' asks why this role", I("Why are you interested in this position?", "Evercore") == "why_role")
    check("D1 'What makes you a strong candidate?' asks fit", I("What makes you a strong candidate for this role?", "Evercore") == "fit")
    check("D1 'Describe a project you led' is not a drafted question", I("Describe a project you led", "Evercore") == "")
    check("D1 'Are you authorized to work in the US?' is not a drafted question", I("Are you authorized to work in the US?", "Evercore") == "")
    check("D1 role names match across title noise",
          answers.same_role("Investment Banking Summer Analyst", "2027 Investment Banking Summer Analyst - New York"))

    page = ('<html><head><script type="application/ld+json">' + json.dumps(
        {"@type": "JobPosting", "title": "Analyst", "description": "<p>" + "Support deal teams on M&amp;A. " * 20 + "</p>"})
        + "</script></head><body>menu</body></html>")
    text = drafts.posting_text(page)
    check("D2 the posting text comes from the JobPosting data", text.startswith("Support deal teams on M&A."), text[:60])

    tmp = Path(tempfile.mkdtemp(prefix="autopilot-drafts-"))
    store = answers.AnswerStore(tmp / "answers.json").load()
    fetched = []
    d = drafts.Drafter(store, claude_command=FAKE, fetch=lambda u: fetched.append(u) or "We advise on M&A.",
                       state_path=tmp / "drafts.json")
    job = {"company": "Evercore", "role": "Investment Banking Summer Analyst", "url": "https://example.test/job/1"}
    check("D3 a new posting is queued", d.request([job]) == 1)
    check("D3 the same posting is not queued twice", d.request([job]) == 0)
    st = wait_done(d, drafts.job_key(job["company"], job["role"]))
    check("D3 drafting finishes", st and st["status"] == "ready", st)
    check("D3 the posting was read once", fetched == [job["url"]], fetched)
    got = d.status([{**job, "id": "a1"}])[0]
    check("D3 three answers drafted", [x["intent"] for x in got["drafts"]] == ["why_company", "why_role", "fit"], got)
    check("D3 every draft needs review", all(x["review"] for x in got["drafts"]))
    check("D3 drafts are saved for this employer only", all(e.get("company") == "Evercore" for _, e in store.drafts_of("Evercore")))

    e = store.lookup("What draws you to Evercore?", "text", [], "Evercore Inc.", role="2027 Investment Banking Summer Analyst")
    check("D4 the fill finds the 'why this firm' draft (no Claude call)", e and e.get("intent") == "why_company", e)
    e = store.lookup("Why are you interested in this position?", "text", [], "Evercore", role="Investment Banking Summer Analyst")
    check("D4 the fill finds the 'why this role' draft", e and e.get("intent") == "why_role", e)
    check("D4 a draft that is too long for the field is not used",
          store.lookup("Why Evercore?", "text", [], "Evercore", max_length=20) is None)
    check("D4 another employer never gets these drafts", store.lookup("Why Lazard?", "text", [], "Lazard") is None)
    check("D4 a dropdown never gets a draft", store.lookup("Why Evercore?", "choice", ["A", "B"], "Evercore") is None)

    key = next(k for k, e in store.drafts_of("Evercore") if e["intent"] == "why_company")
    store.update(key, "My own words about Evercore.")
    check("D5 drafting again is allowed on request", d.request([job], again=True) == 1)
    wait_done(d, drafts.job_key(job["company"], job["role"]))
    check("D5 an answer Alex edited is never replaced by a new draft",
          store.load().entries[key]["v"] == "My own words about Evercore." and not store.entries[key].get("review"))

    other = {"company": "Evercore", "role": "Equity Research Summer Analyst", "url": ""}
    d.request([other])
    wait_done(d, drafts.job_key(other["company"], other["role"]))
    e = store.lookup("Why are you interested in this role?", "text", [], "Evercore", role="Equity Research Summer Analyst")
    check("D6 with two roles at one firm, 'why this role' uses the matching one", e and e.get("role") == other["role"], e)
    e = store.lookup("Why are you interested in this role?", "text", [], "Evercore", role="Restructuring Analyst")
    check("D6 an unrelated third role gets no 'why this role' draft", e is None, e)

    d2 = drafts.Drafter(answers.AnswerStore(tmp / "answers.json").load(), claude_command=FAKE, fetch=lambda u: "",
                        state_path=tmp / "drafts.json")
    check("D7 drafting state survives a restart", d2.request([job]) == 0)

    failed = sum(1 for _, ok in results if not ok)
    print(f"\n{len(results) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
