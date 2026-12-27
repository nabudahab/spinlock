import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from spinlock.__main__ import RideControl, main, preflight, ride_loop
from spinlock.bluetooth import TrainerError
from spinlock.ride import GpxLog, Ride
from spinlock.screen import Terminal, _RoadView, render
from spinlock.terrain import Route, make_route
from spinlock.workouts import Step, Workout, load_workout

# Keep the suite away from the real settings file.
os.environ.setdefault("SPINLOCK_CONFIG_DIR", os.path.join(tempfile.gettempdir(), f"spinlock-tests-{os.getpid()}"))

NS = {"g": "http://www.topografix.com/GPX/1/1",
      "hr": "http://www.garmin.com/xmlschemas/TrackPointExtension/v1"}


class TerminalRideTests(unittest.TestCase):
    def test_demo_records_timed_activity_with_elevation_and_sensors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ride.gpx"
            args = ["--demo", "--route", "kerber", "--workout", "intervals", "--ftp", "210",
                    "--fast", "--output", str(path)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
            root = ET.parse(path)
            samples = root.findall(".//g:trkpt", NS)
            self.assertEqual(len(samples), 1801)
            stamps = [datetime.fromisoformat(p.findtext("g:time", namespaces=NS).replace("Z", "+00:00"))
                      for p in samples]
            self.assertEqual((stamps[-1]-stamps[0]).total_seconds(), 1800)
            self.assertTrue(all(a < b for a, b in zip(stamps, stamps[1:])))
            elevations = [float(p.findtext("g:ele", namespaces=NS)) for p in samples]
            self.assertGreater(max(elevations)-min(elevations), 40)
            powers = {int(p.text) for p in root.findall(".//g:power", NS)}
            self.assertGreater(max(powers)-min(powers), 90)
            self.assertEqual(len(root.findall(".//hr:hr", NS)), 1801)
            self.assertEqual(len(root.findall(".//hr:cad", NS)), 1801)
            original = path.read_bytes()
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(args), 1)
            self.assertEqual(path.read_bytes(), original)

    def test_road_projection_shows_slopes_and_hides_the_far_side_of_a_crest(self):
        def profile(crest, finish):
            route = Route("Hill", [(0, 40, -87, 0), (60, 40.00054, -87, crest),
                                   (600, 40.0054, -87, finish)])
            return _RoadView(route, 0, 32)

        flat = profile(0, 0)
        uphill = profile(4.8, 48)
        downhill = profile(-4.8, -48)
        self.assertLessEqual(uphill.top, flat.top - 5)
        self.assertGreaterEqual(downhill.top, flat.top + 5)
        crest = profile(4.8, -40)
        self.assertLess(crest.depths[-1], 65)
        self.assertGreater(crest.project(150)[1], crest.clip_bottom(150))
        rows = list(crest.rows())
        self.assertEqual([y for y, _, _ in rows], list(range(crest.top, 32)))
        self.assertEqual(rows[-1], (31, 1.0, 0.0))

    def test_layouts_and_missing_telemetry(self):
        route = make_route("kerber", 1)
        workout = load_workout("intervals", 200)
        for width, height in [(28, 8), (60, 17), (80, 24), (160, 48)]:
            with self.subTest(width=width):
                image = render(route, Ride(), workout, "DEMO / ERG", False, width, height, target=110)
                lines = image.splitlines()
                self.assertTrue(image.isascii())
                self.assertLess(len(lines), height)
                self.assertLess(max(map(len, lines)), width)
                self.assertIn("--", image)
                self.assertIn("pause", image)
                self.assertIn("finish", image)
        self.assertIn("PROFILE", image)
        self.assertIn("110 W", image)
        self.assertIn("POWER", image)
        self.assertIn("GRADE", image)
        self.assertIn("./#::\\.", image)
        self.assertIn(" __ ", image)
        for depth, prefix in (("rgb", "\x1b[38;2;"), ("256", "\x1b[38;5;")):
            shaded = render(route, Ride(elapsed=311, distance=1380, speed=3.1, watts=250, cadence=90, hr=150),
                            workout, "LIVE / ERG", True, 120, 40, depth, target=110, ftp=200)
            self.assertIn(prefix, shaded)
            self.assertIn("PAUSED", shaded)
            self.assertIn("▀", shaded)
            self.assertIn("╭", shaded)
        # Approaching an interval boundary projects a Zwift-style overhead arch (both ASCII and HD).
        arch_frame = render(route, Ride(elapsed=290, distance=1120, speed=7.5, watts=125, cadence=88, hr=132),
                            workout, "DEMO / ERG", False, 110, 34, target=121, ftp=220)
        self.assertIn("WORK", arch_frame)
        self.assertIn("ON TARGET", arch_frame)
        hd_arch = render(route, Ride(elapsed=290, distance=1120, speed=7.5, watts=125, cadence=88, hr=132),
                         workout, "DEMO / ERG", False, 120, 36, "rgb", target=121, ftp=200)
        self.assertIn("WORK 190W", hd_arch)
        self.assertIn("ON TARGET", hd_arch)
        free = render(make_route("rolling", 7), Ride(distance=900, watts=220, speed=11.0), None, "LIVE / SIM", False, 100, 30)
        self.assertIn("FREE RIDE", free)
        self.assertLess(len(free.splitlines()), 30)

        # ASCII bridge railing and steep climbs must never overwrite the title header on row 0.
        city = make_route("urban-sprawl", 0)
        bridge_ascii = render(city, Ride(distance=5100, speed=8.0, watts=200), None, "DEMO / SIM", False, 90, 26)
        self.assertTrue(bridge_ascii.splitlines()[0].startswith(" SPINLOCK"))
        steep = Route("Wall", [(0, 40, -87, 0), (200, 40.002, -87, 60)])
        steep_ascii = render(steep, Ride(distance=0, speed=3.0, watts=250), None, "DEMO / SIM", False, 80, 20)
        self.assertTrue(steep_ascii.splitlines()[0].startswith(" SPINLOCK"))

        # Z4 yellow zone badge uses dark PANEL ink for legibility, not white-on-yellow.
        z4_frame = render(route, Ride(elapsed=10, distance=100, speed=8.0, watts=200, cadence=90, hr=150),
                          None, "DEMO / SIM", False, 120, 36, "rgb", ftp=200)
        self.assertIn("\x1b[38;2;13;17;26;48;2;248;206;56m[Z4]", z4_frame)

        # Ramp workout starting at 0 W still infers FTP from end_watts rather than falling back to 200 W.
        ramp = Workout("Ramp", (Step("Ramp", 60, 0, 400),))
        ramp_frame = render(route, Ride(elapsed=30, distance=100, speed=8.0, watts=200), ramp, "DEMO / ERG",
                            False, 120, 36, "rgb", target=200)
        self.assertIn("Z1 REC", ramp_frame)  # 200 / 400 = 0.50 -> Z1 (not Z4 at fallback 200)

    def test_workout_banners_keep_imported_labels_on_one_line(self):
        workout = Workout("Plan", (Step("Start", 10, 100, 100), Step("GO\nGO\x1b[31m", 10, 210, 210)))
        route = make_route("kerber", 0)
        for color in (False, "rgb"):
            frame = render(route, Ride(elapsed=9, distance=1000, speed=5.5), workout,
                           "DEMO", False, 120, 40, color)
            self.assertEqual(len(frame.splitlines()), 39)
            self.assertNotIn("\x1b[31M", frame)

    def test_windows_navigation_keys_do_not_pause_or_save(self):
        import sys
        keys = iter(["\xe0", "P", "\x00", "Q", "f"])
        console = SimpleNamespace(kbhit=lambda: True, getwch=lambda: next(keys))
        terminal = Terminal(enabled=False)
        terminal.active = True
        with patch.dict(sys.modules, msvcrt=console), patch.object(os, "name", "nt"):
            self.assertEqual([terminal.key() for _ in range(3)], ["", "", "f"])

    @unittest.skipIf(os.name == "nt", "POSIX input")
    def test_ride_key_queued_after_navigation_is_preserved(self):
        terminal = Terminal(enabled=False)
        terminal.active = True
        read, write = os.pipe()
        with os.fdopen(read, "rb") as source, os.fdopen(write, "wb") as sink, patch("sys.stdin", source):
            sink.write(b"\x1b[A\x1bOQq")
            sink.flush()
            self.assertEqual([terminal.key() for _ in range(3)], ["", "", "q"])

    def test_cli_rejects_invalid_ftp_without_workout(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--demo", "--ftp", "0", "--duration", "1", "--fast"]), 1)
            self.assertEqual(main(["--demo", "--ftp", "-100", "--duration", "1", "--fast"]), 1)

    def test_imported_zwo_runs_to_last_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            workout = Path(tmp) / "ride.zwo"
            workout.write_text('<workout_file><name>JOIN &amp; friends</name><workout>'
                               '<IntervalsT Repeat="2" OnDuration="5" OffDuration="3" '
                               'OnPower="1.05" OffPower="0.6"/></workout></workout_file>')
            gpx = Path(tmp) / "export.gpx"
            with redirect_stdout(io.StringIO()):
                status = main(["--demo", "--workout", str(workout), "--fast", "--output", str(gpx)])
            self.assertEqual(status, 0)
            self.assertEqual(len(ET.parse(gpx).findall(".//g:trkpt", NS)), 17)
            self.assertIn("JOIN & friends", ET.parse(gpx).findtext(".//g:name", namespaces=NS))


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def device(self):
        return SimpleNamespace(connected=True, control_lost=False, can_erg=True, can_simulate=True,
                               telemetry=lambda: (190, 82, None), supported_power=lambda w: round(w/5)*5,
                               set_power=AsyncMock(), set_grade=AsyncMock(), free_ride=AsyncMock(), pause=AsyncMock())

    async def test_control_modes_and_interval_boundaries(self):
        trainer = self.device()
        ctl = RideControl(trainer)
        w = Workout("Mixed", (Step("Effort", 2, 201, 201), Step("Free", 2, None, None)))
        self.assertEqual(await ctl.apply(w.at(0), 0.03, 0), ("ERG", 200))
        await ctl.apply(w.at(1), -0.01, 1)
        trainer.set_power.assert_awaited_once_with(200)
        trainer.set_grade.assert_not_awaited()
        self.assertEqual(await ctl.apply(w.at(2), -0.01, 2), ("SLOPE", -0.01))
        trainer.set_grade.assert_awaited_once_with(-0.01)
        flat = Workout("Flat", (Step("No incline", 4, None, None, flat_road=True),))
        self.assertEqual(await ctl.apply(flat.at(2), 0.08, 2.5), ("SLOPE", 0.0))
        self.assertEqual(trainer.set_grade.await_args.args, (0.0,))
        trainer.can_simulate = False
        self.assertEqual(await ctl.apply(w.at(3), 0.03, 3), ("METERS ONLY", None))
        trainer.free_ride.assert_awaited_once()

    async def test_unsupported_erg_fails_before_sending_load(self):
        trainer = self.device()
        trainer.can_erg = False
        trainer.control_issue = "ERG unavailable"
        with self.assertRaisesRegex(TrainerError, "ERG unavailable"):
            preflight(load_workout("intervals", 200), trainer)
        trainer.set_power.assert_not_awaited()

    async def test_pause_resume_records_segments_and_missing_hr(self):
        trainer = self.device()
        keys = iter(["", " ", " ", "", "q"])
        screen = SimpleNamespace(draw=lambda *a, **kw: None, key=lambda: next(keys))
        # Wall time/recording are exercised separately by the PTY smoke check.
        args = SimpleNamespace(fast=True, duration=6, mass=80, cda=0.32)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ride.gpx"
            with GpxLog(path, "Test", False, datetime.now(timezone.utc)) as log:
                await ride_loop(args, make_route("kerber", 0), None, trainer, log, Ride(), screen)
                ET.parse(path)  # GPX is readable before the writer closes.
            trainer.pause.assert_awaited_once()
            self.assertEqual(trainer.set_grade.await_count, 2)
            tree = ET.parse(path)
            self.assertEqual(len(tree.findall(".//g:trkseg", NS)), 2)
            self.assertEqual(tree.findall(".//hr:hr", NS), [])
