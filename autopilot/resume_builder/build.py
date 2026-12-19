"""Build, check and publish the user's resume from the one source file.

Source of truth: profile/latex/resume_base.tex

    python autopilot/resume_builder/build.py              compile + check + sync resume.md (no publish)
    python autopilot/resume_builder/build.py --publish    also copy First_Last_Resume.pdf (May 2028) and
                                              write First_Last_Resume.docx (May 2029) to the
                                              resume folder named in profile/local-paths.md

Exit code 0 = all checks passed, 1 = a check failed (nothing is published then).
"""
import argparse, json, re, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # autopilot/resume_builder/build.py -> project folder
HERE = Path(__file__).resolve().parent
TEX = ROOT / "profile" / "latex" / "resume_base.tex"
PDF = ROOT / "profile" / "latex" / "resume_base.pdf"
RESUME_MD = ROOT / "profile" / "resume.md"
LOCAL_PATHS = ROOT / "profile" / "local-paths.md"
TECTONIC = HERE / "tectonic" / "tectonic.exe"
MIN_MARGIN_IN = 0.48          # 0.5in rule; 0.02in slack for font ascenders
MAX_BULLET_LINES = 3


# ---------- tex -> structure ----------
def unescape(s):
    s = s.replace(r"\$", "$").replace(r"\&", "&").replace(r"\%", "%").replace("~", " ")
    s = re.sub(r"\\href\{[^}]*\}\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\$\|\$", "|", s)
    s = re.sub(r"\\text(?:bf|it)\{([^}]*)\}", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_tex(tex):
    body = tex.split(r"\begin{document}", 1)[1].split(r"\end{document}", 1)[0]
    name = re.search(r"\\textbf\{([^}]*)\}\}", body).group(1)
    contact = unescape(re.search(r"\\\\\[3pt\]\s*(.*?)\s*\\end\{center\}", body, re.S).group(1))
    sections = []
    for chunk in re.split(r"\\sect\{", body)[1:]:
        title, rest = chunk.split("}", 1)
        sec = {"title": title, "blocks": []}
        # entries
        # an entry may have no bullets (the incoming offer): its itemize, when there is one, must follow it directly
        for m in re.finditer(r"\\entry\{(.*?)\}\{(.*?)\}\{(.*?)\}\{(.*?)\}(?:\s*\\begin\{itemize\}(.*?)\\end\{itemize\})?", rest, re.S):
            sec["blocks"].append({"type": "entry", "org": unescape(m.group(1)), "loc": unescape(m.group(2)),
                                  "role": unescape(m.group(3)), "dates": unescape(m.group(4)),
                                  "bullets": [unescape(b) for b in re.findall(r"\\item\s+(.*)", m.group(5) or "")]})
        if not sec["blocks"]:
            pre = rest.split(r"\begin{itemize}")[0]
            lines = []
            for ln in pre.splitlines():
                if r"\hfill" in ln:
                    l, r = ln.split(r"\hfill", 1)
                    style = lambda s: "bold" if r"\textbf" in s else ("italic" if r"\textit" in s else "")
                    lines.append({"left": unescape(l.replace(r"\par", "")), "right": unescape(r.replace(r"\par", "")),
                                  "lstyle": style(l), "rstyle": style(r)})
                elif ln.strip().startswith(r"\textbf{") and ":" in ln:
                    lab = re.match(r"\\textbf\{([^}]*)\}\s*(.*?)(\\par)?\s*$", ln.strip())
                    lines.append({"label": lab.group(1), "text": unescape(lab.group(2))})
            bullets = []
            if r"\begin{itemize}" in rest:
                items = rest.split(r"\begin{itemize}", 1)[1].split(r"\end{itemize}", 1)[0]
                bullets = [unescape(b) for b in re.findall(r"\\item\s+(.*)", items)]
            sec["blocks"].append({"type": "plain", "lines": lines, "bullets": bullets})
        sections.append(sec)
    return {"name": name, "contact": contact, "sections": sections}


def to_markdown(res):
    out = [res["name"], res["contact"], ""]
    for sec in res["sections"]:
        out.append(sec["title"])
        for b in sec["blocks"]:
            if b["type"] == "entry":
                out += [f'{b["org"]}, {b["loc"]}', f'{b["role"]}, {b["dates"]}']
                out += [f"- {x}" for x in b["bullets"]]
                out.append("")
            else:
                ls = b["lines"]
                if ls and "left" in ls[0]:
                    out.append(f'{ls[0]["left"]}, {ls[0]["right"]}')
                    out += [f'{l["left"]}, {l["right"]}' for l in ls[1:]]
                out += [f'{l["label"]} {l["text"]}' for l in ls if "label" in l]
                out += [f"- {x}" for x in b["bullets"]]
                out.append("")
        if out[-1] != "":
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def sync_resume_md(res):
    raw = RESUME_MD.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    old = raw.replace("\r\n", "\n")
    head = old.split("\n" + res["name"] + "\n", 1)[0]
    head = re.sub(r"Last synced to .*?\n", "Last synced to profile/latex/resume_base.tex by autopilot/resume_builder/build.py.\n", head)
    new = head.rstrip("\n") + "\n\n" + to_markdown(res)
    if new == old:
        return False
    RESUME_MD.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    return True


# ---------- compile + check ----------
def compile_pdf():
    if not TECTONIC.exists():
        sys.exit(f"Missing {TECTONIC}. Put tectonic.exe there (see .claude/skills/resume/SKILL.md).")
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run([str(TECTONIC), "-X", "compile", str(TEX), "--outdir", td],
                           capture_output=True, text=True)
        built = Path(td) / "resume_base.pdf"
        if r.returncode != 0 or not built.exists():
            print(r.stdout[-2000:], r.stderr[-2000:])
            sys.exit("LaTeX compile failed.")
        shutil.copyfile(built, PDF)


def check_pdf():
    import fitz
    doc = fitz.open(str(PDF))
    page = doc[0]
    problems, report = [], {"pages": len(doc)}
    if len(doc) != 1:
        problems.append(f"{len(doc)} pages (must be 1)")
    z = 4
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
    w, h, n, s = pm.width, pm.height, pm.n, pm.samples
    dark = lambda x, y: min(s[(y * w + x) * n:(y * w + x) * n + 3]) < 200
    cols = [x for x in range(w) if any(dark(x, y) for y in range(0, h, 2))]
    rows = [y for y in range(h) if any(dark(x, y) for x in range(0, w, 2))]
    dpi = 72 * z
    m = {"left": cols[0] / dpi, "right": (w - 1 - cols[-1]) / dpi, "top": rows[0] / dpi, "bottom": (h - 1 - rows[-1]) / dpi}
    report["margins_in"] = {k: round(v, 3) for k, v in m.items()}
    for k, v in m.items():
        if v < MIN_MARGIN_IN:
            problems.append(f"{k} margin {v:.3f}in (min 0.5)")
    # bullet line counts
    # a bullet's wrapped lines start indented (past the bullet); headers start at the margin
    lines = [("".join(sp["text"] for sp in l["spans"]).strip(), l["spans"][0]["origin"][1], l["bbox"][0])
             for b in page.get_text("dict")["blocks"] for l in b.get("lines", [])]
    lines.sort(key=lambda t: (round(t[1], 1), t[2]))
    left_edge = min(x for _, _, x in lines)
    bullets, cur, last_y = [], None, None
    for text, y, x in lines:
        if not text or (last_y is not None and abs(y - last_y) < 0.5):
            continue  # same baseline (right-aligned text on a header line)
        last_y = y
        if text[:1] in "\u2022\u25cf":
            cur = [text[1:].strip(), 1]
            bullets.append(cur)
        elif cur and x > left_edge + 15:
            cur[1] += 1
        else:
            cur = None
    report["bullets"] = [{"lines": c, "start": t[:60]} for t, c in bullets]
    for t, c in bullets:
        if c > MAX_BULLET_LINES:
            problems.append(f"bullet runs {c} lines: {t[:50]}...")
    text = page.get_text()
    if "\u2013" in text or "\u2014" in text:
        problems.append("en/em dash found (use plain hyphens)")
    return problems, report


# ---------- publish ----------
def resume_folder():
    if LOCAL_PATHS.exists():
        m = re.search(r"resume_folder:\s*(.+)", LOCAL_PATHS.read_text(encoding="utf-8"))
        if m:
            return Path(m.group(1).strip())
    sys.exit(f"Add a line 'resume_folder: <path>' to {LOCAL_PATHS}")


def publish(res):
    folder = resume_folder()
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PDF, folder / "First_Last_Resume.pdf")
    data = json.loads(json.dumps(res))
    for sec in data["sections"]:
        for b in sec["blocks"]:
            for l in b.get("lines", []):
                if "right" in l:
                    l["right"] = re.sub(r"Expected May \d{4}", "Expected May 2029", l["right"])
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(data, f)
    r = subprocess.run(["node", str(HERE / "make_docx.js"), f.name, str(folder / "First_Last_Resume.docx")],
                       capture_output=True, text=True, cwd=str(HERE))
    Path(f.name).unlink(missing_ok=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        sys.exit("Word file build failed (run 'npm install' in autopilot/resume_builder).")
    return folder


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true")
    a = ap.parse_args()
    res = parse_tex(TEX.read_text(encoding="utf-8"))
    compile_pdf()
    problems, report = check_pdf()
    md_changed = sync_resume_md(res)
    print(json.dumps(report, indent=1))
    print("resume.md", "updated" if md_changed else "already in sync")
    if problems:
        print("CHECKS FAILED:\n- " + "\n- ".join(problems))
        sys.exit(1)
    print("CHECKS PASSED")
    if a.publish:
        folder = publish(res)
        print(f"PUBLISHED to {folder}: First_Last_Resume.pdf (May 2028), First_Last_Resume.docx (May 2029)")


if __name__ == "__main__":
    main()
