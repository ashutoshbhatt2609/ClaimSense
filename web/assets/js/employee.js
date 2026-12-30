import { mountClaims } from "./claims.js";
import { api, ava, boot, changePassword, clear, dateTime, diffText, h, limitText, loader, longDate, logo, modal, nightButton, signOut, svg, toast, when, $ } from "./core.js";
import { askHr, countPill, mountAnnouncements, mountCommunity, watchSummary } from "./community.js";
import { mountLeave } from "./leave.js";
import { mountNewsletter } from "./newsletter.js";
import { mountPerformance } from "./performance.js";
import { mountTasks } from "./projects.js";

const state = { user: null, conv: null, home: null, busy: false, view: null, community: null, summary: null };
const VIEWS = [["assistant", "Assistant", "bot"], ["claims", "Claims", "doc"], ["leave", "Leave", "calendar"], ["tasks", "Tasks", "check"], ["news", "Announcements", "megaphone"], ["community", "Community", "hash"], ["newsletter", "Newsletter", "newspaper"]];
const log = $("#log"), input = $("#q");

const closePanels = () => document.querySelectorAll(".shell, .workspace").forEach((w) => w.classList.remove("show-convs", "show-panel"));

function setupChrome() {
  $("#brand").append(logo());
  $("#today").append(longDate());
  $("#new-chat").append(svg("plus"), "New conversation");
  $("#send").append(svg("send"));
  $("#toggle-convs").append(svg("history"));
  $("#toggle-panel").prepend(svg("wallet"));
  $("#admin-link").prepend(svg("settings"));
  $("#night").replaceWith(nightButton());
  // The chats stay on the left of every section but Community; where there is no room for them, this button opens them.
  const ws = $("#workspace"), shell = $("#shell");
  $("#toggle-convs").onclick = (e) => { e.stopPropagation(); const open = shell.classList.contains("show-convs"); closePanels(); shell.classList.toggle("show-convs", !open); };
  $("#toggle-panel").onclick = (e) => { e.stopPropagation(); const open = ws.classList.contains("show-panel"); closePanels(); ws.classList.toggle("show-panel", !open); };
  const views = $("#views");
  for (const [id, label, icon] of VIEWS) {
    views.append(h("button", { type: "button", "data-view": id, "aria-label": label, title: label, onclick: () => go(id) },
      svg(icon), h("span", { class: "lbl" }, label), h("span", { class: "n" })));
  }
  // slide-out panels on small screens close on Esc or a tap outside them
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closePanels(); pop.classList.add("hidden"); } });
  document.addEventListener("click", (e) => { if (!e.target.closest(".convs, .panel, .overlay")) closePanels(); });
  if (state.user.role === "admin") $("#admin-link").classList.remove("hidden");
  const u = state.user;
  const pop = h("div", { class: "menu-pop hidden" },
    h("div", { class: "head" }, h("b", {}, u.name), h("div", { class: "small muted" }, u.email)),
    u.has_password ? h("button", { onclick: () => { pop.classList.add("hidden"); changePassword(); } }, svg("key"), "Change password")
      : h("div", { class: "small muted", style: { padding: "8px 12px" } }, "You sign in with Google"),
    h("button", { onclick: () => { pop.classList.add("hidden"); myData(); } }, svg("shield"), "Your data"),
    h("button", { onclick: signOut }, svg("logout"), "Sign out"));
  const btn = h("button", { class: "btn", "aria-haspopup": "menu", "aria-label": `Account: ${u.name}`, onclick: (e) => { e.stopPropagation(); pop.classList.toggle("hidden"); } },
    ava(u.name, "sm"), h("span", {}, u.name.split(" ")[0]), svg("updown"));
  document.addEventListener("click", () => pop.classList.add("hidden"));
  $("#menu").append(btn, pop);
}

// ---------------------------------------------------------------- your data (DPDP Act: access and erasure)
async function myData() {
  let days = 0;
  try { days = (await api.get("/api/me/privacy")).retention_days; } catch { /* shown without the retention line */ }
  const download = async () => {
    const data = await api.get("/api/me/export");
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    const a = h("a", { href: url, download: `claimsense-my-data-${new Date().toISOString().slice(0, 10)}.json` });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Your data was downloaded", "ok");
    return false;                                     // keep the dialog open
  };
  const erase = async () => {
    const sure = await modal({ title: "Delete all your chats?", body: h("p", {},
      "Every conversation with the assistant is deleted for good, and your name is removed from the cost records. ",
      "This cannot be undone. Your account and community posts stay."),
      actions: [{ label: "Cancel", value: false }, { label: "Delete all my chats", kind: "danger solid", value: true }] });
    if (!sure) return false;
    const r = await api.del("/api/me/history");
    newConversation();
    loadConversations();
    toast(`Deleted ${r.conversations_deleted} conversation${r.conversations_deleted === 1 ? "" : "s"}`, "ok");
    return true;
  };
  await modal({ title: "Your data", body: h("div", { class: "stack" },
    h("p", {}, "Phone, PAN, Aadhaar, bank, card and ID numbers, addresses and people's names are removed from your messages before they are stored or sent to the AI model. The model never learns who is asking."),
    h("p", {}, days > 0 ? `Chats are deleted automatically after ${days} days without activity.` : "Your chats are kept until you delete them."),
    h("p", { class: "small muted" }, "You can download everything ClaimSense holds about you, or delete all your chats now.")),
    actions: [{ label: "Delete all my chats", kind: "danger", onClick: erase },
              { label: "Download my data", kind: "primary", onClick: download }] });
}

// ---------------------------------------------------------------- conversations
async function loadConversations() {
  const list = clear($("#conv-list"));
  const convs = await api.get("/api/conversations");
  if (!convs.length) { list.append(h("p", { class: "small muted", style: { padding: "8px 10px" } }, "Your conversations will appear here.")); return; }
  list.append(h("h3", { style: { padding: "6px 10px" } }, "Recent"));
  for (const c of convs) {
    list.append(h("div", { class: `conv ${c.id === state.conv ? "active" : ""}`, role: "button", tabindex: "0", title: c.title,
      onclick: () => openChat(c.id), onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) openChat(c.id); } },
      h("span", { class: "t" }, c.title), h("span", { class: "small muted" }, when(c.updated_at)),
      h("button", { class: "x", "aria-label": "Delete conversation", onclick: (e) => { e.stopPropagation(); deleteConversation(c.id); } }, svg("trash"))));
  }
}

// The list is on every page, so a chat picked there first brings back the assistant.
function openChat(id) {
  closePanels();
  if (state.view !== "assistant") go("assistant");
  return id ? openConversation(id) : newConversation();
}

async function openConversation(id) {
  state.conv = id;
  const conv = await api.get(`/api/conversations/${id}`);
  clear(log);
  let question = "";
  for (const m of conv.messages) {
    if (m.role === "user") { addUser(m.content, m.redacted); question = m.content; }
    else addBot({ answer: m.content, type: m.type, citations: m.citations, policy_excerpt: m.policy_excerpt, message_id: m.id, feedback: m.feedback, question });
  }
  loadConversations();
  input.focus();
}

async function deleteConversation(id) {
  await api.del(`/api/conversations/${id}`);
  if (state.conv === id) newConversation();
  loadConversations();
  toast("Conversation deleted");
}

function newConversation() {
  state.conv = null;
  renderWelcome();
  loadConversations();
  input.focus();
}

// ---------------------------------------------------------------- messages
function renderWelcome() {
  clear(log);
  const first = state.user.name.split(" ")[0];
  log.append(h("div", { class: "welcome" },
    h("h1", {}, `Hi ${first}, what would you like to know?`),
    h("p", {}, "Ask about reimbursement limits, what you can claim, documents you need or how the claim process works. Answers are tailored to your grade and city."),
    h("div", { class: "chips", style: { justifyContent: "center" } },
      (state.home?.suggestions || []).map((s) => h("button", { class: "chip", onclick: () => send(s) }, s)))));
}

function addUser(text, redacted = []) {
  log.querySelector(".welcome")?.remove();
  const m = h("div", { class: "msg me" }, h("div", { class: "bubble" }, text));
  if (redacted?.length) m.append(h("div", { class: "meta" }, `Removed before processing: ${[...new Set(redacted)].join(", ")}`));
  log.append(m);
  log.scrollTop = log.scrollHeight;
  return m;
}

// "Ask HR": send the question and the assistant's reply to the employee's private HR desk thread.
function askHrButton(r) {
  return h("button", { class: "cite ask-hr", title: "Send this question to the HR team", onclick: async (e) => {
    const btn = e.currentTarget;
    const res = await askHr({ messageId: r.message_id, question: r.question });
    if (!res) return;
    btn.disabled = true;
    clear(btn).append(svg("check"), "Sent to HR");
    toast("Sent to HR. Their reply will appear under Community, in your HR desk.", "ok");
    state.summary?.refresh();
  } }, svg("lifebuoy"), "Ask HR");
}

function addBot(r, { typeOut = false } = {}) {
  const meta = h("div", { class: "meta" });
  if (r.policy_excerpt) meta.append(h("span", { class: "small muted" }, "From the policy text"));
  for (const c of r.citations || []) {
    meta.append(h("button", { class: "cite", title: `${c.title}${c.document ? " · " + c.document : ""}`, onclick: () => showClause(c.id) },
      svg("quote"), `${c.id} · ${c.title}`));
  }
  if (r.message_id && r.type === "answer") {
    const fb = h("span", { class: "fb" });
    const mk = (val, icon, label) => h("button", { class: r.feedback === (val ? 1 : -1) ? "on" : "", "aria-label": label, title: label,
      onclick: async (e) => {
        const button = e.currentTarget;
        await api.post(`/api/messages/${r.message_id}/feedback`, { helpful: val });
        fb.querySelectorAll("button").forEach((b) => b.classList.remove("on"));
        button.classList.add("on");
        toast("Thanks for the feedback");
        if (!val && !meta.querySelector(".ask-hr")) meta.append(askHrButton(r));   // not helpful: offer a human
      } }, svg(icon));
    fb.append(mk(true, "up", "Helpful"), mk(false, "thumbdown", "Not helpful"));
    meta.append(fb);
  }
  if (r.message_id && (r.policy_excerpt || r.feedback === -1 || r.type === "refuse" || r.type === "fallback")) meta.append(askHrButton(r));
  const bubble = h("div", { class: "bubble" }, typeOut ? "" : r.answer);
  const limit = r.limit_reached && r.policy_excerpt ? h("p", { class: "small muted" },
    `${r.limit_reached === "company" ? "Your company has" : "You have"} used today's AI limit, so this is the policy text itself. The limit starts again at midnight.`) : null;
  log.append(h("div", { class: `msg bot ${r.type || "answer"}` }, bubble, meta, limit));
  log.scrollTop = log.scrollHeight;
  if (typeOut) typeInto(bubble, r.answer, meta);
}

// Reveal a verified answer a few words at a time. It runs on the clock, so a slow phone or a tab in the background
// still shows the whole answer within TYPE_MS; instant for reduced-motion users.
const TYPE_MS = 600;
function typeInto(el, text, meta) {
  const words = String(text || "").split(/(\s+)/);
  if (matchMedia("(prefers-reduced-motion: reduce)").matches || document.hidden || words.length < 6) { el.textContent = text; return; }
  meta.style.visibility = "hidden";
  const start = performance.now();
  const tick = () => {
    const i = Math.min(words.length, Math.ceil(words.length * (performance.now() - start + 25) / TYPE_MS));
    el.textContent = words.slice(0, i).join("");
    log.scrollTop = log.scrollHeight;
    if (i < words.length) setTimeout(tick, 25);
    else meta.style.visibility = "";
  };
  tick();
}

const STAGES = { received: "Reading your question…", searching: "Searching the policies…",
                 writing: "Writing the answer…", checking: "Checking every number against the policy…" };

// Ask over server-sent events: progress while it works, then the verified answer. Returns null if streaming is
// not available (old browser, a proxy that buffers), so the caller can use the plain endpoint instead.
async function askStreaming(q, onStage, onClause) {
  if (!window.ReadableStream || !window.TextDecoder) return null;
  let res;
  try { res = await api.post("/api/chat/stream", { message: q, conversation_id: state.conv }, { raw: true }); }
  catch { return null; }
  if (!res.ok) {
    const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
    if (res.status === 401) { location.href = "/login?next=/app"; }
    throw new Error((data && data.detail) || `Request failed (${res.status})`);
  }
  if (!res.headers.get("content-type")?.includes("text/event-stream")) return null;
  const reader = res.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let cut;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut); buf = buf.slice(cut + 2);
      const ev = /^event: (.+)$/m.exec(block)?.[1], data = /^data: (.*)$/m.exec(block)?.[1];
      if (!ev || data === undefined) continue;          // keep-alive comments
      const d = JSON.parse(data);
      if (ev === "stage") onStage(d);
      else if (ev === "clause") onClause(d);
      else if (ev === "answer") return d;
      else if (ev === "error") throw new Error(d.detail);
    }
  }
  throw new Error("The connection closed before the answer arrived. Please try again.");
}

async function showClause(id) {
  let c;
  try { c = await api.get(`/api/clauses/${encodeURIComponent(id)}`); } catch (e) { return toast(e.message, "bad"); }
  modal({ title: `${c.id} · ${c.title}`, wide: true, body: [
    h("div", { class: "row wrap" }, h("span", { class: "badge brand" }, c.document || c.policy),
      h("span", { class: "badge" }, `Grades ${c.grades}`), h("span", { class: "badge" }, c.tiers.join(", ")),
      c.effective_from ? h("span", { class: "badge info" }, `Effective ${c.effective_from}`) : null,
      c.supersedes?.length ? h("span", { class: "badge warn" }, `Replaces ${c.supersedes.join(", ")}`) : null),
    c.updated ? h("p", { class: "small muted" }, `${c.updated.kind === "new" ? "Added" : "Changed"} on ${dateTime(c.updated.on)}.${c.updated.what.length ? ` What changed: ${c.updated.what.join(", ").toLowerCase()}.` : ""}`) : null,
    c.updated?.diff.length ? diffText(c.updated.diff) : h("p", { style: { lineHeight: "1.65" } }, c.body)],
    actions: [{ label: "Close", value: true }] });
}

async function send(text) {
  const q = (text ?? input.value).trim();
  if (!q || state.busy) return;
  state.busy = true;
  $("#send").disabled = true;
  input.value = ""; autosize();
  const mine = addUser(q);
  const stage = h("span", { class: "stage", "aria-live": "polite" });
  const typing = h("div", { class: "msg bot" }, h("div", { class: "bubble typing", "aria-label": "Assistant is working" }, h("i"), h("i"), h("i"), stage));
  log.append(typing);
  log.scrollTop = log.scrollHeight;
  try {
    let streamed = true;
    let r = await askStreaming(q, (d) => { if (STAGES[d.stage]) stage.textContent = STAGES[d.stage]; }, (c) => {
      typing.prepend(h("div", { class: "bubble found" }, h("span", { class: "small muted" }, "Found in the policy. Your answer is being written."),
        h("b", {}, `${c.id} · ${c.title}`), h("p", {}, c.text)));
      log.scrollTop = log.scrollHeight;
    });
    if (!r) { streamed = false; r = await api.post("/api/chat", { message: q, conversation_id: state.conv }); }
    typing.remove();
    if (r.redacted?.length) {                // show exactly what was processed and stored
      mine.querySelector(".bubble").textContent = r.question;
      mine.append(h("div", { class: "meta" }, `Removed before processing: ${[...new Set(r.redacted)].join(", ")}`));
    }
    const isNew = !state.conv;
    state.conv = r.conversation_id;
    addBot(r, { typeOut: streamed });
    if (isNew) loadConversations();
  } catch (e) {
    typing.remove();
    addBot({ answer: e.message, type: "fallback" });
  } finally {
    state.busy = false;
    $("#send").disabled = false;
    input.focus();
  }
}

function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; }

// ---------------------------------------------------------------- profile + entitlements
async function renderPanel() {
  const panel = clear($("#panel"));
  const u = state.user;
  panel.append(h("div", { class: "card stack", style: { gap: "10px" } },
    h("div", { class: "profile-top" }, ava(u.name, "lg"), h("div", { style: { flex: 1, minWidth: 0 } }, h("b", {}, u.name), h("span", {}, u.department || "Employee")),
      h("span", { class: "badge plain" }, "Managed by HR")),
    h("div", { class: "profile-card" },
      h("div", {}, h("span", {}, "Grade"), h("b", {}, u.grade || "Not set")),
      h("div", {}, h("span", {}, "City"), h("b", {}, u.city || "Not set")),
      h("div", {}, h("span", {}, "City tier"), h("b", {}, u.tier || "–")),
      h("div", {}, h("span", {}, "Employee code"), h("b", {}, u.employee_code || "–"))),
    !u.grade || !u.city ? h("div", { class: "alert warn" }, "Your grade or city is missing, so the assistant may ask for it. Ask HR to update your record.") : null));
  const ent = await api.get("/api/entitlements");
  const results = h("div", { class: "stack", "aria-live": "polite" });
  if (u.grade && ent.destinations?.length) {
    const select = h("select", { class: "input", id: "trip-destination" },
      h("option", { value: "" }, u.city ? `My profile · ${u.city}` : "My profile"),
      ent.destinations.map(city => h("option", { value: city }, city)));
    let revision = 0;
    select.addEventListener("change", async () => {
      const current = ++revision;
      clear(results).append(h("p", { class: "small muted" }, "Loading limits…"));
      try {
        const path = select.value ? `/api/entitlements?destination=${encodeURIComponent(select.value)}` : "/api/entitlements";
        const data = await api.get(path);
        if (current === revision) renderLimits(results, data, Boolean(select.value));
      } catch (e) {
        if (current === revision) clear(results).append(h("p", { class: "alert warn" }, e.message));
      }
    });
    panel.append(h("div", { class: "card field" }, h("label", { for: "trip-destination" }, "Preview limits by destination"), select));
  }
  panel.append(results);
  renderLimits(results, ent, false);
}

function renderLimits(results, ent, preview) {
  const box = h("div", { class: "card stack limits-card", style: { gap: "10px" } },
    h("div", { class: "row" }, h("h3", {}, preview ? `Limits in ${ent.city}` : "Your entitlements"), h("span", { class: "spacer" }),
      h("span", { class: "badge accent plain" }, `${ent.groups.reduce((n, g) => n + g.items.filter((i) => i.eligible).length, 0)} limits`)),
    h("p", { class: "small muted" }, preview ? `Grade ${ent.grade} · ${ent.tier}. Select a limit to see the policy clause.` : "Limits that apply to you, read from the published policies. Select one to see the clause."));
  const updates = preview ? [] : state.home?.updates || [];
  // The new wording on top, the old one crossed out under it. A clause with no old wording says why it is here.
  const updateRow = (u) => h("button", { class: "upd-row", onclick: () => showClause(u.id) },
    h("span", { class: "upd-h" }, h("b", {}, u.title), h("span", { class: "mono muted" }, u.id)),
    u.now ? h("span", {}, u.now) : null, u.old ? h("del", {}, u.old) : null,
    u.now || u.old ? null : h("span", { class: "muted" }, u.kind === "new" ? "Added to the policy" : "Its grades, cities or dates changed"));
  if (updates.length) box.append(h("div", { class: "upd-box" }, h("b", {}, "Policy updates"), updates.slice(0, 5).map(updateRow),
    updates.length > 5 ? h("details", {}, h("summary", { class: "small" }, `Show all ${updates.length}`), updates.slice(5).map(updateRow)) : null));
  if (!ent.groups.length) box.append(h("div", { class: "empty" }, "No limits found for your profile yet."));
  for (const g of ent.groups) {
    box.append(h("div", { class: "ent-group" }, h("div", {}, g.label),
      g.items.map((it) => h("div", { class: `ent-item ${it.eligible ? "" : "no"} ${it.updated ? "updated" : ""}`, role: "button", tabindex: "0", style: { cursor: "pointer" },
        title: it.text, onclick: () => showClause(it.clause), onkeydown: (e) => { if (e.key === "Enter") showClause(it.clause); } },
        h("span", { class: "amt" }, limitText(it)),
        h("span", { class: "what" }, it.eligible ? [it.title, it.tier ? ` · ${it.tier}` : ""].join("") : "Not available at your grade"),
        h("span", { class: "mono muted" }, it.clause)))));
  }
  clear(results).append(box);
}

// ---------------------------------------------------------------- sections: assistant, announcements, community
const viewFromHash = () => ({ "#claims": "claims", "#leave": "leave", "#tasks": "tasks", "#performance": "tasks", "#news": "news", "#community": "community", "#newsletter": "newsletter" })[location.hash] || "assistant";

function go(id) {
  if (id === "assistant") {
    if (location.hash) history.pushState(null, "", location.pathname);
    showView("assistant");
  } else if (location.hash !== `#${id}`) location.hash = id;
  else showView(id, true);
}

async function showView(id, force = false) {
  if (state.view === id && !force) return;
  state.view = id;
  document.querySelectorAll("#views button").forEach((b) => {
    b.classList.toggle("on", b.dataset.view === id);
    b.setAttribute("aria-current", b.dataset.view === id ? "page" : "false");
  });
  $("#workspace").classList.toggle("hidden", id !== "assistant");
  $("#view-claims").classList.toggle("hidden", id !== "claims");
  $("#view-leave").classList.toggle("hidden", id !== "leave");
  $("#view-tasks").classList.toggle("hidden", id !== "tasks");
  $("#view-performance").classList.toggle("hidden", id !== "performance");
  $("#view-news").classList.toggle("hidden", id !== "news");
  $("#view-community").classList.toggle("hidden", id !== "community");
  $("#view-newsletter").classList.toggle("hidden", id !== "newsletter");
  $("#toggle-panel").classList.toggle("hidden", id !== "assistant");
  $("#shell").classList.toggle("no-chats", id === "community");      // Community has a list of its own
  $("#toggle-convs").classList.toggle("hidden", id === "community");
  closePanels();
  const refresh = () => state.summary?.refresh();
  if (id === "claims") {
    // Mounted once, so a half-filled claim survives a look at another tab; coming back only reloads the list.
    if (state.claims) state.claims.refresh();
    else state.claims = await mountClaims($("#view-claims"), state.user, true);
  } else if (id === "leave") {
    const box = $("#view-leave");
    try { await mountLeave(box); }
    catch (e) { clear(box).append(h("div", { class: "alert bad", role: "alert" }, e.message)); }
  } else if (id === "tasks") {
    const box = $("#view-tasks");
    try { await mountTasks(box); }
    catch (e) { clear(box).append(h("div", { class: "alert bad", role: "alert" }, e.message)); }
  } else if (id === "performance") {
    const box = $("#view-performance");
    try { await mountPerformance(box); }
    catch (e) { clear(box).append(h("div", { class: "alert bad", role: "alert" }, e.message)); }
  } else if (id === "news") {
    const box = clear($("#view-news"));
    box.append(loader());
    try { await mountAnnouncements(box, { onChange: refresh }); }
    catch (e) { clear(box).append(h("div", { class: "alert bad", role: "alert" }, e.message)); }
  } else if (id === "community") {
    state.community ??= mountCommunity($("#view-community"), { user: state.user, admin: state.user.role === "admin", phoneToggle: true, onChange: refresh });
  } else if (id === "newsletter") {
    const box = clear($("#view-newsletter"));
    try { await mountNewsletter(box); }
    catch (e) { clear(box).append(h("div", { class: "alert bad", role: "alert" }, e.message)); }
  } else {
    input.focus();
  }
}

function setCounts(s) {
  const n = { news: s.announcements, community: s.channels + s.helpdesk };
  for (const [id, label] of VIEWS) {
    const b = document.querySelector(`#views button[data-view="${id}"]`);
    clear(b.querySelector(".n")).append(countPill(n[id]) || "");
    b.setAttribute("aria-label", n[id] ? `${label}, ${n[id]} new` : label);
  }
}

// ---------------------------------------------------------------- start
(async () => {
  state.user = await boot();
  setupChrome();
  state.home = await api.get("/api/home");
  renderWelcome();
  loadConversations();
  renderPanel();
  $("#new-chat").onclick = () => openChat();
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); send(); });
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
  state.summary = watchSummary(setCounts);
  window.addEventListener("hashchange", () => showView(viewFromHash()));
  window.addEventListener("popstate", () => showView(viewFromHash()));
  showView(viewFromHash());
})();
