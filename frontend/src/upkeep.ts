// Fill-ups, maintenance and odometer: shared summary for the Home tiles and dash alerts,
// refreshed every minute and after any change on the Fuel or Service page.

export interface Readings {
  odometer_km: number | null; engine_hours: number | null; logged_km: number; logged_engine_h: number;
  logged_fuel_raw_l: number; distance_scale: number | null; odo_set_ts: number | null; hours_set_ts: number | null;
}
export interface Left { km?: number; hours?: number; days?: number; }
export type MaintStatus = "ok" | "soon" | "overdue" | "unknown";
export interface MaintItem {
  id: number; name: string; every_km: number | null; every_h: number | null; every_months: number | null; note: string;
  last_ts: number | null; last_odo: number | null; last_hours: number | null; status: MaintStatus; left: Left; life: number | null;
}
export interface Calibration { auto: boolean; applies: boolean; factor: number | null; tanks_used: number; tanks: number; current: number; }
export interface UpkeepSummary {
  readings: Readings;
  maintenance: { overdue: number; soon: number; unknown: number; due: { id: number; name: string; status: MaintStatus; left: Left }[] };
  fuel: Calibration & { last_fill_ts: number | null };
}

export let upkeep: UpkeepSummary | null = null;

export async function refreshUpkeep(): Promise<void> {
  try {
    const r = await fetch("/api/upkeep");
    if (r.ok) upkeep = await r.json();
  } catch { /* mock mode or dashd restarting */ }
}
refreshUpkeep();
setInterval(refreshUpkeep, 60_000);

export async function api<T = unknown>(method: string, url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, { method, headers: body ? { "Content-Type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined });
  const j = await r.json().catch(() => null);
  if (!r.ok) throw new Error(j?.detail ?? r.statusText);
  return j as T;
}

// "1,200 km", "35 h", "3 months": the most pressing measure first.
export function leftText(left: Left, status: MaintStatus): string {
  const parts: string[] = [];
  const fmt = (v: number, unit: string) => `${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })} ${unit}`;
  if (left.km !== undefined) parts.push(fmt(left.km, "km"));
  if (left.hours !== undefined) parts.push(fmt(left.hours, "h"));
  if (left.days !== undefined) parts.push(Math.abs(left.days) > 60 ? fmt(left.days / 30.44, "months") : fmt(left.days, "days"));
  if (!parts.length) return status === "unknown" ? "Log the last service to start tracking" : "";
  return status === "overdue" ? `Overdue by ${parts.join(" / ")}` : `Due in ${parts.join(" / ")}`;
}

export const numOrNull = (el: HTMLInputElement): number | null => {
  const v = el.value.trim().replace(/,/g, "");
  return v === "" || Number.isNaN(Number(v)) ? null : Number(v);
};

// <input type="datetime-local"> value in local time, and back to unix seconds.
export const localInput = (ts: number) => {
  const d = new Date(ts * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
};
export const fromLocalInput = (v: string): number | null => (v ? new Date(v).getTime() / 1000 : null);
export const day = (ts: number) => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
export const km = (v: number | null | undefined) => (v === null || v === undefined ? "--" : Math.round(v).toLocaleString());
