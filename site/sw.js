const SHELL_CACHE = "ashare-pwa-shell-v18";
const BACKTEST_CACHE = "ashare-backtest-pack-v3";
const SHELL_ASSETS = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./apple-touch-icon.png",
  "./icons/icon.svg",
  "./icons/apple-touch-icon.png",
  "./icons/icon-192.png",
  "./icons/icon-512.png",
  "./icons/favicon-32.png",
  "./css/app.css",
  "./js/engine.js",
  "./js/backtest.js",
  "./js/backtest_view.js",
  "./js/today_view.js",
  "./js/diagnose.js",
  "./js/diagnose_view.js",
  "./js/storage.js",
  "./js/charts.js",
  "./js/app.js",
];

const BACKTEST_IMMUTABLE_SHARD_RE = /\/data\/backtest\/v\/[^/]+\/\d{4}-\d{2}\.json$/;
const BACKTEST_LEGACY_SHARD_RE = /\/data\/backtest\/\d{4}-\d{2}\.json$/;

self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then(cache => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys =>
        Promise.all(
          keys
            .filter(k => k !== SHELL_CACHE && k !== BACKTEST_CACHE)
            .map(k => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // 1. Backtest monthly index: Network-first so weekly Sunday updates are immediately visible
  if (url.pathname.endsWith("/data/backtest/index.json")) {
    const idxKey = new Request(url.origin + url.pathname);
    event.respondWith(
      fetch(req)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(BACKTEST_CACHE).then(c => c.put(idxKey, clone));
          }
          return res;
        })
        .catch(() => caches.match(idxKey))
    );
    return;
  }

  // 2. Immutable versioned backtest shards (/data/backtest/v/<build_id>/<ym>.json): safe cache-first!
  if (BACKTEST_IMMUTABLE_SHARD_RE.test(url.pathname)) {
    const immutKey = new Request(url.origin + url.pathname);
    event.respondWith(
      caches.open(BACKTEST_CACHE).then(cache =>
        cache.match(immutKey).then(cached => {
          if (cached) return cached;
          return fetch(req).then(res => {
            if (res.ok) {
              const clone = res.clone();
              cache.put(immutKey, clone);
            }
            return res;
          });
        })
      )
    );
    return;
  }

  // 2b. Legacy mutable backtest monthly shards (?v=<version>): cache-first keyed by full ?v=
  if (BACKTEST_LEGACY_SHARD_RE.test(url.pathname)) {
    const versionedKey = new Request(url.origin + url.pathname + url.search);
    event.respondWith(
      caches.open(BACKTEST_CACHE).then(cache =>
        cache.match(versionedKey).then(cached => {
          if (cached) return cached;
          return fetch(req).then(res => {
            if (res.ok) {
              const clone = res.clone();
              const basePath = url.origin + url.pathname;
              cache.keys().then(existingKeys =>
                Promise.all(
                  existingKeys
                    .filter(k => {
                      const ku = new URL(k.url);
                      return ku.origin + ku.pathname === basePath && k.url !== versionedKey.url;
                    })
                    .map(k => cache.delete(k))
                )
              ).then(() => cache.put(versionedKey, clone));
            }
            return res;
          });
        })
      )
    );
    return;
  }

  // 2.5. Minute OHLCV archives bound to batch_id (?b=<batch_id>): never cross-serve stale same-path cache on revision
  if (url.pathname.includes("/data/minute/") && url.pathname.endsWith(".json")) {
    const bParam = url.searchParams.get("b") || "";
    const batchKey = new Request(url.origin + url.pathname + (bParam ? `?b=${encodeURIComponent(bParam)}` : ""));
    event.respondWith(
      fetch(req)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(SHELL_CACHE).then(c => c.put(batchKey, clone));
          }
          return res;
        })
        .catch(() => caches.match(batchKey))
    );
    return;
  }

  // 3. Live market JSON feeds: Network-first so users never get stuck on stale intraday data
  if (url.pathname.includes("/data/") && url.pathname.endsWith(".json")) {
    const cacheKey = new Request(url.origin + url.pathname);
    event.respondWith(
      fetch(req)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(SHELL_CACHE).then(c => c.put(cacheKey, clone));
          }
          return res;
        })
        .catch(() => caches.match(cacheKey))
    );
    return;
  }

  // 3.5. HTML navigation & web manifest: Network-first so iOS Safari pull-to-refresh gets new HTML/icons immediately
  if (
    req.mode === "navigate" ||
    url.pathname.endsWith("/") ||
    url.pathname.endsWith("/index.html") ||
    url.pathname.endsWith("/manifest.webmanifest")
  ) {
    const cacheKey = new Request(url.origin + url.pathname);
    event.respondWith(
      fetch(req)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(SHELL_CACHE).then(c => c.put(cacheKey, clone));
          }
          return res;
        })
        .catch(() => caches.match(cacheKey).then(c => c || caches.match("./index.html")))
    );
    return;
  }

  // 4. Stale-while-revalidate for static PWA shell
  event.respondWith(
    caches.match(req).then(cached => {
      const net = fetch(req)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(SHELL_CACHE).then(c => c.put(req, clone));
          }
          return res;
        })
        .catch(() => cached);
      return cached || net;
    })
  );
});
