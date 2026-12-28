// Runs before first paint. Marks the page as "about to animate" so the intro can start from hidden without a flash.
// With reduced motion the mark is never set, and if the animation scripts do not arrive it is removed again,
// so the page always ends up fully visible.
(() => {
  const root = document.documentElement;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  root.classList.add("motion-ready");
  setTimeout(() => { if (!window.__landingMotion) root.classList.remove("motion-ready"); }, 3000);
})();
