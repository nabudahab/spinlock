//! A small C ABI so the Python app (or anything else with an FFI) can draw frames with this engine.
//!
//! Handles are opaque pointers. Every call catches panics; a failed call returns NULL or a negative
//! number and leaves a message for `sl_last_error`. Strings are UTF-8 and NUL-terminated.
//! `sl_render` returns a pointer into a per-thread buffer that stays valid until the thread's next
//! `sl_render` call.

use std::cell::RefCell;
use std::ffi::{c_char, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;
use std::ptr;

use crate::pixels::ColorMode;
use crate::ride::Ride;
use crate::scenery::load_scenery;
use crate::terrain::{make_route, Route};
use crate::workout::{Step, Workout};

thread_local! {
    static LAST_ERROR: RefCell<CString> = RefCell::new(CString::default());
    static FRAME: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

fn set_error(message: &str) {
    let text = CString::new(message.replace('\0', " ")).unwrap_or_default();
    LAST_ERROR.with(|e| *e.borrow_mut() = text);
}

fn guard<T>(fallback: T, body: impl FnOnce() -> Result<T, String>) -> T {
    match catch_unwind(AssertUnwindSafe(body)) {
        Ok(Ok(value)) => value,
        Ok(Err(message)) => {
            set_error(&message);
            fallback
        }
        Err(panic) => {
            let message = panic
                .downcast_ref::<&str>()
                .map(|s| s.to_string())
                .or_else(|| panic.downcast_ref::<String>().cloned())
                .unwrap_or_else(|| "panic".into());
            set_error(&format!("spinlock engine panicked: {message}"));
            fallback
        }
    }
}

unsafe fn text<'a>(p: *const c_char) -> Result<&'a str, String> {
    if p.is_null() {
        return Err("unexpected NULL string".into());
    }
    CStr::from_ptr(p).to_str().map_err(|e| format!("invalid UTF-8: {e}"))
}

fn opt(v: f64) -> Option<f64> {
    if v.is_nan() {
        None
    } else {
        Some(v)
    }
}

/// The ride state as the renderer reads it. NaN marks a missing sensor value (Python's `None`).
#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct SlRide {
    pub elapsed: f64,
    pub distance: f64,
    pub gain: f64,
    pub speed: f64,
    pub watts: f64,
    pub cadence: f64,
    pub hr: f64,
}

impl SlRide {
    fn ride(&self) -> Result<Ride, String> {
        if !self.distance.is_finite() || self.distance.abs() >= 2f64.powi(53)
            || !self.elapsed.is_finite() || !self.speed.is_finite() || !self.gain.is_finite()
        {
            return Err("invalid ride position, clock, speed or gain".into());
        }
        Ok(Ride {
            elapsed: self.elapsed,
            distance: self.distance,
            gain: self.gain,
            speed: self.speed,
            watts: opt(self.watts),
            cadence: opt(self.cadence),
            hr: opt(self.hr),
        })
    }
}

/// The engine's version, for a quick load check.
#[no_mangle]
pub extern "C" fn sl_version() -> *const c_char {
    concat!(env!("CARGO_PKG_VERSION"), "\0").as_ptr() as *const c_char
}

/// The message left by the last failed call on this thread (empty when none).
#[no_mangle]
pub extern "C" fn sl_last_error() -> *const c_char {
    LAST_ERROR.with(|e| e.borrow().as_ptr())
}

/// Load a course the way `terrain.make_route(kind, seed)` does, reading `<data_dir>/<kind>.csv`
/// and the scenery tables; `kind` "random" generates the seeded circuit instead.
///
/// # Safety
/// `data_dir` and `kind` must be valid NUL-terminated strings.
#[no_mangle]
pub unsafe extern "C" fn sl_route_open(data_dir: *const c_char, kind: *const c_char, seed: i64) -> *mut Route {
    guard(ptr::null_mut(), || {
        let route = make_route(Path::new(text(data_dir)?), text(kind)?, seed)?;
        Ok(Box::into_raw(Box::new(route)))
    })
}

/// Build a route from `n` points of (distance m, lat, lon, elevation m), flattened. When `slug`
/// is not NULL the course's scenery is loaded from `data_dir`.
///
/// # Safety
/// `pts` must hold `4 * n` doubles; the strings must be valid or NULL where allowed.
#[no_mangle]
pub unsafe extern "C" fn sl_route_from_points(
    name: *const c_char,
    pts: *const f64,
    n: usize,
    data_dir: *const c_char,
    slug: *const c_char,
) -> *mut Route {
    guard(ptr::null_mut(), || {
        if pts.is_null() {
            return Err("unexpected NULL points".into());
        }
        if n > isize::MAX as usize / std::mem::size_of::<[f64; 4]>() {
            return Err("too many route points".into());
        }
        let flat = std::slice::from_raw_parts(pts, n * 4);
        let points = flat.chunks_exact(4).map(|c| [c[0], c[1], c[2], c[3]]).collect();
        let mut route = Route::new(text(name)?, points)?;
        if !slug.is_null() {
            route.scenery = Some(load_scenery(Path::new(text(data_dir)?), text(slug)?, route.length)?);
        }
        Ok(Box::into_raw(Box::new(route)))
    })
}

/// The route's length in metres.
///
/// # Safety
/// `route` must come from `sl_route_open` or `sl_route_from_points`.
#[no_mangle]
pub unsafe extern "C" fn sl_route_length(route: *const Route) -> f64 {
    route.as_ref().map(|r| r.length).unwrap_or(f64::NAN)
}

/// Copy up to `cap` points (4 doubles each) into `out` and return how many the route has.
///
/// # Safety
/// `out` must have room for `4 * cap` doubles.
#[no_mangle]
pub unsafe extern "C" fn sl_route_points(route: *const Route, out: *mut f64, cap: usize) -> usize {
    let Some(route) = route.as_ref() else { return 0 };
    if !out.is_null() {
        let out = std::slice::from_raw_parts_mut(out, cap.min(route.points.len()) * 4);
        for (dst, p) in out.chunks_exact_mut(4).zip(&route.points) {
            dst.copy_from_slice(p);
        }
    }
    route.points.len()
}

/// # Safety
/// `route` must come from this library and not be used afterwards.
#[no_mangle]
pub unsafe extern "C" fn sl_route_free(route: *mut Route) {
    if !route.is_null() {
        drop(Box::from_raw(route));
    }
}

/// Build a workout of `n` steps. A NaN watt value means a self-paced step (Python's `None`).
///
/// # Safety
/// Each array must hold `n` entries; `labels` must point to valid strings.
#[no_mangle]
pub unsafe extern "C" fn sl_workout_new(
    name: *const c_char,
    n: usize,
    labels: *const *const c_char,
    durations: *const f64,
    start_watts: *const f64,
    end_watts: *const f64,
    flat_road: *const u8,
) -> *mut Workout {
    guard(ptr::null_mut(), || {
        if n > 0 && (labels.is_null() || durations.is_null() || start_watts.is_null() || end_watts.is_null() || flat_road.is_null()) {
            return Err("unexpected NULL workout array".into());
        }
        if n > 10_000 {
            return Err("Workout has more than 10000 steps".into());
        }
        let mut steps = Vec::with_capacity(n);
        for i in 0..n {
            steps.push(Step {
                label: text(*labels.add(i))?.to_string(),
                duration: *durations.add(i),
                start_watts: opt(*start_watts.add(i)),
                end_watts: opt(*end_watts.add(i)),
                flat_road: *flat_road.add(i) != 0,
            });
        }
        Ok(Box::into_raw(Box::new(Workout::new(text(name)?, steps)?)))
    })
}

/// # Safety
/// `workout` must come from `sl_workout_new` and not be used afterwards.
#[no_mangle]
pub unsafe extern "C" fn sl_workout_free(workout: *mut Workout) {
    if !workout.is_null() {
        drop(Box::from_raw(workout));
    }
}

fn color_mode(color: i32) -> ColorMode {
    match color {
        0 => ColorMode::Plain,
        1 => ColorMode::Ansi256,
        _ => ColorMode::TrueColor,
    }
}

/// Validate sizes before allocating a canvas or computing a byte count for a foreign caller.
fn frame_bytes(width: i64, rows: i64) -> Result<usize, String> {
    if !(1..=8192).contains(&width) || !(1..=8192).contains(&rows) {
        return Err("frame dimensions must be between 1 and 8192".into());
    }
    Ok((width * rows * 6) as usize)
}

/// One frame of the ride screen (`screen.render`). `color` is 0 plain, 1 256-colour, 2 truecolor.
/// Returns the frame text (NUL-terminated, length in `out_len`) or NULL on error.
///
/// # Safety
/// `route` and `ride` must be valid; `workout` may be NULL; `mode` must be a valid string.
#[no_mangle]
pub unsafe extern "C" fn sl_render(
    route: *const Route,
    workout: *const Workout,
    ride: *const SlRide,
    mode: *const c_char,
    paused: i32,
    width: i64,
    height: i64,
    color: i32,
    has_target: i32,
    target: i64,
    has_ftp: i32,
    ftp: f64,
    out_len: *mut usize,
) -> *const c_char {
    guard(ptr::null(), || {
        let route = route.as_ref().ok_or("unexpected NULL route")?;
        let ride = ride.as_ref().ok_or("unexpected NULL ride")?.ride()?;
        frame_bytes(width, height)?;
        let frame = crate::screen::render(
            route,
            &ride,
            workout.as_ref(),
            text(mode)?,
            paused != 0,
            width,
            height,
            color_mode(color),
            (has_target != 0).then_some(target),
            (has_ftp != 0).then_some(ftp),
        );
        Ok(FRAME.with(|buffer| {
            let mut buffer = buffer.borrow_mut();
            buffer.clear();
            buffer.extend_from_slice(frame.as_bytes());
            if !out_len.is_null() {
                *out_len = buffer.len();
            }
            buffer.push(0);
            buffer.as_ptr() as *const c_char
        }))
    })
}

/// Render only the 3D world of a scene `height` rows tall into `out` as RGB bytes, row by row
/// (`width * height * 2` pixels). Returns the number of pixel rows, or -1 on error, or the negated
/// byte count needed when `cap` (in bytes) is too small.
///
/// # Safety
/// `route` and `ride` must be valid; `workout` may be NULL; `out` must have room for `cap` bytes.
#[no_mangle]
pub unsafe extern "C" fn sl_render_world(
    route: *const Route,
    workout: *const Workout,
    ride: *const SlRide,
    paused: i32,
    width: i64,
    height: i64,
    has_ftp: i32,
    ftp: f64,
    out: *mut u8,
    cap: usize,
) -> i64 {
    sl_render_world_layer(route, workout, ride, paused, width, height, has_ftp, ftp, out, cap, 0)
}

/// The RGB renderer with an optional separate foreground rider for the graphical display.
///
/// # Safety
/// Same pointer and output-buffer requirements as `sl_render_world`.
#[no_mangle]
pub unsafe extern "C" fn sl_render_world_layer(
    route: *const Route,
    workout: *const Workout,
    ride: *const SlRide,
    paused: i32,
    width: i64,
    height: i64,
    has_ftp: i32,
    ftp: f64,
    out: *mut u8,
    cap: usize,
    landscape_only: i32,
) -> i64 {
    guard(-1, || {
        let route = route.as_ref().ok_or("unexpected NULL route")?;
        let ride = ride.as_ref().ok_or("unexpected NULL ride")?.ride()?;
        let need = frame_bytes(width, height)?;
        if cap < need || out.is_null() {
            return Ok(-(need as i64));
        }
        let workout = workout.as_ref();
        let ftp = (has_ftp != 0).then_some(ftp);
        let pb = if landscape_only != 0 {
            let mut canvas = crate::Canvas::new(width, 0);
            let step = workout.map(|w| w.at(ride.elapsed));
            crate::screen::render_scene(&mut canvas, 0, height, route, &ride, paused != 0,
                step.as_ref(), workout, crate::screen::effective_ftp(workout, ftp), true).0
        } else {
            crate::render_world(route, &ride, workout, paused != 0, width, height, ftp)
        };
        let out = std::slice::from_raw_parts_mut(out, need);
        for (dst, px) in out.chunks_exact_mut(3).zip(&pb.px) {
            dst.copy_from_slice(&[px.0, px.1, px.2]);
        }
        Ok(pb.h)
    })
}

// --- pieces, for checking the port one painter at a time -------------------------------------

/// The painter names the engine knows, comma-separated (`sprites.PAINTERS`).
#[no_mangle]
pub extern "C" fn sl_painters() -> *const c_char {
    use std::sync::OnceLock;
    static NAMES: OnceLock<CString> = OnceLock::new();
    NAMES.get_or_init(|| CString::new(crate::sprites::Painter::ALL.join(",")).unwrap()).as_ptr()
}

/// `sprites.colour(text)` as 0xRRGGBB, or -1 for None.
///
/// # Safety
/// `text` must be a valid string.
#[no_mangle]
pub unsafe extern "C" fn sl_colour(text_: *const c_char) -> i32 {
    guard(-2, || Ok(crate::color::colour(text(text_)?).map(|c| (c.0 as i32) << 16 | (c.1 as i32) << 8 | c.2 as i32).unwrap_or(-1)))
}

fn packed(v: i32) -> Option<crate::color::Rgb> {
    (v >= 0).then(|| crate::color::Rgb((v >> 16) as u8, (v >> 8) as u8, v as u8))
}

fn copy_out(pb: &crate::pixels::PixelBuffer, out: *mut u8, cap: usize) -> Result<i64, String> {
    let need = pb.px.len() * 3;
    if out.is_null() || cap < need {
        return Ok(-(need as i64));
    }
    let out = unsafe { std::slice::from_raw_parts_mut(out, need) };
    for (dst, px) in out.chunks_exact_mut(3).zip(&pb.px) {
        dst.copy_from_slice(&[px.0, px.1, px.2]);
    }
    Ok(pb.h)
}

/// Paint one sprite onto a fresh sky-blue buffer `width` x `2 * rows` pixels, as
/// `PAINTERS[name](brush, seed, side)` does with a Brush at (x, base, m, level).
/// `walls` and `roof` are 0xRRGGBB or -1; `sun_left` is 0 or 1. Returns the pixel rows written into
/// `out` (RGB bytes).
///
/// # Safety
/// The strings must be valid; `out` must have room for `cap` bytes.
#[no_mangle]
pub unsafe extern "C" fn sl_paint(
    name: *const c_char,
    width: i64,
    rows: i64,
    x: f64,
    base: f64,
    m: f64,
    level: i64,
    walls: i32,
    roof: i32,
    size: *const c_char,
    floors: i64,
    spin: f64,
    seed: i64,
    side: i64,
    sun_left: i32,
    out: *mut u8,
    cap: usize,
) -> i64 {
    guard(-1, || {
        let name = text(name)?;
        let painter = crate::sprites::Painter::get(name).ok_or(format!("no painter {name}"))?;
        let size = text(size)?;
        let need = frame_bytes(width, rows)?;
        if cap < need || out.is_null() {
            return Ok(-(need as i64));
        }
        let mut pb = crate::pixels::PixelBuffer::new(width, rows);
        {
            let mut brush = crate::sprites::Brush::new(&mut pb, x, base, m, level).sun(sun_left != 0);
            brush.walls = packed(walls);
            brush.roof = packed(roof);
            brush.size = size;
            brush.floors = floors;
            brush.spin = spin;
            crate::sprites::paint(painter, &mut brush, seed, side);
        }
        copy_out(&pb, out, cap)
    })
}

/// `sprites.draw_tree` onto a fresh buffer; `kind` is oak, maple, pine, bush or street.
///
/// # Safety
/// `kind` must be a valid string; `out` must have room for `cap` bytes.
#[no_mangle]
pub unsafe extern "C" fn sl_tree(
    kind: *const c_char,
    width: i64,
    rows: i64,
    x: f64,
    base: f64,
    m: f64,
    seed: i64,
    level: i64,
    sun_left: i32,
    out: *mut u8,
    cap: usize,
) -> i64 {
    use crate::sprites::TreeKind;
    guard(-1, || {
        let kind = match text(kind)? {
            "oak" => TreeKind::Oak,
            "maple" => TreeKind::Maple,
            "pine" => TreeKind::Pine,
            "bush" => TreeKind::Bush,
            "street" => TreeKind::Street,
            other => return Err(format!("no tree kind {other}")),
        };
        let need = frame_bytes(width, rows)?;
        if cap < need || out.is_null() {
            return Ok(-(need as i64));
        }
        let mut pb = crate::pixels::PixelBuffer::new(width, rows);
        crate::sprites::draw_tree(&mut pb, x, base, m, kind, seed, level as f64, sun_left != 0);
        copy_out(&pb, out, cap)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn render_sizes_are_checked_before_allocating() {
        assert_eq!(frame_bytes(80, 24), Ok(80 * 24 * 6));
        for size in [-1, 0, i64::MAX] {
            assert!(frame_bytes(size, 1).is_err());
            assert!(frame_bytes(1, size).is_err());
        }
    }
}
