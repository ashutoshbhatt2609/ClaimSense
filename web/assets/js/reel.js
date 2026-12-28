// One claim, seven cards on one level. The scroll position is the only clock: scrolling down brings the next card in from
// the right while the last one leaves to the left, scrolling up runs it backwards, and the order never changes.
// Without GSAP, or with reduced motion, the section keeps its plain layout: every card shown, nothing pinned.
(() => {
  const reel = document.getElementById("reel");
  if (!reel || !window.gsap || !window.ScrollTrigger) return;
  gsap.registerPlugin(ScrollTrigger);
  const $ = (s, from = reel) => from.querySelector(s);
  const scenes = [...reel.querySelectorAll(".scene")], last = scenes.length - 1;
  const FIRST = 0.35, TURN = 0.75, REST = 0.65;                 // the first card's rest, one change of card, one rest
  const leaves = (i) => FIRST + i * (TURN + REST);               // when card i starts to go
  const lands = (i) => (i ? leaves(i - 1) + TURN : 0);           // when card i stands in the middle
  const END = lands(last) + REST;

  // The answer is written word by word, so each word is its own element (screen readers get the whole sentence).
  const reply = $(".reply"), text = reply.textContent;
  reply.replaceChildren(Object.assign(document.createElement("span"), { className: "sr-only", textContent: text }),
    ...text.split(" ").map((w) => { const s = document.createElement("span"); s.textContent = w + " "; s.setAttribute("aria-hidden", "true"); return s; }));
  const words = [...reply.children].slice(1);

  gsap.matchMedia().add({ wide: "(min-width: 861px)", phone: "(max-width: 860px)", still: "(prefers-reduced-motion: reduce)" }, (ctx) => {
    if (ctx.conditions.still) return;
    reel.classList.add("motion");
    const row = $(".row"), out = () => innerWidth / 2 + row.offsetWidth / 2 + 24;     // from the middle to just off the screen
    let shown = -1;
    const show = (time) => {
      let i = 0;
      while (i < last && time > leaves(i) + TURN / 2) i++;
      if (i === shown) return;
      shown = i;
      scenes.forEach((s, n) => { s.inert = n !== i; });
    };

    const tl = gsap.timeline({
      defaults: { ease: "power2.out", duration: 0.3 },
      scrollTrigger: { trigger: reel, start: "top top", end: () => "+=" + innerHeight * (ctx.conditions.wide ? 4.2 : 3.2),
        pin: $(".stage"), scrub: 0.6, invalidateOnRefresh: true, anticipatePin: 1 },
      onUpdate() { show(this.time()); },
    });
    scenes.forEach((scene, i) => {
      const at = lands(i), go = leaves(i), move = { duration: TURN, ease: "power2.inOut" };
      if (i) tl.fromTo(scene, { x: out }, { x: 0, ...move }, at - TURN);
      if (i < last) tl.to(scene, { x: () => -out(), ...move }, go);
      const push = $("[data-press]", scene), after = $(".after", scene);
      if (push) tl.to(push, { scale: 0.93, duration: 0.06 }, at + 0.06).to(push, { scale: 1, duration: 0.1 }, at + 0.12);
      if (after) tl.fromTo(after, { opacity: 0, y: 8 }, { opacity: 1, y: 0, duration: 0.14 }, at + 0.2);
    });
    tl.fromTo($(".ask"), { opacity: 0, y: 14 }, { opacity: 1, y: 0, duration: 0.14 }, lands(3) - 0.3)
      .fromTo(words, { opacity: 0 }, { opacity: 1, duration: 0.05, stagger: 0.035, ease: "none" }, lands(3) - 0.08)
      .fromTo($(".upload i"), { scaleX: 0 }, { scaleX: 1, duration: 0.3, ease: "power1.inOut" }, lands(4) - 0.12)
      .fromTo($(".stamp"), { opacity: 0, scale: 1.8 }, { opacity: 1, scale: 1, duration: 0.12, ease: "power3.in" }, lands(5) + 0.2)
      .set({}, {}, END);
    show(0);
    return () => {
      reel.classList.remove("motion");
      scenes.forEach((s) => { s.inert = false; });
    };
  });
  document.fonts?.ready.then(() => ScrollTrigger.refresh());
})();
