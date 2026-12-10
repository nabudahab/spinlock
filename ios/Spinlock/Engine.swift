import Foundation

/// A ride session handle from the Rust engine.
typealias Session = OpaquePointer

/// The Rust engine (ios/rust), the same calls as the Android app's `Engine`. Calls that can fail throw AppError.
enum Engine {
    static let STATS = 13
    static let ELAPSED = 0, DISTANCE = 1, GAIN = 2, SPEED = 3
    static let WATTS = 4, CADENCE = 5, HR = 6, GRADE = 7
    static let TARGET = 8, STEP_LEFT = 9, WORKOUT_LEN = 10
    static let STEP_INDEX = 11, FLAT_ROAD = 12

    private static func failure() -> AppError {
        AppError(spin_last_error().map { String(cString: $0) } ?? "spinlock engine error")
    }

    private static func check(_ status: Int32) throws {
        if status < 0 { throw failure() }
    }

    private static func take(_ s: UnsafeMutablePointer<CChar>?) throws -> String {
        guard let s else { throw failure() }
        defer { spin_free_string(s) }
        return String(cString: s)
    }

    /// The course keys and names, one `key<TAB>name` line each, in the desktop app's order.
    static func courses() -> String { (try? take(spin_courses())) ?? "" }

    /// Loads [course] (a table name in [dataDir], or "rolling") and returns a free-ride session handle.
    static func open(_ dataDir: String, _ course: String, _ seed: Int64) throws -> Session {
        guard let s = spin_open(dataDir, course, seed) else { throw failure() }
        return s
    }

    /// Rides the built-in interval session with ERG targets from [ftp] watts.
    static func useIntervals(_ session: Session, _ ftp: Double) throws { try check(spin_use_intervals(session, ftp)) }

    /// Rides saved workout steps: one label per line in [labels]; duration s, start W, end W (NaN
    /// when self-paced) and flat road (0 or 1) per step in [numbers]. [ftp] <= 0 means none.
    static func useWorkout(_ session: Session, _ ftp: Double, _ name: String, _ labels: String, _ numbers: [Double]) throws {
        try check(spin_use_workout(session, ftp, name, labels, numbers, numbers.count))
    }

    /// The workout name, then one step label per line; "" on a free ride.
    static func workoutLabels(_ session: Session) throws -> String { try take(spin_workout_labels(session)) }

    /// Four numbers per workout step, as [useWorkout] takes them; empty on a free ride.
    static func workoutNumbers(_ session: Session) throws -> [Double] {
        let n = spin_workout_numbers(session, nil, 0)
        if n < 0 { throw failure() }
        var out = [Double](repeating: 0, count: Int(n))
        try out.withUnsafeMutableBufferPointer { b in
            if spin_workout_numbers(session, b.baseAddress, b.count) < 0 { throw failure() }
        }
        return out
    }

    /// The course's display name, such as "Kerber Hill (West Lafayette)".
    static func routeName(_ session: Session) throws -> String { try take(spin_route_name(session)) }

    /// The lap length and the climbing in one lap, both in metres.
    static func routeInfo(_ session: Session) throws -> [Double] {
        var out = [Double](repeating: 0, count: 2)
        try check(spin_route_info(session, &out))
        return out
    }

    /// The elevation at [count] evenly spaced points over one lap.
    static func elevations(_ session: Session, _ count: Int) throws -> [Double] {
        var out = [Double](repeating: 0, count: count)
        try check(spin_elevations(session, &out, count))
        return out
    }

    /// Latitude, longitude and elevation [distance] metres into the ride.
    static func position(_ session: Session, _ distance: Double) throws -> [Double] {
        var out = [Double](repeating: 0, count: 3)
        try check(spin_position(session, distance, &out))
        return out
    }

    /// Places the ride, standing still; NaN marks a missing reading. Demo sensors carry on from it.
    static func setRide(_ session: Session, _ elapsed: Double, _ distance: Double, _ gain: Double,
                        _ watts: Double, _ cadence: Double, _ hr: Double) throws {
        try check(spin_set_ride(session, elapsed, distance, gain, watts, cadence, hr))
    }

    /// Brings the rider to a standstill, as pausing does.
    static func stop(_ session: Session) throws { try check(spin_stop(session)) }

    /// Advances the ride by [seconds] with the simulated trainer and heart-rate strap.
    static func tickDemo(_ session: Session, _ seconds: Double, _ mass: Double, _ cda: Double) throws {
        try check(spin_tick_demo(session, seconds, mass, cda))
    }

    /// Advances the ride by [seconds] with real sensor readings; NaN marks a missing one.
    static func tickLive(_ session: Session, _ seconds: Double, _ mass: Double, _ cda: Double,
                         _ watts: Double, _ cadence: Double, _ hr: Double) throws {
        try check(spin_tick_live(session, seconds, mass, cda, watts, cadence, hr))
    }

    /// Draws the world without its rider as 0xAARRGGBB into [out] (`width * rows * 2` pixels); returns the pixel height.
    static func render(_ session: Session, _ paused: Bool, _ width: Int, _ rows: Int, _ out: inout [UInt32]) throws -> Int {
        let h = out.withUnsafeMutableBufferPointer { b in
            spin_render(session, paused, Int32(width), Int32(rows), b.baseAddress, b.count)
        }
        if h < 0 { throw failure() }
        return Int(h)
    }

    /// Fills [out] (STATS values, NaN where missing): elapsed s, distance m, gain m, speed m/s, watts,
    /// cadence rpm, heart rate bpm, grade (fraction), ERG target watts, seconds left in the step,
    /// workout length s, the step's index and whether it rides a flat road (1 or 0).
    static func stats(_ session: Session, _ out: inout [Double]) throws {
        if out.count < STATS { out = [Double](repeating: .nan, count: STATS) }
        try check(spin_stats(session, &out))
    }

    /// The current workout step's name, or "" on a free ride.
    static func stepLabel(_ session: Session) -> String { (try? take(spin_step_label(session))) ?? "" }

    static func close(_ session: Session) { spin_close(session) }
}
