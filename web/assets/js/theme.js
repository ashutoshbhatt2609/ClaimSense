// Night mode, applied before the page is drawn so it never flashes white. The switch itself is nightButton() in core.js.
// Light is the default; the choice is remembered on this device.
try {
  if (localStorage.getItem("claimsense-night") === "1") document.documentElement.dataset.theme = "night";
} catch { /* storage is blocked: stay light */ }
