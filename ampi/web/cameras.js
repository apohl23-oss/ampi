"use strict";

/* ---------- Overview ---------- */
// Camera images by place and printer ("card:u1", "ctl:u1", "big:u1"): the same printer shows in the overview, beside
// the controls and in the large view, each image kept across the rebuilds of its card
const cams = {};
function cameraFor(pid, place = "card") {
  const key = `${place}:${pid}`;
  if (!cams[key]) {
    const img = h("img", { class: "camera", alt: t("Camera image") });
    const note = h("span", { class: "camera-note", hidden: true });
    const open = place === "big" ? {} : {
      role: "button", tabindex: "0", title: t("Show the camera large"),
      onclick: (e) => { e.stopPropagation(); openCamera(pid); },
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCamera(pid); } },
    };
    cams[key] = { pid, box: h("div", { class: "camera-box", ...open }, img, note), img, note };
    // An error on the large image while it streams: the stream failed, so poll snapshots for a while
    img.addEventListener("error", () => {
      if (key === bigLive.key && bigLive.live && !bigLive.closing && $("#camera-dialog").open) bigLiveFailed();
    });
    refreshCam(key);
  }
  return cams[key].box;
}
// Every image of one printer, e.g. after switching its light
const refreshPrinterCams = (pid) => Object.keys(cams).filter((k) => cams[k].pid === pid).forEach(refreshCam);
// Time of an old camera image: the clock time if it is from today, else date and time
const fmtTaken = (ts) => (new Date(ts * 1000).toDateString() === new Date().toDateString() ? fmtClock(ts * 1000) : fmtDate(ts));
async function refreshCam(key) {
  const cam = cams[key];
  if (!cam || cam.img.dataset.loading) return;
  if (key === bigLive.key && bigLive.live) return; // the stream owns the image
  cam.img.dataset.loading = "1";
  try {
    const res = await fetch(`/api/printers/${encodeURIComponent(cam.pid)}/snapshot`, { cache: "no-store", credentials: "same-origin" });
    const inLive = (k) => k === bigLive.key && bigLive.live;
    if (res.ok && !inLive(key)) {
      // The server sends X-Image-Time only when the camera served an old image (e.g. it is asleep)
      const taken = Number(res.headers.get("X-Image-Time")) || 0;
      const body = await res.blob();
      if (inLive(key)) return; // live mode started while the snapshot was in flight
      const url = URL.createObjectURL(body);
      const old = cam.img.src;
      cam.img.src = url;
      if (old.startsWith("blob:")) URL.revokeObjectURL(old);
      cam.note.textContent = taken ? t("Not live – image from {time}", { time: fmtTaken(taken) }) : "";
      cam.note.hidden = !taken || inLive(key);
    }
  } catch { /* next attempt */ } finally {
    delete cam.img.dataset.loading;
  }
}
// Images on screen: the overview cards or the camera beside the controls (a hidden tab has no offsetParent).
// The large view streams live (or polls once a second while the stream does not work).
function refreshVisibleCams() {
  if (document.hidden) return;
  for (const [key, cam] of Object.entries(cams)) {
    const s = S.states[cam.pid];
    if (!key.startsWith("big:") && cam.box.isConnected && cam.box.offsetParent !== null && s?.camera && s?.online) refreshCam(key);
  }
}
setInterval(refreshVisibleCams, 5000);

// Large camera view: tapping an image opens it as a live stream (multipart/x-mixed-replace in the <img>). While the
// page is visible the image streams without reloading; if the stream ends it falls back to snapshots every second and
// retries the stream after 30 s. Closing the dialog or hiding the page ends the connection.
const LIVE_RETRY_MS = 30000, LIVE_POLL_MS = 1000;
const bigLive = { pid: null, key: null, live: false, retryTimer: null, pollTimer: null, closing: false, badge: null };

// Live mode: the stream owns the big image, no polling, no "not live" note, a "Live" badge on it
function startBigLive() {
  const cam = cams[bigLive.key];
  if (!cam || document.hidden || !$("#camera-dialog").open) return;
  clearTimeout(bigLive.retryTimer);
  clearTimeout(bigLive.pollTimer);
  bigLive.retryTimer = bigLive.pollTimer = null;
  bigLive.closing = false;
  bigLive.live = true;
  delete cam.img.dataset.loading; // a snapshot still in flight must not count later
  if (!bigLive.badge) bigLive.badge = h("span", { class: "camera-live", title: t("Live image from the camera") }, t("Live"));
  if (!bigLive.badge.isConnected) cam.box.appendChild(bigLive.badge);
  cam.note.hidden = true;
  cam.img.src = `/api/printers/${encodeURIComponent(cam.pid)}/stream?t=${Date.now()}`;
}

// Ends the stream for real: the flag keeps the resulting error event from counting as a failure
function stopStreamImg() {
  bigLive.closing = true;
  bigLive.live = false;
  const cam = cams[bigLive.key];
  if (cam) {
    cam.img.src = "data:,"; // aborts the stream request
    if (bigLive.badge) bigLive.badge.remove();
  }
}
// Leaves the dialog altogether: stream, poll and retry timer stop
function stopBigLive() {
  clearTimeout(bigLive.retryTimer);
  clearTimeout(bigLive.pollTimer);
  bigLive.retryTimer = bigLive.pollTimer = null;
  stopStreamImg();
  bigLive.closing = false;
  bigLive.pid = bigLive.key = null;
}
// The stream ended (camera closed it, printer offline…): snapshots every second, stream again later
function bigLiveFailed() {
  stopStreamImg();
  bigLive.closing = false;
  const key = bigLive.key;
  const poll = async () => {
    bigLive.pollTimer = null;
    if (bigLive.key !== key || bigLive.live || document.hidden) return; // visible again: startBigLive takes over
    await refreshCam(key); // self-paced: next attempt when this one is done
    if (bigLive.key === key && !bigLive.live && !document.hidden) bigLive.pollTimer = setTimeout(poll, LIVE_POLL_MS);
  };
  poll();
  bigLive.retryTimer = setTimeout(() => { if (bigLive.key === key) startBigLive(); }, LIVE_RETRY_MS);
}
function openCamera(pid) {
  const s = S.states[pid];
  if (!s) return;
  const d = $("#camera-dialog");
  const key = `big:${pid}`;
  if (bigLive.key !== key) stopBigLive(); // another printer: stop its stream first
  d.replaceChildren(
    h("div", { class: "card-head" }, h("h2", {}, lamp(s.status), h("span", {}, s.name)),
      h("button", { class: "ghost close", type: "button", "aria-label": t("Close"), onclick: () => d.close() }, "×")),
    cameraFor(pid, "big"),
    h("div", { class: "row camera-actions" }, lightBar(s), cameraViewBar(s),
      h("button", { class: "plain", type: "button", onclick: () => { d.close(); openControl(pid); } }, t("Open in Control"))),
    cameraCheckBox(s));
  bigLive.pid = pid;
  bigLive.key = key;
  d.onclose = () => { if (bigLive.key === key) stopBigLive(); };
  d.showModal();
  startBigLive();
}
// A printer with two cameras whose live view shows one at a time (Bambu H3C): a switch between them, like Bambu
// Studio's camera button. Looking is no control: it works with control switched off; a read-only token cannot switch.
// The pressed camera shows at once and the printer's next report confirms it; one that does not within 15 s falls
// back to what the printer reports.
const CAMERA_VIEW_LABELS = () => ({ main: t("Main camera"), birdseye: t("Bird's-eye camera") });
const CAMERA_VIEW_WAIT_MS = 15000;
const cameraViewAsked = {};   // printer id → { view, at }: the camera asked for, until the printer reports it
function cameraViewButtons(s) {
  const views = s.online ? s.camera_views || [] : [];
  if (views.length < 2) return null;
  const asked = cameraViewAsked[s.id];
  if (asked && (asked.view === s.camera_view || Date.now() - asked.at > CAMERA_VIEW_WAIT_MS)) delete cameraViewAsked[s.id];
  const shown = (cameraViewAsked[s.id] || {}).view || s.camera_view;
  const labels = CAMERA_VIEW_LABELS();
  const pick = async (view) => {
    if (view === shown) return;
    const ask = { view, at: Date.now() };       // only this pick may undo itself: a newer one may have followed
    cameraViewAsked[s.id] = ask;
    const sync = () => syncCameraViews(S.states[s.id] || s);
    sync();
    setTimeout(() => { if (cameraViewAsked[s.id] === ask) sync(); }, CAMERA_VIEW_WAIT_MS + 100);
    try {
      await api(`/api/printers/${encodeURIComponent(s.id)}/camera-view`, { method: "POST", body: { view } });
      [1500, 4000].forEach((ms) => setTimeout(() => refreshPrinterCams(s.id), ms));
      // A stream the switch broke comes back sooner than after the usual 30 s
      setTimeout(() => { if (bigLive.pid === s.id && !bigLive.live && $("#camera-dialog").open) startBigLive(); }, 5000);
    } catch (err) {
      if (cameraViewAsked[s.id] !== ask) return;
      delete cameraViewAsked[s.id];
      sync();
      toast(err.message, "warn");
    }
  };
  return h("div", { class: "seg camera-views", role: "group", "aria-label": t("Camera") },
    views.map((view) => h("button", { type: "button", "aria-pressed": String(view === shown),
      disabled: S.access === "read", onclick: () => pick(view) }, labels[view] || view)));
}
// The switch's place in the large view and beside the controls: it stays while there is nothing to switch (printer
// offline), so the switch comes back with the printer
function cameraViewBar(s) {
  const slot = h("span", { class: "camera-views-slot" }, cameraViewButtons(s));
  slot.dataset.cameraPrinter = s.id;
  return slot;
}
// Every camera switch of one printer on the page follows its state (large view and control view)
function syncCameraViews(s) {
  document.querySelectorAll(".camera-views-slot").forEach((slot) => {
    if (slot.dataset.cameraPrinter === s.id) slot.replaceChildren(...[cameraViewButtons(s)].filter(Boolean));
  });
}

// A hidden page must not keep the camera connection (phones, tablets); visible again: live on
document.addEventListener("visibilitychange", () => {
  if (!bigLive.key) return;
  if (document.hidden) {
    clearTimeout(bigLive.retryTimer); // no snapshots and no retries for a page nobody sees
    clearTimeout(bigLive.pollTimer);
    bigLive.retryTimer = bigLive.pollTimer = null;
    stopStreamImg();
  } else startBigLive();
});
$("#camera-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

// A camera image from a chat answer or a print report opens large on the page with a close button (×), not in a new
// tab: an installed app (home screen) has no browser bar there and no way back. A tap beside the image or Escape
// closes it as well.
function openImage(src, alt) {
  const d = $("#image-dialog");
  d.replaceChildren(
    h("div", { class: "card-head" }, h("h2", {}, alt),
      h("button", { class: "ghost close", type: "button", "aria-label": t("Close"), onclick: () => d.close() }, "×")),
    h("img", { class: "image-full", src, alt }));
  d.showModal();
}
$("#image-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
// The close event comes later: an image opened again meanwhile must keep its content
$("#image-dialog").addEventListener("close", (e) => { if (!e.currentTarget.open) e.currentTarget.replaceChildren(); });
// The link around a small image: a tap opens openImage; ctrl/cmd/shift-click and the middle button keep the new tab
function imageLink(src, alt, cls, img) {
  return h("a", { class: cls, href: src, target: "_blank", rel: "noopener", onclick: (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    openImage(src, alt);
  } }, img);
}

// Why a printer with a camera shows no image (no ffmpeg, LAN liveview off): said where the image would be
function camNote(s) {
  return s.online && !s.camera && s.camera_note ? h("p", { class: "muted cam-note" }, s.camera_note) : null;
}

// No camera at all: placement advice and mount searches where the image would be. A printer that has a
// camera AMPI cannot read (camera_note) keeps its note instead – "add a camera" would be wrong there.
const cameraAdviceOpen = new Set();   // printer ids whose advice is unfolded: every state update rebuilds the card
function addCameraCard(s) {
  if (s.camera_note) return camNote(s);
  if (s.camera) return null;
  const urls = mountSearchUrls(s);
  const advice = [
    t("Mount the camera at a frame corner or on the side, tilted slightly down (about 15°), so the whole bed is visible and the print head does not hide it."),
    t("Light the print from the camera's side, diffusely (an LED strip hidden behind the frame rail works well). Avoid light coming from behind the printer."),
    t("Set a fixed or manual focus on the print area instead of autofocus — autofocus hunts when the head moves past."),
    t("720p at 5–10 frames per second is enough; more only loads the computer."),
    t("On a bed slinger, a frame mount keeps the cable still; a bed-mounted camera needs a generous service loop that follows the bed's travel."),
    t("On a CoreXY or enclosed gantry printer the frame mount's cable stays still too; only a nozzle camera's cable follows the toolhead loom."),
    t("A camera at the nozzle (30–50 mm away) is a useful extra for the first layer — it does not replace the overview."),
  ];
  const link = (url, label) => h("a", { class: "button ghost", href: url, target: "_blank", rel: "noopener noreferrer" }, label);
  // Folded: the advice would make a camera-less printer's card much taller than its neighbours
  return h("details", { class: "add-camera", open: cameraAdviceOpen.has(s.id),
    ontoggle: (e) => { if (e.currentTarget.open) cameraAdviceOpen.add(s.id); else cameraAdviceOpen.delete(s.id); } },
    h("summary", {}, t("Add a camera")),
    h("ul", {}, advice.map((text) => h("li", {}, text))),
    urls ? h("div", { class: "row mount-links" },
      link(urls.printables, t("Find a mount on Printables")),
      link(urls.makerworld, t("Find a mount on MakerWorld")),
      link(urls.thingiverse, t("Find a mount on Thingiverse"))) : null,
    urls ? h("p", { class: "muted" }, t("Only the search term leaves this device.")) : null);
}

// Camera placement check: one snapshot judged by the configured image model, area by area, until it passes
const cameraChecks = {};
const CAMERA_CHECK_LABELS = () => ({
  bed: t("Bed fully visible"), nozzle: t("Nozzle visible"), sharpness: t("Sharpness"),
  lighting: t("Light and glare"), background: t("Background"),
});
function paintCameraCheck(s, box) {
  const st = cameraChecks[s.id] || {};
  const result = st.result;
  const labels = CAMERA_CHECK_LABELS();
  const row = (key) => {
    const area = (result && result.areas && result.areas[key]) || { status: "warn", hint: "" };
    const word = area.status === "pass" ? t("OK") : area.status === "fail" ? t("Problem") : t("Check");
    return h("div", { class: `camera-check-area ${area.status}` },
      h("strong", {}, labels[key]), h("span", { class: "camera-check-status" }, word),
      area.hint ? h("span", { class: "muted" }, area.hint) : null);
  };
  const referenceAt = (result && result.reference_saved ? result.reference_at : null) || s.camera_reference_at;
  const justSaved = !!(result && result.reference_saved);
  box.replaceChildren(...[
    h("p", { class: "muted" }, t("The image is sent to the image model you configured.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", disabled: !!st.running || S.access === "read",
        onclick: () => checkCameraImage(s, box) },
        st.running ? t("Checking the camera image …") : result ? t("Check again") : t("Check camera image"))),
    result ? h("div", {}, ["bed", "nozzle", "sharpness", "lighting", "background"].map(row),
      result.summary ? h("p", {}, result.summary) : null) : null,
    result && result.reference_note ? h("p", { class: "notice" }, result.reference_note) : null,
    referenceAt ? h("p", {}, justSaved ? t("Reference image saved.") : t("Reference image saved {when}.", { when: agoText(referenceAt) }), " ",
      h("button", { class: "plain", type: "button", onclick: () => showReferenceImage(s, box) }, t("Show reference image"))) : null,
    st.referenceUrl ? h("img", { class: "camera-reference-img", src: st.referenceUrl, alt: t("Camera image") }) : null].filter(Boolean));
}
function cameraCheckBox(s) {
  const box = h("div", { class: "camera-check" });
  box.dataset.cameraPrinter = s.id;
  paintCameraCheck(s, box);
  return box;
}
function revokeReferenceUrl(st) {
  if (st.referenceUrl) { URL.revokeObjectURL(st.referenceUrl); st.referenceUrl = null; }
}
function repaintCameraChecks(s) {
  // A re-render (tab switch, broadcast, language change) replaces the panel while a check is running;
  // repaint every currently connected panel for this printer, from the latest state, not just the originator.
  const live = (S.states && S.states[s.id]) || s;
  document.querySelectorAll(".camera-check").forEach((box) => {
    if (box.isConnected && box.dataset.cameraPrinter === s.id) paintCameraCheck(live, box);
  });
}
async function checkCameraImage(s, box) {
  const st = cameraChecks[s.id] || (cameraChecks[s.id] = {});
  if (st.running) return;
  st.running = true;
  paintCameraCheck(s, box);
  try {
    st.result = await api(`/api/printers/${encodeURIComponent(s.id)}/camera-check`,
      { method: "POST", body: { save_reference: true } });
    if (st.result.reference_saved) {
      s.camera_reference_at = st.result.reference_at;
      if (S.states && S.states[s.id]) S.states[s.id].camera_reference_at = st.result.reference_at;
      revokeReferenceUrl(st);   // the shown blob is the replaced reference: release it, do not leak it
    }
  } catch (err) {
    toast(err.message, "warn");
  } finally {
    st.running = false;
    repaintCameraChecks(s);
  }
}
async function showReferenceImage(s, box) {
  const st = cameraChecks[s.id] || (cameraChecks[s.id] = {});
  try {
    const res = await api(`/api/printers/${encodeURIComponent(s.id)}/camera-reference`, { raw: true });
    const blob = await res.blob();
    revokeReferenceUrl(st);
    st.referenceUrl = URL.createObjectURL(blob);
    repaintCameraChecks(s);
  } catch (err) {
    toast(err.message, "warn");
  }
}
