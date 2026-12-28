// Runs before first paint, so nothing flashes.
// "js" switches on the layouts that need landing.js (the stacked copies). "anim" switches on the entrance
// motion and is never set when the visitor prefers reduced motion. If landing.js does not arrive, both are
// taken off again and the page falls back to its plain, fully visible state.
(() => {
  const root = document.documentElement;
  root.classList.add("js");
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) root.classList.add("anim");
  setTimeout(() => { if (!window.__landing) root.classList.remove("js", "anim"); }, 3000);
})();
