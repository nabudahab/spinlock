//! Colours: the Python `(r, g, b)` tuples, mixing, haze and the scout's colour words.

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug, Default)]
pub struct Rgb(pub u8, pub u8, pub u8);

#[inline]
pub const fn rgb(r: u8, g: u8, b: u8) -> Rgb {
    Rgb(r, g, b)
}

#[inline]
fn c(v: f64) -> u8 {
    let i = v as i64;
    debug_assert!((0..=255).contains(&i), "colour channel {v} out of range");
    i as u8
}

/// `screen._mix`: blend with rounding.
#[inline]
pub fn mix(a: Rgb, b: Rgb, t: f64) -> Rgb {
    if t <= 0.0 {
        return a;
    }
    if t >= 1.0 {
        return b;
    }
    Rgb(
        c(a.0 as f64 + (b.0 as i64 - a.0 as i64) as f64 * t + 0.5),
        c(a.1 as f64 + (b.1 as i64 - a.1 as i64) as f64 * t + 0.5),
        c(a.2 as f64 + (b.2 as i64 - a.2 as i64) as f64 * t + 0.5),
    )
}

pub const HAZE: Rgb = rgb(178, 208, 228);

/// `sprites.tint`: fade towards the horizon haze; level runs from 0 (near) to 8 (far).
#[inline]
pub fn tint(v: Rgb, level: i64) -> Rgb {
    if level <= 0 {
        return v;
    }
    let f = level.min(8) as f64 * 0.056;
    Rgb(
        c(v.0 as f64 + (HAZE.0 as i64 - v.0 as i64) as f64 * f),
        c(v.1 as f64 + (HAZE.1 as i64 - v.1 as i64) as f64 * f),
        c(v.2 as f64 + (HAZE.2 as i64 - v.2 as i64) as f64 * f),
    )
}

pub const SHADE_TO: Rgb = rgb(18, 34, 28);

/// `sprites.shade`.
#[inline]
pub fn shade_to(v: Rgb, amount: f64, towards: Rgb) -> Rgb {
    Rgb(
        c(v.0 as f64 + (towards.0 as i64 - v.0 as i64) as f64 * amount),
        c(v.1 as f64 + (towards.1 as i64 - v.1 as i64) as f64 * amount),
        c(v.2 as f64 + (towards.2 as i64 - v.2 as i64) as f64 * amount),
    )
}

#[inline]
pub fn shade(v: Rgb, amount: f64) -> Rgb {
    shade_to(v, amount, SHADE_TO)
}

#[inline]
pub fn lighten(v: Rgb, amount: f64) -> Rgb {
    shade_to(v, amount, rgb(250, 248, 240))
}

/// `sprites.PAINT`.
pub fn paint(name: &str) -> Option<Rgb> {
    Some(match name {
        "white" => rgb(234, 232, 224),
        "cream" => rgb(228, 214, 176),
        "yellow" => rgb(224, 198, 112),
        "tan" => rgb(198, 174, 136),
        "beige" => rgb(206, 188, 154),
        "brown" => rgb(124, 90, 66),
        "brick" => rgb(150, 78, 60),
        "red" => rgb(164, 54, 44),
        "blue" => rgb(96, 134, 172),
        "green" => rgb(70, 112, 76),
        "grey" | "gray" => rgb(166, 168, 170),
        "silver" => rgb(194, 198, 202),
        "charcoal" => rgb(72, 72, 78),
        "black" => rgb(46, 46, 50),
        "weathered" => rgb(130, 120, 106),
        "rusty" | "rust" => rgb(150, 98, 66),
        "stone" => rgb(198, 192, 176),
        "limestone" => rgb(204, 198, 180),
        "orange" => rgb(214, 120, 50),
        "concrete" => rgb(184, 180, 168),
        "slate" => rgb(78, 84, 92),
        "pink" => rgb(214, 160, 160),
        "copper" => rgb(104, 150, 132),
        "metal" => rgb(190, 194, 198),
        "glass" => rgb(120, 156, 176),
        "terracotta" => rgb(182, 96, 64),
        "maroon" => rgb(116, 44, 50),
        "olive" => rgb(112, 118, 70),
        "gold" => rgb(214, 176, 80),
        "navy" => rgb(44, 58, 96),
        "teal" => rgb(60, 124, 126),
        "purple" => rgb(110, 80, 130),
        "dark" => rgb(72, 72, 78),
        "light" => rgb(214, 212, 204),
        "pale" => rgb(218, 216, 208),
        "wood" => rgb(150, 112, 78),
        "steel" => rgb(176, 182, 188),
        "aluminium" => rgb(196, 200, 204),
        _ => return None,
    })
}

#[inline]
pub fn p(name: &str) -> Rgb {
    paint(name).expect("known paint")
}

enum Phrase {
    Named(&'static str),
    Exact(Rgb),
}

const PHRASES: &[(&str, Phrase)] = &[
    ("red brick", Phrase::Named("brick")),
    ("dark grey", Phrase::Named("charcoal")),
    ("dark gray", Phrase::Named("charcoal")),
    ("dark brown", Phrase::Exact(rgb(92, 66, 48))),
    ("dark green", Phrase::Exact(rgb(44, 84, 56))),
    ("dark red", Phrase::Exact(rgb(128, 44, 40))),
    ("light grey", Phrase::Exact(rgb(200, 202, 204))),
    ("light gray", Phrase::Exact(rgb(200, 202, 204))),
    ("light blue", Phrase::Exact(rgb(156, 190, 216))),
    ("light brown", Phrase::Exact(rgb(170, 134, 98))),
    ("off white", Phrase::Named("white")),
    ("buff", Phrase::Named("tan")),
    ("red tile", Phrase::Named("terracotta")),
    ("blue grey", Phrase::Named("slate")),
    ("blue gray", Phrase::Named("slate")),
    ("dark slate", Phrase::Named("slate")),
];

/// `sprites.colour`: a scout's colour words ('tan metal', 'grey shingle') as RGB, or None.
pub fn colour(text: &str) -> Option<Rgb> {
    let text = text.to_lowercase().replace('-', " ");
    for (phrase, value) in PHRASES {
        if text.contains(phrase) {
            return Some(match value {
                Phrase::Named(name) => p(name),
                Phrase::Exact(v) => *v,
            });
        }
    }
    for word in text.split_whitespace() {
        if let Some(v) = paint(word) {
            return Some(v);
        }
    }
    None
}
