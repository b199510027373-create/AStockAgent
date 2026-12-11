const CACHE = "astock-desk-v11";
const ASSETS = [
  "./",
  "./index.html",
  "./styles.css?v=12",
  "./app.js?v=12",
  "./demo-interactive.html",
  "./demo.css",
  "./demo.js",
  "./manifest.webmanifest",
  "./assets/ai-chat-demo.mp4",
  "./assets/ai-chat-demo-poster.jpg",
  "./assets/shots/today.webp",
  "./assets/shots/portfolio.webp",
  "./assets/shots/research.webp",
  "./assets/shots/decision.webp",
  "./assets/shots/memory.webp",
  "./assets/shots/reports.webp",
  "./assets/shots/og-cover.jpg",
  "./assets/icons/icon-180.png",
  "./assets/icons/icon-192.png",
  "./assets/icons/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).catch(() => caches.match(request).then((hit) => hit || caches.match("./index.html")).then((hit) => hit || caches.match("./")))
    );
    return;
  }

  event.respondWith(
    caches.match(request).then((hit) => {
      if (hit) return hit;
      return fetch(request).then((response) => {
        if (!response || response.status !== 200 || response.type === "opaque") return response;
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(request, copy));
        return response;
      });
    })
  );
});





