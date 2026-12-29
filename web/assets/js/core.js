// Shared helpers for every ClaimSense page: API client (cookie session + CSRF), DOM builder, formatting, dialogs.

let csrf = "";
export const setCsrf = (t) => { csrf = t || ""; };

export class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; }
}

async function request(method, url, body, { raw = false, quiet401 = false } = {}) {
  const opts = { method, headers: {}, credentials: "same-origin" };
  if (method !== "GET") opts.headers["X-CSRF-Token"] = csrf;
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(url, opts); } catch { throw new ApiError(0, "Cannot reach the server. Check your connection."); }
  if (raw) return res;
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) {
    const detail = (data && data.detail) || `Request failed (${res.status})`;
    if (res.status === 401 && !quiet401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); }
    if (res.status === 403 && detail === "password_change_required") { changePassword(true); }
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

export const api = {
  get: (u, o) => request("GET", u, undefined, o),
  post: (u, b, o) => request("POST", u, b ?? {}, o),
  put: (u, b) => request("PUT", u, b),
  patch: (u, b) => request("PATCH", u, b),
  del: (u) => request("DELETE", u),
};

// ---------- DOM ----------
export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v;            // only ever used with static markup (icons)
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
export const $ = (sel, root = document) => root.querySelector(sel);
export const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
// Icons get a 16px default size as presentation attributes, which any CSS rule overrides.
export function svg(name) {
  const el = h("span", { html: ICONS[name] || "" }).firstChild;
  if (el) { el.setAttribute("width", "16"); el.setAttribute("height", "16"); el.setAttribute("aria-hidden", "true"); }
  return el;
}
export const tierLabel = (t) => String(t).replace(/^tier(\d+)$/, "Tier-$1");

// ---------- formatting ----------
export function inr(n, digits) {
  if (n === null || n === undefined || isNaN(n)) return "–";
  const d = digits ?? (Math.abs(n) < 1 ? 4 : Math.abs(n) < 100 ? 2 : 0);
  return "₹" + Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
}
export const pct = (x, d = 0) => (x === null || x === undefined || isNaN(x)) ? "–" : (x * 100).toFixed(d) + "%";
export const num = (x) => (x === null || x === undefined) ? "–" : Number(x).toLocaleString("en-IN");
export function when(iso) {
  if (!iso) return "–";
  const t = new Date(iso), s = (Date.now() - t.getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 86400 * 7) return `${Math.floor(s / 86400)} d ago`;
  return t.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}
export const dateTime = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "–";
const AVA = [["#f1edfe", "#6d4fe0"], ["#f2f7c4", "#5b6410"], ["#e3f1fb", "#2b6aa3"], ["#fde9e2", "#b24f2c"], ["#e5f5ec", "#257a4a"], ["#eceef1", "#3b3e45"]];
export function ava(name, size = "") {
  let n = 0; for (const ch of name || "?") n = (n * 31 + ch.charCodeAt(0)) >>> 0;
  const [bg, fg] = AVA[n % AVA.length];
  return h("span", { class: `ava ${size}`, style: { background: bg, color: fg }, "aria-hidden": "true" }, initials(name));
}
// A changed clause: the new wording first, with the new words a little bolder, and the old one crossed out under it.
export function diffText(parts) {
  const size = (kind) => parts.reduce((n, p) => n + (p.is === kind ? p.text.length : 0), 0);
  const mark = size("same") > size("added");                 // when most of it is new, bold everywhere would say nothing
  return h("div", { class: "diff" },
    h("p", {}, parts.filter((p) => p.is !== "removed").map((p) => p.is === "added" && mark ? h("ins", {}, p.text) : p.text)),
    h("p", {}, h("del", {}, parts.filter((p) => p.is !== "added").map((p) => p.text))));
}
export const longDate = (d = new Date()) => d.toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" });
export function fileSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10240 ? 1 : 0)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}
export const loader = (text = "Loading…") => h("div", { class: "loader", role: "status" }, h("span", { class: "spin" }), text);
export const initials = (name) => (name || "?").split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
export function limitText(it) {
  const unit = it.unit ? ` per ${it.unit}` : "";
  return `${inr(it.amount, it.amount % 1 ? 2 : 0)}${unit}`;
}

// ---------- night mode ----------
// The day/night button: a sun by day, a moon at night. theme.js applies the saved choice before the page is drawn; night.css holds the colours.
export function nightButton() {
  const root = document.documentElement;
  const btn = h("button", { type: "button", class: "btn ghost icon daynight", onclick: () => {
    const night = root.dataset.theme !== "night";
    if (night) root.dataset.theme = "night"; else delete root.dataset.theme;
    try { localStorage.setItem("claimsense-night", night ? "1" : "0"); } catch { /* kept until the page is closed */ }
    draw();
  } });
  const draw = () => {
    const night = root.dataset.theme === "night", label = night ? "Switch to day mode" : "Switch to night mode";
    clear(btn).append(svg(night ? "moon" : "sun"));
    btn.title = label;
    btn.setAttribute("aria-label", label);
  };
  draw();
  return btn;
}

// ---------- feedback ----------
export function toast(msg, kind = "") {
  let box = $("#toasts");
  if (!box) { box = h("div", { id: "toasts", role: "status", "aria-live": "polite" }); document.body.append(box); }
  const t = h("div", { class: `toast ${kind}` }, msg);
  box.append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 6000 : 3500);
}

// An action resolves the dialog with its `value`, or with what its `onClick` returns.
// `onClick` returning false keeps the dialog open (validation failed, or "copy" style buttons).
// Dialogs can lie on top of each other: only the last one opened gets the keys.
export const onTop = (box) => box.contains([...document.querySelectorAll('[aria-modal="true"]')].pop());

// Tab goes round inside an open dialog and never to the page behind it.
export function keepTab(e, box) {
  if (e.key !== "Tab") return;
  const all = [...box.querySelectorAll("a[href], button, input, select, textarea, summary")].filter((x) => !x.disabled && x.offsetParent);
  const [first, last] = [all[0], all[all.length - 1]];
  if (first && (!box.contains(document.activeElement) || document.activeElement === (e.shiftKey ? first : last))) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  }
}

export function modal({ title, body, actions = [], wide = false, dismiss = true }) {
  return new Promise((resolve) => {
    const formId = "mf-" + Math.random().toString(36).slice(2, 9);
    const before = document.activeElement;
    const close = (v) => { overlay.remove(); document.removeEventListener("keydown", onKey); before?.focus?.(); resolve(v); };
    const onKey = (e) => {
      if (!onTop(overlay)) return;
      if (e.key === "Escape" && dismiss) return close(null);
      keepTab(e, overlay);
    };
    const run = async (a) => {
      if (!a.onClick) { close(a.value ?? null); return; }
      const v = await a.onClick();
      if (v !== false) close(v ?? a.value ?? null);
    };
    const foot = actions.length ? h("div", { class: "modal-f" }, actions.map((a) =>
      h("button", { class: `btn ${a.kind || ""}`, type: a.submit ? "submit" : "button", form: a.submit ? formId : null,
        onclick: a.submit ? null : () => run(a) }, a.label))) : null;
    const form = h("form", { id: formId, class: "modal-b", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      const a = actions.find((x) => x.submit);
      if (!a) return;
      const btn = overlay.querySelector('button[type="submit"]');
      btn.disabled = true;
      try { await run(a); } finally { btn.disabled = false; }
    } }, body);
    const overlay = h("div", { class: "overlay", onmousedown: (e) => { if (e.target === overlay && dismiss) close(null); } },
      h("div", { class: `modal ${wide ? "wide" : ""}`, role: "dialog", "aria-modal": "true", "aria-label": title },
        h("div", { class: "modal-h" }, h("h2", {}, title),
          dismiss ? h("button", { class: "btn ghost icon", type: "button", "aria-label": "Close", onclick: () => close(null) }, svg("x")) : null),
        form, foot));
    document.body.append(overlay);
    document.addEventListener("keydown", onKey);
    setTimeout(() => (overlay.querySelector("input, textarea, select") || overlay.querySelector(".modal-f button, .modal-h button"))?.focus(), 30);
  });
}

export function confirmBox(title, text, okLabel = "Confirm", danger = false) {
  return modal({ title, body: h("p", { class: "muted" }, text),
    actions: [{ label: "Cancel", value: false }, { label: okLabel, kind: danger ? "danger solid" : "primary", value: true }] });
}

export function errorBox(el, msg) {
  clear(el);
  if (msg) el.append(h("div", { class: "alert bad", role: "alert" }, msg));
}

export function field(label, input, hint) {
  const id = input.id || ("f" + Math.random().toString(36).slice(2, 8));
  input.id = id;
  return h("div", { class: "field" }, h("label", { for: id }, label), input, hint ? h("div", { class: "hint" }, hint) : null);
}

export function switchEl(label, checked, onchange) {
  const input = h("input", { type: "checkbox", checked, onchange: (e) => onchange?.(e.target.checked) });
  return h("label", { class: "switch" }, input, h("span", { class: "track" }), h("span", {}, label));
}

export function passwordChecks(pw, email = "") {
  const local = (email.split("@")[0] || "").toLowerCase();
  return [
    ["At least 10 characters", pw.length >= 10],
    ["Letters and numbers", /[A-Za-z]/.test(pw) && /\d/.test(pw)],
    ["Not your email name", !local || !pw.toLowerCase().includes(local)],
  ];
}

let pwOpen = false;
export async function changePassword(forced = false) {
  if (pwOpen) return;
  pwOpen = true;
  const cur = h("input", { class: "input", type: "password", autocomplete: "current-password", required: true });
  const nw = h("input", { class: "input", type: "password", autocomplete: "new-password", required: true });
  const err = h("div");
  const body = [
    forced ? h("div", { class: "alert warn" }, "Please set a new password before you continue.") : null,
    field("Current password", cur), field("New password", nw, "At least 10 characters, with letters and numbers."), err];
  const p = modal({ title: "Change password", body, dismiss: !forced, actions: [
    ...(forced ? [] : [{ label: "Cancel", value: null }]),
    { label: "Update password", kind: "primary", submit: true, onClick: async () => {
      try { await api.post("/api/auth/change-password", { current_password: cur.value, new_password: nw.value }); }
      catch (e) { errorBox(err, e.message); return false; }
      toast("Password updated", "ok");
      if (forced) location.reload();
      return true;
    } }] });
  const result = await p;
  pwOpen = false;
  return result;
}

export async function signOut() {
  try { await api.post("/api/auth/logout"); } finally { location.href = "/login"; }
}

export async function boot() {
  const me = await api.get("/api/auth/me");
  setCsrf(me.csrf);
  if (me.user.must_change_password) {
    await changePassword(true);          // reloads the page once the new password is saved
    return new Promise(() => {});        // nothing else may load until then
  }
  return me.user;
}

// One CSV cell. Text that a spreadsheet would treat as a formula (=, +, -, @) is prefixed with ' so it stays text.
export function csvCell(x) {
  let v = String(x ?? "");
  if (v && "=+-@\t\r".includes(v.charAt(0))) v = "'" + v;
  return `"${v.replace(/"/g, '""')}"`;
}

export function download(filename, text, type = "text/csv") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = h("a", { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Google's "G" mark, as required by Google's sign-in branding guidelines.
export const GOOGLE_G = '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/><path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/><path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg>';

export function logo() {
  return h("span", { class: "wordmark" }, "ClaimSense");
}

// Icons: Lucide (https://lucide.dev, ISC licence), copied in as path data so nothing loads from outside.
const I = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
export const ICONS = {
  x: I('<path d="M18 6 6 18"/><path d="m6 6 12 12"/>'),
  plus: I('<path d="M5 12h14"/><path d="M12 5v14"/>'),
  send: I('<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>'),
  doc: I('<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>'),
  upload: I('<path d="M12 13v8"/><path d="M5 16.75A7 7 0 1 1 15.71 9h1.79a4.5 4.5 0 0 1 1.5 8.742"/><path d="m9 16 3-3 3 3"/>'),
  chart: I('<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>'),
  sliders: I('<path d="M10 5H3"/><path d="M12 19H3"/><path d="M14 3v4"/><path d="M16 17v4"/><path d="M21 12h-9"/><path d="M21 19h-5"/><path d="M21 5h-7"/><path d="M8 10v4"/><path d="M8 12H3"/>'),
  users: I('<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><path d="M16 3.128a4 4 0 0 1 0 7.744"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><circle cx="9" cy="7" r="4"/>'),
  chat: I('<path d="M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z"/><path d="M7 11h10"/><path d="M7 15h6"/><path d="M7 7h8"/>'),
  bolt: I('<path d="M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z"/>'),
  shield: I('<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>'),
  list: I('<path d="M15 12h-5"/><path d="M15 8h-5"/><path d="M19 17V5a2 2 0 0 0-2-2H4"/><path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"/>'),
  logout: I('<path d="m16 17 5-5-5-5"/><path d="M21 12H9"/><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>'),
  key: I('<path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r=".5" fill="currentColor"/>'),
  trash: I('<path d="M10 11v6"/><path d="M14 11v6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'),
  down: I('<path d="M12 15V3"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/>'),
  refresh: I('<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>'),
  check: I('<path d="M20 6 9 17l-5-5"/>'),
  up: I('<path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88"/><path d="M7 10v12"/>'),
  thumbdown: I('<path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88"/><path d="M17 14V2"/>'),
  quote: I('<path d="M12 5v16"/><path d="M16 13h2"/><path d="M16 9h2"/><path d="M20.001 19A2 2 0 0 0 22 17V5a2 2 0 0 0-1.999-2L16 3.002A5 5 0 0 0 12 5a5 5 0 0 0-4-2H4a2 2 0 0 0-2 2v12a2 2 0 0 0 1.999 2H8a5 5 0 0 1 4 2 5 5 0 0 1 4-2z"/><path d="M6 13h2"/><path d="M6 9h2"/>'),
  menu: I('<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/>'),
  user: I('<circle cx="12" cy="8" r="5"/><path d="M20 21a8 8 0 0 0-16 0"/>'),
  archive: I('<rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>'),
  edit: I('<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>'),
  link: I('<path d="m11 6 1.5-1.5a5 5 0 0 1 8.415 3.51A5 5 0 0 1 19.5 11.5L18 13"/><path d="m13 18-1.5 1.5a5 5 0 0 1-8.415-3.51A5 5 0 0 1 4.5 12.5L6 11"/><path d="m9 15 6-6"/>'),
  copy: I('<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'),
  info: I('<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>'),
  wallet: I('<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>'),
  sun: I('<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>'),
  moon: I('<path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"/>'),
  search: I('<path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/>'),
  updown: I('<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>'),
  folder: I('<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'),
  folderplus: I('<path d="M12 10v6"/><path d="M9 13h6"/><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'),
  home: I('<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>'),
  monitor: I('<rect width="20" height="14" x="2" y="3" rx="2"/><line x1="8" x2="16" y1="21" y2="21"/><line x1="12" x2="12" y1="17" y2="21"/>'),
  flask: I('<path d="M14 2v6a2 2 0 0 0 .245.96l5.51 10.08A2 2 0 0 1 18 22H6a2 2 0 0 1-1.755-2.96l5.51-10.08A2 2 0 0 0 10 8V2"/><path d="M6.453 15h11.094"/><path d="M8.5 2h7"/>'),
  settings: I('<path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915"/><circle cx="12" cy="12" r="3"/>'),
  sparkles: I('<path d="M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z"/><path d="M20 2v4"/><path d="M22 4h-4"/><circle cx="4" cy="20" r="2"/>'),
  ok: I('<circle cx="12" cy="12" r="10"/><path d="m16 9-5.5 5.5L8 12"/>'),
  alert: I('<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>'),
  calendar: I('<path d="M8 2v3"/><path d="M16 2v3"/><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/>'),
  mail: I('<path d="m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7"/><rect x="2" y="4" width="20" height="16" rx="2"/>'),
  lock: I('<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>'),
  eye: I('<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>'),
  external: I('<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'),
  history: I('<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>'),
  bot: I('<path d="M12 8V4H8"/><rect width="16" height="12" x="4" y="8" rx="2"/><path d="M2 14h2"/><path d="M20 14h2"/><path d="M15 13v2"/><path d="M9 13v2"/>'),
  userplus: I('<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/>'),
  help: I('<circle cx="12" cy="12" r="10"/><path d="M9 9.5a3 2.5 0 0 1 6 0c0 2-2 2-3 3.5"/><path d="M12 17h.01"/>'),
  rupee: I('<path d="m14 20-8-8h4c5.333 0 5.333-8 0-8"/><path d="M6 4h12"/><path d="M6 8h12"/>'),
  gauge: I('<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>'),
  right: I('<path d="m9 18 6-6-6-6"/>'),
  more: I('<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>'),
  sheet: I('<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M8 13h2"/><path d="M14 13h2"/><path d="M8 17h2"/><path d="M14 17h2"/>'),
  filesearch: I('<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><circle cx="11.5" cy="14.5" r="2.5"/><path d="M13.3 16.3 15 18"/>'),
  receipt: I('<path d="M4 3a1 1 0 0 1 1-1 1.3 1.3 0 0 1 .7.2l.933.6a1.3 1.3 0 0 0 1.4 0l.934-.6a1.3 1.3 0 0 1 1.4 0l.933.6a1.3 1.3 0 0 0 1.4 0l.933-.6a1.3 1.3 0 0 1 1.4 0l.934.6a1.3 1.3 0 0 0 1.4 0l.933-.6A1.3 1.3 0 0 1 19 2a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1 1.3 1.3 0 0 1-.7-.2l-.933-.6a1.3 1.3 0 0 0-1.4 0l-.934.6a1.3 1.3 0 0 1-1.4 0l-.933-.6a1.3 1.3 0 0 0-1.4 0l-.933.6a1.3 1.3 0 0 1-1.4 0l-.934-.6a1.3 1.3 0 0 0-1.4 0l-.933.6a1.3 1.3 0 0 1-.7.2 1 1 0 0 1-1-1z"/><path d="M8 11h8"/><path d="M8 7h8"/><path d="M9 7a4 4 0 0 1 0 8H8l3 2"/>'),
  megaphone: I('<path d="M11 6a13 13 0 0 0 8.4-2.8A1 1 0 0 1 21 4v12a1 1 0 0 1-1.6.8A13 13 0 0 0 11 14H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2z"/><path d="M6 14a12 12 0 0 0 2.4 7.2 2 2 0 0 0 3.2-2.4A8 8 0 0 1 10 14"/><path d="M8 6v8"/>'),
  newspaper: I('<path d="M15 18h-5"/><path d="M18 14h-8"/><path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-4 0v-9a2 2 0 0 1 2-2h2"/><rect width="8" height="4" x="10" y="6" rx="1"/>'),
  hash: I('<line x1="4" x2="20" y1="9" y2="9"/><line x1="4" x2="20" y1="15" y2="15"/><line x1="10" x2="8" y1="3" y2="21"/><line x1="16" x2="14" y1="3" y2="21"/>'),
  pin: I('<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'),
  lifebuoy: I('<circle cx="12" cy="12" r="10"/><path d="m4.93 4.93 4.24 4.24"/><path d="m14.83 9.17 4.24-4.24"/><path d="m14.83 14.83 4.24 4.24"/><path d="m9.17 14.83-4.24 4.24"/><circle cx="12" cy="12" r="4"/>'),
};
