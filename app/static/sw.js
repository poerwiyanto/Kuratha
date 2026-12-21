/* Kuratha Service Worker — versioned app shell cache, strict network-only API */

const CACHE_VERSION = 'kt-shell-v24';
const PRECACHE_URLS = [
  '/offline.html',
  '/manifest.webmanifest',
  '/static/app.css?v=24',
  '/static/charts.js?v=24',
  '/static/app.js?v=24',
  '/static/icons/icon-192.png?v=3',
  '/static/icons/icon-512.png?v=3',
  '/static/icons/icon-maskable-512.png?v=3',
  '/static/icons/apple-touch-icon.png?v=3',
  '/static/icons/favicon-32.png?v=3',
  '/static/icons/favicon.svg?v=3'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_VERSION)
      .then((cache) => cache.addAll(PRECACHE_URLS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE_VERSION).map((k) => caches.delete(k)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache live financial APIs, auth endpoints, or health probes
  if (url.pathname.startsWith('/api/') || url.pathname === '/health') {
    return;
  }

  // HTML navigations: network-first, fallback to offline page if disconnected
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).catch(() => caches.match('/offline.html'))
    );
    return;
  }

  // Static app shell & icons: stale-while-revalidate for fast mobile startup
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
    event.respondWith(
      caches.open(CACHE_VERSION).then(async (cache) => {
        const cached = await cache.match(req);
        const networkPromise = fetch(req)
          .then((res) => {
            if (res && res.ok && res.type === 'basic') {
              cache.put(req, res.clone());
            }
            return res;
          })
          .catch(() => cached);
        return cached || networkPromise;
      })
    );
  }
});
