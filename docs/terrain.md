# Virtual route and cycling physics

## Kerber Hill, West Lafayette

The bundled Kerber circuit follows the real Division Road climb and the nearby
Kerber Road / North 725 West loop, in the ascent direction used for Purdue's
2024 road race.

- [Purdue Cycling Club 2024 Technical Guide, pp. 6–7](https://static1.squarespace.com/static/575b7b93c6fc08a912726ad7/t/6606df785b01584533c08f60/1711726459384/2024_PCC_TechGuide_v2-0_03-29-2024.pdf)
  describes a roughly four-mile lap and about 195 ft of elevation gain,
  finishing atop Kerber Hill after climbing Division Road.
- [Purdue Cycling Club 2026 Technical Guide, pp. 7–8](https://static1.squarespace.com/static/575b7b93c6fc08a912726ad7/t/69d9328b36760b71f99b43cd/1775841931999/2026%2BPCC%2BTech%2BGuide%2B2.0.pdf)
  confirms the same roads and the opposite race direction in 2026.
- [2026 road race route](https://ridewithgps.com/routes/54364293) — Purdue's
  linked course, with geometry and elevation available in the public
  [route JSON](https://ridewithgps.com/routes/54364293.json). The loop in this
  app reverses that route's northern portion, dropping the longer Wabash
  River loop between the two visits to the Division Road / North 725 West
  junction (published distances 4398.9 and 17911.8 m).

The result is a 6.52 km (4.05 mi) repeating loop with about 69 m (227 ft) of
gain from the raw source elevations. The app starts at the Division Road
junction so the climb comes early. The climb rises from about 159 m near
the valley to 206 m over 1.63 km including the easier lower approach; its
steepest sampled stretch is about 9%. Coordinates and elevation are linearly
interpolated, duplicated course points are removed, and the two nearly
identical endpoints at the original race start are unified. The grade is
an approximation from the sampled track elevations, not a survey, and the
total climb differs from the 2024 Strava estimate because of source elevation
sampling and processing. This is not an exact Strava segment-boundary match.

The terrain is bundled as offline gzip-compressed CSV tables; no live network access is needed.
It is meant for indoor training, not real-world navigation.

## Indiana courses

The five additional tracks use the ordered longitude, latitude and elevation triples in the public Strava route embeds. Distances accumulate along the track in metres. The game sums positive elevation changes in the bundled profile, so its ascent can differ from Strava’s smoothed figure.

| In Spinlock | Strava source | Course boundary |
| --- | --- | --- |
| Nicotine | [Attica](https://strava-embeds.com/route/3565193169081877366) | The two passes through Division Road and South 700 West meet at 40.41650, −87.03620. The lap follows the planner track from 9.71 to 67.71 km in its original direction. |
| Urban Sprawl | [Downtown Loop](https://strava-embeds.com/route/3565191658576774006) | Full loop from East State Street through campus and downtown Lafayette. |
| Sugar Crash | [IU RR](https://strava-embeds.com/route/3565193169083629430) | Full circuit near Hindustan, north of Bloomington. |
| Advanced | [Advanced](https://strava-embeds.com/route/3565191658576801654) | Full loop from Advance through Jamestown and Ladoga. |
| Excommunicated | [Windmill Century](https://strava-embeds.com/route/3565231571977385498) | All 167.68 km of the sampled source track, plus a 315 m campus connection back to the start. |

Nicotine’s replacement planner route measures 77.37 km from Purdue West. Starting at the junction yields a 58.00 km lap and removes the repeated approach. The planner and the original activity use different distance origins.

Excommunicated’s published endpoint lies 221 m from its start. The game follows the access road and campus streets for the closing connection and interpolates elevation between the source endpoints on that short section. [OpenStreetMap bicycle routing for the connection](https://routing.openstreetmap.de/routed-bike/route/v1/driving/-86.92872,40.42284;-86.93057,40.42424?overview=full&geometries=geojson)

### Roadside scenery

What stands beside each course comes from bundled gzip-compressed tables: `roadsides.csv.gz` and `landmarks.csv.gz`, and `plans.csv.gz` for the Purdue campus on Urban Sprawl, which is drawn from a ground plan of its walks, lawns and buildings. They are built from land cover, crop maps, building footprints, OpenStreetMap, the U.S. Wind Turbine Database and notes from image-reading scouts who worked through straightened aerial sheets of every kilometre. [Scenery data, how it is built, and attribution](scenery.md)

The renderer draws them as pixel art: crop rows that converge on the horizon, standing corn, forest edges that close into a tunnel on the Kerber and Sugar Crash climbs, white board fences, farmsteads with bins and machine sheds in their scouted colours, pole lines, kerbed streets of storefronts, the Purdue Bell Tower, Hovde Hall, the Memorial Union, the Tippecanoe County Courthouse, Triple XXX, the black railroad truss beside the Columbia Street bridge, and the turbines of the Benton and White County wind farms. Street-name blades, town boards and creek markers name the places a local rider would know. Trees, crop rows, façades, cars and animals are original art placed by rule; colours and sightlines are approximations.

## Rolling countryside

Each seed generates a synthetic closed circuit, usually around 7–17 km.
The plan view is inspired by the long straight farm-road links and occasional
bends in Purdue's actual course above: randomized waypoints are connected by
straight links and rounded using quadratic curves with varying corner radii.
Distances are accumulated from the resulting latitude/longitude geometry
using a local equirectangular approximation instead of assigning an
independent circuit length. Periodic sinusoidal elevation terms follow this
physical distance, with a theoretical maximum grade of 9% to keep rolling
routes plausible. A given seed always produces the same route.

This is procedural geometry inspired by road layouts, not actual mapped
roads; the coordinates may cross buildings, rivers, or private land.


## Physics

The speed model balances drivetrain power (97% efficiency), rolling
resistance (coefficient 0.004), gradient gravity and aerodynamic drag
(CdA 0.32 m² by default and air density 1.225 kg/m³), using implicit
backward-Euler integration in numerical sub-steps of at most 0.1 seconds
(with `Ride::tick` sampling route grade in steps of at most 0.25 seconds).
Use total rider-plus-bike mass. Positive power always produces finite forward
force even on steep climbs from a standstill; negative power is treated as zero and the
bike cannot move backwards. It models no wind, braking, shifting or corner
speed constraints; it is a simulation, not a calibrated performance model.
