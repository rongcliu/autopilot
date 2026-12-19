// Injected into the job site page. Each function must stay self-contained (no outside references).

// ---------- Workday ----------
function runFill(email, password) {
  const $ = (s) => document.querySelector(s);
  const setVal = (el, v) => {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set;
    setter.call(el, v); // React-style inputs ignore plain .value assignment
    for (const t of ["input", "change", "blur"]) el.dispatchEvent(new Event(t, { bubbles: true }));
  };
  const realClick = (el) => {
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    }
  };
  const visibleCaptcha = (f) => {
    const r = f.getBoundingClientRect();
    if (r.width <= 100 || r.height <= 40 || f.offsetParent === null) return false;
    if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return false;
    for (let e = f; e && e !== document.body; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.visibility === "hidden" || s.opacity === "0" || s.display === "none") return false; // invisible captcha frames don't count
    }
    return true;
  };
  const captchaShowing = () => [...document.querySelectorAll("iframe[src*='recaptcha'], iframe[src*='hcaptcha']")].some(visibleCaptcha);
  const emailEl = $("[data-automation-id='email']");
  const pwEl = $("[data-automation-id='password']");
  if (!emailEl || !pwEl) {
    return { ok: false, mode: null, message: "No account form here. Open the apply page (ends in /apply/applyManually) first." };
  }
  const verify = $("[data-automation-id='verifyPassword']");
  const mode = verify ? "create" : "signin";
  setVal(emailEl, email);
  setVal(pwEl, password);
  if (verify) setVal(verify, password);
  const box = $("[data-automation-id='createAccountCheckbox']");
  if (box && !box.checked) realClick(box);
  if (captchaShowing()) {
    return { ok: false, mode, message: "Form filled, but there is a CAPTCHA. Solve it, then press the button again." };
  }
  const label = mode === "create" ? "Create Account" : "Sign In";
  // Workday lays a click_filter over the real (aria-hidden) submit button and only that layer takes the click.
  // Its label is usually the button's text, but some sites say "Submit" (NVIDIA, 2026-12-13): the layer
  // next to the submit button is used then.
  const submit = $(mode === "create" ? "[data-automation-id='createAccountSubmitButton']" : "[data-automation-id='signInSubmitButton']");
  const btn =
    $("[data-automation-id='click_filter'][aria-label='" + label + "']") ||
    (submit && submit.parentElement && submit.parentElement.querySelector("[data-automation-id='click_filter']")) ||
    submit;
  if (!btn) return { ok: false, mode, message: "Form filled, but the submit button was not found. Click it yourself." };
  setTimeout(() => realClick(btn), 400);
  return {
    ok: true,
    mode,
    message: mode === "create"
      ? "Create Account clicked. Open the verification email in Gmail and click its link, then press this button again to sign in."
      : "Sign In clicked.",
  };
}

// ---------- iCIMS (runs in every frame; frames without a login form return {skip:true}) ----------
function runFillIcims(email, password) {
  const vis = (e) => e && e.offsetParent !== null;
  const q = (s) => [...document.querySelectorAll(s)].filter(vis);
  const setVal = (el, v) => {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set;
    setter.call(el, v);
    for (const t of ["input", "change", "blur"]) el.dispatchEvent(new Event(t, { bubbles: true }));
  };
  const realClick = (el) => {
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    }
  };
  const pwFields = q("input[type='password']");
  const emailEl = q("input[type='email'], input#email, input[name='css_loginName']")[0];
  if (!pwFields.length && !emailEl) return { skip: true };
  // Only act on a page that is positively an account step. An application form also has an email box, and
  // clicking its button would submit the application. Signs of an application form: a file upload, a textarea,
  // or many text boxes besides email and password.
  const anchor = pwFields[pwFields.length - 1] || emailEl; // the last account field; its button comes after it
  const form = anchor.closest("form");
  const scope = form || document;
  const textBoxes = [...scope.querySelectorAll("input:not([type=hidden]):not([type=password]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])")].filter(vis);
  const looksLikeApplication = [...scope.querySelectorAll("input[type=file], textarea")].some(vis) || textBoxes.length > 4;
  const text = (e) => (e.tagName === "INPUT" ? e.value : e.textContent || "").trim();
  // Never anything that mentions an application, applying, or sending.
  const NEVER = /application|apply|send|finish|review/i;
  const buttonsIn = (root, re) => [...root.querySelectorAll("button, input[type='submit'], input[type='button'], a.iCIMS_Anchor, a[role='button']")]
    .filter(vis).filter((e) => !NEVER.test(text(e)) && re.test(text(e)));
  const LOGIN_BTN = /^(next|continue|sign ?in|log ?in)$/i;
  // The email-only step ("enter your email, press Next") is the risky one, because a short application or contact
  // form looks the same. It counts only when the page has iCIMS's own email-step button, or when the form itself
  // says it is a login, holds nothing but the email box, and has a login-style button. The rest of the page is
  // never asked: almost every careers page has a Sign In link in its header.
  const emailStepBtn = document.getElementById("enterEmailSubmitButton");
  const icimsEmailStep = !!(emailStepBtn && vis(emailStepBtn));
  const before = form && form.previousElementSibling;
  const heading = before && /^(H[1-4]|LEGEND)$/.test(before.tagName) ? before.innerText : "";
  const formWords = form ? [form.innerText, form.id, form.getAttribute("name"), form.getAttribute("action"), form.getAttribute("aria-label"), heading].join(" ") : "";
  const ACCOUNT_WORDS = /log ?in|sign ?in|sign ?up|create (an? )?account|enter your email|candidate (login|profile)/i;
  const loginForm = !!form && textBoxes.length === 1 && textBoxes[0] === emailEl && buttonsIn(form, LOGIN_BTN).length > 0 &&
    ACCOUNT_WORDS.test(formWords);
  const isEmailStep = !pwFields.length && (icimsEmailStep || loginForm);
  if (looksLikeApplication || (!pwFields.length && !isEmailStep)) {
    return { skip: true, notAccount: true };
  }
  const mode = pwFields.length >= 2 ? "create" : pwFields.length === 1 ? "signin" : "email";
  // The button. It must belong to the account fields: inside their form, or, with no form, inside the nearest
  // block around them that has one, so a Submit somewhere else on the page is never a candidate. A button named
  // for this step wins, then any login-style button. A bare "Submit" names nothing, so it is used only when the form
  // is positively a login and nothing else: password boxes, at most the email box, no other field of any kind, and
  // the form itself (its text, attributes or heading) says it is a login or account form. Anything less certain,
  // such as a register-and-apply form with a name box, is left untouched.
  const PREFER = { create: /^(create( my| an?)? (account|profile)|register)$/i, signin: /^(sign ?in|log ?in)$/i, email: /^(next|continue)$/i }[mode];
  const ANY = mode === "email" ? LOGIN_BTN : /^(next|continue|create( my| an?)? (account|profile)|register|sign ?in|log ?in)$/i;
  const onlyLogin = !!form && textBoxes.every((t) => t === emailEl) &&
    ![...form.querySelectorAll("select, input[type=radio], input[type=checkbox], input[type=file], textarea")].some(vis);
  // Sign-in only: a create-account form with a bare Submit may also be a register-and-apply form.
  const bareSubmitOk = pwFields.length === 1 && onlyLogin && ACCOUNT_WORDS.test(formWords);
  const choose = (root) => {
    for (const re of [PREFER, ANY, ...(bareSubmitOk && root === form ? [/^submit$/i] : [])]) {
      const found = buttonsIn(root, re);
      if (found.length) return found.find((b) => anchor.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) || found[found.length - 1];
    }
    return null;
  };
  let area = form;
  let btn = form ? choose(form) : null;
  for (let e = anchor.parentElement; !form && !btn && e && e !== document.documentElement; e = e.parentElement) {
    btn = choose(e);
    if (btn) area = e;
  }
  if (icimsEmailStep) btn = emailStepBtn;
  if (emailEl) setVal(emailEl, email);
  for (const p of pwFields) setVal(p, password);
  // Consent boxes and dropdowns are touched only once the account button is known, so nothing is ticked on a form
  // this function is not sure about.
  const sure = area && btn ? area : null;
  const boxes = sure ? [...sure.querySelectorAll("input[type='checkbox']")].filter(vis) : [];
  for (const c of boxes) if (!c.checked) realClick(c); // consent / terms boxes on the account form only
  const unresolved = [];
  for (const sel of sure ? [...sure.querySelectorAll("select")].filter(vis) : []) {
    const wanted = [...sel.options].find((o) => /only consider me|do not (email|contact)|don'?t (email|contact)|no,? (thanks|thank you|do not)|opt out/i.test(o.textContent));
    if (wanted) {
      sel.value = wanted.value;
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (!sel.value) {
      unresolved.push((sel.getAttribute("aria-label") || sel.id || sel.name || "a dropdown"));
    }
  }
  if (unresolved.length) {
    return { ok: false, mode, message: "Please choose an option in: " + unresolved.join(", ") + ". Then press the button again." };
  }
  const visibleCaptcha = (f) => {
    const r = f.getBoundingClientRect();
    if (r.width <= 100 || r.height <= 40 || f.offsetParent === null) return false;
    if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return false;
    for (let e = f; e && e !== document.body; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.visibility === "hidden" || s.opacity === "0" || s.display === "none") return false;
    }
    return true;
  };
  if ([...document.querySelectorAll("iframe[src*='recaptcha'], iframe[src*='hcaptcha']")].some(visibleCaptcha)) {
    return { ok: false, mode, message: "Form filled, but there is a CAPTCHA. Solve it, then press the button again." };
  }
  if (!btn) return { ok: false, mode, message: "Form filled, but no account button was found. If this is the login or create-account form, click its button yourself." };
  setTimeout(() => realClick(btn), 400);
  const msg = {
    email: "Email step submitted.",
    create: "Create account clicked. Waiting briefly for a verification email (this site may not send one).",
    signin: "Sign In clicked.",
  };
  return { ok: true, mode, message: msg[mode] };
}
