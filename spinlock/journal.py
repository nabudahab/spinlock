"""Compact, crash-safe ride journal that lets an interrupted ride carry on where it stopped.

A journal sits beside its GPX file with a ``.spin`` suffix. It holds a compressed header with
everything needed to rebuild the ride (course and seed, workout steps in watts, FTP, mass and
sensors) followed by one fixed-size binary record per sample. Positions are not stored: the
course and the distance ridden reproduce latitude, longitude and elevation, which is why a
sample takes 24 bytes against roughly 200 in GPX.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import stat
import struct
from tempfile import TemporaryDirectory, mkstemp
from xml.etree import ElementTree as ET
import zlib

from .ride import GpxLog, Ride, utc_stamp
from .terrain import COURSES, make_route
from .workouts import MAX_WATTS, Step, Workout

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


# Wall offsets are 32-bit milliseconds, which a ride resumed weeks later would overflow.
MAX_WALL = 0xFFFFFFFF / 1000 - 7 * 86400  # keep a week to ride in after resuming
# Header settings a rider may change mid-ride; the rest identify the ride.
EDITABLE = ("ftp", "mass", "cda", "from_settings")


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
    def expired(self) -> bool:
        """Too old to carry on: new samples would overflow the 32-bit wall-clock offsets."""
        return (datetime.now(timezone.utc) - self.start).total_seconds() > MAX_WALL

    def owns_gpx(self) -> bool:
        """Whether replacing this journal's GPX is safe: it is missing, damaged, or this very ride.

        A journal copied beside another ride's GPX of the same name must never overwrite it.
        """
        try:
            info = self.gpx.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False  # never truncate a shared file or follow a replacement symlink
            file = self.gpx.open("rb")
        except FileNotFoundError:
            return True
        path = []
        with file:
            try:
                for event, element in ET.iterparse(file, events=("start", "end")):
                    tag = element.tag.rpartition("}")[2]
                    if event == "start":
                        path.append(tag)
                        if tag == "trk":
                            return False  # an intact header without a start time is not a Spinlock ride
                    elif path == ["gpx", "metadata", "time"]:
                        return (element.text or "").strip() == utc_stamp(self.start)
                    else:
                        path.pop()
            except (ET.ParseError, LookupError):
                # Only a torn GPX header is recoverable. An unrelated file can fail XML parsing too.
                file.seek(0)
                header = GpxLog.preamble(self.start)
                prefix = file.read(len(header))
                return header.startswith(prefix) or prefix == b"<gpx"
        return False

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


def _check_header(saved):
    """Check recovery data before choosing sensors or opening an export for writing."""
    data = saved.settings
    mass, cda = data["mass"], data.get("cda", 0.32)
    if (saved.start.tzinfo is None or not isinstance(data["name"], str)
            or data["route"] not in COURSES or type(data["seed"]) is not int
            or type(data["demo"]) is not bool
            or type(mass) not in (int, float) or not math.isfinite(mass) or mass <= 0
            or type(cda) not in (int, float) or not 0 < cda <= 2):
        raise ValueError("Invalid ride settings")
    ftp = data["ftp"]
    if ftp is not None and (type(ftp) is not int or not 0 < ftp <= MAX_WATTS):
        raise ValueError("Invalid FTP")
    if not data["demo"] and (not isinstance(data["trainer"], str) or not data["trainer"]):
        raise ValueError("Missing trainer")
    if any(value is not None and not isinstance(value, str) for value in (data["source"], data.get("hr"))):
        raise ValueError("Invalid source")
    if not data["demo"] and "hr" not in data:
        raise ValueError("Missing heart-rate setting")
    fields = data.get("from_settings", [])
    if not isinstance(fields, list) or any(key not in ("ftp", "mass", "cda") for key in fields):
        raise ValueError("Invalid settings")
    if bool(saved.workout) != bool(data["source"]):
        raise ValueError("Inconsistent workout")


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
            raw = file.read(size)
            if len(raw) != size:
                raise ValueError("Truncated header")
            settings = json.loads(zlib.decompress(raw))
            saved = Journal(path, settings, [], file.tell())
            _check_header(saved)
            target = saved.gpx
        except (zlib.error, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            raise ValueError(f"{path} has a damaged header.") from exc
        if target == path or target.with_suffix(SUFFIX) != path:
            raise ValueError(f"{path.name} was renamed. The journal and its export must share a filename stem.")
        body = file.read()
    samples = saved.samples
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
    return saved


def replay(journal: Journal, route, log):
    """Rewrite every saved sample into a fresh GPX log; positions come from the course."""
    start = journal.start
    for sample in journal.samples:
        log.new_segment = log.new_segment or sample.segment
        log.append(start + timedelta(seconds=sample.wall), route.at(sample.distance), sample)


def sync_dir(folder):
    """Make a rename or new file in *folder* survive a power cut. Windows has no directory handles."""
    if os.name == "nt":
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def busy(path) -> bool:
    """Whether another ride, export or removal holds *path* right now."""
    try:
        with claim(path):
            return False
    except ValueError:
        return True


@contextmanager
def claim(path):
    """Keep live recording, resume, export and removal mutually exclusive."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    busy = f"{path.name} is in use by another ride."
    if os.name == "nt":
        # Windows removes the exclusively created file even if the process dies.
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY)
        except (FileExistsError, PermissionError) as exc:
            raise ValueError(busy) from exc
        try:
            yield
        finally:
            os.close(fd)
    else:
        import fcntl
        with lock.open("a") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(busy) from exc
            # Another owner could have unlinked this inode between open and flock.
            if not os.fstat(file.fileno()).st_nlink:
                raise ValueError(busy)
            try:
                yield
            finally:
                lock.unlink()


def _export_is_complete(target, saved):
    """Keep the original full-precision GPX if it contains the whole ride."""
    ns = "{http://www.topografix.com/GPX/1/1}"
    count = 0
    start = last = None
    try:
        with target.open("r+b") as file:
            for _, element in ET.iterparse(file):
                if element.tag == ns + "metadata":
                    start = element.findtext(ns + "time")
                elif element.tag == ns + "trkpt":
                    count += 1
                    last = element.findtext(ns + "time")
                    element.clear()
            if start != utc_stamp(saved.start) or count != len(saved.samples) or not last:
                return False
            expected = saved.start + timedelta(seconds=saved.samples[-1].wall)
            # Journal offsets are rounded to milliseconds, GPX timestamps truncated.
            if abs((datetime.fromisoformat(last.replace("Z", "+00:00")) - expected).total_seconds()) > .002:
                return False
            os.fsync(file.fileno())
            return True
    except (FileNotFoundError, ET.ParseError, ValueError, TypeError):
        return False


def identity(saved) -> dict:
    """What makes a journal the same ride: everything but the settings a rider may edit mid-ride."""
    return {key: value for key, value in saved.settings.items() if key not in EDITABLE}


def export_saved(path, *, completed_only=False, expired_only=False, expect=None):
    """Publish the complete GPX before removing the only recovery copy.

    *expect* is the identity of the ride the caller chose; a different ride now at *path* is refused.
    The other options export only a finished or an expired ride, checked under the lock, else return None.
    """
    with claim(path):
        saved = read(path)
        if expect is not None and identity(saved) != expect:
            raise ValueError(f"{path.name} changed after it was chosen. Choose the ride again.")
        if completed_only and not saved.finished or expired_only and not saved.expired:
            return
        if not saved.samples:
            raise ValueError("This ride has no samples to export.")
        target = saved.gpx
        if not saved.owns_gpx():
            raise ValueError(f"Spinlock cannot replace {target.name}. Check whether it is linked or belongs to another ride.")
        if not _export_is_complete(target, saved):
            route = make_route(saved.settings["route"], saved.settings["seed"])
            with TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / target.name
                with GpxLog(staged, saved.settings["name"], saved.settings["demo"], saved.start) as log:
                    replay(saved, route, log)
                    log.sync()
                staged.replace(target)
        sync_dir(target.parent)  # the GPX must be durable before its only recovery copy goes
        path.unlink()
        return target


def cached_rides(folder=Path("exports")):
    """Most recently modified first. Finish exports left by earlier versions."""
    entries = []
    for path in Path(folder).glob("*" + SUFFIX):
        try:
            if not path.is_file():
                continue
            modified = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
        label = path.name
        try:
            saved = read(path)
            label = saved.summary()
            if saved.finished and export_saved(path, completed_only=True):
                continue
        except FileNotFoundError:
            if not path.exists():
                continue
        except (OSError, ValueError, KeyError, TypeError):
            # Keep a damaged or busy journal visible for the rider to manage.
            pass
        entries.append((modified, path, label))
    return [(label, path) for _, path, label in sorted(entries, reverse=True)]


def settings_for(args, route_name, seed, workout, gpx: Path, start: datetime) -> dict:
    steps = None
    if workout:
        steps = {"name": workout.name,
                 "steps": [[s.label, s.duration, s.start_watts, s.end_watts, s.flat_road] for s in workout.steps]}
    return {"start": start.isoformat(), "name": route_name + (f" / {workout.name}" if workout else ""),
            "route": args.route, "seed": seed, "workout": steps, "source": args.workout, "ftp": args.ftp,
            "mass": args.mass, "cda": args.cda, "demo": bool(args.demo), "trainer": args.trainer, "hr": args.hr,
            "gpx": gpx.name, "from_settings": sorted(getattr(args, "from_settings", ()))}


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

    def update(self, **changes):
        """Rewrite the header with changed settings (weight, CdA, FTP edited mid-ride), keeping every record."""
        self.settings = {**self.settings, **changes}
        self._sync()
        self.file.close()
        self.file = None
        old = self.path.read_bytes()
        size = HEADER_SIZE.unpack_from(old, len(MAGIC))[0]
        header = zlib.compress(json.dumps(self.settings, separators=(",", ":")).encode(), 9)
        try:
            fd, staged = mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(MAGIC + HEADER_SIZE.pack(len(header)) + header
                              + old[len(MAGIC) + HEADER_SIZE.size + size:])
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(staged, self.path)  # Windows cannot replace an open file, hence the close above
            except BaseException:
                Path(staged).unlink(missing_ok=True)  # only the file this update created
                raise
            sync_dir(self.path.parent)
        finally:
            self.file = self.path.open("ab")

    def append(self, when: datetime, ride: Ride, segment: bool):
        wall = max(0, (when - self.start) / timedelta(milliseconds=1))
        if wall >= 0xFFFFFFFF:
            # Saturated offsets would give every later sample one timestamp. Stop; the journal stays.
            raise ValueError(f"{self.path.name} has run for too many days to record more. "
                             "Finish it from Saved rides to export its GPX.")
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
