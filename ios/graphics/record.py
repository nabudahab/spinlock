"""Record each tour from the simulator compositor, between the UI test's home and return screens."""

import json
import os
import select
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageOps

from spinlock.journal import JournalWriter, settings_for
from spinlock.ride import Ride
from spinlock.terrain import make_route


def page_bounds(home):
    with Image.open(home) as image:
        rgb = np.asarray(ImageOps.exif_transpose(image).convert("RGB"), dtype=np.int16)
    height, width = rgb.shape[:2]
    orange = abs(rgb - np.array([255, 160, 100], dtype=np.int16)).max(axis=2) < 14
    header = orange[:height // 4, :width // 4]
    logo_rows = np.flatnonzero(header.any(axis=1))
    if not len(logo_rows):
        raise ValueError(f"Header stripes missing from {home}")
    logo_rows = np.split(logo_rows, np.flatnonzero(np.diff(logo_rows) > 1) + 1)[0]
    logo_cols = np.flatnonzero(header[logo_rows].any(axis=0))
    lx = (logo_cols[0] + logo_cols[-1] + 1) / 2
    ly = (logo_rows[0] + logo_rows[-1] + 1) / 2
    orange[:, :width * 3 // 5] = False
    orange[:height * 7 // 10] = False
    rows = np.flatnonzero(orange.sum(axis=1) > width * 0.07)
    if not len(rows):
        raise ValueError(f"Start button missing from {home}")
    # The bottommost broad orange rectangle is Start. Use its sides, including the filled border.
    band = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)[-1]
    columns = np.flatnonzero(orange[band].sum(axis=0) > len(band) / 2)
    # Two distant landmarks avoid magnifying one raster pixel of error into a large layout offset.
    sx = ((columns[-1] + columns[0] + 1) / 2 - lx) / (867.5 - 27)
    sy = ((band[-1] + band[0] + 1) / 2 - ly) / (575.5 - 17.5)
    bounds = [(lx - 27 * sx) / width, (ly - 17.5 * sy) / height,
              960 * sx / width, 600 * sy / height]
    if not (0.7 < bounds[2] < 1.03 and 0.65 < bounds[3] < 1.03):
        raise ValueError(f"Unexpected page bounds in {home}: {bounds}")
    return bounds


def wait(path, timeout):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise TimeoutError(str(path))
        time.sleep(0.1)


def record(udid, folder):
    home = folder / "home.png"
    wait(home, 600)
    bounds = page_bounds(home)
    if folder.name == "pass-1":
        # Resume just before the setup preview so the simulator rides through the reported bend.
        container = subprocess.check_output(["xcrun", "simctl", "get_app_container", udid,
                                             "app.spinlock.ride", "data"], text=True).strip()
        path = Path(container) / "Documents" / "exports" / f"kerber-forest-{time.time_ns()}.spin"
        route = make_route("kerber", 0)
        ride = Ride(elapsed=150, distance=route.length * 0.18 - 15, speed=7.5, watts=200, cadence=85)
        now = datetime.now(timezone.utc)
        args = SimpleNamespace(route="kerber", workout=None, ftp=None, mass=85, cda=0.32,
                               demo=True, trainer=None, hr=None)
        settings = settings_for(args, route.name, 0, None, path.with_suffix(".gpx"), now - timedelta(seconds=ride.elapsed))
        with JournalWriter(path, settings) as writer:
            writer.append(now, ride, segment=True)
    log_path = folder / "record.log"
    # A terminal makes simctl flush its readiness message even on noninteractive runners.
    read_fd, write_fd = os.openpty()
    with os.fdopen(read_fd, "rb", buffering=0) as output, os.fdopen(write_fd, "wb", buffering=0) as terminal:
        recorder = subprocess.Popen(["xcrun", "simctl", "io", udid, "recordVideo", "--codec=h264",
                                     str(folder / "screen.mp4")], stdout=terminal, stderr=terminal)
        try:
            deadline = time.monotonic() + 60
            message = b""
            while b"Recording started" not in message:
                if recorder.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"Simulator recorder did not start: {message!r}")
                if select.select([output], [], [], 0.25)[0]:
                    message += output.read(4096)
                    log_path.write_bytes(message)
            temp = folder / "ready.tmp"
            temp.write_text(json.dumps(bounds))
            temp.rename(folder / "ready.json")
            wait(folder / "end", 240)
        finally:
            if recorder.poll() is None:
                recorder.send_signal(signal.SIGINT)
            recorder.wait(timeout=30)
    if recorder.returncode not in (0, -signal.SIGINT, 130) or not (folder / "screen.mp4").stat().st_size:
        raise RuntimeError((folder / "record.log").read_text())
    (folder / "recorded").touch()


if __name__ == "__main__":
    for index in range(1, 4):
        record(sys.argv[1], Path(sys.argv[2]) / f"pass-{index}")
