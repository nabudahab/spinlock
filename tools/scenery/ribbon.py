"""Straightened aerial ribbons of a course, for scouting what a rider passes.

The road runs left to right through the middle of every strip, so the top half is
always the rider's left and the bottom half the rider's right.

    python tools/scenery/ribbon.py sheets <route>         # every scouting sheet for a course
    python tools/scenery/ribbon.py look <route> <metres>  # a close-up around one station

Imagery: USGS NAIP (public domain) by default, or Esri World Imagery with --source esri
(reference only; never redistributed). Needs Pillow and numpy.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import time
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from common import CACHE, EARTH, USER_AGENT, Track

SOURCES = {
    "naip": "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage"
            "?bbox={box}&bboxSR=3857&imageSR=3857&size={w},{h}&format=jpg&f=image",
    "esri": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export"
            "?bbox={box}&bboxSR=3857&imageSR=3857&size={w},{h}&format=jpg&f=image",
}
URBAN = {"late-for-class"}
MERCATOR = 6378137.0


def aerial(box, w, h, source):
    """One aerial image, cached; a busy server is retried and then the other source is used."""
    last = None
    for name in [source] + [other for other in SOURCES if other != source]:
        url = SOURCES[name].format(box=",".join(f"{v:.2f}" for v in box), w=w, h=h)
        dest = CACHE / "aerial" / name / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".jpg")
        if dest.exists():
            try:
                with Image.open(dest) as cached:
                    return np.asarray(cached.convert("RGB"))
            except OSError:
                pass  # A partial download can be replaced by a fresh image.
        for attempt in range(5):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(request, timeout=120) as src:
                    data = src.read()
                with Image.open(io.BytesIO(data)) as photo:
                    pixels = np.asarray(photo.convert("RGB"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                return pixels
            except Exception as error:
                last = error
                time.sleep(3 + 4 * attempt)
    raise last


def strip(track, start, length, half, mpp, source):
    """Aerial imagery resampled so the road is a straight horizontal line."""
    cols = max(2, round(length / mpp))
    stations = start + np.arange(cols) * mpp
    road = np.array([track.point(min(max(s, 0.0), track.length - 0.01)) for s in stations])
    offsets = (np.arange(round(2 * half / mpp)) + 0.5) * mpp - half  # negative is the rider's left
    x = road[None, :, 0] + offsets[:, None] * road[None, :, 3]
    y = road[None, :, 1] - offsets[:, None] * road[None, :, 2]
    lon, lat = track.lon0 + x / track.kx, track.lat0 + y / EARTH
    # Ask for square Web Mercator pixels; the servers pad any other shape of request.
    mx = MERCATOR * np.radians(lon)
    my = MERCATOR * np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))
    res = mpp / math.cos(math.radians(track.lat0))
    west, south = mx.min() - 4 * res, my.min() - 4 * res
    w = min(4000, math.ceil((mx.max() - west) / res) + 4)
    h = min(4000, math.ceil((my.max() - south) / res) + 4)
    box = (west, south, west + w * res, south + h * res)
    source_px = aerial(box, w, h, source)
    px = np.clip(((mx - west) / res).astype(int), 0, w - 1)
    py = np.clip(((box[3] - my) / res).astype(int), 0, h - 1)
    return Image.fromarray(source_px[py, px])


def footprints(slug):
    path = CACHE / "buildings" / f"{slug}.csv"
    if not path.exists():
        return []
    with path.open(newline="") as src:
        return [dict(row, id=n) for n, row in enumerate(csv.DictReader(src))]


def annotate(image, track, start, length, half, mpp, marks, title):
    font = ImageFont.load_default(size=15)
    small = ImageFont.load_default(size=12)
    band = 26
    sheet = Image.new("RGB", (image.width, image.height + 2 * band), (16, 16, 16))
    sheet.paste(image, (0, band))
    draw = ImageDraw.Draw(sheet)
    draw.text((6, 4), title, fill=(255, 255, 255), font=font)
    mid = band + image.height // 2
    first = int(-(-start // 100)) * 100
    for station in range(first, int(start + length) + 1, 100):
        x = (station - start) / mpp
        draw.line([(x, band + image.height), (x, band + image.height + 7)], fill=(255, 255, 255))
        draw.line([(x, mid - 5), (x, mid + 5)], fill=(255, 235, 60), width=2)
        draw.text((x + 3, band + image.height + 8), f"{station / 1000:.1f} km", fill=(255, 255, 255), font=small)
    draw.text((6, band + 4), "LEFT of rider", fill=(255, 235, 60), font=font, stroke_width=2, stroke_fill=(0, 0, 0))
    draw.text((6, band + image.height - 22), "RIGHT of rider", fill=(255, 235, 60), font=font,
              stroke_width=2, stroke_fill=(0, 0, 0))
    listed = []
    for mark in marks:
        station, offset = float(mark["station_m"]), float(mark["centre_m"])
        if not (start <= station < start + length and offset < half - 4):
            continue
        x = (station - start) / mpp
        y = mid + (-offset if mark["side"] == "left" else offset) / mpp
        r = max(5, min(16, float(mark["long_m"]) / mpp / 2 + 3))
        draw.ellipse([x - r, y - r, x + r, y + r], outline=(255, 70, 220), width=1)
        draw.text((x + r + 1, y - 8), f"b{mark['id']}", fill=(255, 255, 255), font=small,
                  stroke_width=2, stroke_fill=(0, 0, 0))
        listed.append({"id": f"b{mark['id']}", "at_m": round(station), "side": mark["side"],
                       "setback_m": int(mark["edge_m"]), "area_m2": int(mark["area_m2"]),
                       "round": float(mark["roundness"]) > 0.86 and int(mark["corners"]) >= 8})
    return sheet, listed


def sheets(slug, source):
    track = Track(slug)
    urban = slug in URBAN
    row_len, half, mpp = (500.0, 80.0, 0.3) if urban else (1000.0, 140.0, 0.6)
    marks = [m for m in footprints(slug) if float(m["area_m2"]) >= (260 if urban else 40)]
    folder = CACHE / "sheets" / slug
    folder.mkdir(parents=True, exist_ok=True)
    index = []
    rows = int(-(-track.length // row_len))
    for n in range(0, rows, 2):
        parts, listed = [], []
        for start in (n * row_len, (n + 1) * row_len):
            if start >= track.length:
                continue
            length = min(row_len, track.length - start)
            image = strip(track, start, length, half, mpp, source)
            title = (f"{slug}  km {start / 1000:.1f} to {(start + length) / 1000:.1f}   "
                     f"travel direction: left to right   top half = rider's LEFT, bottom half = rider's RIGHT")
            part, found = annotate(image, track, start, length, half, mpp, marks, title)
            parts.append(part)
            listed += found
        sheet = Image.new("RGB", (max(p.width for p in parts), sum(p.height for p in parts) + 6 * (len(parts) - 1)),
                          (16, 16, 16))
        top = 0
        for part in parts:
            sheet.paste(part, (0, top))
            top += part.height + 6
        name = f"{slug}-{round(n * row_len):06d}.jpg"
        sheet.save(folder / name, quality=88)
        index.append({"sheet": str(folder / name), "from_m": round(n * row_len),
                      "to_m": round(min(track.length, (n + 2) * row_len)), "buildings": listed})
        print(name, len(listed), flush=True)
    (folder / "index.json").write_text(json.dumps(index, indent=1))


def look(slug, station, span, half, source, mpp):
    track = Track(slug)
    start = max(0.0, station - span / 2)
    actual_span = min(span, track.length - start)
    image = strip(track, start, actual_span, half, mpp, source)
    marks = [m for m in footprints(slug) if float(m["area_m2"]) >= 25]
    title = f"{slug} close-up, {source}, km {start / 1000:.2f} to {(start + actual_span) / 1000:.2f}; top = rider's LEFT"
    sheet, _ = annotate(image, track, start, actual_span, half, mpp, marks, title)
    dest = CACHE / "looks" / f"{slug}-{round(station):06d}-{source}-{round(actual_span)}.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest, quality=90)
    print(dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("sheets")
    make.add_argument("route")
    make.add_argument("--source", default="naip", choices=SOURCES)
    close = sub.add_parser("look")
    close.add_argument("route")
    close.add_argument("station", type=float, help="metres from the start of the lap")
    close.add_argument("--span", type=float, default=260.0, help="metres of road shown")
    close.add_argument("--half", type=float, default=90.0, help="metres shown to each side")
    close.add_argument("--source", default="esri", choices=SOURCES)
    close.add_argument("--mpp", type=float, default=0.25, help="metres per pixel")
    args = parser.parse_args()
    if args.command == "sheets":
        sheets(args.route, args.source)
    else:
        look(args.route, args.station, args.span, args.half, args.source, args.mpp)


if __name__ == "__main__":
    main()
