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
const pluginProblem = () => ((S.plugins && S.plugins.plugins) || []).some((p) => p.problem || p.failure || (p.process && p.process.error));

// The sections in their order. The fieldsets are built in renderSettings and handed over as they are
// (`blocks` is null while the building blocks are not loaded; h() skips it).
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
