//! Spinlock's renderer and course model in Rust: a faithful port of the Python reference
//! (`spinlock/screen.py`, `world.py`, `sprites.py`, `scenery.py`, `terrain.py`), built for speed.
//!
//! The arithmetic follows CPython's semantics wherever they differ from Rust's (`round` ties to
//! even, floored `//` and `%`, `max`/`min` keeping the first argument, Neumaier `sum`, MT19937
//! `random.Random`), so a frame rendered here matches the Python frame pixel for pixel.

pub mod color;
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
pub mod view;
pub mod workout;
pub mod world;

pub use pixels::{Canvas, ColorMode, PixelBuffer};
pub use ride::Ride;
pub use screen::{render, render_world_hd};
pub use terrain::{make_route, Route};
pub use workout::{Step, Workout};

/// Where the course tables live: `$SPINLOCK_DATA`, else the checkout's `spinlock/data`.
pub fn default_data_dir() -> std::path::PathBuf {
    match std::env::var_os("SPINLOCK_DATA") {
        Some(dir) => dir.into(),
        None => std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../spinlock/data"),
    }
}

/// Render only the 3D world (the frame's pixel buffer) for a scene `height` rows tall,
/// exactly as `screen._render_world_hd` does inside `render()` (including its FTP default).
pub fn render_world(route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, width: i64, height: i64, ftp: Option<f64>) -> PixelBuffer {
    let mut c = Canvas::new(width, height + 1);
    let step = workout.map(|w| w.at(ride.elapsed));
    render_world_hd(&mut c, 1, height, route, ride, paused, step.as_ref(), workout, screen::effective_ftp(workout, ftp))
}

/// The world without its rider, for a graphical display that draws its own rider and HUD on top
/// (`_render_world_hd(..., landscape_only=True)`). `height` is in half-block rows.
pub fn render_landscape(route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, width: i64, height: i64, ftp: Option<f64>) -> PixelBuffer {
    let mut c = Canvas::new(width, 0);
    let step = workout.map(|w| w.at(ride.elapsed));
    screen::render_scene(&mut c, 0, height, route, ride, paused, step.as_ref(), workout, screen::effective_ftp(workout, ftp), true)
}
