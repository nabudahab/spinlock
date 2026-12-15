"""Automated verification suite for cycling physics, multi-lap invariants, stalls, ramps and FTMS limits."""
import asyncio
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spinlock import bluetooth, journal
from spinlock.__main__ import preflight, ride_loop
from spinlock.ride import DemoSensors, GpxLog, Ride
from spinlock.terrain import COURSES, Route, advance, make_route
from spinlock.workouts import Step, Workout


def _steepest_segment(route: Route):
    pts = route._points
    best_grade, best_d = -math.inf, 0.0
    for i in range(len(pts) - 1):
        d0, _, _, e0 = pts[i]
        d1, _, _, e1 = pts[i + 1]
        if d1 > d0:
            grade = (e1 - e0) / (d1 - d0)
            if grade > best_grade:
                best_grade, best_d = grade, d0
    return best_d, best_grade


class PhysicsVerificationTests(unittest.TestCase):
    def test_every_course_steepest_pitch_never_stalls_in_erg_mode(self):
        """Every bundled course + rolling seed stays moving over its steepest pitch across ERG powers & masses."""
        for slug in COURSES:
            route = make_route(slug, 7)
            pitch_d, max_grade = _steepest_segment(route)
            start_d = max(0.0, pitch_d - 40.0)
            for watts in (50, 100, 150, 250):
                for mass in (55.0, 85.0, 120.0):
                    with self.subTest(course=slug, max_grade=round(max_grade * 100, 1), watts=watts, mass=mass):
                        # 1. Riding into the pitch at speed.
                        ride = Ride(distance=start_d, speed=4.0)
                        min_speed = math.inf
                        for _ in range(160):  # 40 s
                            ride.tick(route, mass, 0.25, (watts, 85, 140))
                            min_speed = min(min_speed, ride.speed)
                        self.assertGreater(min_speed, 0.05)
                        self.assertGreater(ride.distance, start_d + 5.0)
                        self.assertTrue(math.isfinite(ride.speed) and math.isfinite(ride.gain))

                        # 2. Restarting from a dead stop right on the steepest segment.
                        stopped = Ride(distance=pitch_d, speed=0.0)
                        for _ in range(40):  # 10 s
                            stopped.tick(route, mass, 0.25, (watts, 75, 135))
                        self.assertGreater(stopped.speed, 0.05)
                        self.assertGreater(stopped.distance, pitch_d + 1.0)

    def test_physics_monotonicity_and_subdivision_invariants(self):
        """Verify monotonicity in power, grade, mass and CdA, plus dt-subdivision agreement."""
        for grade in (-0.12, -0.05, 0.0, 0.08, 0.15, 0.25):
            speeds = [advance(3.0, w, grade, 85.0, 30.0)[0] for w in (10, 50, 120, 200, 400)]
            self.assertEqual(speeds, sorted(speeds))
            self.assertEqual(len(set(speeds)), len(speeds), f"Speed failed to strictly increase with power at {grade}")

        up_speeds = [advance(5.0, 180.0, g, 85.0, 30.0)[0] for g in (-0.10, -0.02, 0.0, 0.05, 0.12, 0.20)]
        self.assertEqual(up_speeds, sorted(up_speeds, reverse=True))

        # Heavier rider is slower uphill and faster downhill (same CdA).
        light_up, _ = advance(3.0, 200.0, 0.12, 65.0, 60.0, cda=0.32)
        heavy_up, _ = advance(3.0, 200.0, 0.12, 105.0, 60.0, cda=0.32)
        self.assertGreater(light_up, heavy_up)
        light_down, _ = advance(10.0, 0.0, -0.08, 65.0, 60.0, cda=0.32)
        heavy_down, _ = advance(10.0, 0.0, -0.08, 105.0, 60.0, cda=0.32)
        self.assertGreater(heavy_down, light_down)

        # Subdivision consistency: one 1.0 s call vs ten 0.1 s calls must match closely.
        v_one, d_one = advance(4.0, 140.0, 0.14, 85.0, 1.0)
        v_ten, d_ten = 4.0, 0.0
        for _ in range(10):
            v_ten, step_d = advance(v_ten, 140.0, 0.14, 85.0, 0.1)
            d_ten += step_d
        self.assertAlmostEqual(v_one, v_ten, places=12)
        self.assertAlmostEqual(d_one, d_ten, places=12)

    def test_multilap_gain_never_negative_and_journal_never_truncates(self):
        """Lap crossings up to 30 laps must never produce negative gain or drop samples in .spin journals."""
        for slug in COURSES:
            route = make_route(slug, 7)
            length = route.length
            for lap in range(1, 31):
                base = lap * length
                for s, e in ((base - 0.1, base), (base - 0.1, base + 0.1), (base, base + 0.1)):
                    gain = route.gain_between(s, e)
                    self.assertGreaterEqual(gain, 0.0, f"Negative gain on {slug} lap {lap}: {gain}")

        # Explicitly exercise a .spin journal across problematic lap crossings with .5 cm gain values.
        with TemporaryDirectory() as tmp:
            spin = Path(tmp) / "ride.spin"
            start = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
            settings = {
                "start": start.isoformat(), "name": "Nicotine", "route": "nicotine", "seed": 1,
                "workout": None, "source": None, "ftp": 200, "mass": 85.0, "cda": 0.32,
                "demo": True, "trainer": None, "hr": None, "gpx": "ride.gpx", "from_settings": [],
            }
            route = make_route("nicotine", 1)
            ride = Ride(elapsed=1000.0, distance=6 * route.length - 0.2, gain=12.345, speed=5.0,
                        watts=150, cadence=85, hr=140)
            with journal.JournalWriter(spin, settings) as writer:
                for i in range(10):
                    ride.tick(route, 85.0, 0.25, (150, 85, 140))
                    writer.append(start + timedelta(seconds=i + 1), ride, False)
            saved = journal.read(spin)
            self.assertEqual(len(saved.samples), 10)

    def test_long_tick_resamples_grade_and_ride_loop_caps_clock_jumps(self):
        """A long tick must not stay frozen on a short steep descent, and a sleep jump must not teleport."""
        # 20 m of -10% descent followed by 1 km of flat road.
        pts = [(0.0, 40.0, -87.0, 100.0), (20.0, 40.0002, -87.0, 98.0), (1020.0, 40.01, -87.0, 98.0)]
        route = Route("Drop then flat", pts)
        ride = Ride(distance=5.0, speed=5.0)
        ride.tick(route, 85.0, 10.0, (0, 0, 120))
        frozen_speed, _ = advance(5.0, 0.0, -0.10, 85.0, 10.0)
        # Re-sampling the flat road after clearing the 20 m drop stays far below the frozen -10% speed (~12+ m/s).
        self.assertLess(ride.speed, 7.0)
        self.assertLess(ride.speed, frozen_speed - 4.0)
        self.assertLess(ride.distance, 80.0)

        # Simulate a 300-second clock stall (laptop sleep) inside ride_loop on a steep downhill.
        async def run_sleep_jump():
            clock_values = iter([0.0, 0.0, 0.0, 300.0, 300.1])
            fake_loop = SimpleNamespace(time=lambda: next(clock_values))
            keys = iter(["", "f"])
            screen = SimpleNamespace(key=lambda: next(keys, "f"), draw=lambda *a, **k: None)
            args = SimpleNamespace(duration=None, fast=False, mass=85.0, cda=0.32)
            steep_down = Route("Down", [(0.0, 40.0, -87.0, 200.0), (10_000.0, 40.1, -87.0, -600.0)])
            live_ride = Ride(distance=10.0, speed=8.0)
            with TemporaryDirectory() as tmp:
                gpx = Path(tmp) / "sleep.gpx"
                with GpxLog(gpx, "Down", True, datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)) as log:
                    with patch("spinlock.__main__.asyncio.get_running_loop", return_value=fake_loop), \
                         patch("spinlock.__main__.asyncio.sleep", return_value=None):
                        await ride_loop(args, steep_down, None, None, log, live_ride, screen)
            return live_ride

        result = asyncio.run(run_sleep_jump())
        self.assertLessEqual(result.elapsed, 1.0)
        self.assertLess(result.distance, 30.0)

    def test_workout_ramp_boundaries_always_respect_preflight_range(self):
        """Any workout approved by preflight() must never emit out-of-range watts at a ramp boundary."""
        trainer = bluetooth.Trainer("bike")
        trainer._power_range = (50, 1500, 1)
        workout = Workout("Tricky ramps", (
            Step("Long steady", 1000.0, 100.0, 100.0),
            Step("Short up ramp", 0.1, 49.5, 200.0),
            Step("Short down ramp", 0.1, 200.0, 49.5),
            Step("High ramp", 0.3, 100.0, 1500.4),
        ))
        preflight(workout, trainer)
        probes = [0.0]
        for end in workout._ends:
            probes.extend((end - 1e-12, end, end + 1e-12))
        for t in probes:
            view = workout.at(t)
            if view.watts is not None:
                # Must never raise TrainerError mid-ride.
                self.assertGreaterEqual(trainer.supported_power(view.watts), 50)
                self.assertLessEqual(trainer.supported_power(view.watts), 1500)

    def test_demo_sensors_never_emit_negative_watts(self):
        sensors = DemoSensors()
        sensors.power = 0.0
        for step in range(200):
            watts, cadence, hr = sensors.read(step * 0.2, 0.2, 0, 0.0)
            self.assertGreaterEqual(watts, 0)
            self.assertGreater(cadence, 0)
            self.assertGreater(hr, 0)

    def test_ftms_set_grade_clamps_to_supported_inclination_range(self):
        """When a trainer advertises 0x2AD5 Supported Inclination Range, set_grade clamps steep grades to it."""
        writes = []

        async def fake_set_target(self_trainer, data, mode):
            writes.append((data, mode))

        trainer = bluetooth.Trainer("bike")
        trainer.can_simulate = True
        trainer._grade_range = (-0.10, 0.10)  # e.g. trainer capped at +/-10%

        with patch.object(bluetooth.Trainer, "_set_target", fake_set_target):
            asyncio.run(trainer.set_grade(0.154))   # Bean Blossom 15.4% -> clamped to +10.0%
            asyncio.run(trainer.set_grade(-0.138))  # Kerber -13.8% -> clamped to -10.0%
            asyncio.run(trainer.set_grade(0.065))   # Within range -> untouched (+6.5%)

        self.assertEqual(writes, [
            (struct.pack("<BhhBB", 0x11, 0, 1000, 40, 51), "sim"),
            (struct.pack("<BhhBB", 0x11, 0, -1000, 40, 51), "sim"),
            (struct.pack("<BhhBB", 0x11, 0, 650, 40, 51), "sim"),
        ])


if __name__ == "__main__":
    unittest.main()
