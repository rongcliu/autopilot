"""Draft the company-specific answers before a run, so the fill never waits on Claude for them.

When an application lands in the tracker (the job finder, a pasted link, + New), the page asks for drafts.
One job at a time, on a background thread:
  1. read the posting (one plain GET of the link the applicant saved; the JobPosting data or the page text),
  2. ask Claude (the same `claude -p` call the fill uses, no tools) for three answers:
     why this firm, why this role, why I am a good fit,
  3. save them in profile/learned_answers.json for that employer, marked Needs review.
At fill time answers.AnswerStore.lookup() matches a form's "Why Evercore?" / "What draws you to Evercore?" to the
drafted "why_company" answer, so no Claude call is made for it. The applicant reviews and edits the drafts in Today before
pressing Fill. Drafts never replace an answer the applicant wrote or approved.

State (which jobs were drafted, failed or are waiting) is in .local/apply_desktop/drafts.json.
"""
import html
import json
import os
import re
import threading
import urllib.request
from datetime import datetime
from pathlib import Path

from . import answers as answers_mod
from . import claude_cli, paths, profile_loader

STATE = paths.LOCAL / "drafts.json"
MAX_FETCH = 1_500_000
FETCH_TIMEOUT = 15
MAX_JOBS = 400              # remembered jobs; oldest drop off
INTENTS = tuple(answers_mod.INTENT_QUESTIONS)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def job_key(company: str, role: str) -> str:
    return answers_mod.firm_key(company) + "|" + answers_mod.saved_key(role)


def _strip(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h\d)>", "\n", markup)
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def posting_text(page: str) -> str:
    """The job description from a posting page: JobPosting data first, then the meta description, then the text."""
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and isinstance(item.get("description"), str):
                text = _strip(item["description"])
                if len(text) > 200:
                    return text[:6000]
    body = _strip(page)
    if len(body) > 600:
        return body[:6000]
    m = re.search(r'(?is)<meta[^>]+(?:property|name)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']+)', page)
    return (html.unescape(m.group(1)).strip() if m else body)[:6000]


def fetch_posting(url: str) -> str:
    """One GET of the posting. Returns "" when it cannot be read (JavaScript-only pages, sign-in walls)."""
    if not re.match(r"(?i)^https?://", url or ""):
        return ""
    from .runner import unwrap_url
    req = urllib.request.Request(unwrap_url(url), headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as r:
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return ""
            raw = r.read(MAX_FETCH)
            charset = r.headers.get_content_charset() or "utf-8"
    except Exception:
        return ""
    return posting_text(raw.decode(charset, errors="replace"))


class Drafter:
    def __init__(self, store: answers_mod.AnswerStore, claude_command=None, fetch=fetch_posting, state_path: Path = STATE):
        self.store = store
        self.claude_command = claude_command
        self.fetch = fetch
        self.path = state_path
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.jobs: dict[str, dict] = self._read()
        for j in self.jobs.values():           # a draft cut off by closing the app goes again
            if j.get("status") == "drafting":
                j["status"] = "queued"
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        if any(j.get("status") == "queued" for j in self.jobs.values()):
            self.wake.set()

    # ---------- state ----------
    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        keep = dict(sorted(self.jobs.items(), key=lambda kv: kv[1].get("at", ""))[-MAX_JOBS:])
        self.jobs = keep
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- api ----------
    def request(self, items: list, again: bool = False) -> int:
        """Queue drafts for these {company, role, url} jobs. Known jobs are skipped unless again=True."""
        added = 0
        with self.lock:
            for it in items[:100] if isinstance(items, list) else []:
                if not isinstance(it, dict):
                    continue
                company, role = str(it.get("company") or "").strip()[:120], str(it.get("role") or "").strip()[:200]
                url = str(it.get("url") or "").strip()[:2000]
                if len(answers_mod.firm_key(company)) < 2:
                    continue
                k = job_key(company, role)
                old = self.jobs.get(k)
                if old and not again and (old.get("status") != "failed" or old.get("tries", 0) >= 2):
                    continue
                if old and old.get("status") in ("queued", "drafting"):
                    continue
                self.jobs[k] = {"company": company, "role": role, "url": url or (old or {}).get("url", ""),
                                "status": "queued", "at": datetime.now().isoformat(timespec="seconds"),
                                "tries": (old or {}).get("tries", 0) if not again else 0}
                added += 1
            if added:
                self._write()
                self.wake.set()
        return added

    def status(self, items: list) -> list[dict]:
        """For each {company, role}: the draft status and the drafted answers a run would use."""
        self.store.load()
        out = []
        with self.lock:
            for it in items[:300] if isinstance(items, list) else []:
                if not isinstance(it, dict):
                    continue
                company, role = str(it.get("company") or ""), str(it.get("role") or "")
                j = self.jobs.get(job_key(company, role)) or {}
                drafts = [{"key": k, "intent": e["intent"], "q": e["q"], "v": e["v"], "review": bool(e.get("review"))}
                          for k, e in self.store.drafts_of(company, role)]
                drafts.sort(key=lambda d: INTENTS.index(d["intent"]) if d["intent"] in INTENTS else 9)
                out.append({"id": it.get("id"), "status": j.get("status") or ("ready" if drafts else ""),
                            "error": j.get("error", ""), "posting": j.get("posting", None), "drafts": drafts})
        return out

    # ---------- work ----------
    def _loop(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            while True:
                with self.lock:
                    nxt = next(((k, j) for k, j in sorted(self.jobs.items(), key=lambda kv: kv[1].get("at", ""))
                                if j.get("status") == "queued"), None)
                    if not nxt:
                        break
                    k, j = nxt
                    j["status"] = "drafting"
                    self._write()
                try:
                    result = self.draft_one(j)
                except Exception as e:     # never let one job stop the drafter
                    result = {"status": "failed", "error": f"{type(e).__name__}: {e}"[:200]}
                with self.lock:
                    if k in self.jobs:
                        self.jobs[k].update(result)
                        if result.get("status") == "failed":
                            self.jobs[k]["tries"] = self.jobs[k].get("tries", 0) + 1
                        self._write()

    def draft_one(self, job: dict) -> dict:
        try:
            profile = profile_loader.load()
        except profile_loader.ProfileError as e:
            return {"status": "failed", "error": str(e)[:200]}
        enabled, model = profile_loader.claude_settings(profile)
        if not enabled:
            return {"status": "off", "error": "Claude is turned off in profile.yaml"}
        company, role = job["company"], job["role"]
        self.store.load()
        have = {e["intent"] for _, e in self.store.drafts_of(company, role)
                if not e.get("review") or e.get("src") == "you"}
        todo = [i for i in INTENTS if i not in have]
        if not todo:
            return {"status": "ready", "error": ""}
        text = self.fetch(job.get("url", "")) if job.get("url") else ""
        questions = [{"key": i, "kind": "text", "maxLength": 1500,
                      "question": answers_mod.intent_question(i, company, role)}
                     for i in todo]
        info = {"company": company, "title": role, "url": job.get("url", "")}
        if text:
            info["description"] = text
        prompt = claude_cli.build_prompt(info, questions, profile_loader.about_text(profile), [])
        model = claude_cli.pick_model(questions, model, profile_loader.essay_model(profile))
        try:
            got = claude_cli.ask(prompt, model, self.claude_command)
        except claude_cli.ClaudeError as e:
            return {"status": "failed", "error": str(e)[:200], "posting": bool(text)}
        saved = 0
        for a in got:
            if a["key"] in todo and a["answer"]:
                if self.store.add_draft(company, role, a["key"], a["answer"], job.get("url", "")):
                    saved += 1
        if not saved and not have:
            return {"status": "failed", "error": "Claude returned no answers", "posting": bool(text)}
        return {"status": "ready", "error": "", "posting": bool(text)}
