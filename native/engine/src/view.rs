//! Projecting the measured road profile onto screen rows (`screen._RoadView`, `screen._heading`).

use crate::pymath::{bisect_left, fmax, fmin, radians};
use crate::terrain::Route;

pub const NEAR: f64 = 10.0;
pub const FAR: f64 = 360.0;

/// Project the measured road profile onto terminal rows, nearest ground first.
pub struct RoadView<'a> {
    route: &'a Route,
    distance: f64,
    pub height: i64,
    pub level: f64,
    elevation: f64,
    pub depths: Vec<f64>,
    pub top: i64,
    pub far: f64,
}

impl<'a> RoadView<'a> {
    pub fn new(route: &'a Route, distance: f64, height: i64) -> Self {
        let mut view = RoadView {
            route,
            distance,
            height,
            level: 0.44 * (height - 1) as f64,
            elevation: route.at(distance).elevation,
            depths: vec![0.0],
            top: 0,
            far: FAR,
        };
        let (mut ahead, mut prev_t, mut prev_y) = (0.0f64, 1.0f64, (height - 1) as f64);
        // The first surface to reach a row hides any lower road beyond the crest.
        // Take small steps near the camera to keep the foreground stripes smooth.
        while ahead < FAR {
            ahead = fmin(FAR, ahead + fmin(8.0, 0.10 * (NEAR + ahead)));
            let (t, y) = view.project(ahead);
            let mut row = height - 1 - view.depths.len() as i64;
            while row >= 0 && row as f64 >= y {
                let f = if prev_y != y { (prev_y - row as f64) / (prev_y - y) } else { 1.0 };
                let row_t = fmax(1e-6, prev_t + f * (t - prev_t));
                view.depths.push(NEAR * (1.0 / row_t - 1.0));
                row -= 1;
            }
            prev_t = t;
            prev_y = y;
        }
        view.top = height - view.depths.len() as i64;
        view
    }

    pub fn project(&self, ahead: f64) -> (f64, f64) {
        let t = NEAR / (NEAR + ahead);
        let sample = fmin(ahead, FAR);
        let rise = self.route.at(self.distance + sample).elevation - self.elevation;
        // Exaggerate the viewing angle for a low-resolution screen. Taper the
        // shift at the camera and bound it on steep ramps to retain sky and road.
        let grade = if sample != 0.0 { rise / sample } else { 0.0 };
        let lift = self.height as f64 * 0.36 * (9.0 * grade).tanh();
        let y = (self.level - lift) * (1.0 - t) + (self.height - 1) as f64 * t;
        (t, y)
    }

    /// (row, t, metres ahead) from the horizon row down to the rider.
    pub fn rows(&self) -> Vec<(i64, f64, f64)> {
        self.depths.iter().rev().enumerate().map(|(i, &ahead)| (self.top + i as i64, NEAR / (NEAR + ahead), ahead)).collect()
    }

    pub fn clip_bottom(&self, ahead: f64) -> i64 {
        // Allow the sprite's own rounded contact pixel, then clip against hills.
        self.height.min(self.height + 1 - bisect_left(&self.depths, ahead) as i64)
    }
}

pub fn heading(route: &Route, distance: f64) -> f64 {
    let (a, b) = (route.at(distance - 15.0), route.at(distance + 25.0));
    ((b.lon - a.lon) * radians(a.lat).cos()).atan2(b.lat - a.lat)
}
