"""Settings file, the CdA estimate, and how settings reach a ride."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from spinlock import config, journal
from spinlock.__main__ import main, options
from spinlock.terrain import advance


class ConfigTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        patcher = patch.dict(os.environ, SPINLOCK_CONFIG_DIR=home.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_defaults_match_the_old_fixed_values(self):
        settings = config.load()
        self.assertEqual(settings.mass, 83)
        self.assertAlmostEqual(settings.drag_area, 0.32)
        self.assertIsNone(settings.ftp)
        self.assertFalse(config.path().exists())

    def test_cda_estimate_grows_with_rider_weight(self):
        light, middle, heavy = (config.estimate_cda(kg) for kg in (55, 75, 100))
        self.assertAlmostEqual(middle, 0.32)
        self.assertLess(light, middle)
        self.assertLess(middle, heavy)
        self.assertTrue(0.27 < light and heavy < 0.37)
        self.assertEqual(config.Settings(rider_kg=100, cda=0.25).drag_area, 0.25)

    def test_update_round_trips_and_keeps_unknown_keys(self):
        config.path().parent.mkdir(parents=True, exist_ok=True)
        config.path().write_text('{"theme": "night", "ftp": 240}')
        settings = config.update(rider_kg="68.5", cda="")
        self.assertEqual((settings.rider_kg, settings.ftp, settings.cda), (68.5, 240, None))
        self.assertEqual(config.load(), settings)
        self.assertEqual(json.loads(config.path().read_text())["theme"], "night")

    def test_bad_values_and_files_are_reported(self):
        for name, value in (("ftp", "250.5"), ("ftp", "0"), ("rider_kg", ""), ("cda", "fast"), ("bike_kg", True),
                            ("ftp", 10**400)):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                config.check(name, value)
        self.assertIsNone(config.check("ftp", " "))
        config.path().parent.mkdir(parents=True, exist_ok=True)
        config.path().write_text('{"rider_kg": 900}')
        with self.assertRaisesRegex(ValueError, "Rider weight.*config.json"):
            config.load()
        config.path().write_text("{not json")
        with self.assertRaisesRegex(ValueError, "Fix or delete"):
            config.load()

    def test_command_line_options_win_over_settings(self):
        config.update(rider_kg=60, ftp=300)
        args = config.apply(options().parse_args(["--mass", "90"]))
        self.assertEqual((args.mass, args.ftp), (90, 300))
        self.assertAlmostEqual(args.cda, config.estimate_cda(60))

    def test_more_drag_area_is_slower(self):
        narrow, _ = advance(8, 200, 0, 83, 30, cda=0.25)
        wide, _ = advance(8, 200, 0, 83, 30, cda=0.40)
        self.assertGreater(narrow, wide)

    def test_ride_uses_and_journals_settings(self):
        config.update(rider_kg=95, bike_kg=9, ftp=260)
        out = self.home / "ride.gpx"
        with redirect_stdout(io.StringIO()):
            code = main(["--demo", "--fast", "--workout", "intervals", "--duration", "3", "--output", str(out)])
        self.assertEqual(code, 0)
        saved = journal.read(out.with_suffix(journal.SUFFIX)).settings
        self.assertEqual((saved["mass"], saved["ftp"]), (104, 260))
        self.assertAlmostEqual(saved["cda"], config.estimate_cda(95))

    def test_resume_keeps_the_journal_drag_area(self):
        from spinlock.__main__ import restore
        args = options().parse_args([])
        saved = journal.Journal(Path("old.spin"), {"route": "kerber", "seed": 1, "ftp": None, "mass": 80,
                                                   "demo": True, "source": None,
                                                   "start": datetime.now(timezone.utc).isoformat()}, [], 0)
        restore(args, saved)  # journals from before settings have no "cda"
        self.assertEqual((args.mass, args.cda), (80, config.FALLBACK_CDA))

    def test_a_fully_specified_ride_ignores_a_broken_file_and_notes_what_it_filled(self):
        config.path().parent.mkdir(parents=True, exist_ok=True)
        config.path().write_text("{broken")
        args = options().parse_args(["--ftp", "250", "--mass", "80", "--cda", "0.4"])
        config.apply(args)  # nothing to fill, so the file is never read
        self.assertEqual((args.ftp, args.mass, args.cda), (250, 80, 0.4))
        with self.assertRaises(ValueError):
            config.apply(options().parse_args([]))
        # The GUI's fallback to defaults counts as applied: the ride does not read the file again.
        args = config.apply(options().parse_args([]), config.Settings())
        self.assertIsNone(config.apply(args).ftp)
        config.path().unlink()
        args = config.apply(options().parse_args(["--cda", "0.5"]))
        self.assertEqual(args.from_settings, {"ftp", "mass"})

    def test_a_resumed_free_ride_does_not_read_a_broken_file(self):
        from spinlock.__main__ import restore
        settings = {"route": "kerber", "seed": 1, "ftp": None, "mass": 80, "cda": 0.3, "demo": True, "source": None,
                    "start": datetime.now(timezone.utc).isoformat()}
        args = config.apply(options().parse_args([]), config.Settings())  # the GUI's fallback
        restore(args, journal.Journal(Path("free.spin"), settings, [], 0))
        config.path().parent.mkdir(parents=True, exist_ok=True)
        config.path().write_text("{broken")
        self.assertIsNone(config.apply(args).ftp)  # the journal's empty FTP stands

    def test_the_windows_lock_waits_out_contention_but_not_failures(self):
        import errno
        import sys
        import types
        calls = []

        def locking(fd, mode, size):
            calls.append(mode)
            if len(calls) == 1:
                raise OSError(errno.EDEADLK, "busy for ten seconds")
            if failing and mode == 1:
                raise OSError(errno.EIO, "disk error")

        msvcrt = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0, locking=locking)
        failing = False
        with patch.dict(sys.modules, msvcrt=msvcrt), patch.object(config.os, "name", "nt"):
            with config.locked(self.home / "config.json"):
                pass
            self.assertEqual(calls, [1, 1, 0])
            failing = True
            calls.clear()
            calls.append("primed")  # skip the contention case
            with self.assertRaises(OSError), config.locked(self.home / "config.json"):
                pass

    def test_resume_replaces_trainer_and_strap_independently(self):
        from spinlock.__main__ import restore
        settings = {"route": "kerber", "seed": 1, "ftp": 200, "mass": 80, "demo": False, "source": None,
                    "trainer": "old bike", "hr": "old strap", "start": datetime.now(timezone.utc).isoformat()}
        for argv, expected in ((["--hr", "new strap"], ("old bike", "new strap")),
                               (["--trainer", "new bike"], ("new bike", "old strap")), ([], ("old bike", "old strap"))):
            args = options().parse_args(argv)
            restore(args, journal.Journal(Path("live.spin"), settings, [], 0))
            self.assertEqual((args.trainer, args.hr), expected)

    def test_a_ride_too_old_for_its_time_offsets_is_not_resumed(self):
        from spinlock.__main__ import restore
        start = datetime.now(timezone.utc) - timedelta(days=45)
        settings = {"route": "kerber", "seed": 1, "ftp": None, "mass": 80, "demo": True, "source": None,
                    "start": start.isoformat()}
        with self.assertRaisesRegex(ValueError, "too long ago"):
            restore(options().parse_args([]), journal.Journal(Path("old.spin"), settings, [], 0))


    def test_a_second_spinlock_refuses_to_start_while_one_runs(self):
        other = subprocess.Popen(
            [sys.executable, "-c", "import sys\nfrom spinlock import config\nwith config.only_instance():\n"
             "    print('running', flush=True)\n    sys.stdin.read()"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1])
        self.addCleanup(other.kill)
        self.assertEqual(other.stdout.readline(), "running\n")
        out = self.home / "ride.gpx"
        argv = ["--demo", "--fast", "--duration", "1", "--output", str(out)]
        err = io.StringIO()
        with patch("sys.stderr", err), redirect_stdout(io.StringIO()):
            self.assertEqual(main(argv), 1)
        self.assertIn("already running", err.getvalue())
        self.assertFalse(out.exists())
        other.communicate("")  # the first one closes
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(argv), 0)
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
