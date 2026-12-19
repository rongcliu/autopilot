// Looks at one frame and says what kind of page it is. Changes nothing except tagging buttons with
// data-autopilot-btn so the app can click the exact one it checked. Returned as one function expression.
() => {
  const norm = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  const vis = (e) => {
    if (!e || !e.isConnected) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    for (let n = e; n && n.nodeType === 1; n = n.parentElement || n.getRootNode().host) {
      const s = getComputedStyle(n);
      if (s.display === "none" || s.visibility === "hidden" || s.opacity === "0") return false;
    }
    return true;
  };
  const deep = (root, sel, out = []) => {
    root.querySelectorAll(sel).forEach((e) => out.push(e));
    root.querySelectorAll("*").forEach((e) => { if (e.shadowRoot) deep(e.shadowRoot, sel, out); });
    return out;
  };
  const inPanel = (e) => !!e.closest?.("#autopilot-autofill-host");
  const chrome = (e) => !!e.closest?.("header, nav, footer, [role=search], [role=banner], [role=navigation]");
  const topBar = (e) => !!e.closest?.("header, nav, [role=search], [role=banner], [role=navigation]");

  const FIELD = "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]):not([type=reset]):not([type=password]):not([type=search]), select, textarea, button[aria-haspopup=listbox]";
  const fields = deep(document, FIELD).filter((e) => vis(e) && !inPanel(e) && !chrome(e) && !e.disabled);
  const passwords = deep(document, "input[type=password]").filter(vis);
  const files = deep(document, "input[type=file]").length;

  // Tags from an earlier look go first. A button that has since faded out kept its old number, so a click on the new
  // owner of that number hit it instead (Lever, 2026-12-16: the cookie banner's "Deny" stood in for Apply).
  deep(document, "[data-autopilot-btn]").forEach((e) => e.removeAttribute("data-autopilot-btn"));
  // a cookie / consent banner's own buttons are never the posting's Apply
  const inBanner = (e) => {
    const b = e.closest?.("[id*=cookie i], [class*=cookie i], [id*=onetrust i], .cc-window, [id*=consent i], [class*=consent i]");
    return !!b && b !== document.body && b !== document.documentElement && !b.querySelector("h1, form input:not([type=checkbox]):not([type=hidden])");
  };
  let n = 0;
  const BTN = "button, input[type=submit], input[type=button], [role=button], a";
  const buttons = [];
  for (const e of deep(document, BTN)) {
    if (!vis(e) || inPanel(e)) continue;
    const text = norm(e.tagName === "INPUT" ? e.value : (e.innerText || e.getAttribute("aria-label") || e.title));
    if (!text || text.length > 60) continue;
    const id = "b" + (n++);
    e.setAttribute("data-autopilot-btn", id);
    buttons.push({
      id, text, tag: e.tagName, type: (e.getAttribute("type") || "").toLowerCase(),
      aid: e.getAttribute("data-automation-id") || "", elid: e.id || "",
      disabled: !!e.disabled || e.getAttribute("aria-disabled") === "true",
      inHeader: topBar(e), inBanner: inBanner(e),
      // a button that only opens a menu (Zurich's "Apply now" with a caret holds the real "Apply Now" item)
      popup: e.getAttribute("aria-haspopup") === "true" || /\bdropdown-toggle\b/.test(e.className || ""),
      // For Apply buttons: a real link opens a page; a button inside a form that has fields may submit that form.
      href: e.tagName === "A" ? (e.getAttribute("href") || "") : "",
      submitsForm: !!e.form && ((e.tagName === "BUTTON" && e.type === "submit") || (e.tagName === "INPUT" && /^(submit|image)$/.test(e.type))),
      formFields: (() => { const f = e.closest("form"); return f ? fields.filter((x) => f.contains(x)).length : 0; })(),
    });
  }

  // Apply controls drawn as a styled div or span with a click handler (no button, link or role), like Hermes's
  // "APPLY NOW!" ribbon: found from their text, the nearest pointer-cursor box holding it.
  const walker = document.createTreeWalker(document.body || document, NodeFilter.SHOW_TEXT);
  for (let t = walker.nextNode(), seen = 0; t && seen < 20; t = walker.nextNode()) {
    if (!/^\s*apply\b[^]{0,40}$/i.test(t.nodeValue)) continue;
    seen++;
    let e = t.parentElement;
    if (!e || e.closest(BTN) || inPanel(e)) continue;
    for (let i = 0; e && i < 3 && getComputedStyle(e).cursor !== "pointer"; i++) e = e.parentElement;
    if (!e || getComputedStyle(e).cursor !== "pointer" || e.querySelector(BTN) || !vis(e) || e.hasAttribute("data-autopilot-btn")) continue;
    const text = norm(e.innerText);
    if (!text || text.length > 60) continue;
    const id = "b" + (n++);
    e.setAttribute("data-autopilot-btn", id);
    buttons.push({ id, text, tag: e.tagName, type: "", aid: "", elid: e.id || "", disabled: false, inHeader: topBar(e), inBanner: inBanner(e),
      href: "", submitsForm: false, formFields: (() => { const f = e.closest("form"); return f ? fields.filter((x) => f.contains(x)).length : 0; })() });
  }

  // Visible challenge only. Invisible reCAPTCHA badges sit on many forms and need nothing from the user.
  const captcha = deep(document, "iframe").some((f) => {
    const src = f.src || "";
    if (!/recaptcha\/(api2|enterprise)\/(anchor|bframe)|hcaptcha\.com|challenges\.cloudflare\.com|arkoselabs|funcaptcha/i.test(src)) return false;
    if (/size=invisible/.test(src)) return false;
    const r = f.getBoundingClientRect();
    return r.width > 100 && r.height > 40 && vis(f);
  });

  const body = document.body ? norm(document.body.innerText) : "";
  const errorSel = "[role=alert], [aria-live=assertive], [data-automation-id=errorMessage], [data-automation-id*=error i], .error, .errors, .field-error, .invalid-feedback, [class*=error-message i], [class*=errorMessage]";
  const errors = [...new Set(deep(document, errorSel).filter((e) => vis(e) && !inPanel(e)).map((e) => norm(e.innerText)).filter((t) => t && t.length < 300))].slice(0, 8);
  const headings = deep(document, "h1, h2, h3, legend, [data-automation-id=progressBarActiveStep], [aria-current=step]")
    .filter(vis).map((e) => norm(e.innerText)).filter(Boolean).slice(0, 8);
  // with each box's label: two steps can share one generic box (ADP's <sdf-input>: "Email Address", then "Passcode",
  // on the same address), and the page must still count as moved
  const boxLabel = (e) => { const l = e.labels && e.labels[0]; return l ? norm(l.innerText).slice(0, 30) : ""; };
  const names = fields.slice(0, 40).map((e) => (e.name || e.id || e.getAttribute("aria-label") || e.getAttribute("data-automation-id") || e.tagName) +
    (boxLabel(e) ? ":" + boxLabel(e) : ""));

  // Workday account form
  const q = (s) => deep(document, s).find(vis);
  const wd = {
    email: !!q("[data-automation-id=email]"),
    password: !!q("[data-automation-id=password]"),
    verify: !!q("[data-automation-id=verifyPassword]"),
    signInLink: !!q("[data-automation-id=signInLink]"),
    createLink: !!q("[data-automation-id=createAccountLink]"),
  };
  // Positive sign of a job posting (schema.org JobPosting), used before clicking an Apply button.
  const jobPosting = deep(document, "script[type='application/ld+json']").some((x) => /"@type"\s*:\s*"JobPosting"/.test(x.textContent || ""));
  const icimsEmailStep = !!q("#enterEmailSubmitButton");
  const textBoxes = fields.filter((e) => e.tagName === "INPUT" && !/^(checkbox|radio|file)$/.test(e.type));
  const looksLikeApplication = files > 0 || fields.some((e) => e.tagName === "TEXTAREA") || textBoxes.length > 4;

  return {
    url: location.href, title: document.title, top: window === window.top,
    fieldCount: fields.length, passwordCount: passwords.length, fileCount: files,
    buttons, captcha, errors, headings, wd, icimsEmailStep, looksLikeApplication, jobPosting,
    text: body.slice(0, 6000),
    sig: location.pathname + location.hash + "|" + headings.join("/") + "|" + names.join(","),
    loading: !!q("[data-automation-id=loadingSpinner], [aria-busy=true], .loading-spinner"),
  };
}
