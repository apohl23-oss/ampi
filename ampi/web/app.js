"use strict";

/* ---------- Helpers ---------- */
const $ = (sel, root = document) => root.querySelector(sel);

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

// The DOM writes null, undefined and false as text (“null”): fill() empties an element and adds what h() would
function fill(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter((kid) => kid !== null && kid !== undefined && kid !== false));
  return el;
}

/* ---------- Translations ----------
   Source strings are English. Other languages: /static/i18n/<lang>.json maps English → translation.
   Only plain string literals go into t(), so tests can check that every string has a translation. */
const I18N = { lang: "en", dict: {} };
function t(text, params) {
  let s = (I18N.lang !== "en" && I18N.dict[text]) || text;
  if (params) s = s.replace(/\{(\w+)\}/g, (m, k) => (k in params ? String(params[k]) : m));
  return s;
}
const locale = () => (I18N.lang === "de" ? "de-DE" : "en-GB");

// Web NFC (NDEFReader) exists only in Chrome on Android, and only over HTTPS or localhost
const nfcAvailable = () => "NDEFReader" in window && window.isSecureContext;
const NFC_SECONDS = 30;     // a scan or write ends by itself, so a forgotten dialog leaves no reader running

// One NFC attempt: it ends by itself after NFC_SECONDS and always stops the reader (a scan runs until its signal
// aborts); errors come back as readable text
async function nfcRun(run) {
  const ctrl = new AbortController();
  let expired = false;
  const timer = setTimeout(() => { expired = true; ctrl.abort(); }, NFC_SECONDS * 1000);
  try {
    return await run(ctrl.signal);
  } catch (e) {
    if (expired || (e && e.name === "AbortError")) throw new Error(t("No tag found."));
    if (e && e.name === "NotAllowedError") throw new Error(t("The browser does not allow NFC here: check the permission and open AMPI over HTTPS."));
    if (e && e.name === "NotSupportedError") throw new Error(t("This phone cannot read or write NFC tags."));
    throw e;
  } finally {
    clearTimeout(timer);
    ctrl.abort();
  }
}

// The tag's OpenSpool object: the first JSON MIME record; other records (e.g. a writer's URL) are ignored
function nfcOpenSpool(message) {
  const record = [...(message.records || [])].find((r) => r.recordType === "mime"
    && String(r.mediaType || "").toLowerCase().startsWith("application/json"));
  if (!record) throw new Error(t("This tag holds no OpenSpool data."));
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(record.data || new Uint8Array()));
}

// Waits for the first tag held to the phone and returns its OpenSpool object
function nfcReadTag(signal) {
  return new Promise((resolve, reject) => {
    const reader = new NDEFReader();
    reader.onreading = (e) => { try { resolve(nfcOpenSpool(e.message)); } catch (err) { reject(err); } };
    reader.onreadingerror = () => reject(new Error(t("The tag could not be read. Try again slowly and close to the tag.")));
    signal.addEventListener("abort", () => reject(new DOMException("", "AbortError")), { once: true });
    reader.scan({ signal }).catch(reject);
  });
}

async function setLanguage(lang) {
  lang = lang === "de" ? "de" : "en";
  if (lang !== "en" && (I18N.lang !== lang || !Object.keys(I18N.dict).length)) {
    try {
      I18N.dict = await (await fetch(`/static/i18n/${lang}.json`, { cache: "no-cache" })).json();
    } catch {
      I18N.dict = {};
    }
  }
  if (lang === "en") I18N.dict = {};
  const changed = I18N.lang !== lang;
  I18N.lang = lang;
  localStorage.setItem("ampi-lang", lang);
  document.documentElement.lang = lang;
  applyStaticTexts();
  if (changed) {
    renderAll();
    if (S.tab === "settings" && S.config) renderSettings(false);
    if (S.tab === "care") renderCare();
    if (S.tab === "gcode" && G.report) renderGcodeReport();
    if (setupDialog.open) renderSetup();
  }
  if (typeof oskRender === "function" && OSK.field) oskRender();
}

function applyStaticTexts() {
  for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
  for (const attr of ["placeholder", "title", "aria-label"]) {
    for (const el of document.querySelectorAll(`[data-i18n-${attr}]`)) el.setAttribute(attr, t(el.getAttribute(`data-i18n-${attr}`)));
  }
  $("#lang-toggle").textContent = I18N.lang.toUpperCase();
  renderSound();
  renderThemePicker();
}

function fmtDur(s) {
  if (s === null || s === undefined) return "–";
  const m = Math.round(s / 60), hh = Math.floor(m / 60), mm = m % 60;
  return hh ? `${hh} h ${String(mm).padStart(2, "0")} min` : `${mm} min`;
}
const fmtTemp = (v) => (v === null || v === undefined ? "–" : `${Math.round(v)}°`);
const fmtDate = (ts) => new Date(ts * 1000).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
const fmtClock = (ms) => new Date(ms).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const shortFile = (f) => (f || "").split("/").pop();
const ACTIVE = ["printing", "paused"];
const REPORT_URL = "https://github.com/apohl23-oss/ampi/issues/new?template=printer-report.yml";

const S = {
  states: {}, events: [], chat: [], pending: [], undo: [], client: {}, config: null, plugins: null, tab: "overview",
  spoolQuestions: [],
  queue: { entries: [], plates: {} },
  sound: (localStorage.getItem("ampi-sound") ?? localStorage.getItem("dw-sound")) === "1",
  controlId: localStorage.getItem("ampi-control") || "",
  lightshow: { running: false },     // the hidden light show (see "Light show" below)
};

let toastTimer;
function toast(text, level = "") {
  const el = $("#toast");
  el.textContent = text;
  el.className = `toast show ${level}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.className = "toast"), level === "critical" ? 10000 : 5000);
}

function confirmBox(text, yesLabel) {
  return new Promise((resolve) => {
    const d = $("#confirm-dialog");
    $("#confirm-text").textContent = text;
    $("#confirm-yes").textContent = yesLabel || t("Run");
    d.returnValue = "";
    d.onclose = () => resolve(d.returnValue === "yes");
    d.showModal();
  });
}

async function api(path, { method = "GET", body, raw = false, noLogin = false } = {}) {
  const opts = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    if (body instanceof Blob) {
      opts.body = body;
      opts.headers["Content-Type"] = body.type || "application/octet-stream";
    } else {
      opts.body = JSON.stringify(body);
      opts.headers["Content-Type"] = "application/json";
    }
  }
  const res = await fetch(path, opts);
  if (res.status === 401 && path !== "/api/login" && !noLogin) {
    showLogin();
    throw new Error(t("Sign-in required"));
  }
  if (raw && res.ok) return res;
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await res.json() : await res.blob();
  if (!res.ok) {
    const err = new Error((data && data.error) || t("Error {status}", { status: res.status }));
    err.code = data && data.code;     // e.g. "gcode_check" when the check before a print start refused it
    err.status = res.status;
    throw err;
  }
  return data;
}

/* ---------- Appearance ---------- */
const THEMES = [
  ["industrial", "Industrial"], ["classic", "Classic dark"], ["light", "Light"],
  ["terminal", "Terminal"], ["neon", "Neon"], ["ai", "Futuristic AI"],
  ["lime", "Touchscreen lime"], ["cobalt", "Touchscreen cobalt"], ["studio", "Slicer light"],
];
function currentTheme() {
  let saved = null;
  try { saved = localStorage.getItem("ampi-theme"); } catch (e) {}
  if (THEMES.some(([k]) => k === saved)) return saved;
  const serverDefault = document.documentElement.dataset.themeDefault;
  return THEMES.some(([k]) => k === serverDefault) ? serverDefault : "industrial";
}
function applyTheme(name, persist = true) {
  document.documentElement.dataset.theme = name;
  if (persist) { try { localStorage.setItem("ampi-theme", name); } catch (e) {} }
  const color = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  if (color) $('meta[name="theme-color"]').setAttribute("content", color);
  renderThemePicker();
}
function renderThemePicker() {
  const sel = $("#theme-select");
  const cur = currentTheme();
  sel.replaceChildren(...THEMES.map(([k, label]) => h("option", { value: k, selected: k === cur }, t(label))));
}
$("#theme-select").addEventListener("change", (e) => applyTheme(e.target.value));

/* ---------- On-screen keyboard (kiosk screens without a physical keyboard; off by default, per browser) ---------- */
const OSK_LETTERS_DE = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "ß"],
  ["q", "w", "e", "r", "t", "z", "u", "i", "o", "p", "ü"],
  ["a", "s", "d", "f", "g", "h", "j", "k", "l", "ö", "ä"],
  ["shift", "y", "x", "c", "v", "b", "n", "m", "back"],
];
const OSK_LETTERS_EN = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
  ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p"],
  ["a", "s", "d", "f", "g", "h", "j", "k", "l"],
  ["shift", "z", "x", "c", "v", "b", "n", "m", "back"],
];
const OSK_SYMBOLS = [
  ["!", "?", ".", ",", ";", ":", "'", '\"', "@", "#"],
  ["-", "_", "/", "\\", "(", ")", "[", "]", "{", "}"],
  ["<", ">", "=", "+", "*", "%", "&", "€", "$", "~"],
  ["page-letters", "`", "|", "^", "page-numbers", "enter"],
];
const OSK_NUMBERS = [
  ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
  ["0", ".", ",", "-", "+", "/", "%", "back", "enter"],
];
const OSK = { field: null, page: "letters", shiftNext: false, home: null, repeat: null, repeatTimer: null, cancelClose: null };

function oskEnabled() {
  try { return localStorage.getItem("ampi-kiosk") === "1"; } catch (e) { return false; }
}
function setOskEnabled(on) {
  try { if (on) localStorage.setItem("ampi-kiosk", "1"); else localStorage.removeItem("ampi-kiosk"); } catch (e) {}
  if (!on) oskClose();
  else if (oskIsEditable(document.activeElement)) oskOpen(document.activeElement);
}
function oskFromUrl() {
  try {
    const params = new URLSearchParams(location.search);
    const kiosk = params.get("kiosk");
    if (kiosk === "1") localStorage.setItem("ampi-kiosk", "1");
    else if (kiosk === "0") localStorage.removeItem("ampi-kiosk");
    if (params.has("kiosk") || params.has("theme")) {
      params.delete("kiosk");
      params.delete("theme");
      const rest = params.toString();
      history.replaceState(null, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
    }
  } catch (e) {}
}
function oskIsEditable(el) {
  if (!el || el.disabled || el.readOnly) return false;
  if (el.getAttribute && el.getAttribute("data-osk") === "off") return false;
  if (el.isContentEditable) return true;
  if (el.tagName === "TEXTAREA") return true;
  if (el.tagName !== "INPUT") return false;
  return ["", "text", "search", "url", "email", "password", "number", "tel"].includes((el.type || "text").toLowerCase());
}
function oskClearRepeat() {
  if (OSK.repeatTimer) clearTimeout(OSK.repeatTimer);
  if (OSK.repeat) clearInterval(OSK.repeat);
  OSK.repeat = null;
  OSK.repeatTimer = null;
}
function oskOpen(field) {
  const box = $("#osk");
  if (!field || !box) return;
  oskCancelClose();
  if (!OSK.home) OSK.home = box.parentNode;
  OSK.field = field;
  const mode = (field.inputMode || "").toLowerCase();
  OSK.page = (mode === "numeric" || mode === "decimal" || field.type === "number" || field.type === "tel") ? "numbers" : "letters";
  OSK.shiftNext = false;
  const dialog = document.querySelector("dialog[open]");
  if (dialog && box.parentNode !== dialog) {
    dialog.append(box);
    dialog.addEventListener("close", () => { if (OSK.field) oskClose(); }, { once: true });
  }
  oskRender();
  box.hidden = false;
  document.documentElement.classList.add("osk-open");
  requestAnimationFrame(() => { try { field.scrollIntoView({ block: "nearest" }); } catch (e) {} });
}
// Closes the keyboard once the tap that asked for it is over. Hiding it on pointerdown or on the focus change moves
// the page under the finger, and Chrome aims the tap's click at whatever is there afterwards (found at 800x480: the
// Enter key's click landed on "Start a new conversation" and wiped the chat; tapping "Send" with the keyboard open
// closed it and the click missed the button). Without a click (focus moved by the Tab key) a timer closes it.
function oskCloseAfterTap() {
  oskCancelClose();
  const close = () => { oskCancelClose(); oskClose(); };
  const timer = setTimeout(close, 700);
  document.addEventListener("click", close, true);
  OSK.cancelClose = () => { clearTimeout(timer); document.removeEventListener("click", close, true); };
}
function oskCancelClose() {
  const cancel = OSK.cancelClose;
  OSK.cancelClose = null;
  if (cancel) cancel();
}
function oskClose() {
  const box = $("#osk");
  oskCancelClose();
  oskClearRepeat();
  if (box) {
    box.hidden = true;
    if (OSK.home && box.parentNode !== OSK.home) OSK.home.append(box);
  }
  document.documentElement.classList.remove("osk-open");
  OSK.field = null;
}
function oskFieldOk() {
  return OSK.field && document.contains(OSK.field) && oskIsEditable(OSK.field);
}
function oskDispatchInput(field, inputType, data) {
  field.dispatchEvent(new InputEvent("input", { bubbles: true, inputType, data }));
}
function oskInsert(text) {
  if (!oskFieldOk()) { oskClose(); return; }
  const field = OSK.field;
  let done = false;
  if (document.activeElement === field) {
    try { done = document.execCommand("insertText", false, text); } catch (e) { done = false; }
  }
  if (!done && (field.tagName === "INPUT" || field.tagName === "TEXTAREA")) {
    try {
      const start = field.selectionStart === null || field.selectionStart === undefined ? field.value.length : field.selectionStart;
      const end = field.selectionEnd === null || field.selectionEnd === undefined ? start : field.selectionEnd;
      field.setRangeText(text, start, end, "end");
      oskDispatchInput(field, "insertText", text);
      done = true;
    } catch (e) { field.value += text; oskDispatchInput(field, "insertText", text); done = true; }
  }
  if (!done && field.isContentEditable) {
    const sel = window.getSelection();
    if (sel && sel.rangeCount) {
      const range = sel.getRangeAt(0);
      range.deleteContents();
      range.insertNode(document.createTextNode(text));
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
      oskDispatchInput(field, "insertText", text);
      done = true;
    }
  }
  if (!done) return;
  if (OSK.shiftNext && text.length === 1 && /[a-zäöüß]/i.test(text)) {
    OSK.shiftNext = false;
    oskRender();
  }
}
function oskBackspace() {
  if (!oskFieldOk()) { oskClose(); return; }
  const field = OSK.field;
  if (document.activeElement === field) {
    let done = false;
    try { done = document.execCommand("delete"); } catch (e) { done = false; }
    if (done) return;
  }
  if (field.tagName === "INPUT" || field.tagName === "TEXTAREA") {
    try {
      let start = field.selectionStart, end = field.selectionEnd;
      if (start === null || start === undefined) { start = field.value.length; end = start; }
      if (start === end) start = Math.max(0, start - 1);
      field.setRangeText("", start, end, "end");
      oskDispatchInput(field, "deleteContentBackward", null);
    } catch (e) {}
    return;
  }
  try { document.execCommand("delete"); } catch (e) {}
}
function oskEnter() {
  if (!oskFieldOk()) { oskClose(); return; }
  const field = OSK.field;
  if (field.tagName === "INPUT" && field.form) {
    // A valid form is done: close the keyboard so the answer has the room (480px screens). An invalid one keeps it
    // open, the browser shows what is missing and the person can correct it at once.
    const valid = field.form.checkValidity();
    field.form.requestSubmit();
    if (valid) oskCloseAfterTap();
  } else if (field.tagName === "TEXTAREA") oskInsert("\n");
  else field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
}
function oskKeyButton(token) {
  const upper = (s) => (OSK.shiftNext && OSK.page === "letters" && s !== "ß" ? s.toUpperCase() : s);
  if (token === "shift") return h("button", { type: "button", class: "osk-key osk-key--shift" + (OSK.shiftNext ? " osk-key--active" : ""), "data-action": "shift", "aria-label": t("Shift") }, "⇧");
  if (token === "back") return h("button", { type: "button", class: "osk-key osk-key--back", "data-action": "back", "aria-label": t("Backspace") }, "⌫");
  if (token === "enter") return h("button", { type: "button", class: "osk-key osk-key--enter", "data-action": "enter", "aria-label": t("Enter") }, "↵");
  if (token === "page-letters") return h("button", { type: "button", class: "osk-key osk-key--page", "data-action": "page-letters" }, t("Letters"));
  if (token === "page-numbers") return h("button", { type: "button", class: "osk-key osk-key--page", "data-action": "page-numbers" }, t("Numbers"));
  if (token === "page-symbols") return h("button", { type: "button", class: "osk-key osk-key--page", "data-action": "page-symbols" }, t("Symbols"));
  const shown = upper(token);
  return h("button", { type: "button", class: "osk-key", "data-key": shown }, shown);
}
function oskRender() {
  const box = $("#osk");
  if (!box) return;
  const table = OSK.page === "symbols" ? OSK_SYMBOLS : OSK.page === "numbers" ? OSK_NUMBERS : (I18N.lang === "de" ? OSK_LETTERS_DE : OSK_LETTERS_EN);
  const hasBack = table.some((row) => row.includes("back"));
  const bottom = [];
  if (OSK.page !== "letters") bottom.push(oskKeyButton("page-letters"));
  if (OSK.page !== "symbols") bottom.push(oskKeyButton("page-symbols"));
  if (OSK.page !== "numbers") bottom.push(oskKeyButton("page-numbers"));
  bottom.push(h("button", { type: "button", class: "osk-key osk-spacer", "data-key": " " }, t("Space")));
  bottom.push(oskKeyButton("enter"));
  if (!hasBack) bottom.push(oskKeyButton("back"));
  bottom.push(h("button", { type: "button", class: "osk-key osk-close", "data-action": "close", "aria-label": t("Hide keyboard") }, "✕"));
  fill(box, ...table.map((row) => h("div", { class: "osk-row" }, row.map(oskKeyButton))),
    h("div", { class: "osk-row" }, bottom));
}
function installOsk() {
  const box = $("#osk");
  if (!box) return;
  document.addEventListener("focusin", (e) => {
    // Focus alone only moves an open keyboard to the next field. Opening needs a tap (pointerdown below): a dialog
    // that focuses its first field by itself (the login dialog) must not cover its own "sign in from another
    // device" button with the keyboard.
    if (oskEnabled() && oskIsEditable(e.target) && OSK.field) oskOpen(e.target);
    else if (OSK.field && !box.contains(e.target) && !oskIsEditable(e.target)) oskCloseAfterTap();
  });
  document.addEventListener("pointerdown", (e) => {
    if (oskEnabled() && oskIsEditable(e.target)) oskOpen(e.target);
  });
  document.addEventListener("keydown", (e) => {
    if (OSK.field && e.key === "Escape") { e.preventDefault(); e.stopPropagation(); oskClose(); }
  }, true);
  box.addEventListener("pointerdown", (e) => {
    const btn = e.target.closest("[data-key],[data-action]");
    if (!btn) return;
    e.preventDefault();
    if (!oskFieldOk()) { oskClose(); return; }
    const action = btn.getAttribute("data-action");
    if (action === "back") {
      oskClearRepeat();
      oskBackspace();
      OSK.repeatTimer = setTimeout(() => { OSK.repeat = setInterval(oskBackspace, 70); }, 400);
    } else if (action === "shift") { OSK.shiftNext = !OSK.shiftNext; oskRender(); }
    else if (action === "close") oskCloseAfterTap();
    else if (action === "enter") oskEnter();
    else if (action && action.startsWith("page-")) { OSK.page = action.slice(5); oskRender(); }
    else oskInsert(btn.getAttribute("data-key"));
  });
  const stopRepeat = () => oskClearRepeat();
  box.addEventListener("pointerup", stopRepeat);
  box.addEventListener("pointercancel", stopRepeat);
  box.addEventListener("pointerleave", stopRepeat);
  window.addEventListener("pointerup", stopRepeat);
}

$("#lang-toggle").addEventListener("click", async () => {
  const next = I18N.lang === "de" ? "en" : "de";
  try {
    const client = await api("/api/language", { method: "POST", body: { language: next } });
    S.client = client;
    await setLanguage(client.language || next);
  } catch (e) {
    toast(e.message, "warn");
  }
});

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
  S.tab = TABS.includes(tab) ? tab : "overview";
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

/* ---------- Overview ---------- */
// Camera images by place and printer ("card:u1", "ctl:u1", "big:u1"): the same printer shows in the overview, beside
// the controls and in the large view, each image kept across the rebuilds of its card
const cams = {};
function cameraFor(pid, place = "card") {
  const key = `${place}:${pid}`;
  if (!cams[key]) {
    const img = h("img", { class: "camera", alt: t("Camera image") });
    const note = h("span", { class: "camera-note", hidden: true });
    const open = place === "big" ? {} : {
      role: "button", tabindex: "0", title: t("Show the camera large"),
      onclick: (e) => { e.stopPropagation(); openCamera(pid); },
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCamera(pid); } },
    };
    cams[key] = { pid, box: h("div", { class: "camera-box", ...open }, img, note), img, note };
    // An error on the large image while it streams: the stream failed, so poll snapshots for a while
    img.addEventListener("error", () => {
      if (key === bigLive.key && bigLive.live && !bigLive.closing && $("#camera-dialog").open) bigLiveFailed();
    });
    refreshCam(key);
  }
  return cams[key].box;
}
// Every image of one printer, e.g. after switching its light
const refreshPrinterCams = (pid) => Object.keys(cams).filter((k) => cams[k].pid === pid).forEach(refreshCam);
// Time of an old camera image: the clock time if it is from today, else date and time
const fmtTaken = (ts) => (new Date(ts * 1000).toDateString() === new Date().toDateString() ? fmtClock(ts * 1000) : fmtDate(ts));
async function refreshCam(key) {
  const cam = cams[key];
  if (!cam || cam.img.dataset.loading) return;
  if (key === bigLive.key && bigLive.live) return; // the stream owns the image
  cam.img.dataset.loading = "1";
  try {
    const res = await fetch(`/api/printers/${encodeURIComponent(cam.pid)}/snapshot`, { cache: "no-store", credentials: "same-origin" });
    const inLive = (k) => k === bigLive.key && bigLive.live;
    if (res.ok && !inLive(key)) {
      // The server sends X-Image-Time only when the camera served an old image (e.g. it is asleep)
      const taken = Number(res.headers.get("X-Image-Time")) || 0;
      const body = await res.blob();
      if (inLive(key)) return; // live mode started while the snapshot was in flight
      const url = URL.createObjectURL(body);
      const old = cam.img.src;
      cam.img.src = url;
      if (old.startsWith("blob:")) URL.revokeObjectURL(old);
      cam.note.textContent = taken ? t("Not live – image from {time}", { time: fmtTaken(taken) }) : "";
      cam.note.hidden = !taken || inLive(key);
    }
  } catch { /* next attempt */ } finally {
    delete cam.img.dataset.loading;
  }
}
// Images on screen: the overview cards or the camera beside the controls (a hidden tab has no offsetParent).
// The large view streams live (or polls once a second while the stream does not work).
function refreshVisibleCams() {
  if (document.hidden) return;
  for (const [key, cam] of Object.entries(cams)) {
    const s = S.states[cam.pid];
    if (!key.startsWith("big:") && cam.box.isConnected && cam.box.offsetParent !== null && s?.camera && s?.online) refreshCam(key);
  }
}
setInterval(refreshVisibleCams, 5000);

// Large camera view: tapping an image opens it as a live stream (multipart/x-mixed-replace in the <img>). While the
// page is visible the image streams without reloading; if the stream ends it falls back to snapshots every second and
// retries the stream after 30 s. Closing the dialog or hiding the page ends the connection.
const LIVE_RETRY_MS = 30000, LIVE_POLL_MS = 1000;
const bigLive = { pid: null, key: null, live: false, retryTimer: null, pollTimer: null, closing: false, badge: null };

// Live mode: the stream owns the big image, no polling, no "not live" note, a "Live" badge on it
function startBigLive() {
  const cam = cams[bigLive.key];
  if (!cam || document.hidden || !$("#camera-dialog").open) return;
  clearTimeout(bigLive.retryTimer);
  clearTimeout(bigLive.pollTimer);
  bigLive.retryTimer = bigLive.pollTimer = null;
  bigLive.closing = false;
  bigLive.live = true;
  delete cam.img.dataset.loading; // a snapshot still in flight must not count later
  if (!bigLive.badge) bigLive.badge = h("span", { class: "camera-live", title: t("Live image from the camera") }, t("Live"));
  if (!bigLive.badge.isConnected) cam.box.appendChild(bigLive.badge);
  cam.note.hidden = true;
  cam.img.src = `/api/printers/${encodeURIComponent(cam.pid)}/stream?t=${Date.now()}`;
}

// Ends the stream for real: the flag keeps the resulting error event from counting as a failure
function stopStreamImg() {
  bigLive.closing = true;
  bigLive.live = false;
  const cam = cams[bigLive.key];
  if (cam) {
    cam.img.src = "data:,"; // aborts the stream request
    if (bigLive.badge) bigLive.badge.remove();
  }
}
// Leaves the dialog altogether: stream, poll and retry timer stop
function stopBigLive() {
  clearTimeout(bigLive.retryTimer);
  clearTimeout(bigLive.pollTimer);
  bigLive.retryTimer = bigLive.pollTimer = null;
  stopStreamImg();
  bigLive.closing = false;
  bigLive.pid = bigLive.key = null;
}
// The stream ended (camera closed it, printer offline…): snapshots every second, stream again later
function bigLiveFailed() {
  stopStreamImg();
  bigLive.closing = false;
  const key = bigLive.key;
  const poll = async () => {
    bigLive.pollTimer = null;
    if (bigLive.key !== key || bigLive.live || document.hidden) return; // visible again: startBigLive takes over
    await refreshCam(key); // self-paced: next attempt when this one is done
    if (bigLive.key === key && !bigLive.live && !document.hidden) bigLive.pollTimer = setTimeout(poll, LIVE_POLL_MS);
  };
  poll();
  bigLive.retryTimer = setTimeout(() => { if (bigLive.key === key) startBigLive(); }, LIVE_RETRY_MS);
}
function openCamera(pid) {
  const s = S.states[pid];
  if (!s) return;
  const d = $("#camera-dialog");
  const key = `big:${pid}`;
  if (bigLive.key !== key) stopBigLive(); // another printer: stop its stream first
  d.replaceChildren(
    h("div", { class: "card-head" }, h("h2", {}, lamp(s.status), h("span", {}, s.name)),
      h("button", { class: "ghost close", type: "button", "aria-label": t("Close"), onclick: () => d.close() }, "×")),
    cameraFor(pid, "big"),
    h("div", { class: "row camera-actions" }, lightBar(s),
      h("button", { class: "plain", type: "button", onclick: () => { d.close(); openControl(pid); } }, t("Open in Control"))),
    cameraCheckBox(s));
  bigLive.pid = pid;
  bigLive.key = key;
  d.onclose = () => { if (bigLive.key === key) stopBigLive(); };
  d.showModal();
  startBigLive();
}
// A hidden page must not keep the camera connection (phones, tablets); visible again: live on
document.addEventListener("visibilitychange", () => {
  if (!bigLive.key) return;
  if (document.hidden) {
    clearTimeout(bigLive.retryTimer); // no snapshots and no retries for a page nobody sees
    clearTimeout(bigLive.pollTimer);
    bigLive.retryTimer = bigLive.pollTimer = null;
    stopStreamImg();
  } else startBigLive();
});
$("#camera-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

// A camera image from a chat answer or a print report opens large on the page with a close button (×), not in a new
// tab: an installed app (home screen) has no browser bar there and no way back. A tap beside the image or Escape
// closes it as well.
function openImage(src, alt) {
  const d = $("#image-dialog");
  d.replaceChildren(
    h("div", { class: "card-head" }, h("h2", {}, alt),
      h("button", { class: "ghost close", type: "button", "aria-label": t("Close"), onclick: () => d.close() }, "×")),
    h("img", { class: "image-full", src, alt }));
  d.showModal();
}
$("#image-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
// The close event comes later: an image opened again meanwhile must keep its content
$("#image-dialog").addEventListener("close", (e) => { if (!e.currentTarget.open) e.currentTarget.replaceChildren(); });
// The link around a small image: a tap opens openImage; ctrl/cmd/shift-click and the middle button keep the new tab
function imageLink(src, alt, cls, img) {
  return h("a", { class: cls, href: src, target: "_blank", rel: "noopener", onclick: (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    openImage(src, alt);
  } }, img);
}

// Tapping a printer card opens it in Control; buttons, switches and the camera image keep their own job
function openControl(pid) {
  S.controlId = pid;
  localStorage.setItem("ampi-control", pid);
  switchTab("control");
  window.scrollTo({ top: 0 });
}
const OWN_TAP = "button, a, input, select, textarea, label, .camera-box, .light-bar, .add-camera";

// Status lamp: the signature of AMPI (Ampel = traffic light)
const lamp = (status) => h("span", { class: `lamp ${status}`, "aria-hidden": "true" });

// Preview of the running print (printers with can_thumbnail): fetched once per file, kept as a blob URL.
// The card is rebuilt with every update, so the image must not be fetched again each time.
const THUMBS = {};   // "printer|file" → blob URL; "" while loading or when the printer has none
function printThumb(s) {
  if (!s.can_thumbnail || !ACTIVE.includes(s.status) || !s.filename) return null;
  const key = `${s.id}|${s.filename}`;
  if (!(key in THUMBS)) {
    THUMBS[key] = "";
    api(`/api/printers/${encodeURIComponent(s.id)}/thumbnail`, { raw: true })
      .then((res) => res.blob())
      .then((blob) => {
        THUMBS[key] = URL.createObjectURL(blob);
        document.querySelectorAll(`img[data-thumb="${CSS.escape(key)}"]`).forEach((img) => { img.src = THUMBS[key]; img.hidden = false; });
      })
      .catch(() => setTimeout(() => { if (THUMBS[key] === "") delete THUMBS[key]; }, 30000));   // try again later
  }
  return h("img", { class: "job-thumb", "data-thumb": key, src: THUMBS[key] || null, hidden: !THUMBS[key], alt: t("Preview of the print") });
}

// The printer's error or status line, unless one of its alerts already shows that text (a Bambu error code comes as
// both: the error and the alert with its code, which would read twice on the card)
function cardNotice(s) {
  const shown = new Set((s.alerts || []).map((a) => a.text));
  if (s.error) return shown.has(s.error) ? null : h("div", { class: "notice bad" }, s.error);
  return s.message && !shown.has(s.message) ? h("div", { class: "notice" }, s.message) : null;
}

function buildCard(s) {
  const active = ACTIVE.includes(s.status);
  const showJob = s.filename && (active || s.status === "complete");
  const pct = s.progress !== null && s.progress !== undefined ? Math.round(s.progress * 100) : null;
  const open = (e) => {
    if (e.type === "keydown" && (e.key !== "Enter" || e.target !== e.currentTarget)) return;
    if (e.type === "click" && e.target.closest(OWN_TAP)) return;
    openControl(s.id);
  };
  return h("article", { class: `card plate openable status-${s.status}`, "data-id": s.id, tabindex: "0",
    "aria-label": t("{name}: open in Control", { name: s.name }), onclick: open, onkeydown: open },
    h("div", { class: "card-head" },
      h("h2", {}, lamp(s.status), h("span", {}, s.name)),
      h("span", { class: `badge ${s.status}` }, s.status_label)),
    cardNotice(s),
    (s.alerts || []).map((a) => h("div", { class: `notice ${a.level === "critical" ? "bad" : ""}`, title: a.code || "" }, a.text)),
    s.preheat ? h("div", { class: "notice info" }, preheatText(s.preheat)) : null,
    s.locked ? h("div", { class: "notice locked" }, lockedText(s)) : null,
    s.door_open ? h("div", { class: active ? "notice bad" : "notice" }, t("Door or lid is open.")) : null,
    queueLine(s),
    showJob ? h("div", { class: "file" }, printThumb(s), h("span", {}, shortFile(s.filename))) : null,
    pct !== null ? h("div", { class: `progress ${s.status === "printing" ? "running" : ""}` }, h("span", { style: `width:${pct}%` })) : null,
    showJob ? h("div", { class: "facts" },
      pct !== null ? h("span", {}, h("b", {}, `${pct} %`)) : null,
      active && s.remaining_s !== null ? h("span", {}, t("left"), " ", h("b", {}, fmtDur(s.remaining_s))) : null,
      active && s.remaining_s !== null ? h("span", {}, t("done at"), " ", h("b", {}, fmtClock(Date.now() + s.remaining_s * 1000))) : null,
      s.elapsed_s ? h("span", {}, t("printing for"), " ", h("b", {}, fmtDur(s.elapsed_s))) : null,
      s.layer !== null ? h("span", {}, t("layer"), " ", h("b", {}, `${s.layer}/${s.total_layers ?? "?"}`)) : null,
      s.active_tool ? h("span", {}, t("active:"), " ", h("b", {}, s.active_tool)) : null) : null,
    watchLine(s),
    s.heaters.length ? h("div", { class: "temps" }, s.heaters.map((x) =>
      h("div", { class: "temp" + (x.target ? " hot" : "") }, h("small", {}, x.label), h("strong", {}, fmtTemp(x.actual)),
        x.target ? h("em", {}, ` / ${Math.round(x.target)}°`) : null))) : null,
    s.filaments.length ? h("div", { class: "filaments" }, s.filaments.map((f) =>
      h("span", { class: "spool" + (f.present === false ? " empty" : ""), title: [f.vendor, f.material].filter(Boolean).join(" ") },
        h("i", { style: `background:${fillOf(f)}` }),
        `${f.label}: ${f.material || t("empty")}${f.remaining !== null && f.remaining !== undefined ? ` · ${f.remaining} %` : ""}`,
        // assigned spool of the filament library: rest in grams and as a bar
        f.spool ? h("b", { class: "spool-left", title: f.spool.name }, `≈ ${fmtGrams(f.spool.remaining)}`) : null,
        f.spool ? spoolBar(f.spool.remaining, f.spool.net_weight) : null,
        spoolAsk(s, f)))) : null,
    lightBar(s),
    s.camera && s.online ? cameraFor(s.id) : addCameraCard(s),
  );
}

// Why a printer with a camera shows no image (no ffmpeg, LAN liveview off): said where the image would be
function camNote(s) {
  return s.online && !s.camera && s.camera_note ? h("p", { class: "muted cam-note" }, s.camera_note) : null;
}

// Where a camera mount can be found: AMPI itself never fetches these, the user clicks through
function mountSearchUrls(s) {
  const base = String(s.name || s.model || "").trim();
  if (!base) return null;
  const term = encodeURIComponent(`${base} camera mount`);
  return {
    printables: `https://www.printables.com/search/models?q=${term}`,
    makerworld: `https://makerworld.com/en/search/models?keyword=${term}`,
    thingiverse: `https://www.thingiverse.com/search?q=${term}`,
  };
}

// No camera at all: placement advice and mount searches where the image would be. A printer that has a
// camera AMPI cannot read (camera_note) keeps its note instead – "add a camera" would be wrong there.
const cameraAdviceOpen = new Set();   // printer ids whose advice is unfolded: every state update rebuilds the card
function addCameraCard(s) {
  if (s.camera_note) return camNote(s);
  if (s.camera) return null;
  const urls = mountSearchUrls(s);
  const advice = [
    t("Mount the camera at a frame corner or on the side, tilted slightly down (about 15°), so the whole bed is visible and the print head does not hide it."),
    t("Light the print from the camera's side, diffusely (an LED strip hidden behind the frame rail works well). Avoid light coming from behind the printer."),
    t("Set a fixed or manual focus on the print area instead of autofocus — autofocus hunts when the head moves past."),
    t("720p at 5–10 frames per second is enough; more only loads the computer."),
    t("On a bed slinger, a frame mount keeps the cable still; a bed-mounted camera needs a generous service loop that follows the bed's travel."),
    t("On a CoreXY or enclosed gantry printer the frame mount's cable stays still too; only a nozzle camera's cable follows the toolhead loom."),
    t("A camera at the nozzle (30–50 mm away) is a useful extra for the first layer — it does not replace the overview."),
  ];
  const link = (url, label) => h("a", { class: "button ghost", href: url, target: "_blank", rel: "noopener noreferrer" }, label);
  // Folded: the advice would make a camera-less printer's card much taller than its neighbours
  return h("details", { class: "add-camera", open: cameraAdviceOpen.has(s.id),
    ontoggle: (e) => { if (e.currentTarget.open) cameraAdviceOpen.add(s.id); else cameraAdviceOpen.delete(s.id); } },
    h("summary", {}, t("Add a camera")),
    h("ul", {}, advice.map((text) => h("li", {}, text))),
    urls ? h("div", { class: "row mount-links" },
      link(urls.printables, t("Find a mount on Printables")),
      link(urls.makerworld, t("Find a mount on MakerWorld")),
      link(urls.thingiverse, t("Find a mount on Thingiverse"))) : null,
    urls ? h("p", { class: "muted" }, t("Only the search term leaves this device.")) : null);
}

// Camera placement check: one snapshot judged by the configured image model, area by area, until it passes
const cameraChecks = {};
const CAMERA_CHECK_LABELS = () => ({
  bed: t("Bed fully visible"), nozzle: t("Nozzle visible"), sharpness: t("Sharpness"),
  lighting: t("Light and glare"), background: t("Background"),
});
function paintCameraCheck(s, box) {
  const st = cameraChecks[s.id] || {};
  const result = st.result;
  const labels = CAMERA_CHECK_LABELS();
  const row = (key) => {
    const area = (result && result.areas && result.areas[key]) || { status: "warn", hint: "" };
    const word = area.status === "pass" ? t("OK") : area.status === "fail" ? t("Problem") : t("Check");
    return h("div", { class: `camera-check-area ${area.status}` },
      h("strong", {}, labels[key]), h("span", { class: "camera-check-status" }, word),
      area.hint ? h("span", { class: "muted" }, area.hint) : null);
  };
  const referenceAt = (result && result.reference_saved ? result.reference_at : null) || s.camera_reference_at;
  const justSaved = !!(result && result.reference_saved);
  box.replaceChildren(...[
    h("p", { class: "muted" }, t("The image is sent to the image model you configured.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", disabled: !!st.running || S.access === "read",
        onclick: () => checkCameraImage(s, box) },
        st.running ? t("Checking the camera image …") : result ? t("Check again") : t("Check camera image"))),
    result ? h("div", {}, ["bed", "nozzle", "sharpness", "lighting", "background"].map(row),
      result.summary ? h("p", {}, result.summary) : null) : null,
    result && result.reference_note ? h("p", { class: "notice" }, result.reference_note) : null,
    referenceAt ? h("p", {}, justSaved ? t("Reference image saved.") : t("Reference image saved {when}.", { when: agoText(referenceAt) }), " ",
      h("button", { class: "plain", type: "button", onclick: () => showReferenceImage(s, box) }, t("Show reference image"))) : null,
    st.referenceUrl ? h("img", { class: "camera-reference-img", src: st.referenceUrl, alt: t("Camera image") }) : null].filter(Boolean));
}
function cameraCheckBox(s) {
  const box = h("div", { class: "camera-check" });
  box.dataset.cameraPrinter = s.id;
  paintCameraCheck(s, box);
  return box;
}
function revokeReferenceUrl(st) {
  if (st.referenceUrl) { URL.revokeObjectURL(st.referenceUrl); st.referenceUrl = null; }
}
function repaintCameraChecks(s) {
  // A re-render (tab switch, broadcast, language change) replaces the panel while a check is running;
  // repaint every currently connected panel for this printer, from the latest state, not just the originator.
  const live = (S.states && S.states[s.id]) || s;
  document.querySelectorAll(".camera-check").forEach((box) => {
    if (box.isConnected && box.dataset.cameraPrinter === s.id) paintCameraCheck(live, box);
  });
}
async function checkCameraImage(s, box) {
  const st = cameraChecks[s.id] || (cameraChecks[s.id] = {});
  if (st.running) return;
  st.running = true;
  paintCameraCheck(s, box);
  try {
    st.result = await api(`/api/printers/${encodeURIComponent(s.id)}/camera-check`,
      { method: "POST", body: { save_reference: true } });
    if (st.result.reference_saved) {
      s.camera_reference_at = st.result.reference_at;
      if (S.states && S.states[s.id]) S.states[s.id].camera_reference_at = st.result.reference_at;
      revokeReferenceUrl(st);   // the shown blob is the replaced reference: release it, do not leak it
    }
  } catch (err) {
    toast(err.message, "warn");
  } finally {
    st.running = false;
    repaintCameraChecks(s);
  }
}
async function showReferenceImage(s, box) {
  const st = cameraChecks[s.id] || (cameraChecks[s.id] = {});
  try {
    const res = await api(`/api/printers/${encodeURIComponent(s.id)}/camera-reference`, { raw: true });
    const blob = await res.blob();
    revokeReferenceUrl(st);
    st.referenceUrl = URL.createObjectURL(blob);
    repaintCameraChecks(s);
  } catch (err) {
    toast(err.message, "warn");
  }
}

// AI watcher: what the last image check of the running print saw (Settings → Image recognition)
const agoText = (ts) => {
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  return m < 1 ? t("just now") : t("{minutes} min ago", { minutes: m });
};
function watchLine(s) {
  const w = s.watch;
  if (!w) return null;
  const text = w.level === "wait" ? t("AI watcher: waiting for the first image check")
    : w.level === "warn" ? t("AI watcher: possible failure – {reason}", { reason: w.text || "?" })
      : w.level === "off" ? t("AI watcher: image not usable – {reason}", { reason: w.text || "?" })
        : w.text ? t("AI watcher: looks fine – {reason}", { reason: w.text }) : t("AI watcher: looks fine");
  return h("div", { class: `watch-line ${w.level}` }, icon("eye"), h("span", {}, text, w.time ? ` · ${agoText(w.time)}` : ""));
}

// Light switch right at the camera image: switch it and watch the picture change, without changing tabs
function lightBar(s) {
  if (!s.online || s.light === null || s.light === undefined) return null;
  const ctl = s.can_control !== false && S.access !== "read";
  const toggle = async (e) => {
    const btn = e.currentTarget;
    const on = btn.getAttribute("aria-checked") !== "true";
    btn.setAttribute("aria-checked", String(on));            // answer at once, the printer's state follows
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/action`, { method: "POST", body: { action: "set_light", params: { on } } });
      [800, 2500].forEach((ms) => setTimeout(() => refreshPrinterCams(s.id), ms));
    } catch (err) {
      btn.setAttribute("aria-checked", String(!on));
      toast(err.message, "warn");
    }
  };
  return h("div", { class: "light-bar" }, icon("bulb"), h("span", {}, t("Lighting")),
    h("button", { class: "switch", type: "button", role: "switch", "aria-checked": String(!!s.light),
      "aria-label": t("{name}: lighting", { name: s.name }), disabled: !ctl, onclick: toggle }));
}

function renderCards() {
  const box = $("#cards");
  const list = Object.values(S.states);
  if (!list.length) {
    box.replaceChildren(h("div", { class: "empty-state" },
      h("p", {}, t("No printer set up yet.")),
      h("button", { class: "primary", onclick: () => switchTab("settings") }, t("Add printer"))));
    return;
  }
  box.replaceChildren(...list.map(buildCard));
}

function updatePrinter(s) {
  const old = document.querySelector(`#cards .card[data-id="${CSS.escape(s.id)}"]`);
  if (old) old.replaceWith(buildCard(s));
  else renderCards();
  if (S.tab === "control" && currentControlId() === s.id) updateControl(s);
}

/* ---------- Emergency stop ----------
   The red button in the header, on every tab. First step: every print cancelled, every heater off. Klipper and
   RepRapFirmware printers can instead be stopped hard (M112). One confirmation, then the result per printer. */
function openEmergency() {
  const d = $("#estop-dialog");
  const list = Object.values(S.states);
  const hard = list.filter((s) => s.can_emergency_stop && s.online && s.can_control !== false);
  const hardMarlin = hard.filter((s) => s.kind === "marlin");
  const hardOther = hard.filter((s) => s.kind !== "marlin");
  const plan = (s) => (!s.online ? t("not reachable – stop it on the printer")
    : s.can_control === false ? t("AMPI may only watch it – stop it on the printer")
      : s.kind === "marlin" ? (ACTIVE.includes(s.status)
        ? t("cancel the print; switch heaters off at the printer's display or power switch")
        : t("switch heaters off at the printer's display or power switch"))
      : ACTIVE.includes(s.status) ? t("cancel the print, heaters off") : t("heaters off"));
  const result = h("div", { class: "estop-result", hidden: true, "aria-live": "assertive" });
  const back = h("button", { class: "ghost", type: "button", onclick: () => d.close() }, t("Back"));
  const run = async (stopHard) => {
    d.querySelectorAll("button[data-run]").forEach((b) => (b.disabled = true));
    result.hidden = false;
    result.replaceChildren(h("p", {}, t("Stopping all printers …")));
    try {
      const r = await api("/api/emergency-stop", { method: "POST", body: { hard: stopHard } });
      result.replaceChildren(h("ul", {}, r.printers.map((p) =>
        h("li", { class: p.ok ? "ok" : p.ok === false ? "bad" : "busy" }, p.text))));
      toast(r.ok ? t("All printers are stopped.") : t("Emergency stop sent – check the printers marked red."), "critical");
    } catch (e) {
      result.replaceChildren(h("p", { class: "notice bad" }, e.message));
      d.querySelectorAll("button[data-run]").forEach((b) => (b.disabled = false));
    }
    back.textContent = t("Close");
  };
  fill(d,
    h("h2", {}, icon("stop", "ico estop-ico"), h("span", {}, t("Stop all printers?"))),
    list.length ? h("ul", { class: "estop-plan" }, list.map((s) => h("li", {}, h("b", {}, s.name), " – ", plan(s))))
      : h("p", { class: "muted" }, t("No printer set up yet.")),
    h("p", { class: "muted" }, t("Every preheat ends too, and the print queues wait until you confirm the plate is clear. This button works over the network and replaces no emergency switch on the printer.")),
    result,
    h("menu", { class: "estop-menu" }, back,
      hard.length ? h("button", { class: "danger outline", type: "button", "data-run": "1", onclick: () => run(true) }, t("Stop hard at once (M112)")) : null,
      h("button", { class: "danger estop-go", type: "button", "data-run": "1", onclick: () => run(false) }, t("Stop all"))),
    hardOther.length ? h("p", { class: "muted small" }, t("Hard stop: {printers} switch off motors and heaters at once, without parking, and need a firmware restart afterwards. The others are cancelled.",
      { printers: hardOther.map((s) => s.name).join(", ") })) : null,
    hardMarlin.length ? h("p", { class: "muted small" }, t("Marlin over USB: {printers} also get the emergency stop (M112), but only written – the halt is unconfirmed. Afterwards switch the printer off and on again and Connect; if it is still moving or heating, switch it off at the power switch.",
      { printers: hardMarlin.map((s) => s.name).join(", ") })) : null);
  d.showModal();
}
$("#estop").addEventListener("click", openEmergency);

/* ---------- Printer lock ----------
   While somebody works on a printer it can be locked: AMPI then does not heat, move or start it – no button, no AI,
   no MCP client, no print queue (policy.py). Pause, cancel, heaters off and the emergency stop keep working. */
function lockedText(s) {
  const text = t("Locked: AMPI does not heat, move or start this printer.");
  return s.locked && s.locked.reason ? `${text} (${s.locked.reason})` : text;
}
function buildLock(s) {
  const ro = S.access === "read" || s.can_control === false;
  const send = async (locked, reason = "") => {
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/lock`, { method: "POST", body: { locked, reason } });
      toast(locked ? t("{name} is locked.", { name: s.name }) : t("{name} is unlocked.", { name: s.name }));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  if (s.locked) {
    const unlock = async () => {
      if (await confirmBox(t("{name}: unlock? AMPI may then heat, move and start it again.", { name: s.name }), t("Unlock"))) send(false);
    };
    return h("div", { class: "card lock-card", "data-locked": "1" },
      h("div", { class: "card-head" }, h("h3", {}, t("Lock")), h("span", { class: "chip off" }, t("Locked"))),
      h("div", { class: "notice locked" }, lockedText(s)),
      h("p", { class: "muted" }, s.locked.since ? `${t("Since {time}.", { time: fmtDate(s.locked.since) })} ` : "",
        t("Pause, cancel, heaters off and the emergency stop keep working.")),
      h("div", { class: "row" }, h("button", { class: "primary", type: "button", disabled: ro, onclick: unlock }, t("Unlock"))));
  }
  const reason = h("input", { type: "text", maxlength: "200", disabled: ro, "aria-label": t("Reason for the lock (optional)"),
    placeholder: t("Reason (optional), e.g. changing the nozzle") });
  return h("div", { class: "card lock-card", "data-locked": "" },
    h("h3", {}, t("Lock")),
    h("p", { class: "muted" }, t("While you work on the printer: AMPI then does not heat, move or start it – no button, no AI, no MCP client and no print queue. Pause, cancel, heaters off and the emergency stop keep working.")),
    h("div", { class: "row" }, reason,
      h("button", { class: "plain", type: "button", disabled: ro, onclick: () => send(true, reason.value) }, t("Lock printer"))));
}

/* ---------- Control ---------- */
function currentControlId() {
  // Keep the saved choice while the printers are still arriving one by one
  const ids = Object.keys(S.states);
  return ids.includes(S.controlId) ? S.controlId : ids[0] || "";
}
$("#control-printer").addEventListener("change", (e) => {
  S.controlId = e.target.value;
  localStorage.setItem("ampi-control", S.controlId);
  renderControl();
});

// Like can_heat() on the server: false only when the printer reports heaters and AMPI can set none of them
// (OctoPrint, PrusaLink, Marlin over USB stage 1). A printer that has not reported any yet keeps the buttons.
function canHeat(s) {
  return !s.heaters.length || s.heaters.some((x) => x.settable);
}

function renderControl() {
  const id = currentControlId();
  $("#control-printer").replaceChildren(...Object.values(S.states).map((s) => h("option", { value: s.id, selected: s.id === id }, s.name)));
  const box = $("#control");
  const s = S.states[id];
  if (!s) {
    box.replaceChildren(h("p", { class: "muted" }, t("No printer available.")));
    return;
  }
  // quiet: no toast on success (jogging, light) – errors are always shown
  const thermalAlert = (action) => {
    if (action !== "start_print" && action !== "resume") return null;
    const live = S.states[id] || s;
    return (live.alerts || []).find((a) => a.key === "thermal_warning") || null;
  };
  const act = (action, params = {}, ask = "", quiet = false) => async () => {
    const thermal = thermalAlert(action);
    const question = thermal && ask ? `${thermal.text} ${ask}` : ask;
    if (question && !(await confirmBox(question))) return;
    if (action === "start_print" && !params.force) toast(t("Checking the file before printing …"));
    const send = async (p, extra = {}) => {
      try {
        const r = await api(`/api/printers/${encodeURIComponent(id)}/action`, {
          method: "POST", body: { action, params: p, ...extra } });
        if (!quiet) toast(r.message);
        return true;
      } catch (e) {
        if (e.code === "thermal_warning" && !extra.accept_thermal_risk) {
          if (await confirmBox(`${e.message} ${t("Accept the thermal risk and continue?")}`, t("Accept and continue")))
            return send(p, { ...extra, accept_thermal_risk: true });
        } else if (action === "start_print" && e.code === "unchecked" && !p.force) {
          // Distinct dialog: AMPI could not read the file from the card, so no G-code check ran
          if (await confirmBox(t("AMPI could not check this file. Print it anyway?"), t("Print anyway")))
            return send({ ...p, force: true }, extra);
        } else if (action === "start_print" && e.code === "gcode_check" && !p.force) {
          if (await confirmBox(`${e.message} ${t("Print anyway, without the check?")}`, t("Print anyway")))
            return send({ ...p, force: true }, extra);
        }
        toast(e.message, "warn");
        return false;
      }
    };
    return send(params, thermal && !params.force ? { accept_thermal_risk: true } : {});
  };
  const job = h("div", { class: "card" }, h("h3", {}, t("Print job")), h("div", { class: "facts", id: "ctl-status" }),
    h("div", { class: "row" },
      s.kind === "marlin" && !s.online ? h("button", { class: "plain", id: "ctl-connect",
        onclick: act("reconnect", {}, t("Opening the port may reset the printer and end a running print. Connect?")) }, t("Connect")) : null,
      s.kind === "marlin" && s.online ? h("button", { class: "plain", id: "ctl-disconnect",
        onclick: act("disconnect", {}, t("{name}: close the USB port? A running print keeps going on the printer, but AMPI can no longer pause or stop it.", { name: s.name })) }, t("Disconnect")) : null,
      s.kind === "marlin" && s.can_emergency_stop ? h("button", { class: "danger", id: "ctl-emergency",
        onclick: act("emergency_stop", {}, t("{name}: emergency stop (M112) now? It is only written; the halt is unconfirmed. Afterwards switch the printer off and on again and Connect, and switch it off at the power switch if it is still moving or heating.", { name: s.name })) }, t("Emergency stop")) : null,
      h("button", { class: "plain", id: "ctl-pause", onclick: act("pause") }, t("Pause")),
      h("button", { class: "plain", id: "ctl-resume", onclick: act("resume", {}, t("{name}: resume the print?", { name: s.name })) }, t("Resume")),
      h("button", { class: "danger", id: "ctl-cancel", onclick: act("cancel", {}, t("{name}: cancel the print? This cannot be undone.", { name: s.name })) }, t("Cancel print")),
      canHeat(s) ? h("button", { class: "ghost", onclick: act("heaters_off", {}, t("{name}: turn off all heaters?", { name: s.name })) }, t("Heaters off")) : null,
      s.can_emergency_stop && s.kind !== "marlin" ? h("button", { class: "plain", id: "ctl-restart", hidden: s.status !== "error",
        onclick: act("firmware_restart", {}, t("{name}: restart the firmware? Do it only when the cause of the stop is cleared.", { name: s.name })) },
        t("Restart firmware")) : null));

  // Bambu: the sliced 3MF files of the main folder and the cache. A print needs the AMS slots (on the U1 the heads), so
  // "Print …" opens the G-code check of the file, where they are chosen; files of the storage (f.path) can be
  // downloaded.
  const bambu = s.kind === "bambu";
  const u1 = s.kind === "moonraker" && s.model === "u1";   // starts a stored file with a head assignment
  const list = h("div", { class: "files", id: "files" },
    h("p", { class: "muted" }, s.can_list_files ? t("“Load” fetches the file list from the printer.") : (s.control_note || t("Not available for this printer."))));
  const loadFiles = async () => {
    list.replaceChildren(h("p", { class: "muted" }, t("Loading …")));
    try {
      const files = await api(`/api/printers/${encodeURIComponent(id)}/files`);
      list.replaceChildren(...(files.length ? files.map((f) => h("div", { class: "file-row" },
        s.can_thumbnail ? h("img", { class: "file-thumb", "data-file": f.name, hidden: true, alt: "" }) : null,
        h("span", {}, f.path ? f.name.split("/").pop() : f.name, h("br"),
          h("small", { class: "muted" }, [f.folder, f.modified ? fmtDate(f.modified) : "", f.size ? fmtSize(f.size) : ""].filter(Boolean).join(" · "))),
        h("div", { class: "row" },
          s.kind === "flashforge" ? null : h("button", { class: "ghost", "data-keep": "1", onclick: () => checkRemote(id, f.name) }, t("Check")),
          f.path && S.access !== "read" ? h("button", { class: "ghost", "data-keep": "1", onclick: () => downloadStored(id, f.path) }, t("Download")) : null,
          f.startable === false || f.valid === false ? h("span", { class: "chip off" }, t("Not startable"))
          : !(bambu || u1) ? h("button", { class: "plain", onclick: act("start_print", { file: f.name }, t("{name}: print “{file}” now?", { name: s.name, file: f.name })) }, t("Print"))
            : s.can_upload ? h("button", { class: "plain", onclick: () => checkRemote(id, f.name) }, t("Print …")) : null)))
        : [h("p", { class: "muted" }, t("No files found."))]));
      // The Creator 5's LAN interface only lists the most recent files (10 seen) and has no other file listing
      if (s.kind === "flashforge") list.append(h("p", { class: "muted" }, t("The printer only reports its most recently used files over the network; start older ones on the printer.")));
      if (bambu && files.length && s.can_upload) list.append(h("p", { class: "muted" }, t("“Print …” checks the file first; below the check you choose the AMS slots and start the print.")));
      if (s.can_control === false || S.access === "read") list.querySelectorAll("button:not([data-keep])").forEach((b) => (b.disabled = true));
      fileThumbs(id, list);
    } catch (e) {
      list.replaceChildren(h("p", { class: "muted" }, e.message));
    }
  };
  const files = h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, t("Print files")),
      h("button", { class: "plain", "data-keep": "1", onclick: loadFiles, disabled: !s.can_list_files }, t("Load"))), list);

  const det = Object.entries(s.detection || {});
  const detect = det.length ? h("div", { class: "card" }, h("h3", {}, t("Printer's failure detection")),
    h("div", { class: "chips" }, det.map(([k, v]) => h("span", { class: `chip ${v ? "on" : "off"}` }, `${k}: ${v ? t("on") : t("off")}`))),
    h("p", { class: "muted" }, s.kind === "bambu"
      ? t("Set on the printer or in Bambu Studio. AMPI announces alerts and saves a camera image.")
      : t("Set on the printer's touchscreen. AMPI announces alerts and saves a camera image."))) : null;

  const downloadReport = async () => {
    try {
      const res = await api(`/api/printers/${encodeURIComponent(id)}/report`, { raw: true });
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "ampi-report.json";
      const a = h("a", { href: URL.createObjectURL(await res.blob()), download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
      toast(t("Report saved as {file}. Please look into it before you share it.", { file: name }));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const report = ["moonraker", "bambu", "flashforge", "reprap", "demo"].includes(s.kind) ? h("div", { class: "card" },
    h("h3", {}, t("Compatibility report")),
    h("p", { class: "muted" }, t("Is something missing or wrong for this printer? Download an anonymised report – without addresses, serial numbers, codes or file names – and attach it to a printer report on GitHub.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", "data-keep": "1", onclick: downloadReport }, t("Download report")),
      h("a", { class: "button ghost", href: REPORT_URL, target: "_blank", rel: "noopener" }, t("Open a printer report")))) : null;

  // The camera stays in view beside (on a phone: above) the controls, so the printer is never out of sight
  const cam = s.camera && s.online ? h("aside", { class: "control-cam" }, cameraFor(id, "ctl"), lightBar(s), cameraCheckBox(s)) : null;
  // replaceChildren() would insert null as the text "null", so filter first
  box.replaceChildren(h("div", { class: "control-layout" + (cam ? " with-cam" : "") }, cam, h("div", { class: "control-main" }, ...[
    S.access === "read" ? h("div", { class: "notice control-note" }, t("Signed in with the monitoring token: you can watch, but not control."))
      : s.can_control === false ? h("div", { class: "notice control-note" }, s.control_note) : null,
    s.online && !s.camera && s.camera_note ? h("div", { class: "notice" }, s.camera_note) : null,
    s.kind === "marlin" && !s.online ? cardNotice(s) : null,
    buildPrompt(),
    job,
    buildLock(s),
    s.can_upload || (S.queue.entries || []).some((e) => e.printer_id === s.id) ? buildQueue(s) : null,
    buildObjects(),
    canHeat(s) ? buildPreheat(s, act) : null,
    buildPanel(s, act),
    h("div", { class: "grid2" }, files, detect, report),
  ].filter(Boolean))));
  if (s.can_control === false || S.access === "read") {
    // Monitor only: lock all controls; loading and checking files stays possible
    // The camera panel is exempt: showing the reference (a GET read tokens may use) and running the
    // snapshot-only placement check are not printer control. paintCameraCheck disables the check
    // button itself for read access or while a check runs.
    box.querySelectorAll("button:not([data-keep]), input").forEach((el) => { if (!el.closest(".camera-check")) el.disabled = true; });
  }
  updateControl(s);
}

/* ---------- Print queue ----------
   One queue per printer (series of the same part, jobs handed in over the API). After every print the printer waits
   until somebody confirms the plate is clear; that confirmation starts the next copy. An entry that stops holds the
   queue until it is tried again or removed. */
const QUEUE_READY = ["standby", "complete", "cancelled"];
const queueStatus = (status) => ({ waiting: t("waiting"), printing: t("printing"), failed: t("stopped"), done: t("done") }[status] || status);

async function loadQueue() {
  try {
    S.queue = await api("/api/queue");
  } catch {
    // monitoring only or offline: the queue stays empty on this page
  }
  renderQueue();
}

function plateClear(s) {
  return async () => {
    if (!(await confirmBox(t("{name}: is the build plate clear? The next print of the queue may start right away.", { name: s.name }), t("Plate clear")))) return;
    try {
      const r = await api(`/api/printers/${encodeURIComponent(s.id)}/plate-clear`, { method: "POST" });
      toast(r.message);
    } catch (e) {
      toast(e.message, "warn");
    }
  };
}

// Line on the overview card: how many are queued, and the plate button when it is the plate's turn
function queueLine(s) {
  if (!s.queued) return null;
  const ctl = s.can_control !== false && S.access !== "read";
  const ask = !s.plate_clear && s.online && QUEUE_READY.includes(s.status);
  return h("div", { class: "queue-line" }, h("span", {}, t("Queue: {n} open", { n: s.queued })),
    ask ? h("button", { type: "button", class: "plain", disabled: !ctl || !!s.locked, onclick: plateClear(s) }, t("Plate clear"))
      : s.plate_clear ? h("span", { class: "chip on" }, t("Plate clear")) : null);
}

function buildQueue(s) {
  return h("div", { class: "card queue", id: "ctl-queue", "data-printer": s.id });
}

function renderQueue() {
  const box = $("#ctl-queue");
  const s = box && S.states[box.dataset.printer];
  if (!s) return;
  const entries = (S.queue.entries || []).filter((e) => e.printer_id === s.id);
  const open = entries.filter((e) => e.status in { waiting: 1, printing: 1, failed: 1 });
  const done = entries.filter((e) => e.status === "done").slice(0, 10);
  const ctl = s.can_control !== false && S.access !== "read";
  const ready = s.online && QUEUE_READY.includes(s.status);
  const call = (path, method = "POST") => async () => {
    try {
      await api(path, { method });
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const row = (e) => {
    const waiting = e.status === "waiting" || e.status === "failed";
    return h("div", { class: `queue-row q-${e.status}` },
      h("div", { class: "q-main" },
        h("b", {}, e.file), e.reference ? h("span", { class: "muted" }, ` · ${e.reference}`) : null,
        h("div", { class: "muted" }, t("{done} of {copies} printed", { done: e.done, copies: e.copies }), " · ",
          h("span", { class: `chip q-${e.status}` }, queueStatus(e.status))),
        e.status === "failed" && e.note ? h("div", { class: "notice bad" }, e.note) : null),
      h("div", { class: "row q-actions" },
        ctl && waiting ? h("button", { type: "button", class: "ghost", title: t("Move up"), "aria-label": t("Move up"), onclick: call(`/api/queue/${e.id}/move?step=-1`) }, "↑") : null,
        ctl && waiting ? h("button", { type: "button", class: "ghost", title: t("Move down"), "aria-label": t("Move down"), onclick: call(`/api/queue/${e.id}/move?step=1`) }, "↓") : null,
        ctl && e.status === "failed" ? h("button", { type: "button", class: "plain", onclick: call(`/api/queue/${e.id}/retry`) }, t("Try again")) : null,
        ctl && e.status !== "printing" ? h("button", { type: "button", class: "ghost", title: t("Remove"), "aria-label": t("Remove"),
          onclick: async () => {
            if (await confirmBox(t("Remove “{file}” from the queue?", { file: e.file }), t("Remove"))) call(`/api/queue/${e.id}`, "DELETE")();
          } }, "✕") : null));
  };
  // replaceChildren() would insert null as the text "null", so filter first
  box.replaceChildren(...[
    h("div", { class: "card-head" }, h("h3", {}, t("Print queue")),
      h("span", { class: `chip ${s.plate_clear ? "on" : "off"}` }, s.plate_clear ? t("Plate clear") : t("Plate not confirmed clear"))),
    open.length ? h("div", { class: "queue-list" }, open.map(row))
      : h("p", { class: "muted" }, t("Nothing queued. Add a file under G-code check with “Add to queue”.")),
    h("div", { class: "row" },
      h("button", { type: "button", class: "primary", disabled: !ctl || !ready || s.plate_clear || !!s.locked,  // starts a print
        onclick: plateClear(s) }, t("Plate clear")),
      h("small", { class: "muted" }, s.plate_clear ? t("The next queued print starts as soon as the printer is ready.")
        : t("After every print: clear the plate, then press “Plate clear” – that starts the next copy."))),
    done.length ? h("details", { class: "queue-done" }, h("summary", {}, t("Finished ({n})", { n: done.length })),
      h("div", { class: "queue-list" }, done.map(row))) : null,
  ].filter(Boolean));
}

// Previews in the file list, one after the other: the printer's small computer is busy printing meanwhile
async function fileThumbs(id, box) {
  for (const img of box.querySelectorAll("img[data-file]")) {
    if (!img.isConnected) return;                  // the list was loaded again meanwhile
    try {
      const res = await api(`/api/printers/${encodeURIComponent(id)}/thumbnail?file=${encodeURIComponent(img.dataset.file)}`, { raw: true });
      img.src = URL.createObjectURL(await res.blob());
      img.hidden = false;
    } catch {
      // no preview for this file: the row stays as it is
    }
  }
}

function updateControl(s) {
  const st = $("#ctl-status");
  if (!st) return;
  const lockCard = $("#control .lock-card");
  if (lockCard && lockCard.dataset.locked !== (s.locked ? "1" : "")) return renderControl();   // locked or unlocked
  const active = ACTIVE.includes(s.status);
  // replaceChildren() would insert null as the text "null", so filter first
  st.replaceChildren(...[
    h("span", {}, t("Status"), " ", h("b", {}, s.status_label)),
    s.filename && (active || s.status === "complete") ? h("span", {}, h("b", {}, shortFile(s.filename))) : null,
    active && s.progress !== null ? h("span", {}, h("b", {}, `${Math.round(s.progress * 100)} %`)) : null,
    active && s.remaining_s !== null ? h("span", {}, t("left"), " ", h("b", {}, fmtDur(s.remaining_s))) : null,
  ].filter(Boolean));
  const ctl = s.can_control !== false && S.access !== "read";
  $("#ctl-pause").disabled = !ctl || s.status !== "printing";
  $("#ctl-resume").disabled = !ctl || s.status !== "paused" || !!s.locked;
  $("#ctl-cancel").disabled = !ctl || !active;
  const restart = $("#ctl-restart");
  if (restart) restart.hidden = s.status !== "error";
  const light = $("#control .control-cam .light-bar"), fresh = lightBar(s);   // the switch follows the printer
  if (light && fresh) light.replaceWith(fresh);
  updatePrompt(s);
  updateObjects(s);
  updatePreheat(s);
  updatePanel(s);
  renderQueue();
}

/* ---------- A question the printer waits on (ADR 0005) ----------
   RepRapFirmware's M291 message boxes: a macro waiting on one stops until it is answered. The card is drawn anew only
   when the question changes, so a number or text being typed is not wiped by the next update. */
const PROMPT = { sig: "" };
function buildPrompt() {
  PROMPT.sig = "";
  return h("div", { class: "card prompt-card", id: "ctl-prompt", hidden: true });
}
function updatePrompt(s) {
  const card = $("#ctl-prompt");
  if (!card) return;
  const p = s.prompt;
  const sig = p ? JSON.stringify(p) : "";
  if (sig === PROMPT.sig) return;
  PROMPT.sig = sig;
  card.hidden = !p;
  if (!p) return card.replaceChildren();
  const ctl = s.can_control !== false && S.access !== "read";
  const answer = (value) => () => PANEL.act && PANEL.act("answer_prompt", { id: p.id, answer: value })();
  const button = (label, value, cls = "plain") => h("button", { class: cls, type: "button", disabled: !ctl, onclick: answer(value) }, label);
  const parts = [];
  if (p.kind === "choice") {
    (p.choices || []).forEach((c, i) => parts.push(button(c, i, i === p.default ? "plain" : "ghost")));
  } else if (["int", "float", "text"].includes(p.kind)) {
    const text = p.kind === "text";
    const input = h("input", text ? { type: "text", maxlength: p.max ?? 200, value: p.default ?? "", "aria-label": p.title || t("Answer") }
      : { type: "number", step: p.kind === "int" ? "1" : "any", min: p.min ?? null, max: p.max ?? null, value: p.default ?? "", "aria-label": p.title || t("Answer") });
    parts.push(input, h("button", { class: "plain", type: "button", disabled: !ctl,
      onclick: () => PANEL.act && PANEL.act("answer_prompt", { id: p.id, answer: text ? input.value : Number(input.value) })() }, t("OK")));
  } else {
    parts.push(button(p.kind === "info" ? t("Close") : t("OK"), "ok"));
  }
  if (p.kind === "ok_cancel" || p.cancel) parts.push(button(t("Cancel"), "cancel", "ghost"));
  fill(card,
    h("div", { class: "card-head" }, h("h3", {}, p.title || t("The printer asks")), h("span", { class: "chip warn" }, t("waiting for an answer"))),
    p.message ? h("p", { class: "prompt-text" }, p.message) : null,
    h("div", { class: "row" }, parts));
}

/* ---------- Object skipping ----------
   The labelled objects of the running print on a top view of the bed. Printer coordinates have y pointing to the
   back, so the drawing turns y round and the front is at the bottom. Objects are picked by tapping them or their
   row; the server checks every skip against the print running now (job and file), so a choice made during one
   print can never reach the next. A skip shows as "being skipped" until the printer reports it skipped. */
const SKIP = { key: "", picked: new Set(), sending: new Map(), whole: true, sig: "" };
const SKIP_WAIT_MS = 20000;      // no confirmation from the printer by then: show the object as active again

function buildObjects() {
  SKIP.sig = "";        // a new, empty card: the next update has to draw it even if nothing changed
  return h("div", { class: "card objects", id: "ctl-objects", hidden: true },
    h("div", { class: "card-head" }, h("h3", {}, t("Objects of this print")), h("span", { class: "muted", id: "obj-count" })),
    h("div", { id: "obj-body" }));
}

function updateObjects(s) {
  const card = $("#ctl-objects");
  if (!card) return;
  card.hidden = !ACTIVE.includes(s.status);
  if (card.hidden) return;
  const key = `${s.id}|${s.job}|${s.filename}`;
  if (key !== SKIP.key) Object.assign(SKIP, { key, picked: new Set(), sending: new Map(), sig: "" });
  drawObjects(s);
}

function objectState(o) {
  if (o.skipped) return "skipped";
  if (SKIP.sending.has(o.id)) return "pending";
  if (SKIP.picked.has(o.id)) return "picked";
  return o.current ? "current" : "active";
}
function objectStateText(state) {
  return { skipped: t("skipped"), pending: t("being skipped …"), picked: t("selected"),
    current: t("printing now"), active: t("waiting") }[state];
}

function drawObjects(s) {
  const objs = s.objects || [];
  const now = Date.now();
  for (const [id, since] of SKIP.sending) {
    if (now - since > SKIP_WAIT_MS || objs.find((o) => o.id === id)?.skipped) SKIP.sending.delete(id);
  }
  for (const id of SKIP.picked) if (!objs.some((o) => o.id === id && !o.skipped)) SKIP.picked.delete(id);
  const canSkip = s.skip_supported && s.can_control !== false && S.access !== "read";
  const sig = JSON.stringify([objs.map((o) => [o.id, o.skipped, o.current]), canSkip, s.skip_note,
    [...SKIP.picked], [...SKIP.sending.keys()], SKIP.whole]);
  if (sig === SKIP.sig) return;
  SKIP.sig = sig;
  const skipped = objs.filter((o) => o.skipped).length;
  $("#obj-count").textContent = objs.length ? t("{count} objects · {skipped} skipped", { count: objs.length, skipped }) : "";
  const note = !s.skip_supported && s.skip_note ? h("div", { class: "notice" }, s.skip_note) : null;
  if (!objs.length) {
    $("#obj-body").replaceChildren(note || h("p", { class: "muted" },
      t("This print has no labelled objects. Turn on “Label objects” in the slicer to be able to skip single objects.")));
    return;
  }
  const toggle = (o) => {
    if (!canSkip || o.skipped || SKIP.sending.has(o.id)) return;
    if (SKIP.picked.has(o.id)) SKIP.picked.delete(o.id);
    else SKIP.picked.add(o.id);
    drawObjects(S.states[s.id] || s);
  };
  const list = h("ol", { class: "obj-list" }, objs.map((o, i) => {
    const state = objectState(o);
    const pickable = canSkip && state !== "skipped" && state !== "pending";
    return h("li", { class: `obj-row ${state}` },
      h("label", {},
        pickable ? h("input", { type: "checkbox", checked: SKIP.picked.has(o.id), onchange: () => toggle(o) }) : h("span", { class: "obj-box" }),
        h("span", { class: "obj-num" }, String(i + 1)), h("span", { class: "obj-name" }, o.name)),
      h("small", {}, objectStateText(state)));
  }));
  const n = SKIP.picked.size;
  const actions = h("div", { class: "row" },
    canSkip ? h("button", { class: "danger", type: "button", disabled: !n, onclick: () => skipPicked(s.id) },
      n ? t("Skip {count} selected", { count: n }) : t("Skip selected")) : null,
    canSkip && n ? h("button", { class: "ghost", type: "button", onclick: () => { SKIP.picked.clear(); drawObjects(S.states[s.id] || s); } }, t("Clear selection")) : null,
    h("button", { class: "ghost", type: "button", onclick: () => { SKIP.whole = !SKIP.whole; drawObjects(S.states[s.id] || s); } },
      SKIP.whole ? t("Zoom to the objects") : t("Whole bed")));
  $("#obj-body").replaceChildren(...[note, h("div", { class: "obj-layout" }, bedMap(s, objs, canSkip, toggle), list), actions].filter(Boolean));
}

// Top view: bed, a 50 mm grid, the objects (outline, or a dot at the centre), their numbers, front and axes
function bedMap(s, objs, canSkip, toggle) {
  const points = objs.flatMap((o) => o.polygon || (o.center ? [o.center] : []));
  const bounds = (pts) => [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])),
    Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))];
  const vol = s.build_volume || [];
  const bed = s.bed || (vol.length >= 2 ? [0, 0, vol[0], vol[1]] : points.length ? bounds(points) : [0, 0, 200, 200]);
  let [x0, y0, x1, y1] = bed;
  if (!SKIP.whole && points.length) {
    const [ox0, oy0, ox1, oy1] = bounds(points);
    const margin = Math.max(10, 0.12 * Math.max(ox1 - ox0, oy1 - oy0));
    [x0, y0, x1, y1] = [ox0 - margin, oy0 - margin, ox1 + margin, oy1 + margin];
  }
  const w = x1 - x0, d = y1 - y0, size = Math.max(w, d), pad = size * 0.07, fs = size / 26;
  const X = (x) => x - x0, Y = (y) => y1 - y;              // printer → drawing (y turned round)
  const svg = sv("svg", { viewBox: `${-pad} ${-pad} ${w + 2 * pad} ${d + 2 * pad}`, class: "bed-map", role: "group",
    "aria-label": t("Top view of the bed with the objects of this print") });
  svg.append(sv("defs", {}, sv("pattern", { id: "obj-hatch", width: size / 60, height: size / 60, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
    sv("line", { x1: 0, y1: 0, x2: 0, y2: size / 60, class: "hatch" }))));
  svg.append(sv("rect", { x: X(bed[0]), y: Y(bed[3]), width: bed[2] - bed[0], height: bed[3] - bed[1], class: "bed" }));
  for (let gx = Math.ceil(bed[0] / 50) * 50; gx < bed[2]; gx += 50) {
    if (gx > bed[0]) svg.append(sv("line", { x1: X(gx), y1: Y(bed[1]), x2: X(gx), y2: Y(bed[3]), class: "grid" }));
  }
  for (let gy = Math.ceil(bed[1] / 50) * 50; gy < bed[3]; gy += 50) {
    if (gy > bed[1]) svg.append(sv("line", { x1: X(bed[0]), y1: Y(gy), x2: X(bed[2]), y2: Y(gy), class: "grid" }));
  }
  objs.forEach((o, i) => {
    const state = objectState(o);
    const pickable = canSkip && state !== "skipped" && state !== "pending";
    const attrs = { class: `obj ${state}`, role: pickable ? "button" : null, tabindex: pickable ? "0" : null,
      "aria-pressed": pickable ? String(SKIP.picked.has(o.id)) : null, "aria-label": `${i + 1} ${o.name}: ${objectStateText(state)}` };
    const shape = o.polygon
      ? sv("polygon", { ...attrs, points: o.polygon.map(([x, y]) => `${X(x)},${Y(y)}`).join(" ") })
      : o.center ? sv("circle", { ...attrs, cx: X(o.center[0]), cy: Y(o.center[1]), r: size / 70 }) : null;
    if (!shape) return;                     // neither outline nor centre: only in the list
    shape.append(sv("title", {}, `${i + 1} ${o.name}`));
    shape.addEventListener("click", () => toggle(o));
    shape.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(o); }
    });
    svg.append(shape);
    const [cx, cy] = o.center || o.polygon[0];
    svg.append(sv("text", { x: X(cx), y: Y(cy), class: "num", "font-size": fs }, String(i + 1)));
  });
  svg.append(sv("text", { x: w / 2, y: d + pad * 0.72, class: "front", "font-size": fs * 0.85 }, t("Front")));
  if (SKIP.whole) {      // axes from the bed's origin corner
    const len = size / 9, ox = X(bed[0]), oy = Y(bed[1]);
    svg.append(sv("path", { d: `M${ox} ${oy}h${len}M${ox} ${oy}v${-len}`, class: "axes" }),
      sv("text", { x: ox + len + fs * 0.6, y: oy, class: "axis-label", "font-size": fs * 0.8 }, "X"),
      sv("text", { x: ox, y: oy - len - fs * 0.6, class: "axis-label", "font-size": fs * 0.8 }, "Y"));
  }
  return svg;
}

async function skipPicked(pid) {
  const s = S.states[pid];
  const objs = (s?.objects || []).filter((o) => SKIP.picked.has(o.id) && !o.skipped);
  if (!objs.length) return;
  const names = objs.map((o) => o.name).join(", ");
  if (!(await confirmBox(t("{name}: skip {objects}? They will not be printed for the rest of this print. This cannot be undone.",
    { name: s.name, objects: names }), t("Skip")))) return;
  for (const o of objs) {
    SKIP.picked.delete(o.id);
    SKIP.sending.set(o.id, Date.now());
  }
  drawObjects(S.states[pid] || s);
  try {
    const r = await api(`/api/printers/${encodeURIComponent(pid)}/action`, { method: "POST",
      body: { action: "skip_objects", params: { objects: objs.map((o) => o.id), job: s.job, file: s.filename } } });
    toast(r.message);
  } catch (e) {
    for (const o of objs) SKIP.sending.delete(o.id);
    toast(e.message, "warn");
  }
  drawObjects(S.states[pid] || s);
}

/* ---------- Preheating ----------
   Profiles come from Settings → Materials. The server works out the plan (head, temperatures, heat soak)
   and the card shows it before anything heats, so the button never promises something else. */
function preheatText(p) {
  if (p.phase === "soak") {
    const minutes = Math.max(0, Math.ceil((p.until * 1000 - Date.now()) / 60000));
    return t("Heat soak for {material}: {minutes} min left", { material: p.material, minutes });
  }
  if (p.phase === "ready") return t("Preheated for {material} – heaters off at {time} unless a print starts", { material: p.material, time: fmtClock(p.until * 1000) });
  return t("Preheating for {material} …", { material: p.material });
}
async function loadMaterials() {
  try {
    S.materials = (await api("/api/materials")).profiles;
    if (S.tab === "control") renderControl();
  } catch { /* the card then offers the loaded filament only */ }
}
function buildPreheat(s, act) {
  if (!S.materials) {
    S.materials = [];
    loadMaterials();
  }
  const ctl = s.can_control !== false && S.access !== "read";
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle" && x.settable !== false);
  const material = h("select", { "aria-label": t("Material") }, h("option", { value: "" }, t("Loaded filament")),
    S.materials.map((p) => h("option", { value: p.name }, p.name)));
  const head = nozzles.length > 1 ? h("select", { "aria-label": t("Print head") },
    nozzles.map((x) => h("option", { value: x.id, selected: x.label === s.active_tool }, x.label))) : null;
  const soak = h("input", { type: "checkbox", checked: true });
  const soakText = h("span", {}, t("Heat soak"));
  const soakBox = h("label", { class: "check", hidden: true }, soak, soakText);
  const plan = h("p", { class: "muted", id: "ctl-preheat-plan" }, "…");
  const start = h("button", { class: "plain", type: "button", disabled: true }, t("Preheat"));
  const params = () => ({ material: material.value, head: head ? head.value : "", soak: soak.checked });
  let current = null;
  const preview = async () => {
    current = null;
    start.disabled = true;
    try {
      const result = await api(`/api/printers/${encodeURIComponent(s.id)}/preheat-plan`, { method: "POST", body: params() });
      if (result.available === false) {   // busy printer: expected, no error – the server owns the idle rule
        plan.textContent = result.reason || "";
        soakBox.hidden = true;
        return;
      }
      current = result;
      plan.textContent = current.description;
      soakBox.hidden = !current.soak_available_min;
      soakText.textContent = t("Heat soak ({minutes} min)", { minutes: current.soak_available_min });
      start.disabled = !ctl || !!s.locked;       // the card is drawn again when the lock changes
    } catch (e) {
      plan.textContent = e.message;      // e.g. "which material?" or "only while idle"
    }
  };
  plan._refresh = preview;
  [material, head, soak].forEach((el) => el && el.addEventListener("change", preview));
  start.addEventListener("click", () => current && act("preheat", params(), current.description)());
  preview();
  const stop = h("button", { class: "ghost", type: "button", id: "ctl-preheat-stop", hidden: true, disabled: !ctl,
    onclick: act("heaters_off", {}, t("{name}: end preheating and turn off all heaters?", { name: s.name })) }, t("End preheating"));
  return h("div", { class: "card" }, h("h3", {}, t("Preheat")),
    h("div", { class: "row" }, material, head, soakBox, start),
    plan,
    h("div", { class: "row" }, h("span", { class: "muted", id: "ctl-preheat-state" }), stop));
}
function updatePreheat(s) {
  const state = $("#ctl-preheat-state");
  if (!state) return;
  state.textContent = s.preheat ? preheatText(s.preheat) : "";
  $("#ctl-preheat-stop").hidden = !s.preheat;
  const plan = $("#ctl-preheat-plan");
  if (plan.dataset.status !== s.status) {        // e.g. a print ended: preheating is possible again
    const first = plan.dataset.status === undefined;
    plan.dataset.status = s.status;
    if (!first) plan._refresh?.();
  }
}

/* ---------- Filament library ----------
   Spools with their remaining amount. A spool knows its size (net filament) and the empty spool (tare), so the
   remainder can come from a scale: gross weight minus tare. After a print AMPI takes off what the G-code used. */
const fmtGrams = (g) => (g >= 1000 ? `${(g / 1000).toLocaleString(locale(), { maximumFractionDigits: 2 })} kg` : `${Math.round(g)} g`);
const slotOptions = () => Object.values(S.states).flatMap((s) => s.filaments.map((f) => [`${s.id}|${f.slot}`, `${s.name} · ${f.label}${f.material ? ` (${f.material})` : ""}`]));
const slotName = (sp) => {
  const s = S.states[sp.printer_id];
  const f = s && s.filaments.find((x) => String(x.slot) === String(sp.slot));
  return s ? `${s.name} · ${f ? f.label : sp.slot}` : "";
};
const LOW_SHARE = 0.15;             // below this share of its size a spool counts as almost empty
const spoolShare = (sp) => Math.max(0, Math.min(1, sp.net_weight ? (sp.remaining || 0) / sp.net_weight : 0));
const materialOf = (sp) => (sp.material || "").trim().toUpperCase() || "?";
const materialLabel = (m) => (m === "?" ? t("unknown") : m);
function spoolBar(remaining, net) {
  const share = Math.max(0, Math.min(1, net ? remaining / net : 0));
  return h("span", { class: `spool-bar${share < LOW_SHARE ? " low" : ""}`, role: "img", "aria-label": t("{left} of {size} left", { left: fmtGrams(remaining), size: fmtGrams(net) }) },
    h("span", { style: `width:${Math.round(share * 100)}%` }));
}

// Search, filter and sort of the library; kept while the tab is drawn again after a change
const SPOOL_VIEW = { q: "", material: "", place: "", low: false, sort: "printer" };
const SPOOL_SORTS = {
  printer: null,          // as the server sends them: by printer and slot, then the most recently changed
  "left-asc": (a, b) => (a.remaining || 0) - (b.remaining || 0),
  "left-desc": (a, b) => (b.remaining || 0) - (a.remaining || 0),
  name: (a, b) => a.name.localeCompare(b.name, locale()),
  material: (a, b) => materialOf(a).localeCompare(materialOf(b)) || a.name.localeCompare(b.name, locale()),
};
function spoolMatches(sp) {
  const v = SPOOL_VIEW;
  const text = [sp.name, sp.vendor, sp.material, sp.color_name, sp.notes, slotName(sp)].join(" ").toLowerCase();
  if (!v.q.toLowerCase().split(/\s+/).filter(Boolean).every((word) => text.includes(word))) return false;
  if (v.material && materialOf(sp) !== v.material) return false;
  if (v.place === "-" ? sp.printer_id : v.place && sp.printer_id !== v.place) return false;
  return !v.low || spoolShare(sp) < LOW_SHARE;
}

async function renderFilament() {
  try {
    const data = await api("/api/spools");
    S.spools = data.spools;
    S.spoolSizes = data.sizes;
    S.typicalTare = data.typical_tare || {};
  } catch (e) {
    $("#filament").replaceChildren(h("p", { class: "muted" }, e.message));
    return;
  }
  drawFilament();
}

// Draws the tab from the last loaded list; the search field only redraws the cards, so it keeps the focus
function drawFilament() {
  const box = $("#filament");
  const spools = S.spools || [];
  const ctl = S.access !== "read";
  const toolbar = h("div", { class: "toolbar" },
    h("button", { class: "primary", type: "button", disabled: !ctl, onclick: () => editSpool(null) }, t("Add spool")),
    h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: exportLibrary }, t("Export…")),
    h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: importLibrary }, t("Import…")));
  if (!spools.length) {
    box.replaceChildren(toolbar, h("p", { class: "muted" }, t("No spools yet. Add your spools here: AMPI then shows the rest under each filament and warns when a print needs more than is left.")));
    return;
  }
  const list = h("div");
  const drawList = () => {
    const shown = spools.filter(spoolMatches);
    if (SPOOL_SORTS[SPOOL_VIEW.sort]) shown.sort(SPOOL_SORTS[SPOOL_VIEW.sort]);
    list.replaceChildren(shown.length ? h("div", { class: "cards" }, shown.map((sp) => spoolCard(sp, ctl)))
      : h("p", { class: "muted" }, t("No spool matches the filter."), " ",
        h("button", { class: "ghost", type: "button", onclick: () => {
          Object.assign(SPOOL_VIEW, { q: "", material: "", place: "", low: false });
          drawFilament();
        } }, t("Reset filter"))));
  };
  box.replaceChildren(toolbar, spoolSummary(spools), spoolFilters(spools, drawList), list);
  drawList();
}

// Inventory at a glance: spools and rest per material; a chip filters the list by it
function spoolSummary(spools) {
  const groups = new Map();
  for (const sp of spools) {
    const g = groups.get(materialOf(sp)) || { count: 0, grams: 0 };
    g.count += 1;
    g.grams += sp.remaining || 0;
    groups.set(materialOf(sp), g);
  }
  const total = spools.reduce((sum, sp) => sum + (sp.remaining || 0), 0);
  const low = spools.filter((sp) => spoolShare(sp) < LOW_SHARE).length;
  const count = spools.length === 1 ? t("1 spool") : t("{count} spools", { count: spools.length });
  const chip = (pressed, text, onclick, extra = "") => h("button", { type: "button", class: `pill${extra}`, "aria-pressed": String(pressed), onclick }, text);
  return h("div", { class: "spool-summary" },
    h("span", { class: "total" }, `${count} · ${t("{grams} left in total", { grams: fmtGrams(total) })}`),
    [...groups].sort((a, b) => b[1].grams - a[1].grams).map(([m, g]) =>
      chip(SPOOL_VIEW.material === m, `${materialLabel(m)} · ${g.count}× · ${fmtGrams(g.grams)}`, () => {
        SPOOL_VIEW.material = SPOOL_VIEW.material === m ? "" : m;
        drawFilament();
      })),
    low ? chip(SPOOL_VIEW.low, t("{count} almost empty", { count: low }), () => {
      SPOOL_VIEW.low = !SPOOL_VIEW.low;
      drawFilament();
    }, " warn") : null);
}

function spoolFilters(spools, drawList) {
  const v = SPOOL_VIEW;
  const search = h("input", { type: "search", value: v.q, placeholder: t("Search spools"), "aria-label": t("Search spools") });
  search.addEventListener("input", () => { v.q = search.value; drawList(); });
  const select = (key, label, options) => {
    const el = h("select", { "aria-label": label }, options.map(([value, text]) => h("option", { value, selected: value === v[key] }, text)));
    el.addEventListener("change", () => { v[key] = el.value; drawFilament(); });
    return el;
  };
  const materials = [...new Set(spools.map(materialOf))].sort();
  const printers = [...new Set(spools.map((sp) => sp.printer_id).filter(Boolean))];
  return h("div", { class: "spool-filters" }, search,
    select("material", t("Material"), [["", t("All materials")], ...materials.map((m) => [m, materialLabel(m)])]),
    select("place", t("Place"), [["", t("All places")], ["-", t("not in a printer")], ...printers.map((id) => [id, (S.states[id] || {}).name || id])]),
    select("sort", t("Sorting"), [["printer", t("By printer")], ["left-asc", t("Least left first")], ["left-desc", t("Most left first")],
      ["name", t("By name")], ["material", t("By material")]]));
}

function spoolCard(sp, ctl) {
  return h("article", { class: "card spool-card" },
    h("div", { class: "card-head" },
      h("h3", {}, h("i", { class: "swatch", style: `background:${colorFill(sp) || "transparent"}` }), sp.name),
      h("span", { class: "muted" }, slotName(sp) || t("not in a printer"))),
    h("div", { class: "muted" }, [sp.vendor, sp.material, sp.color_name, `⌀ ${sp.diameter} mm`].filter(Boolean).join(" · ")),
    spoolBar(sp.remaining || 0, sp.net_weight),
    h("div", { class: "facts" },
      h("span", {}, t("left"), " ", h("b", {}, `≈ ${fmtGrams(sp.remaining || 0)}`)),
      h("span", {}, t("of"), " ", h("b", {}, fmtGrams(sp.net_weight))),
      sp.spool_weight !== null ? h("span", {}, t("empty spool"), " ", h("b", {}, fmtGrams(sp.spool_weight))) : null),
    sp.notes ? h("p", { class: "muted" }, sp.notes) : null,
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", disabled: !ctl, onclick: () => weighSpool(sp) }, t("Weigh the rest")),
      h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: () => editSpool(sp) }, t("Edit")),
      h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: async () => {
        if (!(await confirmBox(t("Archive “{name}”? It disappears from the list and from its printer.", { name: sp.name }), t("Archive")))) return;
        await spoolCall(`/api/spools/${sp.id}`, "DELETE");
      } }, t("Archive"))));
}

/* ---------- Filament library: export and import ----------
   A file to keep, to move the library to another AMPI or to open in a spreadsheet (spool_io.py). Printer slots and
   RFID tags only go along on request: another AMPI would put these spools into its own printers. */
function libCheck(text, checked = false, hint = "") {
  const input = h("input", { type: "checkbox", checked, id: `fld-${++fieldHelpSeq}` });
  const el = h("div", { class: "lib-option" },
    h("div", { class: "field check" }, input, h("label", { for: input.id }, h("span", {}, text))),
    hint ? h("small", { class: "hint" }, hint) : null);
  return { el, input };
}

function libChoice(options, value) {
  const name = `lib-${++fieldHelpSeq}`;
  const items = options.map(([v, text, hint]) => {
    const input = h("input", { type: "radio", name, value: v, checked: v === value, id: `fld-${++fieldHelpSeq}` });
    return { input, el: h("div", { class: "lib-option" },
      h("div", { class: "field check" }, input, h("label", { for: input.id }, h("span", {}, text))),
      hint ? h("small", { class: "hint" }, hint) : null) };
  });
  return { els: items.map((x) => x.el), inputs: items.map((x) => x.input),
    value: () => (items.find((x) => x.input.checked) || items[0]).input.value };
}

function saveBlob(blob, name) {
  const a = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}

function exportLibrary() {
  const format = libChoice([["json", t("JSON – to import again")], ["csv", t("CSV – for a spreadsheet (spools only)")]], "json");
  const archived = libCheck(t("Include archived spools"));
  const materials = libCheck(t("Include material profiles"), true);
  const moving = libCheck(t("Include printer slots and RFID tags"), false,
    t("Only for a move to the same printers: another AMPI would put these spools into its own slots."));
  format.inputs.forEach((r) => r.addEventListener("change", () => { materials.input.disabled = format.value() === "csv"; }));
  const form = h("div", {}, h("fieldset", {}, h("legend", {}, t("Format")), format.els), archived.el, materials.el, moving.el);
  spoolDialog(t("Export filament library"), form, async () => {
    const json = format.value() === "json";
    const q = new URLSearchParams({ format: format.value(), archived: +archived.input.checked,
      materials: +(json && materials.input.checked), assignments: +moving.input.checked, tags: +moving.input.checked });
    try {
      const res = await api(`/api/spools/export?${q}`, { raw: true });
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || `ampi-filament.${format.value()}`;
      saveBlob(await res.blob(), name);
      toast(t("Filament library saved as {file}.", { file: name }));
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Export"));
}

let libraryFile = null;      // one hidden file field, kept: a cancelled file picker fires no event to remove it
function importLibrary() {
  if (!libraryFile) {
    libraryFile = h("input", { type: "file", accept: ".json,application/json", hidden: true });
    libraryFile.addEventListener("change", () => {
      const chosen = libraryFile.files && libraryFile.files[0];
      libraryFile.value = "";
      if (chosen) importDialog(chosen);
    });
    document.body.append(libraryFile);
  }
  libraryFile.click();
}

function importCounts(r) {
  const parts = [t("{new} new, {updated} updated", r)];
  if (r.skipped) parts.push(t("{skipped} skipped", r));
  if (r.materials_new || r.materials_updated) parts.push(t("material profiles: {materials_new} new, {materials_updated} changed", r));
  return parts.join("; ");
}

// The server reads the file and answers what an import would do (dry run) on every change of the choices; only
// "Import" writes, and "Replace" asks once more.
function importDialog(chosen) {
  const mode = libChoice([
    ["add", t("Add as new spools")],
    ["merge", t("Update matching spools, add the rest"), t("A spool matches when name, manufacturer, material and colour are the same.")],
    ["replace", t("Replace the whole library"), t("Every spool here is removed first. AMPI saves the current library to its data folder before.")],
  ], "add");
  const materials = libCheck(t("Take material profiles from the file"), true);
  const moving = libCheck(t("Take printer slots and RFID tags from the file"), false,
    t("Only for a file from your own AMPI with the same printers."));
  const result = h("div", { class: "lib-result" }, h("p", { class: "muted" }, t("Loading …")));
  const query = (dry) => new URLSearchParams({ mode: mode.value(), materials: +materials.input.checked,
    assignments: +moving.input.checked, tags: +moving.input.checked, dry_run: +dry });
  let seq = 0;
  let readable = false;
  const preview = async () => {
    const mine = ++seq;
    readable = false;
    try {
      const r = await api(`/api/spools/import?${query(true)}`, { method: "POST", body: chosen });
      if (mine !== seq) return;
      readable = true;
      // replaceChildren() would insert null as the text "null", so filter first
      result.replaceChildren(...[h("p", {}, importCounts(r)),
        r.warnings && r.warnings.length ? h("ul", { class: "muted" }, r.warnings.map((w) => h("li", {}, w))) : null,
      ].filter(Boolean));
    } catch (e) {
      if (mine === seq) result.replaceChildren(h("p", { class: "notice warn" }, e.message));
    }
  };
  [...mode.inputs, materials.input, moving.input].forEach((el) => el.addEventListener("change", preview));
  const form = h("div", {}, h("p", {}, h("b", {}, chosen.name)),
    h("fieldset", {}, h("legend", {}, t("How to import")), mode.els), materials.el, moving.el, result);
  spoolDialog(t("Import filament library"), form, async () => {
    if (!readable) return false;
    if (mode.value() === "replace"
        && !(await confirmBox(t("Replace the whole filament library with the file? The spools here are removed."), t("Replace")))) return false;
    try {
      const r = await api(`/api/spools/import?${query(false)}`, { method: "POST", body: chosen });
      toast(t("Imported: {counts}", { counts: importCounts(r) }));
      if (r.backup) toast(t("The previous library was saved as {file}.", { file: r.backup }));
      renderFilament();
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Import"));
  preview();
}

async function spoolCall(path, method, body) {
  try {
    const r = await api(path, { method, body });
    renderFilament();
    return r;
  } catch (e) {
    toast(e.message, "warn");
    return null;
  }
}

// One dialog element for editing and weighing, built fresh each time. With onNext a second button saves and
// goes straight on with the next spool (taking stock of a whole shelf).
function spoolDialog(title, content, onSave, saveLabel, onNext) {
  const dialog = h("dialog", { class: "panel-dialog spool-dialog" });
  const save = h("button", { class: "primary", type: "button" }, saveLabel || t("Save"));
  const next = onNext ? h("button", { class: "plain", type: "button" }, t("Save and next spool")) : null;
  const run = async (after) => {
    for (const b of [save, next]) if (b) b.disabled = true;
    const ok = await onSave();
    for (const b of [save, next]) if (b) b.disabled = false;
    if (!ok) return;
    dialog.close();
    if (after) after();
  };
  save.addEventListener("click", () => run(null));
  if (next) next.addEventListener("click", () => run(onNext));
  dialog.append(h("h3", {}, title), content,
    h("menu", {}, h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Cancel")), next, save));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

const weighSteps = () => [
  t("Take the spool out of the AMS or dryer and remove the desiccant bag, packaging and labels that are not part of the spool."),
  t("Put the spool alone on a kitchen or letter scale (1 g steps are enough) and read the total weight."),
  t("AMPI subtracts the empty spool: from the manufacturer, from the catalogue, or weigh an empty spool of the same kind once and keep the value."),
  t("Cardboard spools take up moisture and can weigh a few grams more; plastic spools do not."),
  t("The result is a good estimate: the empty spool weight is usually known to about 10–20 g."),
];
const weighGuide = () => h("details", { class: "guide" }, h("summary", {}, t("How to weigh the rest")),
  h("ol", {}, weighSteps().map((step) => h("li", {}, step))));

function weighSpool(sp) {
  const gross = h("input", { type: "number", min: "0", step: "1", inputmode: "numeric" });
  const result = h("p", { class: "muted" });
  const update = () => {
    const g = Number(gross.value);
    result.textContent = sp.spool_weight === null ? t("Enter the empty spool weight under “Edit” first.")
      : gross.value === "" ? "" : t("Filament left: about {left}", { left: fmtGrams(Math.max(0, g - sp.spool_weight)) });
  };
  gross.addEventListener("input", update);
  update();
  spoolDialog(t("Weigh the rest of “{name}”", { name: sp.name }), h("div", {},
    h("div", { class: "field" }, h("label", { for: gross.id = `fld-${++fieldHelpSeq}` }, h("span", {}, t("Total weight on the scale (g)"))), gross),
    h("p", { class: "muted" }, sp.spool_weight !== null ? t("Empty spool: {weight}", { weight: fmtGrams(sp.spool_weight) }) : ""),
    result, weighGuide()), async () => gross.value !== "" && !!(await spoolCall(`/api/spools/${sp.id}/weigh`, "POST", { gross: Number(gross.value) })), t("Save"));
  setTimeout(() => gross.focus(), 50);
}

// Cardboard or plastic: the same filament often exists on both, with a different empty spool weight
const spoolType = (type) => (type === "cardboard" ? ` · ${t("cardboard spool")}` : type === "plastic" ? ` · ${t("plastic spool")}` : "");

// Phone photos have 12+ megapixels; 1600 px on the long edge keep a label legible for the model and the upload small.
// createImageBitmap turns the image the way the camera held it (EXIF orientation).
async function shrinkPhoto(file, edge = 1600) {
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
    const canvas = h("canvas", { width: Math.round(bitmap.width * scale), height: Math.round(bitmap.height * scale) });
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    if (bitmap.close) bitmap.close();
    return await new Promise((resolve) => canvas.toBlob((blob) => resolve(blob || file), "image/jpeg", 0.88));
  } catch {
    return file;      // the browser cannot decode it (e.g. HEIC on a desktop): the server says what it accepts
  }
}

/* ---------- Measure a colour ----------
   A photo with the grey card beside the filament, two taps (the card, then the filament). The server takes the median
   colour of both spots, corrects light and exposure with the card and compares the result with the colour catalogue
   the user loaded (none ships with AMPI). Always approximate, always with ΔE00. Mobile first: taps, no hover. */
const MEASURE_NOTE = "Approximate: light and camera change the result. Below ΔE00 2 the difference is hard to see, above 5 it is clear.";

function measureColour(apply) {
  const photo = h("input", { type: "file", accept: "image/*", capture: "environment", hidden: true });
  photo.addEventListener("change", () => {
    const file = photo.files && photo.files[0];
    photo.value = "";
    if (file) measureDialog(file, apply);
  });
  document.body.append(photo);
  photo.click();
  setTimeout(() => photo.remove(), 60000);
}

function measureDialog(file, apply) {
  const dialog = h("dialog", { class: "panel-dialog spool-dialog colour-dialog" });
  const canvas = h("canvas", { class: "colour-photo" });
  const prompt = h("p", { class: "colour-prompt", "aria-live": "polite" });
  const answer = h("div", { class: "colour-result" });
  const again = h("button", { class: "ghost", type: "button", hidden: true }, t("Measure again"));
  const use = h("button", { class: "primary", type: "button", hidden: true }, t("Use this colour"));
  const footer = h("p", { class: "muted small colour-catalogue" });
  const taps = [];                      // fractions of the picture: the grey card first, then the filament
  let closed = false, tapsDrawn = [], result = null, picked = null, bitmap = null;

  const draw = () => {
    const ctx = canvas.getContext("2d");
    if (!ctx || !bitmap) return;         // not decoded yet or no 2D canvas: the taps still count, only the rings go
    const w = canvas.width, hgt = canvas.height;
    ctx.drawImage(bitmap, 0, 0, w, hgt);
    const r = Math.max(8, Math.min(w, hgt) / 26);
    tapsDrawn.forEach(([x, y], i) => {
      ctx.lineWidth = Math.max(2, r / 6);
      for (const [radius, colour] of [[r, "rgba(0,0,0,0.6)"], [r - ctx.lineWidth * 1.8,
        i === 0 ? "#e8e8e8" : result ? result.color : "#ffd54f"]]) {
        ctx.beginPath();
        ctx.arc(x * w, y * hgt, radius, 0, Math.PI * 2);
        ctx.strokeStyle = colour;
        ctx.stroke();
      }
    });
  };
  const sizeCanvas = () => {
    const width = Math.round(Math.max(200, Math.min(520, (dialog.clientWidth || 360) - 40)));
    canvas.style.width = `${width}px`;
    canvas.style.maxWidth = "100%";
    canvas.style.height = "auto";
    draw();
  };

  const reset = () => {
    taps.length = tapsDrawn.length = 0;
    result = null;
    picked = null;
    draw();
    answer.replaceChildren();
    use.hidden = again.hidden = true;
    prompt.textContent = t("Tap the grey card.");
  };

  const measure = async () => {
    prompt.textContent = t("Measuring …");
    const [card, spot] = taps;
    try {
      const r = await api(`/api/colour/measure?card=${card[0]},${card[1]}&spot=${spot[0]},${spot[1]}`,
        { method: "POST", body: await shrinkPhoto(file) });
      if (closed) return;
      result = r;
      prompt.textContent = t("Result");
      drawResult();
    } catch (e) {
      if (closed) return;
      // Start over from the card: the error may be about either tap (no grey card, or a spot too dark or too bright)
      taps.length = tapsDrawn.length = 0;
      draw();
      prompt.textContent = `${e.message} ${t("Tap the grey card.")}`;
    }
  };

  const drawResult = () => {
    const r = result;
    const hit = (m) => h("button", { type: "button", class: "catalog-hit", "aria-pressed": String(m === picked), onclick: () => {
      picked = picked === m ? null : m;
      drawResult();
    } }, h("i", { class: "swatch", style: `background:${m.hex}` }),
    h("span", { class: "hit-name" }, t("≈ {name} (ΔE00 {de})", { name: m.name, de: m.de00.toFixed(1) })));
    const nearest = r.nearest;
    fill(answer, h("div", { class: "row colour-swatch-row" },
      h("i", { class: "colour-swatch", style: `background:${r.color}` }), h("b", { class: "colour-hex" }, r.color.toUpperCase())),
    ...r.notes.map((n) => h("div", { class: "notice" }, n)),
    nearest ? h("div", { class: "catalog-hits" }, nearest.matches.map(hit),
      nearest.verdict === "ambiguous" ? h("small", { class: "hint" }, t("Several colours are about as close."))
        : nearest.verdict === "none" ? h("small", { class: "hint" }, t("No catalogue colour is close.")) : null,
      h("small", { class: "hint" }, t("Tap a match to take its name with the colour."))) : null,
    h("p", { class: "hint" }, t(MEASURE_NOTE)));
    use.hidden = again.hidden = false;
    draw();
  };

  canvas.addEventListener("pointerdown", async (e) => {
    if (taps.length >= 2 || !bitmap) return;
    const box = canvas.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const x = Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
    const y = Math.min(1, Math.max(0, (e.clientY - box.top) / box.height));
    taps.push([+x.toFixed(4), +y.toFixed(4)]);
    tapsDrawn.push([x, y]);
    draw();                             // the ring, before the photo is sent
    if (taps.length === 1) prompt.textContent = t("Now tap the filament.");
    else await measure();
  });
  again.addEventListener("click", reset);
  use.addEventListener("click", () => {
    apply(result.color.toUpperCase(), picked ? picked.name : "");
    dialog.close();
  });

  dialog.append(h("h3", {}, t("Measure colour")), prompt, canvas, answer, h("div", { class: "row" }, again, use), footer,
    h("menu", {}, h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Cancel"))));
  dialog.addEventListener("close", () => {
    closed = true;
    if (bitmap && bitmap.close) bitmap.close();
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  reset();
  drawCatalogue(footer, reset);
  // A File is no image: decode it once. createImageBitmap turns it upright as the camera held it, the same way
  // shrinkPhoto does for the copy the server measures, so a tap's fractions point at the same spot in both.
  createImageBitmap(file).then((img) => {
    if (closed) {
      if (img.close) img.close();
      return;
    }
    const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    bitmap = img;
    sizeCanvas();
  }).catch(() => {
    if (!closed) prompt.textContent = t("This browser cannot open the photo: use a JPEG.");
  });
  window.addEventListener("resize", function resize() {
    if (closed) window.removeEventListener("resize", resize);
    else sizeCanvas();
  });
}

// The user's colour catalogue: shown below the camera, loaded with a file, removed on request
async function drawCatalogue(box, after) {
  let info = { name: null, count: 0 };
  try {
    info = await api("/api/colour/catalogue");
  } catch { /* monitoring only: the catalogue stays unknown */ }
  const file = h("input", { type: "file", accept: ".csv,.json,text/csv,application/json", hidden: true });
  file.addEventListener("change", async () => {
    const chosen = file.files && file.files[0];
    file.value = "";
    if (!chosen) return;
    box.textContent = t("Loading …");
    try {
      const r = await api(`/api/colour/catalogue?name=${encodeURIComponent(chosen.name)}`, { method: "PUT", body: chosen });
      toast(r.skipped ? t("Colour catalogue: {name} ({count} colours, {skipped} rows skipped)", r) : t("Colour catalogue: {name} ({count} colours)", r));
    } catch (e) {
      toast(e.message, "warn");
    }
    drawCatalogue(box, after);
  });
  const loaded = info && info.name;
  fill(box, h("small", {}, loaded ? t("Colour catalogue: {name} ({count} colours)", info) : t("No colour catalogue loaded")),
    h("button", { class: "ghost", type: "button", onclick: () => file.click() }, t("Load catalogue…")),
    loaded ? h("button", { class: "ghost", type: "button", onclick: async () => {
      try { await api("/api/colour/catalogue", { method: "DELETE" }); } catch (e) { toast(e.message, "warn"); }
      drawCatalogue(box, after);
    } }, t("Remove")) : null, file);
}

// round: spools already saved in this sitting with "Save and next spool" (taking stock of a shelf);
// preset: values a new spool starts with (material, colour and slot of a spool AMPI asks about)
function editSpool(sp, round = 0, preset = null) {
  const v = sp || { name: "", vendor: "", material: "", color: "#808080", color_name: "", diameter: 1.75, density: null, net_weight: 1000, spool_weight: null, remaining: null, printer_id: "", slot: "", notes: "", source: "", ...(preset || {}) };
  const input = (value, attrs = {}) => h("input", { value: value ?? "", ...attrs });
  const f = {
    name: input(v.name), vendor: input(v.vendor), material: input(v.material, { placeholder: "PLA" }),
    color_name: input(v.color_name),
    diameter: input(v.diameter, { type: "number", step: "0.05", min: "1" }),
    density: input(v.density, { type: "number", step: "0.01", min: "0.5", placeholder: "1.24" }),
    net_weight: input(v.net_weight, { type: "number", step: "1", min: "1", list: "spool-sizes" }),
    spool_weight: input(v.spool_weight, { type: "number", step: "1", min: "0" }),
    remaining: input(sp ? v.remaining : "", { type: "number", step: "1", min: "0", placeholder: t("full") }),
    price: input(v.price, { type: "number", step: "0.01", min: "0" }),
    price_currency: h("select", {}, h("option", { value: "" }, t("currency of the print costs")),
      CURRENCY_CODES.map((x) => h("option", { value: x, selected: x === v.price_currency }, x))),
    notes: input(v.notes),
  };
  const colorsEd = colorEditor(v);
  const slot = h("select", {}, h("option", { value: "" }, t("not in a printer")),
    slotOptions().map(([value, label]) => h("option", { value, selected: value === `${v.printer_id}|${v.slot}` }, label)));
  const sizes = h("datalist", { id: "spool-sizes" }, (S.spoolSizes || []).map((g) => h("option", { value: g }, fmtGrams(g))));
  let source = v.source || "";

  // Catalogue: SpoolmanDB as templates; picking one fills the form
  const query = h("input", { type: "search", placeholder: t("e.g. Polymaker PLA Pro black") });
  const hits = h("div", { class: "catalog-hits" });
  const catalogInfo = h("p", { class: "muted" });
  function takeOver(e) {
    f.vendor.value = e.manufacturer; f.material.value = e.material; f.color_name.value = e.name;
    if ((e.color_hexes || []).length > 1) colorsEd.set(e.color_hex, e.color_hexes, e.color_type);
    else if (e.color_hex) colorsEd.set(e.color_hex);
    if (e.diameter) f.diameter.value = e.diameter;
    if (e.density) f.density.value = e.density;
    if (e.weight) f.net_weight.value = e.weight;
    if (e.spool_weight !== null && e.spool_weight !== undefined) f.spool_weight.value = e.spool_weight;
    f.name.value = `${e.manufacturer} ${e.material} ${e.name}`.trim();
    source = `spoolmandb:${e.id}`;
    showTare();
    catalogInfo.textContent = t("Taken over: {name}", { name: f.name.value });
  }
  // A picked hit stays in the list, marked, so another one can still be chosen
  const hitButton = (e, picked) => h("button", { type: "button", class: "catalog-hit", "aria-pressed": picked ? "true" : "false", onclick: (ev) => {
    for (const b of hits.querySelectorAll(".catalog-hit")) b.setAttribute("aria-pressed", "false");
    ev.currentTarget.setAttribute("aria-pressed", "true");
    takeOver(e);
  } }, h("i", { class: "swatch", style: `background:${colorFill({ color: e.color_hex, colors: e.color_hexes, color_type: e.color_type }) || "transparent"}` }),
    h("span", { class: "hit-name" }, `${e.manufacturer} · ${e.material} · ${e.name}`),
    h("small", { class: "hit-meta muted" }, `⌀ ${e.diameter} mm · ${fmtGrams(e.weight || 0)}${e.spool_weight !== null && e.spool_weight !== undefined ? ` / ${t("empty")} ${e.spool_weight} g` : ""}${spoolType(e.spool_type)}`));
  const search = async () => {
    try {
      const r = await api(`/api/catalog?q=${encodeURIComponent(query.value)}`);
      catalogInfo.textContent = r.loaded ? `${t("{count} filaments in the catalogue.", { count: r.count })} ${r.attribution}` : t("The catalogue is not downloaded yet.");
      // Hits only for a search: the empty field would list 40 arbitrary filaments
      hits.replaceChildren(...(query.value.trim() ? r.results.map((e) => hitButton(e, false)) : []));
    } catch (e) {
      catalogInfo.textContent = e.message;
    }
  };

  // Label photo: the AI reads the label, the catalogue adds the matching entry with the empty spool weight
  const takeLabel = (l) => {
    const colour = [l.product, l.color_name || l.color_name_en].filter(Boolean).join(" ");
    if (l.manufacturer) f.vendor.value = l.manufacturer;
    if (l.material) f.material.value = l.material;
    if (colour) f.color_name.value = colour;
    if ((l.color_hexes || []).length > 1) colorsEd.set(l.color_hex, l.color_hexes, l.color_type);
    else if (l.color_hex) colorsEd.set(l.color_hex);
    if (l.diameter) f.diameter.value = l.diameter;
    if (l.net_weight) f.net_weight.value = l.net_weight;
    if (l.spool_weight) f.spool_weight.value = l.spool_weight;
    f.name.value = [l.manufacturer, l.material, colour].filter(Boolean).join(" ");
    const range = (a, b) => (a === b ? `${a}` : `${a}–${b}`);
    const temps = [l.nozzle_min !== null ? t("nozzle {range} °C", { range: range(l.nozzle_min, l.nozzle_max) }) : "",
      l.bed_min !== null ? t("bed {range} °C", { range: range(l.bed_min, l.bed_max) }) : ""].filter(Boolean).join(", ");
    if (temps && !f.notes.value) f.notes.value = t("Label: {temps}", { temps });
    source = "label";
    showTare();
  };
  const showLabel = (r) => {
    const l = r.label;
    if (!l.readable) {
      hits.replaceChildren();
      catalogInfo.textContent = t("No filament label found in the photo. Try again closer, straight on and with more light.");
      return;
    }
    takeLabel(l);
    const best = r.matches.find((e) => e.id === r.best);
    hits.replaceChildren(...r.matches.map((e) => hitButton(e, e === best)));
    if (best) {
      takeOver(best);
      if (l.spool_weight) f.spool_weight.value = l.spool_weight;     // printed on the label: beats the catalogue
    }
    const note = best ? t("Taken over: {name}. Check the values; you can pick another entry below.", { name: f.name.value })
      : !r.catalog ? t("Filled in from the label. Download the catalogue to get the empty spool weight as well.")
      : r.matches.length ? t("Filled in from the label. Pick the matching entry below for the empty spool weight.")
      : l.manufacturer ? t("Filled in from the label. “{name}” is not in the catalogue: enter the empty spool weight yourself.", { name: l.manufacturer })
      : t("Filled in from the label. The manufacturer is not legible: search the catalogue below.");
    catalogInfo.textContent = `${t("Read by {provider}.", { provider: r.provider })} ${note}`;
  };
  const photo = h("input", { type: "file", accept: "image/*", hidden: true });
  const photoButton = h("button", { class: "ghost", type: "button", onclick: () => photo.click() }, t("Photo of the label"));
  photo.addEventListener("change", async () => {
    const file = photo.files && photo.files[0];
    if (!file) return;
    photoButton.disabled = true;
    catalogInfo.textContent = t("The AI is reading the label …");
    try {
      showLabel(await api("/api/spools/label", { method: "POST", body: await shrinkPhoto(file) }));
    } catch (e) {
      catalogInfo.textContent = e.message;
    } finally {
      photo.value = "";
      photoButton.disabled = false;
    }
  });
  let timer;
  query.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  const download = h("button", { class: "ghost", type: "button", onclick: async () => {
    catalogInfo.textContent = t("Loading …");
    try {
      await api("/api/catalog/update", { method: "POST" });
      search();
    } catch (e) {
      catalogInfo.textContent = e.message;
    }
  } }, t("Download or update the catalogue"));
  search();

  // OpenSpool NFC tag: read it into the form (or find the spool it belongs to), or write this spool onto a blank tag
  const nfcStatus = h("p", { class: "muted", role: "status" });
  let dialog = null;
  const takeTag = (r) => {
    const s = r.spool;
    if (s.vendor) f.vendor.value = s.vendor;
    if (s.material) f.material.value = s.material;
    if (s.color) colorsEd.set(s.color);
    f.name.value = [s.vendor, s.material, f.color_name.value].filter(Boolean).join(" ");
    const lo = r.temps.min, hi = r.temps.max;
    const temps = lo !== null && hi !== null ? t("nozzle {range} °C", { range: lo === hi ? `${lo}` : `${lo}–${hi}` })
      : lo !== null ? t("nozzle from {lo} °C", { lo }) : hi !== null ? t("nozzle up to {hi} °C", { hi }) : "";
    if (temps && !f.notes.value) f.notes.value = t("Label: {temps}", { temps });
    source = "nfc";
    showTare();
    const match = r.matches[0];
    if (!sp && match) {
      nfcStatus.replaceChildren(t("This tag matches “{name}”.", { name: match.name }), " ",
        h("button", { class: "ghost", type: "button", onclick: () => { const d = dialog; setTimeout(() => editSpool(match), 0); if (d) d.close(); } },
          t("Open this spool")));
    } else {
      nfcStatus.textContent = t("Filled in from the NFC tag.");
    }
  };
  const readButton = h("button", { class: "ghost", type: "button", onclick: async () => {
    readButton.disabled = true;
    nfcStatus.textContent = t("Hold the phone to the tag …");
    try {
      const tag = await nfcRun(nfcReadTag);
      nfcStatus.textContent = t("Reading the tag …");
      takeTag(await api("/api/spools/openspool", { method: "POST", body: tag }));
    } catch (e) {
      nfcStatus.textContent = (e && e.message) || String(e);
    }
    readButton.disabled = false;
  } }, t("Read NFC tag"));
  const writeButton = sp && nfcAvailable() ? h("button", { class: "ghost", type: "button", onclick: async () => {
    // The tag carries the saved spool: unsaved edits would be lost on another phone
    const unsaved = [f.name, f.vendor, f.material, f.spool_weight, f.notes];
    const changed = unsaved.some((el, i) => String(el.value) !== String([sp.name, sp.vendor, sp.material, sp.spool_weight, sp.notes][i] ?? ""))
      || JSON.stringify(colorsEd.value()) !== JSON.stringify({ color: sp.color, colors: sp.colors || [], color_type: sp.color_type || "single" });
    if (changed) {
      nfcStatus.textContent = t("Save the spool first, then write the tag.");
      return;
    }
    writeButton.disabled = true;
    nfcStatus.textContent = t("Hold the phone to the tag …");
    try {
      const data = await api(`/api/spools/${sp.id}/openspool`);
      const records = [{ recordType: "mime", mediaType: "application/json", data: new TextEncoder().encode(JSON.stringify(data)) }];
      await nfcRun((signal) => new NDEFReader().write({ records }, { signal }));
      nfcStatus.textContent = t("Written: the tag now carries {name}.", { name: sp.name });
    } catch (e) {
      nfcStatus.textContent = (e && e.message) || String(e);
    }
    writeButton.disabled = false;
  } }, t("Write NFC tag")) : null;
  const nfcHint = /Android/i.test(navigator.userAgent) && !window.isSecureContext
    ? h("small", { class: "hint muted" }, t("NFC tags need AMPI over HTTPS, for example through Tailscale.")) : null;
  const writeHint = sp ? h("small", { class: "hint" }, t("Use a blank NTAG215 or NTAG216 tag.")) : null;
  const nfcRow = nfcHint || (nfcAvailable()
    ? h("div", {}, h("div", { class: "row" }, sp ? null : readButton, writeButton, writeHint), nfcStatus)
    : null);

  const row = (label, el, hint) => h("div", { class: "field" }, labeledField(label, el), hint ? (hint instanceof Node ? hint : h("small", { class: "hint" }, hint)) : null);
  // Typical empty spool for the chosen size: only a hint, the real value comes from manufacturer, catalogue or scale
  const tareHint = h("small", { class: "hint" });
  const showTare = () => {
    const [card, plastic] = (S.typicalTare || {})[String(Math.round(Number(f.net_weight.value)))] || [];
    const typical = [card ? t("cardboard ≈ {grams} g", { grams: card }) : "", plastic ? t("plastic ≈ {grams} g", { grams: plastic }) : ""].filter(Boolean).join(", ");
    tareHint.textContent = typical ? `${t("needed to weigh the rest")} · ${t("typical: {values}", { values: typical })}` : t("needed to weigh the rest");
  };
  f.net_weight.addEventListener("input", showTare);
  showTare();
  // Colour from a photo: the phone camera, a grey card beside the filament, two taps. The result is approximate
  // (light and camera change it) and AMPI ships no colour data – only a catalogue the user loads is compared.
  const measure = h("button", { class: "ghost", type: "button", onclick: () => measureColour((hex, name) => {
    colorsEd.set(hex.toLowerCase());
    if (name && !f.color_name.value.trim()) f.color_name.value = name;
  }) }, t("Measure colour"));
  const form = h("div", {},
    round ? h("p", { class: "notice info" }, t("Saved in this round: {count}. Next spool: photo of the label.", { count: round })) : null,
    sp ? null : h("fieldset", { class: "catalog" }, h("legend", {}, t("From a label photo or the catalogue (SpoolmanDB)")),
      h("div", { class: "row" }, photoButton, photo, h("small", { class: "hint" }, t("The photo goes to your AI provider and is not stored."))),
      sp ? null : nfcRow, h("div", { class: "row" }, query, download), catalogInfo, hits),
    sp ? nfcRow : null,
    h("div", { class: "row" }, measure, h("small", { class: "hint" }, t("with the phone camera and a grey card"))),
    h("div", { class: "fields" },
      row(t("Name"), f.name), row(t("Manufacturer"), f.vendor), row(t("Material"), f.material),
      h("div", { class: "field" }, labeledField(t("Colour"), colorsEd.el)), row(t("Colour name"), f.color_name), row(t("Diameter (mm)"), f.diameter),
      row(t("Density (g/cm³)"), f.density), row(t("Spool size: filament when full (g)"), f.net_weight, t("250 g to 10 kg, or any value")),
      row(t("Empty spool (g)"), f.spool_weight, tareHint),
      row(t("Filament left (g)"), f.remaining, t("empty = full; for a started spool enter an estimate or use “Weigh the rest” later")),
      row(t("Price of the spool"), h("div", { class: "row price-row" }, f.price, f.price_currency), t("what you paid; empty = the price list")),
      row(t("In printer"), slot), row(t("Note"), f.notes)),
    sizes);
  dialog = spoolDialog(sp ? t("Edit spool") : t("Add spool"), form, async () => {
    const [printer_id, slotId] = slot.value ? slot.value.split("|") : ["", ""];
    const body = { name: f.name.value, vendor: f.vendor.value, material: f.material.value, ...colorsEd.value(),
      color_name: f.color_name.value, diameter: f.diameter.value, density: f.density.value, net_weight: f.net_weight.value,
      spool_weight: f.spool_weight.value, remaining: f.remaining.value === "" ? (sp ? sp.remaining : "") : f.remaining.value,
      printer_id, slot: slotId, notes: f.notes.value, price: f.price.value, price_currency: f.price_currency.value, source };
    return !!(await spoolCall(sp ? `/api/spools/${sp.id}` : "/api/spools", sp ? "PUT" : "POST", body));
  }, null, sp ? null : () => editSpool(null, round + 1));
  // Browsers only open the camera from a tap, so the next round focuses the photo button instead of opening it
  if (round) setTimeout(() => photoButton.focus(), 50);
}

/* ---------- Which spool is it? ----------
   A spool without an RFID tag went into an AMS slot (spool_watch.py): AMPI asks which library spool it is. The spool
   that came out of the slot comes first, then those of the same material, those not in a printer and the closest
   colour. "Later" (or Esc) leaves the question on the printer card for this tab. */
let spoolOpen = null;                    // { key, dialog } of the question shown right now
const spoolLater = new Set();            // questions put off in this tab
const questionKey = (q) => `${q.printer_id}|${q.slot}|${q.since}`;

function spoolAsk(s, f) {
  const q = S.spoolQuestions.find((x) => x.printer_id === s.id && String(x.slot) === String(f.slot));
  return q && S.access !== "read"
    ? h("button", { class: "pill warn", type: "button", onclick: () => spoolQuestion(q) }, t("Which spool?")) : null;
}

function askSpool() {
  if (spoolOpen || S.access === "read") return;
  const q = S.spoolQuestions.find((x) => !spoolLater.has(questionKey(x)));
  if (q) spoolQuestion(q);
}

const colorGap = (a, b) => {
  if (!a || !b || a.length !== 7 || b.length !== 7) return 999;
  return Math.max(...[1, 3, 5].map((i) => Math.abs(parseInt(a.slice(i, i + 2), 16) - parseInt(b.slice(i, i + 2), 16))));
};

async function spoolQuestion(q) {
  if (spoolOpen) return;
  const key = questionKey(q);
  const dialog = h("dialog", { class: "panel-dialog spool-dialog" });
  spoolOpen = { key, dialog };
  try {
    S.spools = (await api("/api/spools")).spools;
  } catch (e) {
    toast(e.message, "warn");
  }
  const rank = (sp) => [sp.id === q.previous ? 0 : 1, materialOf(sp) === (q.material || "").toUpperCase() ? 0 : 1,
    sp.printer_id ? 1 : 0, colorGap(sp.color, q.color)];
  const spools = [...(S.spools || [])].sort((a, b) => {
    const x = rank(a), y = rank(b);
    return x.reduce((d, value, i) => d || value - y[i], 0);
  });
  let answered = false;
  const answer = async (spoolId) => {
    try {
      await api("/api/spools/question", { method: "POST", body: { printer_id: q.printer_id, slot: q.slot, spool_id: spoolId } });
      answered = true;
      dialog.close();
      renderFilament();
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const hit = (sp) => h("button", { type: "button", class: "catalog-hit", onclick: () => answer(sp.id) },
    h("i", { class: "swatch", style: `background:${colorFill(sp) || "transparent"}` }),
    h("span", { class: "hit-name" }, sp.name),
    h("small", { class: "hit-meta muted" }, [sp.id === q.previous ? t("was in this slot before") : slotName(sp) || t("not in a printer"),
      `≈ ${fmtGrams(sp.remaining || 0)}`].join(" · ")));
  dialog.append(h("h3", {}, t("Spool changed: {printer} · {slot}", { printer: q.printer, slot: q.label })),
    h("p", {}, h("i", { class: "swatch", style: `background:${colorFill(q) || "transparent"}` }), " ",
      t("A spool without an RFID tag went into this slot. The printer reports {material}. Which spool from the filament library is it?", { material: q.material || "?" })),
    spools.length ? h("div", { class: "catalog-hits" }, spools.map(hit)) : h("p", { class: "muted" }, t("The filament library is still empty.")),
    h("menu", {},
      h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Later")),
      h("button", { class: "ghost", type: "button", onclick: () => answer(null) }, t("Ignore")),
      h("button", { class: "primary", type: "button", onclick: () => {
        dialog.close();
        editSpool(null, 0, { material: q.material, color: q.color, colors: q.colors, color_type: q.color_type, printer_id: q.printer_id, slot: q.slot });
      } }, t("Add new spool"))));
  dialog.addEventListener("close", () => {
    if (!answered) spoolLater.add(key);    // the button on the printer card stays
    dialog.remove();
    spoolOpen = null;
    setTimeout(askSpool, 0);
  });
  document.body.append(dialog);
  dialog.showModal();
}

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

/* ---------- Device panel ----------
   Laid out like the printers' touchscreens and the slicers' device tab: readouts that open a dialog
   (keypad, fans, speed modes), a jog ring for X/Y, Z steps, the extruder and the loaded filament. */
const SPEED_MODES = [[4, "Ludicrous", 166], [3, "Sport", 124], [2, "Standard", 100], [1, "Silent", 50]];
const KP_HELP = {
  nozzle: "Target temperature of the nozzle. Extruding needs at least 170 °C.",
  bed: "The heated bed keeps the first layer stuck to the plate.",
  chamber: "A warm chamber helps materials that warp, such as ABS and ASA.",
};
const PANEL = { fine: false, lock: null };
const ICONS = {
  nozzle: "M8 3h8v6H8zM6 9h12v5H6zM10 14h4l-1.2 4h-1.6zM12 20.5v.5",
  bed: "M3 17h18v3H3zM8 14c-1.2-1.6 1.2-2.6 0-4.5M12 14c-1.2-1.6 1.2-2.6 0-4.5M16 14c-1.2-1.6 1.2-2.6 0-4.5",
  chamber: "M4 3h16v18H4zM7 6h10v9H7zM8 18h3",
  fan: "M12 10.4a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 0 0 0-3.2zM12 10.4C11 6 13.5 3.5 16 5c1.5 1-1 4-4 5.4M13.4 12.8c4 1.8 4.4 5.4 1.6 6.2-1.8.5-3-3.1-3-6.2M10.6 12.8C7 15.5 3.7 14 4.2 11.2c.3-1.8 4-1.8 6.4.4",
  gauge: "M4 17a8 8 0 1 1 16 0M12 17l4-5M6.5 13l1 .6M12 9v1.2M17.5 13l-1 .6",
  bulb: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z",
  stop: "M8.3 2.5h7.4l5.8 5.8v7.4l-5.8 5.8H8.3l-5.8-5.8V8.3zM12 7v6.5M12 16.6v.4",
  eye: "M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  home: "M4 11l8-7 8 7M6 10v10h12V10M10 20v-5h4v5",
  zoff: "M3 20h18M12 4v12M8.5 7.5L12 4l3.5 3.5M8.5 12.5L12 16l3.5-3.5",
  power: "M12 3v8M7 6.6a7.5 7.5 0 1 0 10 0",
  sd: "M7 3h7l4 4v14H7zM10 6v3M13 6v3",
  calib: "M12 2.5v4M12 17.5v4M2.5 12h4M17.5 12h4M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 11v2",
  macro: "M5 4h14v16H5zM8 8.5h8M8 12h8M8 15.5h5",
  flow: "M3 12h11M10 7.5l4.5 4.5-4.5 4.5M18 5v14M21 8v8",
  drop: "M12 3c3 4.2 6 7.6 6 11a6 6 0 0 1-12 0c0-3.4 3-6.8 6-11z",
  mesh: "M4 4h16v16H4zM4 9.3h16M4 14.6h16M9.3 4v16M14.6 4v16",
  chip: "M7 7h10v10H7zM10 10h4v4h-4zM9.5 3v4M14.5 3v4M9.5 17v4M14.5 17v4M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4",
};
const SVGNS = "http://www.w3.org/2000/svg";
function sv(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  for (const kid of kids) el.append(kid);
  return el;
}
const icon = (name, cls = "ico") => sv("svg", { viewBox: "0 0 24 24", class: cls, "aria-hidden": "true" }, sv("path", { d: ICONS[name] }));
const heaterIcon = (x) => icon(x.kind === "bed" ? "bed" : x.kind === "chamber" ? "chamber" : "nozzle");

// Why the head cannot be moved now ("" = it can). withLock false: leaves out the user's lock, which holds back
// heating, moving and starting but not writing a slot's filament
function motionLock(s, withLock = true) {
  if (S.access === "read") return t("Signed in with the monitoring token: you can watch, but not control.");
  if (s.can_control === false) return s.control_note || t("This printer cannot be controlled.");
  if (withLock && s.locked) return lockedText(s);
  if (!s.online || s.status === "offline") return t("The printer is offline.");
  if (ACTIVE.includes(s.status) || s.status === "busy") return t("Moving is locked while the printer prints or is busy.");
  return "";
}
function tempText(x) {
  const actual = x.actual === null || x.actual === undefined ? "–" : Math.round(x.actual);
  return x.target === null || x.target === undefined ? `${actual} °C` : `${actual} / ${Math.round(x.target)} °C`;
}
// Filaments with several colours: a gradient changes along the filament, "multi" runs its colours side by side
function colorFill(item) {
  const many = ((item && item.colors) || []).filter(Boolean);
  if (many.length > 1) {
    if (item.color_type === "gradient") return `linear-gradient(90deg, ${many.join(", ")})`;
    const step = 100 / many.length;
    return `linear-gradient(90deg, ${many.map((c, i) => `${c} ${(i * step).toFixed(1)}% ${((i + 1) * step).toFixed(1)}%`).join(", ")})`;
  }
  return (item && item.color) || "";
}
// What a printer slot shows: a several-coloured spool of the library says more than the printer's one colour
const slotLook = (f) => (f && f.spool && (f.spool.colors || []).length > 1 ? f.spool : f);
const fillOf = (f) => colorFill(slotLook(f)) || "transparent";
const inkOf = (f) => { const x = slotLook(f) || {}; return inkFor((x.colors || [])[0] || x.color); };
const RAINBOW = ["#e53935", "#fb8c00", "#fdd835", "#43a047", "#1e88e5", "#8e24aa"];

// Colours of a spool: one, or several as a gradient or side by side
function colorEditor(start) {
  let kind = (start.colors || []).length > 1 ? start.color_type || "multi" : "single";
  let colors = (start.colors || []).length > 1 ? [...start.colors] : [start.color || "#808080"];
  const box = h("div", { class: "color-editor" });
  const type = h("select", { "aria-label": t("Colour type") },
    [["single", t("One colour")], ["gradient", t("Gradient – changes along the filament")], ["multi", t("Several colours side by side")]]
      .map(([value, label]) => h("option", { value }, label)));
  const preview = h("i", { class: "color-preview" });
  const look = () => ({ color: colors[0], colors: kind === "single" ? [] : colors, color_type: kind });
  const draw = () => {
    if (kind === "single") colors = colors.slice(0, 1);
    while (kind !== "single" && colors.length < 2) colors.push(colors.length ? "#ffffff" : "#808080");
    type.value = kind;
    preview.style.background = colorFill(look());
    box.replaceChildren(h("div", { class: "row" }, type, preview),
      h("div", { class: "color-list" }, colors.map((c, i) => h("span", { class: "color-item" },
        h("input", { type: "color", value: c.toLowerCase(), "aria-label": t("Colour {n}", { n: i + 1 }),
          oninput: (e) => { colors[i] = e.target.value; preview.style.background = colorFill(look()); } }),
        kind !== "single" && colors.length > 2 ? h("button", { type: "button", class: "ghost", "aria-label": t("Remove colour {n}", { n: i + 1 }),
          onclick: () => { colors.splice(i, 1); draw(); } }, "−") : null)),
        kind !== "single" && colors.length < 8 ? h("button", { type: "button", class: "ghost", onclick: () => { colors.push(colors[colors.length - 1]); draw(); } }, t("+ colour")) : null,
        kind === "gradient" ? h("button", { type: "button", class: "ghost", onclick: () => { colors = [...RAINBOW]; draw(); } }, t("Rainbow")) : null));
  };
  type.addEventListener("change", () => { kind = type.value; draw(); });
  draw();
  return {
    el: box,
    set(color, list, ctype) {
      const many = (list || []).filter(Boolean);
      kind = many.length > 1 ? (ctype === "gradient" ? "gradient" : "multi") : "single";
      colors = many.length > 1 ? many.map((c) => c.toLowerCase()) : [(color || colors[0]).toLowerCase()];
      draw();
    },
    value: () => ({ color: colors[0], colors: kind === "single" ? [] : [...colors], color_type: kind }),
  };
}

function inkFor(color) {   // readable text on a filament colour
  const m = /^#?([0-9a-f]{6})/i.exec(color || "");
  if (!m) return "";
  const n = parseInt(m[1], 16);
  return 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255) > 150 ? "#15181b" : "#ffffff";
}
function fanSummary(s) {
  const running = s.fans.filter((f) => (f.speed || 0) > 0.01);
  return running.length ? t("{n} running", { n: running.length }) : t("All off");
}
function speedText(s) {
  const mode = SPEED_MODES.find(([level]) => level === s.speed_level);
  if (mode) return `${t(mode[1])} · ${mode[2]} %`;
  return s.speed_factor ? `${Math.round(s.speed_factor * 100)} %` : "–";
}
const jogStep = (big) => (PANEL.fine ? (big ? 1 : 0.1) : (big ? 10 : 1));
const activeNozzle = (s) => {
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle");
  return nozzles.find((x) => x.label === s.active_tool) || nozzles[0];
};
function slotTag(f) {
  if (f.slot === "ext") return "Ext";
  const ams = /^(\d+)-(\d+)$/.exec(f.slot);
  if (ams) return `${String.fromCharCode(64 + Number(ams[1]))}${ams[2]}`;   // AMS 1 slot 2 → A2
  return /^\d+$/.test(f.slot) ? String(Number(f.slot) + 1) : f.label;
}

function polar(r, deg) {
  const a = (deg * Math.PI) / 180;
  return [110 + r * Math.cos(a), 110 + r * Math.sin(a)];
}
function sector(r0, r1, a0, a1) {
  const [x0, y0] = polar(r1, a0), [x1, y1] = polar(r1, a1), [x2, y2] = polar(r0, a1), [x3, y3] = polar(r0, a0);
  return `M${x0} ${y0}A${r1} ${r1} 0 0 1 ${x1} ${y1}L${x2} ${y2}A${r0} ${r0} 0 0 0 ${x3} ${y3}Z`;
}

// X/Y ring: inner ring = small step, outer ring = large step, home in the middle
function jogRing(locked, jog, home) {
  const R = [34, 67, 106];
  const svg = sv("svg", { viewBox: "0 0 220 220", class: "jog", role: "group", "aria-label": t("Move X and Y"), "aria-disabled": locked ? "true" : null });
  const press = (el, fn) => {
    el.addEventListener("click", () => !locked && fn());
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (!locked) fn(); }
    });
  };
  for (const [axis, sign, deg, label] of [["y", 1, -90, "Y"], ["x", 1, 0, "X"], ["y", -1, 90, "−Y"], ["x", -1, 180, "−X"]]) {
    for (const big of [false, true]) {
      const seg = sv("path", {
        d: sector(big ? R[1] : R[0], big ? R[2] : R[1], deg - 45, deg + 45), class: `jog-seg ${big ? "outer" : "inner"}`,
        role: "button", tabindex: locked ? null : "0",
        "aria-label": `${label} ${sign > 0 ? "+" : "−"}${jogStep(big)} mm`,
      });
      press(seg, () => jog(axis, sign * jogStep(big)));
      svg.append(seg);
    }
    const [x, y] = polar((R[1] + R[2]) / 2, deg);
    svg.append(sv("text", { x, y, class: "axis" }, label));
  }
  // step sizes on the diagonals, as on the touchscreen
  for (const [deg, sign] of [[-45, "+"], [135, "−"]]) {
    for (const big of [false, true]) {
      const [x, y] = polar(big ? (R[1] + R[2]) / 2 + 4 : (R[0] + R[1]) / 2, deg);
      svg.append(sv("text", { x, y, class: "step" }, `${sign}${jogStep(big)}`));
    }
  }
  const hub = sv("g", { class: "jog-home", role: "button", tabindex: locked ? null : "0", "aria-label": t("Home all axes") },
    sv("circle", { cx: 110, cy: 110, r: R[0] - 5 }),
    sv("path", { d: ICONS.home, transform: "translate(95 95) scale(1.25)" }));
  press(hub, home);
  svg.append(hub);
  return svg;
}

function positionText(s) {
  const parts = [];
  if (s.position) parts.push(...["X", "Y", "Z"].map((a, i) => h("span", {}, `${a} `, h("b", {}, s.position[i].toFixed(1)))));
  if (s.motion && s.homed !== undefined && s.position && s.homed !== "xyz") parts.push(h("span", { class: "chip off" }, t("not homed")));
  return parts;
}

function filamentStrip(s) {
  // Printers that store material and colour per slot (Creator 5, Bambu AMS): a tile opens the dialog while the printer is idle
  const pick = s.can_set_slots && !motionLock(s, false) && PANEL.act;
  return h("div", { class: "fil-strip", id: "dev-filaments" }, s.filaments.map((f) => {
    const [material, ...rest] = (f.material || "").split(" ");
    const empty = f.present === false || !f.material;
    return h(pick ? "button" : "div", { class: "fil-tile" + (empty ? " empty" : "") + (s.active_tool && f.label === s.active_tool ? " active" : ""),
      title: [f.label, f.vendor, f.material].filter(Boolean).join(" · "),
      type: pick ? "button" : null, onclick: pick ? () => slotDialog(s, f) : null },
      h("small", {}, slotTag(f)),
      h("div", { class: "fil-body", style: f.color && !empty ? `--fil:${fillOf(f)};--fil-ink:${inkOf(f)}` : "" }, material || "?"),
      h("small", { class: "muted" }, f.remaining !== null && f.remaining !== undefined ? `${f.remaining} %` : rest.join(" ")));
  }));
}

function buildPanel(s, act) {
  const ctl = s.can_control !== false && S.access !== "read";
  const lock = motionLock(s);
  PANEL.lock = lock;
  const quiet = (action, params) => act(action, params, "", true)();
  const nozzle = activeNozzle(s);
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle");

  // The panel is built once and then only updated: a dialog opened from it reads the printer as it is now
  const live = () => S.states[s.id] || s;
  const row = (ico, label, value, onclick, disabled, valueAttrs = {}) => h("button", { class: "dev-row", type: "button", onclick, disabled },
    ico, h("span", {}, h("small", {}, label), h("b", valueAttrs, value)), h("i", { class: "chev", "aria-hidden": "true" }, "›"));
  const info = (ico, label, value, id) => h("div", { class: "dev-row" }, ico,      // a value to read, no button
    h("span", {}, h("small", {}, label), h("b", { id }, value)));
  const sensor = (x) => h("div", { class: "dev-row" }, heaterIcon(x),     // a plain sensor is no button
    h("span", {}, h("small", {}, x.label), h("b", { "data-temp": x.id }, tempText(x))));
  const readouts = h("div", { class: "dev-list" },
    s.heaters.map((x) => (x.settable ? row(heaterIcon(x), x.label, tempText(x), () => keypad(x, act), !ctl, { "data-temp": x.id }) : sensor(x))),
    s.fans.length ? row(icon("fan"), t("Fans"), fanSummary(s), () => fanDialog(s, act), !ctl || !s.fans.some((f) => f.settable), { id: "dev-fans" }) : null,
    s.motion || s.can_speed ? row(icon("gauge"), t("Speed"), speedText(s), () => speedDialog(s, act), !ctl, { id: "dev-speed" }) : null,
    s.z_offset === null || s.z_offset === undefined ? null
      : row(icon("zoff"), t("Z offset"), `${fmtZ(s.z_offset)} mm`, () => zDialog(s), !ctl || !s.online, { id: "dev-z" }),
    s.auto_off ? row(icon("power"), t("Switch off after print"), autoOffText(s), () => autoOffDialog(s, act), !ctl, { id: "dev-auto-off" }) : null,
    s.flow_mm3s === null || s.flow_mm3s === undefined ? null : info(icon("flow"), t("Flow"), flowText(s), "dev-flow"),
    s.bed_mesh ? info(icon("mesh"), t("Bed flatness"), meshText(s), "dev-mesh") : null,
    s.host || s.kind === "moonraker" ? info(icon("chip"), t("Printer computer"), hostText(s), "dev-host") : null,
    s.ams?.length ? info(icon("drop"), t("AMS humidity"), amsText(s), "dev-ams") : null,
    s.purifier ? info(icon("fan"), t("Air purifier"), purifierText(s), "dev-purifier") : null,
    s.can_run_macros ? row(icon("macro"), t("Macros"), t("Choose …"), () => macroDialog(live(), act), !ctl || !!motionLock(s)) : null,
    hasCalibration(s) ? row(icon("calib"), t("Calibrate"), calibrationText(s), () => calibrationDialog(live(), act), !ctl, { id: "dev-cal" }) : null,
    s.can_manage_storage ? row(icon("sd"), t("Storage"), storageText(s), () => storageDialog(s), !s.online, { id: "dev-storage" })
      : s.disk_free_gb === null || s.disk_free_gb === undefined ? null : h("div", { class: "dev-row" }, icon("sd"),
        h("span", {}, h("small", {}, t("Storage")), h("b", { id: "dev-storage" }, storageText(s)))),
    s.light === null || s.light === undefined ? null : h("div", { class: "dev-row" }, icon("bulb"),
      h("span", {}, h("small", {}, t("Lighting")), h("b", { id: "dev-light-text" }, s.light ? t("on") : t("off"))),
      h("button", { class: "switch", type: "button", role: "switch", id: "dev-light", "aria-checked": String(!!s.light), "aria-label": t("Lighting"), disabled: !ctl,
        onclick: (e) => quiet("set_light", { on: e.currentTarget.getAttribute("aria-checked") !== "true" }) })));

  const steps = h("div", { class: "seg", role: "group", "aria-label": t("Step size") },
    [[false, "1 · 10 mm"], [true, "0.1 · 1 mm"]].map(([fine, label]) => h("button", { type: "button", "aria-pressed": String(PANEL.fine === fine),
      onclick: () => { PANEL.fine = fine; renderControl(); } }, label)));
  const zcol = h("div", { class: "z-col", role: "group", "aria-label": t("Z axis") }, h("small", {}, "Z"),
    [[1, true], [1, false], [-1, false], [-1, true]].map(([sign, big]) => h("button", { class: "z-btn", type: "button", disabled: !!lock,
      onclick: () => quiet("jog", { axis: "z", distance: sign * jogStep(big) }) }, `${sign > 0 ? "↑ +" : "↓ −"}${jogStep(big)}`)));
  const motion = s.motion ? h("div", { class: "dev-motion" },
    h("div", { class: "jog-wrap" },
      jogRing(!!lock, (axis, distance) => quiet("jog", { axis, distance }), act("home", {})), zcol),
    h("div", { class: "row dev-under" }, steps, h("span", { class: "facts", id: "dev-pos" }, positionText(s))),
    h("small", { class: "hint" }, t("↑ = more distance between nozzle and bed"))) : null;

  const extruder = s.motion && nozzle ? h("div", { class: "extruder" },
    nozzles.length > 1 ? h("div", { class: "head-chips" }, nozzles.map((x, i) => {
      const fil = s.filaments.find((f) => f.label === x.label);
      return h("button", { type: "button", class: "head-chip" + (x === nozzle ? " active" : ""), title: x.label, disabled: !ctl,
        style: fil && fil.color ? `--chip:${fillOf(fil)};--chip-ink:${inkOf(fil)}` : "", onclick: () => keypad(x, act) }, String(i + 1));
    })) : null,
    h("button", { class: "round-btn ex-btn", type: "button", "aria-label": t("Retract 10 mm"), title: t("Retract 10 mm"),
      onclick: () => act("extrude", { heater: nozzle.id, length: -10 })() }, "▲"),
    h("div", { class: "ex-body" }, icon("nozzle", "ico big"), h("small", {}, nozzle.label), h("b", { "data-temp": nozzle.id }, tempText(nozzle))),
    h("button", { class: "round-btn ex-btn", type: "button", "aria-label": t("Extrude 10 mm"), title: t("Extrude 10 mm"),
      onclick: () => act("extrude", { heater: nozzle.id, length: 10 })() }, "▼"),
    h("small", { class: "muted", id: "ex-hint" }),
    nozzles.length > 1 ? h("small", { class: "muted" }, t("Only the active head can extrude.")) : null) : null;

  PANEL.act = act;           // the filament strip is rebuilt on every update and opens its dialog with it
  return h("div", { class: "card device" },
    h("div", { class: "card-head" }, h("h3", {}, t("Device")), lock && s.motion ? h("span", { class: "chip off", title: lock }, t("Movement locked")) : null),
    h("div", { class: "device-grid" }, readouts, motion, extruder),
    s.filaments.length ? h("div", {}, h("h4", { class: "dev-sub" }, t("Filament")), filamentStrip(s),
      s.can_set_slots && !motionLock(s, false) ? h("small", { class: "muted" },
        s.kind === "bambu" || s.filaments.some((f) => /^(gate\d+|lane:)/.test(f.slot))
          ? t("Tap a slot to enter its filament on the printer.")
          : t("Tap a head to enter its filament on the printer.")) : null) : null,
    s.totals || s.print_hours ? h("p", { class: "muted dev-totals", id: "dev-totals" }, totalsText(s)) : null,
    lock && s.can_control !== false && s.motion ? h("p", { class: "muted dev-lock" }, lock) : null);
}

const fmtZ = (v) => (v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : "±"}${Math.abs(v).toFixed(2)}`);
const autoOffText = (s) => (s.auto_off && s.auto_off.on ? t("after {n} min", { n: s.auto_off.minutes }) : t("off"));
const fmtHours = (h) => Math.round(h).toLocaleString(locale());
const fmtDec = (v, digits) => v.toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
// The volume extruded right now (only while a print runs), the loaded bed mesh, the printer's own computer
const flowText = (s) => (ACTIVE.includes(s.status) && s.flow_mm3s !== null && s.flow_mm3s !== undefined
  ? t("{flow} mm³/s", { flow: fmtDec(s.flow_mm3s, 1) }) : "–");
const meshText = (s) => (s.bed_mesh ? t("{range} mm height difference ({points} points)",
  { range: fmtDec(s.bed_mesh.range_mm, 2), points: s.bed_mesh.points }) : "–");
// The humidity in each AMS with a sensor, and the drying time left where it dries
const amsText = (s) => (s.ams || []).map((u) => [
  t("{label}: {pct} % humidity", { label: u.label, pct: u.humidity_pct }),
  u.temp_c === null || u.temp_c === undefined ? null : `${fmtDec(u.temp_c, 1)} °C`,
  u.dry_min ? t("drying, {time} left", { time: fmtDur(u.dry_min * 60) }) : null,
].filter(Boolean).join(" · ")).join(" | ") || "–";
const purifierText = (s) => (s.purifier?.hours === null || s.purifier?.hours === undefined ? t("attached")
  : t("filter fan ran {h} h", { h: fmtDec(s.purifier.hours, 1) }));
// A fan AMPI cannot set: its speed, and the rpm where it has a tachometer
const fanInfo = (f) => `${Math.round((f.speed || 0) * 100)} %` + (f.rpm === null || f.rpm === undefined ? ""
  : ` · ${t("{rpm} rpm", { rpm: Math.round(f.rpm).toLocaleString(locale()) })}`);
const hostText = (s) => {
  const x = s.host || {};
  const parts = [x.cpu_temp === null || x.cpu_temp === undefined ? null : t("CPU {temp} °C", { temp: x.cpu_temp }),
    x.mem_free_pct === null || x.mem_free_pct === undefined ? null : t("{mem} % memory free", { mem: x.mem_free_pct })];
  return parts.filter(Boolean).join(" · ") || "–";
};
// The printer's own counters if it has them, otherwise the hours entered in the settings plus those AMPI recorded
const totalsText = (s) => (s.totals
  ? (s.totals.filament_m == null ? t("Printer total: {h} h of printing", { h: fmtHours(s.totals.print_h) })
    : t("Printer total: {m} m of filament, {h} h of printing", {
      m: Math.round(s.totals.filament_m).toLocaleString(locale()), h: fmtHours(s.totals.print_h) }))
  : t("Print hours: {h} h ({before} h entered, {ampi} h recorded by AMPI)", {
    h: fmtHours(s.print_hours.entered_h + s.print_hours.recorded_h), before: fmtHours(s.print_hours.entered_h),
    ampi: fmtHours(s.print_hours.recorded_h) }));

function updatePanel(s) {
  // Values change all the time; the layout only when the lock changes (and no dialog is open)
  if (motionLock(s) !== PANEL.lock && !$("#panel-dialog").open && $("#control .device")) return renderControl();
  for (const el of document.querySelectorAll("[data-temp]")) {
    const x = s.heaters.find((y) => y.id === el.dataset.temp);
    if (x) el.textContent = tempText(x);
  }
  for (const f of s.fans) {
    // Number and slider follow what the printer reports, so a value it did not take does not stay on screen;
    // only a slider that is being dragged right now is left alone
    const range = document.querySelector(`[data-fan-range="${CSS.escape(f.id)}"]`);
    if (range?.dataset.dragging) continue;
    const pct = Math.round((f.speed || 0) * 100);
    const el = document.querySelector(`[data-fan="${CSS.escape(f.id)}"]`);
    if (el) el.textContent = `${pct} %`;
    if (range) range.value = pct;
    const info = document.querySelector(`[data-fan-info="${CSS.escape(f.id)}"]`);
    if (info) info.textContent = fanInfo(f);
  }
  const set = (sel, text) => { const el = $(sel); if (el) el.textContent = text; };
  set("#dev-fans", fanSummary(s));
  set("#dev-speed", speedText(s));
  set("#dev-z", `${fmtZ(s.z_offset)} mm`);
  set("#z-now", `${fmtZ(s.z_offset)} mm`);
  set("#dev-auto-off", autoOffText(s));
  set("#dev-cal", calibrationText(s));
  if (s.totals || s.print_hours) set("#dev-totals", totalsText(s));
  set("#dev-flow", flowText(s));
  set("#dev-mesh", meshText(s));
  set("#dev-host", hostText(s));
  set("#dev-ams", amsText(s));
  set("#dev-purifier", purifierText(s));
  set("#dev-storage", storageText(s));
  set("#dev-light-text", s.light ? t("on") : t("off"));
  $("#dev-light")?.setAttribute("aria-checked", String(!!s.light));
  $("#dev-pos")?.replaceChildren(...positionText(s));
  $("#dev-filaments")?.replaceWith(filamentStrip(s));
  const nozzle = activeNozzle(s);
  const cold = !nozzle || nozzle.actual === null || nozzle.actual === undefined || nozzle.actual < 170;
  document.querySelectorAll(".ex-btn").forEach((b) => (b.disabled = !!motionLock(s) || cold));
  set("#ex-hint", cold ? t("Heat the nozzle to 170 °C to extrude.") : t("10 mm per press"));
}

/* Dialogs styled like the touchscreen pages */
$("#panel-dialog").addEventListener("click", (e) => {
  const d = e.currentTarget, r = d.getBoundingClientRect();     // a click on the backdrop closes it
  if (e.target === d && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) d.close();
});
function openPanelDialog(title, ...body) {
  const d = $("#panel-dialog");
  d.onkeydown = null;
  d.replaceChildren(h("div", { class: "pd-head" }, h("h2", {}, title),
    h("button", { type: "button", class: "ghost pd-close", "aria-label": t("Close"), onclick: () => d.close() }, "✕")), ...body);
  d.showModal();
  return d;
}

function keypad(heater, act) {
  const max = heater.kind === "bed" ? 130 : heater.kind === "chamber" ? 80 : 350;
  let value = "";
  const display = h("output", { class: "kp-display" });
  const show = () => (display.textContent = `${value || "–"} °C`);
  const press = (k) => {
    value = k === "del" ? value.slice(0, -1) : value.length < 3 ? (value + k).replace(/^0+(?=\d)/, "") : value;
    show();
  };
  const send = async (target) => {
    if (target > max) return toast(t("At most {max} °C.", { max }), "warn");
    $("#panel-dialog").close();
    await act("set_temperature", { heater: heater.id, target })();
  };
  const key = (label, k, cls = "") => h("button", { type: "button", class: `kp-key ${cls}`, onclick: () => press(k) }, label);
  show();
  const d = openPanelDialog(heater.label,
    h("div", { class: "kp" },
      h("div", { class: "kp-info" }, heaterIcon(heater), h("p", {}, t("Now"), " ", h("b", { "data-temp": heater.id }, tempText(heater))),
        h("p", { class: "muted" }, t(KP_HELP[heater.kind] || KP_HELP.nozzle))),
      h("div", { class: "kp-pad" }, display,
        h("div", { class: "kp-grid" }, ["1", "2", "3", "4", "5", "6", "7", "8", "9"].map((n) => key(n, n)),
          h("span"), key("0", "0"), key("⌫", "del", "kp-del")),
        h("div", { class: "row kp-actions" },
          h("button", { type: "button", class: "ghost", onclick: () => send(0) }, t("Switch off")),
          h("button", { type: "button", class: "primary", onclick: () => value && send(Number(value)) }, t("Confirm"))))));
  d.onkeydown = (e) => {
    if (/^\d$/.test(e.key)) press(e.key);
    else if (e.key === "Backspace") press("del");
    else if (e.key === "Enter" && value) { e.preventDefault(); send(Number(value)); }
  };
}

function fanDialog(s, act) {
  openPanelDialog(t("Fans"), h("div", { class: "fan-list" }, s.fans.filter((f) => f.settable).map((f) => {
    const pct = Math.round((f.speed || 0) * 100);
    const out = h("b", { "data-fan": f.id }, `${pct} %`);
    const setTo = (v) => { range.value = v; out.textContent = `${v} %`; act("set_fan", { fan: f.id, speed: v / 100 }, "", true)(); };
    const range = h("input", { type: "range", min: 0, max: 100, step: 10, value: pct, "aria-label": f.label, "data-fan-range": f.id,
      oninput: () => { range.dataset.dragging = "1"; out.textContent = `${range.value} %`; },
      onchange: () => { delete range.dataset.dragging; setTo(Number(range.value)); },
      onblur: () => delete range.dataset.dragging });       // let go on the old value: no change event
    return h("div", { class: "fan-item" }, icon("fan"), h("span", {}, f.label), out, range,
      h("div", { class: "seg" }, [0, 50, 100].map((v) => h("button", { type: "button", onclick: () => setTo(v) }, v ? `${v} %` : t("Off")))));
  }), s.fans.filter((f) => !f.settable).map((f) =>     // switched by the printer itself (Klipper [heater_fan])
    h("div", { class: "fan-item" }, icon("fan"), h("span", {}, f.label), h("b", { "data-fan-info": f.id }, fanInfo(f))))));
}

function speedDialog(s, act) {
  openPanelDialog(t("Speed"), h("div", { class: "modes" },
    SPEED_MODES.map(([level, label, pct]) => h("button", { type: "button", class: "mode" + (level === s.speed_level ? " selected" : ""),
      "aria-pressed": String(level === s.speed_level),
      onclick: async () => { $("#panel-dialog").close(); await act("set_speed", { level })(); } }, `${t(label)} (${pct} %)`)),
    h("p", { class: "muted" }, t("Standard is recommended. Sport and Ludicrous are faster but can cost print quality."))));
}

// Z offset in small steps. The dialog counts from its own target, so quick presses add up before the printer's
// next report; the server refuses steps that move too far from what the printer reports.
function zDialog(s) {
  let target = s.z_offset;
  const out = h("output", { class: "kp-display" });
  const show = () => (out.textContent = `${fmtZ(target)} mm`);
  const send = async (value) => {
    const next = Math.round(value * 100) / 100;
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/action`, { method: "POST", body: { action: "set_z_offset", params: { offset: next } } });
      target = next;
    } catch (e) {
      toast(e.message, "warn");
    }
    show();
  };
  show();
  openPanelDialog(t("Z offset"), h("div", { class: "zoff" },
    out,
    h("p", { class: "muted" }, t("The printer reports"), " ", h("b", { id: "z-now" }, `${fmtZ(s.z_offset)} mm`)),
    h("div", { class: "seg" }, [-0.05, -0.01, 0.01, 0.05].map((d) =>
      h("button", { type: "button", onclick: () => send(target + d) }, `${d > 0 ? "+" : "−"}${Math.abs(d).toFixed(2)}`))),
    h("button", { type: "button", class: "ghost", onclick: () => send(0) }, t("Back to 0")),
    h("p", { class: "muted" }, t("+ = more distance between nozzle and bed. Change it in small steps, best while the first layer prints."))));
}

function autoOffDialog(s, act) {
  const now = s.auto_off || { on: false, minutes: 0 };
  const choose = async (on, minutes) => { $("#panel-dialog").close(); await act("set_auto_off", { on, minutes })(); };
  const mode = (selected, label, on, minutes) => h("button", { type: "button", class: "mode" + (selected ? " selected" : ""),
    "aria-pressed": String(selected), onclick: () => choose(on, minutes) }, label);
  openPanelDialog(t("Switch off after print"), h("div", { class: "modes" },
    mode(!now.on, t("Stay on"), false, 0),
    [10, 30, 60].map((m) => mode(now.on && now.minutes === m, t("Switch off {n} min after the print", { n: m }), true, m)),
    h("p", { class: "muted" }, t("The printer switches itself off. AMPI then shows it as offline until it is switched on again."))));
}

// The printer's own macros (ADR 0005): listed when the dialog opens, each started after a confirmation
async function macroDialog(s, act) {
  const list = h("div", { class: "modes" }, h("p", { class: "muted" }, t("Loading …")));
  openPanelDialog(t("Macros"), list,
    h("p", { class: "muted" }, t("AMPI cannot see inside a macro: it may heat and move the printer.")));
  let macros;
  try {
    macros = await api(`/api/printers/${encodeURIComponent(s.id)}/macros`);
  } catch (e) {
    return list.replaceChildren(h("p", { class: "muted" }, e.message));
  }
  if (!macros.length) return list.replaceChildren(h("p", { class: "muted" }, t("The printer has no macros.")));
  list.replaceChildren(...macros.map((m) => h("button", { type: "button", class: "mode", onclick: async () => {
    $("#panel-dialog").close();
    await act("run_macro", { macro: m.id }, t("{name}: run the macro “{macro}”? It may heat and move the printer.", { name: s.name, macro: m.label }))();
  } }, m.label)));
}

// Calibrations the printer runs itself (ADR 0004): the routines it offers, the run in progress, the last result and
// the values AMPI saved (kept across restarts, with the filament a flow calibration measured)
const hasCalibration = (s) => !!((s.calibrations && s.calibrations.length) || s.calibration || s.calibration_result
  || (s.calibration_saved && s.calibration_saved.length));
const calibrationWhat = (c) => [c.label, c.target_label].filter(Boolean).join(" – ");
const calibrationDay = (ts) => new Date(ts * 1000).toLocaleDateString(locale(), { day: "numeric", month: "numeric", year: "numeric" });
const calibrationFilament = (f) => (f ? f.spool || [f.vendor, f.material].filter(Boolean).join(" ") : "");
function calibrationText(s) {
  const run = s.calibration, last = s.calibration_result, saved = (s.calibration_saved || [])[0];
  if (run) return t("running: {calibration}", { calibration: run.label });
  if (last) {
    const value = last.ok ? last.value || t("done") : t("failed");
    return last.applyable && !last.applied ? t("{value} – not kept yet", { value }) : value;
  }
  if (saved) return t("{target}: {value} · {date}", { target: saved.target_label || saved.label,
    value: saved.value || t("done"), date: calibrationDay(saved.at) });
  return t("{n} routines", { n: (s.calibrations || []).filter((c) => c.available).length });
}
// One saved or past result: what, the value (or why it failed), when and with which filament
function calibrationRow(c) {
  const f = c.filament;
  const facts = [calibrationDay(c.at), c.plate_label ? t("on {plate}", { plate: c.plate_label }) : "",
    calibrationFilament(f) ? t("measured with {filament}", { filament: calibrationFilament(f) }) : ""]
    .filter(Boolean).join(" · ");
  return h("li", {},
    f && f.color ? h("i", { class: "swatch", style: `background:${colorFill(f) || "transparent"}` }) : null,
    h("b", {}, calibrationWhat(c)), ": ", c.ok ? c.value || t("done") : `${t("failed")} – ${c.text || ""}`,
    c.ok && c.applyable && !c.applied ? h("span", { class: "chip" }, t("not kept on the printer")) : null,
    c.ok && c.text ? h("span", { class: "chip warn" }, c.text) : null,
    h("br"), h("small", { class: "muted" }, facts));
}
// The saved values, and every result (failed ones too) loaded when the list is opened
function calibrationSaved(s) {
  const saved = s.calibration_saved || [];
  const list = h("ul", {});
  const all = h("details", {}, h("summary", {}, t("All results")), list);
  all.addEventListener("toggle", async () => {
    if (!all.open || list.dataset.loaded) return;
    list.dataset.loaded = "1";
    fill(list, h("li", { class: "muted" }, t("Loading …")));
    try {
      const rows = await api(`/api/printers/${encodeURIComponent(s.id)}/calibrations`);
      fill(list, rows.length ? rows.map(calibrationRow) : h("li", { class: "muted" }, t("No results yet.")));
    } catch (e) {
      delete list.dataset.loaded;
      fill(list, h("li", { class: "muted" }, e.message));
    }
  });
  return h("div", { class: "cal-saved" },
    saved.length ? [h("small", {}, t("Saved values")), h("ul", {}, saved.map(calibrationRow))] : null, all);
}
function calibrationDialog(s, act) {
  const ctl = s.can_control !== false && S.access !== "read";
  const blocked = motionLock(s) || (s.preheat ? t("Preheating is running; stop it before calibrating.") : "");
  const run = s.calibration, last = s.calibration_result;
  const close = () => $("#panel-dialog").close();
  const parts = [];
  if (run) parts.push(h("p", { class: "cal-run" }, h("b", {}, t("running: {calibration}", {
    calibration: [run.label, run.target_label].filter(Boolean).join(" – ") })), run.text ? ` – ${run.text}` : ""));
  if (last) {
    // A result with rows (several targets) names each target in its own row: the heading names only the routine
    // and the plate, so no target and no value shows twice
    const rowList = Array.isArray(last.rows) && last.rows.length ? last.rows : null;
    const what = [last.label, rowList ? "" : last.target_label].filter(Boolean).join(" – ");
    const failed = (text) => text ? `${t("failed")} – ${text}` : t("failed");
    const keep = last.applyable && !last.applied && last.ok;
    const rows = rowList ? h("ul", {}, rowList.map((r) =>
      h("li", {}, `${r.target_label || r.target}: `, r.ok ? (r.value || t("done")) : failed(r.text),
        r.ok && r.text ? h("span", { class: "chip warn" }, r.text) : null))) : null;
    const kept = rowList ? rowList.filter((r) => r.ok).map((r) => `${r.target_label || r.target}: ${r.value || t("done")}`).join(" · ")
      : (last.value || "");
    parts.push(h("div", { class: "cal-result" },
      h("p", {}, h("small", {}, t("Last result")), h("br"), h("b", {}, what),
        rowList ? [last.plate_label ? ` ${t("on {plate}", { plate: last.plate_label })}` : "", last.ok ? "" : `: ${failed(last.text)}`]
          : [": ", last.ok ? (last.value || t("done")) : failed(last.text)],
        last.applied ? h("span", { class: "chip" }, t("kept")) : null), rows,
      keep ? h("button", { class: "plain", type: "button", disabled: !ctl || !!run,
        onclick: async () => { close(); await act("apply_calibration", {}, t("{name}: keep {value} from {calibration} on the printer?",
          { name: s.name, value: kept, calibration: what }))(); } }, rowList ? t("Keep results") : t("Keep result")) : null));
  }
  parts.push(calibrationSaved(s));
  for (const c of s.calibrations || []) {
    const multiBoxes = c.multi && c.targets && c.targets.length ? c.targets.map((x) => {
      const box = h("input", { type: "checkbox", value: x.id });
      return { id: x.id, label: x.label, box, control: h("label", { class: "check" }, box, h("span", {}, x.label)) };
    }) : null;
    const target = !c.multi && c.targets && c.targets.length > 1 ? h("select", { "aria-label": t("Target") },
      c.targets.map((x) => h("option", { value: x.id }, x.label))) : null;
    const plate = c.clear_plate ? h("input", { type: "checkbox" }) : null;
    const savedPlate = (s.calibration_saved || []).find((x) => x.kind === c.kind && x.plate);
    const plateChoice = c.plates && c.plates.length ? h("select", { "aria-label": t("Build plate") },
      c.plates.map((x) => h("option", { value: x.id, selected: x.id === (savedPlate ? savedPlate.plate : c.plate_default) }, x.label))) : null;
    const facts = [c.heats ? t("heats") : "", c.moves ? t("moves") : "", c.clear_plate ? t("uses the build plate") : "",
      c.minutes ? t("about {n} min", { n: c.minutes }) : ""].filter(Boolean).join(" · ");
    const start = h("button", { class: "plain", type: "button", disabled: true }, t("Start"));
    const updateStart = () => {
      start.disabled = !ctl || !c.available || !!blocked || !!run || (plate ? !plate.checked : false)
        || (multiBoxes ? !multiBoxes.some((x) => x.box.checked) : false);
    };
    if (plate) plate.addEventListener("change", updateStart);
    if (multiBoxes) multiBoxes.forEach((x) => x.box.addEventListener("change", updateStart));
    updateStart();
    start.addEventListener("click", async () => {
      const chosenList = multiBoxes ? c.targets.filter((x) => multiBoxes.some((b) => b.id === x.id && b.box.checked)) : null;
      const chosen = target ? c.targets.find((x) => x.id === target.value) : (c.targets || [])[0];
      const ids = chosenList ? chosenList.map((x) => x.id) : null;
      let what = [c.label, chosenList ? chosenList.map((x) => x.label).join(", ") : (chosen ? chosen.label : "")].filter(Boolean).join(" – ");
      if (plateChoice) {
        const plateLabel = c.plates.find((x) => x.id === plateChoice.value);
        if (plateLabel) what += ` ${t("on {plate}", { plate: plateLabel.label })}`;
      }
      close();
      const does = c.heats && c.moves ? t("The printer heats and moves.") : c.heats ? t("The printer heats; nothing moves.")
        : c.moves ? t("The printer moves.") : "";
      const question = [t("{name}: start {calibration}?", { name: s.name, calibration: what }), does,
        c.minutes ? t("It takes about {n} min.", { n: c.minutes }) : ""].filter(Boolean).join(" ");
      await act("calibrate", { kind: c.kind, target: ids ? ids.join(",") : (chosen ? chosen.id : ""), plate_clear: plate ? plate.checked : false,
        plate: plateChoice ? plateChoice.value : "" }, question)();
    });
    parts.push(h("div", { class: "cal-item" + (c.available ? "" : " off") },
      h("h4", {}, c.label), facts ? h("small", { class: "muted" }, facts) : null,
      c.note ? h("p", { class: "muted" }, c.note) : null,
      c.available ? h("div", { class: "row" }, multiBoxes ? multiBoxes.map((x) => x.control) : target,
        plateChoice ? h("label", { class: "check" }, h("span", {}, t("Build plate")), plateChoice) : null,
        plate ? h("label", { class: "check" }, plate, h("span", {}, t("The build plate is clear and empty"))) : null, start) : null));
  }
  if (blocked && !run) parts.push(h("p", { class: "muted" }, blocked));
  openPanelDialog(t("Calibrate"), h("div", { class: "cal-list" }, parts));
}

// A file of the printer's storage as a download: a quick look first, so a file that has gone or a printer that is off
// shows a message instead of a failed download; then the browser downloads it directly (with progress, any size)
async function downloadStored(pid, path) {
  const url = `/api/printers/${encodeURIComponent(pid)}/storage/download?path=${encodeURIComponent(path)}`;
  try {
    await api(`${url}&check=1`);
  } catch (e) {
    return toast(e.message, "warn");
  }
  const a = h("a", { href: url, download: path.split("/").pop() });
  document.body.append(a);
  a.click();
  a.remove();
}

const fmtSize = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toLocaleString(locale(), { maximumFractionDigits: 1 })} GB`
  : `${(bytes / 1e6).toLocaleString(locale(), { maximumFractionDigits: 1 })} MB`);
const storageText = (s) => (s.disk_free_gb === null || s.disk_free_gb === undefined ? t("Files on the printer")
  : t("{n} GB free", { n: s.disk_free_gb.toLocaleString(locale(), { maximumFractionDigits: 1 }) }));

// Files in the printer's storage: what takes room, which AMPI sent, and how AMPI tidies up by itself
function storageDialog(s) {
  const pid = encodeURIComponent(s.id);
  const write = S.access !== "read";
  const box = h("div", { class: "storage" });
  const d = openPanelDialog(t("Storage of {name}", { name: s.name }), box);

  async function saveRules(own, days) {
    try {
      await api(`/api/printers/${pid}/storage/settings`, { method: "PUT", body: { own_uploads: own.checked, cache_days: Number(days.value) } });
      toast(t("Saved."));
    } catch (e) {
      toast(e.message, "warn");
    }
  }

  async function load() {
    box.replaceChildren(h("p", { class: "muted" }, t("Reading the printer's storage …")));
    let data;
    try {
      data = await api(`/api/printers/${pid}/storage`);
    } catch (e) {
      return box.replaceChildren(h("p", { class: "muted" }, e.message));
    }
    if (!d.open) return;
    const chosen = new Map();                 // path → size
    const del = h("button", { type: "button", class: "danger", disabled: true, onclick: () => remove() }, t("Delete selected"));
    const tally = () => {
      const size = [...chosen.values()].reduce((a, b) => a + b, 0);
      del.disabled = !chosen.size;
      del.textContent = chosen.size ? t("Delete {n} file(s), {size}", { n: chosen.size, size: fmtSize(size) }) : t("Delete selected");
    };
    const pick = (f, on) => { if (on) chosen.set(f.path, f.size); else chosen.delete(f.path); };
    const folder = (dir) => {
      const boxes = [];
      const rows = dir.files.map((f) => {
        const cb = h("input", { type: "checkbox", disabled: !write || f.in_use, "aria-label": f.name,
          onchange: (e) => { pick(f, e.target.checked); tally(); } });
        boxes.push([cb, f]);
        return h("label", { class: "st-file" + (f.in_use ? " in-use" : "") }, cb,
          h("span", { class: "st-name", title: f.name }, f.name),
          f.own ? h("span", { class: "chip on" }, t("sent by AMPI")) : null,
          f.in_use ? h("span", { class: "chip warn" }, t("running print")) : null,
          h("small", { class: "muted" }, f.modified ? new Date(f.modified * 1000).toLocaleDateString(locale()) : "–"),
          h("small", { class: "st-size" }, fmtSize(f.size)),
          write ? h("button", { type: "button", class: "ghost st-get", title: t("Download"), "aria-label": t("Download {file}", { file: f.name }),
            onclick: (e) => { e.preventDefault(); downloadStored(s.id, f.path); } }, "⤓") : null);
      });
      const all = h("input", { type: "checkbox", disabled: !write || !dir.files.some((f) => !f.in_use),
        "aria-label": t("Select all in “{folder}”", { folder: dir.label }), onchange: (e) => {
          for (const [cb, f] of boxes) if (!cb.disabled) { cb.checked = e.target.checked; pick(f, cb.checked); }
          tally();
        } });
      return h("section", { class: "st-folder" },
        h("div", { class: "st-head" }, all, h("b", {}, dir.label),
          h("span", { class: "muted" }, t("{n} file(s) · {size}", { n: dir.files.length, size: fmtSize(dir.total) }))),
        dir.files.length ? h("div", { class: "st-files" }, rows) : h("p", { class: "muted" }, t("No files.")));
    };
    async function remove() {
      const n = chosen.size;
      if (!n || !(await confirmBox(t("Delete {n} file(s) on {name}? They cannot be restored.", { n, name: s.name }), t("Delete")))) return;
      try {
        const res = await api(`/api/printers/${pid}/storage/delete`, { method: "POST", body: { paths: [...chosen.keys()] } });
        toast(t("{n} file(s) deleted.", { n: res.deleted.length }));
      } catch (e) {
        toast(e.message, "warn");
      }
      if (d.open) load();
    }
    const total = data.folders.reduce((a, dir) => a + dir.total, 0);
    const own = h("input", { type: "checkbox", checked: data.settings.own_uploads, disabled: !write, onchange: () => saveRules(own, days) });
    const choices = [...new Set([0, 7, 14, 30, 60, 90, data.settings.cache_days])].sort((a, b) => a - b);
    const days = h("select", { disabled: !write, onchange: () => saveRules(own, days) },
      choices.map((n) => h("option", { value: n, selected: n === data.settings.cache_days }, n ? t("older than {n} days", { n }) : t("keep"))));
    fill(box,
      h("p", { class: "muted" }, data.free_gb === null || data.free_gb === undefined
        ? t("These folders hold {size}. The printer does not report how much room is left on its card.", { size: fmtSize(total) })
        : t("These folders hold {size}; {free} GB free.", { size: fmtSize(total), free: data.free_gb })),
      ...data.folders.map(folder),
      write ? h("div", { class: "row kp-actions" }, del) : h("p", { class: "muted" }, t("Deleting needs the full access token.")),
      h("h4", { class: "dev-sub" }, t("Tidy up automatically")),
      h("div", { class: "field check" }, own, h("label", { for: own.id = `fld-${++fieldHelpSeq}` }, h("span", {}, t("Delete a file AMPI sent once its print has finished")))),
      data.cache_folder ? h("div", { class: "field" }, labeledField(t("Delete files in the cache"), days)) : null,
      h("p", { class: "muted" }, t("Bambu Studio leaves every print it sends in the cache. AMPI looks every 6 hours, never during a print, and keeps files without a date and those of the running print.")));
  }
  load();
}

// Material and colour of a head or tray as the printer stores them: only its own materials, and its palette colours
// unless it takes any colour (any_color: Bambu AMS)
async function slotDialog(s, f) {
  let choices;
  try {
    choices = await api(`/api/printers/${encodeURIComponent(s.id)}/slots`);
  } catch (e) {
    return toast(e.message, "warn");
  }
  const slot = choices.slots.find((x) => x.slot === f.slot) || { material: "", color: "", spool: "" };
  let color = slot.color;
  const material = h("select", { "aria-label": t("Material") }, h("option", { value: "" }, t("choose …")),
    choices.materials.map((m) => h("option", { value: m, selected: m === slot.material }, m)));
  const swatches = h("div", { class: "pal-swatches", role: "radiogroup", "aria-label": t("Colour") }, choices.colors.map((c) =>
    h("button", { type: "button", class: "pal-swatch", role: "radio", "aria-checked": String(c.hex === color), title: c.name, "aria-label": c.name,
      style: `--sw:${c.hex}`, onclick: (e) => {
        color = c.hex;
        if (own) own.value = c.hex.toLowerCase();
        swatches.querySelectorAll(".pal-swatch").forEach((b) => b.setAttribute("aria-checked", String(b === e.currentTarget)));
      } })));
  const own = choices.any_color ? h("input", { type: "color", value: (color || "#ffffff").toLowerCase(), "aria-label": t("Other colour"),
    oninput: (e) => {
      color = e.target.value.toUpperCase();
      swatches.querySelectorAll(".pal-swatch").forEach((b) => b.setAttribute("aria-checked", "false"));
    } }) : null;
  const save = async () => {
    if (!material.value || !color) return toast(t("Choose a material and a colour."), "warn");
    $("#panel-dialog").close();
    toast(t("Entering it on the printer and reading it back …"));
    await PANEL.act("set_slot", { slot: f.slot, material: material.value, color })();
  };
  openPanelDialog(t("Filament at {slot}", { slot: f.label }), h("div", { class: "slot-form" },
    h("p", { class: "muted" }, slot.spool ? t("Proposed from the spool “{spool}” of the filament library.", { spool: slot.spool })
      : t("Proposed from what the printer shows now.")),
    h("label", {}, t("Material"), material),
    h("div", {}, h("small", {}, t("Colour")), swatches),
    own ? h("label", { class: "slot-own" }, t("Other colour"), own) : null,
    h("p", { class: "muted" }, choices.note || (choices.any_color
      ? t("The printer stores these materials with Bambu's generic profile and any colour, and confirms the change.")
      : t("The printer only stores its own materials and these {n} colours. AMPI checks afterwards whether it took them.", { n: choices.colors.length }))),
    h("div", { class: "row kp-actions" }, h("button", { type: "button", class: "primary", onclick: save }, t("Enter on the printer")))));
}

/* ---------- G-code check ---------- */
const G = { file: null, report: null, busy: false, reportFile: null };   // reportFile: the local file the report is of
const VERDICT = { ok: ["No issues found", "ok"], warnung: ["Printable – review the warnings", "warn"], fehler: ["Do not print like this", "bad"] };
const LEVEL = { fehler: "Error", warnung: "Warning", hinweis: "Note" };
const COST_LABELS = { filament: "Filament", electricity: "Electricity", machine: "Machine (depreciation)", wear: "Wear parts", ai: "AI monitoring", failure: "Misprint allowance", labour: "Labour", packaging: "Packaging", shipping: "Shipping", setup: "Setup fee" };
const COST_SOURCES = { spool: "Spool price", list: "Price list", default: "Default price" };
const CURRENCY_CODES = ["EUR", "USD", "GBP", "CHF", "PLN", "CZK", "DKK", "SEK", "NOK", "JPY", "CAD", "AUD", "CNY"];   // = cost_presets.CURRENCIES
const PER_PIECE = ["filament", "electricity", "machine", "wear", "ai", "failure"];                                // = costs.PER_PIECE
const ROUND_STEPS = [0, 0.01, 0.05, 0.1, 0.5, 1, 5, 10];                                                             // = costs.ROUNDING_STEPS

// An amount in a currency, as the browser's language writes it (JPY without decimals); digits for small rates
function fmtMoney(amount, currency, digits) {
  const opts = { style: "currency", currency };
  if (digits !== undefined) Object.assign(opts, { minimumFractionDigits: 2, maximumFractionDigits: digits });
  try {
    return new Intl.NumberFormat(locale(), opts).format(amount ?? 0);
  } catch {
    return `${(amount ?? 0).toFixed(2)} ${currency}`;
  }
}

// A day such as "2026-12-16" as the browser's language writes it
const fmtDay = (iso) => (iso ? new Date(`${iso}T12:00:00`).toLocaleDateString(locale()) : "?");

// How a cost position came about, from the numbers the server sends with it; a per-piece position of several
// pieces ends with "× 3 pieces"
function costDetail(p, c) {
  const detail = costDetailOne(p, c.currency, c.positions.some((x) => x.key === "ai"));
  return c.quantity > 1 && PER_PIECE.includes(p.key) && detail ? `${detail} × ${t("{count} pieces", { count: c.quantity })}` : detail;
}

function costDetailOne(p, cur, withAi) {
  const num = (n) => (n ?? 0).toLocaleString(locale());
  switch (p.key) {
    case "filament": return t("{grams} g", { grams: num(p.grams) });
    case "electricity": return t("{watts} W × {hours} h × {rate}/kWh", { watts: num(p.watts), hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "machine": return t("{hours} h × {rate}/h", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "wear": return p.factor > 1
      ? t("{hours} h × {rate}/h × {factor} (abrasive filament)", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4), factor: num(p.factor) })
      : t("{hours} h × {rate}/h", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "ai": return t("{checks} checks × {rate}", { checks: num(p.checks), rate: fmtMoney(p.rate, cur, 4) });
    case "failure": return withAi
      ? t("{pct} % of filament, energy, machine, wear and AI", { pct: num(p.pct) })
      : t("{pct} % of filament, energy, machine and wear", { pct: num(p.pct) });
    case "labour": return t("{minutes} min × {rate}/h", { minutes: num(p.minutes), rate: fmtMoney(p.rate, cur) });
    default: return "";
  }
}

// Print costs of the checked file (server: ampi/costs.py). Quantity, markup and the shown currency ask the server
// again with the same report; every price comes from Settings → Print costs.
function costCard(r) {
  if (!r.cost) return null;
  const c = r.cost;
  const cur = c.currency;
  const box = h("div", { class: "card cost-card" });
  const quantity = h("input", { type: "number", min: "1", step: "1", value: c.quantity });
  const markup = h("input", { type: "number", min: "0", step: "1", value: c.markup_pct });
  const currencies = (c.currencies || [c.settings_currency, cur]).filter((x, i, a) => x && a.indexOf(x) === i);
  const currency = h("select", {}, currencies.map((x) => h("option", { value: x, selected: x === cur }, x)));
  const again = async () => {
    try {
      r.cost = await api("/api/costs/estimate", { method: "POST", body: {
        report: { ...r, thumbnail: null, findings: [], settings: {} },
        quantity: Math.max(1, Number(quantity.value) || 1), currency: currency.value,
        overrides: { markup_pct: Math.max(0, Number(markup.value) || 0) } } });
      box.replaceWith(costCard(r));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  for (const el of [quantity, markup, currency]) el.addEventListener("change", again);

  const line = (label, detail, amount, cls = "") => h("tr", { class: cls },
    h("td", {}, label), h("td", { class: "muted" }, detail || ""), h("td", { class: "num" }, fmtMoney(amount, cur)));
  const rows = [
    ...c.positions.map((p) => line(t(COST_LABELS[p.key] || p.key), costDetail(p, c), p.amount)),
    line(t("Cost price"), "", c.cost, "sum"),
    line(t("Markup"), `${c.markup_pct.toLocaleString(locale())} %`, c.markup),
    c.minimum_applied ? line(t("Minimum price"), t("net, per order"), c.minimum) : null,
    line(t("Net"), "", c.net, "sum"),
    c.small_business ? null : line(t("VAT"), `${c.vat_pct.toLocaleString(locale())} %`, c.vat),
    line(t("Gross"), c.quantity > 1 ? t("{count} pieces", { count: c.quantity }) : "", c.gross, "total"),
    c.quantity > 1 ? line(t("per piece"), "", c.per_piece) : null,
  ].filter(Boolean);
  const filaments = c.filaments.map((f) => h("li", {},
    t("Filament {n}: {type} · {grams} g × {price}/kg ({source})", { n: f.index + 1, type: f.type || "?", grams: f.grams.toLocaleString(locale()), price: fmtMoney(f.per_kg, cur), source: t(COST_SOURCES[f.source] || f.source) })));
  box.replaceChildren(...[                 // replaceChildren would write a null as the text "null"
    h("div", { class: "card-head" }, h("h3", {}, t("Print costs")), h("span", { class: "cost-total" }, fmtMoney(c.gross, cur))),
    h("div", { class: "row cost-controls" },
      h("label", {}, h("span", {}, t("Quantity")), quantity),
      h("label", {}, h("span", {}, t("Markup (%)")), markup),
      h("label", {}, h("span", {}, t("Currency")), currency)),
    h("table", { class: "cost-table" }, h("tbody", {}, rows)),
    c.small_business ? h("p", { class: "hint" }, t("No VAT shown: small business (e.g. § 19 UStG).")) : null,
    filaments.length ? h("ul", { class: "cost-filaments hint" }, filaments) : null,
    c.slicer_cost ? h("p", { class: "hint" }, t("The slicer puts the filament at {amount} (in the currency of its filament profiles).", { amount: c.slicer_cost.toLocaleString(locale(), { minimumFractionDigits: 2 }) })) : null,
    cur !== c.settings_currency ? h("p", { class: "hint" }, t("Converted from {from} with the rates of {date}.", { from: c.settings_currency, date: fmtDay(c.rates_date) })) : null,
    c.notes.length ? h("ul", { class: "findings" }, c.notes.map((n) => h("li", { class: "hinweis" }, n))) : null,
    h("div", { class: "row" },
      h("small", { class: "hint" }, c.printer.custom ? t("Printer values: your own.") : t("Printer values: researched for {model}.", { model: c.printer.name || t("an unknown printer") })),
      h("button", { class: "plain", type: "button", onclick: () => openCostSettings() }, t("Edit prices")))].filter(Boolean));
  return box;
}

// Settings → Print costs, scrolled into view
function openCostSettings() {
  switchTab("settings");
  setTimeout(() => { const el = $("#settings-costs"); if (el) el.scrollIntoView({ behavior: "smooth" }); }, 300);
}

function renderGcodeInput() {
  const sel = $("#gcode-printer");
  const keep = sel.value || S.controlId || "";
  sel.replaceChildren(h("option", { value: "" }, t("no specific printer")),
    ...Object.values(S.states).map((s) => h("option", { value: s.id, selected: s.id === keep }, s.name)));
  $("#gcode-run").disabled = !G.file || G.busy;
}
function setGcodeFile(f) {
  G.file = f || null;
  $("#gcode-name").textContent = f ? `${f.name} · ${(f.size / 1048576).toFixed(1)} MB` : "";
  renderGcodeInput();
}
$("#gcode-file").addEventListener("change", (e) => setGcodeFile(e.target.files[0]));
{
  const zone = $("#tab-gcode");
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drop"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("drop"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("drop");
    if (e.dataTransfer.files[0]) setGcodeFile(e.dataTransfer.files[0]);
  });
}
$("#gcode-run").addEventListener("click", () => {
  if (!G.file) return;
  const printer = $("#gcode-printer").value;
  G.reportFile = G.file;
  runGcodeCheck(G.file.name, () => api(`/api/gcode/analyze?name=${encodeURIComponent(G.file.name)}&printer=${encodeURIComponent(printer)}`,
    { method: "POST", body: G.file }));
});
async function checkRemote(pid, file) {
  switchTab("gcode");
  $("#gcode-printer").value = pid;
  G.reportFile = { name: file, stored: true };   // on the printer: Bambu and the U1 print it from there
  await runGcodeCheck(file, () => api(`/api/printers/${encodeURIComponent(pid)}/files/analyze`, { method: "POST", body: { file } }));
}
async function runGcodeCheck(label, call) {
  G.busy = true;
  renderGcodeInput();
  $("#gcode-result").replaceChildren(h("div", { class: "card" }, h("p", { class: "muted" }, t("Checking {file} …", { file: shortFile(label) }))));
  try {
    G.report = await call();
    renderGcodeReport();
  } catch (e) {
    $("#gcode-result").replaceChildren(h("div", { class: "card" }, h("div", { class: "notice bad" }, e.message)));
  } finally {
    G.busy = false;
    renderGcodeInput();
  }
}

function renderGcodeReport() {
  const r = G.report;
  const [vText, vClass] = VERDICT[r.verdict] || [r.verdict, ""];
  const bed = [r.bed_temp !== null && r.bed_temp !== undefined ? `${Math.round(r.bed_temp)} °C` : "", r.bed_type].filter(Boolean).join(" · ");
  const facts = [
    [t("Slicer"), r.slicer], [t("Printer profile"), r.printer_profile || r.printer_model], [t("Print profile"), r.print_profile],
    [t("Plate"), r.plates.length > 1 ? t("{plate} of {count} (the first one is checked)", { plate: r.plate, count: r.plates.length }) : ""],
    [t("Print time"), r.time_s ? fmtDur(r.time_s) : ""],
    [t("Layers"), r.layers ? t("{layers} × {height} mm, first {first} mm", { layers: r.layers, height: r.layer_height ?? "?", first: r.first_layer_height ?? "?" }) : ""],
    [t("Height"), r.max_z ? `${r.max_z} mm` : ""], [t("Bed"), bed],
    [t("Supports"), r.support === null || r.support === undefined ? "" : r.support ? t("yes ({type})", { type: r.support_type || "?" }) : t("no")],
    [t("Infill, walls"), [r.infill, r.walls ? t("{count} walls", { count: r.walls }) : ""].filter(Boolean).join(" · ")],
    [t("Objects"), r.objects.length || ""], [t("Filament changes"), r.filament_changes || ""],
    [t("Purging and prime tower"), r.waste_g ? t("{waste} g of {total} g", { waste: r.waste_g, total: Math.round(r.tools.reduce((sum, x) => sum + (x.used_g || 0), 0) * 10) / 10 }) : ""],
    [t("Checked for"), r.target || t("no specific printer")],
    [t("Analysis"), t("{seconds} s, {lines} lines", { seconds: r.seconds, lines: r.lines.toLocaleString(locale()) })],
  ].filter(([, v]) => v !== "" && v !== null && v !== undefined);

  const tools = r.tools.map((x) => h("div", { class: "tool-row" },
    h("i", { class: "swatch", style: `background:${colorFill(x) || "transparent"}` }),
    h("b", {}, `${x.label}: ${x.type || "?"}`),
    h("span", { class: "muted" }, [x.vendor, x.profile].filter(Boolean).join(" · ")),
    h("span", {}, `${x.used_m} m · ${x.used_g ?? "?"} g`),
    x.waste_g ? h("span", { class: "muted" }, t("of which {grams} g purging and prime tower", { grams: x.waste_g })) : null,
    h("span", {}, x.temp_max !== null ? `${Math.round(x.temp_min)}${x.temp_min !== x.temp_max ? "–" + Math.round(x.temp_max) : ""} °C` : t("no temperature")),
    h("span", {}, x.flow_limit ? t("up to {flow} mm³/s (limit {limit})", { flow: x.flow_max, limit: x.flow_limit }) : t("up to {flow} mm³/s", { flow: x.flow_max }))));

  const review = h("div", { class: "review" });
  const reviewBtn = h("button", { class: "plain", type: "button" }, t("Ask the AI for a review"));
  reviewBtn.addEventListener("click", async () => {
    reviewBtn.disabled = true;
    review.replaceChildren(h("p", { class: "muted" }, t("The AI is reading the report … (a local model can take a minute)")));
    try {
      const res = await api("/api/gcode/review", { method: "POST", body: { ...r, thumbnail: null } });
      review.replaceChildren(h("div", { class: "review-text" }, res.text), h("small", { class: "via" }, t("AI: {provider}", { provider: res.provider })));
    } catch (e) {
      review.replaceChildren(h("div", { class: "notice bad" }, e.message));
    } finally {
      reviewBtn.disabled = false;
    }
  });

  $("#gcode-result").replaceChildren(...[h("div", { class: "card gcode-report" },
    h("div", { class: "card-head" }, h("h3", {}, shortFile(r.file)), h("span", { class: `verdict ${vClass}` }, t(vText))),
    h("div", { class: "gcode-top" },
      r.thumbnail ? h("img", { class: "thumb", src: r.thumbnail, alt: t("Slicer preview") }) : null,
      h("dl", { class: "facts-list" }, facts.map(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))]))),
    h("h4", {}, t("Findings")),
    r.findings.length
      ? h("ul", { class: "findings" }, r.findings.map((f) => h("li", { class: f.level }, h("b", {}, t(LEVEL[f.level] || f.level)), " ", f.text)))
      : h("p", {}, t("None – the file looks good.")),
    h("h4", {}, t("Filaments")),
    tools.length ? tools : h("p", { class: "muted" }, t("No extrusion found.")),
    h("div", { class: "row" }, reviewBtn), review), costCard(r), sendCard(r, G.reportFile)].filter(Boolean));   // never pass null
}

// Sends the checked file to the printer it was checked for and, if wanted, prints it. On a material station each
// filament of a .3mf goes to a chosen slot (the printer's own default: filament 1 → slot 1 …).
// file: the local file the report is of, or { name, stored: true } for a file on the printer. Bambu printers and the
// Snapmaker U1 get a card for a stored file (its start takes the AMS slots or the heads); the others print stored files
// with "Print" in the controls.
function sendCard(r, file) {
  const s = S.states[r.printer_id];
  const u1 = !!s && s.kind === "moonraker" && s.model === "u1";
  if (!s || !file || (file.stored && s.kind !== "bambu" && !u1)) return null;
  // Sending switched off on purpose (e.g. FlashForge until a firmware question is settled): say why instead
  if (!s.can_upload) return s.upload_note ? h("div", { class: "notice" }, s.upload_note) : null;
  const stored = !!file.stored;
  const is3mf = /\.3mf$/i.test(file.name);
  // FlashForge and Snapmaker U1: heads 1–4 (sent as numbers); Bambu: AMS trays and the external spool (slot ids).
  // The U1 prints G-code and takes the head assignment with the start; the others take it for sliced 3MF files only.
  // Other Klipper printers and RepRapFirmware print G-code as sliced: no choice, bed levelling is up to the slicer's
  // start G-code.
  const gcodeOnly = s.kind === "moonraker" || s.kind === "reprap";
  const asSliced = gcodeOnly && !u1;
  const heads = s.kind === "flashforge" || u1;
  const choosable = u1 ? !is3mf : !gcodeOnly && is3mf;
  const slots = heads ? (s.filaments || []).filter((f) => /^\d+$/.test(f.slot)) : (s.filaments || []);
  const valueOf = (f) => (heads ? String(Number(f.slot) + 1) : f.slot);
  const base = (m) => String(m || "").toUpperCase().split(/[\s_-]/)[0];
  const choice = {};
  // The head the slicer gave each filament (filament_map), else head n for filament n
  const ownHead = (tool) => (Number.isInteger(tool.head) && tool.head >= 0 ? tool.head : tool.index);
  const proposed = (tool) => (r.slot_proposal || {})[String(tool.index)] || (heads ? String(ownHead(tool) + 1) : "");
  const remapped = r.tools.filter((tool) => ownHead(tool) !== tool.index);
  const plain = u1 && is3mf
    ? t("The Snapmaker U1 prints G-code files: export the plate as .gcode in the slicer.")
    : gcodeOnly
    ? (is3mf ? t("This printer prints G-code files: export the plate as .gcode in the slicer.")
      : t("The printer prints the file as sliced: filament 1 with tool T0, filament 2 with T1 and so on. Bed levelling is part of the slicer's start G-code."))
    : !heads
    ? t("Bambu printers print sliced 3MF files: in Bambu Studio or OrcaSlicer, export the plate as a sliced file (.gcode.3mf).")
    : remapped.length
      ? t("Plain G-code: AMPI cannot send a head assignment. The slicer assigned: {list}. To choose the heads, send a .3mf file.",
        { list: remapped.map((tool) => t("{filament} → head {n}", { filament: tool.label, n: ownHead(tool) + 1 })).join(", ") })
      : t("Plain G-code: the printer prints filament 1 with head 1, filament 2 with head 2 and so on. To choose the heads, send a .3mf file.");
  const rows = !choosable
    ? [h("p", { class: "muted" }, plain)]
    : r.tools.map((tool) => {
      const want = proposed(tool);
      const fits = slots.some((f) => valueOf(f) === want);
      const sel = h("select", { "aria-label": heads ? t("Head for {filament}", { filament: tool.label }) : t("Slot for {filament}", { filament: tool.label }) },
        fits ? null : h("option", { value: "", selected: true }, heads ? t("choose a head") : t("choose a slot")),
        slots.map((f) => h("option", { value: valueOf(f), disabled: f.present === false, selected: valueOf(f) === want },
          `${f.label} · ${f.material || t("empty")}`)));
      const swatch = h("i", { class: "swatch" });
      const note = h("span", { class: "muted" });
      const update = () => {
        const f = slots.find((x) => valueOf(x) === sel.value);
        if (sel.value) choice[tool.index] = heads ? Number(sel.value) : sel.value;
        else delete choice[tool.index];
        swatch.style.background = f ? fillOf(f) : "transparent";
        note.textContent = !(f && tool.type && f.material && base(f.material) !== base(tool.type)) ? ""
          : heads ? t("Different material: the file expects {file}, the head holds {head}.", { file: tool.type, head: f.material })
            : t("Different material: the file expects {file}, the slot holds {slot}.", { file: tool.type, slot: f.material });
      };
      sel.addEventListener("change", update);
      update();
      return h("div", { class: "tool-row" }, h("i", { class: "swatch", style: `background:${colorFill(tool) || "transparent"}` }),
        h("b", {}, `${tool.label}: ${tool.type || "?"}`), h("span", {}, "→"), sel, swatch, note);
    });
  const startBox = h("input", { type: "checkbox", checked: true });
  const levelBox = h("input", { type: "checkbox", checked: true });     // measuring the bed is the safe default
  // The printer's own flow dynamics calibration at the start (U1, Bambu X1/A1 mini, Creator 5): off, as in the slicers,
  // because it makes every start a few minutes longer
  const flowBox = h("input", { type: "checkbox" });
  const flow = () => (s.can_flow_cali && flowBox.checked ? "1" : "0");
  const btn = h("button", { type: "button" });
  const caption = () => { btn.textContent = stored ? t("Print") : startBox.checked ? t("Send and print") : t("Send only"); };
  startBox.addEventListener("change", caption);
  caption();
  const ready = s.online && !["printing", "paused", "busy"].includes(s.status);
  const sendable = ready && (gcodeOnly ? !is3mf : is3mf || heads);   // Bambu: sliced 3MF only; Klipper, RRF: G-code
  btn.disabled = !sendable;
  const send = async (force) => {
    const pid = encodeURIComponent(r.printer_id);
    const q = new URLSearchParams({ name: file.name, start: startBox.checked ? "1" : "0", leveling: levelBox.checked ? "1" : "0",
      flow_cali: flow(), force: force ? "1" : "0", mapping: JSON.stringify(choosable ? choice : {}) });
    btn.disabled = true;
    toast(stored ? t("Checking the file before printing …") : t("Sending {file} to {printer} …", { file: shortFile(file.name), printer: s.name }));
    try {
      // A stored file: the same check and slot mapping as a sent one, started where it lies
      const res = stored
        ? await api(`/api/printers/${pid}/action`, { method: "POST", body: { action: "start_print",
          params: { file: file.name, mapping: choice, leveling: levelBox.checked, flow_cali: flow() === "1", force } } })
        : await api(`/api/printers/${pid}/send?${q}`, { method: "POST", body: file });
      toast(res.message);
    } catch (e) {
      if (e.code === "unchecked" && startBox.checked && !force
          && await confirmBox(t("AMPI could not check this file. Print it anyway?"), t("Print anyway"))) {
        return send(true);
      }
      if (e.code === "thermal_warning" && stored && !force
          && await confirmBox(`${e.message} ${t("Accept the thermal risk and continue?")}`, t("Accept and continue"))) {
        try {
          const res = await api(`/api/printers/${pid}/action`, { method: "POST", body: { action: "start_print",
            params: { file: file.name, mapping: choice, leveling: levelBox.checked, flow_cali: flow() === "1" },
            accept_thermal_risk: true } });
          toast(res.message);
          return;
        } catch (err) { toast(err.message, "warn"); }
      }
      // The check found errors: only a person can decide to print anyway
      if (e.code === "gcode_check" && (stored || startBox.checked) && !force
          && await confirmBox(`${e.message} ${t("Print anyway, without the check?")}`, t("Print anyway"))) {
        return send(true);
      }
      toast(e.message, "warn");
    } finally {
      btn.disabled = false;
    }
  };
  btn.addEventListener("click", async () => {
    const vars = { file: shortFile(file.name), printer: s.name };
    const ask = stored ? t("{name}: print “{file}” now?", { name: s.name, file: shortFile(file.name) })
      : startBox.checked ? t("Send {file} to {printer} and start the print?", vars) : t("Send {file} to {printer}?", vars);
    if (await confirmBox(ask, btn.textContent)) send(false);
  });
  // Print queue: the same file, head or slot choice, bed measuring and flow calibration, printed as often as wanted, one
  // plate at a time.
  // Allowed while the printer prints: the entry just waits for its turn.
  const copies = h("input", { type: "number", min: 1, max: 999, value: 1, class: "q-copies", "aria-label": t("Copies") });
  const reference = h("input", { type: "text", maxlength: 100, class: "q-reference", "aria-label": t("Reference"),
    placeholder: t("Reference, e.g. an order number (optional)") });
  const queueBtn = h("button", { type: "button", class: "plain", disabled: !(s.online && (gcodeOnly ? !is3mf : is3mf || heads)) }, t("Add to queue"));
  queueBtn.addEventListener("click", async () => {
    const q = new URLSearchParams({ name: file.name, copies: copies.value || "1", leveling: levelBox.checked ? "1" : "0",
      flow_cali: flow(), reference: reference.value, mapping: JSON.stringify(choosable ? choice : {}) });
    queueBtn.disabled = true;
    try {
      const res = await api(`/api/printers/${encodeURIComponent(r.printer_id)}/queue?${q}`, { method: "POST", body: file });
      toast(res.message);
    } catch (e) {
      toast(e.message, "warn");
    } finally {
      queueBtn.disabled = false;
    }
  });
  return h("div", { class: "card send-card" },
    h("h3", {}, stored ? t("Print from the storage of {printer}", { printer: s.name }) : t("Send to {printer}", { printer: s.name })),
    choosable && r.tools.length ? h("p", { class: "muted" }, heads ? t("Choose the head that prints each filament of the file.")
      : t("Choose the AMS slot or the external spool for each filament of the file.")) : null,
    rows,
    stored ? null : h("label", { class: "check" }, startBox, h("span", {}, t("Start the print right away"))),
    asSliced ? null : h("label", { class: "check" }, levelBox, h("span", {}, t("Measure the bed before printing"))),
    s.can_flow_cali ? h("label", { class: "check", title: t("The printer measures the pressure advance of each filament it prints; the start takes a few minutes longer.") },
      flowBox, h("span", {}, t("Calibrate the flow dynamics before printing"))) : null,
    ready ? null : h("div", { class: "notice" }, t("{printer} is not ready: it is printing, busy or offline.", { printer: s.name })),
    // Sending as a supervised test (FlashForge): what to watch for; the queue waits until the test is over
    s.upload_trial && s.upload_note ? h("div", { class: "notice" }, s.upload_note) : null,
    h("div", { class: "row" }, btn),
    stored || s.upload_trial ? null : h("div", { class: "queue-add" }, h("h4", { class: "dev-sub" }, t("Print queue")),
      h("div", { class: "row" }, h("label", { class: "q-count" }, h("span", {}, t("Copies")), copies), reference, queueBtn),
      h("small", { class: "muted" }, t("Queued copies print one after the other: after each print, clear the plate and press “Plate clear”."))));
}

/* ---------- Assistant ---------- */
// The answers of a question of the assistant (ask_user), under its latest answer only: 🟢 recommended, 🟡 to check,
// 🔴 declining. A tap sends the answer as the next message; "own answer" puts the cursor into the input.
const CHOICE_MARK = { recommended: "🟢", check: "🟡", reject: "🔴", neutral: "" };
function choiceButtons(choices) {
  const pick = (e, text) => {       // a double tap must not answer twice: lock the group before the answer goes out
    e.currentTarget.closest(".choices").querySelectorAll("button").forEach((b) => { b.disabled = true; });
    sendChat(text);
  };
  const options = (choices.options || []).map((o) => h("button", { type: "button", class: `choice ${o.kind}`,
    onclick: (e) => pick(e, o.label) },
  CHOICE_MARK[o.kind] ? `${CHOICE_MARK[o.kind]} ${o.label}` : o.label,
  o.kind === "recommended" ? h("small", {}, ` · ${t("recommended")}`) : null));
  const own = h("button", { type: "button", class: "choice own", onclick: () => {
    const input = $("#chat-input");
    input.dataset.placeholder = input.dataset.placeholder || input.placeholder;
    input.placeholder = t("Your own answer …");
    input.focus();
  } }, `✏️ ${t("Own answer")}`);
  return h("div", { class: "choices", role: "group", "aria-label": choices.question || t("Answers") }, options, own);
}

// Prompt suggestions that fit the printers right now: shown in an empty chat, later behind "💡 Suggestions"
let chatIdeas = false;
function chatSuggestions() {
  const all = Object.values(S.states || {}).filter((s) => s.online);
  const busy = all.find((s) => ["printing", "paused"].includes(s.status));
  const idle = all.find((s) => s.motion && s.can_control !== false && !["printing", "paused", "busy"].includes(s.status));
  const lights = all.filter((s) => typeof s.light === "boolean");
  const out = [];
  if (busy) {
    out.push(t("How long until the print on {printer} is done?", { printer: busy.name }));
    if (busy.camera) out.push(t("How does the print on {printer} look on the camera?", { printer: busy.name }));
  }
  if (lights.length) out.push(lights.some((s) => s.light) ? t("Switch all lights off") : t("Switch all lights on"));
  if (idle) out.push(t("Home {printer}", { printer: idle.name }));
  out.push(t("Which filaments are loaded?"));
  if (idle) out.push(t("Preheat {printer} for PLA", { printer: idle.name }));
  out.push(t("What is in the print queue?"));
  return out.slice(0, 6);
}
function renderSuggest() {
  const ready = !!S.client.ai_ready;
  const show = ready && (!S.chat.length || chatIdeas);
  const toggle = $("#chat-ideas");
  toggle.hidden = !ready || !S.chat.length;
  toggle.setAttribute("aria-pressed", String(chatIdeas));
  $("#chat-suggest").hidden = !show;
  if (!show) return;
  $("#chat-suggest").replaceChildren(...chatSuggestions().map((text) => h("button", { type: "button", class: "suggest",
    onclick: (e) => {
      if (e.currentTarget.disabled) return;
      $("#chat-suggest").querySelectorAll("button").forEach((b) => { b.disabled = true; });
      chatIdeas = false;
      sendChat(text);
    } }, text)));
}
$("#chat-ideas").addEventListener("click", () => { chatIdeas = !chatIdeas; renderSuggest(); });

// Cards under an answer of the assistant. Setup cards (propose_printer_setup) are the setup assistant's: the access
// code goes from the card straight to /api/setup/printer and never into the chat. They stay usable under older answers.
const CHAT_SETUP = {};
function chatSetupCards(m) {
  return h("div", { class: "chat-cards" }, m.setup.map((f) => setupPrinterCard(f, { cards: CHAT_SETUP,
    rerender: renderChat, root: $("#chat-log") })));
}
// A GitHub draft (draft_issue): AMPI sends nothing; the user copies it, downloads the report and opens GitHub
function chatIssueCard(issue) {
  // without a clipboard, copyText selects this part: title and text, nothing else of the card
  const draft = h("div", { class: "setup-wide" }, h("div", { class: "setup-card-name" }, issue.title),
    h("pre", { class: "issue-body" }, issue.body));
  const text = `${issue.title}\n\n${issue.body}`;
  const copy = h("button", { type: "button", class: "primary", onclick: () => copyText(text, draft, copy, t("Copy text")) },
    t("Copy text"));
  return h("div", { class: "chat-cards" }, h("div", { class: "setup-card issue-card" },
    h("div", { class: "muted setup-wide" }, t("Draft for GitHub")), draft,
    h("div", { class: "row setup-wide" }, copy,
      issue.printer ? h("a", { class: "button ghost", href: `/api/printers/${encodeURIComponent(issue.printer)}/report`,
        download: "" }, t("Download anonymous report")) : null,
      h("a", { class: "button ghost", href: issue.url, target: "_blank", rel: "noopener noreferrer" }, t("Open GitHub"))),
    h("p", { class: "setup-small setup-wide" },
      t("AMPI sends nothing. Copy the text, open GitHub, paste it there and attach the report if you like."))));
}

function renderChat() {
  const log = $("#chat-log");
  renderAmpiChat();
  renderSuggest();
  if (!S.chat.length) {
    log.replaceChildren(h("div", { class: "chat-hello" }, ampiFigure("wave", 84),
      h("p", {}, t("Hi, I am Ampi. Ask me about your printers or let me do something, e.g. “How long until the print is done?” or “Pause the print”. I only carry out actions after you confirm them."))));
    return;
  }
  // Camera images the assistant looked at (look_at_camera) come with its answer; a tap opens the full image
  const pics = (m) => (m.images || []).map((name) => {
    const src = `/api/images/${encodeURIComponent(name)}`;
    return imageLink(src, t("Camera image"), "chat-image", h("img", { src, alt: t("Camera image"), loading: "lazy" }));
  });
  const last = S.chat[S.chat.length - 1];
  log.replaceChildren(...S.chat.map((m) => {
    const bubble = h("div", { class: `bubble ${m.role}` + (m.ok === false ? " failed" : "") }, m.text, pics(m),
      m.role === "assistant" && m.provider ? h("small", { class: "via" }, m.provider) : null);
    if (m.role !== "assistant") return bubble;
    const row = h("div", { class: "chat-row" }, ampiFigure(m.ok === false ? "bad" : "ok", 34, { face: true, label: false }), bubble);
    const cards = [m.setup && m.setup.length ? chatSetupCards(m) : null, m.issue ? chatIssueCard(m.issue) : null];
    // Only the latest answer keeps its buttons: once anything follows, the question is answered or overtaken
    const choices = m === last && m.choices ? choiceButtons(m.choices) : null;
    return choices || cards.some(Boolean) ? h("div", { class: "chat-ask" }, row, cards, choices) : row;
  }));
  if (S.tab === "assistant" || S.drawer) log.lastElementChild.scrollIntoView({ block: "end" });
}

/* The assistant on every tab: a round button opens the chat of the Assistant tab in a side panel (on a phone a
   sheet from below). It is the same chat – moved, not copied – so messages, confirmations and input stay one. */
const chatBox = $("#tab-assistant .chat");
function renderFab() {
  const on = !!S.client.ai_ready && S.tab !== "assistant";      // only with an AI that is really on
  const fab = $("#chat-fab");
  fab.hidden = !on || !!S.drawer;
  fab.querySelector(".dot").hidden = !(S.unread || S.pending.length);
  if (!on && S.drawer) closeDrawer();
}
function openDrawer() {
  $("#chat-drawer").append(chatBox);
  $("#chat-drawer").hidden = false;
  S.drawer = true;
  S.unread = false;
  renderFab();
  renderChat();
  $("#chat-input").focus();
}
function closeDrawer() {
  $("#tab-assistant").append(chatBox);
  $("#chat-drawer").hidden = true;
  S.drawer = false;
  renderFab();
}
$("#chat-fab").addEventListener("click", openDrawer);
$("#chat-drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && S.drawer && !document.querySelector("dialog[open]")) closeDrawer();
});

// The server tells the seconds left, not a time: a clock that is off on this device changes nothing
const undoEntries = (list) => (list || []).map((u) => ({ ...u, until: Date.now() + u.left * 1000 }));
let undoTimer = 0;
function undoCards() {
  const now = Date.now();
  const open = S.undo.filter((u) => u.until > now);
  clearTimeout(undoTimer);           // the button goes when its time is up
  if (open.length) undoTimer = setTimeout(renderPending, Math.min(...open.map((u) => u.until)) - now + 500);
  return open.map((u) => h("div", { class: "pending-card undo-card" },
    h("span", {}, h("b", {}, t("Changed:")), " ", u.text),
    h("button", { class: "ghost", onclick: async (e) => {
      const button = e.currentTarget;
      button.disabled = true;          // one tap, one undo
      try {
        toast((await api(`/api/undo/${u.id}`, { method: "POST" })).message);
      } catch (err) {
        toast(err.message, "warn");
        button.disabled = false;       // e.g. AMPI was not reachable: try again
      }
    } }, t("Undo"))));
}

function renderPending() {
  $("#pending").replaceChildren(...undoCards(), ...S.pending.map((p) => h("div", { class: "pending-card" },
    h("span", {}, h("b", {}, t("Confirm:")), " ", p.description),
    h("div", { class: "row" },
      h("button", { class: "ghost", onclick: () => api(`/api/pending/${p.id}/reject`, { method: "POST" }).catch((e) => toast(e.message, "warn")) }, t("No")),
      h("button", { class: "primary", onclick: async () => {
        try {
          toast((await api(`/api/pending/${p.id}/confirm`, { method: "POST" })).message);
        } catch (e) {
          toast(e.message, "warn");
        }
      } }, t("Yes, do it"))))));
  if (S.pending.length > lastPendingCount && S.tab !== "assistant") toast(t("An action is waiting for your confirmation (Assistant)."), "warn");
  lastPendingCount = S.pending.length;
}

function resetChatPlaceholder() {     // after "own answer": back to the usual hint, however the turn ended
  const input = $("#chat-input");
  if (input.dataset.placeholder) input.placeholder = input.dataset.placeholder;
}
async function sendChat(text) {
  text = (text || "").trim();
  if (!text) return;
  resetChatPlaceholder();
  $("#chat-busy").hidden = false;
  renderAmpiChat();
  try {
    await api("/api/chat", { method: "POST", body: { text, speak: true } });
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    $("#chat-busy").hidden = true;
    renderAmpiChat();
  }
}
$("#chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#chat-input");
  const text = input.value;
  input.value = "";
  sendChat(text);
});
$("#chat-reset").addEventListener("click", () => {
  resetChatPlaceholder();
  api("/api/chat/reset", { method: "POST" }).catch((e) => toast(e.message, "warn"));
});

/* ---------- Speech output ---------- */
const sayQueue = [];
let saying = false;
// Announcements this device did not play: switched off here (some devices stay silent on purpose, so only the
// button shows it), or blocked by the browser until the page is tapped (then a toast, and the last two minutes
// are played after the tap). Before, both went unnoticed: the server had announced, the device stayed silent.
const missedSay = { count: 0, reason: "", replay: [] };
const REPLAY_MS = 120000;
function renderSound() {
  const b = $("#sound-toggle");
  const n = missedSay.count;
  b.textContent = (S.sound ? t("Sound here: on") : t("Sound here: off")) + (n ? ` · ${n}` : "");
  b.setAttribute("aria-pressed", String(S.sound));
  b.setAttribute("aria-label", t("Mute or unmute announcements on this device"));
  b.classList.toggle("missed", n > 0);
  b.title = !n ? t("Mute or unmute announcements on this device. Which events are announced is set under Settings → Announcements & voice.")
    : missedSay.reason === "blocked" ? t("The browser blocked {n} announcement(s). Tap anywhere on the page to allow sound.", { n })
    : t("{n} announcement(s) were not played because “Sound here” is off on this device. Tap to switch them on.", { n });
}

/* ---------- The “?” help texts: one tooltip layer for the whole page ----------
   Every field of the settings has a small “?” button (see helpBits). Its text is read from its aria-controls span
   and shown in one fixed layer, because the tables and fieldsets would cut an absolutely placed tip off.
   Hover opens it after a moment and closes it 150 ms after the pointer left; click, tap, Enter and Space toggle it;
   Esc, a click outside, scrolling and resizing close it. One tip is open at a time. */
const tipLayer = h("div", { id: "tip-layer", role: "tooltip", "aria-hidden": "true" });
document.body.append(tipLayer);
const openTip = { btn: null, timer: 0 };       // the button whose tip is open, and the pending hover timer
function tipText(btn) {
  const span = document.getElementById(btn.getAttribute("aria-controls") || "");
  return span ? span.textContent : "";
}
function closeTip() {
  clearTimeout(openTip.timer);
  openTip.timer = 0;
  if (openTip.btn) openTip.btn.setAttribute("aria-expanded", "false");
  openTip.btn = null;
  tipLayer.setAttribute("aria-hidden", "true");
  tipLayer.textContent = "";
  tipLayer.classList.remove("show");
}
function placeTip() {
  const btn = openTip.btn;
  if (!btn) return;
  const r = btn.getBoundingClientRect();
  const pad = 8;
  const w = tipLayer.offsetWidth;
  const hgt = tipLayer.offsetHeight;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  let left = r.left + r.width / 2 - w / 2;
  left = Math.max(pad, Math.min(left, vw - w - pad));
  let top = r.bottom + 6;
  if (top + hgt > vh - pad) top = Math.max(pad, r.top - hgt - 6);   // no room below: above the button
  tipLayer.style.left = `${Math.round(left)}px`;
  tipLayer.style.top = `${Math.round(top)}px`;
}
function showTip(btn) {
  if (openTip.btn === btn && tipLayer.classList.contains("show")) return;
  closeTip();
  const text = tipText(btn);
  if (!text) return;
  openTip.btn = btn;
  tipLayer.textContent = text;
  tipLayer.classList.add("show");
  tipLayer.setAttribute("aria-hidden", "false");
  btn.setAttribute("aria-expanded", "true");
  placeTip();
}
// A hover opens the tip once the pointer rests on the button, a click at once
function hoverTip(btn, delay = 150) {
  if (openTip.btn === btn) return;
  clearTimeout(openTip.timer);
  openTip.timer = setTimeout(() => showTip(btn), delay);
}
function leaveTip(btn) {
  clearTimeout(openTip.timer);
  openTip.timer = 0;
  if (openTip.btn === btn) {
    openTip.timer = setTimeout(() => {
      openTip.timer = 0;
      if (openTip.btn === btn) closeTip();
    }, 150);
  }
}
document.addEventListener("mouseover", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn && btn !== openTip.btn) hoverTip(btn);
});
document.addEventListener("mouseout", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn) leaveTip(btn);
});
document.addEventListener("click", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn) {
    e.preventDefault();
    if (openTip.btn === btn) closeTip();
    else showTip(btn);
    return;
  }
  if (openTip.btn) closeTip();                 // a click anywhere else closes the tip
});
document.addEventListener("keydown", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn && (e.key === "Enter" || e.key === " ")) {   // same as the click, without the page scrolling
    e.preventDefault();
    if (openTip.btn === btn) closeTip();
    else showTip(btn);
    return;
  }
  if (openTip.btn) closeTip();                 // Tab away or Esc: both close the tip (the focus stays where it is)
});
window.addEventListener("scroll", () => { if (openTip.btn) closeTip(); }, true);
window.addEventListener("resize", () => { if (openTip.btn) closeTip(); });

function noteMissed(reason, m) {
  if (m.kind === "chat") return;              // a reply read aloud is in the chat anyway
  missedSay.count += 1;
  missedSay.reason = reason;
  if (reason === "blocked") {
    missedSay.replay.push({ m, at: Date.now() });
    // after the event's own toast, which shows the same text
    if (missedSay.replay.length === 1) {
      setTimeout(() => toast(t("The browser blocked an announcement. Tap anywhere on the page so AMPI may play sound."), "warn"), 5500);
    }
  }
  renderSound();
}
function clearMissed() {
  missedSay.count = 0;
  missedSay.reason = "";
  missedSay.replay = [];
  renderSound();
}
// The first tap or key after a blocked announcement allows sound: play what is still recent
function replayMissed() {
  if (missedSay.reason !== "blocked") return;
  const recent = missedSay.replay.filter((x) => Date.now() - x.at < REPLAY_MS).map((x) => x.m);
  clearMissed();
  if (!S.sound || !recent.length) return;
  unlockAudio();                               // inside the gesture, for iOS
  sayQueue.push(...recent);
  if (!saying) drainSay();
}
document.addEventListener("pointerdown", replayMissed, true);
document.addEventListener("keydown", replayMissed, true);
const SILENT_WAV = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
function unlockAudio() {
  // iOS only allows audio and speech after they were started once inside a tap.
  new Audio(SILENT_WAV).play().catch(() => {});
  if ("speechSynthesis" in window) {
    speechSynthesis.getVoices();
    speechSynthesis.speak(new SpeechSynthesisUtterance(""));
  }
}
$("#sound-toggle").addEventListener("click", () => {
  S.sound = !S.sound;
  localStorage.setItem("ampi-sound", S.sound ? "1" : "0");
  clearMissed();
  if (S.sound) {
    unlockAudio();
    toast(t("Sound is on here in this browser."));
  } else {
    sayQueue.length = 0;
    if ("speechSynthesis" in window) speechSynthesis.cancel();
  }
});

function speak(m) {
  if (!S.sound) return noteMissed("off", m);
  sayQueue.push(m);
  if (!saying) drainSay();
}
async function drainSay() {
  saying = true;
  while (sayQueue.length) {
    const m = sayQueue.shift();
    try {
      const played = m.audio ? await playAudio(m.audio) : await speakBrowser(m.text);
      if (played === "blocked") noteMissed("blocked", m);
    } catch (e) {
      console.warn("Announcement failed", e);
    }
  }
  saying = false;
}
function playAudio(url) {
  return new Promise((resolve) => {
    const a = new Audio(url);
    a.onended = () => resolve("ok");
    a.onerror = () => resolve("error");
    a.play().catch((e) => resolve(e && e.name === "NotAllowedError" ? "blocked" : "error"));
  });
}
/* Browser voice: chosen per device (every device has its own voices) and stored only there.
   Automatic choice: natural/neural voices first, then voices that run locally; network voices such as
   "Google Deutsch" last – they stream from a server and stutter or stop on longer texts. */
const VOICE_KEY = "ampi-voice";
function voiceScore(v) {
  const name = v.name || "";
  return (/natural|neural|premium|enhanced/i.test(name) ? 4 : 0) + (v.localService ? 2 : 0)
    - (/^google/i.test(name) ? 3 : 0) + (v.default ? 0.5 : 0);
}
function langVoices() {
  if (!("speechSynthesis" in window)) return [];
  return speechSynthesis.getVoices().filter((v) => (v.lang || "").toLowerCase().startsWith(I18N.lang))
    .sort((a, b) => voiceScore(b) - voiceScore(a));
}
function pickVoice() {
  const voices = langVoices();
  const wanted = localStorage.getItem(VOICE_KEY) || S.client.browser_voice || "";
  return voices.find((v) => v.name === wanted) || voices[0] || null;
}
async function speakBrowser(text) {
  if (!("speechSynthesis" in window) || !text) return "ok";
  // Sentence by sentence: long utterances stall or break off in several browsers
  const parts = String(text).match(/[^.!?]+[.!?]*\s*/g) || [String(text)];
  for (const part of parts) {
    if (await speakSentence(part.trim()) === "blocked") return "blocked";
  }
  return "ok";
}
function speakSentence(text) {
  return new Promise((resolve) => {
    if (!text) return resolve("ok");
    const u = new SpeechSynthesisUtterance(text);
    u.lang = I18N.lang === "de" ? "de-DE" : "en-US";
    const v = pickVoice();
    if (v) {
      u.voice = v;
      u.lang = v.lang;
    }
    u.onend = () => resolve("ok");
    u.onerror = (e) => resolve(e && e.error === "not-allowed" ? "blocked" : "error");
    speechSynthesis.speak(u);
    setTimeout(() => resolve("ok"), 30000);
  });
}

/* ---------- Microphone ---------- */
const mic = { active: false, rec: null, recognition: null };
$("#mic").addEventListener("click", () => (mic.active ? stopMic() : startMic()));

function setMic(mode) {
  const b = $("#mic");
  b.classList.toggle("recording", mode === "recording");
  b.classList.toggle("working", mode === "working");
}

async function startMic() {
  const provider = S.client.stt_provider || "browser";
  if (provider === "browser") {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return toast(t("This browser has no speech recognition. Choose a server provider under Settings → Speech recognition."), "warn");
    const r = new SR();
    const lang = S.client.stt_language || I18N.lang;
    r.lang = lang.includes("-") ? lang : lang === "en" ? "en-US" : `${lang}-${lang.toUpperCase()}`;
    r.interimResults = false;
    r.onresult = (e) => handleSpoken(e.results[0][0].transcript);
    r.onerror = (e) => e.error !== "no-speech" && toast(t("Speech recognition: {error}", { error: e.error }), "warn");
    r.onend = () => {
      mic.active = false;
      mic.recognition = null;
      setMic("idle");
    };
    mic.recognition = r;
    mic.active = true;
    setMic("recording");
    r.start();
    return;
  }
  if (!window.isSecureContext || !navigator.mediaDevices) {
    return toast(t("The microphone only works over HTTPS or on localhost."), "warn");
  }
  // Create the audio context inside the tap: iOS keeps it suspended if it is created after an await.
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    await ctx.resume();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const rec = { stream, ctx, src, proc, chunks: [], spoke: false };
    const started = performance.now();
    let lastVoice = started;
    proc.onaudioprocess = (e) => {
      const data = e.inputBuffer.getChannelData(0);
      rec.chunks.push(new Float32Array(data));
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
      const now = performance.now();
      if (Math.sqrt(sum / data.length) > 0.02) {
        rec.spoke = true;
        lastVoice = now;
      }
      // Stop automatically: pause after speaking, maximum length, or silence at the start
      if ((rec.spoke && now - lastVoice > 1600) || now - started > 30000 || (!rec.spoke && now - started > 8000)) stopMic();
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    mic.rec = rec;
    mic.active = true;
    setMic("recording");
  } catch (e) {
    ctx.close().catch(() => {});
    toast(t("Microphone not available: {error}", { error: e.message }), "warn");
  }
}

async function stopMic() {
  mic.active = false;
  if (mic.recognition) {
    mic.recognition.stop();
    return;
  }
  const rec = mic.rec;
  if (!rec) return;
  mic.rec = null;
  rec.proc.onaudioprocess = null;
  rec.proc.disconnect();
  rec.src.disconnect();
  rec.stream.getTracks().forEach((x) => x.stop());
  const rate = rec.ctx.sampleRate;
  await rec.ctx.close();
  if (!rec.spoke) {
    setMic("idle");
    return toast(t("I didn't hear anything."));
  }
  setMic("working");
  try {
    const wav = encodeWav(downsample(mergeChunks(rec.chunks), rate, 16000), 16000);
    const r = await api("/api/stt", { method: "POST", body: new Blob([wav], { type: "audio/wav" }) });
    if (r.text) handleSpoken(r.text);
    else toast(t("I didn't understand that."));
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    setMic("idle");
  }
}

function handleSpoken(text) {
  toast(t("Heard: “{text}”", { text }));
  sendChat(text);
}
function mergeChunks(chunks) {
  const out = new Float32Array(chunks.reduce((a, c) => a + c.length, 0));
  let o = 0;
  for (const c of chunks) {
    out.set(c, o);
    o += c.length;
  }
  return out;
}
function downsample(buf, from, to) {
  if (from === to) return buf;
  const ratio = from / to, len = Math.floor(buf.length / ratio), out = new Float32Array(len);
  for (let i = 0; i < len; i++) {
    const start = Math.floor(i * ratio), end = Math.min(buf.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += buf[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}
function encodeWav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
  const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data");
  v.setUint32(40, samples.length * 2, true);
  let o = 44;
  for (const s of samples) {
    const c = Math.max(-1, Math.min(1, s));
    v.setInt16(o, c < 0 ? c * 0x8000 : c * 0x7fff, true);
    o += 2;
  }
  return buf;
}

/* ---------- Maintenance & statistics ---------- */
// Job results are stored as fixed codes in jobs.jsonl (see records.RESULTS); show them in the UI language
const JOB_RESULTS = { fertig: "Finished", abgebrochen: "Cancelled", Fehler: "Failed", unbekannt: "Unknown" };

/* The AI watcher's report on a finished print: its assessment with suggestions, the image from the end and the
   figures it is based on (duration, layers, temperatures, events). */
async function openReport(uid) {
  let r;
  try {
    r = await api(`/api/jobs/${encodeURIComponent(uid)}/report`);
  } catch (e) {
    toast(e.message, "warn");
    return;
  }
  const sm = r.summary || {};
  const layers = sm.layers || {};
  const facts = [
    [t("Result"), t(JOB_RESULTS[r.result] || r.result || "–")],
    [t("Duration"), sm.duration_min !== null && sm.duration_min !== undefined ? fmtDur(sm.duration_min * 60) : "–"],
    sm.slicer_estimate_min ? [t("Estimated"), fmtDur(sm.slicer_estimate_min * 60)] : null,
    sm.paused_min ? [t("Paused"), fmtDur(sm.paused_min * 60)] : null,
    layers.median_s ? [t("Layer time"), t("median {median} s, longest {longest} s", { median: layers.median_s, longest: layers.longest_s })] : null,
    sm.image_checks && sm.image_checks.count ? [t("Image checks"), String(sm.image_checks.count)] : null,
  ].filter(Boolean);
  const temps = Object.entries(sm.temperatures || {}).map(([heater, x]) => h("li", {},
    t("{heater}: target {target} °C, on average {mean} °C off, at most {largest} °C", { heater, target: x.target_c, mean: x.mean_deviation_c, largest: x.largest_deviation_c })));
  const during = sm.events_during_print || [];
  // The printer's saved calibrations when the print ended: value, age and the filament they were measured with
  const cals = (sm.calibrations || []).map((c) => h("li", {},
    `${[c.routine, c.target].filter(Boolean).join(" – ")}: ${c.value || t("done")}`, " ",
    h("small", { class: "muted" }, [c.days_ago === 0 ? t("today") : c.days_ago === 1 ? t("yesterday")
      : t("{n} days ago", { n: c.days_ago }), c.measured_with ? t("measured with {filament}", { filament: c.measured_with }) : ""]
      .filter(Boolean).join(" · "))));
  openPanelDialog(t("Report: {file}", { file: sm.file || shortFile(r.file) }), h("div", { class: "report" },
    h("p", { class: "muted" }, [r.printer, r.ended ? fmtDate(r.ended) : ""].filter(Boolean).join(" · ")),
    r.image ? imageLink(`/api/images/${encodeURIComponent(r.image)}`, t("Camera image at the end of the print"), "report-image-link",
      h("img", { class: "report-image", src: `/api/images/${encodeURIComponent(r.image)}`, alt: t("Camera image at the end of the print") })) : null,
    h("div", { class: "report-text" }, r.text || ""),
    r.provider ? h("small", { class: "via" }, r.provider) : null,
    h("dl", { class: "report-facts" }, facts.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    temps.length ? [h("h4", { class: "dev-sub" }, t("Temperatures")), h("ul", {}, temps)] : null,
    cals.length ? [h("h4", { class: "dev-sub" }, t("Calibration")), h("ul", {}, cals)] : null,
    during.length ? [h("h4", { class: "dev-sub" }, t("During the print")), h("ul", {}, during.map((x) => h("li", {}, x)))] : null));
}
const tile = (label, value) => h("div", { class: "tile" }, h("small", {}, label), h("strong", {}, String(value)));
function itemText(it) {
  const p = [];
  if (it.interval_h) p.push(t("{done} of {interval} print hours", { done: it.hours_since, interval: it.interval_h }));
  if (it.interval_days) p.push(t("{done} of {interval} days", { done: Math.round(it.days_since), interval: it.interval_days }));
  return p.join(" · ") + (it.due ? ` – ${t("due")}` : "");
}

async function renderCare() {
  const box = $("#care");
  box.replaceChildren(h("p", { class: "muted" }, t("Loading …")));
  try {
    const [maint, stats] = await Promise.all([api("/api/maintenance"), api("/api/stats")]);
    const parts = Object.entries(maint).map(([pid, m]) => {
      const x = stats.totals[pid] || {};
      return h("div", { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, m.name), h("span", { class: "badge" }, t("{hours} h recorded", { hours: m.print_hours }))),
        h("div", { class: "tiles" }, tile(t("Prints"), x.jobs ?? 0),
          tile(t("Success rate"), x.success_rate !== null && x.success_rate !== undefined ? `${x.success_rate} %` : "–"),
          tile(t("Print hours"), x.hours ?? 0), tile(t("Filament"), x.filament_m ? `${x.filament_m} m` : "–")),
        h("h3", {}, t("Maintenance")),
        m.items.map((it) => h("div", { class: "item" + (it.due ? " due" : "") },
          h("span", {}, it.label, h("br"), h("small", { class: "muted" }, itemText(it))),
          h("button", { class: it.due ? "primary" : "plain", onclick: async () => {
            if (!(await confirmBox(t("Mark “{item}” as done?", { item: it.label }), t("Mark done")))) return;
            try {
              await api(`/api/maintenance/${encodeURIComponent(pid)}/${encodeURIComponent(it.id)}/reset`, { method: "POST" });
              renderCare();
            } catch (e) {
              toast(e.message, "warn");
            }
          } }, t("Mark done")),
          h("div", { class: "progress" }, h("span", { style: `width:${Math.min(100, Math.round(it.fraction * 100))}%` })))),
        h("div", { class: "row" }, h("button", { class: "ghost", onclick: () => editPlan(pid, m) }, t("Edit maintenance plan"))));
    });
    const recent = stats.recent || [];
    parts.push(h("div", { class: "card" }, h("h2", {}, t("Recent prints")),
      recent.length ? h("table", {},
        h("thead", {}, h("tr", {}, [t("Ended"), t("Printer"), t("File"), t("Duration"), t("Result"), t("Report")].map((x) => h("th", {}, x)))),
        h("tbody", {}, recent.map((j) => h("tr", {},
          h("td", {}, j.ended ? fmtDate(j.ended) : "–"), h("td", {}, j.printer), h("td", {}, shortFile(j.file)),
          h("td", {}, fmtDur(j.duration_s)), h("td", {}, t(JOB_RESULTS[j.result] || j.result)),
          h("td", {}, j.has_report ? h("button", { class: "link", type: "button", onclick: () => openReport(j.uid) }, t("Open")) : "–")))))
        : h("p", { class: "muted" }, t("No prints recorded yet. AMPI records every print from now on."))));
    if (!Object.keys(maint).length) parts.unshift(h("p", { class: "muted" }, t("No printer set up yet.")));
    box.replaceChildren(h("div", { class: "grid2" }, parts));
  } catch (e) {
    box.replaceChildren(h("p", { class: "muted" }, e.message));
  }
}

function editPlan(pid, m) {
  const rows = m.items.map((it) => ({ id: it.id, label: it.label, interval_h: it.interval_h || 0, interval_days: it.interval_days || 0 }));
  const table = h("div");
  const draw = () => table.replaceChildren(...rows.map((r, i) => h("div", { class: "row", style: "margin-bottom:8px" },
    h("input", { value: r.label, placeholder: t("Task"), style: "flex:1", oninput: (e) => (r.label = e.target.value) }),
    h("input", { type: "number", min: 0, value: r.interval_h || "", placeholder: t("every … h"), style: "width:110px", oninput: (e) => (r.interval_h = Number(e.target.value) || 0) }),
    h("input", { type: "number", min: 0, value: r.interval_days || "", placeholder: t("every … days"), style: "width:120px", oninput: (e) => (r.interval_days = Number(e.target.value) || 0) }),
    h("button", { class: "ghost", onclick: () => { rows.splice(i, 1); draw(); } }, t("Remove")))));
  draw();
  $("#care").replaceChildren(h("div", { class: "card" }, h("h2", {}, t("Maintenance plan: {name}", { name: m.name })),
    h("p", { class: "hint" }, t("Interval in print hours, in days, or both – whichever comes first makes the task due.")),
    table,
    h("div", { class: "row" },
      h("button", { class: "plain", onclick: () => { rows.push({ label: "", interval_h: 100, interval_days: 0 }); draw(); } }, t("Add task")),
      h("button", { class: "ghost", onclick: renderCare }, t("Cancel")),
      h("button", { class: "primary", onclick: async () => {
        try {
          await api(`/api/maintenance/${encodeURIComponent(pid)}/items`, { method: "PUT", body: rows });
          toast(t("Maintenance plan saved."));
          renderCare();
        } catch (e) {
          toast(e.message, "warn");
        }
      } }, t("Save")))));
}

/* ---------- Events ---------- */
function renderEvents() {
  const items = [...S.events].reverse().slice(0, 150);
  $("#event-list").replaceChildren(...(items.length
    ? items.map((e) => h("li", { class: e.severity }, h("time", {}, fmtDate(e.ts)), h("span", {}, e.text,
      e.kind === "print_report" && e.job ? [" ", h("button", { class: "link", type: "button", onclick: () => openReport(e.job) }, t("Open report"))]
        : e.image ? [" ", h("a", { href: `/api/images/${encodeURIComponent(e.image)}`, target: "_blank", rel: "noopener" }, t("View image"))] : null)))
    : [h("li", {}, h("span", { class: "muted" }, "–"), h("span", { class: "muted" }, t("No events yet.")))]));
}

// The “?” help texts of the settings fields, English; the German texts are the keys of these in i18n/de.json
// (TOOLTIPS.json). Looked up by config path, see helpFor().
const SETTINGS_HELP = {
  "general.language": "Language of the interface, the announcements and the assistant. Applies to every device; a reload is not needed.",
  "printers[].name": "The name shown on the cards, in events and in the assistant's answers. Pick something short you recognise.",
  "printers[].type": "How AMPI talks to this printer. Changing it swaps the fields below; check them afterwards.",
  "printers[].host": "IP address or host name of the printer in your network, e.g. 192.168.1.50. A host name only works if your router resolves it.",
  "printers[].serial": "The printer's serial number. Bambu Lab needs it for the connection; FlashForge shows it in the printer's settings.",
  "printers[].access_code": "The LAN access code or check code from the printer. It is not your Bambu Lab cloud password.",
  "printers[].model": "The model series. AMPI uses it for model-specific messages and researched values; it does not change how the printer is driven.",
  "printers[].control": "Allows AMPI to move the head, set temperatures and start prints. Only works with LAN Only mode and developer mode on the printer.",
  "printers[].port": "Network port of the printer's web interface or API. 80 for the web interface, 7125 for Moonraker directly.",
  "printers[].password": "Only needed if a password is set on the Duet (M551). Leave it empty otherwise.",
  "printers[].api_key": "Only needed if Moonraker requires a key. Leave it empty for the usual local setup.",
  "printers[].camera_url": "Stream address of the camera. Empty means AMPI looks for the usual addresses of the printer type. usb:<name> is a USB camera on AMPI's computer, rpicam:0 a Pi camera module, rtsp://… a network camera (sign-in below).",
  "printers[].camera_user": "The user name of a network camera (rtsp://…), if it asks for one. AMPI signs in with it for the stream and when it reads the camera's streams.",
  "printers[].camera_password": "The password of a network camera. AMPI keeps it apart from the address and hides it like every access code.",
  "printers[].enabled": "Switches this printer off in AMPI without deleting it: no cards, no monitoring, no announcements.",
  "bambu.hms_texts": "Lets AMPI load Bambu Lab's HMS texts once per model, so messages read as text instead of a code. Applies to all Bambu printers.",
  "ai.enabled": "Turns the assistant, the AI image check and the AI watcher on or off. Needs at least one active provider below.",
  "ai.use_tools": "Allows the assistant to control printers through AMPI, always after your confirmation. Off means it only answers and reads status.",
  "ai.image_provider": "Who looks at images: camera checks, the assistant's look at a camera, label photos and the report's picture. If it fails or is off, the others follow in order. The chat keeps the list's order.",
  "ai.timeout_s": "How long AMPI waits for an answer before giving up. Raise it for slow local models or large models.",
  "ai.temperature": "Sampling temperature for OpenAI-compatible providers: low answers more uniformly, high more variably. Only sent when the provider has it switched on.",
  "ai.max_tokens": "Upper limit for the length of one answer, in tokens. Too small cuts answers off; too large only costs memory and time.",
  "ai.extra_instructions": "Text added to the assistant's system prompt, e.g. your shop's tone or house rules. Keep it short.",
  "ai.providers[].name": "A name of your choice, shown in the provider list and in error messages. The order of the list is the fallback order.",
  "ai.providers[].kind": "The API family: OpenAI-compatible covers llama.cpp, Ollama, LM Studio, OpenAI and Gemini; Claude uses Anthropic's API; ChatGPT plan signs in with your ChatGPT account instead of a key.",
  "ai.providers[].enabled": "Only active providers are asked. The first one that answers wins; the rest are fallbacks.",
  "ai.providers[].profile": "The ChatGPT account this provider uses. Sign in under ChatGPT account; on a server, pick the account imported with ampi auth chatgpt import.",
  "ai.providers[].api_key": "Key for this provider. Local models usually need none; cloud providers bill per use.",
  "ai.providers[].model": "Model name as the provider expects it. Empty means the model that is currently loaded.",
  "ai.providers[].effort": "How much the model may think before answering. Low answers fastest and is good for voice commands; high is slower but more careful.",
  "ai.providers[].base_url": "Address of the OpenAI-compatible endpoint, usually ending in /v1. Wrong port or missing /v1 are the usual causes when a test fails.",
  "ai.providers[].send_temperature": "Sends the temperature value with every request. Some models reject it, then switch this off.",
  "tts.provider": "Where announcements are spoken. Browser needs no setup; a server or SSH moves the voice to another machine; ElevenLabs runs in the cloud.",
  "tts.spell_numbers": "Writes numbers out as words before speaking, which some voices pronounce more clearly. Not needed with the browser voice.",
  "tts.openai.base_url": "Address of the speech server, usually ending in /v1, e.g. http://speech-box:8880/v1.",
  "tts.openai.api_key": "Key for the speech server if it needs one. Local servers often accept any value or none.",
  "tts.openai.model": "Model name of the speech server, e.g. tts-1 or the name of a local voice model.",
  "tts.openai.voice": "Voice name the server knows, e.g. alloy or a voice of your local model. The right spelling is in the server's documentation.",
  "tts.openai.format": "Audio format requested from the server. mp3 is smallest, wav is uncompressed, opus is good for speech.",
  "tts.ssh.host": "Target for the SSH call, e.g. user@speech-box.local. Use a dedicated key that only allows the speech command.",
  "tts.ssh.key_file": "Private key AMPI uses for the SSH call. It must be readable by the AMPI user and must not need a passphrase.",
  "tts.ssh.remote_command": "Command that runs on the target and writes audio to stdout. AMPI passes the JSON from below on stdin.",
  "tts.ssh.stdin": "Shape of the text sent to the command: JSON with an input field, or plain text.",
  "tts.ssh.timeout_s": "How long AMPI waits for the speech command. Raise it for long texts on a slow machine.",
  "tts.elevenlabs.api_key": "ElevenLabs API key. Every announcement uses credits from your plan; the same key can serve speech recognition.",
  "tts.elevenlabs.voice_id": "ID of the voice, not its display name. Load voices lists the voice IDs of your account.",
  "tts.elevenlabs.model": "ElevenLabs model. multilingual_v2 sounds best; flash_v2_5 answers faster and costs fewer credits.",
  "tts.elevenlabs.format": "MP3 quality of the audio. Higher bitrate sounds better and uses more bandwidth and storage.",
  "tts.elevenlabs.extra": "Extra voice settings as JSON, e.g. voice_settings with stability and speed. Every announcement uses credits of your plan.",
  "stt.provider": "Where the microphone audio is transcribed. Browser sends it to the browser vendor; a server or SSH keeps it on your machines.",
  "stt.language": "Language code for recognition, e.g. de or en. Empty uses the language set for AMPI.",
  "stt.openai.base_url": "Address of the transcription server, usually ending in /v1.",
  "stt.openai.api_key": "Key for the transcription server if it needs one.",
  "stt.openai.model": "Model name of the transcription server, e.g. whisper-1 or the name of a local whisper model.",
  "stt.ssh.host": "Target for the SSH call that transcribes on another machine, e.g. user@speech-box.local.",
  "stt.ssh.key_file": "Private key for the SSH call. Restrict it on the target to the transcription command.",
  "stt.ssh.remote_command": "Command that reads WAV audio from stdin and writes text to stdout. {lang} is replaced by the language code.",
  "stt.ssh.timeout_s": "How long AMPI waits for the transcription. Raise it for long recordings or a slow machine.",
  "stt.elevenlabs.api_key": "ElevenLabs API key for speech recognition. The key from speech output can be reused if it has access to both.",
  "stt.elevenlabs.model": "ElevenLabs transcription model, e.g. scribe_v2.",
  "announce.enabled": "Master switch for announcements from the server, for every device. The button at the top additionally mutes only this browser.",
  "announce.speak_chat_replies": "Reads the assistant's answers aloud. Off means answers stay silent even when other announcements are spoken.",
  "announce.events.print_started": "Announce when a print starts, including the file and printer.",
  "announce.events.print_finished": "Announce when a print finishes. Useful when you are not in the room.",
  "announce.events.print_paused": "Announce when a print pauses, whether you paused it or the printer did.",
  "announce.events.print_resumed": "Announce when a paused print continues.",
  "announce.events.print_cancelled": "Announce when a print is cancelled.",
  "announce.events.print_error": "Announce when the printer reports an error. Keep this on if you rely on hearing problems.",
  "announce.events.calibration_done": "Announce when a calibration started in AMPI finishes or fails, with its result.",
  "announce.events.printer_alert": "Announce alerts from the printer's own failure detection, e.g. spaghetti detection on a Bambu or Klipper printer.",
  "announce.events.vision_alert": "Announce when AMPI's own image check suspects a failed print.",
  "announce.events.printer_offline": "Announce when a printer can no longer be reached. The delay is set under Monitoring.",
  "announce.events.printer_online": "Announce when a printer is reachable again after an outage.",
  "announce.events.milestone": "Announce the progress milestones set under Monitoring, e.g. 50 and 90 percent.",
  "announce.events.temp_warning": "Announce when a temperature leaves its target for longer than allowed. The rule is under Monitoring.",
  "announce.events.temp_limit": "Announce when a temperature passes the absolute limit set under Monitoring.",
  "announce.events.heating_idle": "Announce when a printer heats without a print running, e.g. after a forgotten preheat.",
  "announce.events.fan_stalled": "Announce when a hotend fan is switched on but does not turn (Klipper printers with a tachometer).",
  "announce.events.ams_humid": "Announce when the humidity in an AMS rises above the limit set under Monitoring.",
  "announce.events.maintenance_due": "Announce when maintenance is due, as counted in the maintenance area.",
  "announce.events.preheat_ready": "Announce when preheating is done and the printer is ready to print.",
  "announce.events.preheat_end": "Announce when preheating ends, including when it ends without a print.",
  "announce.events.queue_added": "Announce when a file is added to the print queue.",
  "announce.events.queue_started": "Announce when the queue starts a copy of a series.",
  "announce.events.queue_next": "Announce when the plate must be cleared for the next copy of a series.",
  "announce.events.queue_done": "Announce when a queue series is complete.",
  "announce.events.queue_failed": "Announce when the queue stops because a print failed.",
  "announce.events.process_alert": "Announce when the AI watcher sees a print stuck or a spool running out.",
  "announce.events.print_report": "Announce when the AI report after a print is ready.",
  "announce.events.emergency_stop": "Announce when the emergency stop is used. Keep this on.",
  "announce.quiet_hours.enabled": "Suppresses announcements during the time window below. Critical alerts can still be spoken.",
  "announce.quiet_hours.start": "Start of the quiet time, in the server's local time. Overnight windows are allowed (e.g. 22:00 to 07:00).",
  "announce.quiet_hours.end": "End of the quiet time, in the server's local time.",
  "announce.quiet_hours.allow_critical": "Critical alerts such as an emergency stop are still announced during quiet hours.",
  "rules.offline_after_s": "How long a printer may be unreachable before AMPI reports it. Too short reacts to short network hiccups.",
  "rules.milestones": "Progress percentages that trigger an announcement, separated by commas, e.g. 50, 90.",
  "rules.temp_deviation.enabled": "Watches whether nozzle, bed or chamber stay near their target during a print.",
  "rules.temp_deviation.delta_c": "How far a temperature may drift from its target before it counts as a deviation.",
  "rules.temp_deviation.after_s": "How long the deviation must last before AMPI reacts. Short values react to sensor noise.",
  "rules.temp_deviation.action": "What AMPI does on a deviation: just announce, pause the print, switch the heaters off, or both.",
  "rules.temp_limit.enabled": "Watches absolute maximum temperatures, independent of the target temperature.",
  "rules.temp_limit.nozzle_c": "Highest allowed nozzle temperature. Keep it at or below what the printer's hotend may reach.",
  "rules.temp_limit.bed_c": "Highest allowed bed temperature. Keep it within the bed's specification.",
  "rules.temp_limit.chamber_c": "Highest allowed chamber temperature, for printers that report one.",
  "rules.temp_limit.action": "What AMPI does when a limit is exceeded. Switching the heaters off is the safe choice.",
  "rules.heating_idle.enabled": "Watches printers that heat without a print, e.g. after a forgotten preheat.",
  "rules.heating_idle.after_min": "How many minutes a printer may heat without a print before AMPI reacts.",
  "rules.heating_idle.action": "Just announce, or switch the heaters off as well.",
  "rules.fan_watch.enabled": "Watches hotend fans with a tachometer (Klipper, e.g. Snapmaker U1): one that is on but stands still lets the filament soften above the nozzle. A fan counts once AMPI has seen it turning.",
  "rules.fan_watch.after_s": "How long a hotend fan may stand still while it is switched on before AMPI reacts.",
  "rules.fan_watch.action": "What AMPI does when a hotend fan stopped: just announce, pause the print, switch the heaters off, or both.",
  "rules.ams_humidity.enabled": "Announces when the humidity in a Bambu AMS with a sensor rises above the limit: the desiccant is used up.",
  "rules.ams_humidity.max_pct": "Relative humidity in the AMS from which AMPI announces it. Below about 20 % suits most filaments; nylon and TPU need it drier.",
  "materials.profiles[].name": "Material name as it appears in the filament library. A spool finds its profile by the beginning of its filament name.",
  "materials.profiles[].nozzle": "Nozzle temperature AMPI sets when you preheat this material.",
  "materials.profiles[].nozzle_min": "Lower end of the recommended nozzle range for this material.",
  "materials.profiles[].nozzle_max": "Upper end of the recommended nozzle range for this material.",
  "materials.profiles[].bed": "Bed temperature AMPI sets when you preheat this material.",
  "materials.profiles[].bed_min": "Lower end of the recommended bed range for this material.",
  "materials.profiles[].bed_max": "Upper end of the recommended bed range for this material.",
  "materials.profiles[].soak_min": "Minutes the bed alone heats before the print, so a closed chamber warms up. Open printers skip this.",
  "materials.profiles[].enclosure": "Marks materials that should be printed in a closed chamber. The assistant uses this in its preheat and advice.",
  "materials.profiles[].notes": "Free text about this material, shown in the profile. Not used for calculations.",
  "materials.hold_min": "After preheating AMPI keeps the heaters on this long, then switches them off unless a print has started.",
  "costs.currency": "Currency the entered prices are kept in. Changing it converts every amount with the exchange rates below.",
  "costs.display_currency": "Currency shown in reports and offers. Empty keeps the same currency as the prices.",
  "costs.electricity_per_kwh": "Your electricity price per kilowatt hour. Used with the printer's power values to work out energy cost.",
  "costs.labour_per_h": "What one hour of your work costs. Used for preparation and finishing times.",
  "costs.prep_min": "Minutes per order for preparing files and printer, charged at the hourly rate.",
  "costs.post_min": "Minutes per piece for removing supports and finishing, charged at the hourly rate.",
  "costs.failure_pct": "Share added to cover failed prints. Raise it if you often print difficult parts.",
  "costs.packaging": "Packaging cost per order, added once.",
  "costs.shipping": "Shipping cost per order, added once.",
  "costs.setup_fee": "Fixed fee per order, on top of time and material.",
  "costs.ai_per_check": "Cost of one cloud image check. Local models cost only electricity, so 0 is right for them.",
  "costs.markup_pct": "Profit margin added on top of the calculated cost.",
  "costs.vat_pct": "VAT rate added to the net price, unless small business mode is on.",
  "costs.rounding": "Rounds the gross price up to this step, e.g. 0.50. Not rounding keeps the exact price.",
  "costs.minimum": "Lowest net price per order. A cheaper calculation is raised to this value.",
  "costs.small_business": "Leaves VAT out of offers and reports (e.g. § 19 UStG in Germany). Only switch on if it applies to you.",
  "costs.use_spool_prices": "Uses the price stored on the spool in the filament library when it is known, instead of the material price.",
  "costs.filament_per_kg": "Price per kilogram for this material. Used when no spool price is known or spool prices are off.",
  "costs.filament_default_per_kg": "Fallback price per kilogram for materials that have no own entry.",
  "costs.printers[].power_w": "Average power draw while printing, in watts. Empty uses the researched value shown in grey.",
  "costs.printers[].power_w_hot": "Power draw while the bed is heated, in watts. Empty uses the researched value.",
  "costs.printers[].machine_per_h": "Depreciation of the printer per hour. Empty uses the researched value.",
  "costs.printers[].wear_per_h": "Wear and spare parts per hour. Empty uses the researched value.",
  "costs.rates": "How many units of this currency one euro buys. Used when converting prices and for display in another currency.",
  "costs.abrasive_factor": "Multiplies the wear per hour for filled filament (carbon or glass fibre, glow in the dark), which wears the nozzle faster. 1 means no extra wear.",
  "camera.live_fps": "Images per second in the large camera view. More looks smoother but adds load on the printer and the network; many printers send fewer than set.",
  "vision.enabled": "Checks the camera image during prints and reports a suspected failure. Works with the AI providers or an Obico service.",
  "vision.backend": "Who judges the image: an AI model with image input, or a self-hosted Obico detection service.",
  "vision.interval_s": "Seconds between two checks. Each AI check is a request, so 60 or more; Obico can do 10 to 20.",
  "vision.sensitivity": "Higher values report earlier but raise more false alarms. 0.5 to 2 is the useful range.",
  "vision.action": "What happens on a suspected failure: only announce, or pause the print as well.",
  "vision.obico_url": "Address of the Obico ML API, e.g. http://192.168.1.50:3333.",
  "vision.obico_token": "Token for the Obico ML API, if it requires one.",
  "vision.frame_url": "Address under which the Obico service reaches AMPI to fetch the image, e.g. http://192.168.1.50:8770.",
  "watch.process": "Follows every print: no progress for too long, or a spool about to run out. Needs the assistant to be on.",
  "watch.stall_min": "Minutes without progress before a print counts as stuck. At least three times the longest layer so far is a good value.",
  "watch.low_filament_g": "Warns when the assigned spool has less than this many grams left. 0 switches the warning off.",
  "watch.report": "Writes an AI report after each print with what went well and suggestions for next time. Uses the AI provider.",
  "watch.report_min_min": "Only prints longer than this get a report. Short prints are usually not worth it.",
  "webhooks[].name": "Name of the webhook, shown in the list and in error messages.",
  "webhooks[].url": "Address AMPI posts to, e.g. an ntfy topic, a Discord or Slack webhook URL, or your own script.",
  "webhooks[].format": "Shape of the message: JSON for your own scripts or Home Assistant, or a ready-made format for ntfy, Discord or Slack.",
  "webhooks[].events": "Which events are sent: only important ones, only print jobs, or everything.",
  "webhooks[].secret": "Shared secret for the HMAC-SHA256 signature in the X-AMPI-Signature header. JSON format only.",
  "webhooks[].enabled": "Switches this webhook off without deleting it.",
  "updates.check": "Lets AMPI ask GitHub regularly whether a newer version exists. Nothing is installed without your click.",
  "updates.interval_h": "Hours between two checks. A few hours are enough; shorter intervals only add requests.",
  "server.access_token": "Password for full access to AMPI. Required as soon as AMPI is reachable from the network; empty allows access without sign-in.",
  "server.read_token": "Second password that only allows watching: status, camera, history, statistics. No control, no settings.",
  "server.mcp_token": "Separate password for AI clients: valid only at the MCP endpoint, not for the page. Use it for Tailscale Funnel, so the internet never sees your access token.",
};

/* ---------- Settings ---------- */
let fields = [];
const getPath = (o, p) => p.split(".").reduce((a, k) => (a === null || a === undefined ? a : a[k]), o);
function setPath(o, p, v) {
  const ks = p.split(".");
  let cur = o;
  for (const k of ks.slice(0, -1)) {
    if (cur[k] === null || cur[k] === undefined) cur[k] = {};
    cur = cur[k];
  }
  cur[ks[ks.length - 1]] = v;
}

/* ---------- Help texts of the settings fields ----------
   Every field can carry a "?" button with a short explanation (TOOLTIPS.json → SETTINGS_HELP above). The text is
   read by sighted users from one tooltip layer on the page and by screen readers from a hidden span that the input
   points to with aria-describedby. */
let fieldHelpSeq = 0;                // unique ids: renderSettings builds the form again and again

// A label + input pair outside the settings form (dialog, control panel, plugin list): the label is tied to the
// input by id, so clicking the text focuses or toggles it – a <label> around the input could not do that any more
function labeledField(text, el) {
  if (!el.id) el.id = `fld-${++fieldHelpSeq}`;
  return [h("label", { for: el.id }, h("span", {}, text)), el];
}

// The help text for a config path: printers.3.host looks up "printers[].host"; without an entry for the whole path,
// the last segment is dropped while at least two remain (materials.profiles.3.nozzle → materials.profiles[])
function helpFor(path) {
  // printers.0.host -> printers[].host, the form the keys of SETTINGS_HELP use
  const segments = String(path || "").replace(/\.\d+(?=\.|$)/g, "[]").split(".");
  for (let n = segments.length; n >= 2; n--) {
    const key = segments.slice(0, n).join(".");
    if (Object.prototype.hasOwnProperty.call(SETTINGS_HELP, key)) return t(SETTINGS_HELP[key]);
  }
  return null;
}

// The input id of a field, its label, and the "?" button next to the label with its hidden help text.
// The button stays outside the label: a button inside a label would toggle the checkbox or open the select.
function helpBits(label, help) {
  const id = `fld-${++fieldHelpSeq}`;
  if (!help) return { id, label: h("label", { for: id }, h("span", {}, label)), helpBtn: null, described: null };
  const helpId = `help-${id}`;
  const btn = h("button", { type: "button", class: "field-help", "aria-label": t("Help for {label}", { label }),
    "aria-expanded": "false", "aria-controls": helpId }, "?");
  return { id, label: h("label", { for: id }, h("span", {}, label)), helpBtn: btn,
    described: h("span", { class: "sr-only", id: helpId }, help) };
}

// A settings row around an element that is not a config field (e.g. the per-device colour scheme): same markup
// and "?" help as field(), but nothing is pushed to `fields`, so collectConfig() never reads it
function elementField(label, el, help) {
  const bits = helpBits(label, help);
  el.id = bits.id;
  if (bits.described) el.setAttribute("aria-describedby", bits.described.id);
  return h("div", { class: "field" }, bits.label, bits.helpBtn, el, bits.described);
}

function field(label, path, type = "text", opts = {}) {
  const value = getPath(S.config, path);
  const help = opts.help ?? helpFor(path);
  const bits = helpBits(label, help);
  let input;
  if (type === "bool") {
    input = h("input", { type: "checkbox", checked: !!value, id: bits.id });
    if (bits.described) input.setAttribute("aria-describedby", bits.described.id);
    fields.push({ path, type, el: input });
    return h("div", { class: "field check" + (opts.wide ? " wide" : "") }, input, bits.label, bits.helpBtn, bits.described);
  }
  if (type === "select") {
    input = h("select", {}, opts.options.map(([v, l]) => h("option", { value: v, selected: String(value ?? "") === String(v) }, l)));
  } else if (type === "json") {
    input = h("textarea", {}, JSON.stringify(value ?? {}, null, 2));
  } else if (type === "textarea") {
    input = h("textarea", {}, value ?? "");
  } else if (type === "list") {
    input = h("input", { value: (value || []).join(", "), placeholder: opts.placeholder || "" });
  } else {
    const inputType = { num: "number", optnum: "number", secret: "password" }[type] || type;
    input = h("input", { type: inputType, value: value ?? "", step: type === "num" || type === "optnum" ? opts.step || "any" : null,
      placeholder: opts.placeholder || "", list: opts.list || null, autocomplete: type === "secret" ? "new-password" : "off" });
  }
  if (opts.onchange) input.addEventListener("change", opts.onchange);
  fields.push({ path, type, el: input });
  input.id = bits.id;
  if (bits.described) input.setAttribute("aria-describedby", bits.described.id);
  return h("div", { class: "field" + (opts.wide ? " wide" : "") }, bits.label, bits.helpBtn, input,
    opts.hint ? h("small", { class: "hint" }, opts.hint) : null, bits.described, opts.after || null);
}

// 24 random bytes as base64url, the same shape as secrets.token_urlsafe(24) on the server
function randomToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// Advanced fields in a closed <details>: a closed group keeps its inputs in the DOM, so collectConfig() reads them;
// a field that does not parse (e.g. invalid JSON) opens its group when saving (see saveSettings)
function advancedDetails(...items) {
  return h("details", { class: "advanced" }, h("summary", {}, t("Advanced")), h("div", { class: "fields" }, items));
}

function readField(f) {
  const el = f.el;
  switch (f.type) {
    case "bool": return el.checked;
    case "num": return el.value === "" ? 0 : Number(el.value);
    case "optnum": return el.value === "" ? null : Number(el.value);      // empty: the default applies
    case "json":
      try {
        return JSON.parse(el.value || "{}");
      } catch {
        throw new Error(t("Invalid JSON in field {field}", { field: f.path }));
      }
    case "list": return el.value.split(/[,;\s]+/).map(Number).filter((n) => !Number.isNaN(n) && n > 0);
    default: return el.value;
  }
}

function collectConfig() {
  const cfg = structuredClone(S.config);
  for (const f of fields) {
    if (!f.el.isConnected) continue;
    try {
      setPath(cfg, f.path, readField(f));
    } catch (e) {
      e.field = f;                            // the input that did not parse, for showFieldError()
      throw e;
    }
  }
  return cfg;
}

// A field that does not parse may sit in a closed <details> (Advanced): open its groups and focus it, so the error
// points at something visible
function showFieldError(e) {
  const el = e && e.field && e.field.el;
  if (el && el.isConnected) {
    for (let d = el.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
    el.focus();
  }
  toast(e.message, "warn");
}

/* ---------- Building blocks in the settings form ----------
   The same helpers for every kind (printer, ai, notify, tts, stt, vision), see docs/adr/0002. S.plugins is what
   GET /api/plugins answered when the settings page was loaded, or null. */
const pluginsOf = (kind) => ((S.plugins && S.plugins.plugins) || []).filter((p) => p.kind === kind);

// Building blocks from outside that can be chosen or added right now: switched on and nothing in the way
const usablePlugins = (kind) => pluginsOf(kind).filter((p) => p.usable && p.source !== "builtin");

// The building block from outside that owns a key, as the registry decides it: a built-in always keeps its key,
// otherwise the first one without a problem, else the first one listed (its problem tells why nothing works)
function pluginOwner(kind, key) {
  const same = pluginsOf(kind).filter((p) => p.key === key);
  if (!key || same.some((p) => p.source === "builtin")) return null;
  return same.find((p) => !p.problem) || same[0] || null;
}

// Select options: the built-ins as given ([[value, label], …]), then every usable building block from outside,
// then the current value marked as not available when nothing offers it – a setting is never changed silently
function kindOptions(kind, builtIns, current) {
  const options = [...builtIns];
  for (const p of usablePlugins(kind)) if (!options.some(([value]) => value === p.key)) options.push([p.key, p.name]);
  if (current && !options.some(([value]) => value === current)) {
    options.push([current, t("{type} (not available)", { type: current })]);
  }
  return options;
}

// The inputs of a building block's manifest fields under pathPrefix (e.g. "printers.3", "ai.providers.0",
// "tts.mytts"); [] for a built-in key or a key nobody offers
function pluginFieldsFor(kind, key, pathPrefix) {
  const owner = pluginOwner(kind, key);
  if (!owner) return [];
  // A field that was never set starts at its manifest default – also after switching a format, a voice provider or
  // the image check to this block, not only through an "Add" button. A value the user emptied stays empty.
  for (const f of owner.fields || []) {
    const path = `${pathPrefix}.${f.key}`;
    if (f.default !== null && f.default !== undefined && getPath(S.config, path) === undefined) setPath(S.config, path, f.default);
  }
  return (owner.fields || []).map((f) => field(f.label, `${pathPrefix}.${f.key}`, f.type,
    { hint: f.hint || "", options: f.type === "select" ? f.options : undefined }));
}

// The default values of a building block's fields, for a new entry
function pluginDefaults(p) {
  const values = {};
  for (const f of p.fields || []) if (f.default !== null && f.default !== undefined) values[f.key] = f.default;
  return values;
}

const EVENT_LABELS = {
  print_started: "Print started", print_finished: "Print finished", print_paused: "Print paused",
  print_resumed: "Print resumed", print_cancelled: "Print cancelled", print_error: "Printer error",
  printer_alert: "Alert from the printer's failure detection", vision_alert: "Image recognition: possible print failure",
  printer_offline: "Printer unreachable", printer_online: "Printer reachable again",
  milestone: "Progress milestones", temp_warning: "Temperature deviation",
  temp_limit: "Temperature limit exceeded", heating_idle: "Heating without a print", maintenance_due: "Maintenance due",
  fan_stalled: "Hotend fan stopped", ams_humid: "AMS humidity high",
  preheat_ready: "Preheated – ready to print", preheat_end: "Preheating ended",
  calibration_done: "Calibration finished or failed",
  queue_added: "Queue: file added", queue_started: "Queue: copy started", queue_next: "Queue: clear the plate for the next copy",
  queue_done: "Queue: series done", queue_failed: "Queue stopped",
  process_alert: "AI watcher: print stuck or spool running out", print_report: "AI watcher: report after a print",
  emergency_stop: "Emergency stop",
};
// The announcement switches in groups; every key of EVENT_LABELS not listed here goes into the last group
const EVENT_GROUPS = [
  { label: "Print", events: ["print_started", "print_finished", "print_paused", "print_resumed", "print_cancelled",
    "print_error", "milestone", "queue_added", "queue_started", "queue_next", "queue_done", "queue_failed"] },
  { label: "Safety", events: ["printer_alert", "vision_alert", "temp_warning", "temp_limit", "fan_stalled", "emergency_stop"] },
  { label: "Maintenance & preheating", events: ["maintenance_due", "ams_humid", "preheat_ready", "preheat_end", "heating_idle", "calibration_done"] },
  { label: "Connection", events: ["printer_offline", "printer_online"] },
  { label: "AI watcher", events: ["process_alert", "print_report"] },
  { label: "Other", events: [] },
];

// The event switches of the announcements, in groups, each with All / None. The group buttons set the checked state of
// the normal checkboxes and dispatch input and change, so the form counts as changed as with a click.
function eventSwitches() {
  const listed = new Set(EVENT_GROUPS.flatMap((g) => g.events));
  const groups = EVENT_GROUPS.map((g, i) => ({
    label: g.label,
    events: i === EVENT_GROUPS.length - 1 ? [...g.events, ...Object.keys(EVENT_LABELS).filter((k) => !listed.has(k))] : g.events,
  })).filter((g) => g.events.length);
  return groups.map((g) => {
    const boxes = [];
    const setAll = (on) => () => {
      for (const box of boxes) {
        if (box.checked === on) continue;
        box.checked = on;
        box.dispatchEvent(new Event("input", { bubbles: true }));
        box.dispatchEvent(new Event("change", { bubbles: true }));
      }
    };
    const switches = g.events.map((k) => {
      const el = field(t(EVENT_LABELS[k]), `announce.events.${k}`, "bool");
      const box = el.querySelector("input");
      if (box) boxes.push(box);
      return el;
    });
    return h("fieldset", { class: "event-group", role: "group", "aria-label": t(g.label) },
      h("div", { class: "row event-group-head" },
        h("span", { class: "event-group-title" }, t(g.label)),
        h("button", { type: "button", class: "ghost small", onclick: setAll(true) }, t("All")),
        h("button", { type: "button", class: "ghost small", onclick: setAll(false) }, t("None"))),
      h("div", { class: "fields" }, switches));
  });
}
const actionOptions = () => [["none", t("announce only")], ["pause", t("pause the print")], ["heaters_off", t("heaters off")], ["pause_heaters_off", t("pause and heaters off")]];

function deviceVoiceField() {
  // Not part of the server configuration: each device keeps its own choice
  const current = localStorage.getItem(VOICE_KEY) || "";
  const sel = h("select", {
    "aria-label": t("Voice on this device"),
    onchange: (e) => (e.target.value ? localStorage.setItem(VOICE_KEY, e.target.value) : localStorage.removeItem(VOICE_KEY)),
  }, h("option", { value: "" }, t("automatic (best voice on this device)")),
  langVoices().map((v) => h("option", { value: v.name, selected: v.name === current },
    v.localService ? v.name : `${v.name} · ${t("online")}`)));
  const listen = h("button", { type: "button", class: "ghost", onclick: () => {
    unlockAudio();
    speechSynthesis.cancel();
    speakBrowser(t("Hello, this is AMPI. This is how announcements sound on this device."));
} }, t("Listen"));
  // Not in the configuration, so the help text comes from here instead of SETTINGS_HELP
  const voiceHelp = helpBits(t("Voice on this device"),
    t("The voice this browser or device uses when the browser speaks – as the main voice or when the speech server cannot be reached. Saved only on this device, not on the server."));
  sel.id = voiceHelp.id;
  sel.setAttribute("aria-describedby", voiceHelp.described.id);
  return h("div", { class: "field wide" }, voiceHelp.label, voiceHelp.helpBtn, h("div", { class: "row" }, sel, listen),
    h("small", { class: "hint" }, t("Used when the browser speaks – as the main voice or when the speech server cannot be reached. Saved only on this device.")),
    voiceHelp.described);
}
if ("speechSynthesis" in window) {
  speechSynthesis.addEventListener("voiceschanged", () => {
    if (S.tab === "settings" && S.config && fields.length) {
      S.config = collectConfig();
      renderSettings(false);
    }
  });
}

async function renderSettings(reload = true) {
  const box = $("#settings");
  if (reload || !S.config) {
    try {
      S.config = await api("/api/config");
      S.configFresh = true;               // the form below is the saved state: its baseline is taken at the end
    } catch (e) {
      box.replaceChildren(h("p", { class: "muted" }, e.message));
      return;
    }
    try {
      S.plugins = await api("/api/plugins");
    } catch {
      S.plugins = null;                 // the settings page still works without the building blocks section
    }
    try {
      S.chatgpt = { ...(S.chatgpt || {}), data: await api("/api/ai/chatgpt"), error: "" };
    } catch (e) {
      S.chatgpt = { ...(S.chatgpt || {}), data: null, error: e.message };   // the AI section still shows the rest
    }
    if (S.chatgpt.data && S.chatgpt.data.login && S.chatgpt.data.login.active) waitChatGPTAttempt();
    try {
      S.costMeta = await api("/api/costs");   // currencies and the researched values per printer
    } catch {
      S.costMeta = null;
    }
  }
  fields = [];
  const c = S.config;
  const rerender = () => {
    try {
      S.config = collectConfig();
    } catch (e) {
      return showFieldError(e);
    }
    renderSettings(false);
  };
  // Sign in with ChatGPT: the saved accounts and the pending sign-in. The page polls in the background only while
  // an attempt runs or a button asked for a fresh answer; the sign-in needs the browser on the AMPI computer.
  const chatgpt = S.chatgpt || { data: null, error: "", polling: false, stop: false };
  S.chatgpt = chatgpt;
  const onThisComputer = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const refreshChatGPT = async () => {
    try {
      chatgpt.data = await api("/api/ai/chatgpt");
      chatgpt.error = "";
    } catch (e) {
      chatgpt.error = e.message;
    }
    return chatgpt.data;
  };
  const chatgptAccounts = () => (chatgpt.data && chatgpt.data.profiles) || [];
  const chatgptStatus = (id) => {
    const p = id ? chatgptAccounts().find((a) => a.id === id) : null;
    if (!p) return id ? t("Signed out – sign in again") : "";
    if (!p.signed_in) return t("Signed out – sign in again");
    return p.plan_usage ? t("ChatGPT plan active") : t("Signed in, but plan usage was not allowed");
  };
  const waitChatGPTAttempt = async () => {
    if (chatgpt.polling) return;
    chatgpt.polling = true;
    chatgpt.stop = false;
    try {
      let data = await refreshChatGPT();
      let failures = 0;
      // stops when the attempt ends, the settings are left, or AMPI stays unreachable (old data would look active)
      while (data && data.login && data.login.active && !chatgpt.stop && failures < 5) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        data = await refreshChatGPT();
        failures = chatgpt.error ? failures + 1 : 0;
      }
    } finally {
      chatgpt.polling = false;
      chatgpt.stop = false;
      if (S.tab === "settings") renderSettings(false);
    }
  };
  const signInChatGPT = async (i) => {
    const out = $(`#chatgpt-result-${i}`);
    if (out) out.textContent = t("Opening the ChatGPT sign-in …");
    try {
      const r = await api("/api/ai/chatgpt/login", { method: "POST", body: { profile: getPath(S.config, `ai.providers.${i}.profile`) || null } });
      window.open(r.url, "_blank", "noopener");
      if (out) out.textContent = t("Finish the sign-in in the new tab …");
      waitChatGPTAttempt();
    } catch (e) {
      if (out) out.textContent = e.message;
    }
  };
  const signOutChatGPT = async (profile, i) => {
    const out = $(`#chatgpt-result-${i}`);
    try {
      await api("/api/ai/chatgpt/logout", { method: "POST", body: { profile } });
      await refreshChatGPT();
      if (S.tab === "settings") renderSettings(false);
    } catch (e) {
      if (out) out.textContent = e.message;
    }
  };
  // The fields of a ChatGPT plan provider (sign in with ChatGPT): account, status, model, sign-in and sign-out
  const chatgptPlanFields = (i, p) => {
    const accounts = chatgptAccounts();
    const current = p.profile || "";
    const options = [["", t("– choose a ChatGPT account –")], ...accounts.map((a) => [a.id, `${a.email || a.id}`])];
    if (current && !accounts.some((a) => a.id === current)) options.push([current, current]);
    const login = (chatgpt.data && chatgpt.data.login) || {};
    const signedIn = login.result && login.profile === null ? accounts.find((a) => a.id === login.result) : null;
    const note = login.active ? t("Waiting for the sign-in …")
      : login.error ? login.error
      : signedIn ? t("Signed in as {email}", { email: signedIn.email || signedIn.id })
      : "";
    return [
      field(t("ChatGPT account"), `ai.providers.${i}.profile`, "select", { options, onchange: rerender }),
      h("p", { class: "hint", id: `chatgpt-status-${i}` }, chatgptStatus(current)),
      planModelField(i, p, accounts.some((a) => a.id === current)),
      h("div", { class: "row", style: "margin-top:8px" },
        onThisComputer
          ? h("button", { class: "plain", type: "button", onclick: () => signInChatGPT(i) }, t("Sign in with ChatGPT"))
          : h("p", { class: "hint" }, t("AMPI runs on another computer. Sign in on your own computer with “ampi auth chatgpt login --export chatgpt.json”, copy the file to the server and run “ampi auth chatgpt import chatgpt.json” there (see the README).")),
        current && accounts.some((a) => a.id === current)
          ? h("button", { class: "plain", type: "button", onclick: () => signOutChatGPT(current, i) }, t("Sign out")) : null,
        chatgpt.data && chatgpt.data.usage_url
          ? h("a", { class: "plain", href: chatgpt.data.usage_url, target: "_blank", rel: "noopener" }, t("Manage usage"))
          : null,
        h("span", { class: "muted", id: `chatgpt-result-${i}` }, note)),
      h("p", { class: "hint" }, t("Uses your ChatGPT plan (Go, Plus, Pro or Business) instead of an API key. Requests count against your ChatGPT usage limits; set a limit for AMPI under Manage usage. Camera checks by the AI watcher use the plan too.")),
      chatgpt.error ? h("p", { class: "hint" }, chatgpt.error) : null,
    ];
  };
  const addPrinter = (p) => () => {
    S.config = collectConfig();
    S.config.printers.push(p);
    renderSettings(false);
  };
  // Connection test with the values as entered, before saving (the server takes masked secrets from the saved entry)
  const testPrinter = (i) => async (ev) => {
    const out = ev.target.closest(".printer-box").querySelector(".test-result");
    let cfg;
    try {
      cfg = collectConfig().printers[i];
    } catch (e) {
      return toast(e.message, "warn");
    }
    ev.target.disabled = true;
    out.hidden = false;
    out.className = "test-result hint";
    out.replaceChildren(t("Testing the connection … (up to 20 s)"));
    try {
      const r = await api("/api/printer-test", { method: "POST", body: cfg });
      out.className = `test-result ${r.ok ? "ok" : "fail"}`;
      // replaceChildren would print a null as "null" (unlike h()), so the hint is only added when there is one
      out.replaceChildren(h("b", {}, r.ok ? "✓ " : "✗ "), r.message, ...(r.hint ? [h("span", { class: "test-hint" }, r.hint)] : []));
    } catch (e) {
      out.className = "test-result fail";
      out.replaceChildren(e.message);
    } finally {
      ev.target.disabled = false;
    }
  };

  // A camera plugged into the computer AMPI runs on as the printer's camera: the list fills in its address
  // ("usb:<name>", "rpicam:0"); a preview shows which camera an entry is before it is chosen
  // The USB and the network camera list share one box: the last one opened wins, a late answer of the other is dropped,
  // and the button that opened a list waits until its answer is there.
  const openList = (box, btn) => {
    const id = String(Number(box.dataset.run || 0) + 1);
    box.dataset.run = id;
    box.hidden = false;
    if (btn) btn.disabled = true;
    return { current: () => box.dataset.run === id, done: () => { if (btn) btn.disabled = false; } };
  };
  const pickLocalCamera = (i) => async (ev) => {
    const box = ev.target.closest(".printer-box").querySelector(".local-cams");
    const input = (fields.find((f) => f.path === `printers.${i}.camera_url`) || {}).el;
    const run = openList(box, ev.currentTarget);
    box.replaceChildren(h("p", { class: "hint" }, t("Looking for cameras …")));
    let r;
    try {
      r = await api("/api/cameras/local");
    } catch (e) {
      if (run.current()) box.replaceChildren(h("p", { class: "notice" }, e.message));
      return;
    } finally {
      run.done();
    }
    if (!run.current()) return;
    const preview = h("img", { class: "cam-preview", alt: t("Preview"), hidden: true });
    const status = h("p", { class: "hint", "aria-live": "polite" });
    const show = async (cam, btn) => {
      btn.disabled = true;
      status.textContent = t("Taking a picture … (up to 15 s)");
      try {
        const blob = await api("/api/cameras/local/preview", { method: "POST", body: { address: cam.address } });
        const old = preview.src;
        preview.src = URL.createObjectURL(blob);
        if (old.startsWith("blob:")) URL.revokeObjectURL(old);
        preview.hidden = false;
        status.textContent = cam.name;
      } catch (e) {
        preview.hidden = true;
        status.textContent = e.message;
      } finally {
        btn.disabled = false;
      }
    };
    const use = (cam) => {
      if (input) input.value = cam.address;
      status.textContent = t("{address} is now the camera address. Save the settings to keep it.", { address: cam.address });
    };
    box.replaceChildren(h("div", {},
      h("p", { class: "hint" }, t("Cameras plugged into the computer AMPI runs on:")),
      r.note ? h("p", { class: "notice" }, r.note) : null,
      r.cameras.length || !r.listed ? null : h("p", { class: "muted" }, t("No camera found on the computer AMPI runs on.")),
      r.cameras.map((cam) => h("div", { class: "row local-cam" },
        h("span", {}, cam.name, cam.shared_name ? h("small", { class: "muted" }, " " + cam.address.slice(cam.address.lastIndexOf("#"))
          + " · " + t("Same name as another camera: #1 and #2 can swap when they are plugged in again.")) : null),
        h("button", { class: "plain", type: "button", onclick: (e) => show(cam, e.currentTarget) }, t("Preview")),
        h("button", { class: "plain", type: "button", onclick: () => use(cam) }, t("Use")))),
      preview, status));
  };

  // A network camera (ONVIF) as the printer's camera: the search lists the cameras in the home network (or the user
  // types the camera's IP address), AMPI reads the camera's streams with the sign-in of the form, the light sub stream
  // recommended, and a preview shows a stream before it becomes the camera address. A masked password stands for the
  // saved one; the server takes it only for the camera it was saved with.
  const pickNetworkCamera = (i) => async (ev) => {
    const box = ev.target.closest(".printer-box").querySelector(".local-cams");
    const el = (key) => (fields.find((f) => f.path === `printers.${i}.${key}`) || {}).el;
    const login = () => ({ user: (el("camera_user") || {}).value || "", password: (el("camera_password") || {}).value || "",
      printer: (c.printers[i] && c.printers[i].id) || "" });
    const run = openList(box, ev.currentTarget);
    box.replaceChildren(h("p", { class: "hint" }, t("Looking for network cameras … (a few seconds)")));
    let r;
    try {
      r = await api("/api/cameras/network/search", { method: "POST", body: {} });
    } catch (e) {
      if (run.current()) box.replaceChildren(h("p", { class: "notice" }, e.message));
      return;
    } finally {
      run.done();
    }
    if (!run.current()) return;
    const streams = h("div", {});
    const preview = h("img", { class: "cam-preview", alt: t("Preview"), hidden: true });
    const status = h("p", { class: "hint", "aria-live": "polite" });
    const show = async (stream, btn) => {
      btn.disabled = true;
      status.textContent = t("Taking a picture … (up to 15 s)");
      try {
        const blob = await api("/api/cameras/network/preview", { method: "POST", body: { address: stream.address, ...login() } });
        const old = preview.src;
        preview.src = URL.createObjectURL(blob);
        if (old.startsWith("blob:")) URL.revokeObjectURL(old);
        preview.hidden = false;
        status.textContent = stream.name;
      } catch (e) {
        preview.hidden = true;
        status.textContent = e.message;
      } finally {
        btn.disabled = false;
      }
    };
    const use = (stream) => {
      const input = el("camera_url");
      if (input) input.value = stream.address;
      status.textContent = t("{address} is now the camera address. Save the settings to keep it.", { address: stream.address });
    };
    const describe = (s) => [s.width && s.height ? `${s.width}×${s.height}` : "", s.encoding, s.fps ? `${s.fps} fps` : ""]
      .filter(Boolean).join(" · ");
    const ask = async (address, btn) => {
      btn.disabled = true;
      fill(streams, h("p", { class: "hint" }, t("Asking the camera for its streams …")));
      try {
        const res = await api("/api/cameras/network/streams", { method: "POST", body: { address, ...login() } });
        fill(streams,
          h("p", { class: "hint" }, t("Streams of this camera: the recommended one is light to decode and enough for the print check.")),
          res.profiles.map((s) => h("div", { class: "row local-cam" },
            h("span", {}, s.name, " ", h("small", { class: "muted" }, describe(s)),
              s.token === res.choice ? [" ", h("span", { class: "badge" }, t("recommended"))] : null),
            h("button", { class: "plain", type: "button", onclick: (e) => show(s, e.currentTarget) }, t("Preview")),
            h("button", { class: "plain", type: "button", onclick: () => use(s) }, t("Use")))));
      } catch (e) {
        fill(streams, h("p", { class: "notice" }, e.message));
      } finally {
        btn.disabled = false;
      }
    };
    const typed = h("input", { type: "text", placeholder: "192.168.1.50", "aria-label": t("IP address of the camera"),
      autocomplete: "off" });
    box.replaceChildren(h("div", {},
      h("p", { class: "hint" }, t("Network cameras (ONVIF) in the home network:")),
      r.container ? h("p", { class: "notice" }, t("AMPI runs in Docker and cannot search the home network from there. Enter the camera's IP address below.")) : null,
      r.cameras.length || r.container ? null : h("p", { class: "muted" }, t("No network camera answered. Many cameras only answer once ONVIF is switched on in their own settings; you can also enter the IP address.")),
      r.cameras.map((cam) => h("div", { class: "row local-cam" },
        h("span", {}, cam.name, " ", h("small", { class: "muted" }, [cam.hardware, cam.host].filter(Boolean).join(" · "))),
        h("button", { class: "plain", type: "button", onclick: (e) => ask(cam.xaddr, e.currentTarget) }, t("Show streams")))),
      h("div", { class: "row local-cam" }, typed,
        h("button", { class: "plain", type: "button", onclick: (e) => ask(typed.value.trim(), e.currentTarget) }, t("Show streams"))),
      h("p", { class: "hint" }, t("AMPI signs in with the user name and password under “Sign-in for a network camera”.")),
      streams, preview, status));
  };

  const pluginList = (S.plugins && S.plugins.plugins) || [];
  const sourceLabel = (source) => (source === "builtin" ? t("built in")
    : source === "folder" ? t("plugin folder") : t("Python package"));
  const typeOptions = (current) => kindOptions("printer", [["moonraker", "Klipper / Moonraker"],
    ["bambu", "Bambu Lab (LAN)"], ["flashforge", "FlashForge Creator 5 (LAN)"], ["reprap", "RepRapFirmware (Duet)"],
    ["octoprint", "OctoPrint"], ["prusalink", "PrusaLink (Prusa)"], ["marlin", "Marlin (USB)"], ...(current === "demo" ? [["demo", t("Demo (simulated)")]] : [])], current);
  const newPluginPrinter = (p) => ({ name: p.name, type: p.key, host: "", enabled: true, ...pluginDefaults(p) });
  // Stage 2 (docs/adr/0003): level B = Landlock holds a block in its own process away from the data folder
  const isolation = (S.plugins && S.plugins.isolation) || { level: "A" };
  const contained = isolation.level === "B";
  // Where a block runs and how far it is held in, as one line under its name
  const runtimeLine = (p) => {
    if (p.source === "builtin") return null;
    if (p.mode !== "process") return h("p", { class: "hint" }, t("Runs inside AMPI, with AMPI's rights."));
    const proc = p.process;
    const c = (proc && proc.state === "running" && proc.containment) || null;
    const held = c ? !!c.landlock : contained;
    const parts = [held
      ? t("Runs in its own process, contained (Landlock): no access to AMPI's data folder.")
      : t("Runs in its own process, not contained: it can still read AMPI's settings and access codes.")];
    if (held && (c ? c.network_limited : isolation.network) && !(p.permissions || []).includes("network")) {
      parts.push(t("No network connections."));
    }
    if (c && c.memory_mb) parts.push(t("Memory limit {mb} MB.", { mb: c.memory_mb }));
    if (proc && proc.state === "running" && proc.pid) parts.push(t("Process {pid}.", { pid: proc.pid }));
    else if (p.usable) parts.push(t("Starts on first use."));
    return h("p", { class: "hint" }, parts.join(" "));
  };
  const runtimeChoice = (p) => {
    if (p.source === "builtin" || !(p.runtime || []).includes("process") || !(p.runtime || []).includes("inprocess")) return null;
    const sel = h("select", { "aria-label": t("Where it runs"), disabled: S.access === "read", onchange: async (ev) => {
      const wanted = ev.target.value;
      if (wanted === "inprocess" && p.enabled
        && !(await confirmBox(t("Run “{name}” inside AMPI? Its code then runs with AMPI's rights.", { name: p.name }), t("Run inside AMPI")))) {
        ev.target.value = p.mode;
        return;
      }
      ev.target.disabled = true;
      try {
        await api(`/api/plugins/${encodeURIComponent(p.id)}`, { method: "PUT", body: { runtime: wanted } });
        renderSettings(true);
      } catch (e) {
        ev.target.value = p.mode;
        ev.target.disabled = false;
        toast(e.message, "warn");
      }
    } }, [["process", t("in its own process")], ["inprocess", t("inside AMPI")]].map(([value, label]) =>
      h("option", { value, selected: p.mode === value }, label)));
    return h("div", { class: "field" }, labeledField(t("Where it runs"), sel));
  };
  const togglePlugin = (p) => async (ev) => {
    const input = ev.target;
    const wanted = input.checked;
    if (wanted && p.source !== "builtin") {
      const sure = await confirmBox(switchOnQuestion(p), t("Switch on"));
      if (!sure) {
        input.checked = false;
        return;
      }
    }
    input.disabled = true;
    try {
      await api(`/api/plugins/${encodeURIComponent(p.id)}`, { method: "PUT", body: { enabled: wanted } });
      renderSettings(true);
    } catch (e) {
      input.checked = !wanted;
      input.disabled = S.access === "read";
      toast(e.message, "warn");
    }
  };
  const rescanPlugins = async (ev) => {
    ev.target.disabled = true;
    try {
      await api("/api/plugins/rescan", { method: "POST" });
      renderSettings(true);
    } catch (e) {
      ev.target.disabled = false;
      toast(e.message, "warn");
    }
  };

  const themeSelect = h("select", { onchange: (e) => applyTheme(e.target.value) },
    THEMES.map(([k, label]) => h("option", { value: k, selected: k === currentTheme() }, t(label))));
  // The setup assistant, again at any time: it adds to what is set up and changes nothing it is not asked to
  const wizard = h("fieldset", {}, h("legend", {}, t("Setup assistant")),
    h("div", { class: "setup-settings" }, ampiFigure("wave", 52, { label: false }),
      h("div", {}, h("p", { class: "hint" }, t("Ampi leads you through the setup again: it checks the computer, finds printers in your network and helps you choose the AI. Nothing you set up so far is lost.")),
        h("button", { class: "plain", type: "button", onclick: () => openSetup(true) }, t("Start the setup assistant")))));
  const look = h("fieldset", {}, h("legend", {}, t("Appearance")),
    h("div", { class: "fields" },
      elementField(t("Colour scheme (this device)"), themeSelect,
        t("The colour scheme of this browser or device only – every device keeps its own. It changes nothing in AMPI itself and needs no saving.")),
      field(t("Design for new screens"), "web.theme", "select",
        { options: [["", t("Built-in default (Industrial)")], ...THEMES.map(([k, label]) => [k, t(label)])],
          hint: t("For screens that have not chosen a design yet. A screen's own choice wins.") }),
      elementField(t("On-screen keyboard on this screen"),
        h("input", { type: "checkbox", checked: oskEnabled(), onchange: (e) => setOskEnabled(e.target.checked) }),
        t("Show a keyboard on this screen for touching keys")),
      field(t("Language (all devices, announcements and AI)"), "general.language", "select",
        { options: [["auto", t("automatic (system language)")], ["en", "English"], ["de", "Deutsch"]] })),
    h("p", { class: "hint" }, t("The design is stored per device. The language applies to AMPI as a whole, including spoken announcements. The design for new screens applies only to screens that have not chosen a design yet.")));

  // Bambu and RepRapFirmware report no lifetime print time: the hours before AMPI, which AMPI adds its own to
  const hoursBeforeField = (i) => field(t("Print hours so far (optional)"), `printers.${i}.print_hours_before`, "optnum",
    { step: "0.1", placeholder: t("e.g. 2500"), hint: t("Only for printers that do not report their own total (older Bambu firmware, RepRapFirmware): the hours before AMPI, which AMPI adds every print it records to. The maintenance counters stay as they are.") });
  const printers = h("fieldset", {}, h("legend", {}, t("Printers")),
    c.printers.length ? null : h("p", { class: "muted" }, t("No printer set up yet.")),
    c.printers.map((p, i) => h("div", { class: "printer-box" },
      h("div", { class: "fields" },
        field(t("Name"), `printers.${i}.name`),
        field(t("Type"), `printers.${i}.type`, "select", { options: typeOptions(p.type), onchange: rerender }),
        p.type !== "marlin" ? field(t("Address (IP or host name)"), `printers.${i}.host`, "text", { placeholder: "192.168.1.50" }) : null,
        ...(p.type === "bambu" ? [
          field(t("Serial number"), `printers.${i}.serial`),
          field(t("Access code (LAN)"), `printers.${i}.access_code`, "secret", { hint: t("Shown on the printer in the network or LAN Only settings.") }),
          field(t("Model series"), `printers.${i}.model`, "select", { options: [["p1", "P1P / P1S"], ["a1", "A1"], ["a1mini", "A1 mini"], ["x1", "X1 / X1C / X1E"], ["p2", "P2S"], ["p3c", "P3C"], ["h2", "H2D / H2D Pro"], ["h2s", "H2S"], ["h2c", "H2C"], ["h3c", "H3C"]] }),
          field(t("Allow control (developer mode only)"), `printers.${i}.control`, "bool", { wide: true }),
          hoursBeforeField(i),
        ] : p.type === "reprap" ? [
          field(t("Port"), `printers.${i}.port`, "num", { hint: t("80 unless the web interface runs on another port.") }),
          field(t("Password (optional)"), `printers.${i}.password`, "secret", { hint: t("Only if a password is set on the printer (M551).") }),
          hoursBeforeField(i),
        ] : p.type === "flashforge" ? [
          field(t("Serial number"), `printers.${i}.serial`, "text", { hint: t("Printer settings, under About or Network.") }),
          field(t("Check code (LAN)"), `printers.${i}.access_code`, "secret", { hint: t("Shown on the printer under Settings → Network → LAN Only, once LAN-only mode is on.") }),
          field(t("Model"), `printers.${i}.model`, "select", { options: [["creator5", "Creator 5"], ["creator5pro", "Creator 5 Pro"]] }),
          field(t("Test sending files"), `printers.${i}.send_test`, "bool", { wide: true, hint: t("Firmware 2.0.2 or later. Files go out as OrcaSlicer sends them, only from the send card; watch the printer's display while a file goes out.") }),
        ] : p.type === "octoprint" ? [
          field(t("Port"), `printers.${i}.port`, "num", { hint: t("80 unless the OctoPrint web interface runs on another port.") }),
          field(t("Path (only if OctoPrint is behind a prefix, usually empty)"), `printers.${i}.path`, "text"),
          field(t("API key"), `printers.${i}.api_key`, "secret", { hint: t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.") }),
        ] : p.type === "prusalink" ? [
          field(t("Port"), `printers.${i}.port`, "num", { hint: t("80 unless the web interface runs on another port.") }),
          field(t("User name"), `printers.${i}.username`, "text", { placeholder: "maker", hint: t("Usually maker; on a Raspberry Pi PrusaLink the name you chose there.") }),
          field(t("Password (shown on the printer)"), `printers.${i}.password`, "secret"),
        ] : p.type === "moonraker" ? [
          field(t("Port"), `printers.${i}.port`, "num", { hint: t("80 via the web interface, 7125 directly to Moonraker.") }),
          field(t("API key (optional)"), `printers.${i}.api_key`, "secret"),
        ] : p.type === "marlin" ? [
          field(t("Serial port"), `printers.${i}.port`, "text", { placeholder: "COM3", hint: t("The USB serial port of the board on the computer AMPI runs on, e.g. COM3 or /dev/ttyUSB0. AMPI opens it only when you press Connect.") }),
          field(t("Baud rate"), `printers.${i}.baud`, "select", { options: [[115200, "115200"], [250000, "250000"]], hint: t("Connect uses only this rate. The setup check tries 115200 first, then 250000.") }),
          field(t("Allow an unverified port"), `printers.${i}.allow_unverified_port`, "bool", { wide: true, hint: t("Only switch this on if you are sure no other program has the port open: AMPI then opens a port it could not verify, after this warning.") }),
        ] : pluginFieldsFor("printer", p.type, `printers.${i}`)),
        field(t("Camera URL (optional)"), `printers.${i}.camera_url`, "text", { placeholder: t("empty = detect automatically") }),
        // a closed group keeps its inputs, so collectConfig() reads them; open when a sign-in is set
        h("details", { class: "advanced camera-login", open: !!(p.camera_user || p.camera_password) },
          h("summary", {}, t("Sign-in for a network camera")),
          h("div", { class: "fields" },
            field(t("User name"), `printers.${i}.camera_user`, "text", { placeholder: "admin" }),
            field(t("Password"), `printers.${i}.camera_password`, "secret"))),
        field(t("Use this printer"), `printers.${i}.enabled`, "bool")),
      h("div", { class: "row", style: "margin-top:8px" },
        h("button", { class: "plain", type: "button", onclick: testPrinter(i) }, t("Test connection")),
        h("button", { class: "plain", type: "button", onclick: pickLocalCamera(i) }, t("Use a USB camera")),
        h("button", { class: "plain", type: "button", onclick: pickNetworkCamera(i) }, t("Find a network camera")),
        h("button", { class: "ghost", type: "button", onclick: () => {
          S.config = collectConfig();
          S.config.printers.splice(i, 1);
          renderSettings(false);
        } }, t("Remove printer"))),
      h("p", { class: "test-result", hidden: true, "aria-live": "polite" }),
      h("div", { class: "local-cams", hidden: true }))),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: t("New printer"), type: "moonraker", host: "", port: 80, enabled: true }) }, t("Add Klipper printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "Bambu Lab", type: "bambu", host: "", serial: "", access_code: "", model: "p1", enabled: true }) }, t("Add Bambu printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "Creator 5", type: "flashforge", host: "", serial: "", access_code: "", model: "creator5", enabled: true }) }, t("Add FlashForge printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "Duet", type: "reprap", host: "", port: 80, password: "", enabled: true }) }, t("Add RepRapFirmware printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "OctoPrint", type: "octoprint", host: "", port: 80, path: "", api_key: "", enabled: true }) }, t("Add OctoPrint printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "PrusaLink", type: "prusalink", host: "", port: 80, username: "maker", password: "", enabled: true }) }, t("Add PrusaLink printer")),
      h("button", { class: "plain", type: "button", onclick: addPrinter({ name: "Marlin (USB)", type: "marlin", port: "", baud: 115200, allow_unverified_port: false, enabled: true }) }, t("Add Marlin printer")),
      ...usablePlugins("printer").map((p) => h("button", { class: "plain", type: "button",
        onclick: addPrinter(newPluginPrinter(p)) }, t("Add {name}", { name: p.name })))),
    h("p", { class: "hint" }, t("Bambu Lab: monitoring works in cloud mode; control from AMPI needs LAN Only mode with developer mode.")),
    h("div", { class: "fields" }, field(t("Load HMS texts from Bambu Lab (all Bambu printers)"), "bambu.hms_texts", "bool", { wide: true })),
    h("p", { class: "hint" }, t("When a Bambu printer reports an HMS message or a print error, AMPI loads Bambu Lab's texts for its model once and keeps them; only the language and the model code are sent. Without them AMPI shows the code and, for an AMS, the slot.")),
    h("p", { class: "hint" }, t("FlashForge Creator 5: AMPI uses the printer's LAN interface, which only answers in LAN-only mode. Moving the head and extruding are not possible over it.")),
    h("p", { class: "hint" }, t("RepRapFirmware (Duet): AMPI connects like Duet Web Control, directly to the board or to the Raspberry Pi in SBC mode. Enter the camera URL from the Duet Web Control settings if there is a camera.")));

  const blocks = S.plugins ? h("fieldset", {}, h("legend", {}, t("Building blocks")),
    h("p", { class: "hint" }, contained
      ? t("This system can contain building blocks in their own process (Landlock): they cannot read AMPI's data folder and need the permission “network” for connections.")
      : t("This system cannot contain building blocks: one in its own process is protected against crashes, hangs and running out of memory, but it can still read AMPI's settings and access codes.")),
    pluginList.length ? null : h("p", { class: "muted" }, t("No building blocks found.")),
    pluginList.map((p) => h("div", { class: "printer-box" },
      h("div", { class: "row", style: "justify-content:space-between;align-items:flex-start" },
        h("div", { class: "plugin-info" },
          h("b", {}, p.name), " ", h("span", { class: "muted" }, p.version), " ",
          h("span", { class: "badge" }, sourceLabel(p.source)),
          p.description ? h("p", { class: "hint" }, p.description) : null,
          p.permissions && p.permissions.length
            ? h("p", { class: "hint" }, t("Permissions: {permissions}", { permissions: p.permissions.join(", ") })) : null,
          runtimeLine(p),
          p.problem ? h("p", { class: "notice" }, p.problem) : null,
          !p.problem && p.process && p.process.error ? h("p", { class: "notice" }, p.process.error) : null),
        h("div", { class: "plugin-switches" },
          runtimeChoice(p),
          (() => {
            const own = h("input", { type: "checkbox", checked: !!p.enabled, disabled: S.access === "read",
              onchange: togglePlugin(p) });
            return h("div", { class: "field check" }, own, h("label", { for: own.id = `fld-${++fieldHelpSeq}` }, h("span", {}, t("Enabled"))));
          })())))),
    h("p", { class: "hint" }, t("Plugin folder: {folder}", { folder: S.plugins.folder || "" })),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: rescanPlugins }, t("Search again"))),
    h("p", { class: "hint" }, t("New building blocks start switched off. One from outside runs in its own process when it allows that, otherwise inside AMPI with its rights – only switch on building blocks you trust."))) : null;

  const providers = c.ai.providers || [];
  const builtInKinds = [["openai", t("OpenAI-compatible (llama.cpp, Ollama, OpenAI, Gemini …)")],
    ["anthropic", t("Claude (Anthropic API)")],
    ["chatgpt_plan", t("ChatGPT plan (sign in with ChatGPT)")]];
  const efforts = [["", t("model default")], ["low", t("low (fastest)")], ["medium", t("medium")], ["high", t("high")]];
  const thinking = [["", t("model default")], ["none", t("none (fastest)")], ["low", t("low")], ["medium", t("medium")], ["high", t("high")]];
  const changeProviders = (fn) => () => {
    S.config = collectConfig();
    fn(S.config.ai.providers);
    renderSettings(false);
  };
  const move = (i, d) => changeProviders((list) => {
    const j = i + d;
    if (j >= 0 && j < list.length) [list[i], list[j]] = [list[j], list[i]];
  });
  const ai = h("fieldset", {}, h("legend", {}, t("AI")),
    h("div", { class: "fields" },
      field(t("AI on"), "ai.enabled", "bool"),
      field(t("May control printers (with confirmation)"), "ai.use_tools", "bool"),
      field(t("Time limit (seconds)"), "ai.timeout_s", "num", { hint: t("Be generous: switching models can take a minute.") })),
    h("details", { class: "advanced" }, h("summary", {}, t("Advanced")),
      h("div", { class: "fields" },
        field(t("Sampling temperature"), "ai.temperature", "num", { step: "0.1", hint: t("OpenAI-compatible providers only.") }),
        field(t("Max. reply length in tokens"), "ai.max_tokens", "num", { hint: t("OpenAI-compatible providers only.") }),
        field(t("Additional instructions"), "ai.extra_instructions", "textarea", { wide: true }))),
    h("h4", {}, t("Providers")),
    h("p", { class: "hint" }, t("The first active provider answers. If it cannot be reached, the next one takes over – e.g. the local model first and Claude as a fallback while the local server is busy.")),
    h("p", { class: "hint" }, t("Model with image input for the camera, the AI watcher and label photos: qwen3-vl:4b-instruct runs without a graphics card too (mini PC or notebook with 8 GB RAM) and is reliable in the chat; qwen3.5:4b found the most failures in our test and writes its reasons in your language; qwen3-vl:8b-instruct with a graphics card with 8 GB or a Mac with 16 GB. gemma4 checks images well but used the tools unreliably in the chat. A Raspberry Pi is too slow for image models: run the model on another computer in your network, or use a cloud model.")),
    h("p", { class: "hint" }, t("Ollama: set the context length to 16384 (Ollama app: Settings → Context length; server: OLLAMA_CONTEXT_LENGTH=16384). With its default of 4096 on smaller graphics cards, Ollama cuts AMPI's requests without notice and the answers miss the printer data.")),
    providers.map((p, i) => h("div", { class: "printer-box" },
      h("div", { class: "fields" },
        field(t("Name"), `ai.providers.${i}.name`),
        field(t("Kind"), `ai.providers.${i}.kind`, "select", { options: kindOptions("ai", builtInKinds, p.kind || "openai"), onchange: rerender }),
        field(t("Provider active"), `ai.providers.${i}.enabled`, "bool"),
        ...((p.kind || "openai") === "openai" || p.kind === "anthropic" || p.kind === "chatgpt_plan" ? [] : pluginFieldsFor("ai", p.kind, `ai.providers.${i}`)),
        ...(p.kind === "anthropic" ? [
          field(t("API key (Claude Console)"), `ai.providers.${i}.api_key`, "secret", { hint: t("Billed by usage. A Claude Pro/Max subscription does not cover third-party apps.") }),
          modelField(i, p, "claude-opus-5-5"),
          h("details", { class: "advanced" }, h("summary", {}, t("Advanced")),
            h("div", { class: "fields" },
              field(t("Thinking effort"), `ai.providers.${i}.effort`, "select", { options: efforts, hint: t("“low” answers fastest – good for voice control.") }))),
        ] : p.kind === "chatgpt_plan" ? chatgptPlanFields(i, p) : (p.kind || "openai") === "openai" ? [
          field(t("Base URL"), `ai.providers.${i}.base_url`, "text", { placeholder: "http://localhost:11434/v1", hint: t("llama.cpp (…:8080/v1), Ollama (…:11434/v1), LM Studio (…:1234/v1), OpenAI (https://api.openai.com/v1), Gemini (https://generativelanguage.googleapis.com/v1beta/openai)") }),
          field(t("API key (if needed)"), `ai.providers.${i}.api_key`, "secret"),
          modelField(i, p, t("empty = currently loaded model")),
          h("details", { class: "advanced" }, h("summary", {}, t("Advanced")),
            h("div", { class: "fields" },
              field(t("Send temperature"), `ai.providers.${i}.send_temperature`, "bool"),
              field(t("Thinking effort"), `ai.providers.${i}.effort`, "select", { options: thinking, hint: t("Models such as qwen3.5 or gemma4 think before every answer. “none” answers faster; image checks always run without thinking.") }))),
        ] : [])),
      h("datalist", { id: `models-${i}` }, (AI_MODELS[p.id] || []).map((m) => h("option", { value: m.id }, modelLabel(m)))),
      h("div", { class: "row", style: "margin-top:8px" },
        h("button", { class: "plain", type: "button", onclick: () => loadModels(i) }, t("Load models")),
        h("button", { class: "plain", type: "button", onclick: () => testAI(i) }, t("Test")),
        h("button", { class: "ghost", type: "button", title: t("move up"), onclick: move(i, -1), disabled: i === 0 }, "▲"),
        h("button", { class: "ghost", type: "button", title: t("move down"), onclick: move(i, 1), disabled: i === providers.length - 1 }, "▼"),
        h("button", { class: "ghost", type: "button", onclick: changeProviders((list) => list.splice(i, 1)) }, t("Remove")),
        h("span", { class: "muted", id: `ai-result-${i}` })))),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: changeProviders((list) => list.push({ name: t("AI server"), kind: "openai", base_url: "", enabled: true, send_temperature: true })) }, t("Add OpenAI-compatible provider")),
      h("button", { class: "plain", type: "button", onclick: changeProviders((list) => list.push({ name: "Claude", kind: "anthropic", model: "claude-opus-5-5", effort: "low", enabled: true })) }, t("Add Claude")),
      h("button", { class: "plain", type: "button", onclick: changeProviders((list) => list.push({ name: "ChatGPT", kind: "chatgpt_plan", enabled: true })) }, t("Add ChatGPT plan")),
      ...usablePlugins("ai").map((p) => h("button", { class: "plain", type: "button",
        onclick: changeProviders((list) => list.push({ name: p.name, kind: p.key, enabled: true, ...pluginDefaults(p) })) },
        t("Add {name}", { name: p.name })))),
    // Images may go to another provider than the chat, e.g. the ChatGPT plan for the camera and Claude for the chat;
    // only saved providers have an id to choose
    h("div", { class: "fields" },
      field(t("Provider for images"), "ai.image_provider", "select", {
        options: [["", t("Same order as the list")], ...providers.filter((p) => p.id).map((p) => [p.id, p.enabled === false
          ? t("{name} (switched off)", { name: p.name || p.id }) : p.name || p.id])],
        hint: t("Camera checks, a look at a camera and label photos. If it cannot answer, the others follow in their order.") })));

  const tp = c.tts.provider;
  const tts = h("fieldset", {}, h("legend", {}, t("Speech output")),
    h("div", { class: "fields" },
      field(t("Provider"), "tts.provider", "select", { options: kindOptions("tts", [["browser", t("Browser (device voice)")], ["openai", t("OpenAI-compatible server")], ["ssh", t("SSH command (e.g. Mac mini)")], ["elevenlabs", t("ElevenLabs (cloud)")]], tp), onchange: rerender }),
      tp === "browser" ? null : field(t("Spell out numbers"), "tts.spell_numbers", "bool"),
      "speechSynthesis" in window ? deviceVoiceField() : null,
      ...(tp === "openai" ? [
        field(t("Base URL"), "tts.openai.base_url", "text", { placeholder: "http://host:8880/v1" }),
        field(t("API key"), "tts.openai.api_key", "secret"),
        field(t("Model"), "tts.openai.model"),
        field(t("Voice"), "tts.openai.voice"),
        field(t("Format"), "tts.openai.format", "select", { options: [["mp3", "mp3"], ["wav", "wav"], ["opus", "opus"]] }),
      ] : []),
      tp === "openai" ? advancedDetails(field(t("Extra fields (JSON)"), "tts.openai.extra", "json", { wide: true })) : null,
      ...(tp === "ssh" ? [
        field(t("SSH target"), "tts.ssh.host", "text", { placeholder: "user@speech-box.local" }),
        field(t("Key file"), "tts.ssh.key_file", "text", { placeholder: "~/.ssh/id_ed25519_ampi" }),
        field(t("Command on the target"), "tts.ssh.remote_command"),
        field(t("Input format"), "tts.ssh.stdin", "select", { options: [["json", t("JSON with an “input” field")], ["text", t("plain text")]] }),
        field(t("Time limit (seconds)"), "tts.ssh.timeout_s", "num"),
        advancedDetails(field(t("JSON fields (model, reference voice …)"), "tts.ssh.payload", "json", { wide: true, hint: t("Sent via stdin together with the text in the “input” field. Expected output: WAV or MP3.") })),
      ] : []),
      ...(tp === "elevenlabs" ? [
        field(t("API key"), "tts.elevenlabs.api_key", "secret"),
        field(t("Voice"), "tts.elevenlabs.voice_id", "text", { list: "eleven-voices", placeholder: t("Voice ID"), hint: t("“Load voices” lists the voices of your ElevenLabs account; the field takes the voice ID.") }),
        field(t("Model"), "tts.elevenlabs.model", "text", { placeholder: "eleven_multilingual_v2", hint: t("eleven_multilingual_v2 sounds best, eleven_flash_v2_5 answers fastest and costs fewer credits.") }),
        field(t("Format"), "tts.elevenlabs.format", "select", { options: [["mp3_44100_128", "MP3 128 kbit/s"], ["mp3_44100_64", "MP3 64 kbit/s"], ["mp3_22050_32", "MP3 32 kbit/s"]] }),
        advancedDetails(field(t("Extra fields (JSON)"), "tts.elevenlabs.extra", "json", { wide: true, hint: t("E.g. voice_settings with stability and speed. Every announcement uses credits of your ElevenLabs plan.") })),
        h("datalist", { id: "eleven-voices" }),
      ] : []),
      ...pluginFieldsFor("tts", tp, `tts.${tp}`)),
    h("div", { class: "row" },
      tp === "elevenlabs" ? h("button", { class: "plain", type: "button", onclick: loadVoices }, t("Load voices")) : null,
      h("button", { class: "plain", type: "button", onclick: testTTS }, t("Play sample")),
      h("span", { class: "muted", id: "tts-result" })));

  const sp = c.stt.provider;
  const stt = h("fieldset", {}, h("legend", {}, t("Speech recognition")),
    h("div", { class: "fields" },
      field(t("Provider"), "stt.provider", "select", { options: kindOptions("stt", [["browser", t("Browser (Chrome/Edge/Safari)")], ["openai", t("OpenAI-compatible server")], ["ssh", t("SSH command (e.g. Mac mini)")], ["elevenlabs", t("ElevenLabs (cloud)")]], sp), onchange: rerender }),
      field(t("Language"), "stt.language", "text", { placeholder: t("empty = same as AMPI"), hint: t("Language code such as de or en.") }),
      ...(sp === "openai" ? [
        field(t("Base URL"), "stt.openai.base_url"),
        field(t("API key"), "stt.openai.api_key", "secret"),
        field(t("Model"), "stt.openai.model"),
      ] : []),
      ...(sp === "ssh" ? [
        field(t("SSH target"), "stt.ssh.host", "text", { placeholder: "user@speech-box.local" }),
        field(t("Key file"), "stt.ssh.key_file", "text", { placeholder: "~/.ssh/id_ed25519_ampi" }),
        field(t("Command on the target"), "stt.ssh.remote_command", "text", { hint: t("{lang} is replaced by the language. Input: WAV (16 kHz, mono) via stdin, output: text.") }),
        field(t("Time limit (seconds)"), "stt.ssh.timeout_s", "num"),
      ] : []),
      ...(sp === "elevenlabs" ? [
        field(t("API key"), "stt.elevenlabs.api_key", "secret"),
        field(t("Model"), "stt.elevenlabs.model", "text", { placeholder: "scribe_v2" }),
      ] : []),
      ...pluginFieldsFor("stt", sp, `stt.${sp}`)),
    h("p", { class: "hint" }, sp === "browser"
      ? t("Browser recognition sends the recording to the browser vendor's service.")
      : t("The microphone only works over HTTPS or on localhost.")));

  const announce = h("fieldset", {}, h("legend", {}, t("Announcements")),
    h("p", { class: "hint" }, t("The switch at the top only mutes this device; here you allow announcements for all devices.")),
    h("div", { class: "fields" },
      field(t("Allow announcements (all devices)"), "announce.enabled", "bool"),
      field(t("Read the assistant's replies aloud"), "announce.speak_chat_replies", "bool")),
    ...eventSwitches(),
    h("h4", {}, t("Quiet hours")),
    h("div", { class: "fields" },
      field(t("Quiet hours on"), "announce.quiet_hours.enabled", "bool"),
      field(t("from"), "announce.quiet_hours.start", "time"),
      field(t("to"), "announce.quiet_hours.end", "time"),
      field(t("Still announce critical alerts"), "announce.quiet_hours.allow_critical", "bool")),
    h("p", { class: "hint" }, t("Announcements play on every open AMPI page whose switch at the top right shows “Sound here: on”. That switch is set per device and starts off.")));

  const rules = h("fieldset", {}, h("legend", {}, t("Monitoring")),
    h("div", { class: "fields" },
      field(t("Report “unreachable” after (seconds)"), "rules.offline_after_s", "num"),
      field(t("Announce progress at (%)"), "rules.milestones", "list", { placeholder: "50, 90" }),
      field(t("Check temperature deviation"), "rules.temp_deviation.enabled", "bool"),
      field(t("Deviation from (°C)"), "rules.temp_deviation.delta_c", "num"),
      field(t("for longer than (seconds)"), "rules.temp_deviation.after_s", "num"),
      field(t("Reaction to a deviation"), "rules.temp_deviation.action", "select", { options: actionOptions() }),
      field(t("Check temperature limits"), "rules.temp_limit.enabled", "bool"),
      field(t("Nozzle limit (°C)"), "rules.temp_limit.nozzle_c", "num"),
      field(t("Bed limit (°C)"), "rules.temp_limit.bed_c", "num"),
      field(t("Chamber limit (°C)"), "rules.temp_limit.chamber_c", "num"),
      field(t("Reaction to a limit"), "rules.temp_limit.action", "select", { options: actionOptions() }),
      field(t("Check heating without a print"), "rules.heating_idle.enabled", "bool"),
      field(t("after (minutes)"), "rules.heating_idle.after_min", "num"),
      field(t("Reaction to idle heating"), "rules.heating_idle.action", "select", { options: [["none", t("announce only")], ["heaters_off", t("heaters off")]] }),
      field(t("Watch hotend fans"), "rules.fan_watch.enabled", "bool"),
      field(t("stopped for longer than (seconds)"), "rules.fan_watch.after_s", "num"),
      field(t("Reaction to a stopped hotend fan"), "rules.fan_watch.action", "select", { options: actionOptions() }),
      field(t("Check AMS humidity"), "rules.ams_humidity.enabled", "bool"),
      field(t("Humidity limit (%)"), "rules.ams_humidity.max_pct", "num")),
    h("p", { class: "hint" }, t("Automatic reactions act on the printer directly. They are a safety net, not a replacement for supervision.")));

  const server = h("fieldset", {}, h("legend", {}, t("Server")),
    h("div", { class: "fields" },
      field(t("Access token"), "server.access_token", "secret", { hint: t("Full access. Required while AMPI can be reached over the network; AMPI creates one there on its first start (show it with “ampi token”). Empty = no sign-in, only on this computer.") }),
      field(t("Monitoring token (optional)"), "server.read_token", "secret", { hint: t("Shows status, camera, history and statistics, but allows no control and no settings – for a dashboard or Home Assistant.") }),
      field(t("Token for AI clients (MCP only)"), "server.mcp_token", "secret", {
        hint: t("Valid only at {mcp}, not for this page. Use it for Claude and other AI clients – also when AMPI is published with Tailscale Funnel. “ampi token --mcp” creates one.", { mcp: `${location.origin}/mcp` }),
        after: h("button", { class: "plain", type: "button", onclick: (ev) => {
          const input = ev.target.closest(".field").querySelector("input");
          input.value = randomToken();
          input.dispatchEvent(new Event("input", { bubbles: true }));      // collectConfig() reads the field itself
        } }, t("New token")) })),
    h("p", { class: "hint" }, t("For other programs, with a token as “Authorization: Bearer …”: AI clients (MCP) at {mcp}, Prometheus metrics at {metrics}.", { mcp: `${location.origin}/mcp`, metrics: `${location.origin}/metrics` })));

  const u = S.update || {};
  const state = u.error ? u.error
    : !u.checked ? t("Not checked yet.")
      : u.available ? updateText(u) : t("Up to date (checked {time}).", { time: fmtDate(u.checked) });
  const updates = h("fieldset", {}, h("legend", {}, t("Updates")),
    h("div", { class: "fields" },
      field(t("Check for updates"), "updates.check", "bool"),
      field(t("Check every (hours)"), "updates.interval_h", "num", { step: "1" })),
    h("p", { class: "hint" }, t("Installed: AMPI {version} – {kind}", { version: u.version || "?", kind: t(UPDATE_KINDS[u.kind] || "Installer") }),
      u.commit ? ` · ${u.commit.slice(0, 7)}` : ""),
    h("p", { class: "hint" }, state),
    h("div", { class: "row" }, h("button", { class: "plain", type: "button", onclick: async (ev) => {
      ev.target.disabled = true;
      try {
        S.update = await api("/api/update/check", { method: "POST" });
        renderUpdate();
        rerender();
      } catch (e) {
        toast(e.message, "warn");
        ev.target.disabled = false;
      }
    } }, t("Check now"))),
    h("p", { class: "hint" }, t("AMPI asks GitHub several times a day whether there is something newer. Installed from the source, every new change on the main branch counts; the installers and the Docker image get releases. An update is never installed while a printer prints or preheats.")));

  const backups = backupSettings();
  const phone = phoneSettings();

  // Webhooks: new ones only get their id when saved, so a test saves first and looks the webhook up by index
  const hooks = c.webhooks || [];
  const changeHooks = (fn) => () => {
    S.config = collectConfig();
    S.config.webhooks = S.config.webhooks || [];
    fn(S.config.webhooks);
    renderSettings(false);
  };
  const testHook = (i) => async () => {
    if (!(await saveSettings(true))) return;
    const hook = (S.config.webhooks || [])[i];
    if (!hook) return;
    try {
      const r = await api(`/api/webhooks/${encodeURIComponent(hook.id)}/test`, { method: "POST" });
      if (r.ok) toast(t("Test message sent."));
      else toast(t("The webhook failed: {error}", { error: r.error }), "warn");
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const webhooks = h("fieldset", {}, h("legend", {}, t("Webhooks")),
    hooks.length ? null : h("p", { class: "muted" }, t("No webhook set up yet.")),
    hooks.map((w, i) => h("div", { class: "printer-box" },
      h("div", { class: "fields" },
        field(t("Name"), `webhooks.${i}.name`),
        field(t("Address (URL)"), `webhooks.${i}.url`, "text", { placeholder: "https://ntfy.sh/your-topic" }),
        field(t("Format"), `webhooks.${i}.format`, "select", { options: kindOptions("notify",
          [["json", t("JSON (Home Assistant, own scripts)")], ["ntfy", "ntfy"], ["discord", "Discord"], ["slack", "Slack"]],
          w.format), onchange: rerender }),
        field(t("Events"), `webhooks.${i}.events`, "select", { options: [["important", t("important events")], ["jobs", t("print jobs only")], ["all", t("all events")]] }),
        field(t("Secret for the signature (optional)"), `webhooks.${i}.secret`, "secret", { hint: t("JSON only: AMPI signs the body with HMAC-SHA256 in the X-AMPI-Signature header.") }),
        field(t("Webhook active"), `webhooks.${i}.enabled`, "bool"),
        ...pluginFieldsFor("notify", w.format, `webhooks.${i}`)),
      h("div", { class: "row", style: "margin-top:8px" },
        h("button", { class: "plain", type: "button", onclick: testHook(i) }, t("Send test")),
        h("button", { class: "ghost", type: "button", onclick: changeHooks((list) => list.splice(i, 1)) }, t("Remove webhook"))))),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: changeHooks((list) => list.push({ name: "Webhook", url: "", format: "json", events: "important", secret: "", enabled: true })) }, t("Add webhook"))),
    h("p", { class: "hint" }, t("AMPI sends the chosen events to other services, e.g. ntfy for push messages on the phone, or Home Assistant.")));

  const cams = Object.values(S.states).filter((s) => s.camera);
  const visionPrinter = h("select", { "aria-label": t("Printer") }, cams.map((s) => h("option", { value: s.id }, s.name)));
  const testVision = async () => {
    if (!visionPrinter.value || !(await saveSettings(true))) return;
    toast(t("Checking the camera image …"));
    try {
      const r = await api(`/api/vision/${encodeURIComponent(visionPrinter.value)}/test`, { method: "POST" });
      if (r.error) toast(r.error, "warn");
      else if (r.score !== undefined) toast(t("Score {score} ({boxes} detections).", { score: r.score.toFixed(2), boxes: r.boxes }));
      else {
        const vars = { confidence: Math.round(r.confidence * 100), reason: r.reason };
        toast(r.failure ? t("Possible failure ({confidence} %): {reason}", vars) : t("No failure seen ({confidence} %): {reason}", vars));
      }
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const vision = h("fieldset", {}, h("legend", {}, t("Image recognition")),
    h("div", { class: "fields" },
      field(t("Check camera images while printing"), "vision.enabled", "bool", { wide: true }),
      field(t("Detection service"), "vision.backend", "select", { options: kindOptions("vision", [["ai", t("AI model with image input (AI providers)")], ["obico", t("Obico ML API (self-hosted)")]], c.vision.backend), onchange: rerender }),
      field(t("Seconds between checks"), "vision.interval_s", "num", { hint: t("AI: 60 or more, each check is a request. Obico: 10 to 20.") }),
      field(t("Sensitivity (0.5–2)"), "vision.sensitivity", "num", { step: "0.1", hint: t("0.5 to 2. Higher reports earlier, but also gives more false alarms.") }),
      field(t("Reaction to a finding"), "vision.action", "select", { options: [["none", t("announce only")], ["pause", t("pause the print")]] }),
      ...(c.vision.backend === "obico" ? [
        field(t("Address of the Obico ML API"), "vision.obico_url", "text", { placeholder: "http://192.168.1.50:3333" }),
        field(t("Token of the ML API (optional)"), "vision.obico_token", "secret"),
        field(t("Address under which the ML API reaches AMPI"), "vision.frame_url", "text", { placeholder: "http://192.168.1.50:8770", hint: t("The ML API fetches each image from AMPI itself, under a random address that is valid for one check.") }),
      ] : []),
      ...pluginFieldsFor("vision", c.vision.backend, `vision.${c.vision.backend}`)),
    cams.length ? h("div", { class: "row" }, visionPrinter, h("button", { class: "plain", type: "button", onclick: testVision }, t("Test with the current image"))) : null,
    h("h4", { class: "dev-sub" }, t("Live camera")),
    h("div", { class: "fields" },
      field(t("Frames per second in the large view"), "camera.live_fps", "num",
        { step: "1", hint: t("1 to 15. While the large camera view is open, AMPI holds one connection to the camera. Bambu A1, A1 mini and P1 send about one image a second, the Snapmaker U1 about four.") })),
    h("h4", { class: "dev-sub" }, t("AI watcher")),
    S.client.ai_ready ? null : h("p", { class: "notice" }, t("The AI watcher and the image check with an AI model only run while the assistant is on: Settings → AI, “AI on” and an active provider that answers.")),
    h("div", { class: "fields" },
      field(t("Print progress monitoring"), "watch.process", "bool", { wide: true, hint: t("Watch the course of every print: no progress, the spool running out.") }),
      field(t("Minutes without progress"), "watch.stall_min", "num", { hint: t("At least three times the longest layer so far.") }),
      field(t("Warn below this many grams on the spool"), "watch.low_filament_g", "num", { hint: t("Spools assigned in the filament library; 0 = off.") }),
      field(t("AI report with suggestions after every print"), "watch.report", "bool", { wide: true }),
      field(t("Report only for prints longer than (minutes)"), "watch.report_min_min", "num")),
    h("p", { class: "hint" }, t("Works for every printer with a camera, independent of the printer's own detection. The first five minutes of a print are ignored, and the AI engine needs two hits in a row.")));

  // Material profiles: one row each; preheat value plus the recommended range for nozzle and bed
  const changeMaterials = (fn) => () => {
    S.config = collectConfig();
    S.config.materials = S.config.materials || { hold_min: 15, profiles: [] };
    fn(S.config.materials.profiles);
    renderSettings(false);
  };
  const addDefaults = async () => {
    try {
      const { defaults } = await api("/api/materials");
      changeMaterials((list) => {
        const have = new Set(list.map((p) => p.name.toUpperCase()));
        for (const p of defaults) if (!have.has(p.name.toUpperCase())) list.push({ ...p });
      })();
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const cell = (path, type, label, opts = {}) => {
    const value = getPath(S.config, path);
    const id = `fld-${++fieldHelpSeq}`;
    const help = helpFor(path);
    const el = type === "bool" ? h("input", { type: "checkbox", checked: !!value, "aria-label": label })
      : h("input", { type: type === "num" ? "number" : "text", value: value ?? "", step: type === "num" ? "1" : null, min: type === "num" ? "0" : null,
        class: type === "num" ? "num" : null, placeholder: opts.placeholder || "", "aria-label": label });
    el.id = id;
    if (help) el.setAttribute("aria-describedby", `help-${id}`);
    fields.push({ path, type, el });
    return help ? [el, h("span", { class: "sr-only", id: `help-${id}` }, help)] : [el];
  };
  const temps = (i, kind, name) => h("div", { class: "temps" },
    cell(`materials.profiles.${i}.${kind}`, "num", kind === "nozzle" ? t("{material}: preheat nozzle", { material: name }) : t("{material}: preheat bed", { material: name })),
    h("span", { class: "muted" }, " "),
    cell(`materials.profiles.${i}.${kind}_min`, "num", t("{material}: lowest recommended", { material: name })),
    "–",
    cell(`materials.profiles.${i}.${kind}_max`, "num", t("{material}: highest recommended", { material: name })));
  const profiles = (c.materials && c.materials.profiles) || [];
  // The "?" of a column explains the first profile's value of that column (materials.profiles[].nozzle, …)
  const colHelp = (key, label, help = helpFor(`materials.profiles.0.${key}`)) => {
    const bits = helpBits(label, help);
    return help ? [bits.label, bits.helpBtn, bits.described] : bits.label;
  };
  const materials = h("fieldset", {}, h("legend", {}, t("Materials")),
    h("p", { class: "hint" }, t("“Preheat” in the control tab and the assistant take their temperatures from here. Per material: the preheat value, then the recommended range. A heat soak heats only the bed for that long, so a closed build chamber warms up (ABS, ASA).")),
    h("div", { class: "table-wrap" }, h("table", { class: "materials" },
      h("thead", {}, h("tr", {},
        h("th", {}, colHelp("name", t("Material"))), h("th", {}, colHelp("nozzle", t("Nozzle °C"),
          t("First the nozzle temperature for preheating this material, then the range recommended by the filament maker. The assistant and “Preheat” in the control tab take the first value."))),
        h("th", {}, colHelp("bed", t("Bed °C"),
          t("First the bed temperature for preheating this material, then the range recommended by the filament maker."))),
        h("th", {}, colHelp("soak_min", t("Heat soak (min)"))), h("th", {}, colHelp("enclosure", t("Enclosure"))),
        h("th", {}, colHelp("notes", t("Note"))), h("th", {}))),
      h("tbody", {}, profiles.map((p, i) => h("tr", {},
        h("td", {}, cell(`materials.profiles.${i}.name`, "text", t("Material"), { placeholder: t("e.g. TPU Silk") })),
        h("td", {}, temps(i, "nozzle", p.name)),
        h("td", {}, temps(i, "bed", p.name)),
        h("td", {}, cell(`materials.profiles.${i}.soak_min`, "num", t("{material}: heat soak in minutes", { material: p.name }))),
        h("td", {}, cell(`materials.profiles.${i}.enclosure`, "bool", t("{material}: enclosure recommended", { material: p.name }))),
        h("td", {}, cell(`materials.profiles.${i}.notes`, "text", t("{material}: note", { material: p.name }))),
        h("td", {}, h("button", { class: "ghost", type: "button", title: t("Remove"), "aria-label": t("Remove {material}", { material: p.name }),
          onclick: changeMaterials((list) => list.splice(i, 1)) }, "✕"))))))),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: changeMaterials((list) => list.push({ name: "", nozzle: 0, nozzle_min: 0, nozzle_max: 0, bed: 0, bed_min: 0, bed_max: 0, soak_min: 0, enclosure: false, notes: "" })) }, t("Add material")),
      h("button", { class: "ghost", type: "button", onclick: addDefaults }, t("Add missing standard profiles"))),
    h("div", { class: "fields" },
      field(t("Keep warm after preheating (min)"), "materials.hold_min", "num", { hint: t("Then AMPI switches the heaters off, unless a print has started.") })));

  // Print costs (ampi/costs.py): kept as config.costs and saved with everything else; the server checks every value
  const k = c.costs || {};
  const kcur = k.currency || "EUR";
  const meta = S.costMeta || {};
  const curOptions = (meta.currencies || [kcur]).map((x) => [x, x]);
  const inCur = (label) => `${label} (${(meta.symbols || {})[kcur] || kcur})`;
  const moneyField = (label, path, step = "0.01") => field(inCur(label), path, "num", { step });
  const roundOptions = ROUND_STEPS.map((x) => [x, x ? fmtMoney(x, kcur) : t("no rounding")]);
  // Another currency for the prices: every amount is converted with the rates, so nothing entered is lost
  const changeCurrency = (ev) => {
    const to = ev.target.value;
    try {
      S.config = collectConfig();              // the form as it is now, rates typed in included
    } catch (e) {
      ev.target.value = kcur;
      return toast(e.message, "warn");
    }
    const kc = S.config.costs;
    const rates = kc.rates || {};
    const conv = (v, digits = 2) => (typeof v === "number" ? Math.round((v / (rates[kcur] || 1)) * (rates[to] || 1) * 10 ** digits) / 10 ** digits : v);
    for (const key of ["electricity_per_kwh", "ai_per_check"]) kc[key] = conv(kc[key], 4);
    for (const key of ["labour_per_h", "packaging", "shipping", "setup_fee", "minimum", "filament_default_per_kg"]) kc[key] = conv(kc[key]);
    for (const key of Object.keys(kc.filament_per_kg || {})) kc.filament_per_kg[key] = conv(kc.filament_per_kg[key]);
    for (const p of Object.values(kc.printers || {})) for (const key of ["machine_per_h", "wear_per_h"]) p[key] = conv(p[key], 4);
    const step = conv(Number(kc.rounding) || 0, 4);   // the nearest step the list offers
    kc.rounding = step ? ROUND_STEPS.filter((x) => x).reduce((a, b) => (Math.abs(b - step) < Math.abs(a - step) ? b : a)) : 0;
    renderSettings(false);
    toast(t("Prices converted from {from} to {to}. Save to keep them, or load the demo prices of {to}.", { from: kcur, to }));
  };
  const loadDemo = async () => {
    try {
      S.config = collectConfig();
      const demo = await api(`/api/costs/demo?currency=${encodeURIComponent(S.config.costs.currency || "EUR")}`);
      S.config.costs = { ...demo, printers: S.config.costs.printers || {}, rates: S.config.costs.rates || demo.rates };
      renderSettings(false);
      toast(t("Demo prices loaded. Save to keep them."));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const fetchRates = async (ev) => {
    ev.target.disabled = true;
    try {
      const rates = await api("/api/costs/rates", { method: "POST" });
      S.config = collectConfig();
      S.config.costs.rates = rates;
      renderSettings(false);
      toast(t("Exchange rates of {date} loaded. Save to keep them.", { date: fmtDay(rates.date) }));
    } catch (e) {
      toast(e.message, "warn");
      ev.target.disabled = false;
    }
  };
  const printerCosts = (c.printers || []).filter((p) => p.id).map((p) => {
    const prof = (meta.printers || {})[p.id] || {};
    // The researched values come in the saved currency; after a change of currency not yet saved, convert them
    const from = (meta.settings || {}).currency || kcur;
    const shown = (key) => {
      const v = prof[key];
      if (typeof v !== "number" || from === kcur || !key.endsWith("_per_h")) return v ?? "";
      const rates = k.rates || {};
      return Math.round((v / (rates[from] || 1)) * (rates[kcur] || 1) * 10000) / 10000;
    };
    // The path holds the printer id, not a list index: name the help key directly
    const opt = (label, key, step) => field(label, `costs.printers.${p.id}.${key}`, "optnum",
      { step, placeholder: shown(key), help: helpFor(`costs.printers[].${key}`) });
    return h("div", { class: "fields cost-printer" },
      h("b", { class: "wide" }, p.name || p.id, prof.name && prof.name !== p.name ? h("small", { class: "hint" }, ` · ${t("researched as {model}", { model: prof.name })}`) : null),
      opt(t("Power while printing (W)"), "power_w", "1"), opt(t("Power with a hot bed (W)"), "power_w_hot", "1"),
      opt(inCur(t("Depreciation per hour")), "machine_per_h", "0.001"), opt(inCur(t("Wear per hour")), "wear_per_h", "0.001"));
  });
  const costs = h("fieldset", { id: "settings-costs" }, h("legend", {}, t("Print costs")),
    h("p", { class: "hint" }, t("The G-code check works out what a print costs. AMPI comes with demo prices researched in December 2026: replace them with your own.")),
    h("div", { class: "fields" },
      field(t("Currency of the prices"), "costs.currency", "select", { options: curOptions, onchange: changeCurrency }),
      field(t("Show prices in"), "costs.display_currency", "select", { options: [["", t("the same currency")], ...curOptions] }),
      moneyField(t("Electricity per kWh"), "costs.electricity_per_kwh", "0.0001"),
      moneyField(t("Labour per hour"), "costs.labour_per_h")),
    h("p", { class: "hint" }, t("AI checks count only for printers with image recognition, one per check interval. A cloud model costs about 0.0002 to 0.02 US dollars per check, a local model only electricity.")),
    // The rest in closed groups, each with its main values in the summary line (still read by collectConfig())
    h("details", { class: "advanced cost-group" },
      h("summary", {}, t("Order & shipping"), " ", h("span", { class: "muted" },
        `${k.prep_min ?? 0} min · ${k.post_min ?? 0} min/${t("piece")}`, " · ",
        t("misprints {pct} %", { pct: k.failure_pct ?? 0 }))),
      h("div", { class: "fields" },
        field(t("Preparation per order (min)"), "costs.prep_min", "num", { step: "1" }),
        field(t("Finishing per piece (min)"), "costs.post_min", "num", { step: "1" }),
        field(t("Misprint allowance (%)"), "costs.failure_pct", "num", { step: "1" }),
        moneyField(t("Packaging per order"), "costs.packaging"),
        moneyField(t("Shipping per order"), "costs.shipping"),
        moneyField(t("Setup fee per order"), "costs.setup_fee"),
        moneyField(t("Minimum net price per order"), "costs.minimum"),
        moneyField(t("AI per image check"), "costs.ai_per_check", "0.0001"),
        field(t("Wear factor for abrasive filament"), "costs.abrasive_factor", "num", { step: "0.1" }),
        field(t("Use the spool's price when it is known"), "costs.use_spool_prices", "bool"))),
    h("details", { class: "advanced cost-group" },
      h("summary", {}, t("Markup & taxes"), " ", h("span", { class: "muted" },
        t("markup {pct} %", { pct: k.markup_pct ?? 0 }), " · ",
        k.small_business ? t("no VAT (small business)") : t("VAT {pct} %", { pct: k.vat_pct ?? 0 }))),
      h("div", { class: "fields" },
        field(t("Markup (%)"), "costs.markup_pct", "num", { step: "1" }),
        field(t("VAT (%)"), "costs.vat_pct", "num", { step: "0.1" }),
        field(t("Round the gross price up to"), "costs.rounding", "select", { options: roundOptions }),
        field(t("Small business: no VAT (e.g. § 19 UStG)"), "costs.small_business", "bool"))),
    h("details", { class: "advanced cost-group" },
      h("summary", {}, inCur(t("Filament per kg")), " ", h("span", { class: "muted" },
        `${Object.keys(k.filament_per_kg || {}).length} · ${fmtMoney(k.filament_default_per_kg ?? 0, kcur)}`)),
      h("div", { class: "fields" }, Object.keys(k.filament_per_kg || {}).map((key) => field(key, `costs.filament_per_kg.${key}`, "num", { step: "0.01" })),
        field(t("Other materials"), "costs.filament_default_per_kg", "num", { step: "0.01" }))),
    h("details", { class: "advanced cost-group" },
      h("summary", {}, t("Printers"), " ", h("span", { class: "muted" }, printerCosts.length ? printerCosts.length : t("none"))),
      h("p", { class: "hint" }, t("Empty fields use the values researched for the model, shown in grey.")),
      ...printerCosts),
    h("details", { class: "advanced cost-group" },
      h("summary", {}, t("Exchange rates"), " ", h("span", { class: "muted" }, fmtDay((k.rates || {}).date))),
      h("p", { class: "hint" }, t("One euro in each currency, as of {date}.", { date: fmtDay((k.rates || {}).date) })),
      h("div", { class: "fields" }, (meta.currencies || []).filter((x) => x !== "EUR").map((x) => field(`EUR → ${x}`, `costs.rates.${x}`, "num", { step: "0.0001" })))),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: fetchRates }, t("Fetch the ECB's current rates")),
      h("button", { class: "plain", type: "button", onclick: loadDemo }, t("Load the demo prices"))),
    h("p", { class: "hint" }, t("AMPI fetches the rates from the European Central Bank only when you press the button. The demo prices replace every value above except the printers and the exchange rates.")));

  const save = h("div", { class: "savebar" },
    h("button", { class: "ghost", type: "button", onclick: () => renderSettings(true) }, t("Discard")),
    h("button", { class: "primary", type: "button", onclick: () => saveSettings() }, t("Save")));

  box.replaceChildren(h("div", { class: "settings" }, ...settingsSections(c, { wizard, printers, announce, tts, rules, vision, ai, stt, materials, costs, phone, webhooks, updates, backups, server, blocks, look })
    .map((s) => settingsSectionEl(s)), save));
  renderSettingsNav();
  applySettingsSearch();
  if (S.configFresh) takeConfigBaseline();
}

/* ---------- Settings: table of contents, search and the "Advanced" part of the system section ----------
   Only UI state lives here: nothing in this block re-renders the form, so unsaved input survives every click. */
const SETTINGS_SECTIONS = [
  { id: "setup", label: "Setup" },
  { id: "printers", label: "Printers" },
  { id: "announce", label: "Announcements & voice" },
  { id: "monitoring", label: "Monitoring & camera" },
  { id: "ai", label: "AI & speech input" },
  { id: "materials", label: "Materials & costs" },
  { id: "system", label: "Notifications & system" },
  { id: "appearance", label: "Appearance & language" },
];

// One section: its title and the fieldsets it holds
const settingsSectionEl = (s) => h("section", { class: "settings-section", id: `settings-${s.id}` },
  h("h3", { class: "settings-title" }, t(s.label)), ...s.sets);

// True while a building block from outside reports a problem – the Advanced part then starts open
const pluginProblem = () => ((S.plugins && S.plugins.plugins) || []).some((p) => p.problem || (p.process && p.process.error));

// The sections in their order. The fieldsets are built in renderSettings and handed over as they are
// (`blocks` is null while the building blocks are not loaded; h() skips it).
/* ---------- Backup and restore ----------
   The download holds no access codes, keys or tokens (the server takes them out), and restoring it keeps the ones set
   here. A restore runs at AMPI's next start, which the server begins at once: the page waits until AMPI has been
   gone and answers again, then loads itself anew (with a complete backup it may ask for that backup's token). */
const backupWhen = (b) => (b.created ? fmtDate(Date.parse(b.created) / 1000) : "?");
const backupSize = (bytes) => (bytes >= 1e5 ? fmtSize(bytes) : `${Math.max(1, Math.round(bytes / 1e3))} kB`);

function backupContents(b) {
  const s = b.summary || {};
  const parts = [t("Printers: {n}", { n: s.printers || 0 }), t("Spools: {n}", { n: s.spools || 0 }),
    t("Prints: {n}", { n: s.jobs || 0 }), t("Events: {n}", { n: s.events || 0 })];
  if (s.queue) parts.push(t("Queue: {n}", { n: s.queue }));
  if (s.images) parts.push(t("Camera images: {n}", { n: s.images }));
  if (s.music) parts.push(t("Light show music"));
  if (s.plugins) parts.push(t("Own building blocks: {n}", { n: s.plugins }));
  return parts.join(" · ");
}

function backupSettings() {
  const list = h("div", { class: "backup-list" }, h("p", { class: "muted" }, t("Loading …")));
  loadBackups(list);
  return h("fieldset", {}, h("legend", {}, t("Backup")),
    h("p", { class: "hint" }, t("A backup holds the settings, the filament library, the print history and queue, the camera images of events and the light show music. A download here leaves out access codes, keys and tokens; restoring it keeps the ones set now. “ampi backup” on the computer AMPI runs on writes a complete one.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: downloadBackup }, t("Download backup")),
      h("button", { class: "plain", type: "button", onclick: chooseBackup }, t("Restore from a file …"))),
    list);
}

async function loadBackups(box) {
  try {
    const r = await api("/api/backups");
    const items = r.backups || [];
    box.replaceChildren(
      h("p", { class: "hint" }, t("Before every update and every restore AMPI saves a complete backup in its data folder and keeps the last {n}.", { n: r.keep })),
      items.length
        ? h("ul", { class: "backup-items" }, items.map((b) => h("li", {},
          h("span", {}, `${backupWhen(b)} · ${b.reason === "update" ? t("before an update") : b.reason === "setting" ? t("before a setting change") : t("before a restore")} · AMPI ${b.app_version || "?"} · ${backupSize(b.file_size)}`),
          h("button", { class: "plain", type: "button", onclick: () => restoreDialog({ auto: b.name }) }, t("Restore")))))
        : h("p", { class: "muted" }, t("No automatic backup yet.")));
  } catch (e) {
    box.replaceChildren(h("p", { class: "notice warn" }, e.message));
  }
}

async function downloadBackup(ev) {
  const button = ev.currentTarget;
  button.disabled = true;
  try {
    const res = await api("/api/backup", { raw: true });
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "ampi-backup.zip";
    saveBlob(await res.blob(), name);
    toast(t("Backup saved as {file}.", { file: name }));
  } catch (e) {
    toast(e.message, "warn");
  }
  button.disabled = false;
}

let backupFile = null;       // one hidden file field, kept: a cancelled file picker fires no event to remove it
function chooseBackup() {
  if (!backupFile) {
    backupFile = h("input", { type: "file", accept: ".zip,application/zip", hidden: true });
    backupFile.addEventListener("change", () => {
      const chosen = backupFile.files && backupFile.files[0];
      backupFile.value = "";
      if (chosen) restoreDialog({ file: chosen });
    });
    document.body.append(backupFile);
  }
  backupFile.click();
}

// The server checks the backup first (dry run) and says what it holds; only "Restore" changes anything.
function restoreDialog(source) {
  const send = (dry) => api(`/api/backup/restore?${new URLSearchParams({ dry_run: +dry, ...(source.auto ? { auto: source.auto } : {}) })}`,
    { method: "POST", body: source.file });
  const result = h("div", { class: "lib-result" }, h("p", { class: "muted" }, t("Checking the backup …")));
  let readable = false;
  const form = h("div", {}, h("p", {}, h("b", {}, source.file ? source.file.name : source.auto)), result);
  spoolDialog(t("Restore backup"), form, async () => {
    if (!readable) return false;
    try {
      toast((await send(false)).message);
      waitForRestart();
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Restore"));
  send(true).then((r) => {
    readable = true;
    result.replaceChildren(...[
      h("p", {}, t("Backup of {date}, made by AMPI {version}.", { date: backupWhen(r), version: r.app_version || "?" })),
      h("p", {}, backupContents(r)),
      h("p", {}, r.secrets ? t("With access codes, keys and tokens: they replace the ones set now.")
        : t("Without access codes, keys and tokens: the ones set now are kept.")),
      r.newer ? h("p", { class: "notice warn" }, t("Made by a newer AMPI than this one: settings this version does not know may be lost.")) : null,
      h("p", { class: "notice" }, t("Everything changed since then is replaced. AMPI saves the current state as an automatic backup first, then starts again and connects to the printers anew.")),
    ].filter(Boolean));
  }).catch((e) => result.replaceChildren(h("p", { class: "notice warn" }, e.message)));
}

// AMPI goes away for a moment and comes back with the restored data. Reloading while the old process still
// answers would only meet it once more, so the page waits for the gap first (or gives up waiting for it after 30 s).
function waitForRestart() {
  const started = Date.now();
  let gone = false;
  const poll = async () => {
    let up = false;
    try {
      up = (await fetch("/api/auth", { cache: "no-store" })).ok;
    } catch {
      up = false;
    }
    if (!up) gone = true;
    if (up && (gone || Date.now() - started > 30000)) {
      location.reload();
      return;
    }
    if (Date.now() - started < 180000) setTimeout(poll, 700);
  };
  setTimeout(poll, 700);
}

function settingsSections(c, sets) {
  const { wizard, printers, announce, tts, rules, vision, ai, stt, materials, costs, phone, webhooks, updates, backups, server, blocks, look } = sets;
  const token = !!(getPath(c, "server.access_token") || "").trim();
  const state = token ? t("Access token set") : t("No access token");
  const advanced = h("details", { class: "advanced", open: !token || pluginProblem() },
    h("summary", {}, t("Advanced"), h("span", { class: "advanced-state" }, state)), server, blocks);
  return [
    { id: "setup", sets: [wizard] },
    { id: "printers", sets: [printers] },
    { id: "announce", sets: [announce, tts] },
    { id: "monitoring", sets: [rules, vision] },
    { id: "ai", sets: [ai, stt] },
    { id: "materials", sets: [materials, costs] },
    { id: "system", sets: [phone, webhooks, updates, backups, advanced] },
    { id: "appearance", sets: [look] },
  ];
}

const SETTINGS_SEARCH = { input: null, count: null, query: "", timer: null, observer: null, lang: "", shown: "", lockUntil: 0 };
const foldText = (s) => String(s ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/ß/g, "ss").toLowerCase();

// What a search term is compared with: the text around the input (label, hint, help), or its config path
const settingsEntryText = (f) => {
  const el = f.el;
  const box = el.closest(".field") || el.closest("tr") || el;
  return foldText(`${box.textContent} ${el.getAttribute("aria-label") || ""} ${f.path}`);
};

// The innermost groups a matching entry sits in: fieldset, printer box, advanced part, section
const settingsContainers = (el) => {
  const out = [];
  for (let n = el.parentElement; n; n = n.parentElement) {
    if (n.matches("fieldset, .printer-box, details, .settings-section")) out.push(n);
    if (n.classList.contains("settings")) break;
  }
  return out;
};

function settingsFilter(query) {
  const q = foldText(query.trim());
  const scope = $("#settings");
  if (!scope) return;
  for (const el of scope.querySelectorAll(".search-hide")) el.classList.remove("search-hide");
  for (const el of scope.querySelectorAll(".search-hit")) el.classList.remove("search-hit");
  // Parts the search opened close again; parts the user opened stay as they are
  for (const d of scope.querySelectorAll("details[data-search-opened]")) {
    d.open = false;
    delete d.dataset.searchOpened;
  }
  const nav = $("#settings-nav");
  const chips = nav ? [...nav.querySelectorAll(".nav-item")] : [];
  for (const b of chips) b.classList.remove("empty");
  if (!q) {
    if (SETTINGS_SEARCH.count) {
      SETTINGS_SEARCH.count.textContent = "";
      SETTINGS_SEARCH.count.hidden = true;
    }
    return;
  }
  const keep = new Set();
  let n = 0;
  for (const f of fields) {
    if (!f.el.isConnected || !settingsEntryText(f).includes(q)) continue;
    n++;
    (f.el.closest(".field") || f.el.closest("tr") || f.el).classList.add("search-hit");
    for (const c of settingsContainers(f.el)) keep.add(c);
  }
  // Every group without a match goes (fieldset, printer box, advanced part, section); a closed part with a match opens
  for (const el of scope.querySelectorAll("fieldset, .printer-box, details, .settings-section")) {
    if (!keep.has(el)) el.classList.add("search-hide");
    else if (el.tagName === "DETAILS" && !el.open) {
      el.open = true;
      el.dataset.searchOpened = "true";
    }
  }
  for (const sec of scope.querySelectorAll(".settings-section")) {
    const chip = chips.find((b) => b.dataset.target === sec.id);
    if (chip) chip.classList.toggle("empty", !keep.has(sec));
  }
  if (SETTINGS_SEARCH.count) {
    SETTINGS_SEARCH.count.textContent = n ? t("Matches: {n}", { n }) : t("No setting found");
    SETTINGS_SEARCH.count.hidden = false;
  }
}

// The current query again after every renderSettings: the search field itself is not rebuilt
function applySettingsSearch() {
  if (SETTINGS_SEARCH.query) settingsFilter(SETTINGS_SEARCH.query);
}

function settingsScrollTo(id) {
  const sec = document.getElementById(id);
  if (!sec) return;
  // The chosen entry lights up at once and stays while the smooth scroll passes other sections; a short last
  // section never reaches the middle band of the observer, so it would not light up otherwise
  markSettingsSection(id);
  SETTINGS_SEARCH.lockUntil = Date.now() + 1000;
  sec.scrollIntoView({ behavior: "smooth", block: "start" });
}

function markSettingsSection(id) {
  if (SETTINGS_SEARCH.shown === id) return;
  SETTINGS_SEARCH.shown = id;
  for (const b of document.querySelectorAll("#settings-nav .nav-item")) {
    const on = b.dataset.target === id;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "true");
    else b.removeAttribute("aria-current");
  }
}

// Which section is in view. Every section is observed with the band between the header (or the chip row) and the
// lower part of the screen as root margin; the topmost section that crosses the middle of the screen wins.
function observeSettingsSections() {
  if (SETTINGS_SEARCH.observer) SETTINGS_SEARCH.observer.disconnect();
  if (!("IntersectionObserver" in window)) return;
  const nav = $("#settings-nav");
  const visible = {};
  const pick = () => {
    if (Date.now() < SETTINGS_SEARCH.lockUntil) return;
    const ids = SETTINGS_SECTIONS.map((s) => `settings-${s.id}`).filter((id) => visible[id]);
    if (ids.length) markSettingsSection(ids[0]);
  };
  SETTINGS_SEARCH.observer = new IntersectionObserver((entries) => {
    for (const e of entries) visible[e.target.id] = e.isIntersecting;
    pick();
  }, { rootMargin: "-35% 0px -55% 0px", threshold: 0 });
  for (const s of SETTINGS_SECTIONS) {
    const el = document.getElementById(`settings-${s.id}`);
    if (el) SETTINGS_SEARCH.observer.observe(el);
  }
  if (nav) nav.dataset.observed = "true";
}

// Built once and again only when the language changed: the search text stays as it is
function renderSettingsNav() {
  const nav = $("#settings-nav");
  if (!nav) return;
  if (!SETTINGS_SEARCH.input) {
    const input = h("input", { type: "search", class: "settings-search-input", id: "settings-search",
      autocomplete: "off", "aria-controls": "settings", "aria-label": t("Search settings") });
    const count = h("p", { class: "settings-search-count", role: "status", "aria-live": "polite", hidden: true });
    SETTINGS_SEARCH.input = input;
    SETTINGS_SEARCH.count = count;
    input.value = SETTINGS_SEARCH.query;
    input.addEventListener("input", () => {
      clearTimeout(SETTINGS_SEARCH.timer);
      SETTINGS_SEARCH.timer = setTimeout(() => {
        SETTINGS_SEARCH.query = input.value;
        settingsFilter(input.value);
      }, 120);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        input.value = "";
        SETTINGS_SEARCH.query = "";
        clearTimeout(SETTINGS_SEARCH.timer);
        settingsFilter("");
      }
    });
  }
  if (SETTINGS_SEARCH.lang !== I18N.lang || !nav.dataset.built) {
    SETTINGS_SEARCH.lang = I18N.lang;
    SETTINGS_SEARCH.shown = "";            // new chips: light the current section again
    SETTINGS_SEARCH.input.placeholder = t("Search settings");
    SETTINGS_SEARCH.input.setAttribute("aria-label", t("Search settings"));
    const search = h("div", { class: "settings-search" },
      h("label", { class: "sr-only", for: "settings-search" }, t("Search settings")), SETTINGS_SEARCH.input,
      SETTINGS_SEARCH.count);
    const items = SETTINGS_SECTIONS.map((s) => h("button", { type: "button", class: "nav-item",
      "data-target": `settings-${s.id}`, onclick: () => settingsScrollTo(`settings-${s.id}`) }, t(s.label)));
    nav.replaceChildren(search, h("div", { class: "settings-nav-items", role: "group", "aria-label": t("Settings sections") }, items));
    nav.dataset.built = "true";
  }
  observeSettingsSections();
}

/* ---------- Settings changed elsewhere ----------
   The server sends {type: "config", revision} after every save. A settings page left open would otherwise save its
   old copy over what another browser, a voice command or a script saved meanwhile. The page sends back the revision
   it loaded; the server refuses a stale one (409, code "config_changed"). */
const configSnapshot = (cfg) => JSON.stringify({ ...cfg, _revision: undefined });

// What the untouched form yields, taken whenever the settings came from the server
function takeConfigBaseline() {
  S.configFresh = false;
  try {
    S.configBaseline = configSnapshot(collectConfig());
  } catch {
    S.configBaseline = null;
  }
}

function settingsDirty() {
  if (S.configBaseline == null) return true;          // unknown: better ask than lose edits
  try {
    return configSnapshot(collectConfig()) !== S.configBaseline;
  } catch {
    return true;                                       // a field that does not parse is an edit
  }
}

async function configChanged(revision) {
  if (S.tab !== "settings" || !S.config || S.savingConfig || S.config._revision === revision) return;
  if (settingsDirty()) {
    showConfigConflict();
    return;
  }
  const y = window.scrollY;
  await renderSettings(true);                          // nothing typed here: just show what is saved now
  window.scrollTo(0, y);
  toast(t("The settings were changed elsewhere and have been loaded again."));
}

function showConfigConflict() {
  const box = $("#settings");
  if (!box || $("#config-conflict")) return;
  box.prepend(h("div", { class: "notice bad", id: "config-conflict" },
    t("These settings were changed elsewhere (another browser, a voice command or a script). Saving here would overwrite that, so it waits until you load them again – your unsaved changes on this page are then lost."),
    " ",
    h("button", { class: "plain", type: "button", onclick: () => renderSettings(true) }, t("Load settings again"))));
}

async function saveSettings(quiet = false) {
  let cfg;
  try {
    cfg = collectConfig();
  } catch (e) {
    showFieldError(e);
    return false;
  }
  S.savingConfig = true;                 // the server's notice about this very save is no news
  try {
    S.config = await api("/api/config", { method: "PUT", body: cfg });
    S.materials = (S.config.materials && S.config.materials.profiles) || S.materials;
    if (!quiet) {
      toast(t("Settings saved."));
      S.configFresh = true;
      renderSettings(false);
    } else {
      takeConfigBaseline();                // the form shows what was just saved
    }
    return true;
  } catch (e) {
    toast(e.message, "warn");
    if (e.code === "config_changed") showConfigConflict();
    return false;
  } finally {
    S.savingConfig = false;
  }
}

/* ---------- Model choice ----------
   The models a provider offered ("Load models", or by itself for a ChatGPT plan), by provider id. They stay while
   the page is open, so drawing the settings again or saving them does not lose the list. */
const AI_MODELS = {};
const AI_MODELS_ASKED = new Set();        // a ChatGPT plan asked by itself once per page, not on every redraw
const modelLabel = (m) => {
  const name = m.name && m.name.toLowerCase() !== m.id.toLowerCase() ? `${m.name} · ${m.id}` : m.name || m.id;
  return m.running ? `${name} (${t("running")})` : name;
};
const modelOptions = (models) => models.map((m) => h("option", { value: m.id }, modelLabel(m)));

// A model name with the browser's suggestions and, once the models are loaded, a list to choose from next to it.
// A name that is not on the list (a new model, an OpenRouter route) can still be typed in.
function modelField(i, p, placeholder) {
  const models = AI_MODELS[p.id] || [];
  const pick = h("select", { class: "model-pick", "data-models-for": String(i), "data-pick": "1", hidden: !models.length,
    "aria-label": t("Choose a model from the list") }, h("option", { value: "" }, t("Choose from the list …")), modelOptions(models));
  pick.addEventListener("change", () => {
    const input = pick.closest(".field").querySelector("input");
    if (pick.value && input) input.value = pick.value;
    pick.value = "";
  });
  return field(t("Model"), `ai.providers.${i}.model`, "text", { list: `models-${i}`, placeholder, after: pick });
}

// The ChatGPT plan offers a short, fixed list: a real list to choose from, filled by itself once an account is chosen
function planModelField(i, p, signedIn) {
  const models = AI_MODELS[p.id] || [];
  const current = p.model || "";
  const options = [["", t("First model of the plan")], ...models.map((m) => [m.id, modelLabel(m)])];
  if (current && !models.some((m) => m.id === current)) options.push([current, current]);
  const box = field(t("Model"), `ai.providers.${i}.model`, "select", { options });
  box.querySelector("select").dataset.modelsFor = String(i);
  if (p.id && signedIn && !AI_MODELS[p.id] && !AI_MODELS_ASKED.has(p.id)) {
    AI_MODELS_ASKED.add(p.id);
    api(`/api/ai/models?provider=${encodeURIComponent(p.id)}`).then((list) => {
      AI_MODELS[p.id] = list;
      showModels(i, list);
    }, () => {});                         // not signed in on the server yet: "Load models" shows why
  }
  return box;
}

// Puts loaded models into a provider's fields: the suggestions, the list next to a text field, or the plan's list
// (keeping what is chosen there)
function showModels(i, models) {
  const list = $(`#models-${i}`);
  if (list) list.replaceChildren(...modelOptions(models));
  document.querySelectorAll(`#settings [data-models-for="${i}"]`).forEach((sel) => {
    if (sel.dataset.pick) {
      sel.replaceChildren(h("option", { value: "" }, t("Choose from the list …")), ...modelOptions(models));
      sel.hidden = !models.length;
      return;
    }
    const value = sel.value;
    const options = [["", t("First model of the plan")], ...models.map((m) => [m.id, modelLabel(m)])];
    if (value && !models.some((m) => m.id === value)) options.push([value, value]);
    sel.replaceChildren(...options.map(([v, l]) => h("option", { value: v, selected: v === value }, l)));
  });
}

// New providers only get their id when saved, so save first and then look them up by index.
async function loadModels(i) {
  if (!(await saveSettings(true))) return;
  const out = $(`#ai-result-${i}`);
  out.textContent = t("Loading …");
  try {
    const id = S.config.ai.providers[i].id;
    const models = await api(`/api/ai/models?provider=${encodeURIComponent(id)}`);
    AI_MODELS[id] = models;
    showModels(i, models);
    out.textContent = t("{count} models – pick one in the “Model” field.", { count: models.length });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function testAI(i) {
  if (!(await saveSettings(true))) return;
  const out = $(`#ai-result-${i}`);
  out.textContent = t("Testing … (switching models can take a while)");
  try {
    const id = S.config.ai.providers[i].id;
    const r = await api(`/api/ai/test?provider=${encodeURIComponent(id)}`, { method: "POST" });
    out.textContent = t("{model}: “{reply}” after {seconds} s", { model: r.model, reply: r.reply, seconds: r.seconds });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function loadVoices() {
  if (!(await saveSettings(true))) return;
  const out = $("#tts-result");
  out.textContent = t("Loading …");
  try {
    const voices = await api("/api/tts/voices");
    $("#eleven-voices").replaceChildren(...voices.map((v) => h("option", { value: v.id }, v.name)));
    out.textContent = t("{count} voices – pick one in the “Voice” field.", { count: voices.length });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function testTTS() {
  if (!(await saveSettings(true))) return;
  const out = $("#tts-result");
  out.textContent = t("Generating …");
  try {
    const res = await api("/api/tts", { method: "POST", body: {}, raw: true });
    if ((res.headers.get("content-type") || "").includes("json")) {
      const d = await res.json();
      out.textContent = t("Browser voice");
      await speakBrowser(d.text);
    } else {
      const url = URL.createObjectURL(await res.blob());
      out.textContent = t("Playing …");
      await playAudio(url);
      URL.revokeObjectURL(url);
    }
    out.textContent = t("Done.");
  } catch (e) {
    out.textContent = e.message;
  }
}

/* ---------- Ampi, the little helper ----------
   One figure for two jobs: it leads through the setup assistant and it is the face of the AI assistant (chat, the
   round button, the side panel). Drawn from AMPI's logo, the three lamps of a printer's signal tower: the lit lamp,
   the eyes and the mouth show the mood – wave and ok green, think and warn yellow, bad red. */
const AMPI_LIT = { red: "#ff4b3e", yellow: "#ffb21a", green: "#5cff4e" };
const AMPI_DIM = { red: "#3d1a17", yellow: "#3a2e12", green: "#173a1a" };
const AMPI_MOUTH = { wave: "M61 49 Q70 56 79 49", ok: "M61 49 Q70 56 79 49", think: "M66 51 L74 51",
  warn: "M62 51 L78 51", bad: "M61 54 Q70 47 79 54" };
const AMPI_ARM = { fill: "none", stroke: "#5b646c", "stroke-width": 8, "stroke-linecap": "round" };

function ampiLabel(mood) {
  return { wave: t("Ampi waves"), ok: t("Ampi: all good"), think: t("Ampi is thinking"),
    warn: t("Ampi needs you for a moment"), bad: t("Ampi: something is wrong here") }[mood];
}

// face: only the head (chat, round button); label false: next to a text that already says what it shows
function ampiFigure(mood = "wave", size = 140, { face = false, label = true } = {}) {
  if (!AMPI_MOUTH[mood]) mood = "wave";
  const lamp = mood === "bad" ? "red" : mood === "warn" || mood === "think" ? "yellow" : "green";
  const glow = AMPI_LIT[lamp];
  const lampY = { red: 84, yellow: 116, green: 148 }[lamp];
  const think = mood === "think", wave = mood === "wave";
  const parts = [];
  if (!face) {
    parts.push(sv("ellipse", { cx: 70, cy: 212, rx: 48, ry: 8, fill: glow, opacity: 0.3 }),
      sv("path", { d: "M30 100 Q8 108 12 132", ...AMPI_ARM }), sv("circle", { cx: 12, cy: 134, r: 7, fill: "#8c9891" }),
      sv("g", { class: wave ? "ampi-arm waving" : "ampi-arm" },
        sv("path", { d: wave ? "M110 96 Q134 84 130 58" : "M110 100 Q132 108 128 132", ...AMPI_ARM }),
        sv("circle", { cx: wave ? 130 : 128, cy: wave ? 54 : 134, r: 7, fill: "#8c9891" })),
      sv("rect", { x: 54, y: 168, width: 32, height: 12, fill: "#3a4046" }),
      sv("polygon", { points: "54,180 86,180 81,192 59,192", fill: "#c39a3f", stroke: "#6e4e15", "stroke-width": 1.5 }),
      sv("polygon", { points: "59,192 81,192 70,207", fill: "#e7c56a", stroke: "#6e4e15", "stroke-width": 1.5 }));
  }
  parts.push(sv("rect", { x: 26, y: 12, width: 88, height: 160, rx: 26, fill: "#262b30", stroke: "#5b646c", "stroke-width": 3 }),
    sv("rect", { x: 38, y: 22, width: 64, height: 36, rx: 14, fill: "#0d100e", stroke: "#3b4249", "stroke-width": 2 }),
    sv("g", { class: "ampi-eyes" },
      sv("ellipse", { cx: 57, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow }),
      sv("ellipse", { cx: 83, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow })),
    sv("path", { d: AMPI_MOUTH[mood], fill: "none", stroke: glow, "stroke-width": 2.6, "stroke-linecap": "round" }));
  if (!face) {
    parts.push(sv("circle", { cx: 70, cy: lampY, r: 23, fill: glow, opacity: 0.2, class: "ampi-halo" }));
    for (const [name, y] of [["red", 84], ["yellow", 116], ["green", 148]]) {
      parts.push(sv("circle", { cx: 70, cy: y, r: 17, fill: "#121513" }),
        sv("circle", { cx: 70, cy: y, r: 12, fill: name === lamp ? AMPI_LIT[name] : AMPI_DIM[name],
          class: name === lamp ? "ampi-lit" : null }));
    }
    parts.push(sv("circle", { cx: 66, cy: lampY - 4, r: 3, fill: "#ffffff", opacity: 0.55 }));
  }
  const box = face ? [24, 8, 92, 56] : [0, 0, 140, 224];
  return sv("svg", { viewBox: box.join(" "), width: size, height: Math.round((size * box[3]) / box[2]),
    class: `ampi-fig ${mood}${face ? " face" : ""}`, focusable: "false", role: label ? "img" : null,
    "aria-label": label ? ampiLabel(mood) : null, "aria-hidden": label ? null : "true" }, ...parts);
}

// Ampi in the chat: thinking while an answer is on its way, unhappy after a failed one, content otherwise
function chatMood() {
  if (!$("#chat-busy").hidden) return "think";
  const last = S.chat[S.chat.length - 1];
  return last && last.role === "assistant" && last.ok === false ? "bad" : "ok";
}
function renderAmpiChat() {
  $("#drawer-ampi").replaceChildren(ampiFigure(chatMood(), 40, { face: true }));
}
$("#chat-ampi").replaceChildren(ampiFigure("think", 34, { face: true, label: false }));
$("#chat-fab .fab-face").replaceChildren(ampiFigure("ok", 44, { face: true, label: false }));

/* ---------- Setup assistant ----------
   Leads a newcomer through the setup in five steps, with Ampi explaining each: a short check of the computer (it
   installs ffmpeg where AMPI can), the printers in the home network, and which AI fits the computer. It opens by
   itself on a fresh AMPI (no printer yet) until it was finished or skipped, and any time under Settings → Setup.
   Everything it sets goes through /api/setup/*; the server checks each field again. */
const SETUP = { step: 0, reached: 0, check: null, checkError: "", found: null, searching: false, searchError: "",
  container: false, cards: {}, manual: null, jobs: {}, ai: null, aiBusy: "", aiError: "", aiResult: null,
  later: false, finished: false, usb: null, usbChecks: {} };
const setupDialog = $("#setup-dialog");
const setupLocal = () => ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const FFMPEG_FREE = /^(p1|a1)/;         // Bambu models whose camera sends JPEG frames (no ffmpeg needed)
const OLLAMA_URL = "http://127.0.0.1:11434/v1";
const BAMBU_SERIES = [["p1", "P1P / P1S"], ["a1", "A1"], ["a1mini", "A1 mini"], ["x1", "X1 / X1C / X1E"], ["p2", "P2S"],
  ["p3c", "P3C"], ["h2", "H2D / H2D Pro"], ["h2s", "H2S"], ["h2c", "H2C"], ["h3c", "H3C"]];
const setupStepLabel = (i) => [t("Welcome"), t("System"), t("Printers"), t("AI"), t("Finished")][i];

function maybeOpenSetup() {
  if (S.client.setup_open && S.access !== "read" && !SETUP.later && !setupDialog.open
    && !document.querySelector("dialog[open]")) openSetup();
}

function openSetup(fresh = false) {
  if (S.access === "read") return;
  if (fresh) {
    Object.assign(SETUP, { step: 0, reached: 0, cards: {}, manual: null, ai: null, aiError: "", aiResult: null,
      finished: false });
  } else if (!setupDialog.open) {
    SETUP.step = Math.min(4, Math.max(0, Number(localStorage.getItem("ampi-setup-step")) || 0));
    SETUP.reached = Math.max(SETUP.reached, SETUP.step);
  }
  if (!setupDialog.open) setupDialog.showModal();
  renderSetup();
  loadSetupCheck();
  if (!SETUP.searching) setupSearch();
}

// "Continue later": the step is kept, the assistant opens again at the next visit while nothing is set up
function closeSetup() {
  SETUP.later = true;
  if (setupDialog.open) setupDialog.close();
}
setupDialog.addEventListener("cancel", (e) => {
  e.preventDefault();
  closeSetup();
});

async function finishSetup(skipped) {
  SETUP.finished = true;
  localStorage.removeItem("ampi-setup-step");
  try {
    await api("/api/setup/finish", { method: "POST", body: { skipped } });
  } catch (e) {
    toast(e.message, "warn");
  }
}

async function setupSkip() {
  await finishSetup(true);
  closeSetup();
}

function setupGo(step) {
  SETUP.step = Math.max(0, Math.min(4, step));
  SETUP.reached = Math.max(SETUP.reached, SETUP.step);
  localStorage.setItem("ampi-setup-step", String(SETUP.step));
  if (SETUP.step === 4 && !SETUP.finished) finishSetup(false);      // done: it no longer opens by itself
  renderSetup(true);
  if (SETUP.step === 1 || SETUP.step === 3) loadSetupCheck();       // fresh figures: something may be installed now
}

async function setupLanguage(lang) {
  try {
    const client = await api("/api/language", { method: "POST", body: { language: lang } });
    S.client = client;
    await setLanguage(client.language || lang);
  } catch (e) {
    toast(e.message, "warn");
  }
  renderSetup();
}

async function loadSetupCheck() {
  const models = (SETUP.found || []).filter((f) => f.type === "bambu" && f.model).map((f) => f.model);
  try {
    SETUP.check = await api(`/api/setup/check?models=${encodeURIComponent(models.join(","))}`);
    SETUP.checkError = "";
    for (const job of SETUP.check.jobs || []) {
      if (job.state === "running" && !SETUP.jobs[job.what]) {
        SETUP.jobs[job.what] = job;
        waitSetupJob(job.what);
      }
    }
  } catch (e) {
    SETUP.checkError = e.message;
  }
  renderSetup();
}

async function setupSearch() {
  SETUP.searching = true;
  SETUP.searchError = "";
  renderSetup();
  try {
    const r = await api("/api/setup/discover", { method: "POST", body: {} });
    SETUP.found = r.printers || [];
    SETUP.container = !!r.container;
    SETUP.usb = r.usb || null;
    SETUP.usbChecks = {};                // a port found anew may be another board: no old result for it
  } catch (e) {
    SETUP.searchError = e.message;
    SETUP.found = SETUP.found || [];
  }
  SETUP.searching = false;
  renderSetup();
  if (SETUP.found.some((f) => f.type === "bambu" && f.model)) loadSetupCheck();   // ffmpeg: which camera needs it
}

// One installation: the server reports its progress as "setup_job" messages; the poll covers a lost connection
async function setupInstall(what, model = "") {
  try {
    SETUP.jobs[what] = (await api("/api/setup/install", { method: "POST", body: { what, model } })).job;
  } catch (e) {
    SETUP.jobs[what] = { what, state: "failed", message: e.message, percent: null };
  }
  renderSetup();
  return waitSetupJob(what);
}
async function waitSetupJob(what) {
  while (SETUP.jobs[what] && SETUP.jobs[what].state === "running" && setupDialog.open) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    try {
      const mine = (await api("/api/setup/jobs")).jobs.filter((j) => j.what === what).pop();
      if (mine && SETUP.jobs[what] && mine.id === SETUP.jobs[what].id) setupJobChanged(mine);
    } catch {
      // AMPI out of reach for a moment: the next poll tries again
    }
  }
  const job = SETUP.jobs[what];
  if (job && job.state === "done" && what === "ffmpeg") loadSetupCheck();
  return job;
}
// A job's news: a new state draws the page again, plain progress only moves its bar (an input keeps its focus)
function setupJobChanged(job) {
  const before = SETUP.jobs[job.what];
  if (before && before.id && before.id !== job.id) return;       // an older job of the same kind
  SETUP.jobs[job.what] = job;
  if (!setupDialog.open) return;
  const bar = setupDialog.querySelector(`[data-job="${job.what}"]`);
  if (!before || before.state !== job.state || !bar) return renderSetup();
  bar.querySelector(".setup-bar > div").style.width = `${job.percent ?? 0}%`;
  bar.classList.toggle("indeterminate", job.percent === null || job.percent === undefined);
  const text = bar.querySelector(".setup-job-text");
  if (text) text.textContent = setupJobText(job);
}
const setupJobText = (job) => [job.percent !== null && job.percent !== undefined ? `${job.percent} %` : "",
  job.message || ""].filter(Boolean).join(" · ");

/* -- Drawing -- */
function setupIcon(kind, size = 26) {
  const parts = {
    ok: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M7.5 12.5l3 3 6-6.5" })],
    warn: [sv("path", { d: "M12 3l10 18H2z" }), sv("path", { d: "M12 10v5" }), sv("path", { d: "M12 18h.01" })],
    busy: [sv("circle", { cx: 12, cy: 12, r: 10, "stroke-dasharray": "4 3" }), sv("path", { d: "M12 7v5l3 2" })],
    info: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M12 11v6" }), sv("path", { d: "M12 7.5h.01" })],
    bad: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M15 9l-6 6M9 9l6 6" })],
    check: [sv("path", { d: "M5 12.5l4.5 4.5L19 7" })],
    printer: [sv("rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }), sv("path", { d: "M3 8h18" }),
      sv("path", { d: "M10 8v4l2 2 2-2V8" }), sv("path", { d: "M7 18h10" })],
  }[kind];
  return sv("svg", { viewBox: "0 0 24 24", width: size, height: size, class: `setup-ico ${kind}`, "aria-hidden": "true",
    fill: "none", stroke: "currentColor", "stroke-width": kind === "printer" ? 1.6 : kind === "check" ? 2.6 : 2,
    "stroke-linecap": "round", "stroke-linejoin": "round" }, ...parts);
}

function renderSetup(newStep = false) {
  if (!setupDialog.open) return;
  const active = setupDialog.contains(document.activeElement) ? document.activeElement : null;
  const keep = active && active.id && !newStep
    ? { id: active.id, start: active.selectionStart, end: active.selectionEnd } : null;
  if (!setupDialog.querySelector(".setup")) {
    setupDialog.replaceChildren(h("div", { class: "setup" },
      h("header", { class: "setup-head" }),
      h("div", { class: "setup-main" },
        h("aside", { class: "setup-aside" },
          h("div", { class: "setup-bubble" }, h("div", { class: "setup-bubble-name" }, "Ampi"),
            h("p", { class: "setup-say", "aria-live": "polite" })),
          h("div", { class: "setup-figure" })),
        h("section", { class: "setup-panel", "aria-labelledby": "setup-title" }))));
  }
  const [mood, say] = setupSay();
  setupDialog.querySelector(".setup-head").replaceChildren(...setupHeader());
  const sayEl = setupDialog.querySelector(".setup-say");
  if (sayEl.textContent !== say) sayEl.textContent = say;
  const fig = setupDialog.querySelector(".setup-figure");
  if (fig.dataset.mood !== mood || fig.dataset.lang !== I18N.lang) {
    fig.replaceChildren(ampiFigure(mood, 150));
    fig.dataset.mood = mood;
    fig.dataset.lang = I18N.lang;
  }
  const panel = setupDialog.querySelector(".setup-panel");
  // replaceChildren() would write an empty entry as the text "null": only what h() would keep goes in
  const body = [setupWelcome, setupSystem, setupPrinters, setupAi, setupDone][SETUP.step]().flat(Infinity)
    .filter((kid) => kid !== null && kid !== undefined && kid !== false);
  panel.replaceChildren(h("div", { class: "setup-count" }, t("Step {n} of 5", { n: SETUP.step + 1 })), ...body);
  if (newStep) {
    setupDialog.scrollTop = 0;
    const title = $("#setup-title");
    if (title) title.focus({ preventScroll: true });
  } else if (keep) {
    const el = document.getElementById(keep.id);
    if (el) {
      el.focus({ preventScroll: true });
      try {
        el.setSelectionRange(keep.start, keep.end);
      } catch {
        // not a text field
      }
    }
  }
}

function setupHeader() {
  return [
    h("div", { class: "setup-brand" }, h("span", { class: "setup-word" }, "AMPI"), h("span", { class: "muted" }, t("Setup"))),
    h("nav", { class: "setup-steps", "aria-label": t("Steps of the setup") }, [0, 1, 2, 3, 4].map((i) => [
      i ? h("span", { class: "setup-line", "aria-hidden": "true" }) : null,
      h("button", { type: "button", class: `setup-stepbtn${i < SETUP.step ? " done" : i === SETUP.step ? " current" : ""}`,
        disabled: i > SETUP.reached || !!SETUP.aiBusy, "aria-current": i === SETUP.step ? "step" : null,
        onclick: () => setupGo(i) },
      h("span", { class: "setup-dot" }, i < SETUP.step ? setupIcon("check", 16) : String(i + 1)), setupStepLabel(i))])),
    h("button", { type: "button", class: "ghost setup-later", onclick: closeSetup }, t("Continue later")),
  ];
}

const setupTitle = (text) => h("h1", { id: "setup-title", tabindex: "-1" }, text);
const setupLead = (text) => h("p", { class: "setup-lead" }, text);

function setupNav(step, { next, label, disabled = false } = {}) {
  return h("div", { class: "setup-foot" },
    h("button", { type: "button", class: "plain setup-back", disabled: !!SETUP.aiBusy, onclick: () => setupGo(step - 1) },
      t("Back")),
    h("button", { type: "button", class: "primary setup-next", disabled, onclick: next || (() => setupGo(step + 1)) },
      label || t("Next")));
}

// Copies text; without a clipboard (plain http from another computer) it selects the node that shows it instead
async function copyText(text, node, button, label = t("Copy")) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const range = document.createRange();
    range.selectNodeContents(node);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("copy");
  }
  button.textContent = t("Copied");
  setTimeout(() => (button.textContent = label), 2000);
}

// A command to copy, for what AMPI cannot install itself (Linux needs the admin password)
function setupCommand(command) {
  const code = h("code", {}, command);
  const copy = h("button", { type: "button", class: "plain", onclick: () => copyText(command, code, copy) }, t("Copy"));
  return h("div", { class: "setup-command" }, code, copy);
}

// One line of the check: its sign, what it is, the details and anything below them, and on the right a word or a button
function setupRow(kind, title, detail, side, below = []) {
  return h("div", { class: `setup-row ${kind}` }, setupIcon(kind),
    h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, title),
      detail ? h("div", { class: "setup-row-detail" }, detail) : null, below),
    side ? h("div", { class: "setup-row-side" }, side) : null);
}

function setupProgress(job) {
  const unknown = job.percent === null || job.percent === undefined;
  return h("div", { class: `setup-job${unknown ? " indeterminate" : ""}`, "data-job": job.what },
    h("div", { class: "setup-bar" }, h("div", { style: `width:${unknown ? 0 : job.percent}%` })),
    h("div", { class: "setup-job-text" }, setupJobText(job)));
}

// The Bambu printer found in the network whose camera needs ffmpeg, as the ffmpeg row and Ampi name it
function setupCameraPrinter() {
  const f = (SETUP.found || []).find((p) => p.type === "bambu" && p.model && !FFMPEG_FREE.test(p.model));
  return f ? f.product || f.name : "";
}

/* -- Step 1: welcome -- */
function setupWelcome() {
  const item = (n, strong, rest) => h("li", {}, h("span", { class: "setup-num" }, String(n)),
    h("span", {}, h("strong", {}, strong), " ", rest));
  const lang = (code, label) => h("button", { type: "button", class: "setup-pick", "aria-pressed": String(I18N.lang === code),
    onclick: () => setupLanguage(code) }, label);
  return [
    setupTitle(t("Welcome to AMPI")),
    setupLead(t("Ampi sets everything up with you. It only takes a few minutes, and you do not need to know your way around.")),
    h("ol", { class: "setup-list" },
      item(1, t("Check the computer"), t("and install what is missing, where possible")),
      item(2, t("Find printers"), t("in your home network")),
      item(3, t("Choose the AI:"), t("on your computer or with ChatGPT"))),
    h("div", { class: "setup-lang" }, h("span", { class: "setup-lang-label" }, t("Language")),
      lang("de", "Deutsch"), lang("en", "English")),
    h("p", { class: "setup-small" }, t("You can stop at any time. Ampi remembers where you were.")),
    h("div", { class: "setup-foot" },
      h("button", { type: "button", class: "link setup-link", onclick: setupSkip }, t("I know my way around: skip the setup")),
      h("button", { type: "button", class: "primary setup-next", onclick: () => setupGo(1) }, t("Let’s go"))),
  ];
}

/* -- Step 2: system check -- */
function setupCheckRow(item) {
  const job = item.install ? SETUP.jobs[item.install] : null;
  if (job && job.state === "running") {
    return setupRow("busy", item.title, item.detail, t("Installing …"), [setupProgress(job)]);
  }
  if (item.status === "ok") return setupRow("ok", item.title, item.detail, t("Fine"));
  if (item.status === "info") {
    return setupRow("info", item.title, item.detail,
      item.id === "hardware" ? t("Important for the AI") : item.id === "ampi" ? t("Update available") : "");
  }
  let detail = item.detail;
  const cam = item.id === "ffmpeg" ? setupCameraPrinter() : "";
  if (cam) detail += ` ${t("In your network I saw a {name}.", { name: cam })}`;
  const extra = [];
  if (job && job.state === "failed") extra.push(h("p", { class: "setup-error" }, job.message));
  if (item.command && !(item.install && item.auto)) {
    extra.push(setupCommand(item.command),
      h("p", { class: "setup-small" }, t("Open a terminal, paste the command and enter your password. Then press “Check again”.")));
  }
  const side = item.install && item.auto
    ? h("button", { type: "button", class: item.status === "missing" ? "primary setup-act" : "plain setup-act",
      onclick: () => setupInstall(item.install) }, job && job.state === "failed" ? t("Try again") : t("Install it for me"))
    : item.status === "optional" ? t("Optional") : "";
  return setupRow(item.status === "missing" ? "warn" : "info", item.title, detail, side, extra);
}

function setupSystem() {
  const c = SETUP.check;
  const head = [setupTitle(t("A short system check")),
    setupLead(t("I checked your computer. If something is missing, I install it for you, where possible."))];
  if (!c) {
    return [...head, SETUP.checkError ? h("p", { class: "setup-error" }, SETUP.checkError)
      : h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))), setupNav(1)];
  }
  const rows = c.items.map(setupCheckRow);
  rows.splice(rows.length - 1, 0, setupRow("info", t("Speakers and microphone"),
    t("For voice control. You can set it up later."), t("Optional")));
  const commands = c.items.some((i) => i.install && !i.auto && i.command && i.status !== "ok");
  return [...head, h("div", { class: "setup-rows" }, rows),
    h("div", { class: "setup-under" },
      h("p", { class: "setup-small" }, t("What I cannot install myself, I explain to you step by step.")),
      commands ? h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again")) : null),
    setupNav(1)];
}

/* -- Step 3: printers -- */
function setupCardKey(f) {
  return f.serial || `${f.type}-${f.host}-${f.port || ""}`;
}

async function setupConnect(entry, card, rerender = renderSetup) {
  card.state = "busy";
  card.message = card.hint = "";
  rerender();
  try {
    const r = await api("/api/setup/printer", { method: "POST", body: { ...entry, access_code: card.code || "",
      model: card.model || entry.model || "" } });
    if (r.added) {
      card.state = "added";
      card.pairText = "";        // the pairing panel ("Adding the printer...") closes once it is added
      card.label = entry.product || entry.name || entry.host;
      if (card === SETUP.manual) {        // a printer entered by hand joins the list of found ones
        SETUP.found = [...(SETUP.found || []), { ...entry, name: entry.name || card.label, known: false }];
        SETUP.cards[setupCardKey(entry)] = { ...card };
        SETUP.manual = null;
      }
    } else {
      card.state = "failed";
      card.message = r.message || "";
      card.hint = r.hint || "";
      card.pairText = "";        // no stale "OctoPrint confirmed..." next to the failure
    }
  } catch (e) {
    card.state = "failed";
    card.message = e.message;
    card.pairText = "";
  }
  rerender();
}

async function setupOctoprintPair(f, card, rerender = renderSetup) {
  card.state = "busy"; card.message = card.hint = ""; card.pairCancel = false;
  card.pairText = t("Connect OctoPrint: confirm the request in OctoPrint, then this continues by itself.");
  rerender();
  try {
    const r = await api("/api/setup/octoprint/pair-start", { method: "POST",
      body: { host: f.host || "", port: f.port || 80, path: card.path ?? f.path ?? "", name: f.name || "" } });
    if (!r.ok || r.mode === "manual") {
      card.state = "manualkey"; card.message = r.message || "";
      card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
      rerender(); return;
    }
    card.pairToken = r.token; card.authDialog = r.auth_dialog || "";
    if (card.pairCancel) { setupOctoprintCancel(card, () => {}); return; }   // abandoned while the request was on its way
    rerender();
    for (let i = 0; i < 180 && !card.pairCancel; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (card.pairCancel) return;
      const p = await api("/api/setup/octoprint/pair-poll", { method: "POST", body: { token: r.token } });
      if (card.pairCancel) return;      // cancelled while this poll was in flight: neither add nor report "expired"
      if (p.state === "pending") continue;
      if (p.state === "granted") {
        card.pairText = t("OctoPrint confirmed. Adding the printer...");
        await setupConnect({ ...f, path: card.path ?? f.path ?? "", pairing_token: r.token }, card, rerender);
        return;
      }
      card.state = p.state === "expired" ? "failed" : "manualkey";
      card.message = p.state === "expired" ? t("Pairing expired: please start again.")
        : t("OctoPrint did not confirm. You can paste a key instead.");
      card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
      rerender(); return;
    }
    if (card.pairCancel) { card.state = "new"; card.pairText = ""; rerender(); return; }
    // loop exhausted: 180 pending polls without a decision - drop the stash and offer the manual key
    if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e) { /* already gone */ } card.pairToken = ""; }
    card.state = "manualkey"; card.message = t("Pairing expired: please start again.");
    card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
    rerender();
  } catch (e) {
    if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e2) { /* already gone */ } card.pairToken = ""; }
    card.state = "manualkey"; card.message = e.message;
    card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
    rerender();
  }
}

// A manual pairing the user walked away from (other type, form closed): stop its poll loop and withdraw the
// request, so a later grant in OctoPrint adds nothing
function setupDropPairing(card) {
  if (!card) return;
  card.pairCancel = true;
  if (card.pairToken) setupOctoprintCancel(card, () => {});
}

async function setupOctoprintCancel(card, rerender = renderSetup) {
  card.pairCancel = true;
  if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e) { /* already gone */ } }
  card.state = "new"; card.pairText = ""; card.pairToken = "";
  rerender();
}

function setupCodeFields(card, key, needModel, connect, needSerial = false) {
  const id = `setup-code-${key.replace(/[^A-Za-z0-9]/g, "")}`;
  const ready = () => card.code.length === 8 && !!card.model && (!needSerial || /^[A-Za-z0-9]{6,32}$/.test(card.serial || ""));
  const btn = h("button", { type: "button", class: "primary", disabled: !ready() || card.state === "busy", onclick: connect },
    t("Connect"));
  const input = h("input", { id, class: "setup-code", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
    maxlength: "8", value: card.code || "", oninput: (e) => {
      card.code = e.target.value.replace(/[^A-Za-z0-9]/g, "").slice(0, 8);
      e.target.value = card.code;
      btn.disabled = !ready();
    }, onkeydown: (e) => {
      if (e.key === "Enter" && ready()) connect();
    } });
  const model = needModel ? h("div", { class: "setup-field" }, h("label", { for: `${id}-model` }, t("Model series")),
    h("select", { id: `${id}-model`, onchange: (e) => {
      card.model = e.target.value;
      btn.disabled = !ready();
    } }, h("option", { value: "" }, t("– choose –")),
    BAMBU_SERIES.map(([v, label]) => h("option", { value: v, selected: card.model === v }, label)))) : null;
  // the printer did not tell its serial number in the search: the user reads it from the printer
  const serial = needSerial ? h("div", { class: "setup-field" }, h("label", { for: `${id}-serial` }, t("Serial number")),
    h("input", { id: `${id}-serial`, autocomplete: "off", autocapitalize: "off", spellcheck: "false", maxlength: "32",
      value: card.serial || "", oninput: (e) => {
        card.serial = e.target.value.replace(/[^A-Za-z0-9]/g, "").slice(0, 32);
        e.target.value = card.serial;
        btn.disabled = !ready();
      } })) : null;
  return h("div", { class: "setup-code-box" }, model, serial,
    h("div", { class: "setup-field" }, h("label", { for: id }, t("Access code (8 characters)")), input), btn,
    h("p", { class: "setup-small" }, t("The printer shows the code on its screen in the network settings. It stays on this computer.")));
}

// The one trust question for switching a building block on (ADR 0003 stage 2), shared by the settings toggle
// and the search card's enable button, so both entry points warn about exactly the same scope. `p` is the
// block as /api/plugins describes it ({name, mode, source}); a missing mode counts as in-process, the stronger
// warning. Level B containment comes from the same /api/plugins payload as in the settings page.
function switchOnQuestion(p) {
  const contained = ((S.plugins && S.plugins.isolation) || { level: "A" }).level === "B";
  return p.mode !== "process"
    ? t("Switch on “{name}”? Its code then runs inside AMPI, with AMPI's rights. Only switch on building blocks you trust.", { name: p.name })
    : contained
      ? t("Switch on “{name}”? It runs in its own process, and Landlock keeps it away from AMPI's data folder. Only switch on building blocks you trust.", { name: p.name })
      : t("Switch on “{name}”? It runs in its own process, but this system cannot contain it: it can still read AMPI's settings and access codes. Only switch on building blocks you trust.", { name: p.name });
}

function setupOtherCard(f) {
  // found in the network, but AMPI has no driver for it yet: shown so the user knows it was seen. When an
  // installed but switched-off building block lists this device's family, offer to switch it on (the existing
  // building-block route); the search only read its manifest, none of its code ran.
  const sub = [f.product && f.product !== f.name ? f.product : "", f.host, t("not supported yet")].filter(Boolean);
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, f.name || f.product), h("div", { class: "muted" }, sub.join(" · ")))];
  const suggestion = f.suggestion;
  if (suggestion && suggestion.id) {
    const enable = h("button", { type: "button", class: "plain setup-act", disabled: !!suggestion.enabled,
      onclick: async (ev) => {
        const btn = ev.currentTarget;
        // The same runtime-aware trust question as the settings toggle: look the block up in /api/plugins
        // (fetching it first if needed) so its mode/source decide the warning, not just its name.
        let plugin = ((S.plugins && S.plugins.plugins) || []).find((p) => p.id === suggestion.id);
        if (!plugin) {
          try { S.plugins = await api("/api/plugins"); plugin = ((S.plugins && S.plugins.plugins) || []).find((p) => p.id === suggestion.id); } catch (e) { /* fall back to the in-process warning below */ }
        }
        const question = switchOnQuestion(plugin || suggestion);
        if (!(await confirmBox(question, t("Switch on")))) return;
        btn.disabled = true;
        try {
          await api(`/api/plugins/${encodeURIComponent(suggestion.id)}`, { method: "PUT", body: { enabled: true } });
          try { S.plugins = await api("/api/plugins"); } catch (e) { /* the card still shows the switch worked */ }
          suggestion.enabled = true;
          renderSetup();                       // the card now says where the printer is added
        } catch (e) {
          btn.disabled = false;
          toast(e.message, "warn");
        }
      } }, suggestion.enabled ? t("Building block enabled") : t("Enable “{name}”", { name: suggestion.name }));
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("An installed building block can drive it: {name}", { name: suggestion.name }), " ", enable));
    // Discovery only marks its built-in families as supported, and the manual form of the assistant lists only
    // those: a printer of a building block is added in the settings, where the block's own fields are.
    if (suggestion.enabled) parts.push(h("p", { class: "setup-small setup-wide" },
      t("Now add the printer under Settings > Printers with “Add {name}” and the address {host}.", { name: suggestion.name, host: f.host || "" })));
  }
  return h("div", { class: "setup-card unsupported" }, ...parts);
}

// Plugged in by USB: a serial port is only a hint until the user presses "Check" (opening it restarts many boards)
async function setupUsbAddMarlin(p, result) {
  const st = SETUP.usbChecks[p.key] || {};
  st.busy = true;
  renderSetup();
  try {
    const r = await api("/api/setup/printer", { method: "POST", body: { type: "marlin", port: p.port,
      baud: result.baud || 115200, name: result.machine || result.firmware || "Marlin (USB)" } });
    st.busy = false;
    st.result = { ...result, added: !!r.added, exists: !!r.exists,
      message: r.added ? r.message : (r.message || result.message) };
  } catch (e) {
    st.busy = false;
    st.result = { ...result, added: false, message: e.message };
  }
  renderSetup();
}
function setupUsbCard(p) {
  const state = SETUP.usbChecks[p.key] || {};
  const hint = { adapter: t("USB serial adapter, maybe a printer board"), board: t("Probably a printer board"),
    printer: t("Prusa printer"), klipper: t("Board with Klipper firmware") }[p.kind] || t("USB serial device");
  const sub = [p.chip && p.chip !== p.name ? p.chip : "", p.port, hint].filter(Boolean).join(" · ");
  const setUp = !!(state.result && state.result.exists);      // a printer AMPI already has on this port: never opened
  const side = p.kind === "klipper" || setUp ? null : state.busy ? h("span", { class: "setup-wait" }, t("Checking …"))
    : h("button", { type: "button", class: "plain setup-act", onclick: () => setupUsbCheck(p) },
      state.result ? t("Check again") : t("Check"));
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, p.name || p.chip || p.port), h("div", { class: "muted" }, sub)), side];
  const note = p.kind === "klipper" ? t("AMPI talks to the computer that runs Klipper: set that up from the network list or by its address.")
    : state.result ? state.result.message : "";
  if (note) parts.push(h("p", { class: `${state.result && !state.result.ok && !setUp ? "setup-error" : "setup-small"} setup-wide` }, note));
  if (setUp) {
    parts.push(h("span", { class: "setup-connected setup-wide" }, setupIcon("check", 20), t("Set up")));
  } else if (state.result && state.result.ok && state.result.family === "marlin") {
    const baud = state.result.baud || 115200;
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("Add it as a Marlin printer on {port} at {baud} baud. Boards that reset when the port opens can end a print started from their display.",
        { port: p.port, baud })));
    parts.push(state.result.added
      ? h("span", { class: "setup-connected setup-wide" }, setupIcon("check", 20), t("Connected"))
      : h("button", { type: "button", class: "primary setup-wide", disabled: state.busy,
          onclick: () => setupUsbAddMarlin(p, state.result) }, t("Add as Marlin printer")));
  }
  return h("div", { class: "setup-card" }, ...parts);
}
async function setupUsbCheck(p) {
  if (!(await confirmBox(t("Opening {port} restarts many boards, and a print running from their SD card stops. Check it now?", { port: p.port }), t("Check")))) return;
  SETUP.usbChecks[p.key] = { busy: true };
  renderSetup();
  let result;
  try {
    result = await api("/api/setup/usb-check", { method: "POST", body: { key: p.key } });
  } catch (e) {
    result = { ok: false, message: e.message };
  }
  SETUP.usbChecks[p.key] = { busy: false, result };
  renderSetup();
}
function setupUsb() {
  const u = SETUP.usb;
  const serial = (u && u.serial) || [], cameras = (u && u.cameras) || [];
  if (SETUP.searching || (!serial.length && !cameras.length)) return null;
  return [h("p", { class: "setup-small setup-others" }, t("Plugged by USB into the computer AMPI runs on:")),
    serial.length ? h("div", { class: "setup-cards" }, serial.map(setupUsbCard)) : null,
    serial.some((p) => p.kind !== "klipper")
      ? h("p", { class: "setup-small" }, t("“Check” opens the port and asks the board which firmware it runs. Many boards restart when the port opens: do not check a printer that is printing."))
      : null,
    cameras.length ? h("p", { class: "setup-small" }, t("Cameras: {names}", { names: cameras.map((c) => c.name).join(", ") })) : null];
}

function setupPasswordField(card, key, connect, optional = false) {
  const id = `setup-password-${key.replace(/[^A-Za-z0-9]/g, "")}`;
  return h("div", { class: "setup-code-box" }, h("div", { class: "setup-field" },
    h("label", { for: id }, optional ? t("Password (optional)") : t("Password")),
    h("input", { id, type: "password", autocomplete: "off", maxlength: "64", value: card.password || "",
      oninput: (e) => { card.password = e.target.value; }, onkeydown: (e) => { if (e.key === "Enter") connect(); } })),
  h("button", { type: "button", class: "primary", disabled: card.state === "busy", onclick: connect }, t("Connect")),
  h("p", { class: "setup-small" }, t("The password set on the Duet with M551. It stays on this computer.")));
}

// A found printer with what setting it up needs. The setup assistant keeps its cards in SETUP.cards; the chat
// (propose_printer_setup) passes its own store, redraw and root.
function setupPrinterCard(f, { cards = SETUP.cards, rerender = renderSetup, root = setupDialog } = {}) {
  if (f.supported === false) return setupOtherCard(f);
  const key = setupCardKey(f);
  // the fields' ids: the setup dialog keeps its cards when closed, so a card in the chat gets ids of its own
  const fieldKey = root === setupDialog ? key : `chat${key}`;
  const card = cards[key] || (cards[key] = { state: f.known ? "known" : "new", code: "", password: "", username: "maker", path: f.path || "", apiKey: "",
    kind: f.type, model: f.type === "flashforge" ? "flashforge" : f.model || "" });
  const octo = f.type === "octoprint";
  const bambu = f.type === "bambu";
  const coded = bambu || f.type === "flashforge";         // these need the access code from the printer's screen
  const needSerial = coded && !f.serial;                  // the search did not bring the serial number along
  const duet = f.type === "reprap";
  const prusa = f.type === "prusalink";
  const locked = duet && f.password === true;             // a Duet with a password (rr_connect answered err 1)
  // a Duet that refused to connect (wrong guess, or no free session in the search) offers the password from now on
  if (duet && card.state === "failed") card.ask = true;
  const asks = coded || locked || (duet && !!card.ask) || prusa;
  // the product says what it is when the name is the owner's own (a host name such as "voron")
  const product = f.product && f.product !== f.name && !String(f.name || "").includes(f.product) ? f.product : "";
  const sub = card.state === "added" ? f.host : [product, f.host, card.state === "known" ? t("already set up")
    : octo ? t("Connect with OctoPrint") : coded ? t("needs the access code") : locked || prusa ? t("needs the password")
    : duet && f.password !== false ? "" : t("no password needed")].filter(Boolean).join(" · ");
  let side = null;
  if (card.state === "added" || card.state === "known") {
    side = h("span", { class: "setup-connected" }, setupIcon("check", 20), card.state === "added" ? t("Connected")
      : f.known_name || t("Set up"));
  } else if (card.state === "busy") {
    side = h("span", { class: "setup-wait" }, t("Connecting …"));
  } else if (card.state === "new" || (card.state === "failed" && !asks)) {
    side = h("button", { type: "button", class: "primary setup-act", onclick: () => {
      if (octo) return setupOctoprintPair(f, card, rerender);
      if (!asks) return setupConnect(f, card, rerender);
      card.state = "code";
      rerender();
      const field = root.querySelector(`#setup-${locked ? "password" : "code"}-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`);
      if (field) field.focus();
    } }, octo ? t("Connect with OctoPrint") : card.state === "failed" ? t("Try again") : t("Add"));
  }
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, f.name || f.product), h("div", { class: "muted" }, sub)), side];
  if (card.state === "failed" && card.message) {
    parts.push(h("p", { class: "setup-error setup-wide" }, card.message, card.hint ? ` ${card.hint}` : ""));
  }
  const connect = () => setupConnect(prusa ? { ...f, username: card.username || "maker", password: card.password || "" }
    : duet ? { ...f, password: card.password || "" }
    : needSerial ? { ...f, serial: card.serial || "" } : f, card, rerender);
  if (prusa && ["code", "failed", "busy"].includes(card.state)) {
    const fid = `setup-prusa-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`;
    const pfield = (label, val, setter, attrs = {}) => h("div", { class: "setup-field" }, h("label", { for: `${fid}-${label}` }, label),
      h("input", { id: `${fid}-${label}`, value: val || "", autocomplete: "off", ...attrs, oninput: (e) => setter(e.target.value) }));
    parts.push(h("div", { class: "setup-wide" },
      pfield(t("User name"), card.username, (v) => { card.username = v; }, { placeholder: "maker" }),
      pfield(t("Password (shown on the printer)"), card.password, (v) => { card.password = v; }, { type: "password", maxlength: "64" }),
      h("button", { type: "button", class: "primary", disabled: card.state === "busy" || !card.password, onclick: connect }, t("Connect"))));
  }
  if (asks && !prusa && ["code", "failed", "busy"].includes(card.state)) {
    parts.push(h("div", { class: "setup-wide" }, duet ? setupPasswordField(card, fieldKey, connect, !locked)
      : setupCodeFields(card, fieldKey, bambu && !f.model, connect, needSerial)));
  }
  if (octo && (card.state === "busy" || card.state === "manualkey" || card.pairText) && card.state !== "failed") {
    const fid = `setup-octo-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`;
    const textField = (label, val, setter, attrs = {}) => h("div", { class: "setup-field" }, h("label", { for: `${fid}-${label}` }, label),
      h("input", { id: `${fid}-${label}`, value: val || "", autocomplete: "off", ...attrs,
        oninput: (e) => setter(e.target.value) }));
    const panel = [card.pairText ? h("p", { class: "setup-small" }, card.pairText) : null,
      card.state !== "busy" ? textField(t("Path (only if OctoPrint is behind a prefix, usually empty)"), card.path, (v) => { card.path = v; }) : null,
      card.authDialog && card.state === "busy" ? h("a", { class: "button plain setup-act", href: card.authDialog, target: "_blank", rel: "noopener" }, t("Confirm in OctoPrint")) : null,
      card.state === "busy" ? h("span", { class: "setup-wait" }, t("Waiting for OctoPrint to confirm...")) : null,
      card.state === "manualkey" ? [textField(t("API key"), card.apiKey, (v) => { card.apiKey = v; }, { type: "password" }),
        h("p", { class: "setup-small" }, t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.")),
        h("button", { type: "button", class: "primary setup-act", disabled: !card.apiKey,
          onclick: () => setupConnect({ ...f, path: card.path || "", api_key: card.apiKey }, card, rerender) }, t("Use your own API key instead"))] : null,
      card.state === "busy" && card.pairToken ? h("button", { type: "button", class: "plain setup-act",
        onclick: () => setupOctoprintCancel(card, rerender) }, t("Cancel")) : null];
    parts.push(h("div", { class: "setup-wide" }, panel));
  }
  if (bambu && card.state === "added") {
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("Bambu Lab: monitoring works in cloud mode; control from AMPI needs LAN Only mode with developer mode.")));
  }
  return h("div", { class: `setup-card ${card.state}` }, parts);
}

function setupManualForm() {
  const m = SETUP.manual;
  const field = (label, key, attrs = {}) => {
    const id = `setup-manual-${key}`;
    return h("div", { class: "setup-field" }, h("label", { for: id }, label),
      h("input", { id, value: m[key] || "", autocomplete: "off", ...attrs, oninput: (e) => { m[key] = e.target.value.trim(); } }));
  };
  const types = [["moonraker", "Klipper / Moonraker"], ["bambu", "Bambu Lab (LAN)"],
    ["flashforge", "FlashForge Creator 5 (LAN)"], ["reprap", "RepRapFirmware (Duet)"], ["octoprint", "OctoPrint"], ["prusalink", "PrusaLink (Prusa)"]];
  const type = h("div", { class: "setup-field" }, h("label", { for: "setup-manual-type" }, t("Type")),
    h("select", { id: "setup-manual-type", onchange: (e) => {
      setupDropPairing(m);
      SETUP.manual = { ...m, type: e.target.value, state: "new", message: "", pairToken: "", pairText: "",
        pairCancel: false, authDialog: "" };
      renderSetup();
    } }, types.map(([v, label]) => h("option", { value: v, selected: m.type === v }, label))));
  const fields = [type, field(t("Name"), "name", { placeholder: t("optional") }),
    field(t("Address (IP or host name)"), "host", { placeholder: "192.168.1.50", inputmode: "url" })];
  if (m.type === "moonraker" || m.type === "reprap" || m.type === "octoprint" || m.type === "prusalink") fields.push(field(t("Port"), "port", { placeholder: "80", inputmode: "numeric" }));
  if (m.type === "prusalink") {
    fields.push(field(t("User name"), "username", { placeholder: "maker" }));
    fields.push(field(t("Password (shown on the printer)"), "password", { type: "password" }));
  }
  if (m.type === "octoprint") {
    fields.push(field(t("Path (only if OctoPrint is behind a prefix, usually empty)"), "path", { placeholder: "" }));
    fields.push(field(t("API key"), "apiKey", { type: "password" }));
  }
  if (m.type === "bambu" || m.type === "flashforge") fields.push(field(t("Serial number"), "serial"));
  if (m.type === "reprap") fields.push(field(t("Password (optional)"), "password", { type: "password" }));
  const connect = () => {
    if (m.type === "octoprint") {
      const entry = { type: "octoprint", host: m.host || "", port: m.port || 80, path: m.path || "", name: m.name || "", product: "OctoPrint" };
      if (m.apiKey) return setupConnect({ ...entry, api_key: m.apiKey }, m);
      m.path = m.path || "";
      return setupOctoprintPair(entry, m);
    }
    return setupConnect({ type: m.type, host: m.host || "", port: m.port || "", serial: m.serial || "",
      name: m.name || "", username: m.username || "maker", password: m.password || "" }, m);
  };
  const parts = [h("div", { class: "setup-manual-fields" }, fields)];
  if (m.type === "bambu" || m.type === "flashforge") {
    if (m.type === "flashforge") m.model = "flashforge";        // no series to choose: the code fields need one
    parts.push(setupCodeFields(m, "manual", m.type === "bambu", connect));
  } else {
    parts.push(h("button", { type: "button", class: "primary setup-act", disabled: m.state === "busy", onclick: connect },
      m.type === "octoprint" ? t("Connect with OctoPrint") : m.state === "busy" ? t("Connecting …") : t("Connect")));
    if (m.type === "octoprint" && m.pairText) parts.push(h("p", { class: "setup-small" }, m.pairText));
    if (m.type === "octoprint" && m.authDialog && m.state === "busy")
      parts.push(h("a", { class: "button plain setup-act", href: m.authDialog, target: "_blank", rel: "noopener" }, t("Confirm in OctoPrint")));
    if (m.type === "octoprint" && m.state === "busy" && m.pairToken)
      parts.push(h("button", { type: "button", class: "plain setup-act", onclick: () => setupOctoprintCancel(m) }, t("Cancel")));
    if (m.type === "octoprint" && m.state === "manualkey")
      parts.push(h("button", { type: "button", class: "plain setup-act", disabled: !m.apiKey,
        onclick: () => setupConnect({ type: "octoprint", host: m.host || "", port: m.port || 80, path: m.path || "", name: m.name || "", api_key: m.apiKey || "" }, m) }, t("Use your own API key instead")));
  }
  if (m.state === "failed" && m.message) parts.push(h("p", { class: "setup-error" }, m.message, m.hint ? ` ${m.hint}` : ""));
  return h("div", { class: "setup-card setup-manual" }, h("div", { class: "setup-card-name setup-wide" },
    t("Enter the printer by hand")), h("div", { class: "setup-wide" }, parts));
}

function setupPrinters() {
  const all = SETUP.found || [];
  const found = all.filter((f) => f.supported !== false);
  const others = all.filter((f) => f.supported === false);
  const fresh = found.filter((f) => !f.known).length;
  let lead;
  if (SETUP.searching) lead = t("I am searching your home network for printers …");
  else if (!all.length && SETUP.container) lead = t("AMPI runs in Docker and cannot search your home network from there. Enter your printer by hand.");
  else if (!found.length && others.length) lead = t("I searched your home network but found no printer AMPI can control yet.");
  else if (!found.length) lead = t("I searched your home network but found no printer.");
  else if (found.length === 1) lead = t("I searched your home network and found 1 printer.");
  else lead = t("I searched your home network and found {n} printers.", { n: found.length });
  return [
    setupTitle(t("Your printers")), setupLead(lead),
    SETUP.searching ? h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))) : null,
    SETUP.searchError ? h("p", { class: "setup-error" }, SETUP.searchError) : null,
    found.length ? h("div", { class: "setup-cards" }, found.map(setupPrinterCard)) : null,
    others.length && !SETUP.searching ? [h("p", { class: "setup-small setup-others" },
      t("Also in the network, not supported by AMPI yet:")), h("div", { class: "setup-cards" }, others.map(setupOtherCard))]
      : null,
    setupUsb(),
    h("div", { class: "setup-links" },
      h("button", { type: "button", class: "link setup-link", disabled: SETUP.searching, onclick: setupSearch }, t("Search once more")),
      h("button", { type: "button", class: "link setup-link", "aria-expanded": String(!!SETUP.manual), onclick: () => {
        if (SETUP.manual) setupDropPairing(SETUP.manual);
        SETUP.manual = SETUP.manual ? null : { type: "moonraker", state: "new", code: "", model: "" };
        renderSetup();
      } }, t("My printer is not listed"))),
    SETUP.manual ? setupManualForm() : null,
    !fresh && !found.length && !SETUP.searching && !SETUP.manual
      ? h("p", { class: "setup-small" }, t("Check that the printer is switched on and in the same network as this computer.")) : null,
    setupNav(2),
  ];
}

/* -- Step 4: AI -- */
const setupServer = () => ((SETUP.check && SETUP.check.ai.servers) || []).find((s) => s.models.length);
function setupLocalModel(server) {
  const wanted = SETUP.check.ai.model;
  // the offered model, else one that reads images and calls tools (qwen3-vl), else whatever the server has
  return server.models.find((m) => m === wanted) || server.models.find((m) => m.includes("qwen3-vl")) || server.models[0];
}

function setupAiNote() {
  const c = SETUP.check, ai = c.ai;
  const account = (c.accounts || [])[0];
  if (SETUP.aiBusy === "login") return [t("Waiting for the sign-in …")];
  if (!SETUP.ai) return [t("Your AI is already set up. Choose something only if you want to change it.")];
  if (SETUP.ai === "chatgpt") {
    if (account) return [t("You are already signed in as {email}. After “Next” I use this account.", { email: account.email || account.id })];
    return [setupLocal() ? t("After “Next” the OpenAI sign-in opens. You enter your password only there, never in AMPI.")
      : t("AMPI runs on another computer. Sign in on your own computer with “ampi auth chatgpt login --export chatgpt.json”, copy the file to the server and run “ampi auth chatgpt import chatgpt.json” there (see the README).")];
  }
  if (SETUP.ai === "local") {
    const server = setupServer();
    if (server) return [t("After “Next” I use {model} in {name}.", { model: setupLocalModel(server), name: server.name })];
    if (ai.disk_free_gb < ai.disk_gb) return [t("The model needs about {gb} GB of free disk space, but there is less. Free some space, then press “Check again”.", { gb: Math.round(ai.disk_gb) }),
      h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again"))];
    if (ai.ollama || ai.ollama_auto) {
      return [t("After “Next” I install the AI program and a suitable model ({model}, about {gb} GB). That takes a while, I show you the progress.",
        { model: ai.model, gb: Math.round(ai.model_gb) })];
    }
    return [t("Install Ollama with this command, then press “Check again”."), ai.ollama_command ? setupCommand(ai.ollama_command) : null,
      h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again"))];
  }
  return [t("No problem. You can choose later under Settings → AI.")];
}

async function setupChatGPTSignIn() {
  const r = await api("/api/ai/chatgpt/login", { method: "POST", body: { profile: null } });
  window.open(r.url, "_blank", "noopener");
  for (let i = 0; i < 300 && setupDialog.open; i++) {             // the sign-in may take up to 10 minutes
    await new Promise((resolve) => setTimeout(resolve, 2000));
    let data;
    try {
      data = await api("/api/ai/chatgpt");
    } catch {
      continue;
    }
    const login = data.login || {};
    if (login.active) continue;
    if (login.error) throw new Error(login.error);
    const account = (data.profiles || []).find((p) => p.id === login.result);
    if (account && account.signed_in && account.plan_usage) return account;
    if (account && account.signed_in) throw new Error(t("Signed in, but plan usage was not allowed"));
    break;
  }
  throw new Error(t("The sign-in was not finished."));
}

async function setupAiNext() {
  const c = SETUP.check;
  if (!SETUP.ai) return setupGo(4);                                  // the AI that is set up stays
  SETUP.aiError = "";
  try {
    if (SETUP.ai === "later") {
      SETUP.aiBusy = "save";
      renderSetup();
      await api("/api/setup/ai", { method: "POST", body: { choice: "later" } });
      SETUP.aiResult = { choice: "later" };
    } else if (SETUP.ai === "chatgpt") {
      let account = (c.accounts || [])[0];
      if (!account && !setupLocal()) {
        SETUP.aiResult = { choice: "chatgpt", pending: true };      // signed in later with the CLI
      } else {
        if (!account) {
          SETUP.aiBusy = "login";
          renderSetup();
          account = await setupChatGPTSignIn();
        }
        SETUP.aiBusy = "save";
        renderSetup();
        await api("/api/setup/ai", { method: "POST", body: { choice: "chatgpt", profile: account.id } });
        SETUP.aiResult = { choice: "chatgpt", email: account.email || "" };
      }
    } else {
      let server = setupServer();
      if (!server) {
        SETUP.aiBusy = "ollama";
        const ollama = await setupInstall("ollama");
        if (!ollama || ollama.state !== "done") throw new Error((ollama && ollama.message) || t("The installation failed."));
        SETUP.aiBusy = "model";
        const model = await setupInstall("model", c.ai.model);
        if (!model || model.state !== "done") throw new Error((model && model.message) || t("The installation failed."));
        server = { name: "Ollama", base_url: OLLAMA_URL, models: [c.ai.model] };
      }
      SETUP.aiBusy = "save";
      renderSetup();
      const model = setupLocalModel(server);
      await api("/api/setup/ai", { method: "POST", body: { choice: "local", base_url: server.base_url, model } });
      SETUP.aiResult = { choice: "local", model };
    }
    SETUP.aiBusy = "";
    setupGo(4);
  } catch (e) {
    SETUP.aiBusy = "";
    SETUP.aiError = e.message;
    renderSetup();
  }
}

function setupAi() {
  const c = SETUP.check;
  const head = [setupTitle(t("Which AI should help you?")),
    setupLead(t("The AI answers your questions and looks at the camera image, for example whether a print is failing."))];
  if (!c) {
    return [...head, SETUP.checkError ? h("p", { class: "setup-error" }, SETUP.checkError)
      : h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))), setupNav(3)];
  }
  const ai = c.ai, hw = c.hardware;
  if (SETUP.ai === null) SETUP.ai = S.client.ai_ready ? "" : ai.recommended;
  const server = setupServer();
  const tiers = [t("Too weak"), t("Small model"), t("Large model")];
  const tier = { none: 0, slow: 1, small: 1, large: 2 }[ai.tier] ?? 0;
  const tierText = {
    none: t("There is too little memory for an AI on this computer. ChatGPT works anyway."),
    slow: t("A small model runs, but slowly: an answer takes a while, a camera image much longer."),
    small: t("A small model runs smoothly. A large one would need more graphics memory."),
    large: t("Even a large model runs smoothly."),
  }[ai.tier];
  const figure = (value, label) => h("div", {}, h("span", { class: "setup-figure-value" }, value), " ",
    h("span", { class: "muted" }, label));
  const hardware = h("div", { class: "setup-hw" },
    h("div", { class: "setup-hw-figs" }, h("div", { class: "setup-hw-title" }, t("Your computer")),
      figure(`${Math.round(hw.ram_gb)} GB`, t("memory")),
      figure(hw.gpu ? `${Math.round(hw.vram_gb)} GB` : "–", hw.unified ? t("shared with the graphics") : t("graphics card")),
      figure(String(hw.cores), t("processor cores"))),
    h("div", { class: "setup-meter", role: "img", "aria-label": t("Rating: {tier}", { tier: tiers[tier] }) },
      tiers.map((label, i) => h("div", { class: i === tier ? "on" : "" }, label))),
    h("p", { class: "setup-small" }, tierText));
  const options = [
    { id: "chatgpt", title: t("ChatGPT plan"),
      text: t("You have ChatGPT Plus or Pro? Sign in once, done. Best at reading camera images. Needs the internet.") },
    { id: "local", title: t("On this computer"), disabled: ai.tier === "none" && !server,
      text: server ? t("Free and without the internet. I found {name} on your computer.", { name: server.name })
        : t("Free and without the internet. Good for questions, weaker with camera images. I download everything for you.") },
    { id: "later", title: t("No AI for now"),
      text: t("AMPI watches and controls your printers without AI too. You can switch it on at any time.") },
  ].map((o) => h("button", { type: "button", class: "setup-option", "aria-pressed": String(SETUP.ai === o.id),
    disabled: o.disabled || !!SETUP.aiBusy, onclick: () => {
      SETUP.ai = SETUP.ai === o.id && S.client.ai_ready ? "" : o.id;
      SETUP.aiError = "";
      renderSetup();
    } },
  o.id === ai.recommended && !S.client.ai_ready ? h("span", { class: "setup-tag" }, t("Recommended for you")) : null,
  h("span", { class: "setup-option-title" }, o.title), h("span", { class: "setup-option-text" }, o.text)));
  const job = SETUP.jobs[SETUP.aiBusy];
  const blocked = SETUP.ai === "local" && !server && ((!ai.ollama && !ai.ollama_auto) || ai.disk_free_gb < ai.disk_gb);
  return [...head, hardware, h("div", { class: "setup-options" }, options),
    h("div", { class: "setup-note" }, setupAiNote()),
    job && job.state === "running" ? h("div", { class: "setup-row busy" }, setupIcon("busy"),
      h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, job.label), setupProgress(job))) : null,
    SETUP.aiError ? h("p", { class: "setup-error" }, SETUP.aiError) : null,
    h("button", { type: "button", class: "link setup-link", disabled: !!SETUP.aiBusy, onclick: () => {
      closeSetup();
      switchTab("settings");
      setTimeout(() => settingsScrollTo("settings-ai"), 300);
    } }, t("Use another provider with an API key (for experienced users)")),
    setupNav(3, { next: setupAiNext, disabled: !!SETUP.aiBusy || blocked,
      label: SETUP.aiBusy ? t("One moment …") : t("Next") })];
}

/* -- Step 5: done -- */
function setupDone() {
  const c = SETUP.check;
  const missing = c ? c.items.filter((i) => i.status === "missing") : [];
  const ffmpeg = SETUP.jobs.ffmpeg && SETUP.jobs.ffmpeg.state === "done";
  const added = Object.values(SETUP.cards).filter((card) => card.state === "added").map((card) => card.label);
  const printers = Object.keys(S.states).length;
  const r = SETUP.aiResult;
  let ai;
  if (r && r.choice === "chatgpt") {
    ai = r.pending ? [false, t("ChatGPT: the sign-in is still missing. Sign in as described under Settings → AI.")]
      : [true, r.email ? t("ChatGPT plan ({email})", { email: r.email }) : t("ChatGPT plan")];
  } else if (r && r.choice === "local") ai = [true, t("Local model: {model}", { model: r.model })];
  else if (r && r.choice === "later") ai = [false, t("Off. At any time under Settings → AI")];
  else ai = S.client.ai_ready ? [true, t("Set up and ready")] : [false, t("Not set up yet. At any time under Settings → AI")];
  const rows = [
    [t("Computer"), !missing.length, !missing.length ? (ffmpeg ? t("Checked, ffmpeg installed") : t("Checked, everything is there"))
      : t("Checked. Still missing: {list}", { list: missing.map((i) => i.title).join(", ") })],
    [t("Printers"), added.length > 0 || printers > 0, added.length ? t("{names} connected", { names: added.join(", ") })
      : printers ? t("{n} set up", { n: printers }) : t("None yet. You can add one at any time.")],
    [t("AI"), ai[0], ai[1]],
  ];
  const leave = (tab) => {
    closeSetup();
    switchTab(tab);
  };
  return [
    setupTitle(t("All set!")), setupLead(t("This is what you set up:")),
    h("div", { class: "setup-cards" }, rows.map(([title, ok, text]) => h("div", { class: "setup-row" },
      setupIcon(ok ? "ok" : "warn", 28), h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, title),
        h("div", { class: "setup-row-detail" }, text))))),
    h("div", { class: "setup-done-actions" },
      h("button", { type: "button", class: "primary setup-next", onclick: () => leave("overview") }, t("To the overview")),
      S.client.ai_ready ? h("button", { type: "button", class: "plain setup-big", onclick: () => leave("assistant") },
        t("Ask Ampi something")) : null),
    h("p", { class: "setup-small" }, t("You find Ampi at any time under Settings → Setup, also when something is missing later.")),
    h("button", { type: "button", class: "link setup-link", onclick: () => openSetup(true) }, t("Start again from the beginning")),
  ];
}

/* -- What Ampi says -- */
function setupSay() {
  const s = SETUP.step, c = SETUP.check;
  if (s === 0) return ["wave", t("Hello, I am Ampi! I help you set everything up. I explain every step.")];
  if (s === 1) {
    if (!c) return SETUP.checkError ? ["bad", t("I cannot reach AMPI right now. Try again in a moment.")]
      : ["think", t("I am looking at your computer …")];
    const job = SETUP.jobs.ffmpeg;
    if (job && job.state === "running") return ["think", t("I am installing ffmpeg. One moment, you do not need to do anything.")];
    if (job && job.state === "failed") return ["bad", t("That did not work. I wrote down why, in red.")];
    const missing = c.items.filter((i) => i.status === "missing");
    const ff = missing.find((i) => i.id === "ffmpeg");
    if (ff && !ff.auto) return ["warn", t("Almost everything is fine! Only ffmpeg is missing. I cannot install it here myself, but I show you how.")];
    if (ff) {
      const cam = setupCameraPrinter();
      return ["warn", cam ? t("Almost everything is fine! Only ffmpeg is missing. With it I show you the camera image of your {name}. Shall I install it?", { name: cam })
        : t("Almost everything is fine! Only ffmpeg is missing. With it I show you the camera image of your Bambu printer. Shall I install it?")];
    }
    if (missing.length) return ["warn", t("Something needs your attention. Look at the yellow line.")];
    return ["ok", t("Great, your computer is ready. Now we look for your printers.")];
  }
  if (s === 2) {
    const cards = [...Object.values(SETUP.cards), ...(SETUP.manual ? [SETUP.manual] : [])];
    const found = (SETUP.found || []).filter((f) => f.supported !== false);
    const asking = cards.find((x) => x.state === "code");
    if (SETUP.searching) return ["think", t("I am searching your home network for printers …")];
    if (cards.some((x) => x.state === "busy")) return ["think", t("I am connecting to the printer …")];
    if (cards.some((x) => x.state === "failed")) return ["bad", t("I could not connect. Look at the note at the printer.")];
    if (asking && asking.kind === "reprap") return ["warn", t("This Duet has a password. Enter the one set with M551.")];
    if (asking && asking.kind === "flashforge") return ["warn", t("For FlashForge printers I need the access code. It is shown on the printer’s screen.")];
    if (asking) return ["warn", t("For Bambu printers I need the access code. It is shown on the printer’s screen.")];
    if (cards.some((x) => x.state === "added")) return ["ok", t("Connected! You can add another printer or go on.")];
    const fresh = found.filter((f) => !f.known).length;
    if (found.length && !fresh) return ["ok", t("Your printers are already set up. You can go on.")];
    if (fresh === 1) return ["wave", t("I found 1 printer. Tap “Add” next to your printer.")];
    if (fresh) return ["wave", t("I found {n} printers. Tap “Add” next to your printer.", { n: fresh })];
    if ((SETUP.found || []).length) return ["warn", t("I found no printer AMPI can control yet. You can enter yours by hand.")];
    return ["warn", t("I found no printer. Is it switched on and in the same network? You can also enter it by hand.")];
  }
  if (s === 3) {
    if (!c) return ["think", t("I am looking at your computer …")];
    if (SETUP.aiBusy === "ollama") return ["think", t("I am setting up the AI program. That takes a while, you do not need to do anything.")];
    if (SETUP.aiBusy === "model") return ["think", t("I am downloading the AI model. That takes a while, you do not need to do anything.")];
    if (SETUP.aiBusy === "login") return ["think", t("Sign in with OpenAI in the new window. I wait here.")];
    if (SETUP.aiError) return ["bad", t("That did not work. I wrote down below why.")];
    if (S.client.ai_ready && !SETUP.ai) return ["ok", t("Your AI already works. You can keep it or choose another one.")];
    return ["ok", t("I checked your computer and marked a recommendation for you. You can change it later at any time.")];
  }
  return ["wave", t("Done! If you need help, just ask me.")];
}

/* ---------- The phone: pairing and notifications (ADR 0006) ---------- */
const PUSH = { reg: null, info: null, sub: null, installPrompt: null };
const isIOS = () => /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isStandalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const needsAttention = (s) => s.status === "error" || s.status === "paused" || !!s.prompt
  || (s.alerts || []).some((a) => a.level === "critical");
const pushEventChoices = () => [["important", t("important events")], ["jobs", t("print jobs only")], ["all", t("all events")]];
window.addEventListener("beforeinstallprompt", (e) => {     // Chrome and Edge: "Install app" from AMPI's own button
  e.preventDefault();
  PUSH.installPrompt = e;
});

function deviceLabel() {
  const ua = navigator.userAgent;
  const device = /iPhone/.test(ua) ? "iPhone" : isIOS() ? "iPad" : /Android/.test(ua) ? "Android"
    : /Mac OS X/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : t("Device");
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome"
    : /Safari\//.test(ua) ? "Safari" : "";
  return browser && !isStandalone() ? `${device} · ${browser}` : device;
}

function urlB64ToBytes(text) {
  const b64 = (text + "=".repeat((4 - (text.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}
const sameBytes = (buf, bytes) => !!buf && buf.byteLength === bytes.length && new Uint8Array(buf).every((b, i) => b === bytes[i]);

async function registerServiceWorker() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) return null;
  try {
    PUSH.reg = await navigator.serviceWorker.register("/sw.js");
    PUSH.sub = PUSH.reg.pushManager ? await PUSH.reg.pushManager.getSubscription() : null;
  } catch {
    PUSH.reg = null;
  }
  return PUSH.reg;
}
if ("serviceWorker" in navigator) {
  // A notification tapped while AMPI is open: the service worker asks the page to show that printer
  navigator.serviceWorker.addEventListener("message", (e) => {
    if (e.data && e.data.type === "open-printer" && S.states[e.data.printer]) openControl(e.data.printer);
  });
}

// The app badge counts the printers that need someone, as the notifications do
function updateBadge() {
  if (!navigator.setAppBadge) return;
  const n = Object.values(S.states).filter(needsAttention).length;
  (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
}

// A phone opened from the QR code: #pair=CODE signs it in. After # the code never reaches a server or its log.
async function pairFromLink() {
  const m = /^#pair=([A-Za-z0-9-]{4,20})$/.exec(location.hash);
  if (!m) return false;
  history.replaceState(null, "", "/");
  try {
    const r = await api("/api/login", { method: "POST", body: { token: m[1] } });
    S.signIn = true;
    applyAccess(r.level);
    S.justPaired = true;
    return true;
  } catch (e) {
    toast(t("The code from the QR code did not work: {error}", { error: e.message }), "warn");
    return false;
  }
}

/* ---------- Signing in a screen from another device (ADR 0008) ---------- */
const SCREEN_SIGNIN = { id: "", pollTimer: null, tickTimer: null, ends: 0, polling: false };

function finishLogin(level, { paired = false } = {}) {
  S.signIn = true;
  S.justPaired = !!paired;
  applyAccess(level);
  screenSignInStop();
  $("#login-dialog").close();
  connect();
  switchTab(S.tab);
  openPendingSigninDialog();
}

function screenSignInIdle() {
  const start = $("#screen-signin-start");
  if (!start) return;
  start.hidden = false;
  $("#screen-signin-cancel").hidden = true;
  const qr = $("#screen-signin-qr");
  qr.hidden = true;
  qr.innerHTML = "";
  $("#screen-signin-line").hidden = true;
  $("#screen-signin-code").textContent = "";
  $("#screen-signin-status").textContent = "";
}

function screenSignInStop() {
  clearInterval(SCREEN_SIGNIN.pollTimer);
  clearInterval(SCREEN_SIGNIN.tickTimer);
  SCREEN_SIGNIN.pollTimer = null;
  SCREEN_SIGNIN.tickTimer = null;
  const id = SCREEN_SIGNIN.id;
  SCREEN_SIGNIN.id = "";
  return id;
}

async function screenSignInStart() {
  screenSignInStop();
  try {
    const r = await api("/api/signin-request", { method: "POST", body: { url: location.origin }, noLogin: true });
    SCREEN_SIGNIN.id = r.id;
    SCREEN_SIGNIN.ends = Date.now() + (r.expires_in || 0) * 1000;
    const qr = $("#screen-signin-qr");
    if (r.qr) {
      qr.innerHTML = r.qr;          // an SVG AMPI made itself
      qr.hidden = false;
    } else {
      qr.innerHTML = "";
      qr.hidden = true;
    }
    $("#screen-signin-code").textContent = r.code;
    $("#screen-signin-line").hidden = false;
    $("#screen-signin-start").hidden = true;
    $("#screen-signin-cancel").hidden = false;
    const status = $("#screen-signin-status");
    const tick = () => {
      const left = Math.max(0, Math.ceil((SCREEN_SIGNIN.ends - Date.now()) / 1000));
      status.textContent = left > 0 ? t("Waiting for approval on another device ...")
        : t("This sign-in request has expired.");
    };
    tick();
    SCREEN_SIGNIN.tickTimer = setInterval(tick, 1000);
    SCREEN_SIGNIN.pollTimer = setInterval(screenSignInPoll, 3000);
  } catch (e) {
    if (e.status === 404) {
      $("#screen-signin").hidden = true;
      return;
    }
    toast(e.message, "warn");
  }
}

async function screenSignInPoll() {
  const id = SCREEN_SIGNIN.id;
  if (!id || SCREEN_SIGNIN.polling) return;
  SCREEN_SIGNIN.polling = true;
  let r;
  try {
    r = await api("/api/signin-request/poll", { method: "POST", body: { id }, noLogin: true });
  } catch {
    return;                          // a lost poll: keep waiting, the next one asks again
  } finally {
    SCREEN_SIGNIN.polling = false;   // only one poll at a time: an approved answer cannot be overtaken by expired
  }
  if (SCREEN_SIGNIN.id !== id) return;
  if (r.status === "pending") return;
  if (r.status === "approved") {
    screenSignInStop();
    $("#screen-signin-status").textContent = t("Approved - signing in ...");
    finishLogin(r.level);
    return;
  }
  screenSignInStop();
  $("#screen-signin-status").textContent = r.status === "denied" ? t("Denied on the other device.")
    : t("This sign-in request has expired.");
  $("#screen-signin-start").hidden = false;
  $("#screen-signin-cancel").hidden = true;
}

async function screenSignInCancel() {
  const id = screenSignInStop();
  if (id) {
    try {
      await api("/api/signin-request/cancel", { method: "POST", body: { id }, noLogin: true });
    } catch { /* the request expires on its own */ }
  }
  screenSignInIdle();
}

$("#screen-signin-start").addEventListener("click", screenSignInStart);
$("#screen-signin-cancel").addEventListener("click", screenSignInCancel);
$("#login-dialog").addEventListener("close", () => {
  const id = screenSignInStop();
  if (id) api("/api/signin-request/cancel", { method: "POST", body: { id }, noLogin: true }).catch(() => {});
  screenSignInIdle();
});

function normalizeSigninCode(text) {
  return String(text || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function findSigninRequest(requests, code) {
  const wanted = normalizeSigninCode(code);
  if (!wanted) return null;
  return (requests || []).find((item) => normalizeSigninCode(item.code) === wanted) || null;
}

function screenRequestTime(item) {
  const left = Math.max(0, Math.floor(item.expires_in || 0));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

async function screenApprove(code, level, refresh, state) {
  if (state && state.busy) return;
  if (state) state.busy = true;
  try {
    await api("/api/signin-requests/approve", { method: "POST", body: { code, level } });
    toast(t("Approved"));
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    if (state) state.busy = false;
  }
  if (refresh) refresh();
}

async function screenDeny(code, refresh) {
  try {
    await api("/api/signin-requests/deny", { method: "POST", body: { code } });
    toast(t("Denied"));
  } catch (e) {
    toast(e.message, "warn");
  }
  if (refresh) refresh();
}

function renderScreenApprovals(box, state, codeInput, details, refresh) {
  if (!state.requests.length) {
    fill(box, h("p", { class: "muted" }, t("No screen is asking to sign in.")));
    return;
  }
  fill(box, ...state.requests.map((item) => h("div", { class: "screen-request" },
    h("b", { class: "screen-signin-code" }, item.code),
    h("span", { class: "muted" }, `${item.client} · ${screenRequestTime(item)}`),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: () => {
        codeInput.value = item.code;
        state.level = "";
        renderScreenApprovalDetails(details, state, codeInput, refresh);
      } }, t("Select")),
      h("button", { class: "ghost", type: "button", onclick: () => screenDeny(item.code, refresh) }, t("Deny"))))));
}

function renderScreenApprovalDetails(details, state, codeInput, refresh) {
  const item = findSigninRequest(state.requests, codeInput.value);
  if (!item) {
    fill(details, normalizeSigninCode(codeInput.value)
      ? h("p", { class: "muted" }, t("No pending request with this code.")) : null);
    return;
  }
  if (state.level === "read" && !state.read) state.level = "";
  const choose = (value, label) => h("button", {
    class: state.level === value ? "primary" : "plain",
    type: "button",
    "aria-pressed": state.level === value ? "true" : "false",
    onclick: () => {
      state.level = value;
      renderScreenApprovalDetails(details, state, codeInput, refresh);
    },
  }, label);
  fill(details,
    h("p", {}, h("strong", {}, t("Sign in the screen at {client}?", { client: item.client }))),
    h("p", { class: "muted" }, `${item.code} · ${screenRequestTime(item)}`),
    h("div", { class: "row" },
      choose("full", t("full access")),
      state.read ? choose("read", t("monitoring only")) : null),
    h("div", { class: "row" },
      h("button", {
        class: "primary", type: "button", disabled: !state.level,
        onclick: () => {
          if (!state.level) return;
          screenApprove(item.code, state.level, refresh, state);
        },
      }, t("Confirm")),
      h("button", { class: "ghost", type: "button", onclick: () => {
        codeInput.value = "";
        state.level = "";
        renderScreenApprovalDetails(details, state, codeInput, refresh);
      } }, t("Cancel"))));
}

function screenApproveDialog(prefilled = "") {
  const code = h("input", { type: "text", value: prefilled, placeholder: "XXXX-XXXX",
    "aria-label": t("Sign in a screen"), maxlength: 9, autocomplete: "off" });
  const details = h("div", { id: "screen-approve-details" });
  const box = h("div", { id: "screen-approve-list" });
  const state = { requests: [], read: false, level: "", busy: false };
  const refresh = async () => {
    let r;
    try {
      r = await api("/api/signin-requests");
    } catch (e) {
      fill(box, h("p", { class: "muted" }, e.message));
      return;
    }
    state.requests = r.requests || [];
    state.read = !!r.read;
    if (state.level === "read" && !state.read) state.level = "";
    renderScreenApprovals(box, state, code, details, refresh);
    renderScreenApprovalDetails(details, state, code, refresh);
  };
  code.addEventListener("input", () => {
    state.level = "";
    renderScreenApprovalDetails(details, state, code, refresh);
  });
  const d = openPanelDialog(t("Sign in a screen"),
    h("div", { class: "pair" },
      h("p", { class: "hint" }, t("A screen that is not signed in asks to sign in. Only approve if you started it there.")),
      h("label", { class: "pair-field" }, h("span", {}, t("Code")), code),
      details,
      box));
  refresh();
  const timer = setInterval(refresh, 5000);
  d.addEventListener("close", () => clearInterval(timer), { once: true });
}

function signinFromLink() {
  const m = /^#signin=([A-Za-z0-9]{8})$/.exec(location.hash);
  if (!m) return;
  history.replaceState(null, "", "/");
  S.pendingSigninCode = m[1];
}

function openPendingSigninDialog() {
  const code = S.pendingSigninCode || "";
  if (!code || S.access !== "full") return;
  S.pendingSigninCode = "";
  screenApproveDialog(code);
}

function pushBlocker() {
  if (!window.isSecureContext) return t("Notifications need AMPI at an HTTPS address, e.g. with “tailscale serve”. The plain network address works for everything else.");
  if (isIOS() && !isStandalone()) return t("On an iPhone or iPad, add AMPI to the home screen first (Share → Add to Home Screen) and open it from there.");
  if (!pushSupported()) return t("This browser cannot receive notifications.");
  if (PUSH.info && !PUSH.info.available) return PUSH.info.reason;
  if (Notification.permission === "denied") return t("Notifications are blocked for AMPI. Allow them in the browser or system settings, then reload the page.");
  return "";
}

async function loadPush() {
  try {
    PUSH.info = await api("/api/push");
  } catch {
    PUSH.info = null;
  }
  return PUSH.info;
}

function myDevice() {
  const id = localStorage.getItem("ampi-push-device");
  return PUSH.sub && PUSH.info ? (PUSH.info.devices || []).find((d) => d.id === id) || null : null;
}

async function pushOn(events) {
  // First, while the tap still counts: iOS asks for permission only right after one
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    toast(t("Notifications were not allowed."), "warn");
    return renderPushCard();
  }
  try {
    const reg = PUSH.reg || (await registerServiceWorker());
    const info = PUSH.info || (await loadPush());
    if (!reg || !reg.pushManager || !info || !info.available) throw new Error(pushBlocker() || t("This browser cannot receive notifications."));
    await navigator.serviceWorker.ready;
    const key = urlB64ToBytes(info.key);
    let sub = await reg.pushManager.getSubscription();
    let replaces = "";
    const made = sub && sub.options && sub.options.applicationServerKey;
    if (made && !sameBytes(made, key)) {                       // made for an older key of AMPI
      replaces = sub.endpoint;
      await sub.unsubscribe();
      sub = null;
    }
    sub = sub || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }));
    PUSH.sub = sub;
    const device = await api("/api/push/devices", { method: "POST", body: { subscription: sub.toJSON(), label: deviceLabel(), events, replaces } });
    localStorage.setItem("ampi-push-device", device.id);
    await loadPush();
    toast(t("Notifications are on for this device."));
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushOff() {
  const mine = myDevice();
  try {
    if (PUSH.sub) await PUSH.sub.unsubscribe();
    PUSH.sub = null;
    if (mine) await api(`/api/push/devices/${encodeURIComponent(mine.id)}`, { method: "DELETE" });
    localStorage.removeItem("ampi-push-device");
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushChange(id, body) {
  try {
    await api(`/api/push/devices/${encodeURIComponent(id)}`, { method: "PATCH", body });
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushRemove(id) {
  try {
    await api(`/api/push/devices/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === localStorage.getItem("ampi-push-device")) {
      if (PUSH.sub) await PUSH.sub.unsubscribe().catch(() => {});
      PUSH.sub = null;
      localStorage.removeItem("ampi-push-device");
    }
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushTest(id) {
  try {
    const r = await api(`/api/push/devices/${encodeURIComponent(id)}/test`, { method: "POST" });
    if (r.ok) toast(t("Test message sent."));
    else toast(t("The test message failed: {error}", { error: r.error }), "warn");
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushDevices();
}

function pushEventSelect(value, onchange) {
  return h("select", { "aria-label": t("Events"), onchange: (e) => onchange(e.target.value) },
    pushEventChoices().map(([k, label]) => h("option", { value: k, selected: k === value }, label)));
}

// Events tab: notifications for the device AMPI is open on – also for a phone signed in for monitoring only
function renderPushCard() {
  const box = $("#push-card");
  if (!box) return;
  const blocker = pushBlocker();
  if (blocker) {
    box.replaceChildren(h("p", { class: "hint push-card" }, h("b", {}, t("Notifications on this device")), " – ", blocker));
    return;
  }
  const mine = myDevice();
  let events = mine ? mine.events : "important";
  box.replaceChildren(h("div", { class: "push-card" },
    h("b", {}, t("Notifications on this device")),
    h("span", { class: "muted" }, mine ? t("on") : t("AMPI's messages on this device, also while the page is closed.")),
    pushEventSelect(events, (v) => (mine ? pushChange(mine.id, { events: v }) : (events = v))),
    mine ? h("button", { class: "plain", type: "button", onclick: () => pushTest(mine.id) }, t("Send test")) : null,
    mine ? h("button", { class: "ghost", type: "button", onclick: pushOff }, t("Switch off"))
      : h("button", { class: "primary", type: "button", onclick: () => pushOn(events) }, t("Switch on"))));
}

// Settings: every device that gets notifications
async function renderPushDevices(box = $("#push-devices")) {
  if (!box) return;
  const info = PUSH.info || (await loadPush());
  if (!info) return box.replaceChildren();
  if (!info.available) return box.replaceChildren(h("p", { class: "notice" }, info.reason));
  const mine = myDevice();
  const list = info.devices || [];
  const state = (d) => d.last_error ? t("last error: {error}", { error: d.last_error })
    : d.last_ok ? t("last message {when}", { when: fmtDate(d.last_ok) }) : t("no message yet");
  box.replaceChildren(h("h4", {}, t("Devices with notifications")),
    list.length ? h("ul", { class: "push-devices" }, list.map((d) => h("li", {},
      h("input", { value: d.label, maxlength: 60, "aria-label": t("Name"), onchange: (e) => pushChange(d.id, { label: e.target.value }) }),
      pushEventSelect(d.events, (v) => pushChange(d.id, { events: v })),
      h("span", { class: "muted" }, [mine && mine.id === d.id ? t("this device") : "", state(d)].filter(Boolean).join(" · ")),
      h("button", { class: "plain", type: "button", onclick: () => pushTest(d.id) }, t("Send test")),
      h("button", { class: "ghost", type: "button", onclick: () => pushRemove(d.id) }, t("Remove")))))
      : h("p", { class: "muted" }, t("No device gets notifications yet. Switch them on in the Events tab of the device.")));
}

function phoneSettings() {
  const devices = h("div", { id: "push-devices" });
  renderPushDevices(devices);
  const approve = h("div", { id: "screen-approve" });
  return h("fieldset", {}, h("legend", {}, t("Phone and notifications")),
    h("p", { class: "hint" }, t("Open AMPI on a phone with a QR code, add it to the home screen like an app and get AMPI's notifications there – without an app store and without an account.")),
    h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: pairDialog }, t("Connect a phone …"))),
    devices,
    h("div", { class: "row" }, h("button", { class: "plain", type: "button", onclick: () => screenApproveDialog() }, t("Sign in a screen ..."))),
    approve);
}

async function pairDialog() {
  let info;
  try {
    info = await api("/api/pair");
  } catch (e) {
    return toast(e.message, "warn");
  }
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const own = location.protocol === "https:" && !local ? location.origin : "";
  const url = h("input", { type: "url", value: info.url || own, placeholder: "https://<computer>.<tailnet>.ts.net", "aria-label": t("Address for the phone") });
  const level = h("select", { "aria-label": t("Access") },
    h("option", { value: "full" }, t("full access")), info.read ? h("option", { value: "read" }, t("monitoring only")) : null);
  const result = h("div", { class: "pair-result" });
  let timer = null;
  const show = async () => {
    try {
      const r = await api("/api/pair", { method: "POST", body: { url: url.value, level: level.value } });
      clearInterval(timer);
      const qr = h("div", { class: "pair-qr", role: "img", "aria-label": t("QR code") });
      if (r.qr) qr.innerHTML = r.qr;          // an SVG AMPI made itself
      const left = h("span", { class: "muted" });
      const ends = Date.now() + r.expires_in * 1000;
      const tick = () => {
        const s = Math.max(0, Math.round((ends - Date.now()) / 1000));
        left.textContent = s ? t("valid for {time}", { time: `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` })
          : t("expired – show a new QR code");
        if (!s) clearInterval(timer);
      };
      if (r.code) {
        tick();
        timer = setInterval(tick, 1000);
      }
      fill(result,
        r.https ? null : h("p", { class: "notice" }, t("Without HTTPS the phone can open AMPI, but it cannot get notifications.")),
        r.qr ? qr : h("p", { class: "notice info" }, t("The QR code needs the Python package segno. Open this address on the phone instead:")),
        h("p", { class: "pair-link" }, h("a", { href: r.link, target: "_blank", rel: "noopener" }, r.url)),
        r.code ? h("p", { class: "pair-code" }, h("b", {}, r.code), " ", left) : null,
        h("ol", { class: "pair-steps" },
          h("li", {}, t("Point the phone's camera at the QR code and open the address.")),
          h("li", {}, t("iPhone or iPad: in Safari tap Share → “Add to Home Screen”. Android: browser menu → “Install app” or “Add to Home screen”.")),
          h("li", {}, r.code ? t("Open AMPI from the home screen. If it asks for a sign-in, type the code shown here.") : t("Open AMPI from the home screen.")),
          h("li", {}, t("In AMPI on the phone, tap Events and switch on notifications."))),
        r.code ? h("p", { class: "hint" }, t("Keep this window open until the phone is signed in: closing it ends the code.")) : null);
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const d = openPanelDialog(t("Connect a phone"),
    h("div", { class: "pair" },
      h("p", { class: "hint" }, info.sign_in
        ? t("The QR code holds AMPI's address and a code valid for 10 minutes – never your access token.")
        : t("The QR code holds AMPI's address. This AMPI asks for no sign-in, so the phone needs no code.")),
      h("label", { class: "pair-field" }, h("span", {}, t("Address for the phone")), url),
      info.source === "tailscale" ? h("p", { class: "hint" }, t("AMPI found this address in “tailscale serve”.")) : null,
      info.sign_in ? h("label", { class: "pair-field" }, h("span", {}, t("Access")), level) : null,
      h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: show }, t("Show QR code"))),
      result));
  d.addEventListener("close", () => {
    clearInterval(timer);
    api("/api/pair", { method: "DELETE" }).catch(() => {});
  }, { once: true });
  if (url.value) show();
}

// Right after the QR code signed a phone in: what comes next on this device
function pairedGuide() {
  const blocker = pushBlocker();
  const steps = isStandalone() ? []
    : isIOS() ? [t("Tap Share at the bottom of Safari."), t("Choose “Add to Home Screen”."),
      t("Open AMPI from the home screen. If it asks for a sign-in, type the code shown with the QR code.")]
      : [t("Install AMPI like an app: browser menu → “Install app” or “Add to Home screen”.")];
  openPanelDialog(t("Connected"),
    h("div", { class: "pair" },
      h("p", {}, t("This device is now connected to AMPI.")),
      steps.length ? h("ol", { class: "pair-steps" }, steps.map((s) => h("li", {}, s))) : null,
      h("div", { class: "row" },
        !isStandalone() && PUSH.installPrompt ? h("button", { class: "primary", type: "button", onclick: () => {
          PUSH.installPrompt.prompt();
          PUSH.installPrompt = null;
        } }, t("Install app")) : null,
        blocker ? null : h("button", { class: "primary", type: "button", onclick: () => {
          $("#panel-dialog").close();
          pushOn("important");
        } }, t("Switch on notifications"))),
      blocker && isStandalone() ? h("p", { class: "hint" }, blocker) : null));
}

/* ---------- Start ---------- */
(async function init() {
  applyTheme(currentTheme(), false);
  // The server writes AMPI's language into <html lang>, so the page starts in it (no flash of English texts)
  await setLanguage(document.documentElement.lang || localStorage.getItem("ampi-lang")
    || ((navigator.language || "en").toLowerCase().startsWith("de") ? "de" : "en"));
  document.addEventListener("click", unlockAudio, { once: true });
  await registerServiceWorker();
  // A notification opens /?printer=<id>#control: that printer, once the printers are known
  const query = new URLSearchParams(location.search);
  if (query.get("printer")) {
    S.openPrinter = query.get("printer");
    history.replaceState(null, "", `/${location.hash}`);
  }
  oskFromUrl();
  installOsk();
  await pairFromLink();
  signinFromLink();
  try {
    const a = await api("/api/auth");
    if (a.language && a.language !== I18N.lang) await setLanguage(a.language);
    S.signIn = !!a.required;
    if (a.required && !a.ok) showLogin();
    else {
      applyAccess(a.level);
      connect();
      openPendingSigninDialog();
    }
  } catch {
    connect();
  }
  switchTab(location.hash.slice(1));
})();
