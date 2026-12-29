"use strict";

/* ---------- G-code check ---------- */
const G = { file: null, report: null, busy: false, reportFile: null };   // reportFile: the local file the report is of
const VERDICT = { ok: ["No issues found", "ok"], warnung: ["Printable – review the warnings", "warn"], fehler: ["Do not print like this", "bad"] };
const LEVEL = { fehler: "Error", warnung: "Warning", hinweis: "Note" };
const COST_LABELS = { filament: "Filament", electricity: "Electricity", machine: "Machine (depreciation)", wear: "Wear parts", ai: "AI monitoring", failure: "Misprint allowance", labour: "Labour", packaging: "Packaging", shipping: "Shipping", setup: "Setup fee" };
const COST_SOURCES = { spool: "Spool price", list: "Price list", default: "Default price" };
const CURRENCY_CODES = ["EUR", "USD", "GBP", "CHF", "PLN", "CZK", "DKK", "SEK", "NOK", "JPY", "CAD", "AUD", "CNY"];   // = cost_presets.CURRENCIES
const PER_PIECE = ["filament", "electricity", "machine", "wear", "ai", "failure"];                                // = costs.PER_PIECE
const ROUND_STEPS = [0, 0.01, 0.05, 0.1, 0.5, 1, 5, 10];                                                             // = costs.ROUNDING_STEPS

// An amount in a currency, as the browser's language writes it (JPY without decimals); digits for small rates
function fmtMoney(amount, currency, digits) {
  const opts = { style: "currency", currency };
  if (digits !== undefined) Object.assign(opts, { minimumFractionDigits: 2, maximumFractionDigits: digits });
  try {
    return new Intl.NumberFormat(locale(), opts).format(amount ?? 0);
  } catch {
    return `${(amount ?? 0).toFixed(2)} ${currency}`;
  }
}

// A day such as "2026-12-16" as the browser's language writes it
const fmtDay = (iso) => (iso ? new Date(`${iso}T12:00:00`).toLocaleDateString(locale()) : "?");

// How a cost position came about, from the numbers the server sends with it; a per-piece position of several
// pieces ends with "× 3 pieces"
function costDetail(p, c) {
  const detail = costDetailOne(p, c.currency, c.positions.some((x) => x.key === "ai"));
  return c.quantity > 1 && PER_PIECE.includes(p.key) && detail ? `${detail} × ${t("{count} pieces", { count: c.quantity })}` : detail;
}

function costDetailOne(p, cur, withAi) {
  const num = (n) => (n ?? 0).toLocaleString(locale());
  switch (p.key) {
    case "filament": return t("{grams} g", { grams: num(p.grams) });
    case "electricity": return t("{watts} W × {hours} h × {rate}/kWh", { watts: num(p.watts), hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "machine": return t("{hours} h × {rate}/h", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "wear": return p.factor > 1
      ? t("{hours} h × {rate}/h × {factor} (abrasive filament)", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4), factor: num(p.factor) })
      : t("{hours} h × {rate}/h", { hours: num(p.hours), rate: fmtMoney(p.rate, cur, 4) });
    case "ai": return t("{checks} checks × {rate}", { checks: num(p.checks), rate: fmtMoney(p.rate, cur, 4) });
    case "failure": return withAi
      ? t("{pct} % of filament, energy, machine, wear and AI", { pct: num(p.pct) })
      : t("{pct} % of filament, energy, machine and wear", { pct: num(p.pct) });
    case "labour": return t("{minutes} min × {rate}/h", { minutes: num(p.minutes), rate: fmtMoney(p.rate, cur) });
    default: return "";
  }
}

// Print costs of the checked file (server: ampi/costs.py). Quantity, markup and the shown currency ask the server
// again with the same report; every price comes from Settings → Print costs.
function costCard(r) {
  if (!r.cost) return null;
  const c = r.cost;
  const cur = c.currency;
  const box = h("div", { class: "card cost-card" });
  const quantity = h("input", { type: "number", min: "1", step: "1", value: c.quantity });
  const markup = h("input", { type: "number", min: "0", step: "1", value: c.markup_pct });
  const currencies = (c.currencies || [c.settings_currency, cur]).filter((x, i, a) => x && a.indexOf(x) === i);
  const currency = h("select", {}, currencies.map((x) => h("option", { value: x, selected: x === cur }, x)));
  const again = async () => {
    try {
      r.cost = await api("/api/costs/estimate", { method: "POST", body: {
        report: { ...r, thumbnail: null, findings: [], settings: {} },
        quantity: Math.max(1, Number(quantity.value) || 1), currency: currency.value,
        overrides: { markup_pct: Math.max(0, Number(markup.value) || 0) } } });
      box.replaceWith(costCard(r));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  for (const el of [quantity, markup, currency]) el.addEventListener("change", again);

  const line = (label, detail, amount, cls = "") => h("tr", { class: cls },
    h("td", {}, label), h("td", { class: "muted" }, detail || ""), h("td", { class: "num" }, fmtMoney(amount, cur)));
  const rows = [
    ...c.positions.map((p) => line(t(COST_LABELS[p.key] || p.key), costDetail(p, c), p.amount)),
    line(t("Cost price"), "", c.cost, "sum"),
    line(t("Markup"), `${c.markup_pct.toLocaleString(locale())} %`, c.markup),
    c.minimum_applied ? line(t("Minimum price"), t("net, per order"), c.minimum) : null,
    line(t("Net"), "", c.net, "sum"),
    c.small_business ? null : line(t("VAT"), `${c.vat_pct.toLocaleString(locale())} %`, c.vat),
    line(t("Gross"), c.quantity > 1 ? t("{count} pieces", { count: c.quantity }) : "", c.gross, "total"),
    c.quantity > 1 ? line(t("per piece"), "", c.per_piece) : null,
  ].filter(Boolean);
  const filaments = c.filaments.map((f) => h("li", {},
    t("Filament {n}: {type} · {grams} g × {price}/kg ({source})", { n: f.index + 1, type: f.type || "?", grams: f.grams.toLocaleString(locale()), price: fmtMoney(f.per_kg, cur), source: t(COST_SOURCES[f.source] || f.source) })));
  box.replaceChildren(...[                 // replaceChildren would write a null as the text "null"
    h("div", { class: "card-head" }, h("h3", {}, t("Print costs")), h("span", { class: "cost-total" }, fmtMoney(c.gross, cur))),
    h("div", { class: "row cost-controls" },
      h("label", {}, h("span", {}, t("Quantity")), quantity),
      h("label", {}, h("span", {}, t("Markup (%)")), markup),
      h("label", {}, h("span", {}, t("Currency")), currency)),
    h("table", { class: "cost-table" }, h("tbody", {}, rows)),
    c.small_business ? h("p", { class: "hint" }, t("No VAT shown: small business (e.g. § 19 UStG).")) : null,
    filaments.length ? h("ul", { class: "cost-filaments hint" }, filaments) : null,
    c.slicer_cost ? h("p", { class: "hint" }, t("The slicer puts the filament at {amount} (in the currency of its filament profiles).", { amount: c.slicer_cost.toLocaleString(locale(), { minimumFractionDigits: 2 }) })) : null,
    cur !== c.settings_currency ? h("p", { class: "hint" }, t("Converted from {from} with the rates of {date}.", { from: c.settings_currency, date: fmtDay(c.rates_date) })) : null,
    c.notes.length ? h("ul", { class: "findings" }, c.notes.map((n) => h("li", { class: "hinweis" }, n))) : null,
    h("div", { class: "row" },
      h("small", { class: "hint" }, c.printer.custom ? t("Printer values: your own.") : t("Printer values: researched for {model}.", { model: c.printer.name || t("an unknown printer") })),
      h("button", { class: "plain", type: "button", onclick: () => openCostSettings() }, t("Edit prices")))].filter(Boolean));
  return box;
}

// Settings → Print costs, scrolled into view
function openCostSettings() {
  switchTab("settings");
  setTimeout(() => { const el = $("#settings-costs"); if (el) el.scrollIntoView({ behavior: "smooth" }); }, 300);
}

function renderGcodeInput() {
  const sel = $("#gcode-printer");
  const keep = sel.value || S.controlId || "";
  sel.replaceChildren(h("option", { value: "" }, t("no specific printer")),
    ...Object.values(S.states).map((s) => h("option", { value: s.id, selected: s.id === keep }, s.name)));
  $("#gcode-run").disabled = !G.file || G.busy;
}
function setGcodeFile(f) {
  G.file = f || null;
  $("#gcode-name").textContent = f ? `${f.name} · ${(f.size / 1048576).toFixed(1)} MB` : "";
  renderGcodeInput();
}
$("#gcode-file").addEventListener("change", (e) => setGcodeFile(e.target.files[0]));
{
  const zone = $("#tab-gcode");
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drop"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("drop"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("drop");
    if (e.dataTransfer.files[0]) setGcodeFile(e.dataTransfer.files[0]);
  });
}
$("#gcode-run").addEventListener("click", () => {
  if (!G.file) return;
  const printer = $("#gcode-printer").value;
  G.reportFile = G.file;
  runGcodeCheck(G.file.name, () => api(`/api/gcode/analyze?name=${encodeURIComponent(G.file.name)}&printer=${encodeURIComponent(printer)}`,
    { method: "POST", body: G.file }));
});
async function checkRemote(pid, file) {
  switchTab("gcode");
  $("#gcode-printer").value = pid;
  G.reportFile = { name: file, stored: true };   // on the printer: Bambu and the U1 print it from there
  await runGcodeCheck(file, () => api(`/api/printers/${encodeURIComponent(pid)}/files/analyze`, { method: "POST", body: { file } }));
}
async function runGcodeCheck(label, call) {
  G.busy = true;
  renderGcodeInput();
  $("#gcode-result").replaceChildren(h("div", { class: "card" }, h("p", { class: "muted" }, t("Checking {file} …", { file: shortFile(label) }))));
  try {
    G.report = await call();
    renderGcodeReport();
  } catch (e) {
    $("#gcode-result").replaceChildren(h("div", { class: "card" }, h("div", { class: "notice bad" }, e.message)));
  } finally {
    G.busy = false;
    renderGcodeInput();
  }
}

function renderGcodeReport() {
  const r = G.report;
  const [vText, vClass] = VERDICT[r.verdict] || [r.verdict, ""];
  const bed = [r.bed_temp !== null && r.bed_temp !== undefined ? `${Math.round(r.bed_temp)} °C` : "", r.bed_type].filter(Boolean).join(" · ");
  const facts = [
    [t("Slicer"), r.slicer], [t("Printer profile"), r.printer_profile || r.printer_model], [t("Print profile"), r.print_profile],
    [t("Plate"), r.plates.length > 1 ? t("{plate} of {count} (the first one is checked)", { plate: r.plate, count: r.plates.length }) : ""],
    [t("Print time"), r.time_s ? fmtDur(r.time_s) : ""],
    [t("Layers"), r.layers ? t("{layers} × {height} mm, first {first} mm", { layers: r.layers, height: r.layer_height ?? "?", first: r.first_layer_height ?? "?" }) : ""],
    [t("Height"), r.max_z ? `${r.max_z} mm` : ""], [t("Bed"), bed],
    [t("Supports"), r.support === null || r.support === undefined ? "" : r.support ? t("yes ({type})", { type: r.support_type || "?" }) : t("no")],
    [t("Infill, walls"), [r.infill, r.walls ? t("{count} walls", { count: r.walls }) : ""].filter(Boolean).join(" · ")],
    [t("Objects"), r.objects.length || ""], [t("Filament changes"), r.filament_changes || ""],
    [t("Purging and prime tower"), r.waste_g ? t("{waste} g of {total} g", { waste: r.waste_g, total: Math.round(r.tools.reduce((sum, x) => sum + (x.used_g || 0), 0) * 10) / 10 }) : ""],
    [t("Checked for"), r.target || t("no specific printer")],
    [t("Analysis"), t("{seconds} s, {lines} lines", { seconds: r.seconds, lines: r.lines.toLocaleString(locale()) })],
  ].filter(([, v]) => v !== "" && v !== null && v !== undefined);

  const tools = r.tools.map((x) => h("div", { class: "tool-row" },
    h("i", { class: "swatch", style: `background:${colorFill(x) || "transparent"}` }),
    h("b", {}, `${x.label}: ${x.type || "?"}`),
    h("span", { class: "muted" }, [x.vendor, x.profile].filter(Boolean).join(" · ")),
    h("span", {}, `${x.used_m} m · ${x.used_g ?? "?"} g`),
    x.waste_g ? h("span", { class: "muted" }, t("of which {grams} g purging and prime tower", { grams: x.waste_g })) : null,
    h("span", {}, x.temp_max !== null ? `${Math.round(x.temp_min)}${x.temp_min !== x.temp_max ? "–" + Math.round(x.temp_max) : ""} °C` : t("no temperature")),
    h("span", {}, x.flow_limit ? t("up to {flow} mm³/s (limit {limit})", { flow: x.flow_max, limit: x.flow_limit }) : t("up to {flow} mm³/s", { flow: x.flow_max }))));

  const review = h("div", { class: "review" });
  const reviewBtn = h("button", { class: "plain", type: "button" }, t("Ask the AI for a review"));
  reviewBtn.addEventListener("click", async () => {
    reviewBtn.disabled = true;
    review.replaceChildren(h("p", { class: "muted" }, t("The AI is reading the report … (a local model can take a minute)")));
    try {
      const res = await api("/api/gcode/review", { method: "POST", body: { ...r, thumbnail: null } });
      review.replaceChildren(h("div", { class: "review-text" }, res.text), h("small", { class: "via" }, t("AI: {provider}", { provider: res.provider })));
    } catch (e) {
      review.replaceChildren(h("div", { class: "notice bad" }, e.message));
    } finally {
      reviewBtn.disabled = false;
    }
  });

  $("#gcode-result").replaceChildren(...[h("div", { class: "card gcode-report" },
    h("div", { class: "card-head" }, h("h3", {}, shortFile(r.file)), h("span", { class: `verdict ${vClass}` }, t(vText))),
    h("div", { class: "gcode-top" },
      r.thumbnail ? h("img", { class: "thumb", src: r.thumbnail, alt: t("Slicer preview") }) : null,
      h("dl", { class: "facts-list" }, facts.map(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))]))),
    h("h4", {}, t("Findings")),
    r.findings.length
      ? h("ul", { class: "findings" }, r.findings.map((f) => h("li", { class: f.level }, h("b", {}, t(LEVEL[f.level] || f.level)), " ", f.text)))
      : h("p", {}, t("None – the file looks good.")),
    h("h4", {}, t("Filaments")),
    tools.length ? tools : h("p", { class: "muted" }, t("No extrusion found.")),
    h("div", { class: "row" }, reviewBtn), review), costCard(r), sendCard(r, G.reportFile)].filter(Boolean));   // never pass null
}

// Sends the checked file to the printer it was checked for and, if wanted, prints it. On a material station each
// filament of a .3mf goes to a chosen slot (the printer's own default: filament 1 → slot 1 …).
// file: the local file the report is of, or { name, stored: true } for a file on the printer. Bambu printers and the
// Snapmaker U1 get a card for a stored file (its start takes the AMS slots or the heads); the others print stored files
// with "Print" in the controls.
function sendCard(r, file) {
  const s = S.states[r.printer_id];
  const u1 = !!s && s.kind === "moonraker" && s.model === "u1";
  if (!s || !file || (file.stored && s.kind !== "bambu" && !u1)) return null;
  // Sending switched off on purpose (e.g. FlashForge until a firmware question is settled): say why instead
  if (!s.can_upload) return s.upload_note ? h("div", { class: "notice" }, s.upload_note) : null;
  const stored = !!file.stored;
  const is3mf = /\.3mf$/i.test(file.name);
  // FlashForge and Snapmaker U1: heads 1–4 (sent as numbers); Bambu: AMS trays and the external spool (slot ids).
  // The U1 prints G-code and takes the head assignment with the start; the others take it for sliced 3MF files only.
  // Other Klipper printers and RepRapFirmware print G-code as sliced: no choice, bed levelling is up to the slicer's
  // start G-code.
  const gcodeOnly = s.kind === "moonraker" || s.kind === "reprap";
  const asSliced = gcodeOnly && !u1;
  const heads = s.kind === "flashforge" || u1;
  const choosable = u1 ? !is3mf : !gcodeOnly && is3mf;
  const slots = heads ? (s.filaments || []).filter((f) => /^\d+$/.test(f.slot)) : (s.filaments || []);
  const valueOf = (f) => (heads ? String(Number(f.slot) + 1) : f.slot);
  const base = (m) => String(m || "").toUpperCase().split(/[\s_-]/)[0];
  const choice = {};
  // The head the slicer gave each filament (filament_map), else head n for filament n
  const ownHead = (tool) => (Number.isInteger(tool.head) && tool.head >= 0 ? tool.head : tool.index);
  const proposed = (tool) => (r.slot_proposal || {})[String(tool.index)] || (heads ? String(ownHead(tool) + 1) : "");
  const remapped = r.tools.filter((tool) => ownHead(tool) !== tool.index);
  const plain = u1 && is3mf
    ? t("The Snapmaker U1 prints G-code files: export the plate as .gcode in the slicer.")
    : gcodeOnly
    ? (is3mf ? t("This printer prints G-code files: export the plate as .gcode in the slicer.")
      : t("The printer prints the file as sliced: filament 1 with tool T0, filament 2 with T1 and so on. Bed levelling is part of the slicer's start G-code."))
    : !heads
    ? t("Bambu printers print sliced 3MF files: in Bambu Studio or OrcaSlicer, export the plate as a sliced file (.gcode.3mf).")
    : remapped.length
      ? t("Plain G-code: AMPI cannot send a head assignment. The slicer assigned: {list}. To choose the heads, send a .3mf file.",
        { list: remapped.map((tool) => t("{filament} → head {n}", { filament: tool.label, n: ownHead(tool) + 1 })).join(", ") })
      : t("Plain G-code: the printer prints filament 1 with head 1, filament 2 with head 2 and so on. To choose the heads, send a .3mf file.");
  const rows = !choosable
    ? [h("p", { class: "muted" }, plain)]
    : r.tools.map((tool) => {
      const want = proposed(tool);
      const fits = slots.some((f) => valueOf(f) === want);
      const sel = h("select", { "aria-label": heads ? t("Head for {filament}", { filament: tool.label }) : t("Slot for {filament}", { filament: tool.label }) },
        fits ? null : h("option", { value: "", selected: true }, heads ? t("choose a head") : t("choose a slot")),
        slots.map((f) => h("option", { value: valueOf(f), disabled: f.present === false, selected: valueOf(f) === want },
          `${f.label} · ${f.material || t("empty")}`)));
      const swatch = h("i", { class: "swatch" });
      const note = h("span", { class: "muted" });
      const update = () => {
        const f = slots.find((x) => valueOf(x) === sel.value);
        if (sel.value) choice[tool.index] = heads ? Number(sel.value) : sel.value;
        else delete choice[tool.index];
        swatch.style.background = f ? fillOf(f) : "transparent";
        note.textContent = !(f && tool.type && f.material && base(f.material) !== base(tool.type)) ? ""
          : heads ? t("Different material: the file expects {file}, the head holds {head}.", { file: tool.type, head: f.material })
            : t("Different material: the file expects {file}, the slot holds {slot}.", { file: tool.type, slot: f.material });
      };
      sel.addEventListener("change", update);
      update();
      return h("div", { class: "tool-row" }, h("i", { class: "swatch", style: `background:${colorFill(tool) || "transparent"}` }),
        h("b", {}, `${tool.label}: ${tool.type || "?"}`), h("span", {}, "→"), sel, swatch, note);
    });
  const startBox = h("input", { type: "checkbox", checked: true });
  const levelBox = h("input", { type: "checkbox", checked: true });     // measuring the bed is the safe default
  // The printer's own flow dynamics calibration at the start (U1, Bambu X1/A1 mini, Creator 5): off, as in the slicers,
  // because it makes every start a few minutes longer
  const flowBox = h("input", { type: "checkbox" });
  const flow = () => (s.can_flow_cali && flowBox.checked ? "1" : "0");
  const btn = h("button", { type: "button" });
  const caption = () => { btn.textContent = stored ? t("Print") : startBox.checked ? t("Send and print") : t("Send only"); };
  startBox.addEventListener("change", caption);
  caption();
  const ready = s.online && !["printing", "paused", "busy"].includes(s.status);
  const sendable = ready && (gcodeOnly ? !is3mf : is3mf || heads);   // Bambu: sliced 3MF only; Klipper, RRF: G-code
  btn.disabled = !sendable;
  const send = async (force) => {
    const pid = encodeURIComponent(r.printer_id);
    const q = new URLSearchParams({ name: file.name, start: startBox.checked ? "1" : "0", leveling: levelBox.checked ? "1" : "0",
      flow_cali: flow(), force: force ? "1" : "0", mapping: JSON.stringify(choosable ? choice : {}) });
    btn.disabled = true;
    toast(stored ? t("Checking the file before printing …") : t("Sending {file} to {printer} …", { file: shortFile(file.name), printer: s.name }));
    try {
      // A stored file: the same check and slot mapping as a sent one, started where it lies
      const res = stored
        ? await api(`/api/printers/${pid}/action`, { method: "POST", body: { action: "start_print",
          params: { file: file.name, mapping: choice, leveling: levelBox.checked, flow_cali: flow() === "1", force } } })
        : await api(`/api/printers/${pid}/send?${q}`, { method: "POST", body: file });
      toast(res.message);
    } catch (e) {
      if (e.code === "unchecked" && startBox.checked && !force
          && await confirmBox(t("AMPI could not check this file. Print it anyway?"), t("Print anyway"))) {
        return send(true);
      }
      if (e.code === "thermal_warning" && stored && !force
          && await confirmBox(`${e.message} ${t("Accept the thermal risk and continue?")}`, t("Accept and continue"))) {
        try {
          const res = await api(`/api/printers/${pid}/action`, { method: "POST", body: { action: "start_print",
            params: { file: file.name, mapping: choice, leveling: levelBox.checked, flow_cali: flow() === "1" },
            accept_thermal_risk: true } });
          toast(res.message);
          return;
        } catch (err) { toast(err.message, "warn"); }
      }
      // The check found errors: only a person can decide to print anyway
      if (e.code === "gcode_check" && (stored || startBox.checked) && !force
          && await confirmBox(`${e.message} ${t("Print anyway, without the check?")}`, t("Print anyway"))) {
        return send(true);
      }
      toast(e.message, "warn");
    } finally {
      btn.disabled = false;
    }
  };
  btn.addEventListener("click", async () => {
    const vars = { file: shortFile(file.name), printer: s.name };
    const ask = stored ? t("{name}: print “{file}” now?", { name: s.name, file: shortFile(file.name) })
      : startBox.checked ? t("Send {file} to {printer} and start the print?", vars) : t("Send {file} to {printer}?", vars);
    if (await confirmBox(ask, btn.textContent)) send(false);
  });
  // Print queue: the same file, head or slot choice, bed measuring and flow calibration, printed as often as wanted, one
  // plate at a time.
  // Allowed while the printer prints: the entry just waits for its turn.
  const copies = h("input", { type: "number", min: 1, max: 999, value: 1, class: "q-copies", "aria-label": t("Copies") });
  const reference = h("input", { type: "text", maxlength: 100, class: "q-reference", "aria-label": t("Reference"),
    placeholder: t("Reference, e.g. an order number (optional)") });
  const queueBtn = h("button", { type: "button", class: "plain", disabled: !(s.online && (gcodeOnly ? !is3mf : is3mf || heads)) }, t("Add to queue"));
  queueBtn.addEventListener("click", async () => {
    const q = new URLSearchParams({ name: file.name, copies: copies.value || "1", leveling: levelBox.checked ? "1" : "0",
      flow_cali: flow(), reference: reference.value, mapping: JSON.stringify(choosable ? choice : {}) });
    queueBtn.disabled = true;
    try {
      const res = await api(`/api/printers/${encodeURIComponent(r.printer_id)}/queue?${q}`, { method: "POST", body: file });
      toast(res.message);
    } catch (e) {
      toast(e.message, "warn");
    } finally {
      queueBtn.disabled = false;
    }
  });
  return h("div", { class: "card send-card" },
    h("h3", {}, stored ? t("Print from the storage of {printer}", { printer: s.name }) : t("Send to {printer}", { printer: s.name })),
    choosable && r.tools.length ? h("p", { class: "muted" }, heads ? t("Choose the head that prints each filament of the file.")
      : t("Choose the AMS slot or the external spool for each filament of the file.")) : null,
    rows,
    stored ? null : h("label", { class: "check" }, startBox, h("span", {}, t("Start the print right away"))),
    asSliced ? null : h("label", { class: "check" }, levelBox, h("span", {}, t("Measure the bed before printing"))),
    s.can_flow_cali ? h("label", { class: "check", title: t("The printer measures the pressure advance of each filament it prints; the start takes a few minutes longer.") },
      flowBox, h("span", {}, t("Calibrate the flow dynamics before printing"))) : null,
    ready ? null : h("div", { class: "notice" }, t("{printer} is not ready: it is printing, busy or offline.", { printer: s.name })),
    // Sending as a supervised test (FlashForge): what to watch for; the queue waits until the test is over
    s.upload_trial && s.upload_note ? h("div", { class: "notice" }, s.upload_note) : null,
    h("div", { class: "row" }, btn),
    stored || s.upload_trial ? null : h("div", { class: "queue-add" }, h("h4", { class: "dev-sub" }, t("Print queue")),
      h("div", { class: "row" }, h("label", { class: "q-count" }, h("span", {}, t("Copies")), copies), reference, queueBtn),
      h("small", { class: "muted" }, t("Queued copies print one after the other: after each print, clear the plate and press “Plate clear”."))));
}
