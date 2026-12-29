import { api, clear, confirmBox, dateTime, field as labelled, fileSize, h, loader, modal, svg, toast } from "./core.js";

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

const REASONS = { over: ["Over the limit", "bad"], late: ["Late", "warn"], duplicate: ["Possible duplicate", "warn"], ai: ["AI says look closer", "warn"], original: ["Bill may not be original", "bad"], place: ["Business not found online", "warn"], injection: ["Text aimed at the AI", "bad"], waiting: ["Waiting longest", "info"] };
const STATE_TEXT = { done: "Done", current: "Waiting", rejected: "Rejected" };

// Where a claim is: submitted, then HR's decision.
function tracker(b) {
  return h("ol", {class:"claim-steps", "aria-label":"Claim progress"}, b.steps.map(s =>
    h("li", {class:s.state, "aria-current": s.state === "current" ? "step" : null},
      h("b", {}, s.label), h("span", {}, STATE_TEXT[s.state] + (s.who ? ` · ${s.who}` : "")),
      s.at && s.state !== "current" ? h("span", {}, dateTime(s.at)) : null)));
}

// The AI check: advice for HR, with the facts it rests on. It never changes a claim, so its labels are not "Approve".
const VERDICTS = { approve: ["Nothing wrong found", "ok"], look: ["Look closer", "warn"], reject: ["May break a rule", "bad"] };
function aiCheck(b, money) {
  const c = b.ai_check;
  if (!c) return b.can_decide && b.has_receipt ? h("p", {class:"small muted"}, "The AI has not checked this claim. Please check the receipt yourself.") : null;
  if (c.state === "waiting" && b.status !== "pending") return null;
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
    billChecks(c),
    h("p", {class:"small muted"}, `Checked by ${c.by}. This is only advice and can be wrong. HR approves or rejects.`));
}

// Is the bill original, and does the business on it exist? Claims checked before this was added have neither.
function billChecks(c) {
  if (!c.original) return null;
  const looks = {yes:["Looks original", "ok"], no:["May not be original", "bad"], unclear:["Could not tell", ""]}[c.original];
  const where = [c.business, c.place].filter(Boolean).join(", ");
  const l = c.lookup;
  const [found, kind] = !l ? ["Not checked", ""] : l.state !== "done" ? ["Could not check", ""]
    : {yes:["Found online", "ok"], no:["Not found online", "warn"], unsure:["Not sure", ""]}[l.found];
  const page = l?.url ? h("a", {href:l.url, target:"_blank", rel:"noopener noreferrer nofollow"}, l.page || "Open the page found") : null;
  const row = (title, badge, ...lines) => h("li", {}, h("div", {class:"row wrap"}, h("b", {}, title), h("span", {class:`badge ${badge[1]}`}, badge[0])),
    lines.filter(Boolean).map(x => h("p", {class:"small"}, x)));
  return h("div", {class:"bill-checks"},
    h("ul", {},
      row("Is the bill original?", looks, c.signs,
        c.gstin === false ? "The GST number on the bill does not pass the standard check. It may be wrong, or misread from the photo." : c.gstin ? "The GST number on the bill has a valid format." : null),
      row("Does the place exist?", [found, kind], where, l?.note || l?.why, page)),
    h("p", {class:"disclaimer small"}, h("b", {}, "Please note. "),
      "The AI cannot prove that a bill is real or fake. A good copy can look original, and a small shop may not be on the internet. Check with the employee or the business before you reject a claim."));
}

// Which claims this one may be a copy of, so HR can compare them without searching.
function duplicates(b, money) {
  return (b.duplicates || []).map(d => h("p", {class:"small"}, h("b", {}, d.same === "file" ? "Same receipt file as: " : "Same person, day and amount as: "),
    `claim ${d.id}, ${d.employee}, ${dayText(d.spent_on)}, ${money(d.paise)}, ${d.status}`));
}

const dayText = iso => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", {day:"numeric", month:"short", year:"numeric"});

function nextStep(b) {
  if (b.status === "approved") return "Approved by HR.";
  if (b.status === "rejected") return b.decision_note ? "Rejected by HR." : "Rejected. To ask why, contact HR.";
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
<div class="field"><label for="c-receipt">Receipt</label>
<div class="dropzone" id="drop"><div class="ico" id="drop-ico"></div><div class="drop-text"><b id="drop-title"></b><p class="small muted" id="drop-note"></p></div><input id="c-receipt" name="receipt" type="file" accept=".pdf,.png,.jpg,.jpeg" required><button type="button" class="btn sm" id="drop-clear" hidden>Remove</button></div>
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
<p id="claim-status" role="status" hidden></p>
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
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  function say(text, bad = false) {
    const box = $("#claim-status");
    box.textContent = text;
    box.className = bad ? "alert bad" : "alert";
    box.hidden = !text;
  }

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
    $("#claim-tabs").append(...[["attention", "To decide"], ["all", "All claims"], ["allowances", "Allowances"], ["new", "Submit a claim"]]
      .map(([id, label]) => h("button", {type:"button", "data-show":id, onclick:() => { show(id); month.onchange(); }}, label)));
    show("attention");
  }

  // Employees: one row with the heading, all dates or one month, and the month only when it is used.
  const period = $("#period");
  if (!admin) {
    const history = $("#list").parentElement;
    const seg = h("div", {class:"seg", role:"group", "aria-label":"Which claims to show"}, [["all", "All dates"], ["month", "One month"]].map(([value, label]) =>
      h("button", {type:"button", "data-value":value, onclick:() => { period.value = value; pick(); month.onchange(); }}, label)));
    const pick = () => {
      for (const b of seg.children) {
        b.classList.toggle("on", b.dataset.value === period.value);
        b.setAttribute("aria-pressed", String(b.dataset.value === period.value));
      }
      month.hidden = period.value !== "month";
    };
    month.closest(".claim-filters").hidden = period.closest(".claim-filters").hidden = true;
    month.setAttribute("aria-label", "Month");
    const head = h("div", {class:"claim-head"});
    history.querySelector("h2").before(head);
    head.append(history.querySelector("h2"), seg, month);
    pick();
  }
  $("#list").append(loader());

  let revision = 0, checking = 0, polls = 0, arrived = 0;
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
    const card = arrived && $(`#list [data-id="${arrived}"]`);          // the claim just submitted: bring it into view once
    arrived = 0;
    if (card) { card.classList.add("fresh"); card.scrollIntoView({block:"nearest", behavior: still ? "auto" : "smooth"}); }
    $("#section").onchange = $("#sort").onchange = () => renderBills(data.bills);
  }

  function renderAttention(data) {
    const box = clear($("#attention")), open = data.bills.length;
    $("#claim-tabs [data-show=attention]").textContent = open ? `To decide (${open})` : "To decide";
    if (!open) {
      box.append(h("div", {class:"card empty"}, h("b", {}, "No claims to decide"), "New claims from employees appear here."));
      return;
    }
    box.append(h("p", {class:"small muted"}, "The checks below only warn you. A claim stays open until someone in HR approves or rejects it."));
    // A claim is listed once, under its most serious reason; its tags show the others.
    const order = Object.keys(REASONS);
    const top = b => order.find(r => b.reasons.includes(r));
    for (const reason of order) {
      const bills = data.bills.filter(b => top(b) === reason);
      if (!bills.length) continue;
      const note = reason === "waiting" ? ` (more than ${data.slow_days} days)` : "";
      box.append(h("h2", {class:"claim-group"}, `${REASONS[reason][0]}${note}`, h("span", {class:"pill-count"}, bills.length)), ...bills.map(billCard));
    }
    const clean = data.bills.filter(b => !b.reasons.length);
    if (clean.length) box.append(h("h2", {class:"claim-group"}, "No warnings", h("span", {class:"pill-count"}, clean.length)), ...clean.map(billCard));
  }

  function renderBills(rows) {
    clear($("#list"));
    const bills = admin && $("#section").value ? rows.filter(b => b.category === $("#section").value) : [...rows];
    if (admin && $("#sort").value === "priority") bills.sort(compareReviewOrder);
    else if (admin && $("#sort").value === "oldest") bills.sort(oldestSubmission);
    else if (admin && $("#sort").value === "amount") bills.sort((a, b) => b.paise - a.paise);
    if (!bills.length) $("#list").append(h("div", {class:"card empty"}, h("span", {class:"ico"}, svg("receipt")),
      h("b", {}, rows.length || admin || period.value === "month" ? "No claims match this selection" : "No claims yet"),
      rows.length || admin || period.value === "month" ? "Try another month or section." : "Submit your first claim above. It appears here with its status."));
    $("#list").append(...bills.map(billCard));
  }

  function billCard(b) {
    const own = b.employee === user.email, open = b.status === "pending";
    const card = h("article", {class:"card stack claim", "data-id":b.id},
      h("div", {class:"row wrap"}, h("b", {class:"claim-amount"}, money(b.paise)), h("span", {}, categories[b.category] || "Other or unspecified"),
        b.nights > 1 ? h("span", {}, `${b.nights} nights`) : null,
        (b.reasons || []).map(r => h("span", {class:`badge ${REASONS[r][1]}`}, REASONS[r][0])),
        h("span", {class:"spacer"}), h("span", {class:`badge ${{approved:"ok", rejected:"bad"}[b.status] || ""}`}, b.status[0].toUpperCase() + b.status.slice(1))),
      h("p", {class:"small"}, [admin ? `Claim ${b.id}` : null, own && !admin ? null : b.employee, own && !admin ? null : b.team, admin ? `Grade ${b.grade || "not set"}` : null, dayText(b.spent_on), b.vendor].filter(Boolean).join(" · ")),
      admin && open ? h("p", {class:"small muted", title: b.submitted_at ? new Date(b.submitted_at).toLocaleString() : ""}, waitingLabel(b.submitted_at)) : tracker(b),
      own && !admin ? h("p", {class:"small"}, nextStep(b)) : null,
      b.decision_note ? h("p", {class:"small"}, h("b", {}, "HR's reason: "), b.decision_note) : null,
      open || !b.check.startsWith("Manual review") ? h("p", {class:"small muted"}, b.check) : null,
      duplicates(b, money),
      aiCheck(b, money),
      b.late_reason ? h("p", {class:"small"}, h("b", {}, "Late because: "), b.late_reason) : null,
      b.declaration ? h("p", {class:"small"}, h("b", {}, "No receipt. Employee's statement: "), b.declaration)
        : null);
    if (admin && open && own) card.append(h("p", {class:"alert"}, "This is your own claim, so another person in HR has to approve or reject it."));
    const row = h("div", {class:"row wrap"});
    if (b.can_decide) row.append(
      h("button", {type:"button", class:"btn primary", onclick:e => approve(e.currentTarget, b)}, "Approve"),
      h("button", {type:"button", class:"btn danger", onclick:e => reject(e.currentTarget, b)}, "Reject"), h("span", {class:"spacer"}));
    if (b.has_receipt) row.append(h("a", {class:"btn sm", href:`/api/bills/${b.id}/receipt`}, svg("down"), "Receipt"));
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
    if (row.children.length) card.append(row);
    return card;
  }

  // A decision cannot be changed later, so a claim with a warning asks once more.
  async function approve(button, b) {
    const warnings = (b.reasons || []).filter(r => r !== "waiting").map(r => REASONS[r][0]);
    if (warnings.length && !await confirmBox("Approve this claim?", `${money(b.paise)} for ${b.employee}. ${warnings.join(". ")}.`, "Approve anyway")) return;
    await decide(button, b, "approved", "");
  }

  async function reject(button, b) {
    const reason = h("textarea", {class:"input", rows:3, maxlength:300});
    const yes = await modal({ title: "Reject this claim?", body: [h("p", {class:"muted"}, `${money(b.paise)} for ${b.employee}.`),
      labelled("Reason (optional)", reason, "The employee can read this.")],
      actions: [{ label: "Cancel", value: false }, { label: "Reject claim", kind: "danger solid", submit: true, onClick: () => true }] });
    if (yes) await decide(button, b, "rejected", reason.value);
  }

  function decide(button, b, status, note) {
    return act(button, async () => {
      try {
        await api.post(`/api/bills/${b.id}/decision?status=${status}`, {note});
        toast(`${status === "approved" ? "Approved" : "Rejected"}: ${money(b.paise)} for ${b.employee}`, "ok");
        const card = tab === "attention" && !still && button.closest(".claim");          // decided: it leaves the list
        if (card) await card.animate([{opacity: 1}, {opacity: 0, transform: "translateX(24px)"}], {duration: 200, easing: "ease-in", fill: "forwards"}).finished;
      } catch (err) { toast(err.message, "bad"); }          // someone else may have decided: the list reloads either way
    }, "");
  }

  async function act(button, action, message) {
    button.disabled = true;
    try { await action(); await refresh(); say(message); }
    catch (err) { say(err.message, true); }
    finally { button.disabled = false; }
  }

  // ---- The form: rules, live limit, lost receipt, late reason, and filling in from the receipt
  const field = form.elements;
  let rules = null, checks = 0, timer = 0;

  // The receipt: a drop area laid over the real file input, so choosing, dropping, the keyboard and `required` stay the browser's.
  const drop = $("#drop");
  let shown;
  function showReceipt() {
    let file = field.receipt.files[0] || null;
    if (file === shown) return;
    const kind = file && (file.type || {pdf:"application/pdf", png:"image/png", jpg:"image/jpeg", jpeg:"image/jpeg"}[file.name.split(".").pop().toLowerCase()] || "other");
    const wrong = !file ? "" : !["application/pdf", "image/png", "image/jpeg"].includes(kind) ? "Use a PDF, JPEG or PNG file." : file.size > 5 * 1024 ** 2 ? "This file is larger than 5 MiB." : "";
    if (wrong) { field.receipt.value = ""; file = null; }
    shown = file;
    drop.classList.toggle("has-file", Boolean(file));
    $("#drop-title").textContent = file ? file.name : "Drop the receipt here, or choose a file";
    $("#drop-note").textContent = wrong || (file ? fileSize(file.size) : "PDF, JPEG or PNG, up to 5 MiB");
    $("#drop-note").classList.toggle("wrong", Boolean(wrong));
    $("#drop-clear").hidden = !file;
    const ico = clear($("#drop-ico"));
    ico.append(svg(kind === "application/pdf" ? "doc" : "receipt"));
    if (file && kind !== "application/pdf") {
      const reader = new FileReader();                 // a data: address, because the page may not show blob: images
      reader.onload = () => { if (shown === file) clear(ico).append(h("img", {src: reader.result, alt: ""})); };
      reader.readAsDataURL(file);
    }
  }
  for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, () => drop.classList.add("drag"));
  for (const type of ["dragleave", "drop"]) drop.addEventListener(type, () => drop.classList.remove("drag"));
  $("#drop-clear").onclick = () => { field.receipt.value = ""; update(); };
  async function loadRules() {
    rules = await api.get("/api/bills/rules");
    $("#lost-rule").textContent = `Without a receipt you can claim up to ${rupees(rules.declaration_max)}. You can do this ${rules.declarations_left} more ${rules.declarations_left === 1 ? "time" : "times"} this quarter.`;
    $("#lost").disabled = !rules.declarations_left;
    $("#lost").title = rules.declarations_left ? "" : `You have used your ${rules.declarations_per_quarter} lost-receipt claims for this quarter.`;
    const readers = rules.readers.join(" or ");
    $("#read-by").textContent = `This sends the file to ${readers} to read it.`;
    $("#check-note").hidden = !rules.bill_check;
    $("#check-note").textContent = `When you submit, ${readers} compares the receipt with your claim and checks if the bill looks original${rules.place_check ? ", and searches the web for the business on it" : ""}, to help HR. A person in HR decides.`;
    $("#late-rule").textContent = `Claims older than ${rules.deadline_days} days need a reason. HR decides if they are still accepted.`;
    update();
  }

  function update() {
    const lost = $("#lost").checked;
    $("#lost-box").hidden = !lost;
    $("#lost-true").required = field.declaration.required = lost;
    field.receipt.disabled = lost;
    drop.classList.toggle("off", lost);
    showReceipt();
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
      say(filled.length ? "Filled in from the receipt. Please check each value." : "Nothing could be read clearly. Please fill in the details yourself.");
      update();
    } catch (err) { say(err.message, true); }
    finally { button.disabled = false; button.textContent = "Fill in from receipt"; }
  };

  form.onsubmit = e => {
    e.preventDefault();
    const data = new FormData(form);                  // leaves out disabled fields
    if (!$("#lost").checked) data.delete("declaration");
    const button = e.submitter || form.querySelector(".btn.primary");
    button.textContent = "Submitting…";
    act(button, async () => {
      arrived = (await api.post("/api/bills", data)).id;
      month.value = data.get("spent_on").slice(0,7);
      form.reset();
      await loadRules();
      toast("Claim submitted", "ok");
    }, "").finally(() => { button.textContent = "Submit claim"; });
  };
  $("#budget").onsubmit = e => {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.currentTarget));
    act(e.submitter, () => api.put("/api/bills/budget?month=" + month.value, values), "Allowance saved.");
  };
  month.onchange = () => refresh().catch(err => say(err.message, true));
  period.onchange = month.onchange;
  await Promise.all([refresh(), loadRules()]).catch(err => { clear($("#list")); say(err.message, true); });
  return { refresh: month.onchange };          // for a page that keeps the form and only reloads the list
}
