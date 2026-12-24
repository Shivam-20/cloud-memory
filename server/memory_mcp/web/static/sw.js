/* memory PWA — keep the shell fresh online, cached offline; private APIs are never cached. */
const SHELL = "memory-shell-v7";

const SHELL_URLS = ["/", "/manifest.webmanifest", "/static/logo.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL).then((c) => c.addAll(SHELL_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type !== "CLEAR_PRIVATE_CACHE") return;
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys.filter((k) => k.startsWith("memory-data-")).map((k) => caches.delete(k))
      )
    )
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith("/api/")) return;
  const shell = SHELL_URLS.includes(url.pathname);
  const asset = url.pathname.startsWith("/static/") &&
    /\.(?:css|js|svg|png|webp|ico|woff2?)$/.test(url.pathname);
  if ((!shell && !asset) || req.headers.has("Authorization") || req.headers.has("Range")) return;

  // App shell and assets: network-first so a deploy lands on the next load,
  // with the cached copy as the offline fallback.
  event.respondWith(
    fetch(req)
      .then((res) => {
        const policy = res.headers.get("Cache-Control") || "";
        if (res.ok && !res.redirected && !/private|no-store/i.test(policy)) {
          const copy = res.clone();
          caches.open(SHELL).then((c) => c.put(req, copy));
        }
        return res;
      })
      .catch(() => caches.open(SHELL).then((cache) => cache.match(req)).then((cached) => cached || Response.error()))
  );
});
