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
