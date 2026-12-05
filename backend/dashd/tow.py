"""Towing: trailer profiles, and the truck + trailer "rig" that routing plans around.

Trailers live in data/trailers.json, edited from Settings. The active one is the `trailer`
setting ("" = not towing). The rig is the truck's own size from its vehicle profile
(`dimensions:`) combined with the trailer's, and becomes Valhalla costing options:

- no trailer: `auto` costing with the truck's height and width, so a 2 m pickup isn't
  sent under a 1.9 m parkade or barrier (Valhalla's car default is 1.9 m).
- towing: `truck` costing with the combined length, height, width, weight and axles,
  which honours OSM maxheight / maxweight / maxlength / maxaxleload and slows the route
  for grades where the tiles carry elevation. A pickup and trailer isn't a commercial
  truck, so roads tagged hgv=no get a time penalty instead of being closed outright.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

# What the UI edits, with sane ranges. Weights are as loaded, in kg (people think in kg/lb, not tonnes).
FIELDS: dict[str, tuple[float, float]] = {
    "weight_kg": (100, 15000),     # loaded trailer weight (what the scale says, not the dry weight)
    "length_m": (1, 18),           # hitch coupler to back bumper
    "height_m": (0.5, 4.5),        # top of the highest thing: A/C, solar panels, a boat's tower
    "width_m": (1, 3.2),           # widest point, awnings and mirrors aside
    "axles": (1, 4),
    "max_speed_kmh": (60, 130),    # ST trailer tires are usually rated 65 mph (105 km/h)
}
DEFAULT_TRAILER = {"weight_kg": 3000, "length_m": 8.0, "height_m": 3.2, "width_m": 2.5, "axles": 2,
                   "max_speed_kmh": 105, "brake_gain": ""}
MAX_TRAILERS = 20

# When the vehicle profile has no dimensions: a full-size pickup.
TRUCK_FALLBACK = {"length_m": 6.0, "width_m": 2.1, "height_m": 2.0, "weight_t": 2.8, "axles": 2}
HGV_NO_PENALTY_S = 600  # hgv=no roads: avoid when there's a sensible way round, use if it saves >10 min


class TrailerError(ValueError):
    pass


def _clean(body: dict, base: dict) -> dict:
    out = dict(base)
    name = body.get("name", base.get("name", ""))
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 40:
        raise TrailerError("name: 1 to 40 characters")
    out["name"] = name.strip()
    for k, (lo, hi) in FIELDS.items():
        if k not in body:
            continue
        v = body[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise TrailerError(f"{k} must be a number from {lo:g} to {hi:g}")
        out[k] = int(round(v)) if k in ("axles", "weight_kg", "max_speed_kmh") else round(float(v), 2)
    if "brake_gain" in body:
        note = body["brake_gain"]
        if not isinstance(note, str) or len(note) > 80:
            raise TrailerError("brake_gain: text up to 80 characters")
        out["brake_gain"] = note.strip()
    return out


class Trailers:
    def __init__(self, path: Path | None):
        self.path = path
        self.items: list[dict] = []
        if path is not None and path.exists():
            try:
                raw = json.loads(path.read_text())
                self.items = [t for t in raw if isinstance(t, dict) and isinstance(t.get("id"), str)]
            except (OSError, ValueError):
                pass  # a corrupt file means no trailers rather than no dash

    def get(self, trailer_id: str) -> dict | None:
        return next((t for t in self.items if t["id"] == trailer_id), None)

    def add(self, body: dict) -> dict:
        if len(self.items) >= MAX_TRAILERS:
            raise TrailerError(f"at most {MAX_TRAILERS} trailers")
        base = {**DEFAULT_TRAILER, "name": ""}
        item = {"id": uuid.uuid4().hex[:8], **_clean(body, base)}
        self.items.append(item)
        self._save()
        return item

    def update(self, trailer_id: str, body: dict) -> dict:
        t = self.get(trailer_id)
        if t is None:
            raise KeyError(trailer_id)
        t.update(_clean(body, t))
        self._save()
        return t

    def remove(self, trailer_id: str) -> bool:
        n = len(self.items)
        self.items = [t for t in self.items if t["id"] != trailer_id]
        if len(self.items) != n:
            self._save()
            return True
        return False

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1))
        tmp.replace(self.path)


def rig(truck_dims: dict | None, trailer: dict | None) -> dict:
    """The truck, plus the trailer if there is one: what has to fit under bridges and over scales."""
    t = {**TRUCK_FALLBACK, **(truck_dims or {})}
    out = {
        "towing": trailer is not None,
        "trailer": trailer["name"] if trailer else "",
        "length_m": t["length_m"], "width_m": t["width_m"], "height_m": t["height_m"],
        "weight_t": t["weight_t"], "axles": int(t["axles"]), "max_speed_kmh": None,
        "warnings": [],
    }
    if trailer:
        out["length_m"] = round(t["length_m"] + trailer["length_m"], 2)
        out["width_m"] = max(t["width_m"], trailer["width_m"])
        out["height_m"] = max(t["height_m"], trailer["height_m"])
        out["weight_t"] = round(t["weight_t"] + trailer["weight_kg"] / 1000, 2)
        out["axles"] = int(t["axles"]) + int(trailer["axles"])
        out["max_speed_kmh"] = trailer.get("max_speed_kmh")
        tow_max = t.get("tow_max_t")
        if tow_max and trailer["weight_kg"] / 1000 > tow_max:
            out["warnings"].append(f"Trailer {trailer['weight_kg'] / 1000:.1f} t is over the truck's "
                                   f"{tow_max:.1f} t towing limit")
    return out


def costing(r: dict) -> tuple[str, dict]:
    """Valhalla costing name and options for a rig."""
    if not r["towing"]:
        return "auto", {"height": r["height_m"], "width": r["width_m"]}
    opts = {
        "height": r["height_m"], "width": r["width_m"], "length": r["length_m"], "weight": r["weight_t"],
        "axle_count": r["axles"],
        # Heaviest axle: assume the truck's rear axle or a trailer axle carries ~1.4x an even share.
        "axle_load": round(min(9.0, max(1.0, r["weight_t"] / r["axles"] * 1.4)), 2),
        "hgv_no_access_penalty": HGV_NO_PENALTY_S,
    }
    if r.get("max_speed_kmh"):
        opts["top_speed"] = int(r["max_speed_kmh"])
    return "truck", opts


def describe(r: dict) -> str:
    """One line for the screen: 'Towing Lance 1985: 15.4 m long, 3.3 m high, 7.6 t'."""
    size = f"{r['length_m']:.1f} m long, {r['height_m']:.1f} m high, {r['weight_t']:.1f} t"
    return f"Towing {r['trailer']}: {size}" if r["towing"] else f"Truck only: {r['height_m']:.1f} m high"

