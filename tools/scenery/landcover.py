"""Cross-sections of land cover and crops beside each course.

Usage: python tools/scenery/landcover.py [route ...]
Needs rasterio. Reads ESA WorldCover 2021 tiles (CC BY 4.0) from the cache and fetches
USDA Cropland Data Layer clips (public domain) through CropScape.
Writes <cache>/cover/<route>.csv with one row per station and side.
"""
import csv
import re
import sys
import urllib.request

import rasterio
from rasterio.warp import transform

from common import CACHE, ROUTES, USER_AGENT, Track

OFFSETS = (9, 16, 24, 34, 46, 60, 80, 105, 135, 170)
STEP = 25.0
CDL_YEAR = 2024
WORLDCOVER = {10: "T", 20: "s", 30: "g", 40: "c", 50: "b", 60: "g", 80: "w", 90: "m", 95: "m"}
# Cropland Data Layer classes reduced to what a rider can tell apart.
CDL = {1: "corn", 5: "soy", 24: "wheat", 26: "wheat", 27: "wheat", 36: "hay", 37: "hay", 176: "pasture",
       61: "fallow", 111: "water", 121: "open", 122: "low", 123: "medium", 124: "dense", 131: "bare",
       141: "forest", 142: "forest", 143: "forest", 152: "shrub", 190: "wetwood", 195: "marsh"}
SERVICE = "https://nassgeodata.gmu.edu/axis2/services/CDLService/GetCDLFile?year={year}&bbox={box}"


def read(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=300) as src:
        return src.read()


def cdl_clip(track):
    dest = CACHE / "cdl" / f"{track.slug}-{CDL_YEAR}.tif"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        w, s, e, n = track.bbox(400)
        xs, ys = transform("EPSG:4326", "EPSG:5070", [w, e], [s, n])
        box = ",".join(f"{v:.0f}" for v in (xs[0], ys[0], xs[1], ys[1]))
        reply = read(SERVICE.format(year=CDL_YEAR, box=box)).decode()
        match = re.search(r"<returnURL>(.*?)</returnURL>", reply)
        if not match:
            raise RuntimeError(f"CropScape did not return a download URL: {reply[:200]}")
        dest.write_bytes(read(match.group(1)))
    return rasterio.open(dest)


def main():
    folder = CACHE / "cover"
    folder.mkdir(parents=True, exist_ok=True)
    tiles = [rasterio.open(CACHE / f"{name}.tif") for name in ("N39W090", "N39W087")]
    for slug in sys.argv[1:] or ROUTES:
        track = Track(slug)
        crops = cdl_clip(track)
        count = round(track.length / STEP)
        keys, lonlat = [], []
        for i in range(count):
            station = (i + 0.5) * track.length / count
            for side in (-1, 1):
                for offset in OFFSETS:
                    keys.append((i, side))
                    lonlat.append(track.offset_point(station, side, offset))
        cover = [None] * len(lonlat)
        for tile in tiles:
            picks = [n for n, (lon, lat) in enumerate(lonlat)
                     if tile.bounds.left <= lon < tile.bounds.right and tile.bounds.bottom <= lat < tile.bounds.top]
            for n, value in zip(picks, tile.sample([lonlat[n] for n in picks])):
                cover[n] = WORLDCOVER.get(int(value[0]), "g")
        xs, ys = transform("EPSG:4326", "EPSG:5070", [p[0] for p in lonlat], [p[1] for p in lonlat])
        crop = [CDL.get(int(v[0]), "other") for v in crops.sample(list(zip(xs, ys)))]
        with (folder / f"{slug}.csv").open("w", newline="") as dst:
            writer = csv.writer(dst, lineterminator="\n")
            writer.writerow(["station_m", "side", "worldcover", *[f"crop_{o}" for o in OFFSETS]])
            width = len(OFFSETS)
            for n in range(0, len(keys), width):
                i, side = keys[n]
                writer.writerow([round((i + 0.5) * track.length / count), "left" if side < 0 else "right",
                                 "".join(c or "g" for c in cover[n:n + width]), *crop[n:n + width]])
        print(slug, count, file=sys.stderr)


if __name__ == "__main__":
    main()
