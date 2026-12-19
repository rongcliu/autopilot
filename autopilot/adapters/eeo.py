"""Option patterns for the voluntary self-identification questions, built from eeo: in profile.yaml.
Each function returns the regexes (tried in order, case-insensitive) that pick the profile's answer from a list;
an answer the profile leaves out picks a "decline to answer" option instead."""
import re

DECLINE = [r"decline|prefer not|do not wish|don.?t wish|not (?:to )?(?:say|provide|disclose|answer)|choose not"]


def _eeo(P: dict) -> dict:
    return P.get("eeo") or {}


def _yes_no(value: str, yes: list, no: list) -> list:
    v = (value or "").strip().lower()
    return yes if v == "yes" else no if v == "no" else DECLINE


def gender(P: dict) -> list:
    g = (_eeo(P).get("gender") or "").strip().lower()
    if not g:
        return DECLINE
    if g in ("male", "man"):
        return [r"^male$", r"^man$"]
    if g in ("female", "woman"):
        return [r"^female$", r"^woman$"]
    return [rf"^{re.escape(g)}\b"]


def hispanic(P: dict) -> list:
    return _yes_no(_eeo(P).get("hispanic"), [r"^yes"], [r"^no$", r"^no\b", r"not hispanic"])


def race(P: dict) -> list:
    picks = _eeo(P).get("race") or []
    out = [rf"(?:^|[-–(,/:]\s*){re.escape(r)}\b" for r in picks]
    return out or DECLINE


def veteran(P: dict) -> list:
    return _yes_no(_eeo(P).get("veteran"), [r"^yes", r"i am a (?:protected )?veteran"],
                   [r"not a protected veteran", r"not a (?:protected )?veteran", r"^no"])


def disability(P: dict) -> list:
    return _yes_no(_eeo(P).get("disability"), [r"^yes,? i (?:have|had)", r"^yes"],
                   [r"^no,? i (?:do not|don.t) have a disability", r"^no\b"])
