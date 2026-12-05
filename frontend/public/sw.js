// Service worker: keeps a copy of the dash itself (HTML, scripts, styles, icons) on the iPad, so
// the home-screen app opens straight away even before the Pi's WiFi is up and shows "Waiting for
// the truck" instead of a Safari error page. Live data (/api, /ws), map tiles and map fonts always
// go to the Pi and are never cached here.
const CACHE = "glassdash-shell-v1";
const SHELL = ["/", "/manifest.webmanifest", "/icons/apple-touch-icon.png", "/icons/icon-192.png"];
const NAV_TIMEOUT_MS = 4000;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k !== CACHE) await caches.delete(k);
    await self.clients.claim();
  })());
});

const isShellAsset = (url) =>
  url.pathname.startsWith("/assets/") || url.pathname.startsWith("/icons/") || url.pathname === "/manifest.webmanifest";

// Drop built scripts/styles that the latest index.html no longer uses (each UI build renames them).
async function prune(html) {
  const used = new Set([...html.matchAll(/\/assets\/[^"'\s)]+/g)].map((m) => m[0]));
  const c = await caches.open(CACHE);
  for (const req of await c.keys()) {
    const p = new URL(req.url).pathname;
    if (p.startsWith("/assets/") && !used.has(p)) await c.delete(req);
  }
}

async function page(req) {
  const c = await caches.open(CACHE);
  try {
    // Network first, so a UI update on the Pi shows up on the next open.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), NAV_TIMEOUT_MS);
    const res = await fetch(req, { signal: ctl.signal });
    clearTimeout(timer);
    if (res.ok) {
      const copy = res.clone();
      copy.text().then(async (html) => {
        await c.put("/", new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8" } }));
        await prune(html);
      });
    }
    return res;
  } catch {
    return (await c.match("/")) || new Response("Glass dash isn't reachable yet.", { status: 503 });
  }
}

async function asset(req) {
  const c = await caches.open(CACHE);
  const hit = await c.match(req);
  if (hit) return hit; // built assets have content hashes in their names, so a hit is never stale
  const res = await fetch(req);
  if (res.ok) c.put(req, res.clone());
  return res;
}

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === "navigate") e.respondWith(page(req));
  else if (isShellAsset(url)) e.respondWith(asset(req));
  // everything else (/api, /ws, /tiles, /map-assets, the CA download) goes straight to the Pi
});
