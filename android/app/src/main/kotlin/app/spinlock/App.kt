package app.spinlock

import android.graphics.Bitmap
import android.util.Log
import android.graphics.Rect
import java.io.File
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executors
import java.util.concurrent.Future
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import org.json.JSONArray
import org.json.JSONObject

/** Where the app keeps course tables, ride journals and GPX exports. Set once by [App]. */
object Rides {
    lateinit var dataDir: File
}

/** One screen of the app. Screens draw the whole page each frame and take button names as actions. */
interface Screen {
    fun draw(now: Long)
    fun action(name: String)
}

/**
 * The desktop GUI's screens (`spinlock/gui.py`) on the 960 x 600 page: ride setup, the ride itself,
 * settings, a number prompt and saved rides. Everything here runs on the render thread.
 */
class App(val host: Host, val dataDir: File, val exports: File, val configFile: File, val workoutsDir: File) {
    val page = Page()
    val courses: List<Pair<String, String>> = Engine.courses().lines().map { it.substringBefore('\t') to it.substringAfter('\t') }
    var settings = Settings()
    var settingsProblem = ""
    var course = 0
    var workout: String? = null  // null for a free ride, "intervals", or a file in [workoutsDir]
    var trainer: String? = null  // the chosen trainer's address; null rides demo sensors
    var hr: String? = null       // a separate heart-rate strap's address
    var sensorName = DEMO_SENSORS
    val seed = java.security.SecureRandom().nextInt(1_000_000).toLong()
    lateinit var screen: Screen
    var ride: RideScreen? = null  // the ride in progress, even while its settings are open
    private var scene: Bitmap? = null
    private var pixels = IntArray(0)
    private val sceneSrc = Rect()
    private val sceneDst = Rect()

    init {
        Rides.dataDir = dataDir
        loadSettings()
        screen = Setup(this)
    }

    fun loadSettings() {
        try {
            settings = Settings.load(configFile)
            settingsProblem = ""
        } catch (e: IllegalArgumentException) {
            settings = Settings()
            settingsProblem = e.message ?: "Cannot read settings."
        }
    }

    /** Demo workouts ride at the saved FTP, or 200 W as on the desktop. */
    val ftp: Int get() = settings.ftp ?: DEMO_FTP

    fun exit() = host.exit()

    /** The app went to the background: stop the ride clock. */
    fun background() = ride?.pause()

    /** Saves a running ride for later, as the desktop app does when it is closed mid-ride. */
    fun close() {
        ride?.end(finish = false, quietly = true)
        closePreview()
    }

    private var preview = 0L
    private var previewCourse = -1
    private var previewImage: Bitmap? = null
    val previewInfo = DoubleArray(2)
    val previewElevations = DoubleArray(207)
    var previewName = ""
        private set

    fun closePreview() {
        if (preview != 0L) Engine.close(preview)
        preview = 0
        previewCourse = -1
    }

    /** The setup screen's still of the chosen course, with the rider standing 18% of the way round. */
    fun preview(): Bitmap {
        if (previewCourse != course || preview == 0L) {
            closePreview()
            preview = Engine.open(dataDir.path, courses[course].first, seed)
            Engine.routeInfo(preview, previewInfo)
            Engine.elevations(preview, previewElevations)
            Engine.setRide(preview, 0.0, previewInfo[0] * .18, 0.0, Double.NaN, Double.NaN, Double.NaN)
            previewName = Engine.routeName(preview)
            val stats = DoubleArray(Engine.STATS)
            Engine.stats(preview, stats)
            page.header("RIDE SETUP")
            world(preview, true, GARAGE_ROAD)
            rider(GARAGE_ROAD, stats, true)
            previewImage?.recycle()
            previewImage = Bitmap.createBitmap(page.bitmap, 0, GARAGE_ROAD.top, Page.W, GARAGE_ROAD.height())
            previewCourse = course
        }
        return previewImage!!
    }

    /** Runs [body], showing any failure on a notice that returns to [back]. */
    fun attempt(title: String, back: () -> Screen, body: () -> Unit) {
        try {
            body()
        } catch (e: Exception) {
            screen = Notice(this, title, e.message ?: e.toString(), "Back") { screen = back() }
        }
    }

    /** Draws the world (no rider) for [session] into [area], with the desktop's 320-pixel scene. */
    fun world(session: Long, paused: Boolean, area: Rect) {
        val rows = (area.height() * SCENE_WIDTH / (2.0 * area.width())).roundToInt()
        if (scene?.height != rows * 2) {
            scene?.recycle()
            scene = Bitmap.createBitmap(SCENE_WIDTH, rows * 2, Bitmap.Config.ARGB_8888)
            pixels = IntArray(SCENE_WIDTH * rows * 2)
        }
        val bitmap = scene!!
        val height = Engine.render(session, paused, SCENE_WIDTH, rows, pixels)
        bitmap.setPixels(pixels, 0, SCENE_WIDTH, 0, 0, SCENE_WIDTH, height)
        sceneSrc.set(0, 0, SCENE_WIDTH, height)
        sceneDst.set(area)
        page.canvas.drawBitmap(bitmap, sceneSrc, sceneDst, null)
    }

    /** The rider, centred a little right of the road like the desktop GUI. */
    fun rider(area: Rect, s: DoubleArray, paused: Boolean) {
        val cadence = if (s[Engine.CADENCE].isNaN()) 0.0 else s[Engine.CADENCE]
        val phase = if (paused) 0 else floor(s[Engine.ELAPSED] * cadence / 15).toInt().mod(4)
        val watts = if (s[Engine.WATTS].isNaN()) 0.0 else s[Engine.WATTS]
        val sway = if (!paused && s[Engine.GRADE] >= .06 && watts >= 170) intArrayOf(-2, 0, 2, 0)[phase] else 0
        val blink = !paused && floor(s[Engine.ELAPSED] * 3.5).toInt() % 2 == 0
        val sprite = Rider.sprite(phase, blink)
        val x = area.centerX() + area.width() / 10 + sway - sprite.width / 2
        page.canvas.drawBitmap(sprite, x.toFloat(), (area.bottom - 13 - sprite.height).toFloat(), null)
    }

    /** The setup screen's workout chip (`gui.garage`): the workout and the FTP it rides at. */
    fun workoutLabel(): String {
        val name = workout ?: return "Free ride"
        val watts = if (trainer != null && settings.ftp == null) "set FTP" else "${settings.ftp ?: DEMO_FTP} W"
        return "${name.substringBeforeLast('.')} / $watts"
    }

    /** Workout files imported earlier, newest first. */
    fun workoutFiles(): List<String> = workoutsDir.listFiles { f -> f.isFile }.orEmpty()
        .sortedByDescending { it.lastModified() }.map { it.name }

    /** Keeps a picked FIT or ZWO file once it loads, and rides it. */
    fun imported(file: Imported) {
        val back = { Setup(this) }
        attempt("Cannot use workout", back) {
            file.problem?.let { throw IllegalArgumentException(it) }
            // Keep only the last path part of the name and nothing that would hide or escape the folder.
            val name = file.name.substringAfterLast('/').replace(Regex("[\\u0000-\\u001f\\\\:*?\"<>|]"), "_").trimStart('.')
            Workouts.load(name, file.bytes!!, settings.ftp ?: DEMO_FTP)  // reject a broken file now, not at the start
            workoutsDir.mkdirs()
            val staged = File(workoutsDir, ".$name.tmp")
            staged.writeBytes(file.bytes)
            if (!staged.renameTo(File(workoutsDir, name))) throw java.io.IOException("Could not save $name.")
            workout = name
            screen = Setup(this)
        }
    }

    /** Loads the chosen workout into [session] at [ftp] watts. */
    private fun useWorkout(session: Long, ftp: Int) {
        when (val name = workout) {
            null -> Unit
            "intervals" -> Engine.useIntervals(session, ftp.toDouble())
            else -> {
                val file = File(workoutsDir, name)
                if (!file.isFile) throw IllegalArgumentException("$name is no longer in Spinlock's workouts. Import it again.")
                val loaded = Workouts.load(name, file.readBytes(), ftp)
                val numbers = DoubleArray(loaded.steps.size * 4)
                for ((i, step) in loaded.steps.withIndex()) {
                    numbers[i * 4] = step.duration
                    numbers[i * 4 + 1] = step.startWatts ?: Double.NaN
                    numbers[i * 4 + 2] = step.endWatts ?: Double.NaN
                    numbers[i * 4 + 3] = if (step.flatRoad) 1.0 else 0.0
                }
                Engine.useWorkout(session, ftp.toDouble(), loaded.name, loaded.steps.joinToString("\n") { it.label.replace('\n', ' ') }, numbers)
            }
        }
    }

    /**
     * Checks every ERG target in the session's workout against the trainer before the ride starts
     * (`__main__.preflight`), so an unreachable target fails now rather than mid-interval.
     */
    private fun preflight(session: Long, trainer: Trainer) {
        val numbers = Engine.workoutNumbers(session)
        for (i in numbers.indices step 4) {
            if (numbers[i + 1].isNaN()) continue
            if (!trainer.canErg) throw TrainerError(trainer.controlIssue ?: "This trainer does not support ERG target power.")
            for (endpoint in listOf(numbers[i + 1], numbers[i + 2])) trainer.supportedPower(Math.rint(endpoint))
        }
    }

    /**
     * Finds and connects [selector] (and a strap) on the Bluetooth thread behind a notice, then
     * hands the trainer to [then]. Back stops waiting and disconnects it once the attempt ends.
     */
    fun connect(selector: String, strap: String?, label: String, back: () -> Screen, then: (Trainer) -> Unit) {
        val trainer = Trainer(host.appContext, selector, strap)
        val attempt = Bluetooth.submit { trainer.open() }
        screen = Waiting(app = this, title = "Connecting", detail = "$label. Back cancels.", future = attempt,
            cancel = {
                release(trainer)
                screen = back()
            },
            failed = { e -> screen = Notice(this, "Cannot connect", e.message ?: e.toString(), "Back") { screen = back() } },
        ) {
            try {
                then(trainer)
            } catch (e: Exception) {
                release(trainer)
                throw e
            }
        }
    }

    /** Opens a ride session for the course and workout chosen on the setup screen, with [trainer] or demo sensors. */
    fun startRide(trainer: Trainer?) {
        val (key, _) = courses[course]
        val session = Engine.open(dataDir.path, key, seed)
        try {
            // Trainer workouts need the rider's FTP (asked for before connecting); demos ride at 200 W without one.
            val ftp = if (workout == null) settings.ftp else settings.ftp ?: if (trainer == null) DEMO_FTP else
                throw IllegalArgumentException("Enter your FTP in watts.")
            if (ftp != null) useWorkout(session, ftp)
            if (trainer != null) preflight(session, trainer)
            val start = Instant.now()
            val prefix = if (trainer == null) "demo-" else "ride-"
            val stem = prefix + DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss-SSSSSS").withZone(ZoneId.of("UTC")).format(start)
            val name = Engine.routeName(session)
            val labels = Engine.workoutLabels(session).lines()
            val numbers = Engine.workoutNumbers(session)
            val riding = workout != null
            val workout = if (!riding) JSONObject.NULL else JSONObject().apply {
                put("name", labels[0])
                put("steps", JSONArray().apply {
                    for (i in 1 until labels.size) {
                        val n = (i - 1) * 4
                        put(JSONArray().apply {
                            put(labels[i]); put(numbers[n]); put(json(numbers[n + 1])); put(json(numbers[n + 2])); put(numbers[n + 3] != 0.0)
                        })
                    }
                })
            }
            // The desktop journal's header (`journal.settings_for`), so either app can resume or export it.
            val header = JSONObject().apply {
                put("start", Journal.isoformat(start))
                put("name", name + if (riding) " / ${labels[0]}" else "")
                put("route", key)
                put("seed", seed)
                put("workout", workout)
                put("source", this@App.workout ?: JSONObject.NULL)
                put("ftp", ftp ?: JSONObject.NULL)
                put("mass", settings.mass)
                put("cda", settings.dragArea)
                put("demo", trainer == null)
                put("trainer", trainer?.selector ?: JSONObject.NULL)
                put("hr", trainer?.hrSelector ?: JSONObject.NULL)
                put("gpx", "$stem.gpx")
            }
            val writer = JournalWriter.create(File(exports, stem + Journal.SUFFIX), header)
            screen = RideScreen(this, session, writer, start, settings.mass, settings.dragArea, resumed = false, trainer = trainer)
        } catch (e: Exception) {
            Engine.close(session)
            throw e
        }
    }

    /**
     * Carries a saved ride on from its last sample, with its own course, workout, mass and CdA. A
     * trainer ride first reconnects the trainer and strap it was ridden with.
     */
    fun resume(saved: Journal, back: () -> Screen) {
        val s = saved.settings
        if (s.optBoolean("demo", true)) {
            resume(saved, null)
            return
        }
        val selector = s.optString("trainer").takeIf { !s.isNull("trainer") && it.isNotEmpty() }
            ?: throw IllegalArgumentException("That ride names no trainer to reconnect.")
        val strap = s.optString("hr").takeIf { !s.isNull("hr") && it.isNotEmpty() }
        connect(selector, strap, "Resuming with $selector", back) { trainer ->
            try {
                resume(saved, trainer)
            } catch (e: Exception) {
                release(trainer)
                screen = Notice(this, "Cannot resume", e.message ?: e.toString(), "Back") { screen = back() }
            }
        }
    }

    private fun resume(saved: Journal, trainer: Trainer?) {
        val s = saved.settings
        val session = Engine.open(dataDir.path, s.getString("route"), s.getLong("seed"))
        try {
            val ftp = if (s.isNull("ftp")) 0.0 else s.getDouble("ftp")
            val workout = s.optJSONObject("workout")
            if (workout != null) {
                val steps = workout.getJSONArray("steps")
                val labels = (0 until steps.length()).joinToString("\n") { steps.getJSONArray(it).getString(0) }
                val numbers = DoubleArray(steps.length() * 4)
                for (i in 0 until steps.length()) {
                    val step = steps.getJSONArray(i)
                    numbers[i * 4] = step.getDouble(1)
                    numbers[i * 4 + 1] = if (step.isNull(2)) Double.NaN else step.getDouble(2)
                    numbers[i * 4 + 2] = if (step.isNull(3)) Double.NaN else step.getDouble(3)
                    numbers[i * 4 + 3] = if (step.optBoolean(4, false)) 1.0 else 0.0
                }
                Engine.useWorkout(session, ftp, workout.getString("name"), labels, numbers)
            }
            if (trainer != null) preflight(session, trainer)
            val last = saved.samples.lastOrNull()
            if (last != null) {
                Engine.setRide(session, last.elapsed, last.distance, last.gain, last.watts?.toDouble() ?: Double.NaN,
                    last.cadence?.toDouble() ?: Double.NaN, last.hr?.toDouble() ?: Double.NaN)
            }
            val mass = s.getDouble("mass")
            val cda = if (s.isNull("cda") || !s.has("cda")) Settings.FALLBACK_CDA else s.getDouble("cda")
            // Carry the wall clock on from now, or a second after the last sample if the clock went back.
            val after = saved.start.plusMillis(((last?.wall ?: 0.0) * 1000).toLong() + if (last != null) 1000 else 0)
            val origin = maxOf(Instant.now(), after)
            val writer = JournalWriter.resume(saved)
            screen = RideScreen(this, session, writer, origin, mass, cda, resumed = true, trainer = trainer)
        } catch (e: Exception) {
            Engine.close(session)
            throw e
        }
    }

    /** Leaves [trainer] at no load and disconnects it, on the Bluetooth thread. */
    fun release(trainer: Trainer) {
        Bluetooth.submit { trainer.close()?.let { Log.w("Spinlock", it) } }
    }

    companion object {
        const val SCENE_WIDTH = 320  // the desktop GUI's native scene width
        const val DEMO_FTP = 200
        const val DEMO_SENSORS = "Demo / scan sensors"
        private val background = Executors.newCachedThreadPool { Thread(it, "spinlock-work").apply { isDaemon = true } }

        /** Runs network or file work off the render thread. */
        fun <T> work(task: () -> T): Future<T> = background.submit<T> { task() }
        val GARAGE_ROAD = Rect(0, 36, Page.W, 36 + 444)
        val ROAD = Rect(0, 36, Page.W, 36 + 504)

        private fun json(value: Double): Any = if (value.isNaN()) JSONObject.NULL else value
    }
}

/**
 * A message with one button, or none while work is under way (`gui.notice`). [extra] adds a
 * second button left of it, as the upload result's View on Strava or Retry.
 */
class Notice(
    private val app: App, private val title: String, private val detail: String,
    private val button: String?, private val extra: String? = null, private val onExtra: () -> Unit = {},
    private val done: () -> Unit,
) : Screen {
    override fun draw(now: Long) {
        val p = app.page
        p.header("")
        p.text(title, 32f, 170f, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        if (button != null) p.button("continue", 775, 532, 168, 44, button, primary = true)
        if (extra != null) p.button("extra", 595, 532, 168, 44, extra)
    }

    override fun action(name: String) {
        if (button != null && name in setOf("continue", "escape")) done()
        if (extra != null && name == "extra") onExtra()
    }
}

/**
 * A notice while [future] runs off the render thread (`gui.during`). Its result goes to [done], or
 * its failure to [failed]; Back calls [cancel], if given, and the result is then ignored.
 */
class Waiting<T>(
    private val app: App, private val title: String, private val detail: String, private val future: Future<T>,
    private val cancel: (() -> Unit)? = null, private val failed: (Throwable) -> Unit, private val done: (T) -> Unit,
) : Screen {
    override fun draw(now: Long) {
        val p = app.page
        p.header("")
        p.text(title, 32f, 170f, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        if (!future.isDone || app.screen !== this) return
        val result = try {
            future.get()
        } catch (e: ExecutionException) {
            failed(e.cause ?: e)
            return
        } catch (e: Exception) {
            failed(e)
            return
        }
        done(result)
    }

    override fun action(name: String) {
        if (name == "escape" && cancel != null) cancel.invoke()
    }
}

/** The ride setup screen (`gui.setup`): course, workout, settings and saved rides. */
class Setup(private val app: App) : Screen {
    override fun draw(now: Long) {
        val p = app.page
        val image = app.preview()
        val info = app.previewInfo
        p.header("RIDE SETUP")
        p.canvas.drawBitmap(image, 0f, App.GARAGE_ROAD.top.toFloat(), null)
        p.text(app.previewName.substringBefore(" ("), 16f, 488f, 34)
        p.text(fmt("%.2f KM    /    %.0f M ASCENT", info[0] / 1000, info[1]), 17f, 524f, 17, Page.MUTED)
        p.button("left", 387, 496, 49, 37, " <")
        p.button("right", 444, 496, 49, 37, " >")
        p.button("settings", 507, 496, 112, 37, "Settings")
        p.profile(app.previewName, app.previewElevations, 0.0, 735, 501)
        p.rect(0, 551, Page.W, Page.H - 551, Page.DECK)
        p.text("SENSORS", 16f, 569f, 16, Page.MUTED)
        p.button("source", 80, 558, 251, 35, app.sensorName)
        p.text("WORKOUT", 353f, 569f, 16, Page.MUTED)
        p.button("workout", 430, 558, 230, 35, app.workoutLabel())
        p.button("rides", 672, 558, 110, 35, "Saved rides")
        p.button("start", 792, 558, 151, 35, "Start ride    >", primary = true)
    }

    override fun action(name: String) {
        val n = app.courses.size
        when (name) {
            "escape" -> app.exit()
            "left" -> app.course = (app.course - 1 + n) % n
            "right" -> app.course = (app.course + 1) % n
            "workout" -> chooseWorkout()
            "source" -> Sensors(app) { app.screen = this }.start()
            "settings" -> app.screen = SettingsScreen(app, riding = false) { app.screen = this }
            "rides" -> app.screen = SavedRides(app) { app.screen = this }
            "start" -> start()
        }
    }

    /** Free ride, the built-in intervals, an imported FIT or ZWO file, or a new import. */
    private fun chooseWorkout() {
        val choices = listOf("Free ride" to "", "Intervals" to "intervals") +
            app.workoutFiles().map { it to it } + ("Import a FIT or ZWO file..." to IMPORT)
        app.screen = Choose(app, "Workout", choices, "WORKOUT",
            "Imported files stay here. FIT workouts from JOIN and ZWO files work.") { picked ->
            when (picked) {
                null -> Unit
                IMPORT -> app.host.pickWorkout()
                else -> app.workout = picked.ifEmpty { null }
            }
            app.screen = this
        }
    }

    /** Asks for an FTP a trainer workout needs, connects the trainer, then starts (`gui.garage` start). */
    private fun start() {
        val address = app.trainer
        if (address == null) {
            app.attempt("Cannot start ride", { this }) { app.startRide(null) }
            return
        }
        if (app.workout != null && app.settings.ftp == null) {
            app.screen = Prompt(app, "Functional threshold power",
                "Enter your FTP in watts for this trainer workout. It is saved in your settings.", "", "W",
                check = { Settings.check("ftp", it) ?: throw IllegalArgumentException("Enter your FTP in watts.") },
                button = "Use FTP") { saved, value ->
                app.screen = this
                if (saved && value != null) {
                    app.attempt("Could not save settings", { this }) {
                        val updated = app.settings.with("ftp", value)
                        Settings.save(app.configFile, updated)
                        app.settings = updated
                        start()
                    }
                }
            }
            return
        }
        app.connect(address, app.hr, app.sensorName, { this }) { trainer ->
            app.attempt("Cannot start ride", { this }) {
                try {
                    app.startRide(trainer)
                } catch (e: Exception) {
                    app.release(trainer)
                    throw e
                }
            }
        }
    }

    private companion object {
        const val IMPORT = "\u0000import"
    }
}

/**
 * Sends trainer targets (`__main__.RideControl`): at most one write a second while a ramp or the
 * road changes, but at once at a step or mode boundary. Writes run on the Bluetooth thread, one at
 * a time; a failed one surfaces through [check] and stops the ride.
 */
class RideControl(private val trainer: Trainer?) {
    var last: Pair<String, Double?>? = null
    private var lastChange = Double.NEGATIVE_INFINITY
    private var stepIndex: Int? = null
    private val inflight = ArrayDeque<Future<*>>()

    /** Runs [op] on the Bluetooth thread after the writes already queued. */
    fun send(op: (Trainer) -> Unit) {
        val t = trainer ?: return
        inflight.addLast(Bluetooth.submit { op(t) })
    }

    /** Rethrows the failure of any finished write. */
    fun check() {
        while (inflight.isNotEmpty() && inflight.first().isDone) {
            try {
                inflight.removeFirst().get()
            } catch (e: ExecutionException) {
                throw e.cause as? TrainerError ?: TrainerError(e.cause?.message ?: "Trainer write failed.", e.cause)
            }
        }
    }

    /** Applies the step's target (NaN [watts] for none) or the road [grade]. Returns the mode and setting in force. */
    fun apply(watts: Double, flatRoad: Boolean, index: Int?, grade: Double, elapsed: Double): Pair<String, Double?>? {
        check()
        if (inflight.isNotEmpty()) return last  // the trainer is still taking the previous write
        val command: Pair<String, Double?> = when {
            !watts.isNaN() -> "ERG" to (trainer?.supportedPower(watts)?.toDouble() ?: watts)
            trainer == null || trainer.canSimulate -> "SLOPE" to (if (flatRoad) 0.0 else Math.rint(grade * 1000) / 1000 + 0.0)
            else -> "METERS ONLY" to null
        }
        val previous = last
        if (command != previous) {
            val boundary = previous == null || previous.first != command.first || stepIndex != index
            if (boundary || elapsed - lastChange >= 1) {
                when (command.first) {
                    "ERG" -> send { it.setPower(command.second!!.toInt()) }
                    "SLOPE" -> send { it.setGrade(command.second!!) }
                    else -> send { it.freeRide() }
                }
                last = command
                lastChange = elapsed
            }
        }
        stepIndex = index
        return last
    }
}

/**
 * A ride (`gui.draw` and `__main__.ride_loop`): the world and rider, the header with lap and
 * course profile, the stats bar, and Pause, Finish and Save for later. Samples go to the ride
 * journal about once a second. With a [trainer], readings come from it and workout targets or the
 * road's grade go to it; without one, the engine's demo sensors ride.
 */
class RideScreen(
    private val app: App, private val session: Long, private val writer: JournalWriter,
    private val origin: Instant, var mass: Double, var cda: Double, resumed: Boolean,
    private val trainer: Trainer? = null,
) : Screen {
    private val s = DoubleArray(Engine.STATS)
    private val info = DoubleArray(2)
    private val elevations = DoubleArray(118)
    private val course: String
    private val offset = Duration.between(writer.start, origin).toNanos() / 1e9  // wall seconds at startClock
    private val control = RideControl(trainer)
    private var startClock = 0L
    private var previous = 0L
    private var lastSample = Double.NEGATIVE_INFINITY
    private var lastWall: Double? = null
    private var newSegment = resumed
    private var paused = false
    private var ended = false

    init {
        app.closePreview()
        app.ride = this
        Engine.routeInfo(session, info)
        Engine.elevations(session, elevations)
        course = Engine.routeName(session)
        Engine.stats(session, s)
    }

    private fun record(now: Long) {
        val wall = offset + (now - startClock) / 1e9
        if (lastWall.let { it == null || wall - it >= 0.001 }) {
            writer.append(wall, s, newSegment)
            newSegment = false
            lastWall = wall
        }
        lastSample = s[Engine.ELAPSED]
    }

    fun pause() {
        if (paused || ended) return
        // Close the segment at the last active moment, not when the pause ends.
        if (lastWall != null && s[Engine.ELAPSED] > lastSample + 0.001) record(previous)
        control.send { it.pause() }
        Engine.stop(session)
        Engine.stats(session, s)
        paused = true
    }

    private fun unpause(now: Long) {
        control.last = null  // reapply this block's target before the trainer resumes
        paused = false
        newSegment = true
        previous = now
    }

    private fun readings(dt: Double) {
        val t = trainer
        if (t == null) {
            Engine.tickDemo(session, dt, mass, cda)
        } else {
            val (watts, cadence, hr) = t.telemetry()
            Engine.tickLive(session, dt, mass, cda, watts ?: Double.NaN, cadence ?: Double.NaN, hr ?: Double.NaN)
        }
        Engine.stats(session, s)
    }

    private fun tick(now: Long) {
        if (trainer != null && (!trainer.connected || trainer.controlLost)) {
            throw TrainerError("Trainer disconnected or control was lost. Ride stopped.")
        }
        control.check()
        if (paused) return
        val index = s[Engine.STEP_INDEX].takeIf { !it.isNaN() }?.toInt()
        control.apply(s[Engine.TARGET], s[Engine.FLAT_ROAD] == 1.0, index, s[Engine.GRADE], s[Engine.ELAPSED])
        if (startClock == 0L) {
            startClock = now
            previous = now
            readings(0.0)  // the first sensor reading
            record(now)
            return
        }
        val end = if (s[Engine.WORKOUT_LEN].isNaN()) Double.POSITIVE_INFINITY else s[Engine.WORKOUT_LEN]
        val boundary = min(end - s[Engine.ELAPSED], if (s[Engine.STEP_LEFT].isNaN()) Double.POSITIVE_INFINITY else s[Engine.STEP_LEFT])
        // Stop exactly on step boundaries; cap long gaps so a stalled frame does not leap ahead.
        val dt = min(min((now - previous) / 1e9, MAX_STEP), boundary)
        previous = now
        readings(max(0.0, dt))
        if (s[Engine.ELAPSED] - lastSample >= 1) record(now)
        if (s[Engine.ELAPSED] >= end) end(finish = true)
    }

    /**
     * Finish (sync, export the GPX and drop the journal, then upload it if Strava wants it) or save
     * for later (keep the journal). Either way the trainer is left at no load and disconnected.
     */
    fun end(finish: Boolean, quietly: Boolean = false) {
        if (ended) return
        ended = true
        app.ride = null
        try {
            if (lastWall != null && s[Engine.ELAPSED] > lastSample + 0.001) record(previous)
            writer.close()
        } finally {
            Engine.close(session)
            trainer?.let { app.release(it) }
        }
        if (quietly) return
        val setup = { Setup(app) }
        app.attempt("Cannot finish ride", setup) {
            if (!writer.file.exists()) {
                app.screen = Setup(app)
            } else if (finish) {
                val gpx = Journal.export(Journal.read(writer.file))
                if (Strava.wantsUpload(trainer == null)) {
                    Upload(app, gpx) { app.screen = Setup(app) }.start()
                } else {
                    app.screen = Notice(app, "Ride saved", gpx.path, "Close") { app.screen = Setup(app) }
                }
            } else {
                app.screen = Notice(app, "Saved for later",
                    "Resume it from Saved rides on the setup screen. ${writer.file.path}", "Close") { app.screen = Setup(app) }
            }
        }
    }

    /** A trainer failure: keep the ride for later and say why it stopped (`gui.launch`). */
    private fun stopped(e: TrainerError) {
        end(finish = false, quietly = true)
        val kept = if (writer.file.exists()) " The ride is saved; resume it from Saved rides." else ""
        app.screen = Notice(app, "Ride stopped", (e.message ?: e.toString()) + kept, "Close") { app.screen = Setup(app) }
    }

    override fun draw(now: Long) {
        try {
            tick(now)
        } catch (e: TrainerError) {
            stopped(e)
            return
        }
        if (ended) return
        val p = app.page
        val setting = control.last
        val target = if (setting?.first == "ERG") setting.second ?: Double.NaN else Double.NaN
        val source = if (trainer == null) "DEMO" else "LIVE"
        p.header(if (paused) "PAUSED" else "$source / ${setting?.first ?: "SLOPE"}", course.substringBefore(" ("))
        app.world(session, paused, App.ROAD)
        app.rider(App.ROAD, s, paused)
        val laps = 1 + floor(s[Engine.DISTANCE] / info[0]).toInt()
        p.text(fmt("LAP %02d    %.2f KM", laps, s[Engine.DISTANCE] / 1000), 490f, 11f, 18, Page.MUTED)
        p.profile(course, elevations, (s[Engine.DISTANCE] % info[0]) / info[0], 651, 8, 118, 20)
        val cells = listOf(
            Triple(14, "POWER", Triple(whole(s[Engine.WATTS]), "W", Page.ORANGE)),
            Triple(149, "SPEED", Triple(fmt("%.1f", s[Engine.SPEED] * 3.6), "km/h", Page.PAPER)),
            Triple(285, "CADENCE", Triple(whole(s[Engine.CADENCE]), "rpm", Page.PAPER)),
            Triple(407, "HEART RATE", Triple(whole(s[Engine.HR]), "bpm", Page.MINT)),
        )
        for ((x, label, cell) in cells) {
            val (value, unit, color) = cell
            if (x != 14) p.line(x - 10, 548, x - 10, 592, Page.LINE)
            p.text(label, x.toFloat(), 546f, 17, Page.MUTED)
            val width = p.text(value, x.toFloat(), 560f, 43, color)
            p.text(unit, x + width + 4, 577f, 19, Page.MUTED)
        }
        p.text("RIDE TIME", 536f, 546f, 17, Page.MUTED)
        p.text(clock(s[Engine.ELAPSED]), 536f, 568f, 29)
        p.text(fmt("%+.1f%% grade", s[Engine.GRADE] * 100), 640f, 548f, 19)
        p.text(fmt("%.0f m climbed", s[Engine.GAIN]), 640f, 576f, 18, Page.MUTED)
        p.gear("settings", 752, 554, 34, 34)
        p.button("pause", 794, 544, 62, 26, if (paused) "Resume" else "Pause")
        p.button("finish", 864, 544, 82, 26, "Finish")
        p.button("save", 794, 573, 152, 26, "Save for later")
        if (paused || !s[Engine.WORKOUT_LEN].isNaN()) {
            var label = if (paused) "Paused" else "${Engine.stepLabel(session)}   ${clock(s[Engine.STEP_LEFT])}"
            if (!target.isNaN() && !paused) label += "   ${target.roundToInt()} W"
            val width = min(Page.W - 30f, 20 + p.textWidth(label, 20))
            p.rect(14, 49, width.toInt(), 27, Page.INK)
            p.text(label, 24f, 55f, 20, Page.ORANGE)
        }
    }

    override fun action(name: String) {
        when (name) {
            "pause", "escape" -> if (paused) unpause(System.nanoTime()) else pause()
            "finish" -> end(finish = true)
            "save" -> end(finish = false)
            "settings" -> {
                // Settings open over a paused ride; weight and CdA changes reach the next tick.
                pause()
                app.screen = SettingsScreen(app, riding = true) {
                    mass = app.settings.mass
                    cda = app.settings.dragArea
                    app.screen = this
                }
            }
        }
    }

    private fun whole(v: Double) = if (v.isNaN()) "--" else v.roundToInt().toString()

    private companion object {
        const val MAX_STEP = 0.25
    }
}

/** The settings page (`gui.settings_page`): rider and bike weight, FTP and CdA. */
class SettingsScreen(private val app: App, private val riding: Boolean, private val done: () -> Unit) : Screen {
    override fun draw(now: Long) {
        val p = app.page
        val settings = app.settings
        p.header("SETTINGS")
        p.text("Rider settings", 24f, 58f, 42)
        val hints = mapOf(
            "rider_kg" to "Climbing mass, and the CdA estimate when CdA is auto",
            "bike_kg" to fmt("Added to rider weight: %.1f kg in total", settings.mass),
            "ftp" to "Workout targets. Empty rides demo workouts at ${App.DEMO_FTP} W",
            "cda" to "Drag area. Clear it to estimate from rider weight",
        )
        for ((row, entry) in Settings.FIELDS.entries.withIndex()) {
            val (key, field) = entry
            val y = 112 + row * 62
            val value = settings[key]
            val shown = when {
                key == "cda" && value == null -> fmt("auto  %.3f %s", settings.dragArea, field.unit)
                value == null -> "not set"
                else -> "${Settings.g(value)} ${field.unit}"
            }
            p.text(field.label, 24f, y + 12f, 25)
            p.button(key, 220, y, 250, 44, shown)
            p.text(hints.getValue(key), 490f, y + 14f, 19, Page.MUTED)
        }
        val account = try {
            val data = Strava.load()
            if (Strava.linked(data)) "On: ${data.optString("athlete")}" else "Set up"
        } catch (e: StravaError) {
            "Needs attention"
        }
        p.text("Strava", 24f, 372f, 25)
        p.button("strava", 220, 360, 250, 44, account)
        p.text("Upload finished rides to your Strava account", 490f, 374f, 19, Page.MUTED)
        if (riding) p.text("Weight and CdA apply now. Workout targets keep the FTP the ride started with.", 24f, 424f, 19, Page.MINT)
        if (app.settingsProblem.isNotEmpty()) p.textBlock(app.settingsProblem, 24, 452)
        p.text("Saved in ${app.configFile.path}", 24f, 510f, 17, Page.MUTED)
        p.button("done", 775, 532, 168, 44, "Done", primary = true)
    }

    override fun action(name: String) {
        if (name == "done" || name == "escape") {
            done()
            return
        }
        if (name == "strava") {
            app.screen = StravaScreen(app) { app.screen = this }
            return
        }
        val field = Settings.FIELDS[name] ?: return
        var detail = "From ${Settings.g(field.low)} to ${Settings.g(field.high)} ${field.unit}."
        if (field.optional) {
            detail += if (name == "cda") " Leave it empty to estimate it from rider weight."
            else " Leave it empty to be asked before a trainer workout. Demos ride at ${App.DEMO_FTP} W."
        }
        val current = app.settings[name]
        app.screen = Prompt(app, field.label, detail, current?.let { Settings.g(it) } ?: "", field.unit,
            check = { Settings.check(name, it) }) { saved, value ->
            if (saved) {
                try {
                    val updated = app.settings.with(name, value)
                    Settings.save(app.configFile, updated)
                    app.settings = updated
                    app.settingsProblem = ""
                } catch (e: Exception) {
                    app.settingsProblem = "Could not save settings: ${e.message}"
                }
            }
            app.screen = this
        }
    }
}

/**
 * Edits one line with an on-screen keypad (`gui.prompt`). The current value starts selected, so
 * typing replaces it. [check] throws IllegalArgumentException to keep the prompt open. [keys] is
 * the keypad; [paste] adds a Paste button for the clipboard, and [secret] shows stars.
 */
class Prompt<T>(
    private val app: App, private val title: String, private val detail: String, start: String, private val unit: String,
    private val check: (String) -> T, private val keys: List<String> = NUMBER_KEYS, private val paste: Boolean = false,
    private val secret: Boolean = false, private val button: String = "Save",
    private val done: (saved: Boolean, value: T?) -> Unit,
) : Screen {
    private var value = start
    private var selected = start.isNotEmpty()
    private var problem = ""
    private val longest = if (keys === NUMBER_KEYS) 12 else 200

    override fun draw(now: Long) {
        val p = app.page
        p.header("")
        p.text(title, 32f, 170f, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        val x = 33
        val y = 300
        p.rect(x, y, Page.W - 66, 58, Page.DECK)
        p.rect(x, y, Page.W - 66, 1, Page.ORANGE); p.rect(x, y + 57, Page.W - 66, 1, Page.ORANGE)
        p.rect(x, y, 1, 58, Page.ORANGE); p.rect(Page.W - 34, y, 1, 58, Page.ORANGE)
        val shown = (if (secret) "*".repeat(value.length) else value).takeLast(44)
        if (selected) p.rect(x + 10, y + 10, p.textWidth(shown, 38).toInt() + 8, 36, Page.LINE)
        val width = p.text(shown, x + 14f, y + 15f, 38)
        if (!selected && (now / 500_000_000L) % 2 == 0L) p.rect(x + 16 + width.toInt(), y + 13, 3, 32, Page.ORANGE)
        if (unit.isNotEmpty()) p.text(unit, Page.W - 47f, y + 19f, 25, Page.MUTED, right = true)
        if (problem.isNotEmpty()) p.text(problem, 33f, 372f, 21, Page.ORANGE)
        if (keys.size <= 12) {
            for ((i, key) in keys.withIndex()) p.button("key$key", 33 + i * 74, 404, 70, 56, key, size = 30, center = true)
        } else {
            for ((i, key) in keys.withIndex()) {
                p.button("key$key", 33 + i % 12 * 74, 400 + i / 12 * 58, 70, 52, key, size = 30, center = true)
            }
        }
        p.button("cancel", 33, 532, 120, 44, "Back")
        p.button("clear", 166, 532, 120, 44, "Clear")
        if (paste) p.button("paste", 299, 532, 120, 44, "Paste")
        p.button("continue", 775, 532, 168, 44, button, primary = true)
    }

    override fun action(name: String) {
        when {
            name == "cancel" || name == "escape" -> done(false, null)
            name == "clear" -> { value = ""; selected = false }
            name == "paste" && paste -> {
                val text = app.host.clipboard()?.filter { !it.isISOControl() }
                if (text.isNullOrEmpty()) {
                    problem = "The clipboard is empty. Copy the value first."
                } else {
                    value = ((if (selected) "" else value) + text).take(longest)
                    selected = false
                }
            }
            name == "keyDel" -> { value = if (selected) "" else value.dropLast(1); selected = false }
            name.startsWith("key") -> {
                value = ((if (selected) "" else value) + name.removePrefix("key")).take(longest)
                selected = false
            }
            name == "continue" -> try {
                val checked = check(value.trim())
                done(true, checked)
            } catch (e: IllegalArgumentException) {
                problem = e.message ?: "Not a valid value."
            }
        }
    }

    companion object {
        val NUMBER_KEYS = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", ".", "Del")
        val DIGIT_KEYS = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "Del")
        val HEX_KEYS = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "a", "b", "c", "d", "e", "f", "Del")
    }
}

/** Rows to pick from, six a page (`gui.choose`). [picked] gets the row's value, or null for Back. */
class Choose<T>(
    private val app: App, private val title: String, private val choices: List<Pair<String, T>>,
    private val section: String, private val detail: String? = null,
    private val extra: String? = null, private val onExtra: () -> Unit = {}, private val picked: (T?) -> Unit,
) : Screen {
    private var page = 0

    override fun draw(now: Long) {
        val p = app.page
        p.header(section)
        p.text(title, 24f, 52f, 42)
        if (detail != null) p.text(detail, 24f, 99f, 21, Page.MUTED)
        for ((row, choice) in choices.drop(page * 6).take(6).withIndex()) {
            p.button("${page * 6 + row}", 24, 133 + row * 54, 912, 44, choice.first)
        }
        p.button("cancel", 24, 523, 108, 40, "Back")
        if (extra != null) p.button("extra", 147, 523, 108, 40, extra)
        if (page > 0) p.button("left", 681, 523, 120, 40, "Previous")
        if ((page + 1) * 6 < choices.size) p.button("right", 816, 523, 120, 40, "Next")
    }

    override fun action(name: String) {
        val index = name.toIntOrNull()
        when {
            index != null && index in choices.indices -> picked(choices[index].second)
            name == "cancel" || name == "escape" -> picked(null)
            name == "extra" && extra != null -> onExtra()
            name == "left" && page > 0 -> page -= 1
            name == "right" && (page + 1) * 6 < choices.size -> page += 1
        }
    }
}

/** Saved rides (`gui.saved_rides`): resume, finish and export, or remove a ride journal. */
class SavedRides(private val app: App, private val back: () -> Unit) : Screen {
    private var next: Screen? = null

    override fun draw(now: Long) {
        val screen = next ?: list()
        next = screen
        app.screen = screen
        screen.draw(now)
    }

    override fun action(name: String) = Unit

    private fun again() {
        next = null
        app.screen = this
    }

    private fun list(): Screen {
        val entries = Journal.cached(app.exports)
        if (entries.isEmpty()) {
            return Notice(app, "No saved rides", "Rides you save for later appear here.", "Back", done = back)
        }
        return Choose(app, "Select a saved ride", entries, "SAVED RIDES") { file -> if (file == null) back() else open(file) }
    }

    private fun open(file: File) {
        var detail: String
        val actions = ArrayList<Pair<String, String>>()
        var saved: Journal? = null
        try {
            saved = Journal.read(file)
            detail = saved.summary()
            if (!saved.finished) actions += "Resume ride" to "resume"
            actions += "Finish ride and export GPX" to "finish"
        } catch (e: Exception) {
            detail = "Cannot read ride: ${e.message}"
        }
        actions += "Remove from ride cache" to "remove"
        app.screen = Choose(app, file.name, actions, "SAVED RIDES", detail) { action ->
            app.attempt("Cannot update ride", { this.also { next = null } }) {
                when (action) {
                    null -> again()
                    "resume" -> app.resume(saved!!) { this.also { next = null } }
                    "finish" -> {
                        val gpx = Journal.export(saved!!)
                        if (Strava.wantsUpload(saved.settings.optBoolean("demo", true))) {
                            Upload(app, gpx) { again() }.start()
                        } else {
                            app.screen = Notice(app, "Ride exported", gpx.path, "Back") { again() }
                        }
                    }
                    "remove" -> app.screen = Choose(app, "Remove this cached ride?", listOf("Remove cached ride" to true),
                        "SAVED RIDES", "${file.name} will be deleted. Any GPX is kept.") { confirm ->
                        if (confirm == true) file.delete()
                        again()
                    }
                }
            }
        }
    }
}
