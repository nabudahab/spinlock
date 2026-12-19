//! Roadside scenery indexed by distance (`scenery.py`), read from the same CSV tables.

use std::collections::BTreeMap;
use std::path::Path;

use crate::color::{colour, rgb, Rgb};
use crate::gzip::read_table;
use crate::pymath::{bisect_right, fmax, fmin, fmod_py, trunc_i};
use crate::sprites::{Painter, TreeKind};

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
        let mut parts: Vec<&str> = text.split('/').collect();
        parts.extend(["", "", ""]);
        let (cover, beyond, edge, trees) = (parts[0], parts[1], parts[2], parts[3]);
        let beyond = if beyond.is_empty() { "open" } else { beyond };
        let edge = if edge.is_empty() { 5.0 } else { edge.trim().parse::<f64>().map_err(|e| format!("edge {edge:?}: {e}"))? };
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

/// `SURFACES`: the letters a plan's ground rows are written in (see docs/scenery.md).
pub const SURFACES: &str = "cagpkbdmfwxhyje";

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum HallRoof {
    Tile,
    Slate,
    Flat,
}

/// What a plan's wall is made of: a hedge, or a hall of *storeys* in the colour *body* under a roof.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct PlanStyle {
    pub hedge: bool,
    pub body: Rgb,
    pub roof: HallRoof,
    pub storeys: i64,
}

/// One copy of a plan's ground: (right edges in metres, surfaces) for every *step* metres of ride.
pub struct PlanLevel {
    pub step: f64,
    pub cell: f64,
    pub half: f64,
    pub rows: Vec<(Vec<f64>, Vec<u8>)>,
}

#[derive(Clone, Copy, Debug)]
pub struct PlanWall {
    pub s0: f64,
    pub d0: f64,
    pub s1: f64,
    pub d1: f64,
    pub u0: f64,
    pub u1: f64,
    pub style: usize,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum PlanKind {
    Tree(TreeKind),
    Thing(Painter),
    Gateway,
}

#[derive(Clone, Debug)]
pub struct PlanThing {
    pub station: f64,
    pub right: f64,
    pub kind: PlanKind,
    pub variant: i64,
    pub size: i64,
    pub caption: String,
}

#[derive(Clone, Debug)]
pub struct PlanName {
    pub station: f64,
    pub right: f64,
    pub height: f64,
    pub label: String,
}

/// A stretch of a course drawn from a ground plan, in metres along the ride and to its right (`Plan`).
pub struct Plan {
    pub start: f64,
    pub end: f64,
    pub step: f64,
    /// (lat, lon, metres the rider keeps right of the plan's centre line) every *step*
    pub axis: Vec<(f64, f64, f64)>,
    /// finest first
    pub levels: Vec<PlanLevel>,
    /// ordered by where each ends
    pub walls: Vec<PlanWall>,
    pub wall_ends: Vec<f64>,
    pub reach: f64,
    pub styles: Vec<PlanStyle>,
    /// ordered by station
    pub things: Vec<PlanThing>,
    pub thing_stations: Vec<f64>,
    pub names: Vec<PlanName>,
}

impl Plan {
    fn row(&self, station: f64) -> ((f64, f64, f64), (f64, f64, f64), f64) {
        let count = self.axis.len() as i64;
        let f = fmin(count as f64 - 1.0, fmax(0.0, (station - self.start) / self.step));
        let n = (count - 2).min(trunc_i(f));
        (self.axis[n as usize], self.axis[n as usize + 1], f - n as f64)
    }

    /// How far right of the plan's centre line the rider is at *station*.
    pub fn offset(&self, station: f64) -> f64 {
        let (a, b, f) = self.row(station);
        a.2 + (b.2 - a.2) * f
    }

    /// Latitude and longitude of the plan's centre line at *station*.
    pub fn place(&self, station: f64) -> (f64, f64) {
        let (a, b, f) = self.row(station);
        (a.0 + (b.0 - a.0) * f, a.1 + (b.1 - a.1) * f)
    }

    /// The (right edges in metres, surfaces) of the ground row of *level* under *station*.
    pub fn ground(&self, level: usize, station: f64) -> &(Vec<f64>, Vec<u8>) {
        let l = &self.levels[level];
        &l.rows[(l.rows.len() as i64 - 1).min(0i64.max(trunc_i((station - self.start) / l.step))) as usize]
    }

    /// The ground under *station* as `ground` gives it, with slanted sides kept straight.
    ///
    /// Where the rows either side of *station* hold the same surfaces in the same order, each edge
    /// slides from its place in one row to its place in the next rather than jumping there. The
    /// slid edges are written to *slid*.
    pub fn edges<'a>(&'a self, level: usize, station: f64, slid: &'a mut Vec<f64>) -> (&'a [f64], &'a [u8]) {
        let l = &self.levels[level];
        let f = (station - self.start) / l.step - 0.5;
        let n = trunc_i(f);
        if f > 0.0 && n + 1 < l.rows.len() as i64 {
            let (ends, codes) = &l.rows[n as usize];
            let (after, others) = &l.rows[n as usize + 1];
            if codes == others {
                let k = f - n as f64;
                slid.clear();
                slid.extend(ends.iter().zip(after).map(|(a, b)| a + (b - a) * k));
                return (&slid[..], &codes[..]);
            }
        }
        let (ends, codes) = self.ground(level, station);
        (&ends[..], &codes[..])
    }
}

pub struct Scenery {
    pub length: f64,
    starts: Vec<f64>,
    sections: Vec<Section>,
    landmarks: Vec<Landmark>,
    stations: Vec<f64>,
    pub city: bool,
    pub plan: Option<Plan>,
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
        Ok(Scenery { length, starts, sections, landmarks, stations, city: longest >= 400.0, plan: None })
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
            '\r' => {}
            '\n' => {
                row.push(std::mem::take(&mut field));
                if !(row.len() == 1 && row[0].is_empty()) {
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
    if !field.is_empty() || !row.is_empty() {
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

pub(crate) fn int(text: &str) -> Result<i64, String> {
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
    let mut scenery = Scenery::new(length, sections, marks)?;
    scenery.plan = load_plan(data, slug)?;
    Ok(scenery)
}

/// The ground plan of course *slug*, or None where it has none (`load_plan`).
pub fn load_plan(data: &Path, slug: &str) -> Result<Option<Plan>, String> {
    if !(data.join("plans.csv.gz").exists()
        || data.join("plans.csv").exists()
        || crate::gzip::embedded_table("plans").is_some())
    {
        return Ok(None);
    }
    let text = read_table(data, "plans")?;
    // Columns: route, kind, a, b, c, d, e, style, label
    let (_, rows) = dict_rows(&text);
    let tenth = |text: &str| -> Result<f64, String> { Ok(int(text)? as f64 / 10.0) };
    let mut head = None;
    let mut steps: BTreeMap<i64, (f64, f64, f64)> = BTreeMap::new();
    let mut ground: BTreeMap<i64, Vec<(Vec<f64>, Vec<u8>)>> = BTreeMap::new();
    let (mut axis, mut walls, mut things, mut names) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    let mut keys: Vec<(String, String, i64)> = Vec::new();
    let mut styles: Vec<PlanStyle> = Vec::new();
    for r in rows.iter().filter(|r| r.len() >= 9 && r[0] == slug) {
        let kind = r[1].as_str();
        match kind {
            "plan" => head = Some((tenth(&r[2])?, tenth(&r[3])?, tenth(&r[4])?)),
            "level" => {
                steps.insert(int(&r[2])?, (tenth(&r[3])?, tenth(&r[4])?, tenth(&r[5])?));
            }
            "a" => axis.push((int(&r[3])? as f64 / 1e7, int(&r[4])? as f64 / 1e7, int(&r[5])? as f64 / 100.0)),
            "w" => {
                let (s0, d0, s1, d1, u0) = (tenth(&r[2])?, tenth(&r[3])?, tenth(&r[4])?, tenth(&r[5])?, tenth(&r[6])?);
                let parts: Vec<&str> = r[7].split('/').collect();
                if parts.len() != 3 {
                    return Err(format!("plan wall style {:?}", r[7]));
                }
                let key = (parts[0].to_string(), parts[1].to_string(), int(parts[2])?);
                let style = match keys.iter().position(|k| *k == key) {
                    Some(found) => found,
                    None => {
                        let roof = match parts[1] {
                            "tile" => HallRoof::Tile,
                            "slate" => HallRoof::Slate,
                            "flat" => HallRoof::Flat,
                            other => return Err(format!("unknown plan roof {other:?}")),
                        };
                        // HALL_WALLS.get(wall) or colour(wall) or HALL_WALLS["brick"]
                        let body = match parts[0] {
                            "brick" => rgb(158, 84, 64),
                            "limestone" => rgb(206, 198, 178),
                            other => colour(other).unwrap_or(rgb(158, 84, 64)),
                        };
                        styles.push(PlanStyle { hedge: parts[0] == "hedge", body, roof, storeys: key.2 });
                        keys.push(key);
                        keys.len() - 1
                    }
                };
                let u1 = u0 + ((s1 - s0) * (s1 - s0) + (d1 - d0) * (d1 - d0)).sqrt();
                walls.push(PlanWall { s0, d0, s1, d1, u0, u1, style });
            }
            "t" | "p" => {
                let name = r[7].as_str();
                let what = if kind == "t" {
                    PlanKind::Tree(match name {
                        "oak" => TreeKind::Oak,
                        "maple" => TreeKind::Maple,
                        "pine" => TreeKind::Pine,
                        "bush" => TreeKind::Bush,
                        "street" => TreeKind::Street,
                        other => return Err(format!("unknown plan tree {other:?}")),
                    })
                } else if name == "gateway" {
                    PlanKind::Gateway
                } else {
                    PlanKind::Thing(Painter::get(name).ok_or(format!("unknown plan painter {name:?}"))?)
                };
                things.push(PlanThing {
                    station: tenth(&r[2])?,
                    right: tenth(&r[3])?,
                    kind: what,
                    variant: int(&r[4])?,
                    size: int(&r[5])?,
                    caption: r[8].clone(),
                });
            }
            "n" => names.push(PlanName { station: tenth(&r[2])?, right: tenth(&r[3])?, height: tenth(&r[4])?, label: r[8].clone() }),
            _ if kind.starts_with('g') => {
                let level = int(&kind[1..])?;
                let (_, cell, half) = *steps.get(&level).ok_or(format!("plan ground before its level {level}"))?;
                let (mut ends, mut codes, mut cells, mut count) = (Vec::new(), Vec::new(), 0i64, 0i64);
                for ch in r[7].chars() {
                    if let Some(digit) = ch.to_digit(10) {
                        count = count * 10 + digit as i64;
                    } else {
                        if !codes.is_empty() {
                            cells += count;
                            ends.push(cells as f64 * cell - half);
                        }
                        codes.push(SURFACES.find(ch).ok_or(format!("unknown plan surface {ch:?}"))? as u8);
                        count = 0;
                    }
                }
                cells += count;
                ends.push(cells as f64 * cell - half);
                ground.entry(level).or_default().push((ends, codes));
            }
            _ => {}
        }
    }
    let Some((start, end, step)) = head else {
        return Ok(None);
    };
    let mut levels = Vec::new();
    for (level, &(row_step, cell, half)) in &steps {
        let rows = ground.remove(level).ok_or(format!("plan level {level} has no ground"))?;
        levels.push(PlanLevel { step: row_step, cell, half, rows });
    }
    // Stable sorts, like list.sort(key=...).
    walls.sort_by(|a, b| fmax(a.s0, a.s1).partial_cmp(&fmax(b.s0, b.s1)).unwrap_or(std::cmp::Ordering::Equal));
    things.sort_by(|a, b| a.station.partial_cmp(&b.station).unwrap_or(std::cmp::Ordering::Equal));
    let wall_ends = walls.iter().map(|w| fmax(w.s0, w.s1)).collect();
    let reach = walls.iter().fold(0.0f64, |reach, w| fmax(reach, (w.s1 - w.s0).abs()));
    let thing_stations = things.iter().map(|t| t.station).collect();
    Ok(Some(Plan { start, end, step, axis, levels, walls, wall_ends, reach, styles, things, thing_stations, names }))
}
