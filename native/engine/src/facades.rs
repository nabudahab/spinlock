//! The walls of a ground plan's buildings, one texture column at a time.
//!
//! A wall's style names its material, roof, storeys, the kind of building it is and an accent colour (see
//! docs/scenery.md). Heights are metres above the ground floor. Facades are snapped to chunky world-space
//! cells and courses, simplified with distance, and extend in whole darker courses down to the pavement.

use crate::color::{lighten, rgb, shade, tint, Rgb};
use crate::pixels::PixelBuffer;
use crate::pymath::{hash2, idiv, imod, round_i, trunc_i};
use crate::scenery::{Front, HallRoof, PlanStyle};

pub const PITCH: f64 = 0.3; // metres per texture cell along a wall
pub const BAY: i64 = 12; // cells to a window bay
pub const CELLS: i64 = BAY * 8;
const COURSE_H: f64 = 0.45; // metres per chunky horizontal block course
const ROWS: i64 = 8; // vertical cells per storey

const TRIM: Rgb = rgb(214, 206, 186);
const DARK: Rgb = rgb(38, 36, 42);
const GLASS: Rgb = rgb(62, 84, 104);
const GLINT: Rgb = rgb(116, 146, 166);
const WARM: Rgb = rgb(206, 172, 104);
const TERRACOTTA: Rgb = rgb(58, 122, 92);
const ORANGE: Rgb = rgb(222, 108, 36);
const METAL: Rgb = rgb(226, 228, 226);
const CHARCOAL: Rgb = rgb(40, 38, 42);

/// The storey at which a split front changes from its body colour to its accent.
fn split_at(style: PlanStyle) -> i64 {
    if style.storeys <= 3 { 1 } else { 3 }
}

/// Metres of plinth, ground storey and each storey above it.
fn storeys(front: Front) -> (f64, f64, f64) {
    match front {
        Front::Hall | Front::Slits => (0.9, 3.8, 3.8),
        Front::Shop | Front::Awning => (0.0, 4.2, 3.5),
        Front::Flats => (0.0, 4.0, 3.1),
        Front::House => (0.45, 2.8, 2.8),
        Front::Garage => (0.0, 3.1, 3.1),
        Front::Glass => (0.0, 4.0, 3.3),
        Front::Stripes => (0.5, 3.2, 2.8),
        Front::Bank => (0.6, 6.4, 3.5),
        Front::Church => (0.6, 7.0, 3.5),
        Front::Canopy => (0.0, 4.4, 3.5),
        Front::Arcade => (0.0, 4.6, 3.2),
        Front::Panels => (0.0, 4.4, 3.2),
        Front::Split => (0.0, 4.2, 3.2),
        Front::Veranda => (0.0, 3.4, 4.0),
        Front::Columns => (1.6, 5.2, 5.0),
    }
}

/// Metres the roof shows above the eaves, and its colour.
fn roof(style: PlanStyle) -> (f64, Rgb) {
    match style.roof {
        HallRoof::Tile => (1.9, rgb(174, 86, 60)),
        HallRoof::Slate if style.front == Front::House => (1.7, rgb(92, 98, 108)),
        HallRoof::Slate => (2.6, rgb(92, 98, 108)),
        HallRoof::Flat => match style.front {
            Front::Hall => (0.7, if is_pale(style.body) { shade(style.body, 0.16) } else { TRIM }),
            Front::Stripes => (0.4, rgb(150, 152, 156)),
            Front::Bank => (0.6, TERRACOTTA),
            Front::Awning => (0.6, style.accent),
            Front::Glass => (0.8, rgb(150, 160, 164)),
            Front::Canopy => (2.5, style.accent),
            Front::Veranda => (1.2, rgb(109, 87, 79)),
            Front::Columns => (1.0, style.accent),
            Front::Panels | Front::Split => (0.7, lighten(style.accent, 0.12)),
            _ => (0.6, shade(style.body, 0.28)),
        },
    }
}

/// Metres from the ground floor to the top of a wall.
pub fn height(style: PlanStyle) -> f64 {
    let (base, ground, upper) = storeys(style.front);
    base + ground + (style.storeys - 1).max(0) as f64 * upper + roof(style).0
}

/// Detail level from vertical scale (pixels per metre) and horizontal footprint (metres of wall per pixel).
/// 0 = close block detail, 1 = medium clean windows, 2 = far simplified grid, 3 = very far flat massing.
#[inline]
pub fn lod(px_per_m: f64, du_px: f64) -> u8 {
    if px_per_m >= 3.2 && du_px <= 0.55 {
        0
    } else if px_per_m >= 1.35 && du_px <= 1.25 {
        1
    } else if px_per_m >= 0.50 && du_px <= 3.0 {
        2
    } else {
        3
    }
}

/// Texture cell index along a wall for a given detail level, avoiding aliasing at distance.
#[inline]
pub fn cell_for_lod(u: f64, detail: u8, du_px: f64) -> i64 {
    match detail {
        0 | 1 => imod(trunc_i(u / PITCH), CELLS),
        2 => {
            let step = if du_px > 1.5 { 3.6 } else { 1.8 };
            imod(trunc_i(u / step), 16)
        }
        _ => 0,
    }
}

#[inline]
fn is_pale(c: Rgb) -> bool {
    c.0 as u16 + c.1 as u16 + c.2 as u16 > 520
}

#[inline]
fn face_tone(tone: Rgb, dim: i64, level: i64) -> Rgb {
    tint(shade(tone, 0.18 * dim as f64), level)
}

#[inline]
fn pane_tone(bay: i64, storey: i64, k: i64) -> Rgb {
    match imod(hash2(bay * 7 + 3 + k, storey), 9) {
        0 => WARM,
        1 | 2 => GLINT,
        _ => GLASS,
    }
}

/// Calm 2-3 tone world-space block courses, enabled only when each course spans at least ~1.7 pixels.
fn block_wall(front: Front, body: Rgb, v: i64, y: f64, px_per_m: f64, detail: u8) -> Rgb {
    if detail != 0 || px_per_m * COURSE_H < 1.7 {
        return body;
    }
    let row = (y / COURSE_H).floor() as i64;
    match front {
        Front::House | Front::Slits | Front::Garage => {
            if imod(row, 2) == 0 { body } else { shade(body, 0.045) }
        }
        Front::Awning | Front::Glass | Front::Stripes | Front::Panels => body,
        _ => {
            let bcol = idiv(v + imod(row, 2) * 2, 4);
            match imod(hash2(bcol * 13 + 7, row * 17 + 3), 7) {
                0 | 1 => shade(body, 0.055),
                2 => lighten(body, 0.03),
                _ => body,
            }
        }
    }
}

/// Footing base colour: the building's own wall material a shade darker, in whole horizontal courses.
fn footing_raw(style: PlanStyle, v: i64, y: f64, px_per_m: f64, detail: u8) -> Rgb {
    let base_tone = match style.front {
        Front::Stripes => shade(ORANGE, 0.14),
        _ => shade(style.body, 0.16),
    };
    if detail <= 1 && px_per_m * COURSE_H >= 1.5 {
        let row = (y / COURSE_H).floor() as i64;
        if row == -1 && y < 0.0 {
            return shade(base_tone, 0.08);
        }
        if detail == 0 && px_per_m * COURSE_H >= 1.7 {
            let bcol = idiv(v + imod(row, 2) * 2, 4);
            return match imod(hash2(bcol * 11 + 5, row * 19 + 1), 5) {
                0 | 1 => shade(base_tone, 0.09),
                2 => lighten(base_tone, 0.04),
                _ => base_tone,
            };
        }
        if imod(row, 2) == 0 {
            return shade(base_tone, 0.07);
        }
    }
    base_tone
}

/// Close and medium detail facade colour at cell *v*, height *y* metres above the ground floor.
fn spot_near(style: PlanStyle, v: i64, y: f64, px_per_m: f64, detail: u8) -> Rgb {
    let (base, ground, upper) = storeys(style.front);
    let (body, accent) = (style.body, style.accent);
    let (bay, slot) = (idiv(v, BAY), imod(v, BAY));
    let storey = if y < base + ground { 0 } else { 1 + ((y - base - ground) / upper) as i64 };
    let storey_h = if storey == 0 { ground } else { upper };
    let part = if storey == 0 {
        (y - base) / ground
    } else {
        (y - base - ground) / upper - (storey - 1) as f64
    };
    let ry = ((part * ROWS as f64).floor() as i64).clamp(0, ROWS - 1);
    let show_trim = detail == 0 && (storey_h * px_per_m / ROWS as f64) >= 1.25;
    let plain = block_wall(style.front, body, v, y, px_per_m, detail);
    let sill_trim = if is_pale(body) { shade(body, 0.16) } else { TRIM };

    let window = |lo: i64, hi: i64, r_lo: i64, r_hi: i64, trim: Rgb| -> Option<Rgb> {
        if !(lo..=hi).contains(&slot) {
            return None;
        }
        if show_trim {
            if ry == r_lo - 1 || ry == r_hi + 1 {
                return Some(trim);
            }
            if (r_lo..=r_hi).contains(&ry) {
                return Some(pane_tone(bay, storey, lo));
            }
            None
        } else if (r_lo..=(r_hi + 1).min(ROWS - 1)).contains(&ry) {
            Some(pane_tone(bay, storey, lo))
        } else {
            None
        }
    };

    match style.front {
        Front::Hall => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            // Purdue's halls: a band of pale stone round the building above the ground floor.
            if storey == 1 && ry == 0 && style.roof == HallRoof::Tile {
                return shade(TRIM, 0.06);
            }
            if storey == 0 && imod(bay, 4) == 1 && (4..=7).contains(&slot) && ry < 6 {
                return if (5..=6).contains(&slot) { DARK } else { sill_trim };
            }
            // Strips of pale stone up a dark wall, where the accent says so.
            if is_pale(accent) && !is_pale(body) && imod(bay, 3) == 2 && slot <= 1 {
                return accent;
            }
            window(3, 8, 2, 5, sill_trim).unwrap_or(plain)
        }
        // Tall slots of dark glass running the whole height between limestone piers.
        Front::Slits => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            if storey == 0 {
                return if (2..=9).contains(&slot) && ry < 6 { GLASS } else { plain };
            }
            if imod(slot, 6) == 2 || imod(slot, 6) == 3 {
                return if ry == 0 { shade(GLASS, 0.34) } else { shade(GLASS, 0.16) };
            }
            plain
        }
        Front::Shop => {
            if storey == 0 {
                if ry == 7 {
                    return lighten(body, 0.22);
                }
                if ry >= 5 {
                    let plaque = show_trim && ry == 6 && (3..=8).contains(&slot) && imod(bay, 2) == 0;
                    return if plaque { TRIM } else if ry == 5 { shade(accent, 0.16) } else { accent };
                }
                if slot == 0 || slot == 11 {
                    return plain;
                }
                if imod(bay, 3) == 1 && (5..=7).contains(&slot) {
                    return if slot == 6 { DARK } else { lighten(DARK, 0.18) };
                }
                if ry == 0 {
                    return footing_raw(style, v, y, px_per_m, detail);
                }
                return if detail == 0 && (slot == 3 || slot == 4) && ry >= 3 { GLINT } else { pane_tone(bay, 0, slot / 5) };
            }
            window(2, 4, 2, 5, sill_trim).or_else(|| window(7, 9, 2, 5, sill_trim)).unwrap_or(plain)
        }
        // Harry's and Von's: cream plaster over one long brown awning.
        Front::Awning => {
            if storey == 0 {
                if ry >= 5 {
                    let sign = show_trim && ry == 6 && (4..=7).contains(&slot) && imod(bay, 2) == 1;
                    return if sign { TRIM } else if ry == 5 { shade(accent, 0.22) } else if ry == 7 { lighten(accent, 0.08) } else { accent };
                }
                if slot == 0 {
                    return shade(accent, 0.28);
                }
                if ry == 0 {
                    return shade(accent, 0.32);
                }
                return pane_tone(bay, 0, slot / 6);
            }
            if slot == 0 || ry == 7 {
                return accent;
            }
            window(4, 7, 2, 5, accent).unwrap_or(body)
        }
        Front::Flats => {
            if storey == 0 {
                if ry == 7 {
                    return accent;
                }
                if slot == 0 || slot == 6 {
                    return shade(body, 0.18);
                }
                if imod(bay, 5) == 2 && slot >= 8 {
                    return DARK;
                }
                if ry == 0 {
                    return footing_raw(style, v, y, px_per_m, detail);
                }
                return pane_tone(bay, 0, slot / 6);
            }
            if ry == 0 {
                return shade(body, 0.15);
            }
            let wall = if imod(bay, 4) == 3 { block_wall(style.front, accent, v, y, px_per_m, detail) } else { plain };
            if imod(bay, 4) == 1 && (2..=9).contains(&slot) {
                return if ry <= 2 { shade(TRIM, 0.22) } else if ry <= 6 { shade(GLASS, 0.34) } else { wall };
            }
            window(2, 4, 2, 5, sill_trim).or_else(|| window(7, 9, 2, 5, sill_trim)).unwrap_or(wall)
        }
        Front::House => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            if storey == 0 && imod(bay, 3) == 1 && (4..=6).contains(&slot) && ry < 6 {
                return accent;
            }
            window(2, 4, 2, 5, TRIM).or_else(|| window(7, 9, 2, 5, TRIM)).unwrap_or(plain)
        }
        Front::Garage => {
            if ry < 3 || slot == 0 {
                return plain;
            }
            if ry == 7 { shade(body, 0.14) } else { rgb(54, 56, 62) }
        }
        // Panes of a curtain wall in the accent colour.
        Front::Glass => {
            if storey == 0 && ry < 6 {
                return if imod(slot, 6) == 0 { body } else { GLASS };
            }
            if imod(slot, 4) == 0 || ry == 0 {
                return body;
            }
            match imod(hash2(bay * 3 + slot / 4, storey), 7) {
                0 => shade(accent, 0.50),
                1 | 2 => lighten(accent, 0.20),
                3 => shade(accent, 0.18),
                _ => accent,
            }
        }
        // Triple XXX: orange and black vertical boards over an orange base.
        Front::Stripes => {
            if y < base {
                return ORANGE;
            }
            let board = if imod(bay * BAY + slot, 6) < 3 { ORANGE } else { CHARCOAL };
            if storey == 0 {
                window(1, 4, 2, 5, TRIM).or_else(|| window(7, 10, 2, 5, TRIM)).unwrap_or(board)
            } else if imod(bay, 2) == 0 {
                window(4, 7, 2, 5, TRIM).unwrap_or(board)
            } else {
                board
            }
        }
        // Louis Sullivan's bank: dark brick with windows framed in green terracotta.
        Front::Bank => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            if (2..=9).contains(&slot) && (2..=5).contains(&ry) {
                let frame = slot == 2 || slot == 9 || ry == 2 || ry == 5;
                return if frame {
                    TERRACOTTA
                } else if detail == 0 && (slot == 5 || slot == 6) {
                    shade(TRIM, 0.18)
                } else {
                    GLASS
                };
            }
            if ry == 7 && imod(slot / 2, 2) == 0 { TERRACOTTA } else { plain }
        }
        Front::Arcade => {
            if storey == 0 {
                let open = (2..=9).contains(&slot) && ry <= 4 || (3..=8).contains(&slot) && ry == 5;
                return if open && ry == 0 { shade(accent, 0.2) } else if open { pane_tone(bay, 0, 1) } else { accent };
            }
            if storey == 1 && ry == 0 {
                return shade(accent, 0.12);
            }
            window(2, 4, 2, 5, sill_trim).or_else(|| window(7, 9, 2, 5, sill_trim)).unwrap_or(plain)
        }
        Front::Panels => {
            if storey == 0 {
                if ry == 7 {
                    return shade(accent, 0.2);
                }
                return if slot <= 1 || ry == 0 { shade(body, 0.12) } else { pane_tone(bay, 0, slot / 6) };
            }
            let tone = if imod(bay, 3) == 2 { accent } else { body };
            if imod(slot, 6) == 0 && imod(bay, 3) == 0 {
                return shade(tone, 0.1);
            }
            if (3..=8).contains(&slot) && (1..=5).contains(&ry) { pane_tone(bay, storey, slot / 6) } else { tone }
        }
        Front::Split => {
            let below = split_at(style);
            if storey == 0 {
                let glass = (2..=9).contains(&slot) && (1..=5).contains(&ry);
                return if glass { pane_tone(bay, 0, slot / 6) } else if ry == 7 { shade(accent, 0.1) } else { plain };
            }
            if storey == below && ry == 0 {
                return shade(accent, 0.14);
            }
            let (wall, trim) = if storey < below { (plain, sill_trim) } else { (accent, shade(accent, 0.14)) };
            window(3, 8, 2, 5, trim).unwrap_or(wall)
        }
        Front::Columns => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            if ry == 7 {
                return shade(accent, 0.1);
            }
            let bay_slot = imod(slot, 6);
            if bay_slot <= 1 {
                return if bay_slot == 0 { accent } else { shade(accent, 0.12) };
            }
            let open = (1..=5).contains(&ry) && (3..=4).contains(&bay_slot);
            if open { pane_tone(bay, storey, slot / 6) } else { shade(body, 0.06) }
        }
        Front::Veranda => {
            if storey == 0 {
                return if imod(bay, 5) == 2 && (4..=6).contains(&slot) && ry < 5 { DARK } else { plain };
            }
            match ry {
                1 => DARK,
                0 if slot % 3 == 0 => DARK,
                0 => shade(body, 0.2),
                1..=4 if slot >= 2 => pane_tone(bay, storey, slot / 7),
                1..=4 => plain,
                5 => shade(accent, 0.16),
                _ if slot % 3 == 0 => shade(accent, 0.08),
                _ => accent,
            }
        }
        // The University Book Store: brick with white letters, or shop glass, between piers in the accent colour.
        Front::Canopy => {
            if ry >= 5 {
                return if ry == 5 { shade(METAL, 0.22) } else if imod(slot, 3) == 0 { shade(METAL, 0.12) } else { METAL };
            }
            if slot <= 1 {
                return if ry == 0 { plain } else { accent };
            }
            match imod(bay, 3) {
                0 => {
                    let letter = show_trim && ry == 3 && imod(slot, 2) == 0 && slot >= 3;
                    if letter { METAL } else { plain }
                }
                1 if (6..=7).contains(&slot) => DARK,
                _ if ry == 0 => plain,
                _ => pane_tone(bay, 0, slot / 6),
            }
        }
        Front::Church => {
            if y < base {
                return footing_raw(style, v, y, px_per_m, detail);
            }
            let in_arch = (4..=7).contains(&slot) && ((2..=5).contains(&ry) || (ry == 6 && (5..=6).contains(&slot)));
            if in_arch {
                return if imod(slot + ry, 3) == 0 { WARM } else { rgb(70, 82, 130) };
            }
            plain
        }
    }
}

/// Simplified distant facade (LOD 2: flat tones with regular windows; LOD 3: calm flat massing).
fn spot_far(style: PlanStyle, v: i64, y: f64, px_per_m: f64, detail: u8) -> Rgb {
    let (base, ground, upper) = storeys(style.front);
    let (body, accent) = (style.body, style.accent);
    let storey = if y < base + ground { 0 } else { 1 + ((y - base - ground) / upper) as i64 };
    let storey_h = if storey == 0 { ground } else { upper };
    let part = if storey == 0 {
        (y - base) / ground
    } else {
        (y - base - ground) / upper - (storey - 1) as f64
    };
    let ry = ((part * ROWS as f64).floor() as i64).clamp(0, ROWS - 1);
    let win_col = detail == 2 && (v & 1) == 1;

    if detail >= 3 {
        return match style.front {
            Front::Stripes => ORANGE,
            Front::Awning if storey == 0 && ry >= 4 => accent,
            Front::Canopy if ry >= 5 => shade(METAL, 0.08),
            Front::Arcade if storey == 0 => shade(accent, 0.14),
            Front::Split if storey >= split_at(style) => accent,
            Front::Veranda if storey > 0 && ry >= 5 => accent,
            Front::Shop if storey == 0 && ry >= 5 => accent,
            Front::Shop | Front::Flats | Front::Glass if storey == 0 && ry < 5 => shade(GLASS, 0.16),
            Front::Glass => accent,
            _ => {
                if storey_h * px_per_m >= 2.5 && ry == 0 {
                    shade(body, 0.12)
                } else {
                    body
                }
            }
        };
    }

    match style.front {
        Front::Stripes => {
            if y < base {
                ORANGE
            } else if win_col {
                CHARCOAL
            } else {
                ORANGE
            }
        }
        Front::Slits => {
            if y < base {
                shade(body, 0.16)
            } else if win_col {
                shade(GLASS, 0.18)
            } else {
                body
            }
        }
        Front::Glass => {
            if ry == 0 {
                body
            } else if win_col {
                shade(accent, 0.18)
            } else {
                accent
            }
        }
        Front::Awning => {
            if storey == 0 {
                if ry >= 4 { accent } else { shade(GLASS, 0.15) }
            } else if win_col && (2..=5).contains(&ry) {
                GLASS
            } else {
                body
            }
        }
        Front::Shop => {
            if storey == 0 {
                if ry >= 5 { accent } else if ry == 0 { shade(body, 0.22) } else { GLASS }
            } else if win_col && (2..=5).contains(&ry) {
                if imod(hash2(v / 2, storey), 11) == 0 { WARM } else { GLASS }
            } else {
                body
            }
        }
        Front::Arcade => {
            if storey == 0 {
                if win_col && ry < 6 { shade(GLASS, 0.1) } else { accent }
            } else if win_col && (2..=5).contains(&ry) {
                GLASS
            } else {
                body
            }
        }
        Front::Panels => {
            if storey == 0 {
                shade(GLASS, 0.1)
            } else if win_col && (1..=5).contains(&ry) {
                GLASS
            } else if imod(v, 6) >= 4 {
                accent
            } else {
                body
            }
        }
        Front::Split => {
            if win_col && (2..=5).contains(&ry) { GLASS } else if storey < split_at(style) { body } else { accent }
        }
        Front::Veranda => {
            if storey > 0 && ry >= 5 { accent } else if storey > 0 && ry >= 1 && win_col { GLASS } else { body }
        }
        Front::Canopy => {
            if ry >= 5 { shade(METAL, 0.06) } else if win_col && ry >= 1 { GLASS } else { body }
        }
        Front::Bank => {
            if y < base {
                shade(body, 0.16)
            } else if win_col && (2..=5).contains(&ry) {
                TERRACOTTA
            } else {
                body
            }
        }
        Front::Garage => {
            if ry < 3 { body } else { rgb(54, 56, 62) }
        }
        Front::Flats => {
            if storey == 0 {
                if ry >= 6 { accent } else if win_col { GLASS } else { shade(body, 0.16) }
            } else if win_col && (2..=5).contains(&ry) {
                if imod(hash2(v / 2, storey), 11) == 0 { WARM } else { GLASS }
            } else {
                body
            }
        }
        _ => {
            if y < base {
                shade(body, 0.16)
            } else if win_col && (2..=5).contains(&ry) {
                if imod(hash2(v / 2, storey), 11) == 0 { WARM } else { GLASS }
            } else {
                body
            }
        }
    }
}

/// The colour of row *i* from the top of a wall *n* pixels tall, at cell *v* along it.
pub fn pixel(n: i64, i: i64, v: i64, level: i64, style: PlanStyle, dim: i64, detail: u8) -> Rgb {
    let (rise, cover) = roof(style);
    let tall = height(style);
    let px_per_m = n as f64 / tall;
    let y = ((n - i) as f64 - 0.5) / n as f64 * tall;
    let tone = if y < tall - rise {
        if detail <= 1 {
            spot_near(style, v, y, px_per_m, detail)
        } else {
            spot_far(style, v, y, px_per_m, detail)
        }
    } else if style.roof == HallRoof::Flat {
        let band = style.front == Front::Canopy && ((y - (tall - rise)) / rise * 6.0) as i64 == 3; // a raised band in the plaster
        if i == 0 && n >= 6 {
            lighten(cover, 0.14)
        } else if style.front == Front::Canopy && detail <= 1 && imod(v, 2 * BAY) <= 2 {
            lighten(cover, 0.1) // the piers run up through the parapet
        } else if band {
            shade(cover, 0.1)
        } else {
            cover
        }
    } else {
        let up = (y - (tall - rise)) / rise;
        if up > 0.80 {
            lighten(cover, 0.18)
        } else if up < 0.26 {
            shade(cover, 0.50) // the eaves
        } else if detail == 0 && imod(v, 4) == 0 {
            shade(cover, 0.08)
        } else {
            cover
        }
    };
    face_tone(tone, dim, level)
}

/// One column of a wall, top first.
pub fn column(n: i64, v: i64, level: i64, style: PlanStyle, dim: i64, detail: u8) -> Vec<Option<Rgb>> {
    (0..n).map(|i| Some(pixel(n, i, v, level, style, dim, detail))).collect()
}

/// Draw the wall's own darker-course footing below *base* down to *ground*, keeping any ground-floor
/// door anchored on the pavement and shop windows cleanly meeting a low bulkhead above it.
#[allow(clippy::too_many_arguments)]
pub fn draw_slope_ground(
    pb: &mut PixelBuffer,
    x: i64,
    base: i64,
    ground: i64,
    clip: i64,
    px_per_m: f64,
    v: i64,
    level: i64,
    style: PlanStyle,
    dim: i64,
    detail: u8,
) {
    let py_lo = (base + 1).max(0);
    let py_hi = clip.min(ground + 1);
    if py_lo >= py_hi {
        return;
    }
    let base_tone = match style.front {
        Front::Stripes => shade(ORANGE, 0.14),
        _ => shade(style.body, 0.16),
    };
    let col_mid = face_tone(base_tone, dim, level);
    let course_px = px_per_m * COURSE_H;
    if detail > 1 || course_px < 1.5 {
        for py in py_lo..py_hi {
            pb.put(x, py, col_mid);
        }
        return;
    }
    let col_dk = face_tone(shade(base_tone, 0.09), dim, level);
    let col_lt = face_tone(lighten(base_tone, 0.04), dim, level);
    let col_cap = face_tone(shade(base_tone, 0.08), dim, level);
    let inv_course = 1.0 / course_px;
    let fine = detail == 0 && course_px >= 1.7;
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
    let inv = 1.0 / px_per_m.max(1e-4);
    let footing_m = (ground - base) as f64 * inv;
    if footing_m <= 0.25 {
        return;
    }
    let (bay, slot) = (idiv(v, BAY), imod(v, BAY));
    let (plinth, ground_h, _) = storeys(style.front);

    // Doors meet the pavement directly instead of floating above the footing.
    let door_info: Option<(Rgb, f64, f64)> = match style.front {
        Front::Shop if imod(bay, 3) == 1 && (5..=7).contains(&slot) => {
            let tone = if slot == 6 { DARK } else { lighten(DARK, 0.18) };
            Some((tone, 2.2, ground_h * 5.0 / 8.0))
        }
        Front::Flats if imod(bay, 5) == 2 && slot >= 8 => Some((DARK, 2.2, ground_h * 7.0 / 8.0)),
        Front::House if imod(bay, 3) == 1 && (4..=6).contains(&slot) => Some((style.accent, 2.2, plinth + ground_h * 6.0 / 8.0)),
        Front::Hall if imod(bay, 4) == 1 && (4..=7).contains(&slot) => {
            let sill_trim = if is_pale(style.body) { shade(style.body, 0.16) } else { TRIM };
            let tone = if (5..=6).contains(&slot) { DARK } else { sill_trim };
            Some((tone, 2.4, plinth + ground_h * 6.0 / 8.0))
        }
        _ => None,
    };
    if let Some((door_raw, door_h, ceiling_m)) = door_info {
        let ceil_py = base - round_i(ceiling_m * px_per_m) + 1;
        let door_top = (ground - round_i(door_h * px_per_m) + 1).max(ceil_py);
        // Replace the old lifted door area above the new door top with wall/transom.
        for py in ceil_py.max(0)..clip.min(door_top.min(base + 1)) {
            let y_above = ((base - py) as f64 + 0.5) * inv;
            let fill_raw = if matches!(style.front, Front::Shop | Front::Flats) {
                pane_tone(bay, 0, slot / 5)
            } else {
                block_wall(style.front, style.body, v, y_above, px_per_m, detail)
            };
            pb.put(x, py, face_tone(fill_raw, dim, level));
        }
        let door_col = face_tone(door_raw, dim, level);
        for py in door_top.max(0)..clip.min(ground + 1) {
            pb.put(x, py, door_col);
        }
        return;
    }

    // Shopfront display glass extends down toward a low bulkhead above the pavement.
    let shop_glass: Option<Rgb> = match style.front {
        Front::Shop if slot != 0 && slot != 11 => Some(if detail == 0 && (slot == 3 || slot == 4) { GLINT } else { pane_tone(bay, 0, slot / 5) }),
        Front::Awning if slot != 0 => Some(pane_tone(bay, 0, slot / 6)),
        Front::Flats if slot != 0 && slot != 6 => Some(pane_tone(bay, 0, slot / 6)),
        _ => None,
    };
    if let Some(glass_raw) = shop_glass {
        let bulk_px = 1i64.max(round_i(0.55 * px_per_m));
        let max_ext_px = round_i(1.6 * px_per_m);
        let glass_bot = (ground - bulk_px).min(base + max_ext_px);
        let old_bulk_top = base - round_i((ground_h / ROWS as f64) * px_per_m) + 1;
        if glass_bot > old_bulk_top {
            let glass_col = face_tone(glass_raw, dim, level);
            for py in old_bulk_top.max(0)..clip.min(glass_bot + 1) {
                pb.put(x, py, glass_col);
            }
        }
    }
}
