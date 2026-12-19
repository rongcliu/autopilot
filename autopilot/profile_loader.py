"""Load and check profile/profile.yaml, then turn it into the object the fill engine expects.

Work history is not typed into profile.yaml. It is read from the PROFESSIONAL EXPERIENCE section of
profile/resume.md (the text copy of the resume PDF), so titles, dates and bullets always match the resume.

Every problem is reported as a plain sentence naming the exact setting, so a typo in the profile
stops the run with a clear message instead of filling a form with a wrong value.
"""
import json
import re
from pathlib import Path

import yaml

from . import paths


class ProfileError(Exception):
    """The profile cannot be used. str(error) lists every problem, one per line."""


MMYYYY = re.compile(r"^(0[1-9]|1[0-2])/\d{4}$")
YEAR = re.compile(r"^\d{4}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
BULLETS = re.compile(r"[•●▪‣⁃◦]")


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DATE = r"([A-Za-z]{3,9})\.?\s+(\d{4})"
ROLE_LINE = re.compile(rf"^(?P<title>.+),\s*(?P<start>{DATE})\s*-\s*(?P<end>{DATE}|Present)\s*$")


def _mmyyyy(text: str) -> str:
    m = re.fullmatch(DATE, text.strip())
    if not m:
        return ""
    month = MONTHS.get(m.group(1)[:3].lower())
    return f"{month:02d}/{m.group(2)}" if month else ""


def resume_work(path: Path = None) -> list[dict]:
    """Every job under PROFESSIONAL EXPERIENCE in resume.md, in resume order, exactly as written.

    Each job is three parts: "Company, City, ST", then "Title, Mon. YYYY - Mon. YYYY|Present",
    then "- bullet" lines. Raises ProfileError when the section is missing or a job is malformed.
    """
    path = path or paths.RESUME_MD
    if not path.is_file():
        raise ProfileError(f"The resume text is missing: {path}. Work history is read from it.")
    lines = [l.rstrip() for l in path.read_text(encoding="utf-8").splitlines()]
    try:
        start = lines.index("PROFESSIONAL EXPERIENCE") + 1
    except ValueError:
        raise ProfileError(f"{path.name} has no 'PROFESSIONAL EXPERIENCE' heading, so work history cannot be read.")
    section = []
    for line in lines[start:]:
        if line.strip() and line.strip().isupper() and not line.startswith("-"):
            break   # next heading, e.g. LEADERSHIP ACTIVITIES
        section.append(line.strip())
    jobs, i = [], 0
    section = [l for l in section if l]
    while i < len(section):
        head = section[i]
        role = ROLE_LINE.match(section[i + 1]) if i + 1 < len(section) else None
        if head.startswith("-") or not role:
            raise ProfileError(f"{path.name}: could not read the job starting at '{head}'. "
                               "Expected 'Company, City, ST' then 'Title, Mon. YYYY - Mon. YYYY' then '- bullet' lines.")
        company, _, location = head.rpartition(", ")
        company, location = (company, location) if company else (head, "")
        if re.fullmatch(r"[A-Z]{2}", location) and ", " in company:   # "Company, City, ST"
            company, _, city = company.rpartition(", ")
            location = f"{city}, {location}"
        i += 2
        bullets = []
        while i < len(section) and section[i].startswith("-"):
            bullets.append(section[i])
            i += 1
        end = "" if role.group("end") == "Present" else _mmyyyy(role.group("end"))
        jobs.append({"title": role.group("title").strip(), "company": company.strip(), "location": location.strip(),
                     "start": _mmyyyy(role.group("start")), "end": end, "description": "\n".join(bullets)})
    if not jobs:
        raise ProfileError(f"{path.name} lists no jobs under PROFESSIONAL EXPERIENCE.")
    return jobs


def resume_current_role(path: Path = None) -> dict:
    """Where the user is now, for a form's "Current company" / "Current title": the first job marked Present, else the
    first leadership role marked Present (both in resume.md, in resume order). Empty when nothing is current."""
    path = path or paths.RESUME_MD
    job = next((j for j in resume_work(path) if not j["end"]), None)
    if job:
        return {"company": job["company"], "title": job["title"]}
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines()]
    if "LEADERSHIP ACTIVITIES" in lines:
        section = [l for l in lines[lines.index("LEADERSHIP ACTIVITIES") + 1:] if l]
        for head, line in zip(section, section[1:]):
            if head.isupper():
                break   # the next heading, e.g. SKILLS
            role = ROLE_LINE.match(line)
            if role and role.group("end") == "Present" and not head.startswith("-"):
                return {"company": re.sub(r",\s*[^,]+,\s*[A-Z]{2}$", "", head), "title": role.group("title").strip()}
    return {"company": "", "title": ""}


def _get(data, dotted):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


REQUIRED_TEXT = [
    "name.first", "name.last", "contact.email", "contact.phone", "address.street", "address.city",
    "address.state", "address.state_abbr", "address.zip", "address.country", "address.country_code",
    "education.school", "education.degree", "education.major", "education.grad_month", "education.grad_year",
    "signature", "account_email", "resume_file",
]


def validate(data) -> list[str]:
    problems = []
    if not isinstance(data, dict):
        return ["The file is empty or is not a list of settings (it should start with 'name:')."]
    for key in REQUIRED_TEXT:
        if not _text(_get(data, key)):
            problems.append(f"'{key}' is missing or empty.")
    email = _text(_get(data, "contact.email"))
    if email and not EMAIL.match(email):
        problems.append(f"'contact.email' does not look like an email address (got '{email}').")
    acct = _text(_get(data, "account_email"))
    if acct and not EMAIL.match(acct):
        problems.append(f"'account_email' does not look like an email address (got '{acct}').")
    phone = _text(_get(data, "contact.phone"))
    if phone and not re.fullmatch(r"\d{10}", phone):
        problems.append(f"'contact.phone' must be 10 digits with no spaces or dashes (got '{phone}').")
    zip_ = _text(_get(data, "address.zip"))
    if zip_ and not re.fullmatch(r"\d{5}", zip_):
        problems.append(f"'address.zip' must be 5 digits in quotes, like \"07990\" (got '{zip_}').")
    abbr = _text(_get(data, "address.state_abbr"))
    if abbr and not re.fullmatch(r"[A-Z]{2}", abbr):
        problems.append(f"'address.state_abbr' must be two capital letters, like NJ (got '{abbr}').")
    gpa = _get(data, "education.gpa")
    if gpa is not None and not (isinstance(gpa, (int, float)) and 0 <= gpa <= 4.0):
        problems.append(f"'education.gpa' must be a number from 0 to 4.0 (got '{gpa}').")
    for key in ("education.grad_year", "education.start_year"):
        v = _text(_get(data, key))
        if v and not YEAR.match(v):
            problems.append(f"'{key}' must be a 4-digit year in quotes (got '{v}').")
    month = _text(_get(data, "education.grad_month"))
    if month and not re.fullmatch(r"0[1-9]|1[0-2]", month):
        problems.append(f"'education.grad_month' must be two digits in quotes, like \"05\" (got '{month}').")
    eeo_data = data.get("eeo")
    if eeo_data is not None and not isinstance(eeo_data, dict):
        problems.append("'eeo' must have its answers under it (gender:, race:, hispanic:, veteran:, disability:, transgender:).")
    elif isinstance(eeo_data, dict):
        for key in ("hispanic", "veteran", "disability", "transgender"):
            v = _text(eeo_data.get(key))
            if v and v.lower() not in ("yes", "no"):
                problems.append(f"'eeo.{key}' must be Yes or No, or left out to decline (got '{v}').")

    work = data.get("work")
    if not isinstance(work, list) or not work:
        problems.append("'work' must be a list with at least one job (each starting with '- title:').")
    else:
        for i, job in enumerate(work, 1):
            where = f"work job {i}"
            if not isinstance(job, dict):
                problems.append(f"{where} is not in the 'title: / company: / ...' shape.")
                continue
            where = f"work job {i} ({_text(job.get('company')) or 'no company'})"
            for f in ("title", "company", "start"):
                if not _text(job.get(f)):
                    problems.append(f"{where}: '{f}' is missing.")
            for f in ("start", "end"):
                v = _text(job.get(f))
                if v and not MMYYYY.match(v):
                    problems.append(f"{where}: '{f}' must look like MM/YYYY, for example 09/2026 (got '{v}').")
            if BULLETS.search(_text(job.get("description"))):
                problems.append(f"{where}: the description has bullet characters. Use '-' instead.")

    skills = data.get("skills")
    if not isinstance(skills, list) or not all(isinstance(s, str) and s.strip() for s in skills):
        problems.append("'skills' must be a list like [Microsoft Excel, SQL].")
    languages = data.get("languages")
    if languages is not None and (not isinstance(languages, list) or not all(isinstance(s, str) and s.strip() for s in languages)):
        problems.append("'languages' must be a list like [English].")
    hourly = _get(data, "salary.hourly_ask")
    if hourly is not None and not isinstance(hourly, (int, float)):
        problems.append(f"'salary.hourly_ask' must be a number (got '{hourly}').")
    annual = _text(_get(data, "salary.annual_default"))
    if annual and not annual.isdigit():
        problems.append(f"'salary.annual_default' must be digits only (got '{annual}').")

    resume = _text(data.get("resume_file"))
    if resume:
        p = (paths.ROOT / resume) if not Path(resume).is_absolute() else Path(resume)
        if not p.is_file():
            problems.append(f"'resume_file' points to {p}, which does not exist.")
        elif re.search(r"_base", p.name, re.I):
            problems.append("'resume_file' is a '_base' build. Point it at the clean copy (First_Last_Resume.pdf).")
    claude = data.get("claude", {})
    if claude is not None and not isinstance(claude, dict):
        problems.append("'claude' must have 'enabled:' and 'model:' under it.")
    return problems


def load(path: Path = paths.PROFILE) -> dict:
    """Read and check the profile. Raises ProfileError with every problem listed."""
    if not path.is_file():
        raise ProfileError(f"The profile file is missing: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.MarkedYAMLError as e:
        mark = e.problem_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "somewhere"
        raise ProfileError(f"profile.yaml has a typo at {where}: {e.problem}. "
                           "Check the indentation (spaces, not tabs) and any ':' inside a value (put it in quotes).")
    except yaml.YAMLError as e:
        raise ProfileError(f"profile.yaml could not be read: {e}")
    if isinstance(data, dict):
        if "work" in data:
            raise ProfileError("profile.yaml has a 'work' section. Remove it: work history is read from "
                               "profile/resume.md so it always matches the resume.")
        data["work"] = resume_work()
        data["current_role"] = resume_current_role()
    problems = validate(data)
    if problems:
        raise ProfileError("profile.yaml needs fixing:\n- " + "\n- ".join(problems))
    return data


def resume_path(data: dict) -> Path:
    p = Path(_text(data["resume_file"]))
    return p if p.is_absolute() else paths.ROOT / p


def eeo(data: dict) -> dict:
    """Voluntary self-identification answers (eeo: in profile.yaml). Anything left out is declined on forms."""
    raw = data.get("eeo") or {}
    if not isinstance(raw, dict):
        return {}
    out = {k: _text(raw.get(k)) for k in ("gender", "hispanic", "veteran", "disability", "transgender") if _text(raw.get(k))}
    race = raw.get("race")
    race = [race] if isinstance(race, str) else race if isinstance(race, list) else []
    if race:
        out["race"] = [_text(r) for r in race if _text(r)]
    return out


def profile_major() -> str:
    """The major in profile.yaml ("" when there is none)."""
    try:
        data = yaml.safe_load(paths.PROFILE.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    return _text(_get(data, "education.major")) if isinstance(data, dict) else ""


def networks(data: dict) -> list[dict]:
    """The LinkedIn people searches to offer for a company (networks: in profile.yaml): [{"name", "search"}]."""
    out = []
    for n in data.get("networks") or []:
        if isinstance(n, dict) and _text(n.get("name")) and _text(n.get("search")):
            out.append({"name": _text(n["name"]), "search": _text(n["search"])})
    return out


def resume_basename(data: dict | None = None) -> str:
    """The file name employers see, without extension: First_Last_Resume ("Resume" when the profile has no name)."""
    if data is None:
        try:
            data = yaml.safe_load(paths.PROFILE.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            data = {}
    name = data.get("name") if isinstance(data, dict) else None
    parts = [_text(name.get(k)) for k in ("first", "last")] if isinstance(name, dict) else []
    parts = [re.sub(r"[^A-Za-z0-9-]+", "", p) for p in parts]
    return "_".join([p for p in parts if p] + ["Resume"])


def engine_profile(data: dict) -> dict:
    """The flat object js/engine.js reads as window.__AUTOPILOT_PROFILE."""
    t = lambda k: _text(_get(data, k))
    work = []
    for job in data["work"]:
        end = _text(job.get("end"))
        work.append({
            "title": _text(job.get("title")), "company": _text(job.get("company")),
            "location": _text(job.get("location")), "start": _text(job.get("start")), "end": end,
            "current": not end, "desc": _text(job.get("description")),
        })
    hourly = _get(data, "salary.hourly_ask")
    return {
        "firstName": t("name.first"), "lastName": t("name.last"),
        "fullName": t("name.full") or f"{t('name.first')} {t('name.last')}",
        "email": t("contact.email"), "phone": t("contact.phone"), "linkedin": t("contact.linkedin"),
        "address1": t("address.street"), "city": t("address.city"), "state": t("address.state"),
        "stateAbbr": t("address.state_abbr"), "country": t("address.country"),
        "countryCode": t("address.country_code").lower(), "zip": t("address.zip"), "county": t("address.county"),
        "school": t("education.school"), "college": t("education.college"), "campus": t("education.campus"),
        "degree": t("education.degree"), "major": t("education.major"),
        "gpa": float(_get(data, "education.gpa") or 0) or None,
        "collegeStartYear": t("education.start_year"), "gradYear": t("education.grad_year"),
        "gradMonthYear": f"{t('education.grad_month')}/{t('education.grad_year')}",
        "signature": t("signature"), "work": work,
        "currentCompany": t("current_role.company"), "currentTitle": t("current_role.title"),
        "skills": [s.strip() for s in data["skills"]],
        "languages": [s.strip() for s in data.get("languages") or []],
        "skillsText": t("skills_text") or ", ".join(data["skills"]),
        "salaryDefault": t("salary.annual_default") or "47840",
        "hourlyAsk": hourly if isinstance(hourly, (int, float)) else 23,
        "eeo": eeo(data),
        "resumeName": resume_basename(data) + ".docx",
    }


def engine_profile_js(data: dict) -> str:
    return "window.__AUTOPILOT_PROFILE = " + json.dumps(engine_profile(data), ensure_ascii=False) + ";"


def about_text(data: dict) -> str:
    about = data.get("about") or {}
    if not isinstance(about, dict):
        return ""
    lines = [f"{k.replace('_', ' ').capitalize()}: {_text(v)}" for k, v in about.items() if _text(v)]
    return "\n".join(lines)


def claude_settings(data: dict) -> tuple[bool, str]:
    c = data.get("claude") or {}
    return bool(c.get("enabled", True)), _text(c.get("model")) or "sonnet"


def essay_model(data: dict) -> str:
    """The model for written answers ("Why this company?"): the strongest one unless profile.yaml says otherwise."""
    return _text((data.get("claude") or {}).get("essay_model")) or "opus"
