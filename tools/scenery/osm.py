"""OpenStreetMap features along each course, through the Overpass API (ODbL).

Usage: python tools/scenery/osm.py [route ...]
Writes <cache>/osm/<route>-<n>.json, one response per stretch of road.
"""
import json
import sys
import time
import urllib.parse
import urllib.request

from common import CACHE, ROUTES, USER_AGENT, Track

ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://z.overpass-api.de/api/interpreter")
STRETCH = 6000.0

QUERY = """[out:json][timeout:170];
(
  way(around:30,{line})[highway];
  way(around:150,{line})[railway~"^(rail|light_rail|disused|abandoned)$"];
  way(around:60,{line})[waterway~"^(river|stream|canal|drain|ditch)$"];
  way(around:500,{line})[power~"^(line|minor_line)$"];
  way(around:250,{line})[landuse~"^(cemetery|farmyard|quarry|industrial|retail|commercial|residential|recreation_ground|religious)$"];
  way(around:250,{line})[leisure~"^(park|golf_course|stadium|pitch|nature_reserve|playground|sports_centre|track)$"];
  way(around:250,{line})[natural~"^(water|wetland)$"];
  way(around:200,{line})[amenity~"^(parking|school|university|college)$"];
)->.lines;
.lines out tags geom qt;
(
  nwr(around:400,{line})[man_made~"^(water_tower|silo|tower|mast|chimney|storage_tank|windmill|communications_tower)$"];
  nwr(around:250,{line})[amenity~"^(place_of_worship|fuel|fire_station|townhall|courthouse|library|grave_yard|restaurant|fast_food|cafe|bar|pub|bank|post_office|theatre|cinema|hospital|police|community_centre|fountain|clock)$"];
  nwr(around:160,{line})[building][name];
  nwr(around:160,{line})[building~"^(church|chapel|cathedral|barn|silo|farm_auxiliary|school|university|college|stadium|grandstand|industrial|warehouse|retail|commercial|supermarket|train_station|civic|public|government|dormitory|apartments|hotel|hangar|greenhouse|parking)$"];
  nwr(around:200,{line})[tourism];
  nwr(around:200,{line})[historic];
  nwr(around:200,{line})[shop];
  node(around:2500,{line})[place~"^(city|town|village|hamlet)$"];
  node(around:30,{line})[highway~"^(traffic_signals|stop|crossing)$"];
  node(around:30,{line})[railway~"^(level_crossing|crossing)$"];
  node(around:300,{line})[power=tower];
  relation(around:250,{line})[leisure~"^(park|nature_reserve|golf_course)$"];
  relation(around:120,{line})[natural=water];
)->.points;
.points out tags center qt;
"""


def stretches(track):
    count = max(1, round(track.length / STRETCH))
    for n in range(count):
        a, b = track.length * n / count, track.length * (n + 1) / count
        stations = [a + (b - a) * i / max(1, int((b - a) / 120)) for i in range(int((b - a) / 120) + 1)]
        coords = []
        for s in stations:
            x, y, _, _ = track.point(min(s, track.length - 0.01))
            lon, lat = track.to_lonlat(x, y)
            coords += [f"{lat:.5f}", f"{lon:.5f}"]
        yield n, ",".join(coords)


def ask(query):
    body = urllib.parse.urlencode({"data": query}).encode()
    for attempt in range(14):
        url = ENDPOINTS[attempt % len(ENDPOINTS)]
        try:
            request = urllib.request.Request(url, body, {"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=400) as src:
                answer = json.loads(src.read())
            if "elements" in answer and not answer.get("remark", "").startswith("runtime error"):
                return answer
            print("  remark:", answer.get("remark", "")[:120], file=sys.stderr)
        except Exception as error:  # busy mirrors answer with HTML or time out
            print(f"  {url.split('/')[2]}: {str(error)[:100]}", file=sys.stderr)
        time.sleep(10 + 6 * attempt)
    raise SystemExit("Overpass did not answer")


def main():
    folder = CACHE / "osm"
    folder.mkdir(parents=True, exist_ok=True)
    for slug in sys.argv[1:] or ROUTES:
        track = Track(slug)
        for n, line in stretches(track):
            dest = folder / f"{slug}-{n:02d}.json"
            if dest.exists():
                continue
            answer = ask(QUERY.replace("{line}", line))
            dest.write_text(json.dumps(answer))
            print(slug, n, len(answer["elements"]), file=sys.stderr)
            time.sleep(4)
    print("done", file=sys.stderr)


if __name__ == "__main__":
    main()
