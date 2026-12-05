"""Engine and transmission health trends, with early warnings when something drifts.

Each drive gets a handful of numbers, taken only in conditions that compare well from one
drive to the next (engine warm, at cruise, and for the transmission, the same engine-load
band, measured as degrees above the outside air). Each is compared with the truck's own
baseline: the median of its recent drives, with a band of max(min_change, 3 x the spread).

Status per measure:
  learning  fewer than BASELINE_MIN drives so far
  ok        inside the band
  watch     the last drive was outside the band on the bad side, or past a fixed limit
  drifting  the last two drives were, or the current drive has been over its last five minutes

Drifting measures go to the dash as early-warning alerts (sig.health).

Cranking: from key-on until the engine has run a few seconds, battery voltage is polled about
10 times a second (Mode 01 PID 42) to catch the dip while the starter turns. Each start is logged
with the resting voltage before it, the lowest voltage during it, and on the Pi the under-voltage
flags from `vcgencmd get_throttled` (whether the Pi's own 5 V supply sagged).

Misfires: Mode 06 misfire monitor results (OBDMIDs A2-A9, cylinders 1-8; TID 0C this driving cycle,
TID 0B the average of recent cycles), read once a minute while running. Standard SAE J1979, but
not yet checked on the truck: if the ECM doesn't answer Mode 06, the Health page says so.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import shutil
import sqlite3
import statistics
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field

from .bus import SignalBus

log = logging.getLogger(__name__)

TICK_S = 1.0
CHECKPOINT_S = 30.0
BASELINE_MIN = 5          # drives before a measure has a baseline
BASELINE_MAX = 20         # newest drives the baseline uses
RECENT_SKIP = 2           # once there are enough, the newest drives stay out of the baseline, so a slow creep shows
MIN_SAMPLES = 60          # seconds of qualifying data for a drive to count for a measure
LIVE_WINDOW_S = 300       # the current drive is judged on its last five minutes...
LIVE_MIN_S = 60           # ...once it has at least one minute of qualifying data in them (load bands come and go)
WARM_COOLANT = 80.0
WARMED_UP_S = 300.0       # the transmission takes a while longer than the coolant...
WARM_TRANS = 70.0         # ...unless it's already warm (a short stop)
CRUISE_KMH = 40.0
MISFIRE_EVERY_S = 60.0
RUNNING_RPM = 300.0
CRANK_SETTLE_S = 3.0      # running this long ends a start
LOAD_BANDS = (("light", 0, 35), ("medium", 35, 55), ("heavy", 55, 101))
ECM = 0x7E0
CYLINDERS = 8

SCHEMA = """
create table if not exists trip_health (
  trip_id integer primary key,
  ts real not null,
  vals text not null default '{}',
  misfire text
);
create table if not exists crank_log (
  id integer primary key,
  ts real not null,
  trip_id integer,
  rest_v real,
  min_v real,
  crank_s real,
  throttled integer
);
"""


@dataclass(frozen=True)
class Measure:
    id: str
    label: str
    unit: str
    bad: str               # which way is bad: up, down, both
    min_change: float      # smallest change worth a warning, whatever the spread
    group: str
    limit: tuple[float | None, float | None] = (None, None)  # fixed lo/hi: past it is "watch" even without a baseline
    note: str = ""
    pid_unverified: bool = False
    decimals: int = 0


TRANS_NOTE = ("Transmission temperature above outside air, at cruise once warmed up, at this engine load. "
              "Creeping up for the same load points to old fluid, a clogged cooler or slipping. "
              "GM PID 22 1940, unverified.")
MEASURES = [
    *[Measure(f"trans_{b}", f"Trans temp above air, {b} load", "°C", "up", 6.0, "Transmission",
              note=TRANS_NOTE, pid_unverified=True) for b, _, _ in LOAD_BANDS],
    Measure("coolant", "Coolant at cruise", "°C", "up", 4.0, "Engine",
            note="Engine warm and at cruise. The thermostat holds this steady; a rise points to the cooling system."),
    Measure("trim_b1", "Fuel trim, bank 1", "%", "both", 4.0, "Engine", limit=(-10, 10), decimals=1,
            note="Short + long term, engine warm. Positive = the ECM adding fuel (lean: vacuum leak, weak pump, "
                 "dirty MAF); negative = taking it away (rich). Within ±10% is normal."),
    Measure("trim_b2", "Fuel trim, bank 2", "%", "both", 4.0, "Engine", limit=(-10, 10), decimals=1,
            note="As bank 1. One bank off on its own points to that side (intake gasket, injector, O2 sensor)."),
    Measure("misfire_rate", "Misfires", "per 10 min", "up", 10.0, "Engine", decimals=1,
            note="Mode 06 counts for this driving cycle, all cylinders, per 10 minutes running. "
                 "Standard OBD, but not yet checked on this truck."),
    Measure("volts_run", "Charging voltage", "V", "both", 0.4, "Battery", limit=(13.0, 15.0), decimals=2,
            note="Average with the engine running. GM varies charging voltage on purpose to save fuel, "
                 "so this is a loose check."),
    Measure("rest_v", "Battery before start", "V", "down", 0.25, "Battery", limit=(12.2, None), decimals=2,
            note="Key on, engine off, just before cranking. A healthy, charged battery reads 12.4-12.7 V."),
    Measure("crank_v", "Lowest while cranking", "V", "down", 0.5, "Battery", limit=(9.6, None), decimals=2,
            note="A healthy battery stays above about 9.6 V while the starter turns. A falling trend is a "
                 "battery (or cable) on its way out; below 8-9 V the Pi may reboot."),
]
BY_ID = {m.id: m for m in MEASURES}


def load_band(load: float) -> str:
    for name, lo, hi in LOAD_BANDS:
        if lo <= load < hi:
            return name
    return LOAD_BANDS[-1][0]


def baseline(values: list[float], m: Measure) -> dict | None:
    """Median and band of past drives, or None until there are BASELINE_MIN."""
    base = values[:-RECENT_SKIP] if len(values) >= BASELINE_MIN + RECENT_SKIP else values
    base = base[-BASELINE_MAX:]
    if len(base) < BASELINE_MIN:
        return None
    med = statistics.median(base)
    mad = statistics.median(abs(v - med) for v in base) * 1.4826  # ~ standard deviation, ignoring outliers
    half = max(m.min_change, 3 * mad)
    return {"median": round(med, 2), "lo": round(med - half, 2), "hi": round(med + half, 2), "n": len(base)}


def off_side(m: Measure, value: float, base: dict | None) -> str | None:
    """'high' / 'low' if value is outside the baseline band on a side that matters for m."""
    if base is None:
        return None
    if value > base["hi"] and m.bad in ("up", "both"):
        return "high"
    if value < base["lo"] and m.bad in ("down", "both"):
        return "low"
    return None


def past_limit(m: Measure, value: float) -> str | None:
    lo, hi = m.limit
    if lo is not None and value < lo:
        return "low"
    if hi is not None and value > hi:
        return "high"
    return None


def _fmt(m: Measure, v: float) -> str:
    return f"{v:.{m.decimals}f}"


def assess(m: Measure, past: list[float], live: float | None) -> dict:
    """Status of one measure from finished drives (oldest first) and the current drive's recent value."""
    base = baseline(past, m)
    last = past[-1] if past else None
    out = {"status": "learning" if base is None else "ok", "why": "", "baseline": base, "last": last, "live": live}
    word = {"high": "higher", "low": "lower"}
    if live is not None and (side := off_side(m, live, base)):
        out.update(status="drifting", side=side,
                   why=f"{_fmt(m, abs(live - base['median']))} {m.unit} {word[side]} than usual this drive")
    elif len(past) >= 2 and (s1 := off_side(m, past[-1], baseline(past[:-1], m))) and \
            s1 == off_side(m, past[-2], baseline(past[:-2], m)):
        out.update(status="drifting", side=s1, why=f"{word[s1]} than usual on the last two drives")
    elif last is not None and (side := off_side(m, last, baseline(past[:-1], m))):
        out.update(status="watch", side=side, why=f"{word[side]} than usual on the last drive")
    for v, when in ((live, "this drive"), (last, "on the last drive")):
        if v is not None and (side := past_limit(m, v)):
            if out["status"] in ("ok", "learning"):
                out.update(status="watch", side=side)
            out["limit_hit"] = True
            lim = m.limit[0] if side == "low" else m.limit[1]
            out["why"] = (f"{out['why']}, past the {lim:g} {m.unit} limit" if out["why"] else
                          f"{_fmt(m, v)} {m.unit} {when}, past the {lim:g} {m.unit} limit")
            break
    return out


def parse_mode06(body: bytes | None) -> list[tuple[int, int, int, int]]:
    """Mode 06 (CAN) reply into (obdmid, tid, uasid, value) records. Each record is 9 bytes."""
    if not body or body[0] != 0x46:
        return []
    recs = []
    for i in range(1, len(body) - 8, 9):
        r = body[i:i + 9]
        recs.append((r[0], r[1], r[2], int.from_bytes(r[3:5], "big")))
    return recs


def supported_mids(body: bytes | None, base: int = 0xA0) -> set[int]:
    """Bitmap reply to 06 A0 (or 00, 20...): which of the next 32 OBDMIDs answer."""
    if not body or len(body) < 6 or body[0] != 0x46 or body[1] != base:
        return set()
    bits = int.from_bytes(body[2:6], "big")
    return {base + 1 + i for i in range(32) if bits & (1 << (31 - i))}


async def read_misfires(request) -> dict | None:
    """Per-cylinder misfire counts via Mode 06, or None if the ECM doesn't support it.

    `request(ecu, payload, timeout)` is Poller.request.
    """
    mids = supported_mids(await request(ECM, bytes([0x06, 0xA0]), 0.5))
    cyl_mids = [0xA2 + i for i in range(CYLINDERS) if 0xA2 + i in mids]
    if not cyl_mids:
        return None
    current, avg = {}, {}
    for mid in cyl_mids:
        for omid, tid, uas, value in parse_mode06(await request(ECM, bytes([0x06, mid]), 1.0)):
            if omid != mid:
                continue
            cyl = str(mid - 0xA1)
            if tid == 0x0C:
                current[cyl] = value
            elif tid == 0x0B:
                avg[cyl] = value
    return {"current": current, "avg": avg} if current else None


def read_throttled() -> int | None:
    """The Pi's `vcgencmd get_throttled` flags (bit 0 under-voltage now, bit 16 since boot); None off a Pi."""
    if shutil.which("vcgencmd") is None:
        return None
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
        return int(out.strip().split("=")[1], 16)
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


class HealthLog:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.executescript(SCHEMA)
        self.db.commit()

    def save_drive(self, trip_id: int, ts: float, vals: dict, misfire: dict | None) -> None:
        self.db.execute(
            "insert into trip_health (trip_id, ts, vals, misfire) values (?,?,?,?) on conflict(trip_id) do update "
            "set vals=excluded.vals, misfire=coalesce(excluded.misfire, trip_health.misfire)",
            (trip_id, ts, json.dumps(vals), json.dumps(misfire) if misfire else None))
        self.db.commit()

    def drives(self, limit: int = 60) -> list[dict]:
        """Drives with health numbers, oldest first. Ones deleted from the trip log drop out too."""
        rows = self.db.execute(
            "select h.* from trip_health h join trips t on t.id = h.trip_id order by h.ts desc limit ?", (limit,))
        out = [{"trip_id": r["trip_id"], "ts": r["ts"], "vals": json.loads(r["vals"]),
                "misfire": json.loads(r["misfire"]) if r["misfire"] else None} for r in rows]
        return out[::-1]

    def add_crank(self, ts: float, trip_id: int | None, rest_v: float | None, min_v: float | None,
                  crank_s: float | None, throttled: int | None) -> None:
        self.db.execute("insert into crank_log (ts, trip_id, rest_v, min_v, crank_s, throttled) values (?,?,?,?,?,?)",
                        (ts, trip_id, rest_v, min_v, crank_s, throttled))
        self.db.commit()

    def cranks(self, limit: int = 20) -> list[dict]:
        rows = self.db.execute("select * from crank_log order by ts desc limit ?", (limit,))
        return [{k: r[k] for k in ("ts", "trip_id", "rest_v", "min_v", "crank_s", "throttled")} for r in rows]


@dataclass
class Crank:
    """One engine start, from key-on (ECM answering, engine stopped) to running for CRANK_SETTLE_S."""
    keyon_ts: float
    rest: list = field(default_factory=list)
    min_v: float | None = None
    crank_ts: float | None = None
    run_ts: float | None = None


class HealthRecorder:
    def __init__(self, sig: SignalBus, log: HealthLog, request=None, throttled=read_throttled):
        self.sig = sig
        self.log = log
        self.request = request  # Poller.request, for fast voltage polls and Mode 06; None in plain unit tests
        self.throttled = throttled
        self.trip_id: int | None = None
        self.trip_start = 0.0
        self.sums: dict[str, list[float]] = {}
        self.windows: dict[str, deque] = {}
        self.misfire: dict | None = None
        self.misfire_run_s = 0.0
        self.run_s = 0.0
        self.crank: Crank | None = None
        self.pending_crank: dict | None = None  # values of the start that began this drive
        self._last_v_ts = 0.0
        self._last_save = 0.0
        self._last_misfire = 0.0
        self._last_tick: float | None = None
        self._history: list[dict] | None = None

    # ---- signals ----

    def _fresh(self, name: str, now: float) -> float | None:
        r = self.sig.signals.get(name)
        return None if r is None or self.sig.is_stale(r, now) else r.value

    def _add(self, key: str, value: float, now: float) -> None:
        s = self.sums.setdefault(key, [0.0, 0])
        s[0] += value
        s[1] += 1
        w = self.windows.setdefault(key, deque())
        w.append((now, value))
        while w and w[0][0] < now - LIVE_WINDOW_S:
            w.popleft()

    def drive_values(self) -> dict:
        vals = {k: round(s / n, 3) for k, (s, n) in self.sums.items() if n >= MIN_SAMPLES}
        if self.misfire and self.misfire_run_s >= 120:
            vals["misfire_rate"] = round(sum(self.misfire["current"].values()) / (self.misfire_run_s / 600), 2)
        if self.pending_crank:
            for k in ("rest_v", "crank_v"):
                if self.pending_crank.get(k) is not None:
                    vals[k] = self.pending_crank[k]
        return vals

    def live_values(self, now: float) -> dict:
        out = {k: sum(v for _, v in w) / len(w) for k, w in self.windows.items()
               if len(w) >= LIVE_MIN_S / TICK_S and w[-1][0] >= now - 60}
        if self.misfire and self.misfire_run_s >= 120:
            out["misfire_rate"] = sum(self.misfire["current"].values()) / (self.misfire_run_s / 600)
        return out

    # ---- cranking ----

    def _crank_tick(self, now: float, rpm: float | None, volts: float | None) -> None:
        awake = volts is not None or rpm is not None
        c = self.crank
        if c is None:
            if awake and rpm is not None and rpm < 50:  # modules awake, engine stopped: key-on
                self.crank = c = Crank(now)
            else:
                return
        if not awake and now - c.keyon_ts > 2:
            if c.crank_ts is not None:
                self._finish_crank(now)  # stalled: still a start worth logging
            self.crank = None
            return
        if volts is not None:
            if c.crank_ts is None and (rpm is None or rpm < 50):
                c.rest.append(volts)
                del c.rest[:-50]
                if len(c.rest) > 3 and volts < statistics.median(c.rest[:-1]) - 1.0:
                    c.crank_ts = now  # voltage fell away: the starter is turning
                    c.rest.pop()
            if c.crank_ts is not None or (rpm is not None and rpm >= 50):
                c.min_v = volts if c.min_v is None else min(c.min_v, volts)
        if c.crank_ts is None and rpm is not None and rpm >= 50:
            c.crank_ts = now
        if rpm is not None and rpm > RUNNING_RPM:
            if c.crank_ts is None:
                c.crank_ts = now
            c.run_ts = c.run_ts or now
            if now - c.run_ts >= CRANK_SETTLE_S:
                self._finish_crank(now)
        elif c.run_ts is not None:
            c.run_ts = None

    def _finish_crank(self, now: float) -> None:
        c, self.crank = self.crank, None
        rest = round(statistics.median(c.rest), 2) if c.rest else None
        min_v = round(c.min_v, 2) if c.min_v is not None else None
        crank_s = round((c.run_ts or now) - c.crank_ts, 1) if c.crank_ts is not None else None
        if rest is None and min_v is None:
            return
        throttled = self.throttled() if self.throttled else None
        self.log.add_crank(now, self.trip_id, rest, min_v, crank_s, throttled)
        self.pending_crank = {"rest_v": rest, "crank_v": min_v}
        self._history = None
        log.info("engine start: %s V resting, %s V lowest while cranking", rest, min_v)

    @property
    def starting(self) -> bool:
        """From key-on until the engine has run a few seconds: time for fast voltage polls.
        A key left on without starting gets a minute of them, then normal polling."""
        c = self.crank
        return c is not None and (c.crank_ts is not None or (self._last_tick or 0) - c.keyon_ts < 60)

    # ---- per drive ----

    def _end_drive(self) -> None:
        if self.trip_id is not None:
            self.log.save_drive(self.trip_id, self.trip_start, self.drive_values(), self.misfire)
        self.trip_id = None
        self.sums, self.windows = {}, {}
        self.misfire, self.misfire_run_s, self.run_s = None, 0.0, 0.0
        self.pending_crank = None
        self._history = None

    def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        dt = 0.0 if self._last_tick is None else min(now - self._last_tick, 5.0)
        self._last_tick = now
        cur = (self.sig.trip or {}).get("current")
        trip_id = cur["id"] if cur else None
        if trip_id != self.trip_id:
            crank = self.pending_crank if self.trip_id is None else None  # a start just before this drive is its start
            self._end_drive()
            self.pending_crank = crank
            if trip_id is not None:
                self.trip_id, self.trip_start = trip_id, cur["start_ts"]
                # A start logged before the drive opened belongs to it.
                self.log.db.execute("update crank_log set trip_id=? where trip_id is null and ts >= ?",
                                    (trip_id, now - 120))
                self.log.db.commit()

        rpm = self._fresh("rpm", now)
        volts = self._fresh("voltage", now)
        self._crank_tick(now, rpm, volts)

        running = rpm is not None and rpm > RUNNING_RPM
        if self.trip_id is not None and running:
            self.run_s += dt
            age = now - self.trip_start
            coolant = self._fresh("coolant", now)
            speed = self._fresh("speed", now)
            warm = coolant is not None and coolant >= WARM_COOLANT
            if warm:
                for bank in ("b1", "b2"):
                    st, lt = self._fresh(f"stft_{bank}", now), self._fresh(f"ltft_{bank}", now)
                    if st is not None and lt is not None:
                        self._add(f"trim_{bank}", st + lt, now)
            trans, air, load = (self._fresh(k, now) for k in ("trans_temp", "ambient_temp", "engine_load"))
            settled = age >= WARMED_UP_S or (trans is not None and trans >= WARM_TRANS)
            if warm and speed is not None and speed >= CRUISE_KMH and settled:
                self._add("coolant", coolant, now)
                if trans is not None and air is not None and load is not None:
                    self._add(f"trans_{load_band(load)}", trans - air, now)
            if volts is not None and age >= 60:  # after the first minute's recharge from the start
                self._add("volts_run", volts, now)
            if self.misfire is not None:
                self.misfire_run_s += dt

        if self.trip_id is not None and now - self._last_save >= CHECKPOINT_S:
            self._last_save = now
            self.log.save_drive(self.trip_id, self.trip_start, self.drive_values(), self.misfire)
        self.sig.health = self.alerts(now)

    async def _fast_volts(self) -> None:
        body = await self.request(ECM, bytes([0x01, 0x42]), 0.15)
        if body and len(body) >= 4 and body[0] == 0x41 and body[1] == 0x42:
            self.sig.set("voltage", (body[2] * 256 + body[3]) / 1000, "V")

    async def _poll_misfires(self, now: float) -> None:
        self._last_misfire = now
        try:
            m = await read_misfires(self.request)
        except Exception as e:  # a confused reply mustn't stop the health monitor
            log.warning("Mode 06 misfire read failed: %s", e)
            m = None
        if m is not None:
            if self.misfire is None:
                self.misfire_run_s = self.run_s  # counts are for the whole driving cycle so far
            self.misfire = {**m, "ts": now}

    async def run(self, stop: asyncio.Event) -> None:
        last = 0.0
        try:
            while not stop.is_set():
                now = time.time()
                if now - last >= TICK_S:
                    last = now
                    self.tick(now)
                    rpm = self._fresh("rpm", now)
                    if (self.request and self.trip_id is not None and rpm is not None and rpm > RUNNING_RPM
                            and now - self._last_misfire >= MISFIRE_EVERY_S and now - self.trip_start >= 20):
                        await self._poll_misfires(now)
                if self.request and self.starting:
                    await self._fast_volts()
                    self._crank_tick(time.time(), self._fresh("rpm", time.time()), self._fresh("voltage", time.time()))
                await asyncio.sleep(0.1)
        finally:
            if self.trip_id is not None:
                self.log.save_drive(self.trip_id, self.trip_start, self.drive_values(), self.misfire)

    # ---- reporting ----

    def history(self) -> list[dict]:
        if self._history is None:
            self._history = [d for d in self.log.drives() if d["trip_id"] != self.trip_id]
        return self._history

    def assess_all(self, now: float | None = None) -> list[dict]:
        now = now if now is not None else time.time()
        hist = self.history()
        live = self.live_values(now) if self.trip_id is not None else {}
        cur = self.drive_values() if self.trip_id is not None else {}
        out = []
        for m in MEASURES:
            past = [(d["trip_id"], d["ts"], d["vals"][m.id]) for d in hist if m.id in d["vals"]]
            a = assess(m, [v for _, _, v in past], live.get(m.id))
            if m.id in ("rest_v", "crank_v") and m.id in cur and a["status"] in ("ok", "learning", "watch"):
                # A start is one reading, not a stream: judge this drive's start like a finished drive.
                a2 = assess(m, [v for _, _, v in past] + [cur[m.id]], None)
                if a2["status"] != "ok" or a["status"] == "ok":
                    a = {**a2, "last": a["last"], "why": a2["why"].replace("on the last drive", "at this drive's start")
                         .replace("on the last two drives", "at the last two starts")}
            out.append({"id": m.id, "label": m.label, "unit": m.unit, "group": m.group, "bad": m.bad,
                        "note": m.note, "pid_unverified": m.pid_unverified, "limit": list(m.limit),
                        "decimals": m.decimals, **a, "current": cur.get(m.id),
                        "history": [{"trip_id": t, "ts": ts, "value": v} for t, ts, v in past[-30:]]})
        return out

    def alerts(self, now: float) -> dict:
        items = []
        for a in self.assess_all(now):
            if a["status"] == "drifting" or a.get("limit_hit"):
                items.append({"id": f"health_{a['id']}", "text": f"{a['label']}: {a['why']}. See Health."})
        return {"drifting": items}

    def report(self) -> dict:
        hist = self.history()
        misfire = self.misfire or next((d["misfire"] for d in reversed(hist) if d["misfire"]), None)
        return {
            "measures": self.assess_all(),
            "drives": len(hist),
            "baseline_min": BASELINE_MIN,
            "in_drive": self.trip_id is not None,
            "misfire": misfire,
            "cranks": self.log.cranks(),
        }


def seed_sim_history(db: sqlite3.Connection, drives: int = 14, now: float | None = None) -> int:
    """Simulator only: a few weeks of normal past drives, so baselines exist and drift shows at once.

    Values match the sim truck on a normal day. Writes to the sim's own trip file, never the truck's.
    Does nothing if there are drives with health numbers already.
    """
    hl = HealthLog(db)
    if db.execute("select count(*) from trip_health").fetchone()[0]:
        return 0
    from .score import SCHEMA as SCORE_SCHEMA
    db.executescript(SCORE_SCHEMA)
    rnd = random.Random(2011)
    now = now if now is not None else time.time()
    for i in range(drives):
        start = now - (drives - i) * 1.7 * 86400 + rnd.uniform(-3, 3) * 3600
        km = rnd.uniform(12, 70)
        moving = km / rnd.uniform(55, 80) * 3600
        idle = moving * rnd.uniform(0.04, 0.2)
        cur = db.execute("insert into trips (start_ts, end_ts, last_ts, distance_km, fuel_l, moving_s, idle_s, max_speed)"
                         " values (?,?,?,?,?,?,?,?)", (start, start + moving + idle, start + moving + idle, km,
                                                       km * rnd.uniform(0.15, 0.19), moving, idle, rnd.uniform(90, 108)))
        tid = cur.lastrowid
        vals = {
            "trans_light": rnd.gauss(73.5, 1.0), "trans_medium": rnd.gauss(74.0, 1.2),
            "coolant": rnd.gauss(92.0, 0.4), "trim_b1": rnd.gauss(3.9, 0.6), "trim_b2": rnd.gauss(2.3, 0.6),
            "misfire_rate": abs(rnd.gauss(0.3, 0.3)), "volts_run": rnd.gauss(14.2, 0.04),
            "rest_v": rnd.gauss(12.6, 0.04), "crank_v": rnd.gauss(10.1, 0.12),
        }
        vals = {k: round(v, 2) for k, v in vals.items()}
        hl.save_drive(tid, start, vals, {"current": {str(c): 0 for c in range(1, 9)}, "avg": {str(c): 0 for c in range(1, 9)},
                                         "ts": start})
        hl.add_crank(start - 3, tid, vals["rest_v"], vals["crank_v"], round(rnd.uniform(0.9, 1.4), 1), None)
        db.execute("insert into trip_score (trip_id, harsh_brakes, harsh_accels, long_idles, done) values (?,?,?,?,1)",
                   (tid, rnd.choice([0, 0, 0, 1]), rnd.choice([0, 0, 1]), 0))
    db.commit()
    return drives
