package app.spinlock

import android.content.Context
import android.graphics.Paint
import android.graphics.Rect
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import java.util.concurrent.ConcurrentLinkedQueue
import kotlin.math.min

/**
 * Draws [App]'s page on its own thread at about 30 FPS, scaled to fit the display with hard pixel
 * edges. Taps and the Back key queue up for that thread, so the app's state has a single owner.
 */
class SpinlockView(context: Context, private val app: App) : SurfaceView(context), SurfaceHolder.Callback {
    @Volatile private var running = false
    private var thread: Thread? = null
    private val events = ConcurrentLinkedQueue<Any>()
    @Volatile private var area = Rect()  // where the page lands on the surface

    init {
        holder.addCallback(this)
        keepScreenOn = true
    }

    /** Queues a named action ("escape", "background", "permissions") or an [Imported] file for the render thread. */
    fun send(action: Any) = events.add(action)

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) {
            val a = area
            if (a.width() > 0 && a.contains(event.x.toInt(), event.y.toInt())) {
                events.add(floatArrayOf((event.x - a.left) * Page.W / a.width(), (event.y - a.top) * Page.H / a.height()))
            }
            performClick()
        }
        return true
    }

    override fun performClick(): Boolean = super.performClick()

    override fun surfaceCreated(holder: SurfaceHolder) {
        running = true
        thread = Thread(::loop, "spinlock-render").apply { start() }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = Unit

    override fun surfaceDestroyed(holder: SurfaceHolder) = stop()

    /** Stops the render thread and waits for it, so the app can be closed safely afterwards. */
    fun stop() {
        running = false
        thread?.join()
        thread = null
    }

    private fun handle(event: Any) {
        val name = when (event) {
            is FloatArray -> app.page.hit(event[0], event[1]) ?: return
            "background" -> { app.background(); return }
            is Imported -> { app.imported(event); return }
            else -> event as String
        }
        app.screen.action(name)
    }

    private fun loop() {
        val paint = Paint()  // no FILTER_BITMAP_FLAG: hard pixel edges
        val dst = Rect()
        while (running) {
            val now = System.nanoTime()
            try {
                while (true) handle(events.poll() ?: break)
                app.screen.draw(now)
            } catch (e: Exception) {
                // Keep the app usable: save any ride for later, show what went wrong and go back to setup.
                runCatching { app.ride?.end(finish = false, quietly = true) }
                val setup = Setup(app)
                app.screen = Notice(app, "Something went wrong", e.message ?: e.toString(), "Back") { app.screen = setup }
                app.screen.draw(now)
            }
            val canvas = holder.lockHardwareCanvas() ?: break
            try {
                // The largest whole page that fits, centred; the margins take the page colour.
                val scale = min(canvas.width.toFloat() / Page.W, canvas.height.toFloat() / Page.H)
                val w = (Page.W * scale).toInt()
                val h = (Page.H * scale).toInt()
                dst.set((canvas.width - w) / 2, (canvas.height - h) / 2, (canvas.width + w) / 2, (canvas.height + h) / 2)
                area = Rect(dst)
                canvas.drawColor(Page.INK)
                canvas.drawBitmap(app.page.bitmap, null, dst, paint)
            } finally {
                holder.unlockCanvasAndPost(canvas)
            }
            val spare = FRAME_NANOS - (System.nanoTime() - now)
            if (spare > 0) Thread.sleep(spare / 1_000_000, (spare % 1_000_000).toInt())
        }
    }

    private companion object {
        const val FRAME_NANOS = 1_000_000_000L / 30
    }
}
