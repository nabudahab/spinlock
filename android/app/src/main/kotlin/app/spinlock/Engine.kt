package app.spinlock

/** The Rust engine (android/rust). Calls throw RuntimeException on engine errors. */
object Engine {
    init {
        System.loadLibrary("spinlock_android")
    }

    /**
     * Loads [course] (a table name in [dataDir], or "rolling") and returns a ride session handle.
     * A positive [ftp] in watts rides the built-in interval session with ERG targets; 0 is a free ride.
     */
    external fun open(dataDir: String, course: String, seed: Long, ftp: Double): Long

    /** Advances the ride by [seconds] with the simulated trainer and heart-rate strap. */
    external fun tickDemo(session: Long, seconds: Double, mass: Double)

    /** Draws the world and HUD as ARGB into [out] (`width * rows * 2` pixels); returns the pixel height. */
    external fun render(session: Long, paused: Boolean, width: Int, rows: Int, out: IntArray): Int

    /**
     * Fills [out] (11 values, NaN where missing) with: elapsed s, distance m, gain m, speed m/s, watts,
     * cadence rpm, heart rate bpm, grade (fraction), ERG target watts, seconds left in the step, workout length s.
     */
    external fun stats(session: Long, out: DoubleArray)

    /** The current workout step's name, or "" on a free ride. */
    external fun stepLabel(session: Long): String

    external fun close(session: Long)
}
