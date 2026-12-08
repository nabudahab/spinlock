"""ASCII race dashboard and keyboard input for local terminals."""
import math
import os
import shutil
import sys


def clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def clean(text):
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))


def _road(width, distance, grade, cadence, elapsed, paused):
    """Side-on rider, scrolling farm scenery and a road pitched to the current hill."""
    height = 9
    grid = [[" "] * width for _ in range(height)]

    def put(x, y, text):
        if 0 <= y < height:
            for i, char in enumerate(text):
                if char != " " and 0 <= x + i < width:
                    grid[y][x + i] = char

    center = width // 2
    slope = max(-0.17, min(0.17, grade * 1.7))

    def surface(x):
        return max(5, min(8, 7 - round((x - center) * slope)))

    # Each layer advances with distance. The horizon moves more slowly than the verge.
    put(width - 12, 0, r"\ | /")
    put(width - 13, 1, "- ( ) -")
    cloud = 4 - int(distance / 35) % (width + 8)
    for x in (cloud, cloud + width + 8):
        put(x, 0, " _.._")
        put(x - 1, 1, "(_..__)")
    for x in range(width):
        t = x + distance / 11
        ridge = 2 + round(0.7 * math.sin(t / 6) + 0.5 * math.sin(t / 13))
        last = 2 + round(0.7 * math.sin((t-1) / 6) + 0.5 * math.sin((t-1) / 13))
        put(x, ridge, "_" if ridge == last else "/" if ridge < last else "\\")
    sprites = [
        ("  /\\", " /__\\", "/____\\", "  ||"),
        ("  ____", " /____\\", " | [] |", "_|_||_|"),
        (" --+--", "   |", "   |", "   |"),
    ]
    scroll = int(distance / 2.0)
    for n in range(scroll // 31 - 1, (scroll + width) // 31 + 1):
        x = n * 31 + 6 - scroll
        for j, line in enumerate(sprites[n % len(sprites)]):
            put(x, surface(x) - 4 + j, line)
    for x in range(width):
        y = surface(x)
        put(x, y, "=" if (x + scroll) % 8 < 7 else "-")
        if (x + scroll) % 6 == 0:
            put(x, y + 1, ".")
    bike = ["    __o", "  _ \\<_", " (_)/(_)"]
    if cadence and not paused and int(elapsed * cadence / 30) % 2:
        bike[1] = "  _ /<_"
    # Give the rider a readable silhouette even in front of the farm.
    floor = surface(center)
    for j, line in enumerate(bike):
        y = floor - 3 + j
        for x in range(center - 5, center + 5):
            if 0 <= x < width:
                grid[y][x] = " "
        put(center - 4, y, line)
    return ["".join(row) for row in grid]


def _profile(values, height, marker, bars=False):
    low = min(values)
    high = max(values)
    levels = [round((value - low) / max(1, high - low) * (height - 1)) for value in values]
    rows = []
    for level in reversed(range(height)):
        line = []
        for i, v in enumerate(levels):
            if v == level:
                char = "#" if bars else "_"
                if not bars and i and levels[i-1] != level:
                    char = "/" if levels[i-1] < level else "\\"
            elif v > level:
                char = "|" if bars else "."
            else:
                char = " "
            if marker == i:
                char = "@" if level == v else ":" if level < v else "|"
            line.append(char)
        rows.append("".join(line))
    return rows


def render(route, ride, workout, mode, paused, width, height, color=False, target=None):
    w = max(1, min(116, width - 1))
    lines = []
    palette = {"title": "1;96", "name": "1;97", "road": "32", "hill": "36",
               "work": "33", "status": "1;93", "dim": "90", "metric": "1;97"}

    def add(text, kind="metric"):
        text = clean(text)[:w]
        if color:
            text = f"\x1b[{palette[kind]}m{text}\x1b[0m"
        lines.append(text)

    pos = route.at(ride.distance)
    lap = int(ride.distance / route.length) + 1
    step = workout.at(ride.elapsed) if workout else None

    def val(number):
        return "--" if number is None else str(round(number))

    state = "PAUSED" if paused else mode
    title = "SIMPLE POWER  //  " + state.upper()
    timer = clock(ride.elapsed)
    add(title + " " * max(2, w-len(title)-len(timer)) + timer, "title")
    add(f"{route.name}  /  LAP {lap}" + (f"  /  {workout.name}" if workout else ""), "name")
    if height < 17 or w < 57:
        add(f"{val(ride.watts)} W   {val(ride.cadence)} rpm   {val(ride.hr)} bpm")
        add(f"{ride.speed*3.6:.1f} km/h   {ride.distance/1000:.2f} km")
        add(f"{pos.grade:+.1%} grade   {ride.gain:.0f} m up   {pos.elevation:.0f} m alt", "hill")
        if step:
            effort = f"{target} W" if target is not None else "self-paced"
            add(f"{clock(math.ceil(step.remaining))}  {effort}  {step.label}", "work")
        add("[space] pause/resume  [q] save & quit", "dim")
        return "\n".join(lines[:max(1, height-1)])

    add("-" * w, "dim")
    scene_w = w - 24
    metrics = ["  EFFORT", f"  {val(ride.watts):>4} W",
               f"  {val(ride.cadence):>4} rpm", f"  {val(ride.hr):>4} bpm",
               "", f"  {ride.speed*3.6:>5.1f} km/h", f"  {pos.grade:>+6.1%} grade",
               f"  {ride.gain:>5.0f} m climbed", f"  {ride.distance/1000:>5.2f} km ridden"]
    for j, (row, metric) in enumerate(zip(_road(scene_w, ride.distance, pos.grade, ride.cadence,
                                                  ride.elapsed, paused), metrics)):
        if color:
            lines.append(f"\x1b[32m{row}\x1b[90m |\x1b[{'1;93' if j == 1 else '97'}m{metric}\x1b[0m")
        else:
            add(f"{row} |{metric}", "road")
    lap_km = (ride.distance % route.length) / 1000
    add(f"PROFILE   {lap_km:.2f} / {route.length/1000:.2f} km   |   {pos.elevation:.0f} m ASL", "hill")
    samples = [route.at(route.length*i/(w-1)).elevation for i in range(w)]
    marker = round((ride.distance % route.length) / route.length * (w-1))
    hill_rows = 4 if height >= 24 else 2
    for row in _profile(samples, hill_rows, marker):
        add(row, "hill")
    if step:
        label = "SELF-PACED" if target is None else f"{target} W"
        number = step.index + 1 if step.index is not None else len(workout.steps)
        add(f"BLOCK {number}/{len(workout.steps)}   {label}   {clock(math.ceil(step.remaining))} left   /   {step.label}", "work")
        if height >= 22:
            values = [workout.at(workout.duration * i / w).watts or 0 for i in range(w)]
            index = min(w - 1, int(ride.elapsed / workout.duration * w))
            for row in _profile(values, 3 if height >= 24 else 2, index, bars=True):
                add(row, "work")
            if height >= 24 and number < len(workout.steps):
                nxt = workout.steps[number]
                effort = "self-paced" if nxt.start_watts is None else f"{round(nxt.start_watts)} W"
                add(f"NEXT   {nxt.label}   /   {clock(nxt.duration)}   /   {effort}", "dim")
    else:
        add(f"FREE RIDE   Lap ascent {route.gain_between(0, route.length):.0f} m", "name")
    add("[space] pause / resume     [q] save & finish", "status" if paused else "dim")
    # Keep controls visible in short windows.
    if len(lines) >= height:
        lines = lines[:height-2] + lines[-1:]
    return "\n".join(lines)


class Terminal:
    def __init__(self, enabled=True):
        self.active = enabled and sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
        self.color = self.active and "NO_COLOR" not in os.environ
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
            frame = render(*args, columns, rows, self.color, target=target)
            sys.stdout.write("\x1b[H" + frame.replace("\n", "\x1b[K\r\n") + "\x1b[K\x1b[J")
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
