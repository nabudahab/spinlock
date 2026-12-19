"""Merge every cached source into the two scenery tables the game ships.

    python tools/scenery/build.py [route ...]

Reads <cache>/cover, /buildings, /osm, /turbines and /scouts (see docs/scenery.md) and
rewrites spinlock/data/roadsides.csv.gz and landmarks.csv.gz for the named courses.
"""
import csv
import gzip
import io
import json
import math
import re
import sys
import zipfile
from collections import Counter, defaultdict

from common import CACHE, DATA, ROUTES, Track, open_table

OFFSETS = (9, 16, 24, 34, 46, 60, 80, 105, 135, 170)
STEP = 25.0
RURAL_REACH, TOWN_REACH = 165, 60
BUILT = {"yards", "shops", "campus", "lot", "industrial"}
CROPS = ("corn", "soy", "wheat", "hay")  # a tuple: max() over it must break ties the same way every run

# Art direction that no data source can supply: campus and downtown stretches of the city loop.
HILLY = {"sugar-crash"}
OVERRIDES = {
    "urban-sprawl": [(0, 870, "shops"), (870, 2050, "campus"), (3850, 4900, "shops"), (5730, 5918, "shops")],
}
# Hand-verified Purdue campus mall stretches (road type, name, optional left/right cover) and landmark fixes,
# preserved across future `build.py urban-sprawl` rebuilds. The 3D view draws these stretches from the
# ground plan (plan.py); the sections and landmarks here serve the plain views and the far backdrop.
MALL_OVERRIDES = {
    "urban-sprawl": [
        (849, 1054, "path", "Memorial Mall", "campus", "campus"),
        (1054, 1366, "path", "Centennial Mall", "campus", "campus"),
        (1366, 1470, "path", "Purdue Mall", "campus", "campus"),
        (1470, 1798, "path", "Stadium Mall", "campus", "campus"),
    ],
}
LANDMARK_OVERRIDES = {
    "urban-sprawl": [
        # (match_dist, match_side, match_kind, match_label, replacement_row_or_None)
        (980, "left", "park_sign", "Founders Park", None),
        (1123, "right", "warehouse", "", [1123, "right", "hall", 13, "huge/4", "red brick", "terracotta", "Wetherill Lab"]),
        (1179, "left", "warehouse", "", [1179, "left", "hall", 19, "huge/3", "red brick", "terracotta", "Stanley Coulter Hall"]),
        (None, "left", "hall", "Psychological Sciences", [1280, "left", "hall", 95, "huge/4", "red brick", "terracotta", "Psychological Sciences"]),
        (1246, "left", "fountain", "", [1246, "left", "fountain", 23, "", "", "", "Loeb Fountain"]),
        (1282, "right", "hall", "Wilmeth Active Learning Center", [1282, "right", "hall", 20, "huge/3", "red brick", "terracotta", "Wilmeth Active Learning Center"]),
        (1349, "left", "hall", "Elliott Hall of Music", [1349, "left", "hall", 22, "huge/4", "red brick", "grey", "Elliott Hall of Music"]),
        (1377, "right", "hall", "Mechanical Engineering", [1396, "right", "hall", 42, "huge/3", "red brick", "terracotta", "Mechanical Engineering"]),
        (1435, "right", "hall", "Hovde Hall", [1418, "left", "hall", 32, "huge", "red brick and limestone", "terracotta", "Hovde Hall"]),
        (1421, "left", "park_sign", "Purdue Mall", None),
        (None, "right", "hall", "Electrical Engineering", [1436, "right", "hall", 52, "huge/3", "red brick", "terracotta", "Electrical Engineering"]),
        (None, "right", "hall", "Materials & Electrical Engineering", [1468, "right", "hall", 38, "huge/4", "red brick", "grey", "Materials & Electrical Engineering"]),
        (None, "right", "hall", "Physics Building", [1548, "right", "hall", 62, "huge/3", "red brick", "terracotta", "Physics Building"]),
        (1646, "left", "school", "Heine Pharmacy", [1646, "left", "hall", 27, "huge", "red brick", "terracotta", "Heine Pharmacy"]),
        (1701, "left", "school", "Student Health Center", [1701, "left", "hall", 13, "large", "brick", "", "Student Health Center"]),
        (None, "right", "hall", "Neil Armstrong Hall", [1715, "right", "hall", 18, "huge/3", "red brick", "grey", "Neil Armstrong Hall"]),
    ],
}
ABBREVIATIONS = (("North ", "N "), ("South ", "S "), ("East ", "E "), ("West ", "W "), (" Road", " Rd"),
                 (" Street", " St"), (" Avenue", " Ave"), (" Boulevard", " Blvd"), (" Drive", " Dr"),
                 (" Highway", " Hwy"), ("County Road ", "CR "), ("State Road ", "SR "), (" Court", " Ct"),
                 (" Lane", " Ln"), (" Parkway", " Pkwy"), ("United States Highway ", "US "), (" Place", " Pl"))
POI_KINDS = (
    ("man_made", {"water_tower": "water_tower", "silo": "silo", "storage_tank": "silo", "tower": "cell_tower",
                  "mast": "cell_tower", "communications_tower": "cell_tower", "chimney": "chimney"}),
    ("amenity", {"place_of_worship": "church", "fuel": "gas_station", "school": "school", "theatre": "theatre",
                 "cinema": "theatre", "courthouse": "courthouse", "townhall": "hall", "library": "hall",
                 "fire_station": "firehouse", "restaurant": "restaurant", "fast_food": "restaurant",
                 "cafe": "restaurant", "bar": "restaurant", "pub": "restaurant", "bank": "store",
                 "post_office": "store", "grave_yard": "cemetery", "university": "hall", "college": "hall",
                 "hospital": "hall", "police": "hall", "community_centre": "hall", "fountain": "fountain"}),
    ("building", {"church": "church", "chapel": "church", "cathedral": "church", "school": "school",
                  "university": "hall", "college": "hall", "dormitory": "hall", "apartments": "apartment",
                  "hotel": "apartment", "stadium": "stadium", "grandstand": "stadium", "barn": "barn",
                  "silo": "silo", "farm_auxiliary": "pole_barn", "industrial": "warehouse",
                  "warehouse": "warehouse", "retail": "store", "commercial": "store", "supermarket": "store",
                  "train_station": "depot", "civic": "hall", "public": "hall", "government": "hall",
                  "greenhouse": "greenhouse", "hangar": "warehouse"}),
    ("landuse", {"cemetery": "cemetery"}),
    ("leisure", {"stadium": "stadium", "pitch": "ballfield", "playground": "playground"}),
    ("power", {"tower": "pylon"}),
    ("shop", None), ("tourism", None),
)
TALL = {"water_tower", "cell_tower", "pylon", "silo", "church", "stadium", "chimney", "grain_elevator", "turbine"}
PLACE_RADIUS = {"city": 2400, "town": 1300, "village": 650, "hamlet": 320}


def pick(seed, table):
    """A stable weighted choice, so a building keeps its colour between builds."""
    roll = (seed * 2654435761 % 2 ** 32) / 2 ** 32 * sum(weight for _, weight in table)
    for value, weight in table:
        roll -= weight
        if roll < 0:
            return value
    return table[-1][0]


WALLS = {
    "house": (("white", 35), ("cream", 15), ("grey", 15), ("tan", 15), ("brick", 12), ("blue", 8)),
    "farmhouse": (("white", 60), ("cream", 15), ("brick", 15), ("grey", 10)),
    "barn": (("red", 45), ("white", 25), ("weathered", 20), ("green", 10)),
    "pole_barn": (("white", 35), ("tan", 25), ("grey", 15), ("green", 10), ("red", 10), ("blue", 5)),
    "warehouse": (("tan", 40), ("grey", 35), ("white", 25)),
    "store": (("brick", 40), ("tan", 25), ("cream", 20), ("grey", 15)),
    "hall": (("brick", 55), ("tan", 20), ("stone", 25)),
    "shed": (("white", 30), ("tan", 25), ("red", 20), ("grey", 25)),
}
ROOFS = {
    "house": (("charcoal", 50), ("brown", 25), ("black", 15), ("red", 10)),
    "farmhouse": (("charcoal", 45), ("silver", 25), ("green", 15), ("brown", 15)),
    "barn": (("silver", 50), ("charcoal", 30), ("green", 10), ("rusty", 10)),
    "pole_barn": (("silver", 40), ("green", 20), ("brown", 20), ("charcoal", 20)),
    "warehouse": (("silver", 60), ("charcoal", 40)),
    "shed": (("charcoal", 50), ("silver", 30), ("brown", 20)),
}


def short_name(name):
    name = name.split(";")[0].strip()
    for long, short in ABBREVIATIONS:
        name = name.replace(long, short)
    return re.sub(r" (North|South|East|West)$", lambda match: " " + match.group(1)[0], name)


def load_cover(slug):
    stations, profile = [], {"left": [], "right": []}
    with (CACHE / "cover" / f"{slug}.csv").open(newline="") as src:
        for row in csv.DictReader(src):
            if row["side"] == "left":
                stations.append(int(row["station_m"]))
            profile[row["side"]].append((row["worldcover"], [row[f"crop_{o}"] for o in OFFSETS]))
    return stations, profile


def load_osm(slug):
    seen = {}
    for path in sorted((CACHE / "osm").glob(f"{slug}-*.json")):
        for element in json.loads(path.read_text())["elements"]:
            seen[element["type"], element["id"]] = element
    return list(seen.values())


def walk(track, geometry, reach, spacing=10.0):
    """Sample a mapped line every few metres as (station, offset, side, heading agreement)."""
    points = [track.to_xy(p["lon"], p["lat"]) for p in geometry]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        run = math.hypot(bx - ax, by - ay)
        if run < 0.5:
            continue
        for k in range(int(run // spacing) + 1):
            f = min(1.0, k * spacing / run)
            x, y = ax + (bx - ax) * f, ay + (by - ay) * f
            for station, offset, side in track.locate(*track.to_lonlat(x, y), reach):
                _, _, hx, hy = track.point(station)
                yield station, offset, side, abs(hx * (bx - ax) + hy * (by - ay)) / run


def classify(cover, crops, crowd):
    """One side of the road at one station -> (cover, beyond, edge, trees)."""
    trees = [i for i, c in enumerate(cover) if c == "T"]
    open_ground = [i for i in range(8) if cover[i] != "T"]
    beyond = ("woods" if cover[6:].count("T") >= 2 else "town" if cover[5:].count("b") >= 2
              else "water" if cover[4:].count("w") >= 2 else "open")
    if cover[:3].count("w") >= 2:
        return "water", beyond, 2, ""
    if cover[:2].count("T") >= 1 and cover[:6].count("T") >= 4:
        return "woods", "woods", max(2, OFFSETS[trees[0]] - 6), ""
    row = "line" if trees and trees[0] <= 3 and cover[:8].count("T") <= 3 else ""
    names = Counter(crops[i] for i in open_ground)
    ground = Counter(cover[i] for i in open_ground)
    built = names["medium"] + names["dense"]
    if cover[:4].count("b") >= 2 or built >= 3:
        kind = "shops" if names["dense"] >= 3 and crowd >= 3 else "yards" if crowd >= 1 else "lot"
    elif names["low"] + names["open"] >= 4 or crowd >= 2:
        kind = "yards" if crowd >= 2 else "lawn"
    elif cover[:6].count("m") >= 3 or names["marsh"] + names["wetwood"] >= 4:
        kind = "marsh"
    else:
        field = max(CROPS, key=lambda crop: names[crop])
        if names[field] >= 3 or (ground["c"] >= 4 and names[field] >= 1):
            kind = field
        elif ground["c"] >= 5:
            kind = "corn"
        elif cover[:8].count("s") >= 3 or names["shrub"] >= 3:
            kind = "scrub"
        else:
            kind = "meadow"
    first = next((i for i in open_ground if (cover[i] == "c") == (kind in CROPS)), 0)
    return kind, beyond, max(2, OFFSETS[first] - 6), row


def smooth(values):
    """Majority of each station and its neighbours; removes single-pixel flicker."""
    n = len(values)
    return [Counter((values[i - 1], values[i], values[i], values[(i + 1) % n])).most_common(1)[0][0]
            for i in range(n)]


def steady(values, least=3, keep=("water",)):
    """Absorb runs shorter than `least` stations into the longer neighbouring run."""
    out = list(values)
    while True:
        runs, start = [], 0
        for i in range(1, len(out) + 1):
            if i == len(out) or out[i] != out[start]:
                runs.append((start, i))
                start = i
        short = [(b - a, k) for k, (a, b) in enumerate(runs)
                 if b - a < (2 if out[a] == "woods" else least) and out[a] not in keep]
        if not short or len(runs) < 2:
            return out
        _, k = min(short)
        sides = [runs[j] for j in (k - 1, k + 1) if 0 <= j < len(runs)]
        a, b = max(sides, key=lambda run: run[1] - run[0])
        out[runs[k][0]:runs[k][1]] = [out[a]] * (runs[k][1] - runs[k][0])


def settle(values, reach=5):
    """One crop per field: the commonest crop within a few stations either way."""
    n = len(values)
    out = list(values)
    for i, value in enumerate(values):
        if value in CROPS:
            near = Counter(values[(i + k) % n] for k in range(-reach, reach + 1) if values[(i + k) % n] in CROPS)
            out[i] = max(near, key=lambda crop: (near[crop], crop == value))
    return out


def roads(track, osm, stations):
    """The mapped road under each station, and every junction, rail and water crossing."""
    under = {}
    crossings = []
    for element in osm:
        tags = element.get("tags", {})
        if element["type"] != "way" or "geometry" not in element:
            continue
        linear = tags.get("highway") or tags.get("railway") or tags.get("waterway")
        if not linear or tags.get("power"):
            continue
        samples = list(walk(track, element["geometry"], 70))
        if not samples:
            continue
        if "highway" in tags and tags["highway"] not in ("footway", "steps", "construction", "proposed"):
            for station, offset, _, agreement in samples:
                if offset < 14 and agreement > 0.86:
                    slot = int(station // STEP)
                    rank = (tags["highway"] in ("service", "cycleway", "path", "pedestrian", "track"), offset)
                    if slot not in under or rank < under[slot][0]:
                        under[slot] = (rank, tags)
        visits = defaultdict(list)
        for sample in sorted(samples):
            key = next((k for k in visits if abs(k - sample[0]) < 160), sample[0])
            visits[key].append(sample)
        for group in visits.values():
            nearest = min(group, key=lambda s: s[1])
            if nearest[1] > 9 or nearest[3] > 0.8:
                continue
            arms = {side for _, offset, side, _ in group if offset > 22}
            if "highway" in tags:
                if tags["highway"] in ("footway", "steps", "path", "cycleway", "track", "pedestrian"):
                    continue
                if tags["highway"] == "service" and not tags.get("name"):
                    continue
                kind = "crossroad" if arms == {-1, 1} else "t-left" if arms == {-1} else "t-right" if arms else ""
                if tags["highway"] == "motorway":  # an interstate is never met at grade: one road bridges the other
                    raised = tags.get("bridge", "no") != "no" or tags.get("layer", "0") not in ("0", "-1", "-2")
                    kind = "overhead" if raised else "underpass"
                    tags = dict(tags, name=re.sub(r"^I (\d+)", r"I-\1", (tags.get("ref") or "").split(";")[0]))
            elif "railway" in tags:
                kind = "rail" if tags["railway"] in ("rail", "light_rail") else ""
            else:
                kind = "river" if tags["waterway"] == "river" else "creek"
            if kind:
                crossings.append((round(nearest[0]), kind, short_name(tags.get("name", ""))))
    crossings.sort()
    def crossing_group(kind):
        if kind in ("crossroad", "t-left", "t-right"):
            return "road"
        if kind in ("river", "creek"):
            return "water"
        return kind

    merged = []
    for station, kind, name in crossings:
        last = merged[-1] if merged else None
        if last and station - last[0] < 40 and crossing_group(kind) == crossing_group(last[1]):
            if kind != last[1] and crossing_group(kind) == "road":
                last[1] = "crossroad"
            last[2] = last[2] or name
        else:
            merged.append([station, kind, name])
    return under, merged


def footprints(slug):
    path = CACHE / "buildings" / f"{slug}.csv"
    with path.open(newline="") as src:
        return [dict(row, id=f"b{n}") for n, row in enumerate(csv.DictReader(src))]


def describe(mark, farm, town, seed):
    """Guess what a footprint is from its shape and its neighbours."""
    area, long_side, short_side = float(mark["area_m2"]), float(mark["long_m"]), float(mark["short_m"])
    if float(mark["roundness"]) > 0.86 and int(mark["corners"]) >= 8 and area < 900:
        return "grain_bin", "small" if area < 45 else "medium" if area < 150 else "large"
    if area < 75:
        return "shed", "small"
    if town:
        if area < 420:
            return "house", "medium" if area < 220 else "large"
        return ("warehouse" if area > 2500 else "store"), "large" if area < 2500 else "huge"
    if area < 330 and long_side / max(1.0, short_side) < 2.4:
        return ("farmhouse" if farm else "house"), "medium" if area < 200 else "large"
    if area > 1500:
        return "pole_barn" if short_side < 30 else "warehouse", "huge"
    if farm and short_side >= 10 and long_side / short_side < 1.9 and seed % 3:
        return "barn", "medium" if area < 500 else "large"
    return "pole_barn", "medium" if area < 600 else "large"


def colours(kind, seed):
    base = "house" if kind in ("mobile_home", "garage", "apartment") else kind
    walls = pick(seed, WALLS[base]) if base in WALLS else ""
    roof = pick(seed // 7, ROOFS[base]) if base in ROOFS else ""
    return walls, roof


def poi_kind(tags):
    if tags.get("man_made") == "tower" and (tags.get("tower:type") in ("bell_tower", "clock", "observation")
                                            or "bell" in tags.get("name", "").lower()):
        return "tower"
    for key, table in POI_KINDS:
        if key in tags:
            if table is None:
                return "store"
            if tags[key] in table:
                return table[tags[key]]
    return ""


def turbines(track):
    path = CACHE / "turbines" / "uswtdb.zip"
    if not path.exists():
        return
    west, south, east, north = track.bbox(3200)
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".csv"))
        for row in csv.DictReader(io.TextIOWrapper(archive.open(name), encoding="latin1")):
            lon, lat = float(row["xlong"]), float(row["ylat"])
            if west <= lon <= east and south <= lat <= north:
                for station, offset, side in track.locate(lon, lat, 3000):
                    yield round(station), side, round(offset)


def scout_notes(slug):
    """Scout files for a course in the order they are applied, each over the ones before it.

    Hydrogen reports go last, and within each group a narrow pass goes after a broad one: a
    scout sent to one town looked harder at it than a scout sent along twenty kilometres."""
    notes = []
    for path in sorted((CACHE / "scouts").glob(f"{slug}-*.json")):
        try:
            notes.append((path.name, json.loads(path.read_text())))
        except ValueError as error:
            print(f"  skipped {path.name}: {error}", file=sys.stderr)

    def span(note):
        try:
            return float(note.get("to_m", 0)) - float(note.get("from_m", 0))
        except (TypeError, ValueError):
            return 0.0
    return sorted(notes, key=lambda item: ("hydrogen" in item[0], -span(item[1])))


SCOUT_COVER = {"crop": None, "pasture": "pasture", "hay": "hay", "lawn": "lawn", "yards": "yards",
               "shops": "shops", "campus": "campus", "lot": "lot", "industrial": "industrial",
               "water": "water", "marsh": "marsh", "scrub": "scrub", "golf": "golf", "cemetery": "cemetery",
               "woods": "woods", "treeline": None}


OTHERS = (("fountain", "fountain"), ("caboose", "caboose"), ("gazebo|bandstand", "gazebo"),
          ("parking (garage|deck|structure)", "parking"), ("fire station|fire department", "firehouse"),
          ("obelisk", "obelisk"),
          ("theatre|theater|cinema", "theatre"), ("library|city hall|town hall|lodge|museum|bank", "hall"),
          ("hotel|storey|story|office|tower block|high-rise", "apartment"),
          ("restaurant|diner|cafe|drive-thru", "restaurant"),
          ("commercial|store|shop|market|grocery|pharmacy", "store"),
          (r"(row|line|lot|collection) of (\w+ ){0,2}(cars|trucks|vehicles|pickups)|parked (cars|vehicles)|"
           r"(old|junk|junked|classic) (cars|vehicles)", "vehicles"),
          (r"\bdump truck\b", "dump_truck"), (r"\b(truck|pickup|lorry)\b", "truck"),
          (r"\bflag ?(pole|staff)\b", "flagpole"))
COUNTS = ("two", "three", "four", "five", "six", "seven", "eight")
SCOUT_KINDS = {"factory": "warehouse", "rail_crossing": "rail", "office": "apartment", "elevator": "grain_elevator"}
DRAWN = {"house", "farmhouse", "mobile_home", "garage", "barn", "pole_barn", "grain_bin", "silo", "grain_elevator",
         "church", "school", "store", "gas_station", "restaurant", "warehouse", "water_tower", "cell_tower", "pylon",
         "substation", "turbine", "cemetery", "pond", "bridge", "ballfield", "playground", "stadium", "tower",
         "courthouse", "apartment", "hall", "greenhouse", "shed", "pool", "sign", "fence", "lone_tree", "orchard",
         "fountain", "theatre", "depot", "firehouse", "chimney", "caboose", "gazebo", "shelter", "parking", "obelisk",
         "truck", "dump_truck", "vehicles", "flagpole"}


def scout_road(road):
    width, line = road.get("width", ""), road.get("centerline", "")
    if width == "path":
        return "path"
    if road.get("shoulder") == "curb":
        return "avenue" if width == "wide" else "street"
    if line in ("", "none"):
        return "lane"
    return "highway" if width == "wide" or line == "double-yellow" and road.get("shoulder") == "paved" else "road"


CROSSINGS = ("crossroad", "t-left", "t-right", "creek", "river", "rail", "underpass", "overhead")
BOARDS = ("park_sign", "town_sign")
ONLY = ("fountain", "cell_tower", "tower", "sign")  # a nameless copy of these is just clutter
GROUNDS = ("cemetery", "ballfield", "playground", "park_sign", "stadium", "pond")  # named open places
ONCE = ("church", "courthouse", "school", "water_tower", "grain_elevator", "theatre", "cemetery", "stadium",
        "gas_station", "firehouse", "obelisk", "caboose", "gazebo", "playground", "ballfield")  # two reports, one place


def plain(label):
    """A name as a local says it: "The Independent Order of Odd Fellows Cemetery" is the Odd Fellows Cemetery."""
    words = re.sub(r"[^a-z0-9 ]", "", label.lower().replace("&", " and ").replace("saint ", "st "))
    return re.sub(r"^(?:(?:the|independent order of|ioof)\s+)+", "", " ".join(words.split()))


def same_name(a, b, loose=True):
    """The same name, or (when `loose`) one name inside the other: "Odd Fellows Cemetery"."""
    a, b = plain(a), plain(b)
    short, long = sorted((a, b), key=len)
    return a == b or loose and len(short) >= 8 and short in long


def one_per_name(features):
    """One sign or building per name. Map and scout often name the same place twice, a few metres or
    a block apart and in slightly different words; the copy nearest the road speaks for the rest,
    under the shortest of the names. A park's own sign gives way to the park itself, and a scout's
    "Welcome to X" board to the town board for X."""
    named = [f for f in features if f[7] and f[2] not in CROSSINGS]
    gone, quiet = set(), set()
    for i, f in enumerate(named):
        if id(f) in gone or id(f) in quiet:
            continue
        group = [f] + [g for g in named[i + 1:] if g[0] - f[0] < 400 and id(g) not in gone and id(g) not in quiet
                       and (g[2] in BOARDS) == (f[2] in BOARDS) and same_name(f[7], g[7], g[2] == f[2])]
        if len(group) < 2:
            continue
        keep = min(group, key=lambda g: (g[3], g[0]))
        keep[7] = min((g[7] for g in group), key=len)
        for g in group:
            if g is not keep:
                if g[2] in BOARDS + ONLY or g[2] == keep[2] in ONCE and abs(g[0] - keep[0]) < 150:
                    gone.add(id(g))
                else:
                    g[7] = ""
                    quiet.add(id(g))
    places = [f for f in named if f[2] not in BOARDS and f[7] and id(f) not in gone]
    for f in named:
        if f[2] == "park_sign" and any(abs(p[0] - f[0]) < 400 and same_name(p[7], f[7]) for p in places):
            gone.add(id(f))
    for f in named:
        welcome = re.match(r"(?:welcome to|entering)\s+(?:the\s+)?(?:town of\s+|city of\s+)?(.+)", f[7], re.I) \
            if f[2] == "sign" else None
        if not welcome:
            continue
        board = next((b for b in named if b[2] == "town_sign" and abs(b[0] - f[0]) < 2500
                      and plain(b[7]) == plain(welcome.group(1))), None)
        if board:
            if f[0] < board[0]:  # the rider meets the real sign first, so that is where the town begins
                board[0] = f[0]
            gone.add(id(f))
    return sorted((f for f in features if id(f) not in gone), key=lambda f: (f[0], f[1], f[2]))


def build(slug):
    track = Track(slug)
    stations, profile = load_cover(slug)
    count = len(stations)
    osm = load_osm(slug)
    marks = [m for m in footprints(slug) if float(m["area_m2"]) >= 28]
    slot = lambda station: max(0, min(count - 1, int(station * count / track.length)))

    crowd = {side: [0] * count for side in ("left", "right")}
    for mark in marks:
        if float(mark["edge_m"]) <= 55 and float(mark["area_m2"]) >= 60:
            for i in range(slot(float(mark["station_m"])) - 2, slot(float(mark["station_m"])) + 3):
                crowd[mark["side"]][i % count] += 1

    sides = {}
    for side in ("left", "right"):
        raw = [classify(cover, crops, crowd[side][i]) for i, (cover, crops) in enumerate(profile[side])]
        cover = settle(steady(smooth([r[0] for r in raw])))
        sides[side] = [[cover[i], raw[i][1], raw[i][2] if raw[i][0] == cover[i] else 5, raw[i][3]]
                       for i in range(count)]
        start = 0
        for i in range(1, count + 1):  # one verge width per field, not one per station
            if i == count or cover[i] != cover[start]:
                for a in range(start, i, 16):
                    widths = sorted(s[2] for s in sides[side][a:min(i, a + 16)])
                    for s in sides[side][a:min(i, a + 16)]:
                        s[2] = widths[len(widths) // 2]
                start = i
        beyond = steady(smooth([s[1] for s in sides[side]]), 4, ())
        rows = smooth([s[3] for s in sides[side]])
        for i, s in enumerate(sides[side]):
            s[1], s[3] = beyond[i], "" if s[0] in ("woods", "water") else rows[i]
            if slug in HILLY and s[1] == "woods":
                s[1] = "hill"
    for start, end, cover in OVERRIDES.get(slug, ()):
        for i in range(slot(start), slot(end - 1) + 1):
            for side in ("left", "right"):
                if sides[side][i][0] != "water":
                    sides[side][i][0], sides[side][i][2] = cover, 4 if cover == "shops" else 8

    under, crossings = roads(track, osm, stations)
    road, name, bridge = [], [], []
    for i in range(count):
        tags = under.get(int(stations[i] // STEP), (None, {}))[1]
        beside = [sides[side][i][0] for side in ("left", "right")]
        town = any(c in ("yards", "shops", "campus") for c in beside) or all(c in BUILT for c in beside)
        kind = tags.get("highway", "")
        if kind in ("cycleway", "path", "pedestrian", "track", "footway"):
            road.append("path")
        elif kind in ("motorway", "trunk", "primary", "secondary"):
            road.append("avenue" if town else "highway")
        elif kind == "tertiary":
            road.append("street" if town else "road")
        else:
            road.append("street" if town else "lane")
        name.append(short_name(tags.get("name", "")))
        wet = all(profile[side][i][0][:2].count("w") >= 1 and profile[side][i][0][:4].count("w") >= 2
                  for side in ("left", "right"))
        bridge.append(tags.get("bridge", "no") not in ("no", "") or wet)
    road = steady(smooth(road), 6, ())
    for station, kind, _ in crossings:  # even a small creek is crossed on a short bridge or culvert
        if kind in ("creek", "river"):
            bridge[slot(station)] = True
    for i in range(1, count):  # a name missing between two matching neighbours is a mapping gap
        if not name[i]:
            name[i] = name[i - 1] if i + 1 < count and name[(i + 1) % count] in ("", name[i - 1]) else ""
    canopy = []
    for i in range(count):
        close = [profile[side][i][0][:2].count("T") >= 1 and sides[side][i][0] == "woods"
                 for side in ("left", "right")]
        canopy.append("tunnel" if all(close) else "partial" if any(close) else "open")
    poles = []
    for i in range(count):
        seed = sum(map(ord, name[i])) if name[i] else int(stations[i] // 1600)
        town = sides["left"][i][0] in ("shops", "campus") or sides["right"][i][0] in ("shops", "campus")
        poles.append("none" if town or road[i] == "path" or seed % 5 == 0 else ("left", "right")[seed % 2])

    # Buildings beside the road.
    features = []
    by_side = defaultdict(list)
    for mark in marks:
        by_side[mark["side"]].append(mark)
    named = {}
    for element in osm:
        tags = element.get("tags", {})
        kind = poi_kind(tags)
        where = element.get("center") or ({"lon": element["lon"], "lat": element["lat"]} if "lon" in element else None)
        if not where and element.get("geometry"):
            geo = element["geometry"]
            where = {"lon": sum(p["lon"] for p in geo) / len(geo), "lat": sum(p["lat"] for p in geo) / len(geo)}
        if not where:
            continue
        if tags.get("place") in PLACE_RADIUS:
            hits = track.locate(where["lon"], where["lat"], PLACE_RADIUS[tags["place"]])
            for station, offset, _ in hits:
                if tags["place"] == "city" and abs(offset) > 1000:
                    continue  # skirting a city a mile from its centre is not arriving in it
                # Walk back to where the rider first comes within sight of the place.
                x, y = track.to_xy(where["lon"], where["lat"])
                enter = station
                while enter > station - 2 * PLACE_RADIUS[tags["place"]]:
                    px, py, _, _ = track.point(enter % track.length)
                    if math.hypot(px - x, py - y) > PLACE_RADIUS[tags["place"]] * 0.8:
                        break
                    enter -= 50
                features.append([round(enter % track.length), "right", "town_sign", 4, "", "", "",
                                 tags.get("name", "").upper()])
            continue
        if not kind and not (tags.get("leisure") in ("park", "nature_reserve", "golf_course") and tags.get("name")):
            continue
        reach = 420 if kind in TALL else 170
        for station, offset, side in track.locate(where["lon"], where["lat"], reach):
            side_name = "left" if side < 0 else "right"
            if not kind:
                features.append([round(station), side_name, "park_sign", 6, "", "", "", tags["name"]])
                continue
            match = min((m for m in by_side[side_name] if abs(float(m["station_m"]) - station) < 30
                         and abs(float(m["centre_m"]) - offset) < 30),
                        key=lambda m: abs(float(m["station_m"]) - station) + abs(float(m["centre_m"]) - offset),
                        default=None)
            label = tags.get("name", "")
            if match:
                named[match["id"]] = (kind, label)
            elif kind in ("pylon", "cell_tower", "water_tower", "cemetery", "ballfield", "playground",
                          "fountain", "chimney", "silo", "church", "gas_station", "stadium", "depot"):
                features.append([round(station), side_name, kind, max(2, round(offset - 4)), "", "", "", label])

    farm_near = defaultdict(bool)
    for side, group in by_side.items():
        for mark in group:
            area = float(mark["area_m2"])
            if area >= 330 or (float(mark["roundness"]) > 0.86 and int(mark["corners"]) >= 8):
                for other in group:
                    if abs(float(other["station_m"]) - float(mark["station_m"])) < 110:
                        farm_near[other["id"]] = True
    placed = {}
    for mark in marks:
        station, edge = float(mark["station_m"]), float(mark["edge_m"])
        i = slot(station)
        cover = sides[mark["side"]][i][0]
        town = cover in ("yards", "shops", "campus", "lot", "industrial") and crowd[mark["side"]][i] >= 3
        if edge > (TOWN_REACH if town else RURAL_REACH):
            continue
        seed = int(abs(float(mark["lon"])) * 1e6) ^ int(float(mark["lat"]) * 1e6)
        kind, size = describe(mark, farm_near[mark["id"]] and not town, town, seed)
        label = ""
        if mark["id"] in named:
            kind, label = named[mark["id"]]
        if kind == "shed" and (town or edge > 70):
            continue
        walls, roof = colours(kind, seed)
        placed[mark["id"]] = [round(station), mark["side"], kind, max(2, round(edge - 3)), size, walls, roof, label]
    # In a built-up street a building standing behind another cannot be seen.
    for side, group in by_side.items():
        front = sorted((m for m in group if m["id"] in placed), key=lambda m: float(m["edge_m"]))
        for mark in front:
            if mark["id"] not in placed or crowd[side][slot(float(mark["station_m"]))] < 4:
                continue
            for other in front:
                if other["id"] in placed and other is not mark and \
                        float(other["edge_m"]) > float(mark["edge_m"]) + 14 and \
                        abs(float(other["station_m"]) - float(mark["station_m"])) < float(mark["long_m"]) / 2 + 3 \
                        and placed[other["id"]][2] not in TALL and not placed[other["id"]][7]:
                    del placed[other["id"]]

    for station, side, offset in turbines(track):
        features.append([station, "left" if side < 0 else "right", "turbine", offset, "", "", "", ""])
    for station, kind, label in crossings:
        features.append([station, "", kind, 0, "", "", "", label])

    # What the scouts saw overrules what the maps imply.
    spotted = []
    for file_name, note in scout_notes(slug):
        for section in note.get("sections", []):
            a, b = slot(section.get("from_m", 0)), slot(max(section.get("from_m", 0), section.get("to_m", 0) - 1))
            for i in range(a, b + 1):
                for side in ("left", "right"):
                    seen = section.get(side) or {}
                    cover = seen.get("cover", "")
                    if cover not in SCOUT_COVER:
                        continue
                    current = sides[side][i]
                    if cover == "treeline":
                        if current[0] in ("woods", "water"):
                            current[0] = "meadow"
                        current[3] = "line"
                    elif cover == "crop":
                        if current[0] not in CROPS:
                            current[0] = "corn" if int(stations[i] // 800 + (side == "left")) % 2 else "soy"
                        current[3] = ""
                    else:
                        current[0], current[3] = SCOUT_COVER[cover], ""
                    if isinstance(seen.get("edge_m"), (int, float)):
                        current[2] = max(2, min(60, round(seen["edge_m"])))
                    beyond = seen.get("beyond")
                    if beyond in ("open", "woods", "town", "water", "hill"):
                        current[1] = beyond
                    elif beyond == "treeline":
                        current[1] = "woods"
                if section.get("canopy") in ("open", "partial", "tunnel"):
                    canopy[i] = section["canopy"]
                if isinstance(section.get("road"), dict):
                    road[i] = scout_road(section["road"])
                    said = " ".join(str((section.get(side) or {}).get("note") or "") for side in ("left", "right"))
                    if re.search(r"brick[- ](paved|street|paving|pavers)|paved (in|with) brick", said, re.I):
                        road[i] = "brick"
                if section.get("poles") in ("left", "right", "both", "none"):
                    poles[i] = section["poles"]
        for feature in note.get("features", []):
            kind = feature.get("kind", "")
            if kind == "other":  # scouts file towers, fountains and sculptures under "other"
                words = f"{feature.get('label') or ''} {feature.get('note') or ''}".lower()
                kind = next((kind for pattern, kind in OTHERS if re.search(pattern, words)), "")
            kind = SCOUT_KINDS.get(kind, kind)
            said = f"{feature.get('label') or ''} {feature.get('note') or ''}".lower()
            if kind == "tower" and re.search(r"lattice|communications|cell|radio|antenna|mast", said):
                kind = "cell_tower"
            elif kind in ("hall", "shed") and re.search(r"picnic shelter|pavilion|\bshelter\b", said):
                kind = "shelter"
            elif kind == "tower" and "obelisk" in said:
                kind = "obelisk"
            elif kind == "truck" and re.search(r"\bdump\b", said):
                kind = "dump_truck"
            floors = re.search(r"\b(\d+|single|one|two|three|four|five|six|seven|eight)(?:\s*-\s*(\d+))?[- ]stor(?:e)?y",
                               said)
            if floors and kind in ("hall", "apartment", "parking", "store", "school") and feature.get("size"):
                told = floors.group(2) or floors.group(1)
                told = int(told) if told.isdigit() else 1 if told in ("single", "one") else COUNTS.index(told) + 2
                feature = dict(feature, size=f"{feature['size']}/{min(12, told)}")
            where = feature.get("at_m")
            detail = [feature.get("size") or "", feature.get("walls") or "", feature.get("roof") or "",
                      feature.get("label") or ""]
            if kind == "rail" and isinstance(where, (int, float)):
                if not any(f[2] == "rail" and abs(f[0] - where) < 120 for f in features):
                    features.append([round(where) % round(track.length), "", "rail", 0, "", "", "", detail[3]])
                continue
            if kind not in DRAWN:
                continue
            if kind == "bridge" and isinstance(where, (int, float)) and \
                    any(k == "overhead" and abs(st - where) < 80 for st, k, _ in crossings):
                continue  # the interstate's bridge over the road, already drawn from the map
            if kind == "bridge" and feature.get("side") not in ("left", "right") and isinstance(where, (int, float)):
                # The bridge the road itself crosses: a span of parapets, and its name if it has one.
                reach = {"medium": 1, "large": 2, "huge": 4}.get(detail[0], 0)
                for i in range(slot(where) - reach, slot(where) + reach + 1):
                    bridge[i % count] = True
                at = round(where) % round(track.length)
                shield = any(k == "underpass" and abs(st - where) < 120 for st, k, _ in crossings)
                if detail[3] and not shield and not any(f[7] == detail[3] and abs(f[0] - at) < 150 for f in features):
                    features.append([at, "right", "bridge", 0, detail[0], "", "", detail[3]])
                continue
            if feature.get("id") in placed:
                row = placed[feature["id"]]
                if row[7] and row[2] in GROUNDS and kind != row[2] and not detail[3]:
                    # The map hung a cemetery's name on the shed that stands in it: the shed is the scout's,
                    # the cemetery keeps its name.
                    features.append([row[0], row[1], row[2], row[3], "", "", "", row[7]])
                    row[7] = ""
                row[2] = kind
                for n, value in enumerate(detail, 4):
                    row[n] = value or row[n]
            elif (not feature.get("id") or detail[3]) and feature.get("side") in ("left", "right") and \
                    isinstance(feature.get("at_m"), (int, float)):
                # No footprint to hang it on, or one the builder dropped: a named place is kept regardless.
                at = round(feature["at_m"]) % round(track.length)
                back = feature.get("setback_m")
                back = 20 if not isinstance(back, (int, float)) else round(back) if kind == "bridge" else max(2, round(back))
                same = [f for f in features if f[2] == kind and f[1] == feature["side"] and abs(f[0] - at) < 60
                        and abs(f[3] - back) < 25]
                for f in same:  # a later scout's sighting replaces an earlier scout's, never a mapped one
                    if any(f is s for s in spotted):
                        features.remove(f)
                        spotted[:] = [s for s in spotted if s is not f]
                        same = [s for s in same if s is not f]
                if not same:
                    features.append([at, feature["side"], kind, back, *detail])
                    spotted.append(features[-1])
                    # "cluster of 5 large silver grain bins" is one sighting but five things to draw.
                    note_text = feature.get("note") or ""
                    told = re.search(r"\b(two|three|four|five|six|seven|eight|[2-8])\s+(?:[\w-]+\s+){0,3}?(?:bins|silos)\b",
                                     note_text, re.I)
                    if kind in ("grain_bin", "silo") and told and "first of" not in note_text.lower():
                        number = told.group(1).lower()
                        number = int(number) if number.isdigit() else COUNTS.index(number) + 2
                        gap = {"huge": 15, "large": 12}.get(detail[0], 9)
                        for k in range(1, number):  # two staggered rows, as bins stand round a grain leg
                            features.append([(at + k * gap // 2) % round(track.length), feature["side"], kind,
                                             back + (k % 2) * gap, *detail[:3], ""])
                            spotted.append(features[-1])
        for crossing in note.get("crossings", []):
            if crossing.get("name") and isinstance(crossing.get("at_m"), (int, float)):
                water = crossing.get("kind") in ("creek", "river", "bridge") or \
                    re.search(r"\b(creek|river|run|branch|fork|ditch|drain)\b", crossing["name"], re.I)
                for f in features:  # a road's name goes on a junction, a stream's on a creek
                    if not f[7] and f[2] in (("creek", "river") if water else ("crossroad", "t-left", "t-right")) \
                            and abs(f[0] - crossing["at_m"]) < 70:
                        f[7] = short_name(crossing["name"])

    # Scouts draw finer than the land cover does, and their seams fall between its fields: settle them again.
    for side in ("left", "right"):
        for s, cover in zip(sides[side], steady([s[0] for s in sides[side]], 3)):
            s[0] = cover
    canopy = steady(canopy, 3, ())
    poles = steady(poles, 4, ())
    # A crossroads store with its gravel lot is not a main street: a short run of "shops" on one side of a
    # country road is drawn as the lot, and the store itself as a building.
    for side, other in (("left", "right"), ("right", "left")):
        cover = [s[0] for s in sides[side]]
        start = 0
        for i in range(1, count + 1):
            if i == count or cover[i] != cover[start]:
                if cover[start] == "shops" and i - start < 6 and \
                        not any(sides[other][j][0] in ("shops", "yards") for j in range(start, i)):
                    for j in range(start, i):
                        sides[side][j][0] = "lot"
                start = i
    for i in range(count):  # a row of storefronts stands on a kerbed street, whatever the map calls it
        if road[i] in ("lane", "road") and "shops" in (sides["left"][i][0], sides["right"][i][0]):
            road[i] = "street"

    features += placed.values()
    # No road meets an interstate where one bridges the other: a junction mapped right there is a ramp
    # or a carriageway, not a turning.
    grade = [(f[0], f[7]) for f in features if f[2] in ("underpass", "overhead")]
    features = [f for f in features if not (f[2] in ("crossroad", "t-left", "t-right") and
                                            any(abs(f[0] - at) < 60 and f[7] in ("", ref) for at, ref in grade)
                                            or f[2] == "bridge" and f[3] < 30 and any(abs(f[0] - at) < 120
                                                                                     for at, _ in grade))]
    # A building at the start line is found on the way out and again on the way home; keep the first.
    early = {(f[1], f[2], f[4], f[5], f[6], f[7]) for f in features if f[0] < 150}
    features = [f for f in features
                if not (f[0] > track.length - 150 and f[1] and (f[1], f[2], f[4], f[5], f[6], f[7]) in early)]
    for f in features:  # "Stone Hall (STON)" reads as "Stone Hall" from the saddle; nobody reads a car park's name
        f[7] = re.sub(r"\s*\([A-Z0-9 &-]+\)$", "", f[7]).strip()
        if re.search(r"\bparking( area| lot)?$", f[7], re.I) and f[2] != "parking" or \
                re.match(r"(unnamed|no name|private (drive|road))\b", f[7], re.I) or \
                re.fullmatch(r"(drainage |open |field )?(ditch|canal|culvert|creek|stream|drain|tributary)", f[7], re.I) or \
                re.search(r"\b(ditch|culvert)\b", f[7], re.I):
            f[7] = ""
    features = [list(f) for f in sorted({tuple(f) for f in features})]
    features = one_per_name(features)
    kept, parks = [], -10 ** 6
    for f in features:
        if f[2] == "park_sign":
            if f[0] - parks < 350 or f[7].endswith(" Area"):
                continue
            parks = f[0]
        if f[2] == "bridge" and f[3] < 8 and (not f[7] or any(
                g[2] in ("creek", "river") and g[7] and abs(g[0] - f[0]) < 80 for g in features)):
            continue  # the road's own bridge is drawn from the section; only its name is a landmark, and
            # where the stream's sign already stands it says enough
        kept.append(f)
    features = kept

    for start_m, end_m, road_kind, mall_name, left_cover, right_cover in MALL_OVERRIDES.get(slug, ()):
        for i in range(count):
            d_m = i * track.length / count
            if start_m <= d_m < end_m:
                road[i], name[i], poles[i] = road_kind, mall_name, "none"
                sides["left"][i][0] = left_cover
                sides["right"][i][0] = right_cover
    for m_dist, m_side, m_kind, m_label, repl in LANDMARK_OVERRIDES.get(slug, ()):
        if m_dist is None:
            if not any(f[7] == m_label for f in features):
                features.append(list(repl))
            continue
        for idx, f in enumerate(features):
            if abs(f[0] - m_dist) <= 15 and f[1] == m_side and f[2] == m_kind and (not m_label or f[7] == m_label):
                features[idx:idx + 1] = [list(repl)] if repl else []
                break
    features.sort(key=lambda f: f[0])

    rows = []
    for i in range(count):
        row = ("/".join((s[0], s[1], str(s[2]), s[3])).rstrip("/") for s in (sides["left"][i], sides["right"][i]))
        rows.append((*row, canopy[i], road[i], poles[i], "1" if bridge[i] else "", name[i]))
    sections = [(0, rows[0])]
    for i in range(1, count):
        if rows[i] != sections[-1][1]:
            sections.append((round(i * track.length / count), rows[i]))
    return sections, features


def main():
    chosen = sys.argv[1:] or ROUTES
    kept = {"roadsides": [], "landmarks": []}
    for stem in kept:
        if (DATA / f"{stem}.csv.gz").exists() or (DATA / f"{stem}.csv").exists():
            with open_table(stem) as src:
                table = list(csv.reader(src))
            if table and table[0][-1] in ("name", "label"):  # keep other courses as they are
                kept[stem] = [row for row in table[1:] if row[0] not in chosen]
    for slug in chosen:
        sections, features = build(slug)
        kept["roadsides"] += [[slug, start, *row] for start, row in sections]
        kept["landmarks"] += [[slug, *feature] for feature in features]
        print(slug, len(sections), "sections,", len(features), "landmarks", Counter(f[2] for f in features).most_common(8))
    order = {slug: n for n, slug in enumerate(ROUTES)}
    headers = {"roadsides": ["route", "start_m", "left", "right", "canopy", "road", "poles", "bridge", "name"],
               "landmarks": ["route", "distance_m", "side", "kind", "setback_m", "size", "walls", "roof", "label"]}
    for stem, rows in kept.items():
        rows.sort(key=lambda row: (order.get(row[0], 99), int(row[1])))
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(headers[stem])
        writer.writerows(rows)
        (DATA / f"{stem}.csv.gz").write_bytes(gzip.compress(buf.getvalue().encode("utf-8"), compresslevel=9, mtime=0))


if __name__ == "__main__":
    main()
