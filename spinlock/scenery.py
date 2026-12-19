"""Offline roadside scenery, indexed by distance in the riding direction.

Three bundled gzip-compressed CSV tables describe every mapped course (see docs/scenery.md):

roadsides.csv.gz  one row wherever the view changes: what borders each side of the road,
                  whether trees close over it, the kind of road, pole lines and its name.
landmarks.csv.gz  single things beside the road: buildings, bins, towers, signs, crossings.
plans.csv.gz      stretches drawn from a ground plan instead: the ground itself, row by row, every
                  wall that can be seen from the saddle, and each tree, lamp and bench where it stands.
"""
from array import array
from bisect import bisect_right
import csv
from dataclasses import dataclass
import gzip
from math import sqrt
from pathlib import Path
from sys import intern

DATA = Path(__file__).with_name("data")

# Ground cover a rider can tell apart, and the plain-ASCII class each one falls back to.
COVERS = {
    "corn": "field", "soy": "field", "wheat": "field", "hay": "field",
    "pasture": "grass", "meadow": "grass", "lawn": "grass", "golf": "grass", "cemetery": "grass",
    "scrub": "grass", "marsh": "grass", "woods": "woods", "water": "water",
    "yards": "town", "shops": "shops", "campus": "campus", "lot": "shops", "industrial": "shops",
}
_SIDE_MAP = {"left": -1, "right": 1}


def open_data(stem: str):
    """Open a bundled data table, preferring gzip-compressed .csv.gz over plain .csv."""
    gz = DATA / f"{stem}.csv.gz"
    if gz.exists():
        return gzip.open(gz, "rt", encoding="utf-8", newline="")
    return (DATA / f"{stem}.csv").open(encoding="utf-8", newline="")


def _wrap(distance: float, length: float) -> float:
    """Wrap *distance* into [0, length), guarding against float(-eps) % length == length."""
    offset = distance % length
    return 0.0 if offset >= length else offset


@dataclass(frozen=True, slots=True)
class Side:
    cover: str = "meadow"   # a key of COVERS
    beyond: str = "open"    # what closes the view: open, woods, treeline, town, water or hill
    edge: float = 5.0       # metres from the road edge to where the cover starts
    trees: str = ""         # "line" for a row of trees along the road, "scatter" for a few

    @classmethod
    def parse(cls, text):
        cover, beyond, edge, trees = (text.split("/") + ["", "", ""])[:4]
        return cls(intern(cover), intern(beyond or "open"), float(edge or 5), intern(trees))


@dataclass(frozen=True, slots=True)
class Section:
    left: Side
    right: Side
    canopy: str = "open"    # open, partial or tunnel
    road: str = "lane"      # path, lane, road, highway, street, avenue or brick
    poles: str = "none"     # left, right, both or none
    bridge: bool = False
    name: str = ""

    @property
    def sides(self):
        """The coarse cover on each side, as the plain-ASCII view draws it."""
        return COVERS.get(self.left.cover, "grass"), COVERS.get(self.right.cover, "grass")

    def side(self, index):
        return self.right if index else self.left


@dataclass(frozen=True, slots=True)
class Landmark:
    distance: float
    side: int               # -1 on the rider's left, 1 on the right, 0 across the road
    kind: str
    setback: float          # metres from the road edge
    size: str = ""
    walls: str = ""
    roof: str = ""
    label: str = ""
    floors: int = 0         # storeys, where a scout counted them (written "huge/7" in the size column)


SURFACES = "cagpkbdmfwxhyje"  # the letters a plan's ground rows are written in (see docs/scenery.md)


class Plan:
    """A stretch of a course drawn from a ground plan, in metres along the ride and to its right."""
    __slots__ = ("start", "end", "step", "axis", "levels", "walls", "wall_ends", "reach", "styles",
                 "things", "thing_stations", "names")

    def __init__(self, start, end, step, axis, levels, walls, styles, things, names):
        self.start, self.end, self.step = start, end, step
        self.axis = axis        # (lat, lon, metres the rider keeps right of the plan's centre line) every *step*
        self.levels = levels    # (metres of ride per row, metres per cell, metres to each side, rows), finest first
        self.walls = walls      # (s0, d0, s1, d1, u0, u1, style), ordered by where each ends
        self.wall_ends = array("d", (max(wall[0], wall[2]) for wall in walls))
        self.reach = max((abs(wall[2] - wall[0]) for wall in walls), default=0.0)
        self.styles = styles    # (wall colour, roof, storeys)
        self.things = things    # (station, right, kind, style, variant, size, caption), ordered by station
        self.thing_stations = array("d", (thing[0] for thing in things))
        self.names = names      # (station, right, height, label)

    def _row(self, station):
        f = min(len(self.axis) - 1.0, max(0.0, (station - self.start) / self.step))
        n = min(len(self.axis) - 2, int(f))
        return self.axis[n], self.axis[n + 1], f - n

    def offset(self, station):
        """How far right of the plan's centre line the rider is at *station*."""
        a, b, f = self._row(station)
        return a[2] + (b[2] - a[2]) * f

    def place(self, station):
        """Latitude and longitude of the plan's centre line at *station*."""
        a, b, f = self._row(station)
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    def ground(self, level, station):
        """The (right edges in metres, surfaces) of the ground row of *level* under *station*."""
        step, _, _, rows = self.levels[level]
        return rows[min(len(rows) - 1, max(0, int((station - self.start) / step)))]

    def edges(self, level, station):
        """The ground under *station* as ``ground`` gives it, with slanted sides kept straight.

        Where the rows either side of *station* hold the same surfaces in the same order, each edge
        slides from its place in one row to its place in the next rather than jumping there.
        """
        step, _, _, rows = self.levels[level]
        f = (station - self.start) / step - 0.5
        n = int(f)
        if f > 0.0 and n + 1 < len(rows):
            (ends, codes), (after, others) = rows[n], rows[n + 1]
            if codes == others:
                k = f - n
                return [a + (b - a) * k for a, b in zip(ends, after)], codes
        return self.ground(level, station)


class Scenery:
    __slots__ = ("length", "_starts", "_sections", "_landmarks", "_stations", "city", "plan")

    def __init__(self, length, sections, landmarks, plan=None):
        if not sections:
            sections = [(0, Section(Side(), Side()))]
        self.length = length
        self.plan = plan
        self._starts = array("i", (int(start) for start, _ in sections))
        self._sections = tuple(section for _, section in sections)
        self._landmarks = tuple(sorted(landmarks, key=lambda mark: mark.distance))
        self._stations = array("i", (int(mark.distance) for mark in self._landmarks))
        # Storefronts unbroken on both sides for >=400 m mean a city centre; shorter runs are small-town main streets.
        longest = run = 0.0
        count = len(self._sections)
        for index, section in enumerate(self._sections):
            end = self._starts[index + 1] if index + 1 < count else length
            run = run + end - self._starts[index] if section.left.cover == section.right.cover == "shops" else 0.0
            if run > longest:
                longest = run
        self.city = longest >= 400.0

    def at(self, distance):
        index = max(0, bisect_right(self._starts, _wrap(distance, self.length)) - 1)
        return self._sections[index]

    def spans(self, distance, horizon):
        """Sections met over the next *horizon* metres as (from, to, section), nearest first."""
        station = _wrap(distance, self.length)
        ahead = 0.0
        count = len(self._starts)
        index = max(0, bisect_right(self._starts, station) - 1)
        while ahead < horizon:
            end = self._starts[index + 1] if index + 1 < count else self.length
            reach = min(horizon, ahead + end - station)
            yield ahead, reach, self._sections[index]
            ahead, station = reach, end
            if index + 1 == count:
                index, station = 0, 0.0
            else:
                index += 1

    def landmarks_ahead(self, distance, horizon, behind=0.0):
        """Landmarks from *behind* metres back to *horizon* metres on, wrapping the lap."""
        station = _wrap(distance, self.length)
        stations, marks = self._stations, self._landmarks
        for start in (station, station - self.length, station + self.length):
            lo = bisect_right(stations, start - behind)
            hi = bisect_right(stations, start + horizon)
            for mark in marks[lo:hi]:
                yield mark.distance - start, mark


def load_scenery(slug, length):
    """Load and intern roadside sections and landmarks for one course *slug*."""
    side_cache: dict[str, Side] = {}

    def get_side(spec: str) -> Side:
        side = side_cache.get(spec)
        if side is None:
            side = side_cache[spec] = Side.parse(spec)
        return side

    sections = []
    # Columns: route, start_m, left, right, canopy, road, poles, bridge, name
    with open_data("roadsides") as src:
        rows = csv.reader(src)
        next(rows, None)
        for row in rows:
            if row[0] == slug:
                sections.append((
                    int(row[1]),
                    Section(
                        get_side(row[2]), get_side(row[3]),
                        intern(row[4] or "open"), intern(row[5] or "lane"),
                        intern(row[6] or "none"), row[7] == "1", intern(row[8]),
                    ),
                ))

    marks = []
    # Columns: route, distance_m, side, kind, setback_m, size, walls, roof, label
    with open_data("landmarks") as src:
        rows = csv.reader(src)
        next(rows, None)
        for row in rows:
            if row[0] == slug:
                size_raw, _, floors_raw = row[5].partition("/")
                marks.append(Landmark(
                    int(row[1]), _SIDE_MAP.get(row[2], 0), intern(row[3]), int(row[4]),
                    intern(size_raw), intern(row[6]), intern(row[7]), row[8],
                    int(floors_raw) if floors_raw else 0,
                ))
    return Scenery(length, sections, marks, load_plan(slug))


def load_plan(slug):
    """The ground plan of course *slug*, or None where it has none."""
    if not ((DATA / "plans.csv.gz").exists() or (DATA / "plans.csv").exists()):
        return None
    head, steps, axis, ground, walls, things, names = None, {}, [], {}, [], [], []
    styles = {}
    # Columns: route, kind, a, b, c, d, e, style, label
    with open_data("plans") as src:
        rows = csv.reader(src)
        next(rows, None)
        for row in rows:
            if row[0] != slug:
                continue
            kind = row[1]
            if kind == "plan":
                head = (int(row[2]) / 10, int(row[3]) / 10, int(row[4]) / 10)
            elif kind == "level":
                steps[int(row[2])] = (int(row[3]) / 10, int(row[4]) / 10, int(row[5]) / 10)
            elif kind == "a":
                axis.append((int(row[3]) / 1e7, int(row[4]) / 1e7, int(row[5]) / 100))
            elif kind[0] == "g":
                _, cell, half = steps[int(kind[1:])]
                ends, codes, cells, count = array("d"), bytearray(), 0, 0
                for char in row[7]:
                    if char.isdigit():
                        count = count * 10 + int(char)
                    else:
                        if codes:
                            cells += count
                            ends.append(cells * cell - half)
                        codes.append(SURFACES.index(char))
                        count = 0
                cells += count
                ends.append(cells * cell - half)
                ground.setdefault(int(kind[1:]), []).append((ends, bytes(codes)))
            elif kind == "w":
                s0, d0, s1, d1, u0 = (int(value) / 10 for value in row[2:7])
                wall, roof, storeys = row[7].split("/")
                style = styles.setdefault((intern(wall), intern(roof), int(storeys)), len(styles))
                walls.append((s0, d0, s1, d1, u0, u0 + sqrt((s1 - s0) * (s1 - s0) + (d1 - d0) * (d1 - d0)), style))
            elif kind in ("t", "p"):
                things.append((int(row[2]) / 10, int(row[3]) / 10, kind, intern(row[7]), int(row[4]),
                               int(row[5]), row[8]))
            elif kind == "n":
                names.append((int(row[2]) / 10, int(row[3]) / 10, int(row[4]) / 10, row[8]))
    if head is None:
        return None
    levels = tuple((*steps[level], tuple(ground[level])) for level in sorted(steps))
    walls.sort(key=lambda wall: max(wall[0], wall[2]))
    things.sort(key=lambda thing: thing[0])
    return Plan(*head, tuple(axis), levels, tuple(walls), tuple(styles), tuple(things), tuple(names))
