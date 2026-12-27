//! Smoke tests: every course loads and draws at ordinary and awkward terminal sizes.
//! Pixel-for-pixel agreement with the Python renderer is checked by `native/tools/parity.py`.

use std::path::PathBuf;

use spinlock_engine::terrain::COURSES;
use spinlock_engine::{make_route, render, render_world, ColorMode, Ride, Workout};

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
    let route = make_route(&data(), "rolling", 0).unwrap();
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
    let route = make_route(&data(), "urban-sprawl", 0).unwrap();
    let a = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    let b = render(&route, &ride(2500.0), None, "LIVE / SIM", false, 120, 30, ColorMode::TrueColor, None, Some(250.0));
    assert_eq!(a, b);
}
