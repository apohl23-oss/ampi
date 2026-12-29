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

// Phone photos have 12+ megapixels; 1600 px on the long edge keep a label legible for the model and the upload small.
// createImageBitmap turns the image the way the camera held it (EXIF orientation).
async function shrinkPhoto(file, edge = 1600) {
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
    const canvas = h("canvas", { width: Math.round(bitmap.width * scale), height: Math.round(bitmap.height * scale) });
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    if (bitmap.close) bitmap.close();
    return await new Promise((resolve) => canvas.toBlob((blob) => resolve(blob || file), "image/jpeg", 0.88));
  } catch {
    return file;      // the browser cannot decode it (e.g. HEIC on a desktop): the server says what it accepts
  }
}

/* ---------- Measure a colour ----------
   A photo with the grey card beside the filament, two taps (the card, then the filament). The server takes the median
   colour of both spots, corrects light and exposure with the card and compares the result with the colour catalogue
   the user loaded (none ships with AMPI). Always approximate, always with ΔE00. Mobile first: taps, no hover. */
const MEASURE_NOTE = "Approximate: light and camera change the result. Below ΔE00 2 the difference is hard to see, above 5 it is clear.";

function measureColour(apply) {
  const photo = h("input", { type: "file", accept: "image/*", capture: "environment", hidden: true });
  photo.addEventListener("change", () => {
    const file = photo.files && photo.files[0];
    photo.value = "";
    if (file) measureDialog(file, apply);
  });
  document.body.append(photo);
  photo.click();
  setTimeout(() => photo.remove(), 60000);
}

function measureDialog(file, apply) {
  const dialog = h("dialog", { class: "panel-dialog spool-dialog colour-dialog" });
  const canvas = h("canvas", { class: "colour-photo" });
  const prompt = h("p", { class: "colour-prompt", "aria-live": "polite" });
  const answer = h("div", { class: "colour-result" });
  const again = h("button", { class: "ghost", type: "button", hidden: true }, t("Measure again"));
  const use = h("button", { class: "primary", type: "button", hidden: true }, t("Use this colour"));
  const footer = h("p", { class: "muted small colour-catalogue" });
  const taps = [];                      // fractions of the picture: the grey card first, then the filament
  let closed = false, tapsDrawn = [], result = null, picked = null, bitmap = null;

  const draw = () => {
    const ctx = canvas.getContext("2d");
    if (!ctx || !bitmap) return;         // not decoded yet or no 2D canvas: the taps still count, only the rings go
    const w = canvas.width, hgt = canvas.height;
    ctx.drawImage(bitmap, 0, 0, w, hgt);
    const r = Math.max(8, Math.min(w, hgt) / 26);
    tapsDrawn.forEach(([x, y], i) => {
      ctx.lineWidth = Math.max(2, r / 6);
      for (const [radius, colour] of [[r, "rgba(0,0,0,0.6)"], [r - ctx.lineWidth * 1.8,
        i === 0 ? "#e8e8e8" : result ? result.color : "#ffd54f"]]) {
        ctx.beginPath();
        ctx.arc(x * w, y * hgt, radius, 0, Math.PI * 2);
        ctx.strokeStyle = colour;
        ctx.stroke();
      }
    });
  };
  const sizeCanvas = () => {
    const width = Math.round(Math.max(200, Math.min(520, (dialog.clientWidth || 360) - 40)));
    canvas.style.width = `${width}px`;
    canvas.style.maxWidth = "100%";
    canvas.style.height = "auto";
    draw();
  };

  const reset = () => {
    taps.length = tapsDrawn.length = 0;
    result = null;
    picked = null;
    draw();
    answer.replaceChildren();
    use.hidden = again.hidden = true;
    prompt.textContent = t("Tap the grey card.");
  };

  const measure = async () => {
    prompt.textContent = t("Measuring …");
    const [card, spot] = taps;
    try {
      const r = await api(`/api/colour/measure?card=${card[0]},${card[1]}&spot=${spot[0]},${spot[1]}`,
        { method: "POST", body: await shrinkPhoto(file) });
      if (closed) return;
      result = r;
      prompt.textContent = t("Result");
      drawResult();
    } catch (e) {
      if (closed) return;
      // Start over from the card: the error may be about either tap (no grey card, or a spot too dark or too bright)
      taps.length = tapsDrawn.length = 0;
      draw();
      prompt.textContent = `${e.message} ${t("Tap the grey card.")}`;
    }
  };

  const drawResult = () => {
    const r = result;
    const hit = (m) => h("button", { type: "button", class: "catalog-hit", "aria-pressed": String(m === picked), onclick: () => {
      picked = picked === m ? null : m;
      drawResult();
    } }, h("i", { class: "swatch", style: `background:${m.hex}` }),
    h("span", { class: "hit-name" }, t("≈ {name} (ΔE00 {de})", { name: m.name, de: m.de00.toFixed(1) })));
    const nearest = r.nearest;
    fill(answer, h("div", { class: "row colour-swatch-row" },
      h("i", { class: "colour-swatch", style: `background:${r.color}` }), h("b", { class: "colour-hex" }, r.color.toUpperCase())),
    ...r.notes.map((n) => h("div", { class: "notice" }, n)),
    nearest ? h("div", { class: "catalog-hits" }, nearest.matches.map(hit),
      nearest.verdict === "ambiguous" ? h("small", { class: "hint" }, t("Several colours are about as close."))
        : nearest.verdict === "none" ? h("small", { class: "hint" }, t("No catalogue colour is close.")) : null,
      h("small", { class: "hint" }, t("Tap a match to take its name with the colour."))) : null,
    h("p", { class: "hint" }, t(MEASURE_NOTE)));
    use.hidden = again.hidden = false;
    draw();
  };

  canvas.addEventListener("pointerdown", async (e) => {
    if (taps.length >= 2 || !bitmap) return;
    const box = canvas.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const x = Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
    const y = Math.min(1, Math.max(0, (e.clientY - box.top) / box.height));
    taps.push([+x.toFixed(4), +y.toFixed(4)]);
    tapsDrawn.push([x, y]);
    draw();                             // the ring, before the photo is sent
    if (taps.length === 1) prompt.textContent = t("Now tap the filament.");
    else await measure();
  });
  again.addEventListener("click", reset);
  use.addEventListener("click", () => {
    apply(result.color.toUpperCase(), picked ? picked.name : "");
    dialog.close();
  });

  dialog.append(h("h3", {}, t("Measure colour")), prompt, canvas, answer, h("div", { class: "row" }, again, use), footer,
    h("menu", {}, h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Cancel"))));
  dialog.addEventListener("close", () => {
    closed = true;
    if (bitmap && bitmap.close) bitmap.close();
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  reset();
  drawCatalogue(footer, reset);
  // A File is no image: decode it once. createImageBitmap turns it upright as the camera held it, the same way
  // shrinkPhoto does for the copy the server measures, so a tap's fractions point at the same spot in both.
  createImageBitmap(file).then((img) => {
    if (closed) {
      if (img.close) img.close();
      return;
    }
    const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    bitmap = img;
    sizeCanvas();
  }).catch(() => {
    if (!closed) prompt.textContent = t("This browser cannot open the photo: use a JPEG.");
  });
  window.addEventListener("resize", function resize() {
    if (closed) window.removeEventListener("resize", resize);
    else sizeCanvas();
  });
}

// The user's colour catalogue: shown below the camera, loaded with a file, removed on request
async function drawCatalogue(box, after) {
  let info = { name: null, count: 0 };
  try {
    info = await api("/api/colour/catalogue");
  } catch { /* monitoring only: the catalogue stays unknown */ }
  const file = h("input", { type: "file", accept: ".csv,.json,text/csv,application/json", hidden: true });
  file.addEventListener("change", async () => {
    const chosen = file.files && file.files[0];
    file.value = "";
    if (!chosen) return;
    box.textContent = t("Loading …");
    try {
      const r = await api(`/api/colour/catalogue?name=${encodeURIComponent(chosen.name)}`, { method: "PUT", body: chosen });
      toast(r.skipped ? t("Colour catalogue: {name} ({count} colours, {skipped} rows skipped)", r) : t("Colour catalogue: {name} ({count} colours)", r));
    } catch (e) {
      toast(e.message, "warn");
    }
    drawCatalogue(box, after);
  });
  const loaded = info && info.name;
  fill(box, h("small", {}, loaded ? t("Colour catalogue: {name} ({count} colours)", info) : t("No colour catalogue loaded")),
    h("button", { class: "ghost", type: "button", onclick: () => file.click() }, t("Load catalogue…")),
    loaded ? h("button", { class: "ghost", type: "button", onclick: async () => {
      try { await api("/api/colour/catalogue", { method: "DELETE" }); } catch (e) { toast(e.message, "warn"); }
      drawCatalogue(box, after);
    } }, t("Remove")) : null, file);
}

// round: spools already saved in this sitting with "Save and next spool" (taking stock of a shelf);
// preset: values a new spool starts with (material, colour and slot of a spool AMPI asks about)
function editSpool(sp, round = 0, preset = null) {
  const v = sp || { name: "", vendor: "", material: "", color: "#808080", color_name: "", diameter: 1.75, density: null, net_weight: 1000, spool_weight: null, remaining: null, printer_id: "", slot: "", notes: "", source: "", ...(preset || {}) };
  const input = (value, attrs = {}) => h("input", { value: value ?? "", ...attrs });
  const f = {
    name: input(v.name), vendor: input(v.vendor), material: input(v.material, { placeholder: "PLA" }),
    color_name: input(v.color_name),
    diameter: input(v.diameter, { type: "number", step: "0.05", min: "1" }),
    density: input(v.density, { type: "number", step: "0.01", min: "0.5", placeholder: "1.24" }),
    net_weight: input(v.net_weight, { type: "number", step: "1", min: "1", list: "spool-sizes" }),
    spool_weight: input(v.spool_weight, { type: "number", step: "1", min: "0" }),
    remaining: input(sp ? v.remaining : "", { type: "number", step: "1", min: "0", placeholder: t("full") }),
    price: input(v.price, { type: "number", step: "0.01", min: "0" }),
    price_currency: h("select", {}, h("option", { value: "" }, t("currency of the print costs")),
      CURRENCY_CODES.map((x) => h("option", { value: x, selected: x === v.price_currency }, x))),
    notes: input(v.notes),
  };
  const colorsEd = colorEditor(v);
  const slot = h("select", {}, h("option", { value: "" }, t("not in a printer")),
    slotOptions().map(([value, label]) => h("option", { value, selected: value === `${v.printer_id}|${v.slot}` }, label)));
  const sizes = h("datalist", { id: "spool-sizes" }, (S.spoolSizes || []).map((g) => h("option", { value: g }, fmtGrams(g))));
  let source = v.source || "";

  // Catalogue: SpoolmanDB as templates; picking one fills the form
  const query = h("input", { type: "search", placeholder: t("e.g. Polymaker PLA Pro black") });
  const hits = h("div", { class: "catalog-hits" });
  const catalogInfo = h("p", { class: "muted" });
  function takeOver(e) {
    f.vendor.value = e.manufacturer; f.material.value = e.material; f.color_name.value = e.name;
    if ((e.color_hexes || []).length > 1) colorsEd.set(e.color_hex, e.color_hexes, e.color_type);
    else if (e.color_hex) colorsEd.set(e.color_hex);
    if (e.diameter) f.diameter.value = e.diameter;
    if (e.density) f.density.value = e.density;
    if (e.weight) f.net_weight.value = e.weight;
    if (e.spool_weight !== null && e.spool_weight !== undefined) f.spool_weight.value = e.spool_weight;
    f.name.value = `${e.manufacturer} ${e.material} ${e.name}`.trim();
    source = `spoolmandb:${e.id}`;
    showTare();
    catalogInfo.textContent = t("Taken over: {name}", { name: f.name.value });
  }
  // A picked hit stays in the list, marked, so another one can still be chosen
  const hitButton = (e, picked) => h("button", { type: "button", class: "catalog-hit", "aria-pressed": picked ? "true" : "false", onclick: (ev) => {
    for (const b of hits.querySelectorAll(".catalog-hit")) b.setAttribute("aria-pressed", "false");
    ev.currentTarget.setAttribute("aria-pressed", "true");
    takeOver(e);
  } }, h("i", { class: "swatch", style: `background:${colorFill({ color: e.color_hex, colors: e.color_hexes, color_type: e.color_type }) || "transparent"}` }),
    h("span", { class: "hit-name" }, `${e.manufacturer} · ${e.material} · ${e.name}`),
    h("small", { class: "hit-meta muted" }, `⌀ ${e.diameter} mm · ${fmtGrams(e.weight || 0)}${e.spool_weight !== null && e.spool_weight !== undefined ? ` / ${t("empty")} ${e.spool_weight} g` : ""}${spoolType(e.spool_type)}`));
  const search = async () => {
    try {
      const r = await api(`/api/catalog?q=${encodeURIComponent(query.value)}`);
      catalogInfo.textContent = r.loaded ? `${t("{count} filaments in the catalogue.", { count: r.count })} ${r.attribution}` : t("The catalogue is not downloaded yet.");
      // Hits only for a search: the empty field would list 40 arbitrary filaments
      hits.replaceChildren(...(query.value.trim() ? r.results.map((e) => hitButton(e, false)) : []));
    } catch (e) {
      catalogInfo.textContent = e.message;
    }
  };

  // Label photo: the AI reads the label, the catalogue adds the matching entry with the empty spool weight
  const takeLabel = (l) => {
    const colour = [l.product, l.color_name || l.color_name_en].filter(Boolean).join(" ");
    if (l.manufacturer) f.vendor.value = l.manufacturer;
    if (l.material) f.material.value = l.material;
    if (colour) f.color_name.value = colour;
    if ((l.color_hexes || []).length > 1) colorsEd.set(l.color_hex, l.color_hexes, l.color_type);
    else if (l.color_hex) colorsEd.set(l.color_hex);
    if (l.diameter) f.diameter.value = l.diameter;
    if (l.net_weight) f.net_weight.value = l.net_weight;
    if (l.spool_weight) f.spool_weight.value = l.spool_weight;
    f.name.value = [l.manufacturer, l.material, colour].filter(Boolean).join(" ");
    const range = (a, b) => (a === b ? `${a}` : `${a}–${b}`);
    const temps = [l.nozzle_min !== null ? t("nozzle {range} °C", { range: range(l.nozzle_min, l.nozzle_max) }) : "",
      l.bed_min !== null ? t("bed {range} °C", { range: range(l.bed_min, l.bed_max) }) : ""].filter(Boolean).join(", ");
    if (temps && !f.notes.value) f.notes.value = t("Label: {temps}", { temps });
    source = "label";
    showTare();
  };
  const showLabel = (r) => {
    const l = r.label;
    if (!l.readable) {
      hits.replaceChildren();
      catalogInfo.textContent = t("No filament label found in the photo. Try again closer, straight on and with more light.");
      return;
    }
    takeLabel(l);
    const best = r.matches.find((e) => e.id === r.best);
    hits.replaceChildren(...r.matches.map((e) => hitButton(e, e === best)));
    if (best) {
      takeOver(best);
      if (l.spool_weight) f.spool_weight.value = l.spool_weight;     // printed on the label: beats the catalogue
    }
    const note = best ? t("Taken over: {name}. Check the values; you can pick another entry below.", { name: f.name.value })
      : !r.catalog ? t("Filled in from the label. Download the catalogue to get the empty spool weight as well.")
      : r.matches.length ? t("Filled in from the label. Pick the matching entry below for the empty spool weight.")
      : l.manufacturer ? t("Filled in from the label. “{name}” is not in the catalogue: enter the empty spool weight yourself.", { name: l.manufacturer })
      : t("Filled in from the label. The manufacturer is not legible: search the catalogue below.");
    catalogInfo.textContent = `${t("Read by {provider}.", { provider: r.provider })} ${note}`;
  };
  const photo = h("input", { type: "file", accept: "image/*", hidden: true });
  const photoButton = h("button", { class: "ghost", type: "button", onclick: () => photo.click() }, t("Photo of the label"));
  photo.addEventListener("change", async () => {
    const file = photo.files && photo.files[0];
    if (!file) return;
    photoButton.disabled = true;
    catalogInfo.textContent = t("The AI is reading the label …");
    try {
      showLabel(await api("/api/spools/label", { method: "POST", body: await shrinkPhoto(file) }));
    } catch (e) {
      catalogInfo.textContent = e.message;
    } finally {
      photo.value = "";
      photoButton.disabled = false;
    }
  });
  let timer;
  query.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  const download = h("button", { class: "ghost", type: "button", onclick: async () => {
    catalogInfo.textContent = t("Loading …");
    try {
      await api("/api/catalog/update", { method: "POST" });
      search();
    } catch (e) {
      catalogInfo.textContent = e.message;
    }
  } }, t("Download or update the catalogue"));
  search();

  // OpenSpool NFC tag: read it into the form (or find the spool it belongs to), or write this spool onto a blank tag
  const nfcStatus = h("p", { class: "muted", role: "status" });
  let dialog = null;
  const takeTag = (r) => {
    const s = r.spool;
    if (s.vendor) f.vendor.value = s.vendor;
    if (s.material) f.material.value = s.material;
    if (s.color) colorsEd.set(s.color);
    f.name.value = [s.vendor, s.material, f.color_name.value].filter(Boolean).join(" ");
    const lo = r.temps.min, hi = r.temps.max;
    const temps = lo !== null && hi !== null ? t("nozzle {range} °C", { range: lo === hi ? `${lo}` : `${lo}–${hi}` })
      : lo !== null ? t("nozzle from {lo} °C", { lo }) : hi !== null ? t("nozzle up to {hi} °C", { hi }) : "";
    if (temps && !f.notes.value) f.notes.value = t("Label: {temps}", { temps });
    source = "nfc";
    showTare();
    const match = r.matches[0];
    if (!sp && match) {
      nfcStatus.replaceChildren(t("This tag matches “{name}”.", { name: match.name }), " ",
        h("button", { class: "ghost", type: "button", onclick: () => { const d = dialog; setTimeout(() => editSpool(match), 0); if (d) d.close(); } },
          t("Open this spool")));
    } else {
      nfcStatus.textContent = t("Filled in from the NFC tag.");
    }
  };
  const readButton = h("button", { class: "ghost", type: "button", onclick: async () => {
    readButton.disabled = true;
    nfcStatus.textContent = t("Hold the phone to the tag …");
    try {
      const tag = await nfcRun(nfcReadTag);
      nfcStatus.textContent = t("Reading the tag …");
      takeTag(await api("/api/spools/openspool", { method: "POST", body: tag }));
    } catch (e) {
      nfcStatus.textContent = (e && e.message) || String(e);
    }
    readButton.disabled = false;
  } }, t("Read NFC tag"));
  const writeButton = sp && nfcAvailable() ? h("button", { class: "ghost", type: "button", onclick: async () => {
    // The tag carries the saved spool: unsaved edits would be lost on another phone
    const unsaved = [f.name, f.vendor, f.material, f.spool_weight, f.notes];
    const changed = unsaved.some((el, i) => String(el.value) !== String([sp.name, sp.vendor, sp.material, sp.spool_weight, sp.notes][i] ?? ""))
      || JSON.stringify(colorsEd.value()) !== JSON.stringify({ color: sp.color, colors: sp.colors || [], color_type: sp.color_type || "single" });
    if (changed) {
      nfcStatus.textContent = t("Save the spool first, then write the tag.");
      return;
    }
    writeButton.disabled = true;
    nfcStatus.textContent = t("Hold the phone to the tag …");
    try {
      const data = await api(`/api/spools/${sp.id}/openspool`);
      const records = [{ recordType: "mime", mediaType: "application/json", data: new TextEncoder().encode(JSON.stringify(data)) }];
      await nfcRun((signal) => new NDEFReader().write({ records }, { signal }));
      nfcStatus.textContent = t("Written: the tag now carries {name}.", { name: sp.name });
    } catch (e) {
      nfcStatus.textContent = (e && e.message) || String(e);
    }
    writeButton.disabled = false;
  } }, t("Write NFC tag")) : null;
  const nfcHint = /Android/i.test(navigator.userAgent) && !window.isSecureContext
    ? h("small", { class: "hint muted" }, t("NFC tags need AMPI over HTTPS, for example through Tailscale.")) : null;
  const writeHint = sp ? h("small", { class: "hint" }, t("Use a blank NTAG215 or NTAG216 tag.")) : null;
  const nfcRow = nfcHint || (nfcAvailable()
    ? h("div", {}, h("div", { class: "row" }, sp ? null : readButton, writeButton, writeHint), nfcStatus)
    : null);

  const row = (label, el, hint) => h("div", { class: "field" }, labeledField(label, el), hint ? (hint instanceof Node ? hint : h("small", { class: "hint" }, hint)) : null);
  // Typical empty spool for the chosen size: only a hint, the real value comes from manufacturer, catalogue or scale
  const tareHint = h("small", { class: "hint" });
  const showTare = () => {
    const [card, plastic] = (S.typicalTare || {})[String(Math.round(Number(f.net_weight.value)))] || [];
    const typical = [card ? t("cardboard ≈ {grams} g", { grams: card }) : "", plastic ? t("plastic ≈ {grams} g", { grams: plastic }) : ""].filter(Boolean).join(", ");
    tareHint.textContent = typical ? `${t("needed to weigh the rest")} · ${t("typical: {values}", { values: typical })}` : t("needed to weigh the rest");
  };
  f.net_weight.addEventListener("input", showTare);
  showTare();
  // Colour from a photo: the phone camera, a grey card beside the filament, two taps. The result is approximate
  // (light and camera change it) and AMPI ships no colour data – only a catalogue the user loads is compared.
  const measure = h("button", { class: "ghost", type: "button", onclick: () => measureColour((hex, name) => {
    colorsEd.set(hex.toLowerCase());
    if (name && !f.color_name.value.trim()) f.color_name.value = name;
  }) }, t("Measure colour"));
  const form = h("div", {},
    round ? h("p", { class: "notice info" }, t("Saved in this round: {count}. Next spool: photo of the label.", { count: round })) : null,
    sp ? null : h("fieldset", { class: "catalog" }, h("legend", {}, t("From a label photo or the catalogue (SpoolmanDB)")),
      h("div", { class: "row" }, photoButton, photo, h("small", { class: "hint" }, t("The photo goes to your AI provider and is not stored."))),
      sp ? null : nfcRow, h("div", { class: "row" }, query, download), catalogInfo, hits),
    sp ? nfcRow : null,
    h("div", { class: "row" }, measure, h("small", { class: "hint" }, t("with the phone camera and a grey card"))),
    h("div", { class: "fields" },
      row(t("Name"), f.name), row(t("Manufacturer"), f.vendor), row(t("Material"), f.material),
      h("div", { class: "field" }, labeledField(t("Colour"), colorsEd.el)), row(t("Colour name"), f.color_name), row(t("Diameter (mm)"), f.diameter),
      row(t("Density (g/cm³)"), f.density), row(t("Spool size: filament when full (g)"), f.net_weight, t("250 g to 10 kg, or any value")),
      row(t("Empty spool (g)"), f.spool_weight, tareHint),
      row(t("Filament left (g)"), f.remaining, t("empty = full; for a started spool enter an estimate or use “Weigh the rest” later")),
      row(t("Price of the spool"), h("div", { class: "row price-row" }, f.price, f.price_currency), t("what you paid; empty = the price list")),
      row(t("In printer"), slot), row(t("Note"), f.notes)),
    sizes);
  dialog = spoolDialog(sp ? t("Edit spool") : t("Add spool"), form, async () => {
    const [printer_id, slotId] = slot.value ? slot.value.split("|") : ["", ""];
    const body = { name: f.name.value, vendor: f.vendor.value, material: f.material.value, ...colorsEd.value(),
      color_name: f.color_name.value, diameter: f.diameter.value, density: f.density.value, net_weight: f.net_weight.value,
      spool_weight: f.spool_weight.value, remaining: f.remaining.value === "" ? (sp ? sp.remaining : "") : f.remaining.value,
      printer_id, slot: slotId, notes: f.notes.value, price: f.price.value, price_currency: f.price_currency.value, source };
    return !!(await spoolCall(sp ? `/api/spools/${sp.id}` : "/api/spools", sp ? "PUT" : "POST", body));
  }, null, sp ? null : () => editSpool(null, round + 1));
  // Browsers only open the camera from a tap, so the next round focuses the photo button instead of opening it
  if (round) setTimeout(() => photoButton.focus(), 50);
}

/* ---------- Which spool is it? ----------
   A spool without an RFID tag went into an AMS slot (spool_watch.py): AMPI asks which library spool it is. The spool
   that came out of the slot comes first, then those of the same material, those not in a printer and the closest
   colour. "Later" (or Esc) leaves the question on the printer card for this tab. */
let spoolOpen = null;                    // { key, dialog } of the question shown right now
const spoolLater = new Set();            // questions put off in this tab
const questionKey = (q) => `${q.printer_id}|${q.slot}|${q.since}`;

function spoolAsk(s, f) {
  const q = S.spoolQuestions.find((x) => x.printer_id === s.id && String(x.slot) === String(f.slot));
  return q && S.access !== "read"
    ? h("button", { class: "pill warn", type: "button", onclick: () => spoolQuestion(q) }, t("Which spool?")) : null;
}

function askSpool() {
  if (spoolOpen || S.access === "read") return;
  const q = S.spoolQuestions.find((x) => !spoolLater.has(questionKey(x)));
  if (q) spoolQuestion(q);
}

const colorGap = (a, b) => {
  if (!a || !b || a.length !== 7 || b.length !== 7) return 999;
  return Math.max(...[1, 3, 5].map((i) => Math.abs(parseInt(a.slice(i, i + 2), 16) - parseInt(b.slice(i, i + 2), 16))));
};

async function spoolQuestion(q) {
  if (spoolOpen) return;
  const key = questionKey(q);
  const dialog = h("dialog", { class: "panel-dialog spool-dialog" });
  spoolOpen = { key, dialog };
  try {
    S.spools = (await api("/api/spools")).spools;
  } catch (e) {
    toast(e.message, "warn");
  }
  const rank = (sp) => [sp.id === q.previous ? 0 : 1, materialOf(sp) === (q.material || "").toUpperCase() ? 0 : 1,
    sp.printer_id ? 1 : 0, colorGap(sp.color, q.color)];
  const spools = [...(S.spools || [])].sort((a, b) => {
    const x = rank(a), y = rank(b);
    return x.reduce((d, value, i) => d || value - y[i], 0);
  });
  let answered = false;
  const answer = async (spoolId) => {
    try {
      await api("/api/spools/question", { method: "POST", body: { printer_id: q.printer_id, slot: q.slot, spool_id: spoolId } });
      answered = true;
      dialog.close();
      renderFilament();
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const hit = (sp) => h("button", { type: "button", class: "catalog-hit", onclick: () => answer(sp.id) },
    h("i", { class: "swatch", style: `background:${colorFill(sp) || "transparent"}` }),
    h("span", { class: "hit-name" }, sp.name),
    h("small", { class: "hit-meta muted" }, [sp.id === q.previous ? t("was in this slot before") : slotName(sp) || t("not in a printer"),
      `≈ ${fmtGrams(sp.remaining || 0)}`].join(" · ")));
  dialog.append(h("h3", {}, t("Spool changed: {printer} · {slot}", { printer: q.printer, slot: q.label })),
    h("p", {}, h("i", { class: "swatch", style: `background:${colorFill(q) || "transparent"}` }), " ",
      t("A spool without an RFID tag went into this slot. The printer reports {material}. Which spool from the filament library is it?", { material: q.material || "?" })),
    spools.length ? h("div", { class: "catalog-hits" }, spools.map(hit)) : h("p", { class: "muted" }, t("The filament library is still empty.")),
    h("menu", {},
      h("button", { class: "ghost", type: "button", onclick: () => dialog.close() }, t("Later")),
      h("button", { class: "ghost", type: "button", onclick: () => answer(null) }, t("Ignore")),
      h("button", { class: "primary", type: "button", onclick: () => {
        dialog.close();
        editSpool(null, 0, { material: q.material, color: q.color, colors: q.colors, color_type: q.color_type, printer_id: q.printer_id, slot: q.slot });
      } }, t("Add new spool"))));
  dialog.addEventListener("close", () => {
    if (!answered) spoolLater.add(key);    // the button on the printer card stays
    dialog.remove();
    spoolOpen = null;
    setTimeout(askSpool, 0);
  });
  document.body.append(dialog);
  dialog.showModal();
}

// Material and colour of a head or tray as the printer stores them: only its own materials, and its palette colours
// unless it takes any colour (any_color: Bambu AMS)
async function slotDialog(s, f) {
  let choices;
  try {
    choices = await api(`/api/printers/${encodeURIComponent(s.id)}/slots`);
  } catch (e) {
    return toast(e.message, "warn");
  }
  const slot = choices.slots.find((x) => x.slot === f.slot) || { material: "", color: "", spool: "" };
  let color = slot.color;
  const material = h("select", { "aria-label": t("Material") }, h("option", { value: "" }, t("choose …")),
    choices.materials.map((m) => h("option", { value: m, selected: m === slot.material }, m)));
  const swatches = h("div", { class: "pal-swatches", role: "radiogroup", "aria-label": t("Colour") }, choices.colors.map((c) =>
    h("button", { type: "button", class: "pal-swatch", role: "radio", "aria-checked": String(c.hex === color), title: c.name, "aria-label": c.name,
      style: `--sw:${c.hex}`, onclick: (e) => {
        color = c.hex;
        if (own) own.value = c.hex.toLowerCase();
        swatches.querySelectorAll(".pal-swatch").forEach((b) => b.setAttribute("aria-checked", String(b === e.currentTarget)));
      } })));
  const own = choices.any_color ? h("input", { type: "color", value: (color || "#ffffff").toLowerCase(), "aria-label": t("Other colour"),
    oninput: (e) => {
      color = e.target.value.toUpperCase();
      swatches.querySelectorAll(".pal-swatch").forEach((b) => b.setAttribute("aria-checked", "false"));
    } }) : null;
  const save = async () => {
    if (!material.value || !color) return toast(t("Choose a material and a colour."), "warn");
    $("#panel-dialog").close();
    toast(t("Entering it on the printer and reading it back …"));
    await PANEL.act("set_slot", { slot: f.slot, material: material.value, color })();
  };
  openPanelDialog(t("Filament at {slot}", { slot: f.label }), h("div", { class: "slot-form" },
    h("p", { class: "muted" }, slot.spool ? t("Proposed from the spool “{spool}” of the filament library.", { spool: slot.spool })
      : t("Proposed from what the printer shows now.")),
    h("label", {}, t("Material"), material),
    h("div", {}, h("small", {}, t("Colour")), swatches),
    own ? h("label", { class: "slot-own" }, t("Other colour"), own) : null,
    h("p", { class: "muted" }, choices.note || (choices.any_color
      ? t("The printer stores these materials with Bambu's generic profile and any colour, and confirms the change.")
      : t("The printer only stores its own materials and these {n} colours. AMPI checks afterwards whether it took them.", { n: choices.colors.length }))),
    h("div", { class: "row kp-actions" }, h("button", { type: "button", class: "primary", onclick: save }, t("Enter on the printer")))));
}
