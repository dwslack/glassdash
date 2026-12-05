"""Road grades from an elevation profile: the hills on a route, and the grade under the truck now.

SRTM heights are the ground surface at 30-90 m spacing, so a single sample can be off by
tens of metres at a bridge over a gully or a cutting. Profiles are median-filtered, then
averaged, before grades are taken over a 200 m baseline. That's right for what matters
when towing (a 6 % grade for 4 km) and deliberately blind to short ramps.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import asdict, dataclass

from ..geo import dist

STEP_M = 50.0           # profile spacing
BASE_M = 200.0          # grade baseline
MIN_HILL_M = 800.0      # shorter than this isn't worth a warning, however steep
MERGE_GAP_M = 400.0     # a flatter bit shorter than this doesn't end a hill
AHEAD_M = 8000.0        # how far ahead the dash looks for the next hill
WARN_AT_M = 2000.0      # spoken warning this far before a steep descent


@dataclass
class Hill:
    kind: str           # "descent" | "climb"
    start_m: float      # distance along the route
    end_m: float
    change_m: float     # height change, negative going down
    avg_pct: float      # signed
    max_pct: float      # signed, steepest 200 m

    @property
    def length_m(self) -> float:
        return self.end_m - self.start_m

    def as_dict(self) -> dict:
        d = asdict(self)
        d["length_m"] = round(self.length_m)
        return {k: round(v, 1) if isinstance(v, float) else v for k, v in d.items()}


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    return s[len(s) // 2]


def smooth(heights: list[float | None]) -> list[float] | None:
    """Fill holes, then median of 5 (spikes) and mean of 5 (noise). None if there's nothing to go on."""
    known = [h for h in heights if h is not None]
    if len(known) < 2:
        return None
    filled: list[float] = []
    last = known[0]
    for h in heights:
        last = h if h is not None else last
        filled.append(last)
    n = len(filled)
    med = [_median(filled[max(0, i - 2):i + 3]) for i in range(n)]
    return [sum(med[max(0, i - 2):i + 3]) / len(med[max(0, i - 2):i + 3]) for i in range(n)]


def grades(heights: list[float], step: float = STEP_M) -> list[float]:
    """Percent grade at each sample, centred over BASE_M (shorter at the ends)."""
    n = len(heights)
    k = max(1, round(BASE_M / step / 2))
    out = []
    for i in range(n):
        a, b = max(0, i - k), min(n - 1, i + k)
        out.append((heights[b] - heights[a]) / ((b - a) * step) * 100 if b > a else 0.0)
    return out


def find_hills(heights: list[float], warn_pct: float, step: float = STEP_M) -> list[Hill]:
    """Stretches at least MIN_HILL_M long that average warn_pct or steeper, uphill or down."""
    g = grades(heights, step)
    hills: list[Hill] = []
    for sign, kind in ((-1, "descent"), (1, "climb")):
        runs: list[list[int]] = []
        for i, x in enumerate(g):
            if x * sign >= warn_pct * 0.75:  # a little under the threshold still counts as part of the hill
                if runs and (i - runs[-1][1]) * step <= MERGE_GAP_M:
                    runs[-1][1] = i
                else:
                    runs.append([i, i])
        for a, b in runs:
            length = (b - a) * step
            if length < MIN_HILL_M:
                continue
            change = heights[b] - heights[a]
            avg = change / length * 100
            if avg * sign < warn_pct:
                continue
            steepest = max(g[a:b + 1], key=lambda x: x * sign)
            hills.append(Hill(kind, a * step, b * step, round(change), round(avg, 1), round(steepest, 1)))
    hills.sort(key=lambda h: h.start_m)
    return hills


class Profile:
    """A route's smoothed elevation profile and its hills."""

    def __init__(self, raw: list[tuple[float, float | None]], warn_pct: float, step: float = STEP_M):
        self.step = step
        h = smooth([x for _, x in raw])
        self.heights = h or []
        self.ok = h is not None
        self.length = raw[-1][0] if raw else 0.0
        self.grades = grades(self.heights, step) if self.ok else []
        self.hills = find_hills(self.heights, warn_pct, step) if self.ok else []

    def grade_at(self, d: float) -> float | None:
        if not self.grades:
            return None
        return round(self.grades[max(0, min(len(self.grades) - 1, round(d / self.step)))], 1)

    def next_hill(self, d: float, ahead: float = AHEAD_M) -> Hill | None:
        """The hill the truck is on, or the next one starting within `ahead` metres."""
        return next((x for x in self.hills if x.end_m > d and x.start_m - d <= ahead), None)

    def as_dict(self, max_points: int = 400) -> dict:
        """For the screen: the profile thinned to at most max_points, and the hills."""
        if not self.ok:
            return {"points": [], "hills": []}
        every = max(1, len(self.heights) // max_points)
        pts = [[round(i * self.step), round(h)] for i, h in enumerate(self.heights) if i % every == 0]
        return {"points": pts, "hills": [x.as_dict() for x in self.hills]}


class GradeMeter:
    """Grade of the road just driven, from map heights at successive GPS fixes (not GPS altitude,
    which wanders by tens of metres)."""

    def __init__(self, dem, window_m: float = BASE_M, max_age_s: float = 90.0):
        self.dem = dem
        self.window = window_m
        self.max_age = max_age_s
        self.track: deque[tuple[float, float, float]] = deque()  # (odometer m, height, time)
        self.odo = 0.0
        self.last: tuple[float, float] | None = None
        self.grade: float | None = None

    def update(self, lat: float, lon: float, now: float | None = None) -> float | None:
        now = now if now is not None else time.time()
        p = (lat, lon)
        if self.last is not None:
            step = dist(self.last, p)
            if step < 5:  # parked or crawling: keep the last answer
                return self.grade
            if step > 2000:  # a jump (new fix after a gap): start over
                self.track.clear()
            self.odo += step
        self.last = p
        h = self.dem.height(lat, lon)
        if h is None:
            self.grade = None
            return None
        self.track.append((self.odo, h, now))
        while self.track and (now - self.track[0][2] > self.max_age or self.odo - self.track[0][0] > self.window * 1.5):
            self.track.popleft()
        first = self.track[0]
        span = self.odo - first[0]
        self.grade = round((h - first[1]) / span * 100, 1) if span >= self.window * 0.75 else None
        return self.grade
