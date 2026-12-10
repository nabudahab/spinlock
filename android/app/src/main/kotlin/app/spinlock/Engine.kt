package app.spinlock

/** The Rust engine (android/rust). Calls throw RuntimeException on engine errors. */
object Engine {
    init {
        System.loadLibrary("spinlock_android")
    }

    /** The course keys and names, one `key<TAB>name` line each, in the desktop app's order. */
    external fun courses(): String

    /** Loads [course] (a table name in [dataDir], or "rolling") and returns a free-ride session handle. */
    external fun open(dataDir: String, course: String, seed: Long): Long

    /** Rides the built-in interval session with ERG targets from [ftp] watts. */
    external fun useIntervals(session: Long, ftp: Double)

    /**
     * Rides saved workout steps, as a ride journal stores them: one label per line in [labels], and
     * duration s, start W, end W (NaN when self-paced) and flat road (0 or 1) per step in [numbers].
     * [ftp] <= 0 means none.
     */
    external fun useWorkout(session: Long, ftp: Double, name: String, labels: String, numbers: DoubleArray)

    /** The workout name, then one step label per line; "" on a free ride. */
    external fun workoutLabels(session: Long): String

    /** Four numbers per workout step, as [useWorkout] takes them; empty on a free ride. */
    external fun workoutNumbers(session: Long): DoubleArray

    /** The course's display name, such as "Kerber Hill (West Lafayette)". */
    external fun routeName(session: Long): String

    /** Fills [out] with the lap length and the climbing in one lap, both in metres. */
    external fun routeInfo(session: Long, out: DoubleArray)

    /** Fills [out] with the elevation at `out.size` evenly spaced points over one lap. */
    external fun elevations(session: Long, out: DoubleArray)

    /** Fills [out] with latitude, longitude and elevation [distance] metres into the ride. */
    external fun position(session: Long, distance: Double, out: DoubleArray)

    /** Places the ride, standing still; NaN marks a missing reading. Demo sensors carry on from it. */
    external fun setRide(session: Long, elapsed: Double, distance: Double, gain: Double, watts: Double, cadence: Double, hr: Double)

    /** Brings the rider to a standstill, as pausing does. */
    external fun stop(session: Long)

    /** Advances the ride by [seconds] with the simulated trainer and heart-rate strap. */
    external fun tickDemo(session: Long, seconds: Double, mass: Double, cda: Double)

    /** Advances the ride by [seconds] with real sensor readings; NaN marks a missing one. */
    external fun tickLive(session: Long, seconds: Double, mass: Double, cda: Double, watts: Double, cadence: Double, hr: Double)

    /** Draws the world without its rider as ARGB into [out] (`width * rows * 2` pixels); returns the pixel height. */
    external fun render(session: Long, paused: Boolean, width: Int, rows: Int, out: IntArray): Int

    /**
     * Fills [out] (13 values, NaN where missing) with: elapsed s, distance m, gain m, speed m/s, watts,
     * cadence rpm, heart rate bpm, grade (fraction), ERG target watts, seconds left in the step, workout length s,
     * the step's index and whether it rides a flat road (1 or 0).
     */
    external fun stats(session: Long, out: DoubleArray)

    /** The current workout step's name, or "" on a free ride. */
    external fun stepLabel(session: Long): String

    external fun close(session: Long)

    const val STATS = 13
    const val ELAPSED = 0; const val DISTANCE = 1; const val GAIN = 2; const val SPEED = 3
    const val WATTS = 4; const val CADENCE = 5; const val HR = 6; const val GRADE = 7
    const val TARGET = 8; const val STEP_LEFT = 9; const val WORKOUT_LEN = 10
    const val STEP_INDEX = 11; const val FLAT_ROAD = 12
}
