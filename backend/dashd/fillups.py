"""Fill-up log and automatic fuel calibration.

Fuel used is estimated from MAF at a stoichiometric mix, which reads low when the engine
runs rich (load, towing, cold starts). Pumped litres are the truth, so:

  calibration = litres pumped between two full fills / raw litres the dash logged in between

Partial fills in between add to the pumped litres. The factor in use is the average over the
last AVG_TANKS good full-to-full tanks (weighted by litres), and it's written to Settings
(fuel_cal) after each full fill unless auto is turned off. Tanks are skipped when too little
fuel was logged, when the factor is implausible, or when the odometer shows the dash missed
a good part of the driving (Pi off, ECM not answering).
"""
from __future__ import annotations

import sqlite3
import time

from .meter import Meter
from .settings import LIMITS, Settings

AVG_TANKS = 3
MIN_RAW_L = 15.0          # less than this logged between fills is too little to calibrate from
MIN_KM = 50.0
MISSED_RATIO = 0.85       # logged km under 85 % of the cluster's km: the dash missed some driving
CAL_LO, CAL_HI = LIMITS["fuel_cal"]

SCHEMA = """
create table if not exists fillups (
  id integer primary key,
  ts real not null,
  litres real not null,
  price_per_l real,
  full integer not null default 1,
  odometer real,
  meter_km real not null,
  meter_fuel_raw_l real not null,
  cal_used real not null,
  lat real, lon real,
  note text not null default ''
);
create table if not exists upkeep_meta (key text primary key, value text not null);
"""


class FillupLog:
    def __init__(self, db: sqlite3.Connection, meter: Meter, settings: Settings, apply: bool = True):
        """apply=False (the simulator) works the factor out but never writes it to Settings,
        which the sim shares with the real truck."""
        self.db = db
        self.meter = meter
        self.settings = settings
        self.apply = apply
        db.executescript(SCHEMA)
        db.commit()

    # ---- auto on/off ----

    @property
    def auto(self) -> bool:
        r = self.db.execute("select value from upkeep_meta where key='fuel_cal_auto'").fetchone()
        return r is None or r[0] == "1"

    def set_auto(self, on: bool) -> None:
        self.db.execute("insert or replace into upkeep_meta values ('fuel_cal_auto', ?)", ("1" if on else "0",))
        self.db.commit()
        if on:
            self._apply()

    # ---- log ----

    def add(self, litres: float, full: bool = True, price_per_l: float | None = None, odometer: float | None = None,
            ts: float | None = None, note: str = "", gps: dict | None = None) -> dict:
        if not 0.5 <= litres <= 500:
            raise ValueError("litres must be between 0.5 and 500")
        if price_per_l is not None and not 0 <= price_per_l <= 20:
            raise ValueError("price per litre must be between 0 and 20")
        now = time.time()
        ts = now if ts is None else ts
        if ts > now + 300 or ts < now - 400 * 86400:
            raise ValueError("date must be within the last year and not in the future")
        if odometer is not None:
            prev = self.meter.odometer_at(ts)
            if prev is not None and odometer < prev - 1000:
                raise ValueError(f"odometer {odometer:.0f} is well below the last known {prev:.0f}; check the number")
            self.meter.set_reading("odo", odometer, ts, source="fill-up")
        m = self.meter.at(ts)
        cur = self.db.execute(
            "insert into fillups (ts, litres, price_per_l, full, odometer, meter_km, meter_fuel_raw_l, cal_used, lat, lon, note)"
            " values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, litres, price_per_l, int(full), odometer, m["km"], m["fuel_raw_l"], self.settings["fuel_cal"],
             gps.get("lat") if gps else None, gps.get("lon") if gps else None, note.strip()[:200]))
        self.db.commit()
        self._apply()
        return self.get(cur.lastrowid)

    def get(self, fill_id: int) -> dict | None:
        return next((f for f in self.list() if f["id"] == fill_id), None)

    def delete(self, fill_id: int) -> bool:
        cur = self.db.execute("delete from fillups where id=?", (fill_id,))
        self.db.commit()
        if cur.rowcount:
            self._apply()
        return cur.rowcount > 0

    def _rows(self) -> list[sqlite3.Row]:
        return self.db.execute("select * from fillups order by ts").fetchall()

    def list(self) -> list[dict]:
        """Every fill, newest first, each full fill with the tank it closes (if there was a full fill before it)."""
        out, prev_full, pumped, partials = [], None, 0.0, 0
        for r in self._rows():
            f = {k: r[k] for k in ("id", "ts", "litres", "price_per_l", "odometer", "lat", "lon", "note")}
            f["full"] = bool(r["full"])
            f["cost"] = round(r["litres"] * r["price_per_l"], 2) if r["price_per_l"] is not None else None
            f["tank"] = None
            if prev_full is not None:
                pumped += r["litres"]
                if r["full"]:
                    f["tank"] = self._tank(prev_full, r, pumped, partials)
                else:
                    partials += 1
            if r["full"]:
                prev_full, pumped, partials = r, 0.0, 0
            out.append(f)
        return out[::-1]

    def _tank(self, a: sqlite3.Row, b: sqlite3.Row, pumped: float, partials: int) -> dict:
        raw = b["meter_fuel_raw_l"] - a["meter_fuel_raw_l"]
        km = b["meter_km"] - a["meter_km"]
        scale = self.meter.distance_scale() or 1.0
        odo_km = b["odometer"] - a["odometer"] if a["odometer"] is not None and b["odometer"] is not None else None
        dist = odo_km if odo_km is not None and odo_km > 0 else km * scale
        factor = pumped / raw if raw > 0 else None
        why = ""
        if raw < MIN_RAW_L:
            why = f"only {raw:.0f} L logged by the dash (needs {MIN_RAW_L:.0f})"
        elif odo_km is not None and odo_km > 0 and km * scale < MISSED_RATIO * odo_km:
            why = f"dash logged {km * scale:.0f} of {odo_km:.0f} km: it missed some driving"
        elif factor is not None and not CAL_LO <= factor <= CAL_HI:
            why = f"factor {factor:.2f} is implausible; check the litres"
        return {
            "pumped_l": round(pumped, 1),
            "logged_l": round(raw * b["cal_used"], 1),  # what the dash showed, with the calibration it had then
            "raw_l": round(raw, 1),
            "km": round(dist, 1),
            "l_per_100km": round(pumped / dist * 100, 1) if dist >= MIN_KM else None,
            "factor": round(factor, 3) if factor else None,
            "partials": partials,
            "used": not why,
            "skipped": why,
        }

    # ---- calibration ----

    def calibration(self) -> dict:
        tanks = [f["tank"] for f in self.list() if f["tank"]]  # newest first
        good = [t for t in tanks if t["used"]][:AVG_TANKS]
        factor = None
        if good:
            factor = round(sum(t["pumped_l"] for t in good) / sum(t["raw_l"] for t in good), 3)
            factor = min(CAL_HI, max(CAL_LO, factor))
        return {"auto": self.auto, "applies": self.apply, "factor": factor, "tanks_used": len(good),
                "tanks": len(tanks), "current": self.settings["fuel_cal"]}

    def _apply(self) -> None:
        if not (self.apply and self.auto):
            return
        f = self.calibration()["factor"]
        if f is not None and abs(f - self.settings["fuel_cal"]) >= 0.001:
            self.settings.update({"fuel_cal": f})
