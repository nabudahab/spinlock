//! Smoke tests: every course loads and draws at ordinary and awkward terminal sizes.

use std::path::PathBuf;

use spinlock_engine::terrain::COURSES;
use spinlock_engine::world::Geometry;
use spinlock_engine::{make_route, render, render_landscape_and_rider, render_world, render_world_landscape, ColorMode, PixelBuffer, Ride, Workout};

fn data() -> PathBuf {
    spinlock_engine::default_data_dir()
}

fn ride(distance: f64) -> Ride {
    Ride { elapsed: 321.0, distance, gain: 12.0, speed: 8.0, watts: Some(230.0), cadence: Some(90.0), hr: None }
}

#[test]
fn random_routes_circle_the_map_origin() {
    for seed in [0, 7, 425, 999_999] {
        let route = make_route(&data(), "random", seed).unwrap();
        let mean = |i: usize| route.points.iter().map(|p| p[i]).sum::<f64>() / route.points.len() as f64;
        assert!(mean(1).abs() < 0.01 && mean(2).abs() < 0.01, "seed {seed}: {}, {}", mean(1), mean(2));
        assert!(route.points.iter().all(|p| p[1].abs() < 0.04 && p[2].abs() < 0.04));
    }
}

#[test]
fn every_course_draws_at_every_size() {
    let workout = Workout::intervals(240.0);
    for &(kind, name) in COURSES {
        let route = make_route(&data(), kind, 3).expect(kind);
        if kind == "random" {
            assert_eq!(route.name, "Random route (seed 3)"); // as terrain.make_route names it
        } else {
            assert_eq!(route.name, name);
        }
        assert_eq!(route.scenery.is_some(), kind != "random");
        for &(w, h) in &[(1, 1), (20, 8), (56, 40), (57, 17), (80, 24), (120, 30), (181, 45), (300, 90)] {
            for color in [ColorMode::Plain, ColorMode::Ansi256, ColorMode::TrueColor] {
                for plan in [None, Some(&workout)] {
                    let d = route.length * 0.37;
                    let target = plan.and_then(|p| p.at(321.0).watts);
                    let text = render(&route, &ride(d), plan, "DEMO / ERG", false, w, h, color, target, None);
                    let lines = text.split('\n').count() as i64;
                    assert!(lines >= 1 && lines < h.max(2), "{kind} {w}x{h}: {lines} lines");
                }
            }
        }
    }
}

#[test]
fn offscreen_roofs_do_not_paint_the_left_edge() {
    use spinlock_engine::{color::rgb, sprites::Brush, PixelBuffer};
    let mut pb = PixelBuffer::new(8, 4);
    let sky = pb.px.clone();
    let roof = rgb(90, 80, 70);
    Brush::new(&mut pb, -5.0, 7.0, 1.0, 0).roof_shape(-2.0, 2.0, 0.0, 4.0, roof, None);
    assert_eq!(pb.px, sky);
    Brush::new(&mut pb, 0.0, 7.0, 1.0, 0).roof_shape(-2.0, 2.0, 0.0, 4.0, roof, None);
    assert_eq!(pb.get(0, 4), roof); // one-pixel ridge at the edge
}

#[test]
fn workout_labels_and_modes_stay_on_one_line() {
    use spinlock_engine::Step;
    let route = make_route(&data(), "random", 0).unwrap();
    let current = Step { label: "Spin".into(), duration: 323.0, start_watts: Some(80.0), end_watts: Some(80.0), flat_road: false };
    let next = Step { label: "Ease\r\nup\x1b".into(), duration: 20.0, start_watts: Some(0.0), end_watts: Some(0.0), flat_road: false };
    let workout = Workout::new("Test", vec![current, next]).unwrap();
    let compact = render(&route, &ride(100.0), None, "SIM", false, 28, 16, ColorMode::Plain, None, None);
    assert!(compact.contains("P pause  Q save  F finish"));
    for color in [ColorMode::Plain, ColorMode::TrueColor] {
        let text = render(&route, &ride(100.0), Some(&workout), "DEMO\nSIM", false, 120, 30, color, Some(80), None);
        assert_eq!(text.lines().count(), 29);
        assert!(!text.contains('\r'));
        assert!(text.contains("DEMO?SIM"));
    }
}

#[test]
fn the_world_fills_its_buffer() {
    let route = make_route(&data(), "nicotine", 0).unwrap();
    let pb = render_world(&route, &ride(1234.5), None, true, 96, 20, None);
    assert_eq!((pb.w, pb.h, pb.px.len()), (96, 40, 96 * 40));
}

#[test]
fn rendering_is_deterministic() {
    let route = make_route(&data(), "late-for-class", 0).unwrap();
    let a = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    let b = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    assert_eq!(a, b);
}

#[test]
fn late_for_class_embeds_purdue_ground_plan() {
    let missing = PathBuf::from("/nonexistent/spinlock-data");
    let route = make_route(&missing, "late-for-class", 0).expect("embedded late-for-class");
    let plan = route.scenery.as_ref().and_then(|s| s.plan.as_ref()).expect("embedded Purdue ground plan");
    assert!(plan.end > plan.start);
    assert!(!plan.walls.is_empty());
    assert!(!plan.levels.is_empty());
}

#[test]
fn late_for_class_plan_covers_the_whole_lap() {
    let route = make_route(&PathBuf::from("/nonexistent/spinlock-data"), "late-for-class", 0).expect("embedded late-for-class");
    let plan = route.scenery.as_ref().and_then(|s| s.plan.as_ref()).expect("embedded Purdue ground plan");
    // The plan starts before the lap's start line, so the end of one lap lies at a negative station.
    assert!(plan.start < 0.0);
    assert!((0..60).all(|n| plan.covers(n as f64 * 100.0, route.length)));
    assert!((plan.station(route.length - 100.0, route.length) + 100.0).abs() < 1e-6);
    // Lines are painted on State Street between its junctions, and its buildings stand on level floors.
    assert!(plan.marks_at(80.0).next().is_some());
    assert!(plan.walls.iter().any(|wall| wall.floor.is_some()));
    // A rider about to reach the end of the plan sees on into its start.
    assert!(plan.walls.iter().any(|wall| wall.s0 > plan.end));
}

#[test]
fn full_lap_plan_replaces_generic_storefronts() {
    use spinlock_engine::scenery::{Scenery, Section, Side};
    use spinlock_engine::view::RoadView;
    use spinlock_engine::world::{Scene, World};

    let mut route = make_route(&data(), "late-for-class", 0).unwrap();
    let street = Section { left: Side::parse("shops/open/6").unwrap(), ..Section::default() };
    let mut scene = Scenery::new(route.length, vec![(0, street)], vec![]).unwrap();
    scene.plan = route.scenery.take().unwrap().plan;
    route.scenery = Some(scene);
    let pb = PixelBuffer::new(120, 30);
    let view = RoadView::new(&route, 0.0, pb.h);
    let world = World::new(&pb, &view, &route, 0.0, 0.0, Geometry::new(&route, 0.0, 120.0), 0.0);
    let sprites = world.sprites();
    assert!(sprites.iter().any(|(_, item)| matches!(item, Scene::PlanWall { .. })));
    assert!(!sprites.iter().any(|(_, item)| matches!(item, Scene::Slab { .. } | Scene::Face { .. })));
}

#[test]
fn sight_line_reaches_through_the_next_lap() {
    use spinlock_engine::view::{RoadView, FAR, NEAR};
    use spinlock_engine::world::{haze, SLABS};

    let flat = spinlock_engine::Route::new("Flat", vec![[0.0; 4], [1500.0, 0.0, 0.0, 0.0]]).unwrap();
    let road = RoadView::new(&flat, 1400.0, 600);
    assert!(road.depths.last().copied().unwrap() > 600.0);
    assert!(SLABS.last().copied().unwrap() >= road.far);
    let fade = |distance| haze(NEAR / (NEAR + distance));
    assert!(fade(100.0) < 2.0 && fade(100.0) < fade(400.0) && fade(400.0) < fade(FAR));

    let route = make_route(&data(), "late-for-class", 0).unwrap();
    let plan = route.scenery.as_ref().unwrap().plan.as_ref().unwrap();
    let first = plan.things.iter().filter(|t| t.station < plan.start + FAR).count();
    let repeated = plan.things.iter().filter(|t| t.station >= plan.end && t.station < plan.end + FAR).count();
    assert!(first > 0);
    assert_eq!(repeated, first);
}

#[test]
fn a_lap_keeps_speed_time_and_climbing_on_every_course() {
    for &(key, _) in COURSES {
        let route = make_route(&data(), key, 425).unwrap();
        for lap in [1, 2] {
            let line = route.length * lap as f64;
            let mut rider = Ride { distance: line - 0.5, gain: route.gain_between(0.0, line - 0.5), ..ride(0.0) };
            rider.tick(&route, 83.0, 0.25, (Some(230.0), Some(90.0), None));
            assert!(rider.distance > line && rider.speed > 0.0, "{key}, lap {lap}");
            assert_eq!(rider.elapsed, 321.25);
            assert!((rider.gain - route.gain_between(0.0, rider.distance)).abs() < 1e-6);
            let at = route.at(rider.distance);
            let again = route.at(rider.distance - line);
            assert!((at.elevation - again.elevation).abs() < 1e-6 && (at.grade - again.grade).abs() < 1e-6);
        }
    }
}

#[test]
fn walls_meet_the_ground_in_one_line() {
    // A long wall runs beside the rider on the right of Third Street: from one column of pixels to the next, its
    // foot moves by a few rows at most, never by a whole piece of wall.
    let route = make_route(&data(), "late-for-class", 0).unwrap();
    let pb = render_world(&route, &ride(4695.0), None, false, 240, 75, None);
    let pale = |x: i64, y: i64| {
        let c = pb.px[(y * pb.w + x) as usize];
        c.0.min(c.1).min(c.2) > 150 && c.0.max(c.1).max(c.2) - c.0.min(c.1).min(c.2) < 40
    };
    // The pavement beside the wall is pale: the first pale pixel above the bottom edge of each column.
    let foot = |x: i64| (0..pb.h).rev().take_while(|&y| pale(x, y)).last();
    let feet: Vec<i64> = (pb.w * 7 / 10..pb.w).filter_map(foot).collect();
    assert!(feet.len() > 15, "expected pavement in front of the wall");
    assert!(feet.windows(2).all(|pair| (pair[1] - pair[0]).abs() <= 4), "{feet:?}");
}

#[test]
fn trees_hold_still_as_the_rider_comes_closer() {
    // Through the woods at 8 m/s and 60 frames a second: few pixels change in one frame and straight back in the next,
    // as they would if a tree's leaves were laid out afresh at each size.
    let route = make_route(&data(), "sugar-crash", 0).unwrap();
    let frame = |n: i64| {
        let ride = Ride { elapsed: 0.0, ..ride(6000.0 + n as f64 * 8.0 / 60.0) };
        render_world_landscape(&route, &ride, None, false, 240, 75, None).px
    };
    let frames: Vec<_> = (0..30).map(frame).collect();
    let mut blinks = 0.0;
    for three in frames.windows(3) {
        for ((a, b), c) in three[0].iter().zip(&three[1]).zip(&three[2]) {
            let (before, after) = (a.1 as f64 - b.1 as f64, c.1 as f64 - b.1 as f64);
            if before * after > 0.0 {
                blinks += before.abs().min(after.abs());
            }
        }
    }
    let blink = blinks / (28 * 240 * 150) as f64;
    assert!(blink < 0.2, "{blink:.2} levels of flicker a pixel");
}

#[test]
fn passing_a_tree_or_shop_does_not_drop_a_visible_slice_of_the_scene() {
    // Straddle the roadside crowns and the corner of Jackson and Perry in Attica.
    for (course, at) in [("sugar-crash", 6008.0), ("random", 102.0), ("nicotine", 29700.5)] {
        let route = make_route(&data(), course, 425).unwrap();
        let frame = |d| spinlock_engine::render_scaled_landscape(&route, &ride(d), None, false, 960, 300, None, 4).0;
        let before = frame(at - 0.001);
        let after = frame(at + 0.001);
        let changed = before.px.iter().zip(&after.px).filter(|(a, b)| {
            u16::from(a.0.abs_diff(b.0)) + u16::from(a.1.abs_diff(b.1)) + u16::from(a.2.abs_diff(b.2)) >= 75
        }).count();
        assert!(changed < before.px.len() / 100, "{course} at {at} m changed {changed} pixels in two millimetres");
    }
}

#[test]
fn no_bend_makes_the_view_jump() {
    // From one frame to the next at 8 m/s, neither the road under the rider nor its far end moves by more than a
    // hundredth of the page. The longest two courses turn back on the spot near their ends.
    for &(kind, _) in COURSES {
        let route = make_route(&data(), kind, 3).unwrap();
        let road = |n: i64| {
            let geometry = Geometry::new(&route, route.length - 450.0 + n as f64 * 8.0 / 60.0, 100.0);
            [0.95, 0.1].map(|t| geometry.middle(t))
        };
        let mut before = road(0);
        for n in 1..4000 {
            let now = road(n);
            for (a, b) in before.iter().zip(&now) {
                assert!((a - b).abs() < 1.0 && (5.0..95.0).contains(b), "{kind}, frame {n}: {a} to {b}");
            }
            before = now;
        }
    }
}

#[test]
fn the_rider_leans_into_a_bend_and_moves_to_its_inside() {
    // Round the crest of Kerber Hill the road turns right, then runs straight.
    let route = make_route(&data(), "kerber", 0).unwrap();
    let place = |d: f64| render_landscape_and_rider(&route, &ride(d), None, false, 240, 75, None).1;
    let places: Vec<_> = (1500..1800).step_by(10).map(|d| place(d as f64)).collect();
    let most = places.iter().max_by(|a, b| a.lean.abs().total_cmp(&b.lean.abs())).unwrap();
    let rest = places.iter().min_by(|a, b| a.lean.abs().total_cmp(&b.lean.abs())).unwrap();
    assert!(most.lean.abs() > 0.1, "{most:?}");
    assert!((most.x - rest.x) * most.lean > 0.0, "{most:?} {rest:?}");
}

#[test]
fn a_tree_keeps_its_crown_at_any_distance() {
    use spinlock_engine::sprites::{draw_tree, TreeKind};
    for kind in [TreeKind::Oak, TreeKind::Maple, TreeKind::Street, TreeKind::Pine] {
        for size in 40..400 {
            let mut pb = PixelBuffer::new(200, 60);
            draw_tree(&mut pb, 100.0, 100.0, size as f64 / 100.0, kind, 1, 0.0, true);
            assert!(pb.px.iter().any(|c| c.1 > c.0 && c.1 > c.2), "{kind:?} at {size} pixels to 100 m");
        }
    }
}

#[test]
fn the_horizon_does_not_jump_as_the_view_turns() {
    // The sun passes behind the camera at 6014 m of the random route, and the view past due south at 6070 m and at
    // 4115 m of Late for Class.
    for (kind, start) in [("random", 6005.0), ("random", 6060.0), ("late-for-class", 4100.0)] {
        let route = make_route(&data(), kind, 3).unwrap();
        let sky = |n: i64| {
            let ride = Ride { elapsed: 0.0, ..ride(start + n as f64 * 8.0 / 60.0) };
            render_world_landscape(&route, &ride, None, false, 240, 75, None).px[..240 * 60].to_vec()
        };
        let changes: Vec<usize> = (0..150).map(sky).collect::<Vec<_>>().windows(2).map(|w| w[0].iter().zip(&w[1]).filter(|(a, b)| a != b).count()).collect();
        let usual = changes.iter().sum::<usize>() / changes.len();
        let most = *changes.iter().max().unwrap();
        assert!(most < usual * 3, "{kind}: {most} pixels changed in one frame, {usual} in most");
    }
}
