package app.spinlock

import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import java.io.File
import java.io.IOException
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit

/** What the screens need from Android. Calls come from the render thread. */
interface Host {
    /** The application context, for Bluetooth. */
    val appContext: Context
    fun exit()
    /** True while Spinlock lacks a permission it needs to scan for and connect to sensors. */
    fun bluetoothMissing(): Boolean
    /** Asks for the Bluetooth permissions; the answer arrives as the "permissions" action. */
    fun requestBluetooth()
    /** Opens [url] in the browser; false if nothing can. */
    fun openUrl(url: String): Boolean
    /** The clipboard's text, or null. */
    fun clipboard(): String?
    /** Opens the document picker; the file arrives as an [Imported] event. */
    fun pickWorkout()
}

/** A workout file the rider picked: its display name and bytes, or why it could not be read. */
class Imported(val name: String, val bytes: ByteArray?, val problem: String?)

/** Spinlock: ride setup, rides, settings and saved rides on one full-screen view. */
class MainActivity : Activity(), Host {
    private lateinit var app: App
    private lateinit var view: SpinlockView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val exports = File(getExternalFilesDir(null) ?: filesDir, "exports").apply { mkdirs() }
        Strava.file = File(filesDir, Strava.FILE)
        app = App(this, copyCourseData(), exports, File(filesDir, Settings.FILE), File(filesDir, "workouts"))
        view = SpinlockView(this, app)
        setContentView(view)
    }

    override val appContext: Context get() = applicationContext

    override fun exit() = runOnUiThread { finish() }

    private fun permissions(): List<String> = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
        listOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
    } else {
        listOf(Manifest.permission.ACCESS_FINE_LOCATION)  // Android 11 and older find LE devices only with location
    }

    override fun bluetoothMissing() = permissions().any { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }

    override fun requestBluetooth() = runOnUiThread { requestPermissions(permissions().toTypedArray(), ASK_BLUETOOTH) }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        if (requestCode == ASK_BLUETOOTH) view.send("permissions")
    }

    /** Runs [block] on the UI thread and waits a moment for its answer. */
    private fun <T> onUi(block: () -> T): T? {
        val task = FutureTask<T> { block() }
        runOnUiThread(task)
        return runCatching { task.get(2, TimeUnit.SECONDS) }.getOrNull()
    }

    override fun openUrl(url: String): Boolean = onUi {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            true
        } catch (e: ActivityNotFoundException) {
            false
        }
    } ?: false

    override fun clipboard(): String? = onUi {
        val clip = (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager).primaryClip
        if (clip == null || clip.itemCount == 0) null else clip.getItemAt(0).coerceToText(this)?.toString()
    }

    override fun pickWorkout() = runOnUiThread {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, PICK_WORKOUT)
        } catch (e: ActivityNotFoundException) {
            view.send(Imported("", null, "This phone has no file picker."))
        }
    }

    @Suppress("OVERRIDE_DEPRECATION", "DEPRECATION")  // the platform result API; Spinlock has no AndroidX
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data
        if (requestCode != PICK_WORKOUT || resultCode != RESULT_OK || uri == null) return
        val name = runCatching {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                if (it.moveToFirst()) it.getString(0) else null
            }
        }.getOrNull() ?: uri.lastPathSegment?.substringAfterLast('/') ?: "workout"
        val imported = try {
            val bytes = contentResolver.openInputStream(uri)?.use { input ->
                val data = input.readNBytesCompat(MAX_WORKOUT + 1)
                if (data.size > MAX_WORKOUT) throw IOException("$name is larger than ${MAX_WORKOUT shr 20} MB, too big for a workout.")
                data
            } ?: throw IOException("Cannot open $name.")
            Imported(name, bytes, null)
        } catch (e: Exception) {
            Imported(name, null, e.message ?: e.toString())
        }
        view.send(imported)
    }

    private fun java.io.InputStream.readNBytesCompat(limit: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        val chunk = ByteArray(8192)
        while (out.size() < limit) {
            val n = read(chunk, 0, minOf(chunk.size, limit - out.size()))
            if (n < 0) break
            out.write(chunk, 0, n)
        }
        return out.toByteArray()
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

    private companion object {
        const val ASK_BLUETOOTH = 1
        const val PICK_WORKOUT = 2
        const val MAX_WORKOUT = 4 shl 20
    }
}
