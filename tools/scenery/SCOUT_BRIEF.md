# Scouting a Spinlock course

Spinlock is a terminal cycling game. It draws real Indiana roads as chunky pixel art:
about 120 × 60 coloured blocks for the whole view. You are the location scout for the
pixel artist. Your job is to say **what a rider actually sees from the saddle** along one
stretch of one course, in a fixed JSON format, so the stretch can be drawn recognisably.

Think like a painter's scout, not a surveyor. What matters is silhouette, colour, rhythm
and order: red barn then white house then a wall of corn; a tunnel of trees on the climb;
a row of brick storefronts; a water tower over the town. Exact metres matter less than
getting the side of the road, the order of things and their colours right.

You were given three values with this brief: a **route**, a **range in metres**, and an
**output file**. Do only that range. Do not edit any file in the repository; the only file
you write is your output file.

## What you have

Everything is already on this machine. Run commands from `/home/pi/spinlock` with
`/tmp/spinlock-route-venv/bin/python`.

1. **Scouting sheets** – `/var/tmp/spinlock-route-sources/sheets/<route>/`. Each JPEG holds
   two straightened aerial strips (USGS NAIP, summer, leaves on). The road runs left to
   right through the middle of each strip. **The top half of a strip is always the rider's
   LEFT and the bottom half the rider's RIGHT**, whatever the compass direction. Ticks
   along the bottom give the distance from the start of the lap in km. Pink circles tagged
   `b12`, `b13`… are known building footprints. `index.json` in the same folder lists every
   sheet with its range and its buildings (position, side, setback from the road, area,
   and whether it is round, which usually means a grain bin). Open the sheets as images
   and look at them. Sheet files are named by their first metre, for example
   `nicotine-012000.jpg` covers 12 000–14 000 m.
   The pink circle marks a footprint's centre; where the drawn road and the yellow centre
   ticks disagree by a few metres, trust the road you can see.

2. **Close-ups** – when a sheet is not enough to tell what something is:
   `python tools/scenery/ribbon.py look <route> <metres> [--span 260] [--half 90] [--source esri|naip]`
   prints the path of a sharper strip centred on that distance. `esri` is winter imagery
   (bare trees, good for seeing buildings and roads under canopy); `naip` is summer.
   Use close-ups for farmsteads, town blocks, bridges, junctions and anything distinctive.
   Do not use them for plain open fields.

3. **Ground photographs** – `python tools/scenery/photos.py <route> <metres> [--radius 400]`
   lists geotagged Wikimedia Commons photos near that point and saves thumbnails you can
   open. Towns, campus, bridges and historic buildings are often covered; open farmland
   almost never is. One or two lookups per town or landmark is enough.

4. **The web** – you may search for a named place (a church, an elevator, a bridge, a
   park) to learn its colour and shape. Google Street View is not reachable from here and
   its terms forbid automated collection, so do not try it. Mapillary needs a token we do
   not have.

Do not spend effort where there is nothing to learn. A kilometre of open cropland with no
buildings needs one glance and one section entry.

## What to record

Write one JSON object to your output file:

```json
{
  "route": "nicotine",
  "from_m": 12000,
  "to_m": 22000,
  "scout": "your model name",
  "sections": [
    {
      "from_m": 12000, "to_m": 12650,
      "left":  {"cover": "crop",  "edge_m": 6,  "beyond": "open",  "note": ""},
      "right": {"cover": "woods", "edge_m": 4,  "beyond": "woods", "note": "bank drops to a creek"},
      "canopy": "partial",
      "road": {"surface": "chipseal", "width": "narrow", "centerline": "none", "edge_lines": false, "shoulder": "grass"},
      "poles": "left"
    }
  ],
  "features": [
    {"id": "b52", "at_m": 13470, "side": "left", "setback_m": 110, "kind": "pole_barn",
     "walls": "white", "roof": "white", "size": "large", "label": "",
     "note": "machine shed in a farmstead with b49-b54", "confidence": 0.8}
  ],
  "crossings": [
    {"at_m": 13630, "kind": "crossroad", "name": "N 725 W", "note": "route turns right here"}
  ],
  "signature": ["what a local would recognise this stretch by, in a few words", "…"],
  "sources": ["sheet nicotine-012000", "look 13470 esri", "https://commons.wikimedia.org/…"]
}
```

**sections** – consecutive, with no gaps, covering your whole range. Start a new section
wherever either roadside or the road itself changes character. Typical length is
150–1500 m; a town block may be 80 m, a plain may be 3 km.

- `cover` is what borders the road on that side, from this list only:
  `woods` (deep forest), `treeline` (a row or thin belt of trees with open land behind),
  `crop` (row-crop field; do not guess corn or soybean, that comes from crop data),
  `pasture` (fenced grass, livestock), `hay`, `lawn` (mown grass, large yards, parkland),
  `yards` (houses close together: a residential street), `shops` (storefronts built to the
  pavement), `campus`, `lot` (car park or bare paving), `industrial`, `water`, `marsh`,
  `scrub`, `golf`, `cemetery`.
- `edge_m` is how far from the road edge that cover begins (a field starting past a
  grass verge might be 5; a storefront wall 3; a wood behind a yard 40).
- `beyond` is what closes the view behind it: `woods`, `treeline`, `open` (flat to the
  horizon), `town`, `water`, `hill`.
- `canopy`: `tunnel` if tree crowns meet or nearly meet over the road, `partial` if trees
  overhang from one side or intermittently, `open` otherwise.
- `road`: `surface` is `asphalt`, `chipseal` (pale grey, coarse county-road surface),
  `concrete` or `gravel`; `width` is `path`, `narrow` (two cars pass carefully),
  `two-lane` or `wide`; `centerline` is `none`, `yellow` or `double-yellow`;
  `shoulder` is `none`, `grass`, `gravel`, `paved` or `curb`.
- `poles`: which side the utility poles run along, `left`, `right`, `both`, `none` or
  `unknown`. In the winter close-ups a pole line shows as a row of evenly spaced dots with
  thin shadows.

**features** – single things a rider would notice, in order of distance. Use the `b…` id
when the thing is a tagged footprint, and omit `id` otherwise. You do not need to list
every footprint: in a town, describe the street with a section and list only the
buildings that stand out; in the country, list every farmstead building within about
150 m, because each one is an event on an empty road.

- `kind`, from this list: `house`, `farmhouse`, `mobile_home`, `garage`, `barn`
  (traditional timber barn, gable or gambrel roof), `pole_barn` (low metal machine shed),
  `grain_bin` (round corrugated steel), `silo` (tall concrete or blue steel cylinder),
  `grain_elevator`, `church`, `school`, `store`, `gas_station`, `restaurant`, `warehouse`,
  `factory`, `water_tower`, `cell_tower`, `pylon`, `substation`, `turbine`, `cemetery`,
  `pond`, `bridge`, `rail_crossing`, `ballfield`, `playground`, `stadium`, `tower`,
  `courthouse`, `apartment`, `hall` (large institutional building), `greenhouse`, `shed`,
  `pool`, `sign`, `fence`, `lone_tree`, `orchard`, `truck` (a lorry, pickup or old farm truck
  standing on its own; say `dump truck` in the note when it is one), `vehicles` (a row of
  parked cars or trucks), `flagpole`, `other`.
- `walls` and `roof` are plain colour words as seen (`red`, `white`, `tan metal`,
  `grey shingle`, `green metal`, `rusty`). Leave them out rather than guess.
- `size` is `small`, `medium`, `large` or `huge`.
- `label` is a name a rider would read or know it by (`Triple XXX`, `Devon Theatre`,
  `St. Mary's`), otherwise empty.
- `confidence` from 0 to 1. Anything you know from memory rather than from an image you
  opened gets at most 0.5 and the word `memory` in its note.

**crossings** – junctions, crossroads, T-junctions (`t-left`, `t-right`), railway level
crossings (`rail`), creek or river crossings (`creek`, `river`), and any turn the route
itself makes (`turn-left`, `turn-right`). Give the road or water name if a map or sign
shows it.

**signature** – three to six short phrases a local rider would nod at.

## Rules

- Left and right are always relative to the direction of travel, which is left to right
  on every strip.
- Say what you saw. If the image is ambiguous, lower the confidence or leave the field out.
- Keep notes short. No prose report is needed; your final message should just give the
  output path, the number of sections and features, and anything you could not determine.
- Validate that your file parses as JSON before you finish.
