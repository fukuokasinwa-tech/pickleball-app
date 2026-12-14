// 得点カウンターをオフラインでも開けるように、ページを端末に保存しておく
const CACHE = "yamepick-score-v13";
const FILES = ["./", "./index.html", "./manifest.json", "../logo.png"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("yamepick-score") && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  if (e.request.method !== "GET") return;
  // ネットがつながっていれば、ブラウザの古い控えも使わず必ず最新を取りに行く（no-store）。
  // つながっていなければ、端末に保存したものを出す（オフライン）。
  const url = new URL(e.request.url); url.search = "";
  e.respondWith(fetch(e.request, {cache: "no-store"}).then(r => {
    if (r.ok && url.origin === location.origin) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(url.href, copy)); }
    return r;
  }).catch(() => caches.match(url.href).then(m => m || caches.match(e.request, {ignoreSearch: true}))));
});
