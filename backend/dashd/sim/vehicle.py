"""A scripted drive: speed profile plus derived RPM, temperatures, airflow and fuel.

Shared by the ECU simulator and the GPS simulator so the gauges and the map agree.
The drive loops DRIVE_LOOPS times, then the truck is parked with the engine off for
PARK_S seconds (the ECUs stop answering, like a real key-off), so trips start and end.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..fuel import fuel_lph
from .route import ACCEL, DECEL, Route

# (duration s, target speed km/h) segments, looped.
PROFILE = [(8, 0), (20, 100), (40, 100), (10, 60), (25, 60), (15, 0)]
DRIVE_LOOPS = 3
PARK_S = 40.0
GEARS = [(0, 4.03), (20, 2.36), (40, 1.53), (60, 1.15), (80, 0.85), (95, 0.67)]  # 6L80-ish
AXLE = 3.42
TIRE_CIRC_M = 2.55
TANK_L = 98.0  # 26 US gal, standard 2011 Silverado 1500 tank
# Key-on to running: modules wake (KEYON_S) with the engine stopped, then the starter cranks (CRANK_S).
KEYON_S = 1.5
CRANK_S = 1.2
CYLINDERS = 8


@dataclass
class Vehicle:
    t: float = 0.0
    speed: float = 0.0  # km/h
    accel: float = 0.0  # km/h per s
    coolant: float = 20.0
    trans_temp: float = 15.0
    voltage: float = 14.2
    distance_m: float = 0.0
    fuel_l: float = TANK_L * 0.75
    engine_on: bool = True
    oil_temp: float = 20.0
    ambient: float = 8.0  # a BC November day
    # Fault scenario for testing alerts: "", "overheat", "lowvolt", "oilpressure", "towing" (hot trans, high load),
    # and for health trends / driving score: "transdrift", "misfire", "lean", "weakbattery", "aggressive".
    scenario: str = ""
    scenario_t0: float = 0.0  # sim time the fault started, so a live switch ramps up from now
    scenario_id: str = "normal"  # the Home page preset last loaded (see sim/scenarios.py)
    key_off: bool = False  # forced key-off from the "Parked" scenario
    key_off_t: float = 0.0
    night: bool = False  # the "Night drive" scenario forces night mode on the screens
    # Body signals forced on/off from the UI (the "Map a signal" page can toggle them in the sim).
    body_overrides: dict = field(default_factory=dict)
    # Route mode: drive this route at its road speeds, park at the end, start over.
    # Without one (or without speeds) the scripted PROFILE loop runs.
    route: Route | None = None
    route_d: float = 0.0
    park_started: float | None = None
    loop: bool = True  # False for a navigated route: stay parked at the destination
    # Engine start: key-on, then cranking, then running. Not at sim start (the drive begins warm and running).
    start_t: float = -100.0
    starting: bool = False  # modules awake, engine not running yet (key-on and cranking)
    was_parked: bool = False
    base_speed: float = 0.0  # speed before the "aggressive" scenario's hard stops are applied
    hard_stop: float = 0.0   # km/h taken off base_speed by the current hard stop
    # Mode 06 misfire counters per cylinder: this driving cycle, and the slow average over past cycles.
    misfires: list = field(default_factory=lambda: [0.0] * CYLINDERS)
    misfire_avg: list = field(default_factory=lambda: [0.0] * CYLINDERS)
    # Trouble codes per module, as the fake ECUs report them.
    dtcs: dict = field(default_factory=lambda: {
        "ECM": {"stored": ["P0171", "P0300", "P0420"], "pending": ["P0442"], "permanent": ["P0420"]},
        "TCM": {"stored": [], "pending": [], "permanent": []},
    })

    def set_fault(self, fault: str) -> None:
        if fault == self.scenario:
            return
        if self.scenario and not fault:
            # Back to normal: settle at warm, healthy values now instead of over many minutes.
            self.coolant, self.trans_temp = min(self.coolant, 92.0), min(self.trans_temp, 82.0)
        self.scenario = fault
        self.scenario_t0 = self.t

    def set_key_off(self, off: bool) -> None:
        if off and not self.key_off:
            self.key_off_t = self.t
        self.key_off = off

    def restart(self) -> None:
        """Stall and restart: key-on, crank, run. Used by the weak-battery scenario to show a crank dip now."""
        self.start_t = self.t
        self._new_cycle()

    def _new_cycle(self) -> None:
        # A new OBD driving cycle: the per-cycle misfire counts fold into the average and restart at 0.
        self.misfire_avg = [0.9 * a + 0.1 * c for a, c in zip(self.misfire_avg, self.misfires)]
        self.misfires = [0.0] * CYLINDERS

    @property
    def cranking(self) -> bool:
        return self.starting and self.t - self.start_t >= KEYON_S

    def clear_dtcs(self, module: str) -> None:
        """Mode 04: stored and pending go; permanent codes stay, like a real ECU."""
        self.dtcs[module]["stored"] = []
        self.dtcs[module]["pending"] = []

    @property
    def mil(self) -> bool:
        return bool(self.dtcs["ECM"]["stored"] or self.dtcs["TCM"]["stored"])

    @property
    def engine_load(self) -> float:
        tow = 30 if self.scenario == "towing" else 0
        return 0.0 if not self.engine_on else min(100.0, 18 + tow + 0.25 * self.speed + 8 * max(0.0, self.accel))

    @property
    def throttle(self) -> float:
        return 0.0 if not self.engine_on else min(100.0, 14 + 0.18 * self.speed + 9 * max(0.0, self.accel))

    @property
    def iat(self) -> float:
        return self.ambient + (12 if self.speed < 20 else 5)

    @property
    def stft(self) -> float:
        return 0.0 if not self.engine_on else 1.5 * math.sin(self.t * 1.3)

    @property
    def ltft(self) -> float:
        return 3.9 if self.engine_on else 0.0  # slightly lean, matches the P0171 the sim reports

    @property
    def stft_b2(self) -> float:
        return 0.0 if not self.engine_on else 1.2 * math.sin(self.t * 1.1 + 1)

    @property
    def ltft_b2(self) -> float:
        if not self.engine_on:
            return 0.0
        # "lean": a vacuum leak on bank 2 that the ECM keeps trimming out, creeping up over a few minutes
        creep = min(12.0, (self.t - self.scenario_t0) / 12) if self.scenario == "lean" else 0.0
        return 2.3 + creep

    @property
    def timing(self) -> float:
        return 0.0 if not self.engine_on else 14 + 0.2 * self.speed - 2 * max(0.0, self.accel)

    @property
    def oil_pressure(self) -> float:
        """kPa"""
        if not self.engine_on:
            return 0.0
        p = min(380.0, 140 + 0.06 * self.rpm) * (1.25 - 0.25 * min(1.0, self.oil_temp / 100))
        return p * 0.25 if self.scenario == "oilpressure" else p

    @property
    def cycle_s(self) -> float:
        return sum(d for d, _ in PROFILE)

    def target_speed(self) -> float:
        t = self.t % (self.cycle_s * DRIVE_LOOPS + PARK_S)
        if t >= self.cycle_s * DRIVE_LOOPS:
            return 0.0
        t %= self.cycle_s
        start_speed = PROFILE[-1][1]
        for dur, target in PROFILE:
            if t < dur:
                return start_speed + (target - start_speed) * (t / dur)
            t -= dur
            start_speed = target
        return 0.0

    @property
    def route_mode(self) -> bool:
        return self.route is not None and self.route.speeds is not None

    def parked(self) -> bool:
        if self.key_off:
            return True
        if self.route_mode:
            return self.park_started is not None
        return self.t % (self.cycle_s * DRIVE_LOOPS + PARK_S) >= self.cycle_s * DRIVE_LOOPS

    @property
    def parked_for(self) -> float:
        """Seconds since key-off, or -1 while driving."""
        if self.key_off:
            return self.t - self.key_off_t
        if self.route_mode:
            return self.t - self.park_started if self.park_started is not None else -1.0
        t = self.t % (self.cycle_s * DRIVE_LOOPS + PARK_S)
        return t - self.cycle_s * DRIVE_LOOPS if self.parked() else -1.0

    def set_route(self, route: Route | None, keep_speed: bool = False, loop: bool = True) -> None:
        self.route = route
        self.route_d = 0.0
        self.park_started = None
        self.loop = loop
        if not keep_speed:
            self.speed = self.base_speed = 0.0

    def _route_speed(self, dt: float) -> float:
        r = self.route
        if self.park_started is not None:
            if self.loop and self.t - self.park_started >= PARK_S:
                self.park_started = None  # key on, back to the start of the route
                self.route_d = 0.0
            return 0.0
        if self.route_d >= r.length - 3 and self.speed < 1:
            self.park_started = self.t
            return 0.0
        target = r.target_speed(self.route_d, self.speed)
        if target > self.speed:
            return min(target, self.speed + ACCEL * dt)
        return max(target, self.speed - DECEL * 1.5 * dt, 0.0)

    @property
    def rpm(self) -> float:
        if not self.engine_on:
            return 180.0 if self.cranking else 0.0
        if self.speed < 1:
            return 650.0
        ratio = [r for s, r in GEARS if self.speed >= s][-1]
        wheel_rpm = (self.speed / 3.6) / TIRE_CIRC_M * 60
        return max(650.0, wheel_rpm * AXLE * ratio)

    @property
    def maf(self) -> float:
        """Mass airflow, g/s. Tuned for about 1.5 L/h at idle and 12 L/100 km at 100 km/h."""
        if not self.engine_on:
            return 0.0
        return 4.5 + 0.30 * self.speed + 6.0 * max(0.0, self.accel)

    @property
    def fuel_level(self) -> float:
        return 100.0 * self.fuel_l / TANK_L

    def step(self, dt: float) -> None:
        self.t += dt
        prev = self.speed
        self.speed = self.base_speed
        parked_before = self.parked()
        if self.key_off:
            self.speed = 0.0
        elif self.route_mode:
            self.speed = self._route_speed(dt)
        else:
            self.speed = self.target_speed()
        parked = self.parked()
        if parked:
            self.was_parked = True
        elif self.was_parked or parked_before:  # key back on
            self.was_parked = False
            self.start_t = self.t  # key back on: wake, crank, run
            self._new_cycle()
        self.starting = not parked and self.t - self.start_t < KEYON_S + CRANK_S
        if self.starting:
            self.speed = 0.0
        elif self.route_mode and not self.key_off:
            self.route_d = min(self.route.length, self.route_d + self.speed / 3.6 * dt)
        self.engine_on = not parked and not self.starting
        self.base_speed = self.speed
        self._hard_stops(dt)
        self.accel = (self.speed - prev) / dt if dt > 0 else 0.0
        self.distance_m += self.speed / 3.6 * dt
        self.fuel_l -= fuel_lph(self.maf) / 3600 * dt
        if self.fuel_l < TANK_L * 0.1:
            self.fuel_l = TANK_L * 0.95  # sim fill-up
        if self.engine_on:
            coolant_target = 92 + (min(30.0, (self.t - self.scenario_t0) / 4) if self.scenario == "overheat" else 0)
            self.coolant += (coolant_target - self.coolant) * (1 - math.exp(-dt / 90))
            if self.scenario == "towing":  # a trailer up the Coquihalla: the trans heats in a couple of minutes
                self.trans_temp += (122 - self.trans_temp) * (1 - math.exp(-dt / 50))
            elif self.scenario == "transdrift":  # same load as usual, but running ~14 C hotter (worn fluid, cooler)
                self.trans_temp += (96 - self.trans_temp) * (1 - math.exp(-dt / 120))
            else:
                self.trans_temp += (82 - self.trans_temp) * (1 - math.exp(-dt / 240))
            self.oil_temp += (self.coolant + 8 - self.oil_temp) * (1 - math.exp(-dt / 300))
            self.voltage = (12.1 if self.scenario == "lowvolt" else 14.2) + 0.05 * math.sin(self.t / 3)
            if self.scenario == "misfire":  # cylinder 3 misfiring now and then (plug, coil or injector)
                self.misfires[2] += 0.5 * dt
        elif self.starting:
            weak = self.scenario == "weakbattery"
            if self.cranking:  # the starter pulls the battery down; a tired one much further
                self.voltage = (8.7 if weak else 10.1) + 0.15 * math.sin(self.t * 9)
            else:
                self.voltage = 12.15 if weak else 12.6
        else:
            self.coolant += (self.ambient - self.coolant) * (1 - math.exp(-dt / 1800))
            self.trans_temp += (self.ambient - self.trans_temp) * (1 - math.exp(-dt / 2400))
            self.oil_temp += (self.ambient - self.oil_temp) * (1 - math.exp(-dt / 2400))
            self.voltage = 12.15 if self.scenario == "weakbattery" else 12.6

    def _hard_stops(self, dt: float) -> None:
        """The aggressive-driving scenario: every 40 s a hard stop (about 0.4 g) then a hard pull away (about 0.3 g)."""
        if self.scenario != "aggressive" or not self.engine_on:
            self.hard_stop = 0.0
            return
        phase = (self.t - self.scenario_t0) % 40
        if phase < 2.0 and (self.hard_stop > 0 or self.base_speed > 45):
            self.hard_stop = min(self.base_speed, self.hard_stop + 15 * dt)
        else:
            self.hard_stop = max(0.0, self.hard_stop - 11 * dt)
        self.speed = max(0.0, self.base_speed - self.hard_stop)
