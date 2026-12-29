import { api, clear, dateTime, h } from "./core.js";

const categories = {
  other: "Other or unspecified", hotel: "Hotel", lodging: "Multi-night lodging",
  travel: "Travel & transport", meals: "Meals", medical: "Medical", office: "Office expenses"
};

function bandRank(grade) {
  const match = /^B([1-9]\d*)$/i.exec((grade || "").trim());
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER;
}

function compareReviewOrder(a, b) {
  const pendingOrder = Number(b.status === "pending") - Number(a.status === "pending");
  if (pendingOrder || a.status !== "pending") return pendingOrder;
  const rank = {high: 0, normal: 1, low: 2};
  return bandRank(a.grade) - bandRank(b.grade) || rank[a.priority || "normal"] - rank[b.priority || "normal"];
}

function oldestSubmission(a, b) {
  const pendingOrder = Number(b.status === "pending") - Number(a.status === "pending");
  if (pendingOrder) return pendingOrder;
  // Undated claims predate submission tracking. Preserve their insertion order.
  if (!a.submitted_at || !b.submitted_at) {
    return Number(Boolean(a.submitted_at)) - Number(Boolean(b.submitted_at)) || a.id - b.id;
  }
  return Date.parse(a.submitted_at) - Date.parse(b.submitted_at) || a.id - b.id;
}

function waitingLabel(submittedAt) {
  if (!submittedAt) return "Waiting time unavailable · submitted before tracking began";
  const days = Math.max(0, Math.floor((Date.now() - Date.parse(submittedAt)) / 86400000));
  if (!days) return "Waiting less than 1 day";
  return `Waiting ${days} ${days === 1 ? "day" : "days"}`;
}

const REASONS = { over: ["Over the limit", "bad"], late: ["Late", "warn"], duplicate: ["Possible duplicate", "warn"], ai: ["AI check says look closer", "warn"], waiting: ["Waiting longest", "info"] };
const STATE_TEXT = { done: "Done", current: "Waiting", rejected: "Rejected" };

// Where a claim is: submitted, then HR's decision.
function tracker(b) {
  return h("ol", {class:"claim-steps", "aria-label":"Claim progress"}, b.steps.map(s =>
    h("li", {class:s.state, "aria-current": s.state === "current" ? "step" : null},
      h("b", {}, s.label), h("span", {}, STATE_TEXT[s.state] + (s.who ? ` · ${s.who}` : "")),
      s.at && s.state !== "current" ? h("span", {}, dateTime(s.at)) : null)));
}

// The AI check: a suggestion for HR, with the facts it rests on. HR still decides.
const VERDICTS = { approve: ["Approve", "ok"], look: ["Look closer", "warn"], reject: ["Reject", "bad"] };
function aiCheck(b, money) {
  const c = b.ai_check;
  if (!c || (c.state === "waiting" && b.status !== "pending")) return null;
  if (c.state !== "done") return h("p", {class:"small muted"}, c.state === "waiting" ? "AI check: comparing the receipt with the claim…"
    : `AI check not available. ${c.why} Please check the receipt yourself.`);
  const match = {yes:"Matches", no:"Different", unclear:"Not clear"};
  const [label, kind] = VERDICTS[c.verdict];
  return h("div", {class:"card-sub stack claim-check"},
    h("div", {class:"row wrap"}, h("b", {}, "AI check"), h("span", {class:`badge ${kind}`}, label)),
    h("p", {}, c.reason),
    h("dl", {}, [["Claimed", money(Math.round(c.claimed * 100))], ["On the receipt", c.receipt === null ? "Not readable" : money(Math.round(c.receipt * 100))],
      ["Date", match[c.date]], ["Vendor", b.vendor ? match[c.vendor] : "Not entered"]].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    c.clause ? h("details", {class:"small"}, h("summary", {}, `Policy clause used: ${c.clause.title} (${c.clause.id})`), h("p", {}, c.clause.text)) : null,
    h("p", {class:"small muted"}, `Suggested by ${c.by}. It can be wrong: you decide.`));
}

function nextStep(b) {
  if (b.status === "approved") return "Approved by HR.";
  if (b.status === "rejected") return "Rejected. To ask why, contact HR.";
  return "Next: HR decides.";
}

// Everyone's claims appear only in the HR portal. The employee pages pass `personal`, so a person in HR who opens them
// sees the same page as any employee: the form and their own claims.
export async function mountClaims(target, user, personal = false) {
  const admin = user.role === "admin" && !personal;
  const template = document.createElement("template");
  template.innerHTML = `<main class="stack claims"><h1>Claims</h1>
<div id="claim-tabs" class="seg" role="group" aria-label="Claims view" hidden></div>
<section id="attention" class="stack" data-tab="attention" hidden></section>
<form id="submit-bill" class="card stack" data-tab="new"><h2>Submit a claim</h2>
<div class="field"><label for="c-receipt">Receipt (PDF, JPEG or PNG, up to 5 MiB)</label><input id="c-receipt" name="receipt" type="file" accept=".pdf,.png,.jpg,.jpeg" required>
<div id="read-box" hidden><button type="button" class="btn sm" id="read">Fill in from receipt</button><p class="hint"><span id="read-by"></span> Check every value before you submit.</p></div><p class="hint" id="check-note" hidden></p></div>
<label class="row"><input type="checkbox" id="lost"> <span>I lost the receipt</span></label>
<div id="lost-box" class="card-sub stack" hidden><p class="small" id="lost-rule"></p>
<div class="field"><label for="c-declaration">What was it for, and how was it lost?</label><textarea id="c-declaration" class="input" name="declaration" rows="2" maxlength="500"></textarea></div>
<label class="row"><input type="checkbox" id="lost-true"> <span>I confirm that I paid this amount and that this is true</span></label></div>
<div class="grid-2"><div class="field"><label for="c-date">Expense date</label><input id="c-date" class="input" name="spent_on" type="date" required></div>
<div class="field"><label for="c-amount">Amount (INR)</label><input id="c-amount" class="input" name="amount" type="number" min=".01" max="10000000" step=".01" required></div></div>
<div class="grid-2"><div class="field"><label for="c-category">Expense type</label><select id="c-category" class="input" name="category"></select></div>
<div class="field"><label for="c-city">Expense city</label><input id="c-city" class="input" name="city" maxlength="80"></div></div>
<div class="grid-2"><div class="field" id="nights-box" hidden><label for="c-nights">Number of nights</label><input id="c-nights" class="input" name="nights" type="number" min="1" max="60" step="1" value="1"></div>
<div class="field"><label for="c-vendor">Paid to (optional)</label><input id="c-vendor" class="input" name="vendor" maxlength="120"></div></div>
<div class="field" id="late-box" hidden><label for="c-late">Why is this claim late?</label><textarea id="c-late" class="input" name="late_reason" rows="2" maxlength="500"></textarea><p class="hint" id="late-rule"></p></div>
<p id="limit" class="alert" role="status" hidden></p>
<div><button class="btn primary">Submit claim</button></div></form>
<p id="claim-status" role="status"></p>
<section id="hr" class="stack" data-tab="allowances" hidden><h2>Monthly team allowances</h2><form id="budget" class="claim-filters"><label>Team<input class="input" name="team" maxlength="80" list="teams" required></label><datalist id="teams"></datalist><label>Allocated INR<input class="input" name="amount" type="number" min="0" max="10000000" step=".01" required></label><button class="btn">Save allowance</button></form><div id="totals"></div></section>
<div class="claim-filters" data-tab="all allowances"><label>Reporting month<input id="month" class="input" type="month" required></label><a class="btn" id="export" hidden>Download monthly Excel</a></div>
<section class="stack" data-tab="all"><h2>Claim history</h2><div class="claim-filters"><label>Show claims<select class="input" id="period"><option value="all">All dates</option><option value="month">Reporting month</option></select></label><label id="category-control">Reimbursement section<select class="input" id="section"><option value="">All reimbursements</option></select></label><label id="sort-control">Review order<select class="input" id="sort"><option value="priority">Pending first · employee band, then review priority</option><option value="oldest">Oldest submission first · pending first</option><option value="date">Newest expense first</option><option value="amount">Largest amount first</option></select></label></div><div id="list" class="stack"></div></section></main>`;
  const panel = template.content.firstElementChild;
  target.replaceChildren(panel);
  const $ = selector => panel.querySelector(selector);
  const form = $("#submit-bill"), month = $("#month");
  const today = new Date();
  const day = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  month.value = day.slice(0, 7);
  form.elements.spent_on.max = day;

  for (const [value, label] of Object.entries(categories)) {
    if (value !== "lodging") $("#c-category").append(h("option", {value}, label));      // older claims only
    $("#section").append(h("option", {value}, label));
  }
  $("#category-control").hidden = $("#sort-control").hidden = $("#export").hidden = !admin;
  const money = paise => (paise / 100).toLocaleString("en-IN", {style:"currency", currency:"INR"});
  const rupees = amount => money(Math.round(amount * 100));

  // ---- HR sees one part at a time, starting with what needs a person. Employees see the form and their history.
  let tab = "";
  function show(id) {
    tab = id;
    for (const el of panel.querySelectorAll("[data-tab]")) el.hidden = !el.dataset.tab.split(" ").includes(tab);
    for (const b of $("#claim-tabs").children) {
      b.classList.toggle("on", b.dataset.show === tab);
      b.setAttribute("aria-pressed", String(b.dataset.show === tab));
    }
  }
  if (admin) {
    $("#claim-tabs").hidden = false;
    $("#claim-tabs").append(...[["attention", "Needs attention"], ["all", "All claims"], ["allowances", "Allowances"], ["new", "Submit a claim"]]
      .map(([id, label]) => h("button", {type:"button", "data-show":id, onclick:() => { show(id); month.onchange(); }}, label)));
    show("attention");
  }

  let revision = 0, checking = 0, polls = 0;
  async function refresh() {
    const current = ++revision;
    if (!month.value) return;
    const query = "?month=" + encodeURIComponent(month.value);
    // HR's first tab is a short list: the full history, which can be long, loads when its tab is opened.
    const history = !admin || tab === "all" || tab === "allowances";
    const [data, first] = await Promise.all([
      history ? api.get("/api/bills" + query + "&all_dates=" + ($("#period").value === "all") + "&mine=" + !admin) : null,
      admin ? api.get("/api/bills/attention") : null]);
    if (current !== revision) return;
    // A new claim's AI check takes a few seconds: look again until it is there, but never under HR's hands.
    clearTimeout(checking);
    if (admin && polls < 20 && first?.checking) {
      checking = setTimeout(function again() {
        if (!panel.isConnected) return;
        if (document.hidden || panel.contains(document.activeElement)) { checking = setTimeout(again, 4000); return; }
        polls++;
        refresh().catch(() => {});
      }, 4000);
    }
    if (first) renderAttention(first);
    if (!data) return;
    $("#export").href = "/api/bills/excel" + query;
    clear($("#teams")).append(...data.teams.map(t => h("option", {value:t.team})));
    clear($("#totals"));
    for (const t of data.teams) {
      const allowance = t.budget === null ? "No allowance set" : `Allocated ${money(t.budget)} · Remaining ${money(t.budget - t.approved)}`;
      $("#totals").append(h("p", {}, `${t.team} · ${allowance} · Approved ${money(t.approved)} · Pending ${money(t.pending)}`));
    }
    renderBills(data.bills);
    $("#section").onchange = $("#sort").onchange = () => renderBills(data.bills);
  }

  function renderAttention(data) {
    const box = clear($("#attention"));
    if (!data.bills.length) {
      box.append(h("div", {class:"card empty"}, h("b", {}, "Nothing needs special attention"),
        data.checking ? `The AI check is still reading ${data.checking} new ${data.checking === 1 ? "claim" : "claims"}. This list updates by itself.`
        : data.pending ? `${data.pending} open ${data.pending === 1 ? "claim passed" : "claims passed"} every check. See All claims.` : "There are no open claims."));
      return;
    }
    // A claim is listed once, under its most serious reason; its tags show the others.
    const order = Object.keys(REASONS);
    const top = b => order.find(r => b.reasons.includes(r));
    for (const reason of order) {
      const bills = data.bills.filter(b => top(b) === reason);
      if (!bills.length) continue;
      const note = reason === "waiting" ? ` (more than ${data.slow_days} days)` : "";
      box.append(h("h2", {}, `${REASONS[reason][0]}${note}: ${bills.length}`), ...bills.map(billCard));
    }
  }

  function renderBills(rows) {
    clear($("#list"));
    const bills = admin && $("#section").value ? rows.filter(b => b.category === $("#section").value) : [...rows];
    if (admin && $("#sort").value === "priority") bills.sort(compareReviewOrder);
    else if (admin && $("#sort").value === "oldest") bills.sort(oldestSubmission);
    else if (admin && $("#sort").value === "amount") bills.sort((a, b) => b.paise - a.paise);
    if (!bills.length) $("#list").append(h("p", {}, "No claims match this selection."));
    $("#list").append(...bills.map(billCard));
  }

  function billCard(b) {
    const own = b.employee === user.email, open = b.status === "pending";
    const card = h("article", {class:"card stack claim"},
      h("div", {class:"row wrap"}, h("b", {class:"claim-amount"}, money(b.paise)), h("span", {}, categories[b.category] || "Other or unspecified"),
        b.nights > 1 ? h("span", {}, `${b.nights} nights`) : null,
        (b.reasons || []).map(r => h("span", {class:`badge ${REASONS[r][1]}`}, REASONS[r][0])),
        h("span", {class:"spacer"}), h("span", {class:`badge ${{approved:"ok", rejected:"bad"}[b.status] || ""}`}, b.status[0].toUpperCase() + b.status.slice(1))),
      h("p", {class:"small"}, [own && !admin ? null : b.employee, own && !admin ? null : b.team, b.spent_on, b.vendor].filter(Boolean).join(" · ")),
      tracker(b),
      own ? h("p", {class:"small"}, nextStep(b)) : null,
      h("p", {class:"small muted"}, b.check),
      aiCheck(b, money),
      b.late_reason ? h("p", {class:"small"}, h("b", {}, "Late because: "), b.late_reason) : null,
      b.declaration ? h("p", {class:"small"}, h("b", {}, "No receipt. Employee's statement: "), b.declaration)
        : h("a", {class:"small", href:`/api/bills/${b.id}/receipt`}, "Download receipt"));
    if (admin && open) card.append(h("span", {class:"small muted", title: b.submitted_at ? new Date(b.submitted_at).toLocaleString() : ""}, waitingLabel(b.submitted_at)));
    if (admin) card.append(h("p", {class:"small muted"}, `Employee grade: ${b.grade || "Unassigned"}`));
    const row = h("div", {class:"row wrap"});
    if (admin && open && !own) {
      const priority = h("select", {class:"input", onchange: async e => {
        const select = e.currentTarget;
        const requested = select.value;
        select.value = b.priority || "normal";
        await act(select, () => api.put(`/api/bills/${b.id}/priority?priority=${requested}`), "Priority saved.");
      }}, ...["high", "normal", "low"].map(value => h("option", {value}, value[0].toUpperCase() + value.slice(1))));
      priority.value = b.priority || "normal";
      row.append(h("label", {class:"claim-priority"}, "Review priority", priority));
    }
    if (b.can_decide) {
      for (const [label, status] of [["Approve", "approved"], ["Reject", "rejected"]]) {
        row.append(h("button", {class:`btn ${status === "approved" ? "primary" : "danger"}`, onclick:e => act(e.currentTarget, async () => {
          await api.post(`/api/bills/${b.id}/decision?status=${status}`);
        }, "Decision saved.")}, label));
      }
    }
    if (row.children.length) card.append(row);
    return card;
  }

  async function act(button, action, message) {
    button.disabled = true;
    try { await action(); await refresh(); $("#claim-status").textContent = message; }
    catch (err) { $("#claim-status").textContent = err.message; }
    finally { button.disabled = false; }
  }

  // ---- The form: rules, live limit, lost receipt, late reason, and filling in from the receipt
  const field = form.elements;
  let rules = null, checks = 0, timer = 0;
  async function loadRules() {
    rules = await api.get("/api/bills/rules");
    $("#lost-rule").textContent = `Without a receipt you can claim up to ${rupees(rules.declaration_max)}. You can do this ${rules.declarations_left} more ${rules.declarations_left === 1 ? "time" : "times"} this quarter.`;
    $("#lost").disabled = !rules.declarations_left;
    $("#lost").title = rules.declarations_left ? "" : `You have used your ${rules.declarations_per_quarter} lost-receipt claims for this quarter.`;
    const readers = rules.readers.join(" or ");
    $("#read-by").textContent = `This sends the file to ${readers} to read it.`;
    $("#check-note").hidden = !rules.bill_check;
    $("#check-note").textContent = `When you submit, ${readers} compares the receipt with your claim, to help HR. A person in HR decides.`;
    $("#late-rule").textContent = `Claims older than ${rules.deadline_days} days need a reason. HR decides if they are still accepted.`;
    update();
  }

  function update() {
    const lost = $("#lost").checked;
    $("#lost-box").hidden = !lost;
    $("#lost-true").required = field.declaration.required = lost;
    field.receipt.disabled = lost;
    field.receipt.required = !lost;
    field.amount.max = lost && rules ? rules.declaration_max : 10000000;
    $("#read-box").hidden = lost || !rules?.receipt_reading || !field.receipt.files.length;
    $("#nights-box").hidden = field.nights.disabled = field.category.value !== "hotel";
    const age = field.spent_on.value ? Math.round((Date.parse(day) - Date.parse(field.spent_on.value)) / 86400000) : 0;
    const late = Boolean(rules) && age > rules.deadline_days;
    $("#late-box").hidden = !late;
    field.late_reason.required = late;
    clearTimeout(timer);
    timer = setTimeout(showLimit, 250);
  }

  async function showLimit() {
    const current = ++checks, box = $("#limit"), amount = Number(field.amount.value);
    // Only hotels have an automatic limit; anything else is checked by a person, so there is nothing to show.
    if (field.category.value !== "hotel" || !(amount > 0) || !field.city.value.trim() || !(Number(field.nights.value) >= 1)) { box.hidden = true; return; }
    const query = new URLSearchParams({category:"hotel", amount:field.amount.value, city:field.city.value.trim(), nights:field.nights.value});
    let r;
    try { r = await api.get("/api/bills/check?" + query); } catch { r = null; }        // the check runs again on submit
    if (current !== checks) return;
    box.hidden = !r;
    if (!r) return;
    const nights = Number(field.nights.value);
    const total = `${rupees(r.limit)}${nights > 1 ? ` for ${nights} nights` : ""}`;
    box.className = `alert ${{ok:"ok", over:"bad", manual:"warn"}[r.level]}`;
    box.textContent = r.level === "manual" ? "No automatic limit for this city and grade. A person will check it."
      : r.level === "over" ? `${rupees(-r.spare)} over your limit of ${total}. You can still submit it, but it will be flagged.`
      : r.spare ? `${rupees(r.spare)} under your limit of ${total}.` : `Exactly at your limit of ${total}.`;
  }
  form.addEventListener("input", update);
  form.addEventListener("change", update);

  $("#read").onclick = async e => {
    const button = e.currentTarget, data = new FormData();
    data.append("receipt", field.receipt.files[0]);
    button.disabled = true;
    button.textContent = "Reading…";
    try {
      const r = await api.post("/api/bills/read", data);
      const found = {spent_on:r.date, amount:r.amount, vendor:r.vendor, category:r.category, nights:r.nights};
      const filled = Object.entries(found).filter(([, value]) => value !== null);
      for (const [name, value] of filled) field[name].value = value;
      $("#claim-status").textContent = filled.length ? "Filled in from the receipt. Please check each value." : "Nothing could be read clearly. Please fill in the details yourself.";
      update();
    } catch (err) { $("#claim-status").textContent = err.message; }
    finally { button.disabled = false; button.textContent = "Fill in from receipt"; }
  };

  form.onsubmit = e => {
    e.preventDefault();
    const data = new FormData(form);                  // leaves out disabled fields
    if (!$("#lost").checked) data.delete("declaration");
    act(e.submitter || form.querySelector(".btn.primary"), async () => {
      await api.post("/api/bills", data);
      month.value = data.get("spent_on").slice(0,7);
      form.reset();
      await loadRules();
    }, "Claim submitted. You can follow it in the claim history.");
  };
  $("#budget").onsubmit = e => {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.currentTarget));
    act(e.submitter, () => api.put("/api/bills/budget?month=" + month.value, values), "Allowance saved.");
  };
  month.onchange = () => refresh().catch(err => { $("#claim-status").textContent = err.message; });
  $("#period").onchange = month.onchange;
  await Promise.all([refresh(), loadRules()]).catch(err => { $("#claim-status").textContent = err.message; });
}
