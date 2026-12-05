// Towing state from dashd: the trailers, which one is hitched up, and the rig that routing plans for.
// Changing the trailer is a setting (trailer = id), so every screen follows.
import { onSettings, saveSettings, settings } from "./settings";

export interface Trailer {
  id: string; name: string; weight_kg: number; length_m: number; height_m: number; width_m: number;
  axles: number; max_speed_kmh: number; brake_gain: string;
}
export interface Rig {
  towing: boolean; trailer: string; length_m: number; width_m: number; height_m: number; weight_t: number;
  axles: number; max_speed_kmh: number | null; warnings: string[];
}
export interface TowState { trailers: Trailer[]; active: string; rig: Rig; describe: string; truck: Record<string, number>; }

export let tow: TowState | null = null;
const listeners: ((t: TowState) => void)[] = [];
export function onTow(fn: (t: TowState) => void): void { listeners.push(fn); if (tow) fn(tow); }
function apply(t: TowState) { tow = t; listeners.forEach((fn) => fn(t)); }

export async function loadTow(): Promise<void> {
  try {
    const r = await fetch("/api/tow");
    if (r.ok) apply(await r.json());
  } catch { /* mock mode: no towing */ }
}

/** Add (no id) or change a trailer. Returns an error message, or null. */
export async function saveTrailer(t: Partial<Trailer>): Promise<string | null> {
  const { id, ...body } = t;
  const r = await fetch(id ? `/api/trailers/${id}` : "/api/trailers",
    { method: id ? "PUT" : "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) return j.detail ?? r.statusText;
  apply(j);
  return null;
}

export async function deleteTrailer(id: string): Promise<void> {
  const r = await fetch(`/api/trailers/${id}`, { method: "DELETE" });
  if (r.ok) apply(await r.json());
}

export const kg = (w: number) => (w >= 1000 ? `${(w / 1000).toFixed(1)} t` : `${w} kg`);

// Reload when another screen hitches up a different trailer.
let lastActive: string | null = null;
onSettings((s) => {
  if (s.trailer !== lastActive) { lastActive = s.trailer; loadTow(); }
});

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));

/** The trailer picker: a sheet with "No trailer" and each saved trailer. */
export function pickTrailer(toast?: (t: string) => void): void {
  const list = tow?.trailers ?? [];
  const sheet = document.createElement("div");
  sheet.id = "picker";
  sheet.innerHTML = `<div class="sheet"><div class="hd"><b>Towing</b><span>Routes are planned for the truck plus this trailer</span></div>
    <div class="grid">
      <button data-id="" class="${settings.trailer ? "" : "on"}">No trailer</button>
      ${list.map((t) => `<button data-id="${t.id}" class="${t.id === settings.trailer ? "on" : ""}">${esc(t.name)}<small>${kg(t.weight_kg)} · ${t.length_m} m · ${t.height_m} m high</small></button>`).join("")}
    </div>
    <div class="ft">${list.length ? "" : `<span class="empty">No trailers yet.</span>`}<a class="btn" href="#settings" data-act="edit">Add or edit trailers</a><button data-act="close">Done</button></div></div>`;
  document.body.appendChild(sheet);
  sheet.onclick = async (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>("button, a");
    if (e.target === sheet || b?.dataset.act) { sheet.remove(); return; }
    if (!b) return;
    sheet.remove();
    const id = b.dataset.id ?? "";
    const err = await saveSettings({ trailer: id });
    if (toast) toast(err ? `Not changed: ${err}` : id ? `Towing ${list.find((t) => t.id === id)?.name}` : "No trailer");
  };
}
