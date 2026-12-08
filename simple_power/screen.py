"""Behind-the-rider ASCII ride view, Zwift-style HUD and keyboard input for local terminals."""
import math
import os
import shutil
import sys

# Atmospheric daylight palette (Watopia / alpine morning clarity).
SKY_ZENITH = (18, 52, 124)
SKY_MID = (56, 118, 196)
SKY_HORIZON = (164, 210, 238)
SUN_GLOW = (255, 224, 152)
SUN_CORE = (255, 250, 216)

PANEL = (14, 18, 28)
PANEL_ALT = (22, 28, 42)
BORDER = (58, 72, 98)
INK = (240, 244, 250)
DIM = (132, 146, 168)
ORANGE = (252, 108, 28)
GOLD = (252, 206, 68)
CYAN = (96, 212, 242)
CORAL = (255, 96, 116)
MINT = (132, 220, 148)

ZONES = [
    (0.60, (132, 144, 162), "Z1 REC"),
    (0.76, (66, 154, 242), "Z2 END"),
    (0.90, (74, 204, 104), "Z3 TMP"),
    (1.05, (246, 204, 58), "Z4 THR"),
    (1.19, (250, 134, 42), "Z5 VO2"),
    (9.00, (238, 66, 72), "Z6 ANA"),
]
GRADES = [
    (-0.02, (64, 164, 232)),
    (0.01, (74, 192, 108)),
    (0.03, (168, 206, 64)),
    (0.05, (244, 204, 54)),
    (0.07, (248, 136, 40)),
    (9.00, (236, 64, 68)),
]

# Bold 4-wide 3-row digits for crisp Zwift-style power readouts.
DIGITS_WIDE = {
    "0": (" __ ", "|  |", "|__|"),
    "1": ("  . ", " /| ", "  | "),
    "2": (" __ ", " __|", "|__ "),
    "3": (" __ ", " __|", " __|"),
    "4": ("    ", "|__|", "   |"),
    "5": (" __ ", "|__ ", " __|"),
    "6": (" __ ", "|__ ", "|__|"),
    "7": (" __ ", "   /", "  / "),
    "8": (" __ ", "|__|", "|__|"),
    "9": (" __ ", "|__|", " __|"),
    "-": ("    ", " __ ", "    "),
}
DIGITS_NARROW = {
    "0": (" _ ", "| |", "|_|"),
    "1": (" . ", "/| ", " | "),
    "2": (" _ ", " _|", "|_ "),
    "3": (" _ ", " _|", " _|"),
    "4": ("   ", "|_|", "  |"),
    "5": (" _ ", "|_ ", " _|"),
    "6": (" _ ", "|_ ", "|_|"),
    "7": (" _ ", "  /", " / "),
    "8": (" _ ", "|_|", "|_|"),
    "9": (" _ ", "|_|", " _|"),
    "-": ("   ", " _ ", "   "),
}

PINES = [
    ("^",),
    ("^", "|"),
    (" ^ ", "/^\\", " | "),
    ("  ^  ", " /^\\ ", "/^^^\\", "  |  "),
    ("   ^   ", "  /^\\  ", " /^^^\\ ", "/^^^^^\\", "  |||  "),
]
OAKS = [
    ("o",),
    ("@", "|"),
    (".@.", "(@)", " | "),
    (" .@@. ", "(@@@@)", " '||' "),
    ("  .@@@.  ", " (@@@@@) ", "(@@@@@@@)", "  '|||'  "),
]

# Rear-view road cyclist sprites. Special tokens:
# C=helmet crown (curved fg), H=helmet shell, V=helmet vent, #=jersey, P=pocket seam,
# A=tucked arm/elbow, %=bib shorts, *=blinking tail light, L/R=thighs, l/r=calves/shoes, W=rear wheel
RIDER_LARGE = (
    "   .CCC.   ",
    "   (HVH)   ",
    "  ./###\\.  ",
    "  A|###|A  ",
    "   \\#P#/   ",
    "   /%%%\\   ",
    "  L| * |R  ",
    "  l| W |r  ",
    "  --=W=--  ",
)
RIDER_SMALL = (
    "   .C.   ",
    " ./###\\. ",
    " A\\#P#/A ",
    "  /%%%\\  ",
    "  L|*|R  ",
    "  -=W=-  ",
)


def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def clean(text):
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))


def _mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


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


def _hash(a, b=0):
    n = (int(a) * 73856093) ^ (int(b) * 19349663)
    return (n ^ (n >> 13)) & 0xFFFF


class Canvas:
    """Character cells with optional RGB foreground and background."""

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
        if 0 <= x < self.w and 0 <= y < self.h:
            return self.bg[y][x]
        return None

    def put(self, x, y, text, fg=None, bg=None, solid=False):
        """Write text. Spaces leave the picture underneath visible unless solid."""
        for i, char in enumerate(text):
            if solid or char != " ":
                self.set(x + i, y, char, fg, bg)

    def box(self, x, y, w, h, fill=PANEL, border=BORDER, accent=None):
        """Draw a sleek framed ASCII HUD card."""
        if w < 2 or h < 2:
            return
        for row in range(h):
            yy = y + row
            for col in range(w):
                xx = x + col
                if row == 0:
                    ch = "." if col in (0, w - 1) else "-"
                    fg = accent if (accent and col == 0) else border
                elif row == h - 1:
                    ch = "'" if col in (0, w - 1) else "-"
                    fg = accent if (accent and col == 0) else border
                elif col == 0:
                    ch = "|"
                    fg = accent or border
                elif col == w - 1:
                    ch = "|"
                    fg = border
                else:
                    ch = " "
                    fg = None
                self.set(xx, yy, ch, fg, fill)

    def text(self, color):
        def code(rgb, base):
            if rgb is None:
                return str(base + 9)
            if color == "256":
                r, g, b = (round(v / 255 * 5) for v in rgb)
                return f"{base + 8};5;{16 + 36 * r + 6 * g + b}"
            return f"{base + 8};2;{rgb[0]};{rgb[1]};{rgb[2]}"

        rows = []
        for chars, fgs, bgs in zip(self.ch, self.fg, self.bg):
            if not color:
                rows.append("".join(chars).rstrip())
                continue
            out, last = [], None
            for char, fg, bg in zip(chars, fgs, bgs):
                style = (None if char == " " else fg, bg)
                if style != last and not (char == " " and last and last[1] == bg):
                    out.append(f"\x1b[{code(style[0], 30)};{code(bg, 40)}m")
                    last = style
                out.append(char)
            rows.append("".join(out) + "\x1b[0m")
        return "\n".join(rows)


def _heading(route, distance):
    a, b = route.at(distance - 15), route.at(distance + 25)
    return math.atan2((b.lon - a.lon) * math.cos(math.radians(a.lat)), b.lat - a.lat)


def _draw_mountains(c, top, hy, W, pan, d, sun_x):
    """Draw sunlit alpine peaks and rolling foothills with sharp sloped ASCII ridges."""
    period = max(240, 3 * W)
    # Layer 1: Distant sharp alpine peaks with snowcaps and sunlit/shaded slopes.
    far_h = []
    for x in range(W):
        u = (x + pan * 0.9) * math.tau / period
        # Sharp triangular alpine ridges scaled cleanly below hy so summits stay pointed.
        p1 = 1.0 - abs(((u * 2.5 / math.pi + 0.35) % 2.0) - 1.0)
        p2 = 1.0 - abs(((u * 5.5 / math.pi + 1.25) % 2.0) - 1.0)
        p3 = 0.5 + 0.5 * math.sin(u * 9.0 + 0.7)
        h = hy * (0.14 + 0.44 * (p1 ** 1.35) + 0.24 * (p2 ** 1.2) + 0.06 * p3)
        far_h.append(max(0.0, min(hy - 1.2, h)))

    for x in range(W):
        peak = far_h[x]
        tall = int(peak)
        left_h = far_h[x - 1] if x > 0 else peak
        right_h = far_h[x + 1] if x + 1 < W else peak
        slope = right_h - left_h
        # Sun-facing slopes catch warmer slate-lavender light; leeward slopes sit in cool indigo shade.
        sun_side = (slope > 0.02 and sun_x < x) or (slope < -0.02 and sun_x > x)
        if abs(slope) <= 0.02:
            sun_side = abs(x - sun_x) < W * 0.35
        top_col = (146, 162, 212) if sun_side else (88, 102, 154)
        bot_col = (162, 188, 224) if sun_side else (126, 150, 196)
        snow_col = (244, 248, 255) if sun_side else (206, 220, 244)

        for y in range(hy - tall, hy):
            frac = (y - (hy - tall)) / max(1, tall)
            is_snow = peak > hy * 0.44 and frac < 0.26
            bg = _mix(snow_col, top_col, frac / 0.26) if is_snow else _mix(top_col, bot_col, frac)
            if is_snow and frac < 0.14:
                ch = "/" if slope > 0.14 else "\\" if slope < -0.14 else "^"
                fg = (255, 255, 255) if sun_side else (224, 234, 252)
            elif (x + y) % 5 == 0 and abs(slope) > 0.16:
                ch = "/" if slope > 0 else "\\"
                fg = _mix(bg, (255, 255, 255) if sun_side else (44, 54, 92), 0.26)
            else:
                ch, fg = " ", None
            c.set(x, top + y, ch, fg, bg)

        # Clean crisp silhouette edge right along the peak ridge.
        edge_y = hy - tall - 1
        if tall >= 1 and edge_y >= 0:
            edge_fg = snow_col if peak > hy * 0.44 else _mix(top_col, (230, 240, 255), 0.4)
            if peak >= left_h and peak >= right_h and (peak - min(left_h, right_h)) > 0.06:
                ch = "^"
            elif slope > 0.18:
                ch = "/"
            elif slope < -0.18:
                ch = "\\"
            elif (peak % 1.0) >= 0.45:
                ch = "_"
            else:
                continue
            c.set(x, top + edge_y, ch, edge_fg)

    # Layer 2: Closer lush forested foothills with smooth rolling contours and treeline texture.
    near_h = []
    for x in range(W):
        u = (x + pan * 1.8 + d * 0.035) * math.tau / period
        h = hy * (0.11 + 0.13 * math.sin(3.0 * u + 0.5) + 0.07 * math.sin(7.0 * u + 2.1) + 0.03 * math.cos(13.0 * u))
        near_h.append(max(0.0, min(hy * 0.44, h)))

    for x in range(W):
        peak = near_h[x]
        tall = int(peak)
        left_h = near_h[x - 1] if x > 0 else peak
        right_h = near_h[x + 1] if x + 1 < W else peak
        slope = right_h - left_h
        sun_side = (slope > 0 and sun_x < x) or (slope < 0 and sun_x > x)
        hill_top = (62, 134, 86) if sun_side else (42, 102, 74)
        hill_bot = (98, 162, 106) if sun_side else (74, 134, 96)
        for y in range(hy - tall, hy):
            frac = (y - (hy - tall)) / max(1, tall)
            bg = _mix(hill_top, hill_bot, frac)
            tex = _hash(x + int(pan * 1.8), y)
            if y == hy - tall and tex % 3 == 0:
                c.set(x, top + y, "^", _mix(hill_top, (172, 224, 144), 0.45), bg)
            elif tex % 7 == 0:
                c.set(x, top + y, "," if tex & 1 else ".", _mix(bg, (186, 232, 158), 0.35), bg)
            else:
                c.set(x, top + y, " ", None, bg)
        edge_y = hy - tall - 1
        if peak > 0.42 and edge_y >= 0:
            fg = _mix(hill_top, (164, 218, 140), 0.38)
            ch = "/" if slope > 0.22 else "\\" if slope < -0.22 else "_"
            c.set(x, top + edge_y, ch, fg)


def _draw_arch(c, top, hy, left, right, y, tall, label, accent, laser=False):
    """Draw a Zwift-style overhead arch (lap banner or glowing workout interval gate)."""
    left_x, right_x = max(0, left), min(c.w - 1, right)
    if right_x - left_x < 4:
        return
    bar_y = max(top, y - tall)
    pillar_bg = _mix(accent, PANEL, 0.45) if laser else (58, 66, 82)
    pillar_fg = _mix(accent, INK, 0.55) if laser else INK
    for yy in range(bar_y + 1, min(c.h, y + 1)):
        c.set(left_x, yy, "|" if not laser else ":", pillar_fg, pillar_bg)
        c.set(right_x, yy, "|" if not laser else ":", pillar_fg, pillar_bg)
    if laser:
        # Subtle glowing laser curtain across the top under the arch beam.
        beam_y = bar_y + 1
        if beam_y < y:
            for xx in range(left_x + 1, right_x):
                bg = c.get_bg(xx, beam_y)
                glow = _mix(bg or PANEL, accent, 0.35)
                c.set(xx, beam_y, ":" if (xx % 2 == 0) else ".", _mix(accent, INK, 0.4), glow)
    span = right_x - left_x + 1
    inner = max(0, span - 2)
    c.put(left_x, bar_y, "+" + "=" * inner + "+", INK, accent, solid=True)
    if inner > 0 and label:
        banner = f" {label} " if len(label) + 2 <= inner else label[:inner].center(inner)
        bright_bg = (accent[0] * 299 + accent[1] * 587 + accent[2] * 114) > 155000
        c.put(left_x + 1 + (inner - len(banner)) // 2, bar_y, banner, PANEL if bright_bg else INK, accent, solid=True)


def _draw_rider(c, top, H, ride, grade, paused):
    """Draw a sculpted rear-view road cyclist with cadence leg animation and cast shadow."""
    large = H >= 16
    art = RIDER_LARGE if large else RIDER_SMALL
    # Subtle out-of-the-saddle sway on steep climbs while pedaling.
    phase = 0
    sway = 0
    if ride.cadence and not paused:
        phase = int(ride.elapsed * ride.cadence / 15) % 4
        if grade >= 0.06 and ride.watts and ride.watts >= 170:
            sway = (-1, 0, 1, 0)[phase]
    x = c.w // 2 - len(art[0]) // 2 + sway
    y = top + H - len(art)

    # Blinking red Garmin Varia-style rear tail light.
    blink = (not paused) and (int(ride.elapsed * 3.5) % 2 == 0)
    tail_fg = (255, 72, 72) if blink else (150, 34, 40)
    jersey_hi = (255, 198, 134)
    jersey_mid = ORANGE
    jersey_dark = (196, 68, 16)
    helmet_bg = (232, 238, 248)
    helmet_fg = (126, 138, 158)
    skin_fg = (242, 196, 160)
    bib_bg = (24, 28, 38)
    bib_fg = (84, 92, 112)
    tire_bg = (16, 18, 24)
    rim_fg = (182, 192, 210) if (phase % 2 == 0) else (126, 136, 156)

    for j, line in enumerate(art):
        for i, token in enumerate(line):
            if token == " ":
                continue
            cx, cy = x + i, y + j
            road_bg = c.get_bg(cx, cy)
            if token == "C":
                c.set(cx, cy, "_", (236, 242, 252), road_bg)
            elif token == "H":
                c.set(cx, cy, "=", helmet_fg, helmet_bg)
            elif token == "V":
                c.set(cx, cy, "-", (62, 72, 92), (186, 196, 214))
            elif token == "#":
                # Subtle cylindrical torso shading: brighter center, deeper sides.
                center_dist = abs(i - len(line) / 2)
                bg = jersey_mid if center_dist < 2.2 else jersey_dark
                c.set(cx, cy, ":" if center_dist < 1.2 else "#", jersey_hi, bg)
            elif token == "P":
                c.set(cx, cy, "|", (142, 42, 12), jersey_dark)
            elif token == "A":
                c.set(cx, cy, "(" if i < len(line) // 2 else ")", skin_fg, road_bg)
            elif token == "%":
                c.set(cx, cy, ":", bib_fg, bib_bg)
            elif token == "*":
                c.set(cx, cy, "*" if blink else ".", tail_fg, (58, 18, 24) if blink else tire_bg)
            elif token == "W":
                c.set(cx, cy, "|" if (j == len(art) - 1) else ":", rim_fg, tire_bg)
            elif token in ("L", "R"):
                # Upper thigh / knee position shifts with cadence phase.
                down = (token == "L" and phase in (0, 1)) or (token == "R" and phase in (2, 3))
                ch = "|" if down else ("/" if token == "L" else "\\")
                c.set(cx, cy, ch, skin_fg, road_bg)
            elif token in ("l", "r"):
                # Lower calf & cycling shoe alternating on the pedal stroke.
                down = (token == "l" and phase == 0) or (token == "r" and phase == 2)
                up = (token == "l" and phase == 2) or (token == "r" and phase == 0)
                if down:
                    c.set(cx, cy, "_", (246, 248, 255), (36, 40, 52))
                elif up:
                    c.set(cx, cy, "'", skin_fg, road_bg)
                else:
                    c.set(cx, cy, "/" if token == "l" else "\\", skin_fg, road_bg)
            elif token in ("-", "=") and j == len(art) - 1:
                # Soft dark cast shadow on the road directly beneath the bike.
                shadow_bg = _mix(road_bg or (48, 52, 62), (14, 16, 22), 0.55 if token == "=" else 0.35)
                c.set(cx, cy, " ", None, shadow_bg)
            else:
                fg = (232, 238, 248) if j < 2 else (142, 150, 166) if j >= len(art) - 3 else jersey_hi
                c.set(cx, cy, token, fg, road_bg)


def _scene(c, top, H, route, ride, paused, step=None, workout=None, ftp=None):
    """Sky, sunlit mountains, perspective 3D road, trees, arches and rear-view rider."""
    W, d = c.w, ride.distance
    pos = route.at(d)
    grade = pos.grade
    # Look ahead slightly on the course to reflect approaching hill crests in horizon pitch.
    ahead_grade = (route.at(d + 70).elevation - pos.elevation) / 70.0
    visual_grade = 0.6 * grade + 0.4 * ahead_grade
    head = _heading(route, d)
    turn = (_heading(route, d + 80) - head + math.pi) % math.tau - math.pi
    curve = max(-1.0, min(1.0, turn / 0.65))
    hy = max(5, min(H - 5, round(H * (0.45 - max(-0.09, min(0.09, visual_grade)) * 1.25))))
    ground = H - hy
    period = max(240, 3 * W)
    pan = head / math.tau * period

    # Keep sun smoothly panning across the visible sky band.
    sun_x = round((W * 0.62 - pan * 0.35) % (W + 40)) - 20
    sun_y = max(2, min(hy - 3, round(hy * 0.42)))

    # 1. Sky gradient with warm radial glow around the sun.
    for y in range(hy):
        t = y / max(1, hy - 1)
        base_sky = _mix(SKY_ZENITH, SKY_MID, t * 2) if t < 0.5 else _mix(SKY_MID, SKY_HORIZON, (t - 0.5) * 2)
        for x in range(W):
            dist_sun = math.hypot((x - sun_x) / 2.2, (y - sun_y))
            if dist_sun < 14:
                glow = max(0.0, 1.0 - dist_sun / 14.0) ** 2
                bg = _mix(base_sky, SUN_GLOW, glow * 0.55)
            else:
                bg = base_sky
            c.set(x, top + y, " ", None, bg)

    # Crisp glowing sun disc.
    for yy in range(-2, 3):
        for xx in range(-4, 5):
            r = (xx / 2.2) ** 2 + yy ** 2
            sy = sun_y + yy
            sx = sun_x + xx
            if 0 <= sx < W and 0 <= sy < hy:
                if r <= 1.1:
                    c.set(sx, top + sy, "O" if r <= 0.4 else "*", SUN_CORE, (255, 232, 138))
                elif r <= 2.7:
                    c.set(sx, top + sy, "." if r > 1.8 else "*", (255, 246, 204), _mix(c.get_bg(sx, top + sy) or SKY_MID, SUN_GLOW, 0.55))

    # Soft layered cumulus clouds drifting gently across the sky.
    cloud_shapes = (
        ("   .--~~--.  ", " .(        ).", "(___.____.__)"),
        ("  .--~-. ", ".(      ).", "`------' "),
    )
    for k in range(4):
        cx = round((period * k / 4 + 31 * k + ride.elapsed * 0.4 - pan * 0.55) % period) - 18
        cy = max(1, min(hy - 4, 1 + (k % 3)))
        shape = cloud_shapes[k % len(cloud_shapes)]
        for j, row in enumerate(shape):
            if cy + j < hy - 1:
                fg = (250, 252, 255) if j == 0 else (232, 242, 252) if j == 1 else (196, 218, 240)
                c.put(cx, top + cy + j, row, fg)

    # 2. Sunlit alpine peaks and rolling green foothills.
    _draw_mountains(c, top, hy, W, pan, d, sun_x)

    # 3. 3D perspective road & lush striped countryside meadow.
    near = 10.0

    def depth(t):
        return near * (1.0 / t - 1.0)

    def middle(t):
        return W / 2 + curve * (1.0 - t) ** 2 * W * 0.30

    def half(t):
        return max(0.8, t * W * 0.34)

    sharp_turn = abs(curve) > 0.32
    for row in range(ground):
        y = top + hy + row
        t = (row + 1) / ground
        z = d + depth(t)
        mid, wide = middle(t), half(t)
        left, right = round(mid - wide), round(mid + wide)
        band = int(z / 7.5) % 2
        stripe = int(z / 4.0) % 2

        grass_near = (62, 146, 68) if band == 0 else (50, 128, 58)
        grass = _mix((130, 178, 134), grass_near, min(1.0, t * 1.65))
        road_near = (46, 50, 60) if stripe == 0 else (52, 56, 68)
        road = _mix((112, 120, 138), road_near, min(1.0, t * 1.65))
        shoulder = _mix((138, 144, 152), (176, 64, 56) if (sharp_turn and stripe == 0) else (218, 214, 204) if sharp_turn else (96, 98, 94), min(1.0, t * 1.5))

        for x in range(W):
            if left < x < right:
                dist_mid = abs(x - mid)
                dash = dist_mid < 0.45 + t * 0.55 and stripe == 0
                if dash:
                    c.set(x, y, "|" if t > 0.25 else ":", GOLD, road)
                else:
                    grain = _hash(round((x - mid) / max(0.08, t) / 2), int(z * 1.5))
                    if grain % 19 == 0 and t > 0.22:
                        c.set(x, y, "." if grain & 1 else ",", _mix(road, (164, 174, 192), 0.35), road)
                    else:
                        c.set(x, y, " ", None, road)
            elif x in (left, right):
                c.set(x, y, "/" if x == left else "\\", (242, 246, 252), road)
            elif (x == left - 1 or x == right + 1) and t > 0.16:
                c.set(x, y, ":" if sharp_turn else ".", _mix(shoulder, INK, 0.35), shoulder)
            else:
                tuft = _hash(round((x - mid) / max(0.08, t)), int(z / 2))
                if tuft % 53 == 0 and t > 0.28:
                    # Delicate single meadow wildflower accent.
                    c.set(x, y, "*", (248, 236, 156) if tuft & 1 else (238, 246, 255), grass)
                elif tuft % 9 == 0:
                    c.set(x, y, ",.'`"[tuft % 4], _mix(grass, (192, 234, 150), 0.45), grass)
                else:
                    c.set(x, y, " ", None, grass)

    def spot(ahead):
        t = near / (ahead + near)
        return t, top + hy - 1 + round(t * ground)

    horizon = depth(1.0 / ground)

    # 4. Zwift-style glowing Workout Interval Arch when approaching the next block!
    if step and workout and step.index is not None and step.index + 1 < len(workout.steps):
        nxt = workout.steps[step.index + 1]
        est_speed = max(ride.speed, 5.0)
        arch_ahead = step.remaining * est_speed
        if 3.0 < arch_ahead < horizon:
            t, y = spot(arch_ahead)
            left = round(middle(t) - half(t)) - 1
            right = round(middle(t) + half(t)) + 1
            tall = max(2, round(t * H * 0.72))
            nxt_w = nxt.start_watts
            arch_col = _pick_zone(nxt_w / ftp)[0] if (nxt_w and ftp) else CYAN
            label = f"{nxt.label.upper()} {round(nxt_w)}W" if nxt_w else nxt.label.upper()
            _draw_arch(c, top, hy, left, right, y, tall, label, arch_col, laser=True)

    # Lap finish banner arch.
    lap_line = math.ceil(d / route.length) * route.length - d
    if 3.0 < lap_line < horizon:
        t, y = spot(lap_line)
        left = round(middle(t) - half(t)) - 1
        right = round(middle(t) + half(t)) + 1
        tall = max(2, round(t * H * 0.72))
        _draw_arch(c, top, hy, left, right, y, tall, f"LAP {int(d / route.length) + 2}", ORANGE, laser=False)

    # 5. Roadside scenery: multi-tone pines, broadleaf oaks with ground shadows, and distance/climb posts.
    spacing = 14
    for n in range(int((d + horizon) / spacing), int(d / spacing), -1):
        ahead = n * spacing - d
        t, y = spot(ahead)
        seed = _hash(n, 7)
        if seed % 5 == 0:
            # Occasional roadside kilometre / climb chevron post near the shoulder.
            if seed % 15 == 0 and t > 0.14:
                side = 1 if seed & 16 else -1
                px = round(middle(t) + side * (half(t) + 2 + t * 2))
                c.set(px, y, "|", (196, 204, 218))
                if y - 1 >= top:
                    tag = "^" if grade >= 0.05 else "o"
                    c.set(px, y - 1, tag, ORANGE if grade >= 0.05 else INK, (54, 64, 84))
            continue
        side = 1 if seed & 64 else -1
        sprites = OAKS if seed % 3 == 0 else PINES
        art = sprites[min(len(sprites) - 1, int(t * H * 0.48))]
        x = round(middle(t) + side * (half(t) + (4 + (seed % 4) * 5) * t + 2)) - len(art[0]) // 2

        # Soft ground shadow under larger trees.
        if len(art) >= 3:
            sw = len(art[0])
            for sx in range(x + 1, x + sw):
                bg = c.get_bg(sx, y)
                if bg:
                    c.set(sx, y, None, None, _mix(bg, (18, 38, 24), 0.42))

        leaf_dark = (22, 84, 48) if sprites is PINES else (38, 108, 52)
        leaf_lit = (46, 132, 68) if sprites is PINES else (68, 154, 68)
        for j, line in enumerate(art):
            trunk = j == len(art) - 1 and len(art) > 1
            for i, char in enumerate(line):
                if char == " ":
                    continue
                if trunk:
                    c.set(x + i, y - len(art) + 1 + j, char, (124, 86, 54))
                else:
                    # Left/top boughs catch warmer sunlight; lower/right boughs sit in deeper shade.
                    lit = (i < len(line) * 0.55) or (j == 0)
                    bg = leaf_lit if lit else leaf_dark
                    fg = _mix(bg, (194, 240, 148), 0.55 if lit else 0.28)
                    c.set(x + i, y - len(art) + 1 + j, char, fg, bg)

    # 6. Speed aero lines during fast descents (>= 38 km/h).
    if ride.speed * 3.6 >= 38 and not paused:
        for k in range(3):
            ly = top + hy + 1 + (k * max(1, ground // 3))
            lx = 2 + (int(ride.elapsed * 28 + k * 7) % max(4, W // 6))
            rx = W - 4 - (int(ride.elapsed * 28 + k * 5) % max(4, W // 6))
            if ly < top + H - 1:
                c.put(lx, ly, "~-", (214, 232, 250))
                c.put(rx, ly, "-~", (214, 232, 250))

    # 7. Rear-view road cyclist centered on the tarmac.
    _draw_rider(c, top, H, ride, grade, paused)

    # 8. Clean centered Pause overlay.
    if paused:
        note = "  ||  PAUSED  -  press space to ride  "[:W]
        py = top + H // 2
        px = (W - len(note)) // 2
        c.put(px, py, note, PANEL, GOLD, solid=True)


def _hud(c, top, H, route, ride, pos, zone, zone_tag, effort, lap, target=None):
    """Zwift / MyWhoosh-inspired floating HUD leaving the central horizon wide open."""
    W = c.w

    def val(number):
        return "--" if number is None else str(round(number))

    # 1. Top-Left: Unified Power & Bio Card with zone-coloured left accent bar.
    wide_digits = W >= 86
    digits = DIGITS_WIDE if wide_digits else DIGITS_NARROW
    dw = 4 if wide_digits else 3
    watts = "---" if ride.watts is None else f"{round(ride.watts):3}"
    big = [" ".join(digits.get(ch, (" " * dw,) * 3)[j] for ch in watts) for j in range(3)]
    # Card dimensions: border + space + big_digits + " W" + " | " + 11-char bio + border
    big_w = len(big[0])
    bio_w = 11
    card_w = min(W - 2, big_w + bio_w + 8)
    tall_card = H >= 12
    card_h = 5 if tall_card else 4
    c.box(1, top, card_w, card_h, fill=PANEL, border=BORDER, accent=zone)
    if not tall_card:
        # On very short screens, clear the bottom border line so the 3 digit rows fit cleanly.
        c.put(2, top + 3, " " * max(0, card_w - 2), None, PANEL, solid=True)

    # Card header label embedded in top border.
    hdr = f" POWER {zone_tag} " if zone_tag else " POWER "
    c.put(3, top, hdr[:max(0, card_w - 4)], _mix(zone, INK, 0.42), PANEL, solid=True)

    # Illuminated power digits with subtle zone-tinted glow background.
    digit_bg = _mix(PANEL, zone, 0.18)
    digit_fg = _mix(zone, (255, 255, 255), 0.65)
    bio_rows = [
        (f"<3 {val(ride.hr):>3} bpm", CORAL),
        (f"() {val(ride.cadence):>3} rpm", CYAN),
        (effort[:bio_w], GOLD if effort.startswith("ERG") else MINT if effort == "FREE RIDE" else INK),
    ]
    sep_x = 3 + big_w + 3
    for j in range(3):
        ry = top + 1 + j
        c.put(2, ry, " " + big[j] + " ", digit_fg, digit_bg, solid=True)
        if j == 1:
            c.set(3 + big_w + 1, ry, "W", DIM, PANEL)
        if sep_x < card_w:
            c.set(sep_x, ry, "|", BORDER, PANEL)
            c.put(sep_x + 2, ry, bio_rows[j][0].ljust(bio_w)[:bio_w], bio_rows[j][1], PANEL, solid=True)

    # Optional ERG target / Power-Zone mini gauge on bottom border of tall cards.
    if tall_card and card_w >= 26:
        if target is not None and ride.watts is not None:
            diff = round(ride.watts - target)
            if abs(diff) <= 5:
                gauge = " [=== ON TARGET ===] "
                gcol = MINT
            elif diff < 0:
                gauge = f" [<< {diff:+d} W  PUSH ] "
                gcol = CYAN
            else:
                gauge = f" [ EASE  {diff:+d} W >>] "
                gcol = ORANGE
            c.put(3, top + card_h - 1, gauge[:card_w - 5], gcol, PANEL, solid=True)
        elif zone_tag:
            # 6-segment mini zone strip along bottom border.
            zx = 3
            for _, zc, zt in ZONES:
                active = (zt == zone_tag)
                token = f"[{zt[:2]}]" if active else f" {zt[:2]} "
                if zx + len(token) < card_w:
                    c.put(zx, top + card_h - 1, token, INK if active else DIM, zc if active else PANEL, solid=True)
                zx += len(token)

    # 2. Top-Right: Grade & Route Minimap Card.
    steep = _pick_grade(pos.grade)
    slope_icon = "/'" if pos.grade >= 0.04 else "/ " if pos.grade >= 0.01 else "\\ " if pos.grade <= -0.02 else "--"
    show_map = W >= 96 and H >= 17
    rw = 22 if show_map else 16
    rx = W - rw - 1
    if rx > 1 + card_w + 1:
        rh = 10 if show_map else 4
        c.box(rx, top, rw, rh, fill=PANEL, border=BORDER, accent=steep)
        c.put(rx + 2, top, f" GRADE LAP {lap} "[:rw - 3], DIM, PANEL, solid=True)
        grade_str = f" {slope_icon} {pos.grade:+5.1%} "
        c.put(rx + 2, top + 1, grade_str[:rw - 3], steep, _mix(PANEL, steep, 0.16), solid=True)
        if show_map:
            c.put(rx + rw - 7, top + 1, f"{pos.elevation:4.0f}m ", DIM, PANEL, solid=True)
            # Clean separator + continuous Route Minimap inside the unified right card.
            c.put(rx + 1, top + 2, "-" * (rw - 2), BORDER, PANEL, solid=True)
            c.put(rx + 3, top + 2, " COURSE ", DIM, PANEL, solid=True)
            mw, mh = rw - 2, rh - 4
            pts = [route.at(route.length * i / 360) for i in range(360)]
            scale = math.cos(math.radians(pts[0].lat))
            xs, ys = [p.lon * scale for p in pts], [p.lat for p in pts]
            span = max(max(xs) - min(xs), (max(ys) - min(ys)) * (mw - 2) / max(1, mh - 1) / 2, 1e-9)
            mid_x, mid_y = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

            def cell(px, py):
                cx = round(rx + 1 + mw / 2 + (px - mid_x) / span * (mw - 3))
                cy = round(top + 3 + (mh - 1) / 2 - (py - mid_y) / span * (mw - 3) / 2)
                return max(rx + 1, min(rx + rw - 2, cx)), max(top + 3, min(top + rh - 2, cy))

            along_frac = (ride.distance % route.length) / route.length
            for idx, (px, py) in enumerate(zip(xs, ys)):
                pt_frac = idx / len(xs)
                col = CYAN if pt_frac <= along_frac else (104, 124, 158)
                c.set(*cell(px, py), ":" if pt_frac <= along_frac else ".", col, PANEL)
            # Mark start/finish line and bright glowing rider marker.
            c.set(*cell(xs[0], ys[0]), "+", MINT, PANEL)
            rcx, rcy = cell(pos.lon * scale, pos.lat)
            c.set(rcx, rcy, "@", INK, ORANGE)
        else:
            c.put(rx + 2, top + 2, f"{pos.elevation:4.0f} m ASL"[:rw - 3], INK, PANEL, solid=True)

    # 3. Top-Center: Sleek Zwift-style Speed / Distance / Climb Pill (leaves the horizon completely open!).
    pill = f" {ride.speed * 3.6:4.1f} km/h | {ride.distance / 1000:5.2f} km | ^{ride.gain:4.0f}m "
    avail_left = 1 + card_w + 1
    avail_right = rx - 1 if rx > avail_left else W - 1
    avail = avail_right - avail_left
    if avail >= len(pill) + 2:
        px = avail_left + (avail - len(pill) - 2) // 2
        c.put(px, top, "[" + pill + "]", INK, PANEL_ALT, solid=True)
        # Highlight speed in crisp white and ascent in mint.
        c.put(px + 1, top, f" {ride.speed * 3.6:4.1f} km/h", (255, 255, 255), PANEL_ALT, solid=True)
        climb_pos = pill.rfind("^")
        if climb_pos >= 0:
            c.put(px + 1 + climb_pos, top, pill[climb_pos:], MINT, PANEL_ALT, solid=True)
    elif avail >= 18:
        compact_pill = f" {ride.speed * 3.6:4.1f}k | {ride.distance / 1000:4.2f}km "
        if avail >= len(compact_pill) + 2:
            px = avail_left + (avail - len(compact_pill) - 2) // 2
            c.put(px, top, "[" + compact_pill + "]", INK, PANEL_ALT, solid=True)


def _elevation_chart(c, top, rows, values, marker, colors):
    """Smooth gradient-filled elevation profile with zero floating-dot artifacts."""
    low = min(values)
    span = max(values) - low or 1.0
    n = len(values)
    levels = [(v - low) / span * rows for v in values]

    for x, exact in enumerate(levels):
        full = int(exact)
        frac = exact - full
        # Keep every point visible at least on the bottom baseline.
        if full == 0 and frac < 0.15:
            frac = 0.15
        ridden = x <= marker
        base = colors[x] if ridden else _mix(colors[x], PANEL, 0.48)
        prev_lvl = levels[x - 1] if x > 0 else exact
        next_lvl = levels[x + 1] if x + 1 < n else exact
        slope = next_lvl - prev_lvl

        # Clear column background to clean dark panel first.
        for r in range(rows):
            c.set(x, top + r, " ", None, PANEL)

        # Fill all solid cells below the crest with subtle depth gradient.
        for r in range(min(full, rows)):
            y = top + rows - 1 - r
            depth_t = r / max(1, rows - 1)
            bg = _mix(_mix(base, PANEL, 0.45), _mix(base, PANEL, 0.12), depth_t)
            fg = _mix(base, INK, 0.35 if ridden else 0.12)
            c.set(x, y, ":" if ridden else ".", fg, bg)

        # Crisp surface crest cell: bottom-hugging glyph on low frac, tinted fill on high frac.
        if full < rows and frac >= 0.12:
            y = top + rows - 1 - full
            if frac >= 0.55:
                bg = _mix(base, PANEL, 0.18)
                fg = _mix(base, INK, 0.55 if ridden else 0.25)
                ch = "/" if slope > 0.22 else "\\" if slope < -0.22 else "~" if frac >= 0.80 else "-"
                c.set(x, y, ch, fg, bg)
            else:
                fg = _mix(base, INK, 0.45 if ridden else 0.20)
                ch = "/" if slope > 0.30 else "\\" if slope < -0.30 else "_"
                c.set(x, y, ch, fg, PANEL)

        # Glowing rider position cursor beam.
        if x == marker:
            top_r = min(rows - 1, full if frac >= 0.12 else max(0, full - 1))
            for r in range(top_r + 1):
                y = top + rows - 1 - r
                if r == top_r:
                    c.set(x, y, "@", INK, ORANGE)
                else:
                    c.set(x, y, "|", (255, 255, 255), _mix(base, ORANGE, 0.35))


def _interval_chart(c, top, rows, values, marker, colors, active_range=None):
    """Sleek Zwift-style power-zone interval bars with active-block highlight."""
    peak = max(values) or 1.0
    a_start, a_end = active_range if active_range else (-1, -1)

    for x, value in enumerate(values):
        for r in range(rows):
            c.set(x, top + r, " ", None, PANEL)
        if value <= 0:
            if x == marker:
                c.set(x, top + rows - 1, "@", INK, ORANGE)
            continue
        exact = value / peak * rows
        height = max(1, min(rows, math.ceil(exact)))
        ridden = x <= marker
        in_active = a_start <= x <= a_end
        if ridden:
            base = colors[x]
        elif in_active:
            base = _mix(colors[x], PANEL, 0.22)
        else:
            base = _mix(colors[x], PANEL, 0.54)

        for r in range(height):
            y = top + rows - 1 - r
            is_top = (r == height - 1)
            depth_t = r / max(1, rows - 1)
            bg = _mix(_mix(base, PANEL, 0.38), base, 0.4 + 0.6 * depth_t)
            if x == marker:
                c.set(x, y, "@" if is_top else "|", INK, ORANGE if is_top else _mix(base, INK, 0.3))
            elif is_top:
                c.set(x, y, "=", _mix(base, INK, 0.55 if (ridden or in_active) else 0.25), bg)
            else:
                c.set(x, y, "|" if (ridden or in_active) else ":", _mix(base, INK, 0.22), bg)


def render(route, ride, workout, mode, paused, width, height, color=False, target=None, ftp=None):
    w = max(1, min(180, width - 1))
    pos = route.at(ride.distance)
    lap = int(ride.distance / route.length) + 1
    step = workout.at(ride.elapsed) if workout else None
    if workout and not ftp:
        ftp = max((s.start_watts or 0 for s in workout.steps), default=0) or 200
    if ftp and ride.watts is not None:
        zone, zone_tag = _pick_zone(ride.watts / ftp)
    elif ride.watts is not None:
        zone, zone_tag = _pick_zone(ride.watts / 200.0)
    else:
        zone, zone_tag = INK, ""

    def val(number):
        return "--" if number is None else str(round(number))

    state = "PAUSED" if paused else mode.upper()
    timer = clock(ride.elapsed)
    controls = "[space] pause / resume    [q] save & finish"

    if height < 17 or w < 57:
        rows = [
            (f"SIMPLE POWER  {state}"[:max(0, w - len(timer) - 1)].ljust(w - len(timer)) + timer, ORANGE),
            (f"{route.name}  /  LAP {lap}", INK),
            (f"{val(ride.watts)} W   {val(ride.cadence)} rpm   {val(ride.hr)} bpm", zone),
            (f"{ride.speed * 3.6:.1f} km/h   {ride.distance / 1000:.2f} km", INK),
            (f"{pos.grade:+.1%} grade   {ride.gain:.0f} m up   {pos.elevation:.0f} m alt", _pick_grade(pos.grade)),
        ]
        if step:
            effort = f"{target} W" if target is not None else "self-paced"
            rows.append((f"{clock(math.ceil(step.remaining))}  {effort}  {step.label}", GOLD))
        rows.append(("[space] pause/resume  [q] save & quit", DIM))
        rows = rows[:max(1, height - 2)] if len(rows) >= height else rows
        c = Canvas(w, len(rows))
        for y, (text, fg) in enumerate(rows):
            c.put(0, y, clean(text)[:w], fg)
        return c.text(color)

    chart = 2 if height < 22 else 3 if height < 32 else 4 if height < 44 else 5
    bars = chart if workout and height >= 22 else 0
    scene = height - 4 - chart - (1 + bars if workout else 0)
    c = Canvas(w, height - 1)

    def bar(y, left, right, fg, bg=PANEL_ALT):
        left = clean(left)[:max(0, w - len(right) - 1)]
        c.put(0, y, left.ljust(w - len(right)) + right, fg, bg, solid=True)

    # Top header bar.
    title = f" SIMPLE POWER  |  {state}  |  {route.name}  |  LAP {lap}" + (f"  |  {workout.name}" if workout else "")
    bar(0, title, f" {timer} ", INK, (18, 24, 36))
    c.put(1, 0, "SIMPLE POWER", ORANGE)
    c.put(w - len(timer) - 1, 0, timer, GOLD if paused else (255, 255, 255))

    # 3D world scene + floating Zwift-style HUD.
    _scene(c, 1, scene, route, ride, paused, step=step, workout=workout, ftp=ftp)
    effort = "FREE RIDE" if not step else f"ERG {target} W" if target is not None else "SELF-PACED"
    _hud(c, 1, scene, route, ride, pos, zone, zone_tag, effort, lap, target=target)

    # Elevation profile band.
    y = 1 + scene
    along = ride.distance % route.length
    lap_ascent = route.gain_between(0, route.length)
    bar(
        y,
        f" PROFILE  {along / 1000:.2f} / {route.length / 1000:.2f} km  |  {pos.elevation:.0f} m ASL  |  +{lap_ascent:.0f} m/lap",
        f" {pos.grade:+.1%} ",
        MINT,
        PANEL_ALT,
    )
    c.put(w - len(f" {pos.grade:+.1%} "), y, f" {pos.grade:+.1%} ", _pick_grade(pos.grade), PANEL_ALT, solid=True)
    samples = [route.at(route.length * i / (w - 1)) for i in range(w)]
    climb = [
        _pick_grade(
            (samples[min(w - 1, i + 1)].elevation - samples[max(0, i - 1)].elevation)
            / (route.length * 2 / (w - 1))
        )
        for i in range(w)
    ]
    _elevation_chart(c, y + 1, chart, [p.elevation for p in samples], round(along / route.length * (w - 1)), climb)
    y += 1 + chart

    # Workout interval strip & bar chart.
    if step:
        label = "SELF-PACED" if target is None else f"{target} W"
        number = step.index + 1 if step.index is not None else len(workout.steps)
        left_txt = f" BLOCK {number}/{len(workout.steps)}  |  {step.label}  |  {label}  |  {clock(math.ceil(step.remaining))} left"
        if number < len(workout.steps):
            nxt = workout.steps[number]
            nxt_w = "self-paced" if nxt.start_watts is None else f"{round(nxt.start_watts)} W"
            left_txt += f"  >>  next {nxt.label} {nxt_w} ({clock(nxt.duration)})"
        # Mini block progress bar on the right side of the workout header.
        step_dur = workout.steps[step.index].duration if step.index is not None else 1.0
        prog = max(0.0, min(1.0, 1.0 - step.remaining / max(0.1, step_dur)))
        filled = round(prog * 8)
        prog_bar = f" [{'=' * filled}{'>' if filled < 8 else ''}{'.' * max(0, 7 - filled)}] " if w >= 92 else ""
        bar(y, left_txt, prog_bar, GOLD, PANEL_ALT)
        if bars:
            values = [workout.at(workout.duration * i / w).watts or 0 for i in range(w)]
            marker = min(w - 1, int(ride.elapsed / workout.duration * w))
            # Find the column span of the currently active interval block.
            active_range = None
            if step.index is not None:
                start_t = sum(s.duration for s in workout.steps[:step.index])
                end_t = start_t + workout.steps[step.index].duration
                active_range = (
                    min(w - 1, int(start_t / workout.duration * w)),
                    min(w - 1, int(end_t / workout.duration * w)),
                )
            _interval_chart(
                c,
                y + 1,
                bars,
                values,
                marker,
                [_pick_zone(v / ftp)[0] for v in values],
                active_range=active_range,
            )
        y += 1 + bars

    bar(y, " " + controls, f" {zone_tag} " if zone_tag else "", GOLD if paused else DIM, PANEL)
    return c.text(color)


class Terminal:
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
                    self.saved = (handle, flags.value)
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
        return os.read(fd, 1).decode("ascii", "ignore") if select.select([fd], [], [], 0)[0] else ""

    def draw(self, *args, target=None):
        if self.active:
            columns, rows = shutil.get_terminal_size()
            frame = render(*args, columns, rows, self.color, target=target, ftp=self.ftp)
            # Synchronized update, so capable terminals swap whole frames without tearing.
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
                    ctypes.windll.kernel32.SetConsoleMode(*self.saved)
                else:
                    import termios
                    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.saved)
