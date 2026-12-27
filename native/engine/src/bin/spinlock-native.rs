//! `spinlock-native`: draw Spinlock frames with the Rust engine, time them, or ride a demo.
//!
//!     spinlock-native frame <course> <metres> [COLSxROWS] [--plain|--256|--rgb] [--workout]
//!     spinlock-native bench [--sizes 120x30,80x16,180x45] [--every 400] [--courses a,b]
//!     spinlock-native demo  [course] [--seconds N] [--workout]
//!
//! The course data is read from `$SPINLOCK_DATA`, or else the checkout's `data`.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use spinlock_engine::ride::DemoSensors;
use spinlock_engine::terrain::COURSES;
use spinlock_engine::{make_route, render, render_world, ColorMode, Ride, Route, Workout};

fn data_dir() -> PathBuf {
    spinlock_engine::default_data_dir()
}

fn open(course: &str) -> Route {
    make_route(&data_dir(), course, 7).unwrap_or_else(|e| {
        eprintln!("spinlock-native: {e}");
        std::process::exit(2)
    })
}

fn size(text: &str) -> (i64, i64) {
    let (w, h) = text.split_once('x').unwrap_or_else(|| usage());
    let dimension = |s: &str| s.parse::<i64>().ok().filter(|n| (1..=8192).contains(n)).unwrap_or_else(|| usage());
    (dimension(w), dimension(h))
}

fn usage() -> ! {
    eprintln!(
        "usage:\n  spinlock-native frame <course> <metres> [COLSxROWS] [--plain|--256|--rgb] [--workout]\n  \
         spinlock-native bench [--sizes 120x30,80x16,180x45] [--every 400] [--courses a,b]\n  \
         spinlock-native demo [course] [--seconds N] [--workout]\n\ncourses: {}",
        COURSES.iter().map(|(k, _)| *k).collect::<Vec<_>>().join(", ")
    );
    std::process::exit(2)
}

/// A representative mid-ride state at `distance` metres (the same one the Python tools use).
fn sample_ride(route: &Route, distance: f64) -> Ride {
    Ride {
        elapsed: distance / 7.5,
        distance,
        gain: route.gain_between(0.0, distance),
        speed: 7.5,
        watts: Some(210.0),
        cadence: Some(88.0),
        hr: Some(142.0),
    }
}

fn frame(args: &[String]) {
    let mut positional = Vec::new();
    let mut color = ColorMode::TrueColor;
    let mut workout = None;
    for a in args {
        match a.as_str() {
            "--plain" => color = ColorMode::Plain,
            "--256" => color = ColorMode::Ansi256,
            "--rgb" => color = ColorMode::TrueColor,
            "--workout" => workout = Some(Workout::intervals(250.0)),
            _ if a.starts_with("--") => usage(),
            _ => positional.push(a.clone()),
        }
    }
    if !(2..=3).contains(&positional.len()) {
        usage();
    }
    let route = open(&positional[0]);
    // Beyond this range a metre no longer reliably advances the position.
    let metres = positional[1].parse::<f64>().ok().filter(|d| (0.0..2f64.powi(53)).contains(d)).unwrap_or_else(|| usage());
    let (cols, rows) = positional.get(2).map(|s| size(s)).unwrap_or((120, 30));
    let ride = sample_ride(&route, metres);
    let target = workout.as_ref().and_then(|w: &Workout| w.at(ride.elapsed).watts);
    let mode = if target.is_some() { "DEMO / ERG" } else { "DEMO / SIM" };
    println!("{}", render(&route, &ride, workout.as_ref(), mode, false, cols, rows, color, target, None));
}

struct Stats {
    times: Vec<f64>,
    names: Vec<String>,
}

impl Stats {
    fn line(&self, what: &str) -> String {
        let n = self.times.len() as f64;
        let mean = self.times.iter().sum::<f64>() / n;
        let at = (0..self.times.len()).max_by(|&a, &b| self.times[a].partial_cmp(&self.times[b]).unwrap()).unwrap_or(0);
        let worst = self.times[at];
        let mut sorted = self.times.clone();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
        let p95 = sorted[((n * 0.95) as usize).min(sorted.len() - 1)];
        format!(
            "{what:<26} {:>5} frames  mean {:>7.3} ms  p95 {:>7.3} ms  worst {:>7.3} ms ({})",
            self.times.len(),
            mean,
            p95,
            worst,
            self.names[at]
        )
    }
}

fn bench(args: &[String]) {
    let mut sizes = vec![(120, 30), (80, 16), (180, 45)];
    let mut every = 400.0f64;
    let mut courses: Vec<String> = COURSES.iter().map(|(k, _)| k.to_string()).collect();
    let mut i = 0;
    while i < args.len() {
        let value = args.get(i + 1).cloned().unwrap_or_else(|| usage());
        match args[i].as_str() {
            "--sizes" => sizes = value.split(',').map(size).collect(),
            "--every" => every = value.parse().unwrap_or_else(|_| usage()),
            "--courses" => courses = value.split(',').map(str::to_string).collect(),
            _ => usage(),
        }
        i += 2;
    }
    if !every.is_finite() || every <= 0.0 {
        usage();
    }
    let routes: Vec<Route> = courses.iter().map(|c| open(c)).collect();
    println!("Rust engine, world = the 3D scene only (WxH cells), frame = the whole screen (COLSxROWS terminal)");
    for &(w, h) in &sizes {
        let (mut world, mut full) = (Stats { times: vec![], names: vec![] }, Stats { times: vec![], names: vec![] });
        for route in &routes {
            let mut d = 0.0;
            while d < route.length {
                let ride = sample_ride(route, d);
                let start = Instant::now();
                let pb = render_world(route, &ride, None, false, w, h, None);
                world.times.push(start.elapsed().as_secs_f64() * 1e3);
                world.names.push(format!("{} {d:.0} m", route.name));
                std::hint::black_box(pb);
                let start = Instant::now();
                let text = render(route, &ride, None, "DEMO / SIM", false, w, h, ColorMode::TrueColor, None, None);
                full.times.push(start.elapsed().as_secs_f64() * 1e3);
                full.names.push(format!("{} {d:.0} m", route.name));
                std::hint::black_box(text);
                d += every;
            }
        }
        println!("{}", world.line(&format!("world {w}x{h}")));
        println!("{}", full.line(&format!("frame {w}x{h} truecolor")));
    }
}

/// Terminal size from `stty size`, else $COLUMNS/$LINES, else 120x30.
fn terminal_size() -> (i64, i64) {
    let tty = std::fs::File::open("/dev/tty");
    if let Ok(tty) = tty {
        if let Ok(out) = Command::new("stty").arg("size").stdin(Stdio::from(tty)).output() {
            let text = String::from_utf8_lossy(&out.stdout);
            let mut parts = text.split_whitespace().filter_map(|p| p.parse::<i64>().ok()).filter(|n| (1..=8192).contains(n));
            if let (Some(rows), Some(cols)) = (parts.next(), parts.next()) {
                return (cols, rows);
            }
        }
    }
    let env = |k: &str, d: i64| std::env::var(k).ok().and_then(|v| v.parse().ok()).filter(|n| (1..=8192).contains(n)).unwrap_or(d);
    (env("COLUMNS", 120), env("LINES", 30))
}

fn stty(args: &[&str]) -> Option<String> {
    let tty = std::fs::File::open("/dev/tty").ok()?;
    let out = Command::new("stty").args(args).stdin(Stdio::from(tty)).output().ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).trim().to_string())
}

/// A keyboard-driven demo ride with simulated sensors, like `python -m spinlock --demo`.
fn demo(args: &[String]) {
    let mut course = "kerber".to_string();
    let mut seconds = f64::INFINITY;
    let mut workout = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--seconds" => {
                seconds = args.get(i + 1).and_then(|v| v.parse::<f64>().ok())
                    .filter(|v| v.is_finite() && *v > 0.0).unwrap_or_else(|| usage());
                i += 1;
            }
            "--workout" => workout = Some(Workout::intervals(200.0)),
            a if a.starts_with("--") => usage(),
            a => course = a.to_string(),
        }
        i += 1;
    }
    let route = open(&course);
    let deep = matches!(std::env::var("COLORTERM").as_deref(), Ok("truecolor") | Ok("24bit"));
    let color = if std::env::var_os("NO_COLOR").is_some() {
        ColorMode::Plain
    } else if deep {
        ColorMode::TrueColor
    } else {
        ColorMode::Ansi256
    };
    let saved = stty(&["-g"]);
    if saved.is_some() {
        stty(&["-icanon", "-echo", "-isig", "min", "0", "time", "0"]);
    }
    let mut out = std::io::stdout().lock();
    let _ = write!(out, "\x1b[?1049h\x1b[?25l");
    let mut stdin = std::io::stdin();
    let (mut ride, mut sensors) = (Ride::default(), DemoSensors::default());
    let mut paused = false;
    let mut last = Instant::now();
    let mut draw_ms = Vec::new();
    loop {
        let mut key = [0u8; 1];
        if saved.is_some() && stdin.read(&mut key).unwrap_or(0) == 1 {
            match key[0] {
                b'q' | b'Q' | b'f' | b'F' | 3 => break,
                b' ' | b'p' | b'P' => {
                    paused = !paused;
                    if paused {
                        ride.speed = 0.0;
                    }
                }
                _ => {}
            }
        }
        let active = workout.as_ref().filter(|w| ride.elapsed < w.duration());
        let step = active.map(|w| w.at(ride.elapsed));
        let target = step.as_ref().and_then(|s| s.watts);
        let (cols, rows) = terminal_size();
        let start = Instant::now();
        let mode = if paused { "PAUSED" } else if target.is_some() { "ERG" } else { "SIM" };
        let text = render(&route, &ride, active, &format!("DEMO / {mode}"), paused, cols, rows, color, target, None);
        draw_ms.push(start.elapsed().as_secs_f64() * 1e3);
        // This standalone demo has no ride journal.
        let text = if cols <= 35 {
            text.replace("Q save", "Q quit")
        } else {
            text.replace("[q] save for later", "[q] quit          ").replace("[q] save", "[q] quit")
        };
        if write!(out, "\x1b[?2026h\x1b[H{}\x1b[K\x1b[J\x1b[?2026l", text.replace('\n', "\x1b[K\r\n")).is_err()
            || out.flush().is_err()
        {
            break;
        }
        std::thread::sleep(Duration::from_millis(100));
        let now = Instant::now();
        let dt = (now - last).as_secs_f64().min(1.0);
        last = now;
        if !paused {
            let grade = route.at(ride.distance).grade;
            let telemetry = sensors.read(ride.elapsed, dt, target.map(|t| t as f64), grade);
            ride.tick(&route, 83.0, dt, telemetry);
            if ride.elapsed >= seconds || (saved.is_none() && workout.as_ref().is_some_and(|w| ride.elapsed >= w.duration())) {
                break;
            }
        }
    }
    let _ = write!(out, "\x1b[0m\x1b[?25h\x1b[?1049l");
    let _ = out.flush();
    if let Some(saved) = saved {
        stty(&[saved.as_str()]);
    }
    let mean = draw_ms.iter().sum::<f64>() / draw_ms.len().max(1) as f64;
    let worst = draw_ms.iter().copied().fold(0.0, f64::max);
    let _ = writeln!(
        out,
        "Rode {:.2} km in {} on {} ({} frames, render mean {:.2} ms, worst {:.2} ms)",
        ride.distance / 1000.0,
        spinlock_engine::pymath::clock(ride.elapsed),
        route.name,
        draw_ms.len(),
        mean,
        worst
    );
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("frame") => frame(&args[1..]),
        Some("bench") => bench(&args[1..]),
        Some("demo") => demo(&args[1..]),
        _ => usage(),
    }
}
