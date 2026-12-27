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

# Keep the suite away from the real settings file.
os.environ.setdefault("SPINLOCK_CONFIG_DIR", os.path.join(tempfile.gettempdir(), f"spinlock-tests-{os.getpid()}"))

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
        self.assertFalse(self.spin.exists())
        final_stamps, segments = points(self.output)
        self.assertGreater(len(final_stamps), len(stamps))
        self.assertEqual(segments, 3)

    def test_gpx_write_failure_does_not_repeat_a_journal_sample(self):
        with patch("spinlock.ride.GpxLog.append", side_effect=[None, OSError("disk full"), None]):
            code, err = quiet([*RIDE, "--duration", "3", "--output", str(self.output)])
        self.assertEqual(code, 1)
        self.assertIn("disk full", err)
        self.assertEqual([s.elapsed for s in journal.read(self.spin).samples], [0, 1])

    def test_bad_header_is_reported_without_starting_a_ride(self):
        import zlib

        for raw in (b'{}', b'{"start": "2026-12-11"}'):
            header = zlib.compress(raw)
            self.spin.write_bytes(journal.MAGIC + journal.HEADER_SIZE.pack(len(header)) + header)
            code, err = quiet(["--resume", str(self.spin), "--fast", "--duration", "1"])
            self.assertEqual(code, 1)
            self.assertIn("damaged header", err)
            self.assertFalse(self.output.exists())

    def test_resume_and_export_preserve_an_unrelated_file(self):
        self.assertEqual(quiet([*RIDE, "--duration", "2", "--output", str(self.output)])[0], 0)
        for content in (b"other data", b"<document>", b"<gpx><metadata><time>other</time></metadata></gpx>"):
            self.output.write_bytes(content)
            with self.subTest(content=content):
                code, _ = quiet(["--resume", str(self.spin), "--fast", "--duration", "1"])
                self.assertEqual(code, 1)
                with self.assertRaises(ValueError):
                    journal.export_saved(self.spin)
                self.assertEqual(self.output.read_bytes(), content)
                self.assertTrue(self.spin.exists())

    def test_linked_backup_is_identified_and_preserved(self):
        self.assertEqual(quiet([*RIDE, "--duration", "2", "--output", str(self.output)])[0], 0)
        backup = self.output.with_name("backup.gpx")
        try:
            backup.hardlink_to(self.output)
        except OSError:
            self.skipTest("Hard links unavailable")
        original = backup.read_bytes()
        code, err = quiet(["--resume", str(self.spin), "--fast", "--duration", "1"])
        self.assertEqual(code, 1)
        self.assertIn("linked", err)
        with self.assertRaisesRegex(ValueError, "linked"):
            journal.export_saved(self.spin)
        self.assertEqual(backup.read_bytes(), original)
        self.assertTrue(self.spin.exists())

    def test_resuming_does_not_follow_a_link_in_place_of_the_export(self):
        self.assertEqual(quiet([*RIDE, "--duration", "2", "--output", str(self.output)])[0], 0)
        other = self.output.with_name("other.gpx")
        self.output.rename(other)
        try:
            self.output.symlink_to(other)
        except OSError:
            self.skipTest("Symlinks unavailable")
        original = other.read_bytes()
        code, _ = quiet(["--resume", str(self.spin), "--fast", "--duration", "1"])
        self.assertEqual(code, 1)
        self.assertEqual(other.read_bytes(), original)
        self.assertTrue(self.spin.exists())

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

    def test_a_renamed_journal_does_not_resume_over_another_rides_gpx(self):
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        backup = self.spin.with_name("backup.spin")
        backup.write_bytes(self.spin.read_bytes())  # still names ride.gpx inside
        original = self.output.read_bytes()
        with journal.claim(self.spin):  # ride.spin is being ridden
            code, err = quiet(["--resume", str(backup), "--fast", "--duration", "2"])
        self.assertEqual(code, 1)
        self.assertIn("renamed", err)
        self.assertEqual(self.output.read_bytes(), original)

    def test_a_same_name_journal_never_replaces_another_rides_gpx(self):
        other = self.output.parent / "other"
        other.mkdir()
        theirs = other / "ride.gpx"
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        self.assertEqual(quiet([*RIDE, "--route", "sugar-crash", "--duration", "3", "--output", str(theirs)])[0], 0)
        theirs.with_suffix(".spin").write_bytes(self.spin.read_bytes())  # the first ride's journal, same name
        original = theirs.read_bytes()
        code, err = quiet(["--resume", str(theirs.with_suffix(".spin")), "--fast", "--duration", "2"])
        self.assertEqual(code, 1)
        self.assertIn("belongs to another ride", err)
        with self.assertRaisesRegex(ValueError, "belongs to another ride"):
            journal.export_saved(theirs.with_suffix(".spin"))
        self.assertEqual(theirs.read_bytes(), original)
        # The start time is read as XML, so reformatting the header does not hide the owner.
        theirs.write_bytes(original.replace(b"<metadata><time>", b"<metadata>\n  <time>"))
        self.assertFalse(journal.read(theirs.with_suffix(".spin")).owns_gpx())
        # An intact header with no start time is not a Spinlock ride; a torn one is rebuilt.
        theirs.write_text('<?xml version="1.0"?><gpx><trk><trkseg/></trk></gpx>')
        self.assertFalse(journal.read(theirs.with_suffix(".spin")).owns_gpx())
        theirs.write_text("<gpx")
        self.assertTrue(journal.read(theirs.with_suffix(".spin")).owns_gpx())

    def test_a_resume_claims_its_journal_before_connecting_the_trainer(self):
        from unittest.mock import MagicMock
        from spinlock.__main__ import restore, resumable, run
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        saved = journal.read(self.spin)
        live = self.output.with_name("live.spin")
        with journal.JournalWriter(live, dict(saved.settings, demo=False, trainer="bike", hr=None,
                                              gpx="live.gpx")) as writer:
            writer.append(saved.start, saved.ride(), False)
        args = options().parse_args(["--resume", str(live)])
        restore(args, resumable(args.resume))
        trainer = MagicMock()
        with patch("spinlock.__main__.Trainer", trainer), journal.claim(live), \
                redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "in use"):
            asyncio.run(run(args))
        trainer.assert_not_called()  # the losing window never touched the trainer the winner rides

    def test_a_ride_replaced_after_it_was_chosen_is_refused(self):
        from spinlock.__main__ import restore, resumable, run
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        args = options().parse_args(["--resume", str(self.spin), "--fast", "--duration", "2"])
        restore(args, resumable(args.resume))
        chosen = self.spin.read_bytes()
        self.spin.unlink()
        self.output.unlink()
        self.assertEqual(quiet([*RIDE, "--route", "sugar-crash", "--duration", "3",
                                "--output", str(self.output)])[0], 0)  # another ride at the same path
        replaced = self.output.read_bytes()
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "changed after it was chosen"):
            asyncio.run(run(args))
        self.assertEqual(self.output.read_bytes(), replaced)
        self.assertNotEqual(self.spin.read_bytes(), chosen)
        # An export of the chosen ride refuses the replacement the same way, and keeps it.
        expect = journal.identity(journal.Journal(self.spin, dict(journal.read(self.spin).settings, seed=-1), [], 0))
        with self.assertRaisesRegex(ValueError, "changed after it was chosen"):
            journal.export_saved(self.spin, expect=expect)
        self.assertIsNone(journal.export_saved(self.spin, expired_only=True))  # young: not exported
        self.assertTrue(self.spin.exists())

    def test_implicit_resume_skips_a_ride_beside_a_foreign_gpx(self):
        from spinlock.__main__ import resumable
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            older = journal.cached_rides()[0][1]
            os.utime(older, (1, 1))
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            newest = journal.cached_rides()[0][1]
            gpx = journal.read(newest).gpx
            gpx.write_bytes(gpx.read_bytes().replace(b"<metadata><time>2", b"<metadata><time>1"))
            self.assertEqual(resumable().path, older)

    def test_auto_cda_carries_over_a_resume(self):
        from spinlock.__main__ import restore, resumable
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        args = options().parse_args(["--resume", str(self.spin)])
        restore(args, resumable(args.resume))
        self.assertIn("cda", args.from_settings)  # CdA came from the settings file: it still follows it
        other = self.output.with_name("fixed.gpx")
        self.assertEqual(quiet([*RIDE, "--cda", "0.5", "--duration", "3", "--output", str(other)])[0], 0)
        args = options().parse_args(["--resume", str(other.with_suffix(".spin"))])
        restore(args, resumable(args.resume))
        self.assertNotIn("cda", args.from_settings)  # --cda stays fixed

    def test_a_resume_rides_with_the_journal_it_locked(self):
        from spinlock.__main__ import restore, resumable, run
        self.assertEqual(quiet([*RIDE, "--mass", "83", "--duration", "3", "--output", str(self.output)])[0], 0)
        args = options().parse_args(["--resume", str(self.spin), "--fast", "--duration", "2"])
        restore(args, resumable(args.resume))
        with journal.JournalWriter(self.spin) as writer:  # another window edits the weight meanwhile
            writer.update(mass=101)
        with redirect_stdout(io.StringIO()):
            asyncio.run(run(args))
        self.assertEqual(args.mass, 101)

    def test_old_rides_are_skipped_exported_and_stop_before_their_clock_runs_out(self):
        from spinlock.__main__ import resumable
        from datetime import timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            young = journal.cached_rides()[0][1]
            os.utime(young, (1, 1))
            saved = journal.read(young)
            start = datetime.now(timezone.utc) - timedelta(days=45)
            old = Path("exports/old.spin")
            with journal.JournalWriter(old, dict(saved.settings, start=start.isoformat(), gpx="old.gpx")) as writer:
                writer.append(start + timedelta(seconds=1), saved.ride(), False)
                with self.assertRaisesRegex(ValueError, "too many days"):
                    writer.append(start + timedelta(days=50), saved.ride(), False)
            self.assertEqual(resumable().path, young)  # the newest, but expired, ride is passed over
            with self.assertRaisesRegex(ValueError, "too long ago"):
                resumable(old)
            self.assertFalse(old.exists())
            self.assertTrue(old.with_suffix(".gpx").exists())  # exported, wherever it lived

    def test_finishing_syncs_the_folder_before_the_journal_goes(self):
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        self.output.unlink()  # rebuilt by the export
        synced = []

        def sync_dir(folder):
            self.assertTrue(self.spin.exists())
            self.assertTrue(self.output.exists())
            synced.append(Path(folder))

        with patch.object(journal, "sync_dir", sync_dir):
            journal.export_saved(self.spin)
        self.assertEqual(synced, [self.output.parent])
        self.assertFalse(self.spin.exists())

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
            older = journal.cached_rides()[0][1]
            os.utime(older, (1, 1))
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            newest = journal.cached_rides()[0][1]
            self.assertNotEqual(newest, older)
            self.assertEqual(quiet(["--resume", "--fast", "--duration", "2"])[0], 0)
            self.assertEqual(journal.read(newest).samples[-1].elapsed, 5)
            self.assertEqual(len(journal.read(older).samples), 4)
            # A ride another window holds is skipped for the next one that is free.
            with journal.claim(newest):
                self.assertEqual(quiet(["--resume", "--fast", "--duration", "2"])[0], 0)
            self.assertEqual(journal.read(older).samples[-1].elapsed, 5)

    def test_failed_export_and_busy_ride_preserve_both_files(self):
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        self.output.write_bytes(b"<gpx")  # interrupted export needs rebuilding
        original = self.output.read_bytes()
        samples = journal.read(self.spin).samples
        with journal.claim(self.spin), self.assertRaisesRegex(ValueError, "in use"):
            journal.export_saved(self.spin)
        with patch.object(Path, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            journal.export_saved(self.spin)
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(journal.read(self.spin).samples, samples)
        self.output.unlink()
        self.assertEqual(journal.export_saved(self.spin), self.output)
        self.assertEqual(len(points(self.output)[0]), len(samples))
        self.assertFalse(self.spin.exists())

    def test_discovery_purges_old_completed_workouts_after_export(self):
        self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(self.output)])[0], 0)
        saved = journal.read(self.spin)
        completed = self.spin.with_name("completed.spin")
        settings = dict(saved.settings, gpx="completed.gpx")
        ride = saved.ride()
        ride.elapsed = saved.workout.duration
        with journal.JournalWriter(completed, settings) as writer:
            writer.append(saved.start, ride, False)
        self.assertEqual([p for _, p in journal.cached_rides(self.spin.parent)], [self.spin])
        self.assertFalse(completed.exists())
        self.assertEqual(len(points(completed.with_suffix(".gpx"))[0]), 1)

    def test_output_cannot_take_the_journal_suffix(self):
        code, err = quiet([*RIDE, "--duration", "3", "--output", str(self.spin)])
        self.assertEqual(code, 1)
        self.assertIn("kept for the ride journal", err)
        self.assertFalse(self.spin.exists())

    @unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
    def test_remove_refuses_a_journal_changed_during_confirmation(self):
        from unittest.mock import AsyncMock
        from spinlock.gui import Window

        self.spin.write_bytes(b"damaged")
        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            window = Window(options().parse_args(["--gui"]))
        self.addCleanup(window.close)
        actions = iter([self.spin, "remove", "remove", "cancel"])

        async def choose(title, *args):
            if title == "Remove this cached ride?":
                self.spin.write_bytes(b"replacement")
            return next(actions)

        with patch("spinlock.journal.cached_rides", return_value=[("Ride", self.spin)]), \
             patch.object(window, "choose", choose), patch.object(window, "dismiss", AsyncMock()):
            asyncio.run(asyncio.wait_for(window.saved_rides(), 10))
        self.assertEqual(self.spin.read_bytes(), b"replacement")

    @unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
    def test_manage_cached_rides_from_the_window(self):
        from unittest.mock import AsyncMock
        from spinlock.gui import Window

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            a, b = Path("exports/a.spin"), Path("exports/b.spin")
            for path in (a, b):
                self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(path.with_suffix(".gpx"))])[0], 0)
            b.write_bytes(b"damaged")
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            selections = iter([a, "finish", b, "remove", "cancel", b, "remove", "remove"])

            async def select(title, choices, *args):
                choice = next(selections)
                self.assertTrue(choice == "cancel" or choice in [value for _, value in choices])
                return choice

            originals = {p: p.read_bytes() for p in Path("exports").glob("*.gpx")}
            upload = AsyncMock()
            with patch.object(window, "choose", select), patch.object(window, "dismiss", AsyncMock()), \
                 patch.object(window, "upload", upload), patch("spinlock.strava.wants_upload", return_value=True):
                asyncio.run(asyncio.wait_for(window.saved_rides(), 10))
            upload.assert_awaited_once_with(a.with_suffix(".gpx"))  # finishing here uploads like F does
            self.assertEqual(list(Path("exports").glob("*.spin")), [])
            self.assertEqual({p: p.read_bytes() for p in originals}, originals)

    @unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
    def test_escape_during_an_export_still_uploads(self):
        import time
        from unittest.mock import AsyncMock
        from spinlock.gui import Window, pg

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            ride = Path("exports/a.spin")
            self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(ride.with_suffix(".gpx"))])[0], 0)
            window = Window(options().parse_args(["--gui"]))
            self.addCleanup(window.close)
            selections = iter([ride, "finish", "cancel"])
            export = journal.export_saved

            def slow(path, **options):
                time.sleep(.4)
                return export(path, **options)

            async def select(*args):
                choice = next(selections)
                if choice == "finish":
                    pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE, mod=0))
                return choice

            upload = AsyncMock()
            with patch.object(window, "choose", select), patch.object(window, "dismiss", AsyncMock()), \
                 patch.object(window, "upload", upload), patch("spinlock.strava.wants_upload", return_value=True), \
                 patch.object(journal, "export_saved", slow):
                asyncio.run(asyncio.wait_for(window.saved_rides(), 10))
            upload.assert_awaited_once_with(ride.with_suffix(".gpx"))

            # Esc keeps the window waiting and handling events: closing it still closes it.
            ride = Path("exports/b.spin")
            self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(ride.with_suffix(".gpx"))])[0], 0)
            selections = iter([ride, "finish", "cancel"])

            async def close_during_export(*args):
                choice = next(selections)
                if choice == "finish":
                    pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE, mod=0))
                    asyncio.get_running_loop().call_later(.15, pg.event.post, pg.event.Event(pg.QUIT))
                return choice

            upload.reset_mock()
            with patch.object(window, "choose", close_during_export), patch.object(window, "dismiss", AsyncMock()), \
                 patch.object(window, "upload", upload), patch("spinlock.strava.wants_upload", return_value=True), \
                 patch.object(journal, "export_saved", slow):
                asyncio.run(asyncio.wait_for(window.saved_rides(), 10))
            self.assertTrue(window.closed)
            upload.assert_not_awaited()

            # A close that arrives just as the export completes also skips the upload.
            window.closed = False
            pg.event.clear()
            ride = Path("exports/c.spin")
            self.assertEqual(quiet([*RIDE, "--duration", "3", "--output", str(ride.with_suffix(".gpx"))])[0], 0)
            selections = iter([ride, "finish", "cancel"])

            def close_as_it_finishes(path, **options):
                target = export(path, **options)
                pg.event.post(pg.event.Event(pg.QUIT))
                return target

            async def pick(*args):
                return next(selections)

            with patch.object(window, "choose", pick), patch.object(window, "dismiss", AsyncMock()), \
                 patch.object(window, "upload", upload), patch("spinlock.strava.wants_upload", return_value=True), \
                 patch.object(journal, "export_saved", close_as_it_finishes):
                asyncio.run(asyncio.wait_for(window.saved_rides(), 10))
            self.assertTrue(window.closed)
            upload.assert_not_awaited()

    @unittest.skipUnless(find_spec("pygame"), "install the gui extra for SDL tests")
    def test_garage_resume_button(self):
        from spinlock.gui import Window, pg

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, SDL_VIDEODRIVER="dummy"):
            self.assertEqual(quiet([*RIDE, "--route", "sugar-crash", "--seed", "3", "--duration", "3"])[0], 0)
            earlier = journal.cached_rides()[0][1]
            os.utime(earlier, (1, 1))
            self.assertEqual(quiet([*RIDE, "--duration", "3"])[0], 0)
            args = options().parse_args(["--gui"])
            window = Window(args)
            self.addCleanup(window.close)
            original = window.setup

            def setup(*values):
                original(*values)
                self.assertIn("rides", window.buttons)
                window.focus = "rides"
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_RETURN, mod=0))

            choose = window.choose

            async def select(title, choices, *args):
                value = earlier if title == "Select a saved ride" else "resume"
                index = next(i for i, (_, v) in enumerate(choices) if v == value)
                pg.event.post(pg.event.Event(pg.KEYDOWN, key=pg.K_0 + index, mod=0))
                return await choose(title, choices, *args)

            with patch.object(window, "setup", setup), patch.object(window, "choose", select):
                route = asyncio.run(asyncio.wait_for(window.garage(), 15))
            self.assertEqual((args.route, args.seed, args.demo), ("sugar-crash", 3, True))
            self.assertEqual(route.name, "Sugar Crash")
            self.assertIsInstance(args.resume, journal.Journal)


if __name__ == "__main__":
    unittest.main()
