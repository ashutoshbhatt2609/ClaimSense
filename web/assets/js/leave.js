// Leave requests. An employee asks from the Leave section; a person in HR approves or rejects.
// No model is involved, and everything people typed is rendered as text, never as HTML.
import { api, clear, dateTime, field, h, loader, modal, svg, toast } from "./core.js";

const day = (iso) => new Date(`${iso}T00:00:00`);                       // a calendar day, the same in every time zone
const fmt = (iso, o) => day(iso).toLocaleDateString("en-IN", o);
const STATUS = { pending: ["warn", "Waiting for HR"], approved: ["ok", "Approved"], rejected: ["bad", "Rejected"], cancelled: ["", "Cancelled"] };
const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const dayCount = (n) => `${n} working day${n === 1 ? "" : "s"}`;

// "12 Jan 2027", "12 to 14 Jan 2027" or "30 Jan to 2 Feb 2027"
function dates(r) {
  const end = fmt(r.end_on, { day: "numeric", month: "short", year: "numeric" });
  if (r.start_on === r.end_on) return end;
  return `${fmt(r.start_on, r.start_on.slice(0, 7) === r.end_on.slice(0, 7) ? { day: "numeric" } : { day: "numeric", month: "short" })} to ${end}`;
}

// What the count leaves out, in one sentence: "Not counted: 2 weekend days and Republic Day (26 Jan)."
function leftOut(skipped) {
  const weekend = skipped.filter((s) => s.why === "Saturday" || s.why === "Sunday").length;
  const holidays = skipped.filter((s) => s.why !== "Saturday" && s.why !== "Sunday")
    .map((s) => `${s.why} (${fmt(s.date, { day: "numeric", month: "short" })})`);
  const parts = [weekend ? `${weekend} weekend day${weekend === 1 ? "" : "s"}` : "", ...holidays].filter(Boolean);
  if (!parts.length) return "";
  return ` Not counted: ${parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0]}.`;
}

const badge = (r) => h("span", { class: `badge ${STATUS[r.status]?.[0] || ""}` }, STATUS[r.status]?.[1] || r.status);
const empty = (title, text) => h("div", { class: "lv-empty" }, h("span", { class: "ico" }, svg("calendar")), h("b", {}, title), h("p", { class: "muted" }, text));

// ---------------------------------------------------------------- employee: the Leave section
export async function mountLeave(root) {
  const box = h("div", { class: "lv-page lv-mine" }, loader());
  clear(root).append(box);
  let open = false;

  async function load(arrived) {
    const data = await api.get("/api/leave");
    const used = Object.entries(data.approved_days).filter(([, n]) => n);
    const total = used.reduce((sum, [, n]) => sum + n, 0);
    const summary = total ? `Approved in ${data.year}: ${dayCount(total)} (${used.map(([k, n]) => `${data.kinds[k].replace(" leave", "").toLowerCase()} ${n}`).join(", ")}).`
      : "Ask for sick, casual or earned leave. HR approves or rejects each request.";
    const ask = h("button", { type: "button", class: "btn primary", "aria-expanded": String(open), onclick: () => { open = !open; render(); } }, svg("plus"), "Request leave");

    function render() {
      ask.setAttribute("aria-expanded", String(open));
      ask.hidden = open;
      slot.replaceChildren(...(open ? [form(data, () => { open = false; render(); }, async (id) => { open = false; await load(id); })] : []));
      slot.hidden = !open;
      if (open) slot.querySelector("select")?.focus();
    }
    const slot = h("div", { class: "card lv", hidden: true });
    const list = data.requests.length ? h("ul", { class: "lv-list" }, data.requests.map((r) => mine(r, r.id === arrived, load)))
      : empty("No leave requested yet", "Your requests and HR's answers will show here.");
    clear(box).append(h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Leave"), h("p", {}, summary)), ask), slot,
      h("section", { class: "card lv", "aria-label": "Your requests" }, h("h2", {}, "Your requests"), list));
    render();
    if (arrived) box.querySelector(".fresh")?.scrollIntoView({ block: "nearest", behavior: still() ? "auto" : "smooth" });
  }

  await load();
}

function mine(r, fresh, reload) {
  const cancel = r.can_cancel ? h("button", { type: "button", class: "btn sm", onclick: async (e) => {
    const button = e.currentTarget;                                      // the event forgets its button once we wait
    const yes = await modal({ title: "Cancel this leave request?", body: h("p", { class: "muted" }, `${r.kind_label}, ${dates(r)}.`),
      actions: [{ label: "Keep it", value: false }, { label: "Cancel request", kind: "danger solid", value: true }] });
    if (!yes) return;
    button.disabled = true;
    try { await api.post(`/api/leave/${r.id}/cancel`); toast("Leave request cancelled", "ok"); await reload(); }
    catch (err) { toast(err.message, "bad"); await reload().catch(() => {}); }
  } }, "Cancel request") : null;
  const answer = r.status === "pending" ? null : r.status === "cancelled" ? null
    : h("p", { class: "small muted" }, `${STATUS[r.status][1]} by ${r.reviewer} on ${dateTime(r.decided_at)}.`, r.decision_note ? ` HR's note: ${r.decision_note}` : "");
  return h("li", { class: `lv-row ${fresh ? "fresh" : ""}` },
    h("div", { class: "lv-when" }, h("b", {}, dates(r)), h("span", { class: "small muted" }, `${r.kind_label}, ${dayCount(r.days)}`)),
    h("div", { class: "lv-why" }, h("p", {}, r.reason), answer),
    h("div", { class: "lv-state" }, badge(r), cancel));
}

function form(data, close, sent) {
  const kind = h("select", { class: "input", name: "kind", required: true }, Object.entries(data.kinds).map(([v, l]) => h("option", { value: v }, l)));
  const from = h("input", { class: "input", type: "date", name: "start_on", required: true });
  const to = h("input", { class: "input", type: "date", name: "end_on", required: true });
  const reason = h("textarea", { class: "input", name: "reason", rows: 2, maxlength: 500, minlength: 3, required: true });
  const note = h("p", { class: "alert", role: "status", hidden: true });
  const send = h("button", { class: "btn primary" }, "Send to HR");
  let checks = 0, timer = 0, fine = false;

  function say(text, bad = false) { note.textContent = text; note.className = bad ? "alert bad" : "alert"; note.hidden = !text; }
  async function preview() {
    fine = false;
    if (!from.value || !to.value) return say("");
    const mine = ++checks;
    try {
      const p = await api.get(`/api/leave/preview?start_on=${from.value}&end_on=${to.value}`);
      if (mine !== checks) return;                                           // a newer pair of dates is being checked
      fine = !p.problem;
      say(p.problem || `${dayCount(p.days)} of leave.${leftOut(p.skipped)}`, Boolean(p.problem));
    } catch (e) { if (mine === checks) say(e.message, true); }
  }
  const changed = () => {
    to.min = from.value;
    if (from.value && (!to.value || to.value < from.value)) to.value = from.value;
    clearTimeout(timer); timer = setTimeout(preview, 200);
  };
  from.oninput = to.oninput = changed;

  return h("form", { class: "lv-form", onsubmit: async (e) => {
    e.preventDefault();
    clearTimeout(timer); await preview();
    if (!fine) return;
    send.disabled = true; send.textContent = "Sending…";
    try {
      const out = await api.post("/api/leave", { kind: kind.value, start_on: from.value, end_on: to.value, reason: reason.value });
      toast("Leave request sent to HR", "ok");
      await sent(out.id);
    } catch (err) { say(err.message, true); send.disabled = false; send.textContent = "Send to HR"; }
  } },
  h("div", { class: "lv-fields" }, field("Type of leave", kind), field("First day", from), field("Last day", to)),
  field("Reason", reason, "HR reads this. Keep medical details short; a line is enough."),
  note,
  h("div", { class: "lv-actions" }, send, h("button", { type: "button", class: "btn", onclick: close }, "Cancel")));
}

// ---------------------------------------------------------------- HR: every request, the waiting ones first
export async function mountLeaveAdmin(root, onChange) {
  let tab = "pending";
  const page = h("div", { class: "lv-page" });
  root.append(page);

  async function load() {
    const data = await api.get("/api/leave/all");
    const rows = data[tab];
    const toDecide = data.pending.filter((r) => r.can_decide).length;
    const seg = h("div", { class: "seg", role: "group", "aria-label": "Which requests" }, [["pending", "To decide"], ["decided", "Decided"]].map(([id, label]) =>
      h("button", { type: "button", class: tab === id ? "on" : "", "aria-pressed": String(tab === id), onclick: () => { tab = id; load().catch((e) => toast(e.message, "bad")); } },
        label, id === "pending" && toDecide ? h("span", { class: "pill-count", "aria-label": `${toDecide} waiting` }, String(toDecide)) : null)));
    clear(page).append(
      h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Leave requests"),
        h("p", {}, "Employees ask for leave from their Leave page. You approve or reject each one. Weekends and holidays are already left out of the day count.")), seg),
      rows.length ? h("div", { class: "lv-cards" }, rows.map(card))
        : h("div", { class: "card" }, tab === "pending" ? empty("Nothing to decide", "New leave requests show here as soon as an employee sends one.")
          : empty("No decisions yet", "Approved, rejected and cancelled requests are kept here.")));
    onChange?.();
  }

  function card(r) {
    const row = h("div", { class: "lv-actions" });
    if (r.can_decide) row.append(
      h("button", { type: "button", class: "btn primary", onclick: (e) => decide(e.currentTarget, r, "approved", "") }, "Approve"),
      h("button", { type: "button", class: "btn danger", onclick: (e) => reject(e.currentTarget, r) }, "Reject"));
    else if (r.status === "pending") row.append(h("p", { class: "small muted" }, "This is your own request. Another person in HR decides it."));
    return h("article", { class: "card lv-card" },
      h("div", { class: "lv-top" }, h("div", {}, h("b", {}, r.name), h("div", { class: "small muted" }, `${r.team}, ${r.employee}`)), badge(r)),
      h("div", { class: "lv-when" }, h("b", { class: "lv-dates" }, dates(r)), h("span", { class: "muted" }, `${r.kind_label}, ${dayCount(r.days)}`)),
      h("div", { class: "lv-reason" }, h("b", {}, "Reason"), h("p", {}, r.reason)),
      r.status === "pending" ? h("ul", { class: "lv-facts small" },
        h("li", {}, r.taken ? `Already approved in ${r.start_on.slice(0, 4)}: ${dayCount(r.taken)}.` : `No leave approved yet in ${r.start_on.slice(0, 4)}.`),
        h("li", {}, r.away.length ? `Also away from ${r.team} on these days: ${r.away.join(", ")}.` : `Nobody else from ${r.team} is away on these days.`)) : null,
      h("p", { class: "small muted" }, `Asked on ${dateTime(r.requested_at)}.`,
        r.reviewer ? ` ${STATUS[r.status][1]} by ${r.reviewer} on ${dateTime(r.decided_at)}.` : "", r.decision_note ? ` Note: ${r.decision_note}` : ""),
      row.children.length ? row : null);
  }

  async function reject(button, r) {
    const reason = h("textarea", { class: "input", rows: 3, maxlength: 300 });
    const yes = await modal({ title: "Reject this leave request?", body: [h("p", { class: "muted" }, `${r.name}, ${r.kind_label.toLowerCase()}, ${dates(r)}.`),
      field("Reason (optional)", reason, "The employee can read this. It is saved in the audit log.")],
      actions: [{ label: "Cancel", value: false }, { label: "Reject request", kind: "danger solid", submit: true, onClick: () => true }] });
    if (yes) await decide(button, r, "rejected", reason.value);
  }

  async function decide(button, r, status, note) {
    button.disabled = true;
    try {
      await api.post(`/api/leave/${r.id}/decision?status=${status}`, { note });
      toast(`${status === "approved" ? "Approved" : "Rejected"}: ${dayCount(r.days)} for ${r.name}`, "ok");
      const el = !still() && button.closest(".lv-card");                         // decided: it leaves the list
      if (el) await el.animate([{ opacity: 1 }, { opacity: 0, transform: "translateX(24px)" }], { duration: 200, easing: "ease-in", fill: "forwards" }).finished;
    } catch (err) { toast(err.message, "bad"); }                                 // someone else may have decided: reload either way
    await load().catch((e) => toast(e.message, "bad"));
  }

  await load();
}
