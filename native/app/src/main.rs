//! Spinlock: standalone native indoor cycling world for Bluetooth smart trainers.
#![allow(dead_code)]

mod awake;
mod bluetooth;
#[cfg(feature = "gui")]
mod canvas;
mod config;
#[cfg(feature = "gui")]
mod font;
mod gpx;
mod gui;
mod journal;
mod json;
#[cfg(feature = "gui")]
mod setup;
mod strava;
mod time_util;
mod tui;
mod workouts;

use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

static INTERRUPTED: AtomicBool = AtomicBool::new(false);

pub fn interrupted() -> bool {
    INTERRUPTED.load(Ordering::Relaxed)
}

#[cfg(unix)]
extern "C" fn on_signal(_sig: libc::c_int) {
    INTERRUPTED.store(true, Ordering::Relaxed);
}

#[cfg(unix)]
struct SignalGuard {
    prev: [(libc::c_int, libc::sigaction); 3],
}

#[cfg(unix)]
impl SignalGuard {
    fn install() -> Self {
        INTERRUPTED.store(false, Ordering::Relaxed);
        let sigs = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP];
        let mut prev: [(libc::c_int, libc::sigaction); 3] = unsafe { std::mem::zeroed() };
        unsafe {
            let mut sa: libc::sigaction = std::mem::zeroed();
            sa.sa_sigaction = on_signal as *const () as usize;
            libc::sigemptyset(&mut sa.sa_mask);
            // SA_RESETHAND ensures a second signal force-exits; SA_RESTART avoids spurious EINTR.
            sa.sa_flags = libc::SA_RESETHAND | libc::SA_RESTART;
            for (i, &sig) in sigs.iter().enumerate() {
                let mut old: libc::sigaction = std::mem::zeroed();
                libc::sigaction(sig, &sa, &mut old);
                prev[i] = (sig, old);
            }
        }
        Self { prev }
    }
}

#[cfg(unix)]
impl Drop for SignalGuard {
    fn drop(&mut self) {
        unsafe {
            for &(sig, ref old) in &self.prev {
                libc::sigaction(sig, old, std::ptr::null_mut());
            }
        }
    }
}

#[cfg(not(unix))]
struct SignalGuard;

#[cfg(not(unix))]
impl SignalGuard {
    fn install() -> Self {
        INTERRUPTED.store(false, Ordering::Relaxed);
        Self
    }
}

use spinlock_engine::pymath::clock;
use spinlock_engine::ride::DemoSensors;
use spinlock_engine::terrain::{make_route, COURSES};
use spinlock_engine::workout::StepView;
use spinlock_engine::{Ride, Workout};

use crate::bluetooth::{scan_devices, DeviceInfo, Trainer};
use crate::gpx::GpxLog;
use crate::journal::{cached_rides, claim, export_saved, settings_map, Journal, JournalWriter};
use crate::time_util::Timestamp;
use crate::tui::Terminal;
use crate::workouts::{load_workout, MAX_WATTS};

const TAGLINE: &str = "Ride real Indiana roads on a smart trainer.";

#[derive(Clone, Default)]
struct Args {
    demo: bool,
    trainer: Option<String>,
    scan: bool,
    gui: bool,
    terminal: bool,
    gui_stats: bool,
    hr: Option<String>,
    route: String,
    route_set: bool,
    seed: Option<i64>,
    workout: Option<String>,
    ftp: Option<i64>,
    mass: Option<f64>,
    cda: Option<f64>,
    output: Option<PathBuf>,
    duration: Option<f64>,
    fast: bool,
    resume: Option<String>,
    strava_link: bool,
    strava_unlink: bool,
    strava_upload: Option<PathBuf>,
    engine_version: bool,
    help: bool,
}

fn print_help() {
    let courses: Vec<&str> = COURSES.iter().map(|(k, _)| *k).collect();
    println!(
        "usage: spinlock [OPTIONS]\n\n\
         Spinlock: {TAGLINE}\n\
         Without options it opens the course menu window, or the terminal menu if there is no screen.\n\n\
         options:\n\
         \x20 --demo                       ride with simulated trainer and HR data\n\
         \x20 --trainer NAME_OR_ADDRESS    connect to this FTMS smart trainer\n\
         \x20 --scan                       list nearby Bluetooth devices and exit\n\
         \x20 --gui                        open the window: on the course menu, or straight into a ride\n\
         \x20                              with --demo, --trainer or --resume\n\
         \x20 --terminal                   open the terminal menu\n\
         \x20 --gui-stats                  print GUI frame rate every five seconds\n\
         \x20 --hr NAME_OR_ADDRESS         pair a separate heart-rate monitor\n\
         \x20 --route COURSE               course ({}) [default: kerber]\n\
         \x20 --seed INT                   ride a certain random route again\n\
         \x20 --workout INTERVALS_OR_FILE  intervals, a JOIN .fit file, or a .zwo file\n\
         \x20 --ftp WATTS                  functional threshold power in watts\n\
         \x20 --mass KG                    rider plus bike mass in kg\n\
         \x20 --cda M2                     drag area in m^2\n\
         \x20 --output PATH                new GPX path (default: timestamped file in exports/)\n\
         \x20 --duration SECONDS           finish after this many active seconds\n\
         \x20 --fast                       run a finite demo without waiting in real time\n\
         \x20 --resume [RIDE.spin]         carry on a stopped or crashed ride (default: latest)\n\
         \x20 --strava-link                connect your own Strava API app and exit\n\
         \x20 --strava-unlink              disconnect Strava and exit\n\
         \x20 --strava-upload RIDE.gpx     upload a saved ride to Strava and exit\n\
         \x20 --engine-version             print native engine version and exit\n\
         \x20 -h, --help                   show this help message and exit",
        courses.join(", ")
    );
}

fn parse_args(raw: &[String]) -> Result<Args, String> {
    let mut a = Args { route: "kerber".into(), ..Args::default() };
    let mut i = 0;
    let next_val = |flag: &str, idx: &mut usize| -> Result<String, String> {
        *idx += 1;
        raw.get(*idx).cloned().ok_or_else(|| format!("{flag} requires a value."))
    };
    while i < raw.len() {
        match raw[i].as_str() {
            "-h" | "--help" => a.help = true,
            "--engine-version" => a.engine_version = true,
            "--demo" => a.demo = true,
            "--scan" => a.scan = true,
            "--gui" => a.gui = true,
            "--terminal" => a.terminal = true,
            "--gui-stats" => a.gui_stats = true,
            "--fast" => a.fast = true,
            "--strava-link" => a.strava_link = true,
            "--strava-unlink" => a.strava_unlink = true,
            "--trainer" => a.trainer = Some(next_val("--trainer", &mut i)?),
            "--hr" => a.hr = Some(next_val("--hr", &mut i)?),
            "--route" => {
                let v = next_val("--route", &mut i)?;
                if !COURSES.iter().any(|(k, _)| *k == v) {
                    return Err(format!("Unknown route '{v}'."));
                }
                a.route = v;
                a.route_set = true;
            }
            "--seed" => {
                let v = next_val("--seed", &mut i)?;
                a.seed = Some(v.parse().map_err(|_| "--seed must be an integer.".to_string())?);
            }
            "--workout" => a.workout = Some(next_val("--workout", &mut i)?),
            "--ftp" => {
                let v = next_val("--ftp", &mut i)?;
                a.ftp = Some(v.parse().map_err(|_| "--ftp must be a whole number of watts.".to_string())?);
            }
            "--mass" => {
                let v = next_val("--mass", &mut i)?;
                a.mass = Some(v.parse().map_err(|_| "--mass must be a number.".to_string())?);
            }
            "--cda" => {
                let v = next_val("--cda", &mut i)?;
                a.cda = Some(v.parse().map_err(|_| "--cda must be a number.".to_string())?);
            }
            "--output" => a.output = Some(PathBuf::from(next_val("--output", &mut i)?)),
            "--duration" => {
                let v = next_val("--duration", &mut i)?;
                a.duration = Some(v.parse().map_err(|_| "--duration must be a number.".to_string())?);
            }
            "--strava-upload" => a.strava_upload = Some(PathBuf::from(next_val("--strava-upload", &mut i)?)),
            "--resume" => {
                if let Some(next) = raw.get(i + 1) {
                    if !next.starts_with('-') {
                        i += 1;
                        a.resume = Some(next.clone());
                    } else {
                        a.resume = Some("latest".into());
                    }
                } else {
                    a.resume = Some("latest".into());
                }
            }
            other => return Err(format!("Unrecognized option: {other}")),
        }
        i += 1;
    }
    let modes = usize::from(a.demo) + usize::from(a.trainer.is_some()) + usize::from(a.scan);
    if modes > 1 {
        return Err("--demo, --trainer and --scan are mutually exclusive.".into());
    }
    if a.terminal && raw.len() > 1 {
        return Err("--terminal opens the terminal menu and takes no other options.".into());
    }
    Ok(a)
}

pub struct RideControl<'a> {
    trainer: Option<&'a Trainer>,
    last_mode: Option<(&'static str, Option<i64>)>,
    last_change: f64,
    step_index: Option<usize>,
}

impl<'a> RideControl<'a> {
    pub fn new(trainer: Option<&'a Trainer>) -> Self {
        Self { trainer, last_mode: None, last_change: f64::NEG_INFINITY, step_index: None }
    }

    pub fn reset(&mut self) {
        self.last_mode = None;
    }

    pub fn apply(&mut self, step: Option<&StepView>, grade: f64, elapsed: f64) -> Result<(&'static str, Option<i64>), String> {
        let (mode, val) = if let Some(w) = step.and_then(|s| s.watts) {
            let watts = match self.trainer {
                Some(t) => t.supported_power(w as f64)? as i64,
                None => w,
            };
            ("ERG", Some(watts))
        } else if self.trainer.is_none_or(|t| t.can_simulate) {
            let g = if step.is_some_and(|s| s.flat_road) { 0.0 } else { (grade * 1000.0).round() / 1000.0 };
            ("SLOPE", Some((g * 1000.0).round() as i64))
        } else {
            ("METERS ONLY", None)
        };

        let index = step.and_then(|s| s.index);
        if self.last_mode != Some((mode, val)) {
            let boundary = self.last_mode.is_none()
                || self.last_mode.map(|(m, _)| m) != Some(mode)
                || self.step_index != index;
            if boundary || elapsed - self.last_change >= 1.0 {
                if let Some(t) = self.trainer {
                    match mode {
                        "ERG" => t.set_power(val.unwrap_or(0) as i16)?,
                        "SLOPE" => t.set_grade(val.unwrap_or(0) as f64 / 1000.0)?,
                        _ => t.free_ride()?,
                    }
                }
                self.last_mode = Some((mode, val));
                self.last_change = elapsed;
            }
        }
        self.step_index = index;
        Ok((mode, if mode == "ERG" { val } else { None }))
    }
}

fn preflight(workout: Option<&Workout>, trainer: Option<&Trainer>) -> Result<(), String> {
    let (Some(w), Some(t)) = (workout, trainer) else {
        return Ok(());
    };
    for step in &w.steps {
        if let (Some(a), Some(b)) = (step.start_watts, step.end_watts) {
            if !t.can_erg() {
                return Err("This trainer does not support ERG target power.".into());
            }
            t.supported_power(a.round())?;
            t.supported_power(b.round())?;
        }
    }
    Ok(())
}

fn print_devices(devices: &[DeviceInfo]) {
    for (i, d) in devices.iter().enumerate() {
        let roles = if d.roles.is_empty() { "unknown services".to_string() } else { d.roles.join(", ") };
        println!("  [{:2}]  {}  |  {}  |  {}", i + 1, d.name, roles, d.address);
    }
}

fn prompt(msg: &str) -> String {
    print!("{msg}");
    let _ = std::io::stdout().flush();
    let mut s = String::new();
    let _ = std::io::stdin().read_line(&mut s);
    s.trim().to_string()
}

fn find_resumable(spec: &str) -> Result<Journal, String> {
    if spec == "latest" {
        for (_, candidate) in cached_rides(Path::new("exports")) {
            if let Ok(saved) = journal::read(&candidate) {
                if !saved.samples.is_empty() && !saved.finished() && !saved.expired() && saved.owns_gpx() && !journal::busy(&candidate) {
                    return Ok(saved);
                }
            }
        }
        return Err("No saved ride to resume in exports/.".into());
    }
    let path = Path::new(spec);
    let saved = journal::read(path)?;
    if saved.finished() {
        let _ = export_saved(path, true, false);
        return Err(format!("The workout in {spec} is already complete."));
    }
    if saved.expired() {
        if let Some(target) = export_saved(path, false, true)? {
            return Err(format!("{spec} started too long ago to continue. Its GPX is finished in {}.", target.display()));
        }
    }
    Ok(saved)
}

fn garage(args: &mut Args) -> Result<Option<Journal>, String> {
    println!(
        "\n  .--------------------------------------------------.\n\
         \x20 |     __o       SPINLOCK       //  TERMINAL WORLD  |\n\
         \x20 |   _ \\<_       ================================== |\n\
         \x20 |  (_)/(_)      Indiana Roads | ERG | JOIN FIT     |\n\
         \x20 |  {TAGLINE:<46}  |\n\
         \x20 '--------------------------------------------------'\n\n\
         \x20   [1]  Pair a Bluetooth trainer\n\
         \x20   [2]  Ride a simulated demo"
    );
    let saved = find_resumable("latest").ok();
    if let Some(ref j) = saved {
        println!("    [3]  Resume {}", j.summary());
    }
    println!("    [q]  Exit\n");
    let choice = prompt(if saved.is_some() { "Start [1/2/3/q] > " } else { "Start [1/2/q] > " }).to_lowercase();
    if choice.is_empty() || choice == "q" {
        std::process::exit(0);
    }
    if choice == "3" {
        if let Some(j) = saved {
            return Ok(Some(j));
        }
    }
    if choice != "1" && choice != "2" {
        return Err("Choose 1 for a trainer or 2 for a demo.".into());
    }
    args.demo = choice == "2";
    for (i, (_, name)) in COURSES.iter().enumerate() {
        println!("  [{}] {name}", i + 1);
    }
    let c = prompt("Course number [1] > ");
    let idx: usize = if c.is_empty() { 1 } else { c.parse().map_err(|_| "Invalid course number.".to_string())? };
    if idx < 1 || idx > COURSES.len() {
        return Err(format!("Choose a course from 1 to {}.", COURSES.len()));
    }
    args.route = COURSES[idx - 1].0.to_string();
    let w = prompt("Workout  [Enter] Free ride   [i] Intervals   or FIT/ZWO file path > ");
    args.workout = if w.eq_ignore_ascii_case("i") {
        Some("intervals".into())
    } else if w.is_empty() {
        None
    } else {
        Some(w)
    };
    Ok(None)
}

/// Upload a finished ride and return its Strava address, or what went wrong and how to retry.
fn send_to_strava(path: &Path) -> Result<String, String> {
    strava::upload(path, Duration::from_secs(120), None).or_else(|exc| match &exc.url {
        Some(url) => Ok(url.clone()),
        None => Err(format!(
            "{exc} The ride stays in {}. Retry with: spinlock --strava-upload {}",
            path.display(),
            path.display()
        )),
    })
}

fn upload_strava(path: &Path) -> bool {
    println!("Uploading to Strava...");
    match send_to_strava(path) {
        Ok(url) => println!("On Strava: {url}"),
        Err(ref problem) => {
            eprintln!("Strava: {problem}");
            return false;
        }
    }
    true
}

/// A recorded ride: its GPX file and a line about it.
struct RideDone {
    path: PathBuf,
    summary: String,
}

/// Record one ride, in `ui` if there is a window. `ready` is a trainer that is already connected and stays so.
fn run_ride(
    args: &mut Args,
    mut saved: Option<Journal>,
    mut ui: Option<&mut gui::Ui>,
    ready: Option<&Trainer>,
) -> Result<Option<RideDone>, String> {
    if args.scan {
        let devices = scan_devices()?;
        print_devices(&devices);
        if devices.is_empty() {
            println!("No devices found. Wake the trainer and rescan.");
        }
        return Ok(None);
    }
    if args.demo && args.hr.is_some() {
        return Err("--hr is a live trainer option.".into());
    }
    if args.fast && (!args.demo || (args.duration.is_none() && args.workout.is_none())) {
        return Err("--fast requires --demo with --duration or --workout.".into());
    }

    if let Some(ref j) = saved {
        if args.trainer.is_some() && j.demo() {
            return Err("That ride used demo sensors. Resume it without --trainer.".into());
        }
        args.route = j.route_slug().to_string();
        args.seed = Some(j.seed());
        args.ftp = j.ftp();
        args.mass = Some(j.mass());
        args.cda = Some(j.cda());
        args.demo = j.demo();
        args.workout = j.source();
        if !j.demo() {
            if args.trainer.is_none() {
                args.trainer = j.trainer();
            }
            if args.hr.is_none() {
                args.hr = j.hr();
            }
        }
    } else if args.ftp.is_none() || args.mass.is_none() || args.cda.is_none() {
        let s = config::load()?;
        if args.ftp.is_none() { args.ftp = s.ftp; }
        if args.mass.is_none() { args.mass = Some(s.mass()); }
        if args.cda.is_none() { args.cda = Some(s.drag_area()); }
    }

    let mass = args.mass.unwrap_or(83.0);
    let cda = args.cda.unwrap_or(config::FALLBACK_CDA);
    if !mass.is_finite() || mass <= 0.0 {
        return Err("--mass must be a positive, finite rider-plus-bike mass in kg.".into());
    }
    if !cda.is_finite() || !(cda > 0.0 && cda <= 2.0) {
        return Err("--cda must be a drag area above 0 and at most 2 m².".into());
    }
    if let Some(d) = args.duration {
        if !d.is_finite() || d <= 0.0 {
            return Err("--duration must be a positive, finite number of seconds.".into());
        }
    }
    if let Some(f) = args.ftp {
        if f <= 0 || f > MAX_WATTS {
            return Err("--ftp must be a positive number of watts.".into());
        }
    }
    if args.workout.is_some() && args.ftp.is_none() && saved.is_none() {
        if args.demo {
            args.ftp = Some(200);
        } else if tui::is_tty() && ui.is_none() {
            let raw = prompt("FTP in watts (use your JOIN FTP) > ");
            let v: i64 = raw.parse().map_err(|_| "FTP must be a positive whole number of watts.".to_string())?;
            if v <= 0 || v > MAX_WATTS {
                return Err("FTP must be a positive whole number of watts.".into());
            }
            args.ftp = Some(v);
        } else {
            return Err("Supply --ftp in watts for a live workout.".into());
        }
    }

    let workout = if let Some(ref j) = saved {
        j.workout()
    } else if let Some(ref spec) = args.workout {
        Some(load_workout(spec, args.ftp.unwrap_or(200))?)
    } else {
        None
    };

    let seed = args.seed.unwrap_or_else(|| {
        (SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos() % 1_000_000) as i64
    });
    let route = make_route(&spinlock_engine::default_data_dir(), &args.route, seed)?;

    if !args.demo && args.trainer.is_none() {
        if tui::is_tty() && ui.is_none() {
            println!("Scanning for trainers and heart-rate monitors...");
            let devices = scan_devices()?;
            if devices.is_empty() {
                return Err("No Bluetooth advertisements found. Wake the trainer and check Bluetooth is on.".into());
            }
            print_devices(&devices);
            let t_idx: usize = prompt("Trainer number > ")
                .parse()
                .map_err(|_| "Choose a device number from the list.".to_string())?;
            if t_idx < 1 || t_idx > devices.len() {
                return Err("Choose a device number from the list.".into());
            }
            args.trainer = Some(devices[t_idx - 1].address.clone());
            if args.hr.is_none() {
                let hr_in = prompt("HR strap number [Enter for trainer HR] > ");
                if !hr_in.is_empty() {
                    let h_idx: usize = hr_in.parse().map_err(|_| "Choose a device number from the list.".to_string())?;
                    if h_idx < 1 || h_idx > devices.len() {
                        return Err("Choose a device number from the list.".into());
                    }
                    args.hr = Some(devices[h_idx - 1].address.clone());
                }
            }
        } else {
            return Err("Select --trainer NAME_OR_ADDRESS from --scan, or use --demo.".into());
        }
    }

    let _resume_guard = if let Some(ref j) = saved {
        let g = claim(&j.path)?;
        let fresh = journal::read(&j.path)?;
        if fresh.identity() != j.identity() {
            return Err(format!("{} changed after it was chosen.", j.path.display()));
        }
        if !fresh.owns_gpx() {
            return Err(format!("{} belongs to another ride.", fresh.gpx().display()));
        }
        saved = Some(fresh);
        Some(g)
    } else {
        None
    };

    // A window holds its own guard for as long as it is open.
    let sig_guard = ui.is_none().then(SignalGuard::install);
    let own = if args.demo || ready.is_some() {
        None
    } else {
        let sel = args.trainer.clone().unwrap();
        let hr = args.hr.clone();
        let _ = writeln!(std::io::stdout(), "Connecting to {sel}...");
        Some(match ui.as_deref_mut() {
            Some(ui) => {
                let detail = format!("{sel}. Keep pedaling so it stays awake. Esc cancels.");
                let cancel = Arc::new(AtomicBool::new(false));
                match ui.wait("Connecting", &detail, Some(Arc::clone(&cancel)), move || Trainer::connect(sel, hr, cancel)) {
                    Some(result) => result?,
                    None => return Ok(None),
                }
            }
            None => Trainer::connect(sel, hr, Arc::default())?,
        })
    };
    let trainer = ready.or(own.as_ref());
    preflight(workout.as_ref(), trainer)?;

    let now = Timestamp::now();
    let prefix = if args.demo { "demo" } else { "ride" };
    let path = if let Some(ref j) = saved {
        j.gpx()
    } else if let Some(ref out) = args.output {
        out.clone()
    } else {
        PathBuf::from("exports").join(format!("{prefix}-{}.gpx", now.file_stamp()))
    };
    if path.extension().and_then(|e| e.to_str()) == Some("spin") {
        return Err("--output cannot end in .spin; that name is kept for the ride journal.".into());
    }
    let journal_path = saved.as_ref().map(|j| j.path.clone()).unwrap_or_else(|| path.with_extension("spin"));
    let _new_guard = if saved.is_none() { Some(claim(&journal_path)?) } else { None };

    let ride_name = match workout.as_ref() {
        Some(w) => format!("{} / {}", route.name, w.name),
        None => route.name.clone(),
    };

    let (mut ride, mut log, mut recorder, origin) = if let Some(ref j) = saved {
        let mut r = j.ride();
        r.speed = 0.0;
        let start = j.start()?;
        let mut gpx_log = GpxLog::create(path.clone(), j.name(), args.demo, start, true)?;
        journal::replay(j, &route, &mut gpx_log)?;
        let rec = JournalWriter::resume(journal_path.clone())?;
        gpx_log.new_segment = true;
        let last_ts = j.samples.last().map(|s| start.add_secs(s.wall + 1.0)).unwrap_or(start);
        let orig = if now > last_ts { now } else { last_ts };
        (r, gpx_log, rec, orig)
    } else {
        let gpx_log = GpxLog::create(path.clone(), &ride_name, args.demo, now, false)?;
        let smap = settings_map(
            &args.route,
            &route.name,
            seed,
            workout.as_ref(),
            args.workout.as_deref(),
            args.ftp,
            mass,
            cda,
            args.demo,
            args.trainer.as_deref(),
            args.hr.as_deref(),
            &path,
            now,
        );
        let rec = JournalWriter::create(journal_path.clone(), smap)?;
        (Ride::default(), gpx_log, rec, now)
    };

    let _ = writeln!(
        std::io::stdout(),
        "{} {}  |  {}  |  {}",
        if saved.is_some() { "Resuming" } else { "Recording" },
        ride_name,
        if args.demo { "simulated sensors" } else { "live sensors" },
        path.display()
    );

    let awake = (!args.fast).then(awake::Awake::hold);
    let finished = if args.gui {
        let state = gui::GuiRideState {
            route: &route,
            workout: workout.as_ref(),
            trainer,
            log: &mut log,
            journal_log: Some(&mut recorder),
            ride: &mut ride,
            mass,
            cda,
            ftp: args.ftp.map(|v| v as f64),
            duration: args.duration,
            origin,
            gui_stats: args.gui_stats,
        };
        match ui {
            Some(ui) => gui::run_gui_ride(ui, state)?,
            None => gui::run_headless_gui(state)?,
        }
    } else {
        run_terminal_loop(
            args,
            &route,
            workout.as_ref(),
            trainer,
            &mut log,
            &mut recorder,
            &mut ride,
            mass,
            cda,
            origin,
        )?
    };

    drop(awake);

    if finished && log.count > 0 {
        log.sync()?;
    }
    let count = log.count;
    let out_path = log.path().to_path_buf();
    drop(log);
    drop(recorder);
    // Stop and disconnect BLE before printing so a closed terminal (SIGHUP/EIO) cannot abort cleanup.
    drop(own);
    drop(sig_guard);
    if finished && count > 0 {
        if let Some(parent) = out_path.parent() {
            journal::sync_dir(parent);
        }
        let _ = std::fs::remove_file(&journal_path);
    }
    if count > 0 {
        let summary =
            format!("{} active  |  {:.2} km  |  {:.0} m climbed", clock(ride.elapsed), ride.distance / 1000.0, ride.gain);
        let _ = writeln!(std::io::stdout(), "Saved {}  |  {summary}", out_path.display());
        Ok(Some(RideDone { path: out_path, summary }))
    } else {
        Ok(None)
    }
}

#[allow(clippy::too_many_arguments)]
fn run_terminal_loop(
    args: &Args,
    route: &spinlock_engine::Route,
    workout: Option<&Workout>,
    trainer: Option<&Trainer>,
    log: &mut GpxLog,
    recorder: &mut JournalWriter,
    ride: &mut Ride,
    mass: f64,
    cda: f64,
    origin: Timestamp,
) -> Result<bool, String> {
    let screen = Terminal::enter(!args.fast, args.ftp);
    let mut control = RideControl::new(trainer);
    let mut sensors = DemoSensors::default();
    if let Some(w) = ride.watts {
        sensors.power = w;
        if let Some(h) = ride.hr {
            sensors.pulse = h;
        }
    }
    let mut paused = false;
    let end = (ride.elapsed + args.duration.unwrap_or(f64::INFINITY))
        .min(workout.map_or(f64::INFINITY, Workout::duration));
    let resumed_at = ride.elapsed;
    let start_clock = Instant::now();
    let mut prev_tick = start_clock;
    let mut last_sample = f64::NEG_INFINITY;
    let mut last_time: Option<Timestamp> = None;

    let record = |now: Instant,
                  ride: &Ride,
                  log: &mut GpxLog,
                  recorder: &mut JournalWriter,
                  last_sample: &mut f64,
                  last_time: &mut Option<Timestamp>|
     -> Result<(), String> {
        let offset = if args.fast {
            ride.elapsed - resumed_at
        } else {
            now.duration_since(start_clock).as_secs_f64()
        };
        let stamp = origin.add_secs(offset);
        if last_time.is_none_or(|lt| stamp.diff_secs(lt) >= 0.001) {
            recorder.append(stamp, ride, log.new_segment)?;
            log.append(stamp, route.at(ride.distance), ride.watts, ride.cadence, ride.hr)?;
            *last_time = Some(stamp);
        }
        *last_sample = ride.elapsed;
        Ok(())
    };

    let result = loop {
        if interrupted() {
            break Ok(false);
        }
        if let Some(reason) = trainer.and_then(Trainer::stop_reason) {
            break Err(reason);
        }
        if let Some(key) = screen.key() {
            if key == 'f' || key == 'q' || key == '\x03' {
                break Ok(key == 'f');
            }
            if key == ' ' || key == 'p' {
                if !paused {
                    if last_time.is_some() && ride.elapsed > last_sample + 0.001 {
                        record(prev_tick, ride, log, recorder, &mut last_sample, &mut last_time)?;
                    }
                    if let Some(t) = trainer {
                        t.pause()?;
                    }
                    ride.speed = 0.0;
                    paused = true;
                } else {
                    control.reset();
                    paused = false;
                    log.new_segment = true;
                }
                prev_tick = Instant::now();
            }
        }
        if paused {
            let src = if trainer.is_some() { "LIVE" } else { "DEMO" };
            screen.draw(route, ride, workout, &format!("{src} / PAUSED"), true, None);
            std::thread::sleep(Duration::from_millis(120));
            continue;
        }
        let step = workout.map(|w| w.at(ride.elapsed));
        let grade = route.at(ride.distance).grade;
        let (mode, target) = match control.apply(step.as_ref(), grade, ride.elapsed) {
            Ok(applied) => applied,
            Err(problem) => break Err(problem),
        };
        if last_time.is_none() {
            prev_tick = Instant::now();
            let t = match trainer {
                Some(tr) => tr.telemetry(),
                None => sensors.read(0.0, 0.0, target.map(|v| v as f64), grade),
            };
            (ride.watts, ride.cadence, ride.hr) = t;
            record(prev_tick, ride, log, recorder, &mut last_sample, &mut last_time)?;
        }
        let src = if trainer.is_some() { "LIVE" } else { "DEMO" };
        screen.draw(route, ride, workout, &format!("{src} / {mode}"), false, target);

        let until = (end - ride.elapsed).min(step.as_ref().map_or(f64::INFINITY, |s| s.remaining));
        let delay = (if args.fast { 0.25_f64 } else { 0.1_f64 }).min(until);
        if !args.fast && delay > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(delay));
        }
        let now = Instant::now();
        let dt = if args.fast {
            delay
        } else {
            now.duration_since(prev_tick).as_secs_f64().clamp(0.0, 1.0).min(until)
        };
        prev_tick = now;
        let telemetry = match trainer {
            Some(tr) => tr.telemetry(),
            None => sensors.read(ride.elapsed, dt, target.map(|v| v as f64), grade),
        };
        ride.tick_with_cda(route, mass, dt, telemetry, cda);
        if ride.elapsed - last_sample >= 1.0 {
            record(now, ride, log, recorder, &mut last_sample, &mut last_time)?;
        }
        if ride.elapsed >= end {
            break Ok(workout.is_some_and(|w| ride.elapsed >= w.duration()));
        }
    };

    if last_time.is_some() && ride.elapsed > last_sample + 0.001 {
        let _ = record(prev_tick, ride, log, recorder, &mut last_sample, &mut last_time);
    }
    result
}

fn app_main() -> Result<i32, String> {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    let mut args = parse_args(&raw)?;
    if args.help {
        print_help();
        return Ok(0);
    }
    if args.engine_version {
        println!("spinlock {} (pure Rust native)", env!("CARGO_PKG_VERSION"));
        return Ok(0);
    }
    let _instance = config::only_instance()?;
    if args.gui_stats && !args.gui {
        return Err("--gui-stats requires --gui.".into());
    }
    if args.strava_link {
        strava::link_terminal().map_err(|e| e.to_string())?;
        return Ok(0);
    }
    if args.strava_unlink {
        strava::disconnect().map_err(|e| e.to_string())?;
        println!("Strava disconnected. Your API app keys stay in {}.", strava::path().display());
        return Ok(0);
    }
    if let Some(ref gpx) = args.strava_upload {
        return Ok(if upload_strava(gpx) { 0 } else { 1 });
    }

    let mut saved = None;
    if let Some(ref spec) = args.resume {
        if args.route_set || args.seed.is_some() || args.workout.is_some() || args.ftp.is_some()
            || args.mass.is_some() || args.cda.is_some() || args.output.is_some() || args.demo
        {
            return Err("--resume takes route, seed, workout, ftp, mass, cda, output and demo from the saved ride.".into());
        }
        saved = Some(find_resumable(spec)?);
    }
    if args.gui && args.fast {
        return Err("Use --duration to time a GUI ride. --fast is for offline replay.".into());
    }
    if raw.is_empty() && gui::available() {
        args.gui = true;
    }
    #[cfg(feature = "gui")]
    if args.gui && !args.demo && !args.scan && args.trainer.is_none() && saved.is_none() {
        if gui::headless() {
            return Err("The ride setup needs a screen. Add --demo to ride without one.".into());
        }
        setup::launch(&args)?;
        return Ok(0);
    }
    if (raw.is_empty() || args.terminal) && !args.gui {
        if !tui::is_tty() {
            print_help();
            return Ok(0);
        }
        saved = garage(&mut args)?;
    }

    let mut window = if args.gui && !args.scan && !gui::headless() { Some(gui::Ui::open()?) } else { None };
    let done = run_ride(&mut args, saved, window.as_mut(), None)?;
    drop(window);
    if let Some(done) = done {
        if !done.path.with_extension("spin").exists() && strava::wants_upload(args.demo) {
            upload_strava(&done.path);
        }
    }
    Ok(0)
}

fn main() {
    match app_main() {
        Ok(code) => std::process::exit(code),
        Err(msg) => {
            eprintln!("Spinlock: {msg}");
            std::process::exit(1);
        }
    }
}
