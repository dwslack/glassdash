"""Offline elevation: SRTM height tiles, for grade warnings and truck-aware routing.

Two copies of the same data, made by `just nav-elevation` on the Mac:

- data/elevation/N49/N49W122.hgt.gz: 1-arc-second (30 m) tiles from the free AWS Terrain
  Tiles set (SRTM and others; no account or key). Only the tile build uses these: Valhalla
  bakes road grades into tiles.tar so truck costing can slow a route for steep hills.
  About 16 MB a tile, so they stay on the Mac.
- data/nav/dem/N49W122.hgt.gz: the same tiles thinned to 3 arc seconds (90 m), about
  1.5 MB each. dashd reads these on the Pi for the grade ahead on a route and the live grade.
  (Valhalla only reads 30 m tiles, so the Pi does its own lookups.)

    python -m dashd.nav.elevation --bbox 48.2,-126,51.5,-114 data/elevation data/nav/dem

A tile is 1 x 1 degree, named for its south-west corner; ocean-only tiles don't exist.
"""
from __future__ import annotations

import argparse
import gzip
import math
import sys
import urllib.error
import urllib.request
from array import array
from collections import OrderedDict
from pathlib import Path

from ..geo import dist

SOURCE = "https://elevation-tiles-prod.s3.amazonaws.com/skadi/{ns}/{name}.hgt.gz"
VOID = -32768
CACHE_TILES = 12  # 3-arc-second tiles are 2.9 MB in memory, so ~35 MB at most
# Southern BC: Vancouver Island, the Lower Mainland, the Coquihalla, Okanagan, Kootenays, Rogers Pass.
DEFAULT_BBOX = (48.2, -126.0, 51.5, -114.0)


def tile_name(lat: int, lon: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


class Dem:
    """Bilinear height lookups over a folder of .hgt / .hgt.gz tiles (1201 or 3601 samples a side)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.files = {p.name.split(".")[0]: p for p in folder.rglob("*.hgt*")} if folder.is_dir() else {}
        self.cache: OrderedDict[str, tuple[array, int] | None] = OrderedDict()

    def __bool__(self) -> bool:
        return bool(self.files)

    def _tile(self, name: str) -> tuple[array, int] | None:
        if name in self.cache:
            self.cache.move_to_end(name)
            return self.cache[name]
        path = self.files.get(name)
        tile = None
        if path is not None:
            raw = path.read_bytes()
            if path.suffix == ".gz":
                raw = gzip.decompress(raw)
            n = math.isqrt(len(raw) // 2)
            if n * n * 2 == len(raw) and n in (1201, 3601):
                a = array("h")
                a.frombytes(raw)
                if sys.byteorder == "little":
                    a.byteswap()  # .hgt is big-endian
                tile = (a, n)
        self.cache[name] = tile
        if len(self.cache) > CACHE_TILES:
            self.cache.popitem(last=False)
        return tile

    def height(self, lat: float, lon: float) -> float | None:
        """Metres above sea level, or None where there's no tile or the data has a hole."""
        la, lo = math.floor(lat), math.floor(lon)
        t = self._tile(tile_name(la, lo))
        if t is None:
            return None
        a, n = t
        # Row 0 is the north edge; samples sit on the grid lines, so a tile's edges repeat its neighbours'.
        y = (la + 1 - lat) * (n - 1)
        x = (lon - lo) * (n - 1)
        r, c = min(int(y), n - 2), min(int(x), n - 2)
        fy, fx = y - r, x - c
        q = (a[r * n + c], a[r * n + c + 1], a[(r + 1) * n + c], a[(r + 1) * n + c + 1])
        w = ((1 - fy) * (1 - fx), (1 - fy) * fx, fy * (1 - fx), fy * fx)
        good = [(h, k) for h, k in zip(q, w) if h != VOID]
        if not good:
            return None
        tw = sum(k for _, k in good)
        if tw <= 1e-9:  # only voids near the point; take any good corner
            return float(good[0][0])
        return sum(h * k for h, k in good) / tw

    def profile(self, points: list[tuple[float, float]], step: float = 50.0) -> list[tuple[float, float | None]]:
        """Heights every `step` metres along a polyline: [(distance along, height or None)]."""
        out: list[tuple[float, float | None]] = []
        if not points:
            return out
        d0, nxt = 0.0, 0.0
        for a, b in zip(points, points[1:]):
            seg = dist(a, b)
            while nxt <= d0 + seg:
                f = (nxt - d0) / seg if seg > 0 else 0.0
                out.append((nxt, self.height(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)))
                nxt += step
            d0 += seg
        if not out or out[-1][0] < d0:
            out.append((d0, self.height(*points[-1])))
        return out


# ---- Making the tiles (Mac side) ----

def tiles_in(bbox: tuple[float, float, float, float]) -> list[tuple[int, int]]:
    s, w, n, e = bbox
    return [(la, lo) for la in range(math.floor(s), math.ceil(n)) for lo in range(math.floor(w), math.ceil(e))]


def fetch(bbox, full_dir: Path, log=print) -> list[Path]:
    """Download 1-arc-second tiles into full_dir/N49/N49W122.hgt.gz (Valhalla's layout). Skips ones on disk."""
    got = []
    tiles = tiles_in(bbox)
    for i, (la, lo) in enumerate(tiles, 1):
        name = tile_name(la, lo)
        dest = full_dir / name[:3] / f"{name}.hgt.gz"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with urllib.request.urlopen(SOURCE.format(ns=name[:3], name=name), timeout=120) as r:
                    data = r.read()
            except urllib.error.HTTPError as e:
                if e.code in (403, 404):  # all ocean: no tile
                    continue
                raise
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(dest)
            log(f"  {i}/{len(tiles)} {name} {len(data) / 1e6:.0f} MB")
        got.append(dest)
    return got


def thin(src: Path, dest: Path) -> None:
    """A 1-arc-second tile to 3 arc seconds (every third sample, which keeps the grid aligned)."""
    raw = gzip.decompress(src.read_bytes()) if src.suffix == ".gz" else src.read_bytes()
    n = math.isqrt(len(raw) // 2)
    a = array("h")
    a.frombytes(raw)  # byte order doesn't matter: samples are copied, not read
    if n == 1201:
        out = a
    elif n == 3601:
        out = array("h")
        for r in range(0, n, 3):
            out.extend(a[r * n:(r + 1) * n:3])
    else:
        raise ValueError(f"{src}: not an SRTM tile ({len(raw)} bytes)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(gzip.compress(out.tobytes(), 6))
    tmp.replace(dest)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("full_dir", type=Path, help="where the 30 m tiles go (for building routing tiles)")
    ap.add_argument("dem_dir", type=Path, help="where the 90 m tiles go (copied to the Pi)")
    ap.add_argument("--bbox", default=",".join(map(str, DEFAULT_BBOX)), help="south,west,north,east in degrees")
    args = ap.parse_args()
    bbox = tuple(float(x) for x in args.bbox.split(","))
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        ap.error("--bbox is south,west,north,east")
    print(f"Elevation tiles for {bbox} ({len(tiles_in(bbox))} squares; ~16 MB each to download)...", flush=True)
    for src in fetch(bbox, args.full_dir, log=lambda m: print(m, flush=True)):
        dest = args.dem_dir / src.name
        if not dest.exists() or dest.stat().st_mtime < src.stat().st_mtime:
            thin(src, dest)
    size = sum(p.stat().st_size for p in args.dem_dir.glob("*.hgt.gz")) / 1e6
    print(f"Done: {args.dem_dir} is {size:.0f} MB. Next: rebuild routing tiles (just nav-data) to bake in grades.")


if __name__ == "__main__":
    main()
