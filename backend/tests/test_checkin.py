import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from dashd import checkin as ck
from dashd.bus import SignalBus
from dashd.checkin import CheckIn, problems
from dashd.server import create_app
from dashd.settings import Settings
from dashd.trips import END_GRACE_S, TripLog, TripRecorder

from test_trips import drive, key_off

GPS = lambda t: {"lat": 49.2827, "lon": -123.1207, "speed": 50.0}  # noqa: E731 (a generic city-centre fix)


class Ntfy:
    """A local stand-in for an ntfy server: records every POST."""

    def __init__(self, status=200):
        got = self.got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                got.append({"path": self.path, "body": body, **{k.lower(): v for k, v in self.headers.items()}})
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/truck-topic"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def ntfy():
    n = Ntfy()
    yield n
    n.close()


def setup(tmp_path, url="", push=True):
    sig = SignalBus()
    log = TripLog(tmp_path / "t.db")
    settings = Settings(tmp_path / "s.json")
    settings.update({"checkin_push": push, "checkin_ntfy_url": url})
    return sig, log, settings, TripRecorder(sig, log, settings), CheckIn(sig, log, settings)


def run_drive(sig, rec, c, t0=1000.0):
    t = t0
    while t < t0 + 120:
        t = drive(sig, rec, t, 1.0, 60, gps=GPS)
        sig.set("voltage", 14.1, "V", ts=t)
        c.tick(t)
    sig.set("voltage", 12.6, "V", ts=t)  # last reading before key-off
    c.tick(t)
    sig.gps = None  # GPS gone with the power, the last fix is kept
    end = t + END_GRACE_S + 2
    while t < end:
        t = key_off(rec, t, 1.0)
        c.tick(t)
    return t


def test_parked_message_after_a_drive(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="https://ntfy.example/topic")
    t = run_drive(sig, rec, c)
    assert len(c.queue) == 1
    m = c.queue[0]
    assert m.title == "Truck parked"
    assert "Drive: 2.0 km" in m.body and "12.6 V" in m.body and "49.28270" in m.body
    assert m.click.startswith("https://www.openstreetmap.org/?mlat=49.28270")
    st = c.status(t)
    assert st["location"]["live"] is False and st["location"]["lat"] == pytest.approx(49.2827)
    assert st["battery_v"]["value"] == 12.6
    assert st["last_trip"]["distance_km"] == pytest.approx(2.0, abs=0.05)


def test_location_can_be_left_out(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="https://ntfy.example/topic")
    settings.update({"checkin_ntfy_location": False})
    run_drive(sig, rec, c)
    assert "49.2" not in c.queue[0].body and c.queue[0].click == ""


def test_nothing_queued_when_off(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="https://ntfy.example/topic", push=False)
    run_drive(sig, rec, c)
    assert c.queue == []
    sig2, log2, s2, rec2, c2 = setup(tmp_path / "b", url="", push=True)  # on, but no topic
    run_drive(sig2, rec2, c2)
    assert c2.queue == []


def test_problem_pushed_once_after_hold(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="https://ntfy.example/topic")
    t = 0.0
    for _ in range(int(ck.PROBLEM_HOLD_S) + 5):
        sig.set("rpm", 1500, "rpm", ts=t)
        sig.set("voltage", 11.8, "V", ts=t)
        c.tick(t)
        t += 1
    titles = [m.body for m in c.queue]
    assert len(titles) == 1 and "Not charging: 11.8 V" in titles[0]
    for _ in range(60):  # still there, but already sent within the hour
        sig.set("rpm", 1500, "rpm", ts=t)
        sig.set("voltage", 11.8, "V", ts=t)
        c.tick(t)
        t += 1
    assert len(c.queue) == 1


def test_brief_problem_not_pushed(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="https://ntfy.example/topic")
    for t in range(10):
        sig.set("coolant", 120, "C", ts=t)
        c.tick(t)
    sig.signals.clear()
    for t in range(10, 60):
        c.tick(t)
    assert c.queue == []


def test_problems_list():
    sig = SignalBus()
    s = Settings(None)
    sig.set("rpm", 800, "rpm", ts=0)
    sig.set("voltage", 12.0, "V", ts=0)
    sig.set("trans_temp", 130, "C", ts=0)
    sig.mil = {"mil": True, "count": 2}
    ids = [p["id"] for p in problems(sig, s, now=0.5)]
    assert ids == ["trans", "volts", "mil"]
    sig.set("rpm", 0, "rpm", ts=0)  # key on, engine off: low voltage is normal
    assert "volts" not in [p["id"] for p in problems(sig, s, now=0.5)]


def test_flush_sends_to_ntfy(tmp_path, ntfy):
    sig, log, settings, rec, c = setup(tmp_path, url=ntfy.url)
    settings.update({"checkin_ntfy_token": "tk_secret"})
    t = run_drive(sig, rec, c)
    asyncio.run(c.flush(t))
    assert c.queue == [] and c.sent == 1
    got = ntfy.got[0]
    assert got["path"] == "/truck-topic" and got["title"] == "Truck parked" and got["priority"] == "2"
    assert got["authorization"] == "Bearer tk_secret" and "Drive: 2.0 km" in got["body"]


def test_flush_keeps_messages_without_internet(tmp_path):
    sig, log, settings, rec, c = setup(tmp_path, url="http://127.0.0.1:9/topic")  # nothing listens on port 9
    t = run_drive(sig, rec, c)
    asyncio.run(c.flush(t))
    assert len(c.queue) == 1 and c.sent == 0 and c.last_error
    asyncio.run(c.flush(t + ck.QUEUE_TTL_S + 1))  # never got through: dropped as stale
    assert c.queue == []


def test_api(tmp_path, ntfy):
    sig = SignalBus()
    settings = Settings(tmp_path / "s.json")
    app = create_app(sig, trips=TripLog(tmp_path / "t.db"), settings=settings)
    client = TestClient(app)
    st = client.get("/api/checkin").json()
    assert st["location"] is None and st["last_trip"] is None and st["push"]["on"] is False
    assert client.post("/api/checkin/test").json() == {"ok": False, "error": "no ntfy topic URL set"}
    settings.update({"checkin_ntfy_url": ntfy.url})
    assert client.post("/api/checkin/test").json() == {"ok": True}
    assert ntfy.got[0]["title"] == "Glass dash test"
    # the token is a secret: masked on the way out, like the API key
    client.put("/api/settings", json={"checkin_ntfy_token": "abcdef123456"})
    assert client.get("/api/settings").json()["checkin_ntfy_token"] == "…3456"


def test_ntfy_url_must_be_web_address(tmp_path):
    with pytest.raises(ValueError):
        Settings(tmp_path / "s.json").update({"checkin_ntfy_url": "ntfy.sh/topic"})


def test_test_reports_http_error(tmp_path):
    n = Ntfy(status=403)
    try:
        settings = Settings(tmp_path / "s.json")
        settings.update({"checkin_ntfy_url": n.url})
        r = asyncio.run(CheckIn(SignalBus(), None, settings).test())
        assert r["ok"] is False and "403" in r["error"]
    finally:
        n.close()
