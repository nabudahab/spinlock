"""Offline virtual courses and lightweight road-cycling physics (SI units)."""
from bisect import bisect_right
from dataclasses import dataclass
import csv
import math
from pathlib import Path
import random


@dataclass(frozen=True)
class Position:
    lat: float
    lon: float
    elevation: float
    grade: float


class Route:
    """A continuous repeating course with piecewise-linear elevation and geometry."""

    def __init__(self, name: str, points: list[tuple[float, float, float, float]]):
        self.name = name
        self._points = points
        self._distances = [point[0] for point in points]
        self.length = self._distances[-1]
        self._ascent = [0.0]
        for a, b in zip(points, points[1:]):
            self._ascent.append(self._ascent[-1] + max(0.0, b[3] - a[3]))

    def _segment(self, distance: float):
        index = bisect_right(self._distances, distance) - 1
        a, b = self._points[index:index + 2]
        fraction = (distance - a[0]) / (b[0] - a[0])
        return index, a, b, fraction

    def at(self, distance: float) -> Position:
        _, a, b, f = self._segment(distance % self.length)
        lat, lon, elevation = (a[i] + (b[i] - a[i]) * f for i in (1, 2, 3))
        # Distance is measured along the map; grade is rise over run.
        return Position(lat, lon, elevation, (b[3] - a[3]) / (b[0] - a[0]))

    def _ascent_at(self, distance: float) -> float:
        laps, offset = divmod(distance, self.length)
        index, a, b, f = self._segment(offset)
        return laps * self._ascent[-1] + self._ascent[index] + max(0.0, b[3] - a[3]) * f

    def gain_between(self, start: float, end: float) -> float:
        if end <= start:
            return 0.0
        return self._ascent_at(end) - self._ascent_at(start)


def make_route(kind: str, seed: int) -> Route:
    if kind == "kerber":
        with (Path(__file__).parent / "data" / "kerber.csv").open(newline="") as file:
            points = [tuple(map(float, row)) for row in list(csv.reader(file))[1:]]
        return Route("Kerber Hill (West Lafayette)", points)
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
        return tuple(x + (y - x) * f for x, y in zip(a, b))

    # Vary corner radius, retaining long straight links typical of country roads.
    corners = []
    for i, vertex in enumerate(vertices):
        trim = rng.uniform(0.12, 0.30)
        entry = interpolate(vertex, vertices[i - 1], trim)
        exit = interpolate(vertex, vertices[(i + 1) % count], trim)
        corners.append((entry, vertex, exit))

    trace = []
    for i, (entry, vertex, exit) in enumerate(corners):
        steps = math.ceil((math.dist(entry, vertex) + math.dist(vertex, exit)) / 30)
        for j in range(steps):
            f = j / steps
            trace.append(interpolate(interpolate(entry, vertex, f),
                                     interpolate(vertex, exit, f), f))
        next_entry = corners[(i + 1) % count][0]
        steps = math.ceil(math.dist(exit, next_entry) / 40)
        trace.extend(interpolate(exit, next_entry, j / steps) for j in range(steps))
    trace.append(trace[0])

    coords = [(center_lat + y / 111_195,
               center_lon + x / (111_195 * math.cos(math.radians(center_lat))))
              for x, y in trace]
    distances = [0.0]
    for (lat_a, lon_a), (lat_b, lon_b) in zip(coords, coords[1:]):
        # Equirectangular ground distance is accurate over these short segments.
        dy = (lat_b - lat_a) * 111_195
        dx = (lon_b - lon_a) * 111_195 * math.cos(math.radians((lat_a + lat_b) / 2))
        distances.append(distances[-1] + math.hypot(dx, dy))
    length = distances[-1]

    # Periodic hills follow physical distance, not the map's angular parameter.
    hills = [(n, rng.uniform(5, 20) / math.sqrt(n), rng.uniform(0, math.tau))
             for n in (2, 3, 5, 8)]
    scale = min(1.0, 0.09 * length / (math.tau * sum(n * a for n, a, _ in hills)))
    points = []
    for distance, (lat, lon) in zip(distances[:-1], coords[:-1]):
        t = math.tau * distance / length
        elevation = 180 + scale * sum(a * math.cos(n * t + p) for n, a, p in hills)
        points.append((distance, lat, lon, elevation))
    points.append((length, *points[0][1:]))
    return Route(f"Rolling countryside (seed {seed})", points)


def advance(speed_mps: float, power_w: float, grade: float, mass_kg: float,
            dt: float) -> tuple[float, float]:
    """Integrate forward speed / distance; mass is rider + bike, grade a fraction."""
    if mass_kg <= 0:
        raise ValueError("Combined mass must be positive")
    speed = max(0.0, speed_mps)
    if dt <= 0:
        return speed, 0.0

    # Force balance: drivetrain power, rolling resistance, gravity and aero drag.
    angle = math.atan(grade)
    resistance = mass_kg * 9.80665 * (math.sin(angle) + 0.004 * math.cos(angle))
    drag = 0.5 * 1.225 * 0.32
    power = max(0.0, power_w) * 0.97
    # Substeps bound integration error; regularize P/v to avoid infinite launch torque.
    steps = math.ceil(dt / 0.1)
    step = dt / steps
    distance = 0.0
    for _ in range(steps):
        acceleration = (power / max(speed, 1.5) - resistance - drag * speed**2) / mass_kg
        next_speed = max(0.0, speed + acceleration * step)
        moving_time = min(step, -speed / acceleration) if acceleration < 0 else step
        distance += (speed + next_speed) * 0.5 * moving_time
        speed = next_speed
    return speed, distance
