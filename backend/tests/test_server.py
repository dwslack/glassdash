from fastapi.testclient import TestClient

from dashd.bus import SignalBus
from dashd.server import create_app
from dashd.sim.gps import DEFAULT_TRACK


def test_snapshot_and_websocket():
    sig = SignalBus()
    sig.set("rpm", 1500.0, "rpm")
    sig.set_gps({"lat": 49.1, "lon": -122.6, "heading": 90, "speed": 50})
    client = TestClient(create_app(sig, track=DEFAULT_TRACK))
    snap = client.get("/api/snapshot").json()
    assert snap["signals"]["rpm"]["value"] == 1500.0
    assert snap["signals"]["rpm"]["stale"] is False
    assert len(client.get("/api/track").json()["points"]) > 2
    with client.websocket_connect("/ws") as ws:
        msg = ws.receive_json()
        assert msg["gps"]["lat"] == 49.1


def test_staleness():
    sig = SignalBus(stale_after=2)
    sig.set("coolant", 90, "C", ts=100.0)
    assert sig.snapshot(now=101)["signals"]["coolant"]["stale"] is False
    assert sig.snapshot(now=103)["signals"]["coolant"]["stale"] is True


def test_websocket_rate_param():
    sig = SignalBus()
    sig.set("rpm", 900.0, "rpm")
    client = TestClient(create_app(sig, track=DEFAULT_TRACK))
    for q in ("?hz=4", "?hz=0", "?hz=junk"):  # clamped to 1..20; junk falls back to the default
        with client.websocket_connect("/ws" + q) as ws:
            assert ws.receive_json()["signals"]["rpm"]["value"] == 900.0


def test_legacy_appcache(tmp_path):
    client = TestClient(create_app(SignalBus(), track=DEFAULT_TRACK, frontend_dist=tmp_path))
    assert client.get("/legacy.appcache").status_code == 404  # no legacy.html in this build
    (tmp_path / "legacy.html").write_text("<html>one</html>")
    r = client.get("/legacy.appcache")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/cache-manifest")
    assert r.text.startswith("CACHE MANIFEST\n") and "/legacy.html" in r.text and "NETWORK:\n*" in r.text
    (tmp_path / "legacy.html").write_text("<html>two</html>")
    assert client.get("/legacy.appcache").text != r.text  # a changed page means a new manifest
