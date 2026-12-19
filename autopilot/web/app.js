/* AutoPilot: the page. Talks to the local server (server.py) for runs; keeps the tracker in localStorage. */
"use strict";

const TOKEN = document.querySelector('meta[name="autopilot-token"]').content;
const SVGNS = "http://www.w3.org/2000/svg";
const $ = (s, r = document) => r.querySelector(s);

// ---------------------------------------------------------------- small helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
function icon(id, cls) {
  const s = document.createElementNS(SVGNS, "svg");
  if (cls) s.setAttribute("class", cls);
  const u = document.createElementNS(SVGNS, "use");
  u.setAttribute("href", "#" + id);
  s.append(u);
  return s;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const pad = (n) => String(n).padStart(2, "0");
const today = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
const clock = () => { const d = new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDate = (s) => (s ? `${MONTHS[+s.slice(5, 7) - 1]} ${+s.slice(8, 10)}` : "");
const daysUntil = (s) => Math.round((Date.parse(s + "T00:00:00") - Date.parse(today() + "T00:00:00")) / 864e5);
const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
// One key per posting. The query stays (gh_jid, jobId, currentJobId name the job: dropping it merged 45 William Blair
// postings into one); only tracking parameters, the scheme, "www." and the fragment are ignored.
const TRACKING_PARAM = /^(?:utm_\w*|gh_src|lever-(?:source|origin)|source|src|ref|refid|referrer|trk|trackingid|lipi|fbclid|gclid|mc_\w+|_ga)$/i;
const NORM = new Map();
function normUrl(u) {
  const key = String(u || "");
  let v = NORM.get(key);
  if (v === undefined) {
    v = normUrlRaw(key);
    if (NORM.size > 5000) NORM.clear();
    NORM.set(key, v);
  }
  return v;
}
function normUrlRaw(u) {
  const s = String(u || "").trim();
  let x;
  try { x = new URL(s); } catch { return s.replace(/[#?].*$/, "").replace(/\/+$/, "").toLowerCase(); }
  const keep = [...x.searchParams].filter(([k]) => !TRACKING_PARAM.test(k)).sort(([a], [b]) => a.localeCompare(b));
  return (x.hostname.replace(/^www\./, "") + x.pathname.replace(/\/+$/, "") +
    (keep.length ? "?" + keep.map(([k, v]) => `${k}=${v}`).join("&") : "")).toLowerCase();
}
const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } };

class ApiError extends Error { constructor(msg, status, data) { super(msg); this.status = status; this.data = data || {}; } }
async function api(path, body) {
  const opt = { headers: { "X-AutoPilot-Token": TOKEN } };
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  let data = {};
  try { data = await r.json(); } catch { /* empty body */ }
  if (!r.ok) throw new ApiError(data.error || `HTTP ${r.status}`, r.status, data);
  return data;
}

function toast(text, kind = "", ms = 4500) {
  const t = h("div", { class: `toast ${kind}`, role: "status" }, text);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}

/** A toast with one button (Undo). */
function toastAction(text, label, fn, ms = 9000) {
  const t = h("div", { class: "toast ok", role: "status" }, text, " ",
    h("button", { class: "btn small ghost toast-btn", type: "button", onclick: () => { t.remove(); fn(); } }, label));
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}

/** A button that asks once more before doing something you cannot undo. */
function confirmButton(label, confirmLabel, action, cls = "btn small danger") {
  const b = h("button", { class: cls, type: "button", text: label });
  let armed = null;
  b.addEventListener("click", () => {
    if (armed) { clearTimeout(armed); armed = null; action(); return; }
    b.textContent = confirmLabel;
    armed = setTimeout(() => { armed = null; b.textContent = label; }, 3000);
  });
  return b;
}

// ---------------------------------------------------------------- tracker (localStorage)
const KEY = "apply.tracker.v1";
const STATUSES = ["Saved", "Started", "Ready to submit", "Submitted", "Interview", "Rejected", "Skipped"];
const CLOSED = new Set(["Submitted", "Interview", "Rejected", "Skipped"]);
const STAGES = ["Applied", "Online assessment", "First round", "Second round", "Final round", "Offer"];
const SUBMITTED = new Set(["Submitted", "Interview", "Rejected"]);
const FIRM_STATUSES = ["Researching", "Reached out", "Chat scheduled", "Chatted", "Referral", "Applied"];
const CHAT_STATUSES = ["Scheduled", "Done", "Cancelled"];
const TABS = ["today", "apply", "resume", "jobs", "recruiting", "stats"];   // tab bar order; Ctrl/Alt+1..6 follow it
const PAID_FILTERS = [["near", "Within 5 mi + remote"], ["all", "All found (within 8 mi)"], ["remote", "Remote only"]];
let NETWORK_LINKS = [];   // [{name, search}] from networks: in profile.yaml (set by refreshStatus)
const networkNames = () => [...NETWORK_LINKS.map((n) => n.name), "Recruiter", "Intern / early career", "Other"];
const P_STATUSES = ["Request sent", "Accepted", "Followed up", "No response"];
const STATUS_CLASS = { "Saved": "st-saved", "Started": "st-started", "Ready to submit": "st-ready", "Submitted": "st-submitted",
  "Interview": "st-interview", "Rejected": "st-rejected", "Skipped": "st-skipped" };
const PROGRAM_STRONG = /\b(fellowship|scholarship|academy|summit|bootcamp|conference|externship|case competition|insight (?:day|week|series)|discovery (?:day|program))\b/i;
const PROGRAM_SOFT = /\bprogram(?:me)?\b/i;
const JOB_WORDS = /\b(intern(?:ship)?|analyst|associate|co-?op|manager|management|specialist|banker)\b/i;
/** Program applications: fellowships, scholarships, insight days... An "Internship Program" is still a job. */
const isProgram = (role) => PROGRAM_STRONG.test(role) || (PROGRAM_SOFT.test(role) && !JOB_WORDS.test(role));

const BATCH_STATUSES = ["waiting", "running", "ready", "paused", "error", "skipped"];
const blank = () => ({ version: 1, apps: [], people: [], firms: [], chats: [], queue: [], accounts: [], trash: [], imported: [],
  batch: { items: [], active: false, running: "", next: [] }, snoozed: {},
  ui: { collapsed: {}, groups: {}, sidebar: true, tab: "apply", order: "desc", orderMigrated: true, jobFilter: "All", ping: true, paidFilter: "near" } });
const str = (v, max = 500) => (typeof v === "string" ? v.slice(0, max) : typeof v === "number" ? String(v) : "");
function isDate(s) {
  if (typeof s !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
  const value = new Date(s);
  return Number.isFinite(value.getTime()) && value.toISOString().startsWith(s);
}

function defaultStage(status) {
  if (status === "Interview") return "First round";
  return SUBMITTED.has(status) ? "Applied" : "";
}
function cleanApp(a) {
  if (!a || typeof a !== "object" || !str(a.id)) return null;
  const out = { id: str(a.id, 80), type: a.type === "program" ? "program" : "job", company: str(a.company, 200),
    role: str(a.role, 300), location: str(a.location, 200), ats: str(a.ats, 60),
    status: STATUSES.includes(a.status) ? a.status : "Ready to submit", date: isDate(a.date) ? a.date : "",
    deadline: isDate(a.deadline) ? a.deadline : "", url: str(a.url, 2000), info: /^https?:\/\//i.test(str(a.info, 2000).trim()) ? str(a.info, 2000).trim() : "",
    notes: str(a.notes, 4000),
    skippedFrom: STATUSES.includes(a.skippedFrom) && a.skippedFrom !== "Skipped" ? a.skippedFrom : "",
    source: ["auto", "linkedin", "finder", "local", "jobspy"].includes(a.source) ? a.source : "manual",
    created: Number.isFinite(a.created) && Number.isFinite(new Date(a.created).getTime()) ? a.created : Date.now() };
  out.stage = STAGES.includes(a.stage) ? a.stage : defaultStage(out.status);
  return out.company || out.role || out.url ? out : null;
}
function cleanQueue(q) {
  if (!q || typeof q !== "object" || !str(q.id) || !str(q.company).trim()) return null;
  return { id: str(q.id, 80), company: str(q.company, 200), done: q.done === true };
}
function cleanBatchItem(i) {
  if (!i || typeof i !== "object" || !str(i.id) || !/^https?:\/\//i.test(str(i.url, 2000))) return null;
  return { id: str(i.id, 80), url: str(i.url, 2000).trim(), label: str(i.label, 300),
    status: BATCH_STATUSES.includes(i.status) ? i.status : "waiting", note: str(i.note, 500) };
}
function cleanAccount(a) {
  if (!a || typeof a !== "object" || !str(a.id) || !str(a.site).trim()) return null;
  return { id: str(a.id, 80), site: str(a.site, 200), ats: str(a.ats, 120), status: str(a.status, 60),
    date: isDate(a.date) ? a.date : "", url: str(a.url, 2000), notes: str(a.notes, 4000) };
}
function cleanPerson(p) {
  if (!p || typeof p !== "object" || !str(p.id) || !str(p.name).trim()) return null;
  return { id: str(p.id, 80), appId: str(p.appId, 80).trim(), name: str(p.name, 200), title: str(p.title, 300), company: str(p.company, 200),
    network: str(p.network, 80).trim() || "Other", status: P_STATUSES.includes(p.status) ? p.status : "Request sent",
    date: isDate(p.date) ? p.date : "", url: str(p.url, 2000), common: str(p.common, 2000), followup: str(p.followup, 4000),
    created: Number.isFinite(p.created) ? p.created : Date.now() };
}
function cleanFirm(f) {
  if (!f || !str(f.id) || !str(f.company).trim()) return null;
  return { id: str(f.id, 80), company: str(f.company, 200).trim(), notes: str(f.notes, 4000),
    status: FIRM_STATUSES.includes(f.status) ? f.status : "Researching" };
}
function cleanChat(c) {
  if (!c || !str(c.id) || !str(c.person).trim()) return null;
  return { id: str(c.id, 80), person: str(c.person, 200).trim(), firm: str(c.firm, 200), title: str(c.title, 300),
    date: isDate(c.date) ? c.date : "", time: typeof c.time === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(c.time) ? c.time : "",
    status: CHAT_STATUSES.includes(c.status) ? c.status : "Scheduled", notes: str(c.notes, 4000),
    thankYou: c.thankYou === true, followup: isDate(c.followup) ? c.followup : "" };
}
const records = new Map([
  ["app", ["apps", cleanApp]], ["person", ["people", cleanPerson]],
  ["firm", ["firms", cleanFirm]], ["chat", ["chats", cleanChat]]
]);
function sanitize(d) {
  if (!d || typeof d !== "object" || Array.isArray(d)) throw new Error("not a tracker object");
  const out = blank();
  let dropped = 0;
  const keep = (list, clean, into) => {
    for (const x of Array.isArray(list) ? list : []) { const c = clean(x); if (c) into.push(c); else dropped++; }
  };
  for (const [collection, clean] of records.values()) keep(d[collection], clean, out[collection]);
  keep(d.queue, cleanQueue, out.queue);
  keep(d.accounts, cleanAccount, out.accounts);
  for (const t of Array.isArray(d.trash) ? d.trash : []) {
    const item = t && records.get(t.kind)?.[1](t.item);
    if (item) out.trash.push({ kind: t.kind, item, deletedAt: Number.isFinite(t.deletedAt) ? t.deletedAt : Date.now() });
    else dropped++;
  }
  const batch = d.batch && typeof d.batch === "object" ? d.batch : {};
  keep(batch.items, cleanBatchItem, out.batch.items);
  out.batch.items = out.batch.items.slice(-200);
  out.batch.active = batch.active === true;
  out.batch.running = str(batch.running, 80);
  out.batch.next = (Array.isArray(batch.next) ? batch.next : []).filter((x) => typeof x === "string" && x).slice(0, 50);
  const snoozed = d.snoozed && typeof d.snoozed === "object" && !Array.isArray(d.snoozed) ? d.snoozed : {};
  for (const [k, v] of Object.entries(snoozed)) if (isDate(v) && v >= today()) out.snoozed[str(k, 120)] = v;
  out.imported = (Array.isArray(d.imported) ? d.imported : []).filter((x) => typeof x === "string").slice(-5000);
  const ui = d.ui && typeof d.ui === "object" ? d.ui : {};
  const flags = (o) => Object.fromEntries(Object.entries(o && typeof o === "object" && !Array.isArray(o) ? o : {})
    .filter(([, v]) => typeof v === "boolean"));
  out.ui = { collapsed: flags(ui.collapsed), groups: flags(ui.groups), sidebar: ui.sidebar !== false,
    tab: ui.tab === "linkedin" ? "recruiting" : TABS.includes(ui.tab) ? ui.tab : "apply",
    order: ui.orderMigrated === true && ui.order === "asc" ? "asc" : "desc", orderMigrated: true,
    jobFilter: CLOSED.has(ui.jobFilter) ? ui.jobFilter : "All", ping: ui.ping !== false,
    paidFilter: PAID_FILTERS.some(([k]) => k === ui.paidFilter) ? ui.paidFilter : "near" };
  if (Number.isFinite(ui.sideW)) out.ui.sideW = Math.round(ui.sideW);
  return { data: out, dropped };
}
function loadTracker() {
  let raw;
  try { raw = localStorage.getItem(KEY); } catch {
    return { data: blank(), warn: "This window cannot use local storage, so tracker changes will not be saved." };
  }
  if (raw === null || raw.trim() === "") return { data: blank(), warn: "" };
  try {
    const { data, dropped } = sanitize(JSON.parse(raw));
    return { data, warn: dropped ? `${dropped} unreadable tracker entr${dropped === 1 ? "y was" : "ies were"} skipped.` : "" };
  } catch {
    const backup = `${KEY}.corrupt.${Date.now()}`;
    try { localStorage.setItem(backup, raw); } catch { /* storage full: nothing more to do */ }
    return { data: blank(), warn: `Saved tracker data could not be read, so the tracker started fresh. The old data was kept as "${backup}".` };
  }
}
let T = blank();
let saves = 0;   // counts changes, so cached lookups (trackedApp) know when to rebuild
function save() {
  saves++;
  try {
    localStorage.setItem(KEY, JSON.stringify(T));
    scheduleBackup();
    return true;
  } catch (e) {
    toast(`Could not save the tracker: ${e.message}`, "bad");
    return false;
  }
}

const appDate = (a) => a.date || new Date(a.created).toISOString().slice(0, 10);
const newest = (a, b) => (b.date || "").localeCompare(a.date || "") || b.created - a.created;   // undated rows sink to the bottom
const monthKey = (a) => (a.date ? a.date.slice(0, 7) : "none");   // undated rows get their own group at the end
const monthLabel = (key) => (key === "none" ? "No date" : MONTHS[Number(key.slice(5, 7)) - 1] + " " + key.slice(0, 4));

/** Add (or update) a tracker entry from a finished run. Returns the entry, or null if this run was added before. */
function addFromRun({ started, url, opened, ats, job, date }) {
  const key = "run:" + (started || url);
  if (T.imported.includes(key)) return null;
  T.imported.push(key);
  const link = opened || url || "";
  let company = str(job && job.company), role = str(job && job.title);
  const m = role.match(/^job application for (.+) at (.+)$/i);
  if (m) [role, company] = [m[1], m[2]];
  if (/^[\w.-]+\.[a-z]{2,}$/i.test(company)) company = "";   // a host name, not a company
  const existing = T.apps.find((a) => link && normUrl(a.url) === normUrl(link));
  if (existing) {
    if (["Saved", "Started"].includes(existing.status)) existing.status = "Ready to submit";
    existing.company ||= company;
    existing.role ||= role;
    existing.ats ||= ats || "";
    save();
    return existing;
  }
  const entry = cleanApp({ id: uid(), type: isProgram(role) ? "program" : "job", company: company || hostOf(link),
    role, ats: ats || "", status: "Ready to submit", date: date || today(), url: link, source: "auto", created: Date.now() });
  if (!entry) return null;
  T.apps.push(entry);
  save();
  return entry;
}

/** Roles the job finder (scrapling_jobs/watch_jobs.py, every 30 min) found: add each once as Saved.
 * Finance postings show in Today; paid local or remote jobs (kind "local") show in ~/jobs. */
async function importNewJobs() {
  let r;
  try { r = await api("/api/new_jobs"); } catch { return; }
  const added = [];
  for (const j of (r && Array.isArray(r.jobs) ? r.jobs : [])) {
    if (!j || typeof j !== "object" || !/^https?:\/\//i.test(str(j.url)) || !str(j.id)) continue;
    const same = (a) => a && normUrl(a.url) === normUrl(j.url);
    if (T.imported.includes("v2:" + j.id)) continue;
    // "v2:" marks a check with the link key that keeps job ids. A posting the old key merged into another one
    // (imported, but nothing in the tracker or trash has its link) is added now instead of staying lost.
    const before = T.imported.includes(j.id);
    T.imported.push(...(before ? [] : [j.id]), "v2:" + j.id);
    if (T.apps.some(same) || (before && T.trash.some((t) => same(t.item)))) continue;
    const found = isDate(j.found) ? j.found : today();
    const local = j.kind === "local";   // second finder profile: a job to start now near your location, not an internship
    const entry = cleanApp({ id: uid(), type: isProgram(str(j.role)) ? "program" : "job", company: str(j.company), role: str(j.role),
      location: str(j.location), status: "Saved", date: found, url: str(j.url), source: local ? "local" : "finder",
      notes: (local ? "Local job (start now, $20+/hr search). " : "") + `Found by the job finder on ${found}` + (isDate(j.posted) ? ` (posting updated ${j.posted}).` : "."),
      created: Date.now() });
    if (entry) { T.apps.push(entry); added.push(entry); }
  }
  if (!added.length) return;
  save();
  renderSidebar();
  requestDrafts(added);
  const locals = added.filter((a) => a.source === "local").length, others = added.length - locals;
  const parts = [others && `${others} finance posting${others === 1 ? "" : "s"} in Today`, locals && `${locals} paid job${locals === 1 ? "" : "s"} in Jobs`].filter(Boolean);
  toast(added.length === 1 ? `New ${locals ? "paid job" : "finance posting"}: ${appName(added[0])}. It is in ${locals ? "Jobs" : "Today"}.` : `New: ${parts.join(", ")}.`, "ok", 9000);
}

/** Merge a tracker export the server has waiting (one time), then tell the server it is done. */
async function importPending() {
  let r;
  try { r = await api("/api/import"); } catch (e) { if (e.status === 400) toast(e.message, "bad", 9000); return; }
  const d = r && r.data;
  if (!d || typeof d !== "object") return;
  let added = 0, updated = 0;
  const own = (x) => !String(x.id).startsWith("trk-");
  for (const raw of Array.isArray(d.apps) ? d.apps : []) {
    if (!raw || typeof raw !== "object") continue;
    const c = cleanApp({ ...raw, type: isProgram(String(raw.role || "")) ? "program" : "job",
      created: isDate(raw.date) ? Date.parse(raw.date + "T12:00:00") : Date.now() });
    if (!c) continue;
    const key = (x) => `${x.company}|${x.role}`.toLowerCase();
    const ex = T.apps.find((x) => x.id === c.id)
      || T.apps.find((x) => own(x) && c.url && normUrl(x.url) === normUrl(c.url))
      || T.apps.find((x) => own(x) && c.role && key(x) === key(c));
    if (ex) {
      if (SUBMITTED.has(c.status) && STAGES.indexOf(ex.stage) > STAGES.indexOf(c.stage)) c.stage = ex.stage;
      Object.assign(ex, { ...c, id: ex.id, created: ex.created, deadline: ex.deadline || c.deadline });
      updated++;
    }
    else { T.apps.push(c); added++; }
  }
  for (const raw of Array.isArray(d.queue) ? d.queue : []) {
    const c = cleanQueue(raw);
    if (c && !T.queue.some((x) => x.company.toLowerCase() === c.company.toLowerCase())) T.queue.push(c);
  }
  for (const raw of Array.isArray(d.accounts) ? d.accounts : []) {
    const c = cleanAccount(raw);
    if (!c) continue;
    const i = T.accounts.findIndex((x) => x.id === c.id);
    if (i >= 0) T.accounts[i] = c; else T.accounts.push(c);
  }
  const saved = save();
  renderSidebar();
  if (!saved) return;
  try { await api("/api/import/done", {}); } catch { /* it will offer the same rows again; merging twice is harmless */ }
  toast(`Imported from your tracker: ${added} new, ${updated} updated applications, ${T.queue.length} companies to connect with, ${T.accounts.length} portal accounts.`, "ok", 9000);
}

// ---------------------------------------------------------------- sidebar
let selectedId = null;

function matches(q, ...fields) { return !q || fields.some((f) => String(f || "").toLowerCase().includes(q)); }

function sectionEl(key, name, count, onAdd, items) {
  const collapsed = !!T.ui.collapsed[key];
  const sec = h("div", { class: "section" + (collapsed ? " collapsed" : ""), "data-section": key });
  const head = h("div", { class: "section-head", role: "button", tabindex: "0", "aria-expanded": String(!collapsed),
    title: collapsed ? "Expand" : "Collapse" },
  h("span", { class: "name", text: name }), icon("i-chev", "chev"), h("span", { class: "count", text: count ? String(count) : "" }),
  h("span", { class: "spacer" }),
  onAdd && h("button", { class: "icon-btn", title: `Add to ${name}`, "aria-label": `Add to ${name}`,
    onclick: (e) => { e.stopPropagation(); onAdd(); } }, icon("i-plus")));
  const toggle = () => { T.ui.collapsed[key] = !T.ui.collapsed[key]; save(); renderSidebar(); };
  head.addEventListener("click", toggle);
  head.addEventListener("keydown", (e) => { if (e.target === head && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(); } });
  sec.append(head, h("div", { class: "section-items" }, items));
  return sec;
}

function toggleGroup(key, expanded) {
  T.ui.groups[key] = !expanded;
  save();
  renderSidebar();
}

function group(key, label, items, draw, defaultOpen) {
  const expanded = T.ui.groups[key] ?? defaultOpen;
  return h("div", { class: "group" + (expanded ? "" : " collapsed") },
    h("button", { class: "side-row group-toggle", "aria-expanded": String(expanded),
      onclick: () => toggleGroup(key, expanded) }, icon("i-right", "arrow"),
    h("span", { class: "label", text: label }), h("span", { class: "when", text: items.length })),
    expanded && h("div", { class: "group-items" }, items.map(draw)));
}

function grouped(items, keyOf) {
  const groups = new Map();
  for (const item of items) {
    const key = keyOf(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  return groups;
}

function personRow(p, edit = () => openPersonDialog(p)) {
  return h("button", { type: "button", class: "side-row person-row", onclick: edit, title: p.network },
    h("span", { class: "glyph", text: "@" }), h("span", { class: "label" }, p.name,
      p.title && h("small", {}, "  " + p.title)), h("span", { class: "when", text: p.status }));
}

function appRow(a) {
  const key = "app:" + a.id;
  const expanded = !!T.ui.groups[key];
  const company = a.company || hostOf(a.url);
  const hasDeadline = a.deadline && !CLOSED.has(a.status);
  const row = h("div", { class: "app-line" },
    h("button", { class: "icon-btn people-toggle", "aria-expanded": String(expanded),
      "aria-label": "People for " + [company, a.role].filter(Boolean).join(" · "),
      onclick: () => toggleGroup(key, expanded) }, icon("i-right")),
    h("button", { class: "side-row" + (a.id === selectedId ? " active" : ""), "data-id": a.id,
      title: [a.status, company, a.role].filter(Boolean).join(" · ") + "\nRight-click for quick actions",
      onclick: () => openAppDialog(a), oncontextmenu: (e) => { e.preventDefault(); appMenu(a, e.clientX, e.clientY); } },
    h("span", { class: "dot " + STATUS_CLASS[a.status] }),
    h("span", { class: "label" }, company, a.role && h("small", {}, "  " + a.role)),
    hasDeadline ? dueBadge(a.deadline, a.status) : h("span", { class: "when", text: shortDate(a.date) })));
  const link = infoLink(a);
  if (link) row.append(h("a", { class: "icon-btn row-link", href: link.url, title: `Open ${link.what.toLowerCase()}: ${link.url}`,
    "aria-label": `Open the page for ${company}`, onclick: (e) => { e.preventDefault(); openWeb(link.url); } }, icon("i-link")));
  const wrap = h("div", { class: "app-item" }, row);
  if (expanded) {
    const people = T.people.filter((p) => p.appId === a.id);
    wrap.append(h("div", { class: "linked-people" }, people.length ? people.map((p) => personRow(p)) :
      h("button", { class: "btn small ghost", onclick: () => openPersonDialog({ appId: a.id, company }) }, "Add person")));
  }
  return wrap;
}

function appsSection(key, name, list, q) {
  const jobs = key === "jobs";
  const upcoming = key === "upcoming";
  const order = T.ui.order === "asc" ? -1 : 1;
  list.sort((a, b) => upcoming
    ? (a.deadline || "9999-99").localeCompare(b.deadline || "9999-99") || newest(a, b)
    : order * newest(a, b));
  const items = [];
  if (jobs) {
    const filters = ["All", ...CLOSED];
    items.push(h("div", { class: "status-filters", role: "group", "aria-label": "Filter job applications" },
      filters.map((status) => {
        const count = status === "All" ? list.length : list.filter((a) => a.status === status).length;
        return h("button", { type: "button", "aria-pressed": String(status === T.ui.jobFilter),
          onclick: () => { T.ui.jobFilter = status; save(); renderSidebar(); } },
          status === "All" ? null : h("i", { class: "dot " + STATUS_CLASS[status], "aria-hidden": "true" }),
          status, h("span", { class: "n", text: count }));
      })));
    const filtered = list.filter((a) => T.ui.jobFilter === "All" || a.status === T.ui.jobFilter);
    const months = grouped(filtered, monthKey);
    const latest = [...months.keys()].filter((k) => k !== "none").sort().pop();
    const ordered = [...months].filter(([k]) => k !== "none").concat(months.has("none") ? [["none", months.get("none")]] : []);
    for (const [month, apps] of ordered) {
      items.push(group("month:" + month, monthLabel(month), apps, appRow, !!q || month === latest));
    }
    if (!filtered.length) items.push(h("div", { class: "section-empty", text: "No matching job applications." }));
  } else {
    items.push(...list.map(appRow));
    if (!list.length) items.push(h("div", { class: "section-empty", text: q ? "No matches." : "No applications yet." }));
  }
  return sectionEl(key, name, list.length, () => openAppDialog({
    type: key === "programs" ? "program" : "job", status: jobs ? "Submitted" : "Saved"
  }), items);
}

function dueBadge(deadline, status) {
  const d = daysUntil(deadline);
  let cls = "due", text;
  if (d < 0) { cls += CLOSED.has(status) ? "" : " over"; text = `${-d}d ago`; }
  else if (d === 0) { cls += " urgent"; text = "today"; }
  else if (d <= 3) { cls += " urgent"; text = `in ${d}d`; }
  else if (d <= 7) { cls += " soon"; text = `in ${d}d`; }
  else text = shortDate(deadline);
  return h("span", { class: cls, title: deadline, text });
}

function linkedinSection(q) {
  const list = T.people.filter((p) => matches(q, p.name, p.company, p.title, p.network))
    .sort((a, b) => a.company.localeCompare(b.company) || a.name.localeCompare(b.name));
  const items = [];
  for (const [company, people] of grouped(list, (p) => p.company.trim().toLowerCase())) {
    // Older trackers stored true for a collapsed company.
    items.push(group("people:" + company, people[0].company.trim() || "No company", people,
      (p) => personRow(p), !T.ui.groups["linkedin:" + company]));
  }
  if (!list.length) items.push(h("div", { class: "section-empty", text: q ? "No matches." : "No people yet." }));
  const waiting = T.queue.filter((x) => matches(q, x.company));
  if (waiting.length) {
    items.push(h("div", { class: "subhead", text: "To connect" }));
    for (const x of waiting) items.push(h("button", { class: "side-row" + (x.done ? " done-row" : ""),
      title: x.done ? "Requests sent. Click to mark as still to do." : "Still waiting for connection requests. Click when done.",
      onclick: () => { x.done = !x.done; save(); renderSidebar(); } },
    h("span", { class: "glyph", text: x.done ? "✓" : "+" }), h("span", { class: "label", text: x.company }),
    h("span", { class: "when", text: x.done ? "done" : "to do" })));
  }
  return sectionEl("linkedin", "LinkedIn", list.length, () => openPersonDialog({}), items);
}

function renderSidebar() {
  const q = $("#sideSearch").value.trim().toLowerCase();
  const apps = T.apps.filter((a) => matches(q, a.company, a.role, a.location, a.notes, a.status));
  const jobs = apps.filter((a) => a.type === "job");
  $("#sideBody").replaceChildren(
    appsSection("jobs", "Job Applications", jobs.filter((a) => CLOSED.has(a.status)), q),
    appsSection("upcoming", "Upcoming Applications", jobs.filter((a) => !CLOSED.has(a.status)), q),
    appsSection("programs", "Program Applications", apps.filter((a) => a.type === "program"), q),
    linkedinSection(q));
  updatePinned();
  renderAgenda();
  $("#trashCount").textContent = T.trash.length ? String(T.trash.length) : "";
  const asc = T.ui.order === "asc";
  $("#sortToggle").title = asc ? "Oldest first (click for newest first)" : "Newest first (click for oldest first)";
  $("#sortToggle").setAttribute("aria-label", $("#sortToggle").title);
  renderActiveTab();
}

// ---------------------------------------------------------------- modal
let modalReturn = null;
let afterModal = null;
function openModal(title, body, foot = [], wide = false) {
  modalReturn = document.activeElement;
  $("#modalTitle").textContent = title;
  $("#modalBody").replaceChildren(body);
  $("#modalFoot").replaceChildren(...foot);
  $("#modalFoot").hidden = !foot.length;
  $("#modal").classList.toggle("wide", wide);
  $("#modal").hidden = $("#scrim").hidden = false;
  const first = $("#modal").querySelector("input, select, textarea, button.btn");
  (first || $("#modalClose")).focus();
}
function closeModal() {
  $("#modal").hidden = $("#scrim").hidden = true;
  selectedId = null;
  renderSidebar();
  if (afterModal) {
    const back = afterModal;
    afterModal = null;
    back();
    return;
  }
  if (modalReturn && modalReturn.isConnected) modalReturn.focus();
}
const modalOpen = () => !$("#modal").hidden;

function field(label, input, full = false) { return h("label", { class: full ? "full" : "" }, label, input); }
function select(name, options, value) {
  return h("select", { name }, options.map(([v, t]) => h("option", { value: v, selected: v === value }, t)));
}

function openAppDialog(a) {
  const isNew = !a.id;
  const cur = isNew ? { type: a.type || "job", status: a.status || "Saved", date: today(), company: a.company || "",
    role: a.role || "", url: a.url || "", ats: a.ats || "", source: a.source || "manual" } : a;
  selectedId = cur.id || null;
  if (!isNew) renderSidebar();
  const f = h("form", { class: "form", novalidate: true },
    field("Type", select("type", [["job", "Job application"], ["program", "Program application"]], cur.type)),
    field("Status", select("status", STATUSES.map((s) => [s, s]), cur.status)),
    field("Stage", select("stage", [["", "—"], ...STAGES.map((s) => [s, s])], cur.stage || defaultStage(cur.status))),
    field("Company", h("input", { name: "company", value: cur.company || "", autocomplete: "off" })),
    field("Role or program", h("input", { name: "role", value: cur.role || "", autocomplete: "off" })),
    field("Location", h("input", { name: "location", value: cur.location || "" })),
    field("ATS", h("input", { name: "ats", value: cur.ats || "", placeholder: "Workday, Greenhouse..." })),
    field("Date", h("input", { name: "date", type: "date", value: cur.date || "" })),
    field("Deadline", h("input", { name: "deadline", type: "date", value: cur.deadline || "" })),
    field("Posting link", h("input", { name: "url", type: "url", value: cur.url || "", placeholder: "https://" }), true),
    field("Program page (where the role or program is described, if different)", h("input", { name: "info", type: "url", value: cur.info || "",
      placeholder: "https:// (empty: the name links to the posting, or to a web search)" }), true),
    field("Notes", h("textarea", { name: "notes" }, cur.notes || ""), true),
    h("div", { class: "err", id: "formErr", role: "alert" }));
  const stage = f.elements.stage;
  f.elements.status.addEventListener("change", () => {
    const status = f.elements.status.value;
    if (status === "Interview" && STAGES.indexOf(stage.value) < 2) stage.value = "First round";
    else if (!stage.value) stage.value = defaultStage(status);
  });
  const submit = () => {
    const v = Object.fromEntries(new FormData(f));
    const err = !v.company.trim() && !v.role.trim() ? "Add a company or a role." :
      [v.url, v.info].some((x) => x && !/^https?:\/\//i.test(x.trim())) ? "Links should start with https://" : "";
    if (err) { $("#formErr").textContent = err; return; }
    const next = cleanApp({ ...cur, ...v, id: cur.id || uid(), url: v.url.trim(), info: v.info.trim(), company: v.company.trim(), role: v.role.trim(),
      created: cur.created || Date.now() });
    if (isNew) T.apps.push(next); else Object.assign(a, next);
    save();
    closeModal();
    toast(isNew ? `Added ${next.company || next.role}.` : "Saved.", "ok", 2500);
  };
  f.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  f.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.ctrlKey) { e.preventDefault(); submit(); } });
  const foot = [];
  if (!isNew) {
    foot.push(trashButton("app", a));
    if (!SUBMITTED.has(a.status)) foot.push(h("button", { class: "btn small", type: "button", title: "Status Submitted, dated today",
      onclick: () => { closeModal(); markSubmitted(a); } }, "I submitted it"));
    if (a.url && !SUBMITTED.has(a.status)) foot.push(h("button", { class: "btn small ghost", type: "button", onclick: () => addToBatch([a.url]) }, "Queue"));
    if (a.status === "Skipped") foot.push(h("button", { class: "btn small", type: "button", title: "Back to " + (a.skippedFrom || "Saved"),
      onclick: () => { closeModal(); restoreApp(a); } }, "Restore"));
    else if (!SUBMITTED.has(a.status)) foot.push(h("button", { class: "btn small ghost", type: "button", title: "Not applying after all: closes its tab, marks it Skipped",
      onclick: () => { closeModal(); skipApp(a); } }, "Skip"));
    const link = infoLink(a);
    if (link) foot.push(h("button", { class: "btn small ghost", type: "button", title: link.url, onclick: () => openWeb(link.url) },
      icon("i-link"), link.what.startsWith("Web search") ? "Search the web" : "Open page"));
    if (a.url) foot.push(h("button", { class: "btn small", type: "button", onclick: () => { closeModal(); loadIntoApply(a.url); } },
      icon("i-link"), "Load in AutoPilot"));
    if (a.url) foot.push(h("button", { class: "btn small", type: "button", title: "A copy of your resume for this posting, approved by you before it is uploaded",
      onclick: () => openTailorDialog(a) }, "Tailor resume"));
  }
  foot.push(h("span", { class: "spacer" }), h("button", { class: "btn ghost", type: "button", onclick: closeModal, text: "Cancel" }),
    h("button", { class: "btn primary", type: "button", onclick: submit }, isNew ? "Add" : "Save", h("kbd", { text: "Ctrl+Enter" })));
  const peopleArea = h("section", { class: "application-people" });
  const body = h("div", {}, f, !isNew && peopleArea);
  const show = () => {
    if (!isNew) {
      selectedId = a.id;
      const edit = (p) => { openPersonDialog(p); afterModal = show; };
      const people = T.people.filter((p) => p.appId === a.id);
      peopleArea.replaceChildren(h("div", { class: "row-between block-cmd" }, "People",
        h("button", { class: "btn small", onclick: () => edit({ company: f.elements.company.value, appId: a.id }) }, "Add person")),
        ...people.map((p) => personRow(p, () => edit(p))),
        h("details", { class: "people-search" }, h("summary", {}, "Find people on LinkedIn"),
          h("div", { class: "search-links" }, peopleSearches(f))));
    }
    openModal(isNew ? "New application" : (cur.company || "Application"), body, foot);
  };
  show();
}

function peopleSearches(form) {
  const searches = [
    ...NETWORK_LINKS.map((n) => [n.name, n.search]),
    ["University recruiters", "(recruiter OR \"university recruiting\")"],
    ["Interns and analysts", "(intern OR analyst)"]
  ];
  return searches.map(([label, terms]) => h("button", { class: "btn small", onclick: async () => {
    const keywords = [form.elements.company.value.trim()];
    if (label === "Interns and analysts") {
      const role = form.elements.role.value.replace(/\b(?:summer|winter|spring|fall|internship|intern|analyst|program|20\d\d)\b/gi, " ");
      keywords.push(role.replace(/\s+/g, " ").trim());
    }
    keywords.push(terms);
    const query = new URLSearchParams({ keywords: keywords.filter(Boolean).join(" ") });
    const url = "https://www.linkedin.com/search/results/people/?" + query;
    try { await api("/api/open", { what: "url", url }); } catch (e) { toast(e.message, "bad"); }
  } }, label));
}

function openPersonDialog(p) {
  const isNew = !p.id;
  const cur = isNew ? { network: "Alumni", status: "Request sent", date: today(), appId: p.appId || "", company: p.company || "" } : p;
  const f = h("form", { class: "form", novalidate: true },
    field("Name", h("input", { name: "name", value: cur.name || "", autocomplete: "off" })),
    field("Company", h("input", { name: "company", value: cur.company || "" })),
    field("Application", select("appId", [["", "Unlinked"],
      ...(cur.appId && !T.apps.some((a) => a.id === cur.appId) ? [[cur.appId, "Archived application"]] : []),
      ...[...T.apps].sort(newest).map((a) => [a.id, [a.company, a.role, a.date].filter(Boolean).join(" · ")])], cur.appId), true),
    field("Title", h("input", { name: "title", value: cur.title || "" }), true),
    field("Network", select("network", [...new Set([...networkNames(), cur.network].filter(Boolean))].map((s) => [s, s]), cur.network)),
    field("Status", select("status", P_STATUSES.map((s) => [s, s]), cur.status)),
    field("Date", h("input", { name: "date", type: "date", value: cur.date || "" })),
    field("Profile link", h("input", { name: "url", type: "url", value: cur.url || "", placeholder: "https://www.linkedin.com/in/..." })),
    field("In common", h("input", { name: "common", value: cur.common || "", placeholder: "Northfield, Pathway, same team..." }), true),
    field("Follow-up draft", h("textarea", { name: "followup" }, cur.followup || ""), true),
    h("div", { class: "err", id: "formErr", role: "alert" }));
  const submit = () => {
    const v = Object.fromEntries(new FormData(f));
    if (!v.name.trim()) { $("#formErr").textContent = "Add a name."; return; }
    if (v.url && !/^https?:\/\//i.test(v.url.trim())) { $("#formErr").textContent = "The link should start with https://"; return; }
    const next = cleanPerson({ ...cur, ...v, id: cur.id || uid(), name: v.name.trim(), created: cur.created || Date.now() });
    if (isNew) T.people.push(next); else Object.assign(p, next);
    save(); closeModal();
  };
  f.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  f.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.ctrlKey) { e.preventDefault(); submit(); } });
  const foot = [];
  if (!isNew) foot.push(trashButton("person", p));
  foot.push(h("span", { class: "spacer" }), h("button", { class: "btn ghost", type: "button", onclick: closeModal, text: "Cancel" }),
    h("button", { class: "btn primary", type: "button", onclick: submit }, isNew ? "Add" : "Save", h("kbd", { text: "Ctrl+Enter" })));
  openModal(isNew ? "New person" : cur.name, f, foot);
}

function trashButton(kind, item) {
  return confirmButton("Move to trash", "Click again to trash", () => {
    const list = T[records.get(kind)[0]];
    const index = list.findIndex((x) => x.id === item.id);
    if (index >= 0) {
      const [removed] = list.splice(index, 1);
      T.trash.push({ kind, item: removed, deletedAt: Date.now() });
      save();
      toast("Moved to trash.", "", 2500);
    }
    closeModal();
  });
}

function openTrash() {
  const body = h("div");
  const draw = () => {
    if (!T.trash.length) { body.replaceChildren(h("p", { class: "muted", text: "Trash is empty." })); return; }
    body.replaceChildren(h("table", { class: "table" },
      h("thead", {}, h("tr", {}, h("th", { text: "Item" }), h("th", { text: "Deleted" }), h("th", {}))),
      h("tbody", {}, [...T.trash].reverse().map((t) => h("tr", {},
        h("td", {}, [t.item.name || t.item.person || t.item.company, t.item.name ? t.item.company : t.item.firm || t.item.role].filter(Boolean).join(" · ")),
        h("td", { class: "v", text: new Date(t.deletedAt).toLocaleDateString() }),
        h("td", { class: "act" },
          h("button", { class: "btn small", onclick: () => {
            T.trash = T.trash.filter((x) => x !== t);
            T[records.get(t.kind)[0]].push(t.item);
            save(); renderSidebar(); draw();
          } }, "Restore"), " ",
          confirmButton("Delete", "Delete forever?", () => { T.trash = T.trash.filter((x) => x !== t); save(); renderSidebar(); draw(); })))))));
  };
  draw();
  openModal("Trash", body, [h("span", { class: "spacer" }),
    confirmButton("Empty trash", "Delete all forever?", () => { T.trash = []; save(); renderSidebar(); draw(); }, "btn danger"),
    h("button", { class: "btn", onclick: closeModal, text: "Done" })]);
}

// ---------------------------------------------------------------- tabs, sidebar visibility
function setTab(name) {
  T.ui.tab = name;
  save();
  for (const b of document.querySelectorAll(".tab")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const tab of TABS) $("#view-" + tab).hidden = tab !== name;
  setSideMode(name);   // the left panel follows the tab
  renderActiveTab();
  if (name === "apply") $("#linkInput").focus();
  else if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();  // no focus box on the tab
}
function renderActiveTab() {
  if (T.ui.tab === "recruiting") renderRecruiting();
  if (T.ui.tab === "stats") renderTrackerStats();
  if (T.ui.tab === "today") renderAgenda();
  if (T.ui.tab === "jobs") { renderPaidJobs(); refreshJobResults(); }
  if (T.ui.tab === "resume") renderResumeEditor();
  renderSidePanel();
}
// A narrow window (under 900px) hides the tracker by itself so the tabs keep their room; the saved choice is kept for
// wider windows, and the toggle there shows or hides it for now only.
const NARROW = 900;
let sideNow = null;   // the narrow window's own show/hide, never saved
function showSidebar() {
  // the stylesheet hides the tracker under 900px at once (no wait for this resize handler); side-shown opens it there
  const narrow = window.innerWidth < NARROW;
  if (!narrow) sideNow = null;
  $("#app").classList.toggle("side-hidden", !(T.ui.sidebar || (narrow && sideNow)));   // the saved choice, wide
  $("#app").classList.toggle("side-shown", narrow && !!sideNow);
}
const sideVisible = () => (window.innerWidth < NARROW ? !!sideNow : !!T.ui.sidebar);
function setSidebar(show) {
  if (window.innerWidth < NARROW) sideNow = show;
  else { T.ui.sidebar = show; save(); }
  showSidebar();
}
// The tracker's width: drag the divider, arrow keys when it has focus, double-click to reset.
const SIDE_MIN = 180, MAIN_MIN = 420;
function clampSide(w) { return Math.round(Math.max(SIDE_MIN, Math.min(w, window.innerWidth - MAIN_MIN))); }
function applySideW() {
  const app = $("#app");
  if (T.ui.sideW) app.style.setProperty("--side-w", clampSide(T.ui.sideW) + "px");
  else app.style.removeProperty("--side-w");  // the stylesheet default
}
function setSideW(w) {
  T.ui.sideW = w == null ? undefined : clampSide(w);
  applySideW();
}
function wireResizer() {
  const bar = $("#resizer"), app = $("#app");
  bar.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    bar.setPointerCapture(e.pointerId);
    app.classList.add("resizing");
    const left = app.getBoundingClientRect().left;
    const move = (ev) => setSideW(ev.clientX - left);
    const up = () => {
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", up);
      bar.removeEventListener("pointercancel", up);
      app.classList.remove("resizing");
      save();
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up);
    bar.addEventListener("pointercancel", up);
  });
  bar.addEventListener("dblclick", () => { setSideW(null); save(); });
  bar.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const now = $("#sidebar").getBoundingClientRect().width;
    setSideW(now + (e.key === "ArrowRight" ? 16 : -16));
    save();
  });
  window.addEventListener("resize", applySideW);
  window.addEventListener("resize", showSidebar);
}

// ---------------------------------------------------------------- the apply workflow (runs)
const S = { seq: 0, run: 0, busy: false, paused: false, need: new Set(), block: null, blockT: 0, pages: {}, ai: null, ended: false,
  replayUntil: 0, online: true, started: "", parkTimer: 0, parkAfterMs: 60000,
  endKind: "", over: false, deleteAfter: 0, deleteShownAt: 0 };

function block({ meta, cmd, cls = "" }) {
  // "~/apply  03:33:05" -> a path span (the prompt, shown before the command) and the time/status span.
  const mp = /^(~\/\S+)(.*)$/.exec(meta);
  const metaParts = mp ? [h("span", { class: "meta-path", text: mp[1] }), h("span", { class: "meta-text", text: mp[2] })]
    : [h("span", { class: "meta-text", text: meta })];
  const b = h("div", { class: "block " + cls },
    h("div", { class: "block-meta" }, ...metaParts),
    h("div", { class: "block-cmd", text: cmd }),
    h("div", { class: "block-out" }));
  $("#blocks").append(b);
  b.scrollIntoView({ block: "end" });
  return b;
}
function closeBlock() {
  if (!S.block) return;
  const secs = ((performance.now() - S.blockT) / 1000).toFixed(1);
  S.block.querySelector(".spin")?.remove();
  const m = S.block.querySelector(".meta-text");
  if (m && !m.dataset.closed) { m.textContent += `  (${secs}s)`; m.dataset.closed = "1"; }
  S.block = null;
}
function line(text, cls = "", target = S.block) {
  if (!target) target = block({ meta: `~/apply  ${clock()}`, cmd: "" });
  const out = target.querySelector(".block-out");
  out.append(h("div", { class: "line " + cls, text }));
  if (!S.replaying) target.scrollIntoView({ block: "end" });
}
/** Which resume this application uploads: the file, its graduation date, whether the incoming
 * offer is on it and why, with Preview (a picture of it) and Open in Word (the exact file that was uploaded). */
function resumeLabel(r) {
  const what = { later: "later-graduation version", tailored: "approved for this posting", main: "main" }[r.kind] || "main";
  return `resume  ${r.file || "First_Last_Resume.docx"}  (${what}${r.grad ? `, grad ${r.grad}` : ""}, incoming offer ${r.offer ? "on" : "off"})`;
}
function resumeLine(r, target = S.block) {
  if (!r || !r.id) return;
  line(resumeLabel(r) + (r.why && r.kind === "later" ? `: ${r.why}` : ""), "ok", target);
  const out = (target || S.block)?.querySelector(".block-out");
  if (!out) return;
  out.append(h("div", { class: "actions" },
    h("button", { class: "btn", onclick: () => previewResume(r) }, "Preview"),
    h("button", { class: "btn", onclick: () => api("/api/open", { what: "run_resume", id: r.id }).catch((e) => toast(e.message, "bad")) }, "Open in Word")));
}
async function previewResume(r) {
  const body = h("div", { class: "run-resume" }, h("p", { class: "muted", text: "Building the preview..." }));
  const word = h("button", { class: "btn", onclick: () => api("/api/open", { what: "run_resume", id: r.id }).catch((e) => toast(e.message, "bad")) }, "Open in Word");
  openModal(resumeLabel(r).replace(/^resume\s+/, ""), body, [word], true);
  try {
    const got = await api("/api/run_resume/preview", { id: r.id });
    const kids = [];
    if (got.preview) kids.push(h("img", { class: "tailor-preview", src: got.preview, alt: "The resume this application uploaded" }));
    else if (got.text) kids.push(h("pre", { class: "run-resume-text", text: got.text }));
    for (const p of got.problems || []) kids.push(h("p", { class: "muted", text: p }));
    body.replaceChildren(...(kids.length ? kids : [h("p", { class: "muted", text: "No preview. Open it in Word." })]));
  } catch (e) {
    body.replaceChildren(h("p", { class: "muted", text: e.message }));
  }
}
/** Under a [needs you] line, and in each review sheet row: the user types the answer (or how to work it out, e.g. "the top
 * of their hourly range") and presses Enter. Claude works out the answer, AutoPilot puts it in the field and remembers it.
 * When every [needs you] box of a paused page is filled this way, the run continues by itself. */
function teachBox(r, open, target = S.block, { need = false } = {}) {
  if (!target || !r.label) return;
  const form = teachParts(r, { need });
  target.querySelector(".block-out").append(form);
}
/** An always-open answer line: "> type the answer, Enter". */
function teachParts(r, { need = false, compact = false } = {}) {
  const input = h("input", { class: "teach-input", type: "text", maxlength: "500", spellcheck: "false",
    placeholder: need ? "type the answer, Enter" : "type the right answer, Enter", "aria-label": `Answer: ${r.label}` });
  const status = h("span", { class: "teach-status" });
  const form = h("form", { class: "teach" + (compact ? " compact" : ""), title: "Enter puts it in the field and saves it for next time" },
    h("span", { class: "teach-prompt", text: "›" }), input, status);
  if (need) S.need.add(form);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const instruction = input.value.trim();
    if (!instruction) return input.focus();
    input.disabled = true;
    status.className = "teach-status";
    status.textContent = "working...";
    try {
      const res = await api("/api/teach", { id: typeof r.id === "number" ? r.id : null, frame: r.frame || null,
        question: String(r.label), instruction });
      status.className = "teach-status ok";
      status.textContent = `✓ ${res.answer} · ${res.filled ? "filled and saved" : "saved for next time, fill this one in the browser"}` +
        (res.rule ? ", worked out again for each job" : "");
      form.classList.add("done");
      if (res.filled && S.need.delete(form) && !S.need.size && S.paused) cont();
    } catch (err) {
      status.className = "teach-status bad";
      status.textContent = err.message;
    }
    input.disabled = false;
  });
  return form;
}
function stepBlock(text) {
  closeBlock();
  S.block = block({ meta: `~/apply  ${clock()}`, cmd: text });
  S.blockT = performance.now();
  S.block.querySelector(".block-meta").prepend(h("span", { class: "spin" }));
}

function welcome() {
  const b = h("div", { class: "block intro welcome" },
    h("div", { class: "block-meta", text: "~/apply" }),
    h("div", { class: "block-cmd", text: "Ready when you are" }),
    h("div", { class: "block-out" },
      h("p", {}, "Paste an application link below and press Enter. I open it, create or sign in to the portal account, fill every page and stop on the final page. You click Submit."),
      h("p", {}, "Have several? Paste them all at once (or press Shift+Enter on each) to queue them. The queue fills one after another, and each stops on its final page in its own tab."),
      h("p", { class: "muted" }, h("kbd", { text: "Ctrl+K" }), " jump to anything, ", h("kbd", { text: "Ctrl+1" }), " Today, ", h("kbd", { text: "Ctrl+2" }), " Apply, ", h("kbd", { text: "Ctrl+3" }), " Resume, ",
        h("kbd", { text: "Ctrl+4" }), " Jobs, ", h("kbd", { text: "Ctrl+5" }), " Recruiting, ", h("kbd", { text: "Ctrl+6" }), " Stats, ",
        h("kbd", { text: "Ctrl+B" }), " sidebar, ", h("kbd", { text: "Ctrl+L" }), " link box, ",
        h("kbd", { text: "Ctrl+Enter" }), " Continue, ", h("kbd", { text: "?" }), " all shortcuts.")));
  // Today lives on its own tab (~/today) so a run's log never pushes it off the screen.
  const todayLink = h("div", { class: "block intro today-link" },
    h("div", { class: "block-meta", text: "~/apply  today" }),
    h("div", { class: "block-out" },
      h("p", {}, h("span", { id: "todaySummary" }),
        h("button", { class: "btn small", onclick: () => setTab("today") }, h("span", { text: "Open Today" })),
        h("span", { class: "muted" }, " (", h("kbd", { text: "Ctrl+1" }), ", stays there while applications fill)"))));
  $("#blocks").replaceChildren(todayLink, b);
  renderAgenda();
}

function renderStats() {
  const rows = Object.values(S.pages).flat();
  if (!rows.length) { $("#stats").replaceChildren(); return; }
  const filled = rows.filter((r) => ["filled", "guessed"].includes(r.status)).length;
  const ai = S.ai ?? rows.filter((r) => r.rule === "claude" || /Claude/.test(r.note || "")).length;
  const you = rows.filter((r) => ["unmatched", "failed"].includes(r.status) && r.required).length;
  const n = Object.keys(S.pages).length;
  $("#stats").replaceChildren(
    h("span", {}, h("b", { text: String(n) }), n === 1 ? " page" : " pages"),
    h("span", { class: "s-ok" }, h("b", { text: String(filled) }), " filled"),
    h("span", { class: "s-ai" }, h("b", { text: String(ai) }), " by AI"),
    h("span", { class: you ? "s-you" : "" }, h("b", { text: String(you) }), " need you"));
}

function setRunState(kind) {
  S.busy = kind === "busy" || kind === "paused";
  S.paused = kind === "paused";
  const chip = $("#runState");
  chip.className = "meta-chip " + kind;
  chip.textContent = { idle: "idle", busy: "working", paused: "your turn", done: "ready for Submit", error: "needs attention",
    stopped: "stopped" }[kind] || kind;
  $("#applyDot").className = "tab-dot " + (kind === "busy" ? "busy" : kind === "paused" ? "paused" : kind === "done" ? "done" : "");
  const go = $("#goBtn");
  go.className = "btn " + (S.paused ? "amber" : "primary");
  $("#goLabel").textContent = S.paused ? "Continue" : kind === "busy" ? "Fill next" : "Fill application";
  $("#goKey").textContent = S.paused ? "Ctrl+Enter" : "Enter";
  go.title = kind === "busy" ? "An application is filling. A link pasted now goes next in the queue." : "";
  go.disabled = false;
  syncStopBtn();
  $("#dryRun").disabled = S.busy;
}

async function startRun(url, dry, { force = false } = {}) {
  url = (url || "").trim();
  if (!/^https?:\/\//i.test(url)) { toast("That does not look like a link. Paste the full address, starting with https://", "bad"); return false; }
  const dup = !force && !dry && trackedApp(url);
  if (dup && SUBMITTED.has(dup.status)) { confirmDuplicate(dup, () => startRun(url, dry, { force: true })); return false; }
  try {
    await api("/api/run", { url, dry });
    setRunState("busy");
    return true;
  } catch (e) { toast(e.message, "bad", 7000); return false; }
}
/** Shift+Enter in the link box, or the queue button: put the link(s) in the queue instead of filling now. */
function queueFromInput() {
  const links = parseLinks($("#linkInput").value);
  if (!links.length) { toast("Paste a link first (starting with https://).", "warn"); return; }
  addToBatch(links);
  $("#linkInput").value = "";
}
async function cont() {
  try { await api("/api/continue", {}); } catch (e) { toast(e.message, "warn"); }
}
async function stop() {
  try { await api("/api/stop", {}); return true; } catch (e) { toast(e.message, "bad"); return false; }
}
/** The Stop button's second life: once a run has stopped, failed or been left for later, the same
 *  button deletes that application. Not while the queue is about to fill the next link: the button would change
 *  under the mouse, and back, within a second or two. */
const deletedRunKey = () => `${TOKEN}:${S.run}`;   // a reload replays the last run; a deleted one stays deleted
function canDeleteRun() {
  const goingOn = (T.batch.active && batchWaiting().length) || T.batch.next.length;
  return !S.busy && S.over && S.endKind !== "done" && !!S.url && !goingOn && sessionStorage.getItem("deletedRun") !== deletedRunKey();
}
function syncStopBtn() {
  const b = $("#stopBtn"), del = canDeleteRun(), mode = del ? "delete" : "stop";
  b.disabled = !S.busy && !del;
  if (b.dataset.mode === mode) return;
  b.dataset.mode = mode;
  b.classList.toggle("del", del);
  b.title = del ? "Move this application to Trash and remove it from the queue"
    : "Stop this application. Shift+click: stop it and delete it in one go (moves it to Trash)";
  b.replaceChildren(...(del ? [icon("i-trash"), "Delete"] : ["Stop"]));
  if (del) S.deleteShownAt = performance.now();
}
async function stopPressed(e) {
  if ($("#stopBtn").dataset.mode === "delete") {
    // the second click of a double-click on Stop must not delete
    if (performance.now() - S.deleteShownAt > 600) deleteRunApp();
    return;
  }
  const run = S.run;
  if (e.shiftKey) S.deleteAfter = run;   // deleted when its "finished" event arrives
  if (!(await stop()) && S.deleteAfter === run) S.deleteAfter = 0;
}
/** Delete the application the last run was on: tracker entry to Trash, row out of the queue, browser tab closed.
 *  Nothing is clicked or submitted. A link that never reached the tracker gets a Trash entry too, so it can come back. */
function deleteRunApp() {
  if (!canDeleteRun()) return;
  const url = S.url, tracked = trackedApp(url), key = normUrl(unwrapHint(url));
  const rows = T.batch.items.filter((i) => i.status !== "running" &&
    (normUrl(unwrapHint(i.url)) === key || (tracked && trackedApp(i.url) === tracked)));
  const item = tracked || cleanApp({ id: uid(), type: "job", company: hostOf(unwrapHint(url)), status: "Started",
    date: today(), url: unwrapHint(url), source: "auto", created: Date.now() });
  const trashed = { kind: "app", item, deletedAt: Date.now() };
  if (tracked) T.apps = T.apps.filter((a) => a !== tracked);
  T.trash.push(trashed);
  T.batch.items = T.batch.items.filter((i) => !rows.includes(i));
  sessionStorage.setItem("deletedRun", deletedRunKey());
  save();
  renderSidebar();
  renderBatch();
  syncStopBtn();
  const name = item.company || hostOf(unwrapHint(url)) || item.role;
  block({ meta: `~/apply  ${clock()}`, cmd: `Deleted ${name}. In Trash.` });
  api("/api/close_run", { urls: [...new Set([url, item.url, ...rows.map((i) => i.url)])].filter(Boolean) }).catch(() => { /* no tab to close */ });
  toastAction(`Deleted ${name}. In Trash.`, "Undo", () => {
    if (T.trash.includes(trashed)) {   // not restored or emptied meanwhile
      T.trash = T.trash.filter((t) => t !== trashed);
      if (tracked) T.apps.push(tracked);
    }
    for (const i of rows) if (!T.batch.items.some((x) => x.url === i.url)) T.batch.items.push(i);
    save();
    renderSidebar();
    renderBatch();
  });
}
function goPressed() {
  if (S.paused) return cont();
  if (S.busy) {
    const links = parseLinks($("#linkInput").value).filter((u) => normUrl(u) !== normUrl(S.url || ""));
    if (!links.length) {
      toast($("#linkInput").value.trim() ? "That link is the one filling now." : "An application is filling. Paste a link to fill it next.", "", 3500);
      return;
    }
    fillNow(links[0]);          // goes next in the queue
    if (links.length > 1) addToBatch(links.slice(1), { quiet: true });
    $("#linkInput").value = "";
    return;
  }
  return startRun($("#linkInput").value, $("#dryRun").checked);
}
function loadIntoApply(url) {
  setTab("apply");
  $("#linkInput").value = url;
  $("#linkInput").focus();
  toast("Link loaded. Press Enter to fill it.", "", 3000);
}

function handle(ev) {
  const replay = ev.seq <= S.replayUntil;
  S.replaying = replay;
  if (["done", "parked", "stopped", "error"].includes(ev.type)) S.endKind = ev.type;
  switch (ev.type) {
    case "start":
      S.run = ev.run; S.pages = {}; S.ai = null; S.resume = null; S.ended = false; S.block = null; S.url = ev.url; S.dry = !!ev.dry;
      S.endKind = ""; S.over = false; S.deleteAfter = 0;
      $("#blocks").replaceChildren();
      if (!replay && normUrl($("#linkInput").value.trim()) === normUrl(ev.url)) $("#linkInput").value = "";
      block({ meta: `~/apply  ${clock()}${ev.dry ? "  --dry-run" : ""}`, cmd: `fill ${ev.url}` });
      renderStats();
      setRunState("busy");
      break;
    case "step":
      stepBlock(ev.text);
      if (!S.paused) setRunState("busy");
      break;
    case "log":
      line(ev.text, "dim");
      break;
    case "resume":
      S.resume = ev;
      resumeLine(ev);
      break;
    case "page": {
      const rows = ev.rows || [];
      S.pages[ev.n] = rows;
      renderStats();
      const c = (s) => rows.filter((r) => r.status === s).length;
      S.need = new Set();   // this page's [needs you] boxes; filling them all continues the run
      line(`Page ${ev.n} (${ev.heading || "untitled"}): ${c("filled")} filled, ${c("guessed")} to check, ${c("kept")} already filled, ${c("unmatched") + c("failed")} not handled.`, "ok");
      // [check] and [AI-written] answers are listed once, in the review sheet at the end (with teach links there).
      for (const r of rows) {
        if (["unmatched", "failed"].includes(r.status) && r.required) {
          line(`[needs you] ${String(r.label || "").slice(0, 80)}: ${String(r.note || "").slice(0, 100)}`, "bad");
          if (r.byHand) { if (!S.replaying) S.need.add(r); } // a signature: typed on the page, so the run waits for Continue
          else teachBox(r, true, S.block, { need: !S.replaying });
        }
      }
      break;
    }
    case "pause": {
      closeBlock();
      const title = { captcha: "Your turn: solve the CAPTCHA", stuck: "Your turn: the page is stuck" }[ev.kind] || "Your turn";
      const b = block({ meta: `~/apply  ${clock()}  paused`, cmd: title, cls: "pause" });
      b.querySelector(".block-out").append(h("p", { text: ev.text }),
        h("p", { class: "muted", text: "The browser stays open. Do it there, then press Continue here." }),
        h("div", { class: "actions" },
          h("button", { class: "btn amber", onclick: cont }, "Continue", h("kbd", { text: "Ctrl+Enter" })),
          h("button", { class: "btn danger", onclick: stop, text: "Stop" })));
      b.dataset.pause = "1";
      if (T.batch.active && T.batch.running && !replay) queuePauseNote(b);
      setRunState("paused");
      if (!replay) { document.title = "Your turn - AutoPilot"; b.querySelector(".btn.amber").focus(); ping("pause"); }
      break;
    }
    case "resumed": {
      clearPark();
      const open = [...document.querySelectorAll('.block[data-pause="1"]:not(.resolved)')];
      for (const b of open) { b.classList.add("resolved"); b.querySelector(".actions")?.remove(); line("Continued.", "dim", b); }
      document.title = "AutoPilot";
      setRunState("busy");
      break;
    }
    case "done": {
      clearPark();
      closeBlock();
      S.ended = true;
      const log = ev.log || {};
      const ai = log.ai_answers || [];
      S.ai = Object.keys(S.pages).length ? ai.length : null;
      renderStats();
      const title = ev.dry ? "Dry run finished." : ev.already ? "Already applied." : ev.closed ? "Job closed." : "Ready for your review and Submit.";
      const b = block({ meta: `~/apply  ${clock()}`, cmd: title, cls: "done" });
      const out = b.querySelector(".block-out");
      out.append(h("p", { text: ev.text }));
      if (!ev.dry && (log.resume || S.resume)) resumeLine(log.resume || S.resume, b);
      if (!ev.dry) out.append(...reviewSheet(log));
      else for (const a of ai) {
        line(`Page ${a.page}: ${String(a.question).slice(0, 100)}`, "ai", b);
        line(`  -> ${String(a.answer).slice(0, 400)}  (${a.from_saved ? "saved earlier" : "new"})`, "ai", b);
      }
      const actions = h("div", { class: "actions" });
      let tracked = null;
      if (!ev.dry) {
        const entry = addFromRun({ started: log.started, url: log.url, opened: log.opened, ats: log.ats, job: log.job,
          date: (log.started || "").slice(0, 10) });
        if (entry) { renderSidebar(); if (!replay) toast(`Added to tracker: ${entry.company || entry.role}`, "ok"); }
        tracked = T.apps.find((a) => normUrl(a.url) === normUrl(log.opened || log.url)) || trackedApp(log.url || "");
        if (tracked && ev.already && !SUBMITTED.has(tracked.status)) markSubmitted(tracked, !!replay);
        if (tracked && !SUBMITTED.has(tracked.status) && !ev.closed) {
          const sub = h("button", { class: "btn small primary", title: "Press this after you click Submit in the browser", onclick: () => {
            markSubmitted(tracked);
            sub.replaceWith(h("span", { class: "tag green", text: "Marked submitted" }));
            renderBatch();
          } }, "I submitted it");
          actions.append(sub);
          const skip = h("button", { class: "btn small ghost", title: "Not applying after all: closes its tab, marks it Skipped (Undo or Restore brings it back)", onclick: () => {
            skipApp(tracked);
            sub.remove();
            skip.replaceWith(h("span", { class: "tag", text: "Skipped" }));
          } }, "Skip");
          actions.append(skip);
        }
        if (tracked) actions.append(h("button", { class: "btn small", onclick: () => openAppDialog(tracked) }, icon("i-brief"), "Open in tracker"));
      }
      if (ai.length) actions.append(h("button", { class: "btn small", onclick: openAnswers }, icon("i-key"), "Saved answers"));
      if (actions.children.length) out.append(actions);
      setRunState("done");
      batchEvent(ev, replay, tracked);
      if (T.batch.active && batchWaiting().length) out.append(h("p", { class: "muted", text: `Queue: moving on to the next link (${batchWaiting().length} waiting). This tab stays open for your review.` }));
      if (!replay) { document.title = "Ready for Submit - AutoPilot"; if (!T.batch.active || !batchWaiting().length) ping("done"); }
      refreshStatus();
      break;
    }
    case "parked": {
      clearPark();
      closeBlock(); S.ended = true;
      for (const b of document.querySelectorAll('.block[data-pause="1"]:not(.resolved)')) { b.classList.add("resolved"); b.querySelector(".actions")?.remove(); }
      const b = block({ meta: `~/apply  ${clock()}`, cmd: "Left for you. The queue moved on." });
      b.querySelector(".block-out").append(h("p", { class: "muted", text: "Its tab stays open as it was, nothing clicked. It is in the queue as \"needs you\": press Show tab to finish it, or Fill again to start it over." }));
      setRunState("idle");
      document.title = "AutoPilot";
      batchEvent(ev, replay);
      break;
    }
    case "stopped":
      clearPark();
      closeBlock(); S.ended = true;
      block({ meta: `~/apply  ${clock()}`, cmd: "Stopped." }).querySelector(".block-out").append(h("p", { class: "muted", text: ev.text }), againButton() || "");
      setRunState("stopped");
      document.title = "AutoPilot";
      batchEvent(ev, replay);
      break;
    case "error": {
      clearPark();
      closeBlock(); S.ended = true;
      const b = block({ meta: `~/apply  ${clock()}`, cmd: "Something needs your attention.", cls: "error" });
      b.querySelector(".block-out").append(h("p", { text: ev.text }), againButton() || "");
      setRunState("error");
      document.title = "AutoPilot";
      batchEvent(ev, replay);
      if (!replay) ping("pause");
      break;
    }
    case "finished":
      closeBlock();
      if (!S.ended) {
        block({ meta: `~/apply  ${clock()}`, cmd: `Run ended: ${ev.outcome}` });
        setRunState("idle");
      } else if (S.busy) setRunState("idle");
      S.over = true;
      batchEvent(ev, replay);
      syncStopBtn();
      if (S.deleteAfter && S.deleteAfter === ev.run) {   // Shift+click on Stop
        S.deleteAfter = 0;
        if (S.endKind === "done") toast("It reached its final page before Stop, so it was not deleted.", "warn", 6000);
        else deleteRunApp();
      }
      break;
    default:
      break;
  }
  S.replaying = false;
}

/** "Fill again": start the last run's link over (hidden while the queue runs; the queue has its own Retry). */
function againButton() {
  const url = S.url, dry = S.dry;
  if (!url || (T.batch.active && T.batch.running)) return null;
  return h("div", { class: "actions" }, h("button", { class: "btn small", onclick: async (e) => {
    const b = e.currentTarget;
    if (S.busy) { fillNow(url); return; }
    b.disabled = true;
    if (!(await startRun(url, dry, { force: true }))) b.disabled = false;
  } }, "Fill again"));
}

/** One list to read before Submit: what to check, what was left blank, and how much came from the profile. */
function reviewSheet(log) {
  const rows = [];
  const seen = new Map();   // a page filled twice (after a pause) keeps its last pass
  for (const p of log.pages || []) for (const r of p.rows || []) seen.set(p.n + "|" + (r.label || r.id), { ...r, page: p.n });
  for (const r of seen.values()) rows.push(r);
  const aiQ = new Set((log.ai_answers || []).map((a) => String(a.question).slice(0, 80).toLowerCase()));
  const isAi = (r) => r.rule === "claude" || /Claude/.test(r.note || "") || aiQ.has(String(r.label || "").slice(0, 80).toLowerCase());
  const check = rows.filter((r) => r.status === "guessed");
  const blank = rows.filter((r) => ["unmatched", "failed"].includes(r.status));
  const sure = rows.filter((r) => ["filled", "kept"].includes(r.status)).length;
  const tr = (r, kind, cls) => {
    const v = h("td", { class: "v" }, h("div", { class: "clip", text: String(kind === "Blank" ? (r.note || "") : (r.value ?? "")).slice(0, 300) }));
    const row = h("tr", { class: cls }, h("td", { text: "p" + r.page }), h("td", { text: kind }),
      h("td", { class: "q", text: String(r.label || "(unnamed field)").slice(0, 120) }), v);
    if (r.label) v.append(teachParts(r, { compact: true }));
    return [row];
  };
  const aiCount = check.filter(isAi).length;
  const list = [...check.flatMap((r) => tr(r, isAi(r) ? "AI-written" : "Check", isAi(r) ? "ai" : "warn")),
    ...blank.flatMap((r) => tr(r, "Blank", r.required ? "bad" : "muted"))];
  const intro = aiCount ? [h("p", { class: "muted", text: `${aiCount} answer(s) were written by AI. Check them (purple, below). Type a better answer on any row and press Enter.` })] : [];
  return [...intro, h("details", { class: "review-sheet", open: list.length > 0 },
    h("summary", { text: `Review sheet: ${check.length} to check, ${blank.length} left blank, ${sure} filled from your profile and approved answers` }),
    list.length ? h("table", { class: "table" }, h("tbody", {}, list)) : h("p", { class: "muted", text: "Nothing to check: every field came from your profile or approved answers." }))];
}

async function pump() {
  let warned = false;
  for (;;) {
    try {
      const r = await api(`/api/events?after=${S.seq}&wait=20`);
      if (!S.online) { S.online = true; toast("Connected again.", "ok", 2000); }
      warned = false;
      if (r.seq < S.seq) S.seq = r.seq;   // the server restarted
      for (const ev of r.events) { S.seq = Math.max(S.seq, ev.seq); handle(ev); }
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) { appRestarted(); return; }
      S.online = false;
      if (!warned) { toast("Lost the connection to the app. Retrying...", "warn"); warned = true; }
      await sleep(2500);
    }
  }
}
function appRestarted() {
  closeBlock();
  const b = block({ meta: "~/apply", cmd: "The app was restarted.", cls: "error" });
  b.querySelector(".block-out").append(h("p", { text: "Reload this window to reconnect. Your tracker is saved." }),
    h("div", { class: "actions" }, h("button", { class: "btn primary", onclick: () => location.reload(), text: "Reload" })));
}

// ---------------------------------------------------------------- status, answers, history, profile
async function refreshStatus() {
  let st;
  try { st = await api("/api/status"); } catch { return null; }
  NETWORK_LINKS = Array.isArray(st.networks) ? st.networks : [];
  const pill = $("#claudePill");
  const msg = st.claude || "";
  pill.title = msg;
  pill.className = "claude-pill " + (/^Claude: signed in/.test(msg) ? "ok" : /not|failed/i.test(msg) ? "bad" : "warn");
  pill.querySelector("span").textContent = /^Claude: signed in/.test(msg) ? (/pro/i.test(msg) ? "Claude Pro" : "Claude ready")
    : /not signed in|not found|failed/i.test(msg) ? "Claude off" : "Claude";
  const badge = $("#reviewBadge");
  badge.hidden = !st.review;
  badge.textContent = st.review > 99 ? "99+" : String(st.review || "");
  $("#answersBtn").title = st.review ? `Saved answers: ${st.review} to review` : "Saved answers";
  return st;
}

async function openAnswers() {
  let list;
  try { list = (await api("/api/answers")).answers; } catch (e) { toast(e.message, "bad", 7000); return; }
  const only = h("input", { type: "checkbox", id: "onlyReview", checked: list.some((a) => a.review) });
  const flagged = list.filter((a) => (a.issues || []).length).length;
  const issuesOnly = h("input", { type: "checkbox", id: "onlyIssues" });
  const search = h("input", { type: "search", class: "answers-search", placeholder: "Search questions and answers", autocomplete: "off",
    "aria-label": "Search saved answers" });
  const approveAll = h("button", { class: "btn small primary", type: "button" });
  const table = h("div");
  const body = h("div", {}, h("div", { class: "answers-tools" }, search, approveAll), table);
  let rows = [];
  approveAll.addEventListener("click", async () => {
    const keys = rows.filter((a) => a.review).map((a) => a.key);
    if (!keys.length) return;
    try { await api("/api/answers/approve_many", { keys }); } catch (e) { toast(e.message, "bad"); return; }
    for (const a of rows) a.review = false;
    toast(`Approved ${keys.length} answer${keys.length === 1 ? "" : "s"}.`, "ok", 2500);
    draw(); refreshStatus();
  });
  const draw = () => {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    rows = list.filter((a) => (!only.checked || a.review) && (!issuesOnly.checked || (a.issues || []).length) && words.every((w) => (a.q + " " + a.v).toLowerCase().includes(w)));
    const pending = rows.filter((a) => a.review).length;
    approveAll.textContent = `Approve all ${pending} shown`;
    approveAll.hidden = !pending;
    if (!rows.length) { table.replaceChildren(h("p", { class: "muted", text: words.length ? "No saved answers match." : only.checked ? "Nothing needs review." : "No saved answers yet." })); return; }
    table.replaceChildren(h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Question", "Answer", "From", "Used for", ""].map((t) => h("th", { text: t })))),
      h("tbody", {}, rows.map((a) => {
        const vCell = h("td", { class: "v" }, h("div", { class: "clip", text: a.v }));
        const act = h("td", { class: "act" });
        const issues = (a.issues || []).map((t) => h("small", { class: "issue", text: "⚠ " + t }));
        const tr = h("tr", { class: a.review ? "review" : "" }, h("td", { class: "q" }, a.q, ...issues), vCell,
          h("td", { text: a.from }), h("td", { class: "v", text: a.scope }), act);
        const post = async (what, extra = {}) => {
          try { await api(`/api/answers/${what}`, { key: a.key, ...extra }); return true; } catch (e) { toast(e.message, "bad"); return false; }
        };
        if (a.review) act.append(h("button", { class: "btn small primary", onclick: async () => {
          if (await post("approve")) { a.review = false; draw(); refreshStatus(); }
        } }, "Approve"), " ");
        act.append(h("button", { class: "btn small", onclick: () => {
          const ta = h("textarea", { class: "answer-edit" }, a.v);
          vCell.replaceChildren(ta, h("div", { class: "actions" },
            h("button", { class: "btn small primary", onclick: async () => {
              if (await post("update", { value: ta.value })) { a.v = ta.value.trim(); a.review = false; draw(); refreshStatus(); }
            } }, "Save"),
            h("button", { class: "btn small ghost", onclick: draw, text: "Cancel" })));
          ta.focus();
        } }, "Edit"), " ",
        confirmButton("Delete", "Sure?", async () => { if (await post("delete")) { list = list.filter((x) => x !== a); draw(); refreshStatus(); } }));
        return tr;
      }))));
  };
  only.addEventListener("change", draw);
  issuesOnly.addEventListener("change", draw);
  search.addEventListener("input", draw);
  draw();
  openModal("Saved answers", body, [
    h("label", { class: "toggle" }, only, h("span", { class: "track" }), h("span", { text: "Only needs review" })),
    ...(flagged ? [h("label", { class: "toggle" }, issuesOnly, h("span", { class: "track" }), h("span", { text: `Only with problems (${flagged})` }))] : []),
    h("span", { class: "spacer" }),
    h("button", { class: "btn ghost", onclick: () => api("/api/open", { what: "answers" }).catch((e) => toast(e.message, "bad")), text: "Open the file" }),
    h("button", { class: "btn", onclick: closeModal, text: "Done" })], true);
}

const runKey = (logName) => {
  const m = String(logName || "").match(/^(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(\d{2})_/);
  return m ? `${m[1]}T${m[2]}:${m[3]}:${m[4]}` : "";
};

async function importHistory({ quiet = true } = {}) {
  let runs;
  try { runs = (await api("/api/history")).runs; } catch { return 0; }
  let added = 0;
  for (const r of runs) {
    if (r.outcome !== "final page") continue;
    const started = runKey(r.log) || r.date;
    if (addFromRun({ started, url: r.url, opened: r.link, ats: r.ats, job: { company: r.company, title: r.role },
      date: String(r.date || "").slice(0, 10) })) added++;
  }
  if (added) { renderSidebar(); if (!quiet) toast(`Added ${added} past application(s) to the tracker.`, "ok"); }
  return added;
}

async function openHistory() {
  let runs;
  try { runs = (await api("/api/history")).runs; } catch (e) { toast(e.message, "bad"); return; }
  const body = runs.length ? h("table", { class: "table" },
    h("thead", {}, h("tr", {}, ["When", "Company", "Role", "Result", "AI", ""].map((t) => h("th", { text: t })))),
    h("tbody", {}, [...runs].reverse().map((r) => h("tr", {},
      h("td", { class: "v", text: r.date || "" }), h("td", { text: r.company || hostOf(r.link) }),
      h("td", {}, h("div", { class: "clip", text: r.role || "" })),
      h("td", {}, h("span", { class: "tag " + (r.outcome === "final page" ? "green" : /error/.test(r.outcome) ? "red" : ""), text: r.outcome || "" })),
      h("td", { class: "v", text: String(r.ai_answers ?? "") }),
      h("td", { class: "act" },
        h("button", { class: "btn small", title: "Add this run to the tracker", onclick: () => {
          const entry = addFromRun({ started: runKey(r.log) || r.date, url: r.url, opened: r.link, ats: r.ats,
            job: { company: r.company, title: r.role }, date: String(r.date || "").slice(0, 10) });
          if (entry) { renderSidebar(); toast(`Added ${entry.company || entry.role}.`, "ok"); } else toast("Already in the tracker (or deleted on purpose).");
        } }, icon("i-plus"), "Track"), " ",
        r.log ? h("button", { class: "btn small ghost", onclick: () => api("/api/open", { what: "log", name: r.log }).catch((e) => toast(e.message, "bad")), text: "Log" }) : null)))))
    : h("p", { class: "muted", text: "No runs yet." });
  openModal("Run history", body, [h("span", { class: "spacer" }), h("button", { class: "btn", onclick: closeModal, text: "Done" })], true);
}

function openProfile() {
  const result = h("p", { class: "muted", text: "profile.yaml holds your contact details, education, work, skills and salary rule." });
  const body = h("div", {}, result);
  if (T.accounts.length) {
    body.append(h("h3", { class: "modal-sub", text: "Portal accounts" }), h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Site", "ATS", "Status", "Date", "Notes"].map((t) => h("th", { text: t })))),
      h("tbody", {}, T.accounts.map((a) => h("tr", {}, h("td", { text: a.site }), h("td", { class: "v", text: a.ats }),
        h("td", { text: a.status }), h("td", { class: "v", text: a.date }), h("td", { class: "v" }, h("div", { class: "clip", text: a.notes })))))));
  }
  openModal("Profile", body, [
    h("button", { class: "btn", onclick: () => api("/api/open", { what: "profile" }).catch((e) => toast(e.message, "bad")) }, "Open profile.yaml"),
    h("button", { class: "btn", onclick: async () => {
      try { const r = await api("/api/profile/check"); result.textContent = r.text; result.className = r.ok ? "line ok" : "line bad"; }
      catch (e) { result.textContent = e.message; }
    } }, "Check profile"),
    h("span", { class: "spacer" }), h("button", { class: "btn", onclick: closeModal, text: "Done" })]);
}

function openKeys() {
  const rows = [["Ctrl+K", "Jump to any application, person, firm or action"], ["Shift+Enter", "Queue the link instead of filling it now"],
    ["Right-click an application", "Quick status, I submitted it, fill or queue"], ["Ctrl+= / Ctrl+- / Ctrl+0", "Zoom in, out, reset (desktop window)"], ["Ctrl+1 / Alt+1", "Today tab (to-dos, deadlines, follow-ups)"], ["Ctrl+2 / Alt+2", "Apply tab"], ["Ctrl+3 / Alt+3", "Resume tab (edit your resume as LaTeX, built with Tectonic)"], ["Ctrl+4 / Alt+4", "Jobs tab (paid jobs near Fairview or remote)"], ["Ctrl+5 / Alt+5", "Recruiting tab"], ["Ctrl+6 / Alt+6", "Stats tab"], ["Ctrl+B", "Show or hide the tracker"],
    ["Ctrl+L", "Jump to the link box"], ["Enter", "Fill the pasted link"], ["Shift+click Stop", "Stop the application and move it to Trash"], ["Ctrl+Enter", "Continue after a pause (or save a form)"],
    ["/", "Search the tracker"], ["Esc", "Close a dialog"], ["?", "This list"]];
  openModal("Keyboard shortcuts", h("div", { class: "keys" }, rows.flatMap(([k, t]) => [h("kbd", { text: k }), h("span", { text: t })])),
    [h("span", { class: "spacer" }), h("button", { class: "btn", onclick: closeModal, text: "Done" })]);
}

// ---------------------------------------------------------------- full-time recruiting
function openRecruitingDialog(kind, item = {}) {
  const firm = kind === "firm";
  const statuses = firm ? FIRM_STATUSES : CHAT_STATUSES;
  const input = (name, label, type = "text") =>
    field(label, h("input", { name, type, value: item[name] || (name === "date" ? today() : "") }));
  const f = h("form", { class: "form" },
    firm ? input("company", "Company") : [
      input("person", "Person"), input("firm", "Firm"), input("title", "Role / title"),
      input("date", "Date", "date"), input("time", "Time", "time")
    ],
    field("Status", select("status", statuses.map((s) => [s, s]), item.status || statuses[0])),
    field("Notes", h("textarea", { name: "notes" }, item.notes || ""), true),
    !firm && input("followup", "Follow-up date", "date"),
    !firm && h("label", { class: "check-field" }, h("input", { type: "checkbox", name: "thankYou", checked: item.thankYou }), "Thank-you sent"),
    h("div", { class: "err", role: "alert" }));
  if (!firm) {
    f.elements.firm.setAttribute("list", "targetCompanies");
    f.append(h("datalist", { id: "targetCompanies" }, T.firms.map((x) => h("option", { value: x.company }))));
  }
  const [collection, clean] = records.get(kind);
  const submit = () => {
    const v = Object.fromEntries(new FormData(f));
    const entry = clean({ ...v, id: item.id || uid(), thankYou: !!f.elements.thankYou?.checked });
    if (!entry || (!firm && !entry.date)) {
      $(".err", f).textContent = firm ? "Enter a company." : "Enter a person and a chat date.";
      return;
    }
    if (item.id) Object.assign(item, entry); else T[collection].push(entry);
    save(); closeModal();
  };
  f.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  f.addEventListener("keydown", (e) => { if (e.ctrlKey && e.key === "Enter") { e.preventDefault(); submit(); } });
  const foot = [];
  if (item.id) foot.push(trashButton(kind, item));
  foot.push(h("span", { class: "spacer" }), h("button", { class: "btn ghost", onclick: closeModal }, "Cancel"),
    h("button", { class: "btn primary", onclick: submit }, item.id ? "Save" : "Add"));
  openModal((item.id ? "Edit " : "Add ") + (firm ? "target firm" : "coffee chat"), f, foot);
}

function renderRecruiting() {
  const row = (kind, item, title, detail) => h("button", { class: "recruit-row", onclick: () => openRecruitingDialog(kind, item) },
    h("span", {}, h("span", { class: "recruit-name", text: title }), detail && h("small", { text: detail })),
    h("span", { class: "tag", text: item.status }));
  const empty = (text) => h("p", { class: "muted", text });
  const firms = [...T.firms].sort((a, b) => a.company.localeCompare(b.company));
  $("#firmList").replaceChildren(...(firms.length ? firms.map((f) => row("firm", f, f.company, f.notes)) : [empty("No target firms yet.")]));
  const now = today() + " " + clock().slice(0, 5);
  const when = (c) => c.date + " " + (c.time || "23:59");
  const upcoming = [], past = [];
  for (const chat of T.chats) {
    (chat.status === "Scheduled" && when(chat) >= now ? upcoming : past).push(chat);
  }
  const list = $("#chatList");
  list.replaceChildren();
  for (const [heading, chats, direction] of [["Upcoming", upcoming, 1], ["Past and closed", past, -1]]) {
    list.append(h("h3", { class: "modal-sub", text: heading }));
    chats.sort((a, b) => direction * when(a).localeCompare(when(b)));
    if (!chats.length) list.append(empty(heading === "Upcoming" ? "No upcoming chats." : "No past or closed chats."));
    for (const c of chats) {
      const detail = [c.title, [c.date, c.time].filter(Boolean).join(" "), c.thankYou && "Thank-you sent",
        c.followup && "Follow up " + c.followup, c.notes].filter(Boolean).join(" · ");
      list.append(row("chat", c, [c.person, c.firm].filter(Boolean).join(" · "), detail));
    }
  }
}

// ---------------------------------------------------------------- application statistics
function renderTrackerStats() {
  const submitted = T.apps.filter((a) => SUBMITTED.has(a.status) && STAGES.includes(a.stage) && statsMatch(a));
  const counts = STAGES.map((_, i) => submitted.filter((a) => STAGES.indexOf(a.stage) >= i).length);
  const total = submitted.length;
  const ratio = (n, d, suffix = "%") => d ? Number((100 * n / d).toFixed(1)) + suffix : "—";
  const responses = submitted.filter((a) => a.status !== "Submitted" || a.stage !== "Applied").length;
  const rejections = submitted.filter((a) => a.status === "Rejected").length;
  const table = (() => {
    const N = STAGES.length, W = 1000, CW = W / N, CY = 128, MAXH = 170, MINH = 28, H = 306;
    const cols = ["#8ecbf5", "#7fb8f0", "#8fa8f2", "#a29cf5", "#b99af0", "#7fcf9f"];
    const ht = counts.map((n) => total ? (n ? Math.max(MINH, Math.sqrt(n / total) * MAXH) : MINH * .6) : MINH);
    let body = "";
    STAGES.forEach((st, i) => {
      const x0 = i * CW + 2, x1 = (i + 1) * CW - 2;
      const hl = ht[i], hr = i + 1 < N ? ht[i + 1] : hl * .8;
      const name = i ? st : "Applications";
      const pct = ratio(counts[i], total);
      const pts = `${x0},${CY - hl / 2} ${x1},${CY - hr / 2} ${x1},${CY + hr / 2} ${x0},${CY + hl / 2}`;
      body += `<g class="fn-stage" data-delay="${i * 80}"><title>${name}: ${counts[i]} (${pct} of applications${i ? ", " + ratio(counts[i], counts[i - 1]) + " of previous stage" : ""})</title>` +
        `<polygon points="${pts}" fill="${cols[i]}"/>` +
        `<text x="${(x0 + x1) / 2}" y="${CY + 6}" class="fn-n">${counts[i]}</text>` +
        `<text x="${(x0 + x1) / 2}" y="22" class="fn-name">${name}</text>` +
        `<text x="${(x0 + x1) / 2}" y="${H - 14}" class="fn-sub">${pct} of applied</text></g>`;
      if (i) {
        const r2 = ratio(counts[i], counts[i - 1]), bx = i * CW, lost = counts[i - 1] - counts[i];
        body += `<g class="fn-conv"><title>${r2} of the previous stage moved on, ${lost} did not</title><rect x="${bx - 28}" y="${H - 66}" width="56" height="18" rx="9"/><text x="${bx}" y="${H - 53}">${r2}</text>` +
          `<text x="${bx}" y="${H - 34}" class="fn-lost">\u2212${lost} lost</text></g>`;
      }
    });
    const wrap = h("div", { class: "funnel", id: "funnel" });
    wrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Application funnel">${body}</svg>`;
    for (const g of wrap.querySelectorAll(".fn-stage")) g.style.animationDelay = g.dataset.delay + "ms";
    return wrap;
  })();
  const kpis = h("div", { class: "kpis" }, [
    ["Applied", total, "total submitted", "#8ecbf5"],
    ["Response rate", ratio(responses, total), responses + " heard back", "#8fa8f2"],
    ["Interview rate", ratio(counts[2], total), counts[2] + " reached interviews", "#b19cf5"],
    ["Final round", counts[4], ratio(counts[4], total) + " of applied", "#b99af0"],
    ["Offers", counts[5], ratio(counts[5], total) + " of applied", "#7fcf9f"]
  ].map(([label, value, sub, color]) => { const d = h("div", { class: "kpi" }, h("span", { text: label }), h("b", { text: String(value) }), h("em", { text: sub })); d.style.setProperty("--k", color); return d; }));
  const bars = (pairs) => {
    const peak = Math.max(1, ...pairs.map(([, n]) => n));
    return pairs.map(([label, n]) => {
      const fill = h("i");
      fill.style.width = (n / peak * 100) + "%";
      return h("div", { class: "bar-row" }, h("span", {}, label),
        h("span", { class: "bar-track", "aria-hidden": "true" }, fill), h("span", {}, n));
    });
  };
  const section = (title, ...children) => h("section", { class: "block" }, h("h2", { class: "block-cmd", text: title }), ...children);
  const months = [...grouped(submitted, monthKey)].sort(([a], [b]) => (a === "none") - (b === "none") || b.localeCompare(a));
  const weekAgo = (() => { const d = new Date(Date.now() - 6 * 864e5); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; })();
  const thisWeek = submitted.filter((a) => (a.date || "") >= weekAgo);
  const bySource = new Map();
  for (const a of submitted) {
    const src = { finder: "Job finder", local: "Local finder", auto: "Pasted link", jobspy: "Job search", import: "Imported" }[a.source] || "Added by hand";
    const r = bySource.get(src) || [0, 0];
    r[0]++; if (a.status !== "Submitted" || a.stage !== "Applied") r[1]++;
    bySource.set(src, r);
  }
  const recap = section("This week",
    h("dl", { class: "metrics week" }, [
      ["Submitted (last 7 days)", thisWeek.length],
      ["Ready to submit now", T.apps.filter((a) => a.status === "Ready to submit").length],
      ["New postings saved", T.apps.filter((a) => ["finder", "local"].includes(a.source) && (a.date || "") >= weekAgo).length]
    ].map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, String(value))))),
    bySource.size ? h("table", { class: "table" }, h("thead", {}, h("tr", {}, ["Where it came from", "Applications", "Responses", "Rate"].map((t) => h("th", { text: t })))),
      h("tbody", {}, [...bySource].sort((x, y) => y[1][0] - x[1][0]).map(([src, [n, r]]) => h("tr", {}, h("td", { text: src }), h("td", { text: String(n) }),
        h("td", { text: String(r) }), h("td", { text: ratio(r, n) })))))
      : h("p", { class: "muted", text: "No submitted applications yet." }));
  $("#trackerStats").replaceChildren(recap, section("Your data",
    h("p", { class: "muted", text: "Export the tracker for a spreadsheet, or restore it from the automatic daily backups." }),
    h("div", { class: "actions" }, h("button", { class: "btn small", onclick: exportCsv }, "Export CSV"),
      h("button", { class: "btn small ghost", onclick: openBackups }, "Backups"))),
  section("Application funnel", kpis, table,
    h("p", { class: "muted" }, "Each application counts through its furthest stage. Shape heights are square-root scaled so small stages stay visible; pills show the share that moved on from the stage before. Rates exclude Saved, Started, Ready to submit and Skipped.")),
    section("Outcomes", h("dl", { class: "metrics" }, [
      ["Response rate", ratio(responses, total)], ["Rejection rate", ratio(rejections, total)],
      ["Interviews per 100 applications", ratio(counts[2], total, "")]
    ].map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, value)))),
    h("p", { class: "muted" }, "A response is an assessment, interview, offer or rejection. Each application counts once.")),
    section("Counts by status", bars(STATUSES.map((s) => [s, T.apps.filter((a) => a.status === s).length]))),
    section("Applications per month", months.length ? bars(months.map(([key, apps]) => [monthLabel(key), apps.length]))
      : h("p", { class: "muted" }, "No submitted applications yet.")));
}

// ---------------------------------------------------------------- the window itself (frameless desktop window)
const ZOOMS = [0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25];
const SEE_THROUGH = [1, 0.95, 0.92, 0.88, 0.82, 0.75];
let VIEW = { zoom: 1, opacity: 0.92, max_zoom: 1.5 };
const winApi = () => (window.pywebview && window.pywebview.api && window.pywebview.api.set_view ? window.pywebview.api : null);

async function setView(zoom, opacity) {
  const api = winApi();
  if (!api) return;
  try { VIEW = await api.set_view(zoom, opacity); } catch (e) { toast(String(e.message || e), "bad"); }
  if (!$("#viewPop").hidden) renderViewPop();
}
function stepZoom(dir) {
  if (dir === 0) return setView(1, VIEW.opacity);
  const fits = ZOOMS.filter((z) => z <= VIEW.max_zoom + 0.001);
  const next = dir > 0 ? fits.find((z) => z > VIEW.zoom + 0.005) : [...fits].reverse().find((z) => z < VIEW.zoom - 0.005);
  if (next) setView(next, VIEW.opacity);
}
function renderViewPop() {
  const pct = (z) => `${Math.round(z * 100)}%`;
  $("#viewPop").replaceChildren(
    h("h3", { text: "Zoom" }),
    h("div", { class: "row" },
      h("button", { class: "btn small", title: "Zoom out (Ctrl+-)", onclick: () => stepZoom(-1), text: "-" }),
      h("span", { class: "val", text: pct(VIEW.zoom) }),
      h("button", { class: "btn small", title: "Zoom in (Ctrl+=)", onclick: () => stepZoom(1), text: "+" }),
      h("button", { class: "btn small ghost", title: "Ctrl+0", onclick: () => stepZoom(0), text: "Reset" })),
    h("div", { class: "chips" }, ZOOMS.map((z) => h("button", { class: "chip" + (Math.abs(z - VIEW.zoom) < 0.005 ? " on" : ""),
      disabled: z > VIEW.max_zoom + 0.001, title: z > VIEW.max_zoom + 0.001 ? "Too big for this screen" : "",
      onclick: () => setView(z, VIEW.opacity), text: pct(z) }))),
    h("h3", { text: "See-through" }),
    h("div", { class: "chips" }, SEE_THROUGH.map((o) => h("button", { class: "chip" + (Math.abs(o - VIEW.opacity) < 0.005 ? " on" : ""),
      onclick: () => setView(VIEW.zoom, o), text: o === 1 ? "Off" : pct(1 - o) }))),
    h("p", { class: "note", text: "The window keeps a set size; zoom scales everything. Saved for next time." }));
}
function toggleViewPop(force) {
  const pop = $("#viewPop");
  const open = force ?? pop.hidden;
  if (!open) { pop.hidden = true; $("#viewBtn").classList.remove("on"); return; }
  renderViewPop();
  const r = $("#viewBtn").getBoundingClientRect();
  pop.style.top = `${Math.round(r.bottom + 6)}px`;
  pop.style.right = `${Math.max(8, Math.round(window.innerWidth - r.right))}px`;
  pop.hidden = false;
  $("#viewBtn").classList.add("on");
}

// ---------------------------------------------------------------- frosted glass: what is behind the window
// The desktop window sends a blurred, darkened picture of the screen under it (plus a margin), and while the
// window is dragged only the offset of where it was taken. The panels' glass sits on top of it.
let BACKDROP = null;
window.applyBackdrop = (d) => {
  let img = $("#backdrop");
  if (!img) {
    img = document.createElement("img");
    img.id = "backdrop"; img.className = "backdrop"; img.alt = ""; img.setAttribute("aria-hidden", "true");
    $("#app").prepend(img);
  }
  BACKDROP = d;
  img.onload = () => { document.body.classList.add("has-backdrop"); window.applyBackdropShift(0, 0); };
  img.src = d.src;
};
window.applyBackdropShift = (dx, dy) => {
  const img = $("#backdrop");
  if (!img || !BACKDROP) return;
  const k = document.documentElement.clientWidth / BACKDROP.w;     // screen pixels to page pixels
  img.style.width = `${(BACKDROP.w + 2 * BACKDROP.mx) * k}px`;
  img.style.height = `${(BACKDROP.h + 2 * BACKDROP.my) * k}px`;
  img.style.transform = `translate(${-(BACKDROP.mx + dx) * k}px, ${-(BACKDROP.my + dy) * k}px)`;
};

function setupWindow() {
  const ready = async () => {
    const api = winApi();
    if (!api || document.body.classList.contains("in-window")) return;
    document.body.classList.add("in-window");
    $("#winCtrls").hidden = false;
    $("#viewBtn").hidden = false;
    try { VIEW = await api.get_view(); } catch { /* keep defaults */ }
    watchShape();
  };
  $("#viewBtn").hidden = true;          // only the desktop window can zoom itself
  window.addEventListener("pywebviewready", ready);
  ready();
  $("#viewBtn").addEventListener("click", (e) => { e.stopPropagation(); toggleViewPop(); });
  document.addEventListener("mousedown", (e) => {
    if (!$("#viewPop").hidden && !$("#viewPop").contains(e.target) && !$("#viewBtn").contains(e.target)) toggleViewPop(false);
  });
  $("#winMin").addEventListener("click", () => window.pywebview?.api?.minimize());
  let armed = null;
  $("#winClose").addEventListener("click", () => {
    if (S.busy && !armed) {
      toast("An application is still open. Press X again to close the app (its browser closes too).", "warn", 3500);
      armed = setTimeout(() => { armed = null; }, 3500);
      return;
    }
    window.pywebview?.api?.close();
  });
}

// ---------------------------------------------------------------- the window's shape
// Only the two floating panels (and any open dialog, menu or toast) are window: the space around and between
// them is cut away, so the desktop shows there and clicks go through to it. The desktop window does the cutting.
let SHAPE = { raf: 0, last: "" };
function reshapeWindow(force) {
  const api = winApi();
  if (!api || !api.set_shape || !document.body.classList.contains("in-window")) return;
  cancelAnimationFrame(SHAPE.raf);
  SHAPE.raf = requestAnimationFrame(() => {
    const parts = [];
    const add = (el) => {
      if (!el || el.hidden || !el.isConnected) return;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") return;
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) return;
      parts.push([Math.floor(r.left), Math.floor(r.top), Math.ceil(r.width), Math.ceil(r.height), parseFloat(cs.borderTopLeftRadius) || 0]);
    };
    // the tracker and the main panel touch, each with its own rounded corners (smaller on the inner seam side):
    // a full round rect with the outer radius, plus the seam-side half with the inner radius
    const side = $("#sidebar"), main = $(".main");
    const shown = (el) => el && !el.hidden && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden";
    const sr = shown(side) ? side.getBoundingClientRect() : null, mr = shown(main) ? main.getBoundingClientRect() : null;
    const pane = (r, outer, inner, seamRight) => {
      if (!r || r.width < 1 || r.height < 1) return;
      const L = Math.floor(r.left), T = Math.floor(r.top), W = Math.ceil(r.width), H = Math.ceil(r.height);
      parts.push([L, T, W, H, outer]);
      if (inner < outer) { const half = Math.ceil(W / 2); parts.push(seamRight ? [L + W - half, T, half, H, inner] : [L, T, half, H, inner]); }
    };
    const outerR = mr ? parseFloat(getComputedStyle(main).borderTopRightRadius) || 0 : 0;
    if (sr && mr && sr.width >= 1) {
      pane(sr, outerR, parseFloat(getComputedStyle(side).borderTopRightRadius) || 0, true);
      pane(mr, outerR, parseFloat(getComputedStyle(main).borderTopLeftRadius) || 0, false);
    } else if (mr) {
      pane(mr, outerR, outerR, false);
    }
    document.querySelectorAll(".modal, .popover, .ctx-menu, .toast").forEach(add);
    const w = document.documentElement.clientWidth;
    const key = JSON.stringify([parts, w]);
    if (!force && key === SHAPE.last) return;
    SHAPE.last = key;
    api.set_shape(parts, w).then((ok) => document.body.classList.toggle("shaped", !!ok)).catch(() => {});
  });
}
window.reshapeWindow = reshapeWindow;
function watchShape() {
  const again = () => reshapeWindow();
  const ro = new ResizeObserver(again);
  ro.observe($("#sidebar")); ro.observe($(".main"));
  new MutationObserver(again).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["hidden", "class", "style"] });
  window.addEventListener("resize", again);
  document.addEventListener("animationend", again, true);     // a toast or dialog that slid into place
  document.addEventListener("transitionend", again, true);
  reshapeWindow(true);
}

// ---------------------------------------------------------------- productivity: shared helpers
/** LinkedIn's redirect pages carry the employer link in ?url=; compare on that so one job is one entry. */
function unwrapHint(u) {
  try {
    const x = new URL(String(u || "").trim());
    if (/linkedin\.com$/i.test(x.hostname) && /\/safety\/go|\/externalApply\//.test(x.pathname)) {
      const t = x.searchParams.get("url");
      if (t && /^https?:\/\//i.test(t)) return t;
    }
  } catch { /* not a URL */ }
  return String(u || "").trim();
}
/** The tracker entry for a link, if there is one. */
let APP_INDEX = { apps: null, n: -1, saves: -1, map: null };
function trackedApp(url) {
  const ix = APP_INDEX;
  if (ix.apps !== T.apps || ix.n !== T.apps.length || ix.saves !== saves) {
    const map = new Map();
    for (const a of T.apps) {   // first entry wins, as the old scan did
      if (!a.url) continue;
      for (const k of [normUrl(a.url), normUrl(unwrapHint(a.url))]) if (k && !map.has(k)) map.set(k, a);
    }
    APP_INDEX = { apps: T.apps, n: T.apps.length, saves, map };
  }
  return APP_INDEX.map.get(normUrl(url)) || APP_INDEX.map.get(normUrl(unwrapHint(url))) || null;
}
const appName = (a) => [a.company || hostOf(a.url), a.role].filter(Boolean).join(" · ");

/** Where an application's name links to: its program page, else its posting, else a web search for it. */
function infoLink(a) {
  if (a.info) return { url: a.info, what: "Program page" };
  if (/^https?:\/\//i.test(a.url || "")) return { url: unwrapHint(a.url), what: "Posting" };
  const q = [a.company, a.role].filter(Boolean).join(" ");
  if (!q) return null;
  return { url: "https://www.google.com/search?" + new URLSearchParams({ q: q + " careers" }), what: "Web search (no link saved yet)" };
}
async function openWeb(url) {
  try { await api("/api/open", { what: "web", url }); } catch (e) { toast(e.message, "bad"); }
}
/** The application's name as a link. It opens in your normal browser, never inside the app window. */
function appLink(a, text = appName(a), cls = "app-link") {
  const link = infoLink(a);
  if (!link) return h("span", { text });
  return h("a", { class: cls + (link.what.startsWith("Web search") ? " searched" : ""), href: link.url,
    title: `${link.what}: ${link.url}`, onclick: (e) => { e.preventDefault(); e.stopPropagation(); openWeb(link.url); } }, text);
}

/** One click after you press Submit in the browser: status Submitted, stage Applied, dated today. */
function markSubmitted(a, quiet = false) {
  a.status = "Submitted";
  if (!STAGES.includes(a.stage)) a.stage = "Applied";
  a.date = today();
  save();
  renderSidebar();
  if (!quiet) toast(`Marked ${a.company || a.role || "it"} as submitted.`, "ok", 2500);
}
/** Skip: you changed your mind. The entry stays (status Skipped, restorable), leaves Today and the queue,
 *  and the browser tab its fill stopped on is closed. Nothing is ever clicked or submitted. */
function skipApp(a) {
  if (a.status !== "Skipped") a.skippedFrom = a.status;
  a.status = "Skipped";
  const urls = new Set([a.url].filter(Boolean));
  T.batch.items = T.batch.items.filter((i) => {
    const mine = i.status !== "running" && trackedApp(i.url) === a;
    if (mine) urls.add(i.url);
    return !mine;
  });
  save();
  renderSidebar();
  renderBatch();
  renderAgenda();
  if (urls.size) api("/api/close_run", { urls: [...urls] }).catch(() => { /* no tab to close */ });
  toastAction(`Skipped ${appName(a)}. It stays in the tracker as Skipped.`, "Undo", () => restoreApp(a));
}
/** Undo a Skip: back to the status it had before (Saved if unknown). */
function restoreApp(a) {
  a.status = a.skippedFrom && a.skippedFrom !== "Skipped" ? a.skippedFrom : "Saved";
  a.skippedFrom = "";
  save();
  renderSidebar();
  renderAgenda();
  toast(`Restored ${appName(a)} as ${a.status}.`, "ok", 2500);
}
function setAppStatus(a, status) {
  if (status === "Skipped") return skipApp(a);
  if (a.status === "Skipped") a.skippedFrom = "";
  a.status = status;
  if (status === "Interview" && STAGES.indexOf(a.stage) < 2) a.stage = "First round";
  else if (!a.stage) a.stage = defaultStage(status);
  if (status === "Submitted") a.date = today();
  save();
  renderSidebar();
  toast(`${a.company || a.role}: ${status}.`, "ok", 2000);
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back below */ }
  const ta = h("textarea", { class: "offscreen", "aria-hidden": "true" }, text);
  document.body.append(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  return ok;
}

// ---------------------------------------------------------------- ping: chime and taskbar flash when the app needs you
let audio = null;
function chime(kind) {
  try {
    audio ||= new (window.AudioContext || window.webkitAudioContext)();
    const notes = kind === "done" ? [660, 880] : [880, 660];
    notes.forEach((f, i) => {
      const o = audio.createOscillator(), g = audio.createGain();
      const t = audio.currentTime + i * 0.16;
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.12, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.15);
      o.connect(g).connect(audio.destination);
      o.start(t);
      o.stop(t + 0.16);
    });
  } catch { /* no audio: the flash and title still show */ }
}
/** Only when the window is in the background: a short chime and a flashing taskbar button. */
function ping(kind) {
  if (T.ui.ping === false || (document.hasFocus() && !document.hidden)) return;
  chime(kind);
  try { window.pywebview?.api?.flash?.()?.catch?.(() => {}); } catch { /* not the desktop window */ }
}
function renderPingBtn() {
  const b = $("#pingBtn");
  b.classList.toggle("on", T.ui.ping !== false);
  b.title = T.ui.ping !== false ? "Ping me when a run needs me: on (click to turn off)" : "Ping me when a run needs me: off (click to turn on)";
  b.setAttribute("aria-pressed", String(T.ui.ping !== false));
}

// ---------------------------------------------------------------- batch queue: many links, one after another
const batchWaiting = () => T.batch.items.filter((i) => i.status === "waiting");
function parseLinks(text) {
  return [...String(text || "").matchAll(/https?:\/\/[^\s<>"'`]+/gi)].map((m) => m[0].replace(/[),.;\]]+$/, ""));
}
function addToBatch(urls, { quiet = false } = {}) {
  let added = 0;
  const skipped = [];
  for (const one of urls) {
    const url = typeof one === "string" ? one : one && one.url;
    if (!/^https?:\/\//i.test(url || "")) continue;
    if (T.batch.items.some((i) => i.url === url && ["waiting", "running"].includes(i.status))) continue;
    const dup = trackedApp(url);
    if (dup && SUBMITTED.has(dup.status)) { skipped.push(dup.company || hostOf(url)); continue; }
    // a row of the same link that already finished (ready, failed) is replaced, not listed twice
    T.batch.items = T.batch.items.filter((i) => i.url !== url || i.status === "paused");
    T.batch.items.push({ id: uid(), url, label: dup ? appName(dup) : (one.label || hostOf(unwrapHint(url))), status: "waiting", note: "" });
    added++;
  }
  T.batch.items = T.batch.items.slice(-200);
  save();
  renderBatch();
  if (!quiet || skipped.length) {
    const parts = [];
    if (added) parts.push(`Queued ${added} link${added === 1 ? "" : "s"}.`);
    if (!added && !skipped.length) parts.push("Those links are already queued.");
    if (skipped.length) parts.push(`Skipped ${skipped.length} you already submitted (${skipped.slice(0, 3).join(", ")}${skipped.length > 3 ? "..." : ""}).`);
    toast(parts.join(" "), skipped.length ? "warn" : "ok", 5000);
  }
  return added;
}
/** Every Saved or Started application that has a link, soonest deadline first. */
function queueSaved() {
  const list = T.apps.filter((a) => ["Saved", "Started"].includes(a.status) && /^https?:\/\//i.test(a.url))
    .sort((a, b) => (a.deadline || "9999").localeCompare(b.deadline || "9999"));
  if (!list.length) { toast("No Saved or Started applications with a link. Add links in the tracker first.", "warn"); return; }
  setTab("apply");
  addToBatch(list.map((a) => a.url));
}
function batchItem(id) { return T.batch.items.find((i) => i.id === id) || null; }
function startBatch() {
  if (!batchWaiting().length) { toast("Nothing waiting in the queue.", "warn"); return; }
  T.batch.active = true;
  save();
  renderBatch();
  if (S.busy) toast("The queue starts when the current application is done.", "", 3500);
  else batchNext();
}
function pauseBatch(msg) {
  T.batch.active = false;
  save();
  renderBatch();
  if (msg) toast(msg, "", 4000);
}
async function batchNext() {
  if (!T.batch.active || S.busy) return;
  const item = batchWaiting()[0];
  if (!item) {
    T.batch.active = false;
    T.batch.running = "";
    save();
    renderBatch();
    const ready = T.batch.items.filter((i) => i.status === "ready").length;
    const parked = T.batch.items.filter((i) => i.status === "paused").length;
    document.title = "Queue finished - AutoPilot";
    ping("done");
    return;
  }
  item.status = "running";
  T.batch.running = item.id;
  save();
  renderBatch();
  const ok = await startRun(item.url, false, { force: true });
  if (!ok) {
    item.status = "waiting";
    T.batch.running = "";
    pauseBatch("The queue is paused: the next link could not start.");
  }
}
/** Fills asked for while another one ran ("Fill" on a busy app): start the next one, alone. The rest of the queue
 *  waits for Start queue as before. */
function runNextUp() {
  if (S.busy || T.batch.active) return;
  while (T.batch.next.length) {
    const item = batchItem(T.batch.next.shift());
    if (!item || item.status !== "waiting") continue;
    item.status = "running";
    T.batch.running = item.id;
    save();
    renderBatch();
    startRun(item.url, false, { force: true }).then((ok) => {
      if (ok) return;
      item.status = "waiting"; T.batch.running = ""; T.batch.next = [];
      save(); renderBatch();
    });
    return;
  }
  save();
}
/** A pause during the queue: offer "Skip to next" now, and move on by itself after a minute (overnight runs). */
function queuePauseNote(b) {
  clearPark();
  const secs = Math.round(S.parkAfterMs / 1000);
  b.querySelector(".actions")?.append(h("button", { class: "btn small ghost", onclick: parkRun,
    title: "Leave this one open as it is and fill the next link. It stays in the queue as \"needs you\"." }, "Skip to next"));
  b.querySelector(".block-out").append(h("p", { class: "muted park-note",
    text: `Queue: if you are away, I leave this one open and move to the next link in ${secs} seconds. Press Continue to stay on it.` }));
  S.parkTimer = setTimeout(() => { S.parkTimer = 0; if (T.batch.active && S.paused) parkRun(); }, S.parkAfterMs);
}
function clearPark() {
  if (S.parkTimer) clearTimeout(S.parkTimer);
  S.parkTimer = 0;
}
async function parkRun() {
  clearPark();
  try { await api("/api/park", {}); } catch (e) { toast(e.message, "warn"); }
}
async function showRunTab(url) {
  try {
    const r = await api("/api/show_run", { url });
    if (!r.shown) toast("That tab is closed. Press Fill again to start it over.", "warn", 5000);
  } catch (e) { toast(e.message, "warn"); }
}
/** "Fill again" on a ready, waiting or failed row (its tab was closed, or the queue is stopped): fill this one now,
 *  or right after the fill that is running. */
function refillItem(i) {
  i.status = "waiting";
  i.note = "";
  if (S.busy) {
    if (!T.batch.active && !T.batch.next.includes(i.id)) T.batch.next.push(i.id);
    save(); renderBatch();
    toast("Another application is filling. This one starts right after it.", "ok", 4500);
    return;
  }
  i.status = "running";
  T.batch.running = i.id;
  save(); renderBatch();
  setTab("apply");
  startRun(i.url, false, { force: true }).then((ok) => {
    if (ok) return;
    i.status = "ready"; i.note = "Could not start. Press Fill again to retry."; T.batch.running = "";
    save(); renderBatch();
  });
}
/** Called from handle() as the run's events arrive. */
function batchEvent(ev, replay, entry) {
  const item = T.batch.running && batchItem(T.batch.running);
  if (!item) {
    // a single fill (not from the queue) ended: a queue started meanwhile, or a link asked for next, goes now.
    // Stop holds both (the queue waits for Start queue, as it does when a queued fill is stopped).
    if (ev.type === "stopped" && !replay) {
      if (T.batch.next.length) { T.batch.next = []; save(); }
      if (T.batch.active) pauseBatch("Queue paused because you pressed Stop. Press Start queue to go on.");
    }
    if (ev.type === "finished" && !replay) {
      if (T.batch.active) setTimeout(batchNext, 1500);
      else if (T.batch.next.length) setTimeout(runNextUp, 1500);
    }
    return;
  }
  if (ev.type === "done" && !ev.dry) {
    item.status = "ready";
    if (entry) item.label = appName(entry);
    item.note = ev.already ? "Already applied: the site says this job was sent before" :
      ev.closed ? "Job closed: the site says it is no longer available" : "Final page: review and Submit in its browser tab";
  } else if (ev.type === "parked") {
    item.status = "paused";
    item.note = "Needs you: " + String(ev.text || "").slice(0, 280);
  } else if (ev.type === "error") {
    item.status = "error";
    item.note = String(ev.text || "").slice(0, 300);
  } else if (ev.type === "stopped") {
    item.status = "waiting";
    item.note = "";
    T.batch.running = "";
    T.batch.next = [];
    if (T.batch.active && !replay) pauseBatch("Queue paused because you pressed Stop. Press Start queue to go on.");
    else T.batch.active = false;
  } else if (ev.type === "finished") {
    if (item.status === "running") { item.status = "error"; item.note = `Run ended: ${ev.outcome}`; }
    T.batch.running = "";
    if (T.batch.active) setTimeout(batchNext, replay ? 600 : 1500);
    else if (T.batch.next.length && !replay) setTimeout(runNextUp, 1500);
  } else return;
  save();
  renderBatch();
}
function renderBatch() {
  updatePinned();
  syncStopBtn();
  const box = $("#batch");
  if (!box) return;
  const items = T.batch.items;
  box.hidden = !items.length;
  if (!items.length) { $("#queueCount").textContent = ""; return; }
  const waiting = batchWaiting().length;
  const ready = items.filter((i) => i.status === "ready").length;
  $("#queueCount").textContent = waiting ? String(waiting) : "";
  const parked = items.filter((i) => i.status === "paused").length;
  const label = { waiting: "waiting", running: "filling", ready: "ready for Submit", paused: "needs you", error: "needs a look", skipped: "skipped" };
  const head = h("div", { class: "batch-head" },
    h("span", { class: "batch-title" }, "Queue", h("span", { class: "muted", text: `  ${waiting} waiting · ${ready} ready for Submit` + (parked ? ` · ${parked} need you` : "") })),
    h("span", { class: "spacer" }),
    T.batch.active
      ? h("button", { class: "btn small", onclick: () => pauseBatch("The queue will stop after the current application."), title: "Finish the current one, then stop" }, "Pause queue")
      : h("button", { class: "btn small primary", disabled: !waiting, onclick: startBatch, title: "Fill each waiting link in turn. Each one stops on its final page in its own tab." }, "Start queue"),
    h("button", { class: "btn small ghost", onclick: () => {
      T.batch.items = T.batch.items.filter((i) => ["waiting", "running", "paused"].includes(i.status));
      save(); renderBatch();
    }, title: "Remove finished and failed rows (rows that need you stay)" }, "Clear finished"));
  const rows = h("div", { class: "batch-list" }, items.map((i) => {
    const app = trackedApp(i.url);
    return h("div", { class: "batch-row bs-" + i.status },
      h("span", { class: "batch-state", text: label[i.status] }),
      h("span", { class: "batch-label", title: i.url }, h("a", { class: "app-link", href: unwrapHint(i.url),
        onclick: (e) => { e.preventDefault(); openWeb(unwrapHint(i.url)); } }, i.label || hostOf(i.url)), i.note && h("small", { text: "  " + i.note })),
      i.status === "ready" ? h("button", { class: "btn small ghost", title: "Bring its browser tab to the front", onclick: () => showRunTab(i.url) }, "Show tab") : null,
      i.status === "ready" && app && !SUBMITTED.has(app.status)
        ? h("button", { class: "btn small", title: "Press this after you click Submit in the browser", onclick: () => { markSubmitted(app); renderBatch(); } }, "I submitted it")
        : null,
      i.status === "ready" && (!app || !SUBMITTED.has(app.status))
        ? h("button", { class: "icon-btn", title: "Fill again (tab closed? fills it from the link and stops on the final page)", "aria-label": "Fill again", onclick: () => refillItem(i) }, icon("i-redo"))
        : null,
      i.status === "paused" ? h("button", { class: "btn small", title: "Bring its browser tab to the front to finish it yourself", onclick: () => showRunTab(i.url) }, "Show tab") : null,
      i.status === "paused" && app && !SUBMITTED.has(app.status)
        ? h("button", { class: "btn small ghost", title: "Press this after you click Submit in the browser", onclick: () => { markSubmitted(app); renderBatch(); } }, "I submitted it")
        : null,
      i.status === "paused" ? h("button", { class: "icon-btn", title: "Fill again (puts it back in the queue)", "aria-label": "Fill again", onclick: () => { i.status = "waiting"; i.note = ""; save(); renderBatch(); } }, icon("i-redo")) : null,
      ["waiting", "error"].includes(i.status) && (!app || !SUBMITTED.has(app.status))
        ? h("button", { class: "icon-btn", title: "Fill this one now (the rest of the queue keeps waiting)", "aria-label": "Fill again", onclick: () => refillItem(i) }, icon("i-redo"))
        : null,
      i.status !== "running" && app && !SUBMITTED.has(app.status) && app.status !== "Skipped"
        ? h("button", { class: "btn small ghost", title: "Not applying after all: closes its tab, marks it Skipped (Undo or Restore brings it back)", onclick: () => skipApp(app) }, "Skip")
        : null,
      i.status !== "running" ? h("button", { class: "icon-btn", title: "Remove from queue", "aria-label": "Remove from queue",
        onclick: () => { T.batch.items = T.batch.items.filter((x) => x !== i); save(); renderBatch(); } }, icon("i-close")) : null);
  }));
  box.replaceChildren(head, rows);
}

/** Before filling a link you already submitted: ask once. */
function confirmDuplicate(a, go) {
  const body = h("div", {},
    h("p", {}, `You already have this application in the tracker as `, h("b", { text: a.status }),
      a.date ? ` (${shortDate(a.date)}).` : "."),
    h("p", { class: "muted", text: appName(a) }));
  openModal("Already applied?", body, [
    h("button", { class: "btn small", onclick: () => { closeModal(); openAppDialog(a); } }, icon("i-brief"), "Open in tracker"),
    h("span", { class: "spacer" }),
    h("button", { class: "btn ghost", onclick: closeModal, text: "Cancel" }),
    h("button", { class: "btn primary", onclick: () => { closeModal(); go(); } }, "Fill anyway")]);
}

// ---------------------------------------------------------------- today: what needs you, in one list
/** How well a found posting fits the user (finance student, near you or remote): 0-5. Used to sort new postings in Today. */
function fitScore(a) {
  const role = a.role || "", where = a.location || "";
  let n = 0;
  if (/\bintern(ship)?s?\b|summer|campus|new grad|graduate|early career/i.test(role)) n += 2;
  else if (/analyst|entry|junior|associate|rotational/i.test(role)) n += 1;
  if (/financ|invest|banking|capital|equity|credit|wealth|asset|valuation|treasury|accounting|m&a|trading/i.test(role)) n += 1;
  if (/new york|\bny\b|nyc|new jersey|\bnj\b|jersey city|princeton|philadelphia|remote/i.test(where)) n += 1;
  if (/senior|director|\bvp\b|manager|\bii\b|\biii\b/i.test(role)) n -= 2;
  if (a.deadline && daysUntil(a.deadline) >= 0 && daysUntil(a.deadline) <= 14) n += 1;
  return Math.max(0, Math.min(5, n));
}
const firmKey = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9 ]/g, "").replace(/\b(inc|llc|lp|llp|group|holdings|partners|co|corp|company|the)\b/g, "").replace(/\s+/g, " ").trim();
/** People in the LinkedIn list at this application's firm (connected or contacted). */
function peopleAt(a) {
  const k = firmKey(a.company);
  return k ? T.people.filter((p) => firmKey(p.company) === k && p.status !== "No response") : [];
}
const contactsNote = (a) => { const n = peopleAt(a).length; return n ? ` · you know ${n} here` : ""; };

// ---------------------------------------------------------------- Gmail status sync (server: mail_status.py, read-only)
// "Thank you for applying" emails set Submitted by themselves; interview invites, assessments, offers and rejections
// wait in Today for one click. The server only reads mail: it never sends, moves, labels or deletes anything.
const MAIL = { pending: [], checked: "", error: "" };
const MAIL_TEXT = { confirmation: ["Application received:", "Mark submitted"], assessment: ["Assessment invite:", "Mark assessment"],
  interview: ["Interview invite:", "Mark interview"], offer: ["Offer:", "Mark offer"], rejection: ["Rejection email:", "Mark rejected"] };
let mailBusy = false;
async function syncMail(manual = false) {
  if (mailBusy) return;
  const apps = T.apps.filter((a) => str(a.company).trim()).map((a) => ({ id: a.id, company: a.company, role: a.role || "", status: a.status }));
  if (!apps.length) { if (manual) toast("The tracker has no applications to match emails to.", "", 4000); return; }
  mailBusy = true;
  if (manual) toast("Checking Gmail (read-only)...", "", 3000);
  let r;
  try { r = await api("/api/mail/sync", { apps }); } catch (e) { if (manual) toast(e.message, "bad"); return; } finally { mailBusy = false; }
  MAIL.pending = Array.isArray(r.pending) ? r.pending : [];
  MAIL.checked = r.checked || MAIL.checked;
  MAIL.error = r.error || "";
  const marked = [];
  for (const u of r.updates || []) {
    if (u.kind !== "confirmation" || !u.sure) continue;
    const a = T.apps.find((x) => x.id === u.app);
    if (!a || !["Saved", "Started", "Ready to submit"].includes(a.status)) continue;
    a.status = "Submitted";
    if (!STAGES.includes(a.stage)) a.stage = "Applied";
    a.date = isDate(u.date) ? u.date : today();
    a.notes = str((a.notes ? a.notes + "\n" : "") + `Gmail: application confirmation on ${a.date} ("${u.subject}").`, 4000);
    marked.push(a);
  }
  if (marked.length) {
    save(); renderSidebar();
    toast(marked.length === 1 ? `Gmail: ${appName(marked[0])} marked Submitted (confirmation email).`
      : `Gmail: ${marked.length} applications marked Submitted (confirmation emails).`, "ok", 9000);
  } else renderAgenda();
  const waiting = mailSuggestions().length;
  if (r.error) { if (manual) toast(r.error, "warn", 10000); }
  else if (manual && !marked.length) toast(waiting ? `Gmail checked: ${waiting} update${waiting === 1 ? "" : "s"} in Today.` : "Gmail checked: nothing new.", "ok", 4000);
}
async function resolveMail(id) {
  MAIL.pending = MAIL.pending.filter((p) => p.id !== id);
  renderAgenda();
  try { await api("/api/mail/resolve", { id }); } catch { /* it comes back next sync; harmless */ }
}
/** Has the entry already reached what this email says? Then the suggestion is old news. */
function mailDone(p, a) {
  if (p.kind === "confirmation") return SUBMITTED.has(a.status);
  if (p.kind === "rejection") return a.status === "Rejected";
  if (p.kind === "offer") return a.stage === "Offer";
  if (p.kind === "interview") return a.status === "Interview" || a.status === "Rejected";
  return a.status === "Rejected" || STAGES.indexOf(a.stage) >= 1;
}
function mailSuggestions() {
  return MAIL.pending.map((p) => [p, T.apps.find((a) => a.id === p.app)]).filter(([p, a]) => a && !mailDone(p, a));
}
function applyMail(p, a) {
  const was = a.status, wasStage = a.stage;
  if (p.kind === "rejection") setAppStatus(a, "Rejected");
  else if (p.kind === "interview") setAppStatus(a, "Interview");
  else if (p.kind === "offer") { setAppStatus(a, "Interview"); a.stage = "Offer"; }
  else if (p.kind === "assessment") { if (!SUBMITTED.has(a.status)) setAppStatus(a, "Submitted"); a.stage = "Online assessment"; }
  else { setAppStatus(a, "Submitted"); if (isDate(p.date)) a.date = p.date; }
  a.notes = str((a.notes ? a.notes + "\n" : "") + `Gmail: ${p.kind} on ${p.date || today()} ("${p.subject}").`, 4000);
  save(); renderSidebar();
  resolveMail(p.id);
  toastAction(`${appName(a)}: ${a.status}${a.stage ? " · " + a.stage : ""}.`, "Undo", () => {
    a.status = was; a.stage = wasStage; save(); renderSidebar(); });
}

// ---------------------------------------------------------------- answers drafted before a run (server: drafts.py)
// New postings and new entries get "Why <firm>?", "Why this role?" and "Why are you a good fit?" drafted in the
// background, so the fill uses saved answers instead of waiting on Claude. The user reviews them here before Fill.
const DRAFTS = new Map();   // app id -> {status, error, posting, drafts: [{key, intent, q, v, review}]}
const draftable = (a) => a && ["Saved", "Started"].includes(a.status) && str(a.company).trim().length >= 2;
const draftJob = (a) => ({ id: a.id, company: a.company, role: a.role || "", url: a.url || "" });
const DRAFT_LABEL = { why_company: "Why this firm", why_role: "Why this role", fit: "Why you are a good fit" };
let draftTimer = 0;
let draftAsked = new Set();  // app ids already sent this session
/** Entries that get drafts without a click: added in the last day, or due within 14 days (at most 10 at once). */
function autoDraftable() {
  const day = Date.now() - 24 * 3600 * 1000;
  return T.apps.filter((a) => draftable(a) && !draftAsked.has(a.id) && !DRAFTS.get(a.id)?.status &&
    ((a.created || 0) > day || (a.source === "finder" && a.date && daysUntil(a.date) >= -3) ||
     (a.deadline && daysUntil(a.deadline) >= 0 && daysUntil(a.deadline) <= 14))).slice(0, 10);
}
async function requestDrafts(apps, again = false) {
  const list = apps.filter(draftable);
  if (!list.length) return;
  list.forEach((a) => draftAsked.add(a.id));
  try { await api("/api/drafts/request", { jobs: list.map(draftJob), again }); } catch (e) { if (again) toast(e.message, "bad"); return; }
  if (again) toast(list.length === 1 ? `Drafting answers for ${appName(list[0])}.` : `Drafting answers for ${list.length} applications.`, "", 3000);
  refreshDrafts();
}
async function refreshDrafts() {
  clearTimeout(draftTimer);
  const apps = T.apps.filter(draftable);
  let r = { jobs: [] };
  if (apps.length) { try { r = await api("/api/drafts/status", { jobs: apps.map(draftJob) }); } catch { r = null; } }
  if (r) {
    const before = JSON.stringify([...DRAFTS]);
    DRAFTS.clear();
    for (const j of r.jobs || []) if (j && j.id) DRAFTS.set(j.id, j);
    if (JSON.stringify([...DRAFTS]) !== before) renderAgenda();
    const fresh = autoDraftable();
    if (fresh.length) { requestDrafts(fresh); return; }
  }
  const busy = [...DRAFTS.values()].some((j) => ["queued", "drafting"].includes(j.status));
  draftTimer = setTimeout(refreshDrafts, busy ? 15000 : 120000);
}
/** " · 3 answers drafted, 2 to review", " · drafting answers", or "". */
function draftsNote(a) {
  const j = DRAFTS.get(a.id);
  if (!j) return "";
  if (j.status === "queued" || j.status === "drafting") return " · drafting answers";
  const n = (j.drafts || []).length, open = (j.drafts || []).filter((d) => d.review).length;
  if (n) return ` · ${n} answer${n === 1 ? "" : "s"} drafted${open ? `, ${open} to review` : ""}`;
  return j.status === "failed" ? " · answers not drafted" : "";
}
function draftAction(a) {
  const j = DRAFTS.get(a.id);
  if (j && (j.drafts || []).length) return ["Answers", () => openDraftsDialog(a)];
  if (j && ["failed", "off"].includes(j.status)) return ["Draft answers", () => requestDrafts([a], true)];
  return null;
}
async function openDraftsDialog(a) {
  await refreshDrafts();
  const j = DRAFTS.get(a.id);
  const list = (j && j.drafts) || [];
  const firm = a.company || "this firm";
  const post = async (what, body) => { try { await api(`/api/answers/${what}`, body); return true; } catch (e) { toast(e.message, "bad"); return false; } };
  const rows = list.map((d) => {
    const ta = h("textarea", { class: "answer-edit draft-edit", "aria-label": DRAFT_LABEL[d.intent] || d.q }, d.v);
    const state = h("span", { class: "tag " + (d.review ? "amber" : "green"), text: d.review ? "Needs review" : "Approved" });
    const count = h("small", { class: "muted" });
    const sync = () => { count.textContent = `${ta.value.trim().length} characters`; };
    ta.addEventListener("input", sync); sync();
    const approve = h("button", { class: "btn small primary", type: "button", onclick: async () => {
      const v = ta.value.trim();
      if (!v) { toast("An empty answer cannot be saved. Use Delete instead.", "bad"); return; }
      if (!(await post(v === d.v ? "approve" : "update", v === d.v ? { key: d.key } : { key: d.key, value: v }))) return;
      d.v = v; d.review = false;
      state.className = "tag green"; state.textContent = "Approved";
      refreshStatus();
    } }, "Save and approve");
    const del = confirmButton("Delete", "Sure?", async () => { if (await post("delete", { key: d.key })) { row.remove(); refreshStatus(); } });
    const row = h("div", { class: "draft-row" },
      h("div", { class: "draft-head" }, h("strong", { text: DRAFT_LABEL[d.intent] || "Answer" }), " ", state),
      h("small", { class: "muted", text: "Used for questions like: " + d.q.replace(/\{company\}/g, firm) }),
      ta, h("div", { class: "actions" }, approve, " ", del, " ", count));
    return row;
  });
  const intro = h("p", { class: "muted" }, !list.length
    ? (j && j.status === "failed" ? `Drafting failed: ${j.error || "unknown error"}.` : "No drafted answers yet.")
    : `Drafted by Claude from ${j && j.posting === false ? "your resume (the posting page could not be read)" : "the posting and your resume"}. ` +
      "The fill uses these at " + firm + " instead of asking Claude, approved or not. Edit anything that does not sound like you.");
  openModal(`Answers for ${appName(a)}`, h("div", { class: "drafts" }, intro, ...rows), [
    h("button", { class: "btn ghost", type: "button", title: "Write new drafts (answers you approved stay)",
      onclick: () => { closeModal(); requestDrafts([a], true); } }, "Draft again"),
    h("span", { class: "spacer" }),
    a.url && h("button", { class: "btn", type: "button", onclick: () => { closeModal(); fillNow(a.url, appName(a)); } }, "Fill now"),
    h("button", { class: "btn primary", type: "button", onclick: closeModal, text: "Done" })].filter(Boolean), true);
}

function agendaItems() {
  const out = [];
  const t = today();
  const snoozed = (key) => T.snoozed[key] && T.snoozed[key] > t;
  const add = (key, pri, tag, text, detail, actions, app) => { if (!snoozed(key)) out.push({ key, pri, tag, text, detail, actions, app }); };
  for (const a of T.apps) {
    if (a.status === "Ready to submit") {
      const d = a.deadline ? daysUntil(a.deadline) : 99;
      add("submit:" + a.id, Math.min(d, 5), "submit", "Submit",
        (a.deadline ? `due ${shortDate(a.deadline)}` : "filled and waiting on its final page") + contactsNote(a),
        [["I submitted it", () => markSubmitted(a)], a.url && ["Fill again", () => fillNow(a.url, appName(a))], ["Skip", () => skipApp(a)], ["Open", () => openAppDialog(a)]], a);
    } else if (a.status === "Saved" && ["finder", "jobspy"].includes(a.source) && !a.deadline && a.date && daysUntil(a.date) >= -3) {   // paid local jobs live in ~/jobs
      const fit = fitScore(a);
      add("new:" + a.id, 4.9 - fit / 10, "new", "New posting:",
        `fit ${fit}/5 · found ${daysUntil(a.date) === 0 ? "today" : shortDate(a.date)}${a.location ? " · " + a.location : ""}${contactsNote(a)}${draftsNote(a)}`,
        [a.url && ["Fill now", () => fillNow(a.url, appName(a))], draftAction(a), a.url && ["Queue", () => addToBatch([{ url: a.url, label: appName(a) }])],
          ["Skip", () => skipApp(a)], ["Open", () => openAppDialog(a)]], a);
    } else if (["Saved", "Started"].includes(a.status) && a.deadline) {
      const d = daysUntil(a.deadline);
      if (d <= 7) add("due:" + a.id, d, d < 0 ? "overdue" : "deadline", a.status === "Started" ? "Finish" : "Apply to",
        (d < 0 ? `deadline passed ${-d}d ago` : d === 0 ? "due today" : `due in ${d}d`) + contactsNote(a) + draftsNote(a),
        [a.url && ["Fill now", () => fillNow(a.url, appName(a))], draftAction(a), a.url && ["Queue", () => addToBatch([{ url: a.url, label: appName(a) }])],
          ["Skip", () => skipApp(a)], ["Open", () => openAppDialog(a)]], a);
    }
  }
  for (const [p, a] of mailSuggestions()) {
    const [label, act] = MAIL_TEXT[p.kind] || ["Email:", "Update"];
    add("mail:" + p.id, p.kind === "offer" || p.kind === "interview" || p.kind === "assessment" ? 0.5 : 2.5, "gmail", label,
      `"${p.subject}"${p.from ? " from " + p.from : ""}${p.date ? " · " + shortDate(p.date) : ""}${p.sure ? "" : " · check it is this role"}`,
      [[act, () => applyMail(p, a)], ["Dismiss", () => resolveMail(p.id)], ["Open", () => openAppDialog(a)]], a);
  }
  for (const c of T.chats) {
    const who = [c.person, c.firm].filter(Boolean).join(" · ");
    const d = c.date ? daysUntil(c.date) : 99;
    if (c.status === "Scheduled" && d >= 0 && d <= 1) {
      add("chat:" + c.id + ":" + c.date, d - 0.5, "chat", `Coffee chat with ${who}`, `${d === 0 ? "today" : "tomorrow"}${c.time ? " at " + c.time : ""}`,
        [["Mark done", () => { c.status = "Done"; save(); renderSidebar(); }], ["Open", () => { setTab("recruiting"); openRecruitingDialog("chat", c); }]]);
    }
    if (c.status === "Done" && !c.thankYou && d <= 0 && d >= -14) {
      add("thanks:" + c.id, 1, "thank-you", `Send a thank-you to ${c.person}`, `chat was ${d === 0 ? "today" : -d + "d ago"}`,
        [["Thank-you sent", () => { c.thankYou = true; save(); renderSidebar(); }], ["Open", () => { setTab("recruiting"); openRecruitingDialog("chat", c); }]]);
    }
    if (c.followup && c.status !== "Cancelled" && daysUntil(c.followup) <= 0) {
      add("chatfu:" + c.id + ":" + c.followup, 2, "follow up", `Follow up with ${who}`, `planned for ${shortDate(c.followup)}`,
        [["Done", () => { c.followup = ""; save(); renderSidebar(); }], ["Open", () => { setTab("recruiting"); openRecruitingDialog("chat", c); }]]);
    }
  }
  for (const p of T.people) {
    if (!p.date) continue;
    const age = -daysUntil(p.date);
    const copy = p.followup && ["Copy follow-up", async () => toast(await copyText(p.followup) ? "Follow-up draft copied." : "Could not copy. Open the person to copy it.", "", 2500)];
    if (p.status === "Accepted" && age >= 2) {
      add("person:" + p.id + ":Accepted", 3, "follow up", `Message ${p.name}${p.company ? " (" + p.company + ")" : ""}`, `accepted your request · sent ${age}d ago`,
        [copy, ["Followed up", () => { p.status = "Followed up"; p.date = today(); save(); renderSidebar(); }], ["Open", () => openPersonDialog(p)]]);
    } else if (p.status === "Request sent" && age >= 7) {
      add("person:" + p.id + ":Request sent", 6, "no reply", `${p.name}${p.company ? " (" + p.company + ")" : ""} has not accepted`, `request sent ${age}d ago`,
        [["Accepted", () => { p.status = "Accepted"; save(); renderSidebar(); }], ["No response", () => { p.status = "No response"; save(); renderSidebar(); }], ["Open", () => openPersonDialog(p)]]);
    }
  }
  return out.sort((a, b) => a.pri - b.pri);
}
function snooze(key, days = 3) {
  const d = new Date(Date.now() + days * 864e5);
  T.snoozed[key] = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  save();
  renderAgenda();
}
/** Today's buttons in fixed columns so every row lines up: [other actions] [check: I submitted it] [snooze] [x: Skip] [Open]. */
function agendaActions(it) {
  const acts = it.actions.filter(Boolean);
  const pick = (label) => acts.find(([l]) => l === label);
  const done = pick("I submitted it"), skip = pick("Skip"), open = pick("Open");
  const rest = acts.filter((x) => x !== done && x !== skip && x !== open);
  const iconBtn = (act, id, title, cls) => act
    ? h("button", { class: "icon-btn " + cls, title, "aria-label": title, onclick: act[1] }, icon(id))
    : h("span", { class: "slot" });
  return h("span", { class: "agenda-actions" },
    h("span", { class: "agenda-rest" }, rest.map(([label, fn], i) => h("button", { class: "btn small" + (i ? " ghost" : ""), onclick: fn, text: label }))),
    iconBtn(done, "i-check", "I submitted it", "act-done"),
    h("button", { class: "icon-btn", title: "Snooze for 3 days", "aria-label": "Snooze for 3 days", onclick: () => snooze(it.key) }, icon("i-clock")),
    iconBtn(skip, "i-close", "Skip: not applying (closes its tab, Undo brings it back)", "act-skip"),
    open ? h("button", { class: "btn small ghost act-open", onclick: open[1], text: "Open" }) : h("span", { class: "slot" }));
}
function renderAgenda() {
  const box = $("#agenda");
  if (!box) return;
  const items = agendaItems();
  const count = $("#todayCount");
  if (count) count.textContent = items.length ? String(items.length) : "";
  const summary = $("#todaySummary");
  if (summary) summary.textContent = items.length ? `${items.length} thing${items.length === 1 ? " needs" : "s need"} you today.` : "Today: all clear.";
  const out = box.querySelector(".block-out");
  box.querySelector(".block-cmd").textContent = items.length ? `Today: ${items.length} thing${items.length === 1 ? "" : "s"} need you` : "Today: all clear";
  if (!items.length) { out.replaceChildren(h("p", { class: "muted", text: "No deadlines this week, nothing waiting on Submit, no follow-ups due." })); return; }
  out.replaceChildren(...items.slice(0, 12).map((it) => h("div", { class: "agenda-row" },
    h("span", { class: "tag agenda-tag " + it.tag.replace(/\W+/g, "-"), text: it.tag }),
    h("span", { class: "agenda-text" }, it.app ? [it.text + " ", appLink(it.app)] : it.text, h("small", { text: it.detail })),
    agendaActions(it))),
  ...(items.length > 12 ? [h("p", { class: "muted", text: `and ${items.length - 12} more` })] : []));
  renderPaidJobs();
}

function wireJobSearch() {
  const choices = document.querySelectorAll("[data-search-mode]");
  for (const choice of choices) {
    const mode = choice.dataset.searchMode;
    const panel = document.getElementById(choice.getAttribute("aria-controls"));
    panel.append($("#jobspyFields").content.cloneNode(true));
    const form = panel.querySelector("form");
    form.dataset.mode = mode;
    if (mode === "internships") {
      form.querySelector(".gig-pay").remove();
      form.elements.term.value = "finance intern";
      form.elements.term.required = true;
      form.elements.term.placeholder = "e.g. Finance intern, accounting intern";
    } else {
      form.elements.term.placeholder = "Any part-time role, e.g. bank teller";
      form.elements.board.querySelector('[value="all"]').textContent = "All job boards";   // company sites: internships only
    }
    panel.querySelector(".search-status").textContent = mode === "internships"
      ? "Search for an internship. Separate up to 3 searches with commas, e.g. finance intern, accounting intern, summer analyst."
      : "Search all part-time roles or enter a title (up to 3, separated by commas). A pay range matches if it reaches your hourly minimum.";
    wireSearchChecks(form);
    form.addEventListener("submit", searchBoards);
    // the last search of this kind comes back after a restart, with its filters (Search again refreshes it)
    const last = SP.lastResults && SP.lastResults[mode];
    if (last && last.query && Array.isArray(last.listings)) {
      try {
        fillSearchForm(form, last.query);
        showJobResults(panel, { unavailable: [], notices: [], ...last, restored: true });   // board lines included
      } catch (e) { console.error(e); }
    }
    choice.addEventListener("click", () => {
      for (const other of choices) {
        const selected = other === choice;
        other.setAttribute("aria-pressed", String(selected));
        document.getElementById(other.getAttribute("aria-controls")).hidden = !selected;
      }
    });
  }
}

/* ---------- search form checks: miles are a whole number, the location a city/state or ZIP ---------- */
const LOCATION_CHARS = /[^A-Za-z0-9 ,.'\-]/g;
function locationProblem(text) {
  const v = String(text || "").trim();
  if (!v) return "";
  if (v.length > 80) return "Keep the location under 80 characters.";
  if (LOCATION_CHARS.test(v)) { LOCATION_CHARS.lastIndex = 0; return "Use only letters, numbers, spaces, commas, periods, hyphens and apostrophes."; }
  if (/^\d+(?:-\d*)?$/.test(v)) return /^\d{5}(?:-\d{4})?$/.test(v) ? "" : "A ZIP code is 5 digits, like 08901.";
  if ((v.match(/[A-Za-z]/g) || []).length < 2) return "Enter a city and state (like Eastport, NJ) or a 5-digit ZIP code.";
  return "";
}
function radiusProblem(text) {
  const v = String(text || "").trim();
  if (!v) return "";
  if (!/^\d+$/.test(v)) return "Enter the radius as a whole number of miles.";
  return +v >= 1 && +v <= 100 ? "" : "Enter a radius from 1 to 100 miles.";
}
function wireSearchChecks(form) {
  const loc = form.elements.location, radius = form.elements.radius;
  const check = () => {
    loc.setCustomValidity(locationProblem(loc.value));
    radius.setCustomValidity(radius.disabled ? "" : radiusProblem(radius.value));
  };
  loc.addEventListener("input", () => {
    const pos = loc.selectionStart, before = loc.value;
    loc.value = before.replace(LOCATION_CHARS, "");     // characters a place name never has are dropped as you type
    if (loc.value !== before) loc.setSelectionRange(Math.max(0, pos - 1), Math.max(0, pos - 1));
    radius.disabled = !loc.value.trim();
    check();
  });
  radius.addEventListener("input", () => {
    const digits = radius.value.replace(/\D/g, "").slice(0, 3);   // numbers only
    if (digits !== radius.value) radius.value = digits;
    check();
  });
  radius.addEventListener("blur", () => { if (!radius.value.trim() && !radius.disabled) { radius.value = "25"; check(); } });
  form._check = check;
}

async function searchBoards(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form._check) {
    form._check();
    if (!form.checkValidity()) { form.reportValidity(); return; }
  }
  const button = form.querySelector("button[type=submit]");
  if (button.disabled) return;
  const query = { ...Object.fromEntries(new FormData(form)), mode: form.dataset.mode };
  const panel = form.parentElement;
  const status = panel.querySelector(".search-status");
  button.disabled = true;
  button.textContent = "Searching…";
  // the old results stay in place, dimmed, until the new ones arrive: nothing jumps while the boards answer
  cancelAnimationFrame(panel._filterFrame);         // a filter redraw due now would bring them back to life
  panel._filterFrame = 0;
  panel._searching = true;
  const stale = [panel.querySelector(".job-search-results"), panel.querySelector(".job-search-tools")].filter(Boolean);
  for (const el of stale) { el.inert = true; el.classList.add("stale"); }   // no clicks or Tab stops on them
  stale[0].setAttribute("aria-busy", "true");      // the status line stays outside it, so its words are read
  const t0 = Date.now();
  const clockLine = h("div", { class: "status-summary", "aria-hidden": "true" });
  const tick = () => { clockLine.textContent = `Searching job boards… ${Math.round((Date.now() - t0) / 1000)}s (usually 10-60s)`; };
  tick();
  status.replaceChildren(h("span", { class: "sr-only", text: "Searching job boards." }), clockLine);
  const timer = setInterval(tick, 1000);
  try {
    const { listings, notices, unavailable, report, pending } = await api("/api/jobspy/search", query);
    const fresh = jobsRecord(query, listings);
    const shown = { query, listings, notices, unavailable: unavailable || [], report: report || [], fresh: fresh ? [...fresh] : [],
      when: new Date().toISOString() };
    SP.lastResults = { ...(SP.lastResults || {}), [query.mode]: shown };
    saveSP();
    clearInterval(timer);
    showJobResults(panel, shown);
    if (pending) searchMore(panel, shown);
  } catch (e) {
    clearInterval(timer);
    // the old results no longer match the form: clear them, then say what went wrong
    panel._shown = null;
    panel.querySelector(".job-search-results").replaceChildren();
    panel.querySelector(".job-search-tools")?.remove();
    if (e.data && e.data.report) {
      searchStatus(status, query, { summary: "No board could finish the search.", hint: "Try again in a few minutes.",
        report: e.data.report, notices: e.data.notices });
    } else status.textContent = e instanceof ApiError ? e.message : "AutoPilot's search did not answer. Try again in a moment.";
  } finally {
    clearInterval(timer);
    for (const el of stale) { el.inert = false; el.classList.remove("stale"); }
    stale[0].removeAttribute("aria-busy");
    panel._searching = false;
    button.textContent = "Search jobs";
    button.disabled = false;
  }
}

/** LinkedIn sends its later pages slowly: while the server is still loading them, ask every 10 s and add what came.
 * Stops when they're all in, or when another search (or a restored one) takes the panel's place. */
function searchMore(panel, shown) {
  clearTimeout(panel._moreTimer);
  panel._moreTimer = setTimeout(async () => {
    if (panel._shown !== shown || panel._searching) return;
    let out;
    try { out = await api("/api/jobspy/search", { ...shown.query, more: true }); } catch { return; }
    if (panel._shown !== shown || panel._searching) return;
    const fresh = jobsRecord(shown.query, out.listings);
    const next = { ...shown, listings: out.listings, notices: out.notices || [], unavailable: out.unavailable || [],
      report: out.report || [], fresh: [...new Set([...(shown.fresh || []), ...(fresh || [])])] };
    SP.lastResults = { ...(SP.lastResults || {}), [shown.query.mode]: next };
    saveSP();
    userSearchAt = Date.now();
    showJobResults(panel, next);
    if (out.pending) searchMore(panel, next);
  }, 10000);
}

/** Saved searches load ahead: a minute after AutoPilot opens, then every hour, each saved search runs quietly so its
 * LinkedIn pages (which LinkedIn sends slowly) are ready when the user runs it. Waits while the user's own search loads. */
const WARM_EVERY = 60 * 60e3;
let warming = false, userSearchAt = 0;     // when the user's own search last asked for LinkedIn's pages
async function warmSavedSearches() {
  if (warming) return;
  warming = true;
  const pause = (ms) => new Promise((r) => setTimeout(r, ms));
  const busy = () => Date.now() - userSearchAt < 30e3 || !!document.querySelector('.job-search-results[aria-busy="true"]');
  try {
    for (const s of SP.searches.slice(0, 5)) {
      const query = { ...s.query, warm: true };
      if (!query.term && query.mode !== "gigs") continue;
      while (busy()) await pause(15e3);
      const end = Date.now() + 15 * 60e3;
      let out;
      try { out = await api("/api/jobspy/search", query); } catch { continue; }
      while (out && out.pending && Date.now() < end) {
        await pause(15e3);
        try { out = await api("/api/jobspy/search", { ...query, more: true }); } catch { out = null; }
      }
    }
  } finally { warming = false; }
}
setTimeout(() => { warmSavedSearches(); setInterval(warmSavedSearches, WARM_EVERY); }, 60e3);

/** The link a fill starts from: the employer's own page when the board gave one, else the board's posting. */
const listingFillUrl = (l) => l.direct || l.url;
const listingLabel = (l) => [l.company, l.title].filter(Boolean).join(" · ");
const listingTracked = (l) => (l.direct && trackedApp(l.direct)) || trackedApp(l.url);

const JOB_SORTS = { best: "Best match", new: "Newest", pay: "Highest pay" };
/** Words to keep and -words to drop, matched against title, company, place and board. */
function listingFilter(text) {
  const words = String(text || "").toLowerCase().split(/\s+/).filter((w) => w && w !== "-");
  const keep = words.filter((w) => !w.startsWith("-")), drop = words.filter((w) => w.startsWith("-")).map((w) => w.slice(1));
  return (l) => {
    const hay = [l.title, l.company, l.location, l.board, l.remote && "remote", l.employment].filter(Boolean).join(" ").toLowerCase();
    return keep.every((w) => hay.includes(w)) && !drop.some((w) => hay.includes(w));
  };
}

/** Draw one search's results: best match first (or newest, or highest pay), each with Fill, Queue, Save and Open. */
function showJobResults(panel, shown) {
  panel._shown = shown;
  const { query, listings, notices, unavailable } = shown;
  const results = panel.querySelector(".job-search-results");
  const status = panel.querySelector(".search-status");
  const subject = query.term.trim() || "part-time work";
  const when = shown.when ? new Date(shown.when) : null;
  const age = when && Date.now() - when > 10 * 60e3
    ? ` (searched ${MONTHS[when.getMonth()]} ${when.getDate()} at ${pad(when.getHours())}:${pad(when.getMinutes())}; Search jobs refreshes it)` : "";
  const summary = listings.length ? `${listings.length} posting${listings.length === 1 ? "" : "s"} for “${subject}”${age}.`
    : "No matching postings.";
  const report = shown.report && shown.report.length ? shown.report
    : unavailable.includes("zip_recruiter")   // results saved before boards had their own lines
      ? [{ site: "zip_recruiter", board: "ZipRecruiter", state: "trouble", text: "blocked the search" }] : [];
  searchStatus(status, query, { summary, hint: listings.length ? "" : "Try a wider radius, a longer posting window, or other keywords.",
    report, notices, restored: !!shown.restored, counts: report === shown.report });
  const old = panel.querySelector(".job-search-tools");
  const typing = old && old.contains(document.activeElement) && document.activeElement.name === "filter"
    ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
  old?.remove();
  if (!listings.length) { results.replaceChildren(); return; }

  const sortBy = JOB_SORTS[SP.jobSort] ? SP.jobSort : "best";
  const hideDone = SP.jobHideDone !== false;
  const keep = listingFilter(panel._filter);
  const done = (l) => { const t = listingTracked(l); return !!t && CLOSED.has(t.status); };
  const visible = listings.filter((l) => keep(l) && !(hideDone && done(l)));
  const order = sortBy === "pay" ? [...visible].sort((a, b) => (b.top_rate ?? -1) - (a.top_rate ?? -1))
    : sortBy === "best" ? [...visible].sort((a, b) => (b.match ?? 2) - (a.match ?? 2))   // stable: newest first within a level
    : visible;
  const freshSet = new Set(shown.fresh || []);
  results.replaceChildren(...order.map((l) => jobResultRow(l, query, freshSet.has(l.url))));
  if (panel._factsFor !== shown) { panel._factsFor = shown; loadRowFacts(panel, listings); }

  const inQueue = (l) => T.batch.items.some((i) => ["waiting", "running"].includes(i.status) && normUrl(i.url) === normUrl(listingFillUrl(l)));
  const open = () => visible.filter((l) => !done(l) && !inQueue(l));
  const queueAll = h("button", { class: "btn small", type: "button", title: "Add every shown result you have not applied to or skipped to the fill queue",
    onclick: () => { const list = open(); if (!list.length) { toast("Nothing left to queue: every shown result is queued, applied to or skipped.", "warn"); return; }
      addToBatch(list.map((l) => ({ url: listingFillUrl(l), label: listingLabel(l) }))); showJobResults(panel, shown); } }, `Queue all ${open().length}`);
  const sort = h("select", { name: "sort", "aria-label": "Sort results",
    onchange: (e) => { SP.jobSort = e.currentTarget.value; saveSP(); showJobResults(panel, shown); } },
    ...Object.entries(JOB_SORTS).map(([v, label]) => h("option", { value: v, selected: v === sortBy }, "Sort: " + label)));
  const filter = h("input", { type: "search", name: "filter", "aria-label": "Filter results", value: panel._filter || "",
    placeholder: "Filter: words to keep, -words to drop", title: "Example: analyst -senior -sales",
    oninput: (e) => {   // one redraw per frame, however fast the typing
      panel._filter = e.currentTarget.value;
      if (!panel._filterFrame) panel._filterFrame = requestAnimationFrame(() => {
        panel._filterFrame = 0;
        if (panel._shown === shown && !panel._searching) showJobResults(panel, shown);
      });
    } });
  const hidden = listings.filter((l) => hideDone && done(l)).length;
  const hide = h("label", { class: "check-field", title: "Hide results already in your tracker as Submitted, Interview, Rejected or Skipped" },
    h("input", { type: "checkbox", name: "hideDone", checked: hideDone,
      onchange: (e) => { SP.jobHideDone = e.currentTarget.checked; saveSP(); showJobResults(panel, shown); } }),
    hidden ? `Hide applied and skipped (${hidden})` : "Hide applied and skipped");
  const count = h("small", { class: "muted", "aria-live": "polite",
    text: order.length === listings.length ? "" : `Showing ${order.length} of ${listings.length}` });
  results.before(h("div", { class: "job-search-tools actions" }, filter, sort, hide, queueAll, count));
  if (typing) { filter.focus(); filter.setSelectionRange(...typing); }   // the caret stays where it was
}

/** Redraw shown search results (tracker status, queued) unless a search is running in that panel. */
function refreshJobResults() {
  for (const p of document.querySelectorAll("#view-jobs [role=region]")) {
    if (p._shown && !p.querySelector("button[type=submit]")?.disabled) showJobResults(p, p._shown);
  }
}
function jobResultRow(l, query, isNew) {
  const tracked = listingTracked(l);
  const done = tracked && CLOSED.has(tracked.status);
  const details = [l.company, l.location, l.remote && "Remote", l.employment, l.board, l.posted && `Posted ${l.posted}`].filter(Boolean).join(" · ");
  const fillUrl = listingFillUrl(l);
  const queued = T.batch.items.some((i) => ["waiting", "running"].includes(i.status) && normUrl(i.url) === normUrl(fillUrl));
  const acts = [
    !done && h("button", { class: "btn small primary", type: "button", title: `Fill this application now${l.direct ? " (starts on the employer's own page)" : ""}. If one is already filling, it goes next in the queue.`,
      onclick: () => fillNow(listingFillUrl(l), listingLabel(l)) }, "Fill"),
    !done && !queued && h("button", { class: "btn small", type: "button", title: "Add to the fill queue",
      onclick: (e) => { const row = e.currentTarget.closest("li"); addToBatch([{ url: listingFillUrl(l), label: listingLabel(l) }]); row.replaceWith(jobResultRow(l, query, isNew)); } }, "Queue"),
    !tracked && h("button", { class: "btn small ghost", type: "button", title: query.mode === "gigs" ? "Save to the tracker (shows in Paid jobs below)" : "Save to the tracker as Saved",
      onclick: (e) => { const row = e.currentTarget.closest("li"); saveListing(l, query.mode); row.replaceWith(jobResultRow(l, query, isNew)); } }, "Save"),
    h("button", { class: "btn small ghost", type: "button", title: isLinkedIn(l) ? `Open ${l.title} on the company's own site (LinkedIn asks you to sign in)` : `Open ${l.title} in your browser`,
      onclick: (e) => openListing(e, l) }, "Open posting")];
  const open = ABOUT_OPEN.has(l.url);
  const row = h("li", { class: "agenda-row" + (done ? " listing-done" : "") },
    h("div", { class: "listing-info" },
      h("strong", {}, h("span", { class: "listing-title", role: "button", tabindex: "0", "aria-expanded": String(open),
        title: "Show what the job is about and what it asks for", text: l.title,
        onclick: (e) => toggleAbout(e, l), onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleAbout(e, l); } } }),
        isNew && h("span", { class: "tag sp-new", text: "new" }),
        l.match === 0 && h("span", { class: "tag listing-loose", title: "The title has none of your keywords. Best match sorts these last.", text: "loose match" }),
        tracked && h("span", { class: "tag " + (STATUS_CLASS[tracked.status] || ""), title: "Already in your tracker", text: tracked.status })),
      h("small", { text: details }), l.pay && h("small", { class: "listing-pay", text: l.pay }), queued && h("small", { text: "In the fill queue" }),
      rowFacts(l),
      h("button", { class: "listing-about-toggle", type: "button", "aria-expanded": String(open), onclick: (e) => toggleAbout(e, l) },
        "About the job", h("span", { class: "chev", "aria-hidden": "true", text: "▾" }))),
    h("div", { class: "listing-acts" }, ...acts.filter(Boolean)),
    open && aboutPanel(l));
  row._listing = l;
  return row;
}

/* ---------- "About the job": a result's description, qualifications first ---------- */
const ABOUT_OPEN = new Set();     // result links whose description is open (survives a redraw)
const ABOUT_TEXT = new Map();     // link -> { text } | { error } | a pending request
const QUAL_HEAD = /qualif|requirement|what (?:you(?:'|’)?ll|you will|you) (?:need|bring|have)|who you are|about you|you have|you(?:'|’)?ll have|must[- ]haves?|nice[- ]to[- ]haves?|skills|eligib|preferred|minimum|basic|ideal candidate|looking for|education|background|competenc/i;
const NOT_QUAL_HEAD = /responsibilit|what (?:you(?:'|’)?ll|you will) (?:do|learn|work)|duties|benefit|perks|about (?:us|the (?:company|team|firm|role))|compensation|salary|pay\b|why (?:join|work)|equal opportunity|our (?:company|team|culture)/i;
const QUAL_LINE = /\b(?:GPA|degree|pursuing|enrolled|major(?:ing|s)?|graduat\w*|class of|proficien\w*|experience (?:with|in)|knowledge of|familiar\w* with|ability to|required|preferred|must be|candidates? (?:should|must))\b/i;
const QUAL_MARK = /\b(?:\d\.\d{1,2}\s*(?:\/\s*4\.0+)?\s*(?:GPA|or (?:higher|above|better))?|GPA|class of 20\d\d|20[2-3]\d|rising (?:sophomore|junior|senior)s?|(?:sophomore|junior|senior)s?(?= (?:standing|year|students?|undergrad))|bachelor(?:'|’)?s|degree|major(?:ing|s)?|required|preferred|must|minimum|(?:not|unable to|cannot|will not|won't) (?:\w+ )?sponsor\w*|work authorization|Excel|PowerPoint|Bloomberg|SQL|Python|CPA)\b/gi;

/** Markdown from a job board as plain blocks: headings, bullets and paragraphs. */
function descBlocks(md) {
  const blocks = [];
  for (const raw of String(md || "").replace(/\r/g, "").split("\n")) {
    let line = raw.trim().replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/\\([\\`*_{}\[\]()#+\-.!|>~])/g, "$1").replace(/&nbsp;/g, " ");
    if (!line || /^[-*_=]{3,}$/.test(line)) continue;
    let m;
    if ((m = line.match(/^#{1,6}\s*(.*)$/))) blocks.push({ k: "h", t: m[1] });
    else if ((m = line.match(/^(?:[*+\-•·▪●◦]|\d{1,2}[.)])\s+(.*)$/))) blocks.push({ k: "li", t: m[1] });
    else blocks.push({ k: "p", t: line });
  }
  for (const b of blocks) {
    const plain = b.t.replace(/[*_]/g, "").trim();
    // "**Qualifications**" or "What you'll need:" on a line of its own is a heading
    if (b.k !== "h" && plain.length <= 70 && (/^(\*\*|__)[^*_]+\1:?$/.test(b.t) || (b.k === "p" && /:$/.test(plain)))) b.k = "h";
    if (b.k === "h") b.t = plain.replace(/:$/, "");
  }
  return blocks.filter((b) => b.t);
}

/** The blocks under qualification headings; without such headings, the bullets that read like requirements. */
function qualBlocks(blocks) {
  const out = [];
  let inQual = false;
  for (const b of blocks) {
    if (b.k === "h") { inQual = QUAL_HEAD.test(b.t) && !NOT_QUAL_HEAD.test(b.t); if (inQual) b.qual = true; continue; }
    if (inQual) { b.qual = true; out.push(b); }
  }
  if (out.length) return out;
  const lines = blocks.filter((b) => b.k === "li" && QUAL_LINE.test(b.t)).slice(0, 12);
  for (const b of lines) b.qual = true;
  return lines;
}

const FIELDS = ["Finance", "Accounting", "Economics", "Business Administration", "Business Analytics", "Business", "Marketing",
  "Communications", "Communication", "Public Relations", "Advertising", "Journalism", "Mathematics", "Math", "Statistics",
  "Data Science", "Data Analytics", "Analytics", "Computer Science", "Information Systems", "Information Technology", "Engineering",
  "Supply Chain", "Real Estate", "Political Science", "Psychology", "Sociology", "English", "History", "Sports Management",
  "Hospitality", "Graphic Design", "Film", "Public Policy", "Actuarial Science", "Risk Management", "Management Information Systems",
  "Management", "Entrepreneurship", "International Business", "Media Studies", "Biology", "Chemistry", "Physics"];
const FIELD_CUE = /\b(?:majors?|majoring|degrees?|studying|pursuing|field of study|fields of study|concentrat\w*|bachelor\w*|undergrad\w*|program in|coursework|background in|students? in|studies in|enrolled in)\b/i;
/** "Major: Finance, Accounting" from the sentences about degrees; "Any major" or "Major: not listed" otherwise. */
function descMajor(t) {
  if (/\b(?:any|all) (?:academic )?(?:majors?|fields? of study|disciplines|areas of study)\b|\bmajors? (?:is|are) not required|\bregardless of (?:your )?major/i.test(t)) return "Major: any";
  const found = [];
  for (const sentence of String(t).split(/(?<=[.;!?])\s+|\n+/)) {
    if (!FIELD_CUE.test(sentence)) continue;
    for (const f of FIELDS) {
      if (found.some((x) => x.toLowerCase().includes(f.toLowerCase()))) continue;
      if (new RegExp(`\\b${f}\\b`, "i").test(sentence)) found.push(f);
    }
  }
  if (!found.length) {
    const m = t.match(/\b(?:majoring in|majors? in|degree in|studying)\s+([A-Z][^.;\n]{2,50})/);
    if (m) found.push(m[1].replace(/\s+(?:or (?:a )?related|preferred|required|is|are|with|from)\b.*$/i, "").replace(/[,\s]+$/, ""));
  }
  if (!found.length) return "Major: not listed";
  return "Major: " + found.slice(0, 4).join(", ") + (found.length > 4 ? ", …" : "");
}
const MAJOR_FIT = /\b(?:any|Finance|Business(?! Analytics)|Economics|Accounting)\b/;   // The user studies finance
/** The facts as tags: a row's quick look, and the top of "About the job". */
function factTags(facts) {
  return facts.map((f) => h("span", { class: "tag" + (f.endsWith(": not listed") ? " fact-none" : f.startsWith("Major:") && MAJOR_FIT.test(f) ? " fact-fit" : ""),
    title: f.endsWith(": not listed") ? "The description does not say" : null, text: f }));
}

/** Quick facts, always in this order: Major, Year (graduation and class standing), GPA, Visa. */
function descFacts(text) {
  const t = String(text || "").replace(/[*_\\]/g, "");
  const gpa = t.match(/(\d\.\d{1,2})\s*(?:\/\s*4(?:\.0+)?\s*)?(?:\+|or (?:higher|above|better))?\s*(?:cumulative\s+|overall\s+|minimum\s+)?GPA/i)
    || t.match(/GPA[^.\n;]{0,40}?(\d\.\d{1,2})/i);
  const years = new Set();
  for (const m of t.matchAll(/(?:class of|graduat\w*|grad(?:uation)? date|degree (?:by|in))[^.\n;]{0,60}/gi)) {
    for (const y of m[0].matchAll(/\b20[2-3]\d\b/g)) years.add(y[0]);
  }
  const standing = t.match(/\brising (?:sophomore|junior|senior)s?\b|\b(?:sophomore|junior|senior)s? (?:standing|year|students?|undergrad\w*)\b/i);
  const year = [years.size && `Grad ${[...years].sort().join(" or ")}`, standing && standing[0].replace(/^\w/, (c) => c.toUpperCase())].filter(Boolean);
  const noVisa = /\b(?:not|unable to|cannot|can't|will not|won't|does not|do not)\b[^.\n]{0,40}\bsponsor/i.test(t);
  // always the same four, in this order; "not listed" when the posting does not say
  return [descMajor(t), "Year: " + (year.join(" · ") || "not listed"), "GPA: " + (gpa && +gpa[1] <= 4.0 ? gpa[1] + "+" : "not listed"),
    "Visa: " + (noVisa ? "no sponsorship" : "not listed")];
}

/** A line of description text with **bold** kept and the requirement words marked. */
function descInline(text, mark) {
  const out = [];
  for (const [i, part] of String(text).split(/\*\*([^*]+)\*\*|__([^_]+)__/).entries()) {
    if (part == null || part === "") continue;
    const clean = part.replace(/(^|\s)[*_]+|[*_]+(?=\s|$|[.,;:])/g, "$1");
    const bold = i % 3 !== 0;
    if (!mark) { out.push(bold ? h("strong", { text: clean }) : clean); continue; }
    const pieces = [];
    let last = 0;
    for (const m of clean.matchAll(QUAL_MARK)) {
      if (m.index > last) pieces.push(clean.slice(last, m.index));
      pieces.push(h("mark", { text: m[0] }));
      last = m.index + m[0].length;
    }
    if (last < clean.length) pieces.push(clean.slice(last));
    out.push(bold ? h("strong", {}, ...pieces) : h("span", {}, ...pieces));
  }
  return out;
}

function descList(blocks, mark) {
  const nodes = [];
  let list = null;
  for (const b of blocks) {
    if (b.k === "li") {
      if (!list) { list = h("ul"); nodes.push(list); }
      list.append(h("li", { class: b.qual ? "qual" : "" }, descInline(b.t, mark)));
      continue;
    }
    list = null;
    nodes.push(b.k === "h" ? h("h4", { class: b.qual ? "qual" : "" }, b.t) : h("p", { class: b.qual ? "qual" : "" }, descInline(b.t, mark)));
  }
  return nodes;
}

/** The open "About the job" panel: quick facts, the qualifications, then the whole description. */
function aboutPanel(l) {
  const box = h("div", { class: "listing-about", role: "region", "aria-label": `About the job: ${l.title}` });
  const got = ABOUT_TEXT.get(l.url);
  if (!got || got.then) {
    box.append(h("p", { class: "muted", text: "Loading the description…" }));
    loadAbout(l);
    return box;
  }
  if (got.error) {
    box.append(h("p", { class: "muted", text: got.error }),
      h("button", { class: "btn small ghost", type: "button", onclick: () => { ABOUT_TEXT.delete(l.url); redrawAbout(l); } }, "Try again"));
    return box;
  }
  const blocks = descBlocks(got.text);
  const quals = qualBlocks(blocks);
  const facts = descFacts(got.text);
  if (facts.length) box.append(h("div", { class: "about-facts" }, ...factTags(facts)));
  if (quals.length) box.append(h("div", { class: "about-quals" }, h("h4", { text: "Qualifications" }), ...descList(quals, true)));
  box.append(h("details", { class: "about-full", open: !quals.length },
    h("summary", { text: "Full description" }), h("div", { class: "about-text" }, ...descList(blocks, false))));
  if (got.source) box.append(h("p", { class: "muted about-source", text: `From ${got.source}'s copy of this job (LinkedIn was limiting requests)` }));
  return box;
}

const isLinkedIn = (l) => /^https:\/\/(?:[a-z]+\.)?linkedin\.com\/jobs\/view\//.test(l.url);
/** A LinkedIn job's company link came in: Fill, Queue and Open use it from now on (and after a restart). */
function setListingDirect(l, direct) {
  if (!direct || l.direct === direct) return;
  l.direct = direct;
  saveSP();
}
/** Open posting: a LinkedIn job opens on the company's own site, since LinkedIn walls off signed-out visitors. */
async function openListing(e, l) {
  if (!isLinkedIn(l)) return openWeb(l.url);
  const btn = e.currentTarget;
  const got = ABOUT_TEXT.get(l.url);
  if (!l.direct && !(got && got.text)) {        // not read yet (or it failed): read LinkedIn's page now
    btn.disabled = true;
    try {
      if (got && got.then) await got;
      else { ABOUT_TEXT.delete(l.url); await loadAbout(l); }
    } finally { btn.disabled = false; }
  }
  if (l.direct) return openWeb(l.direct);
  toast("LinkedIn has no company link for this job (it is probably Easy Apply), so it opens on LinkedIn. Sign in there to apply.", "warn", 6000);
  openWeb(l.url);
}

/** The facts shown on a result's row, once its description is known. */
function rowFacts(l) {
  const got = ABOUT_TEXT.get(l.url);
  if (got && got.text && !got.facts) got.facts = descFacts(got.text);   // read each description once, not on every redraw
  return h("div", { class: "listing-facts" }, got && got.text ? factTags(got.facts) : []);
}
function updateRowFacts(panel) {
  for (const row of panel.querySelectorAll(".job-search-results > li")) {
    if (row._listing) row.querySelector(".listing-facts")?.replaceWith(rowFacts(row._listing));
  }
}
/** Show saved descriptions on the rows. Read LinkedIn pages only when a job is opened. Each search panel keeps its
 * own run, so restoring both searches at start loads both. */
async function loadRowFacts(panel, listings) {
  const run = panel._factsRun = {};
  const need = listings.filter((l) => !ABOUT_TEXT.has(l.url)).map((l) => l.url);
  if (need.length) {
    try {
      const { texts, links } = await api("/api/jobspy/descriptions", { urls: need });
      for (const [u, text] of Object.entries(texts || {})) if (!ABOUT_TEXT.has(u)) ABOUT_TEXT.set(u, { text });
      for (const l of listings) if (links && links[l.url]) setListingDirect(l, links[l.url]);
    } catch (e) { /* the rows just show no facts */ }
    updateRowFacts(panel);
  }
  // Greenhouse leaves descriptions out of its job lists: read the company-site ones now, a few at a time
  const own = listings.filter((l) => !ABOUT_TEXT.has(l.url) && /^Company sites/.test(l.board || "")).slice(0, 60);
  for (let i = 0; i < own.length; i += 4) {
    if (panel._factsRun !== run || !panel.isConnected) return;
    await Promise.all(own.slice(i, i + 4).map(loadAbout));
    updateRowFacts(panel);
  }
}

async function loadAbout(l) {
  if (ABOUT_TEXT.has(l.url)) return;
  // title, company and place let the server find the same job on Indeed when LinkedIn limits its own page
  const pending = api("/api/jobspy/description", { url: l.url, title: l.title, company: l.company, location: l.location })
    .then((r) => { setListingDirect(l, r.direct); return r.text ? { text: r.text, source: r.source } : { error: r.note || "No description came back. Use Open posting." }; },
      (e) => ({ error: e.message }));
  ABOUT_TEXT.set(l.url, pending);
  ABOUT_TEXT.set(l.url, await pending);
  redrawAbout(l);
  // the row's quick facts (Major, Year, GPA, Visa) too, so they stay after the panel closes
  for (const row of document.querySelectorAll(".job-search-results > li")) {
    if (row._listing?.url === l.url) row.querySelector(".listing-facts")?.replaceWith(rowFacts(row._listing));
  }
}

/** Swap the open panel of a result for a fresh one (after its text arrives). */
function redrawAbout(l) {
  for (const box of document.querySelectorAll(".listing-about")) {
    if (box.parentElement?._listing?.url !== l.url) continue;
    box.replaceWith(aboutPanel(l));
  }
}

function toggleAbout(e, l) {
  const row = e.currentTarget.closest("li");
  if (ABOUT_OPEN.has(l.url)) ABOUT_OPEN.delete(l.url); else ABOUT_OPEN.add(l.url);
  const open = ABOUT_OPEN.has(l.url);
  row.querySelector(".listing-about")?.remove();
  for (const b of row.querySelectorAll("[aria-expanded]")) b.setAttribute("aria-expanded", String(open));
  if (open) row.append(aboutPanel(l));
}

/** Fill now, or (while another fill runs) put it next in the queue and let the queue pick it up. */
function fillNow(url, label = "") {
  if (S.busy) {
    addToBatch([{ url, label }], { quiet: true });
    const item = T.batch.items.find((i) => i.url === url && i.status === "waiting");
    if (!item) {
      if (!T.batch.items.some((i) => i.url === url && i.status === "running")) return;   // already applied: addToBatch said so
      toast("That one is filling now.", "", 3000);
      return;
    }
    if (T.batch.active) {
      // the queue is running: move it to the front of the waiting links
      T.batch.items = T.batch.items.filter((i) => i !== item);
      const at = T.batch.items.findIndex((i) => i.status === "waiting");
      T.batch.items.splice(at < 0 ? T.batch.items.length : at, 0, item);
    } else if (!T.batch.next.includes(item.id)) T.batch.next.push(item.id);
    save();
    renderBatch();
    toast("Another application is filling. This one starts right after it.", "ok", 4500);
    return;
  }
  setTab("apply");
  startRun(url, $("#dryRun").checked);
}

/** A search result into the tracker as Saved. Part-time gigs go to Paid jobs (~/jobs), internships to Upcoming. */
function saveListing(l, mode) {
  if (listingTracked(l)) return null;
  const gig = mode === "gigs";
  const entry = cleanApp({ id: uid(), type: isProgram(l.title) ? "program" : "job", company: l.company, role: l.title,
    location: gig ? [l.remote ? "Remote" : l.location, l.pay || "pay not listed", "Part time"].filter(Boolean).join(" · ") : l.location,
    status: "Saved", date: today(), url: listingFillUrl(l), source: gig ? "local" : "jobspy",
    notes: `Found ${/^Company sites/.test(l.board || "") ? "on the company's career site" : `on ${l.board || "a job board"}`}${l.posted ? ` (posted ${l.posted})` : ""}.` + (l.direct ? ` Board posting: ${l.url}` : ""),
    created: Date.now() });
  if (!entry) return null;
  T.apps.push(entry);
  save();
  renderSidebar();
  renderPaidJobs();
  requestDrafts([entry]);
  toast(gig ? `Saved ${appName(entry)} to Paid jobs below${!l.remote && T.ui.paidFilter === "near" ? " (under All found: its distance is not known)" : ""}.`
    : `Saved ${appName(entry)} to the tracker (Upcoming, and Today for 3 days).`, "ok", 3500);
  return entry;
}

/** The line under a search: what it found, then one short line per board (what it sent, why rows were left out, or
 * its trouble), then any other notes. ZipRecruiter's and Glassdoor's lines, when skipped or blocked, offer them in the browser.
 * restored: results saved before a restart, whose pause countdowns are over by now. counts: the lines are the
 * search's own board lines, which already count postings left out for distance. */
function searchStatus(status, query, { summary, hint = "", report = [], notices = [], restored = false, counts = true }) {
  const covered = new Set(report.map((r) => r.notice).filter(Boolean));
  const dated = (t) => restored ? String(t || "").replace(/;? try again in \d+ min\.?$/, " at search time") : t;
  const rows = report.map((r) => h("div", { class: `status-row ${r.state}` },
    h("span", { class: "status-board" }, r.board),
    h("span", { class: "status-text" }, dated(r.text),
      r.site === "zip_recruiter" && (r.state === "skipped" || r.state === "trouble") ? zipRecruiterButton(query)
        : r.site === "glassdoor" && (r.state === "skipped" || r.state === "trouble") && !/whole days/.test(r.text) ? glassdoorButton(query)
        : null)));
  const counted = (n) => counts && report.length && /^Left out \d+ posting/.test(n);   // each board's line counts them
  const notes = (notices || []).filter((n) => !covered.has(n) && !counted(n))
    .map((n) => h("div", { class: "status-row note" }, h("span", { class: "status-text" }, dated(n))));
  status.replaceChildren(...[h("div", { class: "status-summary" }, summary), hint && h("div", { class: "status-hint" }, hint),
    (rows.length || notes.length) && h("div", { class: "status-lines" }, ...rows, ...notes)].filter(Boolean));
}

function zipRecruiterButton(query) {
  let term = query.term.trim() || "part time";
  if (query.mode === "internships" && !/\bintern(?:ship)?s?\b/i.test(term)) term += " internship";
  const params = new URLSearchParams({ search: term });
  if (query.location.trim()) params.set("location", query.location.trim());
  if (query.radius) params.set("radius", query.radius);
  if (query.hours) params.set("days", Math.ceil(Number(query.hours) / 24));
  if (query.mode === "gigs") params.set("refine_by_employment", "employment_type:part_time");
  if (query.workplace === "remote") params.set("refine_by_location_type", "only_remote");
  const url = "https://www.ziprecruiter.com/jobs-search?" + params;
  const title = ["Opens this search on ZipRecruiter in your browser.", query.hours === "6" && "It covers the past day.",
    query.mode === "gigs" && "Check hourly pay on the posting."].filter(Boolean).join(" ");
  return h("button", { class: "btn small", type: "button", title, onclick: () => openWeb(url) }, "Search on ZipRecruiter");
}

function glassdoorButton(query) {
  let term = query.term.trim() || "part time";
  if (query.mode === "internships" && !/\bintern(?:ship)?s?\b/i.test(term)) term += " internship";
  const params = new URLSearchParams({ "sc.keyword": term });
  if (query.location.trim()) params.set("locKeyword", query.location.trim());
  if (query.radius) params.set("radius", query.radius);
  if (query.hours) params.set("fromAge", Math.ceil(Number(query.hours) / 24));
  if (query.mode === "internships") params.set("jobType", "internship");
  if (query.mode === "gigs") params.set("jobType", "parttime");
  if (query.workplace === "remote") params.set("remoteWorkType", "1");
  const url = "https://www.glassdoor.com/Job/jobs.htm?" + params;
  const title = ["Opens this search on Glassdoor in your browser.", query.hours === "6" && "It covers the past day.",
    query.mode === "gigs" && "Check hourly pay on the posting."].filter(Boolean).join(" ");
  return h("button", { class: "btn small", type: "button", title, onclick: () => openWeb(url) }, "Search on Glassdoor");
}

// ---------------------------------------------------------------- ~/jobs: paid jobs ($20+/hr) near you or remote
// Not internship recruiting: branch and service jobs from the local finder (scrapling_jobs/local_jobs.py and the
// LinkedIn local searches), plus remote internships. The location line reads "Springfield, NJ · 1.4 mi · $21/hr · Part time".
function paidInfo(a) {
  const parts = (a.location || "").split(" · ");
  const remote = /^remote\b/i.test(parts[0] || "") || /\bremote\b/i.test(a.role || "");
  const mi = (a.location || "").match(/([\d.]+) mi\b/);
  return { remote, miles: remote ? 0 : mi ? Number(mi[1]) : null, where: remote ? "Remote" : parts[0] || "",
    pay: parts.find((x) => /\/hr|pay not listed/.test(x)) || "pay not listed", hours: parts.find((x) => /time$/i.test(x)) || "" };
}
function paidJobs() {
  return T.apps.filter((a) => a.source === "local").map((a) => ({ a, info: paidInfo(a) }));
}
function renderPaidJobs() {
  const all = paidJobs();
  const t = today();
  const open = all.filter(({ a }) => ["Saved", "Started", "Ready to submit"].includes(a.status) && !(T.snoozed["job:" + a.id] > t));
  const count = $("#jobsCount");
  const fresh = open.filter(({ a }) => a.status === "Saved").length;
  if (count) count.textContent = fresh ? String(fresh) : "";
  const box = $("#paidJobs");
  if (!box) return;
  const f = T.ui.paidFilter;
  const shown = open.filter(({ info }) => f === "all" || (f === "remote" ? info.remote : info.remote || (info.miles !== null && info.miles <= 5)))
    .sort((x, y) => (x.info.miles ?? 99) - (y.info.miles ?? 99) || (y.a.date || "").localeCompare(x.a.date || ""));
  const applied = all.filter(({ a }) => SUBMITTED.has(a.status)).length;
  box.querySelector(".block-cmd").textContent = `Paid jobs: ${shown.length} open` + (applied ? ` · ${applied} applied` : "");
  const chips = h("div", { class: "paid-filters", role: "group", "aria-label": "Filter paid jobs" },
    PAID_FILTERS.map(([k, label]) => h("button", { class: "btn small" + (f === k ? " primary" : " ghost"), "aria-pressed": String(f === k),
      onclick: () => { T.ui.paidFilter = k; save(); renderPaidJobs(); }, text: label })));
  const rows = shown.map(({ a, info }) => {
    const acts = [a.url && ["Fill now", () => fillNow(a.url, appName(a))], a.url && ["Queue", () => addToBatch([{ url: a.url, label: appName(a) }])],
      a.status === "Ready to submit" && ["I submitted it", () => markSubmitted(a)], ["Skip", () => skipApp(a)], ["Open", () => openAppDialog(a)]];
    const tag = info.remote ? "remote" : info.miles !== null ? `${info.miles} mi` : "nearby";
    const detail = [info.where && !info.remote ? info.where : "", info.pay, info.hours, a.status !== "Saved" ? a.status : "",
      a.date ? "found " + (daysUntil(a.date) === 0 ? "today" : shortDate(a.date)) : ""].filter(Boolean).join(" · ");
    return h("div", { class: "agenda-row paid-row" },
      h("span", { class: "tag agenda-tag " + (info.remote ? "remote" : "near"), text: tag }),
      h("span", { class: "agenda-text" }, [appLink(a)], h("small", { text: detail })),
      agendaActions({ key: "job:" + a.id, actions: acts }));
  });
  const note = h("p", { class: "muted paid-note", text: "Regular $20+/hr jobs near your location (bank branches, stores, offices and more), remote jobs, and remote internships. "
    + "The job finder adds new ones every few hours. Not part of internship recruiting, so they stay out of Today." });
  box.querySelector(".block-out").replaceChildren(chips,
    ...(rows.length ? rows : [h("p", { class: "muted", text: open.length ? "Nothing matches this filter. Try All found." : "No paid jobs found yet. The job finder checks every few hours." })]),
    note);
}

// ---------------------------------------------------------------- right-click menu on an application
function closeMenu() { const m = $("#ctxMenu"); if (m && !m.hidden) { m.hidden = true; m.replaceChildren(); } }
function openMenu(x, y, entries) {
  const m = $("#ctxMenu");
  m.replaceChildren(...entries.filter(Boolean).map((e) => e === "-" ? h("div", { class: "ctx-sep", role: "separator" })
    : h("button", { class: "ctx-item" + (e[2] ? " " + e[2] : ""), role: "menuitem", onclick: () => { closeMenu(); e[1](); } }, e[0])));
  m.hidden = false;
  const r = m.getBoundingClientRect();
  m.style.left = Math.max(4, Math.min(x, window.innerWidth - r.width - 4)) + "px";
  m.style.top = Math.max(4, Math.min(y, window.innerHeight - r.height - 4)) + "px";
  m.querySelector(".ctx-item")?.focus();
}
function appMenu(a, x, y) {
  openMenu(x, y, [
    !SUBMITTED.has(a.status) && ["I submitted it", () => markSubmitted(a), "strong"],
    a.url && !SUBMITTED.has(a.status) && ["Fill now", () => fillNow(a.url, appName(a))],
    a.url && !SUBMITTED.has(a.status) && ["Add to queue", () => addToBatch([a.url])],
    draftable(a) && ((DRAFTS.get(a.id)?.drafts || []).length ? ["Drafted answers...", () => openDraftsDialog(a)]
      : ["Draft answers now", () => requestDrafts([a], true)]),
    !SUBMITTED.has(a.status) && a.status !== "Skipped" && ["Skip (not applying)", () => skipApp(a)],
    a.status === "Skipped" && ["Restore", () => restoreApp(a), "strong"],
    "-",
    ...STATUSES.filter((s) => s !== a.status).map((s) => [`Set status: ${s}`, () => setAppStatus(a, s)]),
    "-",
    ["Edit...", () => openAppDialog(a)],
    ["Move to trash", () => {
      const i = T.apps.indexOf(a);
      if (i >= 0) { T.apps.splice(i, 1); T.trash.push({ kind: "app", item: a, deletedAt: Date.now() }); save(); renderSidebar(); toast("Moved to trash.", "", 2500); }
    }, "danger"]]);
}

// ---------------------------------------------------------------- Ctrl+K: jump to anything
async function openAccounts() {
  let list;
  try { list = (await api("/api/accounts")).accounts; } catch (e) { toast(e.message, "bad", 7000); return; }
  const body = list.length ? h("table", { class: "table" },
    h("thead", {}, h("tr", {}, ["Site", "Status", "Since", ""].map((t) => h("th", { text: t })))),
    h("tbody", {}, list.map((a) => h("tr", { class: a.attention ? "review" : "" }, h("td", { text: a.site }),
      h("td", {}, a.attention ? h("span", { class: "tag amber", text: a.status }) : a.status), h("td", { text: a.date ? shortDate(a.date) : "" }),
      h("td", { class: "act" }, h("button", { class: "btn small ghost", title: "Open this site in your browser (the app types no password there)",
        onclick: () => openWeb("https://" + a.site + "/") }, "Open site"))))))
    : h("p", { class: "muted", text: "No saved sign-ins yet. The app saves one (encrypted) each time it creates an account or signs in." });
  const bad = list.filter((a) => a.attention).length;
  openModal("Accounts (saved sign-ins)", h("div", {},
    h("p", { class: "muted", text: (bad ? `${bad} need${bad === 1 ? "s" : ""} attention: the next run tries the .env password, then the site's Forgot password email. ` : "")
      + "Passwords stay encrypted on this PC and are never shown." }), body), [h("button", { class: "btn", onclick: closeModal, text: "Done" })], true);
}
async function openFixList() {
  let list;
  try { list = (await api("/api/unknown_fields")).fields; } catch (e) { toast(e.message, "bad", 7000); return; }
  const body = list.length ? h("table", { class: "table" },
    h("thead", {}, h("tr", {}, ["Field", "Where", "Times", "Last"].map((t) => h("th", { text: t })))),
    h("tbody", {}, list.map((f) => h("tr", {}, h("td", { class: "q", text: f.label }), h("td", { text: f.where }),
      h("td", { text: String(f.times) }), h("td", { text: f.last ? shortDate(f.last.slice(0, 10)) : "" })))))
    : h("p", { class: "muted", text: "No run has stopped on a required field yet." });
  openModal("Fields the app could not fill", h("div", {},
    h("p", { class: "muted", text: "Required fields that stopped a run, most frequent first. Each one is a candidate for a new fill rule. Only labels are kept, never your answers." }),
    body), [h("button", { class: "btn", onclick: closeModal, text: "Done" })], true);
}

function paletteEntries() {
  const go = (tab, fn) => () => { setTab(tab); fn(); };
  const acts = [
    ["Today: what needs me", "action", () => setTab("today")],
    ["Search job boards", "action", () => { setTab("jobs"); $("#view-jobs [role=region]:not([hidden]) [name=term]").focus(); }],
    ["Paid jobs near me", "action", () => setTab("jobs")],
    ["Queue every Saved and Started link", "action", queueSaved],
    ["Start queue", "action", () => { setTab("apply"); startBatch(); }],
    ["New job application", "action", () => openAppDialog({ type: "job", status: "Saved" })],
    ["New program application", "action", () => openAppDialog({ type: "program", status: "Saved" })],
    ["New person (LinkedIn)", "action", () => openPersonDialog({})],
    ["New coffee chat", "action", go("recruiting", () => openRecruitingDialog("chat"))],
    ["New target firm", "action", go("recruiting", () => openRecruitingDialog("firm"))],
    ["Saved answers", "action", openAnswers],
    ["Check Gmail for application updates", "action", () => syncMail(true)],
    ["Accounts (saved sign-ins)", "action", openAccounts],
    ["Fields the app could not fill (fix list)", "action", openFixList],
    ["Run history", "action", openHistory],
    ["Profile", "action", openProfile],
    ["Export applications to CSV", "action", exportCsv],
    ["Backups of the tracker", "action", openBackups],
    [`Turn ping ${T.ui.ping !== false ? "off" : "on"}`, "action", () => { T.ui.ping = T.ui.ping === false; save(); renderPingBtn(); }],
    ["Keyboard shortcuts", "action", openKeys]
  ].map(([text, kind, run]) => ({ text, kind, hay: text.toLowerCase(), run }));
  const apps = T.apps.map((a) => ({ text: appName(a) || a.url, kind: a.status, hay: [a.company, a.role, a.status, a.location, a.ats, hostOf(a.url)].join(" ").toLowerCase(),
    run: () => openAppDialog(a) }));
  const people = T.people.map((p) => ({ text: [p.name, p.company].filter(Boolean).join(" · "), kind: "person", hay: [p.name, p.company, p.title, p.network].join(" ").toLowerCase(),
    run: () => openPersonDialog(p) }));
  const firms = T.firms.map((f) => ({ text: f.company, kind: "firm", hay: (f.company + " firm " + f.status).toLowerCase(), run: go("recruiting", () => openRecruitingDialog("firm", f)) }));
  const chats = T.chats.map((c) => ({ text: [c.person, c.firm].filter(Boolean).join(" · "), kind: "chat " + (c.date ? shortDate(c.date) : ""),
    hay: [c.person, c.firm, c.title, "chat"].join(" ").toLowerCase(), run: go("recruiting", () => openRecruitingDialog("chat", c)) }));
  return [...acts, ...apps, ...people, ...firms, ...chats];
}
function openPalette() {
  const all = paletteEntries();
  const input = h("input", { class: "palette-input", type: "search", placeholder: "Jump to an application, person, firm or action", autocomplete: "off",
    "aria-label": "Search everything" });
  const list = h("div", { class: "palette-list", role: "listbox" });
  let shown = [], at = 0;
  const pick = (e) => { closeModal(); e.run(); };
  const draw = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    shown = all.filter((e) => words.every((w) => e.hay.includes(w))).slice(0, 14);
    at = Math.min(at, Math.max(0, shown.length - 1));
    list.replaceChildren(...(shown.length ? shown.map((e, i) => h("button", { class: "palette-row" + (i === at ? " on" : ""), role: "option",
      "aria-selected": String(i === at), onclick: () => pick(e), onmousemove: () => { if (at !== i) { at = i; draw(); } } },
    h("span", { class: "palette-text", text: e.text }), h("span", { class: "tag", text: e.kind })))
      : [h("p", { class: "muted", text: "Nothing matches." })]));
    list.querySelector(".on")?.scrollIntoView({ block: "nearest" });
  };
  input.addEventListener("input", () => { at = 0; draw(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); at = Math.min(at + 1, shown.length - 1); draw(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); at = Math.max(at - 1, 0); draw(); }
    else if (e.key === "Enter" && shown[at]) { e.preventDefault(); pick(shown[at]); }
  });
  draw();
  openModal("Go to", h("div", { class: "palette" }, input, list));
}

// ---------------------------------------------------------------- backups and CSV export
let backupTimer = null;
function scheduleBackup() {
  clearTimeout(backupTimer);
  backupTimer = setTimeout(() => { api("/api/backup", { data: T }).catch(() => { /* next save tries again */ }); }, 4000);
}
async function exportCsv() {
  const cols = ["Type", "Company", "Role", "Status", "Stage", "Date", "Deadline", "Location", "ATS", "Link", "Notes"];
  const rows = [...T.apps].sort(newest).map((a) => [a.type, a.company, a.role, a.status, a.stage, a.date, a.deadline, a.location, a.ats, a.url, a.notes]);
  const people = T.people.map((p) => [p.name, p.company, p.title, p.network, p.status, p.date, p.url, p.common]);
  try {
    const r = await api("/api/export", { sheets: { applications: [cols, ...rows],
      people: [["Name", "Company", "Title", "Network", "Status", "Date", "Profile", "In common"], ...people] } });
    toast(`Exported ${rows.length} applications and ${people.length} people to ${r.folder}`, "ok", 8000);
  } catch (e) { toast(e.message, "bad", 7000); }
}
async function openBackups() {
  let list;
  try { list = (await api("/api/backups")).backups; } catch (e) { toast(e.message, "bad"); return; }
  const body = h("div", {}, h("p", { class: "muted", text: "The tracker is copied to a file a few seconds after every change (one file per day, the last 30 days kept), so clearing the window's storage cannot lose it." }),
    list.length ? h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Day", "Applications", "People", ""].map((t) => h("th", { text: t })))),
      h("tbody", {}, list.map((b) => h("tr", {}, h("td", { class: "v", text: b.day }), h("td", { text: String(b.apps) }), h("td", { text: String(b.people) }),
        h("td", { class: "act" }, confirmButton("Restore", "Replace the tracker?", async () => {
          try {
            const r = await api("/api/backup/load", { name: b.name });
            const { data } = sanitize(r.data);
            data.ui = { ...data.ui, tab: T.ui.tab, sidebar: T.ui.sidebar, sideW: T.ui.sideW };
            T = data;
            save(); closeModal(); renderBatch(); renderSidebar();
            toast(`Restored the tracker from ${b.day}.`, "ok");
          } catch (e) { toast(e.message, "bad"); }
        }, "btn small")))))) : h("p", { class: "muted", text: "No backups yet." }));
  openModal("Tracker backups", body, [
    h("button", { class: "btn ghost", onclick: () => api("/api/open", { what: "backups" }).catch((e) => toast(e.message, "bad")), text: "Open the folder" }),
    h("span", { class: "spacer" }), h("button", { class: "btn", onclick: closeModal, text: "Done" })]);
}

// ---------------------------------------------------------------- wiring
function wire() {
  wireJobSearch();
  setupWindow();
  wireResizer();
  for (const b of document.querySelectorAll(".tab")) b.addEventListener("click", () => setTab(b.dataset.tab));
  $("#sideOpen").addEventListener("click", () => setSidebar(!sideVisible()));
  $("#sideClose").addEventListener("click", () => setSidebar(false));
  $("#sortToggle").addEventListener("click", () => { T.ui.order = T.ui.order === "asc" ? "desc" : "asc"; save(); renderSidebar(); });
  $("#searchToggle").addEventListener("click", () => {
    const w = $("#sideSearchWrap");
    w.hidden = !w.hidden;
    if (!w.hidden) $("#sideSearch").focus(); else { $("#sideSearch").value = ""; renderSidebar(); }
  });
  $("#sideSearch").addEventListener("input", renderSidebar);
  $("#sideSearch").addEventListener("keydown", (e) => { if (e.key === "Escape") { $("#sideSearch").value = ""; $("#sideSearchWrap").hidden = true; renderSidebar(); } });
  $("#trashBtn").addEventListener("click", openTrash);
  $("#goBtn").addEventListener("click", goPressed);
  $("#stopBtn").addEventListener("click", stopPressed);
  $("#linkInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.shiftKey) { e.preventDefault(); queueFromInput(); }
    else if (e.key === "Enter" && !e.ctrlKey) { e.preventDefault(); goPressed(); }
  });
  $("#linkInput").addEventListener("paste", (e) => {
    const links = parseLinks(e.clipboardData?.getData("text") || "");
    if (links.length < 2) return;             // one link: paste it as usual
    e.preventDefault();
    addToBatch(links);
  });
  $("#queueBtn").addEventListener("click", queueFromInput);
  $("#pingBtn").addEventListener("click", () => { T.ui.ping = T.ui.ping === false; save(); renderPingBtn();
    toast(T.ui.ping ? "I will chime and flash the taskbar when a run needs you." : "Pings off.", "", 2500); });
  $("#paletteBtn").addEventListener("click", openPalette);
  document.addEventListener("mousedown", (e) => { if (!$("#ctxMenu").contains(e.target)) closeMenu(); });
  window.addEventListener("blur", closeMenu);
  $("#sideBody").addEventListener("scroll", closeMenu);
  $("#addFirm").addEventListener("click", () => openRecruitingDialog("firm"));
  $("#addChat").addEventListener("click", () => openRecruitingDialog("chat"));
  $("#statusLegend").replaceChildren(...STATUSES.map((s) => h("span", {},
    h("i", { class: "dot " + STATUS_CLASS[s] }), s)));
  $("#answersBtn").addEventListener("click", openAnswers);
  $("#historyBtn").addEventListener("click", openHistory);
  $("#profileBtn").addEventListener("click", openProfile);
  $("#keysBtn").addEventListener("click", openKeys);
  $("#modalClose").addEventListener("click", closeModal);
  $("#scrim").addEventListener("click", closeModal);

  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
    const k = e.key.toLowerCase();
    if (e.ctrlKey && !e.altKey && winApi() && ["=", "+", "-", "_", "0"].includes(e.key)) {
      e.preventDefault();
      stepZoom(e.key === "0" ? 0 : e.key === "-" || e.key === "_" ? -1 : 1);
      return;
    }
    if (e.key === "Escape" && !$("#viewPop").hidden) { e.preventDefault(); toggleViewPop(false); return; }
    if (!$("#ctxMenu").hidden) {
      if (e.key === "Escape") { e.preventDefault(); closeMenu(); return; }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const items = [...$("#ctxMenu").querySelectorAll(".ctx-item")];
        const i = items.indexOf(document.activeElement);
        items[(i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
        return;
      }
    }
    if (e.ctrlKey && !e.shiftKey && !e.altKey && k === "k") {
      e.preventDefault();
      if (modalOpen()) { if ($("#modalTitle").textContent === "Go to") closeModal(); return; }
      openPalette();
      return;
    }
    if (modalOpen()) {
      if (e.key === "Escape") { e.preventDefault(); closeModal(); }
      return;
    }
    if ((e.ctrlKey || e.altKey) && !e.shiftKey && ["1", "2", "3", "4", "5", "6"].includes(k)) { e.preventDefault(); setTab(TABS[Number(k) - 1]); }
    else if (e.ctrlKey && !e.shiftKey && k === "b") { e.preventDefault(); setSidebar(!sideVisible()); }
    else if (e.ctrlKey && !e.shiftKey && k === "l") { e.preventDefault(); setTab("apply"); $("#linkInput").select(); }
    else if (e.ctrlKey && e.key === "Enter" && S.paused) { e.preventDefault(); cont(); }
    else if (!typing && e.key === "/") {
      e.preventDefault(); if (!sideVisible()) setSidebar(true);
      $("#sideSearchWrap").hidden = false; $("#sideSearch").focus();
    } else if (!typing && e.key === "?") { e.preventDefault(); openKeys(); }
  });

  // another window of the app changed the tracker
  window.addEventListener("storage", (e) => {
    if (e.key !== KEY) return;
    const { data } = loadTracker();
    // Navigation belongs to this window. Only sync the tracker and its list preferences.
    data.ui.tab = T.ui.tab;
    data.ui.sidebar = T.ui.sidebar;
    data.ui.sideW = T.ui.sideW;
    T = data;
    renderSidebar();
  });
  // deadlines move as the day changes
  setInterval(() => { if (!modalOpen()) renderSidebar(); }, 10 * 60 * 1000);
  setInterval(refreshStatus, 60 * 1000);
  setInterval(importNewJobs, 5 * 60 * 1000);
  setInterval(() => syncMail(), 30 * 60 * 1000);   // read-only Gmail check for confirmations, invites, rejections   // the finder runs every 30 min; pick its results up soon after
}

async function boot() {
  const { data, warn } = loadTracker();
  T = data;
  if (warn) toast(warn, "warn", 12000);
  wire();
  showSidebar();
  applySideW();
  setTab(T.ui.tab);
  renderSidebar();
  welcome();
  setRunState("idle");
  renderPingBtn();
  renderBatch();
  const st = await refreshStatus();
  if (st) {
    if (st.profile_error) {
      const b = block({ meta: "~/apply  profile", cmd: "Your profile needs fixing before the first run.", cls: "error" });
      b.querySelector(".block-out").append(h("p", { text: st.profile_error }));
    }
    if (st.answers_error) {
      const b = block({ meta: "~/apply  saved answers", cmd: "The saved-answers file needs fixing.", cls: "error" });
      b.querySelector(".block-out").append(h("p", { text: st.answers_error }));
    }
    for (const w of st.warnings || []) toast(w, "warn", 9000);
    if (st.run > 0) {               // show the current (or last) run again after a reload
      S.seq = Math.max(0, st.run_start - 1);
      S.replayUntil = st.seq;
    } else S.seq = st.seq;
    if (!st.run && (T.batch.running || T.batch.active)) {
      // the app was closed mid-queue: put the unfinished link back and wait for Start queue
      const item = batchItem(T.batch.running);
      if (item && item.status === "running") item.status = "waiting";
      T.batch.running = "";
      T.batch.active = false;
      T.batch.next = [];
      save();
      renderBatch();
      if (batchWaiting().length) toast(`${batchWaiting().length} link(s) are still in the queue. Press Start queue to go on.`, "", 8000);
    }
  } else {
    toast("Cannot reach the app. Start it from the AutoPilot shortcut.", "bad", 10000);
  }
  await importPending();
  await importNewJobs();
  importHistory();
  refreshDrafts();
  syncMail();
  pump();
}


// ---------------------------------------------------------------- left panel per tab
// ~/apply keeps the tracker; every other tab gets a panel of its own. Panel state lives outside the tracker data.
const SIDE_KEY = "apply.sidepanels";
const SP = (() => { try { return JSON.parse(localStorage.getItem(SIDE_KEY)) || {}; } catch (e) { return {}; } })();
SP.searches = Array.isArray(SP.searches) ? SP.searches : [];
SP.history = Array.isArray(SP.history) ? SP.history : [];
SP.stats = Object.assign({ range: "all", source: "all", ats: "all", resume: "all" }, SP.stats || {});
const saveSP = () => { try { localStorage.setItem(SIDE_KEY, JSON.stringify(SP)); } catch (e) { /* full */ } };
const SIDE_TITLES = { apply: "Tracker", recruiting: "Firms", stats: "Filters", today: "Calendar", jobs: "Searches", resume: "Resumes" };
const sp = {
  head: (text, ...extra) => h("div", { class: "sp-head" }, h("span", { text }), ...extra),
  row: (title, sub, onclick, o = {}) => h("button", { class: "sp-row" + (o.on ? " on" : "") + (o.cls ? " " + o.cls : ""), type: "button", onclick, title: o.title, disabled: o.disabled },
    o.dot && h("i", { class: "sp-dot " + o.dot }),
    h("span", { class: "sp-row-main" }, h("span", { class: "sp-title", text: title }), sub && h("small", { class: "muted", text: sub })),
    o.badge != null && o.badge !== "" && h("span", { class: "sp-badge" + (o.badgeCls ? " " + o.badgeCls : ""), text: String(o.badge) }),
    o.after),
  empty: (t) => h("p", { class: "muted sp-empty", text: t }),
  chips: (label, value, choices, set) => h("div", { class: "sp-chips" }, h("small", { class: "muted", text: label }),
    h("div", { class: "sp-chip-row" }, choices.map(([k, l]) => h("button", { type: "button", class: "sp-chip" + (value === k ? " on" : ""), onclick: () => set(k), text: l })))),
};
const spFill = (...kids) => $("#sidePanel").replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
function setSideMode(name) {
  const side = $("#sidebar");
  side.classList.toggle("mode-panel", name !== "apply");
  side.classList.toggle("mode-resume", name === "resume");
  $("#sideBody").hidden = name !== "apply";
  $("#sideResume").hidden = name !== "resume";
  $("#sidePanel").hidden = name === "apply" || name === "resume";
  const st = document.querySelector(".side-title"); if (st) st.textContent = SIDE_TITLES[name] || "Tracker";
}
function renderSidePanel() {
  const tab = T.ui.tab;
  try {
    if (tab === "recruiting") sideRecruiting();
    else if (tab === "stats") sideStats();
    else if (tab === "today") sideToday();
    else if (tab === "jobs") sideJobs();
  } catch (e) { console.error(e); $("#sidePanel").replaceChildren(sp.empty("This panel hit a problem: " + e.message)); }
}

// ---- ~/recruiting: every firm you are connected to, and what you have going on there
function sideRecruiting() {
  const groups = new Map();
  const get = (name, make = true) => {
    const k = firmKey(name);
    if (!k) return null;
    if (!groups.has(k) && make) groups.set(k, { k, name, firm: null, apps: [], people: [], chats: [] });
    return groups.get(k) || null;
  };
  for (const f of T.firms) { const g = get(f.company); if (g) { g.firm = f; g.name = f.company; } }
  for (const p of T.people) { const g = get(p.company); if (g) g.people.push(p); }
  for (const c of T.chats) { const g = get(c.firm); if (g) g.chats.push(c); }
  for (const a of T.apps) { if (a.status === "Skipped") continue; const g = get(a.company, false); if (g) g.apps.push(a); }
  const t = today();
  const nextFollow = (g) => g.chats.flatMap((c) => [c.status === "Scheduled" && c.date >= t && c.date, c.followup && c.status !== "Cancelled" && c.followup]).filter(Boolean).sort()[0] || "";
  const sub = (g) => [g.apps.length && plural(g.apps.length, "app"), g.people.length && plural(g.people.length, "contact"), g.chats.length && plural(g.chats.length, "chat")].filter(Boolean).join(" · ") || "nothing yet";
  const detail = (g) => {
    const nf = nextFollow(g);
    return h("div", { class: "sp-detail" },
      nf && h("small", { class: "sp-next", text: (nf < t ? "Overdue: " : "Next: ") + shortDate(nf) }),
      g.apps.length ? h("div", { class: "sp-sub" }, h("small", { class: "muted", text: "Applications" }),
        ...g.apps.map((a) => sp.row(a.role || appName(a), [a.status, a.date && shortDate(a.date)].filter(Boolean).join(" · "), () => openAppDialog(a), { cls: "mini" })))
        : h("small", { class: "muted", text: "No applications here yet." }),
      g.people.length && h("div", { class: "sp-sub" }, h("small", { class: "muted", text: "People" }),
        ...g.people.map((p) => sp.row(p.name, [p.title, p.status].filter(Boolean).join(" · "), () => openPersonDialog(p), { cls: "mini" }))),
      g.chats.length && h("div", { class: "sp-sub" }, h("small", { class: "muted", text: "Coffee chats" }),
        ...g.chats.map((c) => sp.row(c.person || "Chat", [c.status, c.date && shortDate(c.date), c.followup && "follow up " + shortDate(c.followup)].filter(Boolean).join(" · "),
          () => openRecruitingDialog("chat", c), { cls: "mini" }))));
  };
  const entry = (g, extra) => {
    const open = SP.firm === g.k;
    const nf = nextFollow(g);
    return h("div", { class: "sp-entry" + (open ? " open" : "") },
      sp.row(g.name, extra || sub(g), () => { SP.firm = open ? "" : g.k; saveSP(); sideRecruiting(); },
        { on: open, badge: nf ? shortDate(nf) : "", badgeCls: nf && nf < t ? "warn" : "" }),
      open && detail(g));
  };
  const all = [...groups.values()];
  const targets = all.filter((g) => g.firm).sort((a, b) => a.name.localeCompare(b.name));
  const warm = all.filter((g) => !g.apps.length && g.people.some((p) => p.status !== "No response")).sort((a, b) => b.people.length - a.people.length);
  const peopleKeys = new Set(T.people.map((p) => firmKey(p.company)).filter(Boolean));
  const cold = T.apps.filter((a) => SUBMITTED.has(a.status) && !peopleKeys.has(firmKey(a.company))).sort((a, b) => (b.date || "").localeCompare(a.date || ""));
  spFill(
    sp.head("Target firms", h("button", { class: "sp-add", type: "button", title: "Add a target firm", onclick: () => openRecruitingDialog("firm") }, "+")),
    ...(targets.length ? targets.map((g) => entry(g)) : [sp.empty("No target firms yet. Add one with +.")]),
    sp.head("Warm leads", h("small", { class: "muted", text: "you know someone, no application yet" })),
    ...(warm.length ? warm.slice(0, 25).map((g) => entry(g, plural(g.people.length, "contact") + " · not applied")) : [sp.empty("None right now.")]),
    sp.head(`Applied cold (${cold.length})`, h("small", { class: "muted", text: "no contact there yet" })),
    ...(cold.length ? cold.slice(0, 30).map((a) => sp.row(appName(a), [a.status, a.date && shortDate(a.date)].filter(Boolean).join(" · "), () => openAppDialog(a), { cls: "mini" }))
      : [sp.empty("Every application has a contact. Nice.")]),
    cold.length > 30 ? sp.empty(`and ${cold.length - 30} more`) : null);
}

// ---- ~/stats: filters that drive the charts, and which resume gets replies
let STATS_RES = null;   // { versions, uses } for the resume filter
const SOURCE_NAMES = { finder: "Job finder", local: "Local finder", auto: "Pasted link", linkedin: "LinkedIn", jobspy: "Job search", manual: "By hand" };
function atsOf(a) {
  const s = ((a.ats || "") + " " + (a.url || "")).toLowerCase();
  return /workday/.test(s) ? "Workday" : /greenhouse/.test(s) ? "Greenhouse" : /lever\.co|\blever\b/.test(s) ? "Lever" : /ashby/.test(s) ? "Ashby"
    : /icims/.test(s) ? "iCIMS" : /smartrecruiters/.test(s) ? "SmartRecruiters" : /taleo|oraclecloud/.test(s) ? "Oracle" : /successfactors/.test(s) ? "SuccessFactors"
    : /linkedin/.test(s) ? "LinkedIn" : "Other";
}
function resumeUse(a) {
  if (!STATS_RES || !a.url) return null;
  const k = normUrl(a.url);
  for (const [vid, list] of Object.entries(STATS_RES.uses || {})) {
    const u = list.find((x) => normUrl(x.url) === k);
    if (u) return { vid, tailored: !!u.tailored };
  }
  return null;
}
function statsMatch(a, skip = "") {
  const f = SP.stats;
  if (skip !== "range" && f.range !== "all") {
    const d = new Date(Date.now() - (Number(f.range) - 1) * 864e5);
    if ((a.date || "") < `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`) return false;
  }
  if (skip !== "source" && f.source !== "all" && (a.source || "manual") !== f.source) return false;
  if (skip !== "ats" && f.ats !== "all" && atsOf(a) !== f.ats) return false;
  if (skip !== "resume" && f.resume !== "all") {
    const u = resumeUse(a);
    if (f.resume === "none" ? u : f.resume === "tailored" ? !(u && u.tailored) : !(u && u.vid === f.resume)) return false;
  }
  return true;
}
function sideStats() {
  if (!STATS_RES) {
    STATS_RES = { versions: [], uses: {} };
    Promise.all([api("/api/tailor/versions", {}), api("/api/tailor/v-uses", {})])
      .then(([v, u]) => { STATS_RES = { versions: v.versions, uses: u.uses }; if (T.ui.tab === "stats") { renderTrackerStats(); sideStats(); } })
      .catch(() => { /* older server: no resume filter */ });
  }
  const f = SP.stats;
  const set = (key) => (v) => { f[key] = v; saveSP(); renderTrackerStats(); sideStats(); };
  const subs = T.apps.filter((a) => SUBMITTED.has(a.status) && STAGES.includes(a.stage));
  const replied = (a) => a.status !== "Submitted" || a.stage !== "Applied";
  const sources = [...new Set(subs.map((a) => a.source || "manual"))];
  const atss = [...new Set(subs.map(atsOf))].sort();
  const active = ["range", "source", "ats", "resume"].filter((k) => f[k] !== "all").length;
  const rate = (list) => list.length ? Math.round(100 * list.filter(replied).length / list.length) + "%" : "—";
  // response rate per resume version, under the other filters
  const base = subs.filter((a) => statsMatch(a, "resume"));
  const byV = (STATS_RES.versions || []).map((v) => [v, base.filter((a) => { const u = resumeUse(a); return u && u.vid === v.id; })]);
  const tailored = base.filter((a) => { const u = resumeUse(a); return u && u.tailored; });
  const unknown = base.filter((a) => !resumeUse(a));
  const shown = subs.filter((a) => statsMatch(a)).sort((a, b) => (b.date || "").localeCompare(a.date || ""));
  spFill(
    sp.head("Filters", active ? h("button", { class: "sp-add", type: "button", title: "Clear filters",
      onclick: () => { Object.assign(f, { range: "all", source: "all", ats: "all", resume: "all" }); saveSP(); renderTrackerStats(); sideStats(); } }, "Clear") : null),
    sp.chips("When", f.range, [["all", "All time"], ["7", "7 days"], ["30", "30 days"], ["90", "90 days"]], set("range")),
    sp.chips("Found through", f.source, [["all", "All"], ...sources.map((s) => [s, SOURCE_NAMES[s] || s])], set("source")),
    sp.chips("Application system", f.ats, [["all", "All"], ...atss.map((s) => [s, s])], set("ats")),
    sp.chips("Resume", f.resume, [["all", "All"], ...(STATS_RES.versions || []).map((v) => [v.id, v.name]), ["tailored", "Tailored"], ["none", "Not recorded"]], set("resume")),
    sp.head("Replies by resume"),
    h("table", { class: "sp-table" }, h("thead", {}, h("tr", {}, ["Resume", "Apps", "Replies", "Rate"].map((x) => h("th", { text: x })))),
      h("tbody", {}, [...byV.map(([v, list]) => [v.name + (v.main ? " (main)" : ""), list]), ["Tailored copies", tailored], ["Not recorded", unknown]]
        .map(([name, list]) => h("tr", {}, h("td", { text: name }), h("td", { text: String(list.length) }), h("td", { text: String(list.filter(replied).length) }), h("td", { text: rate(list) }))))),
    h("small", { class: "muted sp-foot", text: "Resume use is recorded from Dec 8 on, so older applications show as Not recorded." }),
    sp.head(`Matching applications (${shown.length})`),
    ...(shown.length ? shown.slice(0, 40).map((a) => sp.row(appName(a), [a.stage !== "Applied" ? a.stage : a.status, a.date && shortDate(a.date)].filter(Boolean).join(" · "),
      () => openAppDialog(a), { cls: "mini", dot: replied(a) ? "ok" : "" })) : [sp.empty("Nothing matches these filters.")]),
    shown.length > 40 ? sp.empty(`and ${shown.length - 40} more`) : null);
}

// ---- ~/today: the next two weeks at a glance
let GCAL = { events: [], loaded: 0, error: "", configured: false };
function loadGcal() {
  if (Date.now() - GCAL.loaded < 5 * 60 * 1000) return;
  GCAL.loaded = Date.now();
  api("/api/calendar").then((r) => {
    GCAL.configured = !!r.configured; GCAL.error = r.error || ""; GCAL.events = Array.isArray(r.events) ? r.events : [];
    if (T.ui.tab === "today") sideToday();
  }).catch(() => { GCAL.loaded = 0; });
}
function todayEvents() {
  const t = today();
  const ev = [];
  for (const g of GCAL.events) ev.push({ day: g.day, kind: "gcal", text: (g.time ? g.time + " " : "") + g.title + (g.where ? " · " + g.where : ""), open: () => {} });
  for (const a of T.apps) {
    if (a.deadline && !CLOSED.has(a.status)) ev.push({ day: a.deadline, kind: "deadline", text: (a.status === "Started" ? "Finish " : "Apply: ") + appName(a), open: () => openAppDialog(a) });
  }
  for (const c of T.chats) {
    const who = [c.person, c.firm].filter(Boolean).join(" · ");
    if (c.date && c.status === "Scheduled") ev.push({ day: c.date, kind: "chat", text: "Chat: " + who + (c.time ? " at " + c.time : ""), open: () => { setTab("recruiting"); openRecruitingDialog("chat", c); } });
    if (c.followup && c.status !== "Cancelled") ev.push({ day: c.followup, kind: "follow", text: "Follow up: " + who, open: () => { setTab("recruiting"); openRecruitingDialog("chat", c); } });
  }
  return ev.map((e) => ({ ...e, overdue: e.day < t }));
}
function sideToday() {
  loadGcal();
  const t = today();
  const ev = todayEvents();
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  if (!SP.day) SP.day = t;
  if (!/^\d{4}-\d{2}$/.test(SP.month || "")) SP.month = t.slice(0, 7);
  const [y, m] = SP.month.split("-").map(Number);
  const first = new Date(y, m - 1, 1);
  const start = new Date(y, m - 1, 1 - first.getDay());          // the Sunday on or before the 1st
  const weeks = Math.ceil((first.getDay() + new Date(y, m, 0).getDate()) / 7);
  const days = [...Array(weeks * 7)].map((_, i) => iso(new Date(start.getFullYear(), start.getMonth(), start.getDate() + i)));
  const go = (delta) => { const d = new Date(y, m - 1 + delta, 1); SP.month = iso(d).slice(0, 7); saveSP(); sideToday(); };
  const cell = (d) => {
    const items = ev.filter((e) => e.day === d);
    const kinds = ["deadline", "chat", "follow", "gcal"].filter((k) => items.some((e) => e.kind === k));
    return h("button", { type: "button", class: "cal-day" + (d.slice(0, 7) !== SP.month ? " out" : "") + (d === SP.day ? " on" : "") + (d === t ? " today" : "") + (d < t ? " past" : ""),
      title: `${shortDate(d)}: ${items.length ? plural(items.length, "thing") : "nothing"}`,
      onclick: () => { SP.day = d; if (d.slice(0, 7) !== SP.month) SP.month = d.slice(0, 7); saveSP(); sideToday(); } },
      h("span", { class: "cal-num", text: String(+d.slice(8)) }),
      h("span", { class: "sp-dots" }, ...kinds.map((k) => h("i", { class: "sp-dot " + k }))));
  };
  const list = (items) => items.map((e) => sp.row(e.text, e.overdue ? "was " + shortDate(e.day) : "", e.open, { cls: "mini", dot: e.kind }));
  const overdue = ev.filter((e) => e.overdue && e.kind !== "chat" && e.kind !== "gcal");
  const dayItems = ev.filter((e) => e.day === SP.day);
  const monthCount = ev.filter((e) => e.day.slice(0, 7) === SP.month).length;
  const done = T.apps.filter((a) => SUBMITTED.has(a.status) && a.date === t);
  const chatsDone = T.chats.filter((c) => c.status === "Done" && c.date === t);
  spFill(
    h("div", { class: "cal" },
      h("div", { class: "cal-head" },
        h("button", { class: "cal-nav", type: "button", title: "Previous month", "aria-label": "Previous month", onclick: () => go(-1) }, "‹"),
        h("div", { class: "cal-title" }, h("b", { text: first.toLocaleDateString([], { month: "long", year: "numeric" }) }),
          h("small", { class: "muted", text: monthCount ? plural(monthCount, "thing") : "nothing scheduled" })),
        SP.month !== t.slice(0, 7) && h("button", { class: "cal-today", type: "button", onclick: () => { SP.month = t.slice(0, 7); SP.day = t; saveSP(); sideToday(); } }, "Today"),
        h("button", { class: "cal-nav", type: "button", title: "Next month", "aria-label": "Next month", onclick: () => go(1) }, "›")),
      h("div", { class: "cal-grid" }, ..."SMTWTFS".split("").map((x) => h("span", { class: "cal-wd", text: x })), ...days.map(cell))),
    h("div", { class: "sp-legend" }, h("span", {}, h("i", { class: "sp-dot deadline" }), "Deadline"), h("span", {}, h("i", { class: "sp-dot chat" }), "Chat"), h("span", {}, h("i", { class: "sp-dot follow" }), "Follow-up"), GCAL.configured && h("span", {}, h("i", { class: "sp-dot gcal" }), "Google")),
    GCAL.error ? sp.empty(GCAL.error) : (!GCAL.configured && GCAL.loaded ? sp.empty("Google Calendar: add GCAL_ICAL_URL to .env") : null),
    sp.head(SP.day === t ? "Today" : new Date(SP.day + "T12:00:00").toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" })),
    ...(dayItems.length ? list(dayItems) : [sp.empty("Nothing on this day.")]),
    overdue.length ? sp.head(`Overdue (${overdue.length})`) : null,
    ...list(overdue),
    sp.head(`Done today (${done.length + chatsDone.length})`),
    ...(done.length || chatsDone.length ? [...done.map((a) => sp.row(appName(a), "submitted", () => openAppDialog(a), { cls: "mini", dot: "ok" })),
      ...chatsDone.map((c) => sp.row("Chat with " + (c.person || c.firm), "done", () => { setTab("recruiting"); openRecruitingDialog("chat", c); }, { cls: "mini", dot: "ok" }))]
      : [sp.empty("Nothing marked done yet today.")]));
}

// ---- ~/jobs: saved searches, history, and what is new since the last run
const searchKey = (q) => JSON.stringify(["mode", "term", "location", "radius", "hours", "board", "workplace", "minimum"].map((k) => String(q[k] ?? "").trim().toLowerCase()));
const searchName = (q) => [q.term && q.term.trim() || (q.mode === "gigs" ? "Part-time" : "Internships"), q.location && q.location.trim()].filter(Boolean).join(" · ");
function currentSearchForm() { return $("#view-jobs [role=region]:not([hidden]) form"); }
function jobsRecord(query, listings) {
  const urls = listings.map((l) => l.url).filter(Boolean);
  const key = searchKey(query);
  SP.history = [{ query, when: new Date().toISOString(), count: listings.length }, ...SP.history.filter((x) => searchKey(x.query) !== key)].slice(0, 12);
  const s = SP.searches.find((x) => searchKey(x.query) === key);
  let fresh = null;
  if (s) {
    const seen = new Set(s.seen || []);
    fresh = new Set(urls.filter((u) => !seen.has(u)));
    s.fresh = s.last ? fresh.size : 0;
    s.seen = [...new Set([...(s.seen || []), ...urls])].slice(-800);
    s.last = new Date().toISOString();
    s.count = listings.length;
  }
  saveSP();
  if (T.ui.tab === "jobs") sideJobs();
  return s && s.fresh ? fresh : null;
}
function fillSearchForm(form, query) {
  for (const [k, v] of Object.entries(query)) {
    const el = form.elements[k];
    if (!el || k === "mode") continue;
    if (el instanceof RadioNodeList || (el.length && !el.tagName)) { for (const r of el) r.checked = r.value === v; }
    else if (el.type === "checkbox") el.checked = !!v;
    else el.value = v;
  }
  if (form.elements.radius) form.elements.radius.disabled = !(form.elements.location && form.elements.location.value.trim());
  if (form._check) form._check();
}
function runSearch(query) {
  const choice = document.querySelector(`[data-search-mode="${query.mode === "gigs" ? "gigs" : "internships"}"]`);
  if (choice) choice.click();
  const form = currentSearchForm();
  if (!form) return;
  fillSearchForm(form, query);
  form.requestSubmit();
}
function sideJobs() {
  const ago = (iso) => { if (!iso) return "never run"; const m = Math.round((Date.now() - Date.parse(iso)) / 6e4); return m < 1 ? "just now" : m < 60 ? m + "m ago" : m < 1440 ? Math.round(m / 60) + "h ago" : Math.round(m / 1440) + "d ago"; };
  const saveCurrent = () => {
    const form = currentSearchForm();
    if (!form) return;
    const query = { ...Object.fromEntries(new FormData(form)), mode: form.dataset.mode };
    if (SP.searches.some((x) => searchKey(x.query) === searchKey(query))) { toast("That search is already saved.", "", 2500); return; }
    SP.searches.unshift({ id: Date.now().toString(36), name: searchName(query), query, seen: [], last: "", fresh: 0 });
    saveSP(); sideJobs(); toast("Saved. Run it any time from the left.", "ok", 2500);
  };
  const del = (s) => h("button", { class: "sp-x", type: "button", title: "Remove this saved search", "aria-label": "Remove",
    onclick: (e) => { e.stopPropagation(); SP.searches = SP.searches.filter((x) => x !== s); saveSP(); sideJobs(); } }, "×");
  const star = (q) => h("button", { class: "sp-x", type: "button", title: "Save this search",
    onclick: (e) => { e.stopPropagation(); if (!SP.searches.some((x) => searchKey(x.query) === searchKey(q))) { SP.searches.unshift({ id: Date.now().toString(36), name: searchName(q), query: q, seen: [], last: "", fresh: 0 }); saveSP(); } sideJobs(); } }, "☆");
  const all = paidJobs();
  const openPaid = all.filter(({ a }) => ["Saved", "Started", "Ready to submit"].includes(a.status));
  const counts = { near: openPaid.filter(({ info }) => info.remote || (info.miles !== null && info.miles <= 5)).length, remote: openPaid.filter(({ info }) => info.remote).length, all: openPaid.length };
  spFill(
    sp.head("Saved searches", h("button", { class: "sp-add", type: "button", title: "Save the search in the form on the right", onclick: saveCurrent }, "Save current")),
    ...(SP.searches.length ? SP.searches.map((s) => sp.row(s.name, [s.query.mode === "gigs" ? "gigs" : "internships", s.count != null && plural(s.count, "result"), ago(s.last)].filter(Boolean).join(" · "),
      () => { s.fresh = 0; saveSP(); runSearch(s.query); }, { badge: s.fresh ? s.fresh + " new" : "", badgeCls: "new", after: del(s), title: "Run this search" }))
      : [sp.empty("Fill in a search on the right, then press Save current.")]),
    sp.head("Recent searches"),
    ...(SP.history.length ? SP.history.map((x) => sp.row(searchName(x.query), [plural(x.count, "result"), ago(x.when)].join(" · "), () => runSearch(x.query),
      { cls: "mini", after: star(x.query), title: "Run it again" })) : [sp.empty("Your searches will show here.")]),
    sp.head("Paid jobs saved"),
    ...PAID_FILTERS.map(([k, label]) => sp.row(label, "", () => { T.ui.paidFilter = k; save(); renderPaidJobs(); sideJobs(); }, { on: T.ui.paidFilter === k, badge: counts[k] ?? "", cls: "mini" })));
}

// ---- ~/apply: what is filling or queued, pinned on top of the tracker
function updatePinned() {
  const body = $("#sideBody");
  if (!body) return;
  const old = $("#pinnedQueue");
  const items = (T.batch && T.batch.items || []).filter((i) => ["running", "waiting", "paused", "ready"].includes(i.status));
  if (!items.length) { if (old) old.remove(); return; }
  const order = { running: 0, paused: 1, ready: 2, waiting: 3 };
  const label = { waiting: "queued", running: "filling now", ready: "ready for Submit", paused: "needs you" };
  const el = h("div", { id: "pinnedQueue", class: "sp-pinned" },
    h("div", { class: "sp-head" }, h("span", { text: "Filling and queued" }), h("small", { class: "muted", text: String(items.length) })),
    ...[...items].sort((a, b) => order[a.status] - order[b.status]).slice(0, 6).map((i) => {
      const app = trackedApp(i.url);
      let host = ""; try { host = new URL(i.url).hostname.replace(/^www\./, ""); } catch (e) { /* not a link */ }
      return sp.row(app ? appName(app) : i.label || host, label[i.status], () => app ? openAppDialog(app) : setTab("apply"), { cls: "mini", dot: "q-" + i.status });
    }),
    items.length > 6 ? sp.empty(`and ${items.length - 6} more in the queue`) : null);
  if (old) old.replaceWith(el); else body.prepend(el);
}

// ---------------------------------------------------------------- ~/resume: edit the resume as LaTeX, with saved versions
let RZ = null;   // { versions, cur (version id or ""), name, tex, built, preview, problems, note, dirty }
function rzWhen(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const same = d.toDateString() === new Date().toDateString();
  return same ? "Today " + d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" })
      + " " + d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}
async function renderResumeEditor() {
  const box = $("#resumeEditor");
  if (!box) return;
  if (RZ) {
    try { RZ.uses = (await api("/api/tailor/v-uses", {})).uses; } catch (e) { /* keep the old list */ }
    drawResumeEditor(); return;
  }
  box.textContent = "Loading your resume...";
  try {
    const versions = (await api("/api/tailor/versions", {})).versions;
    const main = versions.find((v) => v.main) || versions[0];
    const m = (await api("/api/tailor/v-get", { id: main.id })).master;
    const uses = (await api("/api/tailor/v-uses", {})).uses;
    RZ = { uses, versions, cur: main.id, name: main.name, tex: m.tex, built: m.built, preview: m.preview, problems: m.problems, note: "", dirty: false };
  } catch (e) {
    box.replaceChildren(h("p", { class: "rz-error", text: e.status === 404 || e.message === "not found"
      ? "The resume versions need the newest AutoPilot server. Close AutoPilot completely and open it again."
      : "Could not load your resume: " + e.message }), h("button", { class: "btn small", type: "button", onclick: () => renderResumeEditor() }, "Try again"));
    return;
  }
  drawResumeEditor();
}
async function rzOpen(v) {
  if (RZ.dirty) { toast("You have unsaved edits. Save a version first, or press Discard edits.", "bad"); return; }
  try {
    const m = (await api("/api/tailor/v-get", { id: v.id })).master;
    Object.assign(RZ, { cur: v.id, name: v.name, tex: m.tex, built: m.built, preview: m.preview, problems: m.problems, note: "", dirty: false });
  } catch (e) { toast(e.message, "bad"); }
  drawResumeEditor();
}
function drawResumeEditor() {
  try { drawResumeEditorInner(); }
  catch (e) { console.error(e); $("#resumeEditor").replaceChildren(h("p", { class: "rz-error", text: "The resume editor hit a problem drawing: " + e.message })); }
}
function drawResumeEditorInner() {
  const box = $("#resumeEditor");
  const cur = RZ.versions.find((v) => v.id === RZ.cur);
  const ta = h("textarea", { class: "rz-tex", spellcheck: "false", "aria-label": "Resume LaTeX" }, RZ.tex || "");
  const dirtyTag = h("span", { class: "rz-dirty", text: RZ.dirty ? "Unsaved edits" : "", hidden: !RZ.dirty });
  ta.addEventListener("input", () => { RZ.tex = ta.value; if (!RZ.dirty) { RZ.dirty = true; dirtyTag.textContent = "Unsaved edits"; dirtyTag.hidden = false; } });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Tab") { e.preventDefault(); ta.setRangeText("  ", ta.selectionStart, ta.selectionEnd, "end"); ta.dispatchEvent(new Event("input")); }
    else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.stopPropagation(); build.click(); }
    else if ((e.key === "s" || e.key === "S") && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.stopPropagation(); save.click(); }
  });
  const nameIn = h("input", { class: "rz-name", value: RZ.name || "", placeholder: "Name this version", "aria-label": "Version name", autocomplete: "off" });
  nameIn.addEventListener("input", () => { RZ.name = nameIn.value; });
  const act = async (btn, label, fn) => {
    btn.disabled = true; btn.textContent = label;
    try { await fn(); } catch (e) { toast(e.message, "bad"); }
    drawResumeEditor();
  };
  const build = h("button", { class: "btn small", type: "button", title: "Compile with Tectonic (Ctrl+Enter)", onclick: () => act(build, "Building...", async () => {
    const m = (await api("/api/tailor/master-build", { tex: ta.value })).master;
    Object.assign(RZ, { tex: m.tex, built: m.built, preview: m.preview, problems: m.problems, note: m.note });
  }) }, "Build");
  const saveReq = async (id) => {
    const m = (await api("/api/tailor/v-save", { tex: ta.value, id, name: nameIn.value })).master;
    Object.assign(RZ, { tex: m.tex, built: m.built, preview: m.preview, problems: m.problems, note: m.note, versions: m.versions || RZ.versions });
    if (m.version) { RZ.cur = m.version.id; RZ.name = m.version.name; RZ.dirty = false; toast(m.note, "ok", 3000); }
  };
  const save = h("button", { class: "btn small primary", type: "button", title: "Ctrl+S. Builds it and keeps it in the list" + (cur ? " (replaces this version)" : ""),
    onclick: () => act(save, "Saving...", () => saveReq(RZ.cur)) }, cur ? "Save" : "Save version");
  const saveNew = cur && h("button", { class: "btn small ghost", type: "button", title: "Keep this version as it was and save these edits as a new one",
    onclick: () => act(saveNew, "Saving...", () => saveReq("")) }, "Save as new");
  const discard = RZ.dirty && h("button", { class: "btn small ghost", type: "button", onclick: () => { RZ.dirty = false; const v = cur; RZ.cur = ""; v ? rzOpen(v) : (RZ = null, renderResumeEditor()); } }, "Discard edits");
  const open = RZ.built && h("button", { class: "btn small ghost", type: "button",
    onclick: async () => { try { await api("/api/tailor/master-open", {}); } catch (e) { toast(e.message, "bad"); } } }, "Open PDF");
  const list = RZ.versions.map((v) => {
    const sel = h("button", { class: "rz-pick" + (v.main ? " on" : ""), type: "button", disabled: v.main,
      title: v.main ? "This is your main resume" : "Make this my main resume (fills upload it)",
      "aria-label": v.main ? "Main resume" : "Make this the main resume",
      onclick: async (e) => { e.stopPropagation();
        try { RZ.versions = (await api("/api/tailor/v-main", { id: v.id })).versions; toast(`"${v.name}" is now your main resume.`, "ok", 3500); } catch (er) { toast(er.message, "bad"); }
        drawResumeEditor(); } }, v.main ? "Main" : "Make main");
    const del = !v.main && h("button", { class: "rz-del", type: "button", title: "Delete this version", "aria-label": "Delete version",
      onclick: async (e) => { e.stopPropagation(); if (RZ.cur === v.id && RZ.dirty) { toast("Discard your edits first.", "bad"); return; }
        try { RZ.versions = (await api("/api/tailor/v-delete", { id: v.id })).versions; if (RZ.cur === v.id) { RZ = null; await renderResumeEditor(); return; } } catch (er) { toast(er.message, "bad"); }
        drawResumeEditor(); } }, "×");
    const used = (RZ.uses && RZ.uses[v.id]) || [];
    const row = h("div", { class: "rz-item" + (v.id === RZ.cur ? " cur" : ""), tabindex: "0", onclick: () => rzOpen(v),
      onkeydown: (e) => { if (e.key === "Enter") rzOpen(v); } },
      h("div", { class: "rz-item-main" }, h("span", { class: "rz-item-name", text: v.name }),
        h("small", { class: "muted", text: "Changed " + rzWhen(v.modified) + (used.length ? ` · used for ${used.length}` : "") })),
      h("div", { class: "rz-item-side" }, sel, del));
    const useList = v.id === RZ.cur ? h("div", { class: "rz-uses" },
      h("div", { class: "rz-uses-head", text: used.length ? `Applications that used this resume (${used.length})` : "No application has used this resume yet." }),
      ...used.map((u) => {
        const a = trackedApp(u.url);
        let host = ""; try { host = new URL(u.url).hostname.replace(/^www\./, ""); } catch (e) { /* not a link */ }
        return h("button", { class: "rz-use", type: "button", disabled: !a, title: a ? "Open this application" : "Not in your tracker", onclick: () => a && openAppDialog(a) },
          h("span", { class: "rz-use-name", text: a ? appName(a) : host || u.url }),
          h("small", { class: "muted", text: [a && a.status, u.tailored ? "tailored" + (u.grad ? " · " + u.grad : "") : "", rzWhen(u.when)].filter(Boolean).join(" · ") }));
      })) : null;
    return h("li", { class: "rz-entry" }, row, useList);
  });
  const mode = RZ.mode || "chat";
  const seg = h("div", { class: "rz-seg", role: "group", "aria-label": "View" },
    ...[["chat", "Chat"], ["code", "Code"], ["split", "Split"], ["pdf", "PDF"]].map(([k, label]) =>
      h("button", { type: "button", class: mode === k ? "on" : "", onclick: () => { RZ.mode = k; drawResumeEditor(); } }, label)));
  const problems = (RZ.problems || []).length ? h("ul", { class: "rz-problems" }, ...RZ.problems.map((p) => h("li", { text: p }))) : null;
  const preview = RZ.preview ? h("img", { class: "rz-preview", src: RZ.preview, alt: "Preview of the resume" })
    : h("p", { class: "muted rz-empty", text: "Press Build to preview the resume here." });
  const side = $("#sideResume");
  if (side) side.replaceChildren(h("ul", { class: "rz-list" }, ...list),
    h("button", { class: "btn small ghost rz-new", type: "button", onclick: () => {
      if (RZ.dirty) { toast("Save or discard your edits first.", "bad"); return; }
      Object.assign(RZ, { cur: "", name: "", note: "Editing a copy. Save version keeps it as a new entry.", dirty: false }); drawResumeEditor(); } }, "+ New from this"));
  box.replaceChildren(h("div", { class: "rz" },
    h("div", { class: "rz-work" },
      h("div", { class: "rz-bar" }, nameIn, dirtyTag, h("span", { class: "spacer" }), seg, open, discard, build, saveNew, save),
      h("small", { class: "muted rz-note", text: RZ.note || (cur && cur.main ? "This is your main resume: normal fills upload it, and tailored copies start from it." : "Saving here does not change your main resume. Use Make main in the list.") }),
      problems,
      h("div", { class: "rz-cols m-" + mode }, ta, h("div", { class: "rz-pv" }, preview), mode === "chat" ? rzChat() : null))));
  const log = box.querySelector(".rz-log");
  if (log) log.scrollTop = log.scrollHeight;
}
// The chat beside the preview: say what to change, the resume rebuilds. Nothing is saved until Save.
function rzChat() {
  const chat = RZ.chat || (RZ.chat = { log: [], undo: [], busy: false, draft: "" });
  const input = h("textarea", { class: "rz-say", rows: 1, placeholder: "Tell me what to change", "aria-label": "Message", disabled: chat.busy }, chat.draft);
  input.addEventListener("input", () => { chat.draft = input.value; });
  const send = async () => {
    const message = input.value.trim();
    if (!message || chat.busy) return;
    const mine = RZ, before = { tex: RZ.tex, built: RZ.built, preview: RZ.preview, problems: RZ.problems, dirty: RZ.dirty };
    const history = chat.log.slice(-10);
    chat.log.push({ who: "me", text: message });
    chat.busy = true; chat.draft = "";
    drawResumeEditor();
    try {
      const r = (await api("/api/tailor/chat", { tex: before.tex, message, history })).chat;
      let text = r.reply;
      if (r.changed && RZ === mine && RZ.tex === before.tex) {
        chat.undo.push(before);
        Object.assign(RZ, { tex: r.tex, built: r.built, preview: r.preview, problems: r.problems, dirty: true, note: "Not saved yet. Press Save to keep it." });
        if ((r.problems || []).length) text += " Check this: " + r.problems.join(" ");
      } else if (r.changed) text = "You switched or edited the resume while I was working, so I did not apply that. Send it again.";
      chat.log.push({ who: "claude", text });
    } catch (e) {
      chat.log.push({ who: "claude", text: e.message });
      chat.draft = message;
    }
    chat.busy = false;
    if (RZ === mine) drawResumeEditor();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); send(); }
  });
  const undo = chat.undo.length ? h("button", { class: "btn small ghost", type: "button", disabled: chat.busy, onclick: () => {
    Object.assign(RZ, chat.undo.pop(), { note: "" });
    chat.log.push({ who: "claude", text: "Undone." });
    drawResumeEditor();
  } }, "Undo last change") : null;
  return h("div", { class: "rz-chat" },
    h("div", { class: "rz-log", role: "log" },
      ...chat.log.map((m) => h("div", { class: "rz-msg " + (m.who === "me" ? "me" : "bot"), text: m.text })),
      chat.busy ? h("div", { class: "rz-msg bot muted", text: "Editing and rebuilding..." }) : null),
    undo,
    h("div", { class: "rz-send" }, input, h("button", { class: "btn small primary rz-enter", type: "button", title: "Send (Enter)", "aria-label": "Send", disabled: chat.busy, onclick: send }, icon("i-enter"))));
}

// ---------------------------------------------------------------- resume tailor
// A copy of the resume for one posting: graduation date set to what the application asks, bullets untouched unless
// The user allows a light touch. The user edits, previews and approves; only then does the fill upload it (First_Last_Resume.docx, its Word copy).
async function openTailorDialog(a) {
  if (!a.url) { toast("Add the posting link to this application first.", "bad"); return; }
  let r = null;
  try { r = (await api("/api/tailor/get", { url: a.url })).resume; } catch (e) { toast(e.message, "bad"); return; }
  if (r && r.id) { showTailored(a, r); return; }
  tailorStart(a);
}
function tailorStart(a) {
  const grad = h("input", { name: "grad", autocomplete: "off", placeholder: "May 2028" });
  const keep = h("input", { type: "checkbox", checked: true });
  const body = h("div", { class: "tailor" },
    h("p", { class: "muted", text: "Makes a copy of your resume for this posting. Your normal resume does not change, and nothing is uploaded until you approve the copy." }),
    field("Graduation date on this copy (leave empty to use what the posting asks for, or keep yours)", grad, true),
    h("label", { class: "check-field" }, keep, "Leave the description bullets exactly as they are"),
    h("small", { class: "muted", text: "Untick to let Claude lightly reword your existing bullets to echo the posting. It never adds facts, and you see and can undo every change." }));
  const go = h("button", { class: "btn primary", type: "button", onclick: async () => {
    go.disabled = true;
    go.textContent = keep.checked ? "Building..." : "Asking Claude, then building...";
    try {
      const res = await api("/api/tailor/make", { url: a.url, company: a.company || "", role: a.role || "",
        grad: grad.value.trim(), bullets: keep.checked ? "keep" : "light" });
      showTailored(a, res.resume);
    } catch (e) { toast(e.message, "bad"); go.disabled = false; go.textContent = "Make the copy"; }
  } }, "Make the copy");
  openModal(`Tailor resume: ${appName(a)}`, body,
    [h("span", { class: "spacer" }), h("button", { class: "btn ghost", type: "button", onclick: closeModal, text: "Cancel" }), go]);
}
function showTailored(a, r) {
  const approved = r.status === "approved";
  const grad = h("input", { name: "grad", value: r.grad || "", autocomplete: "off" });
  const changed = new Set(r.changed || []);
  const boxes = [];
  let group = null;
  const rows = [];
  for (const l of r.lines || []) {
    if (l.group !== group) { group = l.group; rows.push(h("div", { class: "tailor-group", text: group })); }
    const ta = h("textarea", { class: "tailor-line" + (changed.has(l.n) ? " changed" : ""), rows: 3,
      "aria-label": l.kind === "skills" ? l.label : "Bullet" }, l.text);
    boxes.push([l, ta]);
    rows.push(h("div", { class: "tailor-row" }, l.kind === "skills" && h("small", { class: "muted", text: l.label }),
      changed.has(l.n) && h("small", { class: "tag amber", text: "reworded by Claude" }), ta));
  }
  const tex = h("textarea", { class: "tailor-tex", spellcheck: "false", rows: 16 }, r.tex || "");
  const problems = (r.problems || []).length
    ? h("div", { class: "err", role: "alert" }, ...r.problems.map((p) => h("div", { text: p })))
    : (r.built ? h("div", { class: "tag green", text: "Built: one page, checks passed" }) : null);
  const preview = r.preview ? h("img", { class: "tailor-preview", src: r.preview, alt: "Preview of the tailored resume" })
    : (r.built ? h("p", { class: "muted", text: "No preview here (PyMuPDF is not installed). Use Open PDF to look at it." }) : null);
  const status = h("p", { class: "muted" },
    approved ? "Approved. The next fill of this posting uploads it as First_Last_Resume.docx. Editing it puts it back to draft."
      : "Draft. Check it, edit anything, then approve it. Until then the fill uploads your normal resume.",
    r.note ? " " + r.note : "", r.base_grad && r.grad !== r.base_grad ? ` Graduation date: ${r.base_grad} on your normal resume, ${r.grad} on this copy.` : "");
  const busy = (btn, text) => { btn.disabled = true; btn.textContent = text; };
  const rebuild = h("button", { class: "btn", type: "button", onclick: async () => {
    busy(rebuild, "Rebuilding...");
    const lines = boxes.filter(([l, ta]) => ta.value.trim() !== l.text).map(([l, ta]) => ({ n: l.n, text: ta.value }));
    const body = { id: r.id, lines };
    if (grad.value.trim() && grad.value.trim() !== r.grad) body.grad = grad.value.trim();
    if (texBox.open && tex.value !== r.tex) { delete body.lines; body.tex = tex.value; }
    try { showTailored(a, (await api("/api/tailor/edit", body)).resume); } catch (e) { toast(e.message, "bad"); rebuild.disabled = false; rebuild.textContent = "Save edits and rebuild"; }
  } }, "Save edits and rebuild");
  const texBox = h("details", { class: "tailor-advanced" }, h("summary", {}, "Edit the LaTeX directly"),
    h("small", { class: "muted", text: "Used instead of the boxes above when you change it here." }), tex);
  const scopeSel = h("select", { name: "grad-scope", title: "Where the graduation date on this resume is used in the application form" },
    h("option", { value: "job" }, "Form: this application only"),
    h("option", { value: "all" }, "Form: this and all future applications"));
  const approve = h("button", { class: "btn primary", type: "button", disabled: approved || !r.built || (r.problems || []).length > 0,
    onclick: async () => {
      busy(approve, "Approving...");
      try { showTailored(a, (await api("/api/tailor/approve", { id: r.id, scope: scopeSel.value })).resume); toast("Approved. The next fill uploads it as First_Last_Resume.docx and uses its graduation date in the form.", "ok"); }
      catch (e) { toast(e.message, "bad"); approve.disabled = false; approve.textContent = "Approve"; }
    } }, approved ? "Approved" : "Approve");
  const foot = [
    confirmButton("Discard", "Sure?", async () => {
      try { await api("/api/tailor/discard", { id: r.id }); closeModal(); toast("Discarded. The fill uses your normal resume.", "ok", 2500); }
      catch (e) { toast(e.message, "bad"); }
    }),
    h("button", { class: "btn small ghost", type: "button", onclick: () => tailorStart(a) }, "Start over"),
    r.built && h("button", { class: "btn small ghost", type: "button",
      onclick: async () => { try { await api("/api/tailor/open", { id: r.id }); } catch (e) { toast(e.message, "bad"); } } }, "Open PDF"),
    h("span", { class: "spacer" }), rebuild, !approved && scopeSel, approve,
    approved && a.url && h("button", { class: "btn primary", type: "button", onclick: () => { closeModal(); fillNow(a.url, appName(a)); } }, "Fill now"),
  ].filter(Boolean);
  const body = h("div", { class: "tailor" }, status, problems,
    h("div", { class: "tailor-cols" },
      h("div", { class: "tailor-edit" }, field("Graduation date", grad, true), ...rows, texBox),
      h("div", { class: "tailor-view" }, preview)));
  openModal(`Tailor resume: ${appName(a)}`, body, foot, true);
}

boot();   // last, so every top-level const above is ready

/* optical centering: text in flex buttons/pills is wrapped in <span class="ot"> so style.css can
   center it on the cap height + baseline (CSS text-box can't trim a bare text node inside a flex box). Watches the
   page, so buttons app.js builds or relabels later get the same. Skips the ~/apply run-log terminal buttons. */
(() => {
  const SKIP = "#blocks > .block:not(.intro) .block-out .btn, .tab, .cal-nav, textarea, input, select, pre, code";
  // all reads first, then all writes: reading a style after each wrap made the browser redo the page's style once per
  // button (a second or more when ~/jobs redraws its results), reading them together costs one pass
  const bareText = (el) => [...el.childNodes].filter((n) => n.nodeType === 3 && n.nodeValue.trim());
  const collect = (root, into) => {
    if (!(root instanceof Element)) return;
    for (const el of [root, ...root.querySelectorAll("button, .btn")]) {
      if (el.matches("button, .btn") && el instanceof HTMLElement && !el.matches(SKIP) && bareText(el).length) into.add(el);
    }
  };
  const wrapAll = (els) => {
    const flex = [...els].filter((el) => /flex|grid/.test(getComputedStyle(el).display));
    for (const el of flex) {
      for (const n of bareText(el)) { const s = document.createElement("span"); s.className = "ot"; n.replaceWith(s); s.append(n); }
    }
  };
  const scan = (root) => { const els = new Set(); collect(root, els); wrapAll(els); };
  let queued = new Set(), timer = 0;
  const flush = () => {
    timer = 0; const q = queued; queued = new Set();
    const els = new Set();
    for (const el of q) if (el.isConnected) collect(el, els);
    wrapAll(els);
  };
  new MutationObserver((muts) => {
    for (const m of muts) {
      const t = m.type === "characterData" ? m.target.parentElement : m.target;
      if (t && t.closest) queued.add(t.closest("button, .btn") || t);
    }
    if (!timer) timer = requestAnimationFrame(flush);
  }).observe(document.body, { childList: true, subtree: true, characterData: true });
  scan(document.body);
})();
