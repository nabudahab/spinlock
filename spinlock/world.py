"""The pixel-art countryside beside a mapped course.

Everything here is drawn into the half-block framebuffer from the scenery tables:
textured ground, continuous walls (woods, standing corn, storefronts, fences, parapets),
buildings coloured as scouted, pole lines, signs and the skyline.

Distances are in metres. `t` is the perspective factor of a point ahead of the rider:
1 at the camera and 0 at the horizon. One metre is `unit * t` pixels.
"""
from functools import lru_cache
import math

from .sprites import CAR_PAINT, CAR_TONES, PAINT, PAINTERS, Brush, colour, draw_tree, hash2, lighten, shade, tint

NEAR = 10.0
SLABS = (-8.0, 0, 1.6, 3.4, 5.4, 7.6, 10, 13, 16.5, 20.5, 25, 30, 36, 43, 51, 60, 70, 82, 96, 112, 130,
         152, 178, 208, 244, 286, 336, 420)

# Carriageway width factor, two surface tones, centre marking, edge lines, apron.
ROADS = {
    "path": (0.50, (150, 142, 126), (158, 150, 134), "", False, ""),
    "lane": (0.80, (116, 114, 108), (124, 122, 114), "", False, ""),
    "road": (0.92, (62, 64, 72), (68, 70, 78), "double", True, ""),
    "highway": (1.00, (56, 58, 66), (62, 64, 72), "double", True, "shoulder"),
    "street": (0.96, (66, 68, 76), (72, 74, 82), "dash", False, "walk"),
    "avenue": (1.12, (60, 62, 70), (66, 68, 76), "double", False, "walk"),
    "brick": (1.04, (150, 82, 64), (132, 70, 58), "", False, "walk"),
}
# Pattern, stripe width in metres, two RGB tones.
GROUND = {
    "corn": ("rows", 2.4, (64, 118, 44), (88, 142, 52)),
    "soy": ("rows", 1.5, (92, 150, 60), (74, 130, 50)),
    "wheat": ("rows", 1.3, (218, 192, 104), (198, 170, 84)),
    "hay": ("rows", 4.5, (142, 174, 84), (128, 162, 76)),
    "pasture": ("tufts", 9.0, (112, 160, 72), (84, 132, 58)),
    "meadow": ("tufts", 9.0, (108, 156, 78), (82, 130, 62)),
    "lawn": ("rows", 3.4, (92, 168, 78), (82, 158, 70)),
    "golf": ("rows", 5.0, (100, 180, 86), (88, 168, 78)),
    "cemetery": ("bands", 12.0, (94, 160, 78), (86, 152, 72)),
    "scrub": ("tufts", 7.0, (108, 142, 72), (72, 106, 56)),
    "marsh": ("tufts", 5.0, (112, 136, 78), (70, 112, 122)),
    "woods": ("bands", 8.0, (30, 66, 38), (36, 74, 42)),
    "water": ("bands", 3.0, (58, 112, 148), (74, 128, 162)),
    "yards": ("rows", 3.4, (94, 166, 78), (84, 156, 70)),
    "campus": ("rows", 4.0, (90, 164, 78), (82, 154, 72)),
    "shops": ("bands", 4.0, (176, 172, 162), (166, 162, 152)),
    "lot": ("bands", 6.0, (96, 96, 102), (104, 104, 110)),
    "industrial": ("bands", 8.0, (146, 140, 128), (136, 130, 118)),
}
VERGE = ((84, 146, 68), (76, 136, 62))
WALK = ((178, 174, 164), (168, 164, 154))
MALL_BRICK = ((176, 126, 112), (164, 116, 102))
MALL_CONCRETE = ((204, 198, 186), (196, 190, 178))
MALL_CURB = (214, 210, 198)
MALL_BIKE = ((104, 110, 118), (98, 104, 112))
MALL_TAN_PAVER = ((192, 180, 162), (182, 170, 152))
MALL_MULCH = ((86, 62, 44), (74, 52, 38))
SHOULDER = ((100, 100, 104), (106, 106, 110))
CROSS_ROAD = (112, 110, 104)
CROSS_WALK = (200, 194, 182)


MALL_WIDTH = {"memorial": 0.62, "centennial": 0.56, "purdue": 0.78, "stadium": 0.72}


def _mall_style(section):
    """Campus mall sub-style: a key of MALL_WIDTH, or '' if not a campus mall."""
    if not (section.road == "path"
            and (section.left.cover in ("campus", "lawn") or section.right.cover in ("campus", "lawn"))
            and "town" in (section.left.beyond, section.right.beyond)):
        return ""
    name = section.name.lower()
    return next((style for style in MALL_WIDTH if f"{style} mall" in name), "")


def _is_mall(section):
    """Wide campus pedestrian/cycle mall (e.g. Purdue Memorial, Centennial, Purdue and Stadium Malls)."""
    return bool(_mall_style(section))


def _road_width(section):
    return MALL_WIDTH.get(_mall_style(section)) or ROADS[section.road][0]
TALL = {"turbine", "water_tower", "cell_tower", "pylon", "grain_elevator", "chimney", "silo"}
SIGNS = {"town_sign", "park_sign", "sign"}
CROSSINGS = {"crossroad", "t-left", "t-right", "rail", "creek", "river", "underpass", "overhead"}
INTERSTATE = ((84, 86, 90), (98, 126, 78), (200, 200, 190))  # carriageway, median, lane line
DRIVES = {"house", "farmhouse", "mobile_home", "barn", "pole_barn", "church", "school", "store",
          "gas_station", "restaurant", "warehouse", "garage"}


def haze_level(t):
    """Quantize perspective factor *t* into 0 (near) .. 8 (distant haze)."""
    return int(max(0.0, 1.0 - t * 2.2) ** 1.6 * 8 + 0.5)


def reach(setback):
    """Compress distant setbacks so a farm 100 m back still reads on a terminal screen."""
    if setback <= 10:
        return setback
    return 10 + (min(setback, 160) - 10) * 0.42 + max(0.0, setback - 160) * 0.08


# --- wall textures: one tuple of colours per screen column, top first ------------------

WOODS_SPAN, WOODS_FULL, WOODS_GRAIN = 96, 15.5, 0.25
# The outermost trunks stand 3.5 m inside the woods, with crowns up to about 9 m either side.
WOODS_BACKSET = 14.0
WOODS_REPEAT, WOODS_ROWS = int(WOODS_SPAN / WOODS_GRAIN), int(WOODS_FULL / WOODS_GRAIN)
WOODS_TONES = ((22, 66, 38), (36, 98, 48), (74, 138, 62), (18, 46, 30), (76, 56, 42))
_FOREST = None  # Lazy tuple[bytes, ...] (~22 KiB), indexed by WOODS_TONES instead of per-haze copies.


def _build_forest():
    """Paint the repeating forest wall once at 0.25 m/cell as compact palette-indexed bytes."""
    crowns, at, i = [], 0.0, 0
    while at < WOODS_SPAN - 3.0:
        k = hash2(i, 11)
        r = 2.8 + (k % 6) * 0.45
        crowns.append((at + r * 0.7, r, 8.5 + ((k >> 3) % 8) * 0.85))
        at += r * 1.25
        i += 1
    dark, mid, lit, floor, trunk = range(5)
    forest = []
    for v in range(WOODS_REPEAT):
        at = (v + 0.5) * WOODS_GRAIN
        top, off, stem = 5.0, 1.0, False
        for centre, r, height in crowns:
            gap = abs(at - centre)
            gap = min(gap, WOODS_SPAN - gap)
            if gap < r:
                y = height - r + math.sqrt(r * r - gap * gap)
                if y > top:
                    top, off = y, gap / r
                stem = stem or gap < 0.4
        column = bytearray()
        for row_i in range(int(top / WOODS_GRAIN)):
            below = (row_i + 0.5) * WOODS_GRAIN
            y = top - below
            clump = hash2(int(at / 0.5) * 7, int(y / 0.45))
            fine = hash2(v * 11, row_i * 13)
            if y < 2.2:
                tone = trunk if stem and y < 2.0 else floor
            elif below < 0.9:
                tone = lit if (off < 0.68 and fine % 3 != 0) else mid
            elif below < 3.0 + 1.5 * (1.0 - off):
                tone = lit if (clump % 8 == 0 and fine % 2 == 0) else dark if clump % 4 == 0 else mid
            else:
                tone = mid if (clump % 5 == 0 and fine % 2 == 0) else floor if clump % 7 == 0 else dark
            if off > 0.85:
                tone = mid if tone == lit else dark if tone == mid else floor
            column.append(tone)
        forest.append(bytes(column))
    return tuple(forest)


def _woods_column(n, v, level):
    global _FOREST
    if _FOREST is None:
        _FOREST = _build_forest()
    tones = tuple(tint(c, level) for c in WOODS_TONES)
    col = _FOREST[v]
    solid = len(col)
    rows = max(1, min(n, round(n * solid / WOODS_ROWS)))
    return [None] * (n - rows) + [tones[col[i * solid // rows]] for i in range(rows)]


def _corn_column(n, v, level):
    body = (58, 108, 40) if v & 1 else (46, 92, 36)
    column = [body] * n
    if n >= 2:
        column[0] = (190, 174, 98)
    if n >= 4:
        column[1] = (112, 142, 58)
        column[-1] = (38, 74, 32)
    return [tint(c, level) for c in column]


FACADES = ((150, 72, 56), (178, 142, 106), (214, 200, 170), (122, 58, 50), (152, 150, 142), (112, 130, 144),
           (128, 92, 70), (192, 152, 92))
AWNINGS = ((34, 84, 60), (148, 40, 40), (40, 60, 110), (190, 150, 60), (60, 60, 64), (120, 40, 80),
           (40, 110, 120), (170, 90, 40))
FACADE_HEIGHTS = (9.5, 12.5, 8.5, 11.0, 13.5, 9.0, 12.0, 10.0)
LOW_HEIGHTS = (7.6, 8.4, 6.8, 8.0, 8.8, 7.2, 8.2, 7.4)   # small-town main street: cohesive 2-storey historic fronts
FACADE_CELLS = 24
FACADE_PITCH = 7.5 / FACADE_CELLS


def _shopfront_column(n, v, level):
    return _facade_column(n, v, level, True)


def _facade_column(n, v, level, low=False, paint=None, floors=0):
    """Row of historic storefronts, 24 columns per 7.5 m building: cornice, hooded sash windows, signage, awning, shopfront."""
    building, slot = divmod(v, FACADE_CELLS)
    b8 = building % 8
    wall = paint or FACADES[b8]
    trim = shade(wall, 0.45, (236, 230, 214))
    dim = shade(wall, 0.34)
    course = shade(wall, 0.10)
    glass, glass_hi, glass_warm = (50, 72, 92), (96, 124, 148), (148, 128, 92)
    frame, door_wood = (36, 40, 50), (66, 44, 34)
    awning = AWNINGS[b8]
    awning_lt = shade(awning, 0.28, (242, 238, 226))
    awning_dk = shade(awning, 0.35)
    sign_bg = ((36, 42, 54), (92, 34, 34), (30, 68, 52), (226, 218, 198))[building % 4]
    sign_ink = (36, 40, 48) if building % 4 == 3 else (238, 228, 196)
    storeys = floors or (2 if low else max(2, round(FACADE_HEIGHTS[b8] / 3.6)))
    per = n / storeys
    cornice = max(1, round(per * 0.13))
    coursed = n >= 16 and wall[0] > wall[2] + 18
    # Three upper-storey sash window bays across the 24 columns.
    bay = 0 if 3 <= slot <= 6 else 1 if 10 <= slot <= 13 else 2 if 17 <= slot <= 20 else -1
    bay_off = (slot - 3) if bay == 0 else (slot - 10) if bay == 1 else (slot - 17) if bay == 2 else -1
    column = []
    for i in range(n):
        storey = min(storeys - 1, int(i / per))
        part = i / per - storey
        if slot == 0:
            tone = dim
        elif slot == FACADE_CELLS - 1:
            tone = trim if i < cornice else shade(wall, 0.16)
        elif i < cornice:
            tone = trim
        elif i < cornice * 2 and n > 14:
            tone = trim if (n > 22 and slot % 2 == 1 and i < cornice + max(1, cornice // 2)) else dim
        elif storey == storeys - 1:
            if 0.04 <= part < 0.19 and 2 <= slot <= 21:
                if part < 0.07 or part >= 0.16 or slot in (2, 21):
                    tone = trim
                elif 0.09 <= part < 0.14 and 4 <= slot <= 19 and (slot + building) % 3 != 0:
                    tone = sign_ink
                else:
                    tone = sign_bg
            elif 0.19 <= part < 0.35 and 1 <= slot <= 22:
                if part >= 0.31:
                    tone = awning_dk if slot % 2 == 0 else awning
                else:
                    tone = awning if (slot // 2) % 2 == 0 else awning_lt
            elif 0.35 <= part < 0.40 and 1 <= slot <= 22:
                tone = dim
            elif 10 <= slot <= 13 and part >= 0.40:
                if part < 0.49:
                    tone = frame if slot in (10, 13) else glass_warm
                elif slot in (10, 13) or part < 0.52:
                    tone = frame
                elif part < 0.74:
                    tone = glass_hi if (slot == 11 and part < 0.62) else glass
                else:
                    tone = door_wood
            elif (2 <= slot <= 8 or 15 <= slot <= 21) and 0.40 <= part < 0.84:
                edge_s = slot in (2, 8, 15, 21)
                mullion = slot in (5, 18)
                if edge_s or part < 0.44 or part >= 0.81:
                    tone = frame
                elif mullion and n >= 20:
                    tone = frame
                elif part < 0.56 and slot in (3, 6, 16, 19):
                    tone = glass_hi
                elif part >= 0.68:
                    tone = glass_warm if (building + slot) % 5 else glass
                else:
                    tone = glass
            elif part >= 0.92:
                tone = frame
            elif part >= 0.84 and 2 <= slot <= 21:
                tone = dim if (slot in (2, 8, 15, 21) or part < 0.87) else shade(wall, 0.20)
            else:
                tone = course if (coursed and i % 3 == 2) else wall
        elif bay >= 0:
            if 0.14 <= part < 0.24:
                arched = (part >= 0.19) or bay_off in (1, 2)
                tone = trim if arched else (course if (coursed and i % 3 == 2) else wall)
            elif 0.24 <= part < 0.72:
                if part < 0.28 or (0.47 <= part < 0.52 and n >= 22) or (bay_off == 0 and n >= 28):
                    tone = frame
                elif hash2(building * 5 + bay, storey + 3) % 9 == 0:
                    tone = glass_warm
                elif bay_off == 1 and part < 0.47:
                    tone = glass_hi
                else:
                    tone = glass
            elif 0.72 <= part < 0.79:
                tone = trim
            else:
                tone = course if (coursed and i % 3 == 2) else wall
        else:
            tone = course if (coursed and i % 3 == 2) else wall
        column.append(tint(tone, level))
    return column


def _fence_column(n, v, level):
    board = tint((234, 230, 216), level)
    if v % 3 == 0:
        return [board] * n
    column = [None] * n
    column[0] = board
    if n >= 4:
        column[n // 2] = board
    return column


def _parapet_column(n, v, level):
    column = [(196, 192, 180) if v % 6 else (160, 156, 146)] * n
    column[0] = (228, 224, 212)
    if n >= 3:
        column[-1] = (150, 146, 136)
    return [tint(c, level) for c in column]


def _truss_column(n, v, level):
    """A steel through-truss seen side on: chords, posts and alternating diagonals."""
    steel = tint((40, 42, 48), level)
    panel, step = divmod(v, 8)
    if step == 0 or n < 3:
        return [steel] * n
    column = [None] * n
    chord = 1 + n // 9
    column[:chord] = [steel] * chord
    column[-chord:] = [steel] * chord
    rung = int(step / 8 * (n - 1))
    rung = n - 1 - rung if panel % 2 else rung
    for i in range(max(0, rung - n // 14), min(n, rung + n // 14 + 1)):
        column[i] = steel
    return column


def _girder_column(n, v, level):
    """A footbridge across the water: pale deck, dark railings and occasional lamps."""
    if v % 24 == 0:
        col = [tint((64, 66, 72), level)] * n
        col[0] = tint((246, 232, 176), level)
        return col
    column = [None] * n
    deck = max(1, n // 5)
    column[n - deck:] = [tint((200, 196, 184), level)] * deck
    if n - deck - 1 >= 0:
        column[n - deck - 1] = tint((64, 66, 72), level)
    return column


def _rail_column(n, v, level):
    """A galvanised guardrail: bright beam on a post every few metres."""
    column = [tint((112, 114, 118), level)] * n if v % 3 == 0 else [None] * n
    column[0] = tint((204, 206, 210), level)
    if n >= 4:
        column[1] = tint((168, 170, 176), level)
    return column


def _seatwall_column(n, v, level):
    """Low Indiana limestone seating wall: overhanging smooth bullnose cap, split-face blocks, grooved base."""
    cap, shadow = (234, 228, 212), (174, 168, 154)
    block = (212, 204, 186) if v % 2 == 0 else (206, 198, 180)
    joint = (190, 182, 166)
    base = (192, 186, 172) if v % 2 == 0 else (180, 174, 160)
    column = []
    for i in range(n):
        f = i / max(1, n)
        if i == 0 or f < 0.24:
            tone = cap
        elif f < 0.34 and n >= 5:
            tone = shadow
        elif f >= 0.80 and n >= 4:
            tone = base
        elif v % 4 == 0:
            tone = joint
        else:
            tone = block
        column.append(tint(tone, level))
    return column


def _hedge_column(n, v, level):
    """Trimmed dark-green campus yew/boxwood evergreen hedge."""
    hi, mid, dark, deep, mulch = (82, 140, 60), (50, 100, 42), (38, 82, 34), (26, 56, 26), (78, 56, 40)
    column = []
    for i in range(n):
        f = i / max(1, n)
        k = hash2(v * 7, i * 11)
        if i == n - 1 and n >= 5:
            tone = mulch
        elif f < 0.24:
            tone = hi if k % 3 != 0 else mid
        elif f < 0.72:
            tone = hi if k % 7 == 0 else dark if k % 3 == 0 else mid
        else:
            tone = dark if k % 2 == 0 else deep
        column.append(tint(tone, level))
    return column


# (column_builder, metres per texture cell, repeat period)
WALLS = {
    "woods": (_woods_column, WOODS_GRAIN, WOODS_REPEAT),
    "corn": (_corn_column, 1.1, 2),
    "facade": (_facade_column, FACADE_PITCH, FACADE_CELLS * 8),
    "shopfront": (_shopfront_column, FACADE_PITCH, FACADE_CELLS * 8),
    "fence": (_fence_column, 0.9, 3),
    "parapet": (_parapet_column, 1.5, 4),
    "guardrail": (_rail_column, 1.3, 3),
    "truss": (_truss_column, 1.0, 16),
    "girder": (_girder_column, 1.0, 24),
    "seatwall": (_seatwall_column, 0.8, 4),
    "hedge": (_hedge_column, 0.45, 16),
}


@lru_cache(maxsize=2048)
def _column(kind, n, cell, level, front=None):
    """Build and cache a single wall texture column as (first_opaque_row, tuple_of_rgb_or_None)."""
    column = (_facade_column(n, cell, level, False, front[0], front[1]) if front
              else WALLS[kind][0](n, cell, level))
    first = next((i for i, tone in enumerate(column) if tone is not None), len(column))
    return first, tuple(column)


TOWN = ((152, 142, 134), (168, 152, 136), (136, 140, 148), (178, 168, 152), (142, 118, 108))
VILLAGE = ((214, 212, 204), (196, 186, 166), (168, 172, 176), (150, 84, 66), (206, 198, 176))
ROOFS = ((84, 84, 90), (110, 70, 62), (96, 92, 88), (70, 76, 88))


def _skyline(kind, u):
    """Heights of the far and near horizon layers at column *u*, as fractions of the sky."""
    scallop = 0.55 * abs(math.sin(u * 0.37)) + 0.45 * abs(math.sin(u * 0.71 + 1.7))
    roll = 0.5 + 0.30 * math.sin(u * 0.045) + 0.20 * math.sin(u * 0.11 + 1.3)
    if kind == "woods":
        return 0.0, 0.15 + 0.08 * scallop + 0.04 * roll
    if kind == "treeline":
        return 0.04 + 0.02 * roll, 0.08 + 0.05 * scallop
    if kind == "hill":
        return 0.22 + 0.16 * roll, 0.10 + 0.05 * scallop + 0.05 * math.sin(u * 0.06 + 0.8)
    if kind == "town":
        k = hash2(int(u // 5), 9)
        return 0.05, 0.07 + 0.10 * (k % 5) / 4 + (0.12 if k % 23 == 0 else 0.0)
    if kind == "village":
        k = hash2(int(u // 4), 13)
        if k % 5 < 2:
            return 0.035, 0.085 + 0.05 * scallop
        if k % 41 == 0 and int(u) % 4 in (1, 2):  # steeple
            return 0.035, 0.20 if int(u) % 4 == 1 else 0.16
        return 0.035, 0.05 + 0.025 * (k % 3)
    if kind == "water":
        return 0.035 + 0.015 * roll, 0.035 * scallop if math.sin(u * 0.05 + 2.0) > 0.2 else 0.0
    clump = math.sin(u * 0.09) + math.sin(u * 0.041 + 2.0)
    return 0.035 + 0.02 * roll, (0.05 + 0.05 * scallop) if clump > 0.55 else 0.022


class World:
    """Per-frame renderer for mapped course backdrops, ground, walls, and landmarks."""
    __slots__ = ("pb", "view", "scene", "d", "elapsed", "middle", "half", "sun_left",
                 "w", "h", "unit", "spread", "labels", "wires", "marks", "sections",
                 "fronts", "fronted", "spans")

    def __init__(self, pb, view, route, distance, elapsed, middle, half, sun_left):
        self.pb, self.view, self.scene = pb, view, route.scenery
        self.d, self.elapsed = distance, elapsed
        self.middle, self.half = middle, half
        self.sun_left = sun_left
        self.w, self.h = pb.w, pb.h
        scale = min(pb.w / 120, pb.h / 56)
        self.unit = 6.0 * scale    # pixels per metre of height at the camera
        self.spread = 4.4 * scale  # pixels per metre away from the road
        self.labels = []
        self.wires = {}
        self.marks = list(self.scene.landmarks_ahead(distance, view.far, behind=12))
        self.sections = list(self.scene.spans(distance, view.far))
        # Named buildings inside a storefront row are integrated into the facade in their own colours.
        self.fronts, self.fronted = {}, set()
        for ahead, mark in self.marks:
            if mark.side and mark.setback < 16 and mark.kind in FRONTS and (mark.label or mark.walls) \
                    and not _special(mark):
                section = self.scene.at(distance + ahead)
                if section.side(mark.side > 0).cover == "shops" and not section.bridge:
                    building = int((distance + ahead) / 7.5)
                    floors = min(4, mark.floors) or (3 if mark.size == "huge" or mark.kind == "apartment" else 2)
                    for b in range(building - (mark.size == "huge"), building + 1 + (mark.size in ("large", "huge"))):
                        self.fronts[mark.side, b] = (colour(mark.walls), floors)
                    self.fronted.add(mark)
        # Parallel bridges (railroad trusses, footbridges) stay visible until well behind the camera.
        self.spans = [(ahead, mark) for ahead, mark in self.scene.landmarks_ahead(distance, view.far + 140, 150)
                      if mark.kind == "bridge" and mark.side and mark.setback >= 8]

    # --- geometry ---------------------------------------------------------------------

    def x(self, t, side, offset, width=1.0):
        return self.middle(min(t, 1.0)) + side * (self.half(t) * width + self.spread * t * offset)

    def section(self, ahead):
        for _, end, section in self.sections:
            if ahead < end:
                return section
        return self.sections[-1][2]

    # --- sky line ---------------------------------------------------------------------

    def backdrop(self, hy, pan):
        """Far distance: a pale plain or ridge, then a nearer tree line or roofline."""
        px, w = self.pb.px, self.w
        ahead = self.section(min(240.0, self.view.far - 1))

        def far_kind(side):
            if side.cover == "woods":
                return "woods"
            built = side.cover == "shops" or side.beyond == "town"
            if side.cover == "campus" or (built and self.scene.city):
                return "town"
            return "village" if built else side.beyond

        kinds = (far_kind(ahead.left), far_kind(ahead.right))
        for x in range(w):
            f = min(1.0, max(0.0, (x - w * 0.42) / (w * 0.16)))
            u = x + pan
            far = near = 0.0
            for weight, kind in ((1.0 - f, kinds[0]), (f, kinds[1])):
                if weight > 0.0:
                    a, b = _skyline(kind, u)
                    far, near = far + weight * a, near + weight * b
            kind = kinds[0] if f < 0.5 else kinds[1]
            far, near = round(far * hy), round(near * hy)
            ridge = (126, 162, 160) if kind == "hill" else (146, 178, 176)
            ridge_top = shade(ridge, 0.3, (196, 220, 214))
            for y in range(max(0, hy - far), hy - near):
                px[y][x] = ridge if y > hy - far else ridge_top
            if kind == "town":
                k = hash2(int(u // 5), 9)
                body = (80, 122, 90) if (int(u) % 5 == 4 and k % 3) else TOWN[k % len(TOWN)]
                crest = shade(body, 0.35)
            elif kind == "village":
                k = hash2(int(u // 4), 13)
                if k % 5 < 2 or near < 2:
                    body, crest = (70, 114, 82), (102, 146, 98)
                elif near > 0.14 * hy:
                    body, crest = (226, 224, 214), (150, 150, 146)
                else:
                    body, crest = VILLAGE[k % len(VILLAGE)], ROOFS[(k // 7) % len(ROOFS)]
            else:
                body, crest = ((64, 108, 80), (98, 142, 96)) if kind == "woods" else ((76, 118, 86), (108, 150, 100))
            for y in range(max(0, hy - near), hy):
                px[y][x] = crest if y == hy - near else body

    def valley(self, hy, top, pan, period):
        """Receding ridges drawn below the horizon when a descending road drops below eye level."""
        far = self.section(self.view.far - 1)
        height = top - hy
        count = max(1, min(4, height // 4))
        px = self.pb.px
        for x in range(self.w):
            spec = far.left if x < self.w // 2 else far.right
            dark, light = GROUND.get(spec.cover, GROUND["meadow"])[2:]
            wooded = spec.cover == "woods" or spec.beyond in ("woods", "hill")
            u = (x + pan) * math.tau / period
            ridges = [hy]
            for k in range(1, count):
                wave = 0.5 * math.sin((3 + 2 * k) * u + 1.9 * k) + 0.3 * math.sin((8 + 3 * k) * u + k)
                bump = hash2(int(x + pan) // 2, 31 + k) % 2 if wooded else 0
                line = hy + round(height * (k / count) ** 0.85 + wave * height / count * 0.42) - bump
                ridges.append(max(ridges[-1] + 1, min(top - 1, line)))
            ridges.append(top)
            for k in range(count):
                level = max(3, 7 - k)
                body = tint(dark if k % 2 else shade(light, 0.45, dark), level)
                crest = tint(light, level)
                for y in range(ridges[k], ridges[k + 1]):
                    px[y][x] = crest if y == ridges[k] and k else body

    # --- ground -----------------------------------------------------------------------

    def _ground_marks(self):
        """Flat ground features: side roads, driveways, rail crossings, interstates and ponds."""
        marks = []
        for ahead, mark in self.marks:
            if mark.kind in ("crossroad", "t-left", "t-right"):
                arms = (-1, 1) if mark.kind == "crossroad" else (-1,) if mark.kind == "t-left" else (1,)
                tone = CROSS_WALK if _is_mall(self.section(max(0.0, ahead))) else CROSS_ROAD
                marks += [(ahead - 4.0, ahead + 4.0, arm, 0.0, 400.0, tone) for arm in arms]
            elif mark.kind == "rail":
                marks.append((ahead - 2.6, ahead + 2.6, 0, -1.0, 400.0, (126, 118, 104)))
                marks += [(ahead + o - 0.35, ahead + o + 0.35, 0, -1.0, 400.0, (62, 58, 56)) for o in (-0.9, 0.9)]
            elif mark.kind == "underpass":  # interstate cutting below the bridge: two carriageways
                road, median, line = INTERSTATE
                for arm in (-1, 1):
                    marks.append((ahead - 12.0, ahead + 12.0, arm, 0.6, 400.0, road))
                    marks.append((ahead - 1.8, ahead + 1.8, arm, 0.6, 400.0, median))
                    marks += [(ahead + o - 0.2, ahead + o + 0.2, arm, 0.6, 400.0, line) for o in (-7.0, 7.0)]
            elif mark.kind == "overhead":  # shadow cast under the interstate deck
                marks.append((ahead - 8.0, ahead + 8.0, 0, -1.0, 400.0, (62, 64, 66)))
            elif mark.kind in ("creek", "river") and "water" not in self.section(max(0.0, ahead)).sides:
                marks += [(ahead - 3.5, ahead + 3.5, arm, 1.0, 400.0, GROUND["water"][2]) for arm in (-1, 1)]
            elif mark.kind == "pond":
                size = {"small": 8, "large": 22, "huge": 30}.get(mark.size, 14)
                off = reach(mark.setback)
                marks.append((ahead - size * 0.5, ahead + size * 0.5, mark.side, max(2.0, off - size * 0.3),
                              off + size * 0.6, GROUND["water"][3]))
            elif mark.kind in DRIVES and mark.side and 6 < mark.setback < 140:
                gravel = (176, 168, 148) if hash2(mark.distance, 5) % 3 else (150, 150, 152)
                marks.append((ahead - 1.3, ahead + 1.3, mark.side, 0.0, reach(mark.setback), gravel))
        return marks

    def ground(self):
        pb, w, spread = self.pb, self.w, self.spread
        marks = self._ground_marks()
        rows = list(self.view.rows())
        for index, (py, t, ahead) in enumerate(rows):
            beyond = rows[index - 1][2] if index else ahead + 40.0
            z = self.d + ahead
            section = self.section(ahead)
            mall_style = _mall_style(section)
            level = haze_level(t)
            m = spread * t
            mid = self.middle(t)
            row = pb.px[py]
            if mall_style and not section.bridge:
                width = _road_width(section)
                wide = self.half(t) * width
                left, right = int(mid - wide), int(mid + wide) + 1
                self._mall_ground(row, left, right, mid, m, z, beyond, level, t, section, mall_style)
            else:
                width, tone_a, tone_b, centre, edges, apron = ROADS[section.road]
                wide = self.half(t) * width
                left, right = int(mid - wide), int(mid + wide) + 1
                band = int(z / 7.0) & 1
                for side in (-1, 1):
                    spec = section.left if side < 0 else section.right
                    strip = 3.0 if apron == "walk" else 1.6 if apron == "shoulder" else 0.0
                    if section.bridge:
                        strip, gap = 0.0, 0.5
                    else:
                        gap = max(spec.edge, strip + (0.0 if spec.cover in ("shops", "lot") else 0.6))
                    road_x = left if side < 0 else right
                    strip_x = int(road_x + side * m * strip)
                    cover_x = int(road_x + side * m * gap)
                    spans = ((0, cover_x), (cover_x, strip_x), (strip_x, road_x)) if side < 0 \
                        else ((cover_x, w), (strip_x, cover_x), (road_x, strip_x))
                    a, b = max(0, spans[0][0]), min(w, spans[0][1])
                    if b > a:
                        self._cover(row, a, b, spec.cover, z, mid, m, level, t)
                        if t > 0.1 and 0 <= cover_x < w and spec.cover not in ("shops", "lot", "water"):
                            row[cover_x] = tint(shade(GROUND.get(spec.cover, GROUND["meadow"])[2], 0.28), level)
                    a, b = max(0, spans[1][0]), min(w, spans[1][1])
                    if b > a:
                        tone = WALK if spec.cover in ("shops", "lot") or section.bridge else VERGE
                        row[a:b] = [tint(tone[band], level)] * (b - a)
                    a, b = max(0, spans[2][0]), min(w, spans[2][1])
                    if b > a:
                        tone = WALK if apron == "walk" else SHOULDER
                        row[a:b] = [tint(tone[int(z / 2.5) & 1], level)] * (b - a)
                a, b = max(0, left), min(w, right)
                if b > a:
                    surface = tone_a if int(z / 4.0) & 1 else tone_b
                    if section.bridge:
                        surface = shade(surface, 0.25, (150, 150, 150))
                    if section.canopy == "tunnel":
                        surface = shade(surface, 0.30)
                    elif section.canopy == "partial":
                        surface = shade(surface, 0.12)
                    row[a:b] = [tint(surface, level)] * (b - a)
                    if t > 0.07 and not section.bridge and section.road != "path":  # worn wheel tracks and crumbling edges
                        track = tint(shade(surface, 0.10), level)
                        worn = max(1, int(wide * 0.15))
                        for lane in ((-0.5, 0.5) if centre else (-0.4, 0.4)):
                            x = int(mid + lane * wide - worn / 2)
                            if a <= x and x + worn <= b:
                                row[x:x + worn] = [track] * worn
                        if not edges:
                            row[a] = row[b - 1] = tint(shade(surface, 0.22, (92, 98, 76)), level)
                    if section.canopy == "tunnel" and t > 0.12:  # dappled sun through leaves
                        patch = tint(shade(surface, 0.30, (150, 150, 130)), level)
                        cell = int(z / 2.6)
                        pw = max(1, int(m * 0.8))
                        for n in range(3):
                            seed = hash2(cell, n)
                            if seed % 3:
                                cx = max(a, int(mid + ((seed % 200) / 100.0 - 1.0) * wide * 0.9))
                                ex = min(b, cx + pw)
                                if ex > cx:
                                    row[cx:ex] = [patch] * (ex - cx)
                    line = max(1, int(m * 0.25))
                    if edges and t > 0.05:
                        white = tint((234, 234, 226), level)
                        for lx, rx in ((max(0, left + line), min(w, left + 2 * line)),
                                       (max(0, right - 2 * line), min(w, right - line))):
                            if rx > lx:
                                row[lx:rx] = [white] * (rx - lx)
                    if centre == "double" or (centre == "dash" and int(z / 4.5) % 2 == 0):
                        lx, rx = max(0, int(mid - line / 2)), min(w, int(mid - line / 2) + line)
                        if rx > lx:
                            row[lx:rx] = [tint((228, 188, 60), level)] * (rx - lx)
                    if apron == "walk" and t > 0.08:
                        kerb = tint((206, 202, 190), level)
                        for x in (left - 1, right):
                            if 0 <= x < w:
                                row[x] = kerb
            for near_edge, far_edge, arm, inner, outer, tone in marks:
                if near_edge < beyond and far_edge > ahead:
                    fill = tint(tone, level)
                    for side in ((-1, 1) if arm == 0 else (arm,)):
                        if inner < 0:
                            xa, xb = (0, int(mid)) if side < 0 else (int(mid), w)
                        else:
                            edge_x = left if side < 0 else right
                            xa, xb = sorted((int(edge_x + side * m * inner), int(edge_x + side * m * outer)))
                        xa, xb = max(0, xa), min(w, xb + 1)
                        if xb > xa:
                            row[xa:xb] = [fill] * (xb - xa)

    def _mall_ground(self, row, left, right, mid, m, z, beyond, level, t, section, style):
        """Real-life Purdue campus mall ground & layered hardscape/planting sides."""
        w = self.w
        dim = 0.08 if section.canopy == "partial" else 0.0
        # Wrap periodic mall geometry to lap distance so ground, walls, and decor stay locked on Lap 2+.
        z_lap = z % self.scene.length
        z_beyond = (self.d + beyond) % self.scene.length

        def span_bounds(edge_x, side, d0, d1):
            xa, xb = sorted((int(edge_x + side * m * d0), int(edge_x + side * m * d1)))
            return max(0, xa), min(w, xb)

        def paint_span(edge_x, side, d0, d1, tone):
            xa, xb = span_bounds(edge_x, side, d0, d1)
            if xb > xa:
                row[xa:xb] = [tint(shade(tone, dim) if dim else tone, level)] * (xb - xa)

        def paint_speckled(xa, xb, base_tone, alt_tone, flower_a, flower_b, z_step, x_step, seed_salt):
            if xb <= xa:
                return
            row[xa:xb] = [tint(base_tone, level)] * (xb - xa)
            if t < 0.09 or m <= 0:
                return
            zi = int(z_lap / z_step)
            inv = 1.0 / max(1.0, m * x_step)
            fa, fb, alt = tint(flower_a, level), tint(flower_b, level), tint(alt_tone, level)
            for x in range(xa, xb):
                ci = int((x - mid) * inv)
                k = hash2(zi * 97 + ci, seed_salt)
                if k % 5 == 0:
                    row[x] = fa
                elif k % 7 == 0:
                    row[x] = fb
                elif k % 3 == 0:
                    row[x] = alt

        def paint_pavers(xa, xb, z_step, x_step, palette, seed_salt):
            if xb <= xa:
                return
            if t < 0.08 or m <= 0:
                row[xa:xb] = [tint(palette[0], level)] * (xb - xa)
                return
            zi = int(z_lap / z_step)
            inv = 1.0 / max(1.0, m * x_step)
            tones = tuple(tint(c, level) for c in palette)
            n = len(tones)
            for x in range(xa, xb):
                ci = int((x - mid) * inv)
                row[x] = tones[hash2(zi * 53 + ci + (zi & 1), seed_salt) % n]

        # 1. Base campus turf across both sides.
        if left > 0:
            self._cover(row, 0, min(w, left), section.left.cover, z_lap, mid, m, level, t)
        if right < w:
            self._cover(row, max(0, right), w, section.right.cover, z_lap, mid, m, level, t)

        slab_joint = t > 0.08 and int(z_lap / 3.2) != int(z_beyond / 3.2)

        def paint_slabs(a, b):
            if b <= a:
                return
            surf = MALL_CONCRETE[int(z_lap / 3.2) & 1]
            if slab_joint:
                surf = shade(surf, 0.16)
            if dim:
                surf = shade(surf, dim)
            row[a:b] = [tint(surf, level)] * (b - a)
            if t > 0.11:
                seam = int(mid)
                if a < seam < b:
                    row[seam] = tint(shade(surf, 0.14), level)

        if style == "memorial":
            # Left: Memorial Mall Green (flush lawn, periodic diagonal/cross concrete walkways & flowerbed borders).
            cross = (z_lap % 34.0) < 2.8
            if cross:
                paint_span(left, -1, 0.0, 42.0, MALL_CONCRETE[0])
            elif 2.8 <= (z_lap % 34.0) < 4.6:
                xa, xb = span_bounds(left, -1, 0.4, 8.5)
                paint_speckled(xa, xb, (54, 102, 44), (42, 86, 36), (222, 74, 72), (238, 134, 48), 0.7, 0.6, 17)
            elif t > 0.10 and 0 <= left - 1 < w:
                row[left - 1] = tint((64, 118, 52), level)
            # Right: Stewart Center concrete apron / sidewalk + foundation mulch/shrub border.
            paint_span(right, 1, 0.0, 0.4, MALL_CURB)
            apron_tone = MALL_CONCRETE[int(z_lap / 3.2) & 1]
            if slab_joint:
                apron_tone = shade(apron_tone, 0.14)
            paint_span(right, 1, 0.4, 5.0, shade(apron_tone, 0.06))
            xa, xb = span_bounds(right, 1, 5.0, 6.2)
            paint_speckled(xa, xb, MALL_MULCH[0], (52, 98, 44), (68, 122, 52), (82, 58, 42), 0.8, 0.7, 19)
            # Central path: brushed warm buff concrete slabs with crisp center control joint (Hello Walk).
            paint_slabs(max(0, left), min(w, right))

        elif style == "centennial":
            # Centennial Mall: slate cycle track, left sidewalk + bike pads, right rain garden + rose-brick promenade.
            cross = (z_lap % 26.0) < 3.4
            band = (z_lap % 13.0) < 1.3
            # Left side: curb, concrete sidewalk (brick apron at crosswalks), bike-rack pads & perennial beds.
            paint_span(left, -1, 0.0, 0.5, MALL_CURB)
            if cross:
                xa, xb = span_bounds(left, -1, 0.5, 5.2)
                paint_pavers(xa, xb, 0.7, 0.55, (MALL_BRICK[0], MALL_BRICK[1], (184, 142, 126)), 23)
            else:
                sw = MALL_CONCRETE[int(z_lap / 2.8) & 1]
                if t > 0.08 and int(z_lap / 2.8) != int(z_beyond / 2.8):
                    sw = shade(sw, 0.14)
                paint_span(left, -1, 0.5, 3.0, sw)
                if (z_lap % 26.0) < 12.0:
                    paint_span(left, -1, 3.0, 5.2, (186, 182, 174))
                else:
                    xa, xb = span_bounds(left, -1, 3.0, 5.2)
                    paint_speckled(xa, xb, (56, 102, 44), (44, 86, 36), (238, 196, 40), (222, 86, 142), 0.7, 0.55, 29)
            # Right side: curb -> rain garden with Black-eyed Susans -> inner curb -> wide brick promenade -> beds.
            paint_span(right, 1, 0.0, 0.5, MALL_CURB)
            if cross:
                paint_span(right, 1, 0.5, 3.0, MALL_CONCRETE[0])
            else:
                xa, xb = span_bounds(right, 1, 0.5, 2.6)
                paint_speckled(xa, xb, (56, 104, 44), (72, 120, 52), (242, 198, 38), (226, 174, 26), 0.65, 0.5, 31)
                paint_span(right, 1, 2.6, 3.0, MALL_CURB)
            if band:
                paint_span(right, 1, 3.0, 9.4, (216, 212, 202))
            else:
                xa, xb = span_bounds(right, 1, 3.0, 9.4)
                paint_pavers(xa, xb, 0.65, 0.55, ((182, 134, 120), (168, 120, 106), (176, 130, 114), (156, 112, 100)), 37)
            # Raised mulched hydrangea/grass planting bed behind the limestone seat wall.
            if not cross:
                xa, xb = span_bounds(right, 1, 9.4, 11.8)
                paint_speckled(xa, xb, (64, 112, 50), (84, 62, 44), (202, 222, 118), (82, 132, 60), 0.75, 0.6, 41)
            # Rider's dedicated 2-way bike lane: slate gray with concrete-and-charcoal zebra crosswalks.
            a, b = max(0, left), min(w, right)
            if b > a:
                surf = MALL_BIKE[int(z_lap / 4.0) & 1]
                if dim:
                    surf = shade(surf, dim)
                if cross and t > 0.08:
                    span = max(1, right - left)
                    light_bar, dark_bar = tint((212, 208, 198), level), tint((84, 88, 96), level)
                    for x in range(a, b):
                        row[x] = light_bar if ((x - left) * 9 // span) % 2 == 0 else dark_bar
                else:
                    row[a:b] = [tint(surf, level)] * (b - a)

        elif style == "purdue":
            # Purdue Mall / Engineering Fountain: warm tan pavers, concrete curbs, sculpted lawn, pink begonia borders.
            cross = (z_lap % 28.0) < 3.6
            for side in (-1, 1):
                ex = left if side < 0 else right
                paint_span(ex, side, 0.0, 0.7, MALL_CURB)
                if t > 0.10:
                    trim_x = int(ex + side * m * 0.7)
                    if 0 <= trim_x < w:
                        row[trim_x] = tint((116, 112, 106), level)
                if cross:
                    xa, xb = span_bounds(ex, side, 0.7, 16.0)
                    paint_pavers(xa, xb, 0.7, 0.6, (MALL_TAN_PAVER[0], MALL_TAN_PAVER[1], (198, 188, 172)), 43)
                else:
                    xa, xb = span_bounds(ex, side, 4.8, 6.6)
                    paint_speckled(xa, xb, (76, 56, 42), (52, 98, 42), (220, 66, 130), (240, 108, 162), 0.6, 0.5, 47)
            a, b = max(0, left), min(w, right)
            if b > a:
                p0, p1 = (shade(c, dim) for c in MALL_TAN_PAVER) if dim else MALL_TAN_PAVER
                paint_pavers(a, b, 0.75, 0.65, (p0, p1, shade(p0, 0.06)), 53)

        else:
            # Stadium Mall: brushed concrete promenade, periodic 3-tone herringbone brick crosswalk plazas & tree allée.
            plaza = (z_lap % 38.0) < 6.5
            for side in (-1, 1):
                ex = left if side < 0 else right
                paint_span(ex, side, 0.0, 0.4, MALL_CURB)
                if plaza:
                    paint_span(ex, side, 0.4, 5.0, MALL_CONCRETE[0])
                    xa, xb = span_bounds(ex, side, 5.0, 7.2)
                    paint_speckled(xa, xb, (54, 102, 42), MALL_MULCH[0], (232, 132, 38), (218, 76, 126), 0.7, 0.6, 59)
                else:
                    xa, xb = span_bounds(ex, side, 4.2, 5.4)
                    paint_speckled(xa, xb, (64, 114, 50), MALL_MULCH[0], (78, 134, 58), (88, 64, 46), 0.9, 0.7, 61)
                    paint_span(ex, side, 7.2, 9.2, MALL_CONCRETE[1])
            a, b = max(0, left), min(w, right)
            if b > a:
                if plaza:
                    border = (z_lap % 38.0) < 0.55 or (z_lap % 38.0) > 5.95
                    if border:
                        row[a:b] = [tint(MALL_CURB, level)] * (b - a)
                    else:
                        paint_pavers(a, b, 0.55, 0.50,
                                     ((158, 104, 94), (114, 116, 122), (176, 160, 142), (138, 92, 86), (130, 130, 134)),
                                     67)
                else:
                    paint_slabs(a, b)

    def _cover(self, row, a, b, cover, z, mid, m, level, t):
        pattern, stripe, tone_a, tone_b = GROUND.get(cover, GROUND["meadow"])
        if pattern == "rows":
            if m * stripe >= 2.0:
                first, second = tint(tone_a, level), tint(tone_b, level)
                inv = 1.0 / (m * stripe)
                row[a:b] = [first if int((x - mid) * inv) & 1 else second for x in range(a, b)]
            else:
                row[a:b] = [tint(shade(tone_a, 0.5, tone_b), level)] * (b - a)
            return
        if pattern == "bands":
            row[a:b] = [tint(tone_a if int(z / stripe) & 1 else tone_b, level)] * (b - a)
            if cover == "water" and t > 0.1:
                seed = hash2(int(z * 1.7), a)
                if seed % 2 == 0:
                    x = a + seed % (b - a)
                    ex = min(b, x + 3)
                    row[x:ex] = [tint((176, 208, 224), level)] * (ex - x)
            return
        base = tone_a if int(z / stripe) & 1 else shade(tone_a, 0.07, tone_b)
        row[a:b] = [tint(base, level)] * (b - a)
        if t < 0.1 or m <= 0:
            return
        # World-fixed grass tufts and wildflowers slide smoothly towards the rider.
        depth = int(z / 0.8)
        tuft = tint(shade(tone_a, 0.6, tone_b), level)
        wide = 2 if m > 2.2 else 1
        for cell in range(int((a - mid) / m / 5.0), int((b - mid) / m / 5.0) + 1):
            k = hash2(depth * 131 + cell, 7)
            if k % 3:
                continue
            x = int(mid + (cell + (k >> 4) % 16 / 16.0) * 5.0 * m)
            if a <= x and x + wide <= b:
                tone = tint((238, 220, 118) if k & 64 else (236, 240, 244), level) \
                    if (cover == "meadow" and k % 5 == 0) else tuft
                row[x:x + wide] = [tone] * wide

    # --- things standing on the ground ------------------------------------------------

    def _walls(self, section, k):
        spec = section.left if k == 0 else section.right
        if section.bridge:
            woods = [("woods", max(6.0, spec.edge) + WOODS_BACKSET, WOODS_FULL)] if spec.cover == "woods" else []
            return woods + [("guardrail" if woods or section.road in ("lane", "path") else "parapet", 0.5, 1.1)]
        style = _mall_style(section)
        if style == "centennial" and k == 1:
            return [("seatwall", 9.4, 1.10)]
        if style == "purdue":
            return [("hedge", 6.2, 1.20), ("seatwall", 5.2, 1.10)]
        if spec.cover == "woods":
            return [("woods", spec.edge + WOODS_BACKSET, WOODS_FULL)]
        if spec.cover == "corn":
            return [("corn", spec.edge, 2.5)]
        if spec.cover == "shops":
            return [("facade" if self.scene.city else "shopfront", max(2.5, spec.edge), 1.0)]
        if spec.cover == "pasture":
            return [("fence", max(1.5, spec.edge - 0.5), 1.3)]
        return []

    def sprites(self):
        """Yield standing objects as (depth_m, payload) for back-to-front painter's sorting."""
        far = self.view.far
        gaps = {-1: [], 1: []}
        for ahead, mark in self.marks:
            if mark.kind in ("crossroad", "t-left", "t-right"):
                for arm in ((-1, 1) if mark.kind == "crossroad" else (-1,) if mark.kind == "t-left" else (1,)):
                    gaps[arm].append((ahead - 5.0, ahead + 5.0))
            elif mark.side and mark.setback < 30 and (_special(mark) or mark.kind in STANDOUT):
                wide = (PAINTERS.get(_special(mark) or mark.kind) or PAINTERS["house"]).half
                gaps[mark.side].append((ahead - wide - 2.0, ahead + wide + 2.0))
        # Continuous walls cut into perspective slabs; start behind camera to avoid edge pop-in.
        for start, end, section in [(SLABS[0], 0.0, self.sections[0][2])] + self.sections:
            width = _road_width(section)
            for k, side in ((0, -1), (1, 1)):
                for kind, offset, height in self._walls(section, k):
                    for near, beyond in zip(SLABS, SLABS[1:]):
                        a, b = max(start, near), min(end, beyond, far)
                        if b - a < 0.05:
                            continue
                        if kind == "woods":
                            centre = (a + b) / 2
                            back = 18.0 if any(lo < centre < hi for lo, hi in gaps[side]) else 0.0
                            yield b, ("slab", kind, side, offset + back, height, a, b, width)
                            continue
                        pieces = [(a, b)]
                        cut_spans = list(gaps[side])
                        if kind in ("seatwall", "hedge"):
                            period = 26.0 if _mall_style(section) == "centennial" else 28.0
                            station = self.d % self.scene.length
                            k0 = math.floor((station + a - 6.0) / period)
                            k1 = math.floor((station + b + 2.0) / period) + 1
                            for kk in range(k0, k1):
                                cut_spans.append((kk * period - 1.5 - station, kk * period + 5.0 - station))
                        for lo, hi in cut_spans:
                            nxt = []
                            for pa, pb in pieces:
                                if hi <= pa or lo >= pb:
                                    nxt.append((pa, pb))
                                else:
                                    if lo > pa:
                                        nxt.append((pa, lo))
                                    if hi < pb:
                                        nxt.append((hi, pb))
                            pieces = nxt
                        for pa, pb in pieces:
                            if pb - pa >= 0.05:
                                yield pb, ("slab", kind, side, offset, height, pa, pb, width)
        # End-cap walls where woods, corn, or a storefront row begin, plus campus mall gateways.
        for (_, _, before), (start, _, section) in zip(self.sections, self.sections[1:]):
            b_style, s_style = _mall_style(before), _mall_style(section)
            if b_style == "stadium" and s_style != "stadium":
                arch = start - 6.0
                if 0.5 < arch < far:
                    yield arch, ("gateway", _road_width(before))
            if not 0.5 < start < far:
                continue
            if s_style == "memorial" and b_style != "memorial":
                for side in (-1, 1):
                    yield start, ("pier", side, 0.9, 0)
            for k, side in ((0, -1), (1, 1)):
                had = {kind for kind, _, _ in self._walls(before, k)}
                for kind, offset, height in self._walls(section, k):
                    if kind in ("woods", "corn", "facade", "shopfront") and kind not in had:
                        yield start, ("face", kind, side, offset, height, start, _road_width(section))
        for side, spans in gaps.items():
            for _, hi in spans:
                if not 0.5 < hi < far or any(p < hi < q for p, q in spans):
                    continue
                section = self.section(hi)
                for kind, offset, height in self._walls(section, 0 if side < 0 else 1):
                    if kind in ("facade", "shopfront"):
                        yield hi, ("face", kind, side, offset, height, hi, _road_width(section))
        for ahead, mark in self.spans:
            length = {"small": 60, "medium": 120, "large": 200, "huge": 260}.get(mark.size, 160)
            kind, height = ("truss", 9.0) if "rail" in mark.label.lower() else ("girder", 6.5)
            width = _road_width(self.section(max(0.0, ahead)))
            for near, beyond in zip(SLABS, SLABS[1:]):
                a, b = max(ahead - length / 2, near), min(ahead + length / 2, beyond, far)
                if b - a >= 0.05:
                    yield b, ("slab", kind, mark.side, reach(mark.setback), height, a, b, width)
        yield from self._decor(far)
        for ahead, mark in self.scene.landmarks_ahead(self.d, 2600):
            if ahead <= 1.0:
                continue
            if mark.kind in TALL and (mark.setback > 160 or ahead > far):
                depth = math.hypot(ahead, mark.setback)
                if depth < 2600:
                    yield depth, ("skyline", mark, ahead)
            elif ahead < far and (mark.kind != "pond" or mark.label):
                yield ahead, ("mark", mark)

    def _decor(self, far):
        """Trees, poles, bales, parked cars: placed on a lap-fixed grid so they never swim."""
        length = self.scene.length
        station = self.d % length
        spacing = 6.0
        for start in (station, station - length, station + length):
            first = max(0, math.floor((start - 4.5) / spacing))
            last = min(math.ceil(length / spacing), math.floor((start + far) / spacing) + 1)
            for i in range(first, last):
                for k, side in ((0, -1), (1, 1)):
                    seed = hash2(i, side + 7)
                    at = i * spacing + seed % 6
                    ahead = at - start
                    if not -4.0 < ahead <= far or at >= length:
                        continue
                    section = self.scene.at(at)
                    spec = section.left if k == 0 else section.right
                    cover = spec.cover
                    urban = section.road in ("street", "avenue", "brick")
                    if section.bridge:
                        if ahead > 0.5 and ((seed % 5 == 0 and urban) or (section.road == "highway" and seed % 9 == 0)):
                            yield ahead, ("lamp", side, 0.2)
                        continue
                    if cover == "woods":
                        if ahead < 190:
                            yield ahead, ("tree", side, max(2.0, spec.edge + (seed >> 4) % 6 - 1.0), seed,
                                          "pine" if seed % 7 == 0 else "oak")
                    elif spec.trees == "line" and seed % 2 == 0:
                        yield ahead, ("tree", side, max(2.0, spec.edge * 0.5 + 1.5), seed, "oak")
                    elif cover in ("lawn", "yards", "campus", "golf", "cemetery") and not _is_mall(section) and seed % (5 if cover == "campus" else 9) == 0:
                        yield ahead, ("tree", side, spec.edge + 2 + (seed >> 3) % 28, seed,
                                      "pine" if seed % 3 == 0 else "maple")
                    elif cover == "scrub" and seed % 3 == 0:
                        yield ahead, ("tree", side, spec.edge + (seed >> 3) % 20, seed, "bush" if seed % 2 else "maple")
                    elif cover in ("meadow", "marsh") and seed % 8 == 0:
                        yield ahead, ("tree", side, spec.edge + 2 + (seed >> 3) % 30, seed, "bush")
                    elif ahead > 0.5 and cover == "hay" and seed % 9 == 0:
                        yield ahead, ("bale", side, spec.edge + 4 + (seed >> 3) % 40)
                    elif ahead > 0.5 and cover == "pasture" and seed % 13 == 0:
                        yield ahead, ("cow", side, spec.edge + 5 + (seed >> 3) % 30, seed)
                    elif ahead > 0.5 and cover == "cemetery" and seed % 2 == 0:
                        yield ahead, ("stone", side, spec.edge + 2 + (seed >> 3) % 22, seed)
                    elif ahead > 0.5 and cover == "lot" and seed % 2 == 0:
                        yield ahead, ("car", side, spec.edge + 3 + ((seed >> 3) % 4) * 5.5, seed)
                    if urban and cover in ("shops", "yards", "campus"):
                        if ahead > 0.5 and seed % 5 == 1 and cover != "campus":
                            yield ahead, ("car", side, -1.3, seed)
                        elif ahead > 0.5 and seed % 7 == 3:
                            yield ahead, ("lamp", side, 1.0)
                        elif seed % 6 == 2 and cover == "shops":
                            yield ahead, ("tree", side, 1.8, seed, "street")
                    elif _is_mall(section):
                        style = _mall_style(section)
                        if style == "memorial":
                            if seed % 4 == 0:
                                off = (7.5 if side < 0 else 9.0) + (seed >> 3) % 16
                                yield ahead, ("tree", side, off, seed, "oak" if seed % 2 == 0 else "maple")
                            if ahead > 0.5:
                                if i % 4 == 1 and _mall_style(self.scene.at(at - 6.0)) == "memorial":
                                    yield ahead, ("lamp", side, 1.4 if side < 0 else 1.5, 2 if side > 0 else 1)
                                elif side > 0 and i % 3 == 0:
                                    yield ahead, ("bike_rack", side, 3.6, seed)
                                elif side > 0 and i % 4 == 2:
                                    yield ahead, ("planter", side, 5.4, 1)
                                elif side < 0 and i % 6 == 3:
                                    yield ahead, ("bench", side, 2.2, 0)
                                elif side > 0 and i % 5 == 3:
                                    yield ahead, ("bench", side, 2.4, 1)
                        elif style == "centennial":
                            if seed % 4 == 0:
                                off = (8.0 if side < 0 else 13.0) + (seed >> 3) % 14
                                yield ahead, ("tree", side, off, seed, "oak" if seed % 2 == 0 else "maple")
                            if ahead > 0.5 and (at % 26.0) >= 4.2:
                                if side > 0 and i % 3 == 1:
                                    # Iconic Purdue black lamppost with twin overflowing pink petunia baskets in the rain garden.
                                    yield ahead, ("lamp", side, 1.55, 2)
                                elif side < 0 and i % 4 == 2:
                                    yield ahead, ("lamp", side, 3.2, 2)
                                elif side < 0 and i % 3 == 0 and (at % 26.0) < 12.0:
                                    yield ahead, ("bike_rack", side, 3.9, seed)
                                elif side < 0 and i % 5 == 4:
                                    yield ahead, ("bench", side, 3.4, 1)
                                elif side > 0 and i % 4 == 0:
                                    yield ahead, ("bench", side, 8.2, 1)
                                elif side > 0 and i % 3 == 2:
                                    yield ahead, ("planter", side, 8.7, 0 if i % 6 == 2 else 1)
                        elif style == "purdue":
                            if seed % 4 == 0:
                                yield ahead, ("tree", side, 8.5 + (seed >> 3) % 14, seed, "maple" if seed % 2 == 0 else "oak")
                            if ahead > 0.5:
                                if i % 4 == 1:
                                    yield ahead, ("lamp", side, 1.3, 2 if i % 8 == 1 else 1)
                                elif (at % 28.0) < 5.5 and i % 2 == 0:
                                    yield ahead, ("pier", side, 5.0, 1)
                        else:  # stadium mall: crisp formal tree allée + paver plaza furniture
                            if i % 2 == 0:
                                at_grid = i * spacing
                                a_grid = at_grid - start
                                if -4.0 < a_grid <= far and at_grid < length and (at_grid % 38.0) >= 7.0:
                                    yield a_grid, ("tree", side, 4.8, seed, "maple" if i % 4 == 0 else "oak")
                            if ahead > 0.5:
                                in_plaza = (at % 38.0) < 6.8
                                if in_plaza and i % 2 == 0:
                                    yield ahead, ("bench", side, 2.4, 1)
                                elif in_plaza:
                                    yield ahead, ("planter", side, 2.9, 2)
                                elif i % 4 == 1:
                                    yield ahead, ("lamp", side, 1.5, 1)
                                elif i % 5 == 3:
                                    yield ahead, ("bike_rack", side, 3.4, seed)
                                elif i % 3 == 0:
                                    yield ahead, ("planter", side, 5.8, 1)
            pole_gap = 46.0
            for i in range(max(0, math.floor(start / pole_gap)), math.floor((start + far) / pole_gap) + 1):
                at = i * pole_gap
                ahead = at - start
                if not 1.0 < ahead <= far or at >= length:
                    continue
                section = self.scene.at(at)
                if section.bridge or section.poles == "none":
                    continue
                for side in ((-1, 1) if section.poles == "both" else (-1,) if section.poles == "left" else (1,)):
                    spec = section.left if side < 0 else section.right
                    yield ahead, ("pole", side, max(1.6, min(3.6, spec.edge - 0.6)), pole_gap)
        for ahead, mark in self.marks:
            if mark.kind in ("house", "farmhouse", "mobile_home") and mark.setback > 9 and 1 < ahead < 200 \
                    and self.section(ahead).road in ("lane", "road", "highway"):
                yield ahead + 2.2, ("mailbox", mark.side, 1.4)

    def draw(self, ahead, payload):
        """Draw one sprite; *ahead* is the depth it was sorted by."""
        kind = payload[0]
        if kind == "slab":
            return self._slab(*payload[1:])
        if kind == "face":
            return self._face(*payload[1:])
        if kind == "skyline":
            return self._skyline(payload[1], payload[2], ahead)
        t, y = self.view.project(ahead)
        base = round(y)
        width = _road_width(self.section(ahead))
        level = haze_level(t)
        m = self.unit * t
        if kind == "mark":
            return self._mark(payload[1], ahead, t, base, width, level, m)
        if kind == "gateway":
            return self._gateway(t, base, payload[1], level, m)
        side, offset = payload[1], payload[2]
        x = self.x(t, side, offset, width)
        if x < -40 * m - 4 or x > self.w + 40 * m + 4:
            return
        if kind == "tree":
            draw_tree(self.pb, x, base, m, payload[4], payload[3], level, self.sun_left)
        elif kind == "pole":
            self._pole(x, base, m, level, ahead, side, offset, payload[3])
        else:
            PAINTERS[kind](Brush(self.pb, x, base, m, level, self.sun_left), payload[3] if len(payload) > 3 else 0, side)

    def _blit_col(self, px, x, base, clip, first, column):
        top = base - len(column) + 1
        for i in range(max(first, -top), min(len(column), clip - top)):
            tone = column[i]
            if tone is not None:
                px[top + i][x] = tone

    def _slab(self, kind, side, offset, height, near, far, width):
        _, cell_size, repeat = WALLS[kind]
        pb, px = self.pb, self.pb.px
        t0, y0 = self.view.project(far)
        t1, y1 = self.view.project(near)
        x0, x1 = self.x(t0, side, offset, width), self.x(t1, side, offset, width)
        span = x1 - x0
        first_x, last_x = sorted((int(round(x0)), int(round(x1))))
        if last_x == first_x:
            last_x = first_x + 1
        clip = pb.clip_bottom
        is_shop = kind in ("facade", "shopfront")
        base_d = (self.d % self.scene.length) if kind in ("seatwall", "hedge") else self.d
        for x in range(max(0, first_x), min(self.w, last_x)):
            f = 0.5 if abs(span) < 0.01 else min(1.0, max(0.0, (x + 0.5 - x0) / span))
            t = t0 + f * (t1 - t0)
            base = int(y0 + f * (y1 - y0))
            cell = int((base_d + NEAR / t - NEAR) / cell_size)
            tall, front = (self._storefront(kind, side, cell)[0::3]) if is_shop else (height, None)
            n = max(1, int(tall * self.unit * t + 0.5))
            if n <= 400:
                self._blit_col(px, x, base, clip, *_column(kind, n, cell % repeat, haze_level(t), front))

    def _face(self, kind, side, offset, height, ahead, width):
        """End of a wall seen square-on from its roadside corner out to the screen edge."""
        if kind in ("facade", "shopfront"):
            return self._end_wall(kind, side, offset, ahead, width)
        _, cell_size, repeat = WALLS[kind]
        pb, px = self.pb, self.pb.px
        t, y = self.view.project(ahead)
        base, corner = int(y), self.x(t, side, offset, width)
        n = max(1, int(height * self.unit * t + 0.5))
        grain = self.spread * t * cell_size
        if n > 400 or grain <= 0:
            return
        level = haze_level(t)
        shift = hash2(int(self.d + ahead), 3) % repeat
        clip = pb.clip_bottom
        xs = range(max(0, int(corner)), self.w) if side > 0 else range(0, min(self.w, int(corner) + 1))
        for x in xs:
            cell = (int(abs(x + 0.5 - corner) / grain) + shift) % repeat
            self._blit_col(px, x, base, clip, *_column(kind, n, cell, level))

    def _storefront(self, kind, side, cell):
        """Height in metres, front colour and storeys of the building a storefront cell belongs to."""
        b = cell // FACADE_CELLS
        front = self.fronts.get((side, b)) if self.fronts else None
        if front:
            return front[1] * 3.7 + 0.9, front[0], front[1], front
        return (FACADE_HEIGHTS if kind == "facade" else LOW_HEIGHTS)[b % 8], None, 0, None

    def _end_wall(self, kind, side, offset, ahead, width):
        """Side wall of the first building in a row, facing the rider across a street or gap."""
        pb, px = self.pb, self.pb.px
        t, y = self.view.project(ahead)
        base, level = int(y), haze_level(t)
        cell = int((self.d + ahead + 0.6) / WALLS[kind][1])
        tall, paint, floors, _ = self._storefront(kind, side, cell)
        n = int(tall * self.unit * t + 0.5)
        if not 2 <= n <= 400:
            return
        b = cell // FACADE_CELLS
        wall = paint or FACADES[b % 8]
        storeys = floors or (2 if kind == "shopfront" else max(2, round(tall / 3.6)))
        lit = (side < 0) == self.sun_left
        face = tint(shade(wall, 0.0 if lit else 0.22), level)
        trim = tint(shade(wall, 0.45, (236, 230, 214)), level)
        dark, glass = tint(shade(wall, 0.42), level), tint((58, 78, 96), level)
        corner = self.x(t, side, offset, width)
        depth = self.spread * t * 15.0
        lo, hi = (corner, corner + depth) if side > 0 else (corner - depth, corner)
        top, per = base - n + 1, n / storeys
        cornice = max(1, round(per * 0.14))
        seed = hash2(b, 5)
        course = tint(shade(wall, 0.08 if lit else 0.30), level)
        ghost = storeys > 1 and seed % 3 == 0  # faded painted brick ghost-sign on upper wall
        sign = tint(shade(lighten(wall, 0.34), 0.0 if lit else 0.18), level)
        letters = tint(shade(wall, 0.25 if lit else 0.40), level)
        coursed = n >= 10 and wall[0] > wall[2] + 30
        for x in range(max(0, int(lo)), min(self.w, int(hi) + 1)):
            f = (x + 0.5 - lo) / max(1.0, hi - lo)
            f = f if side > 0 else 1.0 - f
            pane = 0.18 < f < 0.32 or 0.55 < f < 0.69
            spout = n >= 8 and 0.02 < f < 0.05
            door = 0.72 < f < 0.84
            for i in range(max(0, -top), min(n, pb.clip_bottom - top)):
                storey = min(storeys - 1, int(i / per))
                part = i / per - storey
                if i < cornice:
                    tone = trim
                elif f > 0.94 or spout:
                    tone = dark
                elif ghost and storey == 0 and 0.12 < f < 0.80 and 0.25 < part < 0.85:
                    band = 0.40 < part < 0.50 or 0.62 < part < 0.70
                    tone = letters if band and int(f * 40) % 3 else sign
                elif pane and storey < storeys - 1 and 0.3 < part < 0.7:
                    tone = glass
                elif door and storey == storeys - 1 and part > 0.38:
                    tone = dark
                elif coursed and i % 3 == 2:
                    tone = course
                else:
                    tone = face
                px[top + i][x] = tone

    def _gateway(self, t, base, width, level, m):
        """Purdue Gateway to the Future Arch: twin stepped limestone piers with lanterns and curved steel arch."""
        lx = self.x(t, -1, 1.4, width)
        rx = self.x(t, 1, 1.4, width)
        if rx < -20 or lx > self.w + 20:
            return
        for px, side in ((lx, -1), (rx, 1)):
            PAINTERS["pier"](Brush(self.pb, px, base, m, level, self.sun_left), 2, side)
        # Graceful dark-steel double-chord arch spanning between the twin limestone piers.
        arch_dk, arch_hi = tint((34, 38, 44), level), tint((206, 184, 126), level)
        x0, x1 = int(round(lx)), int(round(rx))
        span = max(1, x1 - x0)
        thick = max(2, int(0.65 * m))
        for x in range(max(0, x0), min(self.w, x1 + 1)):
            f = (x - x0) / span
            rise = 4.8 + 1.85 * math.sin(f * math.pi)
            y = base - int(round(rise * m))
            for dy in range(thick):
                mid_letter = 0 < dy < thick - 1 and 0.14 < f < 0.86 and (x - x0) % 2 == 0
                self.pb.set_px(x, y - dy, arch_hi if mid_letter else arch_dk)

    def _pole(self, x, base, m, level, ahead, side, offset, gap):
        pb = self.pb
        wood = tint((98, 78, 58), level)
        top = base - int(9.5 * m)
        xi, thick = int(round(x)), max(1, int(0.35 * m))
        for y in range(max(0, top), min(pb.clip_bottom, base + 1)):
            for dx in range(thick):
                pb.set_px(xi + dx, y, wood)
        arm = max(1, int(1.1 * m))
        for dx in range(-arm, arm + thick):
            pb.set_px(xi + dx, top + max(1, int(0.6 * m)), wood)
        nearer = ahead - gap
        if nearer > -NEAR * 0.8:
            if nearer >= 0:
                t2, y2 = self.view.project(nearer)
            else:
                t2 = NEAR / (NEAR + nearer)
                y2 = self.view.project(0.0)[1] + (t2 - 1.0) * (self.h * 0.56)
            x2 = self.x(t2, side, offset, _road_width(self.section(max(0.0, nearer))))
            top2 = y2 - 9.5 * self.unit * t2
            wire = tint((52, 52, 58), min(8, level + 1))
            steps = int(max(abs(x2 - x), abs(top2 - top), 1))
            sag = 0.9 * m
            for n in range(steps + 1):
                f = n / steps
                alpha = 0.8 * (1.0 - f) ** 2 if nearer < 0 else 0.9 - 0.15 * f
                if alpha > 0.06:
                    pb.blend_px(int(x + (x2 - x) * f), int(top + (top2 - top) * f + sag * 4 * f * (1 - f)) + 1,
                                wire, alpha)

    def _mark_layout(self, mark, t, base, width, m):
        """Return (painter, special, scale, side, height, x) for a standing building/monument landmark."""
        kind = mark.kind
        painter = PAINTERS.get(kind) or PAINTERS["house"]
        if kind == "courthouse" and colour(mark.walls) not in (None, *CLASSIC):
            painter = PAINTERS["civic"]  # modern brick/concrete county building without classic dome
        scale = 1.0
        special = _special(mark)
        if special:
            painter, scale = PAINTERS[special], 1.25
        side = mark.side or 1
        height = mark.floors * 3.4 + 4.0 if (mark.floors and not special and kind in ("hall", "apartment", "parking")) \
            else painter.height
        room = max(8.0, base - 3.0)  # shorten tall landmarks near the camera so roofs stay on screen
        if height > 14 and height * m * scale > room:
            scale = room / (height * m)
        away = max(self.spread * t * (reach(mark.setback) + painter.depth), m * scale * (painter.half + 0.6))
        x = self.middle(t) + side * (self.half(t) * width + away)
        return painter, special, scale, side, height, x

    def _mark_caption(self, mark, ahead, t, base, width, m):
        """Emit a label caption for *mark* without drawing pixels (shared by collect_labels and _mark)."""
        if not mark.label:
            return
        kind = mark.kind
        if kind in CROSSINGS:
            if kind in ("underpass", "overhead"):
                self._label(self.x(t, 1, 2.0, width), base - (8.5 if kind == "overhead" else 2.6) * m,
                            mark.label, ahead, (250, 250, 250), (34, 64, 150), 140, 1)
            elif kind in ("creek", "river") and 8 < ahead < 120:
                self._label(self.x(t, 1, 2.6, width), base - 3.4 * m,
                            mark.label, ahead, (236, 240, 236), (36, 96, 62), 95, 1)
            elif kind in ("crossroad", "t-left", "t-right"):
                arm = -1 if kind == "t-left" else 1
                self._label(self.x(t, arm, 2.4, width), base - 3.6 * m,
                            mark.label, ahead, (240, 244, 240), (28, 104, 64), 85)
            return
        if kind in SIGNS or kind == "pond":
            side = mark.side or 1
            x = self.x(t, side, max(3.2, min(9.0, mark.setback)), width)
            ink, plate = ((244, 246, 244), (26, 98, 60)) if kind == "town_sign" else ((250, 240, 214), (112, 74, 46))
            self._label(x, base - 3.2 * m, mark.label, ahead, ink, plate, 120, 0)
            return
        if mark in self.fronted:
            if len(mark.label) < 30:
                self._label(self.x(t, mark.side, 3.0, width), base - 9.5 * m, mark.label, ahead,
                            (244, 244, 240), (30, 34, 46), 80, 2)
            return
        painter, special, scale, _, height, x = self._mark_layout(mark, t, base, width, m)
        if -painter.half * m * scale <= x <= self.w + painter.half * m * scale and (
                special or kind in TALL or (kind in LABELLED and mark.setback < 70 and len(mark.label) < 30)):
            self._label(x, base - height * m * scale - 2, mark.label, ahead, (244, 244, 240), (30, 34, 46),
                        150 if special else 90, 0 if special else 2)

    def _mark(self, mark, ahead, t, base, width, level, m):
        kind = mark.kind
        if kind in CROSSINGS:
            if kind == "rail":
                for side in (-1, 1):
                    PAINTERS["crossbuck"](Brush(self.pb, self.x(t, side, 2.2, width), base, m, level, self.sun_left), 0, side)
            elif kind in ("underpass", "overhead"):
                self._interstate(mark, ahead, t, base, width, level)
                return
            elif kind in ("creek", "river"):
                if mark.label and 8 < ahead < 120:
                    x = self.x(t, 1, 2.6, width)
                    PAINTERS["sign"](Brush(self.pb, x, base, m, level, self.sun_left), 2, 1)
            else:
                arm = -1 if kind == "t-left" else 1
                x = self.x(t, arm, 2.4, width)
                PAINTERS["sign"](Brush(self.pb, x, base, m, level, self.sun_left), 0, arm)
            self._mark_caption(mark, ahead, t, base, width, m)
            return
        if kind in SIGNS or kind == "pond":
            side = mark.side or 1
            x = self.x(t, side, max(3.2, min(9.0, mark.setback)), width)
            PAINTERS["sign"](Brush(self.pb, x, base, m, level, self.sun_left), 1 if kind == "town_sign" else 3, side)
            self._mark_caption(mark, ahead, t, base, width, m)
            return
        if mark in self.fronted:  # drawn inside storefront row; only emit its name caption
            self._mark_caption(mark, ahead, t, base, width, m)
            return
        painter, special, scale, side, height, x = self._mark_layout(mark, t, base, width, m)
        if x < -painter.half * m * scale or x > self.w + painter.half * m * scale:
            return
        brush = Brush(self.pb, x, base, m * scale, level, self.sun_left)
        brush.walls, brush.roof, brush.size = colour(mark.walls), colour(mark.roof), mark.size
        brush.floors, brush.spin = mark.floors, self.elapsed
        painter(brush, hash2(mark.distance, mark.setback), side)
        self._mark_caption(mark, ahead, t, base, width, m)

    def _interstate(self, mark, ahead, t, base, width, level):
        """Interstate crossing: animated vehicles, plus overhead deck & piers when bridging the road."""
        pb = self.pb
        # Draw overhead traffic before the deck/rail so the concrete parapet occludes lower wheels.
        for lane, way in ((-7.0, 1), (7.0, -1)):
            lt, ly = (t, base - 7.2 * self.unit * t - (0 if lane < 0 else 1)) if mark.kind == "overhead" \
                else self.view.project(max(0.5, ahead + lane))
            lm = self.unit * lt
            for n in range(3):
                seed = hash2(mark.distance, n + (lane > 0) * 5)
                run = (self.elapsed * 29.0 * way + seed * 7.3) % 360.0 - 180.0
                x = self.x(lt, 1 if run > 0 else -1, abs(run), width)
                if not -20 < x < self.w + 20:
                    continue
                b = Brush(pb, x, round(ly), lm, haze_level(lt), self.sun_left)
                if seed % 3 == 0:  # semi-truck
                    b.boxes(((*((-6.5, 0.5, 4.5) if way > 0 else (-4.5, 0.5, 6.5)), 4.0, (226, 228, 230)),
                             (*((4.5, 0.5, 7.0) if way > 0 else (-7.0, 0.5, -4.5)), 3.4, CAR_TONES[seed % 4]),
                             (-7.0, 0.0, 7.0, 0.6, (40, 42, 46))))
                else:
                    b.boxes(((-2.2, 0.3, 2.2, 1.4, CAR_TONES[seed % 4]), (-1.4, 1.4, 1.4, 1.9, (70, 90, 110))))
        if mark.kind == "overhead":
            deck, under, rail = tint((196, 192, 182), level), tint((120, 118, 112), level), tint((168, 166, 158), level)
            low, high = base - int(5.2 * self.unit * t), base - int(7.2 * self.unit * t)
            for y in range(max(0, high - max(1, int(1.1 * self.unit * t))), min(pb.clip_bottom, low)):
                tone = rail if y < high else under if y > low - max(1, int(0.5 * self.unit * t)) else deck
                pb.px[y][:] = [tone] * self.w
            for side in (-1, 1):
                x = int(self.x(t, side, 1.5, width))
                thick = max(1, int(1.2 * self.unit * t))
                for y in range(max(0, low), min(pb.clip_bottom, base + 1)):
                    for dx in range(thick):
                        pb.set_px(x + dx * side, y, under)
        self._mark_caption(mark, ahead, t, base, width, self.unit * t)

    def _skyline(self, mark, ahead, depth):
        """Tall things far across the fields: sized by distance, placed by bearing."""
        pb, w = self.pb, self.w
        _, y = self.view.project(min(depth, self.view.far))
        size = self.unit * 14.0 / (30.0 + depth)
        x = self.middle(0.0) + mark.side * w * 0.42 * mark.setback / (ahead + 30.0)
        level = min(8, 3 + int(depth / 320))
        if mark.kind == "pylon":  # connect consecutive transmission towers with sagging conductors
            arm = (x, y - 21.0 * size, ahead)
            last = self.wires.get(mark.side)
            self.wires[mark.side] = arm
            if last and abs(last[2] - ahead) < 520 and (0 <= x < w or 0 <= last[0] < w):
                run = max(1, int(abs(last[0] - x)))
                sag = min(3.0, run * 0.06)
                wire = tint((104, 110, 120), level)
                for n in range(run + 1):
                    f = n / run
                    pb.blend_px(int(x + (last[0] - x) * f),
                                int(arm[1] + (last[1] - arm[1]) * f + sag * 4 * f * (1 - f)), wire, 0.55)
        if not -20 < x < w + 20:
            return
        painter = PAINTERS.get(mark.kind) or PAINTERS["cell_tower"]
        brush = Brush(pb, x, round(y), size, level, self.sun_left)
        brush.walls, brush.roof, brush.size = colour(mark.walls), colour(mark.roof), mark.size
        brush.floors, brush.spin = mark.floors, self.elapsed + mark.distance
        painter(brush, hash2(mark.distance, mark.setback), mark.side)

    def collect_labels(self):
        """Return candidate landmark, street-name and town-board captions without painting pixels."""
        self.labels.clear()
        for ahead, mark in self.scene.landmarks_ahead(self.d, self.view.far):
            if not 6.0 < ahead < self.view.far or not mark.label:
                continue
            if mark.kind in TALL and mark.setback > 160:
                continue  # drawn on the distant skyline without a roadside caption
            t, y = self.view.project(ahead)
            self._mark_caption(mark, ahead, t, round(y), _road_width(self.section(ahead)), self.unit * t)
        return sorted(self.labels)

    def _label(self, x, y, text, ahead, ink, plate, within, rank=1):
        if text and 6 < ahead < within and 0 <= x < self.w:
            self.labels.append((rank, ahead, int(x), int(y), text, ink, plate))


FRONTS = {"hall", "store", "restaurant", "apartment", "warehouse"}
CLASSIC = tuple(PAINT[name] for name in ("cream", "limestone", "stone", "white", "beige", "tan", "concrete"))
STANDOUT = {"church", "courthouse", "theatre", "gas_station", "depot", "stadium", "tower", "fountain", "firehouse",
            "caboose", "gazebo"}
LABELLED = {"church", "school", "water_tower", "grain_elevator", "cemetery", "theatre", "courthouse", "stadium",
            "bridge", "depot", "hall", "restaurant", "gas_station", "store", "tower", "fountain", "caboose", "gazebo",
            "shelter", "parking", "obelisk"}
KEYWORDS = (("bell tower", "bell"), ("courthouse", "courthouse"), ("triple xxx", "diner"), ("theatre", "theatre"),
            ("theater", "theatre"), ("water tower", "water_tower"), ("elevator", "grain_elevator"),
            ("smokestack", "chimney"), ("engineering fountain", "eng_fountain"), ("fountain", "fountain"),
            ("depot", "depot"), ("memorial union", "union"), ("hovde", "portico"), ("chapel", "church"),
            ("stadium", "stadium"), ("arena", "stadium"))


def _special(mark):
    """Return a bespoke painter name when a landmark's label identifies a signature building."""
    name = mark.label.lower()
    if not name:
        return ""
    for word, painter in KEYWORDS:
        if word in name and painter in PAINTERS and painter != mark.kind:
            return painter
    return ""
