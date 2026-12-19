"""Tailor the resume for one job, with the applicant's approval before anything is uploaded.

The base resume (profile/latex/resume_base.tex) is never changed. For one posting:
  1. make a draft: a copy of the base .tex with the graduation date set to what the application asks for
     (found in the posting, or typed by the applicant). The description bullets are left exactly as they are unless the applicant
     turns on "light touch", where Claude may reorder and lightly reword the existing bullets (no new facts).
  2. build it with Tectonic (resume_builder/tectonic/tectonic.exe, the same build the resume tool uses) and check it:
     one page, no en or em dashes.
  3. The applicant reads the preview, edits any line (graduation date, bullets, skills) or the LaTeX, and rebuilds.
  4. The applicant approves. Only an approved draft is used: the next fill of that posting uploads it under the resume's usual name.
     Without an approved draft the fill uploads the normal resume, as before.

Drafts live in .local/apply_desktop/tailored/<id>/ (resume.tex, the PDF); the index is index.json there.
"""
import importlib.util
import json
import re
import shutil
import subprocess
import os
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from . import claude_cli, paths, profile_loader

BASE_TEX = paths.BASE_TEX
TECTONIC = paths.TECTONIC
DIR = paths.LOCAL / "tailored"
PDF_NAME = profile_loader.resume_basename() + ".pdf"   # the name employers see: First_Last_Resume.pdf
BUILD_TIMEOUT = 180

# "Expected May 2028" on the education line
GRAD = re.compile(r"(Expected\s+)((?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+)?20\d\d)")
# what a posting says about the graduation year it wants
WANT_YEAR = [
    re.compile(r"class of\s+(20\d\d)", re.I),
    re.compile(r"graduat\w*\s+(?:date\s+)?(?:in|by|between|of|:)?\s*(?:(?:the\s+)?(?:winter|spring|summer|fall|autumn|"
               r"december|may|june|january|august)\s+(?:of\s+)?|\w+\s+)?(20\d\d)", re.I),
    re.compile(r"(?:winter|spring|summer|fall|december|may)\s+(20\d\d)\s+(?:graduat|grad\b)", re.I),
    re.compile(r"expected\s+graduation[^.\n]{0,40}?(20\d\d)", re.I),
]
DASHES = re.compile("[\u2013\u2014]")


class TailorError(Exception):
    pass


TRACKING_PARAM = re.compile(r"^(?:utm_\w*|gh_src|lever-(?:source|origin)|source|src|ref|refid|referrer|trk|trackingid|"
                            r"lipi|fbclid|gclid|mc_\w+|_ga)$", re.I)


def url_key(url: str) -> str:
    """One key per posting, the same way the tracker's normUrl() does it: host without www, path, and the query
    without tracking parameters (gh_jid and jobId name the job, so they stay)."""
    u = urlparse((url or "").strip())
    if not u.hostname:
        return ""
    keep = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not TRACKING_PARAM.match(k))
    query = ("?" + "&".join(f"{k}={v}" for k, v in keep)) if keep else ""
    return (re.sub(r"^www\.", "", u.hostname) + u.path.rstrip("/") + query).lower()


def unescape(s: str) -> str:
    return re.sub(r"\\([$%&#_])", r"\1", s)


def escape(s: str) -> str:
    """Plain text from the editor -> LaTeX: escape $ % & # _ that are not escaped yet, plain hyphens for dashes."""
    s = DASHES.sub("-", s.replace("\r", " ").replace("\n", " ")).strip()
    return re.sub(r"(?<!\\)([$%&#_])", r"\\\1", s)


def wanted_year(text: str) -> str:
    """The graduation year a posting asks for ("Class of 2029"), or ""."""
    for rx in WANT_YEAR:
        m = rx.search(text or "")
        if m:
            return m.group(1)
    return ""


def grad_text(tex: str) -> str:
    m = GRAD.search(tex)
    return m.group(2) if m else ""


def set_grad(tex: str, value: str) -> str:
    value = value.strip()
    if not value:
        return tex
    if not re.fullmatch(r"[A-Za-z. ]{0,12}20\d\d", value):
        raise TailorError("Write the graduation date like 'May 2029'.")
    if re.fullmatch(r"20\d\d", value):   # just a year: keep the month that is there now
        cur = grad_text(tex)
        month = re.sub(r"\s*20\d\d$", "", cur)
        value = f"{month} {value}".strip()
    return GRAD.sub(lambda m: m.group(1) + value, tex, count=1)


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def grad_parts(text: str):
    """("05", "2029") from "May 2029"; the month is "" when the text has only a year; None when there is no year."""
    m = re.search(r"(20\d\d)", text or "")
    if not m:
        return None
    w = re.match(r"\s*([A-Za-z]{3})", text)
    month = f"{MONTHS.index(w.group(1).lower()) + 1:02d}" if w and w.group(1).lower() in MONTHS else ""
    return month, m.group(1)


def persist_grad(grad: str):
    """Make a new graduation date the standing one: profile.yaml and the text copies the AI answers read."""
    parts = grad_parts(grad)
    if not parts:
        return
    month, year = parts
    old = {}
    p = paths.PROFILE
    s = p.read_text(encoding="utf-8")
    m1 = re.search(r'^(\s*grad_month:\s*)"(\d\d)"', s, re.M)
    m2 = re.search(r'^(\s*grad_year:\s*)"(20\d\d)"', s, re.M)
    if not (m1 and m2):
        return
    old_month, old_year = m1.group(2), m2.group(2)
    month = month or old_month
    old_full = f"{MONTH_NAMES[int(old_month) - 1]} {old_year}"
    new_full = f"{MONTH_NAMES[int(month) - 1]} {year}"
    s = re.sub(r'^(\s*grad_month:\s*)"\d\d"', lambda m: m.group(1) + f'"{month}"', s, count=1, flags=re.M)
    s = re.sub(r'^(\s*grad_year:\s*)"20\d\d"', lambda m: m.group(1) + f'"{year}"', s, count=1, flags=re.M)
    p.write_text(s.replace(old_full, new_full), encoding="utf-8")
    for q in (paths.RESUME_MD, paths.STANDING_MD):
        try:
            t = q.read_text(encoding="utf-8")
            q.write_text(t.replace(old_full, new_full).replace(f"Graduation year: {old_year}", f"Graduation year: {year}"), encoding="utf-8")
        except OSError:
            pass


def lines(tex: str) -> list[dict]:
    """The lines the applicant may edit in the form: each bullet (with the section and job it belongs to) and each skills line."""
    out, section, entry = [], "", ""
    for i, line in enumerate(tex.split("\n")):
        s = line.strip()
        m = re.match(r"\\sect\{(.+?)\}", s)
        if m:
            section, entry = m.group(1).title(), ""
            continue
        m = re.match(r"\\entry\{(.*?)\}\{.*?\}\{(.*?)\}", s)
        if m:
            entry = f"{unescape(m.group(1))} - {unescape(m.group(2))}"
            continue
        if s.startswith("\\item "):
            out.append({"n": i, "kind": "bullet", "group": entry or section, "text": unescape(s[6:].strip())})
            continue
        m = re.match(r"\\textbf\{([^}]+:)\}\s*(.+)$", s)
        if m and section.lower().startswith("skills"):
            out.append({"n": i, "kind": "skills", "group": section, "label": unescape(m.group(1)),
                        "text": unescape(m.group(2).strip())})
    return out


def apply_lines(tex: str, edits: list[dict]) -> str:
    """Put edited text back on its line (by line number), keeping the LaTeX around it."""
    rows = tex.split("\n")
    known = {r["n"]: r for r in lines(tex)}
    for e in edits:
        try:
            n = int(e.get("n"))
        except (TypeError, ValueError):
            continue
        r = known.get(n)
        text = str(e.get("text") or "").strip()
        if not r or not text or text == r["text"]:
            continue
        indent = re.match(r"\s*", rows[n]).group()
        if r["kind"] == "bullet":
            rows[n] = f"{indent}\\item {escape(text)}"
        else:
            rows[n] = f"{indent}\\textbf{{{escape(r['label'])}}} {escape(text)}"
    return "\n".join(rows)


def _major_rule() -> str:
    major = profile_loader.profile_major()
    return f"The applicant's major is {major}; never name a different one." if major else ""


def light_touch_prompt(tex: str, job: dict) -> str:
    bullets = [{"n": r["n"], "job": r["group"], "text": r["text"]} for r in lines(tex) if r["kind"] == "bullet"]
    return (
        "You lightly tailor the applicant's resume bullets to one job posting. " + _major_rule() + "\n"
        "RULES: use only facts already in the bullets: never add numbers, tools, results or responsibilities. "
        "Keep every number exactly. Change as little as possible: swap in a few words that echo the posting, or leave a "
        "bullet alone. Keep each bullet about as long as it is now. Plain hyphens only, no en or em dashes. "
        "Do not use 'led', 'created' or 'founded' unless the bullet already says it.\n"
        + claude_cli.writing_rules() + "\n"
        "Reply with only JSON: {\"answers\": [{\"key\": \"<n>\", \"answer\": \"<new bullet text>\", \"reason\": \"<why>\"}]} "
        "listing only bullets you changed.\n\n"
        f"JOB\n{json.dumps({k: job.get(k, '') for k in ('company', 'role', 'description')}, ensure_ascii=False)}\n\n"
        f"BULLETS\n{json.dumps(bullets, ensure_ascii=False)}"
    )


def other_lines(tex: str) -> list[dict]:
    """The rest of the document body (headings, jobs, dates, GPA), as raw LaTeX, so a chat request can reach them."""
    skip = {r["n"] for r in lines(tex)}
    out, inside = [], False
    for i, line in enumerate(tex.split("\n")):
        s = line.strip()
        if s == "\\end{document}":
            break
        if inside and s and i not in skip and not s.startswith(("\\begin", "\\end", "\\vspace", "%")):
            out.append({"n": i, "latex": s})
        inside = inside or s == "\\begin{document}"
    return out


def chat_prompt(tex: str, message: str, history: list[dict]) -> str:
    editable = [{"key": str(r["n"]), "job": r["group"], "text": r["text"]} for r in lines(tex)]
    editable += [{"key": f"tex:{r['n']}", "latex": r["latex"]} for r in other_lines(tex)]
    return (
        "You edit the applicant's one-page resume from a chat request. " + _major_rule() + "\n"
        "RULES: change only what the request asks for. Use only facts already on the resume or stated by the applicant in this "
        "chat: never invent numbers, tools, results or responsibilities. Plain hyphens only, no en or em dashes. "
        "A key that is a number holds plain text (no LaTeX, no backslashes). A key starting with 'tex:' holds LaTeX: "
        "keep its commands and escape $ % & #. To remove a bullet, answer DELETE.\n"
        "To ADD, REORDER or MOVE anything (bullets, jobs, sections), answer with the single key 'body' instead of line "
        "keys: the whole new LaTeX between \\begin{document} and \\end{document}, using the same commands as DOCUMENT "
        "BODY, with every line you were not asked to change copied exactly.\n"
        "Reply with only JSON: {\"answers\": [{\"key\": \"<key>\", \"answer\": \"<new line>\"}]}, listing only what you "
        "changed, plus one item {\"key\": \"reply\", \"answer\": \"<one or two plain sentences: what you changed, or your "
        "question if the request is unclear or needs a fact you do not have>\"}.\n\n"
        f"EARLIER IN THIS CHAT\n{json.dumps(history, ensure_ascii=False)}\n\n"
        f"RESUME LINES\n{json.dumps(editable, ensure_ascii=False)}\n\n"
        f"DOCUMENT BODY\n{document_body(tex)}\n\n"
        f"REQUEST\n{message}"
    )


def document_body(tex: str) -> str:
    return tex.partition("\\begin{document}")[2].rpartition("\\end{document}")[0].strip("\n")


def numbers(text: str) -> set:
    """The figures in a text ("3,000", "5.5"), to catch ones an edit made up."""
    return {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", text)}


def changed_text(old: str, new: str) -> str:
    """What an edit removed and added, line by line, so nothing changes without the applicant seeing it."""
    def plain(tex):
        def readable(s):      # no LaTeX in the chat: "\entry{Org}{City}{Role}{Dates}" -> "Org City Role Dates"
            s = re.sub(r"\\(?:item|entry|sect|textbf|textit|par|hfill)(?![A-Za-z])", " ", s)
            return " ".join(unescape(s.replace("{", " ").replace("}", " ")).split())
        return [readable(s) for s in (x.strip() for x in document_body(tex).split("\n"))
                if s and not s.startswith(("\\begin", "\\end", "\\vspace", "%"))]
    a, b = plain(old), plain(new)
    out = [f"Removed: {s}" for s in a if s not in b] + [f"Added: {s}" for s in b if s not in a]
    if not out and a != b:
        out = ["Only the order changed."]
    return "\n".join(out[:12] + (["...and more. Check the preview."] if len(out) > 12 else []))


def apply_chat(tex: str, answers: list[dict]) -> str:
    """Put Claude's changes into the LaTeX: a whole new body, or single lines. Unknown keys are ignored."""
    body = next((a["answer"] for a in answers if a.get("key") == "body" and a.get("answer")), "")
    if body:
        if "\\begin{document}" in body:
            body = document_body(body)
        body = re.sub(r"(?<=\d)%", r"\\%", DASHES.sub("-", body.replace("\r\n", "\n"))).strip("\n")
        head, mark, _ = tex.partition("\\begin{document}")
        return f"{head}{mark}\n\n{body}\n\n\\end{{document}}" + tex.rpartition("\\end{document}")[2]
    plain, raw, delete = [], {}, set()
    bullets = {r["n"] for r in lines(tex) if r["kind"] == "bullet"}
    others = {r["n"] for r in other_lines(tex)}
    for a in answers:
        key, text = str(a.get("key") or ""), a.get("answer")
        m = re.fullmatch(r"(tex:)?(\d+)", key)
        if not m or not text:
            continue
        n = int(m.group(2))
        if m.group(1):
            if n in others:
                text = DASHES.sub("-", text.replace("\r", " ").replace("\n", " ")).strip()
                raw[n] = re.sub(r"(?<!\\)%", r"\\%", text)   # a bare % would silently cut the line off
        elif text == "DELETE":
            if n in bullets:
                delete.add(n)
        else:
            plain.append({"n": n, "text": text})
    rows = apply_lines(tex, plain).split("\n")
    for n, text in raw.items():
        rows[n] = re.match(r"\s*", rows[n]).group() + text
    return "\n".join(row for i, row in enumerate(rows) if i not in delete)


def _pymupdf():
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz
        return fitz


def check_pdf(pdf: Path, tex: str) -> list[str]:
    """Problems with a build: more than one page, en or em dashes. Empty list = fine."""
    problems = []
    if DASHES.search(tex):
        problems.append("It has an en or em dash; use a plain hyphen.")
    pages = None
    try:
        fitz = _pymupdf()   # the same library the resume tool's checks use
        with fitz.open(pdf) as doc:
            pages = doc.page_count
    except Exception:
        try:
            pages = len(re.findall(rb"/Type\s*/Page(?!s)", pdf.read_bytes()))
        except OSError:
            pages = None
    if pages is not None and pages != 1:
        problems.append(f"It is {pages} pages; the resume must fit on one page.")
    return problems


def preview_png(pdf: Path) -> str:
    """The first page as a PNG data URL for the window (needs PyMuPDF), or ""."""
    try:
        import base64
        fitz = _pymupdf()
        with fitz.open(pdf) as doc:
            png = doc[0].get_pixmap(dpi=160).tobytes("png")
        return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    except Exception:
        return ""


class Tailor:
    def __init__(self, folder: Path = DIR, base_tex: Path = BASE_TEX, build_command=None, claude_command=None,
                 fetch=None):
        self.dir = folder
        self.base_tex = base_tex
        self.build_command = build_command      # tests swap in a stand-in for Tectonic
        self.claude_command = claude_command
        self.fetch = fetch
        self.lock = threading.RLock()

    # ---------- index ----------
    def _index(self) -> dict:
        try:
            data = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_index(self, data: dict):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "index.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.dir / "index.json")

    def _entry(self, rid: str) -> dict:
        if not re.fullmatch(r"[0-9a-f]{12}", rid or ""):
            raise TailorError("Unknown tailored resume.")
        for e in self._index().values():
            if e.get("id") == rid:
                return e
        raise TailorError("That tailored resume is gone. Make a new one.")

    def _folder(self, rid: str) -> Path:
        return self.dir / rid

    # ---------- what the window asks for ----------
    def get(self, url: str) -> dict:
        """The draft or approved resume for a posting, with what the form needs. {} when there is none."""
        e = self._index().get(url_key(url))
        return self._view(e) if e else {}

    def _view(self, e: dict, problems=None, note="") -> dict:
        folder = self._folder(e["id"])
        tex = (folder / "resume.tex").read_text(encoding="utf-8")
        pdf = folder / PDF_NAME
        return {**e, "grad": grad_text(tex), "base_grad": grad_text(self._base()), "lines": lines(tex), "tex": tex,
                "built": pdf.exists(), "preview": preview_png(pdf) if pdf.exists() else "",
                "problems": problems if problems is not None else e.get("problems", []), "note": note}

    def _base(self) -> str:
        try:
            return self.base_tex.read_text(encoding="utf-8")
        except OSError:
            raise TailorError(f"The base resume is missing: {self.base_tex}")

    def make(self, job: dict) -> dict:
        """A new draft for one posting (replaces an older draft or approval for the same posting)."""
        key = url_key(job.get("url", ""))
        if not key:
            raise TailorError("Add the posting link to this application first.")
        tex = self._base()
        posting = str(job.get("description") or "")
        if not posting and self.fetch:
            posting = self.fetch(job["url"]) or ""
        found = wanted_year(posting)
        grad = str(job.get("grad") or "").strip() or found
        tex = set_grad(tex, grad) if grad else tex
        note = []
        if found and not job.get("grad"):
            note.append(f"The posting asks for graduation in {found}.")
        changed = []
        if job.get("bullets") == "light":
            prompt = light_touch_prompt(tex, {**job, "description": posting})
            try:
                profile = profile_loader.load()
                _, model = profile_loader.claude_settings(profile)
            except profile_loader.ProfileError:
                model = "sonnet"
            try:
                got = claude_cli.ask(prompt, model, self.claude_command)
            except claude_cli.ClaudeError as e:
                raise TailorError(f"Claude could not reword the bullets: {e}")
            edits = [{"n": a["key"], "text": a["answer"]} for a in got if a.get("answer")]
            before = {r["n"]: r["text"] for r in lines(tex)}
            tex = apply_lines(tex, edits)
            changed = [r["n"] for r in lines(tex) if before.get(r["n"]) != r["text"]]
            note.append(f"Claude lightly reworded {len(changed)} bullet{'s' if len(changed) != 1 else ''}."
                        if changed else "Claude left every bullet as it was.")
        with self.lock:
            idx = self._index()
            old = idx.get(key)
            rid = uuid.uuid4().hex[:12]
            folder = self._folder(rid)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "resume.tex").write_text(tex, encoding="utf-8", newline="\n")
            e = {"id": rid, "key": key, "url": job.get("url", ""), "company": str(job.get("company") or "")[:120],
                 "role": str(job.get("role") or "")[:160], "status": "draft", "bullets": job.get("bullets") or "keep",
                 "changed": changed, "made": datetime.now().isoformat(timespec="seconds")}
            idx[key] = e
            self._save_index(idx)
            if old and old.get("id") != rid:
                shutil.rmtree(self._folder(old["id"]), ignore_errors=True)
        return self.build(rid, note=" ".join(note))

    def edit(self, rid: str, body: dict) -> dict:
        """The applicant's edits: the graduation date, edited lines, or the whole LaTeX. Rebuilds; an approval goes back to draft."""
        with self.lock:
            e = self._entry(rid)
            path = self._folder(rid) / "resume.tex"
            tex = path.read_text(encoding="utf-8")
            if isinstance(body.get("tex"), str) and body["tex"].strip():
                tex = body["tex"].replace("\r\n", "\n")
                if "\\begin{document}" not in tex or "\\end{document}" not in tex:
                    raise TailorError("The LaTeX needs its \\begin{document} and \\end{document} lines.")
            if isinstance(body.get("lines"), list):
                tex = apply_lines(tex, body["lines"])
            if body.get("grad"):
                tex = set_grad(tex, str(body["grad"]))
            path.write_text(tex, encoding="utf-8", newline="\n")
            idx = self._index()
            idx[e["key"]] = {**e, "status": "draft", "edited": datetime.now().isoformat(timespec="seconds")}
            self._save_index(idx)
        return self.build(rid, note="Rebuilt with your edits.")

    def build(self, rid: str, note="") -> dict:
        e = self._entry(rid)
        folder = self._folder(rid)
        tex_path = folder / "resume.tex"
        out = folder / PDF_NAME
        out.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="apply_tailor_") as tmp:
            src = Path(tmp) / (PDF_NAME[:-4] + ".tex")
            shutil.copyfile(tex_path, src)
            try:
                cmd = (self.build_command or [str(self._tectonic()), "-X", "compile"]) + [str(src), "--outdir", tmp]
            except TailorError as err:
                return self._fail(e, str(err), note)
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=BUILD_TIMEOUT, cwd=tmp,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except subprocess.TimeoutExpired:
                return self._fail(e, "Tectonic took too long to build the resume.", note)
            except OSError as err:
                return self._fail(e, f"Tectonic could not start: {err}", note)
            built = Path(tmp) / PDF_NAME
            if proc.returncode or not built.exists():
                detail = [l for l in (proc.stderr or proc.stdout or "").splitlines() if l.strip().startswith(("error", "!"))]
                return self._fail(e, "The LaTeX did not build: " + ((detail or ["see the LaTeX for a typo"])[0][:200]), note)
            shutil.copyfile(built, out)
        problems = check_pdf(out, tex_path.read_text(encoding="utf-8"))
        with self.lock:
            idx = self._index()
            if e["key"] in idx:
                idx[e["key"]]["problems"] = problems
                self._save_index(idx)
        return self._view({**e, "problems": problems}, problems, note)

    def _fail(self, e, problem, note):
        with self.lock:
            idx = self._index()
            if e["key"] in idx:
                idx[e["key"]]["problems"] = [problem]
                self._save_index(idx)
        return self._view({**e, "problems": [problem]}, [problem], note)

    def _tectonic(self) -> Path:
        if TECTONIC.exists():
            return TECTONIC
        found = shutil.which("tectonic")
        if found:
            return Path(found)
        raise TailorError("Tectonic was not found. Put it in autopilot/resume_builder/tectonic/tectonic.exe.")

    # ---- the master resume: the applicant's own LaTeX, compiled by Tectonic, saved over the base resume on request
    def _master_dir(self) -> Path:
        d = self.dir / "_master"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _compile(self, tex: str, out: Path) -> str:
        """Compile tex with Tectonic into out. Returns "" or the problem."""
        try:
            tectonic = self._tectonic()
        except TailorError as err:
            return str(err)
        with tempfile.TemporaryDirectory(prefix="apply_master_") as tmp:
            src = Path(tmp) / (PDF_NAME[:-4] + ".tex")
            src.write_text(tex, encoding="utf-8", newline="\n")
            try:
                proc = subprocess.run((self.build_command or [str(tectonic), "-X", "compile"]) + [str(src), "--outdir", tmp],
                                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=BUILD_TIMEOUT, cwd=tmp,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except subprocess.TimeoutExpired:
                return "Tectonic took too long to build the resume."
            except OSError as err:
                return f"Tectonic could not start: {err}"
            built = Path(tmp) / PDF_NAME
            if proc.returncode or not built.exists():
                log = (proc.stderr or "") + "\n" + (proc.stdout or "")
                detail = [l.strip() for l in log.splitlines() if l.strip().startswith(("error", "!"))]
                return "The LaTeX did not build: " + ((detail or ["check the LaTeX for a typo"])[0][:300])
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(built, out)
        return ""

    def _master_view(self, tex: str, error="", note="") -> dict:
        pdf = self._master_dir() / PDF_NAME
        built = pdf.exists() and not error
        return {"tex": tex, "built": built, "preview": preview_png(pdf) if built else "",
                "problems": ([error] if error else (check_pdf(pdf, tex) if built else [])), "note": note}

    def master_get(self) -> dict:
        draft = self._master_dir() / "draft.tex"
        tex = draft.read_text(encoding="utf-8") if draft.exists() else self._base()
        out = self._master_view(tex)
        out["base_differs"] = tex != self._base()
        return out

    def master_reset(self) -> dict:
        d = self._master_dir()
        (d / "draft.tex").unlink(missing_ok=True)
        (d / PDF_NAME).unlink(missing_ok=True)
        return self.master_get()

    def master_build(self, tex: str) -> dict:
        tex = (tex or "").replace("\r\n", "\n")
        if "\\begin{document}" not in tex or "\\end{document}" not in tex:
            raise TailorError("The LaTeX needs its \\begin{document} and \\end{document} lines.")
        d = self._master_dir()
        (d / "draft.tex").write_text(tex, encoding="utf-8", newline="\n")
        pdf = d / PDF_NAME
        pdf.unlink(missing_ok=True)
        err = self._compile(tex, pdf)
        return self._master_view(tex, err, "" if err else "Built with Tectonic.")

    def chat(self, tex: str, message: str, history: list) -> dict:
        """One chat request: Claude changes lines, Tectonic rebuilds. Nothing is saved: Save does that, as before."""
        tex = (tex or "").replace("\r\n", "\n")
        message = (message or "").strip()[:2000]
        if not message:
            raise TailorError("Type what you want changed.")
        past = [{"who": str(h.get("who", ""))[:10], "text": str(h.get("text", ""))[:600]}
                for h in (history or [])[-10:] if isinstance(h, dict)]
        try:
            _, model = profile_loader.claude_settings(profile_loader.load())
        except profile_loader.ProfileError:
            model = "sonnet"
        try:
            got = claude_cli.ask(chat_prompt(tex, message, past), model, self.claude_command)
        except claude_cli.ClaudeError as e:
            raise TailorError(f"Claude could not make that edit: {e}")
        reply = next((a["answer"] for a in got if a.get("key") == "reply" and a.get("answer")), "")
        new = apply_chat(tex, got)
        if new == tex:
            return {"changed": False, "tex": tex, "reply": reply or "I did not change anything. Say it another way?"}
        said = " ".join([message] + [h["text"] for h in past if h["who"] == "me"])
        made_up = numbers(document_body(new)) - numbers(tex) - numbers(said)
        if made_up:
            return {"changed": False, "tex": tex, "reply": "I left your resume as it was: that edit had numbers that are "
                    f"not on it and that you did not type ({', '.join(sorted(made_up))}). Type the exact numbers you want."}
        view = self.master_build(new)
        if not view["built"] or view["problems"]:
            why = "did not build" if not view["built"] else "broke a resume rule"
            return {"changed": False, "tex": tex, "reply": f"That edit {why}, so I left your resume as it was. "
                    + " ".join(view["problems"][:2])}
        diff = changed_text(tex, new)
        return {**view, "changed": True, "reply": (reply or "Done.") + (f"\n\n{diff}" if diff else "")}

    def _carry_main_grad(self, tex: str):
        """Everything the main resume says (graduation, GPAs, degree, skills, jobs) becomes what the forms use."""
        if self.base_tex != BASE_TEX:     # a test's stand-in resume must not rewrite the real profile
            return
        from . import resume_facts
        resume_facts.sync_files(tex)

    def master_save(self, tex: str) -> dict:
        """Make the compiled draft the base resume (tailored copies start from it) and the normal PDF the fill uploads."""
        view = self.master_build(tex)
        if not view["built"]:
            raise TailorError(view["problems"][0] if view["problems"] else "Build the resume first.")
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        bk = paths.LOCAL / "backups" / f"resume-before-edit-{stamp}"
        bk.mkdir(parents=True, exist_ok=True)
        target_pdf = profile_loader.resume_path(profile_loader.load())
        if self.base_tex.exists():
            shutil.copyfile(self.base_tex, bk / self.base_tex.name)
        if target_pdf.exists():
            shutil.copyfile(target_pdf, bk / target_pdf.name)
        self.base_tex.write_text(view["tex"], encoding="utf-8", newline="\n")
        target_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._master_dir() / PDF_NAME, target_pdf)
        self._sync_resume_md(bk)
        self._carry_main_grad(view["tex"])
        view["note"] = f"Saved. This is now your base resume and the one normal fills upload. The old copy is in {bk}."
        view["base_differs"] = False
        return view

    # ---- resume versions: every saved copy of the resume, one of them the main one
    def _vdir(self) -> Path:
        d = paths.LOCAL / "resume_versions"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _vindex(self) -> list:
        f = self._vdir() / "index.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        # first use: the current base resume and PDF become the first version, and the main one
        vid = uuid.uuid4().hex[:10]
        d = self._vdir() / vid
        d.mkdir(parents=True, exist_ok=True)
        tex = self._base()
        (d / "resume.tex").write_text(tex, encoding="utf-8", newline="\n")
        try:
            pdf = profile_loader.resume_path(profile_loader.load())
            if pdf.exists():
                shutil.copyfile(pdf, d / PDF_NAME)
        except Exception:
            pass
        now = datetime.now().isoformat(timespec="seconds")
        data = [{"id": vid, "name": "Original resume", "created": now, "modified": now, "main": True}]
        self._save_vindex(data)
        return data

    def _save_vindex(self, data: list):
        (self._vdir() / "index.json").write_text(json.dumps(data, indent=1), encoding="utf-8")

    def _ventry(self, vid: str) -> dict:
        for v in self._vindex():
            if v["id"] == vid:
                return v
        raise TailorError("That resume version is gone.")

    def versions(self) -> list:
        return sorted(self._vindex(), key=lambda v: v["modified"], reverse=True)

    def main_version_id(self) -> str:
        for v in self._vindex():
            if v.get("main"):
                return v["id"]
        return ""

    def _uses_file(self) -> Path:
        return paths.LOCAL / "resume_uses.json"

    def _load_uses(self) -> list:
        try:
            return json.loads(self._uses_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def record_use(self, url: str, target: str = ""):
        """Note which resume a fill uploaded for this posting: the main version, or a tailored copy of it."""
        if not url:
            return
        key = url_key(url)
        idx = self._index()
        tailored = None
        for u in (url, target):
            e = idx.get(url_key(u or ""))
            if e and e.get("status") == "approved":
                tailored = e
                break
        entry = {"url": url, "key": key, "version": self.main_version_id(), "tailored": bool(tailored),
                 "grad": (tailored or {}).get("grad_form", ""), "when": datetime.now().isoformat(timespec="seconds")}
        with self.lock:
            data = [d for d in self._load_uses() if not (d.get("key") == key and d.get("version") == entry["version"]
                                                         and bool(d.get("tailored")) == entry["tailored"])]
            data.append(entry)
            paths.LOCAL.mkdir(parents=True, exist_ok=True)
            self._uses_file().write_text(json.dumps(data[-2000:], indent=1), encoding="utf-8")

    def version_uses(self) -> dict:
        out: dict = {}
        for d in sorted(self._load_uses(), key=lambda d: d.get("when", ""), reverse=True):
            out.setdefault(d.get("version", ""), []).append({k: d.get(k) for k in ("url", "when", "tailored", "grad")})
        return out

    def version_get(self, vid: str) -> dict:
        with self.lock:
            v = self._ventry(vid)
            d = self._vdir() / vid
            tex = (d / "resume.tex").read_text(encoding="utf-8")
            pdf = d / PDF_NAME
            if pdf.exists():
                shutil.copyfile(pdf, self._master_dir() / PDF_NAME)   # "Open PDF" shows this version
            return {"version": v, "tex": tex, "built": pdf.exists(), "preview": preview_png(pdf) if pdf.exists() else "",
                    "problems": check_pdf(pdf, tex) if pdf.exists() else [], "note": ""}

    def version_save(self, tex: str, vid: str = "", name: str = "") -> dict:
        """Build the LaTeX; when it builds, store it as a new version (no vid) or over an existing one. Never touches the main resume."""
        view = self.master_build(tex)
        if not view["built"]:
            return {**view, "version": None, "versions": self.versions()}
        with self.lock:
            idx = self._vindex()
            now = datetime.now().isoformat(timespec="seconds")
            v = next((x for x in idx if x["id"] == vid), None) if vid else None
            if v is None:
                v = {"id": uuid.uuid4().hex[:10], "created": now, "main": False,
                     "name": (name or "").strip()[:60] or "Resume " + datetime.now().strftime("%b %d %H:%M")}
                idx.append(v)
            elif name.strip():
                v["name"] = name.strip()[:60]
            v["modified"] = now
            d = self._vdir() / v["id"]
            d.mkdir(parents=True, exist_ok=True)
            (d / "resume.tex").write_text(view["tex"], encoding="utf-8", newline="\n")
            shutil.copyfile(self._master_dir() / PDF_NAME, d / PDF_NAME)
            self._save_vindex(idx)
            if v.get("main"):
                self._promote(v["id"])
        view["version"] = v
        view["versions"] = self.versions()
        view["note"] = "Saved." + (" It is your main resume, so fills use it now." + self.md_warning if v.get("main") else "")
        return view

    def _promote(self, vid: str) -> str:
        d = self._vdir() / vid
        if not (d / PDF_NAME).exists():
            raise TailorError("Build and save that version first.")
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        bk = paths.LOCAL / "backups" / f"resume-before-main-{stamp}"
        bk.mkdir(parents=True, exist_ok=True)
        target_pdf = profile_loader.resume_path(profile_loader.load())
        if self.base_tex.exists():
            shutil.copyfile(self.base_tex, bk / self.base_tex.name)
        if target_pdf.exists():
            shutil.copyfile(target_pdf, bk / target_pdf.name)
        self.base_tex.write_text((d / "resume.tex").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        target_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(d / PDF_NAME, target_pdf)
        self._sync_resume_md(bk)
        return str(bk)

    def _sync_resume_md(self, backup: Path):
        """Keep profile/resume.md (what the written answers read) matching the main resume, the way build.py does."""
        self.md_warning = ""
        if self.base_tex != BASE_TEX:     # a test's stand-in resume must not rewrite the real text copy
            return
        try:
            spec = importlib.util.spec_from_file_location("resume_build", paths.RESUME_BUILDER / "build.py")
            build = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(build)
            build.RESUME_MD = paths.RESUME_MD
            shutil.copyfile(paths.RESUME_MD, backup / paths.RESUME_MD.name)
            tex = self.base_tex.read_text(encoding="utf-8")
            parsed = build.parse_tex(tex)
            read = sum(b["type"] == "entry" for s in parsed["sections"] for b in s["blocks"])
            if read != len(re.findall(r"^\s*\\entry\{", tex, re.M)):   # a job without bullets would be garbled
                raise ValueError("every job needs at least one bullet")
            build.sync_resume_md(parsed)
        except Exception as e:             # the resume itself is saved; only the text copy is behind
            self.md_warning = f" But profile/resume.md was not updated: {e}."

    def version_main(self, vid: str) -> dict:
        with self.lock:
            idx = self._vindex()
            if not any(x["id"] == vid for x in idx):
                raise TailorError("That resume version is gone.")
            self._promote(vid)
            try:
                self._carry_main_grad(self._base())
            except Exception:
                pass
            for x in idx:
                x["main"] = x["id"] == vid
            self._save_vindex(idx)
        return {"versions": self.versions()}

    def version_rename(self, vid: str, name: str) -> dict:
        with self.lock:
            idx = self._vindex()
            for x in idx:
                if x["id"] == vid and name.strip():
                    x["name"] = name.strip()[:60]
            self._save_vindex(idx)
        return {"versions": self.versions()}

    def version_delete(self, vid: str) -> dict:
        with self.lock:
            idx = self._vindex()
            v = next((x for x in idx if x["id"] == vid), None)
            if v is None:
                return {"versions": self.versions()}
            if v.get("main"):
                raise TailorError("Make another version the main one before deleting this one.")
            self._save_vindex([x for x in idx if x["id"] != vid])
            shutil.rmtree(self._vdir() / vid, ignore_errors=True)
        return {"versions": self.versions()}

    def approve(self, rid: str, scope: str = "job") -> dict:
        with self.lock:
            e = self._entry(rid)
            pdf = self._folder(rid) / PDF_NAME
            if not pdf.exists():
                raise TailorError("Build the resume before approving it.")
            if e.get("problems"):
                raise TailorError("Fix the problems shown first: " + e["problems"][0])
            idx = self._index()
            tex = (self._folder(rid) / "resume.tex").read_text(encoding="utf-8")
            grad = grad_text(tex)
            idx[e["key"]] = {**e, "status": "approved", "approved": datetime.now().isoformat(timespec="seconds"),
                             "grad_form": grad, "grad_scope": "all" if scope == "all" else "job"}
            self._save_index(idx)
            if scope == "all":
                try:
                    from . import resume_facts
                    resume_facts.sync_files((self._folder(rid) / "resume.tex").read_text(encoding="utf-8"))
                except Exception:
                    if grad and grad != grad_text(self._base()):
                        persist_grad(grad)
            return self._view(idx[e["key"]])

    def approved_grad(self, *urls) -> str:
        """The graduation date ("May 2029") of the approved tailored resume for a posting, or "" when it matches the base resume."""
        idx = self._index()
        for url in urls:
            e = idx.get(url_key(url or ""))
            if e and e.get("status") == "approved" and e.get("grad_form"):
                return e["grad_form"] if e["grad_form"] != grad_text(self._base()) else ""
        return ""

    def discard(self, rid: str) -> dict:
        with self.lock:
            e = self._entry(rid)
            idx = self._index()
            idx.pop(e["key"], None)
            self._save_index(idx)
            shutil.rmtree(self._folder(rid), ignore_errors=True)
        return {"ok": True}

    def summary(self) -> dict:
        """url key -> status, for tags in the tracker."""
        return {k: e.get("status") for k, e in self._index().items()}

    # ---------- the fill ----------
    def approved_pdf(self, *urls) -> Path | None:
        """The approved tailored resume for a posting (any of the given links), or None: then the normal resume is used."""
        idx = self._index()
        for url in urls:
            e = idx.get(url_key(url or ""))
            if e and e.get("status") == "approved":
                pdf = self._folder(e["id"]) / PDF_NAME
                if pdf.exists():
                    return pdf
        return None
