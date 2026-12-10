package app.spinlock

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Typeface
import java.util.Locale
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

/** `String.format` that always writes "1.5", never a locale's "1,5". */
fun fmt(pattern: String, vararg args: Any?): String = String.format(Locale.ROOT, pattern, *args)

/** `screen.clock`: mm:ss, or h:mm:ss from an hour. */
fun clock(seconds: Double): String {
    val s = if (seconds.isNaN()) 0 else max(0, seconds.toInt())
    return if (s >= 3600) fmt("%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60) else fmt("%02d:%02d", s / 60, s % 60)
}

/**
 * The desktop GUI's 960 x 600 page (`spinlock/gui.py`): its colours, aliased text, flat buttons with
 * a one-pixel border, the slanted-stripe header and the course profile. Screens draw here in page
 * coordinates; the view scales the page to the display with hard pixel edges.
 */
class Page {
    val bitmap: Bitmap = Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    val buttons = LinkedHashMap<String, Rect>()
    private val fill = Paint()  // no anti-aliasing anywhere: hard pixel edges, like SDL
    private val text = Paint().apply { typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD) }
    private val path = android.graphics.Path()
    private var graphKey: Any? = null
    private var graph: Bitmap? = null

    /** pygame's default font at [size] is about 0.69 of it in pixels; [y] is the top of the line. */
    fun text(value: String, x: Float, y: Float, size: Int = 15, color: Int = PAPER, right: Boolean = false): Float {
        text.textSize = size * 0.69f
        text.color = color
        val width = text.measureText(value)
        canvas.drawText(value, if (right) x - width else x, y + size * 0.62f, text)
        return width
    }

    fun textWidth(value: String, size: Int): Float {
        text.textSize = size * 0.69f
        return text.measureText(value)
    }

    fun rect(x: Int, y: Int, w: Int, h: Int, color: Int) {
        fill.color = color
        fill.style = Paint.Style.FILL
        canvas.drawRect(x.toFloat(), y.toFloat(), (x + w).toFloat(), (y + h).toFloat(), fill)
    }

    private fun outline(r: Rect, color: Int) {
        fill.color = color
        fill.style = Paint.Style.STROKE
        fill.strokeWidth = 1f
        canvas.drawRect(r.left + .5f, r.top + .5f, r.right - .5f, r.bottom - .5f, fill)
        fill.style = Paint.Style.FILL
    }

    fun line(x0: Int, y0: Int, x1: Int, y1: Int, color: Int, width: Int = 1) {
        fill.color = color
        fill.strokeWidth = width.toFloat()
        canvas.drawLine(x0 + .5f, y0 + .5f, x1 + .5f, y1 + .5f, fill)
    }

    fun button(name: String, x: Int, y: Int, w: Int, h: Int, title: String, primary: Boolean = false, size: Int = 21, center: Boolean = false) {
        val r = Rect(x, y, x + w, y + h)
        buttons[name] = r
        rect(x, y, w, h, if (primary) ORANGE else DECK)
        outline(r, if (primary) ORANGE else LINE)
        canvas.save()
        canvas.clipRect(r.left + 4, r.top, r.right - 4, r.bottom)
        val left = if (center) r.centerX() - textWidth(title, size) / 2 else x + 10f
        text(title, left, r.centerY() - size * 0.38f, size, if (primary) INK else PAPER)
        canvas.restore()
    }

    /** A square settings button with a pixel cog. */
    fun gear(name: String, x: Int, y: Int, w: Int, h: Int) {
        button(name, x, y, w, h, "")
        val cx = x + w / 2
        val cy = y + h / 2
        for ((dx, dy) in listOf(0 to -1, 1 to 0, 0 to 1, -1 to 0, 1 to 1, -1 to 1, 1 to -1, -1 to -1)) {
            val size = if (dx != 0 && dy != 0) 4 else 5
            rect(cx + dx * 8 - size / 2, cy + dy * 8 - size / 2, size, size, PAPER)
        }
        fill.color = PAPER
        canvas.drawCircle(cx + .5f, cy + .5f, 7f, fill)
        fill.color = DECK
        canvas.drawCircle(cx + .5f, cy + .5f, 3f, fill)
    }

    fun header(mode: String, course: String = "") {
        buttons.clear()
        canvas.drawColor(INK)
        fill.color = ORANGE
        for (x in intArrayOf(14, 22, 30)) {
            path.reset()
            path.moveTo(x.toFloat(), 24f); path.lineTo(x + 6f, 11f); path.lineTo(x + 10f, 11f); path.lineTo(x + 4f, 24f)
            path.close()
            canvas.drawPath(path, fill)
        }
        text("SPINLOCK", 49f, 6f, 31)
        if (course.isNotEmpty()) {
            line(188, 8, 188, 28, LINE)
            text(course, 201f, 10f, 21)
        }
        text(mode, W - 17f, 10f, 20, MINT, right = true)
    }

    /** The course silhouette from [elevations], cached; only its position marker moves. */
    fun profile(key: Any, elevations: DoubleArray, fraction: Double, x: Int, y: Int, width: Int = 207, height: Int = 28) {
        if (graphKey != key || graph?.width != width || graph?.height != height) {
            graph?.recycle()
            val g = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
            g.eraseColor(INK)
            val low = elevations.min()
            val high = elevations.max()
            for (i in 0 until width) {
                val h = elevations[(i * (elevations.size - 1)) / max(1, width - 1)]
                val top = height - 2 - ((h - low) * (height - 4) / maxOf(high - low, 1.0)).roundToInt()
                for (py in top until height) g.setPixel(i, py, LINE)
                g.setPixel(i, top.coerceIn(0, height - 1), MINT)
            }
            graph = g
            graphKey = key
        }
        canvas.drawBitmap(graph!!, x.toFloat(), y.toFloat(), null)
        val mark = x + (fraction * (width - 1)).roundToInt()
        rect(mark - 1, y, 2, height, ORANGE)
    }

    /** Wraps [value] in 25-size text across the page from [x], as `gui.text_block` does. */
    fun textBlock(value: String, x: Int, y0: Int) {
        var y = y0.toFloat()
        var line = ""
        val room = W - 2 * x
        for (raw in value.split(" ").filter { it.isNotEmpty() }) {
            var word = raw
            if (textWidth("$line $word", 25) > room) {
                text(line, x.toFloat(), y, 25)
                y += 27
                line = ""
            }
            while (textWidth(word, 25) > room) {
                text(word.take(50), x.toFloat(), y, 25)
                y += 27
                word = word.drop(50)
            }
            line = "$line $word".trim()
        }
        text(line, x.toFloat(), y, 25)
    }

    fun hit(x: Float, y: Float): String? = buttons.entries.lastOrNull { it.value.contains(x.toInt(), y.toInt()) }?.key

    companion object {
        const val W = 960
        const val H = 600
        val INK = Color.parseColor("#12231f")
        val DECK = Color.parseColor("#1d322c")
        val LINE = Color.parseColor("#3c5147")
        val PAPER = Color.parseColor("#f6f0d6")
        val MUTED = Color.parseColor("#bbcbba")
        val ORANGE = Color.parseColor("#ffa064")
        val MINT = Color.parseColor("#b4dc9a")
    }
}

/** `gui.rider_sprite`: the rear-view rider at the GUI's pixel pitch, feet half a crank turn apart. */
object Rider {
    private val cache = HashMap<Int, Bitmap>()

    fun sprite(phase: Int, blink: Boolean): Bitmap = cache.getOrPut(phase * 2 + if (blink) 1 else 0) { draw(phase, blink) }

    private fun c(hex: String) = Color.parseColor(hex)

    private fun draw(phase: Int, blink: Boolean): Bitmap {
        val b = Bitmap.createBitmap(25, 32, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(b)
        val paint = Paint()
        val tire = c("#17232a"); val bib = c("#283545"); val seam = c("#465263")
        val skin = c("#bf8264"); val light = c("#f0bf94"); val shoe = c("#efe8d6")

        fun rect(x: Int, y: Int, w: Int, h: Int, color: Int) {
            for (px in x until x + w) for (py in y until y + h) if (px in 0..24 && py in 0..31) b.setPixel(px, py, color)
        }

        // pygame's thick line: a run of [width] pixels across the line's minor axis at every step.
        fun line(x0: Int, y0: Int, x1: Int, y1: Int, color: Int, width: Int = 1) {
            val steep = abs(y1 - y0) >= abs(x1 - x0)
            val n = max(abs(x1 - x0), abs(y1 - y0))
            for (i in 0..n) {
                val x = if (n == 0) x0 else x0 + ((x1 - x0) * i.toDouble() / n).roundToInt()
                val y = if (n == 0) y0 else y0 + ((y1 - y0) * i.toDouble() / n).roundToInt()
                for (k in 0 until width) {
                    val o = k - width / 2
                    if (steep) rect(x + o, y, 1, 1, color) else rect(x, y + o, 1, 1, color)
                }
            }
        }

        paint.color = Color.argb(100, 12, 20, 20)
        canvas.drawOval(RectF(3f, 28f, 23f, 31f), paint)
        paint.color = tire
        canvas.drawOval(RectF(10f, 17f, 15f, 30f), paint)
        line(12, 23, 12, 28, c("#849198"))
        val left = intArrayOf(0, -2, -4, -2)[phase]
        val right = intArrayOf(-4, -2, 0, -2)[phase]
        for ((side, offset) in listOf(-1 to left, 1 to right)) {
            val x = 12 + side * 4
            line(12, 20, x, 25 + offset, seam, 2)
            line(12 + side * 3, 15, x, 20 + Math.floorDiv(offset, 2), bib, 4)
            line(x, 20 + Math.floorDiv(offset, 2), x, 24 + offset, skin, 3)
            line(x - 1, 21 + Math.floorDiv(offset, 2), x - 1, 23 + offset, light)
            rect(x - 1, 24 + offset, 4, 2, shoe)
        }
        rect(8, 17, 9, 2, tire)
        rect(11, 19, 3, 1, if (blink) c("#ed5143") else c("#872f32"))
        // Left-lit helmet, jersey pockets and bent elbows, in the TUI rider's colours.
        val colors = mapOf(
            'w' to c("#fff3db"), 'h' to c("#cbd3cf"), 'v' to c("#788489"), 'n' to skin,
            'a' to light, 'o' to c("#ed792d"), 's' to c("#ba4d25"), 'y' to c("#ffac58"),
            'b' to bib, 'd' to tire, 'g' to seam,
        )
        val body = arrayOf(
            ".......wwwh......", "......wwvwhh.....", "......whvwhv.....",
            ".......hnnv......", "......yanaso.....", "....yyoooooss....",
            "...yyyooooooss...", "..ayyoowwwwooso..", "..aaoyyyyyyossn..",
            ".aannooooooosnna.", ".an.oyyyyyoss.na.", ".nd.oyooyooss.dn.",
            "..d..sssssss..d..", ".....gbbbbbs.....", ".....gbbbbbb.....",
            "......bbdbb......",
        )
        for ((y, row) in body.withIndex()) {
            for ((x, pixel) in row.withIndex()) {
                if (pixel != '.') b.setPixel(x + 4, y + 1, colors.getValue(pixel))
            }
        }
        val scaled = Bitmap.createScaledBitmap(b, 75, 96, false)
        b.recycle()
        return scaled
    }
}
