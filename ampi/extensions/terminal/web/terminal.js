"use strict";

(() => {
  // The manual G-code terminal page (ADR 0010 section 5): one register call per load, no globals,
  // so a second load after a switch-off/on cycle starts clean. Line text only ever reaches the DOM
  // as text nodes through h().
  const LOG_CAP = 2000;
  const klassWords = {
    read: t("Read command"),
    live_tune: t("Live tuning"),
    heat: t("Heating"),
    ram_write: t("Setting (RAM)"),
    persistent_write: t("Stored setting"),
    motion: t("Motion"),
    probe_level: t("Probe / levelling"),
    sd_file: t("Card / file"),
    firmware_restart: t("Firmware restart"),
    emergency: t("Emergency stop"),
    unknown: t("Unknown command"),
    shell_command: t("Shell command"),
    credentials_refused: t("Credentials"),
  };
  const levelWords = {
    allow: t("Allowed"),
    warn: t("Caution"),
    confirm: t("Confirm first"),
    refuse: t("Refused"),
  };
  const quickWords = {
    "terminal.quick.group.status": t("Status"),
    "terminal.quick.group.settings": t("Settings"),
    "terminal.quick.group.levelling_probe": t("Levelling & probe"),
    "terminal.quick.group.fans_feed_flow": t("Fans, feed & flow"),
    "terminal.quick.firmware_info": t("Firmware info"),
    "terminal.quick.positions": t("Positions"),
    "terminal.quick.temperatures": t("Temperatures"),
    "terminal.quick.endstops": t("Endstops"),
    "terminal.quick.file_progress": t("File & progress"),
    "terminal.quick.print_time": t("Print time"),
    "terminal.quick.soft_endstops": t("Soft endstops (M211)"),
    "terminal.quick.diagnostics": t("Diagnostics"),
    "terminal.quick.probe_state": t("Probe state"),
    "terminal.quick.stored_settings": t("Stored settings"),
    "terminal.quick.store_settings": t("Store settings"),
    "terminal.quick.load_stored_settings": t("Load stored settings"),
    "terminal.quick.reset_to_defaults": t("Reset to defaults"),
    "terminal.quick.probe_offset": t("Probe offset"),
    "terminal.quick.mesh_on_off": t("Mesh on/off"),
    "terminal.quick.save_config": t("Save config"),
    "terminal.quick.mesh_profile": t("Mesh profile"),
    "terminal.quick.probe_accuracy": t("Probe accuracy"),
    "terminal.quick.pid_tune": t("PID tune"),
    "terminal.quick.run_config": t("Run config file"),
    "terminal.quick.home": t("Home"),
    "terminal.quick.level_bed": t("Level bed"),
    "terminal.quick.level": t("Level"),
    "terminal.quick.mesh_reporting": t("Mesh reporting"),
    "terminal.quick.probe_test": t("Probe test"),
    "terminal.quick.probe_one_point": t("Probe one point"),
    "terminal.quick.probe_up": t("Probe up"),
    "terminal.quick.probe_down": t("Probe down"),
    "terminal.quick.servo_probe": t("Servo probe"),
    "terminal.quick.gantry_level": t("Gantry level"),
    "terminal.quick.probe": t("Probe"),
    "terminal.quick.fan_on": t("Fan on"),
    "terminal.quick.fan_off": t("Fan off"),
    "terminal.quick.feed_rate": t("Feed rate"),
    "terminal.quick.flow": t("Flow"),
    "terminal.quick.message": t("Message"),
  };
  const sourceWords = {
    manual: t("manual"),
    "ampi-poll": t("AMPI poll"),
    autoreport: t("autoreport"),
    "firmware-event": t("firmware event"),
    system: t("system"),
    unattributed: t("unattributed"),
  };

  let disposed = false;
  let section = null;
  let built = false;
  let timers = new Set();
  let elapsedTimer = null;
  let selectedPid = "";
  let descriptors = {};
  let lastSeq = 0;
  let seenSeq = new Set();
  let storedEntries = [];
  let historyLines = [];
  let histPos = -1;
  let histDraft = null;
  let pending = new Map(); // command_id -> {state, startedAt, text, pollTimer}
  let unseen = 0;
  let atBottom = true;
  let staleFlag = false;
  let lastOutcomeText = "";
  let settingsFile = "";
  let els = {};
  let loadGen = 0; // bumped per loadPrinter: stale continuations check it and stop
  let buffering = false; // live entries wait here until this printer's backfill landed
  let liveBuffer = [];
  let logEpoch = ""; // epoch of the selected printer's log as last seen ("" = none seen yet)
  const listenerOff = [];
  const listen = (el, type, fn) => {
    el.addEventListener(type, fn);
    listenerOff.push([el, type, fn]);
  };

  const later = (fn, ms) => {
    const id = setTimeout(() => { timers.delete(id); if (!disposed) fn(); }, ms);
    timers.add(id);
    return id;
  };
  const clearLater = (id) => { if (id !== null && id !== undefined) { clearTimeout(id); timers.delete(id); } };
  let classifyTimer = null;
  let classifySeq = 0;

  function fmtElapsed(ms) {
    const total = Math.max(0, Math.floor((ms || 0) / 1000));
    const min = Math.floor(total / 60);
    const sec = total % 60;
    return `${min}:${String(sec).padStart(2, "0")}`;
  }

  function stateOf(pid) {
    try { return (typeof S !== "undefined" && S.states && S.states[pid]) || null; } catch (e) { return null; }
  }
  function printerList() {
    try { return Object.values(S.states || {}); } catch (e) { return []; }
  }
  function base(pid) { return `/api/ext/terminal/printers/${encodeURIComponent(pid)}/terminal`; }

  async function req(path, opts = {}) {
    try {
      const res = await fetch(path, {
        method: opts.method || "GET", credentials: "same-origin",
        headers: opts.body !== undefined ? { "Content-Type": "application/json" } : {},
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      });
      let data = null;
      try { data = await res.json(); } catch (e) { data = null; }
      if (res.status === 401 && !disposed && typeof showLogin === "function") showLogin();
      return { status: res.status, body: data || {}, ok: res.ok };
    } catch (e) {
      return { status: 0, body: { error: (e && e.message) || String(e) }, ok: false };
    }
  }

  function reasonOf(body) {
    const v = (body && body.verdict) || {};
    return v.reason || body.reason || body.error_text || body.error || "";
  }

  function showStatus(text) {
    if (disposed || !els.status) return;
    lastOutcomeText = text || "";
    els.status.textContent = lastOutcomeText;
  }

  function updateChip() {
    if (disposed || !els.chip) return;
    const desc = descriptors[selectedPid];
    const st = stateOf(selectedPid);
    let word = "";
    let cls = "off";
    const pend = [...pending.values()];
    if (!desc || !desc.available) { word = t("No terminal"); cls = "off"; }
    else if (pend.length && pend.every((p) => p.state === "queued")) { word = t("Queued"); cls = "warn"; }
    else if (pend.length) {
      const first = pend[0];
      word = t("Running… {time}", { time: fmtElapsed(Date.now() - first.startedAt) });
      cls = "on";
    } else if (desc.quarantined) { word = t("Quarantine"); cls = "bad"; }
    else if (staleFlag) { word = t("Stale"); cls = "warn"; }
    else if (st && (st.status === "stopped" || st.status === "error" || st.status === "halted" || st.status === "shutdown")) {
      word = t("Stopped"); cls = "bad";
    } else if (st && st.status === "paused") { word = t("Waiting"); cls = "warn"; }
    else if (st && st.status === "printing") { word = t("Printing"); cls = "on"; }
    else if (st && !st.online) { word = t("Offline"); cls = "off"; }
    else if (st) { word = t("Idle"); cls = "on"; }
    els.chip.textContent = word;
    els.chip.className = `chip term-chip ${cls}`;
  }

  function updateStop() {
    if (disposed || !els.stopBtn) return;
    const st = stateOf(selectedPid);
    const desc = descriptors[selectedPid] || {};
    const readOnly = (() => { try { return typeof S !== "undefined" && S.access === "read"; } catch (e) { return false; } })();
    const can = !!(st && st.can_emergency_stop && st.can_control !== false && !readOnly);
    els.stopBtn.disabled = !can;
    let note = "";
    if (desc.available === false) note = desc.note_text || t("This printer type has no terminal.");
    else if (desc.emergency_parser === true) note = t("This firmware understands the emergency stop even during motion.");
    else if (desc.emergency_parser === false) {
      note = t("This firmware has no emergency stop parser; M112 may not stop motion immediately.")
        + " " + t("If it keeps moving or heating, switch it off at the power switch.");
    } else {
      note = t("It is unknown whether this firmware stops at once on M112.")
        + " " + t("If it keeps moving or heating, switch it off at the power switch.");
    }
    if (st && !st.can_emergency_stop) {
      note += (note ? " " : "") + t("This printer has no emergency stop AMPI can send.");
    }
    if (els.stopNote) els.stopNote.textContent = note;
  }

  function updateControls() {
    if (disposed || !els.input) return;
    const desc = descriptors[selectedPid] || {};
    const st = stateOf(selectedPid);
    const readOnly = (() => { try { return typeof S !== "undefined" && S.access === "read"; } catch (e) { return false; } })();
    const usable = !!desc.available && !readOnly && !(st && st.can_control === false);
    const busy = pending.size > 0;
    els.input.disabled = !usable;
    els.sendBtn.disabled = !usable || busy;
    els.settingsBtn.hidden = !(desc.available && desc.settings_backup);
    if (els.quick && els.quick.querySelectorAll) els.quick.querySelectorAll("button").forEach((b) => { b.disabled = !usable || busy; });
    updateChip();
    updateStop();
  }

  function atLogBottom() {
    if (!els.log) return true;
    return els.log.scrollHeight - els.log.scrollTop - els.log.clientHeight < 24;
  }

  function scrollToBottom() {
    if (!els.log) return;
    els.log.scrollTop = els.log.scrollHeight;
    unseen = 0;
    atBottom = true;
    if (els.newBadge) { els.newBadge.hidden = true; els.newBadge.textContent = ""; }
  }

  function rowFor(entry) {
    const dir = entry.direction || "received";
    const gutter = dir === "sent" ? "\u203a " : dir === "system" ? "! " : "\u00ab ";
    const word = dir === "sent" ? t("sent") : dir === "system" ? t("system") : t("received");
    let clock = "";
    if (entry.time) {
      try { clock = typeof fmtClock === "function" ? fmtClock(entry.time * 1000) : new Date(entry.time * 1000).toLocaleTimeString(); }
      catch (e) { clock = ""; }
    }
    const srcWord = sourceWords[entry.source] || entry.source || "";
    const text = entry.text_translated || entry.text || "";
    return h("div", { class: `term-line term-${dir} term-src-${entry.source || ""}` },
      h("span", { class: "term-gutter", "aria-hidden": "true" }, gutter),
      h("span", { class: "term-dir" }, word),
      h("span", { class: "term-text" }, text),
      h("span", { class: "term-meta" }, [clock, srcWord].filter(Boolean).join(" \u00b7 ")));
  }

  function hideAmps() { return !!(els.hidePolls && els.hidePolls.checked); }
  function visibleEntry(entry) {
    if (!hideAmps()) return true;
    return entry.source !== "ampi-poll" && entry.source !== "autoreport";
  }

  function applyEpoch(epoch) {
    if (!epoch) return false;
    if (logEpoch && epoch !== logEpoch) {
      lastSeq = 0;
      seenSeq = new Set();
      storedEntries = [];
      unseen = 0;
      if (els.log) els.log.replaceChildren(rowFor({ direction: "system", text: t("AMPI was restarted; the terminal log starts anew."), source: "system" }));
      if (els.newBadge) els.newBadge.hidden = true;
      logEpoch = epoch;
      showStatus(t("AMPI was restarted; the terminal log starts anew."));
      return true;
    }
    logEpoch = epoch;
    return false;
  }

  async function flushLiveBuffer(gen, pid) {
    if (!liveBuffer.length) return true;
    const buffered = liveBuffer;
    liveBuffer = [];
    buffered.sort((a, b) => (a.seq || 0) - (b.seq || 0));
    if (buffered[0] && typeof buffered[0].seq === "number" && buffered[0].seq > lastSeq + 1) {
      await fetchEntries(lastSeq, gen);
      if (disposed || gen !== loadGen || pid !== selectedPid) return false;
    }
    appendEntries(buffered);
    return true;
  }

  function appendEntries(list) {
    if (disposed || !Array.isArray(list) || !list.length || !els.log) return;
    const wasBottom = atBottom;
    let addedVisible = 0;
    for (const entry of list) {
      if (!entry || typeof entry.seq !== "number") continue;
      if (seenSeq.has(entry.seq)) continue;
      seenSeq.add(entry.seq);
      if (entry.seq > lastSeq) lastSeq = entry.seq;
      storedEntries.push(entry);
      if (entry.command_id && pending.has(entry.command_id) && entry.direction === "received") pending.get(entry.command_id).state = "running";
      if (visibleEntry(entry)) { els.log.append(rowFor(entry)); addedVisible++; }
    }
    if (storedEntries.length > LOG_CAP * 2) storedEntries = storedEntries.slice(-LOG_CAP);
    if (seenSeq.size > LOG_CAP * 2) {
      const floor = lastSeq - LOG_CAP;
      for (const seq of seenSeq) if (seq <= floor) seenSeq.delete(seq);
    }
    while (els.log.children.length > LOG_CAP) els.log.removeChild(els.log.children[0]);
    if (addedVisible) {
      if (wasBottom) scrollToBottom();
      else {
        unseen += addedVisible;
        if (els.newBadge) { els.newBadge.hidden = false; els.newBadge.textContent = t("{n} new lines", { n: unseen }); }
      }
    }
    updateChip();
  }

  async function fetchEntries(since, gen = loadGen) {
    const pid = selectedPid;
    if (disposed || !pid) return;
    let from = since || 0;
    for (let page = 0; page < 4; page++) {
      const q = new URLSearchParams({ since_seq: String(from), limit: "500", include_ampi: String(!hideAmps()) });
      const r = await req(`${base(pid)}?${q.toString()}`);
      if (disposed || gen !== loadGen || pid !== selectedPid || r.status !== 200) return;
      applyEpoch(r.body.epoch);
      const entries = r.body.entries || [];
      appendEntries(entries);
      if (entries.length < 500) return;
      const next = typeof r.body.next_seq === "number" ? r.body.next_seq : lastSeq;
      if (next <= from) return;
      from = next;
    }
  }

  function renderQuick(desc) {
    if (disposed || !els.quick) return;
    const groups = (desc && desc.quick_buttons) || [];
    els.quick.replaceChildren(...groups.map((g) => {
      const legend = quickWords[g.labelKey] || g.labelKey || "";
      const btns = (g.buttons || []).map((b) => {
        const label = quickWords[b.labelKey] || b.labelKey || b.command || "";
        const kword = klassWords[b.class] || b.class || "";
        const btn = h("button", { type: "button", class: "plain term-quick-btn" },
          h("span", {}, label), kword ? h("span", { class: `term-mini term-mini-${b.class || ""}` }, kword) : null);
        listen(btn, "click", () => {
          if (disposed) return;
          if (b.needs_param) {
            if (els.input) { els.input.value = b.command || ""; histReset(); els.input.focus(); scheduleClassify(); }
          } else {
            sendText(b.command || "", { clearInput: false });
          }
        });
        return btn;
      });
      return h("fieldset", { class: "term-quick-group" }, h("legend", {}, legend), h("div", { class: "term-quick-btns" }, btns));
    }));
  }

  function histReset() { histPos = -1; histDraft = null; }
  function histWalk(dir) {
    if (!els.input || !historyLines.length) return;
    if (dir < 0) {
      if (histPos === -1) { histDraft = els.input.value; histPos = historyLines.length - 1; }
      else histPos = Math.max(0, histPos - 1);
    } else {
      histPos = histPos === -1 || histPos + 1 >= historyLines.length ? -1 : histPos + 1;
    }
    const next = histPos;
    histPos = next;
    els.input.value = next === -1 ? (histDraft || "") : historyLines[next];
    try { els.input.setSelectionRange(els.input.value.length, els.input.value.length); } catch (e) {}
    scheduleClassify();
  }

  function setBadge(verdict) {
    if (disposed || !els.badge) return;
    const v = verdict || {};
    const kword = klassWords[v.klass] || "";
    const lword = levelWords[v.level] || "";
    els.badge.textContent = [kword, lword].filter(Boolean).join(" \u00b7 ");
    els.badge.className = `term-badge term-level-${v.level || ""}`;
    els.badge.hidden = !els.badge.textContent;
    staleFlag = v.reason_key === "safety.locked_or_stale";
    if (els.reason) els.reason.textContent = v.reason || "";
    offerSuggestion(v);
  }

  function offerSuggestion(verdict) {
    if (disposed || !els.suggestBtn) return;
    const lines = (verdict && verdict.suggested_lines) || [];
    const isCapitalN = verdict && verdict.reason_key === "safety.capital_n_1x";
    if (lines.length && (isCapitalN || verdict.level === "refuse")) {
      els.suggestBtn.hidden = false;
      els.suggestBtn.onclick = () => {
        if (disposed || !els.input) return;
        els.input.value = lines.join("\n");
        histReset();
        els.suggestBtn.hidden = true;
        scheduleClassify();
        els.input.focus();
      };
    } else {
      els.suggestBtn.hidden = true;
      els.suggestBtn.onclick = null;
    }
  }

  function scheduleClassify() {
    clearLater(classifyTimer);
    classifyTimer = later(() => { classifyNow(); }, 300);
  }

  async function classifyNow() {
    const my = ++classifySeq;
    if (disposed || !selectedPid || !els.input) return;
    const pid = selectedPid;
    const text = els.input.value || "";
    if (!text.trim()) { setBadge(null); if (els.reason) els.reason.textContent = ""; offerSuggestion(null); return; }
    const r = await req(`${base(pid)}/classify`, { method: "POST", body: { line: text } });
    if (disposed || my !== classifySeq || pid !== selectedPid || !els.input || els.input.value !== text) return;
    if (r.status === 200 && r.body && r.body.klass !== undefined) setBadge(r.body);
    else if (els.reason) els.reason.textContent = reasonOf(r.body) || t("Could not classify the command.");
  }

  function isEmergencyText(text) {
    return (text || "").split("\n").some((line) => {
      const t = line.trim().toUpperCase();
      return t === "M112" || t === "EMERGENCY_STOP";
    });
  }

  function startPending(ids, text) {
    const now = Date.now();
    for (const id of ids) {
      if (!id || pending.has(id)) continue;
      const rec = { state: "queued", startedAt: now, text: text || "", pollTimer: null };
      pending.set(id, rec);
      rec.pollTimer = later(() => pollCommand(id), 3000);
    }
    if (pending.size && !elapsedTimer) {
      elapsedTimer = setInterval(() => {
        if (disposed || !pending.size) return;
        const first = [...pending.values()][0];
        if (first) showStatus(t("running… {time}", { time: fmtElapsed(Date.now() - first.startedAt) }));
        updateChip();
      }, 1000);
      timers.add(elapsedTimer);
    }
    const first = [...pending.values()][0];
    if (first) showStatus(t("running… {time}", { time: fmtElapsed(Date.now() - first.startedAt) }));
    updateControls();
  }

  function finishPending(id, outcomeText, errorText = "") {
    const rec = pending.get(id);
    if (!rec) return;
    pending.delete(id);
    if (rec.pollTimer) clearLater(rec.pollTimer);
    rec.pollTimer = null;
    if (!pending.size && elapsedTimer) { clearInterval(elapsedTimer); timers.delete(elapsedTimer); elapsedTimer = null; }
    const elapsed = fmtElapsed(Date.now() - rec.startedAt);
    if (outcomeText === "ok") {
      showStatus(t("Done in {time}.", { time: elapsed }));
    } else if (outcomeText) {
      if (isEmergencyText(rec.text) && outcomeText === "not_confirmed") {
        // written, but the firmware never confirmed the halt (the caps-less case)
        showStatus(t("Emergency stop sent (M112) — halt unconfirmed."));
      } else if (isEmergencyText(rec.text) && outcomeText === "busy") {
        // never written at all: say so, with the server's own reason when we have it
        showStatus(errorText || t("The emergency stop could not be sent."));
      } else if (errorText) {
        showStatus(errorText);
      } else if (/^[a-z0-9_.]+$/i.test(outcomeText)) {
        showStatus(t("The command failed."));
      } else {
        showStatus(outcomeText);
      }
    } else {
      showStatus(t("Done in {time}.", { time: elapsed }));
    }
    updateControls();
  }

  async function pollCommand(id) {
    const gen = loadGen;
    const pid = selectedPid;
    const rec0 = pending.get(id);
    if (disposed || !rec0 || !pid) return;
    rec0.polls = (rec0.polls || 0) + 1;
    const r = await req(`${base(pid)}/commands/${encodeURIComponent(id)}`);
    if (disposed || gen !== loadGen || pid !== selectedPid || !pending.has(id)) return;
    if (r.status === 404) return; // unknown command: polling cannot heal this
    if (r.status === 200 && r.body) {
      const rec = pending.get(id);
      if (r.body.state && rec) rec.state = r.body.state === "done" ? rec.state : r.body.state;
      if (r.body.state === "done") { finishPending(id, r.body.outcome || "", r.body.error_text || ""); return; }
    }
    const rec2 = pending.get(id);
    if (rec2 && rec2.polls < 30) rec2.pollTimer = later(() => pollCommand(id), 2000);
  }

  async function sendText(rawText, opts = {}) {
    const pid = selectedPid;
    if (disposed || !pid) return;
    const text = rawText || "";
    if (!text.trim()) return;
    const desc = descriptors[pid] || {};
    if (!desc.available) { showStatus(desc.note_text || t("This printer type has no terminal.")); return; }
    if (pending.size && !isEmergencyText(text)) {
      if (typeof toast === "function") toast(t("Wait for the current command to finish."), "warn");
      showStatus(t("Wait for the current command to finish."));
      return;
    }
    classifySeq++;
    const r = await req(base(pid), { method: "POST", body: { line: text, confirm: !!opts.confirm } });
    if (disposed || pid !== selectedPid) return;
    const verdict = r.body.verdict || null;
    if (r.status === 202) {
      const ids = (r.body.command_ids && r.body.command_ids.length ? r.body.command_ids : [r.body.command_id]).filter(Boolean);
      if (opts.clearInput && els.input && els.input.value === text) { els.input.value = ""; histReset(); setBadge(null); }
      if (ids.length) startPending(ids, text);
      else updateControls();
      return;
    }
    if (r.status === 200 && r.body.status === "done") {
      if (opts.clearInput && els.input && els.input.value === text) els.input.value = "";
      showStatus(t("Done."));
      updateControls();
      return;
    }
    if (r.status === 409 && r.body.status === "needs_confirm") {
      const reason = reasonOf(r.body);
      const ask = reason ? `${reason} ${text}` : text;
      let yes = false;
      try { yes = await confirmBox(ask, t("Send")); } catch (e) { yes = false; }
      if (disposed || !yes || pid !== selectedPid) return;
      await sendText(text, { confirm: true, clearInput: opts.clearInput });
      return;
    }
    if (r.status === 409 && r.body.status === "busy") {
      const msg = reasonOf(r.body) || t("The printer is busy with another terminal command.");
      showStatus(msg);
      if (typeof toast === "function") toast(msg, "warn");
      return;
    }
    if (r.status === 429) {
      const msg = reasonOf(r.body) || t("Too many terminal commands in the last minute; please wait a moment.");
      showStatus(msg);
      if (typeof toast === "function") toast(msg, "warn");
      return;
    }
    if (r.status === 400) {
      const msg = reasonOf(r.body) || t("The command could not be sent.");
      showStatus(msg);
      if (typeof toast === "function") toast(msg, "warn");
      return;
    }
    // 403 refused (and anything else): the text stays in the input.
    const msg = reasonOf(r.body) || (verdict && verdict.reason) || t("The printer refused this command.");
    showStatus(msg);
    if (verdict) setBadge(verdict);
    if (typeof toast === "function") toast(msg, "warn");
  }

  async function emergencyStop() {
    const pid = selectedPid;
    if (disposed || !pid) return;
    const st = stateOf(pid) || {};
    const readOnlyNow = (() => { try { return typeof S !== "undefined" && S.access === "read"; } catch (e) { return false; } })();
    if (!st.can_emergency_stop || st.can_control === false || readOnlyNow) {
      showStatus(t("The emergency stop could not be sent."));
      return;
    }
    const name = st.name || pid;
    let ask;
    if (st.kind === "marlin") {
      ask = t("{name}: emergency stop (M112) now? It is only written; the halt is unconfirmed. Afterwards switch the printer off and on again and Connect, and switch it off at the power switch if it is still moving or heating.", { name });
    } else {
      ask = t("{name}: emergency stop (M112) now?", { name });
      const desc = descriptors[pid] || {};
      if (desc.emergency_parser === false) ask += " " + t("This firmware may not stop at once. If it keeps moving or heating, switch it off at the power switch.");
    }
    let yes = false;
    try { yes = await confirmBox(ask, t("Emergency stop")); } catch (e) { yes = false; }
    if (disposed || !yes || pid !== selectedPid) return;
    try {
      const r = await api(`/api/printers/${encodeURIComponent(pid)}/action`, { method: "POST", body: { action: "emergency_stop", params: {} } });
      if (disposed) return;
      // The action's own message is the only evidence: it says "written; halt unconfirmed"
      // on success and reports a failed write as a failure. Never toast "sent" on our own.
      const msg = (r && r.message) || t("The command failed.");
      if (typeof toast !== "function") { if (pid === selectedPid) showStatus(msg); return; }
      if (pid !== selectedPid) {
        toast(`${st.name || pid}: ${msg}`, /fail|power switch|could not/i.test(msg) ? "warn" : "critical");
        return;
      }
      showStatus(msg);
      toast(msg, /fail|power switch|could not/i.test(msg) ? "warn" : "critical");
    } catch (e) {
      if (disposed) return;
      const msg = (e && e.message) || t("The emergency stop could not be sent.");
      if (pid === selectedPid) showStatus(msg);
      if (typeof toast === "function") toast(pid === selectedPid ? msg : `${st.name || pid}: ${msg}`, "warn");
    }
  }

  async function saveSettings() {
    const pid = selectedPid;
    if (disposed || !pid) return;
    const r = await req(`${base(pid)}/settings-backup`, { method: "POST", body: {} });
    if (disposed || pid !== selectedPid) return;
    if (r.status !== 201 && r.status !== 200) {
      const msg = reasonOf(r.body) || t("The settings could not be saved.");
      showStatus(msg);
      if (typeof toast === "function") toast(msg, "warn");
      return;
    }
    settingsFile = r.body.file || "";
    if (typeof toast === "function") toast(t("Settings saved as {file}.", { file: settingsFile }));
    if (els.downloadBtn) els.downloadBtn.hidden = !settingsFile;
  }

  async function downloadSettings() {
    const pid = selectedPid;
    const file = settingsFile;
    if (disposed || !file || !pid) return;
    try {
      const res = await api(`${base(pid)}/settings-backup/${encodeURIComponent(file)}`, { raw: true });
      const blob = await res.blob();
      if (disposed || pid !== selectedPid) return;
      if (typeof saveBlob === "function") saveBlob(blob, file);
      else {
        const a = h("a", { href: URL.createObjectURL(blob), download: file });
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 10000);
      }
    } catch (e) {
      if (!disposed && typeof toast === "function") toast((e && e.message) || t("The settings could not be downloaded."), "warn");
    }
  }

  async function loadHistory(pid, gen) {
    if (disposed || !pid) return;
    const r = await req(`${base(pid)}/history?limit=100`);
    if (disposed || gen !== loadGen || pid !== selectedPid || r.status !== 200) return;
    const lines = Array.isArray(r.body.lines) ? r.body.lines : (Array.isArray(r.body.history) ? r.body.history : []);
    historyLines = [...lines].reverse(); // the API answers newest first; the walk wants oldest first
    histReset();
  }

  async function loadPrinter(pid) {
    if (disposed) return;
    const gen = ++loadGen;
    selectedPid = pid || "";
    classifySeq++;
    lastSeq = 0;
    seenSeq = new Set();
    storedEntries = [];
    staleFlag = false;
    unseen = 0;
    settingsFile = "";
    historyLines = [];
    histReset();
    liveBuffer = [];
    logEpoch = "";
    buffering = !!pid;
    for (const rec of pending.values()) if (rec.pollTimer) clearLater(rec.pollTimer);
    pending = new Map();
    if (elapsedTimer) { clearInterval(elapsedTimer); timers.delete(elapsedTimer); elapsedTimer = null; }
    if (els.log) els.log.replaceChildren();
    if (els.downloadBtn) els.downloadBtn.hidden = true;
    if (els.newBadge) els.newBadge.hidden = true;
    if (els.input) els.input.value = "";
    setBadge(null);
    if (els.reason) els.reason.textContent = "";
    offerSuggestion(null);
    showStatus("");
    if (!pid) { buffering = false; updateControls(); return; }
    renderQuick(descriptors[pid]);
    updateControls();
    await fetchEntries(0, gen);
    if (disposed || gen !== loadGen || pid !== selectedPid) return;
    await loadHistory(pid, gen);
    if (disposed || gen !== loadGen || pid !== selectedPid) return;
    buffering = false;
    if (!(await flushLiveBuffer(gen, pid))) return;
    renderQuick(descriptors[pid]);
    updateControls();
    if (els.log && atBottom) scrollToBottom();
  }

  async function loadDescriptors() {
    const list = printerList();
    await Promise.all(list.map(async (st) => {
      const r = await req(`${base(st.id)}/descriptor`);
      if (r.status === 200) descriptors[st.id] = r.body;
      else descriptors[st.id] = { available: false, printer_id: st.id, note_text: t("This printer type has no terminal.") };
    }));
    if (disposed) return;
    rebuildPicker();
  }

  function rebuildPicker() {
    if (disposed || !els.picker) return;
    const list = printerList();
    let saved = "";
    try { saved = localStorage.getItem("ampi-terminal") || ""; } catch (e) {}
    const capable = list.filter((st) => descriptors[st.id] && descriptors[st.id].available);
    let chosen = "";
    if (selectedPid && capable.some((st) => st.id === selectedPid)) chosen = selectedPid;
    else if (saved && capable.some((st) => st.id === saved)) chosen = saved;
    else if (capable.length) chosen = capable[0].id;
    else if (list.length) chosen = list[0].id;
    els.picker.replaceChildren(...list.map((st) => {
      const d = descriptors[st.id] || {};
      const label = d.available ? (st.name || st.id)
        : `${st.name || st.id} (${d.note_text || t("This printer type has no terminal.")})`;
      const opt = h("option", { value: st.id, selected: st.id === chosen, disabled: !d.available }, label);
      return opt;
    }));
    els.picker.value = chosen;
    if (els.pickerNote) {
      const d = descriptors[chosen] || {};
      els.pickerNote.textContent = !d.available && chosen ? (d.note_text || t("This printer type has no terminal.")) : "";
      els.pickerNote.hidden = !els.pickerNote.textContent;
    }
    const changed = chosen !== selectedPid;
    if (chosen) {
      try { localStorage.setItem("ampi-terminal", chosen); } catch (e) {}
      if (changed || !lastSeq) loadPrinter(chosen);
      else { selectedPid = chosen; updateControls(); fetchEntries(lastSeq); }
    } else {
      selectedPid = "";
      updateControls();
    }
  }

  function build(sec) {
    const picker = h("select", { class: "term-picker", "aria-label": t("Printer") });
    listen(picker, "change", () => {
      if (disposed) return;
      const pid = picker.value;
      try { localStorage.setItem("ampi-terminal", pid); } catch (e) {}
      histReset();
      loadPrinter(pid);
    });
    const chip = h("span", { class: "chip off term-chip" }, t("No terminal"));
    const pickerNote = h("p", { class: "muted term-picker-note", hidden: true });
    const stopBtn = h("button", { type: "button", class: "danger term-stop" }, t("Emergency stop"));
    listen(stopBtn, "click", emergencyStop);
    const stopNote = h("span", { class: "muted term-stop-note" });
    const toolbar = h("div", { class: "term-toolbar" },
      h("label", { class: "term-picker-label" }, t("Printer"), picker),
      chip,
      h("span", { class: "term-toolbar-spacer" }),
      stopBtn, stopNote);

    const hidePolls = h("input", { type: "checkbox", class: "term-hide-polls" });
    try { hidePolls.checked = localStorage.getItem("ampi-terminal-hide-polls") !== "0"; } catch (e) { hidePolls.checked = true; }
    listen(hidePolls, "change", () => {
      try { localStorage.setItem("ampi-terminal-hide-polls", hidePolls.checked ? "1" : "0"); } catch (e) {}
      if (disposed) return;
      lastSeq = 0; seenSeq = new Set(); storedEntries = [];
      if (els.log) els.log.replaceChildren();
      fetchEntries(0);
    });
    const newBadge = h("button", { type: "button", class: "term-new-badge", hidden: true }, t("{n} new lines", { n: 0 }));
    listen(newBadge, "click", () => { if (!disposed) scrollToBottom(); });
    const logEl = h("div", { class: "term-log", role: "log", "aria-live": "off", tabindex: "0", "aria-label": t("Terminal output") });
    listen(logEl, "scroll", () => {
      if (disposed) return;
      atBottom = atLogBottom();
      if (atBottom) { unseen = 0; newBadge.hidden = true; }
    });
    const logBox = h("div", { class: "term-log-box" },
      h("div", { class: "term-log-head" },
        h("span", {}, t("Output")),
        h("label", { class: "term-hide-label" }, hidePolls, " ", t("Hide AMPI's own polls"))),
      logEl, newBadge,
      h("div", { class: "term-status", "aria-live": "polite" }));

    const quick = h("div", { class: "term-quick" });
    const settingsBtn = h("button", { type: "button", class: "plain term-settings-btn", hidden: true }, t("Save settings as text"));
    listen(settingsBtn, "click", saveSettings);
    const downloadBtn = h("button", { type: "button", class: "plain term-download-btn", hidden: true }, t("Download settings text"));
    listen(downloadBtn, "click", downloadSettings);
    const settingsRow = h("div", { class: "term-settings-row" }, settingsBtn, downloadBtn);

    const input = h("textarea", { class: "term-input", rows: "1", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
      "aria-label": t("G-code command"), placeholder: t("G-code command, e.g. M115") });
    listen(input, "input", () => {
      if (disposed) return;
      classifySeq++;
      histPos = -1; histDraft = null;
      scheduleClassify();
    });
    listen(input, "keydown", (e) => {
      if (disposed) return;
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendText(input.value || "", { clearInput: true });
      } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        const start = typeof input.selectionStart === "number" ? input.selectionStart : input.value.length;
        const end = typeof input.selectionEnd === "number" ? input.selectionEnd : start;
        const before = input.value.slice(0, start);
        const after = input.value.slice(end);
        if (e.key === "ArrowUp" && !before.includes("\n")) { e.preventDefault(); histWalk(-1); }
        else if (e.key === "ArrowDown" && !after.includes("\n")) { e.preventDefault(); histWalk(1); }
      } else if (e.key === "Escape") {
        let oskOpen = false;
        try { oskOpen = typeof OSK !== "undefined" && !!(OSK && OSK.field); } catch (err) {}
        if (oskOpen && typeof oskClose === "function") { oskClose(); return; }
        input.value = "";
        histReset();
        setBadge(null);
        if (els.reason) els.reason.textContent = "";
      }
    });
    const badge = h("span", { class: "term-badge", hidden: true, "aria-live": "polite" });
    const reason = h("span", { class: "muted term-reason", "aria-live": "polite" });
    const suggestBtn = h("button", { type: "button", class: "plain term-suggest", hidden: true }, t("Use suggested line"));
    const histUp = h("button", { type: "button", class: "plain term-hist-btn", "aria-label": t("Older history entry") }, "\u2191");
    listen(histUp, "click", () => { if (!disposed) { histWalk(-1); input.focus(); } });
    const histDown = h("button", { type: "button", class: "plain term-hist-btn", "aria-label": t("Newer history entry") }, "\u2193");
    listen(histDown, "click", () => { if (!disposed) { histWalk(1); input.focus(); } });
    const sendBtn = h("button", { type: "button", class: "primary term-send" }, t("Send"));
    listen(sendBtn, "click", () => { if (!disposed) sendText(input.value || "", { clearInput: true }); });
    const inputRow = h("div", { class: "term-input-row" }, input,
      h("div", { class: "term-input-side" }, badge, histUp, histDown, sendBtn));
    const reasonRow = h("div", { class: "term-reason-row" }, reason, suggestBtn);
    const statusEl = logBox.children[logBox.children.length - 1];

    els = { picker, chip, pickerNote, stopBtn, stopNote, hidePolls, newBadge, log: logEl, quick,
      settingsBtn, downloadBtn, input, badge, reason, suggestBtn, sendBtn, status: statusEl };
    sec.replaceChildren(
      h("div", { class: "term-page" }, toolbar, pickerNote, logBox, quick, settingsRow, inputRow, reasonRow));
    built = true;
  }

  async function onMessage(data) {
    if (disposed || !data || data.kind !== "terminal") return;
    const pid = data.printer_id || selectedPid;
    if (!pid || pid !== selectedPid) return;
    const gen = loadGen;
    const entries = Array.isArray(data.entries) ? data.entries : [];
    if (data.epoch && logEpoch && data.epoch !== logEpoch) {
      applyEpoch(data.epoch);
      buffering = true;
      liveBuffer = []; // rows buffered under the old epoch are obsolete, seqs restart
      liveBuffer.push(...entries);
      await fetchEntries(0, gen);
      if (disposed || gen !== loadGen || pid !== selectedPid) return;
      buffering = false;
      if (!(await flushLiveBuffer(gen, pid))) return;
    } else if (buffering && entries.length) liveBuffer.push(...entries);
    else {
      if (entries.length && typeof entries[0].seq === "number" && entries[0].seq > lastSeq + 1) {
        await fetchEntries(lastSeq, gen);
        if (disposed || gen !== loadGen || pid !== selectedPid) return;
      }
      appendEntries(entries);
    }
    const outcomes = data.outcomes || {};
    for (const [cid, outcome] of Object.entries(outcomes)) {
      if (pending.has(cid)) finishPending(cid, typeof outcome === "string" ? outcome : (outcome && (outcome.error_text || outcome.error || outcome.outcome)) || "");
    }
    if (!disposed && gen === loadGen && pid === selectedPid) updateControls();
  }

  function validPayload(p) {
    if (!p || typeof p !== "object" || Array.isArray(p)) return false;
    const keys = Object.keys(p);
    if (keys.length !== 4 || !keys.every((k) => ["printer_id", "printer_name", "line", "explanation"].includes(k))) return false;
    if (typeof p.printer_id !== "string" || !p.printer_id) return false;
    if (typeof p.printer_name !== "string") return false;
    if (typeof p.line !== "string" || !p.line.trim() || p.line.length > 200 || p.line.includes("\n") || p.line.includes("\r")) return false;
    if (typeof p.explanation !== "string" || p.explanation.length > 300) return false;
    return true;
  }

  async function insertFromCard(p) {
    if (disposed) return;
    try { if (typeof switchTab === "function") switchTab("ext-terminal"); } catch (e) {}
    if (!built) return;
    const pid = p.printer_id;
    const known = stateOf(pid);
    const refuse = () => {
      const msg = `${known ? (known.name || pid) : pid}: ${t("This printer type has no terminal.")}`;
      if (els.input) showStatus(msg);
      if (typeof toast === "function") toast(msg, "warn");
    };
    let desc = descriptors[pid];
    if (desc === undefined) {
      const r = await req(`${base(pid)}/descriptor`);
      if (disposed) return;
      if (r.status === 200) desc = descriptors[pid] = r.body;
    }
    if (!known || !desc || !desc.available) { refuse(); return; }
    try { localStorage.setItem("ampi-terminal", pid); } catch (e) {}
    await loadPrinter(pid);
    if (disposed || pid !== selectedPid || !els.input) return;
    rebuildPicker();
    if (els.picker) els.picker.value = pid;
    els.input.value = p.line;
    histReset();
    els.input.focus();
    classifyNow();
  }

  function card(payload) {
    if (disposed || !validPayload(payload)) return null;
    const lineEl = h("code", { class: "term-card-line" }, payload.line);
    const insertBtn = h("button", { type: "button", class: "primary" }, t("Insert into terminal"));
    listen(insertBtn, "click", () => { insertFromCard(payload); });
    const copyBtn = h("button", { type: "button", class: "plain" }, t("Copy"));
    listen(copyBtn, "click", () => {
      if (disposed) return;
      if (typeof copyText === "function") copyText(payload.line, lineEl, copyBtn, t("Copy"));
      else if (navigator && navigator.clipboard) navigator.clipboard.writeText(payload.line).catch(() => {});
    });
    return h("div", { class: "chat-cards term-card-wrap" },
      h("div", { class: "setup-card issue-card term-card" },
        h("div", { class: "muted setup-wide" }, t("Suggested command for the terminal")),
        h("div", { class: "setup-wide" },
          h("div", { class: "term-card-printer" }, payload.printer_name),
          lineEl,
          h("p", { class: "term-card-explanation" }, payload.explanation)),
        h("div", { class: "row setup-wide" }, insertBtn, copyBtn),
        h("p", { class: "muted small setup-wide" }, t("AMPI only inserts the command. You check it and press Send yourself."))));
  }

  function show(sec) {
    if (disposed || !sec) return;
    section = sec;
    if (!built || sec.children.length === 0) build(sec);
    else if (!sec.contains(els.picker)) build(sec);
    loadDescriptors();
  }

  function dispose() {
    disposed = true;
    for (const [el, type, fn] of listenerOff) { try { el.removeEventListener(type, fn); } catch (e) {} }
    listenerOff.length = 0;
    if (els.suggestBtn) els.suggestBtn.onclick = null;
    for (const id of timers) { clearTimeout(id); clearInterval(id); }
    timers.clear();
    if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
    classifyTimer = null;
    pending.clear();
    liveBuffer = [];
    storedEntries = [];
    seenSeq = new Set();
    els = {};
    section = null;
  }

  AMPI_EXT.register("terminal", {
    show,
    message: (data) => { onMessage(data); },
    card,
    dispose,
  });
})();
