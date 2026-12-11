"""Inspect every encoded frame and retain labelled contact sheets for visual review."""

import json
import sys
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageOps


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
    start = float((folder / "start-time").read_text())
    events = {}
    for line in (folder / "events.tsv").read_text().splitlines():
        stamp, name = line.split("\t")
        events[name] = float(stamp) - start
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
    for name in events:
        with Image.open(folder / f"{name}.png") as source:
            image = ImageOps.exif_transpose(source)
            stills[name] = pixels(image, size)
            cards.append((name, ImageOps.contain(image.convert("RGB"), (372, 214))))
    gallery(cards, folder / "screens.jpg")
    flags = []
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

    windows = [(events[a] + 0.35, events[b] - 0.35) for a, b in
               [("moving", "moving-end"), ("resumed", "resumed-end")]]
    motion_times = [[], []]
    previous = previous2 = None
    previous_window = None
    previous_t = None
    previous_delta = 0
    samples = []
    metrics = []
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
                rotation = min(candidates, key=lambda k: np.abs(np.rot90(raw, k) - home_pixels).mean())
            rgb = np.rot90(raw, rotation)
            logo_error = float(np.abs(region(rgb, bounds, logo_box) - ref_logo).mean())
            if logo_error > 28:
                missing_logo.append(round(t, 3))
            if rgb.std(axis=(0, 1)).max() < 8:
                blanks.append(round(t, 3))
            road = region(rgb, bounds, road_box)
            delta = changed(road, previous) if previous is not None else 0
            window = next((i for i, (lo, hi) in enumerate(windows) if lo <= t <= hi), None)
            if window is not None:
                if delta > 0.006:
                    motion_times[window].append(t)
                if previous_window == window and previous2 is not None and previous_delta > 0.35 and delta > 0.35:
                    if changed(road, previous2) < 0.12:
                        flashes.append(round(previous_t, 3))
                if not samples or t - samples[-1][0] >= 1.5:
                    samples.append((t, Image.fromarray(rgb.astype("uint8"))))
            metrics.append(f"{t:.4f},{delta:.5f},{logo_error:.2f},{'' if window is None else window}")
            previous2, previous = previous, road
            previous_window, previous_delta, previous_t = window, delta, t
    gaps = []
    for (lo, hi), times in zip(windows, motion_times):
        gaps.append(round(max(np.diff([lo, *times, hi])), 3))
        if len(times) < 3:
            flags.append("Too few moving scenery frames")
    if not metrics or previous_t < events["resumed-end"] - 1:
        flags.append("Recording did not cover the ride")
    if blanks or missing_logo or flashes:
        flags.append("Inspect blank frames, header changes or one-frame scenery jumps")
    if any(gap > 1 for gap in gaps):
        flags.append("Inspect a moving-scene gap over one second")
    if samples:
        gallery([(f"{t:.2f} s", image) for t, image in samples], folder / "motion.jpg")
    (folder / "frames.csv").write_text("seconds,road_changed_fraction,logo_error,moving_window\n" + "\n".join(metrics))
    result = dict(frames=len(metrics), seconds=round(previous_t or 0, 2), bounds=bounds,
                  moving_frames=[len(a) for a in motion_times], longest_motion_gaps_s=gaps,
                  static_changed_fraction=stable, blank_times=blanks, missing_logo_times=missing_logo,
                  one_frame_jumps=flashes, flags=flags)
    (folder / "review.json").write_text(json.dumps(result, indent=2))
    print(folder.name, result["frames"], "frames;", flags, flush=True)
    return flags


if __name__ == "__main__":
    results = [inspect(Path(sys.argv[1]) / f"pass-{n}") for n in range(1, 4)]
    sys.exit(int(any(results)))
