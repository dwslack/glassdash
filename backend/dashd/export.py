"""Trip logbook: business/personal tags, place names for each drive, and CSV / PDF export.

Laid out for a Canadian (CRA) vehicle logbook: for each trip the date, where from and to,
the purpose and the kilometres, plus odometer readings at the start and end of the period and
the business share of the total. Odometer figures come from the Meter, so they're only as good
as the last reading typed in from the cluster; the PDF says when there wasn't one.

Place names come from offline reverse geocoding: a saved place (Home, Shop) if the truck
stopped within SAVED_M of one, else the nearest business or address, street, or town in the
offline place index (data/nav/places.db). The driver can overwrite any of them per trip.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .geo import dist
from .meter import Meter
from .pdf import Pdf, fit

log = logging.getLogger("dashd.export")
SAVED_M = 250.0
POI_M, STREET_M, TOWN_NEAR_M, TOWN_M = 150.0, 250.0, 3000.0, 25000.0
TOWN_KINDS = ("city", "town", "village", "suburb", "hamlet", "neighbourhood", "locality")
END_LOOKUP_S = 30.0       # the meter's engine-off mark lands just after a trip's last running tick

SCHEMA = """
create table if not exists trip_tags (
  trip_id integer primary key,
  business integer not null default 0,
  purpose text not null default '',
  start_label text, end_label text
);
"""


# ---- reverse geocoding ----

class Geocoder:
    """Nearest named place to a point. Builds a small R-tree index next to places.db on first use."""

    def __init__(self, places_db: Path | None, favorites=None):
        self.places_db = places_db
        self.favorites = favorites
        self._db: sqlite3.Connection | None = None
        self._tried = False

    def _index(self) -> sqlite3.Connection | None:
        if self._db is not None or self._tried:
            return self._db
        self._tried = True
        src = self.places_db
        if src is None or not src.exists():
            return None
        path = src.with_name("places-geo.db")
        try:
            fresh = path.exists() and path.stat().st_mtime >= src.stat().st_mtime
            db = sqlite3.connect(str(path), check_same_thread=False)
            if not fresh:
                t0 = time.time()
                db.executescript("""
                  drop table if exists geo; drop table if exists geo_info;
                  create virtual table geo using rtree(id, lat0, lat1, lon0, lon1);
                  create table geo_info (id integer primary key, name text, city text, kind text, lat real, lon real);
                """)
                db.execute("attach database ? as src", (str(src),))
                db.execute("insert into geo_info select rowid, name, city, kind, lat, lon from src.places")
                db.execute("insert into geo select id, lat, lat, lon, lon from geo_info")
                db.commit()
                db.execute("detach database src")
                log.info("built place index for trip names in %.1f s", time.time() - t0)
            self._db = db
        except sqlite3.Error as e:
            log.warning("no reverse geocoding: %s", e)
            self._db = None
        return self._db

    def _near(self, db, lat: float, lon: float, radius_m: float, kinds: tuple[str, ...] | None, exclude: tuple[str, ...] = ()):
        dlat = radius_m / 111_000
        dlon = dlat / max(0.2, abs(math.cos(math.radians(lat))))
        rows = db.execute(
            "select i.name, i.city, i.kind, i.lat, i.lon from geo g join geo_info i on i.id = g.id"
            " where g.lat0 >= ? and g.lat1 <= ? and g.lon0 >= ? and g.lon1 <= ?",
            (lat - dlat, lat + dlat, lon - dlon, lon + dlon)).fetchall()
        best = None
        for name, city, kind, la, lo in rows:
            if not name or (kinds and kind not in kinds) or kind in exclude:
                continue
            d = dist((lat, lon), (la, lo))
            if d <= radius_m and (best is None or d < best[0]):
                best = (d, name, city)
        return best

    def name(self, lat: float, lon: float) -> str:
        if self.favorites is not None:
            fav = min(((dist((lat, lon), (f["lat"], f["lon"])), f["name"]) for f in self.favorites.items), default=None)
            if fav and fav[0] <= SAVED_M:
                return fav[1]
        db = self._index()
        if db is not None:
            for radius, kinds, exclude in ((POI_M, None, (*TOWN_KINDS, "street")), (STREET_M, ("street",), ())):
                hit = self._near(db, lat, lon, radius, kinds, exclude)
                if hit:
                    return f"{hit[1]}, {hit[2]}" if hit[2] and hit[2] != hit[1] else hit[1]
            hit = self._near(db, lat, lon, TOWN_M, TOWN_KINDS)
            if hit:
                return hit[1] if hit[0] <= TOWN_NEAR_M else f"near {hit[1]}"
        return f"{lat:.4f}, {lon:.4f}"


# ---- logbook ----

def tz_or_local(name: str | None):
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo


class Logbook:
    def __init__(self, db: sqlite3.Connection, meter: Meter, geocoder: Geocoder | None = None):
        self.db = db
        self.meter = meter
        self.geo = geocoder or Geocoder(None)
        db.executescript(SCHEMA)
        db.commit()

    def tag(self, trip_id: int) -> dict:
        r = self.db.execute("select business, purpose, start_label, end_label from trip_tags where trip_id=?", (trip_id,)).fetchone()
        if r is None:
            return {"business": False, "purpose": "", "start_label": None, "end_label": None}
        return {"business": bool(r[0]), "purpose": r[1], "start_label": r[2], "end_label": r[3]}

    def set_tag(self, trip_id: int, body: dict) -> dict:
        if self.db.execute("select 1 from trips where id=?", (trip_id,)).fetchone() is None:
            raise KeyError(trip_id)
        t = self.tag(trip_id)
        if "business" in body:
            if not isinstance(body["business"], bool):
                raise ValueError("business must be true or false")
            t["business"] = body["business"]
        for k in ("purpose", "start_label", "end_label"):
            if k in body:
                v = body[k]
                if v is not None and not isinstance(v, str):
                    raise ValueError(f"{k} must be text")
                t[k] = v.strip()[:120] if v and v.strip() else (None if k != "purpose" else "")
        self.db.execute("insert or replace into trip_tags values (?, ?, ?, ?, ?)",
                        (trip_id, int(t["business"]), t["purpose"], t["start_label"], t["end_label"]))
        self.db.commit()
        return self.tag(trip_id)

    def purposes(self, limit: int = 30) -> list[str]:
        """Recent purposes, for one-tap reuse."""
        rows = self.db.execute("select purpose, max(trip_id) m from trip_tags where purpose != '' group by purpose"
                               " order by m desc limit ?", (limit,))
        return [r[0] for r in rows]

    def _labels(self, trip_id: int, track: list) -> tuple[str, str]:
        """Start and end names: the driver's own if set, else reverse geocoded (and remembered)."""
        t = self.tag(trip_id)
        start, end = t["start_label"], t["end_label"]
        if (start and end) or not track:
            return start or "", end or ""
        start = start or self.geo.name(*track[0])
        end = end or self.geo.name(*track[-1])
        self.db.execute("insert or replace into trip_tags values (?, ?, ?, ?, ?)",
                        (trip_id, int(t["business"]), t["purpose"], start, end))
        self.db.commit()
        return start, end

    def _first_mark(self) -> float | None:
        r = self.db.execute("select min(ts) from meter_marks").fetchone()
        return r[0] if r else None

    def rows(self, start_ts: float, end_ts: float, business_only: bool = False) -> list[dict]:
        first = self._first_mark()
        scale = self.meter.distance_scale() or 1.0
        out = []
        for r in self.db.execute("select id, start_ts, end_ts, last_ts, distance_km, track from trips"
                                 " where start_ts >= ? and start_ts < ? order by start_ts", (start_ts, end_ts)).fetchall():
            trip_id, t0, t1 = r[0], r[1], r[2] or r[3]
            tag = self.tag(trip_id)
            if business_only and not tag["business"]:
                continue
            frm, to = self._labels(trip_id, json.loads(r[5] or "[]"))
            odo0 = odo1 = None
            if first is not None and first <= t0 + 1:  # the meter was running for this trip
                odo0 = self.meter.odometer_at(t0)
                nxt = self.db.execute("select min(start_ts) from trips where start_ts > ?", (t0,)).fetchone()[0]
                odo1 = self.meter.odometer_at(min(t1 + END_LOOKUP_S, (nxt or 1e18) - 0.01))
            km = odo1 - odo0 if odo0 is not None and odo1 is not None and odo1 >= odo0 else r[4] * scale
            if r[4] < 0.1:
                continue  # engine ran but the truck didn't go anywhere: not a trip for the logbook
            out.append({"id": trip_id, "start_ts": t0, "end_ts": t1, "from": frm, "to": to, "purpose": tag["purpose"],
                        "business": tag["business"], "odo_start": round(odo0) if odo0 is not None else None,
                        "odo_end": round(odo1) if odo1 is not None else None, "km": round(km, 1)})
        return out

    def report(self, start: date, end: date, tz=None, business_only: bool = False) -> dict:
        """Logbook for start..end inclusive, local dates in tz."""
        tz = tz or tz_or_local(None)
        t0 = datetime.combine(start, datetime.min.time(), tz).timestamp()
        t1 = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz).timestamp()
        all_rows = self.rows(t0, t1)
        rows = [r for r in all_rows if r["business"]] if business_only else all_rows
        odo0, odo1 = self.meter.odometer_at(t0), self.meter.odometer_at(min(t1, time.time()))
        first = self._first_mark()
        odo0_from = None
        if first is None or first > t0:
            # The meter started during the period: give its first figure, and say when that was.
            odo0 = self.meter.odometer_at(first) if first is not None and first < t1 else None
            odo0_from = first if odo0 is not None else None
        total = sum(r["km"] for r in all_rows)
        biz = sum(r["km"] for r in all_rows if r["business"])
        return {"start": start.isoformat(), "end": end.isoformat(), "tz": str(tz), "rows": rows,
                "odo_start": round(odo0) if odo0 is not None else None, "odo_start_ts": odo0_from, "odo_end": round(odo1) if odo1 is not None else None,
                "total_km": round(total, 1), "business_km": round(biz, 1), "personal_km": round(total - biz, 1),
                "business_pct": round(biz / total * 100, 1) if total > 0 else None,
                "trips": len(all_rows), "business_trips": sum(r["business"] for r in all_rows)}


def _local(ts: float, tz, fmt: str) -> str:
    return datetime.fromtimestamp(ts, tz).strftime(fmt)


def to_csv(rep: dict, tz) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Start", "End", "From", "To", "Purpose", "Type", "Odometer start (km)", "Odometer end (km)", "Distance (km)"])
    for r in rep["rows"]:
        w.writerow([_local(r["start_ts"], tz, "%Y-%m-%d"), _local(r["start_ts"], tz, "%H:%M"), _local(r["end_ts"], tz, "%H:%M"),
                    r["from"], r["to"], r["purpose"], "Business" if r["business"] else "Personal",
                    r["odo_start"] if r["odo_start"] is not None else "", r["odo_end"] if r["odo_end"] is not None else "",
                    f"{r['km']:.1f}"])
    w.writerow([])
    w.writerow(["Period", f"{rep['start']} to {rep['end']}"])
    w.writerow(["Odometer at start of period (km)", rep["odo_start"] if rep["odo_start"] is not None else "not recorded"]
               + ([f"first logged on {_local(rep['odo_start_ts'], tz, '%Y-%m-%d')}"] if rep.get("odo_start_ts") else []))
    w.writerow(["Odometer at end of period (km)", rep["odo_end"] if rep["odo_end"] is not None else "not recorded"])
    w.writerow(["Total logged (km)", f"{rep['total_km']:.1f}"])
    w.writerow(["Business (km)", f"{rep['business_km']:.1f}"])
    w.writerow(["Personal (km)", f"{rep['personal_km']:.1f}"])
    w.writerow(["Business share (%)", rep["business_pct"] if rep["business_pct"] is not None else ""])
    return buf.getvalue()


# Column: title, width (pt), alignment
_COLS = [("Date", 62, "left"), ("Start", 34, "left"), ("End", 34, "left"), ("From", 125, "left"), ("To", 125, "left"),
         ("Purpose", 140, "left"), ("Type", 52, "left"), ("Odo start", 52, "right"), ("Odo end", 52, "right"), ("km", 40, "right")]


def to_pdf(rep: dict, tz, vehicle: str = "", generated: datetime | None = None) -> bytes:
    pdf = Pdf()
    m, size, row_h = 36.0, 8.5, 15.0
    generated = generated or datetime.now(tz)
    title = "Vehicle logbook" + (" (business trips)" if rep["rows"] and all(r["business"] for r in rep["rows"]) and
                                 len(rep["rows"]) < rep["trips"] else "")

    def header(first: bool) -> float:
        y = m + 14
        pdf.text(m, y, title, 16, bold=True)
        pdf.text(pdf.w - m, y, f"{rep['start']} to {rep['end']}", 11, align="right")
        y += 16
        if first:
            pdf.text(m, y, vehicle or "Vehicle", 10)
            y += 22
            odo0 = f"{rep['odo_start']:,} km" if rep["odo_start"] is not None else "not recorded"
            if rep.get("odo_start_ts"):
                odo0 += f" ({_local(rep['odo_start_ts'], tz, '%b %d')})"
            odo1 = f"{rep['odo_end']:,} km" if rep["odo_end"] is not None else "not recorded"
            pct = f"{rep['business_pct']:.1f} %" if rep["business_pct"] is not None else "--"
            facts = [("Odometer at start" if not rep.get("odo_start_ts") else "Odometer, first logged", odo0), ("Odometer at end", odo1), ("Total km driven", f"{rep['total_km']:,.1f}"),
                     ("Business km", f"{rep['business_km']:,.1f}"), ("Personal km", f"{rep['personal_km']:,.1f}"),
                     ("Business share", pct)]
            x = m
            for label, val in facts:
                pdf.text(x, y, label, 7.5, gray=0.35)
                pdf.text(x, y + 13, val, 11, bold=True)
                x += 120
            y += 30
        y += 6
        pdf.rect(m, y - 11, pdf.w - 2 * m, row_h, 0.92)
        x = m + 3
        for name, w, align in _COLS:
            pdf.text(x + (w - 6 if align == "right" else 0), y, name, size, bold=True, align=align)
            x += w
        return y + row_h

    y = header(True)
    bottom = pdf.h - m - 24
    for r in rep["rows"]:
        if y > bottom:
            pdf.page()
            y = header(False)
        cells = [_local(r["start_ts"], tz, "%Y-%m-%d"), _local(r["start_ts"], tz, "%H:%M"), _local(r["end_ts"], tz, "%H:%M"),
                 r["from"], r["to"], r["purpose"] or ("" if not r["business"] else "(purpose not entered)"),
                 "Business" if r["business"] else "Personal",
                 f"{r['odo_start']:,}" if r["odo_start"] is not None else "", f"{r['odo_end']:,}" if r["odo_end"] is not None else "",
                 f"{r['km']:.1f}"]
        x = m + 3
        for (name, w, align), c in zip(_COLS, cells):
            c = fit(c, w - 6, size)
            pdf.text(x + (w - 6 if align == "right" else 0), y, c, size, align=align,
                     gray=0.5 if name == "Purpose" and c.startswith("(") else 0.0)
            x += w
        pdf.line(m, y + 4, pdf.w - m, y + 4, 0.3, 0.8)
        y += row_h
    if not rep["rows"]:
        pdf.text(m + 3, y, "No trips in this period.", size, gray=0.4)
        y += row_h
    if y > bottom:
        pdf.page()
        y = header(False)
    y += 4
    pdf.text(m + 3, y, f"{len(rep['rows'])} trips", size, bold=True)
    pdf.text(pdf.w - m - 3, y, f"{sum(r['km'] for r in rep['rows']):,.1f} km", size, bold=True, align="right")
    notes = "Logged by the truck's dash computer from vehicle speed, checked against odometer readings from the cluster."
    n = len(pdf.pages)
    for i in range(n):
        pdf.text(m, pdf.h - m + 10, fit(notes, pdf.w - 2 * m - 170, 7), 7, gray=0.45, page=i)
        pdf.text(pdf.w - m, pdf.h - m + 10, f"Page {i + 1} of {n} · generated {generated:%Y-%m-%d %H:%M}", 7,
                 align="right", gray=0.45, page=i)
    return pdf.bytes()


def parse_day(s: str | None, default: date) -> date:
    if not s:
        return default
    return date.fromisoformat(s)
