//! Smoke tests: every course loads and draws at ordinary and awkward terminal sizes.
//! Pixel-for-pixel agreement with the Python renderer is checked by `native/tools/parity.py`.

use std::path::PathBuf;

use spinlock_engine::terrain::COURSES;
use spinlock_engine::{make_route, render, render_world, render_world_landscape_with_labels, ColorMode, Ride, Workout};

fn data() -> PathBuf {
    spinlock_engine::default_data_dir()
}

fn ride(distance: f64) -> Ride {
    Ride { elapsed: 321.0, distance, gain: 12.0, speed: 8.0, watts: Some(230.0), cadence: Some(90.0), hr: None }
}

#[test]
fn every_course_draws_at_every_size() {
    let workout = Workout::intervals(240.0);
    for &(kind, name) in COURSES {
        let route = make_route(&data(), kind, 3).expect(kind);
        if kind == "rolling" {
            assert_eq!(route.name, "Rolling countryside (seed 3)"); // as terrain.make_route names it
        } else {
            assert_eq!(route.name, name);
        }
        assert_eq!(route.scenery.is_some(), kind != "rolling");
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
fn the_world_fills_its_buffer() {
    let route = make_route(&data(), "nicotine", 0).unwrap();
    let pb = render_world(&route, &ride(1234.5), None, true, 96, 20, None);
    assert_eq!((pb.w, pb.h, pb.px.len()), (96, 40, 96 * 40));
}

#[test]
fn rendering_is_deterministic() {
    let route = make_route(&data(), "urban-sprawl", 0).unwrap();
    let a = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    let b = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    assert_eq!(a, b);
}

#[test]
fn urban_sprawl_embeds_purdue_ground_plan_and_labels() {
    let missing = PathBuf::from("/nonexistent/spinlock-data");
    let route = make_route(&missing, "urban-sprawl", 0).expect("embedded urban-sprawl");
    let plan = route.scenery.as_ref().and_then(|s| s.plan.as_ref()).expect("embedded Purdue ground plan");
    assert!(plan.end > plan.start);
    assert!(!plan.walls.is_empty());
    assert!(!plan.levels.is_empty());
    let mid = (plan.start + plan.end) * 0.5;
    let (pb, labels) = render_world_landscape_with_labels(&route, &ride(mid), None, false, 320, 84, Some(250.0));
    assert_eq!((pb.w, pb.h), (320, 168));
    assert!(!labels.is_empty(), "expected campus landmark/street labels inside Purdue ground plan");
}
