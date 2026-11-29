"""Sim scenarios: one-tap test situations for the bench, switched live from the Home page.

Each scenario sets the whole sim state (fault, key on/off, night), so loading one never
stacks on top of the last. The ids double as `--scenario` values for `just sim` and
`glassdash-mode sim`. "show" tells the screen that loaded it where to go: a dash view id
("tow"), or a page ("#truck").
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .vehicle import Vehicle


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    about: str
    fault: str = ""      # Vehicle.scenario: "", overheat, lowvolt, oilpressure, towing
    key_off: bool = False
    night: bool = False
    show: str = ""


SCENARIOS = [
    Scenario("normal", "Normal drive", "Warm engine, everything in range."),
    Scenario("towing", "Towing up a pass", "High load; the transmission heats up in a couple of minutes.",
             fault="towing", show="tow"),
    Scenario("overheat", "Overheating", "Coolant climbs past the warning, then critical, over about two minutes.",
             fault="overheat"),
    Scenario("lowvolt", "Not charging", "Battery voltage sits around 12.1 V with the engine running.", fault="lowvolt"),
    Scenario("oilpressure", "Low oil pressure", "Oil pressure drops to a quarter of normal.", fault="oilpressure",
             show="engine"),
    Scenario("parked", "Parked, key off", "Engine off: driver door and tailgate open, then the truck locks.",
             key_off=True, show="#truck"),
    Scenario("night", "Night drive", "Normal drive with night mode forced on.", night=True),
]
BY_ID = {s.id: s for s in SCENARIOS}
IDS = [s.id for s in SCENARIOS]


def get(scenario_id: str) -> Scenario:
    try:
        return BY_ID[scenario_id or "normal"]
    except KeyError:
        raise KeyError(f"no scenario {scenario_id!r}; have: {', '.join(IDS)}") from None


def apply(v: Vehicle, s: Scenario) -> None:
    v.set_fault(s.fault)
    v.set_key_off(s.key_off)
    v.night = s.night
    v.scenario_id = s.id


def as_dict(s: Scenario) -> dict:
    return asdict(s)
