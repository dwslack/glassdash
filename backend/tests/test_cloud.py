import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from dashd import cloud as cl
from dashd.bus import SignalBus
from dashd.cloud import CloudSync, Config, Snapshot
from dashd.health import HealthLog
from dashd.score import ScoreLog
from dashd.server import create_app
from dashd.settings import Settings
from dashd.trips import TripLog
from dashd.upkeep import Upkeep

KEYS = {"trips": ("device", "start_ts"), "trip_tracks": ("device", "start_ts"), "trip_tags": ("device", "start_ts", "rev"), "fillups": ("device", "ts"),
        "service_log": ("device", "ts", "item"), "engine_starts": ("device", "ts"),
        "snapshots": ("device", "kind", "ts"), "dashcam_clips": ("device", "name")}


class FakeSupabase:
    """Auth + PostgREST insert (ignore duplicates by primary key) + Storage upload, in memory."""

    def __init__(self):
        self.tables = {t: {} for t in KEYS}
        self.objects = {}
        self.fail_after = None   # fail every insert once this many have succeeded
        self.calls = 0
        self.signins = 0
        me = self

        class H(BaseHTTPRequestHandler):
            def _body(self):
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def _send(self, code, obj=None):
                out = json.dumps(obj or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):
                body = self._body()
                if self.headers.get("apikey") != "anon-key":
                    return self._send(401, {"message": "no apikey"})
                if self.path.startswith("/auth/v1/token"):
                    creds = json.loads(body)
                    if creds != {"email": "pi@example.com", "password": "pw"}:
                        return self._send(400, {"error": "invalid_grant"})
                    me.signins += 1
                    return self._send(200, {"access_token": "tok", "expires_in": 3600})
                if self.headers.get("Authorization") != "Bearer tok":
                    return self._send(401, {"message": "bad token"})
                if self.path.startswith("/rest/v1/"):
                    table = self.path.split("/")[3].split("?")[0]
                    assert "ignore-duplicates" in self.headers.get("Prefer", "")
                    if me.fail_after is not None and me.calls >= me.fail_after:
                        return self._send(503, {"message": "down"})
                    me.calls += 1
                    for row in json.loads(body):
                        me.tables[table].setdefault(tuple(row[k] for k in KEYS[table]), row)
                    return self._send(201)
                if self.path.startswith("/storage/v1/object/dashcam/"):
                    name = self.path.split("/dashcam/", 1)[1]
                    if name in me.objects:
                        return self._send(400, {"error": "Duplicate", "message": "The resource already exists"})
                    me.objects[name] = body
                    return self._send(200, {"Key": name})
                self._send(404)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def sb():
    s = FakeSupabase()
    yield s
    s.close()


def cfg(sb, **kw):
    base = dict(url=sb.url, key="anon-key", email="pi@example.com", password="pw", ssids=["HomeNet"], device="gd")
    return Config(**{**base, **kw})


def seed(path, trips=3):
    log = TripLog(path)
    sig = SignalBus()
    up = Upkeep(sig, log.db, Settings(None), apply_cal=False)
    ScoreLog(log.db)
    health = HealthLog(log.db)
    t0 = 1_780_000_000.0
    for i in range(trips):
        cur = log.db.execute("insert into trips (start_ts, end_ts, last_ts, distance_km, fuel_l, moving_s, idle_s, "
                             "max_speed, track) values (?,?,?,?,?,?,?,?,?)",
                             (t0 + i * 3600, t0 + i * 3600 + 600, t0 + i * 3600 + 600, 10.0 + i, 1.5, 500, 100, 90,
                              json.dumps([[49.0, -123.0], [49.01, -123.01]])))
        log.db.execute("insert into trip_score (trip_id, harsh_brakes, harsh_accels, long_idles, done) values (?,1,0,0,1)",
                       (cur.lastrowid,))
        health.save_drive(cur.lastrowid, t0 + i * 3600 + 600, {"trans_temp": 80 + i}, None)
    log.db.execute("insert into trips (start_ts, last_ts) values (?, ?)", (t0 + 99999, t0 + 99999))  # still driving
    up.fillups.add(80.0, ts=t0 + 50)
    health.add_crank(t0, None, 12.6, 10.1, 0.9, 0)
    log.db.commit()
    return log


def test_config_from_env():
    c = Config.from_env({"GLASSDASH_CLOUD_URL": "https://x.supabase.co/", "GLASSDASH_CLOUD_KEY": "k",
                         "GLASSDASH_CLOUD_EMAIL": "e", "GLASSDASH_CLOUD_PASSWORD": "p",
                         "GLASSDASH_CLOUD_SSIDS": "Home Net, Shop", "GLASSDASH_CLOUD_CLIPS": "1"})
    assert c.enabled and c.url == "https://x.supabase.co" and c.ssids == ["Home Net", "Shop"] and c.clips and c.tracks
    assert not Config.from_env({}).enabled
    assert "GLASSDASH_CLOUD_SSIDS" in Config.from_env({**{f"GLASSDASH_CLOUD_{k}": "x" for k in ("URL", "KEY", "EMAIL", "PASSWORD")}}).missing()


def test_sync_sends_everything_once(sb, tmp_path):
    seed(tmp_path / "t.db")
    c = CloudSync(tmp_path / "t.db", cfg(sb), snapshots=lambda: [Snapshot("dtc", {"mil": {"mil": False}})],
                  ssid=lambda: "HomeNet")
    r = asyncio.run(c.sync())
    assert r["ok"], r
    assert r["sent"] == {"snapshots": 1, "fillups": 1, "engine_starts": 1, "trips": 3, "trip_tracks": 3}
    trips = sorted(sb.tables["trips"].values(), key=lambda t: t["start_ts"])
    assert [t["distance_km"] for t in trips] == [10.0, 11.0, 12.0]  # the open drive isn't sent
    assert "track" not in trips[0]
    assert sb.tables["trip_tracks"][("gd", trips[0]["start_ts"])]["track"] == [[49.0, -123.0], [49.01, -123.01]]
    assert trips[0]["score"]["harsh_brakes"] == 1 and trips[0]["health"]["vals"] == {"trans_temp": 80}
    assert trips[0]["start_ts"].endswith("+00:00")
    # Nothing new: nothing sent, and the unchanged snapshot isn't repeated.
    r = asyncio.run(c.sync())
    assert r == {"ok": True, "sent": {}, "via": "wifi"}
    assert c.status()["pending"] == {"fillups": 0, "service_log": 0, "engine_starts": 0, "trips": 0, "trip_tags": 0,
                                     "trip_tracks": 0}


def test_cut_off_sync_resumes_without_duplicates(sb, tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "BATCH", 2)
    seed(tmp_path / "t.db", trips=5)
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "HomeNet")
    sb.fail_after = 3  # fill-up, start, first 2 trips... then the WiFi "drops"
    r = asyncio.run(c.sync())
    assert not r["ok"] and "503" in r["error"]
    assert len(sb.tables["trips"]) == 2 and c.status()["pending"]["trips"] == 3
    assert c.status()["last_error"]
    sb.fail_after = None
    r = asyncio.run(c.sync())
    assert r["ok"] and r["sent"] == {"trips": 3, "trip_tracks": 5}
    assert len(sb.tables["trips"]) == 5 and sb.calls == 8


def test_lost_ledger_resends_but_cloud_ignores_duplicates(sb, tmp_path):
    seed(tmp_path / "t.db")
    asyncio.run(CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "HomeNet").sync())
    ledger = cl.Ledger(tmp_path / "t.db")
    ledger.db.execute("delete from cloud_sent")
    ledger.db.commit()
    asyncio.run(CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "HomeNet").sync())
    assert len(sb.tables["trips"]) == 3 and len(sb.tables["fillups"]) == 1


def test_only_on_listed_networks(sb, tmp_path):
    seed(tmp_path / "t.db")
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "PhoneHotspot")
    r = asyncio.run(c.sync())
    assert not r["ok"] and "PhoneHotspot" in r["error"] and not sb.tables["trips"]
    assert asyncio.run(c.sync(force=True))["ok"]  # Sync now on the bench
    any_net = CloudSync(tmp_path / "t.db", cfg(sb, ssids=["*"]), ssid=lambda: None, network=lambda: True)
    assert asyncio.run(any_net.sync())["ok"]
    none = CloudSync(tmp_path / "t.db", cfg(sb, ssids=["*"]), ssid=lambda: None, network=lambda: False)
    assert not asyncio.run(none.sync())["ok"]


def test_off_when_not_set_up(tmp_path):
    c = CloudSync(tmp_path / "t.db", Config())
    assert asyncio.run(c.sync()) == {"ok": False, "error": "cloud sync isn't set up (sudo glassdash-cloud setup)"}
    asyncio.run(c.run(asyncio.Event()))  # returns at once
    assert not (tmp_path / "t.db").exists()


def test_bad_password_reports_error(sb, tmp_path):
    seed(tmp_path / "t.db")
    r = asyncio.run(CloudSync(tmp_path / "t.db", cfg(sb, password="nope"), ssid=lambda: "HomeNet").sync())
    assert not r["ok"] and "sign-in failed" in r["error"]


def test_no_tracks_option(sb, tmp_path):
    seed(tmp_path / "t.db")
    asyncio.run(CloudSync(tmp_path / "t.db", cfg(sb, tracks=False), ssid=lambda: "HomeNet").sync())
    assert len(sb.tables["trips"]) == 3 and not sb.tables["trip_tracks"]


def test_snapshot_changes_and_rate_limit(sb, tmp_path):
    TripLog(tmp_path / "t.db")
    state = {"v": 1}
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "HomeNet",
                  snapshots=lambda: [Snapshot("maintenance", {"v": state["v"]}),
                                     Snapshot("status", {"v": state["v"]}, min_every_s=900)])
    now = 1_780_000_000.0
    assert c.sync_once(c.snapshots(), [], now) == {"snapshots": 2}
    state["v"] = 2
    assert c.sync_once(c.snapshots(), [], now + 60) == {"snapshots": 1}      # status waits 15 min
    assert c.sync_once(c.snapshots(), [], now + 1000) == {"snapshots": 1}    # now status too
    assert c.sync_once(c.snapshots(), [], now + 2000) == {}


def test_tag_changes_are_new_rows(sb, tmp_path):
    log = seed(tmp_path / "t.db", trips=1)
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "HomeNet")
    asyncio.run(c.sync())
    log.db.execute("insert into trip_tags (trip_id, business, purpose) values (1, 1, 'Client visit')")
    log.db.commit()
    assert asyncio.run(c.sync())["sent"] == {"trip_tags": 1}
    log.db.execute("update trip_tags set purpose='Supplier' where trip_id=1")
    log.db.commit()
    assert asyncio.run(c.sync())["sent"] == {"trip_tags": 1}
    assert sorted(t["purpose"] for t in sb.tables["trip_tags"].values()) == ["Client visit", "Supplier"]


def test_clips_saved_only_settled_and_small(sb, tmp_path):
    TripLog(tmp_path / "t.db")
    d = tmp_path / "saved"
    d.mkdir()
    old, fresh, big = d / "20261201-101500_brake.mp4", d / "20261201-102000_manual.mp4", d / "20261201-103000_manual.mp4"
    old.write_bytes(b"x" * 1000)
    fresh.write_bytes(b"y" * 1000)
    big.write_bytes(b"z" * 3_000_000)
    past = time.time() - 600
    os.utime(old, (past, past))
    os.utime(big, (past, past))
    clips = lambda: [(p.name, p) for p in (old, fresh, big)]  # noqa: E731
    c = CloudSync(tmp_path / "t.db", cfg(sb, clips=True, clip_max_mb=2), clips=clips, ssid=lambda: "HomeNet")
    r = asyncio.run(c.sync())
    assert r["sent"] == {"dashcam_clips": 1}
    assert list(sb.objects) == ["gd/20261201-101500_brake.mp4"] and sb.objects["gd/20261201-101500_brake.mp4"] == b"x" * 1000
    assert c.status()["pending"]["dashcam_clips"] == 2
    # Uploaded but the ledger never heard back: the duplicate answer counts as sent.
    c.ledger.db.execute("delete from cloud_sent where kind='clip'")
    c.ledger.db.commit()
    assert asyncio.run(c.sync())["ok"]
    # Clips off: never uploaded.
    sb.objects.clear()
    c2 = CloudSync(tmp_path / "t2.db", cfg(sb), clips=clips, ssid=lambda: "HomeNet")
    asyncio.run(c2.sync())
    assert not sb.objects


def test_api(sb, tmp_path):
    seed(tmp_path / "t.db")
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: "Elsewhere")
    app = create_app(SignalBus(), trips=TripLog(tmp_path / "t.db"), cloud=c)  # a restart closes the open drive
    with TestClient(app) as client:
        st = client.get("/api/cloud").json()
        assert st["enabled"] and st["pending"]["trips"] == 4 and st["project"] == "127.0.0.1"
        assert "password" not in json.dumps(st) and "pw" not in st.values()
        r = client.post("/api/cloud/sync").json()  # Sync now ignores the network list
        assert r["ok"] and r["sent"]["trips"] == 4
        assert client.get("/api/cloud").json()["sent"]["trips"] == 4
    with TestClient(create_app(SignalBus())) as client:
        assert client.get("/api/cloud").json()["enabled"] is False


def test_current_ssid_parses_nmcli(monkeypatch):
    class R:
        def __init__(self, out):
            self.stdout = out
    outs = iter([R("no:Neighbour:Infra\nyes:My\\:Home:Infra\n")])
    monkeypatch.setattr(cl.subprocess, "run", lambda *a, **k: next(outs))
    assert cl.current_ssid() == "My:Home"


def test_cellular_small_data_only_then_rest_on_wifi(sb, tmp_path):
    seed(tmp_path / "t.db")
    clips_dir = tmp_path / "saved"
    clips_dir.mkdir()
    clip = clips_dir / "20261201-101500_brake.mp4"
    clip.write_bytes(b"x" * 1000)
    os.utime(clip, (time.time() - 600,) * 2)
    net = {"ssid": None, "cell": True}
    c = CloudSync(tmp_path / "t.db", cfg(sb, cell=True, clips=True), clips=lambda: [(clip.name, clip)],
                  ssid=lambda: net["ssid"], cell=lambda: net["cell"])
    r = asyncio.run(c.sync())
    assert r["ok"] and r["via"] == "cell"
    assert r["sent"] == {"fillups": 1, "engine_starts": 1, "trips": 3}  # no tracks, no clips
    st = c.status()
    assert st["via"] == "cell" and 0 < st["cell"]["used_mb"] < 0.1 and st["pending"]["trip_tracks"] == 3
    # Over cellular it doesn't look again for a few minutes.
    assert asyncio.run(c.sync()).get("waiting")
    # Home: WiFi wins (even with the modem still up), and the rest goes.
    net["ssid"] = "HomeNet"
    used = c.cell_used()
    r = asyncio.run(c.sync())
    assert r["via"] == "wifi" and r["sent"] == {"trip_tracks": 3, "dashcam_clips": 1}
    assert c.cell_used() == used  # WiFi isn't counted against the cap


def test_cellular_cap(sb, tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "BATCH", 1)
    seed(tmp_path / "t.db", trips=5)
    c = CloudSync(tmp_path / "t.db", cfg(sb, ssids=[], cell=True, cell_mb=0.05), ssid=lambda: None, cell=lambda: True)
    assert c.cfg.enabled  # cellular alone is enough
    r = asyncio.run(c.sync())
    assert not r["ok"] and "cap" in r["error"]
    sent = len(sb.tables["trips"]) + len(sb.tables["fillups"]) + len(sb.tables["engine_starts"])
    assert 0 < sent < 7
    assert c.cell_used() <= 50_000
    # Next month the cap starts over.
    nxt = time.time() + 32 * 86400
    assert c.cell_used(nxt) == 0
    counts = c.sync_once([], [], nxt, mode="cell")
    assert sum(counts.values()) > 0


def test_cellular_off_means_wifi_only(sb, tmp_path):
    seed(tmp_path / "t.db")
    c = CloudSync(tmp_path / "t.db", cfg(sb), ssid=lambda: None, cell=lambda: True)
    assert not asyncio.run(c.sync())["ok"] and not sb.tables["trips"]


def test_cell_up_parses_nmcli(monkeypatch):
    class R:
        def __init__(self, out):
            self.stdout = out
    monkeypatch.setattr(cl.subprocess, "run", lambda *a, **k: R("wifi:connected\ngsm:connected\nloopback:connected (externally)\n"))
    assert cl.cell_up()
    monkeypatch.setattr(cl.subprocess, "run", lambda *a, **k: R("wifi:connected\ngsm:disconnected\n"))
    assert not cl.cell_up()
