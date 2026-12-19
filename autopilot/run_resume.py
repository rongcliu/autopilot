"""Which resume each application gets, and a copy of it for the run log.

- The main resume shows the profile's graduation date (education.grad_year). When the profile also gives a later
  possible date (education.alt_grad, like "May 2029"), a posting that asks for graduates of that later year gets a
  copy of the main resume with the later date, and the form answers use it too. Any other posting gets the main
  resume as it is.
- The incoming offer goes on the resume only in those later-date copies. It lives in its own file,
  profile/latex/incoming_offer.tex (one \\entry{...} block, like the ones under PROFESSIONAL EXPERIENCE), and is put
  at the top of PROFESSIONAL EXPERIENCE. The main resume never shows it.
- A resume the user approved for a posting in Tailor always wins: it is used exactly as approved.
- Every application keeps a copy of the exact file it uploaded in .local/apply_desktop/run_resumes/<id>/, so the run
  log can show a preview of it and open it in Word.
"""
import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

import yaml

from . import paths, tailor

DIR = paths.LOCAL / "run_resumes"
OFFER_FILE = paths.OFFER_TEX


def _education() -> dict:
    try:
        data = yaml.safe_load(paths.PROFILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    edu = data.get("education") if isinstance(data, dict) else None
    return edu if isinstance(edu, dict) else {}


_EDU = _education()
MAIN_YEAR = str(_EDU.get("grad_year") or "").strip()
LATER_GRAD = str(_EDU.get("alt_grad") or "").strip()            # "May 2029", or "" when there is no later date
LATER_YEAR = (re.findall(r"20\d\d", LATER_GRAD) or [""])[0]
KEEP = 400
ID = re.compile(r"[0-9a-f]{12}")

# words that make a nearby year a graduation year: "graduating in Spring 2029", "Class of 2029", "expected graduation"
GRAD_CUE = re.compile(r"graduat\w*|class of|grad(?:uation)?\s+(?:date|year|between|in|by)|\bgrads?\b|"
                      r"degree (?:completion|conferral)|complet\w* (?:of )?(?:your |their |a |the )?(?:degree|studies|program)|"
                      r"expected (?:to )?(?:complet|finish)\w*", re.I)


SENTENCE_END = re.compile(r"[!?;\n]+|\.\s+(?=[A-Z])")


def grad_years(text: str) -> set:
    """Every year a posting names next to a graduation cue ("2028 or 2029 graduates" -> {"2028", "2029"})."""
    text = text or ""
    years = set()
    for m in GRAD_CUE.finditer(text):
        # the cue's own sentence only ("Founded in 2029. Graduate by 2028" is a 2028 posting)
        lo = max([0, m.start() - 90] + [b.end() for b in SENTENCE_END.finditer(text, max(0, m.start() - 90), m.start())])
        hi = min([len(text), m.end() + 150] + [b.start() for b in SENTENCE_END.finditer(text, m.end(), m.end() + 150)][:1])
        window = text[lo:hi]
        years.update(re.findall(r"(?<!\d)(20[2-3]\d)(?!\d)", window))
        if m.group(0).lower() == "class of":
            years.update("20" + y for y in re.findall(r"class of\s*['’](\d\d)\b", window, re.I))
    return years


def choose(text: str) -> dict:
    """{"grad": LATER_GRAD, "why": ...} when the posting takes graduates of the later year, else {} (the main resume)."""
    years = grad_years(text)
    if LATER_YEAR and LATER_YEAR in years:
        both = bool(MAIN_YEAR) and MAIN_YEAR in years
        return {"grad": LATER_GRAD, "why": "posting asks for " + (f"{MAIN_YEAR} or {LATER_YEAR}" if both else LATER_YEAR) + " graduates"}
    return {}


def offer_block() -> str:
    """The incoming offer's LaTeX, or "" when there is none yet (comment lines are left out)."""
    try:
        raw = OFFER_FILE.read_text(encoding="utf-8")
    except OSError:
        return ""
    keep = [ln for ln in raw.splitlines() if not ln.lstrip().startswith("%")]
    block = "\n".join(keep).strip()
    return block if "\\entry{" in block else ""


EXPERIENCE = re.compile(r"(\\sect\{PROFESSIONAL EXPERIENCE\}[^\n]*\n)")


def later_tex(base_tex: str, with_offer: bool = True) -> tuple:
    """The later-graduation copy of the main resume. Returns (tex, offer included)."""
    tex = tailor.set_grad(base_tex, LATER_GRAD)
    offer = offer_block() if with_offer else ""
    if offer and EXPERIENCE.search(tex):
        tex = EXPERIENCE.sub(lambda m: m.group(1) + offer + "\n\n", tex, count=1)
        # the offer adds 2 lines: top/bottom margins 0.5in -> 0.4in keep it on 1 page (sides stay, so lines wrap the same)
        tex = tex.replace("[margin=0.5in]{geometry}", "[margin=0.5in,top=0.4in,bottom=0.4in]{geometry}", 1)
        return tex, True
    return tex, False


def keep(upload: Path, tex: str, info: dict) -> str:
    """Store a copy of the file this application uploads (and its LaTeX). Returns the copy's id."""
    rid = uuid.uuid4().hex[:12]
    d = DIR / rid
    d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(upload, d / upload.name)
    (d / "resume.tex").write_text(tex, encoding="utf-8", newline="\n")
    (d / "info.json").write_text(json.dumps({**info, "file": upload.name, "made": datetime.now().isoformat(timespec="seconds")},
                                            indent=1), encoding="utf-8")
    _prune()
    return rid


def _prune():
    try:
        folders = sorted((p for p in DIR.iterdir() if p.is_dir() and ID.fullmatch(p.name)), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    for old in folders[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)


def folder(rid: str) -> Path:
    if not isinstance(rid, str) or not ID.fullmatch(rid):
        raise FileNotFoundError("That resume copy is not there any more.")
    d = DIR / rid
    if not d.is_dir():
        raise FileNotFoundError("That resume copy is not there any more.")
    return d


def uploaded_file(rid: str) -> Path:
    d = folder(rid)
    info = json.loads((d / "info.json").read_text(encoding="utf-8"))
    f = d / Path(str(info.get("file") or "")).name
    if not f.is_file():
        raise FileNotFoundError("That resume copy is not there any more.")
    return f


def preview(rid: str, t) -> dict:
    """A picture of the resume this application used (built once with Tectonic), else its text."""
    d = folder(rid)
    tex = (d / "resume.tex").read_text(encoding="utf-8")
    info = json.loads((d / "info.json").read_text(encoding="utf-8"))
    pdf = d / tailor.PDF_NAME
    problem = ""
    if not pdf.is_file() and t is not None:
        problem = t._compile(tex, pdf)
    out = {"info": info, "preview": "", "text": "", "problems": []}
    if pdf.is_file():
        out["preview"] = tailor.preview_png(pdf)
        out["problems"] = tailor.check_pdf(pdf, tex)
    if not out["preview"]:
        from . import resume_facts
        try:
            out["text"] = resume_facts.resume_text(tex)
        except Exception:
            out["text"] = ""
        if problem:
            out["problems"].append(problem)
    return out


def open_in_word(rid: str):
    f = uploaded_file(rid)
    if hasattr(os, "startfile"):
        os.startfile(f)
