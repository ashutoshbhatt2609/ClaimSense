// Landing page behaviour. No libraries.
// 1. The check on the desk: grade, city tier and bill amount decide the stamp, the highlighted cap in the
//    clause and the cap mark on the ruler. The caps are the ones in the sample travel policy (TRV-3.1).
// 2. The bill printer: when a bill is being printed the stamp waits, and "Print again" feeds out a new one.
// 3. The two copies: tabs that bring one sheet to the front.
// 4. Motion: the movement itself is CSS (see "motion" in landing.css). This file adds the classes that start it,
//    ticks the claim slip as the page is read, and feeds the pointer position to the desk light and the papers.
(() => {
  window.__landing = true;
  const root = document.documentElement;
  const $ = (id) => document.getElementById(id);
  const rupees = (n) => "₹" + n.toLocaleString("en-IN");

  // ---------------------------------------------------------------- the check
  const CAPS = { l12: { t1: 3500, t2: 2500 }, l3: { t1: 5000, t2: 3500 }, l45: { t1: 8000, t2: 5500 } };
  const CITY = { t1: "Bengaluru", t2: "Mysuru" };
  const form = $("check");
  const amount = $("amount");
  const tableau = $("tableau");
  const marks = [...document.querySelectorAll("mark[data-cap]")];
  let last = "";
  let printing = root.classList.contains("anim");   // the first bill is fed out as the page opens

  function strike() {
    tableau.classList.remove("hit");
    void tableau.offsetWidth; // restart the stamp animation
    tableau.classList.add("hit");
  }

  function check(fromUser) {
    const grade = form.elements.grade.value;
    const tier = form.elements.tier.value;
    const bill = Number(amount.value);
    const cap = CAPS[grade][tier];
    const over = bill > cap;
    const gap = Math.abs(cap - bill);

    $("r-total").textContent = rupees(bill);
    $("r-city").textContent = CITY[tier];
    amount.setAttribute("aria-valuetext", rupees(bill));

    $("stamp-word").textContent = over ? "ABOVE CAP" : "WITHIN CAP";
    $("stamp-note").textContent = gap === 0 ? `exactly at the ${rupees(cap)} cap` : `${rupees(gap)} ${over ? "over" : "under"} the ${rupees(cap)} cap`;
    tableau.classList.toggle("is-over", over);
    $("verdict").textContent = over
      ? `Above nightly cap. ${rupees(gap)} over the limit of ${rupees(cap)}.`
      : `Within nightly cap. ${gap === 0 ? "Exactly at" : rupees(gap) + " below"} the limit of ${rupees(cap)}.`;

    const key = `${grade}-${tier}`;
    marks.forEach((m) => m.classList.toggle("on", m.dataset.cap === key));
    const min = Number(amount.min), max = Number(amount.max);
    $("cap-mark").style.setProperty("--p", ((cap - min) / (max - min)).toFixed(4));
    $("cap-label").textContent = "cap " + rupees(cap);

    // The stamp comes down again only when the answer changes, not on every step of the slider.
    const state = `${key}-${over}`;
    if (fromUser && state !== last && !printing) strike();
    last = state;
  }

  form.addEventListener("input", () => check(true));
  form.addEventListener("submit", (e) => e.preventDefault());
  check(false);

  // The highlighter runs once the policy sheet has settled (or at once when there is no entrance motion).
  setTimeout(() => root.classList.add("ready"), printing ? 1500 : 0);

  // ---------------------------------------------------------------- the bill printer
  const again = $("again");
  let guard = 0;
  function print(state, longest) {
    printing = true;
    again.setAttribute("aria-disabled", "true");
    tableau.classList.remove("hit");
    tableau.classList.add(state);
    clearTimeout(guard);
    guard = setTimeout(printed, longest);        // in case the browser drops the animation event
  }
  function printed() {
    if (!printing) return;
    printing = false;
    clearTimeout(guard);
    again.removeAttribute("aria-disabled");
    tableau.classList.remove("first", "busy");
    strike();
  }
  if (printing) {
    print("first", 8000);
    document.querySelector(".roll").addEventListener("animationend", (e) => {
      if (e.animationName === "swing") printed();
    });
  }
  again.addEventListener("click", () => { if (!printing) print("busy", 7500); });

  // ---------------------------------------------------------------- the two copies
  const copies = $("copies");
  const tabs = [...copies.querySelectorAll('[role="tab"]')];
  function show(tab, focus) {
    tabs.forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", on);
      t.tabIndex = on ? 0 : -1;
      $(t.getAttribute("aria-controls")).inert = !on;
    });
    const front = tab.id === "tab-hr" ? "hr" : "emp";
    if (copies.dataset.front !== front && copies.dataset.ready) {   // a real change by the visitor: shuffle the pile
      copies.classList.remove("swap");
      void copies.offsetWidth;
      copies.classList.add("swap");
    }
    copies.dataset.front = front;
    copies.dataset.ready = "1";
    if (focus) tab.focus();
  }
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => show(tab));
    tab.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      show(tabs[(i + step + tabs.length) % tabs.length], true);
    });
  });
  show(tabs[0]);

  // ---------------------------------------------------------------- written as it is reached
  const motion = root.classList.contains("anim");
  const rows = [...document.querySelectorAll("#ledger > li")];
  const once = [...rows, $("sign-line")];
  if (motion && "IntersectionObserver" in window) {
    const seen = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("in");
        seen.unobserve(entry.target);
      });
    }, { rootMargin: "0px 0px -14% 0px" });
    once.forEach((el) => seen.observe(el));
  } else once.forEach((el) => el.classList.add("in"));

  // The claim slip beside the history: a line is ticked once its entry has come up past the middle of the
  // screen, and unticked again if the visitor scrolls back. The stamp lands with the last line.
  const slip = $("slip");
  const lines = [...slip.querySelectorAll("li")];
  if (motion && "IntersectionObserver" in window) {
    const reached = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        const i = rows.indexOf(entry.target);
        const done = entry.isIntersecting || entry.boundingClientRect.top < 0;
        lines[i].classList.toggle("done", done);
        if (i === rows.length - 1) slip.classList.toggle("stamped", done);
      });
    }, { rootMargin: "0px 0px -45% 0px" });
    rows.forEach((row) => reached.observe(row));
  } else {
    lines.forEach((line) => line.classList.add("done"));
    slip.classList.add("stamped");
  }

  // ---------------------------------------------------------------- light and depth from the pointer
  // Only with a mouse or trackpad. One rAF loop that eases towards the pointer and stops when it has arrived.
  const lamp = $("lamp");
  if (motion && matchMedia("(hover: hover) and (pointer: fine)").matches) {
    let tx = innerWidth * 0.7, ty = innerHeight * 0.4, x = tx, y = ty, running = false;
    const frame = () => {
      x += (tx - x) * 0.09;
      y += (ty - y) * 0.09;
      lamp.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0)`;
      tableau.style.setProperty("--mx", ((x / innerWidth) * 2 - 1).toFixed(3));
      tableau.style.setProperty("--my", ((y / innerHeight) * 2 - 1).toFixed(3));
      running = Math.abs(tx - x) + Math.abs(ty - y) > 0.4;
      if (running) requestAnimationFrame(frame);
    };
    addEventListener("pointermove", (e) => {
      tx = e.clientX;
      ty = e.clientY;
      lamp.classList.add("on");
      if (!running) { running = true; requestAnimationFrame(frame); }
    }, { passive: true });
  }
})();
