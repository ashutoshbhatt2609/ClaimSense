import { mountClaims, REASONS } from "./claims.js";
import {
  diffText, keepTab, onTop,
  api, boot, changePassword, clear, confirmBox, dateTime, download, errorBox, field, h, inr, limitText, logo,
  modal, nightButton, num, pct, signOut, ava, longDate, fileSize, loader, csvCell, svg, switchEl, tierLabel, toast, when, $,
} from "./core.js";
import { announcementCard, countPill, mountCommunity, watchSummary } from "./community.js";
import { mountNewsletter } from "./newsletter.js";
import { mountLeaveAdmin } from "./leave.js";
import { mountPerformanceAdmin } from "./performance.js";
import { mountProjectsAdmin } from "./projects.js";
import { mountTokenLimits } from "./tokens.js";

const S = { user: null, kb: null, timer: null, routeToken: 0, cleanup: null, summary: null };
const root = $("#page");

const ROUTES = [
  ["overview", "Overview", "home"], ["documents", "Policy documents", "doc"], ["parameters", "Policy parameters", "sliders"],
  ["employees", "Employees", "users"], ["announcements", "Announcements", "megaphone"], ["community", "Community", "hash"], ["newsletter", "Newsletter", "newspaper"],
  ["claims", "Claims", "doc"], ["leave", "Leave requests", "calendar"], ["performance", "Performance", "chart"], ["projects", "Projects", "folder"], ["reviews", "Answer reviews", "thumbdown"],
  ["console", "Test console", "flask"], ["optimisation", "Cost optimisation", "gauge"], ["audit", "Audit log", "list"],
];
const COMPONENT_LABELS = { llm: "LLM tokens", embedding: "Embeddings", vector_db: "Vector DB", rerank_cpu: "Retrieval + rerank",
  ingestion_amortised: "Ingestion (amortised)", infra_amortised: "Infra (amortised)" };
const OUTCOME = { answer: ["ok", "Answered"], clarify: ["warn", "Clarified"], refuse: ["", "Out of scope"], fallback: ["bad", "Fallback"] };
const STATUS = { ready: ["info", "Draft"], live: ["ok", "Live"], failed: ["bad", "Failed"], archived: ["", "Archived"], processing: ["warn", "Processing"] };

// ================================================================ shell
function shell() {
  $("#brand").append(logo());
  const u = S.user;
  // account switcher, after the reference's "Human Resource" card
  const pop = h("div", { class: "menu-pop hidden", role: "menu" },
    h("button", { role: "menuitem", onclick: () => { pop.classList.add("hidden"); location.href = "/app"; } }, svg("chat"), "Open employee view"),
    u.has_password ? h("button", { role: "menuitem", onclick: () => { pop.classList.add("hidden"); changePassword(); } }, svg("key"), "Change password") : null,
    h("button", { role: "menuitem", onclick: signOut }, svg("logout"), "Sign out"));
  const toggle = h("button", { "aria-haspopup": "menu", "aria-label": `Account: ${u.name}`, onclick: (e) => { e.stopPropagation(); pop.classList.toggle("hidden"); } },
    ava(u.name), h("div", { class: "who" }, h("span", {}, "HR administrator"), h("b", {}, u.name)), h("span", { class: "chev" }, svg("updown")));
  $("#side-user").append(toggle, pop);
  document.addEventListener("click", () => pop.classList.add("hidden"));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") pop.classList.add("hidden"); });

  const nav = $("#nav");
  for (const [id, label, icon] of ROUTES) nav.append(h("a", { href: `#${id}`, "data-route": id }, svg(icon), h("span", {}, label)));
  const search = h("input", { type: "search", placeholder: "Search", "aria-label": "Search sections and policy files", oninput: () => {
    const t = search.value.trim().toLowerCase();
    document.querySelectorAll("#nav a, #side-files a").forEach((a) => a.classList.toggle("hidden", !!t && !a.textContent.toLowerCase().includes(t)));
  }, onkeydown: (e) => { if (e.key === "Enter") document.querySelector("#nav a:not(.hidden), #side-files a:not(.hidden)")?.click(); } });
  $("#side-search").append(svg("search"), search);
  $("#side-foot").append(h("a", { class: "btn", href: "/app", style: { width: "100%" } }, svg("chat"), "Employee view"));
  const today = $("#topline");
  today.append(h("div", { class: "date" }, longDate()), nightButton());
  window.addEventListener("hashchange", route);
  // unread badges: new messages in channels and HR desk threads, announcements posted by other admins
  S.summary = watchSummary((s) => {
    for (const [id, n, label] of [["community", s.channels + s.helpdesk, "unread messages"], ["announcements", s.announcements, "unread"]]) {
      const link = $(`#nav a[data-route="${id}"]`);
      link?.querySelector(".pill-count")?.remove();
      if (n) link?.append(countPill(n, label));
    }
  });
  refreshRequestCount();
  setInterval(refreshRequestCount, 60000);
}

async function refreshRequestCount() {
  if (document.hidden) return;
  try {
    const [c, r, lv, pf] = await Promise.all(["/api/admin/access-requests/count", "/api/admin/reviews/count", "/api/leave/count", "/api/performance/count"].map((u) => api.get(u)));
    const link = $('#nav a[data-route="employees"]');
    link?.querySelector(".pill-count")?.remove();
    if (c.pending) link?.append(countPill(c.pending, "access requests waiting"));
    const rl = $('#nav a[data-route="reviews"]');
    rl?.querySelector(".pill-count")?.remove();
    if (r.open) rl?.append(countPill(r.open, "answers to review"));
    const ll = $('#nav a[data-route="leave"]');
    ll?.querySelector(".pill-count")?.remove();
    if (lv.pending) ll?.append(countPill(lv.pending, "leave requests waiting"));
    const pl = $('#nav a[data-route="performance"]');
    pl?.querySelector(".pill-count")?.remove();
    if (pf.waiting) pl?.append(countPill(pf.waiting, "performance items waiting"));
  } catch { /* the badge is optional */ }
}

// policy files in the sidebar, after the reference's "Materials" list
async function sideFiles() {
  let docs = [];
  try { docs = await api.get("/api/admin/documents"); } catch { return; }
  const box = clear($("#side-files"));                       // only now, so the list never blinks or shows twice
  box.append(h("div", { class: "head" }, h("span", {}, "Policy files"),
    h("a", { href: "#documents", title: "Upload policy files", "aria-label": "Upload policy files", style: { padding: "0" } }, svg("folderplus"))));
  if (!docs.length) box.append(h("p", { class: "small muted", style: { padding: "0 12px" } }, "No files yet"));
  for (const d of docs.filter((x) => x.status !== "archived")) {
    box.append(h("a", { href: "#documents", title: d.filename, onclick: (e) => { e.preventDefault(); if (location.hash !== "#documents") location.hash = "#documents"; reviewDocument(d.id, () => { if (location.hash === "#documents") route(); }); } },
      svg("folder"), h("span", {}, d.title)));
  }
}

async function route() {
  clearInterval(S.timer);
  S.cleanup?.();                     // stop the previous page's polling (Community)
  S.cleanup = null;
  const id = (location.hash || "#overview").slice(1);
  document.querySelectorAll("#nav a[data-route]").forEach((a) => a.classList.toggle("active", a.dataset.route === id));
  const activeLink = document.querySelector("#nav a.active");
  if (activeLink && matchMedia("(max-width: 900px)").matches) activeLink.scrollIntoView({ block: "nearest", inline: "center" });
  const fn = { claims: target => mountClaims(target, S.user), leave: target => mountLeaveAdmin(target, refreshRequestCount), performance: target => mountPerformanceAdmin(target, refreshRequestCount), projects: target => mountProjectsAdmin(target), overview, documents, parameters, employees, announcements: announcementsPage, community: communityPage, newsletter: (target) => { const box = h("div"); target.append(box); return mountNewsletter(box); }, reviews: reviewsPage,
    console: consolePage, optimisation, audit }[id] || overview;
  const token = (S.routeToken = (S.routeToken || 0) + 1);
  clear(root).append(loader());
  // Each page builds into its own container, swapped in when complete, so nothing shows half-built and a slow
  // page can never write into the page the person has moved on to.
  const target = document.createDocumentFragment();
  try {
    await fn(target);
  } catch (e) {
    target.append(h("div", { class: "alert bad", role: "alert" }, h("div", {}, h("b", {}, "This page could not be loaded. "), e.message)));
  }
  if (token !== S.routeToken) return;                       // the person already moved to another page
  clear(root).append(target);
  window.scrollTo({ top: 0 });
  refreshKb();
  sideFiles();
}

function header(title, lead, ...actions) {
  return h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, title), lead ? h("p", {}, lead) : null), ...actions);
}

async function refreshKb() {
  // Background refresh: if the server is briefly unreachable, keep showing the last known state.
  try { S.kb = await api.get("/api/admin/kb"); } catch { return; }
  const bar = clear($("#pubbar"));
  if (S.kb.pending && location.hash === "#documents") {
    bar.append(h("button", {class: "btn sm", onclick: publishDialog}, "Review and publish draft"));
  }

}

const CHANGE = { new: ["", "New"], changed: ["", "Changed"], removed: ["bad", "Removed"] };
// What the draft would change for employees, compared with the live version.
function changesBox(kb, list) {
  if (!kb.active) return null;
  if (!list.length) return h("p", { class: "small muted" }, "No clause is different from the live version. Only grades, cities or other parameters changed.");
  const n = (kind) => list.filter((c) => c.kind === kind).length;
  return h("div", { class: "changes" },
    h("b", {}, "What changes for employees"),
    h("p", { class: "small muted" }, [["changed", "changed"], ["new", "new"], ["removed", "removed"]].filter(([k]) => n(k)).map(([k, w]) => `${n(k)} ${w}`).join(", ") + ". The new text is on top and the old text is crossed out."),
    list.map((c) => h("details", { class: `change ${c.kind}`, open: c.kind === "changed" && n("changed") <= 5 },
      h("summary", {}, badge(...CHANGE[c.kind]), h("span", { class: "mono" }, c.id), h("span", {}, c.title)),
      c.what.length ? h("p", { class: "small muted" }, `Changed: ${c.what.join(", ").toLowerCase()}`) : null,
      c.diff.length ? diffText(c.diff) : null)));
}

async function publishDialog() {
  const [kb, changes] = await Promise.all([api.get("/api/admin/kb"), api.get("/api/admin/kb/changes")]);
  const note = h("input", { class: "input", maxlength: "255", placeholder: "For example: FY27 travel caps" });
  const err = h("div");
  let announce = false;
  const body = [
    h("dl", { class: "kv" },
      h("dt", {}, "Live version"), h("dd", {}, kb.active ? `${kb.active.version} · ${kb.active.clauses} clauses` : "None"),
      h("dt", {}, "New version"), h("dd", {}, `${kb.draft.version} · ${kb.draft.clauses} clauses from ${kb.draft.documents} documents`)),
    kb.draft.notes.length ? h("div", { class: "alert" }, h("div", {}, h("b", {}, "Parameters found"), h("ul", {}, kb.draft.notes.map((n) => h("li", {}, n))))) : null,
    changesBox(kb, changes),
    kb.draft.warnings.length ? h("div", { class: "alert warn" }, h("div", {}, h("b", {}, "Check before publishing"), h("ul", {}, kb.draft.warnings.slice(0, 12).map((n) => h("li", {}, n))))) : null,
    field("Change note (optional)", note),
    switchEl("Tell employees with an announcement (uses the change note)", false, (v) => { announce = v; }), err];
  const ok = await modal({ title: "Publish policy knowledge base", wide: true, body, actions: [
    { label: "Cancel", value: null },
    { label: "Publish to employees", kind: "primary", submit: true, onClick: async () => {
      try { return await api.post("/api/admin/kb/publish", { note: note.value }); } catch (e) { errorBox(err, e.message); return false; }
    } }] });
  if (!ok) return;
  toast(`Published version ${ok.version} (${ok.clauses} clauses)`, "ok");
  if (announce) {
    const what = note.value.trim().replace(/[.\s]+$/, "").slice(0, 140);
    try {
      await api.post("/api/community/announcements", { category: "policy", title: what ? `Policy update: ${what}` : `Policy update: version ${ok.version}`,
        body: `HR has published updated policies (version ${ok.version}).${what ? ` What changed: ${what}.` : ""}\n\nAsk the policy assistant how the changes affect your grade and city.` });
      toast("Announcement sent to employees", "ok");
    } catch (e) { toast(`Published, but the announcement could not be posted: ${e.message}`, "bad"); }
  }
  route();
}

// ================================================================ overview
async function overview(page) {
  let run = "live", days = null;
  const seg = (opts, cur, set) => h("div", { class: "seg" }, opts.map(([v, l]) =>
    h("button", { class: v === cur ? "on" : "", onclick: () => { set(v); draw(); } }, l)));
  const body = h("div", { class: "stack" });
  const tools = h("div", { class: "toolbar" });
  page.append(header("Overview", "Live cost and quality of the assistant. Every answer is priced in full: model tokens, embeddings, vector search, reranking, and a share of ingestion and infrastructure.", tools), body);

  async function draw() {
    clear(tools).append(
      seg([["live", "Employees"], ["console", "Test console"]], run, (v) => { run = v; }),
      seg([[7, "7 days"], [30, "30 days"], [null, "All time"]], days, (v) => { days = v; }));
    const st = await api.get(`/api/admin/stats?run=${run}${days ? "&days=" + days : ""}`);
    clear(body);
    if (["warning", "exhausted"].includes(st.budget.state)) body.append(h("div", { class: `alert ${st.budget.state === "exhausted" ? "bad" : "warn"}`, role: "status" }, h("div", {},
      h("b", {}, st.budget.state === "exhausted" ? "This month's AI budget is used up. " : `${pct(st.budget.used)} of this month's AI budget is used. `),
      `${inr(st.budget.spent_inr, 2)} of ${inr(st.budget.budget_inr, 2)}. `,
      st.budget.state === "exhausted" ? "Employees still get saved answers, limits and quoted clauses until next month. Ask your ClaimSense operator to raise the budget for full answers."
        : "At 100%, employees get saved answers, limits and quoted clauses only.")));
    const fbTotal = st.feedback.helpful + st.feedback.not_helpful;
    body.append(h("div", { class: "kpis" },
      kpi(inr(st.cost_per_conversation), "Cost per conversation", `${num(st.conversations)} conversations`, true),
      kpi(inr(st.variable_per_turn), "Variable cost per answer", "LLM + embeddings + search + rerank"),
      kpi(pct(st.cache_hit_rate), "Semantic cache hit rate", "answered at near-zero cost"),
      kpi(st.avg_latency_ms ? `${Math.round(st.avg_latency_ms)} ms` : "–", "Average latency", `${num(st.turns)} answers`),
      kpi(fbTotal ? pct(st.feedback.helpful / fbTotal) : "–", "Rated helpful", `${fbTotal} ratings from employees`),
      kpi(num(st.users.active_7d), "Active employees (7 days)", `${num(st.users.employees)} employee accounts`)));
    if (!st.turns) {
      body.append(h("div", { class: "card" }, h("div", { class: "empty" }, h("b", {}, "No answers yet"),
        run === "live" ? "Costs appear here as employees use the assistant." : "Try the test console to see costs here.")));
      return;
    }
    const comp = st.components, max = Math.max(...Object.values(comp), 1e-9);
    const mix = Object.entries(st.model_mix), mixMax = Math.max(...mix.map(([, n]) => n), 1);
    const answered = (st.outcomes.answer || 0) / st.turns;
    const hits = st.recent.filter((t) => t.cache_hit).length;
    body.append(h("div", { class: "cols" },
      h("div", { class: "card fill" }, h("div", { class: "card-h" }, h("h2", {}, "Daily spend"), h("span", { class: "small muted" }, `${inr(st.total_cost)} total · last 14 days`)),
        h("div", { class: "card-b" }, spendChart(st.daily.slice(-14)))),
      h("div", { class: "card dark" },
        h("div", { class: "card-h" }, h("h2", {}, "Answer quality")),
        gauge(answered, "answered from policy"),
        h("div", { class: "card-h", style: { paddingTop: "6px" } }, h("h2", {}, "Recent answers"),
          h("span", { class: "big-count", title: "Recent answers served from the semantic cache" }, hits, h("span", {}, `/${st.recent.length}`)),
          h("span", { class: "small muted", style: { flexBasis: "100%", textAlign: "right", marginTop: "-6px" } }, "from cache")),
        h("div", { class: "feed", style: { paddingBottom: "10px" } }, st.recent.slice(0, 5).map((t) => h("div", { class: "feed-row" },
          h("div", { class: "txt" }, h("b", { title: t.question }, t.question), h("span", {}, `${OUTCOME[t.outcome]?.[1] || t.outcome} · ${when(t.ts)}`)),
          h("div", { class: "amt" }, inr(t.total, 4), h("span", {}, `${Math.round(t.latency_ms)} ms`))))))));
    body.append(h("div", { class: "cols three" },
      h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Where the money goes")),
        h("div", { class: "card-b bars" }, Object.entries(comp).map(([k, v]) => bar(COMPONENT_LABELS[k] || k, v / max, inr(v / st.turns, 5), k.endsWith("amortised") ? "gold" : "")),
          h("p", { class: "small muted" }, `Per answer. Dark bars are fixed costs shared across all answers: the live knowledge base (version ${st.kb.version}, ${st.kb.clauses} clauses) cost ${inr(st.kb.ingest_cost_inr, 4)} to build.`))),
      h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Answers by model")),
        h("div", { class: "card-b bars" }, mix.map(([m, n]) => bar(m === "none" ? "no model call" : m, n / mixMax, `${n}`, m === "cache" ? "ok" : m === "none" ? "gold" : "")),
          h("p", { class: "small muted" }, `Routing sends simple lookups to ${st.models.lite} and only hard questions to ${st.models.strong}.`))),
      h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Outcomes")),
        h("div", { class: "card-b bars" }, Object.entries(st.outcomes).map(([o, n]) => bar(OUTCOME[o]?.[1] || o, n / st.turns, pct(n / st.turns), o === "answer" ? "" : "gold")),
          h("p", { class: "small muted" }, "Clarifying questions and out-of-scope refusals cost no model call.")))));
    body.append(h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Answer log"), h("span", { class: "small muted" }, "refreshes every 5 seconds")),
      h("div", { class: "table-wrap" }, h("table", { class: "table" },
        h("thead", {}, h("tr", {}, ["Question", "Outcome", "Source", "Cost", "Latency", "When"].map((x, i) => h("th", { class: i >= 3 && i < 5 ? "r" : "" }, x)))),
        h("tbody", {}, st.recent.map((t) => h("tr", {},
          h("td", { class: "clip", title: t.question }, t.question),
          h("td", {}, badge(...(OUTCOME[t.outcome] || ["", t.outcome]))),
          h("td", { class: "small muted", title: t.route_reason }, answerSource(t)),
          h("td", { class: "r mono" }, inr(t.total, 4)), h("td", { class: "r mono" }, `${Math.round(t.latency_ms)} ms`),
          h("td", { class: "small muted" }, when(t.ts)))))))));
  }
  const mine = S.routeToken;
  await draw();
  if (mine !== S.routeToken) return;
  S.timer = setInterval(() => { if (mine === S.routeToken && !document.hidden) draw().catch(() => {}); }, 5000);
}
const kpi = (v, l, d, hl) => h("div", { class: `card kpi ${hl ? "hl" : ""}` }, h("div", { class: "v" }, v), h("div", { class: "l" }, l), d ? h("div", { class: "d" }, d) : null);
function answerSource(turn) {
  if (turn.cache_hit) return "Saved answer";
  if (turn.model === "extractive") return "Quoted from policy";
  if (turn.model === "rules") return "Policy rule";
  if (turn.model === "none") return "Built-in reply";
  if ((turn.outcome || turn.type) === "fallback") return "Unconfirmed";
  const provider = /answered by (?:backup )?provider ([\w-]+)/i.exec(turn.route_reason || "")?.[1];
  return ({claude: "Answered by Claude", gemini: "Answered by Gemini", groq: "Answered by Groq", mock: "Test response",
           vertex: "Answered by Vertex AI", selfhosted: "Self-hosted model"})[provider] || "Model response";
}
const badge = (kind, text) => text === "Answered"
  ? h("span", {class: "answered-status"}, h("span", {"aria-hidden": "true"}, "✓"), " Answered")
  : h("span", { class: `badge ${kind}` }, text);
function bar(label, frac, val, kind = "") {
  return h("div", { class: "bar" }, h("span", { class: "clip", title: label }, label),
    h("div", { class: "track" }, h("div", { class: `fill ${kind}`, style: { width: `${Math.max(0.5, Math.min(1, frac) * 100)}%` } })),
    h("span", { class: "val" }, val));
}

// column chart with dotted guides and a value tip on the busiest day
function spendChart(days) {
  if (!days.length) return h("p", { class: "muted" }, "No data in the last 14 days");
  // the real last 14 calendar days, quiet days shown as zero, so the chart always reads as a timeline
  const byDate = Object.fromEntries(days.map((d) => [d.date, d]));
  const today = new Date();
  const slots = [...Array(14)].map((_, i) => {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 13 + i);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    return byDate[key] || { date: key, total: 0, turns: 0, variable: 0, empty: true };
  });
  const top = Math.max(...days.map((d) => d.total), 1e-9) * 1.15;
  const peak = days.reduce((a, d) => (d.total > a.total ? d : a), days[0]);
  const ticks = [1, .75, .5, .25, 0].map((f) => inr(top * f, top * f < 1 ? 3 : 2));
  return h("div", { class: "chart" },
    h("div", { class: "yaxis" }, ticks.map((t) => h("span", {}, t))),
    h("div", { class: "plot" },
      h("div", { class: "area" }, slots.map((d) => h("div", { class: `col ${d === peak ? "hi" : ""}`, title: `${new Date(d.date + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })}: ${inr(d.total)} over ${d.turns} answers` },
        d.empty ? null : h("div", { class: "stick", style: { height: `${Math.max(2, 100 * d.total / top)}%` } }, d === peak ? h("span", { class: "tip" }, inr(d.total, 3)) : null)))),
      h("div", { class: "xaxis" }, slots.map((d, i) => h("span", { title: new Date(d.date + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "long" }) },
        i % 2 === 1 ? String(new Date(d.date + "T00:00").getDate()) : "")))));
}
// half-ring gauge, white on slate
function gauge(frac, label) {
  const f = Math.max(0, Math.min(1, frac || 0)), r = 80, len = Math.PI * r;
  const el = h("div", { class: "gauge" });
  el.innerHTML = `<svg viewBox="0 0 200 110" aria-hidden="true"><path d="M20 100 A80 80 0 0 1 180 100" fill="none" stroke="#1f2126" stroke-width="22" stroke-linecap="butt"/>` +
    `<path d="M20 100 A80 80 0 0 1 180 100" fill="none" stroke="#f1f2f4" stroke-width="22" stroke-dasharray="${(f * len).toFixed(1)} ${len.toFixed(1)}"/></svg>`;
  el.append(h("div", { class: "v" }, pct(f)), h("div", { class: "l" }, label));
  return el;
}

// ================================================================ documents
async function documents(page) {
  const list = h("div");
  const fileInput = h("input", { type: "file", multiple: true, class: "sr-only", "aria-label": "Choose policy files", accept: ".pdf,.docx,.xlsx,.csv,.md,.markdown,.txt", onchange: (e) => upload([...e.target.files]) });
  const zone = h("div", { class: "dropzone" },
    h("div", { class: "ico" }, svg("upload")),
    h("div", { style: { flex: 1 } }, h("b", {}, "Drop HR policy files here"),
      h("p", { class: "small muted" }, "PDF, Word, Excel, CSV, Markdown or text, up to 15 MB each. ClaimSense splits each file into clauses, works out which grades and city tiers each clause applies to, and reads the limits. Nothing reaches employees until you publish.")),
    h("button", { class: "btn primary", onclick: () => fileInput.click() }, svg("upload"), "Choose files"), fileInput);
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drag"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("drag"));
  zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("drag"); upload([...e.dataTransfer.files]); });
  page.append(header("Policy documents", "Everything the assistant knows comes from these files. Upload, review what was extracted, then publish."), zone, list);

  async function upload(files) {
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    toast(`Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`);
    try {
      const r = await api.post("/api/admin/documents", fd);
      for (const x of r.results) {
        if (!x.ok) toast(`${x.filename}: ${x.error}`, "bad");
        else if (x.status === "processing") toast(`${x.filename}: uploaded, reading it now…`, "ok");
        else toast(`${x.filename}: ${x.clauses} clauses extracted`, "ok");
      }
      const first = r.results.find((x) => x.ok && x.status !== "processing");
      await draw();
      refreshKb();
      if (first) reviewDocument(first.document_id, draw);
    } catch (e) { toast(e.message, "bad"); }
    fileInput.value = "";
  }

  async function draw() {
    const [docs, kb] = await Promise.all([api.get("/api/admin/documents"), api.get("/api/admin/kb")]);
    clear(list);
    if (kb.draft.warnings.length) {
      list.append(h("div", { class: "alert warn", style: { marginBottom: "18px" } }, h("div", {},
        h("b", {}, `Please check ${kb.draft.warnings.length === 1 ? "this" : `these ${kb.draft.warnings.length}`} before employees rely on the answers`),
        h("ul", {}, kb.draft.warnings.map((w) => h("li", {}, w))))));
    }
    if (!docs.length) { list.append(h("div", { class: "card" }, h("div", { class: "empty" }, h("b", {}, "No documents yet"), "Upload your first HR policy above."))); }
    else list.append(h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", { class: "table docs" },
      h("thead", {}, h("tr", {}, ["Document", "Status", "Clauses", "Extraction", "Uploaded", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, docs.map((d) => {
        const st = d.status === "ready" && d.live ? "live" : d.status;
        return h("tr", { class: "click", onclick: () => reviewDocument(d.id, draw) },
          h("td", {}, h("div", { class: "cell-main" }, d.title), h("div", { class: "cell-sub" }, `${d.filename} · ${d.file_type.toUpperCase()} · ${fileSize(d.size_bytes)}`)),
          h("td", {}, badge(...STATUS[st]), d.status === "ready" && !d.live ? h("div", { class: "cell-sub" }, "not published yet") : null,
            d.error ? h("div", { class: "cell-sub", style: { color: "var(--bad)" } }, d.error) : null),
          h("td", { class: "num" }, d.clauses, d.held_back ? h("div", { class: "cell-sub", style: { color: "var(--warn)" } }, `${d.held_back} held back`) : null),
          h("td", {}, badge(d.method === "structured" ? "ok" : ["llm", "claude"].includes(d.method) ? "brand" : "info",
            { structured: "Stated in file", rules: "Inferred (rules)", llm: "Inferred (LLM)", claude: "Read by Claude" }[d.method] || d.method),
            d.extraction_cost_inr ? h("div", { class: "cell-sub" }, inr(d.extraction_cost_inr, 4)) : null),
          h("td", { class: "small muted" }, when(d.uploaded_at)),
          h("td", { class: "r" }, h("button", { class: "btn sm", onclick: (e) => { e.stopPropagation(); reviewDocument(d.id, draw); } }, "Review")));
      }))))));
    list.append(versionsCard(kb, draw));
    // files are read by a background worker: refresh until every upload has finished
    const reading = docs.filter((d) => d.status === "processing");
    clearTimeout(pollTimer);
    if (reading.length) pollTimer = setTimeout(() => { if (location.hash === "#documents" && list.isConnected) watch(reading); }, 2000);
  }
  let pollTimer;
  async function watch(before) {
    await draw();
    const now = await api.get("/api/admin/documents").catch(() => []);
    for (const b of before) {
      const d = now.find((x) => x.id === b.id);
      if (d && d.status === "ready") toast(`${d.title}: ${d.clauses} clauses extracted. Review them, then publish.`, "ok");
      if (d && d.status === "failed") toast(`${d.title}: ${d.error}`, "bad");
    }
    if (before.some((b) => now.find((x) => x.id === b.id)?.status !== "processing")) { refreshKb(); sideFiles(); }
  }
  await draw();
}

function versionsCard(kb, onChange) {
  const rollback = async (v) => {
    if (!await confirmBox(`Make version ${v.version} live?`, `Employees immediately get answers from the ${v.clauses} clauses published ${dateTime(v.published_at)}. Your documents and draft are not changed, so you can publish again at any time.`, "Make live")) return;
    try { await api.post(`/api/admin/kb/versions/${v.id}/activate`); toast(`Version ${v.version} is live`, "ok"); onChange(); refreshKb(); }
    catch (e) { toast(e.message, "bad"); }
  };
  return h("div", { class: "card", style: { marginTop: "18px" } },
    h("div", { class: "card-h" }, h("h2", {}, "Published versions"),
      h("span", { class: "small muted" }, `Ingestion spend so far ${inr(kb.ingestion_spend_inr, 4)}, shared across the answers each version serves`)),
    kb.versions.length ? h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Version", "Published", "Clauses", "Documents", "Ingestion cost", "Note", ""].map((x, i) => h("th", { class: i === 4 ? "r" : "" }, x)))),
      h("tbody", {}, kb.versions.map((v) => h("tr", {},
        h("td", {}, h("span", { class: "mono" }, v.version), v.active ? h("span", { style: { marginLeft: "8px" } }, badge("ok", "Live")) : null),
        h("td", { class: "small" }, dateTime(v.published_at)), h("td", { class: "num" }, v.clauses), h("td", { class: "num" }, v.documents),
        h("td", { class: "r mono" }, inr(v.ingest_cost_inr, 4)), h("td", { class: "small muted clip", title: v.note || "" }, v.note || ""),
        h("td", { class: "r" }, v.active ? null : h("button", { class: "btn sm", onclick: () => rollback(v) }, "Make live")))))))
      : h("div", { class: "empty" }, "Nothing published yet. Upload documents, review them, then publish."));
}

async function reviewDocument(id, onChange) {
  let d = await api.get(`/api/admin/documents/${id}`);
  const body = h("div", { class: "drawer-b" });
  const head = h("div", { class: "drawer-h" });
  const close = () => { overlay.remove(); document.removeEventListener("keydown", onKey); onChange?.(); refreshKb(); };
  const onKey = (e) => { if (!onTop(overlay)) return; if (e.key === "Escape") close(); else keepTab(e, overlay); };
  const overlay = h("div", { class: "overlay drawer-overlay", onmousedown: (e) => { if (e.target === overlay) close(); } },
    h("div", { class: "drawer", role: "dialog", "aria-modal": "true", "aria-label": "Review document" }, head, body));
  document.body.append(overlay);
  document.addEventListener("keydown", onKey);
  setTimeout(() => head.querySelector('[aria-label="Close"]')?.focus(), 30);

  async function act(path, method = "post", msg) {
    try { await api[method](`/api/admin/documents/${id}${path}`); if (msg) toast(msg, "ok"); }
    catch (e) { toast(e.message, "bad"); return false; }
    return true;
  }

  function draw() {
    const st = d.status === "ready" && d.live ? "live" : d.status;
    clear(head).append(
      h("div", { style: { flex: 1, minWidth: 0 } },
        h("div", { class: "row wrap" }, badge(...STATUS[st]), h("span", { class: "badge plain", title: "Clause ids in this document start with this prefix" }, `Clause prefix ${d.code}`), h("span", { class: "small muted" }, `${d.filename}`)),
        h("h2", { style: { fontSize: "19px", marginTop: "6px" } }, d.title),
        h("p", { class: "small muted", style: { marginTop: "4px" } }, `${d.clauses} clauses · uploaded ${dateTime(d.uploaded_at)} · grades ${d.grades.join(", ")} · ${d.tiers.map(tierLabel).join(", ")}`)),
      h("div", { class: "row wrap", style: { justifyContent: "flex-end" } },
        h("a", { class: "btn sm", href: `/api/admin/documents/${id}/file` }, svg("down"), "Original"),
        h("button", { class: "btn sm", onclick: rename }, svg("edit"), "Rename"),
        d.status !== "archived" ? h("button", { class: "btn sm", onclick: async () => {
          if (await confirmBox("Re-run extraction?", "The file is read again with the current parameters. Any edits you made to its clauses are lost.", "Re-run")) {
            if (await act("/reprocess", "post", "Reading the file again…")) reload();
          } } }, svg("refresh"), "Re-run") : null,
        d.status === "archived"
          ? h("button", { class: "btn sm", onclick: async () => { if (await act("/restore", "post", "Restored to the draft")) reload(); } }, "Restore")
          : h("button", { class: "btn sm", onclick: async () => {
            if (await confirmBox("Archive this document?", "Its clauses leave the knowledge base at the next publish. You can restore it later.", "Archive")) {
              if (await act("/archive", "post", "Archived. Publish to remove it from the live assistant.")) reload();
            } } }, svg("archive"), "Archive"),
        !d.live ? h("button", { class: "btn sm danger", onclick: async () => {
          if (await confirmBox("Delete this document?", "The file and its clauses are removed permanently. This cannot be undone.", "Delete", true)) {
            if (await act("", "del", "Document deleted")) close();
          } } }, svg("trash"), "Delete") : null,
        h("button", { class: "btn ghost icon", "aria-label": "Close", onclick: close }, svg("x"))));
    clear(body);
    if (d.error) body.append(h("div", { class: "alert bad" }, d.error));
    if (d.warnings.length) body.append(h("div", { class: "alert warn" }, h("div", {}, h("b", {}, "Please check"), h("ul", {}, d.warnings.map((w) => h("li", {}, w))))));
    for (const c of d.clause_list) body.append(clauseCard(c, d, async () => { await reload(); }));
  }
  async function reload() { d = await api.get(`/api/admin/documents/${id}`); draw(); refreshKb(); }
  async function rename() {
    const t = h("input", { class: "input", value: d.title, maxlength: "200" });
    const err = h("div");
    const ok = await modal({ title: "Rename document", body: [field("Title", t), err], actions: [{ label: "Cancel", value: null },
      { label: "Save", kind: "primary", submit: true, onClick: async () => { try { await api.patch(`/api/admin/documents/${id}`, { title: t.value }); return true; } catch (e) { errorBox(err, e.message); return false; } } }] });
    if (ok) reload();
  }
  draw();
}

function clauseCard(c, d, onSaved) {
  const save = async (patch, msg = "Saved") => {
    try { await api.patch(`/api/admin/clauses/${c.id}`, patch); toast(msg, "ok"); await onSaved(); }
    catch (e) { toast(e.message, "bad"); }
  };
  const toggles = (all, chosen, key, label) => {
    const set = new Set(chosen || all);
    const allOn = !chosen;
    return h("div", { class: "chips" },
      h("button", { class: `chip ${allOn ? "on" : ""}`, onclick: () => save({ [key]: [] }, `${label}: all`) }, `All ${label}`),
      all.map((g) => h("button", { class: `chip ${!allOn && set.has(g) ? "on" : ""}`, onclick: () => {
        const next = new Set(allOn ? [] : set);
        next.has(g) ? next.delete(g) : next.add(g);
        save({ [key]: [...next] }, `${label} updated`);
      } }, tierLabel(g))));
  };
  const cat = h("input", { class: "input", value: c.category, style: { maxWidth: "240px", height: "32px" },
    onchange: (e) => save({ category: e.target.value }, "Category updated") });
  const sup = h("input", { class: "input", value: c.supersedes.join(", "), placeholder: "clause ids, e.g. TRV-1.1", style: { maxWidth: "320px", height: "32px" },
    onchange: (e) => save({ supersedes: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) }, "Amendment link updated") });
  const diff = c.change?.diff.length ? c.change.diff : null;
  return h("div", { class: `clause ${c.included ? "" : "off"} ${c.change ? "changed" : ""}` },
    h("div", { class: "clause-h" }, h("span", { class: "key" }, c.key), h("span", { class: "t" }, c.title),
      c.change ? badge("", c.change.kind === "new" ? "New, not published yet" : "Changed, not published yet")
        : c.updated ? badge("", `${c.updated.kind === "new" ? "Added" : "Updated"} ${when(c.updated.on)}`) : null,
      c.edited ? badge("brand", "edited by HR") : null,
      c.effective_from ? badge("info", `effective ${c.effective_from}`) : null,
      switchEl(c.included ? "In knowledge base" : "Held back", c.included, (v) => save({ included: v }, v ? "Clause included" : "Clause held back"))),
    h("div", { class: "clause-b" },
      c.flags.length ? h("div", { class: "alert bad", style: { gridColumn: "1 / -1" } }, h("div", {}, h("b", {}, "Held back for review. "), c.flags.join("; "), ". Include it only if the text is genuine policy.")) : null,
      h("span", { class: "k" }, "Category"), cat,
      h("span", { class: "k" }, "Applies to grades"), toggles(d.grades, c.grades, "grades", "grades"),
      h("span", { class: "k" }, "City tiers"), toggles(d.tiers, c.tiers, "tiers", "tiers"),
      h("span", { class: "k" }, "Replaces"), sup,
      c.limits.length ? h("span", { class: "k" }, "Limits found") : null,
      c.limits.length ? h("div", { class: "chips" }, c.limits.map((l) => h("span", { class: "chip static" },
        `${limitText(l)}${l.tier ? " · " + tierLabel(l.tier) : ""}${l.grades.length < d.grades.length ? " · " + rangeText(l.grades) : ""}${l.kind === "threshold" ? " (threshold)" : ""}`))) : null,
      c.change?.what.length ? h("span", { class: "k" }, "What changed") : null,
      c.change?.what.length ? h("span", {}, c.change.what.join(", ")) : null,
      diff ? h("div", { class: "clause-text" }, diffText(diff)) : h("div", { class: "clause-text" }, c.body)));
}
const rangeText = (g) => g.length > 1 ? `${g[0]}–${g[g.length - 1]}` : g[0];

// ================================================================ parameters
async function parameters(page) {
  const p = await api.get("/api/admin/parameters");
  p.overrides = p.overrides || {};
  const e = p.effective;
  const src = (k) => ({ documents: badge("ok", "From documents"), manual: badge("brand", "Set by HR"), default: badge("warn", "Default") })[e.sources[k]] || null;
  const put = async (patch, msg) => {
    const o = { ...p.overrides, ...patch };
    try { await api.put("/api/admin/parameters", o); toast(msg, "ok"); route(); } catch (err) { toast(err.message, "bad"); }
  };
  page.append(header("Policy parameters", "Grades, city tiers, categories and limits are read from your documents every time they change. Override anything here; your overrides survive future uploads.",
    Object.keys(p.overrides || {}).length ? h("button", { class: "btn", onclick: async () => {
      if (await confirmBox("Reset overrides?", "Every parameter goes back to what the documents say.", "Reset")) { await api.del("/api/admin/parameters"); toast("Overrides cleared", "ok"); route(); }
    } }, "Reset overrides") : null));
  if (p.notes.length) page.append(h("div", { class: "alert" }, h("div", {}, h("b", {}, "What was found in the documents"), h("ul", {}, p.notes.map((n) => h("li", {}, n))))));

  // grades + tiers
  const gradeInput = h("input", { class: "input", "aria-label": "Grades, lowest to highest", value: e.grades.join(", "), style: { maxWidth: "360px" } });
  const defSel = h("select", { class: "input", style: { maxWidth: "200px" }, onchange: (ev) => put({ default_tier: ev.target.value }, "Default tier updated") },
    e.tiers.map((t) => h("option", { value: t, selected: t === e.default_tier }, tierLabel(t))));
  page.append(h("div", { class: "cols even" },
    h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Grade scheme"), src("grades")),
      h("div", { class: "card-b stack" },
        h("div", { class: "chips" }, e.grades.map((g) => h("span", { class: "chip static on" }, g))),
        h("p", { class: "small muted" }, "Lowest to highest. Ranges in the policies" + (e.grades.length > 2 ? ` ("${e.grades[0]} to ${e.grades[2]}")` : "") + " and employee records use these labels."),
        h("div", { class: "row" }, gradeInput, h("button", { class: "btn", onclick: () => put({ grades: gradeInput.value.split(",").map((x) => x.trim()).filter(Boolean) }, "Grade scheme updated") }, "Save")))),
    h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "City tiers"), src("tiers")),
      h("div", { class: "card-b stack" },
        h("div", { class: "chips" }, e.tiers.map((t) => h("span", { class: "chip static on" }, tierLabel(t)))),
        field("Tier for cities not listed below", defSel, "Any city the policies do not name falls into this tier.")))));

  // cities
  const cities = Object.entries(e.cities).sort((a, b) => a[1].localeCompare(b[1]) || a[0].localeCompare(b[0]));
  const newCity = h("input", { class: "input", placeholder: "City name", "aria-label": "City name", style: { maxWidth: "220px", height: "34px" } });
  const newTier = h("select", { class: "input", style: { maxWidth: "140px", height: "34px" } }, e.tiers.map((t) => h("option", { value: t }, tierLabel(t))));
  page.append(h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "City classification"), src("cities"), h("span", { class: "small muted" }, `${cities.length} cities`)),
    h("div", { class: "card-b stack" },
      h("div", { class: "chips" }, cities.map(([c, t]) => h("span", { class: "chip static" }, h("b", {}, c.replace(/\b\w/g, (m) => m.toUpperCase())), h("span", { class: "muted" }, tierLabel(t)),
        h("button", { class: "btn ghost icon chip-x", "aria-label": `Remove ${c}`, onclick: () => put({ cities: { ...(p.overrides.cities || {}), [c]: "remove" } }, `${c} removed`) }, svg("x"))))),
      h("div", { class: "row wrap" }, newCity, newTier, h("button", { class: "btn", onclick: () => {
        if (!newCity.value.trim()) return;
        put({ cities: { ...(p.overrides.cities || {}), [newCity.value.trim().toLowerCase()]: newTier.value } }, "City added");
      } }, svg("plus"), "Add city")))));

  // categories
  page.append(h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Claim categories"), h("span", { class: "small muted" }, "the assistant asks for grade or city only when the category depends on it")),
    h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Category", "Clauses", "Depends on grade", "Depends on city tier"].map((x) => h("th", {}, x)))),
      h("tbody", {}, p.categories.map((c) => h("tr", {},
        h("td", {}, h("div", { class: "cell-main" }, c.label), h("div", { class: "cell-sub mono" }, c.name)),
        h("td", { class: "num" }, c.clauses),
        h("td", {}, c.depends_grade ? badge("info", "Yes") : h("span", { class: "muted" }, "No")),
        h("td", {}, c.depends_tier ? badge("info", "Yes") : h("span", { class: "muted" }, "No")))))))));

  // limits
  const caps = p.limits.filter((l) => l.kind !== "threshold");
  page.append(h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Limits read from the documents"), h("span", { class: "small muted" }, `${caps.length} limits in the draft`)),
    h("div", { class: "card-b" }, h("p", { class: "small muted" }, "If a limit is wrong, correct the source document or the clause's grades and tiers in Policy documents.")),
    h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Category", "Clause", "Grades", "City tier", "Limit", "Source sentence"].map((x) => h("th", {}, x)))),
      h("tbody", {}, caps.map((l) => h("tr", {},
        h("td", {}, l.category_label), h("td", { class: "mono" }, l.clause),
        h("td", {}, l.grades.length === e.grades.length ? h("span", { class: "muted" }, "All") : rangeText(l.grades)),
        h("td", {}, l.tier_label || h("span", { class: "muted" }, "All")),
        h("td", { class: "mono", style: { whiteSpace: "nowrap" } }, limitText(l)),
        h("td", { class: "small muted clip", title: l.text }, l.text))))))));
}

// ================================================================ employees
async function employees(page) {
  const [users, params, requests] = await Promise.all([api.get("/api/admin/users"), api.get("/api/admin/parameters"),
    api.get("/api/admin/access-requests").catch(() => [])]);
  const grades = params.effective.grades, cities = Object.keys(params.effective.cities);
  const q = h("input", { class: "input", type: "search", placeholder: "Search name, email, code", "aria-label": "Search employees", style: { maxWidth: "280px" }, oninput: () => drawRows() });
  const fileInput = h("input", { type: "file", class: "sr-only", "aria-label": "Import employees from a CSV or Excel file", accept: ".csv,.xlsx", onchange: (e) => importFile(e.target.files[0]) });
  const tbody = h("tbody");
  page.append(header("Employees", "Each employee's grade and city decide which limits apply to them. Invite people one by one or import your HR roster.",
    h("button", { class: "btn", onclick: () => fileInput.click() }, svg("upload"), "Import CSV / Excel"), fileInput,
    h("button", { class: "btn primary", onclick: () => editUser(null) }, svg("plus"), "Add employee")));
  if (requests.length) page.append(requestsCard());
  page.append(h("div", { class: "toolbar" }, q, h("span", { class: "small muted" }, `${users.length} accounts`)));
  page.append(h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", { class: "table" },
    h("thead", {}, h("tr", {}, ["Name", "Grade", "City", "Department", "Role", "Status", "Last sign-in", ""].map((x) =>
      h("th", { class: ["Department", "Role", "Last sign-in"].includes(x) ? "hide-sm" : "" }, x)))), tbody))));
  const datalist = h("datalist", { id: "city-list" }, cities.map((c) => h("option", { value: c.replace(/\b\w/g, (m) => m.toUpperCase()) })));
  page.append(datalist);

  function drawRows() {
    const term = q.value.trim().toLowerCase();
    clear(tbody).append(...users.filter((u) => !term || [u.name, u.email, u.employee_code].some((x) => (x || "").toLowerCase().includes(term))).map((u) => h("tr", {},
      h("td", {}, h("div", { class: "who-cell" }, ava(u.name), h("div", {}, h("div", { class: "cell-main" }, u.name), h("div", { class: "cell-sub" }, [u.email, u.employee_code].filter(Boolean).join(" · "))))),
      h("td", {}, u.grade ? (u.grade_known === false ? badge("bad", `${u.grade}?`) : u.grade) : h("span", { class: "muted" }, "–")),
      h("td", {}, u.city || h("span", { class: "muted" }, "–"), u.tier ? h("div", { class: "cell-sub" }, u.tier) : null),
      h("td", { class: "hide-sm" }, u.department || h("span", { class: "muted" }, "–")),
      h("td", { class: "hide-sm" }, u.role === "admin" ? badge("dark", "HR admin") : "Employee"),
      h("td", {}, badge(...({ active: ["ok", "Active"], invited: ["warn", "Invited"], deactivated: ["", "Deactivated"] })[u.status])),
      h("td", { class: "small muted hide-sm" }, u.last_login_at ? when(u.last_login_at) : "never",
        u.google ? h("div", { class: "cell-sub", title: "Linked to a Google account" }, "Google linked") : null),
      h("td", { class: "r" }, h("div", { class: "row", style: { justifyContent: "flex-end", gap: "6px" } },
        h("button", { class: "btn sm", onclick: () => editUser(u) }, "Edit"),
        u.is_active ? h("button", { class: "btn sm", title: u.status === "invited" ? "New activation link" : "Password reset link", onclick: () => invite(u) }, svg("link"), h("span", { class: "hide-sm-txt" }, u.status === "invited" ? "Invite link" : "Reset link")) : null)))));
  }
  drawRows();

  async function invite(u) {
    try { const r = await api.post(`/api/admin/users/${u.id}/invite`); showLink(u.email, r.invite_link, r.note); }
    catch (e) { toast(e.message, "bad"); }
  }

  async function editUser(u) {
    const name = h("input", { class: "input", value: u?.name || "", required: true });
    const email = h("input", { class: "input", type: "email", value: u?.email || "", disabled: !!u });
    const grade = h("select", { class: "input" }, h("option", { value: "" }, "Not set"), grades.map((g) => h("option", { value: g, selected: u?.grade === g }, g)));
    const city = h("input", { class: "input", value: u?.city || "", list: "city-list" });
    const dept = h("input", { class: "input", value: u?.department || "" });
    const code = h("input", { class: "input", value: u?.employee_code || "" });
    const shift = h("select", { class: "input" }, [["", "Not set"], ["day", "Day shift"], ["night", "Night shift"]].map(([v, l]) => h("option", { value: v, selected: (u?.shift || "") === v }, l)));
    const role = h("select", { class: "input" }, h("option", { value: "employee", selected: u?.role !== "admin" }, "Employee"), h("option", { value: "admin", selected: u?.role === "admin" }, "HR admin"));
    const err = h("div");
    const body = [h("div", { class: "grid-2" }, field("Full name", name), field("Work email", email)),
      h("div", { class: "grid-2" }, field("Grade", grade), field("Base city", city, "Decides the city tier")),
      h("div", { class: "grid-2" }, field("Department", dept), field("Employee code", code)),
      h("div", { class: "grid-2" }, field("Shift", shift, "Used in the task report by shift"), field("Access", role)), err];
    const actions = [{ label: "Cancel", value: null }];
    if (u && u.id !== S.user.id) actions.unshift({ label: u.is_active ? "Deactivate" : "Reactivate", kind: u.is_active ? "danger" : "", onClick: async () => {
      try { await api.patch(`/api/admin/users/${u.id}`, { is_active: !u.is_active }); toast(u.is_active ? "Account deactivated and signed out" : "Account reactivated", "ok"); return true; }
      catch (e) { errorBox(err, e.message); return false; } } });
    actions.push({ label: u ? "Save" : "Create and get invite link", kind: "primary", submit: true, onClick: async () => {
      const payload = { name: name.value, grade: grade.value || null, city: city.value || null, department: dept.value || null, employee_code: code.value || null, shift: shift.value || null, role: role.value };
      try {
        if (u) { await api.patch(`/api/admin/users/${u.id}`, payload); toast("Employee updated", "ok"); return true; }
        const r = await api.post("/api/admin/users", { ...payload, email: email.value });
        return r;
      } catch (e) { errorBox(err, e.message); return false; }
    } });
    const res = await modal({ title: u ? `Edit ${u.name}` : "Add employee", body, actions, wide: true });
    if (res?.invite_link) showLink(res.user.email, res.invite_link);
    if (res) route();
  }

  function requestsCard() {
    const mine = requests.filter((r) => r.for_me).length;
    return h("div", { class: "card", style: { marginBottom: "16px" } },
      h("div", { class: "card-h" }, h("div", {}, h("h2", {}, `Access requests (${requests.length})`),
        h("p", { class: "small muted" }, "People who signed in with Google but have no account yet. Approving creates their account, already linked to that Google login.",
          mine ? ` ${mine === requests.length ? (mine === 1 ? "It names" : "All of them name") : `${mine} of them name${mine === 1 ? "s" : ""}`} you as their HR contact.` : ""))),
      h("div", { class: "table-wrap" }, h("table", { class: "table" },
        h("thead", {}, h("tr", {}, ["Person", "HR contact", "Department", "Note", "Sent", ""].map((x) =>
          h("th", { class: ["Department", "Note", "Sent"].includes(x) ? "hide-sm" : "" }, x)))),
        h("tbody", {}, requests.map((r) => h("tr", {},
          h("td", {}, h("div", { class: "who-cell" }, ava(r.name || r.email), h("div", {}, h("div", { class: "cell-main" }, r.name || "–"), h("div", { class: "cell-sub" }, r.email)))),
          h("td", {}, r.for_me ? badge("ok", "You") : (r.hr_email || "–")),
          h("td", { class: "hide-sm" }, r.department || h("span", { class: "muted" }, "–")),
          h("td", { class: "small hide-sm", style: { maxWidth: "260px", whiteSpace: "normal" } }, r.note || h("span", { class: "muted" }, "–")),
          h("td", { class: "small muted hide-sm" }, r.submitted_at ? when(r.submitted_at) : "–"),
          h("td", { class: "r" }, h("div", { class: "row", style: { justifyContent: "flex-end", gap: "6px" } },
            h("button", { class: "btn sm", onclick: () => rejectRequest(r) }, "Reject"),
            h("button", { class: "btn sm primary", onclick: () => approveRequest(r) }, "Approve")))))))));
  }

  async function approveRequest(r) {
    const name = h("input", { class: "input", value: r.name || "", required: true });
    const grade = h("select", { class: "input" }, h("option", { value: "" }, "Not set"), grades.map((g) => h("option", { value: g }, g)));
    const city = h("input", { class: "input", list: "city-list" });
    const dept = h("input", { class: "input", value: r.department || "" });
    const code = h("input", { class: "input" });
    const err = h("div");
    const body = [h("p", {}, "Give ", h("b", {}, r.email), " an employee account. Grade and city decide which limits they see."),
      r.note ? h("div", { class: "alert" }, h("div", {}, h("b", {}, "Their note: "), r.note)) : null,
      h("div", { class: "grid-2" }, field("Full name", name), field("Grade", grade)),
      h("div", { class: "grid-2" }, field("Base city", city, "Decides the city tier"), field("Department", dept)),
      field("Employee code", code), err];
    const ok = await modal({ title: "Approve access", wide: true, body, actions: [{ label: "Cancel", value: null },
      { label: "Approve and create account", kind: "primary", submit: true, onClick: async () => {
        if (!grade.value || !city.value.trim()) { errorBox(err, "Set a grade and a base city so their answers use the right limits."); return false; }
        try {
          return await api.post(`/api/admin/access-requests/${r.id}/approve`, { name: name.value, grade: grade.value,
            city: city.value, department: dept.value || null, employee_code: code.value || null });
        } catch (e) { errorBox(err, e.message); return false; }
      } }] });
    if (ok) { toast(`${ok.user.name} can now sign in with Google`, "ok"); route(); refreshRequestCount(); }
  }

  async function rejectRequest(r) {
    const note = h("textarea", { class: "input", rows: 3, maxlength: 300, placeholder: "Optional. Shown to them if they open the request page again." });
    const ok = await modal({ title: `Reject ${r.name || r.email}?`, body: [h("p", {}, "They will not get an account. They can send a new request later."), field("Reason", note)],
      actions: [{ label: "Cancel", value: null }, { label: "Reject", kind: "danger", onClick: async () => {
        try { await api.post(`/api/admin/access-requests/${r.id}/reject`, { note: note.value || null }); return true; }
        catch (e) { toast(e.message, "bad"); return false; } } }] });
    if (ok) { toast("Request rejected", "ok"); route(); refreshRequestCount(); }
  }

  async function importFile(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const r = await api.post("/api/admin/users/import", fd);
      const csv = ["email,name,activation_link", ...r.invites.map((i) => [i.email, i.name, i.invite_link].map(csvCell).join(","))].join("\n");
      await modal({ title: "Import finished", wide: true, body: [
        h("div", { class: "kpis" }, kpi(r.created, "New accounts"), kpi(r.updated, "Updated"), kpi(r.errors.length, "Rows skipped")),
        r.errors.length ? h("div", { class: "alert warn" }, h("ul", {}, r.errors.map((x) => h("li", {}, x)))) : null,
        r.invites.length ? h("div", { class: "alert" }, "Send each new employee their activation link. Links expire, and each works once. The file below is only created in your browser.") : null],
        actions: [...(r.invites.length ? [{ label: "Download activation links", onClick: () => { download("activation-links.csv", csv); return false; } }] : []), { label: "Done", kind: "primary", value: true }] });
      route();
    } catch (e) { toast(e.message, "bad"); }
    fileInput.value = "";
  }
}

function showLink(email, link, note) {
  const input = h("input", { class: "input mono", value: link, readonly: true, onfocus: (e) => e.target.select() });
  modal({ title: "Activation link", body: [
    h("p", {}, "Send this link to ", h("b", {}, email), ". It works once and expires in 72 hours. The employee sets their own password; nobody else sees it."),
    note ? h("div", { class: "alert" }, note) : null, input],
    actions: [{ label: "Copy link", kind: "primary", onClick: async () => { try { await navigator.clipboard.writeText(link); toast("Link copied", "ok"); } catch { input.select(); } return false; } },
      { label: "Done", value: true }] });
}

// ================================================================ test console
async function consolePage(page) {
  const params = await api.get("/api/admin/parameters");
  const st = await api.get("/api/admin/settings");
  const e = params.effective;
  let conv = null;
  const levers = { ...st.levers };
  const grade = h("select", { class: "input" }, h("option", { value: "" }, "Unknown"), e.grades.map((g) => h("option", { value: g }, g)));
  const city = h("input", { class: "input", placeholder: "e.g. Pune", list: "console-cities" });
  const logEl = h("div", { class: "log", style: { minHeight: "380px", maxHeight: "62vh" } });
  const EXAMPLES = ["What is my hotel limit per night?", "Can I claim a cab to a client site?",
    "What per diem do I get on outstation travel?", "Can I claim my mobile bill?", "What if I lose a receipt?"];
  const traceEmpty = () => h("div", { class: "empty" },
    h("b", {}, "No answer yet"), "Ask a question to see the route, the clauses retrieved and the full cost of the answer.");
  const logEmpty = () => h("div", { class: "welcome", style: { margin: "auto" } },
    h("h2", {}, "Try the assistant as any employee"),
    h("p", { class: "small" }, "Pick a grade and city above, or leave them empty to see the clarifying question."),
    h("div", { class: "chips", style: { justifyContent: "center" } }, EXAMPLES.map((q) => h("button", { class: "chip", onclick: () => { qi.value = q; send(); } }, q))));
  const trace = h("div", { class: "trace" }, traceEmpty());
  const qi = h("textarea", { rows: 1, maxlength: "1000", placeholder: "Ask as this employee would…", "aria-label": "Question" });
  const askBtn = h("button", { class: "btn primary icon", type: "submit", "aria-label": "Ask" }, svg("send"));
  let busy = false;
  logEl.append(logEmpty());
  const send = async () => {
    const message = qi.value.trim();
    if (!message || busy) return;
    busy = true; askBtn.disabled = true;
    qi.value = "";
    logEl.querySelector(".welcome")?.remove();
    logEl.append(h("div", { class: "msg me" }, h("div", { class: "bubble" }, message)));
    const typing = h("div", { class: "msg bot" }, h("div", { class: "bubble typing", "aria-label": "Answering" }, h("i"), h("i"), h("i")));
    logEl.append(typing);
    logEl.scrollTop = logEl.scrollHeight;
    try {
      const r = await api.post("/api/admin/console/chat", { message, conversation_id: conv, profile: { grade: grade.value || null, city: city.value || null }, levers });
      conv = r.conv_id;
      typing.remove();
      logEl.append(h("div", { class: `msg bot ${r.type}` }, h("div", { class: "bubble" }, r.answer),
        h("div", { class: "meta" }, r.citations.map((c) => h("span", { class: "cite static" }, svg("quote"), `${c.id} · ${c.title}`)))));
      drawTrace(r);
    } catch (err) { toast(err.message, "bad"); }
    finally { typing.remove(); busy = false; askBtn.disabled = false; qi.focus(); }
    logEl.scrollTop = logEl.scrollHeight;
  };
  qi.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); send(); } });

  function drawTrace(r) {
    const c = r.cost_inr, max = Math.max(...Object.entries(c).filter(([k]) => k !== "total").map(([, v]) => v), 1e-9);
    clear(trace).append(
      h("div", { class: "row wrap" }, badge(...(OUTCOME[r.type] || ["", r.type])), r.cache_hit ? badge("ok", "cache hit") : null,
        h("span", { class: "badge" }, r.model), h("span", { class: "badge" }, `${Math.round(r.latency_ms)} ms`)),
      h("dl", { class: "kv" },
        h("dt", {}, "Source"), h("dd", {title: r.route_reason}, answerSource(r)),
        h("dt", {}, "Standalone question"), h("dd", {}, r.standalone),
        h("dt", {}, "Profile used"), h("dd", {}, `${r.profile.grade || "grade unknown"} · ${r.profile.city || "city unknown"}${r.profile.tier ? " (" + r.profile.tier + ")" : ""}`),
        h("dt", {}, "Tokens"), h("dd", {}, `${num(r.tokens.prompt)} in · ${num(r.tokens.output)} out · ${r.tokens.calls} call${r.tokens.calls === 1 ? "" : "s"}`),
        h("dt", {}, "Knowledge base"), h("dd", { class: "mono" }, r.kb_version),
        r.redacted?.length ? h("dt", {}, "Masked") : null, r.redacted?.length ? h("dd", {}, r.redacted.join(", ")) : null),
      h("h3", {}, `Cost of this answer · ${inr(c.total, 5)}`),
      h("div", { class: "bars" }, Object.entries(c).filter(([k]) => k !== "total").map(([k, v]) => bar(COMPONENT_LABELS[k] || k, v / max, inr(v, 5), k.endsWith("amortised") ? "gold" : ""))),
      h("h3", {}, "Retrieved clauses"),
      r.retrieved.length ? h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("tbody", {}, r.retrieved.map((x) => h("tr", {},
        h("td", { class: "mono" }, x.id), h("td", { class: "r mono" }, x.score.toFixed(3)),
        h("td", { class: "small muted" }, x.superseded_by ? `replaced by ${x.superseded_by}` : "")))))) : h("p", { class: "small muted" }, "None (cache hit or no retrieval)"));
  }

  page.append(header("Test console", "Ask as any grade and city, switch the cost levers, and see exactly how each answer was produced and what it cost. Console traffic is tracked separately from employees.",
    h("button", { class: "btn", onclick: () => { conv = null; clear(logEl).append(logEmpty()); clear(trace).append(traceEmpty()); qi.focus(); } }, svg("plus"), "New conversation")));
  page.append(h("datalist", { id: "console-cities" }, Object.keys(e.cities).map((c) => h("option", { value: c.replace(/\b\w/g, (m) => m.toUpperCase()) }))));
  page.append(h("div", { class: "cols" },
    h("div", { class: "card" },
      h("div", { class: "console-bar" },
        h("div", { class: "row wrap", style: { gap: "12px" } }, field("Grade", grade), field("City", city)),
        h("div", { class: "lever-row" }, h("span", { class: "k" }, "Cost levers"), ["cache", "routing", "retrieval", "trimming"].map((k) =>
          switchEl(k[0].toUpperCase() + k.slice(1), levers[k], (v) => { levers[k] = v; })))),
      logEl,
      h("div", { class: "composer" }, h("form", { onsubmit: (e) => { e.preventDefault(); send(); } }, qi, askBtn))),
    h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Answer trace")), h("div", { class: "card-b" }, trace))));
}

// ================================================================ optimisation
async function optimisation(page) {
  const [st, ev] = await Promise.all([api.get("/api/admin/settings"), api.get("/api/admin/eval")]);
  const levers = { ...st.levers };
  const LEVERS = [
    ["cache", "Semantic cache", "Reuses an earlier answer for the same question, scoped to policy version, grade and city tier."],
    ["routing", "Model routing", "Sends simple lookups to the cheaper model and only comparisons, calculations or amendments to the stronger one."],
    ["retrieval", "Tuned retrieval", "Hybrid dense + keyword search, reranking, and only the top three clauses go to the model."],
    ["trimming", "Token trimming", "A compact prompt, only the relevant sentences of each clause, and a rolling summary instead of full history."],
    ["rules", "Rules answers", "Plain limit questions (\"what is my hotel limit?\") are answered from the published limits table with the policy sentence quoted. No model call."],
  ];
  const saveBtn = h("button", { class: "btn primary", onclick: async () => {
    try { await api.put("/api/admin/settings", { levers }); toast("Live cost levers saved", "ok"); } catch (e) { toast(e.message, "bad"); }
  } }, "Save levers");
  page.append(header("Cost optimisation", "Every lever was measured against a golden set of employee conversations. A lever is kept only if accuracy holds."));
  page.append(h("div", { class: "cols" },
    h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Live cost levers"), saveBtn),
      h("div", { class: "card-b stack" }, LEVERS.map(([k, label, text]) => h("div", { class: "row", style: { alignItems: "flex-start", gap: "14px" } },
        switchEl("", levers[k], (v) => { levers[k] = v; }), h("div", {}, h("b", {}, label), h("p", { class: "small muted" }, text)))))),
    h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Runtime")),
      h("div", { class: "card-b" }, h("dl", { class: "kv" }, Object.entries({
        Environment: st.runtime.environment, "LLM provider": st.runtime.llm_provider, "Cheap model": st.runtime.model_lite,
        ...(st.runtime.gemini_saver ? { "Gemini saver": st.runtime.llm_provider === "mock"
          ? "Offline policy answers" : st.runtime.llm_providers
          ? "Hosted failover, one attempt per available provider, then a policy excerpt"
          : "One Lite attempt per chat turn, then a policy excerpt" } : {}),
        "Strong model": st.runtime.model_strong, Embeddings: st.runtime.embedder, Reranker: st.runtime.reranker,
        "Vector store": st.runtime.vector_store, "Cache and sessions": st.runtime.cache, Database: st.runtime.database,
        "Infra cost / month": inr(st.costs.infra_inr_per_month, 0), "Queries / month (for amortising)": num(st.costs.queries_per_month),
        "Model failover": st.runtime.llm_providers
          ? st.runtime.llm_providers.map((p) => `${p.name} (${p.state === "open" ? "paused" : "ok"}, ${num(p.served)} served, ${num(p.failures)} failed)`).join(" → ") + " → quote the clause"
          : "none (if the model fails, answers quote the clause)",
        ...(st.runtime.quota ? { "Model quota": [st.runtime.quota.per_minute ? `${num(st.runtime.quota.per_minute)} requests a minute per model` : "calls are not paced (LLM_REQUESTS_PER_MINUTE)",
          ...Object.entries(st.runtime.quota.last_minute).map(([m, n]) => `${m}: ${num(n)} in the last minute`),
          ...Object.entries(st.runtime.quota.paused).map(([m, sec]) => `${m} over quota, paused ${num(sec)} s`)].join(" · ") } : {}),
        "Cache pre-warming": !st.runtime.prewarm.enabled ? "off (PREWARM_QUESTIONS=0)"
          : st.runtime.prewarm.running ? "running now"
          : st.runtime.prewarm.last ? `${st.runtime.prewarm.last.version}: ${num(st.runtime.prewarm.last.questions)} questions × ${num(st.runtime.prewarm.last.scopes)} grade/tier scopes, ${num(st.runtime.prewarm.last.stored)} answers stored (${num(st.runtime.prewarm.last.rules)} from rules), ${num(st.runtime.prewarm.last.llm_calls)} model calls, ${inr(st.runtime.prewarm.last.cost_inr, 2)}` + (st.runtime.prewarm.last.stopped ? ` · stopped: ${st.runtime.prewarm.last.stopped}` : "")
          : `on: top ${num(st.runtime.prewarm.questions)} questions after each publish`,
        "Monthly AI budget": st.budget.state === "off" ? `no limit (${inr(st.budget.spent_inr, 2)} spent this month)`
          : `${inr(st.budget.spent_inr, 2)} of ${inr(st.budget.budget_inr, 2)} (${pct(st.budget.used)})`,
        "Policy files": `${{ db: "in the database", disk: "on disk", s3: "S3 storage", gcs: "Google Cloud Storage" }[st.runtime.files.storage]}, ${st.runtime.files.encrypted ? "encrypted with this company's own key" : "no separate encryption key"}`,
        ...(st.runtime.rollout ? { "New model trial": `${st.runtime.rollout.mode} on ${st.runtime.rollout.percent}% of conversations: ${st.runtime.rollout.model}, ${num(st.runtime.rollout.answers)} answers, ${pct(st.runtime.rollout.grounded)} passed the grounding check${st.runtime.rollout.stopped ? " · stopped: too many failures" : ""}` } : {}),
        "Background jobs": st.runtime.jobs.mode === "inline" ? "off (JOB_MODE=inline: files are read during the upload)"
          : `${st.runtime.jobs.workers ? `${num(st.runtime.jobs.workers)} worker(s) per instance` : "separate worker service"} · ${num(st.runtime.jobs.queued)} waiting, ${num(st.runtime.jobs.running)} running, ${num(st.runtime.jobs.failed)} failed`,
      }).map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
      st.runtime.llm_provider === "mock" ? h("div", { class: "alert warn", style: { marginTop: "12px" } }, "Running on the offline mock model. Set LLM_PROVIDER=claude and ANTHROPIC_API_KEY (or LLM_PROVIDER=gemini and GEMINI_API_KEY) for real answers and real token costs.") : null))));
  mountTokenLimits(page);
  const card = h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Cost ladder from the last evaluation"),
    ev.available ? h("span", { class: "small muted" }, `LLM: ${ev.settings.llm} · embeddings: ${ev.settings.embedder}`) : null));
  if (!ev.available) card.append(h("div", { class: "empty" }, h("b", {}, "No evaluation results yet"), "Run python -m eval.run_eval on the server."));
  else {
    const base = ev.rows[0];
    card.append(h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Rung", "Accuracy", "₹ / conversation", "Variable ₹ / conv.", "Variable vs baseline", "Cache hits", "Strong model", "Quality held"].map((x, i) => h("th", { class: i ? "r" : "" }, x)))),
      h("tbody", {}, ev.rows.map((r) => h("tr", {}, h("td", { class: "cell-main" }, r.rung), h("td", { class: "r num" }, pct(r.accuracy, 1)),
        h("td", { class: "r mono" }, inr(r.cost_per_conversation, 4)), h("td", { class: "r mono" }, inr(r.variable_cost_per_conversation, 4)),
        h("td", { class: "r" }, h("div", { class: "bar", style: { gridTemplateColumns: "1fr 52px" } }, h("div", { class: "track" }, h("div", { class: "fill", style: { width: `${r.index_variable}%` } })), h("span", { class: "val" }, `${Math.round(r.index_variable)}%`))),
        h("td", { class: "r num" }, pct(r.cache_hit_rate)), h("td", { class: "r num" }, pct(r.strong_model_share)),
        h("td", { class: "r" }, r.quality_held ? badge("ok", "yes") : badge("bad", "no"))))))),
      h("div", { class: "card-b small muted" }, `Variable cost fell from ${inr(base.variable_cost_per_conversation, 4)} to ${inr(ev.rows.at(-1).variable_cost_per_conversation, 4)} per conversation while accuracy went from ${pct(base.accuracy, 1)} to ${pct(ev.rows.at(-1).accuracy, 1)}.`));
  }
  page.append(card);
}

// ================================================================ announcements
async function announcementsPage(page) {
  const data = await api.get("/api/community/announcements?include_archived=true");
  const live = data.items.filter((a) => !a.archived);
  const askAck = live.filter((a) => a.requires_ack);
  const waiting = askAck.reduce((n, a) => n + a.stats.audience - a.stats.acked, 0);
  const reach = live.reduce((n, a) => n + a.stats.audience, 0), reads = live.reduce((n, a) => n + a.stats.read, 0);
  page.append(header("Announcements", "Post an update to every employee at once, or only to some grades, city tiers or departments. Ask for an acknowledgement when people must confirm they have read it.",
    h("button", { class: "btn primary", onclick: () => composeAnnouncement(null, data.categories) }, svg("megaphone"), "New announcement")));
  page.append(h("div", { class: "kpis" },
    kpi(num(live.length), "Live announcements", `${data.items.length - live.length} archived`),
    kpi(reach ? pct(reads / reach) : "–", "Read rate", "Across live announcements"),
    kpi(num(waiting), "Acknowledgements outstanding", askAck.length ? `On ${askAck.length} announcement${askAck.length === 1 ? "" : "s"}` : "None requested", waiting > 0)));
  let archived = false;
  const list = h("div", { class: "stack" });
  const seg = h("div", { class: "seg" }, [["Live", false], ["Archived", true]].map(([label, v]) => h("button", { class: v === archived ? "on" : "", "data-v": String(v),
    onclick: (e) => { archived = v; seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.currentTarget)); draw(); } }, label)));
  page.append(h("div", { class: "toolbar" }, seg), list);

  const patch = async (a, change, msg) => {
    try { await api.patch(`/api/community/announcements/${a.id}`, change); toast(msg, "ok"); route(); } catch (e) { toast(e.message, "bad"); }
  };
  const actions = (a) => [
    h("button", { class: "btn sm", onclick: () => receiptsDialog(a) }, svg("users"), a.requires_ack ? "Acknowledgements" : "Who has read"),
    a.archived ? null : h("button", { class: "btn sm ghost", onclick: () => patch(a, { pinned: !a.pinned }, a.pinned ? "Unpinned" : "Pinned to the top") }, svg("pin"), a.pinned ? "Unpin" : "Pin"),
    a.archived ? null : h("button", { class: "btn sm ghost", onclick: () => composeAnnouncement(a, data.categories) }, svg("edit"), "Edit"),
    h("button", { class: "btn sm ghost", onclick: async () => {
      if (!a.archived && !(await confirmBox("Archive this announcement?", "Employees will no longer see it. You can restore it from Archived.", "Archive"))) return;
      patch(a, { archived: !a.archived }, a.archived ? "Announcement restored" : "Announcement archived");
    } }, svg("archive"), a.archived ? "Restore" : "Archive"),
  ].filter(Boolean);
  function draw() {
    const shown = data.items.filter((a) => a.archived === archived);
    clear(list).append(...(shown.length ? shown.map((a) => announcementCard(a, { admin: true, actions: actions(a) }))
      : [h("div", { class: "card empty" },
        h("b", {}, archived ? "Nothing archived" : "No announcements yet"),
        archived ? "Archived announcements are kept here." : "Post policy changes, payroll dates or events to everyone at once.")]));
  }
  draw();
}

async function composeAnnouncement(a, categories) {
  const title = h("input", { class: "input", maxlength: "160", required: true, value: a?.title || "", placeholder: "For example: New cab limits from 1 October" });
  const body = h("textarea", { class: "input", rows: "7", maxlength: "5000", required: true,
    placeholder: "What should employees know? For a policy change, name the clause so people can ask the assistant about it." });
  body.value = a?.body || "";
  const cat = h("select", { class: "input" }, Object.entries(categories).map(([v, l]) => h("option", { value: v, selected: (a?.category || "general") === v }, l)));
  let important = !!a?.important, requiresAck = false, pinned = false;
  const err = h("div");
  const parts = [field("Title", title), field("Message", body, "Plain text. Line breaks are kept."),
    h("div", { class: "grid-2" }, field("Category", cat), h("div", { class: "field" }, h("label", {}, "Options"),
      h("div", { class: "stack", style: { gap: "10px", paddingTop: "6px" } },
        switchEl("Mark as important", important, (v) => { important = v; }),
        a ? null : switchEl("Ask employees to acknowledge", false, (v) => { requiresAck = v; }),
        a ? null : switchEl("Pin to the top", false, (v) => { pinned = v; }))))];
  const picked = { grades: new Set(), tiers: new Set(), departments: new Set() };
  if (a) {
    parts.push(h("div", { class: "alert" }, svg("info"), h("span", {}, h("b", {}, `Sent to: ${a.audience_text}. `),
      "Who it is for, and whether it needs an acknowledgement, can't change after posting. Post a new announcement instead.")));
  } else {
    const aud = await api.get("/api/community/audience");
    const reachEl = h("div", { class: "alert", role: "status" });
    let t;
    const showReach = (r) => clear(reachEl).append(svg("users"), h("span", {}, h("b", {}, `Reaches ${r.count} of ${r.total} employee${r.total === 1 ? "" : "s"}`), ` · ${r.text}`));
    const update = () => { clearTimeout(t); t = setTimeout(async () => {
      const q = new URLSearchParams(Object.fromEntries(Object.entries(picked).map(([k, v]) => [k, [...v].join(",")])));
      try { showReach(await api.get(`/api/community/audience?${q}`)); } catch { /* keep the last count */ }
    }, 200); };
    const group = (key, label, opts) => opts.length ? h("div", { class: "field" }, h("label", {}, label), h("div", { class: "chips" },
      opts.map((o) => h("button", { type: "button", class: "chip", onclick: (e) => {
        if (picked[key].has(o.value)) picked[key].delete(o.value); else picked[key].add(o.value);
        e.currentTarget.classList.toggle("on", picked[key].has(o.value));
        update();
      } }, o.label)))) : null;
    showReach(aud);
    parts.push(h("div", { class: "card-sub stack", style: { gap: "12px" } },
      h("div", {}, h("b", {}, "Who should see it?"), h("div", { class: "small muted" }, "Leave everything unselected to send it to every employee. Selecting several narrows it down.")),
      group("grades", "Grades", aud.options.grades.map((g) => ({ value: g, label: g }))),
      group("tiers", "City tiers", aud.options.tiers),
      group("departments", "Departments", aud.options.departments.map((d) => ({ value: d, label: d }))),
      reachEl));
  }
  parts.push(err);
  const res = await modal({ title: a ? "Edit announcement" : "New announcement", wide: true, body: parts, actions: [
    { label: "Cancel", value: null },
    { label: a ? "Save changes" : "Post to employees", kind: "primary", submit: true, onClick: async () => {
      const payload = { title: title.value, body: body.value, category: cat.value, important };
      try {
        if (a) return await api.patch(`/api/community/announcements/${a.id}`, payload);
        return await api.post("/api/community/announcements", { ...payload, requires_ack: requiresAck, pinned,
          audience: Object.fromEntries(Object.entries(picked).map(([k, v]) => [k, [...v]])) });
      } catch (e) { errorBox(err, e.message); return false; }
    } }] });
  if (!res) return;
  const n = res.stats?.audience ?? 0;
  toast(a ? "Announcement updated" : `Posted to ${n} employee${n === 1 ? "" : "s"}`, "ok");
  route();
}

async function receiptsDialog(a) {
  const r = await api.get(`/api/community/announcements/${a.id}/receipts`);
  const status = (p) => (p.acked_at ? ["ok", "Acknowledged"] : p.read_at ? [r.requires_ack ? "warn" : "ok", "Read"] : ["", "Not opened yet"]);
  const csv = ["name,department,grade,city,read_at,acknowledged_at",
    ...r.people.map((p) => [p.name, p.department, p.grade, p.city, p.read_at, p.acked_at].map(csvCell).join(","))].join("\n");
  await modal({ title: r.title, wide: true, body: [
    h("div", { class: "kpis" }, kpi(num(r.audience), "Employees reached"), kpi(num(r.read), "Read"),
      r.requires_ack ? kpi(num(r.acked), "Acknowledged", `${r.audience - r.acked} still to go`, true) : null),
    r.people.length ? h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", {}, h("tr", {}, ["Employee", "Department", "Status", "When"].map((x) => h("th", {}, x)))),
      h("tbody", {}, r.people.map((p) => h("tr", {},
        h("td", {}, h("div", { class: "who-cell" }, ava(p.name, "sm"), h("div", {}, h("div", { class: "cell-main" }, p.name),
          h("div", { class: "cell-sub" }, [p.grade, p.city].filter(Boolean).join(" · "))))),
        h("td", {}, p.department || h("span", { class: "muted" }, "–")),
        h("td", {}, badge(...status(p))),
        h("td", { class: "small muted" }, p.acked_at || p.read_at ? dateTime(p.acked_at || p.read_at) : "–"))))))
      : h("div", { class: "empty" }, "No employees match this audience yet.")],
  actions: [{ label: "Download CSV", onClick: () => { download(`announcement-${a.id}-receipts.csv`, csv); return false; } },
    { label: "Close", kind: "primary", value: true }] });
}

// ================================================================ community
async function communityPage(page) {
  page.append(header("Community", "Open channels for the whole company, and a private HR desk where each employee can ask you questions. Phone, PAN, Aadhaar and bank numbers are removed before messages are stored."));
  const box = h("div");
  page.append(box);
  const c = mountCommunity(box, { user: S.user, admin: true, phoneToggle: true, onChange: () => S.summary?.refresh() });
  S.cleanup = c.destroy;
  await c.ready;
}

// ================================================================ answer reviews
const REVIEW_REASON = { not_helpful: ["warn", "Rated not helpful"], fallback: ["bad", "Answer withheld"] };
const REVIEW_STATUS = { corrected: ["bad", "Wrong, now a test case"], fine: ["ok", "Answer was right"], dismissed: ["", "Dismissed"] };

async function reviewsPage(page) {
  let status = "open";
  const tools = h("div", { class: "toolbar" }), list = h("div", { class: "stack" });
  const exportBtn = h("button", { class: "btn", onclick: async () => {
    try {
      const res = await fetch("/api/admin/reviews/test-cases");
      if (!res.ok) throw new Error("The test cases could not be downloaded");
      download("claimsense-reviewed-cases.jsonl", await res.text(), "application/x-ndjson");
    } catch (e) { toast(e.message, "bad"); }
  } }, svg("down"), "Export test cases");
  page.append(header("Answer reviews", "Answers employees rated not helpful, and answers the assistant withheld because it could not back them with a clause. Questions are shown with personal details already removed.", exportBtn), tools, list);

  async function draw() {
    const r = await api.get(`/api/admin/reviews?status=${status}`);
    exportBtn.disabled = !r.test_cases;
    clear(tools).append(h("div", { class: "seg" }, [["open", `To review (${num(r.open)})`], ["done", "Reviewed"]].map(([v, l]) =>
      h("button", { class: v === status ? "on" : "", onclick: () => { status = v; draw(); } }, l))));
    clear(list);
    if (!r.items.length) {
      list.append(h("div", { class: "card" }, h("div", { class: "empty" }, h("b", {}, status === "open" ? "Nothing to review" : "No reviews yet"),
        status === "open" ? "Answers appear here when an employee rates one not helpful." : "Reviewed answers are listed here.")));
      return;
    }
    for (const it of r.items) {
      const close = async (decision, msg) => {
        try { await api.post(`/api/admin/reviews/${it.id}`, { decision }); toast(msg, "ok"); await draw(); refreshRequestCount(); }
        catch (e) { toast(e.message, "bad"); }
      };
      const about = [it.grade && `Grade ${it.grade}`, it.city, it.citations.length ? `cited ${it.citations.join(", ")}` : "no clause cited", when(it.created_at)].filter(Boolean).join(" · ");
      list.append(h("div", { class: "card" }, h("div", { class: "card-b stack" },
        h("div", { class: "toolbar" }, badge(...REVIEW_REASON[it.reason]), it.status !== "open" ? badge(...REVIEW_STATUS[it.status]) : null, h("span", { class: "small muted" }, about)),
        h("div", {}, h("b", {}, it.question || "(question no longer stored)"), it.answer ? h("p", {}, it.answer) : null),
        it.status === "open"
          ? h("div", { class: "toolbar" },
            h("button", { class: "btn sm primary", onclick: async () => { if (await correctDialog(it, r.clauses)) { await draw(); refreshRequestCount(); } } }, "Answer is wrong"),
            h("button", { class: "btn sm", onclick: () => close("fine", "Marked as right") }, "Answer is right"),
            h("button", { class: "btn sm ghost", onclick: () => close("dismissed", "Dismissed") }, "Dismiss"))
          : h("p", { class: "small muted" }, [it.expected.type && `Should have ${{ answer: `answered from ${(it.expected.clauses || []).join(", ")}`, refuse: "said it is not in the policy", clarify: "asked for a missing detail" }[it.expected.type]}`,
            it.note, it.resolved_by && `${it.resolved_by}, ${dateTime(it.resolved_at)}`].filter(Boolean).join(" · ")))));
    }
  }
  await draw();
}

async function correctDialog(it, clauses) {
  const err = h("div");
  const type = h("select", { class: "input", onchange: () => only.classList.toggle("hidden", type.value !== "answer") },
    [["answer", "Answer from a clause"], ["refuse", "Say it is not in the policy"], ["clarify", "Ask for a missing detail"]].map(([v, l]) => h("option", { value: v }, l)));
  const clause = h("select", { class: "input" }, h("option", { value: "" }, "Choose a clause"), clauses.map((c) => h("option", { value: c.id }, `${c.id} · ${c.title}`)));
  const must = h("input", { class: "input", placeholder: "₹3,500", maxlength: 120 });
  const note = h("textarea", { class: "input", rows: 2, maxlength: 500 });
  const only = h("div", { class: "stack" }, field("Clause with the right answer", clause), field("The answer must include (optional)", must, "Usually the correct amount."));
  return modal({ title: "What should have happened?", body: [err, h("p", { class: "muted" }, it.question), field("The assistant should", type), only, field("Note (optional)", note),
    h("p", { class: "small muted" }, "This saves a test case and clears saved answers. If the policy text or its grades are wrong, correct them under Policy documents and publish.")],
  actions: [{ label: "Cancel", value: null }, { label: "Save", kind: "primary", submit: true, onClick: async () => {
    try {
      await api.post(`/api/admin/reviews/${it.id}`, { decision: "corrected", expected_type: type.value,
        clauses: type.value === "answer" && clause.value ? [clause.value] : [], must: type.value === "answer" && must.value.trim() ? [must.value] : [], note: note.value });
      toast("Saved as a test case", "ok");
      return true;
    } catch (e) { errorBox(err, e.message); return false; }
  } }] });
}

// ================================================================ audit
const ACTIONS = {
  "auth.sso_failed": ["Company sign-in refused", "bad"], "auth.sso_no_account": ["Company sign-in: no account", "warn"],
  "user.scim_create": ["Employee added by directory", "info"], "user.scim_update": ["Employee updated by directory", ""],
  "review.resolve": ["Answer reviewed", "brand"], "budget.warning": ["AI budget at 80%", "warn"],
  "tokens.company_limit": ["Daily token limit reached", "warn"],
  "budget.exhausted": ["AI budget used up", "bad"], "model.canary_stopped": ["New model trial stopped", "bad"],
  "auth.login": ["Signed in", "ok"], "auth.login_failed": ["Sign-in failed", "bad"], "auth.locked": ["Account locked", "bad"],
  "auth.password_changed": ["Password changed", ""], "auth.activated": ["Account activated", "ok"],
  "auth.google_failed": ["Google sign-in refused", "bad"], "auth.google_no_account": ["Google sign-in: no account", "warn"],
  "document.upload": ["Document uploaded", "info"], "document.reprocess": ["Extraction re-run", "info"],
  "document.processed": ["Document read", "info"],
  "document.archive": ["Document archived", ""], "document.restore": ["Document restored", "info"],
  "document.delete": ["Document deleted", "warn"], "document.rename": ["Document renamed", ""],
  "clause.edit": ["Clause edited", "brand"], "kb.publish": ["Published", "ok"], "kb.rollback": ["Version made live", "warn"],
  "parameters.update": ["Parameters changed", "brand"], "parameters.reset": ["Parameter overrides cleared", "warn"],
  "settings.levers": ["Cost levers changed", "brand"], "user.cli_admin": ["Admin added from server", "info"], "user.create": ["Employee added", "info"],
  "user.update": ["Employee updated", ""], "user.invite": ["Activation link issued", "info"],
  "user.import": ["Roster imported", "info"], "user.bootstrap_admin": ["First admin created", "info"],
  "announcement.create": ["Announcement posted", "info"], "announcement.update": ["Announcement edited", ""],
  "announcement.archive": ["Announcement archived", ""], "channel.create": ["Channel created", "info"],
  "channel.update": ["Channel updated", ""], "channel.message_removed": ["Message removed by HR", "warn"],
  "claim.submitted": ["Claim submitted", "info"], "claim.priority": ["Claim priority changed", ""], "claim.allowance": ["Team allowance changed", "brand"],
  "access.started": ["Access request started", ""], "access.requested": ["Access requested", "info"], "access.updated": ["Access request changed", ""],
  "access.approved": ["Access approved", "ok"], "access.rejected": ["Access rejected", "bad"],
  "user.data_export": ["Downloaded their own data", ""], "user.history_deleted": ["Deleted their chat history", "warn"],
  "claim.approved": ["Claim approved", "ok"], "claim.rejected": ["Claim rejected", "bad"],
  "leave.request": ["Leave requested", "info"], "leave.approved": ["Leave approved", "ok"], "leave.rejected": ["Leave rejected", "bad"],
  "leave.cancelled": ["Leave request cancelled", ""],
  "projects.created": ["Project created", "info"], "projects.changed": ["Project changed", ""], "projects.task_given": ["Task given", "info"],
  "projects.task_started": ["Task started", ""], "projects.progress": ["Project progress updated", ""], "demo.filled": ["Sample data added", ""], "user.extra_admin": ["HR admin rights given", ""], "projects.task_done": ["Task marked done", ""], "projects.task_returned": ["Task sent back to finish", "warn"],
  "projects.task_reviewed": ["Task reviewed", "ok"], "projects.task_cancelled": ["Task cancelled", ""],
  "performance.viewed": ["Performance page opened by HR", ""], "performance.goal_added": ["Goal added", "info"],
  "performance.goal_progress": ["Goal progress updated", ""], "performance.goal_sent": ["Goal sent to HR", "info"],
  "performance.goal_agree": ["Goal agreed", "ok"], "performance.goal_decline": ["Goal declined", "bad"], "performance.goal_confirm": ["Goal confirmed", "ok"],
  "performance.goal_return": ["Goal sent back", "warn"], "performance.goal_drop": ["Goal dropped", ""],
  "performance.check_added": ["Checked work recorded", "info"], "performance.check_questioned": ["Checked work questioned", "warn"],
  "performance.check_answered": ["Question about a check answered", "ok"], "performance.checkin": ["Work update written", ""],
  "performance.thanks": ["Colleague thanked", ""], "performance.message": ["Performance message sent", ""],
  "performance.promotion_asked": ["Promotion requested", "info"], "performance.promotion_approved": ["Promotion approved", "ok"],
  "performance.promotion_rejected": ["Promotion not approved", "bad"], "performance.rules_changed": ["Performance rules changed", "brand"],
  "guard.blocked": ["Prompt injection blocked", "bad"], "guard.held": ["Policy text held back", "warn"],
  "guard.released": ["Held-back clause allowed by HR", "warn"],
};
const GROUPS = [["", "All activity"], ["auth.", "Sign-ins"], ["document.", "Documents"], ["clause.", "Clause edits"],
  ["kb.", "Publishing"], ["user.", "People"], ["access.", "Access requests"], ["parameters.", "Parameters"], ["settings.", "Settings"],
  ["announcement.", "Announcements"], ["channel.", "Community"], ["review.", "Answer reviews"],
  ["claim.", "Claims"], ["leave.", "Leave"], ["performance.", "Performance"], ["guard.", "Prompt injection guard"]];
const actionLabel = (a) => ACTIONS[a] || [a.replace(/[._]/g, " ").replace(/^\w/, (m) => m.toUpperCase()), ""];
function detailText(d) {
  return Object.entries(d || {}).map(([k, v]) => `${k.replace(/_/g, " ")}: ${Array.isArray(v) ? (v.length ? v.join(", ") : "none")
    : v && typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ");
}

const rupee = (n) => Number(n).toLocaleString("en-IN", { style: "currency", currency: "INR" });
const dayOf = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
const said = (v) => Array.isArray(v) ? (v.join(", ") || "none") : v === null || v === undefined || v === "" ? "empty" : v === true ? "yes" : v === false ? "no" : String(v);
const FIELD = { is_active: "Active", included: "Used in answers", supersedes: "Replaces", tiers: "City tiers", department: "Team" };
const fieldName = (k) => FIELD[k] || k.replace(/_/g, " ").replace(/^\w/, (m) => m.toUpperCase());

// What happened, in plain sentences. Older entries have fewer details, so every part is optional.
function story(r) {
  const d = r.detail || {}, [kind] = r.action.split("."), who = r.about || d.employee || d.email;
  const lines = [];
  if (kind === "claim" && d.amount_inr !== undefined && r.action !== "claim.allowance") {
    lines.push(`${rupee(d.amount_inr)}${d.employee ? ` for ${d.employee}` : ""}${d.type ? `, ${d.type}` : ""}${d.vendor ? `, paid to ${d.vendor}` : ""}${d.spent_on ? `, spent on ${dayOf(d.spent_on)}` : ""}.`);
    if (d.receipt === false) lines.push("Sent without a receipt.");
    if (d.late) lines.push("Sent after the deadline.");
    if (d.warnings?.length) lines.push(`Warnings HR saw: ${d.warnings.map((w) => REASONS[w]?.[0] || w).join(", ")}.`);
  } else if (r.action === "claim.priority") lines.push(`Set to ${d.priority}.`);
  else if (r.action === "claim.allowance") lines.push(`${d.team}, ${d.month}: ${rupee(d.amount_inr)}${d.was_inr === null ? "" : `, was ${rupee(d.was_inr)}`}.`);
  else if (kind === "leave" && d.from) lines.push(`${d.employee ? `${d.employee}, ` : ""}${d.kind ? `${d.employee ? d.kind : fieldName(d.kind)} leave, ` : ""}${dayOf(d.from)}${d.to === d.from ? "" : ` to ${dayOf(d.to)}`}${d.days ? `, ${d.days} working day${d.days === 1 ? "" : "s"}` : ""}.`);
  else if (kind === "performance") {
    if (who) lines.push(`${who}.`);
    if (d.title) lines.push(`${d.title}: ${num(d.target)} ${d.unit}, due ${dayOf(d.due_on)}.`);
    if (d.what) lines.push(`${d.what}: ${num(d.items)} checked, ${num(d.errors)} with an error.`);
    if (r.action === "performance.goal_progress") lines.push(`Done so far: ${num(d.actual)}.`);
    if (d.to) lines.push(`Grade ${d.from || "not set"} to ${d.to}.`);
    if (d.answer) lines.push(`Answer: ${d.answer}${d.void ? " The check was taken out of the score." : ""}`);
    if (d.note) lines.push(`Reason: ${d.note}`);
    if (d.after) for (const [k, v] of Object.entries({ ...d.after, ...d.after.promotion })) {
      const was = { ...d.before, ...d.before?.promotion }[k];
      if (k !== "promotion" && was !== v) lines.push(`${fieldName(k)}: ${said(was)}, changed to ${said(v)}.`);
    }
  } else if (d.was) {
    if (who) lines.push(`${who}.`);
    for (const k of Object.keys(d.was)) if (said(d.was[k]) !== said(d[k])) lines.push(`${fieldName(k)}: ${said(d.was[k])}, changed to ${said(d[k])}.`);
  } else if (r.action === "kb.publish") {
    const n = ["new", "changed", "removed"].filter((k) => d[k]?.length).map((k) => `${d[k].length} ${k} (${d[k].join(", ")})`);
    lines.push(`${num(d.clauses)} clauses from ${num(d.documents)} documents.${n.length ? ` ${n.join(", ")}.` : ""}`);
  } else if (r.action === "guard.blocked") lines.push(`In a ${d.where === "test console" ? "test console question" : "question to the assistant"}. What it tried: ${said(d.kind)}.`);
  else if (r.action === "guard.held") lines.push(`Clauses waiting for HR to read: ${said(d.clauses)}.`);
  else if (r.action === "auth.login_failed") lines.push(`Tried with ${r.target}.`);
  else if (d.title || d.filename || d.name) lines.push(`${d.title || d.filename || d.name}.`);
  else if (who && who !== r.actor && who !== r.name) lines.push(`${who}.`);
  return lines;
}

async function audit(page) {
  const SIZE = 200;
  let rows = await api.get(`/api/admin/audit?limit=${SIZE}`), more = rows.length === SIZE;
  const by = (r) => r.name || r.actor || (/^(auth|access)\./.test(r.action) ? "Someone not signed in" : "System");
  const q = h("input", { class: "input", type: "search", placeholder: "Search a name, claim or action", "aria-label": "Search the audit log",
    style: { maxWidth: "300px" }, oninput: () => draw() });
  const group = h("select", { class: "input", style: { maxWidth: "200px" }, "aria-label": "Filter by type", onchange: () => draw() },
    GROUPS.map(([v, l]) => h("option", { value: v }, l)));
  const person = h("select", { class: "input", style: { maxWidth: "200px" }, "aria-label": "Filter by person", onchange: () => draw() });
  const count = h("span", { class: "small muted", role: "status" });
  const list = h("div", { class: "audit-log" });
  const text = (r) => [by(r), r.actor, r.action, actionLabel(r.action)[0], r.target, r.target?.replace(":", " "), r.ip, r.detail?.reason, ...story(r)].join(" ").toLowerCase();
  const visible = () => {
    const t = q.value.trim().toLowerCase();
    return rows.filter((r) => r.action.startsWith(group.value) && (!person.value || by(r) === person.value) && (!t || text(r).includes(t)));
  };
  const exportCsv = () => {
    const lines = [["time_utc", "who", "email", "action", "target", "what_happened", "reason", "all_details", "ip"].join(",")].concat(visible().map((r) =>
      [r.ts, by(r), r.actor || "", r.action, r.target, story(r).join(" "), r.detail?.reason || "", detailText(r.detail), r.ip].map(csvCell).join(",")));
    download(`claimsense-audit-${new Date().toISOString().slice(0, 10)}.csv`, lines.join(String.fromCharCode(10)));
  };
  function entry(r) {
    const [label] = actionLabel(r.action), d = r.detail || {};
    const facts = [["Record", r.target], ["Email", r.actor], ["IP address", r.ip], ["Action code", r.action], ["All details", detailText(d)]].filter(([, v]) => v);
    const about = /^(claim|leave|goal|check|promotion):/.test(r.target || "") ? r.target.replace("claim:", "Claim ").replace("leave:", "Leave request ").replace("goal:", "Goal ").replace("check:", "Check ").replace("promotion:", "Promotion ") : "";
    return h("li", {},
      h("div", { class: "audit-log-what" },
        h("div", { class: "audit-log-h" }, h("b", {}, label), about ? h("span", { class: "muted" }, about) : null),
        story(r).map((x) => h("p", {}, x)),
        d.reason ? h("blockquote", {}, h("span", { class: "small muted" }, "HR's reason"), d.reason)
          : "reason" in d && /rejected$/.test(r.action) ? h("p", { class: "muted" }, "HR did not write a reason.") : null,
        h("details", { class: "small" }, h("summary", {}, "Details", svg("right")), h("dl", {}, facts.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))))),
      h("div", { class: "audit-log-by" }, h("span", {}, by(r)),
        h("time", { class: "small muted", datetime: r.ts }, new Date(r.ts).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" }))));
  }
  function draw() {
    const names = [...new Set(rows.map(by))].sort(), chosen = person.value;
    clear(person).append(h("option", { value: "" }, "Everyone"), ...names.map((n) => h("option", { value: n }, n)));
    person.value = chosen;
    const found = visible(), days = new Map();
    for (const r of found) {
      const key = new Date(r.ts).toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
      if (!days.has(key)) days.set(key, []);
      days.get(key).push(r);
    }
    count.textContent = found.length === rows.length ? `${num(rows.length)} entries` : `${num(found.length)} of ${num(rows.length)} entries`;
    clear(list).append(...(found.length ? [...days].map(([d, items]) => h("section", { class: "card" }, h("h2", {}, d), h("ol", {}, items.map(entry))))
      : [h("div", { class: "card empty" }, h("b", {}, "Nothing matches"), more ? "Try a different search, or load older entries." : "Try a different search or filter.")]));
    older.hidden = !more;
  }
  const older = h("button", { class: "btn", onclick: async () => {
    older.disabled = true;
    try {
      const next = await api.get(`/api/admin/audit?limit=${SIZE}&before=${rows.at(-1).id}`);
      rows = rows.concat(next); more = next.length === SIZE;
      draw();
    } catch (e) { toast(e.message, "bad"); } finally { older.disabled = false; }
  } }, "Load older entries");
  const seal = h("p", { class: "small muted", role: "status" });
  const check = h("button", { class: "btn", onclick: async () => {
    check.disabled = true;
    try {
      const r = await api.get("/api/admin/audit/integrity");
      clear(seal).append(r.ok
        ? h("span", {}, badge("ok", "Unchanged"), ` ${num(r.sealed_entries)} sealed entries checked. ${num(r.not_sealed_yet)} newer entries are sealed within the hour.`)
        : h("span", {}, badge("bad", "Problem found"), ` ${r.problems.join("; ")}`));
    } catch (e) { toast(e.message, "bad"); } finally { check.disabled = false; }
  } }, svg("shield"), "Check integrity");
  page.append(header("Audit log", "Who did what, when, and why. It cannot be edited from the app.", check,
    h("button", { class: "btn", onclick: exportCsv }, svg("down"), "Export CSV")));
  page.append(seal, h("div", { class: "toolbar" }, q, group, person, count), list, h("div", { class: "audit-log-more" }, older));
  draw();
}

// ================================================================ start
(async () => {
  S.user = await boot();
  if (S.user.role !== "admin") { location.replace("/app"); return; }
  shell();
  route();
})();
