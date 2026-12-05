"""Lifetime meters: distance, raw fuel and engine time the dash has logged, plus the truck's odometer.

A 2011 truck doesn't report its odometer or engine hours over standard OBD, so the dash
keeps its own running totals from OBD speed, MAF and RPM, and ties them to the cluster
with readings the driver types in (at a fill-up, a service, or in the Service page):

  odometer now = last reading typed in + km logged since then x distance scale

The distance scale corrects OBD speed against the cluster once two readings are at least
SCALE_MIN_KM apart (tire size changes both, so it's worth having).

Fuel is kept *uncalibrated* (MAF at stoichiometric), so the fill-up log can work out the
calibration factor without being skewed by whatever factor was set at the time.

Engine on/off edges are written to meter_marks, so the meter value at any past moment
(a trip's start, a back-dated fill-up) can be looked up later.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time

from .bus import SignalBus
from .fuel import fuel_lph

RUNNING_RPM = 300.0
CHECKPOINT_S = 15.0
TICK_S = 0.2
SCALE_MIN_KM = 200.0
SCALE_LIMITS = (0.85, 1.15)
KINDS = ("odo", "hours")

SCHEMA = """
create table if not exists meter (
  id integer primary key check (id = 1),
  ts real not null, km real not null, fuel_raw_l real not null, engine_s real not null, running integer not null
);
create table if not exists meter_marks (
  ts real not null, km real not null, fuel_raw_l real not null, engine_s real not null, running integer not null
);
create index if not exists meter_marks_ts on meter_marks (ts);
create table if not exists meter_anchors (
  id integer primary key, ts real not null, kind text not null, value real not null, meter real not null, source text
);
"""


class Meter:
    def __init__(self, sig: SignalBus, db: sqlite3.Connection):
        self.sig = sig
        self.db = db
        db.executescript(SCHEMA)
        r = db.execute("select ts, km, fuel_raw_l, engine_s, running from meter where id = 1").fetchone()
        if r is None:
            now = time.time()
            db.execute("insert into meter values (1, ?, 0, 0, 0, 0)", (now,))
            self.ts, self.km, self.fuel_raw_l, self.engine_s, self.running = now, 0.0, 0.0, 0.0, False
        else:
            self.ts, self.km, self.fuel_raw_l, self.engine_s = r[0], r[1], r[2], r[3]
            self.running = False
            if r[4]:  # power was cut with the engine running: close it at the last checkpoint
                self._mark(r[0])
        db.commit()
        self._last_tick: float | None = None
        self._last_checkpoint = 0.0

    # ---- integration ----

    def _fresh(self, name: str, now: float) -> float | None:
        r = self.sig.signals.get(name)
        return None if r is None or self.sig.is_stale(r, now) else r.value

    def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        dt = 0.0 if self._last_tick is None else min(now - self._last_tick, 2.0)
        self._last_tick = now
        rpm = self._fresh("rpm", now)
        running = rpm is not None and rpm > RUNNING_RPM
        if running and dt > 0 and self.running:
            speed = self._fresh("speed", now) or 0.0
            maf = self._fresh("maf", now)
            self.km += speed * dt / 3600
            self.fuel_raw_l += (fuel_lph(maf) if maf is not None else 0.0) * dt / 3600
            self.engine_s += dt
        self.ts = now
        if running != self.running:
            self.running = running
            self._mark(now)
            self.save()
        elif running and now - self._last_checkpoint >= CHECKPOINT_S:
            self._last_checkpoint = now
            self.save()

    def _mark(self, ts: float) -> None:
        self.db.execute("insert into meter_marks values (?, ?, ?, ?, ?)",
                        (ts, self.km, self.fuel_raw_l, self.engine_s, int(self.running)))

    def save(self) -> None:
        self.db.execute("update meter set ts=?, km=?, fuel_raw_l=?, engine_s=?, running=? where id=1",
                        (self.ts, self.km, self.fuel_raw_l, self.engine_s, int(self.running)))
        self.db.commit()

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                self.tick()
                await asyncio.sleep(TICK_S)
        finally:
            self.save()

    # ---- lookups ----

    def now(self) -> dict:
        return {"ts": self.ts, "km": self.km, "fuel_raw_l": self.fuel_raw_l, "engine_s": self.engine_s}

    def at(self, ts: float | None) -> dict:
        """Meter values at a moment: the current values for now or later, else the last engine on/off edge
        at or before ts (between edges the engine was off, or it's mid-drive and the edge is the start)."""
        if ts is None or ts >= self.ts:
            return self.now()
        r = self.db.execute("select ts, km, fuel_raw_l, engine_s from meter_marks where ts <= ? order by ts desc limit 1",
                            (ts,)).fetchone()
        if r is None:
            return {"ts": ts, "km": 0.0, "fuel_raw_l": 0.0, "engine_s": 0.0}
        return {"ts": r[0], "km": r[1], "fuel_raw_l": r[2], "engine_s": r[3]}

    # ---- odometer and engine hours, anchored to readings the driver typed in ----

    def set_reading(self, kind: str, value: float, ts: float | None = None, source: str = "") -> dict:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        if not 0 <= value < 2_000_000:
            raise ValueError("reading out of range")
        ts = ts if ts is not None else time.time()
        m = self.at(ts)
        meter = m["km"] if kind == "odo" else m["engine_s"] / 3600
        self.db.execute("insert into meter_anchors (ts, kind, value, meter, source) values (?, ?, ?, ?, ?)",
                        (ts, kind, float(value), meter, source[:40]))
        self.db.commit()
        return self.readings()

    def _anchors(self, kind: str) -> list[sqlite3.Row]:
        return self.db.execute("select ts, value, meter from meter_anchors where kind=? order by ts", (kind,)).fetchall()

    def distance_scale(self) -> float | None:
        """Cluster km per logged km, from the oldest and newest odometer readings; None until far enough apart."""
        a = self._anchors("odo")
        if len(a) < 2:
            return None
        d_meter, d_odo = a[-1][2] - a[0][2], a[-1][1] - a[0][1]
        if d_meter < SCALE_MIN_KM or d_odo <= 0:
            return None
        lo, hi = SCALE_LIMITS
        s = d_odo / d_meter
        return s if lo <= s <= hi else None  # outside that, a reading was mistyped: don't trust it

    def odometer(self, km: float | None = None) -> float | None:
        """Cluster odometer at a meter distance (default now); None until a reading has been entered."""
        a = self._anchors("odo")
        if not a:
            return None
        km = self.km if km is None else km
        # The reading just before this point, so history before a correction stays as it was.
        base = next((x for x in reversed(a) if x[2] <= km), a[0])
        return base[1] + (km - base[2]) * (self.distance_scale() or 1.0)

    def known_since(self) -> float | None:
        """When the dash started counting (first engine edge or first reading); nothing is known before."""
        r = self.db.execute("select min(ts) from (select min(ts) ts from meter_marks union all select min(ts) from meter_anchors)").fetchone()
        return r[0] if r else None

    def odometer_at(self, ts: float) -> float | None:
        since = self.known_since()
        if since is None or ts < since - 60:
            return None
        return self.odometer(self.at(ts)["km"])

    def engine_hours(self, engine_s: float | None = None) -> float | None:
        a = self._anchors("hours")
        if not a:
            return None
        h = (self.engine_s if engine_s is None else engine_s) / 3600
        base = next((x for x in reversed(a) if x[2] <= h), a[0])
        return base[1] + (h - base[2])

    def readings(self) -> dict:
        odo, hours = self.odometer(), self.engine_hours()
        last = {k: (self._anchors(k) or [None])[-1] for k in KINDS}
        scale = self.distance_scale()
        return {
            "odometer_km": round(odo, 1) if odo is not None else None,
            "engine_hours": round(hours, 1) if hours is not None else None,
            "logged_km": round(self.km, 1),
            "logged_engine_h": round(self.engine_s / 3600, 1),
            "logged_fuel_raw_l": round(self.fuel_raw_l, 1),
            "distance_scale": round(scale, 4) if scale else None,
            "odo_set_ts": last["odo"][0] if last["odo"] else None,
            "hours_set_ts": last["hours"][0] if last["hours"] else None,
        }
