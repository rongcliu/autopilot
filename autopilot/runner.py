"""One application, start to final page. Runs Playwright (async) on its own thread.

The loop, for every page the browser lands on:
  1. wait for the page to settle, decline optional cookies
  2. CAPTCHA or bot check showing?            -> pause, the user solves it, presses Continue
  3. account form (sign in / create account)?  -> sign in or create with the saved password
  4. "check your email" step?                   -> Gmail (if set up) or pause with instructions
  5. a job posting with an Apply button?        -> click Apply
  6. otherwise it is an application page        -> fill it with the engine
       required questions still empty           -> pause, the user fills them, presses Continue
       a Submit button showing                  -> STOP: final page, leave the browser open
       a Next / Continue button                 -> click it and check the page moved

It never clicks anything that says submit, send, finish, complete, confirm or apply on a form page.
Every click goes through safe_click(), which re-reads the button text right before clicking.
"""
import asyncio
import base64
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from playwright.async_api import Error as PWError
from playwright.async_api import TimeoutError as PWTimeout
from playwright.async_api import async_playwright

from . import answers as answers_mod
from . import adapters as site_adapters
from . import claude_cli, credentials, linkedin_signed, mailbox, paths, profile_loader, resume_docx, run_resume

JS = Path(__file__).parent / "js"

# ---------- button words ----------
NEXT = re.compile(r"^(?:next|continue|save (?:and|&) continue|save (?:and|&) next|next step|next page|proceed|"
                  r"continue to next step|review|review application|review (?:and|&) continue|go to review|"
                  r"continue to review)\s*[>›→»]*$", re.I)
SUBMIT = re.compile(r"\bsubmit\b|\bsend\b|\bfinish\b|\bcomplete (?:application|my application)\b|"
                    r"\bconfirm (?:and|&) apply\b|^apply(?: now)?[\s!.]*$", re.I)
FORBIDDEN = re.compile(r"submit|\bsend\b|finish|complete|confirm|\bapply\b|\bdelete\b|\bwithdraw\b|\bremove\b|sign out|log ?out", re.I)
APPLY_START = re.compile(r"^(?:apply|apply now|apply for this (?:job|position|role)(?: online)?|apply to this (?:job|position)|"
                         # iCIMS "Apply for this job online" (AmTrust, 2026-12-13); Dayforce's guest path, no account
                         r"apply without (?:an )?account|apply as (?:a )?guest|continue as (?:a )?guest|"
                         r"apply manually|start (?:your |my )?application|apply online|i'?m interested|"
                         # job boards (Indeed, Glassdoor, ZipRecruiter) send you on to the employer's own page
                         r"apply on (?:the )?(?:company|employer)(?:'?s)? (?:site|website)|apply on company website|"
                         # an application started earlier (Workday shows this instead of Apply: S&P Global, 2026-12-13)
                         r"continue (?:your |my )?application|resume (?:your |my )?application)[\s!.›→»>]*$", re.I)
# Workday's Apply opens a menu (Autofill with Resume / Apply Manually / ...) and stays on the page, so the menu's
# Apply Manually is preferred over the posting's own Apply whenever it is showing.
GUEST_APPLY = re.compile(r"^(?:apply without (?:an )?account|apply as (?:a )?guest|continue as (?:a )?guest)$", re.I)
APPLY_MANUALLY = re.compile(r"^apply manually$", re.I)
# Words on a review or final page. An "Apply" button on such a page may send the application, so it is never clicked.
FINAL_PAGE_TEXT = re.compile(r"review (?:your|my) application|review (?:and|&) submit|by clicking (?:on )?['\"]?(?:apply|submit)|"
                             r"\bi (?:hereby )?(?:certify|attest)\b|electronic signature|e-?signature|"
                             r"application (?:summary|review)|before (?:you )?submit", re.I)
# Words that only a job posting has.
POSTING_TEXT = re.compile(r"\b(?:responsibilities|qualifications|requirements|job description|about the (?:role|job|position|team)|"
                          r"what you(?:'ll| will) do|who you are|duties)\b", re.I)


def apply_click_verdict(state, button, page_no):
    """'click' only with positive evidence that this Apply opens the application; 'final' when it may submit one;
    'ask' when it cannot be told apart."""
    href = (button.get("href") or "").strip().lower()
    if (page_no > 0 or button.get("formFields", 0) > 0 or (button.get("type") == "submit" and state["fields"] > 0)
            or FINAL_PAGE_TEXT.search(state["text"][:6000])):
        return "final"
    if button.get("submitsForm"):
        return "ask"   # a form's submit button may send a prefilled application, so the user clicks it
    if GUEST_APPLY.match(button.get("text") or "") and state["fields"] == 0:
        return "click"   # Dayforce's "Apply without an Account" page: it only opens the form
    link = bool(href) and not href.startswith(("#", "javascript:"))
    if link or state.get("job_posting") or POSTING_TEXT.search(state["text"][:6000]):
        return "click"
    return "ask"


COOKIE_DECLINE = re.compile(r"^(?:reject all|decline all|decline|reject|reject optional cookies|only necessary|"
                            r"necessary only|use necessary cookies only|reject non-essential|decline optional cookies|"
                            r"deny|deny all|refuse|refuse all|reject (?:all )?cookies|decline (?:all )?cookies|"
                            r"(?:accept |allow |use )?(?:only )?(?:necessary|essential|required) (?:cookies )?only|"
                            r"accept (?:only )?(?:necessary|essential|required)(?: cookies)?|"
                            r"continue without accepting)$", re.I)
WD_LINK = re.compile(r"^(?:sign in|create account|log in|sign up|sign in with e-?mail|continue with e-?mail|"
                     r"create account with e-?mail)$", re.I)
# Newer Workday sign-in steps show only social buttons (Apple, Google, LinkedIn) and "Sign in with email"; the email
# and password boxes appear after that button. Social sign-in is never used: it is the user's own account elsewhere.
EMAIL_SIGNIN = re.compile(r"^(?:sign in with e-?mail|continue with e-?mail|create account with e-?mail)$", re.I)
AGREE_BUTTON = re.compile(r"^(?:i )?(?:agree|accept)$", re.I)
DISAGREE_BUTTON = re.compile(r"^(?:i )?(?:disagree|decline|do not agree)$", re.I)
JOB_CLOSED = re.compile(r"\b(?:this|the) (?:job|position|posting|role) (?:is )?no longer (?:available|open|accepting)|"
                        r"no longer accepting applications|this (?:job|position) has been (?:filled|closed)", re.I)
ALREADY_APPLIED = re.compile(r"\byou(?:'ve| have)? already applied (?:for|to) this (?:job|position|role)\b", re.I)
SIGNIN_STEP_TEXT = re.compile(r"create account\s*/\s*sign in|\bsign in with (?:apple|google|linkedin|e-?mail)\b", re.I)
# Password reset (only on the user's own account, only on pages with no application fields; see safe_click)
FORGOT_LINK = re.compile(r"^(?:forgot(?: your| my)? password\??|forgot password\?|reset(?: your| my)? password|"
                         r"trouble signing in\??|can'?t sign in\??|forgotten your password\??)$", re.I)
RESET_SEND = re.compile(r"^(?:submit|send|send (?:reset |password reset )?(?:link|email)|reset(?: my)? password|"
                        r"request (?:password )?reset|email me|continue|next|ok)$", re.I)
RESET_DONE = re.compile(r"password (?:has been|was|is) (?:successfully )?(?:reset|changed|updated)|"
                        r"(?:successfully|been) (?:reset|changed|updated) (?:your )?password|password (?:reset|change) (?:was )?successful", re.I)
RESET_SET = re.compile(r"^(?:reset password|change password|set password|update password|save(?: password)?|"
                       r"submit|continue|confirm|done|ok)$", re.I)

# ---------- page text ----------
BOT_CHECK = re.compile(r"verify (?:that )?you are (?:a )?human|checking your browser|are you a robot|"
                       r"press (?:and|&) hold|complete the security check", re.I)
VERIFY_TEXT = re.compile(r"verify your (?:account|email)|email has been sent|check your (?:email|inbox)|"
                         r"confirmation (?:email|link)|we(?:’|'| ha)ve sent|verification code|activate your account", re.I)
EXISTS_TEXT = re.compile(r"already (?:exists|registered|in use|have an account)|account (?:already|exists)|"
                         r"email address is already", re.I)
BAD_LOGIN = re.compile(r"(?:incorrect|invalid|wrong|does not match|didn'?t match).{0,40}(?:password|email|credentials|sign in)|"
                       r"(?:password|email|credentials).{0,40}(?:incorrect|invalid|wrong)|account (?:is )?locked", re.I)

MAX_PAGES = 40

# One-time code pages ("Confirm Your Identity": a code emailed to the user, typed into one box or one box per digit)
CODE_LABEL = re.compile(r"verification code|one[- ]?time|pass ?code|security code|confirmation code|"
                        r"sign[- ]?in code|digit \d+ of|\botp\b", re.I)
CODE_PAGE = re.compile(r"confirm your identity|verify your identity|verification code|one[- ]?time pass ?code|"
                       r"security code|enter (?:the )?(?:\d[- ]digit )?code", re.I)
CODE_BUTTON = re.compile(r"^(?:verify|verify code|verify (?:and|&) continue|validate|confirm code|continue|next)\s*[>›→»]*$", re.I)
# Finds the code boxes in one frame and tags them data-autopilot-code=0..n-1 (when asked to). A code is either one box
# (autocomplete one-time-code, or labelled as a code) or 4 to 8 one-character boxes. "others" counts the frame's
# other fields, so a normal form with a stray "code" field is never treated as a code page.
CODE_BOXES_JS = """(mark) => {
  const vis = (e) => { const r = e.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
    for (let n = e; n && n.nodeType === 1; n = n.parentElement || n.getRootNode().host) {
      const s = getComputedStyle(n); if (s.display === "none" || s.visibility === "hidden") return false; }
    return true; };
  const deep = (root, sel, out = []) => { root.querySelectorAll(sel).forEach((e) => out.push(e));
    root.querySelectorAll("*").forEach((e) => { if (e.shadowRoot) deep(e.shadowRoot, sel, out); }); return out; };
  const WORDS = /verification|one[- ]?time|pass ?code|security code|confirmation code|sign[- ]?in code|\\botp\\b|\\bcode\\b|digit/i;
  const NOT = /zip|postal|country|area code|phone|promo|referral|coupon|discount|source code/i;
  // a box inside a web component takes its label from the component (ADP, 2026-12-13: <sdf-input label="Passcode">)
  const host = (e) => e.getRootNode().host;
  const label = (e) => [e.getAttribute("aria-label"), e.placeholder, e.name, e.id, e.autocomplete,
    e.labels ? [...e.labels].map((l) => l.innerText).join(" ") : "",
    host(e) ? [host(e).getAttribute("label"), host(e).getAttribute("aria-label"), host(e).getAttribute("placeholder")].filter(Boolean).join(" ") : ""
  ].filter(Boolean).join(" ");
  const all = deep(document, "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]):not([type=reset]), select, textarea")
    .filter((e) => vis(e) && !e.disabled && !e.readOnly && !e.closest("#autopilot-autofill-host"));
  const texty = all.filter((e) => e.tagName === "INPUT" && /^(text|tel|number|password|)$/.test(e.type));
  const coded = texty.filter((e) => e.autocomplete === "one-time-code" || (WORDS.test(label(e)) && !NOT.test(label(e))));
  const singles = texty.filter((e) => e.maxLength === 1);
  let boxes = [];
  if (coded.length >= 4 && coded.length <= 8) boxes = coded;          // one box per digit
  else if (coded.length === 1 && coded[0].maxLength !== 1) boxes = coded;
  else if (singles.length >= 4 && singles.length <= 8 && (coded.length || /code/i.test(document.body.innerText))) boxes = singles;
  const others = all.filter((e) => !boxes.includes(e) && !/^(checkbox|radio)$/.test(e.type)).length;
  if (mark) {
    deep(document, "[data-autopilot-code]").forEach((e) => e.removeAttribute("data-autopilot-code"));
    boxes.forEach((e, i) => e.setAttribute("data-autopilot-code", String(i)));
  }
  return { count: boxes.length, maxLength: boxes.length === 1 && boxes[0].maxLength > 0 ? boxes[0].maxLength : null,
           empty: boxes.every((e) => !e.value), others };
}"""

# Where a page shows a resume it received: its name in the page text (shadow roots too) or Workday's success mark.
UPLOAD_SEEN_JS = """([name, stem]) => {
  const norm = (t) => String(t || "").toLowerCase().replace(/[\\s_-]+/g, " ");
  if (document.querySelector("[data-automation-id=file-upload-successful], [data-automation-id=file-upload-item]")) return "upload marked done";
  const texts = [document.body ? document.body.innerText : ""];
  const walk = (r) => r.querySelectorAll("*").forEach((e) => { if (e.shadowRoot) { texts.push(e.shadowRoot.textContent || ""); walk(e.shadowRoot); } });
  walk(document);
  const all = norm(texts.join(" "));
  return all.includes(norm(name)) ? "file name shown" : all.includes(norm(stem)) ? "file name shown" : "";
}"""

# A resume drop zone the engine could not reach (Oracle builds its file input only when "Upload Resume" is
# clicked): the app clicks the upload button itself and hands the browser's file picker the resume.
RESUME_ZONE = re.compile(r"drop (?:your )?(?:resume|cv)|(?:upload|attach) (?:your |a )?(?:resume|cv)\b", re.I)
RESUME_PICK = re.compile(r"^(?:upload|attach|choose|select|browse|add)(?: (?:a|your|my))? (?:resume|cv|resume ?/ ?cv)"
                         r"(?: file)?$", re.I)
ATTACHED_RESUME = re.compile(r"first_last_resume\.(?:docx|pdf)", re.I)
# A resume an earlier try left on the page ("First_Last_Resume.pdf  REMOVE RESUME"): tags its remove button
# data-autopilot-rmres and returns the file name shown beside it, or "".
RESUME_REMOVE_JS = """() => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  document.querySelectorAll("[data-autopilot-rmres]").forEach((e) => e.removeAttribute("data-autopilot-rmres"));
  for (const b of document.querySelectorAll("button,[role=button],a")) {
    const r = b.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || !/^(?:remove|delete)(?: (?:resume|cv|file|attachment))?$/i.test(norm(b.innerText || b.getAttribute("aria-label")))) continue;
    for (let box = b.parentElement, i = 0; box && i < 4; box = box.parentElement, i++) {
      const m = norm(box.innerText).match(/[\\w().\\-]+\\.(?:pdf|docx?|rtf|odt|txt)\\b/i);
      if (m) { b.setAttribute("data-autopilot-rmres", "1"); return m[0].trim(); }
    }
  }
  return "";
}"""
# Tags the resume upload button (button, link or label) in one frame data-autopilot-pick=1. Skips import / autofill boxes.
RESUME_PICK_JS = """(src) => {
  const re = new RegExp(src, "i");
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 &&
    getComputedStyle(e).visibility !== "hidden"; };
  document.querySelectorAll("[data-autopilot-pick]").forEach((e) => e.removeAttribute("data-autopilot-pick"));
  const own = (e) => (e.innerText || e.getAttribute("aria-label") || e.value || "").replace(/\\s+/g, " ").trim();
  const hit = [...document.querySelectorAll("button,[role=button],a,label,input[type=button]")]
    .filter((e) => vis(e) && re.test(own(e)))
    .find((e) => { let p = e; for (let i = 0; i < 5 && p.parentElement; i++) p = p.parentElement;
                   return !/auto.?fill|import|parse|pre.?fill|apply with/i.test(p.innerText || ""); });
  if (!hit) return false;
  hit.setAttribute("data-autopilot-pick", "1");
  return true;
}"""
# Yes/No questions drawn as pill buttons (Oracle): not form fields, so the engine never sees them. Finds groups of 2-6
# short buttons side by side whose choices include Yes and No (or that sit in a radiogroup), tags each group
# data-autopilot-pillgroup=<n> and its buttons data-autopilot-pill="<n>-<i>", and reads the question above each group.
PILL_JS = """() => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  const vis = (e) => { const r = e.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
    for (let n = e; n && n.nodeType === 1; n = n.parentElement) { const s = getComputedStyle(n);
      if (s.display === "none" || s.visibility === "hidden") return false; } return true; };
  const ON = (b) => ["aria-pressed", "aria-checked", "aria-selected"].some((a) => b.getAttribute(a) === "true") ||
    /(?:^|[\\s_-])(?:selected|active|checked|is-on|pressed)(?:$|[\\s_-])/i.test(b.className && b.className.baseVal == null ? b.className : "");
  document.querySelectorAll("[data-autopilot-pillgroup]").forEach((e) => e.removeAttribute("data-autopilot-pillgroup"));
  document.querySelectorAll("[data-autopilot-pill]").forEach((e) => e.removeAttribute("data-autopilot-pill"));
  const btns = [...document.querySelectorAll("button,[role=button],[role=radio],[role=option],[role=switch]")]
    .filter((b) => vis(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && !b.closest("header,nav,footer,[role=listbox] [role=listbox],#autopilot-autofill-host") &&
      !b.querySelector("input,select,textarea") && norm(b.innerText || b.getAttribute("aria-label")).length > 0 &&
      norm(b.innerText || b.getAttribute("aria-label")).length <= 40);
  const byParent = new Map();
  for (const b of btns) { let p = b.parentElement; if (!p) continue;
    // pills are often wrapped one per <li>/<span>: group by the nearest box holding 2+ of them
    if (p.children.length === 1 && p.parentElement) p = p.parentElement;
    if (!byParent.has(p)) byParent.set(p, []); byParent.get(p).push(b); }
  const out = [];
  for (const [box, group] of byParent) {
    if (group.length < 2 || group.length > 6) continue;
    if (box.closest("[role=listbox]") && !box.matches("[role=radiogroup]")) continue;   // an open dropdown list
    const texts = group.map((b) => norm(b.innerText || b.getAttribute("aria-label")));
    const yesNo = texts.some((t) => /^yes$/i.test(t)) && texts.some((t) => /^no$/i.test(t));
    if (!yesNo && !box.closest("[role=radiogroup]")) continue;
    if (texts.some((t) => /^(?:next|back|previous|submit|apply|cancel|save|continue|close|delete|remove)\\b/i.test(t))) continue;
    // the question: aria-labelledby, else the nearest text just above the group
    // (an aria-labelledby only on the group itself: Oracle's whole form is labelled "Job application form")
    let q = "";
    for (let n = box, i = 0; !q && n && i < 4; n = n.parentElement, i++) {
      for (let s = n.previousElementSibling; s && !q; s = s.previousElementSibling) {
        const t = norm(s.innerText);
        if (t && t.length <= 500 && !s.querySelector("button,input,select,textarea")) q = t;
        else if (t) break;
      }
    }
    const lb = box.getAttribute("aria-labelledby") || (box.parentElement && box.parentElement.getAttribute("aria-labelledby"));
    if (!q && lb) q = lb.split(/\\s+/).map((id) => norm(document.getElementById(id)?.innerText)).join(" ");
    if (!q) continue;
    const n = out.length;
    box.setAttribute("data-autopilot-pillgroup", String(n));
    group.forEach((b, i) => b.setAttribute("data-autopilot-pill", n + "-" + i));
    const on = group.findIndex(ON);
    out.push({ n, question: q.replace(/\\s*\\*$/, ""), options: texts, selected: on >= 0 ? texts[on] : "",
               required: /\\*\\s*$/.test(q) || !!box.closest("[aria-required=true]") });
  }
  return out;
}"""
# Oracle's Experience / Education: an "ADD EXPERIENCE" button opens a small form for one entry, saved with its own
# button. The app adds one entry per resume job, and the school, before the engine fills the rest of the page.
ADD_ENTRY = re.compile(r"^\+?\s*add (?:(?:work |job |professional )?experience|education|work history|employment|school)$", re.I)
SAVE_ENTRY = re.compile(r"^(?:save|done|ok|save (?:and|&) close|add|save entry|save experience|save education)$", re.I)
# Tags every visible field and button now on the page data-autopilot-seen, so the fields an Add button opens can be told apart.
# Oracle JET lists (oj-select-single) redraw their input and drop attributes put on it, so their outer element is tagged too.
JET_LISTS = "oj-select-single,oj-c-select-single,oj-combobox-one,oj-select-one"
SEEN_JS = """() => { document.querySelectorAll("input,select,textarea,button,[role=button],[role=combobox]," + %r).forEach((e) => e.setAttribute("data-autopilot-seen", "1")); }""" % JET_LISTS
# The fields and buttons that appeared since SEEN_JS: tags fields data-autopilot-ef=<i>, buttons data-autopilot-eb=<i>.
NEW_FIELDS_JS = """() => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  const vis = (e) => { const r = e.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
    for (let n = e; n && n.nodeType === 1; n = n.parentElement) { const s = getComputedStyle(n);
      if (s.display === "none" || s.visibility === "hidden") return false; } return true; };
  const labelOf = (e) => {
    const parts = [];
    if (e.labels) for (const l of e.labels) parts.push(norm(l.innerText));
    const lb = e.getAttribute("aria-labelledby");
    if (lb) parts.push(lb.split(/\\s+/).map((id) => norm(document.getElementById(id)?.innerText)).join(" "));
    const al = norm(e.getAttribute("aria-label"));
    if (al && !parts.some((p) => norm(p).replace(/\\s*\\*$/, "").toLowerCase() === al.toLowerCase())) parts.push(al);
    let t = norm(parts.filter(Boolean).join(" "));
    for (let n = e, i = 0; !t && n && i < 4; n = n.parentElement, i++)
      for (let s = n.previousElementSibling; s && !t; s = s.previousElementSibling) {
        const x = norm(s.innerText); if (x && x.length < 120 && !s.querySelector("input,select,textarea")) t = x; else if (x) break; }
    return t.replace(/\\s*\\*$/, "");
  };
  const fields = [...document.querySelectorAll("input:not([type=hidden]):not([type=file]):not([type=submit]):not([type=button]),select,textarea")]
    .filter((e) => !(e.closest("%s") || e).hasAttribute("data-autopilot-seen") && vis(e) && !e.disabled);
  // a JET list's outer element carries the tag too (it drops attributes put on its input when it redraws)
  const out = fields.map((e, i) => { e.setAttribute("data-autopilot-ef", String(i)); e.closest("%s")?.setAttribute("data-autopilot-ef", String(i));
    return { i, label: labelOf(e), tag: e.tagName.toLowerCase(), type: (e.type || "").toLowerCase(), name: e.name || e.id || "",
      placeholder: e.placeholder || "", combo: e.getAttribute("role") === "combobox" || !!e.getAttribute("aria-autocomplete") || !!e.getAttribute("list"),
      options: e.tagName === "SELECT" ? [...e.options].map((o) => norm(o.text)).slice(0, 80) : [], checked: !!e.checked }; });
  const buttons = [...document.querySelectorAll("button,[role=button],input[type=button],input[type=submit]")]
    .filter((b) => !b.hasAttribute("data-autopilot-seen") && vis(b)).map((b, i) => { b.setAttribute("data-autopilot-eb", String(i));
      return { i, text: norm(b.innerText || b.value || b.getAttribute("aria-label")) }; });
  return { fields: out, buttons };
}""" % (JET_LISTS, JET_LISTS)
# The section around an Add button: its text says which entries are already there.
ENTRY_SECTION_JS = """(label) => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  const re = new RegExp("^\\\\+?\\\\s*" + label + "$", "i");
  const shown = (x) => { const r = x.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const b = [...document.querySelectorAll("button,[role=button],a")].find((x) => shown(x) && re.test(norm(x.innerText)));
  if (!b) return null;
  // tagged here, by its shown text: Oracle's button text as written in the page differs from what it shows
  document.querySelectorAll("[data-autopilot-add]").forEach((e) => e.removeAttribute("data-autopilot-add"));
  b.setAttribute("data-autopilot-add", "1");
  // grow to the section: stop at its heading, and before a box that also holds another section's Add button
  let box = b;
  while (box.parentElement && box.parentElement !== document.body) {
    const up = box.parentElement;
    if ([...up.querySelectorAll("button,[role=button],a")].filter((x) => /^\\+?\\s*add\\b/i.test(norm(x.innerText))).length > 1) break;
    box = up;
    if (box.querySelector("h1,h2,h3,h4,h5,[role=heading]")) break;
  }
  document.querySelectorAll("[data-autopilot-section]").forEach((e) => e.removeAttribute("data-autopilot-section"));
  box.setAttribute("data-autopilot-section", "1");
  return norm(box.innerText).slice(0, 4000);
}"""
# An application that holds entries from an earlier try is started over. Tags the next entry's
# remove button (an "x" or "Delete"/"Remove" on an entry tile) in the section ENTRY_SECTION_JS marked, data-autopilot-del.
ENTRY_REMOVE_JS = """() => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  const box = document.querySelector("[data-autopilot-section]");
  document.querySelectorAll("[data-autopilot-del]").forEach((e) => e.removeAttribute("data-autopilot-del"));
  if (!box) return 0;
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const said = (e) => norm([e.innerText, e.getAttribute("aria-label"), e.getAttribute("title")].filter(Boolean).join(" "));
  const del = [...box.querySelectorAll("button,[role=button],a")].filter((e) => vis(e) && !e.hasAttribute("data-autopilot-add") &&
    !/resume|\\bcv\\b|cancel|remove value/i.test(said(e)) &&
    (/^(?:\u00d7|\u2715|\u2716|x|delete|remove)$/i.test(norm(e.innerText)) || /\\b(?:delete|remove)\\b/i.test(said(e))));
  if (del.length) del[0].setAttribute("data-autopilot-del", "1");
  return del.length;
}"""
# A "Yes / Delete" confirmation that a remove button opened: tagged data-autopilot-yes.
CONFIRM_DEL_JS = """() => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  document.querySelectorAll("[data-autopilot-yes]").forEach((e) => e.removeAttribute("data-autopilot-yes"));
  const b = [...document.querySelectorAll("button,[role=button]")].filter((e) => !e.hasAttribute("data-autopilot-seen") &&
    e.getBoundingClientRect().height > 1).find((e) => /^(?:yes|delete|remove|ok|confirm|yes,? (?:delete|remove)(?: it)?)$/i.test(norm(e.innerText || e.getAttribute("aria-label"))));
  if (b) b.setAttribute("data-autopilot-yes", "1");
  return !!b;
}"""
# Waits after a remove click (speed-up): "yes" when a confirm/Delete button showed up, "gone" when the
# section lists fewer entries than n, "" while neither happened yet.
CLEAR_WAIT_JS = "(n) => { if ((" + CONFIRM_DEL_JS + ")()) return 'yes'; return (" + ENTRY_REMOVE_JS + ")() < n ? 'gone' : ''; }"
# Picks the option of an open list that best matches a value (exact, then starts with, then contains); tags it data-autopilot-opt.
# Entry-form labels for the field of study: those lists take only the exact major ("Finance").
MAJOR_LABEL = r"\bmajors?\b|field of study|area of study|concentration|discipline"   # not "majority"
LOOSE_OPTION_JS = """([want, exact]) => {
  const s = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
  document.querySelectorAll("[data-autopilot-opt]").forEach((e) => e.removeAttribute("data-autopilot-opt"));
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const all = [...document.querySelectorAll("[role=option],li[id],[class*=option i]")].filter((e) => vis(e) && s(e.innerText));
  const leaf = all.filter((e) => !all.some((o) => o !== e && e.contains(o)));
  const w = s(want);
  // "Post-Bachelor's Degree" / "Pre-Master's" never count as the level itself (Howmet, 2026-12-13)
  const bad = (t) => new RegExp("\\b(?:post|pre|non)[\\s-]*" + w.replace(/[^a-z0-9]+/g, "[^a-z0-9]*"), "i").test(t);
  const loose = leaf.filter((e) => !bad(s(e.innerText)));
  const hit = leaf.find((e) => s(e.innerText) === w) || (!exact && (loose.find((e) => s(e.innerText).startsWith(w)) ||
              loose.find((e) => s(e.innerText).includes(w))));
  if (!hit) return "";
  hit.setAttribute("data-autopilot-opt", "1");
  return s(hit.innerText);
}"""
# A choice drawn as a row of buttons inside an entry form (Oracle's Degree "1 - ... 9 - Other" and Status "Equivalent /
# In Progress / Validated"): finds the new button whose text matches the pattern and tags it data-autopilot-epill.
# Returns its text, "on:<text>" when a button of its row is already chosen (a second click could switch it off), or "".
ENTRY_PILL_JS = """(pattern) => {
  const norm = (t) => String(t || "").replace(/\\s+/g, " ").trim();
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const ON = (b) => ["aria-pressed", "aria-checked", "aria-selected"].some((a) => b.getAttribute(a) === "true") ||
    /(?:^|[\\s_-])(?:selected|active|checked|is-on|pressed)(?:$|[\\s_-])/i.test(typeof b.className === "string" ? b.className : "");
  document.querySelectorAll("[data-autopilot-epill]").forEach((e) => e.removeAttribute("data-autopilot-epill"));
  const re = new RegExp(pattern, "i");
  const btns = [...document.querySelectorAll("button,[role=button],[role=radio]")]
    .filter((b) => !b.hasAttribute("data-autopilot-seen") && vis(b) && !b.disabled);
  const hit = btns.find((b) => re.test(norm(b.innerText || b.getAttribute("aria-label"))));
  if (!hit) return "";
  let box = hit.parentElement;
  if (box && box.children.length === 1 && box.parentElement) box = box.parentElement;
  const on = btns.filter((b) => box && box.contains(b)).find(ON);
  if (on) return "on:" + norm(on.innerText || on.getAttribute("aria-label"));
  hit.setAttribute("data-autopilot-epill", "1");
  return norm(hit.innerText || hit.getAttribute("aria-label"));
}"""
# The open list's option sharing the most words with a value, among those with its first distinctive word
# ("Northfield University - Eastport" over "Northfield University - Newark"); tags it data-autopilot-opt.
BEST_OPTION_JS = """(arg) => {
  // strict 1: every distinctive word of the value is in the option ("eastport": never the Westport campus);
  // strict 2: the option says exactly the value ("United States", never "United States Minor Outlying Islands")
  const [want, strict] = Array.isArray(arg) ? arg : [arg, 0];
  const GENERIC = new Set(["the", "and", "university", "college", "institute", "school", "state", "campus", "jersey"]);
  const words = (t) => String(t || "").toLowerCase().split(/[^a-z0-9]+/).filter((w) => w.length > 2);
  document.querySelectorAll("[data-autopilot-opt]").forEach((e) => e.removeAttribute("data-autopilot-opt"));
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const all = [...document.querySelectorAll("[role=option],li[id],[class*=option i]")].filter((e) => vis(e) && words(e.innerText).length);
  const leaf = all.filter((e) => !all.some((o) => o !== e && e.contains(o)));
  const w = words(want), key = w.find((x) => x.length > 3) || w[0];
  let best = null, score = 0;
  for (const e of leaf) {
    const o = words(e.innerText);
    if (!o.includes(key)) continue;
    if (strict === 1 && !w.filter((x) => !GENERIC.has(x)).every((x) => o.includes(x))) continue;
    if (strict === 2 && (o.length !== w.length || !w.every((x) => o.includes(x)))) continue;
    const n = w.filter((x) => o.includes(x)).length - o.filter((x) => !w.includes(x)).length * 0.1;
    if (n > score) { best = e; score = n; }
  }
  if (!best) return "";
  best.setAttribute("data-autopilot-opt", "1");
  return String(best.innerText).replace(/\\s+/g, " ").trim();
}"""
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
US_STATES = dict(x.split(":") for x in (
    "AL:Alabama AK:Alaska AZ:Arizona AR:Arkansas CA:California CO:Colorado CT:Connecticut DE:Delaware "
    "DC:District_of_Columbia FL:Florida GA:Georgia HI:Hawaii ID:Idaho IL:Illinois IN:Indiana IA:Iowa KS:Kansas "
    "KY:Kentucky LA:Louisiana ME:Maine MD:Maryland MA:Massachusetts MI:Michigan MN:Minnesota MS:Mississippi "
    "MO:Missouri MT:Montana NE:Nebraska NV:Nevada NH:New_Hampshire NJ:New_Jersey NM:New_Mexico NY:New_York "
    "NC:North_Carolina ND:North_Dakota OH:Ohio OK:Oklahoma OR:Oregon PA:Pennsylvania RI:Rhode_Island "
    "SC:South_Carolina SD:South_Dakota TN:Tennessee TX:Texas UT:Utah VT:Vermont VA:Virginia WA:Washington "
    "WV:West_Virginia WI:Wisconsin WY:Wyoming").replace("_", "~").split())
US_STATES = {k: v.replace("~", " ") for k, v in US_STATES.items()}
GEO_RULES = {"city", "county", "zip", "state", "address line 1"}
# A clicked choice that "did not keep": find the visible option with exactly that text, tag it data-autopilot-opt=1.
OPTION_JS = """(want) => {
  const simple = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
  document.querySelectorAll("[data-autopilot-opt]").forEach((e) => e.removeAttribute("data-autopilot-opt"));
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const all = [...document.querySelectorAll("[role=option],li,[class*=option i]")].filter((e) => vis(e) && simple(e.innerText) === simple(want));
  const leaf = all.find((e) => !all.some((o) => o !== e && e.contains(o)));
  if (!leaf) return false;
  leaf.setAttribute("data-autopilot-opt", "1");
  return true;
}"""

# Counts the visible fields in one frame, to prove a page is only a password-reset form.
RESET_SHAPE_JS = """() => {
  // Real, usable fields only: skips honeypots (Workday's "beecatcher"), off-screen, see-through and aria-hidden inputs.
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    if (r.width < 2 || r.height < 2 || s.visibility === 'hidden' || s.display === 'none' || s.opacity === '0') return false;
    if (r.right <= 0 || r.bottom <= -window.scrollY || r.left >= document.documentElement.scrollWidth) return false;
    if (e.closest('[aria-hidden=true]') || e.tabIndex < 0 || /beecatcher|honeypot/i.test((e.getAttribute('data-automation-id') || '') + e.name + e.id)) return false;
    return true; };
  const ins = [...document.querySelectorAll('input, select, textarea')].filter(vis);
  const skip = new Set(['hidden', 'submit', 'button', 'checkbox', 'image', 'reset']);
  const isEmail = (e) => e.type === 'email' || /e-?mail|user/i.test((e.name || '') + (e.id || '') + (e.getAttribute('data-automation-id') || '') + (e.getAttribute('autocomplete') || ''));
  return {
    pw: ins.filter((e) => e.type === 'password').length,
    email: ins.filter((e) => e.tagName === 'INPUT' && !skip.has(e.type) && e.type !== 'password' && isEmail(e)).length,
    other: ins.filter((e) => !(e.tagName === 'INPUT' && (skip.has(e.type) || e.type === 'password' || isEmail(e)))).length,
    text: (document.body ? document.body.innerText : '').slice(0, 4000),
  };
}"""

# Types a value into every visible input of one kind ("email" or "password"), React-safe. Returns how many.
SET_INPUTS_JS = """([kind, value, onlyEmpty]) => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const isEmail = (e) => e.type === 'email' || /e-?mail|user/i.test((e.name || '') + (e.id || '') + (e.getAttribute('data-automation-id') || '') + (e.getAttribute('autocomplete') || ''));
  const els = [...document.querySelectorAll('input')].filter(vis).filter((e) =>
    kind === 'password' ? e.type === 'password' : (!['hidden', 'password', 'checkbox', 'radio', 'submit', 'button', 'file'].includes(e.type) && isEmail(e)));
  let n = 0;
  for (const el of els) {
    if (onlyEmpty && el.value) { n++; continue; }
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set;
    setter.call(el, value);
    for (const t of ['input', 'change', 'blur']) el.dispatchEvent(new Event(t, { bubbles: true }));
    n++;
  }
  return n;
}"""


class Stopped(Exception):
    pass


class Parked(Stopped):
    """The queue moved on from a pause: the run ends here, its tab stays open for the user."""


# Sign-in pages of Google and Apple (LinkedIn's "Continue with Google"): never the app's to sign in on
SOCIAL_SIGNIN = {"accounts.google.com", "appleid.apple.com"}


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def unwrap_url(url: str) -> str:
    """Skip LinkedIn's redirect pages: go straight to the employer link when the pasted link carries it."""
    url = url.strip()
    u = urlparse(url)
    if not (u.hostname or "").lower().endswith("linkedin.com"):
        return url
    q = parse_qs(u.query)
    if "/safety/go" in u.path or "/externalApply/" in u.path:
        target = (q.get("url") or [""])[0]
        if target.startswith("http"):
            return target
    job = re.search(r"/jobs/view/(?:[^/]*-)?(\d{6,})", u.path)
    job_id = job.group(1) if job else (q.get("currentJobId") or [""])[0]
    if job_id.isdigit():
        return f"https://www.linkedin.com/jobs/view/{job_id}/"
    return url


def ats_of(url: str) -> str:
    h = host_of(url)
    for name, key in (("Workday", "myworkday"), ("iCIMS", "icims"), ("Greenhouse", "greenhouse"), ("Lever", "lever"),
                      ("Taleo", "taleo"), ("SuccessFactors", "successfactors"), ("SmartRecruiters", "smartrecruiters"),
                      ("Ashby", "ashbyhq"), ("Oracle", "oraclecloud")):
        if key in h:
            return name
    return ""


# Resume uploads the engine made (window.__autopilotResumeSent), carried across reloads as "host|path" keys.
SEED_SENT_JS = """keys => {
  const sent = (window.__autopilotResumeSent ||= []);
  for (const key of keys) {
    const [host, path] = key.split("|");
    if (host === location.host && !sent.some((s) => s.path === path)) sent.push({ path });
  }
}"""
READ_SENT_JS = "() => (window.__autopilotResumeSent || []).map((s) => location.host + '|' + s.path)"

# Frames the engine is never put into: CAPTCHAs, ads, analytics, chat widgets and cookie banners. They are not the
# application, and the engine carries the user's profile and saved answers.
NOT_FORM_FRAME = re.compile(r"(?:^|\.)(?:gstatic\.com|recaptcha\.net|hcaptcha\.com|challenges\.cloudflare\.com|"
                            r"doubleclick\.net|googlesyndication\.com|googletagmanager\.com|facebook\.(?:com|net)|"
                            r"twitter\.com|x\.com|youtube\.com|vimeo\.com|hotjar\.com|intercom\.io|intercomcdn\.com|"
                            r"drift\.com|zendesk\.com|qualtrics\.com|onetrust\.com|cookielaw\.org|cookiebot\.com)$", re.I)

COMPANY_ESSAY = re.compile(r"\bwhy\b|interest|\bfit\b|cover letter|motivat|\bour\b|"
                           r"\bthis (?:role|position|job|company|team|opportunity|internship|program|firm)\b", re.I)


def _no_save_password_prompt(profile_dir):
    """Turn off Chrome's "Save password?" bubble in Apply's own browser profile (Apply keeps site passwords in its
    encrypted vault). Chrome reads Default/Preferences at start, so this runs before each launch."""
    prefs_path = Path(profile_dir) / "Default" / "Preferences"
    try:
        prefs = json.loads(prefs_path.read_text(encoding="utf-8")) if prefs_path.exists() else {}
        if prefs.get("credentials_enable_service") is False and \
                prefs.get("profile", {}).get("password_manager_enabled") is False:
            return
        prefs["credentials_enable_service"] = False
        prefs.setdefault("profile", {})["password_manager_enabled"] = False
        prefs_path.parent.mkdir(parents=True, exist_ok=True)
        prefs_path.write_text(json.dumps(prefs), encoding="utf-8")
    except (OSError, ValueError, AttributeError):
        pass  # never block the browser over a preference


class Runner:
    """Owns the browser. emit(dict) sends plain-language updates to the window (any thread-safe callable)."""

    def __init__(self, emit, store: answers_mod.AnswerStore, vault: credentials.Vault, claude_command=None,
                 browser_profile: Path = paths.BROWSER_PROFILE, headless: bool = False):
        self.emit = emit
        self.store = store
        self.vault = vault
        self.claude_command = claude_command   # tests swap in a stand-in for the real CLI
        self.browser_profile = browser_profile
        self.headless = headless
        self.pw = None
        self.context = None
        self.page = None
        self.resume_event = asyncio.Event()
        self.stop_event = asyncio.Event()
        self.stopped = False
        self.parked = False
        self.filling = False
        self._fill_frame = None    # the frame the engine is filling right now
        self._engine_frames = {}   # frame -> host it had when the engine was put in (this run)
        self.gmail_wait = 180
        self.code_poll = 5         # seconds between Gmail looks while waiting for a one-time code
        self._run_started = time.time()
        self._codes_used = set()
        self._pills_done = {}
        self._entries_done = set()
        self._entries_cleared = set()
        self._new_pages = []
        self.run_pages = {}   # link -> the tab its run ended on (Skip closes it)
        self.declined = {}
        self.posting_text = ""
        self.posting_pay = ""  # the whole posting as read before Apply: the engine takes the pay range from it
        self.page_no = 0
        self.log = {"pauses": [], "ai_answers": [], "clicks": []}
        self.settle_timeout = 12
        self.reset_tried = set()
        self.signin_gen = 0
        self.pending_pw = {}  # site -> a password to try once; saved only after it signs in
        self.reset_password_value = credentials.legacy_password   # tests swap in a stand-in
        self.unknown_path = paths.UNKNOWN_FIELDS
        self.tailor = None              # tailor.Tailor (set by the server): approved per-job resumes
        self.tailored_resume = None     # this run's approved tailored resume, or None for the normal one
        self.resume_upload = None       # the Word copy of this run's resume (what gets uploaded), or None: the PDF
        self._resume_picked = False     # which resume this run uploads is decided once, before the first form page

    # ---------- talking to the window ----------
    def step(self, text):
        self.emit({"type": "step", "text": text})

    def note(self, text):
        self.emit({"type": "log", "text": text})

    async def wait_for_user(self, text, kind="pause"):
        """Show an instruction and wait for Continue (or Stop)."""
        self.resume_event.clear()
        self.emit({"type": "pause", "kind": kind, "text": text})
        self.log["pauses"].append({"at": datetime.now().isoformat(timespec="seconds"), "why": text})
        await self.resume_event.wait()
        if self.stopped:
            raise Stopped()
        if self.parked:
            raise Parked(text)
        self.emit({"type": "resumed"})

    def resume(self):
        self.resume_event.set()

    def stop(self):
        self.stopped = True
        self.stop_event.set()
        self.resume_event.set()

    def check_stop(self):
        if self.stopped:
            raise Stopped()

    async def stoppable(self, work):
        """Wait for work on the page, but end it the moment Stop is pressed (a one-page form used to
        fill to the end, 20+ seconds, before Stop was looked at). Only for filling: account and password steps have
        their own safe places to stop."""
        task, stop = asyncio.ensure_future(work), asyncio.ensure_future(self.stop_event.wait())
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            if self.stopped:
                raise Stopped()
            return task.result()
        finally:
            stop.cancel()
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=5)
            if task.done() and not task.cancelled():
                task.exception()   # looked at, so a fill that failed as Stop was pressed is not reported as lost

    def park(self):
        """Queue only: leave a paused application as it is (tab open, nothing clicked) and end its run."""
        self.parked = True
        self.resume_event.set()

    # ---------- browser ----------
    async def ensure_browser(self):
        if self.context:
            try:
                _ = self.context.pages
                await self.context.cookies()  # raises when the user closed the window
                return
            except PWError:
                self.context = None
        if not self.pw:
            self.pw = await async_playwright().start()
        self.browser_profile.mkdir(parents=True, exist_ok=True)
        _no_save_password_prompt(self.browser_profile)
        # Chrome's own sandbox on Windows: Playwright otherwise starts Chrome with --no-sandbox, which shows a
        # warning bar ("unsupported command-line flag"). Linux test machines run as root, where Chrome needs it off.
        opts = dict(headless=self.headless, no_viewport=True, bypass_csp=True, accept_downloads=False,
                    chromium_sandbox=os.name == "nt")
        async with linkedin_signed.profile_lock():   # the job search may be reading the profile's LinkedIn sign-in
            try:
                self.context = await self.pw.chromium.launch_persistent_context(str(self.browser_profile), channel="chrome", **opts)
            except PWError:
                self.context = await self.pw.chromium.launch_persistent_context(str(self.browser_profile), **opts)
        await self.context.expose_binding("__autopilotAskClaudeBridge", self._on_ask_claude)
        await self.context.expose_binding("__autopilotResumeBridge", self._on_resume)
        await self.context.expose_binding("__autopilotRememberBridge", self._on_remember)
        self.context.on("page", self._on_new_page)

    def _on_new_page(self, page):
        self._new_pages.append(page)

    async def show_run(self, url):
        """Bring the tab a run ended on to the front (a parked queue item). Never clicks anything on it."""
        page = self.run_pages.get(url)
        if page is None or page.is_closed():
            return False
        try:
            await page.bring_to_front()
            return True
        except PWError:
            return False

    async def close_run(self, urls, busy=False):
        """Skip: close the tab a run ended on (never clicks anything on it). Returns how many tabs were closed."""
        closed = 0
        for url in urls:
            page = self.run_pages.pop(url, None)
            if page is None or page.is_closed() or (busy and page is self.page):
                continue
            for k in [k for k, v in self.run_pages.items() if v is page]:
                del self.run_pages[k]
            try:
                if self.context and len([p for p in self.context.pages if not p.is_closed()]) > 1:
                    await page.close()
                else:  # the last tab: keep the browser window open, just empty it
                    await page.goto("about:blank")
                closed += 1
            except PWError:
                pass
        return closed

    async def shutdown(self):
        try:
            if self.context:
                await self.context.close()
        except PWError:
            pass
        try:
            if self.pw:
                await self.pw.stop()
        except PWError:
            pass
        self.context = self.pw = None

    # ---------- bindings the page calls ----------
    # Playwright exposes these to every page and frame in the browser, so each checks who is calling: only the frame
    # the engine is filling right now gets the resume or saved answers, and only a frame the engine was put into
    # (still on the same site) may save answers. Other tabs, ads and chat widgets get nothing.
    def _bridge_ok(self, source, filling_now):
        frame = (source or {}).get("frame")
        if frame is None:
            return False
        if filling_now:
            return self.filling and frame is self._fill_frame
        try:
            return self._engine_frames.get(frame) == host_of(frame.url) != ""
        except PWError:
            return False

    async def _on_resume(self, source):
        if not self._bridge_ok(source, filling_now=True):
            return None
        path = self.resume_upload or self.tailored_resume or profile_loader.resume_path(self.profile)
        try:
            data = path.read_bytes()
        except OSError:
            return None
        word = path.suffix.lower() == ".docx"
        return {"name": resume_docx.NAME if word else resume_docx.PDF_NAME, "type": resume_docx.TYPE if word else "application/pdf",
                "b64": base64.b64encode(data).decode("ascii")}

    def _word_resume(self):
        """Forms get a .docx, not the PDF: the Word copy of this run's resume (main or tailored)."""
        pdf = self.tailored_resume or profile_loader.resume_path(self.profile)
        tex = pdf.parent / "resume.tex" if self.tailored_resume else resume_docx.BASE_TEX
        return resume_docx.for_pdf(pdf, tex)

    async def _on_remember(self, source, entries):
        if isinstance(entries, list) and self._bridge_ok(source, filling_now=False):
            n = self.store.learn(entries, site=host_of(source["frame"].url))
            if n:
                self.note(f"Saved {n} answer{'s' if n != 1 else ''} for next time.")

    async def _on_ask_claude(self, source, batch):
        """The engine found questions no rule or saved answer covers. Saved answers first, then Claude."""
        if not self._bridge_ok(source, filling_now=True) or not isinstance(batch, dict):
            return {"error": "not running"}
        job = batch.get("job") if isinstance(batch.get("job"), dict) else {}
        company = str(job.get("company") or "")
        self.log["job"] = self.log.get("job") or job
        questions = [q for q in batch.get("questions", []) if isinstance(q, dict) and isinstance(q.get("key"), str)]
        if not job.get("description"):
            found = self._found_description()
            if found or self.posting_text:
                job = {**job, "description": found or self.posting_text}
        out, ask, context = [], [], []
        for q in questions:
            if q.get("current"):
                context.append(q)
                continue
            asked = str(q.get("question") or "").strip().lower()
            if asked in self.declined:  # Claude already said it cannot answer this; do not ask again this run
                out.append({"key": q["key"], "answer": None, "reason": self.declined[asked]})
                continue
            if isinstance(q.get("how"), str) and q["how"].strip():
                ask.append(q)  # The user taught how to answer this: Claude works it out for this job
                continue
            saved = self.store.lookup(str(q.get("question") or ""), q.get("kind"), q.get("options") or [], company,
                                      role=str(job.get("title") or ""), max_length=q.get("maxLength"))
            if saved:
                out.append({"key": q["key"], "answer": saved["v"],
                            "reason": "saved answer, no Claude call" + (" (AI-written, not reviewed yet)" if saved.get("review") else "")})
                self._ai_note(q, saved["v"], from_saved=True, review=bool(saved.get("review")))
                context.append({**q, "current": saved["v"]})
            else:
                ask.append(q)
        enabled, model = profile_loader.claude_settings(self.profile)
        if ask and enabled:
            self.step(f"Asking Claude to draft {len(ask)} answer{'s' if len(ask) != 1 else ''} (about 10-60 seconds)")
            past = [{"question": e["q"], "answer": e["v"]} for _, e in self.store.rows()
                    if not e.get("company") and not e.get("essay")][:200]
            prompt = claude_cli.build_prompt(job, context + ask, profile_loader.about_text(self.profile), past)
            model = claude_cli.pick_model(ask, model, profile_loader.essay_model(self.profile))
            try:
                got = await asyncio.to_thread(claude_cli.ask, prompt, model, self.claude_command)
            except claude_cli.ClaudeError as e:
                self.note(f"Claude could not answer: {e}")
                self.claude_error = str(e)
                return {"answers": out, "error": str(e)} if not out else {"answers": out}
            by_key = {q["key"]: q for q in ask}
            for a in got:
                q = by_key.get(a["key"])
                if not q:
                    continue
                if not a["answer"]:
                    self.declined[str(q.get("question") or "").strip().lower()] = a["reason"] or "Claude could not answer"
                if a["answer"]:
                    kind = q.get("kind") or "text"
                    question = str(q.get("question") or "")
                    company_only = kind == "text" and bool(
                        COMPANY_ESSAY.search(question) or (len(company) >= 3 and company.lower() in (question + a["answer"]).lower()))
                    essay = kind == "text" and len(a["answer"]) > 80
                    if kind in ("text", "choice", "multi") and not q.get("how"):
                        self.store.add_ai(question, kind, a["answer"], company, company_only, essay)
                    self._ai_note(q, a["answer"], from_saved=False, review=True)
                out.append(a)
            self.step(f"Filling page {self.page_no}")
        elif ask:
            self.note(f"{len(ask)} question(s) need you: Claude is turned off in profile.yaml.")
        return {"answers": out}

    def _found_description(self):
        """The whole posting from ~/jobs, when this run started from a search result (richer than the page text)."""
        url = (self.log or {}).get("url") or ""
        try:
            from . import job_search
            for key in dict.fromkeys([url, unwrap_url(url).rstrip("/")]):
                text = job_search._saved(key).get("text") if key else ""
                if text:
                    return text[:8000]
        except Exception:
            pass
        return ""

    async def teach(self, row_id, frame_host, question, instruction):
        """The run log's teach box: the user says how to answer one field ("Yes", or "the top of the posting's hourly
        range"). Claude works the answer out from that, the job and the profile. It goes into the field when the page
        still shows it, and it is saved: a plain answer is reused as is, an instruction is worked out again per job."""
        instruction = " ".join(str(instruction or "").split())[:500]
        question = " ".join(str(question or "").split())[:300]
        if not instruction or not question:
            return 400, {"error": "Type the answer, or how to work it out."}
        if self.filling:
            return 409, {"error": "Apply is filling a page right now. Try again when it pauses."}
        frame = None
        for f, host in list(self._engine_frames.items()):
            if host and host == frame_host and not f.is_detached():
                frame = f
                break
        info = None
        if frame is not None and isinstance(row_id, int):
            try:
                info = await asyncio.wait_for(frame.evaluate(
                    "id => window.__autopilotAutofill && window.__autopilotAutofill.teachInfo(id)", row_id), timeout=15)
            except (PWError, asyncio.TimeoutError):
                info = None
        info = info if isinstance(info, dict) else {}
        q = {"key": "taught", "question": str(info.get("question") or question), "kind": str(info.get("kind") or "text"),
             "options": [o for o in info.get("options") or [] if isinstance(o, str)], "maxLength": info.get("maxLength"),
             "required": True, "how": instruction}
        if getattr(self, "profile", None) is None:
            self.profile = profile_loader.load()
        enabled, model = profile_loader.claude_settings(self.profile)
        answer, reason = instruction, ""
        if enabled:
            job = dict(self.log.get("job") or {})
            if not job.get("description"):
                job["description"] = self._found_description() or self.posting_pay or self.posting_text
            prompt = claude_cli.build_prompt(job, [q], profile_loader.about_text(self.profile), [])
            model = claude_cli.pick_model([q], model, profile_loader.essay_model(self.profile))
            try:
                got = await asyncio.to_thread(claude_cli.ask, prompt, model, self.claude_command)
            except claude_cli.ClaudeError as e:
                return 502, {"error": f"Claude could not answer: {e}"}
            hit = next((a for a in got if a.get("key") == "taught"), None) or {}
            answer, reason = hit.get("answer"), str(hit.get("reason") or "")
        if not answer:
            return 422, {"error": "Claude could not work out an answer from that" + (f": {reason}" if reason else ".")}
        plain = answer.strip().lower() == instruction.strip().lower()
        self.store.teach(q["question"], q["kind"], answer, "" if plain else instruction)
        self.declined.pop(q["question"].strip().lower(), None)
        filled, note = False, "the page no longer shows this field"
        if frame is not None and isinstance(row_id, int):
            try:
                res = await asyncio.wait_for(frame.evaluate(
                    "([id, v]) => window.__autopilotAutofill.teachFill(id, v)", [row_id, answer]), timeout=30)
                filled = isinstance(res, dict) and res.get("status") in ("guessed", "filled", "kept")
                note = "" if filled else str((res or {}).get("note") or "the field did not take it")
            except (PWError, asyncio.TimeoutError) as e:
                note = str(e)[:120]
        self.note(f"Learned: {q['question'][:80]} = {answer[:140]}" +
                  ("" if filled else f" (saved for next time; {note}, so fill this one in the browser)"))
        return 200, {"answer": answer, "filled": filled, "note": note, "rule": "" if plain else instruction}

    def _ai_note(self, q, answer, from_saved, review):
        self.log["ai_answers"].append({"page": self.page_no, "question": str(q.get("question") or "")[:300],
                                       "answer": answer, "from_saved": from_saved, "needs_review": review})

    # ---------- page helpers ----------
    async def frames(self):
        out = []
        for f in self.page.frames:
            if f.is_detached():
                continue
            out.append(f)
        return out

    async def probe(self):
        """Look at every frame. Returns the main frame's view plus buttons and fields from all frames."""
        src = self._probe_src

        async def read(f):
            try:
                v = await asyncio.wait_for(f.evaluate(src), timeout=10)
            except (PWError, asyncio.TimeoutError):
                return None
            v["frame"] = f
            return v
        # all frames at once: a slow ad or chat frame no longer holds up the others (same order as before)
        views = [v for v in await asyncio.gather(*(read(f) for f in await self.frames())) if v]
        if not views:
            return None
        main = next((v for v in views if v["top"]), views[0])
        return {
            "views": views, "main": main,
            "fields": sum(v["fieldCount"] for v in views),
            "passwords": sum(v["passwordCount"] for v in views),
            "captcha": any(v["captcha"] for v in views),
            "text": " ".join(v["text"] for v in views)[:12000],
            "errors": [e for v in views for e in v["errors"]],
            "sig": "||".join(v["sig"] for v in views if v["fieldCount"] or v["top"]) + "||" + main["url"].split("#")[0],
            "buttons": [(v["frame"], b) for v in views for b in v["buttons"] if not b["disabled"]],
            "loading": any(v["loading"] for v in views),
            "job_posting": any(v.get("jobPosting") for v in views),
        }

    async def settle(self):
        """Wait until the page stops changing (single-page sites draw their forms late)."""
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=30000)
        except PWTimeout:
            pass
        last, stable, deadline = None, 0, time.monotonic() + self.settle_timeout
        while time.monotonic() < deadline:
            try:
                now = await self.page.evaluate("() => [document.body ? document.body.innerText.length : 0, document.querySelectorAll('input,select,textarea,button').length, !!document.querySelector('[data-automation-id=loadingSpinner],[aria-busy=true]')]")
            except PWError:
                now = None
            if now and now == last and not now[2] and now[0] > 0:
                stable += 1
                if stable >= 2:   # three equal looks 0.25s apart: the page has stopped changing
                    return
            else:
                stable = 0
            last = now
            await asyncio.sleep(0.25)   # was 0.35 (2026-12-14: Workday spent ~3 s a page here)

    async def safe_click(self, frame, button_id, purpose):
        """Click one tagged button after re-reading its text. Refuses anything that could submit the application."""
        loc = frame.locator(f'[data-autopilot-btn="{button_id}"]').first
        text = re.sub(r"\s+", " ", await loc.evaluate(
            "e => (e.tagName === 'INPUT' ? e.value : (e.innerText || e.getAttribute('aria-label') || e.title || ''))")).strip()
        ok = {
            "next": bool(NEXT.match(text)) and not FORBIDDEN.search(text),
            "apply": bool(APPLY_START.match(text)),
            "cookies": bool(COOKIE_DECLINE.match(text)),
            "account-link": bool(WD_LINK.match(text)),
            "forgot-password": bool(FORGOT_LINK.match(text)),
            "reset-request": bool(RESET_SEND.match(text)),
            "reset-set": bool(RESET_SET.match(text)),
            "code-verify": bool(CODE_BUTTON.match(text)),
            "resume-pick": bool(RESUME_PICK.match(text)),
        }.get(purpose, False)
        if ok and purpose == "code-verify":
            # only on a page that is just the code boxes: never a button on a form with other questions
            shape = await frame.evaluate(CODE_BOXES_JS, False)
            ok = shape["count"] > 0 and shape["others"] == 0
        if ok and purpose in ("reset-request", "reset-set"):
            # Submit-like words are allowed here only on a bare password-reset form: no application fields at all.
            shape = await frame.evaluate(RESET_SHAPE_JS)
            if purpose == "reset-request":
                ok = shape["pw"] == 0 and shape["other"] == 0 and shape["email"] >= 1 and bool(re.search(r"forgot|reset|password", shape["text"], re.I))
            else:
                ok = 1 <= shape["pw"] <= 3 and shape["other"] == 0 and bool(re.search(r"password", shape["text"], re.I))
        if not ok:
            extra = (f"; page has {shape['email']} email, {shape['pw']} password, {shape['other']} other fields"
                     if purpose in ("reset-request", "reset-set") and 'shape' in locals() else "")
            raise RuntimeError(f"Refused to click '{text}' (not a {purpose} button{extra})")
        self.log["clicks"].append({"page": self.page_no, "purpose": purpose, "text": text})
        await loc.click(timeout=10000)

    def _find_apply(self, state):
        """An Apply button, preferring one that opens the application over one that only opens a menu: after the
        menu opens, its "Apply Now" item is taken (Zurich on SuccessFactors, 2026-12-13)."""
        hits = [(f, b) for f, b in state["buttons"] if not b["inHeader"] and not b.get("inBanner") and APPLY_START.match(b["text"])]
        return next((h for h in hits if not h[1].get("popup")), None) or (hits[0] if hits else None)

    def find(self, state, pattern, *, header_ok=False):
        for frame, b in state["buttons"]:
            if (header_ok or not b["inHeader"]) and pattern.match(b["text"]):
                return frame, b
        return None

    async def switch_to_new_tab(self, before_count):
        # A site that opens the form in a new tab does it within a moment of the click. Stop waiting early when the
        # new tab shows up, or when this tab has already moved to another address (then no new tab is coming).
        start_url, t0 = self.page.url, time.monotonic()
        while time.monotonic() - t0 < 2.5:
            await asyncio.sleep(0.25)
            if any(not p.is_closed() for p in self._new_pages[before_count:]):
                await asyncio.sleep(0.3)   # let a second popup (some boards open two) arrive too
                break
            if time.monotonic() - t0 >= 1.0 and self.page.url.split("#")[0] != start_url.split("#")[0]:
                break
        fresh = [p for p in self._new_pages[before_count:] if not p.is_closed()]
        if fresh:
            self.page = fresh[-1]
            await self.page.bring_to_front()
            self.note("The site opened the form in a new tab; following it.")

    # ---------- the engine ----------
    async def fill(self, dry):
        bank = self.store.engine_bank()
        rows = []
        self._row_frames = {}    # (host, row id) -> the frame the row is in
        self.filling = True
        self.claude_error = ""
        try:
            for f in await self.frames():
                if f is not self.page.main_frame and (NOT_FORM_FRAME.search(host_of(f.url)) or "/recaptcha/" in f.url):
                    continue
                try:
                    # boxes inside web components count too (ADP's <sdf-input>, 2026-12-13)
                    count = await f.evaluate("""() => { const sel = 'input,select,textarea,button[aria-haspopup]';
                        const deep = (r) => r.querySelectorAll(sel).length + [...r.querySelectorAll('*')]
                          .reduce((n, e) => n + (e.shadowRoot ? deep(e.shadowRoot) : 0), 0);
                        return deep(document); }""")
                except PWError:
                    continue
                if not count:
                    continue
                try:
                    self._fill_frame = f
                    await f.evaluate(self._inject_src)
                    self._engine_frames[f] = host_of(f.url)
                    await f.evaluate("b => window.__autopilotAutofill.setSaved(b)", bank)
                    await f.evaluate("t => window.__autopilotAutofill.setPosting(t)", self.posting_pay)
                    # the engine waits only briefly for an upload to show; _confirm_uploads looks longer, page-wide
                    await f.evaluate("() => { window.__autopilotUploadWait = 1500; }")
                    # Resumes sent earlier in this run survive a reload or sign-in, so the engine never sends a second copy.
                    await f.evaluate(SEED_SENT_JS, sorted(getattr(self, "resume_sent", ())))
                    early = None if dry else await site_adapters.pick(f, host_of(f.url))
                    if early and getattr(early, "CLAIM", None):
                        # the adapter's own fields: the engine leaves them to it (no double work, ~6 s a Greenhouse page)
                        await f.evaluate("""([sel, box]) => document.querySelectorAll(sel).forEach((e) =>
                            ((box && e.closest(box)) || e).setAttribute('data-autopilot-adapted', '1'))""", [early.CLAIM, early.CONTAINER])
                    if early and hasattr(early, "pre"):
                        # lists that must be set before the engine types the phone (Dayforce opens its SMS consent
                        # window then, and the window covers the form)
                        await early(f, profile_loader.engine_profile(self.profile)).pre()
                    got = await asyncio.wait_for(f.evaluate("d => window.__autopilotAutofill.run({ dry: d })", dry), timeout=240)
                    try:   # where the engine's time went: add entries / fields / files / Claude (the speed report)
                        ph = await f.evaluate("() => window.__autopilotPhase || null")
                        if ph:
                            self.log.setdefault("phases", []).append({k: round((ph.get(k, ph["start"]) - ph["start"]) / 1000, 2)
                                                                     for k in ("entries", "scan", "late", "fields", "files", "claude")} |
                                                                    {"slow": ph.get("slow") or [], "gaps": ph.get("gaps") or []})
                    except PWError:
                        pass
                    if not dry and hasattr(self, "resume_sent"):
                        self.resume_sent.update(await f.evaluate(READ_SENT_JS))
                except asyncio.TimeoutError:
                    rows.append({"label": "(part of the page)", "status": "failed", "required": False,
                                 "note": "filling took too long in one frame"})
                    continue
                except PWError as e:
                    if "detached" in str(e).lower() or "closed" in str(e).lower():
                        continue
                    rows.append({"label": "(part of the page)", "status": "failed", "required": False, "note": str(e)[:200]})
                    continue
                host = host_of(f.url)
                adapter = None if dry else await site_adapters.pick(f, host)
                if adapter:
                    # the system's own fields by their own names (Workday, Greenhouse), with real clicks and keys, each
                    # read back: they replace the engine's rows for the same fields (the engine still answers the
                    # employer's own questions)
                    try:
                        arows = await adapter(f, profile_loader.engine_profile(self.profile)).run()
                        taken = set(await f.evaluate("ids => window.__autopilotAutofill.adaptedIds(ids)", [r.get("id") for r in got]))
                        got = [r for r in got if r.get("id") not in taken] + arows
                    except PWError as e:
                        self.note(f"{adapter.__name__} adapter stopped: {str(e).splitlines()[0][:120]}")
                for r in got:
                    self._row_frames[(host, r.get("id"))] = f
                rows += [{**r, "frame": host} for r in got]
        finally:
            self.filling = False
            self._fill_frame = None
        return rows

    # ---------- account step ----------
    def _account_view(self, state):
        """The frame holding an account form, and what kind: workday / generic / email step. None if not an account page."""
        for v in state["views"]:
            if v["wd"]["email"] and v["wd"]["password"]:
                return v, "workday"
        for v in state["views"]:
            if v["looksLikeApplication"]:
                continue
            if v["passwordCount"] or v["icimsEmailStep"]:
                return v, "generic"
        return None, None

    @staticmethod
    def account_host(url):
        """The site a sign-in form belongs to, or None when it is not safe to type a password there (not https)."""
        u = urlparse(url or "")
        local = (u.hostname or "") in ("127.0.0.1", "localhost")
        if u.scheme == "https" or (u.scheme == "http" and local):
            return (u.hostname or "").lower() or None
        return None

    async def do_account(self, view, kind):
        frame = view["frame"]
        # The password belongs to the site that shows the form (its own frame), not to the page around it.
        host = self.account_host(view.get("url") or frame.url)
        if not host:
            await self.wait_for_user("This sign-in form is not on a secure (https) page, so I will not type a password "
                                     "into it. Sign in yourself if you trust it, then press Continue.")
            return
        if host != host_of(self.page.url):
            self.note(f"The sign-in form on this page belongs to {host}, so its password is kept under that site.")
        email = profile_loader._text(self.profile["account_email"])
        saved = self.vault.get(host)
        legacy = credentials.legacy_password() if credentials.site_key(host) in credentials.legacy_sites() else None
        fill_js = self._fill_js
        pending = self.pending_pw.pop(credentials.site_key(host), None)
        if pending:
            password, mode = pending, "signin"
        elif saved and saved.get("password"):
            password, mode = saved["password"], "signin"
        elif legacy:
            password, mode = legacy, "signin"
        else:
            password, mode = None, "create"

        if kind == "workday":
            showing_create = view["wd"]["verify"]
            # Switch between Sign In and Create Account if the wrong one is showing.
            if mode == "signin" and showing_create and view["wd"]["signInLink"]:
                await frame.locator("[data-automation-id=signInLink]").first.click(timeout=8000)
                await asyncio.sleep(1.5)
            elif mode == "create" and not showing_create and view["wd"]["createLink"]:
                await frame.locator("[data-automation-id=createAccountLink]").first.click(timeout=8000)
                await asyncio.sleep(1.5)
            elif mode == "create" and not showing_create:
                await self.wait_for_user(
                    "This site shows a Sign In form and I have no password saved for it. Sign in yourself "
                    "(or click Create Account on the page), then press Continue.")
                return
        if mode == "create":
            password = credentials.new_password()
            # Saved before the click, so the password is never lost even if the app closes mid-step.
            self.vault.put(host, email, password, "creating")
        self.step("Creating your account on this site" if mode == "create" else "Signing in")
        sent_at = time.time()
        fn = "runFill" if kind == "workday" else "runFillIcims"
        if self.account_host(frame.url) != host:  # the frame moved since it was checked
            await self.wait_for_user("The sign-in form changed to another site before I typed the password, so I "
                                     "stopped. Sign in yourself, then press Continue.")
            return
        try:
            result = await frame.evaluate(f"([e, p]) => {{ {fill_js}; return {fn}(e, p); }}", [email, password])
        except PWError as e:
            await self.wait_for_user(f"The account form could not be filled ({str(e)[:120]}). Sign in or create the account yourself, then press Continue.")
            return
        if result and result.get("skip"):
            return "not-account"
        if not result or not result.get("ok"):
            msg = (result or {}).get("message") or "the account form could not be completed"
            if "CAPTCHA" in msg:
                await self.wait_for_user("Solve the CAPTCHA on the page, then press Continue (I will press the account button).")
                await frame.evaluate(f"([e, p]) => {{ {fill_js}; return {fn}(e, p); }}", [email, password])
            else:
                await self.wait_for_user(f"Account step: {msg} Then press Continue.")
                return
        await asyncio.sleep(4)
        await self.settle()
        state = await self.probe()
        text = state["text"] if state else ""
        still_form = bool(state and state["passwords"])
        if mode == "create":
            if EXISTS_TEXT.search(text):
                # The shared account-bot password is only ever sent to sites where the bot made an account.
                self.vault.set_status(host, "exists, password unknown")
                if await self.recover_password(host, email):
                    return
                await self.wait_for_user(
                    f"This site already has an account for {email}, and I do not have its password. Sign in yourself "
                    "(use 'Forgot password' if needed), then press Continue.")
                return
            if VERIFY_TEXT.search(text):
                await self.verify_email(sent_at, created=True)
                return
            if still_form and not state["errors"] and kind == "workday" and await frame.evaluate(
                    "() => !document.querySelector('[data-automation-id=verifyPassword]') && !!document.querySelector('[data-automation-id=password]')"):
                # Workday answers a new account with its Sign In form (Broadridge, 2026-12-13): it was created, sign in
                self.vault.set_status(host, "created")
                self.note("Account created. Signing in with its saved password.")
                return
            if still_form:
                errs = "; ".join(state["errors"][:3])
                await self.wait_for_user("The account was not created" + (f" ({errs})" if errs else "") +
                                         ". Fix it on the page and click Create Account yourself, then press Continue.")
                return
            self.vault.set_status(host, "created")
            self.note("Account created. Its password is saved (encrypted) on this computer.")
        else:
            for _ in range(4):    # a slow sign-in: the form may still be there for a few seconds
                if not (still_form and not BAD_LOGIN.search(text) and not state["errors"]):
                    break
                await asyncio.sleep(2)
                state = await self.probe() or state
                text, still_form = state["text"], bool(state["passwords"])
            if still_form and not BAD_LOGIN.search(text) and not state["errors"]:
                # never "Signed in." while the sign-in form is still showing (NVIDIA, 2026-12-13: the click
                # missed Workday's overlay and the app said "Signed in." three times)
                await self.wait_for_user("I pressed Sign In but the sign-in form is still showing, with no error. "
                                         "Sign in yourself on the page, then press Continue.")
                return
            if still_form and (BAD_LOGIN.search(text) or state["errors"]):
                self.vault.set_status(host, "sign-in failed")
                env_pw = self.reset_password_value()
                key = "env:" + credentials.site_key(host)
                if env_pw and env_pw != password and key not in self.reset_tried:
                    # An earlier reset (or the old account bot) may already have set the .env password: try it first.
                    self.reset_tried.add(key)
                    self.note("Trying the password from .env.")
                    # Tried once; the saved password stays until this one actually signs in.
                    self.pending_pw[credentials.site_key(host)] = env_pw
                    self.signin_gen += 1
                    await self.page.reload()
                    return
                if await self.recover_password(host, email):
                    return
                await self.wait_for_user("Sign-in did not work with the saved password. Sign in yourself on the page, then press Continue.")
                return
            if VERIFY_TEXT.search(text):
                await self.verify_email(sent_at, created=False)
                return
            if pending or not saved:
                reset = credentials.site_key(host) in self.reset_tried
                self.vault.put(host, email, password, "password reset" if reset else "existing account")
            elif saved.get("status") == "creating":
                self.vault.set_status(host, "created")
            elif saved.get("status") == "trying .env password":
                self.vault.set_status(host, "existing account")
            self.note("Signed in.")

    async def recover_password(self, host, email) -> bool:
        """Sign-in failed on the user's own account: use the site's Forgot password, read the reset email, set the
        password to the shared one in .env, and save it. True when done (the loop then signs in).
        False means fall back to asking the user. Once per site per run. The password is never shown or logged."""
        new_pw = self.reset_password_value()
        if not new_pw:
            # Read fresh each time: once the user adds it, Continue on the pause below retries the reset.
            self.note("I can reset this password with the site's 'Forgot password', but .env has no "
                      "APPLY_PASSWORD (the password to reset it to). Add the line APPLY_PASSWORD=your-password there, "
                      "save, then press Continue and I will reset it.")
            return False
        if credentials.site_key(host) in self.reset_tried:
            return False
        mail = self._gmail()
        if not mail or not hasattr(mail, "wait_for_reset"):
            self.note("I could reset this password with 'Forgot password', but Gmail is not connected. "
                      "Add GMAIL_APP_PASSWORD to .env to let me do that next time.")
            return False
        self.reset_tried.add(credentials.site_key(host))
        start_url = self.page.url
        self.step("Resetting the password with the site's 'Forgot password'")
        try:
            # 1. the Forgot password link
            state = await self.probe()
            hit = state and self.find(state, FORGOT_LINK, header_ok=True)
            if not hit:
                self.note("No 'Forgot password' link on this sign-in page.")
                return False
            await self._click_reset(hit, "forgot-password")
            await asyncio.sleep(2)
            await self.settle()
            # 2. the email box and its send button
            sent_at = None
            for _ in range(3):
                state = await self.probe()
                for v in (state["views"] if state else []):
                    try:
                        filled = await v["frame"].evaluate(SET_INPUTS_JS, ["email", email, False])
                    except PWError:
                        continue
                    btn = next((b for b in v["buttons"] if not b["disabled"] and RESET_SEND.match(b["text"])), None)
                    if filled and btn:
                        sent_at = time.time()
                        await self._click_reset((v["frame"], btn), "reset-request")
                        break
                if sent_at:
                    break
                await asyncio.sleep(1.5)
            if not sent_at:
                self.note("The 'Forgot password' page did not show an email box I could use.")
                return False
            # 3. the reset email
            self.step("Waiting for the password reset email in Gmail (up to 3 minutes)")
            suffixes, _ = self._mail_rules(host, self.page.url)
            # Stop works during the wait: the mail check keeps running in its thread, but nothing is changed after it.
            wait = asyncio.ensure_future(asyncio.to_thread(mail.wait_for_reset, sent_at, email, suffixes, self.gmail_wait))
            wait.add_done_callback(lambda f: f.cancelled() or f.exception())
            while not wait.done():
                if self.stopped:
                    self.note("Stopped while waiting for the reset email. The password was not changed.")
                    raise Stopped()
                await asyncio.wait({wait}, timeout=1)
            try:
                link = wait.result()
            except Exception as e:  # mail errors must never crash the run
                self.note(f"Gmail check failed: {type(e).__name__}")
                link = None
            if not link:
                self.note("No password reset email with a link arrived.")
                return False
            if self.stopped:
                self.note("Stopped before the new password was set. The password was not changed.")
                raise Stopped()
            # 4. set the new password in its own tab
            if not await self._set_new_password(link, new_pw, suffixes):
                return False
            # Saved only once signing in with it works (do_account), so an unconfirmed reset never replaces the old one.
            self.pending_pw[credentials.site_key(host)] = new_pw
            self.note("Password reset through the site's email. Signing in with the new one; it is saved once that works.")
            self.signin_gen += 1
            await self.page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
            return True
        except (PWError, RuntimeError, asyncio.TimeoutError) as e:
            self.note(f"Password reset stopped: {str(e).splitlines()[0][:120]}")
            return False

    async def _click_reset(self, hit, purpose):
        frame, b = hit
        try:
            await self.safe_click(frame, b["id"], purpose)
        except PWError:
            # Workday covers its buttons with a click filter; send the click events straight to the element.
            loc = frame.locator(f'[data-autopilot-btn="{b["id"]}"]').first
            await loc.evaluate("e => ['pointerdown','mousedown','pointerup','mouseup','click'].forEach(t => "
                               "e.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window})))")

    async def _set_new_password(self, link, new_pw, suffixes=()) -> bool:
        main = self.page
        tab = await self.context.new_page()
        self.page = tab
        try:
            await tab.goto(link, wait_until="domcontentloaded", timeout=30000)
            await self.settle()
            if suffixes and not mailbox.on_portal(tab.url, suffixes):
                # the link redirected away from this employer's site: never type the password there
                self.note(f"The reset link went to {host_of(tab.url)}, not this employer's site, so I stopped.")
                return False
            for _ in range(3):
                state = await self.probe()
                for v in (state["views"] if state else []):
                    if not v["passwordCount"]:
                        continue
                    await v["frame"].evaluate(SET_INPUTS_JS, ["password", new_pw, False])
                    btn = next((b for b in v["buttons"] if not b["disabled"] and RESET_SET.match(b["text"])), None)
                    if not btn:
                        continue
                    if self.stopped:  # last moment Stop can still prevent the change
                        self.note("Stopped before the new password was set. The password was not changed.")
                        raise Stopped()
                    await self._click_reset((v["frame"], btn), "reset-set")
                    await asyncio.sleep(3)
                    await self.settle()
                    after = await self.probe()
                    if after and RESET_DONE.search(after["text"] + " " + " ".join(after["errors"])):
                        return True
                    if after and after["passwords"] and (after["errors"] or BAD_LOGIN.search(after["text"])):
                        errs = "; ".join(after["errors"][:2])
                        self.note("The site did not accept the new password" + (f" ({errs[:150]})" if errs else "") + ".")
                        return False
                    return True
                await asyncio.sleep(1.5)
            self.note("The reset link did not open a new-password form I could use.")
            return False
        finally:
            self.page = main
            try:
                await tab.close()
            except PWError:
                pass
            await main.bring_to_front()

    async def verify_email(self, sent_at, created):
        """The site sent a verification email. Use Gmail if it is set up, otherwise ask the user."""
        host = host_of(self.page.url)
        gmail = self._gmail()
        if gmail:
            self.step("Waiting for the verification email in Gmail (up to 3 minutes)")
            suffixes, sender = self._mail_rules(host, self.page.url)
            try:
                kind, value = await asyncio.to_thread(gmail.wait_for_verification, sent_at,
                                                      profile_loader._text(self.profile["account_email"]),
                                                      suffixes, sender, self.gmail_wait)
            except Exception as e:  # Gmail errors must never crash the run
                if "invalid_grant" in str(e) or "expired" in str(e).lower() or "revoked" in str(e).lower():
                    self.note("Gmail access has expired, so I cannot read the verification email. To turn this back on, "
                              "add GMAIL_APP_PASSWORD to .env (see the README, Gmail).")
                else:
                    self.note(f"Gmail check failed: {str(e)[:120]}")
                kind = value = None
            if kind == "link":
                tab = await self.context.new_page()
                try:
                    await tab.goto(value, wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(3)
                finally:
                    await tab.close()
                await self.page.reload()
                self.vault.set_status(host, "created + verified")
                self.note("Email verified. Signing in next.")
                return
            if kind == "code":
                field = self.page.locator("input[autocomplete='one-time-code'], input[name*='code' i], input[id*='code' i], input[name*='otp' i]")
                if await field.count():
                    await field.first.fill(value)
                    self.vault.set_status(host, "created + verified")
                    await self.wait_for_user(f"I typed the verification code {value} from Gmail. Click the page's Verify button, then press Continue.")
                    return
                await self.wait_for_user(f"The verification code from Gmail is {value}. Enter it on the page, then press Continue.")
                return
        await self.wait_for_user(
            "This site sent a verification email. Open Gmail, click the link in the email from this site "
            "(or type its code into the page), then come back and press Continue.")

    async def _code_from_gmail(self, state) -> bool:
        """A page asking for a code that was emailed to the user: find the code in Gmail, type it, press Verify.
        True when the code went in. False (the page then pauses as before) when this is not a code page, Gmail
        is not set up, or no code email from this employer or about a job arrived in time."""
        found = None
        for v in state["views"]:
            try:
                info = await v["frame"].evaluate(CODE_BOXES_JS, True)
            except PWError:
                continue
            if info["count"] and info["empty"] and info["others"] == 0:
                found = (v["frame"], info)
                break
        if not found:
            return False
        frame, info = found
        n = info["count"]
        digits = n if n > 1 else (info["maxLength"] if 4 <= (info["maxLength"] or 0) <= 8 else 6)
        gmail = self._gmail()
        if not gmail:
            self.note("This page wants the code that was emailed to you. Gmail is not set up for Apply, so I cannot "
                      "read it (add GMAIL_APP_PASSWORD to .env; see the README, Gmail).")
            return False
        since = max(self._run_started - 60, time.time() - 600)
        words = self._employer_words()
        self.step(f"Waiting for the {digits}-digit code email in Gmail (up to {self.gmail_wait // 60} minutes)")
        deadline, code = time.monotonic() + self.gmail_wait, None
        while True:
            if self.stopped:
                raise Stopped()
            try:
                code = await asyncio.to_thread(gmail.find_code, since, digits, words)
            except Exception as e:  # Gmail errors must never crash the run
                if "invalid_grant" in str(e) or "expired" in str(e).lower() or "revoked" in str(e).lower():
                    self.note("Gmail access has expired, so I cannot read the code email. To turn this back on, "
                              "add GMAIL_APP_PASSWORD to .env (see the README, Gmail).")
                else:
                    self.note(f"Gmail check failed: {str(e)[:120]}")
                return False
            if code in self._codes_used:
                self.note(f"The newest code in Gmail ({code}) was already tried and the page is still asking.")
                return False
            if code or time.monotonic() >= deadline:
                break
            await asyncio.sleep(self.code_poll)
        if not code:
            self.note(f"No code email for this application reached Gmail within {self.gmail_wait // 60} minutes.")
            return False
        self._codes_used.add(code)
        if not await self._type_code(frame, code):
            self.note(f"The code from Gmail is {code}, but I could not type it into the page.")
            return False
        self.note(f"Typed the {digits}-digit code from Gmail.")
        await asyncio.sleep(1.5)
        await self.settle()
        after = await self.probe()
        if after and after["sig"] == state["sig"]:
            hit = self.find(after, CODE_BUTTON)
            if hit:
                try:
                    await self.safe_click(hit[0], hit[1]["id"], "code-verify")
                    await self._wait_moved(after["sig"], 10)
                except (PWError, RuntimeError) as e:
                    self.note(f"I typed the code but could not press '{hit[1]['text']}': {str(e).splitlines()[0][:100]}")
        return True

    async def _retry_real_clicks(self, rows):
        """Choices the engine clicked but the field "did not keep" (Oracle's lists ignore made-up clicks): pick the
        same option again with real mouse clicks and typing. A row that now keeps its value becomes filled.
        Returns how many rows it filled."""
        flipped = 0
        # a Country list that showed no options to the engine's typing (Oracle lists that filter on real key presses)
        country = profile_loader.engine_profile(self.profile).get("country") or ""
        for r in rows:
            empty = r.get("status") == "unmatched" and r.get("rule") == "country" and country and \
                (r.get("note") or "").startswith("no option matched") and "options were" not in (r.get("note") or "").lower()
            if not empty and (r.get("status") != "failed" or "did not keep it" not in (r.get("note") or "") or not r.get("value")):
                continue
            if r.get("rule") == "address line 1":
                continue   # an address suggestion is never forced in: it fills the town, state and ZIP with it
            frame, want = self._row_frames.get((r.get("frame"), r.get("id"))), country if empty else r["value"]
            if not frame:
                continue
            try:
                if not await frame.evaluate("id => window.__autopilotAutofill && window.__autopilotAutofill.mark(id)", r["id"]):
                    continue
                box = frame.locator("[data-autopilot-row]").first
                await box.click()
                if await box.evaluate("e => e.tagName === 'INPUT' && !e.readOnly"):
                    await box.fill("")
                    if empty:      # one key at a time into this box: Oracle can move focus after a unique match
                        for ch in want[:30]:
                            await box.press("Space" if ch == " " else ch)
                    else:
                        await box.press_sequentially(want[:30], delay=40)
                hit = ""
                for n, w in enumerate(([want] + (["United States of America", "USA"] if empty and want.lower() == "united states" else [])) if empty else [want]):
                    hit = await self._poll(frame, BEST_OPTION_JS, [w, 2], 1.5 if n == 0 else 0) if empty \
                        else await self._poll(frame, OPTION_JS, w, 1.5)
                    if hit:
                        break
                if not hit:
                    await box.press("Escape")
                    continue
                await frame.locator("[data-autopilot-opt]").first.click()
                await asyncio.sleep(0.5)
                shown = await box.evaluate("e => (e.value || e.innerText || e.textContent || '')")
                shown = re.sub(r"\s+", " ", shown).strip().lower()
                # a phone code list shows only "+1" for the option "+1 (United States)" (Tiffany, 2026-12-13)
                if shown and (want.lower() in shown or shown == want.split(",")[0].strip().lower()
                              or (shown.startswith("+") and want.lower().startswith(shown + " "))):
                    r.update(status="filled", value=want, note=f'picked "{want}" with real typing and a click' if empty
                             else f'picked "{want}" with a real click (the list ignored the first click)')
                    flipped += 1
            except PWError:
                continue
        return flipped

    async def _recheck_boxes(self, rows):
        """Before Next: every box the fill ticked must still be ticked (a page that redraws can clear one)."""
        ticked = [r for r in rows if r.get("value") == "checked" and r.get("status") in ("filled", "kept") and r.get("id") is not None]
        by_frame = {}
        for r in ticked:
            f = self._row_frames.get((r.get("frame"), r.get("id")))
            if f:
                by_frame.setdefault(f, []).append(r["id"])
        for f, ids in by_frame.items():
            try:
                need = await f.evaluate("ids => window.__autopilotAutofill && window.__autopilotAutofill.recheck ? window.__autopilotAutofill.recheck(ids) : []", ids)
            except PWError:
                continue
            fixed = 0
            for i in need:   # a real click, which the page's own code always hears (S&P's disability box, 2026-12-14)
                box = f.locator(f'[data-autopilot-fix="{i}"]').first
                try:
                    await box.click(timeout=3000)
                    if await box.evaluate("e => e.checked && e.getAttribute('aria-checked') !== 'false'"):
                        fixed += 1
                except PWError:
                    try:   # covered by its label: click the label instead
                        await box.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e).click()")
                        fixed += 1
                    except PWError:
                        pass
            if fixed:
                self.note(f"Ticked {fixed} box(es) again that the page had not kept.")

    async def _confirm_uploads(self, rows):
        """A resume the engine attached but whose name the page did not show at once: look again, over the whole page
        (some sites list the file away from the drop zone, or only after the upload finishes), for up to 10 seconds.
        Found: filled. Not found: still left for the user to check, saying so plainly."""
        todo = [r for r in rows if r.get("rule") == "resume upload" and r.get("status") == "guessed" and r.get("value")]
        for r in todo:
            name = str(r["value"])
            stem = re.sub(r"\.[a-z0-9]+$", "", name, flags=re.I)
            frame = self._row_frames.get((r.get("frame"), r.get("id"))) or self.page.main_frame
            found = ""
            for _ in range(20):
                try:
                    found = await frame.evaluate(UPLOAD_SEEN_JS, [name, stem])
                except PWError:
                    break
                if found:
                    break
                await asyncio.sleep(0.5)
            if found:
                r.update(status="filled", note=f"the page lists the file ({found})")
            else:
                r["note"] = "attached, but after 10 seconds the page still does not list the file. Check it"

    async def _cx_pick(self, frame, loc, wants, exact):
        """An Oracle cx-select box: True when a row fitting wants was chosen and the box shows it, False when none
        fits, None when its list never opened (the slower general steps then try)."""
        box_id = await loc.get_attribute("id")
        frame_rows = frame.locator(f'[id="{box_id}-listbox"] [role=option]')
        wl = [str(w).strip().lower() for w in wants if str(w).strip()]
        fits = lambda t: (t in wl) or (not exact and any(t.startswith(w) for w in wl))
        for query in [wants[0]] + ([""] if len(wl) > 1 else []):
            await self._click_or_focus(loc)
            await loc.fill(str(query)[:40])
            texts, last, stable = [], None, 0
            for _ in range(20):
                await asyncio.sleep(0.12)
                texts = [re.sub(r"\s+", " ", t).strip().lower() for t in await frame_rows.all_inner_texts()]
                stable = stable + 1 if texts == last else 0
                last = texts
                if texts and stable >= 2:
                    break
            if not texts:
                continue
            pick = next((i for i, t in enumerate(texts) if t in wl), None)
            if pick is None and not exact:
                pick = next((i for i, t in enumerate(texts) if fits(t)), None)
            if pick is None:
                continue
            try:
                await frame_rows.nth(pick).click(timeout=3000)
            except PWError:
                return None
            await asyncio.sleep(0.25)
            shown = (await loc.input_value()).strip().lower()
            return bool(shown) and (fits(shown) or texts[pick].startswith(shown))
        await loc.press("Escape")
        return None if not texts else False

    @staticmethod
    async def _click_or_focus(loc):
        """Click a box, but never wait half a minute on one another list still covers (Oracle's Month list over the
        Year box cost 30 s per entry, Tiffany 2026-12-14): close what is open, try briefly, else focus it."""
        try:
            await loc.click(timeout=2500)
        except PWTimeout:
            try:
                await loc.press("Escape")
                await loc.click(timeout=1500)
            except PWError:
                await loc.focus()

    async def _new_boxes(self, mark=False):
        """mark=True tags every answerable box now on the page (every frame, web components too). mark=False counts the
        boxes that appeared since and are still EMPTY: a choice opened them (Dayforce's State after Country), so one
        more pass is due. Boxes the fill just answered never cause one (Tiffany spent 16 s on a needless pass)."""
        n = 0
        for f in self.page.frames:
            try:
                n += await f.evaluate("""(mark) => { const sel = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]):not([disabled]),select:not([disabled]),textarea:not([disabled])';
                    const shown = (e) => { const r = e.getBoundingClientRect(); if (!r.width && !r.height) return false;
                        for (let x = e; x && x.nodeType === 1; x = x.parentElement || x.getRootNode().host)
                        if (getComputedStyle(x).display === 'none') return false; return true; };
                    const all = []; const deep = (r) => { all.push(...r.querySelectorAll(sel)); r.querySelectorAll('*').forEach((e) => { if (e.shadowRoot) deep(e.shadowRoot); }); };
                    deep(document);
                    if (mark) { all.forEach((e) => e.setAttribute('data-autopilot-before', '1')); return 0; }
                    // a list box whose choice shows beside it (react-select, Ant Design, Workday prompts) is not empty
                    const chosen = (e) => { const c = e.closest('.select__container, .ant-select, [data-automation-id=multiSelectContainer]');
                        return !!(c && c.querySelector('.select__single-value, .ant-select-selection-item, [data-automation-id=selectedItem]')); };
                    return all.filter((e) => !e.hasAttribute('data-autopilot-before') && !e.value && !chosen(e) && shown(e)).length; }""", mark)
            except PWError:
                pass
        return n

    async def _fill_again(self, rows, dry):
        """One more engine pass: open rows take the new result, fields the page added since are appended."""
        again = await self.fill(dry)
        by_key = {(r.get("frame"), r.get("label")): r for r in again}
        seen = {(r.get("frame"), r.get("label")) for r in rows}
        rows = [by_key.get((r.get("frame"), r.get("label")), r) if r.get("status") in ("unmatched", "failed") else r
                for r in rows]
        return rows + [r for r in again if (r.get("frame"), r.get("label")) not in seen]

    @staticmethod
    async def _poll(frame, js, arg=None, wait=1.0, step=0.1):
        """Checks js every step seconds until it returns something truthy, for at most wait seconds (2026-12-13:
        replaces fixed sleeps, so a list or form that is already there is used at once; the longest wait stays)."""
        end = time.monotonic() + wait
        while True:
            got = await frame.evaluate(js, arg)
            if got or time.monotonic() >= end:
                return got
            await asyncio.sleep(step)

    # ---------- Oracle Experience / Education ----------
    async def _oracle_entries(self, state):
        """Pages with ADD EXPERIENCE / ADD EDUCATION buttons (Oracle): add one entry per resume job and one for the
        school, each through the small form the button opens, unless the section already lists it. A form that will
        not save is left open and comes back as a required row, so the run pauses for the user."""
        rows = []
        if not any(ADD_ENTRY.match(b["text"]) for _, b in state["buttons"]):
            return rows
        frame = next((f for f, b in state["buttons"] if ADD_ENTRY.match(b["text"])), None)
        try:   # entries come before the page fill: the engine's list helpers (Oracle JET lists) must be there
            if not await frame.evaluate("() => !!window.__autopilotAutofill"):
                await frame.evaluate(self._inject_src)
        except PWError:
            pass
        where = host_of(frame.url) + urlparse(frame.url).path
        work = [w for w in profile_loader.engine_profile(self.profile)["work"]]
        edu = profile_loader.engine_profile(self.profile)
        plan = [("experience", w["company"], w) for w in work] + [("education", edu["school"], edu)]
        for kind, name, item in plan:
            key = (where, kind, name)
            if key in self._entries_done:
                continue
            button_re = r"(?:(?:work |job |professional )?experience|work history|employment)" if kind == "experience" else r"(?:education|school)"
            try:
                section = await frame.evaluate(ENTRY_SECTION_JS, "add " + button_re)
            except PWError:
                section = None
            if section is None:
                continue
            if (where, kind) not in self._entries_cleared:
                self._entries_cleared.add((where, kind))
                gone, left = await self._clear_entries(frame)
                if gone or left:
                    self.note(f"Removed {gone} {kind} entr{'y' if gone == 1 else 'ies'} left from an earlier try, to start over"
                              + (f"; {left} would not go away" if left else "") + ".")
                    try:
                        section = await frame.evaluate(ENTRY_SECTION_JS, "add " + button_re) or ""
                    except PWError:
                        section = ""
            short = re.split(r"\s+[-–—]\s+|,", name)[0].strip().lower()
            if short and short in section.lower():
                self._entries_done.add(key)
                rows.append({"label": f"{kind.title()}: {name}", "rule": f"oracle {kind}", "value": name, "status": "kept",
                             "required": False, "note": "already listed", "frame": host_of(frame.url)})
                continue
            self._entries_done.add(key)   # one try per run: a second Add would make a duplicate entry
            self.step(f"Adding {kind}: {name}")
            row = await self._add_entry(frame, kind, button_re, item)
            rows.append({**row, "label": f"{kind.title()}: {name}", "rule": f"oracle {kind}", "frame": host_of(frame.url)})
            if row["status"] == "failed":
                break   # the open form needs the user; adding more would stack forms
        return rows

    async def _clear_entries(self, frame):
        """Removes every entry the marked section lists (an earlier try's, or Oracle's own import from the resume).
        Returns (removed, still there)."""
        gone, stuck = 0, 0
        await self._save_section_html(frame)
        for _ in range(20):
            try:
                n = await frame.evaluate(ENTRY_REMOVE_JS)
                if not n:
                    return gone, 0
                await frame.evaluate(SEEN_JS)
                await frame.locator("[data-autopilot-del]").first.click(timeout=5000)
                # Oracle's x opens a small menu (Edit / Delete), and Delete may ask "Are you sure?" (Yes): each
                # step's buttons are new, so up to three rounds of "the new Delete/Yes button" are pressed.
                # Each wait ends as soon as the next button shows or the entry is gone (was a fixed 0.8s / 1.0s).
                got = await self._poll(frame, CLEAR_WAIT_JS, n, 1.0)
                for _step in range(3):
                    if got != "yes":
                        break
                    await frame.evaluate(SEEN_JS)
                    await frame.locator("[data-autopilot-yes]").first.click(timeout=5000)
                    got = await self._poll(frame, CLEAR_WAIT_JS, n, 1.2)
                left = await frame.evaluate(ENTRY_REMOVE_JS)
                if left >= n:
                    await self.page.keyboard.press("Escape")   # close a menu the x left open
                    await asyncio.sleep(0.4)
                    left = await frame.evaluate(ENTRY_REMOVE_JS)
            except PWError:
                break
            self.log["clicks"].append({"page": self.page_no, "purpose": "remove-old-entry", "text": ""})
            if left < n:
                gone += n - left
            else:
                stuck += 1
                if stuck >= 2:
                    await self._save_section_html(frame, "stuck")
                    return gone, left
        try:
            return gone, await frame.evaluate(ENTRY_REMOVE_JS)
        except PWError:
            return gone, 0

    async def _save_section_html(self, frame, tag="before"):
        """The marked section's HTML (scripts left out), for fixing remove/add steps on a real site."""
        try:
            html = await frame.evaluate("""() => { const b = document.querySelector("[data-autopilot-section]");
              if (!b) return ""; const c = b.cloneNode(true); c.querySelectorAll("script,style,svg").forEach((e) => e.remove());
              return c.outerHTML.slice(0, 60000); }""")
            if html:
                d = paths.LOCAL / "oracle_entry_forms"
                d.mkdir(parents=True, exist_ok=True)
                (d / f"section-{tag}.html").write_text(f"<!-- {frame.url} -->\n" + html, encoding="utf-8")
        except (PWError, OSError):
            pass

    async def _cancel_entry(self, frame):
        """Closes an entry form that would not save with its Cancel button, so no half-filled entry stays behind."""
        try:
            tagged = await frame.evaluate("""() => {
              const n = (x) => String(x || "").replace(/\\s+/g, " ").trim();
              document.querySelectorAll("[data-autopilot-cancel]").forEach((e) => e.removeAttribute("data-autopilot-cancel"));
              const b = [...document.querySelectorAll("button,[role=button]")].filter((e) => !e.hasAttribute("data-autopilot-seen") &&
                e.getBoundingClientRect().height > 1).find((e) => /^cancel$/i.test(n(e.innerText || e.getAttribute("aria-label"))));
              if (b) b.setAttribute("data-autopilot-cancel", "1");
              return !!b; }""")
            if not tagged:
                return False
            await frame.locator("[data-autopilot-cancel]").first.click(timeout=5000)
            await asyncio.sleep(0.8)
            if await frame.evaluate(CONFIRM_DEL_JS):
                await frame.locator("[data-autopilot-yes]").first.click(timeout=5000)
            return True
        except PWError:
            return False

    async def _add_entry(self, frame, kind, button_re, item):
        self._entry_opened = False
        row = await self._fill_entry(frame, kind, button_re, item)
        if row["status"] == "failed" and self._entry_opened and await self._cancel_entry(frame):
            row["note"] += ". I pressed Cancel so no half-filled entry is left: add this one yourself"
        return row

    async def _fill_entry(self, frame, kind, button_re, item):
        try:
            await self.page.keyboard.press("Escape")   # a menu left open would swallow the Add click
        except PWError:
            pass
        await frame.evaluate(SEEN_JS)
        add = frame.locator("[data-autopilot-add]").first
        try:
            label = re.sub(r"\s+", " ", await add.inner_text(timeout=3000)).strip()
            if not ADD_ENTRY.match(label):
                return {"value": "", "status": "failed", "required": True, "note": f"refused to click '{label}'"}
            await add.click(timeout=8000)
        except PWError as e:
            return {"value": "", "status": "failed", "required": True, "note": f"could not click Add: {str(e).splitlines()[0][:80]}"}
        self.log["clicks"].append({"page": self.page_no, "purpose": "add-entry", "text": label})
        self._entry_opened = True
        found = {"fields": []}
        for attempt in range(2):
            for _ in range(30):
                await asyncio.sleep(0.2)
                found = await frame.evaluate(NEW_FIELDS_JS)
                if found["fields"]:
                    break
            if found["fields"] or attempt:
                break
            # Oracle sometimes drops the first Add click while it redraws the cards (Tiffany, 2026-12-13): once more
            try:
                if ADD_ENTRY.match(re.sub(r"\s+", " ", await add.inner_text(timeout=2000)).strip()):
                    await add.click(timeout=8000)
            except PWError:
                break
        if not found["fields"]:
            # the form may have been open already (fields tagged as seen): its empty boxes inside the section
            await frame.evaluate("""() => { const b = document.querySelector("[data-autopilot-section]"); if (!b) return;
              b.querySelectorAll("input,select,textarea").forEach((e) => { if (!e.value) e.removeAttribute("data-autopilot-seen"); }); }""")
            found = await frame.evaluate(NEW_FIELDS_JS)
        self._save_entry_map(kind, found)
        if not found["fields"]:
            await self._save_section_html(frame, "no-fields")
            return {"value": "", "status": "failed", "required": True, "note": "Add opened no fields I could see"}
        done, missed, used, typed = [], [], set(), []
        values = self._entry_values(kind, item)
        buttons = found["buttons"]
        for _pass in range(3):
            picked = False   # a list choice can bring new fields (Oracle's State after Country)
            for f in found["fields"]:
                want = self._entry_value_for(kind, f, values)
                if want is None or (want == values.get("desc") and "desc" in used):
                    continue
                if want == values.get("desc"):
                    used.add("desc")   # Oracle draws a second, hidden-ish Responsibilities box: fill one
                ok = await self._set_entry_field(frame, f, want)
                picked = picked or (f["combo"] or f["tag"] == "select")
                (done if ok else missed).append(f["label"] or f["name"])
                if ok and not f["combo"] and f["tag"] in ("input", "textarea") and f["type"] in ("text", "", "textarea") \
                        and not re.fullmatch(r"\d{2}/\d{4}", str(want)):
                    try:   # remembered, to check nothing typed later spilled into it
                        await frame.locator(f'[data-autopilot-ef="{f["i"]}"]').first.evaluate(
                            "(e, n) => e.setAttribute('data-autopilot-tx', n)", str(len(typed)))
                        typed.append(str(want))
                    except PWError:
                        pass
            # fields that appear only after another is set (Oracle's State after Country)
            # (the old index tags go, so the next pass's tags point only at the new fields)
            await frame.evaluate("() => document.querySelectorAll('[data-autopilot-ef]').forEach(e => { e.setAttribute('data-autopilot-seen', '1'); e.setAttribute('data-autopilot-done', '1'); e.removeAttribute('data-autopilot-ef'); })")
            more = await self._poll(frame, "() => { const r = (" + NEW_FIELDS_JS + ")(); return r.fields.length ? r : null; }",
                                    None, 0.8 if picked else 0.15, 0.15) or await frame.evaluate(NEW_FIELDS_JS)
            buttons += [b for b in more["buttons"] if b["text"] not in {x["text"] for x in buttons}]
            if not more["fields"]:
                break
            found = {"fields": more["fields"], "buttons": buttons}
            self._save_entry_map(kind + "-more", more)
        for pattern, what in self._entry_pills(kind, values):
            try:
                got = await frame.evaluate(ENTRY_PILL_JS, pattern)
                if got and not got.startswith("on:"):
                    await frame.locator("[data-autopilot-epill]").first.click(timeout=5000)
                    await asyncio.sleep(0.4)
                if got:
                    done.append(what)
            except PWError:
                missed.append(what)
        missed = list(dict.fromkeys(missed))   # a field tried in several passes is named once
        school_miss = [m for m in missed if re.search(r"school|institution|university|college|establishment", m, re.I)]
        if kind == "education" and school_miss:
            return {"value": "", "status": "failed", "required": True,
                    "note": f"'{values.get('school')}' is not in this site's school list (no other campus was picked)"}
        for n, want in enumerate(typed):   # a box changed after it was filled (stray typing) is filled again
            box = frame.locator(f'[data-autopilot-tx="{n}"]').first
            try:
                if (await box.input_value()).strip() != want.strip():
                    await box.fill(want)
            except PWError:
                pass
        # Oracle's form saves with a second "ADD EXPERIENCE" button under it (new, unlike the one that opened it)
        save = next((b for b in buttons if SAVE_ENTRY.match(b["text"])), None) or \
            next((b for b in buttons if ADD_ENTRY.match(b["text"])), None)
        if not save:
            return {"value": "", "status": "failed", "required": True,
                    "note": f"filled {len(done)} field(s) but found no Save button. Save it yourself"}
        try:
            # tagged by its shown text, among the buttons the form brought (never the Add button that opened it)
            if not await frame.evaluate("""(t) => {
                const n = (x) => String(x || "").replace(/\\s+/g, " ").trim().toLowerCase();
                document.querySelectorAll("[data-autopilot-save]").forEach((e) => e.removeAttribute("data-autopilot-save"));
                const b = [...document.querySelectorAll("button,[role=button],input[type=button],input[type=submit]")]
                  .filter((e) => !e.hasAttribute("data-autopilot-seen") && e.getBoundingClientRect().height > 1)
                  .find((e) => n(e.innerText || e.value || e.getAttribute("aria-label")) === n(t));
                if (b) b.setAttribute("data-autopilot-save", "1");
                return !!b; }""", save["text"]):
                raise PWError(f"the '{save['text']}' button went away")
            await frame.locator("[data-autopilot-save]").first.click(timeout=8000)
        except PWError as e:
            return {"value": "", "status": "failed", "required": True, "note": f"could not click '{save['text']}': {str(e).splitlines()[0][:80]}"}
        try:
            still = not await self._poll(frame, "() => ![...document.querySelectorAll('[data-autopilot-done]')].some(e => e.isConnected && e.getBoundingClientRect().height > 1)",
                                         None, 3.0, 0.15)
        except PWError:
            still = False
        if still:
            return {"value": "", "status": "failed", "required": True,
                    "note": "the entry form did not close after Save (a field it needs is empty or wrong). Finish it yourself"
                            + (f"; could not fill: {', '.join(missed)[:120]}" if missed else "")}
        note = f"added: {len(done)} field(s) filled" + (f"; left for you: {', '.join(missed)[:120]}" if missed else "")
        return {"value": ", ".join(str(v) for v in list(values.values())[:2]), "status": "guessed" if missed else "filled",
                "required": False, "note": note}

    @staticmethod
    def _entry_values(kind, item):
        if kind == "experience":
            city, _, state = (item.get("location") or "").partition(",")
            return {"company": item["company"], "title": item["title"], "start": item["start"], "end": item.get("end") or "",
                    "current": bool(item.get("current")), "desc": item.get("desc") or "", "city": city.strip(),
                    "state": state.strip(), "country": "United States"}
        return {"school": item["school"], "degree": item["degree"], "major": item["major"],
                "gpa": str(item.get("gpa") or ""), "start": f"09/{item.get('collegeStartYear')}" if item.get("collegeStartYear") else "",
                "end": item.get("gradMonthYear") or "", "city": item.get("campus") or "", "state": "NJ", "country": "United States"}

    @staticmethod
    def _entry_pills(kind, v):
        """Choices an entry form draws as rows of buttons: [(pattern of the button to click, what it answers)]."""
        if kind != "education":
            return []
        out = []
        level = re.match(r"(bachelor|master|associate|doctor|ph\.?d)", str(v.get("degree") or ""), re.I)
        if level:
            out.append((r"\b" + level.group(1), "Degree"))
        end = re.fullmatch(r"(\d{2})/(\d{4})", str(v.get("end") or ""))
        if end:
            ahead = (int(end.group(2)), int(end.group(1))) >= (datetime.now().year, datetime.now().month)
            out.append((r"^(?:in progress|ongoing|currently (?:enrolled|attending)|pursuing)$" if ahead else
                        r"^(?:completed|graduated|obtained|validated)$", "Status"))
        return out

    @staticmethod
    def _entry_value_for(kind, f, v):
        """Which profile value goes in this field of the entry form, or None to leave it alone."""
        lab = (f["label"] + " " + f["name"]).lower()
        if f["type"] == "checkbox":
            return ("check" if v.get("current") else None) if re.search(r"current|present|still (?:work|employed)", lab) else None
        if f["type"] == "radio":
            return None
        # place fields first: Oracle calls them "Employer Country", "Employer City", "Employer State or Province"
        rules = [(r"high school|secondary", None), (r"country", "country"), (r"\bstate\b|province|region", "state"),
                 (r"\bcity\b|\btown\b", "city")]
        if kind == "experience":
            rules += [(r"employer|company|organi[sz]ation|business name", "company"),
                      (r"job title|position title|\btitle\b|\bposition\b|\brole\b", "title"),
                      (r"start|from\b|begin", "start"), (r"\bend\b|end date|to date|\bto\b|until", "end"),
                      (r"responsibilit|duties|description|summary|accomplish|achievement", "desc")]
        else:
            rules += [(r"major|field of study|area of study|concentration|discipline|program", "major"),
                      (r"degree|qualification|level of education|education level", "degree"),
                      (r"school|institution|university|college", "school"), (r"\bgpa\b|grade point|average", "gpa"),
                      (r"start|from\b|begin|attended from", "start"),
                      (r"\bend\b|graduat|completion|to date|\bto\b|expected", "end")]
        for pat, key in rules:
            if re.search(pat, lab):
                if key is None:
                    return None
                val = v.get(key)
                if key in ("start", "end") and v.get("current") and key == "end":
                    return None
                return val if val else None
        return None

    async def _set_entry_field(self, frame, f, want):
        loc = frame.locator(f'[data-autopilot-ef="{f["i"]}"]').first
        lab = (f["label"] + " " + f["name"]).lower()
        extra = []
        m = re.fullmatch(r"(\d{2})/(\d{4})", str(want))
        if m and re.search(r"\bmonth\b", lab):        # Oracle splits a date into Month and Year lists
            want, extra = MONTHS[int(m.group(1)) - 1], [MONTHS[int(m.group(1)) - 1][:3], m.group(1)]
        elif m and re.search(r"\byear\b", lab):
            want = m.group(2)
        elif str(want).upper() in US_STATES and re.search(r"state|province", lab):
            want, extra = US_STATES[str(want).upper()], [str(want).upper()]
        try:
            if want == "check":
                if not await loc.is_checked():
                    await loc.click()
                return True
            if re.fullmatch(r"\d{2}/\d{4}", str(want)) and (f["type"] in ("date", "month", "text", "") or f["tag"] == "select"):
                mm, yyyy = str(want).split("/")
                if f["type"] == "date":
                    await loc.fill(f"{yyyy}-{mm}-01")
                    return True
                if f["type"] == "month":
                    await loc.fill(f"{yyyy}-{mm}")
                    return True
                if f["tag"] == "select":
                    return await self._select_like(loc, f, [want, f"{mm}/{yyyy}", yyyy])
                ph = (f["placeholder"] or "").lower()
                text = (f"{mm}/01/{yyyy[2:]}" if "yyyy" not in ph else f"{mm}/01/{yyyy}") if "d" in ph else f"{mm}/{yyyy}"
                await loc.fill(text)
                await loc.press("Tab")
                return True
            # a list may say "Bachelor's Degree" for the profile's "Bachelor of Science"
            wants = [str(want)] + extra + (["Bachelor"] if str(want).lower().startswith("bachelor") else [])
            # The user's major is exactly "Finance": only that option, never "Applied Finance" or another
            # look-alike. No such option: the field is left alone for the user.
            exact = bool(re.search(MAJOR_LABEL, lab))
            if re.search(r"country", lab) and str(want).strip().lower() == "united states":
                # exact names only: never "United States Minor Outlying Islands"
                exact, wants = True, ["United States", "United States of America", "USA"]
            degree = bool(re.search(r"degree|qualification|level of education|education level", lab)) and not exact
            if degree and str(want).lower().startswith("bachelor"):
                # the Bachelor's level option, never "Post-Bachelor's Degree" (Howmet, 2026-12-13)
                wants = list(dict.fromkeys([str(want), "Bachelor's Degree", "Bachelors Degree", "Bachelor's", "Bachelor"]))
            if f["tag"] == "select":
                return await self._select_like(loc, f, wants, exact)
            if f["combo"] and not re.search(r"school|institution|university|college|establishment", lab):
                # Oracle JET lists (oj-select-single: Degree, Major, Country...) ignore made-up typing; the engine
                # picks from the list's own data. None: not a JET list, so the steps below.
                got = await loc.evaluate("(el, a) => window.__autopilotAutofill && window.__autopilotAutofill.jetChoose ? "
                                         "window.__autopilotAutofill.jetChoose(el, a[0], a[1]) : null",
                                         [wants, "exact" if exact else "loose"])
                if got is not None:
                    return bool(got)
            if f["combo"] and re.search(r"school|institution|university|college|establishment", lab):
                # A school list that searches as you type (Oracle's Educational Institution answers real key
                # presses only): the full name, then its first word, one key at a time into this box (each press
                # focuses it, so nothing lands in another field), and the suggestion sharing the most words.
                # Only a suggestion holding every distinctive word counts ("Northfield ... Eastport", never the
                # Westport campus); a long list may hide the campus under "Northfield", so the campus is searched too.
                parts = [w for w in re.split(r"[^A-Za-z0-9]+", str(want)) if w]
                first = next((w for w in parts if len(w) > 3), str(want))
                campus = re.split(r"\s*[-–—,]\s*", str(want), maxsplit=1)[1:] or [""]
                for query in dict.fromkeys(q for q in [str(want)[:40], f"{first} {campus[0]}".strip(), campus[0], first] if q):
                    await loc.fill("")
                    for ch in query:
                        await loc.press("Space" if ch == " " else ch)
                    if await self._poll(frame, BEST_OPTION_JS, [str(want), 1], 1.5, 0.15):
                        await frame.locator("[data-autopilot-opt]").first.click()
                        await asyncio.sleep(0.3)
                        return True
                await loc.fill("")                # no leftover "Rutg": the entry is cancelled instead
                await loc.press("Escape")
                return False
            if f["combo"] and await loc.evaluate("e => e.classList.contains('cx-select-input') && !!e.id"):
                # Oracle's own list box (cx-select): its rows sit in #<id>-listbox; set the text at once (no key
                # presses, see below), take the row that fits, read the box back. ~1 s instead of 4-30 s a field.
                got = await self._cx_pick(frame, loc, wants, exact)
                if got is not None:
                    return got
            if f["combo"]:
                # No key presses here: Oracle picks a month after "Sep" and moves focus to another box, and the
                # rest of the typing ("tember") landed in Employer Name. Pick from the open list, else set the text.
                # A second, slower try: lists that load their options late (Tiffany, 2026-12-13: Start Date Year,
                # End Date Month and Employer Country were left empty in one run and filled in the next).
                for open_wait, typed_wait in ((0.6, 1.2), (1.5, 3.0)):
                    for w in wants:
                        await self._click_or_focus(loc)
                        if not await self._poll(frame, LOOSE_OPTION_JS, [w, True], open_wait) and await loc.is_editable():
                            await loc.fill(w[:40])
                            if not await self._poll(frame, LOOSE_OPTION_JS, [w, exact], typed_wait):
                                continue
                        elif not await frame.locator("[data-autopilot-opt]").count():
                            continue
                        await frame.locator("[data-autopilot-opt]").first.click()
                        return True
                    if typed_wait < 3:                 # before the slower try: close the list, clear the typing
                        await loc.press("Escape")
                        if await loc.is_editable():
                            await loc.fill("")
                await loc.press("Escape")
                if exact:                          # never leave typed "Finance" matching nothing, or another major
                    val = (await loc.input_value() or "").strip()
                    ok = val.lower() in [str(w).lower() for w in wants]
                    if val and not ok:
                        await loc.fill("")
                    return ok
                return bool(await loc.input_value())
            await loc.fill(str(want))
            return True
        except PWError:
            return False

    @staticmethod
    async def _select_like(loc, f, wants, exact=False):
        opts = f["options"]
        low = [o.strip().lower() for o in opts]
        for w in wants:
            w = str(w).strip().lower()
            for i, o in enumerate(low):
                if o == w or (not exact and len(w) > 3 and (o.startswith(w) or w in o)):
                    await loc.select_option(label=opts[i])
                    return True
        return False

    def _save_entry_map(self, kind, found):
        """The labels and kinds of the fields Oracle's Add form showed (no values), so a fix after a live run is quick."""
        try:
            d = paths.LOCAL / "oracle_entry_forms"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{kind}.json").write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                                                         "url": self.page.url.split("?")[0], **found}, indent=1), encoding="utf-8")
        except OSError:
            pass

    async def _pill_questions(self, state):
        """Yes/No questions drawn as buttons (Oracle). The engine's rules and saved answers first, then Claude, as for
        any other question; the pick is a real click. Unanswered required ones come back unmatched, so the run pauses
        on them instead of reporting the final page."""
        rows = []
        for v in state["views"]:
            frame = v["frame"]
            try:
                groups = await frame.evaluate(PILL_JS)
            except PWError:
                continue
            todo = []
            where = host_of(frame.url) + urlparse(frame.url).path
            for g in groups:
                earlier = self._pills_done.get((where, g["question"]))
                chosen = g["selected"] or earlier or ""
                # an unanswered Yes/No question always stops the run (never "final page" with it blank) unless it
                # says it is optional
                needed = g["required"] or not re.search(r"\boptional\b", g["question"], re.I)
                row = {"label": g["question"][:300], "rule": "yes/no buttons", "value": chosen, "required": needed,
                       "frame": host_of(frame.url), "status": "kept" if chosen else "unmatched",
                       "note": "already chosen" if g["selected"] else "chosen earlier in this run" if earlier else ""}
                rows.append(row)
                if not g["selected"]:
                    todo.append((g, row))
            if not todo:
                continue
            ask = []
            try:
                if not await frame.evaluate("() => !!window.__autopilotAutofill"):
                    # a page of only buttons: the engine was not put in (it looks for fields), but its rules are needed
                    await frame.evaluate(self._inject_src)
                    await frame.evaluate("b => window.__autopilotAutofill.setSaved(b)", self.store.engine_bank())
            except PWError:
                pass
            for g, row in todo:
                try:
                    got = await frame.evaluate("([g, q, o]) => window.__autopilotAutofill && window.__autopilotAutofill.pillAnswer(g, q, o)",
                                               [str(g["n"]), g["question"], g["options"]])
                except PWError:
                    got = None
                if got and got.get("answer"):
                    row.update(value=got["answer"], status=got.get("status") or "filled", note=f'rule: {got.get("rule")}')
                else:
                    ask.append((g, row))
            if ask:
                batch = {"job": self.log.get("job") or {}, "questions": [
                    {"key": f"pill-{g['n']}", "question": g["question"], "kind": "choice", "options": g["options"],
                     "required": g["required"], "maxLength": None} for g, _ in ask]}
                self.filling, self._fill_frame = True, frame   # the same path the engine's own Claude questions take
                try:
                    res = await self._on_ask_claude({"frame": frame}, batch)
                finally:
                    self.filling, self._fill_frame = False, None
                answers = {a.get("key"): a for a in (res or {}).get("answers", []) if isinstance(a, dict)}
                for g, row in ask:
                    a = answers.get(f"pill-{g['n']}") or {}
                    pick = next((o for o in g["options"] if a.get("answer") and o.strip().lower() == str(a["answer"]).strip().lower()), None)
                    if pick:
                        row.update(value=pick, status="guessed", note=a.get("reason") or "answered by Claude")
                    else:
                        row.update(note=a.get("reason") or "no rule or saved answer covers this question")
            for g, row in todo:
                if row["status"] == "unmatched":
                    continue
                i = g["options"].index(row["value"])
                try:
                    await frame.locator(f'[data-autopilot-pill="{g["n"]}-{i}"]').first.click()
                    await asyncio.sleep(0.3)
                    # never clicked twice: a second click on a pill can switch it off again
                    self._pills_done[(where, g["question"])] = row["value"]
                except PWError as e:
                    row.update(status="failed", note=f"could not click '{row['value']}': {str(e).splitlines()[0][:80]}")
        return rows

    async def _resume_by_picker(self, state, rows):
        """A resume box the engine could not attach to (no file input until "Upload Resume" is clicked): click that
        button and give the file picker the resume. Only when the page shows no resume of the user's yet."""
        if any(r.get("rule") == "resume upload" and r.get("status") == "filled" for r in rows):
            return
        path = self.resume_upload or self.tailored_resume or profile_loader.resume_path(self.profile)
        if not path or not Path(path).exists():
            return
        text = state["text"]
        # What an earlier try left is started over, so an old resume (the PDF, or any other file)
        # is removed and this run's .docx goes up in its place.
        for v in state["views"]:
            frame = v["frame"]
            here = host_of(frame.url) + "|" + urlparse(frame.url).path
            try:
                old = await frame.evaluate(RESUME_REMOVE_JS)
                if not old or old.lower() == Path(path).name.lower() or here in self.resume_sent:
                    continue
                await frame.locator("[data-autopilot-rmres]").first.click(timeout=5000)
                await asyncio.sleep(1.2)
                await frame.evaluate(SEEN_JS)
                if await frame.evaluate(CONFIRM_DEL_JS):
                    await frame.locator("[data-autopilot-yes]").first.click(timeout=5000)
                    await asyncio.sleep(1.0)
                self.log["clicks"].append({"page": self.page_no, "purpose": "remove-old-resume", "text": old})
                self.note(f"Removed {old}, left from an earlier try, to upload {Path(path).name} instead.")
                text = await frame.evaluate("() => document.body ? document.body.innerText : ''")
                for r in rows:
                    if r.get("rule") == "resume upload" and r.get("status") == "kept":
                        r.update(status="blank", note="old resume removed")
            except PWError:
                continue
        if not RESUME_ZONE.search(text) or ATTACHED_RESUME.search(text):
            return
        for v in state["views"]:
            frame = v["frame"]
            try:
                if not await frame.evaluate(RESUME_PICK_JS, RESUME_PICK.pattern):
                    continue
                pick = frame.locator("[data-autopilot-pick]").first
                label = re.sub(r"\s+", " ", (await pick.inner_text()) or "").strip()
                if not RESUME_PICK.match(label):
                    continue
                self.step("Attaching the resume through the page's upload button")
                async with self.page.expect_file_chooser(timeout=6000) as chooser:
                    await pick.click()
                await (await chooser.value).set_files(str(path))
            except (PWError, PWTimeout):
                continue
            now = ""
            for _ in range(16):
                await asyncio.sleep(0.5)
                try:
                    now = await frame.evaluate("() => document.body ? document.body.innerText : ''")
                except PWError:
                    break
                if ATTACHED_RESUME.search(now):
                    break
            ok = ATTACHED_RESUME.search(now) is not None
            self.resume_sent.add(host_of(frame.url) + "|" + urlparse(frame.url).path)
            self.log["clicks"].append({"page": self.page_no, "purpose": "resume-pick", "text": label})
            row = next((r for r in rows if r.get("rule") == "resume upload"), None)
            note = "attached through the page's upload button" + ("" if ok else ". The page does not show it yet: check it")
            new = {"label": "Resume", "rule": "resume upload", "value": Path(path).name,
                   "status": "filled" if ok else "guessed", "required": True, "note": note, "frame": host_of(frame.url)}
            if row:
                row.update({k: new[k] for k in ("value", "status", "note")})
            else:
                rows.append(new)
            self.note(("Attached " if ok else "Sent ") + f"{Path(path).name} with the page's '{label}' button"
                      + ("." if ok else ", but the page does not show it yet. Check it."))
            return

    async def _type_code(self, frame, code) -> bool:
        """Type the code like a person: one key per box (sites move focus box to box), or the whole code into one
        box. Falls back to setting the values when keys did not land."""
        boxes = frame.locator("[data-autopilot-code]")
        n = await boxes.count()
        if not n:
            return False
        read = "els => els.map(e => e.value).join('')"
        try:
            if n == 1:
                await boxes.first.click()
                await boxes.first.fill("")
                await boxes.first.press_sequentially(code, delay=60)
            else:
                for i, ch in enumerate(code[:n]):
                    box = frame.locator(f'[data-autopilot-code="{i}"]').first
                    await box.click()
                    await box.press(ch)
                    await asyncio.sleep(0.05)
            if await boxes.evaluate_all(read) == code:
                return True
            if n == 1:
                await boxes.first.fill(code)
            else:
                for i, ch in enumerate(code[:n]):
                    await frame.locator(f'[data-autopilot-code="{i}"]').first.fill(ch)
            return await boxes.evaluate_all(read) == code
        except PWError:
            return False

    def _employer_words(self):
        """Squashed words that name this employer (company, site): a code email that contains one is theirs."""
        generic = {"inc", "llc", "ltd", "corp", "corporation", "company", "co", "the", "group", "holdings", "plc",
                   "www", "careers", "career", "jobs", "job", "apply", "com", "org", "net", "recruiting", "talent",
                   "hcmui", "candidateexperience", "fa", "us2", "ocs", "oraclecloud", "local", "localhost"}
        words = set()
        job = self.log.get("job") if isinstance(self.log.get("job"), dict) else {}
        parts = [w for w in re.findall(r"[a-z0-9]+", str(job.get("company") or "").lower()) if w not in generic]
        if parts:
            words.update({"".join(parts[:2]), "".join(parts)})
        for label in host_of(self.page.url).split("."):
            if len(label) >= 4 and label not in generic and not label.isdigit():
                words.add(label)
        site = ".".join(host_of(self.page.url).split(".")[-2:])
        if site.count(".") == 1:
            words.add("domain:" + site)   # a code email sent from the site's own domain (ADP)
        return sorted(w for w in words if len(w) >= 4)

    def _gmail(self):
        """The mailbox for verification and reset emails (IMAP app password, else the Gmail API token), or None."""
        try:
            return mailbox.open_mailbox(profile_loader._text(self.profile["account_email"]))
        except Exception:
            return None

    @staticmethod
    def _mail_rules(host, url=""):
        """Which email links belong to this employer, and whose codes to trust. Workday and iCIMS host every employer
        on one domain, so a link must point at this employer's own tenant (an email from another employer never
        matches). Workday sends links, not codes, so no Workday code is trusted."""
        if host.endswith(".myworkdaysite.com"):
            # wd3.myworkdaysite.com/recruiting/<tenant>/...: the tenant is in the path
            m = re.match(r"/recruiting/([^/]+)", urlparse(url).path)
            return ((f"{host}/recruiting/{m.group(1)}",) if m else (f"{host}/__no_tenant__",)), None
        if host.endswith(".myworkdayjobs.com"):
            return ("." + host,), None
        if host.endswith(".icims.com"):
            return ("." + host,), re.compile(r"icims", re.I)
        parts = host.split(".")
        base = "." + ".".join(parts[-2:]) if len(parts) >= 2 else host
        return (base,), re.compile(re.escape(parts[-2]) if len(parts) >= 2 else r"$^", re.I)

    # ---------- the whole run ----------
    async def run(self, url, dry=False):
        self.stopped = False
        self.stop_event.clear()
        self.parked = False
        self._new_pages = []
        self.page_no = 0
        self.claude_error = ""
        self.declined = {}
        self.posting_text = ""
        self.posting_pay = ""
        self.reset_tried = set()
        self.signin_gen = 0       # bumped when a new password is tried, so its sign-in chooser may be opened again
        self._engine_frames = {}
        self.pending_pw = {}  # site -> a password to try once; saved only after it signs in
        self.resume_sent = set()  # "host/path" of pages that got the resume in this run
        self._run_started = time.time()
        self._codes_used = set()  # one-time codes from Gmail already typed in this run
        self._pills_done = {}     # (page, question) -> the Yes/No button clicked in this run
        self._entries_done = set()  # (page, experience|education, name) already added (or tried) in this run
        self._entries_cleared = set()  # (page, experience|education) whose old entries were removed in this run
        self._linkedin = {"job": "", "elsewhere": False}   # the LinkedIn job this run came from; Indeed already asked
        self.tailored_resume = None
        self.resume_upload = None
        self._resume_picked = False
        claude_cli.GRAD_SWAP = []
        claude_cli.RESUME_TEXT = None
        started = datetime.now()
        self.log = {"url": url, "started": started.isoformat(timespec="seconds"), "dry_run": dry, "ats": ats_of(url),
                    "pages": [], "ai_answers": [], "pauses": [], "clicks": [], "outcome": "", "job": None}
        outcome = "stopped"
        try:
            self.profile = profile_loader.load()
            self.store.load()
            self._probe_src = (JS / "probe.js").read_text(encoding="utf-8")
            self._fill_js = paths.ACCOUNT_FILL_JS.read_text(encoding="utf-8")
            self._inject_src = ";\n".join([
                profile_loader.engine_profile_js(self.profile),
                paths.ENGINE_JS.read_text(encoding="utf-8"),
                (JS / "glue.js").read_text(encoding="utf-8"),
            ]) + "\n;true"
            for w in self.store.warnings:
                self.note(w)
            self.step("Opening the browser")
            await self.ensure_browser()
            self._new_pages = []
            blank = [p for p in self.context.pages if p.url in ("about:blank", "chrome://newtab/")]
            self.page = blank[0] if blank else await self.context.new_page()
            await self.page.bring_to_front()
            self.step("Opening the link")
            target = unwrap_url(url)
            if re.fullmatch(r"https://www\.linkedin\.com/jobs/view/\d+/", target):
                # LinkedIn shows signed-out visitors a sign-in wall; its page code still names the company's own
                # application page, so open that instead (Easy Apply jobs have none and stay on LinkedIn)
                from . import job_search
                direct = await asyncio.to_thread(job_search.linkedin_apply_link, target)
                if not direct:
                    # signed out, LinkedIn shows neither the company link nor (often) the job: try Indeed first
                    self._linkedin["job"] = target
                    if not await self._linkedin_signed_in():
                        try:
                            facts = await asyncio.to_thread(job_search.linkedin_job_facts, target)
                        except Exception:
                            facts = {}
                        self._linkedin["elsewhere"] = bool(facts.get("title") and facts.get("company"))
                        direct = await self._indeed_link(facts)
                        if direct:
                            await asyncio.to_thread(job_search.remember_descriptions, {}, {target.rstrip("/"): direct})
                            self.note("LinkedIn hides the company link when signed out, so I found the same job on Indeed.")
                target = direct or target
            if target != url:
                self.log["opened"] = target
                if host_of(target) != host_of(url):
                    self.note(f"Skipping LinkedIn's redirect and opening the employer page: {host_of(target)}")
                self.log["ats"] = self.log["ats"] or ats_of(target)
            if self.tailor:
                try:
                    self.tailored_resume = self.tailor.approved_pdf(url, target)
                except Exception:
                    self.tailored_resume = None
                if self.tailored_resume:
                    self.note(f"Using the resume you approved for this posting (uploaded as {resume_docx.NAME}).")
                    self._apply_tailored_grad(url, target)
                if not dry:
                    try:
                        self.tailor.record_use(url, target)
                    except Exception:
                        pass
            if not dry:
                try:
                    self.resume_upload = await asyncio.to_thread(self._word_resume)
                except Exception as e:
                    self.resume_upload = None
                    self.note(f"Could not make the Word resume ({e}). Uploading the PDF instead.")
                self._preflight(target)
            try:
                await self.page.goto(target, wait_until="domcontentloaded", timeout=60000)
            except PWTimeout:
                self.note("The page is slow to load; continuing anyway.")
            outcome = await self._loop(dry)
        except Parked as e:
            outcome = "parked"
            self.emit({"type": "parked", "text": str(e),
                       "url": self.page.url if self.page is not None else url})
        except Stopped:
            outcome = "stopped"
            self.emit({"type": "stopped", "text": "Stopped. The browser is still open."})
        except profile_loader.ProfileError as e:
            outcome = "profile error"
            self.emit({"type": "error", "text": str(e)})
        except answers_mod.AnswersError as e:
            outcome = "answers file error"
            self.emit({"type": "error", "text": str(e)})
        except PWError as e:
            outcome = "browser error"
            msg = str(e).splitlines()[0][:200]
            if "closed" in msg.lower():
                msg = "The browser window was closed. Press the button again to start over."
                self.context = None
            self.emit({"type": "error", "text": msg})
        except Exception as e:  # never crash the window
            outcome = "error"
            self.emit({"type": "error", "text": f"Something unexpected went wrong: {e}. The browser is still open."})
        finally:
            if self.page is not None:
                for key in {url, self.log.get("opened") or url}:
                    self.run_pages[key] = self.page
            self.log["outcome"] = outcome
            self.log["finished"] = datetime.now().isoformat(timespec="seconds")
            self._save_log(started)
        return outcome

    async def _loop(self, dry):
        last_sig, account_tries, cookie_done, skip_missing, empty_waits = None, 0, set(), None, 0
        linkedin = self._linkedin
        apply_clicks = {}   # (page URL, button text) -> times clicked, so the same Apply is never clicked in a loop
        for _ in range(MAX_PAGES * 3):
            if self.stopped:
                raise Stopped()
            await self.settle()
            state = await self.probe()
            self.check_stop()
            if not state:
                await self.wait_for_user("I cannot read this page. Move it along yourself, then press Continue.")
                continue

            # optional cookies: decline (the privacy-preserving choice), once per site
            hit = self.find(state, COOKIE_DECLINE, header_ok=True)
            if hit and host_of(self.page.url) not in cookie_done:
                cookie_done.add(host_of(self.page.url))
                try:
                    await self.safe_click(hit[0], hit[1]["id"], "cookies")
                    await asyncio.sleep(0.8)
                    continue
                except (PWError, RuntimeError):
                    pass

            if state["captcha"] or BOT_CHECK.search(state["text"][:3000]):
                await self.wait_for_user("A CAPTCHA or 'are you human' check is showing. Solve it in the browser, then press Continue.", "captcha")
                continue

            # LinkedIn (before the account step: its own sign-in page is the user's to use, never the app's)
            if host_of(self.page.url).endswith("linkedin.com") and state["fields"] < 3:
                if await self._linkedin_step(linkedin):
                    continue

            view, kind = self._account_view(state)
            if view and (host_of(self.page.url).endswith("linkedin.com") or host_of(self.page.url) in SOCIAL_SIGNIN):
                await self._linkedin_signin_wait()      # LinkedIn's sign-in is always the user's, never a saved password
                continue
            if view:
                if dry:
                    await self.wait_for_user("Dry run: this is a sign-in / create-account page. Dry runs never sign in "
                                             "or create accounts. Sign in yourself, then press Continue.")
                    continue
                account_tries += 1
                if account_tries > 3:
                    account_tries = 0
                    await self.wait_for_user("I tried the account step 3 times and it is still showing. Finish signing in "
                                             "or creating the account yourself, then press Continue.")
                    continue
                if await self.do_account(view, kind) != "not-account":
                    continue
                account_tries -= 1

            if state["fields"] == 0 and VERIFY_TEXT.search(state["text"][:3000]):
                if dry:
                    await self.wait_for_user("Dry run: the site is asking for email verification. Do it yourself, then press Continue.")
                else:
                    await self.verify_email(time.time() - 600, created=False)
                continue

            if state["fields"] < 3:
                hit = self.find(state, APPLY_MANUALLY) or self._find_apply(state)
                verdict = apply_click_verdict(state, hit[1], self.page_no) if hit else None
                if verdict == "ask":
                    await self.wait_for_user(f"I see an '{hit[1]['text']}' button but cannot tell whether it opens the "
                                             "application or sends it, so I did not click it. If this is the job posting, "
                                             "click it yourself, then press Continue.")
                    continue
                if verdict == "final":
                    hit = None  # handled below as an application page, which stops before any final button
                if hit:
                    key = (self.page.url.split("#")[0], hit[1]["text"].strip().lower())
                    apply_clicks[key] = apply_clicks.get(key, 0) + 1
                    if apply_clicks[key] > 2:
                        apply_clicks.clear()
                        await self.wait_for_user(f"I clicked '{hit[1]['text']}' twice and the page did not move on. "
                                                 "Open the application form yourself (on Workday: Apply, then Apply "
                                                 "Manually), then press Continue.")
                        continue
                    self.posting_text = self.posting_text or state["text"][:4000]
                    self.posting_pay = self.posting_pay or state["text"]
                    self.step("Clicking Apply on the job posting")
                    before = len(self._new_pages)
                    try:
                        await self.safe_click(hit[0], hit[1]["id"], "apply")
                    except (PWError, RuntimeError) as e:
                        await self.wait_for_user(f"I could not click Apply ({str(e).splitlines()[0][:100]}). "
                                                 "Something may be covering it. Click it yourself, then press Continue.")
                        continue
                    await self.switch_to_new_tab(before)
                    continue
                chooser = self.find(state, EMAIL_SIGNIN)
                if chooser and not state["passwords"]:
                    # a new password (the .env one, or a reset) is a new try: its own two clicks (NVIDIA, 2026-12-13)
                    key = (self.page.url.split("#")[0], "email sign-in", self.signin_gen)
                    apply_clicks[key] = apply_clicks.get(key, 0) + 1
                    if apply_clicks[key] <= 2:
                        self.step("Opening the email sign-in on this page")
                        try:
                            await self.safe_click(chooser[0], chooser[1]["id"], "account-link")
                            await asyncio.sleep(1.5)
                            continue
                        except (PWError, RuntimeError):
                            pass
                    apply_clicks.pop(key, None)
                    await self.wait_for_user("This is the site's sign-in step. Click 'Sign in with email' and sign in, or "
                                             "create an account, in the browser. Then press Continue.")
                    continue
                if state["loading"]:
                    await asyncio.sleep(2)
                    continue
                if not state["fields"] and not self.find(state, NEXT) and not self.find(state, SUBMIT):
                    # embedded forms (Greenhouse, Lever iframes) often load a few seconds after the page
                    if empty_waits < 4:
                        empty_waits += 1
                        await asyncio.sleep(2)
                        continue
                    empty_waits = 0
                    if JOB_CLOSED.search(state["text"][:4000]):
                        # JPMorgan's Oracle page, 2026-12-13: a LinkedIn listing for a posting already taken down
                        self.emit({"type": "done", "dry": False, "closed": True, "log": self.log,
                                   "text": "The site says this job is no longer available. Nothing was filled or sent."})
                        return "job closed"
                    if ALREADY_APPLIED.search(state["text"][:4000]):
                        # Oracle (Howmet, 2026-12-13) shows this after sign-in for a job sent before: nothing to fill
                        self.emit({"type": "done", "dry": False, "already": True, "log": self.log,
                                   "text": "The site says you already applied for this job. Nothing was filled or sent."})
                        return "already applied"
                    if SIGNIN_STEP_TEXT.search(state["text"][:4000]):
                        await self.wait_for_user("This is the site's sign-in step. Sign in or create an account in the "
                                                 "browser (with your email, not Apple, Google or LinkedIn), then press Continue.")
                    else:
                        await self.wait_for_user("I do not see an application form or an Apply button here. Open the "
                                                 "application form in this tab, then press Continue.")
                    continue

            # ----- an application page -----
            cues = {m.group(0).lower() for m in POSTING_TEXT.finditer(state["text"][:12000])} if self.page_no == 0 else ()
            if not self.posting_text and len(cues) >= 2:
                # opened straight on the form (Greenhouse, Lever, Ashby show the posting above it): use that text
                # for Claude's answers and the pay rule, as a posting read before Apply would be
                self.posting_text = state["text"][:4000]
                self.posting_pay = self.posting_pay or state["text"]
            if state["sig"] != last_sig:
                self.page_no += 1
            last_sig = state["sig"]
            if not dry and not self._resume_picked:
                await self._pick_resume()
            self.step(f"{'Previewing' if dry else 'Filling'} page {self.page_no}")
            entry_rows = [] if dry else await self.stoppable(self._oracle_entries(state))
            await self._new_boxes(mark=True)
            rows = await self.stoppable(self.fill(dry)) + entry_rows
            if not dry and any(r.get("rule") in GEO_RULES and r.get("status") in ("unmatched", "failed") for r in rows):
                # Oracle narrows the City and ZIP lists by the County below them, so they can only be chosen once
                # County is right: one more pass over the page (filled fields are kept, not filled twice).
                self.step(f"Filling page {self.page_no} again: town, county and ZIP lists depend on each other")
                again = {(r.get("frame"), r.get("label")): r for r in await self.stoppable(self.fill(dry))}
                rows = [again.get((r.get("frame"), r.get("label")), r) if r.get("status") in ("unmatched", "failed") else r
                        for r in rows]
            if not dry and await self._new_boxes():
                # a choice can open new boxes (Dayforce, 2026-12-13: State/Province after Country): one more pass
                rows = await self.stoppable(self._fill_again(rows, dry))
            if not self.log.get("job"):
                try:
                    self.log["job"] = await self.page.main_frame.evaluate(
                        "() => window.__autopilotAutofill && window.__autopilotAutofill.currentJob ? window.__autopilotAutofill.currentJob() : null")
                except PWError:
                    pass
            code_done = False
            if not dry:
                rows += await self.stoppable(self._pill_questions(state))
                for _ in range(3):
                    if not await self.stoppable(self._retry_real_clicks(rows)):
                        break
                    # a choice made with real clicks can bring new fields (Tiffany, 2026-12-13: the Address lines,
                    # ZIP, City, State and County appear only once Country is set): one more pass for those
                    await asyncio.sleep(1)
                    rows = await self.stoppable(self._fill_again(rows, dry))
                    if any(r.get("rule") in GEO_RULES and r.get("status") in ("unmatched", "failed") for r in rows):
                        rows = await self.stoppable(self._fill_again(rows, dry))
                await self.stoppable(self._resume_by_picker(state, rows))
                await self.stoppable(self._confirm_uploads(rows))
                open_rows = [r for r in rows if r.get("status") in ("unmatched", "failed")]
                code_rows = [r for r in open_rows if CODE_LABEL.search(r.get("label") or "")]
                # a page whose only box the engine could not see (inside a web component) asks for a code too
                if code_rows or ((open_rows or not rows) and CODE_PAGE.search(state["text"][:3000])):
                    code_done = await self._code_from_gmail(state)
                    if code_done:
                        for r in code_rows or open_rows:
                            r.update(status="filled", value="code from Gmail", note="one-time code from Gmail")
            self.check_stop()
            heading = (state["main"]["headings"] or [state["main"]["title"]])[0][:120]
            self.log["pages"].append({"n": self.page_no, "url": self.page.url, "heading": heading, "rows": rows})
            self.emit({"type": "page", "n": self.page_no, "heading": heading, "rows": rows,
                       "review": [r for r in rows if r.get("status") == "guessed" and self.store.needs_review(r.get("value", ""))]})
            if dry:
                self.emit({"type": "done", "dry": True, "text": "Dry run finished. Nothing was filled, sent or clicked "
                           "(except Apply on a posting). The browser shows this page with colored outlines.",
                           "log": self.log})
                return "dry run"
            if code_done:
                continue   # the code page moves on by itself or after Verify: look at the page afresh

            missing = [r for r in rows if r.get("required") and r.get("status") in ("unmatched", "failed")]
            if self.claude_error and missing:
                self.note(f"Claude was not available: {self.claude_error}")
            if missing and skip_missing == state["sig"]:
                self.note(f"Going on with {len(missing)} required field(s) the fill could not confirm, as you chose Continue.")
            elif missing:
                skip_missing = state["sig"]
                self._log_unknown(missing)
                names = "; ".join(r["label"][:70] or "(unnamed field)" for r in missing[:6])
                more = f" and {len(missing) - 6} more" if len(missing) > 6 else ""
                if any("window on the page covers" in (r.get("note") or "") for r in missing):
                    # Dayforce's SMS consent window: answering it is the user's; the lists are filled after
                    await self.wait_for_user("A window on the page (like an SMS consent) covers the form. Answer it in the "
                                             f"browser, then press Continue: I then fill {names}.")
                    last_sig = None
                    self.page_no -= 1
                    continue
                await self.wait_for_user(f"Page {self.page_no} has {len(missing)} required question"
                                         f"{'s' if len(missing) != 1 else ''} I could not answer: {names}{more}. "
                                         "Fill them in the browser, then press Continue.")
                last_sig = None  # re-check this page (fields the user filled are kept, not overwritten)
                self.page_no -= 1
                continue

            state = await self.probe() or state  # buttons can change after filling
            if self.find(state, SUBMIT):
                self.emit({"type": "done", "dry": False, "log": self.log,
                           "text": "Final page reached. Review everything in the browser and click Submit yourself. "
                                   "I did not submit anything."})
                return "final page"
            hit = self.find(state, NEXT)
            for _ in range(6):   # a page still drawing its buttons (Maersk's Review page, 2026-12-14): look again
                if hit or self.find(state, SUBMIT):
                    break
                await asyncio.sleep(1)
                state = await self.probe() or state
                hit = self.find(state, NEXT)
            if not hit and self.find(state, SUBMIT):
                self.emit({"type": "done", "dry": False, "log": self.log,
                           "text": "Final page reached. Review everything in the browser and click Submit yourself. "
                                   "I did not submit anything."})
                return "final page"
            if not hit:
                if self.find(state, AGREE_BUTTON) and self.find(state, DISAGREE_BUTTON):
                    # a policy to accept (ADP/Toyota, 2026-12-13: "Employer Privacy Policy", Agree / Disagree):
                    # agreeing is the user's call, so it is named instead of "no Next button"
                    await self.wait_for_user("The site shows a policy with Agree / Disagree buttons. Read it and click "
                                             "Agree yourself if you accept it, then press Continue.")
                    continue
                await self.wait_for_user("I filled this page but cannot find a Next, Continue or Submit button. "
                                         "Move to the next page yourself, then press Continue.")
                continue
            await self._recheck_boxes(rows)
            self.check_stop()   # never press Next after Stop
            self.step(f"Going to page {self.page_no + 1}")
            before_sig = state["sig"]
            try:
                try:
                    await self.safe_click(hit[0], hit[1]["id"], "next")
                except PWTimeout:
                    # the page drew its buttons again after the fill (Dayforce, 2026-12-13): the tagged one is gone,
                    # so look again and click the new one
                    state = await self.probe() or state
                    hit = self.find(state, NEXT) or hit
                    try:
                        await self.safe_click(hit[0], hit[1]["id"], "next")
                    except PWTimeout:
                        # an open dialog covers the page (Dayforce's SMS consent, 2026-12-13): name it; answering it
                        # is the user's call
                        title = await hit[0].evaluate("""() => { const d = [...document.querySelectorAll('[role=dialog],[role=alertdialog],dialog[open]')]
                            .find((e) => e.getBoundingClientRect().width > 0); if (!d) return '';
                            const h = d.querySelector('h1,h2,h3,h4,[class*=title i]'); return ((h || d).innerText || '').trim().split('\\n')[0].slice(0, 120); }""")
                        if not title:
                            raise
                        await self.wait_for_user(f"A window on the page asks: '{title}'. Answer it in the browser "
                                                 "(it covers the Next button), then press Continue.")
                        continue
            except (PWError, RuntimeError) as e:
                await self.wait_for_user(f"I could not click '{hit[1]['text']}' ({str(e)[:100]}). Click it yourself, then press Continue.")
                continue
            moved = await self._wait_moved(before_sig)
            if not moved:
                after = await self.probe()
                errs = "; ".join((after or state)["errors"][:4])
                await self.wait_for_user(
                    "The page did not move after Next" + (f". The page says: {errs}" if errs else "") +
                    ". Fix what the page asks for, then press Continue (I will try Next again).", "stuck")
                last_sig = None
                self.page_no -= 1
        await self.wait_for_user("This application has more pages than expected. Finish it yourself.")
        return "too many pages"

    async def _linkedin_step(self, linkedin):
        """On a LinkedIn page: go on to the company's own application page. True when this handled the page.
        Signed out, LinkedIn's page leaves out the company link, so the same job is looked up on Indeed; failing
        that, the user signs in to LinkedIn once with email (this window keeps the sign-in) and the run carries on."""
        from . import job_search
        job = job_search.LINKEDIN_JOB.match(self.page.url)
        if job:
            linkedin["job"] = f"https://www.linkedin.com/jobs/view/{job.group(1)}/"
            direct = await self._linkedin_page_link()
            if direct:
                await self._open_employer(direct, linkedin, "Opening the employer's application page from LinkedIn")
                return True
            view = await self._linkedin_view()
            if view == "easy-apply":
                await self.wait_for_user("This is a LinkedIn Easy Apply job. The app does not fill Easy Apply forms. "
                                         "Apply in LinkedIn yourself, or open the employer's own application page "
                                         "in this tab and press Continue.")
                return True
            if view != "signed-out" or await self._linkedin_signed_in():
                return False            # an employer Apply button: the usual Apply click opens it
            if not linkedin["elsewhere"]:
                linkedin["elsewhere"] = True
                direct = await self._indeed_link(await self._linkedin_job_facts())
                if direct:
                    await self._open_employer(direct, linkedin, "LinkedIn hides the company link when signed out. "
                                              "Found the same job on Indeed; opening the employer's page")
                    return True
            await self._goto("https://www.linkedin.com/login?session_redirect=" + quote(linkedin["job"], safe=""))
            await self._linkedin_signin_wait()
            return True
        if not linkedin["job"]:
            first = job_search.LINKEDIN_JOB.match(unwrap_url((self.log or {}).get("url") or ""))
            if not first:
                return False
            linkedin["job"] = f"https://www.linkedin.com/jobs/view/{first.group(1)}/"
        # not the job page: LinkedIn's sign-in wall (/authwall, /login), its home page after sign-in, or a check
        if await self._linkedin_signed_in() and not re.search(r"/(?:login|checkpoint|uas|authwall|signup)",
                                                               urlparse(self.page.url).path):
            await self._goto(linkedin["job"])   # signed in: the job page now shows the company link
            return True
        await self._linkedin_signin_wait()
        return True

    async def _indeed_link(self, facts):
        """The company link of the same job on Indeed ('' when not found or the job's name is unknown)."""
        from . import job_search
        facts = facts or {}
        if not (facts.get("title") and facts.get("company")):
            return ""
        self.step("Looking up this job's company link on Indeed")
        try:
            return await asyncio.wait_for(asyncio.to_thread(
                job_search.elsewhere_link, facts["title"], facts["company"], facts.get("location") or ""), 45) or ""
        except Exception:
            return ""

    async def _open_employer(self, direct, linkedin, said):
        from . import job_search
        if linkedin["job"]:     # Open posting, Fill and Queue use it from now on
            await asyncio.to_thread(job_search.remember_descriptions, {}, {linkedin["job"].rstrip("/"): direct})
        self.note(f"{said}: {host_of(direct)}")
        self.log["opened"] = direct
        self.log["ats"] = self.log["ats"] or ats_of(direct)
        await self._goto(direct)

    async def _goto(self, url):
        try:
            await self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except PWTimeout:
            self.note("The page is slow to load; continuing anyway.")

    async def _linkedin_signed_in(self):
        try:
            return any(c.get("name") == "li_at" and c.get("value")
                       for c in await self.context.cookies("https://www.linkedin.com"))
        except PWError:
            return False

    async def _linkedin_signin_wait(self):
        """Pause for a one-time LinkedIn sign-in, and carry on by itself once the user is signed in (or has opened
        another site in this tab)."""
        # LinkedIn's wall for signed-out visitors (/authwall, /signup) is its "Join LinkedIn" form, which makes a
        # new account: open its email sign-in page instead, which comes back to the job once the user is in
        if self._linkedin.get("job") and host_of(self.page.url).endswith("linkedin.com") \
                and re.match(r"/(?:authwall|signup)\b", urlparse(self.page.url).path) \
                and not await self._linkedin_signed_in():
            self.note("LinkedIn showed its Join page. Opening its sign-in page instead.")
            await self._goto("https://www.linkedin.com/login?session_redirect=" + quote(self._linkedin["job"], safe=""))
        async def watch():
            while True:
                await self._hide_social_signin()
                await asyncio.sleep(2)
                try:
                    host = host_of(self.page.url)
                    if await self._linkedin_signed_in() or not (host.endswith("linkedin.com") or host in SOCIAL_SIGNIN):
                        self.resume()
                        return
                except PWError:
                    pass
        watcher = asyncio.create_task(watch())
        try:
            await self.wait_for_user("LinkedIn shows the employer's link only to signed-in members, and Indeed does not "
                                     "list this job. Sign in to LinkedIn in this window with your email and LinkedIn "
                                     "password (Google sign-in does not work in this window, so I hid it). No LinkedIn "
                                     "password yet? Use \"Forgot password?\" once to set one. You only do this once: the "
                                     "window stays signed in, and I carry on by myself once you are in. Or open the "
                                     "employer's application link in this tab and press Continue.")
        finally:
            watcher.cancel()

    async def _hide_social_signin(self):
        """Google and Apple refuse sign-ins from an automated browser ("This browser or app may not be secure"), so
        LinkedIn's sign-in shows only its own email and password form."""
        try:
            if not host_of(self.page.url).endswith("linkedin.com"):
                return
            await self.page.evaluate(r"""() => {
              if (!document.getElementById('__autopilotNoSocial')) {
                const s = document.createElement('style');
                s.id = '__autopilotNoSocial';
                s.textContent = 'iframe[src*="accounts.google.com"], iframe[src*="appleid.apple.com"], ' +
                  '[class*="google" i][class*="sign" i], [class*="apple" i][class*="sign" i] { display: none !important; }';
                (document.head || document.documentElement).appendChild(s);
              }
              for (const b of document.querySelectorAll('button, a, [role="button"]')) {
                const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
                if (/^(?:continue|sign in|sign up|join) with (?:google|apple)$/i.test(t)) b.style.setProperty('display', 'none', 'important');
              }
            }""")
        except PWError:
            pass

    async def _linkedin_page_link(self):
        """The company's own application page named on a LinkedIn job page ('' when it is not there)."""
        from . import job_search
        try:
            found = await self.page.evaluate(r"""() => {
              const own = (u) => {
                try {
                  const x = new URL(u, location.href);
                  if (!/(^|\.)linkedin\.com$/i.test(x.hostname)) return /^https?:$/.test(x.protocol) ? x.href : '';
                  if (!/\/safety\/go|\/externalApply\//.test(x.pathname)) return '';
                  const t = x.searchParams.get('url') || '';
                  return /^https?:\/\//i.test(t) && !/(^|\.)linkedin\.com$/i.test(new URL(t).hostname) ? t : '';
                } catch (e) { return ''; }
              };
              for (const a of document.querySelectorAll('a[href]')) {
                const label = (a.getAttribute('aria-label') || a.innerText || '').trim();
                if (!/^apply\b|apply on company/i.test(label)) continue;
                const u = own(a.href);
                if (u) return {link: u};
              }
              const code = document.querySelector('code#applyUrl');
              return {code: code ? code.innerHTML : ''};
            }""")
            if found.get("link"):
                return job_search.posting_url(found["link"])
            return job_search.apply_link_in(found.get("code")) or \
                job_search.apply_link_in(await self.page.content(), redirects=False)
        except PWError:
            return ""

    async def _linkedin_job_facts(self):
        """Title, company and place of the LinkedIn job on screen (each '' when not shown)."""
        try:
            facts = await self.page.evaluate("""() => {
              const t = (s) => { const e = document.querySelector(s); return e ? (e.innerText || '').trim() : ''; };
              return {title: t('h1.top-card-layout__title') || t('.topcard__title') || t('h1'),
                      company: t('a.topcard__org-name-link') || t('.topcard__org-name-link') || t('.topcard__flavor a'),
                      location: t('.topcard__flavor--bullet'), heading: document.title || ''};
            }""")
        except PWError:
            facts = {}
        from . import job_search
        facts = {k: re.sub(r"\s+", " ", str(v or "")).strip()[:200] for k, v in (facts or {}).items()}
        facts = job_search.heading_facts(facts, facts.get("heading", ""))
        if not (facts.get("title") and facts.get("company")) and self._linkedin.get("job"):
            try:            # the page on screen does not say: LinkedIn's public page of the job does
                facts = await asyncio.to_thread(job_search.linkedin_job_facts, self._linkedin["job"])
            except Exception:
                pass
        return {k: facts.get(k, "") for k in ("title", "company", "location")}

    async def _linkedin_view(self):
        """'easy-apply', 'signed-out' (Apply only opens LinkedIn's sign-in box), or '' (an employer Apply button)."""
        try:
            return await self.page.evaluate("""() => {
              const vis = (e) => !!e && e.getBoundingClientRect().width > 2 && getComputedStyle(e).visibility !== 'hidden';
              const btns = [...document.querySelectorAll('button, a')].filter(vis);
              if (btns.some((b) => /^easy apply$/i.test((b.innerText || b.getAttribute('aria-label') || '').trim())
                                   || /^easy apply to /i.test(b.getAttribute('aria-label') || ''))) return 'easy-apply';
              if (document.querySelector('[data-impression-id*="contextual-sign-in-modal"], [data-modal$="apply-modal"]')
                  && !document.querySelector('.global-nav__me, [data-control-name="nav.settings"], img.global-nav__me-photo'))
                return 'signed-out';
              return '';
            }""")
        except PWError:
            return ""

    async def _wait_moved(self, before_sig, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            try:
                st = await self.probe()
            except PWError:
                continue
            if st and st["sig"] != before_sig and not st["loading"]:
                return True
        return False

    def _log_unknown(self, missing):
        """The fix list: required fields nothing could fill, with the ATS and page (labels only, never answers)."""
        try:
            self.unknown_path.parent.mkdir(parents=True, exist_ok=True)
            with self.unknown_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "ats": self.log.get("ats") or "",
                                    "host": host_of(self.page.url), "page": self.page_no,
                                    "fields": [{"label": str(r.get("label") or "")[:200], "note": str(r.get("note") or "")[:200]}
                                               for r in missing[:20]]}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _apply_tailored_grad(self, *urls):
        """The approved resume for this posting differs from the main one: the form answers use everything it says
        (graduation, GPAs, degree, skills, jobs and bullets) for this run only."""
        pdf = self.tailored_resume
        tex_file = pdf.parent / "resume.tex" if pdf else None
        if not tex_file or not tex_file.exists():
            return
        self._use_resume_facts(tex_file.read_text(encoding="utf-8"))

    def _use_resume_facts(self, tex, claude_tex=None, label="approved resume"):
        """This run's form answers follow tex (graduation, GPAs, degree, skills, jobs); Claude reads claude_tex."""
        try:
            from . import resume_facts
            base = self.tailor._base() if self.tailor else resume_docx.BASE_TEX.read_text(encoding="utf-8")
            swaps, changed = resume_facts.apply_run(self.profile, tex, base)
            claude_cli.GRAD_SWAP = swaps
            claude_cli.RESUME_TEXT = resume_facts.resume_text(claude_tex or tex)
            if not changed:
                return
            self._inject_src = ";\n".join([
                profile_loader.engine_profile_js(self.profile),
                paths.ENGINE_JS.read_text(encoding="utf-8"),
                (JS / "glue.js").read_text(encoding="utf-8"),
            ]) + "\n;true"
            names = {"grad_month": "graduation", "grad_year": "graduation", "gpa": "GPA", "degree": "degree",
                     "major": "major", "college": "school", "skills": "skills", "work": "jobs"}
            said = list(dict.fromkeys(names[c] for c in changed))
            self.note(f"This application's form uses the {label}'s " + ", ".join(said) + ".")
        except Exception as e:
            self.note(f"Could not carry the {label}'s details to the form: {e}")

    async def _pick_resume(self):
        """Which resume this application uploads, decided once from the posting: a posting that takes
        graduates of the later year gets the later-date copy with the incoming offer; an approved Tailor resume always wins. The run
        log shows the file (preview, open in Word), from a copy kept for this run."""
        self._resume_picked = True
        info = {"kind": "main", "grad": "", "offer": False, "why": "main resume"}
        try:
            base = resume_docx.BASE_TEX.read_text(encoding="utf-8")
            if self.tailored_resume:
                tex_file = self.tailored_resume.parent / "resume.tex"
                tex = tex_file.read_text(encoding="utf-8") if tex_file.exists() else base
                info.update(kind="tailored", why="the resume you approved for this posting")
            else:
                tex = base
                text = self._found_description() or self.posting_pay or self.posting_text
                pick = run_resume.choose(text)
                if pick:
                    tex, offer = await asyncio.to_thread(run_resume.later_tex, base)
                    out = run_resume.DIR / "_building" / resume_docx.NAME
                    try:
                        await asyncio.to_thread(resume_docx.build, tex, out)
                        self.resume_upload = out
                        info.update(kind="later", offer=offer, why=pick["why"])
                        self.note(f"The posting asks for {run_resume.LATER_YEAR} graduates: using the {run_resume.LATER_GRAD} resume"
                                  f"{' with your incoming offer' if offer else ''}.")
                        # the forms follow the later date too; the incoming offer stays off the forms' job lists
                        self._use_resume_facts(run_resume.later_tex(base, with_offer=False)[0], claude_tex=tex,
                                               label=f"{run_resume.LATER_GRAD} resume")
                    except Exception as e:
                        tex = base
                        self.note(f"Could not make the {run_resume.LATER_GRAD} resume ({e}). Using the main resume.")
            from . import tailor as tailor_mod
            info["grad"] = tailor_mod.grad_text(tex)
            upload = self.resume_upload or self.tailored_resume or profile_loader.resume_path(self.profile)
            rid = await asyncio.to_thread(run_resume.keep, Path(upload), tex, {**info, "url": self.log.get("url", "")})
            if info["kind"] == "later":
                self.resume_upload = run_resume.uploaded_file(rid)   # the kept copy is the one uploaded
            info.update(id=rid, file=Path(upload).name)
            self.log["resume"] = info
            self.emit({"type": "resume", **info})
        except Exception as e:
            self.note(f"Could not record which resume this application uses: {e}")

    def _preflight(self, target):
        """Before the first page: what the vault knows about this site's account, so a bad sign-in is no surprise."""
        host = host_of(target)
        if not host or host.endswith("linkedin.com"):
            return
        try:
            saved = self.vault.get(host)
        except OSError:
            return
        if not saved:
            if credentials.site_key(host) in credentials.legacy_sites():
                self.note(f"{host}: the old account bot made an account here; I will sign in with its password.")
            return
        status = saved.get("status") or "saved"
        self.note(f"{host}: saved sign-in ({status}, {saved.get('date') or 'no date'}).")
        if status in ("sign-in failed", "exists, password unknown"):
            self.note("That sign-in did not work last time. If it fails again I try the .env password, then the "
                      "site's Forgot password email.")

    def _save_log(self, started):
        try:
            paths.RUNS.mkdir(parents=True, exist_ok=True)
            name = f"{started:%Y-%m-%d_%H%M%S}_{re.sub(r'[^a-z0-9.-]', '_', host_of(self.log['url']))[:60]}.json"
            path = paths.RUNS / name
            path.write_text(json.dumps(self.log, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            hist = []
            if paths.HISTORY.exists():
                try:
                    hist = json.loads(paths.HISTORY.read_text(encoding="utf-8"))
                except ValueError:
                    hist = []
            job = self.log.get("job") or {}
            hist.append({"date": started.strftime("%Y-%m-%d %H:%M"), "url": self.log["url"],
                         "company": job.get("company", ""), "role": job.get("title", ""), "ats": self.log["ats"],
                         "outcome": self.log["outcome"], "pages": len(self.log["pages"]),
                         "ai_answers": len(self.log["ai_answers"]), "log": name})
            paths.HISTORY.write_text(json.dumps(hist[-1000:], ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
