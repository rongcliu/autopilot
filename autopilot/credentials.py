"""Portal account passwords, stored only on this computer and encrypted with Windows DPAPI.

DPAPI ties the encryption to the user's Windows sign-in: the file .local/apply_desktop/credentials.dat cannot
be read on another computer or by another Windows user. Nothing here is ever printed or logged.
Each new portal account gets its own random password. Accounts made earlier by the account bot used one
shared password from .env; that one is read (never copied anywhere else) to sign in to them.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import secrets
import string
import threading
from datetime import date
from pathlib import Path

from . import paths


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _crypt(data: bytes, protect: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, out = _blob(data), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))  # 0x1 = no UI prompts
    if not ok:
        raise OSError("Windows could not " + ("encrypt" if protect else "decrypt") + " the saved passwords")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def new_password() -> str:
    """16 characters with upper, lower, digit and symbol: passes Workday, iCIMS and Taleo rules."""
    symbols = "!@#$%*?"
    alphabet = string.ascii_letters + string.digits + symbols
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(16))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
                and any(c in symbols for c in pw)):
            return pw


def site_key(host: str) -> str:
    """Workday accounts are per tenant (acme.wd5.myworkdayjobs.com); other portals per host."""
    return (host or "").lower().removeprefix("www.")


class Vault:
    def __init__(self, path: Path = paths.CREDENTIALS):
        self.path = path
        self.lock = threading.Lock()

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(_crypt(self.path.read_bytes(), protect=False).decode("utf-8"))
        except (OSError, ValueError):
            raise OSError("The saved-password file could not be opened on this Windows account.")

    def _write(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(_crypt(json.dumps(data).encode("utf-8"), protect=True))
        os.replace(tmp, self.path)

    def get(self, host: str) -> dict | None:
        with self.lock:
            return self._read().get(site_key(host))

    def put(self, host: str, email: str, password: str, status: str):
        with self.lock:
            data = self._read()
            data[site_key(host)] = {"email": email, "password": password, "status": status,
                                    "date": date.today().isoformat()}
            self._write(data)

    def set_status(self, host: str, status: str):
        with self.lock:
            data = self._read()
            if site_key(host) in data:
                data[site_key(host)]["status"] = status
                self._write(data)

    def sites(self) -> list[tuple[str, str, str]]:
        """(site, status, date) for the Accounts list. No passwords."""
        with self.lock:
            return [(k, v.get("status", ""), v.get("date", "")) for k, v in sorted(self._read().items())]


def legacy_password() -> str | None:
    """The shared password the account bot used (.env, APPLY_PASSWORD), if that file exists."""
    env = paths.ENV
    try:
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*APPLY_PASSWORD\s*=\s*(.*)$", line)
            if m:
                value = m.group(1).strip().strip('"').strip("'")
                return value or None
    except OSError:
        pass
    return None


def legacy_sites() -> set[str]:
    """Sites where the account bot or the Account Helper already made an account (accounts_log.csv)."""
    log = paths.ACCOUNTS_LOG
    out = set()
    try:
        import csv
        with log.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("site") and not str(row.get("status", "")).startswith("needs manual"):
                    out.add(site_key(row["site"]))
    except (OSError, ValueError):
        pass
    return out
