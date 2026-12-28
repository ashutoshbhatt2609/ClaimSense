// Landing page behaviour: the cap checker, the workspace tabs, the navigation state and the motion.
// The checker and tabs are plain JavaScript and work without GSAP. Motion is one family throughout:
// long ease-out entrances with no bounce, short staggers, and scroll-linked scenes in "How it works".
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const html = document.documentElement;
  const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });

  // ---------------------------------------------------------------- cap checker
  // Nightly hotel caps from the sample policy (policies/travel.md, clause TRV-3.1).
  const CAPS = { l12: { t1: 3500, t2: 2500 }, l3: { t1: 5000, t2: 3500 }, l45: { t1: 8000, t2: 5500 } };
  const checker = $("#checker");
  if (checker) {
    const amount = $("#amount"), charge = $("#charge"), verdict = $("#verdict");
    const fill = $("#meter-fill"), capMark = $("#meter-cap"), capLabel = $("#cap-label");
    const min = Number(amount.min), max = Number(amount.max);
    const update = () => {
      const cap = CAPS[checker.elements.grade.value][checker.elements.tier.value];
      const value = amount.valueAsNumber, difference = value - cap;
      charge.value = inr.format(value);
      fill.style.transform = `scaleX(${Math.max(.015, (value - min) / (max - min))})`;
      capMark.style.left = `${((cap - min) / (max - min)) * 100}%`;
      capLabel.textContent = `Cap ${inr.format(cap)}`;
      checker.classList.toggle("is-over", difference > 0);
      verdict.textContent = difference > 0 ? `Above nightly cap. ${inr.format(difference)} over the limit.`
        : difference < 0 ? `Within nightly cap. ${inr.format(-difference)} below the limit.`
        : "Within nightly cap. Exactly at the limit.";
    };
    checker.addEventListener("input", update);
    checker.addEventListener("submit", (e) => e.preventDefault());
    update();
  }

  // ---------------------------------------------------------------- workspace tabs
  const seg = $(".seg");
  if (seg) {
    const tabs = $$('[role="tab"]', seg);
    const select = (index, focus = false) => {
      tabs.forEach((tab, i) => {
        const on = i === index, panel = $("#" + tab.getAttribute("aria-controls"));
        tab.setAttribute("aria-selected", String(on));
        tab.tabIndex = on ? 0 : -1;
        panel.hidden = !on;
        if (on) {
          $$("li", panel).forEach((li, k) => li.style.setProperty("--i", k));
          panel.classList.remove("swap");
          void panel.offsetWidth;                       // restart the entrance for the new panel
          panel.classList.add("swap");
        }
      });
      seg.dataset.on = String(index);
      if (focus) tabs[index].focus();
    };
    tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => select(i));
      tab.addEventListener("keydown", (e) => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (step) { e.preventDefault(); select((i + step + tabs.length) % tabs.length, true); }
        if (e.key === "Home") { e.preventDefault(); select(0, true); }
        if (e.key === "End") { e.preventDefault(); select(tabs.length - 1, true); }
      });
    });
  }

  // ---------------------------------------------------------------- navigation state
  const nav = $("#nav");
  const onScroll = () => nav.classList.toggle("scrolled", window.scrollY > 24);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();
  if ("IntersectionObserver" in window) {
    const links = new Map($$("#nav nav a").map((a) => [a.getAttribute("href").slice(1), a]));
    const seen = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        links.forEach((a, id) => a.classList.toggle("on", id === entry.target.id));
      }
    }, { rootMargin: "-45% 0px -50% 0px" });
    links.forEach((_, id) => { const section = document.getElementById(id); if (section) seen.observe(section); });
  }

  // ---------------------------------------------------------------- motion
  if (!html.classList.contains("motion-ready")) return;
  if (!window.gsap || !window.ScrollTrigger) { html.classList.remove("motion-ready"); return; }
  window.__landingMotion = true;
  gsap.registerPlugin(ScrollTrigger);
  gsap.defaults({ ease: "expo.out", duration: 1 });

  // Words fade in one after another, like an answer being written.
  const words = (el) => {
    const parts = el.textContent.trim().split(/\s+/);
    el.replaceChildren(...parts.flatMap((word, i) => {
      const span = document.createElement("span");
      span.textContent = word;
      return i ? [" ", span] : [span];
    }));
    return Array.from(el.children);
  };

  // Intro: navigation, headline, copy, then the product preview assembles and plays one short story.
  const wide = matchMedia("(min-width: 941px)").matches;
  const tilt = wide ? 5 : 0;                              // the receipt rests tilted only where it floats beside the window
  const heroWords = words($("#hero-answer"));
  const intro = gsap.timeline({ delay: .1, onComplete: () => { html.dataset.introDone = "1"; } });
  intro
    .fromTo(".nav", { autoAlpha: 0, y: -18 }, { autoAlpha: 1, y: 0, duration: .9 }, 0)
    .fromTo(".hero h1 .line > span", { y: 0, yPercent: 110 }, { yPercent: 0, duration: 1.15, stagger: .1 }, .1)
    .fromTo("[data-intro]", { autoAlpha: 0, y: 16 }, { autoAlpha: 1, y: 0, duration: .9, stagger: .08 }, .4)
    .fromTo(".window", { autoAlpha: 0, y: 56, scale: .965 }, { autoAlpha: 1, y: 0, scale: 1, duration: 1.3 }, .6)
    .fromTo(".receipt", { autoAlpha: 0, y: 70, rotation: tilt + 11 }, { autoAlpha: 1, y: 0, rotation: tilt, duration: 1.25 }, .9)
    .fromTo(".status-card", { autoAlpha: 0, y: 56 }, { autoAlpha: 1, y: 0, duration: 1.15 }, 1.02)
    .fromTo(".window .bubble.q", { autoAlpha: 0, y: 12, scale: .96, transformOrigin: "100% 100%" }, { autoAlpha: 1, y: 0, scale: 1, duration: .7 }, 1.25)
    .fromTo(".window .bubble.a", { autoAlpha: 0, y: 12, scale: .96, transformOrigin: "0% 100%" }, { autoAlpha: 1, y: 0, scale: 1, duration: .7 }, 1.75)
    .fromTo(heroWords, { opacity: 0 }, { opacity: 1, duration: .25, stagger: .045, ease: "none" }, 1.9)
    .fromTo(".window .cite", { autoAlpha: 0, x: -8 }, { autoAlpha: 1, x: 0, duration: .6 }, 2.6)
    .fromTo("#hero-pill", { autoAlpha: 0, scale: .82 }, { autoAlpha: 1, scale: 1, duration: .6 }, 2.85)
    .fromTo(".status-card li i", { scale: 0 }, { scale: 1, duration: .5, stagger: .16 }, 3.0)
    .fromTo(".stage-note", { autoAlpha: 0 }, { autoAlpha: 1, duration: .8, ease: "none" }, 2.2);

  // Soft colour fields drift very slowly so the glass has something alive behind it.
  $$(".hero .mist i").forEach((blob, i) => {
    gsap.to(blob, { x: [44, -36, 28][i], y: [26, 34, -22][i], duration: 16 + i * 3, ease: "sine.inOut", yoyo: true, repeat: -1 });
  });

  // Depth: the preview layers move apart a little as the hero scrolls away, and follow the pointer on desktops.
  const layers = $$("#stage [data-depth]");
  const drift = gsap.timeline({ defaults: { ease: "none" }, scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: .6 } })
    .to(".hero .mist", { yPercent: 12 }, 0);
  if (wide) drift.to(".window", { yPercent: -3 }, 0).to(".receipt", { yPercent: -34 }, 0).to(".status-card", { yPercent: -52 }, 0);
  if (wide && matchMedia("(pointer: fine)").matches) {
    const movers = layers.map((el) => ({
      depth: Number(el.dataset.depth),
      x: gsap.quickTo(el, "x", { duration: .9, ease: "power3.out" }),
      y: gsap.quickTo(el, "y", { duration: .9, ease: "power3.out" }),
    }));
    const hero = $(".hero");
    hero.addEventListener("pointermove", (e) => {
      if (!html.dataset.introDone) return;
      const nx = e.clientX / window.innerWidth - .5, ny = e.clientY / window.innerHeight - .5;
      for (const m of movers) { m.x(nx * m.depth * 2); m.y(ny * m.depth * 1.4); }
    });
    hero.addEventListener("pointerleave", () => { for (const m of movers) { m.x(0); m.y(0); } });
  }

  // Sections rise in as they arrive; neighbours follow each other closely.
  ScrollTrigger.batch("[data-reveal]", {
    start: "top 88%", once: true,
    onEnter: (els) => gsap.fromTo(els, { autoAlpha: 0, y: 28 },
      { autoAlpha: 1, y: 0, duration: 1.05, stagger: .07, overwrite: true, clearProps: "transform" }),
  });

  // How it works: on wide screens the section pins and scrolling plays the four scenes.
  const reel = $(".reel");
  const steps = $$(".step", reel), scenes = $$(".scene", reel);
  const media = gsap.matchMedia();
  media.add("(min-width: 941px)", () => {
    reel.classList.add("motion");
    const wrapped = steps.map((step) => {                 // lets the description of inactive steps fold away
      const p = $(".step-text p", step), inner = document.createElement("span");
      inner.append(...p.childNodes);
      p.append(inner);
      return [p, inner];
    });
    let active = 0;
    const setActive = (index) => {
      if (index === active) return;
      active = index;
      steps.forEach((step, i) => step.classList.toggle("is-active", i === index));
    };
    const typed = words($(".scene-ask .typed"));
    const receipt = $(".mini-receipt");
    const tl = gsap.timeline({
      defaults: { ease: "none" },
      scrollTrigger: {
        trigger: reel, start: "top top", end: "+=320%", pin: true, scrub: .6, invalidateOnRefresh: true,
        onUpdate: (self) => setActive(Math.min(3, Math.floor(self.progress * 4 + .1))),
      },
    });
    tl.fromTo(".rail i", { scaleY: 0 }, { scaleY: 1, duration: 4 }, 0);
    scenes.forEach((scene, i) => {
      if (i) tl.fromTo(scene, { autoAlpha: 0, y: 36 }, { autoAlpha: 1, y: 0, duration: .3, ease: "power2.out" }, i - .1);
      if (i < 3) tl.to(scene, { autoAlpha: 0, y: -28, duration: .2, ease: "power2.in" }, i + .72);
    });
    // 01 ask: the answer is written, then its clause appears
    tl.fromTo(typed, { opacity: 0 }, { opacity: 1, duration: .05, stagger: .022 }, .06)
      .fromTo(".scene-ask .cite", { autoAlpha: 0, x: -8 }, { autoAlpha: 1, x: 0, duration: .12, ease: "power2.out" }, .5);
    // 02 upload: the form fills row by row, the file attaches, the button is pressed
    tl.fromTo(".form-mock .row", { autoAlpha: 0, x: -14 }, { autoAlpha: 1, x: 0, duration: .14, stagger: .07, ease: "power2.out" }, 1.12)
      .fromTo(".form-mock .file", { autoAlpha: 0, scale: .92 }, { autoAlpha: 1, scale: 1, duration: .14, ease: "power2.out" }, 1.42)
      .to(".form-mock .btn-mock", { scale: .95, duration: .05 }, 1.6)
      .to(".form-mock .btn-mock", { scale: 1, duration: .08 }, 1.65);
    // 03 check: a scan passes over the receipt, the meter fills to the amount, the verdict lands
    tl.fromTo(".scan", { y: -46, opacity: 1 }, { y: () => receipt.offsetHeight, duration: .36, ease: "power1.inOut" }, 2.14)
      .to(".scan", { opacity: 0, duration: .04 }, 2.5)
      .fromTo(".scene-check .meter i", { scaleX: 0 }, { scaleX: 1, duration: .34, ease: "power2.out" }, 2.28)
      .fromTo(".scene-check .pill", { autoAlpha: 0, scale: .85 }, { autoAlpha: 1, scale: 1, duration: .14, ease: "power3.out" }, 2.56)
      .fromTo(".scene-check .clause", { autoAlpha: 0 }, { autoAlpha: 1, duration: .1 }, 2.64);
    // 04 review: the queue arrives, HR presses Approve, the status changes
    tl.fromTo(".queue-mock > *", { autoAlpha: 0, y: 14 }, { autoAlpha: 1, y: 0, duration: .14, stagger: .06, ease: "power2.out" }, 3.1)
      .to(".btn-mock.approve", { scale: .93, duration: .05 }, 3.46)
      .to(".btn-mock.approve", { scale: 1, duration: .08 }, 3.51)
      .fromTo(".q-row.main .wait", { opacity: 1 }, { opacity: 0, duration: .06 }, 3.52)
      .fromTo(".q-row.main .approved", { autoAlpha: 0, scale: .8 }, { autoAlpha: 1, scale: 1, duration: .16, ease: "power3.out" }, 3.56)
      .to(".q-actions", { autoAlpha: .35, duration: .1 }, 3.6)
      .set({}, {}, 4);
    return () => {
      reel.classList.remove("motion");
      wrapped.forEach(([p, inner]) => p.replaceChildren(...inner.childNodes));
      steps.forEach((step, i) => step.classList.toggle("is-active", i === 0));
    };
  });
  media.add("(max-width: 940px)", () => {
    ScrollTrigger.batch(".step", {
      start: "top 86%", once: true,
      onEnter: (els) => gsap.fromTo(els, { autoAlpha: 0, y: 28 }, { autoAlpha: 1, y: 0, duration: 1.05, stagger: .08 }),
    });
  });

  // Fonts and images can change heights after load; keep the scroll positions honest.
  window.addEventListener("load", () => ScrollTrigger.refresh());
})();
