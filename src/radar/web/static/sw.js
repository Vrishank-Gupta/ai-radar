// Service worker: offline app shell + playback of episodes saved with "Save for offline".
// Only runs on secure origins (localhost, or https e.g. via Tailscale).
const SHELL = "radar-shell-v1";
const AUDIO = "radar-audio";
const SHELL_FILES = ["/static/app.css", "/static/app.js", "/static/htmx.min.js", "/static/icon.svg", "/static/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(SHELL_FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

// Serve a (possibly ranged) response from a cached full audio file. iOS requires Range support.
async function rangedFromCache(request, cached) {
  const range = request.headers.get("Range");
  if (!range) return cached;
  const buf = await cached.arrayBuffer();
  const m = /bytes=(\d*)-(\d*)/.exec(range);
  const size = buf.byteLength;
  let start = m && m[1] ? parseInt(m[1], 10) : 0;
  let end = m && m[2] ? parseInt(m[2], 10) : size - 1;
  if (m && !m[1] && m[2]) { start = size - parseInt(m[2], 10); end = size - 1; }
  end = Math.min(end, size - 1);
  return new Response(buf.slice(start, end + 1), {
    status: 206,
    headers: { "Content-Type": "audio/mpeg", "Content-Range": `bytes ${start}-${end}/${size}`,
               "Content-Length": String(end - start + 1), "Accept-Ranges": "bytes" },
  });
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;

  if (url.pathname.startsWith("/audio/")) {
    e.respondWith(caches.open(AUDIO).then(async (c) => {
      const hit = await c.match(url.href);
      return hit ? rangedFromCache(e.request, hit) : fetch(e.request);
    }));
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request)));
    return;
  }
  // Pages: network first, fall back to the last copy we saw (so Listen works offline).
  if (e.request.mode === "navigate") {
    e.respondWith(fetch(e.request).then((resp) => {
      const copy = resp.clone();
      caches.open(SHELL).then((c) => c.put(e.request, copy));
      return resp;
    }).catch(() => caches.match(e.request).then((hit) => hit || caches.match("/listen"))));
  }
});
