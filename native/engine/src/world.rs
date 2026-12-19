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
use crate::pixels::PixelBuffer;
use crate::pymath::*;
use crate::scenery::{
    Beyond, Canopy, Cover, HallRoof, Landmark, Plan, PlanKind, PlanName, PlanStyle, PlanThing, Poles, Road, Scenery, Section, Side,
};
use crate::sprites::{draw_tree, paint, Brush, Painter, TreeKind, CAR_TONES, DARK};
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
const WALK: [Rgb; 2] = [rgb(178, 174, 164), rgb(168, 164, 154)];
const SHOULDER: [Rgb; 2] = [rgb(100, 100, 104), rgb(106, 106, 110)];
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
}

/// `PLAN_GROUND`: the ground of a plan, by surface (see `Plan` in scenery.rs): how its two tones
/// alternate and over how many metres.
const PLAN_GROUND: [(PlanPattern, f64, Rgb, Rgb); 15] = [
    (PlanPattern::Z, 3.0, rgb(204, 198, 186), rgb(196, 190, 178)),     // c concrete walk
    (PlanPattern::Z, 4.0, rgb(92, 94, 100), rgb(98, 100, 106)),        // a asphalt
    (PlanPattern::X, 4.0, rgb(92, 168, 78), rgb(82, 158, 70)),         // g lawn, mown in stripes
    (PlanPattern::Check, 1.5, rgb(192, 180, 162), rgb(182, 170, 152)), // p tan pavers
    (PlanPattern::Check, 1.2, rgb(176, 126, 112), rgb(164, 116, 102)), // k brick pavers
    (PlanPattern::Z, 3.0, rgb(180, 178, 170), rgb(172, 170, 162)),     // b concrete bike path
    (PlanPattern::Z, 4.0, rgb(104, 110, 118), rgb(98, 104, 112)),      // d asphalt bike lane
    (PlanPattern::Speck, 0.8, rgb(86, 62, 44), rgb(70, 50, 36)),       // m mulch
    (PlanPattern::Speck, 0.35, rgb(62, 118, 52), rgb(232, 104, 152)),  // f flower bed
    (PlanPattern::Z, 3.0, rgb(58, 112, 148), rgb(74, 128, 162)),       // w water
    (PlanPattern::Flat, 1.0, rgb(88, 62, 54), rgb(88, 62, 54)),        // x under a building
    (PlanPattern::Speck, 0.9, rgb(44, 96, 52), rgb(62, 118, 60)),      // h shrubs
    (PlanPattern::Flat, 1.0, rgb(228, 188, 60), rgb(228, 188, 60)),    // y yellow line
    (PlanPattern::Flat, 1.0, rgb(170, 164, 152), rgb(170, 164, 152)),  // j joint in the paving
    (PlanPattern::Z, 2.0, rgb(226, 222, 212), rgb(216, 214, 208)),     // e fountain floor
];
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
const WOODS_TONES: [Rgb; 5] = [rgb(22, 66, 38), rgb(36, 98, 48), rgb(74, 138, 62), rgb(18, 46, 30), rgb(76, 56, 42)];
const FACADE_CELLS: i64 = 24;
const FACADE_PITCH: f64 = 7.5 / FACADE_CELLS as f64;

impl Wall {
    /// metres per texture cell, repeat
    fn grain(self) -> (f64, i64) {
        match self {
            Wall::Woods => (WOODS_GRAIN, WOODS_REPEAT),
            Wall::Corn => (1.1, 2),
            Wall::Facade | Wall::Shopfront => (FACADE_PITCH, FACADE_CELLS * 8),
            Wall::Fence => (0.9, 3),
            Wall::Parapet => (1.5, 4),
            Wall::Guardrail => (1.3, 3),
            Wall::Truss => (1.0, 16),
            Wall::Girder => (1.0, 24),
        }
    }

    fn column(self, n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
        match self {
            Wall::Woods => woods_column(n, v, level),
            Wall::Corn => corn_column(n, v, level),
            Wall::Facade => facade_column(n, v, level, false, None, 0),
            Wall::Shopfront => facade_column(n, v, level, true, None, 0),
            Wall::Fence => fence_column(n, v, level),
            Wall::Parapet => parapet_column(n, v, level),
            Wall::Guardrail => rail_column(n, v, level),
            Wall::Truss => truss_column(n, v, level),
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

/// A forest edge painted once at a quarter of a metre per pixel; cells index WOODS_TONES.
fn forest() -> &'static Vec<Vec<u8>> {
    static FOREST: OnceLock<Vec<Vec<u8>>> = OnceLock::new();
    FOREST.get_or_init(|| {
        let (dark, mid, lit, floor, trunk) = (0u8, 1u8, 2u8, 3u8, 4u8);
        let crowns = crowns(11, WOODS_SPAN);
        let mut forest = Vec::new();
        for v in 0..WOODS_REPEAT {
            let at = (v as f64 + 0.5) * WOODS_GRAIN;
            let (mut top, mut off, mut stem) = (5.0f64, 1.0f64, false);
            for &(centre, r, height) in &crowns {
                let gap = (at - centre).abs();
                let gap = fmin(gap, WOODS_SPAN - gap);
                if gap < r {
                    let y = height - r + (r * r - gap * gap).sqrt();
                    if y > top {
                        top = y;
                        off = gap / r;
                    }
                    stem = stem || gap < 0.4;
                }
            }
            let mut column = Vec::new();
            for i in 0..trunc_i(top / WOODS_GRAIN) {
                let below = (i as f64 + 0.5) * WOODS_GRAIN;
                let y = top - below;
                let clump = hash2(trunc_i(at / 0.5) * 7, trunc_i(y / 0.45));
                let fine = hash2(v * 11, i * 13);
                let mut tone = if y < 2.2 {
                    if stem && y < 2.0 {
                        trunk
                    } else {
                        floor
                    }
                } else if below < 0.9 {
                    if off < 0.68 && imod(fine, 3) != 0 {
                        lit
                    } else {
                        mid
                    }
                } else if below < 3.0 + 1.5 * (1.0 - off) {
                    if imod(clump, 8) == 0 && imod(fine, 2) == 0 {
                        lit
                    } else if imod(clump, 4) == 0 {
                        dark
                    } else {
                        mid
                    }
                } else if imod(clump, 5) == 0 && imod(fine, 2) == 0 {
                    mid
                } else if imod(clump, 7) == 0 {
                    floor
                } else {
                    dark
                };
                if off > 0.85 {
                    tone = if tone == lit {
                        mid
                    } else if tone == mid {
                        dark
                    } else {
                        floor
                    };
                }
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

fn corn_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let body = if v & 1 != 0 { rgb(58, 108, 40) } else { rgb(46, 92, 36) };
    let mut column = vec![body; n as usize];
    if n >= 2 {
        column[0] = rgb(190, 174, 98);
    }
    if n >= 4 {
        column[1] = rgb(112, 142, 58);
        column[(n - 1) as usize] = rgb(38, 74, 32);
    }
    column.into_iter().map(|c| Some(tint(c, level))).collect()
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

/// Row of historic storefronts, 24 columns per 7.5 m building: cornice, hooded sash windows,
/// signage, awning and shopfront.
fn facade_column(n: i64, v: i64, level: i64, low: bool, paint: Option<Rgb>, floors: i64) -> Vec<Option<Rgb>> {
    let (building, slot) = (idiv(v, FACADE_CELLS), imod(v, FACADE_CELLS));
    let b8 = imod(building, 8) as usize;
    let wall = paint.unwrap_or(FACADES[b8]);
    let trim = shade_to(wall, 0.45, rgb(236, 230, 214));
    let dim = shade(wall, 0.34);
    let course = shade(wall, 0.10);
    let (glass, glass_hi, glass_warm) = (rgb(50, 72, 92), rgb(96, 124, 148), rgb(148, 128, 92));
    let (frame, door_wood) = (rgb(36, 40, 50), rgb(66, 44, 34));
    let awning = AWNINGS[b8];
    let awning_lt = shade_to(awning, 0.28, rgb(242, 238, 226));
    let awning_dk = shade(awning, 0.35);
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
    let per = n as f64 / storeys as f64;
    let cornice = 1i64.max(round_i(per * 0.13));
    let coursed = n >= 16 && wall.0 as i64 > wall.2 as i64 + 18;
    let (bay, bay_off) = if (3..=6).contains(&slot) {
        (0, slot - 3)
    } else if (10..=13).contains(&slot) {
        (1, slot - 10)
    } else if (17..=20).contains(&slot) {
        (2, slot - 17)
    } else {
        (-1, -1)
    };
    let mut column = Vec::with_capacity(n as usize);
    for i in 0..n {
        let storey = (storeys - 1).min(trunc_i(i as f64 / per));
        let part = i as f64 / per - storey as f64;
        let brick_tone = if coursed && imod(i, 3) == 2 { course } else { wall };
        let tone = if slot == 0 {
            dim
        } else if slot == FACADE_CELLS - 1 {
            if i < cornice { trim } else { shade(wall, 0.16) }
        } else if i < cornice {
            trim
        } else if i < cornice * 2 && n > 14 {
            if n > 22 && imod(slot, 2) == 1 && i < cornice + 1i64.max(idiv(cornice, 2)) {
                trim
            } else {
                dim
            }
        } else if storey == storeys - 1 {
            if (0.04..0.19).contains(&part) && (2..=21).contains(&slot) {
                if part < 0.07 || part >= 0.16 || slot == 2 || slot == 21 {
                    trim
                } else if (0.09..0.14).contains(&part) && (4..=19).contains(&slot) && imod(slot + building, 3) != 0 {
                    sign_ink
                } else {
                    sign_bg
                }
            } else if (0.19..0.35).contains(&part) && (1..=22).contains(&slot) {
                if part >= 0.31 {
                    if imod(slot, 2) == 0 { awning_dk } else { awning }
                } else if imod(idiv(slot, 2), 2) == 0 {
                    awning
                } else {
                    awning_lt
                }
            } else if (0.35..0.40).contains(&part) && (1..=22).contains(&slot) {
                dim
            } else if (10..=13).contains(&slot) && part >= 0.40 {
                if part < 0.49 {
                    if slot == 10 || slot == 13 { frame } else { glass_warm }
                } else if slot == 10 || slot == 13 || part < 0.52 {
                    frame
                } else if part < 0.74 {
                    if slot == 11 && part < 0.62 { glass_hi } else { glass }
                } else {
                    door_wood
                }
            } else if ((2..=8).contains(&slot) || (15..=21).contains(&slot)) && (0.40..0.84).contains(&part) {
                let edge_s = matches!(slot, 2 | 8 | 15 | 21);
                let mullion = matches!(slot, 5 | 18);
                if edge_s || part < 0.44 || part >= 0.81 {
                    frame
                } else if mullion && n >= 20 {
                    frame
                } else if part < 0.56 && matches!(slot, 3 | 6 | 16 | 19) {
                    glass_hi
                } else if part >= 0.68 {
                    if imod(building + slot, 5) != 0 { glass_warm } else { glass }
                } else {
                    glass
                }
            } else if part >= 0.92 {
                frame
            } else if part >= 0.84 && (2..=21).contains(&slot) {
                if matches!(slot, 2 | 8 | 15 | 21) || part < 0.87 { dim } else { shade(wall, 0.20) }
            } else {
                brick_tone
            }
        } else if bay >= 0 {
            if (0.14..0.24).contains(&part) {
                let arched = part >= 0.19 || bay_off == 1 || bay_off == 2;
                if arched { trim } else { brick_tone }
            } else if (0.24..0.72).contains(&part) {
                if part < 0.28 || ((0.47..0.52).contains(&part) && n >= 22) || (bay_off == 0 && n >= 28) {
                    frame
                } else if imod(hash2(building * 5 + bay, storey + 3), 9) == 0 {
                    glass_warm
                } else if bay_off == 1 && part < 0.47 {
                    glass_hi
                } else {
                    glass
                }
            } else if (0.72..0.79).contains(&part) {
                trim
            } else {
                brick_tone
            }
        } else {
            brick_tone
        };
        column.push(Some(tint(tone, level)));
    }
    column
}

fn fence_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let board = tint(rgb(234, 230, 216), level);
    if imod(v, 3) == 0 {
        return vec![Some(board); n as usize];
    }
    let mut column = vec![None; n as usize];
    column[0] = Some(board);
    if n >= 4 {
        column[idiv(n, 2) as usize] = Some(board);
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
fn truss_column(n: i64, v: i64, level: i64) -> Vec<Option<Rgb>> {
    let steel = Some(tint(rgb(40, 42, 48), level));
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

const HALL_PITCH: f64 = 0.3; // metres per texture cell along a plan's wall
const HALL_BAY: i64 = 12; // cells to a window bay
const HALL_CELLS: i64 = HALL_BAY * 4;
const HALL_BASE: f64 = 1.2;
const HALL_STOREY: f64 = 3.8;
const HALL_TRIM: Rgb = rgb(214, 206, 186);
const HEDGE_HEIGHT: f64 = 0.9;
const HEDGE_TONES: [Rgb; 3] = [rgb(34, 82, 44), rgb(48, 106, 54), rgb(78, 138, 68)]; // shade, leaf, sunlit top

/// `HALL_ROOFS`: metres the roof shows above the eaves, and its colour.
fn hall_roof(roof: HallRoof) -> (f64, Rgb) {
    match roof {
        HallRoof::Tile => (2.6, rgb(182, 96, 64)),
        HallRoof::Slate => (2.6, rgb(92, 98, 108)),
        HallRoof::Flat => (0.7, HALL_TRIM),
    }
}

/// Metres from the ground to the top of a plan's wall.
fn hall_height(style: PlanStyle) -> f64 {
    if style.hedge {
        return HEDGE_HEIGHT;
    }
    HALL_BASE + style.storeys as f64 * HALL_STOREY + hall_roof(style.roof).0
}

/// A clipped hedge: a sunlit top over leaves flecked with shade, darker at the foot.
fn hedge_column(n: i64, v: i64, level: i64, dim: i64) -> Vec<Option<Rgb>> {
    let [mut dark, mut leaf, mut top] = HEDGE_TONES;
    if dim != 0 {
        let amount = 0.10 * dim as f64;
        dark = shade(dark, amount);
        leaf = shade(leaf, amount);
        top = shade(top, amount);
    }
    let mut column = Vec::with_capacity(n as usize);
    for i in 0..n {
        let y = trunc_i(((n - i) as f64 - 0.5) / n as f64 * HEDGE_HEIGHT / 0.15); // sixths of its height above the ground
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

/// A campus hall: a stone base, a window to every bay and storey, a door every fourth bay, then the roof.
fn hall_column(n: i64, v: i64, level: i64, style: PlanStyle, dim: i64) -> Vec<Option<Rgb>> {
    if style.hedge {
        return hedge_column(n, v, level, dim);
    }
    let mut body = style.body;
    let (rise, mut tile) = hall_roof(style.roof);
    let (mut trim, mut glass, mut glass_hi, warm) = (HALL_TRIM, rgb(62, 84, 104), rgb(104, 132, 154), rgb(150, 130, 94));
    if dim != 0 {
        let d = dim as f64;
        body = shade(body, 0.13 * d);
        tile = shade(tile, 0.10 * d);
        trim = shade(trim, 0.09 * d);
        glass = shade(glass, 0.10 * d);
        glass_hi = shade(glass_hi, 0.16 * d);
    }
    let (course, eaves, ridge) = (shade(body, 0.10), shade(tile, 0.34), lighten(tile, 0.20));
    let tall = HALL_BASE + style.storeys as f64 * HALL_STOREY + rise;
    let (bay, slot) = (idiv(v, HALL_BAY), imod(v, HALL_BAY));
    let glazed = (3..=8).contains(&slot);
    let door = imod(bay, 4) == 1 && (4..=7).contains(&slot);
    let mut column = Vec::with_capacity(n as usize);
    for i in 0..n {
        let y = ((n - i) as f64 - 0.5) / n as f64 * tall; // metres above the ground
        let tone = if y >= tall - rise {
            if style.roof == HallRoof::Flat {
                trim
            } else {
                let up = (y - (tall - rise)) / rise;
                if up > 0.82 {
                    ridge
                } else if up < 0.14 {
                    eaves
                } else if imod(slot, 3) == 0 {
                    shade(tile, 0.08)
                } else {
                    tile
                }
            }
        } else if door && y < 2.7 {
            if y < 2.4 && (5..=6).contains(&slot) {
                DARK
            } else {
                trim
            }
        } else if y < HALL_BASE {
            shade(trim, 0.10)
        } else {
            let rel = (y - HALL_BASE) / HALL_STOREY;
            let storey = trunc_i(rel);
            let part = rel - storey as f64; // 0 at the floor, 1 at the ceiling
            if glazed && (0.26..0.80).contains(&part) {
                if !(0.31..0.74).contains(&part) {
                    trim
                } else if imod(hash2(bay * 7 + 3, storey), 8) == 0 {
                    warm
                } else if slot == 4 && part > 0.52 {
                    glass_hi
                } else {
                    glass
                }
            } else if n >= 24 && imod(i, 3) == 2 {
                course
            } else {
                body
            }
        };
        column.push(Some(tint(tone, level)));
    }
    column
}

type Front = Option<(Option<Rgb>, i64)>;
type ColumnKey = (Wall, i64, i64, i64, Front);

type HallKey = (PlanStyle, i64, i64, i64, i64); // style, dim, n, cell, level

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
fn with_column<R>(kind: Wall, n: i64, cell: i64, level: i64, front: Front, paint: impl FnOnce(usize, &[Option<Rgb>]) -> R) -> R {
    COLUMNS.with(|cache| {
        cache.borrow_mut().with(
            (kind, n, cell, level, front),
            || match front {
                Some((paint, floors)) => facade_column(n, cell, level, false, paint, floors),
                None => kind.column(n, cell, level),
            },
            paint,
        )
    })
}

/// The same for a column of a plan's wall.
fn with_hall_column<R>(style: PlanStyle, dim: i64, n: i64, cell: i64, level: i64, paint: impl FnOnce(usize, &[Option<Rgb>]) -> R) -> R {
    HALLS.with(|cache| cache.borrow_mut().with((style, dim, n, cell, level), || hall_column(n, cell, level, style, dim), paint))
}

const TOWN: [Rgb; 5] = [rgb(152, 142, 134), rgb(168, 152, 136), rgb(136, 140, 148), rgb(178, 168, 152), rgb(142, 118, 108)];
const CAMPUS_BRICK: [Rgb; 4] = [rgb(156, 82, 64), rgb(144, 74, 58), rgb(168, 92, 72), rgb(150, 86, 68)];
const CAMPUS_ROOFS: [Rgb; 4] = [rgb(176, 88, 60), rgb(152, 76, 56), rgb(92, 96, 104), rgb(164, 84, 58)];
const VILLAGE: [Rgb; 5] = [rgb(214, 212, 204), rgb(196, 186, 166), rgb(168, 172, 176), rgb(150, 84, 66), rgb(206, 198, 176)];
const ROOFS: [Rgb; 4] = [rgb(84, 84, 90), rgb(110, 70, 62), rgb(96, 92, 88), rgb(70, 76, 88)];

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
    let scallop = 0.55 * (u * 0.37).sin().abs() + 0.45 * (u * 0.71 + 1.7).sin().abs();
    let roll = 0.5 + 0.30 * (u * 0.045).sin() + 0.20 * (u * 0.11 + 1.3).sin();
    match kind {
        Sky::Woods => (0.0, 0.15 + 0.08 * scallop + 0.04 * roll),
        Sky::Treeline => (0.04 + 0.02 * roll, 0.08 + 0.05 * scallop),
        Sky::Hill => (0.22 + 0.16 * roll, 0.10 + 0.05 * scallop + 0.05 * (u * 0.06 + 0.8).sin()),
        Sky::Campus => {
            let k = hash2(floordiv_py(u, 6.0) as i64, 17);
            if imod(k, 5) < 3 {
                (0.045 + 0.02 * roll, 0.115 + 0.06 * scallop)
            } else {
                (0.045 + 0.02 * roll, 0.085 + 0.03 * imod(k, 3) as f64)
            }
        }
        Sky::Town => {
            let k = hash2(floordiv_py(u, 5.0) as i64, 9);
            (0.05, 0.07 + 0.10 * imod(k, 5) as f64 / 4.0 + if imod(k, 23) == 0 { 0.12 } else { 0.0 })
        }
        Sky::Village => {
            let k = hash2(floordiv_py(u, 4.0) as i64, 13);
            if imod(k, 5) < 2 {
                return (0.035, 0.085 + 0.05 * scallop);
            }
            let ui = imod(trunc_i(u), 4);
            if imod(k, 41) == 0 && (ui == 1 || ui == 2) {
                return (0.035, if ui == 1 { 0.20 } else { 0.16 });
            }
            (0.035, 0.05 + 0.025 * imod(k, 3) as f64)
        }
        Sky::Water => (0.035 + 0.015 * roll, if (u * 0.05 + 2.0).sin() > 0.2 { 0.035 * scallop } else { 0.0 }),
        Sky::Open => {
            let clump = (u * 0.09).sin() + (u * 0.041 + 2.0).sin();
            (0.035 + 0.02 * roll, if clump > 0.55 { 0.05 + 0.05 * scallop } else { 0.022 })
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

/// A street blade, a town board or a landmark's name: (rank, ahead, x, y, text, ink, plate).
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
    PlanWall { an: f64, dn: f64, un: f64, af: f64, df: f64, uf: f64, style: usize, dim: i64 },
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
    h: i64,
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
        Some(plan) => {
            let station = fmod_py(distance, length);
            plan.start <= station && station < plan.end
        }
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
            Some(plan) if planned(Some(plan), scene.length, distance) => plan.offset(fmod_py(distance, scene.length)),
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
            h: pb.h,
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
            .filter(|(_, m)| m.kind == "bridge" && m.side != 0 && m.setback >= 8)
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
            let along = plan.offset(fmod_py(self.d + ahead, self.scene.length)) - self.offset;
            return self.geo.middle(t) + self.spread * t * (along + lane * PLAN_LANE);
        }
        self.geo.middle(t) + lane * self.geo.half(t)
    }

    // --- sky line -----------------------------------------------------------------------------

    /// The far distance: a pale plain or ridge, then a nearer tree line or roofline.
    pub fn backdrop(&self, pb: &mut PixelBuffer, hy: i64, pan: f64) {
        let w = self.w;
        let ahead = self.section(fmin(240.0, self.view.far - 1.0));
        let city = self.scene.city;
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
            let ridge = if kind == Sky::Hill { rgb(126, 162, 160) } else { rgb(146, 178, 176) };
            for y in (hy - far).max(0)..hy - near {
                pb.put(x, y, if y > hy - far { ridge } else { shade_to(ridge, 0.3, rgb(196, 220, 214)) });
            }
            let (body, crest);
            match kind {
                Sky::Campus => {
                    let k = hash2(floordiv_py(u, 6.0) as i64, 17);
                    if imod(k, 5) < 3 || near < 3 {
                        body = rgb(58, 106, 66);
                        crest = rgb(88, 136, 86);
                    } else {
                        body = CAMPUS_BRICK[imod(k, 4) as usize];
                        crest = CAMPUS_ROOFS[imod(idiv(k, 5), 4) as usize];
                    }
                }
                Sky::Town => {
                    let block = floordiv_py(u, 5.0) as i64;
                    let k = hash2(block, 9);
                    let mut b = TOWN[imod(k, 5) as usize];
                    if imod(trunc_i(u), 5) == 4 && imod(k, 3) != 0 {
                        b = rgb(80, 122, 90); // a street tree between two roofs
                    }
                    body = b;
                    crest = shade(b, 0.35);
                }
                Sky::Village => {
                    let k = hash2(floordiv_py(u, 4.0) as i64, 13);
                    if imod(k, 5) < 2 || near < 2 {
                        body = rgb(70, 114, 82);
                        crest = rgb(102, 146, 98);
                    } else if near as f64 > 0.14 * hy as f64 {
                        body = rgb(226, 224, 214);
                        crest = rgb(150, 150, 146);
                    } else {
                        body = VILLAGE[imod(k, 5) as usize];
                        crest = ROOFS[imod(idiv(k, 7), 4) as usize];
                    }
                }
                Sky::Woods => {
                    body = rgb(64, 108, 80);
                    crest = rgb(98, 142, 96);
                }
                _ => {
                    body = rgb(76, 118, 86);
                    crest = rgb(108, 150, 100);
                }
            }
            for y in (hy - near).max(0)..hy {
                pb.put(x, y, if y == hy - near { crest } else { body });
            }
        }
    }

    /// The land a descending road drops towards, seen over the nearest crest: receding ridges.
    pub fn valley(&self, pb: &mut PixelBuffer, hy: i64, top: i64, pan: f64, period: f64) {
        let far = self.section(self.view.far - 1.0);
        let height = top - hy;
        let count = 1i64.max(4i64.min(idiv(height, 4)));
        for x in 0..self.w {
            let spec = if x < idiv(self.w, 2) { &far.left } else { &far.right };
            let (_, _, dark, light) = ground_style(spec.cover);
            let wooded = spec.cover == Cover::Woods || matches!(spec.beyond, Beyond::Woods | Beyond::Hill);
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
                let level = 3i64.max(7 - k);
                let body = tint(if k % 2 != 0 { dark } else { shade_to(light, 0.45, dark) }, level);
                let crest = tint(light, level);
                for y in ridges[k as usize]..ridges[k as usize + 1] {
                    pb.put(x, y, if y == ridges[k as usize] && k != 0 { crest } else { body });
                }
            }
        }
    }

    // --- ground -------------------------------------------------------------------------------

    /// Things painted flat on the ground: side roads, driveways, rails, ponds.
    fn ground_marks(&self) -> Vec<(f64, f64, i64, f64, f64, Rgb)> {
        let mut marks = Vec::new();
        for &(ahead, mark) in &self.marks {
            let kind = mark.kind.as_str();
            match kind {
                "crossroad" | "t-left" | "t-right" => {
                    let arms: &[i64] = if kind == "crossroad" { &[-1, 1] } else if kind == "t-left" { &[-1] } else { &[1] };
                    for &arm in arms {
                        marks.push((ahead - 4.0, ahead + 4.0, arm, 0.0, 400.0, CROSS_ROAD));
                    }
                }
                "rail" => {
                    marks.push((ahead - 2.6, ahead + 2.6, 0, -1.0, 400.0, rgb(126, 118, 104)));
                    for o in [-0.9, 0.9] {
                        marks.push((ahead + o - 0.35, ahead + o + 0.35, 0, -1.0, 400.0, rgb(62, 58, 56)));
                    }
                }
                "underpass" => {
                    let (road, median, line) = INTERSTATE;
                    for arm in [-1, 1] {
                        marks.push((ahead - 12.0, ahead + 12.0, arm, 0.6, 400.0, road));
                        marks.push((ahead - 1.8, ahead + 1.8, arm, 0.6, 400.0, median));
                        for o in [-7.0, 7.0] {
                            marks.push((ahead + o - 0.2, ahead + o + 0.2, arm, 0.6, 400.0, line));
                        }
                    }
                }
                "overhead" => marks.push((ahead - 8.0, ahead + 8.0, 0, -1.0, 400.0, rgb(62, 64, 66))),
                "creek" | "river" if {
                    let (l, r) = self.section(fmax(0.0, ahead)).sides();
                    l != "water" && r != "water"
                } =>
                {
                    for arm in [-1, 1] {
                        marks.push((ahead - 3.5, ahead + 3.5, arm, 1.0, 400.0, ground_style(Cover::Water).2));
                    }
                }
                "creek" | "river" => {}
                "pond" => {
                    let size = match mark.size.as_str() {
                        "small" => 8.0,
                        "large" => 22.0,
                        "huge" => 30.0,
                        _ => 14.0,
                    };
                    let off = reach(mark.setback as f64);
                    marks.push((
                        ahead - size * 0.5,
                        ahead + size * 0.5,
                        mark.side,
                        fmax(2.0, off - size * 0.3),
                        off + size * 0.6,
                        ground_style(Cover::Water).3,
                    ));
                }
                _ if is_drive(kind) && mark.side != 0 && 6 < mark.setback && mark.setback < 140 => {
                    let gravel = if imod(hash2(mark.distance, 5), 3) != 0 { rgb(176, 168, 148) } else { rgb(150, 150, 152) };
                    marks.push((ahead - 1.3, ahead + 1.3, mark.side, 0.0, reach(mark.setback as f64), gravel));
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
                let band = (trunc_i(z / 7.0) & 1) as usize;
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
                        self.cover(pb, py, a, b, spec.cover, z, mid, m, level, t);
                        if t > 0.1 && 0 <= cover_x && cover_x < w && !matches!(spec.cover, Cover::Shops | Cover::Lot | Cover::Water) {
                            pb.put(cover_x, py, tint(shade(ground_style(spec.cover).2, 0.28), level));
                        }
                    }
                    let (a, b) = (spans[1].0.max(0), w.min(spans[1].1));
                    if b > a {
                        let tone = if matches!(spec.cover, Cover::Shops | Cover::Lot) || section.bridge { WALK } else { VERGE };
                        pb.fill_row(py, a, b, tint(tone[band], level));
                    }
                    let (a, b) = (spans[2].0.max(0), w.min(spans[2].1));
                    if b > a {
                        let tone = if style.apron == Apron::Walk { WALK } else { SHOULDER };
                        pb.fill_row(py, a, b, tint(tone[(trunc_i(z / 2.5) & 1) as usize], level));
                    }
                }
                let (a, b) = (left.max(0), w.min(right));
                if b > a {
                    let mut surface = if trunc_i(z / 4.0) & 1 != 0 { style.tone_a } else { style.tone_b };
                    if section.bridge {
                        surface = shade_to(surface, 0.25, rgb(150, 150, 150));
                    }
                    match section.canopy {
                        Canopy::Tunnel => surface = shade(surface, 0.30),
                        Canopy::Partial => surface = shade(surface, 0.12),
                        Canopy::Open => {}
                    }
                    pb.fill_row(py, a, b, tint(surface, level));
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
                        let yellow = tint(rgb(228, 188, 60), level);
                        let start = trunc_i(mid - line as f64 / 2.0);
                        for x in 0i64.max(start)..w.min(start + line) {
                            pb.put(x, py, yellow);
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
            for &(near_edge, far_edge, arm, inner, outer, tone) in &marks {
                if near_edge < beyond && far_edge > ahead {
                    let fill = tint(tone, level);
                    let sides: &[i64] = if arm == 0 { &[-1, 1] } else if arm < 0 { &[-1] } else { &[1] };
                    for &side in sides {
                        let (xa, xb);
                        if inner < 0.0 {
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
                            let (p, q) = (trunc_i(base + sm * inner), trunc_i(base + sm * outer));
                            xa = p.min(q);
                            xb = p.max(q);
                        }
                        let (xa, xb) = (xa.max(0), w.min(xb + 1));
                        if xb > xa {
                            pb.fill_row(py, xa, xb, fill);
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
        let station = fmod_py(self.d + ahead, self.scene.length);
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
            self.plan_fill(pb, py, 0, at, PLAN_LAWN, station, origin, m, level, t);
        }
        let mut before: Option<u8> = None;
        let kerb = if t > 0.1 { Some(tint(shade(PLAN_GROUND[PLAN_LAWN as usize].2, 0.28), level)) } else { None };
        let soft = |code: u8| matches!(code, PLAN_FLOWERS | PLAN_SHRUBS | PLAN_MULCH);
        for (index, &code) in codes.iter().enumerate() {
            let end = w.min(0i64.max(trunc_i(origin + m * ends[index])));
            if end > at {
                self.plan_fill(pb, py, at, end, code, station, origin, m, level, t);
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
            self.plan_fill(pb, py, at, w, PLAN_LAWN, station, origin, m, level, t);
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn plan_fill(&self, pb: &mut PixelBuffer, py: i64, a: i64, b: i64, code: u8, station: f64, origin: f64, m: f64, level: i64, t: f64) {
        let (pattern, size, tone_a, tone_b) = PLAN_GROUND[code as usize];
        let band = trunc_i(station / size) & 1;
        match pattern {
            PlanPattern::Flat => pb.fill_row(py, a, b, tint(tone_a, level)),
            PlanPattern::Z => pb.fill_row(py, a, b, tint(if band != 0 { tone_a } else { tone_b }, level)),
            PlanPattern::Speck => {
                pb.fill_row(py, a, b, tint(tone_a, level));
                if t >= 0.09 {
                    let inv = 1.0 / fmax(1.0, m * size);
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
                pb.fill_row(y, a, b, tint(if trunc_i(z / stripe) & 1 != 0 { tone_a } else { tone_b }, level));
                if cover == Cover::Water && t > 0.1 {
                    let seed = hash2(trunc_i(z * 1.7), a);
                    if imod(seed, 2) == 0 {
                        let x = a + imod(seed, b - a);
                        pb.fill_row(y, x, b.min(x + 3), tint(rgb(176, 208, 224), level));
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
            Cover::Shops => vec![(if self.scene.city { Wall::Facade } else { Wall::Shopfront }, fmax(2.5, spec.edge), 1.0)],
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
                        if b - a < 0.05 {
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
                            if pb - pa >= 0.05 {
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
                        if ahead > 0.5 && ((imod(seed, 5) == 0 && urban) || (section.road == Road::Highway && imod(seed, 9) == 0)) {
                            out.push((ahead, thing(Painter::Lamp, 0.2, 0))); // only town bridges are lit
                        }
                        continue;
                    }
                    let tree = |offset, kind| Scene::Tree { side, offset, seed, kind };
                    if cover == Cover::Woods {
                        if ahead < 190.0 {
                            let kind = if imod(seed, 7) == 0 { TreeKind::Pine } else { TreeKind::Oak };
                            out.push((ahead, tree(fmax(2.0, spec.edge + imod(seed >> 4, 6) as f64 - 1.0), kind)));
                        }
                    } else if spec.line && imod(seed, 2) == 0 {
                        out.push((ahead, tree(fmax(2.0, spec.edge * 0.5 + 1.5), TreeKind::Oak)));
                    } else if matches!(cover, Cover::Lawn | Cover::Yards | Cover::Campus | Cover::Golf | Cover::Cemetery)
                        && imod(seed, if cover == Cover::Campus { 5 } else { 9 }) == 0
                    {
                        let kind = if imod(seed, 3) == 0 { TreeKind::Pine } else { TreeKind::Maple };
                        out.push((ahead, tree(spec.edge + 2.0 + imod(seed >> 3, 28) as f64, kind)));
                    } else if cover == Cover::Scrub && imod(seed, 3) == 0 {
                        let kind = if imod(seed, 2) != 0 { TreeKind::Bush } else { TreeKind::Maple };
                        out.push((ahead, tree(spec.edge + imod(seed >> 3, 20) as f64, kind)));
                    } else if matches!(cover, Cover::Meadow | Cover::Marsh) && imod(seed, 8) == 0 {
                        out.push((ahead, tree(spec.edge + 2.0 + imod(seed >> 3, 30) as f64, TreeKind::Bush)));
                    } else if ahead > 0.5 && cover == Cover::Hay && imod(seed, 9) == 0 {
                        out.push((ahead, thing(Painter::Bale, spec.edge + 4.0 + imod(seed >> 3, 40) as f64, 0)));
                    } else if ahead > 0.5 && cover == Cover::Pasture && imod(seed, 13) == 0 {
                        out.push((ahead, thing(Painter::Cow, spec.edge + 5.0 + imod(seed >> 3, 30) as f64, seed)));
                    } else if ahead > 0.5 && cover == Cover::Cemetery && imod(seed, 2) == 0 {
                        out.push((ahead, thing(Painter::Stone, spec.edge + 2.0 + imod(seed >> 3, 22) as f64, seed)));
                    } else if ahead > 0.5 && cover == Cover::Lot && imod(seed, 2) == 0 {
                        out.push((ahead, thing(Painter::Car, spec.edge + 3.0 + imod(seed >> 3, 4) as f64 * 5.5, seed)));
                    }
                    if urban && matches!(cover, Cover::Shops | Cover::Yards | Cover::Campus) {
                        if ahead > 0.5 && imod(seed, 5) == 1 && cover != Cover::Campus {
                            out.push((ahead, thing(Painter::Car, -1.3, seed)));
                        } else if ahead > 0.5 && imod(seed, 7) == 3 {
                            out.push((ahead, thing(Painter::Lamp, 1.0, 0)));
                        } else if imod(seed, 6) == 2 && cover == Cover::Shops {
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
        let start = fmod_py(self.d, self.scene.length);
        let (lo, hi) = (start + SLABS[0], start + far);
        if hi <= plan.start || lo >= plan.end {
            return;
        }
        let off = self.offset;
        // (how far to the side, near end, far end, style, dim)
        let mut seen: Vec<(f64, (f64, f64, f64), (f64, f64, f64), usize, i64)> = Vec::new();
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
            // A wall that faces the rider is in half light; one alongside is lit or shaded by the sun.
            let dim = if (d1 - d0).abs() > (a1 - a0).abs() {
                1
            } else if ((d0 + d1) / 2.0 > off) == self.sun_left {
                0
            } else {
                2
            };
            let (near, beyond) = if a0 <= a1 { ((a0, d0, wall.u0), (a1, d1, wall.u1)) } else { ((a1, d1, wall.u1), (a0, d0, wall.u0)) };
            seen.push((((d0 + d1) / 2.0 - off).abs(), near, beyond, wall.style, dim));
        }
        // Painted from the far end of the sight line to the near: among equals, the outermost first.
        seen.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal)); // stable, like sort(reverse=True)
        for &(_, (an, dn, un), (af, df, uf), style, dim) in &seen {
            let depth = af - an;
            if depth < 0.05 {
                if SLABS[0] < an && an < far {
                    out.push((af, Scene::PlanWall { an, dn, un, af, df, uf, style, dim }));
                }
                continue;
            }
            for pair in SLABS.windows(2) {
                let (a, b) = (fmax(an, pair[0]), fmin(fmin(af, pair[1]), far));
                if b - a < 0.02 {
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
            Scene::PlanWall { an, dn, un, af, df, uf, style, dim } => return self.plan_wall(pb, an, dn, un, af, df, uf, style, dim),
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
            Scene::Pole { gap, .. } => self.pole(pb, x, base, m, level, ahead, side, offset, gap),
            Scene::Thing { painter, seed, .. } => paint(painter, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), seed, side),
            _ => unreachable!(),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn slab(&self, pb: &mut PixelBuffer, kind: Wall, side: i64, offset: f64, height: f64, near: f64, far: f64, width: f64) {
        let (cell_size, repeat) = kind.grain();
        let w = self.w;
        let (t0, y0) = self.view.project(far);
        let (t1, y1) = self.view.project(near);
        let (x0, x1) = (self.x(t0, side, offset, width), self.x(t1, side, offset, width));
        let span = x1 - x0;
        let (r0, r1) = (round_i(x0), round_i(x1));
        let (first, mut last) = (r0.min(r1), r0.max(r1));
        if last == first {
            last = first + 1;
        }
        let clip = pb.clip_bottom;
        for x in first.max(0)..w.min(last) {
            let f = if span.abs() < 0.01 { 0.5 } else { fmin(1.0, fmax(0.0, (x as f64 + 0.5 - x0) / span)) };
            let t = t0 + f * (t1 - t0);
            let base = trunc_i(y0 + f * (y1 - y0));
            let cell = trunc_i((self.d + NEAR / t - NEAR) / cell_size);
            let (mut tall, mut front) = (height, None);
            if kind.is_front() {
                let s = self.storefront(kind, side, cell);
                tall = s.0;
                front = s.3;
            }
            let n = 1i64.max(trunc_i(tall * self.unit * t + 0.5));
            if n > 400 {
                continue;
            }
            with_column(kind, n, imod(cell, repeat), haze_level(t), front, |first, column| {
                let top = base - column.len() as i64 + 1;
                let skip = (first as i64).max(-top);
                let stop = (column.len() as i64).min(clip - top);
                for i in skip..stop {
                    if let Some(tone) = column[i as usize] {
                        pb.put(x, top + i, tone);
                    }
                }
            });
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
            with_column(kind, n, cell, level, None, |first, column| {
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
        let (t, y) = self.view.project(ahead);
        let (base, level) = (trunc_i(y), haze_level(t));
        let cell = trunc_i((self.d + ahead + 0.6) / kind.grain().0);
        let (tall, paint, floors, _) = self.storefront(kind, side, cell);
        let n = trunc_i(tall * self.unit * t + 0.5);
        if !(2 <= n && n <= 400) {
            return;
        }
        let b = idiv(cell, FACADE_CELLS);
        let wall = paint.unwrap_or(FACADES[imod(b, 8) as usize]);
        let storeys = if floors != 0 {
            floors
        } else if kind == Wall::Shopfront {
            2
        } else {
            2i64.max(round_i(tall / 3.6))
        };
        let lit = (side < 0) == self.sun_left; // the sun side of the street lights the end walls facing the rider
        let face = tint(shade(wall, if lit { 0.0 } else { 0.22 }), level);
        let trim = tint(shade_to(wall, 0.45, rgb(236, 230, 214)), level);
        let (dark, glass) = (tint(shade(wall, 0.42), level), tint(rgb(58, 78, 96), level));
        let corner = self.x(t, side, offset, width);
        let depth = self.spread * t * 15.0; // a main-street building runs back about fifteen metres
        let (lo, hi) = if side > 0 { (corner, corner + depth) } else { (corner - depth, corner) };
        let (top, per) = (base - n + 1, n as f64 / storeys as f64);
        let cornice = 1i64.max(round_i(per * 0.14));
        // A side wall is mostly plain brick: coursing, a downspout, a side door, and on some buildings
        // the ghost of an advertisement painted across the upper floor.
        let seed = hash2(b, 5);
        let course = tint(shade(wall, if lit { 0.08 } else { 0.30 }), level);
        let ghost = storeys > 1 && imod(seed, 3) == 0;
        let sign = tint(shade(lighten(wall, 0.34), if lit { 0.0 } else { 0.18 }), level);
        let letters = tint(shade(wall, if lit { 0.25 } else { 0.40 }), level);
        let coursed = n >= 10 && wall.0 as i64 > wall.2 as i64 + 30; // brick shows its courses when it is close
        for x in 0i64.max(trunc_i(lo))..self.w.min(trunc_i(hi) + 1) {
            let mut f = (x as f64 + 0.5 - lo) / fmax(1.0, hi - lo);
            if side <= 0 {
                f = 1.0 - f; // 0 at the street corner, 1 at the back of the lot
            }
            let pane = (0.18 < f && f < 0.32) || (0.55 < f && f < 0.69);
            let spout = n >= 8 && 0.02 < f && f < 0.05;
            let door = 0.72 < f && f < 0.84;
            for i in 0i64.max(-top)..n.min(pb.clip_bottom - top) {
                let storey = (storeys - 1).min(trunc_i(i as f64 / per));
                let part = i as f64 / per - storey as f64;
                let tone = if i < cornice {
                    trim
                } else if f > 0.94 || spout {
                    dark // the back corner, the downspout
                } else if ghost && storey == 0 && 0.12 < f && f < 0.80 && 0.25 < part && part < 0.85 {
                    let band = (0.40 < part && part < 0.50) || (0.62 < part && part < 0.70);
                    if band && imod(trunc_i(f * 40.0), 3) != 0 {
                        letters
                    } else {
                        sign
                    }
                } else if pane && storey < storeys - 1 && 0.3 < part && part < 0.7 {
                    glass // a few windows on the upper floor of the side wall
                } else if door && storey == storeys - 1 && part > 0.38 {
                    dark
                } else if coursed && imod(i, 3) == 2 {
                    course
                } else {
                    face
                };
                pb.put(x, top + i, tone);
            }
        }
    }

    /// Screen x of a point *right* metres to the right of a plan's centre line.
    #[inline]
    fn plan_x(&self, t: f64, right: f64) -> f64 {
        self.geo.middle(fmin(t, 1.0)) + self.spread * t * (right - self.offset)
    }

    /// A flat piece of wall from its near end to its far end: metres ahead, right and along the wall.
    #[allow(clippy::too_many_arguments)]
    fn plan_wall(&self, pb: &mut PixelBuffer, an: f64, dn: f64, un: f64, af: f64, df: f64, uf: f64, style: usize, dim: i64) {
        let Some(plan) = self.plan else { return };
        let style = plan.styles[style];
        let tall = hall_height(style);
        let (t0, y0) = self.view.project(af);
        let (t1, y1) = self.view.project(an);
        let (x0, x1) = (self.plan_x(t0, df), self.plan_x(t1, dn));
        let (span, depth) = (x1 - x0, af - an);
        let (r0, r1) = (round_i(x0), round_i(x1));
        let (first_x, mut last_x) = (r0.min(r1), r0.max(r1));
        if last_x == first_x {
            last_x = first_x + 1;
        }
        let clip = pb.clip_bottom;
        for x in first_x.max(0)..self.w.min(last_x) {
            let f = if span.abs() < 0.01 { 0.5 } else { fmin(1.0, fmax(0.0, (x as f64 + 0.5 - x0) / span)) };
            let t = t0 + f * (t1 - t0);
            let base = trunc_i(y0 + f * (y1 - y0));
            // How far along the piece this column looks: by its depth, or straight across a wall seen square on.
            let g = if depth > 0.05 { fmin(1.0, fmax(0.0, (af - (NEAR / t - NEAR)) / depth)) } else { f };
            let n = 1i64.max(trunc_i(tall * self.unit * t + 0.5));
            if n <= 400 {
                let cell = imod(trunc_i((uf + (un - uf) * g) / HALL_PITCH), HALL_CELLS);
                with_hall_column(style, dim, n, cell, haze_level(t), |first, column| {
                    let top = base - column.len() as i64 + 1;
                    let skip = (first as i64).max(-top);
                    let stop = (column.len() as i64).min(clip - top);
                    for i in skip..stop {
                        if let Some(tone) = column[i as usize] {
                            pb.put(x, top + i, tone);
                        }
                    }
                });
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
    fn pole(&self, pb: &mut PixelBuffer, x: f64, base: f64, m: f64, level: i64, ahead: f64, side: i64, offset: f64, gap: f64) {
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
        // The wire runs on to the next pole towards the camera.
        let nearer = ahead - gap;
        if nearer > -NEAR * 0.8 {
            let (t2, y2) = if nearer >= 0.0 {
                self.view.project(fmax(0.0, nearer))
            } else {
                let t2 = NEAR / (NEAR + nearer);
                (t2, self.view.project(0.0).1 + (t2 - 1.0) * (self.h as f64 * 0.56))
            };
            let width = road_width(self.section(fmax(0.0, nearer)).road);
            let x2 = self.x(t2, side, offset, width);
            let top2 = y2 - 9.5 * self.unit * t2;
            let wire = tint(rgb(52, 52, 58), 8i64.min(level + 1));
            let topf = top as f64;
            let steps = trunc_i(fmax(fmax((x2 - x).abs(), (top2 - topf).abs()), 1.0));
            let sag = 0.9 * m;
            for n in 0..=steps {
                let f = n as f64 / steps as f64;
                // Towards a pole behind the rider the wire climbs out of sight: let it melt into the sky
                // rather than slash across it.
                let alpha = if nearer < 0.0 { 0.8 * pw(1.0 - f, 2.0) } else { 0.9 - 0.15 * f };
                if alpha > 0.06 {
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
                _ => {
                    let arm = if kind == "t-left" { -1 } else { 1 };
                    let x = self.x(t, arm, 2.4, width);
                    paint(Painter::Sign, &mut Brush::new(pb, x, base, m, level).sun(self.sun_left), 0, arm);
                    if !mark.label.is_empty() {
                        self.label(x, base - 3.6 * m, &mark.label, ahead, rgb(240, 244, 240), rgb(28, 104, 64), 85.0, 1);
                    }
                }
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
