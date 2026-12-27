import math
import unittest

from spinlock.ride import DemoSensors, Ride
from spinlock.terrain import COURSE_KM, Route, advance, make_route


class RouteTests(unittest.TestCase):
    def test_negative_epsilon_wrap_does_not_crash(self):
        for kind in ("kerber", "rolling"):
            route = make_route(kind, 7)
            with self.subTest(kind=kind):
                p = route.at(-1e-16)
                self.assertEqual(p, route.at(0))
                self.assertGreaterEqual(route.gain_between(-1e-16, 50), 0)

    def test_course_km_matches_bundled_lengths(self):
        for slug, km in COURSE_KM.items():
            with self.subTest(slug=slug):
                self.assertAlmostEqual(make_route(slug, 0).length / 1000, km, places=1)

    def test_kerber_uses_real_climbing_loop(self):
        route = make_route("kerber", 1)
        self.assertAlmostEqual(route.length, 6522.8, places=1)
        base = route.at(0)
        self.assertAlmostEqual(base.lat, 40.4172)
        self.assertAlmostEqual(base.lon, -87.04159)
        top = route.at(1632.6)
        self.assertAlmostEqual(top.elevation, 206.4)
        self.assertGreater(base.elevation + 50, top.elevation)
        self.assertGreater(top.elevation - base.elevation, 45)
        self.assertGreater(route.at(1500).grade, 0.05)
        self.assertGreater(route.gain_between(0, route.length), 55)
        self.assertLess(route.gain_between(0, route.length), 80)

    def test_routes_join_and_gain_across_laps(self):
        for kind in ("kerber", "rolling"):
            route = make_route(kind, 12)
            length = route.length
            with self.subTest(kind=kind):
                self.assertEqual(route.at(0), route.at(length))
                self.assertAlmostEqual(route.at(length - 0.001).elevation,
                                       route.at(0).elevation, places=3)
                whole_gain = route.gain_between(0, length)
                self.assertGreater(whole_gain, 0)
                self.assertAlmostEqual(route.gain_between(0, length * 3), whole_gain * 3)
                self.assertAlmostEqual(route.gain_between(length - 100, length + 200),
                                       route.gain_between(length - 100, length)
                                       + route.gain_between(0, 200))
                self.assertEqual(route.gain_between(100, 100), 0)

    def test_rolling_is_reproducible_and_varied(self):
        a, b, c = (make_route("rolling", seed) for seed in (1, 1, 2))
        self.assertEqual(a.at(500), b.at(500))
        self.assertNotEqual(a.at(500), c.at(500))
        grades = [a.at(d).grade for d in range(0, int(a.length), 40)]
        self.assertGreater(max(grades), 0.015)
        self.assertLess(min(grades), -0.015)
        self.assertLess(max(map(abs, grades)), 0.12)


    def test_rolling_geometry_contains_straights_and_turns(self):
        for seed in (1, 2, 42):
            route = make_route("rolling", seed)
            samples = [route.at(d) for d in range(0, int(route.length), 25)]
            bearings = [
                math.atan2((b.lon - a.lon) * math.cos(math.radians(a.lat)),
                           b.lat - a.lat)
                for a, b in zip(samples, samples[1:])
            ]
            turns = [abs(math.remainder(b - a, math.tau))
                     for a, b in zip(bearings, bearings[1:])]
            # A circle has constant turn rate; a road has both straights and bends.
            self.assertGreater(sum(t < 0.001 for t in turns), len(turns) / 3)
            self.assertGreater(max(turns), 0.1)

            # Independent haversine estimate confirms exported distance's scale.
            samples = [route.at(d) for d in range(0, int(route.length), 5)] + [route.at(0)]
            length = 0.0
            for a, b in zip(samples, samples[1:]):
                lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
                dlon = math.radians(b.lon - a.lon)
                h = math.sin((lat2 - lat1) / 2)**2
                h += math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
                length += 2 * 6_371_000 * math.asin(math.sqrt(h))
            self.assertAlmostEqual(length / route.length, 1.0, places=3)


class PhysicsTests(unittest.TestCase):
    def test_long_tick_resamples_grade(self):
        route = Route("Descent to flat", [(0, 0, 0, 10), (20, 0, 0, 8), (500, 0, 0, 8)])
        ride = Ride(distance=5, speed=5)
        ride.tick(route, 85, 10, (0, 0, 100))
        self.assertLess(ride.speed, 7)
        self.assertLess(ride.distance, 80)
        for dt in (-1, math.inf, math.nan):
            ride.tick(route, 85, dt, (0, 0, 100))
            self.assertEqual(ride.elapsed, 10)

    def test_demo_zero_power_target_never_gives_negative_watts(self):
        watts, _, _ = DemoSensors().read(4.5, 40, 0, 0)
        self.assertEqual(watts, 0)

    def test_launch_and_coasting_from_rest(self):
        self.assertEqual(advance(0, 0, 0, 85, 1), (0, 0))
        self.assertEqual(advance(0, 0, 0.08, 85, 1), (0, 0))
        speed, distance = advance(0, 200, 0, 85, 1)
        self.assertGreater(speed, 0.5)
        self.assertGreater(distance, 0.1)
        speed, distance = advance(0, 0, -0.05, 85, 1)
        self.assertGreater(speed, 0)
        self.assertGreater(distance, 0)

    def test_uphill_and_downhill(self):
        flat, _ = advance(6, 200, 0, 85, 10)
        up, _ = advance(6, 200, 0.05, 85, 10)
        down, _ = advance(6, 200, -0.05, 85, 10)
        self.assertLess(up, flat)
        self.assertLess(flat, down)

    def test_long_steps_stay_stable(self):
        speed, distance = advance(0, 220, 0, 85, 120)
        self.assertTrue(math.isfinite(distance))
        self.assertGreater(speed, 8)
        self.assertLess(speed, 12)
        speed, distance = advance(5, 0, 0.05, 85, 100)
        self.assertEqual(speed, 0)
        self.assertLess(distance, 30)

    def test_steep_climb_never_stalls_under_positive_power(self):
        # Moderate ERG power on a 15% pitch previously stalled because P / max(v, 1.5) < resistance.
        for initial_speed in (4.0, 0.0):
            for watts in (50, 100, 150, 180):
                with self.subTest(initial_speed=initial_speed, watts=watts):
                    speed, distance = advance(initial_speed, watts, 0.15, 85, 60)
                    angle = math.atan(0.15)
                    resistance = 85 * 9.80665 * (math.sin(angle) + 0.004 * math.cos(angle))
                    drag = 0.5 * 1.225 * 0.32
                    self.assertGreater(speed, 0.3)
                    self.assertGreater(distance, 20)
                    self.assertAlmostEqual(drag * speed**3 + resistance * speed, watts * 0.97, places=2)

    def test_sugar_crash_bean_blossom_climb_in_erg_mode(self):
        route = make_route("sugar-crash", 1)
        ride = Ride(distance=20_400.0, speed=4.0)
        min_speed = math.inf
        for _ in range(2400):
            ride.tick(route, 85.0, 0.25, (120, 85, 140))
            min_speed = min(min_speed, ride.speed)
        self.assertGreater(min_speed, 0.8)
        self.assertGreater(ride.distance, 21_500.0)


if __name__ == "__main__":
    unittest.main()
