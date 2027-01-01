"use strict";

/* ---------- Emergency stop ----------
   The red button in the header, on every tab. First step: every print cancelled, every heater off. Klipper and
   RepRapFirmware printers can instead be stopped hard (M112). One confirmation, then the result per printer. */
function openEmergency() {
  const d = $("#estop-dialog");
  const list = Object.values(S.states);
  const hard = list.filter((s) => s.can_emergency_stop && s.online && s.can_control !== false);
  const hardMarlin = hard.filter((s) => s.kind === "marlin");
  const hardOther = hard.filter((s) => s.kind !== "marlin");
  const plan = (s) => (!s.online ? t("not reachable – stop it on the printer")
    : s.can_control === false ? t("AMPI may only watch it – stop it on the printer")
      : s.kind === "marlin" ? (ACTIVE.includes(s.status)
        ? t("cancel the print; switch heaters off at the printer's display or power switch")
        : t("switch heaters off at the printer's display or power switch"))
      : ACTIVE.includes(s.status) ? t("cancel the print, heaters off") : t("heaters off"));
  const result = h("div", { class: "estop-result", hidden: true, "aria-live": "assertive" });
  const back = h("button", { class: "ghost", type: "button", onclick: () => d.close() }, t("Back"));
  const run = async (stopHard) => {
    d.querySelectorAll("button[data-run]").forEach((b) => (b.disabled = true));
    result.hidden = false;
    result.replaceChildren(h("p", {}, t("Stopping all printers …")));
    try {
      const r = await api("/api/emergency-stop", { method: "POST", body: { hard: stopHard } });
      result.replaceChildren(h("ul", {}, r.printers.map((p) =>
        h("li", { class: p.ok ? "ok" : p.ok === false ? "bad" : "busy" }, p.text))));
      toast(r.ok ? t("All printers are stopped.") : t("Emergency stop sent – check the printers marked red."), "critical");
    } catch (e) {
      result.replaceChildren(h("p", { class: "notice bad" }, e.message));
      d.querySelectorAll("button[data-run]").forEach((b) => (b.disabled = false));
    }
    back.textContent = t("Close");
  };
  fill(d,
    h("h2", {}, icon("stop", "ico estop-ico"), h("span", {}, t("Stop all printers?"))),
    list.length ? h("ul", { class: "estop-plan" }, list.map((s) => h("li", {}, h("b", {}, s.name), " – ", plan(s))))
      : h("p", { class: "muted" }, t("No printer set up yet.")),
    h("p", { class: "muted" }, t("Every preheat ends too, and the print queues wait until you confirm the plate is clear. This button works over the network and replaces no emergency switch on the printer.")),
    result,
    h("menu", { class: "estop-menu" }, back,
      hard.length ? h("button", { class: "danger outline", type: "button", "data-run": "1", onclick: () => run(true) }, t("Stop hard at once (M112)")) : null,
      h("button", { class: "danger estop-go", type: "button", "data-run": "1", onclick: () => run(false) }, t("Stop all"))),
    hardOther.length ? h("p", { class: "muted small" }, t("Hard stop: {printers} switch off motors and heaters at once, without parking, and need a firmware restart afterwards. The others are cancelled.",
      { printers: hardOther.map((s) => s.name).join(", ") })) : null,
    hardMarlin.length ? h("p", { class: "muted small" }, t("Marlin over USB: {printers} also get the emergency stop (M112), but only written – the halt is unconfirmed. Afterwards switch the printer off and on again and Connect; if it is still moving or heating, switch it off at the power switch.",
      { printers: hardMarlin.map((s) => s.name).join(", ") })) : null);
  d.showModal();
}
$("#estop").addEventListener("click", openEmergency);

/* ---------- Printer lock ----------
   While somebody works on a printer it can be locked: AMPI then does not heat, move or start it – no button, no AI,
   no MCP client, no print queue (policy.py). Pause, cancel, heaters off and the emergency stop keep working. */
function lockedText(s) {
  const text = t("Locked: AMPI does not heat, move or start this printer.");
  return s.locked && s.locked.reason ? `${text} (${s.locked.reason})` : text;
}
function buildLock(s) {
  const ro = S.access === "read" || s.can_control === false;
  const send = async (locked, reason = "") => {
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/lock`, { method: "POST", body: { locked, reason } });
      toast(locked ? t("{name} is locked.", { name: s.name }) : t("{name} is unlocked.", { name: s.name }));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  if (s.locked) {
    const unlock = async () => {
      if (await confirmBox(t("{name}: unlock? AMPI may then heat, move and start it again.", { name: s.name }), t("Unlock"))) send(false);
    };
    return h("div", { class: "card lock-card", "data-locked": "1" },
      h("div", { class: "card-head" }, h("h3", {}, t("Lock")), h("span", { class: "chip off" }, t("Locked"))),
      h("div", { class: "notice locked" }, lockedText(s)),
      h("p", { class: "muted" }, s.locked.since ? `${t("Since {time}.", { time: fmtDate(s.locked.since) })} ` : "",
        t("Pause, cancel, heaters off and the emergency stop keep working.")),
      h("div", { class: "row" }, h("button", { class: "primary", type: "button", disabled: ro, onclick: unlock }, t("Unlock"))));
  }
  const reason = h("input", { type: "text", maxlength: "200", disabled: ro, "aria-label": t("Reason for the lock (optional)"),
    placeholder: t("Reason (optional), e.g. changing the nozzle") });
  return h("div", { class: "card lock-card", "data-locked": "" },
    h("h3", {}, t("Lock")),
    h("p", { class: "muted" }, t("While you work on the printer: AMPI then does not heat, move or start it – no button, no AI, no MCP client and no print queue. Pause, cancel, heaters off and the emergency stop keep working.")),
    h("div", { class: "row" }, reason,
      h("button", { class: "plain", type: "button", disabled: ro, onclick: () => send(true, reason.value) }, t("Lock printer"))));
}

/* ---------- Control ---------- */
function currentControlId() {
  // Keep the saved choice while the printers are still arriving one by one
  const ids = Object.keys(S.states);
  return ids.includes(S.controlId) ? S.controlId : ids[0] || "";
}
$("#control-printer").addEventListener("change", (e) => {
  S.controlId = e.target.value;
  localStorage.setItem("ampi-control", S.controlId);
  renderControl();
});

// Like can_heat() on the server: false only when the printer reports heaters and AMPI can set none of them
// (OctoPrint, PrusaLink, Marlin over USB stage 1). A printer that has not reported any yet keeps the buttons.
function canHeat(s) {
  return !s.heaters.length || s.heaters.some((x) => x.settable);
}

function renderControl() {
  const id = currentControlId();
  $("#control-printer").replaceChildren(...Object.values(S.states).map((s) => h("option", { value: s.id, selected: s.id === id }, s.name)));
  const box = $("#control");
  const s = S.states[id];
  if (!s) {
    box.replaceChildren(h("p", { class: "muted" }, t("No printer available.")));
    return;
  }
  // quiet: no toast on success (jogging, light) – errors are always shown
  const thermalAlert = (action) => {
    if (action !== "start_print" && action !== "resume") return null;
    const live = S.states[id] || s;
    return (live.alerts || []).find((a) => a.key === "thermal_warning") || null;
  };
  const act = (action, params = {}, ask = "", quiet = false) => async () => {
    const thermal = thermalAlert(action);
    const question = thermal && ask ? `${thermal.text} ${ask}` : ask;
    if (question && !(await confirmBox(question))) return;
    if (action === "start_print" && !params.force) toast(t("Checking the file before printing …"));
    const send = async (p, extra = {}) => {
      try {
        const r = await api(`/api/printers/${encodeURIComponent(id)}/action`, {
          method: "POST", body: { action, params: p, ...extra } });
        if (!quiet) toast(r.message);
        return true;
      } catch (e) {
        if (e.code === "thermal_warning" && !extra.accept_thermal_risk) {
          if (await confirmBox(`${e.message} ${t("Accept the thermal risk and continue?")}`, t("Accept and continue")))
            return send(p, { ...extra, accept_thermal_risk: true });
        } else if (action === "start_print" && e.code === "unchecked" && !p.force) {
          // Distinct dialog: AMPI could not read the file from the card, so no G-code check ran
          if (await confirmBox(t("AMPI could not check this file. Print it anyway?"), t("Print anyway")))
            return send({ ...p, force: true }, extra);
        } else if (action === "start_print" && e.code === "gcode_check" && !p.force) {
          if (await confirmBox(`${e.message} ${t("Print anyway, without the check?")}`, t("Print anyway")))
            return send({ ...p, force: true }, extra);
        }
        toast(e.message, "warn");
        return false;
      }
    };
    return send(params, thermal && !params.force ? { accept_thermal_risk: true } : {});
  };
  const job = h("div", { class: "card" }, h("h3", {}, t("Print job")), h("div", { class: "facts", id: "ctl-status" }),
    h("div", { class: "row" },
      s.kind === "marlin" && !s.online ? h("button", { class: "plain", id: "ctl-connect",
        onclick: act("reconnect", {}, t("Opening the port may reset the printer and end a running print. Connect?")) }, t("Connect")) : null,
      s.kind === "marlin" && s.online ? h("button", { class: "plain", id: "ctl-disconnect",
        onclick: act("disconnect", {}, t("{name}: close the USB port? A running print keeps going on the printer, but AMPI can no longer pause or stop it.", { name: s.name })) }, t("Disconnect")) : null,
      s.kind === "marlin" && s.can_emergency_stop ? h("button", { class: "danger", id: "ctl-emergency",
        onclick: act("emergency_stop", {}, t("{name}: emergency stop (M112) now? It is only written; the halt is unconfirmed. Afterwards switch the printer off and on again and Connect, and switch it off at the power switch if it is still moving or heating.", { name: s.name })) }, t("Emergency stop")) : null,
      h("button", { class: "plain", id: "ctl-pause", onclick: act("pause") }, t("Pause")),
      h("button", { class: "plain", id: "ctl-resume", onclick: act("resume", {}, t("{name}: resume the print?", { name: s.name })) }, t("Resume")),
      h("button", { class: "danger", id: "ctl-cancel", onclick: act("cancel", {}, t("{name}: cancel the print? This cannot be undone.", { name: s.name })) }, t("Cancel print")),
      canHeat(s) ? h("button", { class: "ghost", onclick: act("heaters_off", {}, t("{name}: turn off all heaters?", { name: s.name })) }, t("Heaters off")) : null,
      s.can_emergency_stop && s.kind !== "marlin" ? h("button", { class: "plain", id: "ctl-restart", hidden: s.status !== "error",
        onclick: act("firmware_restart", {}, t("{name}: restart the firmware? Do it only when the cause of the stop is cleared.", { name: s.name })) },
        t("Restart firmware")) : null));

  // Bambu: the sliced 3MF files of the main folder and the cache. A print needs the AMS slots (on the U1 the heads), so
  // "Print …" opens the G-code check of the file, where they are chosen; files of the storage (f.path) can be
  // downloaded.
  const bambu = s.kind === "bambu";
  const u1 = s.kind === "moonraker" && s.model === "u1";   // starts a stored file with a head assignment
  const list = h("div", { class: "files", id: "files" },
    h("p", { class: "muted" }, s.can_list_files ? t("“Load” fetches the file list from the printer.") : (s.control_note || t("Not available for this printer."))));
  const loadFiles = async () => {
    list.replaceChildren(h("p", { class: "muted" }, t("Loading …")));
    try {
      const files = await api(`/api/printers/${encodeURIComponent(id)}/files`);
      list.replaceChildren(...(files.length ? files.map((f) => h("div", { class: "file-row" },
        s.can_thumbnail ? h("img", { class: "file-thumb", "data-file": f.name, hidden: true, alt: "" }) : null,
        h("span", {}, f.path ? f.name.split("/").pop() : f.name, h("br"),
          h("small", { class: "muted" }, [f.folder, f.modified ? fmtDate(f.modified) : "", f.size ? fmtSize(f.size) : ""].filter(Boolean).join(" · "))),
        h("div", { class: "row" },
          s.kind === "flashforge" ? null : h("button", { class: "ghost", "data-keep": "1", onclick: () => checkRemote(id, f.name) }, t("Check")),
          f.path && S.access !== "read" ? h("button", { class: "ghost", "data-keep": "1", onclick: () => downloadStored(id, f.path) }, t("Download")) : null,
          f.startable === false || f.valid === false ? h("span", { class: "chip off" }, t("Not startable"))
          : !(bambu || u1) ? h("button", { class: "plain", onclick: act("start_print", { file: f.name }, t("{name}: print “{file}” now?", { name: s.name, file: f.name })) }, t("Print"))
            : s.can_upload ? h("button", { class: "plain", onclick: () => checkRemote(id, f.name) }, t("Print …")) : null)))
        : [h("p", { class: "muted" }, t("No files found."))]));
      // The Creator 5's LAN interface only lists the most recent files (10 seen) and has no other file listing
      if (s.kind === "flashforge") list.append(h("p", { class: "muted" }, t("The printer only reports its most recently used files over the network; start older ones on the printer.")));
      if (bambu && files.length && s.can_upload) list.append(h("p", { class: "muted" }, t("“Print …” checks the file first; below the check you choose the AMS slots and start the print.")));
      if (s.can_control === false || S.access === "read") list.querySelectorAll("button:not([data-keep])").forEach((b) => (b.disabled = true));
      fileThumbs(id, list);
    } catch (e) {
      list.replaceChildren(h("p", { class: "muted" }, e.message));
    }
  };
  const files = h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, t("Print files")),
      h("button", { class: "plain", "data-keep": "1", onclick: loadFiles, disabled: !s.can_list_files }, t("Load"))), list);

  const det = Object.entries(s.detection || {});
  const detect = det.length ? h("div", { class: "card" }, h("h3", {}, t("Printer's failure detection")),
    h("div", { class: "chips" }, det.map(([k, v]) => h("span", { class: `chip ${v ? "on" : "off"}` }, `${k}: ${v ? t("on") : t("off")}`))),
    h("p", { class: "muted" }, s.kind === "bambu"
      ? t("Set on the printer or in Bambu Studio. AMPI announces alerts and saves a camera image.")
      : t("Set on the printer's touchscreen. AMPI announces alerts and saves a camera image."))) : null;

  const downloadReport = async () => {
    try {
      const res = await api(`/api/printers/${encodeURIComponent(id)}/report`, { raw: true });
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "ampi-report.json";
      const a = h("a", { href: URL.createObjectURL(await res.blob()), download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
      toast(t("Report saved as {file}. Please look into it before you share it.", { file: name }));
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const report = ["moonraker", "bambu", "flashforge", "reprap", "demo"].includes(s.kind) ? h("div", { class: "card" },
    h("h3", {}, t("Compatibility report")),
    h("p", { class: "muted" }, t("Is something missing or wrong for this printer? Download an anonymised report – without addresses, serial numbers, codes or file names – and attach it to a printer report on GitHub.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", "data-keep": "1", onclick: downloadReport }, t("Download report")),
      h("a", { class: "button ghost", href: REPORT_URL, target: "_blank", rel: "noopener" }, t("Open a printer report")))) : null;

  // The camera stays in view beside (on a phone: above) the controls, so the printer is never out of sight
  const cam = s.camera && s.online ? h("aside", { class: "control-cam" }, cameraFor(id, "ctl"), lightBar(s), cameraViewBar(s), cameraCheckBox(s)) : null;
  // replaceChildren() would insert null as the text "null", so filter first
  box.replaceChildren(h("div", { class: "control-layout" + (cam ? " with-cam" : "") }, cam, h("div", { class: "control-main" }, ...[
    S.access === "read" ? h("div", { class: "notice control-note" }, t("Signed in with the monitoring token: you can watch, but not control."))
      : s.can_control === false ? h("div", { class: "notice control-note" }, s.control_note) : null,
    s.online && !s.camera && s.camera_note ? h("div", { class: "notice" }, s.camera_note) : null,
    s.kind === "marlin" && !s.online ? cardNotice(s) : null,
    buildPrompt(),
    job,
    buildLock(s),
    s.can_upload || (S.queue.entries || []).some((e) => e.printer_id === s.id) ? buildQueue(s) : null,
    buildObjects(),
    canHeat(s) ? buildPreheat(s, act) : null,
    buildPanel(s, act),
    h("div", { class: "grid2" }, files, detect, report),
  ].filter(Boolean))));
  if (s.can_control === false || S.access === "read") {
    // Monitor only: lock all controls; loading and checking files stays possible
    // The camera panel is exempt: showing the reference (a GET read tokens may use) and running the
    // snapshot-only placement check are not printer control. paintCameraCheck disables the check
    // button itself for read access or while a check runs.
    box.querySelectorAll("button:not([data-keep]), input").forEach((el) => { if (!el.closest(".camera-check")) el.disabled = true; });
  }
  updateControl(s);
}

/* ---------- A question the printer waits on (ADR 0005) ----------
   RepRapFirmware's M291 message boxes: a macro waiting on one stops until it is answered. The card is drawn anew only
   when the question changes, so a number or text being typed is not wiped by the next update. */
const PROMPT = { sig: "" };
function buildPrompt() {
  PROMPT.sig = "";
  return h("div", { class: "card prompt-card", id: "ctl-prompt", hidden: true });
}
function updatePrompt(s) {
  const card = $("#ctl-prompt");
  if (!card) return;
  const p = s.prompt;
  const sig = p ? JSON.stringify(p) : "";
  if (sig === PROMPT.sig) return;
  PROMPT.sig = sig;
  card.hidden = !p;
  if (!p) return card.replaceChildren();
  const ctl = s.can_control !== false && S.access !== "read";
  const answer = (value) => () => PANEL.act && PANEL.act("answer_prompt", { id: p.id, answer: value })();
  const button = (label, value, cls = "plain") => h("button", { class: cls, type: "button", disabled: !ctl, onclick: answer(value) }, label);
  const parts = [];
  if (p.kind === "choice") {
    (p.choices || []).forEach((c, i) => parts.push(button(c, i, i === p.default ? "plain" : "ghost")));
  } else if (["int", "float", "text"].includes(p.kind)) {
    const text = p.kind === "text";
    const input = h("input", text ? { type: "text", maxlength: p.max ?? 200, value: p.default ?? "", "aria-label": p.title || t("Answer") }
      : { type: "number", step: p.kind === "int" ? "1" : "any", min: p.min ?? null, max: p.max ?? null, value: p.default ?? "", "aria-label": p.title || t("Answer") });
    parts.push(input, h("button", { class: "plain", type: "button", disabled: !ctl,
      onclick: () => PANEL.act && PANEL.act("answer_prompt", { id: p.id, answer: text ? input.value : Number(input.value) })() }, t("OK")));
  } else {
    parts.push(button(p.kind === "info" ? t("Close") : t("OK"), "ok"));
  }
  if (p.kind === "ok_cancel" || p.cancel) parts.push(button(t("Cancel"), "cancel", "ghost"));
  fill(card,
    h("div", { class: "card-head" }, h("h3", {}, p.title || t("The printer asks")), h("span", { class: "chip warn" }, t("waiting for an answer"))),
    p.message ? h("p", { class: "prompt-text" }, p.message) : null,
    h("div", { class: "row" }, parts));
}

/* ---------- Object skipping ----------
   The labelled objects of the running print on a top view of the bed. Printer coordinates have y pointing to the
   back, so the drawing turns y round and the front is at the bottom. Objects are picked by tapping them or their
   row; the server checks every skip against the print running now (job and file), so a choice made during one
   print can never reach the next. A skip shows as "being skipped" until the printer reports it skipped. */
const SKIP = { key: "", picked: new Set(), sending: new Map(), whole: true, sig: "" };
const SKIP_WAIT_MS = 20000;      // no confirmation from the printer by then: show the object as active again

function buildObjects() {
  SKIP.sig = "";        // a new, empty card: the next update has to draw it even if nothing changed
  return h("div", { class: "card objects", id: "ctl-objects", hidden: true },
    h("div", { class: "card-head" }, h("h3", {}, t("Objects of this print")), h("span", { class: "muted", id: "obj-count" })),
    h("div", { id: "obj-body" }));
}

function updateObjects(s) {
  const card = $("#ctl-objects");
  if (!card) return;
  card.hidden = !ACTIVE.includes(s.status);
  if (card.hidden) return;
  const key = `${s.id}|${s.job}|${s.filename}`;
  if (key !== SKIP.key) Object.assign(SKIP, { key, picked: new Set(), sending: new Map(), sig: "" });
  drawObjects(s);
}

function objectState(o) {
  if (o.skipped) return "skipped";
  if (SKIP.sending.has(o.id)) return "pending";
  if (SKIP.picked.has(o.id)) return "picked";
  return o.current ? "current" : "active";
}
function objectStateText(state) {
  return { skipped: t("skipped"), pending: t("being skipped …"), picked: t("selected"),
    current: t("printing now"), active: t("waiting") }[state];
}

function drawObjects(s) {
  const objs = s.objects || [];
  const now = Date.now();
  for (const [id, since] of SKIP.sending) {
    if (now - since > SKIP_WAIT_MS || objs.find((o) => o.id === id)?.skipped) SKIP.sending.delete(id);
  }
  for (const id of SKIP.picked) if (!objs.some((o) => o.id === id && !o.skipped)) SKIP.picked.delete(id);
  const canSkip = s.skip_supported && s.can_control !== false && S.access !== "read";
  const sig = JSON.stringify([objs.map((o) => [o.id, o.skipped, o.current]), canSkip, s.skip_note,
    [...SKIP.picked], [...SKIP.sending.keys()], SKIP.whole]);
  if (sig === SKIP.sig) return;
  SKIP.sig = sig;
  const skipped = objs.filter((o) => o.skipped).length;
  $("#obj-count").textContent = objs.length ? t("{count} objects · {skipped} skipped", { count: objs.length, skipped }) : "";
  const note = !s.skip_supported && s.skip_note ? h("div", { class: "notice" }, s.skip_note) : null;
  if (!objs.length) {
    $("#obj-body").replaceChildren(note || h("p", { class: "muted" },
      t("This print has no labelled objects. Turn on “Label objects” in the slicer to be able to skip single objects.")));
    return;
  }
  const toggle = (o) => {
    if (!canSkip || o.skipped || SKIP.sending.has(o.id)) return;
    if (SKIP.picked.has(o.id)) SKIP.picked.delete(o.id);
    else SKIP.picked.add(o.id);
    drawObjects(S.states[s.id] || s);
  };
  const list = h("ol", { class: "obj-list" }, objs.map((o, i) => {
    const state = objectState(o);
    const pickable = canSkip && state !== "skipped" && state !== "pending";
    return h("li", { class: `obj-row ${state}` },
      h("label", {},
        pickable ? h("input", { type: "checkbox", checked: SKIP.picked.has(o.id), onchange: () => toggle(o) }) : h("span", { class: "obj-box" }),
        h("span", { class: "obj-num" }, String(i + 1)), h("span", { class: "obj-name" }, o.name)),
      h("small", {}, objectStateText(state)));
  }));
  const n = SKIP.picked.size;
  const actions = h("div", { class: "row" },
    canSkip ? h("button", { class: "danger", type: "button", disabled: !n, onclick: () => skipPicked(s.id) },
      n ? t("Skip {count} selected", { count: n }) : t("Skip selected")) : null,
    canSkip && n ? h("button", { class: "ghost", type: "button", onclick: () => { SKIP.picked.clear(); drawObjects(S.states[s.id] || s); } }, t("Clear selection")) : null,
    h("button", { class: "ghost", type: "button", onclick: () => { SKIP.whole = !SKIP.whole; drawObjects(S.states[s.id] || s); } },
      SKIP.whole ? t("Zoom to the objects") : t("Whole bed")));
  $("#obj-body").replaceChildren(...[note, h("div", { class: "obj-layout" }, bedMap(s, objs, canSkip, toggle), list), actions].filter(Boolean));
}

// Top view: bed, a 50 mm grid, the objects (outline, or a dot at the centre), their numbers, front and axes
function bedMap(s, objs, canSkip, toggle) {
  const points = objs.flatMap((o) => o.polygon || (o.center ? [o.center] : []));
  const bounds = (pts) => [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])),
    Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))];
  const vol = s.build_volume || [];
  const bed = s.bed || (vol.length >= 2 ? [0, 0, vol[0], vol[1]] : points.length ? bounds(points) : [0, 0, 200, 200]);
  let [x0, y0, x1, y1] = bed;
  if (!SKIP.whole && points.length) {
    const [ox0, oy0, ox1, oy1] = bounds(points);
    const margin = Math.max(10, 0.12 * Math.max(ox1 - ox0, oy1 - oy0));
    [x0, y0, x1, y1] = [ox0 - margin, oy0 - margin, ox1 + margin, oy1 + margin];
  }
  const w = x1 - x0, d = y1 - y0, size = Math.max(w, d), pad = size * 0.07, fs = size / 26;
  const X = (x) => x - x0, Y = (y) => y1 - y;              // printer → drawing (y turned round)
  const svg = sv("svg", { viewBox: `${-pad} ${-pad} ${w + 2 * pad} ${d + 2 * pad}`, class: "bed-map", role: "group",
    "aria-label": t("Top view of the bed with the objects of this print") });
  svg.append(sv("defs", {}, sv("pattern", { id: "obj-hatch", width: size / 60, height: size / 60, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
    sv("line", { x1: 0, y1: 0, x2: 0, y2: size / 60, class: "hatch" }))));
  svg.append(sv("rect", { x: X(bed[0]), y: Y(bed[3]), width: bed[2] - bed[0], height: bed[3] - bed[1], class: "bed" }));
  for (let gx = Math.ceil(bed[0] / 50) * 50; gx < bed[2]; gx += 50) {
    if (gx > bed[0]) svg.append(sv("line", { x1: X(gx), y1: Y(bed[1]), x2: X(gx), y2: Y(bed[3]), class: "grid" }));
  }
  for (let gy = Math.ceil(bed[1] / 50) * 50; gy < bed[3]; gy += 50) {
    if (gy > bed[1]) svg.append(sv("line", { x1: X(bed[0]), y1: Y(gy), x2: X(bed[2]), y2: Y(gy), class: "grid" }));
  }
  objs.forEach((o, i) => {
    const state = objectState(o);
    const pickable = canSkip && state !== "skipped" && state !== "pending";
    const attrs = { class: `obj ${state}`, role: pickable ? "button" : null, tabindex: pickable ? "0" : null,
      "aria-pressed": pickable ? String(SKIP.picked.has(o.id)) : null, "aria-label": `${i + 1} ${o.name}: ${objectStateText(state)}` };
    const shape = o.polygon
      ? sv("polygon", { ...attrs, points: o.polygon.map(([x, y]) => `${X(x)},${Y(y)}`).join(" ") })
      : o.center ? sv("circle", { ...attrs, cx: X(o.center[0]), cy: Y(o.center[1]), r: size / 70 }) : null;
    if (!shape) return;                     // neither outline nor centre: only in the list
    shape.append(sv("title", {}, `${i + 1} ${o.name}`));
    shape.addEventListener("click", () => toggle(o));
    shape.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(o); }
    });
    svg.append(shape);
    const [cx, cy] = o.center || o.polygon[0];
    svg.append(sv("text", { x: X(cx), y: Y(cy), class: "num", "font-size": fs }, String(i + 1)));
  });
  svg.append(sv("text", { x: w / 2, y: d + pad * 0.72, class: "front", "font-size": fs * 0.85 }, t("Front")));
  if (SKIP.whole) {      // axes from the bed's origin corner
    const len = size / 9, ox = X(bed[0]), oy = Y(bed[1]);
    svg.append(sv("path", { d: `M${ox} ${oy}h${len}M${ox} ${oy}v${-len}`, class: "axes" }),
      sv("text", { x: ox + len + fs * 0.6, y: oy, class: "axis-label", "font-size": fs * 0.8 }, "X"),
      sv("text", { x: ox, y: oy - len - fs * 0.6, class: "axis-label", "font-size": fs * 0.8 }, "Y"));
  }
  return svg;
}

async function skipPicked(pid) {
  const s = S.states[pid];
  const objs = (s?.objects || []).filter((o) => SKIP.picked.has(o.id) && !o.skipped);
  if (!objs.length) return;
  const names = objs.map((o) => o.name).join(", ");
  if (!(await confirmBox(t("{name}: skip {objects}? They will not be printed for the rest of this print. This cannot be undone.",
    { name: s.name, objects: names }), t("Skip")))) return;
  for (const o of objs) {
    SKIP.picked.delete(o.id);
    SKIP.sending.set(o.id, Date.now());
  }
  drawObjects(S.states[pid] || s);
  try {
    const r = await api(`/api/printers/${encodeURIComponent(pid)}/action`, { method: "POST",
      body: { action: "skip_objects", params: { objects: objs.map((o) => o.id), job: s.job, file: s.filename } } });
    toast(r.message);
  } catch (e) {
    for (const o of objs) SKIP.sending.delete(o.id);
    toast(e.message, "warn");
  }
  drawObjects(S.states[pid] || s);
}

/* ---------- Preheating ----------
   Profiles come from Settings → Materials. The server works out the plan (head, temperatures, heat soak)
   and the card shows it before anything heats, so the button never promises something else. */
function preheatText(p) {
  if (p.phase === "soak") {
    const minutes = Math.max(0, Math.ceil((p.until * 1000 - Date.now()) / 60000));
    return t("Heat soak for {material}: {minutes} min left", { material: p.material, minutes });
  }
  if (p.phase === "ready") return t("Preheated for {material} – heaters off at {time} unless a print starts", { material: p.material, time: fmtClock(p.until * 1000) });
  return t("Preheating for {material} …", { material: p.material });
}
async function loadMaterials() {
  try {
    S.materials = (await api("/api/materials")).profiles;
    if (S.tab === "control") renderControl();
  } catch { /* the card then offers the loaded filament only */ }
}
function buildPreheat(s, act) {
  if (!S.materials) {
    S.materials = [];
    loadMaterials();
  }
  const ctl = s.can_control !== false && S.access !== "read";
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle" && x.settable !== false);
  const material = h("select", { "aria-label": t("Material") }, h("option", { value: "" }, t("Loaded filament")),
    S.materials.map((p) => h("option", { value: p.name }, p.name)));
  const head = nozzles.length > 1 ? h("select", { "aria-label": t("Print head") },
    nozzles.map((x) => h("option", { value: x.id, selected: x.label === s.active_tool }, x.label))) : null;
  const soak = h("input", { type: "checkbox", checked: true });
  const soakText = h("span", {}, t("Heat soak"));
  const soakBox = h("label", { class: "check", hidden: true }, soak, soakText);
  const plan = h("p", { class: "muted", id: "ctl-preheat-plan" }, "…");
  const start = h("button", { class: "plain", type: "button", disabled: true }, t("Preheat"));
  const params = () => ({ material: material.value, head: head ? head.value : "", soak: soak.checked });
  let current = null;
  const preview = async () => {
    current = null;
    start.disabled = true;
    try {
      const result = await api(`/api/printers/${encodeURIComponent(s.id)}/preheat-plan`, { method: "POST", body: params() });
      if (result.available === false) {   // busy printer: expected, no error – the server owns the idle rule
        plan.textContent = result.reason || "";
        soakBox.hidden = true;
        return;
      }
      current = result;
      plan.textContent = current.description;
      soakBox.hidden = !current.soak_available_min;
      soakText.textContent = t("Heat soak ({minutes} min)", { minutes: current.soak_available_min });
      start.disabled = !ctl || !!s.locked;       // the card is drawn again when the lock changes
    } catch (e) {
      plan.textContent = e.message;      // e.g. "which material?" or "only while idle"
    }
  };
  plan._refresh = preview;
  [material, head, soak].forEach((el) => el && el.addEventListener("change", preview));
  start.addEventListener("click", () => current && act("preheat", params(), current.description)());
  preview();
  const stop = h("button", { class: "ghost", type: "button", id: "ctl-preheat-stop", hidden: true, disabled: !ctl,
    onclick: act("heaters_off", {}, t("{name}: end preheating and turn off all heaters?", { name: s.name })) }, t("End preheating"));
  return h("div", { class: "card" }, h("h3", {}, t("Preheat")),
    h("div", { class: "row" }, material, head, soakBox, start),
    plan,
    h("div", { class: "row" }, h("span", { class: "muted", id: "ctl-preheat-state" }), stop));
}
function updatePreheat(s) {
  const state = $("#ctl-preheat-state");
  if (!state) return;
  state.textContent = s.preheat ? preheatText(s.preheat) : "";
  $("#ctl-preheat-stop").hidden = !s.preheat;
  const plan = $("#ctl-preheat-plan");
  if (plan.dataset.status !== s.status) {        // e.g. a print ended: preheating is possible again
    const first = plan.dataset.status === undefined;
    plan.dataset.status = s.status;
    if (!first) plan._refresh?.();
  }
}

/* ---------- Device panel ----------
   Laid out like the printers' touchscreens and the slicers' device tab: readouts that open a dialog
   (keypad, fans, speed modes), a jog ring for X/Y, Z steps, the extruder and the loaded filament. */
const SPEED_MODES = [[4, "Ludicrous", 166], [3, "Sport", 124], [2, "Standard", 100], [1, "Silent", 50]];
const KP_HELP = {
  nozzle: "Target temperature of the nozzle. Extruding needs at least 170 °C.",
  bed: "The heated bed keeps the first layer stuck to the plate.",
  chamber: "A warm chamber helps materials that warp, such as ABS and ASA.",
};
const PANEL = { fine: false, lock: null, rows: null };
// Which sensor and MCU rows the panel drew: one that appears or drops out (unplugged thermistor) redraws it
const panelRows = (s) => [...(s.sensors || []).map((x) => x.id), "|", ...(s.mcus || []).map((m) => m.id)].join("\n");
const ICONS = {
  nozzle: "M8 3h8v6H8zM6 9h12v5H6zM10 14h4l-1.2 4h-1.6zM12 20.5v.5",
  bed: "M3 17h18v3H3zM8 14c-1.2-1.6 1.2-2.6 0-4.5M12 14c-1.2-1.6 1.2-2.6 0-4.5M16 14c-1.2-1.6 1.2-2.6 0-4.5",
  chamber: "M4 3h16v18H4zM7 6h10v9H7zM8 18h3",
  sensor: "M10 13.6V5a2 2 0 1 1 4 0v8.6a4.5 4.5 0 1 1-4 0zM12 9v6",
  fan: "M12 10.4a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 0 0 0-3.2zM12 10.4C11 6 13.5 3.5 16 5c1.5 1-1 4-4 5.4M13.4 12.8c4 1.8 4.4 5.4 1.6 6.2-1.8.5-3-3.1-3-6.2M10.6 12.8C7 15.5 3.7 14 4.2 11.2c.3-1.8 4-1.8 6.4.4",
  gauge: "M4 17a8 8 0 1 1 16 0M12 17l4-5M6.5 13l1 .6M12 9v1.2M17.5 13l-1 .6",
  bulb: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z",
  stop: "M8.3 2.5h7.4l5.8 5.8v7.4l-5.8 5.8H8.3l-5.8-5.8V8.3zM12 7v6.5M12 16.6v.4",
  eye: "M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  home: "M4 11l8-7 8 7M6 10v10h12V10M10 20v-5h4v5",
  zoff: "M3 20h18M12 4v12M8.5 7.5L12 4l3.5 3.5M8.5 12.5L12 16l3.5-3.5",
  power: "M12 3v8M7 6.6a7.5 7.5 0 1 0 10 0",
  sd: "M7 3h7l4 4v14H7zM10 6v3M13 6v3",
  calib: "M12 2.5v4M12 17.5v4M2.5 12h4M17.5 12h4M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 11v2",
  macro: "M5 4h14v16H5zM8 8.5h8M8 12h8M8 15.5h5",
  flow: "M3 12h11M10 7.5l4.5 4.5-4.5 4.5M18 5v14M21 8v8",
  drop: "M12 3c3 4.2 6 7.6 6 11a6 6 0 0 1-12 0c0-3.4 3-6.8 6-11z",
  mesh: "M4 4h16v16H4zM4 9.3h16M4 14.6h16M9.3 4v16M14.6 4v16",
  chip: "M7 7h10v10H7zM10 10h4v4h-4zM9.5 3v4M14.5 3v4M9.5 17v4M14.5 17v4M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4",
};
const SVGNS = "http://www.w3.org/2000/svg";
function sv(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  for (const kid of kids) el.append(kid);
  return el;
}
const icon = (name, cls = "ico") => sv("svg", { viewBox: "0 0 24 24", class: cls, "aria-hidden": "true" }, sv("path", { d: ICONS[name] }));
const heaterIcon = (x) => icon(x.kind === "sensor" ? "sensor" : x.kind === "bed" ? "bed" : x.kind === "chamber" ? "chamber" : "nozzle");

// Why the head cannot be moved now ("" = it can). withLock false: leaves out the user's lock, which holds back
// heating, moving and starting but not writing a slot's filament
function motionLock(s, withLock = true) {
  if (S.access === "read") return t("Signed in with the monitoring token: you can watch, but not control.");
  if (s.can_control === false) return s.control_note || t("This printer cannot be controlled.");
  if (withLock && s.locked) return lockedText(s);
  if (!s.online || s.status === "offline") return t("The printer is offline.");
  if (ACTIVE.includes(s.status) || s.status === "busy") return t("Moving is locked while the printer prints or is busy.");
  return "";
}
function tempText(x) {
  const actual = x.actual === null || x.actual === undefined ? "–" : Math.round(x.actual);
  return x.target === null || x.target === undefined ? `${actual} °C` : `${actual} / ${Math.round(x.target)} °C`;
}
// Filaments with several colours: a gradient changes along the filament, "multi" runs its colours side by side
function colorFill(item) {
  const many = ((item && item.colors) || []).filter(Boolean);
  if (many.length > 1) {
    if (item.color_type === "gradient") return `linear-gradient(90deg, ${many.join(", ")})`;
    const step = 100 / many.length;
    return `linear-gradient(90deg, ${many.map((c, i) => `${c} ${(i * step).toFixed(1)}% ${((i + 1) * step).toFixed(1)}%`).join(", ")})`;
  }
  return (item && item.color) || "";
}
// What a printer slot shows: a several-coloured spool of the library says more than the printer's one colour
const slotLook = (f) => (f && f.spool && (f.spool.colors || []).length > 1 ? f.spool : f);
const fillOf = (f) => colorFill(slotLook(f)) || "transparent";
const inkOf = (f) => { const x = slotLook(f) || {}; return inkFor((x.colors || [])[0] || x.color); };
const RAINBOW = ["#e53935", "#fb8c00", "#fdd835", "#43a047", "#1e88e5", "#8e24aa"];

// Colours of a spool: one, or several as a gradient or side by side
function colorEditor(start) {
  let kind = (start.colors || []).length > 1 ? start.color_type || "multi" : "single";
  let colors = (start.colors || []).length > 1 ? [...start.colors] : [start.color || "#808080"];
  const box = h("div", { class: "color-editor" });
  const type = h("select", { "aria-label": t("Colour type") },
    [["single", t("One colour")], ["gradient", t("Gradient – changes along the filament")], ["multi", t("Several colours side by side")]]
      .map(([value, label]) => h("option", { value }, label)));
  const preview = h("i", { class: "color-preview" });
  const look = () => ({ color: colors[0], colors: kind === "single" ? [] : colors, color_type: kind });
  const draw = () => {
    if (kind === "single") colors = colors.slice(0, 1);
    while (kind !== "single" && colors.length < 2) colors.push(colors.length ? "#ffffff" : "#808080");
    type.value = kind;
    preview.style.background = colorFill(look());
    box.replaceChildren(h("div", { class: "row" }, type, preview),
      h("div", { class: "color-list" }, colors.map((c, i) => h("span", { class: "color-item" },
        h("input", { type: "color", value: c.toLowerCase(), "aria-label": t("Colour {n}", { n: i + 1 }),
          oninput: (e) => { colors[i] = e.target.value; preview.style.background = colorFill(look()); } }),
        kind !== "single" && colors.length > 2 ? h("button", { type: "button", class: "ghost", "aria-label": t("Remove colour {n}", { n: i + 1 }),
          onclick: () => { colors.splice(i, 1); draw(); } }, "−") : null)),
        kind !== "single" && colors.length < 8 ? h("button", { type: "button", class: "ghost", onclick: () => { colors.push(colors[colors.length - 1]); draw(); } }, t("+ colour")) : null,
        kind === "gradient" ? h("button", { type: "button", class: "ghost", onclick: () => { colors = [...RAINBOW]; draw(); } }, t("Rainbow")) : null));
  };
  type.addEventListener("change", () => { kind = type.value; draw(); });
  draw();
  return {
    el: box,
    set(color, list, ctype) {
      const many = (list || []).filter(Boolean);
      kind = many.length > 1 ? (ctype === "gradient" ? "gradient" : "multi") : "single";
      colors = many.length > 1 ? many.map((c) => c.toLowerCase()) : [(color || colors[0]).toLowerCase()];
      draw();
    },
    value: () => ({ color: colors[0], colors: kind === "single" ? [] : [...colors], color_type: kind }),
  };
}

function inkFor(color) {   // readable text on a filament colour
  const m = /^#?([0-9a-f]{6})/i.exec(color || "");
  if (!m) return "";
  const n = parseInt(m[1], 16);
  return 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255) > 150 ? "#15181b" : "#ffffff";
}
function fanSummary(s) {
  const running = s.fans.filter((f) => (f.speed || 0) > 0.01);
  return running.length ? t("{n} running", { n: running.length }) : t("All off");
}
function speedText(s) {
  const mode = SPEED_MODES.find(([level]) => level === s.speed_level);
  if (mode) return `${t(mode[1])} · ${mode[2]} %`;
  return s.speed_factor ? `${Math.round(s.speed_factor * 100)} %` : "–";
}
const jogStep = (big) => (PANEL.fine ? (big ? 1 : 0.1) : (big ? 10 : 1));
const activeNozzle = (s) => {
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle");
  return nozzles.find((x) => x.label === s.active_tool) || nozzles[0];
};
function slotTag(f) {
  if (f.slot === "ext") return "Ext";
  if (f.slot === "ext-l" || f.slot === "ext-r") return f.slot === "ext-l" ? "ExtL" : "ExtR"; // an H2's per nozzle
  const head = /^ext-(\d+)$/.exec(f.slot);          // a SwapTek head's own spool: virtual slot 256 − head
  if (head) return `Ext${256 - Number(head[1])}`;
  const ams = /^(\d+)-(\d+)$/.exec(f.slot);
  if (ams) {
    const unit = Number(ams[1]);
    if (unit > 128) return `HT${unit - 128}`;        // AMS HT "129-1" → HT1
    // AMS 1 slot 2 → A2; the built-in AMS of a tool changer ("33-8") is one unit, its slot number is enough
    return unit <= 26 ? `${String.fromCharCode(64 + unit)}${ams[2]}` : ams[2];
  }
  return /^\d+$/.test(f.slot) ? String(Number(f.slot) + 1) : f.label;
}

function polar(r, deg) {
  const a = (deg * Math.PI) / 180;
  return [110 + r * Math.cos(a), 110 + r * Math.sin(a)];
}
function sector(r0, r1, a0, a1) {
  const [x0, y0] = polar(r1, a0), [x1, y1] = polar(r1, a1), [x2, y2] = polar(r0, a1), [x3, y3] = polar(r0, a0);
  return `M${x0} ${y0}A${r1} ${r1} 0 0 1 ${x1} ${y1}L${x2} ${y2}A${r0} ${r0} 0 0 0 ${x3} ${y3}Z`;
}

// X/Y ring: inner ring = small step, outer ring = large step, home in the middle
function jogRing(locked, jog, home) {
  const R = [34, 67, 106];
  const svg = sv("svg", { viewBox: "0 0 220 220", class: "jog", role: "group", "aria-label": t("Move X and Y"), "aria-disabled": locked ? "true" : null });
  const press = (el, fn) => {
    el.addEventListener("click", () => !locked && fn());
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (!locked) fn(); }
    });
  };
  for (const [axis, sign, deg, label] of [["y", 1, -90, "Y"], ["x", 1, 0, "X"], ["y", -1, 90, "−Y"], ["x", -1, 180, "−X"]]) {
    for (const big of [false, true]) {
      const seg = sv("path", {
        d: sector(big ? R[1] : R[0], big ? R[2] : R[1], deg - 45, deg + 45), class: `jog-seg ${big ? "outer" : "inner"}`,
        role: "button", tabindex: locked ? null : "0",
        "aria-label": `${label} ${sign > 0 ? "+" : "−"}${jogStep(big)} mm`,
      });
      press(seg, () => jog(axis, sign * jogStep(big)));
      svg.append(seg);
    }
    const [x, y] = polar((R[1] + R[2]) / 2, deg);
    svg.append(sv("text", { x, y, class: "axis" }, label));
  }
  // step sizes on the diagonals, as on the touchscreen
  for (const [deg, sign] of [[-45, "+"], [135, "−"]]) {
    for (const big of [false, true]) {
      const [x, y] = polar(big ? (R[1] + R[2]) / 2 + 4 : (R[0] + R[1]) / 2, deg);
      svg.append(sv("text", { x, y, class: "step" }, `${sign}${jogStep(big)}`));
    }
  }
  const hub = sv("g", { class: "jog-home", role: "button", tabindex: locked ? null : "0", "aria-label": t("Home all axes") },
    sv("circle", { cx: 110, cy: 110, r: R[0] - 5 }),
    sv("path", { d: ICONS.home, transform: "translate(95 95) scale(1.25)" }));
  press(hub, home);
  svg.append(hub);
  return svg;
}

function positionText(s) {
  const parts = [];
  if (s.position) parts.push(...["X", "Y", "Z"].map((a, i) => h("span", {}, `${a} `, h("b", {}, s.position[i].toFixed(1)))));
  if (s.motion && s.homed !== undefined && s.position && s.homed !== "xyz") parts.push(h("span", { class: "chip off" }, t("not homed")));
  return parts;
}

function filamentStrip(s) {
  // Printers that store material and colour per slot (Creator 5, Bambu AMS): a tile opens the dialog while the printer is idle
  const pick = s.can_set_slots && !motionLock(s, false) && PANEL.act;
  return h("div", { class: "fil-strip", id: "dev-filaments" }, s.filaments.map((f) => {
    const [material, ...rest] = (f.material || "").split(" ");
    const empty = f.present === false || !f.material;
    // the active head's tile: a head of its own (U1) or the tray that feeds it (Bambu tool changers, two nozzles)
    const feeding = s.active_tool && (f.label === s.active_tool || (f.loaded && f.head === s.active_tool));
    return h(pick ? "button" : "div", { class: "fil-tile" + (empty ? " empty" : "") + (feeding ? " active" : ""),
      title: [f.label, f.vendor, f.material].filter(Boolean).join(" · "),
      type: pick ? "button" : null, onclick: pick ? () => slotDialog(s, f) : null },
      h("small", {}, slotTag(f)),
      h("div", { class: "fil-body", style: f.color && !empty ? `--fil:${fillOf(f)};--fil-ink:${inkOf(f)}` : "" }, material || "?"),
      h("small", { class: "muted" }, f.remaining !== null && f.remaining !== undefined ? `${f.remaining} %` : rest.join(" ")));
  }));
}

function buildPanel(s, act) {
  const ctl = s.can_control !== false && S.access !== "read";
  const lock = motionLock(s);
  PANEL.lock = lock;
  PANEL.rows = panelRows(s);
  const quiet = (action, params) => act(action, params, "", true)();
  const nozzle = activeNozzle(s);
  const nozzles = s.heaters.filter((x) => x.kind === "nozzle");

  // The panel is built once and then only updated: a dialog opened from it reads the printer as it is now
  const live = () => S.states[s.id] || s;
  const row = (ico, label, value, onclick, disabled, valueAttrs = {}) => h("button", { class: "dev-row", type: "button", onclick, disabled },
    ico, h("span", {}, h("small", {}, label), h("b", valueAttrs, value)), h("i", { class: "chev", "aria-hidden": "true" }, "›"));
  const info = (ico, label, value, id) => h("div", { class: "dev-row" }, ico,      // a value to read, no button
    h("span", {}, h("small", {}, label), h("b", { id }, value)));
  const sensor = (x) => h("div", { class: "dev-row" }, heaterIcon(x),     // a plain sensor is no button
    h("span", {}, h("small", {}, x.label), h("b", { "data-temp": x.id }, tempText(x))));
  const readouts = h("div", { class: "dev-list" },
    s.heaters.map((x) => (x.settable ? row(heaterIcon(x), x.label, tempText(x), () => keypad(x, act), !ctl, { "data-temp": x.id }) : sensor(x))),
    (s.sensors || []).map(sensor),
    s.fans.length ? row(icon("fan"), t("Fans"), fanSummary(s), () => fanDialog(s, act), !ctl || !s.fans.some((f) => f.settable), { id: "dev-fans" }) : null,
    s.motion || s.can_speed ? row(icon("gauge"), t("Speed"), speedText(s), () => speedDialog(s, act), !ctl, { id: "dev-speed" }) : null,
    s.z_offset === null || s.z_offset === undefined ? null
      : row(icon("zoff"), t("Z offset"), `${fmtZ(s.z_offset)} mm`, () => zDialog(s), !ctl || !s.online, { id: "dev-z" }),
    s.auto_off ? row(icon("power"), t("Switch off after print"), autoOffText(s), () => autoOffDialog(s, act), !ctl, { id: "dev-auto-off" }) : null,
    s.flow_mm3s === null || s.flow_mm3s === undefined ? null : info(icon("flow"), t("Flow"), flowText(s), "dev-flow"),
    s.bed_mesh ? info(icon("mesh"), t("Bed flatness"), meshText(s), "dev-mesh") : null,
    s.host || s.kind === "moonraker" ? info(icon("chip"), t("Printer computer"), hostText(s), "dev-host") : null,
    s.ams?.length ? info(icon("drop"), t("AMS humidity"), amsText(s), "dev-ams") : null,
    s.purifier ? info(icon("fan"), t("Air purifier"), purifierText(s), "dev-purifier") : null,
    s.can_run_macros ? row(icon("macro"), t("Macros"), t("Choose …"), () => macroDialog(live(), act), !ctl || !!motionLock(s)) : null,
    hasCalibration(s) ? row(icon("calib"), t("Calibrate"), calibrationText(s), () => calibrationDialog(live(), act), !ctl, { id: "dev-cal" }) : null,
    s.can_manage_storage ? row(icon("sd"), t("Storage"), storageText(s), () => storageDialog(s), !s.online, { id: "dev-storage" })
      : s.disk_free_gb === null || s.disk_free_gb === undefined ? null : h("div", { class: "dev-row" }, icon("sd"),
        h("span", {}, h("small", {}, t("Storage")), h("b", { id: "dev-storage" }, storageText(s)))),
    s.light === null || s.light === undefined ? null : h("div", { class: "dev-row" }, icon("bulb"),
      h("span", {}, h("small", {}, t("Lighting")), h("b", { id: "dev-light-text" }, s.light ? t("on") : t("off"))),
      h("button", { class: "switch", type: "button", role: "switch", id: "dev-light", "aria-checked": String(!!s.light), "aria-label": t("Lighting"), disabled: !ctl,
        onclick: (e) => quiet("set_light", { on: e.currentTarget.getAttribute("aria-checked") !== "true" }) })));

  const steps = h("div", { class: "seg", role: "group", "aria-label": t("Step size") },
    [[false, "1 · 10 mm"], [true, "0.1 · 1 mm"]].map(([fine, label]) => h("button", { type: "button", "aria-pressed": String(PANEL.fine === fine),
      onclick: () => { PANEL.fine = fine; renderControl(); } }, label)));
  const zcol = h("div", { class: "z-col", role: "group", "aria-label": t("Z axis") }, h("small", {}, "Z"),
    [[1, true], [1, false], [-1, false], [-1, true]].map(([sign, big]) => h("button", { class: "z-btn", type: "button", disabled: !!lock,
      onclick: () => quiet("jog", { axis: "z", distance: sign * jogStep(big) }) }, `${sign > 0 ? "↑ +" : "↓ −"}${jogStep(big)}`)));
  const motion = s.motion ? h("div", { class: "dev-motion" },
    h("div", { class: "jog-wrap" },
      jogRing(!!lock, (axis, distance) => quiet("jog", { axis, distance }), act("home", {})), zcol),
    h("div", { class: "row dev-under" }, steps, h("span", { class: "facts", id: "dev-pos" }, positionText(s))),
    h("small", { class: "hint" }, t("↑ = more distance between nozzle and bed"))) : null;

  const extruder = s.motion && nozzle ? h("div", { class: "extruder" },
    nozzles.length > 1 ? h("div", { class: "head-chips" }, nozzles.map((x, i) => {
      const fil = s.filaments.find((f) => f.label === x.label);
      return h("button", { type: "button", class: "head-chip" + (x === nozzle ? " active" : ""), title: x.label, disabled: !ctl,
        style: fil && fil.color ? `--chip:${fillOf(fil)};--chip-ink:${inkOf(fil)}` : "", onclick: () => keypad(x, act) }, String(i + 1));
    })) : null,
    h("button", { class: "round-btn ex-btn", type: "button", "aria-label": t("Retract 10 mm"), title: t("Retract 10 mm"),
      onclick: () => act("extrude", { heater: nozzle.id, length: -10 })() }, "▲"),
    h("div", { class: "ex-body" }, icon("nozzle", "ico big"), h("small", {}, nozzle.label), h("b", { "data-temp": nozzle.id }, tempText(nozzle))),
    h("button", { class: "round-btn ex-btn", type: "button", "aria-label": t("Extrude 10 mm"), title: t("Extrude 10 mm"),
      onclick: () => act("extrude", { heater: nozzle.id, length: 10 })() }, "▼"),
    h("small", { class: "muted", id: "ex-hint" }),
    nozzles.length > 1 ? h("small", { class: "muted" }, t("Only the active head can extrude.")) : null) : null;

  PANEL.act = act;           // the filament strip is rebuilt on every update and opens its dialog with it
  return h("div", { class: "card device" },
    h("div", { class: "card-head" }, h("h3", {}, t("Device")), lock && s.motion ? h("span", { class: "chip off", title: lock }, t("Movement locked")) : null),
    h("div", { class: "device-grid" }, readouts, motion, extruder),
    mcuDetails(s),
    s.filaments.length ? h("div", {}, h("h4", { class: "dev-sub" }, t("Filament")), filamentStrip(s),
      s.can_set_slots && !motionLock(s, false) ? h("small", { class: "muted" },
        s.kind === "bambu" || s.filaments.some((f) => /^(gate\d+|lane:)/.test(f.slot))
          ? t("Tap a slot to enter its filament on the printer.")
          : t("Tap a head to enter its filament on the printer.")) : null) : null,
    s.totals || s.print_hours ? h("p", { class: "muted dev-totals", id: "dev-totals" }, totalsText(s)) : null,
    lock && s.can_control !== false && s.motion ? h("p", { class: "muted dev-lock" }, lock) : null);
}

const fmtZ = (v) => (v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : "±"}${Math.abs(v).toFixed(2)}`);
const autoOffText = (s) => (s.auto_off && s.auto_off.on ? t("after {n} min", { n: s.auto_off.minutes }) : t("off"));
const fmtHours = (h) => Math.round(h).toLocaleString(locale());
const fmtDec = (v, digits) => v.toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
// The volume extruded right now (only while a print runs), the loaded bed mesh, the printer's own computer
const flowText = (s) => (ACTIVE.includes(s.status) && s.flow_mm3s !== null && s.flow_mm3s !== undefined
  ? t("{flow} mm³/s", { flow: fmtDec(s.flow_mm3s, 1) }) : "–");
const meshText = (s) => (s.bed_mesh ? t("{range} mm height difference ({points} points)",
  { range: fmtDec(s.bed_mesh.range_mm, 2), points: s.bed_mesh.points }) : "–");
// The humidity in each AMS with a sensor, and the drying time left where it dries
const amsText = (s) => (s.ams || []).map((u) => [
  t("{label}: {pct} % humidity", { label: u.label, pct: u.humidity_pct }),
  u.temp_c === null || u.temp_c === undefined ? null : `${fmtDec(u.temp_c, 1)} °C`,
  u.dry_min ? t("drying, {time} left", { time: fmtDur(u.dry_min * 60) }) : null,
].filter(Boolean).join(" · ")).join(" | ") || "–";
const purifierText = (s) => (s.purifier?.hours === null || s.purifier?.hours === undefined ? t("attached")
  : t("filter fan ran {h} h", { h: fmtDec(s.purifier.hours, 1) }));
// A fan AMPI cannot set: its speed, and the rpm where it has a tachometer
const fanInfo = (f) => `${Math.round((f.speed || 0) * 100)} %` + (f.rpm === null || f.rpm === undefined ? ""
  : ` · ${t("{rpm} rpm", { rpm: Math.round(f.rpm).toLocaleString(locale()) })}`);
const mcuText = (m) => [
  m.name ? t("MCU {name}", { name: m.name }) : t("MCU"),
  m.version ? t("version {version}", { version: m.version }) : null,
  m.awake_s === null || m.awake_s === undefined ? null : t("awake {s} s", { s: fmtDec(m.awake_s, 3) }),
  m.retransmits === null || m.retransmits === undefined ? null : t("{n} retransmitted", { n: m.retransmits }),
  m.invalid === null || m.invalid === undefined ? null : t("{n} invalid bytes", { n: m.invalid }),
].filter(Boolean).join(" · ");
const mcuDetails = (s) => (s.mcus || []).length
  ? h("details", { class: "dev-mcus", id: "dev-mcus" }, h("summary", {}, t("MCUs")),
      s.mcus.map((m) => h("p", { class: "muted small", "data-mcu": m.id }, mcuText(m))))
  : null;
const hostText = (s) => {
  const x = s.host || {};
  const parts = [x.cpu_temp === null || x.cpu_temp === undefined ? null : t("CPU {temp} °C", { temp: x.cpu_temp }),
    x.mem_free_pct === null || x.mem_free_pct === undefined ? null : t("{mem} % memory free", { mem: x.mem_free_pct })];
  return parts.filter(Boolean).join(" · ") || "–";
};
// The printer's own counters if it has them, otherwise the hours entered in the settings plus those AMPI recorded
const totalsText = (s) => (s.totals
  ? (s.totals.filament_m == null ? t("Printer total: {h} h of printing", { h: fmtHours(s.totals.print_h) })
    : t("Printer total: {m} m of filament, {h} h of printing", {
      m: Math.round(s.totals.filament_m).toLocaleString(locale()), h: fmtHours(s.totals.print_h) }))
  : t("Print hours: {h} h ({before} h entered, {ampi} h recorded by AMPI)", {
    h: fmtHours(s.print_hours.entered_h + s.print_hours.recorded_h), before: fmtHours(s.print_hours.entered_h),
    ampi: fmtHours(s.print_hours.recorded_h) }));

function updatePanel(s) {
  // Values change all the time; the layout only when the lock or the sensor/MCU rows change (and no dialog is open)
  if ((motionLock(s) !== PANEL.lock || panelRows(s) !== PANEL.rows) && !$("#panel-dialog").open
      && $("#control .device")) return renderControl();
  for (const el of document.querySelectorAll("[data-temp]")) {
    const x = s.heaters.find((y) => y.id === el.dataset.temp) || (s.sensors || []).find((y) => y.id === el.dataset.temp);
    if (x) el.textContent = tempText(x);
  }
  for (const f of s.fans) {
    // Number and slider follow what the printer reports, so a value it did not take does not stay on screen;
    // only a slider that is being dragged right now is left alone
    const range = document.querySelector(`[data-fan-range="${CSS.escape(f.id)}"]`);
    if (range?.dataset.dragging) continue;
    const pct = Math.round((f.speed || 0) * 100);
    const el = document.querySelector(`[data-fan="${CSS.escape(f.id)}"]`);
    if (el) el.textContent = `${pct} %`;
    if (range) range.value = pct;
    const info = document.querySelector(`[data-fan-info="${CSS.escape(f.id)}"]`);
    if (info) info.textContent = fanInfo(f);
  }
  const set = (sel, text) => { const el = $(sel); if (el) el.textContent = text; };
  set("#dev-fans", fanSummary(s));
  set("#dev-speed", speedText(s));
  set("#dev-z", `${fmtZ(s.z_offset)} mm`);
  set("#z-now", `${fmtZ(s.z_offset)} mm`);
  set("#dev-auto-off", autoOffText(s));
  set("#dev-cal", calibrationText(s));
  if (s.totals || s.print_hours) set("#dev-totals", totalsText(s));
  set("#dev-flow", flowText(s));
  set("#dev-mesh", meshText(s));
  set("#dev-host", hostText(s));
  for (const el of document.querySelectorAll("[data-mcu]")) {
    const m = (s.mcus || []).find((y) => y.id === el.dataset.mcu);
    if (m) el.textContent = mcuText(m);
  }
  set("#dev-ams", amsText(s));
  set("#dev-purifier", purifierText(s));
  set("#dev-storage", storageText(s));
  set("#dev-light-text", s.light ? t("on") : t("off"));
  $("#dev-light")?.setAttribute("aria-checked", String(!!s.light));
  $("#dev-pos")?.replaceChildren(...positionText(s));
  $("#dev-filaments")?.replaceWith(filamentStrip(s));
  const nozzle = activeNozzle(s);
  const cold = !nozzle || nozzle.actual === null || nozzle.actual === undefined || nozzle.actual < 170;
  document.querySelectorAll(".ex-btn").forEach((b) => (b.disabled = !!motionLock(s) || cold));
  set("#ex-hint", cold ? t("Heat the nozzle to 170 °C to extrude.") : t("10 mm per press"));
}

/* Dialogs styled like the touchscreen pages */
$("#panel-dialog").addEventListener("click", (e) => {
  const d = e.currentTarget, r = d.getBoundingClientRect();     // a click on the backdrop closes it
  if (e.target === d && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) d.close();
});

function openPanelDialog(title, ...body) {
  const d = $("#panel-dialog");
  d.onkeydown = null;
  d.replaceChildren(h("div", { class: "pd-head" }, h("h2", {}, title),
    h("button", { type: "button", class: "ghost pd-close", "aria-label": t("Close"), onclick: () => d.close() }, "✕")), ...body);
  d.showModal();
  return d;
}

function keypad(heater, act) {
  const max = heater.kind === "bed" ? 130 : heater.kind === "chamber" ? 80 : 350;
  let value = "";
  const display = h("output", { class: "kp-display" });
  const show = () => (display.textContent = `${value || "–"} °C`);
  const press = (k) => {
    value = k === "del" ? value.slice(0, -1) : value.length < 3 ? (value + k).replace(/^0+(?=\d)/, "") : value;
    show();
  };
  const send = async (target) => {
    if (target > max) return toast(t("At most {max} °C.", { max }), "warn");
    $("#panel-dialog").close();
    await act("set_temperature", { heater: heater.id, target })();
  };
  const key = (label, k, cls = "") => h("button", { type: "button", class: `kp-key ${cls}`, onclick: () => press(k) }, label);
  show();
  const d = openPanelDialog(heater.label,
    h("div", { class: "kp" },
      h("div", { class: "kp-info" }, heaterIcon(heater), h("p", {}, t("Now"), " ", h("b", { "data-temp": heater.id }, tempText(heater))),
        h("p", { class: "muted" }, t(KP_HELP[heater.kind] || KP_HELP.nozzle))),
      h("div", { class: "kp-pad" }, display,
        h("div", { class: "kp-grid" }, ["1", "2", "3", "4", "5", "6", "7", "8", "9"].map((n) => key(n, n)),
          h("span"), key("0", "0"), key("⌫", "del", "kp-del")),
        h("div", { class: "row kp-actions" },
          h("button", { type: "button", class: "ghost", onclick: () => send(0) }, t("Switch off")),
          h("button", { type: "button", class: "primary", onclick: () => value && send(Number(value)) }, t("Confirm"))))));
  d.onkeydown = (e) => {
    if (/^\d$/.test(e.key)) press(e.key);
    else if (e.key === "Backspace") press("del");
    else if (e.key === "Enter" && value) { e.preventDefault(); send(Number(value)); }
  };
}

function fanDialog(s, act) {
  openPanelDialog(t("Fans"), h("div", { class: "fan-list" }, s.fans.filter((f) => f.settable).map((f) => {
    const pct = Math.round((f.speed || 0) * 100);
    const out = h("b", { "data-fan": f.id }, `${pct} %`);
    const setTo = (v) => { range.value = v; out.textContent = `${v} %`; act("set_fan", { fan: f.id, speed: v / 100 }, "", true)(); };
    const range = h("input", { type: "range", min: 0, max: 100, step: 10, value: pct, "aria-label": f.label, "data-fan-range": f.id,
      oninput: () => { range.dataset.dragging = "1"; out.textContent = `${range.value} %`; },
      onchange: () => { delete range.dataset.dragging; setTo(Number(range.value)); },
      onblur: () => delete range.dataset.dragging });       // let go on the old value: no change event
    return h("div", { class: "fan-item" }, icon("fan"), h("span", {}, f.label), out, range,
      h("div", { class: "seg" }, [0, 50, 100].map((v) => h("button", { type: "button", onclick: () => setTo(v) }, v ? `${v} %` : t("Off")))));
  }), s.fans.filter((f) => !f.settable).map((f) =>     // switched by the printer itself (Klipper [heater_fan])
    h("div", { class: "fan-item" }, icon("fan"), h("span", {}, f.label), h("b", { "data-fan-info": f.id }, fanInfo(f))))));
}

function speedDialog(s, act) {
  openPanelDialog(t("Speed"), h("div", { class: "modes" },
    SPEED_MODES.map(([level, label, pct]) => h("button", { type: "button", class: "mode" + (level === s.speed_level ? " selected" : ""),
      "aria-pressed": String(level === s.speed_level),
      onclick: async () => { $("#panel-dialog").close(); await act("set_speed", { level })(); } }, `${t(label)} (${pct} %)`)),
    h("p", { class: "muted" }, t("Standard is recommended. Sport and Ludicrous are faster but can cost print quality."))));
}

// Z offset in small steps. The dialog counts from its own target, so quick presses add up before the printer's
// next report; the server refuses steps that move too far from what the printer reports.
function zDialog(s) {
  let target = s.z_offset;
  const out = h("output", { class: "kp-display" });
  const show = () => (out.textContent = `${fmtZ(target)} mm`);
  const send = async (value) => {
    const next = Math.round(value * 100) / 100;
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/action`, { method: "POST", body: { action: "set_z_offset", params: { offset: next } } });
      target = next;
    } catch (e) {
      toast(e.message, "warn");
    }
    show();
  };
  show();
  openPanelDialog(t("Z offset"), h("div", { class: "zoff" },
    out,
    h("p", { class: "muted" }, t("The printer reports"), " ", h("b", { id: "z-now" }, `${fmtZ(s.z_offset)} mm`)),
    h("div", { class: "seg" }, [-0.05, -0.01, 0.01, 0.05].map((d) =>
      h("button", { type: "button", onclick: () => send(target + d) }, `${d > 0 ? "+" : "−"}${Math.abs(d).toFixed(2)}`))),
    h("button", { type: "button", class: "ghost", onclick: () => send(0) }, t("Back to 0")),
    h("p", { class: "muted" }, t("+ = more distance between nozzle and bed. Change it in small steps, best while the first layer prints."))));
}

function autoOffDialog(s, act) {
  const now = s.auto_off || { on: false, minutes: 0 };
  const choose = async (on, minutes) => { $("#panel-dialog").close(); await act("set_auto_off", { on, minutes })(); };
  const mode = (selected, label, on, minutes) => h("button", { type: "button", class: "mode" + (selected ? " selected" : ""),
    "aria-pressed": String(selected), onclick: () => choose(on, minutes) }, label);
  openPanelDialog(t("Switch off after print"), h("div", { class: "modes" },
    mode(!now.on, t("Stay on"), false, 0),
    [10, 30, 60].map((m) => mode(now.on && now.minutes === m, t("Switch off {n} min after the print", { n: m }), true, m)),
    h("p", { class: "muted" }, t("The printer switches itself off. AMPI then shows it as offline until it is switched on again."))));
}

// The printer's own macros (ADR 0005): listed when the dialog opens, each started after a confirmation
async function macroDialog(s, act) {
  const list = h("div", { class: "modes" }, h("p", { class: "muted" }, t("Loading …")));
  openPanelDialog(t("Macros"), list,
    h("p", { class: "muted" }, t("AMPI cannot see inside a macro: it may heat and move the printer.")));
  let macros;
  try {
    macros = await api(`/api/printers/${encodeURIComponent(s.id)}/macros`);
  } catch (e) {
    return list.replaceChildren(h("p", { class: "muted" }, e.message));
  }
  if (!macros.length) return list.replaceChildren(h("p", { class: "muted" }, t("The printer has no macros.")));
  list.replaceChildren(...macros.map((m) => h("button", { type: "button", class: "mode", onclick: async () => {
    $("#panel-dialog").close();
    await act("run_macro", { macro: m.id }, t("{name}: run the macro “{macro}”? It may heat and move the printer.", { name: s.name, macro: m.label }))();
  } }, m.label)));
}

// Calibrations the printer runs itself (ADR 0004): the routines it offers, the run in progress, the last result and
// the values AMPI saved (kept across restarts, with the filament a flow calibration measured)
const hasCalibration = (s) => !!((s.calibrations && s.calibrations.length) || s.calibration || s.calibration_result
  || (s.calibration_saved && s.calibration_saved.length));
const calibrationWhat = (c) => [c.label, c.target_label].filter(Boolean).join(" – ");
const calibrationDay = (ts) => new Date(ts * 1000).toLocaleDateString(locale(), { day: "numeric", month: "numeric", year: "numeric" });
const calibrationFilament = (f) => (f ? f.spool || [f.vendor, f.material].filter(Boolean).join(" ") : "");
function calibrationText(s) {
  const run = s.calibration, last = s.calibration_result, saved = (s.calibration_saved || [])[0];
  if (run) return t("running: {calibration}", { calibration: run.label });
  if (last) {
    const value = last.ok ? last.value || t("done") : t("failed");
    return last.applyable && !last.applied ? t("{value} – not kept yet", { value }) : value;
  }
  if (saved) return t("{target}: {value} · {date}", { target: saved.target_label || saved.label,
    value: saved.value || t("done"), date: calibrationDay(saved.at) });
  return t("{n} routines", { n: (s.calibrations || []).filter((c) => c.available).length });
}
// One saved or past result: what, the value (or why it failed), when and with which filament
function calibrationRow(c) {
  const f = c.filament;
  const facts = [calibrationDay(c.at), c.plate_label ? t("on {plate}", { plate: c.plate_label }) : "",
    calibrationFilament(f) ? t("measured with {filament}", { filament: calibrationFilament(f) }) : ""]
    .filter(Boolean).join(" · ");
  return h("li", {},
    f && f.color ? h("i", { class: "swatch", style: `background:${colorFill(f) || "transparent"}` }) : null,
    h("b", {}, calibrationWhat(c)), ": ", c.ok ? c.value || t("done") : `${t("failed")} – ${c.text || ""}`,
    c.ok && c.applyable && !c.applied ? h("span", { class: "chip" }, t("not kept on the printer")) : null,
    c.ok && c.text ? h("span", { class: "chip warn" }, c.text) : null,
    h("br"), h("small", { class: "muted" }, facts));
}
// The saved values, and every result (failed ones too) loaded when the list is opened
function calibrationSaved(s) {
  const saved = s.calibration_saved || [];
  const list = h("ul", {});
  const all = h("details", {}, h("summary", {}, t("All results")), list);
  all.addEventListener("toggle", async () => {
    if (!all.open || list.dataset.loaded) return;
    list.dataset.loaded = "1";
    fill(list, h("li", { class: "muted" }, t("Loading …")));
    try {
      const rows = await api(`/api/printers/${encodeURIComponent(s.id)}/calibrations`);
      fill(list, rows.length ? rows.map(calibrationRow) : h("li", { class: "muted" }, t("No results yet.")));
    } catch (e) {
      delete list.dataset.loaded;
      fill(list, h("li", { class: "muted" }, e.message));
    }
  });
  return h("div", { class: "cal-saved" },
    saved.length ? [h("small", {}, t("Saved values")), h("ul", {}, saved.map(calibrationRow))] : null, all);
}
function calibrationDialog(s, act) {
  const ctl = s.can_control !== false && S.access !== "read";
  const blocked = motionLock(s) || (s.preheat ? t("Preheating is running; stop it before calibrating.") : "");
  const run = s.calibration, last = s.calibration_result;
  const close = () => $("#panel-dialog").close();
  const parts = [];
  if (run) parts.push(h("p", { class: "cal-run" }, h("b", {}, t("running: {calibration}", {
    calibration: [run.label, run.target_label].filter(Boolean).join(" – ") })), run.text ? ` – ${run.text}` : ""));
  if (last) {
    // A result with rows (several targets) names each target in its own row: the heading names only the routine
    // and the plate, so no target and no value shows twice
    const rowList = Array.isArray(last.rows) && last.rows.length ? last.rows : null;
    const what = [last.label, rowList ? "" : last.target_label].filter(Boolean).join(" – ");
    const failed = (text) => text ? `${t("failed")} – ${text}` : t("failed");
    const keep = last.applyable && !last.applied && last.ok;
    const rows = rowList ? h("ul", {}, rowList.map((r) =>
      h("li", {}, `${r.target_label || r.target}: `, r.ok ? (r.value || t("done")) : failed(r.text),
        r.ok && r.text ? h("span", { class: "chip warn" }, r.text) : null))) : null;
    const kept = rowList ? rowList.filter((r) => r.ok).map((r) => `${r.target_label || r.target}: ${r.value || t("done")}`).join(" · ")
      : (last.value || "");
    parts.push(h("div", { class: "cal-result" },
      h("p", {}, h("small", {}, t("Last result")), h("br"), h("b", {}, what),
        rowList ? [last.plate_label ? ` ${t("on {plate}", { plate: last.plate_label })}` : "", last.ok ? "" : `: ${failed(last.text)}`]
          : [": ", last.ok ? (last.value || t("done")) : failed(last.text)],
        last.applied ? h("span", { class: "chip" }, t("kept")) : null), rows,
      keep ? h("button", { class: "plain", type: "button", disabled: !ctl || !!run,
        onclick: async () => { close(); await act("apply_calibration", {}, t("{name}: keep {value} from {calibration} on the printer?",
          { name: s.name, value: kept, calibration: what }))(); } }, rowList ? t("Keep results") : t("Keep result")) : null));
  }
  parts.push(calibrationSaved(s));
  for (const c of s.calibrations || []) {
    const multiBoxes = c.multi && c.targets && c.targets.length ? c.targets.map((x) => {
      const box = h("input", { type: "checkbox", value: x.id });
      return { id: x.id, label: x.label, box, control: h("label", { class: "check" }, box, h("span", {}, x.label)) };
    }) : null;
    const target = !c.multi && c.targets && c.targets.length > 1 ? h("select", { "aria-label": t("Target") },
      c.targets.map((x) => h("option", { value: x.id }, x.label))) : null;
    const plate = c.clear_plate ? h("input", { type: "checkbox" }) : null;
    const savedPlate = (s.calibration_saved || []).find((x) => x.kind === c.kind && x.plate);
    const plateChoice = c.plates && c.plates.length ? h("select", { "aria-label": t("Build plate") },
      c.plates.map((x) => h("option", { value: x.id, selected: x.id === (savedPlate ? savedPlate.plate : c.plate_default) }, x.label))) : null;
    const facts = [c.heats ? t("heats") : "", c.moves ? t("moves") : "", c.clear_plate ? t("uses the build plate") : "",
      c.minutes ? t("about {n} min", { n: c.minutes }) : ""].filter(Boolean).join(" · ");
    const start = h("button", { class: "plain", type: "button", disabled: true }, t("Start"));
    const updateStart = () => {
      start.disabled = !ctl || !c.available || !!blocked || !!run || (plate ? !plate.checked : false)
        || (multiBoxes ? !multiBoxes.some((x) => x.box.checked) : false);
    };
    if (plate) plate.addEventListener("change", updateStart);
    if (multiBoxes) multiBoxes.forEach((x) => x.box.addEventListener("change", updateStart));
    updateStart();
    start.addEventListener("click", async () => {
      const chosenList = multiBoxes ? c.targets.filter((x) => multiBoxes.some((b) => b.id === x.id && b.box.checked)) : null;
      const chosen = target ? c.targets.find((x) => x.id === target.value) : (c.targets || [])[0];
      const ids = chosenList ? chosenList.map((x) => x.id) : null;
      let what = [c.label, chosenList ? chosenList.map((x) => x.label).join(", ") : (chosen ? chosen.label : "")].filter(Boolean).join(" – ");
      if (plateChoice) {
        const plateLabel = c.plates.find((x) => x.id === plateChoice.value);
        if (plateLabel) what += ` ${t("on {plate}", { plate: plateLabel.label })}`;
      }
      close();
      const does = c.heats && c.moves ? t("The printer heats and moves.") : c.heats ? t("The printer heats; nothing moves.")
        : c.moves ? t("The printer moves.") : "";
      const question = [t("{name}: start {calibration}?", { name: s.name, calibration: what }), does,
        c.minutes ? t("It takes about {n} min.", { n: c.minutes }) : ""].filter(Boolean).join(" ");
      await act("calibrate", { kind: c.kind, target: ids ? ids.join(",") : (chosen ? chosen.id : ""), plate_clear: plate ? plate.checked : false,
        plate: plateChoice ? plateChoice.value : "" }, question)();
    });
    parts.push(h("div", { class: "cal-item" + (c.available ? "" : " off") },
      h("h4", {}, c.label), facts ? h("small", { class: "muted" }, facts) : null,
      c.note ? h("p", { class: "muted" }, c.note) : null,
      c.available ? h("div", { class: "row" }, multiBoxes ? multiBoxes.map((x) => x.control) : target,
        plateChoice ? h("label", { class: "check" }, h("span", {}, t("Build plate")), plateChoice) : null,
        plate ? h("label", { class: "check" }, plate, h("span", {}, t("The build plate is clear and empty"))) : null, start) : null));
  }
  if (blocked && !run) parts.push(h("p", { class: "muted" }, blocked));
  openPanelDialog(t("Calibrate"), h("div", { class: "cal-list" }, parts));
}

// A file of the printer's storage as a download: a quick look first, so a file that has gone or a printer that is off
// shows a message instead of a failed download; then the browser downloads it directly (with progress, any size)
async function downloadStored(pid, path) {
  const url = `/api/printers/${encodeURIComponent(pid)}/storage/download?path=${encodeURIComponent(path)}`;
  try {
    await api(`${url}&check=1`);
  } catch (e) {
    return toast(e.message, "warn");
  }
  const a = h("a", { href: url, download: path.split("/").pop() });
  document.body.append(a);
  a.click();
  a.remove();
}

const fmtSize = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toLocaleString(locale(), { maximumFractionDigits: 1 })} GB`
  : `${(bytes / 1e6).toLocaleString(locale(), { maximumFractionDigits: 1 })} MB`);
const storageText = (s) => (s.disk_free_gb === null || s.disk_free_gb === undefined ? t("Files on the printer")
  : t("{n} GB free", { n: s.disk_free_gb.toLocaleString(locale(), { maximumFractionDigits: 1 }) }));

// Files in the printer's storage: what takes room, which AMPI sent, and how AMPI tidies up by itself
function storageDialog(s) {
  const pid = encodeURIComponent(s.id);
  const write = S.access !== "read";
  const box = h("div", { class: "storage" });
  const d = openPanelDialog(t("Storage of {name}", { name: s.name }), box);

  async function saveRules(own, days) {
    try {
      await api(`/api/printers/${pid}/storage/settings`, { method: "PUT", body: { own_uploads: own.checked, cache_days: Number(days.value) } });
      toast(t("Saved."));
    } catch (e) {
      toast(e.message, "warn");
    }
  }

  async function load() {
    box.replaceChildren(h("p", { class: "muted" }, t("Reading the printer's storage …")));
    let data;
    try {
      data = await api(`/api/printers/${pid}/storage`);
    } catch (e) {
      return box.replaceChildren(h("p", { class: "muted" }, e.message));
    }
    if (!d.open) return;
    const chosen = new Map();                 // path → size
    const del = h("button", { type: "button", class: "danger", disabled: true, onclick: () => remove() }, t("Delete selected"));
    const tally = () => {
      const size = [...chosen.values()].reduce((a, b) => a + b, 0);
      del.disabled = !chosen.size;
      del.textContent = chosen.size ? t("Delete {n} file(s), {size}", { n: chosen.size, size: fmtSize(size) }) : t("Delete selected");
    };
    const pick = (f, on) => { if (on) chosen.set(f.path, f.size); else chosen.delete(f.path); };
    const folder = (dir) => {
      const boxes = [];
      const rows = dir.files.map((f) => {
        const cb = h("input", { type: "checkbox", disabled: !write || f.in_use, "aria-label": f.name,
          onchange: (e) => { pick(f, e.target.checked); tally(); } });
        boxes.push([cb, f]);
        return h("label", { class: "st-file" + (f.in_use ? " in-use" : "") }, cb,
          h("span", { class: "st-name", title: f.name }, f.name),
          f.own ? h("span", { class: "chip on" }, t("sent by AMPI")) : null,
          f.in_use ? h("span", { class: "chip warn" }, t("running print")) : null,
          h("small", { class: "muted" }, f.modified ? new Date(f.modified * 1000).toLocaleDateString(locale()) : "–"),
          h("small", { class: "st-size" }, fmtSize(f.size)),
          write ? h("button", { type: "button", class: "ghost st-get", title: t("Download"), "aria-label": t("Download {file}", { file: f.name }),
            onclick: (e) => { e.preventDefault(); downloadStored(s.id, f.path); } }, "⤓") : null);
      });
      const all = h("input", { type: "checkbox", disabled: !write || !dir.files.some((f) => !f.in_use),
        "aria-label": t("Select all in “{folder}”", { folder: dir.label }), onchange: (e) => {
          for (const [cb, f] of boxes) if (!cb.disabled) { cb.checked = e.target.checked; pick(f, cb.checked); }
          tally();
        } });
      return h("section", { class: "st-folder" },
        h("div", { class: "st-head" }, all, h("b", {}, dir.label),
          h("span", { class: "muted" }, t("{n} file(s) · {size}", { n: dir.files.length, size: fmtSize(dir.total) }))),
        dir.files.length ? h("div", { class: "st-files" }, rows) : h("p", { class: "muted" }, t("No files.")));
    };
    async function remove() {
      const n = chosen.size;
      if (!n || !(await confirmBox(t("Delete {n} file(s) on {name}? They cannot be restored.", { n, name: s.name }), t("Delete")))) return;
      try {
        const res = await api(`/api/printers/${pid}/storage/delete`, { method: "POST", body: { paths: [...chosen.keys()] } });
        toast(t("{n} file(s) deleted.", { n: res.deleted.length }));
      } catch (e) {
        toast(e.message, "warn");
      }
      if (d.open) load();
    }
    const total = data.folders.reduce((a, dir) => a + dir.total, 0);
    const own = h("input", { type: "checkbox", checked: data.settings.own_uploads, disabled: !write, onchange: () => saveRules(own, days) });
    const choices = [...new Set([0, 7, 14, 30, 60, 90, data.settings.cache_days])].sort((a, b) => a - b);
    const days = h("select", { disabled: !write, onchange: () => saveRules(own, days) },
      choices.map((n) => h("option", { value: n, selected: n === data.settings.cache_days }, n ? t("older than {n} days", { n }) : t("keep"))));
    fill(box,
      h("p", { class: "muted" }, data.free_gb === null || data.free_gb === undefined
        ? t("These folders hold {size}. The printer does not report how much room is left on its card.", { size: fmtSize(total) })
        : t("These folders hold {size}; {free} GB free.", { size: fmtSize(total), free: data.free_gb })),
      ...data.folders.map(folder),
      write ? h("div", { class: "row kp-actions" }, del) : h("p", { class: "muted" }, t("Deleting needs the full access token.")),
      h("h4", { class: "dev-sub" }, t("Tidy up automatically")),
      h("div", { class: "field check" }, own, h("label", { for: own.id = `fld-${++fieldHelpSeq}` }, h("span", {}, t("Delete a file AMPI sent once its print has finished")))),
      data.cache_folder ? h("div", { class: "field" }, labeledField(t("Delete files in the cache"), days)) : null,
      h("p", { class: "muted" }, t("Bambu Studio leaves every print it sends in the cache. AMPI looks every 6 hours, never during a print, and keeps files without a date and those of the running print.")));
  }
  load();
}
