# Roadside scenery

Every mapped course is drawn from bundled tables. Nothing is fetched while riding.

| File | One row per | Columns |
| --- | --- | --- |
| `data/roadsides.csv.gz` | place where the view changes | `route, start_m, left, right, canopy, road, poles, bridge, name` |
| `data/landmarks.csv.gz` | thing beside the road | `route, distance_m, side, kind, setback_m, size, walls, roof, label` |
| `data/plans.csv.gz` | piece of a ground plan (see [Ground plans](#ground-plans)) | `route, kind, a, b, c, d, e, style, label` |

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
name, for telling the rows apart; it is not shown on a ride.

A landmark has a distance along the lap, a side, a setback from the road edge in metres, and a
`kind` that picks its drawing in `native/engine/src/sprites.rs`. `walls` and `roof` are plain colour words
as a scout wrote them (`red brick`, `tan metal`, `grey shingle`); `colour` in `native/engine/src/color.rs` turns
them into paint. Junctions, railway crossings and creeks are landmarks with an empty side, and so
are interstates: `underpass` where the course bridges one (both carriageways and their traffic are
drawn below the deck) and `overhead` where one bridges the course.
A `label` says which place a row stands for, and picks the drawing of a landmark such as a courthouse or a
theatre. No names are shown on a ride, and town boards, park signs and creek markers are not drawn. A named building that stands in a row of
storefronts is drawn as part of the row, in its own colours. Storefront rows are one and two
storeys high unless within 1.5 km of a city centre, with shops on both sides for 400 m or more; only
near such a centre does a town on the horizon show a skyline of blocks, and elsewhere it is low
roofs among trees. A storefront row that starts, or starts again across a side street, shows the side
wall of its first building, shaded to contrast with the street front. On a slope each building keeps
its own floor and roof line, its wall runs down in darker courses to meet the pavement and its door
stands on the pavement, so a row steps up the hill.

## Ground plans

A roadside and a setback cannot describe a street a rider knows building by building, or a campus of
lawns, plazas and walks that meet at a fountain. Such a stretch is drawn from a ground plan instead.
On Late for Class the plan is the whole lap: State Street up Chauncey Hill to campus, Purdue's Memorial,
Centennial, Purdue and Stadium Malls, Northwestern Avenue, Wiggins Street, the old US 231 bridge, Third
Street past the courthouse in downtown Lafayette and the Columbia Street bridge. It begins and ends in the middle
of that bridge, 750 m before the start line. In a plan as long as the lap, what stands in its first 740 m
is also drawn past its end, so a rider sees on from one lap into the next.

A plan is laid out along a smooth centre line: off the malls it follows the course but leaves out its
small jogs from walk to street and back, since every kink in it would swing the ground far to either side
across the view. Every place in it is given as a station (metres
along the lap, as everywhere else) and metres to the right of that line; left is negative. The
rider does not have to keep to the line: the plan records how far right of it the rider is, so the
path can swerve round a fountain while the fountain's round basin stays round. The view is drawn
from a camera 12 m behind the rider on the rider's own line, so on a straight the rider is in the middle of it;
outside a plan the camera follows the middle of the road and the rider is to the right. In a bend the camera still
looks the way the line runs under it, so the rider is already round part of the bend, to its inside. On State Street that line is the separated bike
path beside the road. While a plan lasts,
the 3D view draws the ground and everything standing on it from the plan, and skips the landmarks,
roadside trees and poles of the other two tables. Those tables still give the far backdrop, the
plain views, so a plan's stretch keeps its roadside rows; give them
a cover that raises no wall of its own, such as `campus`.

Each row of `plans.csv.gz` has a `kind`. Lengths are in decimetres unless noted.

| `kind` | Columns | Meaning |
| --- | --- | --- |
| `plan` | `a` start, `b` end, `c` step | the stretch of the lap the plan covers (a negative start lies at the end of the lap), and the spacing of its `a` rows |
| `level` | `a` level, `b` step, `c` cell, `d` half | one copy of the ground: ride per row, width of a cell, and how far it reaches to each side |
| `a` | `a` row, `b` latitude ×10⁷, `c` longitude ×10⁷, `d` offset in cm | the centre line, and how far right of it the rider is there |
| `g0` to `g3` | `a` row, `style` runs | one row of ground at that level, from the far left to the far right |
| `w` | `a`, `b` one end (station, right), `c`, `d` the other end, `e` distance along the wall, `style`, `label` floor | a flat piece of outside wall, at most 6 m long; the elevation of its ground floor, and after a `/` how far the ground falls below that along the building |
| `m` | `a`, `b` one end (station, right), `c`, `d` the other end, `e` width, all in cm, `style` | paint on the road: `yellow` or `white`, then `solid`, `double`, `dash`, `zebra` (bars along the ride) or `ladder` (bars across it) |
| `t` | `a` station, `b` right, `c` seed, `d` size %, `style` kind | a tree: `oak`, `maple`, `street`, `pine` or `bush` |
| `p` | `a` station, `b` right, `c` variant, `d` size %, `style` painter, `label` caption | a thing drawn by a painter from `native/engine/src/sprites.rs`, or `gateway`; the caption is not shown |
| `n` | `a` station, `b` right, `c` height, `label` | where a building's name belongs; not drawn |

A ground row is written as runs of one letter and a count of cells, such as `g84c6g38`. The letters
are `c` concrete walk, `a` asphalt, `g` grass, `p` tan pavers, `k` brick pavers, `b` concrete bike
path, `d` asphalt bike lane, `m` mulch, `f` flower bed, `w` water, `x` under a building, `h`
shrubs, `y` yellow line, `j` joint in the paving, `e` the floor of a fountain, `r` road and `u` kerb. There are four
copies of the ground, each coarser and wider than the last. A row of pixels near the rider covers a
few centimetres of ground and reads the finest copy. A row near the horizon covers tens of metres
and reads the coarsest, where every cell holds whatever covers most of its ground. The renderer blends
neighbouring copies as the ground covered by a row grows through 1, 4 and 16 metres. In every
copy but the finest, joints and painted lines count as the surface they lie on, a cell takes what most
of the cells around it hold, and a run one cell or one row long joins its neighbour; in the two
coarsest, kerbs count as the walk beside them and flower beds as lawn, so the distance reads as a few calm blocks. An edge that two rows in turn both have slides
from its place in the first to its place in the second (by up to 8 m, so an edge that crosses the
ride at a slant near the rider is one straight line), and the finest copy's edges are averaged along
the ride, never squeezing a run below half its width, so a kerb that crosses the plan at a slant
keeps straight sides and stays unbroken.

Asphalt and paving use square blocks anchored to the ground. A block measures 1.2 m across on asphalt
and 1.5 m on concrete walks and bike paths. As a block shrinks to a fraction of a pixel in either direction,
its colour blends into the surface. Flecks in flower beds, mulch and shrubs stay in place and fade the same
way. A dash on the road contributes the fraction of each row that it covers.

Each tree, hedge, fence, railing, field of corn and edge of a wood has a fixed picture in square cells
(`native/engine/src/texture.rs`). Each pixel averages the colours and transparency of the cells it
overlaps, weighted by area. This leaves the interiors of large blocks sharp and lets an edge slide
across a pixel. Thin rails and posts get extra contrast. A tree keeps the same sunlit side as the rider
passes it. Trees fade in over the last 12% of the sight line and continue past the rider towards the
camera, giving overhanging branches time to leave the frame.

The renderer follows the road and its scenery for 720 m, including the start of the next lap. The grade and
bends determine how much road is visible. Haze grows with distance from the rider, leaving nearby trees and
buildings in full colour. Tall landmarks such as turbines and water towers can appear up to 2.6 km away.

A wall's `style` is `material/roof/storeys/front/accent`; the last two may be left out. The material
is `brick`, `limestone` or six hex digits, the roof `tile`, `slate` or `flat`, and the accent the
colour of trim, awning or balconies. The `front` picks the drawing in
`native/engine/src/facades.rs`: `hall` (a window to every bay and storey), `shop`, `awning`,
`flats` (over a glass ground floor), `house`, `garage`, `glass`, `slits`, `stripes`, `bank`,
`church`, `canopy` (one brick storey with a sloping metal awning under a high parapet, as at the University Book
Store), `arcade` (a ground floor of arches in the accent colour), `panels` (tall bands of body and accent),
`split` (body colour below, accent above), `veranda` (shops behind a railing over a brick storey) or `columns` (tall windows between
pale columns). A `hall` in dark
walls with a pale accent has strips of stone up it. Low walls have a material and no more: a `hedge` is a clipped hedge or the edge of a
bed of shrubs, a `parapet` the edge of a bridge or a garden wall, a `truss` the steel side of the John T. Myers
footbridge, a `railing` a black fence and a `mosaic` State Street's railing with coloured glass along its top. Each building keeps one level
floor across its width (a long building on a steep slope steps at a few deliberate terraces, each showing its side wall above the one below).
Hills are drawn steeper than life, so on a steep street a building leans with the slope just enough to show no more than 1.6 m of footing; below
the ground floor, its own wall material runs down in darker whole courses to the pavement while
doors meet the pavement directly. Facades blend from individual blocks and courses to
simpler window patterns as their projected width and height shrink. Each row samples the wall at
its true height. Each face has its own shade based on its orientation, keeping corners distinct. Each column of a wall is cut off where the ground at its own distance hides it,
so the foot of a wall follows the pavement in one line. The two ends of a piece are given in order with the outside of the wall on
the right, so the renderer can leave out the pieces that face away from the rider.

`data/plans.csv.gz` is prebuilt offline by `tools/scenery/plan.py` and bundled in the repository.
The generator needs `Pillow` and has `fetch`, `build`, and `preview` subcommands. The centre
line, the rider's line and a few hand-measured facts (how wide the
walks at the fountain are, which cross walks are brick, where the Gateway arch stands) are written
at the top of the script as `PLANS`. On the bike paths and promenades listed there as `lanes` the
rider's line is then moved onto the right-hand side of the path as the map draws it, where people
riding it keep. The looks of buildings people know, such as Triple XXX, Harry's and
Von's, Rawls and Krannert, are in `BUILDINGS` and `STYLES`, drawn after photographs where there are any (on Wikimedia
Commons, the businesses' own pages and local news). `annexes` adds parts of buildings with a style of their own, such as
the glass tower of Rawls Hall. Buildings OpenStreetMap lacks come from Microsoft's building footprints, with their
heights. Everything else comes from OpenStreetMap: buildings with their
storeys, streets with their lanes, crossings and signals, car parks, footways and their surfaces, bike paths, lawns, beds, hedges, water, and every mapped
tree, lamp, bench, bike rack, planter, flagpole, fountain and statue. Ground the map says nothing
about is lawn where the near-infrared band of the USGS NAIP aerial shows plants, and paving
elsewhere; broad paving away from the streets and the malls is taken for a parking lot or yard and is asphalt. The aerial cannot tell asphalt from concrete here (streets and walks are equally pale in
it) and a tree crown over a walk looks like lawn, so that ground is cleaned into plain shapes: the
plants are smoothed into lawns no narrower than 2.5 m and no smaller than 25 m², with no smaller gaps
or holes; blank paving in a notch of a street or car park up to 3 m deep, or within 5 m of the edge
of a junction's widest street, becomes part of it; an island of paving up to 100 m² with only street
round it is street; and a strip of blank paving narrower than 1.25 m goes to the street or lawn
beside it. Mapped shapes are never changed. A street then gets one kerb of even width, 0.5 m, wherever
it meets anything but other asphalt or a crossing. Where the middle of a bike path runs over a street
the path is a crossing: street surface between dashed white edges, with no kerb across it for a
metre either side.

A bridge carries its streets and walks over the water and streets below on a deck with a parapet along
each edge. Woods have a tree every 7 m or so, up to 60 m from the ride. A traffic signal mapped in the middle of a street
stands on the nearest corner.

Road paint follows each street's lanes. A line stops 1 m short of the carriageway of any street that
meets or crosses it, leaves out any stretch that is not on the road, and a stretch left shorter than
12 m is not painted. Walls and things that no rider on the plan could see past the buildings are left out.
The map gives no size or species for a tree, so each tree's size is read from the aerial: a shadow
is as long as the tree is tall, and the distance from the trunk to the tip of its shadow tells a
sapling from an old oak. A tree whose shadow cannot be made out takes after the trees around it,
and a trunk the map puts on paving is moved to the nearest bed or lawn. A tree close to the rider's line keeps
a crown small enough not to cover the view. `preview` draws the
straightened plan with the rider's line on it and reports any place where that line leaves the
paving.

A course file can wander where a route planner hopped between parallel walks. The plan follows the
ground, so its centre line can be shorter than the stretch of lap it stands for; stations are
then spread evenly between the places where the two are pinned together.

## How the tables are built

`tools/scenery` rebuilds the roadside and landmark tables from open data plus notes from scouts. Raw downloads go to a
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
pixel art placed by rule. Inside a ground plan the walks, lawns, beds, walls, trees and furniture
stand where the map has them, and trees are sized from their shadows; window bays, the
colours of buildings not listed in `STYLES`, parked cars, the look of
each kind of paving and the kind of each tree are art. Sizes are exaggerated and distant setbacks compressed so that a
farmstead 100 m back still reads on a 120-column terminal; tall landmarks are shortened to keep
their tops on screen.

## Attribution

- Land cover: contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover,
  CC BY 4.0. [WorldCover 2021 v200](https://doi.org/10.5281/zenodo.7254221)
- Crops: USDA National Agricultural Statistics Service Cropland Data Layer, 2024, public domain.
  [CropScape](https://nassgeodata.gmu.edu/CropScape/)
- Buildings: Microsoft Global ML Building Footprints, ODbL.
  [GlobalMLBuildingFootprints](https://github.com/microsoft/GlobalMLBuildingFootprints)
- Roads, names, bridges, railways, water and places, and the mapped shapes in a ground plan: ©
  OpenStreetMap contributors, ODbL. [Attribution and licence](https://www.openstreetmap.org/copyright)
- Wind turbines: U.S. Wind Turbine Database, USGS, LBNL and ACP.
  [USWTDB](https://energy.usgs.gov/uswtdb/)
- Scouting imagery (not bundled): USGS National Agriculture Imagery Program, public domain;
  Esri World Imagery for winter close-ups; photographs on Wikimedia Commons under their own
  licences. Only short descriptions derived from them are stored.

The bundled tables are a simplified derivative of these sources and are offered under the same
terms where those terms require it (ODbL for the parts derived from OpenStreetMap and the
building footprints).
