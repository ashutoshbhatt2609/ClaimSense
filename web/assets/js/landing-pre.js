// Runs before first paint, so nothing flashes.
// "anim" switches on the entrance motion and is never set when the visitor prefers reduced motion. If landing.js does
// not arrive, it is taken off again and the page falls back to its plain, fully visible state.
(() => {
  const root = document.documentElement;
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) root.classList.add("anim");
  setTimeout(() => { if (!window.__landing) root.classList.remove("anim"); }, 3000);
})();
