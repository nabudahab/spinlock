"""Offline virtual courses and lightweight road-cycling physics (SI units)."""
from array import array
from bisect import bisect_right
import csv
from dataclasses import dataclass
import math
import random

from .scenery import _wrap, load_scenery, open_data

COURSES = {
    "kerber": "Kerber Hill (West Lafayette)",
    "rolling": "Random rolling roads",
    "nicotine": "Nicotine",
    "urban-sprawl": "Urban Sprawl",
    "sugar-crash": "Sugar Crash",
    "excommunicated": "Excommunicated",
    "advanced": "Advanced",
}
# Display lap lengths (km) for the interactive menu so startup does not parse all 6 courses.
COURSE_KM = {
    "kerber": 6.5,
    "nicotine": 58.0,
    "urban-sprawl": 5.9,
    "sugar-crash": 22.6,
    "excommunicated": 168.0,
    "advanced": 67.7,
}


@dataclass(frozen=True, slots=True)
class Position:
    lat: float
    lon: float
    elevation: float
    grade: float


class _PointsView:
    """Zero-copy sequence view over Route's compact double arrays (dist, lat, lon, ele)."""
    __slots__ = ("_d", "_lat", "_lon", "_ele")

    def __init__(self, d, lat, lon, ele):
        self._d, self._lat, self._lon, self._ele = d, lat, lon, ele

    def __len__(self):
        return len(self._d)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [(self._d[i], self._lat[i], self._lon[i], self._ele[i])
                    for i in range(*index.indices(len(self._d)))]
        return self._d[index], self._lat[index], self._lon[index], self._ele[index]


class Route:
    """A continuous repeating course with piecewise-linear elevation and geometry."""
    __slots__ = ("name", "scenery", "_distances", "_lats", "_lons", "_elevs", "_ascent",
                 "_points", "length", "_render_cache")

    def __init__(self, name: str, points):
        self.name = name
        self.scenery = None
        self._render_cache = {}
        dists = array("d")
        lats = array("d")
        lons = array("d")
        elevs = array("d")
        ascent = array("d", (0.0,))
        prev_ele = None
        total_gain = 0.0
        for d, lat, lon, ele in points:
            dists.append(d)
            lats.append(lat)
            lons.append(lon)
            elevs.append(ele)
            if prev_ele is not None:
                if ele > prev_ele:
                    total_gain += ele - prev_ele
                ascent.append(total_gain)
            prev_ele = ele
        if len(dists) < 2:
            raise ValueError("Route must contain at least two points")
        self._distances = dists
        self._lats = lats
        self._lons = lons
        self._elevs = elevs
        self._ascent = ascent
        self._points = _PointsView(dists, lats, lons, elevs)
        self.length = dists[-1]

    def _segment(self, distance: float):
        dists = self._distances
        # Clamp to the last valid segment index in case of floating-point boundary rounding.
        index = min(max(0, bisect_right(dists, distance) - 1), len(dists) - 2)
        d0 = dists[index]
        span = dists[index + 1] - d0
        return index, span, (distance - d0) / span if span else 0.0

    def at(self, distance: float) -> Position:
        i, span, f = self._segment(_wrap(distance, self.length))
        j = i + 1
        e0, e1 = self._elevs[i], self._elevs[j]
        lat = self._lats[i] + (self._lats[j] - self._lats[i]) * f
        lon = self._lons[i] + (self._lons[j] - self._lons[i]) * f
        # Distance is measured along the map; grade is rise over run.
        return Position(lat, lon, e0 + (e1 - e0) * f, (e1 - e0) / span if span else 0.0)

    def _ascent_at(self, distance: float) -> float:
        laps, offset = divmod(distance, self.length)
        if offset >= self.length:
            laps += 1.0
            offset = 0.0
        i, _, f = self._segment(offset)
        rise = self._elevs[i + 1] - self._elevs[i]
        return laps * self._ascent[-1] + self._ascent[i] + (rise * f if rise > 0.0 else 0.0)

    def gain_between(self, start: float, end: float) -> float:
        if end <= start:
            return 0.0
        return self._ascent_at(end) - self._ascent_at(start)


def make_route(kind: str, seed: int) -> Route:
    """Load one of the bundled Indiana courses or synthesize a seeded rolling circuit."""
    if kind in COURSES and kind != "rolling":
        with open_data(kind) as file:
            rows = csv.reader(file)
            next(rows, None)
            route = Route(COURSES[kind], ((float(r[0]), float(r[1]), float(r[2]), float(r[3])) for r in rows))
        route.scenery = load_scenery(kind, route.length)
        return route
    if kind != "rolling":
        raise ValueError(f"Unknown route: {kind}")

    rng = random.Random(seed)
    center_lat, center_lon = 40.38, -87.03
    radius = rng.uniform(1400, 2200)
    aspect = rng.uniform(0.75, 1.2)
    count = rng.randint(7, 11)
    rotation = rng.uniform(0, math.tau)
    vertices = []
    for i in range(count):
        angle = rotation + math.tau * (i + rng.uniform(-0.25, 0.25)) / count
        r = radius * rng.uniform(0.75, 1.25)
        vertices.append((r * math.cos(angle), aspect * r * math.sin(angle)))

    def interpolate(a, b, f):
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    # Vary corner radius, retaining long straight links typical of country roads.
    corners = []
    for i, vertex in enumerate(vertices):
        trim = rng.uniform(0.12, 0.30)
        corners.append((interpolate(vertex, vertices[i - 1], trim),
                        vertex,
                        interpolate(vertex, vertices[(i + 1) % count], trim)))

    trace = []
    for i, (entry, vertex, exit_pt) in enumerate(corners):
        steps = math.ceil((math.dist(entry, vertex) + math.dist(vertex, exit_pt)) / 30)
        for j in range(steps):
            f = j / steps
            trace.append(interpolate(interpolate(entry, vertex, f), interpolate(vertex, exit_pt, f), f))
        next_entry = corners[(i + 1) % count][0]
        steps = math.ceil(math.dist(exit_pt, next_entry) / 40)
        trace.extend(interpolate(exit_pt, next_entry, j / steps) for j in range(steps))
    trace.append(trace[0])

    lon_scale = 111_195 * math.cos(math.radians(center_lat))
    coords = [(center_lat + y / 111_195, center_lon + x / lon_scale) for x, y in trace]
    distances = [0.0]
    for (lat_a, lon_a), (lat_b, lon_b) in zip(coords, coords[1:]):
        # Equirectangular ground distance is accurate over these short segments.
        dy = (lat_b - lat_a) * 111_195
        dx = (lon_b - lon_a) * 111_195 * math.cos(math.radians((lat_a + lat_b) / 2))
        distances.append(distances[-1] + math.hypot(dx, dy))
    length = distances[-1]

    # Periodic hills follow physical distance, not the map's angular parameter.
    hills = [(n, rng.uniform(5, 20) / math.sqrt(n), rng.uniform(0, math.tau)) for n in (2, 3, 5, 8)]
    scale = min(1.0, 0.09 * length / (math.tau * sum(n * a for n, a, _ in hills)))
    points = []
    for distance, (lat, lon) in zip(distances[:-1], coords[:-1]):
        t = math.tau * distance / length
        elevation = 180 + scale * sum(a * math.cos(n * t + p) for n, a, p in hills)
        points.append((distance, lat, lon, elevation))
    points.append((length, *points[0][1:]))
    return Route(f"Rolling countryside (seed {seed})", points)


def advance(speed_mps: float, power_w: float, grade: float, mass_kg: float,
            dt: float, cda: float = 0.32) -> tuple[float, float]:
    """Integrate forward speed / distance; mass is rider + bike, grade a fraction, CdA in m²."""
    if not math.isfinite(mass_kg) or mass_kg <= 0:
        raise ValueError("Combined mass must be positive")
    speed = max(0.0, speed_mps)
    if not math.isfinite(dt) or dt <= 0:
        return speed, 0.0

    # Force balance: drivetrain power (97% eff), rolling resistance (Crr=0.004), gravity and aero drag (air 1.225 kg/m³).
    angle = math.atan(grade)
    resistance = mass_kg * 9.80665 * (math.sin(angle) + 0.004 * math.cos(angle))
    drag = max(0.0, 0.5 * 1.225 * cda)
    power = max(0.0, power_w) * 0.97
    # Implicit (backward-Euler) substeps on m·v·dv/dt = P - R·v - D·v³ avoid the P/v
    # singularity at rest without capping climbing force on steep grades.
    steps = math.ceil(dt / 0.1)
    step = dt / steps
    tau = step / mass_kg
    a = tau * drag
    p = tau * power
    r_step = tau * resistance
    distance = 0.0
    for _ in range(steps):
        c = r_step - speed
        if p <= 0.0:
            if c >= 0.0:
                if speed > 0.0:
                    decel = (resistance + drag * speed * speed) / mass_kg
                    distance += 0.5 * speed * min(step, speed / decel)
                    speed = 0.0
                continue
            next_speed = (-2.0 * c) / (1.0 + math.sqrt(1.0 - 4.0 * a * c))
        else:
            # Unique positive root of a·v³ + v² + c·v - p = 0; starting from the dragless
            # quadratic root (where g(v) >= 0) makes Newton converge monotonically.
            root = math.sqrt(c * c + 4.0 * p)
            next_speed = (2.0 * p) / (c + root) if c >= 0.0 else 0.5 * (-c + root)
            if a > 0.0:
                for _ in range(12):
                    f = ((a * next_speed + 1.0) * next_speed + c) * next_speed - p
                    df = (3.0 * a * next_speed + 2.0) * next_speed + c
                    dv = f / df
                    next_speed -= dv
                    if abs(dv) <= 1e-12 * next_speed:
                        break
        distance += (speed + next_speed) * 0.5 * step
        speed = next_speed
    return speed, distance
