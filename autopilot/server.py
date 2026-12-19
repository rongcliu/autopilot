"""The window, as a local web page: a small server on 127.0.0.1 that runs the Runner on a background thread.

    python -m autopilot                 start (or reuse) the server and open the window
    python -m autopilot --no-window     server only (tests, the preview pane)

Only this PC can reach it (127.0.0.1), every API call needs the token baked into the page, and the Host
header must be ours, so other websites open in Chrome cannot start or steer a run.
The tracker (sidebar) lives in the page's localStorage; the server only runs applications.
"""
import argparse
import csv
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import answers as answers_mod
from . import job_search
from . import claude_cli, credentials, drafts, gcal, mail_status, paths, profile_loader, run_resume, tailor
from .runner import ats_of, host_of, unwrap_url
from .worker import Worker

WEB = Path(__file__).parent / "web"
PORT = 47615
STATIC = {"app.js": "text/javascript", "style.css": "text/css", "icon.svg": "image/svg+xml",
          "fonts/roboto.woff2": "font/woff2", "fonts/inter.woff2": "font/woff2", "fonts/hack-regular.woff2": "font/woff2", "fonts/hack-bold.woff2": "font/woff2"}
IMPORT_FILE = paths.LOCAL / "import" / "tracker.json"   # one-time tracker import, picked up by the page
NEW_JOBS = paths.LOCAL / "new_jobs.json"                 # roles scrapling_jobs/watch_jobs.py found; the page adds them as Saved
EMBEDDED = re.compile(r"(?i)^job application for (.+) at (.+)$")
BACKUP_DIR = paths.LOCAL / "backups"                   # a copy of the tracker, one file per day
EXPORT_DIR = paths.LOCAL / "exports"                   # CSV exports of the tracker
BACKUP_KEEP = 30
MAIL_STATE = mail_status.STATE                         # Gmail status sync: handled emails, suggestions
DRAFTS_STATE = drafts.STATE                            # which postings have drafted answers
BACKUP_NAME = re.compile(r"tracker-\d{4}-\d{2}-\d{2}\.json")


def open_copy(pdf: Path, views: Path):
    """Open a throwaway copy of a resume PDF. A viewer such as Acrobat locks the file it shows, and the app
    must stay able to rebuild the original. Each copy gets its own folder so the file keeps its name."""
    for old in views.glob("*"):
        shutil.rmtree(old, ignore_errors=True)      # a copy still open in a viewer stays until a later time
    folder = views / secrets.token_hex(4)
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / pdf.name
    shutil.copyfile(pdf, copy)
    if hasattr(os, "startfile"):
        os.startfile(copy)


class Hub:
    """Every update from the runner, numbered, so the page can long-poll for what it has not seen."""

    def __init__(self):
        self.cond = threading.Condition()
        self.events, self.seq = [], 0
        self.run_id, self.run_start = 0, 0
        self.paused = False

    def put(self, ev):
        ev = json.loads(json.dumps(ev, default=str))
        with self.cond:
            self.seq += 1
            ev["seq"], ev["run"] = self.seq, self.run_id
            t = ev.get("type")
            if t == "pause":
                self.paused = True
            elif t in ("resumed", "done", "stopped", "parked", "error", "finished"):
                self.paused = False
            self.events.append(ev)
            del self.events[:-3000]
            self.cond.notify_all()

    def new_run(self, url, dry):
        with self.cond:
            self.run_id += 1
            self.run_start = self.seq + 1
        self.put({"type": "start", "url": url, "dry": dry})

    def since(self, after, timeout):
        with self.cond:
            self.cond.wait_for(lambda: self.seq > after, timeout=timeout)
            return [e for e in self.events if e["seq"] > after], self.seq


class App:
    def __init__(self, port=PORT, worker=None, store=None, idle_exit=0, drafter=None, mail=None):
        self.port = port
        self.token = secrets.token_urlsafe(18)
        self.hub = Hub()
        self.store = store or answers_mod.AnswerStore()
        self.worker = worker or Worker(self.hub.put, self.store, credentials.Vault())
        self.worker.emit = self.worker.runner.emit = self.hub.put
        self.drafter = drafter or drafts.Drafter(self.store, claude_command=getattr(self.worker.runner, "claude_command", None),
                                                 state_path=DRAFTS_STATE)
        self.mail = mail or mail_status.MailSync(state_path=MAIL_STATE)
        self.gcal = gcal.Calendar()                      # read-only Google Calendar (secret iCal address)
        self.tailor = tailor.Tailor(claude_command=getattr(self.worker.runner, "claude_command", None),
                                    fetch=drafts.fetch_posting)
        self.worker.runner.tailor = self.tailor
        job_search.signed_search = self.worker.linkedin_signed   # LinkedIn's signed-in search (The user's choice)
        self.claude = "Checking Claude..."
        self.last_seen = time.monotonic()
        self.idle_exit = idle_exit
        self.httpd = None
        self.window = None            # the pywebview window, when there is one
        self.done = threading.Event()
        threading.Thread(target=self._check_claude, daemon=True).start()

    def _check_claude(self):
        try:
            self.claude = claude_cli.auth_status()
        except Exception as e:
            self.claude = f"Claude check failed: {e}"

    # ---------- api ----------
    def status(self):
        profile_error, networks = "", []
        try:
            networks = profile_loader.networks(profile_loader.load())
        except profile_loader.ProfileError as e:
            profile_error = str(e)
        review, answers_error = 0, ""
        try:
            self.store.load()
            review = sum(1 for _, e in self.store.rows() if e.get("review"))
        except answers_mod.AnswersError as e:
            answers_error = str(e)
        warnings = list(getattr(self.store, "warnings", []))
        return {"busy": self.worker.busy(), "paused": self.hub.paused, "seq": self.hub.seq,
                "run": self.hub.run_id, "run_start": self.hub.run_start, "claude": self.claude,
                "profile_error": profile_error, "networks": networks, "answers_error": answers_error, "review": review,
                "warnings": warnings}

    def run(self, body):
        url = str(body.get("url") or "").strip()
        dry = bool(body.get("dry"))
        if self.worker.busy():
            if self.hub.paused:
                return 409, {"error": "An application is waiting for you. Press Continue or Stop first."}
            return 409, {"error": "An application is already running."}
        if not url.lower().startswith(("http://", "https://")):
            return 400, {"error": "That does not look like a link. Paste the full address, starting with https://"}
        try:
            profile_loader.load()
        except profile_loader.ProfileError as e:
            return 400, {"error": f"Your profile needs fixing first. {e}"}
        if not self.worker.start(url, dry, before=lambda: self.hub.new_run(url, dry)):
            return 409, {"error": "An application is already running."}
        return 200, {"ok": True, "run": self.hub.run_id}

    def history(self):
        hist = []
        if paths.HISTORY.exists():
            try:
                hist = json.loads(paths.HISTORY.read_text(encoding="utf-8"))
            except ValueError:
                hist = []
        out = []
        for h in hist if isinstance(hist, list) else []:
            if not isinstance(h, dict):
                continue
            company, role = str(h.get("company") or ""), str(h.get("role") or "")
            m = EMBEDDED.match(role)
            if m:
                role, company = m.group(1), m.group(2)
            url = str(h.get("url") or "")
            link = unwrap_url(url) if url else ""
            if company and "." in company and " " not in company:  # a host name, not a company
                company = ""
            out.append({**h, "company": company, "role": role, "link": link,
                        "ats": h.get("ats") or ats_of(link)})
        return out

    def answers(self):
        self.store.load()
        src = {"claude": "AI", "typed": "You typed", "next": "On the page", "you": "You edited", "file": "File"}
        issues = self.store.health()
        return [{"key": k, "issues": issues.get(k, []), "q": e.get("q", ""), "v": e.get("v", ""), "from": src.get(e.get("src"), e.get("src") or ""),
                 "review": bool(e.get("review")),
                 "scope": e.get("company") or ("exact question" if e.get("essay") else "any employer")}
                for k, e in self.store.rows()]

    def accounts(self):
        """Every site with a saved sign-in: status and date, never the password."""
        try:
            sites = self.worker.runner.vault.sites()
        except OSError as e:
            return 500, {"error": str(e)}
        bad = ("sign-in failed", "exists, password unknown", "creating")
        return 200, {"accounts": [{"site": s, "status": st, "date": d, "attention": st in bad} for s, st, d in sites]}

    def unknown_fields(self):
        """The fix list: which labels stopped runs most often, newest first."""
        counts, last = {}, {}
        try:
            lines = paths.UNKNOWN_FIELDS.read_text(encoding="utf-8").splitlines()[-2000:]
        except OSError:
            lines = []
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            for f in e.get("fields") or []:
                key = (str(f.get("label") or "(unnamed field)"), str(e.get("ats") or e.get("host") or ""))
                counts[key] = counts.get(key, 0) + 1
                last[key] = str(e.get("at") or "")
        rows = [{"label": k[0], "where": k[1], "times": n, "last": last[k]} for k, n in counts.items()]
        rows.sort(key=lambda r: (-r["times"], r["last"]), reverse=False)
        return {"fields": rows[:200]}

    def answer_action(self, action, body):
        key = str(body.get("key") or "")
        self.store.load()
        if key not in self.store.entries:
            return 404, {"error": "That answer is gone. Reload the list."}
        if action == "approve":
            self.store.approve(key)
        elif action == "update":
            value = str(body.get("value") or "").strip()
            if not value:
                return 400, {"error": "An empty answer cannot be saved. Use Delete instead."}
            self.store.update(key, value)
        elif action == "delete":
            self.store.delete(key)
        return 200, {"ok": True}

    def drafts(self, action, body):
        """Answers drafted before a run (drafts.py): ask for them, or see them for some tracker entries."""
        jobs = body.get("jobs")
        if not isinstance(jobs, list):
            return 400, {"error": "bad request"}
        if action == "request":
            return 200, {"queued": self.drafter.request(jobs, again=bool(body.get("again")))}
        return 200, {"jobs": self.drafter.status(jobs)}

    def approve_many(self, body):
        keys = body.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            return 400, {"error": "bad request"}
        self.store.load()
        with self.store.lock:
            done = 0
            for k in keys:
                if k in self.store.entries and self.store.entries[k].pop("review", None) is not None:
                    done += 1
            if done:
                self.store.save()
        return 200, {"ok": True, "approved": done}

    # ---------- tracker backups and exports (the tracker itself lives in the page's localStorage) ----------
    def backup(self, body):
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("apps"), list):
            return 400, {"error": "Not a tracker."}
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        path = BACKUP_DIR / f"tracker-{date.today():%Y-%m-%d}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        for old in sorted(p for p in BACKUP_DIR.iterdir() if BACKUP_NAME.fullmatch(p.name))[:-BACKUP_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        return 200, {"ok": True, "name": path.name}

    def backups(self):
        out = []
        if BACKUP_DIR.exists():
            for p in sorted((p for p in BACKUP_DIR.iterdir() if BACKUP_NAME.fullmatch(p.name)), reverse=True):
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                out.append({"name": p.name, "day": p.name[8:18], "apps": len(d.get("apps") or []),
                            "people": len(d.get("people") or [])})
        return out

    def load_backup(self, body):
        name = str(body.get("name") or "")
        path = BACKUP_DIR / name
        if not BACKUP_NAME.fullmatch(name) or not path.exists():
            return 404, {"error": "That backup is not there any more."}
        try:
            return 200, {"data": json.loads(path.read_text(encoding="utf-8"))}
        except ValueError:
            return 400, {"error": "That backup file is not valid JSON."}

    def export(self, body):
        sheets = body.get("sheets")
        if not isinstance(sheets, dict) or not sheets:
            return 400, {"error": "Nothing to export."}
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        written = []
        for name, rows in sheets.items():
            if not re.fullmatch(r"[a-z]{1,30}", str(name)) or not isinstance(rows, list):
                return 400, {"error": "bad request"}
            buf = io.StringIO()
            w = csv.writer(buf)
            for row in rows:
                if isinstance(row, list):
                    # a leading = + - @ would run as a formula in Excel
                    w.writerow(["'" + c if c[:1] in "=+-@" else c for c in (str(x if x is not None else "") for x in row)])
            path = EXPORT_DIR / f"{name}-{date.today():%Y-%m-%d}.csv"
            path.write_text(buf.getvalue(), encoding="utf-8-sig")   # BOM: Excel reads it as UTF-8
            written.append(path.name)
        self._reveal(EXPORT_DIR)
        return 200, {"ok": True, "files": written, "folder": str(EXPORT_DIR)}

    @staticmethod
    def _reveal(folder):
        if hasattr(os, "startfile"):
            try:
                os.startfile(folder)
            except OSError:
                pass

    def resolve(self, body):
        url = str(body.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return 400, {"error": "That does not look like a link."}
        target = unwrap_url(url)
        job = re.search(r"/jobs/view/(\d+)", target)
        return 200, {"url": url, "target": target, "host": host_of(target), "ats": ats_of(target),
                     "linkedin": host_of(target).endswith("linkedin.com"), "job_id": job.group(1) if job else ""}

    def open_thing(self, body):
        what = body.get("what")
        try:
            if what == "url":
                url = body.get("url")
                # Accept only the canonical people search produced by URLSearchParams.
                if not isinstance(url, str) or not re.fullmatch(
                    r"https://www\.linkedin\.com/search/results/people/\?keywords=(?:[a-zA-Z0-9*+._-]|%[0-9A-Fa-f]{2})+",
                    url
                ):
                    return 400, {"error": "Choose a LinkedIn people search."}
                if not webbrowser.open(url):
                    return 500, {"error": "Could not open the default browser."}
            elif what == "profile":
                os.startfile(paths.PROFILE)
            elif what == "answers" and paths.ANSWERS.exists():
                os.startfile(paths.ANSWERS)
            elif what == "web":
                # an application's posting or program page, in the default browser (never inside the app window)
                url = body.get("url")
                if not isinstance(url, str) or len(url) > 2000 or not re.fullmatch(r"https?://[^\s\\]+", url) or not host_of(url):
                    return 400, {"error": "That is not a web link."}
                if not webbrowser.open(url):
                    return 500, {"error": "Could not open the default browser."}
            elif what == "backups":
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                os.startfile(BACKUP_DIR)
            elif what == "run_resume":
                # the exact resume file one application uploaded, in Word
                try:
                    run_resume.open_in_word(str(body.get("id") or ""))
                except FileNotFoundError as e:
                    return 404, {"error": str(e)}
            elif what == "log":
                name = str(body.get("name") or "")
                f = paths.RUNS / name
                if not re.fullmatch(r"[\w.-]+\.json", name) or not f.exists():
                    return 404, {"error": "That log file is not there any more."}
                os.startfile(f)
            else:
                return 400, {"error": "Nothing to open."}
        except OSError as e:
            return 500, {"error": str(e)}
        return 200, {"ok": True}

    def tailor_action(self, action, body):
        """The resume tailor: get / make / edit / approve / discard / open. Nothing is uploaded until the user approves."""
        t = self.tailor
        try:
            if action == "get":
                return 200, {"resume": t.get(str(body.get("url") or ""))}
            if action == "summary":
                return 200, {"tailored": t.summary()}
            if action == "master-get":
                return 200, {"master": t.master_get()}
            if action == "master-build":
                return 200, {"master": t.master_build(str(body.get("tex") or ""))}
            if action == "chat":
                history = body.get("history") if isinstance(body.get("history"), list) else []
                return 200, {"chat": t.chat(str(body.get("tex") or ""), str(body.get("message") or ""), history)}
            if action == "master-save":
                return 200, {"master": t.master_save(str(body.get("tex") or ""))}
            if action == "master-reset":
                return 200, {"master": t.master_reset()}
            if action == "versions":
                return 200, {"versions": t.versions()}
            if action == "v-uses":
                return 200, {"uses": t.version_uses()}
            if action == "v-get":
                return 200, {"master": t.version_get(str(body.get("id") or ""))}
            if action == "v-save":
                return 200, {"master": t.version_save(str(body.get("tex") or ""), str(body.get("id") or ""), str(body.get("name") or ""))}
            if action == "v-main":
                return 200, t.version_main(str(body.get("id") or ""))
            if action == "v-rename":
                return 200, t.version_rename(str(body.get("id") or ""), str(body.get("name") or ""))
            if action == "v-delete":
                return 200, t.version_delete(str(body.get("id") or ""))
            if action == "master-open":
                pdf = t.dir / "_master" / tailor.PDF_NAME
                if not pdf.exists():
                    return 404, {"error": "Build the resume first."}
                open_copy(pdf, t.dir / "_view")
                return 200, {"ok": True}
            if action == "make":
                bullets = "light" if body.get("bullets") == "light" else "keep"
                job = {k: str(body.get(k) or "")[:2000] for k in ("url", "company", "role", "grad")}
                return 200, {"resume": t.make({**job, "bullets": bullets})}
            rid = str(body.get("id") or "")
            if action == "edit":
                edits = {k: body[k] for k in ("grad", "lines", "tex") if k in body}
                return 200, {"resume": t.edit(rid, edits)}
            if action == "approve":
                return 200, {"resume": t.approve(rid, "all" if body.get("scope") == "all" else "job")}
            if action == "discard":
                return 200, t.discard(rid)
            if action == "open":
                t._entry(rid)
                pdf = t.dir / rid / tailor.PDF_NAME
                if not pdf.exists():
                    return 404, {"error": "Build the resume first."}
                open_copy(pdf, t.dir / "_view")
                return 200, {"ok": True}
        except tailor.TailorError as e:
            return 400, {"error": str(e)}
        return 404, {"error": "not found"}

    def check_profile(self):
        try:
            profile_loader.load()
            return 200, {"ok": True, "text": "profile.yaml looks good."}
        except profile_loader.ProfileError as e:
            return 200, {"ok": False, "text": str(e)}

    # ---------- life cycle ----------
    def serve(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
                data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True   # the window reloaded or closed mid-reply: nothing to do

            def _host_ok(self):
                return self.headers.get("Host", "") in (f"127.0.0.1:{app.port}", f"localhost:{app.port}")

            def _api_ok(self):
                return self._host_ok() and secrets.compare_digest(self.headers.get("X-AutoPilot-Token", ""), app.token)

            def do_GET(self):
                u = urlparse(self.path)
                if u.path == "/api/hello":  # lets a second launch find this one
                    return self._send(200, {"app": "apply"})
                if not self._host_ok():
                    return self._send(403, {"error": "forbidden"})
                if u.path == "/api/focus":  # a second launch asks this window to come forward
                    if app.window:
                        try:
                            app.window.restore()
                            app.window.show()
                        except Exception:
                            pass
                    return self._send(200, {"ok": bool(app.window)})
                if u.path in ("/", "/index.html"):
                    html = (WEB / "index.html").read_text(encoding="utf-8").replace("__APPLY_TOKEN__", app.token)
                    return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {
                        "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                   "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"})
                if u.path.startswith("/static/") and u.path[8:] in STATIC:
                    return self._send(200, (WEB / u.path[8:]).read_bytes(), STATIC[u.path[8:]])
                if not u.path.startswith("/api/"):
                    return self._send(404, {"error": "not found"})
                if not self._api_ok():
                    return self._send(403, {"error": "forbidden"})
                app.last_seen = time.monotonic()
                q = parse_qs(u.query)
                try:
                    if u.path == "/api/status":
                        return self._send(200, app.status())
                    if u.path == "/api/events":
                        after = int((q.get("after") or ["0"])[0])
                        wait = min(float((q.get("wait") or ["20"])[0]), 25)
                        events, seq = app.hub.since(after, wait)
                        app.last_seen = time.monotonic()
                        return self._send(200, {"events": events, "seq": seq})
                    if u.path == "/api/calendar":
                        return self._send(200, app.gcal.events())
                    if u.path == "/api/history":
                        return self._send(200, {"runs": app.history()})
                    if u.path == "/api/answers":
                        return self._send(200, {"answers": app.answers()})
                    if u.path == "/api/import":
                        data = None
                        if IMPORT_FILE.exists():
                            try:
                                data = json.loads(IMPORT_FILE.read_text(encoding="utf-8"))
                            except ValueError:
                                return self._send(400, {"error": "The tracker import file is not valid JSON."})
                        return self._send(200, {"data": data})
                    if u.path == "/api/new_jobs":
                        try:
                            jobs = json.loads(NEW_JOBS.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            jobs = []
                        return self._send(200, {"jobs": jobs if isinstance(jobs, list) else []})
                    if u.path == "/api/profile/check":
                        return self._send(*app.check_profile())
                    if u.path == "/api/backups":
                        return self._send(200, {"backups": app.backups()})
                    if u.path == "/api/accounts":
                        return self._send(*app.accounts())
                    if u.path == "/api/unknown_fields":
                        return self._send(200, app.unknown_fields())
                except answers_mod.AnswersError as e:
                    return self._send(400, {"error": str(e)})
                except Exception as e:
                    return self._send(500, {"error": f"{type(e).__name__}: {e}"})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                u = urlparse(self.path)
                if not self._api_ok():
                    return self._send(403, {"error": "forbidden"})
                app.last_seen = time.monotonic()
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._send(400, {"error": "bad request"})
                try:
                    if u.path == "/api/jobspy/search":
                        return self._send(*job_search.search(body))
                    if u.path == "/api/jobspy/description":
                        return self._send(*job_search.description(body))
                    if u.path == "/api/jobspy/descriptions":
                        return self._send(*job_search.saved_descriptions(body))
                    if u.path == "/api/run":
                        return self._send(*app.run(body))
                    if u.path == "/api/continue":
                        if not app.hub.paused:
                            return self._send(409, {"error": "Nothing is waiting for you."})
                        app.worker.resume()
                        return self._send(200, {"ok": True})
                    if u.path == "/api/teach":   # the run log's teach box: answer one field and remember how
                        row_id, frame = body.get("id"), body.get("frame")
                        question, instruction = body.get("question"), body.get("instruction")
                        if not all(isinstance(x, str) for x in (question, instruction)) or not isinstance(frame, (str, type(None))) \
                                or not (row_id is None or (isinstance(row_id, int) and not isinstance(row_id, bool))):
                            return self._send(400, {"error": "bad request"})
                        if app.worker.busy() and not app.hub.paused:
                            return self._send(409, {"error": "AutoPilot is filling right now. Teach it when the run pauses or ends."})
                        return self._send(*app.worker.teach(row_id, frame or "", question, instruction))
                    if u.path == "/api/park":
                        if not app.hub.paused:
                            return self._send(409, {"error": "Nothing is waiting for you."})
                        app.worker.park()
                        return self._send(200, {"ok": True})
                    if u.path == "/api/show_run":
                        url = body.get("url")
                        if not isinstance(url, str) or not url:
                            return self._send(400, {"error": "bad request"})
                        return self._send(200, {"shown": app.worker.show_run(url)})
                    if u.path == "/api/close_run":
                        urls = [u2 for u2 in body.get("urls") or [] if isinstance(u2, str) and u2][:20]
                        return self._send(200, {"closed": app.worker.close_run(urls)})
                    if u.path == "/api/stop":
                        app.worker.stop()
                        return self._send(200, {"ok": True})
                    if u.path == "/api/resolve":
                        return self._send(*app.resolve(body))
                    if u.path == "/api/mail/sync":   # read-only Gmail scan; never sends or changes mail
                        apps = body.get("apps")
                        if not isinstance(apps, list):
                            return self._send(400, {"error": "bad request"})
                        return self._send(200, app.mail.sync(apps))
                    if u.path == "/api/mail/resolve":
                        return self._send(200, {"ok": app.mail.resolve(str(body.get("id") or ""))})
                    if u.path in ("/api/drafts/request", "/api/drafts/status"):
                        return self._send(*app.drafts(u.path[12:], body))
                    if u.path == "/api/answers/approve_many":
                        return self._send(*app.approve_many(body))
                    if u.path == "/api/backup":
                        return self._send(*app.backup(body))
                    if u.path == "/api/backup/load":
                        return self._send(*app.load_backup(body))
                    if u.path == "/api/export":
                        return self._send(*app.export(body))
                    if u.path.startswith("/api/answers/") and u.path[13:] in ("approve", "update", "delete"):
                        return self._send(*app.answer_action(u.path[13:], body))
                    if u.path == "/api/import/done":
                        if IMPORT_FILE.exists():
                            IMPORT_FILE.replace(IMPORT_FILE.with_name(f"tracker.imported.{int(time.time())}.json"))
                        return self._send(200, {"ok": True})
                    if u.path == "/api/open":
                        return self._send(*app.open_thing(body))
                    if u.path == "/api/run_resume/preview":
                        try:
                            return self._send(200, run_resume.preview(str(body.get("id") or ""), app.tailor))
                        except FileNotFoundError as e:
                            return self._send(404, {"error": str(e)})
                    if u.path.startswith("/api/tailor/") and u.path[12:] in ("get", "summary", "make", "edit", "approve", "discard", "open", "master-get", "master-build", "master-save", "master-open", "master-reset", "versions", "v-uses", "v-get", "v-save", "v-main", "v-rename", "v-delete", "chat"):
                        return self._send(*app.tailor_action(u.path[12:], body))
                except answers_mod.AnswersError as e:
                    return self._send(400, {"error": str(e)})
                except Exception as e:
                    return self._send(500, {"error": f"{type(e).__name__}: {e}"})
                return self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        if self.idle_exit:
            threading.Thread(target=self._idle_watch, daemon=True).start()
        return self.httpd

    def _idle_watch(self):
        """Quit when the window has been closed for a while and nothing is running."""
        while True:
            time.sleep(10)
            if time.monotonic() - self.last_seen > self.idle_exit and not self.worker.busy():
                self.shutdown()
                return

    def shutdown(self):
        try:
            self.worker.stop()
            self.worker.close()
        finally:
            if self.httpd:
                threading.Thread(target=self.httpd.shutdown, daemon=True).start()
            self.done.set()


def already_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == "apply"
    except Exception:
        return False


VIEW_FILE = paths.LOCAL / "view.json"     # zoom and transparency, so the window opens the way it was left
BASE_W, BASE_H = 1160, 720                 # window size at 100% zoom (logical pixels)


class WindowApi:
    """What the page may ask of its own window (exposed as window.pywebview.api).
    The window has a set size: zoom scales the page and the window together, like a browser's zoom."""

    def __init__(self):
        self._window, self._hwnd = None, 0
        self.zoom, self.opacity = 1.0, 0.92
        try:
            v = json.loads(VIEW_FILE.read_text(encoding="utf-8"))
            self.zoom, self.opacity = self._clamp(v.get("zoom", 1.0), v.get("opacity", 0.92))
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    @staticmethod
    def _clamp(zoom, opacity):
        return min(max(float(zoom), 0.5), 1.5), min(max(float(opacity), 0.6), 1.0)

    def minimize(self):
        self._window.minimize()

    def flash(self):
        """Flash the taskbar button until the window comes to the front (a run needs the user)."""
        if not self._hwnd:
            return False
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), self._hwnd, 0x3 | 0xC, 0, 0)   # FLASHW_ALL | FLASHW_TIMERNOFG
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        return True

    def close(self):
        self._window.destroy()

    def _metrics(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        work, rect = wintypes.RECT(), wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
        user32.GetWindowRect(self._hwnd, ctypes.byref(rect))
        scale = (user32.GetDpiForWindow(self._hwnd) or 96) / 96
        return user32, work, rect, scale

    def _max_zoom(self):
        if not self._hwnd:
            return 1.5
        _, work, _, scale = self._metrics()
        fit = min((work.right - work.left - 24) / (BASE_W * scale), (work.bottom - work.top - 24) / (BASE_H * scale))
        return round(max(0.5, min(1.5, fit)), 2)

    def get_view(self):
        return {"zoom": min(self.zoom, self._max_zoom()), "opacity": self.opacity, "max_zoom": self._max_zoom()}

    def set_shape(self, rects, page_w):
        """Clip the window to the page's floating panels (and any open dialog), so the space around and between
        them is not part of the window at all: the desktop shows there, and clicks go through to it.
        rects: [[x, y, w, h, radius], ...] in page pixels; page_w: the page's width in page pixels."""
        if not self._hwnd or not rects or not page_w:
            return False
        import ctypes
        from ctypes import wintypes
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        HRGN = ctypes.c_void_p                                 # handles are pointer-sized: keep them whole
        gdi32.CreateRectRgn.restype = gdi32.CreateRoundRectRgn.restype = HRGN
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        gdi32.CombineRgn.argtypes = [HRGN, HRGN, HRGN, ctypes.c_int]
        gdi32.DeleteObject.argtypes = [HRGN]
        user32.SetWindowRgn.argtypes = [wintypes.HWND, HRGN, wintypes.BOOL]
        rect = wintypes.RECT()
        user32.GetWindowRect(self._hwnd, ctypes.byref(rect))
        k = (rect.right - rect.left) / float(page_w)          # page pixels to screen pixels (zoom and DPI)
        region = gdi32.CreateRectRgn(0, 0, 0, 0)
        for x, y, w, h, r in rects:
            if w <= 0 or h <= 0:
                continue
            d = max(0, int(round(2 * r * k)))
            part = gdi32.CreateRoundRectRgn(int(round(x * k)), int(round(y * k)),
                                            int(round((x + w) * k)) + 1, int(round((y + h) * k)) + 1, d, d)
            gdi32.CombineRgn(region, region, part, 2)        # RGN_OR
            gdi32.DeleteObject(part)
        if not user32.SetWindowRgn(self._hwnd, region, True):  # the window owns the region from here on
            gdi32.DeleteObject(region)
            return False
        self._no_frame()
        return True

    def _no_frame(self):
        """Windows draws its own dark frame (the window's glass sheet, border and shadow) across the whole window
        rectangle, under the page. With the window cut to the panels that frame showed as a gray box around them:
        turn it off. Done once, after the first shape is set, so a window that never gets a shape keeps its frame."""
        if getattr(self, "_frame_off", False):
            return
        self._frame_off = True
        try:
            import ctypes
            dwm = ctypes.windll.dwmapi

            class MARGINS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]
            dwm.DwmExtendFrameIntoClientArea(self._hwnd, ctypes.byref(MARGINS(0, 0, 0, 0)))            # no glass sheet
            dwm.DwmSetWindowAttribute(self._hwnd, 2, ctypes.byref(ctypes.c_int(1)), 4)    # NCRENDERING_POLICY: disabled
            dwm.DwmSetWindowAttribute(self._hwnd, 33, ctypes.byref(ctypes.c_int(1)), 4)   # corners: do not round
            dwm.DwmSetWindowAttribute(self._hwnd, 34, ctypes.byref(ctypes.c_uint(0xFFFFFFFE)), 4)  # border: none
            dwm.DwmSetWindowAttribute(self._hwnd, 38, ctypes.byref(ctypes.c_int(1)), 4)   # SYSTEMBACKDROP_TYPE: none (pywebview turns on Mica, drawn over the whole rect, ignoring the shape)
        except Exception:
            pass
        self._not_layered()

    def _not_layered(self):
        """A layered window (the see-through setting) is drawn whole: Windows clips only its clicks to the shape,
        which left a gray box around the panels. Drop the layered style once the window is cut to shape, so the
        shape clips what is drawn too. The panels' frosted glass comes from the page's own backdrop, not from this."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(self._hwnd, -20)
            if style & 0x80000:
                user32.SetWindowLongW(self._hwnd, -20, style & ~0x80000)
                user32.RedrawWindow(self._hwnd, None, None, 0x0001 | 0x0004 | 0x0080 | 0x0400)    # repaint all
        except Exception:
            pass

    def _backdrop_off(self):
        """pywebview sets Mica again on a Windows theme change; keep it off while the window is cut to shape."""
        try:
            import ctypes
            dwm = ctypes.windll.dwmapi
            v = ctypes.c_int(0)
            dwm.DwmGetWindowAttribute(self._hwnd, 38, ctypes.byref(v), 4)
            if v.value != 1:
                dwm.DwmSetWindowAttribute(self._hwnd, 38, ctypes.byref(ctypes.c_int(1)), 4)
        except Exception:
            pass

    def clear_shape(self):
        if self._hwnd:
            import ctypes
            ctypes.windll.user32.SetWindowRgn(self._hwnd, None, True)
        return True

    def set_view(self, zoom, opacity):
        self.zoom, self.opacity = self._clamp(zoom, opacity)
        try:
            VIEW_FILE.write_text(json.dumps({"zoom": self.zoom, "opacity": self.opacity}), encoding="utf-8")
        except OSError:
            pass
        self.apply()
        return self.get_view()

    def apply(self, center_on_screen=False):
        """Size the window for the zoom (kept on screen, same center), set the page zoom and the see-through level."""
        if not self._hwnd:
            return
        user32, work, rect, scale = self._metrics()
        zoom = min(self.zoom, self._max_zoom())
        w, h = int(BASE_W * scale * zoom), int(BASE_H * scale * zoom)
        if center_on_screen:
            cx, cy = (work.left + work.right) // 2, (work.top + work.bottom) // 2
        else:
            cx, cy = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        x = min(max(cx - w // 2, work.left), work.right - w)
        y = min(max(cy - h // 2, work.top), work.bottom - h)
        user32.SetWindowPos(self._hwnd, 0, x, y, w, h, 0x0004 | 0x0010)   # no z-order change, no activate
        if getattr(self, "_frame_off", False):
            self._not_layered()            # cut to the panels' shape: see _no_frame
        else:
            user32.SetWindowLongW(self._hwnd, -20, user32.GetWindowLongW(self._hwnd, -20) | 0x80000)  # layered
            user32.SetLayeredWindowAttributes(self._hwnd, 0, int(round(255 * self.opacity)), 2)        # alpha
        try:
            from System import Action
            form = self._window.native
            form.Invoke(Action(lambda: setattr(form.webview, "ZoomFactor", float(zoom))))
        except Exception:
            pass
        # the window's new size changes the panels' size on screen: the page sends its shape again
        threading.Thread(target=self._reshape_soon, daemon=True).start()

    def _reshape_soon(self):
        time.sleep(0.15)
        try:
            self._window.evaluate_js("window.reshapeWindow && reshapeWindow(true)")
        except Exception:
            pass

    def keep_size(self, stop):
        """Hold the set size. Windows can still resize this frameless window from outside (Snap when it is dragged
        to a screen edge, Win+arrow keys, Snap Assist, a monitor or scaling change), which left it narrow and tall.
        Once the window has stopped moving, put it back to its size for the zoom. Never fights a size Windows refuses."""
        import ctypes
        user32 = ctypes.windll.user32
        last, still_since, tried = None, 0.0, None
        while not stop.wait(0.25):
            hwnd = self._hwnd
            if not hwnd or user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
                last = None
                continue
            if getattr(self, "_frame_off", False):
                self._backdrop_off()
            try:
                _, _, rect, scale = self._metrics()
                now = time.monotonic()
                cur = (rect.left, rect.top, rect.right, rect.bottom)
                if cur != last:
                    last, still_since = cur, now
                    continue
                if now - still_since < 0.5:
                    continue
                zoom = min(self.zoom, self._max_zoom())
                want = (int(BASE_W * scale * zoom), int(BASE_H * scale * zoom))
                have = (rect.right - rect.left, rect.bottom - rect.top)
                if abs(have[0] - want[0]) <= 2 and abs(have[1] - want[1]) <= 2:
                    tried = None
                    continue
                if tried == cur:
                    continue               # already tried from this exact spot and size: leave it
                tried = cur
                if user32.IsZoomed(hwnd):
                    user32.ShowWindow(hwnd, 9)   # SW_RESTORE: leave the maximized state first
                self.apply()
                last = None
            except Exception:
                continue


class Backdrop:
    """Frosted glass that shows what is really behind the window.

    Windows' own acrylic does not render on this machine, so this does it by hand: hide the window from
    screen capture for an instant (SetWindowDisplayAffinity), grab the screen area under it plus a margin,
    blur and darken it small, and hand it to the page as its background. While the window is dragged only
    the image's offset changes (cheap); a fresh grab happens once the window settles and each time the user
    switches to the window. Nothing runs while the window just sits there. Needs Pillow; without it the page keeps its own soft background."""

    TICK, SETTLE = 0.05, 0.1                 # seconds: position check, still-time before a grab
    MARGIN = 0.18                              # grab this fraction of the window size beyond each edge
    SHRINK = 6                                 # work at 1/6 size: blurred anyway, keeps it fast

    def __init__(self, api):
        self.api = api
        self.stop = threading.Event()

    def start(self):
        try:
            from PIL import ImageGrab  # noqa: F401
        except ImportError:
            return
        threading.Thread(target=self._run, daemon=True, name="backdrop").start()

    def _rect(self):
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(self.api._hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def _grab(self, rect):
        import ctypes
        import base64
        from PIL import ImageEnhance, ImageFilter, ImageGrab
        left, top, right, bottom = rect
        w, h = right - left, bottom - top
        mx, my = int(w * self.MARGIN), int(h * self.MARGIN)
        box = (left - mx, top - my, right + mx, bottom + my)
        user32 = ctypes.windll.user32
        if not user32.SetWindowDisplayAffinity(self.api._hwnd, 0x11):   # WDA_EXCLUDEFROMCAPTURE
            return None
        try:
            time.sleep(0.04)                   # let the compositor drop the window from capture
            shot = ImageGrab.grab(bbox=box, all_screens=True)
        finally:
            user32.SetWindowDisplayAffinity(self.api._hwnd, 0)
        small = shot.convert("RGB").resize((max(1, shot.width // self.SHRINK), max(1, shot.height // self.SHRINK)))
        small = small.filter(ImageFilter.GaussianBlur(5))
        small = ImageEnhance.Color(small).enhance(1.1)
        small = ImageEnhance.Brightness(small).enhance(0.5)   # keeps the panels dark enough for the text
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=72)
        src = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return {"src": src, "w": w, "h": h, "mx": mx, "my": my}

    def _js(self, code):
        try:
            self.api._window.evaluate_js(code)
        except Exception:
            pass

    def _run(self):
        import ctypes
        user32 = ctypes.windll.user32
        shot_at, last, moved_at, focused, stale = None, None, 0.0, False, True
        while not self.stop.wait(self.TICK):
            if not self.api._hwnd or user32.IsIconic(self.api._hwnd) or not user32.IsWindowVisible(self.api._hwnd):
                focused = False                # coming back from minimized counts as switching in
                continue
            now_focused = user32.GetForegroundWindow() == self.api._hwnd
            if now_focused and not focused:
                stale = True                   # switched to the window: what is behind may have changed
            focused = now_focused
            rect, now = self._rect(), time.monotonic()
            if rect != last:
                last, moved_at = rect, now
                if shot_at and (rect[2] - rect[0], rect[3] - rect[1]) == (shot_at[2] - shot_at[0], shot_at[3] - shot_at[1]):
                    self._js(f"window.applyBackdropShift && applyBackdropShift({rect[0] - shot_at[0]}, {rect[1] - shot_at[1]})")
                continue
            if now - moved_at < self.SETTLE:
                continue
            if shot_at == rect and not stale:
                continue
            stale = False
            try:
                data = self._grab(rect)
            except Exception:
                data = None
            if data:
                shot_at = rect
                self._js(f"window.applyBackdrop && applyBackdrop({json.dumps(data)})")


def run_webview(app, url):
    """A frameless window (no title bar, no maximize, set size): the page draws its own minimize and close.
    Returns False when pywebview is not installed."""
    try:
        import webview
    except ImportError:
        return False
    import ctypes
    api = WindowApi()
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True   # buttons inside the bar stay clickable
    win = webview.create_window("AutoPilot", url, js_api=api, frameless=True, easy_drag=False, resizable=False,
                                width=BASE_W, height=BASE_H, min_size=(200, 150), background_color="#191b1e",
                                text_select=True)
    api._window = win
    app.window = win

    def styled():
        win.events.shown.wait(15)
        try:
            api._hwnd = win.native.Handle.ToInt32()
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(api._hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)  # dark
            dwm.DwmSetWindowAttribute(api._hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)  # rounded corners
            api.apply(center_on_screen=True)
        except Exception:
            pass
        backdrop.start()
        threading.Thread(target=api.keep_size, args=(backdrop.stop,), daemon=True, name="keep-size").start()
    backdrop = Backdrop(api)
    paths.LOCAL.mkdir(parents=True, exist_ok=True)
    webview.start(styled, private_mode=False, storage_path=str(paths.LOCAL / "webview"))
    backdrop.stop.set()
    return True


def open_window(url):
    """Open the page as its own app window (Chrome or Edge app mode), else in the default browser."""
    local = os.environ.get("LOCALAPPDATA", "")
    for exe in (shutil.which("chrome"), r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.join(local, r"Google\Chrome\Application\chrome.exe"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if exe and os.path.exists(exe):
            subprocess.Popen([exe, f"--app={url}", "--window-size=1320,860"], close_fds=True)
            return
    webbrowser.open(url)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="autopilot")
    ap.add_argument("--no-window", action="store_true", help="run the server without opening a window")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args(argv)
    url = f"http://127.0.0.1:{args.port}/"
    if already_running(args.port):
        if not args.no_window:
            try:  # bring the open window to the front
                with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/focus", timeout=2) as r:
                    focused = json.loads(r.read()).get("ok")
            except Exception:
                focused = False
            if not focused:
                open_window(url)
        return
    if args.no_window:
        app = App(port=args.port)
        httpd = app.serve()
        print(f"AutoPilot is running at {url}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            app.shutdown()
        return
    app = App(port=args.port)
    httpd = app.serve()
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    if run_webview(app, url):   # returns when the window is closed
        app.shutdown()
        return
    # no pywebview: a Chrome app window, and quit a while after it closes
    app.idle_exit = 120
    threading.Thread(target=app._idle_watch, daemon=True).start()
    open_window(url)
    app.done.wait()


if __name__ == "__main__":
    sys.exit(main())
