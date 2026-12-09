"""Compact, crash-safe ride journal that lets an interrupted ride carry on where it stopped.

A journal sits beside its GPX file with a ``.spin`` suffix. It holds a compressed header with
everything needed to rebuild the ride (course and seed, workout steps in watts, FTP, mass and
sensors) followed by one fixed-size binary record per sample. Positions are not stored: the
course and the distance ridden reproduce latitude, longitude and elevation, which is why a
sample takes 24 bytes against roughly 200 in GPX.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import struct
import zlib

from .ride import Ride
from .workouts import Step, Workout

MAGIC = b"SPNL\x01"
SUFFIX = ".spin"
HEADER_SIZE = struct.Struct("<I")
# sync, flags, wall ms, active ms, distance mm, climb cm, speed mm/s, watts, cadence, heart rate
RECORD = struct.Struct("<BBIIIIHHBB")
SYNC = 0xA5
SEGMENT = 1
MISSING8, MISSING16 = 0xFF, 0xFFFF
MAX_HEADER = 4 << 20
SYNC_EVERY = 30  # fsync about every 30 samples, so a power cut loses well under a minute


def _encode(value, missing, top):
    return missing if value is None else min(top, max(0, round(value)))


def _decode(value, missing):
    return None if value == missing else value


@dataclass(frozen=True, slots=True)
class Sample:
    wall: float
    elapsed: float
    distance: float
    gain: float
    speed: float
    watts: int | None
    cadence: int | None
    hr: int | None
    segment: bool


@dataclass(slots=True)
class Journal:
    """A journal read back from disk: its settings and every intact sample."""
    path: Path
    settings: dict
    samples: list
    body: int  # byte offset of the first record

    @property
    def start(self) -> datetime:
        return datetime.fromisoformat(self.settings["start"])

    @property
    def gpx(self) -> Path:
        return self.path.with_name(self.settings["gpx"])

    @property
    def workout(self) -> Workout | None:
        saved = self.settings.get("workout")
        if not saved:
            return None
        return Workout(saved["name"], tuple(Step(*step) for step in saved["steps"]))

    @property
    def finished(self) -> bool:
        workout = self.workout
        return bool(workout and self.samples and self.samples[-1].elapsed >= workout.duration)

    def ride(self) -> Ride:
        """Live ride state at the final saved sample."""
        if not self.samples:
            return Ride()
        last = self.samples[-1]
        return Ride(last.elapsed, last.distance, last.gain, last.speed, last.watts, last.cadence, last.hr)

    def summary(self) -> str:
        ride = self.ride()
        total = int(ride.elapsed)
        when = self.start.astimezone().strftime("%d %b %H:%M")
        return (f"{self.settings['name']}  |  {when}  |  {total // 3600}:{total // 60 % 60:02d}:{total % 60:02d}"
                f"  |  {ride.distance / 1000:.2f} km")


def read(path: Path) -> Journal:
    """Read a journal, keeping every whole record before any torn or zero-filled tail."""
    path = Path(path)
    with path.open("rb") as file:
        if file.read(len(MAGIC)) != MAGIC:
            raise ValueError(f"{path} is not a Spinlock ride journal.")
        size_bytes = file.read(HEADER_SIZE.size)
        size = HEADER_SIZE.unpack(size_bytes)[0] if len(size_bytes) == HEADER_SIZE.size else 0
        if not 0 < size <= MAX_HEADER:
            raise ValueError(f"{path} has a damaged header.")
        try:
            settings = json.loads(zlib.decompress(file.read(size)))
        except (zlib.error, ValueError) as exc:
            raise ValueError(f"{path} has a damaged header.") from exc
        start = file.tell()
        body = file.read()
    samples = []
    wall = elapsed = distance = climb = -1
    for offset in range(0, len(body) - RECORD.size + 1, RECORD.size):
        sync, flags, wall_ms, active_ms, mm, cm, speed, watts, cadence, hr = RECORD.unpack_from(body, offset)
        # Every counter only grows, so a record that steps any of them back is a torn or zero-filled tail.
        if sync != SYNC or wall_ms < wall or active_ms < elapsed or mm < distance or cm < climb:
            break
        wall, elapsed, distance, climb = wall_ms, active_ms, mm, cm
        samples.append(Sample(wall_ms / 1000, active_ms / 1000, mm / 1000, cm / 100, speed / 1000,
                              _decode(watts, MISSING16), _decode(cadence, MISSING8), _decode(hr, MISSING8),
                              bool(flags & SEGMENT)))
    return Journal(path, settings, samples, start)


def replay(journal: Journal, route, log):
    """Rewrite every saved sample into a fresh GPX log; positions come from the course."""
    for sample in journal.samples:
        log.new_segment = log.new_segment or sample.segment
        log.append(journal.start + timedelta(seconds=sample.wall), route.at(sample.distance), sample)


def latest(folder=Path("exports")) -> Path | None:
    """The most recently written journal in *folder*, if any."""
    journals = [p for p in Path(folder).glob("*" + SUFFIX) if p.is_file()]
    return max(journals, key=lambda p: p.stat().st_mtime, default=None)


def settings_for(args, route_name, seed, workout, gpx: Path, start: datetime) -> dict:
    steps = None
    if workout:
        steps = {"name": workout.name,
                 "steps": [[s.label, s.duration, s.start_watts, s.end_watts, s.flat_road] for s in workout.steps]}
    return {"start": start.isoformat(), "name": route_name + (f" / {workout.name}" if workout else ""),
            "route": args.route, "seed": seed, "workout": steps, "source": args.workout, "ftp": args.ftp,
            "mass": args.mass, "demo": bool(args.demo), "trainer": args.trainer, "hr": args.hr,
            "gpx": gpx.name}


class JournalWriter:
    """Append-only journal writer. A new journal is created exclusively; a resumed one is appended."""
    __slots__ = ("path", "settings", "start", "file", "count")

    def __init__(self, path: Path, settings: dict | None = None):
        self.path = Path(path)
        self.settings = settings
        self.start = None
        self.file = None
        self.count = 0

    def __enter__(self):
        if self.settings is None:
            journal = read(self.path)
            self.settings = journal.settings
            self.start = journal.start
            self.count = len(journal.samples)
            # Drop any torn tail so new records stay aligned after the intact ones.
            self.file = self.path.open("r+b")
            self.file.truncate(journal.body + self.count * RECORD.size)
            self.file.seek(0, os.SEEK_END)
            return self
        self.start = datetime.fromisoformat(self.settings["start"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("xb")
        try:
            header = zlib.compress(json.dumps(self.settings, separators=(",", ":")).encode(), 9)
            self.file.write(MAGIC + HEADER_SIZE.pack(len(header)) + header)
            self._sync()
        except BaseException:
            self.file.close()
            self.file = None
            self.path.unlink(missing_ok=True)
            raise
        return self

    def _sync(self):
        self.file.flush()
        os.fsync(self.file.fileno())

    def append(self, when: datetime, ride: Ride, segment: bool):
        wall = max(0, (when - self.start) / timedelta(milliseconds=1))
        distance = ride.distance * 1000
        if not (math.isfinite(distance) and math.isfinite(ride.gain)):
            return
        self.file.write(RECORD.pack(
            SYNC, SEGMENT if segment else 0, min(0xFFFFFFFF, round(wall)), min(0xFFFFFFFF, round(ride.elapsed * 1000)),
            min(0xFFFFFFFF, max(0, round(distance))), min(0xFFFFFFFF, max(0, round(ride.gain * 100))),
            _encode(ride.speed * 1000, MISSING16, MISSING16 - 1), _encode(ride.watts, MISSING16, MISSING16 - 1),
            _encode(ride.cadence, MISSING8, MISSING8 - 1), _encode(ride.hr, MISSING8, MISSING8 - 1)))
        self.count += 1
        if self.count % SYNC_EVERY:
            self.file.flush()
        else:
            self._sync()

    def __exit__(self, *exc):
        if self.file is not None:
            self._sync()
            self.file.close()
            self.file = None
        if not self.count:
            self.path.unlink(missing_ok=True)
