"""The terminal page (ADR 0010 section 5): ampi/extensions/terminal/web/terminal.js + terminal.css."""

import asyncio
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import plugins
from ampi.extensions.terminal import TerminalExtension
from ampi.extensions.terminal.quick import QUICK_BUTTONS
from ampi.extensions.terminal.safety import _KLASSES
from ampi.hub import Hub
from ampi.web import create_app
from tests.web_scripts import WEB_DIR

NODE = shutil.which("node")
EXT_DIR = Path(__file__).resolve().parents[1] / "ampi" / "extensions" / "terminal"
JS = EXT_DIR / "web" / "terminal.js"
CSS = EXT_DIR / "web" / "terminal.css"
FULL = {"Authorization": "Bearer full-token"}
READ = {"Authorization": "Bearer read-token"}


def test_terminal_page_declaration_and_files():
    page = TerminalExtension(ctx=None).page()
    assert page.tab_id == "terminal"
    assert page.scripts == ("terminal.js",)
    assert page.styles == ("terminal.css",)
    assert JS.is_file() and CSS.is_file()


def test_terminal_page_has_no_html_injection_for_line_text():
    js = JS.read_text(encoding="utf-8")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML"):
        assert bad not in js


def test_every_safety_klass_has_a_literal_t_entry():
    js = JS.read_text(encoding="utf-8")
    for klass in _KLASSES:
        assert re.search(rf"\b{re.escape(klass)}: t\(\"[^\"]+\"\)", js), klass


def test_every_quick_label_key_has_a_literal_t_entry():
    js = JS.read_text(encoding="utf-8")
    keys = set()
    for groups in QUICK_BUTTONS.values():
        for group in groups:
            keys.add(group.label_key)
            keys.update(b.label_key for b in group.buttons)
    for key in sorted(keys):
        assert f'"{key}": t("' in js, key


def test_terminal_script_registers_exactly_once():
    js = JS.read_text(encoding="utf-8")
    assert js.count("AMPI_EXT.register") == 1
    assert 'AMPI_EXT.register("terminal"' in js


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_terminal_js_parses():
    result = subprocess.run([NODE, "--check", str(JS)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr


def test_extension_file_serves_the_page_files(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        hub.config.data["printers"] = [{"id": "demo1", "name": "Demo", "type": "demo", "enabled": True}]
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await hub.set_plugin("extension.terminal", enabled=True)
                resp = await client.get("/ext/terminal/terminal.js", headers=FULL)
                assert resp.status == 200
                assert "never innerHTML" not in await resp.text()
                resp = await client.get("/ext/terminal/terminal.css", headers=FULL)
                assert resp.status == 200
                assert (await client.get("/ext/terminal/terminal.js", headers=READ)).status == 403
        finally:
            plugins.REGISTRY.configure({})

    asyncio.run(scenario())


HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase(); this.children = []; this.attrs = {};
    this.parentNode = null; this.className = ""; this._text = "";
    this.listeners = {}; this.value = ""; this.checked = false; this.disabled = false;
    this.hidden = false; this.scrollTop = 0; this.scrollHeight = 1000; this.clientHeight = 200;
    this.selectionStart = 0; this.selectionEnd = 0;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "hidden") this.hidden = true; }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatch(type, ev = {}) {
    ev.type = type; ev.target = ev.target || this; ev.preventDefault = ev.preventDefault || (() => {});
    (this.listeners[type] || []).forEach((f) => f(ev));
  }
  click() { this.dispatch("click", {}); if (typeof this.onclick === "function") this.onclick({}); }
  focus() { this.focused = true; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  append(...kids) {
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      const node = kid instanceof El ? kid : new El("#text");
      if (!(kid instanceof El)) node._text = String(kid);
      node.parentNode = this; this.children.push(node);
    }
  }
  appendChild(k) { this.append(k); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  removeChild(k) { this.children = this.children.filter((c) => c !== k); k.parentNode = null; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  contains(el) { let hit = false; walk(this, (e) => { if (e === el) hit = true; }); return hit; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
}
function walk(el, fn) { fn(el); el.children.forEach((c) => walk(c, fn)); }
function findAll(root, pred) { const out = []; walk(root, (e) => { if (pred(e)) out.push(e); }); return out; }
function findByClass(root, cls) { return findAll(root, (e) => (e.className || "").split(/\s+/).includes(cls)); }

const document = {
  createElement: (tag) => new El(tag),
  createTextNode: (txt) => { const e = new El("#text"); e._text = String(txt); return e; },
  body: new El("body"),
  documentElement: new El("html"),
  querySelector: () => new El("div"),
  querySelectorAll: () => [],
};
const calls = { fetch: [], api: [], confirm: [], switchTab: [], toast: [], saveBlob: [], showLogin: 0 };
let apiQueue = [];
let apiGate = null;
function apiDeferred() { let rel; apiGate = new Promise((r) => { rel = r; }); return { release: () => rel() }; }
const deferred = [];
function deferMatch(substr) { let rel; const promise = new Promise((r) => { rel = r; }); const gate = { substr, promise, release: (override) => rel(override) }; deferred.push(gate); return gate; }
let confirmAnswers = [];
let sendQueue = [];
let cidCounter = 0;
let serverEntries = [
  { seq: 1, time: 1700000000, direction: "sent", text: "M115", source: "manual", command_id: "" },
  { seq: 2, time: 1700000001, direction: "received", text: "FIRMWARE_NAME:Demo", source: "firmware-event", command_id: "" },
];
const entriesByPid = {
  p1: null, // filled from serverEntries below
  p3: [
    { seq: 1, time: 1700000002, direction: "system", text: "terminal.quarantined", text_translated: "QUARANTINE-SENTENCE", source: "system", command_id: "" },
    { seq: 2, time: 1700000003, direction: "received", text: "P3ONLY line", source: "manual", command_id: "" },
  ],
};
const descriptors = {
  p1: { available: true, printer_id: "p1", family: "marlin", emergency_parser: false, settings_backup: true, note: "", note_text: "",
    quick_buttons: [{ labelKey: "terminal.quick.group.status", buttons: [
      { labelKey: "terminal.quick.firmware_info", command: "M115", class: "read", needs_param: false },
      { labelKey: "terminal.quick.probe_offset", command: "M851 Z", class: "ram_write", needs_param: true }]}] },
  p2: { available: false, printer_id: "p2", family: "unknown", emergency_parser: null, settings_backup: false,
    note: "terminal.unavailable", note_text: "No terminal is available for this printer.", quick_buttons: [] },
  p3: { available: true, printer_id: "p3", family: "klipper", emergency_parser: true, settings_backup: false, quarantined: false, note: "", note_text: "",
    quick_buttons: [{ labelKey: "terminal.quick.group.status", buttons: [
      { labelKey: "terminal.quick.probe_state", command: "QUERY_PROBE", class: "read", needs_param: false }]}] },
};
function computeReply(url, method, bodyObj) {
  const reply = (status, body) => ({ status, body });
  const pidMatch = url.match(/\/printers\/([^/]+)\//);
  const pid = pidMatch ? decodeURIComponent(pidMatch[1]) : "";
  if (url.includes("/descriptor")) {
    return reply(200, descriptors[pid] || { available: false, printer_id: pid, note_text: "No terminal is available for this printer.", quick_buttons: [] });
  }
  if (url.includes("/classify")) {
    return reply(200, { level: "allow", klass: "read", reason_key: "safety.ok", reason: "The command is allowed.",
      normalised_lines: [], suggested_lines: [], reason_params: {}, flags: [] });
  }
  if (url.includes("/history")) return reply(200, { lines: ["M105", "M115"] }); // newest first, like the real API
  if (url.includes("/settings-backup") && method === "POST") return reply(201, { file: "marlin-settings-20270101-120000.txt" });
  if (url.includes("/commands/")) return reply(200, { state: "done", outcome: "ok", lines: [], error: "" });
  if (url.endsWith("/terminal") && method === "POST") {
    if (sendQueue.length) { const queued = sendQueue.shift(); return queued && queued.__computed ? queued : { status: queued.status, body: queued.body }; }
    cidCounter++;
    return reply(202, { status: "accepted", command_id: "c" + cidCounter, command_ids: ["c" + cidCounter], verdict: null });
  }
  if (url.includes("/terminal?") || url.includes("/terminal&")) {
    const since = Number((url.match(/since_seq=(\d+)/) || [])[1] || 0);
    const source = pid === "p3" ? entriesByPid.p3 : serverEntries;
    const entries = source.filter((e) => e.seq > since);
    return reply(200, { entries, next_seq: entries.length ? entries[entries.length - 1].seq : since, epoch: entriesEpoch[pid] || "", history: ["M105", "M115"] });
  }
  return reply(404, { error: "unknown fake route: " + url });
}
async function fakeFetch(url, opts = {}) {
  const method = opts.method || "GET";
  calls.fetch.push({ url, method, body: opts.body ? JSON.parse(opts.body) : undefined });
  const computed = computeReply(url, method, opts.body ? JSON.parse(opts.body) : undefined);
  const gateIdx = deferred.findIndex((g) => url.includes(g.substr));
  if (gateIdx >= 0) {
    const gate = deferred.splice(gateIdx, 1)[0];
    const override = await gate.promise;
    if (override) return replyOf(override.status, override.body);
  }
  return replyOf(computed.status, computed.body);
}
const replyOf = (status, body) => ({ status, ok: status >= 200 && status < 300, json: async () => body, blob: async () => ({}) });

const sandbox = {
  document, console, URLSearchParams, Promise, Date, Math, JSON, Set, Map,
  setTimeout, clearTimeout, setInterval, clearInterval,
  fetch: fakeFetch,
  navigator: { clipboard: { writeText: async () => {} } },
  localStorage: { _m: {}, getItem(k) { return this._m[k] || null; }, setItem(k, v) { this._m[k] = String(v); } },
  switchTab: (tab) => { calls.switchTab.push(tab); },
  saveBlob: (blob, name) => { calls.saveBlob.push({ name }); },
  showLogin: () => { calls.showLogin++; },
  copyText: async () => {},
  AMPI_EXT: null,
  location: { hash: "", protocol: "http:", host: "localhost" },
};
sandbox.window = sandbox; sandbox.globalThis = sandbox; sandbox.Node = El;
vm.createContext(sandbox);
// the real core helpers (h, t, fmtClock, S): the page must work with the page's own h()
vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), sandbox, { filename: "core-helpers.js" });
const SCORE = vm.runInContext("S", sandbox);
SCORE.access = "full"; SCORE.tab = "assistant";
SCORE.states = {
  p1: { id: "p1", name: "Marlin One", kind: "marlin", status: "printing", online: true, can_emergency_stop: true, can_control: true },
  p2: { id: "p2", name: "Bambu Two", kind: "bambu", status: "idle", online: true, can_emergency_stop: false, can_control: true },
  p3: { id: "p3", name: "Klipper Three", kind: "moonraker", status: "standby", online: true, can_emergency_stop: true, can_control: true },
};
sandbox.api = async (path, opts) => {
  calls.api.push({ path, opts });
  if (apiGate) { const g = apiGate; apiGate = null; await g; }
  if (apiQueue.length) { const item = apiQueue.shift(); if (item && item.reject) throw item.reject; return item.resolve; }
  return { message: "ok", blob: async () => ({}) };
};
sandbox.confirmBox = async (text, yes) => { calls.confirm.push({ text, yes }); return confirmAnswers.length ? confirmAnswers.shift() : true; };
sandbox.toast = (text, level) => { calls.toast.push({ text, level }); };
entriesByPid.p1 = serverEntries;
const entriesEpoch = { p1: "epoch-one", p3: "epoch-three" };
let registrations = [];
sandbox.AMPI_EXT = { register: (key, hooks) => registrations.push({ key, hooks }) };
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sandbox, { filename: "terminal.js" });
// One macrotask yield drains every queued microtask (the fake fetch/api chains are
// microtask-only), so bigger tick counts in the segments below cost no extra time.
const tick = async () => { await Promise.resolve(); await new Promise((r) => setTimeout(r, 0)); await Promise.resolve(); };
const sendCalls = () => calls.fetch.filter((c) => c.method === "POST" && /\/terminal$/.test(c.url.split("?")[0]));
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  assert.strictEqual(registrations.length, 1, "registers exactly once per load");
  assert.strictEqual(registrations[0].key, "terminal");
  const hooks = registrations[0].hooks;
  const section = new El("section");
  hooks.show(section);
  await tick(20);
  const input = findByClass(section, "term-input")[0];
  const log = findByClass(section, "term-log")[0];
  const picker = findByClass(section, "term-picker")[0];
  assert(input && log && picker, "page built");
  assert(picker.children.length === 3, "picker lists both printers");
  assert((picker.children[1].attrs.disabled !== undefined), "printer without terminal is disabled");
  const stopBtn = findByClass(section, "term-stop")[0];
  assert(stopBtn, "emergency stop button exists");
  assert(log.textContent.includes("M115") && log.textContent.includes("FIRMWARE_NAME"), "backfill fills the log");

  // live entries, duplicates dropped
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [
    { seq: 2, time: 1, direction: "received", text: "FIRMWARE_NAME:Demo", source: "firmware-event", command_id: "" },
    { seq: 3, time: 1, direction: "received", text: "ok", source: "manual", command_id: "" }], outcomes: {} });
  await tick();
  assert.strictEqual(log.textContent.split("FIRMWARE_NAME").length - 1, 1, "duplicate seq not rendered twice");

  // a gap triggers a fetch with since_seq
  serverEntries.push(
    { seq: 4, time: 1, direction: "received", text: "echo:gap-a", source: "manual", command_id: "" },
    { seq: 5, time: 1, direction: "received", text: "echo:gap-b", source: "manual", command_id: "" });
  const fetchBefore = calls.fetch.length;
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [
    { seq: 5, time: 1, direction: "received", text: "echo:gap-b", source: "manual", command_id: "" }], outcomes: {} });
  await tick(20);
  assert(calls.fetch.slice(fetchBefore).some((c) => c.url.includes("since_seq=3")), "gap fetches since_seq=3");
  assert.strictEqual(log.textContent.split("echo:gap-b").length - 1, 1, "gap fill without duplicates");

  // Enter sends, Shift+Enter does not
  input.value = "M105";
  input.selectionStart = input.selectionEnd = 4;
  input.dispatch("keydown", { key: "Enter", shiftKey: false });
  await tick(20);
  assert.strictEqual(sendCalls().length, 1);
  assert.strictEqual(sendCalls()[0].body.line, "M105");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { c1: "ok" } });
  await tick();
  input.value = "M105\nM114";
  input.dispatch("keydown", { key: "Enter", shiftKey: true });
  await tick();
  assert.strictEqual(sendCalls().length, 1, "Shift+Enter adds a line instead of sending");

  // needs_confirm -> confirmBox -> resend with confirm true
  sendQueue.push({ status: 409, body: { status: "needs_confirm", verdict: { level: "confirm", klass: "persistent_write", reason_key: "x", reason: "Really store?" } } });
  confirmAnswers.push(true);
  input.value = "M500";
  input.dispatch("keydown", { key: "Enter", shiftKey: false });
  await tick(30);
  assert.strictEqual(sendCalls().length, 3, "confirmed resend happened");
  assert.strictEqual(sendCalls()[1].body.confirm, false);
  assert.strictEqual(sendCalls()[2].body.confirm, true);
  assert(calls.confirm.some((c) => c.text.includes("Really store?")), "confirmBox shows the reason");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { c2: "ok" } });
  await tick();

  // refused keeps the text; the suggested replacement is offered, never sent by itself
  sendQueue.push({ status: 403, body: { status: "refused", verdict: { level: "refuse", klass: "read", reason_key: "safety.capital_n_1x",
    reason: "Capital N.", suggested_lines: ["M118 hello"] } } });
  input.value = "M118 HelloN";
  input.dispatch("keydown", { key: "Enter", shiftKey: false });
  await tick(20);
  assert.strictEqual(input.value, "M118 HelloN", "refused text stays in the input");
  const suggest = findByClass(section, "term-suggest")[0];
  assert(suggest && !suggest.hidden, "suggestion button offered");
  const sendsBefore = sendCalls().length;
  suggest.click();
  await tick();
  assert.strictEqual(input.value, "M118 hello");
  assert.strictEqual(sendCalls().length, sendsBefore, "suggestion is not sent by itself");

  // quick button with a parameter only fills the input
  const quickBtns = findByClass(section, "term-quick-btn");
  assert(quickBtns.length >= 2);
  quickBtns[1].click();
  await tick();
  assert.strictEqual(input.value, "M851 Z", "needs_param quick button fills only");

  // card: wrong payloads are null, a valid card inserts without sending
  assert.strictEqual(hooks.card(null), null);
  assert.strictEqual(hooks.card({ printer_id: "p1", printer_name: "X", line: 5, explanation: "e" }), null);
  assert.strictEqual(hooks.card({ printer_id: "p1", printer_name: "X", line: "M105\nM104", explanation: "e" }), null);
  assert.strictEqual(hooks.card({ printer_id: "p1", printer_name: "X", line: "M105", explanation: { nested: 1 } }), null);
  assert.strictEqual(hooks.card({ printer_id: "p1", printer_name: "X", line: "   ", explanation: "e" }), null);
  assert.strictEqual(hooks.card({ printer_id: "p1", printer_name: "X", line: "M105", explanation: "e", extra: { nested: true } }), null);
  const sendsBeforeCard = sendCalls().length;
  const cardEl = hooks.card({ printer_id: "p1", printer_name: "Marlin One", line: "M105", explanation: "Read the temperatures." });
  assert(cardEl && cardEl.textContent.includes("M105"), "valid card builds");
  const insertBtn = findAll(cardEl, (e) => e.tagName === "BUTTON" && e.textContent.includes("Insert"))[0];
  insertBtn.click();
  await tick(20);
  assert.strictEqual(sendCalls().length, sendsBeforeCard, "card insert never sends");
  assert.strictEqual(input.value, "M105", "card line is in the input");

  // a bare WS outcome word is shown translated, never raw
  input.dispatch("keydown", { key: "Enter", shiftKey: false });
  await tick(20);
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { ["c" + cidCounter]: "timeout" } });
  await tick();
  const statusEl = findByClass(section, "term-status")[0];
  assert(statusEl && statusEl.textContent.includes("failed"), "bare outcome word is not shown raw: " + (statusEl && statusEl.textContent));

  // typed M112: feedback branches on the real outcome, never just on the command text
  const statusNow = () => findByClass(section, "term-status")[0];
  const sendOne = async (text) => {
    input.value = text;
    input.dispatch("keydown", { key: "Enter", shiftKey: false });
    await tick(20);
    return "c" + cidCounter;
  };
  let cid = await sendOne("M112");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { [cid]: "busy" } });
  await tick();
  assert(statusNow().textContent.includes("could not be sent"), "busy M112 was NOT sent: " + statusNow().textContent);
  assert(!statusNow().textContent.includes("sent (M112)"), "busy M112 must not claim a write");
  cid = await sendOne("M112");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { [cid]: "not_confirmed" } });
  await tick();
  assert(statusNow().textContent.includes("halt unconfirmed"), "not_confirmed M112 shows the unconfirmed halt");
  descriptors.p1.emergency_parser = true;
  cid = await sendOne("M112");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { [cid]: "not_confirmed" } });
  await tick();
  assert(statusNow().textContent.includes("halt unconfirmed"), "parser-capable not_confirmed still unconfirmed");
  descriptors.p1.emergency_parser = false;
  // the busy gate exempts emergency spellings per line, not only the exact one-line blob
  const busyCid = await sendOne("M105");
  const sendsBeforeGate = sendCalls().length;
  const escCid = await sendOne("EMERGENCY_STOP");
  assert.strictEqual(sendCalls().length, sendsBeforeGate + 1, "EMERGENCY_STOP passes the busy gate");
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [], outcomes: { [busyCid]: "ok", [escCid]: "ok" } });
  await tick();

  // emergency button: the action's own message drives the feedback, both ways
  const stopBtnNow = () => findByClass(section, "term-stop")[0];
  apiQueue.push({ resolve: { message: "Marlin One: emergency stop (M112) was written; the halt is unconfirmed." } });
  confirmAnswers.push(true);
  stopBtnNow().click();
  await tick(20);
  assert(calls.api.some((c) => c.path.includes("/printers/p1/action") && c.opts.body.action === "emergency_stop"), "stop posts the per-printer action");
  assert(calls.toast[calls.toast.length - 1].text.includes("was written"), "success toast comes from the action message");
  apiQueue.push({ resolve: { message: "Marlin One: the emergency stop failed: no reply. Cut the power at the power switch now." } });
  confirmAnswers.push(true);
  stopBtnNow().click();
  await tick(20);
  const failToast = calls.toast[calls.toast.length - 1];
  assert(failToast.text.includes("failed"), "HTTP-200 failure message is reported as failure");
  assert(!failToast.text.includes("sent (M112)"), "a failed stop must never toast sent");
  assert(statusNow().textContent.includes("failed"), "status line shows the failure too");
  // a late stop answer after a printer switch is labelled, never shown as the new printer's state
  const apiGateCtl = apiDeferred();
  confirmAnswers.push(true);
  stopBtnNow().click();
  await tick(5);
  picker.value = "p3"; picker.dispatch("change", {});
  await tick(20);
  apiQueue.push({ resolve: { message: "Marlin One: emergency stop (M112) was written; the halt is unconfirmed." } });
  apiGateCtl.release();
  await tick(20);
  assert(calls.toast[calls.toast.length - 1].text.startsWith("Marlin One:"), "late stop answer is labelled with its printer");
  assert(!statusNow().textContent.includes("was written"), "late stop answer does not become p3 status");
  picker.value = "p1"; picker.dispatch("change", {});
  await tick(20);

  // settings backup: save, then download through the raw api helper (no token in any URL)
  const settingsBtn = findByClass(section, "term-settings-btn")[0];
  assert(settingsBtn && !settingsBtn.hidden, "settings button visible for Marlin");
  settingsBtn.click();
  await tick(20);
  assert(calls.fetch.some((c) => c.method === "POST" && c.url.includes("/settings-backup")), "settings backup POSTed");
  const downloadBtn = findByClass(section, "term-download-btn")[0];
  assert(downloadBtn && !downloadBtn.hidden, "download button offered after save");
  downloadBtn.click();
  await tick(20);
  assert(calls.api.some((c) => c.path.includes("marlin-settings-") && c.opts && c.opts.raw === true), "download goes through api raw");
  assert(calls.saveBlob.length === 1 && calls.saveBlob[0].name.startsWith("marlin-settings-"), "download saved as a file");

  // card insertion with two capable printers: picker and send target agree; unknown/terminal-less refused
  const cardP3 = hooks.card({ printer_id: "p3", printer_name: "Klipper Three", line: "QUERY_PROBE", explanation: "Probe state." });
  const insertP3 = findAll(cardP3, (e) => e.tagName === "BUTTON" && e.textContent.includes("Insert"))[0];
  const sendsBeforeCards = sendCalls().length;
  insertP3.click();
  await tick(25);
  assert.strictEqual(picker.value, "p3", "picker shows the card printer");
  assert.strictEqual(input.value, "QUERY_PROBE", "card line inserted");
  assert(calls.fetch.some((c) => c.method === "POST" && c.url.includes("/p3/") && c.url.includes("/classify")), "classify runs for the card printer");
  assert.strictEqual(sendCalls().length, sendsBeforeCards, "card insert never sends");
  const chipP3 = findByClass(section, "term-chip")[0];
  assert(chipP3 && !chipP3.textContent.includes("Quarantine"), "historical quarantine entry is not current state");
  const cardUnknown = hooks.card({ printer_id: "nope", printer_name: "Ghost", line: "M105", explanation: "e" });
  findAll(cardUnknown, (e) => e.tagName === "BUTTON" && e.textContent.includes("Insert"))[0].click();
  await tick(20);
  assert.strictEqual(picker.value, "p3", "unknown card printer does not switch");
  assert.strictEqual(input.value, "QUERY_PROBE", "unknown card does not insert");
  const cardP2 = hooks.card({ printer_id: "p2", printer_name: "Bambu Two", line: "M105", explanation: "e" });
  findAll(cardP2, (e) => e.tagName === "BUTTON" && e.textContent.includes("Insert"))[0].click();
  await tick(20);
  assert.strictEqual(picker.value, "p3", "terminal-less card printer does not switch");
  picker.value = "p1"; picker.dispatch("change", {});
  await tick(25);
  assert.strictEqual(input.value, "", "printer switch clears the draft");

  // switch while the previous printer's backfill is still in flight: its late rows and
  // quick buttons must never land on the new printer
  const raceGate = deferMatch("/printers/p1/terminal?");
  picker.value = "p3"; picker.dispatch("change", {});
  await tick(25);
  assert(log.textContent.includes("P3ONLY"), "p3 backfill landed");
  raceGate.release();
  await tick(25);
  assert(!log.textContent.includes("FIRMWARE_NAME"), "late p1 backfill dropped after switch");
  const p3Quick = findByClass(section, "term-quick-btn");
  assert(p3Quick.length && p3Quick[0].textContent.includes("Probe state"), "quick buttons belong to p3");
  const sendsBeforeRace = sendCalls().length;
  p3Quick[0].click();
  await tick(20);
  assert(sendCalls().length === sendsBeforeRace + 1 && sendCalls()[sendCalls().length - 1].url.includes("/p3/"), "p3 quick button sends to p3");
  hooks.message({ kind: "terminal", printer_id: "p3", entries: [], outcomes: { ["c" + cidCounter]: "ok" } });
  await tick();

  // live entries arriving while the backfill is in flight merge in seq order and the
  // finished load does not steal the scroll position of a user who scrolled up
  const overlapGate = deferMatch("/printers/p1/terminal?");
  picker.value = "p1"; picker.dispatch("change", {});
  await tick(5);
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [
    { seq: 6, time: 1, direction: "received", text: "LIVE99", source: "manual", command_id: "" }], outcomes: {} });
  log.scrollTop = 0;
  log.dispatch("scroll", {});
  overlapGate.release();
  await tick(30);
  const idxBackfill = log.textContent.indexOf("FIRMWARE_NAME");
  const idxLive = log.textContent.indexOf("LIVE99");
  assert(idxBackfill >= 0 && idxLive > idxBackfill, "live entry merged after backfill, in order");
  assert.strictEqual(log.scrollTop, 0, "finished load did not steal the scroll position");

  // a classify answer that lands after the input was cleared must not repaint the badge
  const classifyGate = deferMatch("/classify");
  input.value = "M500";
  input.dispatch("input", {});
  await wait(350); // debounce fires, classify in flight
  input.dispatch("keydown", { key: "Escape" });
  classifyGate.release();
  await tick(20);
  const badgeEl = findByClass(section, "term-badge")[0];
  assert(badgeEl && badgeEl.hidden === true && badgeEl.textContent === "", "cleared badge stays cleared");
  assert.strictEqual(findByClass(section, "term-reason")[0].textContent, "", "cleared reason stays cleared");

  // history walks newest-first API order and clamps at the oldest entry
  input.value = "M1";
  input.selectionStart = input.selectionEnd = 2;
  const arrow = (key) => input.dispatch("keydown", { key });
  arrow("ArrowUp");
  assert.strictEqual(input.value, "M105", "first ArrowUp recalls the newest line");
  arrow("ArrowUp");
  assert.strictEqual(input.value, "M115", "second ArrowUp walks older");
  arrow("ArrowUp");
  assert.strictEqual(input.value, "M115", "ArrowUp clamps at the oldest entry");
  arrow("ArrowDown");
  assert.strictEqual(input.value, "M105", "ArrowDown walks newer again");
  arrow("ArrowDown");
  assert.strictEqual(input.value, "M1", "ArrowDown past the newest restores the draft");

  // a live system entry shows its translated text, not the raw reason key
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [
    { seq: 7, time: 1, direction: "system", text: "terminal.quarantined", text_translated: "QUARANTINE-SENTENCE", source: "system", command_id: "" }], outcomes: {} });
  await tick();
  assert(log.textContent.includes("QUARANTINE-SENTENCE"), "live system entry shows translated text");
  assert(!log.textContent.includes("terminal.quarantined"), "live system entry does not show the raw key");

  // server restart: the new log has a new epoch and its seqs start at 1 again —
  // the page must show the new lines instead of dropping them as duplicates
  entriesEpoch.p1 = "epoch-two";
  serverEntries.length = 0;
  serverEntries.push(
    { seq: 1, time: 2, direction: "system", text: "terminal.not_recorded", text_translated: "NOT-RECORDED-NEW", source: "system", command_id: "" },
    { seq: 2, time: 2, direction: "sent", text: "M105-NEW", source: "manual", command_id: "new1" },
    { seq: 3, time: 2, direction: "received", text: "ok NEW", source: "manual", command_id: "new1" });
  hooks.message({ kind: "terminal", printer_id: "p1", epoch: "epoch-two", entries: [
    { seq: 2, time: 2, direction: "sent", text: "M105-NEW", source: "manual", command_id: "new1" },
    { seq: 3, time: 2, direction: "received", text: "ok NEW", source: "manual", command_id: "new1" }], outcomes: {} });
  await tick();
  assert(log.textContent.includes("M105-NEW"), "post-restart sent line shown");
  assert(log.textContent.includes("ok NEW"), "post-restart reply shown");
  assert(log.textContent.includes("NOT-RECORDED-NEW"), "post-restart backfill shown");
  assert(log.textContent.includes("AMPI was restarted"), "restart note shown");
  assert(!log.textContent.includes("LIVE99") && !log.textContent.includes("QUARANTINE-SENTENCE"), "old log cleared on epoch switch");

  // ... and in a stopped/offline printer state (present, disabled, chip says Stopped)
  const savedState = { ...SCORE.states.p1 };
  Object.assign(SCORE.states.p1, { status: "stopped", online: false, can_emergency_stop: false });
  hooks.show(section);
  await tick(20);
  const stopStopped = findByClass(section, "term-stop")[0];
  const chip = findByClass(section, "term-chip")[0];
  assert(stopStopped && stopStopped.disabled === true, "stop button exists (disabled) in the stopped state: found=" + !!stopStopped + " disabled=" + (stopStopped && stopStopped.disabled) + " section=" + section.textContent.slice(0, 200));
  assert(chip && chip.textContent.includes("Stopped"), "chip shows Stopped: " + (chip && chip.textContent));
  Object.assign(SCORE.states.p1, savedState);
  hooks.show(section);
  await tick(20);

  // the stop button exists for a printer without emergency stop too (disabled there)
  picker.value = "p2";
  picker.dispatch("change", {});
  await tick(20);
  const stop2 = findByClass(section, "term-stop")[0];
  assert(stop2, "stop button still exists in another printer state");
  assert.strictEqual(stop2.disabled, true, "and is disabled where the rules refuse it");

  // dispose stops timers: a scheduled classify must not fire afterwards
  picker.value = "p1"; picker.dispatch("change", {}); await tick(20);
  const disposeGate = deferMatch("/classify");
  input.value = "M500";
  input.dispatch("input", {});
  await wait(350); // classify in flight
  const fetchCount = calls.fetch.length;
  hooks.dispose();
  disposeGate.release({ status: 401, body: { error: "unauthorized" } });
  await tick(20);
  assert.strictEqual(calls.showLogin, 0, "no showLogin after dispose");
  await wait(80); // dispose cleared the timer; nothing may fire any more
  assert.strictEqual(calls.fetch.length, fetchCount, "no fetch after dispose");
  const logText = log.textContent;
  hooks.message({ kind: "terminal", printer_id: "p1", entries: [{ seq: 99, time: 1, direction: "received", text: "late", source: "manual" }], outcomes: {} });
  await tick();
  assert.strictEqual(log.textContent, logText, "no DOM touch after dispose");
  console.log("HARNESS-OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_terminal_page_behaviour(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run([NODE, str(harness), str(JS), str(WEB_DIR / "core-helpers.js")], capture_output=True, encoding="utf-8", timeout=120)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "HARNESS-OK" in result.stdout


def test_web_dir_is_not_a_package():
    assert not (EXT_DIR / "web" / "__init__.py").exists()
    assert WEB_DIR  # the static folder stays package-free (pinned by construction)


def test_live_system_entries_carry_translated_text():
    from ampi.extensions.terminal.service import _translated_entry

    entry = {"seq": 3, "direction": "system", "text": "terminal.quarantined", "source": "system"}
    out = _translated_entry(entry)
    assert out["reason_key"] == "terminal.quarantined"
    assert out["text_translated"] and out["text_translated"] != "terminal.quarantined"
    assert "text_translated" not in entry  # the stored entry is not mutated
    plain = {"seq": 4, "direction": "received", "text": "ok", "source": "manual"}
    assert _translated_entry(plain) == plain
    assert _translated_entry({"direction": "system", "text": "some free text"}) == {
        "direction": "system", "text": "some free text"}


def test_seen_seq_is_pruned_with_the_log_cap():
    js = JS.read_text(encoding="utf-8")
    assert "seenSeq.delete" in js


def test_log_epoch_is_unique_per_instance():
    from ampi.extensions.terminal.log import TerminalLog

    one, two = TerminalLog(), TerminalLog()
    assert one.epoch and len(one.epoch) == 16
    assert one.epoch != two.epoch


def test_entries_route_and_live_batch_carry_the_log_epoch(tmp_path):
    from tests.test_terminal_api import BASE, FULL, _activate, _hub

    async def scenario():
        hub, driver = _hub(tmp_path)
        messages = []

        async def capture(message):
            messages.append(message)

        hub.broadcast = capture
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                service = hub.extensions.get("terminal").instance.service
                resp = await client.get(BASE + "?since_seq=0", headers=FULL)
                assert resp.status == 200
                epoch_before = (await resp.json())["epoch"]
                assert epoch_before and epoch_before == service._logs["p1"].epoch
                resp = await client.post(BASE, headers=FULL, json={"line": "M105"})
                assert resp.status == 202
                cid = (await resp.json())["command_id"]
                for _ in range(200):
                    done = await (await client.get(f"{BASE}/commands/{cid}", headers=FULL)).json()
                    if done["state"] == "done":
                        break
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.35)  # one 100 ms flush
                batches = [m["data"] for m in messages if m.get("type") == "ext" and m.get("key") == "terminal"]
                assert batches and all(b["epoch"] == epoch_before for b in batches)
                # extension restart: a fresh service builds fresh logs with a fresh epoch
                await hub.set_plugin("extension.terminal", enabled=False)
                await hub.set_plugin("extension.terminal", enabled=True)
                await _activate(hub, driver)  # register the fake driver with the fresh service
                resp = await client.get(BASE + "?since_seq=0", headers=FULL)
                body = await resp.json()
                assert body["epoch"] and body["epoch"] != epoch_before
                assert body["entries"] and body["entries"][0]["seq"] == 1
        finally:
            plugins.REGISTRY.configure({})

    asyncio.run(scenario())
