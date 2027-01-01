/* Kuratha Local-First PWA Service Worker — Offline-First App Shell + SQLite WASM */

const CACHE_VERSION = 'kt-local-v17';
const PRECACHE_URLS = [
  './',
  './index.html',
  './manifest.webmanifest',
  './app.css',
  './vendor/sql-wasm.js',
  './vendor/sql-wasm.wasm',
  './js/charts.js',
  './js/db.js',
  './js/portfolio-engine.js',
  './js/quant-engine.js',
  './js/copilot-engine.js',
  './js/local-api-shim.js',
  './js/app.js',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './icons/splash.png'
];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE_VERSION).then(c => c.addAll(PRECACHE_URLS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE_VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const isStaticVendor = url.pathname.includes('/vendor/') || url.pathname.includes('/icons/');
  if (isStaticVendor) {
    e.respondWith(
      caches.match(req).then(cached => cached || fetch(req).then(res => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE_VERSION).then(c => c.put(req, copy));
        }
        return res;
      }).catch(() => cached))
    );
    return;
  }
  e.respondWith(
    fetch(req).then(res => {
      if (res && res.ok) {
        const copy = res.clone();
        caches.open(CACHE_VERSION).then(c => c.put(req, copy));
      }
      return res;
    }).catch(() => caches.match(req))
  );
});
