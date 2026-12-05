"""Fill-ups, maintenance and the trip logbook: one object that owns them, and their HTTP API.

All of it lives in the trip database (trips.db, or trips-sim.db for the simulator), so
simulated fill-ups and services never mix with the real truck's.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, HTTPException, Response

from .bus import SignalBus
from .export import Geocoder, Logbook, parse_day, to_csv, to_pdf, tz_or_local
from .fillups import FillupLog
from .maintenance import Maintenance
from .meter import Meter
from .settings import Settings


class Upkeep:
    def __init__(self, sig: SignalBus, db: sqlite3.Connection, settings: Settings, apply_cal: bool = True,
                 places_db: Path | None = None, favorites=None):
        db.row_factory = sqlite3.Row
        self.sig = sig
        self.meter = Meter(sig, db)
        self.fillups = FillupLog(db, self.meter, settings, apply=apply_cal)
        self.maint = Maintenance(db, self.meter)
        self.logbook = Logbook(db, self.meter, Geocoder(places_db, favorites))

    def summary(self) -> dict:
        fills = self.fillups.list()
        return {"readings": self.meter.readings(), "maintenance": self.maint.summary(),
                "fuel": {**self.fillups.calibration(), "last_fill_ts": fills[0]["ts"] if fills else None}}


def _opt_float(body: dict, key: str) -> float | None:
    v = body.get(key)
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise HTTPException(422, f"{key} must be a number")
    return float(v)


def _ts(body: dict) -> float | None:
    """Optional 'ts' (unix seconds) for back-dated entries."""
    return _opt_float(body, "ts")


def router(get: Callable[[], Upkeep | None], vehicle_name: Callable[[], str]) -> APIRouter:
    r = APIRouter()

    def need() -> Upkeep:
        u = get()
        if u is None:
            raise HTTPException(503, "trip log not enabled")
        return u

    @r.get("/api/upkeep")
    def summary():
        return need().summary()

    # ---- odometer / engine hours ----

    @r.post("/api/readings")
    def set_readings(body: dict):
        u = need()
        try:
            for kind, key in (("odo", "odometer_km"), ("hours", "engine_hours")):
                v = _opt_float(body, key)
                if v is not None:
                    u.meter.set_reading(kind, v, _ts(body), source="manual")
        except ValueError as e:
            raise HTTPException(422, str(e))
        return u.meter.readings()

    # ---- fill-ups ----

    @r.get("/api/fillups")
    def fillups():
        u = need()
        return {"fillups": u.fillups.list(), "calibration": u.fillups.calibration(), "readings": u.meter.readings()}

    @r.post("/api/fillups")
    def add_fillup(body: dict):
        u = need()
        litres = _opt_float(body, "litres")
        if litres is None:
            raise HTTPException(422, "litres is required")
        full = body.get("full", True)
        if not isinstance(full, bool):
            raise HTTPException(422, "full must be true or false")
        try:
            f = u.fillups.add(litres, full=full, price_per_l=_opt_float(body, "price_per_l"),
                              odometer=_opt_float(body, "odometer"), ts=_ts(body), note=str(body.get("note", "")),
                              gps=u.sig.gps if body.get("ts") is None else None)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"fillup": f, "calibration": u.fillups.calibration()}

    @r.delete("/api/fillups/{fill_id}")
    def delete_fillup(fill_id: int):
        if not need().fillups.delete(fill_id):
            raise HTTPException(404, "no such fill-up")
        return {"ok": True}

    @r.put("/api/fuel-cal")
    def fuel_cal(body: dict):
        u = need()
        if not isinstance(body.get("auto"), bool):
            raise HTTPException(422, "auto must be true or false")
        u.fillups.set_auto(body["auto"])
        return u.fillups.calibration()

    # ---- maintenance ----

    @r.get("/api/maintenance")
    def maintenance():
        u = need()
        return {"items": u.maint.items(), "history": u.maint.history(), "readings": u.meter.readings()}

    @r.post("/api/maintenance/items")
    def add_item(body: dict):
        try:
            return need().maint.add_item(body)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @r.put("/api/maintenance/items/{item_id}")
    def update_item(item_id: int, body: dict):
        try:
            it = need().maint.update_item(item_id, body)
        except ValueError as e:
            raise HTTPException(422, str(e))
        if it is None:
            raise HTTPException(404, "no such item")
        return it

    @r.delete("/api/maintenance/items/{item_id}")
    def delete_item(item_id: int):
        if not need().maint.delete_item(item_id):
            raise HTTPException(404, "no such item")
        return {"ok": True}

    @r.post("/api/maintenance/items/{item_id}/done")
    def log_service(item_id: int, body: dict):
        try:
            return need().maint.log_service(item_id, ts=_ts(body), odometer=_opt_float(body, "odometer"),
                                            engine_hours=_opt_float(body, "engine_hours"), cost=_opt_float(body, "cost"),
                                            note=str(body.get("note", "")))
        except KeyError:
            raise HTTPException(404, "no such item")
        except ValueError as e:
            raise HTTPException(422, str(e))

    @r.delete("/api/maintenance/log/{log_id}")
    def delete_service(log_id: int):
        if not need().maint.delete_service(log_id):
            raise HTTPException(404, "no such service entry")
        return {"ok": True}

    # ---- trip tags and logbook export ----

    @r.get("/api/trips/{trip_id}/tag")
    def get_tag(trip_id: int):
        return {**need().logbook.tag(trip_id), "purposes": need().logbook.purposes()}

    @r.put("/api/trips/{trip_id}/tag")
    def put_tag(trip_id: int, body: dict):
        try:
            return need().logbook.set_tag(trip_id, body)
        except KeyError:
            raise HTTPException(404, "no such trip")
        except ValueError as e:
            raise HTTPException(422, str(e))

    @r.get("/api/logbook")
    def logbook(start: str | None = None, end: str | None = None, tz: str | None = None, business: bool = False,
                format: str = "json"):
        u = need()
        zone = tz_or_local(tz)
        today = datetime.now(zone).date()
        try:
            d0 = parse_day(start, date(today.year, 1, 1))
            d1 = parse_day(end, today)
        except ValueError:
            raise HTTPException(422, "dates must be YYYY-MM-DD")
        if d1 < d0 or (d1 - d0).days > 800:
            raise HTTPException(422, "end must be after start, and at most about two years later")
        rep = u.logbook.report(d0, d1, zone, business_only=business)
        name = f"logbook-{d0.isoformat()}-to-{d1.isoformat()}{'-business' if business else ''}"
        if format == "csv":
            return Response(to_csv(rep, zone), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
        if format == "pdf":
            return Response(to_pdf(rep, zone, vehicle_name()), media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="{name}.pdf"'})
        if format != "json":
            raise HTTPException(422, "format must be json, csv or pdf")
        return rep

    return r
