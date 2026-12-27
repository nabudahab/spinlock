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
    /// Near a city centre: its shops are taller.
    pub city: bool,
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
pub const SURFACES: &str = "cagpkbdmfwxhyjeru";

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum HallRoof {
    Tile,
    Slate,
    Flat,
}

/// What kind of building a plan's wall belongs to, which decides its windows and ground floor.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Front {
    Hall,
    Shop,
    Awning,
    Flats,
    House,
    Garage,
    Glass,
    Slits,
    Stripes,
    Bank,
    Church,
    /// One storey of brick and shop glass between piers, under a sloping metal canopy and a plain parapet.
    Canopy,
    /// Windows over a ground floor of arches in the accent colour.
    Arcade,
    /// Tall bands of body and accent colour side by side, as on new apartment blocks and hotels.
    Panels,
    /// Storeys of the body colour, one below a low building and three below a tall one, and the accent colour above.
    Split,
    /// A brick storey, and above it shop windows behind a railing under a deep pale fascia.
    Veranda,
    /// Tall windows between pale columns over a stone base.
    Columns,
}

impl Front {
    fn parse(text: &str) -> Result<Front, String> {
        Ok(match text {
            "hall" => Front::Hall,
            "shop" => Front::Shop,
            "awning" => Front::Awning,
            "flats" => Front::Flats,
            "house" => Front::House,
            "garage" => Front::Garage,
            "glass" => Front::Glass,
            "slits" => Front::Slits,
            "stripes" => Front::Stripes,
            "bank" => Front::Bank,
            "church" => Front::Church,
            "canopy" => Front::Canopy,
            "arcade" => Front::Arcade,
            "panels" => Front::Panels,
            "split" => Front::Split,
            "veranda" => Front::Veranda,
            "columns" => Front::Columns,
            other => return Err(format!("unknown plan front {other:?}")),
        })
    }
}

/// A colour name, or six hexadecimal digits.
fn wall_colour(text: &str) -> Option<Rgb> {
    if text.len() == 6 {
        if let Ok(v) = u32::from_str_radix(text, 16) {
            return Some(rgb((v >> 16) as u8, (v >> 8) as u8, v as u8));
        }
    }
    colour(text)
}

/// A plan's low walls.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Low {
    Hedge,
    /// The edge of a bridge.
    Parapet,
    /// The steel side of a truss bridge.
    Truss,
    /// A black railing.
    Railing,
    /// A black railing with coloured glass along its top.
    Mosaic,
}

impl Low {
    pub fn height(self) -> f64 {
        match self {
            Low::Hedge | Low::Parapet => 0.9,
            Low::Truss => 6.5,
            Low::Railing | Low::Mosaic => 1.1,
        }
    }

    fn parse(text: &str) -> Option<Low> {
        match text {
            "hedge" => Some(Low::Hedge),
            "parapet" => Some(Low::Parapet),
            "truss" => Some(Low::Truss),
            "railing" => Some(Low::Railing),
            "mosaic" => Some(Low::Mosaic),
            _ => None,
        }
    }
}

/// What a plan's wall is made of: a hedge, or a building of *storeys* in the colour *body* under a roof.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct PlanStyle {
    /// A hedge or parapet, drawn as a low wall that follows the ground.
    pub low: Option<Low>,
    pub body: Rgb,
    pub roof: HallRoof,
    pub storeys: i64,
    pub front: Front,
    pub accent: Rgb,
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
    /// Elevation of the ground floor and metres the ground falls below it along the building, or None for a wall
    /// that follows the ground.
    pub floor: Option<(f64, f64)>,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Paint {
    Solid,
    /// Two lines side by side.
    Double,
    Dash,
    /// Bars that point along the ride, for a crossing the rider rides over.
    Zebra,
    /// Bars that point across it, for a crossing beside the rider.
    Ladder,
}

/// A line of paint on the road, from (s0, d0) to (s1, d1), or a crossing that fills that box.
#[derive(Clone, Copy, Debug)]
pub struct PlanMark {
    pub s0: f64,
    pub d0: f64,
    pub s1: f64,
    pub d1: f64,
    pub width: f64,
    pub paint: Paint,
    pub yellow: bool,
}

/// Metres of ride per bucket of `Plan::mark_rows`.
const MARK_ROW: f64 = 8.0;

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
    pub marks: Vec<PlanMark>,
    /// The marks that touch each stretch of MARK_ROW metres.
    mark_rows: Vec<Vec<u32>>,
}

/// Metres sideways an edge of the ground may slide from one row of a plan to the next.
const PLAN_SLIDE: f64 = 8.0;

/// Metres of its start that a plan covering the whole lap repeats after its end: as far as a rider sees.
const PLAN_REPEAT: f64 = crate::view::FAR + 20.0;

impl Plan {
    /// In a plan that covers the whole lap, stand a copy of what is at its start after its end, for a rider
    /// looking on from one lap into the next. The ground needs no copy: `station` wraps.
    fn close(&mut self, length: f64) {
        if self.end - self.start < length - 1.0 {
            return;
        }
        let last = self.start + PLAN_REPEAT;
        let walls: Vec<PlanWall> = self.walls.iter().filter(|w| fmax(w.s0, w.s1) < last).cloned().collect();
        self.walls.extend(walls.into_iter().map(|w| PlanWall { s0: w.s0 + length, s1: w.s1 + length, ..w }));
        self.wall_ends = self.walls.iter().map(|w| fmax(w.s0, w.s1)).collect();
        let things: Vec<PlanThing> = self.things.iter().filter(|t| t.station < last).cloned().collect();
        self.things.extend(things.into_iter().map(|t| PlanThing { station: t.station + length, ..t }));
        self.thing_stations = self.things.iter().map(|t| t.station).collect();
        self.end = self.start + length;
    }

    /// Where a point of a lap *length* metres long falls along the plan, which may start before the lap does.
    /// Outside the plan this is the station closest before its start.
    #[inline]
    pub fn station(&self, distance: f64, length: f64) -> f64 {
        let station = fmod_py(distance, length);
        if station >= self.end { station - length } else { station }
    }

    #[inline]
    pub fn covers(&self, distance: f64, length: f64) -> bool {
        let station = self.station(distance, length);
        self.start <= station && station < self.end
    }

    pub fn marks_at(&self, station: f64) -> impl Iterator<Item = &PlanMark> {
        let row = ((station - self.start) / MARK_ROW).max(0.0) as usize;
        self.mark_rows
            .get(row)
            .into_iter()
            .flatten()
            .map(|&i| &self.marks[i as usize])
            .filter(move |mark| mark.s0 <= station && station < mark.s1)
    }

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
    /// An edge between two surfaces that the next row also has, close by, slides from its place in one
    /// row to its place in the next rather than jumping there: within two rows' length of ride, and never
    /// less than `PLAN_SLIDE`, so that an edge crossing the ride at a slant near the rider is one straight
    /// line rather than a staircase. The slid edges are written to *slid*.
    pub fn edges<'a>(&'a self, level: usize, station: f64, slid: &'a mut Vec<f64>) -> (&'a [f64], &'a [u8]) {
        let l = &self.levels[level];
        let f = (station - self.start) / l.step - 0.5;
        let n = trunc_i(f);
        if f > 0.0 && n + 1 < l.rows.len() as i64 {
            let (ends, codes) = &l.rows[n as usize];
            let (after, others) = &l.rows[n as usize + 1];
            let k = f - n as f64;
            slid.clear();
            if codes == others {
                slid.extend(ends.iter().zip(after).map(|(a, b)| a + (b - a) * k));
                return (&slid[..], &codes[..]);
            }
            let (ends, codes, after, others, k) = if k < 0.5 { (ends, codes, after, others, k) } else { (after, others, ends, codes, 1.0 - k) };
            let reach = fmax(2.0 * l.step, PLAN_SLIDE);
            let mut from = 0;
            for (i, &end) in ends.iter().enumerate() {
                let mut to = end;
                if i + 1 < codes.len() {
                    while from < after.len() && after[from] < end - reach {
                        from += 1;
                    }
                    let twin = (from..after.len().min(others.len().saturating_sub(1)))
                        .take_while(|&j| after[j] <= end + reach)
                        .filter(|&j| others[j] == codes[i] && others[j + 1] == codes[i + 1])
                        .min_by(|&a, &b| (after[a] - end).abs().total_cmp(&(after[b] - end).abs()));
                    if let Some(j) = twin {
                        to = end + (after[j] - end) * k;
                    }
                }
                slid.push(to);
            }
            return (&slid[..], &codes[..]);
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
    city_centres: Vec<(f64, f64)>,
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
            city: false,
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
        let (mut run, mut run_start) = (0.0f64, 0.0f64);
        let mut city_centres = Vec::new();
        for (index, section) in sections.iter().enumerate() {
            let end = if index + 1 < starts.len() { starts[index + 1] } else { length };
            if section.left.cover == section.right.cover && section.right.cover == Cover::Shops {
                if run == 0.0 {
                    run_start = starts[index];
                }
                run += end - starts[index];
            } else {
                if run >= 400.0 {
                    city_centres.push((run_start, starts[index]));
                }
                run = 0.0;
            }
        }
        if run >= 400.0 {
            city_centres.push((run_start, length));
        }
        let mut scenery = Scenery { length, starts, sections, landmarks, stations, city_centres, plan: None };
        for index in 0..scenery.sections.len() {
            scenery.sections[index].city = scenery.city_near(scenery.starts[index]);
        }
        Ok(scenery)
    }

    /// Whether *distance* is near a city centre (400 m or more of shops on both sides).
    pub fn city_near(&self, distance: f64) -> bool {
        if self.city_centres.is_empty() {
            return false;
        }
        let d = wrap(distance, self.length);
        for &(lo, hi) in &self.city_centres {
            for shift in [-self.length, 0.0, self.length] {
                if lo + shift - 1500.0 <= d && d <= hi + shift + 1500.0 {
                    return true;
                }
            }
        }
        false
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
                city: false,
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
    if let Some(plan) = &mut scenery.plan {
        plan.close(length);
    }
    Ok(scenery)
}

/// Decode letter/count pairs into cumulative right edges and matching surfaces.
fn ground_row(mut runs: &str, cell: f64, half: f64) -> Result<(Vec<f64>, Vec<u8>), String> {
    let (mut ends, mut codes, mut cells) = (Vec::new(), Vec::new(), 0u64);
    while let Some(ch) = runs.chars().next() {
        let code = SURFACES.find(ch).ok_or_else(|| format!("unknown plan surface {ch:?}"))?;
        runs = &runs[1..]; // SURFACES is ASCII
        let digits = runs.bytes().take_while(u8::is_ascii_digit).count();
        let count = runs[..digits].parse::<u64>().map_err(|_| "invalid plan run length")?;
        if count == 0 {
            return Err("empty plan run".into());
        }
        cells = cells.checked_add(count).ok_or("plan row too long")?;
        codes.push(code as u8);
        ends.push(cells as f64 * cell - half);
        runs = &runs[digits..];
    }
    if cell <= 0.0 || half <= 0.0 || (cells as f64 * cell - 2.0 * half).abs() > 1e-6 {
        return Err("ground row does not span its plan level".into());
    }
    Ok((ends, codes))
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
    // Avoid allocating all the plan rows for courses with no plan.
    if !text.contains(slug) {
        return Ok(None);
    }
    // Columns: route, kind, a, b, c, d, e, style, label
    let (_, rows) = dict_rows(&text);
    let tenth = |text: &str| -> Result<f64, String> { Ok(int(text)? as f64 / 10.0) };
    let mut head = None;
    let mut steps: BTreeMap<i64, (f64, f64, f64)> = BTreeMap::new();
    let mut ground: BTreeMap<i64, Vec<(Vec<f64>, Vec<u8>)>> = BTreeMap::new();
    let (mut axis, mut walls, mut things) = (Vec::new(), Vec::new(), Vec::new());
    let mut marks: Vec<PlanMark> = Vec::new();
    let mut keys: Vec<&str> = Vec::new();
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
                if parts.len() != 3 && parts.len() != 5 {
                    return Err(format!("plan wall style {:?}", r[7]));
                }
                let style = match keys.iter().position(|k| *k == r[7]) {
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
                            "brick" => rgb(152, 90, 66),
                            "limestone" => rgb(206, 198, 178),
                            other => wall_colour(other).unwrap_or(rgb(152, 90, 66)),
                        };
                        let (front, accent) = match parts[..] {
                            [_, _, _, front, accent] => (Front::parse(front)?, wall_colour(accent).unwrap_or(body)),
                            _ => (Front::Hall, body),
                        };
                        styles.push(PlanStyle { low: Low::parse(parts[0]), body, roof, storeys: int(parts[2])?, front, accent });
                        keys.push(&r[7]);
                        keys.len() - 1
                    }
                };
                let u1 = u0 + ((s1 - s0) * (s1 - s0) + (d1 - d0) * (d1 - d0)).sqrt();
                let floor = match r[8].split_once('/') {
                    Some((level, drop)) => Some((tenth(level)?, tenth(drop)?)),
                    None => None,
                };
                walls.push(PlanWall { s0, d0, s1, d1, u0, u1, style, floor });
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
                });
            }
            "m" => {
                let cm = |text: &str| -> Result<f64, String> { Ok(int(text)? as f64 / 100.0) };
                let (tone, paint) = r[7].split_once('/').ok_or(format!("plan mark style {:?}", r[7]))?;
                marks.push(PlanMark {
                    s0: cm(&r[2])?,
                    d0: cm(&r[3])?,
                    s1: cm(&r[4])?,
                    d1: cm(&r[5])?,
                    width: cm(&r[6])?,
                    paint: match paint {
                        "solid" => Paint::Solid,
                        "double" => Paint::Double,
                        "dash" => Paint::Dash,
                        "zebra" => Paint::Zebra,
                        "ladder" => Paint::Ladder,
                        other => return Err(format!("unknown plan paint {other:?}")),
                    },
                    yellow: tone == "yellow",
                });
            }
            "n" => {} // where a building's name belongs; no names are drawn
            _ if kind.starts_with('g') => {
                let level = int(&kind[1..])?;
                let (_, cell, half) = *steps.get(&level).ok_or(format!("plan ground before its level {level}"))?;
                ground.entry(level).or_default().push(ground_row(&r[7], cell, half)?);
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
        if row_step <= 0.0 || rows.len() as f64 * row_step + 1e-6 < end - start {
            return Err(format!("plan level {level} does not cover the route segment"));
        }
        levels.push(PlanLevel { step: row_step, cell, half, rows });
    }
    // The renderer reads four levels of detail and at least two points of the centre line.
    if axis.len() < 2 || levels.len() < 4 || end <= start || step <= 0.0 || axis.len() as f64 * step < end - start {
        return Err(format!("the ground plan of {slug} is incomplete"));
    }
    // Stable sorts, like list.sort(key=...).
    walls.sort_by(|a, b| fmax(a.s0, a.s1).partial_cmp(&fmax(b.s0, b.s1)).unwrap_or(std::cmp::Ordering::Equal));
    things.sort_by(|a, b| a.station.partial_cmp(&b.station).unwrap_or(std::cmp::Ordering::Equal));
    let wall_ends = walls.iter().map(|w| fmax(w.s0, w.s1)).collect();
    let reach = walls.iter().fold(0.0f64, |reach, w| fmax(reach, (w.s1 - w.s0).abs()));
    let thing_stations = things.iter().map(|t| t.station).collect();
    let mut mark_rows = vec![Vec::new(); ((end - start) / MARK_ROW).ceil() as usize + 1];
    for (i, mark) in marks.iter().enumerate() {
        let row = |s: f64| (((s - start) / MARK_ROW).max(0.0) as usize).min(mark_rows.len() - 1);
        for bucket in row(mark.s0)..=row(mark.s1) {
            mark_rows[bucket].push(i as u32);
        }
    }
    Ok(Some(Plan { start, end, step, axis, levels, walls, wall_ends, reach, styles, things, thing_stations, marks, mark_rows }))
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
    fn plan_runs_require_positive_counts_and_the_full_row_width() {
        assert_eq!(ground_row("g3c1", 0.5, 1.0).unwrap(), (vec![0.5, 1.0], vec![2, 0]));
        for runs in ["", "4", "g", "g4c0", "g3", "g5", "g18446744073709551615c1", "g18446744073709551616"] {
            assert!(ground_row(runs, 0.5, 1.0).is_err(), "{runs}");
        }
    }

    #[test]
    fn invalid_roadside_spans_are_rejected() {
        assert!(Scenery::new(0.0, vec![], vec![]).is_err());
        let sections = vec![(0, Section::default()), (20, Section::default()), (10, Section::default())];
        assert!(Scenery::new(100.0, sections, vec![]).is_err());
        assert!(Side::parse("woods/open/NaN").is_err());
    }
}
