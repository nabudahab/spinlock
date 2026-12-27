"""Frame times of the Python renderer against the Rust engine, over the same frames.

    python native/tools/bench.py [--every 400] [--sizes 120x30,80x16,180x45] [--courses kerber,rolling]

A frame every ``--every`` metres of every course at each size, timed four ways in turn:
the 3D world alone (``screen._render_world_hd`` / the engine's world) and the whole screen in
truecolor (``screen.render`` / ``spinlock_native.render``, which includes the ctypes call and
decoding the text). The courses are loaded into the engine first (that happens once per ride, and
its time is reported on its own); otherwise nothing is warmed up, on either side: caches fill as
the ride goes.
"""
import argparse
import gc
import math
import os
import sys
import time
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1]
# The Python reference: $SPINLOCK_CHECKOUT, else the checkout this native/ folder sits in.
ROOT = Path(os.environ.get("SPINLOCK_CHECKOUT") or NATIVE.parent)
sys.path[:0] = [str(ROOT), str(NATIVE / "python")]

from spinlock import screen  # noqa: E402
from spinlock.ride import Ride  # noqa: E402
from spinlock.terrain import COURSES, make_route  # noqa: E402

import spinlock_native  # noqa: E402


def sizes(text):
    return [tuple(int(v) for v in item.split("x")) for item in text.split(",")]


def ride_at(route, d):
    """The same mid-ride state as `spinlock-native bench` uses."""
    return Ride(elapsed=d / 7.5, distance=d, gain=route.gain_between(0, d), speed=7.5, watts=210, cadence=88, hr=142)


def stats(times):
    ordered = sorted(times)
    mean = sum(times) / len(times)
    return mean, ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], ordered[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--every", type=float, default=400.0)
    parser.add_argument("--sizes", type=sizes, default=sizes("120x30,80x16,180x45"))
    parser.add_argument("--courses", default=",".join(COURSES))
    args = parser.parse_args()
    if not math.isfinite(args.every) or args.every <= 0:
        parser.error("--every must be a positive, finite distance")
    if any(len(size) != 2 or min(size) <= 0 for size in args.sizes):
        parser.error("--sizes needs positive WIDTHxHEIGHT pairs")
    engine = spinlock_native.engine()
    routes = [make_route(kind, 7) for kind in args.courses.split(",")]
    clock = time.perf_counter
    start = clock()
    for route in routes:
        engine.route(route)
    print(f"loading {len(routes)} courses into the engine took {(clock() - start) * 1e3:.0f} ms (once per ride)")
    print(f"Spinlock frame times on this machine (ms), Python {sys.version.split()[0]} vs engine {engine.version}")
    print(f"{'what':<22}{'frames':>7}  {'Python mean':>11} {'p95':>8} {'worst':>8}   {'Rust mean':>9} {'p95':>7} {'worst':>7}"
          f"   {'speed-up':>8}")
    for width, height in args.sizes:
        timings = {key: [] for key in ("py_world", "rs_world", "py_frame", "rs_frame")}
        for route in routes:
            d = 0.0
            while d < route.length:
                ride = ride_at(route, d)
                canvas = screen.Canvas(width, height + 1)
                start = clock()
                screen._render_world_hd(canvas, 1, height, route, ride, False)
                timings["py_world"].append(clock() - start)
                start = clock()
                engine.render_world(route, ride, None, False, width, height)
                timings["rs_world"].append(clock() - start)
                start = clock()
                screen.render(route, ride, None, "LIVE / SIM", False, width, height, "rgb")
                timings["py_frame"].append(clock() - start)
                start = clock()
                spinlock_native.render(route, ride, None, "LIVE / SIM", False, width, height, "rgb")
                timings["rs_frame"].append(clock() - start)
                gc.collect(0)
                d += args.every
        for label, py, rs in ((f"world {width}x{height}", "py_world", "rs_world"),
                              (f"screen {width}x{height}", "py_frame", "rs_frame")):
            pm, pp, pw = (v * 1e3 for v in stats(timings[py]))
            rm, rp, rw = (v * 1e3 for v in stats(timings[rs]))
            print(f"{label:<22}{len(timings[py]):>7}  {pm:>11.2f} {pp:>8.2f} {pw:>8.2f}   {rm:>9.3f} {rp:>7.3f} {rw:>7.3f}"
                  f"   {pm / rm:>7.0f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
