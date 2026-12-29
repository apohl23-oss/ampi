"use strict";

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
