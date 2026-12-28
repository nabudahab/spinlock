//! The half-block pixel buffer and the character canvas (`screen.PixelBuffer`, `screen.Canvas`).

use crate::color::{mix, Rgb};
use crate::pymath::{round_i, trunc_i};

pub const SKY_MID: Rgb = Rgb(52, 122, 204);

/// 2x-vertical square-pixel RGB framebuffer rendered to half-block ('▀') terminal cells.
#[derive(Clone)]
pub struct PixelBuffer {
    pub w: i64,
    pub rows: i64,
    pub h: i64,
    pub clip_bottom: i64,
    pub px: Vec<Rgb>,
}

impl PixelBuffer {
    pub fn new(width: i64, rows: i64) -> Self {
        let h = rows * 2;
        PixelBuffer { w: width, rows, h, clip_bottom: h, px: vec![SKY_MID; (width.max(0) * h.max(0)) as usize] }
    }

    #[inline]
    pub fn idx(&self, x: i64, y: i64) -> usize {
        (y * self.w + x) as usize
    }

    #[inline]
    pub fn get(&self, x: i64, y: i64) -> Rgb {
        self.px[self.idx(x, y)]
    }

    /// Direct write, as Python's `pb.px[y][x] = rgb` (callers keep x and y in range).
    #[inline]
    pub fn put(&mut self, x: i64, y: i64, v: Rgb) {
        let i = self.idx(x, y);
        self.px[i] = v;
    }

    /// `row[a:b] = [v] * (b - a)` with a and b already clamped to the row.
    #[inline]
    pub fn fill_row(&mut self, y: i64, a: i64, b: i64, v: Rgb) {
        if b > a {
            let start = self.idx(a, y);
            let end = self.idx(b, y);
            self.px[start..end].fill(v);
        }
    }

    #[inline]
    pub fn set_px(&mut self, x: i64, y: i64, v: Rgb) {
        if 0 <= x && x < self.w && 0 <= y && y < self.clip_bottom {
            let i = self.idx(x, y);
            self.px[i] = v;
        }
    }

    #[inline]
    pub fn blend_px(&mut self, x: i64, y: i64, v: Rgb, alpha: f64) {
        if 0 <= x && x < self.w && 0 <= y && y < self.clip_bottom {
            let i = self.idx(x, y);
            self.px[i] = mix(self.px[i], v, alpha);
        }
    }

    /// Paint a horizontal interval, including the fraction of each edge pixel it covers.
    pub fn stroke(&mut self, y: i64, left: f64, right: f64, color: Rgb, alpha: f64) {
        let left = left.max(0.0);
        let right = right.min(self.w as f64);
        if right <= left || alpha <= 0.0 {
            return;
        }
        let first = left.ceil() as i64;
        let end = right.floor() as i64;
        if left < first as f64 {
            self.blend_px(first - 1, y, color, alpha * (right.min(first as f64) - left));
        }
        if alpha >= 1.0 {
            self.fill_row(y, first, end, color);
        } else {
            for x in first..end {
                self.blend_px(x, y, color, alpha);
            }
        }
        if end >= first && right > end as f64 {
            self.blend_px(end, y, color, alpha * (right - end as f64));
        }
    }

    pub fn fill_ellipse(&mut self, cx: f64, cy: f64, rx: f64, ry: f64, v: Rgb, alpha: f64) {
        if rx <= 0.0 || ry <= 0.0 {
            return;
        }
        let x0 = trunc_i(cx - rx).max(0);
        let x1 = (self.w - 1).min(trunc_i(cx + rx + 1.0));
        let y0 = trunc_i(cy - ry).max(0);
        let y1 = (self.clip_bottom - 1).min(trunc_i(cy + ry + 1.0));
        let inv_rx = 1.0 / rx;
        let inv_ry = 1.0 / ry;
        for y in y0..=y1 {
            let dy = (y as f64 - cy) * inv_ry;
            let dy2 = dy * dy;
            if dy2 > 1.0 {
                continue;
            }
            for x in x0..=x1 {
                let dx = (x as f64 - cx) * inv_rx;
                let d2 = dx * dx + dy2;
                if d2 <= 1.0 {
                    let i = self.idx(x, y);
                    if alpha >= 0.99 {
                        self.px[i] = v;
                    } else {
                        let edge = (1.0f64).min((1.0 - d2) * 2.5);
                        self.px[i] = mix(self.px[i], v, alpha * edge);
                    }
                }
            }
        }
    }

    pub fn blit(&self, canvas: &mut Canvas, top_row: i64) {
        for r in 0..self.rows {
            let cy = top_row + r;
            if cy >= canvas.h {
                break;
            }
            for x in 0..self.w.min(canvas.w) {
                let tcol = self.get(x, r * 2);
                let bcol = self.get(x, r * 2 + 1);
                let i = canvas.idx(x, cy);
                if tcol == bcol {
                    canvas.ch[i] = ' ';
                    canvas.fg[i] = None;
                    canvas.bg[i] = Some(bcol);
                } else {
                    canvas.ch[i] = '▀';
                    canvas.fg[i] = Some(tcol);
                    canvas.bg[i] = Some(bcol);
                }
            }
        }
    }
}

/// How `Canvas.text` encodes colour: plain text, xterm-256 or 24-bit.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ColorMode {
    Plain,
    Ansi256,
    TrueColor,
}

/// Character cells with optional 24-bit RGB foreground and background.
pub struct Canvas {
    pub w: i64,
    pub h: i64,
    pub ch: Vec<char>,
    pub fg: Vec<Option<Rgb>>,
    pub bg: Vec<Option<Rgb>>,
}

impl Canvas {
    pub fn new(width: i64, height: i64) -> Self {
        let n = (width.max(0) * height.max(0)) as usize;
        Canvas { w: width, h: height, ch: vec![' '; n], fg: vec![None; n], bg: vec![None; n] }
    }

    #[inline]
    pub fn idx(&self, x: i64, y: i64) -> usize {
        (y * self.w + x) as usize
    }

    #[inline]
    pub fn set(&mut self, x: i64, y: i64, ch: Option<char>, fg: Option<Rgb>, bg: Option<Rgb>) {
        if 0 <= x && x < self.w && 0 <= y && y < self.h {
            let i = self.idx(x, y);
            if let Some(c) = ch {
                self.ch[i] = c;
                self.fg[i] = fg;
            }
            if bg.is_some() {
                self.bg[i] = bg;
            }
        }
    }

    #[inline]
    pub fn get_bg(&self, x: i64, y: i64) -> Option<Rgb> {
        if 0 <= x && x < self.w && 0 <= y && y < self.h {
            self.bg[self.idx(x, y)]
        } else {
            None
        }
    }

    pub fn put(&mut self, x: i64, y: i64, text: &str, fg: Option<Rgb>, bg: Option<Rgb>, solid: bool) {
        for (i, c) in text.chars().enumerate() {
            if solid || c != ' ' {
                self.set(x + i as i64, y, Some(c), fg, bg);
            }
        }
    }

    /// A rounded Unicode card with translucent glass fill and a drop shadow over the pixel buffer.
    #[allow(clippy::too_many_arguments)]
    pub fn glass_box(
        &mut self,
        x: i64,
        y: i64,
        w: i64,
        h: i64,
        mut pb: Option<&mut PixelBuffer>,
        top_row: i64,
        fill: Rgb,
        border: Rgb,
        accent: Option<Rgb>,
        alpha: f64,
    ) {
        if w < 2 || h < 2 {
            return;
        }
        if let Some(pb) = pb.as_deref_mut() {
            for row in 1..=h {
                for col in 1..=w {
                    if row < h && col < w {
                        continue;
                    }
                    let (sx, sy) = (x + col, y + row - top_row);
                    if 0 <= sx && sx < pb.w && 0 <= sy * 2 + 1 && sy * 2 + 1 < pb.h {
                        pb.blend_px(sx, sy * 2, Rgb(4, 6, 12), 0.45);
                        pb.blend_px(sx, sy * 2 + 1, Rgb(4, 6, 12), 0.45);
                    }
                }
            }
        }
        for row in 0..h {
            let yy = y + row;
            for col in 0..w {
                let xx = x + col;
                let mut bg = fill;
                if let Some(pb) = pb.as_deref() {
                    if 0 <= xx && xx < pb.w && 0 <= (yy - top_row) * 2 + 1 && (yy - top_row) * 2 + 1 < pb.h {
                        let py = (yy - top_row) * 2;
                        let under = mix(pb.get(xx, py), pb.get(xx, py + 1), 0.5);
                        bg = mix(under, fill, alpha);
                    }
                }
                let (ch, fg);
                if row == 0 {
                    ch = if col == 0 { '╭' } else if col == w - 1 { '╮' } else { '─' };
                    fg = if accent.is_some() && col == 0 { accent } else { Some(border) };
                } else if row == h - 1 {
                    ch = if col == 0 { '╰' } else if col == w - 1 { '╯' } else { '─' };
                    fg = if accent.is_some() && col == 0 { accent } else { Some(border) };
                } else if col == 0 {
                    ch = if accent.is_some() { '┃' } else { '│' };
                    fg = accent.or(Some(border));
                } else if col == w - 1 {
                    ch = '│';
                    fg = Some(border);
                } else {
                    ch = ' ';
                    fg = None;
                }
                self.set(xx, yy, Some(ch), fg, Some(bg));
            }
        }
    }

    /// `Canvas.text`: the frame as lines of text with SGR colour codes.
    pub fn text(&self, color: ColorMode) -> String {
        /// Decimal digits without the formatting machinery (this runs for every colour change).
        fn num(out: &mut String, n: u32) {
            if n >= 100 {
                out.push((b'0' + (n / 100) as u8) as char);
            }
            if n >= 10 {
                out.push((b'0' + (n / 10 % 10) as u8) as char);
            }
            out.push((b'0' + (n % 10) as u8) as char);
        }
        fn code(out: &mut String, v: Option<Rgb>, base: u32, color: ColorMode) {
            match v {
                None => num(out, base + 9),
                Some(v) => {
                    num(out, base + 8);
                    if color == ColorMode::Ansi256 {
                        let q = |c: u8| round_i(c as f64 / 51.0) as u32;
                        out.push_str(";5;");
                        num(out, 16 + 36 * q(v.0) + 6 * q(v.1) + q(v.2));
                    } else {
                        out.push_str(";2;");
                        num(out, v.0 as u32);
                        out.push(';');
                        num(out, v.1 as u32);
                        out.push(';');
                        num(out, v.2 as u32);
                    }
                }
            }
        }
        let mut out = String::with_capacity((self.w * self.h * if color == ColorMode::Plain { 1 } else { 12 }) as usize);
        for y in 0..self.h {
            if y > 0 {
                out.push('\n');
            }
            let row = (y * self.w) as usize..((y + 1) * self.w) as usize;
            if color == ColorMode::Plain {
                let line: String = self.ch[row].iter().collect();
                out.push_str(line.trim_end_matches(|c: char| c.is_whitespace()));
                continue;
            }
            // Foreground and background are tracked apart and only the one that changed is
            // re-sent. A space keeps the foreground in force, since it shows none.
            let (mut last_fg, mut last_bg): (Option<Option<Rgb>>, Option<Option<Rgb>>) = (None, None);
            for i in row {
                let (ch, fg, bg) = (self.ch[i], self.fg[i], self.bg[i]);
                let eff_fg = match (ch == ' ', last_fg) {
                    (true, Some(prev)) => prev,
                    (true, None) => None,
                    (false, _) => fg,
                };
                let (fg_changed, bg_changed) = (Some(eff_fg) != last_fg, Some(bg) != last_bg);
                if fg_changed || bg_changed {
                    out.push_str("\x1b[");
                    if fg_changed {
                        code(&mut out, eff_fg, 30, color);
                        last_fg = Some(eff_fg);
                    }
                    if fg_changed && bg_changed {
                        out.push(';');
                    }
                    if bg_changed {
                        code(&mut out, bg, 40, color);
                        last_bg = Some(bg);
                    }
                    out.push('m');
                }
                out.push(ch);
            }
            out.push_str("\x1b[0m");
        }
        out
    }
}
