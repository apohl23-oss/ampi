"use strict";

/* ---------- Backup and restore ----------
   The download holds no access codes, keys or tokens (the server takes them out), and restoring it keeps the ones set
   here. A restore runs at AMPI's next start, which the server begins at once: the page waits until AMPI has been
   gone and answers again, then loads itself anew (with a complete backup it may ask for that backup's token). */
const backupWhen = (b) => (b.created ? fmtDate(Date.parse(b.created) / 1000) : "?");
const backupSize = (bytes) => (bytes >= 1e5 ? fmtSize(bytes) : `${Math.max(1, Math.round(bytes / 1e3))} kB`);

function backupContents(b) {
  const s = b.summary || {};
  const parts = [t("Printers: {n}", { n: s.printers || 0 }), t("Spools: {n}", { n: s.spools || 0 }),
    t("Prints: {n}", { n: s.jobs || 0 }), t("Events: {n}", { n: s.events || 0 })];
  if (s.queue) parts.push(t("Queue: {n}", { n: s.queue }));
  if (s.images) parts.push(t("Camera images: {n}", { n: s.images }));
  if (s.music) parts.push(t("Light show music"));
  if (s.plugins) parts.push(t("Own building blocks: {n}", { n: s.plugins }));
  return parts.join(" · ");
}

function backupSettings() {
  const list = h("div", { class: "backup-list" }, h("p", { class: "muted" }, t("Loading …")));
  loadBackups(list);
  return h("fieldset", {}, h("legend", {}, t("Backup")),
    h("p", { class: "hint" }, t("A backup holds the settings, the filament library, the print history and queue, the camera images of events and the light show music. A download here leaves out access codes, keys and tokens; restoring it keeps the ones set now. “ampi backup” on the computer AMPI runs on writes a complete one.")),
    h("div", { class: "row" },
      h("button", { class: "plain", type: "button", onclick: downloadBackup }, t("Download backup")),
      h("button", { class: "plain", type: "button", onclick: chooseBackup }, t("Restore from a file …"))),
    list);
}

async function loadBackups(box) {
  try {
    const r = await api("/api/backups");
    const items = r.backups || [];
    box.replaceChildren(
      h("p", { class: "hint" }, t("Before every update and every restore AMPI saves a complete backup in its data folder and keeps the last {n}.", { n: r.keep })),
      items.length
        ? h("ul", { class: "backup-items" }, items.map((b) => h("li", {},
          h("span", {}, `${backupWhen(b)} · ${b.reason === "update" ? t("before an update") : b.reason === "setting" ? t("before a setting change") : t("before a restore")} · AMPI ${b.app_version || "?"} · ${backupSize(b.file_size)}`),
          h("button", { class: "plain", type: "button", onclick: () => restoreDialog({ auto: b.name }) }, t("Restore")))))
        : h("p", { class: "muted" }, t("No automatic backup yet.")));
  } catch (e) {
    box.replaceChildren(h("p", { class: "notice warn" }, e.message));
  }
}

async function downloadBackup(ev) {
  const button = ev.currentTarget;
  button.disabled = true;
  try {
    const res = await api("/api/backup", { raw: true });
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "ampi-backup.zip";
    saveBlob(await res.blob(), name);
    toast(t("Backup saved as {file}.", { file: name }));
  } catch (e) {
    toast(e.message, "warn");
  }
  button.disabled = false;
}

let backupFile = null;       // one hidden file field, kept: a cancelled file picker fires no event to remove it
function chooseBackup() {
  if (!backupFile) {
    backupFile = h("input", { type: "file", accept: ".zip,application/zip", hidden: true });
    backupFile.addEventListener("change", () => {
      const chosen = backupFile.files && backupFile.files[0];
      backupFile.value = "";
      if (chosen) restoreDialog({ file: chosen });
    });
    document.body.append(backupFile);
  }
  backupFile.click();
}

// The server checks the backup first (dry run) and says what it holds; only "Restore" changes anything.
function restoreDialog(source) {
  const send = (dry) => api(`/api/backup/restore?${new URLSearchParams({ dry_run: +dry, ...(source.auto ? { auto: source.auto } : {}) })}`,
    { method: "POST", body: source.file });
  const result = h("div", { class: "lib-result" }, h("p", { class: "muted" }, t("Checking the backup …")));
  let readable = false;
  const form = h("div", {}, h("p", {}, h("b", {}, source.file ? source.file.name : source.auto)), result);
  spoolDialog(t("Restore backup"), form, async () => {
    if (!readable) return false;
    try {
      toast((await send(false)).message);
      waitForRestart();
      return true;
    } catch (e) {
      toast(e.message, "warn");
      return false;
    }
  }, t("Restore"));
  send(true).then((r) => {
    readable = true;
    result.replaceChildren(...[
      h("p", {}, t("Backup of {date}, made by AMPI {version}.", { date: backupWhen(r), version: r.app_version || "?" })),
      h("p", {}, backupContents(r)),
      h("p", {}, r.secrets ? t("With access codes, keys and tokens: they replace the ones set now.")
        : t("Without access codes, keys and tokens: the ones set now are kept.")),
      r.newer ? h("p", { class: "notice warn" }, t("Made by a newer AMPI than this one: settings this version does not know may be lost.")) : null,
      h("p", { class: "notice" }, t("Everything changed since then is replaced. AMPI saves the current state as an automatic backup first, then starts again and connects to the printers anew.")),
    ].filter(Boolean));
  }).catch((e) => result.replaceChildren(h("p", { class: "notice warn" }, e.message)));
}

// AMPI goes away for a moment and comes back with the restored data. Reloading while the old process still
// answers would only meet it once more, so the page waits for the gap first (or gives up waiting for it after 30 s).
function waitForRestart() {
  const started = Date.now();
  let gone = false;
  const poll = async () => {
    let up = false;
    try {
      up = (await fetch("/api/auth", { cache: "no-store" })).ok;
    } catch {
      up = false;
    }
    if (!up) gone = true;
    if (up && (gone || Date.now() - started > 30000)) {
      location.reload();
      return;
    }
    if (Date.now() - started < 180000) setTimeout(poll, 700);
  };
  setTimeout(poll, 700);
}
