// Pilot results for HR (add-on). Reads GET /api/addons/pilot and shows the numbers a pitch needs as evidence.
import { $, api, boot, clear, csvCell, download, h, inr, loader, num, pct } from "/assets/js/core.js";

const root = $("#pilot");
let days = 30;
let data = null;

const kpi = (v, l, d, hl = false) =>
  h("div", { class: `card kpi${hl ? " hl" : ""}` }, h("div", { class: "l" }, l), h("div", { class: "v" }, v), h("div", { class: "d" }, d));
const row = (l, v, cls = "") => h("div", { class: `row ${cls}` }, h("span", {}, l), h("b", {}, v));
const card = (title, ...kids) => h("section", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, title)), h("div", { class: "card-b" }, ...kids));
const meter = (x) => h("div", { class: "meter" }, h("span", { style: `width:${Math.max(0, Math.min(1, x || 0)) * 100}%` }));
const hours = (x) => x === null || x === undefined ? "–" : x < 1 ? `${Math.round(x * 60)} min` : `${x.toFixed(1)} h`;
const money = (x, d = 2) => inr(x, d);

function header() {
  const seg = h("div", { class: "seg no-print", role: "group", "aria-label": "Period" },
    ...[7, 30, 90].map((n) => h("button", { type: "button", class: n === days ? "on" : "", "aria-pressed": String(n === days),
      onclick: () => { days = n; load(); } }, `${n} days`)));
  return h("div", { class: "top" },
    h("div", { class: "titles" }, h("h1", {}, "Pilot results"),
      h("p", {}, "Evidence from real use: how many questions ClaimSense answered without HR, what it cost, and the HR time it saved.")),
    seg,
    h("button", { type: "button", class: "btn no-print", onclick: exportCsv }, "Export CSV"),
    h("button", { type: "button", class: "btn no-print", onclick: () => window.print() }, "Print / PDF"),
    h("a", { class: "btn ghost no-print", href: "/admin" }, "Back to HR admin"));
}

function daily(d) {
  if (!d.length) return h("div", { class: "empty" }, "No questions in this period yet.");
  const max = Math.max(...d.map((x) => x.questions), 1);
  return h("div", {},
    h("div", { class: "days", role: "img", "aria-label": "Questions per day, and how many were answered" },
      ...d.map((x) => h("div", { class: "d", title: `${x.date}: ${x.questions} questions, ${x.answered} answered` },
        h("div", { class: "q", style: `height:${((x.questions - x.answered) / max) * 110}px` }),
        h("div", { class: "a", style: `height:${(x.answered / max) * 110}px` })))),
    h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--ink,#16181d)" }), "Answered"),
      h("span", {}, h("i", { style: "background:var(--line,#d9dce2)" }), "Not answered")));
}

function render() {
  const d = data;
  const A = d.adoption, D = d.deflection, E = d.escalations, S = d.satisfaction, C = d.cost, V = d.savings, N = d.announcements;
  const comps = [["llm", "Model (LLM)"], ["embedding", "Embeddings"], ["vector_db", "Vector search"], ["rerank_cpu", "Retrieval and rerank"],
    ["ingestion_amortised", "Policy ingestion, amortised"], ["infra_amortised", "Infra, amortised"]];
  clear(root).append(
    header(),
    h("div", { class: "kpis" },
      kpi(pct(D.answered_rate), "Answered without HR", `${num(D.answered)} of ${num(D.answered + D.refused + D.fallback)} questions`, true),
      kpi(hours(V.hours_saved), "HR time saved", `${money(V.inr_saved, 0)} saved in ${d.days} days`),
      kpi(pct(A.rate), "Employees using it", `${num(A.active)} of ${num(A.employees)}`),
      kpi(S.rate === null ? "–" : pct(S.rate), "Answers rated helpful", `${num(S.up)} up · ${num(S.down)} down`),
      kpi(money(C.per_question, 3), "Full cost per question", "incl. energy and HR time")),
    card("Questions per day", daily(d.daily)),
    h("div", { class: "grid2" },
      card("Answers and escalations",
        h("div", { class: "rows" },
          row("Questions asked", num(A.questions)), row("Conversations", num(A.conversations)),
          row("Answered from policy", num(D.answered)), row("Asked a follow-up question first", num(D.clarify)),
          row("Not in policy (refused)", num(D.refused)), row("Could not confirm (fell back)", num(D.fallback)),
          row("Served from cache", pct(D.cache_hit_rate)),
          row("Sent to HR from the assistant", `${num(E.from_assistant)} (${pct(E.escalation_rate, 1)})`),
          row("HR desk threads active", num(E.threads_active)), row("HR replies", num(E.hr_replies)),
          row("Median time to HR reply", hours(E.median_hours_to_reply)),
          row("Threads open / resolved", `${num(E.open)} / ${num(E.resolved)}`))),
      card("Full cost and savings",
        h("div", { class: "rows" },
          ...comps.map(([k, l]) => row(l, money(C.components[k], 4))),
          row("Energy (electricity)", money(C.energy, 4)),
          row("HR support time (measured)", money(C.hr_support, 2)),
          row(`Total for ${d.days} days`, money(C.full, 2), "total"),
          row("If HR answered every question by hand", money(V.manual_inr, 2)),
          row("Saving", money(V.inr_saved, 2), "total"),
          row("Saving per month at this rate", money(V.monthly_inr_saved, 0))),
        h("p", { class: "note" }, `HR time: ${d.assumptions.minutes_per_hr_reply} min per HR desk reply and ${d.assumptions.minutes_per_manual_answer} min per question answered by hand, at ${money(d.assumptions.hr_inr_per_hour, 0)}/h. Energy: ${d.assumptions.cpu_watts} W per busy vCPU at ${money(d.assumptions.tariff_inr_per_kwh, 0)}/kWh. Change these with ADDON_* settings.`))),
    card("Announcements",
      N.items.length
        ? h("div", { class: "table-wrap" }, h("table", { class: "table" },
            h("thead", {}, h("tr", {}, h("th", {}, "Announcement"), h("th", {}, "Audience"), h("th", {}, "Read"), h("th", {}, "Acknowledged"))),
            h("tbody", {}, ...N.items.map((x) => h("tr", {},
              h("td", {}, x.title),
              h("td", {}, num(x.audience)),
              h("td", {}, `${num(x.read)} (${pct(x.read_rate)})`, meter(x.read_rate)),
              h("td", {}, x.requires_ack ? `${num(x.acked)} (${pct(x.ack_rate)})` : "not asked", x.requires_ack ? meter(x.ack_rate) : null))))))
        : h("div", { class: "empty" }, "No announcements in this period."),
      h("p", { class: "note" }, `Overall: ${N.read_rate === null ? "–" : pct(N.read_rate)} read, ${N.ack_rate === null ? "–" : pct(N.ack_rate)} acknowledged where HR asked.`)),
    card("Infra broken into lines",
      h("div", { class: "rows" }, ...Object.entries(C.infra_lines).map(([k, v]) =>
        row(k[0].toUpperCase() + k.slice(1), `${money(v.inr_per_month, 0)} / month · ${money(v.inr_per_query, 5)} / question`)))));
}

function exportCsv() {
  if (!data) return;
  const d = data, out = [["Metric", "Value"]];
  const add = (k, v) => out.push([k, v ?? ""]);
  add("Period (days)", d.days);
  Object.entries(d.adoption).forEach(([k, v]) => add(`adoption.${k}`, v));
  Object.entries(d.deflection).forEach(([k, v]) => add(`deflection.${k}`, v));
  Object.entries(d.escalations).forEach(([k, v]) => add(`escalations.${k}`, v));
  Object.entries(d.satisfaction).forEach(([k, v]) => add(`satisfaction.${k}`, v));
  Object.entries(d.cost.components).forEach(([k, v]) => add(`cost.${k}`, v));
  ["energy", "hr_support", "full", "per_question", "per_conversation"].forEach((k) => add(`cost.${k}`, d.cost[k]));
  Object.entries(d.savings).forEach(([k, v]) => add(`savings.${k}`, v));
  d.announcements.items.forEach((x) => add(`announcement: ${x.title}`, `audience ${x.audience}, read ${x.read}, acked ${x.acked}`));
  download(`claimsense-pilot-${d.days}d.csv`, out.map((r) => r.map(csvCell).join(",")).join("\n"));
}

async function load() {
  clear(root).append(loader("Loading pilot results…"));
  try {
    data = await api.get(`/api/addons/pilot?days=${days}`);
    render();
  } catch (e) {
    clear(root).append(h("div", { class: "alert warn", role: "alert" }, e.status === 403 ? "Only HR admins can see pilot results." : e.message));
  }
}

boot().then(load);
