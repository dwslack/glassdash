export interface Signal { value: number; unit: string; age: number; stale: boolean; }
export interface Fix { lat: number; lon: number; heading: number; speed: number; source?: string; route?: string; }

export interface TripTotals {
  distance_km: number; fuel_l: number; moving_s: number; idle_s: number;
  l_per_100km: number | null; avg_speed: number | null;
}
export interface TripLive {
  active: boolean; running: boolean; fuel_lph: number;
  instant_l_per_100km: number | null; fuel_left_l: number | null; range_km: number | null;
  current: (TripTotals & { id: number; start_ts: number; max_speed: number }) | null;
  counters: Record<string, TripTotals & { since_ts: number }>;
}
export interface ScoreEvent { ts: number; kind: "brake" | "accel"; kmhs: number; speed: number; lat: number | null; lon: number | null; }
export interface TripScore {
  score: number; lost: { braking: number; acceleration: number; idling: number }; idle_pct: number;
  harsh_brakes: number; harsh_accels: number; long_idles: number; events?: ScoreEvent[];
}
export interface ScoreSummary {
  drives: number; distance_km: number; score: number | null; harsh_brakes: number; harsh_accels: number; idle_s: number; long_idles: number;
}
export interface TripRecord extends TripTotals {
  id: number; start_ts: number; end_ts: number | null; max_speed: number; track?: [number, number][]; trailer?: string;
  score?: TripScore | null; // only once the drive has ended
}

export interface Snapshot {
  ts: number; signals: Record<string, Signal>; gps: Fix | null; errors: Record<string, number>;
  trip?: TripLive | null;
  mil?: { mil: boolean; count: number } | null;
  body?: Body | null;
  nav?: NavState | null;
  sim?: { scenario: string; key_off: boolean; night: boolean } | null; // only when dashd runs the simulator
  health?: { drifting: { id: string; text: string }[] } | null; // early warnings from the health trends
  dashcam?: { on: boolean; recording: boolean; saved_ts: number | null } | null;
}

export interface NavState {
  status: "navigating" | "offroute" | "arrived";
  dest: { lat: number; lon: number; name?: string };
  road: string;
  step: number; done_m: number;
  next: { type: string; modifier: string; exit: number | null; exit_number: string; text: string; sub: string; instruction: string; distance_m: number };
  then: { type: string; modifier: string; exit: number | null } | null;
  lanes: { indications: string[]; valid: boolean }[] | null;
  remaining_m: number; remaining_s: number; eta_ts: number; off_m: number;
  speak: { id: number; text: string };
  route_id: number; rerouting: boolean; error: string;
  towing?: boolean;
  grade?: { now: number | null; hill: (Hill & { in_m: number; left_m: number }) | null } | null;
}

export interface Hill { kind: "descent" | "climb"; start_m: number; end_m: number; length_m: number; change_m: number; avg_pct: number; max_pct: number; }

export interface Body {
  door_driver?: boolean; door_passenger?: boolean; door_rear_left?: boolean; door_rear_right?: boolean;
  tailgate?: boolean; hood?: boolean; locked?: boolean;
  parking_lights?: boolean; low_beam?: boolean; high_beam?: boolean; fog?: boolean;
  turn_left?: boolean; turn_right?: boolean; hazard?: boolean; brake?: boolean; reverse?: boolean;
  belt_driver?: boolean; belt_passenger?: boolean; passenger_seated?: boolean; parking_brake?: boolean;
  confirmed?: boolean;
}

export interface PidInfo { name: string; mode: number; pid: number; ecu: number; unit: string; hz: number; confirmed: boolean; }
export interface Dtc { code: string; desc: string; }
export interface DtcRead {
  ts: number; mil: { mil: boolean; count: number } | null;
  ecus: Record<string, Record<"stored" | "pending" | "permanent", Dtc[] | null>>;
  cleared?: Record<string, boolean>;
}
