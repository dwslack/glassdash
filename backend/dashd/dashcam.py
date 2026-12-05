"""Dashcam: loop recording from a camera, keeping clips around hard braking.

The video work happens in two child processes, not in Python:

    rpicam-vid (Pi camera, H.264)        ->  ffmpeg (cuts 1-minute MP4 clips, no re-encoding)
    or ffmpeg (USB camera, MJPEG to H.264)

The Pi 5 has no hardware H.264 encoder, so either way the encoding is in software: roughly one CPU
core at 1080p30 (Raspberry Pi's own figures), well under half that at 720p. Clips are fragmented MP4, so a clip
cut short by a power cut still plays up to the last second or so.

Storage (see docs/dashcam.md): clips go to /mnt/dashcam if a USB drive is mounted there, otherwise
DATA/dashcam on the SD card. loop/ holds the rolling recording, capped at dashcam_cap_gb, oldest
deleted first. saved/ holds clips kept on hard braking or by hand; those are never deleted
automatically. Recording stops if free space drops under MIN_FREE_BYTES, so the dash itself (trips,
settings) always has room.

Hard braking comes from OBD vehicle speed: a drop faster than dashcam_brake_g over about a second,
from above 20 km/h. The clip being recorded and the one before are saved (and the next one too if
the event was late in the clip), so there's at least 30 s either side.
"""
from __future__ import annotations

import asyncio
import collections
import glob
import logging
import os
import re
import shlex
import shutil
import signal
import tempfile
import time
from pathlib import Path

from .bus import SignalBus
from .settings import Settings

log = logging.getLogger("dashd.dashcam")

USB_MOUNT = Path("/mnt/dashcam")
SEGMENT_S = 60
MIN_FREE_BYTES = 3 * 1024**3
BRAKE_MIN_KMH = 20.0
BRAKE_WINDOW_S = 1.0
BRAKE_COOLDOWN_S = 30.0
AFTER_EVENT_S = 30.0
RESTART_BACKOFF_S = 10.0
CAMERA_RECHECK_S = 60.0
TICK_S = 1.0
BRAKE_TICK_S = 0.2
G = 9.81
NAME_RE = re.compile(r"^[0-9]{8}-[0-9]{6}(?:_[a-z]+)?\.mp4$")
QUALITY = {  # width, height, bits per second
    "1080p": (1920, 1080, 5_000_000),
    "720p": (1280, 720, 3_000_000),
}
FPS = 30


def pick_dir(data_dir: Path) -> Path:
    """A USB drive mounted at /mnt/dashcam if there is one, else the SD card."""
    return USB_MOUNT if os.path.ismount(USB_MOUNT) else data_dir / "dashcam"


def usb_camera() -> str | None:
    """The first USB (UVC) camera, by its stable name, or None."""
    found = sorted(glob.glob("/dev/v4l/by-id/usb-*-video-index0"))
    return found[0] if found else None


def source_command(quality: str, flip: bool, source: str = "pi") -> str:
    """Shell command that writes raw H.264 to stdout. GLASSDASH_FAKE_CAMERA=1 uses a test pattern
    (needs ffmpeg with libx264), so the whole pipeline can be tried on a laptop or a Pi with no camera."""
    w, h, bps = QUALITY[quality]
    x264 = f"-c:v libx264 -preset veryfast -tune zerolatency -g {FPS} -b:v {bps} -maxrate {bps} -bufsize {bps}"
    if os.environ.get("GLASSDASH_FAKE_CAMERA"):
        return (f"ffmpeg -hide_banner -loglevel error -re -f lavfi -i testsrc2=size={w}x{h}:rate={FPS} "
                f"-c:v libx264 -preset ultrafast -g {FPS} -b:v {bps} -f h264 -")
    if source == "usb":
        dev = shlex.quote(usb_camera() or "/dev/video0")
        vf = " -vf hflip,vflip" if flip else ""
        return (f"ffmpeg -hide_banner -loglevel error -f v4l2 -input_format mjpeg -video_size {w}x{h} "
                f"-framerate {FPS} -i {dev}{vf} {x264} -f h264 -")
    flip_arg = " --rotation 180" if flip else ""
    return (f"rpicam-vid -t 0 -n -v 0 --codec h264 --inline --intra {FPS} --width {w} --height {h} "
            f"--framerate {FPS} -b {bps}{flip_arg} -o -")


def segment_command(loop_dir: Path) -> str:
    """Shell command that cuts stdin's H.264 into 1-minute fragmented MP4 clips in loop_dir."""
    pattern = shlex.quote(str(loop_dir / "%Y%m%d-%H%M%S.mp4"))
    return (f"ffmpeg -hide_banner -loglevel error -f h264 -framerate {FPS} -i - -c copy -f segment "
            f"-segment_time {SEGMENT_S} -reset_timestamps 1 -strftime 1 -segment_format mp4 "
            f"-segment_format_options movflags=+frag_keyframe+empty_moov+default_base_moof {pattern}")


def camera_present(source: str = "pi") -> tuple[bool, str]:
    """(found, why not). Checks the camera software is there."""
    if os.environ.get("GLASSDASH_FAKE_CAMERA"):
        return (True, "") if shutil.which("ffmpeg") else (False, "ffmpeg is not installed")
    for tool in (("ffmpeg",) if source == "usb" else ("rpicam-vid", "ffmpeg")):
        if not shutil.which(tool):
            return False, f"{tool} is not installed (re-run pi/setup.sh)"
    return True, ""


async def list_cameras(source: str = "pi") -> tuple[bool, str]:
    ok, why = camera_present(source)
    if not ok or os.environ.get("GLASSDASH_FAKE_CAMERA"):
        return ok, why
    if source == "usb":
        return (True, "") if usb_camera() else (False, "no USB camera plugged in")
    try:
        p = await asyncio.create_subprocess_exec("rpicam-hello", "--list-cameras", stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), 15)
    except (OSError, asyncio.TimeoutError) as e:
        return False, f"couldn't ask for cameras: {e}"
    text = out.decode(errors="replace")
    if re.search(r"^\s*0\s*:", text, re.M):
        return True, ""
    return False, "no camera found on the camera port"


class BrakeDetector:
    """Hard braking from OBD speed: deceleration over about a second, in g."""

    def __init__(self):
        self.samples: collections.deque[tuple[float, float]] = collections.deque()
        self.last_event = float("-inf")
        self.peak_g = 0.0

    def feed(self, ts: float, kmh: float, threshold_g: float) -> float | None:
        """Returns the deceleration in g when it crosses the threshold (once per cooldown)."""
        if self.samples and ts <= self.samples[-1][0]:
            return None  # same reading again
        self.samples.append((ts, kmh))
        while self.samples and ts - self.samples[0][0] > BRAKE_WINDOW_S * 2:
            self.samples.popleft()
        # The oldest sample at least a window back.
        old = None
        for s in self.samples:
            if ts - s[0] >= BRAKE_WINDOW_S:
                old = s
        if old is None or old[1] < BRAKE_MIN_KMH:
            return None
        g = (old[1] - kmh) / 3.6 / (ts - old[0]) / G
        self.peak_g = max(self.peak_g, g)
        if g >= threshold_g and ts - self.last_event >= BRAKE_COOLDOWN_S:
            self.last_event = ts
            return g
        return None


class Dashcam:
    def __init__(self, sig: SignalBus, settings: Settings, root: Path):
        self.sig = sig
        self.settings = settings
        self.root = root
        self.loop_dir = root / "loop"
        self.saved_dir = root / "saved"
        self.proc: asyncio.subprocess.Process | None = None
        self.proc_quality: tuple | None = None
        self.camera: bool | None = None  # None = not checked yet
        self.error = ""
        self._camera_checked = float("-inf")
        self._next_start = 0.0
        self._seen: dict[str, float] = {}  # loop clip name -> when it first appeared (its start)
        self._save_next: str | None = None  # reason, when the clip after the current one should be kept too
        self.brake = BrakeDetector()
        self.events: list[dict] = []  # recent saves, newest last
        self._stderr = None  # the recorder's messages, in /tmp (RAM on Pi OS), not on the SD card

    # --- files -------------------------------------------------------------------------------
    def _clips(self, d: Path) -> list[Path]:
        try:
            return sorted((p for p in d.iterdir() if NAME_RE.match(p.name)), key=lambda p: (p.stat().st_mtime, p.name))
        except FileNotFoundError:
            return []

    def clip_path(self, kind: str, name: str) -> Path | None:
        if kind not in ("loop", "saved") or not NAME_RE.match(name):
            return None
        p = (self.loop_dir if kind == "loop" else self.saved_dir) / name
        return p if p.is_file() else None

    def clips(self) -> list[dict]:
        out = []
        for kind, d in (("saved", self.saved_dir), ("loop", self.loop_dir)):
            for p in reversed(self._clips(d)):
                st = p.stat()
                reason = p.stem.split("_", 1)[1] if "_" in p.stem else ""
                try:  # the name is when the clip started, in the Pi's local time
                    start = time.mktime(time.strptime(p.stem.split("_")[0], "%Y%m%d-%H%M%S"))
                except ValueError:
                    start = st.st_mtime
                out.append({"kind": kind, "name": p.name, "bytes": st.st_size, "mtime": st.st_mtime, "start_ts": start,
                            "reason": reason, "recording": kind == "loop" and self.recording and p == self._current()})
        return out

    def _current(self) -> Path | None:
        c = self._clips(self.loop_dir)
        return c[-1] if c else None

    def _keep(self, p: Path, reason: str) -> None:
        self.saved_dir.mkdir(parents=True, exist_ok=True)
        dest = self.saved_dir / f"{p.stem.split('_')[0]}_{reason}.mp4"
        try:
            p.rename(dest)  # same filesystem: ffmpeg keeps writing the open file under its new name
        except OSError as e:
            log.warning("couldn't keep %s: %s", p.name, e)

    def keep_loop_clip(self, name: str) -> bool:
        p = self.clip_path("loop", name)
        if p is None:
            return False
        self._keep(p, "kept")
        return True

    def delete(self, kind: str, name: str) -> bool:
        p = self.clip_path(kind, name)
        if p is None or (kind == "loop" and self.recording and p == self._current()):
            return False
        p.unlink()
        return True

    def save(self, reason: str = "manual", now: float | None = None) -> dict:
        """Keep the clip being recorded, the one before, and the next one if we're late in this one."""
        now = now if now is not None else time.time()
        clips = self._clips(self.loop_dir)
        if not self.recording or not clips:
            return {"ok": False, "error": "not recording"}
        cur = clips[-1]
        for p in clips[-2:]:
            self._keep(p, reason)
        started = self._seen.get(cur.name, now)
        if now - started > SEGMENT_S - AFTER_EVENT_S:
            self._save_next = reason
        self.events.append({"ts": now, "reason": reason})
        del self.events[:-20]
        log.info("dashcam: kept clips (%s)", reason)
        return {"ok": True}

    def _watch_new(self, now: float) -> None:
        names = {p.name for p in self._clips(self.loop_dir)}
        new = [n for n in names if n not in self._seen]
        for n in sorted(new):
            self._seen[n] = now
            if self._save_next and self.recording:
                p = self.loop_dir / n
                reason, self._save_next = self._save_next, None
                self._keep(p, reason)
        for n in list(self._seen):
            if n not in names:
                del self._seen[n]

    def prune(self) -> None:
        """Loop over the cap, or the disk nearly full: delete the oldest loop clips."""
        cap = self.settings["dashcam_cap_gb"] * 1024**3
        clips = self._clips(self.loop_dir)
        total = sum(p.stat().st_size for p in clips)
        while len(clips) > 1 and (total > cap or self.free_bytes() < MIN_FREE_BYTES):
            p = clips.pop(0)
            total -= p.stat().st_size
            p.unlink(missing_ok=True)

    def free_bytes(self) -> int:
        try:
            return shutil.disk_usage(self.root if self.root.exists() else self.root.parent).free
        except OSError:
            return 0

    # --- process -----------------------------------------------------------------------------
    @property
    def recording(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _start(self) -> None:
        quality, flip = self.settings["dashcam_quality"], self.settings["dashcam_flip"]
        self.loop_dir.mkdir(parents=True, exist_ok=True)
        src = source_command(quality, flip, self.settings["dashcam_source"])
        cmd = f"set -o pipefail; {src} | {segment_command(self.loop_dir)}"
        log.info("dashcam: recording %s to %s", quality, self.loop_dir)
        if self._stderr is not None:
            self._stderr.close()
        self._stderr = tempfile.TemporaryFile(prefix="glassdash-dashcam-")
        self.proc = await asyncio.create_subprocess_exec("bash", "-c", cmd, stdin=asyncio.subprocess.DEVNULL,
                                                         stdout=asyncio.subprocess.DEVNULL,
                                                         stderr=self._stderr, start_new_session=True)
        self.proc_quality = self._wanted()
        self.error = ""

    async def _stop(self) -> None:
        p, self.proc = self.proc, None
        if p is None or p.returncode is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGINT)  # ffmpeg finishes the clip it's writing on SIGINT
            await asyncio.wait_for(p.wait(), 5)
        except (ProcessLookupError, asyncio.TimeoutError):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await p.wait()

    async def _reap(self, now: float) -> None:
        """The pipeline died by itself: note why and try again later."""
        p, self.proc = self.proc, None
        err = ""
        if self._stderr is not None:
            self._stderr.seek(0)
            err = self._stderr.read()[-4000:].decode(errors="replace").strip()
        self.error = (err.splitlines()[-1] if err else f"recorder stopped (exit {p.returncode})")[:300]
        log.warning("dashcam: %s", self.error)
        self._next_start = now + RESTART_BACKOFF_S
        self.camera = None  # check the camera again before retrying

    def _wanted(self) -> tuple:
        return (self.settings["dashcam_quality"], self.settings["dashcam_flip"], self.settings["dashcam_source"])

    async def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        want = bool(self.settings["dashcam"])
        if self.proc is not None and self.proc.returncode is not None:
            await self._reap(now)
        if not want:
            if self.proc is not None:
                await self._stop()
            return
        if self.camera is not True and now - self._camera_checked >= CAMERA_RECHECK_S:
            self._camera_checked = now
            self.camera, why = await list_cameras(self.settings["dashcam_source"])
            if not self.camera:
                self.error = why
        if not self.camera:
            return
        if self.recording and self.proc_quality != self._wanted():
            await self._stop()  # settings changed: restart with the new ones
            self.camera = None
            self._camera_checked = float("-inf")
            return
        if not self.recording and now >= self._next_start:
            if self.free_bytes() < MIN_FREE_BYTES:
                self.prune()
            if self.free_bytes() < MIN_FREE_BYTES:
                self.error = "disk nearly full: delete some saved clips"
                self._next_start = now + CAMERA_RECHECK_S
                return
            await self._start()
        self._watch_new(now)
        self.prune()

    def _check_brake(self, now: float) -> None:
        r = self.sig.signals.get("speed")
        if r is None or self.sig.is_stale(r, now):
            return
        g = self.brake.feed(r.ts, r.value, self.settings["dashcam_brake_g"])
        if g is not None and self.recording:
            log.info("dashcam: hard braking %.2f g", g)
            self.save("brake", now)

    def status(self) -> dict:
        loop = self._clips(self.loop_dir)
        saved = self._clips(self.saved_dir)
        lb = sum(p.stat().st_size for p in loop)
        sb = sum(p.stat().st_size for p in saved)
        on = bool(self.settings["dashcam"])
        if not on:
            summary = "Off."
        elif self.recording:
            where = "USB drive" if self.root == USB_MOUNT else "SD card"
            summary = (f"Recording {self.settings['dashcam_quality']} to the {where}. Loop {lb / 1024**3:.1f} of "
                       f"{self.settings['dashcam_cap_gb']} GB, {len(saved)} saved clip{'s' if len(saved) != 1 else ''}.")
        else:
            summary = f"Not recording: {self.error or 'starting'}."
        return {"enabled": on, "recording": self.recording, "camera": self.camera, "error": self.error,
                "dir": str(self.root), "usb": self.root == USB_MOUNT,
                "loop": {"count": len(loop), "bytes": lb}, "saved": {"count": len(saved), "bytes": sb},
                "free_bytes": self.free_bytes(), "events": self.events[-5:], "summary": summary}

    async def run(self, stop: asyncio.Event) -> None:
        last_tick = float("-inf")
        try:
            while not stop.is_set():
                now = time.time()
                try:
                    if now - last_tick >= TICK_S:
                        last_tick = now
                        await self.tick(now)
                    self._check_brake(now)  # more often than tick: OBD speed updates several times a second
                    self.sig.dashcam = {"on": bool(self.settings["dashcam"]), "recording": self.recording,
                                        "saved_ts": self.events[-1]["ts"] if self.events else None}
                except Exception:  # never let the camera take the dash down
                    log.exception("dashcam tick failed")
                try:
                    await asyncio.wait_for(stop.wait(), BRAKE_TICK_S)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self._stop()
