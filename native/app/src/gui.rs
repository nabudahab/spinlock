//! Native pixel-art window (`winit` + `softbuffer`): input and the ride screen, with headless dummy support.
//! Drawing is in `canvas.rs` and the screens before and after a ride are in `setup.rs`.

#[cfg(feature = "gui")]
mod gui_impl {
    use std::collections::VecDeque;
    use std::num::NonZeroU32;
    use std::rc::Rc;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::mpsc::TryRecvError;
    use std::sync::Arc;
    use std::time::{Duration, Instant};

    use spinlock_engine::pymath::clock;
    use spinlock_engine::ride::DemoSensors;
    use spinlock_engine::{lean_shift, Ride, Route, Workout};
    use winit::application::ApplicationHandler;
    use winit::dpi::LogicalSize;
    use winit::event::{ElementState, MouseButton, WindowEvent};
    use winit::event_loop::{ActiveEventLoop, EventLoop};
    use winit::keyboard::{KeyCode, PhysicalKey};
    use winit::platform::pump_events::EventLoopExtPumpEvents;
    use winit::window::{Fullscreen, Window, WindowId};

    use crate::bluetooth::Trainer;
    use crate::canvas::{fit, text_width, Canvas, INK, MINT, MIN_H, MIN_W, MUTED, ORANGE, PAPER, RED, RIDE_H, RIDE_W, SHADE};
    use crate::font::{BIG, SMALL};
    use crate::gpx::GpxLog;
    use crate::journal::JournalWriter;
    use crate::time_util::Timestamp;
    use crate::RideControl;

    /// Time from one frame to the next on menus and setup screens.
    const FRAME: Duration = Duration::from_millis(33);
    /// The same during a ride, where the whole world moves.
    const RIDE_FRAME: Duration = Duration::from_micros(16_667);
    /// How long names and buttons stay after the mouse last moved during a ride.
    const LINGER: Duration = Duration::from_secs(3);

    /// One moment of a ride, as the screen shows it.
    struct Moment<'a> {
        route: &'a Route,
        ride: &'a Ride,
        workout: Option<&'a Workout>,
        ftp: Option<f64>,
        paused: bool,
        crank: f64,
        /// Names, speed and grade, shown while paused or when the rider moves the mouse.
        details: Option<&'a str>,
    }

    /// The world over the whole page. The numbers ride along the course line at the bottom edge.
    fn draw_ride(page: &mut Canvas, now: &Moment<'_>) {
        let Moment { route, ride, workout, paused, .. } = *now;
        let grade = route.at(ride.distance).grade;
        let btn_y = if workout.is_some() { 30 } else { 10 };
        let place = page.world(route, ride, workout, paused, now.ftp);

        let phase = if paused { 0 } else { (now.crank as usize) % 4 };
        let sway = if !paused && grade >= 0.06 && ride.watts.unwrap_or(0.0) >= 170.0 { [-1, 0, 1, 0][phase] } else { 0 };
        let blink = !paused && ((ride.elapsed * 3.5) as i64) % 2 == 0;
        page.rider(place, sway, phase, blink);
        let mark = page.horizon(route, ride.distance);

        // Power, heart rate and cadence follow the dot, but keep clear of the rider. Lines are laid out for a straight
        // road, so that no bend rearranges them; in a bend they give way to the rider as far as the edge of the page.
        const CLEAR: i32 = 16;
        /// How far most bends carry the rider aside.
        const BEND: i32 = 40;
        let straight = place.straight.round() as i32;
        let left_room = straight - CLEAR - 4 - BEND;
        let right_room = page.w - 4 - straight - CLEAR - BEND;
        let tilt = lean_shift(place.lean, 26) as i32;
        let (left, right) = (place.x.round() as i32 - CLEAR + tilt.min(0), place.x.round() as i32 + CLEAR + tilt.max(0));
        // Time and distance take the other side, with the slope under the wheels; stack the figures when space is tight.
        // The sides swap with the dot halfway, not with the rider, who moves about in the bends.
        let ahead = mark > page.w / 2;
        let s_room = if ahead { left_room } else { right_room };
        let time_s = clock(ride.elapsed);
        let dist_s = format!("{:.1}km", ride.distance / 1000.0);
        let slope = format!("{:+.1}%", grade * 100.0);
        let slope_color = if grade >= 0.04 { ORANGE } else { PAPER };
        let trip = format!("{time_s}  {dist_s}  ");
        let one_w = text_width(&trip, &SMALL) + text_width(&slope, &SMALL);
        let dist_gap = format!("{dist_s} ");
        let line2_w = text_width(&dist_gap, &SMALL) + text_width(&slope, &SMALL);
        let trip_w = if one_w <= s_room {
            one_w
        } else if line2_w <= s_room {
            line2_w.max(text_width(&time_s, &SMALL))
        } else {
            [&time_s, &dist_s, &slope].iter().map(|s| text_width(s, &SMALL)).max().unwrap()
        };
        // The left end of a line of power figures `w` wide that would like to start at `x`: on their own side of the
        // rider, short of the trip and on the page.
        let page_w = page.w;
        let clear = |x: i32, w: i32| {
            if ahead {
                x.max(right).max(trip_w + 9).min(page_w - 4 - w)
            } else {
                x.min(left - w).min(page_w - 9 - trip_w - w).max(4)
            }
        };
        let number = |v: Option<f64>| v.map_or("--".to_string(), |v| format!("{}", v.round() as i64));
        let (watts, pulse, cadence) = (number(ride.watts), format!("♥{}", number(ride.hr)), format!("{}rpm", number(ride.cadence)));
        let gap = 5;
        let watts_w = text_width(&watts, &BIG) + SMALL.width;
        let hr_cad_w = text_width(&pulse, &SMALL) + gap + text_width(&cadence, &SMALL);
        let single_w = watts_w + gap + hr_cad_w;
        let t_room = if ahead { right_room } else { left_room };
        let y = page.h - 29;
        if single_w <= t_room {
            let x = clear(mark - text_width(&watts, &BIG) / 2, single_w);
            let end = page.text(&watts, x, y, &BIG, PAPER);
            let end = page.text("W", end, y + 4, &SMALL, PAPER);
            let end = page.text(&pulse, end + gap, y + 4, &SMALL, RED);
            page.text(&cadence, end + gap, y + 4, &SMALL, PAPER);
        } else {
            let block_w = watts_w.max(hr_cad_w);
            let x = clear(mark - block_w / 2, block_w);
            let top = page.h - 40;
            let end = page.text(&watts, x, top, &BIG, PAPER);
            page.text("W", end, top + 4, &SMALL, PAPER);
            let end = page.text(&pulse, x, y + 4, &SMALL, RED);
            page.text(&cadence, end + gap, y + 4, &SMALL, PAPER);
        }

        if one_w <= s_room {
            let x = if ahead { 4 } else { page.w - 4 - one_w };
            let end = page.text(&trip, x, y + 4, &SMALL, MUTED);
            page.text(&slope, end, y + 4, &SMALL, slope_color);
        } else if line2_w > s_room {
            // Cumulative distance grows across laps. Give it its own line clear of the rider.
            for (i, (text, color)) in [(&time_s, MUTED), (&dist_s, MUTED), (&slope, slope_color)].into_iter().enumerate() {
                let x = if ahead { 4 } else { page.w - 4 - text_width(text, &SMALL) };
                page.text(text, x, page.h - 45 + i as i32 * 10, &SMALL, color);
            }
        } else if ahead {
            page.text(&time_s, 4, page.h - 35, &SMALL, MUTED);
            let end = page.text(&dist_gap, 4, y + 4, &SMALL, MUTED);
            page.text(&slope, end, y + 4, &SMALL, slope_color);
        } else {
            let edge = page.w - 4;
            page.text_right(&time_s, edge, page.h - 35, &SMALL, MUTED);
            let end = page.text(&dist_gap, edge - line2_w, y + 4, &SMALL, MUTED);
            page.text(&slope, end, y + 4, &SMALL, slope_color);
        }

        if let Some(plan) = workout {
            draw_block(page, plan, ride.elapsed);
        }
        if let Some(mode) = now.details {
            let lap = (ride.distance / route.length) as u64 + 1;
            let title = format!("Lap {lap}  {}", route.name);
            page.text(&fit(&title, (page.w - 134).max(40)), 4, btn_y + 2, &SMALL, PAPER);
            let speed = format!("{:.1}km/h  {:.0}m climbed", ride.speed * 3.6, ride.gain);
            page.text(&speed, 4, btn_y + 16, &SMALL, MUTED);
            page.text(mode, 4, btn_y + 27, &SMALL, MINT);
        }
        if paused {
            let details_bottom = btn_y + 36;
            let pause_y = (page.h / 2 - 14).max(details_bottom + 6).min(page.h - 62);
            page.text_center("PAUSED", pause_y, &BIG, ORANGE);
            let hint = if page.w >= 250 {
                "space rides on   F finishes   Q saves for later"
            } else {
                "space rides on  F finishes  Q saves"
            };
            page.text_center(hint, pause_y + 17, &SMALL, PAPER);
        }
    }

    /// The current workout block as a bar filling along the top edge, with the time left and target at its tip.
    fn draw_block(page: &mut Canvas, workout: &Workout, elapsed: f64) {
        let step = workout.at(elapsed);
        let Some(index) = step.index else { return };
        let duration = workout.steps[index].duration;
        let tip = (page.w as f64 * (1.0 - step.remaining / duration)).round() as i32;
        page.dim(0, 0, page.w, 3, 0.5);
        page.fill(0, 0, tip, 3, ORANGE);

        let left = clock(step.remaining.ceil());
        let ending = step.remaining <= 10.0;
        let font = if ending { &BIG } else { &SMALL };
        let watts = |w: Option<f64>| w.map_or(String::new(), |w| format!(" {}W", w.round()));
        // A block without a target watt, such as a heart-rate block, keeps its own instruction on screen.
        let mut note = watts(step.watts.map(|w| w as f64));
        if note.is_empty() || duration - step.remaining < 6.0 {
            note = format!("{note} {} {}/{}", step.label, index + 1, workout.steps.len());
        }
        let after = match workout.steps.get(index + 1) {
            Some(next) => format!("then {}{}", next.label, watts(next.start_watts)),
            None => "then free ride".to_string(),
        };
        let left_w = text_width(&left, font);
        let note_room = (page.w - 8 - left_w).min(page.w / 2).max(20);
        let after = if step.remaining <= 15.0 { fit(&after, (page.w - 8).min(page.w * 2 / 3)) } else { String::new() };
        let note = fit(&note, note_room);
        let width = (left_w + text_width(&note, &SMALL)).max(text_width(&after, &SMALL));
        let x = (tip - width / 2).clamp(4, (page.w - width - 4).max(4));
        let end = page.text(&left, x, 6, font, PAPER);
        page.text(&note, end, 6 + font.height - 1 - SMALL.height + i32::from(!ending), &SMALL, ORANGE);
        page.text(&after, x, 6 + font.height + 1, &SMALL, MUTED);
    }

    pub struct GuiRideState<'a> {
        pub route: &'a Route,
        pub workout: Option<&'a Workout>,
        pub trainer: Option<&'a Trainer>,
        pub log: &'a mut GpxLog,
        pub journal_log: Option<&'a mut JournalWriter>,
        pub ride: &'a mut Ride,
        pub mass: f64,
        pub cda: f64,
        pub ftp: Option<f64>,
        pub duration: Option<f64>,
        pub origin: Timestamp,
        pub gui_stats: bool,
    }

    /// Everything on screen that can be clicked, or reached with Tab and pressed with Enter.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub enum Btn {
        Course(usize),
        Courses,
        PrevCourse,
        NextCourse,
        Seed,
        NewSeed,
        SensorReadings,
        Sensors,
        Workout,
        NewWorkout,
        WorkoutName,
        WorkoutBlock(usize),
        WorkoutPrev,
        WorkoutNext,
        WorkoutDuration,
        WorkoutTarget,
        WorkoutFree,
        WorkoutAdd,
        WorkoutDelete,
        WorkoutSave,
        FtpDown,
        FtpUp,
        Resume,
        Start,
        TrainerRow(usize),
        TrainerHr,
        HrRow(usize),
        ShowAll,
        More,
        Connect,
        Back,
        Pause,
        Finish,
        Save,
        Done,
    }

    #[derive(Clone, Debug, PartialEq, Eq)]
    pub enum Input {
        Press(Btn),
        Key(KeyCode),
        Text(Btn, String),
        /// The window was closed. `Ui::closed` stays true from here on.
        Close,
    }

    #[derive(Clone, Copy, PartialEq, Eq)]
    pub enum Look {
        Plain,
        Primary,
        /// Shown but not available.
        Off,
    }

    /// Height of a button.
    pub const TALL: i32 = 14;

    /// The one window. Each screen draws a page, then reads input until its next frame.
    pub struct Ui {
        event_loop: EventLoop<()>,
        shell: Shell,
        _signals: crate::SignalGuard,
    }

    struct Shell {
        page: Canvas,
        /// Window pixels per page pixel.
        pitch: u32,
        /// The last scenery shown, dimmed behind the screens that have none.
        backdrop: Option<Canvas>,
        window: Option<Rc<Window>>,
        surface: Option<softbuffer::Surface<Rc<Window>, Rc<Window>>>,
        problem: Option<String>,
        cursor: (i32, i32),
        /// When the rider last moved the mouse or pressed Tab.
        stirred: Instant,
        cursor_shown: bool,
        fullscreen: bool,
        shift: bool,
        closed: bool,
        buttons: Vec<(Btn, [i32; 4])>,
        focus: Option<Btn>,
        inputs: VecDeque<Input>,
    }

    impl Shell {
        fn open(&mut self, event_loop: &ActiveEventLoop) -> Result<(), String> {
            let attrs = Window::default_attributes()
                .with_title("Spinlock")
                .with_inner_size(LogicalSize::new(960.0, 600.0))
                .with_min_inner_size(LogicalSize::new(MIN_W as f64, MIN_H as f64));
            // The Linux desktop matches this name to spinlock.desktop to show its icon.
            #[cfg(all(unix, not(target_os = "macos")))]
            let attrs = winit::platform::wayland::WindowAttributesExtWayland::with_name(attrs, "spinlock", "spinlock");
            let window = Rc::new(event_loop.create_window(attrs).map_err(|e| e.to_string())?);
            let context = softbuffer::Context::new(window.clone()).map_err(|e| e.to_string())?;
            self.surface = Some(softbuffer::Surface::new(&context, window.clone()).map_err(|e| e.to_string())?);
            self.window = Some(window);
            Ok(())
        }

        fn present(&mut self) {
            let (Some(win), Some(surf)) = (self.window.as_ref(), self.surface.as_mut()) else {
                return;
            };
            let size = win.inner_size();
            let (Some(width), Some(height)) = (NonZeroU32::new(size.width), NonZeroU32::new(size.height)) else {
                return;
            };
            if surf.resize(width, height).is_err() {
                return;
            }
            if let Ok(mut buf) = surf.buffer_mut() {
                let detail = self.page.detail as usize;
                let (dw, pitch) = (size.width as usize, self.pitch as usize / detail);
                let row_len = self.page.w as usize * detail;
                for (y, rows) in buf.chunks_mut(dw * pitch).enumerate() {
                    // Between a resize and the next frame the page can be too small for the window.
                    let from = y.min(self.page.h as usize * detail - 1) * row_len;
                    let source = &self.page.pixels[from..from + row_len];
                    // Stretch the row once, then copy it down.
                    let (first, copies) = rows.split_at_mut(dw);
                    if pitch == 1 && dw <= row_len {
                        first.copy_from_slice(&source[..dw]);
                    } else if pitch == 2 && dw <= row_len * 2 {
                        // The common 2× ride view writes two display pixels per sample.
                        for (pair, &pixel) in first.chunks_exact_mut(2).zip(source) {
                            pair.copy_from_slice(&[pixel, pixel]);
                        }
                        if dw % 2 != 0 {
                            first[dw - 1] = source[dw / 2];
                        }
                    } else {
                        for (x, block) in first.chunks_mut(pitch).enumerate() {
                            block.fill(source[x.min(row_len - 1)]);
                        }
                    }
                    for row in copies.chunks_exact_mut(dw) {
                        row.copy_from_slice(first);
                    }
                }
                let _ = buf.present();
            }
        }

        fn begin_with(&mut self, grid: fn(u32, u32) -> (u32, i32, i32, i32)) {
            if let Some(size) = self.window.as_ref().map(|w| w.inner_size()).filter(|s| s.width > 0 && s.height > 0) {
                let (pitch, w, h, detail) = grid(size.width, size.height);
                self.pitch = pitch;
                self.page.resize(w, h, detail);
            }
            self.buttons.clear();
        }

        /// Match the page to the window before drawing a menu or setup screen.
        fn begin(&mut self) {
            self.begin_with(Canvas::grid);
        }

        /// Match the page to the window before drawing a ride frame.
        fn begin_ride(&mut self) {
            self.begin_with(Canvas::ride_grid);
        }

        fn show_cursor(&mut self, shown: bool) {
            if shown != self.cursor_shown {
                self.cursor_shown = shown;
                if let Some(win) = &self.window {
                    win.set_cursor_visible(shown);
                }
            }
        }

        fn under_cursor(&self) -> Option<Btn> {
            let (cx, cy) = self.cursor;
            let hit = |r: &[i32; 4]| cx >= r[0] && cx < r[0] + r[2] && cy >= r[1] && cy < r[1] + r[3];
            self.buttons.iter().find(|(_, r)| hit(r)).map(|(b, _)| *b)
        }

        fn move_focus(&mut self) {
            let count = self.buttons.len();
            if count > 0 {
                let at = self.buttons.iter().position(|(b, _)| Some(*b) == self.focus);
                let next = match (at, self.shift) {
                    (Some(i), false) => (i + 1) % count,
                    (Some(i), true) => (i + count - 1) % count,
                    (None, false) => 0,
                    (None, true) => count - 1,
                };
                self.focus = Some(self.buttons[next].0);
            }
        }
    }

    impl ApplicationHandler for Shell {
        fn resumed(&mut self, event_loop: &ActiveEventLoop) {
            if self.window.is_none() {
                self.problem = self.open(event_loop).err();
            }
        }

        fn window_event(&mut self, _event_loop: &ActiveEventLoop, _id: WindowId, event: WindowEvent) {
            match event {
                WindowEvent::CloseRequested => {
                    self.closed = true;
                    self.inputs.push_back(Input::Close);
                }
                WindowEvent::CursorMoved { position, .. } => {
                    self.cursor = ((position.x / self.pitch as f64) as i32, (position.y / self.pitch as f64) as i32);
                    self.stirred = Instant::now();
                }
                WindowEvent::CursorLeft { .. } => self.cursor = (-1, -1),
                WindowEvent::MouseInput { state: ElementState::Pressed, button: MouseButton::Left, .. } => {
                    if let Some(button) = self.under_cursor() {
                        self.inputs.push_back(Input::Press(button));
                    }
                }
                WindowEvent::ModifiersChanged(mods) => self.shift = mods.state().shift_key(),
                // Synthetic presses repeat keys that were already down when the window got focus.
                WindowEvent::KeyboardInput { event, is_synthetic: false, .. } if event.state == ElementState::Pressed => {
                    let PhysicalKey::Code(code) = event.physical_key else { return };
                    let repeats = matches!(code, KeyCode::ArrowLeft | KeyCode::ArrowRight | KeyCode::Backspace | KeyCode::Tab);
                    if event.repeat && !repeats {
                        return;
                    }
                    match code {
                        KeyCode::F11 => {
                            self.fullscreen = !self.fullscreen;
                            if let Some(win) = &self.window {
                                win.set_fullscreen(self.fullscreen.then_some(Fullscreen::Borderless(None)));
                            }
                        }
                        KeyCode::Tab => {
                            self.stirred = Instant::now();
                            self.move_focus();
                            if let Some(field @ (Btn::WorkoutDuration | Btn::WorkoutTarget)) = self.focus {
                                self.inputs.push_back(Input::Press(field));
                            }
                        }
                        KeyCode::Enter | KeyCode::NumpadEnter => {
                            if let Some(button) = self.focus.filter(|f| self.buttons.iter().any(|(b, _)| b == f)) {
                                self.inputs.push_back(Input::Press(button));
                            } else {
                                self.inputs.push_back(Input::Key(KeyCode::Enter));
                            }
                        }
                        _ => {
                            let field = self.focus.filter(|b| matches!(b, Btn::WorkoutName | Btn::WorkoutDuration | Btn::WorkoutTarget));
                            let text = event.text.filter(|s| s.chars().any(|c| !c.is_control()));
                            if let (Some(field), Some(text)) = (field, text) {
                                self.inputs.push_back(Input::Text(field, text.to_string()));
                            } else {
                                self.inputs.push_back(Input::Key(code));
                            }
                        }
                    }
                }
                WindowEvent::RedrawRequested => self.present(),
                _ => {}
            }
        }
    }

    impl Ui {
        pub fn open() -> Result<Self, String> {
            let shell = Shell {
                page: Canvas::new(),
                pitch: 1,
                backdrop: None,
                window: None,
                surface: None,
                problem: None,
                cursor: (-1, -1),
                stirred: Instant::now(),
                cursor_shown: true,
                fullscreen: false,
                shift: false,
                closed: false,
                buttons: Vec::new(),
                focus: None,
                inputs: VecDeque::new(),
            };
            let event_loop = EventLoop::new().map_err(|e| format!("Could not open display: {e}"))?;
            let mut ui = Self { event_loop, shell, _signals: crate::SignalGuard::install() };
            let deadline = Instant::now() + Duration::from_secs(10);
            while ui.shell.window.is_none() {
                ui.event_loop.pump_app_events(Some(FRAME), &mut ui.shell);
                if let Some(problem) = ui.shell.problem.take() {
                    return Err(format!("Could not open the window: {problem}"));
                }
                if Instant::now() > deadline {
                    return Err("Could not open the window.".into());
                }
            }
            Ok(ui)
        }

        /// True once the rider closes the window or a signal asks Spinlock to stop.
        pub fn closed(&self) -> bool {
            self.shell.closed || crate::interrupted()
        }

        pub fn set_focus(&mut self, button: Option<Btn>) {
            self.shell.focus = button;
        }

        pub fn focus(&self) -> Option<Btn> {
            self.shell.focus
        }

        /// The button under the mouse.
        pub fn hovered(&self) -> Option<Btn> {
            self.shell.under_cursor()
        }

        /// Start a page that shows scenery everywhere.
        pub fn scene(&mut self) -> &mut Canvas {
            self.shell.begin();
            self.shell.show_cursor(true);
            &mut self.shell.page
        }

        /// Keep the scenery just drawn as the backdrop of the screens that follow.
        pub fn keep_backdrop(&mut self) {
            self.shell.backdrop = Some(self.shell.page.clone());
        }

        /// Start a page of text over the dimmed backdrop.
        pub fn page(&mut self) -> &mut Canvas {
            self.shell.begin();
            self.shell.show_cursor(true);
            let page = &mut self.shell.page;
            match &self.shell.backdrop {
                Some(back) if (back.w, back.h, back.detail) == (page.w, page.h, page.detail) => {
                    page.pixels.copy_from_slice(&back.pixels);
                    page.dim(0, 0, page.w, page.h, 0.78);
                }
                _ => page.fill(0, 0, page.w, page.h, INK),
            }
            page
        }

        /// The page being drawn.
        pub fn canvas(&mut self) -> &mut Canvas {
            &mut self.shell.page
        }

        /// Make a box pressable. True while the mouse or keyboard focus is on it.
        pub fn hotspot(&mut self, button: Btn, rect: [i32; 4]) -> bool {
            self.shell.buttons.push((button, rect));
            self.shell.focus == Some(button) || self.shell.under_cursor() == Some(button)
        }

        /// A labelled plate, `w` wide.
        pub fn button(&mut self, button: Btn, x: i32, y: i32, w: i32, label: &str, look: Look) {
            let lit = look != Look::Off && self.hotspot(button, [x, y, w, TALL]);
            let page = &mut self.shell.page;
            let ink = match look {
                Look::Primary => {
                    page.fill(x, y, w, TALL, if lit { PAPER } else { ORANGE });
                    INK
                }
                Look::Plain => {
                    page.dim(x, y, w, TALL, 0.7);
                    if lit { ORANGE } else { PAPER }
                }
                Look::Off => {
                    page.dim(x, y, w, TALL, 0.7);
                    SHADE
                }
            };
            let label = fit(label, w - 4);
            page.plain(&label, x + (w - text_width(&label, &SMALL)) / 2, y + 3, &SMALL, ink);
        }

        /// Show the page.
        pub fn show(&mut self) {
            self.shell.present();
        }

        /// The next click or key press, or None once `until` has passed.
        pub fn next(&mut self, until: Instant) -> Option<Input> {
            loop {
                if let Some(input) = self.shell.inputs.pop_front() {
                    return Some(input);
                }
                let left = until.saturating_duration_since(Instant::now());
                self.event_loop.pump_app_events(Some(left), &mut self.shell);
                if left.is_zero() {
                    return self.shell.inputs.pop_front();
                }
            }
        }

        /// Show a message until it is dismissed.
        pub fn notice(&mut self, title: &str, detail: &str, button: &str) {
            self.shell.inputs.clear();
            self.set_focus(Some(Btn::Done));
            while !self.closed() {
                let page = self.page();
                page.message(title, detail);
                let (w, h) = (page.w, page.h);
                self.button(Btn::Done, w - 82, h - 26, 66, button, Look::Primary);
                self.show();
                if matches!(self.next(Instant::now() + FRAME * 3), Some(Input::Press(Btn::Done) | Input::Key(KeyCode::Escape))) {
                    return;
                }
            }
        }

        /// Run `work` on its own thread under a message. None if the rider presses Esc or closes the window first.
        /// Esc sets `cancel` and waits for the work to stop; without one the work carries on by itself. A closed
        /// window always sees the work through, so that it never ends halfway.
        pub fn wait<T: Send + 'static>(
            &mut self,
            title: &str,
            detail: &str,
            cancel: Option<Arc<AtomicBool>>,
            work: impl FnOnce() -> T + Send + 'static,
        ) -> Option<T> {
            let (tx, rx) = std::sync::mpsc::channel();
            std::thread::spawn(move || {
                let _ = tx.send(work());
            });
            let began = Instant::now();
            let mut stopping = false;
            while !self.closed() {
                match rx.try_recv() {
                    Ok(done) => return Some(done).filter(|_| !stopping),
                    Err(TryRecvError::Disconnected) => return None,
                    Err(TryRecvError::Empty) => {}
                }
                let dots = ".".repeat(1 + (began.elapsed().as_millis() / 400 % 3) as usize);
                let (title, detail) = if stopping { ("Cancelling", "Disconnecting the sensors.") } else { (title, detail) };
                self.page().message(&format!("{title}{dots}"), detail);
                self.show();
                if self.next(Instant::now() + FRAME * 2) == Some(Input::Key(KeyCode::Escape)) {
                    cancel.as_ref()?.store(true, Ordering::Relaxed);
                    stopping = true;
                }
            }
            if let Some(cancel) = cancel {
                cancel.store(true, Ordering::Relaxed);
            }
            // Wayland cannot hide a window, so let go of it.
            self.shell.surface = None;
            self.shell.window = None;
            while let Err(TryRecvError::Empty) = rx.try_recv() {
                self.event_loop.pump_app_events(Some(FRAME), &mut self.shell);
            }
            None
        }
    }

    /// True when there is a screen to open a window on.
    pub fn available() -> bool {
        #[cfg(all(unix, not(target_os = "macos")))]
        {
            ["WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY"]
                .iter()
                .any(|name| std::env::var_os(name).is_some_and(|v| !v.is_empty()))
        }
        #[cfg(not(all(unix, not(target_os = "macos"))))]
        {
            true
        }
    }

    /// True when `SDL_VIDEODRIVER` asks for a ride without a window.
    pub fn headless() -> bool {
        matches!(std::env::var("SDL_VIDEODRIVER").as_deref(), Ok("dummy" | "offscreen"))
    }

    /// Where the ride was last written to its files.
    struct Written {
        start_clock: Instant,
        last_sample: f64,
        last_time: Option<Timestamp>,
    }

    impl Written {
        fn record(&mut self, state: &mut GuiRideState<'_>, now: Instant) -> Result<(), String> {
            let stamp = state.origin.add_secs(now.duration_since(self.start_clock).as_secs_f64());
            if self.last_time.is_none_or(|lt| stamp.diff_secs(lt) >= 0.001) {
                if let Some(j) = state.journal_log.as_deref_mut() {
                    j.append(stamp, state.ride, state.log.new_segment)?;
                }
                state.log.append(
                    stamp,
                    state.route.at(state.ride.distance),
                    state.ride.watts,
                    state.ride.cadence,
                    state.ride.hr,
                )?;
                self.last_time = Some(stamp);
            }
            self.last_sample = state.ride.elapsed;
            Ok(())
        }

        /// Write what was ridden since the last sample.
        fn flush(&mut self, state: &mut GuiRideState<'_>, now: Instant) -> Result<(), String> {
            if self.last_time.is_some() && state.ride.elapsed > self.last_sample + 0.001 {
                self.record(state, now)?;
            }
            Ok(())
        }
    }

    /// Ride through lap and workout boundaries until Finish, Save or the requested time limit.
    pub fn run_gui_ride(ui: &mut Ui, mut state: GuiRideState<'_>) -> Result<bool, String> {
        let end_elapsed = state.ride.elapsed + state.duration.unwrap_or(f64::INFINITY);
        let mut sensors = DemoSensors::default();
        if let Some(w) = state.ride.watts {
            sensors.power = w;
            if let Some(h) = state.ride.hr {
                sensors.pulse = h;
            }
        }
        let mut control = RideControl::new(state.trainer);
        let mut paused = false;
        let mut crank = 0.0;
        let start = Instant::now();
        let mut written = Written { start_clock: start, last_sample: f64::NEG_INFINITY, last_time: None };
        let mut prev_tick = start;
        let mut stats = (start, 0u32);
        ui.set_focus(None);
        ui.shell.stirred = start;

        let outcome = 'ride: loop {
            let now = Instant::now();
            let dt = now.duration_since(prev_tick).as_secs_f64().min(1.0).min(end_elapsed - state.ride.elapsed);
            prev_tick = now;
            if ui.closed() {
                break Ok(false);
            }
            if let Some(reason) = state.trainer.and_then(Trainer::stop_reason) {
                break Err(format!("{reason} The ride is saved. Wake the trainer and choose Resume to reconnect and carry on."));
            }

            let mode = if paused {
                "PAUSED".to_string()
            } else {
                let step = state.workout.filter(|w| state.ride.elapsed < w.duration()).map(|w| w.at(state.ride.elapsed));
                let grade = state.route.at(state.ride.distance).grade;
                let (mode, target) = match control.apply(step.as_ref(), grade, state.ride.elapsed) {
                    Ok(applied) => applied,
                    Err(problem) => break Err(format!("The trainer stopped taking commands. The ride is saved. {problem}")),
                };
                let telemetry = match state.trainer {
                    Some(t) => t.telemetry(),
                    None => sensors.read(state.ride.elapsed, dt, target.map(|v| v as f64), grade),
                };
                if written.last_time.is_none() {
                    (state.ride.watts, state.ride.cadence, state.ride.hr) = telemetry;
                    if let Err(problem) = written.record(&mut state, now) {
                        break Err(problem);
                    }
                }
                state.ride.tick_with_cda(state.route, state.mass, dt, telemetry, state.cda);
                crank = (crank + dt * state.ride.cadence.unwrap_or(0.0) / 15.0) % 4.0;
                if state.ride.elapsed - written.last_sample >= 1.0 {
                    if let Err(problem) = written.record(&mut state, now) {
                        break Err(problem);
                    }
                }
                if state.ride.elapsed >= end_elapsed {
                    break Ok(state.workout.is_some_and(|w| state.ride.elapsed >= w.duration()));
                }
                format!("{} / {mode}", if state.trainer.is_some() { "LIVE" } else { "DEMO" })
            };

            let active = state.workout.filter(|w| state.ride.elapsed < w.duration());
            let details = paused || ui.shell.stirred.elapsed() < LINGER;
            ui.shell.begin_ride();
            ui.shell.show_cursor(details);
            draw_ride(&mut ui.shell.page, &Moment {
                route: state.route,
                ride: state.ride,
                workout: active,
                ftp: state.ftp,
                paused,
                crank,
                details: details.then_some(&mode),
            });
            if details {
                let right = ui.shell.page.w - 4;
                let btn_y = if active.is_some() { 30 } else { 10 };
                ui.button(Btn::Pause, right - 122, btn_y, 40, if paused { "Resume" } else { "Pause" }, Look::Plain);
                ui.button(Btn::Finish, right - 80, btn_y, 40, "Finish", Look::Primary);
                ui.button(Btn::Save, right - 38, btn_y, 38, "Save", Look::Plain);
            }
            ui.show();
            if state.gui_stats {
                stats.1 += 1;
                let seconds = now.duration_since(stats.0).as_secs_f64();
                if seconds >= 5.0 {
                    use std::io::Write;
                    let _ = writeln!(std::io::stdout(), "{:.1} FPS", stats.1 as f64 / seconds);
                    stats = (now, 0);
                }
            }

            while let Some(input) = ui.next(now + RIDE_FRAME) {
                match input {
                    Input::Press(Btn::Finish) | Input::Key(KeyCode::KeyF) => break 'ride Ok(true),
                    Input::Press(Btn::Save) | Input::Key(KeyCode::KeyQ) | Input::Close => break 'ride Ok(false),
                    Input::Press(Btn::Pause) | Input::Key(KeyCode::Space | KeyCode::KeyP | KeyCode::Escape) => {
                        if paused {
                            control.reset();
                            state.log.new_segment = true;
                        } else {
                            if let Err(problem) = written.flush(&mut state, prev_tick) {
                                break 'ride Err(problem);
                            }
                            if let Some(Err(problem)) = state.trainer.map(Trainer::pause) {
                                break 'ride Err(format!("The trainer stopped taking commands. The ride is saved. {problem}"));
                            }
                            state.ride.speed = 0.0;
                        }
                        paused = !paused;
                        prev_tick = Instant::now();
                    }
                    _ => {}
                }
            }
        };
        let flushed = written.flush(&mut state, prev_tick);
        let outcome = outcome.and_then(|finished| flushed.map(|()| finished));
        ui.shell.begin();
        ui.shell.page.world(state.route, state.ride, None, true, None);
        ui.keep_backdrop();
        outcome
    }

    /// Ride without a window, for smoke tests with `SDL_VIDEODRIVER=dummy`.
    pub fn run_headless_gui(mut state: GuiRideState<'_>) -> Result<bool, String> {
        let mut page = Canvas::new();
        page.resize(RIDE_W, RIDE_H, 4);
        let mut sensors = DemoSensors::default();
        let mut control = RideControl::new(state.trainer);
        let unasked = if state.workout.is_some() { f64::INFINITY } else { 1.0 };
        let end_elapsed = (state.ride.elapsed + state.duration.unwrap_or(unasked))
            .min(state.workout.map_or(f64::INFINITY, Workout::duration));
        let start_clock = Instant::now();
        let mut prev = start_clock;
        let mut written = Written { start_clock, last_sample: f64::NEG_INFINITY, last_time: None };
        let mut crank = 0.0;

        loop {
            if crate::interrupted() {
                written.flush(&mut state, prev)?;
                return Ok(false);
            }
            if let Some(reason) = state.trainer.and_then(Trainer::stop_reason) {
                written.flush(&mut state, prev)?;
                return Err(reason);
            }
            let step = state.workout.map(|w| w.at(state.ride.elapsed));
            let grade = state.route.at(state.ride.distance).grade;
            let (mode, target) = match control.apply(step.as_ref(), grade, state.ride.elapsed) {
                Ok(applied) => applied,
                Err(problem) => {
                    written.flush(&mut state, prev)?;
                    return Err(problem);
                }
            };
            if written.last_time.is_none() {
                let t = match state.trainer {
                    Some(tr) => tr.telemetry(),
                    None => sensors.read(0.0, 0.0, target.map(|v| v as f64), grade),
                };
                (state.ride.watts, state.ride.cadence, state.ride.hr) = t;
                written.record(&mut state, start_clock)?;
            }
            draw_ride(&mut page, &Moment {
                route: state.route,
                ride: state.ride,
                workout: state.workout,
                ftp: state.ftp,
                paused: false,
                crank,
                details: Some(mode),
            });
            std::thread::sleep(Duration::from_millis(33));
            let now = Instant::now();
            let dt = now.duration_since(prev).as_secs_f64().min(end_elapsed - state.ride.elapsed).clamp(0.0, 1.0);
            prev = now;
            let telemetry = match state.trainer {
                Some(tr) => tr.telemetry(),
                None => sensors.read(state.ride.elapsed, dt, target.map(|v| v as f64), grade),
            };
            state.ride.tick_with_cda(state.route, state.mass, dt, telemetry, state.cda);
            crank = (crank + dt * state.ride.cadence.unwrap_or(0.0) / 15.0) % 4.0;
            if state.ride.elapsed - written.last_sample >= 1.0 || state.ride.elapsed >= end_elapsed {
                written.record(&mut state, now)?;
            }
            if state.ride.elapsed >= end_elapsed {
                return Ok(state.workout.is_some_and(|w| state.ride.elapsed >= w.duration()));
            }
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::path::Path;
        use spinlock_engine::terrain::make_route;

        #[test]
        fn ride_display_fits_narrow_tall_and_ultrawide_with_long_values() {
            let workout = Workout::intervals(230.0);
            for key in ["kerber", "late-for-class"] {
                let route = make_route(Path::new(""), key, 425).unwrap();
                for (w, h) in [(RIDE_W, RIDE_H), (350, 500), (366, 155)] {
                    let mut page = Canvas::new();
                    page.resize(w, h, 1);
                    for dist_frac in [0.15, 0.85] {
                        for (elapsed, paused) in [(4123.0, false), (295.0, true)] {
                            let ride = Ride {
                                elapsed,
                                distance: 120_000.0 + route.length * dist_frac,
                                speed: 9.8,
                                gain: 1234.0,
                                watts: Some(325.0),
                                hr: Some(185.0),
                                cadence: Some(105.0),
                            };
                            draw_ride(&mut page, &Moment {
                                route: &route,
                                ride: &ride,
                                workout: Some(&workout),
                                ftp: Some(230.0),
                                paused,
                                crank: 1.0,
                                details: Some("LIVE / ERG 230W"),
                            });
                        }
                    }
                }
            }
        }
    }
}

#[cfg(not(feature = "gui"))]
mod gui_impl {
    use crate::bluetooth::Trainer;
    use crate::gpx::GpxLog;
    use crate::journal::JournalWriter;
    use crate::time_util::Timestamp;
    use spinlock_engine::{Ride, Route, Workout};
    use std::sync::atomic::AtomicBool;
    use std::sync::Arc;

    pub struct GuiRideState<'a> {
        pub route: &'a Route,
        pub workout: Option<&'a Workout>,
        pub trainer: Option<&'a Trainer>,
        pub log: &'a mut GpxLog,
        pub journal_log: Option<&'a mut JournalWriter>,
        pub ride: &'a mut Ride,
        pub mass: f64,
        pub cda: f64,
        pub ftp: Option<f64>,
        pub duration: Option<f64>,
        pub origin: Timestamp,
        pub gui_stats: bool,
    }

    const MISSING: &str = "This build was compiled without GUI support (enable the 'gui' feature).";

    pub struct Ui;

    impl Ui {
        pub fn open() -> Result<Self, String> { Err(MISSING.into()) }
        pub fn closed(&self) -> bool { true }
        pub fn wait<T: Send + 'static>(&mut self, _title: &str, _detail: &str, _cancel: Option<Arc<AtomicBool>>, work: impl FnOnce() -> T + Send + 'static) -> Option<T> {
            Some(work())
        }
    }

    pub fn available() -> bool { false }
    pub fn headless() -> bool { false }
    pub fn run_gui_ride(_ui: &mut Ui, _state: GuiRideState<'_>) -> Result<bool, String> { Err(MISSING.into()) }
    pub fn run_headless_gui(_state: GuiRideState<'_>) -> Result<bool, String> { Err(MISSING.into()) }
}

pub use gui_impl::*;
