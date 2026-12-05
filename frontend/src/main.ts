import "./style.css";
import { mountAlerts } from "./alerts";
import { mountClips } from "./clips";
import { mountDiag } from "./diag";
import { mountHealth } from "./health";
import { mountFuel } from "./fuelPage";
import { mountHome } from "./home";
import { mountLearn } from "./learn";
import { mountMap } from "./map";
import { forceNight, mountNight } from "./night";
import { loadSettings } from "./settings";
import { mountService } from "./servicePage";
import { mountSettings } from "./settingsPage";
import { mockStream } from "./mock";
import { mountTrips } from "./trips";
import { mountTruck } from "./truck";
import type { Snapshot } from "./types";
import { mountViews } from "./views";

const conn = document.getElementById("conn")!;
const debug = document.getElementById("debug")!;
document.getElementById("debug-toggle")!.onclick = () => { debug.hidden = !debug.hidden; };

const toastEl = document.getElementById("toast")!;
let toastTimer: number | undefined;
function toast(text: string) {
  toastEl.textContent = text;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toastEl.hidden = true; }, 1800);
}
const updateViews = mountViews(document.getElementById("app")!, document.getElementById("left")!, toast);
const updateMapP = loadSettings().then(() =>
  mountMap(document.getElementById("map")!, document.getElementById("map-note")!, document.getElementById("map-toggle") as HTMLButtonElement));
const trips = mountTrips(document.getElementById("trips")!);
const diag = mountDiag(document.getElementById("diag")!);
const health = mountHealth(document.getElementById("health")!);
const truckPage = document.getElementById("truck")!;
truckPage.innerHTML = `<div class="truck-big"></div><div class="truck-side"></div>`;
const updateTruckBig = mountTruck(truckPage.querySelector(".truck-big")!, false);
const updateTruckList = mountTruck(truckPage.querySelector(".truck-side")!, true);
truckPage.querySelector(".truck-side svg")?.remove(); // the side panel only needs the list
const updateTruckMini = mountTruck(document.getElementById("truck-mini")!, false);
const updateAlerts = mountAlerts(document.getElementById("alerts")!);
const updateNight = mountNight(document.getElementById("dimmer")!);
mountSettings(document.getElementById("settings")!);
const learn = mountLearn(document.getElementById("learn")!);
const home = mountHome(document.getElementById("home")!, toast);
const clips = mountClips(document.getElementById("clips")!, document.getElementById("rec") as HTMLButtonElement, toast);
const fuel = mountFuel(document.getElementById("fuel")!, toast);
const service = mountService(document.getElementById("service")!, toast);
loadSettings();
let lastGps = 0;

// Views: #dash (default), #home (launcher + sim scenarios), #truck, #trips, #fuel, #service, #diag, #health, #settings. The dash keeps updating while hidden so the map is current on return.
const views: Record<string, { el: HTMLElement; onShow?: () => void }> = {
  dash: { el: document.getElementById("app")! },
  home: { el: document.getElementById("home")!, onShow: home.show },
  trips: { el: document.getElementById("trips")!, onShow: trips.show },
  truck: { el: truckPage },
  diag: { el: document.getElementById("diag")!, onShow: diag.show },
  health: { el: document.getElementById("health")!, onShow: health.show },
  settings: { el: document.getElementById("settings")!, onShow: loadSettings },
  learn: { el: document.getElementById("learn")!, onShow: learn.show },
  clips: { el: document.getElementById("clips")!, onShow: clips.show },
  fuel: { el: document.getElementById("fuel")!, onShow: fuel.show },
  service: { el: document.getElementById("service")!, onShow: service.show },
};
function route() {
  const name = location.hash.slice(1) in views ? location.hash.slice(1) : "dash";
  for (const [k, v] of Object.entries(views)) v.el.hidden = k !== name;
  document.querySelectorAll<HTMLAnchorElement>("#nav a").forEach((a) => a.classList.toggle("on", a.hash === `#${name}`));
  views[name].onShow?.();
  if (name === "dash") updateMapP.then(() => window.dispatchEvent(new Event("resize")));
}
window.addEventListener("hashchange", route);
route();

async function onSnap(s: Snapshot) {
  updateViews(s);
  trips.update(s);
  diag.update(s);
  updateAlerts(s);
  updateTruckMini(s);
  if (!truckPage.hidden) { updateTruckBig(s); updateTruckList(s); }
  forceNight(!!s.sim?.night);
  updateNight(s.gps);
  home.update(s);
  clips.update(s);
  if (!debug.hidden) debug.textContent = JSON.stringify(s, null, 1);
  const now = performance.now();
  if (now - lastGps > 200) { lastGps = now; (await updateMapP)(s.gps, s.nav); }
}

// Connection to dashd. The iPad may open the dash before the Pi's WiFi is up, sleep with the
// socket open, or walk out of range, so: reconnect every second, give up on a socket that has
// gone quiet, retry at once when the app comes back to the front, and show a "Waiting for the
// truck" screen after a few seconds without data.
const waiting = document.getElementById("waiting")!;
const waitingDetail = waiting.querySelector<HTMLElement>(".waiting-detail")!;
const RETRY_MS = 1000;
const QUIET_MS = 4000;       // no snapshot for this long = dead socket (dashd pushes 20 a second)
const WAITING_AFTER_MS = 3000;
let ws: WebSocket | null = null;
let gotData = false;         // any snapshot since this page loaded
let failedBeforeData = false; // tried and failed before the first snapshot: the page booted offline
let lastMsg = 0;
let downSince = performance.now();
let retryTimer: number | undefined;

function setDown() {
  if (!downSince) downSince = performance.now();
  conn.textContent = "reconnecting"; conn.className = "";
}

function connect() {
  clearTimeout(retryTimer);
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = new WebSocket(`${proto}://${location.host}/ws`);
  ws = sock;
  sock.onopen = () => { conn.textContent = "live"; conn.className = "ok"; lastMsg = performance.now(); };
  sock.onmessage = (e) => {
    if (!gotData && failedBeforeData) {
      // The page started while the Pi was unreachable, so settings and the map never loaded.
      // Now that it's here, start over once (the service worker made the offline start possible).
      location.reload();
      return;
    }
    gotData = true;
    lastMsg = performance.now();
    downSince = 0;
    waiting.hidden = true;
    onSnap(JSON.parse(e.data));
  };
  sock.onclose = () => {
    if (ws !== sock) return;
    ws = null;
    if (!gotData) failedBeforeData = true;
    setDown();
    retryTimer = window.setTimeout(connect, RETRY_MS);
  };
}

function watchdog() {
  const now = performance.now();
  if (ws?.readyState === WebSocket.OPEN && now - lastMsg > QUIET_MS) ws.close(); // onclose reconnects
  if (downSince && now - downSince > WAITING_AFTER_MS) {
    waiting.hidden = false;
    waitingDetail.textContent = `Looking for ${location.host}` + (navigator.onLine ? "" : " (no WiFi)");
  }
}

function wake() {
  // Back from the background or WiFi changed: don't wait for the retry timer.
  if (document.visibilityState !== "visible") return;
  if (ws?.readyState === WebSocket.OPEN && performance.now() - lastMsg > QUIET_MS) ws.close();
  else connect();
}

if (new URLSearchParams(location.search).has("mock")) { conn.textContent = "mock data"; mockStream(onSnap); }
else {
  connect();
  setInterval(watchdog, 1000);
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("online", wake);
  window.addEventListener("pageshow", wake);
}

// Offline start for the home-screen app (see public/sw.js). Not in `just dev`, where it would
// get in the way of hot reload.
if (import.meta.env.PROD && "serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch((e) => console.warn("service worker not registered", e));
}
