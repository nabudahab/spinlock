//! Fixed pictures in square cells, drawn at any size and between pixels.
//!
//! A tree or a hedge is one picture that never changes. Each screen pixel takes the average of exactly the part of
//! the picture it covers, so as the rider comes closer the picture grows and slides evenly: its cells keep their
//! tones and their places, and no edge jumps by a whole pixel.

use crate::color::{Rgb, HAZE};
use crate::pixels::PixelBuffer;

/// Red, green and blue weighted by cover, and the cover itself.
type Sum = [f32; 4];

#[inline(always)]
fn each(f: impl Fn(usize) -> f32) -> Sum {
    [f(0), f(1), f(2), f(3)]
}

/// Where a column of a picture goes: between the rows *top* and *bottom*, faded towards the haze (0 to 8, as in
/// `tint`). A *cover* below 1 lets what is behind it through.
#[derive(Clone, Copy)]
pub struct Place {
    pub top: f64,
    pub bottom: f64,
    pub haze: f64,
    pub cover: f64,
}

pub struct Texture {
    pub w: usize,
    pub h: usize,
    /// For each column, the running totals of its cells from the top: h + 1 of them.
    down: Vec<Sum>,
}

impl Texture {
    /// A picture given column by column, each column top first; missing cells are clear.
    pub fn new(columns: &[Vec<Option<Rgb>>]) -> Texture {
        let (w, h) = (columns.len(), columns.iter().map(Vec::len).max().unwrap_or(0).max(1));
        let mut down = Vec::with_capacity(w * (h + 1));
        for column in columns {
            let mut total = [0.0; 4];
            down.push(total);
            for y in 0..h {
                if let Some(Some(c)) = column.get(y) {
                    let cell = [c.0 as f32, c.1 as f32, c.2 as f32, 1.0];
                    total = each(|k| total[k] + cell[k]);
                }
                down.push(total);
            }
        }
        Texture { w, h, down }
    }

    /// Draw the whole picture with its left edge at *left*, *cell* pixels to a cell across.
    pub fn draw(&self, pb: &mut PixelBuffer, left: f64, cell: f64, place: Place) {
        let end = left + self.w as f64 * cell;
        let mut strip = Vec::new();
        let mut held = -1;
        for x in (left.floor() as i64).max(0)..(end.ceil() as i64).min(pb.w) {
            let (u0, u1) = ((x as f64 - left) / cell, ((x + 1) as f64 - left) / cell);
            // Neighbouring pixels inside one cell are the same.
            let inside = if u0.floor() == u1.floor() { u0 as i64 } else { -1 };
            if inside < 0 || inside != held {
                self.gather(u0.max(0.0), u1.min(self.w as f64), cell, &mut strip);
            }
            held = inside;
            self.paint(pb, x, &strip, place);
        }
    }

    /// Draw screen column *x* of a wall whose picture repeats along it: the cells from *u0* to *u1*. `strip` is
    /// working space.
    pub fn draw_column(&self, pb: &mut PixelBuffer, x: i64, u0: f64, u1: f64, place: Place, strip: &mut Vec<Sum>) {
        let (middle, half) = ((u0 + u1) / 2.0, ((u1 - u0).abs() / 2.0).max(0.01));
        self.gather(middle - half, middle + half, 0.5 / half, strip);
        self.paint(pb, x, strip, place);
    }

    /// The running totals from the top of everything between *u0* and *u1* cells along, times *scale*.
    fn gather(&self, u0: f64, u1: f64, scale: f64, strip: &mut Vec<Sum>) {
        strip.clear();
        strip.resize(self.h + 1, [0.0; 4]);
        for i in u0.floor() as i64..u1.ceil() as i64 {
            let share = ((u1.min((i + 1) as f64) - u0.max(i as f64)) * scale) as f32;
            let from = i.rem_euclid(self.w as i64) as usize * (self.h + 1);
            for (total, cell) in strip.iter_mut().zip(&self.down[from..from + self.h + 1]) {
                *total = each(|k| total[k] + cell[k] * share);
            }
        }
    }

    fn paint(&self, pb: &mut PixelBuffer, x: i64, strip: &[Sum], place: Place) {
        let Place { top, bottom, haze, cover } = place;
        let (y0, y1) = ((top.floor() as i64).max(0), (bottom.ceil() as i64).min(pb.clip_bottom));
        if y0 >= y1 || bottom <= top {
            return;
        }
        let per = (self.h as f64 / (bottom - top)) as f32; // cells to a pixel
        let height = self.h as f32;
        let fade = (haze.clamp(0.0, 8.0) * 0.056) as f32;
        let air = [HAZE.0 as f32, HAZE.1 as f32, HAZE.2 as f32];
        let scale = cover as f32 / per;
        // (cell, how far into it) at a screen row
        let cell_at = |y: i64| {
            let v = ((y as f64 - top) as f32 * per).clamp(0.0, height);
            let i = (v as usize).min(self.h - 1);
            (i, v - i as f32)
        };
        let total_at = |(i, f): (usize, f32)| each(|k| strip[i][k] + (strip[i + 1][k] - strip[i][k]) * f);
        let mut from = cell_at(y0);
        let mut above = total_at(from);
        let mut held = usize::MAX;
        let (mut own, mut seen) = ([0.0f32; 3], 0.0f32);
        let mut at = pb.idx(x, y0);
        for y in y0..y1 {
            let to = cell_at(y + 1);
            let below = total_at(to);
            // Neighbouring pixels inside one cell are the same.
            if from.0 != to.0 || held != to.0 || y + 1 == y1 {
                let share = each(|k| (below[k] - above[k]) * scale);
                seen = share[3].min(1.0);
                own = [0, 1, 2].map(|k| share[k] * (1.0 - fade) + air[k] * fade * seen + 0.5);
                held = if from.0 == to.0 { to.0 } else { usize::MAX };
            }
            (from, above) = (to, below);
            if seen > 0.996 {
                pb.px[at] = Rgb(own[0] as u8, own[1] as u8, own[2] as u8);
            } else if seen > 0.004 {
                let (under, rest) = (pb.px[at], 1.0 - seen);
                pb.px[at] = Rgb(
                    (under.0 as f32 * rest + own[0]) as u8,
                    (under.1 as f32 * rest + own[1]) as u8,
                    (under.2 as f32 * rest + own[2]) as u8,
                );
            }
            at += pb.w as usize;
        }
    }
}
