from fastapi.testclient import TestClient

from dashd.bus import SignalBus
from dashd.server import create_app
from dashd.sim import scenarios
from dashd.sim.body import body_state
from dashd.sim.vehicle import Vehicle


def run(v: Vehicle, seconds: float, dt: float = 0.5) -> None:
    for _ in range(int(seconds / dt)):
        v.step(dt)


def test_overheat_ramps_from_when_it_was_loaded():
    v = Vehicle()
    run(v, 600)  # long warm drive first, so a t-based ramp would jump straight to the top
    warm = v.coolant
    scenarios.apply(v, scenarios.get("overheat"))
    v.step(0.5)
    assert v.coolant - warm < 1.0
    run(v, 300)
    assert v.coolant > 110


def test_back_to_normal_settles_quickly():
    v = Vehicle()
    scenarios.apply(v, scenarios.get("towing"))
    run(v, 300)
    assert v.trans_temp > 110
    scenarios.apply(v, scenarios.get("normal"))
    assert v.trans_temp <= 82 and v.scenario == ""


def test_parked_turns_the_key_off_and_runs_the_body_sequence():
    v = Vehicle()
    run(v, 20)
    scenarios.apply(v, scenarios.get("parked"))
    v.step(0.5)
    assert v.parked() and not v.engine_on and v.speed == 0 and v.rpm == 0
    run(v, 5)
    assert body_state(v)["door_driver"]
    run(v, 30)
    assert body_state(v)["locked"]
    scenarios.apply(v, scenarios.get("normal"))
    run(v, 15)
    assert v.engine_on


def test_scenario_api():
    sig = SignalBus()
    app = create_app(sig)
    client = TestClient(app)
    listed = client.get("/api/sim/scenarios").json()
    assert listed["sim"] is False and len(listed["scenarios"]) == len(scenarios.SCENARIOS)
    assert client.post("/api/sim/scenario", json={"id": "night"}).status_code == 409

    app.state.vehicle = Vehicle()
    r = client.post("/api/sim/scenario", json={"id": "night"})
    assert r.status_code == 200 and r.json()["current"] == "night"
    assert client.get("/api/sim/scenarios").json()["current"] == "night"
    assert client.get("/api/snapshot").json()["sim"] == {"scenario": "night", "key_off": False, "night": True}
    assert client.post("/api/sim/scenario", json={"id": "nope"}).status_code == 404


def test_cli_ids_match_glassdash_mode():
    # pi/bin/glassdash-mode keeps its own list of allowed names; keep the two in step.
    from pathlib import Path
    script = (Path(__file__).resolve().parents[2] / "pi" / "bin" / "glassdash-mode").read_text()
    assert '""|' + "|".join(scenarios.IDS) + ")" in script
