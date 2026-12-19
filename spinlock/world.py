"""The pixel-art countryside beside a mapped course.

Everything here is drawn into the half-block framebuffer from the scenery tables:
textured ground, continuous walls (woods, standing corn, storefronts, fences, parapets),
buildings coloured as scouted, pole lines, signs and the skyline.

Distances are in metres. `t` is the perspective factor of a point ahead of the rider:
1 at the camera and 0 at the horizon. One metre is `unit * t` pixels.
"""
from bisect import bisect_left
from functools import lru_cache
import math

from .sprites import CAR_PAINT, CAR_TONES, DARK, PAINT, PAINTERS, Brush, colour, draw_tree, hash2, lighten, shade, tint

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
SHOULDER = ((100, 100, 104), (106, 106, 110))
CROSS_ROAD = (112, 110, 104)
# The ground of a plan, by surface (see Plan in scenery.py): how its two tones alternate ("z" in bands
# along the ride, "x" in stripes across it, "check" both ways, "speck" scattered, "flat") and over how
# many metres.
PLAN_GROUND = (
    ("z", 3.0, (204, 198, 186), (196, 190, 178)),      # c concrete walk
    ("z", 4.0, (92, 94, 100), (98, 100, 106)),         # a asphalt
    ("x", 4.0, (92, 168, 78), (82, 158, 70)),          # g lawn, mown in stripes
    ("check", 1.5, (192, 180, 162), (182, 170, 152)),  # p tan pavers
    ("check", 1.2, (176, 126, 112), (164, 116, 102)),  # k brick pavers
    ("z", 3.0, (180, 178, 170), (172, 170, 162)),      # b concrete bike path
    ("z", 4.0, (104, 110, 118), (98, 104, 112)),       # d asphalt bike lane
    ("speck", 0.8, (86, 62, 44), (70, 50, 36)),        # m mulch
    ("speck", 0.35, (62, 118, 52), (232, 104, 152)),   # f flower bed
    ("z", 3.0, (58, 112, 148), (74, 128, 162)),        # w water
    ("flat", 1.0, (88, 62, 54), (88, 62, 54)),         # x under a building
    ("speck", 0.9, (44, 96, 52), (62, 118, 60)),       # h shrubs
    ("flat", 1.0, (228, 188, 60), (228, 188, 60)),     # y yellow line
    ("flat", 1.0, (170, 164, 152), (170, 164, 152)),   # j joint in the paving
    ("z", 2.0, (226, 222, 212), (216, 214, 208)),      # e fountain floor
)
PLAN_LAWN, PLAN_FLOWERS, PLAN_SHRUBS, PLAN_MULCH = 2, 8, 11, 7
PLAN_LANE = 1.2  # metres of a plan's path that count as half a road: riders keep within it of the riding line


def _road_width(section):
    return ROADS[section.road][0]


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


HALL_PITCH = 0.3    # metres per texture cell along a plan's wall
HALL_BAY = 12       # cells to a window bay
HALL_CELLS = HALL_BAY * 4
HALL_BASE, HALL_STOREY = 1.2, 3.8
HALL_WALLS = {"brick": (158, 84, 64), "limestone": (206, 198, 178)}
HALL_TRIM = (214, 206, 186)
# Metres the roof shows above the eaves, and its colour.
HALL_ROOFS = {"tile": (2.6, (182, 96, 64)), "slate": (2.6, (92, 98, 108)), "flat": (0.7, HALL_TRIM)}
HEDGE_HEIGHT = 0.9
HEDGE_TONES = ((34, 82, 44), (48, 106, 54), (78, 138, 68))  # shade, leaf, sunlit top


def hall_height(wall, storeys, roof):
    """Metres from the ground to the top of a plan's wall."""
    if wall == "hedge":
        return HEDGE_HEIGHT
    return HALL_BASE + storeys * HALL_STOREY + HALL_ROOFS[roof][0]


def _hedge_column(n, v, level, dim):
    """A clipped hedge: a sunlit top over leaves flecked with shade, darker at the foot."""
    dark, leaf, top = (shade(tone, 0.10 * dim) for tone in HEDGE_TONES) if dim else HEDGE_TONES
    column = []
    for i in range(n):
        y = int((n - i - 0.5) / n * HEDGE_HEIGHT / 0.15)  # sixths of its height above the ground
        k = hash2(v * 3 + 1, y)
        tone = top if i == 0 or (y >= 4 and k % 3 == 0) else dark if y == 0 or k % 4 == 0 else leaf
        column.append(tint(tone, level))
    return column


def _hall_column(n, v, level, wall, storeys, roof, dim):
    """A campus hall: a stone base, a window to every bay and storey, a door every fourth bay, then the roof."""
    if wall == "hedge":
        return _hedge_column(n, v, level, dim)
    body = HALL_WALLS.get(wall) or colour(wall) or HALL_WALLS["brick"]
    rise, tile = HALL_ROOFS[roof]
    trim, glass, glass_hi, warm = HALL_TRIM, (62, 84, 104), (104, 132, 154), (150, 130, 94)
    if dim:
        body, tile, trim = shade(body, 0.13 * dim), shade(tile, 0.10 * dim), shade(trim, 0.09 * dim)
        glass, glass_hi = shade(glass, 0.10 * dim), shade(glass_hi, 0.16 * dim)
    course, eaves, ridge = shade(body, 0.10), shade(tile, 0.34), lighten(tile, 0.20)
    tall = HALL_BASE + storeys * HALL_STOREY + rise
    bay, slot = divmod(v, HALL_BAY)
    glazed, door = 3 <= slot <= 8, bay % 4 == 1 and 4 <= slot <= 7
    column = []
    for i in range(n):
        y = (n - i - 0.5) / n * tall  # metres above the ground
        if y >= tall - rise:
            if roof == "flat":
                tone = trim
            else:
                up = (y - (tall - rise)) / rise
                tone = ridge if up > 0.82 else eaves if up < 0.14 else shade(tile, 0.08) if slot % 3 == 0 else tile
        elif door and y < 2.7:
            tone = DARK if y < 2.4 and 5 <= slot <= 6 else trim
        elif y < HALL_BASE:
            tone = shade(trim, 0.10)
        else:
            rel = (y - HALL_BASE) / HALL_STOREY
            storey = int(rel)
            part = rel - storey  # 0 at the floor, 1 at the ceiling
            if glazed and 0.26 <= part < 0.80:
                if part < 0.31 or part >= 0.74:
                    tone = trim
                elif hash2(bay * 7 + 3, storey) % 8 == 0:
                    tone = warm
                else:
                    tone = glass_hi if slot == 4 and part > 0.52 else glass
            else:
                tone = course if n >= 24 and i % 3 == 2 else body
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
}


@lru_cache(maxsize=4096)
def _column(kind, n, cell, level, front=None):
    """Build and cache a single wall texture column as (first_opaque_row, tuple_of_rgb_or_None)."""
    if kind == "hall":
        column = _hall_column(n, cell, level, *front)
    elif front:
        column = _facade_column(n, cell, level, False, front[0], front[1])
    else:
        column = WALLS[kind][0](n, cell, level)
    first = next((i for i, tone in enumerate(column) if tone is not None), len(column))
    return first, tuple(column)


TOWN = ((152, 142, 134), (168, 152, 136), (136, 140, 148), (178, 168, 152), (142, 118, 108))
CAMPUS_BRICK = ((156, 82, 64), (144, 74, 58), (168, 92, 72), (150, 86, 68))
CAMPUS_ROOFS = ((176, 88, 60), (152, 76, 56), (92, 96, 104), (164, 84, 58))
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
    if kind == "campus":
        k = hash2(int(u // 6), 17)
        if k % 5 < 3:
            return 0.045 + 0.02 * roll, 0.115 + 0.06 * scallop
        return 0.045 + 0.02 * roll, 0.085 + 0.03 * (k % 3)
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
                 "fronts", "fronted", "spans", "plan", "offset")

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
        # Inside a ground plan everything is drawn from the plan, in metres right of its centre line;
        # the rider keeps *offset* metres right of that line.
        self.plan = self.scene.plan
        self.offset = self.plan.offset(distance % self.scene.length) if self.planned(distance) else 0.0
        self.marks = [(ahead, mark) for ahead, mark in self.scene.landmarks_ahead(distance, view.far, behind=12)
                      if not self.planned(mark.distance)]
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

    def planned(self, distance):
        """Whether a ground plan covers this point of the lap."""
        plan = self.plan
        return plan is not None and plan.start <= distance % self.scene.length < plan.end

    def lane(self, ahead, t, lane):
        """Screen x of a rider *lane* half-roads to the right of the line everyone rides."""
        if self.planned(self.d + ahead):
            along = self.plan.offset((self.d + ahead) % self.scene.length) - self.offset
            return self.middle(t) + self.spread * t * (along + lane * PLAN_LANE)
        return self.middle(t) + lane * self.half(t)

    # --- sky line ---------------------------------------------------------------------

    def backdrop(self, hy, pan):
        """Far distance: a pale plain or ridge, then a nearer tree line or roofline."""
        px, w = self.pb.px, self.w
        ahead = self.section(min(240.0, self.view.far - 1))

        def far_kind(side):
            if side.cover == "woods":
                return "woods"
            if side.cover == "campus":
                return "campus"
            built = side.cover == "shops" or side.beyond == "town"
            if built and self.scene.city:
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
            if kind == "campus":
                k = hash2(int(u // 6), 17)
                if k % 5 < 3 or near < 3:
                    body, crest = (58, 106, 66), (88, 136, 86)
                else:
                    body = CAMPUS_BRICK[k % len(CAMPUS_BRICK)]
                    crest = CAMPUS_ROOFS[(k // 5) % len(CAMPUS_ROOFS)]
            elif kind == "town":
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
                marks += [(ahead - 4.0, ahead + 4.0, arm, 0.0, 400.0, CROSS_ROAD) for arm in arms]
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
            level = haze_level(t)
            m = spread * t
            mid = self.middle(t)
            row = pb.px[py]
            if self.planned(z):
                self._plan_row(row, t, ahead, beyond, level, mid, m)
                continue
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

    def _plan_row(self, row, t, ahead, beyond, level, mid, m):
        """One screen row of a ground plan: runs of surface, measured from the plan's centre line."""
        plan, w = self.plan, self.w
        station = (self.d + ahead) % self.scene.length
        span = beyond - ahead  # metres of ride this row of pixels covers: the further, the coarser the copy
        depth = 0 if span < 1.0 else 1 if span < 4.0 else 2 if span < 16.0 else 3
        ends, codes = plan.edges(depth, station)
        origin = mid - m * self.offset
        at = min(w, max(0, int(origin - m * plan.levels[depth][2])))
        if at > 0:
            self._plan_fill(row, 0, at, PLAN_LAWN, station, origin, m, level, t)
        before = -1
        kerb = tint(shade(PLAN_GROUND[PLAN_LAWN][2], 0.28), level) if t > 0.1 else None
        for index in range(len(codes)):
            code = codes[index]
            end = min(w, max(0, int(origin + m * ends[index])))
            if end > at:
                self._plan_fill(row, at, end, code, station, origin, m, level, t)
                # A dark edge where lawn meets paving.
                if kerb and at > 0 and before >= 0 and (code == PLAN_LAWN) != (before == PLAN_LAWN) \
                        and code not in (PLAN_FLOWERS, PLAN_SHRUBS, PLAN_MULCH) \
                        and before not in (PLAN_FLOWERS, PLAN_SHRUBS, PLAN_MULCH):
                    row[at if code == PLAN_LAWN else at - 1] = kerb
                at = end
            before = code
        if at < w:
            self._plan_fill(row, at, w, PLAN_LAWN, station, origin, m, level, t)

    def _plan_fill(self, row, a, b, code, station, origin, m, level, t):
        pattern, size, tone_a, tone_b = PLAN_GROUND[code]
        band = int(station / size) & 1
        if pattern == "flat":
            row[a:b] = [tint(tone_a, level)] * (b - a)
        elif pattern == "z":
            row[a:b] = [tint(tone_a if band else tone_b, level)] * (b - a)
        elif pattern == "speck":
            row[a:b] = [tint(tone_a, level)] * (b - a)
            if t >= 0.09:
                inv = 1.0 / max(1.0, m * size)
                fleck = tint(tone_b, level)
                gold = tint((244, 214, 92), level) if code == PLAN_FLOWERS else fleck
                cell = int(station / size) * 97
                for x in range(a, b):
                    k = hash2(cell + math.floor((x - origin) * inv), 41 + code)
                    if k % 3 == 0:
                        row[x] = gold if k % 5 == 1 else fleck
        elif m * size < 2.0:
            row[a:b] = [tint(shade(tone_a, 0.5, tone_b) if pattern == "x" else tone_a if band else tone_b, level)] \
                * (b - a)
        else:
            first, second = tint(tone_a, level), tint(tone_b, level)
            inv = 1.0 / (m * size)
            if pattern == "x":
                band = 0
            row[a:b] = [first if (math.floor((x - origin) * inv) + band) & 1 else second for x in range(a, b)]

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
                        for lo, hi in gaps[side]:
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
        # End-cap walls where woods, corn, or a storefront row begin.
        for (_, _, before), (start, _, section) in zip(self.sections, self.sections[1:]):
            if not 0.5 < start < far:
                continue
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
        if self.plan:
            yield from self._plan_sprites(far)
        for ahead, mark in self.scene.landmarks_ahead(self.d, 2600):
            if ahead <= 1.0 or self.planned(mark.distance):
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
                    if not -4.0 < ahead <= far or at >= length or self.planned(at):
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
                    elif cover in ("lawn", "yards", "campus", "golf", "cemetery") and seed % (5 if cover == "campus" else 9) == 0:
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
            pole_gap = 46.0
            for i in range(max(0, math.floor(start / pole_gap)), math.floor((start + far) / pole_gap) + 1):
                at = i * pole_gap
                ahead = at - start
                if not 1.0 < ahead <= far or at >= length or self.planned(at):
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

    def _plan_sprites(self, far):
        """The walls and standing things of a ground plan, by metres ahead of the rider."""
        plan = self.plan
        start = self.d % self.scene.length
        lo, hi = start + SLABS[0], start + far
        if hi <= plan.start or lo >= plan.end:
            return
        off = self.offset
        seen = []
        walls = plan.walls
        for index in range(bisect_left(plan.wall_ends, lo), len(walls)):
            s0, d0, s1, d1, u0, u1, style = walls[index]
            if min(s0, s1) >= hi:
                if max(s0, s1) - plan.reach >= hi:
                    break
                continue
            a0, a1 = s0 - start, s1 - start
            if (a1 - a0) * (off - d0) + (d1 - d0) * (NEAR + a0) <= 0.0:
                continue  # its outside faces away from the rider
            # A wall that faces the rider is in half light; one alongside is lit or shaded by the sun.
            dim = 1 if abs(d1 - d0) > abs(a1 - a0) else 0 if ((d0 + d1) / 2 > off) == self.sun_left else 2
            piece = (a0, d0, u0, a1, d1, u1) if a0 <= a1 else (a1, d1, u1, a0, d0, u0)
            seen.append((abs((d0 + d1) / 2 - off), *piece, style, dim))
        # Painted from the far end of the sight line to the near: among equals, the outermost first.
        seen.sort(key=lambda piece: piece[0], reverse=True)
        for _, an, dn, un, af, df, uf, style, dim in seen:
            depth = af - an
            if depth < 0.05:
                if SLABS[0] < an < far:
                    yield af, ("pwall", an, dn, un, af, df, uf, style, dim)
                continue
            for near, beyond in zip(SLABS, SLABS[1:]):
                a, b = max(an, near), min(af, beyond, far)
                if b - a < 0.02:
                    continue
                fa, fb = (a - an) / depth, (b - an) / depth
                yield b, ("pwall", a, dn + (df - dn) * fa, un + (uf - un) * fa,
                          b, dn + (df - dn) * fb, un + (uf - un) * fb, style, dim)
        things = plan.things
        for index in range(bisect_left(plan.thing_stations, start - 4.0), len(things)):
            s, d, kind, style, variant, size, caption = things[index]
            ahead = s - start
            if ahead > far:
                break
            if kind == "t":
                if style != "bush" or ahead < 150.0:
                    yield ahead, ("ptree", d, variant, style, size)
            else:
                yield ahead, ("pthing", d, style, variant, size, caption)
        for s, d, height, label in plan.names:
            if 6.0 < s - start < 90.0:
                yield s - start, ("pname", d, height, label)

    def draw(self, ahead, payload):
        """Draw one sprite; *ahead* is the depth it was sorted by."""
        kind = payload[0]
        if kind == "slab":
            return self._slab(*payload[1:])
        if kind == "face":
            return self._face(*payload[1:])
        if kind == "pwall":
            return self._plan_wall(*payload[1:])
        if kind == "skyline":
            return self._skyline(payload[1], payload[2], ahead)
        t, y = self.view.project(ahead)
        base = round(y)
        level = haze_level(t)
        m = self.unit * t
        if kind in ("ptree", "pthing", "pname"):
            return self._plan_thing(payload, ahead, t, base, level, m)
        width = _road_width(self.section(ahead))
        if kind == "mark":
            return self._mark(payload[1], ahead, t, base, width, level, m)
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
        for x in range(max(0, first_x), min(self.w, last_x)):
            f = 0.5 if abs(span) < 0.01 else min(1.0, max(0.0, (x + 0.5 - x0) / span))
            t = t0 + f * (t1 - t0)
            base = int(y0 + f * (y1 - y0))
            cell = int((self.d + NEAR / t - NEAR) / cell_size)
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

    def _plan_x(self, t, right):
        """Screen x of a point *right* metres to the right of a plan's centre line."""
        return self.middle(min(t, 1.0)) + self.spread * t * (right - self.offset)

    def _plan_wall(self, an, dn, un, af, df, uf, style, dim):
        """A flat piece of wall from its near end to its far end: metres ahead, right and along the wall."""
        wall, roof, storeys = self.plan.styles[style]
        tall = hall_height(wall, storeys, roof)
        front = (wall, storeys, roof, dim)
        pb, px = self.pb, self.pb.px
        t0, y0 = self.view.project(af)
        t1, y1 = self.view.project(an)
        x0, x1 = self._plan_x(t0, df), self._plan_x(t1, dn)
        span, depth = x1 - x0, af - an
        first_x, last_x = sorted((int(round(x0)), int(round(x1))))
        if last_x == first_x:
            last_x = first_x + 1
        clip = pb.clip_bottom
        for x in range(max(0, first_x), min(self.w, last_x)):
            f = 0.5 if abs(span) < 0.01 else min(1.0, max(0.0, (x + 0.5 - x0) / span))
            t = t0 + f * (t1 - t0)
            base = int(y0 + f * (y1 - y0))
            # How far along the piece this column looks: by its depth, or straight across a wall seen square on.
            g = min(1.0, max(0.0, (af - (NEAR / t - NEAR)) / depth)) if depth > 0.05 else f
            n = max(1, int(tall * self.unit * t + 0.5))
            if n <= 400:
                cell = int((uf + (un - uf) * g) / HALL_PITCH) % HALL_CELLS
                self._blit_col(px, x, base, clip, *_column("hall", n, cell, haze_level(t), front))

    def _plan_thing(self, payload, ahead, t, base, level, m):
        """A tree, a piece of furniture, a monument or a building's name standing on a plan."""
        kind, right = payload[0], payload[1]
        x = self._plan_x(t, right)
        if kind == "pname":
            self._label(x, base - payload[2] * m - 2, payload[3], ahead, (244, 244, 240), (30, 34, 46), 90, 2)
            return
        if x < -40 * m - 4 or x > self.w + 40 * m + 4:
            return
        if kind == "ptree":
            draw_tree(self.pb, x, base, m * payload[4] / 100, payload[3], payload[2], level, self.sun_left)
            return
        style, variant, size, caption = payload[2:]
        if style == "gateway":
            self._gateway(t, base, right, variant / 10, level, m)
            tall = 7.0 * m
        else:
            painter = PAINTERS[style]
            brush = Brush(self.pb, x, base, m * size / 100, level, self.sun_left)
            brush.spin = self.elapsed
            painter(brush, variant, 1 if right > self.offset else -1)
            tall = painter.height * m * size / 100
        if caption:
            self._label(x, base - tall - 2, caption, ahead, (244, 244, 240), (30, 34, 46), 150, 0)

    def _gateway(self, t, base, right, half, level, m):
        """Purdue Gateway to the Future Arch: twin stepped limestone piers with lanterns and curved steel arch."""
        lx = self._plan_x(t, right - half)
        rx = self._plan_x(t, right + half)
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
        plan = self.plan
        start = self.d % self.scene.length
        if plan and start + self.view.far > plan.start and start < plan.end:
            for s, right, kind, style, _, size, caption in plan.things:
                if caption and 6.0 < s - start < 150.0:
                    t, y = self.view.project(s - start)
                    tall = (7.0 if style == "gateway" else PAINTERS[style].height * size / 100) * self.unit * t
                    self._label(self._plan_x(t, right), round(y) - tall - 2, caption, s - start,
                                (244, 244, 240), (30, 34, 46), 150, 0)
            for s, right, height, label in plan.names:
                if 6.0 < s - start < 90.0:
                    t, y = self.view.project(s - start)
                    self._label(self._plan_x(t, right), round(y) - height * self.unit * t - 2, label, s - start,
                                (244, 244, 240), (30, 34, 46), 90, 2)
        for ahead, mark in self.scene.landmarks_ahead(self.d, self.view.far):
            if not 6.0 < ahead < self.view.far or not mark.label or self.planned(mark.distance):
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
