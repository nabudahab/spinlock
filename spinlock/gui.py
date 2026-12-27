"""A small SDL cycling display. Both ride screens share the same ride loop."""
import asyncio
from contextlib import suppress
from dataclasses import replace
from itertools import chain
import os
from pathlib import Path
import platform
import secrets
import sys
import threading
import time

from . import config, journal, strava
from .bluetooth import scan_devices
from .ride import Ride
from .screen import Canvas, _render_world_hd, clock, world_labels
from .terrain import COURSES, make_route

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
try:
    import pygame as pg
except ImportError as exc:
    raise RuntimeError("Install the GUI extra with python -m pip install -e '.[gui]'.") from exc

W, H = 960, 600
GARAGE_ROAD = pg.Rect(0, 36, W, 444)
ROAD = pg.Rect(0, 36, W, 504)
INK, DECK, LINE = "#12231f", "#1d322c", "#3c5147"
PAPER, MUTED, ORANGE, MINT = "#f6f0d6", "#bbcbba", "#ffa064", "#b4dc9a"


def native_engine():
    try:
        try:
            from spinlock_native import Engine
        except ModuleNotFoundError:
            from native.python.spinlock_native import Engine
    except ImportError:
        return None
    override = os.getenv("SPINLOCK_ENGINE")
    candidates = [override]
    if not override and sys.platform == "linux" and platform.machine() == "aarch64":
        colab = Path(__file__).resolve().parents[1] / "build/gui/libspinlock_engine.so"
        if colab.is_file():
            candidates.insert(0, colab)
    if not override:
        names = {"win32": "spinlock_engine.dll", "darwin": "libspinlock_engine.dylib"}
        local = Path(__file__).resolve().parents[1] / "native/target/release" / names.get(sys.platform, "libspinlock_engine.so")
        if local.is_file():
            candidates.insert(-1, local)
    for candidate in candidates:
        try:
            engine = Engine(candidate)
        except (OSError, AttributeError):  # missing library or incompatible native symbols
            continue
        if engine.landscape_supported:
            engine.KEEP = 1
            return engine
        engine.close()
    return None


def required_ftp(text):
    if (ftp := config.check("ftp", text)) is None:
        raise ValueError("Enter your FTP in watts.")
    return ftp


def rider_sprite(phase, blink):
    """Rear view at the GUI's pixel pitch. The feet are half a crank turn apart."""
    sprite = pg.Surface((25, 32), pg.SRCALPHA)
    tire, bib, seam = "#17232a", "#283545", "#465263"
    skin, light, shoe = "#bf8264", "#f0bf94", "#efe8d6"
    pg.draw.ellipse(sprite, (12, 20, 20, 100), (3, 28, 20, 3))
    pg.draw.ellipse(sprite, tire, (10, 17, 5, 13))
    pg.draw.line(sprite, "#849198", (12, 23), (12, 28))
    for side, offset in ((-1, (0, -2, -4, -2)[phase]), (1, (-4, -2, 0, -2)[phase])):
        x = 12 + side*4
        pg.draw.line(sprite, seam, (12, 20), (x, 25+offset), 2)
        pg.draw.line(sprite, bib, (12+side*3, 15), (x, 20+offset//2), 4)
        pg.draw.line(sprite, skin, (x, 20+offset//2), (x, 24+offset), 3)
        pg.draw.line(sprite, light, (x-1, 21+offset//2), (x-1, 23+offset))
        pg.draw.rect(sprite, shoe, (x-1, 24+offset, 4, 2))
    pg.draw.rect(sprite, tire, (8, 17, 9, 2))
    pg.draw.rect(sprite, "#ed5143" if blink else "#872f32", (11, 19, 3, 1))
    # Left-lit helmet, jersey pockets and bent elbows, in the TUI rider's colors.
    colors = {"w":"#fff3db", "h":"#cbd3cf", "v":"#788489", "n":skin,
              "a":light, "o":"#ed792d", "s":"#ba4d25", "y":"#ffac58",
              "b":bib, "d":tire, "g":seam}
    body = (
        ".......wwwh......", "......wwvwhh.....", "......whvwhv.....",
        ".......hnnv......", "......yanaso.....", "....yyoooooss....",
        "...yyyooooooss...", "..ayyoowwwwooso..", "..aaoyyyyyyossn..",
        ".aannooooooosnna.", ".an.oyyyyyoss.na.", ".nd.oyooyooss.dn.",
        "..d..sssssss..d..", ".....gbbbbbs.....", ".....gbbbbbb.....",
        "......bbdbb......",
    )
    for y, row in enumerate(body):
        for x, pixel in enumerate(row):
            if pixel != ".":
                sprite.set_at((x+4, y+1), colors[pixel])
    return pg.transform.scale(sprite, (75, 96))


class FrameStats:
    """Count presented frames and sample Linux resource counters every five seconds."""

    @staticmethod
    def system_cpu():
        with open("/proc/stat") as source:
            # guest and guest_nice are already included in user and nice.
            ticks = [int(n) for n in source.readline().split()[1:9]]
        return sum(ticks), ticks[3] + ticks[4]

    def reset(self):
        self.wall, self.cpu, self.frames = time.monotonic(), time.process_time(), 0
        if sys.platform.startswith("linux"):
            self.total, self.idle = self.system_cpu()

    def frame(self):
        self.frames += 1
        dt = time.monotonic() - self.wall
        if dt < 5:
            return
        usage = (time.process_time() - self.cpu) * 100 / dt
        fields = [f"{self.frames / dt:.1f} FPS", f"process CPU {usage:.1f}%"]
        if sys.platform.startswith("linux"):
            total, idle = self.system_cpu()
            busy = 1 - (idle - self.idle) / max(1, total - self.total)
            fields.append(f"system CPU {busy:.1%}")
            for filename, key, name in (("/proc/self/status", "VmRSS:", "RSS"),
                                        ("/proc/meminfo", "MemAvailable:", "system available")):
                with open(filename) as source:
                    value = next(int(line.split()[1]) for line in source if line.startswith(key))
                fields.append(f"{name} {value / 1024:.1f} MiB")
        print(" | ".join(fields), flush=True)
        self.reset()


class Window:
    def __init__(self, args):
        self.args = args
        pg.display.init()
        pg.font.init()
        self.engine = native_engine()
        self.frame_period = 1 / 30
        self.canvas = Canvas(320, 1)
        if self.engine is None:
            self.use_python("Native GUI renderer unavailable")
        self.page = pg.Surface((W, H), depth=32)
        self.riders = {(p, b): rider_sprite(p, b) for p in range(4) for b in (False, True)}
        self.graph_route = None
        self.stats = FrameStats() if args.gui_stats else None
        self.buttons = {}
        self.focus = None
        self.closed = False
        desktop = pg.display.get_desktop_sizes()[0]
        scale = min(1, desktop[0] / W, desktop[1] / H)
        self.display = pg.display.set_mode((int(W * scale), int(H * scale)), pg.RESIZABLE)
        pg.display.set_caption("Spinlock")
        if pg.display.get_driver() in ("dummy", "offscreen") and not os.environ.get("SDL_VIDEODRIVER"):
            raise RuntimeError("No display is connected. Open Spinlock from a graphical session.")
        self.windowed = self.display.get_size()
        self.fullscreen = False
        self.area = self.display.get_rect()
        self.fonts = {}

    def use_python(self, reason):
        if self.engine:
            self.engine.close()
        self.engine = None
        self.frame_period = 1 / 15
        self.canvas = Canvas(160, 1)
        print(f"{reason}. Using the Python renderer. Run native/tools/colab-pi.sh for the Pi renderer.",
              file=sys.stderr, flush=True)

    def close(self):
        if self.engine:
            self.engine.close()
        pg.quit()

    def font(self, size):
        if size not in self.fonts:
            self.fonts[size] = pg.font.Font(None, size)
        return self.fonts[size]

    def text(self, value, x, y, size=15, color=PAPER, right=False):
        # The aliased SDL font stays sharp when enlarged with the scene.
        label = self.font(size).render(str(value), False, color)
        self.page.blit(label, (x - label.get_width() if right else x, y))
        return label.get_width()

    def present(self):
        bounds = self.display.get_rect()
        pitch = min(bounds.w // 320, bounds.h // 200)
        self.area = (pg.Rect(0, 0, 320*pitch, 200*pitch) if pitch else self.page.get_rect().fit(bounds))
        self.area.center = bounds.center
        if bounds.size == self.page.get_size():
            self.display.blit(self.page, (0, 0))
        elif self.area.width and self.area.height:
            self.display.fill(INK)
            pg.transform.scale(self.page, self.area.size, self.display.subsurface(self.area))
        pg.display.flip()

    def window_event(self, event):
        """Handle closing, redraws and F11. True when *event* needs nothing more."""
        if event.type == pg.QUIT:
            self.closed = True
            return False
        if event.type in (pg.WINDOWEXPOSED, pg.WINDOWRESIZED, pg.WINDOWRESTORED):
            self.present()
        if event.type == pg.KEYDOWN and event.key == pg.K_F11:
            if not self.fullscreen:
                self.windowed = self.display.get_size()
            self.fullscreen = not self.fullscreen
            size = (0, 0) if self.fullscreen else self.windowed
            self.display = pg.display.set_mode(size, pg.FULLSCREEN if self.fullscreen else pg.RESIZABLE)
            self.present()
            return True
        return event.type not in (pg.KEYDOWN, pg.MOUSEBUTTONDOWN, pg.TEXTINPUT)

    def clicked(self, event):
        """The button under a left click, if any."""
        if event.button != 1 or not self.area.collidepoint(event.pos):
            return None
        point = ((event.pos[0] - self.area.x) * W / self.area.w,
                 (event.pos[1] - self.area.y) * H / self.area.h)
        for name, rect in self.buttons.items():
            if rect.collidepoint(point):
                self.focus = name
                return name
        return None

    def action(self):
        """One user action per tick. Preserve queued input following that action."""
        if self.closed:  # a nested dialog may have consumed the close event
            return "quit"
        while event := pg.event.poll():
            if self.window_event(event):
                continue
            if self.closed:
                return "quit"
            if event.type == pg.KEYDOWN:
                if event.key == pg.K_TAB and self.buttons:
                    keys = list(self.buttons)
                    index = keys.index(self.focus) if self.focus in keys else -1
                    self.focus = keys[(index + (-1 if event.mod & pg.KMOD_SHIFT else 1)) % len(keys)]
                    return "focus"
                if event.key == pg.K_RETURN:
                    return self.focus or "start"
                return pg.key.name(event.key)
            if event.type == pg.MOUSEBUTTONDOWN and (name := self.clicked(event)):
                return name
        return ""

    def key(self):
        action = self.action()
        if action in ("f", "finish"):
            return "f"
        if action in ("quit", "q", "save"):
            return "q"
        if action in ("space", "p", "pause", "escape"):
            return " "
        if action in ("s", "settings"):
            return "s"
        return ""

    def button(self, name, bounds, title, primary=False):
        rect = self.buttons[name] = pg.Rect(bounds)
        fill = ORANGE if primary else DECK
        pg.draw.rect(self.page, fill, rect)
        pg.draw.rect(self.page, PAPER if self.focus == name else (ORANGE if primary else LINE), rect, 1)
        clip = self.page.get_clip()
        self.page.set_clip(rect.inflate(-8, 0))
        self.text(title, rect.x + 10, rect.centery - 8, 21, INK if primary else PAPER)
        self.page.set_clip(clip)

    def gear(self, name, bounds):
        """A square settings button with a pixel cog."""
        self.button(name, bounds, "")
        x, y = self.buttons[name].center
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)):
            size = 4 if dx and dy else 5
            pg.draw.rect(self.page, PAPER, (x + dx*8 - size//2, y + dy*8 - size//2, size, size))
        pg.draw.circle(self.page, PAPER, (x, y), 7)
        pg.draw.circle(self.page, DECK, (x, y), 3)

    def header(self, mode, course=""):
        self.buttons.clear()
        self.page.fill(INK)
        for x in (14, 22, 30):
            pg.draw.polygon(self.page, ORANGE, [(x, 24), (x+6, 11), (x+10, 11), (x+4, 24)])
        self.text("SPINLOCK", 49, 6, 31)
        if course:
            pg.draw.line(self.page, LINE, (188, 8), (188, 28))
            self.text(course, 201, 10, 21)
        self.text(mode, W - 17, 10, 20, MINT, right=True)

    def world(self, route, ride, workout=None, paused=True, area=ROAD):
        w = self.canvas.w
        rows = round(area.height * w / (2 * area.width))
        if self.engine:
            try:
                pixels = self.engine.render_world(route, ride, workout, paused, w, rows, self.args.ftp,
                                                  landscape_only=True)
            except RuntimeError as exc:
                self.use_python(str(exc))
                return self.world(route, ride, workout, paused, area)
        else:
            step = workout.at(ride.elapsed) if workout else None
            buffer = _render_world_hd(self.canvas, 0, rows, route, ride, paused, step, workout,
                                      self.args.ftp, landscape_only=True)
            pixels = bytes(chain.from_iterable(chain.from_iterable(buffer.px)))
        scene = pg.image.frombuffer(pixels, (w, rows * 2), "RGB")
        pg.transform.scale(scene.convert(self.page), area.size, self.page.subsurface(area))
        if area == ROAD and route.scenery:
            self._world_labels(route, ride, w, rows, area, paused or bool(workout))
        phase = 0 if paused else int(ride.elapsed * (ride.cadence or 0) / 15) % 4
        sway = 0
        if not paused and route.at(ride.distance).grade >= .06 and (ride.watts or 0) >= 170:
            sway = (-2, 0, 2, 0)[phase]
        blink = not paused and int(ride.elapsed * 3.5) % 2 == 0
        rider = self.riders[phase, blink]
        self.page.blit(rider, rider.get_rect(midbottom=(area.centerx + area.w//10 + sway, area.bottom-13)))

    def _world_labels(self, route, ride, w, rows, area, has_banner):
        """Draw up to three non-overlapping street blades, town boards and landmark captions."""
        sx, sy = area.width / w, area.height / (rows * 2)
        font = self.font(18)
        taken, said = [], set()
        top_min = area.top + (48 if has_banner else 10)
        for _, _, lx, ly, text, ink, plate in world_labels(route, ride, w, rows):
            if len(taken) == 3:
                break
            if text in said:
                continue
            surf = font.render(text, False, ink)
            bw, bh = surf.get_width() + 14, surf.get_height() + 6
            bx = max(area.left + 8, min(area.right - bw - 8, round(area.left + lx * sx - bw / 2)))
            by = max(top_min, min(area.bottom - bh - 12, round(area.top + ly * sy - bh / 2)))
            rect = pg.Rect(bx, by, bw, bh)
            if any(rect.inflate(10, 8).colliderect(other) for other in taken):
                continue
            said.add(text)
            taken.append(rect)
            border = tuple(min(255, c + 44) for c in plate)
            pg.draw.rect(self.page, plate, rect)
            pg.draw.rect(self.page, border, rect, 1)
            self.page.blit(surf, (bx + 7, by + 3))

    def profile(self, route, distance, x, y, width=207, height=28):
        """Cache the course silhouette. Only its position marker moves."""
        if self.graph_route != (route, width, height):
            self.graph_route = (route, width, height)
            self.graph = pg.Surface((width, height))
            self.graph.fill(INK)
            heights = [route.at(route.length * i / (width-1)).elevation for i in range(width)]
            low, high = min(heights), max(heights)
            for i, h in enumerate(heights):
                top = height-2 - round((h - low) * (height-4) / max(high - low, 1))
                pg.draw.line(self.graph, LINE, (i, top), (i, height-1))
                self.graph.set_at((i, top), MINT)
        self.page.blit(self.graph, (x, y))
        mark = x + round((distance % route.length) / route.length * (width-1))
        pg.draw.line(self.page, ORANGE, (mark, y), (mark, y+height-1), 2)

    def draw(self, route, ride, workout, mode, paused, target=None):
        self.header("PAUSED" if paused else mode, route.name.split(" (")[0])
        self.world(route, ride, workout, paused)
        self.text(f"LAP {1 + int(ride.distance // route.length):02d}    {ride.distance/1000:.2f} KM",
                  490, 11, 18, MUTED)
        self.profile(route, ride.distance, 651, 8, 118, 20)
        for x, label, value, unit, color in (
            (14, "POWER", ride.watts, "W", ORANGE),
            (149, "SPEED", f"{ride.speed * 3.6:.1f}", "km/h", PAPER),
            (285, "CADENCE", ride.cadence, "rpm", PAPER),
            (407, "HEART RATE", ride.hr, "bpm", MINT)
        ):
            if x != 14:
                pg.draw.line(self.page, LINE, (x-10, 548), (x-10, 592))
            self.text(label, x, 546, 17, MUTED)
            if value is None:
                value = "--"
            elif isinstance(value, float):
                value = round(value)
            width = self.text(value, x, 560, 43, color)
            self.text(unit, x + width + 4, 577, 19, MUTED)
        self.text("RIDE TIME", 536, 546, 17, MUTED)
        self.text(clock(ride.elapsed), 536, 568, 29)
        self.text(f"{route.at(ride.distance).grade:+.1%} grade", 640, 548, 19)
        self.text(f"{ride.gain:.0f} m climbed", 640, 576, 18, MUTED)
        self.gear("settings", (752, 554, 34, 34))
        self.button("pause", (794, 544, 76, 26), "Resume" if paused else "Pause")
        self.button("finish", (878, 544, 68, 26), "Finish")
        self.button("save", (794, 573, 152, 26), "Save for later")
        if paused or workout:
            step = workout.at(ride.elapsed) if workout else None
            label = "Paused" if paused else f"{step.label}   {clock(step.remaining)}"
            if target is not None and not paused:
                label += f"   {target} W"
            width = min(W - 30, 20 + self.fonts[20].size(label)[0])
            pg.draw.rect(self.page, INK, (14, 49, width, 27))
            self.text(label, 24, 55, 20, ORANGE)
        self.present()
        if self.stats:
            self.stats.frame()

    def setup(self, route, preview, source, workout):
        self.header("RIDE SETUP")
        self.page.blit(preview, GARAGE_ROAD)
        self.text(route.name.split(" (")[0], 16, 488, 34)
        self.text(f"{route.length/1000:.2f} KM    /    {route.gain_between(0, route.length):.0f} M ASCENT",
                  17, 524, 17, MUTED)
        self.button("left", (387, 496, 49, 37), " <")
        self.button("right", (444, 496, 49, 37), " >")
        self.button("settings", (507, 496, 112, 37), "Settings")
        self.profile(route, 0, 735, 501)
        pg.draw.rect(self.page, DECK, (0, 551, W, H-551))
        self.text("SENSORS", 16, 569, 16, MUTED)
        self.button("source", (80, 558, 251, 35), source)
        self.text("WORKOUT", 353, 569, 16, MUTED)
        self.button("workout", (430, 558, 230, 35), workout)
        self.button("rides", (672, 558, 110, 35), "Saved rides")
        self.button("start", (792, 558, 151, 35), "Start ride    >", primary=True)
        self.present()

    def notice(self, title, detail, button="Continue"):
        self.header("")
        self.text(title, 32, 170, 49, ORANGE)
        self.text_block(str(detail), 33, 230)
        if button:
            self.focus = "continue"
            self.button("continue", (775, 532, 168, 44), button, primary=True)
        self.present()

    def text_block(self, text, x, y):
        font = self.font(25)
        line = ""
        for word in text.split():
            if font.size(line + " " + word)[0] > W-2*x:
                self.text(line, x, y, 25)
                y += 27
                line = ""
            while font.size(word)[0] > W-2*x:
                self.text(word[:50], x, y, 25)
                y += 27
                word = word[50:]
            line = (line + " " + word).strip()
        self.text(line, x, y, 25)

    async def dismiss(self):
        while not self.closed and self.action() not in ("continue", "escape", "q", "space", "quit"):
            await asyncio.sleep(.05)

    async def during(self, operation):
        """Keep SDL responsive while BlueZ scans, connects or waits for an acknowledgement."""
        task = asyncio.ensure_future(operation)  # a coroutine, or a shielded future
        try:
            while not task.done():
                await asyncio.wait((task,), timeout=.08)
                if task.done():
                    break
                # A running ride and its normal controls consume their own key events.
                if pg.event.peek(pg.QUIT):
                    self.closed = True
                    return None
                if not self.buttons:
                    if self.action() in ("quit", "escape", "q"):
                        return None
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def choose(self, title, choices, section="SENSORS", detail=None):
        """Choose a row using the mouse, keyboard focus or page arrows."""
        page = 0
        if section != "SENSORS":
            self.focus = "cancel"
        while not self.closed:
            self.header(section)
            self.text(title, 24, 52, 42)
            if detail:
                self.text(detail, 24, 99, 21, MUTED)
            for row, (label, value) in enumerate(choices[page*6:page*6+6]):
                self.button(str(page*6+row), (24, 133+row*54, 912, 44), label)
            self.button("cancel", (24, 523, 108, 40), "Back")
            if section == "SENSORS":
                self.button("rescan", (147, 523, 108, 40), "Rescan")
            if page:
                self.button("left", (681, 523, 120, 40), "Previous")
            if (page+1)*6 < len(choices):
                self.button("right", (816, 523, 120, 40), "Next")
            self.present()
            while not (action := self.action()):
                await asyncio.sleep(.05)
            if action.isdecimal() and action in self.buttons:
                return choices[int(action)][1]
            if action in ("quit", "escape", "q", "cancel"):
                return "cancel"
            if action == "rescan":
                return action
            if action == "left" and page:
                page -= 1
            if action == "right" and (page+1)*6 < len(choices):
                page += 1
        return "cancel"

    async def sensors(self):
        while not self.closed:
            self.notice("Finding sensors", "Wake your trainer and heart-rate strap. Esc cancels.", button=None)
            try:
                devices = await self.during(scan_devices())
            except (OSError, RuntimeError) as exc:
                self.notice("Scan failed", exc)
                await self.dismiss()
                return
            if devices is None:
                return
            def choices(role):
                return [(f"{d.name[:48]}    {d.address}", d.address) for d in devices if role in d.roles]
            self.focus = "0"
            trainers = [("Demo sensors", None), *choices("trainer")]
            trainer = await self.choose("Select a trainer" if len(trainers) > 1 else "No FTMS trainers found", trainers)
            if trainer == "rescan":
                continue
            if trainer == "cancel":
                return
            straps = choices("heart-rate")
            hr = self.args.hr
            if trainer and straps:
                self.focus = "0"
                hr = await self.choose("Heart-rate source", [("Trainer heart rate", None), *straps])
                if hr == "rescan":
                    continue
                if hr == "cancel":
                    return
            self.args.trainer, self.args.hr = trainer, hr if trainer else None
            return next((d.name for d in devices if d.address == trainer), "Demo / scan sensors")

    async def prompt(self, title, detail, value="", check=str, unit="", secret=False, button="Save"):
        """Edit one line of text. Returns check(text), or None if the user backs out.

        *check* raises ValueError to keep the prompt open with its message. The current value
        starts selected, so typing replaces it. Ctrl+V pastes, Ctrl+Backspace clears and Esc cancels.
        """
        value, problem = str(value), ""
        selected = bool(value)
        pg.key.start_text_input()
        try:
            while not self.closed:
                self.notice(title, detail, button=None)
                self.focus = "continue"
                box = pg.Rect(33, 300, W - 66, 58)
                pg.draw.rect(self.page, DECK, box)
                pg.draw.rect(self.page, ORANGE, box, 1)
                shown = ("*" * len(value) if secret else value)[-44:]
                if selected:
                    pg.draw.rect(self.page, LINE, (box.x + 10, box.y + 10, self.font(38).size(shown)[0] + 8, 36))
                width = self.text(shown, box.x + 14, box.y + 15, 38, PAPER)
                if not selected and int(time.monotonic() * 2) % 2 == 0:
                    pg.draw.rect(self.page, ORANGE, (box.x + 16 + width, box.y + 13, 3, 32))
                if unit:
                    self.text(unit, box.right - 14, box.y + 19, 25, MUTED, right=True)
                if problem:
                    self.text(problem, 33, 372, 21, ORANGE)
                self.button("cancel", (33, 532, 120, 44), "Back")
                self.button("clear", (166, 532, 120, 44), "Clear")
                self.button("continue", (775, 532, 168, 44), button, primary=True)
                self.present()
                submit = False
                events = pg.event.get()
                for index, event in enumerate(events):
                    if self.window_event(event):
                        continue
                    if self.closed:
                        return None
                    # Typing, pasting or deleting replaces a selected value.
                    if event.type == pg.TEXTINPUT:
                        value = ("" if selected else value) + "".join(ch for ch in event.text if ch.isprintable())
                        selected = False
                    elif event.type == pg.KEYDOWN:
                        ctrl = event.mod & (pg.KMOD_CTRL | pg.KMOD_META)
                        if event.key == pg.K_ESCAPE:
                            return None
                        if event.key in (pg.K_RETURN, pg.K_KP_ENTER):
                            submit = True
                        elif event.key == pg.K_BACKSPACE:
                            value, selected = "" if ctrl or selected else value[:-1], False
                        elif event.key == pg.K_v and ctrl:
                            with suppress(pg.error, AttributeError):
                                pasted = "".join(ch for ch in pg.scrap.get_text() if ch.isprintable())
                                value, selected = ("" if selected else value) + pasted, False
                    elif event.type == pg.MOUSEBUTTONDOWN:
                        name = self.clicked(event)
                        if name == "cancel":
                            return None
                        if name == "clear":
                            value, selected = "", False
                        submit = submit or name == "continue"
                    value = value[:200]
                    if submit:
                        for later in events[index + 1:]:
                            pg.event.post(later)  # a close or keypress after Enter belongs to the next screen
                        break
                if submit:
                    try:
                        return check(value.strip())
                    except ValueError as exc:
                        problem = str(exc)
                await asyncio.sleep(.03)
            return None
        finally:
            pg.key.stop_text_input()

    async def enter_ftp(self):
        """Ask for FTP before a trainer workout and remember it in the settings file."""
        ftp = await self.prompt("Functional threshold power",
                                "Enter your FTP in watts for this trainer workout. It is saved in your settings.",
                                check=required_ftp, unit="W", button="Use FTP")
        if ftp is not None:
            with suppress(OSError, ValueError):
                config.update(ftp=ftp)
        return ftp

    def settings_page(self, settings, riding, problem=""):
        self.header("SETTINGS")
        self.text("Rider settings", 24, 58, 42)
        hints = {
            "rider_kg": "Climbing mass, and the CdA estimate when CdA is auto",
            "bike_kg": f"Added to rider weight: {settings.mass:.1f} kg in total",
            "ftp": "Workout targets and power-zone colours",
            "cda": "Drag area. Clear it to estimate from rider weight",
        }
        for row, (name, (label, unit, *_)) in enumerate(config.FIELDS.items()):
            y = 112 + row * 62
            value = getattr(settings, name)
            if name == "cda" and value is None:
                shown = f"auto  {settings.drag_area:.3f} {unit}"
            elif value is None:
                shown = "not set"
            else:
                shown = f"{value:g} {unit}"
            self.text(label, 24, y + 12, 25)
            self.button(name, (220, y, 250, 44), shown)
            self.text(hints[name], 490, y + 14, 19, MUTED)
        try:
            account = strava.load()
            shown = f"On: {account.get('athlete') or 'your Strava account'}" if strava.linked(account) else "Set up"
        except strava.StravaError:
            shown = "Needs attention"
        self.text("Strava", 24, 372, 25)
        self.button("strava", (220, 360, 250, 44), shown)
        self.text("Upload finished rides to your Strava account", 490, 374, 19, MUTED)
        if riding:
            self.text("Weight and CdA apply now. Workout targets keep the FTP the ride started with.", 24, 424, 19, MINT)
        if problem:
            self.text_block(problem, 24, 452)
        self.text(f"Saved in {config.path()}", 24, 510, 17, MUTED)
        self.button("done", (775, 532, 168, 44), "Done", primary=True)
        self.present()

    async def settings(self, riding=False, changed_ride=None):
        """Edit the settings file. Changes apply to the current ride options at once.

        *changed_ride* is called after each saved edit during a ride, to record it in the ride journal.
        """
        args = self.args
        problem = ""
        try:
            settings = config.load()
        except ValueError as exc:
            settings, problem = config.Settings(), f"{exc} Saving a setting here replaces the file with these values."
        self.focus = "done"
        while not self.closed:
            self.settings_page(settings, riding, problem)
            while not (action := self.action()):
                await asyncio.sleep(.05)
            if action in ("quit", "q", "escape", "done"):
                return
            if action == "strava":
                await self.strava()
                self.focus = "strava"
                continue
            if action not in config.FIELDS:
                continue
            label, unit, low, high, whole, optional = config.FIELDS[action]
            current = getattr(settings, action)
            detail = f"From {low:g} to {high:g} {unit}."
            if optional:
                detail += " Leave it empty to " + ("estimate it from rider weight." if action == "cda"
                                                   else "be asked before a trainer workout.")
            # The check wraps its result so an emptied field (None) differs from Back (None).
            value = await self.prompt(label, detail, "" if current is None else f"{current:g}",
                                      check=lambda text, name=action: [config.check(name, text)], unit=unit)
            self.focus = action
            if value is None:
                continue
            try:
                changed = replace(settings, **{action: value[0]})
                config.save(changed)
                settings, problem = changed, ""
            except (OSError, ValueError) as exc:
                problem = f"Could not save settings: {exc}"
                continue
            # Change only what this edit determines, so a --mass or --cda given for this ride stands.
            # What an edit sets now follows the settings file, so later edits keep it current.
            source = getattr(args, "from_settings", set())
            if action == "ftp":
                if settings.ftp or not riding:  # a ride keeps some FTP for its zone colours
                    args.ftp = settings.ftp
                    source = source | {"ftp"}
            elif action in ("rider_kg", "bike_kg"):
                args.mass = settings.mass
                source = source | {"mass"}
                if action == "rider_kg" and settings.cda is None and "cda" in source:
                    args.cda = settings.drag_area
            else:
                args.cda = settings.drag_area  # a value, or the estimate when cleared to auto
                source = source | {"cda"}
            args.from_settings = source
            if changed_ride:
                changed_ride()  # into the ride journal now, not when the screen closes

    async def saved_rides(self):
        """Manage recovery files without pairing sensors or starting a ride."""
        while not self.closed:
            self.notice("Saved rides", "Reading ride cache…", button=None)
            entries = await self.during(asyncio.to_thread(journal.cached_rides))
            if entries is None:
                return None
            if not entries:
                self.notice("No saved rides", "Stopped rides in exports/ will appear here.", "Back")
                await self.dismiss()
                return None
            path = await self.choose("Select a saved ride", entries, "SAVED RIDES")
            if path == "cancel":
                return None
            selected = None
            try:
                selected = path.lstat()
                saved = journal.read(path)
                detail = saved.summary()
                actions = [] if saved.finished or saved.expired else [("Resume ride", "resume")]
                actions.append(("Finish ride and export GPX", "finish"))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                detail = f"Cannot read ride: {exc}"
                actions = []
            actions.append(("Remove from ride cache", "remove"))
            action = await self.choose(path.name, actions, "SAVED RIDES", detail)
            try:
                if action == "resume":
                    return saved
                if action == "finish":
                    self.notice("Finishing ride", "Writing GPX…", button=None)
                    # Once started, an export runs to the end so its upload is never skipped. Esc only
                    # keeps the window waiting; closing the window still closes it.
                    export = asyncio.ensure_future(asyncio.to_thread(
                        journal.export_saved, path, expect=journal.identity(saved)))
                    while not export.done() and not self.closed:
                        await self.during(asyncio.shield(export))
                    if pg.event.peek(pg.QUIT):  # a close that came as the export finished
                        self.closed = True
                    if self.closed:
                        return None
                    target = await export
                    if strava.wants_upload(saved.settings.get("demo", True)):
                        await self.upload(target)
                    else:
                        self.notice("Ride exported", str(target), "Back")
                        await self.dismiss()
                if action == "remove":
                    confirm = await self.choose("Remove this cached ride?", [("Remove cached ride", "remove")],
                                                "SAVED RIDES", f"{path.name} will be deleted. Any GPX is kept.")
                    if confirm == "remove":
                        with journal.claim(path):
                            current = path.lstat()
                            if (selected is None or not os.path.samestat(selected, current)
                                    or selected.st_size != current.st_size or selected.st_mtime_ns != current.st_mtime_ns):
                                raise ValueError("This ride changed. Select it again.")
                            path.unlink()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.notice("Cannot update ride", exc, "Back")
                await self.dismiss()
        return None

    def strava_page(self, data, problem=""):
        self.header("STRAVA")
        self.text("Strava uploads", 24, 58, 42)
        if strava.linked(data):
            self.text(f"Connected as {data.get('athlete') or 'your Strava account'}", 24, 118, 34, MINT)
            self.text_block("Rides upload when you finish them. Demo rides never do. If an upload fails, the GPX stays "
                            "in exports/ and spinlock --strava-upload FILE sends it later.", 24, 162)
            self.text("Auto-upload", 24, 262, 25)
            self.button("auto", (220, 250, 250, 44), "On" if data.get("auto_upload", True) else "Off")
            self.text("Off keeps rides on this computer only", 490, 264, 19, MUTED)
            self.button("disconnect", (220, 312, 250, 44), "Disconnect")
            self.text("Revokes Spinlock's access. Your app keys stay saved", 490, 326, 19, MUTED)
        else:
            # Spinlock has no shared Strava app, so each rider makes one: a minute's work on Strava.
            steps = (
                "1.  Sign in at Strava's API page. Creating an app needs a Strava subscription.",
                "2.  Create an application. Any name, category Training, website http://localhost",
                "3.  Set Authorization Callback Domain to  localhost",
                "4.  Copy its Client ID and Client Secret into Enter keys below",
                "5.  Select Connect and approve. Keep the box for uploading activities ticked.",
            )
            for row, step in enumerate(steps):
                self.text(step, 24, 112 + row * 30, 22)
            self.text(strava.APP_PAGE, 50, 270, 22, MINT)
            keys = f"App keys saved: Client ID {data['client_id']}" if data.get("client_id") else "No app keys yet"
            self.text(keys, 24, 306, 22, MUTED)
            self.button("website", (24, 340, 210, 44), "Open API page")
            self.button("keys", (246, 340, 180, 44), "Change keys" if data.get("client_id") else "Enter keys")
            if data.get("client_id"):
                self.button("connect", (438, 340, 160, 44), "Connect", primary=True)
                self.button("forget", (610, 340, 180, 44), "Remove keys")
        if problem:
            self.text_block(problem, 24, 400)
        self.text(f"Keys and tokens: {strava.path()} (plain text that only you can read)", 24, 510, 17, MUTED)
        self.button("done", (775, 532, 168, 44), "Done", primary=True)
        self.present()

    async def strava(self):
        """Set up, connect and disconnect Strava uploads with the rider's own API application."""
        problem = ""
        data = {}
        with suppress(strava.StravaError):
            data = strava.load()
        self.focus = "done" if strava.linked(data) else "connect" if data.get("client_id") else "keys"
        while not self.closed:
            try:
                data = strava.load()
            except strava.StravaError as exc:
                data, problem = {}, f"{exc} Enter keys replaces the file."
            self.strava_page(data, problem)
            while not (action := self.action()):
                await asyncio.sleep(.05)
            if action in ("quit", "q", "escape", "done"):
                return
            if action not in self.buttons:
                continue
            problem = ""
            try:
                if action == "website" and not strava.open_browser(strava.APP_PAGE):
                    problem = f"No browser opened here. Visit {strava.APP_PAGE} on any device."
                elif action == "keys":
                    await self.strava_keys(data)
                elif action == "connect":
                    problem = await self.strava_connect(data)
                elif action == "auto":
                    strava.change(auto_upload=not data.get("auto_upload", True))
                elif action == "disconnect":
                    self.notice("Disconnecting", "Revoking Spinlock's access on Strava.", button=None)
                    await self.during(asyncio.to_thread(strava.disconnect))
                elif action == "forget":
                    strava.forget()
            except (strava.StravaError, OSError) as exc:
                problem = str(exc)
            self.focus = action if problem else {"website": "keys", "keys": "connect", "connect": "done",
                                                 "disconnect": "connect", "forget": "keys"}.get(action, action)

    async def strava_keys(self, data):
        client_id = await self.prompt("Strava Client ID", "The number beside Client ID on your Strava API page.",
                                      data.get("client_id", ""), strava.check_client_id, button="Next")
        if client_id is None:
            return
        saved = data.get("client_secret") if client_id == data.get("client_id") else None
        secret = await self.prompt(
            "Strava Client Secret", "Copy the Client Secret from your Strava API page and paste it with Ctrl+V."
            + (" Leave it empty to keep the saved one." if saved else ""),
            check=lambda text: strava.check_secret(text) if text or not saved else saved, secret=True)
        if secret is not None:
            strava.set_app(client_id, secret)

    async def strava_connect(self, data):
        """Approve Spinlock on Strava. Returns a problem to show, or ""."""
        with strava.Login(data) as login:
            opened = strava.open_browser(login.url)
            self.focus = "paste"
            while not self.closed:
                lead = ("Approve Spinlock in the browser that opened." if opened else
                        "No browser opened here. Open this address on any device:")
                self.notice("Connect Strava", f"{lead} {login.url}", button=None)
                self.text_block("Approving on another device? Its last page will not load. Copy that page's "
                                "address and select Paste address.", 33, 440)
                self.button("cancel", (24, 532, 120, 44), "Back")
                self.button("open", (156, 532, 200, 44), "Open browser")
                self.button("paste", (743, 532, 200, 44), "Paste address", primary=True)
                self.present()
                if reply := login.poll():
                    break
                action = self.action()
                if action in ("quit", "q", "escape", "cancel"):
                    return ""
                if action == "open":
                    opened = strava.open_browser(login.url)
                elif action == "paste":
                    def pasted(text):
                        login.code(text)  # raises StravaError, a ValueError, to keep the prompt open
                        return text
                    reply = await self.prompt("Paste the address", "Paste the whole address from the browser "
                                              "after approving. It contains code=.", check=pasted, button="Connect")
                    if reply:
                        break
                    self.focus = "paste"
                await asyncio.sleep(.1)
            else:
                return ""
            self.notice("Connecting", "Collecting the Strava sign-in.", button=None)
            try:
                await self.during(asyncio.to_thread(login.finish, reply))
            except strava.StravaError as exc:
                return str(exc)
        return ""

    async def upload(self, path):
        """Send a finished ride to Strava and show where it went. The GPX stays on disk either way."""
        while not self.closed:
            self.notice("Uploading to Strava", f"Saved {path}. Esc stops waiting.", button=None)
            stop = threading.Event()
            try:
                try:
                    url = await self.during(asyncio.to_thread(strava.upload, path, stop=stop))
                finally:
                    stop.set()  # after Esc, the worker stops polling instead of holding up exit
                if url is None:
                    return
                title, detail, extra = "On Strava", f"{url}    The GPX stays in {path}.", "view"
            except (strava.StravaError, OSError) as exc:
                url = getattr(exc, "url", None)
                title = "Already on Strava" if url else "Strava upload failed"
                detail = f"{exc} The ride is saved in {path}."
                if not url:
                    detail += f" Retry now, or later with spinlock --strava-upload {path}"
                extra = "view" if url else "retry"
            self.notice(title, detail, "Close")
            self.button(extra, (595, 532, 168, 44), "View on Strava" if extra == "view" else "Retry")
            self.present()
            while (action := self.action()) not in ("continue", "escape", "q", "space", "quit", "retry"):
                if action == "view":
                    strava.open_browser(url)
                await asyncio.sleep(.05)
            if action != "retry":
                return

    async def garage(self):
        from .__main__ import restore

        args = self.args
        courses = list(COURSES)
        workouts = list(dict.fromkeys([None, "intervals", args.workout]))
        sensor = "Demo / scan sensors"
        seed = args.seed if args.seed is not None else secrets.randbelow(1_000_000)
        loaded = None
        self.focus = "start"
        while not self.closed:
            if loaded != args.route:
                route = make_route(args.route, seed)
                self.world(route, Ride(distance=route.length * .18), area=GARAGE_ROAD)
                preview = self.page.subsurface(GARAGE_ROAD).copy()
                loaded = args.route
            ftp = "set FTP" if args.trainer and not args.ftp else f"{args.ftp or 200} W"
            workout = "Free ride" if not args.workout else f"{Path(args.workout).stem} / {ftp}"
            self.setup(route, preview, sensor, workout)
            while not (action := self.action()):
                await asyncio.sleep(.05)
            if action in ("quit", "q", "escape"):
                return None
            if action in ("left", "right"):
                offset = -1 if action == "left" else 1
                args.route = courses[(courses.index(args.route) + offset) % len(courses)]
            elif action == "workout":
                args.workout = workouts[(workouts.index(args.workout) + 1) % len(workouts)]
            elif action == "source":
                sensor = await self.sensors() or sensor
                self.focus = "source"
            elif action == "settings":
                await self.settings()
                self.focus = "settings"
            elif action == "rides":
                saved = await self.saved_rides()
                self.focus = "rides"
                if saved is None:
                    continue
                try:
                    restore(args, saved)
                except ValueError as exc:
                    self.notice("Cannot resume", exc)
                    await self.dismiss()
                    continue
                return make_route(args.route, args.seed)
            elif action == "start":
                args.demo = args.trainer is None
                if args.workout and args.trainer and args.ftp is None:
                    args.ftp = await self.enter_ftp()
                    if args.ftp is None:
                        self.focus = "start"
                        continue
                args.seed = seed  # record and replay the rolling course this preview showed
                return route
        return None


async def launch(args):
    from .__main__ import finished, run

    window = None
    try:
        window = Window(args)
        try:
            config.apply(args)
        except ValueError as exc:
            # Ride on defaults so Settings stays reachable to repair the file.
            config.apply(args, config.Settings())
            window.notice("Settings file unreadable", f"{exc} Spinlock uses default settings for now. "
                          "Saving any setting replaces the file.", "Continue")
            await window.dismiss()
        direct = args.demo or args.trainer
        route = None if direct else await window.garage()
        if not direct and route is None:
            return 0
        window.focus = "pause"
        window.notice("Starting ride", args.trainer or COURSES[args.route], button=None)
        if window.stats:
            renderer = "native" if window.engine else "Python"
            print(f"{renderer} renderer | {window.canvas.w} x {round(ROAD.h * window.canvas.w / (2*W)) * 2} scene pixels",
                  flush=True)
            window.stats.reset()
        if args.trainer and args.workout and args.ftp is None:
            args.ftp = await window.enter_ftp()
            if args.ftp is None:
                return 0
            window.notice("Connecting", args.trainer, button=None)
        path = await window.during(run(args, screen=window, route=route))
        if path and not window.closed:
            if finished(path) and strava.wants_upload(args.demo):
                await window.upload(path)  # F pressed or workout done: someone finished it, even with --duration
            elif not args.duration:
                window.notice("Ride saved", path, "Close")
                await window.dismiss()
        return 0
    except pg.error as exc:
        raise RuntimeError(f"Could not open the cycling display: {exc}") from exc
    except (ValueError, RuntimeError, OSError) as exc:
        if window and not window.closed and not args.duration:
            window.notice("Ride stopped", exc, "Close")
            await window.dismiss()
        raise
    finally:
        if window:
            window.close()
        else:
            pg.quit()
