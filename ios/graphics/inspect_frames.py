"""Inspect every encoded frame and retain labelled contact sheets for visual review."""

import json
import sys
from itertools import groupby
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from spinlock.sprites import LEAVES, NEEDLES, tint
from spinlock.world import WOODS_TONES


FOLIAGE = {tint(rgb, haze): tag for tag, palettes in ((1, (*LEAVES, NEEDLES)), (2, (WOODS_TONES,)))
           for palette in palettes for rgb in palette for haze in range(9)}


def inspect_canopy(image, bounds, road_height):
    """Look for long vertical cuts between a crown and the forest behind it in a lossless display capture."""
    x, y, w, h = bounds
    left, right = round(image.width * x), round(image.width * (x + w))
    top = round(image.height * (y + h * 36 / 600))
    bottom = round(image.height * (y + h * (36 + road_height) / 600))
    # Undo nearest-neighbour display scaling and measure runs in the engine's own pixels.
    height = 2 * round(160 * (bottom - top) / (right - left))
    scene = image.crop((left, top, right, bottom)).convert("RGB").resize((320, height), Image.Resampling.NEAREST)
    tags = np.fromiter((FOLIAGE.get(rgb, 0) for rgb in scene.getdata()), np.uint8).reshape(height, 320)
    borders = tags[:, 1:] + tags[:, :-1] == 3
    runs = np.zeros(319, dtype=int)
    longest = runs.copy()
    for row in borders:
        runs = np.where(row, runs + 1, 0)
        longest = np.maximum(longest, runs)
    cuts = [(int(x + 1), int(longest[x])) for x in np.flatnonzero(longest >= 20)]
    return cuts, bool((tags == 1).any() and (tags == 2).any())


def gallery(items, path, columns=3):
    sheet = Image.new("RGB", (columns * 380, ((len(items) + columns - 1) // columns) * 243), "#14231f")
    draw = ImageDraw.Draw(sheet)
    for index, (label, image) in enumerate(items):
        x, y = index % columns * 380, index // columns * 243
        thumb = ImageOps.contain(image, (372, 214))
        sheet.paste(thumb, (x + (380 - thumb.width) // 2, y))
        draw.text((x + 5, y + 218), label, fill="white")
    sheet.save(path, quality=92)


def pixels(image, size):
    return np.asarray(image.convert("RGB").resize(size, Image.Resampling.BILINEAR), dtype=np.int16)


def region(frame, bounds, box):
    x, y, w, h = bounds
    height, width = frame.shape[:2]
    left, top, right, bottom = box
    xs = [max(0, round((x + w * i / 960) * width)) for i in (left, right)]
    ys = [max(0, round((y + h * i / 600) * height)) for i in (top, bottom)]
    return frame[ys[0]:ys[1], xs[0]:xs[1]]


def changed(a, b):
    return float((np.max(np.abs(a - b), axis=2) > 25).mean())


def inspect(folder):
    events = {}
    for line in (folder / "events.tsv").read_text().splitlines():
        stamp, name = line.split("\t")
        events[name] = float(stamp)
    bounds = json.loads((folder / "ready.json").read_text())
    with Image.open(folder / "home.png") as source:
        home = ImageOps.exif_transpose(source)
        size = (512, round(512 * home.height / home.width))
        home_pixels = pixels(home, size)
    logo_box = (12, 6, 158, 29)
    road_box = (3, 82, 957, 535)
    ref_logo = region(home_pixels, bounds, logo_box)
    stills = {}
    cards = []
    flags = []
    canopy = {}
    for name in events:
        with Image.open(folder / f"{name}.png") as source:
            image = ImageOps.exif_transpose(source)
            preview = name in ("home", "course", "back-from-settings", "returned")
            if preview or name.startswith(("moving", "paused", "resumed")):
                cuts, has_forest = inspect_canopy(image, bounds, 444 if preview else 504)
                canopy[name] = cuts
                if cuts:
                    flags.append(f"{name}: vertical cut through foliage at {cuts} (column, height)")
                if (name == "home" or (folder.name == "pass-1" and name == "moving")) and not has_forest:
                    flags.append(f"{name}: could not identify the Kerber trees and forest backdrop")
            stills[name] = pixels(image, size)
            if not name.rsplit("-", 1)[-1].isdigit():
                cards.append((name, ImageOps.contain(image.convert("RGB"), (372, 214))))
    gallery(cards, folder / "screens.jpg")
    stable = {}
    for a, b in [("course", "back-from-settings"), ("paused", "paused-again")]:
        box = (4, 2, 956, 584)
        stable[a] = changed(region(stills[a], bounds, box), region(stills[b], bounds, box))
        if stable[a] > 0.002:
            flags.append(f"{a} changed while still")
    # A change of mode must replace the text at the top right. Together with motion this catches missed taps.
    mode_box = (790, 4, 950, 30)
    if changed(region(stills["moving"], bounds, mode_box), region(stills["paused"], bounds, mode_box)) < 0.02:
        flags.append("Pause did not change the mode indicator")

    # The recorder and the XCTest process start at different times. Read the stage from visible
    # controls in each frame. Wall time only compares two display screenshots taken by XCTest itself.
    sample_changes = {}
    for phase in ("moving", "resumed"):
        names = [name for name in events if name == phase or name.startswith(phase + "-")]
        for a, b in zip(names, names[1:]):
            delta = changed(region(stills[a], bounds, road_box), region(stills[b], bounds, road_box))
            sample_changes[b] = [round(events[b] - events[a], 3), round(delta, 4)]
            if delta < 0.006:
                flags.append(f"Scenery stayed still between {a} and {b}")

    controls = [(790, 4, 949, 30), (791, 540, 949, 572)]
    modes = ("home", "settings", "workouts", "moving", "paused", "finished")
    templates = [np.stack([region(stills[name], bounds, box) for name in modes]) for box in controls]
    previous = previous2 = None
    previous_state = previous2_state = None
    previous_t = None
    previous_delta = 0
    samples = []
    metrics = []
    stages = []
    blanks, missing_logo, flashes = [], [], []
    rotation = None
    with av.open(str(folder / "screen.mp4")) as video:
        for index, frame in enumerate(video.decode(video=0)):
            if index == 0:
                first_pts = frame.time
            t = frame.time - first_pts
            target = size if frame.width >= frame.height else size[::-1]
            raw = frame.reformat(width=target[0], height=target[1], format="rgb24").to_ndarray().astype(np.int16)
            if rotation is None:
                candidates = (0, 2) if raw.shape == home_pixels.shape else (1, 3)
                rotation = min(candidates, key=lambda k: np.abs(region(np.rot90(raw, k), bounds, logo_box) - ref_logo).mean())
            rgb = np.rot90(raw, rotation)
            logo_error = float(np.abs(region(rgb, bounds, logo_box) - ref_logo).mean())
            if logo_error > 28:
                missing_logo.append(round(t, 3))
            if rgb.std(axis=(0, 1)).max() < 8:
                blanks.append(round(t, 3))
            road = region(rgb, bounds, road_box)
            delta = changed(road, previous) if previous is not None else 0
            errors = sum(np.abs(refs - region(rgb, bounds, box)).mean(axis=(1, 2, 3))
                         for box, refs in zip(controls, templates))
            state = modes[errors.argmin()] if errors.min() < 30 else "unknown"
            stages.append((state, t, delta))
            if state == "moving":
                if previous_state == previous2_state == "moving" and previous_delta > 0.35 and delta > 0.35:
                    if changed(road, previous2) < 0.12:
                        flashes.append(round(previous_t, 3))
                if not samples or t - samples[-1][0] >= 1.5:
                    samples.append((t, Image.fromarray(rgb.astype("uint8"))))
            metrics.append(f"{t:.4f},{delta:.5f},{logo_error:.2f},{state}")
            previous2, previous = previous, road
            previous2_state, previous_state = previous_state, state
            previous_delta, previous_t = delta, t
    gaps = []
    counts = []
    timeline = []
    for state, group in groupby(stages, key=lambda row: row[0]):
        span = list(group)
        lo, hi = span[0][1], span[-1][1]
        if hi - lo < 0.25:
            continue
        timeline.append([state, round(lo, 2), round(hi, 2)])
        if state == "moving":
            times = [t for _, t, delta in span[1:] if delta > 0.006]
            counts.append(len(times))
            gaps.append(round(max(np.diff([lo, *times, hi])), 3))
    required = iter(["moving", "paused", "moving", "finished", "home"])
    stage = next(required)
    for state, _, _ in timeline:
        if state == stage:
            stage = next(required, None)
    if stage is not None or len(counts) < 2 or min(counts, default=0) < 3:
        flags.append("Recording did not show both moving segments, the pause and the return to setup")
    if blanks or missing_logo or flashes:
        flags.append("Inspect blank frames, header changes or one-frame scenery jumps")
    if any(gap > 1 for gap in gaps):
        flags.append("Inspect a moving-scene gap over one second")
    if samples:
        gallery([(f"{t:.2f} s", image) for t, image in samples], folder / "motion.jpg")
    (folder / "frames.csv").write_text("seconds,road_changed_fraction,logo_error,visible_screen\n" + "\n".join(metrics))
    result = dict(frames=len(metrics), seconds=round(previous_t or 0, 2), bounds=bounds,
                  moving_frames=counts, longest_motion_gaps_s=gaps, timeline=timeline, timed_screenshots=sample_changes,
                  static_changed_fraction=stable, blank_times=blanks, missing_logo_times=missing_logo,
                  one_frame_jumps=flashes, canopy_cuts=canopy, flags=flags)
    (folder / "review.json").write_text(json.dumps(result, indent=2))
    print(folder.name, result["frames"], "frames;", flags, flush=True)
    return flags


if __name__ == "__main__":
    results = [inspect(Path(sys.argv[1]) / f"pass-{n}") for n in range(1, 4)]
    sys.exit(int(any(results)))
