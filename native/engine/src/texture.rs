//! Fixed pictures in square cells, drawn at any size with hard edges.
//!
//! A tree or a hedge is one picture that never changes. Each screen pixel shows the one cell under its middle, so
//! every edge is sharp, and as the rider comes closer the cells keep their tones and their places. Where cells would
//! be smaller than a pixel, blocks of 2, 4, 8... cells stand in for them, each in one tone.

use crate::color::{Rgb, HAZE};
use crate::pixels::PixelBuffer;

/// Red, green and blue weighted by cover, and the cover itself.
type Sum = [f32; 4];

#[inline(always)]
fn each(f: impl Fn(usize) -> f32) -> Sum {
    [f(0), f(1), f(2), f(3)]
}

/// The fewest cells, doubling from one, that span at least a pixel when one spans *cell* pixels.
fn block(cell: f64) -> usize {
    let mut cells = 1;
    while cells as f64 * cell < 1.0 && cells < 256 {
        cells *= 2;
    }
    cells
}

pub struct Texture {
    pub w: usize,
    pub h: usize,
    /// For each column, the running totals of its cells from the top: h + 1 of them.
    down: Vec<Sum>,
    /// Made of rails and posts, which stay a pixel thick: the cells from one post to the next. 0 for a solid picture.
    posts: usize,
    /// Cells across one post.
    post: usize,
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
        Texture { w, h, down, posts: 0, post: 0 }
    }

    /// The same picture, drawn as rails and posts: each stays at least a pixel thick, until the posts stand too close
    /// together to tell apart and only the rails go on.
    pub fn thin(self) -> Texture {
        let posts = (0..self.w).filter(|&x| self.begins_post(x)).count().max(1);
        let post = (0..self.w).filter(|&x| self.is_post(x)).count() / posts;
        Texture { posts: self.w / posts, post, ..self }
    }

    fn begins_post(&self, x: usize) -> bool {
        self.is_post(x) && !self.is_post((x + self.w - 1) % self.w)
    }

    fn is_post(&self, x: usize) -> bool {
        self.down[x * (self.h + 1) + self.h][3] as usize == self.h
    }

    /// Draw the whole picture with its top left corner at (*left*, *top*), *cell* pixels to a cell, faded towards the
    /// haze (0 to 8, as in `tint`).
    pub fn draw(&self, pb: &mut PixelBuffer, left: f64, top: f64, cell: f64, haze: f64) {
        // Blocks are counted from the middle, so that both sides are cut alike.
        let middle = self.w as i64 / 2;
        let size = (block(cell) as i64).min(middle).max(1);
        let end = left + self.w as f64 * cell;
        let (mut strip, mut held, mut wide) = (Vec::new(), i64::MAX, 0);
        for x in ((left - 0.5).ceil() as i64).max(0)..((end - 0.5).ceil() as i64).min(pb.w) {
            let at = ((((x as f64 + 0.5 - left) / cell) as i64).min(self.w as i64 - 1) - middle).div_euclid(size);
            if at != held {
                let columns = (middle + at * size).max(0) as usize..((middle + (at + 1) * size) as usize).min(self.w);
                wide = columns.len();
                self.gather(columns, &mut strip);
                held = at;
            }
            self.paint(pb, x, &strip, wide, top, cell, size as usize, haze);
        }
    }

    /// Draw screen column *x* of a wall whose picture repeats along it: the column shows the cells from *u0* to *u1*,
    /// standing between the rows *top* and *bottom*. `strip` is working space.
    #[allow(clippy::too_many_arguments)]
    pub fn draw_column(&self, pb: &mut PixelBuffer, x: i64, u0: f64, u1: f64, top: f64, bottom: f64, haze: f64, strip: &mut Vec<Sum>) {
        let top = top.min(bottom - 1.0);
        let cell = (bottom - top) / self.h as f64;
        let (from, across) = (u0.min(u1), (u1 - u0).abs().max(0.01));
        let column = |u: f64| (u.floor() as i64).rem_euclid(self.w as i64) as usize;
        let at = column(from + across / 2.0);
        if self.posts > 0 {
            // A post narrower than a pixel shows in the one pixel it begins in, while the posts stand apart; the other
            // pixels show what hangs between them.
            let at = if across >= self.post as f64 {
                let apart = across * 3.0 <= self.posts as f64;
                let mut cells = (from.ceil() as i64..(from + across).ceil() as i64).map(|u| column(u as f64));
                let begins = cells.find(|&x| self.begins_post(x)).filter(|_| apart);
                begins.or_else(|| (0..self.w).map(|n| (at + n) % self.w).find(|&x| !self.is_post(x))).unwrap_or(at)
            } else {
                at
            };
            self.gather(at..at + 1, strip);
            self.paint_rails(pb, x, strip, top, cell, haze);
        } else {
            let wide = block(1.0 / across);
            let at = at / wide * wide;
            let columns = at..(at + wide).min(self.w);
            let wide = columns.len();
            self.gather(columns, strip);
            self.paint(pb, x, strip, wide, top, cell, block(cell), haze);
        }
    }

    /// The running totals from the top of some columns taken together.
    fn gather(&self, columns: std::ops::Range<usize>, strip: &mut Vec<Sum>) {
        strip.clear();
        strip.resize(self.h + 1, [0.0; 4]);
        for x in columns {
            let from = x * (self.h + 1);
            for (total, cell) in strip.iter_mut().zip(&self.down[from..from + self.h + 1]) {
                *total = each(|k| total[k] + cell[k]);
            }
        }
    }

    /// The tone of the cells *from*..*to* down a strip of *wide* columns, if at least a third of them are painted: enough
    /// to keep the top of a small tree far away.
    fn tone(strip: &[Sum], from: usize, to: usize, haze: f64, wide: usize) -> Option<Rgb> {
        let sum = each(|k| strip[to][k] - strip[from][k]);
        let fade = (haze.clamp(0.0, 8.0) * 0.056) as f32;
        let mix = |own: f32, air: u8| (own / sum[3] * (1.0 - fade) + air as f32 * fade + 0.5) as u8;
        (sum[3] > 0.0 && sum[3] * 3.0 >= (wide * (to - from)) as f32).then(|| Rgb(mix(sum[0], HAZE.0), mix(sum[1], HAZE.1), mix(sum[2], HAZE.2)))
    }

    /// One screen column in blocks *wide* by *tall* cells.
    #[allow(clippy::too_many_arguments)]
    fn paint(&self, pb: &mut PixelBuffer, x: i64, strip: &[Sum], wide: usize, top: f64, cell: f64, tall: usize, haze: f64) {
        let bottom = top + self.h as f64 * cell;
        let (mut held, mut tone) = (usize::MAX, None);
        for y in ((top - 0.5).ceil() as i64).max(0)..((bottom - 0.5).ceil() as i64).min(pb.clip_bottom) {
            let at = (((y as f64 + 0.5 - top) / cell) as usize).min(self.h - 1) / tall;
            if at != held {
                tone = Self::tone(strip, at * tall, ((at + 1) * tall).min(self.h), haze, wide);
                held = at;
            }
            if let Some(tone) = tone {
                pb.put(x, y, tone);
            }
        }
    }

    /// One screen column of rails and posts.
    fn paint_rails(&self, pb: &mut PixelBuffer, x: i64, strip: &[Sum], top: f64, cell: f64, haze: f64) {
        let tone = |i: usize| Self::tone(strip, i, i + 1, haze, 1);
        let row = |i: usize| (top + i as f64 * cell).round() as i64;
        let mut i = 0;
        while i < self.h {
            let from = i;
            while i < self.h && tone(i).is_some() {
                i += 1;
            }
            if i > from {
                let first = row(from);
                let rows = (row(i) - first).max(1);
                for y in first.max(0)..(first + rows).min(pb.clip_bottom) {
                    let at = from + ((y - first) * (i - from) as i64 / rows) as usize;
                    if let Some(tone) = tone(at) {
                        pb.put(x, y, tone);
                    }
                }
            }
            i += 1;
        }
    }
}
