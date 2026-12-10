package app.spinlock

import android.app.Activity
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import java.io.File

/** Spinlock: ride setup, demo rides, settings and saved rides on one full-screen view. */
class MainActivity : Activity() {
    private lateinit var app: App
    private lateinit var view: SpinlockView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val exports = File(getExternalFilesDir(null) ?: filesDir, "exports").apply { mkdirs() }
        app = App(this, copyCourseData(), exports, File(filesDir, Settings.FILE))
        view = SpinlockView(this, app)
        setContentView(view)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemBars()
    }

    override fun onPause() {
        view.send("background")  // a ride pauses when the app leaves the screen
        super.onPause()
    }

    /** Back is a screen action, as Esc is on the desktop: it pauses a ride and leaves other screens. */
    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            view.send("escape")
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onDestroy() {
        // The render thread has usually stopped with the surface; make sure before closing the ride.
        view.stop()
        app.close()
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
}
