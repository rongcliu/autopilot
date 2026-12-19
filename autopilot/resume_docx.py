"""The Word copy of a resume: what fills upload (Word files, not PDFs).

Built from the same LaTeX as the PDF with resume_builder/make_docx.js (the resume tool's Word builder), and rebuilt
whenever the .tex or the PDF is newer than it, so resume edits and tailored copies carry over by themselves.
If it cannot be built (no Node.js), the fill uploads the PDF and says so in the run log.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import paths, profile_loader

NAME = profile_loader.resume_basename() + ".docx"
PDF_NAME = NAME[:-5] + ".pdf"   # the name employers see: First_Last_Resume.docx
TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TOOL = paths.RESUME_BUILDER
BASE_TEX = paths.BASE_TEX


def _node() -> str:
    found = shutil.which("node")
    if found:
        return found
    for p in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe",
              Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe"):
        if p.is_file():
            return str(p)
    raise RuntimeError("Node.js was not found")


def build(tex: str, out: Path) -> Path:
    """Write the Word version of this LaTeX resume to out."""
    from . import resume_facts
    data = resume_facts.build().parse_tex(tex)
    tb = re.search(r"\\usepackage\[[^\]]*\btop=([\d.]+)in", tex)   # May 2029 copy: tighter top/bottom margins
    if tb:
        data["margin_tb_in"] = float(tb.group(1))
    with tempfile.TemporaryDirectory(prefix="apply_docx_") as tmp:
        src, built = Path(tmp) / "resume.json", Path(tmp) / NAME
        src.write_text(json.dumps(data), encoding="utf-8")
        proc = subprocess.run([_node(), str(TOOL / "make_docx.js"), str(src), str(built)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                              cwd=str(TOOL), creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if proc.returncode or not built.is_file() or built.stat().st_size < 1000:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise RuntimeError("the Word builder failed" + (f": {detail[-1][:200]}" if detail else ""))
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        shutil.copyfile(built, part)
        os.replace(part, out)
    return out


def for_pdf(pdf: Path, tex_file: Path) -> Path:
    """The .docx beside this PDF, (re)built from tex_file when it is missing or older than the PDF or the .tex."""
    out = pdf.with_name(NAME)
    newest = max((f.stat().st_mtime for f in (pdf, tex_file) if f.is_file()), default=0)
    if not out.is_file() or out.stat().st_mtime < newest:
        build(tex_file.read_text(encoding="utf-8"), out)
    return out
