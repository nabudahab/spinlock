"""Pixel and text parity between the Python renderer and the Rust engine.

    python native/tools/parity.py [--every 400] [--sizes 120x30,80x16,180x45] [--courses kerber,rolling]
                                  [--seeds 40] [--dump DIR]

For every course, a frame every ``--every`` metres at each size, it renders the 3D world with
``screen._render_world_hd`` and with the engine and compares the pixel buffers, then renders the
whole screen (``screen.render``) both ways and compares the text. The ride state varies from frame
to frame (speed, sensors, pause, a workout with its arch, plain/256/truecolor) so every layout runs.
Before that it checks the pieces on their own, so a change on the Python side shows up even where
no sampled frame happens to draw it: every painter in ``sprites.PAINTERS`` at many scales, seeds,
sizes and colours; every tree kind; ``sprites.colour`` for every colour word the scenery uses; and
the rolling-route generator against ``terrain.make_route("rolling", seed)``.
Run it from the checkout with the Python that runs the tests.
"""
import argparse
import csv
import ctypes
import math
import os
import random
import sys
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1]
# The Python reference: $SPINLOCK_CHECKOUT, else the checkout this native/ folder sits in.
ROOT = Path(os.environ.get("SPINLOCK_CHECKOUT") or NATIVE.parent)
sys.path[:0] = [str(ROOT), str(NATIVE / "python")]

from spinlock import screen, sprites  # noqa: E402
from spinlock.scenery import open_data  # noqa: E402
from spinlock.ride import Ride  # noqa: E402
from spinlock.terrain import COURSES, make_route  # noqa: E402
from spinlock.workouts import Step, Workout, _intervals  # noqa: E402

import spinlock_native  # noqa: E402

SPEEDS = (7.5, 11.2, 3.1, 0.0, 9.4)
WATTS = (210, None, 250, 125, 380)
CADENCE = (88, 90, None, 0, 104)
HEART = (142, None, 150, 132, 171)
COLORS = ("rgb", "256", False)


def sizes(text):
    return [tuple(int(v) for v in item.split("x")) for item in text.split(",")]


def frames(route, every, index0=0):
    """The (index, ride, workout, paused, target, ftp, color) states along a route."""
    workout = _intervals(250)
    # Ramps and a free-ride block: render() infers the FTP from where the ramps end.
    ramps = Workout("Ramp test", (Step("Warm up", 240, 120, 180), Step("Ramp", 480, 180, 340),
                                  Step("Free", 180, None, None), Step("Cool", 240, 200, 110)))
    d, i = 0.0, index0
    while d < route.length:
        ride = Ride(elapsed=d / 7.5 + (i * 37) % 300, distance=d, gain=route.gain_between(0, d),
                    speed=SPEEDS[i % 5], watts=WATTS[i % 5], cadence=CADENCE[i % 5], hr=HEART[i % 5])
        plan = (workout if i % 6 == 1 else ramps) if i % 3 == 1 else None
        target = plan.at(ride.elapsed).watts if plan else None
        # Workout frames occur every third sample. Vary their FTP and colour independently.
        ftp = (None, 250, 200)[(i // 3) % 3] if plan else (None, 230)[i % 2]
        yield i, ride, plan, i % 7 == 3, target, ftp, COLORS[(i + i // 3) % 3]
        d += every
        i += 1


def world_python(route, ride, workout, paused, width, height, ftp):
    if workout and not ftp:  # as render() does before drawing the world
        ftp = max((max(s.start_watts or 0, s.end_watts or 0) for s in workout.steps), default=0) or 200
    canvas = screen.Canvas(width, height + 1)
    step = workout.at(ride.elapsed) if workout else None
    pb = screen._render_world_hd(canvas, 1, height, route, ride, paused, step=step, workout=workout, ftp=ftp)
    return bytes(v for row in pb.px for px in row for v in px)


def compare_pixels(a, b):
    """(differing pixels, largest channel difference)."""
    if a == b:
        return 0, 0
    diff, worst = 0, 0
    for k in range(0, min(len(a), len(b)), 3):
        if a[k:k + 3] != b[k:k + 3]:
            diff += 1
            worst = max(worst, *(abs(a[k + j] - b[k + j]) for j in range(3)))
    return diff + abs(len(a) - len(b)) // 3, worst


def compare_text(a, b):
    """Differing lines between two frames."""
    la, lb = a.split("\n"), b.split("\n")
    return sum(1 for x, y in zip(la, lb) if x != y) + abs(len(la) - len(lb))


def check_rolling(engine, seeds):
    bad = []
    for seed in range(seeds):
        handle = engine.open_route("rolling", seed)
        try:
            ours = engine.route_points(handle)
        finally:
            engine.lib.sl_route_free(handle)
        theirs = [tuple(float(v) for v in p) for p in make_route("rolling", seed)._points]
        if ours != theirs:
            bad.append(seed)
    return bad


def _pixels(pb):
    return bytes(v for row in pb.px for px in row for v in px)


def _pack(rgb):
    return -1 if rgb is None else rgb[0] << 16 | rgb[1] << 8 | rgb[2]


def check_pieces(engine):
    """Painters, trees and colour words one at a time. Returns a list of mismatch descriptions."""
    lib = engine.lib
    lib.sl_painters.restype = ctypes.c_char_p
    lib.sl_colour.argtypes = [ctypes.c_char_p]
    lib.sl_colour.restype = ctypes.c_int32
    lib.sl_paint.argtypes = [ctypes.c_char_p, ctypes.c_int64, ctypes.c_int64, ctypes.c_double, ctypes.c_double,
                             ctypes.c_double, ctypes.c_int64, ctypes.c_int32, ctypes.c_int32, ctypes.c_char_p,
                             ctypes.c_int64, ctypes.c_double, ctypes.c_int64, ctypes.c_int64, ctypes.c_int32,
                             ctypes.c_void_p, ctypes.c_size_t]
    lib.sl_paint.restype = ctypes.c_int64
    lib.sl_tree.argtypes = [ctypes.c_char_p, ctypes.c_int64, ctypes.c_int64, ctypes.c_double, ctypes.c_double,
                            ctypes.c_double, ctypes.c_int64, ctypes.c_int64, ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_size_t]
    lib.sl_tree.restype = ctypes.c_int64
    bad = []
    ours = set(lib.sl_painters().decode().split(","))
    theirs = set(sprites.PAINTERS)
    for name in sorted(theirs - ours):
        bad.append(f"painter {name}: missing from the engine")
    for name in sorted(ours - theirs):
        bad.append(f"painter {name}: no longer in sprites.py")

    # Colour words: the palette, the phrases and everything the landmark table says.
    words = set(sprites.PAINT) | {phrase for phrase, _ in sprites.PHRASES}
    with open_data("landmarks") as table:
        for row in csv.DictReader(table):
            words.update((row.get("walls") or "", row.get("roof") or ""))
    words.update({"Dark-Grey", "light grey metal", "RED BRICK", "tan", "", "sky blue", "no such paint"})
    for word in sorted(words):
        if lib.sl_colour(word.encode()) != _pack(sprites.colour(word)):
            bad.append(f"colour {word!r}: Python {sprites.colour(word)}, engine {lib.sl_colour(word.encode())}")

    width, rows = 200, 70
    out = (ctypes.c_uint8 * (width * rows * 2 * 3))()
    palette = sorted(set(sprites.PAINT.values()))
    painted = 0
    for name in sorted(theirs & ours):
        rng = random.Random(name)
        for trial in range(40):
            m = rng.choice((0.3, 0.55, 0.9, 1.6, 2.4, 3.3, 5.0, 6.5, 8.2, 10.0, 13.0))
            x, base = 100 + rng.uniform(-30, 30), rng.choice((120.0, 131.0, 139.4))
            level, seed, side = rng.choice((0, 1, 3, 5, 8)), rng.randrange(65536), rng.choice((-1, 1))
            walls = rng.choice(palette) if rng.random() < 0.6 else None
            roof = rng.choice(palette) if rng.random() < 0.6 else None
            size = rng.choice(("", "small", "medium", "large", "huge"))
            floors, spin = rng.choice((0, 0, 2, 5, 9)), rng.uniform(0, 2000)
            sun_left = rng.random() < 0.5
            pb = screen.PixelBuffer(width, rows)
            brush = sprites.Brush(pb, x, base, m, level, sun_left)
            brush.walls, brush.roof, brush.size, brush.floors, brush.spin = walls, roof, size, floors, spin
            sprites.PAINTERS[name](brush, seed, side)
            got = lib.sl_paint(name.encode(), width, rows, x, base, m, level, _pack(walls), _pack(roof), size.encode(),
                               floors, spin, seed, side, sun_left, out, len(out))
            painted += 1
            if got < 0 or bytes(out) != _pixels(pb):
                diff, _ = compare_pixels(_pixels(pb), bytes(out))
                bad.append(f"painter {name} (m={m}, seed={seed}, side={side}, size={size!r}, sun_left={sun_left}):"
                           f" {diff} px differ")
                break
    trees = 0
    for kind in ("oak", "maple", "pine", "bush", "street"):
        rng = random.Random(kind)
        for trial in range(60):
            m = rng.choice((0.2, 0.4, 0.7, 1.1, 1.8, 2.6, 4.0, 6.0, 9.0, 14.0))
            x, base = 100 + rng.uniform(-40, 40), rng.choice((110.0, 139.0))
            seed, level, sun_left = rng.randrange(65536), rng.choice((0, 2, 4, 8)), rng.random() < 0.5
            pb = screen.PixelBuffer(width, rows)
            sprites.draw_tree(pb, x, base, m, kind, seed, level, sun_left)
            got = lib.sl_tree(kind.encode(), width, rows, x, base, m, seed, level, sun_left, out, len(out))
            trees += 1
            if got < 0 or bytes(out) != _pixels(pb):
                bad.append(f"tree {kind} (m={m}, seed={seed}, level={level}): differs")
                break
    print(f"pieces: {len(theirs & ours)} painters x 40 draws ({painted}), {trees} trees, {len(words)} colour words"
          f" -> {'all identical' if not bad else f'{len(bad)} mismatches'}")
    for line in bad[:12]:
        print("   ", line)
    return bad


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--every", type=float, default=400.0)
    parser.add_argument("--sizes", type=sizes, default=sizes("120x30,80x16,180x45"))
    parser.add_argument("--courses", default=",".join(COURSES))
    parser.add_argument("--seeds", type=int, default=40, help="rolling-route seeds to compare")
    parser.add_argument("--dump", help="write the first mismatching frames here")
    args = parser.parse_args()
    if not math.isfinite(args.every) or args.every <= 0:
        parser.error("--every must be a positive, finite distance")
    if any(len(size) != 2 or min(size) <= 0 for size in args.sizes):
        parser.error("--sizes needs positive WIDTHxHEIGHT pairs")
    engine = spinlock_native.engine()
    print(f"engine {engine.version}, Python {sys.version.split()[0]}")

    bad_pieces = check_pieces(engine)
    bad_seeds = check_rolling(engine, args.seeds)
    print(f"rolling routes: {args.seeds - len(bad_seeds)}/{args.seeds} seeds give identical points"
          + (f" (differ: {bad_seeds[:10]})" if bad_seeds else ""))

    routes = [(kind, make_route(kind, 7)) for kind in args.courses.split(",")]
    dumped = 0
    total_ok = True
    for width, height in args.sizes:
        n = same_world = px_diff = px_total = worst = 0
        text_n = {c: 0 for c in COLORS}
        text_same = {c: 0 for c in COLORS}
        misses = []
        for kind, route in routes:
            for i, ride, workout, paused, target, ftp, color in frames(route, args.every):
                n += 1
                a = world_python(route, ride, workout, paused, width, height, ftp)
                b = engine.render_world(route, ride, workout, paused, width, height, ftp)
                diff, delta = compare_pixels(a, b)
                px_diff += diff
                px_total += len(a) // 3
                worst = max(worst, delta)
                same_world += diff == 0
                if diff:
                    misses.append(f"world {kind} {ride.distance:.0f} m: {diff} px (max delta {delta})")
                mode = "DEMO / ERG" if target is not None else "LIVE / SIM"
                ta = screen.render(route, ride, workout, mode, paused, width, height, color, target=target, ftp=ftp)
                tb = engine.render(route, ride, workout, mode, paused, width, height, color, target=target, ftp=ftp)
                text_n[color] += 1
                if ta == tb:
                    text_same[color] += 1
                else:
                    misses.append(f"frame {kind} {ride.distance:.0f} m {color or 'plain'}: {compare_text(ta, tb)} lines")
                    if args.dump and dumped < 6:
                        out = Path(args.dump)
                        out.mkdir(parents=True, exist_ok=True)
                        stem = f"{kind}-{ride.distance:.0f}-{width}x{height}-{color or 'plain'}"
                        (out / f"{stem}.python.txt").write_text(ta)
                        (out / f"{stem}.rust.txt").write_text(tb)
                        dumped += 1
        total_ok &= not misses
        share = 100.0 * (1 - px_diff / px_total) if px_total else 100.0
        print(f"\n{width}x{height}: {n} positions")
        print(f"  world pixels: {same_world}/{n} frames identical, {share:.4f}% of {px_total} pixels equal,"
              f" largest channel difference {worst}")
        print("  screen text:  " + ", ".join(f"{c or 'plain'} {text_same[c]}/{text_n[c]}" for c in COLORS)
              + " frames identical")
        for line in misses[:8]:
            print("   ", line)
        if len(misses) > 8:
            print(f"    ... and {len(misses) - 8} more")
    ok = total_ok and not bad_seeds and not bad_pieces
    print("\nPARITY", "OK" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
