"use strict";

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
