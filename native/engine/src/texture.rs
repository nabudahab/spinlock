//! Fixed pictures in square cells. Only pixels straddling an edge mix neighbouring colours.
//! Horizontal and vertical coverage include transparent space outside the picture.

use crate::color::{Rgb, HAZE};
use crate::pixels::PixelBuffer;

/// Red, green and blue weighted by cover, and the cover itself.
type Sum = [f32; 4];

#[inline(always)]
fn each(f: impl Fn(usize) -> f32) -> Sum {
    [f(0), f(1), f(2), f(3)]
}

/// One pixel crossing cell boundaries, or a run of pixels entirely inside one cell.
#[derive(Clone)]
struct Span {
    pixels: std::ops::Range<i64>,
    from: f64,
    to: f64,
    weight: f32,
}

fn spans(origin: f64, cell: f64, count: usize, limit: i64) -> impl Iterator<Item = Span> {
    let mut p = (origin.floor() as i64).max(0);
    let end = ((origin + cell * count as f64).ceil() as i64).min(limit);
    let scale = cell.recip();
    std::iter::from_fn(move || {
        if p >= end {
            return None;
        }
        let start = p;
        let lo = (start as f64 - origin) * scale;
        let hi = lo + scale;
        let i = lo as i64 as f64;
        if lo >= 0.0 && hi <= i + 1.0 {
            p = ((origin + (i + 1.0) * cell) as i64).clamp(start + 1, end);
            Some(Span { pixels: start..p, from: i, to: i + 1.0, weight: 1.0 })
        } else {
            p += 1;
            Some(Span { pixels: start..p, from: lo.clamp(0.0, count as f64), to: hi.min(count as f64), weight: cell as f32 })
        }
    })
}

#[inline]
fn integral(strip: &[Sum], y: f64) -> Sum {
    let i = y as usize;
    let f = (y - i as f64) as f32;
    let a = strip[i];
    if f == 0.0 { a } else { each(|k| a[k] + (strip[i + 1][k] - a[k]) * f) }
}

pub struct Texture {
    pub w: usize,
    pub h: usize,
    /// For each column, the running totals of its cells from the top: h + 1 of them.
    down: Vec<Sum>,
    /// Fences and rails keep some extra contrast when their strokes get thin.
    thin: bool,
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
        Texture { w, h, down, thin: false }
    }

    pub fn thin(self) -> Texture {
        Texture { thin: true, ..self }
    }

    pub fn draw(&self, pb: &mut PixelBuffer, left: f64, top: f64, cell: (f64, f64), haze: f64, opacity: f64) {
        if left >= pb.w as f64 || left + self.w as f64 * cell.0 <= 0.0 || top >= pb.clip_bottom as f64 || top + self.h as f64 * cell.1 <= 0.0 {
            return;
        }
        // Every column in a tree uses the same vertical projection.
        let mut rows = Vec::with_capacity(self.h * 2 + 1);
        rows.extend(spans(top, cell.1, self.h, pb.clip_bottom));
        let mut scratch = Vec::new();
        for span in spans(left, cell.0, self.w, pb.w) {
            let strip = self.gather(span.from, span.to, span.weight, &mut scratch);
            self.paint(pb, span.pixels, strip, rows.iter().cloned(), haze, opacity as f32);
        }
    }

    /// Draw the part of a repeating wall visible through one screen column.
    #[allow(clippy::too_many_arguments)]
    pub fn draw_column(&self, pb: &mut PixelBuffer, x: i64, u0: f64, u1: f64, top: f64, bottom: f64, haze: f64, scratch: &mut Vec<Sum>) {
        let top = top.min(bottom - 1.0);
        let cell = (bottom - top) / self.h as f64;
        let from = u0.min(u1).rem_euclid(self.w as f64);
        let across = (u1 - u0).abs().clamp(0.01, self.w as f64);
        let strip = self.gather(from, from + across, across.recip() as f32, scratch);
        let rows = spans(top, cell, self.h, pb.clip_bottom);
        self.paint(pb, x..x + 1, strip, rows, haze, 1.0);
    }

    /// Combine columns in proportion to their projected widths, before filtering vertically.
    fn gather<'a>(&'a self, from: f64, to: f64, weight: f32, scratch: &'a mut Vec<Sum>) -> &'a [Sum] {
        let column = |i: usize| {
            let start = (i % self.w) * (self.h + 1);
            &self.down[start..start + self.h + 1]
        };
        let first = from as usize;
        if to <= (first + 1) as f64 && (to - from) as f32 * weight >= 0.99999 {
            return column(first);
        }
        scratch.clear();
        scratch.resize(self.h + 1, [0.0; 4]);
        for i in first..to.ceil() as usize {
            let cover = (to.min((i + 1) as f64) - from.max(i as f64)) as f32 * weight;
            for (sum, value) in scratch.iter_mut().zip(column(i)) {
                *sum = each(|k| sum[k] + cover * value[k]);
            }
        }
        scratch
    }

    fn paint(&self, pb: &mut PixelBuffer, xs: std::ops::Range<i64>, strip: &[Sum], rows: impl Iterator<Item = Span>, haze: f64, opacity: f32) {
        let fade = (haze.clamp(0.0, 8.0) * 0.056) as f32;
        for span in rows {
            let a = integral(strip, span.from);
            let b = integral(strip, span.to);
            let cover = (b[3] - a[3]) * span.weight;
            if cover <= 0.0001 {
                continue;
            }
            // The integral already contains colour times coverage. Composite it directly
            // so a feathered edge needs neither division nor a second rounding pass.
            let strength = if self.thin { opacity * (2.0 - cover) } else { opacity };
            let alpha = strength * cover;
            let scale = (1.0 - fade) * span.weight * strength;
            let channel = |k: usize, air: u8| (b[k] - a[k]) * scale + air as f32 * (fade * alpha) + 0.5;
            let (r, g, b) = (channel(0, HAZE.0), channel(1, HAZE.1), channel(2, HAZE.2));
            if alpha >= 0.99999 {
                let color = Rgb(r as u8, g as u8, b as u8);
                for y in span.pixels {
                    if xs.end == xs.start + 1 {
                        pb.put(xs.start, y, color);
                    } else {
                        pb.fill_row(y, xs.start, xs.end, color);
                    }
                }
            } else {
                let back = 1.0 - alpha;
                for y in span.pixels {
                    let first = pb.idx(xs.start, y);
                    for px in &mut pb.px[first..first + (xs.end - xs.start) as usize] {
                        *px = Rgb((r + back * px.0 as f32) as u8, (g + back * px.1 as f32) as u8, (b + back * px.2 as f32) as u8);
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn moving_edges_share_pixels_at_every_scale() {
        let tex = Texture::new(&[vec![Some(Rgb(200, 0, 0))]]);
        for size in [0.5, 1.0, 3.0] {
            for step in 0..=4 {
                let mut frame = PixelBuffer::new(5, 3);
                frame.px.fill(Rgb(0, 0, 200));
                let shift = 0.25 * step as f64;
                tex.draw(&mut frame, shift, shift, (size, size), 0.0, 1.0);
                let area = size.min(1.0 - shift).powi(2);
                let pixel = frame.get(0, 0);
                assert!((pixel.0 as f64 - 200.0 * area).abs() <= 1.0);
                assert!((pixel.2 as f64 - 200.0 * (1.0 - area)).abs() <= 1.0);
            }
        }
    }

    #[test]
    fn moving_across_a_wall_seam_blends_both_sides() {
        let tex = Texture::new(&[vec![Some(Rgb(0, 0, 0))], vec![Some(Rgb(200, 0, 0))]]);
        for step in 0..=4 {
            let mut frame = PixelBuffer::new(1, 1);
            let from = -0.5 + 0.125 * step as f64;
            tex.draw_column(&mut frame, 0, from, from + 0.5, 0.0, 1.0, 0.0, &mut Vec::new());
            assert_eq!(frame.get(0, 0).0, 200 - step * 50);
        }
    }

    #[test]
    fn distant_pixels_take_only_their_share_of_a_picture() {
        let colors = [Rgb(12, 86, 34), Rgb(172, 132, 16), Rgb(6, 82, 40)];
        let cells: Vec<_> = colors.iter().flat_map(|&c| vec![vec![Some(c); 3]; 3]).collect();
        let mut frame = PixelBuffer::new(3, 1);
        Texture::new(&cells).draw(&mut frame, 0.0, 0.0, (1.0 / 3.0, 1.0 / 3.0), 0.0, 1.0);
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
