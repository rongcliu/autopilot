"""Every fact the forms use that the resume also states, read from the resume's LaTeX.

The resume is the source of truth. Whenever the main resume changes (Resume tab Save, or another
version made the main one), sync_files() copies its facts into profile.yaml, answers.md and
resume.md in one quick pass, so the next fill already uses them. A tailored resume approved for one
posting only changes that run (apply_run()); nothing on disk changes.

Facts: graduation date, cumulative and major GPA, college, degree, major, skills, and the work
history (titles, companies, dates, bullets, which jobs are current).
"""
import importlib.util
import re

from . import paths

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]
_build = None


def build():
    global _build
    if _build is None:
        spec = importlib.util.spec_from_file_location("resume_build", paths.RESUME_BUILDER / "build.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _build = mod
    return _build


def _plain(s: str) -> str:
    s = re.sub(r"\\(?:textbf|textit|emph)\{([^}]*)\}", r"\1", s)
    s = s.replace(r"\par", "").replace(r"\&", "&").replace(r"\$", "$").replace(r"\%", "%")
    return re.sub(r"\s+", " ", s).strip()


def _split_skills(text: str) -> list:
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return [re.sub(r"\s*\(.*\)$", "", s).strip() for s in out if s]


def facts(tex: str) -> dict:
    """What the resume says. A fact the resume does not show is left out."""
    f = {}
    m = re.search(r"Expected\s+((?:[A-Za-z]{3,9}\.?\s+)?20\d\d)", tex)
    if m:
        f["grad"] = m.group(1)
        y = re.search(r"20\d\d", m.group(1)).group()
        w = re.match(r"([A-Za-z]{3})", m.group(1))
        f["grad_year"] = y
        if w and w.group(1).lower() in MONTHS:
            f["grad_month"] = f"{MONTHS.index(w.group(1).lower()) + 1:02d}"
    m = re.search(r"Cumulative GPA:\s*([0-4]\.\d+)", tex)
    if m:
        f["gpa"] = m.group(1)
    m = re.search(r"Major GPA:\s*([0-4]\.\d+)", tex)
    if m:
        f["major_gpa"] = m.group(1)
    m = re.search(r"\\textit\{((?:Bachelor|Master|Associate)[^}]*?)\s+in\s+([^}]+)\}", tex)
    if m:
        f["degree"], f["major"] = _plain(m.group(1)), _plain(m.group(2))
    m = re.search(r"\\textbf\{([^}]*(?:School|College)[^}]*)\}\\hfill\\textit\{Expected", tex)
    if m:
        f["college"] = _plain(m.group(1))
    m = re.search(r"\\textbf\{Technical Skills:\}\s*(.*?)(?:\\par|$)", tex, re.M)
    if m:
        f["skills_text"] = _plain(m.group(1))
        f["skills"] = _split_skills(f["skills_text"])
    return f


def resume_text(tex: str) -> str:
    """The resume as plain text, the way resume.md holds it (what Claude reads)."""
    return build().to_markdown(build().parse_tex(tex))


def work(tex: str) -> list:
    """The work history the forms fill, read from the resume (same shape as profile_loader.resume_work)."""
    from . import profile_loader
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "resume.md"
        p.write_text(resume_text(tex), encoding="utf-8")
        return profile_loader.resume_work(p)


# ---------- one run: a tailored resume for this posting only ----------
def apply_run(profile: dict, tex: str, base_tex: str) -> tuple:
    """Put the tailored resume's facts in this run's profile. Returns (swaps for the written context, changed names)."""
    new, old = facts(tex), facts(base_tex)
    edu = profile.setdefault("education", {})
    changed = []
    for k in ("grad_month", "grad_year", "gpa", "degree", "major", "college"):
        if new.get(k) and new.get(k) != old.get(k):
            edu[k] = float(new[k]) if k == "gpa" else new[k]
            changed.append(k)
    if new.get("skills_text") and new["skills_text"] != old.get("skills_text"):
        profile["skills_text"], profile["skills"] = new["skills_text"], new["skills"]
        changed.append("skills")
    try:
        w = work(tex)
        if w != work(base_tex):
            profile["work"] = w
            changed.append("work")
    except Exception:
        pass
    return _swaps(old, new), changed


def _swaps(old: dict, new: dict) -> list:
    out = []
    if old.get("grad") and new.get("grad") and old["grad"] != new["grad"]:
        out.append((_full(old), _full(new)))
        out.append((old["grad"], new["grad"]))
        out.append((f"Graduation year: {old.get('grad_year')}", f"Graduation year: {new.get('grad_year')}"))
    for k, label in (("gpa", "cumulative"), ("major_gpa", "major")):
        if old.get(k) and new.get(k) and old[k] != new[k]:
            out.append((f"{label} GPA {old[k]}", f"{label} GPA {new[k]}"))
            out.append((f"{old[k]} ({label})", f"{new[k]} ({label})"))
            out.append((f"{label} {old[k]}", f"{label} {new[k]}"))
            if k == "major_gpa":
                out.append((f"GPA is {old[k]}", f"GPA is {new[k]}"))
    return out


def _full(f: dict) -> str:
    m = f.get("grad_month")
    return f"{MONTH_NAMES[int(m) - 1]} {f['grad_year']}" if m else f.get("grad_year", "")


# ---------- the main resume changed: update the files the app reads ----------
def _rw(path, fn):
    raw = path.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    new = fn(text)
    if new != text:
        path.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
        return True
    return False


def _yaml_set(text: str, key: str, value: str, quoted: bool) -> str:
    v = f'"{value}"' if quoted else value
    return re.sub(rf'^(\s*{key}:\s*)("[^"\n]*"|[^#\n]*?)(\s*(?:#.*)?)$',
                  lambda m: m.group(1) + v + m.group(3), text, count=1, flags=re.M)


def sync_files(tex: str) -> list:
    """Copy the main resume's facts into profile.yaml and answers.md (resume.md is synced by the caller).
    Returns the names of the facts that changed."""
    new = facts(tex)
    changed = []

    def profile(t):
        cur = {}
        for k in ("grad_month", "grad_year", "gpa", "degree", "major", "college", "skills_text"):
            m = re.search(rf'^\s*{k}:\s*"?([^"#\n]*?)"?\s*(?:#.*)?$', t, re.M)
            cur[k] = m.group(1).strip() if m else ""
        mg = re.search(r"major GPA ([0-4]\.\d+)", t)
        cur["major_gpa"] = mg.group(1) if mg else ""
        cur["grad"] = _full(cur) if cur.get("grad_year") else ""
        for k, quoted in (("grad_month", True), ("grad_year", True), ("gpa", False), ("degree", False),
                          ("major", False), ("college", False), ("skills_text", False)):
            if new.get(k) and new[k] != cur.get(k):
                t = _yaml_set(t, k, new[k], quoted)
                changed.append(k)
        if new.get("skills") and "skills_text" in changed:
            t = re.sub(r"^skills:\s*\[.*\]\s*$", "skills: [" + ", ".join(new["skills"]) + "]", t, count=1, flags=re.M)
        nf = dict(new)
        if "grad_month" not in nf and cur.get("grad_month"):
            nf["grad_month"] = cur["grad_month"]
        for a, b in _swaps(cur, nf):
            t = t.replace(a, b)
        sync_files.old = cur
        return t

    _rw(paths.PROFILE, profile)
    old = sync_files.old
    nf = dict(new)
    if "grad_month" not in nf and old.get("grad_month"):
        nf["grad_month"] = old["grad_month"]
    sw = _swaps(old, nf)
    if sw:
        _rw(paths.STANDING_MD, lambda t: _apply(t, sw))
        if old.get("major_gpa") != new.get("major_gpa") and new.get("major_gpa"):
            changed.append("major_gpa")
    return sorted(set(changed))


def _apply(t, swaps):
    for a, b in swaps:
        t = t.replace(a, b)
    return t
