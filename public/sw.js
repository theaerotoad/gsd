// GSD service worker — caches the static app shell for instant, offline-capable
// loads. API and audio requests are always kept live (never intercepted).
// Bump CACHE on future asset changes.
const CACHE = 'gsd-v3';
const CORE = ['/', 'index.html', 'manifest.json', 'favicon.png',
  'icons/icon-512.png',
  'vendor/tailwindcss.js', 'vendor/remixicon.css', 'vendor/remixicon.woff2',
  'vendor/sqlite3.js', 'vendor/sqlite3.wasm',
  'vendor/sqlite3-worker1.js', 'vendor/sqlite3-worker1-promiser.js',
  'vendor/sqlite3-opfs-async-proxy.js', 'vendor/smartdate.js',
  'js/app.js'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(CORE)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(k => k !== CACHE).map(k => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  // Never intercept navigation, API or audio requests — keep them live to the server.
  if (e.request.mode === 'navigate' || e.request.url.includes('/api') || e.request.url.endsWith('.wav')) return;
  e.respondWith(
    caches.match(e.request).then(hit => hit || fetch(e.request).then(res => {
      const copy = res.clone();
      caches.open(CACHE).then(c => c.put(e.request, copy)).catch(() => {});
      return res;
    }).catch(() => caches.match('index.html')))
  );
});
