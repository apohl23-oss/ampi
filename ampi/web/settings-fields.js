"use strict";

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
