//! Find frames that take far longer than their neighbours, in the order `spinlock-native bench` draws them.
use spinlock_engine::sprites::cached_trees;
use spinlock_engine::terrain::COURSES;
use spinlock_engine::world::cached_columns;
use spinlock_engine::{make_route, render, render_world, ColorMode, Ride};
use std::time::Instant;

fn main() {
    let data = spinlock_engine::default_data_dir();
    let routes: Vec<_> = COURSES.iter().map(|(k, _)| (k, make_route(&data, k, 7).unwrap())).collect();
    for (w, h) in [(120, 30), (80, 16), (180, 45)] {
        for (kind, route) in &routes {
            let mut d = 0.0;
            while d < route.length {
                let ride = Ride { elapsed: d / 7.5, distance: d, gain: 0.0, speed: 7.5, watts: Some(210.0), cadence: Some(88.0), hr: Some(142.0) };
                let before = (cached_trees(), cached_columns());
                let t0 = Instant::now();
                std::hint::black_box(render_world(&route, &ride, None, false, w, h, None));
                let ms = t0.elapsed().as_secs_f64() * 1e3;
                if ms > 3.0 {
                    println!("{w}x{h} {kind} {d} m: {ms:.2} ms; trees {} -> {}, columns {} -> {}", before.0, cached_trees(), before.1, cached_columns());
                }
                let before = (cached_trees(), cached_columns());
                let t0 = Instant::now();
                std::hint::black_box(render(&route, &ride, None, "x", false, w, h, ColorMode::TrueColor, None, None));
                let ms = t0.elapsed().as_secs_f64() * 1e3;
                if ms > 4.0 {
                    println!("  frame {w}x{h} {kind} {d} m: {ms:.2} ms; trees {} -> {}, columns {} -> {}", before.0, cached_trees(), before.1, cached_columns());
                }
                d += 400.0;
            }
        }
    }
}
