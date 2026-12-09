package app.spinlock

import android.app.Activity
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import java.io.File

/** A demo interval workout on Kerber Hill. Tap to pause or resume. */
class MainActivity : Activity() {
    private var session = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        session = Engine.open(copyCourseData().path, "kerber", 0, FTP_WATTS)
        setContentView(RideView(this, session))
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemBars()
    }

    override fun onDestroy() {
        // The render thread has stopped by now: the surface is destroyed before onDestroy.
        Engine.close(session)
        session = 0
        super.onDestroy()
    }

    /**
     * The engine reads course tables from a folder, so mirror the bundled ones into app storage.
     * The build unpacks the `.csv.gz` tables into plain `.csv` assets, which the engine also reads.
     */
    private fun copyCourseData(): File {
        val dir = File(filesDir, "data").apply { mkdirs() }
        for (name in assets.list("").orEmpty().filter { it.endsWith(".csv") || it.endsWith(".csv.gz") }) {
            assets.open(name).use { input -> File(dir, name).outputStream().use { input.copyTo(it) } }
        }
        return dir
    }

    @Suppress("DEPRECATION")
    private fun hideSystemBars() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.insetsController?.apply {
                hide(WindowInsets.Type.systemBars())
                systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
                View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
        }
    }

    private companion object {
        const val FTP_WATTS = 200.0  // the desktop app's default; targets are percentages of this
    }
}
