"""Health trends: baselines and drift, cranking dips, Mode 06 misfires (unit + through the ECU sim)."""
import asyncio
import time

import can
from fastapi.testclient import TestClient

from dashd.bus import SignalBus
from dashd.health import (BY_ID, HealthLog, HealthRecorder, assess, baseline, parse_mode06, read_misfires,
                          seed_sim_history, supported_mids)
from dashd.obd import Poller
from dashd.pids import load_pids
from dashd.server import create_app
from dashd.sim import scenarios
from dashd.sim.ecu import EcuSim
from dashd.sim.vehicle import Vehicle
from dashd.trips import TripLog

NOW = time.time()  # the sim history is dated back from now
TRANS = BY_ID["trans_medium"]
TRIM = BY_ID["trim_b2"]
CRANK = BY_ID["crank_v"]


def test_baseline_needs_five_drives_and_ignores_outliers():
    assert baseline([74, 75, 73, 74], TRANS) is None
    b = baseline([74, 75, 73, 74, 74, 120], TRANS)  # one odd drive barely moves a median
    assert b["median"] == 74 and b["lo"] == 68 and b["hi"] == 80


def test_assess_statuses():
    normal = [74, 75, 73, 74, 74, 75, 73, 74]
    assert assess(TRANS, normal[:3], None)["status"] == "learning"
    assert assess(TRANS, normal, None)["status"] == "ok"
    assert assess(TRANS, normal + [85], None)["status"] == "watch"
    two = assess(TRANS, normal + [85, 86], None)
    assert two["status"] == "drifting" and "last two drives" in two["why"]
    assert assess(TRANS, normal + [60, 61], None)["status"] == "ok"  # running cooler isn't a problem
    live = assess(TRANS, normal, 88.0)
    assert live["status"] == "drifting" and live["why"].startswith("14 °C higher")
    # fuel trims are bad either way, and have a fixed ±10% limit even before there's a baseline
    assert assess(TRIM, [2, 2.5, 2, 2.2, 2.4], -3.0)["status"] == "drifting"
    early = assess(TRIM, [11.5], None)
    assert early["status"] == "watch" and early["limit_hit"] and early["why"] == "11.5 % on the last drive, past the 10 % limit"
    assert assess(CRANK, [10.1, 10.0, 10.2, 10.1, 10.1, 8.9], None)["status"] == "watch"


def feed(sig, t, **vals):
    for k, v in vals.items():
        sig.set(k, v, "", ts=t)


def drive(sig, rec, t0, seconds, trip_id, trans=82.0, ltft_b2=2.3, volts=14.2):
    """A warm cruise at 100 km/h, medium load, 8 C outside."""
    t = t0
    sig.trip = {"current": {"id": trip_id, "start_ts": t0 - 400}, "running": True}
    while t < t0 + seconds:
        feed(sig, t, rpm=1700, speed=100, coolant=92, trans_temp=trans, ambient_temp=8, engine_load=43,
             stft_b1=0.0, ltft_b1=3.9, stft_b2=0.0, ltft_b2=ltft_b2, voltage=volts)
        rec.tick(t)
        t += 1.0
    return t


def end(sig, rec, t):
    sig.trip = {"current": None, "running": False}
    rec.tick(t)


def test_recorder_learns_then_flags_a_hot_transmission(tmp_path):
    trips = TripLog(tmp_path / "t.db")
    assert seed_sim_history(trips.db) == 14
    assert seed_sim_history(trips.db) == 0  # only once
    sig = SignalBus()
    rec = HealthRecorder(sig, HealthLog(trips.db), throttled=None)
    tid = trips.open_trip(NOW).id
    t = drive(sig, rec, NOW, 200, tid)
    assert sig.health == {"drifting": []}
    t = drive(sig, rec, t, 600, tid, trans=96)  # same load and air, 14 C hotter
    assert [a["id"] for a in sig.health["drifting"]] == ["health_trans_medium"]
    assert "higher than usual this drive" in sig.health["drifting"][0]["text"]
    end(sig, rec, t)
    rep = rec.report()
    m = {x["id"]: x for x in rep["measures"]}
    assert rep["drives"] == 15 and not rep["in_drive"]
    assert m["trans_medium"]["status"] == "watch"  # one hot drive so far: watch, not drifting yet
    assert m["trans_medium"]["history"][-1]["trip_id"] == tid
    assert m["trim_b1"]["status"] == "ok" and m["coolant"]["status"] == "ok"
    assert m["trans_heavy"]["status"] == "learning"  # no towing in the history


def test_lean_bank_2_drifts_live(tmp_path):
    trips = TripLog(tmp_path / "t.db")
    seed_sim_history(trips.db)
    sig = SignalBus()
    rec = HealthRecorder(sig, HealthLog(trips.db), throttled=None)
    drive(sig, rec, NOW, 150, trips.open_trip(NOW).id, ltft_b2=14.0)
    ids = [a["id"] for a in sig.health["drifting"]]
    assert ids == ["health_trim_b2"]


def test_crank_dip_is_logged(tmp_path):
    trips = TripLog(tmp_path / "t.db")
    sig = SignalBus()
    rec = HealthRecorder(sig, HealthLog(trips.db), throttled=lambda: 0x50000)
    t = 100.0
    for _ in range(10):   # key-on: ECM awake, engine stopped
        feed(sig, t, rpm=0, voltage=12.15)
        rec.tick(t)
        t += 0.1
    assert rec.starting
    for v in (11.0, 9.1, 8.7, 8.9, 9.4):  # cranking
        feed(sig, t, rpm=180, voltage=v)
        rec.tick(t)
        t += 0.25
    tid = trips.open_trip(t).id
    sig.trip = {"current": {"id": tid, "start_ts": t}, "running": True}
    for _ in range(40):
        feed(sig, t, rpm=700, voltage=14.4)
        rec.tick(t)
        t += 0.1
    assert not rec.starting
    [c] = rec.log.cranks()
    assert (c["rest_v"], c["min_v"], c["trip_id"], c["throttled"]) == (12.15, 8.7, tid, 0x50000)
    assert 1.0 <= c["crank_s"] <= 1.5
    assert rec.drive_values()["crank_v"] == 8.7
    # past the 9.6 V limit on its first start: watch, and an alert
    assert [a["id"] for a in sig.health["drifting"]] == ["health_rest_v", "health_crank_v"]


def test_no_crank_logged_when_dashd_starts_mid_drive(tmp_path):
    sig = SignalBus()
    rec = HealthRecorder(sig, HealthLog(TripLog(tmp_path / "t.db").db), throttled=None)
    for i in range(30):
        feed(sig, i, rpm=1600, voltage=14.2)
        rec.tick(i)
    assert rec.crank is None and rec.log.cranks() == []


def test_mode06_parsing():
    assert supported_mids(bytes([0x46, 0xA0, 0xFF, 0x80, 0, 0])) == set(range(0xA1, 0xAA))
    body = bytes([0x46, 0xA4, 0x0B, 0x24, 0, 5, 0, 0, 0xFF, 0xFF, 0xA4, 0x0C, 0x24, 1, 2, 0, 0, 0xFF, 0xFF])
    assert parse_mode06(body) == [(0xA4, 0x0B, 0x24, 5), (0xA4, 0x0C, 0x24, 258)]
    assert parse_mode06(bytes([0x7F, 0x06, 0x12])) == []


def test_misfires_and_crank_through_the_ecu_sim(tmp_path):
    async def go():
        v = Vehicle()
        for _ in range(200):
            v.step(0.05)
        scenarios.apply(v, scenarios.get("misfire"))
        for _ in range(400):
            v.step(0.05)  # 20 s of misfiring on cylinder 3
        a = can.Bus(interface="virtual", channel="test-health")
        b = can.Bus(interface="virtual", channel="test-health")
        ecu = EcuSim(b, v).start()
        sig = SignalBus()
        poller = Poller(a, load_pids(), sig)
        stop = asyncio.Event()
        task = asyncio.create_task(poller.run(stop))
        await asyncio.sleep(0.3)
        m = await read_misfires(poller.request)
        # weak battery: the sim stalls and restarts; the recorder catches the dip with fast polls
        rec = HealthRecorder(sig, HealthLog(TripLog(tmp_path / "t.db").db), request=poller.request, throttled=None)
        rstop = asyncio.Event()
        rtask = asyncio.create_task(rec.run(rstop))

        async def drive_sim():
            while not rstop.is_set():
                v.step(0.05)
                await asyncio.sleep(0.05)
        dtask = asyncio.create_task(drive_sim())
        await asyncio.sleep(1.0)
        scenarios.apply(v, scenarios.get("weakbattery"))
        await asyncio.sleep(8.0)
        rstop.set()
        stop.set()
        await asyncio.gather(task, rtask, dtask)
        ecu.stop()
        a.shutdown()
        b.shutdown()
        return m, rec.log.cranks()

    m, cranks = asyncio.run(go())
    assert m["current"]["3"] >= 9 and m["current"]["1"] == 0 and set(m["current"]) == {str(c) for c in range(1, 9)}
    [c] = cranks
    assert c["rest_v"] == 12.15
    assert 8.4 <= c["min_v"] <= 9.0


def test_api(tmp_path):
    trips = TripLog(tmp_path / "t.db")
    seed_sim_history(trips.db)
    sig = SignalBus()
    rec = HealthRecorder(sig, HealthLog(trips.db), throttled=None)
    client = TestClient(create_app(sig, trips=trips, health=rec))
    rep = client.get("/api/health").json()
    assert rep["drives"] == 14 and len(rep["cranks"]) == 14
    assert {m["status"] for m in rep["measures"]} <= {"ok", "learning", "watch"}
    assert rep["misfire"]["current"]["1"] == 0
    # deleting a drive from the trip log takes its health numbers with it
    client.delete(f"/api/trips/{rep['measures'][0]['history'][-1]['trip_id']}")
    rec._history = None
    assert client.get("/api/health").json()["drives"] == 13
    assert TestClient(create_app(sig)).get("/api/health").status_code == 503
