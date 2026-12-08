"""Behind-the-rider HD terminal world (half-block 3D + Braille minimap + Zwift HUD) and ASCII fallback."""
import math
import os
import shutil
import sys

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

ZONES = [
    (0.60, (132, 146, 168), "Z1 REC"),
    (0.76, (62, 156, 246), "Z2 END"),
    (0.90, (70, 206, 106), "Z3 TMP"),
    (1.05, (248, 206, 56), "Z4 THR"),
    (1.19, (252, 132, 40), "Z5 VO2"),
    (9.00, (240, 64, 72), "Z6 ANA"),
]
GRADES = [
    (-0.02, (62, 168, 238)),
    (0.01, (72, 196, 110)),
    (0.03, (170, 208, 62)),
    (0.05, (246, 204, 52)),
    (0.07, (250, 134, 38)),
    (9.00, (238, 62, 68)),
]

# Chunky half-block 3-row bold LED numerals (4 columns wide) for HD mode.
HD_DIGITS_WIDE = {
    "0": ("▄▀▀▄", "█  █", "▀▄▄▀"),
    "1": (" ▄█ ", "  █ ", " ▄█▄"),
    "2": ("▀▀▀█", "▄▀▀▀", "█▄▄▄"),
    "3": ("▀▀▀█", " ▀▀█", "▄▄▄█"),
    "4": ("█  █", "▀▀▀▀", "   █"),
    "5": ("█▀▀▀", "▀▀▀▄", "▄▄▄█"),
    "6": ("█▀▀▀", "█▀▀▄", "▀▄▄▀"),
    "7": ("▀▀▀█", "  █ ", " █  "),
    "8": ("▄▀▀▄", "▄▀▀▄", "▀▄▄▀"),
    "9": ("▄▀▀▄", "▀▄▄█", "▄▄▄▀"),
    "-": ("    ", "▀▀▀▀", "    "),
}
HD_DIGITS_NARROW = {
    "0": ("▄▀▄", "█ █", "▀▄▀"),
    "1": ("▄█ ", " █ ", "▄█▄"),
    "2": ("▀▀█", "▄▀▀", "█▄▄"),
    "3": ("▀▀█", " ▀█", "▄▄█"),
    "4": ("█ █", "▀▀█", "  █"),
    "5": ("█▀▀", "▀▀▄", "▄▄█"),
    "6": ("█▀▀", "█▀▄", "▀▄▀"),
    "7": ("▀▀█", " █ ", " █ "),
    "8": ("▄▀▄", "▄▀▄", "▀▄▀"),
    "9": ("▄▀▄", "▀▄█", "▄▄▀"),
    "-": ("   ", "▀▀▀", "   "),
}

# Pure ASCII digits for NO_COLOR / dumb-terminal fallback.
ASCII_DIGITS = {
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

# Deterministic AI virtual pacer cyclists spaced around the course (name, offset m, speed m/s, jersey RGB).
PACERS = [
    ("Tanner", 475.0, 3.0, (56, 178, 248)),
    ("C. Pace", 1180.0, 5.2, (238, 76, 152)),
    ("M. Tempo", 2420.0, 6.4, (66, 214, 152)),
    ("K. Climb", 3850.0, 4.6, (176, 118, 250)),
    ("J. Sprint", 5100.0, 8.2, (248, 198, 54)),
]

BLOCKS = " ▁▂▃▄▅▆▇█"
# 2x2 sub-pixel quadrant blocks (bit0=TL, bit1=TR, bit2=BL, bit3=BR) — supported in every monospace font.
QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"


def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def clean(text):
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))


def _mix(a, b, t):
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    return (
        int(a[0] + (b[0] - a[0]) * t + 0.5),
        int(a[1] + (b[1] - a[1]) * t + 0.5),
        int(a[2] + (b[2] - a[2]) * t + 0.5),
    )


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
    """Character cells with optional 24-bit RGB foreground and background."""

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
        for i, char in enumerate(text):
            if solid or char != " ":
                self.set(x + i, y, char, fg, bg)

    def glass_box(self, x, y, w, h, pb=None, top_row=1, fill=PANEL, border=BORDER, accent=None, alpha=0.86):
        """Draw a sleek rounded Unicode card with translucent glass fill and drop shadow over the pixel buffer."""
        if w < 2 or h < 2:
            return
        # Soft drop shadow on the scene right and bottom of the card.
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
            for col in range(w):
                xx = x + col
                bg = fill
                if pb is not None and 0 <= xx < pb.w and 0 <= (yy - top_row) * 2 + 1 < pb.h:
                    py = (yy - top_row) * 2
                    under = _mix(pb.px[py][xx], pb.px[py + 1][xx], 0.5)
                    bg = _mix(under, fill, alpha)
                if row == 0:
                    ch = "╭" if col == 0 else "╮" if col == w - 1 else "─"
                    fg = accent if (accent and col == 0) else border
                elif row == h - 1:
                    ch = "╰" if col == 0 else "╯" if col == w - 1 else "─"
                    fg = accent if (accent and col == 0) else border
                elif col == 0:
                    ch = "┃" if accent else "│"
                    fg = accent or border
                elif col == w - 1:
                    ch = "│"
                    fg = border
                else:
                    ch = " "
                    fg = None
                self.set(xx, yy, ch, fg, bg)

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


class PixelBuffer:
    """2x-vertical square-pixel RGB framebuffer rendered to half-block ('▀') terminal cells."""

    def __init__(self, width, rows):
        self.w = width
        self.rows = rows
        self.h = rows * 2
        self.px = [[SKY_MID] * width for _ in range(self.h)]

    def set_px(self, x, y, rgb):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][x] = rgb

    def blend_px(self, x, y, rgb, alpha):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][x] = _mix(self.px[y][x], rgb, alpha)

    def fill_ellipse(self, cx, cy, rx, ry, rgb, alpha=1.0):
        if rx <= 0 or ry <= 0:
            return
        x0 = max(0, int(cx - rx))
        x1 = min(self.w - 1, int(cx + rx + 1))
        y0 = max(0, int(cy - ry))
        y1 = min(self.h - 1, int(cy + ry + 1))
        inv_rx = 1.0 / rx
        inv_ry = 1.0 / ry
        for y in range(y0, y1 + 1):
            dy = (y - cy) * inv_ry
            dy2 = dy * dy
            if dy2 > 1.0:
                continue
            row = self.px[y]
            for x in range(x0, x1 + 1):
                dx = (x - cx) * inv_rx
                d2 = dx * dx + dy2
                if d2 <= 1.0:
                    if alpha >= 0.99:
                        row[x] = rgb
                    else:
                        # Soft feathering near the ellipse edge.
                        edge = min(1.0, (1.0 - d2) * 2.5)
                        row[x] = _mix(row[x], rgb, alpha * edge)

    def blit(self, canvas, top_row):
        for r in range(self.rows):
            top_line = self.px[r * 2]
            bot_line = self.px[r * 2 + 1]
            cy = top_row + r
            if cy >= canvas.h:
                break
            ch_row = canvas.ch[cy]
            fg_row = canvas.fg[cy]
            bg_row = canvas.bg[cy]
            for x in range(min(self.w, canvas.w)):
                tcol = top_line[x]
                bcol = bot_line[x]
                if tcol == bcol:
                    ch_row[x] = " "
                    fg_row[x] = None
                    bg_row[x] = bcol
                else:
                    ch_row[x] = "▀"
                    fg_row[x] = tcol
                    bg_row[x] = bcol


def _heading(route, distance):
    a, b = route.at(distance - 15), route.at(distance + 25)
    return math.atan2((b.lon - a.lon) * math.cos(math.radians(a.lat)), b.lat - a.lat)


def _draw_pixel_tree(pb, cx, base_y, scale, is_oak, sun_left):
    """Draw a multi-tone pixel-art pine or oak with sunlit foliage and ground shadow."""
    if scale < 0.08:
        return
    h = max(2, int(scale * 16))
    w = max(1, int(scale * (11 if is_oak else 9)))
    # Soft dark cast shadow on the grass beside the base.
    if h >= 4:
        pb.fill_ellipse(cx + (1.2 if sun_left else -1.2), base_y + 0.5, w * 0.65, max(0.9, h * 0.14), (16, 40, 22), 0.45)
    trunk_h = max(1, int(h * 0.28))
    trunk_w = max(1, int(w * 0.22))
    tx0 = int(cx - trunk_w / 2)
    for ty in range(base_y - trunk_h + 1, base_y + 1):
        for tx in range(tx0, tx0 + trunk_w):
            pb.set_px(tx, ty, (108, 72, 46) if tx == tx0 else (78, 50, 32))

    crown_bot = base_y - trunk_h
    crown_h = max(1, h - trunk_h)
    if is_oak:
        # Layered sunlit & shaded leafy puffs for an organic oak crown.
        cy = crown_bot - crown_h * 0.45
        dark = (30, 92, 46)
        mid = (52, 132, 60)
        lit = (94, 174, 78)
        pb.fill_ellipse(cx, cy + crown_h * 0.12, w * 0.55, crown_h * 0.55, dark)
        pb.fill_ellipse(cx + (-w * 0.16 if sun_left else w * 0.16), cy - crown_h * 0.08, w * 0.48, crown_h * 0.48, mid)
        if h >= 5:
            pb.fill_ellipse(cx + (-w * 0.22 if sun_left else w * 0.22), cy - crown_h * 0.24, w * 0.30, crown_h * 0.28, lit)
    else:
        # Layered evergreen pine silhouette with sunlit windward edge.
        dark = (22, 74, 46)
        mid = (36, 108, 58)
        lit = (68, 152, 78)
        for dy in range(crown_h):
            frac = dy / max(1, crown_h)  # 0 at tip, 1 at bottom
            # Subtle bough notches for realistic conifer silhouette.
            tier = 1.0 + 0.18 * ((frac * 3.0) % 1.0)
            half_w = max(0, int(w * 0.52 * frac * tier))
            py = crown_bot - crown_h + 1 + dy
            for dx in range(-half_w, half_w + 1):
                on_lit = (dx < 0) if sun_left else (dx > 0)
                if dy == 0 or (on_lit and abs(dx) >= half_w * 0.45):
                    col = lit
                elif on_lit or dx == 0:
                    col = mid
                else:
                    col = dark
                pb.set_px(int(cx) + dx, py, col)


def _draw_pixel_cyclist(pb, cx, base_y, scale, jersey, phase, blink=False, sway=0):
    """Draw a sculpted rear-view pixel-art road cyclist at any perspective scale."""
    cx = int(round(cx)) + sway
    base_y = int(round(base_y))
    if scale < 0.16:
        # Distant rider silhouette: crisp helmet + jersey dot + rear wheel.
        pb.set_px(cx, base_y, (28, 30, 38))
        pb.set_px(cx, base_y - 1, jersey)
        pb.set_px(cx, base_y - 2, (236, 240, 248))
        return

    if scale < 0.55:
        # Mid-distance pacer cyclist (roughly 5x7 pixels).
        pb.fill_ellipse(cx, base_y + 0.3, 2.2 * scale / 0.4, 0.8, (14, 16, 22), 0.5)
        h = max(4, int(round(scale * 16)))
        w = max(1, int(round(scale * 5)))
        # Rear wheel & legs
        for dy in range(0, max(2, h // 3)):
            pb.set_px(cx, base_y - dy, (20, 22, 28))
            if w >= 2 and dy == 1:
                pb.set_px(cx - 1, base_y - dy, (226, 178, 146))
                pb.set_px(cx + 1, base_y - dy, (226, 178, 146))
        # Jersey torso
        torso_bot = base_y - max(2, h // 3)
        torso_top = base_y - int(h * 0.78)
        for py in range(torso_top, torso_bot + 1):
            for dx in range(-w, w + 1):
                pb.set_px(cx + dx, py, _mix(jersey, (255, 255, 255), 0.25) if dx == 0 else jersey)
        # Helmet
        for dx in range(-max(0, w - 1), max(0, w - 1) + 1):
            pb.set_px(cx + dx, torso_top - 1, (238, 242, 250))
        return

    # Full-scale hero rear-view road cyclist (~15x18 square pixels)!
    j_hi = _mix(jersey, (255, 232, 198), 0.42)
    j_mid = jersey
    j_dark = _mix(jersey, (40, 12, 6), 0.35)
    j_seam = _mix(jersey, (20, 6, 4), 0.58)
    helmet_top = (246, 249, 255)
    helmet_mid = (218, 226, 240)
    helmet_vent = (78, 90, 114)
    skin_lit = (242, 198, 164)
    skin_dark = (206, 158, 126)
    bib_dark = (24, 28, 38)
    bib_hi = (50, 56, 74)
    carbon = (32, 36, 48)
    tire = (14, 16, 22)
    rim = (188, 198, 218) if (phase % 2 == 0) else (112, 122, 142)
    shoe = (244, 248, 255)

    # 1. Soft elliptical asphalt cast shadow directly under bike & legs.
    pb.fill_ellipse(cx, base_y + 0.4, 5.8, 1.8, (10, 12, 18), 0.62)

    # 2. Deep-section carbon rear wheel + spinning rim highlight + seatstays.
    for dy in range(0, 7):
        py = base_y - dy
        pb.set_px(cx, py, rim if (dy in (1, 4) and phase % 2 == 0) or (dy in (2, 5) and phase % 2 == 1) else tire)
        if dy in (2, 3, 4):
            pb.set_px(cx - 1, py, carbon)
            pb.set_px(cx + 1, py, carbon)
    # Inverted-V carbon seatstays & saddle.
    pb.set_px(cx - 1, base_y - 5, (72, 80, 98))
    pb.set_px(cx + 1, base_y - 5, (72, 80, 98))
    pb.set_px(cx, base_y - 6, carbon)
    pb.set_px(cx - 1, base_y - 7, bib_dark)
    pb.set_px(cx, base_y - 7, bib_hi)
    pb.set_px(cx + 1, base_y - 7, bib_dark)

    # 3. Blinking red Garmin Varia tail-light + subtle red bloom!
    if blink:
        pb.fill_ellipse(cx, base_y - 6, 1.8, 1.4, (255, 58, 64), 0.35)
        pb.set_px(cx, base_y - 6, (255, 86, 86))
    else:
        pb.set_px(cx, base_y - 6, (140, 28, 36))

    # 4. Smooth 4-phase cadence legs (thighs + calves + white road shoes).
    # Left leg offset & right leg offset alternate smoothly.
    l_down = (0, -1, -2, -1)[phase]
    r_down = (-2, -1, 0, -1)[phase]
    for side, off in ((-1, l_down), (1, r_down)):
        # Upper thigh (bib cuff -> knee)
        pb.set_px(cx + side * 2, base_y - 7, bib_dark)
        pb.set_px(cx + side * 2, base_y - 6 + (off // 2), skin_lit if side < 0 else skin_dark)
        # Calf & lower leg
        knee_y = base_y - 4 + off
        pb.set_px(cx + side * 2, knee_y, skin_lit if side < 0 else skin_dark)
        pb.set_px(cx + side * 2, knee_y + 1, skin_dark)
        # Cycling shoe on pedal
        pb.set_px(cx + side * 2, knee_y + 2, shoe)
        if off == 0:
            pb.set_px(cx + side * 3, knee_y + 2, (206, 214, 230))

    # 5. Black aero bib shorts & tapered athletic torso.
    for dx in (-2, -1, 0, 1, 2):
        pb.set_px(cx + dx, base_y - 8, bib_hi if abs(dx) <= 1 else bib_dark)
        pb.set_px(cx + dx, base_y - 9, bib_dark if abs(dx) == 2 else bib_hi)

    # Curved drop handlebars peeking subtly at left & right of waist/hips.
    pb.set_px(cx - 5, base_y - 10, (44, 50, 64))
    pb.set_px(cx - 5, base_y - 11, (76, 86, 108))
    pb.set_px(cx + 5, base_y - 10, (44, 50, 64))
    pb.set_px(cx + 5, base_y - 11, (76, 86, 108))

    # Pro cycling jersey back: athletic shoulders, crisp navy/white WorldTour band, 3 rear pockets.
    torso_rows = [
        (base_y - 10, 2, "pockets"),
        (base_y - 11, 3, "mid"),
        (base_y - 12, 3, "stripe"),
        (base_y - 13, 3, "upper"),
        (base_y - 14, 2, "collar"),
    ]
    for py, hw, band in torso_rows:
        for dx in range(-hw, hw + 1):
            if band == "pockets" and dx in (-1, 1):
                col = j_seam
            elif band == "stripe" and abs(dx) < hw:
                col = (242, 246, 255) if abs(dx) <= 1 else (28, 38, 62)
            elif band == "collar" and dx == 0:
                col = (28, 36, 54)
            elif abs(dx) == hw:
                col = j_dark
            else:
                col = j_hi if dx < 0 else j_mid
            pb.set_px(cx + dx, py, col)

    # Tucked arms reaching smoothly from shoulders to the drop bars.
    for side in (-1, 1):
        arm = skin_lit if side < 0 else skin_dark
        pb.set_px(cx + side * 4, base_y - 13, j_dark)
        pb.set_px(cx + side * 4, base_y - 12, arm)
        pb.set_px(cx + side * 4, base_y - 11, arm)
        pb.set_px(cx + side * 4, base_y - 10, (34, 38, 48))  # Glove on hood

    # 6. Sleek sculpted white/silver aero helmet with vents & sunglasses strap.
    for dx in (-2, -1, 0, 1, 2):
        pb.set_px(cx + dx, base_y - 15, helmet_vent if dx in (-1, 1) else helmet_mid)
    for dx in (-2, -1, 0, 1, 2):
        pb.set_px(cx + dx, base_y - 16, helmet_top if abs(dx) <= 1 else helmet_mid)
    for dx in (-1, 0, 1):
        pb.set_px(cx + dx, base_y - 17, helmet_top)


def _draw_hd_arch(pb, canvas, top_row, left_x, right_x, base_y, tall, label, accent, laser=False):
    """Draw a pixel-accurate 3D overhead gantry with optional translucent Zwift laser curtain."""
    lx = max(0, int(round(left_x)))
    rx = min(pb.w - 1, int(round(right_x)))
    if rx - lx < 6:
        return
    bar_y = max(2, int(round(base_y - tall)))
    pillar_w = max(1, min(2, (rx - lx) // 16))
    pillar_col = _mix(accent, (255, 255, 255), 0.3) if laser else (72, 82, 102)
    pillar_dark = _mix(accent, PANEL, 0.55) if laser else (42, 48, 62)

    # Translucent glowing laser curtain under the arch!
    if laser:
        curtain_h = min(base_y - bar_y, max(3, int(tall * 0.52)))
        for dy in range(2, curtain_h):
            fade = (1.0 - dy / max(1, curtain_h)) * 0.36
            py = bar_y + dy
            for px in range(lx + pillar_w, rx - pillar_w + 1):
                stripe = 1.25 if (px % 3 == 0) else 0.72
                pb.blend_px(px, py, accent, min(0.55, fade * stripe))

    # Vertical gantry pillars.
    for py in range(bar_y, min(pb.h, int(base_y) + 1)):
        for dx in range(pillar_w):
            pb.set_px(lx + dx, py, pillar_col if dx == 0 else pillar_dark)
            pb.set_px(rx - dx, py, pillar_col if dx == 0 else pillar_dark)

    # Illuminated top truss bar (2 pixels tall so it holds a crisp centered label).
    for py in range(bar_y, min(pb.h, bar_y + 2)):
        col = accent if py == bar_y else _mix(accent, PANEL, 0.25)
        for px in range(lx, rx + 1):
            pb.set_px(px, py, col)

    # Queue crisp text label to overlay after pixel blit.
    return (lx, rx, top_row + bar_y // 2, label, accent)


def _render_world_hd(c, top, H, route, ride, paused, step=None, workout=None, ftp=None):
    """Render the full 2x-resolution true-color pixel world and return the PixelBuffer."""
    W = c.w
    pb = PixelBuffer(W, H)
    ph = pb.h
    d = ride.distance
    pos = route.at(d)
    grade = pos.grade
    ahead_grade = (route.at(d + 70).elevation - pos.elevation) / 70.0
    visual_grade = 0.55 * grade + 0.45 * ahead_grade

    head = _heading(route, d)
    turn_near = (_heading(route, d + 45) - head + math.pi) % math.tau - math.pi
    turn_far = (_heading(route, d + 110) - head + math.pi) % math.tau - math.pi
    curve = max(-1.0, min(1.0, (0.55 * turn_near + 0.45 * turn_far) / 0.65))

    hy = max(10, min(ph - 10, round(ph * (0.44 - max(-0.09, min(0.09, visual_grade)) * 1.15))))
    ground_h = ph - hy
    period = max(260, 3 * W)
    pan = head / math.tau * period

    # Keep golden morning sun gracefully positioned across the open center sky.
    sun_x = round((W * 0.60 - pan * 0.30) % (W + 30)) - 15
    sun_y = max(4, min(hy - 5, round(hy * 0.44)))

    # 1. Sky gradient + Mie sun bloom + crisp solar disc.
    for py in range(hy):
        t = py / max(1, hy - 1)
        base_sky = _mix(SKY_ZENITH, SKY_MID, t * 2.0) if t < 0.5 else _mix(SKY_MID, SKY_HORIZON, (t - 0.5) * 2.0)
        row = pb.px[py]
        dy_sun = py - sun_y
        dy2 = dy_sun * dy_sun
        for px in range(W):
            dx_sun = (px - sun_x) * 0.72
            d2 = dx_sun * dx_sun + dy2
            if d2 < 260.0:
                glow = max(0.0, 1.0 - math.sqrt(d2) / 16.0)
                col = _mix(base_sky, SUN_GLOW, (glow * glow) * 0.65)
            else:
                col = base_sky
            row[px] = col

    pb.fill_ellipse(sun_x, sun_y, 3.6, 3.0, SUN_GLOW, 0.78)
    pb.fill_ellipse(sun_x, sun_y, 2.2, 1.9, SUN_CORE, 0.96)

    # 2. Volumetric painted cumulus clouds (overlapping sunlit & shadowed ellipses).
    for k in range(5):
        cx = ((period * k / 5.0 + 37 * k + ride.elapsed * 0.35 - pan * 0.48) % (period + 30)) - 20
        if -18 < cx < W + 18:
            cy = max(3, min(hy - 6, 3 + (k * 3) % max(4, hy - 9)))
            sz = 1.0 + (k % 2) * 0.35
            # Soft shadow belly
            pb.fill_ellipse(cx, cy + 1.4 * sz, 6.2 * sz, 1.8 * sz, (194, 214, 238), 0.72)
            # Fluffy sunlit cloud puffs
            pb.fill_ellipse(cx - 2.8 * sz, cy + 0.4 * sz, 3.6 * sz, 1.8 * sz, (242, 248, 255), 0.88)
            pb.fill_ellipse(cx + 2.6 * sz, cy + 0.5 * sz, 3.4 * sz, 1.7 * sz, (242, 248, 255), 0.88)
            pb.fill_ellipse(cx, cy - 0.4 * sz, 4.4 * sz, 2.2 * sz, (254, 254, 252), 0.94)

    # 3. Layered Parallax Alpine Peaks, Forested Ridges & Horizon Treeline!
    # Far jagged snow-capped Alps with true sun-side vs leeward-side directional shading.
    far_h = []
    for px in range(W):
        u = (px + pan * 0.85) * math.tau / period
        # Asymmetric triangle ridges produce authentic sharp peaks.
        p1 = 1.0 - abs(((u * 2.4 / math.pi + 0.25) % 2.0) - 1.0)
        p2 = 1.0 - abs(((u * 5.2 / math.pi + 1.35) % 2.0) - 1.0)
        p3 = 1.0 - abs(((u * 9.5 / math.pi + 0.60) % 2.0) - 1.0)
        h = hy * (0.14 + 0.44 * (p1 ** 1.35) + 0.20 * (p2 ** 1.25) + 0.08 * p3)
        far_h.append(min(hy - 2.0, h))

    for px in range(W):
        peak = far_h[px]
        tall = int(peak)
        slope = (far_h[min(W - 1, px + 1)] - far_h[max(0, px - 1)]) * 0.5
        sun_side = (slope > 0.02 and sun_x < px) or (slope < -0.02 and sun_x > px)
        if abs(slope) <= 0.02:
            sun_side = abs(px - sun_x) < W * 0.35
        rock_top = (156, 172, 218) if sun_side else (84, 100, 154)
        rock_bot = (168, 194, 228) if sun_side else (128, 152, 198)
        snow_col = (248, 251, 255) if sun_side else (200, 216, 244)
        snow_depth = max(0.0, (peak - hy * 0.38) * 0.55)
        for dy in range(tall):
            py = hy - tall + dy
            frac = dy / max(1, tall)
            if dy < snow_depth:
                col = _mix(snow_col, rock_top, (dy / max(1.0, snow_depth)) ** 1.6 * 0.45)
            else:
                col = _mix(rock_top, rock_bot, frac)
            # Atmospheric mist blend near base.
            if frac > 0.65:
                col = _mix(col, SKY_HORIZON, (frac - 0.65) * 0.75)
            pb.px[py][px] = col

    # Mid rolling wooded hills + horizon treeline silhouette.
    near_h = []
    for px in range(W):
        u = (px + pan * 1.7 + d * 0.032) * math.tau / period
        h = hy * (0.12 + 0.13 * math.sin(3.0 * u + 0.4) + 0.07 * math.sin(7.0 * u + 2.0) + 0.03 * math.cos(14.0 * u))
        near_h.append(max(1.0, min(hy * 0.42, h)))

    for px in range(W):
        tall = int(near_h[px])
        slope = (near_h[min(W - 1, px + 1)] - near_h[max(0, px - 1)]) * 0.5
        sun_side = (slope > 0 and sun_x < px) or (slope < 0 and sun_x > px)
        top_c = (66, 140, 84) if sun_side else (42, 100, 70)
        bot_c = (104, 166, 112) if sun_side else (76, 136, 98)
        for dy in range(tall):
            py = hy - tall + dy
            col = _mix(top_c, bot_c, dy / max(1, tall))
            pb.px[py][px] = col
        # Organic clustered horizon treeline silhouette (smooth multi-wave canopy, never repetitive).
        wave = 0.5 + 0.35 * math.sin((px + pan * 2.1) * 0.24) + 0.25 * math.sin((px + pan * 2.1) * 0.61 + 1.4)
        tree_h = 1 + int(wave * 1.8)
        for dy in range(tree_h):
            py = hy - 1 - dy
            if py >= 0:
                pb.px[py][px] = (34, 88, 54) if dy == 0 else (46, 108, 64) if dy == 1 else (58, 126, 74)

    # 4. 3D Perspective Road with Real Hill-Crest Curvature & Smooth Shading!
    near = 10.0

    def depth(t):
        return near * (1.0 / t - 1.0)

    def middle(t):
        return W * 0.5 + curve * ((1.0 - t) ** 2) * W * 0.30

    def half(t):
        return max(1.2, t * W * 0.34)

    sharp_turn = abs(curve) > 0.28
    # Precompute subtle elevation lookahead shift so approaching climbs visibly sweep up.
    for row in range(ground_h):
        py = hy + row
        t = (row + 1) / ground_h
        z_ahead = depth(t)
        z = d + z_ahead
        mid = middle(t)
        wide = half(t)
        left = mid - wide
        right = mid + wide

        band = int(z / 7.5) % 2
        stripe = int(z / 4.0) % 2
        fog = max(0.0, (1.0 - t * 1.65)) ** 1.35

        grass_base = (68, 152, 72) if band == 0 else (54, 134, 60)
        grass = _mix(grass_base, (140, 182, 146), fog)

        road_base = (44, 48, 58) if stripe == 0 else (50, 54, 66)
        road = _mix(road_base, (124, 134, 154), fog)
        wheel_track = _mix((38, 42, 52), (124, 134, 154), fog)

        edge_line = _mix((238, 242, 248), (156, 168, 184), fog)
        curb_a = (206, 56, 52) if sharp_turn else (112, 110, 102)
        curb_b = (242, 240, 234) if sharp_turn else (126, 122, 112)
        curb = _mix(curb_a if stripe == 0 else curb_b, (138, 154, 148), fog)
        center_dash = _mix(GOLD, (186, 182, 162), fog)

        edge_w = 0.8 + t * 0.8
        curb_w = 0.8 + t * 1.4
        dash_w = 0.45 + t * 0.75
        px_row = pb.px[py]

        for px in range(W):
            dist_c = abs(px - mid)
            if dist_c < wide - edge_w:
                if dist_c < dash_w and stripe == 0:
                    px_row[px] = center_dash
                elif abs(dist_c - wide * 0.44) < wide * 0.14 and t > 0.18:
                    # Subtle worn car/bike tire lanes in the asphalt.
                    px_row[px] = wheel_track
                else:
                    px_row[px] = road
            elif dist_c < wide + 0.35:
                px_row[px] = edge_line
            elif dist_c < wide + curb_w and t > 0.10:
                px_row[px] = curb
            else:
                # Subtle wildflower or grass speckle (world-hashed with fine z so dots never streak diagonally).
                gx = int((px - mid) / max(0.12, t) * 0.75)
                gz = int(z * 1.4)
                hval = _hash(gx, gz)
                if hval % 131 == 0 and t > 0.26 and (int((z - 0.35) * 1.4) != gz):
                    px_row[px] = (250, 236, 142) if (hval & 1) else (240, 246, 255)
                elif hval % 19 == 0 and t > 0.16:
                    px_row[px] = _mix(grass, (96, 182, 92), 0.32)
                else:
                    px_row[px] = grass

    def spot(ahead):
        t = near / (ahead + near)
        return t, hy - 1 + round(t * ground_h)

    horizon = depth(1.0 / ground_h)
    sun_left = sun_x < W * 0.5

    # 5. Collect and depth-sort all 3D world sprites (trees, posts, virtual pacers, arches)!
    sprites = []

    # Trees & roadside kilometer/climb posts
    spacing = 14
    for n in range(int((d + horizon) / spacing), int(d / spacing), -1):
        ahead = n * spacing - d
        if ahead <= 1.5:
            continue
        seed = _hash(n, 7)
        if seed % 5 == 0:
            if seed % 15 == 0:
                side = 1 if (seed & 16) else -1
                sprites.append((ahead, "post", side))
            continue
        side = 1 if (seed & 64) else -1
        is_oak = (seed % 3 == 0)
        offset = 3.5 + (seed % 4) * 4.5
        sprites.append((ahead, "tree", (side, is_oak, offset)))

    # Virtual pacer cyclists riding ahead on the road!
    for idx, (pname, start_off, pspeed, pjersey) in enumerate(PACERS):
        pdist = (start_off + ride.elapsed * pspeed) % route.length
        ahead = (pdist - (d % route.length)) % route.length
        if 4.5 < ahead < horizon * 0.92:
            lane = -0.34 if idx % 2 == 0 else 0.34
            sprites.append((ahead, "pacer", (pname, pjersey, lane, pspeed)))

    # Approaching Zwift Interval Laser Arch
    if step and workout and step.index is not None and step.index + 1 < len(workout.steps):
        nxt = workout.steps[step.index + 1]
        est_speed = max(ride.speed, 5.5)
        arch_ahead = step.remaining * est_speed
        if 3.0 < arch_ahead < horizon:
            nxt_w = nxt.start_watts
            arch_col = _pick_zone(nxt_w / ftp)[0] if (nxt_w and ftp) else CYAN
            label = f"{nxt.label.upper()} {round(nxt_w)}W" if nxt_w else nxt.label.upper()
            sprites.append((arch_ahead, "arch", (label, arch_col, True)))

    # Lap finish banner arch
    lap_line = math.ceil(d / route.length) * route.length - d
    if 3.0 < lap_line < horizon:
        sprites.append((lap_line, "arch", (f"LAP {int(d / route.length) + 2}", ORANGE, False)))

    # Sort back-to-front (largest ahead distance first).
    sprites.sort(key=lambda item: item[0], reverse=True)
    overlays = []

    for ahead, kind, data in sprites:
        t, base_y = spot(ahead)
        mid = middle(t)
        wide = half(t)
        if kind == "tree":
            side, is_oak, offset = data
            tx = mid + side * (wide + offset * t + 2.5)
            _draw_pixel_tree(pb, tx, base_y, t * (H / 20.0), is_oak, sun_left)
        elif kind == "post":
            side = data
            px = int(round(mid + side * (wide + 2.0 + t * 2.0)))
            post_h = max(2, int(t * 7))
            for dy in range(post_h):
                pb.set_px(px, base_y - dy, ORANGE if (dy == post_h - 1 and grade >= 0.05) else (228, 234, 244) if dy == post_h - 1 else (120, 128, 146))
        elif kind == "pacer":
            pname, pjersey, lane, pspeed = data
            rx = mid + lane * wide
            p_phase = int(ride.elapsed * 5.2) % 4
            _draw_pixel_cyclist(pb, rx, base_y, t * 0.95, pjersey, p_phase)
            if 7.0 < ahead < 52.0 and H >= 15:
                tag = f" {pname} +{round(ahead)}m "
                tag_row = top + max(1, (base_y - max(4, int(t * 15))) // 2 - 1)
                overlays.append(("pacer", int(round(rx)) - len(tag) // 2, tag_row, tag, pjersey))
        elif kind == "arch":
            label, arch_col, laser = data
            tall = max(4, round(t * ph * 0.72))
            info = _draw_hd_arch(pb, c, top, mid - wide - 1, mid + wide + 1, base_y, tall, label, arch_col, laser=laser)
            if info:
                overlays.append(("arch", *info))

    # 6. Fast-descent speed aero streaks (>= 38 km/h).
    if ride.speed * 3.6 >= 38 and not paused:
        for k in range(4):
            ly = hy + 3 + (k * max(2, ground_h // 4))
            lx = 2 + (int(ride.elapsed * 32 + k * 9) % max(5, W // 6))
            rx = W - 6 - (int(ride.elapsed * 32 + k * 7) % max(5, W // 6))
            for dx in range(4):
                alpha = 0.55 - dx * 0.12
                pb.blend_px(lx + dx, ly, (236, 246, 255), alpha)
                pb.blend_px(rx + 3 - dx, ly, (236, 246, 255), alpha)

    # 7. Hero Rear-View Cyclist centered on the road!
    phase = 0
    sway = 0
    if ride.cadence and not paused:
        phase = int(ride.elapsed * ride.cadence / 15) % 4
        if grade >= 0.06 and ride.watts and ride.watts >= 170:
            sway = (-1, 0, 1, 0)[phase]
    blink = (not paused) and (int(ride.elapsed * 3.5) % 2 == 0)
    hero_scale = 1.0 if ph >= 24 else 0.45
    _draw_pixel_cyclist(pb, W // 2, ph - 2, hero_scale, ORANGE, phase, blink=blink, sway=sway)

    # 8. Blit half-block pixel buffer to Canvas, then draw crisp floating overlays (arch banners & pacer tags).
    pb.blit(c, top)
    for item in overlays:
        if item[0] == "arch":
            _, lx, rx, row_y, label, accent = item
            span = rx - lx + 1
            if span >= 6 and top <= row_y < top + H:
                inner = span - 2
                banner = f" {label} " if len(label) + 2 <= inner else label[:inner].center(inner)
                bright_bg = (accent[0] * 299 + accent[1] * 587 + accent[2] * 114) > 155000
                fg = PANEL if bright_bg else INK
                c.put(lx + 1 + (inner - len(banner)) // 2, row_y, banner, fg, accent, solid=True)
        elif item[0] == "pacer":
            _, tx, ty, tag, pjersey = item
            if top + 1 <= ty < top + H - 1 and 2 <= tx and tx + len(tag) < W - 2:
                c.put(tx, ty, tag, INK, _mix(PANEL, pjersey, 0.32), solid=True)
                c.set(tx, ty, "▸", pjersey, _mix(PANEL, pjersey, 0.32))

    # 9. Pause banner.
    if paused:
        note = "  ┃┃  PAUSED  ─  press space to ride  "[:W]
        c.put((W - len(note)) // 2, top + H // 2, note, PANEL, GOLD, solid=True)

    return pb


def _quadrant_minimap(c, x0, y0, mw, mh, route, ride, pos, bg_fill):
    """Render a crisp 2x2 sub-pixel Quadrant-block GPS vector loop supported by all monospace fonts."""
    pw, ph = mw * 2, mh * 2
    pts = [route.at(route.length * i / 280) for i in range(281)]
    scale = math.cos(math.radians(pts[0].lat))
    xs = [p.lon * scale for p in pts]
    ys = [p.lat for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-9)
    span_y = max(max_y - min_y, 1e-9)
    # Geographically true aspect ratio (each 2x2 quadrant sub-pixel is ~1:2 wide:tall).
    fit = min((pw - 4) / (span_x * 2.0), (ph - 3) / span_y)
    mid_x, mid_y = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5

    def to_px(px, py):
        gx = int(round(pw * 0.5 + (px - mid_x) * 2.0 * fit))
        gy = int(round(ph * 0.5 - (py - mid_y) * fit))
        return max(0, min(pw - 1, gx)), max(0, min(ph - 1, gy))

    bits = [[0] * mw for _ in range(mh)]
    ridden_mask = [[False] * mw for _ in range(mh)]
    along_frac = (ride.distance % route.length) / route.length

    def plot(gx, gy, is_ridden):
        cx, cy = gx // 2, gy // 2
        bit = 1 << ((gy & 1) * 2 + (gx & 1))
        bits[cy][cx] |= bit
        if is_ridden:
            ridden_mask[cy][cx] = True

    prev_gx, prev_gy = to_px(xs[0], ys[0])
    for idx in range(1, len(xs)):
        gx, gy = to_px(xs[idx], ys[idx])
        is_ridden = (idx / len(xs)) <= along_frac
        steps = max(1, abs(gx - prev_gx), abs(gy - prev_gy))
        for s in range(steps + 1):
            ix = prev_gx + round((gx - prev_gx) * s / steps)
            iy = prev_gy + round((gy - prev_gy) * s / steps)
            plot(ix, iy, is_ridden)
        prev_gx, prev_gy = gx, gy

    for cy in range(mh):
        for cx in range(mw):
            mask = bits[cy][cx]
            if mask:
                col = CYAN if ridden_mask[cy][cx] else (96, 118, 156)
                c.set(x0 + cx, y0 + cy, QUADRANTS[mask], col)

    # Crisp start/finish diamond and glowing orange rider beacon.
    sx, sy = to_px(xs[0], ys[0])
    c.set(x0 + sx // 2, y0 + sy // 2, "◆", MINT)
    rx, ry = to_px(pos.lon * scale, pos.lat)
    c.set(x0 + rx // 2, y0 + ry // 2, "●", ORANGE, _mix(bg_fill, ORANGE, 0.28))


def _hud_hd(c, pb, top, H, route, ride, pos, zone, zone_tag, effort, lap, target=None):
    """Glassmorphic Zwift / MyWhoosh HUD with chunky half-block numerals and Braille minimap."""
    W = c.w

    def val(number):
        return "--" if number is None else str(round(number))

    # 1. Top-Left: Unified Power & Biometrics Card
    wide_digits = W >= 86
    digits = HD_DIGITS_WIDE if wide_digits else HD_DIGITS_NARROW
    dw = 4 if wide_digits else 3
    watts = "---" if ride.watts is None else f"{round(ride.watts):3}"
    big = [" ".join(digits.get(ch, (" " * dw,) * 3)[j] for ch in watts) for j in range(3)]
    big_w = len(big[0])
    bio_w = 11
    card_w = min(W - 2, big_w + bio_w + 9)
    tall_card = H >= 12
    card_h = 5 if tall_card else 4
    c.glass_box(1, top, card_w, card_h, pb=pb, top_row=top, fill=PANEL, border=BORDER, accent=zone, alpha=0.86)
    if not tall_card:
        c.put(2, top + 3, " " * max(0, card_w - 2), None, PANEL, solid=True)

    hdr = f" POWER {zone_tag} " if zone_tag else " POWER "
    c.put(3, top, hdr[:max(0, card_w - 4)], _mix(zone, INK, 0.45), c.get_bg(3, top), solid=True)

    digit_fg = _mix(zone, (255, 255, 255), 0.58)
    digit_bg = _mix(PANEL, zone, 0.14)
    hr_pulse = CORAL if int(ride.elapsed * 2.0) % 2 == 0 else _mix(CORAL, (255, 190, 196), 0.35)
    bio_rows = [
        (f"♥ {val(ride.hr):>3} bpm", hr_pulse),
        (f"↻ {val(ride.cadence):>3} rpm", CYAN),
        (f"◆ {effort}"[:bio_w], GOLD if effort.startswith("ERG") else MINT if effort == "FREE RIDE" else INK),
    ]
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
            if abs(diff) <= 5:
                gauge, gcol = " ━━━●━━━ ON TARGET ", MINT
            elif diff < 0:
                gauge, gcol = f" ◂◂ {diff:+d} W  PUSH ", CYAN
            else:
                gauge, gcol = f" EASE  {diff:+d} W ▸▸ ", ORANGE
            c.put(3, by, gauge[:card_w - 5], gcol, c.get_bg(3, by), solid=True)
        elif zone_tag:
            zx = 3
            for _, zc, zt in ZONES:
                active = (zt == zone_tag)
                token = f"[{zt[:2]}]" if active else f" {zt[:2]} "
                if zx + len(token) < card_w:
                    c.put(zx, by, token, PANEL if active and zc == GOLD else INK if active else DIM, zc if active else c.get_bg(zx, by), solid=True)
                zx += len(token)

    # 2. Top-Right: Grade & Braille Vector Minimap Card
    steep = _pick_grade(pos.grade)
    slope_icon = "↗" if pos.grade >= 0.015 else "↘" if pos.grade <= -0.015 else "→"
    show_map = W >= 96 and H >= 17
    rw = 23 if show_map else 16
    rx = W - rw - 1
    if rx > 1 + card_w + 1:
        rh = 10 if show_map else 4
        c.glass_box(rx, top, rw, rh, pb=pb, top_row=top, fill=PANEL, border=BORDER, accent=steep, alpha=0.86)
        c.put(rx + 2, top, f" GRADE  LAP {lap} "[:rw - 3], DIM, c.get_bg(rx + 2, top), solid=True)
        grade_str = f" {slope_icon} {pos.grade:+5.1%} "
        c.put(rx + 2, top + 1, grade_str[:rw - 3], steep, _mix(PANEL, steep, 0.20), solid=True)
        if show_map:
            c.put(rx + rw - 7, top + 1, f"{pos.elevation:4.0f}m", DIM)
            c.put(rx + 1, top + 2, "─" * (rw - 2), BORDER)
            c.put(rx + 3, top + 2, " COURSE ", DIM)
            _quadrant_minimap(c, rx + 1, top + 3, rw - 2, rh - 4, route, ride, pos, PANEL)
        else:
            c.put(rx + 2, top + 2, f"{pos.elevation:4.0f} m ASL"[:rw - 3], INK)

    # 3. Top-Center: Sleek Zwift Telemetry Pill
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
            px = avail_left + (avail - len(compact) - 2) // 2
            c.put(px, top, "│" + compact + "│", INK, PANEL_ALT, solid=True)


def _elevation_chart_hd(c, top, rows, values, marker, colors):
    """8x-vertical-resolution smooth gradient-filled elevation profile using ▁▂▃▄▅▆▇█."""
    low = min(values)
    span = max(values) - low or 1.0
    total_sub = rows * 8

    for x, value in enumerate(values):
        sub = max(1, min(total_sub, round((value - low) / span * total_sub)))
        ridden = x <= marker
        base = colors[x] if ridden else _mix(colors[x], PANEL, 0.44)
        full_rows, rem = divmod(sub, 8)

        for r in range(rows):
            y = top + rows - 1 - r
            depth_t = r / max(1, rows - 1)
            fill_col = _mix(_mix(base, PANEL, 0.32), base, 0.35 + 0.65 * depth_t)
            if x == marker:
                top_cell = min(rows - 1, full_rows if rem > 0 else max(0, full_rows - 1))
                if r == top_cell:
                    c.set(x, y, "●", (255, 255, 255), ORANGE)
                elif r < top_cell:
                    c.set(x, y, "│", (255, 255, 255), _mix(fill_col, ORANGE, 0.30))
                else:
                    c.set(x, y, " ", None, PANEL)
            elif r < full_rows:
                # Subtle horizontal depth gradient inside filled body.
                c.set(x, y, " ", None, fill_col)
            elif r == full_rows and rem > 0:
                c.set(x, y, BLOCKS[rem], _mix(fill_col, INK, 0.16 if ridden else 0.04), PANEL)
            else:
                c.set(x, y, " ", None, PANEL)


def _interval_chart_hd(c, top, rows, values, marker, colors, active_range=None):
    """8x-vertical-resolution Zwift workout interval chart with smooth ramps and active block glow."""
    peak = max(values) or 1.0
    total_sub = rows * 8
    a_start, a_end = active_range if active_range else (-1, -1)

    for x, value in enumerate(values):
        if value <= 0:
            for r in range(rows):
                c.set(x, top + r, " ", None, PANEL)
            if x == marker:
                c.set(x, top + rows - 1, "●", INK, ORANGE)
            continue
        sub = max(2, min(total_sub, round(value / peak * total_sub)))
        full_rows, rem = divmod(sub, 8)
        ridden = x <= marker
        in_active = a_start <= x <= a_end
        if ridden:
            base = colors[x]
        elif in_active:
            base = _mix(colors[x], PANEL, 0.18)
        else:
            base = _mix(colors[x], PANEL, 0.52)

        for r in range(rows):
            y = top + rows - 1 - r
            depth_t = r / max(1, rows - 1)
            fill_col = _mix(_mix(base, PANEL, 0.34), base, 0.4 + 0.6 * depth_t)
            if x == marker:
                top_cell = min(rows - 1, full_rows if rem > 0 else max(0, full_rows - 1))
                if r == top_cell:
                    c.set(x, y, "●", (255, 255, 255), ORANGE)
                elif r < top_cell:
                    c.set(x, y, "│", (255, 255, 255), _mix(fill_col, INK, 0.25))
                else:
                    c.set(x, y, " ", None, PANEL)
            elif r < full_rows:
                # Subtle vertical sheen on active/ridden intervals.
                c.set(x, y, " ", None, fill_col)
            elif r == full_rows and rem > 0:
                c.set(x, y, BLOCKS[rem], _mix(fill_col, INK, 0.22 if (ridden or in_active) else 0.05), PANEL)
            else:
                c.set(x, y, " ", None, PANEL)


def _render_ascii_fallback(route, ride, workout, mode, paused, w, height, target, ftp):
    """Clean 100% pure-ASCII fallback for NO_COLOR / dumb terminals."""
    pos = route.at(ride.distance)
    lap = int(ride.distance / route.length) + 1
    step = workout.at(ride.elapsed) if workout else None
    state = "PAUSED" if paused else mode.upper()
    timer = clock(ride.elapsed)
    controls = "[space] pause / resume    [q] save & finish"

    def val(number):
        return "--" if number is None else str(round(number))

    chart = 2 if height < 22 else 3 if height < 32 else 4 if height < 44 else 5
    bars = chart if workout and height >= 22 else 0
    scene = height - 4 - chart - (1 + bars if workout else 0)
    c = Canvas(w, height - 1)

    def bar(y, left, right):
        left = clean(left)[:max(0, w - len(right) - 1)]
        c.put(0, y, left.ljust(w - len(right)) + right)

    title = f" SPINLOCK  |  {state}  |  {route.name}  |  LAP {lap}" + (f"  |  {workout.name}" if workout else "")
    bar(0, title, f" {timer} ")

    # Simple perspective ASCII road + horizon + rider
    hy = max(4, min(scene - 4, round(scene * (0.45 - max(-0.08, min(0.08, pos.grade)) * 1.1))))
    ground = scene - hy
    head = _heading(route, ride.distance)
    turn = (_heading(route, ride.distance + 80) - head + math.pi) % math.tau - math.pi
    curve = max(-1.0, min(1.0, turn / 0.65))
    for x in range(w):
        c.set(x, 1 + hy - 1, "~" if (x % 9 < 4) else "-")
    for row in range(ground):
        t = (row + 1) / ground
        mid = w / 2 + curve * ((1 - t) ** 2) * w * 0.28
        wide = max(1.0, t * w * 0.34)
        l, r = round(mid - wide), round(mid + wide)
        c.set(l, 1 + hy + row, "/")
        c.set(r, 1 + hy + row, "\\")
        if int((ride.distance + 10 * (1 / t - 1)) / 4) % 2 == 0:
            c.set(round(mid), 1 + hy + row, "|")

    # Approaching interval arch in ASCII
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

    # Compact ASCII HUD
    watts = "---" if ride.watts is None else f"{round(ride.watts):3}"
    big = [" ".join(ASCII_DIGITS.get(ch, ("    ",) * 3)[j] for ch in watts) for j in range(3)]
    effort = "FREE RIDE" if not step else f"ERG {target} W" if target is not None else "SELF-PACED"
    c.put(1, 1, ".-- POWER -----------------.")
    for j in range(3):
        side = (f"<3 {val(ride.hr):>3} bpm", f"() {val(ride.cadence):>3} rpm", effort)[j]
        c.put(1, 2 + j, f"| {big[j]} {'W' if j == 1 else ' '} | {side:<11}|"[:w - 2])
    if target is not None and ride.watts is not None and abs(ride.watts - target) <= 5:
        c.put(1, 5, "'-- [=== ON TARGET ===] ---'")
    else:
        c.put(1, 5, "'--------------------------'")
    c.put(max(30, w - 16), 1, f" GRADE {pos.grade:+.1%} ")
    c.put(max(30, w - 16), 2, f" LAP {lap}  {pos.elevation:.0f}m ")
    if paused:
        note = " || PAUSED - press space to ride "[:w]
        c.put((w - len(note)) // 2, 1 + scene // 2, note)

    y = 1 + scene
    along = ride.distance % route.length
    bar(y, f" PROFILE  {along / 1000:.2f} / {route.length / 1000:.2f} km  |  {pos.elevation:.0f} m ASL", f" {pos.grade:+.1%} ")
    samples = [route.at(route.length * i / (w - 1)).elevation for i in range(w)]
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
            vals = [workout.at(workout.duration * i / w).watts or 0 for i in range(w)]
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
            (f"SPINLOCK  {state}"[:max(0, w - len(timer) - 1)].ljust(w - len(timer)) + timer, ORANGE),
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

    if not color:
        return _render_ascii_fallback(route, ride, workout, mode, paused, w, height, target, ftp)

    chart = 2 if height < 22 else 3 if height < 32 else 4 if height < 44 else 5
    bars = chart if workout and height >= 22 else 0
    scene = height - 4 - chart - (1 + bars if workout else 0)
    c = Canvas(w, height - 1)

    def bar(y, left, right, fg, bg=PANEL_ALT):
        left = left[:max(0, w - len(right) - 1)]
        c.put(0, y, left.ljust(w - len(right)) + right, fg, bg, solid=True)

    # Top header bar (tighter separators on 80-col terminals; drop workout suffix if it wouldn't fit cleanly).
    sep = "  │  " if w >= 92 else " │ "
    title = f" ▸ SPINLOCK{sep}{state}{sep}{clean(route.name)}{sep}LAP {lap}"
    if workout:
        extra = f"{sep}{clean(workout.name)}"
        if len(title) + len(extra) + len(timer) + 3 <= w:
            title += extra
    bar(0, title, f" {timer} ", INK, (15, 20, 32))
    c.put(1, 0, "▸ SPINLOCK", ORANGE)
    c.put(w - len(timer) - 1, 0, timer, GOLD if paused else (255, 255, 255))

    # Full 2x-resolution true-color pixel world + glassmorphic Zwift HUD.
    pb = _render_world_hd(c, 1, scene, route, ride, paused, step=step, workout=workout, ftp=ftp)
    effort = "FREE RIDE" if not step else f"ERG {target} W" if target is not None else "SELF-PACED"
    _hud_hd(c, pb, 1, scene, route, ride, pos, zone, zone_tag, effort, lap, target=target)

    # 8x-resolution smooth elevation profile.
    y = 1 + scene
    along = ride.distance % route.length
    lap_ascent = route.gain_between(0, route.length)
    grade_badge = f" {pos.grade:+.1%} "
    bar(
        y,
        f" PROFILE  {along / 1000:.2f} / {route.length / 1000:.2f} km  │  {pos.elevation:.0f} m ASL  │  +{lap_ascent:.0f} m/lap",
        grade_badge,
        MINT,
        PANEL_ALT,
    )
    c.put(w - len(grade_badge), y, grade_badge, _pick_grade(pos.grade), PANEL_ALT, solid=True)
    samples = [route.at(route.length * i / (w - 1)) for i in range(w)]
    climb = [
        _pick_grade(
            (samples[min(w - 1, i + 1)].elevation - samples[max(0, i - 1)].elevation)
            / (route.length * 2 / (w - 1))
        )
        for i in range(w)
    ]
    _elevation_chart_hd(c, y + 1, chart, [p.elevation for p in samples], round(along / route.length * (w - 1)), climb)
    y += 1 + chart

    # 8x-resolution Zwift workout interval chart.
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
            values = [workout.at(workout.duration * i / w).watts or 0 for i in range(w)]
            marker = min(w - 1, int(ride.elapsed / workout.duration * w))
            active_range = None
            if step.index is not None:
                start_t = sum(s.duration for s in workout.steps[:step.index])
                end_t = start_t + workout.steps[step.index].duration
                active_range = (
                    min(w - 1, int(start_t / workout.duration * w)),
                    min(w - 1, int(end_t / workout.duration * w)),
                )
            _interval_chart_hd(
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
                    handle, flags, old_cp = self.saved
                    ctypes.windll.kernel32.SetConsoleMode(handle, flags)
                    if old_cp:
                        ctypes.windll.kernel32.SetConsoleOutputCP(old_cp)
                else:
                    import termios
                    termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.saved)
