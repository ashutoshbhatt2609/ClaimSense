// Performance and promotion. An employee sees the whole page about themselves from the Performance section;
// HR opens the same page for a person from a list and decides there. No model is involved, nothing here is measured
// from a screen or a keyboard, and everything people typed is rendered as text, never as HTML.
import { api, clear, dateTime, errorBox, field, h, loader, modal, svg, switchEl, toast } from "./core.js";

const YEAR = { day: "numeric", month: "short", year: "numeric" };
// A calendar day ("2026-12-30") is the same in every time zone; a time ends in Z and is shown in the reader's own.
const date = (iso) => (iso ? new Date(iso.length > 10 ? iso : `${iso}T00:00:00`).toLocaleDateString("en-IN", YEAR) : "");
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const newest = (rows) => [...rows].sort((a, b) => (a.at < b.at ? 1 : -1));
const empty = (v) => v === null || v === undefined || v === "";
const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const badge = (text, strong = false) => h("span", { class: `badge ${strong ? "bad" : ""}` }, text);
const note = (...text) => h("p", { class: "small muted" }, ...text);

const GOAL = { proposed: "Waiting for HR to agree", open: "In progress", sent: "Waiting for HR to confirm", done: "Confirmed by HR", declined: "Not agreed", dropped: "Dropped" };
const WEIGHTS = [[1, "1, small"], [2, "2"], [3, "3, normal"], [4, "4"], [5, "5, most important"]];
const SURE = "How sure are you that you will finish on time?";

// ---------------------------------------------------------------- small parts
const input = (attrs) => h("input", { class: "input", ...attrs });
const area = (attrs) => h("textarea", { class: "input", rows: 2, maxlength: 500, ...attrs });
const amountInput = (attrs) => input({ type: "number", step: "any", inputmode: "decimal", required: true, ...attrs });
const wholeInput = (attrs) => input({ type: "number", step: 1, inputmode: "numeric", ...attrs });
const sureInput = (value) => wholeInput({ min: 0, max: 100, value });
const sureField = (box) => field(SURE, box, "A percentage from 0 to 100. You can leave it empty. It is never part of the score.");

// A dialog with fields. It stays open, with the server's words in it, until the change is saved.
function ask({ title, lead, fields = [], ok, kind = "primary", send }) {
  const err = h("div");
  const inputs = () => fields.flatMap((f) => [...f.querySelectorAll("input, select, textarea")]);
  return modal({ title, body: [lead ? h("p", { class: "muted" }, lead) : null, ...fields, err], actions: [{ label: "Cancel", value: false },
    { label: ok, kind, submit: true, onClick: async () => {
      if (!inputs().every((x) => x.reportValidity())) return false;
      try { await send(); return true; } catch (e) { errorBox(err, e.message); return false; }
    } }] });
}

// The last six months as bars from zero, so a small change is not made to look large. Every value and month is
// written on it, the latest month is the dark bar, and a month with no score leaves a gap.
function trendLine(trend) {
  const s = (tag, attrs, text) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const month = (m) => new Date(`${m}-01T00:00:00`).toLocaleDateString("en-IN", { month: "short" });
  const none = (t) => empty(t.score);
  const n = Math.max(trend.length, 1), slot = 320 / n, w = Math.min(38, slot - 12), base = 142, top = 22;
  const last = trend.reduce((at, t, i) => (none(t) ? at : i), -1);
  const el = s("svg", { viewBox: "0 0 320 166", role: "img", class: "pf-line",
    "aria-label": `Score by month, out of 100. ${trend.map((t) => `${month(t.month)}: ${none(t) ? "no score" : t.score}`).join(", ")}.` });
  trend.forEach((t, i) => {
    const cx = slot * i + slot / 2;
    if (none(t)) el.append(s("text", { x: cx, y: base - 8 }, "none"));
    else {
      const hgt = Math.max(2, (base - top) * Math.max(0, Math.min(100, t.score)) / 100);
      el.append(s("rect", { x: cx - w / 2, y: base - hgt, width: w, height: hgt, rx: 5, class: i === last ? "now" : "" }),
        s("text", { x: cx, y: base - hgt - 7, class: "val" }, t.score));
    }
    el.append(s("text", { x: cx, y: base + 17 }, month(t.month)));
  });
  return el;
}

// ---------------------------------------------------------------- one person's page, for the person and for HR
// `load` fetches the page. What is half typed in one part survives a change in another: `drafts` keeps it.
async function personPage(box, { load, back = null, changed = null }) {
  const drafts = {}, open = new Set();
  let d;

  const keep = (key, el) => {
    if (drafts[key] !== undefined) el.value = drafts[key];
    el.addEventListener("input", () => { drafts[key] = el.value; });
    return el;
  };
  const forget = (prefix) => { for (const k of Object.keys(drafts)) if (k.startsWith(prefix)) delete drafts[k]; };

  async function reload(part) {
    d = await load();
    draw();
    if (part) box.querySelector(`#pf-${part}`)?.focus({ preventScroll: true });       // the button that was pressed is gone
    changed?.();
  }
  const refresh = (part) => reload(part).catch((e) => toast(e.message, "bad"));
  async function dialog(part, done, options) {
    if (await ask(options)) { toast(done, "ok"); await refresh(part); }
  }
  // A form on the page itself. Its fields keep their words when saving fails.
  function form(part, prefix, kids, label, done, send, close) {
    const err = h("div"), button = h("button", { class: "btn primary" }, label);
    return h("form", { class: "lv-form", onsubmit: async (e) => {
      e.preventDefault();
      button.disabled = true;
      try { await send(); } catch (x) { errorBox(err, x.message); button.disabled = false; return; }
      forget(prefix); open.delete(prefix);
      toast(done, "ok");
      await refresh(part);
    } }, kids, err, h("div", { class: "lv-actions" }, button, close ? h("button", { type: "button", class: "btn", onclick: close }, "Cancel") : null));
  }
  // The button that opens a form, or the form itself.
  function opener(prefix, label, build) {
    const show = (on) => {
      if (on) open.add(prefix); else open.delete(prefix);
      draw();
      box.querySelector(on ? `[data-form="${prefix}"] :is(input, select, textarea)` : `[data-open="${prefix}"]`)?.focus();
    };
    return open.has(prefix) ? h("div", { "data-form": prefix }, build(() => show(false)))
      : h("div", { class: "lv-actions" }, h("button", { type: "button", class: "btn", "data-open": prefix, "aria-expanded": "false", onclick: () => show(true) }, svg("plus"), label));
  }
  const card = (id, title, ...kids) => h("section", { class: "card lv", "aria-labelledby": `pf-${id}` }, h("h2", { id: `pf-${id}`, tabindex: "-1" }, title), ...kids);
  const more = (key, label, kids) => h("details", { class: "pf-more", open: open.has(key), ontoggle: (e) => { if (e.currentTarget.open) open.add(key); else open.delete(key); } },
    h("summary", {}, label), kids);

  const who = () => d.person.name.split(" ")[0];
  const deciding = () => d.hr && !d.own;                                        // nobody decides about themselves
  const forPerson = (body) => (d.own ? body : { ...body, user_id: d.person.id });
  const rulesMet = () => `${d.promotion.rules.filter((r) => r.ok).length} of ${plural(d.promotion.rules.length, "rule")} met`;

  function draw() {
    const p = d.person, pr = d.promotion;
    const about = [p.team, p.city].filter(Boolean).join(", ");
    const jump = h("button", { type: "button", class: "btn", onclick: () => {
      const at = box.querySelector("#pf-promotion");
      at.scrollIntoView({ block: "start", behavior: still() ? "auto" : "smooth" });
      at.focus({ preventScroll: true });
    } }, "See promotion");
    const seesScore = !!d.score;                                                // the score and the checks are for HR and project leaders
    const grade = `Grade ${pr.grade || "not set"}.${pr.open ? ` A promotion to ${pr.open.to_grade} is waiting for HR.` : pr.next_grade && seesScore ? ` ${rulesMet()} for ${pr.next_grade}.` : ""}`;
    box.replaceChildren(...[
      back ? h("div", {}, h("button", { type: "button", class: "btn", onclick: back }, "Back to all people")) : null,
      h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", { id: "pf-top", tabindex: "-1" }, back ? p.name : seesScore ? "Performance" : "Goals"),
        h("p", {}, back ? `${about ? `${about}. ` : ""}${p.joined ? `Joined ${date(p.joined)}. ` : ""}${grade}` : seesScore ? `${grade} HR sees this same page about you.` : `${grade} Your goals, your work updates and your messages with HR. Your daily tasks are under Tasks.`)), jump),
      seesScore ? score() : null, working(), goals(), seesScore ? checks() : null, promotion(), seesScore ? forecast() : null, thanks(), chat(), privacy()].filter(Boolean));
    const log = box.querySelector(".pf-chat");
    if (log) log.scrollTop = log.scrollHeight;
  }

  // 1. The score, its parts and the last six months
  function score() {
    const s = d.score;
    return card("score", "Score", h("div", { class: "pf-score" },
      h("div", { class: "pf-stack" },
        s.ready ? h("div", {}, h("p", { class: "pf-num" }, h("b", {}, s.score), h("span", {}, "out of 100")),
          h("p", { class: "muted" }, `The likely range is ${s.low} to ${s.high}. It gets narrower as more work is checked.`))
          : h("div", {}, h("p", {}, h("b", {}, "There is no score yet.")), s.missing.length ? h("p", { class: "muted" }, "Still needed:") : null,
            h("ul", { class: "pf-plain" }, s.missing.map((m) => h("li", {}, m)))),
        h("ul", { class: "pf-rows" }, s.parts.map((x) => h("li", {},
          h("div", { class: "pf-line-h" }, h("b", {}, x.label), h("span", { class: "num" }, empty(x.points) ? `Counts for ${x.weight} points` : `${x.points} of ${x.weight} points`)),
          empty(x.points) ? null : h("div", { class: "pf-track", "aria-hidden": "true" }, h("div", { style: { width: `${Math.max(0, Math.min(100, 100 * x.points / x.weight))}%` } })),
          h("p", { class: "muted" }, x.how)))),
        note(`Counts the last ${d.window_days} days. Approved leave never lowers it.`)),
      h("figure", { class: "pf-trend" }, h("figcaption", {}, "Last six months"),
        d.trend.some((t) => !empty(t.score)) ? trendLine(d.trend) : h("p", { class: "muted" }, "The line starts with the first score."))));
  }

  // 2. What the person is working on now
  function working() {
    const now = d.now, older = newest(d.checkins).filter((c) => !now || c.at !== now.at);
    const says = (c) => [h("p", {}, c.working_on), c.blocked ? h("p", {}, h("b", {}, "Blocked: "), c.blocked) : null];
    const write = (close) => {
      const on = keep("now.on", area({ required: true, maxlength: 300 })), blocked = keep("now.blocked", input({ maxlength: 300 }));
      return form("now", "now.", [field("What are you working on now?", on), field("Is anything blocking you? (optional)", blocked, "HR sees this and can help.")], "Save update", "Update saved",
        () => api.post("/api/performance/checkins", { working_on: on.value, blocked: blocked.value.trim() || null }), close);
    };
    return card("now", "Working on now",
      now ? h("div", { class: "pf-said" }, says(now), now.blocked ? null : note("Nothing is blocked."), note(`Written on ${dateTime(now.at)}.`))
        : h("p", { class: "muted" }, d.own ? "No update yet. One line a week is enough." : `${who()} has not written an update yet.`),
      d.own ? opener("now.", now ? "Update" : "Write your first update", write) : null,
      older.length ? more("older-updates", `Earlier updates (${older.length})`, h("ul", { class: "pf-rows" }, older.map((c) => h("li", {}, says(c), note(dateTime(c.at)))))) : null);
  }

  // 3. Goals
  const due = (g) => g.due_moved_to || g.due_on;
  function goals() {
    const byDue = (a, b) => (due(a) < due(b) ? -1 : 1);
    const active = d.goals.filter((g) => ["proposed", "open", "sent"].includes(g.status)).sort(byDue);
    const past = d.goals.filter((g) => !active.includes(g)).sort((a, b) => byDue(b, a));
    return card("goals", "Goals",
      active.length ? h("ul", { class: "pf-rows" }, active.map(goal)) : h("p", { class: "muted" }, d.own ? "No open goals. Propose one and HR agrees to it." : "No open goals."),
      d.own || deciding() ? opener("goal.", d.own ? "Propose a goal" : "Add a goal", goalForm) : null,
      past.length ? more("past-goals", `Finished and closed goals (${past.length})`, h("ul", { class: "pf-rows" }, past.map(goal))) : null);
  }

  function goal(g) {
    const amount = `${g.actual ?? 0} of ${g.target} ${g.unit}`, share = Math.round(g.progress);
    const facts = [due(g) !== g.due_on ? `Due ${date(due(g))}, moved from ${date(g.due_on)} because of approved leave.` : `Due ${date(g.due_on)}.`,
      g.sent_on ? `Sent on ${date(g.sent_on)}.` : "", `Weight ${g.weight} of 5.`,
      empty(g.confidence) ? "" : `${d.own ? "You were" : `${who()} was`} ${g.confidence}% sure of finishing on time.`,
      g.decided_by ? `Last decided by ${g.decided_by}.` : ""].filter(Boolean).join(" ");
    const path = `/api/performance/goals/${g.id}`;
    const decide = (action, body = {}) => api.post(`${path}/decision`, { action, ...body });
    const act = (label, run, kind = "") => h("button", { type: "button", class: `btn sm ${kind}`, "aria-label": `${label}: ${g.title}`, onclick: run }, label);
    const withNote = (label, title, action, done, kind = "danger solid") => act(label, () => {
      const why = area({ required: true, rows: 3, maxlength: 300 });
      return dialog("goals", done, { title, lead: g.title, fields: [field("Reason", why, `${who()} can read this.`)], ok: label, kind, send: () => decide(action, { note: why.value }) });
    });
    const can = g.can || {}, buttons = [];
    if (can.edit) buttons.push(act("Update progress", () => {
      const actual = amountInput({ min: 0, value: g.actual ?? 0 });
      const sure = d.today <= due(g) ? sureInput(g.confidence) : null;           // a guess after the date would not be a guess
      return dialog("goals", "Progress saved", { title: "Update progress", lead: g.title, ok: "Save progress",
        fields: [field(`Done so far, out of ${g.target} ${g.unit}`, actual), sure ? sureField(sure) : null].filter(Boolean),
        send: () => api.post(`${path}/progress`, { actual: Number(actual.value), ...(sure?.value ? { confidence: Number(sure.value) } : {}) }) });
    }));
    if (can.send) buttons.push(act("Send to HR", () => dialog("goals", "Goal sent to HR", { title: "Send this goal to HR?", ok: "Send to HR",
      lead: `${g.title}: ${amount}. HR checks it and confirms. If the number is old, update the progress first.`, send: () => api.post(`${path}/send`) }), "primary"));
    if (can.decide && g.status === "proposed") buttons.push(
      act("Agree", () => dialog("goals", "Goal agreed", { title: "Agree to this goal?", ok: "Agree", lead: `${g.title}: ${g.target} ${g.unit} by ${date(due(g))}, weight ${g.weight} of 5.`, send: () => decide("agree") }), "primary"),
      withNote("Decline", "Decline this goal?", "decline", "Goal declined"));
    if (can.decide && g.status === "sent") buttons.push(
      act("Confirm", () => {
        const actual = amountInput({ min: 0, value: g.actual ?? 0 });
        return dialog("goals", "Goal confirmed", { title: "Confirm this goal?", ok: "Confirm", lead: `${g.title}. It then counts in the score.`,
          fields: [field(`Finished, out of ${g.target} ${g.unit}`, actual, "Change it only if you checked and the number is different.")], send: () => decide("confirm", { actual: Number(actual.value) }) });
      }, "primary"),
      withNote("Send back", "Send this goal back?", "return", "Goal sent back", "primary"));
    if (can.drop && g.status !== "proposed") buttons.push(withNote("Drop", "Drop this goal? It will not count in the score.", "drop", "Goal dropped"));
    return h("li", {},
      h("div", { class: "pf-line-h" }, h("b", {}, g.title), h("span", { class: "pf-state" }, g.late ? badge(g.status === "open" ? "Past its date" : "Sent late", g.status === "open") : null, badge(GOAL[g.status] || g.status))),
      g.detail ? h("p", {}, g.detail) : null,
      h("div", { class: "pf-progress" }, h("div", { class: "pf-track", "aria-hidden": "true" }, h("div", { style: { width: `${Math.max(0, Math.min(100, share))}%` } })),
        h("span", { class: "num" }, `${amount} (${share}%)`)),
      note(facts), g.note ? h("p", {}, h("b", {}, "HR's note: "), g.note) : null,
      buttons.length ? h("div", { class: "lv-actions" }, buttons) : null);
  }

  function goalForm(close) {
    const title = keep("goal.title", input({ required: true, minlength: 3, maxlength: 160 }));
    const detail = keep("goal.detail", area());
    const target = keep("goal.target", amountInput({ min: 0.01 }));
    const unit = keep("goal.unit", input({ required: true, maxlength: 40 }));
    const by = keep("goal.due", input({ type: "date", required: true, min: d.today }));
    const weight = keep("goal.weight", h("select", { class: "input" }, WEIGHTS.map(([v, l]) => h("option", { value: v, selected: v === 3 }, l))));
    const sure = d.own ? keep("goal.sure", sureInput()) : null;
    return form("goals", "goal.", [field("Goal", title, "Something you can count, for example: check 200 claims."), field("More detail (optional)", detail),
      h("div", { class: "pf-fields" }, field("Target number", target), field("Counted in", unit, "For example: claims."), field("Finish by", by), field("Weight", weight)), sure ? sureField(sure) : null],
    d.own ? "Send to HR to agree" : "Add goal", d.own ? "Goal sent to HR" : "Goal added", () => api.post("/api/performance/goals", forPerson({
      title: title.value, detail: detail.value.trim(), target: Number(target.value), unit: unit.value, due_on: by.value, weight: Number(weight.value),
      ...(sure?.value ? { confidence: Number(sure.value) } : {}) })), close);
  }

  // 4. Checked work
  function checks() {
    const first = d.checks.slice(0, 5), rest = d.checks.slice(5);
    return card("checks", "Checked work",
      first.length ? h("ul", { class: "pf-rows" }, first.map(check)) : h("p", { class: "muted" }, "Nothing has been checked yet. HR checks samples of finished work and writes down how many were right."),
      deciding() ? opener("check.", "Record checked work", checkForm) : null,
      rest.length ? more("older-checks", `More checks (${rest.length})`, h("ul", { class: "pf-rows" }, rest.map(check))) : null);
  }

  function check(c) {
    const about = d.goals.find((g) => g.id === c.goal_id), right = c.items - c.errors, can = c.can || {};
    const button = (label, run) => h("button", { type: "button", class: "btn sm", "aria-label": `${label}: ${c.what}`, onclick: run }, label);
    return h("li", {},
      h("div", { class: "pf-line-h" }, h("b", {}, c.what), h("span", { class: "num" }, `${right} of ${c.items} right (${Math.round(100 * right / c.items)}%)`)),
      c.void ? h("p", {}, "HR took this check out. It does not count.") : c.paused ? h("p", {}, h("b", {}, "Not counted until HR answers.")) : null,
      note(`Checked by ${c.checked_by} on ${date(c.checked_on)}.`, about ? ` For the goal: ${about.title}.` : ""),
      c.note ? h("p", {}, h("b", {}, "Note: "), c.note) : null,
      c.question ? h("div", { class: "pf-said" }, h("p", {}, h("b", {}, d.own ? "Your question: " : `${who()}'s question: `), c.question),
        c.answer ? h("p", {}, h("b", {}, "HR's answer: "), c.answer) : null) : null,
      can.question || can.answer ? h("div", { class: "lv-actions" },
        can.question ? button("Question this", () => {
          const text = area({ required: true, rows: 3 });
          return dialog("checks", "Question sent to HR", { title: "Question this check", ok: "Send question", fields: [field("What is wrong with it?", text)],
            lead: `${c.what}: ${plural(c.errors, "error")} in ${plural(c.items, "item")}. It is not counted until HR answers. You can ask once, so say what looks wrong.`,
            send: () => api.post(`/api/performance/checks/${c.id}/question`, { text: text.value }) });
        }) : null,
        can.answer ? button("Answer", () => {
          const text = area({ required: true, rows: 3 });
          let out = false;
          return dialog("checks", "Answer saved", { title: "Answer the question", ok: "Save answer", lead: c.question, fields: [field("Your answer", text, `${who()} can read this. The check counts again after your answer, unless you take it out.`),
            switchEl("Take this check out of the score", false, (on) => { out = on; })], send: () => api.post(`/api/performance/checks/${c.id}/answer`, { text: text.value, void: out }) });
        }) : null) : null);
  }

  function checkForm(close) {
    const what = keep("check.what", input({ required: true, minlength: 3, maxlength: 160 }));
    const items = keep("check.items", wholeInput({ min: 1, max: 100000, required: true }));
    const errors = keep("check.errors", wholeInput({ min: 0, required: true, max: drafts["check.items"] || null }));
    items.addEventListener("input", () => { errors.max = items.value; });
    const on = keep("check.on", input({ type: "date", required: true, max: d.today, value: d.today }));
    const goalPick = keep("check.goal", h("select", { class: "input" }, h("option", { value: "" }, "No goal"),
      d.goals.filter((g) => ["open", "sent", "done"].includes(g.status)).map((g) => h("option", { value: g.id }, g.title))));
    const text = keep("check.note", area());
    return form("checks", "check.", [field("What did you check?", what, "For example: claims checked in December."),
      h("div", { class: "pf-fields" }, field("Items checked", items), field("Items with an error", errors), field("Checked on", on), field("Goal (optional)", goalPick)),
      field("Note (optional)", text, `${who()} can read this and can question the check.`)], "Save check", "Check saved",
    () => api.post("/api/performance/checks", { user_id: d.person.id, goal_id: goalPick.value ? Number(goalPick.value) : null, what: what.value,
      items: Number(items.value), errors: Number(errors.value), checked_on: on.value, note: text.value.trim() }), close);
  }

  // 5. Promotion
  function promotion() {
    const p = d.promotion, o = p.open;
    const value = (v) => (empty(v) ? "nothing yet" : v);
    const start = () => {
      const why = area({ required: true, minlength: 3, rows: 3 });
      return dialog("promotion", d.own ? "Request sent to HR" : "Promotion started", { title: `${d.own ? "Ask for promotion" : "Start a promotion"} to ${p.next_grade}`, ok: d.own ? "Send to HR" : "Start promotion",
        lead: !d.score ? "HR looks at your work and decides." : p.ready ? "All the rules are met. HR still decides." : `${rulesMet()}. ${d.own ? "You can still ask" : "You can still start it"}. HR decides.`,
        fields: [field(d.own ? "Why are you ready for the next grade?" : "Why this promotion?", why, d.own ? "HR reads this." : `${who()} can read this.`)],
        send: () => api.post("/api/performance/promotion", forPerson({ note: why.value })) });
    };
    const decide = (status) => {
      const yes = status === "approved", why = area({ required: true, minlength: 3, rows: 3 }), now = p.grade || "not set";
      return dialog("promotion", yes ? `${d.person.name} is now ${o.to_grade}` : "Promotion not approved", { title: yes ? `Promote ${d.person.name} to ${o.to_grade}?` : "Do not approve this promotion?",
        lead: yes ? `The grade changes from ${now} to ${o.to_grade} at once. ${who()}'s policy limits change with the grade, so new claims and answers use the limits for ${o.to_grade}.`
          : `The grade stays ${now}. Policy limits change with the grade, so ${who()}'s limits stay the same too.`,
        fields: [field("Reason", why, `${who()} can read this. It stays in the history.`)], ok: yes ? "Approve promotion" : "Do not approve", kind: yes ? "primary" : "danger solid",
        send: () => api.post(`/api/performance/promotion/${o.id}/decision`, { status, note: why.value }) });
    };
    const SAID = { approved: "approved", rejected: "not approved" };
    return card("promotion", "Promotion",
      h("dl", { class: "pf-grades" }, h("div", {}, h("dt", {}, "Grade now"), h("dd", {}, p.grade || "Not set")),
        h("div", {}, h("dt", {}, "Next grade"), h("dd", {}, p.next_grade || (p.grade ? "This is the highest grade" : "HR sets the first grade")))),
      o ? h("div", { class: "pf-said" }, h("p", {}, h("b", {}, `Promotion to ${o.to_grade} is waiting for HR.`)),
        h("p", {}, o.note), note(`${o.by_employee ? (d.own ? "You asked" : `${who()} asked`) : "HR started it"} on ${date(o.at)}.`),
        o.can_decide ? h("div", { class: "lv-actions" }, h("button", { type: "button", class: "btn primary", onclick: () => decide("approved") }, "Approve"),
          h("button", { type: "button", class: "btn danger", onclick: () => decide("rejected") }, "Do not approve")) : d.hr && d.own ? note("Another person in HR decides this.") : null) : null,
      p.next_grade && p.rules.length ? h("div", { class: "pf-stack" }, h("p", {}, p.ready ? `All the rules for ${p.next_grade} are met. HR still decides.` : `${rulesMet()} for ${p.next_grade}.`),
        h("ul", { class: "pf-rows pf-rules" }, p.rules.map((r) => h("li", {}, h("b", {}, r.label), h("span", {}, `Need ${value(r.need)}`), h("span", {}, `Have ${value(r.have)}`), h("span", {}, r.ok ? "Met" : "Not yet"))))) : null,
      !o && p.next_grade && (d.own || deciding()) ? h("div", { class: "lv-actions" }, h("button", { type: "button", class: "btn primary", onclick: start }, d.own ? "Ask for promotion" : "Start a promotion")) : null,
      h("div", { class: "pf-stack" }, h("p", {}, h("b", {}, "History")),
        p.history.length ? h("ul", { class: "pf-rows pf-history" }, newest(p.history).map((x) => h("li", {}, h("span", { class: "muted" }, date(x.at)),
          h("div", {}, h("p", {}, h("b", {}, `${x.from_grade || "No grade"} to ${x.to_grade}`), `, ${SAID[x.status] || x.status}`), x.note ? h("p", {}, x.note) : null, x.by ? note(`Decided by ${x.by}.`) : null))))
          : h("p", { class: "muted" }, "No promotions yet. Every decision is kept here with its date and reason.")));
  }

  // 6. Prediction, thanks, the shared chat, and what is not measured
  function forecast() {
    const f = d.score.forecast, gap = f ? f.stated - f.happened : 0;
    return card("forecast", d.own ? "How well you predict" : `How well ${who()} predicts`,
      f ? h("p", {}, `Over ${plural(f.n, "goal")}, ${d.own ? "you were" : `${who()} was`} ${f.stated}% sure on average, and ${f.happened}% were finished on time. `,
        gap >= 10 ? "The guesses are often too sure." : gap <= -10 ? "More gets done on time than expected." : "The guesses are close to what happens.")
        : h("p", { class: "muted" }, "This shows after 3 goals that have a guess about finishing on time."),
      f ? note(`Prediction error: ${Number(f.brier).toFixed(2)}. 0 is perfect, and always saying 50% gives 0.25.`) : null,
      note("This is never part of the score. It helps with planning."));
  }

  function thanks() {
    const give = (close) => {
      const to = h("select", { class: "input", required: true }, h("option", { value: "" }, "Loading…"));
      const text = keep("thanks.text", area({ required: true, maxlength: 300 }));
      api.get("/api/performance/people-list").then((people) => {
        clear(to).append(h("option", { value: "" }, "Choose a colleague"), ...people.map((x) => h("option", { value: x.id }, x.team ? `${x.name}, ${x.team}` : x.name)));
        keep("thanks.to", to);
      }).catch((e) => toast(e.message, "bad"));
      return form("thanks", "thanks.", [field("Who helped you?", to), field("What did they do?", text, "They and HR can read this.")], "Send thanks", "Thanks sent",
        () => api.post("/api/performance/thanks", { user_id: Number(to.value), text: text.value }), close);
    };
    return card("thanks", "Thanks from colleagues",
      d.thanks.length ? h("ul", { class: "pf-rows" }, newest(d.thanks).map((t) => h("li", {}, h("p", {}, t.text), note(`${t.from}, ${date(t.at)}`)))) : h("p", { class: "muted" }, "No thanks yet."),
      d.own ? opener("thanks.", "Thank a colleague", give) : null);
  }

  function chat() {
    const text = keep("chat.text", area({ required: true }));
    const rows = newest(d.messages).reverse();
    return card("chat", d.own ? "Chat with HR" : `Chat with ${who()}`,
      note(d.own ? "Only you and HR can read this." : `Only ${who()} and HR can read this.`),
      rows.length ? h("ul", { class: "pf-chat", tabindex: "0", "aria-label": "Messages" }, rows.map((m) => h("li", { class: m.mine ? "mine" : "" },
        note(`${m.mine ? "You" : m.from}${m.hr && !m.mine ? ", HR" : ""}, ${dateTime(m.at)}`), h("p", {}, m.text)))) : h("p", { class: "muted" }, "No messages yet."),
      form("chat", "chat.", [field("Message", text)], "Send message", "Message sent", () => api.post("/api/performance/messages", forPerson({ text: text.value }))));
  }

  function privacy() {
    return h("div", { class: "pf-two" },
      card("not", "What is not measured", h("ul", { class: "pf-plain" }, d.not_measured.map((x) => h("li", {}, x)))),
      card("seen", "Who in HR opened this page", d.viewed.length ? h("ul", { class: "pf-plain" }, newest(d.viewed).map((v) => h("li", {}, `${v.by}, ${date(v.at)}`)))
        : h("p", { class: "muted" }, "Nobody in HR has opened it yet.")));
  }

  await reload();
}

// ---------------------------------------------------------------- employee: the Performance section
export async function mountPerformance(root) {
  const box = h("div", { class: "lv-page pf-page" }, loader());
  clear(root).append(box);
  await personPage(box, { load: () => api.get("/api/performance/me") });
}

// ---------------------------------------------------------------- HR: everyone, and one person at a time
const byName = (a, b) => a.name.localeCompare(b.name);
const SORTS = {
  attention: ["Needs attention first", (a, b) => (b.attention.length > 0) - (a.attention.length > 0) || byName(a, b)],
  name: ["Name", byName],
  team: ["Team", (a, b) => (a.team || "").localeCompare(b.team || "") || byName(a, b)],
  high: ["Score, highest first", (a, b) => (b.score ?? -1) - (a.score ?? -1) || byName(a, b)],
  low: ["Score, lowest first", (a, b) => (a.score ?? 101) - (b.score ?? 101) || byName(a, b)],      // no score yet: at the end both ways
  overdue: ["Most goals past their date", (a, b) => b.overdue - a.overdue || byName(a, b)],
};

// A table that turns into a list of labelled lines where there is no room for its columns.
function table(heads, rows, label) {
  return h("table", { class: "table pf-table", "aria-label": label }, h("thead", {}, h("tr", {}, heads.map((x) => h("th", { scope: "col" }, x)))), h("tbody", {}, rows));
}
const cells = (heads, values) => values.map((v, i) => h("td", { "data-label": heads[i] }, h("div", {}, v)));

export async function mountPerformanceAdmin(root, onChange) {
  const page = h("div", { class: "lv-page pf-page" });
  root.append(page);
  const view = { sort: "attention", team: "", attention: false, rules: false };
  let turn = 0;                                                                  // a slow answer never replaces a newer page

  async function people(from) {
    const mine = ++turn;
    const [d, rules, desk] = await Promise.all(["team", "rules", "hr-desk"].map((x) => api.get(`/api/performance/${x}`)));
    if (mine !== turn) return;
    const w = d.waiting, waiting = [["goals", "goal"], ["questions", "question"], ["promotions", "promotion"]].filter(([k]) => w[k]).map(([k, one]) => plural(w[k], one));
    const teams = [...new Set(d.people.map((p) => p.team).filter(Boolean))].sort();
    if (!teams.includes(view.team)) view.team = "";
    const pick = (label, key, options) => {
      const el = h("select", { class: "input", onchange: () => { view[key] = el.value; list(); } }, options.map(([v, l]) => h("option", { value: v }, l)));
      el.value = view[key];
      return field(label, el);
    };
    const HEADS = ["Person", "Score", "Accuracy", "Goals", "Working on now", "Promotion", "Needs attention"];
    const count = h("p", { class: "small muted", role: "status" }), slot = h("div");

    function list() {
      const rows = d.people.filter((p) => (!view.team || p.team === view.team) && (!view.attention || p.attention.length)).sort(SORTS[view.sort][1]);
      const all = plural(d.people.length, "person", "people");
      count.textContent = rows.length === d.people.length ? all : `${rows.length} of ${all}`;
      slot.replaceChildren(rows.length ? table(HEADS, rows.map(row), "People") : h("p", { class: "empty" }, d.people.length ? "Nobody matches these choices." : "No employees yet."));
    }

    function row(p) {
      const now = typeof p.now === "string" ? { working_on: p.now } : p.now;
      const quiet = (text) => h("span", { class: "muted" }, text);
      return h("tr", { class: "click", onclick: () => person(p.id) }, cells(HEADS, [
        [h("button", { type: "button", class: "pf-name", "data-person": p.id }, p.name), note([p.team, p.grade].filter(Boolean).join(", "))],
        p.ready ? [h("b", { class: "num" }, p.score), note(`likely ${p.low} to ${p.high}`)] : quiet("Not ready yet"),
        empty(p.accuracy) ? quiet("Nothing checked yet") : `${p.accuracy}%`,
        [`${p.goals_done} confirmed`, p.overdue ? h("p", {}, h("b", {}, `${p.overdue} past the date`)) : null],
        now ? [now.working_on, now.blocked ? h("p", {}, h("b", {}, "Blocked: "), now.blocked) : null] : quiet("No update yet"),
        p.promotion_open ? "Waiting for HR" : p.promotion_ready ? "Meets the rules" : quiet("Not yet"),
        p.attention.length ? h("ul", { class: "pf-plain" }, p.attention.map((x) => h("li", {}, x))) : quiet("Nothing")]));
    }

    const rulesSlot = h("div", { id: "pf-rules-slot" });
    const toggle = h("button", { type: "button", class: "btn", "aria-controls": "pf-rules-slot", onclick: () => { view.rules = !view.rules; drawRules(); if (view.rules) rulesSlot.querySelector("input").focus(); } }, svg("sliders"), "Rules");
    function drawRules() {
      const close = () => { view.rules = false; drawRules(); toggle.focus(); };
      toggle.setAttribute("aria-expanded", String(view.rules));
      rulesSlot.hidden = !view.rules;
      rulesSlot.replaceChildren(...(view.rules ? [rulesCard(rules, close, async () => { view.rules = false; await people(); page.querySelector("[aria-controls]")?.focus(); })] : []));
    }

    page.replaceChildren(
      h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Performance"),
        h("p", {}, waiting.length ? `Waiting for HR: ${waiting.join(", ")}. ` : "Nothing is waiting for HR. ", "Choose a person to see the same page they see. Scores come from agreed goals, checked work and dates only.")), toggle),
      rulesSlot,
      h("section", { class: "card lv", "aria-label": "People" },
        h("div", { class: "pf-filters" }, pick("Team", "team", [["", "All teams"], ...teams.map((t) => [t, t])]), pick("Sort by", "sort", Object.entries(SORTS).map(([v, [l]]) => [v, l])),
          switchEl("Needs attention only", view.attention, (on) => { view.attention = on; list(); })),
        count, slot),
      h("section", { class: "card lv", "aria-labelledby": "pf-teams" }, h("h2", { id: "pf-teams" }, "Teams"),
        d.teams.length ? h("ul", { class: "pf-rows" }, d.teams.map((t) => h("li", { class: "pf-line-h" }, h("b", {}, t.team || "No team"),
          h("span", {}, empty(t.average) ? "No average yet" : `Average ${t.average}`, h("span", { class: "muted" }, `, ${t.scored} of ${plural(t.people, "person", "people")} with a score`))))) : h("p", { class: "muted" }, "No teams yet."),
        h("div", { class: "pf-said" }, h("p", {}, h("b", {}, "Is it fair? "), d.fairness.text))),
      deskCard(desk));
    list(); drawRules();
    if (from) page.querySelector(`[data-person="${from}"]`)?.focus();             // back from a person: the reader is where they were
    onChange?.();
  }

  async function person(id) {
    const mine = ++turn;
    const box = h("div", { class: "lv-page pf-page" }, loader());
    page.replaceChildren(box);
    window.scrollTo({ top: 0 });
    const back = () => { page.replaceChildren(loader()); people(id).catch(failed); };
    try {
      await personPage(box, { load: () => api.get(`/api/performance/people/${id}`), back, changed: onChange });
      if (mine === turn) box.querySelector("#pf-top").focus({ preventScroll: true });
    } catch (e) { if (mine === turn) failed(e); }
  }

  function failed(e) {
    page.replaceChildren(h("div", { class: "alert bad", role: "alert" }, e.message),
      h("div", {}, h("button", { type: "button", class: "btn", onclick: () => { page.replaceChildren(loader()); people().catch(failed); } }, "Show all people")));
  }

  await people();
}

// How quickly HR answers, for HR as a whole and never for one person in it.
function deskCard(desk) {
  const HEADS = ["What people sent", "Answered", "Usual time", "Within 2 days", "Waiting now", "Oldest waiting"];
  const time = (x) => (empty(x) ? "Too few to say" : x < 1 ? "Under 1 hour" : x < 48 ? plural(Math.round(x), "hour") : plural(Math.round(x / 24), "day"));
  const age = (x) => (empty(x) ? "None" : x < 1 ? "Today" : plural(x, "day"));
  return h("section", { class: "card lv", "aria-labelledby": "pf-desk" }, h("h2", { id: "pf-desk" }, "How quickly HR answers"),
    h("p", { class: "muted" }, `The last ${desk.days} days, for HR as a whole. The usual time is the middle one: half were answered faster.`),
    table(HEADS, desk.rows.map((r) => h("tr", {}, cells(HEADS, [h("b", {}, r.label), r.answered, time(r.median_hours),
      empty(r.within_2_days) ? "None answered yet" : `${r.within_2_days}%`, r.waiting, age(r.oldest_waiting_days)]))), "How quickly HR answers"));
}

function rulesCard(r, close, saved) {
  const p = r.promotion;
  const FIELDS = [["window_days", "Days that count", "Work from this many past days.", r.window_days, 30, 365], ["min_goals", "Confirmed goals needed", "Before a score is shown.", r.min_goals, 1, 20],
    ["min_items", "Checked items needed", "Before a score is shown.", r.min_items, 1, 1000], ["min_score", "Score for promotion", "Out of 100.", p.min_score, 0, 100],
    ["min_accuracy", "Accuracy for promotion", "A percentage.", p.min_accuracy, 0, 100], ["min_months", "Months in the grade", "Since the last promotion, or since joining.", p.min_months, 0, 60]];
  const box = Object.fromEntries(FIELDS.map(([k, , , value, min, max]) => [k, wholeInput({ required: true, value, min, max })]));
  const val = (k) => Number(box[k].value), err = h("div"), save = h("button", { class: "btn primary" }, "Save rules");
  return h("section", { class: "card lv", "aria-label": "Rules" }, h("h2", {}, "Rules"),
    h("p", { class: "muted" }, "The same rules count for everyone, and employees see them on their page. Meeting them does not promote anyone: HR decides."),
    h("form", { class: "lv-form", onsubmit: async (e) => {
      e.preventDefault();
      save.disabled = true;
      try {
        await api.put("/api/performance/rules", { window_days: val("window_days"), min_goals: val("min_goals"), min_items: val("min_items"),
          promotion: { min_score: val("min_score"), min_accuracy: val("min_accuracy"), min_months: val("min_months") } });
      } catch (x) { errorBox(err, x.message); save.disabled = false; return; }
      toast("Rules saved", "ok");
      await saved().catch((x) => toast(x.message, "bad"));
    } }, h("div", { class: "pf-fields three" }, FIELDS.map(([k, label, hint]) => field(label, box[k], hint))), err,
    h("div", { class: "lv-actions" }, save, h("button", { type: "button", class: "btn", onclick: close }, "Cancel"))));
}
