"""Cloud sync: when the Pi is on a WiFi you trust (home, the shop), copy new data to Supabase.

Off unless /etc/glassdash/cloud.env is set up (sudo glassdash-cloud setup, docs/cloud-sync.md).
Nothing is sent while driving on a phone hotspot or USB tether unless you list that network.
With a USB LTE modem and GLASSDASH_CLOUD_CELL=1, the small data also goes up over cellular,
at most every few minutes and under a monthly cap (GLASSDASH_CLOUD_CELL_MB). WiFi wins when both
are up; dashcam clips (and GPS tracks, unless GLASSDASH_CLOUD_CELL_TRACKS=1) wait for WiFi.

What goes up, smallest first, because the Pi only stays on a few minutes after key-off:

  1. snapshots: check-engine codes, maintenance due list + odometer, health trends, last status
  2. fill-ups, service log, engine starts
  3. finished drives, each with its driving score and health numbers; business/personal tags
  4. GPS tracks of those drives (unless GLASSDASH_CLOUD_TRACKS=0)
  5. saved dashcam clips (only if GLASSDASH_CLOUD_CLIPS=1), into the Storage bucket "dashcam"

Every row has a natural key (the device name plus a timestamp), and the Pi keeps a ledger of what
the cloud has accepted (table cloud_sent in trips.db). A cut-off upload resumes on the next sync,
and a row sent twice is ignored by the database, so nothing is duplicated.

The Pi signs in as its own Supabase user, which Row Level Security lets insert and nothing else:
it can't read, change or delete anything already in the cloud. You read the data as a second
user with read-only access (cloud/dashboard.html). See cloud/schema.sql.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

log = logging.getLogger("dashd.cloud")

TICK_S = 30.0            # how often to look for the network and for new data
BATCH = 50               # rows per insert
TIMEOUT_S = 20.0
CLIP_TIMEOUT_S = 300.0
CLIP_SETTLE_S = 120.0    # a saved clip may still be recording; wait until it's this old
STATUS_EVERY_S = 900.0   # the "last status" snapshot at most this often
BUCKET = "dashcam"
REQ_OVERHEAD = 7000      # bytes per request on top of the body: TLS handshake, certificates, headers
CELL_TICK_S = 300.0      # over cellular, look for new data this often (not every 30 s)

LEDGER = """
create table if not exists cloud_sent (kind text not null, key text not null, ts real not null,
  primary key (kind, key));
create table if not exists cloud_meta (key text primary key, value text not null);
"""


@dataclass
class Config:
    url: str = ""
    key: str = ""             # the project's publishable (anon) key: safe on the Pi, RLS does the guarding
    email: str = ""
    password: str = ""
    ssids: list[str] = field(default_factory=list)  # "*" = any network
    clips: bool = False
    tracks: bool = True
    clip_max_mb: float = 45.0
    device: str = ""
    cell: bool = False          # also sync small data over a USB LTE modem
    cell_mb: float = 50.0       # monthly cap for the sync's own use of cellular data
    cell_tracks: bool = False   # GPS tracks over cellular too (about 1 kB per 10 km)

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        g = lambda k, d="": env.get("GLASSDASH_CLOUD_" + k, d).strip()  # noqa: E731
        return cls(url=g("URL").rstrip("/"), key=g("KEY"), email=g("EMAIL"), password=g("PASSWORD"),
                   ssids=[s.strip() for s in g("SSIDS").split(",") if s.strip()],
                   clips=g("CLIPS") == "1", tracks=g("TRACKS", "1") != "0",
                   clip_max_mb=float(g("CLIP_MAX_MB", "45") or 45), device=g("DEVICE") or socket.gethostname(),
                   cell=g("CELL") == "1", cell_mb=float(g("CELL_MB", "50") or 50), cell_tracks=g("CELL_TRACKS") == "1")

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key and self.email and self.password and (self.ssids or self.cell))

    def missing(self) -> list[str]:
        names = {"URL": self.url, "KEY": self.key, "EMAIL": self.email, "PASSWORD": self.password,
                 "SSIDS": self.ssids or self.cell}
        return ["GLASSDASH_CLOUD_" + k for k, v in names.items() if not v]


def current_ssid() -> str | None:
    """The WiFi network the Pi has joined as a client, or None (ethernet, tether, hotspot, nothing)."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,MODE", "dev", "wifi", "list", "--rescan", "no"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            parts = [p.replace("\\:", ":") for p in re.split(r"(?<!\\):", line)]  # -t escapes ':' as '\:'
            if parts[0] == "yes" and len(parts) == 3 and parts[2] != "Ad-Hoc":
                return parts[1] or None
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return subprocess.run(["iwgetid", "-r"], capture_output=True, text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def cell_up() -> bool:
    """A cellular modem (NetworkManager type gsm) is connected."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "TYPE,STATE", "dev"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.split(":")[0] == "gsm" and line.split(":")[1].startswith("connected") for line in out.splitlines() if ":" in line)


def has_network() -> bool:
    """Any default route at all (for SSIDS=*: ethernet on the bench counts)."""
    try:
        return any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])
    except (OSError, IndexError):
        return False


def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat()


class CloudError(Exception):
    pass


class Supabase:
    """Just the three calls the Pi needs, over urllib (no extra packages on the Pi)."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._token = ""
        self._token_until = 0.0
        self.bytes = 0   # estimated bytes on the wire, both ways (for the cellular cap)
        self.budget: float | None = None  # stop before going past this many bytes (cellular)

    def _req(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None,
             timeout: float = TIMEOUT_S, auth: bool = True):
        size = len(body) if isinstance(body, (bytes, bytearray)) else int((headers or {}).get("Content-Length", 0))
        if self.budget is not None and self.bytes + size + REQ_OVERHEAD > self.budget:
            raise CloudError("monthly cellular data cap reached; the rest waits for WiFi")
        self.bytes += size + REQ_OVERHEAD  # TLS handshake + headers, a fresh connection each time
        req = urllib.request.Request(self.cfg.url + path, data=body, method=method)
        req.add_header("apikey", self.cfg.key)
        if auth:
            req.add_header("Authorization", "Bearer " + self.token())
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = r.read()
                self.bytes += len(out)
                return r.status, out
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode(errors="replace")
            return e.code, detail.encode()

    def token(self) -> str:
        if self._token and time.time() < self._token_until:
            return self._token
        body = json.dumps({"email": self.cfg.email, "password": self.cfg.password}).encode()
        status, out = self._req("POST", "/auth/v1/token?grant_type=password", body,
                                {"Content-Type": "application/json"}, auth=False)
        if status != 200:
            raise CloudError(f"sign-in failed ({status}): {out[:200].decode(errors='replace')}")
        data = json.loads(out)
        self._token = data["access_token"]
        self._token_until = time.time() + int(data.get("expires_in", 3600)) - 60
        return self._token

    def insert(self, table: str, rows: list[dict]) -> None:
        """Insert; rows whose key is already there are skipped (needs only INSERT rights)."""
        status, out = self._req("POST", f"/rest/v1/{table}", json.dumps(rows).encode(),
                                {"Content-Type": "application/json",
                                 "Prefer": "resolution=ignore-duplicates,return=minimal"})
        if status not in (200, 201, 204):
            raise CloudError(f"{table}: {status} {out[:200].decode(errors='replace')}")

    def upload(self, path: str, file: Path) -> None:
        size = file.stat().st_size
        with file.open("rb") as f:
            status, out = self._req("POST", f"/storage/v1/object/{BUCKET}/{urllib.parse.quote(path)}", f,
                                    {"Content-Type": "video/mp4", "Content-Length": str(size), "x-upsert": "false"},
                                    timeout=CLIP_TIMEOUT_S)
        text = out[:200].decode(errors="replace")
        if status in (200, 201):
            return
        if status in (400, 409) and ("Duplicate" in text or "already exists" in text):
            return  # sent before, the ledger just didn't hear back
        raise CloudError(f"clip {path}: {status} {text}")


class Ledger:
    def __init__(self, db_path: Path | str):
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(LEDGER)
        self.db.commit()

    def sent(self, kind: str) -> set[str]:
        return {r[0] for r in self.db.execute("select key from cloud_sent where kind=?", (kind,))}

    def mark(self, kind: str, keys: list[str]) -> None:
        now = time.time()
        self.db.executemany("insert or ignore into cloud_sent (kind, key, ts) values (?,?,?)",
                            [(kind, k, now) for k in keys])
        self.db.commit()

    def meta(self, key: str) -> str | None:
        r = self.db.execute("select value from cloud_meta where key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("insert into cloud_meta (key, value) values (?,?) on conflict(key) do update set value=excluded.value",
                        (key, value))
        self.db.commit()

    def has(self, table: str) -> bool:
        return self.db.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone() is not None


def _j(v):
    return json.loads(v) if isinstance(v, str) and v else None


def _key(ts: float) -> str:
    return f"{ts:.3f}"


class Uploads:
    """Reads what's waiting from the local database, in priority order. One instance per sync."""

    def __init__(self, ledger: Ledger, cfg: Config):
        self.l = ledger
        self.cfg = cfg
        self.dev = cfg.device

    def _rows(self, sql: str, args=()) -> list[sqlite3.Row]:
        return list(self.l.db.execute(sql, args))

    def fillups(self) -> list[tuple[str, dict]]:
        if not self.l.has("fillups"):
            return []
        out = []
        for r in self._rows("select * from fillups order by ts"):
            out.append((_key(r["ts"]), {
                "device": self.dev, "ts": iso(r["ts"]), "litres": r["litres"], "price_per_l": r["price_per_l"],
                "full_tank": bool(r["full"]), "odometer_km": r["odometer"], "meter_km": r["meter_km"],
                "cal_used": r["cal_used"], "lat": r["lat"], "lon": r["lon"], "note": r["note"]}))
        return out

    def service(self) -> list[tuple[str, dict]]:
        if not (self.l.has("maint_log") and self.l.has("maint_items")):
            return []
        out = []
        for r in self._rows("select l.*, coalesce(i.name, '?') item from maint_log l left join maint_items i "
                            "on i.id = l.item_id order by l.ts"):
            out.append((f"{_key(r['ts'])}|{r['item']}", {
                "device": self.dev, "ts": iso(r["ts"]), "item": r["item"], "odometer_km": r["odometer"],
                "engine_hours": r["engine_hours"], "cost": r["cost"], "note": r["note"]}))
        return out

    def starts(self) -> list[tuple[str, dict]]:
        if not self.l.has("crank_log"):
            return []
        return [(_key(r["ts"]), {"device": self.dev, "ts": iso(r["ts"]), "rest_v": r["rest_v"], "min_v": r["min_v"],
                                 "crank_s": r["crank_s"], "throttled": r["throttled"]})
                for r in self._rows("select * from crank_log order by ts")]

    def trips(self) -> list[tuple[str, dict]]:
        from .score import score  # the same formula the Trips page shows
        if not self.l.has("trips"):
            return []
        has = {t: self.l.has(t) for t in ("trip_score", "trip_health")}
        out = []
        for r in self._rows("select * from trips where end_ts is not null order by start_ts"):
            km, fuel = r["distance_km"], r["fuel_l"]
            row = {"device": self.dev, "start_ts": iso(r["start_ts"]), "end_ts": iso(r["end_ts"]),
                   "distance_km": round(km, 2), "fuel_l": round(fuel, 2), "moving_s": round(r["moving_s"]),
                   "idle_s": round(r["idle_s"]), "max_speed": round(r["max_speed"], 1), "trailer": r["trailer"],
                   "l_per_100km": round(fuel / km * 100, 1) if km >= 0.5 else None,
                   "score": None, "health": None}
            if has["trip_score"]:
                s = self.l.db.execute("select * from trip_score where trip_id=?", (r["id"],)).fetchone()
                if s is not None:
                    row["score"] = {**score(s["harsh_brakes"], s["harsh_accels"], s["long_idles"], r["idle_s"],
                                            r["moving_s"] + r["idle_s"], km),
                                    "harsh_brakes": s["harsh_brakes"], "harsh_accels": s["harsh_accels"],
                                    "long_idles": s["long_idles"]}
            if has["trip_health"]:
                h = self.l.db.execute("select * from trip_health where trip_id=?", (r["id"],)).fetchone()
                if h is not None:
                    row["health"] = {"vals": _j(h["vals"]), "misfire": _j(h["misfire"])}
            out.append((_key(r["start_ts"]), row))
        return out

    def tracks_(self) -> list[tuple[str, dict]]:
        """GPS tracks go in their own table, so a drive synced over cellular without its track can
        still get the track later on WiFi (the cloud copy can't be updated, only added to)."""
        if not self.l.has("trips"):
            return []
        return [(_key(r["start_ts"]), {"device": self.dev, "start_ts": iso(r["start_ts"]), "track": json.loads(r["track"])})
                for r in self._rows("select start_ts, track from trips where end_ts is not null and track != '[]' "
                                    "order by start_ts")]

    def tags(self) -> list[tuple[str, dict]]:
        """Business/personal tags. They're often set days after the drive, so each change is a new row
        (the cloud can't be updated by the Pi); the newest row per drive wins."""
        if not self.l.has("trip_tags"):
            return []
        out = []
        for r in self._rows("select g.*, t.start_ts from trip_tags g join trips t on t.id = g.trip_id "
                            "where t.end_ts is not null order by t.start_ts"):
            row = {"business": bool(r["business"]), "purpose": r["purpose"],
                   "start_label": r["start_label"], "end_label": r["end_label"]}
            h = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:12]
            out.append((f"{_key(r['start_ts'])}|{h}", {"device": self.dev, "start_ts": iso(r["start_ts"]), "rev": h, **row}))
        return out


@dataclass
class Snapshot:
    kind: str
    data: dict
    min_every_s: float = 0.0


class CloudSync:
    """The background task: watch the network, send what's new, report how it went."""

    def __init__(self, db_path: Path | str, cfg: Config | None = None,
                 snapshots: Callable[[], list[Snapshot]] | None = None,
                 clips: Callable[[], list[tuple[str, Path]]] | None = None,
                 ssid: Callable[[], str | None] = current_ssid, network: Callable[[], bool] = has_network,
                 cell: Callable[[], bool] = cell_up):
        self.cfg = cfg if cfg is not None else Config.from_env()
        self.db_path = db_path
        self.snapshots = snapshots or (lambda: [])
        self.clips = clips or (lambda: [])
        self.ssid = ssid
        self.network = network
        self.cell = cell
        self.client = Supabase(self.cfg)
        self._ledger: Ledger | None = None
        self.state = {"syncing": False, "last_ok_ts": None, "last_try_ts": None, "last_error": "",
                      "sent": {}, "network": None, "allowed": False, "via": None, "last_cell_try": None}
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            self._ledger = Ledger(self.db_path)
        return self._ledger

    def mode(self) -> tuple[str | None, str | None]:
        """("wifi" | "cell" | None, the WiFi name). WiFi wins when both are up."""
        ssid = self.ssid()
        if self.cfg.ssids and ("*" in self.cfg.ssids and self.network() or ssid is not None and ssid in self.cfg.ssids):
            return "wifi", ssid
        if self.cfg.cell and self.cell():
            return "cell", ssid
        return None, ssid

    def allowed(self) -> tuple[bool, str | None]:
        m, ssid = self.mode()
        return m is not None, ssid

    # ---- cellular data use ------------------------------------------------------------------
    @staticmethod
    def _month(now: float) -> str:
        return time.strftime("%Y-%m", time.localtime(now))

    def cell_used(self, now: float | None = None) -> int:
        return int(self.ledger.meta("cell_bytes:" + self._month(now or time.time())) or 0)

    def _add_cell(self, n: int, now: float) -> None:
        self.ledger.set_meta("cell_bytes:" + self._month(now), str(self.cell_used(now) + n))

    # ---- one sync ---------------------------------------------------------------------------
    def _send_rows(self, table: str, kind: str, items: list[tuple[str, dict]], counts: dict) -> None:
        done = self.ledger.sent(kind)
        todo = [(k, row) for k, row in items if k not in done]
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            self.client.insert(table, [row for _, row in part])
            self.ledger.mark(kind, [k for k, _ in part])  # after each batch: a cut-off resumes from here
            counts[table] = counts.get(table, 0) + len(part)

    def _send_snapshots(self, snaps: list[Snapshot], counts: dict, now: float) -> None:
        rows, marks = [], []
        for s in snaps:
            data = json.dumps(s.data, sort_keys=True, default=str)
            h = hashlib.sha256(data.encode()).hexdigest()[:16]
            if self.ledger.meta(f"snap:{s.kind}") == h:
                continue
            last = float(self.ledger.meta(f"snap_ts:{s.kind}") or 0)
            if s.min_every_s and now - last < s.min_every_s:
                continue
            rows.append({"device": self.cfg.device, "kind": s.kind, "ts": iso(now), "data": json.loads(data)})
            marks.append((s.kind, h))
        if rows:
            self.client.insert("snapshots", rows)
            for kind, h in marks:
                self.ledger.set_meta(f"snap:{kind}", h)
                self.ledger.set_meta(f"snap_ts:{kind}", str(now))
            counts["snapshots"] = counts.get("snapshots", 0) + len(rows)

    def _send_clips(self, clips: list[tuple[str, Path]], counts: dict, now: float) -> None:
        done = self.ledger.sent("clip")
        for name, path in clips:
            if name in done:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            if now - st.st_mtime < CLIP_SETTLE_S or st.st_size > self.cfg.clip_max_mb * 1024 * 1024:
                continue
            obj = f"{self.cfg.device}/{name}"
            self.client.upload(obj, path)
            self.client.insert("dashcam_clips", [{"device": self.cfg.device, "name": name, "ts": iso(st.st_mtime),
                                                  "bytes": st.st_size, "path": obj}])
            self.ledger.mark("clip", [name])
            counts["dashcam_clips"] = counts.get("dashcam_clips", 0) + 1

    def sync_once(self, snaps: list[Snapshot], clips: list[tuple[str, Path]], now: float | None = None,
                  mode: str = "wifi") -> dict:
        """Blocking: run in a thread. Returns rows sent per table; raises CloudError/OSError on failure.
        mode "cell": stay under the monthly cap, no clips, tracks only if GLASSDASH_CLOUD_CELL_TRACKS=1."""
        now = now if now is not None else time.time()
        counts: dict[str, int] = {}
        cell = mode == "cell"
        start = self.client.bytes
        self.client.budget = (start + max(0, self.cfg.cell_mb * 1e6 - self.cell_used(now))) if cell else None
        try:
            u = Uploads(self.ledger, self.cfg)
            self._send_snapshots(snaps, counts, now)
            self._send_rows("fillups", "fillup", u.fillups(), counts)
            self._send_rows("service_log", "service", u.service(), counts)
            self._send_rows("engine_starts", "start", u.starts(), counts)
            self._send_rows("trips", "trip", u.trips(), counts)
            self._send_rows("trip_tags", "tag", u.tags(), counts)
            if self.cfg.tracks and (not cell or self.cfg.cell_tracks):
                self._send_rows("trip_tracks", "track", u.tracks_(), counts)
            if self.cfg.clips and not cell:
                self._send_clips(clips, counts, now)
        finally:
            if cell:
                self._add_cell(self.client.bytes - start, now)
            self.client.budget = None
        return counts

    def pending(self) -> dict:
        """How much is waiting (for Settings and selfcheck)."""
        u = Uploads(self.ledger, self.cfg)
        out = {}
        for name, kind, items in (("fillups", "fillup", u.fillups()), ("service_log", "service", u.service()),
                                  ("engine_starts", "start", u.starts()), ("trips", "trip", u.trips()),
                                  ("trip_tags", "tag", u.tags()),
                                  ("trip_tracks", "track", u.tracks_() if self.cfg.tracks else [])):
            done = self.ledger.sent(kind)
            out[name] = sum(k not in done for k, _ in items)
        if self.cfg.clips:
            done = self.ledger.sent("clip")
            out["dashcam_clips"] = sum(n not in done for n, _ in self.clips())
        return out

    async def sync(self, force: bool = False) -> dict:
        """One pass, if allowed (force: ignore the network list, e.g. 'Sync now' on the bench)."""
        if not self.cfg.enabled:
            return {"ok": False, "error": "cloud sync isn't set up (sudo glassdash-cloud setup)"}
        mode, ssid = await asyncio.to_thread(self.mode)
        self.state.update(network=ssid, allowed=mode is not None, via=mode)
        if mode is None and not force:
            return {"ok": False, "error": f"not on a sync network (now: {ssid or 'no WiFi'})"}
        now = time.time()
        if mode == "cell" and not force and now - (self.state.get("last_cell_try") or 0) < CELL_TICK_S:
            return {"ok": True, "sent": {}, "waiting": "cellular: next look in a few minutes"}
        if mode == "cell":
            self.state["last_cell_try"] = now
        async with self._lock:
            snaps = self.snapshots()  # gathered here, on the event loop, where the live objects are
            clips = self.clips() if self.cfg.clips else []
            now = time.time()
            self.state.update(syncing=True, last_try_ts=now)
            try:
                counts = await asyncio.to_thread(self.sync_once, snaps, clips, now, mode or "wifi")
            except (CloudError, OSError, ValueError, KeyError) as e:
                self.state.update(syncing=False, last_error=str(e)[:300])
                log.warning("cloud sync stopped: %s", e)
                return {"ok": False, "error": str(e)[:300]}
            for k, v in counts.items():
                self.state["sent"][k] = self.state["sent"].get(k, 0) + v
            done = time.time()
            self.state.update(syncing=False, last_ok_ts=done, last_error="")
            await asyncio.to_thread(self.ledger.set_meta, "last_ok_ts", str(done))  # survives a restart
            if counts:
                log.info("cloud sync: sent %s", ", ".join(f"{v} {k}" for k, v in counts.items()))
            return {"ok": True, "sent": counts, "via": mode or "forced"}

    def status(self) -> dict:
        out = {"enabled": self.cfg.enabled, "missing": self.cfg.missing() if not self.cfg.enabled else [],
               "networks": self.cfg.ssids, "clips": self.cfg.clips, "tracks": self.cfg.tracks,
               "device": self.cfg.device, "project": urllib.parse.urlparse(self.cfg.url).hostname or "",
               "cell": {"on": self.cfg.cell, "cap_mb": self.cfg.cell_mb, "tracks": self.cfg.cell_tracks}, **self.state}
        if self.cfg.enabled:
            try:
                if out["last_ok_ts"] is None:
                    v = self.ledger.meta("last_ok_ts")
                    out["last_ok_ts"] = float(v) if v else None
                out["pending"] = self.pending()
                if self.cfg.cell:
                    out["cell"]["used_mb"] = round(self.cell_used() / 1e6, 2)
            except sqlite3.Error as e:
                out["pending"] = {"error": str(e)}
        return out

    def nudge(self) -> None:
        """Sync soon (a drive just ended)."""
        self._wake.set()

    async def run(self, stop: asyncio.Event) -> None:
        if not self.cfg.enabled:
            log.info("cloud sync: off")
            return
        log.info("cloud sync: on, to %s when on %s%s", urllib.parse.urlparse(self.cfg.url).hostname,
                 ", ".join(self.cfg.ssids) or "no WiFi", f", and cellular up to {self.cfg.cell_mb:g} MB a month" if self.cfg.cell else "")
        while not stop.is_set():
            try:
                await self.sync()
            except Exception:  # never let sync take the dash down
                log.exception("cloud sync failed")
            self._wake.clear()
            waiters = [asyncio.create_task(stop.wait()), asyncio.create_task(self._wake.wait())]
            await asyncio.wait(waiters, timeout=TICK_S, return_when=asyncio.FIRST_COMPLETED)
            for w in waiters:
                w.cancel()
