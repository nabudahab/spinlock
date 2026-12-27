# Roadside scenery

Every mapped course is drawn from two bundled tables. Nothing is fetched while riding.

| File | One row per | Columns |
| --- | --- | --- |
| `spinlock/data/roadsides.csv.gz` | place where the view changes | `route, start_m, left, right, canopy, road, poles, bridge, name` |
| `spinlock/data/landmarks.csv.gz` | thing beside the road | `route, distance_m, side, kind, setback_m, size, walls, roof, label` |

A roadside is written `cover/beyond/edge/trees`, for example `corn/open/5/line`:

- `cover` is what borders the road: `corn`, `soy`, `wheat`, `hay`, `pasture`, `meadow`, `lawn`,
  `golf`, `cemetery`, `scrub`, `marsh`, `woods`, `water`, `yards`, `shops`, `campus`, `lot` or
  `industrial`.
- `beyond` is what closes the view behind it: `open`, `treeline`, `woods`, `hill`, `town` or `water`.
- `edge` is the width of the verge in metres, and `trees` is `line` where a row of trees stands
  along the road.

`canopy` is `open`, `partial` or `tunnel`. `road` is `path`, `lane` (unmarked chipseal), `road`
(asphalt with a centre line), `highway`, `street` or `avenue` (kerbs and pavements) or `brick`
(a brick-paved street). `poles` says which side the utility poles run on. `name` is the road's
name, shown in the profile bar.

A landmark has a distance along the lap, a side, a setback from the road edge in metres, and a
`kind` that picks its drawing in `spinlock/sprites.py`. `walls` and `roof` are plain colour words
as a scout wrote them (`red brick`, `tan metal`, `grey shingle`); `spinlock.sprites.colour` turns
them into paint. Junctions, railway crossings and creeks are landmarks with an empty side, and so
are interstates: `underpass` where the course bridges one (both carriageways and their traffic are
drawn below the deck) and `overhead` where one bridges the course.
A `label` is drawn as a caption when the rider is close: street-name blades, town boards, creek
markers and the names of buildings a local would know. A named building that stands in a row of
storefronts is drawn as part of the row, in its own colours. Storefront rows are one and two
storeys high unless the course has a city centre, with shops on both sides for 400 m or more; only
such a course shows a skyline of blocks over the fields, and elsewhere a town on the horizon is roofs
among trees. A storefront row that starts, or starts again across a side street, shows the side wall
of its first building.

## How the tables are built

`tools/scenery` rebuilds both tables from open data plus notes from scouts. Raw downloads go to a
cache outside the repository (`/var/tmp/spinlock-route-sources`, or `$SPINLOCK_SCENERY_CACHE`).
The scripts need `numpy`, `rasterio`, `pyproj` and `Pillow`, which the game itself does not.

| Step | Script | Source | Gives |
| --- | --- | --- | --- |
| 1 | `landcover.py` | ESA WorldCover 2021 (10 m) and USDA Cropland Data Layer 2024 (30 m) | cover at ten distances from 9 to 170 m on each side, every 25 m of road; which fields are corn, soybean, wheat or hay |
| 2 | `buildings.py` | Microsoft Global ML Building Footprints | side, setback, area, long and short sides and roundness of every building whose centre lies within 220 m |
| 3 | `osm.py` | OpenStreetMap via Overpass | road class and name, bridges, junctions, railways, creeks, named places and points of interest |
| 4 | `ribbon.py sheets` | USGS NAIP aerial imagery | scouting sheets: the road straightened so it always runs left to right, with the rider's left on top, a kilometre scale and every footprint tagged |
| 5 | scouts | the sheets, close-ups (`ribbon.py look`), geotagged Wikimedia Commons photographs (`photos.py`) | what a rider sees: storefront rows, canopy, fences, barn and roof colours, road surface, pole side, names |
| 6 | `build.py` | all of the above, plus the U.S. Wind Turbine Database | the two tables |

`build.py` classifies each 25 m station from the land cover, folds runs shorter than 75 m into
their neighbours, settles one crop and one verge width per field, reads the road under each
station from OpenStreetMap, and turns footprints
into buildings: round footprints are grain bins, small ones sheds, long low ones machine sheds,
squarer ones beside a farmhouse barns, and close-packed ones a street of houses. Scout notes are
applied last and overrule the maps wherever a scout looked, and the seams they leave are steadied
again. A sighting such as "cluster of five silver grain bins" becomes five bins in two staggered rows.

A place is named once. When the map and a scout name the same thing a few metres or a block apart,
in slightly different words ("Independent Order of Odd Fellows Cemetery", "Odd Fellows Cemetery"),
the copy nearest the road keeps the shorter name; a park's sign gives way to the park, and a scout's
"Welcome to X" board to the town board for X. No junction or bridge is kept right at an interstate
crossing, since there one road always bridges the other.

### Scouts

A scout is a model that can open images, working to `tools/scenery/SCOUT_BRIEF.md`. It is given
one course and a range of metres, and writes one JSON file of sections, features, crossings and
sources into `<cache>/scouts/`. Because the sheets are straightened, a scout never has to work
out which way the rider is facing: the top half of every strip is the rider's left.

`build.py` reads every scout file for a course. Where two scouts covered the same stretch, the
files whose name contains `hydrogen` are applied last, so the more detailed report decides and
the other fills gaps. Within each group a narrow pass is applied after a broad one: a scout sent
to one town looked harder at it than a scout sent along twenty kilometres. A hand-checked pass
over one place is written the same way: Max on Advanced (`advanced-003850-opus.json`) was checked
on the 4 px/m close-ups, which turned several "sheds" back into houses and added what no map
holds: the row of old cars in the trees, and the town's landmark, the early-sixties GMC dump truck
kept as yard art with its flag in the corner lawn of 2002 S 600 W at the crossroads. The truck was
drawn from a street-level screenshot the user supplied and placed by the address's coordinates.
Vehicles a scout sees are drawn as `truck` (one lorry, pickup or farm truck standing on its own),
`dump_truck`, or `vehicles` (a row of parked cars or trucks); cars in a car park or on a street are
not listed. A `flagpole` flies the Stars and Stripes.

Scouts did not use Google Street View: it needs a key and its terms forbid automated collection.
Ground-level detail therefore comes from aerial imagery, Commons photographs and what is written
about a place, and is thinnest on empty county roads, where a scout can see that a barn is red
but not what is painted on it.

## What is drawn from data and what is art

Positions, sides, setbacks, building footprints, land cover, crop type, road names, bridges,
junctions and turbine sites come from the sources above. Wall and roof colours come from scouts
where they looked and are otherwise picked from typical Indiana colours, the same every build.
Individual trees, crop rows, storefront details, parked cars, cattle and hay bales are original
pixel art placed by rule. Sizes are exaggerated and distant setbacks compressed so that a
farmstead 100 m back still reads on a 120-column terminal; tall landmarks are shortened to keep
their tops on screen.

## Attribution

- Land cover: contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover,
  CC BY 4.0. [WorldCover 2021 v200](https://doi.org/10.5281/zenodo.7254221)
- Crops: USDA National Agricultural Statistics Service Cropland Data Layer, 2024, public domain.
  [CropScape](https://nassgeodata.gmu.edu/CropScape/)
- Buildings: Microsoft Global ML Building Footprints, ODbL.
  [GlobalMLBuildingFootprints](https://github.com/microsoft/GlobalMLBuildingFootprints)
- Roads, names, bridges, railways, water and places: © OpenStreetMap contributors, ODbL.
  [Attribution and licence](https://www.openstreetmap.org/copyright)
- Wind turbines: U.S. Wind Turbine Database, USGS, LBNL and ACP.
  [USWTDB](https://energy.usgs.gov/uswtdb/)
- Scouting imagery (not bundled): USGS National Agriculture Imagery Program, public domain;
  Esri World Imagery for winter close-ups; photographs on Wikimedia Commons under their own
  licences. Only short descriptions derived from them are stored.

The bundled tables are a simplified derivative of these sources and are offered under the same
terms where those terms require it (ODbL for the parts derived from OpenStreetMap and the
building footprints).
