"""Read-only Gmail helper: finds the newest verification email and pulls out a link or a code."""
import base64
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

try:
    from . import paths
except ImportError:   # loaded straight from its file
    import importlib.util as _u
    _s = _u.spec_from_file_location("apply_paths", Path(__file__).with_name("paths.py"))
    paths = _u.module_from_spec(_s); _s.loader.exec_module(paths)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN = paths.GMAIL_TOKEN
CLIENT_SECRET = paths.GMAIL_CLIENT

STRONG_HINTS = ("activate", "verify", "confirm", "validation")
WEAK_HINTS = ("account",)
CODE_RE = re.compile(r"(?<![\d$])(\d{6})(?!\d)")
URL_RE = re.compile(r"https?://[^\s\"'<>)]+")


def _service():
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def _body(payload):
    """Flatten a Gmail message payload into text (prefers text/plain, falls back to html)."""
    plain, html = [], []

    def walk(part):
        data = part.get("body", {}).get("data")
        mime = part.get("mimeType", "")
        if data:
            text = base64.urlsafe_b64decode(data).decode("utf-8", "ignore")
            (plain if mime == "text/plain" else html).append(text)
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    return "\n".join(plain) if plain else "\n".join(html)


def _header(full, name):
    for h in full.get("payload", {}).get("headers", []) or []:
        if h.get("name", "").lower() == name:
            return h.get("value", "")
    return ""


def extract(text, link_suffixes=(), allow_code=True):
    """Pull a verification link (only on the portal's own domains) or, when allowed, a 6-digit code."""
    urls = [u.rstrip(".,") for u in URL_RE.findall(text)]
    if link_suffixes:
        def on_portal(u):
            host = (urlparse(u).hostname or "").lower()
            return any(host == s.lstrip(".") or host.endswith(s) for s in link_suffixes)
        urls = [u for u in urls if on_portal(u)]
    for hints in (STRONG_HINTS, WEAK_HINTS):
        for u in urls:
            if any(h in u.lower() for h in hints):
                return "link", u
    if not allow_code:
        return None, None
    code = CODE_RE.search(text)
    return ("code", code.group(1)) if code else (None, None)


def wait_for_verification(sent_after: float, recipient: str = "", link_suffixes=(), sender_re=None, timeout: int = 180):
    """Poll Gmail until a verification email for this portal, newer than `sent_after` (epoch secs), arrives.

    Only links on `link_suffixes` (the portal's domains, e.g. ".myworkdayjobs.com") are taken, so an unrelated
    email that arrives meanwhile is never opened. A 6-digit code is taken only from a sender matching `sender_re`.
    Returns ("link", url), ("code", "123456"), or (None, None) on timeout.
    """
    svc = _service()
    query = f"after:{int(sent_after) - 5}"
    if recipient:
        query += f" to:{recipient}"
    deadline = time.time() + timeout
    seen = set()
    while time.time() < deadline:
        msgs = svc.users().messages().list(userId="me", q=query, maxResults=10).execute().get("messages", [])
        for m in msgs:
            if m["id"] in seen:
                continue
            seen.add(m["id"])
            full = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
            if int(full["internalDate"]) / 1000 < sent_after - 5:
                continue
            sender = _header(full, "from")
            trusted = bool(sender_re.search(sender)) if sender_re else False
            kind, value = extract(_body(full["payload"]), link_suffixes, allow_code=trusted)
            if kind:
                return kind, value
        time.sleep(5)
    return None, None


if __name__ == "__main__":  # python -m autopilot.gmail_helper : run once to sign in to Gmail and save the token
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    _service()
    print(f"Gmail connected. Token saved to {TOKEN}.")
