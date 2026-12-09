//! JNI entry points for `app.spinlock.Engine`. A handle is a boxed ride session: one course, the
//! ride state and the simulated sensors. Every call catches panics and errors and rethrows them as
//! `java.lang.RuntimeException`, returning a harmless fallback value.

use std::ffi::{CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use jni_sys::{jboolean, jdouble, jdoubleArray, jint, jintArray, jlong, jobject, jstring, JNIEnv};
use spinlock_engine::ride::DemoSensors;
use spinlock_engine::{make_route, render_world, Ride, Route, Workout};

struct Session {
    route: Route,
    ride: Ride,
    demo: DemoSensors,
    workout: Option<Workout>,
    ftp: f64,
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

unsafe fn session<'a>(handle: jlong) -> Result<&'a mut Session, String> {
    (handle as *mut Session).as_mut().ok_or_else(|| "the ride session is closed".into())
}

/// `open(dataDir, course, seed, ftp)`: load a course (or the seeded "rolling" circuit) and start a
/// ride. A positive `ftp` (watts) rides the built-in interval session with ERG targets; 0 is a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_open(
    env: *mut JNIEnv,
    _this: jobject,
    data_dir: jstring,
    course: jstring,
    seed: jlong,
    ftp: jdouble,
) -> jlong {
    guard(env, 0, || {
        let route = make_route(Path::new(&string(env, data_dir)?), &string(env, course)?, seed)?;
        let workout = (ftp > 0.0).then(|| Workout::intervals(ftp));
        let session = Session { route, ride: Ride::default(), demo: DemoSensors::default(), workout, ftp, frame: Vec::new() };
        Ok(Box::into_raw(Box::new(session)) as jlong)
    })
}

/// `tickDemo(session, seconds, mass)`: advance the ride with the simulated trainer and HR strap.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_tickDemo(
    env: *mut JNIEnv,
    _this: jobject,
    handle: jlong,
    seconds: jdouble,
    mass: jdouble,
) {
    guard(env, (), || {
        let s = session(handle)?;
        let grade = s.route.at(s.ride.distance).grade;
        let target = s.workout.as_ref().and_then(|w| w.at(s.ride.elapsed).watts).map(|w| w as f64);
        let telemetry = s.demo.read(s.ride.elapsed, seconds, target, grade);
        s.ride.tick(&s.route, mass, seconds, telemetry);
        Ok(())
    })
}

/// `render(session, paused, width, rows, out)`: draw the world and HUD, `rows` half-block rows
/// tall, into `out` as ARGB pixels (`width * rows * 2` of them). Returns the pixel height.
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
        let pb = render_world(&s.route, &s.ride, s.workout.as_ref(), paused != 0, width as i64, rows as i64,
            s.workout.as_ref().map(|_| s.ftp));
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
/// ERG target watts, seconds left in the step, workout length s.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_stats(env: *mut JNIEnv, _this: jobject, handle: jlong, out: jdoubleArray) {
    guard(env, (), || {
        let s = session(handle)?;
        if out.is_null() || ((**env).GetArrayLength.unwrap())(env, out) < 11 {
            return Err("the stats array needs room for 11 values".into());
        }
        let r = &s.ride;
        let step = s.workout.as_ref().map(|w| w.at(r.elapsed));
        let values = [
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
        ];
        ((**env).SetDoubleArrayRegion.unwrap())(env, out, 0, values.len() as jint, values.as_ptr());
        Ok(())
    })
}

/// `stepLabel(session)`: the current workout step's name ("Work", "Recovery"), or "" on a free ride.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_stepLabel(env: *mut JNIEnv, _this: jobject, handle: jlong) -> jstring {
    guard(env, std::ptr::null_mut(), || {
        let s = session(handle)?;
        let label = s.workout.as_ref().map(|w| w.at(s.ride.elapsed).label).unwrap_or_default();
        let label = CString::new(label.replace('\0', " ")).unwrap_or_default();
        Ok(((**env).NewStringUTF.unwrap())(env, label.as_ptr()))
    })
}

/// `close(session)`: free the session. The handle is invalid afterwards.
#[no_mangle]
pub unsafe extern "C" fn Java_app_spinlock_Engine_close(_env: *mut JNIEnv, _this: jobject, handle: jlong) {
    if handle != 0 {
        drop(Box::from_raw(handle as *mut Session));
    }
}
