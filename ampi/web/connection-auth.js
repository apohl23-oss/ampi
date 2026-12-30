"use strict";

/* ---------- Sign-in and connection ---------- */
// "read" = signed in with the monitoring token: watch only, no control and no settings
function applyAccess(level) {
  S.access = level || "full";
  const settings = document.querySelector('button[data-tab="settings"]');
  if (settings) settings.hidden = S.access === "read";
  if (S.access === "read" && S.tab === "settings") switchTab("overview");
  $("#estop").hidden = S.access === "read";          // a monitoring token may watch, not stop
  $("#logout").hidden = !S.signIn;                    // only where AMPI asks for a sign-in
}

function showLogin() {
  const d = $("#login-dialog");
  if (!d.open) d.showModal();
  const block = $("#screen-signin");
  if (block) block.hidden = false;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/login", { method: "POST", body: { token: $("#login-token").value } });
    finishLogin(r.level, { paired: !!r.paired });
  } catch (err) {
    toast(err.message, "warn");
  }
});

$("#logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST" });
    location.reload();                                // starts again at the sign-in
  } catch (err) {
    toast(err.message, "warn");
  }
});

let ws, wsTimer;
function connect() {
  if (ws && ws.readyState <= 1) return;
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => {
    $("#conn").classList.add("ok");
    if (bigLive.key) startBigLive();      // AMPI restarted: its camera stream ended without the image noticing
  };
  ws.onclose = () => {
    $("#conn").classList.remove("ok");
    clearTimeout(wsTimer);
    wsTimer = setTimeout(async () => {
      try {
        const a = await api("/api/auth");
        if (a.required && !a.ok) return showLogin();
      } catch { /* server not reachable yet */ }
      connect();
    }, 2500);
  };
  ws.onmessage = (ev) => {
    if (ev.data === "pong") return;
    handle(JSON.parse(ev.data));
  };
}
setInterval(() => ws && ws.readyState === 1 && ws.send("ping"), 25000);

let lastPendingCount = 0;
function handle(m) {
  switch (m.type) {
    case "hello":
      S.states = Object.fromEntries(m.states.map((s) => [s.id, s]));
      S.events = m.events;
      S.chat = m.chat;
      S.pending = m.pending;
      S.undo = undoEntries(m.undo);
      S.spoolQuestions = m.spool_questions || [];
      S.client = m.client;
      if (m.client.language && m.client.language !== I18N.lang) setLanguage(m.client.language);
      reloadAfterUpdate(m.update);
      S.update = m.update;
      S.lightshow = { ...(m.lightshow || {}), running: !!(m.lightshow && m.lightshow.running) };
      extensionsMessage(m.extensions || []);   // the list in hello: fresh load, and reconcile after a reconnect
      renderAll();
      lightshowResume();
      renderUpdate();
      renderFab();
      loadQueue();
      askSpool();
      maybeOpenSetup();
      updateBadge();
      loadPush().then(renderPushCard);
      if (S.openPrinter && S.states[S.openPrinter]) openControl(S.openPrinter);
      S.openPrinter = null;
      if (S.justPaired) pairedGuide();
      S.justPaired = false;
      break;
    case "spool_questions":
      S.spoolQuestions = m.questions;
      if (spoolOpen && !m.questions.some((q) => questionKey(q) === spoolOpen.key)) spoolOpen.dialog.close();   // answered elsewhere
      for (const s of Object.values(S.states)) updatePrinter(s);
      askSpool();
      break;
    case "queue":
      S.queue = { entries: m.entries, plates: m.plates };
      renderQueue();
      break;
    case "update":
      S.update = m.update;
      renderUpdate();
      break;
    case "printers":
      S.states = Object.fromEntries(m.states.map((s) => [s.id, s]));
      renderAll();
      renderLightshow();
      updateBadge();
      break;
    case "state":
      S.states[m.printer.id] = m.printer;
      updatePrinter(m.printer);
      renderLightshow();
      updateBadge();
      break;
    case "lightshow":
      lightshowMessage(m);
      break;
    case "event":
      S.events.push(m.event);
      if (S.events.length > 200) S.events.shift();
      renderEvents();
      if (m.event.kind === "spool_detected") renderFilament();      // a spool with an RFID tag was taken in or moved
      if (m.event.kind !== "action") toast(m.event.text, m.event.severity === "info" ? "" : m.event.severity);
      break;
    case "say":
      speak(m);
      break;
    case "chat":
      S.chat.push(m.message);
      renderChat();
      if (m.message.role === "assistant" && S.tab !== "assistant" && !S.drawer) {
        toast(m.message.text);
        S.unread = true;
        renderFab();
      }
      break;
    case "chat_reset":
      S.chat = [];
      renderChat();
      break;
    case "pending":
      S.pending = m.pending;
      renderPending();
      renderFab();
      break;
    case "undo":                      // settings the assistant changed: undoable for a while
      S.undo = undoEntries(m.undo);
      renderPending();
      break;
    case "client":
      S.client = m.client;
      renderFab();
      if (m.client.language && m.client.language !== I18N.lang) setLanguage(m.client.language);
      maybeOpenSetup();
      break;
    case "setup_job":
      setupJobChanged(m.job);
      break;
    case "config":
      configChanged(m.revision);
      break;
    case "extensions":
      extensionsMessage(m.extensions);
      break;
    case "ext":
      extMessage(m.key, m.data);
      break;
  }
}

/* ---------- Updates ----------
   The server asks GitHub several times a day (updater.py). The bar shows what is new; the button installs it
   where the installation allows it, and after the restart the page meets the new version and reloads itself. */
function reloadAfterUpdate(u) {
  if (!u) return;
  const build = `${u.version}|${u.commit}`;
  if (S.build && S.build !== build) location.reload();
  S.build = build;
}
const UPDATE_KINDS = { git: "Git checkout", source: "Source folder", pip: "Python package", installer: "Installer", docker: "Docker" };
function updateText(u) {
  if (u.channel === "commits") {
    return u.ahead_by === 1 ? t("Update available: 1 new change since your version.")
      : t("Update available: {count} new changes since your version.", { count: u.ahead_by });
  }
  return t("Update available: AMPI {version}.", { version: (u.release || {}).version || "" });
}
function renderUpdate() {
  const bar = $("#update-bar");
  const u = S.update;
  if (!bar) return;
  if (!u || !u.available || S.updateHidden === u.target) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const changes = (u.changes || []).slice(0, 10);
  const list = h("ul", { class: "update-changes", hidden: true }, changes.map((c) => h("li", {}, h("code", {}, c.sha), " ", c.title)));
  const more = changes.length ? h("button", { class: "ghost", type: "button", onclick: () => { list.hidden = !list.hidden; } }, t("What changed"))
    : u.release && u.release.url ? h("a", { href: u.release.url, target: "_blank", rel: "noopener" }, t("What changed")) : null;
  const install = u.can_apply && S.access !== "read" ? h("button", { class: "primary", type: "button", onclick: installUpdate }, t("Update now")) : null;
  bar.hidden = false;
  bar.replaceChildren(h("div", { class: "row" }, h("b", {}, updateText(u)), more, install,
    u.manual ? h("span", { class: "muted" }, u.manual) : null,
    h("button", { class: "ghost", type: "button", title: t("Hide until the next update"), "aria-label": t("Hide until the next update"),
      onclick: () => { S.updateHidden = u.target; renderUpdate(); } }, "×")), list);
}
async function installUpdate() {
  if (!(await confirmBox(t("Install the update now? AMPI restarts and is away for about a minute; the printers are not affected."), t("Update now")))) return;
  try {
    toast((await api("/api/update/apply", { method: "POST" })).message);
  } catch (e) {
    toast(e.message, "warn");
  }
}

/* ---------- Sections ---------- */
const TABS =["overview", "control", "filament", "gcode", "assistant", "care", "events", "settings"];
function switchTab(tab) {
  S.tab = TABS.includes(tab) || extByTab(tab) ? tab : "overview";      // ext-<key> tabs of active extensions (extensions.js)
  if (S.chatgpt && S.tab !== "settings") S.chatgpt.stop = true;      // leave the settings: stop polling the sign-in
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === S.tab));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === `tab-${S.tab}`));
  if (S.tab === "control") renderControl();
  if (S.tab === "filament") renderFilament();
  if (S.tab === "gcode") renderGcodeInput();
  if (S.tab === "care") renderCare();
  if (S.tab === "settings") renderSettings(true);
  if (S.tab === "assistant") {
    if (S.drawer) closeDrawer();                   // the chat goes back into its tab
    S.unread = false;
    renderChat();
    $("#chat-input").focus();
  }
  extShow(S.tab);
  renderFab();
  requestAnimationFrame(refreshVisibleCams);          // the images of the tab now on screen, without waiting
  history.replaceState(null, "", `#${S.tab}`);
}
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-tab]");
  if (b) switchTab(b.dataset.tab);
});
// Height of the sticky header, so things that stick below it (the camera in Control) are not hidden under it.
// A design with a side rail fixes the header to the left: then nothing sits above the page.
const topBar = $("header.top");
const setTopHeight = () => document.documentElement.style.setProperty("--top-h",
  `${getComputedStyle(topBar).position === "fixed" ? 0 : topBar.offsetHeight}px`);
if ("ResizeObserver" in window) new ResizeObserver(setTopHeight).observe(topBar);
window.addEventListener("resize", setTopHeight);
setTopHeight();

function renderAll() {
  renderCards();
  renderEvents();
  renderChat();
  renderPending();
  renderSound();
  if (S.tab === "control") renderControl();
  if (S.tab === "gcode") renderGcodeInput();
}
