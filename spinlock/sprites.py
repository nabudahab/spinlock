"""Pixel-art buildings, trees and roadside furniture, drawn in metres.

A painter receives a Brush already placed and scaled for one spot beside the road, so
every sprite is described once in real dimensions and shrinks correctly with distance.
"""
from functools import lru_cache
from collections import OrderedDict
import math

CAR_TONES = ((176, 44, 44), (220, 222, 226), (52, 76, 128), (40, 42, 48))
CAR_PAINT = ((176, 36, 40), (232, 232, 228), (38, 44, 58), (64, 104, 164),
             (150, 154, 160), (30, 30, 34), (196, 168, 92), (58, 110, 74))
HAZE = (178, 208, 228)
PAINTERS = {}

PAINT = {
    "white": (234, 232, 224), "cream": (228, 214, 176), "yellow": (224, 198, 112), "tan": (198, 174, 136),
    "beige": (206, 188, 154), "brown": (124, 90, 66), "brick": (150, 78, 60), "red": (164, 54, 44),
    "blue": (96, 134, 172), "green": (70, 112, 76), "grey": (166, 168, 170), "gray": (166, 168, 170),
    "silver": (194, 198, 202), "charcoal": (72, 72, 78), "black": (46, 46, 50), "weathered": (130, 120, 106),
    "rusty": (150, 98, 66), "rust": (150, 98, 66), "stone": (198, 192, 176), "limestone": (204, 198, 180),
    "orange": (214, 120, 50), "concrete": (184, 180, 168), "slate": (78, 84, 92), "pink": (214, 160, 160),
    "copper": (104, 150, 132), "metal": (190, 194, 198), "glass": (120, 156, 176),
    "terracotta": (182, 96, 64), "maroon": (116, 44, 50), "olive": (112, 118, 70), "gold": (214, 176, 80),
    "navy": (44, 58, 96), "teal": (60, 124, 126), "purple": (110, 80, 130), "dark": (72, 72, 78),
    "light": (214, 212, 204), "pale": (218, 216, 208), "wood": (150, 112, 78),
    "steel": (176, 182, 188), "aluminium": (196, 200, 204),
}
PHRASES = (
    ("red brick", "brick"), ("dark grey", "charcoal"), ("dark gray", "charcoal"),
    ("dark brown", (92, 66, 48)), ("dark green", (44, 84, 56)), ("dark red", (128, 44, 40)),
    ("light grey", (200, 202, 204)), ("light gray", (200, 202, 204)), ("light blue", (156, 190, 216)),
    ("light brown", (170, 134, 98)), ("off white", "white"), ("buff", "tan"),
    ("red tile", "terracotta"), ("blue grey", "slate"), ("blue gray", "slate"), ("dark slate", "slate"),
)
GLASS = (62, 84, 104)
DARK = (56, 50, 48)


def hash2(a, b=0):
    """Fast deterministic 16-bit spatial hash used for procedural vegetation and jitter."""
    n = (int(a) * 73856093) ^ (int(b) * 19349663)
    return (n ^ (n >> 13)) & 0xFFFF


@lru_cache(maxsize=512)
def tint(rgb, level):
    """Fade a colour towards the horizon haze; *level* runs from 0 (near) to 8 (far)."""
    if level <= 0:
        return rgb
    f = min(8, level) * 0.056
    return (int(rgb[0] + (HAZE[0] - rgb[0]) * f),
            int(rgb[1] + (HAZE[1] - rgb[1]) * f),
            int(rgb[2] + (HAZE[2] - rgb[2]) * f))


def shade(rgb, amount, towards=(18, 34, 28)):
    return (int(rgb[0] + (towards[0] - rgb[0]) * amount),
            int(rgb[1] + (towards[1] - rgb[1]) * amount),
            int(rgb[2] + (towards[2] - rgb[2]) * amount))


def lighten(rgb, amount):
    return shade(rgb, amount, (250, 248, 240))


def colour(text):
    """Turn a scout's colour words ('tan metal', 'grey shingle') into RGB, or None if unknown."""
    text = (text or "").lower().replace("-", " ") if isinstance(text, str) else ""
    for phrase, value in PHRASES:
        if phrase in text:
            return PAINT[value] if isinstance(value, str) else value
    for word in text.split():
        if word in PAINT:
            return PAINT[word]
    return None


class Brush:
    """Draws in metres around a ground point; x grows to the right and y upwards."""
    __slots__ = ("pb", "x", "base", "m", "level", "walls", "roof", "size", "floors", "spin", "sun_left")

    def __init__(self, pb, x, base, m, level, sun_left=True):
        self.pb, self.x, self.base, self.m, self.level = pb, x, base, m, level
        self.walls = self.roof = None
        self.size = ""
        self.floors = 0
        self.spin = 0.0
        self.sun_left = sun_left

    def box(self, x0, y0, x1, y1, rgb):
        pb = self.pb
        left, right = int(round(self.x + x0 * self.m)), int(round(self.x + x1 * self.m))
        if right <= left:
            right = left + 1
        bottom = int(round(self.base - y0 * self.m))
        top = min(bottom, int(round(self.base - y1 * self.m)) + 1)
        left, right = max(0, left), min(pb.w, right)
        if right <= left:
            return
        fill = [tint(rgb, self.level)] * (right - left)
        px = pb.px
        for y in range(max(0, top), min(pb.clip_bottom, bottom + 1)):
            px[y][left:right] = fill

    def roof_shape(self, x0, x1, y0, y1, rgb, inset=None, inset_r=None):
        """A trapezoidal roof/taper from eaves *y0* to ridge *y1*; gable if *inset* is None."""
        pb = self.pb
        left, right = self.x + x0 * self.m, self.x + x1 * self.m
        bottom = int(round(self.base - y0 * self.m))
        top = min(bottom, int(round(self.base - y1 * self.m)) + 1)
        shrink_l = (right - left) / 2 if inset is None else inset * self.m
        shrink_r = shrink_l if inset_r is None else inset_r * self.m
        rows = max(1, bottom - top)
        tone = tint(rgb, self.level)
        px = pb.px
        for y in range(max(0, top), min(pb.clip_bottom, bottom + 1)):
            f = (bottom - y) / rows
            a = int(round(left + shrink_l * f))
            b = min(pb.w, max(int(round(right - shrink_r * f)), a + 1))
            a = max(0, a)
            if b > a:
                px[y][a:b] = [tone] * (b - a)

    def disc(self, cx, cy, rx, ry, rgb, alpha=1.0):
        px, py = self.x + cx * self.m, self.base - cy * self.m
        if rx * self.m < 0.7 and ry * self.m < 0.7:
            self.pb.set_px(int(round(px)), int(round(py)), tint(rgb, self.level))
        else:
            self.pb.fill_ellipse(px, py, max(0.6, rx * self.m), max(0.6, ry * self.m), tint(rgb, self.level), alpha)

    def line(self, x0, y0, x1, y1, rgb):
        ax, ay = self.x + x0 * self.m, self.base - y0 * self.m
        bx, by = self.x + x1 * self.m, self.base - y1 * self.m
        steps = int(max(abs(bx - ax), abs(by - ay), 1))
        tone = tint(rgb, self.level)
        set_px = self.pb.set_px
        for n in range(steps + 1):
            f = n / steps
            set_px(int(round(ax + (bx - ax) * f)), int(round(ay + (by - ay) * f)), tone)

    def windows(self, x0, x1, y0, y1, pitch, rgb=GLASS):
        """A row of windows between x0 and x1, one every *pitch* metres."""
        count = max(1, int((x1 - x0) / pitch))
        gap = (x1 - x0) / count
        for n in range(count):
            self.box(x0 + gap * (n + 0.25), y0, x0 + gap * (n + 0.75), y1, rgb)

    def boxes(self, items, mirror=0):
        """Draw a sequence of (x0, y0, x1, y1, rgb) rectangles; flip horizontally when mirror < 0."""
        if mirror < 0:
            for x0, y0, x1, y1, rgb in items:
                self.box(-x1, y0, -x0, y1, rgb)
        else:
            for x0, y0, x1, y1, rgb in items:
                self.box(x0, y0, x1, y1, rgb)


def painter(name, depth=0.0, height=4.0, half=1.0):
    """Register a sprite; *half* is its half-width and *depth* its extra setback, in metres."""
    def register(function):
        function.depth, function.height, function.half = depth, height, half
        PAINTERS[name] = function
        return function
    return register


def _resolve(spec, w, r):
    """Resolve a colour token: RGB tuple, 'w'/'r'/'G'/'D', PAINT key, or shade/lighten spec."""
    if not isinstance(spec, tuple):
        return w if spec == "w" else r if spec == "r" else GLASS if spec == "G" else DARK if spec == "D" else PAINT[spec]
    if isinstance(spec[0], int):
        return spec
    base = _resolve(spec[0], w, r)
    if spec[1] < 0:
        return lighten(base, -spec[1])
    return shade(base, spec[1], spec[2]) if len(spec) == 3 else shade(base, spec[1])


def _static(name, depth, height, half, ops, wall=None, roof=None, mirror=False):
    """Register a data-driven sprite from compact (op, ...) tuples to save code & bytecode size."""
    w_def = PAINT[wall] if isinstance(wall, str) else wall
    r_def = PAINT[roof] if isinstance(roof, str) else roof

    def draw(b, seed, side):
        w = b.walls or w_def
        r = b.roof or r_def
        flip = mirror and side < 0
        for item in ops:
            op = item[0]
            if op == "B":
                x0, y0, x1, y1, col = item[1:]
                rgb = _resolve(col, w, r)
                b.box(-x1, y0, -x0, y1, rgb) if flip else b.box(x0, y0, x1, y1, rgb)
            elif op == "R":
                x0, x1, y0, y1, col = item[1:6]
                b.roof_shape(x0, x1, y0, y1, _resolve(col, w, r), *item[6:])
            elif op == "D":
                cx, cy, rx, ry, col = item[1:]
                b.disc(-cx if flip else cx, cy, rx, ry, _resolve(col, w, r))
            elif op == "L":
                x0, y0, x1, y1, col = item[1:]
                b.line(x0, y0, x1, y1, _resolve(col, w, r))
            elif op == "W":
                x0, x1, y0, y1, pitch = item[1:6]
                b.windows(x0, x1, y0, y1, pitch, _resolve(item[6], w, r) if len(item) > 6 else GLASS)

    draw.depth, draw.height, draw.half = depth, height, half
    PAINTERS[name] = draw


# --- trees ----------------------------------------------------------------------------

LEAVES = (
    ((28, 84, 44), (48, 122, 54), (104, 172, 76)),
    ((34, 90, 40), (62, 132, 50), (128, 184, 74)),
    ((24, 78, 52), (42, 112, 66), (90, 160, 94)),
)
NEEDLES = ((18, 62, 44), (32, 96, 58), (66, 140, 80))
BARK, BARK_SHADE = (104, 78, 54), (66, 48, 36)
# Crown discs: (dx, dy, radius) in crown half-sizes, then tone index (0 dark, 1 mid, 2 lit).
BLOBS = (
    (0.0, 0.05, 0.80, 0), (-0.54, 0.22, 0.48, 0), (0.54, 0.18, 0.50, 0), (-0.26, -0.48, 0.50, 0),
    (0.28, -0.50, 0.48, 0), (0.0, 0.48, 0.58, 0),
    (0.10, -0.12, 0.60, 1), (0.50, 0.08, 0.34, 1), (-0.38, -0.30, 0.30, 1), (0.24, -0.54, 0.36, 1),
    (-0.44, 0.26, 0.22, 1),
    (0.30, -0.40, 0.28, 2), (0.60, -0.04, 0.16, 2), (-0.10, -0.66, 0.18, 2), (-0.36, -0.36, 0.14, 2),
)
SHAPES = {"oak": (1.02, 0.30), "maple": (0.80, 0.30), "street": (0.74, 0.42), "bush": (1.35, 0.0)}
_MAX_TREES = 128
_TREES = OrderedDict()


class Stamp:
    """A compact run-length-encoded transparent bitmap drawn once and pasted many times."""
    __slots__ = ("w", "h", "cx", "px", "runs")

    def __init__(self, w, h):
        self.w, self.h, self.cx = w, h, w // 2
        self.px = [[None] * w for _ in range(h)]
        self.runs = ()

    def dot(self, x, y, rgb):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][x] = rgb

    def disc(self, cx, cy, rx, ry, rgb):
        rx, ry = max(0.6, rx), max(0.6, ry)
        for y in range(max(0, int(cy - ry)), min(self.h, int(cy + ry) + 2)):
            dy = (y - cy) / ry
            if dy * dy <= 1.0:
                reach = rx * math.sqrt(1.0 - dy * dy)
                a, b = max(0, int(round(cx - reach))), min(self.w, int(round(cx + reach)) + 1)
                if b > a:
                    self.px[y][a:b] = [rgb] * (b - a)

    def seal(self):
        """Freeze into compact tuples of painted spans and discard the scratch grid."""
        runs = []
        for row in self.px:
            line, x = [], 0
            while x < self.w:
                if row[x] is None:
                    x += 1
                    continue
                start = x
                while x < self.w and row[x] is not None:
                    x += 1
                line.append((start - self.cx, tuple(row[start:x])))
            runs.append(tuple(line))
        self.runs, self.px = tuple(runs), None
        return self

    def paste(self, pb, x, base):
        """Paste with the bottom row on *base* and the centre column on *x*."""
        top, width, px, runs = base - self.h + 1, pb.w, pb.px, self.runs
        for i in range(max(0, -top), min(self.h, pb.clip_bottom - top)):
            row = px[top + i]
            for start, colours in runs[i]:
                a = x + start
                b = a + len(colours)
                if a >= 0 and b <= width:
                    row[a:b] = colours
                elif b > 0 and a < width:
                    lo, hi = max(0, a), min(width, b)
                    row[lo:hi] = colours[lo - a:hi - a]


def _tree_stamp(kind, variant, h, level, sun_left):
    lit_side = -1 if sun_left else 1
    leaves = NEEDLES if kind == "pine" else LEAVES[variant % 3]
    dark, mid, lit = (tint(c, level) for c in leaves)
    deep = tint(shade(leaves[0], 0.30), level)
    if kind == "bush":
        deep, dark, mid = dark, mid, tint(shade(leaves[1], 0.5, leaves[2]), level)
    bark, bark_shade = tint(BARK, level), tint(BARK_SHADE, level)
    bark_deep = tint(shade(BARK_SHADE, 0.25), level)
    if kind == "pine":
        half = max(1.0, h * 0.21)
        stamp = Stamp(int(half * 2) + 5, h)
        trunk = max(1, int(h * 0.10))
        thick = max(1, int(h * 0.04))
        for y in range(h - trunk, h):
            for dx in range(thick):
                stamp.dot(stamp.cx - thick // 2 + dx, y, bark if thick > 1 and (dx == 0) == sun_left else bark_shade)
        crown = h - trunk
        tiers = 3 if h < 14 else 4 if h < 30 else 5 if h < 90 else 6
        for dy in range(crown):
            f = (dy + 1) / crown
            saw = (f * tiers) % 1.0
            reach = int(half * (0.22 + 0.78 * f) * (0.50 + 0.50 * saw) + 0.5)
            for dx in range(-reach, reach + 1):
                sunny = dx * lit_side > 0
                tone = lit if sunny and abs(dx) >= reach * 0.5 else mid if sunny or dx == 0 else dark
                if saw < 0.16 and reach > 1 and dy > 2:
                    tone = deep if h >= 36 and not sunny else dark
                elif h >= 36:
                    k = hash2((dx + 64) // 2 * 7 + variant, dy // 2 * 11)
                    if tone is lit and k % 4 == 0:
                        tone = mid
                    elif tone is mid and k % 6 == 0:
                        tone = dark
                    elif tone is dark and k % 5 == 0:
                        tone = deep if not sunny else mid
                stamp.dot(stamp.cx + dx, dy, tone)
        return stamp.seal()
    aspect, stem = SHAPES.get(kind, SHAPES["oak"])
    trunk = int(h * stem + 0.5) if stem else 0
    crown = h - trunk * 0.72
    ry = crown / 2
    rx = ry * aspect
    stamp = Stamp(int(rx * 2.2) + 6, h)
    cx, cy = stamp.cx, ry - 0.5
    thick = max(1, int(h * 0.06))
    for y in range(h - trunk, h):
        for dx in range(thick):
            if thick <= 2:
                tone = bark if thick > 1 and (dx == 0) == sun_left else bark_shade
            else:
                lit_edge = (dx < max(1, thick // 3)) if sun_left else (dx >= thick - max(1, thick // 3))
                far_edge = (dx == thick - 1) if sun_left else (dx == 0)
                grain = hash2(dx * 5 + variant, y // 2 * 7) % 5 == 0
                tone = bark if lit_edge and not grain else bark_deep if far_edge or grain else bark_shade
            stamp.dot(cx - thick // 2 + dx, y, tone)
    if h < 7:
        stamp.disc(cx, cy, rx, ry, dark)
        stamp.disc(cx + lit_side * rx * 0.2, cy - ry * 0.2, rx * 0.62, ry * 0.6, mid)
        if h >= 4:
            stamp.dot(int(cx + lit_side * rx * 0.4), int(cy - ry * 0.5), lit)
        return stamp.seal()
    tones = (dark, mid, lit)
    for n, (dx, dy, r, tone) in enumerate(BLOBS):
        jitter = hash2(variant * 31 + n, 5)
        dx += (jitter % 7 - 3) * 0.03
        dy += ((jitter >> 3) % 7 - 3) * 0.03
        r *= 0.90 + ((jitter >> 6) % 5) * 0.05
        if tone:
            dx *= lit_side
        stamp.disc(cx + dx * rx, cy + dy * ry, r * rx, r * ry, tones[tone])
    if h >= 14:
        leaf = 1 if h < 52 else 2
        y_hi, y_mid = cy - ry * 0.30, cy + ry * 0.10
        y_dk, y_lo = cy + ry * 0.42, cy + ry * 0.72
        v19, v5 = variant * 19, variant * 5
        w1 = stamp.w - 1
        for y in range(min(stamp.h, int(crown) + 2)):
            row = stamp.px[y]
            gy_key = (y // leaf) * 11 + v5
            y5 = y * 5
            above_hi = y > y_hi
            below_mid = y < y_mid
            below_dk = y < y_dk
            below_lo = y < y_lo
            prev_gx = -1
            k = 0
            for x in range(w1):
                tone = row[x]
                if tone is None:
                    continue
                gx = x if leaf == 1 else x >> 1
                if gx != prev_gx:
                    prev_gx = gx
                    k = hash2(gx * 7 + v19, gy_key)
                if tone is lit:
                    if k % 4 == 0 or (above_hi and k % 3 == 0 and hash2(x * 3 + variant, y5) % 2 == 0):
                        row[x] = mid
                elif tone is mid:
                    if k % 6 == 0:
                        row[x] = dark
                    elif below_mid and k % 9 == 1:
                        row[x] = lit
                    elif leaf > 1 and k % 11 == 3 and hash2(x * 3 + variant, y5) % 2 == 0:
                        row[x] = dark
                elif tone is dark:
                    if below_dk:
                        if k % 7 == 0:
                            row[x] = mid
                        elif k % 5 == 0:
                            row[x] = deep
                    else:
                        if k % 3 == 0 or (leaf > 1 and k % 5 == 1 and hash2(x * 3 + variant, y5) % 2 == 0):
                            row[x] = deep
                        elif below_lo and k % 11 == 0:
                            row[x] = mid
    return stamp.seal()


def draw_tree(pb, x, base, m, kind, seed, level, sun_left=True):
    tall = {"oak": 10.5 + seed % 5, "maple": 7.5 + seed % 4, "pine": 9.0 + seed % 6,
            "bush": 1.8 + (seed % 3) * 0.5, "street": 6.0}.get(kind, 9.0)
    h = min(240, int(tall * m + 0.5))
    cx, base = int(round(x)), int(round(base))
    if h < 2:
        pb.set_px(cx, base, tint(LEAVES[seed % 3][0], level))
        return
    # Quantize tall stamps and cap cache size to keep Raspberry Pi RAM usage small.
    qh = h if h <= 24 else ((h + 1) & ~1) if h <= 64 else ((h + 2) & ~3) if h <= 140 else ((h + 4) & ~7)
    key = (kind, seed % 3, qh, level, sun_left)
    stamp = _TREES.get(key)
    if stamp is not None:
        _TREES.move_to_end(key)
    else:
        if len(_TREES) >= _MAX_TREES:
            _TREES.popitem(last=False)
        stamp = _TREES[key] = _tree_stamp(kind, seed % 3, qh, level, sun_left)
    if h >= 10 and kind != "bush":
        pb.fill_ellipse(cx + (h * 0.14 if sun_left else -h * 0.14), base + 0.6, h * 0.30, max(1.0, h * 0.045),
                        tint((26, 58, 34), level), 0.38)
    stamp.paste(pb, cx, base)


@painter("lone_tree", height=13, half=6)
def _lone_tree(b, seed, side):
    draw_tree(b.pb, b.x, b.base, b.m, "oak", seed, b.level, b.sun_left)


@painter("orchard", height=5, half=10)
def _orchard(b, seed, side):
    for n in range(4):
        draw_tree(b.pb, b.x + (n - 1.5) * 5 * b.m, b.base, b.m * 0.55, "maple", seed + n, b.level, b.sun_left)


# --- data-driven static sprites -------------------------------------------------------

_static("mobile_home", 3, 3.5, 7.5, (
    ("B", -7, 0.4, 7, 3.0, "w"), ("B", -7, 3.0, 7, 3.3, "r"), ("B", -7, 0, 7, 0.4, ("w", 0.4)),
    ("W", -6, 6, 1.4, 2.4, 3.0), ("B", -0.5, 0.4, 0.4, 2.4, "D"),
), "cream", "silver")

_static("garage", 3, 4.5, 4, (
    ("B", -3.2, 0, 3.2, 2.8, "w"), ("R", -3.6, 3.6, 2.8, 4.6, "r"),
    ("B", -2.2, 0, 2.2, 2.2, ("w", 0.22, (120, 120, 124))),
), "white", "charcoal")

_static("shed", 2, 3.5, 3, (
    ("B", -2.2, 0, 2.2, 2.3, "w"), ("R", -2.5, 2.5, 2.3, 3.4, "r"), ("B", -0.6, 0, 0.6, 1.9, ("w", 0.35)),
), "tan", "charcoal")

_static("greenhouse", 4, 4, 8, (
    ("B", -8, 0, 8, 2.4, (176, 206, 204)), ("R", -8, 8, 2.4, 4.0, (204, 226, 224), 3.0),
))

_static("restaurant", 6, 6, 8, (
    ("B", -7, 0, 7, 3.6, "w"), ("R", -7.6, 7.6, 3.6, 5.6, "r", 3.0),
    ("B", -6, 1.0, 6, 2.6, "G"), ("B", -0.6, 0, 0.6, 2.3, "D"),
), "tan", (150, 50, 44))

# Triple XXX drive-in: alternating orange/black stripes on State Street.
_static("diner", 5, 5, 8, (
    *(("B", -7 + n, 0, -6 + n, 3.4, (228, 122, 36) if n % 2 else (36, 34, 36)) for n in range(14)),
    ("B", -7.4, 3.2, 7.4, 3.9, (36, 34, 36)), ("B", -5.5, 1.2, 5.5, 2.4, "G"), ("B", -2.0, 3.9, 2.0, 5.0, (236, 228, 204)),
))

_static("theatre", 6, 11, 6.5, (
    ("B", -6, 0, 6, 9.5, "w"), ("B", -6, 9.2, 6, 9.9, ("w", -0.4)), ("W", -5, 5, 5.6, 7.6, 2.5),
    ("B", -5, 3.2, 5, 4.6, (236, 232, 214)), ("B", -5, 3.0, 5, 3.3, (196, 44, 44)),
    ("B", -0.7, 4.6, 0.7, 11.0, (190, 40, 44)), ("B", -4, 0.2, 4, 2.8, "D"),
), "brick")

_static("union", 14, 24, 31, (
    ("B", -30, 0, 30, 12, (158, 80, 60)), ("R", -30.5, 30.5, 12, 16, (84, 90, 98), 3.0),
    *(("W", -29, 29, 2.0 + s * 3.4, 4.2 + s * 3.4, 3.4, (70, 90, 108)) for s in range(3)),
    ("B", -6, 0, 6, 22, shade((158, 80, 60), 0.08)), ("B", -6.4, 21, 6.4, 22.4, (214, 206, 186)),
    *(("B", -6.4 + n * 2.9, 22.4, -5.2 + n * 2.9, 23.6, (214, 206, 186)) for n in range(5)),
    ("B", -2.4, 0, 2.4, 9, (214, 206, 186)), ("B", -1.4, 0, 1.4, 7, "D"),
    ("W", -5, 5, 12, 18, 3.3, (70, 90, 108)),
))

_static("school", 10, 9, 23, (
    ("B", -18, 0, 18, 5.2, "w"), ("B", -18, 5.0, 18, 5.6, "stone"), ("W", -17, 17, 1.4, 3.6, 3.0),
    ("B", -3, 0, 3, 6.6, ("w", 0.1)), ("B", -1.4, 0, 1.4, 3.0, "D"),
    ("B", -23.1, 0, -22.9, 9.0, "grey"), ("B", -22.9, 7.4, -20.6, 8.8, (190, 46, 50)),
), "brick")

_static("church", 8, 20, 9, (
    ("B", -5, 0, 5, 5.5, "w"), ("R", -5.6, 5.6, 5.5, 9.6, "r"),
    ("B", 5, 0, 8.4, 11, "w"), ("B", 7.8, 0, 8.4, 11, ("w", 0.25)),
    ("B", 4.8, 10.6, 8.6, 11.2, ("w", -0.3)), ("R", 5.0, 8.4, 11.2, 19.5, "r"),
    ("B", 6.6, 19.5, 6.8, 21.0, "charcoal"), ("B", 6.2, 20.2, 7.2, 20.4, "charcoal"),
    ("W", -4.4, 4.4, 1.6, 4.4, 2.2, (70, 96, 130)),
    ("B", 6.2, 0, 7.2, 2.6, "D"), ("B", 6.2, 6.5, 7.2, 8.5, "D"),
), "white", "charcoal")

_static("courthouse", 16, 50, 22, (
    ("B", -21, 0, 21, 15, (206, 200, 182)), ("B", -21, 0, 21, 2.0, (150, 146, 134)),
    ("B", -21.6, 14.2, 21.6, 15.4, (228, 224, 208)),
    *(op for col in range(-18, 20, 4) for op in (
        ("B", col, 2.0, col + 1.0, 14.2, (228, 224, 208)),
        ("B", col + 1.6, 4.0, col + 3.0, 7.0, "G"), ("B", col + 1.6, 9.0, col + 3.0, 12.5, "G"))),
    *(op for t in (-20.5, 15.5) for op in (
        ("B", t, 15.4, t + 5.0, 20, (206, 200, 182)), ("R", t - 0.3, t + 5.3, 20, 24, (150, 146, 134)))),
    ("R", -8, 8, 15.4, 20, (228, 224, 208)),
    ("B", -6, 15.4, 6, 30, (206, 200, 182)), ("B", -6.4, 29.4, 6.4, 30.4, (228, 224, 208)),
    ("D", 0, 27, 1.6, 1.6, (58, 60, 66)), ("B", -4.6, 30.4, 4.6, 34, (228, 224, 208)),
    ("D", 0, 35.5, 5.2, 6.0, (196, 204, 198)), ("B", -5.2, 30.4, 5.2, 35.0, (196, 204, 198)),
    *(("B", rib - 0.2, 34, rib + 0.2, 40.5, (228, 224, 208)) for rib in (-3.0, 0.0, 3.0)),
    ("B", -1.4, 41, 1.4, 45, (228, 224, 208)), ("B", -0.3, 45, 0.3, 49, (150, 146, 134)),
))

_static("bell", 4, 39, 4, (
    ("B", -2.6, 0, 2.6, 22, (160, 78, 58)), ("B", 1.7, 0, 2.6, 22, shade((160, 78, 58), 0.28)),
    *(("B", -2.8, band, 2.8, band + 0.8, (228, 220, 198)) for band in (0, 7, 14, 21)),
    ("B", -0.5, 0.8, 0.5, 3.4, "D"), ("B", -3.0, 22, 3.0, 27, (228, 220, 198)),
    ("D", 0, 24.5, 1.6, 1.6, (66, 68, 76)), ("D", 0, 24.5, 1.0, 1.0, (240, 236, 222)),
    ("B", -2.8, 27, 2.8, 32, (228, 220, 198)),
    ("B", -2.0, 27.6, -0.4, 31.2, (70, 78, 86)), ("B", 0.4, 27.6, 2.0, 31.2, (70, 78, 86)),
    ("B", -3.2, 32, 3.2, 33, (228, 220, 198)), ("R", -3.2, 3.2, 33, 38, (112, 44, 50)),
    ("L", -1.6, 33, 0, 38, (236, 232, 222)), ("L", 1.6, 33, 0, 38, (236, 232, 222)),
    ("B", -0.12, 38, 0.12, 40, (130, 128, 120)),
))

_static("portico", 12, 17, 20, (
    ("B", -19, 0, 19, 11, "w"), ("B", -19, 0, 19, 1.2, (232, 224, 200)),
    ("B", -19.4, 10.4, 19.4, 11.2, (232, 224, 200)), ("R", -19.6, 19.6, 11.2, 14.5, "r", 5.0),
    *(op for s in range(3) for op in (
        ("W", -18, -7, 2.0 + s * 3.0, 3.8 + s * 3.0, 2.8), ("W", 7, 18, 2.0 + s * 3.0, 3.8 + s * 3.0, 2.8))),
    ("B", -6.5, 0, 6.5, 11.5, shade((232, 224, 200), 0.22, (120, 110, 100))),
    *(("B", col, 1.2, col + 1.2, 11, (232, 224, 200)) for col in (-6.0, -3.6, -1.2, 1.2, 3.6)),
    ("B", -7.2, 11, 7.2, 12.2, (232, 224, 200)), ("R", -7.2, 7.2, 12.2, 16.0, (232, 224, 200)),
    ("B", -7.5, 0, 7.5, 1.2, (206, 200, 184)),
), (160, 80, 60), (182, 96, 64))

_static("stadium", 30, 30, 45, (
    ("B", -45, 0, 45, 14, "w"),
    *(("B", -45, 3.0 + t * 3.0, 45, 3.5 + t * 3.0, ("w", 0.25, (90, 90, 96))) for t in range(4)),
    ("B", -45, 13.2, 45, 14.4, (40, 40, 44)),
    ("B", -40.3, 14, -39.7, 30, "grey"), ("B", -43, 28, -37, 31, "silver"),
    ("B", 39.7, 14, 40.3, 30, "grey"), ("B", 37, 28, 43, 31, "silver"),
), (176, 172, 162))

_static("depot", 6, 7, 15, (
    ("B", -13, 0, 13, 4.2, "w"), ("R", -15, 15, 4.0, 7.2, "r", 6.0), ("W", -12, 12, 1.2, 3.0, 3.0),
), "brick", (92, 60, 50))

_static("caboose", 2, 5, 6, (
    ("B", -6.2, 0.0, 6.2, 0.25, (92, 84, 74)), ("B", -5.6, 0.25, 5.6, 0.45, (58, 56, 58)),
    *(("D", t + dx, 0.75, 0.5, 0.5, (34, 34, 38)) for t in (-3.6, 3.6) for dx in (-0.7, 0.7)),
    ("B", -5.4, 1.0, 5.4, 1.35, (40, 40, 44)), ("B", -4.6, 1.35, 4.6, 3.7, "w"),
    ("B", -4.6, 1.35, 4.6, 1.6, ("w", 0.3)), ("B", -4.9, 3.7, 4.9, 3.95, (62, 54, 52)),
    ("B", -1.3, 3.95, 1.3, 4.9, "w"), ("B", -1.6, 4.9, 1.6, 5.1, (62, 54, 52)),
    ("W", -1.2, 1.2, 4.15, 4.7, 1.2), ("W", -4.0, 4.0, 2.3, 3.2, 2.0),
    ("B", -4.6, 2.05, 4.6, 2.2, (236, 206, 90)),
    ("B", -5.2, 1.35, -5.0, 2.6, (236, 206, 90)), ("B", 5.0, 1.35, 5.2, 2.6, (236, 206, 90)),
), (176, 44, 40))

_static("grain_elevator", 10, 44, 27, (
    *(op for n in range(4) for op in (
        ("B", -13.0 + n * 7.0, 0, -6.4 + n * 7.0, 30, "w"),
        ("B", -13.0 + n * 7.0, 0, -11.4 + n * 7.0, 30, ("w", -0.3)),
        ("B", -7.8 + n * 7.0, 0, -6.4 + n * 7.0, 30, ("w", 0.25, (110, 108, 100))))),
    ("B", -13, 30, 15, 34, ("w", 0.10, (150, 150, 150))),
    ("B", 4, 34, 10, 43, "w"), ("B", 8.6, 34, 10, 43, ("w", 0.25, (110, 108, 100))),
    ("R", 3.6, 10.4, 43, 45, "charcoal"), ("B", 15, 0, 27, 7, "silver"), ("L", 10, 40, 21, 7, "grey"),
), (206, 200, 184))

_static("dump_truck", 2.5, 3.1, 4.6, (
    ("B", -3.1, 0.62, 3.35, 0.84, (44, 40, 38)), ("B", -0.15, 0.84, 3.45, 2.5, (108, 66, 48)),
    ("B", -0.15, 0.84, 3.45, 1.08, shade((108, 66, 48), 0.3)),
    *(("B", r, 1.08, r + 0.1, 2.42, shade((108, 66, 48), 0.22)) for r in (0.55, 1.35, 2.15, 2.95)),
    ("B", -0.2, 2.42, 3.5, 2.6, shade((108, 66, 48), 0.32)), ("B", 3.38, 0.9, 3.52, 2.6, shade((108, 66, 48), 0.4)),
    ("B", -0.25, 2.5, 0.1, 2.98, shade((108, 66, 48), 0.15)), ("B", -1.0, 2.84, 0.1, 2.98, shade((108, 66, 48), 0.15)),
    ("B", -1.7, 0.72, -0.25, 2.3, "w"), ("B", -1.62, 2.3, -0.32, 2.42, ("w", 0.12)),
    ("B", -1.5, 1.58, -0.55, 2.18, "G"), ("B", -1.08, 1.58, -1.0, 2.18, ("w", 0.3)),
    ("B", -1.86, 1.86, -1.74, 2.36, (64, 64, 66)), ("B", -0.78, 1.3, -0.56, 1.38, ("w", 0.5)),
    ("B", -1.6, 0.58, -0.4, 0.7, (52, 46, 42)), ("B", -3.4, 0.92, -1.62, 1.56, "w"),
    ("B", -3.3, 1.56, -1.66, 1.68, ("w", -0.12)), ("B", -3.15, 0.72, -1.7, 1.12, ("w", 0.1)),
    ("D", -2.4, 0.52, 0.6, 0.58, ("w", 0.55)),
    ("B", -3.52, 0.88, -3.36, 1.52, (176, 172, 164)), ("B", -3.54, 1.14, -3.4, 1.34, (222, 214, 196)),
    ("B", -3.82, 0.52, -3.36, 0.9, (222, 214, 196)),
    *(("B", x0, y0, x1, y1, (118, 58, 38)) for x0, y0, x1, y1 in (
        (-3.0, 1.2, -2.4, 1.4), (-2.1, 1.38, -1.75, 1.6), (-1.6, 0.8, -1.2, 1.15),
        (-0.9, 0.95, -0.4, 1.2), (-3.3, 0.95, -3.0, 1.1))),
    *(op for ax in (-2.4, 2.1) for op in (
        ("D", ax, 0.5, 0.52, 0.5, (34, 34, 36)),
        ("D", ax, 0.5, 0.26, 0.24, (176, 172, 164) if ax < 0 else (70, 66, 62)),
        ("D", ax, 0.5, 0.12, 0.11, (150, 60, 42)))),
    *(("D", x, h * 0.5, 0.45, h * 0.5, tone) for x, h, tone in (
        (1.4, 0.95, (92, 140, 70)), (2.6, 1.05, (78, 128, 62)), (3.4, 0.8, (110, 150, 80)),
        (-3.0, 0.6, (78, 128, 62)), (-1.0, 0.55, (92, 140, 70)), (0.2, 0.7, (70, 118, 58)))),
    ("B", 0.5, 0.0, 1.15, 0.6, (132, 98, 66)), ("B", 0.5, 0.16, 1.15, 0.22, (70, 64, 60)),
    ("B", 0.5, 0.42, 1.15, 0.48, (70, 64, 60)),
    *(("D", x, 0.42 + (k % 2) * 0.1, 0.08, 0.08, (226, 150, 196))
      for k, x in enumerate((-3.6, -2.6, -1.7, -0.6, 0.0, 1.8, 2.9))),
    *(("D", x, (0.32, 0.22, 0.28, 0.36)[k % 4] * 0.7, (0.32, 0.22, 0.28, 0.36)[k % 4],
       (0.32, 0.22, 0.28, 0.36)[k % 4] * 0.7,
       ((188, 182, 172), (156, 150, 142), (204, 198, 188), (168, 156, 150))[k % 4])
      for k, x in enumerate((-4.3, -3.7, -3.0, -2.2, -1.4, -0.6, 0.2, 1.0, 1.8, 2.6, 3.4, 4.1))),
), (182, 88, 52), mirror=True)

_static("shelter", 4, 5, 7, (
    ("B", -6.6, 0, 6.6, 0.25, (168, 162, 150)),
    *(("B", p, 0.25, p + 0.3, 2.9, "w") for p in (-6.0, -3.0, 0.0, 3.0, 5.7)),
    ("B", -6.2, 2.7, 6.2, 3.0, ("w", 0.25)), ("R", -7.2, 7.2, 3.0, 5.0, "r", 3.2),
    ("B", -7.2, 2.9, 7.2, 3.1, ("r", 0.35)),
    *(op for t in (-4.0, 1.4) for op in (
        ("B", t, 0.9, t + 1.9, 1.05, ("w", 0.1, (176, 140, 100))),
        ("B", t + 0.2, 0.25, t + 0.35, 0.9, ("w", 0.3)), ("B", t + 1.55, 0.25, t + 1.7, 0.9, ("w", 0.3)))),
), (126, 92, 62), (92, 96, 100))

_static("obelisk", 4, 27, 4, (
    ("B", -3.6, 0, 3.6, 1.0, ("w", 0.2)), ("B", -2.6, 1.0, 2.6, 4.2, "w"), ("B", -2.9, 4.2, 2.9, 4.8, ("w", -0.3)),
    ("R", -1.5, 1.5, 4.8, 24.0, "w", 0.75),
    # Right-half shade tapers flush with the shaft (0 at centreline, 0.75 on the right edge).
    ("R", 0.0, 1.5, 4.8, 24.0, ("w", 0.22), 0.0, 0.75),
    ("R", -0.8, 0.8, 24.0, 26.0, ("w", -0.2)),
), (176, 178, 176))

_static("gazebo", 4, 6, 4, (
    ("B", -3.4, 0, 3.4, 0.6, (176, 170, 158)), ("B", -1.0, 0, 1.0, 0.3, (150, 144, 134)),
    *(("B", p, 0.6, p + 0.25, 3.4, "w") for p in (-3.1, -1.1, 0.9, 2.9)),
    ("B", -3.1, 0.6, -1.1, 1.5, ("w", 0.14)), ("B", 1.15, 0.6, 3.15, 1.5, ("w", 0.14)),
    ("B", -3.3, 3.2, 3.3, 3.5, "w"), ("R", -3.9, 3.9, 3.5, 5.4, "r", 3.2),
    ("B", -0.5, 5.4, 0.5, 5.8, ("r", 0.25)), ("B", -0.12, 5.8, 0.12, 6.6, "w"),
), (238, 236, 228), (74, 98, 84))

_static("firehouse", 8, 8, 9, (
    ("B", -9, 0, 9, 6.5, "w"), ("B", -9, 6.2, 9, 6.9, "stone"),
    *(("B", bay, 0, bay + 4.0, 4.2, (190, 44, 44)) for bay in (-7.5, -2.0, 3.5)),
), "brick")

_static("fountain", 3, 4.5, 4, (
    ("B", -3.4, 0, 3.4, 0.7, (194, 186, 170)), ("B", -3.2, 0.65, 3.2, 0.85, (112, 166, 198)),
    ("B", -0.55, 0.7, 0.55, 2.8, (186, 174, 152)), ("B", -1.4, 1.7, 1.4, 2.05, (176, 160, 132)),
    ("B", -0.9, 2.7, 0.9, 2.95, (186, 174, 152)), ("D", 0, 3.55, 0.7, 0.65, (230, 240, 246)),
    ("D", 0, 3.35, 0.45, 0.45, (176, 212, 232)),
))

# Purdue Engineering Fountain: circular wall, curved wings, four tapered concrete pylons and tall spray.
_static("eng_fountain", 4, 12.5, 8.5, (
    ("B", -7.8, 0, 7.8, 1.25, (218, 212, 198)), ("B", -7.8, 1.15, 7.8, 1.38, (234, 228, 214)),
    *(("B", x - 0.25, 0.45, x + 0.25, 0.82, (124, 120, 112)) for x in (-6.6, -5.0, -3.4, -1.8, 1.8, 3.4, 5.0, 6.6)),
    ("R", -7.2, -2.0, 1.25, 4.4, (212, 206, 192), 4.2, 0.0),
    ("R", 2.0, 7.2, 1.25, 4.4, (200, 194, 180), 0.0, 4.2),
    ("R", -3.6, -1.5, 1.25, 11.4, (226, 220, 206), 0.65, 0.15),
    ("R", -1.8, -0.5, 1.25, 10.6, (210, 204, 190), 0.3, 0.25),
    ("R", 0.5, 1.8, 1.25, 10.6, (206, 200, 186), 0.25, 0.3),
    ("R", 1.5, 3.6, 1.25, 11.4, (218, 212, 198), 0.15, 0.65),
    ("B", -0.65, 1.25, 0.65, 3.8, (172, 174, 176)),
    ("R", -0.9, 0.9, 3.6, 10.2, (238, 244, 248), 0.72),
    ("R", -0.55, 0.55, 3.8, 9.6, (192, 222, 238), 0.42),
))

_static("tower", 4, 30, 3, (
    ("B", -2.5, 0, 2.5, 24, "w"), ("B", -2.9, 23, 2.9, 24.2, "stone"), ("R", -3.0, 3.0, 24.2, 30, "r"),
), "brick", "slate")

_static("water_tower", 6, 38, 8, (
    ("B", -1.3, 0, 1.3, 26, "w"), ("B", 0.5, 0, 1.3, 26, ("w", 0.25, (120, 136, 150))),
    ("R", -3.0, 3.0, 0, 3.0, "w", 1.8),
    ("D", 0, 30.5, 8.0, 6.2, ("w", 0.25, (120, 136, 150))), ("D", -1.2, 31.2, 6.6, 5.2, "w"),
    ("B", -0.2, 36.5, 0.2, 38.5, "grey"),
), (220, 230, 234))

_static("cell_tower", 4, 62, 9, (
    *(("B", -0.35, n * 5.0, 0.35, n * 5.0 + 5.0, (196, 60, 52) if n % 2 else (236, 236, 232)) for n in range(12)),
    ("B", -2.0, 50, 2.0, 51.4, "grey"), ("B", -2.0, 56, 2.0, 57.4, "grey"),
    ("L", 0, 60, -9, 0, (150, 152, 158)), ("L", 0, 60, 9, 0, (150, 152, 158)),
))

_static("chimney", 5, 62, 3, (
    ("R", -2.6, 2.6, 0, 60, "w", 0.9), ("B", -1.7, 56, 1.7, 60, (70, 60, 58)),
    ("B", -1.7, 50, 1.7, 51.5, (176, 60, 52)),
), (206, 184, 150))

_static("ballfield", 8, 10, 13, (
    ("B", -6, 0, -5.7, 6, (150, 154, 158)), ("B", 5.7, 0, 6, 6, (150, 154, 158)),
    ("B", -6, 5.7, 6, 6, (150, 154, 158)),
    ("B", -12.2, 0, -11.8, 10, "grey"), ("B", -13.2, 9.4, -10.8, 10.4, "silver"),
    ("B", 11.8, 0, 12.2, 10, "grey"), ("B", 10.8, 9.4, 13.2, 10.4, "silver"),
))

_static("playground", 4, 3, 6, (
    ("B", -3, 0, -2.7, 2.6, (210, 70, 60)), ("B", 2.7, 0, 3, 2.6, (210, 70, 60)),
    ("B", -3, 2.4, 3, 2.7, (60, 120, 200)), ("L", 3, 2.4, 5.5, 0, (236, 196, 60)),
))

_static("mailbox", 0.0, 4.0, 1.0, (
    ("B", -0.08, 0, 0.08, 1.1, (96, 78, 60)), ("B", -0.3, 1.0, 0.3, 1.4, (60, 62, 70)),
))

_static("bale", 0.0, 4.0, 1.0, (
    ("D", 0, 0.75, 0.95, 0.8, (206, 184, 112)), ("D", -0.2, 0.9, 0.5, 0.42, (226, 208, 138)),
))

_static("crossbuck", 0.0, 4.0, 1.0, (
    ("B", -0.1, 0, 0.1, 3.8, (170, 172, 176)),
    ("L", -1.0, 2.6, 1.0, 3.8, (240, 240, 236)), ("L", -1.0, 3.8, 1.0, 2.6, (240, 240, 236)),
    ("D", -0.5, 2.1, 0.22, 0.22, (200, 40, 40)), ("D", 0.5, 2.1, 0.22, 0.22, (200, 40, 40)),
))


# --- dynamic / parametric sprites -----------------------------------------------------

@painter("house", depth=5, height=6, half=9)
def _house(b, seed, side):
    walls, roof = b.walls or PAINT["white"], b.roof or PAINT["charcoal"]
    two = b.size in ("large", "huge") and seed % 2 == 0
    w, wall = (12.0, 5.6) if two else (11.0 + seed % 3, 3.0)
    b.box(-w / 2, 0, w / 2, wall, walls)
    b.box(w / 2 - 0.5, 0, w / 2, wall, shade(walls, 0.28))
    b.roof_shape(-w / 2 - 0.5, w / 2 + 0.5, wall, wall + 2.3, roof, inset=2.6)
    b.box(-0.5, 0, 0.5, 2.1, DARK)
    b.windows(-w / 2 + 0.6, -1.0, 1.1, 2.2, 2.6)
    b.windows(1.0, w / 2 - 0.6, 1.1, 2.2, 2.6)
    if two:
        b.windows(-w / 2 + 0.6, w / 2 - 0.6, 3.6, 4.8, 2.8)
    if seed % 3 == 0:
        b.box(w / 2 - 2.4, wall + 1.0, w / 2 - 1.6, wall + 3.2, PAINT["brick"])
    if seed % 2:  # attached garage
        gx = -w / 2 - 5.0 if side > 0 else w / 2
        b.box(gx, 0, gx + 5.0, 2.7, walls)
        b.roof_shape(gx - 0.3, gx + 5.3, 2.7, 4.3, roof, inset=1.6)
        b.box(gx + 0.8, 0, gx + 4.2, 2.1, lighten(walls, 0.4) if walls[0] < 200 else (198, 196, 190))


@painter("farmhouse", depth=5, height=9.5, half=9)
def _farmhouse(b, seed, side):
    walls, roof = b.walls or PAINT["white"], b.roof or PAINT["charcoal"]
    b.box(-4.2, 0, 4.2, 6.0, walls)
    b.box(3.7, 0, 4.2, 6.0, shade(walls, 0.25))
    b.roof_shape(-4.8, 4.8, 6.0, 9.2, roof)
    b.windows(-3.6, 3.6, 3.7, 5.2, 2.4)
    b.windows(-3.6, -0.8, 1.0, 2.4, 2.4)
    b.windows(0.8, 3.6, 1.0, 2.4, 2.4)
    b.box(-0.5, 0, 0.5, 2.2, DARK)
    b.box(-4.8, 2.7, 4.8, 3.1, shade(roof, 0.1, (150, 150, 150)))
    post_col = lighten(walls, 0.3)
    for post in (-4.5, -1.6, 1.6, 4.5):
        b.box(post - 0.1, 0, post + 0.1, 2.7, post_col)
    wing = 4.2 if seed % 2 else -8.2
    b.box(wing, 0, wing + 4.0, 3.2, walls)
    b.roof_shape(wing - 0.3, wing + 4.3, 3.2, 5.0, roof, inset=1.2)
    if seed % 3:
        b.box(1.8, 8.0, 2.6, 10.0, PAINT["brick"])


@painter("barn", depth=7, height=10, half=8)
def _barn(b, seed, side):
    walls, roof = b.walls or PAINT["red"], b.roof or PAINT["silver"]
    k = 1.25 if b.size in ("large", "huge") else 1.0
    trim = PAINT["white"] if walls[0] > 120 and walls[1] < 100 else lighten(walls, 0.5)
    b.box(-6 * k, 0, 6 * k, 5 * k, walls)
    b.box(5.4 * k, 0, 6 * k, 5 * k, shade(walls, 0.3))
    b.roof_shape(-6.4 * k, 6.4 * k, 5 * k, 7.6 * k, roof, inset=2.0 * k)
    b.roof_shape(-4.4 * k, 4.4 * k, 7.6 * k, 9.4 * k, lighten(roof, 0.18))
    b.box(-2.2 * k, 0, 2.2 * k, 4.0 * k, shade(walls, 0.22))
    b.box(-2.2 * k, 3.8 * k, 2.2 * k, 4.1 * k, trim)
    for edge in (-2.3 * k, 2.1 * k):
        b.box(edge, 0, edge + 0.25 * k, 4.0 * k, trim)
    b.line(-2.1 * k, 0.2, 2.1 * k, 3.7 * k, trim)
    b.line(-2.1 * k, 3.7 * k, 2.1 * k, 0.2, trim)
    b.box(-0.8 * k, 5.6 * k, 0.8 * k, 7.0 * k, trim)


@painter("pole_barn", depth=8, height=6.5, half=22)
def _pole_barn(b, seed, side):
    walls, roof = b.walls or PAINT["white"], b.roof or PAINT["silver"]
    w = {"small": 12.0, "medium": 18.0, "large": 26.0, "huge": 42.0}.get(b.size, 18.0)
    b.box(-w / 2, 0, w / 2, 4.6, walls)
    rib_col = shade(walls, 0.10)
    for rib in range(1, int(w / 3)):
        b.box(-w / 2 + rib * 3.0, 0, -w / 2 + rib * 3.0 + 0.2, 4.6, rib_col)
    b.box(w / 2 - 0.6, 0, w / 2, 4.6, shade(walls, 0.28))
    b.roof_shape(-w / 2 - 0.4, w / 2 + 0.4, 4.6, 6.2, roof, inset=1.2)
    b.box(-w / 2 - 0.4, 4.5, w / 2 + 0.4, 4.8, lighten(roof, 0.3))
    door = -w / 4 if seed % 2 else w / 8
    b.box(door, 0, door + 5.0, 3.8, shade(walls, 0.22, (110, 112, 116)))
    b.box(door, 3.7, door + 5.0, 3.9, shade(walls, 0.4))


@painter("grain_bin", depth=4, height=10, half=7)
def _grain_bin(b, seed, side):
    d = {"small": 5.0, "medium": 7.5, "large": 10.5, "huge": 14.0}.get(b.size, 7.5)
    tall, r = d * 0.85 + 1.5, d / 2
    steel = b.walls or PAINT["silver"]
    dark = shade(steel, 0.42, (66, 74, 86))
    for x0, x1, tone in ((-1.0, -0.66, lighten(steel, 0.15)), (-0.66, -0.2, lighten(steel, 0.55)),
                         (-0.2, 0.32, steel), (0.32, 0.72, shade(steel, 0.22, (96, 102, 112))), (0.72, 1.0, dark)):
        b.box(x0 * r, 0, x1 * r, tall, tone)
    if b.m > 0.8:
        step = 1.6 if b.m > 1.6 else 3.2
        seam = shade(steel, 0.14, (104, 110, 118))
        for ring in range(1, int(tall / step) + 1):
            y = ring * step
            b.box(-r, y, r * 0.32, y + 0.16, seam)
            b.box(r * 0.32, y, r, y + 0.16, dark)
        b.box(r * 0.08, 0, r * 0.08 + 0.9, 2.0, dark)
        b.box(-r * 0.5, 0, -r * 0.5 + 0.2, tall, shade(steel, 0.3, (80, 86, 96)))
    b.box(-r, tall - 0.3, r, tall, dark)
    roof = b.roof or steel
    b.roof_shape(-r - 0.3, r + 0.3, tall, tall + d * 0.3, lighten(roof, 0.4))
    b.box(-0.5, tall + d * 0.27, 0.5, tall + d * 0.4, shade(roof, 0.35, (70, 76, 86)))
    if seed % 3 == 0 and b.m > 1.0:
        b.line(-side * 0.3, tall + d * 0.33, -side * (r + 3.2), 0.4, (74, 78, 84))


@painter("silo", depth=3, height=22, half=3)
def _silo(b, seed, side):
    blue = b.walls is not None and b.walls[2] > b.walls[0] + 20
    body = (40, 70, 122) if blue else b.walls or PAINT["concrete"]
    tall = 24.0 if b.size in ("large", "huge") else 18.0
    b.box(-2.8, 0, 2.8, tall, body)
    b.box(-2.8, 0, -1.4, tall, lighten(body, 0.3))
    b.box(1.2, 0, 2.8, tall, shade(body, 0.3, (70, 74, 80)))
    b.disc(0, tall, 2.8, 2.0, PAINT["white"] if blue else PAINT["silver"])


@painter("warehouse", depth=12, height=8, half=23)
def _warehouse(b, seed, side):
    walls = b.walls or PAINT["tan"]
    w = 46.0 if b.size == "huge" else 32.0
    b.box(-w / 2, 0, w / 2, 7.0, walls)
    b.box(-w / 2, 6.4, w / 2, 7.2, b.roof or shade(walls, 0.3, (120, 120, 124)))
    b.box(w / 2 - 0.8, 0, w / 2, 7.0, shade(walls, 0.28))
    bay_col = shade(walls, 0.3, (96, 98, 104))
    for bay in range(int(w / 8)):
        b.box(-w / 2 + 2.0 + bay * 8.0, 0, -w / 2 + 5.6 + bay * 8.0, 4.2, bay_col)


@painter("store", depth=6, height=6, half=10)
def _store(b, seed, side):
    walls = b.walls or (PAINT["brick"], PAINT["tan"], PAINT["cream"])[seed % 3]
    w = 20.0 if b.size in ("large", "huge") else 12.0
    b.box(-w / 2, 0, w / 2, 4.8, walls)
    b.box(-w / 2, 4.6, w / 2, 5.2, b.roof or lighten(walls, 0.35))
    b.box(-w / 2 + 0.8, 0.5, w / 2 - 0.8, 2.6, GLASS)
    b.box(-w / 2 + 0.4, 2.7, w / 2 - 0.4, 3.4, (34, 84, 60) if seed % 2 else (150, 44, 40))
    b.box(-0.6, 0, 0.6, 2.4, DARK)


@painter("gas_station", depth=8, height=9, half=15)
def _gas_station(b, seed, side):
    brand = (196, 44, 44) if seed % 2 else (40, 90, 170)
    b.boxes(((2, 0, 12, 3.6, PAINT["white"]), (3, 0.6, 11, 2.6, GLASS),
             (-9, 4.2, 1, 5.0, PAINT["white"]), (-9, 4.2, 1, 4.5, brand),
             (-8.2, 0, -7.8, 4.2, PAINT["grey"]), (-0.2, 0, 0.2, 4.2, PAINT["grey"]),
             (-5, 0, -3, 1.6, PAINT["charcoal"]), (-13.2, 0, -12.8, 8.0, PAINT["grey"]),
             (-14.6, 6.2, -11.4, 9.0, brand)))


@painter("hall", depth=12, height=16, half=22)
def _hall(b, seed, side):
    walls, trim = b.walls or (164, 82, 60), (214, 206, 186)
    w, tall = (44.0, 16.0) if b.size == "huge" else (28.0, 13.0) if b.size != "small" else (16.0, 8.0)
    if b.floors:
        tall = b.floors * 3.4 + 2.6
        w = min(w, 30.0) if b.floors > 5 else w
    b.box(-w / 2, 0, w / 2, tall, walls)
    b.box(w / 2 - 1.0, 0, w / 2, tall, shade(walls, 0.26))
    b.box(-w / 2, 0, w / 2, 1.0, trim)
    b.box(-w / 2 - 0.3, tall - 0.8, w / 2 + 0.3, tall, trim)
    for storey in range(int((tall - 2.5) / 3.4)):
        b.windows(-w / 2 + 1.0, w / 2 - 1.0, 2.2 + storey * 3.4, 4.2 + storey * 3.4, 3.2)
    b.box(-2.2, 0, 2.2, 5.0, trim)
    b.box(-1.2, 0, 1.2, 3.6, DARK)
    if b.roof:
        b.roof_shape(-w / 2 - 0.4, w / 2 + 0.4, tall, tall + 3.0, b.roof, inset=4.0)


@painter("apartment", depth=10, height=16, half=11.5)
def _apartment(b, seed, side):
    walls = b.walls or (PAINT["tan"], PAINT["brick"], PAINT["grey"])[seed % 3]
    floors = b.floors or 4
    tall = floors * 3.4 + 1.4
    b.box(-11, 0, 11, tall, walls)
    b.box(10, 0, 11, tall, shade(walls, 0.26))
    b.box(-11, tall - 0.6, 11, tall + 0.2, lighten(walls, 0.4))
    for storey in range(floors):
        b.windows(-10, 10, 1.6 + storey * 3.4, 3.6 + storey * 3.4, 2.8)
    b.box(-1.2, 0, 1.2, 2.8, DARK)


@painter("civic", depth=14, height=15, half=19)
def _civic(b, seed, side):
    walls, trim = b.walls or (112, 78, 58), (226, 224, 214)
    floors = b.floors or 3
    tall = floors * 3.6 + 1.2
    b.box(-18, 0, 18, tall, walls)
    b.box(17, 0, 18, tall, shade(walls, 0.28))
    for storey in range(floors):
        y = 1.0 + storey * 3.6
        b.box(-18, y + 2.6, 18, y + 3.6, trim)
        b.windows(-17, 17, y + 0.6, y + 2.4, 2.6, (64, 82, 98))
    for pier in range(-18, 19, 6):
        b.box(pier, 0, pier + 0.8, tall, trim)
    b.boxes(((-18.4, tall - 0.2, 18.4, tall + 1.0, trim), (-3.5, 0, 3.5, 4.2, trim),
             (-2.2, 0, 2.2, 3.0, GLASS), (-24.1, 0, -23.8, tall + 4.0, PAINT["silver"]),
             (-23.8, tall + 2.2, -21.2, tall + 4.0, (176, 44, 52)),
             (-23.8, tall + 3.4, -22.6, tall + 4.0, (44, 58, 120))))


@painter("truck", depth=2.5, height=2.4, half=3.8)
def _truck(b, seed, side):
    """Old stake-bed farm truck parked side-on with nose facing the road."""
    body = b.walls or b.roof or PAINT["rusty"]
    dark, wood, tyre = shade(body, 0.45), (112, 86, 62), (32, 32, 34)
    for axle in (-2.3, 1.9):
        b.disc(axle * side, 0.42, 0.5, 0.42, tyre)
        b.disc(axle * side, 0.42, 0.18, 0.15, dark)
    stake, rust = shade(wood, 0.2), shade(body, 0.3, (120, 62, 34))
    b.boxes(((-3.2, 0.62, 3.4, 0.82, (44, 40, 38)), (-3.3, 0.82, -1.75, 1.62, body),
             (-3.3, 1.52, -1.75, 1.66, shade(body, 0.2)), (-3.45, 0.78, -3.25, 1.6, (88, 84, 78)),
             (-3.3, 1.3, -3.1, 1.48, (214, 206, 176)), (-3.05, 0.86, -1.6, 1.06, dark),
             (-1.8, 0.82, -0.25, 2.2, body), (-1.86, 2.12, -0.2, 2.32, shade(body, 0.25)),
             (-1.55, 1.45, -0.55, 1.98, GLASS), (-0.72, 1.22, -0.5, 1.3, dark),
             (-0.15, 0.86, 3.5, 1.06, wood)), mirror=side)
    for post in (-0.12, 1.1, 2.3, 3.38):
        b.boxes(((post, 1.06, post + 0.14, 1.95, stake),), mirror=side)
    b.boxes(((-0.15, 1.36, 3.5, 1.46, wood), (-0.15, 1.82, 3.5, 1.95, wood)), mirror=side)
    for n in range(3):
        at = -3.1 + (hash2(seed, n) % 26) / 10.0
        b.boxes(((at, 1.0 + (n % 2) * 0.35, at + 0.35, 1.25 + (n % 2) * 0.35, rust),), mirror=side)
    b.boxes(((-3.6, 0.0, 3.7, 0.22, (98, 120, 70)),), mirror=side)


@painter("flagpole", depth=0.5, height=8, half=1.8)
def _flagpole(b, seed, side):
    b.box(-0.07, 0, 0.07, 7.6, (206, 208, 210))
    b.disc(0, 7.7, 0.12, 0.12, (214, 176, 80))
    stripes = 7 if b.m >= 12 else 5 if b.m >= 6 else 3
    red_white = ((178, 34, 52), (238, 236, 230))
    for k in range(6):
        x0 = 0.07 + k * 0.27
        top = 7.5 + 0.05 * math.sin(b.spin * 2.4 - k * 0.9) - 0.02 * k
        for s in range(stripes):
            b.boxes(((x0, top - (s + 1) * 1.05 / stripes, x0 + 0.27, top - s * 1.05 / stripes, red_white[s % 2]),),
                    mirror=side)
        if k < 3:
            b.boxes(((x0, top - 0.6, x0 + 0.27, top, (44, 56, 112)),), mirror=side)
            if b.m >= 8:
                b.disc(side * (x0 + 0.13), top - 0.3, 0.03, 0.03, (238, 236, 230))


@painter("vehicles", depth=2.5, height=2.0, half=17)
def _vehicles(b, seed, side):
    tones = ((176, 44, 40), (226, 226, 220), (216, 184, 70), (54, 92, 98),
             (150, 98, 66), (110, 40, 46), (206, 112, 54), (60, 62, 70))
    count = {"small": 4, "medium": 6, "large": 9, "huge": 9}.get(b.size, 6)
    for k in range(count):
        x = (k - (count - 1) / 2) * 3.7
        paint = b.walls if b.walls and k % 2 == 0 else tones[(seed + 3 * k) % len(tones)]
        top = 1.85 if hash2(seed, k) % 3 == 0 else 1.5
        b.boxes(((x - 0.95, 0.0, x - 0.6, 0.42, (28, 28, 30)), (x + 0.6, 0.0, x + 0.95, 0.42, (28, 28, 30)),
                 (x - 0.98, 0.32, x + 0.98, 0.98, paint), (x - 0.98, 0.32, x + 0.98, 0.44, (150, 150, 146)),
                 (x - 0.82, 0.98, x + 0.82, top, shade(paint, 0.12)),
                 (x - 0.6, 1.06, x + 0.6, top - 0.22, (54, 66, 78)),
                 (x - 0.82, 0.62, x - 0.58, 0.78, (220, 214, 186)),
                 (x + 0.58, 0.62, x + 0.82, 0.78, (220, 214, 186))))
    b.box(-(count * 1.85 + 0.6), 0.0, count * 1.85 + 0.6, 0.18, (98, 120, 70))


@painter("parking", depth=4, height=17, half=21)
def _parking(b, seed, side):
    walls = b.walls or (188, 182, 168)
    floors = b.floors or 4
    tall = floors * 3.1 + 1.2
    lit, pier_c = lighten(walls, 0.35), shade(walls, 0.12)
    b.box(-20, 0, 20, tall, (44, 46, 52))
    for deck in range(floors + 1):
        b.box(-20, deck * 3.1, 20, deck * 3.1 + 1.25, walls)
        b.box(-20, deck * 3.1 + 1.1, 20, deck * 3.1 + 1.25, lit)
    for pier in range(-20, 21, 8):
        b.box(pier - 0.35, 0, pier + 0.35, tall, pier_c)
    if b.m > 1.2:
        for deck in range(floors):
            for car in range(-17, 17, 6):
                if hash2(car + seed, deck) % 3:
                    b.box(car, deck * 3.1 + 1.25, car + 2.6, deck * 3.1 + 1.9, CAR_TONES[hash2(car, deck + seed) % 4])
    b.box(side * 16.0 - 3.0, 0, side * 16.0 + 3.0, tall + 2.2, shade(walls, 0.08))
    b.windows(side * 16.0 - 2.0, side * 16.0 + 2.0, 2.0, tall + 1.0, 4.0)
    b.box(-3.0, 0, 3.0, 2.6, (30, 32, 38))


@painter("pylon", depth=6, height=32, half=7)
def _pylon(b, seed, side):
    steel = (124, 130, 140)
    if b.m < 0.9:
        for x0, y0, x1, y1 in ((-3.6, 0, 0, 13), (3.6, 0, 0, 13), (0, 12, 0, 31),
                               (-7.0, 20.5, 7.0, 20.5), (-5.2, 25, 5.2, 25), (-3.6, 29, 3.6, 29)):
            b.line(x0, y0, x1, y1, steel)
        return
    for x0, y0, x1, y1 in ((-3.5, 0, -0.8, 22), (3.5, 0, 0.8, 22), (-0.8, 22, 0, 32), (0.8, 22, 0, 32)):
        b.line(x0, y0, x1, y1, steel)
    for y, arm in ((21, 7.0), (25, 5.5), (29, 4.0)):
        b.line(-arm, y + 0.4, arm, y + 0.4, steel)
        b.line(-arm, y + 0.4, -0.6, y + 1.8, steel)
        b.line(arm, y + 0.4, 0.6, y + 1.8, steel)
        for end in (-arm, arm):
            b.box(end - 0.15, y - 1.1, end + 0.15, y + 0.4, (176, 196, 200))
    for lo, hi, wide, narrow in ((0, 7, 3.5, 2.6), (7, 14, 2.6, 1.8), (14, 22, 1.8, 0.8)):
        b.line(-wide, lo, narrow, hi, steel)
        b.line(wide, lo, -narrow, hi, steel)


@painter("turbine", depth=0, height=125, half=42)
def _turbine(b, seed, side):
    white, dim = (240, 242, 240), (190, 198, 204)
    b.roof_shape(-1.6, 1.6, 0, 82, white, inset=0.7)
    # Right-side mast shading tapers flush with the main tower (+1.6 -> +0.9).
    b.roof_shape(0.2, 1.6, 0, 82, dim, inset=0.0, inset_r=0.7)
    b.box(-2.4, 81, 2.4, 84, white)
    for blade in range(3):
        angle = b.spin * 0.9 + seed + blade * math.tau / 3
        sx, cy = math.sin(angle), math.cos(angle)
        b.line(0, 82.5, 42 * sx, 82.5 + 42 * cy, white)
        if b.m > 0.25:
            b.line(0.6, 82.5, 0.6 + 40 * sx, 82.5 + 40 * cy, dim)
    b.disc(0, 82.5, 1.2, 1.2, dim)


@painter("substation", depth=8, height=9, half=22)
def _substation(b, seed, side):
    steel, dark, porc, fence = b.walls or (150, 154, 160), (96, 100, 106), (196, 112, 70), (176, 180, 184)
    bays = {"huge": 5, "large": 4, "medium": 2}.get(b.size, 2)
    half = bays * 4.0
    for n in range(bays + 1):
        x = -half + n * 8.0
        b.box(x - 0.25, 0, x + 0.25, 9.0, steel)
        b.line(x - 1.2, 0, x, 9.0, steel)
    b.box(-half - 0.3, 8.6, half + 0.3, 9.0, steel)
    b.box(-half, 6.0, half, 6.2, shade(steel, 0.2))
    fin_c, switch_c = shade(dark, 0.3, (40, 42, 46)), shade(steel, 0.15)
    for n in range(bays):
        x = -half + n * 8.0 + 4.0
        b.box(x - 0.15, 6.2, x + 0.15, 8.6, porc)
        if (n + seed) % 2 == 0:
            b.box(x - 2.2, 0, x + 2.2, 3.4, dark)
            for fin in (-1.6, -0.6, 0.4, 1.4):
                b.box(x + fin, 0.4, x + fin + 0.3, 3.0, fin_c)
            b.box(x - 0.8, 3.4, x - 0.4, 4.4, porc)
            b.box(x + 0.4, 3.4, x + 0.8, 4.4, porc)
        else:
            b.box(x - 1.0, 0, x + 1.0, 2.2, switch_c)
    b.box(-half - 2.0, 2.3, half + 2.0, 2.5, fence)
    for x in range(int(-half - 2), int(half + 3), 3):
        b.box(x - 0.1, 0, x + 0.1, 2.5, fence)


@painter("cemetery", depth=6, height=3, half=10)
def _cemetery(b, seed, side):
    for n in range(9):
        x = -9 + (n * 37 + seed) % 18
        back = ((n * 13 + seed) % 5) * 0.25
        b.box(x, back, x + 0.7, back + 1.0 + (n % 3) * 0.2, (206, 204, 196) if n % 3 else (150, 150, 148))
    draw_tree(b.pb, b.x + 7 * b.m, b.base, b.m, "pine", seed, b.level, b.sun_left)


@painter("stone")
def _stone(b, seed, side):
    b.box(-0.35, 0, 0.35, 0.9 + (seed % 3) * 0.25, (208, 206, 198) if seed % 3 else (152, 152, 150))


@painter("bench", depth=0.5, height=1.0, half=1.2)
def _bench(b, seed, side):
    if seed == 1:
        # Black curved welded wire-mesh campus bench (Centennial Mall & Stadium Mall).
        iron, mesh, hi = (28, 32, 38), (52, 58, 66), (76, 82, 90)
        b.boxes(((-1.05, 0.0, -0.90, 0.48, iron), (0.90, 0.0, 1.05, 0.48, iron),
                 (-1.12, 0.38, 1.12, 0.54, iron), (-1.06, 0.42, 1.06, 0.50, mesh),
                 (-1.10, 0.54, 1.10, 0.92, iron), (-1.04, 0.58, 1.04, 0.86, mesh),
                 (-1.14, 0.46, -1.00, 0.70, hi), (1.00, 0.46, 1.14, 0.70, hi),
                 (-0.08, 0.48, 0.08, 0.90, iron)))
        return
    wood, wood_dk, iron = (146, 98, 62), (112, 72, 44), (38, 40, 46)
    b.boxes(((-1.05, 0.0, -0.88, 0.48, iron), (0.88, 0.0, 1.05, 0.48, iron),
             (-1.12, 0.42, 1.12, 0.56, wood), (-1.12, 0.36, 1.12, 0.43, wood_dk),
             (-1.10, 0.62, 1.10, 0.88, wood), (-1.10, 0.84, 1.10, 0.90, wood_dk),
             (-1.08, 0.48, -0.96, 0.92, iron), (0.96, 0.48, 1.08, 0.92, iron)))


@painter("bike_rack", depth=0.5, height=1.2, half=2.2)
def _bike_rack(b, seed, side):
    """Row of black inverted-U campus bike racks with parked bicycles."""
    pad, iron, tire = (176, 172, 164), (32, 36, 42), (26, 28, 32)
    frames = ((190, 48, 44), (44, 102, 176), (222, 178, 46), (48, 134, 82), (218, 220, 222))
    b.box(-2.1, 0.0, 2.1, 0.10, pad)
    for k in range(5):
        rx = -1.6 + k * 0.8
        b.boxes(((rx - 0.22, 0.08, rx - 0.14, 0.82, iron), (rx + 0.14, 0.08, rx + 0.22, 0.82, iron),
                 (rx - 0.22, 0.74, rx + 0.22, 0.84, iron)))
        if (seed + k) % 2 == 0:
            col = frames[(seed + k * 3) % len(frames)]
            b.disc(rx - 0.12, 0.34, 0.28, 0.28, tire)
            b.disc(rx + 0.18, 0.34, 0.26, 0.26, tire)
            b.line(rx - 0.12, 0.36, rx + 0.18, 0.78, col)
            b.line(rx - 0.12, 0.72, rx + 0.18, 0.74, col)
            b.box(rx - 0.22, 0.78, rx - 0.04, 0.88, tire)


@painter("planter", depth=0.6, height=1.7, half=1.8)
def _planter(b, seed, side):
    """Campus landscape accents: limestone urn planter (0), mulched shrub/flower bed (1), trash bin + shrub (2)."""
    kind = seed % 3
    if kind == 0:
        stone, stone_lt, stone_dk = (212, 206, 190), (232, 226, 210), (174, 168, 152)
        b.boxes(((-0.78, 0.0, 0.78, 0.18, stone_dk), (-0.66, 0.18, 0.66, 0.96, stone),
                 (-0.72, 0.88, 0.72, 1.02, stone_lt), (-0.42, 1.02, 0.42, 1.18, stone_dk)))
        b.roof_shape(-0.74, 0.74, 1.18, 1.44, stone_lt, inset=-0.12)
        b.disc(0.0, 1.50, 0.74, 0.30, (54, 108, 46))
        for dx, dy, tone in ((-0.38, 1.56, (224, 72, 134)), (0.0, 1.62, (242, 114, 164)),
                             (0.36, 1.54, (214, 58, 118)), (-0.18, 1.50, (240, 184, 58))):
            b.disc(dx, dy, 0.22, 0.18, tone)
    elif kind == 1:
        mulch, leaf_dk, leaf_lt = (86, 60, 42), (44, 96, 40), (74, 134, 56)
        b.box(-1.6, 0.0, 1.6, 0.20, mulch)
        for dx, r, h in ((-0.95, 0.62, 0.66), (0.0, 0.74, 0.78), (0.95, 0.58, 0.62)):
            b.disc(dx, 0.16 + h * 0.5, r, h * 0.52, leaf_dk)
            b.disc(dx - 0.12, 0.22 + h * 0.55, r * 0.72, h * 0.36, leaf_lt)
        bloom = (206, 224, 118) if (seed >> 2) % 3 == 0 else (232, 92, 144) if (seed >> 2) % 3 == 1 else (238, 178, 42)
        for dx, dy in ((-1.05, 0.64), (-0.45, 0.78), (0.12, 0.84), (0.72, 0.68), (1.12, 0.56)):
            b.disc(dx, dy, 0.15, 0.13, bloom)
    else:
        # Black hooded campus trash receptacle beside a compact clipped boxwood.
        bin_c, bin_hi, trim = (30, 34, 40), (54, 58, 66), (48, 96, 56)
        b.boxes(((-0.34, 0.0, 0.34, 0.92, bin_c), (-0.28, 0.10, -0.14, 0.86, bin_hi),
                 (-0.38, 0.88, 0.38, 1.12, bin_hi), (-0.22, 0.92, 0.22, 1.04, (16, 18, 22)),
                 (-0.32, 0.52, 0.32, 0.62, trim)))
        b.disc(side * 0.88, 0.38, 0.56, 0.42, (46, 98, 42))
        b.disc(side * 0.82, 0.48, 0.38, 0.26, (76, 134, 58))


@painter("pier", depth=0.8, height=4.2, half=1.6)
def _pier(b, seed, side):
    """Indiana limestone campus gateway piers: '97 pillar (0), Purdue Mall acorn pier (1), Gateway arch pier (2)."""
    stone, cap, dark = (208, 200, 182), (228, 222, 206), (156, 148, 134)
    if seed == 1:
        b.boxes(((-0.62, 0.0, 0.62, 0.24, dark), (-0.52, 0.24, 0.52, 1.38, stone),
                 (-0.58, 1.32, 0.58, 1.50, cap), (-0.18, 0.70, 0.18, 0.96, (238, 232, 206))))
        b.disc(0.0, 1.72, 0.34, 0.30, cap)
        return
    if seed == 2:
        # Tall stepped buff Indiana limestone pier topped with bronze lantern (Gateway to the Future).
        b.boxes(((-0.96, 0.0, 0.96, 0.65, dark), (-0.82, 0.65, 0.82, 5.4, stone),
                 (0.42, 0.65, 0.82, 5.4, dark), (-0.92, 5.25, 0.92, 5.65, cap),
                 (-0.52, 5.65, 0.52, 6.75, (250, 236, 182)),
                 (-0.56, 5.65, -0.44, 6.75, (38, 40, 44)), (0.44, 5.65, 0.56, 6.75, (38, 40, 44)),
                 (-0.62, 6.70, 0.62, 6.92, (38, 40, 44)), (-0.32, 6.92, 0.32, 7.18, (38, 40, 44))))
        return
    # Class of 1897 limestone entry pier + adjacent low limestone wall & wrought-iron fence wing.
    b.boxes(((-0.78, 0.0, 0.78, 0.32, dark), (-0.64, 0.32, 0.64, 2.75, stone),
             (0.32, 0.32, 0.64, 2.75, dark), (-0.78, 2.70, 0.78, 3.18, cap),
             (-0.32, 2.15, 0.32, 2.48, (112, 82, 46))))
    wx0, wx1 = (0.72, 2.5) if side > 0 else (-2.5, -0.72)
    b.box(wx0, 0.0, wx1, 0.95, stone)
    b.box(wx0, 0.88, wx1, 1.02, cap)
    b.box(wx0, 1.72, wx1, 1.80, (30, 34, 38))
    for k in range(5):
        px = wx0 + 0.18 + k * 0.36
        b.box(px - 0.04, 1.02, px + 0.04, 1.88, (30, 34, 38))


@painter("lamp")
def _lamp(b, seed, side):
    if seed in (1, 2):
        # Upright campus lantern post (black cast-iron column with warm glowing glass lantern top).
        iron, glow, cap = (34, 38, 44), (252, 238, 184), (26, 30, 36)
        b.boxes(((-0.22, 0.0, 0.22, 0.65, iron), (-0.11, 0.65, 0.11, 4.45, iron),
                 (-0.30, 4.40, 0.30, 4.58, cap), (-0.24, 4.58, 0.24, 5.26, glow),
                 (-0.26, 4.58, -0.18, 5.26, cap), (0.18, 4.58, 0.26, 5.26, cap),
                 (-0.32, 5.24, 0.32, 5.42, cap), (-0.16, 5.42, 0.16, 5.62, cap),
                 (-0.06, 5.62, 0.06, 5.80, cap)))
        if seed == 2:
            # Iconic Purdue twin overflowing magenta-pink petunia hanging baskets on dual iron brackets.
            b.boxes(((-0.74, 3.62, 0.74, 3.74, cap), (-0.66, 3.35, -0.56, 3.66, cap),
                     (0.56, 3.35, 0.66, 3.66, cap)))
            for bx in (-0.60, 0.60):
                b.disc(bx, 3.08, 0.44, 0.34, (48, 96, 42))
                b.disc(bx, 3.16, 0.52, 0.40, (206, 52, 128))
                b.disc(bx - 0.12, 3.24, 0.32, 0.24, (238, 108, 174))
                b.disc(bx + 0.14, 3.04, 0.26, 0.22, (164, 34, 96))
        return
    # Arm reaches towards the carriageway (-side) where the luminaire hangs.
    pole = (48, 50, 56)
    b.box(-0.12, 0, 0.12, 5.6, pole)
    b.box(-1.0 if side > 0 else -0.12, 5.4, 0.12 if side > 0 else 1.0, 5.7, pole)
    b.disc(-side * 0.9, 5.3, 0.3, 0.3, (252, 236, 170))


@painter("cow")
def _cow(b, seed, side):
    hide = ((34, 32, 34), (122, 78, 52), (228, 224, 214))[seed % 3]
    b.boxes(((-0.95, 0.65, 0.95, 1.45, hide), (-0.8, 0, -0.6, 0.7, hide), (0.6, 0, 0.8, 0.7, hide)))
    b.boxes(((0.8, 0.9, 1.5, 1.5, hide),), mirror=side)


@painter("car")
def _car(b, seed, side):
    paint = CAR_PAINT[seed % len(CAR_PAINT)]
    b.boxes(((-1.0, 0.25, 1.0, 1.0, paint), (-0.85, 1.0, 0.85, 1.55, (44, 56, 70)),
             (-0.9, 1.5, 0.9, 1.65, shade(paint, 0.2)), (-0.95, 0, -0.55, 0.3, (24, 24, 28)),
             (0.55, 0, 0.95, 0.3, (24, 24, 28)), (-0.9, 0.6, -0.6, 0.8, (210, 60, 50)),
             (0.6, 0.6, 0.9, 0.8, (210, 60, 50))))


@painter("sign")
def _sign(b, seed, side):
    """seed 0: street-name blade, 1: town board, 2: creek marker, 3: park board."""
    post = (150, 152, 156)
    if seed in (1, 3):
        plate = (26, 98, 60) if seed == 1 else (112, 74, 46)
        b.boxes(((-1.2, 0, -1.0, 2.9, post), (1.0, 0, 1.2, 2.9, post),
                 (-1.5, 1.6, 1.5, 3.0, plate), (-1.5, 2.9, 1.5, 3.0, lighten(plate, 0.6))))
    else:
        b.boxes(((-0.07, 0, 0.07, 3.2, post), (-0.9, 2.8, 0.9, 3.3, (28, 104, 64))))


def _nothing(b, seed, side):
    pass


for _name in ("bridge", "pool", "fence", "other", "pond"):
    painter(_name)(_nothing)
