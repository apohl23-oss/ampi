"use strict";

/* ---------- Print queue ----------
   One queue per printer (series of the same part, jobs handed in over the API). After every print the printer waits
   until somebody confirms the plate is clear; that confirmation starts the next copy. An entry that stops holds the
   queue until it is tried again or removed. */
const QUEUE_READY = ["standby", "complete", "cancelled"];
const queueStatus = (status) => ({ waiting: t("waiting"), printing: t("printing"), failed: t("stopped"), done: t("done") }[status] || status);

async function loadQueue() {
  try {
    S.queue = await api("/api/queue");
  } catch {
    // monitoring only or offline: the queue stays empty on this page
  }
  renderQueue();
}

function plateClear(s) {
  return async () => {
    if (!(await confirmBox(t("{name}: is the build plate clear? The next print of the queue may start right away.", { name: s.name }), t("Plate clear")))) return;
    try {
      const r = await api(`/api/printers/${encodeURIComponent(s.id)}/plate-clear`, { method: "POST" });
      toast(r.message);
    } catch (e) {
      toast(e.message, "warn");
    }
  };
}

// Line on the overview card: how many are queued, and the plate button when it is the plate's turn
function queueLine(s) {
  if (!s.queued) return null;
  const ctl = s.can_control !== false && S.access !== "read";
  const ask = !s.plate_clear && s.online && QUEUE_READY.includes(s.status);
  return h("div", { class: "queue-line" }, h("span", {}, t("Queue: {n} open", { n: s.queued })),
    ask ? h("button", { type: "button", class: "plain", disabled: !ctl || !!s.locked, onclick: plateClear(s) }, t("Plate clear"))
      : s.plate_clear ? h("span", { class: "chip on" }, t("Plate clear")) : null);
}

function buildQueue(s) {
  return h("div", { class: "card queue", id: "ctl-queue", "data-printer": s.id });
}

function renderQueue() {
  const box = $("#ctl-queue");
  const s = box && S.states[box.dataset.printer];
  if (!s) return;
  const entries = (S.queue.entries || []).filter((e) => e.printer_id === s.id);
  const open = entries.filter((e) => e.status in { waiting: 1, printing: 1, failed: 1 });
  const done = entries.filter((e) => e.status === "done").slice(0, 10);
  const ctl = s.can_control !== false && S.access !== "read";
  const ready = s.online && QUEUE_READY.includes(s.status);
  const call = (path, method = "POST") => async () => {
    try {
      await api(path, { method });
    } catch (e) {
      toast(e.message, "warn");
    }
  };
  const row = (e) => {
    const waiting = e.status === "waiting" || e.status === "failed";
    return h("div", { class: `queue-row q-${e.status}` },
      h("div", { class: "q-main" },
        h("b", {}, e.file), e.reference ? h("span", { class: "muted" }, ` · ${e.reference}`) : null,
        h("div", { class: "muted" }, t("{done} of {copies} printed", { done: e.done, copies: e.copies }), " · ",
          h("span", { class: `chip q-${e.status}` }, queueStatus(e.status))),
        e.status === "failed" && e.note ? h("div", { class: "notice bad" }, e.note) : null),
      h("div", { class: "row q-actions" },
        ctl && waiting ? h("button", { type: "button", class: "ghost", title: t("Move up"), "aria-label": t("Move up"), onclick: call(`/api/queue/${e.id}/move?step=-1`) }, "↑") : null,
        ctl && waiting ? h("button", { type: "button", class: "ghost", title: t("Move down"), "aria-label": t("Move down"), onclick: call(`/api/queue/${e.id}/move?step=1`) }, "↓") : null,
        ctl && e.status === "failed" ? h("button", { type: "button", class: "plain", onclick: call(`/api/queue/${e.id}/retry`) }, t("Try again")) : null,
        ctl && e.status !== "printing" ? h("button", { type: "button", class: "ghost", title: t("Remove"), "aria-label": t("Remove"),
          onclick: async () => {
            if (await confirmBox(t("Remove “{file}” from the queue?", { file: e.file }), t("Remove"))) call(`/api/queue/${e.id}`, "DELETE")();
          } }, "✕") : null));
  };
  // replaceChildren() would insert null as the text "null", so filter first
  box.replaceChildren(...[
    h("div", { class: "card-head" }, h("h3", {}, t("Print queue")),
      h("span", { class: `chip ${s.plate_clear ? "on" : "off"}` }, s.plate_clear ? t("Plate clear") : t("Plate not confirmed clear"))),
    open.length ? h("div", { class: "queue-list" }, open.map(row))
      : h("p", { class: "muted" }, t("Nothing queued. Add a file under G-code check with “Add to queue”.")),
    h("div", { class: "row" },
      h("button", { type: "button", class: "primary", disabled: !ctl || !ready || s.plate_clear || !!s.locked,  // starts a print
        onclick: plateClear(s) }, t("Plate clear")),
      h("small", { class: "muted" }, s.plate_clear ? t("The next queued print starts as soon as the printer is ready.")
        : t("After every print: clear the plate, then press “Plate clear” – that starts the next copy."))),
    done.length ? h("details", { class: "queue-done" }, h("summary", {}, t("Finished ({n})", { n: done.length })),
      h("div", { class: "queue-list" }, done.map(row))) : null,
  ].filter(Boolean));
}

// Previews in the file list, one after the other: the printer's small computer is busy printing meanwhile
async function fileThumbs(id, box) {
  for (const img of box.querySelectorAll("img[data-file]")) {
    if (!img.isConnected) return;                  // the list was loaded again meanwhile
    try {
      const res = await api(`/api/printers/${encodeURIComponent(id)}/thumbnail?file=${encodeURIComponent(img.dataset.file)}`, { raw: true });
      img.src = URL.createObjectURL(await res.blob());
      img.hidden = false;
    } catch {
      // no preview for this file: the row stays as it is
    }
  }
}

function updateControl(s) {
  const st = $("#ctl-status");
  if (!st) return;
  const lockCard = $("#control .lock-card");
  if (lockCard && lockCard.dataset.locked !== (s.locked ? "1" : "")) return renderControl();   // locked or unlocked
  const active = ACTIVE.includes(s.status);
  // replaceChildren() would insert null as the text "null", so filter first
  st.replaceChildren(...[
    h("span", {}, t("Status"), " ", h("b", {}, s.status_label)),
    s.filename && (active || s.status === "complete") ? h("span", {}, h("b", {}, shortFile(s.filename))) : null,
    active && s.progress !== null ? h("span", {}, h("b", {}, `${Math.round(s.progress * 100)} %`)) : null,
    active && s.remaining_s !== null ? h("span", {}, t("left"), " ", h("b", {}, fmtDur(s.remaining_s))) : null,
  ].filter(Boolean));
  const ctl = s.can_control !== false && S.access !== "read";
  $("#ctl-pause").disabled = !ctl || s.status !== "printing";
  $("#ctl-resume").disabled = !ctl || s.status !== "paused" || !!s.locked;
  $("#ctl-cancel").disabled = !ctl || !active;
  const restart = $("#ctl-restart");
  if (restart) restart.hidden = s.status !== "error";
  const light = $("#control .control-cam .light-bar"), fresh = lightBar(s);   // the switch follows the printer
  if (light && fresh) light.replaceWith(fresh);
  updatePrompt(s);
  updateObjects(s);
  updatePreheat(s);
  updatePanel(s);
  renderQueue();
}
