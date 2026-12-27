"""Ride state, simulated sensors and the GPX activity recorder."""
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from math import exp, isfinite, sin
from pathlib import Path
from xml.sax.saxutils import escape

from .terrain import advance


@dataclass(slots=True)
class Ride:
    """Mutable live ride telemetry and accumulated distance/climb."""
    elapsed: float = 0
    distance: float = 0
    gain: float = 0
    speed: float = 0
    watts: int | None = None
    cadence: float | None = None
    hr: int | None = None

    def tick(self, route, mass, seconds, telemetry, cda=0.32):
        """Advance physics and route counters by *seconds* using latest (W, rpm, bpm)."""
        self.watts, self.cadence, self.hr = telemetry
        if not isfinite(seconds) or seconds <= 0 or seconds - 0.25 == seconds:
            return
        # Resample the grade through slow frames, just as in a fast demo ride.
        while seconds > 0:
            dt = min(seconds, 0.25)
            grade = route.at(self.distance).grade
            self.speed, traveled = advance(self.speed, self.watts or 0, grade, mass, dt, cda)
            self.gain += route.gain_between(self.distance, self.distance + traveled)
            self.distance += traveled
            self.elapsed += dt
            seconds -= dt


class DemoSensors:
    """First-order physiological lag model for simulated demo rides."""
    __slots__ = ("power", "pulse")

    def __init__(self):
        self.power = 120.0
        self.pulse = 105.0

    def read(self, elapsed, seconds, target, grade):
        seconds = max(0, seconds) if isfinite(seconds) else 0
        effort = target if target is not None else 151 + 25 * sin(elapsed / 31) + 150 * grade
        self.power += (effort - self.power) * (1 - exp(-seconds / 3))
        self.pulse += (min(176, 83 + self.power * 0.31) - self.pulse) * (1 - exp(-seconds / 35))
        watts = max(0, round(self.power + 2 * sin(elapsed)))
        return watts, round(82 + 4 * sin(elapsed / 9)), round(self.pulse)


def utc_stamp(when):
    return when.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class GpxLog:
    """Crash-safe GPX 1.1 writer that rewrites closing tags after every sample."""
    __slots__ = ("path", "start", "name", "file", "count", "new_segment", "replace")
    footer = b'</trkseg></trk></gpx>\n'

    def __init__(self, path: Path, name: str, demo: bool, start: datetime, replace=False):
        self.path = path
        self.replace = replace
        self.start = start
        self.name = ("Demo - " if demo else "Virtual ride - ") + name
        self.file = None
        self.count = 0
        self.new_segment = False

    @staticmethod
    def preamble(start):
        """The bytes through the ride's start time, including any interrupted header's prefix."""
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="Spinlock" '
            'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">\n'
            f'<metadata><time>{utc_stamp(start)}</time></metadata>\n'
        ).encode("ascii")

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive create ("xb") guarantees we never overwrite an existing ride file.
        # A resumed ride rebuilds its own GPX from the journal, so it replaces it.
        self.file = self.path.open("wb" if self.replace else "xb")
        try:
            self.file.write(self.preamble(self.start))
            self.file.write(f'<trk><name>{escape(self.name)}</name><type>cycling</type><trkseg>\n'.encode("utf-8"))
            self._close_xml()
        except BaseException:
            self.file.close()
            self.file = None
            self.path.unlink(missing_ok=True)
            raise
        return self

    def _close_xml(self):
        # Write closing tags and rewind before them so the file stays valid XML if killed mid-ride.
        next_point = self.file.tell()
        self.file.write(self.footer)
        self.file.flush()
        self.file.seek(next_point)

    def append(self, when, point, ride):
        tags = []
        if ride.watts is not None:
            tags.append(f"<power>{max(0, round(ride.watts))}</power>")
        sensor = []
        if ride.hr is not None:
            sensor.append(f"<gpxtpx:hr>{round(ride.hr)}</gpxtpx:hr>")
        if ride.cadence is not None:
            sensor.append(f"<gpxtpx:cad>{round(ride.cadence)}</gpxtpx:cad>")
        if sensor:
            tags.append("<gpxtpx:TrackPointExtension>" + "".join(sensor) + "</gpxtpx:TrackPointExtension>")
        extensions = "<extensions>" + "".join(tags) + "</extensions>" if tags else ""
        boundary = "</trkseg><trkseg>\n" if self.new_segment and self.count else ""
        self.file.write((
            f'{boundary}<trkpt lat="{point.lat:.7f}" lon="{point.lon:.7f}">'
            f'<ele>{point.elevation:.2f}</ele><time>{utc_stamp(when)}</time>'
            f'{extensions}</trkpt>\n'
        ).encode("ascii"))
        self._close_xml()
        self.count += 1
        self.new_segment = False

    def sync(self):
        self.file.flush()
        os.fsync(self.file.fileno())

    def __exit__(self, *exc):
        if self.file is not None:
            self.file.close()
            self.file = None
        if not self.count and not self.replace:
            self.path.unlink(missing_ok=True)
