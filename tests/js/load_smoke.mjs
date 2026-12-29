// Load smoke test for the browser scripts of ampi/web/ (step 0 of the app.js split, D1/D4).
//
// Runs the scripts of ampi/web/index.html in load order (external and inline, in document
// order) as classic scripts in ONE node:vm context, so they share the global scope exactly
// like in a browser: a top-level name declared twice is a SyntaxError, a load-time call into
// a function declared in a later script is a ReferenceError (hoisting is per script).
//
// The DOM and the browser APIs are recording stubs: a property read returns a proxy, a call
// returns a proxy, `then` reads as undefined (no thenables), Symbol.toPrimitive gives ""
// (string/default) or 0 (number), Symbol.iterator yields nothing. fetch returns a promise
// that never settles. `window`, `self` and `globalThis` ARE the context's global object
// (the sandbox), so `window.fetch(...)`, `window.setTimeout(...)`, bare `fetch(...)` and
// `globalThis.addEventListener(...)` all reach the same recording functions.
//
// Recorded, in order, in "trace": addEventListener/removeEventListener (target + type),
// DOM insertions (append, appendChild, prepend, insertBefore, replaceChildren,
// insertAdjacentHTML/Element, innerHTML set; target + method + EVERY argument's
// description), setTimeout/setInterval/requestAnimationFrame registrations (delay only)
// and fetch/WebSocket/EventSource URLs.
//
// After the synchronous load, the registered zero-delay (or no-delay) setTimeout,
// queueMicrotask and requestAnimationFrame callbacks are run once each, in registration
// order (intervals and timers with a delay > 0 are not run), together with the promise
// microtask drain: their effects are recorded in the separate "deferred" list. A callback
// that throws, and a promise rejected during load/deferred work (unhandledRejection),
// is reported in "errors" and fails the run. No volatile data (no timestamps, no ids).
//
// Usage:
//   node tests/js/load_smoke.mjs                  print {"scripts": [...], "trace": [...], "deferred": [...], "errors": [...]}
//   node tests/js/load_smoke.mjs file1.js ...     same, for the given script files in the given order
//   node tests/js/load_smoke.mjs --update         rewrite tests/data/js_load_trace.json (effects only) with the default scripts
//   node tests/js/load_smoke.mjs --update=path    rewrite the golden effects trace at path (only when there are no errors)
// Exit code is 1 when a script fails to compile or run, a deferred callback throws, or a
// load-time promise rejects; the JSON (with the errors) is still printed.

import { readFileSync, writeFileSync } from "node:fs";
import { createContext, Script } from "node:vm";
import { fileURLToPath } from "node:url";
import { dirname, join, basename } from "node:path";

const HERE = dirname(fileURLToPath(import.meta.url)); // tests/js
const ROOT = join(HERE, "..", ".."); // repository root
const WEB = join(ROOT, "ampi", "web");
const GOLDEN = join(ROOT, "tests", "data", "js_load_trace.json");

const argv = process.argv.slice(2);
let updatePath = null;
const files = [];
for (const arg of argv) {
  if (arg === "--update") updatePath = GOLDEN;
  else if (arg.startsWith("--update=")) updatePath = arg.slice("--update=".length);
  else files.push(arg);
}

// Scripts to run: the given files, or index.html's scripts in load order.
function pageScripts() {
  const page = readFileSync(join(WEB, "index.html"), "utf8");
  const out = [];
  let inline = 0;
  for (const m of page.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)) {
    const src = /\bsrc\s*=\s*["']\/static\/([^"']+)["']/.exec(m[1]);
    if (src) out.push({ name: src[1], source: readFileSync(join(WEB, src[1]), "utf8") });
    else out.push({ name: `index.html#inline${++inline}`, source: m[2] });
  }
  return out;
}
const scripts = files.length
  ? files.map((f) => ({ name: basename(f), source: readFileSync(f, "utf8") }))
  : pageScripts();

// ---- recording stubs -------------------------------------------------------
const trace = [];
const deferred = [];
let current = trace; // recording target list: sync trace first, then the deferred part
const record = (entry) => current.push(entry);
const STUB = Symbol("stub");
const isStub = (v) => !!v && (typeof v === "object" || typeof v === "function") && v[STUB] !== undefined;
const descOf = (v) => (isStub(v) ? v[STUB] : typeof v === "string" ? v : v == null ? String(v) : typeof v);
const short = (v) => {
  const s = String(descOf(v) === v && typeof v === "string" ? v : descOf(v));
  return s.length > 80 ? `${s.slice(0, 77)}...(${s.length})` : s;
};
// Recorded insertion methods, every argument (F6). innerHTML= sets are recorded in the set trap below.
const RECORDED_INSERT = new Set(["append", "appendChild", "prepend", "insertBefore", "replaceChildren", "insertAdjacentHTML", "insertAdjacentElement"]);
const QUERY = new Set(["querySelector", "querySelectorAll", "getElementById", "getElementsByClassName", "getElementsByTagName", "getElementsByName"]);

function makeProxy(desc, callable = true) {
  const target = callable ? function () {} : {};
  const children = new Map();
  const handler = {
    get(t, prop) {
      if (prop === STUB) return desc;
      if (prop === "then") return undefined;
      if (prop === "toJSON") return undefined;
      if (prop === Symbol.toPrimitive) return (hint) => (hint === "number" ? 0 : "");
      if (prop === Symbol.iterator) return function* () {};
      if (prop === Symbol.toStringTag) return "Object";
      if (prop in t) return t[prop];
      if (!children.has(prop)) children.set(prop, makeProxy(`${desc}.${String(prop)}`));
      return children.get(prop);
    },
    set(t, prop, value) {
      if (prop === "innerHTML") record({ op: "insert", method: "innerHTML=", target: desc, args: [short(value)] });
      t[prop] = value;
      return true;
    },
    has(t, prop) {
      return prop in t || (typeof prop === "string" && STUB_NAMES.has(prop));
    },
    apply(t, _thisArg, args) {
      const method = desc.slice(desc.lastIndexOf(".") + 1);
      const parent = desc.slice(0, desc.lastIndexOf("."));
      if (method === "addEventListener" || method === "removeEventListener")
        record({ op: method, target: parent, type: short(args[0]) });
      else if (RECORDED_INSERT.has(method))
        record({ op: "insert", method, target: parent, args: args.map(short) });
      else if (QUERY.has(method)) {
        if (method === "getElementById") return makeProxy(`#${short(args[0])}`, false);
        return makeProxy(`${parent}.${method}(${short(args[0])})`, false);
      } else if (method === "createElement") return makeProxy(`createElement(${short(args[0])})`, false);
      else if (method === "createTextNode") return makeProxy(`createTextNode(${short(args[0])})`, false);
      else if (method === "getPropertyValue") return "";
      return makeProxy(`${desc}()`);
    },
    construct(t, args) {
      const method = desc.slice(desc.lastIndexOf(".") + 1);
      if (method === "WebSocket" || method === "EventSource") record({ op: method, url: short(args[0]) });
      return makeProxy(`${desc}(${short(args[0])})`, false);
    },
  };
  return new Proxy(target, handler);
}
const STUB_NAMES = new Set(["ResizeObserver", "IntersectionObserver", "MutationObserver", "Notification", "serviceWorker",
  "PushManager", "Audio", "Image", "WebSocket", "EventSource", "matchMedia", "customElements", "CSS", "speechSynthesis"]);

const el = (desc) => makeProxy(desc, false);
const documentP = makeProxy("document", false);
documentP.body = el("document.body");
documentP.documentElement = el("document.documentElement");
documentP.head = el("document.head");

// Deferred callbacks (F7): zero/no-delay setTimeout, queueMicrotask, requestAnimationFrame.
const deferredQueue = [];
let timerId = 0;
const isZeroDelay = (delay) => typeof delay !== "number" || delay <= 0;
const timer = (op) => (cb, delay, ...rest) => {
  record({ op, delay: typeof delay === "number" ? delay : 0 });
  if (op === "setTimeout" && isZeroDelay(delay) && typeof cb === "function") deferredQueue.push({ kind: op, cb, args: rest });
  return ++timerId;
};
const raf = (cb) => {
  record({ op: "requestAnimationFrame", delay: 0 });
  if (typeof cb === "function") deferredQueue.push({ kind: "requestAnimationFrame", cb, args: [++timerId] });
  else ++timerId;
  return timerId;
};
function recorderClass(name, recordUrl = false) {
  return class {
    constructor(...args) {
      if (recordUrl) record({ op: name, url: short(args[0]) });
      return makeProxy(`${name}(${short(args[0])})`, false);
    }
  };
}
class ObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() { return []; }
}
function ctor(name) { const f = function () {}; f.prototype = {}; Object.defineProperty(f, "name", { value: name }); return f; }
const listener = (op) => (type) => record({ op, target: "window", type: short(type) });

const sandbox = {
  document: documentP,
  navigator: makeProxy("navigator", false),
  location: makeProxy("location", false),
  localStorage: makeProxy("localStorage", false),
  sessionStorage: makeProxy("sessionStorage", false),
  history: makeProxy("history", false),
  screen: makeProxy("screen", false),
  performance: makeProxy("performance", false),
  customElements: makeProxy("customElements", false),
  CSS: makeProxy("CSS", false),
  serviceWorker: makeProxy("serviceWorker", false),
  speechSynthesis: makeProxy("speechSynthesis", false),
  addEventListener: listener("addEventListener"),
  removeEventListener: listener("removeEventListener"),
  dispatchEvent: () => false,
  matchMedia: (q) => ({ matches: false, media: String(q), onchange: null,
    addEventListener(type) { record({ op: "addEventListener", target: `matchMedia(${short(q)})`, type: short(type) }); },
    removeEventListener(type) { record({ op: "removeEventListener", target: `matchMedia(${short(q)})`, type: short(type) }); },
    addListener() {}, removeListener() {}, dispatchEvent() { return false; } }),
  fetch: (url) => { record({ op: "fetch", url: short(url) }); return new Promise(() => {}); },
  WebSocket: recorderClass("WebSocket", true),
  EventSource: recorderClass("EventSource", true),
  Notification: makeProxy("Notification"),
  Audio: recorderClass("Audio"),
  Image: recorderClass("Image"),
  ResizeObserver: ObserverStub,
  IntersectionObserver: ObserverStub,
  MutationObserver: ObserverStub,
  setTimeout: timer("setTimeout"),
  setInterval: timer("setInterval"),
  clearTimeout: () => {},
  clearInterval: () => {},
  requestAnimationFrame: raf,
  cancelAnimationFrame: () => {},
  queueMicrotask: (cb) => { if (typeof cb === "function") deferredQueue.push({ kind: "queueMicrotask", cb, args: [] }); },
  getComputedStyle: () => makeProxy("getComputedStyle()"),
  alert: () => {}, confirm: () => false, prompt: () => null,
  open: () => makeProxy("open()"),
  scrollTo: () => {}, scrollBy: () => {},
  URL, URLSearchParams, TextEncoder, TextDecoder,
  btoa: (s) => Buffer.from(String(s), "binary").toString("base64"),
  atob: (s) => Buffer.from(String(s), "base64").toString("binary"),
  structuredClone: (v) => v,
  crypto: { randomUUID: () => "00000000-0000-0000-0000-0000-000000000000", getRandomValues: (a) => a, subtle: makeProxy("crypto.subtle", false) },
  Node: ctor("Node"), Element: ctor("Element"), HTMLElement: ctor("HTMLElement"), SVGElement: ctor("SVGElement"),
  Event: ctor("Event"), CustomEvent: ctor("CustomEvent"), MouseEvent: ctor("MouseEvent"),
  KeyboardEvent: ctor("KeyboardEvent"), PointerEvent: ctor("PointerEvent"), DOMException: ctor("DOMException"),
  Blob: ctor("Blob"), File: ctor("File"),
  AbortController: class { constructor() { this.signal = makeProxy("AbortSignal", false); } abort() {} },
  JSON: {
    parse: (text) => (isStub(text) ? null : JSON.parse(text)),
    stringify: (v, r, s) => JSON.stringify(v, r, s),
  },
};
// window/self/globalThis are the context's global object itself (F7).
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;

// ---- run -------------------------------------------------------------------
const errors = [];
let phase = "load";
const errText = (e) => `${e && e.name ? e.name : "Error"}: ${e && e.message ? e.message : String(e)}`;
process.on("unhandledRejection", (reason) => {
  errors.push({ script: phase, error: `unhandledRejection: ${errText(reason)}` });
});
const ctx = createContext(sandbox, { name: "ampi-load-smoke" });
const hostSetTimeout = setTimeout;
for (const { name, source } of scripts) {
  phase = name;
  try {
    new Script(source, { filename: name }).runInContext(ctx);
  } catch (e) {
    errors.push({ script: name, error: errText(e) });
    break;
  }
}
phase = "deferred";
if (!errors.length) {
  // Effects of promise continuations and of the deferred callbacks go to "deferred".
  current = deferred;
  // Run the registered deferred callbacks once each, in registration order; callbacks
  // registered by a deferred callback are appended and run too (bounded drain).
  for (let guard = 0; guard < 10000; guard++) {
    // Let the microtask (promise) queue drain between deferred callbacks.
    await new Promise((r) => hostSetTimeout(r, 0));
    if (errors.length) break;
    const next = deferredQueue.shift();
    if (!next) {
      // One more drain: a promise continuation may still register a callback.
      await new Promise((r) => hostSetTimeout(r, 0));
      if (!deferredQueue.length || errors.length) break;
      continue;
    }
    try { next.cb(...next.args); } catch (e) { errors.push({ script: "deferred", error: errText(e) }); break; }
  }
  // Final microtask drain so a rejection from deferred/last promise work is reported.
  await new Promise((r) => hostSetTimeout(r, 0));
}

const result = { scripts: scripts.map((s) => s.name), trace, deferred, errors };
if (updatePath && !errors.length) {
  // D7: the golden file holds the effects only, not the script list.
  writeFileSync(updatePath, JSON.stringify({ trace, deferred }, null, 2) + "\n", "utf8");
}
process.stdout.write(JSON.stringify(result, null, 2) + "\n");
process.exitCode = errors.length ? 1 : 0;
