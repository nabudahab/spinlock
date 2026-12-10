package app.spinlock

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.Rect
import java.io.File
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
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
class App(private val activity: Activity, val dataDir: File, val exports: File, val configFile: File) {
    val page = Page()
    val courses: List<Pair<String, String>> = Engine.courses().lines().map { it.substringBefore('\t') to it.substringAfter('\t') }
    var settings = Settings()
    var settingsProblem = ""
    var course = 0
    var intervals = false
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

    fun exit() = activity.runOnUiThread { activity.finish() }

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

    /** Opens a ride session for the course and workout chosen on the setup screen. */
    fun startRide() {
        val (key, _) = courses[course]
        val session = Engine.open(dataDir.path, key, seed)
        try {
            if (intervals) Engine.useIntervals(session, ftp.toDouble())
            val start = Instant.now()
            val stem = "demo-" + DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss-SSSSSS").withZone(ZoneId.of("UTC")).format(start)
            val name = Engine.routeName(session)
            val labels = Engine.workoutLabels(session).lines()
            val numbers = Engine.workoutNumbers(session)
            val workout = if (!intervals) JSONObject.NULL else JSONObject().apply {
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
                put("name", name + if (intervals) " / ${labels[0]}" else "")
                put("route", key)
                put("seed", seed)
                put("workout", workout)
                put("source", if (intervals) "intervals" else JSONObject.NULL)
                put("ftp", if (intervals) ftp else settings.ftp ?: JSONObject.NULL)
                put("mass", settings.mass)
                put("cda", settings.dragArea)
                put("demo", true)
                put("trainer", JSONObject.NULL)
                put("hr", JSONObject.NULL)
                put("gpx", "$stem.gpx")
            }
            val writer = JournalWriter.create(File(exports, stem + Journal.SUFFIX), header)
            screen = RideScreen(this, session, writer, start, settings.mass, settings.dragArea, resumed = false)
        } catch (e: Exception) {
            Engine.close(session)
            throw e
        }
    }

    /** Carries a saved ride on from its last sample, with its own course, workout, mass and CdA. */
    fun resume(saved: Journal) {
        val s = saved.settings
        if (!s.optBoolean("demo", false)) {
            throw IllegalArgumentException("That ride used a Bluetooth trainer. Resume it in the desktop app.")
        }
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
            screen = RideScreen(this, session, writer, origin, mass, cda, resumed = true)
        } catch (e: Exception) {
            Engine.close(session)
            throw e
        }
    }

    companion object {
        const val SCENE_WIDTH = 320  // the desktop GUI's native scene width
        const val DEMO_FTP = 200
        val GARAGE_ROAD = Rect(0, 36, Page.W, 36 + 444)
        val ROAD = Rect(0, 36, Page.W, 36 + 504)

        private fun json(value: Double): Any = if (value.isNaN()) JSONObject.NULL else value
    }
}

/** A message with one button, or none while work is under way (`gui.notice`). */
class Notice(
    private val app: App, private val title: String, private val detail: String,
    private val button: String?, private val done: () -> Unit,
) : Screen {
    override fun draw(now: Long) {
        val p = app.page
        p.header("")
        p.text(title, 32f, 170f, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        if (button != null) p.button("continue", 775, 532, 168, 44, button, primary = true)
    }

    override fun action(name: String) {
        if (button != null && name in setOf("continue", "escape")) done()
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
        p.button("source", 80, 558, 251, 35, "Demo sensors")
        p.text("WORKOUT", 353f, 569f, 16, Page.MUTED)
        p.button("workout", 430, 558, 230, 35, if (app.intervals) "intervals / ${app.ftp} W" else "Free ride")
        p.button("rides", 672, 558, 110, 35, "Saved rides")
        p.button("start", 792, 558, 151, 35, "Start ride    >", primary = true)
    }

    override fun action(name: String) {
        val n = app.courses.size
        when (name) {
            "escape" -> app.exit()
            "left" -> app.course = (app.course - 1 + n) % n
            "right" -> app.course = (app.course + 1) % n
            "workout" -> app.intervals = !app.intervals
            "source" -> app.screen = Notice(app, "Demo sensors",
                "The Android app rides with simulated sensors. Pairing a Bluetooth trainer and heart-rate strap " +
                    "is in the desktop app for now.", "Back") { app.screen = this }
            "settings" -> app.screen = SettingsScreen(app, riding = false) { app.screen = this }
            "rides" -> app.screen = SavedRides(app) { app.screen = this }
            "start" -> app.attempt("Cannot start ride", { this }) { app.startRide() }
        }
    }
}

/**
 * A demo ride (`gui.draw` and `__main__.ride_loop`): the world and rider, the header with lap and
 * course profile, the stats bar, and Pause, Finish and Save for later. Samples go to the ride
 * journal about once a second.
 */
class RideScreen(
    private val app: App, private val session: Long, private val writer: JournalWriter,
    private val origin: Instant, var mass: Double, var cda: Double, resumed: Boolean,
) : Screen {
    private val s = DoubleArray(Engine.STATS)
    private val info = DoubleArray(2)
    private val elevations = DoubleArray(118)
    private val course: String
    private val offset = Duration.between(writer.start, origin).toNanos() / 1e9  // wall seconds at startClock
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
        Engine.stop(session)
        Engine.stats(session, s)
        paused = true
    }

    private fun unpause(now: Long) {
        paused = false
        newSegment = true
        previous = now
    }

    private fun tick(now: Long) {
        if (startClock == 0L) {
            startClock = now
            previous = now
            Engine.tickDemo(session, 0.0, mass, cda)  // the first sensor reading
            Engine.stats(session, s)
            record(now)
            return
        }
        if (paused) return
        val end = if (s[Engine.WORKOUT_LEN].isNaN()) Double.POSITIVE_INFINITY else s[Engine.WORKOUT_LEN]
        val boundary = min(end - s[Engine.ELAPSED], if (s[Engine.STEP_LEFT].isNaN()) Double.POSITIVE_INFINITY else s[Engine.STEP_LEFT])
        // Stop exactly on step boundaries; cap long gaps so a stalled frame does not leap ahead.
        val dt = min(min((now - previous) / 1e9, MAX_STEP), boundary)
        previous = now
        Engine.tickDemo(session, max(0.0, dt), mass, cda)
        Engine.stats(session, s)
        if (s[Engine.ELAPSED] - lastSample >= 1) record(now)
        if (s[Engine.ELAPSED] >= end) end(finish = true)
    }

    /** Finish (sync, export the GPX and drop the journal) or save for later (keep the journal). */
    fun end(finish: Boolean, quietly: Boolean = false) {
        if (ended) return
        ended = true
        app.ride = null
        try {
            if (lastWall != null && s[Engine.ELAPSED] > lastSample + 0.001) record(previous)
            writer.close()
        } finally {
            Engine.close(session)
        }
        if (quietly) return
        val setup = { Setup(app) }
        app.attempt("Cannot finish ride", setup) {
            if (!writer.file.exists()) {
                app.screen = Setup(app)
            } else if (finish) {
                val gpx = Journal.export(Journal.read(writer.file))
                app.screen = Notice(app, "Ride saved", gpx.path, "Close") { app.screen = Setup(app) }
            } else {
                app.screen = Notice(app, "Saved for later",
                    "Resume it from Saved rides on the setup screen. ${writer.file.path}", "Close") { app.screen = Setup(app) }
            }
        }
    }

    override fun draw(now: Long) {
        tick(now)
        if (ended) return
        val p = app.page
        val target = s[Engine.TARGET]
        val mode = if (target.isNaN()) "SLOPE" else "ERG"
        p.header(if (paused) "PAUSED" else "DEMO / $mode", course.substringBefore(" ("))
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
        val field = Settings.FIELDS[name] ?: return
        var detail = "From ${Settings.g(field.low)} to ${Settings.g(field.high)} ${field.unit}."
        if (field.optional) {
            detail += if (name == "cda") " Leave it empty to estimate it from rider weight."
            else " Leave it empty to ride demo workouts at ${App.DEMO_FTP} W."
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
 * Edits one number with an on-screen keypad (`gui.prompt`). The current value starts selected,
 * so typing replaces it. [check] throws IllegalArgumentException to keep the prompt open.
 */
class Prompt(
    private val app: App, private val title: String, private val detail: String, start: String, private val unit: String,
    private val check: (String) -> Double?, private val done: (saved: Boolean, value: Double?) -> Unit,
) : Screen {
    private var value = start
    private var selected = start.isNotEmpty()
    private var problem = ""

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
        if (selected) p.rect(x + 10, y + 10, p.textWidth(value, 38).toInt() + 8, 36, Page.LINE)
        val width = p.text(value, x + 14f, y + 15f, 38)
        if (!selected && (now / 500_000_000L) % 2 == 0L) p.rect(x + 16 + width.toInt(), y + 13, 3, 32, Page.ORANGE)
        if (unit.isNotEmpty()) p.text(unit, Page.W - 47f, y + 19f, 25, Page.MUTED, right = true)
        if (problem.isNotEmpty()) p.text(problem, 33f, 372f, 21, Page.ORANGE)
        for ((i, key) in KEYS.withIndex()) p.button("key$key", 33 + i * 74, 404, 70, 56, key, size = 30, center = true)
        p.button("cancel", 33, 532, 120, 44, "Back")
        p.button("clear", 166, 532, 120, 44, "Clear")
        p.button("continue", 775, 532, 168, 44, "Save", primary = true)
    }

    override fun action(name: String) {
        when {
            name == "cancel" || name == "escape" -> done(false, null)
            name == "clear" -> { value = ""; selected = false }
            name == "keyDel" -> { value = if (selected) "" else value.dropLast(1); selected = false }
            name.startsWith("key") -> {
                value = ((if (selected) "" else value) + name.removePrefix("key")).take(12)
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

    private companion object {
        val KEYS = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "0", ".", "Del")
    }
}

/** Rows to pick from, six a page (`gui.choose`). [picked] gets the row's value, or null for Back. */
class Choose<T>(
    private val app: App, private val title: String, private val choices: List<Pair<String, T>>,
    private val section: String, private val detail: String? = null, private val picked: (T?) -> Unit,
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
        if (page > 0) p.button("left", 681, 523, 120, 40, "Previous")
        if ((page + 1) * 6 < choices.size) p.button("right", 816, 523, 120, 40, "Next")
    }

    override fun action(name: String) {
        val index = name.toIntOrNull()
        when {
            index != null && index in choices.indices -> picked(choices[index].second)
            name == "cancel" || name == "escape" -> picked(null)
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
            return Notice(app, "No saved rides", "Rides you save for later appear here.", "Back", back)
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
                    "resume" -> app.resume(saved!!)
                    "finish" -> {
                        val gpx = Journal.export(saved!!)
                        app.screen = Notice(app, "Ride exported", gpx.path, "Back") { again() }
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
