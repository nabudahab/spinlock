//! Spinlock's renderer and course model in Rust.
//!
//! The arithmetic follows CPython's semantics wherever they differ from Rust's (`round` ties to
//! even, floored `//` and `%`, `max`/`min` keeping the first argument, Neumaier `sum`, MT19937
//! `random.Random`), so random routes and frames are the same on every machine.

pub mod color;
mod facades;
pub mod ffi;
pub mod gzip;
pub mod pixels;
pub mod pymath;
pub mod pymath_hypot;
pub mod pyrandom;
pub mod ride;
pub mod scenery;
pub mod screen;
pub mod sprites;
pub mod terrain;
mod texture;
pub mod view;
pub mod workout;
pub mod world;

pub use pixels::{Canvas, ColorMode, PixelBuffer};
pub use ride::Ride;
pub use screen::{lean_shift, render, render_world_hd, Rider, RIDER_ROWS};
pub use terrain::{make_route, Route};
pub use workout::{Step, Workout};

/// Where the course tables live: `$SPINLOCK_DATA`, else the checkout's `data/`.
pub fn default_data_dir() -> std::path::PathBuf {
    match std::env::var_os("SPINLOCK_DATA") {
        Some(dir) => dir.into(),
        None => std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../data"),
    }
}

/// Render only the 3D world (the frame's pixel buffer) for a scene `height` rows tall,
/// exactly as `screen._render_world_hd` does inside `render()` (including its FTP default).
pub fn render_world(route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, width: i64, height: i64, ftp: Option<f64>) -> PixelBuffer {
    let mut c = Canvas::new(width, height + 1);
    let step = workout.map(|w| w.at(ride.elapsed));
    render_world_hd(&mut c, 1, height, route, ride, paused, step.as_ref(), workout, screen::effective_ftp(workout, ftp))
}

/// Render only the 3D landscape (no TUI rider sprite) for the pixel-art GUI.
pub fn render_world_landscape(route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, width: i64, height: i64, ftp: Option<f64>) -> PixelBuffer {
    render_landscape_and_rider(route, ride, workout, paused, width, height, ftp).0
}

/// The landscape, and where on it the pixel-art GUI is to draw the rider, `RIDER_ROWS` above its bottom.
pub fn render_landscape_and_rider(
    route: &Route,
    ride: &Ride,
    workout: Option<&Workout>,
    paused: bool,
    width: i64,
    height: i64,
    ftp: Option<f64>,
) -> (PixelBuffer, Rider) {
    render_scaled_landscape(route, ride, workout, paused, width, height, ftp, 1)
}

/// Render scenery with `detail` landscape pixels per rider pixel. Width and returned positions are
/// landscape pixels, and height is in half-block rows.
#[allow(clippy::too_many_arguments)]
pub fn render_scaled_landscape(
    route: &Route,
    ride: &Ride,
    workout: Option<&Workout>,
    paused: bool,
    width: i64,
    height: i64,
    ftp: Option<f64>,
    detail: i64,
) -> (PixelBuffer, Rider) {
    let mut c = Canvas::new(width, 0);
    let step = workout.map(|w| w.at(ride.elapsed));
    screen::render_scene(&mut c, 0, height, route, ride, paused, step.as_ref(), workout, screen::effective_ftp(workout, ftp), Some(detail.max(1)))
}
