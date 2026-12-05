"""Maintenance tracker: service items with distance, engine-hour and time intervals.

Each item is due at whichever comes first. The odometer and engine hours come from the Meter
(logged distance and run time, tied to readings typed in from the cluster). Logging a service
resets that item. The starting intervals are for a gas GM heavy-duty truck that tows, taken
from the severe-service side of GM's schedule; they're starting points, so check the owner's
manual and edit them. GM's Oil Life Monitor on the cluster still decides the oil change.
"""
from __future__ import annotations

import sqlite3
import time

from .meter import Meter

DAY = 86400.0
MONTH = 30.44 * DAY
SOON_FRACTION = 0.10      # due soon in the last 10 % of an interval...
SOON_KM, SOON_H, SOON_DAYS = 500.0, 10.0, 30.0  # ...or at least this close

# name, every km, every engine hours, every months, note
DEFAULT_ITEMS = [
    ("Engine oil and filter", 8000, 250, 12, "Or when the Oil Life Monitor says so, whichever is first. Reset the OLM after."),
    ("Tire rotation", 12000, None, None, ""),
    ("Engine air filter", 48000, None, 36, "Sooner on gravel roads."),
    ("Cabin air filter", 36000, None, 24, ""),
    ("Transmission fluid and filter", 80000, None, None, "Severe service (towing). Normal service is much longer."),
    ("Rear differential fluid", 80000, None, None, "Severe service (towing)."),
    ("Front differential fluid", 80000, None, None, "4WD only."),
    ("Transfer case fluid", 80000, None, None, "4WD only. Severe service."),
    ("Coolant (Dex-Cool)", 240000, None, 60, ""),
    ("Spark plugs", 160000, None, None, ""),
    ("Brake fluid", None, None, 36, ""),
]
FIELDS = ("name", "every_km", "every_h", "every_months", "note")

SCHEMA = """
create table if not exists maint_items (
  id integer primary key,
  name text not null,
  every_km real, every_h real, every_months real,
  note text not null default '',
  last_ts real, last_odo real, last_hours real,
  sort integer not null default 0
);
create table if not exists maint_log (
  id integer primary key,
  item_id integer not null,
  ts real not null,
  odometer real, engine_hours real,
  cost real,
  note text not null default ''
);
"""


def _num(v, name: str, lo: float, hi: float) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{name} must be a number")
    if not lo <= v <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return float(v)


class Maintenance:
    def __init__(self, db: sqlite3.Connection, meter: Meter):
        self.db = db
        self.meter = meter
        db.executescript(SCHEMA)
        if db.execute("select count(*) from maint_items").fetchone()[0] == 0 and \
                db.execute("select count(*) from maint_log").fetchone()[0] == 0:
            for i, (name, km, h, months, note) in enumerate(DEFAULT_ITEMS):
                db.execute("insert into maint_items (name, every_km, every_h, every_months, note, sort) values (?, ?, ?, ?, ?, ?)",
                           (name, km, h, months, note, i))
        db.commit()

    # ---- items ----

    def _clean(self, body: dict, partial: bool) -> dict:
        out = {}
        if "name" in body or not partial:
            name = str(body.get("name", "")).strip()[:60]
            if not name:
                raise ValueError("name is required")
            out["name"] = name
        for k, hi in (("every_km", 1_000_000), ("every_h", 20_000), ("every_months", 240)):
            if k in body or not partial:
                out[k] = _num(body.get(k), k, 1, hi)
        if "note" in body:
            out["note"] = str(body["note"]).strip()[:200]
        if not partial and not any(out.get(k) for k in ("every_km", "every_h", "every_months")):
            raise ValueError("give at least one interval: km, engine hours or months")
        return out

    def add_item(self, body: dict) -> dict:
        v = self._clean(body, partial=False)
        sort = self.db.execute("select coalesce(max(sort), 0) + 1 from maint_items").fetchone()[0]
        cur = self.db.execute("insert into maint_items (name, every_km, every_h, every_months, note, sort) values (?, ?, ?, ?, ?, ?)",
                              (v["name"], v["every_km"], v["every_h"], v["every_months"], v.get("note", ""), sort))
        self.db.commit()
        return self.item(cur.lastrowid)

    def update_item(self, item_id: int, body: dict) -> dict | None:
        v = self._clean(body, partial=True)
        if self.item(item_id) is None:
            return None
        if v:
            self.db.execute(f"update maint_items set {', '.join(f'{k}=?' for k in v)} where id=?", (*v.values(), item_id))
            self.db.commit()
        it = self.item(item_id)
        if not any(it[k] for k in ("every_km", "every_h", "every_months")):
            raise ValueError("give at least one interval: km, engine hours or months")
        return it

    def delete_item(self, item_id: int) -> bool:
        cur = self.db.execute("delete from maint_items where id=?", (item_id,))
        self.db.execute("delete from maint_log where item_id=?", (item_id,))
        self.db.commit()
        return cur.rowcount > 0

    # ---- services ----

    def log_service(self, item_id: int, ts: float | None = None, odometer: float | None = None,
                    engine_hours: float | None = None, cost: float | None = None, note: str = "") -> dict:
        if self.item(item_id) is None:
            raise KeyError(item_id)
        now = time.time()
        ts = now if ts is None else ts
        if ts > now + 300:
            raise ValueError("date can't be in the future")
        odometer = _num(odometer, "odometer", 0, 2_000_000)
        engine_hours = _num(engine_hours, "engine hours", 0, 200_000)
        cost = _num(cost, "cost", 0, 100_000)
        recent = now - ts < 12 * 3600
        # A reading typed in for a service done today also sets the dash's odometer / hours.
        if recent and odometer is not None:
            self.meter.set_reading("odo", odometer, ts, source="service")
        if recent and engine_hours is not None:
            self.meter.set_reading("hours", engine_hours, ts, source="service")
        if odometer is None:
            odometer = self.meter.odometer_at(ts)
        if engine_hours is None and recent:
            engine_hours = self.meter.engine_hours()
        cur = self.db.execute("insert into maint_log (item_id, ts, odometer, engine_hours, cost, note) values (?, ?, ?, ?, ?, ?)",
                              (item_id, ts, odometer, engine_hours, cost, note.strip()[:200]))
        self._refresh_last(item_id)
        self.db.commit()
        return {"id": cur.lastrowid, "item": self.item(item_id)}

    def delete_service(self, log_id: int) -> bool:
        r = self.db.execute("select item_id from maint_log where id=?", (log_id,)).fetchone()
        if r is None:
            return False
        self.db.execute("delete from maint_log where id=?", (log_id,))
        self._refresh_last(r[0])
        self.db.commit()
        return True

    def _refresh_last(self, item_id: int) -> None:
        r = self.db.execute("select ts, odometer, engine_hours from maint_log where item_id=? order by ts desc limit 1",
                            (item_id,)).fetchone()
        self.db.execute("update maint_items set last_ts=?, last_odo=?, last_hours=? where id=?",
                        (r[0] if r else None, r[1] if r else None, r[2] if r else None, item_id))

    def history(self, limit: int = 200) -> list[dict]:
        rows = self.db.execute(
            "select l.id, l.item_id, i.name, l.ts, l.odometer, l.engine_hours, l.cost, l.note from maint_log l"
            " join maint_items i on i.id = l.item_id order by l.ts desc limit ?", (limit,))
        return [dict(zip(("id", "item_id", "name", "ts", "odometer", "engine_hours", "cost", "note"), r)) for r in rows]

    # ---- status ----

    def item(self, item_id: int, odo: float | None = None, hours: float | None = None, now: float | None = None) -> dict | None:
        r = self.db.execute("select id, name, every_km, every_h, every_months, note, last_ts, last_odo, last_hours"
                            " from maint_items where id=?", (item_id,)).fetchone()
        return self._status(r, odo, hours, now) if r else None

    def items(self, now: float | None = None) -> list[dict]:
        odo, hours = self.meter.odometer(), self.meter.engine_hours()
        rows = self.db.execute("select id, name, every_km, every_h, every_months, note, last_ts, last_odo, last_hours"
                               " from maint_items order by sort, id").fetchall()
        return [self._status(r, odo, hours, now) for r in rows]

    def _status(self, r, odo: float | None, hours: float | None, now: float | None) -> dict:
        now = now if now is not None else time.time()
        it = dict(zip(("id", "name", "every_km", "every_h", "every_months", "note", "last_ts", "last_odo", "last_hours"), r))
        if odo is None:
            odo = self.meter.odometer()
        if hours is None:
            hours = self.meter.engine_hours()
        left: dict[str, float] = {}
        fraction: list[float] = []  # share of the interval left, per measure
        soon = False
        if it["every_km"] and it["last_odo"] is not None and odo is not None:
            km = it["last_odo"] + it["every_km"] - odo
            left["km"] = round(km)
            fraction.append(km / it["every_km"])
            soon |= km <= max(SOON_KM, SOON_FRACTION * it["every_km"])
        if it["every_h"] and it["last_hours"] is not None and hours is not None:
            h = it["last_hours"] + it["every_h"] - hours
            left["hours"] = round(h, 1)
            fraction.append(h / it["every_h"])
            soon |= h <= max(SOON_H, SOON_FRACTION * it["every_h"])
        if it["every_months"] and it["last_ts"] is not None:
            days = (it["last_ts"] + it["every_months"] * MONTH - now) / DAY
            left["days"] = round(days)
            fraction.append(days * DAY / (it["every_months"] * MONTH))
            soon |= days <= max(SOON_DAYS, SOON_FRACTION * it["every_months"] * 30.44)
        if it["last_ts"] is None:
            status = "unknown"   # never logged: the dash can't know when it was last done
        elif not left:
            status = "unknown"   # e.g. only a km interval and no odometer yet
        elif min(fraction) < 0:
            status = "overdue"
        elif soon:
            status = "soon"
        else:
            status = "ok"
        it.update(status=status, left=left, life=round(max(0.0, min(fraction)), 3) if fraction else None)
        return it

    def summary(self) -> dict:
        items = self.items()
        rank = {"overdue": 0, "soon": 1, "unknown": 2, "ok": 3}
        due = sorted((i for i in items if i["status"] in ("overdue", "soon")),
                     key=lambda i: (rank[i["status"]], i["life"] if i["life"] is not None else 1))
        return {"overdue": sum(i["status"] == "overdue" for i in items), "soon": sum(i["status"] == "soon" for i in items),
                "unknown": sum(i["status"] == "unknown" for i in items),
                "due": [{"id": i["id"], "name": i["name"], "status": i["status"], "left": i["left"]} for i in due]}
