import { VIEWS } from "./views";
import { tow } from "./tow";
import type { Snapshot } from "./types";
import { type Left, leftText, refreshUpkeep, upkeep } from "./upkeep";

// Home: a launcher for every page and dash view, plus (when dashd runs the simulator) one-tap test scenarios.
// Scenarios live on dashd (/api/sim/scenarios), so loading one on the iPad changes what the Pi screen shows too.

interface Scenario { id: string; name: string; about: string; show: string; }
interface Tile { id: string; name: string; icon: string; open: () => void; hint?: (s: Snapshot) => string; }

const ICONS: Record<string, string> = {
  gauge: `<path d="M4 17a8 8 0 1 1 16 0"/><path d="M12 17l4-5"/>`,
  tow: `<path d="M3 15h10V8h4l3 4v3h-2"/><circle cx="7" cy="17" r="2"/><circle cx="16" cy="17" r="2"/><path d="M1 15h2"/>`,
  leaf: `<path d="M5 19c0-8 5-13 14-14-1 9-6 14-14 14z"/><path d="M5 19l7-7"/>`,
  grid: `<rect x="4" y="4" width="7" height="7" rx="1"/><rect x="13" y="4" width="7" height="7" rx="1"/><rect x="4" y="13" width="7" height="7" rx="1"/><rect x="13" y="13" width="7" height="7" rx="1"/>`,
  map: `<path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2z"/><path d="M9 4v14M15 6v14"/>`,
  nav: `<path d="M12 3l7 18-7-4-7 4z"/>`,
  truck: `<path d="M2 15V9h11v6M13 11h5l3 3v1h-1"/><circle cx="6" cy="16" r="2"/><circle cx="17" cy="16" r="2"/>`,
  trips: `<path d="M4 19V5M4 19h16"/><path d="M7 15l4-4 3 3 5-6"/>`,
  pulse: `<path d="M3 12h4l2-5 3 10 2-5h7"/><path d="M12 21s-8-5-8-11a4 4 0 0 1 8-1 4 4 0 0 1 8 1c0 6-8 11-8 11z" opacity=".35"/>`,
  wrench: `<path d="M14 6a4 4 0 0 0 5 5l-8 8a2 2 0 0 1-3-3l8-8a4 4 0 0 0-2-2z"/>`,
  signal: `<path d="M3 12h3l2-6 4 12 2-6h7"/>`,
  cam: `<rect x="3" y="7" width="13" height="10" rx="2"/><path d="M16 11l5-3v8l-5-3"/>`,
  pump: `<path d="M4 20V5a1 1 0 0 1 1-1h7a1 1 0 0 1 1 1v15M3 20h11M6 8h5"/><path d="M13 10h2a2 2 0 0 1 2 2v4a1.5 1.5 0 0 0 3 0V8l-3-3"/>`,
  service: `<rect x="4" y="5" width="16" height="15" rx="1.5"/><path d="M8 3v4M16 3v4M4 10h16M8 14l2 2 4-4"/>`,
  cog: `<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2"/>`,
};
const VIEW_ICON: Record<string, string> = { drive: "gauge", tow: "tow", economy: "leaf", engine: "grid", map: "map" };
const icon = (k: string) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[k] ?? ICONS.gauge}</svg>`;

const num = (s: Snapshot, k: string) => (s.signals[k] && !s.signals[k].stale ? s.signals[k].value : null);
const showView = (id: string) => { location.hash = "#dash"; window.dispatchEvent(new CustomEvent("glassdash:view", { detail: id })); };
const page = (h: string) => () => { location.hash = h; };

export function mountHome(root: HTMLElement, toast: (text: string) => void) {
  const tiles: Tile[] = [
    ...VIEWS.map((v): Tile => ({ id: `view-${v.id}`, name: v.name, icon: VIEW_ICON[v.id] ?? "gauge", open: () => showView(v.id),
      hint: v.id === "tow" ? (s) => {
        const t = num(s, "trans_temp"), name = tow?.rig.towing ? tow.rig.trailer : "";
        return [name, t === null ? "" : `Trans ${t.toFixed(0)}°C`].filter(Boolean).join(" · ");
      }
        : v.id === "drive" ? (s) => { const t = num(s, "speed"); return t === null ? "" : `${t.toFixed(0)} km/h`; }
        : v.id === "economy" ? (s) => { const l = s.trip?.current?.l_per_100km; return l ? `${l.toFixed(1)} L/100 km` : ""; }
        : undefined })),
    { id: "navigate", name: "Navigate", icon: "nav", open: () => { location.hash = "#dash"; window.dispatchEvent(new Event("glassdash:navigate")); },
      hint: (s) => (s.nav?.dest?.name ? `To ${s.nav.dest.name}` : "") },
    { id: "truck", name: "Truck", icon: "truck", open: page("#truck"),
      hint: (s) => { const b = s.body; if (!b) return ""; const open = ["door_driver", "door_passenger", "door_rear_left", "door_rear_right", "tailgate", "hood"].filter((k) => b[k as keyof typeof b]).length;
        return open ? `${open} open` : b.locked ? "Locked" : "Closed"; } },
    { id: "trips", name: "Trips", icon: "trips", open: page("#trips"),
      hint: (s) => { const c = s.trip?.current; return c ? `This trip ${c.distance_km.toFixed(1)} km` : s.trip?.range_km ? `Range ${s.trip.range_km.toFixed(0)} km` : ""; } },
    { id: "diag", name: "Diagnostics", icon: "wrench", open: page("#diag"),
      hint: (s) => (s.mil ? (s.mil.mil ? `Check engine, ${s.mil.count} code${s.mil.count === 1 ? "" : "s"}` : "No codes") : "") },
    { id: "health", name: "Health", icon: "pulse", open: page("#health"),
      hint: (s) => { const n = s.health?.drifting?.length ?? 0; return s.health ? (n ? `${n} drifting` : "Nothing drifting") : ""; } },
    { id: "clips", name: "Dashcam", icon: "cam", open: page("#clips"),
      hint: (s) => (s.dashcam?.recording ? "Recording" : s.dashcam?.on ? "Not recording" : "Off") },
    { id: "fuel", name: "Fuel log", icon: "pump", open: page("#fuel"),
      hint: () => { const f = upkeep?.fuel; if (!f) return ""; const days = f.last_fill_ts ? Math.floor((Date.now() / 1000 - f.last_fill_ts) / 86400) : null;
        return days === null ? "Log a fill-up" : `Last fill ${days === 0 ? "today" : `${days} d ago`} · cal ${f.current.toFixed(2)}`; } },
    { id: "service", name: "Service", icon: "service", open: page("#service"),
      hint: () => { const m = upkeep?.maintenance; if (!m) return ""; const d = m.due[0];
        if (!d) return upkeep!.readings.odometer_km === null ? "Set the odometer" : "Nothing due";
        const first = leftText({ km: d.left.km } as Left, d.status) || leftText(d.left, d.status);
        return `${d.name.replace(/ and .*/, "")}: ${first.replace(/ \/ .*/, "").toLowerCase()}`; } },
    { id: "learn", name: "Map a signal", icon: "signal", open: page("#learn") },
    { id: "settings", name: "Settings", icon: "cog", open: page("#settings") },
  ];

  root.innerHTML = `<div class="home-inner">
    <h3>Open</h3>
    <div class="tiles">${tiles.map((t) => `<button class="tile" data-t="${t.id}">${icon(t.icon)}<b>${t.name}</b><small></small></button>`).join("")}</div>
    <section class="scen" hidden>
      <h3>Test scenarios <span>simulator</span></h3>
      <div class="scen-list"></div>
      <div class="scen-route"><label>Route <select></select></label></div>
      <p class="scen-note">Switches live, no restart. Every screen follows. Back to the real truck: <code>sudo glassdash-mode real</code> on the Pi.</p>
    </section>
  </div>`;

  const byId = new Map(tiles.map((t) => [t.id, t]));
  const hints = new Map(Array.from(root.querySelectorAll<HTMLElement>(".tile")).map((b) => [b.dataset.t!, b.querySelector("small")!]));
  root.querySelector<HTMLElement>(".tiles")!.onclick = (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>(".tile");
    if (b) byId.get(b.dataset.t!)?.open();
  };

  const scen = root.querySelector<HTMLElement>(".scen")!;
  const list = scen.querySelector<HTMLElement>(".scen-list")!;
  const routeSel = scen.querySelector<HTMLSelectElement>("select")!;
  let scenarios: Scenario[] = [];
  let current = "";

  const mark = () => list.querySelectorAll<HTMLButtonElement>("button").forEach((b) => b.classList.toggle("on", b.dataset.s === current));

  async function load() {
    try {
      const [sc, rt] = await Promise.all([fetch("/api/sim/scenarios").then((r) => r.json()), fetch("/api/sim/routes").then((r) => r.json())]);
      scen.hidden = !sc.sim;
      if (!sc.sim) return;
      scenarios = sc.scenarios;
      current = sc.current;
      list.innerHTML = scenarios.map((s) => `<button data-s="${s.id}"><b>${s.name}</b><small>${s.about}</small></button>`).join("");
      mark();
      routeSel.innerHTML = rt.routes.map((r: { id: string; name: string }) => `<option value="${r.id}">${r.name}</option>`).join("");
      routeSel.value = rt.current ?? "";
    } catch { scen.hidden = true; } // mock mode or no dashd
  }

  list.onclick = async (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
    if (!b) return;
    const res = await fetch("/api/sim/scenario", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: b.dataset.s }) });
    const body = await res.json().catch(() => null);
    if (!res.ok || !body) { toast(`Not loaded: ${body?.detail ?? res.statusText}`); return; }
    current = body.current;
    mark();
    const s: Scenario = body.scenario;
    toast(s.name);
    if (s.show.startsWith("#")) location.hash = s.show;
    else if (s.show) showView(s.show);
  };
  routeSel.onchange = async () => {
    const res = await fetch("/api/sim/route", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: routeSel.value }) });
    const body = await res.json().catch(() => null);
    toast(res.ok && body ? `Route: ${body.name}` : `Route not changed: ${body?.detail ?? res.statusText}`);
  };

  return {
    show: () => { refreshUpkeep(); load(); },
    update(s: Snapshot) {
      if (root.hidden) return;
      for (const t of tiles) if (t.hint) hints.get(t.id)!.textContent = t.hint(s);
      if (s.sim && s.sim.scenario !== current) { current = s.sim.scenario; mark(); } // another screen changed it
    },
  };
}
