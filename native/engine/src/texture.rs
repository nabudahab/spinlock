//! Fixed pictures in square cells, drawn at any size with hard edges.
//!
//! Magnified cells keep their original edges. In the distance each pixel combines only the cells
//! that project into it, so approaching a tree never switches its entire crown to a new pattern.

use crate::color::{Rgb, HAZE};
use crate::pixels::PixelBuffer;

/// Red, green and blue weighted by cover, and the cover itself.
type Sum = [f32; 4];

#[inline(always)]
fn each(f: impl Fn(usize) -> f32) -> Sum {
    [f(0), f(1), f(2), f(3)]
}

/// A screen pixel covers the cell under its centre up close, and a span of cell centres at a distance.
#[inline]
fn footprint(pixel: i64, origin: f64, cell: f64, count: usize) -> std::ops::Range<usize> {
    let start = (pixel as f64 - origin) / cell;
    if cell >= 1.0 {
        let at = ((start + 0.5 / cell) as usize).min(count - 1);
        return at..at + 1;
    }
    let from = ((start + 0.5) as usize).min(count - 1);
    let to = ((start + 1.0 / cell + 0.5) as usize).clamp(from + 1, count);
    from..to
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
        // Near the camera one leaf covers many pixels. Paint each cell once as a rectangle.
        if cell >= 1.0 {
            let edge = |at: f64| (at - 0.5).ceil() as i64;
            let mut x0 = edge(left).clamp(0, pb.w);
            for (i, strip) in self.down.chunks_exact(self.h + 1).enumerate() {
                let x1 = edge(left + (i + 1) as f64 * cell).clamp(0, pb.w);
                if x1 > x0 {
                    let mut y0 = edge(top).max(0);
                    for j in 0..self.h {
                        if y0 >= pb.clip_bottom {
                            break;
                        }
                        let y1 = edge(top + (j + 1) as f64 * cell).clamp(0, pb.clip_bottom);
                        if let Some(tone) = Self::tone(strip, j, j + 1, haze, 1) {
                            for y in y0..y1 {
                                pb.fill_row(y, x0, x1, tone);
                            }
                        }
                        y0 = y1;
                    }
                }
                x0 = x1;
            }
            return;
        }
        let end = left + self.w as f64 * cell;
        let mut strip = Vec::new();
        for x in ((left - 0.5).ceil() as i64).max(0)..((end - 0.5).ceil() as i64).min(pb.w) {
            let columns = footprint(x, left, cell, self.w);
            let wide = columns.len();
            self.gather(columns, &mut strip);
            self.paint(pb, x, &strip, wide, top, cell, haze);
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
            let (start, wide) = if across <= 1.0 {
                (at, 1)
            } else {
                let n = (from + across).round() - from.round();
                (column(from.round()), (n as usize).clamp(1, self.w))
            };
            self.gather(start..start + wide, strip);
            self.paint(pb, x, strip, wide, top, cell, haze);
        }
    }

    /// The running totals from the top of some columns taken together.
    fn gather(&self, columns: std::ops::Range<usize>, strip: &mut Vec<Sum>) {
        strip.clear();
        strip.resize(self.h + 1, [0.0; 4]);
        for x in columns {
            let from = (x % self.w) * (self.h + 1);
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

    /// One screen column, with each row sampled over its own span of cells.
    #[allow(clippy::too_many_arguments)]
    fn paint(&self, pb: &mut PixelBuffer, x: i64, strip: &[Sum], wide: usize, top: f64, cell: f64, haze: f64) {
        let bottom = top + self.h as f64 * cell;
        let (mut held, mut tone) = (0..0, None);
        for y in ((top - 0.5).ceil() as i64).max(0)..((bottom - 0.5).ceil() as i64).min(pb.clip_bottom) {
            let rows = footprint(y, top, cell, self.h);
            if rows != held {
                tone = Self::tone(strip, rows.start, rows.end, haze, wide);
                held = rows;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distant_pixels_take_only_their_share_of_a_picture() {
        let colors = [Rgb(12, 86, 34), Rgb(172, 132, 16), Rgb(6, 82, 40)];
        let cells: Vec<_> = colors.iter().flat_map(|&c| vec![vec![Some(c); 3]; 3]).collect();
        let mut frame = PixelBuffer::new(3, 1);
        Texture::new(&cells).draw(&mut frame, 0.0, 0.0, 1.0 / 3.0, 0.0);
        assert_eq!(frame.px[..3], colors);
    }

    #[test]
    fn a_minified_wall_samples_across_the_seam() {
        let columns = [20, 80, 220, 40].map(|r| vec![Some(Rgb(r, 0, 0))]);
        let mut frame = PixelBuffer::new(1, 1);
        Texture::new(&columns).draw_column(&mut frame, 0, -1.0, 1.0, 0.0, 1.0, 0.0, &mut Vec::new());
        assert_eq!(frame.get(0, 0), Rgb(30, 0, 0));
    }
}
