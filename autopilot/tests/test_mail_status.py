"""Read-only Gmail status sync (mail_status.py): which emails count, and which tracker entry each one is about.

Run from the project folder:  python -m autopilot.tests.test_mail_status
Uses made-up emails and a throwaway state file. No mailbox is opened.
"""
import sys
import tempfile
import time
from pathlib import Path

from autopilot import mail_status as ms

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


APPS = [
    {"id": "e1", "company": "Evercore", "role": "Investment Banking Summer Analyst", "status": "Ready to submit"},
    {"id": "e2", "company": "Evercore", "role": "Equity Research Summer Analyst", "status": "Submitted"},
    {"id": "l1", "company": "Lazard", "role": "Financial Advisory Summer Analyst", "status": "Submitted"},
    {"id": "c1", "company": "Citi", "role": "Markets Summer Analyst", "status": "Submitted"},
    {"id": "p1", "company": "PJT Partners", "role": "Restructuring Analyst", "status": "Saved"},
]


def main():
    c = ms.classify
    check("M1 'Thank you for applying' is a confirmation",
          c("Thank you for applying to Evercore", "We have received your application for the Investment Banking role.") == "confirmation")
    check("M1 a rejection that also thanks you is a rejection",
          c("Your application to Lazard", "Thank you for your interest. Unfortunately, we have decided to move forward with other candidates.") == "rejection")
    check("M1 a HireVue invite is an assessment", c("Next steps: Citi", "Please complete your HireVue video interview by Friday.") == "assessment")
    check("M1 an interview invitation is an interview", c("Evercore - Interview Invitation", "We would like to invite you to a first round interview.") == "interview")
    check("M1 an offer is an offer", c("Congratulations", "We are pleased to extend you an offer for the Summer Analyst position.") == "offer")
    check("M1 a job alert is not an update", c("New jobs at Evercore you may like", "Apply now: Summer Analyst. Your application could be next.") == "")
    check("M1 a newsletter is not an update", c("Northfield career fair this week", "Meet recruiters from 40 firms.") == "")

    a, sure = ms.match(APPS, "Lazard Careers <noreply@lazard.com>", "Your application", "Unfortunately...", "rejection")
    check("M2 the firm in the sender picks the entry", a and a["id"] == "l1" and sure, a)
    a, sure = ms.match(APPS, "no-reply@us.greenhouse-mail.io", "Thank you for applying",
                       "Thanks for applying to Evercore for the Equity Research Summer Analyst role.", "confirmation")
    check("M2 with two roles at one firm, the role words pick the entry", a and a["id"] == "e2" and sure, a)
    a, sure = ms.match(APPS, "Evercore <evercore@myworkday.com>", "Application received", "We received your application.", "confirmation")
    check("M2 with no role words, the entry waiting on Submit is a guess", a and a["id"] == "e1" and not sure, (a, sure))
    a, _ = ms.match(APPS, "Moelis <jobs@moelis.com>", "Thank you for applying", "We received your application.", "confirmation")
    check("M2 a firm not in the tracker matches nothing", a is None, a)
    a, sure = ms.match(APPS, "PJT Partners Recruiting <x@pjtpartners.com>", "Thank you", "We received your application.", "confirmation")
    check("M2 'PJT Partners' matches the tracker's 'PJT Partners'", a and a["id"] == "p1", a)
    a, _ = ms.match(APPS, "Citizens Bank <jobs@citizensbank.com>", "Thank you", "We received your application.", "confirmation")
    check("M2 'Citizens' never matches 'Citi'", a is None, a)

    now = time.time()
    mails = [
        ("m1", "Lazard <careers@lazard.com>", "Update on your application", "Unfortunately, we will not be moving forward with your application.", now - 3600),
        ("m2", "PJT Partners <x@pjtpartners.com>", "Thank you for applying", "We have received your application for the Restructuring Analyst role.", now - 7200),
        ("m3", "Citi <citi@myworkday.com>", "Next steps", "Please complete the HireVue assessment.", now - 100),
        ("m4", "Evercore <e@myworkday.com>", "Evercore weekly newsletter", "Markets this week.", now - 50),
    ]
    tmp = Path(tempfile.mkdtemp(prefix="autopilot-mail-"))
    sync = ms.MailSync(state_path=tmp / "mail.json", scanner=lambda days: list(mails))
    r = sync.sync(APPS)
    kinds = {u["app"]: u["kind"] for u in r["updates"]}
    check("M3 three updates found, the newsletter ignored", kinds == {"l1": "rejection", "p1": "confirmation", "c1": "assessment"}, kinds)
    check("M3 a sure confirmation is applied by the page, not left waiting",
          [p["app"] for p in r["pending"]] == ["l1", "c1"], r["pending"])
    check("M3 no email body is kept", all(set(u) == {"id", "app", "kind", "sure", "date", "subject", "from"} for u in r["updates"]))
    r2 = sync.sync(APPS)
    check("M4 a second check finds nothing new", r2["updates"] == [] and len(r2["pending"]) == 2, r2)
    check("M4 dismissing takes it off the list", sync.resolve("m1") and [p["id"] for p in sync.sync(APPS)["pending"]] == ["m3"])

    def broken(days):
        raise OSError("network down")
    r3 = ms.MailSync(state_path=tmp / "mail.json", scanner=broken).sync(APPS)
    check("M5 a Gmail failure gives a message and keeps the waiting list", "error" in r3 and len(r3["pending"]) == 1, r3)
    r4 = ms.MailSync(state_path=tmp / "none.json", open_box=lambda: None).sync(APPS)
    check("M5 no Gmail set up says how to set it up", "GMAIL_APP_PASSWORD" in r4.get("error", ""), r4)

    src = Path(ms.__file__).read_text(encoding="utf-8")
    check("M6 the IMAP scan opens the inbox read-only and peeks", 'select("INBOX", readonly=True)' in src and "BODY.PEEK[]" in src)
    check("M6 nothing sends, stores, copies or deletes mail",
          not any(w in src for w in ("smtplib", ".store(", ".copy(", ".expunge(", "send(", ".trash(", ".modify(", ".delete(")))

    failed = sum(1 for _, ok in results if not ok)
    print(f"\n{len(results) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
