// Projects and tasks. An employee sees today's tasks and their projects. A project leader also gives tasks and reviews
// finished ones. HR creates the projects, names the leaders and reads the report by team, shift, project and person.
// No model is involved, and everything people typed is rendered as text, never as HTML.
import { api, clear, errorBox, field, h, loader, modal, svg, toast } from "./core.js";

const DAY = { day: "numeric", month: "short" };
const day = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", DAY);
const stamp = (iso) => (iso ? new Date(iso).toLocaleString("en-IN", { ...DAY, hour: "2-digit", minute: "2-digit" }) : "");
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const nice = (n) => Number(n).toLocaleString("en-IN", { maximumFractionDigits: 1 });
const pct = (v) => (v === null || v === undefined ? "–" : `${v}%`);
const input = (attrs) => h("input", { class: "input", ...attrs });
const area = (attrs) => h("textarea", { class: "input", rows: 3, maxlength: 1000, ...attrs });
const select = (attrs, options) => h("select", { class: "input", ...attrs }, options.map(([value, label, selected]) => h("option", { value, selected: !!selected }, label)));
const card = (title, ...kids) => h("section", { class: "card lv" }, title ? h("h2", {}, title) : null, ...kids);
const empty = (text) => h("p", { class: "muted" }, text);
const STATUS = { assigned: "Not started", started: "In progress", done: "Waiting for review", reviewed: "Reviewed" };

function table(heads, rows, label) {
  return h("table", { class: "table pf-table", "aria-label": label }, h("thead", {}, h("tr", {}, heads.map((x) => h("th", { scope: "col" }, x)))), h("tbody", {}, rows));
}
const cells = (heads, values) => values.map((v, i) => h("td", { "data-label": heads[i] }, h("div", {}, v)));

// A dialog with fields. `send` returns nothing on success; a failure stays in the dialog with its message.
async function ask({ title, lead, fields, ok, send, extra = [] }) {
  const err = h("div");
  const run = (fn) => async () => { try { await fn(); return true; } catch (e) { errorBox(err, e.message); return false; } };
  return modal({ title, wide: true, body: [lead ? h("p", { class: "muted" }, lead) : null, ...fields, err],
    actions: [{ label: "Cancel", value: null }, ...extra.map((x) => ({ label: x.label, onClick: run(x.send) })),
      { label: ok, kind: "primary", submit: true, onClick: run(send) }] });
}
const need = (el, message) => { if (!el.value.trim()) { el.focus(); throw new Error(message); } return el.value.trim(); };

// ---------------------------------------------------------------- one task, as a line
function taskLine(t, data, refresh, { showPerson = false } = {}) {
  const act = async (label, done, send) => { try { await send(); toast(done, "ok"); await refresh(); } catch (e) { toast(e.message, "bad"); } };
  const finish = async () => {
    const note = area({ placeholder: "Optional: what you did, or where the work is" });
    if (await ask({ title: `Mark done: ${t.title}`, fields: [field("Note for the reviewer", note)], ok: "Mark done",
      send: () => api.post(`/api/projects/tasks/${t.id}/done`, { note: note.value }) })) { toast("Marked done", "ok"); await refresh(); }
  };
  const review = async () => {
    const picks = Object.entries(data.criteria).map(([key, label]) => [key, label,
      select({ "aria-label": label }, [["", "Choose"], ...Object.entries(data.marks)])]);
    const note = area({ placeholder: "A few words the person will read" });
    const body = () => {
      const out = { note: need(note, "Please write a few words for the person") };
      for (const [key, label, el] of picks) { if (!el.value) { el.focus(); throw new Error(`Choose a mark for: ${label}`); } out[key] = el.value; }
      return out;
    };
    const res = await ask({ title: `Review: ${t.title}`,
      lead: `${t.person}. Due ${day(t.due_on)} ${t.due_time}. Marked done ${stamp(t.done_at)}${t.late ? ", after the due time" : ", on time"}.${t.done_note ? ` Their note: ${t.done_note}` : ""}`,
      fields: [h("div", { class: "pf-fields three" }, picks.map(([, label, el]) => field(label, el))), field("Your review", note)], ok: "Save review",
      send: () => api.post(`/api/projects/tasks/${t.id}/review`, body()),
      extra: [{ label: "Send back to finish", send: () => api.post(`/api/projects/tasks/${t.id}/review`, { back: true, note: need(note, "Please write what is missing") }) }] });
    if (res) { toast("Saved", "ok"); await refresh(); }
  };
  const marks = t.marks ? Object.entries(data.criteria).map(([k, label]) => `${label}: ${data.marks[t.marks[k]] || "–"}`).join(". ") : null;
  return h("li", { class: "tk-task" },
    h("div", { class: "pf-line-h" },
      h("b", {}, t.title),
      h("span", { class: "num" }, `Due ${day(t.due_on)}, ${t.due_time}`)),
    h("div", { class: "pf-state muted" },
      showPerson ? h("span", {}, t.person) : h("span", {}, t.project),
      h("span", { class: t.late && t.status !== "reviewed" ? "tk-late" : "" }, t.late ? (t.done_at ? `${STATUS[t.status]}. Finished late` : "Late") : STATUS[t.status]),
      t.done_at ? h("span", {}, `Done ${stamp(t.done_at)}`) : null),
    t.detail ? h("p", {}, t.detail) : null,
    t.done_note && showPerson ? h("p", { class: "muted" }, `Their note: ${t.done_note}`) : null,
    t.review_note ? h("div", { class: "pf-said" }, h("span", { class: "small muted" }, t.status === "reviewed" ? "Review" : "Sent back to finish"), h("p", {}, t.review_note),
      marks ? h("p", { class: "small muted" }, marks) : null) : null,
    t.can.start || t.can.done || t.can.review || t.can.cancel ? h("div", { class: "lv-actions" },
      t.can.start ? h("button", { type: "button", class: "btn", onclick: () => act("Start", "Started", () => api.post(`/api/projects/tasks/${t.id}/start`)) }, "Start") : null,
      t.can.done ? h("button", { type: "button", class: "btn primary", onclick: finish }, "Mark done") : null,
      t.can.review ? h("button", { type: "button", class: "btn primary", onclick: review }, "Review") : null,
      t.can.cancel ? h("button", { type: "button", class: "btn", onclick: () => act("Cancel", "Task cancelled", () => api.post(`/api/projects/tasks/${t.id}/cancel`)) }, "Cancel task") : null) : null);
}
const taskList = (tasks, data, refresh, options) => h("ul", { class: "pf-rows" }, tasks.map((t) => taskLine(t, data, refresh, options)));

// ---------------------------------------------------------------- one project
function projectCard(p, data, refresh, { people = null } = {}) {
  const shift = (m) => data.shifts[m.shift] || "No shift set";
  const give = async () => {
    const who = select({}, p.members.map((m) => [m.id, m.name]));
    const title = input({ maxlength: 200 }), detail = area({ maxlength: 2000 });
    const on = input({ type: "date", value: data.today, min: data.today }), at = input({ type: "time", value: "18:00" });
    if (await ask({ title: `Give a task in ${p.name}`, ok: "Give task",
      fields: [h("div", { class: "pf-two" }, field("For", who), field("Task", title)), field("Details", detail),
        h("div", { class: "pf-two" }, field("Due date", on), field("Due time", at, "Indian time"))],
      send: () => api.post(`/api/projects/${p.id}/tasks`, { user_id: Number(who.value), title: need(title, "Please name the task"),
        detail: detail.value, due_on: on.value, due_time: at.value }) })) { toast("Task given", "ok"); await refresh(); }
  };
  const edit = async () => {
    const name = input({ value: p.name, maxlength: 120 }), detail = area({ maxlength: 2000 });
    detail.value = p.detail || "";
    const due = input({ type: "date", value: p.due_on || "" });
    const inside = new Set(p.members.map((m) => m.id));
    const leader = select({}, people.map((u) => [u.id, `${u.name}, ${u.team}`, u.id === p.leader?.id]));
    const boxes = people.map((u) => [u.id, h("input", { type: "checkbox", checked: inside.has(u.id) })]);
    const status = select({}, [["active", "Active", p.status === "active"], ["closed", "Closed", p.status === "closed"]]);
    const tTitle = input({ value: p?.target?.title || "", maxlength: 200, placeholder: "For example: Move old bills to the new screen" });
    const tNum = input({ type: "number", min: "0", step: "any", value: p?.target?.target ?? "" }), tUnit = input({ value: p?.target?.unit || "", maxlength: 40, placeholder: "bills" });
    const tDone = input({ type: "number", min: "0", step: "any", value: p?.target?.reached ?? "" });
    const targetFields = [field("Project target", tTitle, "What the whole team must reach. Everyone in the project sees it."),
      h("div", { class: "pf-fields three" }, field("Target number", tNum), field("Counted in", tUnit), field("Reached so far", tDone))];
    const targetBody = () => (tNum.value ? { target_title: tTitle.value, target: Number(tNum.value), target_unit: tUnit.value, reached: Number(tDone.value || 0) } : {});
    if (await ask({ title: `Edit ${p.name}`, ok: "Save",
      fields: [h("div", { class: "pf-two" }, field("Project name", name), field("Finish by", due)), field("What the project is", detail), ...targetFields,
        h("div", { class: "pf-two" }, field("Leader", leader, "Gives and reviews the tasks"), field("Status", status)),
        h("fieldset", { class: "tk-pick" }, h("legend", {}, "Members"), people.map((u, i) => h("label", {}, boxes[i][1], ` ${u.name}, ${u.team}`)))],
      send: () => api.patch(`/api/projects/${p.id}`, { name: need(name, "Please name the project"), detail: detail.value, due_on: due.value || null,
        leader_id: Number(leader.value), member_ids: boxes.filter(([, b]) => b.checked).map(([id]) => id).concat(Number(leader.value)), status: status.value, ...targetBody() }) })) {
      toast("Project saved", "ok"); await refresh();
    }
  };
  const progress = async () => {
    const now = input({ type: "number", min: "0", step: "any", value: p.target.reached });
    if (await ask({ title: `Update progress: ${p.target.title}`, lead: `The target is ${nice(p.target.target)} ${p.target.unit}.`, ok: "Save progress",
      fields: [field(`Reached so far${p.target.unit ? `, in ${p.target.unit}` : ""}`, now)],
      send: () => api.post(`/api/projects/${p.id}/progress`, { reached: Number(need(now, "Please type a number")) }) })) { toast("Progress saved", "ok"); await refresh(); }
  };
  const targetBlock = () => {
    const t = p.target, m = p.mine;
    if (!t && !(m && m.assigned)) return null;
    return h("div", { class: "tk-target" },
      t ? h("div", { class: "pf-line-h" }, h("b", {}, `Project target: ${t.title}`), h("span", { class: "num" }, `${nice(t.reached)} of ${nice(t.target)} ${t.unit} (${t.pct}%)`)) : null,
      t ? h("div", { class: "pf-track", role: "img", "aria-label": `${t.pct}% of the target reached` }, h("div", { style: `width:${t.pct}%` })) : null,
      m && m.assigned ? h("p", { class: "muted" }, `Your part: ${m.done} of ${plural(m.assigned, "task")} done${m.done ? `, ${m.on_time} on time` : ""}${m.overdue ? `, ${m.overdue} overdue` : ""}.`) : null,
      t && p.runs && p.status === "active" ? h("div", { class: "lv-actions" }, h("button", { type: "button", class: "btn", onclick: progress }, "Update progress")) : null);
  };
  const waiting = p.tasks.filter((t) => t.status === "done"), open = p.tasks.filter((t) => ["assigned", "started"].includes(t.status));
  const closed = p.tasks.filter((t) => t.status === "reviewed");
  const heads = ["Person", "Shift", "Tasks", "Done", "On time", "Late or overdue", "Marks", "Score"];
  return h("section", { class: "card lv" },
    h("div", { class: "pf-line-h" }, h("h2", {}, p.name),
      h("div", { class: "lv-actions" },
        p.runs && p.status === "active" ? h("button", { type: "button", class: "btn", onclick: give }, svg("plus"), "Give a task") : null,
        people ? h("button", { type: "button", class: "btn", onclick: edit }, "Edit") : null)),
    h("div", { class: "pf-state muted" },
      h("span", {}, `Leader: ${p.leader ? p.leader.name : "not set"}${p.is_leader ? " (you)" : ""}`),
      p.due_on ? h("span", {}, `Finish by ${day(p.due_on)}`) : null,
      h("span", {}, plural(p.members.length, "member")),
      p.status === "closed" ? h("span", {}, "Closed") : null),
    p.detail ? h("p", {}, p.detail) : null,
    targetBlock(),
    p.runs ? table(heads, p.members.map((m) => h("tr", {}, cells(heads, [h("b", {}, m.name), shift(m), m.tasks.assigned, m.tasks.done, pct(m.tasks.on_time_pct),
      m.tasks.late + m.tasks.overdue, marksText(m.tasks, data), m.score === undefined ? "–" : m.score ?? "Not ready"]))), `People in ${p.name}`)
      : h("p", { class: "muted" }, `Members: ${p.members.map((m) => m.name).join(", ")}.`),
    p.runs && waiting.length ? h("div", { class: "pf-stack" }, h("b", {}, `Waiting for review (${waiting.length})`), taskList(waiting, data, refresh, { showPerson: true })) : null,
    p.runs && open.length ? h("details", { class: "pf-more", open: !waiting.length }, h("summary", {}, `Open tasks (${open.length})`), taskList(open, data, refresh, { showPerson: true })) : null,
    p.runs && closed.length ? h("details", { class: "pf-more" }, h("summary", {}, `Reviewed tasks (${closed.length})`), taskList(closed, data, refresh, { showPerson: true })) : null,
    p.runs && !p.tasks.length ? empty("No tasks yet. Give the first one.") : null);
}
const marksText = (s, data) => (s.reviewed ? Object.entries(data.marks).map(([k, label]) => `${label} ${s.marks[k]}`).join(", ") : "No reviews yet");

// ---------------------------------------------------------------- the employee's Tasks section
export async function mountTasks(root) {
  const box = h("div", { class: "lv-page pf-page" }, loader());
  clear(root).append(box);
  let data;
  const refresh = async () => { data = await api.get("/api/projects/mine"); draw(); };
  function draw() {
    const mine = data.my_tasks, openNow = (t) => ["assigned", "started"].includes(t.status);
    const today = mine.filter((t) => openNow(t) && t.due_on <= data.today), later = mine.filter((t) => openNow(t) && t.due_on > data.today);
    const finished = mine.filter((t) => !openNow(t)).reverse();
    box.replaceChildren(...[
      h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Tasks"),
        h("p", {}, data.projects.length ? "Your tasks for today, what is coming, and how far each of your projects is towards its target." : "You are not in a project yet. HR adds people to projects."))),
      card(`Today (${today.length})`, today.length ? taskList(today, data, refresh) : empty("Nothing is due today.")),
      later.length ? card(`Coming up (${later.length})`, taskList(later, data, refresh)) : null,
      finished.length ? card("Finished", taskList(finished.slice(0, 5), data, refresh),
        finished.length > 5 ? h("details", { class: "pf-more" }, h("summary", {}, `Older tasks (${finished.length - 5})`), taskList(finished.slice(5), data, refresh)) : null) : null,
      ...data.projects.map((p) => projectCard(p, data, refresh))].filter(Boolean));
  }
  await refresh();
}

// ---------------------------------------------------------------- HR: projects and the report
export async function mountProjectsAdmin(root) {
  const box = h("div", { class: "lv-page pf-page" }, loader());
  clear(root).append(box);
  const view = { days: 30, by: "teams" };
  let data, rep, people;
  const refresh = async () => { [data, rep, people] = await Promise.all([api.get("/api/projects"), api.get(`/api/projects/report?days=${view.days}`), api.get("/api/projects/people")]); draw(); };
  const create = async () => {
    const name = input({ maxlength: 120 }), detail = area({ maxlength: 2000 }), due = input({ type: "date", min: data.today });
    const leader = select({}, [["", "Choose"], ...people.map((u) => [u.id, `${u.name}, ${u.team}`])]);
    const boxes = people.map((u) => [u.id, h("input", { type: "checkbox" })]);
    const p = null;
    const tTitle = input({ value: p?.target?.title || "", maxlength: 200, placeholder: "For example: Move old bills to the new screen" });
    const tNum = input({ type: "number", min: "0", step: "any", value: p?.target?.target ?? "" }), tUnit = input({ value: p?.target?.unit || "", maxlength: 40, placeholder: "bills" });
    const tDone = input({ type: "number", min: "0", step: "any", value: p?.target?.reached ?? "" });
    const targetFields = [field("Project target", tTitle, "What the whole team must reach. Everyone in the project sees it."),
      h("div", { class: "pf-fields three" }, field("Target number", tNum), field("Counted in", tUnit), field("Reached so far", tDone))];
    const targetBody = () => (tNum.value ? { target_title: tTitle.value, target: Number(tNum.value), target_unit: tUnit.value, reached: Number(tDone.value || 0) } : {});
    if (await ask({ title: "New project", ok: "Create project",
      fields: [h("div", { class: "pf-two" }, field("Project name", name), field("Finish by", due)), field("What the project is", detail), ...targetFields,
        field("Leader", leader, "The leader gives tasks to the members and reviews them"),
        h("fieldset", { class: "tk-pick" }, h("legend", {}, "Members"), people.map((u, i) => h("label", {}, boxes[i][1], ` ${u.name}, ${u.team}`)))],
      send: () => { need(leader, "Choose a leader"); return api.post("/api/projects", { name: need(name, "Please name the project"), detail: detail.value, due_on: due.value || null,
        leader_id: Number(leader.value), member_ids: boxes.filter(([, b]) => b.checked).map(([id]) => id).concat(Number(leader.value)), ...targetBody() }); } })) { toast("Project created", "ok"); await refresh(); }
  };
  function report() {
    const person = view.by === "people", rows = rep[view.by], t = rep.total;
    const heads = [person ? "Person" : { teams: "Team", shifts: "Shift", projects: "Project" }[view.by], ...(person ? ["Team", "Shift"] : []),
      "Tasks", "Done", "On time", "Late", "Overdue", "Hours to finish", "Marks", ...(person ? ["Score"] : [])];
    const line = (r) => h("tr", {}, cells(heads, [h("b", {}, r.name), ...(person ? [r.team, r.shift] : []), r.assigned, r.done, pct(r.on_time_pct), r.late, r.overdue,
      r.avg_hours ?? "–", marksText(r, rep), ...(person ? [r.score ?? "Not ready"] : [])]));
    const tab = (key, label) => h("button", { type: "button", class: view.by === key ? "on" : "", "aria-pressed": String(view.by === key), onclick: () => { view.by = key; draw(); } }, label);
    const period = select({ "aria-label": "Period", onchange: (e) => { view.days = Number(e.target.value); refresh().catch((x) => toast(x.message, "bad")); } },
      [[7, "Last 7 days", view.days === 7], [30, "Last 30 days", view.days === 30], [90, "Last 90 days", view.days === 90]]);
    return card("Task report",
      h("div", { class: "pf-filters" }, h("div", { class: "seg", role: "group", "aria-label": "Group by" }, tab("teams", "By team"), tab("shifts", "By shift"), tab("projects", "By project"), tab("people", "By person")),
        h("div", { class: "field" }, period)),
      h("div", { class: "tk-totals" }, [["Tasks", t.assigned], ["Done", t.done], ["On time", pct(t.on_time_pct)], ["Overdue now", t.overdue], ["Waiting for review", t.waiting_review]]
        .map(([label, value]) => h("div", {}, h("b", {}, value), h("span", { class: "muted" }, label)))),
      rows.length ? table(heads, rows.map(line), "Task report") : empty("No tasks in this period yet."),
      h("p", { class: "small muted" }, "On time counts every task whose due time has come, finished or not. The marks are the reviewers' own choices on three points. No AI is used. This report sits beside the performance score and does not change it."));
  }
  function draw() {
    box.replaceChildren(
      h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Projects"),
        h("p", {}, "Create projects, name a leader for each, and see how tasks went by team, shift, project and person. Set each person's shift on the Employees page.")),
        h("button", { type: "button", class: "btn primary", onclick: create }, svg("plus"), "New project")),
      report(),
      ...(data.projects.length ? data.projects.map((p) => projectCard(p, data, refresh, { people })) : [card(null, empty("No projects yet. Create the first one."))]));
  }
  await refresh();
}
