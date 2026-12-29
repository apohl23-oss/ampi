"use strict";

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
