//! Native 960x600 pixel-art cycling GUI (`winit` + `softbuffer` + `ab_glyph`), with headless dummy support.

#[cfg(feature = "gui")]
mod gui_impl {
    use std::num::NonZeroU32;
    use std::rc::Rc;
    use std::time::{Duration, Instant};

    use ab_glyph::{Font, FontRef, PxScale, ScaleFont};
    use spinlock_engine::pymath::clock;
    use spinlock_engine::ride::DemoSensors;
    use spinlock_engine::{render_world_landscape_with_labels, Label, Ride, Route, Workout};
    use winit::application::ApplicationHandler;
    use winit::dpi::LogicalSize;
    use winit::event::{ElementState, MouseButton, WindowEvent};
    use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
    use winit::keyboard::{KeyCode, PhysicalKey};
    use winit::window::{Fullscreen, Window, WindowId};

    use crate::bluetooth::Trainer;
    use crate::gpx::GpxLog;
    use crate::journal::JournalWriter;
    use crate::time_util::Timestamp;
    use crate::RideControl;

    pub const W: usize = 960;
    pub const H: usize = 600;
    const ROAD_Y: usize = 36;
    const ROAD_H: usize = 504;

    const INK: u32 = 0x12231f;
    const DECK: u32 = 0x1d322c;
    const LINE: u32 = 0x3c5147;
    const PAPER: u32 = 0xf6f0d6;
    const MUTED: u32 = 0xbbcbba;
    const ORANGE: u32 = 0xffa064;
    const MINT: u32 = 0xb4dc9a;

    static FONT_BYTES: &[u8] = include_bytes!("../../../assets/verdana.ttf");

    struct Framebuffer {
        pixels: Vec<u32>,
        font: FontRef<'static>,
    }

    impl Framebuffer {
        fn new() -> Result<Self, String> {
            let font = FontRef::try_from_slice(FONT_BYTES).map_err(|e| format!("font load failed: {e}"))?;
            Ok(Self { pixels: vec![INK; W * H], font })
        }

        fn clear(&mut self, color: u32) {
            self.pixels.fill(color);
        }

        fn set(&mut self, x: i32, y: i32, color: u32) {
            if x >= 0 && y >= 0 && (x as usize) < W && (y as usize) < H {
                self.pixels[y as usize * W + x as usize] = color;
            }
        }

        fn fill_rect(&mut self, x: i32, y: i32, w: i32, h: i32, color: u32) {
            let x0 = x.max(0) as usize;
            let y0 = y.max(0) as usize;
            let x1 = (x + w).min(W as i32).max(0) as usize;
            let y1 = (y + h).min(H as i32).max(0) as usize;
            for py in y0..y1 {
                let row = py * W;
                self.pixels[row + x0..row + x1].fill(color);
            }
        }

        fn stroke_rect(&mut self, x: i32, y: i32, w: i32, h: i32, color: u32) {
            self.fill_rect(x, y, w, 1, color);
            self.fill_rect(x, y + h - 1, w, 1, color);
            self.fill_rect(x, y, 1, h, color);
            self.fill_rect(x + w - 1, y, 1, h, color);
        }

        fn measure_text(&self, text: &str, size: f32) -> f32 {
            let scale = PxScale::from(size);
            let scaled = self.font.as_scaled(scale);
            let mut width = 0.0f32;
            let mut prev = None;
            for ch in text.chars() {
                let g = scaled.glyph_id(ch);
                if let Some(p) = prev {
                    width += scaled.kern(p, g);
                }
                width += scaled.h_advance(g);
                prev = Some(g);
            }
            width
        }

        fn draw_world_labels(&mut self, labels: &[Label], w: i64, rows: i64, has_banner: bool) {
            let sx = W as f64 / w as f64;
            let sy = ROAD_H as f64 / (rows * 2) as f64;
            let top_min = ROAD_Y as i32 + if has_banner { 48 } else { 10 };
            let bottom_max = (ROAD_Y + ROAD_H) as i32 - 12;
            let mut taken: Vec<(i32, i32, i32, i32)> = Vec::new();
            let mut said: Vec<&str> = Vec::new();
            for label in labels {
                if taken.len() == 3 {
                    break;
                }
                if said.contains(&label.text.as_str()) {
                    continue;
                }
                let tw = self.measure_text(&label.text, 16.0).ceil() as i32;
                let bw = tw + 14;
                let bh = 24;
                let bx = (label.x as f64 * sx - bw as f64 / 2.0)
                    .round()
                    .clamp(8.0, (W as i32 - bw - 8) as f64) as i32;
                let by = (ROAD_Y as f64 + label.y as f64 * sy - bh as f64 / 2.0)
                    .round()
                    .clamp(top_min as f64, (bottom_max - bh) as f64) as i32;
                if taken.iter().any(|&(ox, oy, ow, oh)| {
                    bx - 5 < ox + ow + 5 && bx + bw + 5 > ox - 5 && by - 4 < oy + oh + 4 && by + bh + 4 > oy - 4
                }) {
                    continue;
                }
                said.push(&label.text);
                taken.push((bx, by, bw, bh));
                let plate = ((label.plate.0 as u32) << 16) | ((label.plate.1 as u32) << 8) | (label.plate.2 as u32);
                let border = (((label.plate.0.saturating_add(44)) as u32) << 16)
                    | (((label.plate.1.saturating_add(44)) as u32) << 8)
                    | ((label.plate.2.saturating_add(44)) as u32);
                let ink = ((label.ink.0 as u32) << 16) | ((label.ink.1 as u32) << 8) | (label.ink.2 as u32);
                self.fill_rect(bx, by, bw, bh, plate);
                self.stroke_rect(bx, by, bw, bh, border);
                self.draw_text(&label.text, bx + 7, by + 3, 16.0, ink, false);
            }
        }

        fn draw_text(&mut self, text: &str, x: i32, y: i32, size: f32, color: u32, right_align: bool) {
            let scale = PxScale::from(size);
            let scaled = self.font.as_scaled(scale);
            let width = self.measure_text(text, size);
            let mut pen_x = if right_align { x as f32 - width } else { x as f32 };
            let baseline = y as f32 + scaled.ascent();
            let mut prev = None;
            for ch in text.chars() {
                let g = scaled.glyph_id(ch);
                if let Some(p) = prev {
                    pen_x += scaled.kern(p, g);
                }
                let glyph = g.with_scale_and_position(scale, ab_glyph::point(pen_x, baseline));
                if let Some(outlined) = self.font.outline_glyph(glyph) {
                    let bounds = outlined.px_bounds();
                    let pixels = &mut self.pixels;
                    outlined.draw(|gx, gy, cov| {
                        if cov > 0.35 {
                            let px = bounds.min.x as i32 + gx as i32;
                            let py = bounds.min.y as i32 + gy as i32;
                            if px >= 0 && py >= 0 && (px as usize) < W && (py as usize) < H {
                                pixels[py as usize * W + px as usize] = color;
                            }
                        }
                    });
                }
                pen_x += scaled.h_advance(g);
                prev = Some(g);
            }
        }

        fn blit_world(&mut self, pb: &spinlock_engine::PixelBuffer) {
            let src_w = pb.w as usize;
            let src_h = pb.h as usize;
            for dst_y in 0..ROAD_H {
                let sy = (dst_y * src_h / ROAD_H).min(src_h - 1);
                let dst_row = (ROAD_Y + dst_y) * W;
                let src_row = sy * src_w;
                for dst_x in 0..W {
                    let sx = (dst_x * src_w / W).min(src_w - 1);
                    let px = pb.px[src_row + sx];
                    self.pixels[dst_row + dst_x] = ((px.0 as u32) << 16) | ((px.1 as u32) << 8) | (px.2 as u32);
                }
            }
        }

        fn draw_rider(&mut self, cx: i32, bottom_y: i32, phase: usize, blink: bool) {
            // 3x scaled 25x32 rear-view pixel-art cyclist matching spinlock/gui.py
            let ox = cx - 37;
            let oy = bottom_y - 96;
            let s = 3;
            let left_off = [0, -2, -4, -2][phase % 4];
            let right_off = [-4, -2, 0, -2][phase % 4];
            // Tire & seat post
            self.fill_rect(ox + 10 * s, oy + 17 * s, 5 * s, 13 * s, 0x17232a);
            self.fill_rect(ox + 12 * s, oy + 23 * s, s, 5 * s, 0x849198);
            // Legs & shoes
            for (side, off) in [(-1i32, left_off), (1i32, right_off)] {
                let lx = 12 + side * 4;
                self.fill_rect(ox + lx * s, oy + (16 + off / 2) * s, 2 * s, 5 * s, 0x283545);
                self.fill_rect(ox + lx * s, oy + (20 + off / 2) * s, 2 * s, (4 + off - off / 2).max(2) * s, 0xbf8264);
                self.fill_rect(ox + (lx - 1) * s, oy + (24 + off) * s, 4 * s, 2 * s, 0xefe8d6);
            }
            // Saddle & tail light
            self.fill_rect(ox + 8 * s, oy + 17 * s, 9 * s, 2 * s, 0x17232a);
            self.fill_rect(ox + 11 * s, oy + 19 * s, 3 * s, s, if blink { 0xed5143 } else { 0x872f32 });
            // Torso + helmet sprite
            const BODY: [&str; 16] = [
                ".......wwwh......", "......wwvwhh.....", "......whvwhv.....",
                ".......hnnv......", "......yanaso.....", "....yyoooooss....",
                "...yyyooooooss...", "..ayyoowwwwooso..", "..aaoyyyyyyossn..",
                ".aannooooooosnna.", ".an.oyyyyyoss.na.", ".nd.oyooyooss.dn.",
                "..d..sssssss..d..", ".....gbbbbbs.....", ".....gbbbbbb.....",
                "......bbdbb......",
            ];
            for (y, row) in BODY.iter().enumerate() {
                for (x, ch) in row.bytes().enumerate() {
                    let color = match ch {
                        b'w' => 0xfff3db,
                        b'h' => 0xcbd3cf,
                        b'v' => 0x788489,
                        b'n' => 0xbf8264,
                        b'a' => 0xf0bf94,
                        b'o' => 0xed792d,
                        b's' => 0xba4d25,
                        b'y' => 0xffac58,
                        b'b' => 0x283545,
                        b'd' => 0x17232a,
                        b'g' => 0x465263,
                        _ => continue,
                    };
                    self.fill_rect(ox + (x as i32 + 4) * s, oy + (y as i32 + 1) * s, s, s, color);
                }
            }
        }

        fn draw_profile(&mut self, route: &Route, distance: f64, x: i32, y: i32, w: i32, h: i32) {
            self.fill_rect(x, y, w, h, INK);
            let mut heights = Vec::with_capacity(w as usize);
            let mut lo = f64::INFINITY;
            let mut hi = f64::NEG_INFINITY;
            for i in 0..w {
                let e = route.at(route.length * i as f64 / (w - 1).max(1) as f64).elevation;
                lo = lo.min(e);
                hi = hi.max(e);
                heights.push(e);
            }
            let span = (hi - lo).max(1.0);
            for (i, &e) in heights.iter().enumerate() {
                let top = h - 2 - (((e - lo) * (h - 4) as f64 / span).round() as i32);
                self.fill_rect(x + i as i32, y + top, 1, h - top, LINE);
                self.set(x + i as i32, y + top, MINT);
            }
            let frac = (distance.rem_euclid(route.length)) / route.length;
            let mark = x + (frac * (w - 1) as f64).round() as i32;
            self.fill_rect(mark, y, 2, h, ORANGE);
        }

        fn draw_frame(&mut self, route: &Route, ride: &Ride, workout: Option<&Workout>, mode: &str, paused: bool, ftp: Option<f64>, crank: f64) {
            self.clear(INK);
            // Header
            for x in [14, 22, 30] {
                self.fill_rect(x, 12, 4, 12, ORANGE);
            }
            self.draw_text("SPINLOCK", 48, 5, 26.0, PAPER, false);
            self.fill_rect(188, 8, 1, 20, LINE);
            self.draw_text(&route.name, 200, 9, 18.0, PAPER, false);
            self.draw_text(mode, W as i32 - 16, 9, 17.0, MINT, true);

            // 3D world
            let rows = ((ROAD_H as f64 * 320.0) / (2.0 * W as f64)).round() as i64;
            let (pb, labels) = render_world_landscape_with_labels(route, ride, workout, paused, 320, rows, ftp);
            self.blit_world(&pb);
            if route.scenery.is_some() {
                self.draw_world_labels(&labels, 320, rows, paused || workout.is_some());
            }

            let phase = if paused { 0 } else { (crank as usize) % 4 };
            let sway = if !paused && route.at(ride.distance).grade >= 0.06 && ride.watts.unwrap_or(0.0) >= 170.0 {
                [-2, 0, 2, 0][phase]
            } else {
                0
            };
            let blink = !paused && ((ride.elapsed * 3.5) as i64) % 2 == 0;
            // On a road the rider sits in the right-hand lane; inside a ground plan the view follows the rider's own line.
            let mut lane = (W / 10) as f64;
            if let Some(plan) = route.scenery.as_ref().and_then(|s| s.plan.as_ref()) {
                let at = ride.distance.rem_euclid(route.length);
                let dist_outside = (plan.start - at).max(at - plan.end).max(0.0);
                lane *= (dist_outside / 40.0).min(1.0);
            }
            self.draw_rider((W / 2) as i32 + lane.round() as i32 + sway, (ROAD_Y + ROAD_H) as i32 - 13, phase, blink);

            // Bottom HUD bar (y=540..600)
            self.fill_rect(0, 540, W as i32, 60, DECK);
            self.fill_rect(0, 540, W as i32, 1, LINE);

            let watts_s = ride.watts.map(|v| format!("{} W", v.round() as i64)).unwrap_or_else(|| "-- W".into());
            let cad_s = ride.cadence.map(|v| format!("{} rpm", v.round() as i64)).unwrap_or_else(|| "-- rpm".into());
            let hr_s = ride.hr.map(|v| format!("{} bpm", v.round() as i64)).unwrap_or_else(|| "-- bpm".into());
            let spd_s = format!("{:.1} km/h", ride.speed * 3.6);
            let dist_s = format!("{:.2} km", ride.distance / 1000.0);
            let grade_s = format!("{:+.1}%", route.at(ride.distance).grade * 100.0);

            self.draw_text(&watts_s, 18, 548, 22.0, ORANGE, false);
            self.draw_text(&cad_s, 18, 574, 15.0, MUTED, false);
            self.draw_text(&hr_s, 125, 550, 18.0, PAPER, false);
            self.draw_text(&spd_s, 125, 574, 15.0, MUTED, false);
            self.draw_text(&clock(ride.elapsed), 245, 550, 18.0, PAPER, false);
            self.draw_text(&format!("{dist_s}  {grade_s}"), 245, 574, 15.0, MINT, false);

            self.draw_profile(route, ride.distance, 430, 556, 200, 28);

            // Buttons: Pause, Finish, Save
            for (x, label, primary) in [(660, if paused { "Resume" } else { "Pause" }, false), (758, "Finish", true), (856, "Save", false)] {
                self.fill_rect(x, 552, 88, 36, if primary { ORANGE } else { INK });
                self.stroke_rect(x, 552, 88, 36, if primary { ORANGE } else { LINE });
                self.draw_text(label, x + 12, 561, 16.0, if primary { INK } else { PAPER }, false);
            }

            if paused {
                self.fill_rect(350, 250, 260, 76, DECK);
                self.stroke_rect(350, 250, 260, 76, ORANGE);
                self.draw_text("PAUSED", 480, 262, 26.0, ORANGE, true);
                self.draw_text("Space: resume  F: finish  Q: save", 366, 298, 14.0, PAPER, false);
            }
        }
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

    pub fn run_gui_ride(state: GuiRideState<'_>) -> Result<bool, String> {
        // Headless dummy mode for CI smoke tests (`SDL_VIDEODRIVER=dummy`)
        if matches!(std::env::var("SDL_VIDEODRIVER").as_deref(), Ok("dummy" | "offscreen")) {
            return run_headless_gui(state);
        }

        let fb = Framebuffer::new()?;
        let event_loop = EventLoop::new().map_err(|e| format!("Could not open display: {e}"))?;

        struct App<'a> {
            state: GuiRideState<'a>,
            fb: Framebuffer,
            window: Option<Rc<Window>>,
            surface: Option<softbuffer::Surface<Rc<Window>, Rc<Window>>>,
            sensors: DemoSensors,
            control: RideControl<'a>,
            paused: bool,
            finished: bool,
            error: Option<String>,
            crank: f64,
            start_clock: Instant,
            prev_tick: Instant,
            last_sample: f64,
            last_time: Option<Timestamp>,
            end_elapsed: f64,
            fullscreen: bool,
            cursor: (f64, f64),
            stats_start: Instant,
            stats_frames: u32,
        }

        impl<'a> App<'a> {
            fn record(&mut self, now: Instant) {
                let offset = now.duration_since(self.start_clock).as_secs_f64();
                let stamp = self.state.origin.add_secs(offset);
                if self.last_time.is_none_or(|lt| stamp.diff_secs(lt) >= 0.001) {
                    if let Some(j) = self.state.journal_log.as_deref_mut() {
                        if let Err(e) = j.append(stamp, self.state.ride, self.state.log.new_segment) {
                            self.error = Some(e);
                            return;
                        }
                    }
                    if let Err(e) = self.state.log.append(
                        stamp,
                        self.state.route.at(self.state.ride.distance),
                        self.state.ride.watts,
                        self.state.ride.cadence,
                        self.state.ride.hr,
                    ) {
                        self.error = Some(e);
                        return;
                    }
                    self.last_time = Some(stamp);
                }
                self.last_sample = self.state.ride.elapsed;
            }

            fn toggle_pause(&mut self) {
                if !self.paused {
                    if self.last_time.is_some() && self.state.ride.elapsed > self.last_sample + 0.001 {
                        self.record(self.prev_tick);
                    }
                    if let Some(t) = self.state.trainer {
                        if let Err(e) = t.pause() {
                            self.error = Some(e);
                            return;
                        }
                    }
                    self.state.ride.speed = 0.0;
                    self.paused = true;
                } else {
                    self.control.reset();
                    self.paused = false;
                    self.state.log.new_segment = true;
                }
                self.prev_tick = Instant::now();
            }

            fn present(&mut self) {
                let (Some(win), Some(surf)) = (self.window.as_ref(), self.surface.as_mut()) else {
                    return;
                };
                let size = win.inner_size();
                if size.width == 0 || size.height == 0 {
                    return;
                }
                let _ = surf.resize(
                    NonZeroU32::new(size.width).unwrap(),
                    NonZeroU32::new(size.height).unwrap(),
                );
                if let Ok(mut buf) = surf.buffer_mut() {
                    let dw = size.width as usize;
                    let dh = size.height as usize;
                    for y in 0..dh {
                        let sy = (y * H / dh).min(H - 1);
                        let src_row = sy * W;
                        let dst_row = y * dw;
                        for x in 0..dw {
                            let sx = (x * W / dw).min(W - 1);
                            buf[dst_row + x] = self.fb.pixels[src_row + sx];
                        }
                    }
                    let _ = buf.present();
                }
            }
        }

        impl<'a> ApplicationHandler for App<'a> {
            fn resumed(&mut self, event_loop: &ActiveEventLoop) {
                if self.window.is_none() {
                    let attrs = Window::default_attributes()
                        .with_title("Spinlock")
                        .with_inner_size(LogicalSize::new(W as f64, H as f64));
                    if let Ok(w) = event_loop.create_window(attrs) {
                        let rc = Rc::new(w);
                        if let Ok(ctx) = softbuffer::Context::new(rc.clone()) {
                            if let Ok(surf) = softbuffer::Surface::new(&ctx, rc.clone()) {
                                self.surface = Some(surf);
                            }
                        }
                        self.window = Some(rc);
                    }
                }
            }

            fn window_event(&mut self, event_loop: &ActiveEventLoop, _id: WindowId, event: WindowEvent) {
                match event {
                    WindowEvent::CloseRequested => {
                        self.finished = false;
                        event_loop.exit();
                    }
                    WindowEvent::CursorMoved { position, .. } => {
                        self.cursor = (position.x, position.y);
                    }
                    WindowEvent::MouseInput { state: ElementState::Pressed, button: MouseButton::Left, .. } => {
                        if let Some(win) = &self.window {
                            let sz = win.inner_size();
                            if sz.width > 0 && sz.height > 0 {
                                let gx = self.cursor.0 * W as f64 / sz.width as f64;
                                let gy = self.cursor.1 * H as f64 / sz.height as f64;
                                if (552.0..=588.0).contains(&gy) {
                                    if (660.0..=748.0).contains(&gx) {
                                        self.toggle_pause();
                                        if self.error.is_some() {
                                            event_loop.exit();
                                        }
                                    } else if (758.0..=846.0).contains(&gx) {
                                        self.finished = true;
                                        event_loop.exit();
                                    } else if (856.0..=944.0).contains(&gx) {
                                        self.finished = false;
                                        event_loop.exit();
                                    }
                                }
                            }
                        }
                    }
                    WindowEvent::KeyboardInput { event, .. } if event.state == ElementState::Pressed => {
                        if let PhysicalKey::Code(code) = event.physical_key {
                            match code {
                                KeyCode::Space | KeyCode::KeyP | KeyCode::Escape => {
                                    self.toggle_pause();
                                    if self.error.is_some() {
                                        event_loop.exit();
                                    }
                                }
                                KeyCode::KeyF => {
                                    self.finished = true;
                                    event_loop.exit();
                                }
                                KeyCode::KeyQ => {
                                    self.finished = false;
                                    event_loop.exit();
                                }
                                KeyCode::F11 => {
                                    self.fullscreen = !self.fullscreen;
                                    if let Some(win) = &self.window {
                                        win.set_fullscreen(if self.fullscreen {
                                            Some(Fullscreen::Borderless(None))
                                        } else {
                                            None
                                        });
                                    }
                                }
                                _ => {}
                            }
                        }
                    }
                    WindowEvent::RedrawRequested => {
                        self.present();
                    }
                    _ => {}
                }
            }

            fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
                if event_loop.exiting() {
                    return;
                }
                if crate::interrupted() {
                    self.finished = false;
                    event_loop.exit();
                    return;
                }
                if self.error.is_some() {
                    event_loop.exit();
                    return;
                }
                if let Some(reason) = self.state.trainer.and_then(Trainer::stop_reason) {
                    self.error = Some(reason);
                    event_loop.exit();
                    return;
                }
                let now = Instant::now();
                let dt = now.duration_since(self.prev_tick).as_secs_f64().min(1.0);
                if dt < 1.0 / 30.0 {
                    event_loop.set_control_flow(ControlFlow::WaitUntil(self.prev_tick + Duration::from_millis(33)));
                    return;
                }
                self.prev_tick = now;

                let step = self.state.workout.map(|w| w.at(self.state.ride.elapsed));
                let grade = self.state.route.at(self.state.ride.distance).grade;
                let mode_str = if self.paused {
                    "PAUSED".to_string()
                } else {
                    let (mode, target) = match self.control.apply(step.as_ref(), grade, self.state.ride.elapsed) {
                        Ok(pair) => pair,
                        Err(e) => {
                            self.error = Some(e);
                            event_loop.exit();
                            return;
                        }
                    };
                    let telemetry = match self.state.trainer {
                        Some(t) => t.telemetry(),
                        None => self.sensors.read(self.state.ride.elapsed, dt, target.map(|v| v as f64), grade),
                    };
                    if self.last_time.is_none() {
                        (self.state.ride.watts, self.state.ride.cadence, self.state.ride.hr) = telemetry;
                        self.record(now);
                    }
                    self.state.ride.tick_with_cda(self.state.route, self.state.mass, dt, telemetry, self.state.cda);
                    self.crank = (self.crank + dt * self.state.ride.cadence.unwrap_or(0.0) / 15.0) % 4.0;
                    if self.state.ride.elapsed - self.last_sample >= 1.0 {
                        self.record(now);
                        if self.error.is_some() {
                            event_loop.exit();
                            return;
                        }
                    }
                    if self.state.ride.elapsed >= self.end_elapsed {
                        self.finished = self.state.workout.is_some_and(|w| self.state.ride.elapsed >= w.duration());
                        event_loop.exit();
                    }
                    let src = if self.state.trainer.is_some() { "LIVE" } else { "DEMO" };
                    format!("{src} / {mode}")
                };

                self.fb.draw_frame(
                    self.state.route,
                    self.state.ride,
                    self.state.workout,
                    &mode_str,
                    self.paused,
                    self.state.ftp,
                    self.crank,
                );
                self.present();
                if self.state.gui_stats {
                    self.stats_frames += 1;
                    let sdt = now.duration_since(self.stats_start).as_secs_f64();
                    if sdt >= 5.0 {
                        println!("{:.1} FPS", self.stats_frames as f64 / sdt);
                        self.stats_frames = 0;
                        self.stats_start = now;
                    }
                }
                event_loop.set_control_flow(ControlFlow::WaitUntil(now + Duration::from_millis(33)));
            }
        }

        let end_elapsed = (state.ride.elapsed + state.duration.unwrap_or(f64::INFINITY))
            .min(state.workout.map_or(f64::INFINITY, Workout::duration));
        let trainer = state.trainer;
        let mut sensors = DemoSensors::default();
        if let Some(w) = state.ride.watts {
            sensors.power = w;
            if let Some(h) = state.ride.hr {
                sensors.pulse = h;
            }
        }
        let now = Instant::now();
        let mut app = App {
            state,
            fb,
            window: None,
            surface: None,
            sensors,
            control: RideControl::new(trainer),
            paused: false,
            finished: false,
            error: None,
            crank: 0.0,
            start_clock: now,
            prev_tick: now,
            last_sample: f64::NEG_INFINITY,
            last_time: None,
            end_elapsed,
            fullscreen: false,
            cursor: (0.0, 0.0),
            stats_start: now,
            stats_frames: 0,
        };
        event_loop.run_app(&mut app).map_err(|e| format!("GUI loop failed: {e}"))?;
        if app.last_time.is_some() && app.state.ride.elapsed > app.last_sample + 0.001 {
            app.record(app.prev_tick);
        }
        if let Some(err) = app.error {
            return Err(err);
        }
        Ok(app.finished)
    }

    fn run_headless_gui(mut state: GuiRideState<'_>) -> Result<bool, String> {
        let mut fb = Framebuffer::new()?;
        let mut sensors = DemoSensors::default();
        let mut control = RideControl::new(state.trainer);
        let default_dur = if state.workout.is_some() { f64::INFINITY } else { 1.0 };
        let end_elapsed = (state.ride.elapsed + state.duration.unwrap_or(default_dur))
            .min(state.workout.map_or(f64::INFINITY, Workout::duration));
        let start_clock = Instant::now();
        let mut prev = start_clock;
        let mut last_sample = f64::NEG_INFINITY;
        let mut last_time: Option<Timestamp> = None;
        let mut crank = 0.0;

        let flush_partial = |state: &mut GuiRideState<'_>, prev: Instant, last_time: Option<Timestamp>, last_sample: f64| {
            if last_time.is_some() && state.ride.elapsed > last_sample + 0.001 {
                let stamp = state.origin.add_secs(prev.duration_since(start_clock).as_secs_f64());
                if let Some(j) = state.journal_log.as_deref_mut() {
                    let _ = j.append(stamp, state.ride, state.log.new_segment);
                }
                let _ = state.log.append(stamp, state.route.at(state.ride.distance), state.ride.watts, state.ride.cadence, state.ride.hr);
            }
        };

        loop {
            if crate::interrupted() {
                flush_partial(&mut state, prev, last_time, last_sample);
                return Ok(false);
            }
            if let Some(reason) = state.trainer.and_then(Trainer::stop_reason) {
                flush_partial(&mut state, prev, last_time, last_sample);
                return Err(reason);
            }
            let step = state.workout.map(|w| w.at(state.ride.elapsed));
            let grade = state.route.at(state.ride.distance).grade;
            let (mode, target) = control.apply(step.as_ref(), grade, state.ride.elapsed)?;
            if last_time.is_none() {
                let t = match state.trainer {
                    Some(tr) => tr.telemetry(),
                    None => sensors.read(0.0, 0.0, target.map(|v| v as f64), grade),
                };
                (state.ride.watts, state.ride.cadence, state.ride.hr) = t;
                let stamp = state.origin;
                if let Some(j) = state.journal_log.as_deref_mut() {
                    j.append(stamp, state.ride, state.log.new_segment)?;
                }
                state.log.append(stamp, state.route.at(state.ride.distance), state.ride.watts, state.ride.cadence, state.ride.hr)?;
                last_time = Some(stamp);
                last_sample = state.ride.elapsed;
            }
            let src = if state.trainer.is_some() { "LIVE" } else { "DEMO" };
            fb.draw_frame(state.route, state.ride, state.workout, &format!("{src} / {mode}"), false, state.ftp, crank);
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
            if state.ride.elapsed - last_sample >= 1.0 || state.ride.elapsed >= end_elapsed {
                let stamp = state.origin.add_secs(now.duration_since(start_clock).as_secs_f64());
                if last_time.is_none_or(|lt| stamp.diff_secs(lt) >= 0.001) {
                    if let Some(j) = state.journal_log.as_deref_mut() {
                        j.append(stamp, state.ride, state.log.new_segment)?;
                    }
                    state.log.append(stamp, state.route.at(state.ride.distance), state.ride.watts, state.ride.cadence, state.ride.hr)?;
                    last_time = Some(stamp);
                }
                last_sample = state.ride.elapsed;
            }
            if state.ride.elapsed >= end_elapsed {
                return Ok(state.workout.is_some_and(|w| state.ride.elapsed >= w.duration()));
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

    pub fn run_gui_ride(_state: GuiRideState<'_>) -> Result<bool, String> {
        Err("This build was compiled without GUI support (enable the 'gui' feature).".into())
    }
}

pub use gui_impl::{run_gui_ride, GuiRideState};
