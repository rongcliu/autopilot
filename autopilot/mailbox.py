"""Reads the user's Gmail for verification and password-reset emails. Read-only.

Two ways in, tried in this order:
  1. IMAP with a Gmail app password: GMAIL_APP_PASSWORD in .env (the address is APPLY_EMAIL there,
     or the profile's account email). App passwords do not expire.
  2. The Gmail API token (.local/apply_desktop/gmail_token.json, made by python -m autopilot.gmail_helper), when it is still valid.
Nothing here prints or logs a password, and no email is changed, moved or marked read (IMAP uses BODY.PEEK).
"""
import email
import email.utils
import html
import imaplib
import importlib.util
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import paths

URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
CODE_RE = re.compile(r"(?<![\d$])(\d{6})(?!\d)")
VERIFY_HINTS = (("activate", "verify", "confirm", "validation"), ("account",))
RESET_HINTS = (("passwordreset", "password-reset", "password_reset", "resetpassword", "reset-password",
                "reset_password", "forgotpassword", "forgot-password", "changepassword"),
               ("reset", "password", "recover"), ("token", "verify", "confirm"))
RESET_WORDS = re.compile(r"reset|forgot|new password|change (?:your )?password|recover", re.I)


def env_value(name: str) -> str | None:
    """One value from .env (project folder), or None. Never logged."""
    try:
        for line in paths.ENV.read_text(encoding="utf-8").splitlines():
            m = re.match(rf"\s*{re.escape(name)}\s*=\s*(.*)$", line)
            if m:
                return m.group(1).strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


def on_portal(url, suffixes):
    """Is this https link on the employer's site? A suffix is ".host" (that host and its subdomains) or
    "host/path" (exactly that host, under that path: one employer on a shared Workday host)."""
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" and host not in ("127.0.0.1", "localhost"):
        return False
    for s in suffixes:
        s = s.lower()
        if "/" in s:
            s_host, s_path = s.split("/", 1)
            if host == s_host and (u.path.lower() + "/").startswith("/" + s_path.rstrip("/") + "/"):
                return True
        elif host == s.lstrip(".") or host.endswith(s if s.startswith(".") else "." + s):
            return True
    return False


def _portal_urls(text, suffixes):
    urls = [html.unescape(u).rstrip(".,;") for u in URL_RE.findall(text)]
    if not suffixes:
        return urls
    return [u for u in urls if on_portal(u, suffixes)]


def find_link(text, suffixes, hint_groups):
    urls = _portal_urls(text, suffixes)
    for hints in hint_groups:
        for u in urls:
            if any(h in u.lower() for h in hints):
                return u
    return None


def extract_verification(text, suffixes, allow_code):
    link = find_link(text, suffixes, VERIFY_HINTS)
    if link:
        return "link", link
    if allow_code:
        m = CODE_RE.search(text)
        if m:
            return "code", m.group(1)
    return None, None


# One-time sign-in / identity codes typed into the application page (Oracle "Confirm Your Identity", etc.).
CODE_WORDS = re.compile(r"one[- ]?time|pass ?code|verification code|verify|security code|confirmation code|"
                        r"access code|sign[- ]?in code|your code|the code|code is|\bcode\b\s*[:：]|\botp\b", re.I)
# A code email must be about a job application, so a bank or shop code that lands at the same moment is never used.
JOB_WORDS = re.compile(r"recruit|talent|career|candidate|applica(?:nt|tion)|hiring|\bjobs?\b", re.I)


def visible_text(text):
    """An email's readable words: no tags, styles, scripts or embedded images (their base64 hides digit runs)."""
    t = re.sub(r"(?is)<(style|script|head|title)\b.*?</\1\s*>", " ", text)
    t = re.sub(r"(?s)<[^>]*>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t))


def extract_code(text, digits=6):
    """The one-time code in an email about a code, or None. The code is the number of the right length that
    comes soonest after a code phrase; a lone number of that length is used when no phrase sits right before it."""
    t = visible_text(text)
    hints = [m.end() for m in CODE_WORDS.finditer(t)]
    if not hints:
        return None
    cands = [(m.start(), m.group(1)) for m in
             re.finditer(rf"(?<![\w$#.,/:+-])(\d{{{digits}}})(?!\d|[.,/:-]\d|\s?%)", t)]
    if not cands:
        return None
    near = [(pos - h, code) for pos, code in cands for h in hints if 0 <= pos - h <= 150]
    if near:
        return min(near)[1]
    return cands[0][1] if len({c for _, c in cands}) == 1 else None


def _compact(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def from_employer(sender, text, employer_words):
    """Does a word of the employer's name or site appear in the sender or the email?"""
    # "domain:adp.com": sent from the site's own domain (ADP, 2026-12-13: "SecurityServices_NoReply@adp.com" names
    # neither the employer nor a job, and "adp" is too short to look for in the text)
    addr = (re.findall(r"@([a-z0-9.-]+)", sender.lower()) or [""])[-1]
    if any(w.startswith("domain:") and (addr == w[7:] or addr.endswith("." + w[7:])) for w in employer_words):
        return True
    blob = _compact(sender + " " + visible_text(text)[:5000])
    return any(len(w) >= 4 and not w.startswith("domain:") and w in blob for w in employer_words)


def about_a_job(sender, text):
    return bool(JOB_WORDS.search(sender + " " + visible_text(text)[:5000]))


def extract_reset(text, suffixes):
    """A password-reset link on the portal's own domain, only from an email that talks about resetting."""
    if not RESET_WORDS.search(text):
        return None
    return find_link(text, suffixes, RESET_HINTS)


class _Base:
    """fetch(since, recipient) -> [(id, sender, text, epoch)] is all a backend supplies."""

    def _poll(self, sent_after, recipient, timeout, pick):
        deadline, seen = time.time() + timeout, set()
        while True:
            for mid, sender, text, epoch in self.fetch(sent_after - 5, recipient):
                if mid in seen or epoch < sent_after - 5:
                    continue
                seen.add(mid)
                got = pick(sender, text)
                if got:
                    return got
            if time.time() >= deadline:
                return None
            time.sleep(5)

    def wait_for_verification(self, sent_after, recipient="", link_suffixes=(), sender_re=None, timeout=180):
        def pick(sender, text):
            kind, value = extract_verification(text, link_suffixes, bool(sender_re and sender_re.search(sender)))
            return (kind, value) if kind else None
        return self._poll(sent_after, recipient, timeout, pick) or (None, None)

    def wait_for_reset(self, sent_after, recipient="", link_suffixes=(), timeout=180):
        """The reset link from an email newer than sent_after, or None on timeout."""
        return self._poll(sent_after, recipient, timeout, lambda s, t: extract_reset(t, link_suffixes))

    def find_code(self, sent_after, digits=6, employer_words=()):
        """One look at the mailbox: the code from the newest code email since sent_after that comes from this
        employer, else from the newest one that is about a job application. None when there is none yet."""
        mails = sorted((m for m in self.fetch(sent_after - 5, "") if m[3] >= sent_after - 5), key=lambda m: -m[3])
        found = [(sender, text, code) for _id, sender, text, _t in mails for code in [extract_code(text, digits)] if code]
        for sender, text, code in found:
            if from_employer(sender, text, employer_words):
                return code
        for sender, text, code in found:
            if about_a_job(sender, text):
                return code
        return None


def _text_of(msg) -> str:
    plain, rich = [], []
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        try:
            body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
        except Exception:
            continue
        (plain if part.get_content_subtype() == "plain" else rich).append(body)
    # html first when present: reset links often appear only as hrefs
    return "\n".join(rich + plain)


class ImapMailbox(_Base):
    def __init__(self, user, app_password):
        self.user, self._pw = user, app_password

    def check(self):
        """Signs in once; raises imaplib.IMAP4.error if the app password is wrong."""
        with imaplib.IMAP4_SSL("imap.gmail.com") as m:
            m.login(self.user, self._pw)

    def fetch(self, since, recipient):
        day = (datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)).strftime("%d-%b-%Y")
        out = []
        with imaplib.IMAP4_SSL("imap.gmail.com") as m:
            m.login(self.user, self._pw)
            for box in ("INBOX", '"[Gmail]/Spam"'):
                if m.select(box, readonly=True)[0] != "OK":
                    continue
                crit = ["SINCE", day] + (["TO", f'"{recipient}"'] if recipient else [])
                ok, data = m.uid("search", None, *crit)
                if ok != "OK":
                    continue
                for uid in data[0].split()[-15:][::-1]:
                    ok, parts = m.uid("fetch", uid, "(BODY.PEEK[])")
                    raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                    if ok != "OK" or not raw:
                        continue
                    msg = email.message_from_bytes(raw)
                    try:
                        epoch = email.utils.parsedate_to_datetime(msg.get("Date")).timestamp()
                    except Exception:
                        epoch = 0
                    out.append((f"{box}:{uid.decode()}", msg.get("From", ""), _text_of(msg), epoch))
        return out


class GmailApiMailbox(_Base):
    def __init__(self, helper):
        self.h = helper

    def wait_for_verification(self, *a, **k):
        return self.h.wait_for_verification(*a, **k)

    def fetch(self, since, recipient):
        svc = self.h._service()
        q = f"after:{int(since)}" + (f" to:{recipient}" if recipient else "")
        out = []
        for m in svc.users().messages().list(userId="me", q=q, maxResults=10).execute().get("messages", []):
            full = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
            out.append((m["id"], self.h._header(full, "from"), html.unescape(self.h._body(full["payload"])),
                        int(full["internalDate"]) / 1000))
        return out


def open_mailbox(account_email: str = ""):
    """The best working mailbox, or None. Never starts an interactive sign-in."""
    app_pw = env_value("GMAIL_APP_PASSWORD")
    if app_pw:
        user = env_value("APPLY_EMAIL") or account_email
        if user:
            return ImapMailbox(user, app_pw.replace(" ", ""))
    token = paths.GMAIL_TOKEN
    try:
        if not json.loads(token.read_text(encoding="utf-8")).get("refresh_token"):
            return None
        from . import gmail_helper
        return GmailApiMailbox(gmail_helper)
    except Exception:
        return None


if __name__ == "__main__":  # python -m autopilot.mailbox : checks that Apply can read Gmail
    box = open_mailbox()
    if not box:
        print("No Gmail access set up. Add GMAIL_APP_PASSWORD to .env.")
    else:
        try:
            got = box.fetch(time.time() - 2 * 86400, "")
            print(f"Gmail works ({type(box).__name__}): read {len(got)} recent emails.")
        except Exception as e:
            print(f"Gmail did not work: {type(e).__name__}: {str(e)[:150]}")
