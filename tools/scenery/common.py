"""Shared geometry for the scenery pipeline: tracks, stations and rider-relative sides."""
from bisect import bisect_right
import csv
import gzip
import math
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "spinlock" / "data"
CACHE = Path(os.environ.get("SPINLOCK_SCENERY_CACHE", "/var/tmp/spinlock-route-sources"))
ROUTES = ("kerber", "nicotine", "urban-sprawl", "sugar-crash", "advanced", "excommunicated")
USER_AGENT = "spinlock-scenery-research/0.1"
EARTH = 111195.0  # metres per degree of latitude


def open_table(stem):
    """Open a bundled data table, preferring gzip-compressed .csv.gz over plain .csv."""
    gz = DATA / f"{stem}.csv.gz"
    if gz.exists():
        return gzip.open(gz, "rt", encoding="utf-8", newline="")
    return (DATA / f"{stem}.csv").open(encoding="utf-8", newline="")


class Track:
    """A bundled course projected to a local metric plane, with a nearest-road lookup."""

    cell = 250.0

    def __init__(self, slug):
        with open_table(slug) as src:
            rows = [tuple(map(float, row)) for row in list(csv.reader(src))[1:]]
        self.slug = slug
        self.dist = [r[0] for r in rows]
        self.lat = [r[1] for r in rows]
        self.lon = [r[2] for r in rows]
        self.length = self.dist[-1]
        self.lat0 = sum(self.lat) / len(rows)
        self.lon0 = sum(self.lon) / len(rows)
        self.kx = EARTH * math.cos(math.radians(self.lat0))
        self.xy = [self.to_xy(lon, lat) for lon, lat in zip(self.lon, self.lat)]
        self.grid = {}
        for i, ((ax, ay), (bx, by)) in enumerate(zip(self.xy, self.xy[1:])):
            steps = max(1, int(math.hypot(bx - ax, by - ay) / (self.cell / 2)))
            for k in range(steps + 1):
                key = (int((ax + (bx - ax) * k / steps) // self.cell),
                       int((ay + (by - ay) * k / steps) // self.cell))
                self.grid.setdefault(key, set()).add(i)

    def to_xy(self, lon, lat):
        return (lon - self.lon0) * self.kx, (lat - self.lat0) * EARTH

    def to_lonlat(self, x, y):
        return self.lon0 + x / self.kx, self.lat0 + y / EARTH

    def bbox(self, pad=0.0):
        k = pad / EARTH
        return (min(self.lon) - pad / self.kx, min(self.lat) - k,
                max(self.lon) + pad / self.kx, max(self.lat) + k)

    def point(self, station):
        """Position and unit heading (in metres) at a distance along the lap."""
        station = station % self.length
        if station >= self.length:
            station = 0.0
        lo = min(max(0, bisect_right(self.dist, station) - 1), len(self.dist) - 2)
        (ax, ay), (bx, by) = self.xy[lo], self.xy[lo + 1]
        f = (station - self.dist[lo]) / (self.dist[lo + 1] - self.dist[lo])
        run = math.hypot(bx - ax, by - ay) or 1.0
        return ax + (bx - ax) * f, ay + (by - ay) * f, (bx - ax) / run, (by - ay) / run

    def offset_point(self, station, side, offset):
        """A point *offset* metres to the left (side=-1) or right (side=1) of the road."""
        x, y, ux, uy = self.point(station)
        return self.to_lonlat(x + side * offset * uy, y - side * offset * ux)

    def near(self, x, y, reach):
        span = int(reach // self.cell) + 1
        cx, cy = int(x // self.cell), int(y // self.cell)
        found = set()
        for gx in range(cx - span, cx + span + 1):
            for gy in range(cy - span, cy + span + 1):
                found |= self.grid.get((gx, gy), set())
        return found

    def locate(self, lon, lat, reach=300.0):
        """Every pass of the course within *reach* of a point.

        Returns (station, offset, side) per pass; side is -1 on the rider's left.
        A course that uses a road twice yields one result for each visit.
        """
        x, y = self.to_xy(lon, lat)
        hits = []
        for i in sorted(self.near(x, y, reach)):
            (ax, ay), (bx, by) = self.xy[i], self.xy[i + 1]
            vx, vy = bx - ax, by - ay
            run2 = vx * vx + vy * vy
            t = 0.0 if run2 == 0 else max(0.0, min(1.0, ((x - ax) * vx + (y - ay) * vy) / run2))
            dx, dy = x - (ax + vx * t), y - (ay + vy * t)
            offset = math.hypot(dx, dy)
            if offset <= reach:
                side = -1 if vx * (y - ay) - vy * (x - ax) > 0 else 1
                hits.append((self.dist[i] + t * (self.dist[i + 1] - self.dist[i]), offset, side))
        passes = []
        for hit in hits:  # stations ascend; a gap along the road starts another visit
            if passes and hit[0] - passes[-1][-1][0] < 2.5 * reach + 100:
                passes[-1].append(hit)
            else:
                passes.append([hit])
        return [min(group, key=lambda h: h[1]) for group in passes]
