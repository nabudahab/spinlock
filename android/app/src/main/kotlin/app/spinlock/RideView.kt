package app.spinlock

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Paint
import android.graphics.Rect
import android.view.SurfaceHolder
import android.view.SurfaceView
import kotlin.math.roundToInt

/** Renders the ride on its own thread at about 30 FPS, scaled up with nearest-neighbour pixels. */
class RideView(context: Context, private val session: Long) : SurfaceView(context), SurfaceHolder.Callback {
    @Volatile var paused = false
    @Volatile private var running = false
    private var thread: Thread? = null

    init {
        holder.addCallback(this)
        keepScreenOn = true
        setOnClickListener { paused = !paused }
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        running = true
        thread = Thread(::loop, "spinlock-render").apply { start() }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = Unit

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        running = false
        thread?.join()
        thread = null
    }

    private fun loop() {
        val paint = Paint()  // no FILTER_BITMAP_FLAG: hard pixel edges
        var bitmap: Bitmap? = null
        var pixels = IntArray(0)
        val dst = Rect()
        val hud = Hud(resources.displayMetrics.density)
        val stats = DoubleArray(Hud.STATS)
        var last = System.nanoTime()
        while (running) {
            val now = System.nanoTime()
            val seconds = ((now - last) / 1e9).coerceAtMost(0.25)
            last = now
            if (!paused) Engine.tickDemo(session, seconds, MASS_KG)

            val canvas = holder.lockHardwareCanvas() ?: break
            try {
                // Square pixels: pick the half-block rows that fill the surface at SCENE_WIDTH.
                val rows = (canvas.height * SCENE_WIDTH / (2.0 * canvas.width)).roundToInt().coerceAtLeast(1)
                if (bitmap == null || bitmap.height != rows * 2) {
                    bitmap?.recycle()
                    bitmap = Bitmap.createBitmap(SCENE_WIDTH, rows * 2, Bitmap.Config.ARGB_8888)
                    pixels = IntArray(SCENE_WIDTH * rows * 2)
                }
                val height = Engine.render(session, paused, SCENE_WIDTH, rows, pixels)
                bitmap.setPixels(pixels, 0, SCENE_WIDTH, 0, 0, SCENE_WIDTH, height)
                dst.set(0, 0, canvas.width, canvas.height)
                canvas.drawBitmap(bitmap, null, dst, paint)
                Engine.stats(session, stats)
                hud.draw(canvas, stats, Engine.stepLabel(session), paused)
            } finally {
                holder.unlockCanvasAndPost(canvas)
            }

            val spare = FRAME_NANOS - (System.nanoTime() - now)
            if (spare > 0) Thread.sleep(spare / 1_000_000, (spare % 1_000_000).toInt())
        }
        bitmap?.recycle()
    }

    companion object {
        const val SCENE_WIDTH = 320  // the desktop GUI's scene width
        const val MASS_KG = 83.0     // the desktop app's default rider-plus-bike mass
        const val FRAME_NANOS = 1_000_000_000L / 30
    }
}
