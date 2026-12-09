"""Settings file, the CdA estimate, and how settings reach a ride."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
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
        for name, value in (("ftp", "250.5"), ("ftp", "0"), ("rider_kg", ""), ("cda", "fast"), ("bike_kg", True)):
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
                                                   "demo": True, "source": None}, [], 0)
        restore(args, saved)  # journals from before settings have no "cda"
        self.assertEqual((args.mass, args.cda), (80, config.FALLBACK_CDA))


if __name__ == "__main__":
    unittest.main()
