"""Remote check-in: the truck's status for a phone away from the truck.

Two parts, both off unless you set them up:

* /api/checkin (JSON) and /checkin.html (a phone-sized page) show where the truck is, battery
  voltage, the last drive and any active problems. Reach them from a phone over Tailscale
  (pi/bin/glassdash-remote), which works only while the Pi is on and has internet.
* Push notifications through ntfy (https://ntfy.sh or your own server), sent when the Pi has
  internet: "Parked" at the end of each drive (where, battery, distance), and when something goes
  wrong while driving (check engine light, not charging, overheating). These stay on the phone
  after the Pi has powered off, which is when you most want to know where the truck is.

The Pi has no battery sensor of its own: voltage is the ECM's reading, so it's only known while the
key is on. "Parked" reports the last reading before key-off.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .bus import SignalBus
from .settings import Settings
from .trips import TripLog

log = logging.getLogger("dashd.checkin")

TICK_S = 1.0
PROBLEM_HOLD_S = 30.0   # a problem must last this long before it's pushed (no blips)
PROBLEM_REPEAT_S = 3600.0  # and then at most once an hour
QUEUE_MAX = 20
QUEUE_TTL_S = 15 * 60   # a message that can't be sent within this is dropped (stale)
RETRY_S = 30.0
SEND_TIMEOUT_S = 10.0


def _fresh(sig: SignalBus, name: str, now: float) -> float | None:
    r = sig.signals.get(name)
    return None if r is None or sig.is_stale(r, now) else r.value


def problems(sig: SignalBus, settings: Settings, now: float | None = None) -> list[dict]:
    """The serious alerts, worked out on the Pi (the dash's own alert list lives in the browser)."""
    now = now if now is not None else time.time()
    out = []
    rpm = _fresh(sig, "rpm", now)
    running = rpm is not None and rpm > 300
    ct = _fresh(sig, "coolant", now)
    if ct is not None and ct >= settings["coolant_bad"]:
        out.append({"id": "coolant", "text": f"Engine overheating: coolant {ct:.0f}°C"})
    tt = _fresh(sig, "trans_temp", now)
    if tt is not None and tt >= settings["trans_bad"]:
        out.append({"id": "trans", "text": f"Transmission overheating: {tt:.0f}°C"})
    v = _fresh(sig, "voltage", now)
    if running and v is not None and v < settings["volts_bad"]:
        out.append({"id": "volts", "text": f"Not charging: {v:.1f} V with the engine running"})
    if sig.mil and sig.mil.get("mil"):
        n = sig.mil.get("count", 0)
        out.append({"id": "mil", "text": f"Check engine light on ({n} code{'' if n == 1 else 's'})"})
    return out


def maps_link(lat: float, lon: float) -> str:
    # OpenStreetMap opens on any phone with no app or account.
    return f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=16/{lat:.5f}/{lon:.5f}"


@dataclass
class Message:
    title: str
    body: str
    tags: str = ""
    priority: int = 3
    click: str = ""
    made: float = field(default_factory=time.time)


class CheckIn:
    """Keeps the last known status and pushes events to ntfy when that's turned on."""

    def __init__(self, sig: SignalBus, trips: TripLog | None, settings: Settings):
        self.sig = sig
        self.trips = trips
        self.settings = settings
        self.last_fix: dict | None = None
        self.last_volts: tuple[float, float] | None = None  # (V, when)
        self._trip_id: int | None = None
        self._problem_since: dict[str, float] = {}
        self._problem_sent: dict[str, float] = {}
        self.queue: list[Message] = []
        self.sent = 0
        self.last_error = ""
        self._next_try = 0.0

    # --- status ------------------------------------------------------------------------------
    def status(self, now: float | None = None) -> dict:
        now = now if now is not None else time.time()
        gps = self.sig.gps if self.sig.gps and self.sig.gps.get("lat") is not None else None
        fix = gps or self.last_fix
        rpm = _fresh(self.sig, "rpm", now)
        trip = self.sig.trip or {}
        last = None
        if self.trips is not None:
            rows = self.trips.list(1)
            if rows:
                last = rows[0]
        return {
            "ts": now,
            "running": rpm is not None and rpm > 300,
            "speed": _fresh(self.sig, "speed", now),
            "location": ({"lat": fix["lat"], "lon": fix["lon"], "ts": fix.get("ts"), "live": fix is gps,
                          "link": maps_link(fix["lat"], fix["lon"])} if fix else None),
            "battery_v": ({"value": round(self.last_volts[0], 1), "ts": self.last_volts[1]}
                          if self.last_volts else None),
            "fuel_level": _fresh(self.sig, "fuel_level", now),
            "range_km": trip.get("range_km"),
            "driving": trip.get("current"),
            "last_trip": last,
            "problems": problems(self.sig, self.settings, now),
            "push": {"on": self.push_on, "queued": len(self.queue), "sent": self.sent, "error": self.last_error},
        }

    # --- events ------------------------------------------------------------------------------
    @property
    def push_on(self) -> bool:
        return bool(self.settings["checkin_push"] and self.settings["checkin_ntfy_url"])

    def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        if self.sig.gps and self.sig.gps.get("lat") is not None:
            self.last_fix = dict(self.sig.gps)
        v = _fresh(self.sig, "voltage", now)
        if v is not None:
            self.last_volts = (v, now)

        cur = (self.sig.trip or {}).get("current")
        cur_id = cur["id"] if cur else None
        if self._trip_id is not None and cur_id != self._trip_id:
            self._parked(self._trip_id, now)
        self._trip_id = cur_id

        active = {p["id"]: p["text"] for p in problems(self.sig, self.settings, now)}
        for pid in list(self._problem_since):
            if pid not in active:
                del self._problem_since[pid]
        for pid, text in active.items():
            since = self._problem_since.setdefault(pid, now)
            if now - since >= PROBLEM_HOLD_S and now - self._problem_sent.get(pid, float("-inf")) >= PROBLEM_REPEAT_S:
                self._problem_sent[pid] = now
                self.push(Message("Truck problem", text + self._where(), tags="warning", priority=4,
                                  click=self._click(), made=now))

    def _where(self) -> str:
        if not self.last_fix or not self.settings["checkin_ntfy_location"]:
            return ""
        return f"\nAt {self.last_fix['lat']:.5f}, {self.last_fix['lon']:.5f}"

    def _click(self) -> str:
        if not self.last_fix or not self.settings["checkin_ntfy_location"]:
            return ""
        return maps_link(self.last_fix["lat"], self.last_fix["lon"])

    def _parked(self, trip_id: int, now: float) -> None:
        trip = None
        if self.trips is not None:
            trip = self.trips.get(trip_id)
        if trip is None:
            return  # dropped as too short (never moved): not worth a message
        lines = [f"Drive: {trip['distance_km']:.1f} km"]
        if self.last_volts:
            lines.append(f"Battery at key-off: {self.last_volts[0]:.1f} V")
        fuel = _fresh(self.sig, "fuel_level", now)
        if fuel is not None:
            lines.append(f"Fuel: {fuel:.0f}%")
        self.push(Message("Truck parked", "\n".join(lines) + self._where(), tags="pickup_truck",
                          priority=2, click=self._click(), made=now))

    def push(self, msg: Message) -> None:
        if not self.push_on:
            return
        self.queue.append(msg)
        del self.queue[:-QUEUE_MAX]
        self._next_try = 0.0

    # --- sending -----------------------------------------------------------------------------
    def _send(self, msg: Message) -> None:
        req = urllib.request.Request(self.settings["checkin_ntfy_url"], data=msg.body.encode(), method="POST")
        req.add_header("Title", msg.title)
        req.add_header("Priority", str(msg.priority))
        if msg.tags:
            req.add_header("Tags", msg.tags)
        if msg.click:
            req.add_header("Click", msg.click)
        token = self.settings["checkin_ntfy_token"]
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(req, timeout=SEND_TIMEOUT_S) as r:
            r.read()

    async def flush(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        self.queue = [m for m in self.queue if now - m.made < QUEUE_TTL_S]
        if not self.queue or now < self._next_try or not self.push_on:
            return
        while self.queue:
            try:
                await asyncio.to_thread(self._send, self.queue[0])
            except (urllib.error.URLError, OSError, ValueError) as e:
                # No internet yet (the usual case in the truck) or a bad URL: keep it and try later.
                self.last_error = str(getattr(e, "reason", e))[:200]
                self._next_try = now + RETRY_S
                return
            self.queue.pop(0)
            self.sent += 1
            self.last_error = ""

    async def test(self) -> dict:
        """Settings › Remote check-in › Send test: sends now and reports the error, if any."""
        if not self.settings["checkin_ntfy_url"]:
            return {"ok": False, "error": "no ntfy topic URL set"}
        try:
            await asyncio.to_thread(self._send, Message("Glass dash test", "Check-in notifications work." + self._where(),
                                                        tags="white_check_mark", click=self._click()))
        except urllib.error.HTTPError as e:
            return {"ok": False, "error": f"ntfy answered {e.code} {e.reason}"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            return {"ok": False, "error": f"couldn't reach ntfy: {getattr(e, 'reason', e)}"}
        return {"ok": True}

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
                await self.flush()
            except Exception:  # never let check-in take the dash down
                log.exception("check-in tick failed")
            try:
                await asyncio.wait_for(stop.wait(), TICK_S)
            except asyncio.TimeoutError:
                pass
