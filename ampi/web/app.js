"use strict";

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

/* ---------- Ampi, the little helper ----------
   One figure for two jobs: it leads through the setup assistant and it is the face of the AI assistant (chat, the
   round button, the side panel). Drawn from AMPI's logo, the three lamps of a printer's signal tower: the lit lamp,
   the eyes and the mouth show the mood – wave and ok green, think and warn yellow, bad red. */
const AMPI_LIT = { red: "#ff4b3e", yellow: "#ffb21a", green: "#5cff4e" };
const AMPI_DIM = { red: "#3d1a17", yellow: "#3a2e12", green: "#173a1a" };
const AMPI_MOUTH = { wave: "M61 49 Q70 56 79 49", ok: "M61 49 Q70 56 79 49", think: "M66 51 L74 51",
  warn: "M62 51 L78 51", bad: "M61 54 Q70 47 79 54" };
const AMPI_ARM = { fill: "none", stroke: "#5b646c", "stroke-width": 8, "stroke-linecap": "round" };

function ampiLabel(mood) {
  return { wave: t("Ampi waves"), ok: t("Ampi: all good"), think: t("Ampi is thinking"),
    warn: t("Ampi needs you for a moment"), bad: t("Ampi: something is wrong here") }[mood];
}

// face: only the head (chat, round button); label false: next to a text that already says what it shows
function ampiFigure(mood = "wave", size = 140, { face = false, label = true } = {}) {
  if (!AMPI_MOUTH[mood]) mood = "wave";
  const lamp = mood === "bad" ? "red" : mood === "warn" || mood === "think" ? "yellow" : "green";
  const glow = AMPI_LIT[lamp];
  const lampY = { red: 84, yellow: 116, green: 148 }[lamp];
  const think = mood === "think", wave = mood === "wave";
  const parts = [];
  if (!face) {
    parts.push(sv("ellipse", { cx: 70, cy: 212, rx: 48, ry: 8, fill: glow, opacity: 0.3 }),
      sv("path", { d: "M30 100 Q8 108 12 132", ...AMPI_ARM }), sv("circle", { cx: 12, cy: 134, r: 7, fill: "#8c9891" }),
      sv("g", { class: wave ? "ampi-arm waving" : "ampi-arm" },
        sv("path", { d: wave ? "M110 96 Q134 84 130 58" : "M110 100 Q132 108 128 132", ...AMPI_ARM }),
        sv("circle", { cx: wave ? 130 : 128, cy: wave ? 54 : 134, r: 7, fill: "#8c9891" })),
      sv("rect", { x: 54, y: 168, width: 32, height: 12, fill: "#3a4046" }),
      sv("polygon", { points: "54,180 86,180 81,192 59,192", fill: "#c39a3f", stroke: "#6e4e15", "stroke-width": 1.5 }),
      sv("polygon", { points: "59,192 81,192 70,207", fill: "#e7c56a", stroke: "#6e4e15", "stroke-width": 1.5 }));
  }
  parts.push(sv("rect", { x: 26, y: 12, width: 88, height: 160, rx: 26, fill: "#262b30", stroke: "#5b646c", "stroke-width": 3 }),
    sv("rect", { x: 38, y: 22, width: 64, height: 36, rx: 14, fill: "#0d100e", stroke: "#3b4249", "stroke-width": 2 }),
    sv("g", { class: "ampi-eyes" },
      sv("ellipse", { cx: 57, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow }),
      sv("ellipse", { cx: 83, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow })),
    sv("path", { d: AMPI_MOUTH[mood], fill: "none", stroke: glow, "stroke-width": 2.6, "stroke-linecap": "round" }));
  if (!face) {
    parts.push(sv("circle", { cx: 70, cy: lampY, r: 23, fill: glow, opacity: 0.2, class: "ampi-halo" }));
    for (const [name, y] of [["red", 84], ["yellow", 116], ["green", 148]]) {
      parts.push(sv("circle", { cx: 70, cy: y, r: 17, fill: "#121513" }),
        sv("circle", { cx: 70, cy: y, r: 12, fill: name === lamp ? AMPI_LIT[name] : AMPI_DIM[name],
          class: name === lamp ? "ampi-lit" : null }));
    }
    parts.push(sv("circle", { cx: 66, cy: lampY - 4, r: 3, fill: "#ffffff", opacity: 0.55 }));
  }
  const box = face ? [24, 8, 92, 56] : [0, 0, 140, 224];
  return sv("svg", { viewBox: box.join(" "), width: size, height: Math.round((size * box[3]) / box[2]),
    class: `ampi-fig ${mood}${face ? " face" : ""}`, focusable: "false", role: label ? "img" : null,
    "aria-label": label ? ampiLabel(mood) : null, "aria-hidden": label ? null : "true" }, ...parts);
}

// Ampi in the chat: thinking while an answer is on its way, unhappy after a failed one, content otherwise
function chatMood() {
  if (!$("#chat-busy").hidden) return "think";
  const last = S.chat[S.chat.length - 1];
  return last && last.role === "assistant" && last.ok === false ? "bad" : "ok";
}
function renderAmpiChat() {
  $("#drawer-ampi").replaceChildren(ampiFigure(chatMood(), 40, { face: true }));
}
$("#chat-ampi").replaceChildren(ampiFigure("think", 34, { face: true, label: false }));
$("#chat-fab .fab-face").replaceChildren(ampiFigure("ok", 44, { face: true, label: false }));

/* ---------- Setup assistant ----------
   Leads a newcomer through the setup in five steps, with Ampi explaining each: a short check of the computer (it
   installs ffmpeg where AMPI can), the printers in the home network, and which AI fits the computer. It opens by
   itself on a fresh AMPI (no printer yet) until it was finished or skipped, and any time under Settings → Setup.
   Everything it sets goes through /api/setup/*; the server checks each field again. */
const SETUP = { step: 0, reached: 0, check: null, checkError: "", found: null, searching: false, searchError: "",
  container: false, cards: {}, manual: null, jobs: {}, ai: null, aiBusy: "", aiError: "", aiResult: null,
  later: false, finished: false, usb: null, usbChecks: {} };
const setupDialog = $("#setup-dialog");
const setupLocal = () => ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const FFMPEG_FREE = /^(p1|a1)/;         // Bambu models whose camera sends JPEG frames (no ffmpeg needed)
const OLLAMA_URL = "http://127.0.0.1:11434/v1";
const BAMBU_SERIES = [["p1", "P1P / P1S"], ["a1", "A1"], ["a1mini", "A1 mini"], ["x1", "X1 / X1C / X1E"], ["p2", "P2S"],
  ["p3c", "P3C"], ["h2", "H2D / H2D Pro"], ["h2s", "H2S"], ["h2c", "H2C"], ["h3c", "H3C"]];
const setupStepLabel = (i) => [t("Welcome"), t("System"), t("Printers"), t("AI"), t("Finished")][i];

function maybeOpenSetup() {
  if (S.client.setup_open && S.access !== "read" && !SETUP.later && !setupDialog.open
    && !document.querySelector("dialog[open]")) openSetup();
}

function openSetup(fresh = false) {
  if (S.access === "read") return;
  if (fresh) {
    Object.assign(SETUP, { step: 0, reached: 0, cards: {}, manual: null, ai: null, aiError: "", aiResult: null,
      finished: false });
  } else if (!setupDialog.open) {
    SETUP.step = Math.min(4, Math.max(0, Number(localStorage.getItem("ampi-setup-step")) || 0));
    SETUP.reached = Math.max(SETUP.reached, SETUP.step);
  }
  if (!setupDialog.open) setupDialog.showModal();
  renderSetup();
  loadSetupCheck();
  if (!SETUP.searching) setupSearch();
}

// "Continue later": the step is kept, the assistant opens again at the next visit while nothing is set up
function closeSetup() {
  SETUP.later = true;
  if (setupDialog.open) setupDialog.close();
}
setupDialog.addEventListener("cancel", (e) => {
  e.preventDefault();
  closeSetup();
});

async function finishSetup(skipped) {
  SETUP.finished = true;
  localStorage.removeItem("ampi-setup-step");
  try {
    await api("/api/setup/finish", { method: "POST", body: { skipped } });
  } catch (e) {
    toast(e.message, "warn");
  }
}

async function setupSkip() {
  await finishSetup(true);
  closeSetup();
}

function setupGo(step) {
  SETUP.step = Math.max(0, Math.min(4, step));
  SETUP.reached = Math.max(SETUP.reached, SETUP.step);
  localStorage.setItem("ampi-setup-step", String(SETUP.step));
  if (SETUP.step === 4 && !SETUP.finished) finishSetup(false);      // done: it no longer opens by itself
  renderSetup(true);
  if (SETUP.step === 1 || SETUP.step === 3) loadSetupCheck();       // fresh figures: something may be installed now
}

async function setupLanguage(lang) {
  try {
    const client = await api("/api/language", { method: "POST", body: { language: lang } });
    S.client = client;
    await setLanguage(client.language || lang);
  } catch (e) {
    toast(e.message, "warn");
  }
  renderSetup();
}

async function loadSetupCheck() {
  const models = (SETUP.found || []).filter((f) => f.type === "bambu" && f.model).map((f) => f.model);
  try {
    SETUP.check = await api(`/api/setup/check?models=${encodeURIComponent(models.join(","))}`);
    SETUP.checkError = "";
    for (const job of SETUP.check.jobs || []) {
      if (job.state === "running" && !SETUP.jobs[job.what]) {
        SETUP.jobs[job.what] = job;
        waitSetupJob(job.what);
      }
    }
  } catch (e) {
    SETUP.checkError = e.message;
  }
  renderSetup();
}

async function setupSearch() {
  SETUP.searching = true;
  SETUP.searchError = "";
  renderSetup();
  try {
    const r = await api("/api/setup/discover", { method: "POST", body: {} });
    SETUP.found = r.printers || [];
    SETUP.container = !!r.container;
    SETUP.usb = r.usb || null;
    SETUP.usbChecks = {};                // a port found anew may be another board: no old result for it
  } catch (e) {
    SETUP.searchError = e.message;
    SETUP.found = SETUP.found || [];
  }
  SETUP.searching = false;
  renderSetup();
  if (SETUP.found.some((f) => f.type === "bambu" && f.model)) loadSetupCheck();   // ffmpeg: which camera needs it
}

// One installation: the server reports its progress as "setup_job" messages; the poll covers a lost connection
async function setupInstall(what, model = "") {
  try {
    SETUP.jobs[what] = (await api("/api/setup/install", { method: "POST", body: { what, model } })).job;
  } catch (e) {
    SETUP.jobs[what] = { what, state: "failed", message: e.message, percent: null };
  }
  renderSetup();
  return waitSetupJob(what);
}
async function waitSetupJob(what) {
  while (SETUP.jobs[what] && SETUP.jobs[what].state === "running" && setupDialog.open) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    try {
      const mine = (await api("/api/setup/jobs")).jobs.filter((j) => j.what === what).pop();
      if (mine && SETUP.jobs[what] && mine.id === SETUP.jobs[what].id) setupJobChanged(mine);
    } catch {
      // AMPI out of reach for a moment: the next poll tries again
    }
  }
  const job = SETUP.jobs[what];
  if (job && job.state === "done" && what === "ffmpeg") loadSetupCheck();
  return job;
}
// A job's news: a new state draws the page again, plain progress only moves its bar (an input keeps its focus)
function setupJobChanged(job) {
  const before = SETUP.jobs[job.what];
  if (before && before.id && before.id !== job.id) return;       // an older job of the same kind
  SETUP.jobs[job.what] = job;
  if (!setupDialog.open) return;
  const bar = setupDialog.querySelector(`[data-job="${job.what}"]`);
  if (!before || before.state !== job.state || !bar) return renderSetup();
  bar.querySelector(".setup-bar > div").style.width = `${job.percent ?? 0}%`;
  bar.classList.toggle("indeterminate", job.percent === null || job.percent === undefined);
  const text = bar.querySelector(".setup-job-text");
  if (text) text.textContent = setupJobText(job);
}
const setupJobText = (job) => [job.percent !== null && job.percent !== undefined ? `${job.percent} %` : "",
  job.message || ""].filter(Boolean).join(" · ");

/* -- Drawing -- */
function setupIcon(kind, size = 26) {
  const parts = {
    ok: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M7.5 12.5l3 3 6-6.5" })],
    warn: [sv("path", { d: "M12 3l10 18H2z" }), sv("path", { d: "M12 10v5" }), sv("path", { d: "M12 18h.01" })],
    busy: [sv("circle", { cx: 12, cy: 12, r: 10, "stroke-dasharray": "4 3" }), sv("path", { d: "M12 7v5l3 2" })],
    info: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M12 11v6" }), sv("path", { d: "M12 7.5h.01" })],
    bad: [sv("circle", { cx: 12, cy: 12, r: 10 }), sv("path", { d: "M15 9l-6 6M9 9l6 6" })],
    check: [sv("path", { d: "M5 12.5l4.5 4.5L19 7" })],
    printer: [sv("rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }), sv("path", { d: "M3 8h18" }),
      sv("path", { d: "M10 8v4l2 2 2-2V8" }), sv("path", { d: "M7 18h10" })],
  }[kind];
  return sv("svg", { viewBox: "0 0 24 24", width: size, height: size, class: `setup-ico ${kind}`, "aria-hidden": "true",
    fill: "none", stroke: "currentColor", "stroke-width": kind === "printer" ? 1.6 : kind === "check" ? 2.6 : 2,
    "stroke-linecap": "round", "stroke-linejoin": "round" }, ...parts);
}

function renderSetup(newStep = false) {
  if (!setupDialog.open) return;
  const active = setupDialog.contains(document.activeElement) ? document.activeElement : null;
  const keep = active && active.id && !newStep
    ? { id: active.id, start: active.selectionStart, end: active.selectionEnd } : null;
  if (!setupDialog.querySelector(".setup")) {
    setupDialog.replaceChildren(h("div", { class: "setup" },
      h("header", { class: "setup-head" }),
      h("div", { class: "setup-main" },
        h("aside", { class: "setup-aside" },
          h("div", { class: "setup-bubble" }, h("div", { class: "setup-bubble-name" }, "Ampi"),
            h("p", { class: "setup-say", "aria-live": "polite" })),
          h("div", { class: "setup-figure" })),
        h("section", { class: "setup-panel", "aria-labelledby": "setup-title" }))));
  }
  const [mood, say] = setupSay();
  setupDialog.querySelector(".setup-head").replaceChildren(...setupHeader());
  const sayEl = setupDialog.querySelector(".setup-say");
  if (sayEl.textContent !== say) sayEl.textContent = say;
  const fig = setupDialog.querySelector(".setup-figure");
  if (fig.dataset.mood !== mood || fig.dataset.lang !== I18N.lang) {
    fig.replaceChildren(ampiFigure(mood, 150));
    fig.dataset.mood = mood;
    fig.dataset.lang = I18N.lang;
  }
  const panel = setupDialog.querySelector(".setup-panel");
  // replaceChildren() would write an empty entry as the text "null": only what h() would keep goes in
  const body = [setupWelcome, setupSystem, setupPrinters, setupAi, setupDone][SETUP.step]().flat(Infinity)
    .filter((kid) => kid !== null && kid !== undefined && kid !== false);
  panel.replaceChildren(h("div", { class: "setup-count" }, t("Step {n} of 5", { n: SETUP.step + 1 })), ...body);
  if (newStep) {
    setupDialog.scrollTop = 0;
    const title = $("#setup-title");
    if (title) title.focus({ preventScroll: true });
  } else if (keep) {
    const el = document.getElementById(keep.id);
    if (el) {
      el.focus({ preventScroll: true });
      try {
        el.setSelectionRange(keep.start, keep.end);
      } catch {
        // not a text field
      }
    }
  }
}

function setupHeader() {
  return [
    h("div", { class: "setup-brand" }, h("span", { class: "setup-word" }, "AMPI"), h("span", { class: "muted" }, t("Setup"))),
    h("nav", { class: "setup-steps", "aria-label": t("Steps of the setup") }, [0, 1, 2, 3, 4].map((i) => [
      i ? h("span", { class: "setup-line", "aria-hidden": "true" }) : null,
      h("button", { type: "button", class: `setup-stepbtn${i < SETUP.step ? " done" : i === SETUP.step ? " current" : ""}`,
        disabled: i > SETUP.reached || !!SETUP.aiBusy, "aria-current": i === SETUP.step ? "step" : null,
        onclick: () => setupGo(i) },
      h("span", { class: "setup-dot" }, i < SETUP.step ? setupIcon("check", 16) : String(i + 1)), setupStepLabel(i))])),
    h("button", { type: "button", class: "ghost setup-later", onclick: closeSetup }, t("Continue later")),
  ];
}

const setupTitle = (text) => h("h1", { id: "setup-title", tabindex: "-1" }, text);
const setupLead = (text) => h("p", { class: "setup-lead" }, text);

function setupNav(step, { next, label, disabled = false } = {}) {
  return h("div", { class: "setup-foot" },
    h("button", { type: "button", class: "plain setup-back", disabled: !!SETUP.aiBusy, onclick: () => setupGo(step - 1) },
      t("Back")),
    h("button", { type: "button", class: "primary setup-next", disabled, onclick: next || (() => setupGo(step + 1)) },
      label || t("Next")));
}

// Copies text; without a clipboard (plain http from another computer) it selects the node that shows it instead
async function copyText(text, node, button, label = t("Copy")) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const range = document.createRange();
    range.selectNodeContents(node);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("copy");
  }
  button.textContent = t("Copied");
  setTimeout(() => (button.textContent = label), 2000);
}

// A command to copy, for what AMPI cannot install itself (Linux needs the admin password)
function setupCommand(command) {
  const code = h("code", {}, command);
  const copy = h("button", { type: "button", class: "plain", onclick: () => copyText(command, code, copy) }, t("Copy"));
  return h("div", { class: "setup-command" }, code, copy);
}

// One line of the check: its sign, what it is, the details and anything below them, and on the right a word or a button
function setupRow(kind, title, detail, side, below = []) {
  return h("div", { class: `setup-row ${kind}` }, setupIcon(kind),
    h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, title),
      detail ? h("div", { class: "setup-row-detail" }, detail) : null, below),
    side ? h("div", { class: "setup-row-side" }, side) : null);
}

function setupProgress(job) {
  const unknown = job.percent === null || job.percent === undefined;
  return h("div", { class: `setup-job${unknown ? " indeterminate" : ""}`, "data-job": job.what },
    h("div", { class: "setup-bar" }, h("div", { style: `width:${unknown ? 0 : job.percent}%` })),
    h("div", { class: "setup-job-text" }, setupJobText(job)));
}

// The Bambu printer found in the network whose camera needs ffmpeg, as the ffmpeg row and Ampi name it
function setupCameraPrinter() {
  const f = (SETUP.found || []).find((p) => p.type === "bambu" && p.model && !FFMPEG_FREE.test(p.model));
  return f ? f.product || f.name : "";
}

/* -- Step 1: welcome -- */
function setupWelcome() {
  const item = (n, strong, rest) => h("li", {}, h("span", { class: "setup-num" }, String(n)),
    h("span", {}, h("strong", {}, strong), " ", rest));
  const lang = (code, label) => h("button", { type: "button", class: "setup-pick", "aria-pressed": String(I18N.lang === code),
    onclick: () => setupLanguage(code) }, label);
  return [
    setupTitle(t("Welcome to AMPI")),
    setupLead(t("Ampi sets everything up with you. It only takes a few minutes, and you do not need to know your way around.")),
    h("ol", { class: "setup-list" },
      item(1, t("Check the computer"), t("and install what is missing, where possible")),
      item(2, t("Find printers"), t("in your home network")),
      item(3, t("Choose the AI:"), t("on your computer or with ChatGPT"))),
    h("div", { class: "setup-lang" }, h("span", { class: "setup-lang-label" }, t("Language")),
      lang("de", "Deutsch"), lang("en", "English")),
    h("p", { class: "setup-small" }, t("You can stop at any time. Ampi remembers where you were.")),
    h("div", { class: "setup-foot" },
      h("button", { type: "button", class: "link setup-link", onclick: setupSkip }, t("I know my way around: skip the setup")),
      h("button", { type: "button", class: "primary setup-next", onclick: () => setupGo(1) }, t("Let’s go"))),
  ];
}

/* -- Step 2: system check -- */
function setupCheckRow(item) {
  const job = item.install ? SETUP.jobs[item.install] : null;
  if (job && job.state === "running") {
    return setupRow("busy", item.title, item.detail, t("Installing …"), [setupProgress(job)]);
  }
  if (item.status === "ok") return setupRow("ok", item.title, item.detail, t("Fine"));
  if (item.status === "info") {
    return setupRow("info", item.title, item.detail,
      item.id === "hardware" ? t("Important for the AI") : item.id === "ampi" ? t("Update available") : "");
  }
  let detail = item.detail;
  const cam = item.id === "ffmpeg" ? setupCameraPrinter() : "";
  if (cam) detail += ` ${t("In your network I saw a {name}.", { name: cam })}`;
  const extra = [];
  if (job && job.state === "failed") extra.push(h("p", { class: "setup-error" }, job.message));
  if (item.command && !(item.install && item.auto)) {
    extra.push(setupCommand(item.command),
      h("p", { class: "setup-small" }, t("Open a terminal, paste the command and enter your password. Then press “Check again”.")));
  }
  const side = item.install && item.auto
    ? h("button", { type: "button", class: item.status === "missing" ? "primary setup-act" : "plain setup-act",
      onclick: () => setupInstall(item.install) }, job && job.state === "failed" ? t("Try again") : t("Install it for me"))
    : item.status === "optional" ? t("Optional") : "";
  return setupRow(item.status === "missing" ? "warn" : "info", item.title, detail, side, extra);
}

function setupSystem() {
  const c = SETUP.check;
  const head = [setupTitle(t("A short system check")),
    setupLead(t("I checked your computer. If something is missing, I install it for you, where possible."))];
  if (!c) {
    return [...head, SETUP.checkError ? h("p", { class: "setup-error" }, SETUP.checkError)
      : h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))), setupNav(1)];
  }
  const rows = c.items.map(setupCheckRow);
  rows.splice(rows.length - 1, 0, setupRow("info", t("Speakers and microphone"),
    t("For voice control. You can set it up later."), t("Optional")));
  const commands = c.items.some((i) => i.install && !i.auto && i.command && i.status !== "ok");
  return [...head, h("div", { class: "setup-rows" }, rows),
    h("div", { class: "setup-under" },
      h("p", { class: "setup-small" }, t("What I cannot install myself, I explain to you step by step.")),
      commands ? h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again")) : null),
    setupNav(1)];
}

/* -- Step 3: printers -- */
function setupCardKey(f) {
  return f.serial || `${f.type}-${f.host}-${f.port || ""}`;
}

async function setupConnect(entry, card, rerender = renderSetup) {
  card.state = "busy";
  card.message = card.hint = "";
  rerender();
  try {
    const r = await api("/api/setup/printer", { method: "POST", body: { ...entry, access_code: card.code || "",
      model: card.model || entry.model || "" } });
    if (r.added) {
      card.state = "added";
      card.pairText = "";        // the pairing panel ("Adding the printer...") closes once it is added
      card.label = entry.product || entry.name || entry.host;
      if (card === SETUP.manual) {        // a printer entered by hand joins the list of found ones
        SETUP.found = [...(SETUP.found || []), { ...entry, name: entry.name || card.label, known: false }];
        SETUP.cards[setupCardKey(entry)] = { ...card };
        SETUP.manual = null;
      }
    } else {
      card.state = "failed";
      card.message = r.message || "";
      card.hint = r.hint || "";
      card.pairText = "";        // no stale "OctoPrint confirmed..." next to the failure
    }
  } catch (e) {
    card.state = "failed";
    card.message = e.message;
    card.pairText = "";
  }
  rerender();
}

async function setupOctoprintPair(f, card, rerender = renderSetup) {
  card.state = "busy"; card.message = card.hint = ""; card.pairCancel = false;
  card.pairText = t("Connect OctoPrint: confirm the request in OctoPrint, then this continues by itself.");
  rerender();
  try {
    const r = await api("/api/setup/octoprint/pair-start", { method: "POST",
      body: { host: f.host || "", port: f.port || 80, path: card.path ?? f.path ?? "", name: f.name || "" } });
    if (!r.ok || r.mode === "manual") {
      card.state = "manualkey"; card.message = r.message || "";
      card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
      rerender(); return;
    }
    card.pairToken = r.token; card.authDialog = r.auth_dialog || "";
    if (card.pairCancel) { setupOctoprintCancel(card, () => {}); return; }   // abandoned while the request was on its way
    rerender();
    for (let i = 0; i < 180 && !card.pairCancel; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (card.pairCancel) return;
      const p = await api("/api/setup/octoprint/pair-poll", { method: "POST", body: { token: r.token } });
      if (card.pairCancel) return;      // cancelled while this poll was in flight: neither add nor report "expired"
      if (p.state === "pending") continue;
      if (p.state === "granted") {
        card.pairText = t("OctoPrint confirmed. Adding the printer...");
        await setupConnect({ ...f, path: card.path ?? f.path ?? "", pairing_token: r.token }, card, rerender);
        return;
      }
      card.state = p.state === "expired" ? "failed" : "manualkey";
      card.message = p.state === "expired" ? t("Pairing expired: please start again.")
        : t("OctoPrint did not confirm. You can paste a key instead.");
      card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
      rerender(); return;
    }
    if (card.pairCancel) { card.state = "new"; card.pairText = ""; rerender(); return; }
    // loop exhausted: 180 pending polls without a decision - drop the stash and offer the manual key
    if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e) { /* already gone */ } card.pairToken = ""; }
    card.state = "manualkey"; card.message = t("Pairing expired: please start again.");
    card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
    rerender();
  } catch (e) {
    if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e2) { /* already gone */ } card.pairToken = ""; }
    card.state = "manualkey"; card.message = e.message;
    card.pairText = t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.");
    rerender();
  }
}

// A manual pairing the user walked away from (other type, form closed): stop its poll loop and withdraw the
// request, so a later grant in OctoPrint adds nothing
function setupDropPairing(card) {
  if (!card) return;
  card.pairCancel = true;
  if (card.pairToken) setupOctoprintCancel(card, () => {});
}

async function setupOctoprintCancel(card, rerender = renderSetup) {
  card.pairCancel = true;
  if (card.pairToken) { try { await api("/api/setup/octoprint/pair-cancel", { method: "POST", body: { token: card.pairToken } }); } catch (e) { /* already gone */ } }
  card.state = "new"; card.pairText = ""; card.pairToken = "";
  rerender();
}

function setupCodeFields(card, key, needModel, connect, needSerial = false) {
  const id = `setup-code-${key.replace(/[^A-Za-z0-9]/g, "")}`;
  const ready = () => card.code.length === 8 && !!card.model && (!needSerial || /^[A-Za-z0-9]{6,32}$/.test(card.serial || ""));
  const btn = h("button", { type: "button", class: "primary", disabled: !ready() || card.state === "busy", onclick: connect },
    t("Connect"));
  const input = h("input", { id, class: "setup-code", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
    maxlength: "8", value: card.code || "", oninput: (e) => {
      card.code = e.target.value.replace(/[^A-Za-z0-9]/g, "").slice(0, 8);
      e.target.value = card.code;
      btn.disabled = !ready();
    }, onkeydown: (e) => {
      if (e.key === "Enter" && ready()) connect();
    } });
  const model = needModel ? h("div", { class: "setup-field" }, h("label", { for: `${id}-model` }, t("Model series")),
    h("select", { id: `${id}-model`, onchange: (e) => {
      card.model = e.target.value;
      btn.disabled = !ready();
    } }, h("option", { value: "" }, t("– choose –")),
    BAMBU_SERIES.map(([v, label]) => h("option", { value: v, selected: card.model === v }, label)))) : null;
  // the printer did not tell its serial number in the search: the user reads it from the printer
  const serial = needSerial ? h("div", { class: "setup-field" }, h("label", { for: `${id}-serial` }, t("Serial number")),
    h("input", { id: `${id}-serial`, autocomplete: "off", autocapitalize: "off", spellcheck: "false", maxlength: "32",
      value: card.serial || "", oninput: (e) => {
        card.serial = e.target.value.replace(/[^A-Za-z0-9]/g, "").slice(0, 32);
        e.target.value = card.serial;
        btn.disabled = !ready();
      } })) : null;
  return h("div", { class: "setup-code-box" }, model, serial,
    h("div", { class: "setup-field" }, h("label", { for: id }, t("Access code (8 characters)")), input), btn,
    h("p", { class: "setup-small" }, t("The printer shows the code on its screen in the network settings. It stays on this computer.")));
}

// The one trust question for switching a building block on (ADR 0003 stage 2), shared by the settings toggle
// and the search card's enable button, so both entry points warn about exactly the same scope. `p` is the
// block as /api/plugins describes it ({name, mode, source}); a missing mode counts as in-process, the stronger
// warning. Level B containment comes from the same /api/plugins payload as in the settings page.
function switchOnQuestion(p) {
  const contained = ((S.plugins && S.plugins.isolation) || { level: "A" }).level === "B";
  return p.mode !== "process"
    ? t("Switch on “{name}”? Its code then runs inside AMPI, with AMPI's rights. Only switch on building blocks you trust.", { name: p.name })
    : contained
      ? t("Switch on “{name}”? It runs in its own process, and Landlock keeps it away from AMPI's data folder. Only switch on building blocks you trust.", { name: p.name })
      : t("Switch on “{name}”? It runs in its own process, but this system cannot contain it: it can still read AMPI's settings and access codes. Only switch on building blocks you trust.", { name: p.name });
}

function setupOtherCard(f) {
  // found in the network, but AMPI has no driver for it yet: shown so the user knows it was seen. When an
  // installed but switched-off building block lists this device's family, offer to switch it on (the existing
  // building-block route); the search only read its manifest, none of its code ran.
  const sub = [f.product && f.product !== f.name ? f.product : "", f.host, t("not supported yet")].filter(Boolean);
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, f.name || f.product), h("div", { class: "muted" }, sub.join(" · ")))];
  const suggestion = f.suggestion;
  if (suggestion && suggestion.id) {
    const enable = h("button", { type: "button", class: "plain setup-act", disabled: !!suggestion.enabled,
      onclick: async (ev) => {
        const btn = ev.currentTarget;
        // The same runtime-aware trust question as the settings toggle: look the block up in /api/plugins
        // (fetching it first if needed) so its mode/source decide the warning, not just its name.
        let plugin = ((S.plugins && S.plugins.plugins) || []).find((p) => p.id === suggestion.id);
        if (!plugin) {
          try { S.plugins = await api("/api/plugins"); plugin = ((S.plugins && S.plugins.plugins) || []).find((p) => p.id === suggestion.id); } catch (e) { /* fall back to the in-process warning below */ }
        }
        const question = switchOnQuestion(plugin || suggestion);
        if (!(await confirmBox(question, t("Switch on")))) return;
        btn.disabled = true;
        try {
          await api(`/api/plugins/${encodeURIComponent(suggestion.id)}`, { method: "PUT", body: { enabled: true } });
          try { S.plugins = await api("/api/plugins"); } catch (e) { /* the card still shows the switch worked */ }
          suggestion.enabled = true;
          renderSetup();                       // the card now says where the printer is added
        } catch (e) {
          btn.disabled = false;
          toast(e.message, "warn");
        }
      } }, suggestion.enabled ? t("Building block enabled") : t("Enable “{name}”", { name: suggestion.name }));
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("An installed building block can drive it: {name}", { name: suggestion.name }), " ", enable));
    // Discovery only marks its built-in families as supported, and the manual form of the assistant lists only
    // those: a printer of a building block is added in the settings, where the block's own fields are.
    if (suggestion.enabled) parts.push(h("p", { class: "setup-small setup-wide" },
      t("Now add the printer under Settings > Printers with “Add {name}” and the address {host}.", { name: suggestion.name, host: f.host || "" })));
  }
  return h("div", { class: "setup-card unsupported" }, ...parts);
}

// Plugged in by USB: a serial port is only a hint until the user presses "Check" (opening it restarts many boards)
async function setupUsbAddMarlin(p, result) {
  const st = SETUP.usbChecks[p.key] || {};
  st.busy = true;
  renderSetup();
  try {
    const r = await api("/api/setup/printer", { method: "POST", body: { type: "marlin", port: p.port,
      baud: result.baud || 115200, name: result.machine || result.firmware || "Marlin (USB)" } });
    st.busy = false;
    st.result = { ...result, added: !!r.added, exists: !!r.exists,
      message: r.added ? r.message : (r.message || result.message) };
  } catch (e) {
    st.busy = false;
    st.result = { ...result, added: false, message: e.message };
  }
  renderSetup();
}
function setupUsbCard(p) {
  const state = SETUP.usbChecks[p.key] || {};
  const hint = { adapter: t("USB serial adapter, maybe a printer board"), board: t("Probably a printer board"),
    printer: t("Prusa printer"), klipper: t("Board with Klipper firmware") }[p.kind] || t("USB serial device");
  const sub = [p.chip && p.chip !== p.name ? p.chip : "", p.port, hint].filter(Boolean).join(" · ");
  const setUp = !!(state.result && state.result.exists);      // a printer AMPI already has on this port: never opened
  const side = p.kind === "klipper" || setUp ? null : state.busy ? h("span", { class: "setup-wait" }, t("Checking …"))
    : h("button", { type: "button", class: "plain setup-act", onclick: () => setupUsbCheck(p) },
      state.result ? t("Check again") : t("Check"));
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, p.name || p.chip || p.port), h("div", { class: "muted" }, sub)), side];
  const note = p.kind === "klipper" ? t("AMPI talks to the computer that runs Klipper: set that up from the network list or by its address.")
    : state.result ? state.result.message : "";
  if (note) parts.push(h("p", { class: `${state.result && !state.result.ok && !setUp ? "setup-error" : "setup-small"} setup-wide` }, note));
  if (setUp) {
    parts.push(h("span", { class: "setup-connected setup-wide" }, setupIcon("check", 20), t("Set up")));
  } else if (state.result && state.result.ok && state.result.family === "marlin") {
    const baud = state.result.baud || 115200;
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("Add it as a Marlin printer on {port} at {baud} baud. Boards that reset when the port opens can end a print started from their display.",
        { port: p.port, baud })));
    parts.push(state.result.added
      ? h("span", { class: "setup-connected setup-wide" }, setupIcon("check", 20), t("Connected"))
      : h("button", { type: "button", class: "primary setup-wide", disabled: state.busy,
          onclick: () => setupUsbAddMarlin(p, state.result) }, t("Add as Marlin printer")));
  }
  return h("div", { class: "setup-card" }, ...parts);
}
async function setupUsbCheck(p) {
  if (!(await confirmBox(t("Opening {port} restarts many boards, and a print running from their SD card stops. Check it now?", { port: p.port }), t("Check")))) return;
  SETUP.usbChecks[p.key] = { busy: true };
  renderSetup();
  let result;
  try {
    result = await api("/api/setup/usb-check", { method: "POST", body: { key: p.key } });
  } catch (e) {
    result = { ok: false, message: e.message };
  }
  SETUP.usbChecks[p.key] = { busy: false, result };
  renderSetup();
}
function setupUsb() {
  const u = SETUP.usb;
  const serial = (u && u.serial) || [], cameras = (u && u.cameras) || [];
  if (SETUP.searching || (!serial.length && !cameras.length)) return null;
  return [h("p", { class: "setup-small setup-others" }, t("Plugged by USB into the computer AMPI runs on:")),
    serial.length ? h("div", { class: "setup-cards" }, serial.map(setupUsbCard)) : null,
    serial.some((p) => p.kind !== "klipper")
      ? h("p", { class: "setup-small" }, t("“Check” opens the port and asks the board which firmware it runs. Many boards restart when the port opens: do not check a printer that is printing."))
      : null,
    cameras.length ? h("p", { class: "setup-small" }, t("Cameras: {names}", { names: cameras.map((c) => c.name).join(", ") })) : null];
}

function setupPasswordField(card, key, connect, optional = false) {
  const id = `setup-password-${key.replace(/[^A-Za-z0-9]/g, "")}`;
  return h("div", { class: "setup-code-box" }, h("div", { class: "setup-field" },
    h("label", { for: id }, optional ? t("Password (optional)") : t("Password")),
    h("input", { id, type: "password", autocomplete: "off", maxlength: "64", value: card.password || "",
      oninput: (e) => { card.password = e.target.value; }, onkeydown: (e) => { if (e.key === "Enter") connect(); } })),
  h("button", { type: "button", class: "primary", disabled: card.state === "busy", onclick: connect }, t("Connect")),
  h("p", { class: "setup-small" }, t("The password set on the Duet with M551. It stays on this computer.")));
}

// A found printer with what setting it up needs. The setup assistant keeps its cards in SETUP.cards; the chat
// (propose_printer_setup) passes its own store, redraw and root.
function setupPrinterCard(f, { cards = SETUP.cards, rerender = renderSetup, root = setupDialog } = {}) {
  if (f.supported === false) return setupOtherCard(f);
  const key = setupCardKey(f);
  // the fields' ids: the setup dialog keeps its cards when closed, so a card in the chat gets ids of its own
  const fieldKey = root === setupDialog ? key : `chat${key}`;
  const card = cards[key] || (cards[key] = { state: f.known ? "known" : "new", code: "", password: "", username: "maker", path: f.path || "", apiKey: "",
    kind: f.type, model: f.type === "flashforge" ? "flashforge" : f.model || "" });
  const octo = f.type === "octoprint";
  const bambu = f.type === "bambu";
  const coded = bambu || f.type === "flashforge";         // these need the access code from the printer's screen
  const needSerial = coded && !f.serial;                  // the search did not bring the serial number along
  const duet = f.type === "reprap";
  const prusa = f.type === "prusalink";
  const locked = duet && f.password === true;             // a Duet with a password (rr_connect answered err 1)
  // a Duet that refused to connect (wrong guess, or no free session in the search) offers the password from now on
  if (duet && card.state === "failed") card.ask = true;
  const asks = coded || locked || (duet && !!card.ask) || prusa;
  // the product says what it is when the name is the owner's own (a host name such as "voron")
  const product = f.product && f.product !== f.name && !String(f.name || "").includes(f.product) ? f.product : "";
  const sub = card.state === "added" ? f.host : [product, f.host, card.state === "known" ? t("already set up")
    : octo ? t("Connect with OctoPrint") : coded ? t("needs the access code") : locked || prusa ? t("needs the password")
    : duet && f.password !== false ? "" : t("no password needed")].filter(Boolean).join(" · ");
  let side = null;
  if (card.state === "added" || card.state === "known") {
    side = h("span", { class: "setup-connected" }, setupIcon("check", 20), card.state === "added" ? t("Connected")
      : f.known_name || t("Set up"));
  } else if (card.state === "busy") {
    side = h("span", { class: "setup-wait" }, t("Connecting …"));
  } else if (card.state === "new" || (card.state === "failed" && !asks)) {
    side = h("button", { type: "button", class: "primary setup-act", onclick: () => {
      if (octo) return setupOctoprintPair(f, card, rerender);
      if (!asks) return setupConnect(f, card, rerender);
      card.state = "code";
      rerender();
      const field = root.querySelector(`#setup-${locked ? "password" : "code"}-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`);
      if (field) field.focus();
    } }, octo ? t("Connect with OctoPrint") : card.state === "failed" ? t("Try again") : t("Add"));
  }
  const parts = [setupIcon("printer", 34), h("div", { class: "setup-card-text" },
    h("div", { class: "setup-card-name" }, f.name || f.product), h("div", { class: "muted" }, sub)), side];
  if (card.state === "failed" && card.message) {
    parts.push(h("p", { class: "setup-error setup-wide" }, card.message, card.hint ? ` ${card.hint}` : ""));
  }
  const connect = () => setupConnect(prusa ? { ...f, username: card.username || "maker", password: card.password || "" }
    : duet ? { ...f, password: card.password || "" }
    : needSerial ? { ...f, serial: card.serial || "" } : f, card, rerender);
  if (prusa && ["code", "failed", "busy"].includes(card.state)) {
    const fid = `setup-prusa-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`;
    const pfield = (label, val, setter, attrs = {}) => h("div", { class: "setup-field" }, h("label", { for: `${fid}-${label}` }, label),
      h("input", { id: `${fid}-${label}`, value: val || "", autocomplete: "off", ...attrs, oninput: (e) => setter(e.target.value) }));
    parts.push(h("div", { class: "setup-wide" },
      pfield(t("User name"), card.username, (v) => { card.username = v; }, { placeholder: "maker" }),
      pfield(t("Password (shown on the printer)"), card.password, (v) => { card.password = v; }, { type: "password", maxlength: "64" }),
      h("button", { type: "button", class: "primary", disabled: card.state === "busy" || !card.password, onclick: connect }, t("Connect"))));
  }
  if (asks && !prusa && ["code", "failed", "busy"].includes(card.state)) {
    parts.push(h("div", { class: "setup-wide" }, duet ? setupPasswordField(card, fieldKey, connect, !locked)
      : setupCodeFields(card, fieldKey, bambu && !f.model, connect, needSerial)));
  }
  if (octo && (card.state === "busy" || card.state === "manualkey" || card.pairText) && card.state !== "failed") {
    const fid = `setup-octo-${fieldKey.replace(/[^A-Za-z0-9]/g, "")}`;
    const textField = (label, val, setter, attrs = {}) => h("div", { class: "setup-field" }, h("label", { for: `${fid}-${label}` }, label),
      h("input", { id: `${fid}-${label}`, value: val || "", autocomplete: "off", ...attrs,
        oninput: (e) => setter(e.target.value) }));
    const panel = [card.pairText ? h("p", { class: "setup-small" }, card.pairText) : null,
      card.state !== "busy" ? textField(t("Path (only if OctoPrint is behind a prefix, usually empty)"), card.path, (v) => { card.path = v; }) : null,
      card.authDialog && card.state === "busy" ? h("a", { class: "button plain setup-act", href: card.authDialog, target: "_blank", rel: "noopener" }, t("Confirm in OctoPrint")) : null,
      card.state === "busy" ? h("span", { class: "setup-wait" }, t("Waiting for OctoPrint to confirm...")) : null,
      card.state === "manualkey" ? [textField(t("API key"), card.apiKey, (v) => { card.apiKey = v; }, { type: "password" }),
        h("p", { class: "setup-small" }, t("In OctoPrint: Settings, then API Key -- paste it here. It stays on this computer.")),
        h("button", { type: "button", class: "primary setup-act", disabled: !card.apiKey,
          onclick: () => setupConnect({ ...f, path: card.path || "", api_key: card.apiKey }, card, rerender) }, t("Use your own API key instead"))] : null,
      card.state === "busy" && card.pairToken ? h("button", { type: "button", class: "plain setup-act",
        onclick: () => setupOctoprintCancel(card, rerender) }, t("Cancel")) : null];
    parts.push(h("div", { class: "setup-wide" }, panel));
  }
  if (bambu && card.state === "added") {
    parts.push(h("p", { class: "setup-small setup-wide" },
      t("Bambu Lab: monitoring works in cloud mode; control from AMPI needs LAN Only mode with developer mode.")));
  }
  return h("div", { class: `setup-card ${card.state}` }, parts);
}

function setupManualForm() {
  const m = SETUP.manual;
  const field = (label, key, attrs = {}) => {
    const id = `setup-manual-${key}`;
    return h("div", { class: "setup-field" }, h("label", { for: id }, label),
      h("input", { id, value: m[key] || "", autocomplete: "off", ...attrs, oninput: (e) => { m[key] = e.target.value.trim(); } }));
  };
  const types = [["moonraker", "Klipper / Moonraker"], ["bambu", "Bambu Lab (LAN)"],
    ["flashforge", "FlashForge Creator 5 (LAN)"], ["reprap", "RepRapFirmware (Duet)"], ["octoprint", "OctoPrint"], ["prusalink", "PrusaLink (Prusa)"]];
  const type = h("div", { class: "setup-field" }, h("label", { for: "setup-manual-type" }, t("Type")),
    h("select", { id: "setup-manual-type", onchange: (e) => {
      setupDropPairing(m);
      SETUP.manual = { ...m, type: e.target.value, state: "new", message: "", pairToken: "", pairText: "",
        pairCancel: false, authDialog: "" };
      renderSetup();
    } }, types.map(([v, label]) => h("option", { value: v, selected: m.type === v }, label))));
  const fields = [type, field(t("Name"), "name", { placeholder: t("optional") }),
    field(t("Address (IP or host name)"), "host", { placeholder: "192.168.1.50", inputmode: "url" })];
  if (m.type === "moonraker" || m.type === "reprap" || m.type === "octoprint" || m.type === "prusalink") fields.push(field(t("Port"), "port", { placeholder: "80", inputmode: "numeric" }));
  if (m.type === "prusalink") {
    fields.push(field(t("User name"), "username", { placeholder: "maker" }));
    fields.push(field(t("Password (shown on the printer)"), "password", { type: "password" }));
  }
  if (m.type === "octoprint") {
    fields.push(field(t("Path (only if OctoPrint is behind a prefix, usually empty)"), "path", { placeholder: "" }));
    fields.push(field(t("API key"), "apiKey", { type: "password" }));
  }
  if (m.type === "bambu" || m.type === "flashforge") fields.push(field(t("Serial number"), "serial"));
  if (m.type === "reprap") fields.push(field(t("Password (optional)"), "password", { type: "password" }));
  const connect = () => {
    if (m.type === "octoprint") {
      const entry = { type: "octoprint", host: m.host || "", port: m.port || 80, path: m.path || "", name: m.name || "", product: "OctoPrint" };
      if (m.apiKey) return setupConnect({ ...entry, api_key: m.apiKey }, m);
      m.path = m.path || "";
      return setupOctoprintPair(entry, m);
    }
    return setupConnect({ type: m.type, host: m.host || "", port: m.port || "", serial: m.serial || "",
      name: m.name || "", username: m.username || "maker", password: m.password || "" }, m);
  };
  const parts = [h("div", { class: "setup-manual-fields" }, fields)];
  if (m.type === "bambu" || m.type === "flashforge") {
    if (m.type === "flashforge") m.model = "flashforge";        // no series to choose: the code fields need one
    parts.push(setupCodeFields(m, "manual", m.type === "bambu", connect));
  } else {
    parts.push(h("button", { type: "button", class: "primary setup-act", disabled: m.state === "busy", onclick: connect },
      m.type === "octoprint" ? t("Connect with OctoPrint") : m.state === "busy" ? t("Connecting …") : t("Connect")));
    if (m.type === "octoprint" && m.pairText) parts.push(h("p", { class: "setup-small" }, m.pairText));
    if (m.type === "octoprint" && m.authDialog && m.state === "busy")
      parts.push(h("a", { class: "button plain setup-act", href: m.authDialog, target: "_blank", rel: "noopener" }, t("Confirm in OctoPrint")));
    if (m.type === "octoprint" && m.state === "busy" && m.pairToken)
      parts.push(h("button", { type: "button", class: "plain setup-act", onclick: () => setupOctoprintCancel(m) }, t("Cancel")));
    if (m.type === "octoprint" && m.state === "manualkey")
      parts.push(h("button", { type: "button", class: "plain setup-act", disabled: !m.apiKey,
        onclick: () => setupConnect({ type: "octoprint", host: m.host || "", port: m.port || 80, path: m.path || "", name: m.name || "", api_key: m.apiKey || "" }, m) }, t("Use your own API key instead")));
  }
  if (m.state === "failed" && m.message) parts.push(h("p", { class: "setup-error" }, m.message, m.hint ? ` ${m.hint}` : ""));
  return h("div", { class: "setup-card setup-manual" }, h("div", { class: "setup-card-name setup-wide" },
    t("Enter the printer by hand")), h("div", { class: "setup-wide" }, parts));
}

function setupPrinters() {
  const all = SETUP.found || [];
  const found = all.filter((f) => f.supported !== false);
  const others = all.filter((f) => f.supported === false);
  const fresh = found.filter((f) => !f.known).length;
  let lead;
  if (SETUP.searching) lead = t("I am searching your home network for printers …");
  else if (!all.length && SETUP.container) lead = t("AMPI runs in Docker and cannot search your home network from there. Enter your printer by hand.");
  else if (!found.length && others.length) lead = t("I searched your home network but found no printer AMPI can control yet.");
  else if (!found.length) lead = t("I searched your home network but found no printer.");
  else if (found.length === 1) lead = t("I searched your home network and found 1 printer.");
  else lead = t("I searched your home network and found {n} printers.", { n: found.length });
  return [
    setupTitle(t("Your printers")), setupLead(lead),
    SETUP.searching ? h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))) : null,
    SETUP.searchError ? h("p", { class: "setup-error" }, SETUP.searchError) : null,
    found.length ? h("div", { class: "setup-cards" }, found.map(setupPrinterCard)) : null,
    others.length && !SETUP.searching ? [h("p", { class: "setup-small setup-others" },
      t("Also in the network, not supported by AMPI yet:")), h("div", { class: "setup-cards" }, others.map(setupOtherCard))]
      : null,
    setupUsb(),
    h("div", { class: "setup-links" },
      h("button", { type: "button", class: "link setup-link", disabled: SETUP.searching, onclick: setupSearch }, t("Search once more")),
      h("button", { type: "button", class: "link setup-link", "aria-expanded": String(!!SETUP.manual), onclick: () => {
        if (SETUP.manual) setupDropPairing(SETUP.manual);
        SETUP.manual = SETUP.manual ? null : { type: "moonraker", state: "new", code: "", model: "" };
        renderSetup();
      } }, t("My printer is not listed"))),
    SETUP.manual ? setupManualForm() : null,
    !fresh && !found.length && !SETUP.searching && !SETUP.manual
      ? h("p", { class: "setup-small" }, t("Check that the printer is switched on and in the same network as this computer.")) : null,
    setupNav(2),
  ];
}

/* -- Step 4: AI -- */
const setupServer = () => ((SETUP.check && SETUP.check.ai.servers) || []).find((s) => s.models.length);
function setupLocalModel(server) {
  const wanted = SETUP.check.ai.model;
  // the offered model, else one that reads images and calls tools (qwen3-vl), else whatever the server has
  return server.models.find((m) => m === wanted) || server.models.find((m) => m.includes("qwen3-vl")) || server.models[0];
}

function setupAiNote() {
  const c = SETUP.check, ai = c.ai;
  const account = (c.accounts || [])[0];
  if (SETUP.aiBusy === "login") return [t("Waiting for the sign-in …")];
  if (!SETUP.ai) return [t("Your AI is already set up. Choose something only if you want to change it.")];
  if (SETUP.ai === "chatgpt") {
    if (account) return [t("You are already signed in as {email}. After “Next” I use this account.", { email: account.email || account.id })];
    return [setupLocal() ? t("After “Next” the OpenAI sign-in opens. You enter your password only there, never in AMPI.")
      : t("AMPI runs on another computer. Sign in on your own computer with “ampi auth chatgpt login --export chatgpt.json”, copy the file to the server and run “ampi auth chatgpt import chatgpt.json” there (see the README).")];
  }
  if (SETUP.ai === "local") {
    const server = setupServer();
    if (server) return [t("After “Next” I use {model} in {name}.", { model: setupLocalModel(server), name: server.name })];
    if (ai.disk_free_gb < ai.disk_gb) return [t("The model needs about {gb} GB of free disk space, but there is less. Free some space, then press “Check again”.", { gb: Math.round(ai.disk_gb) }),
      h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again"))];
    if (ai.ollama || ai.ollama_auto) {
      return [t("After “Next” I install the AI program and a suitable model ({model}, about {gb} GB). That takes a while, I show you the progress.",
        { model: ai.model, gb: Math.round(ai.model_gb) })];
    }
    return [t("Install Ollama with this command, then press “Check again”."), ai.ollama_command ? setupCommand(ai.ollama_command) : null,
      h("button", { type: "button", class: "link setup-link", onclick: loadSetupCheck }, t("Check again"))];
  }
  return [t("No problem. You can choose later under Settings → AI.")];
}

async function setupChatGPTSignIn() {
  const r = await api("/api/ai/chatgpt/login", { method: "POST", body: { profile: null } });
  window.open(r.url, "_blank", "noopener");
  for (let i = 0; i < 300 && setupDialog.open; i++) {             // the sign-in may take up to 10 minutes
    await new Promise((resolve) => setTimeout(resolve, 2000));
    let data;
    try {
      data = await api("/api/ai/chatgpt");
    } catch {
      continue;
    }
    const login = data.login || {};
    if (login.active) continue;
    if (login.error) throw new Error(login.error);
    const account = (data.profiles || []).find((p) => p.id === login.result);
    if (account && account.signed_in && account.plan_usage) return account;
    if (account && account.signed_in) throw new Error(t("Signed in, but plan usage was not allowed"));
    break;
  }
  throw new Error(t("The sign-in was not finished."));
}

async function setupAiNext() {
  const c = SETUP.check;
  if (!SETUP.ai) return setupGo(4);                                  // the AI that is set up stays
  SETUP.aiError = "";
  try {
    if (SETUP.ai === "later") {
      SETUP.aiBusy = "save";
      renderSetup();
      await api("/api/setup/ai", { method: "POST", body: { choice: "later" } });
      SETUP.aiResult = { choice: "later" };
    } else if (SETUP.ai === "chatgpt") {
      let account = (c.accounts || [])[0];
      if (!account && !setupLocal()) {
        SETUP.aiResult = { choice: "chatgpt", pending: true };      // signed in later with the CLI
      } else {
        if (!account) {
          SETUP.aiBusy = "login";
          renderSetup();
          account = await setupChatGPTSignIn();
        }
        SETUP.aiBusy = "save";
        renderSetup();
        await api("/api/setup/ai", { method: "POST", body: { choice: "chatgpt", profile: account.id } });
        SETUP.aiResult = { choice: "chatgpt", email: account.email || "" };
      }
    } else {
      let server = setupServer();
      if (!server) {
        SETUP.aiBusy = "ollama";
        const ollama = await setupInstall("ollama");
        if (!ollama || ollama.state !== "done") throw new Error((ollama && ollama.message) || t("The installation failed."));
        SETUP.aiBusy = "model";
        const model = await setupInstall("model", c.ai.model);
        if (!model || model.state !== "done") throw new Error((model && model.message) || t("The installation failed."));
        server = { name: "Ollama", base_url: OLLAMA_URL, models: [c.ai.model] };
      }
      SETUP.aiBusy = "save";
      renderSetup();
      const model = setupLocalModel(server);
      await api("/api/setup/ai", { method: "POST", body: { choice: "local", base_url: server.base_url, model } });
      SETUP.aiResult = { choice: "local", model };
    }
    SETUP.aiBusy = "";
    setupGo(4);
  } catch (e) {
    SETUP.aiBusy = "";
    SETUP.aiError = e.message;
    renderSetup();
  }
}

function setupAi() {
  const c = SETUP.check;
  const head = [setupTitle(t("Which AI should help you?")),
    setupLead(t("The AI answers your questions and looks at the camera image, for example whether a print is failing."))];
  if (!c) {
    return [...head, SETUP.checkError ? h("p", { class: "setup-error" }, SETUP.checkError)
      : h("div", { class: "setup-job indeterminate" }, h("div", { class: "setup-bar" }, h("div"))), setupNav(3)];
  }
  const ai = c.ai, hw = c.hardware;
  if (SETUP.ai === null) SETUP.ai = S.client.ai_ready ? "" : ai.recommended;
  const server = setupServer();
  const tiers = [t("Too weak"), t("Small model"), t("Large model")];
  const tier = { none: 0, slow: 1, small: 1, large: 2 }[ai.tier] ?? 0;
  const tierText = {
    none: t("There is too little memory for an AI on this computer. ChatGPT works anyway."),
    slow: t("A small model runs, but slowly: an answer takes a while, a camera image much longer."),
    small: t("A small model runs smoothly. A large one would need more graphics memory."),
    large: t("Even a large model runs smoothly."),
  }[ai.tier];
  const figure = (value, label) => h("div", {}, h("span", { class: "setup-figure-value" }, value), " ",
    h("span", { class: "muted" }, label));
  const hardware = h("div", { class: "setup-hw" },
    h("div", { class: "setup-hw-figs" }, h("div", { class: "setup-hw-title" }, t("Your computer")),
      figure(`${Math.round(hw.ram_gb)} GB`, t("memory")),
      figure(hw.gpu ? `${Math.round(hw.vram_gb)} GB` : "–", hw.unified ? t("shared with the graphics") : t("graphics card")),
      figure(String(hw.cores), t("processor cores"))),
    h("div", { class: "setup-meter", role: "img", "aria-label": t("Rating: {tier}", { tier: tiers[tier] }) },
      tiers.map((label, i) => h("div", { class: i === tier ? "on" : "" }, label))),
    h("p", { class: "setup-small" }, tierText));
  const options = [
    { id: "chatgpt", title: t("ChatGPT plan"),
      text: t("You have ChatGPT Plus or Pro? Sign in once, done. Best at reading camera images. Needs the internet.") },
    { id: "local", title: t("On this computer"), disabled: ai.tier === "none" && !server,
      text: server ? t("Free and without the internet. I found {name} on your computer.", { name: server.name })
        : t("Free and without the internet. Good for questions, weaker with camera images. I download everything for you.") },
    { id: "later", title: t("No AI for now"),
      text: t("AMPI watches and controls your printers without AI too. You can switch it on at any time.") },
  ].map((o) => h("button", { type: "button", class: "setup-option", "aria-pressed": String(SETUP.ai === o.id),
    disabled: o.disabled || !!SETUP.aiBusy, onclick: () => {
      SETUP.ai = SETUP.ai === o.id && S.client.ai_ready ? "" : o.id;
      SETUP.aiError = "";
      renderSetup();
    } },
  o.id === ai.recommended && !S.client.ai_ready ? h("span", { class: "setup-tag" }, t("Recommended for you")) : null,
  h("span", { class: "setup-option-title" }, o.title), h("span", { class: "setup-option-text" }, o.text)));
  const job = SETUP.jobs[SETUP.aiBusy];
  const blocked = SETUP.ai === "local" && !server && ((!ai.ollama && !ai.ollama_auto) || ai.disk_free_gb < ai.disk_gb);
  return [...head, hardware, h("div", { class: "setup-options" }, options),
    h("div", { class: "setup-note" }, setupAiNote()),
    job && job.state === "running" ? h("div", { class: "setup-row busy" }, setupIcon("busy"),
      h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, job.label), setupProgress(job))) : null,
    SETUP.aiError ? h("p", { class: "setup-error" }, SETUP.aiError) : null,
    h("button", { type: "button", class: "link setup-link", disabled: !!SETUP.aiBusy, onclick: () => {
      closeSetup();
      switchTab("settings");
      setTimeout(() => settingsScrollTo("settings-ai"), 300);
    } }, t("Use another provider with an API key (for experienced users)")),
    setupNav(3, { next: setupAiNext, disabled: !!SETUP.aiBusy || blocked,
      label: SETUP.aiBusy ? t("One moment …") : t("Next") })];
}

/* -- Step 5: done -- */
function setupDone() {
  const c = SETUP.check;
  const missing = c ? c.items.filter((i) => i.status === "missing") : [];
  const ffmpeg = SETUP.jobs.ffmpeg && SETUP.jobs.ffmpeg.state === "done";
  const added = Object.values(SETUP.cards).filter((card) => card.state === "added").map((card) => card.label);
  const printers = Object.keys(S.states).length;
  const r = SETUP.aiResult;
  let ai;
  if (r && r.choice === "chatgpt") {
    ai = r.pending ? [false, t("ChatGPT: the sign-in is still missing. Sign in as described under Settings → AI.")]
      : [true, r.email ? t("ChatGPT plan ({email})", { email: r.email }) : t("ChatGPT plan")];
  } else if (r && r.choice === "local") ai = [true, t("Local model: {model}", { model: r.model })];
  else if (r && r.choice === "later") ai = [false, t("Off. At any time under Settings → AI")];
  else ai = S.client.ai_ready ? [true, t("Set up and ready")] : [false, t("Not set up yet. At any time under Settings → AI")];
  const rows = [
    [t("Computer"), !missing.length, !missing.length ? (ffmpeg ? t("Checked, ffmpeg installed") : t("Checked, everything is there"))
      : t("Checked. Still missing: {list}", { list: missing.map((i) => i.title).join(", ") })],
    [t("Printers"), added.length > 0 || printers > 0, added.length ? t("{names} connected", { names: added.join(", ") })
      : printers ? t("{n} set up", { n: printers }) : t("None yet. You can add one at any time.")],
    [t("AI"), ai[0], ai[1]],
  ];
  const leave = (tab) => {
    closeSetup();
    switchTab(tab);
  };
  return [
    setupTitle(t("All set!")), setupLead(t("This is what you set up:")),
    h("div", { class: "setup-cards" }, rows.map(([title, ok, text]) => h("div", { class: "setup-row" },
      setupIcon(ok ? "ok" : "warn", 28), h("div", { class: "setup-row-text" }, h("div", { class: "setup-row-title" }, title),
        h("div", { class: "setup-row-detail" }, text))))),
    h("div", { class: "setup-done-actions" },
      h("button", { type: "button", class: "primary setup-next", onclick: () => leave("overview") }, t("To the overview")),
      S.client.ai_ready ? h("button", { type: "button", class: "plain setup-big", onclick: () => leave("assistant") },
        t("Ask Ampi something")) : null),
    h("p", { class: "setup-small" }, t("You find Ampi at any time under Settings → Setup, also when something is missing later.")),
    h("button", { type: "button", class: "link setup-link", onclick: () => openSetup(true) }, t("Start again from the beginning")),
  ];
}

/* -- What Ampi says -- */
function setupSay() {
  const s = SETUP.step, c = SETUP.check;
  if (s === 0) return ["wave", t("Hello, I am Ampi! I help you set everything up. I explain every step.")];
  if (s === 1) {
    if (!c) return SETUP.checkError ? ["bad", t("I cannot reach AMPI right now. Try again in a moment.")]
      : ["think", t("I am looking at your computer …")];
    const job = SETUP.jobs.ffmpeg;
    if (job && job.state === "running") return ["think", t("I am installing ffmpeg. One moment, you do not need to do anything.")];
    if (job && job.state === "failed") return ["bad", t("That did not work. I wrote down why, in red.")];
    const missing = c.items.filter((i) => i.status === "missing");
    const ff = missing.find((i) => i.id === "ffmpeg");
    if (ff && !ff.auto) return ["warn", t("Almost everything is fine! Only ffmpeg is missing. I cannot install it here myself, but I show you how.")];
    if (ff) {
      const cam = setupCameraPrinter();
      return ["warn", cam ? t("Almost everything is fine! Only ffmpeg is missing. With it I show you the camera image of your {name}. Shall I install it?", { name: cam })
        : t("Almost everything is fine! Only ffmpeg is missing. With it I show you the camera image of your Bambu printer. Shall I install it?")];
    }
    if (missing.length) return ["warn", t("Something needs your attention. Look at the yellow line.")];
    return ["ok", t("Great, your computer is ready. Now we look for your printers.")];
  }
  if (s === 2) {
    const cards = [...Object.values(SETUP.cards), ...(SETUP.manual ? [SETUP.manual] : [])];
    const found = (SETUP.found || []).filter((f) => f.supported !== false);
    const asking = cards.find((x) => x.state === "code");
    if (SETUP.searching) return ["think", t("I am searching your home network for printers …")];
    if (cards.some((x) => x.state === "busy")) return ["think", t("I am connecting to the printer …")];
    if (cards.some((x) => x.state === "failed")) return ["bad", t("I could not connect. Look at the note at the printer.")];
    if (asking && asking.kind === "reprap") return ["warn", t("This Duet has a password. Enter the one set with M551.")];
    if (asking && asking.kind === "flashforge") return ["warn", t("For FlashForge printers I need the access code. It is shown on the printer’s screen.")];
    if (asking) return ["warn", t("For Bambu printers I need the access code. It is shown on the printer’s screen.")];
    if (cards.some((x) => x.state === "added")) return ["ok", t("Connected! You can add another printer or go on.")];
    const fresh = found.filter((f) => !f.known).length;
    if (found.length && !fresh) return ["ok", t("Your printers are already set up. You can go on.")];
    if (fresh === 1) return ["wave", t("I found 1 printer. Tap “Add” next to your printer.")];
    if (fresh) return ["wave", t("I found {n} printers. Tap “Add” next to your printer.", { n: fresh })];
    if ((SETUP.found || []).length) return ["warn", t("I found no printer AMPI can control yet. You can enter yours by hand.")];
    return ["warn", t("I found no printer. Is it switched on and in the same network? You can also enter it by hand.")];
  }
  if (s === 3) {
    if (!c) return ["think", t("I am looking at your computer …")];
    if (SETUP.aiBusy === "ollama") return ["think", t("I am setting up the AI program. That takes a while, you do not need to do anything.")];
    if (SETUP.aiBusy === "model") return ["think", t("I am downloading the AI model. That takes a while, you do not need to do anything.")];
    if (SETUP.aiBusy === "login") return ["think", t("Sign in with OpenAI in the new window. I wait here.")];
    if (SETUP.aiError) return ["bad", t("That did not work. I wrote down below why.")];
    if (S.client.ai_ready && !SETUP.ai) return ["ok", t("Your AI already works. You can keep it or choose another one.")];
    return ["ok", t("I checked your computer and marked a recommendation for you. You can change it later at any time.")];
  }
  return ["wave", t("Done! If you need help, just ask me.")];
}

/* ---------- The phone: pairing and notifications (ADR 0006) ---------- */
const PUSH = { reg: null, info: null, sub: null, installPrompt: null };
const isIOS = () => /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isStandalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const needsAttention = (s) => s.status === "error" || s.status === "paused" || !!s.prompt
  || (s.alerts || []).some((a) => a.level === "critical");
const pushEventChoices = () => [["important", t("important events")], ["jobs", t("print jobs only")], ["all", t("all events")]];
window.addEventListener("beforeinstallprompt", (e) => {     // Chrome and Edge: "Install app" from AMPI's own button
  e.preventDefault();
  PUSH.installPrompt = e;
});

function deviceLabel() {
  const ua = navigator.userAgent;
  const device = /iPhone/.test(ua) ? "iPhone" : isIOS() ? "iPad" : /Android/.test(ua) ? "Android"
    : /Mac OS X/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : t("Device");
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome"
    : /Safari\//.test(ua) ? "Safari" : "";
  return browser && !isStandalone() ? `${device} · ${browser}` : device;
}

function urlB64ToBytes(text) {
  const b64 = (text + "=".repeat((4 - (text.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}
const sameBytes = (buf, bytes) => !!buf && buf.byteLength === bytes.length && new Uint8Array(buf).every((b, i) => b === bytes[i]);

async function registerServiceWorker() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) return null;
  try {
    PUSH.reg = await navigator.serviceWorker.register("/sw.js");
    PUSH.sub = PUSH.reg.pushManager ? await PUSH.reg.pushManager.getSubscription() : null;
  } catch {
    PUSH.reg = null;
  }
  return PUSH.reg;
}
if ("serviceWorker" in navigator) {
  // A notification tapped while AMPI is open: the service worker asks the page to show that printer
  navigator.serviceWorker.addEventListener("message", (e) => {
    if (e.data && e.data.type === "open-printer" && S.states[e.data.printer]) openControl(e.data.printer);
  });
}

// The app badge counts the printers that need someone, as the notifications do
function updateBadge() {
  if (!navigator.setAppBadge) return;
  const n = Object.values(S.states).filter(needsAttention).length;
  (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
}

// A phone opened from the QR code: #pair=CODE signs it in. After # the code never reaches a server or its log.
async function pairFromLink() {
  const m = /^#pair=([A-Za-z0-9-]{4,20})$/.exec(location.hash);
  if (!m) return false;
  history.replaceState(null, "", "/");
  try {
    const r = await api("/api/login", { method: "POST", body: { token: m[1] } });
    S.signIn = true;
    applyAccess(r.level);
    S.justPaired = true;
    return true;
  } catch (e) {
    toast(t("The code from the QR code did not work: {error}", { error: e.message }), "warn");
    return false;
  }
}

/* ---------- Signing in a screen from another device (ADR 0008) ---------- */
const SCREEN_SIGNIN = { id: "", pollTimer: null, tickTimer: null, ends: 0, polling: false };

function finishLogin(level, { paired = false } = {}) {
  S.signIn = true;
  S.justPaired = !!paired;
  applyAccess(level);
  screenSignInStop();
  $("#login-dialog").close();
  connect();
  switchTab(S.tab);
  openPendingSigninDialog();
}

function screenSignInIdle() {
  const start = $("#screen-signin-start");
  if (!start) return;
  start.hidden = false;
  $("#screen-signin-cancel").hidden = true;
  const qr = $("#screen-signin-qr");
  qr.hidden = true;
  qr.innerHTML = "";
  $("#screen-signin-line").hidden = true;
  $("#screen-signin-code").textContent = "";
  $("#screen-signin-status").textContent = "";
}

function screenSignInStop() {
  clearInterval(SCREEN_SIGNIN.pollTimer);
  clearInterval(SCREEN_SIGNIN.tickTimer);
  SCREEN_SIGNIN.pollTimer = null;
  SCREEN_SIGNIN.tickTimer = null;
  const id = SCREEN_SIGNIN.id;
  SCREEN_SIGNIN.id = "";
  return id;
}

async function screenSignInStart() {
  screenSignInStop();
  try {
    const r = await api("/api/signin-request", { method: "POST", body: { url: location.origin }, noLogin: true });
    SCREEN_SIGNIN.id = r.id;
    SCREEN_SIGNIN.ends = Date.now() + (r.expires_in || 0) * 1000;
    const qr = $("#screen-signin-qr");
    if (r.qr) {
      qr.innerHTML = r.qr;          // an SVG AMPI made itself
      qr.hidden = false;
    } else {
      qr.innerHTML = "";
      qr.hidden = true;
    }
    $("#screen-signin-code").textContent = r.code;
    $("#screen-signin-line").hidden = false;
    $("#screen-signin-start").hidden = true;
    $("#screen-signin-cancel").hidden = false;
    const status = $("#screen-signin-status");
    const tick = () => {
      const left = Math.max(0, Math.ceil((SCREEN_SIGNIN.ends - Date.now()) / 1000));
      status.textContent = left > 0 ? t("Waiting for approval on another device ...")
        : t("This sign-in request has expired.");
    };
    tick();
    SCREEN_SIGNIN.tickTimer = setInterval(tick, 1000);
    SCREEN_SIGNIN.pollTimer = setInterval(screenSignInPoll, 3000);
  } catch (e) {
    if (e.status === 404) {
      $("#screen-signin").hidden = true;
      return;
    }
    toast(e.message, "warn");
  }
}

async function screenSignInPoll() {
  const id = SCREEN_SIGNIN.id;
  if (!id || SCREEN_SIGNIN.polling) return;
  SCREEN_SIGNIN.polling = true;
  let r;
  try {
    r = await api("/api/signin-request/poll", { method: "POST", body: { id }, noLogin: true });
  } catch {
    return;                          // a lost poll: keep waiting, the next one asks again
  } finally {
    SCREEN_SIGNIN.polling = false;   // only one poll at a time: an approved answer cannot be overtaken by expired
  }
  if (SCREEN_SIGNIN.id !== id) return;
  if (r.status === "pending") return;
  if (r.status === "approved") {
    screenSignInStop();
    $("#screen-signin-status").textContent = t("Approved - signing in ...");
    finishLogin(r.level);
    return;
  }
  screenSignInStop();
  $("#screen-signin-status").textContent = r.status === "denied" ? t("Denied on the other device.")
    : t("This sign-in request has expired.");
  $("#screen-signin-start").hidden = false;
  $("#screen-signin-cancel").hidden = true;
}

async function screenSignInCancel() {
  const id = screenSignInStop();
  if (id) {
    try {
      await api("/api/signin-request/cancel", { method: "POST", body: { id }, noLogin: true });
    } catch { /* the request expires on its own */ }
  }
  screenSignInIdle();
}

$("#screen-signin-start").addEventListener("click", screenSignInStart);
$("#screen-signin-cancel").addEventListener("click", screenSignInCancel);
$("#login-dialog").addEventListener("close", () => {
  const id = screenSignInStop();
  if (id) api("/api/signin-request/cancel", { method: "POST", body: { id }, noLogin: true }).catch(() => {});
  screenSignInIdle();
});

function normalizeSigninCode(text) {
  return String(text || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function findSigninRequest(requests, code) {
  const wanted = normalizeSigninCode(code);
  if (!wanted) return null;
  return (requests || []).find((item) => normalizeSigninCode(item.code) === wanted) || null;
}

function screenRequestTime(item) {
  const left = Math.max(0, Math.floor(item.expires_in || 0));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

async function screenApprove(code, level, refresh, state) {
  if (state && state.busy) return;
  if (state) state.busy = true;
  try {
    await api("/api/signin-requests/approve", { method: "POST", body: { code, level } });
    toast(t("Approved"));
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    if (state) state.busy = false;
  }
  if (refresh) refresh();
}

async function screenDeny(code, refresh) {
  try {
    await api("/api/signin-requests/deny", { method: "POST", body: { code } });
    toast(t("Denied"));
  } catch (e) {
    toast(e.message, "warn");
  }
  if (refresh) refresh();
}

function renderScreenApprovals(box, state, codeInput, details, refresh) {
  if (!state.requests.length) {
    fill(box, h("p", { class: "muted" }, t("No screen is asking to sign in.")));
    return;
  }
  fill(box, ...state.requests.map((item) => h("div", { class: "screen-request" },
    h("b", { class: "screen-signin-code" }, item.code),
    h("span", { class: "muted" }, `${item.client} · ${screenRequestTime(item)}`),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: () => {
        codeInput.value = item.code;
        state.level = "";
        renderScreenApprovalDetails(details, state, codeInput, refresh);
      } }, t("Select")),
      h("button", { class: "ghost", type: "button", onclick: () => screenDeny(item.code, refresh) }, t("Deny"))))));
}

function renderScreenApprovalDetails(details, state, codeInput, refresh) {
  const item = findSigninRequest(state.requests, codeInput.value);
  if (!item) {
    fill(details, normalizeSigninCode(codeInput.value)
      ? h("p", { class: "muted" }, t("No pending request with this code.")) : null);
    return;
  }
  if (state.level === "read" && !state.read) state.level = "";
  const choose = (value, label) => h("button", {
    class: state.level === value ? "primary" : "plain",
    type: "button",
    "aria-pressed": state.level === value ? "true" : "false",
    onclick: () => {
      state.level = value;
      renderScreenApprovalDetails(details, state, codeInput, refresh);
    },
  }, label);
  fill(details,
    h("p", {}, h("strong", {}, t("Sign in the screen at {client}?", { client: item.client }))),
    h("p", { class: "muted" }, `${item.code} · ${screenRequestTime(item)}`),
    h("div", { class: "row" },
      choose("full", t("full access")),
      state.read ? choose("read", t("monitoring only")) : null),
    h("div", { class: "row" },
      h("button", {
        class: "primary", type: "button", disabled: !state.level,
        onclick: () => {
          if (!state.level) return;
          screenApprove(item.code, state.level, refresh, state);
        },
      }, t("Confirm")),
      h("button", { class: "ghost", type: "button", onclick: () => {
        codeInput.value = "";
        state.level = "";
        renderScreenApprovalDetails(details, state, codeInput, refresh);
      } }, t("Cancel"))));
}

function screenApproveDialog(prefilled = "") {
  const code = h("input", { type: "text", value: prefilled, placeholder: "XXXX-XXXX",
    "aria-label": t("Sign in a screen"), maxlength: 9, autocomplete: "off" });
  const details = h("div", { id: "screen-approve-details" });
  const box = h("div", { id: "screen-approve-list" });
  const state = { requests: [], read: false, level: "", busy: false };
  const refresh = async () => {
    let r;
    try {
      r = await api("/api/signin-requests");
    } catch (e) {
      fill(box, h("p", { class: "muted" }, e.message));
      return;
    }
    state.requests = r.requests || [];
    state.read = !!r.read;
    if (state.level === "read" && !state.read) state.level = "";
    renderScreenApprovals(box, state, code, details, refresh);
    renderScreenApprovalDetails(details, state, code, refresh);
  };
  code.addEventListener("input", () => {
    state.level = "";
    renderScreenApprovalDetails(details, state, code, refresh);
  });
  const d = openPanelDialog(t("Sign in a screen"),
    h("div", { class: "pair" },
      h("p", { class: "hint" }, t("A screen that is not signed in asks to sign in. Only approve if you started it there.")),
      h("label", { class: "pair-field" }, h("span", {}, t("Code")), code),
      details,
      box));
  refresh();
  const timer = setInterval(refresh, 5000);
  d.addEventListener("close", () => clearInterval(timer), { once: true });
}

function signinFromLink() {
  const m = /^#signin=([A-Za-z0-9]{8})$/.exec(location.hash);
  if (!m) return;
  history.replaceState(null, "", "/");
  S.pendingSigninCode = m[1];
}

function openPendingSigninDialog() {
  const code = S.pendingSigninCode || "";
  if (!code || S.access !== "full") return;
  S.pendingSigninCode = "";
  screenApproveDialog(code);
}

function pushBlocker() {
  if (!window.isSecureContext) return t("Notifications need AMPI at an HTTPS address, e.g. with “tailscale serve”. The plain network address works for everything else.");
  if (isIOS() && !isStandalone()) return t("On an iPhone or iPad, add AMPI to the home screen first (Share → Add to Home Screen) and open it from there.");
  if (!pushSupported()) return t("This browser cannot receive notifications.");
  if (PUSH.info && !PUSH.info.available) return PUSH.info.reason;
  if (Notification.permission === "denied") return t("Notifications are blocked for AMPI. Allow them in the browser or system settings, then reload the page.");
  return "";
}

async function loadPush() {
  try {
    PUSH.info = await api("/api/push");
  } catch {
    PUSH.info = null;
  }
  return PUSH.info;
}

function myDevice() {
  const id = localStorage.getItem("ampi-push-device");
  return PUSH.sub && PUSH.info ? (PUSH.info.devices || []).find((d) => d.id === id) || null : null;
}

async function pushOn(events) {
  // First, while the tap still counts: iOS asks for permission only right after one
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    toast(t("Notifications were not allowed."), "warn");
    return renderPushCard();
  }
  try {
    const reg = PUSH.reg || (await registerServiceWorker());
    const info = PUSH.info || (await loadPush());
    if (!reg || !reg.pushManager || !info || !info.available) throw new Error(pushBlocker() || t("This browser cannot receive notifications."));
    await navigator.serviceWorker.ready;
    const key = urlB64ToBytes(info.key);
    let sub = await reg.pushManager.getSubscription();
    let replaces = "";
    const made = sub && sub.options && sub.options.applicationServerKey;
    if (made && !sameBytes(made, key)) {                       // made for an older key of AMPI
      replaces = sub.endpoint;
      await sub.unsubscribe();
      sub = null;
    }
    sub = sub || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }));
    PUSH.sub = sub;
    const device = await api("/api/push/devices", { method: "POST", body: { subscription: sub.toJSON(), label: deviceLabel(), events, replaces } });
    localStorage.setItem("ampi-push-device", device.id);
    await loadPush();
    toast(t("Notifications are on for this device."));
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushOff() {
  const mine = myDevice();
  try {
    if (PUSH.sub) await PUSH.sub.unsubscribe();
    PUSH.sub = null;
    if (mine) await api(`/api/push/devices/${encodeURIComponent(mine.id)}`, { method: "DELETE" });
    localStorage.removeItem("ampi-push-device");
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushChange(id, body) {
  try {
    await api(`/api/push/devices/${encodeURIComponent(id)}`, { method: "PATCH", body });
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushRemove(id) {
  try {
    await api(`/api/push/devices/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === localStorage.getItem("ampi-push-device")) {
      if (PUSH.sub) await PUSH.sub.unsubscribe().catch(() => {});
      PUSH.sub = null;
      localStorage.removeItem("ampi-push-device");
    }
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushCard();
  renderPushDevices();
}

async function pushTest(id) {
  try {
    const r = await api(`/api/push/devices/${encodeURIComponent(id)}/test`, { method: "POST" });
    if (r.ok) toast(t("Test message sent."));
    else toast(t("The test message failed: {error}", { error: r.error }), "warn");
    await loadPush();
  } catch (e) {
    toast(e.message, "warn");
  }
  renderPushDevices();
}

function pushEventSelect(value, onchange) {
  return h("select", { "aria-label": t("Events"), onchange: (e) => onchange(e.target.value) },
    pushEventChoices().map(([k, label]) => h("option", { value: k, selected: k === value }, label)));
}

// Events tab: notifications for the device AMPI is open on – also for a phone signed in for monitoring only
function renderPushCard() {
  const box = $("#push-card");
  if (!box) return;
  const blocker = pushBlocker();
  if (blocker) {
    box.replaceChildren(h("p", { class: "hint push-card" }, h("b", {}, t("Notifications on this device")), " – ", blocker));
    return;
  }
  const mine = myDevice();
  let events = mine ? mine.events : "important";
  box.replaceChildren(h("div", { class: "push-card" },
    h("b", {}, t("Notifications on this device")),
    h("span", { class: "muted" }, mine ? t("on") : t("AMPI's messages on this device, also while the page is closed.")),
    pushEventSelect(events, (v) => (mine ? pushChange(mine.id, { events: v }) : (events = v))),
    mine ? h("button", { class: "plain", type: "button", onclick: () => pushTest(mine.id) }, t("Send test")) : null,
    mine ? h("button", { class: "ghost", type: "button", onclick: pushOff }, t("Switch off"))
      : h("button", { class: "primary", type: "button", onclick: () => pushOn(events) }, t("Switch on"))));
}

// Settings: every device that gets notifications
async function renderPushDevices(box = $("#push-devices")) {
  if (!box) return;
  const info = PUSH.info || (await loadPush());
  if (!info) return box.replaceChildren();
  if (!info.available) return box.replaceChildren(h("p", { class: "notice" }, info.reason));
  const mine = myDevice();
  const list = info.devices || [];
  const state = (d) => d.last_error ? t("last error: {error}", { error: d.last_error })
    : d.last_ok ? t("last message {when}", { when: fmtDate(d.last_ok) }) : t("no message yet");
  box.replaceChildren(h("h4", {}, t("Devices with notifications")),
    list.length ? h("ul", { class: "push-devices" }, list.map((d) => h("li", {},
      h("input", { value: d.label, maxlength: 60, "aria-label": t("Name"), onchange: (e) => pushChange(d.id, { label: e.target.value }) }),
      pushEventSelect(d.events, (v) => pushChange(d.id, { events: v })),
      h("span", { class: "muted" }, [mine && mine.id === d.id ? t("this device") : "", state(d)].filter(Boolean).join(" · ")),
      h("button", { class: "plain", type: "button", onclick: () => pushTest(d.id) }, t("Send test")),
      h("button", { class: "ghost", type: "button", onclick: () => pushRemove(d.id) }, t("Remove")))))
      : h("p", { class: "muted" }, t("No device gets notifications yet. Switch them on in the Events tab of the device.")));
}

function phoneSettings() {
  const devices = h("div", { id: "push-devices" });
  renderPushDevices(devices);
  const approve = h("div", { id: "screen-approve" });
  return h("fieldset", {}, h("legend", {}, t("Phone and notifications")),
    h("p", { class: "hint" }, t("Open AMPI on a phone with a QR code, add it to the home screen like an app and get AMPI's notifications there – without an app store and without an account.")),
    h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: pairDialog }, t("Connect a phone …"))),
    devices,
    h("div", { class: "row" }, h("button", { class: "plain", type: "button", onclick: () => screenApproveDialog() }, t("Sign in a screen ..."))),
    approve);
}

async function pairDialog() {
  let info;
  try {
    info = await api("/api/pair");
  } catch (e) {
    return toast(e.message, "warn");
  }
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const own = location.protocol === "https:" && !local ? location.origin : "";
  const url = h("input", { type: "url", value: info.url || own, placeholder: "https://<computer>.<tailnet>.ts.net", "aria-label": t("Address for the phone") });
  const level = h("select", { "aria-label": t("Access") },
    h("option", { value: "full" }, t("full access")), info.read ? h("option", { value: "read" }, t("monitoring only")) : null);
  const result = h("div", { class: "pair-result" });
  let timer = null;
  const show = async () => {
    try {
      const r = await api("/api/pair", { method: "POST", body: { url: url.value, level: level.value } });
      clearInterval(timer);
      const qr = h("div", { class: "pair-qr", role: "img", "aria-label": t("QR code") });
      if (r.qr) qr.innerHTML = r.qr;          // an SVG AMPI made itself
      const left = h("span", { class: "muted" });
      const ends = Date.now() + r.expires_in * 1000;
      const tick = () => {
        const s = Math.max(0, Math.round((ends - Date.now()) / 1000));
        left.textContent = s ? t("valid for {time}", { time: `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` })
          : t("expired – show a new QR code");
        if (!s) clearInterval(timer);
      };
      if (r.code) {
        tick();
        timer = setInterval(tick, 1000);
      }
      fill(result,
        r.https ? null : h("p", { class: "notice" }, t("Without HTTPS the phone can open AMPI, but it cannot get notifications.")),
        r.qr ? qr : h("p", { class: "notice info" }, t("The QR code needs the Python package segno. Open this address on the phone instead:")),
        h("p", { class: "pair-link" }, h("a", { href: r.link, target: "_blank", rel: "noopener" }, r.url)),
        r.code ? h("p", { class: "pair-code" }, h("b", {}, r.code), " ", left) : null,
        h("ol", { class: "pair-steps" },
          h("li", {}, t("Point the phone's camera at the QR code and open the address.")),
          h("li", {}, t("iPhone or iPad: in Safari tap Share → “Add to Home Screen”. Android: browser menu → “Install app” or “Add to Home screen”.")),
          h("li", {}, r.code ? t("Open AMPI from the home screen. If it asks for a sign-in, type the code shown here.") : t("Open AMPI from the home screen.")),
          h("li", {}, t("In AMPI on the phone, tap Events and switch on notifications."))),
        r.code ? h("p", { class: "hint" }, t("Keep this window open until the phone is signed in: closing it ends the code.")) : null);
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const d = openPanelDialog(t("Connect a phone"),
    h("div", { class: "pair" },
      h("p", { class: "hint" }, info.sign_in
        ? t("The QR code holds AMPI's address and a code valid for 10 minutes – never your access token.")
        : t("The QR code holds AMPI's address. This AMPI asks for no sign-in, so the phone needs no code.")),
      h("label", { class: "pair-field" }, h("span", {}, t("Address for the phone")), url),
      info.source === "tailscale" ? h("p", { class: "hint" }, t("AMPI found this address in “tailscale serve”.")) : null,
      info.sign_in ? h("label", { class: "pair-field" }, h("span", {}, t("Access")), level) : null,
      h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: show }, t("Show QR code"))),
      result));
  d.addEventListener("close", () => {
    clearInterval(timer);
    api("/api/pair", { method: "DELETE" }).catch(() => {});
  }, { once: true });
  if (url.value) show();
}

// Right after the QR code signed a phone in: what comes next on this device
function pairedGuide() {
  const blocker = pushBlocker();
  const steps = isStandalone() ? []
    : isIOS() ? [t("Tap Share at the bottom of Safari."), t("Choose “Add to Home Screen”."),
      t("Open AMPI from the home screen. If it asks for a sign-in, type the code shown with the QR code.")]
      : [t("Install AMPI like an app: browser menu → “Install app” or “Add to Home screen”.")];
  openPanelDialog(t("Connected"),
    h("div", { class: "pair" },
      h("p", {}, t("This device is now connected to AMPI.")),
      steps.length ? h("ol", { class: "pair-steps" }, steps.map((s) => h("li", {}, s))) : null,
      h("div", { class: "row" },
        !isStandalone() && PUSH.installPrompt ? h("button", { class: "primary", type: "button", onclick: () => {
          PUSH.installPrompt.prompt();
          PUSH.installPrompt = null;
        } }, t("Install app")) : null,
        blocker ? null : h("button", { class: "primary", type: "button", onclick: () => {
          $("#panel-dialog").close();
          pushOn("important");
        } }, t("Switch on notifications"))),
      blocker && isStandalone() ? h("p", { class: "hint" }, blocker) : null));
}

/* ---------- Start ---------- */
(async function init() {
  applyTheme(currentTheme(), false);
  // The server writes AMPI's language into <html lang>, so the page starts in it (no flash of English texts)
  await setLanguage(document.documentElement.lang || localStorage.getItem("ampi-lang")
    || ((navigator.language || "en").toLowerCase().startsWith("de") ? "de" : "en"));
  document.addEventListener("click", unlockAudio, { once: true });
  await registerServiceWorker();
  // A notification opens /?printer=<id>#control: that printer, once the printers are known
  const query = new URLSearchParams(location.search);
  if (query.get("printer")) {
    S.openPrinter = query.get("printer");
    history.replaceState(null, "", `/${location.hash}`);
  }
  oskFromUrl();
  installOsk();
  await pairFromLink();
  signinFromLink();
  try {
    const a = await api("/api/auth");
    if (a.language && a.language !== I18N.lang) await setLanguage(a.language);
    S.signIn = !!a.required;
    if (a.required && !a.ok) showLogin();
    else {
      applyAccess(a.level);
      connect();
      openPendingSigninDialog();
    }
  } catch {
    connect();
  }
  switchTab(location.hash.slice(1));
})();
