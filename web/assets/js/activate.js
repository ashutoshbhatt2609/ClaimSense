import { api, errorBox, h, logo, passwordChecks, clear, $ } from "./core.js";

const token = new URLSearchParams(location.search).get("token") || "";
history.replaceState(null, "", "/activate");          // keep the one-time token out of history and referrers
$("#brand").append(logo());
let email = "";

function renderChecks() {
  clear($("#checks")).append(...passwordChecks($("#pw").value, email).map(([label, ok]) => h("li", { class: ok ? "ok" : "" }, label)));
}

(async () => {
  if (!token) { $("#lead").textContent = ""; errorBox($("#error"), "This page needs the activation link HR sent you."); return; }
  try {
    const info = await api.get("/api/auth/invite?token=" + encodeURIComponent(token), { quiet401: true });
    email = info.email;
    $("#title").textContent = `Welcome, ${info.name.split(" ")[0]}`;
    $("#lead").textContent = "Choose a password to finish setting up your ClaimSense account.";
    $("#email").value = info.email;
    $("#fields").classList.remove("hidden");
    renderChecks();
    $("#pw").focus();
  } catch (e) {
    $("#lead").textContent = "";
    errorBox($("#error"), e.message);
  }
})();

$("#pw").addEventListener("input", renderChecks);
$("#activate").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pw = $("#pw").value;
  if (passwordChecks(pw, email).some(([, ok]) => !ok)) { errorBox($("#error"), "Your password does not meet the requirements yet."); return; }
  if (pw !== $("#pw2").value) { errorBox($("#error"), "The two passwords do not match."); return; }
  const btn = $("#submit");
  btn.disabled = true;
  try {
    const r = await api.post("/api/auth/activate", { token, password: pw }, { quiet401: true });
    location.replace(r.user.role === "admin" ? "/admin" : "/app");
  } catch (err) {
    errorBox($("#error"), err.message);
    btn.disabled = false;
  }
});
