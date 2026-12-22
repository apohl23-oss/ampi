/* AMPI's service worker (ADR 0006): AMPI starts without a connection and shows its notifications.
   Served from /sw.js, so its scope is the whole page; the server writes AMPI's version into CACHE. */
const CACHE = "ampi-__AMPI_VERSION__";
const SHELL = "/";

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.add(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("ampi-") && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

// Network first, the cache only when the server cannot be reached: AMPI shows live data, never old pages.
// The API, the camera, the WebSocket and uploads are never cached.
const cachable = (url) => url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest"
  || url.pathname === "/favicon.svg";

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // Only AMPI's page itself: a download opened as a page (a backup, an export) must never become the cached page
  const page = request.mode === "navigate" && url.pathname === "/";
  if (!page && !cachable(url)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await fetch(request);
      if (response.ok) {
        await cache.put(page ? SHELL : request, response.clone());
        // /static/ files carry a hash after ?v=: keep only the one in use
        if (!page) {
          for (const kept of await cache.keys()) {
            const k = new URL(kept.url);
            if (k.pathname === url.pathname && k.search !== url.search) await cache.delete(kept);
          }
        }
      }
      return response;
    } catch (err) {
      const kept = await cache.match(page ? SHELL : request);
      if (kept) return kept;
      throw err;
    }
  })());
});

self.addEventListener("push", (event) => {
  let m = {};
  try {
    m = event.data ? event.data.json() : {};
  } catch {
    m = { body: event.data ? event.data.text() : "" };
  }
  // Every push shows a notification: Safari ends a subscription that keeps getting silent ones
  event.waitUntil((async () => {
    await self.registration.showNotification(m.title || "AMPI", {
      body: m.body || "",
      tag: m.tag || "ampi",
      renotify: true,
      icon: "/static/icon-192.png",
      timestamp: m.time ? m.time * 1000 : Date.now(),
      requireInteraction: !!m.urgent,
      data: { url: m.url || "/", printer: m.printer || "" },
    });
    const nav = self.navigator;
    if (typeof m.badge === "number" && nav && nav.setAppBadge) {
      try {
        if (m.badge > 0) await nav.setAppBadge(m.badge);
        else await nav.clearAppBadge();
      } catch { /* the badge is a nicety */ }
    }
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { url = "/", printer = "" } = event.notification.data || {};
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const open = pages.find((c) => new URL(c.url).origin === self.location.origin);
    if (open) {
      await open.focus();
      if (printer) open.postMessage({ type: "open-printer", printer });
      return;
    }
    await self.clients.openWindow(url);
  })());
});

// The browser renewed the subscription: tell AMPI, which keeps the device with its name and events
self.addEventListener("pushsubscriptionchange", (event) => {
  event.waitUntil((async () => {
    const old = event.oldSubscription;
    const options = old && old.options;
    const fresh = event.newSubscription || (options ? await self.registration.pushManager.subscribe(options) : null);
    if (!fresh) return;
    await fetch("/api/push/devices", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ subscription: fresh.toJSON(), replaces: old ? old.endpoint : "" }),
    });
  })());
});
