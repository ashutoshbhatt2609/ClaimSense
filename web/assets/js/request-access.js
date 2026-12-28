import { api, errorBox, h, logo, clear, $ } from "./core.js";

$("#brand").append(logo());

function showStatus(r) {
  const box = clear($("#status"));
  if (r.status === "pending") {
    $("#title").textContent = "Request sent";
    $("#lead").textContent = "";
    box.append(h("div", { class: "alert ok" }, h("div", {},
      h("b", {}, "Your request is waiting for HR. "),
      `It is addressed to ${r.hr_email}, and every HR admin sees it when they sign in. Once it is approved, come back and choose `,
      h("b", {}, "Continue with Google"), " to sign in.")));
    $("#submit").textContent = "Update request";
  } else if (r.status === "approved") {
    $("#title").textContent = "You're in";
    $("#lead").textContent = "";
    $("#fields").classList.add("hidden");
    box.append(h("div", { class: "alert ok" }, h("div", {}, "HR approved your request. ", h("a", { href: "/api/auth/google/start" }, "Continue with Google"), " to sign in.")));
  } else if (r.status === "rejected") {
    $("#title").textContent = "Request not approved";
    $("#lead").textContent = "";
    $("#fields").classList.add("hidden");
    box.append(h("div", { class: "alert warn" }, h("div", {}, "HR did not approve this request.", r.decision_note ? ` Their note: ${r.decision_note}` : "",
      " Please contact your HR team directly.")));
  }
}

(async () => {
  try {
    const r = await api.get("/api/access/me", { quiet401: true });
    $("#email").value = r.email;
    $("#name").value = r.name || "";
    const hr = $("#hr");
    hr.append(h("option", { value: "" }, r.contacts.length ? "Select your HR contact" : "No active HR contact available"));
    for (const c of r.contacts) {
      const duplicate = r.contacts.some(other => other.name === c.name && other.email !== c.email);
      hr.append(h("option", { value: c.email }, duplicate ? `${c.name} (${c.email})` : c.name));
    }
    hr.value = r.hr_email || (r.contacts.length === 1 ? r.contacts[0].email : "");
    const syncEmail = () => { $("#hr-email").value = hr.value; };
    hr.addEventListener("change", syncEmail);
    syncEmail();
    if (!r.contacts.length) {
      hr.disabled = true;
      $("#submit").disabled = true;
    }
    $("#dept").value = r.department || "";
    $("#note").value = r.note || "";
    if (r.status === "draft") {
      $("#lead").textContent = "You don't have a ClaimSense account yet. Ask your HR team to give you access.";
    }
    $("#fields").classList.remove("hidden");
    showStatus(r);
    (r.name ? $("#hr") : $("#name")).focus();
  } catch (e) {
    $("#lead").textContent = "";
    errorBox($("#error"), e.message);
    $("#status").append(h("a", { class: "btn", href: "/login" }, "Back to sign in"));
  }
})();

$("#req").addEventListener("submit", async (e) => {
  e.preventDefault();
  clear($("#error"));
  const name = $("#name").value.trim(), hr = $("#hr").value.trim();
  if (!name || !hr) { errorBox($("#error"), "Enter your name and select your HR contact."); return; }
  const btn = $("#submit");
  btn.disabled = true;
  try {
    const r = await api.post("/api/access/submit", { name, hr_email: hr, department: $("#dept").value.trim() || null,
      note: $("#note").value.trim() || null }, { quiet401: true });
    showStatus(r);
  } catch (err) {
    errorBox($("#error"), err.message);
  } finally {
    btn.disabled = false;
  }
});
