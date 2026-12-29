// One claim, seven cards on one level. The scroll position moves the cards: scrolling down brings the next one in from the
// right while the last one leaves to the left, scrolling up runs it backwards, and the order never changes.
// What happens on a card (a press, a stamp, an answer) plays at its own natural speed when the card lands, so it looks the
// same however fast the page is scrolled and never stops halfway.
// Without GSAP, or with reduced motion, the section keeps its plain layout: every card shown, nothing held.
(() => {
  const reel = document.getElementById("reel");
  if (!reel || !window.gsap || !window.ScrollTrigger) return;
  gsap.registerPlugin(ScrollTrigger);
  const $ = (s, from = reel) => from.querySelector(s);
  const scenes = [...reel.querySelectorAll(".scene")], last = scenes.length - 1;
  const FIRST = 0.4, TURN = 1, REST = 0.9, STEP = 122;           // the first card's rest, one change of card, one rest; STEP is in % of a card
  const leaves = (i) => FIRST + i * (TURN + REST);               // when card i starts to go
  const lands = (i) => (i ? leaves(i - 1) + TURN : 0);           // when card i stands in the middle

  // The answer is written word by word, so each word is its own element (screen readers get the whole sentence).
  const reply = $(".reply"), text = reply.textContent;
  reply.replaceChildren(Object.assign(document.createElement("span"), { className: "sr-only", textContent: text }),
    ...text.split(" ").map((w) => { const s = document.createElement("span"); s.textContent = w + " "; s.setAttribute("aria-hidden", "true"); return s; }));
  const words = [...reply.children].slice(1);

  // The small story of one card, paused until the card lands.
  const story = (scene) => {
    const tl = gsap.timeline({ paused: true, defaults: { ease: "power2.out" } });
    const push = $("[data-press]", scene), after = $(".after", scene), stamp = $(".stamp", scene), bar = $(".upload i", scene);
    if (push) tl.to(push, { scale: 0.95, duration: 0.12 }, 0.15).to(push, { scale: 1, duration: 0.26 }, 0.29);
    if (push && after) tl.to(push.closest(".pair") || push, { opacity: 0, duration: 0.2, ease: "none" }, 0.42);
    if (bar) tl.fromTo(bar, { scaleX: 0 }, { scaleX: 1, duration: 0.7, ease: "power2.inOut" }, 0);
    if (after) tl.fromTo(after, { opacity: 0, scale: 0.97 }, { opacity: 1, scale: 1, duration: 0.32 }, push ? 0.54 : 0.68);
    if (stamp) tl.fromTo(stamp, { opacity: 0, scale: 1.7 }, { opacity: 1, scale: 0.96, duration: 0.17, ease: "power2.in" }, 0.5)
      .to(stamp, { scale: 1, duration: 0.2 });
    if (scene.contains(reply)) tl.fromTo(reply, { opacity: 0 }, { opacity: 1, duration: 0.2, ease: "none" }, 0.1)
      .fromTo(words, { opacity: 0 }, { opacity: 1, duration: 0.16, stagger: 0.07, ease: "none" }, 0.22);
    return tl;
  };

  gsap.matchMedia().add("(prefers-reduced-motion: no-preference)", () => {
    reel.classList.add("motion");
    const stories = scenes.map(story), told = scenes.map(() => false);
    let shown = -1;
    const show = (time) => {
      let i = 0;
      while (i < last && time > leaves(i) + TURN / 2) i++;
      if (i !== shown) scenes.forEach((s, n) => { s.inert = n !== i; });
      shown = i;
      told.forEach((was, n) => {
        const now = time >= lands(n) - TURN * 0.12;
        if (now === was) return;
        told[n] = now;
        // Played on the card in view. A card the scroll has already passed goes straight to its end.
        if (n === i) stories[n][now ? "play" : "reverse"](); else stories[n].progress(now ? 1 : 0).pause();
      });
    };

    // Real page positions, read only when ScrollTrigger refreshes. "top top" would be wrong after a resize or a reload in the
    // middle of the section: the page scrolls smoothly (landing.css), so ScrollTrigger cannot jump to the top to measure.
    const top = () => Math.round(reel.getBoundingClientRect().top + scrollY);
    const tl = gsap.timeline({
      scrollTrigger: { trigger: reel, start: top, end: () => top() + reel.offsetHeight - innerHeight, scrub: 0.5, toggleClass: "live" },
      onUpdate() { show(this.time()); },
    });
    scenes.forEach((scene, i) => {
      const go = leaves(i), move = { duration: TURN, ease: "sine.inOut" }, fade = { duration: TURN * 0.5, ease: "none" };
      if (i) tl.fromTo(scene, { xPercent: STEP }, { xPercent: 0, ...move }, go - REST - TURN)
        .fromTo(scene, { autoAlpha: 0 }, { autoAlpha: 1, ...fade }, go - REST - TURN);
      if (i < last) tl.to(scene, { xPercent: -STEP, ...move }, go).to(scene, { autoAlpha: 0, ...fade }, go + TURN * 0.5);
    });
    tl.set({}, {}, lands(last) + REST);
    show(0);
    return () => {
      reel.classList.remove("motion", "live");
      scenes.forEach((s) => { s.inert = false; });
    };
  });
  document.fonts?.ready.then(() => ScrollTrigger.refresh());
})();
