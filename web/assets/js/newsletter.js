// Newsletter, for employees and HR: what HR announced (newest first), the holidays coming up, and every holiday of the
// year month by month. Everything people typed is rendered as text, never as HTML.
import { api, clear, h, loader, svg, toast } from "./core.js";

const LONG = 480;                                                       // a longer lead story opens on request
const day = (iso) => new Date(`${iso}T00:00:00`);                       // a calendar day, the same in every time zone
const fmt = (iso, o) => day(iso).toLocaleDateString("en-IN", o);

function countdown(today, date) {
  const n = Math.round((day(date) - day(today)) / 86400000);
  return n === 0 ? "Today" : n === 1 ? "Tomorrow" : `In ${n} days`;
}

function lead(a) {
  const body = h("p", { class: "nl-body" }, a.body);
  const more = a.body.length > LONG || a.body.split("\n").length > 9 ? h("button", { class: "btn sm", type: "button", "aria-expanded": "false", onclick: () => {
    const open = body.classList.toggle("cut") === false;
    more.textContent = open ? "Show less" : "Read all of it";
    more.setAttribute("aria-expanded", String(open));
  } }, "Read all of it") : null;
  if (more) body.classList.add("cut");
  return h("article", { class: "nl-lead" },
    h("p", { class: "nl-meta" }, `${a.category_label}, ${fmt(a.date, { day: "numeric", month: "long" })}`),
    h("h2", {}, a.title), body, more);
}

const story = (a) => h("details", {},
  h("summary", {}, h("span", { class: "when" }, fmt(a.date, { day: "numeric", month: "short" })),
    h("span", { class: "t" }, a.title), h("span", { class: "kind" }, a.category_label), h("span", { class: "chev" }, svg("right"))),
  h("p", { class: "nl-body" }, a.body));

function comingUp(today, [next, ...then]) {
  return h("section", { class: "card dark nl-next", "aria-label": "Coming holidays" },
    h("p", { class: "muted" }, "Next holiday"),
    h("p", { class: "date" }, fmt(next.date, { day: "numeric", month: "short" })),
    h("h2", {}, next.name),
    h("p", { class: "muted" }, `${fmt(next.date, { weekday: "long" })}. ${countdown(today, next.date)}.`),
    then.length ? h("ul", {}, then.map((d) => h("li", {}, h("span", { class: "when" }, fmt(d.date, { day: "numeric", month: "short" })),
      h("span", {}, d.name), h("span", { class: "muted" }, fmt(d.date, { weekday: "short" }))))) : null);
}

function month(m, holidays, today) {
  const dates = [...new Set(holidays.filter((d) => d.date.startsWith(m)).map((d) => d.date))];      // two on one day share a row
  return h("section", { class: `nl-month ${today.startsWith(m) ? "now" : ""}` },
    h("h3", {}, fmt(`${m}-01`, { month: "long" })),
    dates.length ? h("ul", {}, dates.map((date) => h("li", { class: date === today ? "today" : date < today ? "past" : "" },
      h("span", { class: "d" }, String(day(date).getDate())), h("span", { class: "w" }, fmt(date, { weekday: "short" })),
      h("span", { class: "n" }, holidays.filter((d) => d.date === date).map((d) => h("span", {}, d.name, d.may_move ? h("span", { title: "May move by a day with the moon" }, "*") : null))))))
      : h("p", { class: "muted" }, "No holidays"));
}

export async function mountNewsletter(root, year) {
  if (!root.firstChild) root.append(loader());
  root.dataset.year = year || "";
  const data = await api.get(`/api/community/newsletter${year ? `?year=${year}` : ""}`);
  if (root.dataset.year !== String(year || "")) return;                 // another year was picked while this one loaded
  const { today } = data, news = [...data.news].reverse();
  const seg = h("div", { class: "seg", role: "group", "aria-label": "Year" }, data.years.map((y) => h("button", { type: "button", class: y === data.year ? "on" : "",
    "aria-pressed": String(y === data.year), onclick: () => mountNewsletter(root, y).catch((e) => toast(e.message, "bad")) }, String(y))));

  clear(root).append(h("div", { class: "nl" },
    h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, `Newsletter ${data.year}`),
      h("p", {}, "News from HR, and every festival and public holiday of the year.")), seg),
    h("div", { class: "nl-top" },
      h("section", { class: "card nl-news", "aria-label": "News from HR" },
        news.length ? lead(news[0]) : h("div", { class: "nl-lead" }, h("h2", {}, `No news from HR in ${data.year} yet`),
          h("p", { class: "nl-body" }, "Announcements appear here on the day HR posts them.")),
        news.length > 1 ? h("div", { class: "nl-more" }, h("h3", {}, `Earlier in ${data.year}`), news.slice(1).map(story)) : null),
      comingUp(today, data.coming)),
    h("section", { class: "card nl-year" },
      h("h2", {}, `Holidays in ${data.year}`),
      h("div", { class: "nl-months" }, Array.from({ length: 12 }, (_, i) => month(`${data.year}-${String(i + 1).padStart(2, "0")}`, data.holidays, today))),
      h("div", { class: "nl-note" },
        data.holidays.some((d) => d.may_move) ? h("p", {}, "* May move by a day with the moon.") : null,
        h("p", {}, data.complete
          ? "Dates follow the Karnataka and central government holiday lists. Your company's own leave list may be shorter, so check with HR before you plan leave."
          : `Only the holidays with a fixed date are shown. The festivals of ${data.year} are added when the government publishes its list.`)))));
  if (year) root.querySelector(".seg .on").focus({ preventScroll: true });
}
