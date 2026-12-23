//! The pixel-art countryside beside a mapped course (`world.py`).
//!
//! Everything here is drawn into the half-block framebuffer from the scenery tables: textured
//! ground, continuous walls (woods, standing corn, storefronts, fences, parapets), buildings
//! coloured as scouted, pole lines, signs and the skyline. Distances are in metres. `t` is the
//! perspective factor of a point ahead of the rider: 1 at the camera and 0 at the horizon.

use std::cell::RefCell;
use std::collections::HashMap;
use std::f64::consts::{PI, TAU};
use std::sync::OnceLock;

use crate::color::{colour, lighten, p, rgb, shade, shade_to, tint, Rgb};
use crate::facades;
use crate::pixels::PixelBuffer;
use crate::pymath::*;
use crate::scenery::{
    Beyond, Canopy, Cover, Landmark, Low, Paint, Plan, PlanKind, PlanName, PlanStyle, PlanThing, Poles, Road, Scenery, Section, Side,
};
use crate::sprites::{draw_tree, paint, Brush, Painter, TreeKind, CAR_TONES};
use crate::terrain::Route;
use crate::view::{RoadView, NEAR};

pub const SLABS: [f64; 28] = [
    -8.0, 0.0, 1.6, 3.4, 5.4, 7.6, 10.0, 13.0, 16.5, 20.5, 25.0, 30.0, 36.0, 43.0, 51.0, 60.0, 70.0, 82.0, 96.0, 112.0, 130.0,
    152.0, 178.0, 208.0, 244.0, 286.0, 336.0, 420.0,
];

#[derive(Clone, Copy, PartialEq, Eq)]
enum Centre {
    None,
    Double,
    Dash,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Apron {
    None,
    Shoulder,
    Walk,
}

struct RoadStyle {
    width: f64,
    tone_a: Rgb,
    tone_b: Rgb,
    centre: Centre,
    edges: bool,
    apron: Apron,
}

/// width of the carriageway, two surface tones, centre marking, edge lines, apron
fn road_style(road: Road) -> RoadStyle {
    let s = |width, tone_a, tone_b, centre, edges, apron| RoadStyle { width, tone_a, tone_b, centre, edges, apron };
    match road {
        Road::Path => s(0.50, rgb(150, 142, 126), rgb(158, 150, 134), Centre::None, false, Apron::None),
        Road::Lane => s(0.80, rgb(116, 114, 108), rgb(124, 122, 114), Centre::None, false, Apron::None),
        Road::Road => s(0.92, rgb(62, 64, 72), rgb(68, 70, 78), Centre::Double, true, Apron::None),
        Road::Highway => s(1.00, rgb(56, 58, 66), rgb(62, 64, 72), Centre::Double, true, Apron::Shoulder),
        Road::Street => s(0.96, rgb(66, 68, 76), rgb(72, 74, 82), Centre::Dash, false, Apron::Walk),
        Road::Avenue => s(1.12, rgb(60, 62, 70), rgb(66, 68, 76), Centre::Double, false, Apron::Walk),
        Road::Brick => s(1.04, rgb(150, 82, 64), rgb(132, 70, 58), Centre::None, false, Apron::Walk),
    }
}

pub fn road_width(road: Road) -> f64 {
    road_style(road).width
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Pattern {
    Rows,
    Tufts,
    Bands,
}

/// pattern, stripe width in metres, two tones (`GROUND`, with unknown covers as meadow)
fn ground_style(cover: Cover) -> (Pattern, f64, Rgb, Rgb) {
    use Cover::*;
    use Pattern::*;
    match cover {
        Corn => (Rows, 2.4, rgb(64, 118, 44), rgb(88, 142, 52)),
        Soy => (Rows, 1.5, rgb(92, 150, 60), rgb(74, 130, 50)),
        Wheat => (Rows, 1.3, rgb(218, 192, 104), rgb(198, 170, 84)),
        Hay => (Rows, 4.5, rgb(142, 174, 84), rgb(128, 162, 76)),
        Pasture => (Tufts, 9.0, rgb(112, 160, 72), rgb(84, 132, 58)),
        Meadow | Other => (Tufts, 9.0, rgb(108, 156, 78), rgb(82, 130, 62)),
        Lawn => (Rows, 3.4, rgb(92, 168, 78), rgb(82, 158, 70)),
        Golf => (Rows, 5.0, rgb(100, 180, 86), rgb(88, 168, 78)),
        Cemetery => (Bands, 12.0, rgb(94, 160, 78), rgb(86, 152, 72)),
        Scrub => (Tufts, 7.0, rgb(108, 142, 72), rgb(72, 106, 56)),
        Marsh => (Tufts, 5.0, rgb(112, 136, 78), rgb(70, 112, 122)),
        Woods => (Bands, 8.0, rgb(30, 66, 38), rgb(36, 74, 42)),
        Water => (Bands, 3.0, rgb(58, 112, 148), rgb(74, 128, 162)),
        Yards => (Rows, 3.4, rgb(94, 166, 78), rgb(84, 156, 70)),
        Campus => (Rows, 4.0, rgb(90, 164, 78), rgb(82, 154, 72)),
        Shops => (Bands, 4.0, rgb(176, 172, 162), rgb(166, 162, 152)),
        Lot => (Bands, 6.0, rgb(96, 96, 102), rgb(104, 104, 110)),
        Industrial => (Bands, 8.0, rgb(146, 140, 128), rgb(136, 130, 118)),
    }
}

const VERGE: [Rgb; 2] = [rgb(84, 146, 68), rgb(76, 136, 62)];
const WALK: Rgb = rgb(178, 174, 164);
const SHOULDER: Rgb = rgb(100, 100, 104);
const CROSS_ROAD: Rgb = rgb(112, 110, 104);

#[derive(Clone, Copy, PartialEq, Eq)]
enum PlanPattern {
    /// bands along the ride
    Z,
    /// stripes across it
    X,
    Check,
    Speck,
    Flat,
    Asphalt,
    /// square slabs, most in the first tone
    Slabs,
}

/// `PLAN_GROUND`: the ground of a plan, by surface (see `Plan` in scenery.rs): how its two tones
/// alternate and over how many metres (for asphalt, which keeps to `ASPHALT_BLOCK`, the size is unused).
const PLAN_GROUND: [(PlanPattern, f64, Rgb, Rgb); 17] = [
    (PlanPattern::Slabs, 1.5, rgb(204, 198, 186), rgb(196, 190, 178)), // c concrete walk
    (PlanPattern::Asphalt, 1.0, rgb(100, 102, 106), rgb(100, 102, 106)), // a asphalt lots and drives
    (PlanPattern::X, 4.0, rgb(92, 168, 78), rgb(82, 158, 70)),         // g lawn, mown in stripes
    (PlanPattern::Check, 1.5, rgb(192, 180, 162), rgb(182, 170, 152)), // p tan pavers
    (PlanPattern::Check, 1.2, rgb(176, 126, 112), rgb(164, 116, 102)), // k brick pavers
    (PlanPattern::Slabs, 1.5, rgb(180, 178, 170), rgb(172, 170, 162)), // b concrete bike path
    (PlanPattern::Asphalt, 1.0, rgb(72, 76, 84), rgb(72, 76, 84)),     // d asphalt bike lane
    (PlanPattern::Speck, 0.8, rgb(86, 62, 44), rgb(70, 50, 36)),       // m mulch
    (PlanPattern::Speck, 0.35, rgb(62, 118, 52), rgb(232, 104, 152)),  // f flower bed
    (PlanPattern::Z, 3.0, rgb(58, 112, 148), rgb(74, 128, 162)),       // w water
    (PlanPattern::Flat, 1.0, rgb(168, 163, 153), rgb(168, 163, 153)),  // x under a building
    (PlanPattern::Speck, 0.9, rgb(44, 96, 52), rgb(62, 118, 60)),      // h shrubs
    (PlanPattern::Flat, 1.0, rgb(228, 188, 60), rgb(228, 188, 60)),    // y yellow line
    (PlanPattern::Flat, 1.0, rgb(170, 164, 152), rgb(170, 164, 152)),  // j joint in the paving
    (PlanPattern::Z, 2.0, rgb(226, 222, 212), rgb(216, 214, 208)),     // e fountain floor
    (PlanPattern::Asphalt, 1.0, rgb(84, 86, 92), rgb(84, 86, 92)),     // r road
    (PlanPattern::Z, 3.0, rgb(196, 192, 182), rgb(188, 184, 174)),     // u kerb and gutter
];
const YELLOW_PAINT: Rgb = rgb(230, 184, 54);
const WHITE_PAINT: Rgb = rgb(232, 232, 224);

/// Metres to a side of the blocks that asphalt and paving are laid out in.
const ASPHALT_BLOCK: f64 = 1.2;
/// Fewest pixels across, and most metres of ride a row may cover as a share of a block, at which the
/// blocks are drawn; further off the ground is one flat tone, so that no block flickers as the rider moves.
const BLOCK_PIXELS: f64 = 4.0;
const BLOCK_SPAN: f64 = 0.5;

/// A row of ground laid in square blocks of *size* metres that keep their places on the ground: most in
/// *tone*, some in *second* and a few in *third*.
#[allow(clippy::too_many_arguments)]
fn blocks(pb: &mut PixelBuffer, py: i64, a: i64, b: i64, tones: [Rgb; 3], size: f64, station: f64, span: f64, origin: f64, m: f64, level: i64, seed: i64) {
    if m * size < BLOCK_PIXELS || span > size * BLOCK_SPAN {
        pb.fill_row(py, a, b, tint(tones[0], level));
        return;
    }
    let along = (station / size).floor() as i64;
    let width = m * size;
    let mut x = a;
    while x < b {
        let cell = ((x as f64 + 0.5 - origin) / width).floor() as i64;
        let end = b.min((origin + (cell + 1) as f64 * width - 0.5).ceil() as i64).max(x + 1);
        let k = imod(hash2(along * 8191 + seed, cell), 10);
        pb.fill_row(py, x, end, tint(tones[if k < 6 { 0 } else if k < 9 { 1 } else { 2 }], level));
        x = end;
    }
}

/// A row of asphalt: a tone that drifts slowly along the ride, laid in blocks a shade darker or paler.
#[allow(clippy::too_many_arguments)]
fn asphalt(pb: &mut PixelBuffer, py: i64, a: i64, b: i64, tone: Rgb, station: f64, span: f64, origin: f64, m: f64, level: i64) {
    let slow = shade(tone, 0.05 + 0.05 * (station * 0.05).sin());
    blocks(pb, py, a, b, [slow, shade(slow, 0.07), lighten(slow, 0.06)], ASPHALT_BLOCK, station, span, origin, m, level, 7);
}

const PLAN_LAWN: u8 = 2;
const PLAN_FLOWERS: u8 = 8;
const PLAN_SHRUBS: u8 = 11;
const PLAN_MULCH: u8 = 7;
/// metres either side of a plan's riding line that count as its road
const PLAN_LANE: f64 = 1.2;
const INTERSTATE: (Rgb, Rgb, Rgb) = (rgb(84, 86, 90), rgb(98, 126, 78), rgb(200, 200, 190));

fn is_tall(kind: &str) -> bool {
    matches!(kind, "turbine" | "water_tower" | "cell_tower" | "pylon" | "grain_elevator" | "chimney" | "silo")
}
fn is_sign(kind: &str) -> bool {
    matches!(kind, "town_sign" | "park_sign" | "sign")
}
fn is_crossing(kind: &str) -> bool {
    matches!(kind, "crossroad" | "t-left" | "t-right" | "rail" | "creek" | "river" | "underpass" | "overhead")
}
fn is_drive(kind: &str) -> bool {
    matches!(
        kind,
        "house" | "farmhouse" | "mobile_home" | "barn" | "pole_barn" | "church" | "school" | "store" | "gas_station" | "restaurant" | "warehouse" | "garage"
    )
}
fn is_front(kind: &str) -> bool {
    matches!(kind, "hall" | "store" | "restaurant" | "apartment" | "warehouse")
}
fn is_standout(kind: &str) -> bool {
    matches!(
        kind,
        "church" | "courthouse" | "theatre" | "gas_station" | "depot" | "stadium" | "tower" | "fountain" | "firehouse" | "caboose" | "gazebo"
    )
}
fn is_labelled(kind: &str) -> bool {
    matches!(
        kind,
        "church"
            | "school"
            | "water_tower"
            | "grain_elevator"
            | "cemetery"
            | "theatre"
            | "courthouse"
            | "stadium"
            | "bridge"
            | "depot"
            | "hall"
            | "restaurant"
            | "gas_station"
            | "store"
            | "tower"
            | "fountain"
            | "caboose"
            | "gazebo"
            | "shelter"
            | "parking"
            | "obelisk"
    )
}

const KEYWORDS: &[(&str, &str)] = &[
    ("bell tower", "bell"),
    ("courthouse", "courthouse"),
    ("triple xxx", "diner"),
    ("theatre", "theatre"),
    ("theater", "theatre"),
    ("water tower", "water_tower"),
    ("elevator", "grain_elevator"),
    ("smokestack", "chimney"),
    ("engineering fountain", "eng_fountain"),
    ("fountain", "fountain"),
    ("depot", "depot"),
    ("memorial union", "union"),
    ("hovde", "portico"),
    ("chapel", "church"),
    ("stadium", "stadium"),
    ("arena", "stadium"),
];

/// `SPECIAL(mark)`: named landmarks that get their own drawing.
pub fn special(mark: &Landmark) -> Option<Painter> {
    if mark.label.is_empty() {
        return None;
    }
    let name = lower(&mark.label);
    if name.is_empty() {
        return None;
    }
    for (word, painter) in KEYWORDS {
        if name.contains(word) && *painter != mark.kind {
            if let Some(found) = Painter::get(painter) {
                return Some(found);
            }
        }
    }
    None
}

fn classic(v: Rgb) -> bool {
    ["cream", "limestone", "stone", "white", "beige", "tan", "concrete"].iter().any(|n| p(n) == v)
}

pub fn haze_level(t: f64) -> i64 {
    trunc_i(pw(fmax(0.0, 1.0 - t * 2.2), 1.6) * 8.0 + 0.5)
}

/// Pull distant buildings towards the road so a farm 100 m back still reads on screen.
pub fn reach(setback: f64) -> f64 {
    if setback <= 10.0 {
        return setback;
    }
    10.0 + (fmin(setback, 160.0) - 10.0) * 0.42 + fmax(0.0, setback - 160.0) * 0.08
}

// --- wall textures: one list of colours per screen column, top first --------------------------

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Wall {
    Woods,
    Corn,
    Facade,
    Shopfront,
    Fence,
    Parapet,
    Guardrail,
    Truss,
    Girder,
}

const WOODS_SPAN: f64 = 96.0;
const WOODS_FULL: f64 = 15.5;
// The outermost roadside trunks stand 3.5 m inside the woods. Leave room for
// their crowns (up to about 9 m either side) before the continuous forest wall.
const WOODS_BACKSET: f64 = 14.0;
const WOODS_GRAIN: f64 = 0.25;
const WOODS_REPEAT: i64 = 384; // int(96 / 0.25)
const WOODS_ROWS: i64 = 62; // int(15.5 / 0.25)
const WOODS_TONES: [Rgb; 6] = [
    rgb(18, 46, 30),
    rgb(24, 70, 40),
    rgb(32, 86, 44),
    rgb(44, 108, 52),
    rgb(82, 146, 66),
    rgb(76, 56, 42),
];
const FACADE_CELLS: i64 = 24;
const FACADE_PITCH: f64 = 7.5 / FACADE_CELLS as f64;

impl Wall {
    /// metres per texture cell, repeat
    fn grain(self) -> (f64, i64) {
        match self {
            Wall::Woods => (WOODS_GRAIN, WOODS_REPEAT),
            Wall::Corn => (0.25, 32),
            Wall::Facade | Wall::Shopfront => (FACADE_PITCH, FACADE_CELLS * 8),
            Wall::Fence => (0.25, 12),
            Wall::Parapet => (1.5, 4),
            Wall::Guardrail => (1.3, 3),
            Wall::Truss => (1.0, 16),
            Wall::Girder => (1.0, 24),
        }
    }

    fn column(self, n: i64, v: i64, level: i64, dim: i64) -> Vec<Option<Rgb>> {
        match self {
            Wall::Woods => woods_column(n, v, level),
            Wall::Corn => corn_column(n, v, level),
            Wall::Facade => facade_column(n, v, level, false, None, 0, dim),
            Wall::Shopfront => facade_column(n, v, level, true, None, 0, dim),
            Wall::Fence => fence_column(n, v, level),
            Wall::Parapet => parapet_column(n, v, level),
            Wall::Guardrail => rail_column(n, v, level),
            Wall::Truss => truss_column(n, v, level, rgb(40, 42, 48)),
            Wall::Girder => girder_column(n, v, level),
        }
    }

    fn is_front(self) -> bool {
        matches!(self, Wall::Facade | Wall::Shopfront)
    }
}

/// Tree crowns along a forest edge as (centre, radius, height), all in metres.
fn crowns(seed: i64, repeat: f64) -> Vec<(f64, f64, f64)> {
    let (mut out, mut at, mut i) = (Vec::new(), 0.0f64, 0i64);
    while at < repeat - 3.0 {
        let k = hash2(i, seed);
        let r = 2.8 + imod(k, 6) as f64 * 0.45;
        out.push((at + r * 0.7, r, 8.5 + imod(k >> 3, 8) as f64 * 0.85));
        at += r * 1.25;
        i += 1;
    }
    out
}

/// A forest edge painted once in 0.40 m square leaf cells; cells index WOODS_TONES.
fn forest() -> &'static Vec<Vec<u8>> {
    static FOREST: OnceLock<Vec<Vec<u8>>> = OnceLock::new();
    FOREST.get_or_init(|| {
        let (deep, dark, mid_dark, mid, lit, trunk) = (0u8, 1u8, 2u8, 3u8, 4u8, 5u8);
        let cell = 0.40;
        let crowns = crowns(11, WOODS_SPAN);
        let mut forest = Vec::new();
        for v in 0..WOODS_REPEAT {
            let at = (v as f64 + 0.5) * WOODS_GRAIN;
            let gx = trunc_i(at / cell);
            let at_cell = (gx as f64 + 0.5) * cell;
            let (mut top, mut off, mut stem) = (5.0f64, 1.0f64, false);
            for &(centre, r, height) in &crowns {
                let gap = (at_cell - centre).abs();
                let gap = fmin(gap, WOODS_SPAN - gap);
                if gap < r {
                    let y = height - r + (r * r - gap * gap).sqrt();
                    if y > top {
                        top = y;
                        off = gap / r;
                    }
                    stem = stem || (at - centre).abs() < 0.35;
                }
            }
            top = (top / cell).round() * cell;
            let mut column = Vec::new();
            for i in 0..trunc_i(top / WOODS_GRAIN) {
                let below = (i as f64 + 0.5) * WOODS_GRAIN;
                let y = top - below;
                if y < 2.2 {
                    column.push(if stem && y < 2.0 { trunk } else { deep });
                    continue;
                }
                let gy = trunc_i(y / cell);
                let mut base = if below < 1.0 {
                    if off < 0.65 { lit } else { mid }
                } else if below < 3.0 + 1.4 * (1.0 - off) {
                    mid
                } else if below < 5.6 {
                    dark
                } else {
                    deep
                };
                if off > 0.82 {
                    base = base.saturating_sub(1);
                }
                let k = imod(hash2(gx * 7, gy * 11), 16);
                let tone = if k < 4 {
                    base.saturating_sub(1)
                } else if k >= 12 {
                    (base + 1).min(lit)
                } else if base == mid && k < 6 {
                    mid_dark
                } else if base == dark && k >= 10 {
                    mid_dark
                } else {
                    base
                };
                column.push(tone);
            }
            forest.push(column);
        }
        forest
    })
}

fn woods_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let column = &forest()[v as usize];
    let solid = column.len() as i64;
    let rows = 1i64.max(n.min(round_i((n * solid) as f64 / WOODS_ROWS as f64)));
    let mut out = vec![None; (n - rows) as usize];
    for i in 0..rows {
        out.push(Some(tint(WOODS_TONES[column[idiv(i * solid, rows) as usize] as usize], level)));
    }
    out
}

/// Standing corn: separate stalks with staggered golden tassels and chunky leaf blades.
fn corn_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let k = hash2(v, 19);
    let stalk = imod(v, 2) == 0;
    let gap = if n >= 6 {
        if stalk { imod(k, 3) } else { 1 + imod(k, 3) }
    } else if n >= 3 && !stalk {
        1
    } else {
        0
    };
    let top = gap.min(n - 1);
    let tassel = rgb(206, 186, 102);
    let tassel_dk = rgb(176, 156, 82);
    let leaf_hi = rgb(98, 144, 54);
    let leaf_mid = if stalk { rgb(58, 114, 42) } else { rgb(44, 90, 34) };
    let leaf_dk = rgb(32, 68, 28);
    let tassel_rows = 1i64.max(idiv(n, 7));
    if n < 4 {
        return vec![Some(tint(rgb(62, 114, 44), level)); n as usize]; // too far off to tell stalk from tassel
    }
    let mut column = vec![None; n as usize];
    for i in top..n {
        let down = i - top;
        let tone = if stalk && down < tassel_rows {
            if down == 0 && imod(k >> 2, 2) == 0 { tassel } else { tassel_dk }
        } else if !stalk && down == 0 && n >= 8 && imod(k >> 3, 3) == 0 {
            tassel_dk
        } else if down < tassel_rows + 1 {
            if stalk { leaf_hi } else { leaf_mid }
        } else if i >= n - 1i64.max(idiv(n, 6)) {
            leaf_dk
        } else {
            let clump = hash2(v * 5 + 3, idiv(down * 6, n.max(1)));
            if imod(clump, 5) == 0 {
                leaf_hi
            } else if !stalk && imod(clump, 3) == 0 {
                leaf_dk
            } else {
                leaf_mid
            }
        };
        column[i as usize] = Some(tint(tone, level));
    }
    column
}

const FACADES: [Rgb; 8] = [
    rgb(150, 72, 56),
    rgb(178, 142, 106),
    rgb(214, 200, 170),
    rgb(122, 58, 50),
    rgb(152, 150, 142),
    rgb(112, 130, 144),
    rgb(128, 92, 70),
    rgb(192, 152, 92),
];
const AWNINGS: [Rgb; 8] = [
    rgb(34, 84, 60),
    rgb(148, 40, 40),
    rgb(40, 60, 110),
    rgb(190, 150, 60),
    rgb(60, 60, 64),
    rgb(120, 40, 80),
    rgb(40, 110, 120),
    rgb(170, 90, 40),
];
const FACADE_HEIGHTS: [f64; 8] = [9.5, 12.5, 8.5, 11.0, 13.5, 9.0, 12.0, 10.0];
const LOW_HEIGHTS: [f64; 8] = [7.6, 8.4, 6.8, 8.0, 8.8, 7.2, 8.2, 7.4];

/// Calm 3-tone world-space masonry block for generic storefront rows.
fn storefront_block(wall: Rgb, v: i64, y_m: f64, px_per_m: f64) -> Rgb {
    const COURSE_H: f64 = 0.45;
    if px_per_m * COURSE_H < 1.7 || wall.0 as i64 <= wall.2 as i64 + 14 {
        return wall;
    }
    let row = (y_m / COURSE_H).floor() as i64;
    let bcol = idiv(v + imod(row, 2) * 2, 4);
    match imod(hash2(bcol * 13 + 7, row * 17 + 3), 7) {
        0 | 1 => shade(wall, 0.10),
        2 => lighten(wall, 0.05),
        _ => wall,
    }
}

/// Darker-course footing tone in the storefront's own wall material.
fn storefront_footing(wall: Rgb, v: i64, y_below: f64, px_per_m: f64, dim: i64, level: i64) -> Rgb {
    const COURSE_H: f64 = 0.45;
    let base_tone = shade(wall, 0.18);
    let tone = if px_per_m * COURSE_H >= 1.5 {
        let row = (y_below / COURSE_H).floor() as i64;
        if row == -1 {
            shade(base_tone, 0.08)
        } else if px_per_m * COURSE_H >= 1.7 {
            let bcol = idiv(v + imod(row, 2) * 2, 4);
            match imod(hash2(bcol * 11 + 5, row * 19 + 1), 5) {
                0 | 1 => shade(base_tone, 0.09),
                2 => lighten(base_tone, 0.04),
                _ => base_tone,
            }
        } else if imod(row, 2) == 0 {
            shade(base_tone, 0.07)
        } else {
            base_tone
        }
    } else {
        base_tone
    };
    tint(shade(tone, 0.16 * dim as f64), level)
}

/// Row of historic storefronts, 24 columns per 7.5 m building: cornice, chunky block-snapped
/// windows, signage, awning and shopfront, shaded by face orientation *dim*.
fn facade_column(n: i64, v: i64, level: i64, low: bool, paint: Option<Rgb>, floors: i64, dim: i64) -> Vec<Option<Rgb>> {
    let (building, slot) = (idiv(v, FACADE_CELLS), imod(v, FACADE_CELLS));
    let b8 = imod(building, 8) as usize;
    let wall = paint.unwrap_or(FACADES[b8]);
    let trim = shade_to(wall, 0.45, rgb(236, 230, 214));
    let dim_edge = shade(wall, 0.30);
    let (glass, glass_hi, glass_warm) = (rgb(50, 72, 92), rgb(96, 124, 148), rgb(148, 128, 92));
    let (frame, door_wood) = (rgb(36, 40, 50), rgb(66, 44, 34));
    let awning = AWNINGS[b8];
    let awning_lt = shade_to(awning, 0.28, rgb(242, 238, 226));
    let awning_dk = shade(awning, 0.30);
    let b4 = imod(building, 4) as usize;
    let sign_bg = [rgb(36, 42, 54), rgb(92, 34, 34), rgb(30, 68, 52), rgb(226, 218, 198)][b4];
    let sign_ink = if b4 == 3 { rgb(36, 40, 48) } else { rgb(238, 228, 196) };
    let storeys = if floors != 0 {
        floors
    } else if low {
        2
    } else {
        2i64.max(round_i(FACADE_HEIGHTS[b8] / 3.6))
    };
    let tall = if floors != 0 {
        floors as f64 * 3.7 + 0.9
    } else if low {
        LOW_HEIGHTS[b8]
    } else {
        FACADE_HEIGHTS[b8]
    };
    let px_per_m = n as f64 / tall;
    let per = n as f64 / storeys as f64;
    let show_trim = per / 8.0 >= 1.25;
    let cornice = 1i64.max(round_i(per * 0.14));
    let (bay, bay_off) = if (3..=6).contains(&slot) {
        (0, slot - 3)
    } else if (10..=13).contains(&slot) {
        (1, slot - 10)
    } else if (17..=20).contains(&slot) {
        (2, slot - 17)
    } else {
        (-1, -1)
    };
    let face_shade = 0.16 * dim as f64;
    let mut column = Vec::with_capacity(n as usize);
    for i in 0..n {
        let y_m = ((n - i) as f64 - 0.5) / n as f64 * tall;
        let storey = (storeys - 1).min(trunc_i(i as f64 / per));
        let part = i as f64 / per - storey as f64;
        // 8 chunky rows per storey, 0 at top -> 7 at bottom.
        let ry = ((part * 8.0).floor() as i64).clamp(0, 7);
        let brick_tone = storefront_block(wall, v, y_m, px_per_m);
        let tone = if slot == 0 {
            dim_edge
        } else if slot == FACADE_CELLS - 1 {
            if i < cornice { trim } else { shade(wall, 0.14) }
        } else if i < cornice {
            trim
        } else if i < cornice * 2 && show_trim {
            dim_edge
        } else if n < 14 {
            // Far away: clean flat wall with simple regular windows and awning band.
            if storey == storeys - 1 {
                if ry == 2 || ry == 3 { awning } else if ry >= 4 && (2..=21).contains(&slot) { glass } else { wall }
            } else if bay >= 0 && (2..=5).contains(&ry) {
                glass
            } else {
                wall
            }
        } else if storey == storeys - 1 {
            if ry == 0 && (2..=21).contains(&slot) {
                trim
            } else if ry == 1 && (2..=21).contains(&slot) {
                if slot == 2 || slot == 21 {
                    trim
                } else if show_trim && (4..=19).contains(&slot) && imod(idiv(slot, 2) + building, 2) == 0 {
                    sign_ink
                } else {
                    sign_bg
                }
            } else if (ry == 2 || ry == 3) && (1..=22).contains(&slot) {
                if ry == 3 {
                    awning_dk
                } else if imod(idiv(slot, 2), 2) == 0 {
                    awning
                } else {
                    awning_lt
                }
            } else if (10..=13).contains(&slot) && ry >= 4 {
                if ry == 4 {
                    if slot == 10 || slot == 13 { frame } else { glass_warm }
                } else if slot == 10 || slot == 13 {
                    frame
                } else if ry == 5 {
                    if slot == 11 { glass_hi } else { glass }
                } else {
                    door_wood
                }
            } else if ((2..=8).contains(&slot) || (15..=21).contains(&slot)) && (4..=6).contains(&ry) {
                let edge_s = matches!(slot, 2 | 8 | 15 | 21);
                if edge_s {
                    frame
                } else if ry == 4 && matches!(slot, 3 | 6 | 16 | 19) {
                    glass_hi
                } else if ry == 6 && imod(building + slot, 5) != 0 {
                    glass_warm
                } else {
                    glass
                }
            } else if ry == 7 && (2..=21).contains(&slot) {
                shade(wall, 0.22)
            } else {
                brick_tone
            }
        } else if bay >= 0 {
            if show_trim && (ry == 1 || ry == 6) {
                trim
            } else if (2..=5).contains(&ry) {
                if show_trim && bay_off == 0 && per >= 24.0 {
                    frame
                } else if imod(hash2(building * 5 + bay, storey + 3), 9) == 0 {
                    glass_warm
                } else if bay_off == 1 && ry <= 3 {
                    glass_hi
                } else {
                    glass
                }
            } else {
                brick_tone
            }
        } else {
            brick_tone
        };
        column.push(Some(tint(shade(tone, face_shade), level)));
    }
    column
}

/// A white split-rail fence: slender posts every 3 m with two open rails between them.
fn fence_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let board = tint(rgb(234, 230, 216), level);
    let shade_board = tint(rgb(206, 202, 188), level);
    if imod(v, 12) == 0 {
        let mut column = vec![Some(board); n as usize];
        if n >= 4 {
            column[(n - 1) as usize] = Some(shade_board);
        }
        return column;
    }
    let mut column = vec![None; n as usize];
    // Rails thick enough that the steps of a slanted one still touch.
    let thick = idiv(n + 3, 7).max(1);
    for rail in [idiv(n, 6), idiv(n * 5, 9)].into_iter().take(if n >= 4 { 2 } else { 1 }) {
        for y in rail..(rail + thick).min(n) {
            column[y as usize] = Some(if y > rail && y == rail + thick - 1 { shade_board } else { board });
        }
    }
    column
}

fn parapet_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let mut column = vec![if imod(v, 6) != 0 { rgb(196, 192, 180) } else { rgb(160, 156, 146) }; n as usize];
    column[0] = rgb(228, 224, 212);
    if n >= 3 {
        column[(n - 1) as usize] = rgb(150, 146, 136);
    }
    column.into_iter().map(|c| Some(tint(c, level))).collect()
}

/// A steel through-truss seen side on: chords, posts and alternating diagonals.
fn truss_column(n: i64, v: i64, level: i64, paint: Rgb) -> Vec<Option<Rgb>> {
    let steel = Some(tint(paint, level));
    let (panel, step) = (idiv(v, 8), imod(v, 8));
    if step == 0 || n < 3 {
        return vec![steel; n as usize];
    }
    let mut column = vec![None; n as usize];
    let chord = 1 + idiv(n, 9);
    for i in 0..chord {
        column[i as usize] = steel;
        column[(n - chord + i) as usize] = steel;
    }
    let mut rung = trunc_i(step as f64 / 8.0 * (n - 1) as f64);
    if imod(panel, 2) != 0 {
        rung = n - 1 - rung;
    }
    for i in 0i64.max(rung - idiv(n, 14))..n.min(rung + idiv(n, 14) + 1) {
        column[i as usize] = steel;
    }
    column
}

/// A footbridge across the water: a pale deck, dark railings and a lamp now and then.
fn girder_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let mut column = vec![None; n as usize];
    let deck = 1i64.max(idiv(n, 5));
    for i in n - deck..n {
        column[i as usize] = Some(tint(rgb(200, 196, 184), level));
    }
    if n - deck - 1 >= 0 {
        column[(n - deck - 1) as usize] = Some(tint(rgb(64, 66, 72), level));
    }
    if imod(v, 24) == 0 {
        column = vec![Some(tint(rgb(64, 66, 72), level)); n as usize];
        column[0] = Some(tint(rgb(246, 232, 176), level));
    }
    column
}

/// A black railing, seen through between its posts; a mosaic one has blocks of coloured glass along the top.
fn railing_column(n: i64, v: i64, level: i64, mosaic: bool) -> Vec<Option<Rgb>> {
    let black = Some(tint(rgb(34, 36, 40), level));
    if imod(v, 8) == 0 || n < 3 {
        return vec![black; n as usize];
    }
    let mut column = vec![None; n as usize];
    column[0] = black;
    column[(n - 1 - idiv(n, 6)) as usize] = black;
    if mosaic && n >= 5 {
        const GLASS: [Rgb; 5] = [rgb(236, 190, 60), rgb(96, 164, 206), rgb(92, 160, 92), rgb(222, 120, 60), rgb(226, 226, 214)];
        for i in 1..=idiv(n, 6).max(1) {
            column[i as usize] = Some(tint(GLASS[imod(hash2(idiv(v, 2), 5), 5) as usize], level));
        }
        column[(idiv(n, 6).max(1) + 1) as usize] = black;
    }
    column
}

/// A galvanised guardrail: a bright beam on a post every few metres.
fn rail_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let beam = Some(tint(rgb(204, 206, 210), level));
    let mut column = if imod(v, 3) == 0 { vec![Some(tint(rgb(112, 114, 118), level)); n as usize] } else { vec![None; n as usize] };
    column[0] = beam;
    if n >= 4 {
        column[1] = Some(tint(rgb(168, 170, 176), level));
    }
    column
}

const HEDGE_TONES: [Rgb; 3] = [rgb(34, 82, 44), rgb(48, 106, 54), rgb(78, 138, 68)]; // shade, leaf, sunlit top

/// A clipped hedge: a sunlit top over leaves flecked with shade, darker at the foot.
fn hedge_column(n: i64, v: i64, level: i64, dim: i64) -> Vec<Option<Rgb>> {
    let [mut dark, mut leaf, mut top] = HEDGE_TONES;
    if dim != 0 {
        let amount = 0.16 * dim as f64;
        dark = shade(dark, amount);
        leaf = shade(leaf, amount);
        top = shade(top, amount);
    }
    let mut column = Vec::with_capacity(n as usize);
    for i in 0..n {
        let y = trunc_i(((n - i) as f64 - 0.5) / n as f64 * Low::Hedge.height() / 0.15); // sixths of its height above the ground
        let k = hash2(v * 3 + 1, y);
        let tone = if i == 0 || (y >= 4 && imod(k, 3) == 0) {
            top
        } else if y == 0 || imod(k, 4) == 0 {
            dark
        } else {
            leaf
        };
        column.push(Some(tint(tone, level)));
    }
    column
}

type Front = Option<(Option<Rgb>, i64)>;
type ColumnKey = (Wall, i64, i64, i64, Front, i64);

type HallKey = (PlanStyle, i64, i64, i64, i64, u8); // style, dim, n, cell, level, detail

/// Wall columns as `world._column` caches them, kept flat: the cells of every column live in one
/// arena, so the periodic clear (past 24000 columns) frees two buffers, not 48000.
struct Columns<K> {
    index: HashMap<K, (u32, u32, u32)>,
    cells: Vec<Option<Rgb>>,
}

impl<K: std::hash::Hash + Eq> Columns<K> {
    fn new() -> Self {
        Columns { index: HashMap::new(), cells: Vec::new() }
    }

    /// Call `paint(first painted cell, cells)` with the cached column, building it on a miss.
    fn with<R>(&mut self, key: K, build: impl FnOnce() -> Vec<Option<Rgb>>, paint: impl FnOnce(usize, &[Option<Rgb>]) -> R) -> R {
        let (first, offset, len) = match self.index.get(&key) {
            Some(&found) => found,
            None => {
                if self.index.len() > 24000 {
                    self.index.clear();
                    self.cells.clear();
                }
                let column = build();
                let first = column.iter().position(|t| t.is_some()).unwrap_or(column.len());
                let found = (first as u32, self.cells.len() as u32, column.len() as u32);
                self.cells.extend_from_slice(&column);
                self.index.insert(key, found);
                found
            }
        };
        paint(first as usize, &self.cells[offset as usize..(offset + len) as usize])
    }
}

thread_local! {
    static COLUMNS: RefCell<Columns<ColumnKey>> = RefCell::new(Columns::new());
    static HALLS: RefCell<Columns<HallKey>> = RefCell::new(Columns::new());
}

/// Call `paint(first painted cell, cells)` with the cached column, building it on a miss.
fn with_column<R>(kind: Wall, n: i64, cell: i64, level: i64, front: Front, dim: i64, paint: impl FnOnce(usize, &[Option<Rgb>]) -> R) -> R {
    COLUMNS.with(|cache| {
        cache.borrow_mut().with(
            (kind, n, cell, level, front, dim),
            || match front {
                Some((paint, floors)) => facade_column(n, cell, level, false, paint, floors, dim),
                None => kind.column(n, cell, level, dim),
            },
            paint,
        )
    })
}

/// The same for a column of a plan's wall.
fn with_hall_column<R>(style: PlanStyle, dim: i64, n: i64, cell: i64, level: i64, detail: u8, paint: impl FnOnce(usize, &[Option<Rgb>]) -> R) -> R {
    HALLS.with(|cache| cache.borrow_mut().with(
            (style, dim, n, cell, level, detail),
            || match style.low {
                Some(Low::Hedge) => hedge_column(n, cell, level, dim),
                Some(Low::Parapet) => parapet_column(n, idiv(cell, 2), level),
                Some(Low::Truss) => truss_column(n, idiv(cell, 3), level, rgb(58, 112, 106)),
                Some(rail) => railing_column(n, cell, level, rail == Low::Mosaic),
                None => facades::column(n, cell, level, style, dim, detail),
            },
            paint,
        ))
}

const TOWN: [Rgb; 5] = [rgb(142, 162, 168), rgb(150, 166, 170), rgb(134, 156, 166), rgb(156, 170, 172), rgb(146, 158, 164)];
const CAMPUS_SIL: [Rgb; 4] = [rgb(142, 162, 164), rgb(148, 164, 166), rgb(136, 158, 162), rgb(152, 168, 168)];
const VILLAGE: [Rgb; 5] = [rgb(154, 172, 172), rgb(148, 166, 166), rgb(140, 162, 166), rgb(150, 164, 164), rgb(158, 174, 172)];

#[derive(Clone, Copy, PartialEq, Eq)]
enum Sky {
    Woods,
    Treeline,
    Hill,
    Campus,
    Town,
    Village,
    Water,
    Open,
}

/// Heights of the far and the near horizon layer at column *u*, as fractions of the sky.
fn skyline(kind: Sky, u: f64) -> (f64, f64) {
    let step = floordiv_py(u, 8.0) as i64;
    let wide = floordiv_py(u, 14.0) as i64;
    let roll = 0.5 + 0.30 * (wide as f64 * 0.45).sin() + 0.20 * (wide as f64 * 1.1 + 1.3).sin();
    let canopy = imod(hash2(step, 29), 3) as f64 / 2.0;
    match kind {
        Sky::Woods => (0.04 + 0.02 * roll, 0.11 + 0.05 * canopy + 0.03 * roll),
        Sky::Treeline => (0.035 + 0.02 * roll, 0.055 + 0.035 * canopy),
        Sky::Hill => (0.09 + 0.05 * roll, 0.08 + 0.04 * canopy + 0.04 * (wide as f64 * 0.6 + 0.8).sin()),
        Sky::Campus => {
            let k = hash2(step, 17);
            if imod(k, 5) < 3 {
                (0.04 + 0.02 * roll, 0.065 + 0.03 * canopy)
            } else {
                (0.04 + 0.02 * roll, 0.055 + 0.025 * imod(k, 3) as f64)
            }
        }
        Sky::Town => {
            let k = hash2(step, 9);
            (0.04, 0.05 + 0.055 * imod(k, 4) as f64 / 3.0 + if imod(k, 19) == 0 { 0.05 } else { 0.0 })
        }
        Sky::Village => {
            let k = hash2(step, 13);
            if imod(k, 5) < 2 {
                (0.03, 0.055 + 0.03 * canopy)
            } else {
                (0.03, 0.04 + 0.02 * imod(k, 3) as f64)
            }
        }
        Sky::Water => (0.03 + 0.015 * roll, if (wide as f64 * 0.55 + 2.0).sin() > 0.25 { 0.025 } else { 0.0 }),
        Sky::Open => {
            let clump = (wide as f64 * 0.8).sin() + (wide as f64 * 0.35 + 2.0).sin();
            (0.03 + 0.015 * roll, if clump > 0.6 { 0.04 + 0.025 * canopy } else { 0.018 })
        }
    }
}

/// The geometry of the frame: where the road's centre and edge fall at depth t.
#[derive(Clone, Copy)]
pub struct Geometry {
    pub wf: f64,
    pub curve: f64,
}

impl Geometry {
    #[inline]
    pub fn middle(&self, t: f64) -> f64 {
        self.wf * 0.5 + self.curve * pw(1.0 - t, 2.0) * self.wf * 0.30
    }

    #[inline]
    pub fn half(&self, t: f64) -> f64 {
        fmax(1.2, t * self.wf * 0.34)
    }
}

struct GroundMark {
    near: f64,
    far: f64,
    arm: i64,
    inner: f64,
    outer: f64,
    tone: Rgb,
    road_only: bool,
    oval: bool,
    water: bool,
}

impl GroundMark {
    fn band(near: f64, far: f64, arm: i64, inner: f64, outer: f64, tone: Rgb) -> Self {
        GroundMark { near, far, arm, inner, outer, tone, road_only: false, oval: false, water: false }
    }
    fn road_only(near: f64, far: f64, tone: Rgb) -> Self {
        GroundMark { near, far, arm: 0, inner: 0.0, outer: 0.0, tone, road_only: true, oval: false, water: false }
    }
    fn water(near: f64, far: f64, arm: i64, inner: f64, outer: f64, tone: Rgb) -> Self {
        GroundMark { near, far, arm, inner, outer, tone, road_only: false, oval: false, water: true }
    }
    fn oval(centre: f64, half_len: f64, arm: i64, centre_off: f64, half_w: f64, tone: Rgb, water: bool) -> Self {
        GroundMark {
            near: centre - half_len,
            far: centre + half_len,
            arm,
            inner: centre_off,
            outer: half_w,
            tone,
            road_only: false,
            oval: true,
            water,
        }
    }
}

/// A town board or a landmark's name: (rank, ahead, x, y, text, ink, plate).
#[derive(Clone, Debug, PartialEq)]
pub struct Label {
    pub rank: i64,
    pub ahead: f64,
    pub x: i64,
    pub y: i64,
    pub text: String,
    pub ink: Rgb,
    pub plate: Rgb,
}

impl Label {
    pub fn cmp_py(&self, o: &Label) -> std::cmp::Ordering {
        self.rank
            .cmp(&o.rank)
            .then(self.ahead.partial_cmp(&o.ahead).unwrap_or(std::cmp::Ordering::Equal))
            .then(self.x.cmp(&o.x))
            .then(self.y.cmp(&o.y))
            .then(self.text.cmp(&o.text))
            .then(self.ink.cmp(&o.ink))
            .then(self.plate.cmp(&o.plate))
    }
}

/// Everything that stands up, as sorted and drawn back to front.
#[derive(Clone, Copy, Debug)]
pub enum Scene<'a> {
    Slab { kind: Wall, side: i64, offset: f64, height: f64, near: f64, far: f64, width: f64 },
    Face { kind: Wall, side: i64, offset: f64, height: f64, ahead: f64, width: f64 },
    Skyline { mark: &'a Landmark, ahead: f64 },
    Mark { mark: &'a Landmark },
    Tree { side: i64, offset: f64, seed: i64, kind: TreeKind },
    Pole { side: i64, offset: f64, gap: f64 },
    Thing { painter: Painter, side: i64, offset: f64, seed: i64 },
    /// A flat piece of a plan's wall from its near end to its far end: metres ahead, right and along the wall.
    PlanWall { an: f64, dn: f64, un: f64, af: f64, df: f64, uf: f64, style: usize, dim: i64, floor: Option<(f64, f64)> },
    PlanTree { right: f64, seed: i64, kind: TreeKind, size: i64 },
    PlanThing { thing: &'a PlanThing },
    PlanName { name: &'a PlanName },
}

pub struct World<'a> {
    view: &'a RoadView<'a>,
    scene: &'a Scenery,
    geo: Geometry,
    d: f64,
    elapsed: f64,
    sun_left: bool,
    w: i64,
    unit: f64,
    spread: f64,
    pub labels: Vec<Label>,
    wires: HashMap<i64, (f64, f64, f64)>,
    marks: Vec<(f64, &'a Landmark)>,
    sections: Vec<(f64, f64, &'a Section)>,
    fronts: HashMap<(i64, i64), (Option<Rgb>, i64)>,
    fronted: Vec<&'a Landmark>,
    spans: Vec<(f64, &'a Landmark)>,
    /// Inside a ground plan everything is drawn from the plan, in metres right of its centre line;
    /// the rider keeps *offset* metres right of that line.
    plan: Option<&'a Plan>,
    offset: f64,
}

/// Whether a ground plan covers this point of the lap.
fn planned(plan: Option<&Plan>, length: f64, distance: f64) -> bool {
    match plan {
        Some(plan) => plan.covers(distance, length),
        None => false,
    }
}

impl<'a> World<'a> {
    #[allow(clippy::too_many_arguments)]
    pub fn new(pb: &PixelBuffer, view: &'a RoadView<'a>, route: &'a Route, distance: f64, elapsed: f64, geo: Geometry, sun_left: bool) -> Self {
        let scene = route.scenery.as_ref().expect("a course with scenery");
        let scale = fmin(pb.w as f64 / 120.0, pb.h as f64 / 56.0);
        let plan = scene.plan.as_ref();
        let offset = match plan {
            Some(plan) if planned(Some(plan), scene.length, distance) => plan.offset(plan.station(distance, scene.length)),
            _ => 0.0,
        };
        let mut world = World {
            view,
            scene,
            geo,
            d: distance,
            elapsed,
            sun_left,
            w: pb.w,
            unit: 6.0 * scale,
            spread: 4.4 * scale,
            labels: Vec::new(),
            wires: HashMap::new(),
            marks: scene
                .landmarks_ahead(distance, view.far, 12.0)
                .into_iter()
                .filter(|(_, mark)| !planned(plan, scene.length, mark.distance as f64))
                .collect(),
            sections: scene.spans(distance, view.far),
            fronts: HashMap::new(),
            fronted: Vec::new(),
            spans: Vec::new(),
            plan,
            offset,
        };
        // A named building standing in a row of storefronts is drawn as part of the row, in its own colours.
        for &(ahead, mark) in &world.marks {
            if mark.side != 0
                && mark.setback < 16
                && is_front(&mark.kind)
                && (!mark.label.is_empty() || !mark.walls.is_empty())
                && special(mark).is_none()
            {
                let section = scene.at(distance + ahead);
                if section.side(mark.side > 0).cover == Cover::Shops && !section.bridge {
                    let building = trunc_i((distance + ahead) / 7.5);
                    let floors = match mark.floors.min(4) {
                        0 => {
                            if mark.size == "huge" || mark.kind == "apartment" {
                                3
                            } else {
                                2
                            }
                        }
                        f => f,
                    };
                    let lo = building - (mark.size == "huge") as i64;
                    let hi = building + 1 + (mark.size == "large" || mark.size == "huge") as i64;
                    for b in lo..hi {
                        world.fronts.insert((mark.side, b), (colour(&mark.walls), floors));
                    }
                    world.fronted.push(mark);
                }
            }
        }
        // Bridges running alongside are long: keep drawing them until they are well behind.
        world.spans = scene
            .landmarks_ahead(distance, view.far + 140.0, 150.0)
            .into_iter()
            .filter(|(_, m)| m.kind == "bridge" && m.side != 0 && m.setback >= 8 && !planned(plan, scene.length, m.distance as f64))
            .collect();
        world
    }

    // --- geometry -----------------------------------------------------------------------------

    #[inline]
    fn x(&self, t: f64, side: i64, offset: f64, width: f64) -> f64 {
        self.geo.middle(fmin(t, 1.0)) + side as f64 * (self.geo.half(t) * width + self.spread * t * offset)
    }

    fn section(&self, ahead: f64) -> &'a Section {
        for &(_, end, section) in &self.sections {
            if ahead < end {
                return section;
            }
        }
        self.sections[self.sections.len() - 1].2
    }

    /// Whether a ground plan covers this point of the lap.
    #[inline]
    pub fn planned(&self, distance: f64) -> bool {
        planned(self.plan, self.scene.length, distance)
    }

    /// Screen x of a rider *lane* half-roads to the right of the line everyone rides.
    pub fn lane(&self, ahead: f64, t: f64, lane: f64) -> f64 {
        if let Some(plan) = self.plan.filter(|_| self.planned(self.d + ahead)) {
            let along = plan.offset(plan.station(self.d + ahead, self.scene.length)) - self.offset;
            return self.geo.middle(t) + self.spread * t * (along + lane * PLAN_LANE);
        }
        self.geo.middle(t) + lane * self.geo.half(t)
    }

    // --- sky line -----------------------------------------------------------------------------

    /// The far distance: a pale plain or ridge, then a nearer tree line or roofline.
    pub fn backdrop(&self, pb: &mut PixelBuffer, hy: i64, pan: f64) {
        let w = self.w;
        let look = fmin(240.0, self.view.far - 1.0);
        let ahead = self.section(look);
        let city = self.scene.city_near(self.d + look);
        let far_kind = |side: &Side| -> Sky {
            if side.cover == Cover::Woods {
                return Sky::Woods;
            }
            if side.cover == Cover::Campus {
                return Sky::Campus;
            }
            let built = side.cover == Cover::Shops || side.beyond == Beyond::Town;
            if built && city {
                return Sky::Town;
            }
            if built {
                return Sky::Village;
            }
            match side.beyond {
                Beyond::Woods => Sky::Woods,
                Beyond::Treeline => Sky::Treeline,
                Beyond::Hill => Sky::Hill,
                Beyond::Water => Sky::Water,
                Beyond::Town => Sky::Town,
                Beyond::Open | Beyond::Other => Sky::Open,
            }
        };
        let kinds = [far_kind(&ahead.left), far_kind(&ahead.right)];
        let wf = w as f64;
        for x in 0..w {
            let f = fmin(1.0, fmax(0.0, (x as f64 - wf * 0.42) / (wf * 0.16)));
            let u = x as f64 + pan;
            let (mut far, mut near) = (0.0f64, 0.0f64);
            for (weight, kind) in [(1.0 - f, kinds[0]), (f, kinds[1])] {
                if weight > 0.0 {
                    let (a, b) = skyline(kind, u);
                    far += weight * a;
                    near += weight * b;
                }
            }
            let kind = if f < 0.5 { kinds[0] } else { kinds[1] };
            let (far, near) = (round_i(far * hy as f64), round_i(near * hy as f64));
            let ridge = if kind == Sky::Hill { rgb(146, 178, 182) } else { rgb(162, 190, 194) };
            for y in (hy - far).max(0)..hy - near {
                pb.put(x, y, ridge);
            }
            let step = floordiv_py(u, 8.0) as i64;
            let body = match kind {
                Sky::Campus => {
                    let k = hash2(step, 17);
                    if imod(k, 5) < 3 || near < 3 {
                        rgb(120, 156, 144)
                    } else {
                        CAMPUS_SIL[imod(k, 4) as usize]
                    }
                }
                Sky::Town => TOWN[imod(hash2(step, 9), 5) as usize],
                Sky::Village => {
                    let k = hash2(step, 13);
                    if imod(k, 5) < 2 || near < 2 {
                        rgb(122, 158, 146)
                    } else {
                        VILLAGE[imod(k, 5) as usize]
                    }
                }
                Sky::Woods => rgb(104, 144, 128),
                _ => rgb(118, 154, 138),
            };
            let crest = shade_to(body, 0.25, rgb(196, 218, 224));
            for y in (hy - near).max(0)..hy {
                pb.put(x, y, if y == hy - near { crest } else { body });
            }
        }
    }

    /// The land a descending road drops towards, seen over the nearest crest: receding ridges.
    pub fn valley(&self, pb: &mut PixelBuffer, hy: i64, top: i64, pan: f64, period: f64) {
        let far = self.section(self.view.far - 1.0);
        let height = top - hy;
        let count = 2i64.max(5i64.min(idiv(height, 4)));
        let valley_cover = |c: Cover| match c {
            Cover::Lot | Cover::Industrial | Cover::Shops => Cover::Yards,
            other => other,
        };
        let (_, _, l_dark, l_light) = ground_style(valley_cover(far.left.cover));
        let (_, _, r_dark, r_light) = ground_style(valley_cover(far.right.cover));
        let wooded_l = far.left.cover == Cover::Woods || matches!(far.left.beyond, Beyond::Woods | Beyond::Hill);
        let wooded_r = far.right.cover == Cover::Woods || matches!(far.right.beyond, Beyond::Woods | Beyond::Hill);
        let wf = self.w as f64;
        for x in 0..self.w {
            let f = fmin(1.0, fmax(0.0, (x as f64 - wf * 0.25) / (wf * 0.50)));
            let dark = shade_to(l_dark, f, r_dark);
            let light = shade_to(l_light, f, r_light);
            let wooded = if f < 0.5 { wooded_l } else { wooded_r };
            let u = (x as f64 + pan) * TAU / period;
            let mut ridges = vec![hy];
            for k in 1..count {
                let kf = k as f64;
                let wave = 0.5 * ((3 + 2 * k) as f64 * u + 1.9 * kf).sin() + 0.3 * ((8 + 3 * k) as f64 * u + kf).sin();
                let bump = if wooded { imod(hash2(idiv(trunc_i(x as f64 + pan), 2), 31 + k), 2) } else { 0 };
                let line = hy
                    + round_i(height as f64 * pw(kf / count as f64, 0.85) + wave * height as f64 / count as f64 * 0.42)
                    - bump;
                let last = *ridges.last().unwrap();
                ridges.push((last + 1).max((top - 1).min(line)));
            }
            ridges.push(top);
            for k in 0..count {
                let level = 4i64.max(8 - k);
                let body = tint(if k % 2 != 0 { dark } else { shade_to(light, 0.55, dark) }, level);
                let crest = tint(shade_to(light, 0.25, dark), level);
                for y in ridges[k as usize]..ridges[k as usize + 1] {
                    pb.put(x, y, if y == ridges[k as usize] && k != 0 { crest } else { body });
                }
            }
        }
    }

    // --- ground -------------------------------------------------------------------------------

    /// Things painted flat on the ground: side roads, driveways, rails, creeks, ponds.
    fn ground_marks(&self) -> Vec<GroundMark> {
        let mut marks = Vec::new();
        for &(ahead, mark) in &self.marks {
            let kind = mark.kind.as_str();
            let sec = self.section(fmax(0.0, ahead));
            match kind {
                "crossroad" | "t-left" | "t-right" => {
                    if sec.bridge || ahead + 3.0 < 0.5 {
                        continue;
                    }
                    let arms: &[i64] = if kind == "crossroad" { &[-1, 1] } else if kind == "t-left" { &[-1] } else { &[1] };
                    for &arm in arms {
                        marks.push(GroundMark::band(ahead - 3.6, ahead + 3.6, arm, 0.0, 400.0, rgb(92, 92, 86)));
                        marks.push(GroundMark::band(ahead - 3.0, ahead + 3.0, arm, 0.0, 400.0, CROSS_ROAD));
                    }
                }
                "rail" => {
                    // Level grade crossing: gravel ballast off the road, flush crossing deck and slim rails across it.
                    for arm in [-1, 1] {
                        marks.push(GroundMark::band(ahead - 2.2, ahead + 2.2, arm, 0.0, 400.0, rgb(122, 114, 100)));
                    }
                    marks.push(GroundMark::road_only(ahead - 1.6, ahead + 1.6, rgb(96, 94, 92)));
                    for o in [-0.72, 0.72] {
                        marks.push(GroundMark::band(ahead + o - 0.12, ahead + o + 0.12, 0, -1.0, 400.0, rgb(76, 80, 86)));
                    }
                }
                "underpass" => {
                    let (road, median, line) = INTERSTATE;
                    for arm in [-1, 1] {
                        marks.push(GroundMark::band(ahead - 12.0, ahead + 12.0, arm, 0.6, 400.0, road));
                        marks.push(GroundMark::band(ahead - 1.8, ahead + 1.8, arm, 0.6, 400.0, median));
                        for o in [-7.0, 7.0] {
                            marks.push(GroundMark::band(ahead + o - 0.2, ahead + o + 0.2, arm, 0.6, 400.0, line));
                        }
                    }
                }
                "overhead" => marks.push(GroundMark::band(ahead - 8.0, ahead + 8.0, 0, -1.0, 400.0, rgb(62, 64, 66))),
                "creek" | "river" if {
                    let (l, r) = sec.sides();
                    l != "water" && r != "water"
                } =>
                {
                    let (bank_half, water_half) = if kind == "river" { (6.0, 4.2) } else { (3.2, 1.8) };
                    for arm in [-1, 1] {
                        marks.push(GroundMark::band(ahead - bank_half, ahead + bank_half, arm, 1.0, 400.0, rgb(92, 98, 66)));
                        marks.push(GroundMark::band(ahead - water_half - 0.5, ahead + water_half + 0.5, arm, 1.0, 400.0, rgb(84, 78, 60)));
                        marks.push(GroundMark::water(ahead - water_half, ahead + water_half, arm, 1.0, 400.0, rgb(52, 92, 114)));
                    }
                }
                "creek" | "river" => {}
                "pond" => {
                    let size = match mark.size.as_str() {
                        "small" => 8.0,
                        "large" => 20.0,
                        "huge" => 28.0,
                        _ => 14.0,
                    };
                    let off = reach(mark.setback as f64);
                    let half_len = size * 0.5;
                    let half_w = size * 0.45;
                    let centre_off = fmax(2.0 + half_w, off + size * 0.15);
                    marks.push(GroundMark::oval(
                        ahead,
                        half_len + 1.6,
                        mark.side,
                        centre_off,
                        half_w + 1.8,
                        rgb(90, 98, 64),
                        false,
                    ));
                    marks.push(GroundMark::oval(
                        ahead,
                        half_len + 0.6,
                        mark.side,
                        centre_off,
                        half_w + 0.7,
                        rgb(96, 86, 66),
                        false,
                    ));
                    marks.push(GroundMark::oval(
                        ahead,
                        half_len,
                        mark.side,
                        centre_off,
                        half_w,
                        rgb(54, 96, 120),
                        true,
                    ));
                }
                _ if is_drive(kind) && mark.side != 0 && 6 < mark.setback && mark.setback < 65 && ahead > 2.0 && !sec.bridge => {
                    let spec = sec.side(mark.side > 0);
                    if matches!(spec.cover, Cover::Corn | Cover::Woods) {
                        continue;
                    }
                    let (t, _) = self.view.project(ahead);
                    let off = reach(mark.setback as f64);
                    let bx = self.x(t, mark.side, off, road_width(sec.road));
                    let half = 8.0 * self.spread * t; // the building itself may still show when its middle does not
                    if !(-half <= bx && bx < self.w as f64 + half) {
                        continue;
                    }
                    let gravel = if imod(hash2(mark.distance, 5), 3) != 0 { rgb(170, 162, 144) } else { rgb(146, 146, 148) };
                    marks.push(GroundMark::band(ahead - 1.1, ahead + 1.1, mark.side, 0.0, off, gravel));
                }
                _ => {}
            }
        }
        marks
    }

    pub fn ground(&self, pb: &mut PixelBuffer) {
        let (w, spread) = (self.w, self.spread);
        let marks = self.ground_marks();
        let rows = self.view.rows();
        for (index, &(py, t, ahead)) in rows.iter().enumerate() {
            let beyond = if index > 0 { rows[index - 1].2 } else { ahead + 40.0 };
            let z = self.d + ahead;
            let section = self.section(ahead);
            let level = haze_level(t);
            let m = spread * t;
            let mid = self.geo.middle(t);
            if let Some(plan) = self.plan.filter(|_| self.planned(z)) {
                self.plan_row(pb, plan, py, t, ahead, beyond, level, mid, m);
                continue;
            }
            let (left, right);
            {
                let style = road_style(section.road);
                let wide = self.geo.half(t) * style.width;
                left = trunc_i(mid - wide);
                right = trunc_i(mid + wide) + 1;
                for (k, side) in [(0usize, -1i64), (1, 1)] {
                    let spec = if k == 0 { &section.left } else { &section.right };
                    let mut strip = match style.apron {
                        Apron::Walk => 3.0,
                        Apron::Shoulder => 1.6,
                        Apron::None => 0.0,
                    };
                    let gap;
                    if section.bridge {
                        strip = 0.0;
                        gap = 0.5;
                    } else {
                        gap = fmax(spec.edge, strip + if matches!(spec.cover, Cover::Shops | Cover::Lot) { 0.0 } else { 0.6 });
                    }
                    let road_x = if side < 0 { left } else { right };
                    let sm = side as f64 * m;
                    let strip_x = trunc_i(road_x as f64 + sm * strip);
                    let cover_x = trunc_i(road_x as f64 + sm * gap);
                    let spans = if side < 0 {
                        [(0, cover_x), (cover_x, strip_x), (strip_x, road_x)]
                    } else {
                        [(cover_x, w), (strip_x, cover_x), (road_x, strip_x)]
                    };
                    let (a, b) = (spans[0].0.max(0), w.min(spans[0].1));
                    if b > a {
                        // Cap parking lots, industrial yards and shop aprons to a realistic depth with grass/scrub beyond.
                        if matches!(spec.cover, Cover::Lot | Cover::Industrial | Cover::Shops) && !section.bridge {
                            let lot_depth = match spec.cover {
                                Cover::Industrial => 28.0,
                                Cover::Lot => 26.0,
                                _ => 22.0,
                            };
                            let outer_x = trunc_i(road_x as f64 + sm * (gap + lot_depth));
                            let (la, lb, fa, fb) = if side < 0 {
                                (outer_x.max(a), b, a, outer_x.min(b))
                            } else {
                                (a, outer_x.min(b), outer_x.max(a), b)
                            };
                            if fb > fa {
                                let far_cover = if spec.beyond == Beyond::Woods {
                                    Cover::Scrub
                                } else if spec.cover == Cover::Shops {
                                    Cover::Yards
                                } else {
                                    Cover::Meadow
                                };
                                self.cover(pb, py, fa, fb, far_cover, z, mid, m, level, t);
                            }
                            if lb > la {
                                self.cover(pb, py, la, lb, spec.cover, z, mid, m, level, t);
                                if t > 0.08 && 0 <= outer_x && outer_x < w {
                                    pb.put(outer_x, py, tint(shade(ground_style(spec.cover).2, 0.25), level));
                                }
                            }
                        } else {
                            // Soften full-width horizontal cover changes with an organic staggered edge.
                            let mut alt_cover: Option<(Cover, f64, i64)> = None;
                            for &(s0, s1, _) in &self.sections {
                                if ahead >= s0 && ahead < s1 {
                                    if ahead - s0 < 5.0 && s0 > 0.5 {
                                        let prev = self.section(s0 - 0.1).side(k == 1).cover;
                                        if prev != spec.cover && !matches!(spec.cover, Cover::Water) && !matches!(prev, Cover::Water) {
                                            alt_cover = Some((prev, ahead - s0, trunc_i(self.d + s0)));
                                        }
                                    }
                                    break;
                                }
                            }
                            if let Some((prev_cover, dist_past, seed_b)) = alt_cover {
                                self.cover(pb, py, a, b, spec.cover, z, mid, m, level, t);
                                let inv = if m > 0.0 { 1.0 / (m * 4.0) } else { 0.0 };
                                let (_, _, pa, pb_tone) = ground_style(prev_cover);
                                let prev_fill = tint(shade_to(pa, 0.5, pb_tone), level);
                                for x in a..b {
                                    let cell = trunc_i((x as f64 - mid) * inv);
                                    let reach_m = imod(hash2(cell * 17 + k as i64, seed_b), 5) as f64;
                                    if dist_past < reach_m {
                                        pb.put(x, py, prev_fill);
                                    }
                                }
                            } else {
                                self.cover(pb, py, a, b, spec.cover, z, mid, m, level, t);
                            }
                        }
                        if t > 0.1 && 0 <= cover_x && cover_x < w && !matches!(spec.cover, Cover::Shops | Cover::Lot | Cover::Water) {
                            pb.put(cover_x, py, tint(shade(ground_style(spec.cover).2, 0.28), level));
                        }
                    }
                    let (a, b) = (spans[1].0.max(0), w.min(spans[1].1));
                    if b > a {
                        if matches!(spec.cover, Cover::Shops | Cover::Lot) || section.bridge {
                            pb.fill_row(py, a, b, tint(WALK, level));
                        } else {
                            pb.fill_row(py, a, b, tint(VERGE[0], level));
                            if t > 0.12 && m > 0.0 {
                                let fleck = tint(VERGE[1], level);
                                let depth = trunc_i(z / 1.2);
                                for x in a..b {
                                    let cell = trunc_i((x as f64 - mid) / fmax(1.0, m * 1.4));
                                    if imod(hash2(depth * 73 + cell, 19), 5) == 0 {
                                        pb.put(x, py, fleck);
                                    }
                                }
                            }
                        }
                    }
                    let (a, b) = (spans[2].0.max(0), w.min(spans[2].1));
                    if b > a {
                        let tone = if style.apron == Apron::Walk { WALK } else { SHOULDER };
                        pb.fill_row(py, a, b, tint(tone, level));
                    }
                }
                let (a, b) = (left.max(0), w.min(right));
                if b > a {
                    let mut surface = match section.road {
                        Road::Path | Road::Brick if trunc_i(z / 4.0) & 1 != 0 => style.tone_a,
                        _ => style.tone_b,
                    };
                    if section.bridge {
                        surface = shade_to(surface, 0.25, rgb(150, 150, 150));
                    }
                    match section.canopy {
                        Canopy::Tunnel => surface = shade(surface, 0.30),
                        Canopy::Partial => surface = shade(surface, 0.12),
                        Canopy::Open => {}
                    }
                    if matches!(section.road, Road::Path | Road::Brick) || section.bridge {
                        pb.fill_row(py, a, b, tint(surface, level));
                    } else {
                        asphalt(pb, py, a, b, surface, z, beyond - ahead, mid, m, level);
                    }
                    if t > 0.07 && !section.bridge && section.road != Road::Path {
                        // worn wheel tracks and a crumbling edge
                        let track = tint(shade(surface, 0.10), level);
                        let worn = 1i64.max(trunc_i(wide * 0.15));
                        let lanes = if style.centre != Centre::None { [-0.5, 0.5] } else { [-0.4, 0.4] };
                        for lane in lanes {
                            let x = trunc_i(mid + lane * wide - worn as f64 / 2.0);
                            if a <= x && x + worn <= b {
                                pb.fill_row(py, x, x + worn, track);
                            }
                        }
                        if !style.edges {
                            let crumb = tint(shade_to(surface, 0.22, rgb(92, 98, 76)), level);
                            pb.put(a, py, crumb);
                            pb.put(b - 1, py, crumb);
                        }
                    }
                    if section.canopy == Canopy::Tunnel && t > 0.12 {
                        // sun through the leaves
                        let patch = tint(shade_to(surface, 0.30, rgb(150, 150, 130)), level);
                        let cell = trunc_i(z / 2.6);
                        let pw = 1i64.max(trunc_i(m * 0.8));
                        for n in 0..3 {
                            let seed = hash2(cell, n);
                            if imod(seed, 3) != 0 {
                                // A patch clipped at the road edge keeps its full width.
                                let cx = a.max(trunc_i(mid + (imod(seed, 200) as f64 / 100.0 - 1.0) * wide * 0.9));
                                for x in cx..b.min(cx + pw) {
                                    pb.put(x, py, patch);
                                }
                            }
                        }
                    }
                    let line = 1i64.max(trunc_i(m * 0.25));
                    if style.edges && t > 0.05 {
                        let white = tint(rgb(234, 234, 226), level);
                        for x in 0i64.max(left + line)..w.min(left + 2 * line) {
                            pb.put(x, py, white);
                        }
                        for x in 0i64.max(right - 2 * line)..w.min(right - line) {
                            pb.put(x, py, white);
                        }
                    }
                    if style.centre == Centre::Double || (style.centre == Centre::Dash && imod(trunc_i(z / 4.5), 2) == 0) {
                        let yellow = tint(YELLOW_PAINT, level);
                        let start = trunc_i(mid - line as f64 / 2.0);
                        // Up close a double line is two lines.
                        let split = style.centre == Centre::Double && line >= 2;
                        let (from, to) = if split { (start - 1, start + line + 1) } else { (start, start + line) };
                        for x in 0i64.max(from)..w.min(to) {
                            if !split || x < start + (line - 1) / 2 || x > start + line / 2 {
                                pb.put(x, py, yellow);
                            }
                        }
                    }
                    if style.apron == Apron::Walk && t > 0.08 {
                        let kerb = tint(rgb(206, 202, 190), level);
                        for x in [left - 1, right] {
                            if 0 <= x && x < w {
                                pb.put(x, py, kerb);
                            }
                        }
                    }
                }
            }
            for gm in &marks {
                if gm.near < beyond && gm.far > ahead {
                    let fill = tint(gm.tone, level);
                    if gm.road_only {
                        let (xa, xb) = (left.max(0), w.min(right));
                        if xb > xa {
                            pb.fill_row(py, xa, xb, fill);
                        }
                        continue;
                    }
                    let sides: &[i64] = if gm.arm == 0 { &[-1, 1] } else if gm.arm < 0 { &[-1] } else { &[1] };
                    for &side in sides {
                        let (xa, xb);
                        if gm.oval {
                            let half_len = fmax(0.1, (gm.far - gm.near) * 0.5);
                            let mid_z = (gm.near + gm.far) * 0.5;
                            let row_z = fmin(gm.far, fmax(gm.near, (ahead + fmin(beyond, ahead + 2.0)) * 0.5));
                            let u = (row_z - mid_z) / half_len;
                            if u.abs() >= 1.0 {
                                continue;
                            }
                            let span = gm.outer * (1.0 - u * u).sqrt();
                            let lo_off = fmax(1.2, gm.inner - span);
                            let hi_off = gm.inner + span;
                            let base = if side < 0 { left } else { right } as f64;
                            let sm = side as f64 * m;
                            let (p, q) = (trunc_i(base + sm * lo_off), trunc_i(base + sm * hi_off));
                            xa = p.min(q);
                            xb = p.max(q);
                        } else if gm.inner < 0.0 {
                            // straight across the road too
                            if side < 0 {
                                xa = 0;
                                xb = trunc_i(mid);
                            } else {
                                xa = trunc_i(mid);
                                xb = w;
                            }
                        } else {
                            let base = if side < 0 { left } else { right } as f64;
                            let sm = side as f64 * m;
                            let (p, q) = (trunc_i(base + sm * gm.inner), trunc_i(base + sm * gm.outer));
                            xa = p.min(q);
                            xb = p.max(q);
                        }
                        let (xa, xb) = (xa.max(0), w.min(xb + 1));
                        if xb > xa {
                            pb.fill_row(py, xa, xb, fill);
                            if gm.water && t > 0.08 && xb - xa > 4 {
                                let seed = hash2(trunc_i(z * 1.7), side * 13);
                                let gx = trunc_i(mid + side as f64 * m * (6 + imod(seed >> 3, 60)) as f64);
                                if imod(seed, 3) == 0 && gx > xa {
                                    pb.fill_row(py, gx, xb.min(gx + 2), tint(rgb(138, 174, 192), level));
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    /// One screen row of a ground plan: runs of surface, measured from the plan's centre line.
    #[allow(clippy::too_many_arguments)]
    fn plan_row(&self, pb: &mut PixelBuffer, plan: &Plan, py: i64, t: f64, ahead: f64, beyond: f64, level: i64, mid: f64, m: f64) {
        let w = self.w;
        let station = plan.station(self.d + ahead, self.scene.length);
        let span = beyond - ahead; // metres of ride this row of pixels covers: the further, the coarser the copy
        let depth = if span < 1.0 {
            0
        } else if span < 4.0 {
            1
        } else if span < 16.0 {
            2
        } else {
            3
        };
        let mut slid = Vec::new();
        let (ends, codes) = plan.edges(depth, station, &mut slid);
        let origin = mid - m * self.offset;
        let mut at = w.min(0i64.max(trunc_i(origin - m * plan.levels[depth].half)));
        if at > 0 {
            self.plan_fill(pb, py, 0, at, PLAN_LAWN, station, span, origin, m, level, t);
        }
        let mut before: Option<u8> = None;
        let kerb = if t > 0.1 { Some(tint(shade(PLAN_GROUND[PLAN_LAWN as usize].2, 0.28), level)) } else { None };
        let soft = |code: u8| matches!(code, PLAN_FLOWERS | PLAN_SHRUBS | PLAN_MULCH);
        for (index, &code) in codes.iter().enumerate() {
            let end = w.min(0i64.max(trunc_i(origin + m * ends[index])));
            if end > at {
                self.plan_fill(pb, py, at, end, code, station, span, origin, m, level, t);
                // A dark edge where lawn meets paving.
                if let (Some(kerb), Some(before)) = (kerb, before) {
                    if at > 0 && (code == PLAN_LAWN) != (before == PLAN_LAWN) && !soft(code) && !soft(before) {
                        pb.put(if code == PLAN_LAWN { at } else { at - 1 }, py, kerb);
                    }
                }
                at = end;
            }
            before = Some(code);
        }
        if at < w {
            self.plan_fill(pb, py, at, w, PLAN_LAWN, station, span, origin, m, level, t);
        }
        for mark in plan.marks_at(station) {
            let tone = tint(if mark.yellow { YELLOW_PAINT } else { WHITE_PAINT }, level);
            let faint = if mark.width * m < 0.7 { 0.45 } else { 0.9 }; // thinner than a pixel
            let mut stroke = |from: f64, to: f64, alpha: f64| {
                let (a, b) = (origin + m * from, origin + m * to);
                let a = trunc_i(fmin(fmax(a, -1.0), w as f64));
                for x in a.max(0)..trunc_i(fmin(fmax(b, 0.0), w as f64)).max(a + 1).min(w) {
                    pb.blend_px(x, py, tone, alpha);
                }
            };
            if matches!(mark.paint, Paint::Zebra | Paint::Ladder) {
                let (left, right) = (fmin(mark.d0, mark.d1), fmax(mark.d0, mark.d1));
                if mark.paint == Paint::Ladder {
                    if span > 0.8 {
                        stroke(left, right, 0.45);
                    } else if imod(trunc_i(station / 0.6 + 4096.0), 2) == 0 {
                        stroke(left, right, 0.9);
                    }
                } else if m < 1.8 {
                    stroke(left, right, 0.45);
                } else {
                    let mut at = left + 0.3;
                    while at + 0.6 <= right {
                        stroke(at, at + 0.6, 0.9);
                        at += 1.2;
                    }
                }
                continue;
            }
            let middle = mark.d0 + (mark.d1 - mark.d0) * (station - mark.s0) / fmax(0.01, mark.s1 - mark.s0);
            let half = mark.width / 2.0;
            // Far off, a line that cuts across the view would break into loose dots.
            if m < 2.5 && (mark.d1 - mark.d0).abs() > 0.15 * (mark.s1 - mark.s0).abs() {
                continue;
            }
            match mark.paint {
                Paint::Dash if span < 3.0 => {
                    if fmod_py(station, 9.0) < 3.0 {
                        stroke(middle - half, middle + half, faint);
                    }
                }
                Paint::Dash => stroke(middle - half, middle + half, faint * 0.4),
                Paint::Double if m * 0.3 >= 2.0 => {
                    stroke(middle - 0.22, middle - 0.22 + mark.width, faint);
                    stroke(middle + 0.22 - mark.width, middle + 0.22, faint);
                }
                Paint::Double => stroke(middle - 0.12, middle + 0.12, 0.85),
                _ => stroke(middle - half, middle + half, faint),
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn plan_fill(&self, pb: &mut PixelBuffer, py: i64, a: i64, b: i64, code: u8, station: f64, span: f64, origin: f64, m: f64, level: i64, t: f64) {
        let (pattern, size, tone_a, tone_b) = PLAN_GROUND[code as usize];
        let band = trunc_i(station / size) & 1;
        match pattern {
            PlanPattern::Flat => pb.fill_row(py, a, b, tint(tone_a, level)),
            PlanPattern::Asphalt => asphalt(pb, py, a, b, tone_a, station, span, origin, m, level),
            PlanPattern::Slabs => blocks(pb, py, a, b, [tone_a, tone_b, lighten(tone_a, 0.04)], size, station, span, origin, m, level, code as i64),
            PlanPattern::Z => pb.fill_row(py, a, b, tint(if band != 0 { tone_a } else { tone_b }, level)),
            PlanPattern::Speck => {
                pb.fill_row(py, a, b, tint(tone_a, level));
                if t >= 0.09 {
                    let inv = 1.0 / fmax(2.0, m * size);
                    let fleck = tint(tone_b, level);
                    let gold = if code == PLAN_FLOWERS { tint(rgb(244, 214, 92), level) } else { fleck };
                    let cell = trunc_i(station / size) * 97;
                    for x in a..b {
                        let k = hash2(cell + ((x as f64 - origin) * inv).floor() as i64, 41 + code as i64);
                        if imod(k, 3) == 0 {
                            pb.put(x, py, if imod(k, 5) == 1 { gold } else { fleck });
                        }
                    }
                }
            }
            PlanPattern::X | PlanPattern::Check => {
                if m * size < 2.0 {
                    let tone = if pattern == PlanPattern::X {
                        shade_to(tone_a, 0.5, tone_b)
                    } else if band != 0 {
                        tone_a
                    } else {
                        tone_b
                    };
                    pb.fill_row(py, a, b, tint(tone, level));
                } else {
                    let (first, second) = (tint(tone_a, level), tint(tone_b, level));
                    let inv = 1.0 / (m * size);
                    let band = if pattern == PlanPattern::X { 0 } else { band };
                    for x in a..b {
                        let cell = ((x as f64 - origin) * inv).floor() as i64 + band;
                        pb.put(x, py, if cell & 1 != 0 { first } else { second });
                    }
                }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn cover(&self, pb: &mut PixelBuffer, y: i64, a: i64, b: i64, cover: Cover, z: f64, mid: f64, m: f64, level: i64, t: f64) {
        let (pattern, stripe, tone_a, tone_b) = ground_style(cover);
        match pattern {
            Pattern::Rows => {
                if m * stripe >= 2.0 {
                    let (first, second) = (tint(tone_a, level), tint(tone_b, level));
                    let inv = 1.0 / (m * stripe);
                    for x in a..b {
                        pb.put(x, y, if trunc_i((x as f64 - mid) * inv) & 1 != 0 { first } else { second });
                    }
                } else {
                    pb.fill_row(y, a, b, tint(shade_to(tone_a, 0.5, tone_b), level));
                }
            }
            Pattern::Bands => {
                if cover == Cover::Woods {
                    let base = tint(tone_a, level);
                    let mid_g = tint(tone_b, level);
                    let lit_g = tint(rgb(48, 92, 50), level);
                    let shade_g = tint(rgb(20, 48, 28), level);
                    pb.fill_row(y, a, b, base);
                    // A far hillside shows whole crowns, not leaves.
                    let clump = if t < 0.12 { 14.0 } else { 3.5 };
                    let depth = trunc_i(z / clump);
                    let inv = 1.0 / fmax(4.0, m * clump);
                    for x in a..b {
                        let cell = trunc_i((x as f64 - mid) * inv);
                        let k = hash2(depth * 71 + cell, 43);
                        match imod(k, 5) {
                            0 if t >= 0.12 => pb.put(x, y, lit_g),
                            0 | 1 | 2 => pb.put(x, y, mid_g),
                            3 => pb.put(x, y, shade_g),
                            _ => {}
                        }
                    }
                } else if matches!(cover, Cover::Lot | Cover::Industrial) {
                    pb.fill_row(y, a, b, tint(tone_a, level));
                    if t > 0.1 && m > 0.0 {
                        let patch = tint(tone_b, level);
                        let depth = trunc_i(z / 2.2);
                        let inv = 1.0 / fmax(1.0, m * 2.4);
                        for x in a..b {
                            let cell = trunc_i((x as f64 - mid) * inv);
                            if imod(hash2(depth * 53 + cell, 29), 4) == 0 {
                                pb.put(x, y, patch);
                            }
                        }
                    }
                } else {
                    pb.fill_row(y, a, b, tint(if trunc_i(z / stripe) & 1 != 0 { tone_a } else { tone_b }, level));
                    if cover == Cover::Water && t > 0.1 {
                        for side in [-1, 1] {
                            let seed = hash2(trunc_i(z * 1.7), side);
                            let x = trunc_i(mid + side as f64 * m * (4 + imod(seed >> 3, 50)) as f64);
                            if imod(seed, 2) == 0 && a <= x && x < b {
                                pb.fill_row(y, x, b.min(x + 3), tint(rgb(176, 208, 224), level));
                            }
                        }
                    }
                }
            }
            Pattern::Tufts => {
                let base = if trunc_i(z / stripe) & 1 != 0 { tone_a } else { shade_to(tone_a, 0.07, tone_b) };
                pb.fill_row(y, a, b, tint(base, level));
                if t < 0.1 || m <= 0.0 {
                    return;
                }
                // Tufts sit at fixed spots on the ground, so they slide towards the rider.
                let depth = trunc_i(z / 0.8);
                let tuft = tint(shade_to(tone_a, 0.6, tone_b), level);
                let wide = if m > 2.2 { 2 } else { 1 };
                for cell in trunc_i((a as f64 - mid) / m / 5.0)..trunc_i((b as f64 - mid) / m / 5.0) + 1 {
                    let k = hash2(depth * 131 + cell, 7);
                    if imod(k, 3) != 0 {
                        continue;
                    }
                    let x = trunc_i(mid + (cell as f64 + imod(k >> 4, 16) as f64 / 16.0) * 5.0 * m);
                    if a <= x && x + wide <= b {
                        let mut tone = tuft;
                        if cover == Cover::Meadow && imod(k, 5) == 0 {
                            tone = tint(if k & 64 != 0 { rgb(238, 220, 118) } else { rgb(236, 240, 244) }, level);
                        }
                        pb.fill_row(y, x, x + wide, tone);
                    }
                }
            }
        }
    }

    // --- things standing on the ground ----------------------------------------------------------

    fn walls(&self, section: &Section, k: usize) -> Vec<(Wall, f64, f64)> {
        let spec = if k == 0 { &section.left } else { &section.right };
        if section.bridge {
            let mut out = Vec::new();
            let woods = spec.cover == Cover::Woods;
            if woods {
                out.push((Wall::Woods, fmax(6.0, spec.edge) + WOODS_BACKSET, WOODS_FULL));
            }
            let rail = woods || matches!(section.road, Road::Lane | Road::Path);
            out.push((if rail { Wall::Guardrail } else { Wall::Parapet }, 0.5, 1.1));
            return out;
        }
        match spec.cover {
            Cover::Woods => vec![(Wall::Woods, spec.edge + WOODS_BACKSET, WOODS_FULL)],
            Cover::Corn => vec![(Wall::Corn, spec.edge, 2.5)],
            Cover::Shops => vec![(if section.city { Wall::Facade } else { Wall::Shopfront }, fmax(2.5, spec.edge), 1.0)],
            Cover::Pasture => vec![(Wall::Fence, fmax(1.5, spec.edge - 0.5), 1.3)],
            _ => vec![],
        }
    }

    /// Everything that stands up, as (metres ahead, payload) for back-to-front drawing.
    pub fn sprites(&self) -> Vec<(f64, Scene<'a>)> {
        let far = self.view.far;
        let mut out = Vec::new();
        let mut gaps: [Vec<(f64, f64)>; 2] = [Vec::new(), Vec::new()]; // left, right
        let gi = |side: i64| if side < 0 { 0usize } else { 1 };
        for &(ahead, mark) in &self.marks {
            let kind = mark.kind.as_str();
            if matches!(kind, "crossroad" | "t-left" | "t-right") {
                let arms: &[i64] = if kind == "crossroad" { &[-1, 1] } else if kind == "t-left" { &[-1] } else { &[1] };
                for &arm in arms {
                    gaps[gi(arm)].push((ahead - 5.0, ahead + 5.0));
                }
            } else if mark.side != 0 && mark.setback < 30 && (special(mark).is_some() || is_standout(kind)) {
                // A building worth recognising interrupts the row of ordinary storefronts.
                let painter = special(mark).or_else(|| Painter::get(kind)).unwrap_or(Painter::House);
                let wide = painter.half();
                gaps[gi(mark.side)].push((ahead - wide - 2.0, ahead + wide + 2.0));
            }
        }
        // Continuous walls, cut into slabs that sort among the other sprites.
        // Walls start a little behind the rider, or the corner of the eye would see round them.
        let mut runs = vec![(SLABS[0], 0.0, self.sections[0].2)];
        runs.extend(self.sections.iter().copied());
        for &(start, end, section) in &runs {
            let width = road_width(section.road);
            for (k, side) in [(0usize, -1i64), (1, 1)] {
                for (kind, offset, height) in self.walls(section, k) {
                    for pair in SLABS.windows(2) {
                        let (near, beyond) = (pair[0], pair[1]);
                        let (a, b) = (fmax(start, near), fmin(fmin(end, beyond), far));
                        if b - a <= 1e-6 {
                            continue;
                        }
                        if kind == Wall::Woods {
                            let centre = (a + b) / 2.0;
                            let back = if gaps[gi(side)].iter().any(|&(lo, hi)| lo < centre && centre < hi) { 18.0 } else { 0.0 };
                            out.push((b, Scene::Slab { kind, side, offset: offset + back, height, near: a, far: b, width }));
                            continue;
                        }
                        let mut pieces = vec![(a, b)];
                        for &(lo, hi) in &gaps[gi(side)] {
                            let mut nxt = Vec::new();
                            for (pa, pb) in pieces {
                                if hi <= pa || lo >= pb {
                                    nxt.push((pa, pb));
                                } else {
                                    if lo > pa {
                                        nxt.push((pa, lo));
                                    }
                                    if hi < pb {
                                        nxt.push((hi, pb));
                                    }
                                }
                            }
                            pieces = nxt;
                        }
                        for (pa, pb) in pieces {
                            if pb - pa > 1e-6 {
                                out.push((pb, Scene::Slab { kind, side, offset, height, near: pa, far: pb, width }));
                            }
                        }
                    }
                }
            }
        }
        // Where a wood or a cornfield begins, its end stands across the view like a wall; where a row of
        // storefronts begins, or starts again across a side street, so does the side of its first building.
        for pair in self.sections.windows(2) {
            let (before, (start, _, section)) = (pair[0].2, pair[1]);
            if !(0.5 < start && start < far) {
                continue;
            }
            for (k, side) in [(0usize, -1i64), (1, 1)] {
                let had: Vec<Wall> = self.walls(before, k).into_iter().map(|w| w.0).collect();
                for (kind, offset, height) in self.walls(section, k) {
                    if matches!(kind, Wall::Woods | Wall::Corn | Wall::Facade | Wall::Shopfront) && !had.contains(&kind) {
                        out.push((start, Scene::Face { kind, side, offset, height, ahead: start, width: road_width(section.road) }));
                    }
                }
            }
        }
        for (gindex, side) in [(0usize, -1i64), (1, 1)] {
            let spans = &gaps[gindex];
            for &(_, hi) in spans {
                if !(0.5 < hi && hi < far) || spans.iter().any(|&(p, q)| p < hi && hi < q) {
                    continue;
                }
                let section = self.section(hi);
                for (kind, offset, height) in self.walls(section, if side < 0 { 0 } else { 1 }) {
                    if kind.is_front() {
                        out.push((hi, Scene::Face { kind, side, offset, height, ahead: hi, width: road_width(section.road) }));
                    }
                }
            }
        }
        for &(ahead, mark) in &self.spans {
            let length = match mark.size.as_str() {
                "small" => 60.0,
                "medium" => 120.0,
                "large" => 200.0,
                "huge" => 260.0,
                _ => 160.0,
            };
            let (kind, height) = if lower(&mark.label).contains("rail") { (Wall::Truss, 9.0) } else { (Wall::Girder, 6.5) };
            let width = road_width(self.section(fmax(0.0, ahead)).road);
            for pair in SLABS.windows(2) {
                let (near, beyond) = (pair[0], pair[1]);
                let (a, b) = (fmax(ahead - length / 2.0, near), fmin(fmin(ahead + length / 2.0, beyond), far));
                if b - a >= 0.05 {
                    out.push((
                        b,
                        Scene::Slab { kind, side: mark.side, offset: reach(mark.setback as f64), height, near: a, far: b, width },
                    ));
                }
            }
        }
        self.decor(far, &mut out);
        if let Some(plan) = self.plan {
            self.plan_sprites(plan, far, &mut out);
        }
        for (ahead, mark) in self.scene.landmarks_ahead(self.d, 2600.0, 0.0) {
            if ahead <= 1.0 || self.planned(mark.distance as f64) {
                continue;
            }
            if is_tall(&mark.kind) && (mark.setback > 160 || ahead > far) {
                let depth = crate::pymath_hypot::hypot(ahead, mark.setback as f64);
                if depth < 2600.0 {
                    out.push((depth, Scene::Skyline { mark, ahead }));
                }
            } else if ahead < far && (mark.kind != "pond" || !mark.label.is_empty()) {
                out.push((ahead, Scene::Mark { mark }));
            }
        }
        out
    }

    /// Whether a roadside tree or prop at `(ahead, side, offset)` would stand in a side road,
    /// driveway, crossing or building footprint.
    fn blocked_decor(&self, ahead: f64, side: i64, offset: f64) -> bool {
        for &(ma, mark) in &self.marks {
            let dz = (ahead - ma).abs();
            if dz > 18.0 {
                continue;
            }
            match mark.kind.as_str() {
                "crossroad" if dz < 6.5 => return true,
                "t-left" if side < 0 && dz < 6.5 => return true,
                "t-right" if side > 0 && dz < 6.5 => return true,
                "rail" | "creek" | "river" | "underpass" | "overhead" if dz < 5.5 => return true,
                kind if mark.side == side => {
                    let off = reach(mark.setback as f64);
                    if is_drive(kind) && dz < 3.5 && offset <= off + 2.0 {
                        return true;
                    }
                    if !is_sign(kind) && !is_crossing(kind) {
                        let painter = special(mark).or_else(|| Painter::get(kind)).unwrap_or(Painter::House);
                        let half = painter.half() + 2.5;
                        let depth = painter.depth() + 3.5;
                        if dz < half && (offset - off).abs() < depth {
                            return true;
                        }
                    }
                }
                _ => {}
            }
        }
        false
    }

    /// Whether a parked car at *ahead* would sit on or right in front of a crossing or junction.
    fn near_crossing(&self, ahead: f64) -> bool {
        self.marks
            .iter()
            .any(|&(ma, mark)| (ahead - ma).abs() < 11.0 && is_crossing(&mark.kind))
    }

    /// Pole offset on *side* at lap position *at*, or None if no pole stands there.
    fn pole_offset(&self, at: f64, side: i64) -> Option<f64> {
        if !(0.0 <= at && at < self.scene.length) || self.planned(at) {
            return None;
        }
        let section = self.scene.at(at);
        if section.bridge {
            return None;
        }
        let has = match section.poles {
            Poles::Both => true,
            Poles::Left => side < 0,
            Poles::Right => side > 0,
            Poles::None => false,
        };
        if !has {
            return None;
        }
        let spec = if side < 0 { &section.left } else { &section.right };
        Some(fmax(1.6, fmin(3.6, spec.edge - 0.6)))
    }

    /// Trees, poles, bales, parked cars: placed on a lap-fixed grid so they never swim.
    fn decor(&self, far: f64, out: &mut Vec<(f64, Scene<'a>)>) {
        let length = self.scene.length;
        let station = fmod_py(self.d, length);
        let spacing = 6.0;
        for start in [station, station - length, station + length] {
            let first = 0i64.max(((start - 4.5) / spacing).floor() as i64);
            let last = ((length / spacing).ceil() as i64).min(((start + far) / spacing).floor() as i64 + 1);
            for i in first..last {
                for (k, side) in [(0usize, -1i64), (1, 1)] {
                    let seed = hash2(i, side + 7);
                    let at = i as f64 * spacing + imod(seed, 6) as f64;
                    let ahead = at - start;
                    if !(-4.0 < ahead && ahead <= far) || at >= length || self.planned(at) {
                        continue;
                    }
                    let section = self.scene.at(at);
                    let spec = if k == 0 { &section.left } else { &section.right };
                    let cover = spec.cover;
                    let urban = matches!(section.road, Road::Street | Road::Avenue | Road::Brick);
                    let thing = |painter, offset, seed| Scene::Thing { painter, side, offset, seed };
                    if section.bridge {
                        if ahead > 0.5
                            && ((imod(seed, 5) == 0 && (urban || section.road == Road::Path))
                                || (section.road == Road::Highway && imod(seed, 9) == 0))
                        {
                            out.push((ahead, thing(Painter::Lamp, 0.2, 0))); // town and pedestrian bridges are lit
                        }
                        continue;
                    }
                    let tree = |offset, kind| Scene::Tree { side, offset, seed, kind };
                    if cover == Cover::Woods {
                        if ahead < 190.0 || imod(seed, 2) == 0 {
                            let off = fmax(2.0, spec.edge + imod(seed >> 4, 6) as f64 - 1.0);
                            if !self.blocked_decor(ahead, side, off) {
                                let kind = if imod(seed, 7) == 0 { TreeKind::Pine } else { TreeKind::Oak };
                                out.push((ahead, tree(off, kind)));
                            }
                        }
                    } else if spec.line && imod(seed, 2) == 0 {
                        let off = fmax(2.0, spec.edge * 0.5 + 1.5);
                        if !self.blocked_decor(ahead, side, off) {
                            out.push((ahead, tree(off, TreeKind::Oak)));
                        }
                    } else if matches!(cover, Cover::Lawn | Cover::Yards | Cover::Campus | Cover::Golf | Cover::Cemetery)
                        && imod(seed, if cover == Cover::Campus { 5 } else { 9 }) == 0
                    {
                        let off = spec.edge + 2.0 + imod(seed >> 3, 28) as f64;
                        if !self.blocked_decor(ahead, side, off) {
                            let kind = if imod(seed, 3) == 0 { TreeKind::Pine } else { TreeKind::Maple };
                            out.push((ahead, tree(off, kind)));
                        }
                    } else if cover == Cover::Scrub && imod(seed, 3) == 0 {
                        let off = spec.edge + imod(seed >> 3, 20) as f64;
                        if !self.blocked_decor(ahead, side, off) {
                            let kind = if imod(seed, 2) != 0 { TreeKind::Bush } else { TreeKind::Maple };
                            out.push((ahead, tree(off, kind)));
                        }
                    } else if matches!(cover, Cover::Meadow | Cover::Marsh) && imod(seed, 8) == 0 {
                        let off = spec.edge + 2.0 + imod(seed >> 3, 30) as f64;
                        if !self.blocked_decor(ahead, side, off) {
                            out.push((ahead, tree(off, TreeKind::Bush)));
                        }
                    } else if ahead > 0.5 && cover == Cover::Hay && imod(seed, 9) == 0 {
                        let off = spec.edge + 4.0 + imod(seed >> 3, 40) as f64;
                        if !self.blocked_decor(ahead, side, off) {
                            out.push((ahead, thing(Painter::Bale, off, 0)));
                        }
                    } else if ahead > 0.5 && cover == Cover::Pasture && imod(seed, 13) == 0 {
                        let off = spec.edge + 5.0 + imod(seed >> 3, 30) as f64;
                        if !self.blocked_decor(ahead, side, off) {
                            out.push((ahead, thing(Painter::Cow, off, seed)));
                        }
                    } else if ahead > 0.5 && cover == Cover::Cemetery && imod(seed, 2) == 0 {
                        out.push((ahead, thing(Painter::Stone, spec.edge + 2.0 + imod(seed >> 3, 22) as f64, seed)));
                    } else if ahead > 0.5 && cover == Cover::Lot && imod(seed, 2) == 0 {
                        out.push((ahead, thing(Painter::Car, spec.edge + 3.0 + imod(seed >> 3, 4) as f64 * 5.5, seed)));
                    }
                    if urban && matches!(cover, Cover::Shops | Cover::Yards | Cover::Campus) {
                        if ahead > 0.5 && imod(seed, 5) == 1 && cover != Cover::Campus && !self.near_crossing(ahead) {
                            out.push((ahead, thing(Painter::Car, -1.3, seed)));
                        } else if ahead > 0.5 && imod(seed, 7) == 3 {
                            out.push((ahead, thing(Painter::Lamp, 1.0, 0)));
                        } else if imod(seed, 6) == 2 && cover == Cover::Shops && !self.blocked_decor(ahead, side, 1.8) {
                            out.push((ahead, tree(1.8, TreeKind::Street)));
                        }
                    }
                }
            }
            let pole_gap = 46.0;
            for i in 0i64.max((start / pole_gap).floor() as i64)..((start + far) / pole_gap).floor() as i64 + 1 {
                let at = i as f64 * pole_gap;
                let ahead = at - start;
                if !(1.0 < ahead && ahead <= far) || at >= length || self.planned(at) {
                    continue;
                }
                let section = self.scene.at(at);
                if section.bridge || section.poles == Poles::None {
                    continue;
                }
                let sides: &[i64] = match section.poles {
                    Poles::Both => &[-1, 1],
                    Poles::Left => &[-1],
                    _ => &[1],
                };
                for &side in sides {
                    let spec = if side < 0 { &section.left } else { &section.right };
                    out.push((ahead, Scene::Pole { side, offset: fmax(1.6, fmin(3.6, spec.edge - 0.6)), gap: pole_gap }));
                }
            }
        }
        for &(ahead, mark) in &self.marks {
            if matches!(mark.kind.as_str(), "house" | "farmhouse" | "mobile_home")
                && mark.setback > 9
                && 1.0 < ahead
                && ahead < 200.0
                && matches!(self.section(ahead).road, Road::Lane | Road::Road | Road::Highway)
            {
                out.push((ahead + 2.2, Scene::Thing { painter: Painter::Mailbox, side: mark.side, offset: 1.4, seed: 0 }));
            }
        }
    }

    /// The walls and standing things of a ground plan, by metres ahead of the rider.
    fn plan_sprites(&self, plan: &'a Plan, far: f64, out: &mut Vec<(f64, Scene<'a>)>) {
        // Just past the plan its last walls are still in view; otherwise it is the plan's next start that counts.
        let mut start = plan.station(self.d, self.scene.length);
        let past = fmod_py(self.d, self.scene.length);
        if past >= plan.end && past + SLABS[0] < plan.end {
            start = past;
        }
        let (lo, hi) = (start + SLABS[0], start + far);
        if hi <= plan.start || lo >= plan.end {
            return;
        }
        let off = self.offset;
        // (how far to the side, near end, far end, style, dim)
        let mut seen: Vec<(f64, (f64, f64, f64), (f64, f64, f64), usize, i64, Option<(f64, f64)>)> = Vec::new();
        for wall in &plan.walls[bisect_left(&plan.wall_ends, lo)..] {
            let (s0, d0, s1, d1) = (wall.s0, wall.d0, wall.s1, wall.d1);
            if fmin(s0, s1) >= hi {
                if fmax(s0, s1) - plan.reach >= hi {
                    break;
                }
                continue;
            }
            let (a0, a1) = (s0 - start, s1 - start);
            if (a1 - a0) * (off - d0) + (d1 - d0) * (NEAR + a0) <= 0.0 {
                continue; // its outside faces away from the rider
            }
            // Outward normal is (-(d1 - d0), a1 - a0). A wall facing the rider is in half light;
            // one alongside is lit or shaded by the sun according to which side its outside faces.
            let (na, nd) = (-(d1 - d0), a1 - a0);
            let dim = if na.abs() > nd.abs() {
                1
            } else if (nd < 0.0) == self.sun_left {
                0
            } else {
                2
            };
            let (near, beyond) = if a0 <= a1 { ((a0, d0, wall.u0), (a1, d1, wall.u1)) } else { ((a1, d1, wall.u1), (a0, d0, wall.u0)) };
            seen.push((((d0 + d1) / 2.0 - off).abs(), near, beyond, wall.style, dim, wall.floor));
        }
        // Painted from the far end of the sight line to the near: among equals, the outermost first.
        seen.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal)); // stable, like sort(reverse=True)
        for &(_, (an, dn, un), (af, df, uf), style, dim, floor) in &seen {
            let depth = af - an;
            if depth < 0.05 {
                if SLABS[0] < af && an < far {
                    out.push((af, Scene::PlanWall { an, dn, un, af, df, uf, style, dim, floor }));
                }
                continue;
            }
            for pair in SLABS.windows(2) {
                let (a, b) = (fmax(an, pair[0]), fmin(fmin(af, pair[1]), far));
                if b - a <= 1e-6 {
                    continue;
                }
                let (fa, fb) = ((a - an) / depth, (b - an) / depth);
                out.push((
                    b,
                    Scene::PlanWall {
                        an: a,
                        dn: dn + (df - dn) * fa,
                        un: un + (uf - un) * fa,
                        af: b,
                        df: dn + (df - dn) * fb,
                        uf: un + (uf - un) * fb,
                        style,
                        dim,
                        floor,
                    },
                ));
            }
        }
        for thing in &plan.things[bisect_left(&plan.thing_stations, start - 4.0)..] {
            let ahead = thing.station - start;
            if ahead > far {
                break;
            }
            match thing.kind {
                PlanKind::Tree(kind) => {
                    if kind != TreeKind::Bush || ahead < 150.0 {
                        out.push((ahead, Scene::PlanTree { right: thing.right, seed: thing.variant, kind, size: thing.size }));
                    }
                }
                _ => out.push((ahead, Scene::PlanThing { thing })),
            }
        }
        for name in &plan.names {
            let ahead = name.station - start;
            if 6.0 < ahead && ahead < 90.0 {
                out.push((ahead, Scene::PlanName { name }));
            }
        }
    }

    /// Draw one sprite; *ahead* is the depth it was sorted by.
    pub fn draw(&mut self, pb: &mut PixelBuffer, ahead: f64, payload: &Scene<'a>) {
        match *payload {
            Scene::Slab { kind, side, offset, height, near, far, width } => return self.slab(pb, kind, side, offset, height, near, far, width),
            Scene::Face { kind, side, offset, height, ahead, width } => return self.face(pb, kind, side, offset, height, ahead, width),
            Scene::PlanWall { an, dn, un, af, df, uf, style, dim, floor } => {
                return self.plan_wall(pb, an, dn, un, af, df, uf, style, dim, floor)
            }
            Scene::Skyline { mark, ahead: along } => return self.skyline(pb, mark, along, ahead),
            _ => {}
        }
        let (t, y) = self.view.project(ahead);
        let base = round_i(y) as f64;
        let level = haze_level(t);
        let m = self.unit * t;
        if matches!(*payload, Scene::PlanTree { .. } | Scene::PlanThing { .. } | Scene::PlanName { .. }) {
            return self.plan_thing(pb, payload, ahead, t, base, level, m);
        }
        let section = self.section(ahead);
        let width = road_width(section.road);
        let (side, offset) = match *payload {
            Scene::Mark { mark } => return self.mark(pb, mark, ahead, t, base, width, level, m),
            Scene::Tree { side, offset, .. } | Scene::Pole { side, offset, .. } | Scene::Thing { side, offset, .. } => (side, offset),
            _ => unreachable!(),
        };
        let x = self.x(t, side, offset, width);
        if x < -40.0 * m - 4.0 || x > self.w as f64 + 40.0 * m + 4.0 {
            return;
        }
        match *payload {
            Scene::Tree { seed, kind, .. } => draw_tree(pb, x, base, m, kind, seed, level, self.sun_left),
            Scene::Pole { gap, .. } => self.pole(pb, x, base, m, level, ahead, side, gap),
            Scene::Thing { painter, seed, .. } => paint(painter, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), seed, side),
            _ => unreachable!(),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn slab(&self, pb: &mut PixelBuffer, kind: Wall, side: i64, offset: f64, height: f64, near: f64, far: f64, width: f64) {
        let (cell_size, repeat) = kind.grain();
        let w = self.w;
        let (t0, y0, e0) = self.view.project_with_ground(far);
        let (t1, y1, e1) = self.view.project_with_ground(near);
        let (x0, x1) = (self.x(t0, side, offset, width), self.x(t1, side, offset, width));
        let (r0, r1) = (round_i(x0), round_i(x1));
        let (first, last) = (r0.min(r1), r0.max(r1));
        if last < 0 || first >= w {
            return;
        }
        let span = x1 - x0;
        let depth = far - near;
        let dim = if kind.is_front() {
            if (side > 0) == self.sun_left { 0 } else { 2 }
        } else {
            0
        };
        if kind.is_front() {
            // Where a building is taller than the one before it, its side shows above that one's roof.
            let mut door = ((self.d + near) / 7.5).ceil();
            while door * 7.5 - self.d < far {
                self.party_wall(pb, kind, side, offset, door as i64, width);
                door += 1.0;
            }
        }
        let mut last_b: Option<(i64, f64, Option<Rgb>, Front, f64)> = None;
        for x in first.max(0)..w.min(last + 1) {
            let f = if span.abs() < 0.01 { 0.5 } else { fmin(1.0, fmax(0.0, (x as f64 + 0.5 - x0) / span)) };
            let t = t0 + f * (t1 - t0);
            let ahead = NEAR / t - NEAR;
            let clip = self.view.clip_bottom(ahead); // each column meets the ground at its own depth
            pb.clip_bottom = clip;
            let cell = trunc_i((self.d + ahead) / cell_size);
            let (mut tall, mut front, mut wall_paint) = (height, None, None);
            let (ground, base, top, n);
            let level = haze_level(t);
            let px_per_m = self.unit * t;
            if kind.is_front() {
                let b = idiv(cell, FACADE_CELLS);
                let floor = match last_b {
                    Some((prev_b, st, sp, sf, fl)) if prev_b == b => {
                        tall = st;
                        wall_paint = sp;
                        front = sf;
                        fl
                    }
                    _ => {
                        let s = self.storefront(kind, side, cell);
                        tall = s.0;
                        wall_paint = s.1;
                        front = s.3;
                        // Each building's floors are level with its uphill end.
                        let door = b as f64 * 7.5 - self.d;
                        let fl = fmax(self.view.ground(door), self.view.ground(door + 7.5));
                        last_b = Some((b, tall, wall_paint, front, fl));
                        fl
                    }
                };
                let g = if depth > 0.05 { fmin(1.0, fmax(0.0, (far - ahead) / depth)) } else { f };
                let y_road = y0 + f * (y1 - y0);
                let ground_elev = e0 + (e1 - e0) * g;
                let base_f = y_road.min(y_road - self.view.above(t, floor - ground_elev));
                ground = round_i(y_road);
                base = round_i(base_f);
                top = round_i(base_f - tall * px_per_m);
                n = 1i64.max(base - top + 1);
            } else {
                ground = trunc_i(y0 + f * (y1 - y0));
                base = ground;
                n = 1i64.max(trunc_i(tall * px_per_m + 0.5));
                top = base - n + 1;
            }
            if n > 400 {
                continue;
            }
            let v = imod(cell, repeat);
            with_column(kind, n, v, level, front, dim, |first_i, column| {
                let skip = (first_i as i64).max(-top);
                let stop = (column.len() as i64).min(clip - top);
                for i in skip..stop {
                    if let Some(tone) = column[i as usize] {
                        pb.put(x, top + i, tone);
                    }
                }
            });
            if kind.is_front() && base < ground {
                let (building, slot) = (idiv(v, FACADE_CELLS), imod(v, FACADE_CELLS));
                let wall_col = wall_paint.unwrap_or(FACADES[imod(building, 8) as usize]);
                let inv = 1.0 / px_per_m.max(1e-4);
                let py_lo = (base + 1).max(0);
                let py_hi = clip.min(ground + 1);
                if py_lo < py_hi {
                    let base_tone = shade(wall_col, 0.18);
                    let face_shade = 0.16 * dim as f64;
                    let course_px = px_per_m * 0.45;
                    let col_mid = tint(shade(base_tone, face_shade), level);
                    if course_px < 1.5 {
                        for py in py_lo..py_hi {
                            pb.put(x, py, col_mid);
                        }
                    } else {
                        let col_dk = tint(shade(shade(base_tone, 0.09), face_shade), level);
                        let col_lt = tint(shade(lighten(base_tone, 0.04), face_shade), level);
                        let col_cap = tint(shade(shade(base_tone, 0.08), face_shade), level);
                        let inv_course = 1.0 / course_px;
                        let fine = course_px >= 1.7;
                        for py in py_lo..py_hi {
                            let row = -((((py - base) as f64 - 0.5) * inv_course).floor() as i64) - 1;
                            let tone = if row == -1 {
                                col_cap
                            } else if fine {
                                let bcol = idiv(v + imod(row, 2) * 2, 4);
                                match imod(hash2(bcol * 11 + 5, row * 19 + 1), 5) {
                                    0 | 1 => col_dk,
                                    2 => col_lt,
                                    _ => col_mid,
                                }
                            } else if imod(row, 2) == 0 {
                                col_dk
                            } else {
                                col_mid
                            };
                            pb.put(x, py, tone);
                        }
                    }
                }
                let footing_m = (ground - base) as f64 * inv;
                if footing_m > 0.25 && n >= 14 {
                    let face_shade = 0.16 * dim as f64;
                    let (glass, frame, door_wood) = (rgb(50, 72, 92), rgb(36, 40, 50), rgb(66, 44, 34));
                    if (10..=13).contains(&slot) {
                        let door_px = round_i(2.2 * px_per_m);
                        let ceil_py = base - round_i(2.5 * px_per_m) + 1;
                        let door_top = (ground - door_px + 1).max(ceil_py);
                        let transom = tint(shade(if slot == 10 || slot == 13 { frame } else { glass }, face_shade), level);
                        for py in ceil_py.max(0)..clip.min(door_top.min(base + 1)) {
                            pb.put(x, py, transom);
                        }
                        let door_tone = tint(shade(if slot == 10 || slot == 13 { frame } else { door_wood }, face_shade), level);
                        for py in door_top.max(0)..clip.min(ground + 1) {
                            pb.put(x, py, door_tone);
                        }
                    } else if (2..=8).contains(&slot) || (15..=21).contains(&slot) {
                        let bulk_px = 1i64.max(round_i(0.55 * px_per_m));
                        let glass_bot = (ground - bulk_px).min(base + round_i(1.4 * px_per_m));
                        let old_bulk = base - round_i(0.55 * px_per_m) + 1;
                        if glass_bot > old_bulk {
                            let pane = tint(shade(if matches!(slot, 2 | 8 | 15 | 21) { frame } else { glass }, face_shade), level);
                            for py in old_bulk.max(0)..clip.min(glass_bot + 1) {
                                pb.put(x, py, pane);
                            }
                        }
                    }
                }
            }
        }
    }

    /// The side of building *b* of a storefront row where it stands above the lower one next to it, nearer the rider.
    fn party_wall(&self, pb: &mut PixelBuffer, kind: Wall, side: i64, offset: f64, b: i64, width: f64) {
        let ahead = b as f64 * 7.5 - self.d;
        let ((tall, paint, ..), (low, ..)) = (self.storefront(kind, side, b * FACADE_CELLS), self.storefront(kind, side, (b - 1) * FACADE_CELLS));
        if tall <= low || ahead < 1.0 {
            return;
        }
        let (t, y_road, ground) = self.view.project_with_ground(ahead);
        let (m, level) = (self.unit * t, haze_level(t));
        let floor = fmax(ground, self.view.ground(ahead + 7.5));
        let top = round_i(y_road.min(y_road - self.view.above(t, floor - ground)) - tall * m);
        let corner = self.x(t, side, offset, width);
        let back = corner + side as f64 * self.spread * t * 9.0;
        let wall = paint.unwrap_or(FACADES[imod(b, 8) as usize]);
        let (brick, cap) = (tint(shade(wall, 0.2), level), tint(shade(wall, 0.32), level));
        pb.clip_bottom = self.view.clip_bottom(ahead);
        for x in round_i(fmin(corner, back)).max(0)..self.w.min(round_i(fmax(corner, back))) {
            for y in top.max(0)..pb.clip_bottom.min(round_i(y_road - 1.0)) {
                pb.put(x, y, if y == top { cap } else { brick });
            }
        }
    }

    /// The end of a wall, seen square-on: from its corner at the roadside out to the edge of the view.
    #[allow(clippy::too_many_arguments)]
    fn face(&self, pb: &mut PixelBuffer, kind: Wall, side: i64, offset: f64, height: f64, ahead: f64, width: f64) {
        if kind.is_front() {
            return self.end_wall(pb, kind, side, offset, ahead, width);
        }
        let (cell_size, repeat) = kind.grain();
        let (t, y) = self.view.project(ahead);
        let base = trunc_i(y);
        let corner = self.x(t, side, offset, width);
        let n = 1i64.max(trunc_i(height * self.unit * t + 0.5));
        let grain = self.spread * t * cell_size;
        if n > 400 || grain <= 0.0 {
            return;
        }
        let level = haze_level(t);
        let shift = imod(hash2(trunc_i(self.d + ahead), 3), repeat);
        let clip = pb.clip_bottom;
        let range = if side > 0 { 0i64.max(trunc_i(corner))..self.w } else { 0..self.w.min(trunc_i(corner) + 1) };
        for x in range {
            let cell = imod(trunc_i((x as f64 + 0.5 - corner).abs() / grain) + shift, repeat);
            with_column(kind, n, cell, level, None, 0, |first, column| {
                let top = base - column.len() as i64 + 1;
                for i in (first as i64).max(-top)..(column.len() as i64).min(clip - top) {
                    if let Some(tone) = column[i as usize] {
                        pb.put(x, top + i, tone);
                    }
                }
            });
        }
    }

    /// Height in metres, front colour and storeys of the building a storefront cell belongs to.
    fn storefront(&self, kind: Wall, side: i64, cell: i64) -> (f64, Option<Rgb>, i64, Front) {
        let b = idiv(cell, FACADE_CELLS);
        let front = if self.fronts.is_empty() { None } else { self.fronts.get(&(side, b)).copied() };
        if let Some(f) = front {
            return (f.1 as f64 * 3.7 + 0.9, f.0, f.1, Some(f));
        }
        let heights = if kind == Wall::Facade { FACADE_HEIGHTS } else { LOW_HEIGHTS };
        (heights[imod(b, 8) as usize], None, 0, None)
    }

    /// The side wall of the first building in a row, facing the rider across a side street or a gap.
    fn end_wall(&self, pb: &mut PixelBuffer, kind: Wall, side: i64, offset: f64, ahead: f64, width: f64) {
        let (t, y_road, ground_elev) = self.view.project_with_ground(ahead);
        let level = haze_level(t);
        let px_per_m = self.unit * t;
        let cell = trunc_i((self.d + ahead + 0.01) / kind.grain().0);
        let (tall, paint, floors, _) = self.storefront(kind, side, cell);
        let b = idiv(cell, FACADE_CELLS);
        let door = b as f64 * 7.5 - self.d;
        let floor = fmax(self.view.ground(door), self.view.ground(door + 7.5));
        let base_f = y_road.min(y_road - self.view.above(t, floor - ground_elev));
        let ground = round_i(y_road);
        let base = round_i(base_f);
        let top = round_i(base_f - tall * px_per_m);
        let n = base - top + 1;
        if !(2 <= n && n <= 400) {
            return;
        }
        let wall = paint.unwrap_or(FACADES[imod(b, 8) as usize]);
        let storeys = if floors != 0 {
            floors
        } else if kind == Wall::Shopfront {
            2
        } else {
            2i64.max(round_i(tall / 3.6))
        };
        // End walls face the rider: half-lit (dim = 1) so every corner contrasts with both sunlit (0)
        // and shaded (2) street fronts.
        let dim = 1i64;
        let face_shade = 0.16;
        let trim = tint(shade(shade_to(wall, 0.45, rgb(236, 230, 214)), face_shade), level);
        let (dark, glass) = (tint(shade(wall, 0.46), level), tint(shade(rgb(58, 78, 96), face_shade), level));
        let corner = self.x(t, side, offset, width);
        let depth = self.spread * t * 15.0; // a main-street building runs back about fifteen metres
        let (lo, hi) = if side > 0 { (corner, corner + depth) } else { (corner - depth, corner) };
        let per = n as f64 / storeys as f64;
        let cornice = 1i64.max(round_i(per * 0.14));
        // A side wall is mostly plain brick: world-space courses, a downspout, a side door, and on
        // some buildings the ghost of an advertisement painted across the upper floor.
        let seed = hash2(b, 5);
        let ghost = storeys > 1 && imod(seed, 3) == 0;
        let sign = tint(shade(lighten(wall, 0.34), face_shade), level);
        let letters = tint(shade(wall, 0.34), level);
        let x_start = 0i64.max(round_i(lo).min(trunc_i(lo)));
        let x_end = self.w.min(round_i(hi).max(trunc_i(hi)) + 1);
        let clip = pb.clip_bottom;
        let inv = 1.0 / px_per_m.max(1e-4);
        for x in x_start..x_end {
            let mut f = fmin(1.0, fmax(0.0, (x as f64 + 0.5 - lo) / fmax(1.0, hi - lo)));
            if side <= 0 {
                f = 1.0 - f; // 0 at the street corner, 1 at the back of the lot
            }
            let u_cell = trunc_i(f * 15.0 / FACADE_PITCH);
            let pane = (0.18 < f && f < 0.32) || (0.55 < f && f < 0.69);
            let spout = n >= 10 && 0.02 < f && f < 0.05;
            let side_door = 0.72 < f && f < 0.84;
            for i in 0i64.max(-top)..n.min(clip - top) {
                let y_m = ((n - i) as f64 - 0.5) / n as f64 * tall;
                let storey = (storeys - 1).min(trunc_i(i as f64 / per));
                let part = i as f64 / per - storey as f64;
                let ry = ((part * 8.0).floor() as i64).clamp(0, 7);
                let tone = if i < cornice {
                    trim
                } else if f > 0.94 || spout {
                    dark // the back corner, the downspout
                } else if ghost && storey == 0 && 0.12 < f && f < 0.80 && (2..=6).contains(&ry) {
                    let band = ry == 3 || ry == 5;
                    if band && imod(trunc_i(f * 32.0), 3) != 0 {
                        letters
                    } else {
                        sign
                    }
                } else if pane && storey < storeys - 1 && (2..=5).contains(&ry) {
                    glass // a few windows on the upper floor of the side wall
                } else if side_door && storey == storeys - 1 && ry >= 3 {
                    dark
                } else {
                    tint(shade(storefront_block(wall, u_cell, y_m, px_per_m), face_shade), level)
                };
                pb.put(x, top + i, tone);
            }
            if base < ground {
                for py in (base + 1).max(0)..clip.min(ground + 1) {
                    let y_below = -((py - base) as f64 - 0.5) * inv;
                    let tone = if side_door {
                        dark
                    } else {
                        storefront_footing(wall, u_cell, y_below, px_per_m, dim, level)
                    };
                    pb.put(x, py, tone);
                }
            }
        }
    }

    /// Screen x of a point *right* metres to the right of a plan's centre line.
    #[inline]
    fn plan_x(&self, t: f64, right: f64) -> f64 {
        self.geo.middle(fmin(t, 1.0)) + self.spread * t * (right - self.offset)
    }

    /// A flat piece of wall from its near end to its far end: metres ahead, right and along the wall. A building's
    /// floors and roof stay level while the street climbs past them; below its ground floor the footing shows.
    #[allow(clippy::too_many_arguments)]
    fn plan_wall(&self, pb: &mut PixelBuffer, an: f64, dn: f64, un: f64, af: f64, df: f64, uf: f64, style: usize, dim: i64, floor: Option<(f64, f64)>) {
        let Some(plan) = self.plan else { return };
        let style = plan.styles[style];
        let tall = style.low.map_or_else(|| facades::height(style), Low::height);
        let (t0, y0, e0) = self.view.project_with_ground(af);
        let (t1, y1, e1) = self.view.project_with_ground(an);
        let (x0, x1) = (self.plan_x(t0, df), self.plan_x(t1, dn));
        let (r0, r1) = (round_i(x0), round_i(x1));
        let (first_x, last_x) = (r0.min(r1), r0.max(r1));
        if last_x < 0 || first_x >= self.w {
            return;
        }
        let (span, depth) = (x1 - x0, af - an);
        let u_span = (un - uf).abs();
        let inv_span = if span.abs() < 0.01 { 0.0 } else { 1.0 / span };
        let dt_per_px = (t1 - t0).abs() * inv_span.abs();
        let flat_du = u_span / fmax(1.0, span.abs());
        for x in first_x.max(0)..self.w.min(last_x + 1) {
            let f = if inv_span == 0.0 { 0.5 } else { fmin(1.0, fmax(0.0, (x as f64 + 0.5 - x0) * inv_span)) };
            let t = t0 + f * (t1 - t0);
            let ahead = NEAR / t - NEAR;
            let clip = self.view.clip_bottom(ahead); // each column meets the ground at its own depth
            pb.clip_bottom = clip;
            let px_per_m = self.unit * t;
            // How far along the piece this column looks, and metres of wall covered by one screen column.
            let (g, du_px) = if depth > 0.05 {
                let g = fmin(1.0, fmax(0.0, (af - ahead) / depth));
                let da = if t > 1e-4 { NEAR * dt_per_px / (t * t) } else { depth };
                (g, u_span * (da / depth))
            } else {
                (f, flat_du)
            };
            let y_road = y0 + f * (y1 - y0);
            let ground = round_i(y_road);
            let base_f = match floor {
                Some((floor, drop)) => {
                    let ground_elev = e0 + (e1 - e0) * g;
                    y_road.min(y_road - self.view.above_eased(t, floor - ground_elev, drop, px_per_m))
                }
                None => y_road,
            };
            let base = round_i(base_f);
            let top = round_i(base_f - tall * px_per_m);
            let n = 1i64.max(base - top + 1);
            let u = uf + (un - uf) * g;
            let detail = if style.low.is_some() { 0 } else { facades::lod(px_per_m, du_px) };
            let cell = if style.low.is_some() {
                imod(trunc_i(u / facades::PITCH), facades::CELLS)
            } else {
                facades::cell_for_lod(u, detail, du_px)
            };
            let level = haze_level(t);
            if n > 300 && style.low.is_none() {
                // A tower close by, mostly above the view: too tall to be worth keeping.
                for y in top.max(0)..clip.min(base + 1) {
                    pb.put(x, y, facades::pixel(n, y - top, cell, level, style, dim, detail));
                }
            } else {
                with_hall_column(style, dim, n, cell, level, detail, |_, column| {
                    for i in 0i64.max(-top)..n.min(clip - top) {
                        if let Some(tone) = column[i as usize] {
                            pb.put(x, top + i, tone);
                        }
                    }
                });
            }
            if base < ground && !style.low.is_some() {
                facades::draw_slope_ground(pb, x, base, ground, clip, px_per_m, cell, level, style, dim, detail);
            }
        }
    }

    /// A tree, a piece of furniture, a monument or a building's name standing on a plan.
    #[allow(clippy::too_many_arguments)]
    fn plan_thing(&mut self, pb: &mut PixelBuffer, payload: &Scene<'a>, ahead: f64, t: f64, base: f64, level: i64, m: f64) {
        let (ink, plate) = (rgb(244, 244, 240), rgb(30, 34, 46));
        let thing = match *payload {
            Scene::PlanName { name } => {
                let x = self.plan_x(t, name.right);
                return self.label(x, base - name.height * m - 2.0, &name.label, ahead, ink, plate, 90.0, 2);
            }
            Scene::PlanTree { right, seed, kind, size } => {
                let x = self.plan_x(t, right);
                if !(x < -40.0 * m - 4.0 || x > self.w as f64 + 40.0 * m + 4.0) {
                    draw_tree(pb, x, base, m * size as f64 / 100.0, kind, seed, level, self.sun_left);
                }
                return;
            }
            Scene::PlanThing { thing } => thing,
            _ => unreachable!(),
        };
        let x = self.plan_x(t, thing.right);
        if x < -40.0 * m - 4.0 || x > self.w as f64 + 40.0 * m + 4.0 {
            return;
        }
        let tall = match thing.kind {
            PlanKind::Thing(painter) => {
                if painter == Painter::Signal && ((thing.right - self.offset).abs() < 4.8 || ahead < 5.0) {
                    return;
                }
                let mut brush = Brush::new(pb, x, base, m * thing.size as f64 / 100.0, level).sun(self.sun_left);
                brush.spin = self.elapsed;
                paint(painter, &mut brush, thing.variant, if thing.right > self.offset { 1 } else { -1 });
                painter.height() * m * thing.size as f64 / 100.0
            }
            _ => {
                self.gateway(pb, t, base, thing.right, thing.variant as f64 / 10.0, level, m);
                7.0 * m
            }
        };
        if !thing.caption.is_empty() {
            self.label(x, base - tall - 2.0, &thing.caption, ahead, ink, plate, 150.0, 0);
        }
    }

    /// Purdue's Gateway to the Future arch: twin stepped limestone piers with lanterns and a curved steel arch.
    #[allow(clippy::too_many_arguments)]
    fn gateway(&self, pb: &mut PixelBuffer, t: f64, base: f64, right: f64, half: f64, level: i64, m: f64) {
        let lx = self.plan_x(t, right - half);
        let rx = self.plan_x(t, right + half);
        if rx < -20.0 || lx > self.w as f64 + 20.0 {
            return;
        }
        for (px, side) in [(lx, -1i64), (rx, 1)] {
            paint(Painter::Pier, &mut Brush::new(pb, px, base, m, level).sun(self.sun_left), 2, side);
        }
        let (arch_dk, arch_hi) = (tint(rgb(34, 38, 44), level), tint(rgb(206, 184, 126), level));
        let (x0, x1) = (round_i(lx), round_i(rx));
        let span = 1i64.max(x1 - x0);
        let thick = 2i64.max(trunc_i(0.65 * m));
        let base_i = base as i64;
        for x in 0i64.max(x0)..self.w.min(x1 + 1) {
            let f = (x - x0) as f64 / span as f64;
            let rise = 4.8 + 1.85 * (f * PI).sin();
            let y = base_i - round_i(rise * m);
            for dy in 0..thick {
                let mid_letter = 0 < dy && dy < thick - 1 && 0.14 < f && f < 0.86 && imod(x - x0, 2) == 0;
                pb.set_px(x, y - dy, if mid_letter { arch_hi } else { arch_dk });
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn pole(&self, pb: &mut PixelBuffer, x: f64, base: f64, m: f64, level: i64, ahead: f64, side: i64, gap: f64) {
        let wood = tint(rgb(98, 78, 58), level);
        let base_i = base as i64;
        let top = base_i - trunc_i(9.5 * m);
        let xi = round_i(x);
        let thick = 1i64.max(trunc_i(0.35 * m));
        for y in top.max(0)..pb.clip_bottom.min(base_i + 1) {
            for dx in 0..thick {
                pb.set_px(xi + dx, y, wood);
            }
        }
        let arm = 1i64.max(trunc_i(1.1 * m));
        for dx in -arm..arm + thick {
            pb.set_px(xi + dx, top + 1i64.max(trunc_i(0.6 * m)), wood);
        }
        // The wire runs on to the next pole towards the camera, only when that pole is also drawn on this side.
        let nearer = ahead - gap;
        if nearer > 1.0 {
            let near_at = crate::scenery::wrap(self.d + nearer, self.scene.length);
            if let Some(near_offset) = self.pole_offset(near_at, side) {
                let (t2, y2) = self.view.project(nearer);
                let width = road_width(self.section(nearer).road);
                let x2 = self.x(t2, side, near_offset, width);
                let top2 = y2 - 9.5 * self.unit * t2;
                let wire = tint(rgb(52, 52, 58), 8i64.min(level + 1));
                let topf = top as f64;
                let steps = trunc_i(fmax(fmax((x2 - x).abs(), (top2 - topf).abs()), 1.0));
                let sag = 0.9 * m;
                for n in 0..=steps {
                    let f = n as f64 / steps as f64;
                    let alpha = 0.9 - 0.15 * f;
                    pb.blend_px(
                        trunc_i(x + (x2 - x) * f),
                        trunc_i(topf + (top2 - topf) * f + sag * 4.0 * f * (1.0 - f)) + 1,
                        wire,
                        alpha,
                    );
                }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn mark(&mut self, pb: &mut PixelBuffer, mark: &'a Landmark, ahead: f64, t: f64, base: f64, width: f64, level: i64, m: f64) {
        let kind = mark.kind.as_str();
        if is_crossing(kind) {
            match kind {
                "rail" => {
                    for side in [-1, 1] {
                        let x = self.x(t, side, 2.2, width);
                        paint(Painter::Crossbuck, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), 0, side);
                    }
                }
                "underpass" | "overhead" => self.interstate(pb, mark, ahead, t, base, width, level),
                "creek" | "river" => {
                    if !mark.label.is_empty() && 8.0 < ahead && ahead < 120.0 {
                        let x = self.x(t, 1, 2.6, width);
                        paint(Painter::Sign, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), 2, 1);
                        self.label(x, base - 3.4 * m, &mark.label, ahead, rgb(236, 240, 236), rgb(36, 96, 62), 95.0, 1);
                    }
                }
                _ => {}
            }
            return;
        }
        if is_sign(kind) || kind == "pond" {
            // a named lake is announced by a board at the roadside
            let side = if mark.side != 0 { mark.side } else { 1 };
            let x = self.x(t, side, fmax(3.2, fmin(9.0, mark.setback as f64)), width);
            paint(Painter::Sign, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), if kind == "town_sign" { 1 } else { 3 }, side);
            let (ink, plate) =
                if kind == "town_sign" { (rgb(244, 246, 244), rgb(26, 98, 60)) } else { (rgb(250, 240, 214), rgb(112, 74, 46)) };
            self.label(x, base - 3.2 * m, &mark.label, ahead, ink, plate, 120.0, 0);
            return;
        }
        if self.fronted.iter().any(|f| *f == mark) {
            // already standing in the storefront row: only its name is left to show
            if !mark.label.is_empty() && clen(&mark.label) < 30 {
                let x = self.x(t, mark.side, 3.0, width);
                self.label(x, base - 9.5 * m, &mark.label, ahead, rgb(244, 244, 240), rgb(30, 34, 46), 80.0, 2);
            }
            return;
        }
        let mut painter = Painter::get(kind).unwrap_or(Painter::House);
        if kind == "courthouse" {
            if let Some(c) = colour(&mark.walls) {
                if !classic(c) {
                    painter = Painter::Civic; // rebuilt after a fire or a tornado: brick and concrete, no dome
                }
            }
        }
        let mut scale = 1.0;
        let special = special(mark);
        if let Some(s) = special {
            painter = s;
            scale = 1.25;
        }
        let side = if mark.side != 0 { mark.side } else { 1 };
        let mut height = painter.height();
        if mark.floors != 0 && special.is_none() && matches!(kind, "hall" | "apartment" | "parking") {
            height = mark.floors as f64 * 3.4 + 4.0;
        }
        let room = fmax(8.0, base - 3.0); // a tall landmark keeps its top on the screen
        if height > 14.0 && height * m * scale > room {
            scale = room / (height * m);
        }
        let away = fmax(self.spread * t * (reach(mark.setback as f64) + painter.depth()), m * scale * (painter.half() + 0.6));
        let x = self.geo.middle(t) + side as f64 * (self.geo.half(t) * width + away);
        if x < -painter.half() * m * scale || x > self.w as f64 + painter.half() * m * scale {
            return;
        }
        {
            let mut brush = Brush::new(pb, x, base, m * scale, level).sun(self.sun_left);
            brush.walls = colour(&mark.walls);
            brush.roof = colour(&mark.roof);
            brush.size = &mark.size;
            brush.floors = mark.floors;
            brush.spin = self.elapsed;
            paint(painter, &mut brush, hash2(mark.distance, mark.setback), side);
        }
        if !mark.label.is_empty()
            && (special.is_some() || is_tall(kind) || (is_labelled(kind) && mark.setback < 70 && clen(&mark.label) < 30))
        {
            self.label(
                x,
                base - height * m * scale - 2.0,
                &mark.label,
                ahead,
                rgb(244, 244, 240),
                rgb(30, 34, 46),
                if special.is_some() { 150.0 } else { 90.0 },
                if special.is_some() { 0 } else { 2 },
            );
        }
    }

    /// Where the route crosses an interstate: traffic on the carriageways, and the deck when it is
    /// the interstate that bridges the road.
    #[allow(clippy::too_many_arguments)]
    fn interstate(&mut self, pb: &mut PixelBuffer, mark: &Landmark, ahead: f64, t: f64, base: f64, width: f64, level: i64) {
        let overhead = mark.kind == "overhead";
        for (lane, way) in [(-7.0f64, 1i64), (7.0, -1)] {
            let (mut lt, mut ly) = self.view.project(fmax(0.5, ahead + lane));
            if overhead {
                // up on the deck
                lt = t;
                ly = base - 7.2 * self.unit * t - if lane < 0.0 { 0.0 } else { 1.0 };
            }
            let lm = self.unit * lt;
            for n in 0..3 {
                let seed = hash2(mark.distance, n + (lane > 0.0) as i64 * 5);
                let run = fmod_py(self.elapsed * 29.0 * way as f64 + seed as f64 * 7.3, 360.0) - 180.0;
                let side = if run > 0.0 { 1 } else { -1 };
                let x = self.x(lt, side, run.abs(), width);
                if !(-20.0 < x && x < self.w as f64 + 20.0) {
                    continue;
                }
                let mut b = Brush::new(pb, x, round_i(ly) as f64, lm, haze_level(lt)).sun(self.sun_left);
                if imod(seed, 3) == 0 {
                    // a semi: a white box trailer behind a cab
                    let (a0, a1, a2) = if way > 0 { (-6.5, 0.5, 4.5) } else { (-4.5, 0.5, 6.5) };
                    b.r#box(a0, a1, a2, 4.0, rgb(226, 228, 230));
                    let (c0, c1, c2) = if way > 0 { (4.5, 0.5, 7.0) } else { (-7.0, 0.5, -4.5) };
                    b.r#box(c0, c1, c2, 3.4, CAR_TONES[imod(seed, 4) as usize]);
                    b.r#box(-7.0, 0.0, 7.0, 0.6, rgb(40, 42, 46));
                } else {
                    b.r#box(-2.2, 0.3, 2.2, 1.4, CAR_TONES[imod(seed, 4) as usize]);
                    b.r#box(-1.4, 1.4, 1.4, 1.9, rgb(70, 90, 110));
                }
            }
        }
        if overhead {
            let (deck, under, rail) = (tint(rgb(196, 192, 182), level), tint(rgb(120, 118, 112), level), tint(rgb(168, 166, 158), level));
            let base_i = base as i64;
            let (low, high) = (base_i - trunc_i(5.2 * self.unit * t), base_i - trunc_i(7.2 * self.unit * t));
            for y in 0i64.max(high - 1i64.max(trunc_i(1.1 * self.unit * t)))..pb.clip_bottom.min(low) {
                let tone = if y < high {
                    rail
                } else if y > low - 1i64.max(trunc_i(0.5 * self.unit * t)) {
                    under
                } else {
                    deck
                };
                pb.fill_row(y, 0, self.w, tone);
            }
            for side in [-1i64, 1] {
                // piers just clear of the shoulders
                let x = trunc_i(self.x(t, side, 1.5, width));
                let thick = 1i64.max(trunc_i(1.2 * self.unit * t));
                for y in low.max(0)..pb.clip_bottom.min(base_i + 1) {
                    for dx in 0..thick {
                        pb.set_px(x + dx * side, y, under);
                    }
                }
            }
        }
        if !mark.label.is_empty() {
            let x = self.x(t, 1, 2.0, width);
            let lift = if overhead { 8.5 } else { 2.6 };
            self.label(x, base - lift * self.unit * t, &mark.label, ahead, rgb(250, 250, 250), rgb(34, 64, 150), 140.0, 1);
        }
    }

    /// Tall things far across the fields: sized by distance, placed by bearing.
    fn skyline(&mut self, pb: &mut PixelBuffer, mark: &Landmark, ahead: f64, depth: f64) {
        let w = self.w;
        let (_, y) = self.view.project(fmin(depth, self.view.far));
        let size = self.unit * 14.0 / (30.0 + depth);
        let x = self.geo.middle(0.0) + (mark.side * w) as f64 * 0.42 * mark.setback as f64 / (ahead + 30.0);
        let level = 8i64.min(3 + trunc_i(depth / 320.0));
        if mark.kind == "pylon" {
            // a transmission line: hang the conductors from tower to tower
            let arm = (x, y - 21.0 * size, ahead);
            let last = self.wires.insert(mark.side, arm);
            if let Some(last) = last {
                if (last.2 - ahead).abs() < 520.0 && ((0.0 <= x && x < w as f64) || (0.0 <= last.0 && last.0 < w as f64)) {
                    let run = 1i64.max(trunc_i((last.0 - x).abs()));
                    let sag = fmin(3.0, run as f64 * 0.06);
                    let wire = tint(rgb(104, 110, 120), level);
                    for n in 0..=run {
                        let f = n as f64 / run as f64;
                        pb.blend_px(
                            trunc_i(x + (last.0 - x) * f),
                            trunc_i(arm.1 + (last.1 - arm.1) * f + sag * 4.0 * f * (1.0 - f)),
                            wire,
                            0.55,
                        );
                    }
                }
            }
        }
        if !(-20.0 < x && x < w as f64 + 20.0) {
            return;
        }
        let painter = Painter::get(&mark.kind).unwrap_or(Painter::CellTower);
        let mut brush = Brush::new(pb, x, round_i(y) as f64, size, level).sun(self.sun_left);
        brush.walls = colour(&mark.walls);
        brush.roof = colour(&mark.roof);
        brush.size = &mark.size;
        brush.floors = mark.floors;
        brush.spin = self.elapsed + mark.distance as f64;
        paint(painter, &mut brush, hash2(mark.distance, mark.setback), mark.side);
    }

    #[allow(clippy::too_many_arguments)]
    fn label(&mut self, x: f64, y: f64, text: &str, ahead: f64, ink: Rgb, plate: Rgb, within: f64, rank: i64) {
        if !text.is_empty() && 6.0 < ahead && ahead < within && 0.0 <= x && x < self.w as f64 {
            self.labels.push(Label { rank, ahead, x: trunc_i(x), y: trunc_i(y), text: text.to_string(), ink, plate });
        }
    }
}

/// How many wall columns are cached on this thread (for profiling).
#[doc(hidden)]
pub fn cached_columns() -> usize {
    COLUMNS.with(|cache| cache.borrow().index.len()) + HALLS.with(|cache| cache.borrow().index.len())
}
