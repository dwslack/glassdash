from fastapi.testclient import TestClient

from dashd.bus import SignalBus
from dashd.score import ScoreLog, ScoreRecorder, score
from dashd.server import create_app
from dashd.sim import scenarios
from dashd.sim.vehicle import Vehicle
from dashd.trips import END_GRACE_S, TripLog, TripRecorder


def test_score_math():
    clean = score(0, 0, 0, idle_s=60, run_s=1800, distance_km=30)
    assert clean["score"] == 100 and clean["idle_pct"] == 3
    one_stop = score(1, 0, 0, 60, 1800, 30)
    assert one_stop["score"] == 92 and one_stop["lost"]["braking"] == 8
    # the same stop on a 200 km drive costs a quarter as much
    assert score(1, 0, 0, 60, 9000, 200)["score"] == 98
    idler = score(0, 0, 2, idle_s=900, run_s=1800, distance_km=10)  # half the drive idling, two long idles
    assert idler["lost"]["idling"] == 20 + 6
    assert score(20, 20, 9, 1800, 1800, 1)["score"] == 0


class Clock:
    """Feeds speed readings at 8 Hz the way the poller does, ticking the recorders between them."""

    def __init__(self, sig, recs, t=1000.0):
        self.sig, self.recs, self.t = sig, recs, t

    def hold(self, speed, seconds, rpm=1500.0, maf=30.0):
        return self.ramp(speed, speed, seconds, rpm, maf)

    def ramp(self, v0, v1, seconds, rpm=1500.0, maf=30.0):
        n = int(seconds * 8)
        for i in range(n):
            v = v0 + (v1 - v0) * (i + 1) / n
            self.sig.set("rpm", rpm, "rpm", ts=self.t)
            self.sig.set("speed", round(v), "km/h", ts=self.t)
            self.sig.set("maf", maf, "g/s", ts=self.t)
            for r in self.recs:
                r.tick(self.t)
            self.t += 0.125

    def off(self, seconds):
        for _ in range(int(seconds * 8)):
            for r in self.recs:
                r.tick(self.t)
            self.t += 0.125


def setup(tmp_path):
    sig = SignalBus()
    trips = TripLog(tmp_path / "t.db")
    scores = ScoreLog(trips.db)
    return sig, trips, scores, Clock(sig, [TripRecorder(sig, trips), ScoreRecorder(sig, scores)])


def test_counts_hard_stops_and_pull_aways_once_each(tmp_path):
    sig, trips, scores, c = setup(tmp_path)
    c.ramp(0, 80, 25)          # ordinary pull away, ~3 km/h/s
    c.hold(80, 30)
    c.ramp(80, 0, 20)          # ordinary stop, 4 km/h/s
    c.ramp(0, 60, 25)
    c.ramp(60, 20, 2.5)        # hard stop: 16 km/h/s for 2.5 s, counts once
    c.hold(20, 5)
    c.ramp(20, 70, 4.5)        # hard pull away: 11 km/h/s
    c.hold(70, 20)
    c.ramp(70, 0, 20)
    c.off(END_GRACE_S + 4)  # readings go stale after 2 s, then the grace period
    [t] = scores.for_trips(trips.list(), with_events=True)
    s = t["score"]
    assert (s["harsh_brakes"], s["harsh_accels"]) == (1, 1)
    kinds = [e["kind"] for e in s["events"]]
    assert kinds == ["brake", "accel"]
    assert s["events"][0]["kmhs"] <= -14
    assert s["score"] == 100 - 8 - 5


def test_live_drive_has_no_score_yet(tmp_path):
    sig, trips, scores, c = setup(tmp_path)
    c.ramp(0, 50, 10)
    c.off(1)
    c.hold(0, 0.5)
    [t] = scores.for_trips(trips.list())
    assert t["end_ts"] is None and t["score"] is None  # feedback after the drive, never during it


def test_long_idle(tmp_path):
    sig, trips, scores, c = setup(tmp_path)
    c.ramp(0, 50, 10)
    c.hold(0, 320, maf=4.5)  # a 5+ minute idle
    c.ramp(0, 50, 10)
    c.ramp(50, 0, 15)
    c.off(END_GRACE_S + 4)  # readings go stale after 2 s, then the grace period
    [t] = scores.for_trips(trips.list())
    assert t["score"]["long_idles"] == 1
    assert t["score"]["lost"]["idling"] > 0


def test_sim_aggressive_scenario_scores_low(tmp_path):
    sig, trips, scores, c = setup(tmp_path)
    v = Vehicle()
    for _ in range(int(60 / 0.05)):  # get up to speed on the scripted loop
        v.step(0.05)
    scenarios.apply(v, scenarios.get("aggressive"))
    for _ in range(int(120 / 0.125)):  # two minutes: a hard stop and pull away every 40 s
        for _ in range(5):
            v.step(0.025)
        c.hold(v.speed, 0.125)
    d = c.recs[1].drive
    assert 2 <= d.harsh_brakes <= 3 and 2 <= d.harsh_accels <= 3


def test_api(tmp_path):
    sig, trips, scores, c = setup(tmp_path)
    c.ramp(0, 60, 20)
    c.ramp(60, 20, 2.5)
    c.ramp(20, 0, 10)
    c.off(END_GRACE_S + 4)  # readings go stale after 2 s, then the grace period
    client = TestClient(create_app(sig, trips=trips, scores=scores))
    [t] = client.get("/api/trips").json()["trips"]
    assert t["score"]["harsh_brakes"] == 1 and "events" not in t["score"]
    detail = client.get(f"/api/trips/{t['id']}").json()
    assert len(detail["score"]["events"]) == 1
    summary = client.get("/api/scores/summary").json()
    # the test clock is in 1970, so nothing falls in "this week"
    assert summary["this_week"]["drives"] == 0 and summary["this_week"]["score"] is None
    trips.db.execute("update trips set start_ts = strftime('%s','now') - 3600")
    summary = client.get("/api/scores/summary").json()
    assert summary["this_week"]["drives"] == 1 and summary["this_week"]["score"] == 92
