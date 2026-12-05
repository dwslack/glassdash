"""Offline place search: towns, businesses, streets and addresses from OpenStreetMap.

A SQLite full-text index (data/nav/places.db) built from the same OSM extract as
the routing tiles. Search is word-prefix matching ("tim hor chil" finds Tim
Hortons in Chilliwack), ranked by text match, kind of place and distance from the truck.
"""
from __future__ import annotations

import math
import re
import sqlite3
from pathlib import Path

from ..geo import dist

SCHEMA = """
create virtual table if not exists places using fts5(
  name, city, kind unindexed, lat unindexed, lon unindexed,
  tokenize = "unicode61 remove_diacritics 2", prefix = '2 3'
);
"""
# Lower is better: how much a kind of result is pushed up the list.
KIND_BONUS = {"city": 4.0, "town": 3.5, "village": 3.0, "suburb": 2.0, "hamlet": 1.5, "neighbourhood": 1.0,
              "locality": 0.8, "street": 0.8, "address": 0.6}
POI_BONUS = 1.2
SETTLEMENTS = ("city", "town", "village", "suburb", "hamlet", "neighbourhood", "locality")
# "best buy in vancouver": look for the place within this far of the town (OSM shops often have no city tag).
TOWN_RADIUS_M = 20000
# Abbreviations people type that aren't prefixes of the full word in OSM.
ABBREV = {"rd": "road", "hwy": "highway", "blvd": "boulevard", "ct": "court", "hts": "heights",
          "mt": "mount", "pkwy": "parkway", "fwy": "freeway", "ln": "lane", "sq": "square", "tce": "terrace"}


def _match_expr(q: str) -> str | None:
    words = re.findall(r"\w+", q.lower())
    if not words:
        return None
    terms = []
    for w in words:
        w = ABBREV.get(w, w)
        terms.append(f'"{w}"*')
    return " AND ".join(terms)


class Places:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self._towns: list | None = None

    def add(self, rows) -> None:
        """rows of (name, city, kind, lat, lon)."""
        self.db.executemany("insert into places (name, city, kind, lat, lon) values (?, ?, ?, ?, ?)", rows)

    def commit(self) -> None:
        self.db.commit()

    def count(self) -> int:
        return self.db.execute("select count(*) from places").fetchone()[0]

    def search(self, q: str, near: tuple[float, float] | None = None, limit: int = 10) -> list[dict]:
        """Best matches for q. "X in Town" (or near/around Town) looks for X around that town. If q starts
        with a house number OSM doesn't have (common in BC outside the cities), the street itself is
        offered first, flagged with a note."""
        in_town = self._search_in_town(q, near, limit)
        if in_town:
            return in_town
        results = self._search(q, near, limit)
        m = re.match(r"\s*(\d+[a-z]?)\s+(.+)", q.lower())
        if not m:
            return results
        number, rest = m.groups()
        if any(r["kind"] == "address" and r["name"].lower().startswith(number + " ") for r in results):
            return results
        streets = [r for r in self._search(rest, near, 30) if r["kind"] == "street"][:3]
        for r in streets:
            r["note"] = f"No house numbers mapped on this street, so this goes to the street, not number {number}."
        return (streets + [r for r in results if r not in streets])[:limit]

    def nearest_town(self, lat: float, lon: float, within_m: float = 25000) -> str:
        """Name of the closest town or city to a point ("" if none), for places OSM gives no town."""
        if self._towns is None:  # one pass over the index (about a second on a Pi), then kept in memory
            self._towns = self.db.execute(
                "select name, lat, lon from places where kind in ('city', 'town', 'village', 'suburb', 'hamlet')").fetchall()
        near = [(dist((lat, lon), (t[1], t[2])), t[0]) for t in self._towns
                if abs(t[1] - lat) < 0.5 and abs(t[2] - lon) < 0.8]
        best = min(near, default=None)
        return best[1] if best and best[0] <= within_m else ""

    def _search_in_town(self, q: str, near: tuple[float, float] | None, limit: int) -> list[dict]:
        """ "best buy in vancouver": find the town, then X around it, nearest to the town first.
        Distances stay measured from the truck. [] if q isn't that shape or the town isn't known."""
        m = re.fullmatch(r"\s*(.+?)\s+(?:in|near|around|by)\s+(.+?)\s*", q, re.I)
        if not m:
            return []
        what, where = m.groups()
        town = next((r for r in self._search(where, near, 10) if r["kind"] in SETTLEMENTS), None)
        if town is None:
            return []
        centre = (town["lat"], town["lon"])
        dlat = TOWN_RADIUS_M / 111_000
        dlon = dlat / max(0.2, math.cos(math.radians(centre[0])))
        box = (centre[0] - dlat, centre[0] + dlat, centre[1] - dlon, centre[1] + dlon)
        found = [r for r in self._search(what, centre, limit * 3, box)
                 if r["kind"] not in SETTLEMENTS and dist(centre, (r["lat"], r["lon"])) <= TOWN_RADIUS_M]
        for r in found:
            d = dist(near, (r["lat"], r["lon"])) if near else None
            r["distance_m"] = round(d) if d is not None else None
            r["city"] = r["city"] or town["name"]
        return found[:limit]

    def _search(self, q: str, near: tuple[float, float] | None, limit: int,
                box: tuple[float, float, float, float] | None = None) -> list[dict]:
        expr = _match_expr(q)
        if expr is None:
            return []
        where, args = "places match ?", [expr]
        if box is not None:  # lat_min, lat_max, lon_min, lon_max: keeps chains with hundreds of stores in range
            where += " and lat between ? and ? and lon between ? and ?"
            args += list(box)
        try:
            rows = self.db.execute(
                f"select name, city, kind, lat, lon, bm25(places, 4.0, 1.0) from places where {where}"
                " order by bm25(places, 4.0, 1.0) limit 400", args).fetchall()
        except sqlite3.OperationalError:
            return []
        ql = q.strip().lower()
        scored, seen = [], set()
        for name, city, kind, lat, lon, bm in rows:
            # Same name, town and kind is one place (a street split into many ways). Without a town,
            # only nearby copies are: two stores of a chain in untagged towns are different places.
            key = (name.lower(), city.lower(), kind, None if city else (round(lat * 20), round(lon * 20)))
            if key in seen:  # e.g. the same street split into many ways
                continue
            seen.add(key)
            score = bm - KIND_BONUS.get(kind, POI_BONUS)
            if name.lower() == ql:
                score -= 3.0
            elif name.lower().startswith(ql):
                score -= 2.0
            d = dist(near, (lat, lon)) if near else None
            if d is not None:
                score += 1.5 * math.log10(1 + d / 1000)
            scored.append((score, {"name": name, "city": city, "kind": kind, "lat": lat, "lon": lon,
                                   "distance_m": round(d) if d is not None else None}))
        scored.sort(key=lambda x: x[0])
        return [r for _, r in scored[:limit]]
