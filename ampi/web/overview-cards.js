"use strict";

// Tapping a printer card opens it in Control; buttons, switches and the camera image keep their own job
function openControl(pid) {
  S.controlId = pid;
  localStorage.setItem("ampi-control", pid);
  switchTab("control");
  window.scrollTo({ top: 0 });
}
const OWN_TAP = "button, a, input, select, textarea, label, .camera-box, .light-bar, .add-camera";

// Status lamp: the signature of AMPI (Ampel = traffic light)
const lamp = (status) => h("span", { class: `lamp ${status}`, "aria-hidden": "true" });

// Preview of the running print (printers with can_thumbnail): fetched once per file, kept as a blob URL.
// The card is rebuilt with every update, so the image must not be fetched again each time.
const THUMBS = {};   // "printer|file" → blob URL; "" while loading or when the printer has none
function printThumb(s) {
  if (!s.can_thumbnail || !ACTIVE.includes(s.status) || !s.filename) return null;
  const key = `${s.id}|${s.filename}`;
  if (!(key in THUMBS)) {
    THUMBS[key] = "";
    api(`/api/printers/${encodeURIComponent(s.id)}/thumbnail`, { raw: true })
      .then((res) => res.blob())
      .then((blob) => {
        THUMBS[key] = URL.createObjectURL(blob);
        document.querySelectorAll(`img[data-thumb="${CSS.escape(key)}"]`).forEach((img) => { img.src = THUMBS[key]; img.hidden = false; });
      })
      .catch(() => setTimeout(() => { if (THUMBS[key] === "") delete THUMBS[key]; }, 30000));   // try again later
  }
  return h("img", { class: "job-thumb", "data-thumb": key, src: THUMBS[key] || null, hidden: !THUMBS[key], alt: t("Preview of the print") });
}

// The printer's error or status line, unless one of its alerts already shows that text (a Bambu error code comes as
// both: the error and the alert with its code, which would read twice on the card)
function cardNotice(s) {
  const shown = new Set((s.alerts || []).map((a) => a.text));
  if (s.error) return shown.has(s.error) ? null : h("div", { class: "notice bad" }, s.error);
  return s.message && !shown.has(s.message) ? h("div", { class: "notice" }, s.message) : null;
}

function buildCard(s) {
  const active = ACTIVE.includes(s.status);
  const showJob = s.filename && (active || s.status === "complete");
  const pct = s.progress !== null && s.progress !== undefined ? Math.round(s.progress * 100) : null;
  const open = (e) => {
    if (e.type === "keydown" && (e.key !== "Enter" || e.target !== e.currentTarget)) return;
    if (e.type === "click" && e.target.closest(OWN_TAP)) return;
    openControl(s.id);
  };
  return h("article", { class: `card plate openable status-${s.status}`, "data-id": s.id, tabindex: "0",
    "aria-label": t("{name}: open in Control", { name: s.name }), onclick: open, onkeydown: open },
    h("div", { class: "card-head" },
      h("h2", {}, lamp(s.status), h("span", {}, s.name)),
      h("span", { class: `badge ${s.status}` }, s.status_label)),
    cardNotice(s),
    (s.alerts || []).map((a) => h("div", { class: `notice ${a.level === "critical" ? "bad" : ""}`, title: a.code || "" }, a.text)),
    s.preheat ? h("div", { class: "notice info" }, preheatText(s.preheat)) : null,
    s.locked ? h("div", { class: "notice locked" }, lockedText(s)) : null,
    s.door_open ? h("div", { class: active ? "notice bad" : "notice" }, t("Door or lid is open.")) : null,
    queueLine(s),
    showJob ? h("div", { class: "file" }, printThumb(s), h("span", {}, shortFile(s.filename))) : null,
    pct !== null ? h("div", { class: `progress ${s.status === "printing" ? "running" : ""}` }, h("span", { style: `width:${pct}%` })) : null,
    showJob ? h("div", { class: "facts" },
      pct !== null ? h("span", {}, h("b", {}, `${pct} %`)) : null,
      active && s.remaining_s !== null ? h("span", {}, t("left"), " ", h("b", {}, fmtDur(s.remaining_s))) : null,
      active && s.remaining_s !== null ? h("span", {}, t("done at"), " ", h("b", {}, fmtClock(Date.now() + s.remaining_s * 1000))) : null,
      s.elapsed_s ? h("span", {}, t("printing for"), " ", h("b", {}, fmtDur(s.elapsed_s))) : null,
      s.layer !== null ? h("span", {}, t("layer"), " ", h("b", {}, `${s.layer}/${s.total_layers ?? "?"}`)) : null,
      s.active_tool ? h("span", {}, t("active:"), " ", h("b", {}, s.active_tool)) : null) : null,
    watchLine(s),
    s.heaters.length ? h("div", { class: "temps" }, s.heaters.map((x) =>
      h("div", { class: "temp" + (x.target ? " hot" : "") }, h("small", {}, x.label), h("strong", {}, fmtTemp(x.actual)),
        x.target ? h("em", {}, ` / ${Math.round(x.target)}°`) : null))) : null,
    s.filaments.length ? h("div", { class: "filaments" }, s.filaments.map((f) =>
      h("span", { class: "spool" + (f.present === false ? " empty" : ""), title: [f.vendor, f.material].filter(Boolean).join(" ") },
        h("i", { style: `background:${fillOf(f)}` }),
        `${f.label}: ${f.material || t("empty")}${f.remaining !== null && f.remaining !== undefined ? ` · ${f.remaining} %` : ""}`,
        // assigned spool of the filament library: rest in grams and as a bar
        f.spool ? h("b", { class: "spool-left", title: f.spool.name }, `≈ ${fmtGrams(f.spool.remaining)}`) : null,
        f.spool ? spoolBar(f.spool.remaining, f.spool.net_weight) : null,
        spoolAsk(s, f)))) : null,
    lightBar(s),
    s.camera && s.online ? cameraFor(s.id) : addCameraCard(s),
  );
}

// Where a camera mount can be found: AMPI itself never fetches these, the user clicks through
function mountSearchUrls(s) {
  const base = String(s.name || s.model || "").trim();
  if (!base) return null;
  const term = encodeURIComponent(`${base} camera mount`);
  return {
    printables: `https://www.printables.com/search/models?q=${term}`,
    makerworld: `https://makerworld.com/en/search/models?keyword=${term}`,
    thingiverse: `https://www.thingiverse.com/search?q=${term}`,
  };
}

// AI watcher: what the last image check of the running print saw (Settings → Image recognition)
const agoText = (ts) => {
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  return m < 1 ? t("just now") : t("{minutes} min ago", { minutes: m });
};
function watchLine(s) {
  const w = s.watch;
  if (!w) return null;
  const text = w.level === "wait" ? t("AI watcher: waiting for the first image check")
    : w.level === "warn" ? t("AI watcher: possible failure – {reason}", { reason: w.text || "?" })
      : w.level === "off" ? t("AI watcher: image not usable – {reason}", { reason: w.text || "?" })
        : w.text ? t("AI watcher: looks fine – {reason}", { reason: w.text }) : t("AI watcher: looks fine");
  return h("div", { class: `watch-line ${w.level}` }, icon("eye"), h("span", {}, text, w.time ? ` · ${agoText(w.time)}` : ""));
}

// Light switch right at the camera image: switch it and watch the picture change, without changing tabs
function lightBar(s) {
  if (!s.online || s.light === null || s.light === undefined) return null;
  const ctl = s.can_control !== false && S.access !== "read";
  const toggle = async (e) => {
    const btn = e.currentTarget;
    const on = btn.getAttribute("aria-checked") !== "true";
    btn.setAttribute("aria-checked", String(on));            // answer at once, the printer's state follows
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/action`, { method: "POST", body: { action: "set_light", params: { on } } });
      [800, 2500].forEach((ms) => setTimeout(() => refreshPrinterCams(s.id), ms));
    } catch (err) {
      btn.setAttribute("aria-checked", String(!on));
      toast(err.message, "warn");
    }
  };
  return h("div", { class: "light-bar" }, icon("bulb"), h("span", {}, t("Lighting")),
    h("button", { class: "switch", type: "button", role: "switch", "aria-checked": String(!!s.light),
      "aria-label": t("{name}: lighting", { name: s.name }), disabled: !ctl, onclick: toggle }));
}

function renderCards() {
  const box = $("#cards");
  const list = Object.values(S.states);
  if (!list.length) {
    box.replaceChildren(h("div", { class: "empty-state" },
      h("p", {}, t("No printer set up yet.")),
      h("button", { class: "primary", onclick: () => switchTab("settings") }, t("Add printer"))));
    return;
  }
  box.replaceChildren(...list.map(buildCard));
}

function updatePrinter(s) {
  const old = document.querySelector(`#cards .card[data-id="${CSS.escape(s.id)}"]`);
  if (old) old.replaceWith(buildCard(s));
  else renderCards();
  if (S.tab === "control" && currentControlId() === s.id) updateControl(s);
  syncCameraViews(s);
}
