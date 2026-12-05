import maplibregl from "maplibre-gl";
import { buildBasemap, showBasemap } from "./basemap";
import { dur, num, when } from "./fmt";
import { settings } from "./settings";
import type { ScoreSummary, Snapshot, TripRecord, TripScore, TripTotals } from "./types";
import { api } from "./upkeep";

interface TripTag { business: boolean; purpose: string; start_label: string | null; end_label: string | null; purposes?: string[]; }
const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
const ymd = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

const grade = (score: number) => (score >= 85 ? "good" : score >= 65 ? "fair" : "poor");

// Trips page: Trip A/B counters, the week's driving score, a log of drives, and the selected drive's route.
// A drive's score shows once it has ended, never during it.
export function mountTrips(root: HTMLElement): { show: () => void; update: (s: Snapshot) => void } {
  root.innerHTML = `
    <div class="trips-side">
      <div class="counters"></div>
      <div class="week"></div>
      <div class="tow-eco" hidden></div>
      <details class="export">
        <summary>Export logbook (CSV, PDF)</summary>
        <div class="export-body">
          <label>From <input type="date" name="from"></label>
          <label>To <input type="date" name="to"></label>
          <label class="check"><input type="checkbox" name="biz"> Business trips only</label>
          <div class="row"><a class="btn" data-f="pdf" target="_blank">PDF</a><a class="btn" data-f="csv">CSV</a></div>
          <p class="up-help">Laid out for a CRA vehicle logbook: date, from, to, purpose, km and odometer, with business share for the period. Tag drives below as business and add the purpose.</p>
        </div>
      </details>
      <table class="trip-list">
        <thead><tr><th>Drive</th><th>km</th><th>time</th><th>L/100</th><th>L</th><th>score</th></tr></thead>
        <tbody></tbody>
      </table>
      <p class="empty" hidden>No drives yet. One is logged each time the engine runs and the truck moves.</p>
    </div>
    <div class="trip-detail">
      <div class="trip-map"></div>
      <div class="trip-facts"></div>
    </div>`;
  const counters = root.querySelector<HTMLElement>(".counters")!;
  const tbody = root.querySelector("tbody")!;
  const empty = root.querySelector<HTMLElement>(".empty")!;
  const towEco = root.querySelector<HTMLElement>(".tow-eco")!;
  const facts = root.querySelector<HTMLElement>(".trip-facts")!;
  const week = root.querySelector<HTMLElement>(".week")!;
  const mapEl = root.querySelector<HTMLElement>(".trip-map")!;
  let map: maplibregl.Map | null = null;
  let selected: number | null = null;

  const counterCard = (name: string) => {
    const el = document.createElement("div");
    el.className = "counter";
    el.innerHTML = `<div class="head"><b>Trip ${name}</b><button>Reset</button></div><div class="body"></div>`;
    el.querySelector("button")!.onclick = async () => {
      if (!confirm(`Reset Trip ${name}?`)) return;
      await fetch(`/api/counters/${name}/reset`, { method: "POST" });
    };
    counters.appendChild(el);
    return el.querySelector<HTMLElement>(".body")!;
  };
  const cards: Record<string, HTMLElement> = { A: counterCard("A"), B: counterCard("B") };

  // Logbook export: links straight to dashd, so the iPad's own viewer opens the PDF (share or print from there).
  const exp = root.querySelector<HTMLElement>(".export")!;
  const ex = (n: string) => exp.querySelector<HTMLInputElement>(`[name=${n}]`)!;
  const now = new Date();
  ex("from").value = ymd(new Date(now.getFullYear(), 0, 1));
  ex("to").value = ymd(now);
  const links = () => {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    exp.querySelectorAll<HTMLAnchorElement>("a[data-f]").forEach((a) => {
      const q = new URLSearchParams({ start: ex("from").value, end: ex("to").value, tz, format: a.dataset.f!, business: String(ex("biz").checked) });
      a.href = `/api/logbook?${q}`;
    });
  };
  exp.oninput = links;
  links();

  const totals = (t: TripTotals) =>
    `<span><b>${num(t.distance_km)}</b> km</span><span><b>${num(t.l_per_100km)}</b> L/100km</span>` +
    `<span><b>${num(t.fuel_l)}</b> L</span><span><b>${dur(t.moving_s + t.idle_s)}</b></span>`;

  async function load() {
    let trips: TripRecord[] = [];
    try { trips = (await (await fetch("/api/trips")).json()).trips ?? []; } catch { /* mock mode */ }
    empty.hidden = trips.length > 0;
    // Towing burns far more; keep it out of the everyday figure (last 12 months).
    try {
      const e = await (await fetch("/api/trips/economy")).json();
      towEco.hidden = !e.towing?.drives;
      towEco.innerHTML = `<span>Towing <b>${num(e.towing.l_per_100km)}</b> L/100km over ${num(e.towing.distance_km, 0)} km</span>` +
        `<span>Not towing <b>${num(e.solo.l_per_100km)}</b> L/100km</span>`;
    } catch { towEco.hidden = true; }
    tbody.innerHTML = "";
    for (const t of trips) {
      const tr = document.createElement("tr");
      tr.className = (t.end_ts === null ? "live " : "") + (t.id === selected ? "sel" : "");
      tr.innerHTML = `<td>${when(t.start_ts)}${t.end_ts === null ? " <i>now</i>" : ""}${t.trailer ? `<small class="towed">towing ${t.trailer.replace(/</g, "&lt;")}</small>` : ""}</td><td>${num(t.distance_km)}</td>` +
        `<td>${dur(t.moving_s + t.idle_s)}</td><td>${num(t.l_per_100km)}</td><td>${num(t.fuel_l)}</td>` +
        `<td>${t.score ? `<span class="score ${grade(t.score.score)}">${t.score.score}</span>` : ""}</td>`;
      tr.onclick = () => select(t.id);
      tbody.appendChild(tr);
    }
    loadWeek();
    if (selected === null && trips.length) select(trips[0].id);
    else if (selected !== null && trips.find((t) => t.id === selected)?.end_ts === null && !facts.contains(document.activeElement)) showDetail(selected);
  }

  async function loadWeek() {
    let s: { this_week: ScoreSummary; last_week: ScoreSummary };
    try { s = await (await fetch("/api/scores/summary")).json(); } catch { week.innerHTML = ""; return; }
    const w = s.this_week, p = s.last_week;
    if (!w?.drives) { week.innerHTML = ""; return; }
    const trend = p?.score != null && w.score != null && w.score !== p.score ? ` <small>${w.score > p.score ? "up" : "down"} from ${p.score} the week before</small>` : "";
    week.innerHTML = `<div class="head"><b>Driving score, last 7 days</b><span class="score big ${grade(w.score!)}">${w.score}</span></div>` +
      `<div class="facts"><span><b>${w.drives}</b> drives</span><span><b>${num(w.distance_km, 0)}</b> km</span>` +
      `<span><b>${w.harsh_brakes}</b> hard stops</span><span><b>${w.harsh_accels}</b> hard starts</span>` +
      `<span>idle <b>${dur(w.idle_s)}</b></span></div>${trend}`;
  }

  function select(id: number) {
    selected = id;
    showDetail(id);
    load();
  }

  async function showDetail(id: number) {
    const t: TripRecord = await (await fetch(`/api/trips/${id}`)).json();
    facts.innerHTML = `<h3>${when(t.start_ts)}</h3><div class="facts">${totals(t)}` +
      `<span>avg <b>${num(t.avg_speed, 0)}</b> km/h</span><span>max <b>${num(t.max_speed, 0)}</b> km/h</span>` +
      `<span>idle <b>${dur(t.idle_s)}</b></span></div>` + scoreFacts(t) +
      `<div class="trip-tag"></div>` +
      `<button class="del">Delete drive</button>`;
    showTag(id, facts.querySelector<HTMLElement>(".trip-tag")!);
    facts.querySelector<HTMLButtonElement>(".del")!.onclick = async () => {
      if (!confirm("Delete this drive from the log?")) return;
      await fetch(`/api/trips/${id}`, { method: "DELETE" });
      selected = null; load();
    };
    drawRoute(t.track ?? [], t.score?.events ?? []);
  }

  function scoreFacts(t: TripRecord): string {
    if (t.end_ts === null) return `<p class="note">Driving score shows when this drive ends.</p>`;
    const s: TripScore | null | undefined = t.score;
    if (!s) return "";
    const lost = Object.entries(s.lost).filter(([, v]) => v > 0).map(([k, v]) => `${k} −${num(v, 0)}`).join(", ");
    return `<div class="score-card"><span class="score big ${grade(s.score)}">${s.score}</span><div class="facts">` +
      `<span><b>${s.harsh_brakes}</b> hard stop${s.harsh_brakes === 1 ? "" : "s"}</span>` +
      `<span><b>${s.harsh_accels}</b> hard start${s.harsh_accels === 1 ? "" : "s"}</span>` +
      `<span>idling <b>${s.idle_pct}%</b>${s.long_idles ? ` (${s.long_idles} over 5 min)` : ""}</span>` +
      `${lost ? `<span class="lost">${lost}</span>` : "<span>nothing to improve</span>"}</div></div>`;
  }

  // Business / personal, purpose, and the from/to names that go in the logbook.
  async function showTag(id: number, el: HTMLElement) {
    let tag: TripTag;
    try { tag = await api<TripTag>("GET", `/api/trips/${id}/tag`); } catch { return; }
    el.innerHTML = `<div class="seg"><button data-b="0">Personal</button><button data-b="1">Business</button></div>
      <label>Purpose<input name="purpose" list="purposes-${id}" maxlength="120" value="${esc(tag.purpose)}" placeholder="e.g. client site visit"></label>
      <datalist id="purposes-${id}">${(tag.purposes ?? []).map((p) => `<option value="${esc(p)}">`).join("")}</datalist>
      <label>From<input name="start_label" maxlength="120" value="${esc(tag.start_label ?? "")}" placeholder="named on export"></label>
      <label>To<input name="end_label" maxlength="120" value="${esc(tag.end_label ?? "")}" placeholder="named on export"></label>`;
    const seg = () => el.querySelectorAll<HTMLButtonElement>(".seg button").forEach((b) => b.classList.toggle("on", (b.dataset.b === "1") === tag.business));
    seg();
    const save = async (change: Partial<TripTag>) => {
      try { tag = { ...tag, ...(await api<TripTag>("PUT", `/api/trips/${id}/tag`, change)) }; seg(); } catch { /* keep what's shown */ }
    };
    el.querySelector<HTMLElement>(".seg")!.onclick = (e) => {
      const b = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
      if (b) save({ business: b.dataset.b === "1" });
    };
    el.querySelectorAll<HTMLInputElement>("input").forEach((inp) => { inp.onchange = () => save({ [inp.name]: inp.value }); });
  }

  let creating = false;
  async function drawRoute(track: [number, number][], events: NonNullable<TripScore["events"]>) {
    const coords = track.map(([lat, lon]) => [lon, lat]);
    const data = { type: "Feature" as const, properties: {}, geometry: { type: "LineString" as const, coordinates: coords } };
    // Where the hard stops (red) and hard starts (amber) happened.
    const marks = { type: "FeatureCollection" as const, features: events.filter((e) => e.lat !== null && e.lon !== null).map((e) => (
      { type: "Feature" as const, properties: { kind: e.kind }, geometry: { type: "Point" as const, coordinates: [e.lon!, e.lat!] } })) };
    const fit = () => {
      if (coords.length < 2) return;
      const b = coords.reduce((bb, c) => bb.extend(c as [number, number]), new maplibregl.LngLatBounds(coords[0] as [number, number], coords[0] as [number, number]));
      map!.fitBounds(b, { padding: 30, duration: 0 });
    };
    if (!map) {
      if (creating) return;
      creating = true;
      const bm = await buildBasemap(settings.esri_key);
      map = new maplibregl.Map({ container: mapEl, attributionControl: { compact: true }, center: [-122.5, 49.1], zoom: 9, style: bm.style });
      map.on("load", () => {
        showBasemap(map!, bm, "street");
        map!.addSource("trip", { type: "geojson", data });
        map!.addLayer({ id: "trip", type: "line", source: "trip", paint: { "line-color": "#3fb6ff", "line-width": 5 } });
        map!.addSource("events", { type: "geojson", data: marks });
        map!.addLayer({ id: "events", type: "circle", source: "events", paint: {
          "circle-radius": 7, "circle-stroke-width": 2, "circle-stroke-color": "#05070a",
          "circle-color": ["match", ["get", "kind"], "brake", "#ff4d4d", "#ffb020"] } });
        fit();
      });
    } else {
      (map.getSource("trip") as maplibregl.GeoJSONSource | undefined)?.setData(data);
      (map.getSource("events") as maplibregl.GeoJSONSource | undefined)?.setData(marks);
      map.resize();
      fit();
    }
  }

  // Keep the list (and the live drive's row) current while the page is open.
  setInterval(() => { if (!root.hidden) load(); }, 5000);

  return {
    show: () => { load(); map?.resize(); },
    update: (s) => {
      const c = s.trip?.counters;
      if (!c) return;
      for (const k of Object.keys(cards)) if (c[k]) cards[k].innerHTML = totals(c[k]);
    },
  };
}
