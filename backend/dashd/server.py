"""HTTP + WebSocket server: pushes signal snapshots to the browser UI."""
from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .bus import SignalBus
from .checkin import CheckIn
from .cloud import CloudSync
from .dashcam import Dashcam
from .diag import Diagnostics
from .geo import dist
from .nav.service import NavError, NavService
from .pids import Pid
from .assistant import Assistant
from .learn import Learner, Tap, snippet
from .vehicles import Profile, ProfileError, list_profiles, load_profile
from .settings import Settings, mask
from .sim import scenarios
from .sim.route import Route, list_tracks, track_path
from .health import HealthRecorder
from .score import ScoreLog
from .trips import COUNTERS, TripLog
from . import tow
from .upkeep import Upkeep, router as upkeep_router

PUSH_HZ = 20
mimetypes.add_type("application/manifest+json", ".webmanifest")  # iPad home-screen app manifest


def create_app(
    sig: SignalBus,
    lifespan=None,
    frontend_dist: Path | None = None,
    track: Path | None = None,
    trips: TripLog | None = None,
    diag: Diagnostics | None = None,
    pids: list[Pid] | None = None,
    settings: Settings | None = None,
    map_dir: Path | None = None,
    nav: NavService | None = None,
    profile: Profile | None = None,
    tap: Tap | None = None,
    scores: ScoreLog | None = None,
    health: HealthRecorder | None = None,
    checkin: CheckIn | None = None,
    dashcam: Dashcam | None = None,
    trailers: tow.Trailers | None = None,
    upkeep: Upkeep | None = None,
    cloud: CloudSync | None = None,
) -> FastAPI:
    app = FastAPI(title="dashd", lifespan=lifespan)
    settings = settings or Settings(None)
    app.state.profile = profile
    tap = tap or Tap()
    trailers = trailers or tow.Trailers(None)

    def current_rig() -> dict:
        """The truck from its vehicle profile, plus the trailer picked in Settings (if any)."""
        p = app.state.profile
        return tow.rig(p.dimensions if p is not None else None, trailers.get(settings["trailer"]))
    app.state.rig = current_rig
    if upkeep is None and trips is not None:
        upkeep = Upkeep(sig, trips.db, settings, apply_cal=False)  # tests: no meter task runs
    app.state.upkeep = upkeep
    # Fill-ups, maintenance, trip tags and logbook export (upkeep.py)
    app.include_router(upkeep_router(lambda: app.state.upkeep,
                                     lambda: app.state.profile.name if app.state.profile else ""))

    @app.get("/api/settings")
    def get_settings():
        return mask(settings.values)

    @app.put("/api/settings")
    def put_settings(changes: dict):
        new_profile = None
        if "vehicle" in changes:
            try:
                new_profile = load_profile(str(changes["vehicle"]))
            except ProfileError as e:
                raise HTTPException(422, str(e))
            if new_profile.abstract:
                raise HTTPException(422, f"{new_profile.id} is a base for other profiles; pick a specific vehicle")
        if changes.get("trailer") and trailers.get(str(changes["trailer"])) is None:
            raise HTTPException(422, "no such trailer")
        try:
            out = mask(settings.update(changes))
        except ValueError as e:
            raise HTTPException(422, str(e))
        if new_profile is not None:
            app.state.profile = new_profile
            switch = getattr(app.state, "switch_vehicle", None)
            if switch is not None:
                switch(new_profile)
        return out

    # ---- Towing: trailer profiles and the rig routing plans for ----

    def tow_state() -> dict:
        r = current_rig()
        p = app.state.profile
        return {"trailers": trailers.items, "active": settings["trailer"], "rig": r, "describe": tow.describe(r),
                "truck": p.dimensions if p is not None else {}}

    @app.get("/api/tow")
    def get_tow():
        return tow_state()

    @app.post("/api/trailers")
    def add_trailer(body: dict):
        try:
            item = trailers.add(body)
        except tow.TrailerError as e:
            raise HTTPException(422, str(e))
        return {"trailer": item, **tow_state()}

    @app.put("/api/trailers/{trailer_id}")
    def edit_trailer(trailer_id: str, body: dict):
        try:
            item = trailers.update(trailer_id, body)
        except KeyError:
            raise HTTPException(404, "no such trailer")
        except tow.TrailerError as e:
            raise HTTPException(422, str(e))
        return {"trailer": item, **tow_state()}

    @app.delete("/api/trailers/{trailer_id}")
    def delete_trailer(trailer_id: str):
        if not trailers.remove(trailer_id):
            raise HTTPException(404, "no such trailer")
        if settings["trailer"] == trailer_id:
            settings.update({"trailer": ""})
        return tow_state()

    # ---- Vehicle profiles ----

    @app.get("/api/vehicles")
    def vehicles():
        return {"current": getattr(app.state.profile, "id", None), "profiles": list_profiles()}

    @app.get("/api/vehicle")
    def vehicle():
        p = app.state.profile
        if p is None:
            raise HTTPException(503, "no vehicle profile loaded")
        return p.summary()

    # ---- "Map a signal": record the body bus while the user marks on/off, then find the bit ----

    def need_learner() -> Learner:
        if tap.learner is None:
            raise HTTPException(409, "not recording; start first")
        return tap.learner

    @app.post("/api/learn/start")
    def learn_start(body: dict):
        name = str(body.get("signal", "")).strip().lower().replace(" ", "_")
        if not name or len(name) > 32 or not name.replace("_", "").isalnum() or not name[0].isalpha():
            raise HTTPException(422, "signal name: letters, digits and _ only, starting with a letter")
        p = app.state.profile
        gmlan = bool(p and p.bus and p.bus.get("type") == "gmlan-swcan")
        tap.learner = Learner(name, gmlan=gmlan)
        return {**tap.learner.status(), "body_bus": getattr(app.state, "body_bus_up", False)}

    @app.post("/api/learn/mark")
    def learn_mark(body: dict):
        lr = need_learner()
        on = bool(body.get("on"))
        lr.mark(on)
        v = getattr(app.state, "vehicle", None)  # in the sim, "toggle it for me" flips the simulated signal
        if body.get("sim") and v is not None:
            v.body_overrides[lr.signal] = on
        return lr.status()

    @app.get("/api/learn/status")
    def learn_status():
        return need_learner().status()

    @app.post("/api/learn/analyze")
    def learn_analyze():
        lr = need_learner()
        try:
            found = lr.analyze()
        except ValueError as e:
            raise HTTPException(422, str(e))
        p = app.state.profile
        frames = p.frames if p else []
        for c in found:
            c["snippet"] = snippet(c, lr.signal, frames, lr.gmlan)
        return {**lr.status(), "candidates": found}

    @app.post("/api/learn/stop")
    def learn_stop():
        lr, tap.learner = tap.learner, None
        v = getattr(app.state, "vehicle", None)
        if lr is not None and v is not None:
            v.body_overrides.pop(lr.signal, None)
        return {"ok": True}

    assistant = Assistant(sig, settings, diag_fn=lambda: diag or getattr(app.state, "diag", None), trips=trips,
                          vehicle_fn=lambda: app.state.profile.name if app.state.profile else "vehicle")
    app.state.assistant = assistant

    # ---- Voice on the Pi itself (USB speakerphone; dashd --pi-voice). The kiosk uses it. ----

    def need_pivoice():
        pv = getattr(app.state, "pivoice", None)
        if pv is None:
            raise HTTPException(404, "voice on the Pi is off (dashd --pi-voice)")
        return pv

    @app.get("/api/pivoice")
    def pivoice_status():
        pv = getattr(app.state, "pivoice", None)
        return pv.status() if pv is not None else {"enabled": False}

    @app.post("/api/pivoice/listen")
    async def pivoice_listen():
        return await need_pivoice().listen()

    @app.post("/api/pivoice/stop")
    async def pivoice_stop():
        pv = need_pivoice()
        await pv.stop_listening()
        await pv.stop_speaking()
        return {"ok": True}

    @app.post("/api/pivoice/say")
    async def pivoice_say(body: dict):
        return await need_pivoice().say(str(body.get("text", "")))

    @app.post("/api/assistant")
    async def ask(body: dict):
        assistant.nav = nav or getattr(app.state, "nav", None)
        choice = body.get("choice")
        return await assistant.handle(str(body.get("text", "")),
                                      choice=choice if isinstance(choice, int) and not isinstance(choice, bool) else None)

    def need_trips() -> TripLog:
        if trips is None:
            raise HTTPException(503, "trip log not enabled")
        return trips

    @app.get("/api/pids")
    def list_pids():
        return {"pids": [{"name": p.name, "mode": p.mode, "pid": p.pid, "ecu": p.ecu, "unit": p.unit,
                          "hz": p.hz, "confirmed": p.confirmed, "verified": p.verified}
                         for p in (app.state.profile.pids if app.state.profile else pids or [])]}

    def need_diag() -> Diagnostics:
        d = diag or getattr(app.state, "diag", None)  # tests pass one in; dashd sets it at startup
        if d is None:
            raise HTTPException(503, "diagnostics not available")
        return d

    @app.get("/api/dtcs")
    async def read_dtcs():
        return await need_diag().read()

    @app.post("/api/dtcs/clear")
    async def clear_dtcs():
        d = need_diag()
        if not d.stopped():
            raise HTTPException(409, "Stop the truck first: codes can only be cleared when stopped.")
        cleared = await d.clear()
        return {"cleared": cleared, **(await d.read())}

    # Trip, score and health endpoints are async on purpose: they share one SQLite connection with the
    # recorders, which run on the event loop, so keeping them on the loop too means no two threads use it at once.
    @app.get("/api/trips")
    async def list_trips(limit: int = 100):
        out = need_trips().list(limit)
        return {"trips": scores.for_trips(out) if scores else out}

    @app.get("/api/trips/economy")
    def trips_economy(days: float = 365):
        return need_trips().economy(time.time() - days * 86400)

    @app.get("/api/trips/{trip_id}")
    async def get_trip(trip_id: int):
        t = need_trips().get(trip_id)
        if t is None:
            raise HTTPException(404, "no such trip")
        return scores.for_trips([t], with_events=True)[0] if scores else t

    @app.get("/api/scores/summary")
    async def score_summary():
        """Driving score for the last 7 days and the 7 before, for the Trips page."""
        if scores is None:
            raise HTTPException(503, "driving score not enabled")
        now = time.time()
        recent = scores.for_trips(need_trips().list(500))
        week = 7 * 86400
        return {"this_week": scores.summary(recent, now - week),
                "last_week": scores.summary(recent, now - 2 * week, now - week)}

    @app.get("/api/health")
    async def health_report():
        if health is None:
            raise HTTPException(503, "health trends not enabled")
        return health.report()

    @app.delete("/api/trips/{trip_id}")
    async def delete_trip(trip_id: int):
        if not need_trips().delete(trip_id):
            raise HTTPException(404, "no such trip")
        return {"ok": True}

    @app.post("/api/counters/{name}/reset")
    async def reset_counter(name: str):
        if name not in COUNTERS:
            raise HTTPException(404, "no such counter")
        need_trips().reset_counter(name)
        return {"ok": True}

    # Remote check-in: a small status for the phone page (checkin.html), and the ntfy test.
    checkin = checkin or CheckIn(sig, trips, settings)
    app.state.checkin = checkin

    @app.get("/api/checkin")
    def checkin_status():
        return checkin.status()

    @app.post("/api/checkin/test")
    async def checkin_test():
        return await checkin.test()

    # Cloud sync (cloud.py): status, and "Sync now" (ignores the WiFi list, for the bench).
    app.state.cloud = cloud

    @app.get("/api/cloud")
    def cloud_status():
        if app.state.cloud is None:
            return {"enabled": False, "missing": ["cloud sync isn't running"]}
        return app.state.cloud.status()

    @app.post("/api/cloud/sync")
    async def cloud_sync():
        if app.state.cloud is None:
            return {"ok": False, "error": "cloud sync isn't running"}
        return await app.state.cloud.sync(force=True)

    # Dashcam: status, clip list, play/download (Range requests, so the iPad can seek), keep, delete.
    def need_dashcam() -> Dashcam:
        if dashcam is None:
            raise HTTPException(503, "no dashcam on this dash")
        return dashcam

    @app.get("/api/dashcam")
    def dashcam_status():
        if dashcam is None:
            return {"enabled": False, "recording": False, "summary": "No dashcam on this dash."}
        return dashcam.status()

    @app.get("/api/dashcam/clips")
    def dashcam_clips():
        return need_dashcam().clips()

    @app.get("/api/dashcam/clips/{kind}/{name}")
    def dashcam_clip(kind: str, name: str, download: bool = False):
        p = need_dashcam().clip_path(kind, name)
        if p is None:
            raise HTTPException(404, "no such clip")
        return FileResponse(p, media_type="video/mp4", filename=name if download else None,
                            content_disposition_type="attachment" if download else "inline")

    @app.post("/api/dashcam/save")
    def dashcam_save():
        return need_dashcam().save("manual")

    @app.post("/api/dashcam/clips/loop/{name}/keep")
    def dashcam_keep(name: str):
        if not need_dashcam().keep_loop_clip(name):
            raise HTTPException(404, "no such clip")
        return {"ok": True}

    @app.delete("/api/dashcam/clips/{kind}/{name}")
    def dashcam_delete(kind: str, name: str):
        if not need_dashcam().delete(kind, name):
            raise HTTPException(404, "no such clip, or it's still recording")
        return {"ok": True}

    @app.get("/glassdash-ca.crt")
    def ca_cert():
        # The public certificate of the local CA from `just https-cert`, for installing on the iPad.
        f = map_dir / "tls" / "glassdash-ca.crt" if map_dir else None
        if f is None or not f.exists():
            raise HTTPException(404, "no certificate yet (run: just https-cert)")
        return Response(f.read_bytes(), media_type="application/x-x509-ca-cert")

    @app.get("/legacy.appcache")
    def legacy_appcache():
        # Offline copy of the old-iPad gauges page. iOS 9 has no service workers, but it does have the
        # (long-deprecated) application cache. The hash line changes whenever legacy.html does, which
        # is what tells the iPad to fetch the new version.
        page = frontend_dist / "legacy.html" if frontend_dist is not None else None
        if page is None or not page.exists():
            raise HTTPException(404, "no legacy.html in this build")
        digest = hashlib.sha256(page.read_bytes()).hexdigest()[:16]
        body = f"CACHE MANIFEST\n# {digest}\nCACHE:\n/legacy.html\n/icons/apple-touch-icon.png\nNETWORK:\n*\n"
        return Response(body, media_type="text/cache-manifest", headers={"Cache-Control": "no-cache"})

    @app.get("/api/snapshot")
    def snapshot():
        return sig.snapshot()

    @app.get("/api/track")
    def get_track():
        v = getattr(app.state, "vehicle", None)
        if v is not None and v.route is not None:  # the sim's current route
            return {"name": v.route.name, "points": [list(p) for p in v.route.points]}
        if track is None or not track.exists():
            return {"points": []}
        return json.loads(track.read_text())

    @app.get("/api/sim/routes")
    def sim_routes():
        v = getattr(app.state, "vehicle", None)
        if v is None:
            return {"sim": False, "routes": [], "current": None}
        current = v.route.file if v.route is not None else None
        return {"sim": True, "current": current,
                "routes": [{"id": n, "name": Route.load(track_path(n)).name} for n in list_tracks()]}

    @app.post("/api/sim/route")
    def set_sim_route(body: dict):
        v = getattr(app.state, "vehicle", None)
        if v is None:
            raise HTTPException(409, "not running the simulator")
        try:
            route = Route.load(track_path(str(body.get("id", ""))))
        except (ValueError, FileNotFoundError) as e:
            raise HTTPException(404, str(e))
        v.set_route(route)
        return {"ok": True, "current": route.file, "name": route.name}

    @app.get("/api/sim/scenarios")
    def sim_scenarios():
        v = getattr(app.state, "vehicle", None)
        return {"sim": v is not None, "current": v.scenario_id if v is not None else None,
                "scenarios": [scenarios.as_dict(s) for s in scenarios.SCENARIOS]}

    @app.post("/api/sim/scenario")
    def set_sim_scenario(body: dict):
        v = getattr(app.state, "vehicle", None)
        if v is None:
            raise HTTPException(409, "not running the simulator")
        try:
            s = scenarios.get(str(body.get("id", "")))
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]))
        scenarios.apply(v, s)
        sig.sim = {"scenario": v.scenario_id, "key_off": v.key_off, "night": v.night}
        return {"ok": True, "current": s.id, "scenario": scenarios.as_dict(s)}

    def need_nav() -> NavService:
        n = nav or getattr(app.state, "nav", None)
        if n is None:
            raise HTTPException(503, "navigation not available")
        return n

    @app.get("/api/nav/status")
    def nav_status():
        n = nav or getattr(app.state, "nav", None)
        return n.status() if n else {"routing": False, "search": False, "problems": {"nav": "not started"}}

    @app.get("/api/places")
    def search_places(q: str, lat: float | None = None, lon: float | None = None, limit: int = 10):
        n = need_nav()
        near = (lat, lon) if lat is not None and lon is not None else (
            (sig.gps["lat"], sig.gps["lon"]) if sig.gps else None)
        saved = [{"name": x["name"], "city": "", "kind": "saved", "lat": x["lat"], "lon": x["lon"], "id": x["id"],
                  "distance_m": round(dist(near, (x["lat"], x["lon"]))) if near else None}
                 for x in n.favorites.match(q)]
        if n.places is None:
            if saved:
                return {"results": saved}
            raise HTTPException(503, n.problems.get("search", "place search not available"))
        return {"results": (saved + n.places.search(q, near, min(limit, 30)))[:max(limit, len(saved))]}

    @app.get("/api/favorites")
    def list_favorites():
        return {"favorites": need_nav().favorites.items}

    @app.post("/api/favorites")
    def add_favorite(body: dict):
        try:
            item = need_nav().favorites.add(str(body.get("name", "")), float(body["lat"]), float(body["lon"]))
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(422, str(e) or "need name, lat and lon")
        return item

    @app.delete("/api/favorites/{item_id}")
    def delete_favorite(item_id: str):
        if not need_nav().favorites.remove(item_id):
            raise HTTPException(404, "no such saved place")
        return {"ok": True}

    @app.post("/api/nav")
    async def start_nav(body: dict):
        n = need_nav()
        try:
            dest = {"lat": float(body["lat"]), "lon": float(body["lon"]), "name": str(body.get("name", ""))[:120]}
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, "need lat, lon and optional name")
        try:
            route = await n.start(dest)
        except NavError as e:
            raise HTTPException(409, str(e))
        return {"ok": True, "route_id": n.route_id, "distance_m": round(route.length), "duration_s": round(route.duration)}

    @app.delete("/api/nav")
    def stop_nav():
        need_nav().stop()
        return {"ok": True}

    @app.get("/api/nav/route")
    def nav_route():
        n = need_nav()
        r = n.nav.route if n.nav else None
        return {"route_id": n.route_id if n.nav else None, "points": n.route_points(),
                "profile": r.profile.as_dict() if r is not None and r.profile is not None else None,
                "rig": tow.describe(r.rig) if r is not None and r.rig else None}

    @app.get("/api/nav/steps")
    def nav_steps():
        """The turn-by-turn list for the current route (the dash marks progress with nav.step / nav.done_m)."""
        n = need_nav()
        return {"route_id": n.route_id if n.nav else None, "steps": n.route_steps()}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        # ?hz=4 asks for fewer pushes: the old-iPad page (legacy.html) can't parse 20 a second.
        try:
            hz = min(PUSH_HZ, max(1.0, float(socket.query_params.get("hz", PUSH_HZ))))
        except ValueError:
            hz = PUSH_HZ
        await socket.accept()
        try:
            while True:
                await socket.send_json(sig.snapshot())
                await asyncio.sleep(1 / hz)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # Offline map files (see `just map` / `just map-assets`). Served with HTTP Range
    # support, which the PMTiles reader needs.
    if map_dir is not None:
        for sub, route in (("maps", "/tiles"), ("map-assets", "/map-assets")):
            (map_dir / sub).mkdir(parents=True, exist_ok=True)
            app.mount(route, StaticFiles(directory=map_dir / sub), name=sub)

    if frontend_dist is not None and frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="ui")
    return app
