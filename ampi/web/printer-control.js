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
  const cam = s.camera && s.online ? h("aside", { class: "control-cam" }, cameraFor(id, "ctl"), lightBar(s), cameraCheckBox(s)) : null;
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
