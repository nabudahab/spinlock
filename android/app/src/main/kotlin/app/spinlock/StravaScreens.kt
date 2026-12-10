package app.spinlock

import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import org.json.JSONObject

/** Settings > Strava (`gui.strava_page`): app keys, Connect, auto-upload, Disconnect and uploading a finished ride. */
class StravaScreen(private val app: App, private var problem: String = "", private val done: () -> Unit) : Screen {
    private var data = JSONObject()

    override fun draw(now: Long) {
        data = try {
            Strava.load()
        } catch (e: StravaError) {
            if (problem.isEmpty()) problem = "${e.message} Enter keys replaces the file."
            JSONObject()
        }
        val p = app.page
        p.header("STRAVA")
        p.text("Strava uploads", 24f, 58f, 42)
        if (Strava.linked(data)) {
            p.text("Connected as ${data.optString("athlete")}", 24f, 118f, 34, Page.MINT)
            p.textBlock("Rides upload when you finish them. Demo rides never do. If an upload fails, the GPX stays " +
                "in exports/ and Upload a finished ride sends it later.", 24, 162)
            p.text("Auto-upload", 24f, 262f, 25)
            p.button("auto", 220, 250, 250, 44, if (Strava.autoUpload(data)) "On" else "Off")
            p.text("Off keeps rides on this phone only", 490f, 264f, 19, Page.MUTED)
            p.button("disconnect", 220, 312, 250, 44, "Disconnect")
            p.text("Revokes Spinlock's access. Your app keys stay saved", 490f, 326f, 19, Page.MUTED)
            p.button("upload", 24, 532, 260, 44, "Upload a finished ride")
        } else {
            // Spinlock has no shared Strava app, so each rider makes one: a minute's work on Strava.
            val steps = listOf(
                "1.  Sign in at Strava's API page. Creating an app needs a Strava subscription.",
                "2.  Create an application. Any name, category Training, website http://localhost",
                "3.  Set Authorization Callback Domain to  localhost",
                "4.  Copy its Client ID and Client Secret into Enter keys below",
                "5.  Select Connect and approve. Keep the box for uploading activities ticked.",
            )
            for ((row, step) in steps.withIndex()) p.text(step, 24f, 112f + row * 30, 22)
            p.text(Strava.APP_PAGE, 50f, 270f, 22, Page.MINT)
            val id = data.optString("client_id")
            p.text(if (id.isNotEmpty()) "App keys saved: Client ID $id" else "No app keys yet", 24f, 306f, 22, Page.MUTED)
            p.button("website", 24, 340, 210, 44, "Open API page")
            p.button("keys", 246, 340, 180, 44, if (id.isNotEmpty()) "Change keys" else "Enter keys")
            if (id.isNotEmpty()) {
                p.button("connect", 438, 340, 160, 44, "Connect", primary = true)
                p.button("forget", 610, 340, 180, 44, "Remove keys")
            }
        }
        if (problem.isNotEmpty()) p.textBlock(problem, 24, 400)
        p.text("Keys and tokens: ${Strava.file.path} (only Spinlock can read it)", 24f, 510f, 17, Page.MUTED)
        p.button("done", 775, 532, 168, 44, "Done", primary = true)
    }

    override fun action(name: String) {
        if (name == "done" || name == "escape") {
            done()
            return
        }
        if (name !in app.page.buttons) return
        problem = ""
        try {
            when (name) {
                "website" -> if (!app.host.openUrl(Strava.APP_PAGE)) problem = "No browser opened. Visit ${Strava.APP_PAGE} on any device."
                "keys" -> keys()
                "connect" -> app.screen = StravaConnect(app, Strava.Login(data)) { problem = it; app.screen = this }
                "auto" -> Strava.change("auto_upload", !Strava.autoUpload(data))
                "disconnect" -> app.screen = Waiting(app, "Disconnecting", "Revoking Spinlock's access on Strava.",
                    App.work { Strava.disconnect() },
                    failed = { e -> problem = e.message ?: e.toString(); app.screen = this }) { app.screen = this }
                "forget" -> Strava.forget()
                "upload" -> chooseRide()
            }
        } catch (e: Exception) {
            if (e !is StravaError && e !is java.io.IOException) throw e
            problem = e.message ?: e.toString()
        }
    }

    /** Client ID on the digit keypad, then the Client Secret, pasted or typed in hex (`gui.strava_keys`). */
    private fun keys() {
        val current = data
        app.screen = Prompt(app, "Strava Client ID", "The number beside Client ID on your Strava API page.",
            current.optString("client_id"), "", check = Strava::checkClientId, keys = Prompt.DIGIT_KEYS, paste = true,
            button = "Next") { saved, clientId ->
            if (saved && clientId != null) secret(current, clientId) else app.screen = this
        }
    }

    private fun secret(current: JSONObject, clientId: String) {
        val kept = current.optString("client_secret").takeIf { clientId == current.optString("client_id") && it.isNotEmpty() }
        app.screen = Prompt(app, "Strava Client Secret",
            "Copy the Client Secret from your Strava API page, then select Paste." +
                if (kept != null) " Leave it empty to keep the saved one." else "",
            "", "", check = { text -> if (text.isEmpty() && kept != null) kept else Strava.checkSecret(text) },
            keys = Prompt.HEX_KEYS, paste = true, secret = true) { ok, secret ->
            if (ok && secret != null) {
                try {
                    Strava.setApp(clientId, secret)
                } catch (e: Exception) {
                    problem = e.message ?: e.toString()
                }
            }
            app.screen = this
        }
    }

    /** Finished trainer rides in exports/, newest first: the phone's `spinlock --strava-upload`. */
    private fun chooseRide() {
        val rides = app.exports.listFiles { f ->
            f.isFile && f.name.startsWith("ride-") && f.name.endsWith(".gpx") &&
                !File(f.parentFile, f.name.removeSuffix(".gpx") + Journal.SUFFIX).exists()
        }.orEmpty().sortedByDescending { it.lastModified() }
        if (rides.isEmpty()) {
            problem = "No finished trainer rides in ${app.exports.path} yet."
            return
        }
        app.screen = Choose(app, "Upload a finished ride", rides.map { it.name to it }, "STRAVA") { gpx ->
            if (gpx == null) app.screen = this else Upload(app, gpx) { app.screen = this }.start()
        }
    }
}

/**
 * Approves Spinlock on Strava (`gui.strava_connect`). The browser's redirect reaches the [login]
 * listener on this phone; approving on another device needs its final address copied and pasted.
 */
class StravaConnect(private val app: App, private val login: Strava.Login, private val done: (problem: String) -> Unit) : Screen {
    private var opened = app.host.openUrl(login.url)
    private var problem = ""

    override fun draw(now: Long) {
        val reply = login.reply
        if (reply != null && app.screen === this) {
            finish(reply)
            return
        }
        val p = app.page
        p.header("")
        p.text("Connect Strava", 32f, 170f, 49, Page.ORANGE)
        val lead = if (opened) "Approve Spinlock in the browser, then come back here." else "No browser opened. Open this address on any device:"
        p.textBlock("$lead ${login.url}", 33, 230)
        p.textBlock(problem.ifEmpty {
            "Approving on another device? Its last page will not load. Copy that page's address and select Paste address."
        }, 33, 440)
        p.button("cancel", 24, 532, 120, 44, "Back")
        p.button("open", 156, 532, 200, 44, "Open browser")
        p.button("paste", 743, 532, 200, 44, "Paste address", primary = true)
    }

    override fun action(name: String) {
        when (name) {
            "cancel", "escape" -> {
                login.close()
                done("")
            }
            "open" -> opened = app.host.openUrl(login.url)
            "paste" -> {
                val text = app.host.clipboard().orEmpty()
                try {
                    login.code(text)  // check it before going online
                    finish(text)
                } catch (e: StravaError) {
                    problem = e.message ?: e.toString()
                }
            }
        }
    }

    private fun finish(answer: String) {
        app.screen = Waiting(app, "Connecting", "Collecting the Strava sign-in.", App.work { login.finish(answer) },
            failed = { e -> login.close(); done(e.message ?: e.toString()) }) { login.close(); done("") }
    }
}

/**
 * Sends a finished ride to Strava and shows where it went (`gui.upload`). The GPX stays in
 * exports/ either way; Back stops waiting.
 */
class Upload(private val app: App, private val gpx: File, private val then: () -> Unit) {
    fun start() {
        val stop = AtomicBoolean(false)
        app.screen = Waiting(app, "Uploading to Strava", "Saved ${gpx.path}. Back stops waiting.",
            App.work { Strava.upload(gpx, stop) },
            cancel = {
                stop.set(true)  // the worker stops polling instead of holding a thread
                then()
            },
            failed = { e ->
                stop.set(true)
                val url = (e as? StravaError)?.url
                var detail = "${e.message ?: e} The ride is saved in ${gpx.path}."
                if (url == null) detail += " Retry now, or later from Settings > Strava > Upload a finished ride."
                app.screen = Notice(app, if (url != null) "Already on Strava" else "Strava upload failed", detail, "Close",
                    extra = if (url != null) "View on Strava" else "Retry",
                    onExtra = { if (url != null) app.host.openUrl(url) else start() }, done = then)
            }) { url ->
            app.screen = Notice(app, "On Strava", "$url    The GPX stays in ${gpx.path}.", "Close",
                extra = "View on Strava", onExtra = { app.host.openUrl(url) }, done = then)
        }
    }
}
