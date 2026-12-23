/* GrocerClaw Mini App — Service Worker (vanilla, sin build)
 * Cachea estáticos; /api/* siempre red-first (nunca cachea datos). */
const CACHE_NAME = 'grocerclaw-static-v1';
const STATIC_ASSETS = [
  '/',
  '/index.html',
  '/app.js',
  '/style.css',
  '/manifest.json',
  '/icon-192.png',
  '/icon-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(STATIC_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((key) => key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET') return;
  if (url.pathname.startsWith('/api/')) {
    // Red-first para la API: datos frescos, sin cache.
    event.respondWith(fetch(event.request));
    return;
  }
  // Estáticos: cache-first con fallback a red.
  event.respondWith(
    caches.match(event.request).then((cached) => cached || fetch(event.request))
  );
});
