"""The extension host of the page (ADR 0011, section "The page"): ampi/web/extensions.js and its wiring."""

import shutil
import subprocess
import pytest

from tests.web_scripts import WEB_DIR

WEB = WEB_DIR
NODE = shutil.which("node")
EXT_JS = WEB / "extensions.js"


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


def test_extensions_script_is_tagged_after_connection_auth_and_before_boot():
    page = _read("index.html")
    tags = ['src="/static/connection-auth.js"', 'src="/static/extensions.js"', 'src="/static/boot.js"']
    positions = [page.index(tag) for tag in tags]
    assert positions == sorted(positions), "extensions.js must load after connection-auth.js and before boot.js"


def test_connection_auth_wiring_hooks_are_present():
    js = _read("connection-auth.js")
    assert 'case "extensions":' in js and "extensionsMessage(m.extensions)" in js
    assert 'case "ext":' in js and "extMessage(m.key, m.data)" in js
    assert "extByTab(tab)" in js, "TABS/switchTab must accept ext-<key> tabs of active extensions"
    assert "extShow(S.tab)" in js, "switchTab must call the extension's show(section)"
    assert "extensionsMessage(m.extensions || [])" in js, "hello must hand its extension list to extensions.js"


def test_chat_assistant_hands_cards_to_extensions():
    js = _read("chat-assistant.js")
    assert "(m.cards || []).map(extCard)" in js


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_extensions_js_parses():
    result = subprocess.run([NODE, "--check", str(EXT_JS)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr


HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class El {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = {}; this.parent = null;
    this.className = ""; this.dataset = {}; this._text = "";
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener() {}
  append(...kids) {
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      const node = kid instanceof El ? kid : new El("#text");
      if (!(kid instanceof El)) node._text = String(kid);
      node.parent = this; this.children.push(node);
    }
  }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
}
function walk(el, fn) { fn(el); el.children.forEach((c) => walk(c, fn)); }
const head = new El("head"), main = new El("main"), tabs = new El("nav");
main.append(tabs);
const byId = (root, id) => { let hit = null; walk(root, (e) => { if (e.attrs.id === id) hit = e; }); return hit; };
const document = {
  head, createElement: (t) => new El(t), createElementNS: (ns, t) => new El(t),
  createTextNode: (t) => { const e = new El("#text"); e._text = String(t); return e; },
  querySelector: (sel) => sel === "#tabs" ? tabs : sel === "main" ? main : new El("div"),
  querySelectorAll: () => [],
};
const S = { tab: "overview" };
let switchedBack = 0, lastSwitch = null;
const sandbox = { document, Node: El, S, console, setTimeout, clearTimeout,
  location: { hash: "#ext-hashy", protocol: "http:", host: "localhost" },
  localStorage: { getItem: () => null, setItem: () => {} },
  switchTab: (t) => { switchedBack++; lastSwitch = t; } };
sandbox.window = sandbox; sandbox.globalThis = sandbox;
vm.createContext(sandbox);
const web = process.argv[2];
for (const f of ["core-helpers.js", "extensions.js"])
  vm.runInContext(fs.readFileSync(web + "/" + f, "utf8"), sandbox, { filename: f });
const AMPI_EXT = vm.runInContext("AMPI_EXT", sandbox);   // a top-level const is not a sandbox property

const ext = (key, scripts) => ({ key, tab: { id: "ext-" + key, label: key, icon: "M4 4h7v7H4z" },
  styles: ["/ext/" + key + "/x.css"], scripts });
const tick = async () => { await Promise.resolve(); await Promise.resolve(); };
const scriptsInHead = () => { const out = []; walk(head, (e) => { if (e.tagName === "script") out.push(e); });
  return out; };

(async () => {
  const calls = [];
  AMPI_EXT.extensionsMessage([ext("demo", ["/ext/demo/a.js", "/ext/demo/b.js"])]);
  const section = byId(main, "tab-ext-demo");
  assert(section, "section added");
  let foundButton = null;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-demo") foundButton = e; });
  assert(foundButton, "tab button added like the fixed ones");
  assert.strictEqual(foundButton.textContent.includes("demo"), true);
  let scripts = scriptsInHead();
  assert.strictEqual(scripts.length, 1, "second script only after the first loaded");
  assert.strictEqual(scripts[0].async, false);
  // the first script registers (once) before it signals load, like a real extension script;
  // the tab is already open here, so register must call show() right away
  vm.runInContext("S.tab = 'ext-demo'", sandbox);
  AMPI_EXT.register("demo", {
    show: (sec) => calls.push(["show", sec === section]),
    message: (d) => calls.push(["message", d]),
    card: (c) => { const e = document.createElement("div"); e._text = "card:" + c.v; return e; },
    dispose: () => calls.push(["dispose"]),
  });
  scripts[0].onload(); await tick();
  scripts = scriptsInHead();
  assert.strictEqual(scripts.length, 2, "next script loaded after the previous one");
  scripts[1].onload(); await tick();
  assert.strictEqual(AMPI_EXT.isActive("demo"), true);
  sandbox.extShow("ext-demo");
  sandbox.extMessage("demo", { hello: 1 });
  sandbox.extMessage("gone", { hello: 2 });
  const card = sandbox.extCard({ key: "demo", card: { v: 1 } });
  assert(card && card.textContent === "card:1", "card renderer gets the Python {key, card} payload unwrapped");
  assert.strictEqual(sandbox.extCard({ key: "gone" }), null, "card of an inactive extension ignored");
  assert.deepStrictEqual(calls, [["show", true], ["show", true], ["message", { hello: 1 }]],
    "show on register (tab already open) and on switchTab");

  // load failure: section says so, stays inactive, the next message tries again
  AMPI_EXT.extensionsMessage([ext("demo", []), ext("bad", ["/ext/bad/x.js"])]);
  await tick();
  scripts = scriptsInHead().filter((s) => s.src.includes("bad"));
  assert.strictEqual(scripts.length, 1);
  scripts[0].onerror();
  await tick();
  const badSection = byId(main, "tab-ext-bad");
  assert(badSection.textContent.includes("Extension failed to load"),
    "section says the load failed: " + badSection.textContent);
  let badButton = true;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-bad") badButton = false; });
  assert(badButton, "failed extension has no tab button: switchTab only accepts active ones");
  assert.strictEqual(AMPI_EXT.isActive("bad"), false);
  AMPI_EXT.register("bad", { message: () => calls.push(["bad-message"]) });
  sandbox.extMessage("bad", {});
  assert(!calls.some((c) => c[0] === "bad-message"), "register/message for an inactive key do nothing");
  const before = scriptsInHead().filter((s) => s.src.includes("bad")).length;
  AMPI_EXT.extensionsMessage([ext("demo", []), ext("bad", ["/ext/bad/x.js"])]);
  await tick();
  assert(scriptsInHead().filter((s) => s.src.includes("bad")).length > before, "next message retries the load");
  scriptsInHead().filter((s) => s.src.includes("bad")).pop().onload();
  await tick();
  assert.strictEqual(AMPI_EXT.isActive("bad"), true, "retry can succeed");
  let badButtonBack = false;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-bad") badButtonBack = true; });
  assert(badButtonBack, "tab button is back after a successful retry");

  // removal: inactive first, dispose(), button and section gone, back to the overview when open
  vm.runInContext("S.tab = 'ext-demo'", sandbox);   // S is core-helpers' own lexical state
  const switchedBefore = switchedBack;
  AMPI_EXT.extensionsMessage([ext("bad", [])]);
  assert.strictEqual(AMPI_EXT.isActive("demo"), false);
  assert(!byId(main, "tab-ext-demo"), "section removed");
  let buttonGone = true;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-demo") buttonGone = false; });
  assert(buttonGone, "button removed");
  assert(switchedBack > switchedBefore && lastSwitch === "overview", "overview when the removed tab was open");
  assert(calls.some((c) => c[0] === "dispose"), "dispose() called");
  sandbox.extMessage("demo", {});
  assert.strictEqual(calls.filter((c) => c[0] === "message").length, 1, "nothing reaches a removed extension");

  // a key that collides with Object.prototype must not resolve to anything inherited
  assert.strictEqual(AMPI_EXT.isActive("constructor"), false, "no phantom entry for Object.prototype keys");
  AMPI_EXT.register("constructor", { message: () => calls.push(["ctor"]) });
  sandbox.extMessage("constructor", {});
  assert(!calls.some((c) => c[0] === "ctor"), "register for an absent prototype-colliding key does nothing");
  AMPI_EXT.extensionsMessage([ext("constructor", [])]);
  assert.strictEqual(AMPI_EXT.isActive("constructor"), true, "a real 'constructor' extension can be added");
  AMPI_EXT.extensionsMessage([]);

  // a changed extension under the same key: old instance disposed, new scripts loaded
  AMPI_EXT.extensionsMessage([ext("chg", ["/ext/chg/a.js"])]);
  await tick();
  let chgDisposed = 0;
  AMPI_EXT.register("chg", { dispose: () => { chgDisposed++; } });
  scriptsInHead().filter((sc) => sc.src.includes("chg")).pop().onload();
  await tick();
  const oldChgSection = byId(main, "tab-ext-chg");
  AMPI_EXT.extensionsMessage([ext("chg", ["/ext/chg/b.js"])]);
  await tick();
  assert.strictEqual(chgDisposed, 1, "changed extension: dispose() of the old page instance ran");
  assert(byId(main, "tab-ext-chg") !== oldChgSection, "changed extension gets a fresh section");
  const chgScripts = scriptsInHead().filter((sc) => sc.src.includes("chg") && sc.src.includes("b.js"));
  assert.strictEqual(chgScripts.length, 1, "changed extension loads its new script");
  chgScripts[0].onload(); await tick();
  AMPI_EXT.extensionsMessage([]);

  // a stylesheet that fails makes the extension inactive, like a failing script
  AMPI_EXT.extensionsMessage([ext("cssbad", ["/ext/cssbad/x.js"])]);
  await tick();
  const cssLinks = [];
  walk(head, (e) => { if (e.tagName === "link" && (e.attrs.href || "").includes("cssbad")) cssLinks.push(e); });
  assert.strictEqual(cssLinks.length, 1, "stylesheet element created");
  cssLinks[0].onerror();
  await tick();
  assert.strictEqual(AMPI_EXT.isActive("cssbad"), false, "stylesheet failure deactivates the extension");
  assert(byId(main, "tab-ext-cssbad").textContent.includes("Extension failed to load"),
    "section names the failed file");
  AMPI_EXT.extensionsMessage([]);


  // start hash (N4): consumed only when the extension registers successfully --
  // a failed first load and its retry must not consume it, the successful retry must open the tab
  vm.runInContext("S.tab = 'overview'", sandbox);
  const beforeHashSwitch = lastSwitch;
  AMPI_EXT.extensionsMessage([ext("hashy", ["/ext/hashy/x.js"])]);
  await tick();
  assert.strictEqual(lastSwitch, beforeHashSwitch, "start hash not consumed before the scripts load");
  scriptsInHead().filter((sc) => sc.src.includes("hashy")).pop().onerror();
  await tick();
  assert.strictEqual(AMPI_EXT.isActive("hashy"), false, "hashy failed its first load");
  AMPI_EXT.extensionsMessage([ext("hashy", ["/ext/hashy/x.js"])]);   // the retry
  await tick();
  assert.strictEqual(lastSwitch, beforeHashSwitch, "the retry alone does not consume the start hash");
  const hashyScript = scriptsInHead().filter((sc) => sc.src.includes("hashy")).pop();
  AMPI_EXT.register("hashy", { show: () => {} });                    // script body, before its load event
  hashyScript.onload(); await tick();
  assert.strictEqual(lastSwitch, "ext-hashy", "successful retry + register opens the hashed tab");
  AMPI_EXT.extensionsMessage([]);

  console.log("HARNESS-OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_extensions_add_failure_register_and_remove_paths(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run([NODE, str(harness), str(WEB)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "HARNESS-OK" in result.stdout


HELLO_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class El {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = {}; this.parent = null;
    this.className = ""; this.dataset = {}; this._text = ""; this.style = { setProperty: () => {} };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener() {}
  append(...kids) {
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      const node = kid instanceof El ? kid : new El("#text");
      if (!(kid instanceof El)) node._text = String(kid);
      node.parent = this; this.children.push(node);
    }
  }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
}
function walk(el, fn) { fn(el); el.children.forEach((c) => walk(c, fn)); }
const head = new El("head"), main = new El("main"), tabs = new El("nav");
main.append(tabs);
const document = {
  head, documentElement: new El("html"),
  createElement: (t) => new El(t), createElementNS: (ns, t) => new El(t),
  createTextNode: (t) => { const e = new El("#text"); e._text = String(t); return e; },
  querySelector: (sel) => sel === "#tabs" ? tabs : sel === "main" ? main : new El("div"),
  querySelectorAll: () => [],
};
const noop = () => {};
const sandbox = { document, Node: El, console, setTimeout, clearTimeout,
  setInterval: () => 0, clearInterval: noop,
  getComputedStyle: () => ({ position: "static" }),
  addEventListener: noop,
  localStorage: { getItem: () => null, setItem: () => {} },
  location: { hash: "", protocol: "http:", host: "localhost" },
  // everything the hello case calls from scripts this harness does not load
  renderCards: noop, renderEvents: noop, renderChat: noop, renderPending: noop, renderSound: noop,
  lightshowResume: noop, renderUpdate: noop, renderFab: noop, loadQueue: noop,
  askSpool: noop, maybeOpenSetup: noop, updateBadge: noop, renderPushCard: noop, pairedGuide: noop,
  loadPush: () => Promise.resolve(), undoEntries: (u) => u || [],
};
sandbox.window = sandbox; sandbox.globalThis = sandbox;
vm.createContext(sandbox);
const web = process.argv[2];
for (const f of ["core-helpers.js", "connection-auth.js", "extensions.js"])
  vm.runInContext(fs.readFileSync(web + "/" + f, "utf8"), sandbox, { filename: f });
const AMPI_EXT = vm.runInContext("AMPI_EXT", sandbox);
const handle = vm.runInContext("handle", sandbox);
const hello = (extensions) => handle({ type: "hello", states: [], events: [], chat: [], pending: [],
  undo: [], spool_questions: [], client: {}, lightshow: null, update: null, extensions });
const demo = { key: "demo", tab: { id: "ext-demo", label: "Demo", icon: "M4 4h7v7H4z" },
  styles: [], scripts: [] };

(async () => {
  // fresh load: the tab comes from hello alone, no extensions broadcast needed
  hello([demo]);
  assert.strictEqual(AMPI_EXT.isActive("demo"), true, "hello activates its extensions (fresh load)");
  let button = false;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-demo") button = true; });
  assert(button, "tab button created from hello");
  let disposed = 0;
  AMPI_EXT.register("demo", { dispose: () => { disposed++; } });
  // reconnect after the extension was switched off while disconnected: hello reconciles
  hello([]);
  assert.strictEqual(AMPI_EXT.isActive("demo"), false, "hello without the extension removes it (reconnect)");
  assert.strictEqual(disposed, 1, "dispose ran on the reconnect reconciliation");
  let buttonGone = true;
  walk(tabs, (e) => { if (e.attrs["data-tab"] === "ext-demo") buttonGone = false; });
  assert(buttonGone, "tab button removed on reconnect");
  console.log("HELLO-HARNESS-OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_hello_activates_and_reconciles_extensions(tmp_path):
    harness = tmp_path / "hello_harness.js"
    harness.write_text(HELLO_HARNESS, encoding="utf-8")
    result = subprocess.run([NODE, str(harness), str(WEB)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "HELLO-HARNESS-OK" in result.stdout
