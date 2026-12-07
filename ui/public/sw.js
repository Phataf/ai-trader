/*
 * TraderIA service worker. Policy (owner decision, 2026-12-07):
 * - caches the application shell and hashed static assets of the same origin only;
 * - never caches API responses, authenticated responses, financial data or anything that is not a GET;
 * - every request under /api/ (milestone 4.2) goes straight to the network.
 */
const CACHE = "traderia-shell-v1";
const SHELL = ["/", "/index.html", "/manifest.webmanifest", "/icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))),
  );
  self.clients.claim();
});

function isStatic(url) {
  return (
    url.pathname.startsWith("/assets/") || SHELL.includes(url.pathname) || url.pathname.startsWith("/fonts/")
  );
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return; // never cached
  if (request.headers.has("authorization")) return;

  if (request.mode === "navigate") {
    // Network first for the page itself; the cached shell is only an offline fallback.
    event.respondWith(fetch(request).catch(() => caches.match("/index.html")));
    return;
  }
  if (!isStatic(url)) return;
  // Hashed assets are immutable: cache first.
  event.respondWith(
    caches.match(request).then(
      (hit) =>
        hit ||
        fetch(request).then((response) => {
          if (response.ok && response.type === "basic") {
            const copy = response.clone();
            caches.open(CACHE).then((cache) => cache.put(request, copy));
          }
          return response;
        }),
    ),
  );
});
