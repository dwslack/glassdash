import csv
import io
import shutil
import subprocess
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from dashd.bus import SignalBus
from dashd.export import Geocoder, to_csv, to_pdf
from dashd.fuel import fuel_lph
from dashd.nav.favorites import Favorites
from dashd.nav.places import Places
from dashd.server import create_app
from dashd.settings import Settings
from dashd.trips import END_GRACE_S, TripLog, TripRecorder
from dashd.upkeep import Upkeep

UTC = timezone.utc
T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC).timestamp()


class Rig:
    """Trip recorder + upkeep meter fed the same fake signals, like dashd runs them."""

    def __init__(self, tmp_path, apply_cal=True, **kw):
        self.sig = SignalBus()
        self.log = TripLog(tmp_path / "t.db")
        self.settings = Settings(tmp_path / "settings.json")
        self.rec = TripRecorder(self.sig, self.log, self.settings)
        self.up = Upkeep(self.sig, self.log.db, self.settings, apply_cal=apply_cal, **kw)
        self.t = T0

    def drive(self, seconds, speed=90.0, maf=30.0, gps=None, dt=2.0):
        end = self.t + seconds
        while self.t < end:
            for k, v, u in (("rpm", 1500.0, "rpm"), ("speed", speed, "km/h"), ("maf", maf, "g/s")):
                self.sig.set(k, v, u, ts=self.t)
            if gps:
                self.sig.gps = gps(self.t)
            self.rec.tick(self.t)
            self.up.meter.tick(self.t)
            self.t += dt

    def park(self, seconds=END_GRACE_S + 5, dt=2.0):
        end = self.t + seconds
        while self.t < end:
            self.rec.tick(self.t)
            self.up.meter.tick(self.t)
            self.t += dt
        self.t = max(self.t, end)


def test_meter_integrates_and_survives_power_cut(tmp_path):
    rig = Rig(tmp_path)
    rig.drive(3600, speed=100.0, maf=38.0)
    m = rig.up.meter
    assert 99 < m.km < 101
    assert abs(m.fuel_raw_l - fuel_lph(38.0)) < 0.2
    assert 3590 < m.engine_s <= 3600
    # Power cut mid-drive: a new Meter on the same db closes the drive at the last checkpoint.
    m.save()
    m2 = Upkeep(rig.sig, rig.log.db, rig.settings).meter
    assert 99 < m2.km < 101 and not m2.running
    marks = rig.log.db.execute("select running from meter_marks order by ts").fetchall()
    assert [r[0] for r in marks] == [1, 0]


def test_odometer_and_hours_from_readings(tmp_path):
    rig = Rig(tmp_path)
    m = rig.up.meter
    assert m.odometer() is None and m.engine_hours() is None
    m.set_reading("odo", 150000, rig.t)
    m.set_reading("hours", 4000, rig.t)
    rig.drive(3 * 3600, speed=100.0)  # 300 km logged
    assert abs(m.odometer() - 150300) < 2
    assert abs(m.engine_hours() - 4003) < 0.05
    # The cluster says 306 km: OBD speed reads 2 % low. The scale applies from then on.
    m.set_reading("odo", 150306, rig.t)
    assert abs(m.distance_scale() - 1.02) < 0.002
    rig.drive(3600, speed=100.0)
    assert abs(m.odometer() - (150306 + 102)) < 2
    with pytest.raises(ValueError):
        m.set_reading("odo", -5)


def _tank(rig, km, maf_scale=1.0):
    """Drive km at 100 km/h with MAF giving ~11.5 L/100 km raw."""
    rig.drive(km / 100 * 3600, speed=100.0, maf=35.0 * maf_scale)
    rig.park()


def test_fuel_calibration_full_to_full(tmp_path):
    rig = Rig(tmp_path)
    fills = rig.up.fillups
    rig.t += 60
    fills.add(100.0, full=True, odometer=150000, ts=rig.t)   # first full fill: starts the first tank
    assert fills.calibration()["factor"] is None
    _tank(rig, 400)
    raw1 = rig.up.meter.fuel_raw_l
    fills.add(20.0, full=False, ts=rig.t)                    # a partial top-up in the middle
    _tank(rig, 300)
    raw = rig.up.meter.fuel_raw_l
    f = fills.add(raw * 1.1 - 20.0, full=True, odometer=150700, ts=rig.t)  # 10 % more pumped than MAF says, overall
    tank = f["tank"]
    assert raw1 < raw
    assert tank["used"] and tank["partials"] == 1
    assert tank["pumped_l"] == pytest.approx(raw * 1.1, abs=0.1)
    assert tank["factor"] == pytest.approx(1.1, abs=0.002)
    assert tank["l_per_100km"] == pytest.approx(raw * 1.1 / 7, abs=0.1)
    assert abs(tank["km"] - 700) < 1
    # Applied to Settings automatically.
    assert rig.settings["fuel_cal"] == pytest.approx(1.1, abs=0.002)


def test_calibration_skips_bad_tanks_and_respects_auto_off(tmp_path):
    rig = Rig(tmp_path)
    fills = rig.up.fillups
    fills.add(80.0, full=True, odometer=1000, ts=rig.t)
    _tank(rig, 500)
    raw = rig.up.meter.fuel_raw_l
    good = fills.add(raw * 1.05, full=True, odometer=1500, ts=rig.t)["tank"]
    assert good["used"]
    # The Pi missed half this tank: cluster says 1000 km, dash logged 500.
    _tank(rig, 500)
    bad = fills.add(110.0, full=True, odometer=2500, ts=rig.t)["tank"]
    assert not bad["used"] and "missed" in bad["skipped"]
    assert fills.calibration()["factor"] == pytest.approx(1.05, abs=0.002)
    # Too little logged to judge.
    rig.drive(60)
    rig.park()
    tiny = fills.add(5.0, full=True, ts=rig.t)["tank"]
    assert not tiny["used"] and "logged" in tiny["skipped"]
    fills.set_auto(False)
    rig.settings.update({"fuel_cal": 0.9})
    _tank(rig, 400)
    fills.add(rig.up.meter.fuel_raw_l, full=True, ts=rig.t)
    assert rig.settings["fuel_cal"] == 0.9  # manual value kept while auto is off


def test_sim_never_writes_calibration(tmp_path):
    rig = Rig(tmp_path, apply_cal=False)
    fills = rig.up.fillups
    fills.add(80.0, full=True, ts=rig.t)
    _tank(rig, 500)
    fills.add(rig.up.meter.fuel_raw_l * 1.2, full=True, ts=rig.t)
    assert fills.calibration()["factor"] == pytest.approx(1.2, abs=0.002)
    assert rig.settings["fuel_cal"] == 1.0


def test_maintenance_due(tmp_path):
    rig = Rig(tmp_path)
    mt = rig.up.maint
    items = {i["name"]: i for i in mt.items(now=rig.t)}
    oil = items["Engine oil and filter"]
    assert oil["status"] == "unknown"  # never logged
    rig.up.meter.set_reading("odo", 100000, rig.t)
    rig.up.meter.set_reading("hours", 3000, rig.t)
    mt.log_service(oil["id"], ts=rig.t, odometer=100000, engine_hours=3000)
    assert mt.item(oil["id"], now=rig.t)["status"] == "ok"
    rig.drive(7.6 * 3600, speed=1000.0)  # 7,600 km: inside the last 10 % of 8,000
    it = mt.item(oil["id"], now=rig.t)
    assert it["status"] == "soon" and 300 < it["left"]["km"] < 500
    rig.drive(0.6 * 3600, speed=1000.0)
    it = mt.item(oil["id"], now=rig.t)
    assert it["status"] == "overdue" and it["left"]["km"] < 0
    s = mt.summary()
    assert s["due"][0]["name"] == "Engine oil and filter" and s["overdue"] >= 1
    # Time-only item goes overdue by date.
    brake = items["Brake fluid"]
    mt.log_service(brake["id"], ts=rig.t - 40 * 30.44 * 86400)
    assert mt.item(brake["id"], now=rig.t)["status"] == "overdue"
    assert mt.item(brake["id"])["last_odo"] is None  # before the dash was counting: odometer unknown
    # Engine hours: a reading from the cluster after lots of idling.
    rig.up.meter.set_reading("hours", 3260, rig.t)
    assert mt.item(oil["id"], now=rig.t)["left"]["hours"] < 0
    # Undo the oil change: back to unknown.
    log_id = next(h["id"] for h in mt.history() if h["item_id"] == oil["id"])
    assert mt.delete_service(log_id)
    assert mt.item(oil["id"], now=rig.t)["status"] == "unknown"
    with pytest.raises(ValueError):
        mt.add_item({"name": "Wipers"})  # no interval
    assert mt.add_item({"name": "Wipers", "every_months": 12})["every_months"] == 12


def _places(tmp_path):
    nav = tmp_path / "nav"
    nav.mkdir()
    p = Places(nav / "places.db")
    p.add([("Mapleton", "", "town", 49.10, -122.30),
           ("Hardware Barn", "Mapleton", "shop", 49.1302, -122.3401),
           ("King Street", "Mapleton", "street", 49.1200, -122.3200)])
    p.commit()
    return nav / "places.db"


def test_geocoder(tmp_path):
    favs = Favorites(tmp_path / "fav.json")
    favs.add("Home", 49.2, -122.5)
    g = Geocoder(_places(tmp_path), favs)
    assert g.name(49.2005, -122.5) == "Home"
    assert g.name(49.1303, -122.3402) == "Hardware Barn, Mapleton"
    assert g.name(49.1205, -122.3200) == "King Street, Mapleton"
    assert g.name(49.105, -122.31) == "Mapleton"
    assert g.name(49.20, -122.10) == "near Mapleton"
    assert g.name(55.0, -100.0) == "55.0000, -100.0000"
    assert Geocoder(None).name(49.1, -122.3) == "49.1000, -122.3000"


def test_logbook_export(tmp_path):
    favs = Favorites(tmp_path / "fav.json")
    favs.add("Home", 49.10, -122.30)
    rig = Rig(tmp_path, places_db=_places(tmp_path), favorites=favs)
    rig.up.meter.set_reading("odo", 200000, rig.t)
    def path(t0):
        def fix(t):
            f = min(t - t0, 1080) / 1080
            return {"lat": 49.10 + f * 0.0302, "lon": -122.30 - f * 0.0401}
        return fix
    rig.drive(1080, speed=100.0, gps=path(rig.t))  # 30 km, Home to the hardware store
    rig.park()
    rig.t += 3600
    rig.drive(1800, speed=60.0)                   # 30 km more, no GPS
    rig.park()
    trips = rig.log.list()
    assert len(trips) == 2
    first = min(trips, key=lambda t: t["start_ts"])["id"]
    lb = rig.up.logbook
    lb.set_tag(first, {"business": True, "purpose": "Pick up fence posts"})
    rep = lb.report(date(2026, 3, 1), date(2026, 3, 31), UTC)
    a, b = rep["rows"]
    assert a["from"] == "Home" and a["to"] == "Hardware Barn, Mapleton"
    assert a["odo_start"] == 200000 and a["odo_end"] == 200030 and a["km"] == pytest.approx(30, abs=0.5)
    assert b["odo_start"] == 200030 and b["odo_end"] == 200060
    assert rep["odo_start"] == 200000 and rep["odo_start_ts"] is not None  # meter started during the period: its first figure
    assert rep["odo_end"] == 200060
    assert rep["total_km"] == pytest.approx(60, abs=1) and rep["business_pct"] == pytest.approx(50, abs=1)
    assert lb.purposes() == ["Pick up fence posts"]
    # The driver's own name wins over the geocoded one.
    lb.set_tag(first, {"end_label": "Client site"})
    biz = lb.report(date(2026, 3, 1), date(2026, 3, 31), UTC, business_only=True)
    assert [r["to"] for r in biz["rows"]] == ["Client site"] and biz["total_km"] == rep["total_km"]

    rows = list(csv.reader(io.StringIO(to_csv(rep, UTC))))
    assert rows[0][0] == "Date" and rows[1][3] == "Home" and rows[1][6] == "Business"
    assert ["Business share (%)", "50.0"] in rows

    pdf = to_pdf(rep, UTC, "2011 Test Truck")
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True).stdout.decode()
        assert "Vehicle logbook" in text and "Pick up fence posts" in text and "200,030" in text


def test_pdf_many_pages(tmp_path):
    rep = {"start": "2026-01-01", "end": "2026-12-31", "rows": [
        {"start_ts": T0 + i * 3600, "end_ts": T0 + i * 3600 + 1200, "from": "Somewhere with a very long name indeed, Town",
         "to": "Café Élan", "purpose": "Job " * 20, "business": i % 2 == 0, "odo_start": 1000 + i * 10,
         "odo_end": 1010 + i * 10, "km": 10.0} for i in range(90)],
        "odo_start": 1000, "odo_end": 1900, "total_km": 900.0, "business_km": 450.0, "personal_km": 450.0,
        "business_pct": 50.0, "trips": 90}
    pdf = to_pdf(rep, UTC)
    assert pdf.count(b"/Type /Page ") >= 3 or pdf.count(b"/Type /Page\n") >= 3 or pdf.count(b"/Type /Page /Parent") >= 3
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=pdf, capture_output=True).stdout.decode()
        assert "Café Élan" in text and "Page 1 of" in text


def test_api(tmp_path):
    sig = SignalBus()
    log = TripLog(tmp_path / "t.db")
    settings = Settings(tmp_path / "s.json")
    up = Upkeep(sig, log.db, settings)
    c = TestClient(create_app(sig, trips=log, settings=settings, upkeep=up))
    assert c.post("/api/readings", json={"odometer_km": 123456, "engine_hours": 4321}).json()["odometer_km"] == 123456
    r = c.post("/api/fillups", json={"litres": 90.5, "price_per_l": 1.659, "full": True})
    assert r.status_code == 200 and r.json()["fillup"]["cost"] == pytest.approx(150.14, abs=0.01)
    assert c.post("/api/fillups", json={"litres": "lots"}).status_code == 422
    assert c.post("/api/fillups", json={"litres": 2000}).status_code == 422
    assert len(c.get("/api/fillups").json()["fillups"]) == 1
    assert c.put("/api/fuel-cal", json={"auto": False}).json()["auto"] is False
    m = c.get("/api/maintenance").json()
    oil = m["items"][0]["id"]
    done = c.post(f"/api/maintenance/items/{oil}/done", json={"note": "5W-30 dexos"}).json()
    assert done["item"]["status"] == "ok" and done["item"]["last_odo"] == 123456
    assert c.put(f"/api/maintenance/items/{oil}", json={"every_km": 6000}).json()["every_km"] == 6000
    assert c.put(f"/api/maintenance/items/{oil}", json={"every_km": -1}).status_code == 422
    assert c.post("/api/maintenance/items/9999/done", json={}).status_code == 404
    s = c.get("/api/upkeep").json()
    assert s["readings"]["engine_hours"] == 4321 and "due" in s["maintenance"]
    assert c.put("/api/trips/1/tag", json={"business": True}).status_code == 404
    tid = log.open_trip(T0).id
    log.db.execute("update trips set distance_km = 12.5 where id = ?", (tid,))
    assert c.put(f"/api/trips/{tid}/tag", json={"business": True, "purpose": "Site visit"}).json()["business"] is True
    assert c.get(f"/api/trips/{tid}/tag").json()["purposes"] == ["Site visit"]
    j = c.get("/api/logbook", params={"start": "2026-03-01", "end": "2026-03-31", "tz": "America/Vancouver"}).json()
    assert len(j["rows"]) == 1 and j["rows"][0]["purpose"] == "Site visit"
    r = c.get("/api/logbook", params={"start": "2026-03-01", "end": "2026-03-31", "format": "csv"})
    assert r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    r = c.get("/api/logbook", params={"start": "2026-03-01", "end": "2026-03-31", "format": "pdf", "business": True})
    assert r.content.startswith(b"%PDF")
    assert c.get("/api/logbook", params={"start": "March"}).status_code == 422
    assert c.get("/api/logbook", params={"start": "2026-03-31", "end": "2026-03-01"}).status_code == 422
