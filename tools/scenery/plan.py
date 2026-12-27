"""Ground plans: a stretch of a course redrawn from the map, straightened along the ride.

    python tools/scenery/plan.py fetch [route ...]     # download the map extract and aerial into the cache
    python tools/scenery/plan.py build [route ...]     # rewrite data/plans.csv.gz
    python tools/scenery/plan.py preview <route> <png> # the straightened plan as a picture

Where a course crosses a place too intricate for a roadside and a setback (a street known building
by building, a campus of lawns, plazas and crossing walks), the game draws it from a plan instead:
what lies on the ground at every half metre of the ride, the paint on the road, every wall that can
be seen from the saddle, and every tree, lamp and bench where it really stands (see docs/scenery.md).

Map data (c) OpenStreetMap contributors, ODbL. Buildings it lacks come from the Microsoft Global ML
Building Footprints, ODbL. Ground the map leaves blank is told apart as lawn
or paving from USGS NAIP aerial photography (public domain). Needs Pillow.
"""
import csv
import gzip
import io
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_right
from collections import Counter
from multiprocessing import Pool
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

import buildings
from common import CACHE, DATA, EARTH, USER_AGENT, Track, open_table

OSM = "https://api.openstreetmap.org/api/0.6/map.json"
NAIP = "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage"
OUTLINE_SIZE = 4000  # pixels each way of the mask of mapped buildings
NAIP_SIZE = 3900     # pixels along the longer side of the aerial
GRAIN = 0.25         # metres per pixel of the working map
AXIS_STEP = 2.0      # metres of ride between rows of the axis table
AXIS_EASE = (4.0, 60.0)  # the axis keeps to within this many metres of the course, with corners of this radius
# Four copies of the ground, each coarser and wider than the last, so that a screen row far ahead
# shows what most of the ground it covers is: (metres of ride per row, metres per cell, metres to each side).
LEVELS = ((0.5, 0.25, 64.0), (2.0, 0.5, 128.0), (8.0, 1.0, 256.0), (32.0, 2.0, 384.0))
SHARP = 0.1          # metres to which the edges of the nearest level are written
GROUND_PARTS = 12    # shares the finest copy of the ground is built in, side by side
WALL_PARTS = 24      # shares the walls are built in, side by side
PIECE = 6.0          # longest stretch of wall drawn as one flat piece
SIGHT = 340.0        # how far ahead a rider sees
WALL_REACH = 150.0   # walls further than this from the ride are left out
TREE_REACH = 90.0
SMALL_REACH = 34.0   # benches, racks, lamps and bins

# Surfaces: concrete walk, asphalt, grass, tan pavers, brick pavers, concrete bike path, asphalt bike lane,
# mulch, flower bed, water, building, shrubs, yellow line, joint in the paving, fountain floor, road, kerb.
SURFACES = "cagpkbdmfwxhyjeru"
C, A, G, P, K, B, D, M, F, W, X, H, Y, J, E, R, U = range(17)
NONE, CROSSING = 255, 254  # while the map is drawn: ground no shape covers, and a bike crossing
FOLD = {F: G, U: C, J: C, Y: B}  # narrow marks, and the surface they count as from afar

LANE = 3.3           # metres to a traffic lane
DRIVES = {"service": 5.0}  # paved without kerbs or lines
STREETS = {"living_street": 7.0, "residential": 8.0, "unclassified": 8.0, "tertiary": 9.0, "secondary": 11.0,
           "primary": 8.0, "primary_link": 5.0, "secondary_link": 5.0, "tertiary_link": 5.0}
MARK_REACH = 60.0    # paint further than this from the ride is left out
MAX_DROP = 1.25      # metres of street rise a building holds on one floor before a long one steps
MIN_SPLIT_SPAN = 38.0  # shorter buildings keep one level floor across their whole width
TERRACE_SIDE = 6.0   # metres of a terrace's side wall drawn where it stands above the one below
TERRACE_SPAN = 20.0  # approximate length of each terrace on a very long hillside building
MARK_MOUTH = 1.0     # metres short of the edge of a street that meets it where a line stops
MARK_LEAST = 12.0    # no shorter stretch of line is painted
HEDGE = "hedge/flat/0"  # a clipped hedge or the edge of a bed of shrubs, drawn as a low green wall
HEDGE_REACH = 40.0
PARAPET = "parapet/flat/0"  # the low concrete wall along the edge of a bridge
TRUSS = "truss/flat/0"  # the steel sides of a truss bridge
TRUSSES = {74495157}  # the John T. Myers Pedestrian Bridge
RAILING = "railing/flat/0"  # a black railing or fence
MOSAIC = "mosaic/flat/0"  # State Street's, with coloured glass along the top
FENCE_REACH = 45.0
DECK_EDGE = 0.6      # metres of a bridge's deck outside the way it carries
OVERHANG = 1.6       # a tree's crown is at most this many times as wide as its trunk stands from the rider's line
WOOD_GAP = 7.0       # metres between the trees of a wood
WOOD_REACH = 60.0
BUSH_GAP = 3.0       # metres between the shrubs standing in a bed
SHADE = 150          # near infrared below this, of 255, is ground in shadow
CROWN = 0.47         # a tree's crown as a share of the distance from its trunk to the tip of its shadow
# Ground the map leaves blank, cleaned up so that it reads as a few plain shapes (metres):
LAWN_LEAST = 2.5     # no lawn, and no gap in a lawn, narrower than this
LAWN_AREA = 25.0     # square metres: no smaller patch of lawn, and no smaller hole in one
ISLAND = 100.0       # square metres: an island of paving inside a junction, up to this, is street
PAVING_LEAST = 1.25  # a strip of unmapped paving narrower than this goes to the road or lawn beside it
POCKET = 3.0         # unmapped paving in a notch of a street or car park this deep or less is part of it
JUNCTION = 5.0       # and in a junction, this deep or less, within this of the edge of its widest street
LOT_LEAST = 9.0      # unmapped paving at least this wide,
LOT_WALK = 3.5       # past a pavement this wide along the street, is a parking lot or a yard: asphalt
KERB = 0.5           # the kerb and gutter along a street

# What a rider would call each building, how many storeys stand above ground and what it is built of.
# Storeys come from the map where it has them; these are the campus's landmarks, checked against photographs.
#   name fragment: (label, storeys, walls, roof)
BUILDINGS = {
    "late-for-class": {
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
        "Hall of Electrical Engineering": ("Electrical Engineering", 4, "brick", "tile"),
        "Materials Science and Electrical": ("Materials & Electrical Engineering", 3, "brick", "tile"),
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

# The same for buildings whose look matters off the malls, by OpenStreetMap id: (label, wall style).
# Drawn after photographs where Wikimedia Commons has them: Triple XXX's orange and black boards, the cream
# plaster and brown awning of Harry's and Von's, Louis Sullivan's bank, the Varsity, Rawls Hall, Young Hall and
# River Market. Storeys come from the map or from letting pages.
STYLES = {
    116427250: ("", "d8742a/flat/2/stripes/28262a"),  # Triple XXX
    116427228: ("", "c9b79a/flat/1/shop/b8322c"),                  # McDonald's
    301931864: ("University Terrace", "5c483f/slate/4/hall/cdc0a2"),
    843163261: ("Hub", "6a6e74/flat/12/panels/bb9a5c"),
    604071163: ("Rise on Chauncey", "56595e/flat/16/panels/d9d9d6"),
    344865995: ("Hub Chauncey", "8c523e/flat/13/split/d3cfc6"),
    71497499: ("", "8f5844/flat/2/veranda/d6d2c4"),  # the shops up the steps at 134 West State Street
    71497490: ("Chipotle", "7c3f33/flat/1/shop/8a2f24"),
    116427263: ("Purdue State Bank", "86503f/flat/1/bank/3a7a5c"),
    116427239: ("", "b58a68/flat/2/shop/6d3b2e"),
    71497514: ("", "8c4a3a/flat/3/shop/a03c34"),
    116427223: ("", "b8a88c/flat/1/shop/a32f2c"),                  # Jimmy John's
    116427249: ("", "8a4a3a/flat/3/shop/6a2a2e"),  # Target and Brothers
    116427236: ("Harry's & Von's", "dbd4b6/flat/2/awning/5a4034"),
    116427226: ("", "94503e/flat/3/shop/8c2f3a"),
    116427224: ("", "7e483c/flat/3/split/cfcac0"),  # Mad Mushroom
    117396593: ("Rawls Hall", "cfc2a6/flat/4/hall/cfc2a6"),
    117396625: ("The Varsity", "7d4337/flat/3/hall/d8d2c4"),
    117396621: ("University Book Store", "9c4a35/flat/1/canopy/c6b797"),  # brick, tan piers and parapet, white metal awnings
    117396581: ("Young Hall", "aebcb8/flat/10/glass/7fa9a2"),
    117396623: ("Krannert Building", "c4baa4/flat/7/slits/c4baa4"),
    117146490: ("Purdue Memorial Union", "9e5a45/slate/3/hall/9e5a45"),
    158307900: ("", "cdc3ae/flat/1/hall/cdc3ae"),                  # Hicks Library is under the lawn
    117396617: ("St. Thomas Aquinas", "b48a6a/slate/1/church/b48a6a"),
    117396592: ("", "9a5a48/slate/3/hall/9a5a48"),
    116427242: ("River Market", "8e604b/slate/4/arcade/ddd5c3"),
    116427251: ("State Street Towers", "b9a88e/flat/7/flats/8f7a62"),
    283273587: ("Hilton Garden Inn", "54585e/flat/6/panels/dcd8cc"),
    860777066: ("", "e2ddd2/flat/1/shop/c4302b"),                  # Speedway
    116427259: ("", "b9aea4/flat/1/shop/6a3a86"),  # Taco Bell
    555857540: ("Hampton Inn", "936955/flat/4/split/d6c4b0"),
    888185694: ("MARQ", "6f829c/flat/5/panels/dedad0"),
    888185693: ("", "8f8f90/flat/6/flats/b0694d"),  # Renaissance Place
    283537189: ("", "7d4a3a/flat/5/flats/93919c"),
    888185695: ("", "9a5240/flat/4/shop/355a42"),  # City Lofts
    283273584: ("Tippecanoe County Courthouse", "d2d0c4/slate/3/columns/e6e4da"),
    283537204: ("Clear River Church", "96594a/flat/2/hall/96594a"),
    567556192: ("", "96594a/flat/2/hall/96594a"),  # Clear River Church, north building
    283537202: ("", "a8604a/flat/4/shop/3c4a42"),  # the milling company of 1884
    13928949: ("Wabash Landing", "ddd6c6/flat/2/shop/b8282c"),
    301932787: ("Wang Hall", "8a6450/flat/4/arcade/cfc8b8"),
    301932784: ("", "7d4a3e/slate/2/hall/7d4a3e"),  # University Lutheran Church
    860901812: ("", "e3d08c/slate/2/house/e0b83a"),  # Purdue Lutheran Ministry
    332361174: ("", "5a3a34/flat/2/hall/d8d0bc"),  # Bailey Hall
    860826642: ("", "e8e8e4/slate/2/house/8c9094"),  # Shoemaker Cooperative
    581700404: ("", "b59a80/slate/3/flats/e6e2d8"),  # Crestview
    581739532: ("", "b59a80/slate/3/flats/e6e2d8"),  # Crestview
    -4186189473: ("", "9a5240/flat/3/shop/355a42"),             # Third Street's block facing the courthouse
    -3: ("", "a8705a/flat/2/shop/2f4a63"),
    -1: ("", "c9d2d2/flat/6/glass/6f98a4"),                     # Rawls Hall's stair tower
    -2: ("", "b9c4c2/tile/4/glass/6f9c9c"),  # Neil Armstrong Hall's corner, under its copper-red roof
    -4: ("", "dbd4b6/flat/3/awning/5a4034"),  # Von's taller east wing
    116427262: ("", "b9a27e/flat/1/shop/7a3a32"),
    1040699621: ("", "8b8a88/flat/1/shop/2f5f4a"),
    -5: ("", "d6cfba/flat/4/columns/d6cfba"),  # Hovde Hall's stone front
    508846031: ("Wilmeth Active Learning Center", "9e5440/tile/3/panels/d2c8b4"),
}
# Colours for the rest, picked by id so that they never change.
SIDING = ("d9d4c6", "c8bfa8", "a9b1b0", "b7a58a", "8f9c98", "ddd8cc", "a0624c", "c9c2b4")
DOORS = ("7a2f2a", "2f4a63", "355a42", "5a4636")
BLOCKS = (("a4583f", "c9b594"), ("8f8f90", "b0694d"), ("c3b08e", "7d5a48"), ("9b6a52", "8d9296"), ("b9b3a6", "6f7a80"))
SHOPS = (("9a5240", "355a72"), ("b9a27e", "7a3a32"), ("8b8a88", "2f5f4a"), ("a8785a", "8a2f2c"))

FOUNTAIN = (40.428646, -86.913787)  # the Engineering Fountain

PLANS = {
    "late-for-class": {
        # The whole lap, beginning and ending in the middle of the Columbia Street bridge, where nothing stands
        # beside the road: State Street up Chauncey Hill, the malls, Northwestern Avenue, Wiggins Street, the
        # old US 231 bridge, Third Street and Columbia Street. "loop" says that the end meets the start.
        "start": -750.0, "end": 5167.5, "loop": True,
        "bbox": (40.4146, -86.9214, 40.4350, -86.8885),
        # Off the malls the course file already follows the map's own bike paths and streets, so there the line is
        # the course itself with its corners rounded: (from station, to station).
        "course": [(-750.0, 840.0), (1822.0, 5167.5)],
        # Streets ridden in the traffic lane: (from station, to station, metres right of the middle of the way).
        "drive": [(-774.0, -450.0, 2.0), (-150.0, -95.0, 3.0), (2560.0, 5191.5, 2.0)],
        # The line the plan is straightened along: (lat, lon, station or None, corner radius in metres).
        # A station pins that point of the lap to that place; between pins the lap is spread evenly.
        # It keeps to the bike path up Memorial and Centennial Malls, sweeps past the Engineering
        # Fountain in one broad bend and runs out along Stadium Mall. The course file follows a route
        # planner that hops between parallel walks and makes a 27 m out-and-back on Centennial Mall,
        # so it is some 80 m longer than the ground it covers.
        "axis": [  # the malls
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
        "lanes": [(-438.0, -256.0, "d", 0.6), (-96.0, 846.0, "d", 0.6),  # the State Street bike path
                  (856.0, 1084.0, "by", 0.75), (1088.0, 1292.0, "d", 0.75), (1446.0, 1799.0, "cj", 1.3)],
        # Where the lamps carry hanging flower baskets: Centennial Mall.
        "baskets": [(1054.0, 1366.0)],
        # The bearing the shadows in the aerial fall towards.
        "shadows": 263.0,
        # South of this latitude a bike path is pale concrete with a yellow centre line; north of it,
        # a lane of dark asphalt.
        "concrete_below": 40.42610,
        # Boxes (south, west, north, east) where broad paving the map does not name is a plaza: the malls.
        "plazas": [(40.42422, -86.9185, 40.4316, -86.9118)],
        "mall_west": -86.9185, "mall_east": -86.9130, "mall_south": 40.42422,
        # Cycleways by way id: (surface, metres wide, centre line).
        # The paths that cross Stadium Mall are concrete like its walks.
        "cycleways": {283274214: ("c", 5.6, "j"), 283274990: ("c", 3.3, ""), 867502610: ("c", 3.3, ""),
                      932656682: ("c", 3.3, ""), 932656683: ("c", 3.3, "")},
        # Hand-measured surfaces the map has only as a line or not at all.
        "paint": [
            ("disc", "p", *FOUNTAIN, 15.6),         # the ring of paving round the basin
            ("disc", "e", *FOUNTAIN, 9.3),
        ],
        # Walks by way id that are wider than a footway usually is: the fountain's eight spokes.
        "widths": {283274222: 5.0, 1429891890: 5.0, 283274225: 5.0, 932656611: 5.0, 1429891889: 5.0,
                   339674766: 6.5, 283274221: 4.5, 1429891892: 4.5, 283274217: 4.5, 283274223: 4.5,
                   1429891894: 4.5, 1429891895: 4.5, 283274227: 4.5, 643200739: 3.0},
        # Parts of buildings that stand out from the rest, drawn in their own style (see STYLES):
        # the glass stair tower of Rawls Hall and the glass corner of Neil Armstrong Hall. The third is a shop on
        # the corner of State Street and Northwestern Avenue that only the aerial shows, the fourth Von's east wing
        # and the fifth the stone front of Hovde Hall.
        "annexes": {
            -1: [(40.42365, -86.91008), (40.42365, -86.91027), (40.42384, -86.91027), (40.42384, -86.91008)],
            -3: [(40.42405, -86.90833), (40.42441, -86.90833), (40.42441, -86.90809), (40.42405, -86.90809)],
            -4: [(40.42364, -86.90885), (40.42389, -86.90885), (40.42389, -86.90857), (40.42364, -86.90857)],
            -5: [(40.42796, -86.91424), (40.42805, -86.91406), (40.42814, -86.91416), (40.42805, -86.91434)],
            -2: [(40.43115, -86.91425), (40.43090, -86.91403), (40.43082, -86.91416), (40.43105, -86.91448)],
        },
        # Outlines from the footprints that are no building: the open roof over the Speedway's pumps.
        "without": {-4209690223},
        # Ground the map leaves blank that the aerial shows under tall trees, as rings of (lat, lon).
        "woods": [[(40.42290, -86.90640), (40.42350, -86.90640), (40.42350, -86.90570), (40.42290, -86.90570)]],
        # Things the map has no node for, or that deserve their own drawing:
        # (painter, lat, lon, variant, size %, caption).
        "things": [
            ("eng_fountain", *FOUNTAIN, 0, 100, "Engineering Fountain"),
            ("bell", 40.427280, -86.914068, 0, 125, "Purdue Bell Tower"),
            ("root_beer", 40.422640, -86.905365, 0, 70, "Triple XXX"),  # the sign on Triple XXX's roof
            ("dome", 40.418670, -86.893660, 0, 100, ""),                # the courthouse's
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
    """Everything OpenStreetMap has in the plan's box, in tiles small enough for its API."""
    kinds = {"node": {}, "way": {}, "relation": {}}

    def tile(south, west, north, east):
        url = f"{OSM}?bbox={west:.5f},{south:.5f},{east:.5f},{north:.5f}"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=90) as src:
                found = json.load(src)["elements"]
        except urllib.error.HTTPError as error:
            if error.code != 400 or min(north - south, east - west) <= 0.00001:
                raise
            lat, lon = (south + north) / 2, (west + east) / 2  # too much for one answer
            for box in ((south, west, lat, lon), (south, lon, lat, east), (lat, west, north, lon), (lat, lon, north, east)):
                tile(*box)
            return
        for element in found:
            kinds[element["type"]][element["id"]] = element

    tile(*PLANS[slug]["bbox"])
    nodes, ways, relations = kinds["node"], kinds["way"], kinds["relation"]
    for way in ways.values():
        way["geometry"] = [{"lat": nodes[n]["lat"], "lon": nodes[n]["lon"]} for n in way["nodes"] if n in nodes]
    for relation in relations.values():
        for member in relation["members"]:
            if member["type"] == "way":
                member["geometry"] = ways[member["ref"]]["geometry"] if member["ref"] in ways else []
    elements = [node for node in nodes.values() if "tags" in node] + [*ways.values(), *relations.values()]
    dest = CACHE / "osm" / f"{slug}-plan.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"elements": elements}))
    fetch_outlines(slug, elements)
    fetch_aerial(slug)
    return dest


def fetch_outlines(slug, elements):
    """Buildings OpenStreetMap does not have, from Microsoft's footprints: those that overlap no mapped building."""
    south, west, north, east = PLANS[slug]["bbox"]
    size = OUTLINE_SIZE
    px = lambda lon, lat: ((lon - west) / (east - west) * size, (north - lat) / (north - south) * size)  # noqa: E731
    mapped = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mapped)
    for element in elements:
        if tag(element, "building"):
            for ring in rings(element)[0]:
                if len(ring) >= 3:
                    draw.polygon([px(*p) for p in ring], fill=255)
    folder = CACHE / "buildings"
    folder.mkdir(parents=True, exist_ok=True)
    wanted = {buildings.quadkey(lat, lon) for lat in (south, north) for lon in (west, east)}
    with open(buildings.fetch(buildings.INDEX, folder / "index.csv")) as src:
        links = {row["QuadKey"]: row["Url"] for row in csv.DictReader(src) if row["QuadKey"] in wanted}
    out = []
    for key, url in sorted(links.items()):
        with gzip.open(buildings.fetch(url, folder / f"{key}.csv.gz"), "rt") as src:
            for line in src:
                first = buildings.FIRST.search(line)
                if not first or not (west < float(first[1]) < east and south < float(first[2]) < north):
                    continue
                found = json.loads(line)
                ring, tall = found["geometry"]["coordinates"][0], found["properties"].get("height", -1.0)
                xs, ys = zip(*(px(*p) for p in ring))
                left, top = int(min(xs)), int(min(ys))
                mask = Image.new("L", (int(max(xs)) - left + 2, int(max(ys)) - top + 2), 0)
                ImageDraw.Draw(mask).polygon([(x - left, y - top) for x, y in zip(xs, ys)], fill=255)
                own = mask.histogram()[255]
                both = ImageChops.multiply(mask, mapped.crop((left, top, left + mask.width, top + mask.height)))
                if own and both.histogram()[255] < 0.15 * own:
                    lon, lat = (sum(p[i] for p in ring[:-1]) / (len(ring) - 1) for i in (0, 1))
                    out.append({"type": "way", "id": -int(lat * 1e5 % 1e5) * 100000 - int(-lon * 1e5 % 1e5),
                                "tags": {"building": "yes", "building:levels": str(max(1, min(6, round(tall / 3.6))))},
                                "geometry": [{"lon": x, "lat": y} for x, y in ring]})
    (CACHE / "osm" / f"{slug}-outlines.json").write_text(json.dumps(out))
    return out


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
        self.cells = {}  # path segments by the 40 m squares they touch
        for i, ((ax, ay), (bx, by)) in enumerate(zip(path, path[1:])):
            for k in range(int(math.hypot(bx - ax, by - ay) / 20.0) + 2):
                f = min(1.0, k * 20.0 / (math.hypot(bx - ax, by - ay) or 1.0))
                self.cells.setdefault((int((ax + (bx - ax) * f) // 40), int((ay + (by - ay) * f) // 40)), set()).add(i)

    def near(self, x, y, reach):
        """Whether a place may lie within *reach* metres of the line: a quick test that errs on the side of yes."""
        cells = self.cells
        n = int(reach // 40) + 1
        cx, cy = int(x // 40), int(y // 40)
        return any((gx, gy) in cells for gx in range(cx - n, cx + n + 1) for gy in range(cy - n, cy + n + 1))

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
        cx, cy = int(x // 40), int(y // 40)
        near, reach = set(), 1
        while not near or reach < 3:
            for gx in range(cx - reach, cx + reach + 1):
                for gy in range(cy - reach, cy + reach + 1):
                    near |= self.cells.get((gx, gy), set())
            reach += 1
            if reach > 60:
                break
        for i in sorted(near):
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


def course_points(track, first, last, within=0.9, radius=14.0):
    """The course file between two stations, thinned to the corners it turns by more than *within* metres,
    each rounded to *radius*: (x, y, corner radius, station)."""
    length = track.length
    rows = []
    for lap in (-1, 0):
        rows += [(lap * length + d, x, y) for d, (x, y) in zip(track.dist, track.xy)]
    rows = [row for row in rows if first <= row[0] <= last]
    for edge, at in ((first, 0), (last, len(rows))):
        x, y, _, _ = track.point(edge % length)
        rows.insert(at if at == 0 else len(rows), (edge, x, y))

    def thin(lo, hi):
        (_, ax, ay), (_, bx, by) = rows[lo], rows[hi]
        span = math.hypot(bx - ax, by - ay) or 1.0
        gap, at = max(((abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / span, i)
                       for i, (_, x, y) in enumerate(rows[lo + 1:hi], lo + 1)), default=(0.0, lo))
        return thin(lo, at)[:-1] + thin(at, hi) if gap > within else [lo, hi]

    return [(rows[i][1], rows[i][2], radius, rows[i][0]) for i in thin(0, len(rows) - 1)]


def lines(track, spec):
    """The plan's axis and the rider's own line, both in the track's metres."""
    malls = [(*track.to_xy(lon, lat), radius or 9.0, station) for lat, lon, station, radius in spec["axis"]]
    (a0, a1), (b0, b1) = spec["course"]
    # The axis leaves out the course's small jogs from walk to street and back, which the rider's own line
    # keeps: every kink in the axis would sweep the ground far to either side across the view.
    before, after = course_points(track, a0, a1, *AXIS_EASE), course_points(track, b0, b1, *AXIS_EASE)
    points = before + malls + after
    axis = Line([p[:3] for p in points], [(i, p[3]) for i, p in enumerate(points) if p[3] is not None])
    fx, fy = track.to_xy(FOUNTAIN[1], FOUNTAIN[0])
    before, after = course_points(track, a0, a1), course_points(track, b0, b1)
    ridden = [p[:3] for p in before]
    for a, b, radius in spec["ride"]:
        if a > 90:  # a bearing and a distance from the fountain
            ridden.append((fx + b * math.sin(math.radians(a)), fy + b * math.cos(math.radians(a)), radius))
        else:
            ridden.append((*track.to_xy(b, a), radius))
    return axis, Line(ridden + [p[:3] for p in after])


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
    if not spec.get("loop"):
        out[0] = out[-1] = 0.0
    for first, last, right in spec.get("drive", ()):
        for n in range(count):
            station = spec["start"] + n * AXIS_STEP
            ease = min(1.0, max(0.0, min(station - first, last - station) / 24.0))
            out[n] += right * ease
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

            near = next((table[n] + side * k * GRAIN for k in range(27) for side in (1, -1)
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
    if not spec.get("loop"):
        out[0] = out[-2] = out[-1] = 0.0  # on the course at both ends; the end can fall between the last two rows
    return out


# --- the working map --------------------------------------------------------------------

def tag(element, key):
    return element.get("tags", {}).get(key)


def street_width(element):
    """Metres between the kerbs of a street: its lanes, or what is usual for its kind."""
    try:
        lanes = int(tag(element, "lanes") or 0)
    except ValueError:
        lanes = 0
    kind = tag(element, "highway")
    return max(STREETS[kind], lanes * LANE + 0.8) if lanes else STREETS[kind]


def deck_width(element):
    """Metres of a bridge taken up by the way it carries."""
    if tag(element, "highway") in STREETS:
        return street_width(element)
    return mapped_width(element) or (5.0 if tag(element, "highway") == "cycleway" else 2.6)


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


def is_wood(element):
    return tag(element, "natural") == "wood" or tag(element, "landuse") == "forest"


def is_green(element):
    return tag(element, "landuse") == "grass" or is_wood(element)


def is_deck(element):
    """Whether a way is carried by a bridge."""
    return element["type"] == "way" and tag(element, "bridge") == "yes" and tag(element, "highway") is not None


def is_building(element):
    return bool(tag(element, "building")) and tag(element, "building") != "roof" and not tag(element, "man_made") \
        and closed(element)


class Blocks:
    """A north-up picture of surfaces, *grain* metres to the pixel."""

    def __init__(self, data, w, h, x0, y1, grain):
        self.bytes, self.w, self.h, self.x0, self.y1, self.grain = data, w, h, x0, y1, grain

    def at(self, x, y):
        col, row = int((x - self.x0) / self.grain), int((self.y1 - y) / self.grain)
        if 0 <= col < self.w and 0 <= row < self.h:
            return self.bytes[row * self.w + col]
        return G


class Map(Blocks):
    """Every surface around the plan painted on one north-up picture, a quarter metre to the pixel."""

    def __init__(self, slug, track, axis, elements, spec):
        self.track = track
        xs, ys = [p[0] for p in axis.pts], [p[1] for p in axis.pts]
        pad = LEVELS[-1][2] + 30.0
        self.x0, self.y1 = min(xs) - pad, max(ys) + pad
        self.w, self.h = int((max(xs) + pad - self.x0) / GRAIN), int((self.y1 - (min(ys) - pad)) / GRAIN)
        self.image = Image.new("P", (self.w, self.h), NONE)
        draw = ImageDraw.Draw(self.image)
        ways = [e for e in elements if e["type"] in ("way", "relation") and "tags" in e]
        widths = spec.get("widths", {})

        def area(element, code):
            outer, inner = rings(element)
            outer = [[self.px(*p) for p in ring] for ring in outer if len(ring) >= 3]
            inner = [[self.px(*p) for p in ring] for ring in inner if len(ring) >= 3]
            if not outer:
                return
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

        def stroke(points, code, width, capped=True):
            """A line *width* metres wide with round joints and, if *capped*, round ends."""
            wide = max(1, round(width / GRAIN))
            if len(points) >= 2:
                draw.line(points, fill=code, width=wide)
                if wide > 2:
                    for x, y in points if capped else points[1:-1]:
                        draw.ellipse((x - wide / 2, y - wide / 2, x + wide / 2, y + wide / 2), fill=code)

        def way_px(element):
            return [self.px(p["lon"], p["lat"]) for p in element.get("geometry", ())]

        streets = [e for e in ways if e["type"] == "way" and tag(e, "highway") in STREETS and tag(e, "area") != "yes"]
        self.streets = [e for e in streets if len(e.get("geometry", ())) >= 2]
        for e in ways:
            if tag(e, "amenity") == "parking" and closed(e):
                area(e, A)
        for e in ways:
            if tag(e, "highway") in DRIVES and e["type"] == "way" and tag(e, "area") != "yes":
                stroke(way_px(e), A, widths.get(e["id"], DRIVES[tag(e, "highway")]))
        for e in ways:
            if closed(e) and is_green(e):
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
        for e in ways:
            if tag(e, "cycleway") == "crossing" and tag(e, "highway") == "cycleway" and e["type"] == "way":
                stroke(way_px(e), CROSSING, min(3.0, mapped_width(e) or 2.7))
        for e in streets:
            stroke(way_px(e), R, widths.get(e["id"], street_width(e)))
        # Junctions: round every node where three or more arms of street meet, as far as the widest arm reaches.
        arms, reach = Counter(), {}
        for e in self.streets:
            nodes = e["nodes"]
            for k, (n, p) in enumerate(zip(nodes, e["geometry"])):
                arms[n] += 1 if k in (0, len(nodes) - 1) else 2
                half = widths.get(e["id"], street_width(e)) / 2
                reach[n] = (max(reach.get(n, (0,))[0], half), self.px(p["lon"], p["lat"]))
        self.junctions = Image.new("L", self.image.size, 0)
        hubs = ImageDraw.Draw(self.junctions)
        for n, count in arms.items():
            if count >= 3:
                (x, y), r = reach[n][1], (reach[n][0] + JUNCTION) / GRAIN
                hubs.ellipse((x - r, y - r, x + r, y + r), fill=255)
        lined, lanes = [], []
        for e in ways:
            if tag(e, "cycleway") == "crossing":
                continue  # its lines are painted on the road: see marks()
            if tag(e, "highway") == "cycleway" and e["type"] == "way":
                known = spec.get("cycleways", {}).get(e["id"])
                geometry = e.get("geometry", ())
                for a, b in zip(geometry, geometry[1:]):
                    south = (a["lat"] + b["lat"]) / 2 < spec.get("concrete_below", 0.0)
                    mall = spec["mall_west"] < a["lon"] < spec["mall_east"] and a["lat"] > spec["mall_south"]
                    code, width, line = known or (("d", min(3.0, mapped_width(e) or 2.7), "") if not mall
                                                  else ("b", mapped_width(e) or 3.3, "y") if south
                                                  else ("d", mapped_width(e) or 3.3, ""))
                    points = [self.px(a["lon"], a["lat"]), self.px(b["lon"], b["lat"])]
                    lanes.append((points, SURFACES.index(code), width))
                    if line:
                        lined.append((points, SURFACES.index(line)))
        # Where the middle of a bike path runs over a street the path is a crossing of it, and so is the metre
        # of it either side.
        street = codes(self.image, {R})
        paths, middles = Image.new("L", self.image.size, 0), Image.new("L", self.image.size, 0)
        for points, code, width in lanes:
            stroke(points, code, width)
            ImageDraw.Draw(paths).line(points, fill=255, width=max(1, round(width / GRAIN)))
            ImageDraw.Draw(middles).line(points, fill=255, width=1)
        reach = round((1.0 + max((width for _, _, width in lanes), default=0) / 2) / GRAIN)
        across = ImageChops.multiply(paths, grow(ImageChops.multiply(middles, street), reach))
        self.image.paste(CROSSING, (0, 0), across.convert("1"))
        for e in ways:
            if closed(e):
                if tag(e, "natural") == "scrub" or tag(e, "barrier") == "hedge":
                    area(e, H)
                elif tag(e, "leisure") == "garden":
                    area(e, F)
        for e in ways:
            if closed(e) and (tag(e, "natural") == "water" or tag(e, "amenity") == "fountain"):
                area(e, W)
        # Bridges carry their ways over the water and over the streets below.
        decks = [e for e in ways if is_deck(e)]
        for e in decks:
            stroke(way_px(e), C, deck_width(e) + 2 * DECK_EDGE, capped=False)
        for e in decks:
            if tag(e, "highway") in STREETS:
                stroke(way_px(e), R, street_width(e))
        for points, code in lined:
            stroke(points, code, 0.3)
        for e in ways:
            if is_building(e):
                area(e, X)
        for shape in spec.get("paint", ()):
            self.paint(draw, shape)
        self.blanks(slug, spec)
        self.kerbs()
        self.bytes, self.grain = self.image.tobytes(), GRAIN

    def aerial(self, slug, spec):
        """Where the aerial shows plants, as a mask with soft edges."""
        south, west, north, east = spec["bbox"]
        photo = Image.open(CACHE / "osm" / f"{slug}-plan.png").convert("RGB")
        infrared, red, _ = photo.split()
        # Plants reflect far more infrared than red; a shadow reflects little of either.
        green = ImageChops.subtract(infrared, red.point(lambda v: min(255, int(v * 1.3))))
        green = ImageChops.multiply(green.point(lambda v: 255 if v else 0),
                                    infrared.point(lambda v: 255 if v > 70 else 0))
        track = self.track
        kx = GRAIN / track.kx / (east - west) * photo.width
        ky = GRAIN / EARTH / (north - south) * photo.height
        left = (track.lon0 + self.x0 / track.kx - west) / (east - west) * photo.width
        top = (north - (track.lat0 + self.y1 / EARTH)) / (north - south) * photo.height
        return green.transform((self.w, self.h), Image.AFFINE, (kx, 0, left, 0, ky, top),
                               resample=Image.BILINEAR, fillcolor=255)

    def blanks(self, slug, spec):
        """Fill the ground no mapped shape covers: lawn or paving as the aerial shows, in plain shapes.

        The aerial is the only witness there, and it is noisy: a tree crown over a walk looks like lawn,
        and the streets are as pale as the walks. So the plants are smoothed into lawns no narrower than
        LAWN_LEAST and no smaller than LAWN_AREA; a notch of blank paving in a street or car park, or an
        island of it in a junction, becomes street or car park; and a thin strip of blank paving goes to
        the street or lawn beside it. Mapped shapes are never changed."""
        image = self.image
        blank = codes(image, {NONE})
        plants = self.aerial(slug, spec).filter(ImageFilter.GaussianBlur(2)).point(lambda v: 255 if v >= 128 else 0)
        lawn = ImageChops.lighter(ImageChops.multiply(plants, blank), codes(image, {G}))
        reach = round(LAWN_LEAST / 2 / GRAIN)
        lawn = shrink(grow(shrink(lawn, reach), 2 * reach), reach)
        least = LAWN_AREA / GRAIN ** 2
        paint_runs(lawn, [piece for piece in regions(lawn) if area(piece) < least], 0)
        lawn = ImageChops.multiply(lawn, blank)
        paving = ImageChops.subtract(blank, lawn)
        touches = touching(grow(ImageChops.subtract(ImageChops.invert(lawn), paving), 1))
        paint_runs(lawn, [piece for piece in regions(paving) if area(piece) < least and not touches(piece)], 255)
        paving = ImageChops.subtract(blank, lawn)
        hub = ImageChops.multiply(ImageChops.multiply(close(codes(image, {R}), JUNCTION), self.junctions), paving)
        image.paste(R, (0, 0), hub.convert("1"))
        paving = ImageChops.subtract(paving, hub)
        for code in (R, A):
            pocket = ImageChops.multiply(close(codes(image, {code}), POCKET), paving)
            image.paste(code, (0, 0), pocket.convert("1"))
            paving = ImageChops.subtract(paving, pocket)
        street = codes(image, {R})
        image.paste(R, (0, 0), ImageChops.multiply(codes(image, {CROSSING}), close(street, POCKET)).convert("1"))
        # An island of paving in the middle of a junction, with only street round it.
        loose = ImageChops.lighter(paving, codes(image, {C, P, K, B, D, U, CROSSING}))
        touches = touching(grow(ImageChops.invert(ImageChops.lighter(loose, codes(image, {R}))), 1))
        islands = [piece for piece in regions(loose) if area(piece) < ISLAND / GRAIN ** 2 and not touches(piece)]
        paint_runs(image, islands, R)
        paint_runs(paving, islands, 0)
        reach = round(PAVING_LEAST / 2 / GRAIN)
        strip = ImageChops.subtract(paving, grow(shrink(paving, reach), reach))
        for code, mask in ((R, codes(image, {R})), (G, lawn)):
            take = ImageChops.multiply(strip, grow(mask, 2 * reach + 1))
            image.paste(code, (0, 0), take.convert("1"))
            strip = ImageChops.subtract(strip, take)
        image.paste(G, (0, 0), lawn.convert("1"))
        # What is left in broad pieces away from the streets and the malls is yards and parking.
        reach = round(LOT_LEAST / 2 / GRAIN)
        lots = ImageChops.subtract(codes(image, {NONE}), grow(codes(image, {R, U}), round(LOT_WALK / GRAIN)))
        for lat, lon, north, east in spec.get("plazas", ()):
            (x0, y0), (x1, y1) = self.px(lon, north), self.px(east, lat)
            lots.paste(0, (int(x0), int(y0), int(x1), int(y1)))
        lots = grow(shrink(lots, reach), reach)
        image.paste(A, (0, 0), ImageChops.multiply(lots, codes(image, {NONE})).convert("1"))
        image.paste(C, (0, 0), codes(image, {NONE}).convert("1"))

    def kerbs(self):
        """One kerb of even width wherever a street meets anything but other asphalt or a crossing."""
        image = self.image
        road = codes(image, {R})
        near = road.filter(ImageFilter.GaussianBlur(KERB / GRAIN)).point(lambda v: 255 if v >= 32 else 0)
        edge = ImageChops.multiply(ImageChops.subtract(near, road), codes(image, set(range(256)) - {R, A, X, W, CROSSING}))
        image.paste(U, (0, 0), edge.convert("1"))
        image.paste(D, (0, 0), codes(image, {CROSSING}).convert("1"))

    def coarse(self, cell, fold):
        """The map in blocks of *cell* metres, each holding the surface that covers most of it. Joints and painted
        lines count as the surface they lie on; with *fold*, so do kerbs, and flower beds count as lawn."""
        factor = max(1, round(cell / GRAIN))
        image = self.image.point([FOLD.get(code, code) if fold or code not in (U, F) else code for code in range(256)])
        size = (math.ceil(self.w / factor), math.ceil(self.h / factor))
        most, found = Image.new("L", size, 0), Image.new("L", size, G)
        for code in range(len(SURFACES)):
            share = codes(image, {code}).reduce(factor)
            found.paste(code, (0, 0), ImageChops.subtract(share, most).point(lambda v: 255 if v else 0).convert("1"))
            most = ImageChops.lighter(most, share)
        return Blocks(found.tobytes(), size[0], size[1], self.x0, self.y1, factor * GRAIN)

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



def codes(image, wanted):
    """A mask of the pixels of a map whose surface is one of *wanted*."""
    return image.point([255 if code in wanted else 0 for code in range(256)], "L")


def regions(mask):
    """The separate pieces of a mask, each a list of (row, from, to) runs of its pixels."""
    w = mask.width
    data = mask.tobytes()
    parent, runs, above = [], [], []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for y in range(mask.height):
        here = []
        k = 0
        for found in re.finditer(rb"[^\x00]+", data[y * w:(y + 1) * w]):
            a, b = found.span()
            n = len(runs)
            runs.append((y, a, b))
            parent.append(n)
            while k < len(above) and above[k][1] < a:  # pieces touching at a corner are one
                k += 1
            j = k
            while j < len(above) and above[j][0] <= b:
                ra, rb = root(above[j][2]), root(n)
                if ra != rb:
                    parent[rb] = ra
                j += 1
            if j > k:
                k = j - 1
            here.append((a, b, n))
        above = here
    pieces = {}
    for n, run in enumerate(runs):
        pieces.setdefault(root(n), []).append(run)
    return list(pieces.values())


def paint_runs(image, pieces, code):
    draw = ImageDraw.Draw(image)
    for piece in pieces:
        for y, a, b in piece:
            draw.line((a, y, b - 1, y), fill=code)


def area(piece):
    return sum(b - a for _, a, b in piece)


def touching(mask):
    """A test of whether any pixel of a piece lies on a mask."""
    w, data = mask.width, mask.tobytes()
    return lambda piece: any(data.find(255, y * w + a, y * w + b) >= 0 for y, a, b in piece)


def grow(mask, reach):
    """A mask spread by *reach* pixels every way, a square at a time."""
    for radius in ((reach, 0), (0, reach)):
        mask = mask.filter(ImageFilter.BoxBlur(radius)).point(lambda v: 255 if v else 0)
    return mask


def close(mask, metres):
    """A mask with every notch and gap up to *metres* deep filled in."""
    reach = round(metres / GRAIN)
    return shrink(grow(mask, reach), reach)


def shrink(mask, reach):
    """A mask eaten back by *reach* pixels every way."""
    for radius in ((reach, 0), (0, reach)):
        mask = mask.filter(ImageFilter.BoxBlur(radius)).point(lambda v: 255 if v == 255 else 0)
    return mask


# --- the plan ---------------------------------------------------------------------------

def ground(axis, world, spec, level, part=0, parts=1):
    """One list of surface codes per row of ride at a level, from the far left to the far right, for one share of the rows.

    The nearest level reads the map itself. The others read a copy of it in blocks of their own cell, where
    each block holds what covers most of it (joints and painted lines count as the surface they lie on
    and, in the furthest two, so do kerbs, while flower beds count as lawn), vote along their row, and are then calmed (see calm)."""
    start, end = spec["start"], spec["end"]
    bands = [(s0, s1, d0, d1, SURFACES.index(code), {SURFACES.index(c) for c in over})
             for s0, s1, d0, d1, code, over in spec.get("bands", ())]
    step, cell, half = LEVELS[level]
    blocks = world.coarse(cell, fold=level >= 2) if level else world

    def surface(station, d, x, y, ux, uy):
        found = blocks.at(x + d * uy, y - d * ux)
        for s0, s1, d0, d1, code, over in bands:
            if s0 <= station < s1 and d0 <= d < d1 and found in over:
                return code
        return found

    along = max(2, round(step / max(cell, 0.5)))
    cells = int(2 * half / cell)
    rows = []
    count = math.ceil((end - start) / step - 1e-9)
    for n in range(count * part // parts, count * (part + 1) // parts):
        places = []
        for k in range(along):
            station = min(end - 0.01, start + (n + (k + 0.5) / along) * step)
            places.append((station, *axis.at(station)))
        row = bytearray(cells)
        for j in range(cells):
            d = (j + 0.5) * cell - half
            votes = [surface(station, d, x, y, ux, uy) for station, x, y, ux, uy in places]
            # A kerb is narrower than a row is long: it is kept wherever any sample finds it.
            row[j] = U if U in votes else Counter(votes).most_common(1)[0][0]
        rows.append(bytes(row))
    return calm(rows) if level else rows


def calm(rows):
    """Far rows as a few plain blocks: each cell takes what most of the cells around it hold, and a run of one
    cell or one row joins what lies beside it."""
    out = []
    for n, row in enumerate(rows):
        near = rows[max(0, n - 1):n + 2]
        cells = bytearray(row)
        for j in range(len(row)):
            votes = Counter(r[k] for r in near for k in range(max(0, j - 1), min(len(row), j + 2)))
            code, count = votes.most_common(1)[0]
            if count > votes[row[j]]:
                cells[j] = code
        for j in range(1, len(cells) - 1):
            if cells[j - 1] != cells[j] != cells[j + 1]:
                cells[j] = cells[j - 1]
        out.append(cells)
    for above, row, below in zip(out, out[1:], out[2:]):
        for j, code in enumerate(row):
            if above[j] == below[j] != code:
                row[j] = above[j]
    return [bytes(row) for row in out]


def smooth(rows, cell, half):
    """The rows as run lengths of SHARP, each edge averaged with where it lies in the rows around it.

    That turns the staircase a slanted kerb makes on the grid back into a straight line."""
    edges = [[(j * cell, row[j - 1], row[j]) for j in range(1, len(row)) if row[j] != row[j - 1]] for row in rows]

    def follow(n, by, edge):
        place, found = edge[0], []
        for k in range(1, 5):
            if not 0 <= n + by * k < len(rows):
                break
            near = [e[0] for e in edges[n + by * k] if e[1:] == edge[1:] and abs(e[0] - place) <= 0.8]
            if not near:
                break
            place = min(near, key=lambda p: abs(p - place))
            found.append(place)
        return found

    out = []
    for n, row in enumerate(rows):
        text, done = [], 0
        places = [0.0] + [edge[0] for edge in edges[n]] + [2 * half]
        for i, edge in enumerate(edges[n], 1):
            pairs = [p for pair in zip(follow(n, -1, edge), follow(n, 1, edge)) for p in pair]
            place = (edge[0] + sum(pairs)) / (1 + len(pairs))
            # No run is squeezed below half its width, so a kerb stays one unbroken line.
            place = min(max(place, (places[i - 1] + edge[0]) / 2), (edge[0] + places[i + 1]) / 2)
            place = round(place / SHARP)
            if place > done:
                text.append(f"{SURFACES[edge[1]]}{place - done}")
                done = place
        text.append(f"{SURFACES[row[-1]]}{round(2 * half / SHARP) - done}")
        out.append("".join(text))
    return out


def runs(row):
    text, start = [], 0
    for j in range(1, len(row) + 1):
        if j == len(row) or row[j] != row[start]:
            text.append(f"{SURFACES[row[start]]}{j - start}")
            start = j
    return "".join(text)


def load(slug):
    elements = json.loads((CACHE / "osm" / f"{slug}-plan.json").read_text())["elements"]
    spec = PLANS[slug]
    outlines = json.loads((CACHE / "osm" / f"{slug}-outlines.json").read_text())
    elements += [e for e in outlines if e["id"] not in spec.get("without", ())]
    for n, ring in enumerate(spec.get("woods", ())):
        geometry = [{"lat": lat, "lon": lon} for lat, lon in (*ring, ring[0])]
        elements.append({"type": "way", "id": -100 - n, "tags": {"natural": "wood"}, "geometry": geometry})
    for ident, ring in spec.get("annexes", {}).items():
        geometry = [{"lat": lat, "lon": lon} for lat, lon in (*ring, ring[0])]
        elements.append({"type": "way", "id": ident, "tags": {"building": "yes"}, "geometry": geometry})
    return elements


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
        if spec.get("loop"):  # from the end of the lap a rider looks on into its start
            lap = spec["end"] - spec["start"]
            self.eyes += [(at - lap, x, y) for at, x, y in self.eyes if at > spec["end"] - SIGHT]
            self.eyes.sort()

    def clear(self, ax, ay, bx, by):
        """Whether no building stands between two places, looking every 1.2 metres."""
        world = self.world
        data, wide, grain = world.bytes, world.w, world.grain
        steps = int(math.hypot(bx - ax, by - ay) / 1.2)
        if steps < 2:
            return True
        col, row = (ax - world.x0) / grain, (world.y1 - ay) / grain
        dc, dr = (bx - ax) / grain / steps, (ay - by) / grain / steps
        # Far steps first: what hides a wall is mostly the building beside it.
        for k in range(steps - 1, 0, -1):
            if data[int(row + dr * k) * wide + int(col + dc * k)] == X:
                return False
        return True

    def sees(self, station, x, y, facing=None):
        """Whether a rider somewhere up to SIGHT before a place has a clear line to it."""
        lo = bisect_right(self.eyes, (station - SIGHT,))
        for at, ex, ey in reversed(self.eyes[lo:bisect_right(self.eyes, (station + 8.0, math.inf))]):
            if facing and (ex - x) * facing[0] + (ey - y) * facing[1] <= 0:
                continue
            if self.clear(ex, ey, x, y):
                return True
        return False


def footprint(element):
    ring = max(rings(element)[0], key=len, default=[])
    k = EARTH * math.cos(math.radians(ring[0][1])) if ring else 1.0
    return abs(sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(ring, ring[1:]))) / 2 * k * EARTH if ring else 0.0


def building_style(slug, element):
    """(label, storeys, wall style) of a building."""
    if element["id"] in STYLES:
        label, style = STYLES[element["id"]]
        return label, int(style.split("/")[2]), style
    name, kind = tag(element, "name") or "", tag(element, "building")
    known = next((value for key, value in BUILDINGS.get(slug, {}).items() if key in name), None)
    try:
        storeys = int(float(tag(element, "building:levels") or 0))
    except ValueError:
        storeys = 0
    if known:
        label, floors, wall, roof = known
        storeys = max(1, min(16, storeys or floors))
        return label, storeys, f"{wall}/{roof}/{storeys}"
    pick, size = element["id"] % 9973, footprint(element)
    if kind == "parking" or tag(element, "amenity") == "parking":
        style = ("b9b4a8", "flat", storeys or 4, "garage", "b9b4a8")
    elif kind in ("university", "school", "college"):
        style = ("brick", "tile" if size > 900 else "flat", storeys or 3, "hall", "brick")
    elif kind == "church" or tag(element, "amenity") == "place_of_worship":
        style = ("a9745a", "slate", 1, "church", "a9745a")
    elif tag(element, "amenity") in ("fraternity", "social_centre"):
        style = (("9a5a48", "b7a58a", "8c4a3a")[pick % 3], "slate", storeys or 3, "hall", "brick")
    elif kind in ("retail", "commercial") or tag(element, "shop") or tag(element, "amenity"):
        wall, accent = SHOPS[pick % len(SHOPS)]
        style = (wall, "flat", storeys or (1 if size < 500 else 2), "shop", accent)
    elif kind == "apartments" and size > 260 or size > 700:
        wall, accent = BLOCKS[pick % len(BLOCKS)]
        # Only State Street's have shops on the ground floor.
        shops = element["geometry"][0]["lat"] < 40.4245 if element.get("geometry") else False
        style = (wall, "flat", storeys or 3, "flats" if shops else "hall", accent)
    else:  # the wooden houses of the blocks round campus
        style = (SIDING[pick % len(SIDING)], "slate", storeys or (1 if size < 70 else 2), "house", DOORS[pick % len(DOORS)])
    storeys = max(1, min(16, int(style[2])))
    return "", storeys, "/".join((style[0], style[1], str(storeys), *style[3:]))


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


def walls(slug, track, axis, sight, elements, spec, part=0, parts=1):
    """Every stretch of outside wall a rider can see, as flat pieces in ribbon coordinates."""
    start, end = spec["start"], spec["end"]
    pieces, names = [], []

    def height(station):
        station %= track.length
        i = min(max(0, bisect_right(track.dist, station) - 1), len(track.dist) - 2)
        f = (station - track.dist[i]) / (track.dist[i + 1] - track.dist[i])
        return track.elevation[i] + (track.elevation[i + 1] - track.elevation[i]) * f

    def span_elevs(s_lo, s_hi):
        steps = max(1, math.ceil((s_hi - s_lo) / 2.0))
        return [height(s_lo + (s_hi - s_lo) * i / steps) for i in range(steps + 1)]

    blocks = []  # (west, south, east, north, ring, storeys) of every building near the ride
    for element in elements:
        if element["type"] in ("way", "relation") and "tags" in element and is_building(element):
            for ring in rings(element)[0]:
                ring = [track.to_xy(*p) for p in ring]
                if len(ring) >= 4 and axis.near(*ring[0], WALL_REACH):
                    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
                    blocks.append((min(xs), min(ys), max(xs), max(ys), ring, building_style(slug, element)[1]))

    def over_neighbour(x, y, storeys, station, facing):
        """Whether a wall facing a lower building within a few metres shows above that building's roof."""
        if sight.world.at(x, y) != X:
            return False
        beside = [low for x0, y0, x1, y1, ring, low in blocks if x0 <= x <= x1 and y0 <= y <= y1 and inside(ring, x, y)]
        return bool(beside) and max(beside) < storeys and any(
            station - SIGHT / 2 <= at <= station and (ex - x) * facing[0] + (ey - y) * facing[1] > 0
            for at, ex, ey in sight.eyes)

    def trace(pts, style, reach, dest):
        """The pieces of one ring that can be seen, and how near the ride the nearest comes."""
        nearest, storeys = None, int(style.split("/")[2])
        if sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(pts, pts[1:])) < 0:
            pts = pts[::-1]  # anticlockwise: the outside is on the right of every edge
        if not any(axis.near(x, y, reach) for x, y in pts) or min(abs(axis.ribbon(x, y)[1]) for x, y in pts) > reach:
            return None
        u = 0.0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            span = math.hypot(bx - ax, by - ay)
            if span < 0.05:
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
                mid_s = (s0 + s1) / 2
                mx, my = (px + qx) / 2, (py + qy) / 2
                if not (sight.sees(mid_s, mx + nx * 1.4, my + ny * 1.4, (nx, ny))
                        or sight.sees(mid_s, mx + nx * 0.4, my + ny * 0.4, (nx, ny))
                        or storeys > 1 and any(over_neighbour(mx + nx * out, my + ny * out, storeys, mid_s, (nx, ny))
                                               for out in (0.8, 2.0, 3.2))):
                    continue
                dest.append((s0, d0, s1, d1, u0, style))
                gap = min(abs(d0), abs(d1))
                if nearest is None or gap < nearest[0]:
                    nearest = (gap, mid_s, (d0 + d1) / 2)
        return nearest

    def assign_floors(raw, storeys):
        """Give each building one level floor, stepping only at a few deliberate breaks in a very long one."""
        ordered = sorted(raw, key=lambda p: (min(p[0], p[2]), max(p[0], p[2])))
        clusters = []
        for piece in ordered:
            lo, hi = min(piece[0], piece[2]), max(piece[0], piece[2])
            if not clusters or lo > clusters[-1][1] + 24.0:
                clusters.append([lo, hi, [piece]])
            else:
                clusters[-1][1] = max(clusters[-1][1], hi)
                clusters[-1][2].append(piece)
        limit = 1.0 if storeys <= 2 else MAX_DROP
        for s_lo, s_hi, group in clusters:
            span = s_hi - s_lo
            es = span_elevs(s_lo, s_hi)
            de = max(es) - min(es)
            if span >= MIN_SPLIT_SPAN and de > limit and group[0][5].split("/")[3:4] != ["veranda"]:
                count = max(2, min(max(2, round(span / TERRACE_SPAN)), math.ceil(de / limit)))
            else:
                count = 1
            buckets = [[] for _ in range(count)]
            for piece in group:
                k = 0 if count == 1 or span <= 0.0 else min(count - 1, max(0, int((((piece[0] + piece[2]) / 2) - s_lo) / span * count)))
                buckets[k].append(piece)
            below = None
            for bucket in buckets:
                if not bucket:
                    continue
                b_lo = min(min(p[0], p[2]) for p in bucket)
                b_hi = max(max(p[0], p[2]) for p in bucket)
                es = span_elevs(b_lo, b_hi)
                b_floor, drop = max(es), max(es) - min(es)
                if below is not None and b_floor > below:
                    # The side of this terrace shows above the roof of the lower one before it.
                    for side in (-1, 1):
                        near = [d for s0, d0, s1, d1, *_ in bucket for s, d in ((s0, d0), (s1, d1))
                                if s < b_lo + 3.0 and d * side > 0]
                        if near:
                            edge = min(near, key=abs)
                            d0, d1 = sorted((edge, edge + side * TERRACE_SIDE))
                            pieces.append((b_lo, d0, b_lo, d1, 0.0, bucket[0][5], (b_floor, drop)))
                below = b_floor
                for s0, d0, s1, d1, u0, style in bucket:
                    pieces.append((s0, d0, s1, d1, u0, style, (b_floor, drop)))

    for element in elements[part::parts]:
        if element["type"] not in ("way", "relation") or "tags" not in element:
            continue
        if is_building(element):
            label, storeys, style = building_style(slug, element)
            nearest, raw = None, []
            for ring in rings(element)[0]:
                if len(ring) >= 4:
                    found = trace([track.to_xy(lon, lat) for lon, lat in ring], style, WALL_REACH, raw)
                    if found and (nearest is None or found[0] < nearest[0]):
                        nearest = found
            if raw:
                assign_floors(raw, storeys)
            if label and nearest and nearest[0] < 60.0:
                names.append((nearest[1], nearest[2], min(storeys, 5) * 3.6 + 2.0, label))
        elif element["type"] == "way" and (tag(element, "natural") == "scrub" or tag(element, "barrier") == "hedge"):
            pts = [track.to_xy(p["lon"], p["lat"]) for p in element.get("geometry", ())]
            if len(pts) >= 2 and not closed(element):
                pts = outline(pts, 0.6)
            if len(pts) >= 4:
                hedges = []
                trace(pts, HEDGE, HEDGE_REACH, hedges)
                for s0, d0, s1, d1, u0, style in hedges:
                    pieces.append((s0, d0, s1, d1, u0, style, None))
        elif element["type"] == "way" and tag(element, "barrier") in ("fence", "wall"):
            pts = [track.to_xy(p["lon"], p["lat"]) for p in element.get("geometry", ())]
            if len(pts) >= 2:
                edge = PARAPET if tag(element, "barrier") == "wall" else MOSAIC if tag(element, "fence_type") == "railing" \
                    else RAILING
                fences = []
                trace(outline(pts, 0.05), edge, FENCE_REACH, fences)
                pieces += [(*piece, None) for piece in fences]
    if part == 0:
        for pts, edge in parapets(track, elements):
            ends = []
            trace(pts, edge, WALL_REACH, ends)
            for s0, d0, s1, d1, u0, style in ends:
                pieces.append((s0, d0, s1, d1, u0, style, None))
    return pieces, names


def parapets(track, elements):
    """The outer edges of every bridge, as thin closed outlines. Ways side by side on one bridge share its edges."""
    decks = []
    for e in elements:
        if is_deck(e) and "tags" in e and len(e.get("geometry", ())) >= 2 and tag(e, "highway") != "steps":
            decks.append(([track.to_xy(p["lon"], p["lat"]) for p in e["geometry"]], deck_width(e) / 2 + DECK_EDGE,
                          TRUSS if e["id"] in TRUSSES else PARAPET, tag(e, "highway") in STREETS))

    def on_deck(x, y, own):
        """Whether a place just outside one deck is on another, or in the gap between two carriageways."""
        for n, (pts, half, _, street) in enumerate(decks):
            if n == own:
                continue
            near = half + (3.5 if street and decks[own][3] else 1.5)
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                dx, dy = bx - ax, by - ay
                f = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy or 1.0)))
                if math.hypot(x - ax - dx * f, y - ay - dy * f) < near:
                    return True
        return False

    out = []
    for n, (pts, half, edge, _) in enumerate(decks):
        for side in (-1, 1):
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                span = math.hypot(bx - ax, by - ay)
                if span < 0.5:
                    continue
                ux, uy = (bx - ax) / span, (by - ay) / span
                count, run = max(1, math.ceil(span / PIECE)), []
                for k in range(count):
                    ends = [(ax + (bx - ax) * f + side * uy * half, ay + (by - ay) * f - side * ux * half)
                            for f in (k / count, (k + 1) / count)]
                    mid = ((ends[0][0] + ends[1][0]) / 2 + side * uy * 0.4, (ends[0][1] + ends[1][1]) / 2 - side * ux * 0.4)
                    if on_deck(*mid, n):
                        run.append(None)
                    else:
                        run.append(ends)
                line = []
                for piece in run + [None]:
                    if piece:
                        line = line or [piece[0]]
                        line.append(piece[1])
                    elif line:
                        out.append((outline(line, 0.15), edge))
                        line = []
    return out


def marks(track, axis, world, elements, spec):
    """Paint on the streets near the ride: (s0, d0, s1, d1, width, style), in metres.

    A line keeps to its own street: it stops where it would enter the carriageway of a street that meets
    or crosses it, leaves out any stretch that is not on the road, and a stretch left shorter than
    MARK_LEAST is dropped."""
    start, end = spec["start"], spec["end"]
    out = []
    carriageways = {}  # pieces of street by the 20 m squares they touch: (way, ax, ay, bx, by, half width)
    ends = {way["id"]: {way["nodes"][0], way["nodes"][-1]} for way in world.streets}
    for way in world.streets:
        points = [track.to_xy(p["lon"], p["lat"]) for p in way["geometry"]]
        half = spec.get("widths", {}).get(way["id"], street_width(way)) / 2
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            reach = half + 2.0
            for gx in range(int((min(ax, bx) - reach) // 20), int((max(ax, bx) + reach) // 20) + 1):
                for gy in range(int((min(ay, by) - reach) // 20), int((max(ay, by) + reach) // 20) + 1):
                    carriageways.setdefault((gx, gy), []).append((way["id"], ax, ay, bx, by, half))

    def crossed(x, y, own, ux, uy):
        """Whether a place on a street lies in the carriageway of another street at an angle to it."""
        for way, ax, ay, bx, by, half in carriageways.get((int(x // 20), int(y // 20)), ()):
            if way == own:
                continue
            dx, dy = bx - ax, by - ay
            span = math.hypot(dx, dy)
            if span < 0.01 or ends[way] & ends[own] and abs(dx * ux + dy * uy) / span > 0.87:
                continue  # the same street going on
            f = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / span ** 2))
            if math.hypot(x - ax - dx * f, y - ay - dy * f) < half + MARK_MOUTH:
                return True
        return False

    def line(points, right, width, style, own=None, ground=(R,)):
        """A line *right* metres from a way's middle, on *ground* and out of the streets that meet it."""
        pieces = []
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            span = math.hypot(bx - ax, by - ay)
            if span < 0.2:
                continue
            ux, uy = (bx - ax) / span, (by - ay) / span
            count = max(1, round(span / 2.0))
            for k in range(count):
                ends = []
                for f in (k / count, (k + 0.5) / count, (k + 1) / count):
                    ends.append((ax + (bx - ax) * f + uy * right, ay + (by - ay) * f - ux * right))
                kept = all(world.at(x, y) in ground for x, y in ends) and \
                    not (own and any(crossed(x, y, own, ux, uy) for x, y in ends))
                (s0, d0), (s1, d1) = sorted(axis.ribbon(*p) for p in ends[::2])
                if s0 < start or s1 > end or max(abs(d0), abs(d1)) > MARK_REACH or s1 - s0 < 0.5 * span / count \
                        or abs(d1 - d0) > 0.5 * span / count or s1 - s0 > 3.0 * span / count + 2.0:
                    kept = False  # across the ride, folded round a bend, or over the place where a loop closes
                pieces.append((s0, d0, s1, d1, width, style) if kept else None)
        run = []
        for piece in pieces + [None]:
            if piece:
                run.append(piece)
                continue
            if run and max(p[2] for p in run) - min(p[0] for p in run) >= MARK_LEAST:
                out.extend(run)
            run = []

    for way in world.streets:
        kind = tag(way, "highway")
        points = [track.to_xy(p["lon"], p["lat"]) for p in way["geometry"]]
        number = lambda key: int(tag(way, key) or 0) if (tag(way, key) or "0").isdigit() else 0  # noqa: E731
        lanes, half = number("lanes"), street_width(way) / 2
        if kind not in ("primary", "secondary", "tertiary"):
            continue
        if tag(way, "oneway") == "yes":
            lanes = lanes or 2
            for n in range(1, lanes):
                line(points, -half + 2 * half * n / lanes, 0.15, "white/dash", way["id"])
            line(points, -half + 0.45, 0.15, "yellow/solid", way["id"])
            line(points, half - 0.45, 0.15, "white/solid", way["id"])
            continue
        lanes = lanes or 2
        back = number("lanes:backward") or lanes // 2
        for n in range(1, lanes):
            line(points, -half + 2 * half * n / lanes, 0.15, "yellow/double" if n == back else "white/dash", way["id"])
        for side in (-1, 1):
            line(points, side * (half - 0.45), 0.15, "white/solid", way["id"])
    # The dashed line down the middle of the State Street bike path, and its edges where it crosses a street.
    for way in elements:
        if way["type"] != "way" or tag(way, "highway") != "cycleway" or len(way.get("geometry", ())) < 2:
            continue
        first = way["geometry"][0]
        if spec["mall_west"] < first["lon"] < spec["mall_east"] and first["lat"] > spec["mall_south"]:
            continue
        points = [track.to_xy(p["lon"], p["lat"]) for p in way["geometry"]]
        line(points, -1.2, 0.3, "white/dash")
        line(points, 1.2, 0.3, "white/dash")
        if tag(way, "cycleway") != "crossing":
            line(points, 0.0, 0.12, "yellow/dash", ground=(D,))
    for way in elements:
        if way["type"] != "way" or tag(way, "footway") != "crossing" or tag(way, "crossing") == "unmarked":
            continue
        points = [track.to_xy(p["lon"], p["lat"]) for p in way.get("geometry", ())]
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            (s0, d0), (s1, d1) = axis.ribbon(ax, ay), axis.ribbon(bx, by)
            if min(s0, s1) < start + 3 or max(s0, s1) > end - 3 or min(abs(d0), abs(d1)) > 40.0:
                continue
            on = [world.at(ax + (bx - ax) * k / 8, ay + (by - ay) * k / 8) == R for k in range(9)]
            if sum(on) < 4 or math.hypot(s1 - s0, d1 - d0) > 1.6 * math.hypot(bx - ax, by - ay) + 1.0:
                continue
            first, last = on.index(True) / 8, (8 - on[::-1].index(True)) / 8
            (s0, d0), (s1, d1) = ((s0 + (s1 - s0) * f, d0 + (d1 - d0) * f) for f in (first, last))
            if abs(d1 - d0) > abs(s1 - s0):
                middle = (s0 + s1) / 2
                out.append((middle - 1.4, min(d0, d1), middle + 1.4, max(d0, d1), 0.6, "white/zebra"))
            else:
                middle = (d0 + d1) / 2
                out.append((min(s0, s1), middle - 1.4, max(s0, s1), middle + 1.4, 0.6, "white/ladder"))
    return sorted(set(out))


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

    squares = {}  # the trees by the 30 m squares they stand in
    for x, y in woods:
        squares.setdefault((int(x // 30), int(y // 30)), []).append((x, y))

    def room(x, y):
        """Metres to the nearest other tree, up to 30."""
        around = (tree for gx in (-1, 0, 1) for gy in (-1, 0, 1)
                  for tree in squares.get((int(x // 30) + gx, int(y // 30) + gy), ()))
        return min((gap for gap in (math.hypot(x - ax, y - ay) for ax, ay in around) if gap > 0.05), default=30.0)

    rooms = [min(30.0, room(x, y)) for x, y in woods]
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

    def kerbside(x, y, clear=0.6):
        """Where a thing mapped in the middle of a street or path stands: *clear* metres past its nearest edge."""
        at = sight.world.at
        for ring in range(0, 29):
            for turn in range(16 if ring else 1):
                px, py = x + ring * 0.5 * math.cos(turn * math.pi / 8), y + ring * 0.5 * math.sin(turn * math.pi / 8)
                if at(px, py) in {C, G, P, K, H, F, M}:
                    return px + clear * math.cos(turn * math.pi / 8), py + clear * math.sin(turn * math.pi / 8)
        return None

    poles = []

    def place(lon, lat, reach):
        x, y = track.to_xy(lon, lat)
        if not axis.near(x, y, reach):
            return None
        s, d = axis.ribbon(x, y)
        if start + 0.05 < s < end - 0.05 and abs(d) <= reach:
            return x, y, s, d
        return None

    trees = [e for e in elements if e["type"] == "node" and tag(e, "natural") == "tree"
             and axis.near(*track.to_xy(e["lon"], e["lat"]), TREE_REACH)]
    woods, near = [track.to_xy(e["lon"], e["lat"]) for e in trees], {e["id"] for e in trees}
    wide = iter(crowns(slug, track, woods, spec))

    for e in elements:
        if e["type"] != "node" or "tags" not in e:
            continue
        seed = e["id"] % 9973
        if tag(e, "natural") == "tree":
            if e["id"] not in near:
                continue
            crown = next(wide)
            hit = place(e["lon"], e["lat"], TREE_REACH)
            spot = rooted(hit[0], hit[1]) if hit else None
            if spot and sight.sees(hit[2], hit[0], hit[1]):
                s, d = axis.ribbon(*spot)
                # A crown over the rider's own line would fill the view: it stops short of it.
                crown = min(crown, max(2.5, OVERHANG * abs(d - offset_at(table, spec, s))))
                out.append((s, d, "t", *tree(seed, crown), ""))
            continue
        kind = None
        if tag(e, "highway") == "street_lamp":
            kind = ("lamp", 1)
        elif tag(e, "highway") == "traffic_signals" or tag(e, "crossing") == "traffic_signals" and seed % 2:
            kind = ("signal", 0)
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
            if hit and kind[0] == "signal":
                corner = kerbside(hit[0], hit[1])
                if not corner or any(math.hypot(corner[0] - x, corner[1] - y) < 6.0 for x, y in poles):
                    continue
                poles.append(corner)
                hit = (*corner, *axis.ribbon(*corner))
            elif hit and sight.world.at(hit[0], hit[1]) in (R, D, B, U):
                spot = kerbside(hit[0], hit[1], 1.6 if kind[0] == "bike_rack" else 0.8)
                hit = (*spot, *axis.ribbon(*spot)) if spot else None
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
        elif (tag(e, "natural") == "scrub" or tag(e, "barrier") == "hedge") and footprint(e) < 6000.0:
            s, d = axis.ribbon(cx, cy)
            if not (start - 30 <= s < end + 30 and abs(d) <= SMALL_REACH + 30):
                continue
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            gx = math.floor(min(xs) / BUSH_GAP)
            while gx * BUSH_GAP <= max(xs):
                gy = math.floor(min(ys) / BUSH_GAP)
                while gy * BUSH_GAP <= max(ys):
                    x, y = (gx + 0.5) * BUSH_GAP, (gy + 0.5) * BUSH_GAP
                    if axis.near(x, y, SMALL_REACH + 8) and inside(ring, x, y):
                        s, d = axis.ribbon(x, y)
                        if start + 0.05 < s < end - 0.05 and abs(d) <= SMALL_REACH + 8 and sight.sees(s, x, y):
                            out.append((s, d, "t", "bush", (gx * 31 + gy * 17) % 9973, 45, ""))
                    gy += 1
                gx += 1
    # The trees of each wood beside the ride.
    for e in elements:
        if "tags" not in e or not is_wood(e) or not closed(e):
            continue
        for ring in rings(e)[0]:
            ring = [track.to_xy(*p) for p in ring]
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            for gx in range(int(min(xs) // WOOD_GAP), int(max(xs) // WOOD_GAP) + 1):
                for gy in range(int(min(ys) // WOOD_GAP), int(max(ys) // WOOD_GAP) + 1):
                    seed = (gx * 73 + gy * 179 + e["id"]) % 9973
                    x, y = (gx + 0.2 + seed % 7 * 0.1) * WOOD_GAP, (gy + 0.2 + seed % 5 * 0.15) * WOOD_GAP
                    if not axis.near(x, y, WOOD_REACH) or sight.world.at(x, y) != G or not inside(ring, x, y):
                        continue
                    s, d = axis.ribbon(x, y)
                    beside = abs(d - offset_at(table, spec, s))
                    if start + 0.05 < s < end - 0.05 and 6.0 < beside and abs(d) <= WOOD_REACH and sight.sees(s, x, y):
                        out.append((s, d, "t", *tree(seed, min(6.0 + seed % 5, beside * 0.8)), ""))
    # Cars in the car parks the rider looks into.
    for e in elements:
        if e["type"] != "way" or tag(e, "amenity") != "parking" or tag(e, "building") or not closed(e):
            continue
        ring = [track.to_xy(p["lon"], p["lat"]) for p in e["geometry"]]
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        for gx in range(int(min(xs) // 5.5), int(max(xs) // 5.5) + 1):
            for gy in range(int(min(ys) // 7.0), int(max(ys) // 7.0) + 1):
                x, y, seed = gx * 5.5, gy * 7.0, (gx * 73 + gy * 179 + e["id"]) % 9973
                if seed % 5 > 2 or not axis.near(x, y, 48.0) or not inside(ring, x, y) or sight.world.at(x, y) != A:
                    continue
                s, d = axis.ribbon(x, y)
                if start + 1 < s < end - 1 and 9.0 < abs(d) <= 48.0 and sight.sees(s, x, y):
                    out.append((s, d, "p", "car", seed, 100, ""))
    for painter, lat, lon, variant, size, caption in spec.get("things", ()):
        x, y = track.to_xy(lon, lat)
        s, d = axis.ribbon(x, y)
        out.append((s, d, "p", painter, variant, size, caption))
    for painter, s, d, variant, size, caption in spec.get("placed", ()):
        out.append((s, d, "p", painter, variant, size, caption))
    return sorted(out)


def _init_worker(shared):
    global SHARED
    SHARED = shared


def _level(share):
    axis, world, spec, *_ = SHARED
    return ground(axis, world, spec, *share)


def _walls(part):
    axis, world, spec, slug, track, sight, elements = SHARED
    return walls(slug, track, axis, sight, elements, spec, part, WALL_PARTS)


def _extra(what, table):
    axis, world, spec, slug, track, sight, elements = SHARED
    if what == "marks":
        return marks(track, axis, world, elements, spec)
    return things(slug, track, axis, sight, table, elements, spec)


def build(slug):
    spec = PLANS[slug]
    track = Track(slug)
    with open_table(slug) as src:
        track.elevation = [float(row[3]) for row in list(csv.reader(src))[1:]]
    axis, ride = lines(track, spec)
    elements = load(slug)
    world = Map(slug, track, axis, elements, spec)
    table = keep_right(offsets(axis, ride, spec), axis, world, spec)
    sight = Sight(axis, world, table, spec)
    shared = (axis, world, spec, slug, track, sight, elements)
    with Pool(8, initializer=_init_worker, initargs=(shared,)) as pool:
        shares = [(0, part, GROUND_PARTS) for part in range(GROUND_PARTS)] + [(level,) for level in range(1, len(LEVELS))]
        levels = pool.map_async(_level, shares, chunksize=1)
        extras = [pool.apply_async(_extra, (what, table)) for what in ("things", "marks")]
        parts = pool.map(_walls, range(WALL_PARTS), chunksize=1)
        levels, (stuff, paint) = levels.get(), [extra.get() for extra in extras]
    levels = [[row for part in levels[:GROUND_PARTS] for row in part], *levels[GROUND_PARTS:]]
    pieces = [piece for part in parts for piece in part[0]]
    names = [name for part in parts for name in part[1]]
    dm = lambda value: round(value * 10)  # noqa: E731
    cm = lambda value: round(value * 100)  # noqa: E731
    out = [[slug, "plan", dm(spec["start"]), dm(spec["end"]), dm(AXIS_STEP), "", "", "", ""]]
    for level, (step, cell, half) in enumerate(LEVELS):
        out.append([slug, "level", level, dm(step), dm(cell if level else SHARP), dm(half), "", "", ""])
    for n, offset in enumerate(table):
        x, y, _, _ = axis.at(min(spec["end"] - 0.01, spec["start"] + n * AXIS_STEP))
        lon, lat = track.to_lonlat(x, y)
        out.append([slug, "a", n, round(lat * 1e7), round(lon * 1e7), round(offset * 100), "", "", ""])
    for level, rows in enumerate(levels):
        texts = map(runs, rows) if level else smooth(rows, *LEVELS[level][1:])
        for n, text in enumerate(texts):
            out.append([slug, f"g{level}", n, "", "", "", "", text, ""])
    for s0, d0, s1, d1, u0, style, floor in sorted(pieces, key=lambda p: (min(p[0], p[2]), p[:6])):
        out.append([slug, "w", dm(s0), dm(d0), dm(s1), dm(d1), dm(u0), style,
                    "" if floor is None else f"{dm(floor[0])}/{dm(floor[1])}"])
    for s0, d0, s1, d1, width, style in paint:
        out.append([slug, "m", cm(s0), cm(d0), cm(s1), cm(d1), cm(width), style, ""])
    for s, d, kind, style, variant, size, caption in stuff:
        out.append([slug, kind, dm(s), dm(d), variant, size, "", style, caption])
    for s, d, height, label in sorted(names):
        out.append([slug, "n", dm(s), dm(d), dm(height), "", "", "", label])
    return out, (axis, ride, table, world, levels, pieces, stuff, names, paint)


PALETTE = {C: (204, 198, 186), A: (92, 94, 100), G: (90, 164, 78), P: (192, 180, 162), K: (170, 110, 96),
           B: (176, 174, 166), D: (104, 110, 118), M: (96, 72, 50), F: (200, 120, 190), W: (90, 150, 220),
           X: (150, 82, 64), R: (62, 64, 72), U: (226, 226, 220), H: (44, 96, 52), Y: (230, 196, 60), J: (150, 146, 136), E: (226, 222, 212)}


def preview(slug, dest, scale=4):
    """The straightened plan, the ride running left to right with the rider's left on top."""
    spec = PLANS[slug]
    out, (axis, ride, table, world, levels, pieces, stuff, names, paint) = build(slug)
    print(Counter(row[1] for row in out))
    rows = levels[0]
    step, cell, half = LEVELS[0]
    start = spec["start"]
    image = Image.new("RGB", (len(rows), len(rows[0])))
    px = image.load()
    for n, row in enumerate(rows):
        for j, code in enumerate(row):
            px[n, j] = PALETTE[code]
    image = image.resize((round(len(rows) * step * scale), round(len(rows[0]) * cell * scale)), Image.NEAREST)
    draw = ImageDraw.Draw(image)
    to = lambda s, d: ((s - start) * scale, (d + half) * scale)  # noqa: E731
    for s0, d0, s1, d1, *_ in pieces:
        draw.line([to(s0, d0), to(s1, d1)], fill=(255, 255, 255), width=1)
    for s0, d0, s1, d1, _, style in paint:
        draw.line([to(s0, d0), to(s1, d1)], fill=(240, 200, 40) if style[0] == "y" else (250, 250, 250), width=1)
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
    dest = Path(dest)
    flat.save(dest.with_name(f"{dest.stem}-map.png"))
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
    if command == "preview" and len(chosen) == 2 and chosen[0] in PLANS:
        return preview(chosen[0], chosen[1])
    if command not in ("build", "fetch") or any(slug not in PLANS for slug in chosen):
        raise SystemExit(__doc__.strip())
    chosen = chosen or list(PLANS)
    if command == "fetch":
        for slug in chosen:
            print(fetch(slug))
        return
    kept = []
    if (DATA / "plans.csv.gz").exists() or (DATA / "plans.csv").exists():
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
