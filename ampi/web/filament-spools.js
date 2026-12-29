"use strict";

// Web NFC (NDEFReader) exists only in Chrome on Android, and only over HTTPS or localhost
const nfcAvailable = () => "NDEFReader" in window && window.isSecureContext;
const NFC_SECONDS = 30;     // a scan or write ends by itself, so a forgotten dialog leaves no reader running

// One NFC attempt: it ends by itself after NFC_SECONDS and always stops the reader (a scan runs until its signal
// aborts); errors come back as readable text
async function nfcRun(run) {
  const ctrl = new AbortController();
  let expired = false;
  const timer = setTimeout(() => { expired = true; ctrl.abort(); }, NFC_SECONDS * 1000);
  try {
    return await run(ctrl.signal);
  } catch (e) {
    if (expired || (e && e.name === "AbortError")) throw new Error(t("No tag found."));
    if (e && e.name === "NotAllowedError") throw new Error(t("The browser does not allow NFC here: check the permission and open AMPI over HTTPS."));
    if (e && e.name === "NotSupportedError") throw new Error(t("This phone cannot read or write NFC tags."));
    throw e;
  } finally {
    clearTimeout(timer);
    ctrl.abort();
  }
}

// The tag's OpenSpool object: the first JSON MIME record; other records (e.g. a writer's URL) are ignored
function nfcOpenSpool(message) {
  const record = [...(message.records || [])].find((r) => r.recordType === "mime"
    && String(r.mediaType || "").toLowerCase().startsWith("application/json"));
  if (!record) throw new Error(t("This tag holds no OpenSpool data."));
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(record.data || new Uint8Array()));
}

// Waits for the first tag held to the phone and returns its OpenSpool object
function nfcReadTag(signal) {
  return new Promise((resolve, reject) => {
    const reader = new NDEFReader();
    reader.onreading = (e) => { try { resolve(nfcOpenSpool(e.message)); } catch (err) { reject(err); } };
    reader.onreadingerror = () => reject(new Error(t("The tag could not be read. Try again slowly and close to the tag.")));
    signal.addEventListener("abort", () => reject(new DOMException("", "AbortError")), { once: true });
    reader.scan({ signal }).catch(reject);
  });
}

/* ---------- Filament library ----------
   Spools with their remaining amount. A spool knows its size (net filament) and the empty spool (tare), so the
   remainder can come from a scale: gross weight minus tare. After a print AMPI takes off what the G-code used. */
const fmtGrams = (g) => (g >= 1000 ? `${(g / 1000).toLocaleString(locale(), { maximumFractionDigits: 2 })} kg` : `${Math.round(g)} g`);
const slotOptions = () => Object.values(S.states).flatMap((s) => s.filaments.map((f) => [`${s.id}|${f.slot}`, `${s.name} · ${f.label}${f.material ? ` (${f.material})` : ""}`]));
const slotName = (sp) => {
  const s = S.states[sp.printer_id];
  const f = s && s.filaments.find((x) => String(x.slot) === String(sp.slot));
  return s ? `${s.name} · ${f ? f.label : sp.slot}` : "";
};
const LOW_SHARE = 0.15;             // below this share of its size a spool counts as almost empty
const spoolShare = (sp) => Math.max(0, Math.min(1, sp.net_weight ? (sp.remaining || 0) / sp.net_weight : 0));
const materialOf = (sp) => (sp.material || "").trim().toUpperCase() || "?";
const materialLabel = (m) => (m === "?" ? t("unknown") : m);
function spoolBar(remaining, net) {
  const share = Math.max(0, Math.min(1, net ? remaining / net : 0));
  return h("span", { class: `spool-bar${share < LOW_SHARE ? " low" : ""}`, role: "img", "aria-label": t("{left} of {size} left", { left: fmtGrams(remaining), size: fmtGrams(net) }) },
    h("span", { style: `width:${Math.round(share * 100)}%` }));
}

// Search, filter and sort of the library; kept while the tab is drawn again after a change
const SPOOL_VIEW = { q: "", material: "", place: "", low: false, sort: "printer" };
const SPOOL_SORTS = {
  printer: null,          // as the server sends them: by printer and slot, then the most recently changed
  "left-asc": (a, b) => (a.remaining || 0) - (b.remaining || 0),
  "left-desc": (a, b) => (b.remaining || 0) - (a.remaining || 0),
  name: (a, b) => a.name.localeCompare(b.name, locale()),
  material: (a, b) => materialOf(a).localeCompare(materialOf(b)) || a.name.localeCompare(b.name, locale()),
};
function spoolMatches(sp) {
  const v = SPOOL_VIEW;
  const text = [sp.name, sp.vendor, sp.material, sp.color_name, sp.notes, slotName(sp)].join(" ").toLowerCase();
  if (!v.q.toLowerCase().split(/\s+/).filter(Boolean).every((word) => text.includes(word))) return false;
  if (v.material && materialOf(sp) !== v.material) return false;
  if (v.place === "-" ? sp.printer_id : v.place && sp.printer_id !== v.place) return false;
  return !v.low || spoolShare(sp) < LOW_SHARE;
}

async function renderFilament() {
  try {
    const data = await api("/api/spools");
    S.spools = data.spools;
    S.spoolSizes = data.sizes;
    S.typicalTare = data.typical_tare || {};
  } catch (e) {
    $("#filament").replaceChildren(h("p", { class: "muted" }, e.message));
    return;
  }
  drawFilament();
}

// Draws the tab from the last loaded list; the search field only redraws the cards, so it keeps the focus
function drawFilament() {
  const box = $("#filament");
  const spools = S.spools || [];
  const ctl = S.access !== "read";
  const toolbar = h("div", { class: "toolbar" },
    h("button", { class: "primary", type: "button", disabled: !ctl, onclick: () => editSpool(null) }, t("Add spool")),
    h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: exportLibrary }, t("Export…")),
    h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: importLibrary }, t("Import…")));
  if (!spools.length) {
    box.replaceChildren(toolbar, h("p", { class: "muted" }, t("No spools yet. Add your spools here: AMPI then shows the rest under each filament and warns when a print needs more than is left.")));
    return;
  }
  const list = h("div");
  const drawList = () => {
    const shown = spools.filter(spoolMatches);
    if (SPOOL_SORTS[SPOOL_VIEW.sort]) shown.sort(SPOOL_SORTS[SPOOL_VIEW.sort]);
    list.replaceChildren(shown.length ? h("div", { class: "cards" }, shown.map((sp) => spoolCard(sp, ctl)))
      : h("p", { class: "muted" }, t("No spool matches the filter."), " ",
        h("button", { class: "ghost", type: "button", onclick: () => {
          Object.assign(SPOOL_VIEW, { q: "", material: "", place: "", low: false });
          drawFilament();
        } }, t("Reset filter"))));
  };
  box.replaceChildren(toolbar, spoolSummary(spools), spoolFilters(spools, drawList), list);
  drawList();
}

// Inventory at a glance: spools and rest per material; a chip filters the list by it
function spoolSummary(spools) {
  const groups = new Map();
  for (const sp of spools) {
    const g = groups.get(materialOf(sp)) || { count: 0, grams: 0 };
    g.count += 1;
    g.grams += sp.remaining || 0;
    groups.set(materialOf(sp), g);
  }
  const total = spools.reduce((sum, sp) => sum + (sp.remaining || 0), 0);
  const low = spools.filter((sp) => spoolShare(sp) < LOW_SHARE).length;
  const count = spools.length === 1 ? t("1 spool") : t("{count} spools", { count: spools.length });
  const chip = (pressed, text, onclick, extra = "") => h("button", { type: "button", class: `pill${extra}`, "aria-pressed": String(pressed), onclick }, text);
  return h("div", { class: "spool-summary" },
    h("span", { class: "total" }, `${count} · ${t("{grams} left in total", { grams: fmtGrams(total) })}`),
    [...groups].sort((a, b) => b[1].grams - a[1].grams).map(([m, g]) =>
      chip(SPOOL_VIEW.material === m, `${materialLabel(m)} · ${g.count}× · ${fmtGrams(g.grams)}`, () => {
        SPOOL_VIEW.material = SPOOL_VIEW.material === m ? "" : m;
        drawFilament();
      })),
    low ? chip(SPOOL_VIEW.low, t("{count} almost empty", { count: low }), () => {
      SPOOL_VIEW.low = !SPOOL_VIEW.low;
      drawFilament();
    }, " warn") : null);
}

function spoolFilters(spools, drawList) {
  const v = SPOOL_VIEW;
  const search = h("input", { type: "search", value: v.q, placeholder: t("Search spools"), "aria-label": t("Search spools") });
  search.addEventListener("input", () => { v.q = search.value; drawList(); });
  const select = (key, label, options) => {
    const el = h("select", { "aria-label": label }, options.map(([value, text]) => h("option", { value, selected: value === v[key] }, text)));
    el.addEventListener("change", () => { v[key] = el.value; drawFilament(); });
    return el;
  };
  const materials = [...new Set(spools.map(materialOf))].sort();
  const printers = [...new Set(spools.map((sp) => sp.printer_id).filter(Boolean))];
  return h("div", { class: "spool-filters" }, search,
    select("material", t("Material"), [["", t("All materials")], ...materials.map((m) => [m, materialLabel(m)])]),
    select("place", t("Place"), [["", t("All places")], ["-", t("not in a printer")], ...printers.map((id) => [id, (S.states[id] || {}).name || id])]),
    select("sort", t("Sorting"), [["printer", t("By printer")], ["left-asc", t("Least left first")], ["left-desc", t("Most left first")],
      ["name", t("By name")], ["material", t("By material")]]));
}

function spoolCard(sp, ctl) {
  return h("article", { class: "card spool-card" },
    h("div", { class: "card-head" },
      h("h3", {}, h("i", { class: "swatch", style: `background:${colorFill(sp) || "transparent"}` }), sp.name),
      h("span", { class: "muted" }, slotName(sp) || t("not in a printer"))),
    h("div", { class: "muted" }, [sp.vendor, sp.material, sp.color_name, `⌀ ${sp.diameter} mm`].filter(Boolean).join(" · ")),
    spoolBar(sp.remaining || 0, sp.net_weight),
    h("div", { class: "facts" },
      h("span", {}, t("left"), " ", h("b", {}, `≈ ${fmtGrams(sp.remaining || 0)}`)),
      h("span", {}, t("of"), " ", h("b", {}, fmtGrams(sp.net_weight))),
      sp.spool_weight !== null ? h("span", {}, t("empty spool"), " ", h("b", {}, fmtGrams(sp.spool_weight))) : null),
    sp.notes ? h("p", { class: "muted" }, sp.notes) : null,
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", disabled: !ctl, onclick: () => weighSpool(sp) }, t("Weigh the rest")),
      h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: () => editSpool(sp) }, t("Edit")),
      h("button", { class: "ghost", type: "button", disabled: !ctl, onclick: async () => {
        if (!(await confirmBox(t("Archive “{name}”? It disappears from the list and from its printer.", { name: sp.name }), t("Archive")))) return;
        await spoolCall(`/api/spools/${sp.id}`, "DELETE");
      } }, t("Archive"))));
}

/* ---------- Filament library: export and import ----------
   A file to keep, to move the library to another AMPI or to open in a spreadsheet (spool_io.py). Printer slots and
   RFID tags only go along on request: another AMPI would put these spools into its own printers. */
function libCheck(text, checked = false, hint = "") {
  const input = h("input", { type: "checkbox", checked, id: `fld-${++fieldHelpSeq}` });
  const el = h("div", { class: "lib-option" },
    h("div", { class: "field check" }, input, h("label", { for: input.id }, h("span", {}, text))),
    hint ? h("small", { class: "hint" }, hint) : null);
  return { el, input };
}

function libChoice(options, value) {
  const name = `lib-${++fieldHelpSeq}`;
  const items = options.map(([v, text, hint]) => {
    const input = h("input", { type: "radio", name, value: v, checked: v === value, id: `fld-${++fieldHelpSeq}` });
    return { input, el: h("div", { class: "lib-option" },
      h("div", { class: "field check" }, input, h("label", { for: input.id }, h("span", {}, text))),
      hint ? h("small", { class: "hint" }, hint) : null) };
  });
  return { els: items.map((x) => x.el), inputs: items.map((x) => x.input),
    value: () => (items.find((x) => x.input.checked) || items[0]).input.value };
}

function saveBlob(blob, name) {
  const a = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}

function exportLibrary() {
  const format = libChoice([["json", t("JSON – to import again")], ["csv", t("CSV – for a spreadsheet (spools only)")]], "json");
  const archived = libCheck(t("Include archived spools"));
  const materials = libCheck(t("Include material profiles"), true);
  const moving = libCheck(t("Include printer slots and RFID tags"), false,
    t("Only for a move to the same printers: another AMPI would put these spools into its own slots."));
  format.inputs.forEach((r) => r.addEventListener("change", () => { materials.input.disabled = format.value() === "csv"; }));
  const form = h("div", {}, h("fieldset", {}, h("legend", {}, t("Format")), format.els), archived.el, materials.el, moving.el);
  spoolDialog(t("Export filament library"), form, async () => {
    const json = format.value() === "json";
    const q = new URLSearchParams({ format: format.value(), archived: +archived.input.checked,
      materials: +(json && materials.input.checked), assignments: +moving.input.checked, tags: +moving.input.checked });
    try {
      const res = await api(`/api/spools/export?${q}`, { raw: true });
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || `ampi-filament.${format.value()}`;
      saveBlob(await res.blob(), name);
      toast(t("Filament library saved as {file}.", { file: name }));
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Export"));
}

let libraryFile = null;      // one hidden file field, kept: a cancelled file picker fires no event to remove it
function importLibrary() {
  if (!libraryFile) {
    libraryFile = h("input", { type: "file", accept: ".json,application/json", hidden: true });
    libraryFile.addEventListener("change", () => {
      const chosen = libraryFile.files && libraryFile.files[0];
      libraryFile.value = "";
      if (chosen) importDialog(chosen);
    });
    document.body.append(libraryFile);
  }
  libraryFile.click();
}

function importCounts(r) {
  const parts = [t("{new} new, {updated} updated", r)];
  if (r.skipped) parts.push(t("{skipped} skipped", r));
  if (r.materials_new || r.materials_updated) parts.push(t("material profiles: {materials_new} new, {materials_updated} changed", r));
  return parts.join("; ");
}

// The server reads the file and answers what an import would do (dry run) on every change of the choices; only
// "Import" writes, and "Replace" asks once more.
function importDialog(chosen) {
  const mode = libChoice([
    ["add", t("Add as new spools")],
    ["merge", t("Update matching spools, add the rest"), t("A spool matches when name, manufacturer, material and colour are the same.")],
    ["replace", t("Replace the whole library"), t("Every spool here is removed first. AMPI saves the current library to its data folder before.")],
  ], "add");
  const materials = libCheck(t("Take material profiles from the file"), true);
  const moving = libCheck(t("Take printer slots and RFID tags from the file"), false,
    t("Only for a file from your own AMPI with the same printers."));
  const result = h("div", { class: "lib-result" }, h("p", { class: "muted" }, t("Loading …")));
  const query = (dry) => new URLSearchParams({ mode: mode.value(), materials: +materials.input.checked,
    assignments: +moving.input.checked, tags: +moving.input.checked, dry_run: +dry });
  let seq = 0;
  let readable = false;
  const preview = async () => {
    const mine = ++seq;
    readable = false;
    try {
      const r = await api(`/api/spools/import?${query(true)}`, { method: "POST", body: chosen });
      if (mine !== seq) return;
      readable = true;
      // replaceChildren() would insert null as the text "null", so filter first
      result.replaceChildren(...[h("p", {}, importCounts(r)),
        r.warnings && r.warnings.length ? h("ul", { class: "muted" }, r.warnings.map((w) => h("li", {}, w))) : null,
      ].filter(Boolean));
    } catch (e) {
      if (mine === seq) result.replaceChildren(h("p", { class: "notice warn" }, e.message));
    }
  };
  [...mode.inputs, materials.input, moving.input].forEach((el) => el.addEventListener("change", preview));
  const form = h("div", {}, h("p", {}, h("b", {}, chosen.name)),
    h("fieldset", {}, h("legend", {}, t("How to import")), mode.els), materials.el, moving.el, result);
  spoolDialog(t("Import filament library"), form, async () => {
    if (!readable) return false;
    if (mode.value() === "replace"
        && !(await confirmBox(t("Replace the whole filament library with the file? The spools here are removed."), t("Replace")))) return false;
    try {
      const r = await api(`/api/spools/import?${query(false)}`, { method: "POST", body: chosen });
      toast(t("Imported: {counts}", { counts: importCounts(r) }));
      if (r.backup) toast(t("The previous library was saved as {file}.", { file: r.backup }));
      renderFilament();
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Import"));
  preview();
}

async function spoolCall(path, method, body) {
  try {
    const r = await api(path, { method, body });
    renderFilament();
    return r;
  } catch (e) {
    toast(e.message, "warn");
    return null;
  }
}

// One dialog element for editing and weighing, built fresh each time. With onNext a second button saves and
// goes straight on with the next spool (taking stock of a whole shelf).
function spoolDialog(title, content, onSave, saveLabel, onNext) {
  const dialog = h("dialog", { class: "panel-dialog spool-dialog" });
  const save = h("button", { class: "primary", type: "button" }, saveLabel || t("Save"));
  const next = onNext ? h("button", { class: "plain", type: "button" }, t("Save and next spool")) : null;
  const run = async (after) => {
    for (const b of [save, next]) if (b) b.disabled = true;
    const ok = await onSave();
    for (const b of [save, next]) if (b) b.disabled = false;
    if (!ok) return;
    dialog.close();
    if (after) after();
  };
  save.addEventListener("click", () => run(null));
  if (next) next.addEventListener("click", () => run(onNext));
  dialog.append(h("h3", {}, title), content,
    h("menu", {}, h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Cancel")), next, save));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

const weighSteps = () => [
  t("Take the spool out of the AMS or dryer and remove the desiccant bag, packaging and labels that are not part of the spool."),
  t("Put the spool alone on a kitchen or letter scale (1 g steps are enough) and read the total weight."),
  t("AMPI subtracts the empty spool: from the manufacturer, from the catalogue, or weigh an empty spool of the same kind once and keep the value."),
  t("Cardboard spools take up moisture and can weigh a few grams more; plastic spools do not."),
  t("The result is a good estimate: the empty spool weight is usually known to about 10–20 g."),
];
const weighGuide = () => h("details", { class: "guide" }, h("summary", {}, t("How to weigh the rest")),
  h("ol", {}, weighSteps().map((step) => h("li", {}, step))));

function weighSpool(sp) {
  const gross = h("input", { type: "number", min: "0", step: "1", inputmode: "numeric" });
  const result = h("p", { class: "muted" });
  const update = () => {
    const g = Number(gross.value);
    result.textContent = sp.spool_weight === null ? t("Enter the empty spool weight under “Edit” first.")
      : gross.value === "" ? "" : t("Filament left: about {left}", { left: fmtGrams(Math.max(0, g - sp.spool_weight)) });
  };
  gross.addEventListener("input", update);
  update();
  spoolDialog(t("Weigh the rest of “{name}”", { name: sp.name }), h("div", {},
    h("div", { class: "field" }, h("label", { for: gross.id = `fld-${++fieldHelpSeq}` }, h("span", {}, t("Total weight on the scale (g)"))), gross),
    h("p", { class: "muted" }, sp.spool_weight !== null ? t("Empty spool: {weight}", { weight: fmtGrams(sp.spool_weight) }) : ""),
    result, weighGuide()), async () => gross.value !== "" && !!(await spoolCall(`/api/spools/${sp.id}/weigh`, "POST", { gross: Number(gross.value) })), t("Save"));
  setTimeout(() => gross.focus(), 50);
}

// Cardboard or plastic: the same filament often exists on both, with a different empty spool weight
const spoolType = (type) => (type === "cardboard" ? ` · ${t("cardboard spool")}` : type === "plastic" ? ` · ${t("plastic spool")}` : "");
