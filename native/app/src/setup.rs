//! The window's screens around a ride: the course menu, sensors and workout before it, and the result after it.

mod workout_editor;

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Receiver;
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use spinlock_engine::terrain::{make_route, COURSES};
use spinlock_engine::{Ride, Route};
use winit::keyboard::KeyCode;

use crate::bluetooth::{DeviceInfo, LiveScan, Trainer};
use crate::canvas::{fit, text_width, Canvas, INK, MINT, MUTED, ORANGE, PAPER, SHADE};
use crate::font::{BIG, SMALL};
use crate::gui::{Btn, Input, Look, Ui};
use crate::journal::Journal;
use crate::workouts::{saved_workouts, MAX_WATTS};
use crate::config::{self, Sensor};
use crate::{find_resumable, run_ride, send_to_strava, strava, Args, RideDone};

const REDRAW: Duration = Duration::from_millis(80);
/// Devices listed per page in each sensor column.
const ROWS: usize = 6;
/// Courses per row of the menu.
const COLUMNS: usize = 4;

/// The spot that stands for each course, in the menu and behind its setup.
struct Place {
    key: &'static str,
    /// Metres from the start.
    at: f64,
    /// Where the menu picture zooms in, for a sight beside the road.
    close: Option<(f64, f64)>,
}

const fn place(key: &'static str, at: f64) -> Place {
    Place { key, at, close: None }
}

const PLACES: [Place; 7] = [
    place("kerber", 1605.0),
    place("late-for-class", 1385.0),
    place("nicotine", 29830.0),
    place("sugar-crash", 21030.0),
    place("excommunicated", 81100.0),
    Place { close: Some((0.5, 0.3)), ..place("advanced", 4158.0) },
    place("random", 5000.0),
];

/// A connected trainer and the heart-rate strap paired with it.
struct Link {
    trainer: Trainer,
    info: DeviceInfo,
    strap: Option<DeviceInfo>,
}

/// A search in the background for the remembered sensors. It tries until they connect or it is dropped.
struct Search {
    news: Receiver<Result<Link, String>>,
    cancel: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl Search {
    /// `old` is a link to the same sensors that broke. It is taken down first.
    fn start(info: DeviceInfo, strap: Option<DeviceInfo>, old: Option<Link>) -> Self {
        let (tx, news) = std::sync::mpsc::channel();
        let cancel = Arc::new(AtomicBool::new(false));
        let stop = Arc::clone(&cancel);
        let thread = std::thread::spawn(move || {
            drop(old);
            while !stop.load(Ordering::Relaxed) {
                match Trainer::connect(info.address.clone(), strap.as_ref().map(|s| s.address.clone()), Arc::clone(&stop)) {
                    Ok(trainer) => {
                        let _ = tx.send(Ok(Link { trainer, info, strap }));
                        return;
                    }
                    Err(problem) => {
                        let _ = tx.send(Err(problem));
                    }
                }
                for _ in 0..20 {
                    if !stop.load(Ordering::Relaxed) {
                        std::thread::sleep(Duration::from_millis(100));
                    }
                }
            }
        });
        Self { news, cancel, thread: Some(thread) }
    }
}

impl Drop for Search {
    /// Wait for the search to let go of the sensors, so that the next connection finds them free.
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

struct Start {
    args: Args,
    saved: Option<Journal>,
}

struct Garage {
    args: Args,
    seed: i64,
    /// The chosen course, as an index into `PLACES`.
    at: usize,
    /// Courses loaded so far, in the order of `PLACES`.
    routes: Vec<Option<Route>>,
    /// Whether to open the course menu before the next setup.
    choose: bool,
    workouts: Vec<Option<String>>,
    ftp: i64,
    link: Option<Link>,
    /// The trainer and strap last chosen, kept in the settings file.
    known: Option<(DeviceInfo, Option<DeviceInfo>)>,
    search: Option<Search>,
    /// Why the search has not found them yet.
    trouble: Option<String>,
}

enum Menu {
    Picked,
    Resume,
    Quit,
}

/// Open the window on the course menu and stay in it, ride after ride, until it is closed. A course given with
/// `--route` skips the menu.
pub fn launch(args: &Args) -> Result<(), String> {
    let mut garage = Garage::new(args)?; // outlives the window, which need not stay up while the sensors disconnect
    let mut ui = Ui::open()?;
    while let Some(mut start) = garage.setup(&mut ui)? {
        let trainer = garage.link.as_ref().filter(|_| !start.args.demo).map(|l| &l.trainer);
        let result = run_ride(&mut start.args, start.saved, Some(&mut ui), trainer);
        if garage.link.as_ref().is_some_and(|l| l.trainer.release().is_err() && !l.lost()) {
            garage.link = None;
        }
        if ui.closed() {
            return result.map(|_| ());
        }
        match result {
            Ok(Some(done)) => ride_over(&mut ui, &done, start.args.demo),
            Ok(None) => {}
            Err(problem) => ui.notice("Ride stopped", &problem, "Back"),
        }
        if ui.closed() {
            break;
        }
    }
    Ok(())
}

fn ride_over(ui: &mut Ui, done: &RideDone, demo: bool) {
    let file = std::path::absolute(&done.path).unwrap_or_else(|_| done.path.clone());
    let (summary, file) = (&done.summary, file.display());
    if done.path.with_extension("spin").exists() {
        ui.notice("Saved for later", &format!("{summary}. Choose Resume on the setup screen to carry on."), "Continue");
    } else if strava::wants_upload(demo) {
        let path = done.path.clone();
        let sent = ui.wait("Uploading to Strava", "Esc stops waiting.", None, move || {
            send_to_strava(&path).inspect_err(|problem| eprintln!("Strava: {problem}"))
        });
        let (title, detail) = match sent {
            Some(Ok(url)) => ("On Strava", format!("{summary}. {url}")),
            Some(Err(problem)) => ("Check Strava", problem),
            None => ("Ride saved", format!("{summary}. Not confirmed on Strava. Its GPX file is {file}")),
        };
        ui.notice(title, &detail, "Continue");
    } else {
        ui.notice("Ride saved", &format!("{summary}. Its GPX file is {file}"), "Continue");
    }
}

impl Garage {
    fn new(args: &Args) -> Result<Self, String> {
        let seed = args.seed.unwrap_or_else(random_seed);
        let mut workouts = vec![None, Some("intervals".to_string())];
        if !workouts.contains(&args.workout) {
            workouts.push(args.workout.clone());
        }
        match saved_workouts() {
            Ok(paths) => {
                for path in paths {
                    let workout = Some(path);
                    if !workouts.contains(&workout) {
                        workouts.push(workout);
                    }
                }
            }
            Err(problem) => eprintln!("Could not list saved workouts: {problem}"),
        }
        let settings = config::load()?;
        if args.ftp.is_some_and(|ftp| !(1..=MAX_WATTS).contains(&ftp)) {
            return Err(format!("--ftp must be between 1 and {MAX_WATTS} W."));
        }
        let ftp = args.ftp.or(settings.ftp).unwrap_or(200);
        let known = settings.trainer.map(|t| (recall(t, "trainer"), settings.strap.map(|s| recall(s, "heart-rate"))));
        let at = PLACES.iter().position(|p| p.key == args.route).unwrap_or(0);
        let routes = PLACES.iter().map(|_| None).collect();
        let choose = !args.route_set;
        let mut garage =
            Self { args: args.clone(), seed, at, routes, choose, workouts, ftp, link: None, known, search: None, trouble: None };
        garage.load(at)?;
        Ok(garage)
    }

    fn load(&mut self, course: usize) -> Result<(), String> {
        if self.routes[course].is_none() {
            self.routes[course] = Some(make_route(&spinlock_engine::default_data_dir(), PLACES[course].key, self.seed)?);
        }
        Ok(())
    }

    fn random(&self) -> bool {
        PLACES[self.at].key == "random"
    }

    /// Draw the random course again from `seed`.
    fn reseed(&mut self, seed: i64) -> Result<(), String> {
        self.seed = seed;
        self.routes[self.at] = None;
        self.load(self.at)
    }

    fn route(&self) -> &Route {
        self.routes[self.at].as_ref().expect("the chosen course is loaded")
    }

    fn choose_course(&mut self, course: usize) -> Result<(), String> {
        self.load(course)?;
        self.at = course;
        self.args.route = PLACES[course].key.to_string();
        Ok(())
    }

    /// The start menu: a picture of every course.
    fn courses(&mut self, ui: &mut Ui, saved: Option<&Journal>) -> Result<Menu, String> {
        let count = PLACES.len();
        let mut pictures: Vec<Option<Canvas>> = PLACES.iter().map(|_| None).collect();
        let mut hovered = None;
        // The course and page size the backdrop was drawn for.
        let mut behind = None;
        ui.set_focus(Some(Btn::Course(self.at)));
        loop {
            let pick = match ui.focus() {
                Some(Btn::Course(i)) => i,
                _ => self.at,
            };
            let page = ui.scene();
            let (w, h) = (page.w, page.h);
            if behind != Some((pick, w, h, page.detail)) {
                if let Some(route) = &self.routes[pick] {
                    page.world(route, &Ride { distance: PLACES[pick].at, ..Ride::default() }, None, true, None);
                    behind = Some((pick, w, h, page.detail));
                    ui.keep_backdrop();
                }
            }

            let (gap, columns) = (6, COLUMNS as i32);
            let wide = (w - 8 - gap * (columns - 1)) / columns;
            let tall = (wide * 3 / 4).min((h - 28) / 2 - 25);
            let step = tall + 25;
            let top = 24 + (h - 28 - step * 2).max(0) / 2;
            let page = ui.page();
            page.text("Pick a course", 6, 6, &BIG, PAPER);
            for i in 0..count {
                let (row, column) = (i / COLUMNS, (i % COLUMNS) as i32);
                let in_row = (count - row * COLUMNS).min(COLUMNS) as i32;
                let left = (w - in_row * wide - (in_row - 1) * gap) / 2;
                let (x, y) = (left + column * (wide + gap), top + row as i32 * step);
                ui.hotspot(Btn::Course(i), [x, y, wide, step - 4]);
                let page = ui.canvas();
                let edge = if i == pick { ORANGE } else { INK };
                page.fill(x - 1, y - 1, wide + 2, tall + 2, edge);
                page.fill(x, y, wide, tall, INK);
                if let Some(route) = &self.routes[i] {
                    if pictures[i].as_ref().is_none_or(|p| (p.w, p.h, p.detail) != (wide, tall, page.detail)) {
                        pictures[i] = Some(Canvas::picture(route, PLACES[i].at, wide, tall, page.detail, PLACES[i].close));
                    }
                    if let Some(picture) = &pictures[i] {
                        page.paste(picture, x, y);
                    }
                    let climb = route.gain_between(0.0, route.length);
                    page.text(&format!("{:.0}km {climb:.0}m up", route.length / 1000.0), x, y + tall + 12, &SMALL, MUTED);
                }
                page.text(&fit(short_name(i), wide), x, y + tall + 3, &SMALL, if i == pick { ORANGE } else { PAPER });
            }
            if let Some(ride) = saved {
                ui.button(Btn::Resume, w - 92, 5, 86, &resume_label(ride), Look::Plain);
            }
            ui.show();

            // Load one course between frames, the visible choice first, so the menu opens at once.
            let missing = std::iter::once(pick).chain(0..count).find(|&i| self.routes[i].is_none());
            if let Some(course) = missing {
                self.load(course)?;
            }
            let input = ui.next(Instant::now() + if missing.is_some() { Duration::ZERO } else { REDRAW });
            if ui.closed() {
                return Ok(Menu::Quit);
            }
            // Moving onto a picture chooses it, and the keyboard carries on from there.
            let now = ui.hovered();
            if now != hovered {
                hovered = now;
                if let Some(Btn::Course(_)) = now {
                    ui.set_focus(now);
                }
            }
            let mut go = |to: usize| ui.set_focus(Some(Btn::Course(to.min(count - 1))));
            match input {
                Some(Input::Press(Btn::Course(i))) => {
                    self.choose_course(i)?;
                    return Ok(Menu::Picked);
                }
                Some(Input::Press(Btn::Resume)) => return Ok(Menu::Resume),
                Some(Input::Key(KeyCode::ArrowLeft)) => go(pick.saturating_sub(1)),
                Some(Input::Key(KeyCode::ArrowRight)) => go(pick + 1),
                Some(Input::Key(KeyCode::ArrowUp)) if pick >= COLUMNS => go(pick - COLUMNS),
                Some(Input::Key(KeyCode::ArrowDown)) if pick < COLUMNS => go(pick + COLUMNS),
                Some(Input::Key(KeyCode::Escape)) => return Ok(Menu::Quit),
                _ => {}
            }
        }
    }

    /// Choose a ride. None when the window is closed.
    fn setup(&mut self, ui: &mut Ui) -> Result<Option<Start>, String> {
        let mut saved = find_resumable("latest").ok();
        ui.set_focus(None);
        // The seed being typed.
        let mut typing: Option<String> = None;
        let mut resume = false;
        loop {
            self.seek();
            if std::mem::take(&mut resume) {
                match find_resumable("latest") {
                    Ok(ride) => {
                        self.choose = false;
                        if ride.demo() || self.link.is_some() || self.reconnect(ui, &ride) {
                            return Ok(Some(self.start(Some(ride))));
                        }
                    }
                    Err(problem) => {
                        ui.notice("Nothing to resume", &problem, "Back");
                        saved = None;
                    }
                }
            }
            if std::mem::take(&mut self.choose) {
                match self.courses(ui, saved.as_ref())? {
                    Menu::Picked => ui.set_focus(None),
                    Menu::Resume => {
                        resume = true;
                        self.choose = true; // where to return if there is nothing to resume
                        continue;
                    }
                    Menu::Quit => return Ok(None),
                }
            }
            self.draw(ui, saved.as_ref(), typing.as_deref());
            let input = ui.next(Instant::now() + REDRAW);
            if ui.closed() {
                return Ok(None);
            }
            if self.random() {
                match input {
                    Some(Input::Key(key)) if digit(key).is_some() => {
                        ui.set_focus(None);
                        let text = typing.get_or_insert_default();
                        text.extend(digit(key).filter(|_| text.len() < 9));
                        continue;
                    }
                    Some(Input::Key(KeyCode::Backspace)) if typing.is_some() => {
                        typing.as_mut().map(String::pop);
                        continue;
                    }
                    Some(Input::Key(KeyCode::Escape)) if typing.is_some() => {
                        typing = None;
                        continue;
                    }
                    // Enter, or pressing anything, uses what was typed.
                    Some(Input::Key(KeyCode::Enter) | Input::Press(_)) => {
                        if let Some(seed) = typing.take().and_then(|text| text.parse().ok()) {
                            self.reseed(seed)?;
                        }
                    }
                    _ => {}
                }
            }
            match input {
                Some(Input::Press(Btn::Seed)) => {
                    typing = Some(String::new());
                    ui.set_focus(None);
                }
                Some(Input::Press(Btn::NewSeed)) => self.reseed(random_seed())?,
                Some(Input::Press(Btn::Courses) | Input::Key(KeyCode::Escape)) => self.choose = true,
                Some(Input::Press(Btn::PrevCourse) | Input::Key(KeyCode::ArrowLeft)) => {
                    typing = None;
                    self.choose_course((self.at + PLACES.len() - 1) % PLACES.len())?;
                }
                Some(Input::Press(Btn::NextCourse) | Input::Key(KeyCode::ArrowRight)) => {
                    typing = None;
                    self.choose_course((self.at + 1) % PLACES.len())?;
                }
                Some(Input::Press(Btn::Workout)) => {
                    let at = self.workouts.iter().position(|w| *w == self.args.workout).unwrap_or(0);
                    self.args.workout = self.workouts[(at + 1) % self.workouts.len()].clone();
                }
                Some(Input::Press(Btn::NewWorkout)) => {
                    if let Some(path) = workout_editor::open(ui, self.ftp) {
                        let workout = Some(path);
                        self.workouts.push(workout.clone());
                        self.args.workout = workout;
                    }
                    ui.set_focus(Some(Btn::NewWorkout));
                }
                Some(Input::Press(Btn::FtpDown)) => self.ftp = (self.ftp - 5).max(1),
                Some(Input::Press(Btn::FtpUp)) => self.ftp = (self.ftp + 5).min(MAX_WATTS),
                Some(Input::Press(Btn::SensorReadings | Btn::Sensors)) => self.sensors(ui),
                Some(Input::Press(Btn::Resume)) => resume = true,
                Some(Input::Press(Btn::Start)) => return Ok(Some(self.start(None))),
                _ => {}
            }
        }
    }

    /// Keep up with the connection: take the sensors the search has found, and search for the remembered ones
    /// while there is no link. A link that lost its trainer or its strap is given up, to connect both again.
    fn seek(&mut self) {
        let old = self.link.take_if(|l| l.lost());
        if self.link.is_some() {
            return;
        }
        if let Some(search) = &self.search {
            for news in search.news.try_iter() {
                match news {
                    Ok(link) => self.link = Some(link),
                    Err(problem) => self.trouble = Some(problem),
                }
            }
            if self.link.is_some() {
                self.search = None;
            }
        } else if let Some((trainer, strap)) = &self.known {
            self.trouble = None;
            self.search = Some(Search::start(trainer.clone(), strap.clone(), old));
        }
    }

    /// Connect the sensors of a saved ride. False if that fails or the rider cancels.
    fn reconnect(&mut self, ui: &mut Ui, ride: &Journal) -> bool {
        self.search = None;
        let sensor = |address: String, role| recall(Sensor { name: address.clone(), address }, role);
        let (trainer, strap) = (ride.trainer(), ride.hr());
        let known = self.known.clone().filter(|(t, s)| {
            trainer.as_ref().is_none_or(|a| *a == t.address) && strap == s.as_ref().map(|s| s.address.clone())
        });
        let Some((info, strap)) =
            known.or_else(|| trainer.map(|a| (sensor(a, "trainer"), strap.map(|a| sensor(a, "heart-rate")))))
        else {
            ui.notice("No trainer", "Connect sensors first, then resume.", "Back");
            return false;
        };
        match self.connect(ui, info, strap) {
            Some(Ok(())) => return true,
            Some(Err(problem)) => ui.notice("Could not connect", &problem, "Back"),
            None => {}
        }
        false
    }

    /// The options for the next ride. It uses the connected trainer, unless it resumes a demo.
    fn start(&mut self, saved: Option<Journal>) -> Start {
        let mut args = self.args.clone();
        if saved.is_none() {
            self.args.output = None; // it names one ride
        }
        self.search = None;
        let resumes_demo = saved.as_ref().is_some_and(Journal::demo);
        let link = self.link.as_ref().filter(|_| !resumes_demo);
        args.gui = true;
        args.seed = Some(self.seed);
        args.demo = link.is_none();
        if args.workout.is_some() && saved.is_none() {
            args.ftp = Some(self.ftp);
            if let Ok(mut settings) = config::load() {
                if link.is_some() && settings.ftp != Some(self.ftp) {
                    settings.ftp = Some(self.ftp);
                    let _ = config::save(&settings);
                }
            }
        }
        args.trainer = link.map(|l| l.info.address.clone());
        args.hr = link.and_then(|l| l.strap.as_ref()).map(|s| s.address.clone());
        Start { args, saved }
    }

    /// The course fills the page. Its name is at the top and the choices sit above its line at the bottom.
    fn draw(&self, ui: &mut Ui, saved: Option<&Journal>, typing: Option<&str>) {
        let page = ui.scene();
        let (w, h) = (page.w, page.h);
        let route = self.route();
        let ride = Ride { distance: PLACES[self.at].at, ..Ride::default() };
        page.world(route, &ride, None, true, None);
        ui.keep_backdrop();
        let page = ui.canvas();
        page.dim_floor(76);
        page.horizon(route, ride.distance);

        let name = if self.random() { short_name(self.at) } else { route.name.as_str() };
        let half = text_width(name, &BIG) / 2;
        page.text_center(name, 10, &BIG, PAPER);
        let climb = route.gain_between(0.0, route.length);
        page.text_center(&format!("{:.1}km  {climb:.0}m climbing", route.length / 1000.0), 26, &SMALL, PAPER);
        ui.button(Btn::Courses, 6, 26, 62, "All courses", Look::Plain);
        if self.random() {
            let seed = typing.map_or_else(|| format!("Seed {}", self.seed), |text| format!("Seed {text}_"));
            ui.button(Btn::Seed, w / 2 - 70, 40, 80, &seed, if typing.is_some() { Look::Primary } else { Look::Plain });
            ui.button(Btn::NewSeed, w / 2 + 14, 40, 56, "New route", Look::Plain);
        }
        for (button, arrow, x) in [(Btn::PrevCourse, "<", w / 2 - half - 22), (Btn::NextCourse, ">", w / 2 + half + 6)] {
            let lit = ui.hotspot(button, [x, 6, 16, 20]);
            ui.canvas().text(arrow, x + 4, 10, &BIG, if lit { ORANGE } else { PAPER });
        }

        // Trainer and heart rate open the same screen, so they are one button.
        let lit = ui.hotspot(Btn::SensorReadings, [4, h - 68, w - 104, 22]);
        let (watts, cadence, bpm) = self.link.as_ref().map_or((None, None, None), |l| l.trainer.telemetry());
        let number = |v: Option<f64>| v.map_or("--".to_string(), |v| format!("{v:.0}"));
        let (trainer, live, strap, pulse) = match (&self.link, &self.known) {
            (Some(l), _) => (
                l.info.name.as_str(),
                format!("{}W {}rpm", number(watts), number(cadence)),
                l.strap.as_ref().map_or("from the trainer", |s| s.name.as_str()),
                format!("♥{}", number(bpm)),
            ),
            (None, Some((t, s))) => (
                t.name.as_str(),
                self.search_state(t),
                s.as_ref().map_or("from the trainer", |s| s.name.as_str()),
                s.as_ref().map_or_else(String::new, |s| self.search_state(s)),
            ),
            (None, None) => ("not connected", String::new(), "not connected", String::new()),
        };
        let page = ui.canvas();
        let name = if lit { ORANGE } else if self.link.is_some() { PAPER } else { MUTED };
        for (y, title, value, live) in [(h - 66, "Trainer", trainer, live), (h - 55, "Heart rate", strap, pulse)] {
            page.text(title, 6, y, &SMALL, MUTED);
            page.text(&fit(value, 95), 62, y, &SMALL, name);
            page.text(&live, 162, y, &SMALL, if self.link.is_some() { MINT } else { MUTED });
        }

        let workout = match self.args.workout.as_deref() {
            None => "Free ride".to_string(),
            Some("intervals") => "Intervals".to_string(),
            Some(file) => Path::new(file).file_stem().unwrap_or_default().to_string_lossy().into_owned(),
        };
        let lit = ui.hotspot(Btn::Workout, [4, h - 46, 154, 11]);
        let page = ui.canvas();
        page.text("Workout", 6, h - 44, &SMALL, MUTED);
        page.text(&fit(&workout, 95), 62, h - 44, &SMALL, if lit { ORANGE } else { PAPER });
        if self.args.workout.is_some() {
            page.text("FTP", 6, h - 33, &SMALL, MUTED);
            let watts = format!("{}W", self.ftp);
            page.text(&watts, 76, h - 33, &SMALL, PAPER);
            for (button, sign, x) in [(Btn::FtpDown, "-", 58), (Btn::FtpUp, "+", 76 + text_width(&watts, &SMALL) + 1)] {
                let lit = ui.hotspot(button, [x, h - 35, 13, 12]);
                ui.canvas().text(sign, x + 4, h - 33, &SMALL, if lit { ORANGE } else { PAPER });
            }
        }

        ui.button(Btn::NewWorkout, 158, h - 48, 64, "New workout", Look::Plain);

        let (x, wide) = (w - 92, 86);
        if let Some(ride) = saved {
            ui.button(Btn::Resume, x, h - 68, wide, &resume_label(ride), Look::Plain);
        }
        if self.link.is_some() {
            ui.button(Btn::Start, x, h - 34, wide, "Start ride", Look::Primary);
        } else {
            ui.button(Btn::Start, x, h - 51, wide, "Demo ride", Look::Plain);
            ui.button(Btn::Sensors, x, h - 34, wide, "Connect sensors", Look::Primary);
        }
        ui.show();
    }

    fn search_state(&self, sensor: &DeviceInfo) -> String {
        let missing = |d: &DeviceInfo| self.trouble.as_ref().is_some_and(|t| t.contains(&d.address));
        // The search asks for the trainer first, so only a found trainer leaves the strap missing.
        let strap_missing = self.known.as_ref().and_then(|(_, strap)| strap.as_ref()).is_some_and(missing);
        if missing(sensor) { "not found" } else if strap_missing { "found" } else { "looking" }.into()
    }

    /// Keep the connected sensors in the settings file, to connect them again by itself.
    fn remember(&mut self) {
        let Some(link) = &self.link else { return };
        self.known = Some((link.info.clone(), link.strap.clone()));
        let sensor = |d: &DeviceInfo| Sensor { name: d.name.clone(), address: d.address.clone() };
        let saved = config::load().and_then(|settings| {
            config::save(&config::Settings { trainer: Some(sensor(&link.info)), strap: link.strap.as_ref().map(sensor), ..settings })
        });
        if let Err(problem) = saved {
            eprintln!("The sensors are not remembered: {problem}");
        }
    }

    /// Find and connect a trainer and an optional heart-rate strap.
    fn sensors(&mut self, ui: &mut Ui) {
        self.search = None;
        let chosen = self.link.as_ref().map(|l| (l.info.clone(), l.strap.clone())).or_else(|| self.known.clone());
        let mut trainer = chosen.as_ref().map(|(t, _)| t.address.clone());
        let mut strap = chosen.as_ref().and_then(|(_, s)| s.as_ref()).map(|s| s.address.clone());
        let mut found: Vec<DeviceInfo> = chosen.into_iter().flat_map(|(t, s)| [Some(t), s]).flatten().collect();
        let mut show_all = false;
        let mut page_at = 0;
        let mut problem = String::new();
        let mut scan = LiveScan::start();
        let mut trouble: Option<String> = None;
        let began = Instant::now();
        ui.set_focus(None);
        while !ui.closed() {
            match scan.latest() {
                Some(Ok(devices)) => {
                    merge(&mut found, devices);
                    trouble = None;
                }
                Some(Err(e)) => trouble = Some(e),
                None => {}
            }
            let trainers = listed(&found, "trainer", show_all);
            let straps = listed(&found, "heart-rate", show_all);
            let pages = trainers.len().max(straps.len()).div_ceil(ROWS).max(1);
            page_at %= pages;

            let linked = |d: &DeviceInfo| {
                self.link.as_ref().is_some_and(|l| l.info.address == d.address || l.strap.as_ref().is_some_and(|s| s.address == d.address))
            };
            let dots = ".".repeat(1 + (began.elapsed().as_millis() / 400 % 3) as usize);
            let page = ui.page();
            let (w, h) = (page.w, page.h);
            let (right, column) = (w / 2 + 4, w / 2 - 12);
            page.text("Sensors", 8, 6, &BIG, PAPER);
            match &trouble {
                Some(e) => page.paragraph(&format!("Bluetooth is not ready. Check that it is on. ({e})"), 8, 22, ORANGE, w - 16),
                None => page.paragraph(&format!("Pedal to wake the trainer, and put on the strap{dots}"), 8, 22, MUTED, w - 16),
            };
            page.text("Trainer", 8, 46, &SMALL, MUTED);
            page.text("Heart rate", right, 46, &SMALL, MUTED);
            if trainers.is_empty() {
                page.paragraph("None found yet. Close other apps that use it, or try All devices.", 8, 60, MUTED, column);
            }
            for (row, device) in trainers.iter().skip(page_at * ROWS).take(ROWS).enumerate() {
                let chosen = trainer.as_ref() == Some(&device.address);
                sensor_row(ui, Btn::TrainerRow(page_at * ROWS + row), 8, 58 + row as i32 * 14, column, &device.name, chosen, Some((device, linked(device))));
            }
            sensor_row(ui, Btn::TrainerHr, right, 58, column, "from the trainer", strap.is_none(), None);
            for (row, device) in straps.iter().skip(page_at * ROWS).take(ROWS).enumerate() {
                let chosen = strap.as_ref() == Some(&device.address);
                sensor_row(ui, Btn::HrRow(page_at * ROWS + row), right, 72 + row as i32 * 14, column, &device.name, chosen, Some((device, linked(device))));
            }
            ui.canvas().paragraph(&problem, 8, h - 44, ORANGE, w - 16);
            ui.button(Btn::Back, 8, h - 20, 34, "Back", Look::Plain);
            ui.button(Btn::ShowAll, 46, h - 20, 68, if show_all { "Sensors only" } else { "All devices" }, Look::Plain);
            if pages > 1 {
                ui.button(Btn::More, 118, h - 20, 54, &format!("Page {}/{pages}", page_at + 1), Look::Plain);
            }
            let ready = if trainer.is_some() { Look::Primary } else { Look::Off };
            ui.button(Btn::Connect, w - 74, h - 20, 66, "Connect", ready);
            ui.show();

            match ui.next(Instant::now() + REDRAW) {
                Some(Input::Press(Btn::Back) | Input::Key(KeyCode::Escape)) => return,
                Some(Input::Press(Btn::TrainerRow(i))) => trainer = trainers.get(i).map(|d| d.address.clone()),
                Some(Input::Press(Btn::TrainerHr)) => strap = None,
                Some(Input::Press(Btn::HrRow(i))) => strap = straps.get(i).map(|d| d.address.clone()),
                Some(Input::Press(Btn::ShowAll)) => show_all = !show_all,
                Some(Input::Press(Btn::More)) => page_at += 1,
                Some(Input::Press(Btn::Connect)) => {
                    let pick = |address: &Option<String>| found.iter().find(|d| Some(&d.address) == address.as_ref()).cloned();
                    let Some(info) = pick(&trainer) else { continue };
                    // A trainer that also sends heart rate needs no second connection.
                    let chosen_strap = pick(&strap).filter(|s| s.address != info.address);
                    drop(scan);
                    match self.connect(ui, info, chosen_strap) {
                        Some(Ok(())) => return self.remember(),
                        Some(Err(e)) => problem = e,
                        None => problem.clear(),
                    }
                    if ui.closed() {
                        return;
                    }
                    scan = LiveScan::start();
                }
                _ => {}
            }
        }
    }

    /// Connect the chosen sensors in place of any connected ones. None if the rider cancels.
    fn connect(&mut self, ui: &mut Ui, info: DeviceInfo, strap: Option<DeviceInfo>) -> Option<Result<(), String>> {
        let old = self.link.take();
        let (address, strap_address) = (info.address.clone(), strap.as_ref().map(|s| s.address.clone()));
        let detail = match &strap {
            Some(s) => format!("{} with {}. Keep pedaling so the trainer stays awake. Esc cancels.", info.name, s.name),
            None => format!("{}. Keep pedaling so it stays awake. Esc cancels.", info.name),
        };
        let cancel = Arc::new(AtomicBool::new(false));
        let result = ui.wait("Connecting", &detail, Some(Arc::clone(&cancel)), move || {
            drop(old);
            Trainer::connect(address, strap_address, cancel)
        })?;
        Some(result.map(|trainer| self.link = Some(Link { trainer, info, strap })))
    }
}

impl Link {
    fn lost(&self) -> bool {
        self.trainer.stop_reason().is_some() || self.trainer.strap_lost()
    }
}

/// A remembered sensor as the lists show it until the scan hears it.
fn recall(sensor: Sensor, role: &'static str) -> DeviceInfo {
    DeviceInfo { name: sensor.name, address: sensor.address, roles: vec![role], rssi: None }
}

fn random_seed() -> i64 {
    (SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos() % 1_000_000) as i64
}

fn digit(key: KeyCode) -> Option<char> {
    use KeyCode::*;
    let row = [Digit0, Digit1, Digit2, Digit3, Digit4, Digit5, Digit6, Digit7, Digit8, Digit9];
    let pad = [Numpad0, Numpad1, Numpad2, Numpad3, Numpad4, Numpad5, Numpad6, Numpad7, Numpad8, Numpad9];
    let at = row.iter().chain(&pad).position(|k| *k == key)?;
    char::from_digit(at as u32 % 10, 10)
}

/// A course name without its town, short enough for the menu.
fn short_name(course: usize) -> &'static str {
    let key = PLACES[course].key;
    let name = COURSES.iter().find(|(k, _)| *k == key).map_or(key, |(_, name)| name);
    name.split(" (").next().unwrap_or(name)
}

fn resume_label(ride: &Journal) -> String {
    format!("Resume {:.1}km", ride.ride().distance / 1000.0)
}

/// Update known devices in place, so rows never move under the pointer, and add new ones at the end.
fn merge(found: &mut Vec<DeviceInfo>, devices: Vec<DeviceInfo>) {
    for known in found.iter_mut() {
        known.rssi = None;
    }
    for device in devices {
        match found.iter_mut().find(|d| d.address == device.address) {
            Some(known) => *known = device,
            None => found.push(device),
        }
    }
}

/// Devices for one column: those that announce `role`, or every named device that announces neither role too.
fn listed(found: &[DeviceInfo], role: &str, show_all: bool) -> Vec<DeviceInfo> {
    let named = |d: &DeviceInfo| d.name != d.address && d.name.replace('-', ":") != d.address;
    found
        .iter()
        .filter(|d| match d.roles.first() {
            Some(first) => *first == role,
            None => show_all && named(d),
        })
        .cloned()
        .collect()
}

fn sensor_row(ui: &mut Ui, button: Btn, x: i32, y: i32, w: i32, name: &str, chosen: bool, device: Option<(&DeviceInfo, bool)>) {
    let lit = ui.hotspot(button, [x, y, w, 14]);
    let page = ui.canvas();
    page.fill(x, y + 3, 7, 7, if chosen || lit { ORANGE } else { SHADE });
    if !chosen {
        page.dim(x + 1, y + 4, 5, 5, 0.9);
    }
    let state = match device {
        Some((_, true)) => "on",
        Some((DeviceInfo { rssi: None, .. }, _)) => "away",
        _ => "",
    };
    let color = if lit { ORANGE } else if chosen { PAPER } else { MUTED };
    page.text(&fit(name, w - 40), x + 12, y + 3, &SMALL, color);
    page.text_right(state, x + w - 4, y + 3, &SMALL, if state == "on" { MINT } else { MUTED });
    if let Some((DeviceInfo { rssi: Some(rssi), .. }, false)) = device {
        signal(page, x + w - 19, y + 2, *rssi);
    }
}

/// Four rising bars for signal strength.
fn signal(page: &mut Canvas, x: i32, y: i32, rssi: i16) {
    let bars = 1 + [-85, -72, -60].iter().filter(|&&level| rssi > level).count() as i32;
    for i in 0..4 {
        page.fill(x + i * 4, y + 6 - i * 2, 3, 3 + i * 2, if i < bars { MINT } else { SHADE });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn device(name: &str, address: &str, roles: &[&'static str], rssi: Option<i16>) -> DeviceInfo {
        DeviceInfo { name: name.into(), address: address.into(), roles: roles.to_vec(), rssi }
    }

    #[test]
    fn menu_shows_every_course_at_a_place_on_it() {
        for (key, _) in COURSES {
            assert!(PLACES.iter().any(|p| p.key == *key), "{key} has no picture");
        }
        for place in PLACES {
            let route = make_route(&spinlock_engine::default_data_dir(), place.key, 1).unwrap();
            assert!(place.at < route.length, "{}", place.key);
        }
    }

    #[test]
    fn sensor_rows_keep_their_place_while_scanning() {
        let mut found = vec![device("KICKR", "A", &["trainer"], Some(-50))];
        merge(&mut found, vec![device("Strap", "B", &["heart-rate"], Some(-60)), device("KICKR", "A", &["trainer"], Some(-55))]);
        merge(&mut found, vec![device("Strap", "B", &["heart-rate"], Some(-61))]);
        let names: Vec<&str> = found.iter().map(|d| d.name.as_str()).collect();
        assert_eq!(names, ["KICKR", "Strap"]);
        assert_eq!((found[0].rssi, found[1].rssi), (None, Some(-61)));
    }

    #[test]
    fn columns_hold_their_own_sensors_and_named_unknowns_on_request() {
        let found = [
            device("KICKR", "A", &["trainer", "heart-rate"], None),
            device("Strap", "B", &["heart-rate"], None),
            device("Mystery", "C", &[], None),
            device("58-7E-61-4A-C2-25", "58:7E:61:4A:C2:25", &[], None),
        ];
        let names = |role, all| listed(&found, role, all).into_iter().map(|d| d.name).collect::<Vec<_>>();
        assert_eq!(names("trainer", false), ["KICKR"]);
        assert_eq!(names("heart-rate", false), ["Strap"]);
        assert_eq!(names("trainer", true), ["KICKR", "Mystery"]);
    }
}
