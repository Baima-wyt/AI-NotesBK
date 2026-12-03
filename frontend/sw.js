/* PWA Service Worker
 * 策略：
 *   - 导航请求（HTML）：network-first → 离线回退缓存的应用壳
 *   - 静态资源：stale-while-revalidate（先快后新）
 *   - /api/ 一律走网络（数据必须实时，且带鉴权头）
 * 更新：CACHE_VERSION 变化时自动清理旧缓存；页面提示刷新后生效。
 */
const CACHE_VERSION = "3.0.4";
const STATIC_CACHE = "examnotes-static-" + CACHE_VERSION;
const RUNTIME_CACHE = "examnotes-runtime-" + CACHE_VERSION;
const CORE = [
  "/",
  "/static/app.js?v=" + CACHE_VERSION,
  "/static/math.js?v=" + CACHE_VERSION,
  "/static/style.css?v=" + CACHE_VERSION,
  "/manifest.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE)
      .then((cache) => cache.addAll(CORE).catch(() => undefined))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== STATIC_CACHE && k !== RUNTIME_CACHE).map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data === "SKIP_WAITING") self.skipWaiting();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return; // 数据接口不缓存

  // 页面导航：network-first，离线回退应用壳
  if (req.mode === "navigate" || url.pathname === "/") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const clone = res.clone();
          caches.open(RUNTIME_CACHE).then((c) => c.put("/", clone)).catch(() => {});
          return res;
        })
        .catch(() => caches.match("/").then((hit) => hit || caches.match(req)))
    );
    return;
  }

  // 静态资源：stale-while-revalidate
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.json") {
    event.respondWith(
      caches.open(STATIC_CACHE).then((cache) =>
        cache.match(req).then((hit) => {
          const network = fetch(req).then((res) => {
            if (res && res.ok) cache.put(req, res.clone()).catch(() => {});
            return res;
          }).catch(() => hit);
          return hit || network;
        })
      )
    );
  }
});
