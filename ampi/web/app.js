"use strict";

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
