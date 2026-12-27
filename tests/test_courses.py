import unittest
from unittest.mock import patch

from spinlock.ride import Ride
from spinlock.scenery import COVERS, Side
from spinlock.screen import Canvas, PixelBuffer, _render_world_hd, world_labels
from spinlock.sprites import LEAVES, NEEDLES, PAINTERS, Brush, colour
from spinlock.terrain import make_route
from spinlock.world import GROUND, ROADS, World, _is_mall, _mall_style

COURSES = (("urban-sprawl", 5918), ("kerber", 6523), ("sugar-crash", 22633),
           ("nicotine", 58003), ("advanced", 67685), ("excommunicated", 167998))


class IndianaCourseTests(unittest.TestCase):
    def test_bundled_courses_are_closed_continuous_laps(self):
        for slug, length in COURSES:
            with self.subTest(slug=slug):
                course = make_route(slug, 0)
                self.assertAlmostEqual(course.length, length, delta=1)
                self.assertEqual(course._points[0][1:], course._points[-1][1:])
                self.assertTrue(all(a < b for a, b in zip(course._distances, course._distances[1:])))
                self.assertEqual(course.scenery.at(0), course.scenery.at(course.length))
                self.assertAlmostEqual(course.gain_between(0, course.length * 2),
                                       course.gain_between(0, course.length) * 2)
        start = make_route("nicotine", 0).at(0)
        self.assertAlmostEqual(start.lat, 40.41650)
        self.assertAlmostEqual(start.lon, -87.03620)

    def test_every_course_uses_only_scenery_the_renderer_can_draw(self):
        for slug, _ in COURSES:
            with self.subTest(slug=slug):
                scene = make_route(slug, 0).scenery
                spans = list(scene.spans(0, scene.length))
                self.assertEqual(spans[0][0], 0)
                self.assertAlmostEqual(spans[-1][1], scene.length)
                self.assertTrue(all(a[1] == b[0] for a, b in zip(spans, spans[1:])))
                for _, _, section in spans:
                    self.assertIn(section.road, ROADS)
                    self.assertIn(section.canopy, ("open", "partial", "tunnel"))
                    self.assertIn(section.poles, ("left", "right", "both", "none"))
                    for side in (section.left, section.right):
                        self.assertIn(side.cover, COVERS)
                        self.assertIn(side.cover, GROUND)
                        self.assertIn(side.beyond, ("open", "woods", "treeline", "town", "water", "hill"))
                        self.assertIn(side.trees, ("", "line", "scatter"))
                signs = {"crossroad", "t-left", "t-right", "rail", "creek", "river", "underpass", "overhead",
                         "town_sign", "park_sign"}
                marks = [mark for _, mark in scene.landmarks_ahead(0, scene.length)]
                self.assertGreater(len(marks), 50)
                for mark in marks:
                    self.assertIn(mark.kind, signs | set(PAINTERS))
                    self.assertGreaterEqual(mark.setback, 0)
                    self.assertEqual(mark.side == 0, mark.kind in signs - {"town_sign", "park_sign"})

    def test_a_roadside_is_cover_backdrop_verge_and_tree_row(self):
        self.assertEqual(Side.parse("corn/open/5/line"), Side("corn", "open", 5.0, "line"))
        self.assertEqual(Side.parse("woods/woods/3"), Side("woods", "woods", 3.0, ""))

    def test_scenery_along_the_course_and_across_the_lap_line(self):
        city = make_route("urban-sprawl", 0)
        wabash = city.scenery.at(5100)
        self.assertTrue(wabash.bridge)
        self.assertEqual(wabash.sides, ("water", "water"))
        self.assertEqual(wabash.name, "Columbia St")
        self.assertFalse(city.scenery.at(5340).bridge)
        [(ahead, bell)] = [(ahead, mark) for ahead, mark in city.scenery.landmarks_ahead(1200, 100)
                           if mark.label == "Purdue Bell Tower"]
        self.assertEqual((ahead, bell.side, bell.kind), (65, -1, "tower"))
        [(ahead, diner)] = [(ahead, mark) for ahead, mark in city.scenery.landmarks_ahead(city.length - 20, 135)
                            if mark.label == "Triple XXX"]
        self.assertAlmostEqual(ahead, 119, delta=1)
        self.assertEqual((diner.side, diner.kind, diner.walls), (1, "restaurant", "orange and black"))
        labels = [mark.label for _, mark in city.scenery.landmarks_ahead(0, city.length)]
        self.assertEqual(labels.count("Tippecanoe County Courthouse"), 1)
        self.assertIn("KBSR Railroad Bridge", labels)

        kerber = make_route("kerber", 1)
        climb = kerber.scenery.at(900)
        self.assertEqual((climb.sides, climb.canopy, climb.road, climb.name),
                         (("woods", "woods"), "tunnel", "road", "Division Rd"))
        plateau = kerber.scenery.at(4000)
        self.assertEqual((plateau.sides, plateau.canopy, plateau.road), (("field", "field"), "open", "lane"))
        self.assertEqual({plateau.left.cover, plateau.right.cover}, {"corn", "soy"})
        self.assertEqual(kerber.scenery.at(5400).right.cover, "pasture")

        sugar = make_route("sugar-crash", 0)
        self.assertTrue(sugar.scenery.at(16547).bridge)
        [(_, creek)] = [(ahead, mark) for ahead, mark in sugar.scenery.landmarks_ahead(16500, 100)
                        if mark.kind == "creek"]
        self.assertEqual(creek.label, "Lazy Creek")

        wind = make_route("excommunicated", 0)
        turbines = [mark for _, mark in wind.scenery.landmarks_ahead(0, wind.length) if mark.kind == "turbine"]
        self.assertGreater(len(turbines), 100)

    def test_interstates_are_bridged_and_every_place_is_named_once(self):
        loop = make_route("advanced", 0)
        [(ahead, i74)] = [(ahead, mark) for ahead, mark in loop.scenery.landmarks_ahead(54700, 300)
                          if mark.kind in ("underpass", "overhead", "crossroad")]
        self.assertEqual((i74.kind, i74.label), ("underpass", "I-74"))
        self.assertTrue(loop.scenery.at(54700 + ahead).bridge)
        labels = [mark.label for _, mark in loop.scenery.landmarks_ahead(0, loop.length)]
        self.assertEqual(sum("Odd Fellows Cemetery" in label for label in labels), 1)
        self.assertEqual(labels.count("Jamestown Park"), 1)
        self.assertNotIn("Welcome to Jamestown", labels)

        wind = make_route("excommunicated", 0)
        near = [mark for _, mark in wind.scenery.landmarks_ahead(153800, 250)
                if mark.kind in ("overhead", "crossroad", "t-left", "t-right", "bridge")]
        self.assertEqual([(mark.kind, mark.label) for mark in near], [("overhead", "I-65")])
        self.assertFalse(wind.scenery.at(153926).bridge)  # the road runs under the interstate, on the ground
        courthouses = [mark for _, mark in wind.scenery.landmarks_ahead(118000, 6000) if mark.kind == "courthouse"]
        self.assertEqual([mark.label for mark in courthouses], ["White County Building"])

    def test_max_keeps_its_truck_and_its_houses(self):
        loop = make_route("advanced", 0)
        marks = [(round(ahead) + 3850, mark) for ahead, mark in loop.scenery.landmarks_ahead(3850, 450)]
        [(at, truck)] = [(at, mark) for at, mark in marks if mark.kind == "dump_truck"]  # 2002 S 600 W
        self.assertEqual((truck.side, truck.walls), (1, "rusty orange"))
        self.assertAlmostEqual(at, 4169, delta=3)
        self.assertLess(truck.setback, 15)
        [(pole_at, pole)] = [(at, mark) for at, mark in marks if mark.kind == "flagpole"]
        self.assertEqual(pole.side, 1)
        self.assertLess(abs(pole_at - at), 5)
        self.assertEqual(len([mark for _, mark in marks if mark.kind == "vehicles"]), 1)
        houses = [mark for _, mark in marks if mark.kind == "house" and mark.setback < 100]
        self.assertGreaterEqual(len(houses), 10)
        self.assertIn("MAX", [mark.label for _, mark in marks])

    def test_roof_beyond_left_edge_does_not_paint_first_column(self):
        pb = PixelBuffer(8, 4)
        blank = [row[:] for row in pb.px]
        brush = Brush(pb, -5.0, 6.0, 1.0, 0)
        brush.roof_shape(-2, 2, 0, 4, (200, 0, 0))
        self.assertEqual(pb.px, blank)
        brush.roof_shape(-6, 6, 0, 4, (200, 0, 0))
        self.assertNotEqual(pb.px[6][0], blank[6][0])
        self.assertEqual(pb.px[3][0], blank[3][0])

    def test_scenery_wrap_and_sprite_geometry_fixes(self):
        scene = make_route("kerber", 0).scenery
        self.assertEqual(scene.at(-1e-16), scene.at(0))
        spans = list(scene.spans(-1e-16, 100))
        self.assertTrue(all(b > a for a, b, _ in spans))
        self.assertIsNotNone(colour("pale"))
        # Streetlamp arm must extend towards the carriageway (-side) directly above the luminaire.
        for side in (-1, 1):
            pb = PixelBuffer(40, 20)
            PAINTERS["lamp"](Brush(pb, 20.0, 35.0, 4.0, 0), 0, side)
            arm_y = round(35.0 - 5.55 * 4.0)
            arm_x = round(20.0 - side * 0.5 * 4.0)
            away_x = round(20.0 + side * 0.5 * 4.0)
            self.assertEqual(pb.px[arm_y][arm_x], (48, 50, 56))
            self.assertEqual(pb.px[arm_y][away_x], pb.px[0][0])
        # Tapered obelisk & turbine right-side shade must stay flush within the shaft top.
        pb = PixelBuffer(60, 40)
        PAINTERS["obelisk"](Brush(pb, 30.0, 75.0, 2.5, 0), 0, 1)
        top_y = round(75.0 - 23.5 * 2.5)
        self.assertEqual(pb.px[top_y][33], pb.px[0][0])  # outside +0.75m*2.5=+1.875px stays sky

    def test_forest_backdrop_leaves_nearest_tree_crowns_intact(self):
        leaves = {tone for palette in (*LEAVES, NEEDLES) for tone in palette}
        for slug, dist in (("kerber", make_route("kerber", 0).length * 0.18), ("sugar-crash", 20560)):
            route = make_route(slug, 0)
            with self.subTest(slug=slug, dist=dist):
                ride = Ride(distance=dist)

                def frame():
                    return _render_world_hd(Canvas(320, 84), 0, 84, route, ride, True, landscape_only=True).px

                scene = frame()
                with patch.object(World, "_walls", return_value=[]):
                    without_walls = frame()
                for start, end in ((0, 160), (160, 320)):
                    crown = [(x, y) for y, row in enumerate(without_walls)
                             for x in range(start, end) if row[x] in leaves]
                    self.assertTrue(crown, "expected foreground foliage on each side of the road")
                    hidden = sum(scene[y][x] != without_walls[y][x] for x, y in crown)
                    self.assertEqual(hidden, 0, "the forest wall covered part of a foreground crown")

    def test_purdue_memorial_mall_is_a_campus_walkway(self):
        city = make_route("urban-sprawl", 0)
        for d, expected in ((920, "memorial"), (1210, "centennial"), (1420, "purdue"), (1600, "stadium")):
            section = city.scenery.at(d)
            self.assertEqual(section.road, "path")
            self.assertTrue(_is_mall(section))
            self.assertEqual(_mall_style(section), expected)
        hovde = [mark for _, mark in city.scenery.landmarks_ahead(1350, 120) if mark.label == "Hovde Hall"]
        self.assertEqual(len(hovde), 1)
        self.assertEqual(hovde[0].side, -1)
        buf = _render_world_hd(Canvas(320, 84), 0, 84, city, Ride(distance=1210), False, landscape_only=True)
        # No double-yellow road centerline on the Centennial Mall / Bell Tower bikeway.
        center_band = [buf.px[y][x] for y in range(110, 168) for x in range(150, 170)]
        self.assertNotIn((228, 188, 60), center_band)
        # Lap 2 stays pixel-identical to Lap 1 (no drift between mall ground, walls, and decor).
        lap1 = _render_world_hd(Canvas(320, 84), 0, 84, city, Ride(distance=1220), False, landscape_only=True).px
        lap2 = _render_world_hd(Canvas(320, 84), 0, 84, city, Ride(distance=1220 + city.length), False, landscape_only=True).px
        self.assertEqual(lap1, lap2)
        # Gateway to the Future arch draws right before 1792 m and never projects behind once passed.
        before_arch = _render_world_hd(Canvas(320, 84), 0, 84, city, Ride(distance=1780), False, landscape_only=True).px
        self.assertIn((34, 38, 44), [before_arch[y][x] for y in range(25, 85) for x in range(110, 210)])
        past_arch = _render_world_hd(Canvas(320, 84), 0, 84, city, Ride(distance=1795), False, landscape_only=True).px
        arch_band = [past_arch[y][x] for y in range(15, 55) for x in range(120, 200)]
        self.assertNotIn((34, 38, 44), arch_band)

    def test_downtown_attica_labels_and_detailed_storefronts(self):
        nic = make_route("nicotine", 0)
        labels = [text for _, _, _, _, text, _, _ in world_labels(nic, Ride(distance=29750), 320, 84)]
        self.assertIn("Devon Theatre", labels)
        self.assertIn("Central National Bank & Trust", labels)
        self.assertIn("W Mill St", labels)
        # Far-setback TALL skyline towers (>160 m) must not get phantom roadside GUI captions.
        adv = make_route("advanced", 0)
        sky_labels = [text for _, _, _, _, text, _, _ in world_labels(adv, Ride(distance=18500), 320, 84)]
        self.assertNotIn("Jamestown Water Tower", sky_labels)


if __name__ == "__main__":
    unittest.main()
