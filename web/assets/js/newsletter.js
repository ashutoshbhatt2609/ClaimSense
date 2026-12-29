// Newsletter: the whole year on one page, for employees and HR. Festivals and public holidays month by month, with the
// announcements HR posted that month. Everything people typed is rendered as text, never as HTML.
import { api, clear, h, loader, svg, toast } from "./core.js";
import { leaveSection } from "./leave.js";

const day = (iso) => new Date(`${iso}T00:00:00`);                       // a calendar day, the same in every time zone
const fmt = (iso, o) => day(iso).toLocaleDateString("en-IN", o);
const KIND = { policy: "brand", payroll: "info", event: "ok" };

function countdown(today, date) {
  const n = Math.round((day(date) - day(today)) / 86400000);
  return n === 0 ? "Today" : n === 1 ? "Tomorrow" : `In ${n} days`;
}

// `leave` adds the person's own leave requests under the next holiday (the employee app; HR decides them elsewhere).
export async function mountNewsletter(root, year, leave = false) {
  if (!root.firstChild) root.append(loader());
  const data = await api.get(`/api/community/newsletter${year ? `?year=${year}` : ""}`);
  const { today, next } = data;
  const seg = h("div", { class: "seg", role: "group", "aria-label": "Year" }, data.years.map((y) => h("button", { type: "button", class: y === data.year ? "on" : "",
    "aria-pressed": String(y === data.year), onclick: () => mountNewsletter(root, y, leave).catch((e) => toast(e.message, "bad")) }, String(y))));

  const holiday = (d) => h("li", { class: `nl-day ${d.date === today ? "now" : d.date < today ? "past" : ""}` },
    h("span", { class: "d" }, String(day(d.date).getDate())),
    h("div", {}, h("div", { class: "n" }, d.name),
      h("div", { class: "w" }, fmt(d.date, { weekday: "long" }), d.may_move ? ", may move by a day with the moon" : "")));
  const story = (a) => h("details", {}, h("summary", {}, svg("megaphone"), h("span", { class: "t" }, a.title),
    h("span", { class: `badge ${KIND[a.category] || ""}` }, a.category_label),
    h("span", { class: "small muted" }, fmt(a.date, { day: "numeric", month: "short" })), h("span", { class: "chev" }, svg("right"))),
  h("div", { class: "body" }, a.body));

  const months = Array.from({ length: 12 }, (_, i) => {
    const m = `${data.year}-${String(i + 1).padStart(2, "0")}`;
    const days = data.holidays.filter((d) => d.date.startsWith(m)), news = data.news.filter((a) => a.date.startsWith(m));
    return h("section", { class: "nl-month" },
      h("h2", {}, fmt(`${m}-01`, { month: "long" })),
      h("div", {},
        days.length ? h("ul", { class: "nl-list" }, days.map(holiday)) : h("p", { class: "muted", style: { padding: "6px 0" } }, "No festivals or public holidays"),
        news.length ? h("div", { class: "nl-news" }, news.map(story)) : null));
  });

  const page = h("div", { class: "nl" },
    h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, `Newsletter ${data.year}`),
      h("p", {}, leave ? "The year on one page: every festival and public holiday, your leave, and what HR announced each month."
        : "The year on one page: every festival and public holiday, and what HR announced each month.")), seg),
    h("div", { class: "card dark nl-next" }, h("span", { class: "day" }, String(day(next.date).getDate())),
      h("div", {}, h("b", {}, `Next holiday: ${next.name}`), h("span", { class: "muted" }, fmt(next.date, { weekday: "long", day: "numeric", month: "long", year: "numeric" }))),
      h("span", { class: "in" }, countdown(today, next.date))),
    leave ? leaveSection() : null,
    h("div", { class: "card" }, months),
    h("p", { class: "small muted nl-note" }, data.complete
      ? "Dates follow the Karnataka and central government holiday lists. Your company's own leave list may be shorter, so check with HR before you plan leave."
      : `Only the holidays with a fixed date are shown. The festivals of ${data.year} are added when the government publishes its list.`));
  clear(root).append(page);
}
