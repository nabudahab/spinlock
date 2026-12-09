"""Ride journals: compact storage, crash recovery and resuming a stopped ride."""
import asyncio
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
from importlib.util import find_spec
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from spinlock import journal
from spinlock.__main__ import main, options

NS = {"g": "http://www.topografix.com/GPX/1/1"}


@contextmanager
def chdir(path):
    """contextlib.chdir arrived in Python 3.11; Spinlock supports 3.10."""
    before = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)
RIDE = ["--demo", "--route", "kerber", "--workout", "intervals", "--ftp", "210", "--fast"]


def points(path):
    tree = ET.parse(path)
    stamps = [datetime.fromisoformat(p.findtext("g:time", namespaces=NS).replace("Z", "+00:00"))
              for p in tree.findall(".//g:trkpt", NS)]
    return stamps, len(tree.findall(".//g:trkseg", NS))


def quiet(argv):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
        code = main(argv)
    return code, err.getvalue()


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "ride.gpx"
        self.spin = self.output.with_suffix(journal.SUFFIX)

    def test_resume_continues_the_workout_and_the_gpx(self):
        self.assertEqual(quiet([*RIDE, "--duration", "600", "--output", str(self.output)])[0], 0)
        first = journal.read(self.spin)
        self.assertEqual(len(first.samples), 601)
        self.assertLess(self.spin.stat().st_size * 8, self.output.stat().st_size)

        self.assertEqual(quiet(["--resume", str(self.spin), "--fast", "--duration", "300"])[0], 0)
        saved = journal.read(self.spin)
        self.assertEqual(len(saved.samples), 902)
        self.assertEqual(saved.samples[:601], first.samples)
        resumed = saved.samples[601]
        self.assertTrue(resumed.segment)
        self.assertEqual((resumed.elapsed, resumed.distance, resumed.speed), (600, first.samples[-1].distance, 0))
        self.assertEqual(saved.samples[-1].elapsed, 900)
        self.assertEqual(saved.workout, first.workout)
        self.assertFalse(saved.finished)

        stamps, segments = points(self.output)
        self.assertEqual((len(stamps), segments), (902, 2))
        self.assertTrue(all(a < b for a, b in zip(stamps, stamps[1:])))

        # Riding on to the end of the workout leaves nothing to resume.
        self.assertEqual(quiet(["--resume", str(self.spin), "--fast", "--duration", "5000"])[0], 0)
        self.assertTrue(journal.read(self.spin).finished)
        code, err = quiet(["--resume", str(self.spin), "--fast", "--duration", "5"])
        self.assertEqual(code, 1)
        self.assertIn("already complete", err)

    def test_a_torn_tail_is_dropped_and_new_samples_stay_aligned(self):
        self.assertEqual(quiet([*RIDE, "--duration", "20", "--output", str(self.output)])[0], 0)
        intact = journal.read(self.spin).samples
        # A crash mid-write leaves part of a record; a power cut can leave zero-filled blocks.
        with self.spin.open("ab") as file:
            file.write(journal.RECORD.pack(journal.SYNC, 0, 0, 0, 0, 0, 0, 0, 0, 0)[:9] + bytes(40))
        self.assertEqual(journal.read(self.spin).samples, intact)
        self.output.write_text("<gpx")  # The GPX is rebuilt from the journal.

        self.assertEqual(quiet(["--resume", str(self.spin), "--fast", "--duration", "10"])[0], 0)
        samples = journal.read(self.spin).samples
        self.assertEqual(samples[:len(intact)], intact)
        self.assertEqual(samples[-1].elapsed, 30)
        stamps, segments = points(self.output)
        self.assertEqual((len(stamps), segments), (len(samples), 2))

    def test_a_zero_filled_record_cannot_rewind_the_distance(self):
        self.assertEqual(quiet([*RIDE, "--duration", "10", "--output", str(self.output)])[0], 0)
        intact = journal.read(self.spin).samples
        last = intact[-1]
        # A torn write keeps the start of a record with later times and zeros where the distance was.
        torn = journal.RECORD.pack(journal.SYNC, 0, round(last.wall * 1000) + 1000, round(last.elapsed * 1000) + 1000,
                                   0, 0, 0, 0, 0, 0)
        with self.spin.open("ab") as file:
            file.write(torn)
        self.assertEqual(journal.read(self.spin).samples, intact)

    def test_resume_takes_its_settings_from_the_journal(self):
        self.assertEqual(quiet([*RIDE, "--seed", "7", "--mass", "70", "--duration", "5",
                                "--output", str(self.output)])[0], 0)
        args = options().parse_args(["--resume", str(self.spin)])
        from spinlock.__main__ import restore, resumable
        restore(args, resumable(args.resume))
        self.assertEqual((args.route, args.seed, args.ftp, args.mass, args.demo, args.workout, args.trainer),
                         ("kerber", 7, 210, 70, True, "intervals", None))

        for clash in (["--route", "rolling"], ["--mass", "90"], ["--output", "other.gpx"]):
            code, err = quiet(["--resume", str(self.spin), *clash])
            self.assertEqual(code, 1)
            self.assertIn(f"takes {clash[0]}", err)
        code, err = quiet(["--resume", str(self.spin), "--trainer", "bike"])
        self.assertIn("demo sensors", err)
        code, err = quiet(["--resume", str(self.output)])
        self.assertIn("not a Spinlock ride journal", err)

    def test_latest_journal_and_empty_exports(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            code, err = quiet(["--resume"])
            self.assertEqual(code, 1)
            self.assertIn("No saved ride", err)
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            older = journal.latest()
            os.utime(older, (1, 1))
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            newest = journal.latest()
            self.assertNotEqual(newest, older)
            self.assertEqual(quiet(["--resume", "--fast", "--duration", "2"])[0], 0)
            self.assertEqual(journal.read(newest).samples[-1].elapsed, 5)
            self.assertEqual(len(journal.read(older).samples), 4)

    def test_output_cannot_take_the_journal_suffix(self):
        code, err = quiet([*RIDE, "--duration", "3", "--output", str(self.spin)])
        self.assertEqual(code, 1)
        self.assertIn("kept for the ride journal", err)
        self.assertFalse(self.spin.exists())

    @unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
    def test_garage_resume_button(self):
        from spinlock.gui import Window, pg

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            self.assertEqual(quiet([*RIDE, "--route", "sugar-crash", "--seed", "3", "--duration", "3"])[0], 0)
            args = options().parse_args(["--gui"])
            window = Window(args)
            self.addCleanup(window.close)
            original = window.setup

            def setup(*values):
                original(*values)
                self.assertIn("resume", window.buttons)
                window.focus = "resume"
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))

            with patch.object(window, "setup", setup):
                route = asyncio.run(asyncio.wait_for(window.garage(), 15))
            self.assertEqual((args.route, args.seed, args.demo), ("sugar-crash", 3, True))
            self.assertEqual(route.name, "Sugar Crash")
            self.assertIsInstance(args.resume, journal.Journal)


if __name__ == "__main__":
    unittest.main()
