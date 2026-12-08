"""Building footprints beside each course, from Microsoft Global ML Building Footprints (ODbL).

Usage: python tools/scenery/buildings.py            # downloads the tiles it needs
Writes <cache>/buildings/<route>.csv: one row per footprint and pass of the course.
"""
import csv
import gzip
import json
import math
import re
import sys
import urllib.request

from common import CACHE, ROUTES, USER_AGENT, Track

INDEX = "https://minedbuildings.z5.web.core.windows.net/global-buildings/dataset-links.csv"
REACH = 220.0
FIRST = re.compile(r'"coordinates":\s*\[\[\[(-?[\d.]+),\s*(-?[\d.]+)')


def quadkey(lat, lon, zoom=9):
    x = int((lon + 180) / 360 * 2 ** zoom)
    s = math.sin(math.radians(lat))
    y = int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * 2 ** zoom)
    return "".join(str(((x >> i) & 1) + 2 * ((y >> i) & 1)) for i in range(zoom - 1, -1, -1))


def fetch(url, dest):
    if not dest.exists():
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=300) as src:
            dest.with_suffix(".part").write_bytes(src.read())
        dest.with_suffix(".part").rename(dest)
    return dest


def shape(points):
    """Area, long side, short side and roundness of a footprint in metres."""
    n = len(points)
    area = perimeter = cx = cy = 0.0
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
        cross = ax * by - bx * ay
        area += cross
        cx += (ax + bx) * cross
        cy += (ay + by) * cross
        perimeter += math.hypot(bx - ax, by - ay)
    area /= 2
    if abs(area) < 1:
        return None
    cx, cy = cx / (6 * area), cy / (6 * area)
    area = abs(area)
    # Orient along the longest wall; the extents on that axis describe the building.
    (ax, ay), (bx, by) = max(zip(points, points[1:] + points[:1]),
                             key=lambda e: math.hypot(e[1][0] - e[0][0], e[1][1] - e[0][1]))
    run = math.hypot(bx - ax, by - ay)
    if run == 0:
        return None
    ux, uy = (bx - ax) / run, (by - ay) / run
    along = [(x - cx) * ux + (y - cy) * uy for x, y in points]
    across = [-(x - cx) * uy + (y - cy) * ux for x, y in points]
    dims = sorted((max(along) - min(along), max(across) - min(across)), reverse=True)
    return area, dims[0], dims[1], 4 * math.pi * area / perimeter ** 2, n, (cx, cy), (ux, uy)


def main():
    folder = CACHE / "buildings"
    folder.mkdir(parents=True, exist_ok=True)
    tracks = {slug: Track(slug) for slug in ROUTES}
    wanted = {}
    for slug, track in tracks.items():
        for lat, lon in zip(track.lat, track.lon):
            wanted.setdefault(quadkey(lat, lon), set()).add(slug)
    with fetch(INDEX, folder / "dataset-links.csv").open(newline="") as src:
        links = {r["QuadKey"]: r["Url"] for r in csv.DictReader(src) if r["Location"] == "UnitedStates"}
    out = {slug: [] for slug in ROUTES}
    for key, slugs in sorted(wanted.items()):
        tile = fetch(links[key], folder / f"{key}.csv.gz")
        boxes = {slug: tracks[slug].bbox(REACH + 80) for slug in slugs}
        kept = 0
        with gzip.open(tile, "rt") as src:
            for line in src:
                first = FIRST.search(line)
                if not first:
                    continue
                lon, lat = float(first.group(1)), float(first.group(2))
                for slug, (w, s, e, n) in boxes.items():
                    if not (w <= lon <= e and s <= lat <= n):
                        continue
                    track = tracks[slug]
                    if not track.near(*track.to_xy(lon, lat), REACH + 80):
                        continue
                    ring = json.loads(line)["geometry"]["coordinates"][0][:-1]
                    points = [track.to_xy(x, y) for x, y in ring]
                    described = shape(points)
                    if not described:
                        continue
                    area, long_side, short_side, round_, corners, (cx, cy), (ux, uy) = described
                    clon, clat = track.to_lonlat(cx, cy)
                    for station, offset, side in track.locate(clon, clat, REACH):
                        _, _, hx, hy = track.point(station)
                        # 1 when the long wall faces the road, 0 when the gable does.
                        broadside = abs(ux * hx + uy * hy)
                        edge = offset  # the nearest corner on this pass of the road
                        for x, y in points:
                            for corner in track.locate(*track.to_lonlat(x, y), REACH + 60):
                                if abs(corner[0] - station) < 200:
                                    edge = min(edge, corner[1])
                        out[slug].append((round(station), "left" if side < 0 else "right", round(edge),
                                          round(offset), round(area), round(long_side, 1), round(short_side, 1),
                                          round(round_, 2), corners, round(broadside, 2), round(clon, 6), round(clat, 6)))
                        kept += 1
        print(key, sorted(slugs), kept, file=sys.stderr)
    for slug, rows in out.items():
        with (folder / f"{slug}.csv").open("w", newline="") as dst:
            writer = csv.writer(dst, lineterminator="\n")
            writer.writerow(["station_m", "side", "edge_m", "centre_m", "area_m2", "long_m", "short_m",
                             "roundness", "corners", "broadside", "lon", "lat"])
            writer.writerows(sorted(set(rows)))
        print(slug, len(set(rows)))


if __name__ == "__main__":
    main()
