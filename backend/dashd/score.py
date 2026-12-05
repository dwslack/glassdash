"""Driving score: harsh braking and acceleration, and idling, per drive.

Acceleration comes from the OBD vehicle speed (about 8 readings a second, 1 km/h steps),
taken over a one-second window so a single noisy reading can't count as an event.
An event starts when the rate passes the threshold and ends when it falls back under
half of it, so one long hard stop counts once.

The score is shown after a drive ends, never during it. It follows the drives that
TripRecorder logs (sig.trip["current"]) and stores its numbers in the same SQLite file,
in its own table keyed by trip id.

Thresholds are starting points for a heavy pickup; tune them once there's real data.
For scale, 1 g is about 35 km/h per second.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field

from .bus import SignalBus

HARSH_BRAKE_KMHS = 12.0   # about 0.34 g: a panic-ish stop, well past ordinary braking (3-5 km/h/s)
HARSH_ACCEL_KMHS = 9.0    # about 0.25 g: close to full throttle in a loaded 3500HD
WINDOW_S = 1.0
MIN_SPEED_KMH = 5.0       # ignore creeping around at walking pace
LONG_IDLE_S = 300.0       # one idle this long counts as a long idle
CHECKPOINT_S = 15.0
TICK_S = 0.1

SCHEMA = """
create table if not exists trip_score (
  trip_id integer primary key,
  harsh_brakes integer not null default 0,
  harsh_accels integer not null default 0,
  long_idles integer not null default 0,
  events text not null default '[]',
  done integer not null default 0
);
"""


def score(harsh_brakes: int, harsh_accels: int, long_idles: int, idle_s: float, run_s: float,
          distance_km: float) -> dict:
    """0-100 and what took points off. Events are scaled per 50 km, so a long drive isn't
    punished for being long; a short one still loses the full amount for one hard stop."""
    per = max(1.0, distance_km / 50)
    idle_pct = 100 * idle_s / run_s if run_s > 0 else 0.0
    parts = {
        "braking": round(8 * harsh_brakes / per, 1),
        "acceleration": round(5 * harsh_accels / per, 1),
        # Some idling is normal (lights, warm-up); past 15% of the drive, points start to go.
        "idling": round(min(20.0, max(0.0, idle_pct - 15) * 0.6) + min(15, 3 * long_idles), 1),
    }
    return {"score": max(0, round(100 - sum(parts.values()))), "lost": parts, "idle_pct": round(idle_pct)}


@dataclass
class DriveEvents:
    trip_id: int
    harsh_brakes: int = 0
    harsh_accels: int = 0
    long_idles: int = 0
    events: list = field(default_factory=list)  # [{ts, kind, kmhs, speed, lat, lon}]


class ScoreLog:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.executescript(SCHEMA)
        self.db.commit()

    def save(self, d: DriveEvents, done: bool = False) -> None:
        self.db.execute(
            "insert into trip_score (trip_id, harsh_brakes, harsh_accels, long_idles, events, done) values (?,?,?,?,?,?) "
            "on conflict(trip_id) do update set harsh_brakes=excluded.harsh_brakes, harsh_accels=excluded.harsh_accels, "
            "long_idles=excluded.long_idles, events=excluded.events, done=excluded.done",
            (d.trip_id, d.harsh_brakes, d.harsh_accels, d.long_idles, json.dumps(d.events), int(done)))
        self.db.commit()

    def for_trips(self, trips: list[dict], with_events: bool = False) -> list[dict]:
        """Add "score" to each finished trip dict (None while a drive is still going or wasn't scored)."""
        if not trips:
            return trips
        ids = [t["id"] for t in trips]
        rows = {r["trip_id"]: r for r in self.db.execute(
            f"select * from trip_score where trip_id in ({','.join('?' * len(ids))})", ids)}
        for t in trips:
            r = rows.get(t["id"])
            if r is None or t.get("end_ts") is None:
                t["score"] = None
                continue
            s = score(r["harsh_brakes"], r["harsh_accels"], r["long_idles"], t["idle_s"],
                      t["moving_s"] + t["idle_s"], t["distance_km"])
            t["score"] = {**s, "harsh_brakes": r["harsh_brakes"], "harsh_accels": r["harsh_accels"],
                          "long_idles": r["long_idles"]}
            if with_events:
                t["score"]["events"] = json.loads(r["events"])
        return trips

    def summary(self, trips: list[dict], since_ts: float, until_ts: float = float("inf")) -> dict:
        """Distance-weighted score and totals over the finished, scored drives that started in [since, until)."""
        done = [t for t in trips if t.get("score") and since_ts <= t["start_ts"] < until_ts]
        km = sum(t["distance_km"] for t in done)
        weight = lambda t: max(t["distance_km"], 0.5)
        avg = sum(t["score"]["score"] * weight(t) for t in done) / sum(weight(t) for t in done) if done else None
        return {
            "drives": len(done),
            "distance_km": round(km, 1),
            "score": round(avg) if avg is not None else None,
            "harsh_brakes": sum(t["score"]["harsh_brakes"] for t in done),
            "harsh_accels": sum(t["score"]["harsh_accels"] for t in done),
            "idle_s": round(sum(t["idle_s"] for t in done)),
            "long_idles": sum(t["score"]["long_idles"] for t in done),
        }


class ScoreRecorder:
    """Follows the current drive and counts events. Feeds nothing to the live dash."""

    def __init__(self, sig: SignalBus, log: ScoreLog):
        self.sig = sig
        self.log = log
        self.drive: DriveEvents | None = None
        self.speeds: deque[tuple[float, float]] = deque()
        self.in_event: str | None = None
        self.idle_since: float | None = None
        self.idle_counted = False
        self._last_speed_ts = 0.0
        self._last_save = 0.0

    def _rate(self) -> float | None:
        """km/h per second over the last WINDOW_S of speed readings."""
        if len(self.speeds) < 2:
            return None
        t1, v1 = self.speeds[-1]
        for t0, v0 in self.speeds:
            if t1 - t0 <= WINDOW_S + 0.05:
                return (v1 - v0) / (t1 - t0) if t1 - t0 >= 0.6 * WINDOW_S else None
        return None

    def _event(self, kind: str, rate: float, speed: float, now: float) -> None:
        d = self.drive
        if kind == "brake":
            d.harsh_brakes += 1
        else:
            d.harsh_accels += 1
        gps = self.sig.gps or {}
        d.events.append({"ts": round(now, 1), "kind": kind, "kmhs": round(rate, 1), "speed": round(speed),
                         "lat": gps.get("lat"), "lon": gps.get("lon")})

    def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        cur = (self.sig.trip or {}).get("current")
        trip_id = cur["id"] if cur else None
        if self.drive is not None and self.drive.trip_id != trip_id:
            self.log.save(self.drive, done=True)
            self.drive = None
        if trip_id is None:
            return
        if self.drive is None:
            self.drive = DriveEvents(trip_id)
            self.speeds.clear()
            self.in_event, self.idle_since, self.idle_counted = None, None, False

        r = self.sig.signals.get("speed")
        if r is not None and not self.sig.is_stale(r, now) and r.ts != self._last_speed_ts:
            self._last_speed_ts = r.ts
            self.speeds.append((r.ts, r.value))
            while self.speeds and self.speeds[0][0] < r.ts - WINDOW_S - 0.5:
                self.speeds.popleft()
            rate = self._rate()
            fast = max(v for _, v in self.speeds) >= MIN_SPEED_KMH
            if rate is not None:
                if self.in_event is None and fast:
                    if rate <= -HARSH_BRAKE_KMHS:
                        self.in_event = "brake"
                        self._event("brake", rate, r.value, now)
                    elif rate >= HARSH_ACCEL_KMHS:
                        self.in_event = "accel"
                        self._event("accel", rate, r.value, now)
                elif self.in_event == "brake":
                    if rate > -HARSH_BRAKE_KMHS / 2:
                        self.in_event = None
                    else:
                        ev = self.drive.events[-1]
                        ev["kmhs"] = min(ev["kmhs"], round(rate, 1))  # keep the peak
                elif self.in_event == "accel":
                    if rate < HARSH_ACCEL_KMHS / 2:
                        self.in_event = None
                    else:
                        ev = self.drive.events[-1]
                        ev["kmhs"] = max(ev["kmhs"], round(rate, 1))

            # Idling: engine running (we're in a drive), not moving.
            if r.value < 2 and (self.sig.trip or {}).get("running"):
                self.idle_since = self.idle_since or now
                if not self.idle_counted and now - self.idle_since >= LONG_IDLE_S:
                    self.drive.long_idles += 1
                    self.idle_counted = True
            else:
                self.idle_since, self.idle_counted = None, False

        if now - self._last_save >= CHECKPOINT_S:
            self._last_save = now
            self.log.save(self.drive)

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                self.tick()
                await asyncio.sleep(TICK_S)
        finally:
            if self.drive is not None:
                self.log.save(self.drive)
