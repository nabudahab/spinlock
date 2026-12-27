//! Courses: the bundled tracks, the seeded random circuit and the speed model (`terrain.py`).

use std::path::Path;

use crate::pymath::{bisect_right, divmod_py, fmax, radians};
use crate::pyrandom::PyRandom;
use crate::gzip::read_table;
use crate::scenery::{load_scenery, wrap, Scenery};

pub const COURSES: &[(&str, &str)] = &[
    ("kerber", "Kerber Hill (West Lafayette)"),
    ("random", "Random route"),
    ("nicotine", "Nicotine"),
    ("late-for-class", "Late for Class"),
    ("sugar-crash", "Sugar Crash"),
    ("excommunicated", "Excommunicated"),
    ("advanced", "Advanced"),
];

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Position {
    pub lat: f64,
    pub lon: f64,
    pub elevation: f64,
    pub grade: f64,
}

/// A continuous repeating course with piecewise-linear elevation and geometry.
pub struct Route {
    pub name: String,
    pub scenery: Option<Scenery>,
    pub points: Vec<[f64; 4]>,
    distances: Vec<f64>,
    pub length: f64,
    ascent: Vec<f64>,
}

impl Route {
    pub fn new(name: &str, points: Vec<[f64; 4]>) -> Result<Route, String> {
        if points.len() < 2 {
            return Err("a route needs at least two points".into());
        }
        if points.iter().flatten().any(|v| !v.is_finite()) {
            return Err("route points must be finite".into());
        }
        if points[0][0] != 0.0 || points.windows(2).any(|pair| pair[1][0] <= pair[0][0]) {
            return Err("route distances must increase from zero".into());
        }
        let distances: Vec<f64> = points.iter().map(|p| p[0]).collect();
        let length = *distances.last().unwrap();
        let mut ascent = vec![0.0];
        for w in points.windows(2) {
            let last = *ascent.last().unwrap();
            ascent.push(last + fmax(0.0, w[1][3] - w[0][3]));
        }
        Ok(Route { name: name.to_string(), scenery: None, points, distances, length, ascent })
    }

    /// The segment holding `distance` (clamped to the last one), its length and the fraction along it.
    fn segment(&self, distance: f64) -> (usize, f64, f64) {
        let index = bisect_right(&self.distances, distance).saturating_sub(1).min(self.points.len() - 2);
        let d0 = self.distances[index];
        let span = self.distances[index + 1] - d0;
        (index, span, if span != 0.0 { (distance - d0) / span } else { 0.0 })
    }

    pub fn at(&self, distance: f64) -> Position {
        let (i, span, f) = self.segment(wrap(distance, self.length));
        let (a, b) = (&self.points[i], &self.points[i + 1]);
        let (e0, e1) = (a[3], b[3]);
        Position {
            lat: a[1] + (b[1] - a[1]) * f,
            lon: a[2] + (b[2] - a[2]) * f,
            elevation: e0 + (e1 - e0) * f,
            grade: if span != 0.0 { (e1 - e0) / span } else { 0.0 },
        }
    }

    fn ascent_at(&self, distance: f64) -> f64 {
        let (mut laps, mut offset) = divmod_py(distance, self.length);
        if offset >= self.length {
            laps += 1.0;
            offset = 0.0;
        }
        let (i, _, f) = self.segment(offset);
        let rise = self.points[i + 1][3] - self.points[i][3];
        laps * self.ascent[self.ascent.len() - 1] + self.ascent[i] + if rise > 0.0 { rise * f } else { 0.0 }
    }

    pub fn gain_between(&self, start: f64, end: f64) -> f64 {
        if end <= start {
            return 0.0;
        }
        fmax(0.0, self.ascent_at(end) - self.ascent_at(start))
    }
}

/// `terrain.make_route`: a bundled course with its scenery, or the seeded random circuit.
pub fn make_route(data: &Path, kind: &str, seed: i64) -> Result<Route, String> {
    if kind != "random" {
        let name = COURSES.iter().find(|(k, _)| *k == kind).map(|(_, n)| *n).ok_or(format!("Unknown route: {kind}"))?;
        let text = read_table(data, kind)?;
        let mut route = parse_route(name, &text).map_err(|e| format!("{kind}.csv: {e}"))?;
        route.scenery = Some(load_scenery(data, kind, route.length)?);
        return Ok(route);
    }
    random(seed)
}

fn parse_route(name: &str, text: &str) -> Result<Route, String> {
    let mut points = Vec::new();
    for (i, line) in text.lines().enumerate().skip(1) {
        if line.is_empty() {
            continue;
        }
        let mut fields = line.split(',');
        let mut point = [0.0; 4];
        for value in &mut point {
            let field = fields.next().ok_or_else(|| format!("line {}: incomplete point", i + 1))?;
            *value = field.trim().parse::<f64>().map_err(|e| format!("line {}: {e}", i + 1))?;
        }
        points.push(point);
    }
    Route::new(name, points)
}

fn lerp2(a: (f64, f64), b: (f64, f64), f: f64) -> (f64, f64) {
    (a.0 + (b.0 - a.0) * f, a.1 + (b.1 - a.1) * f)
}

fn dist(a: (f64, f64), b: (f64, f64)) -> f64 {
    crate::pymath_hypot::hypot(a.0 - b.0, a.1 - b.1)
}

/// The generated countryside circuit, from Python's Mersenne Twister so a seed rides the same. It is no real
/// place, so it circles 0°N 0°E, in the open sea.
pub fn random(seed: i64) -> Result<Route, String> {
    let mut rng = PyRandom::new(seed);
    let (center_lat, center_lon) = (0.0f64, 0.0f64);
    let radius = rng.uniform(1400.0, 2200.0);
    let aspect = rng.uniform(0.75, 1.2);
    let count = rng.randint(7, 11) as usize;
    let rotation = rng.uniform(0.0, std::f64::consts::TAU);
    let mut vertices = Vec::with_capacity(count);
    for i in 0..count {
        let angle = rotation + std::f64::consts::TAU * (i as f64 + rng.uniform(-0.25, 0.25)) / count as f64;
        let r = radius * rng.uniform(0.75, 1.25);
        vertices.push((r * angle.cos(), aspect * r * angle.sin()));
    }
    let mut corners = Vec::with_capacity(count);
    for (i, &vertex) in vertices.iter().enumerate() {
        let trim = rng.uniform(0.12, 0.30);
        let prev = vertices[(i + count - 1) % count];
        let entry = lerp2(vertex, prev, trim);
        let exit = lerp2(vertex, vertices[(i + 1) % count], trim);
        corners.push((entry, vertex, exit));
    }
    let mut trace = Vec::new();
    for (i, &(entry, vertex, exit)) in corners.iter().enumerate() {
        let steps = ((dist(entry, vertex) + dist(vertex, exit)) / 30.0).ceil() as usize;
        for j in 0..steps {
            let f = j as f64 / steps as f64;
            trace.push(lerp2(lerp2(entry, vertex, f), lerp2(vertex, exit, f), f));
        }
        let next_entry = corners[(i + 1) % count].0;
        let steps = (dist(exit, next_entry) / 40.0).ceil() as usize;
        for j in 0..steps {
            trace.push(lerp2(exit, next_entry, j as f64 / steps as f64));
        }
    }
    trace.push(trace[0]);
    let coords: Vec<(f64, f64)> = trace
        .iter()
        .map(|&(x, y)| (center_lat + y / 111_195.0, center_lon + x / (111_195.0 * radians(center_lat).cos())))
        .collect();
    let mut distances = vec![0.0];
    for w in coords.windows(2) {
        let ((lat_a, lon_a), (lat_b, lon_b)) = (w[0], w[1]);
        let dy = (lat_b - lat_a) * 111_195.0;
        let dx = (lon_b - lon_a) * 111_195.0 * radians((lat_a + lat_b) / 2.0).cos();
        let last = *distances.last().unwrap();
        distances.push(last + crate::pymath_hypot::hypot(dx, dy));
    }
    let length = *distances.last().unwrap();
    let mut hills = Vec::new();
    for n in [2.0f64, 3.0, 5.0, 8.0] {
        let a = rng.uniform(5.0, 20.0) / n.sqrt();
        let p = rng.uniform(0.0, std::f64::consts::TAU);
        hills.push((n, a, p));
    }
    let weights: Vec<f64> = hills.iter().map(|&(n, a, _)| n * a).collect();
    let total = crate::pymath::py_fsum_builtin(&weights);
    let scale = (1.0f64).min(0.09 * length / (std::f64::consts::TAU * total));
    let mut points = Vec::with_capacity(coords.len());
    for (&distance, &(lat, lon)) in distances[..distances.len() - 1].iter().zip(&coords[..coords.len() - 1]) {
        let t = std::f64::consts::TAU * distance / length;
        let terms: Vec<f64> = hills.iter().map(|&(n, a, p)| a * (n * t + p).cos()).collect();
        let elevation = 180.0 + scale * crate::pymath::py_fsum_builtin(&terms);
        points.push([distance, lat, lon, elevation]);
    }
    let first = points[0];
    points.push([length, first[1], first[2], first[3]]);
    Route::new(&format!("Random route (seed {seed})"), points)
}

/// Integrate forward speed / distance; mass is rider + bike, grade a fraction (`terrain.advance`).
pub fn advance(speed_mps: f64, power_w: f64, grade: f64, mass_kg: f64, dt: f64) -> (f64, f64) {
    advance_with_cda(speed_mps, power_w, grade, mass_kg, dt, 0.32)
}

/// Integrate forward speed / distance with an explicit drag area `cda` in m² (`terrain.advance`).
pub fn advance_with_cda(speed_mps: f64, power_w: f64, grade: f64, mass_kg: f64, dt: f64, cda: f64) -> (f64, f64) {
    let mut speed = fmax(0.0, speed_mps);
    if !dt.is_finite() || dt <= 0.0 || dt - 0.1 == dt || !mass_kg.is_finite() || mass_kg <= 0.0 {
        return (speed, 0.0);
    }
    let angle = grade.atan();
    let resistance = mass_kg * 9.80665 * (angle.sin() + 0.004 * angle.cos());
    let drag = fmax(0.0, 0.5 * 1.225 * cda);
    let power = fmax(0.0, power_w) * 0.97;
    let steps = (dt / 0.1).ceil();
    let step = dt / steps;
    let tau = step / mass_kg;
    let a = tau * drag;
    let p = tau * power;
    let r_step = tau * resistance;
    let mut distance = 0.0;
    for _ in 0..steps as i64 {
        let c = r_step - speed;
        let next_speed = if p <= 0.0 {
            if c >= 0.0 {
                if speed > 0.0 {
                    let decel = (resistance + drag * speed * speed) / mass_kg;
                    distance += 0.5 * speed * step.min(speed / decel);
                    speed = 0.0;
                }
                continue;
            }
            (-2.0 * c) / (1.0 + (1.0 - 4.0 * a * c).sqrt())
        } else {
            let root = (c * c + 4.0 * p).sqrt();
            let mut v = if c >= 0.0 { (2.0 * p) / (c + root) } else { 0.5 * (-c + root) };
            if a > 0.0 {
                for _ in 0..12 {
                    let f = ((a * v + 1.0) * v + c) * v - p;
                    let df = (3.0 * a * v + 2.0) * v + c;
                    let dv = f / df;
                    v -= dv;
                    if dv.abs() <= 1e-12 * v {
                        break;
                    }
                }
            }
            v
        };
        distance += (speed + next_speed) * 0.5 * step;
        speed = next_speed;
    }
    (speed, distance)
}

#[cfg(test)]
mod tests {
    use super::{advance, advance_with_cda, make_route, COURSES};

    #[test]
    fn malformed_course_points_are_rejected() {
        for row in ["10,40,-87", "10,40,-87,NaN", "inf,40,-87,100", "0,40,-87,100", "-1,40,-87,100"] {
            let csv = format!("distance_m,lat,lon,elevation_m\n0,40,-87,100\n{row}\n20,40,-87,100");
            assert!(super::parse_route("bad", &csv).is_err(), "{row}");
        }
    }

    #[test]
    fn steep_climb_does_not_stall_and_reaches_equilibrium() {
        let angle = 0.15f64.atan();
        let resistance = 85.0 * 9.80665 * (angle.sin() + 0.004 * angle.cos());
        let drag = 0.5 * 1.225 * 0.32;
        for initial in [4.0, 0.0] {
            for watts in [50.0, 100.0, 150.0, 180.0] {
                let (speed, distance) = advance(initial, watts, 0.15, 85.0, 60.0);
                assert!(speed > 0.3, "stalled at {watts}W from {initial} m/s: {speed}");
                assert!(distance > 20.0);
                let balance = drag * speed.powi(3) + resistance * speed - watts * 0.97;
                assert!(balance.abs() < 1e-2, "equilibrium error {balance}");
            }
        }
    }

    #[test]
    fn coasting_and_downhill_from_rest() {
        assert_eq!(advance(0.0, 0.0, 0.0, 85.0, 1.0), (0.0, 0.0));
        assert_eq!(advance(0.0, 0.0, 0.08, 85.0, 1.0), (0.0, 0.0));
        let (down_v, down_d) = advance(0.0, 0.0, -0.05, 85.0, 1.0);
        assert!(down_v > 0.0 && down_d > 0.0);
        let (stop_v, stop_d) = advance(5.0, 0.0, 0.05, 85.0, 100.0);
        assert_eq!(stop_v, 0.0);
        assert!(stop_d > 0.0 && stop_d < 30.0);
    }

    #[test]
    fn python_physics_parity_vectors() {
        let cases = [
            (0.0, 200.0, 0.0, 85.0, 1.0, 0.32, 1.983889935409328, 1.251850214034971),
            (4.0, 100.0, 0.15, 85.0, 60.0, 0.32, 0.763400570651104, 50.946786628546704),
            (0.0, 120.0, 0.15, 85.0, 10.0, 0.32, 0.91571930613624619, 8.7856380128267144),
            (5.0, 0.0, 0.05, 85.0, 100.0, 0.32, 0.0, 22.449646815037276),
            (0.0, 0.0, -0.05, 85.0, 1.0, 0.32, 0.45036296358544442, 0.2252239282706483),
            (8.0, 200.0, 0.0, 83.0, 30.0, 0.25, 9.8151129983888943, 275.18602186655363),
            (8.0, 200.0, 0.0, 83.0, 30.0, 0.4, 8.7071234116030283, 254.5839325124611),
        ];
        for (v0, pw, g, m, dt, cda, exp_v, exp_d) in cases {
            let (v, d) = advance_with_cda(v0, pw, g, m, dt, cda);
            assert!((v - exp_v).abs() < 1e-12, "v mismatch for {pw}W/{g}: {v} vs {exp_v}");
            assert!((d - exp_d).abs() < 1e-11, "d mismatch for {pw}W/{g}: {d} vs {exp_d}");
        }
    }

    #[test]
    fn multilap_gain_between_is_never_negative() {
        let data = crate::default_data_dir();
        for &(slug, _) in COURSES {
            let route = make_route(&data, slug, 7).unwrap();
            let len = route.length;
            for lap in 1..=30 {
                let base = lap as f64 * len;
                for (s, e) in [(base - 0.1, base), (base - 0.1, base + 0.1), (base, base + 0.1)] {
                    let g = route.gain_between(s, e);
                    assert!(g >= 0.0, "negative gain on {slug} lap {lap}: {g}");
                }
            }
        }
    }
}
