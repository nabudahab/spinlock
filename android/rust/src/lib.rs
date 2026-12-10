//! JNI entry points for `app.spinlock.Engine`. A handle is a boxed ride session: one course, the
//! ride state, the simulated sensors and an optional workout. Every call catches panics and errors
//! and rethrows them as `java.lang.RuntimeException`, returning a harmless fallback value.

use std::ffi::{CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use jni_sys::{jboolean, jdouble, jdoubleArray, jint, jintArray, jlong, jobject, jstring, JNIEnv};
use spinlock_engine::ride::DemoSensors;
use spinlock_engine::terrain::COURSES;
use spinlock_engine::{make_route, render_landscape, Ride, Route, Step, Workout};

struct Session {
    route: Route,
    ride: Ride,
    demo: DemoSensors,
    workout: Option<Workout>,
    ftp: Option<f64>,
    frame: Vec<jint>,
}

unsafe fn throw(env: *mut JNIEnv, message: &str) {
    let class = ((**env).FindClass.unwrap())(env, c"java/lang/RuntimeException".as_ptr());
    let message = CString::new(message.replace('\0', " ")).unwrap_or_default();
    ((**env).ThrowNew.unwrap())(env, class, message.as_ptr());
}

unsafe fn guard<T>(env: *mut JNIEnv, fallback: T, body: impl FnOnce() -> Result<T, String>) -> T {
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
    throw(env, &message);
    fallback
}

unsafe fn string(env: *mut JNIEnv, s: jstring) -> Result<String, String> {
    if s.is_null() {
        return Err("unexpected null string".into());
    }
    let chars = ((**env).GetStringUTFChars.unwrap())(env, s, std::ptr::null_mut());
    if chars.is_null() {
        return Err("out of memory reading a string".into());
    }
    let text = CStr::from_ptr(chars).to_string_lossy().into_owned();
    ((**env).ReleaseStringUTFChars.unwrap())(env, s, chars);
    Ok(text)
}

unsafe fn new_string(env: *mut JNIEnv, text: &str) -> jstring {
    let text = CString::new(text.replace('\0', " ")).unwrap_or_default();
    ((**env).NewStringUTF.unwrap())(env, text.as_ptr())
}

unsafe fn doubles(env: *mut JNIEnv, array: jdoubleArray) -> Result<Vec<f64>, String> {
    if array.is_null() {
        return Err("unexpected null array".into());
    }
    let mut values = vec![0.0; ((**env).GetArrayLength.unwrap())(env, array) as usize];
    ((**env).GetDoubleArrayRegion.unwrap())(env, array, 0, values.len() as jint, values.as_mut_ptr());
    Ok(values)
}

unsafe fn fill(env: *mut JNIEnv, out: jdoubleArray, values: &[f64]) -> Result<(), String> {
    if out.is_null() || (((**env).GetArrayLength.unwrap())(env, out) as usize) < values.len() {
        return Err(format!("the array needs room for {} values", values.len()));
    }
    ((**env).SetDoubleArrayRegion.unwrap())(env, out, 0, values.len() as jint, values.as_ptr());
    Ok(())
}

unsafe fn session<'a>(handle: jlong) -> Result<&'a mut Session, String> {
    (handle as *mut Session).as_mut().ok_or_else(|| "the ride session is closed".into())
}

fn optional(value: f64) -> Option<f64> {
    value.is_finite().then_some(value)
}

/// `courses()`: the course keys and names, one `key<TAB>name` line each, in the desktop order.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_courses(env: *mut JNIEnv, _this: jobject) -> jstring {
    let lines: Vec<String> = COURSES.iter().map(|(key, name)| format!("{key}\t{name}")).collect();
    new_string(env, &lines.join("\n"))
}

/// `open(dataDir, course, seed)`: load a course (or the seeded "rolling" circuit) and start a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_open(
    env: *mut JNIEnv,
    _this: jobject,
    data_dir: jstring,
    course: jstring,
    seed: jlong,
) -> jlong {
    guard(env, 0, || {
        let route = make_route(Path::new(&string(env, data_dir)?), &string(env, course)?, seed)?;
        let session = Session {
            route,
            ride: Ride::default(),
            demo: DemoSensors::default(),
            workout: None,
            ftp: None,
            frame: Vec::new(),
        };
        Ok(Box::into_raw(Box::new(session)) as jlong)
    })
}

/// `useIntervals(session, ftp)`: ride the built-in interval session with ERG targets from `ftp` watts.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_useIntervals(env: *mut JNIEnv, _this: jobject, handle: jlong, ftp: jdouble) {
    guard(env, (), || {
        let s = session(handle)?;
        if ftp.is_nan() || ftp <= 0.0 {
            return Err("FTP must be a positive number of watts".into());
        }
        s.workout = Some(Workout::intervals(ftp));
        s.ftp = Some(ftp);
        Ok(())
    })
}

/// `useWorkout(session, ftp, name, labels, numbers)`: ride saved workout steps, as a ride journal
/// stores them. `labels` holds one step label per line; `numbers` holds duration s, start watts,
/// end watts (NaN for self-paced) and flat road (0 or 1) for each step. `ftp` <= 0 means none.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_useWorkout(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    ftp: jdouble,
    name: jstring,
    labels: jstring,
    numbers: jdoubleArray,
) {
    guard(env, (), || {
        let s = session(handle)?;
        let labels = string(env, labels)?;
        let numbers = doubles(env, numbers)?;
        let labels: Vec<&str> = labels.split('\n').collect();
        if numbers.len() != labels.len() * 4 {
            return Err("each workout step needs a label and four numbers".into());
        }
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
        s.workout = Some(Workout::new(&string(env, name)?, steps)?);
        s.ftp = (ftp > 0.0).then_some(ftp);
        Ok(())
    })
}

/// `workoutLabels(session)`: the workout name, then one step label per line; "" on a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_workoutLabels(env: *mut JNIEnv, _this: jobject, handle: jlong) -> jstring {
    guard(env, std::ptr::null_mut(), || {
        let s = session(handle)?;
        let text = s.workout.as_ref().map_or(String::new(), |w| {
            std::iter::once(w.name.as_str()).chain(w.steps.iter().map(|step| step.label.as_str())).collect::<Vec<_>>().join("\n")
        });
        Ok(new_string(env, &text))
    })
}

/// `workoutNumbers(session)`: four numbers per step, as `useWorkout` takes them; empty on a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_workoutNumbers(env: *mut JNIEnv, _this: jobject, handle: jlong) -> jdoubleArray {
    guard(env, std::ptr::null_mut(), || {
        let s = session(handle)?;
        let numbers: Vec<f64> = s.workout.iter().flat_map(|w| &w.steps).flat_map(|step| {
            [step.duration, step.start_watts.unwrap_or(f64::NAN), step.end_watts.unwrap_or(f64::NAN), step.flat_road as u8 as f64]
        }).collect();
        let array = ((**env).NewDoubleArray.unwrap())(env, numbers.len() as jint);
        if array.is_null() {
            return Err("out of memory".into());
        }
        ((**env).SetDoubleArrayRegion.unwrap())(env, array, 0, numbers.len() as jint, numbers.as_ptr());
        Ok(array)
    })
}

/// `routeName(session)`: the course's display name, such as "Kerber Hill (West Lafayette)".
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_routeName(env: *mut JNIEnv, _this: jobject, handle: jlong) -> jstring {
    guard(env, std::ptr::null_mut(), || Ok(new_string(env, &session(handle)?.route.name)))
}

/// `routeInfo(session, out)`: the lap length in m and the climbing in one lap in m.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_routeInfo(env: *mut JNIEnv, _this: jobject, handle: jlong, out: jdoubleArray) {
    guard(env, (), || {
        let route = &session(handle)?.route;
        fill(env, out, &[route.length, route.gain_between(0.0, route.length)])
    })
}

/// `elevations(session, out)`: the elevation at `out.size` evenly spaced points over one lap.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_elevations(env: *mut JNIEnv, _this: jobject, handle: jlong, out: jdoubleArray) {
    guard(env, (), || {
        let route = &session(handle)?.route;
        if out.is_null() {
            return Err("unexpected null array".into());
        }
        let n = ((**env).GetArrayLength.unwrap())(env, out).max(2) as usize;
        let values: Vec<f64> = (0..n).map(|i| route.at(route.length * i as f64 / (n - 1) as f64).elevation).collect();
        fill(env, out, &values)
    })
}

/// `position(session, distance, out)`: latitude, longitude and elevation `distance` m into the ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_position(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    distance: jdouble,
    out: jdoubleArray,
) {
    guard(env, (), || {
        let p = session(handle)?.route.at(distance);
        fill(env, out, &[p.lat, p.lon, p.elevation])
    })
}

/// `setRide(session, elapsed, distance, gain, watts, cadence, hr)`: place the ride, standing still,
/// for a preview or a resumed ride. NaN marks a missing reading. Demo sensors carry on from the
/// given power and heart rate.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn Java_app_spinlock_Engine_setRide(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    elapsed: jdouble,
    distance: jdouble,
    gain: jdouble,
    watts: jdouble,
    cadence: jdouble,
    hr: jdouble,
) {
    guard(env, (), || {
        let s = session(handle)?;
        let (watts, cadence, hr) = (optional(watts), optional(cadence), optional(hr));
        s.ride = Ride { elapsed, distance, gain, speed: 0.0, watts, cadence, hr };
        s.demo = match watts {
            Some(power) => DemoSensors::resumed(power, hr.unwrap_or(105.0)),
            None => DemoSensors::default(),
        };
        Ok(())
    })
}

/// `stop(session)`: bring the rider to a standstill, as pausing does.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_stop(env: *mut JNIEnv, _this: jobject, handle: jlong) {
    guard(env, (), || {
        session(handle)?.ride.speed = 0.0;
        Ok(())
    })
}

/// `tickDemo(session, seconds, mass, cda)`: advance the ride with the simulated trainer and HR strap.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_tickDemo(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    seconds: jdouble,
    mass: jdouble,
    cda: jdouble,
) {
    guard(env, (), || {
        let s = session(handle)?;
        if mass.is_nan() || cda.is_nan() || mass <= 0.0 || cda <= 0.0 {
            return Err("mass and CdA must be positive".into());
        }
        let grade = s.route.at(s.ride.distance).grade;
        let target = s.workout.as_ref().and_then(|w| w.at(s.ride.elapsed).watts).map(|w| w as f64);
        let telemetry = s.demo.read(s.ride.elapsed, seconds, target, grade);
        s.ride.tick(&s.route, mass, cda, seconds, telemetry);
        Ok(())
    })
}

/// `tickLive(session, seconds, mass, cda, watts, cadence, hr)`: advance the ride with readings
/// from a real trainer and strap. NaN marks a missing reading, which counts as no power.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn Java_app_spinlock_Engine_tickLive(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    seconds: jdouble,
    mass: jdouble,
    cda: jdouble,
    watts: jdouble,
    cadence: jdouble,
    hr: jdouble,
) {
    guard(env, (), || {
        let s = session(handle)?;
        if mass.is_nan() || cda.is_nan() || mass <= 0.0 || cda <= 0.0 {
            return Err("mass and CdA must be positive".into());
        }
        s.ride.tick(&s.route, mass, cda, seconds, (optional(watts), optional(cadence), optional(hr)));
        Ok(())
    })
}

/// `render(session, paused, width, rows, out)`: draw the world without its rider, `rows`
/// half-block rows tall, into `out` as ARGB pixels (`width * rows * 2` of them). Returns the pixel height.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_render(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    paused: jboolean,
    width: jint,
    rows: jint,
    out: jintArray,
) -> jint {
    guard(env, 0, || {
        let s = session(handle)?;
        if width < 1 || rows < 1 {
            return Err("the world needs a positive size".into());
        }
        let pb = render_landscape(&s.route, &s.ride, s.workout.as_ref(), paused != 0, width as i64, rows as i64, s.ftp);
        s.frame.clear();
        s.frame.extend(pb.px.iter().map(|p| (0xff00_0000u32 | (p.0 as u32) << 16 | (p.1 as u32) << 8 | p.2 as u32) as jint));
        let len = s.frame.len() as jint;
        if out.is_null() || ((**env).GetArrayLength.unwrap())(env, out) < len {
            return Err(format!("the pixel array needs room for {len} pixels"));
        }
        ((**env).SetIntArrayRegion.unwrap())(env, out, 0, len, s.frame.as_ptr());
        Ok(pb.h as jint)
    })
}

/// `stats(session, out)`: the live numbers for the HUD, NaN where a sensor or target is missing:
/// elapsed s, distance m, gain m, speed m/s, watts, cadence rpm, heart rate bpm, grade (fraction),
/// ERG target watts, seconds left in the step, workout length s, the step's index and whether the
/// step rides a flat road (1 or 0; NaN after the last step or on a free ride).
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_stats(env: *mut JNIEnv, _this: jobject, handle: jlong, out: jdoubleArray) {
    guard(env, (), || {
        let s = session(handle)?;
        let r = &s.ride;
        let step = s.workout.as_ref().map(|w| w.at(r.elapsed));
        fill(env, out, &[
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

/// `stepLabel(session)`: the current workout step's name ("Work", "Recovery"), or "" on a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_stepLabel(env: *mut JNIEnv, _this: jobject, handle: jlong) -> jstring {
    guard(env, std::ptr::null_mut(), || {
        let s = session(handle)?;
        let label = s.workout.as_ref().map(|w| w.at(s.ride.elapsed).label).unwrap_or_default();
        Ok(new_string(env, &label))
    })
}

/// `close(session)`: free the session. The handle is invalid afterwards.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_close(_env: *mut JNIEnv, _this: jobject, handle: jlong) {
    if handle != 0 {
        drop(Box::from_raw(handle as *mut Session));
    }
}
