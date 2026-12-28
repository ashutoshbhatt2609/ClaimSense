(() => {
  const reel = document.querySelector(".reel");
  if (!reel || !window.gsap || !window.ScrollTrigger) return;
  gsap.registerPlugin(ScrollTrigger);
  const find = selector => reel.querySelector(selector);
  const scenes = Array.from(reel.querySelectorAll(".scene"));
  const screen = find(".screen");
  const ticket = find(".ticket-path");
  const receiptHeading = ticket.querySelector("b");
  const receiptStatus = ticket.querySelector("small");
  const receiptValue = ticket.querySelector("strong");
  const receiptScenes = [
    ["HOTEL FOLIO", "PUNE · 1 NIGHT", "₹2,500"],
    ["ACCESS REQUEST", "EMPLOYEE SIGN-IN", "Sent"],
    ["HR ACCESS", "REQUEST APPROVED", "Ready"],
    ["POLICY LIMIT", "EXAMPLE NIGHTLY CAP", "₹3,000"],
    ["RECEIPT CHECK", "WITHIN CAP", "₹2,500"],
    ["HR DECISION", "CLAIM APPROVED", "₹2,500"],
    ["CLAIM RECORD", "REVIEW COMPLETE", "Filed"]
  ];
  function showReceipt(index) {
    const [heading, status, value] = receiptScenes[index];
    receiptHeading.textContent = heading;
    receiptStatus.textContent = status;
    receiptValue.textContent = value;
  }
  const chat = find(".value-3");
  const message = chat.textContent;
  chat.setAttribute("aria-label", message);
  chat.replaceChildren(...message.split(" ").map((word, index) => {
    const span = document.createElement("span");
    span.textContent = (index ? " " : "") + word;
    span.setAttribute("aria-hidden", "true");
    return span;
  }));

  gsap.matchMedia().add({
    desktop: "(min-width:761px)", mobile: "(max-width:760px)",
    reduced: "(prefers-reduced-motion:reduce)"
  }, context => {
    if (context.conditions.reduced) return;
    const desktop = context.conditions.desktop;
    reel.classList.add("motion");
    let selected = -1;
    const poses = [-5, 2, -2, 3, 0, -4, 0];
    const tl = gsap.timeline({
      defaults: {ease: "none"},
      scrollTrigger: {
        trigger: desktop ? reel : screen, start: desktop ? "top top" : "top 25%",
        end: desktop ? () => "+=" + window.innerHeight * 3.5 : "bottom 75%",
        pin: desktop, scrub: 0.5, invalidateOnRefresh: true
      },
      onUpdate() {
        const next = Math.min(6, Math.floor(this.time() + .22));
        if (next === selected) return;
        selected = next;
        showReceipt(next);
        scenes.forEach((scene, i) => { scene.inert = desktop && i !== next; });
      }
    });
    tl.set({}, {}, 6.65);
    if (desktop) {
      tl.fromTo(screen, {scale:.44}, {scale:1,duration:1.15}, 0)
        .to(".play-word", {xPercent:-105,opacity:0,duration:.8}, 0)
        .to(".claim-word", {xPercent:105,opacity:0,duration:.8}, 0)
        .to(".scroll-hint", {opacity:0,duration:.18}, 0);
      scenes.forEach((scene,i) => {
        if (i) tl.fromTo(scene,{opacity:0,y:16},{opacity:1,y:0,duration:.34},i-.24);
        if (i<6) tl.to(scene,{opacity:0,y:-14,duration:.26},i+.71);
      });
    }
    const mobileY = i => scenes[i].offsetTop + (scenes[i].offsetHeight - ticket.offsetHeight) / 2;
    tl.fromTo(ticket, {y:() => desktop ? 20 : mobileY(0), rotation:-11},
      {y:() => desktop ? 0 : mobileY(0),rotation:poses[0],duration:.48}, 0);
    scenes.slice(1).forEach((_,j) => {
      const i = j+1;
      tl.to(ticket, {rotation:poses[i],y:() => desktop ? (i%2 ? -12 : 4) : mobileY(i),
        scaleX:i===4?.91:1,scaleY:i===4?1.05:1,duration:desktop?.6:1},i-.65);
    });
    for (const i of [1,2]) tl.to(".value-"+i,{scale:.94,duration:.11},i+.25)
      .to(".value-"+i,{scale:1,duration:.15},i+.36);
    tl.fromTo(chat.children,{opacity:0},{opacity:1,stagger:.055,duration:.08},3.05)
      .fromTo(".scan",{opacity:0,y:0},{opacity:1,duration:.08},4)
      .to(".scan",{y:() => find(".ticket").offsetHeight*.75,duration:.45},4.08)
      .to(".scan",{opacity:0,duration:.08},4.53)
      .from(".value-4",{opacity:0,duration:.16},4.52)
      .from(".value-5",{scale:1.28,rotation:-9,opacity:0,duration:.24},5.15);
    const paper = find(".ticket");
    const rotate = gsap.quickSetter(paper,"rotation","deg");
    const tilt = e => rotate(Math.max(-3,Math.min(3,(e.clientX/window.innerWidth-.5)*6)));
    const reset = () => rotate(0);
    if (desktop) { screen.addEventListener("pointermove",tilt); screen.addEventListener("pointerleave",reset); }
    return () => {
      reel.classList.remove("motion"); reset();
      showReceipt(0);
      screen.removeEventListener("pointermove",tilt); screen.removeEventListener("pointerleave",reset);
      scenes.forEach(scene => {scene.inert=false;});
    };
  });
})();
