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
