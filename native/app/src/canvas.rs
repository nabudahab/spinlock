//! The window's page, drawn on the world's own pixel grid: scenery, text and lines all use the same square
//! pixels, and the page grows to fill whatever shape the window has.

use spinlock_engine::{render_world_landscape_with_labels, Label, Ride, Route, Workout};

use crate::font::{Font, BIG, SMALL};

/// The smallest page for menus and setup screens. A page pixel is as large as it can be while this still fits the window.
pub const MIN_W: i32 = 320;
pub const MIN_H: i32 = 200;

/// The smallest page during a ride.
pub const RIDE_W: i32 = 240;
pub const RIDE_H: i32 = 150;

pub const INK: u32 = 0x0b1614;
pub const SHADE: u32 = 0x3c5147;
pub const PAPER: u32 = 0xfbf6e2;
pub const MUTED: u32 = 0xbbcbba;
pub const ORANGE: u32 = 0xffa064;
pub const MINT: u32 = 0xb4dc9a;
pub const RED: u32 = 0xff8f86;

/// Height of the course line along the bottom edge.
const HORIZON: i32 = 10;

fn pack(c: (u8, u8, u8)) -> u32 {
    ((c.0 as u32) << 16) | ((c.1 as u32) << 8) | c.2 as u32
}

pub fn text_width(text: &str, font: &Font) -> i32 {
    text.chars().count() as i32 * font.width
}

/// `text` cut to fit `width`.
pub fn fit(text: &str, width: i32) -> String {
    let room = (width / SMALL.width).max(2) as usize;
    if text.chars().count() <= room {
        return text.to_string();
    }
    let cut: String = text.chars().take(room - 2).collect();
    format!("{}..", cut.trim_end())
}

/// Split `text` into lines of at most `room` characters, breaking words only when they fill a line alone.
fn wrap(text: &str, room: usize) -> Vec<String> {
    let mut lines = vec![String::new()];
    for word in text.split_whitespace() {
        let mut word: Vec<char> = word.chars().collect();
        loop {
            let line = lines.last_mut().unwrap();
            let used = line.chars().count();
            let gap = usize::from(used > 0);
            if used + gap + word.len() <= room {
                line.extend(std::iter::repeat_n(' ', gap).chain(word));
                break;
            }
            if used == 0 {
                line.extend(word.drain(..room));
                if word.is_empty() {
                    break;
                }
            }
            lines.push(String::new());
        }
    }
    lines
}

pub struct Canvas {
    pub w: i32,
    pub h: i32,
    pub pixels: Vec<u32>,
}

impl Canvas {
    pub fn new() -> Self {
        Self { w: MIN_W, h: MIN_H, pixels: vec![INK; (MIN_W * MIN_H) as usize] }
    }

    fn grid_for(width: u32, height: u32, min_w: i32, min_h: i32) -> (u32, i32, i32) {
        let pitch = (width / min_w as u32).min(height / min_h as u32).max(1);
        (pitch, (width.div_ceil(pitch) as i32).max(min_w), (height.div_ceil(pitch) as i32).max(min_h))
    }

    /// Window pixels per page pixel, and the page size that covers a window of this size for menus and setup.
    pub fn grid(width: u32, height: u32) -> (u32, i32, i32) {
        Self::grid_for(width, height, MIN_W, MIN_H)
    }

    /// Window pixels per page pixel, and the page size that covers a window of this size during a ride.
    pub fn ride_grid(width: u32, height: u32) -> (u32, i32, i32) {
        Self::grid_for(width, height, RIDE_W, RIDE_H)
    }

    pub fn resize(&mut self, w: i32, h: i32) {
        if (w, h) != (self.w, self.h) {
            (self.w, self.h) = (w, h);
            self.pixels = vec![INK; (w * h) as usize];
        }
    }

    fn put(&mut self, x: i32, y: i32, color: u32) {
        if x >= 0 && y >= 0 && x < self.w && y < self.h {
            self.pixels[(y * self.w + x) as usize] = color;
        }
    }

    pub fn fill(&mut self, x: i32, y: i32, w: i32, h: i32, color: u32) {
        let (x0, x1) = (x.clamp(0, self.w), (x + w).clamp(0, self.w));
        for row in y.max(0)..(y + h).min(self.h) {
            let start = (row * self.w) as usize;
            self.pixels[start + x0 as usize..start + x1 as usize].fill(color);
        }
    }

    /// Darken a box, from 0 (unchanged) to 1 (ink).
    pub fn dim(&mut self, x: i32, y: i32, w: i32, h: i32, amount: f32) {
        let keep = ((1.0 - amount) * 256.0) as u32;
        let mix = |p: u32, shift: u32| (((p >> shift) & 255) * keep + ((INK >> shift) & 255) * (256 - keep)) >> 8;
        for row in y.max(0)..(y + h).min(self.h) {
            for col in x.max(0)..(x + w).min(self.w) {
                let p = &mut self.pixels[(row * self.w + col) as usize];
                *p = (mix(*p, 16) << 16) | (mix(*p, 8) << 8) | mix(*p, 0);
            }
        }
    }

    /// Darken towards the bottom edge, for a menu that sits on the scenery.
    pub fn dim_floor(&mut self, height: i32) {
        for row in 0..height {
            self.dim(0, self.h - height + row, self.w, 1, 0.68 * (row as f32 / 14.0).min(1.0));
        }
    }

    fn glyphs(&mut self, text: &str, x: i32, y: i32, font: &Font, mut each: impl FnMut(&mut Self, i32, i32)) {
        for (i, ch) in text.chars().enumerate() {
            for (row, bits) in font.glyph(ch).iter().enumerate() {
                for col in 0..font.width {
                    if bits & (0x80 >> col) != 0 {
                        each(self, x + i as i32 * font.width + col, y + row as i32);
                    }
                }
            }
        }
    }

    /// Text straight on the page, for solid plates.
    pub fn plain(&mut self, text: &str, x: i32, y: i32, font: &Font, color: u32) {
        self.glyphs(text, x, y, font, |page, px, py| page.put(px, py, color));
    }

    /// Text with a dark edge, readable over any scenery. Returns the x after it.
    pub fn text(&mut self, text: &str, x: i32, y: i32, font: &Font, color: u32) -> i32 {
        self.glyphs(text, x, y, font, |page, px, py| {
            for (dx, dy) in [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)] {
                page.put(px + dx, py + dy, INK);
            }
        });
        self.plain(text, x, y, font, color);
        x + text_width(text, font)
    }

    pub fn text_right(&mut self, text: &str, right: i32, y: i32, font: &Font, color: u32) {
        self.text(text, right - text_width(text, font), y, font, color);
    }

    pub fn text_center(&mut self, text: &str, y: i32, font: &Font, color: u32) {
        self.text(text, (self.w - text_width(text, font)) / 2, y, font, color);
    }

    /// Word-wrapped small text. Returns the y below it.
    pub fn paragraph(&mut self, text: &str, x: i32, mut y: i32, color: u32, width: i32) -> i32 {
        for line in wrap(text, (width / SMALL.width).max(1) as usize) {
            self.text(&line, x, y, &SMALL, color);
            y += SMALL.height + 2;
        }
        y
    }

    /// Fill the page with the course ahead, its signs and landmark names.
    pub fn world(&mut self, route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, ftp: Option<f64>) {
        self.world_with_avoid(route, ride, workout, paused, ftp, &[]);
    }

    /// Fill the page with the course ahead, keeping landmark names clear of `avoid` boxes `[x, y, w, h]`.
    pub fn world_with_avoid(
        &mut self,
        route: &Route,
        ride: &Ride,
        workout: Option<&Workout>,
        paused: bool,
        ftp: Option<f64>,
        avoid: &[[i32; 4]],
    ) {
        let labels = self.scenery(route, ride, workout, paused, ftp);
        if route.scenery.is_some() {
            self.labels(&labels, avoid);
        }
    }

    /// A `w` by `h` picture of the course from `distance`, without words. `close` zooms in on half the view, with
    /// its top left corner that far across and down the page.
    pub fn picture(route: &Route, distance: f64, w: i32, h: i32, close: Option<(f64, f64)>) -> Self {
        let zoom = if close.is_some() { 2 } else { 1 };
        let mut view = Self { w: w * zoom, h: h * zoom, pixels: vec![INK; (w * h * zoom * zoom) as usize] };
        view.scenery(route, &Ride { distance, ..Ride::default() }, None, true, None);
        let Some((across, down)) = close else { return view };
        let (x, y) = ((view.w as f64 * across) as i32, (view.h as f64 * down) as i32);
        let row = |r: i32| ((y + r) * view.w + x) as usize;
        let pixels = (0..h).flat_map(|r| view.pixels[row(r)..row(r) + w as usize].iter().copied()).collect();
        Self { w, h, pixels }
    }

    pub fn paste(&mut self, picture: &Canvas, x: i32, y: i32) {
        for row in 0..picture.h {
            for col in 0..picture.w {
                self.put(x + col, y + row, picture.pixels[(row * picture.w + col) as usize]);
            }
        }
    }

    fn scenery(&mut self, route: &Route, ride: &Ride, workout: Option<&Workout>, paused: bool, ftp: Option<f64>) -> Vec<Label> {
        let rows = (self.h as i64 + 1) / 2;
        let (scene, labels) = render_world_landscape_with_labels(route, ride, workout, paused, self.w as i64, rows, ftp);
        for (to, from) in self.pixels.iter_mut().zip(&scene.px) {
            *to = pack((from.0, from.1, from.2));
        }
        labels
    }

    fn labels(&mut self, labels: &[Label], avoid: &[[i32; 4]]) {
        let mut taken: Vec<(i32, i32, i32)> = Vec::new();
        let mut said: Vec<&str> = Vec::new();
        for label in labels {
            if taken.len() == 2 {
                break;
            }
            let text = fit(&label.text, (self.w - 10).max(20));
            let (w, h) = (text_width(&text, &SMALL) + 4, 11);
            let x = (label.x as i32 - w / 2).clamp(3, (self.w - w - 3).max(3));
            let y = (label.y as i32 - h / 2).clamp(14, (self.h - h - 42).max(14));
            let clash = |&(ox, oy, ow): &(i32, i32, i32)| x < ox + ow + 3 && x + w + 3 > ox && (y - oy).abs() < h + 3;
            let blocked = |&[ax, ay, aw, ah]: &[i32; 4]| x < ax + aw + 2 && x + w + 2 > ax && y < ay + ah + 2 && y + h + 2 > ay;
            if said.contains(&label.text.as_str()) || taken.iter().any(clash) || avoid.iter().any(blocked) {
                continue;
            }
            said.push(&label.text);
            taken.push((x, y, w));
            self.fill(x, y, w, h, pack((label.plate.0, label.plate.1, label.plate.2)));
            self.plain(&text, x + 2, y + 2, &SMALL, pack((label.ink.0, label.ink.1, label.ink.2)));
        }
    }

    /// The whole lap as a thin line along the bottom edge, with a dot at `distance`. Returns the dot's x.
    pub fn horizon(&mut self, route: &Route, distance: f64) -> i32 {
        let last = (self.w - 1) as f64;
        let heights: Vec<f64> = (0..self.w).map(|x| route.at(route.length * x as f64 / last).elevation).collect();
        let low = heights.iter().copied().fold(f64::INFINITY, f64::min);
        let high = heights.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let top = |e: f64| self.h - 3 - ((e - low) / (high - low).max(1.0) * HORIZON as f64).round() as i32;
        let line: Vec<i32> = heights.iter().map(|&e| top(e)).collect();
        let at = (distance.rem_euclid(route.length) / route.length * last).round() as i32;
        for (x, &y) in line.iter().enumerate() {
            let x = x as i32;
            self.dim(x, y + 1, 1, self.h - y - 1, 0.4);
            // Join steep steps, so the line has no gaps.
            let before = if x > 0 { line[x as usize - 1] } else { y };
            let (from, to) = (y.min(before + 1), y.max(before - 1));
            self.fill(x, from, 1, to - from + 1, if x < at { 0x7fa071 } else { MINT });
        }
        let y = line[at as usize];
        self.fill(at - 2, y - 2, 5, 5, INK);
        self.fill(at - 1, y - 1, 3, 3, ORANGE);
        at
    }

    /// The rider from behind, with the bottom of the wheel at `bottom`.
    pub fn rider(&mut self, center: i32, bottom: i32, phase: usize, blink: bool) {
        let (ox, oy) = (center - 12, bottom - 32);
        let left_off = [0, -2, -4, -2][phase % 4];
        let right_off = [-4, -2, 0, -2][phase % 4];
        // Tire and seat post
        self.fill(ox + 10, oy + 17, 5, 13, 0x17232a);
        self.fill(ox + 12, oy + 23, 1, 5, 0x849198);
        // Legs and shoes
        for (side, off) in [(-1i32, left_off), (1i32, right_off)] {
            let lx = ox + 12 + side * 4;
            self.fill(lx, oy + 16 + off / 2, 2, 5, 0x283545);
            self.fill(lx, oy + 20 + off / 2, 2, (4 + off - off / 2).max(2), 0xbf8264);
            self.fill(lx - 1, oy + 24 + off, 4, 2, 0xefe8d6);
        }
        // Saddle and tail light
        self.fill(ox + 8, oy + 17, 9, 2, 0x17232a);
        self.fill(ox + 11, oy + 19, 3, 1, if blink { 0xed5143 } else { 0x872f32 });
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
                self.put(ox + x as i32 + 4, oy + y as i32 + 1, color);
            }
        }
    }

    /// A title over a dimmed page, with a paragraph under it.
    pub fn message(&mut self, title: &str, detail: &str) {
        let y = self.h / 2 - 34;
        self.text(title, 16, y, &BIG, ORANGE);
        self.paragraph(detail, 16, y + 20, PAPER, self.w - 32);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn page_fills_the_window_with_whole_pixels() {
        assert_eq!(Canvas::grid(960, 600), (3, 320, 200));
        assert_eq!(Canvas::grid(1920, 1200), (6, 320, 200));
        assert_eq!(Canvas::grid(3840, 2400), (12, 320, 200));
        assert_eq!(Canvas::ride_grid(960, 600), (4, 240, 150));
        assert_eq!(Canvas::ride_grid(1920, 1200), (8, 240, 150));
        assert_eq!(Canvas::ride_grid(3840, 2400), (16, 240, 150));
        for (w, h) in [(1853, 1131), (3440, 1440), (2560, 1080), (700, 1000), (200, 100)] {
            let (pitch, cw, ch) = Canvas::grid(w, h);
            assert!(cw as u32 * pitch >= w && ch as u32 * pitch >= h && cw >= MIN_W && ch >= MIN_H);
            let (rpitch, rw, rh) = Canvas::ride_grid(w, h);
            assert!(rw as u32 * rpitch >= w && rh as u32 * rpitch >= h && rw >= RIDE_W && rh >= RIDE_H);
        }
    }

    #[test]
    fn wrapping_keeps_every_character() {
        assert_eq!(wrap("one two three", 7), ["one two", "three"]);
        assert_eq!(wrap("a /very/long/path b", 6), ["a", "/very/", "long/p", "ath b"]);
        assert_eq!(fit("KICKR CORE 5A3F", 50), "KICKR CO..");
        assert_eq!(fit("KICKR", 50), "KICKR");
    }
}
