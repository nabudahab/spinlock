"""Behind-the-rider HD terminal world (half-block 3D + quadrant minimap + Zwift HUD) and ASCII fallback."""
from bisect import bisect_left
from functools import lru_cache
import math
import os
import shutil
import sys

from .sprites import draw_tree, hash2
from .world import World, haze_level

# Atmospheric Watopia / alpine morning palette.
SKY_ZENITH = (16, 46, 118)
SKY_MID = (52, 122, 204)
SKY_HORIZON = (168, 212, 238)
SUN_GLOW = (255, 224, 152)
SUN_CORE = (255, 252, 224)

PANEL = (13, 17, 26)
PANEL_ALT = (20, 26, 40)
BORDER = (62, 78, 108)
INK = (240, 244, 252)
DIM = (134, 148, 172)
ORANGE = (252, 108, 28)
GOLD = (252, 206, 68)
CYAN = (88, 214, 246)
CORAL = (255, 92, 114)
MINT = (124, 224, 148)

ZONES = (
    (0.60, (132, 146, 168), "Z1 REC"),
    (0.76, (62, 156, 246), "Z2 END"),
    (0.90, (70, 206, 106), "Z3 TMP"),
    (1.05, (248, 206, 56), "Z4 THR"),
    (1.19, (252, 132, 40), "Z5 VO2"),
    (9.00, (240, 64, 72), "Z6 ANA"),
)
GRADES = (
    (-0.02, (62, 168, 238)),
    (0.01, (72, 196, 110)),
    (0.03, (170, 208, 62)),
    (0.05, (246, 204, 52)),
    (0.07, (250, 134, 38)),
    (9.00, (238, 62, 68)),
)

# Chunky half-block 3-row LED numerals (4-col wide / 3-col narrow) and pure ASCII fallback.
HD_DIGITS_WIDE = {
    "0": ("▄▀▀▄", "█  █", "▀▄▄▀"), "1": (" ▄█ ", "  █ ", " ▄█▄"),
    "2": ("▀▀▀█", "▄▀▀▀", "█▄▄▄"), "3": ("▀▀▀█", " ▀▀█", "▄▄▄█"),
    "4": ("█  █", "▀▀▀▀", "   █"), "5": ("█▀▀▀", "▀▀▀▄", "▄▄▄█"),
    "6": ("█▀▀▀", "█▀▀▄", "▀▄▄▀"), "7": ("▀▀▀█", "  █ ", " █  "),
    "8": ("▄▀▀▄", "▄▀▀▄", "▀▄▄▀"), "9": ("▄▀▀▄", "▀▄▄█", "▄▄▄▀"),
    "-": ("    ", "▀▀▀▀", "    "),
}
HD_DIGITS_NARROW = {
    "0": ("▄▀▄", "█ █", "▀▄▀"), "1": ("▄█ ", " █ ", "▄█▄"),
    "2": ("▀▀█", "▄▀▀", "█▄▄"), "3": ("▀▀█", " ▀█", "▄▄█"),
    "4": ("█ █", "▀▀█", "  █"), "5": ("█▀▀", "▀▀▄", "▄▄█"),
    "6": ("█▀▀", "█▀▄", "▀▄▀"), "7": ("▀▀█", " █ ", " █ "),
    "8": ("▄▀▄", "▄▀▄", "▀▄▀"), "9": ("▄▀▄", "▀▄█", "▄▄▀"),
    "-": ("   ", "▀▀▀", "   "),
}
ASCII_DIGITS = {
    "0": (" __ ", "|  |", "|__|"), "1": ("  . ", " /| ", "  | "),
    "2": (" __ ", " __|", "|__ "), "3": (" __ ", " __|", " __|"),
    "4": ("    ", "|__|", "   |"), "5": (" __ ", "|__ ", " __|"),
    "6": (" __ ", "|__ ", "|__|"), "7": (" __ ", "   /", "  / "),
    "8": (" __ ", "|__|", "|__|"), "9": (" __ ", "|__|", " __|"),
    "-": ("    ", " __ ", "    "),
}

# Deterministic AI virtual pacer cyclists: (name, start_offset_m, speed_mps, jersey_rgb).
PACERS = (
    ("Tanner", 475.0, 3.0, (56, 178, 248)),
    ("C. Pace", 1180.0, 5.2, (238, 76, 152)),
    ("M. Tempo", 2420.0, 6.4, (66, 214, 152)),
    ("K. Climb", 3850.0, 4.6, (176, 118, 250)),
    ("J. Sprint", 5100.0, 8.2, (248, 198, 54)),
)

BLOCKS = " ▁▂▃▄▅▆▇█"
# 2x2 sub-pixel quadrant blocks (bit0=TL, bit1=TR, bit2=BL, bit3=BR), universal in monospace fonts.
QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"

# Upper-body rear-view hero cyclist sprite (11 cols: dx=-5..+5, rows dy=-17..-7).
_HERO_ART = (
    "    TTT    ",  # -17 helmet crown
    "   MTTTM   ",  # -16 helmet shell
    "   MVMVM   ",  # -15 helmet vents
    "   DHNJD   ",  # -14 jersey collar
    " DDHHJJJDD ",  # -13 shoulders
    " LDBWWWBDS ",  # -12 WorldTour stripe & arms
    "gLDHHJJJDSg",  # -11 drop bars, arms & jersey
    "fk DEJED kf",  # -10 gloves & rear pockets
    "   bhhhb   ",  # -9  aero bib shorts
    "   bhhhb   ",  # -8  aero bib shorts
    "   bbhbb   ",  # -7  saddle & upper thighs
)

ASCII_COVER = {"field": "/", "grass": ".", "woods": "^", "water": "~", "shops": "=", "campus": ".", "town": "_"}
ASCII_LANDMARKS = {
    "house": "/^\\", "farmhouse": "/^\\", "barn": "/#\\", "pole_barn": "[__]", "grain_bin": "(#)",
    "silo": "|#|", "grain_elevator": "|#|#|", "church": "+^", "school": "[S]", "store": "[_]",
    "hall": "[#]", "apartment": "[#]", "courthouse": "_(_)_", "water_tower": "(O)",
    "cell_tower": "|", "turbine": "\\|/", "restaurant": "=[#]=", "gas_station": "[G]",
    "theatre": "[T]", "stadium": "[===]", "tower": "/^\\",
}
_WORKOUT_CACHE = None  # 1-entry cache for static workout interval chart bars


def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def clean(text):
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))


def _val(number):
    return "--" if number is None else str(round(number))


def _is_bright(rgb):
    return (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114) > 155000


def _mix(a, b, t):
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    return (int(a[0] + (b[0] - a[0]) * t + 0.5),
            int(a[1] + (b[1] - a[1]) * t + 0.5),
            int(a[2] + (b[2] - a[2]) * t + 0.5))


def _pick_zone(ratio):
    for limit, color, tag in ZONES:
        if ratio < limit:
            return color, tag
    return ZONES[-1][1], ZONES[-1][2]


def _pick_grade(value):
    for limit, color in GRADES:
        if value < limit:
            return color
    return GRADES[-1][1]


@lru_cache(maxsize=512)
def _sgr(rgb, base, mode):
    """Format one ANSI SGR foreground (base=30) or background (base=40) colour code."""
    if rgb is None:
        return str(base + 9)
    if mode == "256":
        r, g, b = round(rgb[0] / 51), round(rgb[1] / 51), round(rgb[2] / 51)
        return f"{base + 8};5;{16 + 36 * r + 6 * g + b}"
    return f"{base + 8};2;{rgb[0]};{rgb[1]};{rgb[2]}"


class Canvas:
    """Character cells with optional 24-bit RGB foreground and background."""
    __slots__ = ("w", "h", "ch", "fg", "bg")

    def __init__(self, width, height):
        self.w, self.h = width, height
        self.ch = [[" "] * width for _ in range(height)]
        self.fg = [[None] * width for _ in range(height)]
        self.bg = [[None] * width for _ in range(height)]

    def set(self, x, y, char=None, fg=None, bg=None):
        if 0 <= x < self.w and 0 <= y < self.h:
            if char is not None:
                self.ch[y][x] = char
                self.fg[y][x] = fg
            if bg is not None:
                self.bg[y][x] = bg

    def get_bg(self, x, y):
        return self.bg[y][x] if (0 <= x < self.w and 0 <= y < self.h) else None

    def put(self, x, y, text, fg=None, bg=None, solid=False):
        for i, char in enumerate(text):
            if solid or char != " ":
                self.set(x + i, y, char, fg, bg)

    def glass_box(self, x, y, w, h, pb=None, top_row=1, fill=PANEL, border=BORDER, accent=None, alpha=0.86):
        """Draw a rounded Unicode card with translucent glass fill and drop shadow over the pixel buffer."""
        if w < 2 or h < 2:
            return
        if pb is not None:
            for row in range(1, h + 1):
                for col in range(1, w + 1):
                    if row < h and col < w:
                        continue
                    sx, sy = x + col, y + row - top_row
                    if 0 <= sx < pb.w and 0 <= sy * 2 + 1 < pb.h:
                        pb.blend_px(sx, sy * 2, (4, 6, 12), 0.45)
                        pb.blend_px(sx, sy * 2 + 1, (4, 6, 12), 0.45)
        for row in range(h):
            yy = y + row
            py = (yy - top_row) * 2
            has_pb = pb is not None and 0 <= py and py + 1 < pb.h
            for col in range(w):
                xx = x + col
                bg = _mix(_mix(pb.px[py][xx], pb.px[py + 1][xx], 0.5), fill, alpha) if (has_pb and 0 <= xx < pb.w) else fill
                if row == 0:
                    ch, fg = ("╭" if col == 0 else "╮" if col == w - 1 else "─"), (accent if accent and col == 0 else border)
                elif row == h - 1:
                    ch, fg = ("╰" if col == 0 else "╯" if col == w - 1 else "─"), (accent if accent and col == 0 else border)
                elif col == 0:
                    ch, fg = ("┃" if accent else "│"), (accent or border)
                elif col == w - 1:
                    ch, fg = "│", border
                else:
                    ch, fg = " ", None
                self.set(xx, yy, ch, fg, bg)

    def text(self, color):
        rows = []
        for chars, fgs, bgs in zip(self.ch, self.fg, self.bg):
            if not color:
                rows.append("".join(chars).rstrip())
                continue
            out = []
            last_fg = last_bg = _UNSET
            for char, fg, bg in zip(chars, fgs, bgs):
                eff_fg = last_fg if (char == " " and last_fg is not _UNSET) else (None if char == " " else fg)
                fg_changed = eff_fg != last_fg
                bg_changed = bg != last_bg
                if fg_changed and bg_changed:
                    out.append(f"\x1b[{_sgr(eff_fg, 30, color)};{_sgr(bg, 40, color)}m")
                    last_fg, last_bg = eff_fg, bg
                elif fg_changed:
                    out.append(f"\x1b[{_sgr(eff_fg, 30, color)}m")
                    last_fg = eff_fg
                elif bg_changed:
                    out.append(f"\x1b[{_sgr(bg, 40, color)}m")
                    last_bg = bg
                out.append(char)
            rows.append("".join(out) + "\x1b[0m")
        return "\n".join(rows)


_UNSET = object()


class PixelBuffer:
    """2x-vertical square-pixel RGB framebuffer rendered to half-block ('▀') terminal cells."""
    __slots__ = ("w", "rows", "h", "clip_bottom", "px")

    def __init__(self, width, rows):
        self.w = width
        self.rows = rows
        self.h = rows * 2
        self.clip_bottom = self.h
        self.px = [[SKY_MID] * width for _ in range(self.h)]

    def set_px(self, x, y, rgb):
        if 0 <= x < self.w and 0 <= y < self.clip_bottom:
            self.px[y][x] = rgb

    def blend_px(self, x, y, rgb, alpha):
        if 0 <= x < self.w and 0 <= y < self.clip_bottom:
            self.px[y][x] = _mix(self.px[y][x], rgb, alpha)

    def fill_ellipse(self, cx, cy, rx, ry, rgb, alpha=1.0):
        if rx <= 0 or ry <= 0:
            return
        x0, x1 = max(0, int(cx - rx)), min(self.w - 1, int(cx + rx + 1))
        y0, y1 = max(0, int(cy - ry)), min(self.clip_bottom - 1, int(cy + ry + 1))
        inv_rx, inv_ry = 1.0 / rx, 1.0 / ry
        px = self.px
        for y in range(y0, y1 + 1):
            dy = (y - cy) * inv_ry
            dy2 = dy * dy
            if dy2 > 1.0:
                continue
            row = px[y]
            for x in range(x0, x1 + 1):
                dx = (x - cx) * inv_rx
                d2 = dx * dx + dy2
                if d2 <= 1.0:
                    row[x] = rgb if alpha >= 0.99 else _mix(row[x], rgb, alpha * min(1.0, (1.0 - d2) * 2.5))

    def blit(self, canvas, top_row):
        limit = min(self.w, canvas.w)
        for r in range(self.rows):
            cy = top_row + r
            if cy >= canvas.h:
                break
            top_line, bot_line = self.px[r * 2], self.px[r * 2 + 1]
            ch_row, fg_row, bg_row = canvas.ch[cy], canvas.fg[cy], canvas.bg[cy]
            for x in range(limit):
                tcol, bcol = top_line[x], bot_line[x]
                if tcol == bcol:
                    ch_row[x], fg_row[x], bg_row[x] = " ", None, bcol
                else:
                    ch_row[x], fg_row[x], bg_row[x] = "▀", tcol, bcol


class _RoadView:
    """Project the measured road profile onto screen rows, nearest ground first (crest-occluded)."""
    __slots__ = ("route", "distance", "height", "level", "elevation", "depths", "top")
    near = 10.0
    far = 360.0

    def __init__(self, route, distance, height):
        self.route = route
        self.distance = distance
        self.height = height
        self.level = 0.44 * (height - 1)
        self.elevation = route.at(distance).elevation
        self.depths = [0.0]
        ahead, prev_t, prev_y = 0.0, 1.0, height - 1

        # March forward from the camera: the first surface reaching each row hides lower road behind crests.
        while ahead < self.far:
            ahead = min(self.far, ahead + min(8.0, 0.10 * (self.near + ahead)))
            t, y = self.project(ahead)
            row = height - 1 - len(self.depths)
            while row >= 0 and row >= y:
                f = (prev_y - row) / (prev_y - y) if prev_y != y else 1.0
                row_t = max(1e-6, prev_t + f * (t - prev_t))
                self.depths.append(self.near * (1 / row_t - 1))
                row -= 1
            prev_t, prev_y = t, y
        self.top = height - len(self.depths)

    def project(self, ahead):
        t = self.near / (self.near + ahead)
        sample = min(ahead, self.far)
        rise = self.route.at(self.distance + sample).elevation - self.elevation
        # Exaggerate slope for low-res terminal rows; tanh keeps sky and foreground road on screen.
        grade = rise / sample if sample else 0.0
        lift = self.height * 0.36 * math.tanh(9.0 * grade)
        return t, (self.level - lift) * (1 - t) + (self.height - 1) * t

    def rows(self):
        near = self.near
        for y, ahead in enumerate(reversed(self.depths), self.top):
            yield y, near / (near + ahead), ahead

    def clip_bottom(self, ahead):
        # Allow the sprite's contact pixel, then clip anything hidden behind an intervening crest.
        return min(self.height, self.height + 1 - bisect_left(self.depths, ahead))


def _place(route, distance):
    """Latitude and longitude of a point of the lap; inside a ground plan, of the plan's centre line."""
    plan = route.scenery.plan if route.scenery else None
    if plan and plan.start <= distance % route.length < plan.end:
        return plan.place(distance % route.length)
    point = route.at(distance)
    return point.lat, point.lon


def _heading(route, distance):
    (a_lat, a_lon), (b_lat, b_lon) = _place(route, distance - 15), _place(route, distance + 25)
    return math.atan2((b_lon - a_lon) * math.cos(math.radians(a_lat)), b_lat - a_lat)


def _draw_pixel_cyclist(pb, cx, base_y, scale, jersey, phase, blink=False, sway=0):
    """Draw a sculpted rear-view pixel-art road cyclist at any perspective scale."""
    cx = int(round(cx)) + sway
    base_y = int(round(base_y))
    if scale < 0.16:
        pb.set_px(cx, base_y, (28, 30, 38))
        pb.set_px(cx, base_y - 1, jersey)
        pb.set_px(cx, base_y - 2, (236, 240, 248))
        return

    if scale < 0.55:
        pb.fill_ellipse(cx, base_y + 0.3, 2.2 * scale / 0.4, 0.8, (14, 16, 22), 0.5)
        h, w = max(4, int(round(scale * 16))), max(1, int(round(scale * 5)))
        leg_h = max(2, h // 3)
        for dy in range(leg_h):
            pb.set_px(cx, base_y - dy, (20, 22, 28))
            if w >= 2 and dy == 1:
                pb.set_px(cx - 1, base_y - dy, (226, 178, 146))
                pb.set_px(cx + 1, base_y - dy, (226, 178, 146))
        torso_top = base_y - int(h * 0.78)
        mid_hi = _mix(jersey, (255, 255, 255), 0.25)
        for py in range(torso_top, base_y - leg_h + 1):
            for dx in range(-w, w + 1):
                pb.set_px(cx + dx, py, mid_hi if dx == 0 else jersey)
        hw = max(0, w - 1)
        for dx in range(-hw, hw + 1):
            pb.set_px(cx + dx, torso_top - 1, (238, 242, 250))
        return

    # Full-scale hero rear-view road cyclist (~11x18 pixels).
    skin_lit, skin_dark = (242, 198, 164), (206, 158, 126)
    carbon, tire = (32, 36, 48), (14, 16, 22)
    rim = (188, 198, 218) if (phase % 2 == 0) else (112, 122, 142)

    pb.fill_ellipse(cx, base_y + 0.4, 5.8, 1.8, (10, 12, 18), 0.62)  # cast shadow

    # Rear carbon wheel, spinning rim highlight, seatstays, and blinking Garmin Varia tail-light.
    for dy in range(7):
        py = base_y - dy
        lit_rim = (dy in (1, 4) and phase % 2 == 0) or (dy in (2, 5) and phase % 2 == 1)
        pb.set_px(cx, py, rim if lit_rim else tire)
        if 2 <= dy <= 4:
            pb.set_px(cx - 1, py, carbon)
            pb.set_px(cx + 1, py, carbon)
    pb.set_px(cx - 1, base_y - 5, (72, 80, 98))
    pb.set_px(cx + 1, base_y - 5, (72, 80, 98))
    if blink:
        pb.fill_ellipse(cx, base_y - 6, 1.8, 1.4, (255, 58, 64), 0.35)
        pb.set_px(cx, base_y - 6, (255, 86, 86))
    else:
        pb.set_px(cx, base_y - 6, (140, 28, 36))

    # 4-phase cadence legs and white road shoes.
    for side, off in ((-1, (0, -1, -2, -1)[phase]), (1, (-2, -1, 0, -1)[phase])):
        skin = skin_lit if side < 0 else skin_dark
        pb.set_px(cx + side * 2, base_y - 6 + (off // 2), skin)
        knee_y = base_y - 4 + off
        pb.set_px(cx + side * 2, knee_y, skin)
        pb.set_px(cx + side * 2, knee_y + 1, skin_dark)
        pb.set_px(cx + side * 2, knee_y + 2, (244, 248, 255))
        if off == 0:
            pb.set_px(cx + side * 3, knee_y + 2, (206, 214, 230))

    # Upper body (saddle, bib shorts, jersey, drop bars, arms, sculpted helmet).
    pal = {
        "T": (246, 249, 255), "M": (218, 226, 240), "V": (78, 90, 114),
        "H": _mix(jersey, (255, 232, 198), 0.42), "J": jersey,
        "D": _mix(jersey, (40, 12, 6), 0.35), "E": _mix(jersey, (20, 6, 4), 0.58),
        "N": (28, 36, 54), "W": (242, 246, 255), "B": (28, 38, 62),
        "L": skin_lit, "S": skin_dark, "b": (24, 28, 38), "h": (50, 56, 74),
        "g": (76, 86, 108), "f": (44, 50, 64), "k": (34, 38, 48),
    }
    for row_i, line in enumerate(_HERO_ART):
        py = base_y - 17 + row_i
        for col_i, ch in enumerate(line):
            if ch != " ":
                pb.set_px(cx - 5 + col_i, py, pal[ch])


def _draw_hd_arch(pb, top_row, left_x, right_x, base_y, tall, label, accent, laser=False):
    """Draw a 3D overhead gantry with optional translucent laser curtain; return banner overlay spec."""
    lx, rx = max(0, int(round(left_x))), min(pb.w - 1, int(round(right_x)))
    if rx - lx < 6:
        return None
    bar_y = max(2, int(round(base_y - tall)))
    pillar_w = max(1, min(2, (rx - lx) // 16))
    pillar_col = _mix(accent, (255, 255, 255), 0.3) if laser else (72, 82, 102)
    pillar_dark = _mix(accent, PANEL, 0.55) if laser else (42, 48, 62)

    if laser:
        curtain_h = min(base_y - bar_y, max(3, int(tall * 0.52)))
        for dy in range(2, curtain_h):
            fade = (1.0 - dy / max(1, curtain_h)) * 0.36
            py = bar_y + dy
            for px in range(lx + pillar_w, rx - pillar_w + 1):
                pb.blend_px(px, py, accent, min(0.55, fade * (1.25 if px % 3 == 0 else 0.72)))

    for py in range(bar_y, min(pb.h, int(base_y) + 1)):
        for dx in range(pillar_w):
            col = pillar_col if dx == 0 else pillar_dark
            pb.set_px(lx + dx, py, col)
            pb.set_px(rx - dx, py, col)

    for py in range(bar_y, min(pb.h, bar_y + 2)):
        col = accent if py == bar_y else _mix(accent, PANEL, 0.25)
        for px in range(lx, rx + 1):
            pb.set_px(px, py, col)

    return (lx, rx, top_row + bar_y // 2, label, accent)


def _draw_alpine_horizon(pb, hy, pan, period, d, sun_x):
    """Layered snow-capped peaks and wooded hills for procedural rolling routes."""
    W, px_buf = pb.w, pb.px
    far_h = []
    for px in range(W):
        u = (px + pan * 0.85) * math.tau / period
        p1 = 1.0 - abs(((u * 2.4 / math.pi + 0.25) % 2.0) - 1.0)
        p2 = 1.0 - abs(((u * 5.2 / math.pi + 1.35) % 2.0) - 1.0)
        p3 = 1.0 - abs(((u * 9.5 / math.pi + 0.60) % 2.0) - 1.0)
        far_h.append(min(hy - 2.0, hy * (0.14 + 0.44 * (p1 ** 1.35) + 0.20 * (p2 ** 1.25) + 0.08 * p3)))

    for px in range(W):
        peak = far_h[px]
        tall = int(peak)
        slope = (far_h[min(W - 1, px + 1)] - far_h[max(0, px - 1)]) * 0.5
        sun_side = abs(px - sun_x) < W * 0.35 if abs(slope) <= 0.02 else (slope > 0.02 and sun_x < px) or (slope < -0.02 and sun_x > px)
        rock_top = (156, 172, 218) if sun_side else (84, 100, 154)
        rock_bot = (168, 194, 228) if sun_side else (128, 152, 198)
        snow_col = (248, 251, 255) if sun_side else (200, 216, 244)
        snow_depth = max(0.0, (peak - hy * 0.38) * 0.55)
        for dy in range(tall):
            frac = dy / max(1, tall)
            col = _mix(snow_col, rock_top, (dy / max(1.0, snow_depth)) ** 1.6 * 0.45) if dy < snow_depth else _mix(rock_top, rock_bot, frac)
            if frac > 0.65:
                col = _mix(col, SKY_HORIZON, (frac - 0.65) * 0.75)
            px_buf[hy - tall + dy][px] = col

    near_h = [max(1.0, min(hy * 0.42, hy * (
        0.12 + 0.13 * math.sin(3.0 * u + 0.4) + 0.07 * math.sin(7.0 * u + 2.0) + 0.03 * math.cos(14.0 * u)
    ))) for u in ((px + pan * 1.7 + d * 0.032) * math.tau / period for px in range(W))]

    for px in range(W):
        tall = int(near_h[px])
        slope = (near_h[min(W - 1, px + 1)] - near_h[max(0, px - 1)]) * 0.5
        sun_side = (slope > 0 and sun_x < px) or (slope < 0 and sun_x > px)
        top_c, bot_c = ((66, 140, 84), (104, 166, 112)) if sun_side else ((42, 100, 70), (76, 136, 98))
        for dy in range(tall):
            px_buf[hy - tall + dy][px] = _mix(top_c, bot_c, dy / max(1, tall))
        wave = 0.5 + 0.35 * math.sin((px + pan * 2.1) * 0.24) + 0.25 * math.sin((px + pan * 2.1) * 0.61 + 1.4)
        for dy in range(1 + int(wave * 1.8)):
            py = hy - 1 - dy
            if py >= 0:
                px_buf[py][px] = ((34, 88, 54), (46, 108, 64), (58, 126, 74))[min(2, dy)]


def _world_geometry(route, d, width, ph):
    """Build perspective road view, compass heading, road curvature and centre/half projections."""
    road_view = _RoadView(route, d, ph)
    head = _heading(route, d)
    turn_near = (_heading(route, d + 45) - head + math.pi) % math.tau - math.pi
    turn_far = (_heading(route, d + 110) - head + math.pi) % math.tau - math.pi
    curve = max(-1.0, min(1.0, (0.55 * turn_near + 0.45 * turn_far) / 0.65))

    def middle(t):
        return width * 0.5 + curve * ((1.0 - t) ** 2) * width * 0.30

    def half(t):
        return max(1.2, t * width * 0.34)

    return road_view, head, curve, middle, half


def world_labels(route, ride, width, rows):
    """Return sorted landmark/sign captions in pixel-buffer coordinates for the GUI overlay."""
    if not route.scenery:
        return []
    ph = rows * 2
    d = ride.distance
    road_view, _, _, middle, half = _world_geometry(route, d, width, ph)
    stub = type("Size", (), {"w": width, "h": ph})()
    return World(stub, road_view, route, d, ride.elapsed, middle, half, True).collect_labels()


def _render_world_hd(c, top, H, route, ride, paused, step=None, workout=None, ftp=None, *, landscape_only=False):
    """Render the full 2x-resolution true-color pixel world and return the PixelBuffer."""
    W = c.w
    pb = PixelBuffer(W, H)
    ph = pb.h
    d = ride.distance
    grade = route.at(d).grade
    road_view, head, curve, middle, half = _world_geometry(route, d, W, ph)

    hy = min(road_view.top, round(road_view.level))
    ground_h = ph - hy
    period = max(260, 3 * W)
    pan = head / math.tau * period

    sun_x = round((W * 0.60 - pan * 0.30) % (W + 30)) - 15
    sun_y = max(4, min(hy - 5, round(hy * 0.44)))

    # 1. Sky gradient (C-speed row fill) + localized Mie sun bloom + solar disc.
    for py in range(hy):
        t = py / max(1, hy - 1)
        base_sky = _mix(SKY_ZENITH, SKY_MID, t * 2.0) if t < 0.5 else _mix(SKY_MID, SKY_HORIZON, (t - 0.5) * 2.0)
        row = pb.px[py]
        row[:] = [base_sky] * W
        dy2 = (py - sun_y) ** 2
        if dy2 < 260.0:
            max_dx = int(math.sqrt(260.0 - dy2) / 0.72) + 1
            for px in range(max(0, sun_x - max_dx), min(W, sun_x + max_dx + 1)):
                dx = (px - sun_x) * 0.72
                d2 = dx * dx + dy2
                if d2 < 260.0:
                    glow = max(0.0, 1.0 - math.sqrt(d2) / 16.0)
                    row[px] = _mix(base_sky, SUN_GLOW, (glow * glow) * 0.65)

    pb.fill_ellipse(sun_x, sun_y, 3.6, 3.0, SUN_GLOW, 0.78)
    pb.fill_ellipse(sun_x, sun_y, 2.2, 1.9, SUN_CORE, 0.96)

    # 2. Volumetric painted cumulus clouds.
    for k in range(5):
        cx = ((period * k / 5.0 + 37 * k + ride.elapsed * 0.35 - pan * 0.48) % (period + 30)) - 20
        if -18 < cx < W + 18:
            cy = max(3, min(hy - 6, 3 + (k * 3) % max(4, hy - 9)))
            sz = 1.0 + (k % 2) * 0.35
            pb.fill_ellipse(cx, cy + 1.4 * sz, 6.2 * sz, 1.8 * sz, (194, 214, 238), 0.72)
            pb.fill_ellipse(cx - 2.8 * sz, cy + 0.4 * sz, 3.6 * sz, 1.8 * sz, (242, 248, 255), 0.88)
            pb.fill_ellipse(cx + 2.6 * sz, cy + 0.5 * sz, 3.4 * sz, 1.7 * sz, (242, 248, 255), 0.88)
            pb.fill_ellipse(cx, cy - 0.4 * sz, 4.4 * sz, 2.2 * sz, (254, 254, 252), 0.94)

    sun_left = sun_x < W * 0.5
    world = World(pb, road_view, route, d, ride.elapsed, middle, half, sun_left) if route.scenery else None
    if world:
        world.backdrop(hy, pan)
        if road_view.top > hy:
            world.valley(hy, road_view.top, pan, period)
        world.ground()
    else:
        _draw_alpine_horizon(pb, hy, pan, period, d, sun_x)
        if road_view.top > hy:
            valley_h = road_view.top - hy
            for x in range(W):
                u = (x + pan) * math.tau / period
                ridge = hy + round(valley_h * (0.44 + 0.18 * math.sin(4 * u) + 0.08 * math.sin(9 * u)))
                for y in range(hy, road_view.top):
                    haze = 0.64 - 0.22 * (y - hy) / valley_h
                    pb.px[y][x] = _mix((64, 105, 56) if y < ridge else (85, 142, 76), SKY_HORIZON, haze)

    sharp_turn = abs(curve) > 0.28
    for py, t, z_ahead in (() if world else road_view.rows()):
        z = d + z_ahead
        mid, wide = middle(t), half(t)
        band, stripe = int(z / 7.5) & 1, int(z / 4.0) & 1
        fog = max(0.0, (1.0 - t * 1.65)) ** 1.35

        grass = _mix((68, 152, 72) if band == 0 else (54, 134, 60), (140, 182, 146), fog)
        road = _mix((44, 48, 58) if stripe == 0 else (50, 54, 66), (124, 134, 154), fog)
        wheel_track = _mix((38, 42, 52), (124, 134, 154), fog)
        edge_line = _mix((238, 242, 248), (156, 168, 184), fog)
        curb_a, curb_b = ((206, 56, 52), (242, 240, 234)) if sharp_turn else ((112, 110, 102), (126, 122, 112))
        curb = _mix(curb_a if stripe == 0 else curb_b, (138, 154, 148), fog)
        center_dash = _mix(GOLD, (186, 182, 162), fog)
        edge_w, curb_w, dash_w = 0.8 + t * 0.8, 0.8 + t * 1.4, 0.45 + t * 0.75
        px_row = pb.px[py]
        gz, gz_prev = int(z * 1.4), int((z - 0.35) * 1.4)
        inv_t = 0.75 / max(0.12, t)
        for px in range(W):
            dist_c = abs(px - mid)
            if dist_c < wide - edge_w:
                if dist_c < dash_w and stripe == 0:
                    px_row[px] = center_dash
                elif abs(dist_c - wide * 0.44) < wide * 0.14 and t > 0.18:
                    px_row[px] = wheel_track
                else:
                    px_row[px] = road
            elif dist_c < wide + 0.35:
                px_row[px] = edge_line
            elif dist_c < wide + curb_w and t > 0.10:
                px_row[px] = curb
            else:
                hval = hash2(int((px - mid) * inv_t), gz)
                if hval % 131 == 0 and t > 0.26 and gz_prev != gz:
                    px_row[px] = (250, 236, 142) if (hval & 1) else (240, 246, 255)
                elif hval % 19 == 0 and t > 0.16:
                    px_row[px] = _mix(grass, (96, 182, 92), 0.32)
                else:
                    px_row[px] = grass

    horizon = road_view.far

    # 3. Collect and back-to-front sort all 3D sprites (scenery, pacers, workout & lap arches).
    sprites = []
    if world:
        sprites.extend((ahead, "scene", payload) for ahead, payload in world.sprites())
    else:
        spacing = 14
        for n in range(int((d + horizon) / spacing), int(d / spacing), -1):
            ahead = n * spacing - d
            if ahead <= 1.5:
                continue
            seed = hash2(n, 7)
            if seed % 5 == 0:
                if seed % 15 == 0:
                    sprites.append((ahead, "post", 1 if (seed & 16) else -1))
                continue
            sprites.append((ahead, "tree", (1 if (seed & 64) else -1, seed % 3 == 0, 3.5 + (seed % 4) * 4.5, seed)))

    for idx, (pname, start_off, pspeed, pjersey) in enumerate(PACERS):
        pdist = (start_off + ride.elapsed * pspeed) % route.length
        ahead = (pdist - (d % route.length)) % route.length
        if 4.5 < ahead < horizon * 0.92:
            sprites.append((ahead, "pacer", (pname, pjersey, -0.34 if idx % 2 == 0 else 0.34)))

    if step and workout and step.index is not None and step.index + 1 < len(workout.steps):
        nxt = workout.steps[step.index + 1]
        arch_ahead = step.remaining * max(ride.speed, 5.5)
        if 3.0 < arch_ahead < horizon:
            nxt_w = nxt.start_watts
            arch_col = _pick_zone(nxt_w / ftp)[0] if (nxt_w and ftp) else CYAN
            label = f"{nxt.label.upper()} {round(nxt_w)}W" if nxt_w else nxt.label.upper()
            sprites.append((arch_ahead, "arch", (label, arch_col, True)))

    lap_line = math.ceil(d / route.length) * route.length - d
    if 3.0 < lap_line < horizon:
        sprites.append((lap_line, "arch", (f"LAP {int(d / route.length) + 2}", ORANGE, False)))

    sprites.sort(key=lambda item: item[0], reverse=True)
    overlays = []
    tree_scale = 5.0 * min(W / 120, ph / 56)

    for ahead, kind, data in sprites:
        t, y = road_view.project(ahead)
        base_y = round(y)
        pb.clip_bottom = road_view.clip_bottom(ahead)
        mid, wide = middle(t), half(t)
        if kind == "scene":
            world.draw(ahead, data)
        elif kind == "tree":
            side, is_oak, offset, seed = data
            draw_tree(pb, mid + side * (wide + offset * t * 3.0 + 2.5), base_y, t * tree_scale,
                      "oak" if is_oak else "pine", seed, haze_level(t), sun_left)
        elif kind == "post":
            px = int(round(mid + data * (wide + 2.0 + t * 2.0)))
            post_h = max(2, int(t * 7))
            for dy in range(post_h):
                col = ORANGE if (dy == post_h - 1 and grade >= 0.05) else (228, 234, 244) if dy == post_h - 1 else (120, 128, 146)
                pb.set_px(px, base_y - dy, col)
        elif kind == "pacer":
            pname, pjersey, lane = data
            rx = world.lane(ahead, t, lane) if world else mid + lane * wide
            _draw_pixel_cyclist(pb, rx, base_y, t * 0.95, pjersey, int(ride.elapsed * 5.2) % 4)
            if 7.0 < ahead < 52.0 and H >= 15 and base_y < pb.clip_bottom:
                tag = f" {pname} +{round(ahead)}m "
                tag_row = top + max(1, (base_y - max(4, int(t * 15))) // 2 - 1)
                overlays.append(("pacer", int(round(rx)) - len(tag) // 2, tag_row, tag, pjersey))
        elif kind == "arch":
            label, arch_col, laser = data
            tall = max(4, round(t * ph * 0.72))
            if world and world.planned(d + ahead):  # the arch stands over the path the riders keep to
                left, right = world.lane(ahead, t, -3.0), world.lane(ahead, t, 3.0)
            else:
                left, right = mid - wide - 1, mid + wide + 1
            info = _draw_hd_arch(pb, top, left, right, base_y, tall, label, arch_col, laser=laser)
            if info and base_y - tall < pb.clip_bottom:
                overlays.append(("arch", *info))

    pb.clip_bottom = ph

    # 4. Fast-descent speed aero streaks (>= 38 km/h) and hero cyclist.
    if ride.speed * 3.6 >= 38 and not paused:
        for k in range(4):
            ly = hy + 3 + (k * max(2, ground_h // 4))
            lx = 2 + (int(ride.elapsed * 32 + k * 9) % max(5, W // 6))
            rx = W - 6 - (int(ride.elapsed * 32 + k * 7) % max(5, W // 6))
            for dx in range(4):
                alpha = 0.55 - dx * 0.12
                pb.blend_px(lx + dx, ly, (236, 246, 255), alpha)
                pb.blend_px(rx + 3 - dx, ly, (236, 246, 255), alpha)

    if landscape_only:
        return pb

    phase = sway = 0
    if ride.cadence and not paused:
        phase = int(ride.elapsed * ride.cadence / 15) % 4
        if grade >= 0.06 and ride.watts and ride.watts >= 170:
            sway = (-1, 0, 1, 0)[phase]
    blink = (not paused) and (int(ride.elapsed * 3.5) % 2 == 0)
    _draw_pixel_cyclist(pb, W // 2, ph - 2, 1.0 if ph >= 24 else 0.45, ORANGE, phase, blink=blink, sway=sway)

    # 5. Blit half-block buffer to Canvas, then overlay crisp text banners, pacer tags and road signs.
    pb.blit(c, top)
    tags = []
    for item in overlays:
        if item[0] == "arch":
            _, lx, rx, row_y, label, accent = item
            span = rx - lx + 1
            if span >= 6 and top <= row_y < top + H:
                inner = span - 2
                banner = f" {label} " if len(label) + 2 <= inner else label[:inner].center(inner)
                c.put(lx + 1 + (inner - len(banner)) // 2, row_y, banner, PANEL if _is_bright(accent) else INK, accent, solid=True)
        elif item[0] == "pacer":
            _, tx, ty, tag, pjersey = item
            if top + 1 <= ty < top + H - 1 and 2 <= tx and tx + len(tag) < W - 2:
                bg = _mix(PANEL, pjersey, 0.32)
                c.put(tx, ty, tag, INK, bg, solid=True)
                c.set(tx, ty, "▸", pjersey, bg)
                tags.append((ty, tx, tx + len(tag)))

    if world:
        taken, said = [], set()
        for _, _, lx, ly, text, ink, plate in sorted(world.labels):
            tag = f" {text} "[:W - 2]
            row = top + max(1, min(H - 2, ly // 2))
            col = max(1, min(W - len(tag) - 1, lx - len(tag) // 2))
            if any(r == row and col < right + 1 and left < col + len(tag) + 1 for r, left, right in tags):
                row -= 1
            if len(taken) == 3 or text in said or row <= top or \
                    any(abs(r - row) < 2 and col < right + 1 and left < col + len(tag) + 1 for r, left, right in taken):
                continue
            said.add(text)
            taken.append((row, col, col + len(tag)))
            c.put(col, row, tag, ink, plate, solid=True)

    if paused:
        note = "  ┃┃  PAUSED  ─  press space to ride  "[:W]
        c.put((W - len(note)) // 2, top + H // 2, note, PANEL, GOLD, solid=True)
    return pb


def _minimap_plan(route, mw, mh):
    """Pre-project the static route loop into 2x2 sub-pixel cell masks (cached per route & box size)."""
    key = ("map", mw, mh)
    cached = route._render_cache.get("map")
    if cached and cached[0] == key:
        return cached[1]
    pw, ph = mw * 2, mh * 2
    pts = [route.at(route.length * i / 280) for i in range(281)]
    scale = math.cos(math.radians(pts[0].lat))
    xs = [p.lon * scale for p in pts]
    ys = [p.lat for p in pts]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    fit = min((pw - 4) / (max(max_x - min_x, 1e-9) * 2.0), (ph - 3) / max(max_y - min_y, 1e-9))
    mid_x, mid_y = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5

    def to_px(px, py):
        return (max(0, min(pw - 1, int(round(pw * 0.5 + (px - mid_x) * 2.0 * fit)))),
                max(0, min(ph - 1, int(round(ph * 0.5 - (py - mid_y) * fit)))))

    # Record each touched cell's quadrant bitmask and earliest route fraction where it is ridden.
    bits = {}
    first_frac = {}
    prev_gx, prev_gy = to_px(xs[0], ys[0])
    total = len(xs) - 1
    for idx in range(1, len(xs)):
        gx, gy = to_px(xs[idx], ys[idx])
        frac = idx / total
        steps = max(1, abs(gx - prev_gx), abs(gy - prev_gy))
        for s in range(steps + 1):
            ix = prev_gx + round((gx - prev_gx) * s / steps)
            iy = prev_gy + round((gy - prev_gy) * s / steps)
            cell = (ix // 2, iy // 2)
            bits[cell] = bits.get(cell, 0) | (1 << ((iy & 1) * 2 + (ix & 1)))
            if cell not in first_frac:
                first_frac[cell] = frac
        prev_gx, prev_gy = gx, gy

    cells = tuple((cx, cy, mask, first_frac[(cx, cy)]) for (cx, cy), mask in bits.items())
    plan = (scale, mid_x, mid_y, fit, pw, ph, to_px(xs[0], ys[0]), cells)
    route._render_cache["map"] = (key, plan)
    return plan


def _quadrant_minimap(c, x0, y0, mw, mh, route, ride, pos, bg_fill):
    """Render a crisp 2x2 sub-pixel Quadrant-block GPS vector loop."""
    scale, mid_x, mid_y, fit, pw, ph, (sx, sy), cells = _minimap_plan(route, mw, mh)
    along_frac = (ride.distance % route.length) / route.length
    for cx, cy, mask, frac in cells:
        c.set(x0 + cx, y0 + cy, QUADRANTS[mask], CYAN if frac <= along_frac else (96, 118, 156))
    c.set(x0 + sx // 2, y0 + sy // 2, "◆", MINT)
    rx = max(0, min(pw - 1, int(round(pw * 0.5 + (pos.lon * scale - mid_x) * 2.0 * fit))))
    ry = max(0, min(ph - 1, int(round(ph * 0.5 - (pos.lat - mid_y) * fit))))
    c.set(x0 + rx // 2, y0 + ry // 2, "●", ORANGE, _mix(bg_fill, ORANGE, 0.28))


def _hud_hd(c, pb, top, H, route, ride, pos, zone, zone_tag, effort, lap, target=None):
    """Glassmorphic Zwift-style HUD with chunky half-block numerals and quadrant minimap."""
    W = c.w

    # 1. Top-Left: Unified Power & Biometrics Card
    wide_digits = W >= 86
    digits, dw = (HD_DIGITS_WIDE, 4) if wide_digits else (HD_DIGITS_NARROW, 3)
    watts = "---" if ride.watts is None else f"{round(ride.watts):3}"
    big = [" ".join(digits.get(ch, (" " * dw,) * 3)[j] for ch in watts) for j in range(3)]
    big_w, bio_w = len(big[0]), 11
    card_w = min(W - 2, big_w + bio_w + 9)
    tall_card = H >= 12
    card_h = 5 if tall_card else 4
    c.glass_box(1, top, card_w, card_h, pb=pb, top_row=top, fill=PANEL, border=BORDER, accent=zone, alpha=0.86)
    if not tall_card:
        # On compact viewports the 3-row digits occupy row top+3, replacing the bottom border line.
        c.put(2, top + 3, " " * max(0, card_w - 2), None, PANEL, solid=True)

    hdr = f" POWER {zone_tag} " if zone_tag else " POWER "
    c.put(3, top, hdr[:max(0, card_w - 4)], _mix(zone, INK, 0.45), c.get_bg(3, top), solid=True)

    digit_fg, digit_bg = _mix(zone, (255, 255, 255), 0.58), _mix(PANEL, zone, 0.14)
    hr_pulse = CORAL if int(ride.elapsed * 2.0) % 2 == 0 else _mix(CORAL, (255, 190, 196), 0.35)
    bio_rows = (
        (f"♥ {_val(ride.hr):>3} bpm", hr_pulse),
        (f"↻ {_val(ride.cadence):>3} rpm", CYAN),
        (f"◆ {effort}"[:bio_w], GOLD if effort.startswith("ERG") else MINT if effort == "FREE RIDE" else INK),
    )
    sep_x = 3 + big_w + 4
    for j in range(3):
        ry = top + 1 + j
        c.put(2, ry, " " + big[j] + " ", digit_fg, digit_bg, solid=True)
        if j == 1:
            c.set(3 + big_w + 2, ry, "W", DIM, c.get_bg(3 + big_w + 2, ry))
        if sep_x < card_w:
            c.set(sep_x, ry, "│", BORDER)
            c.put(sep_x + 2, ry, bio_rows[j][0].ljust(bio_w)[:bio_w], bio_rows[j][1])

    if tall_card and card_w >= 26:
        by = top + card_h - 1
        if target is not None and ride.watts is not None:
            diff = round(ride.watts - target)
            gauge, gcol = (" ━━━●━━━ ON TARGET ", MINT) if abs(diff) <= 5 \
                else (f" ◂◂ {diff:+d} W  PUSH ", CYAN) if diff < 0 \
                else (f" EASE  {diff:+d} W ▸▸ ", ORANGE)
            c.put(3, by, gauge[:card_w - 5], gcol, c.get_bg(3, by), solid=True)
        elif zone_tag:
            zx = 3
            for _, zc, zt in ZONES:
                active = (zt == zone_tag)
                token = f"[{zt[:2]}]" if active else f" {zt[:2]} "
                if zx + len(token) < card_w:
                    fg = (PANEL if _is_bright(zc) else INK) if active else DIM
                    c.put(zx, by, token, fg, zc if active else c.get_bg(zx, by), solid=True)
                zx += len(token)

    # 2. Top-Right: Grade & Quadrant Vector Minimap Card
    steep = _pick_grade(pos.grade)
    slope_icon = "↗" if pos.grade >= 0.015 else "↘" if pos.grade <= -0.015 else "→"
    show_map = W >= 96 and H >= 17
    rw = 23 if show_map else 16
    rx = W - rw - 1
    if rx > 1 + card_w + 1:
        rh = 10 if show_map else 4
        c.glass_box(rx, top, rw, rh, pb=pb, top_row=top, fill=PANEL, border=BORDER, accent=steep, alpha=0.86)
        c.put(rx + 2, top, f" GRADE  LAP {lap} "[:rw - 3], DIM, c.get_bg(rx + 2, top), solid=True)
        c.put(rx + 2, top + 1, f" {slope_icon} {pos.grade:+5.1%} "[:rw - 3], steep, _mix(PANEL, steep, 0.20), solid=True)
        if show_map:
            c.put(rx + rw - 7, top + 1, f"{pos.elevation:4.0f}m", DIM)
            c.put(rx + 1, top + 2, "─" * (rw - 2), BORDER)
            c.put(rx + 3, top + 2, " COURSE ", DIM)
            _quadrant_minimap(c, rx + 1, top + 3, rw - 2, rh - 4, route, ride, pos, PANEL)
        else:
            c.put(rx + 2, top + 2, f"{pos.elevation:4.0f} m ASL"[:rw - 3], INK)

    # 3. Top-Center: Telemetry Pill
    pill = f" {ride.speed * 3.6:4.1f} km/h │ {ride.distance / 1000:5.2f} km │ ▲ {ride.gain:3.0f} m "
    avail_left = 1 + card_w + 2
    avail_right = (rx - 2) if rx > avail_left else (W - 2)
    avail = avail_right - avail_left
    if avail >= len(pill) + 2:
        px = avail_left + (avail - len(pill) - 2) // 2
        c.put(px, top, "▕" + pill + "▏", INK, PANEL_ALT, solid=True)
        c.set(px, top, "╭", BORDER, PANEL_ALT)
        c.set(px + len(pill) + 1, top, "╮", BORDER, PANEL_ALT)
        c.put(px + 1, top, f" {ride.speed * 3.6:4.1f} km/h", (255, 255, 255), PANEL_ALT, solid=True)
        up_pos = pill.rfind("▲")
        if up_pos >= 0:
            c.put(px + 1 + up_pos, top, pill[up_pos:], MINT, PANEL_ALT, solid=True)
    elif avail >= 18:
        compact = f" {ride.speed * 3.6:4.1f}k │ {ride.distance / 1000:4.2f}km "
        if avail >= len(compact) + 2:
            c.put(avail_left + (avail - len(compact) - 2) // 2, top, "│" + compact + "│", INK, PANEL_ALT, solid=True)


def _bar_chart_hd(c, top, rows, values, marker, colors, *, zero_based=False, active_range=None):
    """8x-vertical-resolution gradient-filled chart for both elevation profiles and workout blocks."""
    low = 0.0 if zero_based else min(values)
    span = (max(values) - low) or 1.0
    total_sub = rows * 8
    a_start, a_end = active_range if active_range else (-1, -1)
    dim_future = 0.52 if zero_based else 0.44
    marker_tint = INK if zero_based else ORANGE
    marker_alpha = 0.25 if zero_based else 0.30

    for x, value in enumerate(values):
        if zero_based and value <= 0:
            for r in range(rows):
                c.set(x, top + r, " ", None, PANEL)
            if x == marker:
                c.set(x, top + rows - 1, "●", INK, ORANGE)
            continue
        sub = max(2 if zero_based else 1, min(total_sub, round((value - low) / span * total_sub)))
        full_rows, rem = divmod(sub, 8)
        ridden = x <= marker
        in_active = a_start <= x <= a_end
        base = colors[x] if ridden else _mix(colors[x], PANEL, 0.18 if in_active else dim_future)
        dark_base = _mix(base, PANEL, 0.34 if zero_based else 0.32)
        cap_boost = (0.22 if (ridden or in_active) else 0.05) if zero_based else (0.16 if ridden else 0.04)

        for r in range(rows):
            y = top + rows - 1 - r
            depth_t = r / max(1, rows - 1)
            fill_col = _mix(dark_base, base, (0.40 + 0.60 * depth_t) if zero_based else (0.35 + 0.65 * depth_t))
            if x == marker:
                top_cell = min(rows - 1, full_rows if rem > 0 else max(0, full_rows - 1))
                if r == top_cell:
                    c.set(x, y, "●", (255, 255, 255), ORANGE)
                elif r < top_cell:
                    c.set(x, y, "│", (255, 255, 255), _mix(fill_col, marker_tint, marker_alpha))
                else:
                    c.set(x, y, " ", None, PANEL)
            elif r < full_rows:
                c.set(x, y, " ", None, fill_col)
            elif r == full_rows and rem > 0:
                c.set(x, y, BLOCKS[rem], _mix(fill_col, INK, cap_boost), PANEL)
            else:
                c.set(x, y, " ", None, PANEL)


def _elevation_profile(route, w):
    """Cache sampled elevation heights, grade colours and total lap ascent for width *w*."""
    cached = route._render_cache.get("elev")
    if cached and cached[0] == w:
        return cached[1]
    samples = [route.at(route.length * i / (w - 1)).elevation for i in range(w)]
    denom = route.length * 2 / (w - 1)
    climb = tuple(_pick_grade((samples[min(w - 1, i + 1)] - samples[max(0, i - 1)]) / denom) for i in range(w))
    result = (tuple(samples), climb, route.gain_between(0, route.length))
    route._render_cache["elev"] = (w, result)
    return result


def _workout_bars(workout, w, ftp):
    """Cache sampled workout power bars and zone colours for (workout, w, ftp)."""
    global _WORKOUT_CACHE
    key = (id(workout), workout.name, workout.duration, w, ftp)
    if _WORKOUT_CACHE and _WORKOUT_CACHE[0] == key:
        return _WORKOUT_CACHE[1]
    values = tuple(workout.at(workout.duration * i / w).watts or 0 for i in range(w))
    colors = tuple(_pick_zone(v / ftp)[0] for v in values)
    _WORKOUT_CACHE = (key, (values, colors))
    return values, colors


def _render_ascii_fallback(route, ride, workout, mode, paused, w, height, target, ftp):
    """Clean 100% pure-ASCII fallback for NO_COLOR / dumb terminals."""
    pos = route.at(ride.distance)
    lap = int(ride.distance / route.length) + 1
    step = workout.at(ride.elapsed) if workout else None
    state = "PAUSED" if paused else mode.upper()
    timer = clock(ride.elapsed)
    controls = "[space] pause/resume   [q] save for later   [f] finish"

    chart = 2 if height < 22 else 3 if height < 32 else 4 if height < 44 else 5
    bars = chart if workout and height >= 22 else 0
    scene = height - 4 - chart - (1 + bars if workout else 0)
    c = Canvas(w, height - 1)

    def bar(y, left, right):
        left = clean(left)[:max(0, w - len(right) - 1)]
        c.put(0, y, left.ljust(w - len(right)) + right)

    title = f" SPINLOCK  |  {state}  |  {route.name}  |  LAP {lap}" + (f"  |  {workout.name}" if workout else "")
    bar(0, title, f" {timer} ")

    road_view = _RoadView(route, ride.distance, scene)
    hy = min(road_view.top, round(road_view.level))
    head = _heading(route, ride.distance)
    turn = (_heading(route, ride.distance + 80) - head + math.pi) % math.tau - math.pi
    curve = max(-1.0, min(1.0, turn / 0.65))
    if hy > 0:  # never overwrite the title bar on row 0 during a steep climb
        for x in range(w):
            c.set(x, hy, "~" if (x % 9 < 4) else "-")
    for y, t, ahead in road_view.rows():
        z = ride.distance + ahead
        mid, wide = w / 2 + curve * ((1 - t) ** 2) * w * 0.28, max(1.0, t * w * 0.34)
        l, r = round(mid - wide), round(mid + wide)
        c.set(l, 1 + y, "/")
        c.set(r, 1 + y, "\\")
        if int(z / 4) % 2 == 0:
            c.set(round(mid), 1 + y, "|")
        if route.scenery:
            section = route.scenery.at(z)
            for side, cover in zip((-1, 1), section.sides):
                edge = l if side == -1 else r
                if section.bridge:
                    c.set(edge + side, 1 + y, "|")
                texture = ASCII_COVER.get(cover, ".")
                for x in range(edge + 3 * side, -1 if side == -1 else w, side):
                    if (x + int(z / 3)) % (7 if cover == "woods" else 11) == 0:
                        c.set(x, 1 + y, texture)
    if route.scenery:
        for ahead, mark in sorted(route.scenery.landmarks_ahead(ride.distance, 700), key=lambda item: -item[0]):
            t, y = road_view.project(ahead)
            if round(y) >= road_view.clip_bottom(ahead):
                continue
            x = round(w * (0.5 + curve * (1 - t) ** 2 * 0.28 + mark.side * (0.34 * t + 0.50 * mark.setback / (ahead + 10))))
            glyph = ASCII_LANDMARKS.get(mark.kind)
            if glyph and mark.side and mark.setback < 160:
                c.put(x - len(glyph) // 2, 1 + round(y), glyph)

    if step and workout and step.index is not None and step.index + 1 < len(workout.steps):
        nxt = workout.steps[step.index + 1]
        if step.remaining * max(ride.speed, 5.0) < 90:
            label = f" {nxt.label.upper()} "
            c.put(max(0, w // 2 - len(label) // 2 - 2), 1 + max(1, hy - 2), f"+={label}=+")

    rider = ("   .___.   ", "   (=-=)   ", "  ./#::\\.  ", "  (|#::|)  ", "   \\#|:/   ", "   /:::\\   ", "  || * ||  ")
    rx, ry = w // 2 - len(rider[0]) // 2, 1 + scene - len(rider)
    for j, line in enumerate(rider):
        if ry + j >= 1:
            c.put(rx, ry + j, line)

    watts = "---" if ride.watts is None else f"{round(ride.watts):3}"
    big = [" ".join(ASCII_DIGITS.get(ch, ("    ",) * 3)[j] for ch in watts) for j in range(3)]
    effort = "FREE RIDE" if not step else f"ERG {target} W" if target is not None else "SELF-PACED"
    c.put(1, 1, ".-- POWER -----------------.")
    for j in range(3):
        side = (f"<3 {_val(ride.hr):>3} bpm", f"() {_val(ride.cadence):>3} rpm", effort)[j]
        c.put(1, 2 + j, f"| {big[j]} {'W' if j == 1 else ' '} | {side:<11}|"[:w - 2])
    c.put(1, 5, "'-- [=== ON TARGET ===] ---'" if (target is not None and ride.watts is not None and abs(ride.watts - target) <= 5)
          else "'--------------------------'")
    c.put(max(30, w - 16), 1, f" GRADE {pos.grade:+.1%} ")
    c.put(max(30, w - 16), 2, f" LAP {lap}  {pos.elevation:.0f}m ")
    if paused:
        note = " || PAUSED - press space to ride "[:w]
        c.put((w - len(note)) // 2, 1 + scene // 2, note)

    y = 1 + scene
    along = ride.distance % route.length
    bar(y, f" PROFILE  {along / 1000:.2f} / {route.length / 1000:.2f} km  |  {pos.elevation:.0f} m ASL", f" {pos.grade:+.1%} ")
    samples, _, _ = _elevation_profile(route, w)
    lo, sp = min(samples), max(samples) - min(samples) or 1.0
    m = round(along / route.length * (w - 1))
    for x, v in enumerate(samples):
        lvl = round((v - lo) / sp * (chart - 1))
        for r in range(lvl + 1):
            c.set(x, y + chart - r, "@" if (x == m and r == lvl) else "|" if x == m else ":" if r < lvl else "_")
    y += 1 + chart
    if step:
        label = "SELF-PACED" if target is None else f"{target} W"
        num = step.index + 1 if step.index is not None else len(workout.steps)
        bar(y, f" BLOCK {num}/{len(workout.steps)}  |  {step.label}  |  {label}  |  {clock(math.ceil(step.remaining))} left", "")
        if bars:
            vals, _ = _workout_bars(workout, w, ftp or 200)
            pk = max(vals) or 1.0
            wm = min(w - 1, int(ride.elapsed / workout.duration * w))
            for x, v in enumerate(vals):
                h = max(1, round(v / pk * bars)) if v > 0 else 0
                for r in range(h):
                    c.set(x, y + bars - r, "@" if (x == wm and r == h - 1) else "=" if r == h - 1 else "|")
        y += 1 + bars
    bar(y, " " + controls, "")
    return c.text(False)


def render(route, ride, workout, mode, paused, width, height, color=False, target=None, ftp=None):
    w = max(1, min(180, width - 1))
    pos = route.at(ride.distance)
    lap = int(ride.distance / route.length) + 1
    step = workout.at(ride.elapsed) if workout else None
    if workout and not ftp:
        ftp = max((max(s.start_watts or 0, s.end_watts or 0) for s in workout.steps), default=0) or 200
    if ride.watts is not None:
        zone, zone_tag = _pick_zone(ride.watts / (ftp or 200.0))
    else:
        zone, zone_tag = INK, ""

    state = "PAUSED" if paused else mode.upper()
    timer = clock(ride.elapsed)
    controls = "[space] pause/resume   [q] save for later   [f] finish"

    if height < 17 or w < 57:
        rows = [
            (f"SPINLOCK  {state}"[:max(0, w - len(timer) - 1)].ljust(w - len(timer)) + timer, ORANGE),
            (f"{route.name}  /  LAP {lap}", INK),
            (f"{_val(ride.watts)} W   {_val(ride.cadence)} rpm   {_val(ride.hr)} bpm", zone),
            (f"{ride.speed * 3.6:.1f} km/h   {ride.distance / 1000:.2f} km", INK),
            (f"{pos.grade:+.1%} grade   {ride.gain:.0f} m up   {pos.elevation:.0f} m alt", _pick_grade(pos.grade)),
        ]
        if step:
            effort = f"{target} W" if target is not None else "self-paced"
            rows.append((f"{clock(math.ceil(step.remaining))}  {effort}  {step.label}", GOLD))
        rows.append(("[space] pause  [q] save  [f] finish", DIM))
        rows = rows[:max(1, height - 2)] if len(rows) >= height else rows
        c = Canvas(w, len(rows))
        for y, (text, fg) in enumerate(rows):
            c.put(0, y, clean(text)[:w], fg)
        return c.text(color)

    if not color:
        return _render_ascii_fallback(route, ride, workout, mode, paused, w, height, target, ftp)

    chart = 2 if height < 22 else 3 if height < 32 else 4 if height < 44 else 5
    bars = chart if workout and height >= 22 else 0
    scene = height - 4 - chart - (1 + bars if workout else 0)
    c = Canvas(w, max(1, height - 1))

    def bar(y, left, right, fg, bg=PANEL_ALT):
        left = left[:max(0, w - len(right) - 1)]
        c.put(0, y, left.ljust(w - len(right)) + right, fg, bg, solid=True)

    sep = "  │  " if w >= 92 else " │ "
    title = f" ▸ SPINLOCK{sep}{state}{sep}{clean(route.name)}{sep}LAP {lap}"
    if workout:
        extra = f"{sep}{clean(workout.name)}"
        if len(title) + len(extra) + len(timer) + 3 <= w:
            title += extra
    bar(0, title, f" {timer} ", INK, (15, 20, 32))
    c.put(1, 0, "▸ SPINLOCK", ORANGE)
    c.put(w - len(timer) - 1, 0, timer, GOLD if paused else (255, 255, 255))

    pb = _render_world_hd(c, 1, scene, route, ride, paused, step=step, workout=workout, ftp=ftp)
    effort = "FREE RIDE" if not step else f"ERG {target} W" if target is not None else "SELF-PACED"
    _hud_hd(c, pb, 1, scene, route, ride, pos, zone, zone_tag, effort, lap, target=target)

    y = 1 + scene
    along = ride.distance % route.length
    elevations, climb, lap_ascent = _elevation_profile(route, w)
    grade_badge = f" {pos.grade:+.1%} "
    road_name = route.scenery.at(ride.distance).name if route.scenery else ""
    bar(
        y,
        f" PROFILE  {along / 1000:.2f} / {route.length / 1000:.2f} km  │  {pos.elevation:.0f} m ASL  │  +{lap_ascent:.0f} m/lap"
        + (f"  │  {clean(road_name)}" if road_name else ""),
        grade_badge, MINT, PANEL_ALT,
    )
    c.put(w - len(grade_badge), y, grade_badge, _pick_grade(pos.grade), PANEL_ALT, solid=True)
    _bar_chart_hd(c, y + 1, chart, elevations, round(along / route.length * (w - 1)), climb)
    y += 1 + chart

    if step:
        label = "SELF-PACED" if target is None else f"{target} W"
        number = step.index + 1 if step.index is not None else len(workout.steps)
        left_txt = f" BLOCK {number}/{len(workout.steps)}  │  {clean(step.label)}  │  {label}  │  {clock(math.ceil(step.remaining))} left"
        if number < len(workout.steps):
            nxt = workout.steps[number]
            nxt_w = "self-paced" if nxt.start_watts is None else f"{round(nxt.start_watts)} W"
            left_txt += f"  ▸  next {clean(nxt.label)} {nxt_w} ({clock(nxt.duration)})"
        step_dur = workout.steps[step.index].duration if step.index is not None else 1.0
        prog = max(0.0, min(1.0, 1.0 - step.remaining / max(0.1, step_dur)))
        filled = round(prog * 8)
        prog_bar = f" {'━' * filled}{'▸' if filled < 8 else ''}{'─' * max(0, 7 - filled)} " if w >= 92 else ""
        bar(y, left_txt, prog_bar, GOLD, PANEL_ALT)
        if bars:
            values, colors = _workout_bars(workout, w, ftp)
            marker = min(w - 1, int(ride.elapsed / workout.duration * w))
            active_range = None
            if step.index is not None:
                start_t = workout._ends[step.index - 1] if step.index else 0.0
                end_t = workout._ends[step.index]
                active_range = (min(w - 1, int(start_t / workout.duration * w)),
                                min(w - 1, int(end_t / workout.duration * w)))
            _bar_chart_hd(c, y + 1, bars, values, marker, colors, zero_based=True, active_range=active_range)
        y += 1 + bars

    bar(y, " " + controls, f" {zone_tag} " if zone_tag else "", GOLD if paused else DIM, PANEL)
    return c.text(color)


class Terminal:
    """Alternate-screen raw terminal session with synchronized frame updates."""
    __slots__ = ("active", "ftp", "color", "saved")

    def __init__(self, enabled=True, ftp=None):
        self.active = enabled and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
        self.ftp = ftp
        deep = os.environ.get("COLORTERM") in ("truecolor", "24bit") or os.name == "nt"
        self.color = self.active and "NO_COLOR" not in os.environ and ("rgb" if deep else "256")
        self.saved = None

    def __enter__(self):
        if self.active:
            if os.name == "nt":
                import ctypes
                import msvcrt
                from ctypes import wintypes
                kernel = ctypes.windll.kernel32
                handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdout.fileno()))
                flags = wintypes.DWORD()
                if kernel.GetConsoleMode(handle, ctypes.byref(flags)):
                    old_cp = kernel.GetConsoleOutputCP()
                    self.saved = (handle, flags.value, old_cp)
                    kernel.SetConsoleOutputCP(65001)
                    if hasattr(sys.stdout, "reconfigure"):
                        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
                    self.active = bool(kernel.SetConsoleMode(handle, flags.value | 4))
                else:
                    self.active = False
            else:
                import termios
                import tty
                fd = sys.stdin.fileno()
                self.saved = termios.tcgetattr(fd)
                tty.setcbreak(fd)
            if self.active:
                sys.stdout.write("\x1b[?1049h\x1b[?25l")
                sys.stdout.flush()
        return self

    def key(self):
        if not self.active:
            return ""
        if os.name == "nt":
            import msvcrt
            return msvcrt.getwch() if msvcrt.kbhit() else ""
        import select
        fd = sys.stdin.fileno()
        if not select.select([fd], [], [], 0)[0]:
            return ""
        ch = os.read(fd, 1).decode("ascii", "ignore")
        if ch == "\x1b":
            # Drain any immediately queued CSI/escape bytes so arrow/function keys cannot leak 'p'/'q'.
            while select.select([fd], [], [], 0)[0]:
                if not os.read(fd, 1):
                    break
            return ""
        return ch

    def draw(self, *args, target=None):
        if self.active:
            columns, rows = shutil.get_terminal_size()
            frame = render(*args, columns, rows, self.color, target=target, ftp=self.ftp)
            # Synchronized update lets capable terminals swap whole frames without tearing.
            sys.stdout.write("\x1b[?2026h\x1b[H" + frame.replace("\n", "\x1b[K\r\n") + "\x1b[K\x1b[J\x1b[?2026l")
            sys.stdout.flush()

    def __exit__(self, *exc):
        try:
            if self.active:
                sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
                sys.stdout.flush()
        finally:
            if self.saved is not None:
                if os.name == "nt":
                    import ctypes
                    handle, flags, old_cp = self.saved
                    ctypes.windll.kernel32.SetConsoleMode(handle, flags)
                    if old_cp:
                        ctypes.windll.kernel32.SetConsoleOutputCP(old_cp)
                else:
                    import termios
                    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.saved)
