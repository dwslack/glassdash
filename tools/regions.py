#!/usr/bin/env python3
"""Named map regions for the offline map and navigation data.

    python3 tools/regions.py list                   # every region this knows
    python3 tools/regions.py geojson bc ab > r.json # outline for `pmtiles extract --region`
    python3 tools/regions.py pbf-urls bc ab         # OpenStreetMap downloads (Geofabrik), one per line
    python3 tools/regions.py check bc ab            # exit 1 naming any unknown region

The outlines are padded bounding boxes, so a map includes a strip of each neighbour; that keeps
border roads and towns whole. To add a region, add a line to REGIONS: a short id, a name, the
bounding box (west, south, east, north in degrees) and its path on download.geofabrik.de.
Plain Python, no packages needed.
"""
from __future__ import annotations

import json
import sys

GEOFABRIK = "https://download.geofabrik.de/"
PAD = 0.1  # degrees added round each box

# id: (name, (west, south, east, north), Geofabrik path without -latest.osm.pbf)
REGIONS: dict[str, tuple[str, tuple[float, float, float, float], str]] = {
    # Canada
    "bc": ("British Columbia", (-139.1, 48.2, -114.0, 60.0), "north-america/canada/british-columbia"),
    "ab": ("Alberta", (-120.0, 49.0, -110.0, 60.0), "north-america/canada/alberta"),
    "sk": ("Saskatchewan", (-110.0, 49.0, -101.3, 60.0), "north-america/canada/saskatchewan"),
    "mb": ("Manitoba", (-102.1, 48.9, -88.9, 60.0), "north-america/canada/manitoba"),
    "on": ("Ontario", (-95.2, 41.6, -74.3, 56.9), "north-america/canada/ontario"),
    "qc": ("Quebec", (-79.8, 45.0, -57.1, 62.6), "north-america/canada/quebec"),
    "nb": ("New Brunswick", (-69.1, 44.5, -63.7, 48.1), "north-america/canada/new-brunswick"),
    "ns": ("Nova Scotia", (-66.4, 43.4, -59.7, 47.1), "north-america/canada/nova-scotia"),
    "pe": ("Prince Edward Island", (-64.5, 45.9, -61.9, 47.1), "north-america/canada/prince-edward-island"),
    "nl": ("Newfoundland and Labrador", (-67.9, 46.6, -52.6, 60.4), "north-america/canada/newfoundland-and-labrador"),
    "yt": ("Yukon", (-141.0, 60.0, -123.8, 69.7), "north-america/canada/yukon"),
    "nt": ("Northwest Territories", (-136.5, 60.0, -101.9, 70.0), "north-america/canada/northwest-territories"),
    # US neighbours of western Canada
    "wa": ("Washington", (-124.8, 45.5, -116.9, 49.0), "north-america/us/washington"),
    "or": ("Oregon", (-124.6, 41.9, -116.4, 46.3), "north-america/us/oregon"),
    "id": ("Idaho", (-117.3, 41.9, -111.0, 49.0), "north-america/us/idaho"),
    "mt": ("Montana", (-116.1, 44.3, -104.0, 49.0), "north-america/us/montana"),
    "ak": ("Alaska (mainland)", (-170.0, 51.2, -129.9, 71.5), "north-america/us/alaska"),
}


def resolve(ids: list[str]) -> list[str]:
    """Lower-cased, de-duplicated ids in the order given; SystemExit naming any unknown one."""
    out: list[str] = []
    for raw in ids:
        for i in raw.replace(",", " ").split():
            i = i.lower()
            if i not in REGIONS:
                sys.exit(f"unknown region {i!r}; known: {', '.join(REGIONS)} (add more in tools/regions.py)")
            if i not in out:
                out.append(i)
    if not out:
        sys.exit("name at least one region, e.g. bc")
    return out


def geojson(ids: list[str]) -> dict:
    polys = []
    for i in ids:
        w, s, e, n = REGIONS[i][1]
        w, s, e, n = w - PAD, s - PAD, e + PAD, n + PAD
        polys.append([[[w, s], [e, s], [e, n], [w, n], [w, s]]])
    return {"type": "MultiPolygon", "coordinates": polys}


def pbf_url(i: str) -> str:
    return f"{GEOFABRIK}{REGIONS[i][2]}-latest.osm.pbf"


def main(argv: list[str]) -> None:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "list":
        for i, (name, bbox, _) in REGIONS.items():
            print(f"{i:4} {name:28} bbox {','.join(str(v) for v in bbox)}")
    elif cmd == "geojson":
        print(json.dumps(geojson(resolve(rest))))
    elif cmd == "pbf-urls":
        for i in resolve(rest):
            print(i, pbf_url(i))
    elif cmd == "check":
        print(" ".join(resolve(rest)))
    else:
        sys.exit(f"unknown command {cmd!r} (list, geojson, pbf-urls, check)")


if __name__ == "__main__":
    main(sys.argv[1:])
