"""Towing: trailer profiles, the rig routing plans for, elevation, hills ahead and grade warnings."""
import asyncio
import gzip
import os
import shutil
import subprocess
import sys
from array import array
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dashd import tow
from dashd.bus import SignalBus
from dashd.geo import offset
from dashd.nav.elevation import Dem, thin, tile_name
from dashd.nav.grades import GradeMeter, Profile, find_hills, smooth
from dashd.nav.guidance import Navigator
from dashd.nav.service import NavService
from dashd.server import create_app
from dashd.settings import Settings
from dashd.vehicles import load_profile

from test_nav import DEST, FakeRouter, fix_at, route

TRUCK = load_profile("gm/silverado-3500hd-2011-6.0").dimensions
CAMPER = {"name": "Camper", "weight_kg": 3400, "length_m": 9.1, "height_m": 3.4, "width_m": 2.55, "axles": 2}


# ---- Trailers and the rig ----

def test_truck_dimensions_in_profile():
    assert TRUCK["height_m"] == pytest.approx(2.0) and TRUCK["axles"] == 2 and TRUCK["tow_max_t"] > 5
    assert load_profile("gm/silverado-1500-2011-5.3").dimensions == {}  # optional: falls back to a generic pickup


def test_trailer_store(tmp_path):
    t = tow.Trailers(tmp_path / "trailers.json")
    camper = t.add(CAMPER)
    assert camper["max_speed_kmh"] == 105 and len(camper["id"]) == 8
    with pytest.raises(tow.TrailerError):
        t.add({**CAMPER, "height_m": 9})
    with pytest.raises(tow.TrailerError):
        t.add({**CAMPER, "name": " "})
    with pytest.raises(tow.TrailerError):
        t.add({**CAMPER, "axles": True})
    t.update(camper["id"], {"weight_kg": 3600, "brake_gain": "6.5 loaded"})
    again = tow.Trailers(tmp_path / "trailers.json")  # saved to disk
    assert again.get(camper["id"])["weight_kg"] == 3600 and again.get(camper["id"])["brake_gain"] == "6.5 loaded"
    assert again.remove(camper["id"]) and not again.remove(camper["id"])
    (tmp_path / "bad.json").write_text("{not json")
    assert tow.Trailers(tmp_path / "bad.json").items == []


def test_rig_and_costing():
    alone = tow.rig(TRUCK, None)
    name, opts = tow.costing(alone)
    assert name == "auto" and opts == {"height": 2.0, "width": 2.44}

    trailer = {**tow.DEFAULT_TRAILER, **CAMPER}
    r = tow.rig(TRUCK, trailer)
    assert r["towing"] and r["length_m"] == pytest.approx(6.58 + 9.1) and r["height_m"] == 3.4
    assert r["weight_t"] == pytest.approx(3.3 + 3.4) and r["axles"] == 4 and not r["warnings"]
    name, opts = tow.costing(r)
    assert name == "truck" and opts["height"] == 3.4 and opts["length"] == pytest.approx(15.68)
    assert opts["top_speed"] == 105 and opts["hgv_no_access_penalty"] < 43200  # pickup + trailer isn't an HGV
    assert 1 <= opts["axle_load"] <= 9
    assert "Towing Camper" in tow.describe(r) and "15.7 m long" in tow.describe(r)

    heavy = tow.rig(TRUCK, {**trailer, "weight_kg": 7000})
    assert heavy["warnings"] and "towing limit" in heavy["warnings"][0]
    assert tow.rig(None, None)["height_m"] == 2.0  # no dimensions in the profile


def test_trailer_api(tmp_path):
    sig = SignalBus()
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(sig, settings=settings, profile=load_profile("gm/silverado-3500hd-2011-6.0"),
                                   trailers=tow.Trailers(tmp_path / "trailers.json")))
    st = client.get("/api/tow").json()
    assert st["trailers"] == [] and st["active"] == "" and not st["rig"]["towing"] and st["truck"]["height_m"] == 2.0
    r = client.post("/api/trailers", json=CAMPER)
    assert r.status_code == 200
    tid = r.json()["trailer"]["id"]
    assert client.post("/api/trailers", json={"name": "x", "height_m": 0}).status_code == 422
    assert client.put("/api/settings", json={"trailer": "nope1234"}).status_code == 422
    assert client.put("/api/settings", json={"trailer": tid}).status_code == 200
    st = client.get("/api/tow").json()
    assert st["active"] == tid and st["rig"]["towing"] and st["describe"].startswith("Towing Camper")
    assert client.put(f"/api/trailers/{tid}", json={"height_m": 3.6}).json()["rig"]["height_m"] == 3.6
    assert client.put("/api/trailers/zzz", json={}).status_code == 404
    st = client.delete(f"/api/trailers/{tid}").json()  # deleting the active trailer stops towing
    assert st["active"] == "" and settings["trailer"] == ""
    assert client.put("/api/settings", json={"trailer": ""}).status_code == 200


# ---- Elevation ----

def fake_tile(folder: Path, lat: int, lon: int, n: int, height) -> Path:
    """An SRTM tile whose height is height(lat, lon) at each sample."""
    a = array("h", [0]) * (n * n)
    for r in range(n):
        la = lat + 1 - r / (n - 1)
        for c in range(n):
            a[r * n + c] = int(round(height(la, lon + c / (n - 1))))
    if sys.byteorder == "little":
        a.byteswap()
    name = tile_name(lat, lon)
    path = folder / name[:3] / f"{name}.hgt.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(a.tobytes(), 1))
    return path


def ramp(la, lo):
    return 1000 * (la - 49) + 100 * (lo + 122)  # 1000 m per degree north (~0.9 %), 100 m per degree east


def test_dem_lookup_and_thin(tmp_path):
    src = fake_tile(tmp_path / "full", 49, -122, 1201, ramp)
    dem = Dem(tmp_path / "full")
    assert dem
    assert dem.height(49.5, -121.5) == pytest.approx(ramp(49.5, -121.5), abs=1)
    assert dem.height(49.0001, -121.9999) == pytest.approx(ramp(49.0001, -121.9999), abs=1)
    assert dem.height(50.5, -121.5) is None  # no tile
    thin(src, tmp_path / "dem" / src.name)  # a 1201 tile copies as-is
    assert Dem(tmp_path / "dem").height(49.25, -121.75) == pytest.approx(ramp(49.25, -121.75), abs=1)
    prof = dem.profile([(49.1, -121.5), (49.2, -121.5)], step=100)
    assert len(prof) == pytest.approx(113, abs=2) and prof[-1][1] == pytest.approx(250, abs=1)
    assert not Dem(tmp_path / "missing")


def test_thin_3601(tmp_path):
    src = fake_tile(tmp_path / "full", 49, -122, 3601, lambda la, lo: (la - 49) * 3600 + (lo + 122) * 7)
    thin(src, tmp_path / "dem" / src.name)
    d = Dem(tmp_path / "dem")
    assert d._tile("N49W122")[1] == 1201
    assert d.height(49.5, -121.5) == pytest.approx(1800 + 3.5, abs=1)


# ---- Hills ----

def pass_profile(step=50.0):
    """Flat 2 km, climb 6 km at 7 %, flat 1 km at the top, 5 km down at 8 %, flat 2 km. With noise and a spike."""
    h, out = 100.0, []
    for i in range(int(16000 / step)):
        d = i * step
        if 2000 <= d < 8000:
            h += 0.07 * step
        elif 9000 <= d < 14000:
            h -= 0.08 * step
        noise = ((i * 7919) % 11 - 5) * 0.6  # +-3 m
        out.append((d, h + noise + (60 if i == 250 else 0)))  # a bridge-over-a-gully spike
    return out


def test_find_hills():
    p = Profile(pass_profile(), warn_pct=6)
    kinds = [h.kind for h in p.hills]
    assert kinds == ["climb", "descent"], p.hills
    climb, down = p.hills
    assert climb.start_m == pytest.approx(2000, abs=300) and climb.length_m == pytest.approx(6000, abs=500)
    assert climb.avg_pct == pytest.approx(7, abs=0.6) and climb.change_m == pytest.approx(420, abs=40)
    assert down.avg_pct == pytest.approx(-8, abs=0.6) and down.max_pct <= down.avg_pct
    assert p.grade_at(5000) == pytest.approx(7, abs=1.5) and abs(p.grade_at(500)) < 1.5
    assert Profile(pass_profile(), warn_pct=9).hills == []  # neither is that steep
    assert p.next_hill(0).kind == "climb" and p.next_hill(8500).kind == "descent" and p.next_hill(15000) is None
    assert p.next_hill(0, ahead=1000) is None
    d = p.as_dict(max_points=100)
    assert len(d["points"]) <= 110 and d["hills"][1]["kind"] == "descent" and d["hills"][1]["length_m"] > 4000


def test_short_ramp_is_not_a_hill():
    prof = [(i * 50.0, 100 + (i - 20) * 5 if 20 <= i < 30 else (100 if i < 20 else 150)) for i in range(80)]
    assert find_hills(smooth([h for _, h in prof]), 6) == []  # 10 % for 500 m: an on-ramp, not a pass
    assert smooth([None, None]) is None and smooth([None, 5, None, 7]) is not None


def test_grade_meter(tmp_path):
    fake_tile(tmp_path, 49, -122, 1201, lambda la, lo: 20000 * (la - 49))  # very steep north-south: ~18 %
    m = GradeMeter(Dem(tmp_path))
    p, t = (49.1, -121.5), 0.0
    grades = []
    for _ in range(30):
        grades.append(m.update(*p, now=t))
        p, t = offset(p, 25, 0), t + 1  # 25 m north each second
    assert grades[0] is None and grades[-1] == pytest.approx(18, abs=1)
    assert m.update(*offset(p, 0.5, 0), now=t + 1) == m.grade  # barely moving: unchanged


# ---- Guidance: hills on the route, spoken warnings while towing ----

def test_navigator_hill_warning():
    r = route()
    n = int(r.length / 50) + 1
    hill_at = 4000
    heights = [(i * 50.0, 500 - max(0, min(i * 50 - hill_at, 2500)) * 0.08) for i in range(n)]  # 8 % down from 4 km
    r.profile = Profile(heights, warn_pct=6)
    r.rig = tow.rig(TRUCK, {**tow.DEFAULT_TRAILER, **CAMPER})
    assert [h.kind for h in r.profile.hills] == ["descent"]
    nav = Navigator(r)
    nav.hill_voice = True
    said, d, now = [], 0.0, 0.0
    while d < hill_at + 500:
        nav.update(fix_at(r, d), now)
        st = nav.state(now)
        if st["speak"]["text"] and (not said or said[-1][0] != st["speak"]["id"]):
            said.append((st["speak"]["id"], st["speak"]["text"], d))
        d, now = d + 25, now + 1
    warn = [(t, at) for _, t, at in said if "descent" in t]
    assert len(warn) == 1 and "8 percent down" in warn[0][0]
    assert hill_at - 2100 <= warn[0][1] <= hill_at
    st = nav.state(now)
    assert st["towing"] and st["grade"]["hill"]["kind"] == "descent" and st["grade"]["now"] < -5

    quiet = Navigator(r)  # not towing: shown, not spoken
    spoken = set()
    for d in range(0, hill_at, 25):
        quiet.update(fix_at(r, d), 0)
        spoken.add(quiet.speak_text)
    assert not any("descent" in t for t in spoken)
    assert quiet.state(0)["grade"]["hill"]["in_m"] < 100


def test_service_plans_for_the_rig(tmp_path):
    fake_tile(tmp_path / "dem", 52, 5, 1201, lambda la, lo: 3000 * (la - 52))
    sig = SignalBus()
    router = FakeRouter()
    trailer = {**tow.DEFAULT_TRAILER, **CAMPER}
    towing = {"on": False}
    nav = NavService(sig, None, router=router, dem=Dem(tmp_path / "dem"),
                     rig=lambda: tow.rig(TRUCK, trailer if towing["on"] else None))
    client = TestClient(create_app(sig, nav=nav))
    st = client.get("/api/nav/status").json()
    assert st["grades"] is True and st["rig"].startswith("Truck only")
    sig.set_gps(fix_at(route(), 0, speed=30))
    assert client.post("/api/nav", json=DEST).status_code == 200
    assert router.costing[0] == "auto"
    body = client.get("/api/nav/route").json()
    assert body["profile"]["points"] and body["rig"].startswith("Truck only")

    towing["on"] = True
    assert client.post("/api/nav", json=DEST).status_code == 200
    assert router.costing == tow.costing(tow.rig(TRUCK, trailer))
    snap = client.get("/api/snapshot").json()
    assert snap["nav"]["towing"] and "grade" in snap["nav"]
    assert nav.nav.hill_voice  # grade_voice defaults on

    # The live grade meter publishes a signal from map heights at each new fix.
    for k in range(12):
        sig.set_gps(fix_at(route(), 50 * k, speed=30))
        sig.gps["ts"] += k  # distinct fixes
        nav.tick()
    assert "grade" in sig.signals and sig.signals["grade"].unit == "%"


def test_service_without_elevation():
    nav = NavService(SignalBus(), Path("/nonexistent/nav"))
    assert "grades" in nav.problems and nav.status()["grades"] is False


# ---- Real Valhalla: truck costing avoids a low bridge, and the tiles carry grades ----

def _valhalla_bins():
    return Path(sys.executable).parent


@pytest.mark.skipif(not shutil.which("valhalla_build_tiles", path=str(_valhalla_bins())), reason="needs pyvalhalla (just nav-setup)")
def test_real_valhalla_low_bridge(tmp_path):
    """A made-up valley: a short road with a 3.0 m underpass, and a longer way round."""
    osmium = pytest.importorskip("osmium")
    from dashd.nav.build import build_tiles
    from dashd.nav.router import Router

    pbf = tmp_path / "valley.osm.pbf"
    w = osmium.SimpleWriter(str(pbf))
    ids = iter(range(1, 10**6))

    def line(a, b, n, first=None, last=None):
        out = []
        for i in range(n + 1):
            if i == 0 and first:
                out.append(first)
                continue
            if i == n and last:
                out.append(last)
                continue
            nid = next(ids)
            t = i / n
            w.add_node(osmium.osm.mutable.Node(id=nid, location=(a[1] + (b[1] - a[1]) * t, a[0] + (b[0] - a[0]) * t), version=1))
            out.append(nid)
        return out

    A, mid, C, north = (49.38, -121.44), (49.38, -121.37), (49.38, -121.30), (49.47, -121.37)
    low1 = line(A, mid, 20)
    low2 = line(mid, C, 20, first=low1[-1])
    high1 = line(A, north, 30, first=low1[0])
    high2 = line(north, C, 30, first=high1[-1], last=low2[-1])
    for k, (nodes, tags) in enumerate([(low1, {"name": "Low Bridge Road"}), (low2, {"name": "Low Bridge Road", "maxheight": "3.0"}),
                                       (high1, {"name": "High Road"}), (high2, {"name": "High Road"})], 1):
        w.add_way(osmium.osm.mutable.Way(id=k, nodes=nodes, tags={"highway": "primary", **tags}, version=1))
    w.close()
    elev = tmp_path / "elevation"
    fake_tile(elev, 49, -122, 3601, lambda la, lo: 4000 * (la - 49))  # Valhalla reads only 30 m tiles
    build_tiles(pbf, tmp_path, elev)
    router = Router(tmp_path)
    dest = {"lat": C[0], "lon": C[1], "name": "C"}
    alone = router.route(A, dest, costing=tow.costing(tow.rig(TRUCK, None)))
    towing = router.route(A, dest, costing=tow.costing(tow.rig(TRUCK, {**tow.DEFAULT_TRAILER, **CAMPER})))
    assert {s.name for s in alone.steps} >= {"Low Bridge Road"}
    assert "Low Bridge Road" not in {s.name for s in towing.steps} and towing.length > alone.length * 1.5


# ---- Trips remember the trailer; towing economy is kept apart ----

def test_trips_record_trailer(tmp_path):
    import sqlite3

    from dashd.trips import TripLog, TripRecorder

    old = tmp_path / "old.db"  # a log from before towing existed: gains the column
    db = sqlite3.connect(old)
    db.execute("create table trips (id integer primary key, start_ts real not null, end_ts real, last_ts real not null, "
               "distance_km real not null default 0, fuel_l real not null default 0, moving_s real not null default 0, "
               "idle_s real not null default 0, max_speed real not null default 0, track text not null default '[]')")
    db.execute("insert into trips (start_ts, end_ts, last_ts, distance_km, fuel_l) values (1, 2, 2, 100, 15)")
    db.commit()
    db.close()
    log = TripLog(old)
    assert log.list()[0]["trailer"] == ""

    sig = SignalBus()
    hitched = {"name": ""}
    rec = TripRecorder(sig, log, trailer=lambda: hitched["name"])
    t = 1000.0
    for k in range(600):  # 2 minutes at 90 km/h; hitch up partway
        if k == 100:
            hitched["name"] = "Camper"
        for name, v, u in (("rpm", 2000, "rpm"), ("speed", 90, "km/h"), ("maf", 60, "g/s")):
            sig.set(name, v, u, ts=t)
        rec.tick(t)
        t += 0.2
    rec.flush()
    trips = log.list()
    assert trips[0]["trailer"] == "Camper"
    eco = log.economy()
    assert eco["towing"]["drives"] == 1 and eco["solo"]["drives"] == 1
    assert eco["solo"]["l_per_100km"] == 15.0 and eco["towing"]["l_per_100km"] > 0
    client = TestClient(create_app(sig, trips=log))
    assert client.get("/api/trips/economy", params={"days": 100000}).json()["solo"]["distance_km"] == 100
    assert client.get("/api/trips/1").json()["trailer"] == ""
