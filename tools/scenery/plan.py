"""Ground plans: a stretch of a course redrawn from the map, straightened along the ride.

    python tools/scenery/plan.py fetch [route ...]     # download the map extract and aerial into the cache
    python tools/scenery/plan.py build [route ...]     # rewrite spinlock/data/plans.csv.gz
    python tools/scenery/plan.py preview <route> <png> # the straightened plan as a picture

Where a course crosses a place too intricate for a roadside and a setback (a campus of lawns,
plazas and crossing walks), the game draws it from a plan instead: what lies on the ground at
every half metre along the ride and across it, every wall that can be seen from the saddle, and
every tree, lamp and bench where it really stands (see docs/scenery.md).

Map data (c) OpenStreetMap contributors, ODbL. Ground the map leaves blank is told apart as lawn
or paving from USGS NAIP aerial photography (public domain). Needs Pillow.
"""
import csv
import gzip
import io
import json
import math
import sys
import urllib.parse
import urllib.request
from bisect import bisect_right
from collections import Counter

from PIL import Image, ImageChops, ImageDraw

from common import CACHE, DATA, EARTH, ROUTES, USER_AGENT, Track, open_table

ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://z.overpass-api.de/api/interpreter")
NAIP = "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage"
NAIP_SIZE = 1700     # pixels along the longer side of the aerial
GRAIN = 0.25         # metres per pixel of the working map
AXIS_STEP = 2.0      # metres of ride between rows of the axis table
# Four copies of the ground, each coarser and wider than the last, so that a screen row far ahead
# shows what most of the ground it covers is: (metres of ride per row, metres per cell, metres to each side).
LEVELS = ((0.5, 0.5, 64.0), (2.0, 0.5, 128.0), (8.0, 1.0, 256.0), (32.0, 2.0, 384.0))
PIECE = 6.0          # longest stretch of wall drawn as one flat piece
SIGHT = 340.0        # how far ahead a rider sees
WALL_REACH = 150.0   # walls further than this from the ride are left out
TREE_REACH = 90.0
SMALL_REACH = 34.0   # benches, racks, lamps and bins

# Surfaces: concrete walk, asphalt, grass, tan pavers, brick pavers, concrete bike path, asphalt bike lane,
# mulch, flower bed, water, building, shrubs, yellow line, joint in the paving, fountain floor.
SURFACES = "cagpkbdmfwxhyje"
C, A, G, P, K, B, D, M, F, W, X, H, Y, J, E = range(15)

ROAD_WIDTHS = {"service": 5.5, "residential": 7.0, "unclassified": 7.0, "tertiary": 9.0, "secondary": 11.0,
               "primary": 13.0, "primary_link": 6.0}
HEDGE = "hedge/flat/0"  # a clipped hedge or the edge of a bed of shrubs, drawn as a low green wall
HEDGE_REACH = 40.0
BUSH_GAP = 3.0       # metres between the shrubs standing in a bed
SHADE = 150          # near infrared below this, of 255, is ground in shadow
CROWN = 0.47         # a tree's crown as a share of the distance from its trunk to the tip of its shadow

# What a rider would call each building, how many storeys stand above ground and what it is built of.
# Storeys come from the map where it has them; these are the campus's landmarks, checked against photographs.
#   name fragment: (label, storeys, walls, roof)
BUILDINGS = {
    "urban-sprawl": {
        "Stewart Center": ("Stewart Center", 3, "brick", "tile"),
        "Purdue Memorial Union": ("Purdue Memorial Union", 4, "brick", "slate"),
        "Hicks Undergraduate": ("", 1, "limestone", "flat"),
        "University Hall": ("University Hall", 3, "brick", "slate"),
        "Stone Hall": ("Stone Hall", 3, "brick", "tile"),
        "Class of 1950": ("Class of 1950 Hall", 2, "brick", "flat"),
        "Stanley Coulter": ("Stanley Coulter Hall", 3, "brick", "tile"),
        "Wetherill": ("Wetherill Lab", 4, "brick", "tile"),
        "Wilmeth": ("Wilmeth Active Learning Center", 4, "brick", "tile"),
        "Psychological": ("Psychological Sciences", 4, "brick", "tile"),
        "Peirce": ("Peirce Hall", 3, "brick", "tile"),
        "Pierce": ("Peirce Hall", 3, "brick", "tile"),
        "Recitation": ("Recitation Building", 3, "brick", "tile"),
        "Mathematical": ("Mathematical Sciences", 8, "brick", "flat"),
        "Beering": ("Beering Hall", 8, "brick", "flat"),
        "Elliott": ("Elliott Hall of Music", 5, "brick", "tile"),
        "Hovde": ("Hovde Hall", 4, "brick", "tile"),
        "Mechanical Engineering": ("Mechanical Engineering", 3, "brick", "tile"),
        "Potter": ("Potter Engineering Center", 4, "brick", "flat"),
        "Hall of Electrical Engineering": ("Electrical Engineering", 3, "brick", "tile"),
        "Materials Science and Electrical": ("Materials & Electrical Engineering", 4, "brick", "tile"),
        "Physics": ("Physics Building", 4, "brick", "tile"),
        "Forney": ("Forney Hall", 4, "brick", "tile"),
        "Hampton": ("Hampton Hall", 4, "brick", "tile"),
        "Armstrong": ("Neil Armstrong Hall", 4, "brick", "flat"),
        "Data Science": ("Hall of Data Science and AI", 4, "brick", "flat"),
        "Chaney-Hale": ("Chaney-Hale Hall of Science", 4, "brick", "flat"),
        "Johnson Hall": ("Johnson Hall of Nursing", 2, "brick", "flat"),
        "Heine": ("Heine Pharmacy", 4, "brick", "tile"),
        "Student Health": ("Student Health Center", 3, "brick", "tile"),
        "Brown Laboratory": ("Brown Laboratory", 4, "brick", "flat"),
        "Knoy": ("Knoy Hall", 3, "brick", "flat"),
        "Wang Hall": ("Wang Hall", 4, "brick", "flat"),
        "Grissom": ("Grissom Hall", 3, "brick", "tile"),
        "Schleman": ("Schleman Hall", 3, "brick", "tile"),
        "Matthews": ("Matthews Hall", 3, "brick", "tile"),
        "Haas": ("Felix Haas Hall", 3, "brick", "tile"),
        "Heavilon": ("Heavilon Hall", 4, "brick", "flat"),
        "Agricultural Administration": ("Agricultural Administration", 3, "brick", "tile"),
        "Cary Quadrangle": ("Cary Quadrangle", 4, "brick", "slate"),
    },
}

FOUNTAIN = (40.428646, -86.913787)  # the Engineering Fountain

PLANS = {
    "urban-sprawl": {
        "start": 849.0, "end": 1808.0,
        "bbox": (40.4222, -86.9202, 40.4338, -86.9096),
        # The line the plan is straightened along: (lat, lon, station or None, corner radius in metres).
        # A station pins that point of the lap to that place; between pins the lap is spread evenly.
        # It keeps to the bike path up Memorial and Centennial Malls, sweeps past the Engineering
        # Fountain in one broad bend and runs out along Stadium Mall. The course file follows a route
        # planner that hops between parallel walks and makes a 27 m out-and-back on Centennial Mall,
        # so it is some 80 m longer than the ground it covers.
        "axis": [
            (40.424130, -86.913850, 849.0, 0),      # State Street, at the foot of the Memorial Mall bike path
            (40.425530, -86.913820, None, 200),
            (40.426030, -86.913840, None, 200),
            (40.427800, -86.913850, None, 200),     # Centennial Mall's bike lane
            (*FOUNTAIN, None, 120),                 # the fountain stands in the corner; the bend passes west of it
            (40.431256, -86.916609, 1808.24, 0),    # Stadium Mall's walk meets West Stadium Avenue
        ],
        # Where the rider really goes, as (lat, lon, corner radius) or (bearing, metres, corner radius)
        # from the fountain: off the bike lane onto the fountain's south walk, round the west of the
        # basin on the paving and out along the north-west walk onto Stadium Mall.
        "ride": [
            (40.424130, -86.913850, 0),
            (40.425530, -86.913820, 60),
            (40.426030, -86.913840, 60),
            (40.427700, -86.913850, 60),
            (40.428053, -86.913851, 3),             # the bike lane ends at a hedge: cross to the walk
            (40.428124, -86.913787, 3),
            (180.0, 19.5, 6),
            (224.0, 12.9, 9),
            (274.0, 12.3, 9),
            (320.77, 17.0, 6),
            (320.77, 40.0, 0),
            (40.431256, -86.916609, 0),
        ],
        # Paths the rider keeps to the right-hand side of, as people riding them do:
        # (from station, to station, the path's surfaces, metres right of its middle).
        # Memorial Mall's bike path, Centennial Mall's bike lane and Stadium Mall's promenade.
        "lanes": [(856.0, 1084.0, "by", 0.75), (1088.0, 1292.0, "d", 0.75), (1446.0, 1799.0, "cj", 1.3)],
        # Where the lamps carry hanging flower baskets: Centennial Mall.
        "baskets": [(1054.0, 1366.0)],
        # The bearing the shadows in the aerial fall towards.
        "shadows": 263.0,
        # South of this latitude a bike path is pale concrete with a yellow centre line; north of it,
        # a lane of dark asphalt.
        "concrete_below": 40.42610,
        # Cycleways by way id: (surface, metres wide, centre line).
        "cycleways": {283274214: ("c", 5.6, "j")},
        # Hand-measured surfaces the map has only as a line or not at all.
        "paint": [
            ("disc", "p", *FOUNTAIN, 15.6),         # the ring of paving round the basin
            ("disc", "e", *FOUNTAIN, 9.3),
        ],
        # Walks by way id that are wider than a footway usually is: the fountain's eight spokes.
        "widths": {283274222: 5.0, 1429891890: 5.0, 283274225: 5.0, 932656611: 5.0, 1429891889: 5.0,
                   339674766: 6.5, 283274221: 4.5, 1429891892: 4.5, 283274217: 4.5, 283274223: 4.5,
                   1429891894: 4.5, 1429891895: 4.5, 283274227: 4.5, 643200739: 3.0},
        # Things the map has no node for, or that deserve their own drawing:
        # (painter, lat, lon, variant, size %, caption).
        "things": [
            ("eng_fountain", *FOUNTAIN, 0, 100, "Engineering Fountain"),
            ("bell", 40.427280, -86.914068, 0, 125, "Purdue Bell Tower"),
        ],
        # Paving the map draws as plain walk, by where it lies along the plan:
        # (from station, to station, from metres right, to metres right, surface, surfaces it replaces).
        # Stadium Mall's four cross walks and the walk through the Gateway's ring are red brick.
        "bands": [
            (1521.0, 1527.5, -14.0, 15.0, "k", "cj"),
            (1597.0, 1604.0, -14.0, 15.0, "k", "cj"),
            (1668.0, 1675.0, -14.0, 15.0, "k", "cj"),
            (1746.0, 1753.0, -14.0, 15.0, "k", "cj"),
            (1766.0, 1799.0, -3.0, 4.5, "k", "cj"),
        ],
        # Things placed along the plan itself: (painter, station, metres right, variant, size %, caption).
        # The Gateway to the Future arch spans the walk in the middle of its ring; its variant is
        # half its span in decimetres.
        "placed": [("gateway", 1781.8, 1.25, 42, 100, "Gateway to the Future")],
    },
}


def fetch(slug):
    south, west, north, east = PLANS[slug]["bbox"]
    query = f"[out:json][timeout:170];(nwr({south},{west},{north},{east}););out geom qt;"
    last = None
    for endpoint in ENDPOINTS:
        try:
            request = urllib.request.Request(endpoint, data=urllib.parse.urlencode({"data": query}).encode(),
                                             headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=180) as src:
                data = src.read()
            json.loads(data)
            break
        except Exception as error:  # a busy mirror: try the next
            last = error
    else:
        raise last
    dest = CACHE / "osm" / f"{slug}-plan.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    fetch_aerial(slug)
    return dest


def fetch_aerial(slug):
    """Near infrared, red and green: a lawn shines in the infrared and paving does not."""
    south, west, north, east = PLANS[slug]["bbox"]
    span = max(north - south, east - west)
    size = f"{round(NAIP_SIZE * (east - west) / span)},{round(NAIP_SIZE * (north - south) / span)}"
    query = urllib.parse.urlencode({"bbox": f"{west},{south},{east},{north}", "bboxSR": 4326, "imageSR": 4326,
                                    "size": size, "format": "png", "bandIds": "3,0,1", "f": "image"})
    request = urllib.request.Request(f"{NAIP}?{query}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=180) as src:
        (CACHE / "osm" / f"{slug}-plan.png").write_bytes(src.read())


# --- the line the plan follows ----------------------------------------------------------

class Line:
    """A rounded polyline that gives a place and a heading to every station along it."""

    def __init__(self, points, pins=()):
        """*points* are (x, y, corner radius); *pins* are (index of a point, station)."""
        trims = [0.0] * len(points)
        legs = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
        turns = [0.0] * len(points)
        for i in range(1, len(points) - 1):
            (ax, ay), (bx, by), (cx, cy) = points[i - 1][:2], points[i][:2], points[i + 1][:2]
            ux, uy = _unit(bx - ax, by - ay)
            vx, vy = _unit(cx - bx, cy - by)
            turns[i] = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
            trims[i] = points[i][2] * math.tan(abs(turns[i]) / 2)
        for i, leg in enumerate(legs):  # two corners share a leg: shrink both until they fit
            if trims[i] + trims[i + 1] > leg * 0.98:
                scale = leg * 0.98 / (trims[i] + trims[i + 1])
                trims[i], trims[i + 1] = trims[i] * scale, trims[i + 1] * scale
        path = [(points[0][0], points[0][1])]
        marks = {0: 0}  # index of each point -> index of the path vertex nearest it
        for i in range(1, len(points) - 1):
            (ax, ay), (bx, by) = points[i - 1][:2], points[i][:2]
            ux, uy = _unit(bx - ax, by - ay)
            turn, trim = turns[i], min(trims[i], legs[i - 1] * 0.98, legs[i] * 0.98)
            if trim < 0.05 or abs(turn) < 1e-6:
                marks[i] = len(path)
                path.append((bx, by))
                continue
            r = trim / math.tan(abs(turn) / 2)
            sign = 1.0 if turn > 0 else -1.0
            ox, oy = bx - ux * trim - sign * uy * r, by - uy * trim + sign * ux * r  # the arc's centre
            a0 = math.atan2(by - uy * trim - oy, bx - ux * trim - ox)
            steps = max(2, int(abs(turn) * r / 0.5))
            marks[i] = len(path) + steps // 2
            for n in range(steps + 1):
                a = a0 + turn * n / steps
                path.append((ox + r * math.cos(a), oy + r * math.sin(a)))
        marks[len(points) - 1] = len(path)
        path.append((points[-1][0], points[-1][1]))
        run = [0.0]
        for (ax, ay), (bx, by) in zip(path, path[1:]):
            run.append(run[-1] + math.hypot(bx - ax, by - ay))
        pins = [(run[marks[i]], station) for i, station in pins] or [(0.0, 0.0), (run[-1], run[-1])]
        self.pts, self.length = path, run[-1]
        self.station = []
        for r in run:
            (r0, s0), (r1, s1) = next(((a, b) for a, b in zip(pins, pins[1:]) if r <= b[0]), (pins[-2], pins[-1]))
            self.station.append(s0 + (r - r0) / (r1 - r0) * (s1 - s0))

    def at(self, station):
        """Place and unit heading at a station."""
        stations = self.station
        lo, hi = 0, len(stations) - 2
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if stations[mid] <= station:
                lo = mid
            else:
                hi = mid - 1
        (ax, ay), (bx, by) = self.pts[lo], self.pts[lo + 1]
        f = (station - stations[lo]) / (stations[lo + 1] - stations[lo])
        ux, uy = _unit(bx - ax, by - ay)
        return ax + (bx - ax) * f, ay + (by - ay) * f, ux, uy

    def ribbon(self, x, y):
        """(station, metres to the right) of a place, by its nearest point on the line."""
        best = None
        for i in range(len(self.pts) - 1):
            (ax, ay), (bx, by) = self.pts[i], self.pts[i + 1]
            dx, dy = bx - ax, by - ay
            span = dx * dx + dy * dy
            f = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / span)) if span else 0.0
            px, py = ax + dx * f, ay + dy * f
            gap = math.hypot(x - px, y - py)
            if best is None or gap < best[0]:
                side = 1.0 if (x - px) * dy - (y - py) * dx >= 0 else -1.0
                best = (gap, self.station[i] + (self.station[i + 1] - self.station[i]) * f, side * gap)
        return best[1], best[2]


def _unit(x, y):
    size = math.hypot(x, y) or 1.0
    return x / size, y / size


def lines(track, spec):
    """The plan's axis and the rider's own line, both in the track's metres."""
    axis = Line([(*track.to_xy(lon, lat), radius) for lat, lon, _, radius in spec["axis"]],
                [(i, station) for i, (_, _, station, _) in enumerate(spec["axis"]) if station is not None])
    fx, fy = track.to_xy(FOUNTAIN[1], FOUNTAIN[0])
    points = []
    for a, b, radius in spec["ride"]:
        if a > 90:  # a bearing and a distance from the fountain
            points.append((fx + b * math.sin(math.radians(a)), fy + b * math.cos(math.radians(a)), radius))
        else:
            points.append((*track.to_xy(b, a), radius))
    return axis, Line(points)


def offsets(axis, ride, spec):
    """How far right of the axis the rider is, at every AXIS_STEP of the ride."""
    found = []
    at = 0.0
    while at <= ride.length:
        x, y, _, _ = ride.at(at)
        found.append(axis.ribbon(x, y))
        at += 0.25
    count = int(round((spec["end"] - spec["start"]) / AXIS_STEP)) + 1
    out = []
    k = 0
    for n in range(count):
        station = spec["start"] + n * AXIS_STEP
        while k + 1 < len(found) and found[k + 1][0] < station:
            k += 1
        (s0, d0), (s1, d1) = found[k], found[min(k + 1, len(found) - 1)]
        out.append(d0 if s1 <= s0 else d0 + (d1 - d0) * max(0.0, min(1.0, (station - s0) / (s1 - s0))))
    out[0] = out[-1] = 0.0
    return [(out[max(0, n - 1)] + 2 * value + out[min(count - 1, n + 1)]) / 4 for n, value in enumerate(out)]


def offset_at(table, spec, station):
    f = max(0.0, min(len(table) - 1.0, (station - spec["start"]) / AXIS_STEP))
    n = min(len(table) - 2, int(f))
    return table[n] + (table[n + 1] - table[n]) * (f - n)


def keep_right(table, axis, world, spec):
    """The rider's line moved to the right-hand side of each path in the plan's lanes."""
    start, count = spec["start"], len(table)
    shift = [0.0] * count
    for s0, s1, kinds, right in spec.get("lanes", ()):
        codes = {SURFACES.index(kind) for kind in kinds}
        rows = [n for n in range(count) if s0 <= start + n * AXIS_STEP <= s1]
        found = {}
        for n in rows:
            x, y, ux, uy = axis.at(min(start + n * AXIS_STEP, spec["end"] - 0.01))

            def on(d):
                return world.at(x + d * uy, y - d * ux) in codes

            near = next((table[n] + side * k * GRAIN for k in range(13) for side in (1, -1)
                         if on(table[n] + side * k * GRAIN)), None)
            if near is None:
                continue
            low = high = near
            while near - low < 8.0 and on(low - GRAIN):
                low -= GRAIN
            while high - near < 8.0 and on(high + GRAIN):
                high += GRAIN
            width = high - low + GRAIN
            if width <= 7.0:  # wider than that is a crossing or a plaza, which takes its line from the path either side
                found[n] = (low + high) / 2 + min(right, width / 4) - table[n]
        known = sorted(found)
        steady = {}
        for i, n in enumerate(known):  # one stray reading does not move the line
            window = sorted(found[m] for m in known[max(0, i - 2):i + 3])
            steady[n] = window[len(window) // 2]
        for n in rows if known else ():
            i = bisect_right(known, n)
            a, b = known[max(0, i - 1)], known[min(len(known) - 1, i)]
            shift[n] = steady[a] if a >= b or n <= a else steady[a] + (steady[b] - steady[a]) * (n - a) / (b - a)
    for _ in range(3):
        shift = [sum(shift[min(count - 1, max(0, n + k))] for k in range(-2, 3)) / 5 for n in range(count)]
    out = [offset + moved for offset, moved in zip(table, shift)]
    out[0] = out[-2] = out[-1] = 0.0  # on the course at both ends; the end can fall between the last two rows
    return out


# --- the working map --------------------------------------------------------------------

def tag(element, key):
    return element.get("tags", {}).get(key)


def mapped_width(element):
    """A way's width tag in metres, or 0 where it has none or it is not a plain number of metres."""
    try:
        return float(tag(element, "width") or 0)
    except ValueError:
        return 0.0


def rings(element):
    """(outer rings, inner rings) of a way or a multipolygon relation, as lon/lat lists."""
    if element["type"] == "way":
        return [[(p["lon"], p["lat"]) for p in element.get("geometry", ())]], []
    outer, inner = [], []
    for member in element.get("members", ()):
        if member.get("type") == "way" and member.get("geometry"):
            (inner if member.get("role") == "inner" else outer).append(
                [(p["lon"], p["lat"]) for p in member["geometry"]])
    return _join(outer), _join(inner)


def _join(parts):
    """Stitch a relation's member ways into closed rings."""
    parts, done = [list(p) for p in parts], []
    while parts:
        ring = parts.pop()
        while ring[0] != ring[-1]:
            for i, other in enumerate(parts):
                if other[0] == ring[-1]:
                    ring += parts.pop(i)[1:]
                    break
                if other[-1] == ring[-1]:
                    ring += parts.pop(i)[-2::-1]
                    break
            else:
                break
        done.append(ring)
    return done


def closed(element):
    geometry = element.get("geometry") or ()
    return element["type"] == "relation" or (len(geometry) > 3 and geometry[0] == geometry[-1])


def is_building(element):
    return bool(tag(element, "building")) and tag(element, "building") != "roof" and not tag(element, "man_made") \
        and closed(element)


class Map:
    """Every surface around the plan painted on one north-up picture, a quarter metre to the pixel."""

    def __init__(self, slug, track, axis, elements, spec):
        self.track = track
        xs, ys = [p[0] for p in axis.pts], [p[1] for p in axis.pts]
        pad = LEVELS[-1][2] + 30.0
        self.x0, self.y1 = min(xs) - pad, max(ys) + pad
        self.w, self.h = int((max(xs) + pad - self.x0) / GRAIN), int((self.y1 - (min(ys) - pad)) / GRAIN)
        self.image = self.aerial(slug, spec)
        draw = ImageDraw.Draw(self.image)
        ways = [e for e in elements if e["type"] in ("way", "relation") and "tags" in e]
        widths = spec.get("widths", {})

        def area(element, code):
            outer, inner = rings(element)
            outer = [[self.px(*p) for p in ring] for ring in outer if len(ring) >= 3]
            inner = [[self.px(*p) for p in ring] for ring in inner if len(ring) >= 3]
            if not inner:
                for ring in outer:
                    draw.polygon(ring, fill=code)
                return
            # A courtyard keeps whatever lies in it: paint through a mask with the holes cut out.
            xs, ys = [x for ring in outer for x, _ in ring], [y for ring in outer for _, y in ring]
            left, top = max(0, int(min(xs))), max(0, int(min(ys)))
            right, bottom = min(self.w, int(max(xs)) + 2), min(self.h, int(max(ys)) + 2)
            if right <= left or bottom <= top:
                return
            mask = Image.new("1", (right - left, bottom - top), 0)
            cut = ImageDraw.Draw(mask)
            for ring in outer:
                cut.polygon([(x - left, y - top) for x, y in ring], fill=1)
            for ring in inner:
                cut.polygon([(x - left, y - top) for x, y in ring], fill=0)
            self.image.paste(code, (left, top), mask)

        def stroke(points, code, width):
            wide = max(1, round(width / GRAIN))
            if len(points) >= 2:
                draw.line(points, fill=code, width=wide)
                if wide > 2:
                    for x, y in points:
                        draw.ellipse((x - wide / 2, y - wide / 2, x + wide / 2, y + wide / 2), fill=code)

        def way_px(element):
            return [self.px(p["lon"], p["lat"]) for p in element.get("geometry", ())]

        for e in ways:
            if tag(e, "highway") in ROAD_WIDTHS and e["type"] == "way" and tag(e, "area") != "yes":
                stroke(way_px(e), A, widths.get(e["id"], ROAD_WIDTHS[tag(e, "highway")]))
        for e in ways:
            if tag(e, "amenity") == "parking" and closed(e):
                area(e, A)
        for e in ways:
            if tag(e, "landuse") == "grass" and closed(e):
                area(e, G)
        for e in ways:
            kind = tag(e, "highway")
            if e["type"] != "way" or kind not in ("footway", "path", "steps", "pedestrian"):
                continue
            surface = tag(e, "surface") or ""
            code = K if "brick" in surface else P if surface in ("paving_stones", "sett") else C
            if closed(e) and (tag(e, "area") == "yes" or kind == "pedestrian"):
                area(e, code if code != C else P)
            else:
                default = mapped_width(e) or (6.0 if kind == "pedestrian" else 2.6)
                stroke(way_px(e), code, widths.get(e["id"], default))
        lined = []
        for e in ways:
            if tag(e, "highway") == "cycleway" and e["type"] == "way":
                known = spec.get("cycleways", {}).get(e["id"])
                geometry = e.get("geometry", ())
                for a, b in zip(geometry, geometry[1:]):
                    south = (a["lat"] + b["lat"]) / 2 < spec.get("concrete_below", 0.0)
                    code, width, line = known or (("b", mapped_width(e) or 3.3, "y") if south
                                                  else ("d", mapped_width(e) or 3.3, ""))
                    points = [self.px(a["lon"], a["lat"]), self.px(b["lon"], b["lat"])]
                    stroke(points, SURFACES.index(code), width)
                    if line:
                        lined.append((points, SURFACES.index(line)))
        for e in ways:
            if closed(e):
                if tag(e, "natural") == "scrub" or tag(e, "barrier") == "hedge":
                    area(e, H)
                elif tag(e, "leisure") == "garden":
                    area(e, F)
        for e in ways:
            if closed(e) and (tag(e, "natural") == "water" or tag(e, "amenity") == "fountain"):
                area(e, W)
        for points, code in lined:
            stroke(points, code, 0.3)
        for e in ways:
            if is_building(e):
                area(e, X)
        for shape in spec.get("paint", ()):
            self.paint(draw, shape)
        self.bytes = self.image.tobytes()

    def aerial(self, slug, spec):
        """The ground the map says nothing about: lawn where the aerial shows plants, paving elsewhere."""
        south, west, north, east = spec["bbox"]
        photo = Image.open(CACHE / "osm" / f"{slug}-plan.png").convert("RGB")
        infrared, red, _ = photo.split()
        # Plants reflect far more infrared than red; a shadow reflects little of either.
        green = ImageChops.subtract(infrared, red.point(lambda v: min(255, int(v * 1.3))))
        green = ImageChops.multiply(green.point(lambda v: 255 if v else 0),
                                    infrared.point(lambda v: 255 if v > 70 else 0))
        cover = green.point(lambda v: G if v else C)
        track = self.track
        kx = GRAIN / track.kx / (east - west) * photo.width
        ky = GRAIN / EARTH / (north - south) * photo.height
        left = (track.lon0 + self.x0 / track.kx - west) / (east - west) * photo.width
        top = (north - (track.lat0 + self.y1 / EARTH)) / (north - south) * photo.height
        cover = cover.transform((self.w, self.h), Image.AFFINE, (kx, 0, left, 0, ky, top),
                                resample=Image.NEAREST, fillcolor=G)
        return Image.frombytes("P", cover.size, cover.tobytes())

    def px(self, lon, lat):
        x, y = self.track.to_xy(lon, lat)
        return (x - self.x0) / GRAIN, (self.y1 - y) / GRAIN

    def paint(self, draw, shape):
        kind, code = shape[0], SURFACES.index(shape[1])
        if kind == "disc":
            _, _, lat, lon, radius = shape
            x, y = self.px(lon, lat)
            r = radius / GRAIN
            draw.ellipse((x - r, y - r, x + r, y + r), fill=code)

    def at(self, x, y):
        col, row = int((x - self.x0) / GRAIN), int((self.y1 - y) / GRAIN)
        if 0 <= col < self.w and 0 <= row < self.h:
            return self.bytes[row * self.w + col]
        return G


# --- the plan ---------------------------------------------------------------------------

def ground(axis, world, spec):
    """For each level, one list of surface codes per row of ride, from the far left to the far right."""
    start, end = spec["start"], spec["end"]
    bands = [(s0, s1, d0, d1, SURFACES.index(code), {SURFACES.index(c) for c in over})
             for s0, s1, d0, d1, code, over in spec.get("bands", ())]

    def surface(station, d, x, y, ux, uy):
        found = world.at(x + d * uy, y - d * ux)
        for s0, s1, d0, d1, code, over in bands:
            if s0 <= station < s1 and d0 <= d < d1 and found in over:
                return code
        return found

    levels = []
    for step, cell, half in LEVELS:
        along = min(4, max(1, round(step / 0.5)))
        across = min(2, max(1, round(cell / 0.5)))
        cells = int(2 * half / cell)
        rows = []
        for n in range(math.ceil((end - start) / step - 1e-9)):
            places = []
            for k in range(along):
                station = min(end - 0.01, start + (n + (k + 0.5) / along) * step)
                places.append((station, *axis.at(station)))
            row = bytearray(cells)
            for j in range(cells):
                votes = []
                for i in range(across):
                    d = (j + (i + 0.5) / across) * cell - half
                    votes += [surface(station, d, x, y, ux, uy) for station, x, y, ux, uy in places]
                row[j] = votes[0] if len(votes) == 1 else Counter(votes).most_common(1)[0][0]
            rows.append(bytes(row))
        levels.append(rows)
    return levels


def runs(row):
    text, start = [], 0
    for j in range(1, len(row) + 1):
        if j == len(row) or row[j] != row[start]:
            text.append(f"{SURFACES[row[start]]}{j - start}")
            start = j
    return "".join(text)


def load(slug):
    return json.loads((CACHE / "osm" / f"{slug}-plan.json").read_text())["elements"]


class Sight:
    """What can be seen from the saddle anywhere along the plan."""

    def __init__(self, axis, world, table, spec):
        self.world, self.spec = world, spec
        self.eyes = []
        station = spec["start"]
        while station <= spec["end"]:
            x, y, ux, uy = axis.at(min(station, spec["end"] - 0.01))
            o = offset_at(table, spec, station)
            self.eyes.append((station, x + o * uy, y - o * ux))
            station += 6.0

    def clear(self, ax, ay, bx, by):
        steps = int(math.hypot(bx - ax, by - ay) / 1.2)
        at = self.world.at
        for k in range(1, steps):
            f = k / steps
            if at(ax + (bx - ax) * f, ay + (by - ay) * f) == X:
                return False
        return True

    def sees(self, station, x, y, facing=None):
        """Whether a rider somewhere up to SIGHT before a place has a clear line to it."""
        for at, ex, ey in self.eyes:
            if station - SIGHT <= at <= station + 8.0:
                if facing and (ex - x) * facing[0] + (ey - y) * facing[1] <= 0:
                    continue
                if self.clear(ex, ey, x, y):
                    return True
        return False


def building_style(slug, element):
    name = tag(element, "name") or ""
    known = next((value for key, value in BUILDINGS.get(slug, {}).items() if key in name), None)
    try:
        storeys = int(float(tag(element, "building:levels") or 0))
    except ValueError:
        storeys = 0
    if known:
        label, floors, wall, roof = known
        return label, storeys or floors, wall, roof
    small = tag(element, "building") in ("house", "detached", "garage", "shed", "residential", "hut", "kiosk")
    return "", storeys or (2 if small else 3), "brick", "slate" if small else "flat"


def outline(pts, half):
    """A line of points widened into a ring *half* metres to each side of it."""
    left, right = [], []
    for n, (x, y) in enumerate(pts):
        ax, ay = pts[max(0, n - 1)]
        bx, by = pts[min(len(pts) - 1, n + 1)]
        ux, uy = _unit(bx - ax, by - ay)
        left.append((x - uy * half, y + ux * half))
        right.append((x + uy * half, y - ux * half))
    return left + right[::-1] + left[:1]


def walls(slug, track, axis, sight, elements, spec):
    """Every stretch of outside wall a rider can see, as flat pieces in ribbon coordinates."""
    start, end = spec["start"], spec["end"]
    pieces, names = [], []

    def trace(pts, style, reach):
        """The pieces of one ring that can be seen, and how near the ride the nearest comes."""
        nearest = None
        if sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(pts, pts[1:])) < 0:
            pts = pts[::-1]  # anticlockwise: the outside is on the right of every edge
        if min(abs(axis.ribbon(x, y)[1]) for x, y in pts) > reach:
            return None
        u = 0.0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            span = math.hypot(bx - ax, by - ay)
            if span < 0.3:
                continue
            count = max(1, math.ceil(span / PIECE))
            nx, ny = (by - ay) / span, -(bx - ax) / span  # outward
            for k in range(count):
                px, py = ax + (bx - ax) * k / count, ay + (by - ay) * k / count
                qx, qy = ax + (bx - ax) * (k + 1) / count, ay + (by - ay) * (k + 1) / count
                u0, u = u, u + span / count
                (s0, d0), (s1, d1) = axis.ribbon(px, py), axis.ribbon(qx, qy)
                if min(s0, s1) < start + 0.05 or max(s0, s1) > end - 0.05 or min(abs(d0), abs(d1)) > reach:
                    continue  # beyond the plan, or past an end of the line, where every place maps to the end
                if math.hypot(s1 - s0, d1 - d0) > 2.5 * span / count + 1.0:
                    continue  # the ribbon folds here, beyond the centre of the bend
                mx, my = (px + qx) / 2 + nx * 1.4, (py + qy) / 2 + ny * 1.4
                if not sight.sees((s0 + s1) / 2, mx, my, (nx, ny)):
                    continue
                pieces.append((s0, d0, s1, d1, u0, style))
                gap = min(abs(d0), abs(d1))
                if nearest is None or gap < nearest[0]:
                    nearest = (gap, (s0 + s1) / 2, (d0 + d1) / 2)
        return nearest

    for element in elements:
        if element["type"] not in ("way", "relation") or "tags" not in element:
            continue
        if is_building(element):
            label, storeys, wall, roof = building_style(slug, element)
            storeys = max(1, min(12, storeys))
            nearest = None
            for ring in rings(element)[0]:
                if len(ring) >= 4:
                    found = trace([track.to_xy(lon, lat) for lon, lat in ring], f"{wall}/{roof}/{storeys}", WALL_REACH)
                    if found and (nearest is None or found[0] < nearest[0]):
                        nearest = found
            if label and nearest and nearest[0] < 125.0:
                names.append((nearest[1], nearest[2], storeys * 3.8 + 3.0, label))
        elif element["type"] == "way" and (tag(element, "natural") == "scrub" or tag(element, "barrier") == "hedge"):
            pts = [track.to_xy(p["lon"], p["lat"]) for p in element.get("geometry", ())]
            if len(pts) >= 2 and not closed(element):
                pts = outline(pts, 0.6)
            if len(pts) >= 4:
                trace(pts, HEDGE, HEDGE_REACH)
    return pieces, names


def inside(ring, x, y):
    hit = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            hit = not hit
    return hit


def crowns(slug, track, woods, spec):
    """How wide the crown of each tree in *woods* is, in metres, read from the shadows in the aerial.

    The map gives no species or size. A shadow is as long as the tree is tall, so the distance from a
    trunk to the tip of its shadow tells a sapling from an old oak. A tree whose shadow cannot be made
    out, under other trees or in the shade of a building, takes after the trees around it.
    """
    south, west, north, east = spec["bbox"]
    photo = Image.open(CACHE / "osm" / f"{slug}-plan.png").convert("RGB")
    infrared = photo.getchannel(0).load()
    bearing = math.radians(spec["shadows"])
    ue, un = math.sin(bearing), math.cos(bearing)

    def dark(x, y):
        px = int((track.lon0 + x / track.kx - west) / (east - west) * photo.width)
        py = int((north - (track.lat0 + y / EARTH)) / (north - south) * photo.height)
        return 0 <= px < photo.width and 0 <= py < photo.height and infrared[px, py] < SHADE

    def shadow(x, y):
        """Metres from a trunk to the tip of its shadow and to where the shadow starts."""
        found = []
        for side in (-1.5, 0.0, 1.5):
            ox, oy = x + un * side, y - ue * side
            first = next((n * 0.5 for n in range(16) if dark(ox + ue * n * 0.5, oy + un * n * 0.5)), None)
            if first is None:
                continue
            tip, gap, at = first, 0, first
            while at <= 30.0 and gap < 2:
                if dark(ox + ue * at, oy + un * at):
                    tip, gap = at, 0
                else:
                    gap += 1
                at += 0.5
            found.append((tip + 0.5, first))
        found.sort()
        return found[len(found) // 2] if found else None

    rooms = [min((gap for gap in (math.hypot(x - ax, y - ay) for ax, ay in woods) if gap > 0.05), default=30.0)
             for x, y in woods]
    known = {}
    for i, (x, y) in enumerate(woods):
        found = shadow(x, y)
        if found and found[0] < 28.0:  # longer than that is the shadow of a building
            # A crown is lit to its edge, so a big one keeps the start of its shadow well away from the trunk.
            known[i] = min(CROWN * found[0], 2.0 * found[1] + 3.0)
    out = []
    for i, (x, y) in enumerate(woods):
        crown = known.get(i)
        if crown is None:
            near = sorted(size for j, size in known.items() if math.hypot(woods[j][0] - x, woods[j][1] - y) <= 25.0)
            crown = near[len(near) // 2] if len(near) >= 2 else min(6.0, rooms[i] * 0.9)
        out.append(min(12.0, max(2.5, min(crown, 2.0 * rooms[i]))))
    return out


def tree(seed, crown):
    """A tree with a crown *crown* metres wide, as (kind, seed, size %).

    The divisors are each kind's height at full size (see draw_tree in sprites.py).
    """
    if seed % 11 == 0 and crown >= 5.0:
        return "pine", seed, round(100 * min(13.0, crown * 1.2 + 4.0) / (9.0 + seed % 6))
    if crown < 5.0:
        return "street", seed, round(100 * (crown * 1.25 + 1.0) / 6.0)
    if crown < 8.0:
        return "maple", seed, round(100 * min(crown / 0.63, crown * 1.1 + 2.5) / (7.5 + seed % 4))
    return "oak", seed, round(100 * crown / 0.80 / (10.5 + seed % 5))


def things(slug, track, axis, sight, table, elements, spec):
    """Trees and furniture where they stand: (station, right, kind, style, variant, size, caption)."""
    start, end = spec["start"], spec["end"]
    soft = {G, H, F, M}
    out = []

    def rooted(x, y):
        """Where a tree mapped at a place stands: a trunk drawn on paving moves to the nearest bed or lawn."""
        at = sight.world.at
        if at(x, y) in soft:
            return x, y
        for ring in range(1, 7):
            for turn in range(16):
                px, py = x + ring * 0.5 * math.cos(turn * math.pi / 8), y + ring * 0.5 * math.sin(turn * math.pi / 8)
                if at(px, py) in soft:
                    return px, py
        s, d = axis.ribbon(x, y)
        # A tree in a pit in the paving stays, unless that would stand it in the rider's way.
        return None if abs(d - offset_at(table, spec, s)) < 2.0 else (x, y)

    def place(lon, lat, reach):
        x, y = track.to_xy(lon, lat)
        s, d = axis.ribbon(x, y)
        if start + 0.05 < s < end - 0.05 and abs(d) <= reach:
            return x, y, s, d
        return None

    woods = [track.to_xy(e["lon"], e["lat"]) for e in elements if e["type"] == "node" and tag(e, "natural") == "tree"]
    wide = iter(crowns(slug, track, woods, spec))

    for e in elements:
        if e["type"] != "node" or "tags" not in e:
            continue
        seed = e["id"] % 9973
        if tag(e, "natural") == "tree":
            crown = next(wide)
            hit = place(e["lon"], e["lat"], TREE_REACH)
            spot = rooted(hit[0], hit[1]) if hit else None
            if spot and sight.sees(hit[2], hit[0], hit[1]):
                out.append((*axis.ribbon(*spot), "t", *tree(seed, crown), ""))
            continue
        kind = None
        if tag(e, "highway") == "street_lamp":
            kind = ("lamp", 1)
        elif tag(e, "amenity") == "bench":
            kind = ("bench", 1)
        elif tag(e, "amenity") == "bicycle_parking":
            kind = ("bike_rack", seed)
        elif tag(e, "man_made") == "planter":
            kind = ("planter", 0)
        elif tag(e, "amenity") in ("waste_basket", "recycling"):
            kind = ("planter", 2)
        elif tag(e, "man_made") == "flagpole":
            kind = ("flagpole", 0)
        elif tag(e, "tourism") == "artwork":
            kind = ("statue", 1 if "Block P" in (tag(e, "name") or "") else 0)
        elif tag(e, "amenity") == "fountain":
            kind = ("fountain", 0)
        if kind:
            hit = place(e["lon"], e["lat"], 70.0 if kind[0] in ("flagpole", "statue", "fountain") else SMALL_REACH)
            if hit and sight.sees(hit[2], hit[0], hit[1]):
                caption = (tag(e, "name") or "") if kind[0] in ("statue", "fountain") else ""
                basket = kind[0] == "lamp" and any(a <= hit[2] < b for a, b in spec.get("baskets", ()))
                out.append((hit[2], hit[3], "p", kind[0], 2 if basket else kind[1], 100, caption))
    # Named fountains mapped as basins, and a shrub every few metres through each mapped bed.
    for e in elements:
        if e["type"] != "way" or "tags" not in e or not closed(e):
            continue
        ring = [track.to_xy(p["lon"], p["lat"]) for p in e["geometry"]]
        cx, cy = sum(p[0] for p in ring[:-1]) / (len(ring) - 1), sum(p[1] for p in ring[:-1]) / (len(ring) - 1)
        if tag(e, "amenity") == "fountain" and tag(e, "name") != "Engineering Fountain":
            s, d = axis.ribbon(cx, cy)
            if start + 0.05 < s < end - 0.05 and abs(d) <= 90.0 and sight.sees(s, cx, cy):
                out.append((s, d, "p", "fountain", 0, 100, tag(e, "name") or ""))
        elif tag(e, "natural") == "scrub" or tag(e, "barrier") == "hedge":
            s, d = axis.ribbon(cx, cy)
            if not (start - 30 <= s < end + 30 and abs(d) <= SMALL_REACH + 30):
                continue
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            gx = math.floor(min(xs) / BUSH_GAP)
            while gx * BUSH_GAP <= max(xs):
                gy = math.floor(min(ys) / BUSH_GAP)
                while gy * BUSH_GAP <= max(ys):
                    x, y = (gx + 0.5) * BUSH_GAP, (gy + 0.5) * BUSH_GAP
                    if inside(ring, x, y):
                        s, d = axis.ribbon(x, y)
                        if start + 0.05 < s < end - 0.05 and abs(d) <= SMALL_REACH + 8 and sight.sees(s, x, y):
                            out.append((s, d, "t", "bush", (gx * 31 + gy * 17) % 9973, 45, ""))
                    gy += 1
                gx += 1
    for painter, lat, lon, variant, size, caption in spec.get("things", ()):
        x, y = track.to_xy(lon, lat)
        s, d = axis.ribbon(x, y)
        out.append((s, d, "p", painter, variant, size, caption))
    for painter, s, d, variant, size, caption in spec.get("placed", ()):
        out.append((s, d, "p", painter, variant, size, caption))
    return sorted(out)


def build(slug):
    spec = PLANS[slug]
    track = Track(slug)
    axis, ride = lines(track, spec)
    elements = load(slug)
    world = Map(slug, track, axis, elements, spec)
    table = keep_right(offsets(axis, ride, spec), axis, world, spec)
    levels = ground(axis, world, spec)
    sight = Sight(axis, world, table, spec)
    pieces, names = walls(slug, track, axis, sight, elements, spec)
    stuff = things(slug, track, axis, sight, table, elements, spec)
    dm = lambda value: round(value * 10)  # noqa: E731
    out = [[slug, "plan", dm(spec["start"]), dm(spec["end"]), dm(AXIS_STEP), "", "", "", ""]]
    for level, (step, cell, half) in enumerate(LEVELS):
        out.append([slug, "level", level, dm(step), dm(cell), dm(half), "", "", ""])
    for n, offset in enumerate(table):
        x, y, _, _ = axis.at(min(spec["end"] - 0.01, spec["start"] + n * AXIS_STEP))
        lon, lat = track.to_lonlat(x, y)
        out.append([slug, "a", n, round(lat * 1e7), round(lon * 1e7), round(offset * 100), "", "", ""])
    for level, rows in enumerate(levels):
        for n, row in enumerate(rows):
            out.append([slug, f"g{level}", n, "", "", "", "", runs(row), ""])
    for s0, d0, s1, d1, u0, style in sorted(pieces, key=lambda p: (min(p[0], p[2]), p)):
        out.append([slug, "w", dm(s0), dm(d0), dm(s1), dm(d1), dm(u0), style, ""])
    for s, d, kind, style, variant, size, caption in stuff:
        out.append([slug, kind, dm(s), dm(d), variant, size, "", style, caption])
    for s, d, height, label in sorted(names):
        out.append([slug, "n", dm(s), dm(d), dm(height), "", "", "", label])
    return out, (axis, ride, table, world, levels, pieces, stuff, names)


PALETTE = {C: (204, 198, 186), A: (92, 94, 100), G: (90, 164, 78), P: (192, 180, 162), K: (170, 110, 96),
           B: (176, 174, 166), D: (104, 110, 118), M: (96, 72, 50), F: (200, 120, 190), W: (90, 150, 220),
           X: (150, 82, 64), H: (44, 96, 52), Y: (230, 196, 60), J: (150, 146, 136), E: (226, 222, 212)}


def preview(slug, dest, scale=4):
    """The straightened plan, the ride running left to right with the rider's left on top."""
    spec = PLANS[slug]
    out, (axis, ride, table, world, levels, pieces, stuff, names) = build(slug)
    print(Counter(row[1] for row in out))
    rows = levels[0]
    half, start = LEVELS[0][2], spec["start"]
    image = Image.new("RGB", (len(rows), len(rows[0])))
    px = image.load()
    for n, row in enumerate(rows):
        for j, code in enumerate(row):
            px[n, j] = PALETTE[code]
    image = image.resize((len(rows) * scale // 2, len(rows[0]) * scale // 2), Image.NEAREST)
    draw = ImageDraw.Draw(image)
    to = lambda s, d: ((s - start) * scale, (d + half) * scale)  # noqa: E731
    for s0, d0, s1, d1, _, _ in pieces:
        draw.line([to(s0, d0), to(s1, d1)], fill=(255, 255, 255), width=1)
    for s, d, kind, style, _, _, _ in stuff:
        x, y = to(s, d)
        tone = (20, 70, 30) if kind == "t" else (255, 230, 0)
        r = 1 if style == "bush" else 3 if kind == "t" else 2
        draw.ellipse((x - r, y - r, x + r, y + r), fill=tone)
    draw.line([to(start + n * AXIS_STEP, o) for n, o in enumerate(table)], fill=(230, 0, 120), width=1)
    image.save(dest)
    flat = Image.new("P", (world.w, world.h))
    flat.frombytes(world.bytes)
    flat.putpalette([v for code in range(len(SURFACES)) for v in PALETTE[code]] + [0] * (768 - 3 * len(SURFACES)))
    flat = flat.convert("RGB")
    draw = ImageDraw.Draw(flat)
    for line, tone in ((axis, (60, 60, 255)), (ride, (230, 0, 120))):
        draw.line([((x - world.x0) / GRAIN, (world.y1 - y) / GRAIN) for x, y in line.pts], fill=tone, width=2)
    flat.save(str(dest).replace(".png", "-map.png"))
    # What the rider's wheels are on, as a check that the line keeps to the paving.
    under = Counter()
    for n, offset in enumerate(table):
        x, y, ux, uy = axis.at(min(spec["end"] - 0.01, start + n * AXIS_STEP))
        under[SURFACES[world.at(x + offset * uy, y - offset * ux)]] += 1
    print("under the wheels:", dict(under))
    for n, offset in enumerate(table):
        x, y, ux, uy = axis.at(min(spec["end"] - 0.01, start + n * AXIS_STEP))
        code = SURFACES[world.at(x + offset * uy, y - offset * ux)]
        if code in "ghfmxw":
            print("  off the paving at", start + n * AXIS_STEP, code, round(offset, 1))


def main():
    command, *chosen = sys.argv[1:] or ["build"]
    if command == "preview":
        return preview(chosen[0], chosen[1])
    chosen = [slug for slug in (chosen or ROUTES) if slug in PLANS]
    if command == "fetch":
        for slug in chosen:
            print(fetch(slug))
        return
    kept = []
    if (DATA / "plans.csv.gz").exists():
        with open_table("plans") as src:
            kept = [row for row in list(csv.reader(src))[1:] if row[0] not in chosen]
    for slug in chosen:
        rows = build(slug)[0]
        kept += rows
        print(slug, Counter(row[1] for row in rows))
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["route", "kind", "a", "b", "c", "d", "e", "style", "label"])
    writer.writerows(kept)
    (DATA / "plans.csv.gz").write_bytes(gzip.compress(buf.getvalue().encode("utf-8"), compresslevel=9, mtime=0))


if __name__ == "__main__":
    main()
