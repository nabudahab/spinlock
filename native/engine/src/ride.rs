//! Ride state and the simulated sensors (`ride.py`).

use crate::pymath::round_i;
use crate::terrain::{advance_with_cda, Route};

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
    pub fn tick(&mut self, route: &Route, mass: f64, seconds: f64, telemetry: (Option<f64>, Option<f64>, Option<f64>)) {
        self.tick_with_cda(route, mass, seconds, telemetry, 0.32);
    }

    pub fn tick_with_cda(
        &mut self,
        route: &Route,
        mass: f64,
        seconds: f64,
        telemetry: (Option<f64>, Option<f64>, Option<f64>),
        cda: f64,
    ) {
        (self.watts, self.cadence, self.hr) = telemetry;
        if !seconds.is_finite() || seconds <= 0.0 || seconds - 0.25 == seconds {
            return;
        }
        let watts = self.watts.unwrap_or(0.0);
        let mut remaining = seconds;
        while remaining > 0.0 {
            let step = remaining.min(0.25);
            let grade = route.at(self.distance).grade;
            let (speed, traveled) = advance_with_cda(self.speed, watts, grade, mass, step, cda);
            self.speed = speed;
            self.gain += route.gain_between(self.distance, self.distance + traveled);
            self.distance += traveled;
            self.elapsed += step;
            remaining -= step;
        }
    }
}

pub struct DemoSensors {
    pub power: f64,
    pub pulse: f64,
}

impl Default for DemoSensors {
    fn default() -> Self {
        DemoSensors { power: 120.0, pulse: 105.0 }
    }
}

impl DemoSensors {
    pub fn read(&mut self, elapsed: f64, seconds: f64, target: Option<f64>, grade: f64) -> (Option<f64>, Option<f64>, Option<f64>) {
        let seconds = if seconds.is_finite() { seconds.max(0.0) } else { 0.0 };
        let effort = target.unwrap_or(151.0 + 25.0 * (elapsed / 31.0).sin() + 150.0 * grade);
        self.power += (effort - self.power) * (1.0 - (-seconds / 3.0).exp());
        self.pulse += ((176.0f64).min(83.0 + self.power * 0.31) - self.pulse) * (1.0 - (-seconds / 35.0).exp());
        (
            Some(round_i(self.power + 2.0 * elapsed.sin()).max(0) as f64),
            Some(round_i(82.0 + 4.0 * (elapsed / 9.0).sin()) as f64),
            Some(round_i(self.pulse) as f64),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::{DemoSensors, Ride};
    use crate::terrain::Route;

    #[test]
    fn demo_sensors_never_emit_negative_watts() {
        let mut sensors = DemoSensors { power: 0.0, pulse: 90.0 };
        for i in 0..200 {
            let (watts, _, _) = sensors.read(i as f64 * 0.2, 0.2, Some(0.0), 0.0);
            assert!(watts.unwrap() >= 0.0);
        }
    }

    #[test]
    fn invalid_ticks_do_not_move_the_clock_or_bike() {
        let route = Route::new("Flat", vec![[0.0; 4], [100.0, 0.0, 0.0, 0.0]]).unwrap();
        let initial = Ride { elapsed: 1.0, speed: 5.0, ..Ride::default() };
        let mut ride = initial;
        for seconds in [-1.0, 0.0, f64::NAN, f64::INFINITY, f64::MAX] {
            ride.tick(&route, 85.0, seconds, (None, None, None));
            assert_eq!(ride, initial);
        }
    }

    #[test]
    fn long_tick_resamples_grade() {
        let route = Route::new("Drop then flat", vec![
            [0.0, 40.0, -87.0, 100.0],
            [20.0, 40.0002, -87.0, 98.0],
            [1020.0, 40.01, -87.0, 98.0],
        ]).unwrap();
        let mut ride = Ride { distance: 5.0, speed: 5.0, ..Ride::default() };
        ride.tick(&route, 85.0, 10.0, (Some(0.0), Some(0.0), Some(120.0)));
        assert!(ride.speed < 7.0 && ride.distance < 80.0);
    }
}
