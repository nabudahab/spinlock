//! A workout's steps and the block at a given time (`workouts.Workout.at`).

use crate::pymath::{bisect_right, fmax, round_i};

#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    pub label: String,
    pub duration: f64,
    pub start_watts: Option<f64>,
    pub end_watts: Option<f64>,
    pub flat_road: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct StepView {
    pub label: String,
    pub watts: Option<i64>,
    pub remaining: f64,
    pub index: Option<usize>,
    pub flat_road: bool,
}

#[derive(Clone, Debug)]
pub struct Workout {
    pub name: String,
    pub steps: Vec<Step>,
    ends: Vec<f64>,
}

impl Workout {
    pub fn new(name: &str, steps: Vec<Step>) -> Result<Workout, String> {
        if steps.is_empty() || steps.len() > 10000 {
            return Err("Workout must contain between 1 and 10000 steps".into());
        }
        let mut ends = Vec::with_capacity(steps.len());
        let mut total = 0.0f64;
        for (i, s) in steps.iter().enumerate() {
            if !s.duration.is_finite() || s.duration <= 0.0 {
                return Err("Workout step duration must be positive and finite".into());
            }
            // itertools.accumulate: plain left-to-right addition
            total = if i == 0 { s.duration } else { total + s.duration };
            ends.push(total);
        }
        Ok(Workout { name: name.to_string(), steps, ends })
    }

    /// When each step ends, in seconds from the start (`Workout._ends`).
    pub fn ends(&self) -> &[f64] {
        &self.ends
    }

    pub fn duration(&self) -> f64 {
        self.ends[self.ends.len() - 1]
    }

    pub fn at(&self, elapsed_s: f64) -> StepView {
        let elapsed_s = fmax(0.0, elapsed_s);
        let index = bisect_right(&self.ends, elapsed_s);
        if index >= self.steps.len() {
            return StepView { label: "Complete".into(), watts: None, remaining: 0.0, index: None, flat_road: false };
        }
        let step = &self.steps[index];
        let remaining = self.ends[index] - elapsed_s;
        let watts = match (step.start_watts, step.end_watts) {
            (Some(a), Some(b)) => {
                let fraction = (1.0 - remaining / step.duration).clamp(0.0, 1.0);
                Some(round_i(a + fraction * (b - a)))
            }
            _ => None,
        };
        StepView { label: step.label.clone(), watts, remaining, index: Some(index), flat_road: step.flat_road }
    }

    /// The built-in 30-minute session (`workouts._intervals`).
    pub fn intervals(ftp: f64) -> Workout {
        let c = |label: &str, duration: f64, power: f64| Step {
            label: label.into(),
            duration,
            start_watts: Some(power),
            end_watts: Some(power),
            flat_road: false,
        };
        let mut steps = vec![c("Warmup", 300.0, ftp * 0.55)];
        for _ in 0..4 {
            steps.push(c("Work", 180.0, ftp * 0.95));
            steps.push(c("Recovery", 120.0, ftp * 0.5));
        }
        steps.push(c("Cooldown", 300.0, ftp * 0.45));
        Workout::new("Intervals", steps).expect("valid built-in workout")
    }
}

#[cfg(test)]
mod tests {
    use super::{Step, Workout};

    #[test]
    fn ramp_fraction_clamped_at_step_boundaries() {
        let w = Workout::new("Tricky", vec![
            Step { label: "Long".into(), duration: 1000.0, start_watts: Some(100.0), end_watts: Some(100.0), flat_road: false },
            Step { label: "Ramp".into(), duration: 0.1, start_watts: Some(49.5), end_watts: Some(200.0), flat_road: false },
        ]).unwrap();
        assert_eq!(w.at(1000.0).watts, Some(50));
    }
}
