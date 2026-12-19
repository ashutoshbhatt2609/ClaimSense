import { api, errorBox, h, logo, svg, GOOGLE_G, $ } from "./core.js";

$("#brand").append(logo());

const ERRORS = {
  no_account: "That Google account can't sign in to ClaimSense right now. Contact your HR team.",
  domain_not_allowed: "Use your work Google account. Personal Google accounts can't sign in here.",
  email_unverified: "Google hasn't verified that email address, so it can't be used to sign in.",
  cancelled: "Google sign-in was cancelled.",
  expired: "That sign-in attempt expired. Please try again.",
  rate_limited: "Too many sign-in attempts. Wait a few minutes and try again.",
  invalid_token: "Google sign-in could not be verified. Please try again.",
  exchange_failed: "We couldn't reach Google just now. Please try again.",
  sso_no_account: "You don't have a ClaimSense account yet, or it is switched off. Contact your HR team.",
  sso_refused: "Your company's sign-in service didn't complete the sign-in. Please try again.",
  sso_unavailable: "We couldn't reach your company's sign-in service. Please try again in a few minutes.",
  google_error: "Google sign-in didn't complete. Please try again.",
};

const form = $("#login");
const next = new URLSearchParams(location.search).get("next");
const safeNext = next && next.startsWith("/") && !next.startsWith("//") ? next : null;

const err = new URLSearchParams(location.search).get("error");
if (err) {
  errorBox($("#error"), ERRORS[err] || ERRORS.google_error);
  history.replaceState(null, "", location.pathname + (next ? `?next=${encodeURIComponent(next)}` : ""));
}

api.get("/api/auth/providers").then((p) => {
  if (!p.google && !p.sso) return;
  const href = (kind) => `/api/auth/${kind}/start${safeNext ? `?next=${encodeURIComponent(safeNext)}` : ""}`;
  if (p.sso) $("#sso").append(h("a", { class: "btn google", href: href("sso") }, svg("key"), `Continue with ${p.sso}`));
  if (p.google) $("#sso").append(
    h("a", { class: "btn google", href: href("google") }, h("span", { class: "g", html: GOOGLE_G }), "Continue with Google"),
    h("p", { class: "small muted", style: { margin: "-4px 0 0" } }, "No account yet? Continue with Google and send your HR team a request."));
  $("#sso").append(h("div", { class: "divider" }, h("span", {}, "or use your password")));
  $("#sso").classList.remove("hidden");
}).catch(() => {});

api.get("/api/auth/me", { quiet401: true })
  .then((me) => { location.replace(safeNext || (me.user.role === "admin" ? "/admin" : "/app")); })
  .catch(() => $("#email").focus());

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("#email").value.trim(), password = $("#password").value;
  if (!email || !password) { errorBox($("#error"), "Enter your email and password."); return; }
  const btn = $("#submit");
  btn.disabled = true; btn.textContent = "Signing in…";
  try {
    const r = await api.post("/api/auth/login", { email, password }, { quiet401: true });
    const role = r.user.role;
    location.replace(safeNext && (role === "admin" || !safeNext.startsWith("/admin")) ? safeNext : role === "admin" ? "/admin" : "/app");
  } catch (err) {
    errorBox($("#error"), err.message);
    btn.disabled = false; btn.textContent = "Sign in";
    $("#password").select();
  }
});
