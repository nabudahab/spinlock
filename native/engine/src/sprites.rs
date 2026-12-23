//! Pixel-art buildings, trees and roadside furniture, drawn in metres (`sprites.py`).
//!
//! A painter receives a Brush already placed and scaled for one spot beside the road, so every
//! sprite is described once in real dimensions and shrinks correctly with distance.

use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::f64::consts::TAU;
use std::rc::Rc;

use crate::color::{lighten, p, rgb, shade, shade_to, tint, Rgb};
use crate::pixels::PixelBuffer;
use crate::pymath::{fmax, fmin, fmod_py, hash2, imod, idiv, round_i, trunc_i};

pub const CAR_TONES: [Rgb; 4] = [rgb(176, 44, 44), rgb(220, 222, 226), rgb(52, 76, 128), rgb(40, 42, 48)];
pub const GLASS: Rgb = rgb(62, 84, 104);
pub const DARK: Rgb = rgb(56, 50, 48);
pub const CAR_PAINT: [Rgb; 8] = [
    rgb(176, 36, 40),
    rgb(232, 232, 228),
    rgb(38, 44, 58),
    rgb(64, 104, 164),
    rgb(150, 154, 160),
    rgb(30, 30, 34),
    rgb(196, 168, 92),
    rgb(58, 110, 74),
];

/// Draws in metres around a ground point; x grows to the right and y upwards.
pub struct Brush<'a> {
    pub pb: &'a mut PixelBuffer,
    pub x: f64,
    pub base: f64,
    pub m: f64,
    pub level: i64,
    pub walls: Option<Rgb>,
    pub roof: Option<Rgb>,
    pub size: &'a str,
    pub floors: i64,
    pub spin: f64,
    pub sun_left: bool,
}

impl<'a> Brush<'a> {
    pub fn new(pb: &'a mut PixelBuffer, x: f64, base: f64, m: f64, level: i64) -> Self {
        Brush { pb, x, base, m, level, walls: None, roof: None, size: "", floors: 0, spin: 0.0, sun_left: true }
    }

    /// Set which side the sun lights (`Brush(..., sun_left)` in Python).
    pub fn sun(mut self, sun_left: bool) -> Self {
        self.sun_left = sun_left;
        self
    }

    pub fn r#box(&mut self, x0: f64, y0: f64, x1: f64, y1: f64, v: Rgb) {
        let pb = &mut *self.pb;
        let mut left = round_i(self.x + x0 * self.m);
        let mut right = round_i(self.x + x1 * self.m);
        if right <= left {
            right = left + 1;
        }
        let bottom = round_i(self.base - y0 * self.m);
        let top = bottom.min(round_i(self.base - y1 * self.m) + 1);
        left = left.max(0);
        right = right.min(pb.w);
        if right <= left {
            return;
        }
        let fill = tint(v, self.level);
        for y in top.max(0)..pb.clip_bottom.min(bottom + 1) {
            pb.fill_row(y, left, right, fill);
        }
    }

    /// A roof between the eaves at y0 and the ridge at y1; a gable unless *inset* is given.
    pub fn roof_shape(&mut self, x0: f64, x1: f64, y0: f64, y1: f64, v: Rgb, inset: Option<f64>) {
        self.roof_taper(x0, x1, y0, y1, v, inset, None)
    }

    /// `roof_shape` with its own inset on the right (`inset_r`), as in Python's keyword argument.
    #[allow(clippy::too_many_arguments)]
    pub fn roof_taper(&mut self, x0: f64, x1: f64, y0: f64, y1: f64, v: Rgb, inset: Option<f64>, inset_r: Option<f64>) {
        let pb = &mut *self.pb;
        let (left, right) = (self.x + x0 * self.m, self.x + x1 * self.m);
        let bottom = round_i(self.base - y0 * self.m);
        let top = bottom.min(round_i(self.base - y1 * self.m) + 1);
        let shrink_l = match inset {
            None => (right - left) / 2.0,
            Some(i) => i * self.m,
        };
        let shrink_r = match inset_r {
            None => shrink_l,
            Some(i) => i * self.m,
        };
        let rows = (bottom - top).max(1);
        let tone = tint(v, self.level);
        for y in top.max(0)..pb.clip_bottom.min(bottom + 1) {
            let f = (bottom - y) as f64 / rows as f64;
            let a = round_i(left + shrink_l * f).max(0);
            let b = pb.w.min(round_i(right - shrink_r * f).max(a + 1));
            if b > a {
                pb.fill_row(y, a, b, tone);
            }
        }
    }

    pub fn disc(&mut self, cx: f64, cy: f64, rx: f64, ry: f64, v: Rgb) {
        self.disc_a(cx, cy, rx, ry, v, 1.0)
    }

    pub fn disc_a(&mut self, cx: f64, cy: f64, rx: f64, ry: f64, v: Rgb, alpha: f64) {
        let (px, py) = (self.x + cx * self.m, self.base - cy * self.m);
        if rx * self.m < 0.7 && ry * self.m < 0.7 {
            self.pb.set_px(round_i(px), round_i(py), tint(v, self.level));
        } else {
            self.pb.fill_ellipse(px, py, fmax(0.6, rx * self.m), fmax(0.6, ry * self.m), tint(v, self.level), alpha);
        }
    }

    pub fn line(&mut self, x0: f64, y0: f64, x1: f64, y1: f64, v: Rgb) {
        let (ax, ay) = (self.x + x0 * self.m, self.base - y0 * self.m);
        let (bx, by) = (self.x + x1 * self.m, self.base - y1 * self.m);
        let steps = trunc_i(fmax(fmax((bx - ax).abs(), (by - ay).abs()), 1.0));
        let tone = tint(v, self.level);
        for n in 0..=steps {
            let f = n as f64 / steps as f64;
            self.pb.set_px(round_i(ax + (bx - ax) * f), round_i(ay + (by - ay) * f), tone);
        }
    }

    /// A row of windows between x0 and x1, one every *pitch* metres.
    pub fn windows(&mut self, x0: f64, x1: f64, y0: f64, y1: f64, pitch: f64) {
        self.windows_c(x0, x1, y0, y1, pitch, GLASS)
    }

    pub fn windows_c(&mut self, x0: f64, x1: f64, y0: f64, y1: f64, pitch: f64, v: Rgb) {
        let count = trunc_i((x1 - x0) / pitch).max(1);
        let gap = (x1 - x0) / count as f64;
        for n in 0..count {
            self.r#box(x0 + gap * (n as f64 + 0.25), y0, x0 + gap * (n as f64 + 0.75), y1, v);
        }
    }
}

// --- trees ----------------------------------------------------------------------------------

const LEAVES: [[Rgb; 3]; 3] = [
    [rgb(28, 84, 44), rgb(48, 122, 54), rgb(104, 172, 76)],
    [rgb(34, 90, 40), rgb(62, 132, 50), rgb(128, 184, 74)],
    [rgb(24, 78, 52), rgb(42, 112, 66), rgb(90, 160, 94)],
];
const NEEDLES: [Rgb; 3] = [rgb(18, 62, 44), rgb(32, 96, 58), rgb(66, 140, 80)];
const BARK: Rgb = rgb(104, 78, 54);
const BARK_SHADE: Rgb = rgb(66, 48, 36);
/// A crown is a cluster of rounded lobes: x, y and radius in crown half-sizes, then the base tone.
const BLOBS: [(f64, f64, f64, u8); 15] = [
    (0.0, 0.36, 0.56, DEEP_T),
    (-0.46, 0.24, 0.44, DEEP_T),
    (0.46, 0.22, 0.46, DEEP_T),
    (0.0, 0.04, 0.76, DARK_T),
    (-0.54, 0.16, 0.48, DARK_T),
    (0.54, 0.14, 0.48, DARK_T),
    (-0.28, -0.46, 0.48, DARK_T),
    (0.28, -0.48, 0.46, DARK_T),
    (0.12, -0.10, 0.58, MID_T),
    (0.48, 0.06, 0.36, MID_T),
    (0.24, -0.50, 0.38, MID_T),
    (-0.36, -0.28, 0.30, MID_T),
    (0.30, -0.38, 0.28, LIT_T),
    (0.56, -0.06, 0.18, LIT_T),
    (-0.10, -0.62, 0.20, LIT_T),
];

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum TreeKind {
    Oak,
    Maple,
    Pine,
    Bush,
    Street,
}

impl TreeKind {
    fn shape(self) -> (f64, f64) {
        match self {
            TreeKind::Maple => (0.80, 0.30),
            TreeKind::Street => (0.74, 0.42),
            TreeKind::Bush => (1.35, 0.0),
            _ => (1.02, 0.30),
        }
    }

    /// Number of ~0.40 m leaf cells across the tree's height.
    fn cells_high(self) -> f64 {
        match self {
            TreeKind::Oak => 28.5,
            TreeKind::Maple => 21.0,
            TreeKind::Pine => 26.0,
            TreeKind::Street => 15.0,
            TreeKind::Bush => 5.8,
        }
    }
}

/// A small transparent bitmap that is drawn once and pasted many times. It is stored flat (three
/// allocations however tall the tree), so building, pasting and dropping a cache of them stays cheap.
pub struct Stamp {
    h: i64,
    /// For each row, the range of its runs in `runs`.
    rows: Vec<(u32, u32)>,
    /// Painted runs: (start relative to the centre column, offset into `colours`, length).
    runs: Vec<(i64, u32, u32)>,
    colours: Vec<Rgb>,
}

/// Cells hold an index into the stamp's palette, so `tone is mid` tests compare like Python's identity.
struct Sketch {
    w: i64,
    h: i64,
    cx: i64,
    px: Vec<Option<u8>>,
}

impl Sketch {
    fn new(w: i64, h: i64) -> Self {
        Sketch { w, h, cx: idiv(w, 2), px: vec![None; (w * h) as usize] }
    }

    fn dot(&mut self, x: i64, y: i64, tone: u8) {
        if 0 <= x && x < self.w && 0 <= y && y < self.h {
            self.px[(y * self.w + x) as usize] = Some(tone);
        }
    }

    fn disc(&mut self, cx: f64, cy: f64, rx: f64, ry: f64, tone: u8) {
        let (rx, ry) = (fmax(0.6, rx), fmax(0.6, ry));
        for y in trunc_i(cy - ry).max(0)..self.h.min(trunc_i(cy + ry) + 2) {
            let dy = (y as f64 - cy) / ry;
            if dy * dy <= 1.0 {
                let reach = rx * (1.0 - dy * dy).sqrt();
                let a = round_i(cx - reach).max(0);
                let b = self.w.min(round_i(cx + reach) + 1);
                for x in a..b {
                    self.px[(y * self.w + x) as usize] = Some(tone);
                }
            }
        }
    }

    fn rect(&mut self, x0: i64, y0: i64, x1: i64, y1: i64, tone: u8) {
        let (a, b) = (x0.max(0), self.w.min(x1));
        for y in y0.max(0)..self.h.min(y1) {
            for x in a..b {
                self.px[(y * self.w + x) as usize] = Some(tone);
            }
        }
    }

    fn seal(self, palette: &[Rgb]) -> Stamp {
        let mut stamp = Stamp { h: self.h, rows: Vec::with_capacity(self.h as usize), runs: Vec::new(), colours: Vec::new() };
        for y in 0..self.h {
            let row = &self.px[(y * self.w) as usize..((y + 1) * self.w) as usize];
            let first = stamp.runs.len() as u32;
            let mut x = 0usize;
            while x < row.len() {
                if row[x].is_none() {
                    x += 1;
                    continue;
                }
                let (start, offset) = (x, stamp.colours.len() as u32);
                while x < row.len() {
                    match row[x] {
                        Some(t) => stamp.colours.push(palette[t as usize]),
                        None => break,
                    }
                    x += 1;
                }
                stamp.runs.push((start as i64 - self.cx, offset, (x - start) as u32));
            }
            stamp.rows.push((first, stamp.runs.len() as u32));
        }
        stamp
    }
}

impl Stamp {
    /// Paste with the bottom row on *base* and the centre column on *x*.
    pub fn paste(&self, pb: &mut PixelBuffer, x: i64, base: i64) {
        let top = base - self.h + 1;
        let width = pb.w;
        for i in (-top).max(0)..self.h.min(pb.clip_bottom - top) {
            let y = top + i;
            let (r0, r1) = self.rows[i as usize];
            for &(start, offset, len) in &self.runs[r0 as usize..r1 as usize] {
                let a = x + start;
                let b = a + len as i64;
                if b > 0 && a < width {
                    let (lo, hi) = (a.max(0), width.min(b));
                    let row = pb.idx(0, y);
                    let from = offset as usize + (lo - a) as usize;
                    pb.px[row + lo as usize..row + hi as usize].copy_from_slice(&self.colours[from..from + (hi - lo) as usize]);
                }
            }
        }
    }
}

const DEEP_T: u8 = 0;
const DARK_T: u8 = 1;
const MID_DARK_T: u8 = 2;
const MID_T: u8 = 3;
const LIT_T: u8 = 4;
const BARK_T: u8 = 5;
const BARK_SHADE_T: u8 = 6;
const BARK_DEEP_T: u8 = 7;

/// Pick one of the 5 neighbouring leaf tones around `base` (0..=4) for a fixed tree-space cell.
fn leaf_cell_tone(base: u8, gx: i64, gy: i64, variant: i64) -> u8 {
    let k = imod(hash2(gx * 7 + variant * 19, gy * 11 + variant * 5), 16);
    if k < 4 {
        base.saturating_sub(1)
    } else if k >= 12 {
        (base + 1).min(LIT_T)
    } else if (base == MID_T && k < 6) || (base == LIT_T && k < 5) {
        base - 1
    } else if base == DARK_T && k >= 10 {
        MID_DARK_T
    } else {
        base
    }
}

fn tree_stamp(kind: TreeKind, variant: i64, h: i64, level: i64, sun_left: bool) -> Stamp {
    let lit_side: i64 = if sun_left { -1 } else { 1 };
    let leaves = if kind == TreeKind::Pine { NEEDLES } else { LEAVES[imod(variant, 3) as usize] };
    let (mut deep, mut dark, mut mid_dark, mut mid, lit) = (
        tint(shade(leaves[0], 0.30), level),
        tint(leaves[0], level),
        tint(shade_to(leaves[0], 0.5, leaves[1]), level),
        tint(leaves[1], level),
        tint(leaves[2], level),
    );
    if kind == TreeKind::Bush {
        deep = dark;
        dark = mid_dark;
        mid_dark = mid;
        mid = tint(shade_to(leaves[1], 0.5, leaves[2]), level);
    }
    let palette = [
        deep,
        dark,
        mid_dark,
        mid,
        lit,
        tint(BARK, level),
        tint(BARK_SHADE, level),
        tint(shade(BARK_SHADE, 0.25), level),
    ];
    // Far off, a crown keeps its blocky outline in larger, plain cells; its leaves show once a cell is two pixels.
    let leafy = h as f64 / kind.cells_high() >= 2.0;
    let cell_px = fmax(2.0, h as f64 / kind.cells_high());
    if kind == TreeKind::Pine {
        let half = fmax(1.0, h as f64 * 0.21);
        let mut s = Sketch::new(trunc_i(half * 2.0) + 5, h);
        let trunk = trunc_i(h as f64 * 0.10).max(1);
        let thick = trunc_i(h as f64 * 0.04).max(1);
        for y in h - trunk..h {
            for dx in 0..thick {
                let tone = if thick > 1 && (dx == 0) == sun_left { BARK_T } else { BARK_SHADE_T };
                s.dot(s.cx - idiv(thick, 2) + dx, y, tone);
            }
        }
        let crown = h - trunk;
        let tiers: f64 = if h < 10 { 3.0 } else { 4.0 };
        if h >= LEAFY {
            let max_gy = ((crown as f64) / cell_px).ceil() as i64;
            let max_gx = ((half + cell_px) / cell_px).ceil() as i64;
            for gy in 0..max_gy {
                let y0 = round_i(gy as f64 * cell_px);
                let y1 = round_i((gy + 1) as f64 * cell_px).min(crown);
                if y1 <= y0 {
                    continue;
                }
                let dy = (gy as f64 + 0.5) * cell_px;
                let f = (dy / crown as f64).clamp(0.0, 1.0);
                let saw = fmod_py(f * tiers, 1.0);
                let step = (saw * 3.0).floor() / 2.0;
                let reach = half * (0.24 + 0.76 * f) * (0.52 + 0.48 * step);
                for gx in -max_gx..max_gx {
                    let dx_f = (gx as f64 + 0.5) * cell_px;
                    if dx_f.abs() > reach + 0.2 * cell_px {
                        continue;
                    }
                    let sunny = dx_f * lit_side as f64 > 0.0;
                    let base = if saw < 0.20 && dy > cell_px {
                        if !sunny { DEEP_T } else { DARK_T }
                    } else if sunny && dx_f.abs() >= reach * 0.52 {
                        LIT_T
                    } else if sunny || dx_f.abs() < cell_px * 0.6 {
                        MID_T
                    } else {
                        DARK_T
                    };
                    let x0 = s.cx + round_i(gx as f64 * cell_px);
                    let x1 = s.cx + round_i((gx + 1) as f64 * cell_px);
                    s.rect(x0, y0, x1, y1, if leafy { leaf_cell_tone(base, gx, gy, variant) } else { base });
                }
            }
            return s.seal(&palette);
        }
        for dy in 0..crown {
            let f = (dy + 1) as f64 / crown as f64;
            let saw = fmod_py(f * tiers, 1.0);
            let step = (saw * 3.0).floor() / 2.0;
            let reach = trunc_i(half * (0.24 + 0.76 * f) * (0.52 + 0.48 * step) + 0.5);
            for dx in -reach..=reach {
                let sunny = dx * lit_side > 0;
                let tone = if saw < 0.18 && reach > 1 && dy > 2 {
                    if !sunny { DEEP_T } else { DARK_T }
                } else if sunny && dx.abs() as f64 >= reach as f64 * 0.55 {
                    LIT_T
                } else if sunny || dx == 0 {
                    MID_T
                } else {
                    DARK_T
                };
                s.dot(s.cx + dx, dy, tone);
            }
        }
        return s.seal(&palette);
    }
    let (aspect, stem) = kind.shape();
    let trunk = if stem != 0.0 { trunc_i(h as f64 * stem + 0.5) } else { 0 };
    let crown = h as f64 - trunk as f64 * 0.72;
    let ry = crown / 2.0;
    let rx = ry * aspect;
    let mut s = Sketch::new(trunc_i(rx * 2.2) + 6, h);
    let (cx, cy) = (s.cx, ry - 0.5);
    let thick = trunc_i(h as f64 * 0.06).max(1);
    for y in h - trunk..h {
        for dx in 0..thick {
            let tone = if thick <= 2 {
                if thick > 1 && (dx == 0) == sun_left { BARK_T } else { BARK_SHADE_T }
            } else {
                let band = idiv(thick, 3).max(1);
                let lit_edge = if sun_left { dx < band } else { dx >= thick - band };
                let far_edge = if sun_left { dx == thick - 1 } else { dx == 0 };
                if lit_edge {
                    BARK_T
                } else if far_edge {
                    BARK_DEEP_T
                } else {
                    BARK_SHADE_T
                }
            };
            s.dot(cx - idiv(thick, 2) + dx, y, tone);
        }
    }
    let cxf = cx as f64;
    let lsf = lit_side as f64;
    if h < 7 {
        s.disc(cxf, cy, rx, ry, DARK_T);
        s.disc(cxf + lsf * rx * 0.2, cy - ry * 0.2, rx * 0.62, ry * 0.6, MID_T);
        if h >= 4 {
            s.dot(trunc_i(cxf + lsf * rx * 0.4), trunc_i(cy - ry * 0.5), LIT_T);
        }
        return s.seal(&palette);
    }
    let mut blobs = [(0.0f64, 0.0f64, 0.0f64, 0u8); 15];
    for (n, &(dx0, dy0, r0, tone)) in BLOBS.iter().enumerate() {
        let jitter = hash2(variant * 31 + n as i64, 5);
        let mut dx = dx0 + (imod(jitter, 7) - 3) as f64 * 0.03;
        let dy = dy0 + (imod(jitter >> 3, 7) - 3) as f64 * 0.03;
        let r = r0 * (0.92 + imod(jitter >> 6, 5) as f64 * 0.04);
        if tone == MID_T || tone == LIT_T {
            dx *= lsf;
        }
        blobs[n] = (dx, dy, r, tone);
    }
    if h >= LEAFY {
        let max_gy = ((crown + cell_px) / cell_px).ceil() as i64;
        let max_gx = ((rx * 1.15 + cell_px) / cell_px).ceil() as i64;
        for gy in 0..max_gy {
            let y0 = round_i(gy as f64 * cell_px);
            let y1 = round_i((gy + 1) as f64 * cell_px).min(h);
            if y1 <= y0 {
                continue;
            }
            let ny = ((gy as f64 + 0.5) * cell_px - cy) / ry;
            for gx in -max_gx..max_gx {
                let nx = ((gx as f64 + 0.5) * cell_px) / rx;
                let mut hit: Option<u8> = None;
                let mut best_d2 = f64::INFINITY;
                for &(bx, by, br, tone) in &blobs {
                    let (ddx, ddy) = ((nx - bx) / br, (ny - by) / br);
                    let d2 = ddx * ddx + ddy * ddy;
                    if d2 <= 1.0 {
                        hit = Some(tone);
                        if d2 < best_d2 {
                            best_d2 = d2;
                        }
                    }
                }
                let Some(base) = hit else { continue };
                if best_d2 > 0.86 && imod(hash2(gx * 13 + variant * 7, gy * 17 + variant), 4) == 0 {
                    continue;
                }
                let x0 = cx + round_i(gx as f64 * cell_px);
                let x1 = cx + round_i((gx + 1) as f64 * cell_px);
                s.rect(x0, y0, x1, y1, if leafy { leaf_cell_tone(base, gx, gy, variant) } else { base });
            }
        }
        return s.seal(&palette);
    }
    for &(dx, dy, r, tone) in &blobs {
        s.disc(cxf + dx * rx, cy + dy * ry, r * rx, r * ry, tone);
    }
    s.seal(&palette)
}

type TreeKey = (TreeKind, i64, i64, i64, bool);

/// Rows of page pixels from which a tree is built of square cells.
const LEAFY: i64 = 12;

/// Most tree stamps kept at once. Python keeps 128; the stamps are deterministic, so a larger
/// cache changes only the speed, and first-in-first-out eviction avoids a rebuild spike.
const MAX_TREES: usize = 512;

#[derive(Default)]
struct Trees {
    stamps: HashMap<TreeKey, Rc<Stamp>>,
    order: VecDeque<TreeKey>,
}

thread_local! {
    static TREES: RefCell<Trees> = RefCell::new(Trees::default());
}

#[allow(clippy::too_many_arguments)]
pub fn draw_tree(pb: &mut PixelBuffer, x: f64, base: f64, m: f64, kind: TreeKind, seed: i64, level: i64, sun_left: bool) {
    let tall = match kind {
        TreeKind::Oak => 10.5 + imod(seed, 5) as f64,
        TreeKind::Maple => 7.5 + imod(seed, 4) as f64,
        TreeKind::Pine => 9.0 + imod(seed, 6) as f64,
        TreeKind::Bush => 1.8 + imod(seed, 3) as f64 * 0.5,
        TreeKind::Street => 6.0,
    };
    let h = trunc_i(tall * m + 0.5).min(240);
    let (cx, base) = (round_i(x), round_i(base));
    if h < 2 {
        pb.set_px(cx, base, tint(LEAVES[imod(seed, 3) as usize][0], level));
        return;
    }
    // Tall stamps are quantised, as in Python, to keep fewer of them.
    let qh = if h <= 24 {
        h
    } else if h <= 64 {
        (h + 1) & !1
    } else if h <= 140 {
        (h + 2) & !3
    } else {
        (h + 4) & !7
    };
    let key = (kind, imod(seed, 3), qh, level, sun_left);
    let stamp = TREES.with(|cache| {
        let mut cache = cache.borrow_mut();
        if let Some(s) = cache.stamps.get(&key) {
            return s.clone();
        }
        if cache.stamps.len() >= MAX_TREES {
            if let Some(old) = cache.order.pop_front() {
                cache.stamps.remove(&old);
            }
        }
        let s = Rc::new(tree_stamp(kind, key.1, qh, level, sun_left));
        cache.stamps.insert(key, s.clone());
        cache.order.push_back(key);
        s
    });
    if h >= 10 && kind != TreeKind::Bush {
        let hf = h as f64;
        pb.fill_ellipse(
            cx as f64 + if sun_left { hf * 0.14 } else { -hf * 0.14 },
            base as f64 + 0.6,
            hf * 0.30,
            fmax(1.0, hf * 0.045),
            tint(rgb(26, 58, 34), level),
            0.38,
        );
    }
    stamp.paste(pb, cx, base);
}

// --- painters -------------------------------------------------------------------------------

macro_rules! painters {
    ($( $variant:ident = $name:literal ($depth:expr, $height:expr, $half:expr) ),* $(,)?) => {
        #[derive(Clone, Copy, PartialEq, Eq, Debug)]
        pub enum Painter { $($variant),* }

        impl Painter {
            /// `PAINTERS.get(name)`.
            pub fn get(name: &str) -> Option<Painter> {
                match name { $($name => Some(Painter::$variant),)* _ => None }
            }
            /// Extra setback, height and half-width, in metres.
            pub fn depth(self) -> f64 { match self { $(Painter::$variant => $depth as f64),* } }
            pub fn height(self) -> f64 { match self { $(Painter::$variant => $height as f64),* } }
            pub fn half(self) -> f64 { match self { $(Painter::$variant => $half as f64),* } }
            pub const ALL: &'static [&'static str] = &[$($name),*];
        }
    };
}

painters! {
    LoneTree = "lone_tree" (0.0, 13, 6),
    Orchard = "orchard" (0.0, 5, 10),
    House = "house" (5, 6, 11.5),
    Farmhouse = "farmhouse" (5, 9.5, 9),
    MobileHome = "mobile_home" (3, 3.5, 7.5),
    Garage = "garage" (3, 4.5, 4),
    Shed = "shed" (2, 3.5, 3),
    Barn = "barn" (7, 10, 8),
    PoleBarn = "pole_barn" (8, 6.5, 22),
    GrainBin = "grain_bin" (4, 10, 7),
    Silo = "silo" (3, 22, 3),
    GrainElevator = "grain_elevator" (10, 44, 27),
    Warehouse = "warehouse" (12, 8, 23),
    Greenhouse = "greenhouse" (4, 4, 8),
    Store = "store" (6, 6, 10),
    Restaurant = "restaurant" (6, 6, 8),
    Diner = "diner" (5, 5, 8),
    Theatre = "theatre" (6, 11, 6.5),
    GasStation = "gas_station" (8, 9, 15),
    Hall = "hall" (12, 16, 22),
    Union = "union" (14, 24, 31),
    Apartment = "apartment" (10, 16, 11.5),
    School = "school" (10, 9, 23),
    Church = "church" (8, 20, 9),
    Courthouse = "courthouse" (16, 50, 22),
    Civic = "civic" (14, 15, 19),
    Bell = "bell" (4, 39, 4),
    Portico = "portico" (12, 17, 20),
    Stadium = "stadium" (30, 30, 45),
    Depot = "depot" (6, 7, 15),
    Caboose = "caboose" (2, 5, 6),
    Shelter = "shelter" (4, 5, 7),
    Parking = "parking" (4, 17, 21),
    Obelisk = "obelisk" (4, 27, 4),
    Gazebo = "gazebo" (4, 6, 4),
    Firehouse = "firehouse" (8, 8, 9),
    Fountain = "fountain" (3, 4.5, 4),
    EngFountain = "eng_fountain" (4, 12.5, 8.5),
    Tower = "tower" (4, 30, 3),
    WaterTower = "water_tower" (6, 38, 8),
    CellTower = "cell_tower" (4, 62, 9),
    Pylon = "pylon" (6, 32, 7),
    Chimney = "chimney" (5, 62, 3),
    Turbine = "turbine" (0, 125, 42),
    Substation = "substation" (8, 9, 22),
    Cemetery = "cemetery" (6, 3, 10),
    Stone = "stone" (0.0, 4.0, 1.0),
    Ballfield = "ballfield" (8, 10, 13),
    Playground = "playground" (4, 3, 6),
    Statue = "statue" (0.5, 3.4, 0.9),
    Bench = "bench" (0.5, 1.0, 1.2),
    BikeRack = "bike_rack" (0.5, 1.2, 2.2),
    Planter = "planter" (0.6, 1.7, 1.8),
    Pier = "pier" (0.8, 4.2, 1.6),
    Lamp = "lamp" (0.0, 4.0, 1.0),
    Mailbox = "mailbox" (0.0, 4.0, 1.0),
    Bale = "bale" (0.0, 4.0, 1.0),
    Cow = "cow" (0.0, 4.0, 1.0),
    Car = "car" (0.0, 4.0, 1.0),
    Truck = "truck" (2.5, 2.4, 3.8),
    DumpTruck = "dump_truck" (2.5, 3.1, 4.6),
    Vehicles = "vehicles" (2.5, 2.0, 17),
    Flagpole = "flagpole" (0.5, 8, 1.8),
    Crossbuck = "crossbuck" (0.0, 4.0, 1.0),
    Sign = "sign" (0.0, 4.0, 1.0),
    Bridge = "bridge" (0.0, 4.0, 1.0),
    Pool = "pool" (0.0, 4.0, 1.0),
    Fence = "fence" (0.0, 4.0, 1.0),
    Other = "other" (0.0, 4.0, 1.0),
    Pond = "pond" (0.0, 4.0, 1.0),
    Signal = "signal" (0.0, 6.5, 4.0),
    RootBeer = "root_beer" (0.0, 11.0, 2.4),
    Dome = "dome" (0.0, 52.0, 8.0),
}

fn size_of(size: &str, table: &[(&str, f64)], default: f64) -> f64 {
    table.iter().find(|(k, _)| *k == size).map(|(_, v)| *v).unwrap_or(default)
}

fn large(size: &str) -> bool {
    size == "large" || size == "huge"
}

/// `box` mirrored for a sprite drawn facing right: on the left of the road it faces the other way.
fn mbox(b: &mut Brush, side: i64, x0: f64, y0: f64, x1: f64, y1: f64, v: Rgb) {
    if side > 0 {
        b.r#box(x0, y0, x1, y1, v)
    } else {
        b.r#box(-x1, y0, -x0, y1, v)
    }
}

/// Draw one painter's sprite.
pub fn paint(painter: Painter, b: &mut Brush, seed: i64, side: i64) {
    use Painter::*;
    let sd = side as f64;
    match painter {
        LoneTree => draw_tree(b.pb, b.x, b.base, b.m, TreeKind::Oak, seed, b.level, b.sun_left),
        Orchard => {
            for n in 0..4 {
                draw_tree(b.pb, b.x + (n as f64 - 1.5) * 5.0 * b.m, b.base, b.m * 0.55, TreeKind::Maple, seed + n, b.level, b.sun_left);
            }
        }
        House => {
            let (walls, roof) = (b.walls.unwrap_or(p("white")), b.roof.unwrap_or(p("charcoal")));
            let two = large(b.size) && imod(seed, 2) == 0;
            let (w, wall) = if two { (12.0, 5.6) } else { (11.0 + imod(seed, 3) as f64, 3.0) };
            b.r#box(-w / 2.0, 0.0, w / 2.0, wall, walls);
            b.r#box(w / 2.0 - 0.5, 0.0, w / 2.0, wall, shade(walls, 0.28));
            b.roof_shape(-w / 2.0 - 0.5, w / 2.0 + 0.5, wall, wall + 2.3, roof, Some(2.6));
            b.r#box(-0.5, 0.0, 0.5, 2.1, DARK);
            b.windows(-w / 2.0 + 0.6, -1.0, 1.1, 2.2, 2.6);
            b.windows(1.0, w / 2.0 - 0.6, 1.1, 2.2, 2.6);
            if two {
                b.windows(-w / 2.0 + 0.6, w / 2.0 - 0.6, 3.6, 4.8, 2.8);
            }
            if imod(seed, 3) == 0 {
                b.r#box(w / 2.0 - 2.4, wall + 1.0, w / 2.0 - 1.6, wall + 3.2, p("brick"));
            }
            if imod(seed, 2) != 0 {
                let gx = if side > 0 { -w / 2.0 - 5.0 } else { w / 2.0 };
                b.r#box(gx, 0.0, gx + 5.0, 2.7, walls);
                b.roof_shape(gx - 0.3, gx + 5.3, 2.7, 4.3, roof, Some(1.6));
                b.r#box(gx + 0.8, 0.0, gx + 4.2, 2.1, if walls.0 < 200 { lighten(walls, 0.4) } else { rgb(198, 196, 190) });
            }
        }
        Farmhouse => {
            let (walls, roof) = (b.walls.unwrap_or(p("white")), b.roof.unwrap_or(p("charcoal")));
            b.r#box(-4.2, 0.0, 4.2, 6.0, walls);
            b.r#box(3.7, 0.0, 4.2, 6.0, shade(walls, 0.25));
            b.roof_shape(-4.8, 4.8, 6.0, 9.2, roof, None);
            b.windows(-3.6, 3.6, 3.7, 5.2, 2.4);
            b.windows(-3.6, -0.8, 1.0, 2.4, 2.4);
            b.windows(0.8, 3.6, 1.0, 2.4, 2.4);
            b.r#box(-0.5, 0.0, 0.5, 2.2, DARK);
            b.r#box(-4.8, 2.7, 4.8, 3.1, shade_to(roof, 0.1, rgb(150, 150, 150)));
            for post in [-4.5, -1.6, 1.6, 4.5] {
                b.r#box(post - 0.1, 0.0, post + 0.1, 2.7, lighten(walls, 0.3));
            }
            let wing = if imod(seed, 2) != 0 { 4.2 } else { -8.2 };
            b.r#box(wing, 0.0, wing + 4.0, 3.2, walls);
            b.roof_shape(wing - 0.3, wing + 4.3, 3.2, 5.0, roof, Some(1.2));
            if imod(seed, 3) != 0 {
                b.r#box(1.8, 8.0, 2.6, 10.0, p("brick"));
            }
        }
        MobileHome => {
            let walls = b.walls.unwrap_or(p("cream"));
            b.r#box(-7.0, 0.4, 7.0, 3.0, walls);
            b.r#box(-7.0, 3.0, 7.0, 3.3, b.roof.unwrap_or(p("silver")));
            b.r#box(-7.0, 0.0, 7.0, 0.4, shade(walls, 0.4));
            b.windows(-6.0, 6.0, 1.4, 2.4, 3.0);
            b.r#box(-0.5, 0.4, 0.4, 2.4, DARK);
        }
        Garage => {
            let (walls, roof) = (b.walls.unwrap_or(p("white")), b.roof.unwrap_or(p("charcoal")));
            b.r#box(-3.2, 0.0, 3.2, 2.8, walls);
            b.roof_shape(-3.6, 3.6, 2.8, 4.6, roof, None);
            b.r#box(-2.2, 0.0, 2.2, 2.2, shade_to(walls, 0.22, rgb(120, 120, 124)));
        }
        Shed => {
            let (walls, roof) = (b.walls.unwrap_or(p("tan")), b.roof.unwrap_or(p("charcoal")));
            b.r#box(-2.2, 0.0, 2.2, 2.3, walls);
            b.roof_shape(-2.5, 2.5, 2.3, 3.4, roof, None);
            b.r#box(-0.6, 0.0, 0.6, 1.9, shade(walls, 0.35));
        }
        Barn => {
            let (walls, roof) = (b.walls.unwrap_or(p("red")), b.roof.unwrap_or(p("silver")));
            let k = if large(b.size) { 1.25 } else { 1.0 };
            let trim = if walls.0 > 120 && walls.1 < 100 { p("white") } else { lighten(walls, 0.5) };
            b.r#box(-6.0 * k, 0.0, 6.0 * k, 5.0 * k, walls);
            b.r#box(5.4 * k, 0.0, 6.0 * k, 5.0 * k, shade(walls, 0.3));
            b.roof_shape(-6.4 * k, 6.4 * k, 5.0 * k, 7.6 * k, roof, Some(2.0 * k));
            b.roof_shape(-4.4 * k, 4.4 * k, 7.6 * k, 9.4 * k, lighten(roof, 0.18), None);
            b.r#box(-2.2 * k, 0.0, 2.2 * k, 4.0 * k, shade(walls, 0.22));
            b.r#box(-2.2 * k, 3.8 * k, 2.2 * k, 4.1 * k, trim);
            for edge in [-2.3 * k, 2.1 * k] {
                b.r#box(edge, 0.0, edge + 0.25 * k, 4.0 * k, trim);
            }
            b.line(-2.1 * k, 0.2, 2.1 * k, 3.7 * k, trim);
            b.line(-2.1 * k, 3.7 * k, 2.1 * k, 0.2, trim);
            b.r#box(-0.8 * k, 5.6 * k, 0.8 * k, 7.0 * k, trim);
        }
        PoleBarn => {
            let (walls, roof) = (b.walls.unwrap_or(p("white")), b.roof.unwrap_or(p("silver")));
            let w = size_of(b.size, &[("small", 12.0), ("medium", 18.0), ("large", 26.0), ("huge", 42.0)], 18.0);
            b.r#box(-w / 2.0, 0.0, w / 2.0, 4.6, walls);
            for rib in 1..trunc_i(w / 3.0) {
                b.r#box(-w / 2.0 + rib as f64 * 3.0, 0.0, -w / 2.0 + rib as f64 * 3.0 + 0.2, 4.6, shade(walls, 0.10));
            }
            b.r#box(w / 2.0 - 0.6, 0.0, w / 2.0, 4.6, shade(walls, 0.28));
            b.roof_shape(-w / 2.0 - 0.4, w / 2.0 + 0.4, 4.6, 6.2, roof, Some(1.2));
            b.r#box(-w / 2.0 - 0.4, 4.5, w / 2.0 + 0.4, 4.8, lighten(roof, 0.3));
            let door = if imod(seed, 2) != 0 { -w / 4.0 } else { w / 8.0 };
            b.r#box(door, 0.0, door + 5.0, 3.8, shade_to(walls, 0.22, rgb(110, 112, 116)));
            b.r#box(door, 3.7, door + 5.0, 3.9, shade(walls, 0.4));
        }
        GrainBin => {
            let d = size_of(b.size, &[("small", 5.0), ("medium", 7.5), ("large", 10.5), ("huge", 14.0)], 7.5);
            let tall = d * 0.85 + 1.5;
            let steel = b.walls.unwrap_or(p("silver"));
            let r = d / 2.0;
            let dark = shade_to(steel, 0.42, rgb(66, 74, 86));
            for (x0, x1, tone) in [
                (-1.0, -0.66, lighten(steel, 0.15)),
                (-0.66, -0.2, lighten(steel, 0.55)),
                (-0.2, 0.32, steel),
                (0.32, 0.72, shade_to(steel, 0.22, rgb(96, 102, 112))),
                (0.72, 1.0, dark),
            ] {
                b.r#box(x0 * r, 0.0, x1 * r, tall, tone);
            }
            if b.m > 0.8 {
                let step = if b.m > 1.6 { 1.6 } else { 3.2 };
                for ring in 1..=trunc_i(tall / step) {
                    let rf = ring as f64;
                    b.r#box(-r, rf * step, r * 0.32, rf * step + 0.16, shade_to(steel, 0.14, rgb(104, 110, 118)));
                    b.r#box(r * 0.32, rf * step, r, rf * step + 0.16, dark);
                }
                b.r#box(r * 0.08, 0.0, r * 0.08 + 0.9, 2.0, dark);
                b.r#box(-r * 0.5, 0.0, -r * 0.5 + 0.2, tall, shade_to(steel, 0.3, rgb(80, 86, 96)));
            }
            b.r#box(-r, tall - 0.3, r, tall, dark);
            let roof = b.roof.unwrap_or(steel);
            b.roof_shape(-r - 0.3, r + 0.3, tall, tall + d * 0.3, lighten(roof, 0.4), None);
            b.r#box(-0.5, tall + d * 0.27, 0.5, tall + d * 0.4, shade_to(roof, 0.35, rgb(70, 76, 86)));
            if imod(seed, 3) == 0 && b.m > 1.0 {
                b.line(-sd * 0.3, tall + d * 0.33, -sd * (r + 3.2), 0.4, rgb(74, 78, 84));
            }
        }
        Silo => {
            let blue = matches!(b.walls, Some(w) if (w.2 as i64) > w.0 as i64 + 20);
            let body = if blue { rgb(40, 70, 122) } else { b.walls.unwrap_or(p("concrete")) };
            let tall = if large(b.size) { 24.0 } else { 18.0 };
            b.r#box(-2.8, 0.0, 2.8, tall, body);
            b.r#box(-2.8, 0.0, -1.4, tall, lighten(body, 0.3));
            b.r#box(1.2, 0.0, 2.8, tall, shade_to(body, 0.3, rgb(70, 74, 80)));
            b.disc(0.0, tall, 2.8, 2.0, if blue { p("white") } else { p("silver") });
        }
        GrainElevator => {
            let concrete = b.walls.unwrap_or(rgb(206, 200, 184));
            for n in 0..4 {
                let x = -13.0 + n as f64 * 7.0;
                b.r#box(x, 0.0, x + 6.6, 30.0, concrete);
                b.r#box(x, 0.0, x + 1.6, 30.0, lighten(concrete, 0.3));
                b.r#box(x + 5.2, 0.0, x + 6.6, 30.0, shade_to(concrete, 0.25, rgb(110, 108, 100)));
            }
            b.r#box(-13.0, 30.0, 15.0, 34.0, shade_to(concrete, 0.10, rgb(150, 150, 150)));
            b.r#box(4.0, 34.0, 10.0, 43.0, concrete);
            b.r#box(8.6, 34.0, 10.0, 43.0, shade_to(concrete, 0.25, rgb(110, 108, 100)));
            b.roof_shape(3.6, 10.4, 43.0, 45.0, p("charcoal"), None);
            b.r#box(15.0, 0.0, 27.0, 7.0, p("silver"));
            b.line(10.0, 40.0, 21.0, 7.0, p("grey"));
        }
        Warehouse => {
            let walls = b.walls.unwrap_or(p("tan"));
            let w = if b.size == "huge" { 46.0 } else { 32.0 };
            b.r#box(-w / 2.0, 0.0, w / 2.0, 7.0, walls);
            b.r#box(-w / 2.0, 6.4, w / 2.0, 7.2, b.roof.unwrap_or(shade_to(walls, 0.3, rgb(120, 120, 124))));
            b.r#box(w / 2.0 - 0.8, 0.0, w / 2.0, 7.0, shade(walls, 0.28));
            for bay in 0..trunc_i(w / 8.0) {
                let bf = bay as f64;
                b.r#box(-w / 2.0 + 2.0 + bf * 8.0, 0.0, -w / 2.0 + 5.6 + bf * 8.0, 4.2, shade_to(walls, 0.3, rgb(96, 98, 104)));
            }
        }
        Greenhouse => {
            b.r#box(-8.0, 0.0, 8.0, 2.4, rgb(176, 206, 204));
            b.roof_shape(-8.0, 8.0, 2.4, 4.0, rgb(204, 226, 224), Some(3.0));
        }
        Store => {
            let walls = b.walls.unwrap_or([p("brick"), p("tan"), p("cream")][imod(seed, 3) as usize]);
            let w = if large(b.size) { 20.0 } else { 12.0 };
            b.r#box(-w / 2.0, 0.0, w / 2.0, 4.8, walls);
            b.r#box(-w / 2.0, 4.6, w / 2.0, 5.2, b.roof.unwrap_or(lighten(walls, 0.35)));
            b.r#box(-w / 2.0 + 0.8, 0.5, w / 2.0 - 0.8, 2.6, GLASS);
            b.r#box(-w / 2.0 + 0.4, 2.7, w / 2.0 - 0.4, 3.4, if imod(seed, 2) != 0 { rgb(34, 84, 60) } else { rgb(150, 44, 40) });
            b.r#box(-0.6, 0.0, 0.6, 2.4, DARK);
        }
        Restaurant => {
            let walls = b.walls.unwrap_or(p("tan"));
            b.r#box(-7.0, 0.0, 7.0, 3.6, walls);
            b.roof_shape(-7.6, 7.6, 3.6, 5.6, b.roof.unwrap_or(rgb(150, 50, 44)), Some(3.0));
            b.r#box(-6.0, 1.0, 6.0, 2.6, GLASS);
            b.r#box(-0.6, 0.0, 0.6, 2.3, DARK);
        }
        // A traffic signal: slim mast at the roadside with heads over the car lanes, ending at the last head.
        Signal => {
            let (steel, box_) = (rgb(58, 60, 66), rgb(36, 38, 42));
            let arm = -sd;
            let last = 4.4 * arm;
            b.r#box(-0.08, 0.0, 0.08, 6.1, steel);
            b.r#box(fmin(0.0, last), 5.92, fmax(0.0, last), 6.06, steel);
            let green = (b.spin / 18.0) as i64 % 2 == 0;
            let lens = if green { rgb(70, 214, 120) } else { rgb(236, 68, 56) };
            let (ly0, ly1) = if green { (5.16, 5.40) } else { (5.64, 5.88) };
            for along in [2.2, 4.4] {
                let x = along * arm;
                b.r#box(x - 0.16, 5.06, x + 0.16, 5.96, box_);
                b.r#box(x - 0.08, ly0, x + 0.08, ly1, lens);
            }
        }
        // The sign on the roof of Triple XXX: red letters on black, on two posts.
        RootBeer => {
            b.r#box(-1.5, 6.9, -1.34, 7.9, rgb(96, 98, 104));
            b.r#box(1.34, 6.9, 1.5, 7.9, rgb(96, 98, 104));
            b.r#box(-2.2, 7.9, 2.2, 10.1, rgb(28, 28, 32));
            for (x0, x1) in [(-1.55, -0.75), (-0.4, 0.4), (0.75, 1.55)] {
                b.r#box(x0, 9.0, x1, 9.72, rgb(236, 76, 60));
            }
            b.r#box(-1.55, 8.28, 1.55, 8.60, rgb(220, 72, 58));
        }
        // The tower and clock dome over the middle of the Tippecanoe County Courthouse.
        Dome => {
            let (stone, pale, shadow, dark) = (rgb(206, 203, 190), rgb(230, 228, 218), rgb(158, 156, 146), rgb(72, 80, 88));
            b.r#box(-8.0, 12.0, 8.0, 21.0, stone);
            b.r#box(-8.6, 20.4, 8.6, 21.4, pale);
            b.r#box(-6.2, 21.4, 6.2, 31.0, stone);
            for n in 0..5 {
                let x = -5.2 + 2.3 * n as f64;
                b.r#box(x, 22.6, x + 1.1, 29.0, dark);
            }
            b.r#box(-6.8, 30.4, 6.8, 31.6, pale);
            b.r#box(-5.0, 31.6, 5.0, 36.0, pale);
            b.disc(0.0, 33.8, 1.7, 1.7, dark);
            b.disc(0.0, 33.8, 1.2, 1.2, rgb(244, 244, 236));
            for (half, low, high) in [(4.6, 36.0, 38.6), (3.7, 38.6, 41.0), (2.7, 41.0, 43.2), (1.7, 43.2, 45.0)] {
                b.r#box(-half, low, half, high, pale);
                b.r#box(half * 0.45, low, half, high, shadow);
            }
            b.r#box(-1.1, 45.0, 1.1, 48.0, stone);
            b.r#box(-0.4, 48.0, 0.4, 52.0, pale);
        }
        Diner => {
            for n in 0..14 {
                let nf = n as f64;
                b.r#box(-7.0 + nf, 0.0, -6.0 + nf, 3.4, if n % 2 != 0 { rgb(228, 122, 36) } else { rgb(36, 34, 36) });
            }
            b.r#box(-7.4, 3.2, 7.4, 3.9, rgb(36, 34, 36));
            b.r#box(-5.5, 1.2, 5.5, 2.4, GLASS);
            b.r#box(-2.0, 3.9, 2.0, 5.0, rgb(236, 228, 204));
        }
        Theatre => {
            let walls = b.walls.unwrap_or(p("brick"));
            b.r#box(-6.0, 0.0, 6.0, 9.5, walls);
            b.r#box(-6.0, 9.2, 6.0, 9.9, lighten(walls, 0.4));
            b.windows(-5.0, 5.0, 5.6, 7.6, 2.5);
            b.r#box(-5.0, 3.2, 5.0, 4.6, rgb(236, 232, 214));
            b.r#box(-5.0, 3.0, 5.0, 3.3, rgb(196, 44, 44));
            b.r#box(-0.7, 4.6, 0.7, 11.0, rgb(190, 40, 44));
            b.r#box(-4.0, 0.2, 4.0, 2.8, DARK);
        }
        GasStation => {
            let brand = if imod(seed, 2) != 0 { rgb(196, 44, 44) } else { rgb(40, 90, 170) };
            b.r#box(2.0, 0.0, 12.0, 3.6, p("white"));
            b.r#box(3.0, 0.6, 11.0, 2.6, GLASS);
            b.r#box(-9.0, 4.2, 1.0, 5.0, p("white"));
            b.r#box(-9.0, 4.2, 1.0, 4.5, brand);
            for post in [-8.0, 0.0] {
                b.r#box(post - 0.2, 0.0, post + 0.2, 4.2, p("grey"));
            }
            b.r#box(-5.0, 0.0, -3.0, 1.6, p("charcoal"));
            b.r#box(-13.2, 0.0, -12.8, 8.0, p("grey"));
            b.r#box(-14.6, 6.2, -11.4, 9.0, brand);
        }
        Hall => {
            let walls = b.walls.unwrap_or(rgb(164, 82, 60));
            let trim = rgb(214, 206, 186);
            let (mut w, mut tall) =
                if b.size == "huge" { (44.0, 16.0) } else if b.size != "small" { (28.0, 13.0) } else { (16.0, 8.0) };
            if b.floors != 0 {
                tall = b.floors as f64 * 3.4 + 2.6;
                if b.floors > 5 {
                    w = (w as f64).min(30.0);
                }
            }
            b.r#box(-w / 2.0, 0.0, w / 2.0, tall, walls);
            b.r#box(w / 2.0 - 1.0, 0.0, w / 2.0, tall, shade(walls, 0.26));
            b.r#box(-w / 2.0, 0.0, w / 2.0, 1.0, trim);
            b.r#box(-w / 2.0 - 0.3, tall - 0.8, w / 2.0 + 0.3, tall, trim);
            for storey in 0..trunc_i((tall - 2.5) / 3.4) {
                let sf = storey as f64;
                b.windows(-w / 2.0 + 1.0, w / 2.0 - 1.0, 2.2 + sf * 3.4, 4.2 + sf * 3.4, 3.2);
            }
            b.r#box(-2.2, 0.0, 2.2, 5.0, trim);
            b.r#box(-1.2, 0.0, 1.2, 3.6, DARK);
            if let Some(roof) = b.roof {
                b.roof_shape(-w / 2.0 - 0.4, w / 2.0 + 0.4, tall, tall + 3.0, roof, Some(4.0));
            }
        }
        Union => {
            let (brick, stone, slate) = (rgb(158, 80, 60), rgb(214, 206, 186), rgb(84, 90, 98));
            b.r#box(-30.0, 0.0, 30.0, 12.0, brick);
            b.roof_shape(-30.5, 30.5, 12.0, 16.0, slate, Some(3.0));
            for storey in 0..3 {
                let sf = storey as f64;
                b.windows_c(-29.0, 29.0, 2.0 + sf * 3.4, 4.2 + sf * 3.4, 3.4, rgb(70, 90, 108));
            }
            b.r#box(-6.0, 0.0, 6.0, 22.0, shade(brick, 0.08));
            b.r#box(-6.4, 21.0, 6.4, 22.4, stone);
            for n in 0..5 {
                let nf = n as f64;
                b.r#box(-6.4 + nf * 2.9, 22.4, -5.2 + nf * 2.9, 23.6, stone);
            }
            b.r#box(-2.4, 0.0, 2.4, 9.0, stone);
            b.r#box(-1.4, 0.0, 1.4, 7.0, DARK);
            b.windows_c(-5.0, 5.0, 12.0, 18.0, 3.3, rgb(70, 90, 108));
        }
        Apartment => {
            let walls = b.walls.unwrap_or([p("tan"), p("brick"), p("grey")][imod(seed, 3) as usize]);
            let floors = if b.floors != 0 { b.floors } else { 4 };
            let tall = floors as f64 * 3.4 + 1.4;
            b.r#box(-11.0, 0.0, 11.0, tall, walls);
            b.r#box(10.0, 0.0, 11.0, tall, shade(walls, 0.26));
            b.r#box(-11.0, tall - 0.6, 11.0, tall + 0.2, lighten(walls, 0.4));
            for storey in 0..floors {
                let sf = storey as f64;
                b.windows(-10.0, 10.0, 1.6 + sf * 3.4, 3.6 + sf * 3.4, 2.8);
            }
            b.r#box(-1.2, 0.0, 1.2, 2.8, DARK);
        }
        School => {
            let walls = b.walls.unwrap_or(p("brick"));
            b.r#box(-18.0, 0.0, 18.0, 5.2, walls);
            b.r#box(-18.0, 5.0, 18.0, 5.6, p("stone"));
            b.windows(-17.0, 17.0, 1.4, 3.6, 3.0);
            b.r#box(-3.0, 0.0, 3.0, 6.6, shade(walls, 0.1));
            b.r#box(-1.4, 0.0, 1.4, 3.0, DARK);
            b.r#box(-23.1, 0.0, -22.9, 9.0, p("grey"));
            b.r#box(-22.9, 7.4, -20.6, 8.8, rgb(190, 46, 50));
        }
        Church => {
            let (walls, roof) = (b.walls.unwrap_or(p("white")), b.roof.unwrap_or(p("charcoal")));
            b.r#box(-5.0, 0.0, 5.0, 5.5, walls);
            b.roof_shape(-5.6, 5.6, 5.5, 9.6, roof, None);
            b.r#box(5.0, 0.0, 8.4, 11.0, walls);
            b.r#box(7.8, 0.0, 8.4, 11.0, shade(walls, 0.25));
            b.r#box(4.8, 10.6, 8.6, 11.2, lighten(walls, 0.3));
            b.roof_shape(5.0, 8.4, 11.2, 19.5, roof, None);
            b.r#box(6.6, 19.5, 6.8, 21.0, p("charcoal"));
            b.r#box(6.2, 20.2, 7.2, 20.4, p("charcoal"));
            b.windows_c(-4.4, 4.4, 1.6, 4.4, 2.2, rgb(70, 96, 130));
            b.r#box(6.2, 0.0, 7.2, 2.6, DARK);
            b.r#box(6.2, 6.5, 7.2, 8.5, DARK);
        }
        Courthouse => {
            let (stone, pale, shadow) = (rgb(206, 200, 182), rgb(228, 224, 208), rgb(150, 146, 134));
            b.r#box(-21.0, 0.0, 21.0, 15.0, stone);
            b.r#box(-21.0, 0.0, 21.0, 2.0, shadow);
            b.r#box(-21.6, 14.2, 21.6, 15.4, pale);
            let mut column = -18i64;
            while column < 20 {
                let cf = column as f64;
                b.r#box(cf, 2.0, cf + 1.0, 14.2, pale);
                b.r#box(cf + 1.6, 4.0, cf + 3.0, 7.0, GLASS);
                b.r#box(cf + 1.6, 9.0, cf + 3.0, 12.5, GLASS);
                column += 4;
            }
            for tower in [-20.5, 15.5] {
                b.r#box(tower, 15.4, tower + 5.0, 20.0, stone);
                b.roof_shape(tower - 0.3, tower + 5.3, 20.0, 24.0, shadow, None);
            }
            b.roof_shape(-8.0, 8.0, 15.4, 20.0, pale, None);
            b.r#box(-6.0, 15.4, 6.0, 30.0, stone);
            b.r#box(-6.4, 29.4, 6.4, 30.4, pale);
            b.disc(0.0, 27.0, 1.6, 1.6, rgb(58, 60, 66));
            b.r#box(-4.6, 30.4, 4.6, 34.0, pale);
            b.disc(0.0, 35.5, 5.2, 6.0, rgb(196, 204, 198));
            b.r#box(-5.2, 30.4, 5.2, 35.0, rgb(196, 204, 198));
            for rib in [-3.0, 0.0, 3.0] {
                b.r#box(rib - 0.2, 34.0, rib + 0.2, 40.5, pale);
            }
            b.r#box(-1.4, 41.0, 1.4, 45.0, pale);
            b.r#box(-0.3, 45.0, 0.3, 49.0, shadow);
        }
        Civic => {
            let (walls, trim) = (b.walls.unwrap_or(rgb(112, 78, 58)), rgb(226, 224, 214));
            let floors = if b.floors != 0 { b.floors } else { 3 };
            let tall = floors as f64 * 3.6 + 1.2;
            b.r#box(-18.0, 0.0, 18.0, tall, walls);
            b.r#box(17.0, 0.0, 18.0, tall, shade(walls, 0.28));
            for storey in 0..floors {
                let y = 1.0 + storey as f64 * 3.6;
                b.r#box(-18.0, y + 2.6, 18.0, y + 3.6, trim);
                b.windows_c(-17.0, 17.0, y + 0.6, y + 2.4, 2.6, rgb(64, 82, 98));
            }
            let mut pier = -18i64;
            while pier < 19 {
                b.r#box(pier as f64, 0.0, pier as f64 + 0.8, tall, trim);
                pier += 6;
            }
            b.r#box(-18.4, tall - 0.2, 18.4, tall + 1.0, trim);
            b.r#box(-3.5, 0.0, 3.5, 4.2, trim);
            b.r#box(-2.2, 0.0, 2.2, 3.0, GLASS);
            b.r#box(-24.1, 0.0, -23.8, tall + 4.0, p("silver"));
            b.r#box(-23.8, tall + 2.2, -21.2, tall + 4.0, rgb(176, 44, 52));
            b.r#box(-23.8, tall + 3.4, -22.6, tall + 4.0, rgb(44, 58, 120));
        }
        Bell => {
            let (brick, stone, cap) = (rgb(160, 78, 58), rgb(228, 220, 198), rgb(112, 44, 50));
            b.r#box(-2.6, 0.0, 2.6, 22.0, brick);
            b.r#box(1.7, 0.0, 2.6, 22.0, shade(brick, 0.28));
            for band in [0.0, 7.0, 14.0, 21.0] {
                b.r#box(-2.8, band, 2.8, band + 0.8, stone);
            }
            b.r#box(-0.5, 0.8, 0.5, 3.4, DARK);
            b.r#box(-3.0, 22.0, 3.0, 27.0, stone);
            b.disc(0.0, 24.5, 1.6, 1.6, rgb(66, 68, 76));
            b.disc(0.0, 24.5, 1.0, 1.0, rgb(240, 236, 222));
            b.r#box(-2.8, 27.0, 2.8, 32.0, stone);
            b.r#box(-2.0, 27.6, -0.4, 31.2, rgb(70, 78, 86));
            b.r#box(0.4, 27.6, 2.0, 31.2, rgb(70, 78, 86));
            b.r#box(-3.2, 32.0, 3.2, 33.0, stone);
            b.roof_shape(-3.2, 3.2, 33.0, 38.0, cap, None);
            b.line(-1.6, 33.0, 0.0, 38.0, rgb(236, 232, 222));
            b.line(1.6, 33.0, 0.0, 38.0, rgb(236, 232, 222));
            b.r#box(-0.12, 38.0, 0.12, 40.0, rgb(130, 128, 120));
        }
        Portico => {
            let (brick, stone, tile) = (b.walls.unwrap_or(rgb(160, 80, 60)), rgb(232, 224, 200), b.roof.unwrap_or(rgb(182, 96, 64)));
            b.r#box(-19.0, 0.0, 19.0, 11.0, brick);
            b.r#box(-19.0, 0.0, 19.0, 1.2, stone);
            b.r#box(-19.4, 10.4, 19.4, 11.2, stone);
            b.roof_shape(-19.6, 19.6, 11.2, 14.5, tile, Some(5.0));
            for storey in 0..3 {
                let sf = storey as f64;
                b.windows(-18.0, -7.0, 2.0 + sf * 3.0, 3.8 + sf * 3.0, 2.8);
                b.windows(7.0, 18.0, 2.0 + sf * 3.0, 3.8 + sf * 3.0, 2.8);
            }
            b.r#box(-6.5, 0.0, 6.5, 11.5, shade_to(stone, 0.22, rgb(120, 110, 100)));
            for column in [-6.0, -3.6, -1.2, 1.2, 3.6] {
                b.r#box(column, 1.2, column + 1.2, 11.0, stone);
            }
            b.r#box(-7.2, 11.0, 7.2, 12.2, stone);
            b.roof_shape(-7.2, 7.2, 12.2, 16.0, stone, None);
            b.r#box(-7.5, 0.0, 7.5, 1.2, rgb(206, 200, 184));
        }
        Stadium => {
            let concrete = b.walls.unwrap_or(rgb(176, 172, 162));
            b.r#box(-45.0, 0.0, 45.0, 14.0, concrete);
            for tier in 0..4 {
                let tf = tier as f64;
                b.r#box(-45.0, 3.0 + tf * 3.0, 45.0, 3.5 + tf * 3.0, shade_to(concrete, 0.25, rgb(90, 90, 96)));
            }
            b.r#box(-45.0, 13.2, 45.0, 14.4, rgb(40, 40, 44));
            for mast in [-40.0, 40.0] {
                b.r#box(mast - 0.3, 14.0, mast + 0.3, 30.0, p("grey"));
                b.r#box(mast - 3.0, 28.0, mast + 3.0, 31.0, p("silver"));
            }
        }
        Depot => {
            let walls = b.walls.unwrap_or(p("brick"));
            b.r#box(-13.0, 0.0, 13.0, 4.2, walls);
            b.roof_shape(-15.0, 15.0, 4.0, 7.2, b.roof.unwrap_or(rgb(92, 60, 50)), Some(6.0));
            b.windows(-12.0, 12.0, 1.2, 3.0, 3.0);
        }
        Caboose => {
            let body = b.walls.unwrap_or(rgb(176, 44, 40));
            b.r#box(-6.2, 0.0, 6.2, 0.25, rgb(92, 84, 74));
            b.r#box(-5.6, 0.25, 5.6, 0.45, rgb(58, 56, 58));
            for truck in [-3.6, 3.6] {
                b.disc(truck - 0.7, 0.75, 0.5, 0.5, rgb(34, 34, 38));
                b.disc(truck + 0.7, 0.75, 0.5, 0.5, rgb(34, 34, 38));
            }
            b.r#box(-5.4, 1.0, 5.4, 1.35, rgb(40, 40, 44));
            b.r#box(-4.6, 1.35, 4.6, 3.7, body);
            b.r#box(-4.6, 1.35, 4.6, 1.6, shade(body, 0.3));
            b.r#box(-4.9, 3.7, 4.9, 3.95, rgb(62, 54, 52));
            b.r#box(-1.3, 3.95, 1.3, 4.9, body);
            b.r#box(-1.6, 4.9, 1.6, 5.1, rgb(62, 54, 52));
            b.windows(-1.2, 1.2, 4.15, 4.7, 1.2);
            b.windows(-4.0, 4.0, 2.3, 3.2, 2.0);
            b.r#box(-4.6, 2.05, 4.6, 2.2, rgb(236, 206, 90));
            for end in [-5.2, 5.0] {
                b.r#box(end, 1.35, end + 0.2, 2.6, rgb(236, 206, 90));
            }
        }
        Shelter => {
            let timber = b.walls.unwrap_or(rgb(126, 92, 62));
            let roof = b.roof.unwrap_or(rgb(92, 96, 100));
            b.r#box(-6.6, 0.0, 6.6, 0.25, rgb(168, 162, 150));
            for post in [-6.0, -3.0, 0.0, 3.0, 5.7] {
                b.r#box(post, 0.25, post + 0.3, 2.9, timber);
            }
            b.r#box(-6.2, 2.7, 6.2, 3.0, shade(timber, 0.25));
            b.roof_shape(-7.2, 7.2, 3.0, 5.0, roof, Some(3.2));
            b.r#box(-7.2, 2.9, 7.2, 3.1, shade(roof, 0.35));
            for table in [-4.0, 1.4] {
                b.r#box(table, 0.9, table + 1.9, 1.05, shade_to(timber, 0.1, rgb(176, 140, 100)));
                b.r#box(table + 0.2, 0.25, table + 0.35, 0.9, shade(timber, 0.3));
                b.r#box(table + 1.55, 0.25, table + 1.7, 0.9, shade(timber, 0.3));
            }
        }
        Parking => {
            let walls = b.walls.unwrap_or(rgb(188, 182, 168));
            let floors = if b.floors != 0 { b.floors } else { 4 };
            let tall = floors as f64 * 3.1 + 1.2;
            b.r#box(-20.0, 0.0, 20.0, tall, rgb(44, 46, 52));
            for deck in 0..=floors {
                let df = deck as f64;
                b.r#box(-20.0, df * 3.1, 20.0, df * 3.1 + 1.25, walls);
                b.r#box(-20.0, df * 3.1 + 1.1, 20.0, df * 3.1 + 1.25, lighten(walls, 0.35));
            }
            let mut pier = -20i64;
            while pier < 21 {
                let pf = pier as f64;
                b.r#box(pf - 0.35, 0.0, pf + 0.35, tall, shade(walls, 0.12));
                pier += 8;
            }
            if b.m > 1.2 {
                for deck in 0..floors {
                    let df = deck as f64;
                    let mut car = -17i64;
                    while car < 17 {
                        if imod(hash2(car + seed, deck), 3) != 0 {
                            let cf = car as f64;
                            b.r#box(cf, df * 3.1 + 1.25, cf + 2.6, df * 3.1 + 1.9, CAR_TONES[imod(hash2(car, deck + seed), 4) as usize]);
                        }
                        car += 6;
                    }
                }
            }
            b.r#box(sd * 16.0 - 3.0, 0.0, sd * 16.0 + 3.0, tall + 2.2, shade(walls, 0.08));
            b.windows(sd * 16.0 - 2.0, sd * 16.0 + 2.0, 2.0, tall + 1.0, 4.0);
            b.r#box(-3.0, 0.0, 3.0, 2.6, rgb(30, 32, 38));
        }
        Obelisk => {
            let stone = b.walls.unwrap_or(rgb(176, 178, 176));
            b.r#box(-3.6, 0.0, 3.6, 1.0, shade(stone, 0.2));
            b.r#box(-2.6, 1.0, 2.6, 4.2, stone);
            b.r#box(-2.9, 4.2, 2.9, 4.8, lighten(stone, 0.3));
            b.roof_shape(-1.5, 1.5, 4.8, 24.0, stone, Some(0.75));
            // The right half's shade tapers flush with the shaft: 0 at the centreline, 0.75 on the right.
            b.roof_taper(0.0, 1.5, 4.8, 24.0, shade(stone, 0.22), Some(0.0), Some(0.75));
            b.roof_shape(-0.8, 0.8, 24.0, 26.0, lighten(stone, 0.2), None);
        }
        Gazebo => {
            let white = b.walls.unwrap_or(rgb(238, 236, 228));
            let roof = b.roof.unwrap_or(rgb(74, 98, 84));
            b.r#box(-3.4, 0.0, 3.4, 0.6, rgb(176, 170, 158));
            b.r#box(-1.0, 0.0, 1.0, 0.3, rgb(150, 144, 134));
            for post in [-3.1, -1.1, 0.9, 2.9] {
                b.r#box(post, 0.6, post + 0.25, 3.4, white);
            }
            b.r#box(-3.1, 0.6, -1.1, 1.5, shade(white, 0.14));
            b.r#box(1.15, 0.6, 3.15, 1.5, shade(white, 0.14));
            b.r#box(-3.3, 3.2, 3.3, 3.5, white);
            b.roof_shape(-3.9, 3.9, 3.5, 5.4, roof, Some(3.2));
            b.r#box(-0.5, 5.4, 0.5, 5.8, shade(roof, 0.25));
            b.r#box(-0.12, 5.8, 0.12, 6.6, white);
        }
        Firehouse => {
            let walls = b.walls.unwrap_or(p("brick"));
            b.r#box(-9.0, 0.0, 9.0, 6.5, walls);
            b.r#box(-9.0, 6.2, 9.0, 6.9, p("stone"));
            for bay in [-7.5, -2.0, 3.5] {
                b.r#box(bay, 0.0, bay + 4.0, 4.2, rgb(190, 44, 44));
            }
        }
        Fountain => {
            b.r#box(-3.4, 0.0, 3.4, 0.7, rgb(194, 186, 170));
            b.r#box(-3.2, 0.65, 3.2, 0.85, rgb(112, 166, 198));
            b.r#box(-0.55, 0.7, 0.55, 2.8, rgb(186, 174, 152));
            b.r#box(-1.4, 1.7, 1.4, 2.05, rgb(176, 160, 132));
            b.r#box(-0.9, 2.7, 0.9, 2.95, rgb(186, 174, 152));
            b.disc(0.0, 3.55, 0.7, 0.65, rgb(230, 240, 246));
            b.disc(0.0, 3.35, 0.45, 0.45, rgb(176, 212, 232));
        }
        EngFountain => {
            b.r#box(-7.8, 0.0, 7.8, 0.4, rgb(218, 212, 198));
            b.r#box(-7.8, 0.32, 7.8, 0.5, rgb(234, 228, 214));
            b.roof_taper(-7.2, -2.0, 0.4, 4.4, rgb(212, 206, 192), Some(4.2), Some(0.0));
            b.roof_taper(2.0, 7.2, 0.4, 4.4, rgb(200, 194, 180), Some(0.0), Some(4.2));
            b.roof_taper(-3.6, -1.5, 0.4, 11.4, rgb(226, 220, 206), Some(0.65), Some(0.15));
            b.roof_taper(-1.8, -0.5, 0.4, 10.6, rgb(210, 204, 190), Some(0.3), Some(0.25));
            b.roof_taper(0.5, 1.8, 0.4, 10.6, rgb(206, 200, 186), Some(0.25), Some(0.3));
            b.roof_taper(1.5, 3.6, 0.4, 11.4, rgb(218, 212, 198), Some(0.15), Some(0.65));
            b.r#box(-0.65, 0.4, 0.65, 2.2, rgb(172, 174, 176));
            b.roof_shape(-0.9, 0.9, 2.0, 10.2, rgb(238, 244, 248), Some(0.72));
            b.roof_shape(-0.55, 0.55, 2.2, 9.6, rgb(192, 222, 238), Some(0.42));
        }
        Tower => {
            let walls = b.walls.unwrap_or(p("brick"));
            b.r#box(-2.5, 0.0, 2.5, 24.0, walls);
            b.r#box(-2.9, 23.0, 2.9, 24.2, p("stone"));
            b.roof_shape(-3.0, 3.0, 24.2, 30.0, b.roof.unwrap_or(p("slate")), None);
        }
        WaterTower => {
            let tank = b.walls.unwrap_or(rgb(220, 230, 234));
            let dim = shade_to(tank, 0.25, rgb(120, 136, 150));
            b.r#box(-1.3, 0.0, 1.3, 26.0, tank);
            b.r#box(0.5, 0.0, 1.3, 26.0, dim);
            b.roof_shape(-3.0, 3.0, 0.0, 3.0, tank, Some(1.8));
            b.disc(0.0, 30.5, 8.0, 6.2, dim);
            b.disc(-1.2, 31.2, 6.6, 5.2, tank);
            b.r#box(-0.2, 36.5, 0.2, 38.5, p("grey"));
        }
        CellTower => {
            for n in 0..12 {
                let nf = n as f64;
                b.r#box(-0.35, nf * 5.0, 0.35, nf * 5.0 + 5.0, if n % 2 != 0 { rgb(196, 60, 52) } else { rgb(236, 236, 232) });
            }
            for y in [50.0, 56.0] {
                b.r#box(-2.0, y, 2.0, y + 1.4, p("grey"));
            }
            b.line(0.0, 60.0, -9.0, 0.0, rgb(150, 152, 158));
            b.line(0.0, 60.0, 9.0, 0.0, rgb(150, 152, 158));
        }
        Pylon => {
            let steel = rgb(124, 130, 140);
            if b.m < 0.9 {
                b.line(-3.6, 0.0, 0.0, 13.0, steel);
                b.line(3.6, 0.0, 0.0, 13.0, steel);
                b.line(0.0, 12.0, 0.0, 31.0, steel);
                for (y, arm) in [(20.5, 7.0), (25.0, 5.2), (29.0, 3.6)] {
                    b.line(-arm, y, arm, y, steel);
                }
                return;
            }
            b.line(-3.5, 0.0, -0.8, 22.0, steel);
            b.line(3.5, 0.0, 0.8, 22.0, steel);
            b.line(-0.8, 22.0, 0.0, 32.0, steel);
            b.line(0.8, 22.0, 0.0, 32.0, steel);
            for (y, arm) in [(21.0, 7.0), (25.0, 5.5), (29.0, 4.0)] {
                b.line(-arm, y + 0.4, arm, y + 0.4, steel);
                b.line(-arm, y + 0.4, -0.6, y + 1.8, steel);
                b.line(arm, y + 0.4, 0.6, y + 1.8, steel);
                for end in [-arm, arm] {
                    b.r#box(end - 0.15, y - 1.1, end + 0.15, y + 0.4, rgb(176, 196, 200));
                }
            }
            for (low, high, wide, narrow) in [(0.0, 7.0, 3.5, 2.6), (7.0, 14.0, 2.6, 1.8), (14.0, 22.0, 1.8, 0.8)] {
                b.line(-wide, low, narrow, high, steel);
                b.line(wide, low, -narrow, high, steel);
            }
        }
        Chimney => {
            let buff = b.walls.unwrap_or(rgb(206, 184, 150));
            b.roof_shape(-2.6, 2.6, 0.0, 60.0, buff, Some(0.9));
            b.r#box(-1.7, 56.0, 1.7, 60.0, rgb(70, 60, 58));
            b.r#box(-1.7, 50.0, 1.7, 51.5, rgb(176, 60, 52));
        }
        Turbine => {
            let (white, dim) = (rgb(240, 242, 240), rgb(190, 198, 204));
            b.roof_shape(-1.6, 1.6, 0.0, 82.0, white, Some(0.7));
            b.roof_taper(0.2, 1.6, 0.0, 82.0, dim, Some(0.0), Some(0.7));
            b.r#box(-2.4, 81.0, 2.4, 84.0, white);
            for blade in 0..3 {
                let angle = b.spin * 0.9 + seed as f64 + blade as f64 * TAU / 3.0;
                b.line(0.0, 82.5, 42.0 * angle.sin(), 82.5 + 42.0 * angle.cos(), white);
                if b.m > 0.25 {
                    b.line(0.6, 82.5, 0.6 + 40.0 * angle.sin(), 82.5 + 40.0 * angle.cos(), dim);
                }
            }
            b.disc(0.0, 82.5, 1.2, 1.2, dim);
        }
        Substation => {
            let (steel, dark, porcelain) = (b.walls.unwrap_or(rgb(150, 154, 160)), rgb(96, 100, 106), rgb(196, 112, 70));
            let bays: i64 = match b.size {
                "huge" => 5,
                "large" => 4,
                "medium" => 2,
                _ => 2,
            };
            let half = bays as f64 * 4.0;
            for n in 0..=bays {
                let x = -half + n as f64 * 8.0;
                b.r#box(x - 0.25, 0.0, x + 0.25, 9.0, steel);
                b.line(x - 1.2, 0.0, x, 9.0, steel);
            }
            b.r#box(-half - 0.3, 8.6, half + 0.3, 9.0, steel);
            b.r#box(-half, 6.0, half, 6.2, shade(steel, 0.2));
            for n in 0..bays {
                let x = -half + n as f64 * 8.0 + 4.0;
                b.r#box(x - 0.15, 6.2, x + 0.15, 8.6, porcelain);
                if imod(n + seed, 2) == 0 {
                    b.r#box(x - 2.2, 0.0, x + 2.2, 3.4, dark);
                    for fin in [-1.6, -0.6, 0.4, 1.4] {
                        b.r#box(x + fin, 0.4, x + fin + 0.3, 3.0, shade_to(dark, 0.3, rgb(40, 42, 46)));
                    }
                    b.r#box(x - 0.8, 3.4, x - 0.4, 4.4, porcelain);
                    b.r#box(x + 0.4, 3.4, x + 0.8, 4.4, porcelain);
                } else {
                    b.r#box(x - 1.0, 0.0, x + 1.0, 2.2, shade(steel, 0.15));
                }
            }
            let fence = rgb(176, 180, 184);
            b.r#box(-half - 2.0, 2.3, half + 2.0, 2.5, fence);
            let mut x = trunc_i(-half - 2.0);
            let stop = trunc_i(half + 3.0);
            while x < stop {
                b.r#box(x as f64 - 0.1, 0.0, x as f64 + 0.1, 2.5, fence);
                x += 3;
            }
        }
        Cemetery => {
            for n in 0..9i64 {
                let x = (-9 + imod(n * 37 + seed, 18)) as f64;
                let back = imod(n * 13 + seed, 5) as f64 * 0.25;
                b.r#box(x, back, x + 0.7, back + 1.0 + (n % 3) as f64 * 0.2, if n % 3 != 0 { rgb(206, 204, 196) } else { rgb(150, 150, 148) });
            }
            draw_tree(b.pb, b.x + 7.0 * b.m, b.base, b.m, TreeKind::Pine, seed, b.level, b.sun_left);
        }
        Stone => {
            b.r#box(-0.35, 0.0, 0.35, 0.9 + imod(seed, 3) as f64 * 0.25, if imod(seed, 3) != 0 { rgb(208, 206, 198) } else { rgb(152, 152, 150) });
        }
        Ballfield => {
            let wire = rgb(150, 154, 158);
            b.r#box(-6.0, 0.0, -5.7, 6.0, wire);
            b.r#box(5.7, 0.0, 6.0, 6.0, wire);
            b.r#box(-6.0, 5.7, 6.0, 6.0, wire);
            for mast in [-12.0, 12.0] {
                b.r#box(mast - 0.2, 0.0, mast + 0.2, 10.0, p("grey"));
                b.r#box(mast - 1.2, 9.4, mast + 1.2, 10.4, p("silver"));
            }
        }
        Playground => {
            b.r#box(-3.0, 0.0, -2.7, 2.6, rgb(210, 70, 60));
            b.r#box(2.7, 0.0, 3.0, 2.6, rgb(210, 70, 60));
            b.r#box(-3.0, 2.4, 3.0, 2.7, rgb(60, 120, 200));
            b.line(3.0, 2.4, 5.5, 0.0, rgb(236, 196, 60));
        }
        Statue => {
            // A bronze figure on a stone plinth, or the Unfinished Block P (1).
            if seed == 1 {
                let (rock, face) = (rgb(170, 164, 150), rgb(206, 198, 180));
                b.r#box(-0.85, 0.0, 0.85, 0.4, rock);
                b.r#box(-0.7, 0.4, 0.05, 0.75, face);
                b.r#box(-0.55, 0.4, -0.1, 3.0, face);
                b.r#box(-0.7, 2.6, 0.6, 3.0, face);
                b.r#box(0.35, 1.7, 0.75, 2.9, face);
                b.r#box(-0.1, 1.5, 0.6, 1.85, face);
                return;
            }
            let (stone, cap, bronze, lit) = (rgb(198, 192, 176), rgb(220, 214, 198), rgb(92, 78, 56), rgb(132, 112, 78));
            b.r#box(-0.8, 0.0, 0.8, 0.25, rgb(170, 164, 150));
            b.r#box(-0.6, 0.25, 0.6, 1.3, stone);
            b.r#box(-0.7, 1.2, 0.7, 1.4, cap);
            b.r#box(-0.28, 1.4, -0.04, 2.3, bronze);
            b.r#box(0.04, 1.4, 0.28, 2.3, bronze);
            b.r#box(-0.36, 2.2, 0.36, 3.0, bronze);
            b.r#box(-0.36, 2.3, -0.2, 3.0, lit);
            b.r#box(-0.52, 2.3, -0.36, 2.95, bronze);
            b.r#box(0.36, 2.3, 0.52, 2.95, bronze);
            b.disc(0.0, 3.2, 0.22, 0.22, bronze);
        }
        Bench => {
            let (iron, slate) = (rgb(28, 32, 38), rgb(76, 84, 92));
            b.r#box(-1.0, 0.0, -0.82, 0.46, iron);
            b.r#box(0.82, 0.0, 1.0, 0.46, iron);
            b.r#box(-1.12, 0.42, 1.12, 0.58, slate);
            b.r#box(-1.08, 0.66, 1.08, 0.96, slate);
            b.r#box(-1.12, 0.42, -0.96, 0.72, iron);
            b.r#box(0.96, 0.42, 1.12, 0.72, iron);
        }
        BikeRack => {
            let (pad, iron, tire) = (rgb(176, 172, 164), rgb(34, 38, 44), rgb(24, 26, 30));
            let frames = [rgb(190, 48, 44), rgb(44, 102, 176), rgb(222, 178, 46), rgb(48, 134, 82), rgb(218, 220, 222)];
            b.r#box(-2.0, 0.0, 2.0, 0.12, pad);
            for (k, rx) in [-1.35, 0.0, 1.35].into_iter().enumerate() {
                b.r#box(rx - 0.28, 0.12, rx - 0.16, 0.82, iron);
                b.r#box(rx + 0.16, 0.12, rx + 0.28, 0.82, iron);
                b.r#box(rx - 0.28, 0.72, rx + 0.28, 0.84, iron);
                if imod(seed + k as i64, 2) == 0 {
                    let col = frames[imod(seed + k as i64 * 3, frames.len() as i64) as usize];
                    b.r#box(rx - 0.34, 0.12, rx - 0.04, 0.52, tire);
                    b.r#box(rx + 0.08, 0.12, rx + 0.36, 0.52, tire);
                    b.r#box(rx - 0.24, 0.48, rx + 0.26, 0.76, col);
                    b.r#box(rx - 0.22, 0.76, rx - 0.02, 0.88, tire);
                }
            }
        }
        Planter => {
            if imod(seed, 3) == 0 {
                let (stone, stone_lt, stone_dk) = (rgb(212, 206, 190), rgb(232, 226, 210), rgb(174, 168, 152));
                b.r#box(-0.78, 0.0, 0.78, 0.18, stone_dk);
                b.r#box(-0.66, 0.18, 0.66, 0.96, stone);
                b.r#box(-0.72, 0.88, 0.72, 1.02, stone_lt);
                b.r#box(-0.42, 1.02, 0.42, 1.18, stone_dk);
                b.roof_shape(-0.74, 0.74, 1.18, 1.44, stone_lt, Some(-0.12));
                b.disc(0.0, 1.50, 0.74, 0.30, rgb(54, 108, 46));
                for (dx, dy, tone) in [
                    (-0.38, 1.56, rgb(224, 72, 134)),
                    (0.0, 1.62, rgb(242, 114, 164)),
                    (0.36, 1.54, rgb(214, 58, 118)),
                    (-0.18, 1.50, rgb(240, 184, 58)),
                ] {
                    b.disc(dx, dy, 0.22, 0.18, tone);
                }
            } else {
                let (bin_c, bin_hi, trim) = (rgb(30, 34, 40), rgb(54, 58, 66), rgb(48, 96, 56));
                b.r#box(-0.34, 0.0, 0.34, 0.92, bin_c);
                b.r#box(-0.28, 0.10, -0.14, 0.86, bin_hi);
                b.r#box(-0.38, 0.88, 0.38, 1.12, bin_hi);
                b.r#box(-0.22, 0.92, 0.22, 1.04, rgb(16, 18, 22));
                b.r#box(-0.32, 0.52, 0.32, 0.62, trim);
                b.disc(sd * 0.88, 0.38, 0.56, 0.42, rgb(46, 98, 42));
                b.disc(sd * 0.82, 0.48, 0.38, 0.26, rgb(76, 134, 58));
            }
        }
        Pier => {
            let (stone, cap, dark) = (rgb(208, 200, 182), rgb(228, 222, 206), rgb(156, 148, 134));
            b.r#box(-0.96, 0.0, 0.96, 0.65, dark);
            b.r#box(-0.82, 0.65, 0.82, 5.4, stone);
            b.r#box(0.42, 0.65, 0.82, 5.4, dark);
            b.r#box(-0.92, 5.25, 0.92, 5.65, cap);
            b.r#box(-0.52, 5.65, 0.52, 6.75, rgb(250, 236, 182));
            b.r#box(-0.56, 5.65, -0.44, 6.75, rgb(38, 40, 44));
            b.r#box(0.44, 5.65, 0.56, 6.75, rgb(38, 40, 44));
            b.r#box(-0.62, 6.70, 0.62, 6.92, rgb(38, 40, 44));
            b.r#box(-0.32, 6.92, 0.32, 7.18, rgb(38, 40, 44));
        }
        Lamp => {
            if seed == 1 || seed == 2 {
                let (iron, glow, cap) = (rgb(34, 38, 44), rgb(252, 238, 184), rgb(24, 28, 34));
                b.r#box(-0.22, 0.0, 0.22, 0.65, iron);
                b.r#box(-0.10, 0.65, 0.10, 4.45, iron);
                b.r#box(-0.28, 4.45, 0.28, 5.32, cap);
                b.r#box(-0.18, 4.60, 0.18, 5.20, glow);
                b.r#box(-0.34, 5.30, 0.34, 5.52, cap);
                b.r#box(-0.16, 5.52, 0.16, 5.72, cap);
                if seed == 2 {
                    b.r#box(-0.56, 3.60, 0.56, 3.74, cap);
                    for bx in [-0.46, 0.46] {
                        b.r#box(bx - 0.22, 3.04, bx + 0.22, 3.36, rgb(48, 96, 42));
                        b.r#box(bx - 0.24, 3.24, bx + 0.24, 3.52, rgb(206, 102, 156));
                    }
                }
                return;
            }
            // The arm reaches towards the carriageway (-side), where the luminaire hangs.
            b.r#box(-0.10, 0.0, 0.10, 5.6, rgb(52, 56, 62));
            b.r#box(if side > 0 { -1.1 } else { -0.10 }, 5.45, if side > 0 { 0.10 } else { 1.1 }, 5.65, rgb(52, 56, 62));
            let lx = -sd * 0.9;
            b.r#box(lx - 0.22, 5.24, lx + 0.22, 5.48, rgb(252, 236, 170));
        }
        Mailbox => {
            b.r#box(-0.08, 0.0, 0.08, 1.1, rgb(96, 78, 60));
            b.r#box(-0.3, 1.0, 0.3, 1.4, rgb(60, 62, 70));
        }
        Bale => {
            b.disc(0.0, 0.75, 0.95, 0.8, rgb(206, 184, 112));
            b.disc(-0.2, 0.9, 0.5, 0.42, rgb(226, 208, 138));
        }
        Cow => {
            let hide = [rgb(34, 32, 34), rgb(122, 78, 52), rgb(228, 224, 214)][imod(seed, 3) as usize];
            b.r#box(-0.95, 0.65, 0.95, 1.45, hide);
            if side > 0 {
                b.r#box(0.8 * sd, 0.9, 1.5 * sd, 1.5, hide);
            } else {
                b.r#box(-1.5, 0.9, -0.8, 1.5, hide);
            }
            for leg in [-0.8, 0.6] {
                b.r#box(leg, 0.0, leg + 0.2, 0.7, hide);
            }
        }
        Car => {
            let paint = CAR_PAINT[imod(seed, CAR_PAINT.len() as i64) as usize];
            b.r#box(-0.96, 0.0, -0.56, 0.32, rgb(24, 26, 30));
            b.r#box(0.56, 0.0, 0.96, 0.32, rgb(24, 26, 30));
            b.r#box(-1.04, 0.24, 1.04, 0.48, shade(paint, 0.28));
            b.r#box(-1.04, 0.46, 1.04, 1.02, paint);
            b.r#box(-0.76, 1.02, 0.76, 1.58, lighten(paint, 0.10));
            b.r#box(-0.60, 1.08, 0.60, 1.44, rgb(56, 74, 92));
            b.r#box(-0.98, 0.62, -0.66, 0.84, rgb(220, 56, 48));
            b.r#box(0.66, 0.62, 0.98, 0.84, rgb(220, 56, 48));
        }
        Truck => {
            // An old stake-bed farm truck put out to grass, side on, nose towards the road.
            let body = b.walls.or(b.roof).unwrap_or(p("rusty"));
            let (dark, wood, tyre) = (shade(body, 0.45), rgb(112, 86, 62), rgb(32, 32, 34));
            for axle in [-2.3, 1.9] {
                b.disc(axle * sd, 0.42, 0.5, 0.42, tyre);
                b.disc(axle * sd, 0.42, 0.18, 0.15, dark);
            }
            mbox(b, side, -3.2, 0.62, 3.4, 0.82, rgb(44, 40, 38));
            mbox(b, side, -3.3, 0.82, -1.75, 1.62, body);
            mbox(b, side, -3.3, 1.52, -1.75, 1.66, shade(body, 0.2));
            mbox(b, side, -3.45, 0.78, -3.25, 1.6, rgb(88, 84, 78));
            mbox(b, side, -3.3, 1.3, -3.1, 1.48, rgb(214, 206, 176));
            mbox(b, side, -3.05, 0.86, -1.6, 1.06, dark);
            mbox(b, side, -1.8, 0.82, -0.25, 2.2, body);
            mbox(b, side, -1.86, 2.12, -0.2, 2.32, shade(body, 0.25));
            mbox(b, side, -1.55, 1.45, -0.55, 1.98, GLASS);
            mbox(b, side, -0.72, 1.22, -0.5, 1.3, dark);
            mbox(b, side, -0.15, 0.86, 3.5, 1.06, wood);
            for post in [-0.12, 1.1, 2.3, 3.38] {
                mbox(b, side, post, 1.06, post + 0.14, 1.95, shade(wood, 0.2));
            }
            mbox(b, side, -0.15, 1.36, 3.5, 1.46, wood);
            mbox(b, side, -0.15, 1.82, 3.5, 1.95, wood);
            for n in 0..3i64 {
                let at = -3.1 + imod(hash2(seed, n), 26) as f64 / 10.0;
                let lift = imod(n, 2) as f64 * 0.35;
                mbox(b, side, at, 1.0 + lift, at + 0.35, 1.25 + lift, shade_to(body, 0.3, rgb(120, 62, 34)));
            }
            mbox(b, side, -3.6, 0.0, 3.7, 0.22, rgb(98, 120, 70));
        }
        DumpTruck => {
            // An early-sixties dump truck kept as yard art, in a rock-ringed bed of grasses and flowers.
            let cab = b.walls.unwrap_or(rgb(182, 88, 52));
            let (rust, bed) = (rgb(118, 58, 38), rgb(108, 66, 48));
            let (tyre, chrome, cream) = (rgb(34, 34, 36), rgb(176, 172, 164), rgb(222, 214, 196));
            mbox(b, side, -3.1, 0.62, 3.35, 0.84, rgb(44, 40, 38));
            mbox(b, side, -0.15, 0.84, 3.45, 2.5, bed);
            mbox(b, side, -0.15, 0.84, 3.45, 1.08, shade(bed, 0.3));
            for rib in [0.55, 1.35, 2.15, 2.95] {
                mbox(b, side, rib, 1.08, rib + 0.1, 2.42, shade(bed, 0.22));
            }
            mbox(b, side, -0.2, 2.42, 3.5, 2.6, shade(bed, 0.32));
            mbox(b, side, 3.38, 0.9, 3.52, 2.6, shade(bed, 0.4));
            mbox(b, side, -0.25, 2.5, 0.1, 2.98, shade(bed, 0.15));
            mbox(b, side, -1.0, 2.84, 0.1, 2.98, shade(bed, 0.15));
            mbox(b, side, -1.7, 0.72, -0.25, 2.3, cab);
            mbox(b, side, -1.62, 2.3, -0.32, 2.42, shade(cab, 0.12));
            mbox(b, side, -1.5, 1.58, -0.55, 2.18, GLASS);
            mbox(b, side, -1.08, 1.58, -1.0, 2.18, shade(cab, 0.3));
            mbox(b, side, -1.86, 1.86, -1.74, 2.36, rgb(64, 64, 66));
            mbox(b, side, -0.78, 1.3, -0.56, 1.38, shade(cab, 0.5));
            mbox(b, side, -1.6, 0.58, -0.4, 0.7, rgb(52, 46, 42));
            mbox(b, side, -3.4, 0.92, -1.62, 1.56, cab);
            mbox(b, side, -3.3, 1.56, -1.66, 1.68, lighten(cab, 0.12));
            mbox(b, side, -3.15, 0.72, -1.7, 1.12, shade(cab, 0.1));
            b.disc(-2.4 * sd, 0.52, 0.6, 0.58, shade(cab, 0.55));
            mbox(b, side, -3.52, 0.88, -3.36, 1.52, chrome);
            mbox(b, side, -3.54, 1.14, -3.4, 1.34, cream);
            mbox(b, side, -3.82, 0.52, -3.36, 0.9, cream);
            for (x0, y0, x1, y1) in [(-3.0, 1.2, -2.4, 1.4), (-2.1, 1.38, -1.75, 1.6), (-1.6, 0.8, -1.2, 1.15), (-0.9, 0.95, -0.4, 1.2), (-3.3, 0.95, -3.0, 1.1)] {
                mbox(b, side, x0, y0, x1, y1, rust);
            }
            for axle in [-2.4, 2.1] {
                b.disc(axle * sd, 0.5, 0.52, 0.5, tyre);
                b.disc(axle * sd, 0.5, 0.26, 0.24, if axle < 0.0 { chrome } else { rgb(70, 66, 62) });
                b.disc(axle * sd, 0.5, 0.12, 0.11, rgb(150, 60, 42));
            }
            for (x, h, tone) in [
                (1.4, 0.95, rgb(92, 140, 70)),
                (2.6, 1.05, rgb(78, 128, 62)),
                (3.4, 0.8, rgb(110, 150, 80)),
                (-3.0, 0.6, rgb(78, 128, 62)),
                (-1.0, 0.55, rgb(92, 140, 70)),
                (0.2, 0.7, rgb(70, 118, 58)),
            ] {
                b.disc(x * sd, h * 0.5, 0.45, h * 0.5, tone);
            }
            mbox(b, side, 0.5, 0.0, 1.15, 0.6, rgb(132, 98, 66));
            mbox(b, side, 0.5, 0.16, 1.15, 0.22, rgb(70, 64, 60));
            mbox(b, side, 0.5, 0.42, 1.15, 0.48, rgb(70, 64, 60));
            for (k, x) in [-3.6, -2.6, -1.7, -0.6, 0.0, 1.8, 2.9].into_iter().enumerate() {
                b.disc(x * sd, 0.42 + (k % 2) as f64 * 0.1, 0.08, 0.08, rgb(226, 150, 196));
            }
            let stones = [rgb(188, 182, 172), rgb(156, 150, 142), rgb(204, 198, 188), rgb(168, 156, 150)];
            for (k, x) in [-4.3, -3.7, -3.0, -2.2, -1.4, -0.6, 0.2, 1.0, 1.8, 2.6, 3.4, 4.1].into_iter().enumerate() {
                let r = [0.32, 0.22, 0.28, 0.36][k % 4];
                b.disc(x * sd, r * 0.7, r, r * 0.7, stones[k % 4]);
            }
        }
        Vehicles => {
            // A row of old cars and pickups parked nose-in: front ends towards the road.
            let tones = [
                rgb(176, 44, 40),
                rgb(226, 226, 220),
                rgb(216, 184, 70),
                rgb(54, 92, 98),
                rgb(150, 98, 66),
                rgb(110, 40, 46),
                rgb(206, 112, 54),
                rgb(60, 62, 70),
            ];
            let count: i64 = match b.size {
                "small" => 4,
                "large" | "huge" => 9,
                _ => 6,
            };
            for k in 0..count {
                let x = (k as f64 - (count - 1) as f64 / 2.0) * 3.7;
                let paint = match b.walls {
                    Some(walls) if k % 2 == 0 => walls,
                    _ => tones[imod(seed + 3 * k, tones.len() as i64) as usize],
                };
                let pickup = imod(hash2(seed, k), 3) == 0;
                b.r#box(x - 0.95, 0.0, x - 0.6, 0.42, rgb(28, 28, 30));
                b.r#box(x + 0.6, 0.0, x + 0.95, 0.42, rgb(28, 28, 30));
                let top = if pickup { 1.85 } else { 1.5 };
                b.r#box(x - 0.98, 0.32, x + 0.98, 0.98, paint);
                b.r#box(x - 0.98, 0.32, x + 0.98, 0.44, rgb(150, 150, 146));
                b.r#box(x - 0.82, 0.98, x + 0.82, top, shade(paint, 0.12));
                b.r#box(x - 0.6, 1.06, x + 0.6, top - 0.22, rgb(54, 66, 78));
                b.r#box(x - 0.82, 0.62, x - 0.58, 0.78, rgb(220, 214, 186));
                b.r#box(x + 0.58, 0.62, x + 0.82, 0.78, rgb(220, 214, 186));
            }
            let reach = count as f64 * 1.85 + 0.6;
            b.r#box(-reach, 0.0, reach, 0.18, rgb(98, 120, 70));
        }
        Flagpole => {
            // A white pole flying the Stars and Stripes, stirring in the wind; the flag flies away from the road.
            b.r#box(-0.07, 0.0, 0.07, 7.6, rgb(206, 208, 210));
            b.disc(0.0, 7.7, 0.12, 0.12, rgb(214, 176, 80));
            let stripes: i64 = if b.m >= 12.0 {
                7
            } else if b.m >= 6.0 {
                5
            } else {
                3
            };
            for k in 0..6i64 {
                let x0 = 0.07 + k as f64 * 0.27;
                let top = 7.5 + 0.05 * (b.spin * 2.4 - k as f64 * 0.9).sin() - 0.02 * k as f64;
                for s in 0..stripes {
                    let tone = if s % 2 == 0 { rgb(178, 34, 52) } else { rgb(238, 236, 230) };
                    mbox(b, side, x0, top - (s + 1) as f64 * 1.05 / stripes as f64, x0 + 0.27, top - s as f64 * 1.05 / stripes as f64, tone);
                }
                if k < 3 {
                    mbox(b, side, x0, top - 0.6, x0 + 0.27, top, rgb(44, 56, 112));
                    if b.m >= 8.0 {
                        b.disc(sd * (x0 + 0.13), top - 0.3, 0.03, 0.03, rgb(238, 236, 230));
                    }
                }
            }
        }
        Crossbuck => {
            b.r#box(-0.1, 0.0, 0.1, 3.8, rgb(170, 172, 176));
            b.line(-1.0, 2.6, 1.0, 3.8, rgb(240, 240, 236));
            b.line(-1.0, 3.8, 1.0, 2.6, rgb(240, 240, 236));
            b.disc(-0.5, 2.1, 0.22, 0.22, rgb(200, 40, 40));
            b.disc(0.5, 2.1, 0.22, 0.22, rgb(200, 40, 40));
        }
        Sign => {
            // seed 1: town board, 2: creek marker, 3: park board
            let post = rgb(150, 152, 156);
            if seed == 1 || seed == 3 {
                let plate = if seed == 1 { rgb(26, 98, 60) } else { rgb(112, 74, 46) };
                b.r#box(-1.2, 0.0, -1.0, 2.9, post);
                b.r#box(1.0, 0.0, 1.2, 2.9, post);
                b.r#box(-1.5, 1.6, 1.5, 3.0, plate);
                b.r#box(-1.5, 2.9, 1.5, 3.0, lighten(plate, 0.6));
            } else {
                b.r#box(-0.07, 0.0, 0.07, 3.2, post);
                b.r#box(-0.9, 2.8, 0.9, 3.3, rgb(28, 104, 64));
            }
        }
        Bridge | Pool | Fence | Other | Pond => {}
    }
}

/// How many tree stamps are cached on this thread (for profiling).
#[doc(hidden)]
pub fn cached_trees() -> usize {
    TREES.with(|cache| cache.borrow().stamps.len())
}
