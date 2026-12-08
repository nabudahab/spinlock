"""Ground-level reference photographs near a point on a course, from Wikimedia Commons.

    python tools/scenery/photos.py <route> <metres> [--radius 400] [--limit 12]

Prints each photo's title, where it sits relative to the rider, its licence and a local
thumbnail to look at. The thumbnails are references for drawing; they are never bundled.
"""
import argparse
import json
import time
import urllib.parse
import urllib.request

from common import CACHE, USER_AGENT, Track

API = "https://commons.wikimedia.org/w/api.php?"


def get(url, binary=False):
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=60) as src:
                data = src.read()
            if binary:
                return data
            answer = json.loads(data)
            if "error" not in answer:
                return answer
        except Exception:
            pass
        time.sleep(3 + 3 * attempt)
    return b"" if binary else {}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("route")
    parser.add_argument("station", type=float)
    parser.add_argument("--radius", type=int, default=400)
    parser.add_argument("--limit", type=int, default=12)
    args = parser.parse_args()
    track = Track(args.route)
    x, y, _, _ = track.point(args.station)
    lon, lat = track.to_lonlat(x, y)
    query = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "geosearch", "ggscoord": f"{lat}|{lon}",
        "ggsradius": args.radius, "ggsnamespace": 6, "ggslimit": args.limit,
        "prop": "imageinfo|coordinates", "iiprop": "url|extmetadata", "iiurlwidth": 900})
    pages = get(API + query).get("query", {}).get("pages", {})
    folder = CACHE / "photos" / args.route
    folder.mkdir(parents=True, exist_ok=True)
    if not pages:
        print("No geotagged Commons photos here (or the service is busy).")
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        where = page.get("coordinates") or [{}]
        passes = track.locate(where[0].get("lon", lon), where[0].get("lat", lat), 600)
        nearest = min(passes, key=lambda h: abs(h[0] - args.station)) if passes else None
        thumb = folder / f"{page['pageid']}.jpg"
        if info.get("thumburl") and not thumb.exists():
            data = get(info["thumburl"], binary=True)
            if data:
                thumb.write_bytes(data)
        meta = info.get("extmetadata", {})
        print(page["title"])
        if nearest:
            print(f"  camera near {nearest[0]:.0f} m, {nearest[1]:.0f} m to the rider's "
                  f"{'left' if nearest[2] < 0 else 'right'}")
        print(f"  licence {meta.get('LicenseShortName', {}).get('value', '?')}, "
              f"taken {meta.get('DateTimeOriginal', {}).get('value', '?')[:40]}")
        print(f"  view {thumb if thumb.exists() else '(download failed)'}")
        print(f"  page {info.get('descriptionurl', '')}")


if __name__ == "__main__":
    main()
