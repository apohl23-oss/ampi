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
