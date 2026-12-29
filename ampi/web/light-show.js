"use strict";

/* ---------- Light show ----------
   A hidden Easter egg: with at least three idle printers that have a switchable light, a small button below the
   cards starts a countdown (each light once, to check it), then a short rhythmic show. The server runs it and
   sends "lightshow" messages; this part only draws the button and the overlay. */
const LIGHTSHOW_MIN = 3;
const LIGHTSHOW_STATES = ["standby", "complete", "cancelled"];
// The printers that can take part – the same rule as the server
function lightshowPrinters() {
  return Object.values(S.states).filter((s) =>
    s.online
    && s.light !== null && s.light !== undefined
    && s.can_control !== false
    && LIGHTSHOW_STATES.includes(s.status)
    && !s.preheat
    && !(s.heaters || []).some((x) => x.target));
}
// checks: printer name → light came on; audio: the music, played only by the browser that started the show (mine)
const LIGHTSHOW = { btn: null, dialog: null, overlay: null, checks: null, audio: null, mine: false, timer: null };

// The user's music, loaded ahead; a new file (another version) gets a new element
function lightshowAudio() {
  const music = S.lightshow.music;
  if (!music) return null;
  const src = `/api/lightshow/music?v=${encodeURIComponent(music.version)}`;
  if (!LIGHTSHOW.audio || LIGHTSHOW.audio.dataset.src !== src) {
    if (LIGHTSHOW.audio) LIGHTSHOW.audio.pause();
    LIGHTSHOW.audio = new Audio(src);
    LIGHTSHOW.audio.preload = "auto";
    LIGHTSHOW.audio.dataset.src = src;
  }
  return LIGHTSHOW.audio;
}
// Phones play sound only after a tap: a silent start and stop inside the tap on "Start" lets "go" play it later
function lightshowUnlock() {
  const audio = lightshowAudio();
  if (!audio) return;
  audio.muted = true;
  const played = audio.play();
  if (played) played.then(() => { audio.pause(); audio.currentTime = 0; audio.muted = false; }).catch(() => { audio.muted = false; });
}
// "go": the music starts music_in seconds later (moved by the setting), the lights at first_beat
function lightshowMusicStart(m) {
  const audio = LIGHTSHOW.mine ? lightshowAudio() : null;
  if (!audio) return;
  clearTimeout(LIGHTSHOW.timer);
  const delay = (Number(m.music_in) || 0) + (Number(S.lightshow.offset_ms) || 0) / 1000;
  const play = (at) => {
    audio.muted = false;
    audio.volume = 1;
    try { audio.currentTime = at; } catch { /* not loaded yet: from the start */ }
    audio.play().catch((e) => toast(t("The music could not start: {error}", { error: e.message }), "warn"));
  };
  if (delay > 0) LIGHTSHOW.timer = setTimeout(() => play(0), delay * 1000);
  else play(-delay);
}
// The end: fade out over 1.5 s (a phone that does not let a page set the volume just stops then)
function lightshowMusicEnd() {
  clearTimeout(LIGHTSHOW.timer);
  LIGHTSHOW.mine = false;
  const audio = LIGHTSHOW.audio;
  if (!audio || audio.paused) return;
  let steps = 0;
  const fade = setInterval(() => {
    audio.volume = Math.max(0, audio.volume - 0.1);
    if (++steps >= 10) {
      clearInterval(fade);
      audio.pause();
      audio.volume = 1;
    }
  }, 150);
}

// The button, built once and kept at the end of the overview tab
function lightshowButton() {
  if (LIGHTSHOW.btn) return LIGHTSHOW.btn;
  const svg = sv("svg", { viewBox: "0 0 24 24", class: "ico", "aria-hidden": "true" },
    sv("path", { d: "M13 2 4.5 13.5H11L10 22l8.5-11.5H12z" }));
  const btn = h("button", { class: "lightshow-btn", type: "button", title: t("Light show"), "aria-label": t("Light show"),
    hidden: true, onclick: openLightshow }, svg);
  LIGHTSHOW.btn = btn;
  return btn;
}

function renderLightshow() {
  const tab = $("#tab-overview");
  if (!tab) return;
  const btn = lightshowButton();
  if (btn.parentNode !== tab) tab.append(btn);
  btn.hidden = !(lightshowPrinters().length >= LIGHTSHOW_MIN && S.access !== "read" && !S.lightshow.running);
  btn.title = t("Light show");
  btn.setAttribute("aria-label", t("Light show"));
}

// Confirmation, then the server starts the show
function openLightshow() {
  if (LIGHTSHOW.dialog) return;
  const count = lightshowPrinters().length;
  const dialog = h("dialog", { class: "panel-dialog lightshow-dialog" });
  let started = false;
  const start = h("button", { class: "primary", type: "button" }, t("Start"));
  start.addEventListener("click", async () => {
    if (start.disabled) return;
    start.disabled = true;
    lightshowUnlock();                     // inside the tap, before anything waits
    try {
      await api("/api/lightshow/start", { method: "POST", body: {} });
      LIGHTSHOW.mine = true;
      started = true;
      dialog.close();
    } catch (e) {
      toast(e.message, "warn");
    } finally {
      start.disabled = false;
    }
  });

  // The music: one file of the user's own, kept on the AMPI server
  const intro = h("p", {});
  const musicLine = h("div", { class: "lightshow-music" });
  const fileInput = h("input", { type: "file", accept: "audio/*,.mp3,.m4a,.aac,.ogg,.wav,.flac", hidden: true });
  const take = (status) => { Object.assign(S.lightshow, status, { running: S.lightshow.running }); drawMusic(); };
  const drawMusic = () => {
    const music = S.lightshow.music;
    intro.textContent = music
      ? t("{count} printers take part. The countdown switches on each light once to check it, then the music starts on this device.", { count })
      : t("{count} printers take part. The countdown switches on each light once to check it – start your music when it says “Go!”.", { count });
    musicLine.replaceChildren(...[            // replaceChildren would show a null as the text "null"
      h("span", { class: music ? "" : "muted" }, music ? `♪ ${music.name}` : t("No music chosen")),
      h("button", { class: "ghost", type: "button", onclick: () => fileInput.click() }, music ? t("Other music…") : t("Choose music…")),
      music ? h("button", { class: "ghost", type: "button", onclick: async () => {
        try { take(await api("/api/lightshow/music", { method: "DELETE" })); } catch (e) { toast(e.message, "warn"); }
      } }, t("Remove")) : null].filter(Boolean));
  };
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    fileInput.value = "";
    if (!file) return;
    musicLine.replaceChildren(h("span", { class: "muted" }, t("Uploading {name}…", { name: file.name })));
    try {
      take(await api(`/api/lightshow/music?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file }));
      lightshowAudio();                    // load it ahead
    } catch (e) {
      toast(e.message, "warn");
      drawMusic();
    }
  });
  drawMusic();
  lightshowAudio();                        // load it ahead while the user reads the dialog

  // Settings: every field is saved when it changes, and shows the value the server keeps (clamped to its range)
  const setting = (key, label, attrs) => {
    const input = h("input", { type: "number", value: S.lightshow[key] ?? "", ...attrs });
    input.addEventListener("change", async () => {
      try {
        const status = await api("/api/lightshow/settings", { method: "POST", body: { [key]: input.value } });
        Object.assign(S.lightshow, status, { running: S.lightshow.running });
        input.value = S.lightshow[key];
      } catch (e) {
        toast(e.message, "warn");
      }
    });
    input.id = `fld-${++fieldHelpSeq}`;
    return h("div", { class: "field" }, h("label", { for: input.id }, h("span", {}, label)), input);
  };
  const settings = h("details", { class: "lightshow-settings" },
    h("summary", {}, t("Settings")),
    h("div", { class: "fields" },
      setting("bpm", t("Tempo (BPM)"), { min: "60", max: "200", step: "0.01" }),
      setting("intro_s", t("Lights start after (s)"), { min: "0", max: "120", step: "0.01" }),
      setting("offset_ms", t("Music later by (ms, negative: earlier)"), { min: "-2000", max: "2000", step: "10" }),
      setting("length_s", t("Length (s)"), { min: "10", max: "300", step: "1" })),
    h("p", { class: "muted" }, t("Set the tempo of your music and the second of its first beat after which the lights start. If the lights run ahead of the music, move the music earlier.")));

  dialog.append(
    h("h3", {}, t("Light show")),
    intro,
    musicLine, fileInput,
    settings,
    h("menu", {},
      h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Cancel")),
      start));
  dialog.addEventListener("close", () => {
    if (LIGHTSHOW.dialog === dialog) LIGHTSHOW.dialog = null;
    dialog.remove();
    if (!started) btnFocus();
  });
  LIGHTSHOW.dialog = dialog;
  document.body.append(dialog);
  dialog.showModal();
}
function btnFocus() {
  if (LIGHTSHOW.btn && LIGHTSHOW.btn.isConnected) LIGHTSHOW.btn.focus();
}

// The overlay: countdown, then the show. Every "lightshow" message rebuilds its content.
function lightshowOverlay() {
  if (!LIGHTSHOW.overlay) {
    LIGHTSHOW.overlay = h("div", { class: "lightshow-overlay", role: "status", "aria-live": "polite" }, h("div", { class: "lightshow-box" }));
  }
  if (!LIGHTSHOW.overlay.isConnected) document.body.append(LIGHTSHOW.overlay);
  return LIGHTSHOW.overlay;
}
function lightshowClose() {
  if (LIGHTSHOW.overlay) {
    LIGHTSHOW.overlay.remove();
    LIGHTSHOW.overlay = null;
  }
}
function lightshowStop() {
  api("/api/lightshow/stop", { method: "POST", body: {} }).catch((e) => toast(e.message, "warn"));
}
const lightshowList = (names) => h("ul", { class: "lightshow-list" }, (names || []).map((n) => h("li", {}, n)));
const lightshowStopButton = () => h("button", { class: "ghost", type: "button", onclick: lightshowStop }, t("Stop"));
const lightshowChecked = () => h("ul", { class: "lightshow-list lightshow-checks" },
  Object.entries(LIGHTSHOW.checks || {}).map(([name, ok]) =>
    h("li", { class: ok ? "ok" : "bad" }, h("span", { "aria-hidden": "true" }, ok ? "✓" : "✗"), ` ${name}`)));

// After a (re)connect: a show that runs gets its overlay back, one that ended meanwhile takes it away
function lightshowResume() {
  if (S.lightshow.running && !LIGHTSHOW.overlay) lightshowMessage({ phase: "go" });
  else if (!S.lightshow.running && LIGHTSHOW.overlay) {
    LIGHTSHOW.checks = null;
    lightshowClose();
  }
  renderLightshow();
}

function lightshowMessage(m) {
  if (m.phase === "countdown") {
    S.lightshow.running = true;
    LIGHTSHOW.checks = LIGHTSHOW.checks || {};
    const box = lightshowOverlay().firstChild;
    box.replaceChildren(
      h("div", { class: "lightshow-p", "aria-hidden": "true" }, String(m.number ?? "")),
      h("div", { class: "lightshow-printer" }, m.printer || ""),
      lightshowChecked(), lightshowStopButton());
  } else if (m.phase === "check") {
    LIGHTSHOW.checks = LIGHTSHOW.checks || {};
    if (m.printer) LIGHTSHOW.checks[m.printer] = !!m.ok;
    const list = lightshowOverlay().querySelector(".lightshow-checks");     // gone once the show has started
    if (list) list.replaceWith(lightshowChecked());
  } else if (m.phase === "go") {
    S.lightshow.running = true;
    lightshowMusicStart(m);
    const bpm = Number(m.bpm) || 126;
    const beatsIn = Math.max(0, Number(m.first_beat) || 0);          // the dot starts with the first beat
    const music = LIGHTSHOW.mine && S.lightshow.music;
    const box = lightshowOverlay().firstChild;
    box.replaceChildren(...[
      h("div", { class: "lightshow-go" }, t("Go!")),
      h("div", { class: "lightshow-pulse" }, h("span", { class: "lightshow-dot",
        style: `animation-duration:${+(60 / bpm).toFixed(4)}s;animation-delay:${+beatsIn.toFixed(3)}s` })),
      music ? h("div", { class: "lightshow-now" }, `♪ ${music.name}`) : null,
      lightshowList(m.printers),
      lightshowStopButton()].filter(Boolean));
  } else if (m.phase === "done") {
    S.lightshow.running = false;
    lightshowMusicEnd();
    LIGHTSHOW.checks = null;
    lightshowClose();
    toast(t("Light show finished."));
  } else if (m.phase === "aborted") {
    S.lightshow.running = false;
    lightshowMusicEnd();
    LIGHTSHOW.checks = null;
    lightshowClose();
    toast(m.message || t("Light show stopped."), "warn");
  }
  renderLightshow();
}
