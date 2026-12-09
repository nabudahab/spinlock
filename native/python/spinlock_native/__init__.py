"""Draw Spinlock frames with the Rust engine (``native/engine``) through ctypes.

    import spinlock_native
    spinlock_native.install()          # spinlock.screen.render now uses the Rust engine

``render()`` takes exactly the arguments of ``spinlock.screen.render`` and returns the same text.
Anything the engine cannot take (an unknown course with scenery, a non-integer ERG target) falls
back to the Python renderer, so installing it never changes what a ride shows. So does a frame the
engine fails to draw; ``failures`` counts those, and ``last_failure`` keeps the latest error.
"""
import ctypes
import math
import os
import sys
from collections import OrderedDict
from pathlib import Path

__all__ = ["Engine", "Unsupported", "engine", "install", "uninstall", "render", "failures", "last_failure"]

_NATIVE = Path(__file__).resolve().parents[2]
_NAMES = {"win32": "spinlock_engine.dll", "darwin": "libspinlock_engine.dylib"}
_LIBRARY = _NAMES.get(sys.platform, "libspinlock_engine.so")


class Unsupported(Exception):
    """The engine cannot draw this frame identically; use the Python renderer."""


class SlRide(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("elapsed", "distance", "gain", "speed", "watts", "cadence", "hr")]


def _number(value):
    return math.nan if value is None else float(value)


def _color(color):
    if not color:
        return 0
    return 1 if color == "256" else 2


def _find_library(path=None):
    candidates = [path, os.environ.get("SPINLOCK_ENGINE"),
                  _NATIVE / "target" / "release" / _LIBRARY, Path(__file__).with_name(_LIBRARY)]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise OSError(f"{_LIBRARY} not found; build it with `cargo build --release` in {_NATIVE}")


class Engine:
    """One loaded engine library plus the course and workout handles it holds."""

    def __init__(self, path=None):
        lib = self.lib = ctypes.CDLL(_find_library(path))
        c_double_p = ctypes.POINTER(ctypes.c_double)
        lib.sl_version.restype = ctypes.c_char_p
        lib.sl_last_error.restype = ctypes.c_char_p
        lib.sl_route_open.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int64]
        lib.sl_route_open.restype = ctypes.c_void_p
        lib.sl_route_from_points.argtypes = [ctypes.c_char_p, c_double_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_char_p]
        lib.sl_route_from_points.restype = ctypes.c_void_p
        lib.sl_route_points.argtypes = [ctypes.c_void_p, c_double_p, ctypes.c_size_t]
        lib.sl_route_points.restype = ctypes.c_size_t
        lib.sl_route_length.argtypes = [ctypes.c_void_p]
        lib.sl_route_length.restype = ctypes.c_double
        lib.sl_route_free.argtypes = [ctypes.c_void_p]
        lib.sl_route_free.restype = None
        lib.sl_workout_new.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_char_p),
                                       c_double_p, c_double_p, c_double_p, ctypes.POINTER(ctypes.c_uint8)]
        lib.sl_workout_new.restype = ctypes.c_void_p
        lib.sl_workout_free.argtypes = [ctypes.c_void_p]
        lib.sl_workout_free.restype = None
        lib.sl_render.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(SlRide), ctypes.c_char_p,
                                  ctypes.c_int32, ctypes.c_int64, ctypes.c_int64, ctypes.c_int32,
                                  ctypes.c_int32, ctypes.c_int64, ctypes.c_int32, ctypes.c_double,
                                  ctypes.POINTER(ctypes.c_size_t)]
        lib.sl_render.restype = ctypes.c_void_p
        lib.sl_render_world.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(SlRide), ctypes.c_int32,
                                        ctypes.c_int64, ctypes.c_int64, ctypes.c_int32, ctypes.c_double,
                                        ctypes.c_void_p, ctypes.c_size_t]
        lib.sl_render_world.restype = ctypes.c_int64
        self.landscape_supported = hasattr(lib, "sl_render_world_layer")
        if self.landscape_supported:
            lib.sl_render_world_layer.argtypes = [*lib.sl_render_world.argtypes, ctypes.c_int32]
            lib.sl_render_world_layer.restype = ctypes.c_int64
        self.version = lib.sl_version().decode()
        # Engine copies of the most recent routes and workouts, by object identity. Route and
        # Workout use __slots__ and take no weak references, so each entry holds its object (and
        # the route's scenery) to keep its id from being reused while the handle lives.
        self._routes = OrderedDict()
        self._workouts = OrderedDict()

    def _error(self, what):
        return RuntimeError(f"{what}: {self.lib.sl_last_error().decode(errors='replace')}")

    def open_route(self, kind, seed=0, data=None):
        """A handle for the engine's own loading of a course (``terrain.make_route``)."""
        if data is None:
            from spinlock.scenery import DATA as data
        handle = self.lib.sl_route_open(str(data).encode(), kind.encode(), seed)
        if not handle:
            raise self._error(f"cannot open {kind}")
        return handle

    def route_points(self, handle):
        n = self.lib.sl_route_points(handle, None, 0)
        out = (ctypes.c_double * (4 * n))()
        self.lib.sl_route_points(handle, out, n)
        return [tuple(out[4 * i:4 * i + 4]) for i in range(n)]

    def route(self, route):
        """The engine's copy of a ``terrain.Route``: the very same points, and its course scenery."""
        key = id(route)
        held = self._routes.get(key)
        if held and held[0] is route and held[1] is route.scenery:
            self._routes.move_to_end(key)
            return held[2]
        slug = None
        if route.scenery is not None:
            from spinlock.terrain import COURSES
            slug = next((k for k, v in COURSES.items() if v == route.name and k != "rolling"), None)
            if slug is None:
                raise Unsupported("scenery for a course the engine cannot name")
        from spinlock.scenery import DATA
        points = route._points
        flat = (ctypes.c_double * (4 * len(points)))(*(float(v) for p in points for v in p[:4]))
        handle = self.lib.sl_route_from_points(str(route.name).encode(), flat, len(points), str(DATA).encode(),
                                               slug.encode() if slug else None)
        if not handle:
            raise self._error(f"cannot load {route.name}")
        self._keep(self._routes, key, (route, route.scenery, handle), self.lib.sl_route_free)
        return handle

    def workout(self, workout):
        if workout is None:
            return None
        key = id(workout)
        held = self._workouts.get(key)
        if held and held[0] is workout:
            self._workouts.move_to_end(key)
            return held[-1]
        steps = workout.steps
        n = len(steps)
        labels = (ctypes.c_char_p * n)(*(str(s.label).encode() for s in steps))
        durations = (ctypes.c_double * n)(*(float(s.duration) for s in steps))
        starts = (ctypes.c_double * n)(*(_number(s.start_watts) for s in steps))
        ends = (ctypes.c_double * n)(*(_number(s.end_watts) for s in steps))
        flat = (ctypes.c_uint8 * n)(*(1 if s.flat_road else 0 for s in steps))
        handle = self.lib.sl_workout_new(str(workout.name).encode(), n, labels, durations, starts, ends, flat)
        if not handle:
            raise self._error(f"cannot load workout {workout.name}")
        self._keep(self._workouts, key, (workout, handle), self.lib.sl_workout_free)
        return handle

    KEEP = 8  # routes and workouts each; a ride uses one of each

    def _keep(self, table, key, entry, free):
        stale = table.pop(key, None)
        if stale is not None:
            free(stale[-1])
        table[key] = entry
        while len(table) > self.KEEP:
            free(table.popitem(last=False)[1][-1])

    def close(self):
        """Free every cached route and workout handle."""
        for table, free in ((self._routes, self.lib.sl_route_free), (self._workouts, self.lib.sl_workout_free)):
            while table:
                free(table.popitem()[1][-1])

    @staticmethod
    def _ride(ride):
        return SlRide(float(ride.elapsed), float(ride.distance), float(ride.gain), float(ride.speed),
                      _number(ride.watts), _number(ride.cadence), _number(ride.hr))

    def render(self, route, ride, workout, mode, paused, width, height, color=False, target=None, ftp=None):
        """``spinlock.screen.render``, drawn by the engine."""
        if target is not None and (isinstance(target, bool) or not isinstance(target, int)):
            raise Unsupported("the ERG target is not a whole number of watts")
        size = ctypes.c_size_t()
        ride_c = self._ride(ride)
        frame = self.lib.sl_render(self.route(route), self.workout(workout), ctypes.byref(ride_c), str(mode).encode(),
                                   1 if paused else 0, int(width), int(height), _color(color),
                                   0 if target is None else 1, 0 if target is None else target,
                                   1 if ftp else 0, float(ftp) if ftp else 0.0, ctypes.byref(size))
        if not frame:
            raise self._error("render failed")
        return ctypes.string_at(frame, size.value).decode()

    def render_world(self, route, ride, workout, paused, width, height, ftp=None, *, landscape_only=False):
        """The 3D world's pixel rows (``width`` x ``2 * height`` RGB bytes), as ``_render_world_hd`` paints them."""
        need = width * height * 2 * 3
        out = (ctypes.c_uint8 * need)()
        ride_c = self._ride(ride)
        args = (self.route(route), self.workout(workout), ctypes.byref(ride_c), int(paused),
                width, height, int(bool(ftp)), float(ftp or 0), out, need)
        if landscape_only:
            if not self.landscape_supported:
                raise Unsupported("This renderer predates the GUI landscape layer")
            rows = self.lib.sl_render_world_layer(*args, 1)
        else:
            rows = self.lib.sl_render_world(*args)
        if rows < 0:
            raise self._error("render_world failed")
        return bytes(out)


_engine = None
_python_render = None
failures = 0
last_failure = None


def engine():
    """The shared engine, loaded on first use."""
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


def render(route, ride, workout, mode, paused, width, height, color=False, target=None, ftp=None):
    """A drop-in for ``spinlock.screen.render`` that draws with the engine when it can."""
    global failures, last_failure
    try:
        return engine().render(route, ride, workout, mode, paused, width, height, color, target=target, ftp=ftp)
    except Unsupported:
        pass
    except (RuntimeError, ctypes.ArgumentError) as exc:  # never let the engine end a ride
        failures += 1
        last_failure = exc
    fallback = _python_render
    if fallback is None:
        from spinlock.screen import render as fallback
    return fallback(route, ride, workout, mode, paused, width, height, color, target=target, ftp=ftp)


def install():
    """Route ``spinlock.screen.render`` (and so ``Terminal.draw``) through the engine."""
    global _python_render
    from spinlock import screen
    engine()
    if screen.render is not render:
        _python_render = screen.render
        screen.render = render


def uninstall():
    from spinlock import screen
    if _python_render is not None and screen.render is render:
        screen.render = _python_render
