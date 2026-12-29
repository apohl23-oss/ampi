"use strict";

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
