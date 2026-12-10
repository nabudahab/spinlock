//! C entry points for the iOS app (`ios/rust/spinlock.h`), the same calls as the Android JNI bridge.
//! A handle is a boxed ride session: one course, the ride state, the simulated sensors and an optional
//! workout. Calls that can fail return -1 (or null) and leave the reason in `spin_last_error`.
//! Panics are caught and reported the same way. Returned strings are freed with `spin_free_string`.

use std::cell::RefCell;
use std::ffi::{c_char, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use spinlock_engine::ride::DemoSensors;
use spinlock_engine::terrain::COURSES;
use spinlock_engine::{make_route, render_landscape, Ride, Route, Step, Workout};

pub struct Session {
    route: Route,
    ride: Ride,
    demo: DemoSensors,
    workout: Option<Workout>,
    ftp: Option<f64>,
}

thread_local! {
    static LAST_ERROR: RefCell<Option<CString>> = const { RefCell::new(None) };
}

fn set_error(message: &str) {
    let text = CString::new(message.replace('\0', " ")).unwrap_or_default();
    LAST_ERROR.with(|e| *e.borrow_mut() = Some(text));
}

/// Runs `body`, catching errors and panics; on failure records the reason and returns `fallback`.
fn guard<T>(fallback: T, body: impl FnOnce() -> Result<T, String>) -> T {
    LAST_ERROR.with(|e| *e.borrow_mut() = None);
    let message = match catch_unwind(AssertUnwindSafe(body)) {
        Ok(Ok(value)) => return value,
        Ok(Err(message)) => message,
        Err(panic) => {
            let detail = panic
                .downcast_ref::<&str>()
                .map(|s| s.to_string())
                .or_else(|| panic.downcast_ref::<String>().cloned())
                .unwrap_or_else(|| "panic".into());
            format!("spinlock engine panicked: {detail}")
        }
    };
    set_error(&message);
    fallback
}

unsafe fn string(s: *const c_char) -> Result<String, String> {
    if s.is_null() {
        return Err("unexpected null string".into());
    }
    Ok(CStr::from_ptr(s).to_string_lossy().into_owned())
}

fn new_string(text: &str) -> *mut c_char {
    CString::new(text.replace('\0', " ")).unwrap_or_default().into_raw()
}

unsafe fn session<'a>(handle: *mut Session) -> Result<&'a mut Session, String> {
    handle.as_mut().ok_or_else(|| "the ride session is closed".into())
}

unsafe fn fill(out: *mut f64, room: usize, values: &[f64]) -> Result<i32, String> {
    if out.is_null() || room < values.len() {
        return Err(format!("the array needs room for {} values", values.len()));
    }
    std::ptr::copy_nonoverlapping(values.as_ptr(), out, values.len());
    Ok(0)
}

fn optional(value: f64) -> Option<f64> {
    value.is_finite().then_some(value)
}

/// The reason the last call on this thread failed, or null. Valid until the next call.
#[no_mangle]
pub extern "C" fn spin_last_error() -> *const c_char {
    LAST_ERROR.with(|e| e.borrow().as_ref().map_or(std::ptr::null(), |s| s.as_ptr()))
}

/// Frees a string returned by this library.
#[no_mangle]
pub unsafe extern "C" fn spin_free_string(s: *mut c_char) {
    if !s.is_null() {
        drop(CString::from_raw(s));
    }
}

/// The course keys and names, one `key<TAB>name` line each, in the desktop order.
#[no_mangle]
pub extern "C" fn spin_courses() -> *mut c_char {
    let lines: Vec<String> = COURSES.iter().map(|(key, name)| format!("{key}\t{name}")).collect();
    new_string(&lines.join("\n"))
}

/// Loads a course (or the seeded "rolling" circuit) and starts a free ride; null on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_open(data_dir: *const c_char, course: *const c_char, seed: i64) -> *mut Session {
    guard(std::ptr::null_mut(), || {
        let route = make_route(Path::new(&string(data_dir)?), &string(course)?, seed)?;
        let session = Session { route, ride: Ride::default(), demo: DemoSensors::default(), workout: None, ftp: None };
        Ok(Box::into_raw(Box::new(session)))
    })
}

/// Rides the built-in interval session with ERG targets from `ftp` watts.
#[no_mangle]
pub unsafe extern "C" fn spin_use_intervals(handle: *mut Session, ftp: f64) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        if ftp.is_nan() || ftp <= 0.0 {
            return Err("FTP must be a positive number of watts".into());
        }
        s.workout = Some(Workout::intervals(ftp));
        s.ftp = Some(ftp);
        Ok(0)
    })
}

/// Rides saved workout steps: one label per line in `labels`, and duration s, start W, end W (NaN
/// when self-paced) and flat road (0 or 1) per step in `numbers`. `ftp` <= 0 means none.
#[no_mangle]
pub unsafe extern "C" fn spin_use_workout(
    handle: *mut Session,
    ftp: f64,
    name: *const c_char,
    labels: *const c_char,
    numbers: *const f64,
    count: usize,
) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        let labels = string(labels)?;
        let labels: Vec<&str> = labels.split('\n').collect();
        if numbers.is_null() || count != labels.len() * 4 {
            return Err("each workout step needs a label and four numbers".into());
        }
        let numbers = std::slice::from_raw_parts(numbers, count);
        let steps = labels
            .iter()
            .zip(numbers.chunks_exact(4))
            .map(|(label, n)| Step {
                label: label.to_string(),
                duration: n[0],
                start_watts: optional(n[1]),
                end_watts: optional(n[2]),
                flat_road: n[3] != 0.0,
            })
            .collect();
        s.workout = Some(Workout::new(&string(name)?, steps)?);
        s.ftp = (ftp > 0.0).then_some(ftp);
        Ok(0)
    })
}

/// The workout name, then one step label per line; "" on a free ride. Null on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_workout_labels(handle: *mut Session) -> *mut c_char {
    guard(std::ptr::null_mut(), || {
        let s = session(handle)?;
        let text = s.workout.as_ref().map_or(String::new(), |w| {
            std::iter::once(w.name.as_str()).chain(w.steps.iter().map(|step| step.label.as_str())).collect::<Vec<_>>().join("\n")
        });
        Ok(new_string(&text))
    })
}

/// Four numbers per step, as `spin_use_workout` takes them. Writes up to `room` values to `out`
/// (which may be null) and returns how many there are, or -1 on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_workout_numbers(handle: *mut Session, out: *mut f64, room: usize) -> i64 {
    guard(-1, || {
        let s = session(handle)?;
        let numbers: Vec<f64> = s.workout.iter().flat_map(|w| &w.steps).flat_map(|step| {
            [step.duration, step.start_watts.unwrap_or(f64::NAN), step.end_watts.unwrap_or(f64::NAN), step.flat_road as u8 as f64]
        }).collect();
        if !out.is_null() {
            std::ptr::copy_nonoverlapping(numbers.as_ptr(), out, numbers.len().min(room));
        }
        Ok(numbers.len() as i64)
    })
}

/// The course's display name, such as "Kerber Hill (West Lafayette)". Null on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_route_name(handle: *mut Session) -> *mut c_char {
    guard(std::ptr::null_mut(), || Ok(new_string(&session(handle)?.route.name)))
}

/// Writes the lap length in m and the climbing in one lap in m to `out[0..2]`.
#[no_mangle]
pub unsafe extern "C" fn spin_route_info(handle: *mut Session, out: *mut f64) -> i32 {
    guard(-1, || {
        let route = &session(handle)?.route;
        fill(out, 2, &[route.length, route.gain_between(0.0, route.length)])
    })
}

/// Writes the elevation at `count` evenly spaced points over one lap to `out`.
#[no_mangle]
pub unsafe extern "C" fn spin_elevations(handle: *mut Session, out: *mut f64, count: usize) -> i32 {
    guard(-1, || {
        let route = &session(handle)?.route;
        let n = count.max(2);
        let values: Vec<f64> = (0..n).map(|i| route.at(route.length * i as f64 / (n - 1) as f64).elevation).collect();
        fill(out, count, &values[..count.min(values.len())])
    })
}

/// Writes latitude, longitude and elevation `distance` m into the ride to `out[0..3]`.
#[no_mangle]
pub unsafe extern "C" fn spin_position(handle: *mut Session, distance: f64, out: *mut f64) -> i32 {
    guard(-1, || {
        let p = session(handle)?.route.at(distance);
        fill(out, 3, &[p.lat, p.lon, p.elevation])
    })
}

/// Places the ride, standing still, for a preview or a resumed ride. NaN marks a missing reading.
/// Demo sensors carry on from the given power and heart rate.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn spin_set_ride(
    handle: *mut Session,
    elapsed: f64,
    distance: f64,
    gain: f64,
    watts: f64,
    cadence: f64,
    hr: f64,
) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        let (watts, cadence, hr) = (optional(watts), optional(cadence), optional(hr));
        s.ride = Ride { elapsed, distance, gain, speed: 0.0, watts, cadence, hr };
        s.demo = match watts {
            Some(power) => DemoSensors::resumed(power, hr.unwrap_or(105.0)),
            None => DemoSensors::default(),
        };
        Ok(0)
    })
}

/// Brings the rider to a standstill, as pausing does.
#[no_mangle]
pub unsafe extern "C" fn spin_stop(handle: *mut Session) -> i32 {
    guard(-1, || {
        session(handle)?.ride.speed = 0.0;
        Ok(0)
    })
}

/// Advances the ride by `seconds` with the simulated trainer and heart-rate strap.
#[no_mangle]
pub unsafe extern "C" fn spin_tick_demo(handle: *mut Session, seconds: f64, mass: f64, cda: f64) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        if mass.is_nan() || cda.is_nan() || mass <= 0.0 || cda <= 0.0 {
            return Err("mass and CdA must be positive".into());
        }
        let grade = s.route.at(s.ride.distance).grade;
        let target = s.workout.as_ref().and_then(|w| w.at(s.ride.elapsed).watts).map(|w| w as f64);
        let telemetry = s.demo.read(s.ride.elapsed, seconds, target, grade);
        s.ride.tick(&s.route, mass, cda, seconds, telemetry);
        Ok(0)
    })
}

/// Advances the ride by `seconds` with real readings; NaN marks a missing one (no power).
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn spin_tick_live(
    handle: *mut Session,
    seconds: f64,
    mass: f64,
    cda: f64,
    watts: f64,
    cadence: f64,
    hr: f64,
) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        if mass.is_nan() || cda.is_nan() || mass <= 0.0 || cda <= 0.0 {
            return Err("mass and CdA must be positive".into());
        }
        s.ride.tick(&s.route, mass, cda, seconds, (optional(watts), optional(cadence), optional(hr)));
        Ok(0)
    })
}

/// Draws the world without its rider, `rows` half-block rows tall, into `out` as 0xAARRGGBB pixels
/// (`width * rows * 2` of them). Returns the pixel height, or -1 on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_render(handle: *mut Session, paused: bool, width: i32, rows: i32, out: *mut u32, room: usize) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        if width < 1 || rows < 1 {
            return Err("the world needs a positive size".into());
        }
        let pb = render_landscape(&s.route, &s.ride, s.workout.as_ref(), paused, width as i64, rows as i64, s.ftp);
        if out.is_null() || room < pb.px.len() {
            return Err(format!("the pixel array needs room for {} pixels", pb.px.len()));
        }
        let out = std::slice::from_raw_parts_mut(out, pb.px.len());
        for (o, p) in out.iter_mut().zip(pb.px.iter()) {
            *o = 0xff00_0000u32 | (p.0 as u32) << 16 | (p.1 as u32) << 8 | p.2 as u32;
        }
        Ok(pb.h as i32)
    })
}

/// Writes the 13 HUD numbers to `out`, NaN where a sensor or target is missing: elapsed s, distance
/// m, gain m, speed m/s, watts, cadence rpm, heart rate bpm, grade (fraction), ERG target watts,
/// seconds left in the step, workout length s, the step's index and whether the step rides a flat
/// road (1 or 0; NaN after the last step or on a free ride).
#[no_mangle]
pub unsafe extern "C" fn spin_stats(handle: *mut Session, out: *mut f64) -> i32 {
    guard(-1, || {
        let s = session(handle)?;
        let r = &s.ride;
        let step = s.workout.as_ref().map(|w| w.at(r.elapsed));
        fill(out, 13, &[
            r.elapsed,
            r.distance,
            r.gain,
            r.speed,
            r.watts.unwrap_or(f64::NAN),
            r.cadence.unwrap_or(f64::NAN),
            r.hr.unwrap_or(f64::NAN),
            s.route.at(r.distance).grade,
            step.as_ref().and_then(|v| v.watts).map_or(f64::NAN, |w| w as f64),
            step.as_ref().map_or(f64::NAN, |v| v.remaining),
            s.workout.as_ref().map_or(f64::NAN, |w| w.duration()),
            step.as_ref().and_then(|v| v.index).map_or(f64::NAN, |i| i as f64),
            step.as_ref().filter(|v| v.index.is_some()).map_or(f64::NAN, |v| v.flat_road as u8 as f64),
        ])
    })
}

/// The current workout step's name ("Work", "Recovery"), or "" on a free ride. Null on failure.
#[no_mangle]
pub unsafe extern "C" fn spin_step_label(handle: *mut Session) -> *mut c_char {
    guard(std::ptr::null_mut(), || {
        let s = session(handle)?;
        Ok(new_string(&s.workout.as_ref().map(|w| w.at(s.ride.elapsed).label).unwrap_or_default()))
    })
}

/// Frees the session. The handle is invalid afterwards.
#[no_mangle]
pub unsafe extern "C" fn spin_close(handle: *mut Session) {
    if !handle.is_null() {
        drop(Box::from_raw(handle));
    }
}
