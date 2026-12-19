"""Read-only Gmail status sync: match application emails to tracker entries.

Reads recent mail with the same read-only access the run uses (mailbox.py: IMAP with BODY.PEEK in read-only mode, or
the account bot's Gmail API token). It never sends, replies, moves, labels, deletes or marks anything read.

Each email that looks like an application update is sorted into one kind:
    confirmation  "Thank you for applying" / "We received your application"   -> the page sets Submitted by itself
    assessment    HireVue, online assessment, Codility...                     -> suggested, the user confirms in Today
    interview     an invitation to interview or a next round                   -> suggested
    offer         an offer                                                     -> suggested
    rejection     "Unfortunately...", "other candidates"                       -> suggested
and matched to a tracker entry by the firm's name (sender, subject, then body), and by role words when the
firm has several entries. Only kind, date, subject and sender are kept; bodies are never stored.

State: .local/apply_desktop/mail_status.json (message ids already handled, suggestions waiting for the user, last scan).
"""
import email
import email.header
import email.utils
import imaplib
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from . import answers as answers_mod
from . import mailbox, paths, profile_loader

STATE = paths.LOCAL / "mail_status.json"
FIRST_DAYS = 30            # the first scan looks back this far
MAX_MESSAGES = 250         # per scan
GMAIL_QUERY = ("newer_than:{days}d -category:promotions (application OR applying OR applied OR candidacy OR interview "
               "OR assessment OR hirevue OR unfortunately OR offer OR \"next steps\")")

KINDS = {
    "rejection": re.compile(
        r"unfortunately|regret to inform|not (?:to )?(?:be )?mov(?:e|ing) forward with your|decided (?:not to|to (?:move|proceed|pursue|go) "
        r"(?:forward )?with other)|other candidates (?:whose|who)|(?:have|has) not been selected|were not selected|"
        r"will not be (?:moving|proceeding|progressing)|no longer (?:under consideration|being considered)|"
        r"position has (?:now )?been filled|not able to offer you|unable to offer you", re.I),
    "offer": re.compile(r"pleased to (?:extend|offer) (?:you )?(?:an? )?(?:offer|the position)|offer of employment|"
                        r"extend (?:you )?an offer|offer letter", re.I),
    "assessment": re.compile(r"hirevue|codility|hackerrank|pymetrics|cappfinity|sova assessment|online assessment|"
                             r"(?:complete|take) (?:the|an|your) (?:online |digital |video )?(?:assessment|test)|"
                             r"assessment (?:invitation|link)|(?:on-demand|recorded|one-way|asynchronous) video interview|game[- ]based assessment", re.I),
    "interview": re.compile(r"invite you to (?:an? |the )?(?:\w+ )?(?:interview|superday|super day)|interview (?:invitation|request)|"
                            r"(?:schedule|book) (?:an? |your |the )?(?:\w+ )?(?:interview|phone screen|call with)|"
                            r"interview confirmation|confirm(?:ed|ing)? (?:your |the )?interview|interview (?:is )?(?:scheduled|confirmed)|"
                            r"interview availability|next round|superday|super day|first[- ]round interview|"
                            r"would (?:like|love) to (?:invite you|speak with you|schedule)|move(?:d)? you forward to", re.I),
    "confirmation": re.compile(r"thank(?:s| you) for (?:your )?(?:applying|(?:job |internship |online )?application|submitting your)|"
                               r"(?:we(?:'ve| have)|has been|was) (?:successfully )?received your (?:job |internship )?application|"
                               r"application (?:was |has been )?(?:successfully )?(?:received|submitted|sent)|"
                               r"confirm(?:ing)? (?:the )?receipt of your application", re.I),
}
ORDER = ("rejection", "offer", "assessment", "interview", "confirmation")
NOT_UPDATES = re.compile(r"job alert|jobs? (?:you may|for you|recommended)|new jobs? (?:match|at)|apply now|"
                         r"we're hiring|newsletter|unsubscribe from (?:job )?alerts", re.I)


def classify(subject: str, text: str) -> str:
    """One of ORDER, or "" when the email is not an application update."""
    head = f"{subject}\n{text[:4000]}"
    if NOT_UPDATES.search(subject):
        return ""
    for kind in ORDER:
        if KINDS[kind].search(head):
            if kind == "confirmation" and not re.search(r"appl(?:y|ied|ying|ication)|candidacy|submi", head, re.I):
                continue
            return kind
    return ""


def _words(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip() + " "


def match(apps: list[dict], sender: str, subject: str, text: str, kind: str):
    """(app, sure) for the tracker entry this email is about, or (None, False)."""
    by_firm: dict[str, list[dict]] = {}
    for a in apps:
        k = answers_mod.firm_key(a.get("company", ""))
        if len(k) >= 3:
            by_firm.setdefault(k, []).append(a)
    hit = []
    for where in (_words(sender + " " + subject), _words(text[:6000])):
        hit = [k for k in by_firm if f" {k} " in where]
        if hit:
            break
    if not hit:
        return None, False
    hit.sort(key=len, reverse=True)      # "evercore isi" before "evercore"
    cands = by_firm[hit[0]]
    if len(cands) == 1:
        return cands[0], True
    hay = _words(subject + " " + text[:6000])
    scored = []
    for a in cands:
        role = set(_words(a.get("role", "")).split()) - {"and", "the", "of", "a", "in", "for", "to"}
        score = sum(1 for w in role if f" {w} " in hay) / max(1, len(role))
        scored.append((score, a))
    scored.sort(key=lambda x: -x[0])
    if scored[0][0] >= 0.6 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return scored[0][1], True
    # Several roles at the firm: the one at the step this email moves on from, and say it is a guess.
    want = {"confirmation": ("Ready to submit", "Started", "Saved")}.get(kind, ("Submitted", "Interview"))
    for status in want:
        same = [a for a in cands if a.get("status") == status]
        if len(same) == 1:
            return same[0], False
    return cands[0], False


def _decode(h: str) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(h or "")))
    except Exception:
        return h or ""


def scan_imap(box: mailbox.ImapMailbox, days: int):
    """[(id, sender, subject, text, epoch)] from Gmail over IMAP, read-only (EXAMINE + BODY.PEEK)."""
    out = []
    with imaplib.IMAP4_SSL("imap.gmail.com") as m:
        m.login(box.user, box._pw)
        if m.select("INBOX", readonly=True)[0] != "OK":
            return out
        ok, data = m.uid("search", None, "X-GM-RAW", '"' + GMAIL_QUERY.format(days=days).replace('"', '\\"') + '"')
        if ok != "OK":
            return out
        for uid in data[0].split()[-MAX_MESSAGES:][::-1]:
            ok, parts = m.uid("fetch", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if ok != "OK" or not raw:
                continue
            msg = email.message_from_bytes(raw)
            try:
                epoch = email.utils.parsedate_to_datetime(msg.get("Date")).timestamp()
            except Exception:
                epoch = 0
            mid = (msg.get("Message-ID") or f"imap:{uid.decode()}").strip()
            out.append((mid, _decode(msg.get("From", "")), " ".join(_decode(msg.get("Subject", "")).split()),
                        mailbox._text_of(msg), epoch))
    return out


def scan_api(box: mailbox.GmailApiMailbox, days: int):
    svc = box.h._service()
    out = []
    listing = svc.users().messages().list(userId="me", q=GMAIL_QUERY.format(days=days), maxResults=min(MAX_MESSAGES, 500)).execute()
    for m in listing.get("messages", []):
        full = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        out.append(("api:" + m["id"], box.h._header(full, "from"), " ".join(box.h._header(full, "subject").split()),
                    box.h._body(full["payload"]), int(full["internalDate"]) / 1000))
    return out


def _account_email() -> str:
    try:
        p = profile_loader.load()
        return str(p.get("account_email") or (p.get("contact") or {}).get("email") or "")
    except Exception:
        return ""


class MailSync:
    def __init__(self, state_path: Path = STATE, open_box=None, scanner=None):
        self.path = state_path
        self.open_box = open_box or (lambda: mailbox.open_mailbox(_account_email()))
        self.scanner = scanner          # tests: lambda days -> [(id, sender, subject, text, epoch)]
        self.lock = threading.Lock()

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {"seen": list(d.get("seen") or [])[-5000:], "pending": list(d.get("pending") or []),
                        "last": float(d.get("last") or 0)}
        except (OSError, ValueError, TypeError):
            pass
        return {"seen": [], "pending": [], "last": 0.0}

    def _write(self, st: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def _scan(self, days):
        if self.scanner:
            return self.scanner(days)
        box = self.open_box()
        if box is None:
            raise RuntimeError("Gmail is not set up. Add GMAIL_APP_PASSWORD to .env "
                               "(or renew the token with python -m autopilot.gmail_helper).")
        if isinstance(box, mailbox.ImapMailbox):
            return scan_imap(box, days)
        return scan_api(box, days)

    def sync(self, apps: list[dict]) -> dict:
        """Scan new mail, match it to these tracker entries ({id, company, role, status}), and return
        {"updates": [...new...], "pending": [...all waiting...], "checked": iso time} or {"error": ...}."""
        apps = [a for a in apps if isinstance(a, dict) and isinstance(a.get("id"), str)][:2000]
        with self.lock:
            st = self._read()
            days = FIRST_DAYS if not st["last"] else max(2, int((time.time() - st["last"]) / 86400) + 2)
            try:
                mails = self._scan(min(days, FIRST_DAYS))
            except (imaplib.IMAP4.error, OSError) as e:
                return {"error": f"Gmail could not be read: {type(e).__name__}: {str(e)[:150]}", "pending": st["pending"]}
            except Exception as e:
                return {"error": str(e)[:300] if isinstance(e, RuntimeError) else f"Gmail could not be read: {type(e).__name__}",
                        "pending": st["pending"]}
            seen = set(st["seen"])
            updates = []
            for mid, sender, subject, text, epoch in sorted(mails, key=lambda m: m[4]):
                if mid in seen:
                    continue
                seen.add(mid)
                st["seen"].append(mid)
                kind = classify(subject, text)
                if not kind:
                    continue
                app, sure = match(apps, sender, subject, text, kind)
                if not app:
                    continue
                name = re.sub(r"\s*<[^>]*>", "", sender).strip().strip('"') or sender
                updates.append({"id": mid, "app": app["id"], "kind": kind, "sure": sure,
                                "date": datetime.fromtimestamp(epoch).strftime("%Y-%m-%d") if epoch else "",
                                "subject": subject[:200], "from": name[:120]})
            st["pending"].extend(u for u in updates if u["kind"] != "confirmation" or not u["sure"])
            st["pending"] = st["pending"][-300:]
            st["last"] = time.time()
            st["seen"] = st["seen"][-5000:]
            self._write(st)
            return {"updates": updates, "pending": st["pending"], "checked": datetime.now().isoformat(timespec="minutes")}

    def resolve(self, mid: str) -> bool:
        """The user acted on (or dismissed) a suggestion: take it off the list."""
        with self.lock:
            st = self._read()
            before = len(st["pending"])
            st["pending"] = [p for p in st["pending"] if p.get("id") != mid]
            self._write(st)
            return len(st["pending"]) < before
