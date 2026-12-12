// かんたん対戦表をオフラインでも開けるように、ページを端末に保存しておく
const CACHE = "yamepick-taisen-v37";
const FILES = ["./", "./index.html", "./manifest.json", "../logo.png"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("yamepick-taisen") && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  // 「更新を確認」のときは保存したものを使わず、必ずネットに聞く（つながらなければ失敗＝オフライン）
  if (e.request.url.includes("check=")) { e.respondWith(fetch(e.request)); return; }
  // ネットがつながっていれば新しいものを使い、つながっていなければ保存したものを出す
  e.respondWith(fetch(e.request).then(r => { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return r; })
    .catch(() => caches.match(e.request, {ignoreSearch: true})));
});
