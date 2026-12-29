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
