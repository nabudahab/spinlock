"""Drive the SDL garage and ride with real keyboard and mouse events."""
import asyncio
from contextlib import redirect_stdout
from importlib.util import find_spec
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from spinlock.__main__ import options

# Keep the suite away from the real settings file.
os.environ.setdefault("SPINLOCK_CONFIG_DIR", os.path.join(tempfile.gettempdir(), f"spinlock-tests-{os.getpid()}"))


@unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
class GuiTests(unittest.TestCase):
    def test_select_course_pause_resume_and_save(self):
        from spinlock.gui import Window, launch, pg

        states = []
        previews = []
        notices = []
        setup, draw, notice = Window.setup, Window.draw, Window.notice

        def key(code):
            pg.event.post(pg.event.Event(pg.KEYDOWN, key=code, mod=0))

        def show_setup(window, route, *args):
            setup(window, route, *args)
            previews.append(route.name)
            key(pg.K_RIGHT if len(previews) == 1 else pg.K_RETURN)

        def ride_frame(window, route, ride, workout, mode, paused, **kwargs):
            draw(window, route, ride, workout, mode, paused, **kwargs)
            states.append(paused)
            if len(states) <= 2:
                key(pg.K_SPACE)
            else:
                area = window.area
                x, y = window.buttons["finish"].center
                pos = (area.x + x * area.w // 960, area.y + y * area.h // 600)
                pg.event.post(pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=pos))

        def message(window, title, *args, **kwargs):
            notice(window, title, *args, **kwargs)
            notices.append(title)
            if title == "Ride saved":
                key(pg.K_RETURN)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            output = Path(tmp) / "gui.gpx"
            args = options().parse_args(["--gui", "--seed", "425", "--output", str(output)])
            with patch.object(Window, "setup", show_setup), patch.object(Window, "draw", ride_frame), \
                 patch.object(Window, "notice", message), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(asyncio.wait_for(launch(args), 20)), 0)
            self.assertEqual(args.route, "rolling")
            self.assertEqual(len(previews), 2)
            self.assertEqual(states, [False, True, False])
            self.assertIn("Ride saved", notices)
            self.assertFalse(output.with_suffix(".spin").exists())
            self.assertEqual(len(ET.parse(output).findall(".//{*}trkseg")), 2)

    def test_settings_from_garage_and_during_a_ride(self):
        from spinlock import config
        from spinlock.gui import Window, launch, pg

        pages, frames = [], []
        setup, settings_page, draw = Window.setup, Window.settings_page, Window.draw

        def key(code, **extra):
            pg.event.post(pg.event.Event(pg.KEYDOWN, key=code, mod=0, **extra))

        def show_setup(window, *args):
            setup(window, *args)
            window.focus = "settings" if not pages else "start"
            key(pg.K_RETURN)

        def show_settings(window, settings, riding, problem=""):
            settings_page(window, settings, riding, problem)
            pages.append((riding, settings.rider_kg))
            if len(pages) == 1:
                window.focus = "rider_kg"  # open the weight prompt, replace 75 with 90 and save
                key(pg.K_RETURN)
                pg.event.post(pg.event.Event(pg.TEXTINPUT, text="90"))
                key(pg.K_RETURN)
            else:
                window.focus = "done"
                key(pg.K_RETURN)

        def ride_frame(window, route, ride, workout, mode, paused, **kwargs):
            draw(window, route, ride, workout, mode, paused, **kwargs)
            frames.append(paused)
            if len(frames) == 1:
                key(pg.K_s)
            elif paused:
                window.focus = "finish"
                key(pg.K_RETURN)

        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, SDL_VIDEODRIVER="dummy", SPINLOCK_CONFIG_DIR=tmp):
            args = options().parse_args(["--gui", "--seed", "3", "--duration", "30",
                                         "--output", str(Path(tmp) / "ride.gpx")])
            with patch.object(Window, "setup", show_setup), patch.object(Window, "settings_page", show_settings), \
                 patch.object(Window, "draw", ride_frame), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(asyncio.wait_for(launch(args), 20)), 0)
            self.assertEqual(config.load().rider_kg, 90)
        self.assertEqual(pages, [(False, 75), (False, 90), (True, 90)])
        self.assertEqual(frames[:2], [False, True])  # opening settings paused the ride
        self.assertEqual(args.mass, 98)
        self.assertAlmostEqual(args.cda, config.estimate_cda(90))

    def test_mid_ride_edit_keeps_other_overrides_and_survives_a_resume(self):
        import time
        from spinlock import config, journal
        from spinlock.gui import Window, launch, pg

        frames, visits = [], []
        setup, settings_page, draw = Window.setup, Window.settings_page, Window.draw

        def key(code):
            pg.event.post(pg.event.Event(pg.KEYDOWN, key=code, mod=0))

        def show_setup(window, route, *args):
            setup(window, route, *args)
            key(pg.K_RIGHT if "Rolling" not in route.name else pg.K_RETURN)  # a rolling course, no --seed

        def edit(field, text=None):
            window = edit.window
            window.focus = field
            key(pg.K_RETURN)
            if text:
                pg.event.post(pg.event.Event(pg.TEXTINPUT, text=text))
            key(pg.K_RETURN)  # an empty CdA means auto

        def show_settings(window, settings, riding, problem=""):
            settings_page(window, settings, riding, problem)
            visits.append(settings.bike_kg)
            edit.window = window
            if len(visits) == 1:
                time.sleep(.6)  # time in the menu must not count as riding time
                edit("bike_kg", "12")
            elif len(visits) == 2:
                # Each edit reaches the journal at once, before the screen closes.
                self.assertEqual(journal.read(output.with_suffix(".spin")).settings["mass"], 87)
                self.assertEqual(args.cda, .5)  # --cda survived the weight edit
                edit("cda")  # choose auto: the ride's CdA now follows the rider weight
            elif len(visits) == 3:
                edit("rider_kg", "100")
            else:
                window.focus = "done"
                key(pg.K_RETURN)

        def ride_frame(window, route, ride, workout, mode, paused, **kwargs):
            draw(window, route, ride, workout, mode, paused, **kwargs)
            frames.append(paused)
            if len(frames) == 3:
                key(pg.K_s)
            elif paused:
                key(pg.K_q)  # save for later

        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, SDL_VIDEODRIVER="dummy", SPINLOCK_CONFIG_DIR=tmp):
            output = Path(tmp) / "ride.gpx"
            args = options().parse_args(["--gui", "--cda", "0.5", "--duration", "60", "--output", str(output)])
            with patch.object(Window, "setup", show_setup), patch.object(Window, "settings_page", show_settings), \
                 patch.object(Window, "draw", ride_frame), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(asyncio.wait_for(launch(args), 20)), 0)
            self.assertEqual(args.mass, 112)  # rider 100 + bike 12
            self.assertAlmostEqual(args.cda, config.estimate_cda(100))
            saved = journal.read(output.with_suffix(".spin"))
            self.assertEqual((saved.settings["mass"], saved.settings["cda"]), (112, args.cda))
            # The course recorded is the course previewed and ridden.
            self.assertIn(f"(seed {saved.settings['seed']})", ET.parse(output).find(".//{*}trk/{*}name").text)
            last = saved.samples[-1]
            self.assertLess(last.wall - last.elapsed, .5)  # the segment ends when the ride paused
            self.assertEqual(config.load().bike_kg, 12)

    def test_a_prompt_leaves_a_later_close_for_the_window(self):
        from spinlock.gui import Window, pg

        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            pg.event.post(pg.event.Event(pg.TEXTINPUT, text="7"))
            pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))
            pg.event.post(pg.event.Event(pg.QUIT))
            self.assertEqual(asyncio.run(window.prompt("Value", "detail")), "7")
            self.assertTrue(pg.event.peek(pg.QUIT))

    def test_closing_settings_also_stops_the_paused_ride(self):
        from spinlock.gui import Window, pg

        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            pg.event.post(pg.event.Event(pg.QUIT))
            asyncio.run(asyncio.wait_for(window.settings(riding=True), 1))
            self.assertTrue(window.closed)
            self.assertEqual(window.key(), "q")

    def test_without_native_library(self):
        from spinlock.gui import launch

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            output = Path(tmp) / "python.gpx"
            args = options().parse_args(["--gui", "--demo", "--duration", "0.15",
                                         "--workout", "intervals", "--output", str(output)])
            with patch("spinlock.gui.native_engine", return_value=None), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(launch(args)), 0)
            self.assertTrue(ET.parse(output).findall(".//{*}trkpt"))

    def test_live_setup_requires_ftp_and_can_pair_a_strap(self):
        from spinlock.bluetooth import Device
        from spinlock.gui import Window, pg
        from unittest.mock import AsyncMock

        args = options().parse_args(["--gui", "--workout", "intervals"])
        devices = [Device("Bike", "bike", ("trainer",)), Device("Chest strap", "hr", ("heart-rate",)),
                   Device("Headset", "headset", ())]
        with tempfile.TemporaryDirectory() as home, \
             patch.dict(os.environ, SDL_VIDEODRIVER="dummy", SPINLOCK_CONFIG_DIR=home):
            window = Window(args)
            self.addCleanup(window.close)
            stages = iter(["source", "start"])
            original_setup, original_notice = window.setup, window.notice

            def setup(*values):
                original_setup(*values)
                window.focus = next(stages)
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))

            async def choose(title, choices):
                self.assertNotIn("headset", dict(choices).values())
                return choices[1][1]

            prompted = False
            def notice(title, *values, **kwargs):
                nonlocal prompted
                original_notice(title, *values, **kwargs)
                if title == "Functional threshold power" and not prompted:
                    prompted = True
                    pg.event.post(pg.event.Event(pg.TEXTINPUT, text="235"))
                    pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))

            with patch.object(window, "setup", setup), patch.object(window, "choose", choose), \
                 patch.object(window, "notice", notice), patch("spinlock.gui.scan_devices", AsyncMock(return_value=devices)):
                self.assertIsNotNone(asyncio.run(asyncio.wait_for(window.garage(), 15)))
            self.assertTrue(prompted)
            self.assertEqual((args.demo, args.trainer, args.hr, args.ftp), (False, "bike", "hr", 235))
            from spinlock import config
            self.assertEqual(config.load().ftp, 235)  # remembered for the next workout
