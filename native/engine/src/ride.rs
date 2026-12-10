//! Ride state and the simulated sensors (`ride.py`).

use crate::pymath::round_i;
use crate::terrain::{advance, Route};

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Ride {
    pub elapsed: f64,
    pub distance: f64,
    pub gain: f64,
    pub speed: f64,
    pub watts: Option<f64>,
    pub cadence: Option<f64>,
    pub hr: Option<f64>,
}

impl Ride {
    /// Advance by `seconds` with rider-plus-bike `mass` (kg) and drag area `cda` (m²).
    pub fn tick(&mut self, route: &Route, mass: f64, cda: f64, seconds: f64, telemetry: (Option<f64>, Option<f64>, Option<f64>)) {
        (self.watts, self.cadence, self.hr) = telemetry;
        let grade = route.at(self.distance).grade;
        let (speed, traveled) = advance(self.speed, self.watts.unwrap_or(0.0), grade, mass, seconds, cda);
        self.speed = speed;
        self.gain += route.gain_between(self.distance, self.distance + traveled);
        self.distance += traveled;
        self.elapsed += seconds;
    }
}

pub struct DemoSensors {
    power: f64,
    pulse: f64,
}

impl Default for DemoSensors {
    fn default() -> Self {
        DemoSensors { power: 120.0, pulse: 105.0 }
    }
}

impl DemoSensors {
    /// Carry a resumed demo ride on at its last effort instead of the warm-up values.
    pub fn resumed(power: f64, pulse: f64) -> Self {
        DemoSensors { power, pulse }
    }

    pub fn read(&mut self, elapsed: f64, seconds: f64, target: Option<f64>, grade: f64) -> (Option<f64>, Option<f64>, Option<f64>) {
        let effort = target.unwrap_or(151.0 + 25.0 * (elapsed / 31.0).sin() + 150.0 * grade);
        self.power += (effort - self.power) * (1.0 - (-seconds / 3.0).exp());
        self.pulse += ((176.0f64).min(83.0 + self.power * 0.31) - self.pulse) * (1.0 - (-seconds / 35.0).exp());
        (
            Some(round_i(self.power + 2.0 * elapsed.sin()) as f64),
            Some(round_i(82.0 + 4.0 * (elapsed / 9.0).sin()) as f64),
            Some(round_i(self.pulse) as f64),
        )
    }
}
