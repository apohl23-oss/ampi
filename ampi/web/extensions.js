"use strict";

/* ---------- Extensions (ADR 0011) ---------- */
// Optional features the page learns about from an "extensions" message: each brings its own tab, styles and
// scripts. A script registers its callbacks once via AMPI_EXT.register(); after a switch-off no callback of
// that extension runs any more (loaded code cannot be unloaded, dispose() is where it stops its timers).
// Rule for extension scripts (ampi/extensions/*/web/*.js): wrap the whole file in ONE IIFE after the
// "use strict"; prologue -- `(() => { ... })();`. A switched-off extension that is switched on again
// without a page reload loads its scripts a second time, and a top-level const/let/class would then
// throw "already declared" and kill the extension. (test_script_tags.py enforces this.)
const extEntries = new Map(); // key -> entry; a Map, because a key like "constructor"-collides with Object.prototype
let extStartTab = typeof location !== "undefined" ? location.hash.slice(1) : "";
// ^ captured now (this script loads before boot.js) because boot.js switchTab()s the start hash and
//   rewrites it to #overview before the extension list arrives; opened once the tab becomes active.
const extSvg = (tag, attrs = {}, ...kids) => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  el.append(...kids);
  return el;
};
const extTabId = (ext) => (ext.tab && ext.tab.id) || `ext-${ext.key}`;
// Active means: listed and not failed -- register/message/card and switchTab only reach these.
const extActive = (key) => {
  const e = extEntries.get(key);
  return e && !e.failed ? e : null;
};
const extByTab = (tab) => [...extEntries.values()].find((e) => e.tabId === tab && !e.failed) || null;
const extSignature = (ext) => JSON.stringify([(ext.tab && ext.tab.id) || "", (ext.tab && ext.tab.label) || "",
  (ext.tab && ext.tab.icon) || "", ext.scripts || [], ext.styles || []]);

// Open the tab the page was reloaded with, once its extension has registered successfully (called
// from register() only, so a failed first load followed by a successful retry still opens it) and
// the user has not navigated anywhere else yet (still on the overview boot.js fell back to).
function extMaybeOpenStart(entry) {
  if (!extStartTab || extStartTab !== entry.tabId) return;
  extStartTab = "";
  if (S.tab === "overview") switchTab(entry.tabId);
}

function extFail(entry, url) {
  entry.failed = true;
  entry.loading = false;
  try {                        // a script that loaded before the failing one may have registered already
    if (entry.hooks && entry.hooks.dispose) entry.hooks.dispose();
  } catch (err) {
    console.error(err);
  }
  entry.hooks = null;         // stays inactive: no register/message/card reaches it any more
  if (entry.button) entry.button.remove();
  entry.button = null;
  for (const link of entry.links) link.remove();
  entry.links = [];
  entry.section.replaceChildren(h("p", { class: "muted" },
    t("Extension failed to load: {file}", { file: url })));
}

function extLoadStyles(entry, urls) {
  for (const url of urls || []) {
    const link = h("link", { rel: "stylesheet", href: url });
    link.onerror = () => { if (extEntries.get(entry.key) === entry) extFail(entry, url); };
    document.head.append(link);
    entry.links.push(link);
  }
}

async function extLoadScripts(entry, urls) {
  entry.loading = true;
  for (const url of urls || []) {
    if (extEntries.get(entry.key) !== entry) return;  // switched off (or replaced) while loading
    const ok = await new Promise((resolve) => {
      const script = document.createElement("script");
      script.src = url;
      script.async = false;                            // one after another, never in parallel
      script.onload = () => resolve(true);
      script.onerror = () => resolve(false);
      document.head.append(script);
    });
    if (extEntries.get(entry.key) !== entry) return;
    if (!ok) {
      extFail(entry, url);
      return;
    }
  }
  entry.loading = false;
}

// The tab button looks like the fixed ones in index.html: an svg icon and a label span.
function extAddButton(entry, ext) {
  const icon = String((ext.tab && ext.tab.icon) || "");
  // icon is svg path data ("M4 4h7..."); a full "<svg...>" string is used as markup instead.
  let svg;
  if (icon.trimStart().startsWith("<")) {
    svg = h("span", { class: "tab-icon" });
    svg.innerHTML = icon;
  } else {
    svg = extSvg("svg", { class: "tab-icon", viewBox: "0 0 24 24", "aria-hidden": "true" },
      extSvg("path", { d: icon }));
  }
  entry.button = h("button", { "data-tab": entry.tabId }, svg,
    h("span", {}, (ext.tab && ext.tab.label) || entry.key));
  $("#tabs").append(entry.button);
}

function extAdd(ext) {
  const key = ext.key;
  const tabId = extTabId(ext);
  const section = h("section", { id: `tab-${tabId}`, class: "tab" });
  $("main").append(section);
  const entry = { key, tabId, button: null, section, hooks: null, failed: false, loading: false, links: [],
    signature: extSignature(ext) };
  extEntries.set(key, entry);
  extAddButton(entry, ext);
  extLoadStyles(entry, ext.styles);
  extLoadScripts(entry, ext.scripts);
  return entry;
}

function extRemove(key) {
  const entry = extEntries.get(key);
  if (!entry) return;
  extEntries.delete(key);                             // inactive first: nothing reaches it from here on
  const wasOpen = S.tab === entry.tabId;
  try {
    if (entry.hooks && entry.hooks.dispose) entry.hooks.dispose();
  } catch (err) {
    console.error(err);          // a throwing dispose must not stop the removal of the others
  } finally {
    entry.hooks = null;
    for (const link of entry.links) link.remove();
    if (entry.button) entry.button.remove();
    entry.section.remove();
    if (wasOpen) switchTab("overview");
  }
}

// The "extensions" message: add what is new, retry what failed, remove what is no longer listed.
function extensionsMessage(list) {
  const wanted = new Map((list || []).filter((e) => e && e.key).map((e) => [e.key, e]));
  for (const key of [...extEntries.keys()]) {
    if (!wanted.has(key)) extRemove(key);
  }
  for (const [key, ext] of wanted) {
    let entry = extEntries.get(key);
    if (entry && !entry.failed && entry.signature !== extSignature(ext)) {
      extRemove(key);                                  // changed under the same key: old page instance out first
      entry = null;
    }
    if (!entry) {
      extAdd(ext);
    } else if (entry.failed && !entry.loading) {
      // A failed load tries again on the next message: fresh styles/scripts into the same tab.
      entry.failed = false;
      entry.hooks = null;
      if (!entry.button) extAddButton(entry, ext);
      entry.section.replaceChildren();
      extLoadStyles(entry, ext.styles);
      extLoadScripts(entry, ext.scripts);
    }
  }
}

function extShow(tab) {
  const entry = extByTab(tab);
  if (entry && !entry.failed && entry.hooks && entry.hooks.show) entry.hooks.show(entry.section);
}

function extMessage(key, data) {
  const entry = extActive(key);
  if (entry && entry.hooks && entry.hooks.message) entry.hooks.message(data);
}

// A chat card of an extension, as the assistant sends it: {key, card: payload}. Its card() gets the
// payload and builds the element under the answer, or null to skip it.
function extCard(card) {
  if (!card || !card.key) return null;
  const entry = extActive(card.key);
  if (!entry || !entry.hooks || !entry.hooks.card) return null;
  let built;
  try {
    built = entry.hooks.card("card" in card ? card.card : card);
  } catch (err) {
    console.error(err);          // a broken card renderer must not blank the chat
    return null;
  }
  if (!built) return null;
  return built instanceof Node ? built : h("div", { class: "chat-cards" }, String(built));
}

const AMPI_EXT = {
  // Called once by an extension's script; for an inactive key it does nothing.
  register(key, hooks) {
    const entry = extActive(key);
    if (!entry) return;
    entry.hooks = hooks || {};
    if (S.tab === entry.tabId) {
      if (extStartTab === entry.tabId) extStartTab = "";   // start hash consumed here, on success only
      if (entry.hooks.show) entry.hooks.show(entry.section);
      // ^ the tab may already be open while its scripts were still loading
    } else {
      extMaybeOpenStart(entry);
    }
  },
  isActive(key) {
    return !!extActive(key);
  },
  extensionsMessage,
  extMessage,
  extCard,
};
