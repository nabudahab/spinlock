//! The ride screen: the 3D world, riders and arches, the glass HUD, the charts and the plain-text
//! layouts (`screen.py`).

use std::f64::consts::TAU;

use crate::color::{mix, rgb, Rgb};
use crate::pixels::{Canvas, ColorMode, PixelBuffer, SKY_MID};
use crate::pymath::*;
use crate::ride::Ride;
use crate::sprites::{draw_tree_faded, TreeKind};
use crate::terrain::{Position, Route};
use crate::view::{tree_opacity, RoadView, NEAR, TREE_BACK};
use crate::workout::{StepView, Workout};
use crate::world::{dash, contrast, haze, road_width, Geometry, Scene, World};

pub const SKY_ZENITH: Rgb = rgb(16, 46, 118);
pub const SKY_HORIZON: Rgb = rgb(168, 212, 238);
pub const SUN_GLOW: Rgb = rgb(255, 224, 152);
pub const SUN_CORE: Rgb = rgb(255, 252, 224);

pub const PANEL: Rgb = rgb(13, 17, 26);
pub const PANEL_ALT: Rgb = rgb(20, 26, 40);
pub const BORDER: Rgb = rgb(62, 78, 108);
pub const INK: Rgb = rgb(240, 244, 252);
pub const DIM: Rgb = rgb(134, 148, 172);
pub const ORANGE: Rgb = rgb(252, 108, 28);
pub const GOLD: Rgb = rgb(252, 206, 68);
pub const CYAN: Rgb = rgb(88, 214, 246);
pub const CORAL: Rgb = rgb(255, 92, 114);
pub const MINT: Rgb = rgb(124, 224, 148);
const WHITE: Rgb = rgb(255, 255, 255);

const ZONES: [(f64, Rgb, &str); 6] = [
    (0.60, rgb(132, 146, 168), "Z1 REC"),
    (0.76, rgb(62, 156, 246), "Z2 END"),
    (0.90, rgb(70, 206, 106), "Z3 TMP"),
    (1.05, rgb(248, 206, 56), "Z4 THR"),
    (1.19, rgb(252, 132, 40), "Z5 VO2"),
    (9.00, rgb(240, 64, 72), "Z6 ANA"),
];
const GRADES: [(f64, Rgb); 6] = [
    (-0.02, rgb(62, 168, 238)),
    (0.01, rgb(72, 196, 110)),
    (0.03, rgb(170, 208, 62)),
    (0.05, rgb(246, 204, 52)),
    (0.07, rgb(250, 134, 38)),
    (9.00, rgb(238, 62, 68)),
];

fn hd_digit_wide(c: char) -> Option<[&'static str; 3]> {
    Some(match c {
        '0' => ["▄▀▀▄", "█  █", "▀▄▄▀"],
        '1' => [" ▄█ ", "  █ ", " ▄█▄"],
        '2' => ["▀▀▀█", "▄▀▀▀", "█▄▄▄"],
        '3' => ["▀▀▀█", " ▀▀█", "▄▄▄█"],
        '4' => ["█  █", "▀▀▀▀", "   █"],
        '5' => ["█▀▀▀", "▀▀▀▄", "▄▄▄█"],
        '6' => ["█▀▀▀", "█▀▀▄", "▀▄▄▀"],
        '7' => ["▀▀▀█", "  █ ", " █  "],
        '8' => ["▄▀▀▄", "▄▀▀▄", "▀▄▄▀"],
        '9' => ["▄▀▀▄", "▀▄▄█", "▄▄▄▀"],
        '-' => ["    ", "▀▀▀▀", "    "],
        _ => return None,
    })
}

fn hd_digit_narrow(c: char) -> Option<[&'static str; 3]> {
    Some(match c {
        '0' => ["▄▀▄", "█ █", "▀▄▀"],
        '1' => ["▄█ ", " █ ", "▄█▄"],
        '2' => ["▀▀█", "▄▀▀", "█▄▄"],
        '3' => ["▀▀█", " ▀█", "▄▄█"],
        '4' => ["█ █", "▀▀█", "  █"],
        '5' => ["█▀▀", "▀▀▄", "▄▄█"],
        '6' => ["█▀▀", "█▀▄", "▀▄▀"],
        '7' => ["▀▀█", " █ ", " █ "],
        '8' => ["▄▀▄", "▄▀▄", "▀▄▀"],
        '9' => ["▄▀▄", "▀▄█", "▄▄▀"],
        '-' => ["   ", "▀▀▀", "   "],
        _ => return None,
    })
}

fn ascii_digit(c: char) -> Option<[&'static str; 3]> {
    Some(match c {
        '0' => [" __ ", "|  |", "|__|"],
        '1' => ["  . ", " /| ", "  | "],
        '2' => [" __ ", " __|", "|__ "],
        '3' => [" __ ", " __|", " __|"],
        '4' => ["    ", "|__|", "   |"],
        '5' => [" __ ", "|__ ", " __|"],
        '6' => [" __ ", "|__ ", "|__|"],
        '7' => [" __ ", "   /", "  / "],
        '8' => [" __ ", "|__|", "|__|"],
        '9' => [" __ ", "|__|", " __|"],
        '-' => ["    ", " __ ", "    "],
        _ => return None,
    })
}

/// Deterministic virtual pacer cyclists spaced around the course (name, offset m, speed m/s, jersey).
const PACERS: [(&str, f64, f64, Rgb); 5] = [
    ("Tanner", 475.0, 3.0, rgb(56, 178, 248)),
    ("C. Pace", 1180.0, 5.2, rgb(238, 76, 152)),
    ("M. Tempo", 2420.0, 6.4, rgb(66, 214, 152)),
    ("K. Climb", 3850.0, 4.6, rgb(176, 118, 250)),
    ("J. Sprint", 5100.0, 8.2, rgb(248, 198, 54)),
];

const BLOCKS: [char; 9] = [' ', '▁', '▂', '▃', '▄', '▅', '▆', '▇', '█'];
/// 2x2 sub-pixel quadrant blocks (bit0=TL, bit1=TR, bit2=BL, bit3=BR).
const QUADRANTS: [char; 16] = [' ', '▘', '▝', '▀', '▖', '▌', '▞', '▛', '▗', '▚', '▐', '▜', '▄', '▙', '▟', '█'];

fn pick_zone(ratio: f64) -> (Rgb, &'static str) {
    for (limit, color, tag) in ZONES {
        if ratio < limit {
            return (color, tag);
        }
    }
    (ZONES[5].1, ZONES[5].2)
}

fn pick_grade(value: f64) -> Rgb {
    for (limit, color) in GRADES {
        if value < limit {
            return color;
        }
    }
    GRADES[5].1
}

fn val(number: Option<f64>) -> String {
    match number {
        None => "--".into(),
        Some(v) => round_i(v).to_string(),
    }
}

/// Draw a sculpted rear-view pixel-art road cyclist at any perspective scale.
/// `_is_bright`: whether dark text reads better than light text on this colour.
fn is_bright(c: Rgb) -> bool {
    (c.0 as i64 * 299 + c.1 as i64 * 587 + c.2 as i64 * 114) > 155000
}

/// Pixels a point *up* rows above the road moves aside when its rider leans, in radians, to the right.
pub fn lean_shift(lean: f64, up: i64) -> i64 {
    round_i(lean.tan() * up as f64)
}

#[allow(clippy::too_many_arguments)]
fn draw_pixel_cyclist(pb: &mut PixelBuffer, cx: f64, base_y: f64, scale: f64, jersey: Rgb, phase: i64, blink: bool, sway: i64, lean: f64) {
    let cx = round_i(cx) + sway;
    let base_y = round_i(base_y);
    let (cxf, byf) = (cx as f64, base_y as f64);
    if scale < 0.16 {
        // Distant rider silhouette: crisp helmet + jersey dot + rear wheel.
        pb.set_px(cx, base_y, rgb(28, 30, 38));
        pb.set_px(cx, base_y - 1, jersey);
        pb.set_px(cx, base_y - 2, rgb(236, 240, 248));
        return;
    }
    if scale < 0.55 {
        // Mid-distance pacer cyclist (roughly 5x7 pixels).
        pb.fill_ellipse(cxf, byf + 0.3, 2.2 * scale / 0.4, 0.8, rgb(14, 16, 22), 0.5);
        let h = 4i64.max(round_i(scale * 16.0));
        let w = 1i64.max(round_i(scale * 5.0));
        for dy in 0..2i64.max(idiv(h, 3)) {
            pb.set_px(cx, base_y - dy, rgb(20, 22, 28));
            if w >= 2 && dy == 1 {
                pb.set_px(cx - 1, base_y - dy, rgb(226, 178, 146));
                pb.set_px(cx + 1, base_y - dy, rgb(226, 178, 146));
            }
        }
        let torso_bot = base_y - 2i64.max(idiv(h, 3));
        let torso_top = base_y - trunc_i(h as f64 * 0.78);
        for py in torso_top..=torso_bot {
            for dx in -w..=w {
                pb.set_px(cx + dx, py, if dx == 0 { mix(jersey, WHITE, 0.25) } else { jersey });
            }
        }
        let hw = 0i64.max(w - 1);
        for dx in -hw..=hw {
            pb.set_px(cx + dx, torso_top - 1, rgb(238, 242, 250));
        }
        return;
    }
    // Full-scale hero rear-view road cyclist (~11x18 pixels).
    let (skin_lit, skin_dark) = (rgb(242, 198, 164), rgb(206, 158, 126));
    let (carbon, tire) = (rgb(32, 36, 48), rgb(14, 16, 22));
    let even = imod(phase, 2) == 0;
    let rim = if even { rgb(188, 198, 218) } else { rgb(112, 122, 142) };

    pb.fill_ellipse(cxf, byf + 0.4, 5.8, 1.8, rgb(10, 12, 18), 0.62); // cast shadow
    // The whole bike and rider tip over the wheel's contact with the road.
    let mut dot = |x: i64, y: i64, v: Rgb| pb.set_px(x + lean_shift(lean, base_y - y), y, v);

    // Rear carbon wheel, spinning rim highlight, seatstays and the blinking tail-light.
    for dy in 0..7 {
        let py = base_y - dy;
        let lit_rim = (matches!(dy, 1 | 4) && even) || (matches!(dy, 2 | 5) && imod(phase, 2) == 1);
        dot(cx, py, if lit_rim { rim } else { tire });
        if (2..=4).contains(&dy) {
            dot(cx - 1, py, carbon);
            dot(cx + 1, py, carbon);
        }
    }
    dot(cx - 1, base_y - 5, rgb(72, 80, 98));
    dot(cx + 1, base_y - 5, rgb(72, 80, 98));
    if blink {
        dot(cx, base_y - 6, rgb(255, 86, 86));
    } else {
        dot(cx, base_y - 6, rgb(140, 28, 36));
    }

    // 4-phase cadence legs and white road shoes.
    for (side, off) in [(-1i64, [0, -1, -2, -1][phase as usize]), (1, [-2, -1, 0, -1][phase as usize])] {
        let skin = if side < 0 { skin_lit } else { skin_dark };
        dot(cx + side * 2, base_y - 6 + idiv(off, 2), skin);
        let knee_y = base_y - 4 + off;
        dot(cx + side * 2, knee_y, skin);
        dot(cx + side * 2, knee_y + 1, skin_dark);
        dot(cx + side * 2, knee_y + 2, rgb(244, 248, 255));
        if off == 0 {
            dot(cx + side * 3, knee_y + 2, rgb(206, 214, 230));
        }
    }

    // Upper body (saddle, bib shorts, jersey, drop bars, arms, helmet) from `_HERO_ART`.
    let pal = |ch: u8| -> Rgb {
        match ch {
            b'T' => rgb(246, 249, 255),
            b'M' => rgb(218, 226, 240),
            b'V' => rgb(78, 90, 114),
            b'H' => mix(jersey, rgb(255, 232, 198), 0.42),
            b'J' => jersey,
            b'D' => mix(jersey, rgb(40, 12, 6), 0.35),
            b'E' => mix(jersey, rgb(20, 6, 4), 0.58),
            b'N' => rgb(28, 36, 54),
            b'W' => rgb(242, 246, 255),
            b'B' => rgb(28, 38, 62),
            b'L' => skin_lit,
            b'S' => skin_dark,
            b'b' => rgb(24, 28, 38),
            b'h' => rgb(50, 56, 74),
            b'g' => rgb(76, 86, 108),
            b'f' => rgb(44, 50, 64),
            _ => rgb(34, 38, 48), // 'k': gloves
        }
    };
    for (row_i, line) in HERO_ART.iter().enumerate() {
        let py = base_y - 17 + row_i as i64;
        for (col_i, &ch) in line.as_bytes().iter().enumerate() {
            if ch != b' ' {
                dot(cx - 5 + col_i as i64, py, pal(ch));
            }
        }
    }
}

/// Upper-body rear view of the hero rider: 11 columns (dx -5..=5), rows dy -17..=-7.
const HERO_ART: [&str; 11] = [
    "    TTT    ", // -17 helmet crown
    "   MTTTM   ", // -16 helmet shell
    "   MVMVM   ", // -15 helmet vents
    "   DHNJD   ", // -14 jersey collar
    " DDHHJJJDD ", // -13 shoulders
    " LDBWWWBDS ", // -12 WorldTour stripe and arms
    "gLDHHJJJDSg", // -11 drop bars, arms and jersey
    "fk DEJED kf", // -10 gloves and rear pockets
    "   bhhhb   ", // -9 aero bib shorts
    "   bhhhb   ", // -8 aero bib shorts
    "   bbhbb   ", // -7 saddle and upper thighs
];

/// A 3D overhead gantry with an optional translucent laser curtain. Returns the banner placement.
#[allow(clippy::too_many_arguments)]
fn draw_hd_arch(
    pb: &mut PixelBuffer,
    top_row: i64,
    left_x: f64,
    right_x: f64,
    base_y: i64,
    tall: i64,
    label: &str,
    accent: Rgb,
    laser: bool,
) -> Option<(i64, i64, i64, String, Rgb)> {
    let lx = round_i(left_x).max(0);
    let rx = (pb.w - 1).min(round_i(right_x));
    if rx - lx < 6 {
        return None;
    }
    let bar_y = 2i64.max(base_y - tall);
    let pillar_w = 1i64.max(2i64.min(idiv(rx - lx, 16)));
    let pillar_col = if laser { mix(accent, WHITE, 0.3) } else { rgb(72, 82, 102) };
    let pillar_dark = if laser { mix(accent, PANEL, 0.55) } else { rgb(42, 48, 62) };
    if laser {
        let curtain_h = (base_y - bar_y).min(3i64.max(trunc_i(tall as f64 * 0.52)));
        for dy in 2..curtain_h {
            let fade = (1.0 - dy as f64 / 1i64.max(curtain_h) as f64) * 0.36;
            let py = bar_y + dy;
            for px in lx + pillar_w..rx - pillar_w + 1 {
                let stripe = if imod(px, 3) == 0 { 1.25 } else { 0.72 };
                pb.blend_px(px, py, accent, fmin(0.55, fade * stripe));
            }
        }
    }
    for py in bar_y..pb.h.min(base_y + 1) {
        for dx in 0..pillar_w {
            pb.set_px(lx + dx, py, if dx == 0 { pillar_col } else { pillar_dark });
            pb.set_px(rx - dx, py, if dx == 0 { pillar_col } else { pillar_dark });
        }
    }
    for py in bar_y..pb.h.min(bar_y + 2) {
        let col = if py == bar_y { accent } else { mix(accent, PANEL, 0.25) };
        for px in lx..=rx {
            pb.set_px(px, py, col);
        }
    }
    Some((lx, rx, top_row + idiv(bar_y, 2), label.to_string(), accent))
}

/// `pb.px[y][x] = v` including Python's negative row index.
fn put_py(pb: &mut PixelBuffer, x: i64, y: i64, v: Rgb) {
    let y = if y < 0 { y + pb.h } else { y };
    pb.put(x, y, v);
}

fn draw_alpine_horizon(pb: &mut PixelBuffer, hy: i64, pan: f64, geo: &Geometry, d: f64) {
    let period = geo.period;
    let w = pb.w;
    let sunlight = |px: i64| ((px as f64 + pan - w as f64 * 0.6) * TAU / period).sin();
    // A slope facing the sun gets more light. Round the transition on broad, shallow hills.
    let light = |px: i64, slope: f64| {
        let sun = sunlight(px);
        (0.5 + 0.5 * (slope * 6.0 * sun).tanh()).clamp(0.0, 1.0)
    };
    let hyf = hy as f64;
    // Three overlapping ranges share the same compass bearings. Fold each face along a
    // sloping ridge so its light follows the rock all the way down from the summit.
    for px in 0..w {
        let turn = (px as f64 + pan) / period;
        let u = turn * TAU;
        let wave = |n: f64| (n * u).sin();
        let peaks = turn * 12.0 + 0.21 * wave(3.0) + 0.08 * wave(7.0);
        let side = peaks - peaks.round();
        let summit = 0.55 + 0.12 * wave(2.0) + 0.075 * wave(5.0) + 0.04 * wave(9.0);
        let crags = 0.026 * wave(37.0) + 0.012 * wave(71.0) + 0.005 * wave(159.0);
        let skyline = summit - 0.63 * side.abs() + crags;
        let snow = 0.45 + 0.035 * wave(31.0) + 0.021 * wave(85.0) + 0.009 * wave(193.0);
        let foothills = 0.225 + 0.065 * wave(6.0) + 0.04 * wave(11.0) + 0.02 * wave(19.0) + crags * 0.35;
        let sun = sunlight(px);
        let face = |a, b| [mix(a, b, 0.5 + 0.44 * sun), mix(a, b, 0.5 - 0.44 * sun)];
        let ice = face(rgb(177, 203, 236), rgb(250, 253, 255));
        let granite = face(rgb(90, 114, 162), rgb(155, 177, 208));
        let fold = side - crags * 0.7;
        let tilt = 0.38 + 0.21 * wave(4.0);
        let high = round_i(hyf * skyline.max(foothills)).min(hy - 1);
        for row in 0..high {
            let elevation = row as f64 / hyf;
            let tone = if elevation < foothills {
                mix(rgb(104, 151, 158), rgb(73, 114, 143), elevation * 2.0)
            } else {
                let depth = summit - elevation;
                let shadow = usize::from(fold + tilt * depth > 0.0);
                let rock = if elevation > snow { ice[shadow] } else { granite[shadow] };
                mix(rock, SKY_HORIZON, (0.55 - elevation).clamp(0.0, 0.5))
            };
            pb.put(px, hy - 1 - row, tone);
        }
    }
    let mut near_h = Vec::with_capacity(w as usize);
    for px in 0..w {
        let u = (px as f64 + pan + d * 0.032) * TAU / period;
        let h = hyf * (0.12 + 0.13 * (3.0 * u + 0.4).sin() + 0.07 * (7.0 * u + 2.0).sin() + 0.03 * (14.0 * u).cos());
        near_h.push(fmax(1.0, fmin(hyf * 0.42, h)));
    }
    for px in 0..w {
        let tall = trunc_i(near_h[px as usize]);
        let slope = (near_h[(w - 1).min(px + 1) as usize] - near_h[0i64.max(px - 1) as usize]) * 0.5;
        let sun = light(px, slope);
        let top_c = mix(rgb(42, 100, 70), rgb(66, 140, 84), sun);
        let bot_c = mix(rgb(76, 136, 98), rgb(104, 166, 112), sun);
        for dy in 0..tall {
            let py = hy - tall + dy;
            put_py(pb, px, py, mix(top_c, bot_c, dy as f64 / 1i64.max(tall) as f64));
        }
        let round = (px as f64 + pan) * TAU / period;
        let wave = 0.5 + 0.35 * (90.0 * round).sin() + 0.25 * (227.0 * round + 1.4).sin();
        let tree_h = 1 + trunc_i(wave * hyf * 0.036);
        for dy in 0..tree_h {
            let py = hy - 1 - dy;
            if py >= 0 {
                pb.put(px, py, if dy == 0 { rgb(34, 88, 54) } else if dy == 1 { rgb(46, 108, 64) } else { rgb(58, 126, 74) });
            }
        }
    }
}

enum Sprite<'a> {
    Scene(Scene<'a>),
    Tree { side: i64, is_oak: bool, offset: f64, seed: i64 },
    Post(i64),
    Pacer { name: &'static str, jersey: Rgb, lane: f64 },
    Arch { label: String, col: Rgb, laser: bool },
}

enum Overlay {
    Arch { lx: i64, rx: i64, row_y: i64, label: String, accent: Rgb },
    Pacer { tx: i64, ty: i64, tag: String, jersey: Rgb },
}

/// Render the full 2x-resolution true-color pixel world into the canvas and return the PixelBuffer.
#[allow(clippy::too_many_arguments)]
pub fn render_world_hd(
    c: &mut Canvas,
    top: i64,
    h: i64,
    route: &Route,
    ride: &Ride,
    paused: bool,
    step: Option<&StepView>,
    workout: Option<&Workout>,
    ftp: Option<f64>,
) -> PixelBuffer {
    render_scene(c, top, h, route, ride, paused, step, workout, ftp, None).0
}

/// The rider on the page: where the wheels meet the road, and the lean into a bend in radians to the right.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Rider {
    pub x: f64,
    /// Where that would be on a straight road.
    pub straight: f64,
    pub lean: f64,
}

/// Rows from the bottom of the landscape up to the rider's wheels.
pub const RIDER_ROWS: i64 = 6;

/// The rider keeps to the right-hand lane of a road, and inside a ground plan to its own line, wherever the bend
/// has carried that on the screen.
fn place_rider(route: &Route, ride: &Ride, view: &RoadView, geo: &Geometry, row: i64) -> Rider {
    let ahead = view.depths[(view.height - 1 - row).clamp(0, view.depths.len() as i64 - 1) as usize];
    let t = NEAR / (NEAR + ahead);
    let (mut lane, mut width) = (1.0, 1.0);
    if let Some(scenery) = route.scenery.as_ref() {
        if let Some(plan) = scenery.plan.as_ref() {
            let at = plan.station(ride.distance, route.length);
            let outside = fmax(0.0, fmin(plan.start - at, at + route.length - plan.end));
            lane = fmin(1.0, outside / 40.0);
        }
        // Where the road widens or narrows the rider eases across.
        let around = (-6..=6).map(|n| road_width(scenery.at(ride.distance + ahead + n as f64 * 2.0).road));
        width = around.sum::<f64>() / 13.0;
    }
    // Half as much again as a real bike would lean, to show at this size.
    let lean = (1.5 * ride.speed * ride.speed * geo.bend / 9.81).atan().clamp(-0.35, 0.35);
    let aside = lane * 0.3 * width * geo.half(t);
    Rider { x: geo.middle(t) + aside, straight: geo.wf * 0.5 + aside, lean }
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn render_scene(
    c: &mut Canvas,
    top: i64,
    h: i64,
    route: &Route,
    ride: &Ride,
    paused: bool,
    step: Option<&StepView>,
    workout: Option<&Workout>,
    ftp: Option<f64>,
    gui_detail: Option<i64>,
) -> (PixelBuffer, Rider) {
    let w = c.w;
    let wf = w as f64;
    let mut pb = PixelBuffer::new(w, h);
    let ph = pb.h;
    // The window draws its cyclist and controls in larger pixels over the detailed landscape.
    let detail = gui_detail.unwrap_or(1);
    let scale = detail as f64;
    let d = ride.distance;
    let pos = route.at(d);
    let grade = pos.grade;
    let road_view = RoadView::new(route, d, ph);

    let geo = Geometry::new(route, d, wf);

    // On a descent the far landscape stays visible above the falling road.
    let hy = road_view.top.min(round_i(road_view.level));
    let ground_h = ph - hy;
    let period = geo.period;
    let pan = geo.head / TAU * period;

    // Sun and clouds turn with the horizon. What is behind the camera lies beyond the edges of the page.
    let behind = (period - wf) / 2.0;
    let sun_x = round_i(fmod_py(wf * 0.60 - pan + behind, period) - behind);
    let sun_y = 4i64.max((hy - 5).min(round_i(hy as f64 * 0.44)));

    // 1. Sky gradient + sun bloom + solar disc.
    for py in 0..hy {
        let t = py as f64 / 1i64.max(hy - 1) as f64;
        let base_sky = if t < 0.5 { mix(SKY_ZENITH, SKY_MID, t * 2.0) } else { mix(SKY_MID, SKY_HORIZON, (t - 0.5) * 2.0) };
        let dy_sun = (py - sun_y) as f64 / scale;
        let dy2 = dy_sun * dy_sun;
        for px in 0..w {
            let dx_sun = (px - sun_x) as f64 * 0.72 / scale;
            let d2 = dx_sun * dx_sun + dy2;
            let col = if d2 < 260.0 {
                let glow = fmax(0.0, 1.0 - d2.sqrt() / 16.0);
                mix(base_sky, SUN_GLOW, (glow * glow) * 0.65)
            } else {
                base_sky
            };
            pb.put(px, py, col);
        }
    }
    pb.fill_ellipse(sun_x as f64, sun_y as f64, 3.6 * scale, 3.0 * scale, SUN_GLOW, 0.78);
    pb.fill_ellipse(sun_x as f64, sun_y as f64, 2.2 * scale, 1.9 * scale, SUN_CORE, 0.96);

    // 2. Painted cumulus clouds.
    for k in 0..5i64 {
        let drift = ((37 * k) as f64 + ride.elapsed * 0.35 + 20.0) * scale;
        let cx = fmod_py(period * k as f64 / 5.0 + drift - pan, period) - 20.0 * scale;
        if -18.0 * scale < cx && cx < wf + 18.0 * scale {
            let cy = 3i64.max((hy / detail - 6).min(3 + imod(k * 3, 4i64.max(hy / detail - 9)))) as f64 * scale;
            let sz = (1.0 + (k % 2) as f64 * 0.35) * scale;
            pb.fill_ellipse(cx, cy + 1.4 * sz, 6.2 * sz, 1.8 * sz, rgb(194, 214, 238), 0.72);
            pb.fill_ellipse(cx - 2.8 * sz, cy + 0.4 * sz, 3.6 * sz, 1.8 * sz, rgb(242, 248, 255), 0.88);
            pb.fill_ellipse(cx + 2.6 * sz, cy + 0.5 * sz, 3.4 * sz, 1.7 * sz, rgb(242, 248, 255), 0.88);
            pb.fill_ellipse(cx, cy - 0.4 * sz, 4.4 * sz, 2.2 * sz, rgb(254, 254, 252), 0.94);
        }
    }

    let mut world = if route.scenery.is_some() { Some(World::new(&pb, &road_view, route, d, ride.elapsed, geo.clone(), sun_x as f64)) } else { None };
    if let Some(world) = world.as_ref() {
        world.backdrop(&mut pb, hy, pan, period);
        if road_view.top > hy {
            world.valley(&mut pb, hy, road_view.top, pan, period);
        }
        world.ground(&mut pb);
    } else {
        draw_alpine_horizon(&mut pb, hy, pan, &geo, d);
        if road_view.top > hy {
            // Layers of distant cover give the descending road a valley to drop into.
            let valley_h = road_view.top - hy;
            for x in 0..w {
                let u = (x as f64 + pan) * TAU / period;
                let ridge = hy + round_i(valley_h as f64 * (0.44 + 0.18 * (4.0 * u).sin() + 0.08 * (9.0 * u).sin()));
                for y in hy..road_view.top {
                    let haze = 0.64 - 0.22 * (y - hy) as f64 / valley_h as f64;
                    pb.put(x, y, mix(if y < ridge { rgb(64, 105, 56) } else { rgb(85, 142, 76) }, SKY_HORIZON, haze));
                }
            }
        }
        let turn = crate::view::smooth((geo.turn(60.0).abs() - 0.12) / 0.16);
        let mut beyond = road_view.far;
        for (py, t, z_ahead) in road_view.rows() {
            let span = (beyond - z_ahead).max(0.001);
            beyond = z_ahead;
            let z = d + z_ahead;
            let mid = geo.middle(t);
            let wide = geo.half(t);
            let stripe = dash(z, span, 4.0, 8.0);
            let fog = haze(t) / 8.0;
            let grass_base = mix(rgb(54, 134, 60), rgb(68, 152, 72), dash(z, span, 7.5, 15.0));
            let grass = mix(grass_base, rgb(140, 182, 146), fog);
            let road_base = mix(rgb(50, 54, 66), rgb(44, 48, 58), stripe);
            let road = mix(road_base, rgb(124, 134, 154), fog);
            let wheel_track = mix(road, mix(rgb(38, 42, 52), rgb(124, 134, 154), fog), contrast(wide * 0.16));
            let edge_line = mix(rgb(238, 242, 248), rgb(156, 168, 184), fog);
            let curb_a = mix(rgb(112, 110, 102), rgb(206, 56, 52), turn);
            let curb_b = mix(rgb(126, 122, 112), rgb(242, 240, 234), turn);
            let curb = mix(mix(curb_b, curb_a, stripe), rgb(138, 154, 148), fog);
            let center_dash = mix(GOLD, rgb(186, 182, 162), fog);
            let edge_w = 0.8 + t * 0.8;
            let curb_w = 0.8 + t * 1.4;
            let dash_w = 0.45 + t * 0.75;
            let flower = contrast(0.35 / span);
            let tuft = contrast(0.7 / span);
            let (gz, gz_prev) = (trunc_i(z * 1.4), trunc_i((z - 0.35) * 1.4));
            let inv_t = 0.75 / fmax(0.12, t);
            for px in 0..w {
                let dist_c = (px as f64 + 0.5 - mid).abs();
                let col = if dist_c < wide {
                    if (dist_c - wide * 0.44).abs() < wide * 0.14 { wheel_track } else { road }
                } else if tuft > 0.0 {
                    let hval = hash2(trunc_i((px as f64 - mid) * inv_t), gz);
                    if imod(hval, 131) == 0 && gz_prev != gz {
                        mix(grass, if hval & 1 != 0 { rgb(250, 236, 142) } else { rgb(240, 246, 255) }, flower)
                    } else if imod(hval, 19) == 0 {
                        mix(grass, rgb(96, 182, 92), 0.32 * tuft)
                    } else {
                        grass
                    }
                } else {
                    grass
                };
                pb.put(px, py, col);
            }
            let left = mid - wide;
            let right = mid + wide;
            pb.stroke(py, left - curb_w, left, curb, contrast(wide * 0.1));
            pb.stroke(py, right, right + curb_w, curb, contrast(wide * 0.1));
            pb.stroke(py, left - 0.35, left + edge_w, edge_line, 1.0);
            pb.stroke(py, right - edge_w, right + 0.35, edge_line, 1.0);
            pb.stroke(py, mid - dash_w, mid + dash_w, center_dash, stripe);
        }
    }

    let horizon = road_view.far;

    // 5. Collect and depth-sort all 3D world sprites.
    let mut sprites: Vec<(f64, Sprite)> = Vec::new();
    if let Some(world) = world.as_ref() {
        sprites.extend(world.sprites().into_iter().map(|(a, s)| (a, Sprite::Scene(s))));
    } else {
        let spacing = 14i64;
        let mut n = trunc_i((d + horizon) / spacing as f64);
        let stop = floordiv_py(d - TREE_BACK, spacing as f64) as i64;
        while n > stop {
            let ahead = (n * spacing) as f64 - d;
            let seed = hash2(n, 7);
            n -= 1;
            // Trees stay until the camera has all but passed them.
            if ahead <= -TREE_BACK {
                continue;
            }
            if imod(seed, 5) == 0 {
                if imod(seed, 15) == 0 {
                    sprites.push((ahead, Sprite::Post(if seed & 16 != 0 { 1 } else { -1 })));
                }
                continue;
            }
            let side = if seed & 64 != 0 { 1 } else { -1 };
            let offset = 3.5 + imod(seed, 4) as f64 * 4.5;
            sprites.push((ahead, Sprite::Tree { side, is_oak: imod(seed, 3) == 0, offset, seed }));
        }
    }

    // Virtual pacer cyclists riding ahead on the road.
    for (idx, (name, start_off, pspeed, jersey)) in PACERS.iter().enumerate() {
        let pdist = fmod_py(start_off + ride.elapsed * pspeed, route.length);
        let ahead = fmod_py(pdist - fmod_py(d, route.length), route.length);
        if 4.5 < ahead && ahead < horizon * 0.92 {
            let lane = if idx % 2 == 0 { -0.34 } else { 0.34 };
            sprites.push((ahead, Sprite::Pacer { name, jersey: *jersey, lane }));
        }
    }

    // Approaching interval laser arch.
    if let (Some(step), Some(workout)) = (step, workout) {
        if let Some(index) = step.index {
            if index + 1 < workout.steps.len() {
                let nxt = &workout.steps[index + 1];
                let est_speed = fmax(ride.speed, 5.5);
                let arch_ahead = step.remaining * est_speed;
                if 3.0 < arch_ahead && arch_ahead < horizon {
                    let nxt_w = nxt.start_watts;
                    let arch_col = match (nxt_w, ftp.filter(|f| *f != 0.0)) {
                        (Some(v), Some(f)) => pick_zone(v / f).0,
                        _ => CYAN,
                    };
                    let label = match nxt_w {
                        Some(v) => format!("{} {}W", upper(&clean(&nxt.label)), round_i(v)),
                        None => upper(&clean(&nxt.label)),
                    };
                    sprites.push((arch_ahead, Sprite::Arch { label, col: arch_col, laser: true }));
                }
            }
        }
    }

    // Lap finish banner arch.
    let lap_line = (d / route.length).ceil() * route.length - d;
    if 3.0 < lap_line && lap_line < horizon {
        sprites.push((lap_line, Sprite::Arch { label: format!("LAP {}", trunc_i(d / route.length) + 2), col: ORANGE, laser: false }));
    }

    // Back to front (largest ahead first); the sort is stable like Python's.
    sprites.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let mut overlays = Vec::new();
    let tree_scale = 5.0 * fmin(wf / 120.0, ph as f64 / 56.0);

    for (ahead, sprite) in &sprites {
        let ahead = *ahead;
        let (t, y) = road_view.project(ahead);
        let base_y = round_i(y);
        pb.clip_bottom = road_view.clip_bottom(ahead);
        let mid = geo.middle(t);
        let wide = geo.half(t);
        match sprite {
            Sprite::Scene(scene) => world.as_mut().unwrap().draw(&mut pb, ahead, scene),
            Sprite::Tree { side, is_oak, offset, seed } => {
                let tx = mid + *side as f64 * (wide + offset * t * 3.0 + 2.5);
                let kind = if *is_oak { TreeKind::Oak } else { TreeKind::Pine };
                draw_tree_faded(&mut pb, tx, y, t * tree_scale, kind, *seed, haze(t), road_view.tree_lit_left(ahead), tree_opacity(ahead));
            }
            Sprite::Post(side) => {
                let px = round_i(mid + *side as f64 * (wide + 2.0 + t * 2.0));
                let post_h = 2i64.max(trunc_i(t * 7.0));
                for dy in 0..post_h {
                    let col = if dy == post_h - 1 && grade >= 0.05 {
                        ORANGE
                    } else if dy == post_h - 1 {
                        rgb(228, 234, 244)
                    } else {
                        rgb(120, 128, 146)
                    };
                    pb.set_px(px, base_y - dy, col);
                }
            }
            Sprite::Pacer { name, jersey, lane } => {
                let rx = match world.as_ref() {
                    Some(world) => world.lane(ahead, t, *lane),
                    None => mid + lane * wide,
                };
                let p_phase = imod(trunc_i(ride.elapsed * 5.2), 4);
                draw_pixel_cyclist(&mut pb, rx, base_y as f64, t * 0.95 * scale, *jersey, p_phase, false, 0, 0.0);
                if 7.0 < ahead && ahead < 52.0 && h >= 15 && base_y < pb.clip_bottom {
                    let tag = format!(" {} +{}m ", name, round_i(ahead));
                    let tag_row = top + 1i64.max(idiv(base_y - 4i64.max(trunc_i(t * 15.0)), 2) - 1);
                    overlays.push(Overlay::Pacer { tx: round_i(rx) - idiv(clen(&tag), 2), ty: tag_row, tag, jersey: *jersey });
                }
            }
            Sprite::Arch { label, col, laser } => {
                let tall = 4i64.max(round_i(t * ph as f64 * 0.72));
                // Inside a ground plan the arch stands over the path the riders keep to.
                let (left, right) = match world.as_ref().filter(|world| world.planned(d + ahead)) {
                    Some(world) => (world.lane(ahead, t, -3.0), world.lane(ahead, t, 3.0)),
                    None => (mid - wide - 1.0, mid + wide + 1.0),
                };
                let info = draw_hd_arch(&mut pb, top, left, right, base_y, tall, label, *col, *laser);
                if let Some((lx, rx, row_y, label, accent)) = info {
                    if base_y - tall < pb.clip_bottom {
                        overlays.push(Overlay::Arch { lx, rx, row_y, label, accent });
                    }
                }
            }
        }
    }

    pb.clip_bottom = ph;

    // 6. Fast-descent speed aero streaks (>= 38 km/h).
    if ride.speed * 3.6 >= 38.0 && !paused {
        for k in 0..4i64 {
            let ly = hy + 3 + k * 2i64.max(idiv(ground_h, 4));
            let lx = 2 + imod(trunc_i(ride.elapsed * 32.0 + (k * 9) as f64), 5i64.max(idiv(w, 6)));
            let rx = w - 6 - imod(trunc_i(ride.elapsed * 32.0 + (k * 7) as f64), 5i64.max(idiv(w, 6)));
            for dx in 0..4i64 {
                let alpha = 0.55 - dx as f64 * 0.12;
                pb.blend_px(lx + dx, ly, rgb(236, 246, 255), alpha);
                pb.blend_px(rx + 3 - dx, ly, rgb(236, 246, 255), alpha);
            }
        }
    }

    let rider = place_rider(route, ride, &road_view, &geo, ph - gui_detail.map_or(2, |d| RIDER_ROWS * d));
    if gui_detail.is_some() {
        return (pb, rider);
    }

    // 7. The hero rear-view cyclist.
    let (mut phase, mut sway) = (0i64, 0i64);
    if let Some(cadence) = ride.cadence.filter(|c| *c != 0.0) {
        if !paused {
            phase = imod(trunc_i(ride.elapsed * cadence / 15.0), 4);
            if grade >= 0.06 && ride.watts.is_some_and(|v| v != 0.0 && v >= 170.0) {
                sway = [-1, 0, 1, 0][phase as usize];
            }
        }
    }
    let blink = !paused && imod(trunc_i(ride.elapsed * 3.5), 2) == 0;
    let hero_scale = if ph >= 24 { 1.0 } else { 0.45 };
    draw_pixel_cyclist(&mut pb, rider.x, (ph - 2) as f64, hero_scale, ORANGE, phase, blink, sway, rider.lean);

    // 8. Blit, then draw crisp floating overlays (arch banners and pacer tags).
    pb.blit(c, top);
    for item in &overlays {
        match item {
            Overlay::Arch { lx, rx, row_y, label, accent } => {
                let span = rx - lx + 1;
                if span >= 6 && top <= *row_y && *row_y < top + h {
                    let inner = span - 2;
                    let banner = if clen(label) + 2 <= inner { format!(" {label} ") } else { center(&pslice(label, inner), inner) };
                    let bright = is_bright(*accent);
                    let fg = if bright { PANEL } else { INK };
                    c.put(lx + 1 + idiv(inner - clen(&banner), 2), *row_y, &banner, Some(fg), Some(*accent), true);
                }
            }
            Overlay::Pacer { tx, ty, tag, jersey } => {
                if top + 1 <= *ty && *ty < top + h - 1 && 2 <= *tx && tx + clen(tag) < w - 2 {
                    c.put(*tx, *ty, tag, Some(INK), Some(mix(PANEL, *jersey, 0.32)), true);
                    c.set(*tx, *ty, Some('▸'), Some(*jersey), Some(mix(PANEL, *jersey, 0.32)));
                }
            }
        }
    }

    // 9. Pause banner.
    if paused {
        let note = pslice("  ┃┃  PAUSED  ─  press space to ride  ", w);
        c.put(idiv(w - clen(&note), 2), top + idiv(h, 2), &note, Some(PANEL), Some(GOLD), true);
    }
    (pb, rider)
}

/// A 2x2 sub-pixel quadrant-block GPS loop.
#[allow(clippy::too_many_arguments)]
fn quadrant_minimap(c: &mut Canvas, x0: i64, y0: i64, mw: i64, mh: i64, route: &Route, ride: &Ride, pos: &Position, bg_fill: Rgb) {
    let (pw_, ph_) = (mw * 2, mh * 2);
    let pts: Vec<Position> = (0..281).map(|i| route.at(route.length * i as f64 / 280.0)).collect();
    let scale = radians(pts[0].lat).cos();
    let xs: Vec<f64> = pts.iter().map(|p| p.lon * scale).collect();
    let ys: Vec<f64> = pts.iter().map(|p| p.lat).collect();
    let fold_min = |v: &[f64]| v.iter().copied().fold(v[0], fmin);
    let fold_max = |v: &[f64]| v.iter().copied().fold(v[0], fmax);
    let (min_x, max_x, min_y, max_y) = (fold_min(&xs), fold_max(&xs), fold_min(&ys), fold_max(&ys));
    let span_x = fmax(max_x - min_x, 1e-9);
    let span_y = fmax(max_y - min_y, 1e-9);
    let fit = fmin((pw_ - 4) as f64 / (span_x * 2.0), (ph_ - 3) as f64 / span_y);
    let (mid_x, mid_y) = ((min_x + max_x) * 0.5, (min_y + max_y) * 0.5);
    let to_px = |px: f64, py: f64| -> (i64, i64) {
        let gx = round_i(pw_ as f64 * 0.5 + (px - mid_x) * 2.0 * fit);
        let gy = round_i(ph_ as f64 * 0.5 - (py - mid_y) * fit);
        (0i64.max((pw_ - 1).min(gx)), 0i64.max((ph_ - 1).min(gy)))
    };
    let mut bits = vec![0usize; (mw * mh).max(0) as usize];
    let mut ridden = vec![false; (mw * mh).max(0) as usize];
    let along_frac = fmod_py(ride.distance, route.length) / route.length;
    let mut plot = |gx: i64, gy: i64, is_ridden: bool| {
        let (cx, cy) = (idiv(gx, 2), idiv(gy, 2));
        let bit = 1usize << ((gy & 1) * 2 + (gx & 1));
        let i = (cy * mw + cx) as usize;
        bits[i] |= bit;
        if is_ridden {
            ridden[i] = true;
        }
    };
    let (mut prev_gx, mut prev_gy) = to_px(xs[0], ys[0]);
    let n = xs.len();
    for idx in 1..n {
        let (gx, gy) = to_px(xs[idx], ys[idx]);
        // A cell is ridden when the first point that reaches it is, at fraction idx / 280.
        let is_ridden = (idx as f64 / (n - 1) as f64) <= along_frac;
        let steps = 1i64.max((gx - prev_gx).abs()).max((gy - prev_gy).abs());
        for s in 0..=steps {
            let ix = prev_gx + round_i(((gx - prev_gx) * s) as f64 / steps as f64);
            let iy = prev_gy + round_i(((gy - prev_gy) * s) as f64 / steps as f64);
            plot(ix, iy, is_ridden);
        }
        prev_gx = gx;
        prev_gy = gy;
    }
    for cy in 0..mh {
        for cx in 0..mw {
            let i = (cy * mw + cx) as usize;
            if bits[i] != 0 {
                let col = if ridden[i] { CYAN } else { rgb(96, 118, 156) };
                c.set(x0 + cx, y0 + cy, Some(QUADRANTS[bits[i]]), Some(col), None);
            }
        }
    }
    let (sx, sy) = to_px(xs[0], ys[0]);
    c.set(x0 + idiv(sx, 2), y0 + idiv(sy, 2), Some('◆'), Some(MINT), None);
    let (rx, ry) = to_px(pos.lon * scale, pos.lat);
    c.set(x0 + idiv(rx, 2), y0 + idiv(ry, 2), Some('●'), Some(ORANGE), Some(mix(bg_fill, ORANGE, 0.28)));
}

/// The glass HUD: power and biometrics, grade and minimap, and the telemetry pill.
#[allow(clippy::too_many_arguments)]
fn hud_hd(
    c: &mut Canvas,
    pb: &mut PixelBuffer,
    top: i64,
    h: i64,
    route: &Route,
    ride: &Ride,
    pos: &Position,
    zone: Rgb,
    zone_tag: &str,
    effort: &str,
    lap: i64,
    target: Option<i64>,
) {
    let w = c.w;
    // 1. Top-left: power and biometrics card.
    let wide_digits = w >= 86;
    let dw = if wide_digits { 4 } else { 3 };
    let watts = match ride.watts {
        None => "---".to_string(),
        Some(v) => format!("{:>3}", round_i(v)),
    };
    let big: Vec<String> = (0..3)
        .map(|j| {
            watts
                .chars()
                .map(|ch| {
                    let glyph = if wide_digits { hd_digit_wide(ch) } else { hd_digit_narrow(ch) };
                    match glyph {
                        Some(g) => g[j].to_string(),
                        None => " ".repeat(dw),
                    }
                })
                .collect::<Vec<_>>()
                .join(" ")
        })
        .collect();
    let big_w = clen(&big[0]);
    let bio_w = 11;
    let card_w = (w - 2).min(big_w + bio_w + 9);
    let tall_card = h >= 12;
    let card_h = if tall_card { 5 } else { 4 };
    c.glass_box(1, top, card_w, card_h, Some(pb), top, PANEL, BORDER, Some(zone), 0.86);
    if !tall_card {
        c.put(2, top + 3, &repeat(" ", 0i64.max(card_w - 2)), None, Some(PANEL), true);
    }
    let hdr = if !zone_tag.is_empty() { format!(" POWER {zone_tag} ") } else { " POWER ".to_string() };
    let bg = c.get_bg(3, top);
    c.put(3, top, &pslice(&hdr, 0i64.max(card_w - 4)), Some(mix(zone, INK, 0.45)), bg, true);

    let digit_fg = mix(zone, WHITE, 0.58);
    let digit_bg = mix(PANEL, zone, 0.14);
    let hr_pulse = if imod(trunc_i(ride.elapsed * 2.0), 2) == 0 { CORAL } else { mix(CORAL, rgb(255, 190, 196), 0.35) };
    let effort_row = pslice(&format!("◆ {effort}"), bio_w);
    let effort_col = if effort.starts_with("ERG") {
        GOLD
    } else if effort == "FREE RIDE" {
        MINT
    } else {
        INK
    };
    let bio_rows = [
        (format!("♥ {:>3} bpm", val(ride.hr)), hr_pulse),
        (format!("↻ {:>3} rpm", val(ride.cadence)), CYAN),
        (effort_row, effort_col),
    ];
    let sep_x = 3 + big_w + 4;
    for j in 0..3 {
        let ry = top + 1 + j as i64;
        c.put(2, ry, &format!(" {} ", big[j]), Some(digit_fg), Some(digit_bg), true);
        if j == 1 {
            let bg = c.get_bg(3 + big_w + 2, ry);
            c.set(3 + big_w + 2, ry, Some('W'), Some(DIM), bg);
        }
        if sep_x < card_w {
            c.set(sep_x, ry, Some('│'), Some(BORDER), None);
            c.put(sep_x + 2, ry, &pslice(&ljust(&bio_rows[j].0, bio_w), bio_w), Some(bio_rows[j].1), None, false);
        }
    }

    if tall_card && card_w >= 26 {
        let by = top + card_h - 1;
        if let (Some(target), Some(watts)) = (target, ride.watts) {
            let diff = round_i(watts - target as f64);
            let (gauge, gcol) = if diff.unsigned_abs() <= 5 {
                (" ━━━●━━━ ON TARGET ".to_string(), MINT)
            } else if diff < 0 {
                (format!(" ◂◂ {diff:+} W  PUSH "), CYAN)
            } else {
                (format!(" EASE  {diff:+} W ▸▸ "), ORANGE)
            };
            let bg = c.get_bg(3, by);
            c.put(3, by, &pslice(&gauge, card_w - 5), Some(gcol), bg, true);
        } else if !zone_tag.is_empty() {
            let mut zx = 3;
            for (_, zc, zt) in ZONES {
                let active = zt == zone_tag;
                let short = pslice(zt, 2);
                let token = if active { format!("[{short}]") } else { format!(" {short} ") };
                if zx + clen(&token) < card_w {
                    let fg = if !active {
                        DIM
                    } else if is_bright(zc) {
                        PANEL
                    } else {
                        INK
                    };
                    let bg = if active { Some(zc) } else { c.get_bg(zx, by) };
                    c.put(zx, by, &token, Some(fg), bg, true);
                }
                zx += clen(&token);
            }
        }
    }

    // 2. Top-right: grade and minimap card.
    let steep = pick_grade(pos.grade);
    let slope_icon = if pos.grade >= 0.015 {
        "↗"
    } else if pos.grade <= -0.015 {
        "↘"
    } else {
        "→"
    };
    let show_map = w >= 96 && h >= 17;
    let rw = if show_map { 23 } else { 16 };
    let rx = w - rw - 1;
    if rx > 1 + card_w + 1 {
        let rh = if show_map { 10 } else { 4 };
        c.glass_box(rx, top, rw, rh, Some(pb), top, PANEL, BORDER, Some(steep), 0.86);
        let bg = c.get_bg(rx + 2, top);
        c.put(rx + 2, top, &pslice(&format!(" GRADE  LAP {lap} "), rw - 3), Some(DIM), bg, true);
        let grade_str = format!(" {} {} ", slope_icon, rjust(&percent(pos.grade, true, 1), 5));
        c.put(rx + 2, top + 1, &pslice(&grade_str, rw - 3), Some(steep), Some(mix(PANEL, steep, 0.20)), true);
        if show_map {
            c.put(rx + rw - 7, top + 1, &format!("{:>4.0}m", pos.elevation), Some(DIM), None, false);
            c.put(rx + 1, top + 2, &repeat("─", rw - 2), Some(BORDER), None, false);
            c.put(rx + 3, top + 2, " COURSE ", Some(DIM), None, false);
            quadrant_minimap(c, rx + 1, top + 3, rw - 2, rh - 4, route, ride, pos, PANEL);
        } else {
            c.put(rx + 2, top + 2, &pslice(&format!("{:>4.0} m ASL", pos.elevation), rw - 3), Some(INK), None, false);
        }
    }

    // 3. Top-centre: telemetry pill.
    let pill = format!(" {:>4.1} km/h │ {:>5.2} km │ ▲ {:>3.0} m ", ride.speed * 3.6, ride.distance / 1000.0, ride.gain);
    let avail_left = 1 + card_w + 2;
    let avail_right = if rx > avail_left { rx - 2 } else { w - 2 };
    let avail = avail_right - avail_left;
    let pl = clen(&pill);
    if avail >= pl + 2 {
        let px = avail_left + idiv(avail - pl - 2, 2);
        c.put(px, top, &format!("▕{pill}▏"), Some(INK), Some(PANEL_ALT), true);
        c.set(px, top, Some('╭'), Some(BORDER), Some(PANEL_ALT));
        c.set(px + pl + 1, top, Some('╮'), Some(BORDER), Some(PANEL_ALT));
        c.put(px + 1, top, &format!(" {:>4.1} km/h", ride.speed * 3.6), Some(WHITE), Some(PANEL_ALT), true);
        let up_pos = rfind(&pill, '▲');
        if up_pos >= 0 {
            c.put(px + 1 + up_pos, top, &pslice_from(&pill, up_pos), Some(MINT), Some(PANEL_ALT), true);
        }
    } else if avail >= 18 {
        let compact = format!(" {:>4.1}k │ {:>4.2}km ", ride.speed * 3.6, ride.distance / 1000.0);
        if avail >= clen(&compact) + 2 {
            let px = avail_left + idiv(avail - clen(&compact) - 2, 2);
            c.put(px, top, &format!("│{compact}│"), Some(INK), Some(PANEL_ALT), true);
        }
    }
}

/// 8x-vertical-resolution gradient-filled elevation profile.
fn elevation_chart_hd(c: &mut Canvas, top: i64, rows: i64, values: &[f64], marker: i64, colors: &[Rgb]) {
    let low = values.iter().copied().fold(values[0], fmin);
    let high = values.iter().copied().fold(values[0], fmax);
    let span = if high - low != 0.0 { high - low } else { 1.0 };
    let total_sub = rows * 8;
    for (x, &value) in values.iter().enumerate() {
        let x = x as i64;
        let sub = 1i64.max(total_sub.min(round_i((value - low) / span * total_sub as f64)));
        let ridden = x <= marker;
        let base = if ridden { colors[x as usize] } else { mix(colors[x as usize], PANEL, 0.44) };
        let (full_rows, rem) = (idiv(sub, 8), imod(sub, 8));
        for r in 0..rows {
            let y = top + rows - 1 - r;
            let depth_t = r as f64 / 1i64.max(rows - 1) as f64;
            let fill_col = mix(mix(base, PANEL, 0.32), base, 0.35 + 0.65 * depth_t);
            if x == marker {
                let top_cell = (rows - 1).min(if rem > 0 { full_rows } else { 0i64.max(full_rows - 1) });
                if r == top_cell {
                    c.set(x, y, Some('●'), Some(WHITE), Some(ORANGE));
                } else if r < top_cell {
                    c.set(x, y, Some('│'), Some(WHITE), Some(mix(fill_col, ORANGE, 0.30)));
                } else {
                    c.set(x, y, Some(' '), None, Some(PANEL));
                }
            } else if r < full_rows {
                c.set(x, y, Some(' '), None, Some(fill_col));
            } else if r == full_rows && rem > 0 {
                c.set(x, y, Some(BLOCKS[rem as usize]), Some(mix(fill_col, INK, if ridden { 0.16 } else { 0.04 })), Some(PANEL));
            } else {
                c.set(x, y, Some(' '), None, Some(PANEL));
            }
        }
    }
}

/// 8x-vertical-resolution workout interval chart with ramps and the active block's glow.
fn interval_chart_hd(c: &mut Canvas, top: i64, rows: i64, values: &[i64], marker: i64, colors: &[Rgb], active_range: Option<(i64, i64)>) {
    let peak_i = values.iter().copied().max().unwrap_or(0);
    let peak = if peak_i != 0 { peak_i as f64 } else { 1.0 };
    let total_sub = rows * 8;
    let (a_start, a_end) = active_range.unwrap_or((-1, -1));
    for (x, &value) in values.iter().enumerate() {
        let x = x as i64;
        if value <= 0 {
            for r in 0..rows {
                c.set(x, top + r, Some(' '), None, Some(PANEL));
            }
            if x == marker {
                c.set(x, top + rows - 1, Some('●'), Some(INK), Some(ORANGE));
            }
            continue;
        }
        let sub = 2i64.max(total_sub.min(round_i(value as f64 / peak * total_sub as f64)));
        let (full_rows, rem) = (idiv(sub, 8), imod(sub, 8));
        let ridden = x <= marker;
        let in_active = a_start <= x && x <= a_end;
        let base = if ridden {
            colors[x as usize]
        } else if in_active {
            mix(colors[x as usize], PANEL, 0.18)
        } else {
            mix(colors[x as usize], PANEL, 0.52)
        };
        for r in 0..rows {
            let y = top + rows - 1 - r;
            let depth_t = r as f64 / 1i64.max(rows - 1) as f64;
            let fill_col = mix(mix(base, PANEL, 0.34), base, 0.4 + 0.6 * depth_t);
            if x == marker {
                let top_cell = (rows - 1).min(if rem > 0 { full_rows } else { 0i64.max(full_rows - 1) });
                if r == top_cell {
                    c.set(x, y, Some('●'), Some(WHITE), Some(ORANGE));
                } else if r < top_cell {
                    c.set(x, y, Some('│'), Some(WHITE), Some(mix(fill_col, INK, 0.25)));
                } else {
                    c.set(x, y, Some(' '), None, Some(PANEL));
                }
            } else if r < full_rows {
                c.set(x, y, Some(' '), None, Some(fill_col));
            } else if r == full_rows && rem > 0 {
                let lift = if ridden || in_active { 0.22 } else { 0.05 };
                c.set(x, y, Some(BLOCKS[rem as usize]), Some(mix(fill_col, INK, lift)), Some(PANEL));
            } else {
                c.set(x, y, Some(' '), None, Some(PANEL));
            }
        }
    }
}

fn ascii_cover(class: &str) -> char {
    match class {
        "field" => '/',
        "grass" => '.',
        "woods" => '^',
        "water" => '~',
        "shops" => '=',
        "campus" => '.',
        "town" => '_',
        _ => '.',
    }
}

fn ascii_landmark(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "house" | "farmhouse" => "/^\\",
        "barn" => "/#\\",
        "pole_barn" => "[__]",
        "grain_bin" => "(#)",
        "silo" => "|#|",
        "grain_elevator" => "|#|#|",
        "church" => "+^",
        "school" => "[S]",
        "store" => "[_]",
        "hall" | "apartment" => "[#]",
        "courthouse" => "_(_)_",
        "water_tower" => "(O)",
        "cell_tower" => "|",
        "turbine" => "\\|/",
        "restaurant" => "=[#]=",
        "gas_station" => "[G]",
        "theatre" => "[T]",
        "stadium" => "[===]",
        "tower" => "/^\\",
        _ => return None,
    })
}

/// The pure-ASCII layout for NO_COLOR or dumb terminals.
#[allow(clippy::too_many_arguments)]
fn render_ascii_fallback(
    route: &Route,
    ride: &Ride,
    workout: Option<&Workout>,
    mode: &str,
    paused: bool,
    w: i64,
    height: i64,
    target: Option<i64>,
) -> String {
    let pos = route.at(ride.distance);
    let lap = trunc_i(ride.distance / route.length) + 1;
    let step = workout.map(|wk| wk.at(ride.elapsed));
    let state = if paused { "PAUSED".to_string() } else { upper(&clean(mode)) };
    let timer = clock(ride.elapsed);
    let controls = "[space] pause/resume   [q] save for later   [f] finish";

    let chart = if height < 22 {
        2
    } else if height < 32 {
        3
    } else if height < 44 {
        4
    } else {
        5
    };
    let bars = if workout.is_some() && height >= 22 { chart } else { 0 };
    let scene = height - 4 - chart - if workout.is_some() { 1 + bars } else { 0 };
    let mut c = Canvas::new(w, height - 1);

    let bar = |c: &mut Canvas, y: i64, left: &str, right: &str| {
        let left = pslice(&clean(left), 0i64.max(w - clen(right) - 1));
        c.put(0, y, &(ljust(&left, w - clen(right)) + right), None, None, false);
    };

    let mut title = format!(" SPINLOCK  |  {}  |  {}  |  LAP {}", state, route.name, lap);
    if let Some(wk) = workout {
        title += &format!("  |  {}", wk.name);
    }
    bar(&mut c, 0, &title, &format!(" {timer} "));

    // A simple perspective ASCII road, horizon and rider.
    let road_view = RoadView::new(route, ride.distance, scene);
    let hy = road_view.top.min(round_i(road_view.level));
    let wf = w as f64;
    let geo = Geometry::new(route, ride.distance, wf);
    if hy > 0 {
        // Never overwrite the title bar on row 0 during a steep climb.
        for x in 0..w {
            c.set(x, hy, Some(if imod(x, 9) < 4 { '~' } else { '-' }), None, None);
        }
    }
    for (y, t, ahead) in road_view.rows() {
        let z = ride.distance + ahead;
        let mid = geo.middle(t);
        let wide = fmax(1.0, t * wf * 0.34);
        let (l, r) = (round_i(mid - wide), round_i(mid + wide));
        c.set(l, 1 + y, Some('/'), None, None);
        c.set(r, 1 + y, Some('\\'), None, None);
        if imod(trunc_i(z / 4.0), 2) == 0 {
            c.set(round_i(mid), 1 + y, Some('|'), None, None);
        }
        if let Some(scenery) = route.scenery.as_ref() {
            let section = scenery.at(z);
            let (ls, rs) = section.sides();
            for (side, cover) in [(-1i64, ls), (1, rs)] {
                let edge = if side == -1 { l } else { r };
                if section.bridge {
                    c.set(edge + side, 1 + y, Some('|'), None, None);
                }
                let texture = ascii_cover(cover);
                let modulus = if cover == "woods" { 7 } else { 11 };
                let mut x = edge + 3 * side;
                let stop = if side == -1 { -1 } else { w };
                while (side > 0 && x < stop) || (side < 0 && x > stop) {
                    if imod(x + trunc_i(z / 3.0), modulus) == 0 {
                        c.set(x, 1 + y, Some(texture), None, None);
                    }
                    x += side;
                }
            }
        }
    }
    if let Some(scenery) = route.scenery.as_ref() {
        let mut marks = scenery.landmarks_ahead(ride.distance, 700.0, 0.0);
        marks.sort_by(|a, b| (-a.0).partial_cmp(&-b.0).unwrap_or(std::cmp::Ordering::Equal));
        for (ahead, mark) in marks {
            let (t, y) = road_view.project(ahead);
            if round_i(y) >= road_view.clip_bottom(ahead) {
                continue;
            }
            let x = round_i(
                geo.middle(t) + wf * mark.side as f64 * (0.34 * t + 0.50 * mark.setback as f64 / (ahead + 10.0)),
            );
            if let Some(glyph) = ascii_landmark(&mark.kind) {
                if mark.side != 0 && mark.setback < 160 {
                    c.put(x - idiv(clen(glyph), 2), 1 + round_i(y), glyph, None, None, false);
                }
            }
        }
    }

    if let (Some(step), Some(wk)) = (step.as_ref(), workout) {
        if let Some(index) = step.index {
            if index + 1 < wk.steps.len() {
                let nxt = &wk.steps[index + 1];
                if step.remaining * fmax(ride.speed, 5.0) < 90.0 {
                    let label = format!(" {} ", upper(&clean(&nxt.label)));
                    c.put(0i64.max(idiv(w, 2) - idiv(clen(&label), 2) - 2), 1 + 1i64.max(hy - 2), &format!("+={label}=+"), None, None, false);
                }
            }
        }
    }

    let rider = ["   .___.   ", "   (=-=)   ", "  ./#::\\.  ", "  (|#::|)  ", "   \\#|:/   ", "   /:::\\   ", "  || * ||  "];
    let place = place_rider(route, ride, &road_view, &geo, scene - 1);
    let (rx, ry) = (round_i(place.x) - idiv(clen(rider[0]), 2), 1 + scene - rider.len() as i64);
    for (j, line) in rider.iter().enumerate() {
        if ry + j as i64 >= 1 {
            c.put(rx, ry + j as i64, line, None, None, false);
        }
    }

    // Compact ASCII HUD.
    let watts = match ride.watts {
        None => "---".to_string(),
        Some(v) => format!("{:>3}", round_i(v)),
    };
    let big: Vec<String> = (0..3)
        .map(|j| watts.chars().map(|ch| ascii_digit(ch).map(|g| g[j].to_string()).unwrap_or("    ".into())).collect::<Vec<_>>().join(" "))
        .collect();
    let effort = match (&step, target) {
        (None, _) => "FREE RIDE".to_string(),
        (Some(_), Some(t)) => format!("ERG {t} W"),
        (Some(_), None) => "SELF-PACED".to_string(),
    };
    c.put(1, 1, ".-- POWER -----------------.", None, None, false);
    for j in 0..3 {
        let side = [format!("<3 {:>3} bpm", val(ride.hr)), format!("() {:>3} rpm", val(ride.cadence)), effort.clone()][j].clone();
        let line = format!("| {} {} | {}|", big[j], if j == 1 { "W" } else { " " }, ljust(&side, 11));
        c.put(1, 2 + j as i64, &pslice(&line, w - 2), None, None, false);
    }
    let on_target = matches!((target, ride.watts), (Some(t), Some(v)) if (v - t as f64).abs() <= 5.0);
    c.put(1, 5, if on_target { "'-- [=== ON TARGET ===] ---'" } else { "'--------------------------'" }, None, None, false);
    c.put(30i64.max(w - 16), 1, &format!(" GRADE {} ", percent(pos.grade, true, 1)), None, None, false);
    c.put(30i64.max(w - 16), 2, &format!(" LAP {}  {:.0}m ", lap, pos.elevation), None, None, false);
    if paused {
        let note = pslice(" || PAUSED - press space to ride ", w);
        c.put(idiv(w - clen(&note), 2), 1 + idiv(scene, 2), &note, None, None, false);
    }

    let mut y = 1 + scene;
    let along = fmod_py(ride.distance, route.length);
    bar(
        &mut c,
        y,
        &format!(" PROFILE  {:.2} / {:.2} km  |  {:.0} m ASL", along / 1000.0, route.length / 1000.0, pos.elevation),
        &format!(" {} ", percent(pos.grade, true, 1)),
    );
    let samples: Vec<f64> = (0..w).map(|i| route.at(route.length * i as f64 / (w - 1) as f64).elevation).collect();
    let lo = samples.iter().copied().fold(samples[0], fmin);
    let hi = samples.iter().copied().fold(samples[0], fmax);
    let sp = if hi - lo != 0.0 { hi - lo } else { 1.0 };
    let m = round_i(along / route.length * (w - 1) as f64);
    for (x, &v) in samples.iter().enumerate() {
        let x = x as i64;
        let lvl = round_i((v - lo) / sp * (chart - 1) as f64);
        for r in 0..=lvl {
            let ch = if x == m && r == lvl {
                '@'
            } else if x == m {
                '|'
            } else if r < lvl {
                ':'
            } else {
                '_'
            };
            c.set(x, y + chart - r, Some(ch), None, None);
        }
    }
    y += 1 + chart;
    if let (Some(step), Some(wk)) = (step.as_ref(), workout) {
        let label = match target {
            None => "SELF-PACED".to_string(),
            Some(t) => format!("{t} W"),
        };
        let num = step.index.map(|i| i + 1).unwrap_or(wk.steps.len());
        bar(
            &mut c,
            y,
            &format!(" BLOCK {}/{}  |  {}  |  {}  |  {} left", num, wk.steps.len(), step.label, label, clock(step.remaining.ceil())),
            "",
        );
        if bars > 0 {
            let vals: Vec<i64> = (0..w).map(|i| wk.watts_at(wk.duration() * i as f64 / w as f64).unwrap_or(0)).collect();
            let pk_i = vals.iter().copied().max().unwrap_or(0);
            let pk = if pk_i != 0 { pk_i as f64 } else { 1.0 };
            let wm = (w - 1).min(trunc_i(ride.elapsed / wk.duration() * w as f64));
            for (x, &v) in vals.iter().enumerate() {
                let x = x as i64;
                let hh = if v > 0 { 1i64.max(round_i(v as f64 / pk * bars as f64)) } else { 0 };
                for r in 0..hh {
                    let ch = if x == wm && r == hh - 1 {
                        '@'
                    } else if r == hh - 1 {
                        '='
                    } else {
                        '|'
                    };
                    c.set(x, y + bars - r, Some(ch), None, None);
                }
            }
        }
        y += 1 + bars;
    }
    bar(&mut c, y, &format!(" {controls}"), "");
    c.text(ColorMode::Plain)
}

/// `render`'s FTP: use the highest workout target, including ramp ends, or 200 W.
pub fn effective_ftp(workout: Option<&Workout>, ftp: Option<f64>) -> Option<f64> {
    let ftp = ftp.filter(|f| *f != 0.0);
    match workout {
        Some(wk) if ftp.is_none() => {
            // The highest target of any step, counting where a ramp ends as well as where it starts.
            let mut peaks = wk.steps.iter().map(|s| fmax(s.start_watts.unwrap_or(0.0), s.end_watts.unwrap_or(0.0)));
            let first = peaks.next().unwrap_or(0.0);
            let best = peaks.fold(first, fmax);
            Some(if best != 0.0 { best } else { 200.0 })
        }
        _ => ftp,
    }
}

/// One frame of the ride screen as terminal text (`screen.render`).
#[allow(clippy::too_many_arguments)]
pub fn render(
    route: &Route,
    ride: &Ride,
    workout: Option<&Workout>,
    mode: &str,
    paused: bool,
    width: i64,
    height: i64,
    color: ColorMode,
    target: Option<i64>,
    ftp: Option<f64>,
) -> String {
    let w = width.saturating_sub(1).clamp(1, 180);
    let pos = route.at(ride.distance);
    let lap = trunc_i(ride.distance / route.length) + 1;
    let step = workout.map(|wk| wk.at(ride.elapsed));
    let ftp = effective_ftp(workout, ftp);
    let (zone, zone_tag) = match (ftp, ride.watts) {
        (Some(f), Some(v)) => pick_zone(v / f),
        (None, Some(v)) => pick_zone(v / 200.0),
        _ => (INK, ""),
    };

    let state = if paused { "PAUSED".to_string() } else { upper(&clean(mode)) };
    let timer = clock(ride.elapsed);
    let controls = "[space] pause/resume   [q] save for later   [f] finish";
    let tl = clen(&timer);

    if height < 17 || w < 57 {
        let mut rows: Vec<(String, Rgb)> = vec![
            (ljust(&pslice(&format!("SPINLOCK  {state}"), 0i64.max(w - tl - 1)), w - tl) + &timer, ORANGE),
            (format!("{}  /  LAP {}", route.name, lap), INK),
            (format!("{} W   {} rpm   {} bpm", val(ride.watts), val(ride.cadence), val(ride.hr)), zone),
            (format!("{:.1} km/h   {:.2} km", ride.speed * 3.6, ride.distance / 1000.0), INK),
            (
                format!("{} grade   {:.0} m up   {:.0} m alt", percent(pos.grade, true, 1), ride.gain, pos.elevation),
                pick_grade(pos.grade),
            ),
        ];
        if let Some(step) = step.as_ref() {
            let effort = match target {
                Some(t) => format!("{t} W"),
                None => "self-paced".into(),
            };
            rows.push((format!("{}  {}  {}", clock(step.remaining.ceil()), effort, step.label), GOLD));
        }
        let keys = if w < 35 { "P pause  Q save  F finish" } else { "[space] pause  [q] save  [f] finish" };
        rows.push((keys.into(), DIM));
        if rows.len() as i64 >= height {
            rows.truncate(height.saturating_sub(2).max(1) as usize);
        }
        let mut c = Canvas::new(w, rows.len() as i64);
        for (y, (text, fg)) in rows.iter().enumerate() {
            c.put(0, y as i64, &pslice(&clean(text), w), Some(*fg), None, false);
        }
        return c.text(color);
    }

    if color == ColorMode::Plain {
        return render_ascii_fallback(route, ride, workout, mode, paused, w, height, target);
    }

    let chart = if height < 22 {
        2
    } else if height < 32 {
        3
    } else if height < 44 {
        4
    } else {
        5
    };
    let bars = if workout.is_some() && height >= 22 { chart } else { 0 };
    let scene = height - 4 - chart - if workout.is_some() { 1 + bars } else { 0 };
    let mut c = Canvas::new(w, 1i64.max(height - 1));

    let bar = |c: &mut Canvas, y: i64, left: &str, right: &str, fg: Rgb, bg: Rgb| {
        let left = pslice(left, 0i64.max(w - clen(right) - 1));
        c.put(0, y, &(ljust(&left, w - clen(right)) + right), Some(fg), Some(bg), true);
    };

    let sep = if w >= 92 { "  │  " } else { " │ " };
    let mut title = format!(" ▸ SPINLOCK{sep}{state}{sep}{}{sep}LAP {lap}", clean(&route.name));
    if let Some(wk) = workout {
        let extra = format!("{sep}{}", clean(&wk.name));
        if clen(&title) + clen(&extra) + tl + 3 <= w {
            title += &extra;
        }
    }
    bar(&mut c, 0, &title, &format!(" {timer} "), INK, rgb(15, 20, 32));
    c.put(1, 0, "▸ SPINLOCK", Some(ORANGE), None, false);
    c.put(w - tl - 1, 0, &timer, Some(if paused { GOLD } else { WHITE }), None, false);

    let mut pb = render_world_hd(&mut c, 1, scene, route, ride, paused, step.as_ref(), workout, ftp);
    let effort = match (&step, target) {
        (None, _) => "FREE RIDE".to_string(),
        (Some(_), Some(t)) => format!("ERG {t} W"),
        (Some(_), None) => "SELF-PACED".to_string(),
    };
    hud_hd(&mut c, &mut pb, 1, scene, route, ride, &pos, zone, zone_tag, &effort, lap, target);

    // Elevation profile.
    let mut y = 1 + scene;
    let along = fmod_py(ride.distance, route.length);
    let lap_ascent = route.gain_between(0.0, route.length);
    let grade_badge = format!(" {} ", percent(pos.grade, true, 1));
    let profile = format!(
        " PROFILE  {:.2} / {:.2} km  │  {:.0} m ASL  │  +{:.0} m/lap",
        along / 1000.0,
        route.length / 1000.0,
        pos.elevation,
        lap_ascent
    );
    bar(&mut c, y, &profile, &grade_badge, MINT, PANEL_ALT);
    c.put(w - clen(&grade_badge), y, &grade_badge, Some(pick_grade(pos.grade)), Some(PANEL_ALT), true);
    let samples: Vec<Position> = (0..w).map(|i| route.at(route.length * i as f64 / (w - 1) as f64)).collect();
    let climb: Vec<Rgb> = (0..w)
        .map(|i| {
            pick_grade(
                (samples[(w - 1).min(i + 1) as usize].elevation - samples[0i64.max(i - 1) as usize].elevation)
                    / (route.length * 2.0 / (w - 1) as f64),
            )
        })
        .collect();
    let elevations: Vec<f64> = samples.iter().map(|p| p.elevation).collect();
    elevation_chart_hd(&mut c, y + 1, chart, &elevations, round_i(along / route.length * (w - 1) as f64), &climb);
    y += 1 + chart;

    // Workout interval chart.
    if let (Some(step), Some(wk)) = (step.as_ref(), workout) {
        let label = match target {
            None => "SELF-PACED".to_string(),
            Some(t) => format!("{t} W"),
        };
        let number = step.index.map(|i| i + 1).unwrap_or(wk.steps.len());
        let mut left_txt = format!(
            " BLOCK {}/{}  │  {}  │  {}  │  {} left",
            number,
            wk.steps.len(),
            clean(&step.label),
            label,
            clock(step.remaining.ceil())
        );
        if number < wk.steps.len() {
            let nxt = &wk.steps[number];
            let nxt_w = match nxt.start_watts {
                None => "self-paced".to_string(),
                Some(v) => format!("{} W", round_i(v)),
            };
            left_txt += &format!("  ▸  next {} {} ({})", clean(&nxt.label), nxt_w, clock(nxt.duration));
        }
        let step_dur = step.index.map(|i| wk.steps[i].duration).unwrap_or(1.0);
        let prog = fmax(0.0, fmin(1.0, 1.0 - step.remaining / fmax(0.1, step_dur)));
        let filled = round_i(prog * 8.0);
        let prog_bar = if w >= 92 {
            format!(" {}{}{} ", repeat("━", filled), if filled < 8 { "▸" } else { "" }, repeat("─", 0i64.max(7 - filled)))
        } else {
            String::new()
        };
        bar(&mut c, y, &left_txt, &prog_bar, GOLD, PANEL_ALT);
        if bars > 0 {
            let values: Vec<i64> = (0..w).map(|i| wk.watts_at(wk.duration() * i as f64 / w as f64).unwrap_or(0)).collect();
            let marker = (w - 1).min(trunc_i(ride.elapsed / wk.duration() * w as f64));
            let active_range = step.index.map(|index| {
                let start_t = if index > 0 { wk.ends()[index - 1] } else { 0.0 };
                let end_t = wk.ends()[index];
                ((w - 1).min(trunc_i(start_t / wk.duration() * w as f64)), (w - 1).min(trunc_i(end_t / wk.duration() * w as f64)))
            });
            let f = ftp.unwrap_or(200.0);
            let colors: Vec<Rgb> = values.iter().map(|&v| pick_zone(v as f64 / f).0).collect();
            interval_chart_hd(&mut c, y + 1, bars, &values, marker, &colors, active_range);
        }
        y += 1 + bars;
    }

    bar(
        &mut c,
        y,
        &format!(" {controls}"),
        &if !zone_tag.is_empty() { format!(" {zone_tag} ") } else { String::new() },
        if paused { GOLD } else { DIM },
        PANEL,
    );
    c.text(color)
}
