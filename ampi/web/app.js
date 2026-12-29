"use strict";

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
