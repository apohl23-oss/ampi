"use strict";

/* ---------- Maintenance & statistics ---------- */
// Job results are stored as fixed codes in jobs.jsonl (see records.RESULTS); show them in the UI language
const JOB_RESULTS = { fertig: "Finished", abgebrochen: "Cancelled", Fehler: "Failed", unbekannt: "Unknown" };

/* The AI watcher's report on a finished print: its assessment with suggestions, the image from the end and the
   figures it is based on (duration, layers, temperatures, events). */
async function openReport(uid) {
  let r;
  try {
    r = await api(`/api/jobs/${encodeURIComponent(uid)}/report`);
  } catch (e) {
    toast(e.message, "warn");
    return;
  }
  const sm = r.summary || {};
  const layers = sm.layers || {};
  const facts = [
    [t("Result"), t(JOB_RESULTS[r.result] || r.result || "–")],
    [t("Duration"), sm.duration_min !== null && sm.duration_min !== undefined ? fmtDur(sm.duration_min * 60) : "–"],
    sm.slicer_estimate_min ? [t("Estimated"), fmtDur(sm.slicer_estimate_min * 60)] : null,
    sm.paused_min ? [t("Paused"), fmtDur(sm.paused_min * 60)] : null,
    layers.median_s ? [t("Layer time"), t("median {median} s, longest {longest} s", { median: layers.median_s, longest: layers.longest_s })] : null,
    sm.image_checks && sm.image_checks.count ? [t("Image checks"), String(sm.image_checks.count)] : null,
  ].filter(Boolean);
  const temps = Object.entries(sm.temperatures || {}).map(([heater, x]) => h("li", {},
    t("{heater}: target {target} °C, on average {mean} °C off, at most {largest} °C", { heater, target: x.target_c, mean: x.mean_deviation_c, largest: x.largest_deviation_c })));
  const during = sm.events_during_print || [];
  // The printer's saved calibrations when the print ended: value, age and the filament they were measured with
  const cals = (sm.calibrations || []).map((c) => h("li", {},
    `${[c.routine, c.target].filter(Boolean).join(" – ")}: ${c.value || t("done")}`, " ",
    h("small", { class: "muted" }, [c.days_ago === 0 ? t("today") : c.days_ago === 1 ? t("yesterday")
      : t("{n} days ago", { n: c.days_ago }), c.measured_with ? t("measured with {filament}", { filament: c.measured_with }) : ""]
      .filter(Boolean).join(" · "))));
  openPanelDialog(t("Report: {file}", { file: sm.file || shortFile(r.file) }), h("div", { class: "report" },
    h("p", { class: "muted" }, [r.printer, r.ended ? fmtDate(r.ended) : ""].filter(Boolean).join(" · ")),
    r.image ? imageLink(`/api/images/${encodeURIComponent(r.image)}`, t("Camera image at the end of the print"), "report-image-link",
      h("img", { class: "report-image", src: `/api/images/${encodeURIComponent(r.image)}`, alt: t("Camera image at the end of the print") })) : null,
    h("div", { class: "report-text" }, r.text || ""),
    r.provider ? h("small", { class: "via" }, r.provider) : null,
    h("dl", { class: "report-facts" }, facts.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    temps.length ? [h("h4", { class: "dev-sub" }, t("Temperatures")), h("ul", {}, temps)] : null,
    cals.length ? [h("h4", { class: "dev-sub" }, t("Calibration")), h("ul", {}, cals)] : null,
    during.length ? [h("h4", { class: "dev-sub" }, t("During the print")), h("ul", {}, during.map((x) => h("li", {}, x)))] : null));
}
const tile = (label, value) => h("div", { class: "tile" }, h("small", {}, label), h("strong", {}, String(value)));
function itemText(it) {
  const p = [];
  if (it.interval_h) p.push(t("{done} of {interval} print hours", { done: it.hours_since, interval: it.interval_h }));
  if (it.interval_days) p.push(t("{done} of {interval} days", { done: Math.round(it.days_since), interval: it.interval_days }));
  return p.join(" · ") + (it.due ? ` – ${t("due")}` : "");
}

async function renderCare() {
  const box = $("#care");
  box.replaceChildren(h("p", { class: "muted" }, t("Loading …")));
  try {
    const [maint, stats] = await Promise.all([api("/api/maintenance"), api("/api/stats")]);
    const parts = Object.entries(maint).map(([pid, m]) => {
      const x = stats.totals[pid] || {};
      return h("div", { class: "card" },
        h("div", { class: "card-head" }, h("h2", {}, m.name), h("span", { class: "badge" }, t("{hours} h recorded", { hours: m.print_hours }))),
        h("div", { class: "tiles" }, tile(t("Prints"), x.jobs ?? 0),
          tile(t("Success rate"), x.success_rate !== null && x.success_rate !== undefined ? `${x.success_rate} %` : "–"),
          tile(t("Print hours"), x.hours ?? 0), tile(t("Filament"), x.filament_m ? `${x.filament_m} m` : "–")),
        h("h3", {}, t("Maintenance")),
        m.items.map((it) => h("div", { class: "item" + (it.due ? " due" : "") },
          h("span", {}, it.label, h("br"), h("small", { class: "muted" }, itemText(it))),
          h("button", { class: it.due ? "primary" : "plain", onclick: async () => {
            if (!(await confirmBox(t("Mark “{item}” as done?", { item: it.label }), t("Mark done")))) return;
            try {
              await api(`/api/maintenance/${encodeURIComponent(pid)}/${encodeURIComponent(it.id)}/reset`, { method: "POST" });
              renderCare();
            } catch (e) {
              toast(e.message, "warn");
            }
          } }, t("Mark done")),
          h("div", { class: "progress" }, h("span", { style: `width:${Math.min(100, Math.round(it.fraction * 100))}%` })))),
        h("div", { class: "row" }, h("button", { class: "ghost", onclick: () => editPlan(pid, m) }, t("Edit maintenance plan"))));
    });
    const recent = stats.recent || [];
    parts.push(h("div", { class: "card" }, h("h2", {}, t("Recent prints")),
      recent.length ? h("table", {},
        h("thead", {}, h("tr", {}, [t("Ended"), t("Printer"), t("File"), t("Duration"), t("Result"), t("Report")].map((x) => h("th", {}, x)))),
        h("tbody", {}, recent.map((j) => h("tr", {},
          h("td", {}, j.ended ? fmtDate(j.ended) : "–"), h("td", {}, j.printer), h("td", {}, shortFile(j.file)),
          h("td", {}, fmtDur(j.duration_s)), h("td", {}, t(JOB_RESULTS[j.result] || j.result)),
          h("td", {}, j.has_report ? h("button", { class: "link", type: "button", onclick: () => openReport(j.uid) }, t("Open")) : "–")))))
        : h("p", { class: "muted" }, t("No prints recorded yet. AMPI records every print from now on."))));
    if (!Object.keys(maint).length) parts.unshift(h("p", { class: "muted" }, t("No printer set up yet.")));
    box.replaceChildren(h("div", { class: "grid2" }, parts));
  } catch (e) {
    box.replaceChildren(h("p", { class: "muted" }, e.message));
  }
}

function editPlan(pid, m) {
  const rows = m.items.map((it) => ({ id: it.id, label: it.label, interval_h: it.interval_h || 0, interval_days: it.interval_days || 0 }));
  const table = h("div");
  const draw = () => table.replaceChildren(...rows.map((r, i) => h("div", { class: "row", style: "margin-bottom:8px" },
    h("input", { value: r.label, placeholder: t("Task"), style: "flex:1", oninput: (e) => (r.label = e.target.value) }),
    h("input", { type: "number", min: 0, value: r.interval_h || "", placeholder: t("every … h"), style: "width:110px", oninput: (e) => (r.interval_h = Number(e.target.value) || 0) }),
    h("input", { type: "number", min: 0, value: r.interval_days || "", placeholder: t("every … days"), style: "width:120px", oninput: (e) => (r.interval_days = Number(e.target.value) || 0) }),
    h("button", { class: "ghost", onclick: () => { rows.splice(i, 1); draw(); } }, t("Remove")))));
  draw();
  $("#care").replaceChildren(h("div", { class: "card" }, h("h2", {}, t("Maintenance plan: {name}", { name: m.name })),
    h("p", { class: "hint" }, t("Interval in print hours, in days, or both – whichever comes first makes the task due.")),
    table,
    h("div", { class: "row" },
      h("button", { class: "plain", onclick: () => { rows.push({ label: "", interval_h: 100, interval_days: 0 }); draw(); } }, t("Add task")),
      h("button", { class: "ghost", onclick: renderCare }, t("Cancel")),
      h("button", { class: "primary", onclick: async () => {
        try {
          await api(`/api/maintenance/${encodeURIComponent(pid)}/items`, { method: "PUT", body: rows });
          toast(t("Maintenance plan saved."));
          renderCare();
        } catch (e) {
          toast(e.message, "warn");
        }
      } }, t("Save")))));
}

/* ---------- Events ---------- */
function renderEvents() {
  const items = [...S.events].reverse().slice(0, 150);
  $("#event-list").replaceChildren(...(items.length
    ? items.map((e) => h("li", { class: e.severity }, h("time", {}, fmtDate(e.ts)), h("span", {}, e.text,
      e.kind === "print_report" && e.job ? [" ", h("button", { class: "link", type: "button", onclick: () => openReport(e.job) }, t("Open report"))]
        : e.image ? [" ", h("a", { href: `/api/images/${encodeURIComponent(e.image)}`, target: "_blank", rel: "noopener" }, t("View image"))] : null)))
    : [h("li", {}, h("span", { class: "muted" }, "–"), h("span", { class: "muted" }, t("No events yet.")))]));
}

// The “?” help texts of the settings fields, English; the German texts are the keys of these in i18n/de.json
// (TOOLTIPS.json). Looked up by config path, see helpFor().
const SETTINGS_HELP = {
  "general.language": "Language of the interface, the announcements and the assistant. Applies to every device; a reload is not needed.",
  "printers[].name": "The name shown on the cards, in events and in the assistant's answers. Pick something short you recognise.",
  "printers[].type": "How AMPI talks to this printer. Changing it swaps the fields below; check them afterwards.",
  "printers[].host": "IP address or host name of the printer in your network, e.g. 192.168.1.50. A host name only works if your router resolves it.",
  "printers[].serial": "The printer's serial number. Bambu Lab needs it for the connection; FlashForge shows it in the printer's settings.",
  "printers[].access_code": "The LAN access code or check code from the printer. It is not your Bambu Lab cloud password.",
  "printers[].model": "The model series. AMPI uses it for model-specific messages and researched values; it does not change how the printer is driven.",
  "printers[].control": "Allows AMPI to move the head, set temperatures and start prints. Only works with LAN Only mode and developer mode on the printer.",
  "printers[].port": "Network port of the printer's web interface or API. 80 for the web interface, 7125 for Moonraker directly.",
  "printers[].password": "Only needed if a password is set on the Duet (M551). Leave it empty otherwise.",
  "printers[].api_key": "Only needed if Moonraker requires a key. Leave it empty for the usual local setup.",
  "printers[].camera_url": "Stream address of the camera. Empty means AMPI looks for the usual addresses of the printer type. usb:<name> is a USB camera on AMPI's computer, rpicam:0 a Pi camera module, rtsp://… a network camera (sign-in below).",
  "printers[].camera_user": "The user name of a network camera (rtsp://…), if it asks for one. AMPI signs in with it for the stream and when it reads the camera's streams.",
  "printers[].camera_password": "The password of a network camera. AMPI keeps it apart from the address and hides it like every access code.",
  "printers[].enabled": "Switches this printer off in AMPI without deleting it: no cards, no monitoring, no announcements.",
  "bambu.hms_texts": "Lets AMPI load Bambu Lab's HMS texts once per model, so messages read as text instead of a code. Applies to all Bambu printers.",
  "ai.enabled": "Turns the assistant, the AI image check and the AI watcher on or off. Needs at least one active provider below.",
  "ai.use_tools": "Allows the assistant to control printers through AMPI, always after your confirmation. Off means it only answers and reads status.",
  "ai.image_provider": "Who looks at images: camera checks, the assistant's look at a camera, label photos and the report's picture. If it fails or is off, the others follow in order. The chat keeps the list's order.",
  "ai.timeout_s": "How long AMPI waits for an answer before giving up. Raise it for slow local models or large models.",
  "ai.temperature": "Sampling temperature for OpenAI-compatible providers: low answers more uniformly, high more variably. Only sent when the provider has it switched on.",
  "ai.max_tokens": "Upper limit for the length of one answer, in tokens. Too small cuts answers off; too large only costs memory and time.",
  "ai.extra_instructions": "Text added to the assistant's system prompt, e.g. your shop's tone or house rules. Keep it short.",
  "ai.providers[].name": "A name of your choice, shown in the provider list and in error messages. The order of the list is the fallback order.",
  "ai.providers[].kind": "The API family: OpenAI-compatible covers llama.cpp, Ollama, LM Studio, OpenAI and Gemini; Claude uses Anthropic's API; ChatGPT plan signs in with your ChatGPT account instead of a key.",
  "ai.providers[].enabled": "Only active providers are asked. The first one that answers wins; the rest are fallbacks.",
  "ai.providers[].profile": "The ChatGPT account this provider uses. Sign in under ChatGPT account; on a server, pick the account imported with ampi auth chatgpt import.",
  "ai.providers[].api_key": "Key for this provider. Local models usually need none; cloud providers bill per use.",
  "ai.providers[].model": "Model name as the provider expects it. Empty means the model that is currently loaded.",
  "ai.providers[].effort": "How much the model may think before answering. Low answers fastest and is good for voice commands; high is slower but more careful.",
  "ai.providers[].base_url": "Address of the OpenAI-compatible endpoint, usually ending in /v1. Wrong port or missing /v1 are the usual causes when a test fails.",
  "ai.providers[].send_temperature": "Sends the temperature value with every request. Some models reject it, then switch this off.",
  "tts.provider": "Where announcements are spoken. Browser needs no setup; a server or SSH moves the voice to another machine; ElevenLabs runs in the cloud.",
  "tts.spell_numbers": "Writes numbers out as words before speaking, which some voices pronounce more clearly. Not needed with the browser voice.",
  "tts.openai.base_url": "Address of the speech server, usually ending in /v1, e.g. http://speech-box:8880/v1.",
  "tts.openai.api_key": "Key for the speech server if it needs one. Local servers often accept any value or none.",
  "tts.openai.model": "Model name of the speech server, e.g. tts-1 or the name of a local voice model.",
  "tts.openai.voice": "Voice name the server knows, e.g. alloy or a voice of your local model. The right spelling is in the server's documentation.",
  "tts.openai.format": "Audio format requested from the server. mp3 is smallest, wav is uncompressed, opus is good for speech.",
  "tts.ssh.host": "Target for the SSH call, e.g. user@speech-box.local. Use a dedicated key that only allows the speech command.",
  "tts.ssh.key_file": "Private key AMPI uses for the SSH call. It must be readable by the AMPI user and must not need a passphrase.",
  "tts.ssh.remote_command": "Command that runs on the target and writes audio to stdout. AMPI passes the JSON from below on stdin.",
  "tts.ssh.stdin": "Shape of the text sent to the command: JSON with an input field, or plain text.",
  "tts.ssh.timeout_s": "How long AMPI waits for the speech command. Raise it for long texts on a slow machine.",
  "tts.elevenlabs.api_key": "ElevenLabs API key. Every announcement uses credits from your plan; the same key can serve speech recognition.",
  "tts.elevenlabs.voice_id": "ID of the voice, not its display name. Load voices lists the voice IDs of your account.",
  "tts.elevenlabs.model": "ElevenLabs model. multilingual_v2 sounds best; flash_v2_5 answers faster and costs fewer credits.",
  "tts.elevenlabs.format": "MP3 quality of the audio. Higher bitrate sounds better and uses more bandwidth and storage.",
  "tts.elevenlabs.extra": "Extra voice settings as JSON, e.g. voice_settings with stability and speed. Every announcement uses credits of your plan.",
  "stt.provider": "Where the microphone audio is transcribed. Browser sends it to the browser vendor; a server or SSH keeps it on your machines.",
  "stt.language": "Language code for recognition, e.g. de or en. Empty uses the language set for AMPI.",
  "stt.openai.base_url": "Address of the transcription server, usually ending in /v1.",
  "stt.openai.api_key": "Key for the transcription server if it needs one.",
  "stt.openai.model": "Model name of the transcription server, e.g. whisper-1 or the name of a local whisper model.",
  "stt.ssh.host": "Target for the SSH call that transcribes on another machine, e.g. user@speech-box.local.",
  "stt.ssh.key_file": "Private key for the SSH call. Restrict it on the target to the transcription command.",
  "stt.ssh.remote_command": "Command that reads WAV audio from stdin and writes text to stdout. {lang} is replaced by the language code.",
  "stt.ssh.timeout_s": "How long AMPI waits for the transcription. Raise it for long recordings or a slow machine.",
  "stt.elevenlabs.api_key": "ElevenLabs API key for speech recognition. The key from speech output can be reused if it has access to both.",
  "stt.elevenlabs.model": "ElevenLabs transcription model, e.g. scribe_v2.",
  "announce.enabled": "Master switch for announcements from the server, for every device. The button at the top additionally mutes only this browser.",
  "announce.speak_chat_replies": "Reads the assistant's answers aloud. Off means answers stay silent even when other announcements are spoken.",
  "announce.events.print_started": "Announce when a print starts, including the file and printer.",
  "announce.events.print_finished": "Announce when a print finishes. Useful when you are not in the room.",
  "announce.events.print_paused": "Announce when a print pauses, whether you paused it or the printer did.",
  "announce.events.print_resumed": "Announce when a paused print continues.",
  "announce.events.print_cancelled": "Announce when a print is cancelled.",
  "announce.events.print_error": "Announce when the printer reports an error. Keep this on if you rely on hearing problems.",
  "announce.events.calibration_done": "Announce when a calibration started in AMPI finishes or fails, with its result.",
  "announce.events.printer_alert": "Announce alerts from the printer's own failure detection, e.g. spaghetti detection on a Bambu or Klipper printer.",
  "announce.events.vision_alert": "Announce when AMPI's own image check suspects a failed print.",
  "announce.events.printer_offline": "Announce when a printer can no longer be reached. The delay is set under Monitoring.",
  "announce.events.printer_online": "Announce when a printer is reachable again after an outage.",
  "announce.events.milestone": "Announce the progress milestones set under Monitoring, e.g. 50 and 90 percent.",
  "announce.events.temp_warning": "Announce when a temperature leaves its target for longer than allowed. The rule is under Monitoring.",
  "announce.events.temp_limit": "Announce when a temperature passes the absolute limit set under Monitoring.",
  "announce.events.heating_idle": "Announce when a printer heats without a print running, e.g. after a forgotten preheat.",
  "announce.events.fan_stalled": "Announce when a hotend fan is switched on but does not turn (Klipper printers with a tachometer).",
  "announce.events.ams_humid": "Announce when the humidity in an AMS rises above the limit set under Monitoring.",
  "announce.events.maintenance_due": "Announce when maintenance is due, as counted in the maintenance area.",
  "announce.events.preheat_ready": "Announce when preheating is done and the printer is ready to print.",
  "announce.events.preheat_end": "Announce when preheating ends, including when it ends without a print.",
  "announce.events.queue_added": "Announce when a file is added to the print queue.",
  "announce.events.queue_started": "Announce when the queue starts a copy of a series.",
  "announce.events.queue_next": "Announce when the plate must be cleared for the next copy of a series.",
  "announce.events.queue_done": "Announce when a queue series is complete.",
  "announce.events.queue_failed": "Announce when the queue stops because a print failed.",
  "announce.events.process_alert": "Announce when the AI watcher sees a print stuck or a spool running out.",
  "announce.events.print_report": "Announce when the AI report after a print is ready.",
  "announce.events.emergency_stop": "Announce when the emergency stop is used. Keep this on.",
  "announce.quiet_hours.enabled": "Suppresses announcements during the time window below. Critical alerts can still be spoken.",
  "announce.quiet_hours.start": "Start of the quiet time, in the server's local time. Overnight windows are allowed (e.g. 22:00 to 07:00).",
  "announce.quiet_hours.end": "End of the quiet time, in the server's local time.",
  "announce.quiet_hours.allow_critical": "Critical alerts such as an emergency stop are still announced during quiet hours.",
  "rules.offline_after_s": "How long a printer may be unreachable before AMPI reports it. Too short reacts to short network hiccups.",
  "rules.milestones": "Progress percentages that trigger an announcement, separated by commas, e.g. 50, 90.",
  "rules.temp_deviation.enabled": "Watches whether nozzle, bed or chamber stay near their target during a print.",
  "rules.temp_deviation.delta_c": "How far a temperature may drift from its target before it counts as a deviation.",
  "rules.temp_deviation.after_s": "How long the deviation must last before AMPI reacts. Short values react to sensor noise.",
  "rules.temp_deviation.action": "What AMPI does on a deviation: just announce, pause the print, switch the heaters off, or both.",
  "rules.temp_limit.enabled": "Watches absolute maximum temperatures, independent of the target temperature.",
  "rules.temp_limit.nozzle_c": "Highest allowed nozzle temperature. Keep it at or below what the printer's hotend may reach.",
  "rules.temp_limit.bed_c": "Highest allowed bed temperature. Keep it within the bed's specification.",
  "rules.temp_limit.chamber_c": "Highest allowed chamber temperature, for printers that report one.",
  "rules.temp_limit.action": "What AMPI does when a limit is exceeded. Switching the heaters off is the safe choice.",
  "rules.heating_idle.enabled": "Watches printers that heat without a print, e.g. after a forgotten preheat.",
  "rules.heating_idle.after_min": "How many minutes a printer may heat without a print before AMPI reacts.",
  "rules.heating_idle.action": "Just announce, or switch the heaters off as well.",
  "rules.fan_watch.enabled": "Watches hotend fans with a tachometer (Klipper, e.g. Snapmaker U1): one that is on but stands still lets the filament soften above the nozzle. A fan counts once AMPI has seen it turning.",
  "rules.fan_watch.after_s": "How long a hotend fan may stand still while it is switched on before AMPI reacts.",
  "rules.fan_watch.action": "What AMPI does when a hotend fan stopped: just announce, pause the print, switch the heaters off, or both.",
  "rules.ams_humidity.enabled": "Announces when the humidity in a Bambu AMS with a sensor rises above the limit: the desiccant is used up.",
  "rules.ams_humidity.max_pct": "Relative humidity in the AMS from which AMPI announces it. Below about 20 % suits most filaments; nylon and TPU need it drier.",
  "materials.profiles[].name": "Material name as it appears in the filament library. A spool finds its profile by the beginning of its filament name.",
  "materials.profiles[].nozzle": "Nozzle temperature AMPI sets when you preheat this material.",
  "materials.profiles[].nozzle_min": "Lower end of the recommended nozzle range for this material.",
  "materials.profiles[].nozzle_max": "Upper end of the recommended nozzle range for this material.",
  "materials.profiles[].bed": "Bed temperature AMPI sets when you preheat this material.",
  "materials.profiles[].bed_min": "Lower end of the recommended bed range for this material.",
  "materials.profiles[].bed_max": "Upper end of the recommended bed range for this material.",
  "materials.profiles[].soak_min": "Minutes the bed alone heats before the print, so a closed chamber warms up. Open printers skip this.",
  "materials.profiles[].enclosure": "Marks materials that should be printed in a closed chamber. The assistant uses this in its preheat and advice.",
  "materials.profiles[].notes": "Free text about this material, shown in the profile. Not used for calculations.",
  "materials.hold_min": "After preheating AMPI keeps the heaters on this long, then switches them off unless a print has started.",
  "costs.currency": "Currency the entered prices are kept in. Changing it converts every amount with the exchange rates below.",
  "costs.display_currency": "Currency shown in reports and offers. Empty keeps the same currency as the prices.",
  "costs.electricity_per_kwh": "Your electricity price per kilowatt hour. Used with the printer's power values to work out energy cost.",
  "costs.labour_per_h": "What one hour of your work costs. Used for preparation and finishing times.",
  "costs.prep_min": "Minutes per order for preparing files and printer, charged at the hourly rate.",
  "costs.post_min": "Minutes per piece for removing supports and finishing, charged at the hourly rate.",
  "costs.failure_pct": "Share added to cover failed prints. Raise it if you often print difficult parts.",
  "costs.packaging": "Packaging cost per order, added once.",
  "costs.shipping": "Shipping cost per order, added once.",
  "costs.setup_fee": "Fixed fee per order, on top of time and material.",
  "costs.ai_per_check": "Cost of one cloud image check. Local models cost only electricity, so 0 is right for them.",
  "costs.markup_pct": "Profit margin added on top of the calculated cost.",
  "costs.vat_pct": "VAT rate added to the net price, unless small business mode is on.",
  "costs.rounding": "Rounds the gross price up to this step, e.g. 0.50. Not rounding keeps the exact price.",
  "costs.minimum": "Lowest net price per order. A cheaper calculation is raised to this value.",
  "costs.small_business": "Leaves VAT out of offers and reports (e.g. § 19 UStG in Germany). Only switch on if it applies to you.",
  "costs.use_spool_prices": "Uses the price stored on the spool in the filament library when it is known, instead of the material price.",
  "costs.filament_per_kg": "Price per kilogram for this material. Used when no spool price is known or spool prices are off.",
  "costs.filament_default_per_kg": "Fallback price per kilogram for materials that have no own entry.",
  "costs.printers[].power_w": "Average power draw while printing, in watts. Empty uses the researched value shown in grey.",
  "costs.printers[].power_w_hot": "Power draw while the bed is heated, in watts. Empty uses the researched value.",
  "costs.printers[].machine_per_h": "Depreciation of the printer per hour. Empty uses the researched value.",
  "costs.printers[].wear_per_h": "Wear and spare parts per hour. Empty uses the researched value.",
  "costs.rates": "How many units of this currency one euro buys. Used when converting prices and for display in another currency.",
  "costs.abrasive_factor": "Multiplies the wear per hour for filled filament (carbon or glass fibre, glow in the dark), which wears the nozzle faster. 1 means no extra wear.",
  "camera.live_fps": "Images per second in the large camera view. More looks smoother but adds load on the printer and the network; many printers send fewer than set.",
  "vision.enabled": "Checks the camera image during prints and reports a suspected failure. Works with the AI providers or an Obico service.",
  "vision.backend": "Who judges the image: an AI model with image input, or a self-hosted Obico detection service.",
  "vision.interval_s": "Seconds between two checks. Each AI check is a request, so 60 or more; Obico can do 10 to 20.",
  "vision.sensitivity": "Higher values report earlier but raise more false alarms. 0.5 to 2 is the useful range.",
  "vision.action": "What happens on a suspected failure: only announce, or pause the print as well.",
  "vision.obico_url": "Address of the Obico ML API, e.g. http://192.168.1.50:3333.",
  "vision.obico_token": "Token for the Obico ML API, if it requires one.",
  "vision.frame_url": "Address under which the Obico service reaches AMPI to fetch the image, e.g. http://192.168.1.50:8770.",
  "watch.process": "Follows every print: no progress for too long, or a spool about to run out. Needs the assistant to be on.",
  "watch.stall_min": "Minutes without progress before a print counts as stuck. At least three times the longest layer so far is a good value.",
  "watch.low_filament_g": "Warns when the assigned spool has less than this many grams left. 0 switches the warning off.",
  "watch.report": "Writes an AI report after each print with what went well and suggestions for next time. Uses the AI provider.",
  "watch.report_min_min": "Only prints longer than this get a report. Short prints are usually not worth it.",
  "webhooks[].name": "Name of the webhook, shown in the list and in error messages.",
  "webhooks[].url": "Address AMPI posts to, e.g. an ntfy topic, a Discord or Slack webhook URL, or your own script.",
  "webhooks[].format": "Shape of the message: JSON for your own scripts or Home Assistant, or a ready-made format for ntfy, Discord or Slack.",
  "webhooks[].events": "Which events are sent: only important ones, only print jobs, or everything.",
  "webhooks[].secret": "Shared secret for the HMAC-SHA256 signature in the X-AMPI-Signature header. JSON format only.",
  "webhooks[].enabled": "Switches this webhook off without deleting it.",
  "updates.check": "Lets AMPI ask GitHub regularly whether a newer version exists. Nothing is installed without your click.",
  "updates.interval_h": "Hours between two checks. A few hours are enough; shorter intervals only add requests.",
  "server.access_token": "Password for full access to AMPI. Required as soon as AMPI is reachable from the network; empty allows access without sign-in.",
  "server.read_token": "Second password that only allows watching: status, camera, history, statistics. No control, no settings.",
  "server.mcp_token": "Separate password for AI clients: valid only at the MCP endpoint, not for the page. Use it for Tailscale Funnel, so the internet never sees your access token.",
};
