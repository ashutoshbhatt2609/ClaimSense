import { api, clear, h } from "./core.js";

export async function mountClaims(target, user) {
  const template = document.createElement("template");
  template.innerHTML = `<main class="stack" style="max-width:960px;margin:auto;padding:24px"><h1>Claims</h1>
<form id="submit-bill" class="card stack" style="padding:18px"><h2>Submit a bill</h2>
<label>Expense date<input class="input" name="spent_on" type="date" required></label>
<label>Amount (INR)<input class="input" name="amount" type="number" min=".01" max="10000000" step=".01" required></label>
<label>Expense type<select class="input" name="category"><option value="other">Other or multi-night expense</option><option value="hotel">Hotel · one night</option></select></label>
<label>Expense city<input class="input" name="city" maxlength="80"></label>
<label>Receipt (PDF, JPEG or PNG, up to 5 MiB)<input name="receipt" type="file" accept=".pdf,.png,.jpg,.jpeg" required></label>
<button class="btn primary">Submit for review</button></form>
<label>Reporting month<input id="month" class="input" type="month" required></label>
<section id="hr" hidden><h2>Monthly team allowances</h2><form id="budget" class="row"><label>Team<input class="input" name="team" maxlength="80" list="teams" required></label><datalist id="teams"></datalist><label>Allocated INR<input class="input" name="amount" type="number" min="0" max="10000000" step=".01" required></label><button class="btn">Save allowance</button></form><div id="totals"></div><a class="btn" id="export">Download monthly Excel</a></section>
<p id="claim-status" role="status"></p><h2>Claim history</h2><label>Show claims<select class="input" id="period"><option value="all">All dates</option><option value="month">Reporting month</option></select></label><label id="sort-control">Review order<select class="input" id="sort"><option value="priority">Pending first · highest priority</option><option value="date">Newest expense first</option><option value="amount">Largest amount first</option></select></label><section id="list" class="stack"></section></main>`;
  const panel = template.content.firstElementChild;
  target.replaceChildren(panel);
  const $ = selector => panel.querySelector(selector);
  const admin = user.role === "admin";
  const month = $("#month");
  const today = new Date();
  month.value = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}`;
  $("#hr").hidden = !admin;

  $("#sort-control").hidden = !admin;
  const money = paise => (paise / 100).toLocaleString("en-IN", {style:"currency", currency:"INR"});
  let revision = 0;

  async function refresh() {
    const current = ++revision;
    clear($("#list"));
    clear($("#totals"));
    $("#export").removeAttribute("href");
    if (!month.value) return;
    const query = "?month=" + encodeURIComponent(month.value);
    const data = await api.get("/api/bills" + query + "&all_dates=" + ($("#period").value === "all"));
    if (current !== revision) return;
    $("#export").href = "/api/bills/excel" + query;
    clear($("#teams")).append(...data.teams.map(t => h("option", {value:t.team})));
    for (const t of data.teams) {
      const allowance = t.budget === null ? "No allowance set" : `Allocated ${money(t.budget)} · Remaining ${money(t.budget - t.approved)}`;
      $("#totals").append(h("p", {}, `${t.team} · ${allowance} · Approved ${money(t.approved)} · Pending ${money(t.pending)}`));
    }
    renderBills(data.bills);
    $("#sort").onchange = () => renderBills(data.bills);
  }

  function renderBills(rows) {
    clear($("#list"));
    const rank = {high: 0, normal: 1, low: 2};
    const bills = [...rows];
    if (admin && $("#sort").value === "priority") {
      const order = b => b.status === "pending" ? rank[b.priority || "normal"] : 3;
      bills.sort((a, b) => order(a) - order(b));
    } else if (admin && $("#sort").value === "amount") {
      bills.sort((a, b) => b.paise - a.paise);
    }
    if (!bills.length) $("#list").append(h("p", {}, "No claims for the selected dates."));
    for (const b of bills) {
      const card = h("article", {class:"card stack",style:{padding:"16px"}},
        h("b", {}, `${money(b.paise)} · ${b.status}`),
        h("p", {}, `${b.employee} · ${b.team} · ${b.spent_on}`),
        h("p", {}, b.category === "hotel" ? "Hotel · one night" : "Other or multi-night expense"), h("p", {}, b.check), h("a", {href:`/api/bills/${b.id}/receipt`}, "Download receipt"));
      if (admin && b.status === "pending" && b.employee !== user.email) {
        const priority = h("select", {class:"input", onchange: async e => {
          const select = e.currentTarget;
          const requested = select.value;
          select.value = b.priority || "normal";
          await act(select, () => api.put(`/api/bills/${b.id}/priority?priority=${requested}`), "Priority saved.");
        }}, ...["high", "normal", "low"].map(value => h("option", {value}, value[0].toUpperCase() + value.slice(1))));
        priority.value = b.priority || "normal";
        card.append(h("label", {}, "Review priority", priority));
        for (const [label, status] of [["Approve","approved"],["Reject","rejected"]]) {
          card.append(h("button", {class:"btn", onclick:e => act(e.currentTarget, async () => {
            await api.post(`/api/bills/${b.id}/decision?status=${status}`);
          }, "Decision saved.")}, label));
        }
      }
      $("#list").append(card);
    }
  }

  async function act(button, action, message) {
    button.disabled = true;
    try { await action(); await refresh(); $("#claim-status").textContent = message; }
    catch (err) { $("#claim-status").textContent = err.message; }
    finally { button.disabled = false; }
  }
  $("#submit-bill").onsubmit = e => {
    e.preventDefault();
    const form = e.currentTarget, data = new FormData(form);
    act(e.submitter, async () => {
      await api.post("/api/bills", data);
      month.value = data.get("spent_on").slice(0,7);
      form.reset();
    }, "Bill submitted for HR review.");
  };
  $("#budget").onsubmit = e => {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.currentTarget));
    act(e.submitter, () => api.put("/api/bills/budget?month=" + month.value, values), "Allowance saved.");
  };
  month.onchange = () => refresh().catch(err => { $("#claim-status").textContent = err.message; });
  $("#period").onchange = month.onchange;
  await refresh().catch(err => { $("#claim-status").textContent = err.message; });
}
