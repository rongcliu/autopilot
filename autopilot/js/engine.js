// The fill engine: decides what goes in each box of an application form.
// Scans a page for form fields, works out what each one is asking, fills it from profile.js, and
// returns a report of every decision. It never clicks Next, Submit, or any navigation button.
// Entry creation is limited to Add controls in Work Experience and Education.
(() => {
  if (window.__autopilotAutofill) return;
  const P = window.__AUTOPILOT_PROFILE;

  // ---------- small helpers ----------
  const norm = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const textOf = (n) => (n ? norm(n.innerText != null ? n.innerText : n.textContent) : "");
  const inHost = (el) => !!(el.closest && el.closest("#autopilot-autofill-host"));

  async function waitFor(fn, ms = 1500, step = 25) {
    const t0 = Date.now();
    for (;;) {
      const v = fn();
      if (v && (!Array.isArray(v) || v.length)) return v;
      if (Date.now() - t0 >= ms) return null;
      await sleep(step);
    }
  }

  // A JET list's search box and hidden value input are parts of its one field, not fields of their own.
  const jetInner = (el) => !!(el.closest && el.closest(".oj-searchselect-filter, oj-input-text")) || (el.getAttribute && el.getAttribute("aria-hidden") === "true" && el.tagName === "INPUT");
  function visible(el) {
    if (!el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none";
  }
  // Custom-styled checkboxes and radios are often 0x0 or transparent; count them if their label shows.
  function usable(el) {
    // An Oracle JET list's own input hides while its search box is open: the list itself counts
    const jet = el.closest && el.closest("oj-select-single, oj-c-select-single, oj-combobox-one, oj-select-one");
    if (jet) return !jetInner(el) && visible(jet);
    if (visible(el)) return true;
    if ((el.type === "checkbox" || el.type === "radio") && el.labels && el.labels.length) return visible(el.labels[0]);
    return false;
  }

  // Setting .value directly is ignored by React-style inputs, so use the native setter and fire real events.
  // `blur` false keeps focus, for search boxes that would clear themselves on blur (Workday prompts).
  function setNative(el, v, blur = true) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
    el.focus();
    setter.call(el, v);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: v }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    if (blur) el.dispatchEvent(new Event("blur", { bubbles: true }));
  }
  function realClick(el) {
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    }
  }
  const pressEnter = (el) => {
    for (const t of ["keydown", "keypress", "keyup"]) {
      const event = new KeyboardEvent(t, { key: "Enter", code: "Enter", bubbles: true, cancelable: true });
      Object.defineProperties(event, { keyCode: { value: 13 }, which: { value: 13 } });
      el.dispatchEvent(event);
    }
  };

  // ---------- reading what a field is asking ----------
  // A label's own words, without the controls it wraps (a wrapped <select> would add every option's text).
  function ownText(l) {
    const c = l.cloneNode(true);
    c.querySelectorAll("select,textarea,input,button,option").forEach((n) => n.remove());
    return norm(c.textContent);
  }
  // Labels often carry decoration ("State Select Required", "Name ✱"). Keep the raw text to detect
  // "required", and hand the rules a cleaned version.
  const cleanLabel = (s) => norm(s).replace(/\s*[*✱]+\s*$/, "").replace(/\s*\brequired\s*$/i, "").replace(/\s*[*✱]+\s*$/, "").trim();
  const REQUIRED_MARK = /[*✱]\s*$|\brequired\s*$/i;
  const questionLabel = (s) => cleanLabel(s) && !/^(?:(?:please )?(?:select|choose|pick)(?: (?:one|an option|a value))?|[-–—]+)\.?$/i.test(cleanLabel(s));
  const labelOf = (el) => cleanLabel(rawLabelOf(el));
  const automationId = (el) => el.getAttribute("data-automation-id") || "";
  const labelledText = (el) => norm((el.getAttribute("aria-labelledby") || "").split(/\s+/)
    .map((id) => textOf(el.getRootNode().getElementById?.(id))).join(" "));
  const groupLabel = (el) => labelledText(el) || el.getAttribute("aria-label") ||
    textOf(el.querySelector(":scope > legend, :scope > label, :scope > [class*=label i], :scope > [data-automation-id$=label i]"));
  const HEADING = "h1,h2,h3,h4,h5,h6,[role=heading]";
  const SECTION = "[role=group],section";
  function inReferences(el) {
    if (/\breferences?(?:_\d|\b)/i.test(words((el.id || "") + " " + (el.name || "")))) return true;
    for (let p = el.parentElement, i = 0; p && i < 8; p = p.parentElement, i++) {
      if (/^(?:professional |personal )?references?\b/i.test(sectionHeading(p))) return true;
    }
    return false;
  }
  const sectionHeading = (el) => textOf(el.querySelector(":scope > :is(" + HEADING + "), :scope > :is(header,div) > :is(" + HEADING + ")"));
  const ownSectionNode = (section, selector) => [...section.querySelectorAll(selector)].find((node) => node.closest(SECTION) === section);
  const groupHeading = (section, selector = HEADING) => textOf(ownSectionNode(section, selector));
  const workdayField = (el) => el.closest("[data-automation-id^='formField-']");
  const words = (s) => norm(s.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " "));
  function rawLabelOf(el) {
    const label = norm([...(el.labels || [])].map(ownText).join(" "));
    if (questionLabel(label)) return label;
    const al = el.getAttribute("aria-label");
    if (/^(checkbox|radio)$/.test(el.type) && questionLabel(al)) return norm(al);
    const legend = el.closest("fieldset")?.querySelector(":scope > legend");
    const legendText = legend && ownText(legend);
    if (questionLabel(legendText)) return legendText;
    const field = workdayField(el);
    const rich = field?.querySelector("[data-automation-id*=richText i], [class*=rich-text i], label p, fieldset p");
    const richText = rich && ownText(rich);
    if (questionLabel(richText)) return richText;
    const named = labelledText(el) || (field && labelledText(field));
    if (questionLabel(named)) return named;
    if (questionLabel(al)) return norm(al);
    let p = el.parentElement;
    for (let i = 0; i < 5 && p && p !== document.body && p !== document.documentElement; i++, p = p.parentElement) {
      const l = p.querySelector(":scope > label, :scope > legend, :scope > [class*='label' i]");
      if (l && !l.contains(el) && !(l.control && l.control !== el)) { // skip a label that belongs to a different field
        const t = textOf(l);
        if (questionLabel(t) && t.length < 250) return t;
      }
      const prev = p.previousElementSibling;
      if (prev && /^(LABEL|LEGEND|SPAN|DIV|P|H[1-6]|STRONG|B)$/.test(prev.tagName) && !prev.querySelector("input,select,textarea") && questionLabel(textOf(prev)) && textOf(prev).length < 200) return textOf(prev);
    }
    return norm(el.placeholder || el.name || el.id || "");
  }
  const isRequired = (el) => !!(el.required || el.getAttribute("aria-required") === "true" ||
    REQUIRED_MARK.test(norm(el.getAttribute("aria-label"))) || REQUIRED_MARK.test(rawLabelOf(el)) ||
    [...(el.labels || [])].some((l) => REQUIRED_MARK.test(ownText(l))));
  function context(el, label) {
    const parts = [label, el.name, el.id, el.getAttribute("autocomplete"), automationId(el), el.placeholder].filter(Boolean);
    return { label, hay: parts.join(" | ").toLowerCase(), parts, el };
  }

  // ---------- choosing an option ----------
  const PLACEHOLDER = /^(select|choose|please select|--|—|pick)\b/i;
  const STOPWORDS = new Set("the of at a an and in for de".split(" "));
  const INSTITUTION_WORDS = new Set("university college school institute state campus".split(" "));
  const STATE_CODES = {
    al: "alabama", ak: "alaska", az: "arizona", ar: "arkansas", ca: "california", co: "colorado",
    ct: "connecticut", de: "delaware", dc: "district of columbia", fl: "florida", ga: "georgia",
    hi: "hawaii", id: "idaho", il: "illinois", in: "indiana", ia: "iowa", ks: "kansas", ky: "kentucky",
    la: "louisiana", me: "maine", md: "maryland", ma: "massachusetts", mi: "michigan", mn: "minnesota",
    ms: "mississippi", mo: "missouri", mt: "montana", ne: "nebraska", nv: "nevada", nh: "new hampshire",
    nj: "new jersey", nm: "new mexico", ny: "new york", nc: "north carolina", nd: "north dakota",
    oh: "ohio", ok: "oklahoma", or: "oregon", pa: "pennsylvania", ri: "rhode island", sc: "south carolina",
    sd: "south dakota", tn: "tennessee", tx: "texas", ut: "utah", vt: "vermont", va: "virginia",
    wa: "washington", wv: "west virginia", wi: "wisconsin", wy: "wyoming",
  };
  const ABBREVIATIONS = {
    univ: "university", u: "university", inst: "institute", intl: "international", dept: "department",
    bs: "bachelor of science", bsc: "bachelor of science", ba: "bachelor of arts",
    mba: "master of business administration", ms: "master of science", msc: "master of science",
    ma: "master of arts", us: "united states", usa: "united states",
  };
  const STATE_WORDS = new Set("de hi id in la me or".split(" "));
  const STREET_QUALIFIERS = /^(apt|suite|unit|floor|north|south|east|west|n|s|e|w)$/;
  const repairDashes = (s) => s.replace(/\u00e2(?:\u20ac[\u201c\u201d]|\u0080[\u0093\u0094])/g, " ");
  const punctuationFree = (s) => norm(repairDashes(s).replace(/[^\p{L}\p{N}\p{M}\s]/gu, " "));
  function matchTokens(text, otherText) {
    const prepared = repairDashes(text).normalize("NFKD").replace(/\p{M}/gu, "")
      .replace(/\b(?:[a-z]\.)+[a-z]\b\.?/gi, (s) => s.replace(/\./g, ""))
      .replace(/\b(bachelor|master)(?:['’]s)(?:\s+degree\b)?/gi, "$1")
      .replace(/\b(bachelor|master)\s+degree\b/gi, "$1").replace(/&/g, " and ");
    const raw = punctuationFree(prepared).split(" ").filter(Boolean);
    const degreeContext = /\b(?:bachelor|master|degree|science|arts|msc|mba)\b/i.test(text + " " + otherText);
    const tokens = raw.flatMap((word, index) => {
      const key = word.toLowerCase(), next = raw[index + 1]?.toLowerCase();
      if (key === "st" && next && /^\p{L}+$/u.test(next) && !STOPWORDS.has(next) &&
          !STREET_QUALIFIERS.test(next) && !/^\d/.test(raw[0])) return ["saint"];
      // Some postal codes are ordinary words. A standalone code or an uppercase code disambiguates them.
      // MA and MS also denote degrees, so use the wording on either side to resolve those two codes.
      const codePosition = !next || /^(us|usa|\d{5})$/.test(next);
      const postalCode = Object.hasOwn(STATE_CODES, key) &&
        (!STATE_WORDS.has(key) || raw.length === 1 || (codePosition && word === word.toUpperCase()));
      let expanded = postalCode && (!Object.hasOwn(ABBREVIATIONS, key) || !degreeContext) ? STATE_CODES[key] : undefined;
      if (!expanded && Object.hasOwn(ABBREVIATIONS, key)) expanded = ABBREVIATIONS[key];
      return (expanded || key).split(" ");
    });
    return [...new Set(tokens.filter((word) => !STOPWORDS.has(word)))];
  }

  function trigramDice(a, b) {
    if (a === b) return 1;
    const counts = new Map();
    for (let i = 0; i + 2 < a.length; i++) {
      const gram = a.slice(i, i + 3);
      counts.set(gram, (counts.get(gram) || 0) + 1);
    }
    let shared = 0;
    for (let i = 0; i + 2 < b.length; i++) {
      const gram = b.slice(i, i + 3), count = counts.get(gram) || 0;
      if (count) { counts.set(gram, count - 1); shared++; }
    }
    return shared ? 2 * shared / (a.length + b.length - 4) : 0;
  }

  function matchScore(optionText, targetText) {
    const option = matchTokens(optionText, targetText), target = matchTokens(targetText, optionText);
    if (!target.length || !option.length) return 0;
    // Count exact matches first, then pair each remaining token with at most one prefix match.
    const missing = target.filter((word) => !option.includes(word));
    const extra = option.filter((word) => !target.includes(word));
    let shared = target.length - missing.length;
    for (const word of missing) {
      const i = extra.findIndex((other) => /^\p{L}{4}/u.test(word) && /^\p{L}{4}/u.test(other) &&
        (word.startsWith(other) || other.startsWith(word)));
      if (i >= 0) { shared++; extra.splice(i, 1); }
    }
    const recall = shared / target.length, precision = shared / option.length;
    return Math.min(1, 0.7 * recall + 0.2 * precision + 0.1 * trigramDice(option.join(" "), target.join(" ")));
  }

  const scoredLabel = ({ label, score }) => `"${label}" (${score.toFixed(2)})`;
  const noMatch = (options, scores) => scores.size ? "no option matched. Top options were " +
    [...scores.values()].sort((a, b) => b.score - a.score).slice(0, 3).map(scoredLabel).join(" / ") :
    "no option matched" + (options.length ? ". Options were " + options.slice(0, 8).map((o) => o.label).join(" / ") : "");
  function pick(options, wants, target, scores) {
    const opts = options.filter((o) => o.label && !PLACEHOLDER.test(o.label));
    for (const w of wants || []) {
      if (typeof w === "function") {
        const o = w(opts);
        if (o) return o;
      } else if (w instanceof RegExp) {
        const o = opts.find((x) => w.test(x.label));
        if (o) return o;
      } else {
        const lw = String(w).toLowerCase();
        const o = opts.find((x) => x.label.toLowerCase() === lw) || opts.find((x) => x.label.toLowerCase().includes(lw));
        if (o) return o;
      }
    }
    if (!target || !opts.length) return null;
    // Several targets (for example the campus, and the school within it): an option scores its best match.
    const targets = (Array.isArray(target) ? target : [target]).filter(Boolean);
    const ranked = opts.map((o) => ({ ...o, score: Math.max(...targets.map((t) => matchScore(o.label, t))) })).sort((a, b) => b.score - a.score);
    if (scores) for (const o of ranked) scores.set(o.label, o);
    const [best, runnerUp] = ranked;
    if (best.score < 0.5) return null;
    return { ...best, guess: best.score < 0.75 || best.score - (runnerUp?.score || 0) + 1e-9 < 0.10,
      note: `matched ${scoredLabel(best)}` };
  }
  // For ranged options like "3.5 - 3.99" or "3.5 or higher": the one containing n.
  const rangeContaining = (n) => (opts) =>
    opts.find((o) => {
      const nums = (o.label.match(/\d+(?:\.\d+)?/g) || []).map(Number);
      if (nums.length >= 2) return nums[0] <= n && n <= nums[1];
      if (nums.length === 1 && /(or )?(higher|above|more|\+|and up)/i.test(o.label)) return nums[0] <= n;
      return false;
    }) || null;

  const YES = [/^yes\b/i];
  const NO = [/^no\b/i];
  const RACE_OPTION = /^(?:american indian|alaska native|asian\b|east asian|south asian|southeast asian|black\b|african\b|hispanic|latino|middle eastern|north african|native hawai|pacific islander|white\b|european\b|two or more|prefer not to say|i do not wish)/i;
  const FOLLOW_UP = /^(?:if (?:you (?:answered|selected|said) )?["“']?yes\b|please (?:explain|specify) if (?:you (?:answered|selected|said) )?["“']?yes\b)/i;
  // "If you currently work, or have previously worked, at Capital One ..." right after "Do you currently, or have you
  // previously, worked at Capital One ...?": a follow-up that repeats its parent's words instead of saying "if yes".
  function echoesParent(label, parent) {
    if (!parent || !/^if (?:you|your)\b/i.test(label)) return false;
    const key = (t) => new Set(simple(t).split(" ").filter((w) => w.length > 3 && !STOPWORDS.has(w)));
    const mine = key(label), theirs = key(parent.label || "");
    let shared = 0;
    for (const w of mine) if (theirs.has(w)) shared++;
    return shared >= 3;
  }
  const DECLINE = [/decline|prefer not|do not wish|don'?t wish|not (to )?(say|provide|disclose|answer)|choose not/i];
  // Voluntary self-identification answers come only from the profile (eeo:). A missing one declines to answer.
  const EEO = P.eeo || {};
  const eeoValue = (k) => String(EEO[k] ?? "").trim().toLowerCase();
  const escRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const eeoYesNo = (k, no = [/^no\b/i], yes = [/^yes\b/i]) => eeoValue(k) === "yes" ? yes : eeoValue(k) === "no" ? no : DECLINE;
  // Race / ethnicity: each profile entry matches at the start of an option or after a separator ("Asian - Korean"),
  // so "Asian" never matches "South Asian".
  const RACE_PICK = (Array.isArray(EEO.race) ? EEO.race : EEO.race ? [EEO.race] : [])
    .map((r) => new RegExp("(?:^|[-–(,/:]\\s*)" + escRe(String(r).trim()) + "\\b", "i"));
  const GENDER_PICK = (() => {
    const g = eeoValue("gender");
    if (!g) return DECLINE;
    if (g === "male" || g === "man") return [/^male$|^man$|^male\b/i];
    if (g === "female" || g === "woman") return [/^female$|^woman$|^female\b/i];
    return [new RegExp("^" + escRe(g) + "\\b", "i")];
  })();

  // Pay: answers.md. Hourly = the top of the posting's pay range, or its one rate if it gives one
  // (an annual range counts as its top / 2,080). Annual = that hourly rate x 2,080 (40 hours x 52 weeks).
  // No pay in the posting: the profile's hourly ask (23) and annual default (47840).
  // The posting text comes from Apply (it reads the posting before clicking Apply); else this page's own text.
  let postingText = "";
  const setPosting = (text) => { postingText = String(text || ""); };
  // What kind of job this posting is: "intern" (its title says intern / internship / co-op / summer analyst),
  // "fulltime" (it says full-time and is no internship), or "" when it does not say.
  function postingType() {
    const title = norm(currentJob()?.title || document.querySelector("h1")?.innerText || document.title);
    const body = postingText || (document.body ? document.body.innerText.slice(0, 20000) : "");
    if (/\bintern(?:ship)?s?\b|\bco-?op\b|summer (?:analyst|associate)/i.test(title)) return "intern";
    if (/\bfull[\s-]?time\b/i.test(title + " " + body) && !/\bintern(?:ship)?s?\b/i.test(title)) return "fulltime";
    return "";
  }
  const MONEY = String.raw`\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s*(k\b)?`;
  const PAY_RANGE = new RegExp(MONEY + String.raw`\s*(?:-|–|—|to)\s*` + MONEY.replace(String.raw`\$\s*`, String.raw`\$?\s*`), "gi");
  const PAY_ONE = new RegExp(MONEY, "gi");
  const PAY_WORDS = /\b(?:hour|hourly|hr|pay|salary|wage|compensation|rate|stipend|annual|annually|year|yr)\b/i;
  function moneyAt(m, i) {
    return parseFloat(m[i].replace(/,/g, "") + (m[i + 1] ? "." + m[i + 1] : "")) * (m[i + 2] ? 1000 : 1);
  }
  // "hour" for an hourly amount, "year" for an annual one, null for anything else (a fee, a bonus of $500 ...).
  const payKind = (n) => (n >= 7 && n < 300 ? "hour" : n >= 15000 && n < 1000000 ? "year" : null);
  function postedHourly(text) {
    if (!text) return null;
    let annual = null;
    for (const m of text.matchAll(PAY_RANGE)) {
      const lo = moneyAt(m, 1), hi = moneyAt(m, 4), kind = payKind(hi);
      if (!kind || payKind(lo) !== kind || lo > hi) continue;
      if (kind === "hour") return hi;
      if (annual === null) annual = hi;
    }
    if (annual !== null) return annual / 2080;
    for (const m of text.matchAll(PAY_ONE)) {
      const n = moneyAt(m, 1), kind = payKind(n);
      const near = text.slice(Math.max(0, m.index - 60), m.index + m[0].length + 40);
      if (!kind || !PAY_WORDS.test(near)) continue;
      if (kind === "hour") return n;
      if (annual === null) annual = n;
    }
    return annual !== null ? annual / 2080 : null;
  }
  function payHourly() {
    return postedHourly(postingText) ?? postedHourly(document.body.innerText);
  }
  function hourlyValue() {
    const h = payHourly();
    if (h === null) return String(P.hourlyAsk);
    const cents = Math.round(h * 100) / 100;
    return Number.isInteger(cents) ? String(cents) : cents.toFixed(2);
  }
  function salaryValue() {
    const h = payHourly();
    return h === null ? P.salaryDefault : String(Math.round(h * 2080));
  }

  // ---------- the rules, most specific first ----------
  // re: tested against label + name + id + autocomplete + placeholder. lab: tested against the label alone.
  // text: value for a text box. choose: option preferences for dropdowns and radios. check: tick a checkbox.
  // guess: flagged "Guessed, please check". contact: skip when the label is about a reference or other person.
  const NOCONTACT = /referenc|referr|supervisor|manager|emergency|spouse|parent|guardian|beneficiar|employer|recruiter|colleague/;
  const NAME_RULES = new Set(["preferred name", "first name", "middle name", "last name", "signature", "full name"]);
  const WORK_ELIGIBILITY = /authori[sz]|eligible|eligibility|permission|right to work|legally|sponsor|\bvisa\b|immigration/;
  const FOREIGN_WORK = /\b(?:canada|canadian|united kingdom|u\.?k\.?|great britain|european union|europe|e\.?u\.?|australia)\b/i;
  const isNumeric = (el) => el && (el.type === "number" || el.getAttribute("role") === "spinbutton" || /^(numeric|decimal)$/.test(el.inputMode));
  const RULES = [
    // consent and terms checkboxes
    { id: "privacy confirmation", kinds: ["check", "choice"], lab: /^(please )?confirm (that )?you agree to (our |the )?privacy policy/, check: true, choose: [/^(yes\b|i agree\b|agree\b|i accept\b|accept\b)/i] },
    { id: "PDF format acknowledgement", kinds: ["check", "choice"], lab: /^(please )?(note|acknowledge|confirm).*submitting your (cv|resume).*format other than (a )?pdf/, check: true, choose: [/^(yes\b|i acknowledge\b|acknowledge\b|i confirm\b|confirm\b|i agree\b|agree\b)/i] },
    { id: "terms / consent box", kinds: ["check"], re: /agree|accept|consent|terms|privacy|acknowledg|certify|marketing|opt.?in|authoriz/, not: /\bnot\b|opt.?out|unsubscribe|do ?n.t/, check: true },

    // phone details before phone itself
    // Always the personal mobile: "Personal Mobile Phone" first, then a plain Mobile/Cell,
    // and never a Business, Work or Office option.
    { id: "phone type", re: /phone.*(type|device)|device.?type/, choose: [/personal.*(mobile|cell)|(mobile|cell).*personal/i,
      /^(?!.*\b(business|work|office|company|corporate)\b).*\b(mobile|cell)/i] },
    { id: "phone country code", re: /country.*(phone|code)|phone.*(country|code)|calling.?code/, choose: [/united states/i, /\+1/], text: "+1" },
    { id: "phone extension", re: /^(?:(?:phone(?: number)?|tel(?:ephone)?) )?ext(?:ension)?[.:]?(?: \(optional\))?$/, text: () => "" },
    { id: "phone", re: /phone|mobile|\btel\b/, contact: true, text: () => P.phone },
    { id: "email", re: /e-?mail/, contact: true, text: () => P.email },

    // names
    { id: "preferred name", re: /preferred.?name|nickname/, text: () => P.firstName },
    // Middle name stays blank: the user has none. Before the others, since Workday ids say "legalName--middleName".
    { id: "middle name", re: /middle.?name|middle.?initial|(?:^|[^a-z])mname(?![a-z])/, text: () => "" },
    // fname/lname only as whole words: "schoolName" and "legalName" contain "lname" and once got the last name.
    { id: "first name", re: /first.?name|given.?name|(?:^|[^a-z])fname(?![a-z])/, contact: true, text: () => P.firstName },
    { id: "last name", re: /last.?name|family.?name|surname|(?:^|[^a-z])lname(?![a-z])/, contact: true, text: () => P.lastName },
    { id: "signature", re: /signature|i certify|typed name|e-?sign/, text: () => P.signature },
    { id: "full name", re: /full.?name|legal.?name/, lab: /^(your |applicant )?name$/, contact: true, text: () => P.fullName },

    // Work authorization questions can mention a country, address, or immigration sponsorship.
    { id: "work authorization", re: /\b(?:unable|cannot|can'?t|not (?:able|authorized|eligible|permitted)|not have the right)\b[^?]*\bwork\b[^?]*\bwithout\b[^?]*sponsor/, choose: NO },
    { id: "work authorization", re: /\bwithout\b[^?]*sponsor|\b(?:not|never) (?:need|require)\b[^?]*sponsor/, choose: YES },
    { id: "sponsorship", re: /sponsor|\bvisa\b|immigration/, choose: NO },
    { id: "work authorization", re: /authorized to work|eligible to work|legally (able|permitted|authorized)|right to work|work authorization|authorization to work/, choose: YES },

    // address
    { id: "address line 2", re: /address[\s_-]*(line[\s_-]*)?(2|two)\b|\b(apt|apartment|suite|unit)\b/, text: () => "" },
    { id: "address line 1", re: /address[\s_-]*(line[\s_-]*)?(1|one)\b|street|\| address \|/, lab: /^address$/, text: () => P.address1 },
    // Typeahead city lists hold every Fairview in the world: only accept the New Jersey one (else leave it unmatched).
    { id: "city", re: /\bcity\b|address-level2|\btown\b/, text: () => P.city,
      choose: [(opts) => opts.find((o) => new RegExp("^" + P.city + "\\b", "i").test(o.label) && new RegExp("\\b(" + P.state + "|" + P.stateAbbr + ")\\b", "i").test(o.label)) ||
        opts.find((o) => o.label.trim().toLowerCase() === P.city.toLowerCase()) || null], // a bare "Fairview" names no other place
      targets: () => [`${P.city}, ${P.state}, United States`, `${P.city}, ${P.stateAbbr}`] },
    // County lists read "Greene, NJ". Only the user's county in their state is picked. Before "state": Oracle names the
    // County field region1 (and State region2), so the state rule used to fill County with "Essex, NJ".
    { id: "county", re: /\bcounty\b/, text: () => P.county,
      choose: [(opts) => !P.county ? null : opts.find((o) => new RegExp("^" + P.county + "(?: county)?\\b", "i").test(o.label) &&
        new RegExp("\\b(" + P.state + "|" + P.stateAbbr + ")\\b", "i").test(o.label)) ||
        opts.find((o) => simple(o.label).replace(/ county$/, "") === simple(P.county)) || null] },
    // exact names only: "United States" must never become "United States Minor Outlying Islands" (no fuzzy
    // fallback either). Before "state": Oracle's "Employer Country / Region" matched the state rule's "region".
    { id: "country", re: /\bcountry\b/, text: () => P.country, exact: true, choose: [(opts) => opts.find((o) => countryName(o.label)) || null] },
    { id: "state", re: /\bstate\b|province|address-level1|region/, text: () => P.state },
    // "ZIP Code Extension" is the +4 part: the user has none, so it stays empty (it once got the whole ZIP).
    { id: "zip extension", re: /(?:zip|postal)[\s_-]*(?:code)?[\s_-]*(?:extension|ext\b|suffix|\+ ?4|plus ?4)/, text: () => "" },
    // ZIP lists (Oracle) read "07990, Fairview, Greene, NJ": the user's ZIP in their town first, then any with their ZIP.
    { id: "zip", re: /zip|postal/, text: () => P.zip,
      choose: [(opts) => { const z = new RegExp("^\\s*" + P.zip + "\\b"); const mine = opts.filter((o) => z.test(o.label));
        return mine.find((o) => new RegExp("\\b" + P.city + "\\b", "i").test(o.label)) || mine[0] || null; }] },
    { id: "linkedin", re: /linkedin/, text: () => P.linkedin },

    // The user is a US citizen (answers.md). Another country's citizenship, dual or "any other country" goes to review.
    { id: "citizenship", re: /citizen/, not: /\b(?:canad|mexic|brit|u\.?k\.?\b|united kingdom|england|india|chin|german|french|france|europ|e\.?u\.?\b|austral|japan|korea|singapor|irish|ireland|hong kong|dual|other (?:country|countries|than)|another country|any country|non-?(?:u\.?s|citizen))/, choose: [/^yes/i, /u\.?s\.? citizen|united states citizen/i], guess: true },
    { id: "relocate", re: /relocat/, choose: YES },
    // The employment type wanted is the posting's own (Belvedere, 2026-12-13: "Internship" was given on a full-time
    // role): an internship posting gets Internship, a full-time one Full-time; one that says neither is left for the user.
    { id: "employment type", re: /\b(?:type of employment|employment type|position type|job type|type of (?:position|job|role))\b/, guess: true,
      choose: [(opts) => { const t = postingType(); if (!t) return null;
        return opts.find((o) => (t === "intern" ? /\bintern|co-?op/i : /^full[\s-]?time|\bregular\b|\bpermanent\b/i).test(o.label)) || null; }],
      text: () => ({ intern: "Internship", fulltime: "Full-time" })[postingType()] || "" },
    { id: "preferred location", re: /preferred (work |office )?location|which (office|location)|location preference|office location|desired location/, choose: [/new york/i, /new jersey/i, /philadelphia/i], text: () => "New York, NY", guess: true },
    // Always decline talent communities and job alerts. Kept above the in-person rule: these blurbs
    // often mention "in-person events".
    { id: "talent community", re: /talent (community|network|pool)|job alert|keep me (active|informed)|future (opportunit|position)/, choose: [/only consider me|do not|don'?t|^no\b/i] },
    { id: "in-person / office", re: /in.?person|on.?site|work from (the|an|our) office|hybrid/, choose: YES, guess: true },
    { id: "interviewed or applied before", re: /(ever )?(interviewed|applied) (at|with|to|for)/, choose: NO, guess: true },
    { id: "driver's license", re: /driver/, choose: YES },
    { id: "CPA", re: /\bcpa\b|certified public accountant/, choose: NO },
    { id: "40 hrs/week", re: /40 hours|forty hours|full.?time hours/, choose: YES },
    { id: "office travel", re: /travel/, choose: [/100|any|all|unlimited|yes/i], guess: true },
    { id: "age 18+", re: /18 years|at least 18|legal age/, choose: YES, guess: true },
    { id: "relatives at company", re: /relative|related to|family member|friend.*(employed|work)/, choose: NO },
    { id: "conflict of interest", re: /conflict of interest/, choose: NO },
    { id: "restrictive contract", re: /non.?compete|restrictive (covenant|contract|agreement)|(?:contract|agreement).*(prevent|restrict|limit)/, choose: NO },
    // No for the applicant (volunteering is not government employment) and No for their
    // immediate family, for any "employed ... by a government / government-owned entity" question (Maersk's wording:
    // "employed within the last 3 years by a government or a government-owned entity")
    { id: "government employee", re: /government (?:employee|official|employment)|(?:employ|work)\w*\b[^?]*\bgovernment\b/, choose: NO },
    { id: "worked here before", re: /(previous|former|ever).*(employ|work).*(us|company|here)|have you (ever )?worked (for|at)|have you ever been employed by|have you ever (performed services|interned) (for|at|with)/, choose: NO },

    // education
    // Specific application questions must precede generic degree and university fields.
    { id: "penultimate or final year", re: /penultimate\s+or\s+(last|final)\s+year|\bjunior\s+or\s+senior\b/, text: () => "Yes", choose: YES },
    { id: "GPA", re: /gpa|grade point|overall result/, text: () => String(P.gpa), choose: [rangeContaining(P.gpa), new RegExp(escRe(String(P.gpa || "")) || "$^")] },
    { id: "highest education", kinds: ["choice"], re: /highest.*(education|degree|level)/, text: () => P.degree },
    { id: "is this your highest", re: /is this your highest/, choose: YES },
    { id: "degree", re: /degree/, text: () => P.degree },
    // The major is exactly the profile's: only the option named exactly that is picked, never a
    // look-alike ("Applied Finance" for "Finance"), and Claude never guesses another one.
    // "major" as a word only: Maersk's government question says "majority ownership" (2026-12-14) and got the major rule
    { id: "major", re: /\bmajors?\b|field of study|discipline/, text: () => P.major, exact: true,
      choose: [(opts) => opts.find((o) => simple(o.label) === simple(P.major)) || null] },
    // The college or school WITHIN the university is a different question from the university itself.
    { id: "college within university", re: /(college|school) (within|inside|of) (the |your )?university|which (college|school) (at|within|in) |academic (college|unit|school)|(college|school) of enrollment/, text: () => P.college },
    // A school list may offer the campus or the business school: match either, and the business school only with
    // the campus words, so a Newark-only business school option never beats an Eastport one.
    // Lists: only an option naming the profile's campus, never another campus of the same university.
    { id: "school", re: /school.?name|university|college|institution|\bschool\b/, text: () => P.school, exact: true,
      choose: [(opts) => schoolOption(opts)],
      targets: () => [P.school, P.college && P.campus ? `${P.college} ${P.campus}` : P.college] },
    { id: "graduation year", re: /graduat.*year|year.*graduat|grad.?year/, text: () => P.gradYear, choose: [new RegExp(P.gradYear || "$^")] },
    { id: "graduation date", re: /graduat|expected.*(completion|date)/, text: () => P.gradMonthYear, choose: [(opts) => monthYearOption(...String(P.gradMonthYear || "").split("/"))(opts), new RegExp(P.gradYear || "$^")], guess: true },

    // skills: a typeahead gets the five skills one at a time, a plain box gets the full line
    { id: "skills", re: /\bskills?\b/, not: /assess|test|certif/, multi: true, text: () => P.skillsText },

    // preferences and consents
    { id: "AI screening opt-in", re: /automated|artificial intelligence|machine learning|\bai\b/, choose: [/^yes|opt.?in|agree|consent/i] },
    { id: "communication preference", re: /communication preference|contact preference/, choose: [/sms.*email|email.*sms|text.*email|both/i, /email/i], guess: true },
    { id: "heard about us", re: /hear about|how did you (find|hear)|how you (?:first |originally )?(?:heard|learned) (?:about|of)|where (?:did )?you (find|hear|heard)|referral source|job source/, text: () => "LinkedIn" },

    // voluntary self-identification
    { id: "employee ID", kinds: ["text"], lab: /^employee\s*(id|identification|number)\b/, re: /\bemployee[\s_-]*id\b/, text: "" },
    // veteran: "no" in the profile never picks an option that says "I identify as a veteran" (even "just not a protected
    // veteran"): prefer "not a veteran", then "not a protected veteran", then a plain No.
    { id: "veteran", re: /veteran|military (?:status|service)|served in the (?:u\.?s\.? )?(?:military|armed forces)/, choose: eeoYesNo("veteran", [/^(?!.*\b(?:identify as|i am a|i'm a)\b)(?:i am |i'm )?not a veteran/i, /^(?!.*\b(?:identify as|i am a|i'm a)\b).*\b(?:not a protected veteran|am not.*veteran)/i, /\b(?:have )?(?:never|not) served\b|\bno (?:prior )?military service\b|\bnot (?:a member of|in) the (?:military|armed forces)\b/i, /^no\b/i], [/^yes\b/i, /\bprotected veteran\b/i]) },
    // Before gender: "Do you identify as transgender?" is a yes/no question, answered No.
    { id: "transgender", re: /transgender|\btrans\b|gender (?:identity )?(?:differ|same as).*(?:assigned|birth)|assigned at birth/, choose: eeoYesNo("transgender") },
    { id: "gender", re: /gender|\bsex\b/, choose: GENDER_PICK },
    // Hispanic or Latino: from the profile (eeo.hispanic).
    // Not a race question that lists Hispanic among its options (Lever, Belvedere 2026-12-13: "Race / Hispanic or
    // Latino ... White (Not Hispanic or Latino) ... Asian (Not Hispanic or Latino)" picked White): that is the race rule's.
    { id: "Hispanic/Latino", re: /hispanic|latino/, not: /\brace\b|^race|\basian\b/, choose: eeoYesNo("hispanic", [/^no\b/i, /\bnot hispanic\b/i]) },
    { id: "race / ethnicity", re: /\brace(?:\b|hispanic)|ethnic/, choose: RACE_PICK.length ? RACE_PICK : DECLINE },
    { id: "disability", re: /disabilit/, choose: eeoYesNo("disability") },
    { id: "sexual orientation", re: /sexual orientation|lgbt/, choose: DECLINE, guess: true },

    // work history: the nth Job Title field gets the nth job, and so on (rep). Location and description
    // only count inside a block that also has a Job Title and a Company (section), so an unrelated
    // "Location" question is never mistaken for one.
    { id: "job title", rep: true, lab: /^(job |position |role )title$|^position$/, text: (c, i) => workField(i, "title") },
    // A lone "Current company" / "Current title" box (not a work entry) gets today's role, not the first job listed
    { id: "current company", kinds: ["text"], outside: true, lab: /^(?:name of )?(?:your )?current (?:or most recent )?(?:company|employer|organization)(?: ?\/ ?(?:company|employer|organization))?(?: name)?$/, text: () => P.currentCompany || null },
    { id: "current title", kinds: ["text"], outside: true, lab: /^(?:your )?current (?:or most recent )?(?:(?:job |position |role )?title|position|role)$/, text: () => P.currentTitle || null },
    { id: "employer", rep: true, lab: /^(current |most recent |previous |latest )?(company|employer|organization)( name)?$/, text: (c, i) => workField(i, "company") },
    { id: "job location", rep: true, section: true, lab: /^(job |work |company )?location$/, text: (c, i) => workField(i, "location") },
    { id: "role description", rep: true, section: true, lab: /^(role |job )?(description|responsibilities)$|^description of (duties|role)$/, text: (c, i) => workField(i, "desc") },

    // pay: an hourly question gets the hourly rate, never the annual number
    { id: "hourly pay", lab: /\b(?:hourly|per hour|an hour|by the hour)\b|\/\s*h(?:ou)?r\b|\b(?:desired|expected|target|minimum)\s+(?:pay\s+)?rate\b|\bpay rate\b/,
      not: /\b(?:current(?:ly)?|most recent|previous(?:ly)?|prior|last|bonus|equity|overtime|available|availability|hours? (?:per|a) week|how many)\b/, text: hourlyValue, guess: true },
    { id: "salary", lab: /\b(?:desired|expected|minimum|target|annual)\b[^?]*\b(?:salary|pay|compensation|base)\b|\b(?:salary|pay|compensation) expectations?\b/,
      not: /\b(?:current(?:ly)?|most recent|previous(?:ly)?|prior|last|bonus|equity)\b/, text: salaryValue, guess: true },
  ];

  // Contact and address rules only apply to short labels. A long sentence that happens to mention a
  // "country" or "address" is a real question (for example visa sponsorship), not a contact field.
  const SHORT = new Set(["phone", "email", "preferred name", "first name", "middle name", "last name", "full name", "signature", "address line 1", "address line 2", "city", "state", "zip", "zip extension", "county", "country", "linkedin", "phone type", "phone country code", "phone extension"]);
  const workField = (i, key) => (P.work && P.work[i] ? P.work[i][key] : "");

  const NUMBERED_ENTRY = /^(work experience|experience|employment|education)\s*#?(\d+)$/i;
  function numberedGroupEntry(group) {
    return groupHeading(group, "h5").match(NUMBERED_ENTRY) || groupHeading(group).match(NUMBERED_ENTRY);
  }

  function experienceEntry(el) {
    for (let p = el.parentElement; p && !p.matches("form,body"); p = p.parentElement) {
      const id = automationId(p).match(/^(workExperience|education)[-_](\d+)$/i);
      const group = p.matches("[role=group]");
      const entry = (group ? numberedGroupEntry(p) : sectionHeading(p).match(NUMBERED_ENTRY)) || id;
      if (entry) return { panel: p, kind: /^education$/i.test(entry[1]) ? "edu" : "work", index: Math.max(0, Number(entry[2]) - 1) };
      if (group && ownSectionNode(p, "[data-automation-id=formField-jobTitle]") &&
          [...p.querySelectorAll("button")].some((b) => b.closest(SECTION) === p && /^delete$/i.test(b.getAttribute("aria-label") || textOf(b)))) {
        return { panel: p, kind: "work" };
      }
    }
    return null;
  }

  // A block of fields counts as a work entry (or an education entry) if it holds a Job Title and Company
  // (or a School and Degree) but is not the whole form.
  function sectionKind(el) {
    const entry = experienceEntry(el);
    if (entry) return entry.kind;
    let p = el.parentElement;
    for (let i = 0; i < 6 && p; i++, p = p.parentElement) {
      if (p.querySelectorAll("input,textarea,select").length > 14) return null; // that is the whole form, not one entry
      const t = p.textContent.toLowerCase();
      if (/(job|position|role) title/.test(t) && /(company|employer)/.test(t)) return "work";
      if (/(school|university)/.test(t) && /(degree|field of study|major)/.test(t)) return "edu";
    }
    return null;
  }
  const inWorkSection = (el) => !!el && sectionKind(el) === "work";

  // ---------- work entries ----------
  // Each work entry on the page is tied to one job in the profile. An entry that already holds a company or title
  // (Simplify, or a saved profile) keeps that job, and its blank fields are filled from the SAME job. Empty entries
  // get the remaining jobs in resume order. An entry holding a job that is not in the profile is left alone.
  const TITLE_LAB = /^(job |position |role )title$|^position$/i;
  const EMPLOYER_LAB = /^(current |most recent |previous |latest )?(company|employer|organization)( name)?$/i;
  const workInputs = (re) => deepAll(document, "input,textarea").filter((e) => usable(e) && !inHost(e) && re.test(labelOf(e)) && inWorkSection(e));
  let anchorsCache = null;
  let entryJob = null; // Map anchor -> job index (number), or null for an entry not tied to a profile job
  function workAnchors() {
    if (anchorsCache) return anchorsCache;
    let a = workInputs(TITLE_LAB);
    if (!a.length) a = workInputs(EMPLOYER_LAB);
    return (anchorsCache = a);
  }
  function refreshWorkAnchors() {
    anchorsCache = null;
    entryJob = null;
    return workAnchors();
  }
  const isBefore = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  // The anchor (title box, or company box when there are no title boxes) of the entry an element belongs to.
  function anchorOf(el) {
    const anchors = workAnchors();
    if (!anchors.length) return null;
    if (anchors.includes(el)) return el;
    const entry = experienceEntry(el);
    if (entry) return anchors.find((a) => entry.panel.contains(a)) || null;
    for (let p = el.parentElement, i = 0; i < 8 && p; i++, p = p.parentElement) {
      const inside = anchors.filter((a) => p.contains(a));
      if (inside.length === 1) return inside[0];
      if (inside.length > 1) { // several entries share one container: the nearest anchor before this field
        const prev = inside.filter((a) => isBefore(a, el));
        return prev.length ? prev[prev.length - 1] : inside[0];
      }
    }
    return null;
  }
  const simple = (x) => norm(x).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  // The profile's country as a list may write it: "United States", "United States of America", "USA", "US".
  const countryName = (label) => {
    const l = simple(label), c = simple(P.country);
    if (!c) return false;
    if (l === c) return true;
    return /^united states$/.test(c) && /^(united states of america|usa|u s a|us|u s)$/.test(l);
  };
  // A school option counts only with every distinctive word of the school ("northfield new eastport"), or of the
  // business school + campus: "Northfield, The State University of New Jersey-Westport Campus" never does.
  const SCHOOL_GENERIC = new Set(["the", "and", "of", "at", "in", "university", "college", "institute", "school", "state", "campus", "jersey"]);
  const schoolNamed = (label) => {
    const l = simple(label).split(" ");
    const targets = [P.school, P.college && P.campus ? `${P.college} ${P.campus}` : ""].filter(Boolean);
    return targets.some((t) => { const w = simple(t).split(" ").filter((x) => x && !SCHOOL_GENERIC.has(x)); return w.length > 0 && w.every((x) => l.includes(x)); });
  };
  const schoolOption = (opts) => {
    const o = opts.find((x) => x.label && simple(x.label) === simple(P.school)) || opts.find((x) => x.label && schoolNamed(x.label));
    return o ? { ...o, note: `matched "${o.label}"` } : null;
  };
  // A country or school list already showing another one (an earlier try, or the site's saved profile, picked
  // "United States Minor Outlying Islands" or the Westport campus) is chosen again from the profile.
  function wrongFact(rule, current, label = "") {
    if (!rule || !current) return false;
    if (rule.id === "country" && P.country) return !countryName(current);
    if (rule.id === "school" && P.school && !/high.?school|secondary/i.test(label)) return !schoolNamed(current);
    return false;
  }
  // -1: entry is empty. A number: the profile job it holds. null: it holds a job that is not in the profile.
  function jobMatching(company, title) {
    const c = simple(company), t = simple(title);
    if (!c && !t) return -1;
    const W = P.work || [];
    for (let i = 0; i < W.length; i++) {
      const wc = simple(W[i].company), wt = simple(W[i].title);
      const cOk = !!c && (c === wc || (c.length >= 4 && (wc.startsWith(c) || c.startsWith(wc))));
      const tOk = !!t && t === wt;
      if (c ? cOk : tOk) return i;
    }
    return null;
  }
  function buildEntryMap() {
    const anchors = refreshWorkAnchors();
    entryJob = new Map();
    const companies = workInputs(EMPLOYER_LAB), titles = workInputs(TITLE_LAB);
    const valOf = (list, a) => { const e = list.find((x) => anchorOf(x) === a); return e ? textAnswer(e) : ""; };
    const used = new Set(), pending = [];
    for (const a of anchors) {
      const j = jobMatching(valOf(companies, a), valOf(titles, a));
      if (j === -1) pending.push(a);
      else if (j !== null && !used.has(j)) { used.add(j); entryJob.set(a, j); }
      else entryJob.set(a, null);
    }
    const free = (P.work || []).map((_, i) => i).filter((i) => !used.has(i));
    for (const a of pending) entryJob.set(a, free.length ? free.shift() : null);
  }
  // A job index, null for an unassigned entry, or undefined for a field with no recognized entry or anchor.
  function jobFor(el) {
    // A render can replace a title input while leaving the rest of its entry in place.
    if (!entryJob || workAnchors().some((a) => !a.isConnected)) buildEntryMap();
    const a = anchorOf(el);
    if (entryJob.has(a)) return entryJob.get(a);
    if (experienceEntry(el)?.kind !== "work") return undefined;
    // New entries can also appear while the previous anchors stay connected.
    buildEntryMap();
    return entryJob.get(anchorOf(el)) ?? null;
  }

  let repCount = {};
  let uncheckedCurrent = false; // set when an "I currently work here" box was unticked this run (its end date appears late)
  let extra = []; // answers handed in by Claude for this run: [{re, text, choose}]
  // The answer bank: { key: { q, v, kind, src, at } }, learned from earlier forms (see "learning" near the end).
  let saved = {};
  const savedKey = (label) => label.toLowerCase().replace(/[^a-z0-9 ]/g, "").replace(/\s+/g, " ").trim().slice(0, 120);
  // The employer's name in a question becomes "{company}", so "Will Zoetis need to sponsor you?" also answers the same
  // question from Pfizer.
  let companyCache = null;
  const jobCompany = () => (companyCache ??= norm(currentJob().company));
  function generic(label) {
    const company = jobCompany();
    if (!company || company.length < 3) return label;
    return label.replace(new RegExp(`\\b${company.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "gi"), "{company}");
  }
  // Fuzzy lookup: the same question in other words ("authorized to work in the US" vs "legally authorized to work in
  // the United States"). Questions that differ in a negation or a number never match. Extra words on one side need
  // 80% overlap; a swapped word ("Excel" vs "SQL") needs 90%, so short questions about different things stay apart.
  const QUESTION_STOP = new Set("you your are do does did have has had will would can could please select one is be being been this that to of for with any currently if who what which how".split(" "));
  const NEGATION = /\b(?:not|no|never|without|unable|cannot|can'?t|don'?t|won'?t|isn'?t|aren'?t|doesn'?t|didn'?t|haven'?t|hasn'?t)\b/i;
  const sameWord = (a, b) => a === b || (a.length >= 6 && b.length >= 6 && a.slice(0, 6) === b.slice(0, 6));
  const questionShape = (text) => ({
    toks: matchTokens(text.replace(/\{company\}/g, " company "), "").filter((w) => !QUESTION_STOP.has(w)).map((w) => w.length > 4 ? w.replace(/s$/, "") : w),
    neg: NEGATION.test(text), nums: (text.match(/\d+(?:\.\d+)?/g) || []).sort().join(","),
  });
  function questionMatch(a, b) {
    if (a.neg !== b.neg || a.nums !== b.nums || a.toks.length < 3 || b.toks.length < 3) return 0;
    const rest = [...b.toks];
    let shared = 0;
    for (const w of a.toks) {
      const i = rest.findIndex((o) => sameWord(w, o));
      if (i >= 0) { rest.splice(i, 1); shared++; }
    }
    const score = 2 * shared / (a.toks.length + b.toks.length);
    return score >= (a.toks.length > shared && rest.length ? 0.9 : 0.8) ? score : 0;
  }
  const family = (kind) => kind === "text" ? "text" : "choice";
  const shapes = new Map();
  function savedAnswer(label, kind) {
    const exact = saved[savedKey(generic(label))] || saved[savedKey(label)];
    if (exact?.v) return { v: exact.v, note: "" };
    const me = questionShape(generic(label));
    let best = null;
    for (const [key, e] of Object.entries(saved)) {
      if (!e?.v || (e.kind && family(e.kind) !== family(kind))) continue;
      const id = key + "\n" + e.q;
      if (!shapes.has(id)) shapes.set(id, questionShape(e.q));
      const s = questionMatch(me, shapes.get(id));
      if (s && (!best || s > best.s)) best = { s, e };
    }
    return best && { v: best.e.v, note: `saved answer, ${Math.round(best.s * 100)}% match to "${best.e.q}"` };
  }
  function setSaved(obj) {
    saved = {};
    shapes.clear();
    for (const [key, e] of Object.entries(obj || {})) {
      if (typeof e === "string") saved[key] = { q: key, v: e }; // older versions stored the answer alone
      else if (e && typeof e.v === "string") saved[key] = { q: typeof e.q === "string" ? e.q : key, v: e.v, kind: e.kind, src: e.src, at: e.at,
        taught: !!e.taught, how: typeof e.how === "string" ? e.how : "" };
    }
  }
  // Answers the user taught in the teach box: they win over the fixed rules. One with "how" (an instruction like "the top of
  // the posting's hourly range") is worked out again by Claude for every job, so it is never filled from here.
  function taughtFor(label, kind) {
    const exact = saved[savedKey(generic(label))] || saved[savedKey(label)];
    if (exact?.taught && (!exact.kind || family(exact.kind) === family(kind))) return exact;
    const me = questionShape(generic(label));
    let best = null;
    for (const [key, e] of Object.entries(saved)) {
      if (!e.taught || (e.kind && family(e.kind) !== family(kind))) continue;
      const id = key + "\n" + e.q;
      if (!shapes.has(id)) shapes.set(id, questionShape(e.q));
      const sc = questionMatch(me, shapes.get(id));
      if (sc && (!best || sc > best.s)) best = { s: sc, e };
    }
    return best ? best.e : null;
  }
  // Remember focus before other form controls can move it during a fill.
  let strayShortcutFields = new WeakSet();
  function rememberShortcutField() {
    let el = document.activeElement;
    while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
    if (/^[fF]$/.test(el?.value)) strayShortcutFields.add(el);
  }
  const textAnswer = (el) => /^[fF]$/.test(el.value) && (strayShortcutFields.has(el) || el.matches(":focus")) ? "" : el.value;

  // A posting outside the US, by its site address, its JobPosting data or Lever's location line. The user's work
  // authorization is for the US only, so "the country you are applying in" is never answered for these.
  function postingAbroad() {
    if (/\.(?:uk|ca|au|ie|de|fr|nl|in|sg|hk|nz|eu)$/i.test(location.hostname)) return true;
    for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
      const country = (script.textContent.match(/"addressCountry"\s*:\s*(?:\{[^}]*"name"\s*:\s*)?"([^"]+)"/) || [])[1];
      if (country) return !/^(?:us|usa|u\.s\.a?\.?|united states(?: of america)?)$/i.test(country.trim());
    }
    return FOREIGN_WORK.test(textOf(document.querySelector(".posting-categories .location, .posting-category.location")));
  }

  // fixedOnly: only the rules in this file (no answers handed in by Claude, no answer bank).
  function matchRule(ctx, kind, fixedOnly = false) {
    const lab = ctx.label.toLowerCase();
    if (FOLLOW_UP.test(lab)) return null; // Never reuse the parent question's rule for its follow-up.
    if (kind !== "check" && WORK_ELIGIBILITY.test(lab)) {
      const place = lab.match(/\b(?:work|employment|internship|authori[sz]ation)\s+(?:in|within)\s+(.+)/)?.[1];
      if (FOREIGN_WORK.test(lab) || (place && !/^(?:the )?(?:united states\b|u\.?s\.?a?\b|this country\b|country (?:(?:in|for|to) which|where|of employment|you(?:'re| are) applying)|person\b|an? (?:office|hybrid)\b)/.test(place))) return null;
      // "the country for which you are applying" (Palantir, 2026-12-16) is the US unless the posting is abroad
      if (place && /^(?:the |this )?country\b/.test(place) && postingAbroad()) return null;
    }
    const numeric = isNumeric(ctx.el);
    if (kind === "text" && /emergency/.test(ctx.hay) && /name|nickname/.test(ctx.hay)) return null;
    if (kind !== "check" && !fixedOnly) {
      for (const a of extra) if (a.re.test(ctx.label)) return { id: "answer from Claude", text: () => a.text, choose: a.choose || [a.text] };
      const t = taughtFor(ctx.label, kind);
      if (t) return t.how ? null : { id: "your answer", text: () => t.v, choose: [t.v] };
    }
    // An education entry's place is the school's, not the user's home (Dayforce, 2026-12-13: the school's City got
    // "Fairview"): its city is the campus town; street, ZIP and county are left alone.
    // A references section asks about someone else: never the user's own name, email or phone (Dayforce, 2026-12-13:
    // the reference's First Name, Email and Phone got the user's)
    if (inReferences(ctx.el)) return null;
    const eduPlace = /education|school/i.test((ctx.el.id || "") + " " + (ctx.el.name || "")) || sectionKind(ctx.el) === "edu";
    for (const r of RULES) {
      if (eduPlace && r.id === "city" && r.re.test(ctx.hay)) return P.campus ?
        { id: "school city", text: () => P.campus, choose: [(opts) => opts.find((o) => simple(o.label).startsWith(simple(P.campus))) || null] } : null;
      if (eduPlace && ["zip", "county", "address line 1", "address line 2"].includes(r.id)) continue;
      if (SHORT.has(r.id) && lab.length > 70) continue;
      if (numeric && NAME_RULES.has(r.id)) continue;
      if (r.section && !inWorkSection(ctx.el)) continue;
      if (r.outside && inWorkSection(ctx.el)) continue;
      if (r.kinds ? !r.kinds.includes(kind) : kind === "check") continue; // only consent rules may tick a box
      if (r.contact && NOCONTACT.test(lab)) continue;
      if (r.not && r.not.test(lab)) continue;
      if (r.id === "phone extension") {
        const parts = ctx.parts.map((part) => words(part).toLowerCase());
        const id = words(automationId(ctx.el)).toLowerCase();
        if (!parts.some((part) => /\b(?:file|upload|attachment|document)s?\b/.test(part)) &&
            (parts.some((part) => r.re.test(part)) || /\bextension\b/.test(id))) return r;
        continue;
      }
      if ((r.re && r.re.test(ctx.hay)) || (r.lab && r.lab.test(lab))) return r;
    }
    if (kind !== "check" && !fixedOnly && lab.length >= 4) {
      const hit = savedAnswer(ctx.label, kind);
      if (hit) return { id: "saved answer", text: () => hit.v, choose: [hit.v], guess: true, note: hit.note };
    }
    return null;
  }

  // ---------- dates ----------
  const MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];
  // Options that name months and years in words or ranges: "May/June 2028", "December 2027/January 2028", "Spring 2028",
  // "05/2028". Months with no year of their own take the next year named. The option holding month+year wins;
  // else the nearest one within 2 months, as a guess.
  const SEASONS = { spring: [3, 4, 5], summer: [6, 7, 8], fall: [9, 10, 11, 12], autumn: [9, 10, 11, 12], winter: [12, 1, 2] };
  function monthYears(label) {
    const out = [], pending = [];
    const re = /\b(\d{1,2})\s*\/\s*(\d{4})\b|\b(\d{4})\b|\b([a-z]{3,9})\b/gi;
    let m;
    while ((m = re.exec(label))) {
      if (m[1]) { out.push([Number(m[1]), Number(m[2])]); continue; }
      if (m[3]) { const y = Number(m[3]); for (const mo of pending.splice(0)) out.push([mo, mo === 12 && pending.season === "winter" ? y - 1 : y]); continue; }
      const w = m[4].toLowerCase();
      const i = MONTH_NAMES.findIndex((n) => n === w || (w.length >= 3 && n.slice(0, 3) === w) || (w === "sept" && n === "september"));
      if (i >= 0) pending.push(i + 1);
      else if (SEASONS[w]) { pending.push(...SEASONS[w]); if (w === "winter") pending.season = "winter"; }
    }
    return out;
  }
  function monthYearOption(mm, yyyy) {
    const want = Number(yyyy) * 12 + Number(mm) - 1;
    return (opts) => {
      if (!(want > 0)) return null;
      let best = null, bestGap = 3;
      for (const o of opts) {
        for (const [mo, y] of monthYears(o.label)) {
          const gap = Math.abs(y * 12 + mo - 1 - want);
          if (gap === 0) return o;
          if (gap < bestGap) { bestGap = gap; best = o; }
        }
      }
      return best ? { ...best, guess: true, note: `nearest to ${mm}/${yyyy}: ${best.label}` } : null;
    };
  }
  let dateCount = {}, lastDatePart = {}, dateGroups = new WeakMap();
  const DATE_PART = new Map([["mm", "month"], ["month", "month"], ["dd", "day"], ["day", "day"], ["yyyy", "year"], ["year", "year"]]);
  const DATE_SEGMENT = /^dateSection(Month|Day|Year)(?:-input)?$/i;
  const BIRTH_DATE = /\bdate of birth\b|\bbirth\s*date\b|\bbirthday\b|\bdob\b/i;
  const SIGNATURE_DATE = /\bsignature\b|\bsigned\b|\be.?sign\b|\bself.?identif|\bvoluntary disclosures?\b/i;
  // A question that asks for today's date (S&P Global's HiredScore notice, 2026-12-13: "Enter today's date below to
  // confirm that you have read ..."): answered like a signature date, with today.
  const TODAY_DATE = /\btoday\W{0,2}s date\b|\btoday's date\b|\bcurrent date\b|\bdate (?:of )?today\b/i;
  // Workday's date widget labels its group with screen-reader text ("current value is MM/DD/YYYY"): not a question.
  const DATE_ASSIST = /\s*\bcurrent value is\b.*$/i;
  const DATE_FORMAT = /^(?:mm|dd|yyyy|month|day|year)(?:\s*[\/-]\s*(?:mm|dd|yyyy|month|day|year))*$/i;
  const dateName = (raw) => {
    const t = cleanLabel(norm(raw).replace(DATE_ASSIST, ""));
    return questionLabel(t) && !DATE_FORMAT.test(t) && !/^date$/i.test(t) ? t : "";
  };
  // The question of a Workday date widget when no group around it names it: the field's own label, legend or
  // rich text (often wrapped in a div, so not a direct child), else a text block just above the widget.
  function dateQuestion(el, field) {
    for (const scope of [field, el.closest("fieldset")]) {
      if (!scope) continue;
      for (const n of scope.querySelectorAll("legend, label, [data-automation-id*=richText i], [id$=-label i]")) {
        if (n.contains(el) || n.closest("[data-automation-id=dateInputWrapper]")) continue;
        const t = dateName(textOf(n));
        if (t) return { text: t, raw: textOf(n) };
      }
    }
    for (let p = el.parentElement, i = 0; p && p !== document.body && i < 6; p = p.parentElement, i++) {
      if (p.querySelectorAll("input,select,textarea").length > 3) break;
      for (let s = p.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.querySelector("input,select,textarea,button")) break;
        const t = dateName(textOf(s));
        if (t && t.length < 400) return { text: t, raw: textOf(s) };
      }
    }
    return null;
  }
  // "When will you be available for full-time employment?": the month after graduation.
  const FULL_TIME_START = (q) => /\bfull[-\s]?time\b/i.test(q) && /\bavailab|\bstart|\bbegin/i.test(q);
  const dateWhich = (s) => /\b(start|from|begin\w*)\b/i.test(s) ? "start" :
    /graduat|completion|\bexpected\b/i.test(s) ? "grad" : /\b(end|until)\b|^to\b/i.test(s) ? "end" : null;

  function isBirthDate(el, label) {
    if (BIRTH_DATE.test(words([label, el.id, el.name, el.autocomplete, automationId(el)].join(" "))) || /^bday(?:-|$)/.test(el.autocomplete || "")) return true;
    const field = workdayField(el);
    for (let p = el.parentElement; p && !p.matches("form,body"); p = p.parentElement) {
      if (p !== field && !p.matches("fieldset,[role=group],[data-automation-id^=dateSection]")) continue;
      if (BIRTH_DATE.test(words([groupLabel(p), automationId(p), p.id].join(" ")))) return true;
      if (p === field) break;
    }
    return false;
  }

  function dateInfo(el, label) {
    const ph = (el.placeholder || "").toLowerCase(), al = (el.getAttribute("aria-label") || "").toLowerCase(), t = (el.type || "").toLowerCase(), lab = label.toLowerCase();
    const segment = automationId(el).match(DATE_SEGMENT);
    let part = DATE_PART.get(lab) || DATE_PART.get(ph) || DATE_PART.get(al.split(/\s+/)[0]);
    if (segment) part = segment[1].toLowerCase();
    else if (t === "date") part = "full-iso";
    else if (t === "month") part = "full-month";
    else if (/mm\s*[\/-]\s*dd/.test(ph || lab)) part = "full-day";
    else if (/mm\s*[\/-]\s*yyyy/.test(ph)) part = "full";
    // "End date month" / "Start date year": one part of a date split over separate boxes (Greenhouse education).
    else if (!part && /\b(?:date|start|end|from|to|graduation)\b.*\b(month|year|day)\s*\*?$/.test(lab)) part = lab.match(/\b(month|year|day)\s*\*?$/)[1];
    // A number box can only hold one part (Greenhouse "End date year" is type=number): never "05/2028".
    else if (!part && t === "number" && /\bdate\b|\b(?:start|end|from|to|graduation)\b/.test(lab)) part = /\bmonth\b/.test(lab) ? "month" : /\bday\b/.test(lab) ? "day" : "year";
    else if (!part && (/\bdate\b/.test(lab) || /^(from|to|start|end)$/.test(lab))) part = "full";
    if (!part) return null;

    const field = workdayField(el);
    let question = !segment && !DATE_PART.has(lab) && label ? label : "";
    let which = dateWhich(question), group = null, required = isRequired(el);
    let isSignature = SIGNATURE_DATE.test(words([question, el.id, el.name].join(" ")));
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const id = words(automationId(p).replace(/^formField-/, ""));
      isSignature ||= SIGNATURE_DATE.test([id, sectionHeading(p)].join(" "));
      const isField = p === field || p.matches("fieldset,[role=group],[data-automation-id^=dateSection]");
      // Look outside the widget for a signature section, but keep question labels and required state local.
      if (group === field && group) continue;
      if (!field && p.querySelectorAll("input,select,textarea").length > 3 && !isField) continue;
      const raw = groupLabel(p).replace(DATE_ASSIST, "");
      const name = dateName(raw);
      if (isField || dateWhich(name)) {
        group = p;
        required ||= p.getAttribute("aria-required") === "true" || REQUIRED_MARK.test(raw || "");
        if (!question && name && !DATE_PART.has(name.toLowerCase()) && name !== label) question = name;
        which ||= dateWhich(name) || dateWhich(id);
        isSignature ||= SIGNATURE_DATE.test(name);
      }
    }
    if (!question && segment) {
      const q = dateQuestion(el, field);
      if (q) {
        question = q.text;
        which ||= dateWhich(question);
        required ||= REQUIRED_MARK.test(norm(q.raw).replace(DATE_ASSIST, ""));
      }
    }
    if (!question && field) question = words(automationId(field).replace(/^formField-/, ""));
    const entry = experienceEntry(el);
    const section = which && (entry?.kind || sectionKind(el));
    let kind = "unanswered";
    if (section && which) kind = section;
    else if (!which && FULL_TIME_START(question)) kind = "fulltime";
    else if (!which && (isSignature || TODAY_DATE.test(question))) kind = "signature";
    else if (which === "grad" && (!segment || /graduat/i.test(question))) kind = "edu";
    else if (!segment && !which && !group && !isSignature && !part.startsWith("full") && !DATE_PART.has(ph)) return null;
    const reportLabel = segment ? `${question || "Date"} (${part})` : label;
    // "If you do not know the exact date, select the first of the month": day 01 is the answer, not a guess.
    const firstOfMonth = /\bfirst (?:day )?of the\b.*\bmonth\b/i.test(question);
    return { part, which, kind, group, entry, required, firstOfMonth, label: reportLabel };
  }
  function dateIndex(info) {
    if (info.kind === "edu" && info.entry) return info.entry.index;
    const key = info.kind + "-" + info.which;
    if (info.group && dateGroups.has(info.group)) return dateGroups.get(info.group);
    let n = dateCount[key] == null ? -1 : dateCount[key];
    if (info.group || !(info.part === "day" && lastDatePart[key] === "month") && !(info.part === "year" && /month|day/.test(lastDatePart[key] || ""))) n++;
    dateCount[key] = n;
    lastDatePart[key] = info.part;
    if (info.group) dateGroups.set(info.group, n);
    return n;
  }
  // The date to enter, or null to leave blank. Education start is blank unless the form requires it (then 2025).
  function dateValues(info, idx, required) {
    if (info.kind === "signature") {
      const now = new Date();
      const month = String(now.getMonth() + 1).padStart(2, "0"), day = String(now.getDate()).padStart(2, "0");
      return { month, day, year: String(now.getFullYear()) };
    }
    if (info.kind === "work") {
      if (idx == null) return null;
      const w = P.work && P.work[idx];
      const src = w && (info.which === "start" ? w.start : !w.current && w.end);
      if (!src) return null;
      const [month, year] = src.split("/");
      return { month, year };
    }
    if (idx > 0) return null;
    if (info.kind === "fulltime") {
      const [gm, gy] = P.gradMonthYear.split("/").map(Number);
      const m = gm % 12 + 1, y = gy + (gm === 12 ? 1 : 0);
      return { month: String(m).padStart(2, "0"), day: "01", year: String(y) };
    }
    if (info.which === "start") return required ? { month: "09", year: P.collegeStartYear, guess: true } : null;
    const [month, year] = P.gradMonthYear.split("/");
    return info.firstOfMonth ? { month, day: "01", year } : { month, year };
  }
  function dateText(info, v) {
    if (info.part === "month") return v.month;
    if (info.part === "day") return v.day || "01";
    if (info.part === "year") return v.year;
    if (info.part === "full-iso") return `${v.year}-${v.month}-${v.day || "01"}`;
    if (info.part === "full-month") return `${v.year}-${v.month}`;
    if (info.part === "full-day" || info.kind === "signature") return `${v.month}/${v.day || "01"}/${v.year}`;
    return `${v.month}/${v.year}`;
  }
  function dateWants(info, v) {
    if (info.part === "year") return [v.year];
    if (info.part === "day") return [new RegExp("^0?" + Number(v.day || "01") + "$")];
    if (info.part !== "month") return [dateText(info, v), monthYearOption(v.month, v.year)];
    const n = parseInt(v.month, 10);
    return [new RegExp("^0?" + n + "$"), new RegExp("^" + MONTH_NAMES[n - 1].slice(0, 3), "i")];
  }

  // ---------- options for each kind of choice control ----------
  const optionsOfSelect = (el) => [...el.options].map((o) => ({ el: o, label: norm(o.text), value: o.value }));
  const enabledOption = (o) => !o.el.disabled && !o.el.closest("optgroup:disabled");
  const selectedText = (el) => [...el.selectedOptions].filter((o) => o.value && !PLACEHOLDER.test(norm(o.text))).map((o) => norm(o.text)).join(", ");
  // With nested <label> wrappers a radio can list several labels. The right one wraps only this radio.
  const tightLabel = (r) => [...(r.labels || [])].find((l) => l.querySelectorAll("input").length <= 1) || null;
  function radioLabel(r) {
    const l = tightLabel(r);
    if (l) return ownText(l);
    return norm(r.getAttribute("aria-label") || (r.nextSibling && r.nextSibling.textContent) || r.value);
  }
  function radioQuestion(radios) {
    const c = radios[0].closest("fieldset,[role=radiogroup],[role=group]");
    // Raw text keeps the "*" so the required mark is still seen; only real question text counts.
    let mark = "";
    if (c) {
      const lg = c.querySelector("legend");
      const lgText = lg ? textOf(lg) : "";
      if (questionLabel(lgText)) return lgText;
      const lb = c.getAttribute("aria-labelledby");
      const lbText = lb ? norm(lb.split(/\s+/).map((id) => textOf(document.getElementById(id))).join(" ")) : "";
      if (questionLabel(lbText)) return lbText;
      mark = REQUIRED_MARK.test(lgText + " " + lbText) ? " *" : "";
    }
    let p = radios[0].parentElement;
    while (p && radios.some((r) => !p.contains(r))) p = p.parentElement;
    // The question text is whatever is left in the group's container once the option labels are removed.
    // If nothing is left, step out one level, but never into a container that holds other controls.
    for (let hop = 0; p && hop < 4; hop++) {
      let full = norm(p.textContent);
      for (const r of radios) full = full.replace(radioLabel(r), "");
      full = norm(full);
      if (questionLabel(full)) return full;
      if (REQUIRED_MARK.test(full)) mark = " *";
      const up = p.parentElement;
      if (!up || up.querySelectorAll("input,select,textarea").length > radios.length) break;
      p = up;
    }
    // Still nothing: the question is a paragraph just above the options (Intuit's talent community question).
    for (let box = p, hop = 0; box && hop < 3; box = box.parentElement, hop++) {
      for (let s = box.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.querySelector("input,select,textarea,button")) break;
        const t = textOf(s);
        if (questionLabel(t) && t.length < 600) return t + (REQUIRED_MARK.test(t) ? "" : mark);
      }
    }
    return mark.trim();
  }
  // Workday "prompt": a search box whose choices become chips ("pills", data-automation-id=selectedItem) in its
  // container. A chip holds a promptOption too, so chips must never be read as options of an open list.
  const PILL_SEL = "[data-automation-id=selectedItem], [data-automation-id=selectedItemList]";
  const OPTION_SEL = "[role=option], [data-automation-id=promptOption]";
  function promptBox(el) {
    if (el.tagName !== "INPUT") return null;
    const tagged = el.getAttribute("data-uxi-widget-type") === "selectinput" || el.getAttribute("data-automation-id") === "searchBox";
    let p = el.parentElement;
    for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
      // Stop at a container holding other fields first: a whole Education panel also holds the School prompt's
      // icon, and its year boxes must not be taken for that prompt.
      if (p.querySelectorAll("input:not([type=hidden]),select,textarea,button[aria-haspopup]").length > 1) break;
      if (p.getAttribute("data-automation-id") === "multiSelectContainer" || p.querySelector("[data-automation-id=promptIcon]")) return p;
    }
    return tagged ? workdayField(el) || el.parentElement : null;
  }
  // Chips: the selectedItem rows (their list wrapper would repeat the same text).
  const pills = (box) => {
    if (!box) return [];
    const items = [...box.querySelectorAll("[data-automation-id=selectedItem]")];
    return (items.length ? items : [...box.querySelectorAll(PILL_SEL)]).filter(visible).map(textOf).filter(Boolean);
  };
  const REACT_CONTROL = "[class*='__control'],[class$='-control']";
  const reactControl = (el) => el.closest(REACT_CONTROL);
  const REACT_VALUE = "[class*='single-value'],[class*='singleValue'],[class*='multi-value__label'],[class$='-multiValue']";
  const countryControl = (el) => el.closest(".iti__selected-country,.iti__selected-flag") || el.querySelector(".iti__selected-country,.iti__selected-flag");
  const MENU_SEL = "[role=listbox], [class*='__menu'], [class$='-menu'], [data-automation-id=activeListContainer]";
  const NO_OPTIONS = /^no (?:options|results)(?: found| available)?[.!]?$/i;
  const NOTICE_SEL = "[role=status], [aria-live], [class*=no-options], [class*=noOptions]";
  const available = (el) => visible(el) && !inHost(el) && !el.closest(PILL_SEL + ",[hidden],[aria-hidden=true],.iti__hide") &&
    el.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) !== false;

  function reactValueNodes(el) {
    const control = reactControl(el);
    const placeholder = norm(el.getAttribute("placeholder")).toLowerCase();
    return [...(control?.querySelectorAll(REACT_VALUE) || [])].filter((node) => {
      if (!available(node) || reactControl(node) !== control || node.closest(MENU_SEL + ",[class*=__placeholder],[class$=-placeholder]")) return false;
      const value = textOf(node);
      return value && !PLACEHOLDER.test(value) && !/^(?:[-–—]+|\.{3}|…)$/u.test(value) && value.toLowerCase() !== placeholder;
    });
  }
  const reactValues = (el) => reactValueNodes(el).map(textOf);

  // Compare classes that identify an icon, such as iti__us or flag-icon-us.
  const ICON_CLASS = /^(?:iti__[a-z]{2}|(?:flag(?:-icon)?|icon)[-_]+(?!(?:flag|icon|container|wrapper|image)$)[a-z\d_-]+)$/i;
  const iconClasses = (node) => node ? [node, ...node.querySelectorAll("[class]")]
    .flatMap((part) => [...part.classList].filter((name) => ICON_CLASS.test(name))) : [];

  function menuState(el, box = promptBox(el)) {
    const root = el.getRootNode(), control = reactControl(el);
    const scope = control ? control.closest(".select-shell,.select__container") || control.parentElement : box || el.parentElement;
    const portal = !!box || (el.tagName === "BUTTON" && el.getAttribute("aria-haspopup") === "listbox");
    const before = new Set(portal ? [...root.querySelectorAll(MENU_SEL)].filter(available) : []);
    return { el, box, root, control, scope, portal, before, owners: [el, control, control && scope].filter(Boolean) };
  }

  function menuBelongs(menu, { el, root, scope, owners }) {
    if (!menu || !available(menu)) return false;
    if (!countryControl(el) && menu.closest(".iti,.iti__dropdown-content,.iti__country-list")) return false;
    for (let node = menu; node && node !== scope && node !== document.body; node = node.parentElement) {
      if (!node.id) continue;
      const id = CSS.escape(node.id);
      const refs = [...root.querySelectorAll(`[aria-controls~="${id}"],[aria-owns~="${id}"]`)];
      if (refs.length && !refs.some((owner) => owners.includes(owner))) return false;
    }
    return true;
  }

  function menusFor(state) {
    const { el, box, root, control, scope, portal, before, owners } = state;
    const belongs = (menu) => menuBelongs(menu, state);
    const linked = owners.flatMap((owner) => ["aria-controls", "aria-owns"].flatMap((attr) =>
      (owner.getAttribute(attr) || "").split(/\s+/).filter(Boolean).map((id) => root.getElementById(id))));
    const direct = linked.filter(belongs);
    if (direct.length) return direct;
    const sibling = el.nextElementSibling;
    if (!control && sibling?.matches(MENU_SEL) && belongs(sibling)) return [sibling];
    if (scope && !scope.matches("body,html,form")) {
      const singleControl = control && scope.querySelectorAll(REACT_CONTROL).length === 1;
      const local = [...scope.querySelectorAll(MENU_SEL)].filter((menu) => {
        if (!belongs(menu)) return false;
        if (control) {
          const shell = menu.closest(".select-shell,.select__container");
          return control.contains(menu) || singleControl && (!shell || shell === scope) &&
            (menu.parentElement === control.parentElement || shell === scope);
        }
        return box || menu === el.nextElementSibling || el.contains(menu);
      });
      if (local.length) return local;
    }
    // Workday can put a fresh list at the end of the document instead of declaring a relationship.
    if (portal && !control) {
      const opened = [...root.querySelectorAll(MENU_SEL)].filter((menu) => !before.has(menu) && belongs(menu) &&
        (box || workdayField(el) || menu.closest("[data-automation-id=activeListContainer]")));
      if (opened.length) return [opened[opened.length - 1]];
    }
    return [];
  }

  function menuResult(state) {
    const menus = menusFor(state), nodes = new Set(), owned = new Map();
    let notice = null;
    for (const menu of menus) {
      for (const node of menu.querySelectorAll(OPTION_SEL + ", li")) {
        const list = node.closest(MENU_SEL) || menu;
        if (!owned.has(list)) owned.set(list, menus.includes(list) || menuBelongs(list, state));
        if (owned.get(list) && available(node) && !node.querySelector(OPTION_SEL)) nodes.add(node);
      }
      notice ||= [menu, ...menu.querySelectorAll(NOTICE_SEL)].find((node) =>
        menuBelongs(node.closest(MENU_SEL) || menu, state) && available(node) && NO_OPTIONS.test(textOf(node)));
    }
    const options = [];
    for (const el of nodes) {
      const label = textOf(el);
      if (NO_OPTIONS.test(label)) notice ||= el;
      else if (el.getAttribute("aria-disabled") !== "true") options.push({ el, label });
    }
    return { menus, options, notice };
  }
  const listOptions = (state) => menuResult(state).options;

  function comboMenuOpen(state) {
    return (state.control && state.el.getAttribute("aria-expanded") === "true") || menusFor(state).length > 0;
  }

  function openComboFlyout(state) {
    if (comboMenuOpen(state)) return false;
    const { el, box, control, scope } = state;
    const toggle = 'button[aria-label="Toggle flyout"]';
    const icon = '[class*="dropdown-indicator"], [class$="-indicatorContainer"], [data-automation-id=promptIcon]';
    const indicatorScope = control ? scope : box;
    const indicators = indicatorScope ? [...indicatorScope.querySelectorAll(toggle), ...indicatorScope.querySelectorAll(icon)] :
      [el.nextElementSibling, el.previousElementSibling].filter((node) => node?.matches(`${toggle}, ${icon}`));
    const indicator = indicators.find((node) => {
      if (!available(node)) return false;
      if (!control || reactControl(node) === control) return true;
      return !reactControl(node) && (node.previousElementSibling === control || node.nextElementSibling === control ||
        scope.querySelectorAll(REACT_CONTROL).length === 1);
    });
    if (!indicator) return false;
    realClick(indicator);
    return true;
  }

  async function openCombo(state, searchable = false) {
    const { el } = state;
    const options = () => listOptions(state);
    const existing = options();
    if (existing.length) return existing;
    if (comboMenuOpen(state)) return searchable ? existing : (await waitFor(options)) || [];
    // Scripted mouse events need explicit focus for React's mousedown handler.
    el.focus();
    realClick(el);
    let opts = await waitFor(options, 12, 12);
    if (opts) return opts;
    el.focus();
    for (const t of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(t, { key: "ArrowDown", code: "ArrowDown", keyCode: 40, bubbles: true, cancelable: true }));
    opts = await waitFor(options, 12, 12);
    if (opts) return opts;
    const toggled = openComboFlyout(state);
    if (searchable && !toggled) return [];
    return (await waitFor(options, searchable ? 25 : 1500)) || [];
  }

  function queryLadder(value) {
    const plain = punctuationFree(value);
    const distinctive = plain.split(" ").filter((word) => {
      const key = word.toLowerCase();
      return !STOPWORDS.has(key) && !INSTITUTION_WORDS.has(ABBREVIATIONS[key] || key);
    });
    const first = distinctive[0] || "";
    return [...new Set([value, plain, distinctive.join(" "), first, Array.from(first).slice(0, 4).join("")].filter(Boolean))];
  }

  function searchResult(state, previous, consumed) {
    let cleared = !previous.options.length && !previous.notice;
    return new Promise((resolve) => {
      const finish = (result) => { observer.disconnect(); clearTimeout(timeout); resolve(result); };
      const check = (mutations = []) => {
        if (consumed?.()) { finish(null); return; }
        const next = menuResult(state);
        cleared ||= !next.options.length && !next.notice;
        const updated = next.options.length !== previous.options.length ||
          next.options.some((o, i) => o.el !== previous.options[i]?.el || o.label !== previous.options[i]?.label);
        const newNotice = next.notice && (cleared || next.notice !== previous.notice ||
          mutations.some((m) => m.type !== "attributes" && next.notice.contains(m.target)));
        if ((next.options.length && (cleared || updated)) || newNotice) finish(next);
      };
      const observer = new MutationObserver(check);
      observer.observe(state.root, { subtree: true, childList: true, attributes: true, characterData: true });
      const timeout = setTimeout(() => finish(null), 1500);
      check();
    });
  }

  async function searchChoices(state, value, choose, consumed) {
    const { el, box } = state;
    for (const query of queryLadder(value)) {
      const previous = menuResult(state);
      setNative(el, query, false);
      if (box) pressEnter(el);
      if (consumed?.()) return null;
      openComboFlyout(state);
      let result = await searchResult(state, previous, consumed);
      if (consumed?.()) return null;
      const word = simple(query).split(" ")[0];
      if (box && word && result && !result.options.some((o) => simple(o.label).includes(word))) {
        // Workday's prompt can answer the first Enter with its alphabetical list (the first 100 entries) and
        // search only on the next one (S&P Global, 2026-12-13: Field of Study never reached "FINANCE")
        pressEnter(el);
        result = (await searchResult(state, result, consumed)) || result;
        if (consumed?.()) return null;
      }
      if (result && result.options.length) result = await settledResult(state, result);
      const option = result && choose(result.options);
      if (option) return option;
    }
    return null;
  }
  // Search results can arrive a few rows at a time (Workday's Field of Study showed "APPLIED FINANCE", "BUSINESS
  // FINANCE" first and "FINANCE" a moment later, S&P Global 2026-12-13): wait until the rows stop changing.
  async function settledResult(state, result) {
    const key = (r) => r.options.map((o) => o.label).join("\n");
    let last = key(result), since = Date.now();
    const t0 = Date.now();
    while (Date.now() - t0 < 2000) {
      await sleep(100);
      const next = menuResult(state);
      if (key(next) !== last) { last = key(next); since = Date.now(); result = next.options.length ? next : result; }
      else if (Date.now() - since >= 400) break;
    }
    return result;
  }

  function countryValue(el) {
    const control = countryControl(el);
    if (!control) return "";
    // The selected country often has no visible name: only a flag and a shared dial code.
    return norm(control.getAttribute("title") || control.getAttribute("aria-label") || el.getAttribute("title"));
  }
  // Ant Design's select (Dayforce, 2026-12-13) keeps its search input empty and shows the choice in a separate item
  const antValue = (el) => {
    const sel = el.closest && el.closest(".ant-select");
    return sel ? norm([...sel.querySelectorAll(".ant-select-selection-item")].map((x) => x.getAttribute("title") || textOf(x)).join(", ")) : null;
  };
  const comboValue = (el, box) => box ? pills(box).join(", ") : antValue(el) != null ? antValue(el) : countryControl(el) ? countryValue(el) :
    reactControl(el) ? reactValues(el).join(", ") : norm(el.tagName === "INPUT" ? textAnswer(el) : textOf(el));
  const comboAnswer = (el, box) => {
    const value = comboValue(el, box);
    return /^(select|choose)/i.test(value) ? "" : value;
  };
  function scrollParent(n) {
    for (let p = n; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      if (/(auto|scroll)/.test(getComputedStyle(p).overflowY) && p.scrollHeight > p.clientHeight + 2) return p;
    }
    return null;
  }
  // Long lists (Workday's states) only render the rows in view: scroll down until the wanted option shows.
  async function findInList(state, opts, choose) {
    let best = choose(opts);
    const scroller = (!best || best.guess) && opts.length ? scrollParent(opts[0].el.parentElement) : null;
    let bestTop = scroller?.scrollTop;
    for (let i = 0; scroller && i < 80; i++) {
      const top = scroller.scrollTop;
      scroller.scrollTop = top + Math.max(40, scroller.clientHeight - 24);
      if (scroller.scrollTop === top) break;
      scroller.dispatchEvent(new Event("scroll"));
      await sleep(50);
      const candidate = choose(listOptions(state));
      if (candidate && !candidate.guess) return candidate;
      if (candidate && (!best || candidate.score > best.score)) { best = candidate; bestTop = scroller.scrollTop; }
    }
    if (scroller && scroller.scrollTop !== bestTop) {
      scroller.scrollTop = bestTop;
      scroller.dispatchEvent(new Event("scroll"));
      await sleep(50);
      return choose(listOptions(state));
    }
    return best;
  }
  // Close the list this field opened, so the next field does not read it.
  async function closeList(state) {
    const { el } = state;
    const gone = () => !menusFor(state).length;
    if (await waitFor(gone, 25)) return;
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true }));
    if (await waitFor(gone, 50)) return;
    if (el.tagName !== "BUTTON") return;
    realClick(el); // a Workday dropdown button toggles its list
    await waitFor(gone, 300);
  }
  // Did the page keep the pick? A button shows it as its text, a prompt as a chip, a typeahead near the input.
  async function kept(el, box, label, option = null) {
    const want = label.toLowerCase();
    const optionIcons = new Set(iconClasses(option));
    // Some Workday forms draw the question again after a pick: read the field as it is now, not the old copy.
    const field = workdayField(el), fieldId = field && field.getAttribute("data-automation-id"), elId = el.id;
    const live = () => {
      if (el.isConnected) return el;
      const byId = elId && document.getElementById(elId);
      if (byId) return byId;
      const f = field && field.isConnected ? field : fieldId && document.querySelector(`[data-automation-id="${CSS.escape(fieldId)}"]`);
      return (f && f.querySelector(el.tagName === "BUTTON" ? "button[aria-haspopup]" : el.tagName.toLowerCase())) || el;
    };
    const shows = () => {
      const el = live();
      if (box) return pills(box).some((p) => p.toLowerCase().includes(want));
      const country = countryControl(el);
      if (country) {
        const code = option && option.getAttribute("data-country-code");
        if (code && /^[a-z]{2}$/i.test(code) && country.querySelector(".iti__" + code.toLowerCase())) return true;
        return simple(countryValue(el)).includes(simple(label));
      }
      if (reactControl(el)) return reactValueNodes(el).some((node) => {
        const value = textOf(node).toLowerCase();
        return want.includes(value) || value.includes(want) || iconClasses(node).some((name) => optionIcons.has(name));
      });
      const ant = antValue(el);
      if (ant != null) {   // Dayforce's Ant Design select: the flag "🇺🇸 +1" stands for "🇺🇸 +1 United States of America"
        const v = simple(ant), w = simple(label);
        return !!v && (w.includes(v) || v.includes(w));
      }
      if (el.tagName !== "INPUT") return textOf(el).toLowerCase().includes(want);
      return norm(el.value).toLowerCase().includes(want);
    };
    return !!(await waitFor(shows, box ? 1500 : 600));
  }

  // ---------- highlighting ----------
  const COLOR = { filled: "#16a34a", guessed: "#d97706", kept: "#2563eb", unmatched: "#dc2626", failed: "#dc2626", blank: "#6b7280" };
  function mark(el, status) {
    const t = el.tagName === "INPUT" && (el.type === "radio" || el.type === "checkbox") ? tightLabel(el) || el : el;
    t.style.outline = "2px solid " + COLOR[status];
    t.style.outlineOffset = "2px";
  }

  // ---------- main ----------
  const SEL = [
    "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=file]):not([type=password]):not([type=image]):not([type=reset])",
    "textarea",
    "select",
    "[role=combobox]:not(input)",
    "button[aria-haspopup=listbox]",
  ].join(",");

  // Querying also reaches into open shadow roots (web components hide their fields from document.querySelectorAll).
  function deepAll(root, sel, out = []) {
    out.push(...root.querySelectorAll(sel));
    for (const e of root.querySelectorAll("*")) if (e.shadowRoot) deepAll(e.shadowRoot, sel, out);
    return out;
  }
  const refs = new Map();
  let nextId = 1;

  // Use the closest section heading to scope entry creation, including on pages with several identical Add buttons.
  const ADD_TEXT = /^(\+\s*)?add( another)?( (work|job|employment|position))?( experience| history)?$/i;
  function addSection(b) {
    if (!usable(b) || inHost(b) || b.matches(":disabled,[aria-disabled=true]")) return null;
    if (b.tagName === "BUTTON" && b.type === "submit" && b.form) return null;
    const txt = norm(b.getAttribute("aria-label") || textOf(b));
    if (!ADD_TEXT.test(txt)) return null;
    const group = b.closest(SECTION);
    if (group) {
      const heading = groupHeading(group);
      return heading ? { section: group, heading } : null;
    }
    for (let p = b.parentElement; p && !p.matches("form,body,html"); p = p.parentElement) {
      const heading = sectionHeading(p);
      if (heading) return { section: p, heading };
    }
    return null;
  }
  const findAddWork = () => deepAll(document, "button,[role=button]").find((b) =>
    /^(?:work experience|employment(?: history)?|job history)$/i.test(addSection(b)?.heading || ""));
  // Clicks Add until every job has an entry, starting from zero entries too. Entries already holding a job that is
  // not in the profile are kept, so they count on top of the profile's jobs.
  async function addWorkEntries() {
    buildEntryMap();
    const foreign = [...entryJob.values()].filter((j) => j === null).length;
    const need = (P.work || []).length + foreign;
    let have = workAnchors().length, clicks = 0;
    const sawButton = !!findAddWork();
    while (have < need && clicks < need) {
      const btn = findAddWork();
      if (!btn) break;
      realClick(btn);
      clicks++;
      const count = await waitFor(() => {
        const found = refreshWorkAnchors().length;
        return found > have ? found : null;
      }, 1500);
      if (!count) break;
      have = count;
    }
    return { clicks, have, need, sawButton };
  }

  async function addEducationEntry() {
    if (!P.school) return;
    for (const button of deepAll(document, "button,[role=button]")) {
      const scope = addSection(button);
      if (!scope || !/^education$/i.test(scope.heading)) continue;
      if (!scope.section.matches(SECTION) && automationId(button) !== "add-button") continue;
      const hasEntry = () => !!scope.section.querySelector("[data-automation-id=formField-schoolName],[data-automation-id=formField-schoolItem]") ||
        [...scope.section.querySelectorAll("[role=group]")].some((group) => /^education$/i.test(numberedGroupEntry(group)?.[1] || ""));
      if (hasEntry()) return;
      realClick(button);
      await waitFor(hasEntry);
      return;
    }
  }

  async function run({ dry = false, answers = [], onClaudeWait } = {}) {
    const rows = [], questions = [];
    companyCache = null; // a single-page site can move to another employer's form
    let parentQuestion = null;
    const seenRadio = new Set(), seenChecks = new Set();
    strayShortcutFields = new WeakSet();
    rememberShortcutField();
    extra = answers.map((a) => ({ re: new RegExp(a.match, "i"), text: a.text, choose: a.choose }));
    refs.clear(); // drop elements from the previous run so a long multi-step form does not hold them in memory

    const phase = { start: Date.now() };   // where the time of one run goes (the speed report)
    window.__autopilotPhase = phase;
    if (!dry) {
      const a = await addWorkEntries();
      if (a.clicks) rows.push({ id: nextId++, label: "Work experience: Add button", rule: "add entries", value: String(a.clicks), status: "filled", required: false, note: `clicked Add ${a.clicks} time(s) so every job has an entry` });
      if ((a.have > 0 || a.sawButton) && a.have < a.need) rows.push({ id: nextId++, label: "Work experience", rule: "add entries", value: `${a.have} of ${a.need}`, status: "unmatched", required: false, note: `only ${a.have} work entr${a.have === 1 ? "y" : "ies"} on the page for ${a.need} jobs. Add the rest by hand if the form allows` });
      await addEducationEntry();
      rememberShortcutField(); // Adding an entry can move focus before the fields are scanned.
    }
    buildEntryMap();
    repCount = {}; dateCount = {}; lastDatePart = {}; dateGroups = new WeakMap();
    uncheckedCurrent = false;

    const isTwin = (e) => e.getAttribute("aria-hidden") === "true" && e.type !== "checkbox" && e.type !== "radio"; // hidden duplicate inputs some dropdown libraries add
    // A Workday skills box that already holds chips can hide its search input until clicked: reveal it so it is scanned.
    const skillBoxes = deepAll(document, "[data-automation-id=multiSelectContainer]").filter((c) => !inHost(c) && visible(c) &&
      /\bskills?\b/i.test(words(workdayField(c)?.getAttribute("data-automation-id") || "") + " " + textOf(workdayField(c)?.querySelector("label"))));
    if (!dry) for (const c of skillBoxes) {
      const input = c.querySelector("input:not([type=hidden])");
      if (!input || usable(input)) continue;
      // Never click the box itself: its middle may be a chip's remove button.
      const holder = c.querySelector("[data-automation-id=multiselectInputContainer]");
      if (holder && visible(holder)) realClick(holder); else { input.focus(); input.click(); }
      await waitFor(() => usable(input), 800);
    }
    phase.entries = Date.now();
    // fields a site adapter owns (claimed before this run, or filled by it before) are its alone
    const els = deepAll(document, SEL).filter((e) => !inHost(e) && !e.disabled && !isTwin(e) && usable(e) && !e.closest("[data-autopilot-adapted]"));
    phase.scan = Date.now();

    const scanned = new Set(els);
    // Unticking "I currently work here" brings that entry's end date back after the scan: fill it from the same job.
    const lateWorkDates = async () => {
      if (dry || !uncheckedCurrent) return [];
      const fresh = () => deepAll(document, SEL).filter((e) => !scanned.has(e) && !inHost(e) && !e.disabled && !isTwin(e) &&
        usable(e) && inWorkSection(e) && dateInfo(e, labelOf(e))?.kind === "work");
      await waitFor(() => fresh().length > 0, 1500);
      await sleep(100);
      const late = fresh();
      late.forEach((e) => scanned.add(e));
      return late;
    };

    let lateScanned = false;
    for (let i = 0; ; i++) {
      if (i === els.length && !lateScanned) {
        lateScanned = true;
        els.push(...await lateWorkDates());
      }
      if (i >= els.length) { phase.late = Date.now(); break; }
      const el = els[i];
      const iterStart = Date.now();
      if (i > 0 && phase.lastEl) { const d = iterStart - phase.lastEnd; if (d > 300) (phase.gaps ||= []).push([phase.lastEl, d]); }
      phase.lastEl = (labelOf(el) || el.id || el.tagName).slice(0, 50);
      if (!el.isConnected || el.disabled) { phase.lastEnd = Date.now(); continue; }
      const rowStart = Date.now();
      const tag = el.tagName;
      const type = (el.getAttribute("type") || "").toLowerCase();
      if (tag === "BUTTON" && (el.form && el.type === "submit" || /^(?:next|submit)(?:\s|$)/i.test(textOf(el)))) continue;
      const box = tag === "INPUT" ? promptBox(el) : null;
      const isCombo = !!box || el.getAttribute("role") === "combobox" || (tag === "BUTTON" && el.getAttribute("aria-haspopup") === "listbox");
      let group, date;
      if (type === "radio") {
        const key = (el.form ? el.form.id : "") + "::" + (el.name || "") + (el.name ? "" : nextId++);
        if (seenRadio.has(key)) continue;
        seenRadio.add(key);
        group = el.name ? [...el.getRootNode().querySelectorAll('input[type=radio][name="' + CSS.escape(el.name) + '"]')]
          .filter((r) => !inHost(r) && r.form === el.form) : [el];
      }
      if (type === "checkbox") {
        if (seenChecks.has(el)) continue;
        group = checkGroup(el) || undefined;
        group?.forEach((c) => seenChecks.add(c));
      }
      let row = null;
      const label = group ? cleanLabel(radioQuestion(group)) : labelOf(el);
      const parent = FOLLOW_UP.test(label) || echoesParent(label, parentQuestion) ? parentQuestion : null;
      try {
        if (isSensitive(el, label)) {
          row = done(el, label, null, "", "unmatched", isRequired(el), isBirthDate(el, label) ? "date of birth left for review" : "sensitive field left for review");
        } else if (parent && NO.some((re) => re.test(currentAnswer(parent)))) {
          const checked = group?.find((r) => r.checked);
          const existing = group ? (checked ? radioLabel(checked) : "") :
            type === "checkbox" ? (el.checked ? "checked" : "") :
              tag === "SELECT" ? selectedText(el) : isCombo ? comboAnswer(el, box) : norm(textAnswer(el));
          const textBox = !group && type !== "checkbox" && tag !== "SELECT" && !isCombo && !el.readOnly &&
            (tag === "TEXTAREA" || ["", "text"].includes(type));
          if (existing) row = done(el, label, null, existing, "kept", isRequired(el), "already filled");
          else if (textBox && isRequired(el) && !dry) {
            // a required box under a question answered No (Brex, 2026-12-13: "If you ... worked at Capital One,
            // ..." after No): "N/A", so the page can go on
            setNative(el, "N/A");
            row = done(el, label, null, "N/A", "filled", true, "follow-up to a No: N/A");
          } else row = done(el, label, null, "", "blank", isRequired(el), "follow-up to a No");
        } else if (group) {
          row = type === "checkbox" ? await handleCheckGroup(group, dry) : await handleRadio(group, dry);
        } else if (type === "checkbox") {
          row = await handleCheckbox(el, dry);
        } else {
          date = dateInfo(el, label);
          if (date) {
            if (!usable(el) || (el.readOnly && !isCombo)) continue;
            row = await handleDate(el, date, dry, isCombo, box);
          } else if (tag === "SELECT") row = await handleSelect(el, dry);
          else if (isCombo) row = await handleCombo(el, dry, box);
          else if (!el.readOnly) row = await handleText(el, dry);
        }
      } catch (err) {
        row = { label: labelOf(el), status: "failed", note: String(err && err.message ? err.message : err), el };
      }
      if (!row) { if (Date.now() - rowStart > 300) (phase.slow ||= []).push([labelOf(el).slice(0, 60), Date.now() - rowStart]); continue; }
      row.ms = Date.now() - rowStart;   // how long this field took (the speed report)
      row.id = nextId++;
      refs.set(row.id, row.el);
      mark(row.el, row.status);
      rows.push(row);
      if (!FOLLOW_UP.test(row.label)) parentQuestion = row;
      phase.lastEnd = Date.now();
      // Work and education dates come from the profile only: Claude never guesses them.
      if (!dry && window.__autopilotAskClaude && !["signature", "work", "edu"].includes(date?.kind) && canAskClaude(row, group)) questions.push({ row, parent, group, isCombo, box, date });
    }

    phase.fields = Date.now();
    // A skills box that was never filled must show up in the report, not vanish from it.
    const missedBox = skillBoxes.find((c) => c.isConnected && !rows.some((r) => r.rule === "skills" || (r.el && c.contains(r.el))));
    if (missedBox)
      rows.push({ id: nextId++, label: "Skills", rule: "skills", value: pills(missedBox).join(", "), status: "failed", required: false,
        note: "could not reach the skills search box. Add skills by hand and remove any not on your list" });
    const uploads = deepAll(document, FILE_INPUT).filter((e) => !inHost(e) && !e.disabled && activePicker(e)).map(fileContext);
    const resumes = uploads.filter((field) => field.resume && !field.importBox).sort((a, b) => b.rank - a.rank);
    for (const field of resumes) field.existing = existingResume(field);
    const target = resumes.find((field) => field.required && !field.existing) ||
      resumes.find((field) => field.existing) || resumes[0];
    const fileRow = async (field, chosen) => {
      try { return await handleFile(field, dry, chosen); }
      catch (err) {
        return done(field.el, field.label, field.resume ? RESUME_RULE : null, "", "failed", field.required, String(err && err.message ? err.message : err));
      }
    };
    const chosen = target && await fileRow(target);
    const fileRows = await Promise.all(uploads.map((field) => field === target ? chosen : fileRow(field, chosen)));
    for (const row of fileRows) {
      row.id = nextId++;
      refs.set(row.id, row.el);
      rows.push(row);
    }
    phase.files = Date.now();
    if (questions.some(({ row }) => needsClaude(row))) await askClaude(questions, onClaudeWait);
    phase.claude = Date.now();
    // keep elements out of the serializable report
    return rows.map(({ el, ...rest }) => rest);
  }

  const done = (el, label, rule, value, status, required, note) => ({ el, label, rule: rule ? rule.id : "", value: value == null ? "" : String(value), status, required,
    note: [rule?.note, note].filter(Boolean).join(". ") });
  const currentAnswer = (row) => ["filled", "kept", "guessed"].includes(row.status) ? row.value : "";
  // A town, county, ZIP or street the profile has but the list does not offer is never Claude's to guess.
  const PLACE_RULES = new Set(["address line 1", "city", "county", "zip", "zip extension"]);
  const needsClaude = (row) => !PLACE_RULES.has(row.rule) && row.rule !== "major" && row.rule !== "languages" && row.rule !== "employment type" && (row.status === "unmatched" ||
    (row.required && row.status === "blank" && row.note !== "follow-up to a No"));
  // Why Claude gave nothing, as the app reports it ("Claude Code is not signed in: ..."), kept to one line
  const claudeError = (response) => "Claude is not available" +
    (typeof response?.error === "string" && response.error ? `: ${response.error.slice(0, 160)}` : "") + ". Answer this one yourself";
  const CLAUDE_EXCLUDED = /\bgender\b|\bsex\b|\brace\b|ethnic|hispanic|latino|veteran|disabilit|sexual orientation|lgbt|self.?identif|signature|e.?sign\b|\bsigned\b|i certify|typed name/i;

  // The site's own search box and feedback widget are not application questions (IMA, 2026-12-13: "Search Search
  // Search" and "Find what you were looking for?" were sent to Claude)
  const SITE_CHROME = /^(?:search\b|find what you were looking for|was this (?:page )?helpful|how can we improve)/i;
  function canAskClaude(row, group) {
    const { el, label, rule } = row;
    if (SITE_CHROME.test(label || "") || el.type === "search" || el.closest?.("[role=search], header, nav, footer")) return false;
    if (inReferences(el)) return false;   // someone else's details: never drafted (they are the user's to give)
    // Government employment: the user's own answer (the "government employee" rule), never Claude's guess
    if (/\bgovernment\b/i.test(label || "")) return false;
    return questionLabel(label) && !isSensitive(el, label) && !NO_STORE.test(label) && !CLAUDE_EXCLUDED.test(label + " " + words(el.id)) &&
      (!rule || !CLAUDE_EXCLUDED.test(rule)) &&
      (group || el.type !== "radio" && (el.type !== "checkbox" || currentAnswer(row)));
  }

  function currentJob() {
    for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        const data = JSON.parse(script.textContent);
        const posting = [data, ...(Array.isArray(data) ? data : data?.["@graph"] || [])]
          .find((item) => [item?.["@type"]].flat().includes("JobPosting"));
        if (posting) return { title: norm(posting.title), company: norm(posting.hiringOrganization?.name), url: location.href };
      } catch (_) {} // Pages can contain malformed or unrelated metadata.
    }
    const meta = (name) => document.querySelector(`meta[property="${name}"]`)?.content;
    const tenant = location.hostname.match(/^([^.]+)\.wd\d*\.myworkdayjobs\.com$/i)?.[1];
    // Greenhouse forms embedded on a company site: "Job Application for <role> at <company>"
    const embedded = norm(meta("og:title") || document.title).match(/^job application for (.+) at (.+)$/i);
    if (embedded) return { title: embedded[1], company: embedded[2], url: location.href };
    return {
      title: norm(textOf(document.querySelector('[data-automation-id="jobPostingHeader"]')) || meta("og:title") || document.title),
      company: norm(tenant || meta("og:site_name") || location.hostname),
      url: location.href,
    };
  }

  async function claudeOptions({ row, group, isCombo, box }) {
    const { el } = row;
    if (group) return group.filter((r) => !r.disabled).map(radioLabel);
    if (el.tagName === "SELECT") return optionsOfSelect(el).filter(enabledOption).map((o) => o.label);
    if (!isCombo) return [];
    const menu = menuState(el, box);
    try {
      return (await openCombo(menu, el.tagName === "INPUT" && !el.readOnly)).map((o) => o.label);
    } finally {
      await closeList(menu);
    }
  }

  async function askClaude(fields, onWait) {
    const questions = [], targets = new Map();
    for (const field of fields) {
      const { row, date, group, isCombo, box } = field;
      const current = currentAnswer(row), pending = needsClaude(row);
      if (!pending && !current) continue;
      const key = String(row.id), choice = group || isCombo || row.el.tagName === "SELECT";
      const kind = choice ? (row.el.multiple || row.el.type === "checkbox" || box || row.el.getAttribute("aria-multiselectable") === "true" ? "multi" : "choice") : date ? "date" : "text";
      const options = choice && (pending || !isCombo) ? await claudeOptions(field) : [];
      const taught = pending ? taughtFor(row.label, kind) : null;
      questions.push({ key, question: row.label, kind, options: options.filter((o) => o && !PLACEHOLDER.test(o)), required: !!row.required,
        maxLength: row.el.maxLength >= 0 ? row.el.maxLength : null, current, ...(taught?.how ? { how: taught.how } : {}) });
      if (pending) targets.set(key, field);
    }
    if (!targets.size) return;
    let response;
    onWait?.(true);
    try { response = await window.__autopilotAskClaude({ job: currentJob(), questions }); }
    catch (_) { response = null; }
    finally { onWait?.(false); }
    const answers = new Map(Array.isArray(response?.answers) ? response.answers.filter((a) => a && typeof a.key === "string").map((a) => [a.key, a]) : []);
    for (const [key, field] of targets) {
      const { row, parent } = field;
      const item = answers.get(key);
      const reason = typeof item?.reason === "string" ? item.reason : "";
      row.status = "unmatched";
      row.note = !Array.isArray(response?.answers) || response.error ? claudeError(response) : reason || "Claude did not provide an answer";
      if (parent && NO.some((re) => re.test(currentAnswer(parent)))) {
        row.status = "blank";
        row.note = "follow-up to a No";
      } else if (!response?.error && typeof item?.answer === "string" && item.answer.trim()) {
        try {
          const result = await fillClaude(field, item.answer.trim());
          if (result.status === "guessed") {
            Object.assign(row, result, { note: `answered by local Claude: ${reason}` });
            rememberClaude(row, questions.find((q) => q.key === key), result.value || item.answer.trim());
          }
          else if (result.status === "kept") Object.assign(row, result);
          else row.note = result.note;
        } catch (_) { row.note = "Claude's answer could not be filled"; }
      }
      if (row.el.isConnected) mark(row.el, row.status);
    }
  }

  // Part C: keep Claude's answers to general questions (yes/no, dropdowns, short facts) so the next form that asks the
  // same thing is filled from the answer bank with no Claude call. reusable() decides which answers qualify. If the user
  // changes the answer before pressing Next, the Next learner keeps the user's.
  function rememberClaude(row, question, value) {
    const kind = { text: "text", choice: "choice", multi: "multi" }[question?.kind];
    if (!kind || !value || !reusable(row.el, row.label, kind, value)) return;
    const q = generic(row.label);
    remember([{ key: savedKey(q), q, v: value, kind, src: "claude", at: new Date().toISOString() }]);
  }

  async function fillClaude({ row, group, isCombo, box }, answer) {
    const { el, label, required } = row;
    const unmatched = (note) => done(el, label, null, "", "unmatched", required, note);
    if (!el.isConnected || el.disabled || !usable(el) || isSensitive(el, labelOf(el))) return unmatched("field is no longer available");
    const rule = { id: "claude", text: answer, guess: true };
    if (group && el.type === "checkbox") return handleCheckGroup(group.filter((r) => !r.disabled && r.isConnected), false, rule);
    if (group) return handleRadio(group.filter((r) => !r.disabled && r.isConnected), false, rule);
    if (el.tagName === "SELECT") return handleSelect(el, false, rule);
    if (isCombo) return handleCombo(el, false, box, rule);
    if (el.readOnly || (el.maxLength >= 0 && answer.length > el.maxLength)) return unmatched("Claude's answer does not fit the field");
    const result = await handleText(el, false, rule);
    return result.status === "guessed" && norm(el.value) !== norm(answer) ? unmatched("the field did not keep Claude's answer") : result;
  }
  // ---------- the teach box: the user corrects one field from the run log ----------
  let teaching = false; // while true, a field that already has a value is answered again, not kept
  function teachField(id) {
    const el = refs.get(Number(id));
    if (!el || !el.isConnected) return null;
    const type = (el.getAttribute("type") || "").toLowerCase();
    const checks = type === "checkbox" ? checkGroup(el) : null;
    if ((type === "checkbox" && !checks) || type === "file") return null;
    const group = checks || (type === "radio" ? (el.name ? [...el.getRootNode().querySelectorAll('input[type=radio][name="' + CSS.escape(el.name) + '"]')]
      .filter((r) => !inHost(r) && r.form === el.form) : [el]) : null);
    const box = el.tagName === "INPUT" ? promptBox(el) : null;
    const isCombo = !!box || el.getAttribute("role") === "combobox" || (el.tagName === "BUTTON" && el.getAttribute("aria-haspopup") === "listbox");
    const label = group ? cleanLabel(radioQuestion(group)) : labelOf(el);
    return { row: { el, label, required: isRequired(el) }, group, isCombo, box };
  }
  // The question, its kind and its options, for Claude to answer from the user's instruction.
  async function teachInfo(id) {
    const field = teachField(id);
    if (!field) return null;
    const { el } = field.row;
    const choice = !!field.group || field.isCombo || el.tagName === "SELECT";
    const kind = choice ? (el.multiple || el.type === "checkbox" || field.box || el.getAttribute("aria-multiselectable") === "true" ? "multi" : "choice") : "text";
    const options = choice ? (await claudeOptions(field)).filter((o) => o && !PLACEHOLDER.test(o)) : [];
    return { question: field.row.label, kind, options, maxLength: el.maxLength >= 0 ? el.maxLength : null };
  }
  async function teachFill(id, answer) {
    const field = teachField(id);
    if (!field) return { status: "unmatched", value: "", note: "the field is no longer on the page" };
    teaching = true;
    try {
      const { el, ...result } = await fillClaude(field, String(answer));
      if (field.row.el.isConnected) mark(field.row.el, result.status === "guessed" ? "filled" : result.status);
      return result;
    } finally { teaching = false; }
  }
  const statusOf = (rule, option) => (rule.guess || option?.guess ? "guessed" : "filled");
  const ruleValue = (rule, ctx) => typeof rule.text === "function" ? rule.text(ctx) : rule.text;
  // What options are scored against: the rule's targets when it has several, else its text answer.
  const ruleTargets = (rule, ctx) => rule.targets ? rule.targets(ctx) : ruleValue(rule, ctx);

  // Skills match by name only: "SQL" takes "SQL" or "SQL (Programming Language)", never "U-SQL";
  // "Tableau" takes "Tableau (Software)", never "Tableau Prep". A leading "Microsoft" is optional.
  const skillName = (s) => simple(String(s).replace(/\s*\([^()]*\)\s*$/, "")).replace(/^microsoft /, "");
  const skillMatches = (label, skill) => !!label && skillName(label) === skillName(skill);
  // Exact name first, then the same name with a qualifier like "(Software)". Anything else is skipped.
  let skippedSkills = new Map();
  function pickSkill(options, skill) {
    const opts = options.filter((o) => o.label && !PLACEHOLDER.test(o.label));
    // Last: the skill as the whole bracketed name, like "Structured Query Language (SQL)".
    const bracketed = (x) => simple((x.label.match(/\(([^()]*)\)\s*$/) || [])[1] || "") === simple(skill);
    const o = opts.find((x) => simple(x.label) === simple(skill)) || opts.find((x) => skillMatches(x.label, skill)) || opts.find(bracketed);
    if (o) skippedSkills.delete(skill);
    else skippedSkills.set(skill, `skipped ${skill}: no option named that` + (opts.length ? ` (saw ${opts.slice(0, 6).map((x) => x.label).join(" / ")})` : ""));
    return o ? { ...o, score: 1, guess: false, note: `matched "${o.label}"` } : null;
  }

  // Typeahead that takes several values (skills): type each one, click the matching option, or press Enter.
  async function fillSkills(el, rule, label, required, dry, box) {
    const list = P.skills || [];
    const selected = () => [...pills(box || el.parentElement), ...reactValues(el)];
    const present = () => {
      const values = selected();
      return list.filter((s) => values.some((value) => skillMatches(value, s)));
    };
    // Chips that are not profile skills (U-SQL, Tableau Prep, API Automation, ...) were added by mistake: remove them.
    const strayChips = () => [...(box || el.parentElement || document).querySelectorAll("[data-automation-id=selectedItem]")]
      .filter((chip) => visible(chip) && textOf(chip) && !list.some((s) => skillMatches(textOf(chip), s)));
    const existing = present(), strays = strayChips().map(textOf);
    if (existing.length === list.length && !strays.length) return done(el, label, null, list.join(", "), "kept", required, "skills already added");
    if (dry) return done(el, label, rule, list.join(", "), "filled", required, "preview only" + (strays.length ? `, would remove ${strays.join(", ")}` : ""));
    skippedSkills = new Map();
    const removed = [];
    for (const chip of strayChips()) {
      const del = chip.querySelector("[data-automation-id=DELETE_charm], button[aria-label*=remove i], button[aria-label*=delete i], [class*=remove i]");
      if (!del || /submit/i.test(textOf(del))) continue;
      const name = textOf(chip);
      realClick(del);
      if (await waitFor(() => !chip.isConnected || !visible(chip), 1500)) removed.push(name);
    }
    const leftStrays = strayChips().map(textOf);
    const matches = [];
    for (const s of list) {
      if (present().includes(s)) continue;
      const menu = menuState(el, box);
      const selectedSkill = () => present().includes(s);
      const o = await searchChoices(menu, s, (options) => pickSkill(options, s), box && (() => !el.value || selectedSkill()));
      if (o) {
        realClick(o.el);
        matches.push(o);
      } else if (!box && el.value === s) pressEnter(el);
      await closeList(menu);
      if (o || !box || !el.value) await waitFor(selectedSkill, box ? 1500 : 60);
    }
    const values = selected().map(simple);
    const keptMatches = matches.filter((o) => values.includes(simple(o.label)));
    const retained = present();
    // a skill the list has no option for is reported, not a failure (NVIDIA, 2026-12-13: "AI Automation")
    const missing = list.filter((s) => !retained.includes(s) && !skippedSkills.has(s));
    const status = missing.length || leftStrays.length ? "failed" : keptMatches.some((o) => o.guess) ? "guessed" : "filled";
    const note = [`the field kept ${retained.length} of ${list.length} profile skills`, ...keptMatches.map((o) => o.note),
      ...(removed.length ? [`removed ${removed.join(", ")}`] : []), ...skippedSkills.values(), ...(leftStrays.length ? [`could not remove ${leftStrays.join(", ")}`] : [])].join(". ");
    return done(el, label, rule, retained.join(", "), status, required, note);
  }

  // Which job a work date belongs to: its entry first; counting by position only when no entry is found.
  function workDateJob(el, info) {
    const j = jobFor(el);
    if (j !== undefined) return { idx: j, byEntry: true };
    return { idx: dateIndex(info), byEntry: false };
  }
  function handleDate(el, info, dry, isCombo, box) {
    const select = el.tagName === "SELECT";
    const label = info.label, required = info.required;
    const current = select ? (el.selectedIndex > 0 && el.value ? el.options[el.selectedIndex].text : "") :
      isCombo ? comboValue(el, box) : norm(textAnswer(el));
    if (current && (!isCombo || !/^(select|choose|mm|dd|yyyy|month|day|year)\b/i.test(current))) {
      if (info.kind === "edu" || (info.kind === "work" && jobFor(el) === undefined)) dateIndex(info);
      return done(el, label, null, current, "kept", required, "already filled");
    }
    if (info.kind === "unanswered") return done(el, label, null, "", "unmatched", required,
      info.which === "start" ? "application start date left for Claude" : "no rule matches this date question");
    return fillDate(el, label, info, required, dry, select ? "select" : isCombo ? "combo" : "text");
  }
  async function fillDate(el, label, info, required, dry, mode) {
    let idx, byEntry = true;
    if (info.kind === "work") ({ idx, byEntry } = workDateJob(el, info));
    else if (info.kind === "edu") idx = dateIndex(info);
    const v = dateValues(info, idx, required);
    const rule = { id: `${info.kind}${info.which ? " " + info.which : ""} date (${info.part})` };
    if (!v) {
      if (info.kind === "work" && idx === null) return done(el, label, rule, "", required ? "unmatched" : "blank", required, "this entry holds a job that is not in the profile (or there are more entries than jobs)");
      const why = info.kind === "edu" && info.which === "start" ? "college start date left blank unless required" : "no date for this entry (current job or none)";
      // Ticking "I currently work here" removes the end date a moment later: not something the user has to fill.
      if (!dry && info.kind === "work" && info.which === "end" && P.work?.[idx]?.current) {
        await waitFor(() => !el.isConnected || !usable(el), 800);
        if (!el.isConnected || !usable(el)) return done(el, label, rule, "", "blank", false, "current job: the page removed the end date");
      }
      // A required end date on a job that has none means the page and the profile disagree: flag it, do not hide it.
      return done(el, label, rule, "", required && info.kind === "work" ? "unmatched" : "blank", required, why);
    }
    if (!byEntry) v.guess = true;
    const status = v.guess || (info.part === "day" && !v.day) ? "guessed" : "filled";
    if (mode === "text") {
      const val = dateText(info, v);
      if (!dry && !await setDateValue(el, val)) return done(el, label, rule, "", "failed", required, "the field did not keep the date");
      return done(el, label, rule, val, status, required);
    }
    if (mode === "select") {
      const o = pick(optionsOfSelect(el), dateWants(info, v));
      if (!o) return done(el, label, rule, "", "unmatched", required, "no matching option");
      if (!dry && !await setDateValue(el, o.value)) return done(el, label, rule, "", "failed", required, "the field did not keep the date");
      return done(el, label, rule, o.label, status, required);
    }
    // combo
    if (dry) return done(el, label, rule, dateText(info, v), status, required, "preview only");
    const menu = menuState(el);
    const opts = await openCombo(menu);
    const o = await findInList(menu, opts, (options) => pick(options, dateWants(info, v)));
    if (!o) {
      await closeList(menu);
      return done(el, label, rule, "", "unmatched", required, "no matching option");
    }
    realClick(o.el);
    await closeList(menu);
    await sleep(60);
    if (!await kept(el, promptBox(el), o.label, o.el)) return done(el, label, rule, "", "failed", required, "the field did not keep the date");
    return done(el, label, rule, o.label, status, required);
  }

  async function setDateValue(el, value) {
    setNative(el, value);
    await sleep(60);
    if (!el.isConnected) return false;
    const segment = automationId(el).match(DATE_SEGMENT);
    if (!segment || !/^\d+$/.test(value)) return el.value === value;
    const display = el.closest("[data-automation-id=dateInputWrapper]")
      ?.querySelector(`[data-automation-id="dateSection${segment[1]}-display" i]`);
    return [el.value, el.getAttribute("aria-valuenow"), textOf(display)].some((v) =>
      /^\d+$/.test(v) && Number(v) === Number(value));
  }

  // Fields whose right answer is a fact in the profile: a different value already in them is a mistake to correct.
  const PROFILE_OWNED = new Set(["first name", "middle name", "last name", "full name", "email", "phone", "zip", "zip extension",
    "address line 1", "linkedin", "school", "major", "current company", "current title", "job title", "employer", "job location", "role description"]);
  const profileOwned = (rule, label, existing) => !!rule && PROFILE_OWNED.has(rule.id) && typeof rule.text === "function" &&
    (rule.rep || (label.length <= 60 && existing.length <= 120)) && // never a long free-text answer
    !(rule.id === "school" && /high.?school|secondary/i.test(label));
  function sameProfileValue(id, a, b) {
    const flat = (x) => norm(x).toLowerCase();
    if (id === "phone") return a.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "") === b.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "");
    if (id === "linkedin") { const u = (x) => flat(x).replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/+$/, ""); return u(a) === u(b); }
    if (id === "current company") { const x = simple(a), y = simple(b); return x === y || (x.length > 5 && (y + " ").startsWith(x + " ")); } // "Northfield Consulting" without the chapter
    if (id === "zip") return a.replace(/\D/g, "").slice(0, 5) === b.replace(/\D/g, "").slice(0, 5);
    if (id === "school") return flat(a) === flat(b) || (P.college && simple(a) === simple(`${P.college} ${P.campus || ""}`));
    return flat(a) === flat(b);
  }

  async function handleText(el, dry, suppliedRule) {
    const label = labelOf(el), required = isRequired(el);
    const ctx = context(el, label);
    const rule = suppliedRule || matchRule(ctx, "text");
    // Work entries: use the job this entry belongs to. Only when a field cannot be tied to an entry, fall back to
    // counting by position (and flag it as a guess).
    let idx = 0, byPosition = false;
    if (rule && rule.rep) {
      const j = jobFor(el);
      if (j !== undefined) idx = j;
      else { idx = repCount[rule.id] = (repCount[rule.id] == null ? -1 : repCount[rule.id]) + 1; byPosition = true; }
    }
    const existing = teaching ? "" : norm(textAnswer(el));
    if (existing) {
      // A value the profile owns that is wrong (left by an earlier fill or by the site) is replaced with the profile's.
      // Anything else that already has a value is kept.
      const fix = !byPosition && profileOwned(rule, label, existing) && !(rule.rep && idx === null) ? rule.text(ctx, idx) : null;
      if (fix == null || sameProfileValue(rule.id, existing, fix) ||
          (fix && isNumeric(el)) || (fix === "" && required)) return done(el, label, null, el.value, "kept", required, "already filled");
      if (!dry) setNative(el, fix);
      return done(el, label, rule, fix, "filled", required, `replaced "${existing.slice(0, 60)}" with the profile value${dry ? " (preview only)" : ""}`);
    }
    if (!rule) return done(el, label, null, "", "unmatched", required, "no rule matches this question");
    if (rule.rep && idx === null) return done(el, label, rule, "", required ? "unmatched" : "blank", required, "this entry holds a job that is not in the profile (or there are more entries than jobs), left for you");
    const v = typeof rule.text === "function" ? rule.text(ctx, idx) : rule.text;
    if (v == null) return done(el, label, rule, "", "unmatched", required, "rule has no text answer");
    if (v === "" && required && rule.id === "phone extension") {
      return done(el, label, rule, "", "unmatched", required, "No phone extension in the profile. Enter it manually");
    }
    if (v === "") return done(el, label, rule, "", "blank", required, "left blank on purpose");
    if (isNumeric(el) && [P.firstName, P.lastName, P.fullName, P.signature].some((name) => simple(name) === simple(v))) {
      return done(el, label, null, "", "unmatched", required, "numeric field left for review");
    }
    if (!dry) setNative(el, v);
    return done(el, label, rule, v, byPosition ? "guessed" : statusOf(rule), required, byPosition ? "matched to a job by position, not by entry" : "");
  }

  async function handleSelect(el, dry, suppliedRule) {
    const label = labelOf(el), required = isRequired(el);
    const current = !teaching && selectedText(el);
    const ctx = context(el, label), rule = suppliedRule || matchRule(ctx, "choice");
    if (current && !wrongMajor(rule, current) && !wrongFact(rule, current, label)) return done(el, label, null, current, "kept", required, "already chosen");
    if (!rule) return done(el, label, null, "", "unmatched", required, "no rule matches this question");
    const opts = optionsOfSelect(el).filter(enabledOption);
    const scores = new Map();
    const o = pick(opts, rule.choose, rule.exact ? null : ruleTargets(rule, ctx), scores);
    if (!o) return done(el, label, rule, "", "unmatched", required, noMatch(opts, scores));
    if (!dry && el.value !== o.value) setNative(el, o.value);
    if (suppliedRule && !o.el.selected) return done(el, label, rule, "", "unmatched", required, "the field did not keep the choice");
    return done(el, label, rule, o.label, statusOf(rule, o), required, o.note);
  }

  async function handleRadio(group, dry, suppliedRule) {
    const rawQ = radioQuestion(group);
    const q = cleanLabel(rawQ);
    const required = group.some((r) => r.required || r.getAttribute("aria-required") === "true") || REQUIRED_MARK.test(rawQ);
    const target = group[0];
    if (!teaching && group.some((r) => r.checked)) return done(target, q, null, radioLabel(group.find((r) => r.checked)), "kept", required, "already chosen");
    const ctx = context(target, q);
    const rule = suppliedRule || matchRule(ctx, "choice");
    if (!rule) return done(target, q, null, "", "unmatched", required, "no rule matches this question");
    const opts = group.filter((r) => !r.disabled).map((r) => ({ el: r, label: radioLabel(r) }));
    const scores = new Map();
    const o = pick(opts, rule.choose, rule.exact ? null : ruleTargets(rule, ctx), scores);
    if (!o) return done(target, q, rule, "", "unmatched", required, noMatch(opts, scores));
    if (!dry) realClick(!visible(o.el) && tightLabel(o.el) ? tightLabel(o.el) : o.el);
    if (!dry && !o.el.checked) realClick(o.el);
    if (suppliedRule && !o.el.checked) return done(target, q, rule, "", "unmatched", required, "the field did not keep the choice");
    return done(target, q, rule, o.label, statusOf(rule, o), required, o.note);
  }

  // ---------- checkbox lists: one question, several boxes ("Language Skill(s) (Check all that apply)") ----------
  const LANGUAGE_OPTION = /^(?:english|spanish|french|german|japanese|cantonese|mandarin|chinese|dutch|hindi|arabic|portuguese|italian|korean|russian|vietnamese|polish|turkish)\b/i;
  // The boxes that answer one question together: the same name (Lever), or one fieldset holding nothing else. Null for
  // a single box, for repeated boxes of separate entries ("I currently work here"), and for lists answered box by box
  // in handleCheckbox (race, disability, business area, consents).
  function checkGroup(el) {
    const boxesIn = (scope) => [...scope.querySelectorAll("input[type=checkbox]")].filter((c) => !inHost(c) && c.form === el.form && !c.disabled && usable(c));
    let group = el.name ? boxesIn(el.getRootNode()).filter((c) => c.name === el.name) : [];
    if (group.length < 2) {
      const set = el.closest("fieldset,[role=group]");
      group = set && !set.querySelector("input:not([type=checkbox]):not([type=hidden]),select,textarea") ? boxesIn(set) : [];
    }
    if (group.length < 2 || !group.includes(el) || inWorkSection(el)) return null;
    const labels = group.map(radioLabel);
    if (labels.some((l) => !l) || new Set(labels.map(simple)).size < labels.length) return null;
    const question = cleanLabel(radioQuestion(group));
    if (!questionLabel(question) || labels.includes(question)) return null;
    if (/\brace\b|ethnic|\bdisability\b|\bbusiness (?:area|function|unit)s?\b|\bdepartments?\b/i.test(question) ||
        labels.filter((l) => RACE_OPTION.test(l)).length >= 3 || labels.some((l) => /^(?:yes|no)\b.*\bdisability\b/i.test(l))) return null;
    if (group.filter((c, i) => matchRule(context(c, labels[i]), "check")).length * 2 >= group.length) return null;
    return group;
  }
  async function handleCheckGroup(group, dry, suppliedRule) {
    const rawQ = radioQuestion(group), q = cleanLabel(rawQ);
    // Lever marks every box "required" until one is ticked: that is one required question, not one per box
    const required = REQUIRED_MARK.test(rawQ) || group.some((c) => c.required || c.getAttribute("aria-required") === "true") ||
      group[0].closest("fieldset,[role=group]")?.getAttribute("aria-required") === "true";
    const opts = group.map((c) => ({ el: c, label: radioLabel(c) }));
    const ticked = opts.filter((o) => o.el.checked);
    if (!teaching && ticked.length) return done(ticked[0].el, q, null, ticked.map((o) => o.label).join(", "), "kept", required, "already chosen");
    const ctx = context(group[0], q), scores = new Map();
    const spoken = opts.some((o) => LANGUAGE_OPTION.test(o.label)) && !/programming|coding/i.test(q) &&
      (/\blanguages?\b/i.test(q) || opts.filter((o) => LANGUAGE_OPTION.test(o.label)).length >= 3);
    let rule, picks = [];
    if (spoken && !suppliedRule && !taughtFor(q, "multi")) {
      // Only the profile's languages, and only when the form insists (The user keeps optional language lists empty)
      rule = { id: "languages" };
      if (!required) return done(group[0], q, rule, "", "blank", required, "language selection intentionally skipped");
      const mine = (P.languages || []).map(simple).filter((l) => l && !(l === "english" && /other than english|besides english|second language|additional language/i.test(q)));
      picks = opts.filter((o) => mine.some((l) => (simple(o.label) + " ").startsWith(l + " ")));
      if (!picks.length) return done(group[0], q, rule, "", "unmatched", required, "none of the profile's languages is on this list");
    } else {
      rule = suppliedRule || matchRule(ctx, "choice");
      if (rule?.id === "skills") picks = opts.filter((o) => (P.skills || []).some((s) => skillMatches(o.label, s)));
      else if (rule) {
        // "A; B" or "A, B": every part must be an option; else the usual single pick
        const text = String(ruleValue(rule, ctx) || "");
        const named = (parts) => parts.map((p) => opts.find((o) => simple(o.label) === simple(p)));
        picks = [[text], text.split(/\s*[;|\n]\s*/), text.split(/\s*,\s*/)].map((p) => p.filter(Boolean)).map(named)
          .find((found) => found.length && found.every(Boolean)) || [];
        if (!picks.length) picks = [pick(opts, rule.choose, rule.exact ? null : ruleTargets(rule, ctx), scores)].filter(Boolean);
      }
      if (!picks.length) return done(group[0], q, rule, "", required ? "unmatched" : "blank", required,
        !required ? "optional list, no saved answer: skipped" : rule ? noMatch(opts, scores) : "no rule matches this question");
    }
    picks = [...new Set(picks)];
    if (!dry) {
      const toggle = (c) => { const before = c.checked; realClick(!visible(c) && tightLabel(c) ? tightLabel(c) : c); if (c.checked === before) realClick(tightLabel(c) || c); };
      if (teaching) for (const o of ticked) if (!picks.some((p) => p.el === o.el)) toggle(o.el);
      for (const o of picks) if (!o.el.checked) toggle(o.el);
    }
    const value = picks.map((o) => o.label).join(", ");
    if (!dry && picks.some((o) => !o.el.checked)) return done(picks[0].el, q, rule, value, suppliedRule ? "unmatched" : "failed", required, "a box did not stay ticked");
    return done(picks[0].el, q, rule, value, statusOf(rule, picks.find((o) => o.guess)), required, picks.map((o) => o.note).filter(Boolean).join(". "));
  }

  async function handleCheckbox(el, dry) {
    const label = labelOf(el), required = isRequired(el);
    // "I currently work here" belongs to the nth work entry: tick it only for a job with no end date.
    if (/(currently|still) (work|employ)|current(ly)? (position|job|employer|role)|i work here|present/i.test(label) && inWorkSection(el)) {
      let idx = jobFor(el);
      if (idx === undefined) idx = (repCount["current"] = (repCount["current"] == null ? -1 : repCount["current"]) + 1);
      const w = idx == null ? null : P.work && P.work[idx];
      if (el.checked && w && !w.current && w.end) {
        // Ticked by the site's resume import or a saved profile, but this job ended: untick it so the end date shows.
        if (!dry) {
          realClick(el);
          if (el.checked) realClick(tightLabel(el) || el);
          if (el.checked) return done(el, label, { id: "current job" }, "checked", "failed", required, `this job ended ${w.end}, but the box would not untick`);
          uncheckedCurrent = true;
        }
        return done(el, label, { id: "current job" }, "", "filled", required, `unticked: this job ended ${w.end}`);
      }
      if (el.checked) return done(el, label, null, "checked", "kept", required, "already checked");
      if (w && w.current) {
        if (!dry) realClick(el);
        return done(el, label, { id: "current job" }, "checked", "filled", required);
      }
      return done(el, label, { id: "current job" }, "", "blank", required, w ? "this job has an end date" : "entry not tied to a profile job");
    }
    if (el.checked) return done(el, label, null, "checked", "kept", required, "already checked");
    let question = "";
    for (let p = el.parentElement; p && !p.matches("form,body"); p = p.parentElement) {
      if (p === workdayField(el) || p.matches("fieldset,[role=group],[role=radiogroup]")) {
        question += " " + (groupLabel(p) || "");
      }
    }
    const businessArea = /\bbusiness (area|function|unit)s?\b|\bdepartments?\b/i.test(question) && /interest|prefer|which|what|select/i.test(question);
    const disabilityNo = /^no\b.*\b(?:do not|don’t|don't) have a disability\b/i.test(label);
    const disabilityOption = disabilityNo || /^yes\b.*\bdisability\b/i.test(label) || (/\bdisability\b/i.test(question) && DECLINE.some((re) => re.test(label)));
    // Race / ethnicity as a list of checkboxes (Workday): tick only the profile's entries (eeo.race), nothing else.
    const raceBox = (() => {
      if (!RACE_OPTION.test(label)) return false;
      if (/\brace\b|ethnic/i.test(question)) return true;
      const box = el.closest("fieldset,[role=group]") || workdayField(el);
      return !!box && [...box.querySelectorAll("input[type=checkbox]")].filter((c) => RACE_OPTION.test(labelOf(c))).length >= 3;
    })();
    if (raceBox) {
      const rule = { id: "race / ethnicity" };
      if (!RACE_PICK.some((re) => re.test(label))) return done(el, label, rule, "", "blank", required, "left unchecked on purpose");
      if (!dry) realClick(el);
      return done(el, label, rule, "checked", "filled", required);
    }
    if (businessArea || disabilityOption) {
      const rule = { id: businessArea ? "business area" : "disability" };
      const wanted = businessArea ? !!P.major && simple(label) === simple(P.major)
        : eeoValue("disability") === "no" ? disabilityNo : eeoValue("disability") === "yes" ? /^yes\b/i.test(label) : DECLINE.some((re) => re.test(label));
      if (!wanted) return done(el, label, rule, "", "blank", required, "left unchecked on purpose");
      if (!dry) realClick(el);
      return done(el, label, rule, "checked", "filled", required);
    }
    const rule = matchRule(context(el, label), "check");
    const group = el.closest("fieldset,[role=group]");
    if (!rule && (/^(french|german|spanish|italian|portuguese|mandarin( chinese)?|russian|japanese)$/i.test(label) || (group && /\blanguages?\b/i.test(groupLabel(group))))) return done(el, label, null, "", "blank", required, "language selection intentionally skipped");
    if (!rule) return done(el, label, null, "", "unmatched", required, "not a consent-type box, left alone");
    if (!dry) realClick(el);
    return done(el, label, rule, "checked", "filled", required);
  }

  // An address lookup list (Oracle) offers the same street in other towns ("12 Maple Street, Dayton, Ohio"): only a
  // suggestion with the user's house number and street, and their town or ZIP when it names a place, is ever picked.
  function addressOption(options) {
    const want = norm(P.address1).toLowerCase();
    const num = (want.match(/^\s*(\d+[a-z]?)\b/) || [])[1];
    const street = want.replace(/^\s*\d+[a-z]?\s+/, "").split(/[\s,.#]+/)
      .filter((w) => w.length > 1 && !/^(st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|boulevard|ct|court|pl|place|way|ter|terrace|cir|circle|apt|unit|suite|ste)$/.test(w));
    const place = [P.city, P.zip].filter(Boolean).map((x) => String(x).toLowerCase());
    return options.find((o) => {
      const l = norm(o.label).toLowerCase();
      if (!num || !street.length) return false;
      if (!new RegExp("(^|\\D)" + num + "(\\D|$)").test(l) || !street.every((w) => l.includes(w))) return false;
      return !l.includes(",") || place.some((x) => l.includes(x));
    }) || null;
  }

  // A town, county or ZIP list that already shows another place (Oracle fills them from an address suggestion, and
  // remembers them from an earlier try): it is chosen again from the profile.
  function wrongGeo(rule, current) {
    const c = simple(current);
    if (!rule || !c) return false;
    if (rule.id === "city" && P.city) return !c.startsWith(simple(P.city));
    if (rule.id === "county" && P.county) return !c.startsWith(simple(P.county));
    if (rule.id === "zip" && P.zip) return !current.replace(/\D/g, "").startsWith(P.zip);
    return false;
  }

  // A field of study already showing anything but exactly "Finance" (an earlier try picked "Applied Finance") is a
  // mistake to correct, not an answer to keep.
  function wrongMajor(rule, current, box) {
    if (!rule || rule.id !== "major" || !P.major || !current) return false;
    const values = box ? pills(box) : [current];
    return values.some((v) => simple(v) !== simple(P.major));
  }
  // Workday chips: clicks the remove mark on each chip whose text matches, waits for it to go. Returns the names removed.
  async function removeChips(box, matches) {
    const removed = [];
    const chips = () => [...box.querySelectorAll("[data-automation-id=selectedItem]")].filter((c) => visible(c) && textOf(c) && matches(textOf(c)));
    for (const chip of chips()) {
      const del = chip.querySelector("[data-automation-id=DELETE_charm], button[aria-label*=remove i], button[aria-label*=delete i], [class*=remove i]");
      if (!del || /submit/i.test(textOf(del))) continue;
      const name = textOf(chip);
      realClick(del);
      if (await waitFor(() => !chip.isConnected || !visible(chip), 1500)) removed.push(name);
    }
    return removed;
  }

  // Oracle JET lists (Oracle Cloud's Candidate Experience: Country, Postal Code, City, State, Currency, Degree, Major...).
  // oj-select-single takes typing in a second, hidden search box and draws options as grid rows, so made-up clicks
  // and typing never reach it (Howmet, 2026-12-13: Country "no option matched", then every place list after it).
  // Its own data and value are used instead: options are read from the list's data (searched by text, waiting a
  // moment for lists that load once Country is chosen) and the pick is set as the list's value, which the page keeps.
  const JET_LIST = "oj-select-single, oj-c-select-single, oj-combobox-one, oj-select-one";
  const jetHost = (el) => el && el.closest ? el.closest(JET_LIST) : null;
  async function jetRows(host, term) {
    const dp = host.data || (host.options && typeof host.options.fetchFirst === "function" ? host.options : null);
    if (!dp) return Array.isArray(host.options) ? host.options.map((o) => ({ label: norm(o.label), key: o.value, el: host })).filter((o) => o.label) : [];
    if (typeof dp.fetchFirst !== "function") return [];
    const text = host.itemText;
    const labelOf = (d, key, metadata) => norm(typeof text === "function" ? text({ data: d, key, metadata }) :
      d && typeof d === "object" ? d[text || "label"] ?? d.label ?? d.name ?? "" : d);
    const rows = [];
    try {
      const params = { size: 200 };
      if (term) params.filterCriterion = { text: term };
      const it = dp.fetchFirst(params)[Symbol.asyncIterator]();
      for (let n = 0; n < 15 && rows.length < 3000; n++) {
        const r = await it.next();
        const v = r && r.value;
        if (v && v.data) v.data.forEach((d, i) => {
          const key = v.metadata && v.metadata[i] ? v.metadata[i].key : d;
          const label = labelOf(d, key, v.metadata && v.metadata[i]);
          if (label) rows.push({ label, key, el: host });
        });
        if (!r || r.done) break;
      }
    } catch (e) { /* a list that cannot search by text is read whole below */ }
    return rows;
  }
  // The rows to choose from: searched by the wanted text (then its first word), then the whole list; lists that are
  // still empty (Postal Code / City / State wait for Country) are read again for up to wait ms.
  async function jetOptions(host, hint, choose, wait = 4000) {
    const first = norm(hint).split(" ").find((w) => w.length > 2) || "";
    const t0 = Date.now();
    let seen = [];
    for (;;) {
      for (const term of [...new Set([norm(hint), first, ""])]) {
        const rows = await jetRows(host, term);
        if (rows.length) seen = rows;
        const o = rows.length && choose(rows);
        if (o) return { o, rows };
      }
      if (seen.length || Date.now() - t0 >= wait) return { o: null, rows: seen };
      await sleep(300);
    }
  }
  const jetValue = (host) => { const v = host.value; return v == null || v === "" ? "" : v; };
  async function jetPick(host, o) {
    host.value = o.key;
    const same = () => { const v = jetValue(host); return v === o.key || (v && typeof v === "object" && JSON.stringify(v) === JSON.stringify(o.key)); };
    return !!(await waitFor(same, 1500));
  }
  // The text a JET list shows now ("" when nothing is chosen).
  function jetShown(host) {
    if (!jetValue(host)) return "";
    const input = host.querySelector("input[role=combobox], input:not([type=hidden]):not([aria-hidden=true])");
    return norm(input ? input.value : host.valueItem?.data?.label || "");
  }
  // Runner API (Oracle Experience/Education forms): picks the first of wants a JET list offers. mode "exact" takes only
  // an option named exactly so; otherwise an option starting with, then holding, the wanted words also counts, but never
  // one that only says it after "Post-"/"Pre-" ("Post-Bachelor's Degree" is not a Bachelor's). "" when none.
  async function jetChoose(el, wants, mode) {
    const host = jetHost(el);
    if (!host) return null;
    const exact = mode === "exact";
    const bad = (label, w) => new RegExp("\\b(?:post|pre|non)[\\s-]*" + w.replace(/[^a-z0-9]+/g, "[^a-z0-9]*"), "i").test(label);
    for (const want of wants) {
      const w = simple(want);
      if (!w) continue;
      const choose = (opts) => opts.find((o) => simple(o.label) === w) || (!exact && (
        opts.find((o) => simple(o.label).startsWith(w) && !bad(o.label, w)) ||
        opts.find((o) => new RegExp("\\b" + w.replace(/\s+/g, "\\s+") + "\\b").test(simple(o.label)) && !bad(o.label, w)))) || null;
      const { o } = await jetOptions(host, want, choose, 2500);
      if (o && await jetPick(host, o)) return o.label;
    }
    return "";
  }
  // A degree list: the option at the user's level ("Bachelor's Degree" for "Bachelor of Science"), never "Post-Bachelor's".
  const DEGREE_LEVELS = [["bachelor", /\bbachelor|\bundergraduate|\b4[\s-]*year|\bb\.?\s?s\b|\bb\.?\s?a\b/i], ["master", /\bmaster|\bm\.?\s?s\b|\bmba\b/i],
    ["associate", /\bassociate/i], ["doctor", /\bdoctor|\bph\.?\s?d/i]];
  const NOT_LEVEL = /\b(?:post|pre|non)[\s-]*(?:bachelor|master|doctor|graduate|undergraduate)|\bcertificate\b|\bsome\b|\bin progress\b/i;
  function degreeOption(opts) {
    const level = DEGREE_LEVELS.find(([name]) => simple(P.degree).startsWith(name));
    if (!level) return null;
    const ok = opts.filter((o) => level[1].test(o.label) && !NOT_LEVEL.test(o.label) &&
      !DEGREE_LEVELS.some(([name, re]) => name !== level[0] && re.test(o.label)));
    const exact = ok.find((o) => simple(o.label) === simple(P.degree)) || ok.find((o) => new RegExp("^" + level[0], "i").test(simple(o.label)));
    const o = exact || ok[0];
    return o ? { ...o, note: `matched "${o.label}"` } : null;
  }
  async function handleJet(el, host, label, rule, choose, hint, required) {
    const { o, rows } = await jetOptions(host, hint, choose);
    if (!o) {
      const left = jetShown(host);
      if (left && ["country", "major"].includes(rule.id)) host.value = null;   // never leave a wrong country/major showing
      return done(el, label, rule, "", "unmatched", required, noMatch(rows, new Map()));
    }
    if (!await jetPick(host, o)) return done(el, label, rule, o.label, "failed", required, `chose "${o.label}" but the list did not keep it`);
    await sleep(60);
    return done(el, label, rule, o.label, statusOf(rule, o), required, o.note);
  }

  async function handleCombo(el, dry, box = null, suppliedRule) {
    const field = box && workdayField(el);
    const groupName = field && groupLabel(field);
    const ownLabel = labelOf(el);
    const label = /^(school or university|school name|school|university)\b/i.test(groupName || "") ? cleanLabel(groupName) : ownLabel;
    const required = isRequired(el) || REQUIRED_MARK.test(groupName || "") || field?.getAttribute("aria-required") === "true";
    const current = comboAnswer(el, box);
    const ctx = context(el, label), rule = suppliedRule || matchRule(ctx, "choice");
    if (rule?.multi) return fillSkills(el, rule, label, required, dry, box);
    const wrongPlace = !!current && !box && !dry && (wrongGeo(rule, current) || (!countryControl(el) && wrongFact(rule, current, label)));
    const wrongPick = !!current && !dry && wrongMajor(rule, current, box);
    if (wrongPick && box) {
      // Workday keeps a field of study as a chip: take off every chip that is not exactly "Finance".
      const removed = await removeChips(box, (text) => simple(text) !== simple(P.major));
      const left = pills(box);
      if (left.some((v) => simple(v) === simple(P.major))) {
        const stuck = left.filter((v) => simple(v) !== simple(P.major));
        return done(el, label, rule, left.join(", "), stuck.length ? "failed" : "filled", required,
          (removed.length ? `removed ${removed.join(", ")}` : "") + (stuck.length ? `${removed.length ? ". " : ""}could not remove ${stuck.join(", ")}` : ""));
      }
    }
    if (current && !teaching && !wrongPlace && !wrongPick) return done(el, label, null, current, "kept", required, "already chosen");
    if (!rule) return done(el, label, null, "", "unmatched", required, "no rule matches this question");
    const hint = ruleValue(rule, ctx);
    if (dry) return done(el, label, rule, hint || "", statusOf(rule), required, "preview only");
    const menu = menuState(el, box), scores = new Map();
    const choose = !suppliedRule && countryControl(el) ? (options) => options.find((o) => o.el.dataset.countryCode === P.countryCode) :
      rule.id === "address line 1" ? addressOption :
      ["city", "county", "zip", "country"].includes(rule.id) ? rule.choose[0] :     // never a look-alike place
      rule.id === "degree" || rule.id === "highest education" ? (options) => degreeOption(options) ||
        pick(options.filter((o) => !NOT_LEVEL.test(o.label)), rule.choose, ruleTargets(rule, ctx), scores) :
      (options) => pick(options, rule.choose, rule.exact ? null : ruleTargets(rule, ctx), scores);
    const jet = jetHost(el);
    if (jet) return handleJet(el, jet, label, rule, choose, hint, required);
    const searchable = el.tagName === "INPUT" && !el.readOnly && !!hint && el.getAttribute("aria-autocomplete") !== "none";
    const opts = await openCombo(menu, searchable);
    let o = await findInList(menu, opts, choose);
    const selectedHint = box && (() => pills(box).find((value) => simple(value) === simple(hint)));
    if (!o && searchable) {
      o = await searchChoices(menu, hint, choose, selectedHint);
      if (selectedHint && selectedHint()) {
        await closeList(menu);
        const selected = await waitFor(selectedHint);
        if (selected) return done(el, label, rule, selected, statusOf(rule), required);
        return done(el, label, rule, hint, "failed", required, "the field did not keep the choice");
      }
    }
    if (!o && rule.id === "address line 1" && searchable) {
      // No suggestion is the user's address: type it as plain text rather than take a look-alike in another town.
      setNative(el, P.address1, false);
      await closeList(menu);
      await sleep(150);
      const typed = simple(el.value) === simple(P.address1);
      return done(el, label, rule, typed ? P.address1 : "", typed ? "guessed" : "unmatched", required,
        "no address suggestion matched your address, so none was picked" + (typed ? "; typed it instead. Check it" : ""));
    }
    if (!o) {
      await closeList(menu);
      if (searchable && el.value) el.value = "";
      return done(el, label, rule, "", "unmatched", required, noMatch(opts, scores));
    }
    realClick(o.el);
    let ok = await kept(el, box, o.label, o.el);
    if (!ok && box) {
      // A Workday prompt can nest options under a category with the same name.
      const inner = await waitFor(() => listOptions(menu).filter((x) => x.el !== o.el), 800);
      const o2 = inner && choose(inner);
      if (o2) { realClick(o2.el); o = o2; ok = await kept(el, box, o2.label); }
    }
    await closeList(menu);
    if (ok) {
      await sleep(60);
      ok = await kept(el, box, o.label, o.el);
    }
    if (!ok && !box && el.isConnected && !comboAnswer(el, box)) {
      // One more try: the first click can land while the list is still opening.
      const again = menuState(el, box);
      const o2 = await findInList(again, await openCombo(again, false), choose);
      if (o2) { realClick(o2.el); o = o2; ok = await kept(el, box, o2.label, o2.el); }
      await closeList(again);
    }
    // Place lists (Oracle) show only the first part of what was picked: "Fairview" for "Fairview, Greene, NJ",
    // "Greene" for "Greene, NJ", the street for a whole address. That counts as kept.
    if (!ok && ["address line 1", "city", "county", "zip"].includes(rule.id) && el.isConnected && simple(el.value) &&
        [o.label.split(",")[0], rule.id === "address line 1" ? P.address1 : ""].some((x) => x && simple(x) === simple(el.value))) ok = true;
    if (!ok) return done(el, label, rule, o.label, "failed", required, (o.note ? `${o.note}. ` : "") + `clicked "${o.label}" but the field did not keep it`);
    return done(el, label, rule, o.label, statusOf(rule, o), required, o.note);
  }

  // Resume upload: choose one resume field per frame and verify the page's response.
  const FILE_INPUT = "input[type=file]";
  const RESUME_RULE = { id: "resume upload" };
  const RESUME_NAME = P.resumeName || "Resume.docx";   // uploads are the Word copy (the PDF only if it could not be built)
  const RESUME_FIELD = /\b(?:resume|cv|curriculum vitae)\b/i;
  const IMPORTY = /import|auto.?fill|pre.?fill|parse|from (your |my )?resume|use (your |my )?resume|profile/i;
  const UPLOAD_HEADING = HEADING + ",legend";
  const UPLOAD_SUCCESS = '[data-automation-id*="file-upload-successful"]';
  const UPLOAD_ITEM = '[data-automation-id*="file-upload-item"],[data-attachment-item],.attachment-item,.file-upload-item';
  const UPLOAD_AREA = UPLOAD_SUCCESS + "," + UPLOAD_ITEM + ',[role=status],[role=alert],[aria-live],progress,[class*=status i],[class*=attachment-list i],[class*=upload-list i]';
  const ATTACHMENT_NAME = /(?:[\p{L}\p{N}_()-][\p{L}\p{N}_() .-]*)?[\p{L}\p{N}][\p{M})]*\.(?:pdf|docx?|rtf|txt)\b/iu;
  const UPLOAD_HELP = /\b(?:(?:accepted?|acceptable|allowed|supported)(?: file)? (?:formats?|types?|extensions?)|max(?:imum)? (?:file )?size|file size limit|(?:select|choose|attach|upload) (?:a |your )?(?:pdf|docx?) file)\b|\b(?:file types?|file formats?)\s*[:(]/i;
  const REMOVE = /^(remove|delete)\b/i;
  const FILE_WORD = /\b(?:file|attachment|resume)\b/i;
  const UPLOAD_ERROR = /\b(?:error|failed|too large|not supported|invalid file)\b/gi;
  const UPLOAD_PENDING = /\b(?:uploading|processing|progress)\b|%/i;
  const uploadWords = (text) => words(text.normalize("NFKD").replace(/\p{M}/gu, ""));
  const documentKind = (text) => {
    const name = uploadWords(text);
    if (/\bcover(?: letter)?\b/i.test(name)) return "cover letter";
    if (/\btranscripts?\b/i.test(name)) return "transcript";
    return RESUME_FIELD.test(name) ? "resume" : "";
  };
  const uploadParent = (el) => el.parentElement || el.getRootNode().host;
  const uploadRef = (el, id) => el.getRootNode().getElementById?.(id);
  const uploadRefs = (el, attr) => (el.getAttribute(attr) || "").trim().split(/\s+/).map((id) => uploadRef(el, id)).filter(Boolean);

  function uploadHidden(el) {
    for (let p = el; p; p = uploadParent(p)) {
      if (p.matches("[hidden],[aria-hidden=true],[inert]") || getComputedStyle(p).display === "none") return true;
      if (p.matches('[role=tabpanel]') && (
        p.matches('[data-state=inactive],[aria-selected=false]') ||
        uploadRefs(p, "aria-labelledby").some((tab) => tab.matches('[role=tab][aria-selected=false]')) ||
        (p.id && p.getRootNode().querySelector('[role=tab][aria-selected=false][aria-controls="' + CSS.escape(p.id) + '"]'))
      )) return true;
    }
    return false;
  }

  const uploadVisible = (el) => visible(el) && !uploadHidden(el);
  function activePicker(el) {
    const parent = uploadParent(el);
    if (uploadHidden(parent)) return false;
    if (uploadVisible(el) || [...el.labels].some(uploadVisible)) return true;
    const isAttach = (button) => button?.matches("button,[role=button]") &&
      /^(?:attach|upload|choose)(?:\b|$)/i.test(button.getAttribute("aria-label") || textOf(button)) && uploadVisible(button);
    return [el.previousElementSibling, el.nextElementSibling].some(isAttach) ||
      (parent && !parent.matches("body,form") && (uploadVisible(parent) || [...parent.querySelectorAll("button,[role=button]")].some(isAttach)));
  }

  function fileContext(el) {
    const label = labelOf(el);
    const labels = [...el.labels], labelledBy = uploadRefs(el, "aria-labelledby");
    const names = [...labels.map(ownText), ...labelledBy.map(textOf), el.getAttribute("aria-label") || ""];
    let kind = names.map(documentKind).find(Boolean), docs = false;
    const metadata = [el.id, el.name, automationId(el)].join(" ");
    let fallbackKind = documentKind(metadata) || (/resume/i.test(uploadWords(metadata)) ? "resume" : "");
    let importBox = IMPORTY.test(uploadWords([...names, metadata].join(" ")));
    const captions = new Set([...labels, ...labelledBy.filter((node) => !ATTACHMENT_NAME.test(textOf(node)))]);
    const ancestors = [];
    const section = el.closest(SECTION);
    const heading = section && ownSectionNode(section, "h2,h3,h4,[role=heading][aria-level='2'],[role=heading][aria-level='3'],[role=heading][aria-level='4']");
    if (heading) {
      const title = textOf(heading);
      const sectionKind = documentKind(title);
      // The Workday input has generic metadata and can sit deeper than the nearby-caption scan.
      if (automationId(el) === "file-upload-input-ref") kind ||= sectionKind;
      fallbackKind ||= sectionKind;
      importBox ||= IMPORTY.test(uploadWords(title));
      docs ||= /supporting documents/i.test(title);
      if (sectionKind) captions.add(heading);
    }

    for (let node = el, i = 0, p = el.parentElement; p && i < 6; node = p, p = p.parentElement, i++) {
      const shared = [...p.querySelectorAll(FILE_INPUT)].some((input) => input !== el);
      if (p.matches("form,body,html") || p.textContent.length > 1500) {
        if (shared || (node === el && p.matches("form,body"))) ancestors.push({ p, node, shared: true });
        break;
      }
      const headings = [...p.querySelectorAll(":scope > :is(" + UPLOAD_HEADING + "), :scope > :is(header,div) > :is(" + UPLOAD_HEADING + ")")]
        .filter((head) => head.parentElement === p || !head.parentElement.querySelector(FILE_INPUT));
      const before = node.previousElementSibling;
      const nearby = [
        before && (labels.includes(before) ? before.previousElementSibling : before),
        ...uploadRefs(p, "aria-labelledby"),
        !shared && p.querySelector(":scope > :is([class*=label i],[data-automation-id$=label i])"),
        ...headings.filter((head) => head.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).reverse(),
      ].filter((caption) => caption && caption.matches("label,span,div,p,b,strong," + UPLOAD_HEADING) &&
        !caption.querySelector("input,button") && !(caption.control && caption.control !== el));
      const section = uploadWords([automationId(p), p.getAttribute("aria-label"), labelledText(p)].join(" "));
      importBox ||= IMPORTY.test(section) || headings.some((head) => IMPORTY.test(uploadWords(textOf(head))));
      docs ||= /supporting documents/i.test(section) || headings.some((head) => /supporting documents/i.test(textOf(head)));
      for (const caption of nearby) {
        const text = textOf(caption);
        if (!text || text.length > 200 || ATTACHMENT_NAME.test(text) || UPLOAD_HELP.test(text)) continue;
        const captionKind = documentKind(text);
        if (captionKind || /^(?:attach|upload)(?: a file)?$/i.test(text)) captions.add(caption);
        kind ||= captionKind;
        importBox ||= IMPORTY.test(uploadWords(text));
      }
      kind ||= documentKind(p.getAttribute("aria-label") || "");
      fallbackKind ||= documentKind(automationId(p));
      ancestors.push({ p, node, shared });
    }

    const resume = (kind || fallbackKind) === "resume";
    const required = isRequired(el);
    const rank = (required ? 4 : 0) + (names.some((name) => documentKind(name) === "resume") ? 2 : 0) + (docs ? 1 : 0);
    const other = kind || fallbackKind || "file";
    const roots = resume && !importBox ? uploadRoots(el, ancestors, captions) : [];
    return { el, label, required, resume, other, rank, importBox, roots, captions };
  }

  function uploadRoots(el, ancestors, captions) {
    let container = null, siblings = [];
    for (const { p, node, shared } of ancestors) {
      if (shared) {
        let length = 0;
        for (let next = node.nextElementSibling; next; next = next.nextElementSibling) {
          length += next.textContent.length;
          if (next.matches(FILE_INPUT + ",section,fieldset," + UPLOAD_HEADING) || next.querySelector(FILE_INPUT) ||
              (next.control?.type === "file" && next.control !== el) || length > 1500) break;
          siblings.push(next);
        }
        break;
      }
      if ([...p.querySelectorAll(UPLOAD_HEADING)].some((head) => {
        const kind = documentKind(textOf(head));
        return kind && kind !== "resume";
      })) break;
      container ||= p;
      const hasCaption = [...captions].some((caption) => p.contains(caption)) || el.matches("[aria-label],[aria-labelledby]");
      const hasArea = p.querySelector(UPLOAD_AREA) || [...p.children].some((child) =>
        child !== node && !captions.has(child) && child.matches("div,span,ul,ol") &&
        (!norm(child.textContent) || ATTACHMENT_NAME.test(child.textContent)));
      if (hasCaption && hasArea) { container = p; break; }
    }
    const refs = [...uploadRefs(el, "aria-describedby"), ...uploadRefs(el, "aria-labelledby")];
    const roots = [...new Set([container, ...siblings, ...refs].filter((root) => root &&
      !root.matches("form,body,html") && root.textContent.length <= 1500))];
    return roots.filter((root) => !roots.some((parent) => parent !== root && parent.contains(root)));
  }

  function uploadText({ roots, captions }) {
    const ignored = (node) => captions.has(node) || node.matches("label,[hidden],[aria-hidden=true],[inert]") ||
      (node.matches("a[href]") && !node.closest(UPLOAD_ITEM));
    function lines(node) {
      if (node.nodeType === Node.TEXT_NODE) return uploadVisible(node.parentElement) ? [norm(node.nodeValue)] : [];
      if (node.nodeType !== Node.ELEMENT_NODE || ignored(node) || uploadHidden(node)) return [];
      // Keep inline words together when reading an error or a file name.
      if (!uploadVisible(node) || [...node.querySelectorAll("label,[hidden],[aria-hidden=true],[inert],a[href]"), ...captions]
        .some((child) => node.contains(child) && ignored(child))) return [...node.childNodes].flatMap(lines);
      return (node.innerText || "").split("\n").map(norm);
    }
    return roots.flatMap(lines).filter((text) => text && !UPLOAD_HELP.test(text));
  }

  function uploadStatus(field) {
    const text = uploadText(field);
    const nodes = (selector) => field.roots.flatMap((root) =>
      [...(root.matches(selector) ? [root] : []), ...root.querySelectorAll(selector)]).filter(uploadVisible);
    const errors = text.flatMap((line) => [...line.matchAll(UPLOAD_ERROR)].map(([match]) => ({ match: match.toLowerCase(), line })));
    const native = field.el.files?.[0]?.name.toLowerCase();
    const name = text.map((line) => {
      const at = native ? line.toLowerCase().indexOf(native) : -1;
      // A rejection can mention the attempted filename without listing an attachment.
      if (at >= 0 && (line.slice(at + native.length).match(UPLOAD_ERROR) ||
          /\b(?:failed to upload|error uploading|invalid file)\s*:?\s*$/i.test(line.slice(0, at)))) return "";
      return line.match(ATTACHMENT_NAME)?.[0];
    }).find(Boolean);
    const success = nodes(UPLOAD_SUCCESS).length > 0;
    const pending = text.some((line) => UPLOAD_PENDING.test(line));
    const item = nodes(UPLOAD_ITEM).length > 0;
    const remove = nodes('button,[role=button],input[type=button]').some((button) => {
      const caption = uploadWords(button.getAttribute("aria-label") || button.value || textOf(button));
      return REMOVE.test(caption) && (FILE_WORD.test(caption) || button.closest(UPLOAD_ITEM));
    });
    return { text, name, success, errors, pending, item, remove };
  }

  // Resumes this page (document) already received from Apply. A re-fill of the same form, for example after the user
  // presses Continue on a page with an unanswered question, must not attach a second copy.
  const sentResumes = () => (window.__autopilotResumeSent ||= []);
  const resumeSentHere = () => sentResumes().some((sent) => sent.path === location.pathname);
  // Workday lists an attached file in the section around the drop zone, which can sit outside the upload roots.
  function workdayAttachment(field) {
    if (automationId(field.el) !== "file-upload-input-ref") return "";
    const section = field.el.closest("[role=group],[data-automation-id*=resume i],[data-automation-id*=attachments i]");
    if (!section) return "";
    const items = [...section.querySelectorAll('[data-automation-id*="file-upload-successful"],[data-automation-id*="file-upload-item"],[data-automation-id="delete-file"]')]
      .filter(uploadVisible);
    if (!items.length) return "";
    return items.map((node) => textOf(node).match(ATTACHMENT_NAME)?.[0]).find(Boolean) || RESUME_NAME;
  }

  // Workday keeps every file sent to the drop zone, so an earlier run can leave two copies of the resume. Keep the
  // first copy and press the delete button on the others. Only files with Apply's resume name are touched.
  function duplicateResumeButtons(field) {
    if (automationId(field.el) !== "file-upload-input-ref") return [];
    const section = field.el.closest("[role=group],[data-automation-id*=resume i],[data-automation-id*=attachments i]");
    if (!section) return [];
    const ours = /^first_last_resume\.(?:docx|pdf)$/;
    const copies = [...section.querySelectorAll('[data-automation-id="delete-file"]')].filter(uploadVisible).map((button) => {
      let item = button;
      // The smallest box around this delete button that names a file and holds no other delete button.
      while (item.parentElement && item.parentElement !== section &&
             !ATTACHMENT_NAME.test(textOf(item)) &&
             item.parentElement.querySelectorAll('[data-automation-id="delete-file"]').length === 1) item = item.parentElement;
      const name = textOf(item).match(ATTACHMENT_NAME)?.[0]?.toLowerCase();
      return { button, name };
    }).filter(({ name }) => ours.test(name || ""));
    return copies.slice(1).map(({ button }) => button);
  }

  async function removeDuplicateResumes(field) {
    let removed = 0;
    for (let i = 0; i < 3; i++) {
      const extras = duplicateResumeButtons(field);
      if (!extras.length) break;
      extras[extras.length - 1].click();
      let gone = false;
      for (let wait = 0; wait < 10 && !gone; wait++) {
        await sleep(200);
        gone = duplicateResumeButtons(field).length < extras.length;
      }
      if (!gone) break; // the page did not remove it: leave the rest for the user
      removed++;
    }
    return removed;
  }

  function existingResume(field) {
    const { name, success, errors, pending, item, remove } = uploadStatus(field);
    const native = field.el.files?.[0]?.name;
    const value = native || name || RESUME_NAME;
    if (native && errors.length && !name && !success) return { value, status: "failed", note: errors[0].line.slice(0, 120) };
    if (pending) return { value, status: "guessed", note: "page still shows upload progress. Check it" };
    if (native || name || success || item || remove) return { value, status: "kept", note: "file already attached" };
    const workday = workdayAttachment(field);
    if (workday) return { value: workday, status: "kept", note: "file already attached" };
    if (resumeSentHere()) return { value: RESUME_NAME, status: "guessed", note: "resume was already uploaded on this application, not uploaded again. Check it is attached" };
    return null;
  }

  async function handleFile(field, dry, chosen) {
    const { el, label, required, resume, importBox, other, existing } = field;
    if (!resume) {
      if (el.files && el.files.length) return done(el, label, null, el.files[0].name, "kept", required, "file already attached");
      return done(el, label, { id: "other upload" }, "", required ? "unmatched" : "blank", required, required ? "required " + other + " upload. Attach it yourself" : "optional " + other + " upload, left alone");
    }
    const row = (value, status, note) => done(el, label, RESUME_RULE, value, status, required, note);
    if (importBox) return row("", "blank", "looks like an import-from-resume box, not used");
    if (existing) {
      const removed = !dry && existing.status === "kept" ? await removeDuplicateResumes(field) : 0;
      const left = duplicateResumeButtons(field).length;
      const copies = (n) => `${n} duplicate cop${n === 1 ? "y" : "ies"} of the resume`;
      const notes = [existing.note, removed && "removed " + copies(removed), left && copies(left) + " still attached. Delete the extra by hand"];
      return row(existing.value, left ? "guessed" : existing.status, notes.filter(Boolean).join(". "));
    }
    if (chosen) {
      const target = '"' + chosen.label + '"';
      const note = chosen.status === "kept" || (!dry && chosen.status === "filled")
        ? "resume already attached to " + target
        : (dry || chosen.status === "unmatched" ? "resume upload for " : "resume upload went to ") +
          target + " (" + (dry && chosen.status === "filled" ? "preview" : chosen.status) + ")";
      return row("", "blank", note);
    }
    if (dry) return row(RESUME_NAME, "filled", "preview only: would upload this file");
    const provider = window.__autopilotResumeProvider;
    const file = provider ? await provider() : null;
    if (!file || /_base/i.test(file.name)) return row("", "unmatched", "resume file not available. Put it at resume/" + RESUME_NAME + " in the extension folder");
    const bytes = Uint8Array.from(atob(file.b64), (c) => c.charCodeAt(0));
    const dt = new DataTransfer();
    dt.items.add(new File([bytes], file.name, { type: file.type || "application/pdf" }));
    const previousErrors = new Set(uploadStatus(field).errors.map(({ match }) => match));
    el.files = dt.files;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    const sent = { path: location.pathname };
    sentResumes().push(sent);
    const filename = file.name.toLowerCase();
    const deadline = Date.now() + (window.__autopilotUploadWait ?? 4000);
    for (;;) {
      const { text, success, errors, pending } = uploadStatus(field);
      const error = errors.find(({ match }) => !previousErrors.has(match));
      if (error) {
        sentResumes().splice(sentResumes().indexOf(sent), 1); // the page refused it: a later try may upload again
        return row(file.name, "failed", error.line.slice(0, 120));
      }
      if (!pending && (success || text.some((line) => line.toLowerCase().includes(filename)))) {
        return row(file.name, "filled", "page confirmed the attachment");
      }
      const remaining = deadline - Date.now();
      if (remaining <= 0) return row(file.name, "guessed", pending
        ? "page still shows upload progress. Check it"
        : "attached, but the page did not show the file name. Check it");
      await sleep(Math.min(200, remaining));
    }
  }

  // Remember what the user types into a question the rules did not know, so the next form is filled.
  const SENSITIVE = /ssn|social security|password|passcode|\bcard\b|card number|account number|routing|passport|license number|date of birth|\bdob\b|\bpin\b/i;
  // Never remembered and never sent to Claude, though its own rule still runs (employee ID is left blank on purpose).
  const NO_STORE = /employee[\s_-]*(?:id|number)/i;
  const isSensitive = (el, label) => /^(password|file)$/.test(el.type) ||
    SENSITIVE.test(words([label, el.name, el.id, el.autocomplete, automationId(el), el.getAttribute("aria-label")].filter(Boolean).join(" "))) ||
    /\b(?:cc-[\w-]+|one-time-code)\b/.test(el.autocomplete || "") || isBirthDate(el, label);
  // ---------- learning (the answer bank) ----------
  // Any answered question that no fixed rule covers is kept, so the next form that asks it is filled (amber). Never kept:
  // sensitive fields, self-ID, signatures, follow-ups to another answer, pay, names, contact details, dates, work and
  // education entries (they come from the resume), search boxes, and free text that is long, an essay, or names the
  // employer. Choice answers are kept even when the question says "this internship".
  const PERSONAL = /salary|\bpay\b|compensation|bonus|equity|\bwages?\b|reference|address|phone|e-?mail|website|\burl\b|linkedin|\bnames?\b/i;
  const ESSAY = /\bwhy\b|interest|\bfit\b|\bbring\b|cover letter|tell us|describe|explain|elaborate|motivat|\bthis (?:role|position|job|company|team|opportunity|internship)\b|\bour\b/i;
  const WHEN = /\bdate\b|\bwhen\b/i;
  function reusable(el, label, kind, value) {
    if (!questionLabel(label) || label.length < 8 || !/\s/.test(label.trim())) return false; // "q_1234" is not a question
    if (isSensitive(el, label) || NO_STORE.test(label) || CLAUDE_EXCLUDED.test(label + " " + words(el.id || "")) ||
        FOLLOW_UP.test(label) || PERSONAL.test(label)) return false;
    if (kind === "text" && (value.length > 80 || ESSAY.test(label) || WHEN.test(label))) return false;
    const company = jobCompany();
    return !(company && company.length >= 3 && value.toLowerCase().includes(company.toLowerCase()));
  }
  // The question and current answer of one control: a radio stands for its whole group.
  function answerOf(el) {
    const tag = el.tagName, type = (el.getAttribute("type") || "").toLowerCase();
    if (/^(checkbox|file|password|hidden|search)$/.test(type) || (tag === "INPUT" && /^(submit|button|reset|image)$/.test(type)) || el.getAttribute("role") === "searchbox" ||
        el.closest?.("[role=search]")) return null;
    if (type === "radio") {
      const group = el.name ? [...el.getRootNode().querySelectorAll('input[type=radio][name="' + CSS.escape(el.name) + '"]')]
        .filter((r) => !inHost(r) && r.form === el.form) : [el];
      const checked = group.find((r) => r.checked);
      return checked ? { el: group[0], label: cleanLabel(radioQuestion(group)), kind: "choice", value: radioLabel(checked) } : null;
    }
    if (tag === "SELECT") return { el, label: labelOf(el), kind: el.multiple ? "multi" : "choice", value: selectedText(el) };
    const box = tag === "INPUT" ? promptBox(el) : null;
    if (box || el.getAttribute("role") === "combobox" || (tag === "BUTTON" && el.getAttribute("aria-haspopup") === "listbox")) {
      return { el, label: labelOf(el), kind: "choice", value: comboAnswer(el, box) };
    }
    if ((tag === "INPUT" || tag === "TEXTAREA") && !el.readOnly) return { el, label: labelOf(el), kind: "text", value: norm(textAnswer(el)) };
    return null;
  }
  function bankEntry(el, src) {
    const a = answerOf(el);
    if (!a || !a.value || !a.label) return null;
    if (dateInfo(a.el, a.label) || sectionKind(a.el)) return null;
    if (matchRule(context(a.el, a.label), family(a.kind), true)) return null; // a fixed rule already answers it
    if (!reusable(a.el, a.label, a.kind, a.value)) return null;
    const q = generic(a.label);
    return { key: savedKey(q), q, v: a.value, kind: a.kind, src, at: new Date().toISOString() };
  }
  // Keep new or changed answers in memory and hand them to content.js (which stores and syncs them).
  function remember(entries) {
    const fresh = entries.filter((e) => saved[e.key]?.v !== e.v);
    for (const e of fresh) saved[e.key] = { q: e.q, v: e.v, kind: e.kind, src: e.src, at: e.at };
    if (!fresh.length) return fresh;
    try {
      if (window.__autopilotRememberAll) window.__autopilotRememberAll(fresh);
      else for (const e of fresh) window.__autopilotRemember?.(e.key, e.v, e);
    } catch (_) {} // storage is a convenience: filling still works without it
    return fresh;
  }
  // One control the user (or Claude, with a real click or key press) just changed or left.
  function learn(el) {
    if (!el?.tagName || inHost(el)) return [];
    companyCache = null;
    const e = bankEntry(el, "typed");
    return e ? remember([e]) : [];
  }
  // Every answered question on the page, taken when Next / Continue / Save / Submit is pressed.
  function harvest() {
    companyCache = null;
    const found = new Map(), seenRadio = new Set();
    for (const el of deepAll(document, SEL)) {
      if (inHost(el) || el.disabled || !usable(el)) continue;
      if (el.type === "radio" && el.name) {
        const group = (el.form ? el.form.id : "") + "::" + el.name;
        if (seenRadio.has(group)) continue;
        seenRadio.add(group);
      }
      let e = null;
      try { e = bankEntry(el, "next"); } catch (_) {} // one odd field must not stop the rest
      if (e) found.set(e.key, e);
    }
    return remember([...found.values()]);
  }
  // Buttons that move a form on. "Apply" is left out: it starts an application, it does not finish a page.
  const NEXT_TEXT = /^(?:next|continue|save (?:and|&) (?:continue|next)|review|submit|send application|proceed|finish)\b/i;
  const NEXT_ID = /pageFooterNextButton|bottom-navigation-next-button|\bnext-button\b|\bsubmit-button\b/i;
  function isNextButton(path) {
    if (path.some((n) => n?.id === "autopilot-autofill-host")) return false;
    const b = path.find((n) => n?.matches?.("button,[role=button],input[type=submit],input[type=button],a"));
    if (!b) return false;
    const text = norm(b.innerText || b.value || b.getAttribute("aria-label") || "");
    return (text.length < 40 && NEXT_TEXT.test(text)) || NEXT_ID.test(automationId(b) + " " + (b.id || ""));
  }

  window.__autopilotAutofill = {
    run,
    jetChoose,
    learn,
    harvest,
    isNextButton,
    setSaved,
    setPosting,
    teachInfo,
    teachFill,
    currentJob,
    // Boxes the fill ticked that are no longer ticked when Next is due (S&P Global's Workday, 2026-12-14: the
    // disability "No" box was reported ticked but was clear at Save and Continue): tick them again. Returns their ids.
    // Returns the ids still needing a real (trusted) click from the app, each tagged data-autopilot-fix. Workday's React
    // state can stay "unticked" while the box looks ticked (its aria-checked says so): the box is put back to what
    // the page believes, so the app's real click ticks both.
    async recheck(ids) {
      const need = [];
      for (const id of ids) {
        const el = refs.get(id);
        if (!el || !el.isConnected || el.type !== "checkbox") continue;
        const aria = el.getAttribute("aria-checked");
        if (el.checked && aria !== "false") continue;
        if (el.checked && aria === "false") el.checked = false;
        el.setAttribute("data-autopilot-fix", String(id));
        need.push(id);
      }
      return need;
    },
    // Rows whose field a site adapter has taken over (data-autopilot-adapted): the app drops them and keeps the adapter's.
    adaptedIds(ids) {
      return ids.filter((id) => { const el = refs.get(id); return !!(el && el.closest && el.closest("[data-autopilot-adapted]")); });
    },
    focus(id) {
      const el = refs.get(id);
      if (el && el.scrollIntoView) el.scrollIntoView({ block: "center", behavior: "smooth" });
    },
    // Yes/No pill buttons (Oracle) are not form fields: the app finds them and asks here what the rules or a saved
    // answer say. Returns { answer, rule, status } or null when no rule covers the question.
    pillAnswer(group, label, options) {
      const el = deepAll(document, `[data-autopilot-pillgroup="${group}"]`)[0];
      if (!el) return null;
      const ctx = context(el, label);
      const rule = matchRule(ctx, "choice");
      if (!rule) return null;
      const o = pick(options.map((text) => ({ label: text, el })), rule.choose, rule.exact ? null : ruleTargets(rule, ctx));
      return o ? { answer: o.label, rule: rule.id, status: statusOf(rule, o) } : null;
    },
    // Tags one row's field data-autopilot-row=<id>, so the app can retry it with real (trusted) clicks and keys.
    mark(id) {
      const el = refs.get(Number(id));
      if (!el || !el.isConnected) return false;
      document.querySelectorAll("[data-autopilot-row]").forEach((e) => e.removeAttribute("data-autopilot-row"));
      el.setAttribute("data-autopilot-row", String(id));
      return true;
    },
    RULES: RULES.map((r) => r.id),
  };
})();
