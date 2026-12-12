// Community: HR announcements and team chat (public channels, plus each employee's private HR desk thread).
// Shared by the employee app and the HR admin portal. Everything people type is rendered as text, never as HTML.
import { api, ava, clear, confirmBox, dateTime, errorBox, field, h, modal, svg, toast, when } from "./core.js";

const CATEGORY_KIND = { policy: "brand", payroll: "info", event: "ok", general: "" };
export const countText = (n) => (n > 99 ? "99+" : String(n));
export const countPill = (n, label) => (n ? h("span", { class: "pill-count", "aria-label": label ? `${n} ${label}` : null }, countText(n)) : null);

// ---------------------------------------------------------------- unread counts
// Polls /api/community/summary for the badges (every 20 s, and when the tab becomes visible again).
export function watchSummary(onSummary, every = 20000) {
  let stopped = false;
  const tick = async () => {
    if (stopped || document.hidden) return;
    try { onSummary(await api.get("/api/community/summary", { quiet401: true })); } catch { /* keep the last badges */ }
  };
  const id = setInterval(tick, every);
  const onVis = () => { if (!document.hidden) tick(); };
  document.addEventListener("visibilitychange", onVis);
  tick();
  return { refresh: tick, stop: () => { stopped = true; clearInterval(id); document.removeEventListener("visibilitychange", onVis); } };
}

// ---------------------------------------------------------------- announcements
export function announcementCard(a, { admin = false, onAck, actions = [] } = {}) {
  const fresh = !admin && !a.read;
  const footer = h("div", { class: "ann-f" },
    h("div", { class: "who-cell" }, ava(a.author.name, "sm"),
      h("div", {}, h("div", { class: "cell-main small" }, a.author.name),
        h("div", { class: "cell-sub" }, a.author.role === "admin" ? "HR team" : a.author.department || ""))),
    h("span", { class: "spacer" }));
  if (admin) {
    const st = a.stats || { audience: 0, read: 0, acked: 0 };
    footer.append(h("div", { class: "ann-stats" },
      h("span", { title: "Who this announcement is for" }, svg("users"), a.audience_text),
      h("span", {}, h("b", {}, `${st.read}/${st.audience}`), " read"),
      a.requires_ack ? h("span", {}, h("b", {}, `${st.acked}/${st.audience}`), " acknowledged") : null));
  } else if (a.requires_ack) {
    footer.append(a.acked_at
      ? h("span", { class: "acked", title: dateTime(a.acked_at) }, svg("check"), "Acknowledged")
      : h("button", { class: "btn primary sm", onclick: (e) => onAck?.(a, e.currentTarget) }, svg("check"), "Acknowledge"));
  }
  if (actions.length) footer.append(h("div", { class: "row", style: { gap: "6px" } }, actions));
  return h("article", { class: ["ann card", a.important && "important", fresh && "unread", a.archived && "archived"].filter(Boolean).join(" ") },
    h("div", { class: "ann-h" },
      h("span", { class: `badge ${CATEGORY_KIND[a.category] || ""}` }, a.category_label),
      a.important ? h("span", { class: "badge bad" }, "Important") : null,
      a.pinned ? h("span", { class: "badge plain", title: "Pinned to the top" }, svg("pin"), "Pinned") : null,
      a.requires_ack && !admin && !a.acked_at ? h("span", { class: "badge warn" }, "Needs your acknowledgement") : null,
      a.archived ? h("span", { class: "badge plain" }, "Archived") : null,
      fresh ? h("span", { class: "badge accent plain" }, "New") : null,
      h("span", { class: "spacer" }),
      h("span", { class: "small muted", title: dateTime(a.created_at) }, when(a.created_at), a.edited_at ? " · edited" : "")),
    h("h2", { class: "ann-t" }, a.title),
    h("div", { class: "ann-b" }, a.body),
    footer);
}

// The employee's feed. Opening it marks everything as read (acknowledgements still have to be given one by one).
export async function mountAnnouncements(root, { onChange } = {}) {
  const data = await api.get("/api/community/announcements");
  const inner = h("div", { class: "news-in" });
  clear(root).append(inner);
  const items = data.items;
  let filter = "";
  const list = h("div", { class: "stack" });
  const banner = h("div");
  const used = [...new Set(items.map((a) => a.category))];
  const chips = h("div", { class: "chips" }, ["", ...used].map((c) => h("button", { class: `chip ${c === filter ? "on" : ""}`, "data-cat": c,
    onclick: () => { filter = c; chips.querySelectorAll(".chip").forEach((b) => b.classList.toggle("on", b.dataset.cat === c)); draw(); } },
  c ? data.categories[c] || c : "All")));
  inner.append(...[h("div", { class: "page-h" }, h("div", { class: "titles" }, h("h1", {}, "Announcements"),
    h("p", {}, "Updates from the HR team: policy changes, payroll dates and events."))),
  banner, items.length > 1 && used.length > 1 ? chips : null, list].filter(Boolean));

  async function ack(a, btn) {
    btn.disabled = true;
    try {
      const r = await api.post(`/api/community/announcements/${a.id}/ack`);
      a.acked_at = r.acked_at;
      toast("Thanks, HR can see you've read this", "ok");
      draw();
      onChange?.();
    } catch (e) { btn.disabled = false; toast(e.message, "bad"); }
  }
  function draw() {
    const pending = items.filter((a) => a.requires_ack && !a.acked_at).length;
    clear(banner).append(...(pending ? [h("div", { class: "alert warn", role: "status" }, svg("alert"),
      h("span", {}, h("b", {}, `${pending} announcement${pending === 1 ? " needs" : "s need"} your acknowledgement. `),
        "HR asked everyone to confirm they have read these."))] : []));
    const shown = items.filter((a) => !filter || a.category === filter);
    clear(list).append(...(shown.length ? shown.map((a) => announcementCard(a, { onAck: ack }))
      : [h("div", { class: "card empty" }, h("div", { class: "empty-ico" }, svg("megaphone")), h("b", {}, "No announcements yet"),
        "When HR posts an update for you, it will appear here.")]));
  }
  draw();
  if (items.some((a) => !a.read)) {
    try { await api.post("/api/community/announcements/read-all"); onChange?.(); } catch { /* try again next time */ }
    items.forEach((a) => { a.read = true; });   // the "New" labels stay visible until the next visit
  }
}

// ---------------------------------------------------------------- ask HR (from the assistant)
export async function askHr({ messageId, question }) {
  const note = h("textarea", { class: "input", rows: "3", maxlength: "2000", placeholder: "For example: my trip was in a Tier-2 city but the hotel was booked by the client" });
  const err = h("div");
  return modal({ title: "Ask the HR team", body: [
    h("p", { class: "muted" }, "HR will get your question and the assistant's reply in your private HR desk thread. Only you and the HR team can see it."),
    question ? h("div", { class: "cm-quote" }, h("div", { class: "lbl" }, svg("bot"), "Your question"), h("div", {}, question)) : null,
    field("Anything to add? (optional)", note), err],
  actions: [{ label: "Cancel", value: null }, { label: "Send to HR", kind: "primary", submit: true, onClick: async () => {
    try { return await api.post("/api/community/helpdesk", { body: note.value, assistant_message_id: messageId }); }
    catch (e) { errorBox(err, e.message); return false; }
  } }] });
}

// ---------------------------------------------------------------- channels and HR desk
const timeOf = (iso) => new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
function dayOf(iso) {
  const d = new Date(iso), today = new Date();
  const y = new Date(today); y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

// Builds the channel list and the conversation into `root` and keeps them fresh by polling while visible.
// Returns { destroy, open(channelId), openHelpdesk() }.
export function mountCommunity(root, { user, admin = false, onChange, phoneToggle = false } = {}) {
  root.classList.add("workspace", "cm");
  const S = { chans: null, current: null, lastId: 0, firstId: null, hasMore: false, msgs: [], timer: null, ticks: 0, busy: false, alive: true };
  const side = h("aside", { class: "convs cm-side", "aria-label": "Channels" });
  const head = h("div", { class: "chat-h cm-head" });
  const log = h("div", { class: "log cm-log", "aria-live": "polite" });
  const input = h("textarea", { rows: "1", maxlength: "2000", placeholder: "Write a message…", "aria-label": "Message" });
  const sendBtn = h("button", { class: "btn primary", type: "submit", "aria-label": "Send" }, svg("send"));
  const form = h("form", { onsubmit: (e) => { e.preventDefault(); send(); } }, input, sendBtn);
  const note = h("p", { class: "note" });
  const composer = h("div", { class: "composer" }, form, note);
  clear(root).append(side, h("section", { class: "chat", "aria-label": "Conversation" }, head, log, composer));
  const visible = () => S.alive && root.isConnected && root.offsetParent !== null && !document.hidden;
  const autosize = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; };
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });

  // ----- channel list
  async function loadChannels() {
    S.chans = await api.get("/api/community/channels", { quiet401: true });
    drawSide();
    return S.chans;
  }
  function item(c, { two = false } = {}) {
    const isOn = S.current && S.current.id === c.id;
    const lines = two
      ? h("span", { class: "lines" }, h("span", { class: "t" }, c.name), h("span", { class: "sub" }, c.last ? `${c.last.author === user.name ? "You" : c.last.author.split(" ")[0]}: ${c.last.body}` : c.description || ""))
      : h("span", { class: "t" }, c.name);
    return h("div", { class: ["conv", isOn && "active", c.unread && "unread", two && "two", c.archived && "muted"].filter(Boolean).join(" "),
      role: "button", tabindex: "0", title: c.description || c.name, onclick: () => open(c.id),
      onkeydown: (e) => { if (e.key === "Enter") open(c.id); } },
    h("span", { class: "ico" }, svg(c.kind === "helpdesk" ? (admin ? "user" : "lifebuoy") : "hash")), lines,
    admin && c.kind === "helpdesk" ? h("span", { class: `badge ${c.status === "open" ? "warn" : "ok"} plain` }, c.status === "open" ? "Open" : "Resolved") : null,
    c.archived ? h("span", { class: "badge plain" }, "Archived") : null,
    countPill(c.unread, "unread"));
  }
  function drawSide() {
    const { channels, helpdesk } = S.chans;
    const list = h("div", { class: "list" });
    list.append(h("h3", {}, "Channels"), ...channels.map((c) => item(c)));
    if (!channels.length) list.append(h("p", { class: "small muted", style: { padding: "4px 12px" } }, "No channels yet"));
    if (admin) {
      const open = helpdesk.filter((c) => c.status === "open").length;
      list.append(h("h3", { style: { marginTop: "14px" } }, `HR desk${open ? ` · ${open} open` : ""}`),
        ...(helpdesk.length ? helpdesk.map((c) => item(c, { two: true }))
          : [h("p", { class: "small muted", style: { padding: "4px 12px" } }, "Private questions from employees will appear here.")]));
    } else {
      list.append(h("h3", { style: { marginTop: "14px" } }, "Private"),
        helpdesk.length ? item(helpdesk[0]) : item({ id: "desk", kind: "helpdesk", name: "Message HR privately", description: "Only you and the HR team can see this", unread: 0 }));
    }
    const top = h("div", { class: "top" }, admin
      ? h("button", { class: "btn primary", style: { width: "100%" }, onclick: newChannel }, svg("plus"), "New channel")
      : h("div", { class: "small muted cm-intro" }, "Talk with colleagues and the HR team. Be kind; HR can remove messages that break company policy."));
    clear(side).append(top, list);
  }

  // ----- a conversation
  function drawHead() {
    const c = S.current;
    const actions = [];
    if (admin && c.kind === "helpdesk" && c.id !== "desk") {
      actions.push(h("button", { class: "btn sm", onclick: () => patchChannel({ status: c.status === "open" ? "resolved" : "open" }, c.status === "open" ? "Marked as resolved" : "Thread reopened") },
        svg(c.status === "open" ? "check" : "refresh"), c.status === "open" ? "Mark resolved" : "Reopen"));
    }
    if (admin && c.kind === "public") {
      actions.push(h("button", { class: "btn sm ghost", onclick: async () => {
        if (!c.archived && !(await confirmBox(`Archive #${c.name}?`, "Employees will no longer see it. You can restore it later.", "Archive"))) return;
        patchChannel({ archived: !c.archived }, c.archived ? "Channel restored" : "Channel archived");
      } }, svg("archive"), c.archived ? "Restore" : "Archive"));
    }
    const sub = c.kind === "helpdesk" && admin && c.owner
      ? [c.owner.department, c.owner.grade, c.owner.city].filter(Boolean).join(" · ") || c.description : c.description;
    clear(head).append(...[
      phoneToggle ? h("button", { class: "btn sm ghost icon cm-only-phone", "aria-label": "Channels", onclick: (e) => { e.stopPropagation(); root.classList.toggle("show-convs"); } }, svg("menu")) : null,
      h("span", { class: "cm-title-ico" }, svg(c.kind === "helpdesk" ? "lifebuoy" : "hash")),
      h("div", { class: "cm-title" }, h("h2", {}, c.kind === "helpdesk" && !admin ? "HR desk" : c.name), sub ? h("span", { class: "small muted" }, sub) : null),
      h("span", { class: "spacer" }),
      admin && c.kind === "helpdesk" && c.id !== "desk" ? h("span", { class: `badge ${c.status === "open" ? "warn" : "ok"}` }, c.status === "open" ? "Open" : "Resolved") : null,
      ...actions].filter(Boolean));          // DOM append() would print a null as text
    const closed = c.archived;
    input.disabled = sendBtn.disabled = !!closed;
    input.placeholder = closed ? "This channel is archived" : c.kind === "helpdesk" ? (admin ? `Reply to ${c.name.split(" ")[0]}…` : "Write to the HR team…") : `Message #${c.name}`;
    note.textContent = c.kind === "helpdesk"
      ? (admin ? "Only this employee and HR admins can see this thread." : "Only you and the HR team can see this thread.")
      : "Everyone in the company can read this channel. Phone, PAN, Aadhaar and bank numbers are removed before posting.";
  }

  function msgEl(m, prev) {
    const grouped = prev && !prev.deleted && !m.from_assistant && prev.author.id === m.author.id
      && new Date(m.created_at) - new Date(prev.created_at) < 5 * 60 * 1000 && dayOf(prev.created_at) === dayOf(m.created_at);
    const canRemove = !m.deleted && (m.mine || admin);
    const fa = m.from_assistant;
    return h("div", { class: ["cm-msg", grouped && "cont", m.mine && "mine"].filter(Boolean).join(" "), "data-id": m.id },
      grouped ? h("span", { class: "cm-gap", title: dateTime(m.created_at) }, timeOf(m.created_at)) : ava(m.author.name, "sm"),
      h("div", { class: "cm-body" },
        grouped ? null : h("div", { class: "cm-who" }, h("b", {}, m.mine ? `${m.author.name} (you)` : m.author.name),
          m.author.role === "admin" ? h("span", { class: "badge dark plain" }, "HR") : m.author.department ? h("span", { class: "small muted" }, m.author.department) : null,
          h("span", { class: "small muted", title: dateTime(m.created_at) }, timeOf(m.created_at))),
        fa ? h("div", { class: "cm-quote" }, h("div", { class: "lbl" }, svg("bot"), "From the policy assistant"),
          fa.question && fa.question !== m.body ? h("div", {}, h("b", {}, "Question: "), fa.question) : null,
          h("div", {}, h("b", {}, "Assistant replied: "), fa.answer),
          fa.citations?.length ? h("div", { class: "cell-sub" }, `Cited ${fa.citations.join(", ")}`) : null) : null,
        m.deleted ? h("div", { class: "cm-text gone" }, "Message removed") : h("div", { class: "cm-text" }, m.body),
        m.redacted?.length ? h("div", { class: "cell-sub" }, `Removed before posting: ${[...new Set(m.redacted)].join(", ")}`) : null),
      canRemove ? h("button", { class: "cm-x", "aria-label": "Remove message", title: m.mine ? "Remove your message" : "Remove this message (HR)", onclick: () => remove(m) }, svg("trash")) : null);
  }

  function drawLog({ keepBottom = true, anchor = null } = {}) {
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    const prevHeight = log.scrollHeight;
    const nodes = [];
    if (S.hasMore) nodes.push(h("button", { class: "btn sm cm-more", onclick: older }, "Show earlier messages"));
    let prev = null;
    for (const m of S.msgs) {
      if (!prev || dayOf(prev.created_at) !== dayOf(m.created_at)) nodes.push(h("div", { class: "cm-day" }, dayOf(m.created_at)));
      nodes.push(msgEl(m, prev));
      prev = m;
    }
    if (!S.msgs.length) nodes.push(emptyState());
    clear(log).append(...nodes);
    if (anchor === "keep") log.scrollTop = log.scrollHeight - prevHeight;
    else if (keepBottom || atBottom) { log.scrollTop = log.scrollHeight; requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; }); }
  }
  function emptyState() {
    const c = S.current;
    if (c.kind === "helpdesk") {
      return h("div", { class: "welcome" }, h("div", { class: "empty-ico" }, svg("lifebuoy")),
        h("h2", {}, admin ? "No messages yet" : "Ask HR anything"),
        h("p", {}, admin ? "Messages from this employee will appear here." : "Questions about a claim, payroll, leave or a policy the assistant couldn't answer. Only you and the HR team can see this conversation."));
    }
    return h("div", { class: "welcome" }, h("div", { class: "empty-ico" }, svg("hash")), h("h2", {}, `Welcome to #${c.name}`),
      h("p", {}, c.description || "Say hello to start the conversation."));
  }

  async function open(id) {
    root.classList.remove("show-convs");
    if (id === "desk") {
      S.current = { id: "desk", kind: "helpdesk", name: "HR desk", description: "Private: only you and the HR team can see this" };
      Object.assign(S, { msgs: [], lastId: 0, firstId: null, hasMore: false });
      drawSide(); drawHead(); drawLog();
      input.focus();
      return;
    }
    const r = await api.get(`/api/community/channels/${id}/messages`);
    S.current = r.channel;
    S.msgs = r.messages;
    S.hasMore = r.has_more;
    S.lastId = r.messages.length ? r.messages[r.messages.length - 1].id : 0;
    S.firstId = r.messages.length ? r.messages[0].id : null;
    drawHead(); drawLog();
    await markRead();
    drawSide();
    if (window.matchMedia("(min-width: 761px)").matches) input.focus();
  }

  async function older() {
    const r = await api.get(`/api/community/channels/${S.current.id}/messages?before=${S.firstId}`);
    S.msgs = [...r.messages, ...S.msgs];
    S.hasMore = r.has_more;
    if (r.messages.length) S.firstId = r.messages[0].id;
    drawLog({ keepBottom: false, anchor: "keep" });
  }

  async function markRead() {
    if (!S.lastId || !S.current || S.current.id === "desk") return;
    const c = S.chans?.channels.concat(S.chans.helpdesk).find((x) => x.id === S.current.id);
    try { await api.post(`/api/community/channels/${S.current.id}/read`, { last_id: S.lastId }); } catch { return; }
    if (c && c.unread) { c.unread = 0; onChange?.(); }
  }

  async function poll() {
    if (!visible() || S.busy) return;
    S.busy = true;
    try {
      S.ticks += 1;
      if (S.current && S.current.id !== "desk") {
        const r = await api.get(`/api/community/channels/${S.current.id}/messages?after=${S.lastId}`, { quiet401: true });
        const fresh = r.messages.filter((m) => !S.msgs.some((x) => x.id === m.id));
        if (fresh.length) {
          S.msgs.push(...fresh);
          S.lastId = fresh[fresh.length - 1].id;
          drawLog({ keepBottom: fresh.some((m) => m.mine) });
          await markRead();
        }
        if (S.current.status !== r.channel.status || S.current.archived !== r.channel.archived) { S.current = r.channel; drawHead(); }
      }
      if (S.ticks % 4 === 0) await loadChannels();
    } catch { /* offline for a moment: try again on the next tick */ } finally { S.busy = false; }
  }

  async function send() {
    const text = input.value.trim();
    if (!text || !S.current || sendBtn.disabled) return;
    sendBtn.disabled = true;
    try {
      let m;
      if (S.current.id === "desk") {
        const r = await api.post("/api/community/helpdesk", { body: text });
        input.value = ""; autosize();
        await loadChannels();
        await open(r.channel_id);
        onChange?.();
        return;
      }
      m = await api.post(`/api/community/channels/${S.current.id}/messages`, { body: text });
      input.value = ""; autosize();
      if (!S.msgs.some((x) => x.id === m.id)) S.msgs.push(m);
      S.lastId = Math.max(S.lastId, m.id);
      drawLog();
      if (m.redacted?.length) toast(`Removed before posting: ${[...new Set(m.redacted)].join(", ")}`);
    } catch (e) { toast(e.message, "bad"); } finally { sendBtn.disabled = !!S.current?.archived; input.focus(); }
  }

  async function remove(m) {
    const theirs = !m.mine;
    if (!(await confirmBox("Remove this message?", theirs ? `The message from ${m.author.name} will be replaced with "Message removed" for everyone. This is recorded in the audit log.`
      : "It will be replaced with \"Message removed\" for everyone.", "Remove", true))) return;
    try {
      await api.del(`/api/community/messages/${m.id}`);
      Object.assign(m, { deleted: true, body: "", redacted: [], from_assistant: null });
      drawLog({ keepBottom: false });
      toast("Message removed");
    } catch (e) { toast(e.message, "bad"); }
  }

  async function patchChannel(change, msg) {
    try {
      S.current = { ...S.current, ...(await api.patch(`/api/community/channels/${S.current.id}`, change)) };
      drawHead();
      await loadChannels();
      toast(msg, "ok");
    } catch (e) { toast(e.message, "bad"); }
  }

  async function newChannel() {
    const name = h("input", { class: "input", maxlength: "60", required: true, placeholder: "For example: Bengaluru office" });
    const desc = h("input", { class: "input", maxlength: "255", placeholder: "What is this channel for?" });
    const err = h("div");
    const ch = await modal({ title: "New channel", body: [h("p", { class: "muted" }, "Every employee can read and post in a channel."),
      field("Name", name), field("Description (optional)", desc), err],
    actions: [{ label: "Cancel", value: null }, { label: "Create channel", kind: "primary", submit: true, onClick: async () => {
      try { return await api.post("/api/community/channels", { name: name.value, description: desc.value || null }); }
      catch (e) { errorBox(err, e.message); return false; }
    } }] });
    if (!ch) return;
    toast(`#${ch.name} created`, "ok");
    await loadChannels();
    open(ch.id);
  }

  const ready = (async () => {
    await loadChannels();
    const first = S.chans.channels.find((c) => !c.archived) || S.chans.helpdesk[0];
    if (first) await open(first.id); else if (!admin) await open("desk");
    S.timer = setInterval(poll, 4000);
  })();

  return {
    ready,
    open: async (id) => { await ready; return open(id); },
    openHelpdesk: async () => { await ready; const d = S.chans.helpdesk[0]; return open(d ? d.id : "desk"); },
    destroy: () => { S.alive = false; clearInterval(S.timer); },
  };
}
