"""The answer bank: profile/learned_answers.json.

One entry per question, keyed the same way engine.js keys them:
    "<normalized question>": {"q": question, "v": answer, "kind": "text|choice|multi",
                              "src": "claude|typed|next|you", "at": ISO time,
                              "review": true while an AI answer has not been approved,
                              "company": "Acme"  (only for answers that are about one employer)}

Entries without "company" go to the fill engine, which matches them by wording (fuzzy) on every form.
Entries with "company" are used only for that employer (for example "Why Acme?") and only through the
Claude step, so a company-specific essay is never pasted into another employer's form.
Entries with "essay": true (long general answers) are also used only through the Claude step, and only
for the same question word for word, so a long answer never lands in a question that is merely similar.
"""
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

from . import paths


class AnswersError(Exception):
    pass


def saved_key(label: str) -> str:
    """Same as engine.js savedKey()."""
    s = re.sub(r"[^a-z0-9 ]", "", label.lower())
    return re.sub(r"\s+", " ", s).strip()[:120]


def generic(label: str, company: str) -> str:
    """Same as engine.js generic(): the employer's name becomes {company}."""
    if not company or len(company) < 3:
        return label
    return re.sub(r"\b" + re.escape(company) + r"\b", "{company}", label, flags=re.I)


def firm_key(name: str) -> str:
    """Same as app.js firmKey(): "Evercore Inc." and "evercore" are one firm."""
    s = re.sub(r"[^a-z0-9 ]", "", str(name or "").lower())
    s = re.sub(r"\b(inc|llc|lp|llp|group|holdings|partners|co|corp|company|the)\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


# The questions drafted before a run (drafts.py). A form's wording varies ("Why Evercore?", "What draws you to
# Evercore?"), so at fill time a company's draft is matched by what the question asks, not word for word.
INTENT_QUESTIONS = {
    "why_company": "Why are you interested in working at {company}?",
    "why_role": "Why are you interested in the {role} role?",
    "fit": "Why are you a good fit for this role?",
}


def intent_question(intent: str, company: str, role: str) -> str:
    q = INTENT_QUESTIONS[intent].replace("{company}", company or "this firm")
    return q.replace("the {role} role", f"the {role} role" if role else "this role")
_ROLE_WORDS = r"(?:role|position|job|program|programme|internship|opportunity|team|division|group)"


def same_role(a: str, b: str) -> bool:
    """"Investment Banking Summer Analyst" and "2027 Investment Banking Summer Analyst - New York" are one role."""
    wa, wb = (set(saved_key(x).split()) - {"20" + str(y) for y in range(24, 35)} for x in (a, b))
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.75


def intent_of(question: str, company: str = "") -> str:
    """Which drafted question this form question asks, or ""."""
    q = " ".join(str(question or "").lower().split())
    if not q or len(q) > 400:
        return ""
    names = [re.escape(n) for n in {company.lower().strip(), firm_key(company)} if len(n) >= 3]
    firm = r"(?:" + "|".join(names + [r"us\b", r"our (?:firm|company|bank|organization)", r"this (?:firm|company|bank)"]) + r")"
    if re.search(r"good fit|right fit|great fit|strong fit|best fit|why should we (?:hire|select|choose)|"
                 r"what makes you (?:a )?(?:good|great|strong|ideal|qualified)|qualif(?:y|ies|ied) you", q):
        return "fit"
    if re.search(r"\bwhy\b.{0,40}\b(?:this|the) " + _ROLE_WORDS + r"|interest(?:ed)? in (?:this|the) " + _ROLE_WORDS +
                 r"|why (?:are you )?apply(?:ing)?\b|attracts? you to (?:this|the) " + _ROLE_WORDS, q):
        return "why_role"
    if re.search(r"\bwhy\b.{0,40}" + firm + r"|interest(?:ed)? in (?:working (?:at|for|with) )?" + firm +
                 r"|(?:attracts?|draws?|drew) you to " + firm + r"|want to (?:work|join)\b.{0,15}" + firm, q):
        return "why_company"
    return ""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


KINDS = ("text", "choice", "multi")


class AnswerStore:
    def __init__(self, path: Path = paths.ANSWERS):
        self.path = path
        self.lock = threading.RLock()
        self.entries: dict[str, dict] = {}
        self.warnings: list[str] = []

    # ---------- file ----------
    def load(self):
        """Read the file. A typo stops with a clear message and the file is never overwritten."""
        with self.lock:
            self.warnings = []
            if not self.path.exists():
                self.entries = {}
                return self
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                self.entries = {}
                return self
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                raise AnswersError(
                    f"{self.path.name} has a typo at line {e.lineno}, column {e.colno}: {e.msg}. "
                    "Fix it in a text editor, or rename the file to start with an empty answer bank.")
            if not isinstance(data, dict):
                raise AnswersError(f"{self.path.name} must be one {{ ... }} object of questions.")
            clean = {}
            for key, e in data.items():
                if isinstance(e, str):  # very old format: {"question": "answer"}
                    e = {"q": key, "v": e, "kind": "text", "src": "typed", "at": ""}
                if not isinstance(e, dict) or not isinstance(e.get("v"), str) or not e["v"].strip():
                    self.warnings.append(f"Skipped saved answer '{key[:60]}': it has no answer text.")
                    continue
                q = e.get("q") if isinstance(e.get("q"), str) and e["q"].strip() else key
                kind = e.get("kind") if e.get("kind") in KINDS else "text"
                entry = {"q": q, "v": e["v"], "kind": kind, "src": str(e.get("src") or "typed"),
                         "at": str(e.get("at") or "")}
                if e.get("review"):
                    entry["review"] = True
                if isinstance(e.get("company"), str) and e["company"].strip():
                    entry["company"] = e["company"].strip()
                if e.get("essay"):
                    entry["essay"] = True
                for extra in ("used", "used_at", "intent", "role", "draft", "site", "taught", "how"):
                    if extra in e:
                        entry[extra] = e[extra]
                clean[key] = entry
            self.entries = clean
            return self

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # ---------- for the fill engine ----------
    def engine_bank(self) -> dict:
        """Answers any employer's form may use (no company-only essays)."""
        with self.lock:
            return {k: {"q": e["q"], "v": e["v"], "kind": e["kind"], "src": e["src"], "at": e["at"],
                        **({"taught": True, "how": e.get("how") or ""} if e.get("taught") else {})}
                    for k, e in self.entries.items() if not e.get("company") and not e.get("essay")}

    def learn(self, items: list[dict], site: str = ""):
        """Answers the engine saw on the page (The user typed them, or they were on the page when Next was pressed)."""
        changed = 0
        with self.lock:
            for it in items[:200]:
                if not isinstance(it, dict):
                    continue
                key, q, v = it.get("key"), it.get("q"), it.get("v")
                if not all(isinstance(x, str) and x.strip() for x in (key, q, v)) or len(v) > 2000:
                    continue
                old = self.entries.get(key)
                if old and old["v"] == v:
                    continue  # same answer: an unapproved AI answer stays unapproved
                if old and old.get("taught"):
                    continue  # what the user taught in the teach box stays until the user changes it
                kind = it.get("kind") if it.get("kind") in KINDS else "text"
                src = str(it.get("src") or "typed")
                self.entries[key] = {"q": q, "v": v, "kind": kind, "src": src, "at": now(),
                                     **({"review": True} if src == "claude" else {}),
                                     **({"site": site} if site else {})}
                changed += 1
            if changed:
                self.save()
        return changed

    # ---------- for the Claude step ----------
    def lookup(self, question: str, kind: str, options: list[str], company: str, role: str = "", max_length=None):
        """A saved answer for a question about to go to Claude, or None."""
        with self.lock:
            g = generic(question, company)
            for key in (saved_key(f"{company} {g}"), saved_key(g), saved_key(question)):
                e = self.entries.get(key)
                if not e:
                    continue
                if e.get("company") and e["company"].lower() != (company or "").lower():
                    continue
                if e.get("how"):
                    continue  # a taught instruction is worked out again for each job, never reused as is
                if options and kind in ("choice", "multi"):
                    opts = {o.strip().lower() for o in options}
                    if e["v"].strip().lower() not in opts:
                        continue
                e["used"] = int(e.get("used", 0)) + 1
                e["used_at"] = now()
                self.save()
                return e
            e = self.draft_for(question, kind, company, role, max_length)
            if e:
                e["used"] = int(e.get("used", 0)) + 1
                e["used_at"] = now()
                self.save()
            return e

    def draft_for(self, question: str, kind: str, company: str, role: str = "", max_length=None):
        """A drafted answer (drafts.py) for this employer that answers what the question asks, or None."""
        intent = intent_of(question, company) if kind in (None, "", "text") else ""
        firm = firm_key(company)
        if not intent or not firm:
            return None
        with self.lock:
            hits = [e for e in self.entries.values()
                    if e.get("intent") == intent and firm_key(e.get("company", "")) == firm
                    and not (isinstance(max_length, int) and max_length > 0 and len(e["v"]) > max_length)]
            if not hits:
                return None
            # Same role first, then an approved answer, then the newest.
            hits.sort(key=lambda e: (same_role(e.get("role", ""), role), not e.get("review"), e.get("at", "")), reverse=True)
            if intent != "why_company" and len(hits) > 1 and not same_role(hits[0].get("role", ""), role):
                return None   # several roles drafted at this firm and none is this one
            return hits[0]

    def add_draft(self, company: str, role: str, intent: str, value: str, url: str = "") -> str | None:
        """Save one drafted answer, marked Needs review. Never replaces an answer the user wrote or approved."""
        q = intent_question(intent, "{company}", role)
        key = saved_key(f"{company} {intent} {role if intent != 'why_company' else ''}")
        with self.lock:
            old = self.entries.get(key)
            if old and (not old.get("review") or old.get("src") == "you"):
                return None
            self.entries[key] = {"q": q, "v": value.strip(), "kind": "text", "src": "claude", "at": now(),
                                 "review": True, "company": company, "intent": intent, "draft": True,
                                 **({"role": role} if role and intent != "why_company" else {}),
                                 **({"site": url} if url else {})}
            self.save()
        return key

    def drafts_of(self, company: str, role: str = "") -> list[tuple[str, dict]]:
        """Drafted answers that a run at this employer (and role) would use."""
        firm = firm_key(company)
        with self.lock:
            return [(k, e) for k, e in self.entries.items() if e.get("intent") and firm and firm_key(e.get("company", "")) == firm
                    and (e["intent"] == "why_company" or not role or not e.get("role") or same_role(e["role"], role))]

    def add_ai(self, question: str, kind: str, value: str, company: str, company_only: bool, essay: bool) -> str:
        q = generic(question, company)
        key = saved_key(q)
        if company_only:
            key = saved_key(f"{company} {q}")
        with self.lock:
            if self.entries.get(key, {}).get("taught"):
                return key  # never replace what the user taught
            self.entries[key] = {"q": q, "v": value, "kind": kind if kind in KINDS else "text", "src": "claude",
                                 "at": now(), "review": True, **({"company": company} if company_only else {}),
                                 **({"essay": True} if essay and not company_only else {})}
            self.save()
        return key

    def teach(self, question: str, kind: str, answer: str, how: str = "") -> str:
        """Save what the user taught in the run log's teach box. With how (an instruction such as "the top of the posting's
        hourly range"), Claude works the answer out again for each job; without it, answer is used as is. Approved."""
        key = saved_key(question)
        with self.lock:
            self.entries[key] = {"q": question, "v": answer, "kind": kind if kind in KINDS else "text", "src": "you",
                                 "at": now(), "taught": True, **({"how": how} if how else {})}
            self.save()
        return key

    # ---------- for the Answers window ----------
    def rows(self):
        with self.lock:
            return sorted(self.entries.items(), key=lambda kv: (not kv[1].get("review"), kv[1]["q"].lower()))

    def update(self, key: str, value: str):
        with self.lock:
            e = self.entries[key]
            e.update(v=value, src="you", at=now())
            e.pop("review", None)
            self.save()

    def approve(self, key: str):
        with self.lock:
            self.entries[key].pop("review", None)
            self.save()

    def delete(self, key: str):
        with self.lock:
            self.entries.pop(key, None)
            self.save()

    def health(self) -> dict[str, list[str]]:
        """Problems worth a look, by key: two answers to what reads as the same question, an AI answer used on a
        real application before it was approved, and a general answer that names a specific employer."""
        with self.lock:
            items = list(self.entries.items())
            companies = {e["company"].lower() for _, e in items if e.get("company") and len(e["company"]) >= 3}
            out: dict[str, list[str]] = {}
            add = lambda k, msg: out.setdefault(k, []).append(msg)
            words = {k: set(saved_key(e["q"].replace("{company}", "")).split()) for k, e in items}
            for i, (k1, e1) in enumerate(items):
                if e1.get("review") and int(e1.get("used", 0)) > 0:
                    add(k1, f"used {e1['used']} time(s) before you approved it")
                if not e1.get("company"):
                    named = sorted(c for c in companies if re.search(r"\b" + re.escape(c) + r"\b", e1["v"].lower()))
                    if named:
                        add(k1, f"names {named[0].title()} but is used for every employer")
                w1 = words[k1]
                if len(w1) < 3:
                    continue
                for k2, e2 in items[i + 1:]:
                    w2 = words[k2]
                    if e1.get("company") != e2.get("company") or len(w2) < 3:
                        continue
                    if len(w1 & w2) / len(w1 | w2) >= 0.8:
                        same = e1["v"].strip().lower() == e2["v"].strip().lower()
                        msg = "same answer saved twice" if same else "conflicts with a similar question"
                        add(k1, f"{msg}: \"{e2['q'][:60]}\"")
                        add(k2, f"{msg}: \"{e1['q'][:60]}\"")
            return out

    def needs_review(self, value: str) -> bool:
        """Is this exact answer an AI answer the user has not approved yet?"""
        with self.lock:
            return any(e.get("review") and e["v"] == value for e in self.entries.values())
