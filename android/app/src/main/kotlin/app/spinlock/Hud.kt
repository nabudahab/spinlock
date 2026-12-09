package app.spinlock

import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * The heads-up display, drawn over the road each frame: power with its ERG target and compliance
 * gauge, the workout step, heart rate, cadence, speed, grade and ride totals.
 * [density] is the screen's dp scale; all sizes are in dp.
 */
class Hud(private val density: Float) {
    private val card = Paint().apply { color = INK_GLASS }
    private val edge = Paint().apply { color = LINE; style = Paint.Style.STROKE; strokeWidth = density }
    private val fill = Paint()
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD) }
    private val rect = RectF()
    private lateinit var canvasRef: Canvas  // the frame being drawn; the helpers below paint onto it

    /** [s] is [Engine.stats]'s array; [step] is [Engine.stepLabel]. */
    fun draw(canvas: Canvas, s: DoubleArray, step: String, paused: Boolean) {
        canvasRef = canvas
        val width = canvas.width.toFloat()
        val height = canvas.height.toFloat()
        val m = 10 * density
        val watts = s[WATTS]
        val target = s[TARGET]

        // Power, top left.
        val pw = 168 * density
        val ph = (if (target.isNaN()) 92 else 128) * density
        panel(m, m, pw, ph)
        label("POWER", m + 10 * density, m + 8 * density, MUTED)
        value(fmt(watts), m + 10 * density, m + 62 * density, 54f, PAPER)
        label("W", m + pw - 24 * density, m + 62 * density, MUTED)
        if (target.isNaN()) {
            label("FREE RIDE", m + 10 * density, m + 80 * density, MINT)
        } else {
            val delta = if (watts.isNaN()) Double.NaN else watts - target
            val onTarget = !delta.isNaN() && abs(delta) <= target * ON_TARGET
            val tone = if (onTarget) MINT else ORANGE
            label("ERG  ${target.roundToInt()} W", m + 10 * density, m + 76 * density, ORANGE)
            if (!delta.isNaN()) {
                text.textAlign = Paint.Align.RIGHT
                label("%+d W".format(delta.roundToInt()), m + pw - 10 * density, m + 76 * density, tone)
                text.textAlign = Paint.Align.LEFT
            }
            gauge(m + 10 * density, m + 100 * density, pw - 20 * density, 14 * density, watts, target, tone)
        }

        // Workout step, top centre.
        if (!target.isNaN() || step.isNotEmpty()) {
            val left = s[STEP_LEFT]
            val title = if (step.isEmpty()) "" else "$step  ${clock(left)}"
            val cw = 190 * density
            panel(width / 2 - cw / 2, m, cw, 40 * density)
            text.textAlign = Paint.Align.CENTER
            label(title, width / 2, m + 12 * density, PAPER, 17f)
            text.textAlign = Paint.Align.LEFT
            val total = s[WORKOUT_LEN]
            if (!total.isNaN() && total > 0) {
                bar(width / 2 - cw / 2 + 8 * density, m + 32 * density, cw - 16 * density, 3 * density, s[ELAPSED] / total, MINT)
            }
        }

        // Heart rate and cadence, top right.
        val sw = 112 * density
        panel(width - m - sw, m, sw, 92 * density)
        label("HEART", width - m - sw + 10 * density, m + 8 * density, MUTED)
        value(fmt(s[HR]), width - m - sw + 10 * density, m + 40 * density, 30f, PAPER)
        label("CADENCE", width - m - sw + 10 * density, m + 46 * density, MUTED)
        value(fmt(s[CADENCE]), width - m - sw + 10 * density, m + 80 * density, 30f, PAPER)

        // Speed and grade, bottom left; time, distance and climbing, bottom right.
        val bw = 150 * density
        val bh = 56 * density
        panel(m, height - m - bh, bw, bh)
        label("KM/H", m + 10 * density, height - m - bh + 6 * density, MUTED)
        value("%.1f".format(s[SPEED] * 3.6), m + 10 * density, height - m - 10 * density, 32f, PAPER)
        label("GRADE", m + 86 * density, height - m - bh + 6 * density, MUTED)
        value("%.1f%%".format(s[GRADE] * 100), m + 86 * density, height - m - 10 * density, 22f, PAPER)

        val rw = 190 * density
        panel(width - m - rw, height - m - bh, rw, bh)
        val x = width - m - rw + 10 * density
        label("TIME", x, height - m - bh + 6 * density, MUTED)
        value(clock(s[ELAPSED]), x, height - m - 10 * density, 24f, PAPER)
        label("KM", x + 72 * density, height - m - bh + 6 * density, MUTED)
        value("%.2f".format(s[DISTANCE] / 1000), x + 72 * density, height - m - 10 * density, 24f, PAPER)
        label("UP", x + 140 * density, height - m - bh + 6 * density, MUTED)
        value("%.0f".format(s[GAIN]), x + 140 * density, height - m - 10 * density, 24f, PAPER)

        if (paused) {
            text.textAlign = Paint.Align.CENTER
            panel(width / 2 - 70 * density, height / 2 - 24 * density, 140 * density, 48 * density)
            value("PAUSED", width / 2, height / 2 + 9 * density, 26f, ORANGE)
            text.textAlign = Paint.Align.LEFT
        }
    }

    private fun panel(x: Float, y: Float, w: Float, h: Float) {
        rect.set(x, y, x + w, y + h)
        canvasRef.drawRoundRect(rect, 4 * density, 4 * density, card)
        canvasRef.drawRoundRect(rect, 4 * density, 4 * density, edge)
    }

    private fun fmt(v: Double) = if (v.isNaN()) "--" else v.roundToInt().toString()

    private fun clock(seconds: Double): String {
        if (seconds.isNaN()) return "--:--"
        val t = seconds.toInt().coerceAtLeast(0)
        return if (t >= 3600) "%d:%02d:%02d".format(t / 3600, t / 60 % 60, t % 60) else "%d:%02d".format(t / 60, t % 60)
    }

    private fun label(s: String, x: Float, top: Float, color: Int, sp: Float = 11f) {
        text.color = color
        text.textSize = sp * density
        canvasRef.drawText(s, x, top + text.textSize * 0.8f, text)
    }

    private fun value(s: String, x: Float, baseline: Float, sp: Float, color: Int) {
        text.color = color
        text.textSize = sp * density
        canvasRef.drawText(s, x, baseline, text)
    }

    private fun bar(x: Float, y: Float, w: Float, h: Float, fraction: Double, color: Int) {
        fill.color = LINE
        canvasRef.drawRect(x, y, x + w, y + h, fill)
        fill.color = color
        canvasRef.drawRect(x, y, x + w * fraction.coerceIn(0.0, 1.0).toFloat(), y + h, fill)
    }

    /** Power against target: the bar spans 0 to 150% of target, with a notch at the target itself. */
    private fun gauge(x: Float, y: Float, w: Float, h: Float, watts: Double, target: Double, tone: Int) {
        bar(x, y, w, h, if (watts.isNaN()) 0.0 else watts / (target * GAUGE_MAX), tone)
        fill.color = PAPER
        val notch = x + w / GAUGE_MAX.toFloat()
        canvasRef.drawRect(notch - density, y - 3 * density, notch + density, y + h + 3 * density, fill)
    }

    companion object {
        const val STATS = 11  // Engine.stats' array size
        const val ELAPSED = 0; const val DISTANCE = 1; const val GAIN = 2; const val SPEED = 3
        const val WATTS = 4; const val CADENCE = 5; const val HR = 6; const val GRADE = 7
        const val TARGET = 8; const val STEP_LEFT = 9; const val WORKOUT_LEN = 10
        const val ON_TARGET = 0.05  // within 5% of the ERG target counts as on target
        const val GAUGE_MAX = 1.5
        const val INK_GLASS = 0xCC12231f.toInt()
        const val LINE = 0xFF3c5147.toInt()
        const val PAPER = 0xFFf6f0d6.toInt()
        const val MUTED = 0xFFbbcbba.toInt()
        const val ORANGE = 0xFFffa064.toInt()
        const val MINT = 0xFFb4dc9a.toInt()
    }
}
