//! Roadside scenery indexed by distance (`scenery.py`), read from the same two CSV tables.

use std::path::Path;

use crate::gzip::read_table;
use crate::pymath::{bisect_right, fmod_py};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Cover {
    Corn,
    Soy,
    Wheat,
    Hay,
    Pasture,
    Meadow,
    Lawn,
    Golf,
    Cemetery,
    Scrub,
    Marsh,
    Woods,
    Water,
    Yards,
    Shops,
    Campus,
    Lot,
    Industrial,
    /// Anything the renderer does not know draws as meadow but matches no named cover.
    Other,
}

impl Cover {
    pub fn parse(s: &str) -> Cover {
        use Cover::*;
        match s {
            "corn" => Corn,
            "soy" => Soy,
            "wheat" => Wheat,
            "hay" => Hay,
            "pasture" => Pasture,
            "meadow" => Meadow,
            "lawn" => Lawn,
            "golf" => Golf,
            "cemetery" => Cemetery,
            "scrub" => Scrub,
            "marsh" => Marsh,
            "woods" => Woods,
            "water" => Water,
            "yards" => Yards,
            "shops" => Shops,
            "campus" => Campus,
            "lot" => Lot,
            "industrial" => Industrial,
            _ => Other,
        }
    }

    /// `COVERS`: the plain-ASCII class.
    pub fn ascii_class(self) -> &'static str {
        use Cover::*;
        match self {
            Corn | Soy | Wheat | Hay => "field",
            Pasture | Meadow | Lawn | Golf | Cemetery | Scrub | Marsh => "grass",
            Woods => "woods",
            Water => "water",
            Yards => "town",
            Shops | Lot | Industrial => "shops",
            Campus => "campus",
            Other => "grass",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Beyond {
    Open,
    Woods,
    Treeline,
    Town,
    Water,
    Hill,
    Other,
}

impl Beyond {
    fn parse(s: &str) -> Beyond {
        match s {
            "open" => Beyond::Open,
            "woods" => Beyond::Woods,
            "treeline" => Beyond::Treeline,
            "town" => Beyond::Town,
            "water" => Beyond::Water,
            "hill" => Beyond::Hill,
            _ => Beyond::Other,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Road {
    Path,
    Lane,
    Road,
    Highway,
    Street,
    Avenue,
    Brick,
}

impl Road {
    fn parse(s: &str) -> Result<Road, String> {
        Ok(match s {
            "path" => Road::Path,
            "lane" => Road::Lane,
            "road" => Road::Road,
            "highway" => Road::Highway,
            "street" => Road::Street,
            "avenue" => Road::Avenue,
            "brick" => Road::Brick,
            _ => return Err(format!("unknown road kind {s:?}")),
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Canopy {
    Open,
    Partial,
    Tunnel,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Poles {
    None,
    Left,
    Right,
    Both,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Side {
    pub cover: Cover,
    pub beyond: Beyond,
    pub edge: f64,
    pub line: bool,
}

impl Side {
    /// `Side.parse("cover/beyond/edge/trees")`.
    pub fn parse(text: &str) -> Result<Side, String> {
        let mut parts = text.split('/');
        let cover = parts.next().unwrap_or_default();
        let beyond = parts.next().unwrap_or_default();
        let edge = parts.next().unwrap_or_default();
        let trees = parts.next().unwrap_or_default();
        let beyond = if beyond.is_empty() { "open" } else { beyond };
        let edge = if edge.is_empty() { 5.0 } else { edge.trim().parse::<f64>().map_err(|e| format!("edge {edge:?}: {e}"))? };
        if !edge.is_finite() || edge < 0.0 {
            return Err(format!("invalid roadside edge {edge}"));
        }
        Ok(Side { cover: Cover::parse(cover), beyond: Beyond::parse(beyond), edge, line: trees == "line" })
    }
}

#[derive(Clone, PartialEq, Debug)]
pub struct Section {
    pub left: Side,
    pub right: Side,
    pub canopy: Canopy,
    pub road: Road,
    pub poles: Poles,
    pub bridge: bool,
    pub name: String,
}

impl Section {
    pub fn side(&self, right: bool) -> &Side {
        if right {
            &self.right
        } else {
            &self.left
        }
    }

    /// The coarse cover on each side, as the plain-ASCII view draws it.
    pub fn sides(&self) -> (&'static str, &'static str) {
        (self.left.cover.ascii_class(), self.right.cover.ascii_class())
    }
}

#[derive(Clone, PartialEq, Debug)]
pub struct Landmark {
    pub distance: i64,
    pub side: i64,
    pub kind: String,
    pub setback: i64,
    pub size: String,
    pub walls: String,
    pub roof: String,
    pub label: String,
    pub floors: i64,
}

pub struct Scenery {
    pub length: f64,
    starts: Vec<f64>,
    sections: Vec<Section>,
    landmarks: Vec<Landmark>,
    stations: Vec<f64>,
    pub city: bool,
}

/// `scenery._wrap`: *distance* into `[0, length)`, even when a tiny negative distance makes
/// Python's float `%` return `length` itself.
pub fn wrap(distance: f64, length: f64) -> f64 {
    let offset = fmod_py(distance, length);
    if offset >= length {
        0.0
    } else {
        offset
    }
}

impl Default for Side {
    fn default() -> Side {
        Side { cover: Cover::parse("meadow"), beyond: Beyond::parse("open"), edge: 5.0, line: false }
    }
}

impl Default for Section {
    fn default() -> Section {
        Section {
            left: Side::default(),
            right: Side::default(),
            canopy: Canopy::Open,
            road: Road::Lane,
            poles: Poles::None,
            bridge: false,
            name: String::new(),
        }
    }
}

impl Scenery {
    pub fn new(length: f64, mut sections: Vec<(i64, Section)>, mut landmarks: Vec<Landmark>) -> Result<Scenery, String> {
        if sections.is_empty() {
            sections.push((0, Section::default()));
        }
        let starts: Vec<f64> = sections.iter().map(|(s, _)| *s as f64).collect();
        if !length.is_finite() || length <= 0.0 || starts[0] != 0.0 || starts[starts.len() - 1] >= length
            || starts.windows(2).any(|pair| pair[1] <= pair[0])
        {
            return Err("roadside sections must increase from zero and start within the lap".into());
        }
        let sections: Vec<Section> = sections.into_iter().map(|(_, s)| s).collect();
        landmarks.sort_by_key(|m| m.distance); // stable, like sorted()
        let stations = landmarks.iter().map(|m| m.distance as f64).collect();
        let (mut longest, mut run) = (0.0f64, 0.0f64);
        for (index, section) in sections.iter().enumerate() {
            let end = if index + 1 < starts.len() { starts[index + 1] } else { length };
            run = if section.left.cover == section.right.cover && section.right.cover == Cover::Shops {
                run + end - starts[index]
            } else {
                0.0
            };
            longest = longest.max(run);
        }
        Ok(Scenery { length, starts, sections, landmarks, stations, city: longest >= 400.0 })
    }

    pub fn at(&self, distance: f64) -> &Section {
        &self.sections[bisect_right(&self.starts, wrap(distance, self.length)).saturating_sub(1)]
    }

    /// Sections met over the next *horizon* metres as (from, to, section), nearest first.
    pub fn spans(&self, distance: f64, horizon: f64) -> Vec<(f64, f64, &Section)> {
        let mut out = Vec::new();
        let mut station = wrap(distance, self.length);
        let mut ahead = 0.0f64;
        let n = self.starts.len();
        let mut index = bisect_right(&self.starts, station).saturating_sub(1);
        while ahead < horizon {
            let end = if index + 1 < n { self.starts[index + 1] } else { self.length };
            let r = crate::pymath::fmin(horizon, ahead + end - station);
            out.push((ahead, r, &self.sections[index]));
            ahead = r;
            station = end;
            if index + 1 == n {
                index = 0;
                station = 0.0;
            } else {
                index += 1;
            }
        }
        out
    }

    /// Landmarks from *behind* metres back to *horizon* metres on, wrapping the lap.
    pub fn landmarks_ahead(&self, distance: f64, horizon: f64, behind: f64) -> Vec<(f64, &Landmark)> {
        let station = wrap(distance, self.length);
        let mut out = Vec::new();
        for start in [station, station - self.length, station + self.length] {
            let lo = bisect_right(&self.stations, start - behind);
            let hi = bisect_right(&self.stations, start + horizon);
            if lo < hi {
                for mark in &self.landmarks[lo..hi] {
                    out.push((mark.distance as f64 - start, mark));
                }
            }
        }
        out
    }

    pub fn landmarks(&self) -> &[Landmark] {
        &self.landmarks
    }
}

/// A small CSV reader for Python's default dialect: quoted fields, doubled quotes, embedded newlines.
pub fn read_csv(text: &str) -> Vec<Vec<String>> {
    let mut rows = Vec::new();
    let mut row = Vec::new();
    let mut field = String::new();
    let mut quoted = false;
    let mut at_start = true;
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if quoted {
            if c == '"' {
                if chars.peek() == Some(&'"') {
                    field.push('"');
                    chars.next();
                } else {
                    quoted = false;
                }
            } else {
                field.push(c);
            }
            continue;
        }
        match c {
            '"' if at_start => {
                quoted = true;
                at_start = false;
            }
            ',' => {
                row.push(std::mem::take(&mut field));
                at_start = true;
            }
            '\r' | '\n' => {
                if c == '\r' && chars.peek() == Some(&'\n') {
                    chars.next();
                }
                row.push(std::mem::take(&mut field));
                if row.len() > 1 || !at_start {
                    rows.push(std::mem::take(&mut row));
                } else {
                    row.clear();
                }
                at_start = true;
            }
            _ => {
                field.push(c);
                at_start = false;
            }
        }
    }
    if !at_start || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

/// `csv.DictReader` rows: missing trailing fields read as empty.
fn dict_rows(text: &str) -> (Vec<String>, Vec<Vec<String>>) {
    let mut rows = read_csv(text);
    if rows.is_empty() {
        return (Vec::new(), rows);
    }
    let header = rows.remove(0);
    for row in rows.iter_mut() {
        while row.len() < header.len() {
            row.push(String::new());
        }
    }
    (header, rows)
}

fn col(header: &[String], name: &str) -> Result<usize, String> {
    header.iter().position(|h| h == name).ok_or(format!("missing column {name}"))
}

fn int(text: &str) -> Result<i64, String> {
    text.trim().parse::<i64>().map_err(|e| format!("{text:?}: {e}"))
}

pub fn load_scenery(data: &Path, slug: &str, length: f64) -> Result<Scenery, String> {
    let text = read_table(data, "roadsides")?;
    let (h, rows) = dict_rows(&text);
    let c = |n| col(&h, n);
    let (route, start, left, right, canopy, road, poles, bridge, name) =
        (c("route")?, c("start_m")?, c("left")?, c("right")?, c("canopy")?, c("road")?, c("poles")?, c("bridge")?, c("name")?);
    let mut sections = Vec::new();
    for r in rows.iter().filter(|r| r[route] == slug) {
        let canopy = match if r[canopy].is_empty() { "open" } else { r[canopy].as_str() } {
            "open" => Canopy::Open,
            "partial" => Canopy::Partial,
            "tunnel" => Canopy::Tunnel,
            other => return Err(format!("unknown canopy {other:?}")),
        };
        let poles = match if r[poles].is_empty() { "none" } else { r[poles].as_str() } {
            "none" => Poles::None,
            "left" => Poles::Left,
            "right" => Poles::Right,
            "both" => Poles::Both,
            other => return Err(format!("unknown poles {other:?}")),
        };
        sections.push((
            int(&r[start])?,
            Section {
                left: Side::parse(&r[left])?,
                right: Side::parse(&r[right])?,
                canopy,
                road: Road::parse(if r[road].is_empty() { "lane" } else { &r[road] })?,
                poles,
                bridge: r[bridge] == "1",
                name: r[name].clone(),
            },
        ));
    }
    let text = read_table(data, "landmarks")?;
    let (h, rows) = dict_rows(&text);
    let c = |n| col(&h, n);
    let (route, distance, side, kind, setback, size, walls, roof, label) =
        (c("route")?, c("distance_m")?, c("side")?, c("kind")?, c("setback_m")?, c("size")?, c("walls")?, c("roof")?, c("label")?);
    let mut marks = Vec::new();
    for r in rows.iter().filter(|r| r[route] == slug) {
        let (size_word, floors) = match r[size].split_once('/') {
            Some((a, b)) => (a.to_string(), if b.is_empty() { 0 } else { int(b)? }),
            None => (r[size].clone(), 0),
        };
        marks.push(Landmark {
            distance: int(&r[distance])?,
            side: match r[side].as_str() {
                "left" => -1,
                "right" => 1,
                _ => 0,
            },
            kind: r[kind].clone(),
            setback: int(&r[setback])?,
            size: size_word,
            walls: r[walls].clone(),
            roof: r[roof].clone(),
            label: r[label].clone(),
            floors,
        });
    }
    Scenery::new(length, sections, marks)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn csv_keeps_quoted_fields_and_recognizes_line_endings() {
        let rows = read_csv("a,\"b\nc\"\rd,e\r\n\n\"\"\n\"\"");
        assert_eq!(rows, [vec!["a", "b\nc"], vec!["d", "e"], vec![""], vec![""]]);
    }

    #[test]
    fn invalid_roadside_spans_are_rejected() {
        assert!(Scenery::new(0.0, vec![], vec![]).is_err());
        let sections = vec![(0, Section::default()), (20, Section::default()), (10, Section::default())];
        assert!(Scenery::new(100.0, sections, vec![]).is_err());
        assert!(Side::parse("woods/open/NaN").is_err());
    }
}
