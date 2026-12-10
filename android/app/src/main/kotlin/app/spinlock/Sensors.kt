package app.spinlock

/**
 * Chooses the trainer and heart-rate source (`gui.sensors`): asks for the Bluetooth permission if
 * needed, scans, then offers Demo sensors or a trainer, and a strap when one is in range.
 */
class Sensors(private val app: App, private val back: () -> Unit) {
    fun start() {
        if (app.host.bluetoothMissing()) app.screen = AskBluetooth(app, ::scan, back) else scan()
    }

    private fun scan() {
        app.screen = Waiting(app, "Finding sensors", "Wake your trainer and heart-rate strap. Back cancels.",
            Bluetooth.submit { Bluetooth.scan(app.host.appContext) },
            cancel = back,
            failed = { e -> app.screen = Notice(app, "Scan failed", e.message ?: e.toString(), "Continue", done = back) },
            done = ::chooseTrainer)
    }

    private fun label(d: Device) = "${d.name.take(48)}    ${d.address}"

    private fun chooseTrainer(devices: List<Device>) {
        val trainers = listOf("Demo sensors" to "") + devices.filter { "trainer" in it.roles }.map { label(it) to it.address }
        val detail = if (trainers.size > 1) null else if (devices.isEmpty()) {
            "Nothing answered. Wake the trainer; on Android 11 and older, also turn on Location."
        } else {
            "No device here advertises the FTMS trainer service."
        }
        app.screen = Choose(app, if (trainers.size > 1) "Select a trainer" else "No FTMS trainers found", trainers,
            "SENSORS", detail, extra = "Rescan", onExtra = ::scan) { trainer ->
            when (trainer) {
                null -> back()
                "" -> {
                    app.trainer = null
                    app.hr = null
                    app.sensorName = App.DEMO_SENSORS
                    back()
                }
                else -> chooseStrap(devices, trainer)
            }
        }
    }

    private fun chooseStrap(devices: List<Device>, trainer: String) {
        val straps = devices.filter { "heart-rate" in it.roles }.map { label(it) to it.address }
        val chosen = { hr: String? ->
            app.trainer = trainer
            app.hr = hr
            app.sensorName = devices.firstOrNull { it.address == trainer }?.name ?: trainer
            back()
        }
        if (straps.isEmpty()) {
            chosen(null)
            return
        }
        app.screen = Choose(app, "Heart-rate source", listOf("Trainer heart rate" to "") + straps, "SENSORS",
            extra = "Rescan", onExtra = ::scan) { hr ->
            if (hr == null) back() else chosen(hr.ifEmpty { null })
        }
    }
}

/** Explains and asks for the Nearby devices (or, before Android 12, location) permission. */
class AskBluetooth(private val app: App, private val granted: () -> Unit, private val back: () -> Unit) : Screen {
    private var refused = false

    override fun draw(now: Long) {
        val p = app.page
        p.header("SENSORS")
        p.text("Allow Bluetooth", 32f, 170f, 49, Page.ORANGE)
        p.textBlock(if (refused) {
            "Android did not allow it. Open Android Settings > Apps > Spinlock > Permissions, allow Nearby devices " +
                "(Location on Android 11 and older), then select Allow again."
        } else {
            "Spinlock needs the Nearby devices permission to find and connect your trainer and heart-rate strap. " +
                "On Android 11 and older, Android calls this permission Location. Spinlock does not use your location."
        }, 33, 230)
        p.button("cancel", 33, 532, 120, 44, "Back")
        p.button("continue", 775, 532, 168, 44, "Allow", primary = true)
    }

    override fun action(name: String) {
        when (name) {
            "cancel", "escape" -> back()
            "continue" -> if (app.host.bluetoothMissing()) app.host.requestBluetooth() else granted()
            "permissions" -> if (app.host.bluetoothMissing()) refused = true else granted()
        }
    }
}
