import asyncio
import os
import shutil
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from dashd import dashcam as dc
from dashd.bus import SignalBus
from dashd.dashcam import BrakeDetector, Dashcam
from dashd.server import create_app
from dashd.settings import Settings


def clip(d, name, size=1000, mtime=None):
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(b"\0" * size)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


class Running:
    """Stands in for the recorder process."""
    returncode = None
    pid = -1


def make(tmp_path, **settings):
    s = Settings(tmp_path / "s.json")
    s.update({"dashcam": True, **settings})
    cam = Dashcam(SignalBus(), s, tmp_path / "cam")
    return cam


def test_brake_detector():
    b = BrakeDetector()
    t, v = 0.0, 80.0
    hits = []
    for _ in range(10):  # steady 80 km/h
        hits.append(b.feed(t, v, 0.45)); t += 0.2
    for _ in range(10):  # 80 -> 60 km/h in 2 s: about 0.28 g, normal braking
        v -= 2; hits.append(b.feed(t, v, 0.45)); t += 0.2
    assert not any(hits)
    for _ in range(10):  # 60 -> 20 km/h in 2 s: about 0.57 g, hard stop
        v -= 4; hits.append(b.feed(t, v, 0.45)); t += 0.2
    found = [h for h in hits if h]
    assert len(found) == 1 and 0.45 <= found[0] < 0.7  # once, not on every sample


def test_brake_ignored_at_low_speed():
    b = BrakeDetector()
    t, v = 0.0, 15.0
    for _ in range(10):
        assert b.feed(t, v, 0.3) is None
        v = max(0, v - 3); t += 0.2


def test_save_keeps_current_and_previous(tmp_path):
    cam = make(tmp_path)
    cam.proc = Running()
    now = 10_000.0
    clip(cam.loop_dir, "20261201-100000.mp4", mtime=now - 120)
    clip(cam.loop_dir, "20261201-100100.mp4", mtime=now - 60)
    clip(cam.loop_dir, "20261201-100200.mp4", mtime=now)
    cam._watch_new(now - 10)  # current clip started 10 s ago
    assert cam.save("brake", now)["ok"]
    assert sorted(p.name for p in cam.saved_dir.iterdir()) == ["20261201-100100_brake.mp4", "20261201-100200_brake.mp4"]
    assert [p.name for p in cam.loop_dir.iterdir()] == ["20261201-100000.mp4"]
    assert cam._save_next is None  # 50 s of this clip still to come: enough after the event


def test_save_late_in_clip_keeps_the_next_one(tmp_path):
    cam = make(tmp_path)
    cam.proc = Running()
    clip(cam.loop_dir, "20261201-100000.mp4", mtime=100)
    cam._watch_new(100.0)
    cam.save("manual", 150.0)  # 50 s into the clip: only 10 s left
    assert cam._save_next == "manual"
    clip(cam.loop_dir, "20261201-100100.mp4", mtime=160)
    cam._watch_new(160.0)
    assert sorted(p.name for p in cam.saved_dir.iterdir()) == ["20261201-100000_manual.mp4", "20261201-100100_manual.mp4"]
    clip(cam.loop_dir, "20261201-100200.mp4", mtime=220)
    cam._watch_new(220.0)
    assert (cam.loop_dir / "20261201-100200.mp4").exists()  # and only that one


def test_save_when_not_recording(tmp_path):
    assert make(tmp_path).save()["ok"] is False


def test_prune_deletes_oldest_loop_clips_only(tmp_path):
    cam = make(tmp_path, dashcam_cap_gb=2)
    gb = 1024**3
    # Sparse files: big on paper, nothing on disk.
    for i, name in enumerate(["20261201-100000.mp4", "20261201-100100.mp4", "20261201-100200.mp4"]):
        p = clip(cam.loop_dir, name, size=0)
        os.truncate(p, gb)
        os.utime(p, (1000 + i, 1000 + i))
    clip(cam.saved_dir, "20261101-090000_brake.mp4", size=0)
    os.truncate(cam.saved_dir / "20261101-090000_brake.mp4", 5 * gb)
    cam.prune()
    assert sorted(p.name for p in cam.loop_dir.iterdir()) == ["20261201-100100.mp4", "20261201-100200.mp4"]
    assert (cam.saved_dir / "20261101-090000_brake.mp4").exists()


def test_clip_names_are_checked(tmp_path):
    cam = make(tmp_path)
    clip(cam.loop_dir, "20261201-100000.mp4")
    assert cam.clip_path("loop", "20261201-100000.mp4") is not None
    for kind, name in [("loop", "../s.json"), ("other", "20261201-100000.mp4"), ("loop", "x.mp4"), ("saved", "20261201-100000.mp4")]:
        assert cam.clip_path(kind, name) is None


def test_api(tmp_path):
    cam = make(tmp_path)
    clip(cam.loop_dir, "20261201-100000.mp4", size=5000)
    clip(cam.loop_dir, "20261201-100100.mp4", size=5000)
    client = TestClient(create_app(SignalBus(), settings=cam.settings, dashcam=cam))
    assert client.get("/api/dashcam").json()["loop"]["count"] == 2
    names = [c["name"] for c in client.get("/api/dashcam/clips").json()]
    assert names == ["20261201-100100.mp4", "20261201-100000.mp4"]  # newest first
    r = client.get("/api/dashcam/clips/loop/20261201-100000.mp4", headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-type"] == "video/mp4"
    r = client.get("/api/dashcam/clips/loop/20261201-100000.mp4?download=true")
    assert "attachment" in r.headers["content-disposition"]
    assert client.get("/api/dashcam/clips/loop/..%2Fs.json").status_code == 404
    assert client.post("/api/dashcam/clips/loop/20261201-100000.mp4/keep").json() == {"ok": True}
    assert (cam.saved_dir / "20261201-100000_kept.mp4").exists()
    assert client.delete("/api/dashcam/clips/saved/20261201-100000_kept.mp4").json() == {"ok": True}
    assert client.post("/api/dashcam/save").json()["ok"] is False  # not recording


def test_api_without_dashcam():
    client = TestClient(create_app(SignalBus()))
    assert client.get("/api/dashcam").json()["enabled"] is False
    assert client.get("/api/dashcam/clips").status_code == 503


def test_no_camera_software(tmp_path, monkeypatch):
    monkeypatch.delenv("GLASSDASH_FAKE_CAMERA", raising=False)
    monkeypatch.setattr(dc.shutil, "which", lambda tool: None)
    cam = make(tmp_path)
    asyncio.run(cam.tick(1000.0))
    assert cam.camera is False and "rpicam-vid is not installed" in cam.error
    assert not cam.recording and "Not recording" in cam.status()["summary"]


def _has_x264() -> bool:
    if not shutil.which("ffmpeg"):
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return "libx264" in out


@pytest.mark.skipif(not _has_x264(), reason="needs ffmpeg with libx264")
def test_pipeline_records_playable_clips(tmp_path, monkeypatch):
    """The real ffmpeg segmenter, fed by a test pattern instead of the camera."""
    monkeypatch.setenv("GLASSDASH_FAKE_CAMERA", "1")
    monkeypatch.setattr(dc, "SEGMENT_S", 2)
    cam = make(tmp_path, dashcam_quality="720p")

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(cam.run(stop))
        await asyncio.sleep(7)
        assert cam.recording, cam.error
        cam.save("manual")
        await asyncio.sleep(1)
        stop.set()
        await task

    asyncio.run(go())
    assert not cam.recording
    loop = sorted(cam.loop_dir.glob("*.mp4"))
    saved = sorted(cam.saved_dir.glob("*.mp4"))
    assert len(loop) >= 1 and len(saved) == 2
    for p in loop + saved:
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                               capture_output=True, text=True)
        assert probe.returncode == 0 and float(probe.stdout.strip() or 0) > 0.5, (p.name, probe.stderr)
