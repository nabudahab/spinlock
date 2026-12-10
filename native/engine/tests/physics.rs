//! The speed model with a drag area, against `terrain.advance` in Python.

use spinlock_engine::terrain::{advance, DEFAULT_CDA};

#[test]
fn drag_area_matches_python() {
    // advance(6, 200, 0.02, 83, 10, cda) in spinlock/terrain.py
    let cases = [(DEFAULT_CDA, PY_032), (0.25, PY_025), (0.4, PY_040)];
    for (cda, expected) in cases {
        let got = advance(6.0, 200.0, 0.02, 83.0, 10.0, cda);
        assert_eq!(got, expected, "cda {cda}");
    }
    let (slippery, _) = advance(10.0, 250.0, 0.0, 80.0, 30.0, 0.2);
    let (draggy, _) = advance(10.0, 250.0, 0.0, 80.0, 30.0, 0.5);
    assert!(slippery > draggy);
}

const PY_032: (f64, f64) = (6.456710757105411, 62.62064596233773);
const PY_025: (f64, f64) = (6.59734808712608, 63.39103701311022);
const PY_040: (f64, f64) = (6.305961720535177, 61.77650207517467);
