package app.spinlock

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import java.util.UUID
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

/**
 * Bluetooth work runs on one app-wide thread, so GATT operations never overlap and a trainer
 * still shutting down finishes before the next one connects. The render thread never waits on it.
 */
object Bluetooth {
    private val worker = Executors.newSingleThreadExecutor { Thread(it, "spinlock-bluetooth").apply { isDaemon = true } }

    fun <T> submit(task: () -> T): Future<T> = worker.submit<T> { task() }

    fun adapter(context: Context) = (context.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager?)?.adapter

    /** Lists advertising devices for [Ftms.SCAN_MS], trainers and straps first (`bluetooth.scan_devices`). */
    fun scan(context: Context): List<Device> = discover(context, emptySet()).map { it.first }
        .sortedWith(compareBy<Device>({ it.roles.isEmpty() }, { it.name.lowercase() }, { it.address }))

    /**
     * Scans until every address in [wanted] has advertised, or for the full scan time.
     * Returns what it saw with each Android device.
     */
    @SuppressLint("MissingPermission")
    fun discover(context: Context, wanted: Set<String>): List<Pair<Device, BluetoothDevice>> {
        val adapter = adapter(context) ?: throw TrainerError("This phone has no Bluetooth.")
        if (!adapter.isEnabled) throw TrainerError("Bluetooth is off. Turn it on and scan again.")
        val scanner = adapter.bluetoothLeScanner ?: throw TrainerError("Bluetooth is off. Turn it on and scan again.")
        val seen = LinkedHashMap<String, Triple<String?, MutableSet<UUID>, BluetoothDevice>>()
        val done = CompletableFuture<Unit>()
        val callback = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val device = result.device
                synchronized(seen) {
                    val entry = seen.getOrPut(device.address) { Triple(null, HashSet(), device) }
                    val name = result.scanRecord?.deviceName ?: entry.first ?: runCatching { device.name }.getOrNull()
                    result.scanRecord?.serviceUuids?.forEach { entry.second.add(it.uuid) }
                    seen[device.address] = Triple(name, entry.second, device)
                    if (wanted.isNotEmpty() && seen.keys.map { it.lowercase() }.containsAll(wanted.map { it.lowercase() })) done.complete(Unit)
                }
            }

            override fun onBatchScanResults(results: MutableList<ScanResult>) = results.forEach { onScanResult(0, it) }

            override fun onScanFailed(errorCode: Int) {
                done.completeExceptionally(TrainerError("Bluetooth scan failed: error $errorCode"))
            }
        }
        val settings = ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build()
        try {
            scanner.startScan(null, settings, callback)
        } catch (e: SecurityException) {
            throw TrainerError("Spinlock may not use Bluetooth. Allow Nearby devices for Spinlock in Android settings.", e)
        }
        try {
            done.get(Ftms.SCAN_MS, TimeUnit.MILLISECONDS)
        } catch (e: TimeoutException) {
            // the normal end of a scan
        } catch (e: ExecutionException) {
            throw e.cause as? TrainerError ?: TrainerError("Bluetooth scan failed: ${e.cause}")
        } finally {
            runCatching { scanner.stopScan(callback) }
        }
        return synchronized(seen) {
            seen.map { (address, entry) ->
                val (name, services, device) = entry
                val roles = listOfNotNull("trainer".takeIf { Ftms.SERVICE in services }, "heart-rate".takeIf { Ftms.HEART_RATE in services })
                Device(name?.takeIf { it.isNotBlank() } ?: address, address, roles) to device
            }
        }
    }

    /** The device with this address, else this exact name (`bluetooth._select`). */
    fun select(devices: List<Pair<Device, BluetoothDevice>>, selector: String): BluetoothDevice {
        var matches = devices.filter { it.first.address.equals(selector, ignoreCase = true) }
        if (matches.isEmpty()) matches = devices.filter { it.first.name.equals(selector, ignoreCase = true) }
        if (matches.isEmpty()) throw TrainerError("Bluetooth device '$selector' not found; scan and check that it is awake.")
        if (matches.size > 1) throw TrainerError("Multiple devices named '$selector'; select an address from the scan.")
        return matches[0].second
    }
}

/**
 * One GATT connection. Each operation starts one Android request and blocks the Bluetooth thread
 * until its callback, or [Ftms.IO_TIMEOUT_MS]. Notifications go to [onNotify] on a binder thread.
 */
@SuppressLint("MissingPermission")
class Link(
    private val context: Context, val device: BluetoothDevice,
    private val onNotify: (UUID, ByteArray) -> Unit, private val onDisconnect: () -> Unit,
) {
    @Volatile var connected = false
        private set
    private var gatt: BluetoothGatt? = null
    @Volatile private var pending: CompletableFuture<Any?>? = null
    @Volatile private var disconnecting = false

    private fun finish(status: Int, value: Any?) {
        val op = pending ?: return
        if (status == BluetoothGatt.GATT_SUCCESS) op.complete(value) else op.completeExceptionally(TrainerError("GATT status $status"))
    }

    private val callback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                connected = true
                pending?.complete(Unit)
                return
            }
            val was = connected
            connected = false
            val op = pending
            if (disconnecting) {
                op?.complete(Unit)
                return
            }
            op?.completeExceptionally(TrainerError(if (was) "the connection dropped" else "could not connect (status $status)"))
            if (was) onDisconnect()
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) = finish(status, Unit)

        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, value: ByteArray, status: Int) =
            finish(status, value.copyOf())

        @Deprecated("Android 12 and older")
        override fun onCharacteristicRead(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) {
            @Suppress("DEPRECATION")
            if (Build.VERSION.SDK_INT < 33) finish(status, c.value?.copyOf() ?: ByteArray(0))
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, c: BluetoothGattCharacteristic, status: Int) = finish(status, Unit)

        override fun onDescriptorWrite(g: BluetoothGatt, d: BluetoothGattDescriptor, status: Int) = finish(status, Unit)

        override fun onCharacteristicChanged(g: BluetoothGatt, c: BluetoothGattCharacteristic, value: ByteArray) =
            onNotify(c.uuid, value.copyOf())

        @Deprecated("Android 12 and older")
        override fun onCharacteristicChanged(g: BluetoothGatt, c: BluetoothGattCharacteristic) {
            @Suppress("DEPRECATION")
            if (Build.VERSION.SDK_INT < 33) onNotify(c.uuid, c.value?.copyOf() ?: ByteArray(0))
        }
    }

    /** Runs one GATT request: [start] returns false when Android refuses to queue it. */
    private fun op(label: String, start: () -> Boolean): Any? {
        val future = CompletableFuture<Any?>()
        pending = future
        try {
            if (!start()) throw TrainerError("$label failed: Android refused the request")
            return future.get(Ftms.IO_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        } catch (e: TimeoutException) {
            throw TrainerError("$label failed: no reply in ${Ftms.IO_TIMEOUT_MS / 1000} s")
        } catch (e: ExecutionException) {
            throw TrainerError("$label failed: ${e.cause?.message}")
        } catch (e: SecurityException) {
            throw TrainerError("$label failed: Bluetooth permission was withdrawn")
        } finally {
            pending = null
        }
    }

    fun connect(label: String) {
        // Android often fails a first LE connection with status 133; one retry clears most of them.
        for (attempt in 1..2) {
            try {
                op(label) {
                    gatt = device.connectGatt(context, false, callback, BluetoothDevice.TRANSPORT_LE)
                    gatt != null
                }
                if (!connected) throw TrainerError("$label failed: the device did not connect")
                op("Service discovery") { gatt().discoverServices() }
                return
            } catch (e: TrainerError) {
                close()
                if (attempt == 2) throw e
            }
        }
    }

    private fun gatt(): BluetoothGatt = gatt ?: throw TrainerError("Bluetooth device not connected")

    fun characteristic(uuid: UUID): BluetoothGattCharacteristic? =
        gatt?.services?.asSequence()?.flatMap { it.characteristics.asSequence() }?.firstOrNull { it.uuid == uuid }

    fun has(uuid: UUID) = characteristic(uuid) != null

    fun read(uuid: UUID, label: String): ByteArray {
        val c = characteristic(uuid) ?: throw TrainerError("$label failed: characteristic missing")
        return op(label) { gatt().readCharacteristic(c) } as ByteArray
    }

    @Suppress("DEPRECATION")
    fun write(uuid: UUID, value: ByteArray, label: String) {
        val c = characteristic(uuid) ?: throw TrainerError("$label failed: characteristic missing")
        op(label) {
            val g = gatt()
            if (Build.VERSION.SDK_INT >= 33) {
                g.writeCharacteristic(c, value, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT) == BluetoothGatt.GATT_SUCCESS
            } else {
                c.writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
                c.value = value
                g.writeCharacteristic(c)
            }
        }
    }

    /** Turns on notifications, or indications for a characteristic that only indicates (as Bleak does). */
    @Suppress("DEPRECATION")
    fun subscribe(uuid: UUID, label: String) {
        val c = characteristic(uuid) ?: throw TrainerError("$label failed: characteristic missing")
        val g = gatt()
        if (!g.setCharacteristicNotification(c, true)) throw TrainerError("$label failed: Android refused the request")
        val descriptor = c.getDescriptor(Ftms.CCCD) ?: throw TrainerError("$label failed: no notification descriptor")
        val notify = c.properties and BluetoothGattCharacteristic.PROPERTY_NOTIFY != 0
        val value = if (notify) BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE else BluetoothGattDescriptor.ENABLE_INDICATION_VALUE
        op(label) {
            if (Build.VERSION.SDK_INT >= 33) {
                g.writeDescriptor(descriptor, value) == BluetoothGatt.GATT_SUCCESS
            } else {
                descriptor.value = value
                g.writeDescriptor(descriptor)
            }
        }
    }

    /** Disconnects, waiting a moment for the device to confirm, and releases the connection. */
    fun close() {
        val g = gatt ?: return
        try {
            disconnecting = true
            if (connected) op("Bluetooth disconnect") { g.disconnect(); true }
        } finally {
            disconnecting = false
            connected = false
            runCatching { g.close() }
            gatt = null
        }
    }
}

/**
 * An FTMS trainer and an optional heart-rate strap (`bluetooth.Trainer`). [open], the control
 * calls and [close] block, so they run on [Bluetooth]'s thread; [telemetry] is safe anywhere.
 */
class Trainer(private val context: Context, val selector: String, val hrSelector: String?) {
    private class Reading(val value: Double?, val time: Long)

    private var client: Link? = null
    private var hrClient: Link? = null
    private val samples = ConcurrentHashMap<String, Reading>()
    @Volatile private var reply: Pair<Int, CompletableFuture<Int>>? = null
    @Volatile private var ownsControl = false
    @Volatile private var running = false
    @Volatile private var mode: String? = null
    private var powerRange: IntArray? = null
    var name: String = selector
        private set
    @Volatile var canSimulate = false
        private set
    @Volatile var controlIssue: String? = null
        private set
    @Volatile var controlLost = false
        private set

    val connected get() = client?.connected == true
    val canErg get() = powerRange != null
    private val heartRateConnected get() = hrClient?.connected == true

    /** Power W, cadence rpm and heart rate bpm, each null when missing or older than five seconds. */
    fun telemetry(): Triple<Double?, Double?, Double?> {
        val now = System.nanoTime()
        fun fresh(key: String): Double? {
            val r = samples[key] ?: return null
            return if (now - r.time <= Ftms.STALE_MS * 1_000_000) r.value else null
        }
        val power = if (connected) fresh("power") else null
        val cadence = if (connected) fresh("cadence") else null
        var hr = if (connected) fresh("hr") else null
        if (hrSelector != null) hr = if (heartRateConnected) fresh("strap") else null
        return Triple(power, cadence, hr)
    }

    private fun notified(uuid: UUID, data: ByteArray) {
        val now = System.nanoTime()
        when (uuid) {
            Ftms.BIKE_DATA -> runCatching { Ftms.parseBikeData(data) }.getOrNull()?.forEach { (key, value) -> samples[key] = Reading(value, now) }
            // A chosen strap's readings, even from the trainer itself, replace the trainer's own heart rate.
            Ftms.HR_DATA -> runCatching { Ftms.parseHeartRate(data) }.onSuccess {
                samples[if (hrSelector != null) "strap" else "hr"] = Reading(it?.toDouble(), now)
            }
            Ftms.CONTROL -> {
                val waiting = reply
                if (data.size >= 3 && (data[0].toInt() and 0xFF) == Ftms.OP_RESPONSE && waiting != null && (data[1].toInt() and 0xFF) == waiting.first) {
                    waiting.second.complete(data[2].toInt() and 0xFF)
                }
            }
            Ftms.STATUS -> if (data.isNotEmpty() && (data[0].toInt() and 0xFF) == Ftms.STATUS_CONTROL_LOST) {
                controlLost = true
                ownsControl = false
                running = false
                controlIssue = "Trainer control permission lost."
                reply?.second?.completeExceptionally(TrainerError(controlIssue!!))
            }
        }
    }

    private fun disconnected() {
        if (ownsControl && mode != null) controlLost = true
        ownsControl = false
        running = false
        reply?.second?.completeExceptionally(TrainerError("Trainer disconnected during control operation."))
    }

    /** Finds and connects the trainer and strap, subscribes to their data and checks for control. */
    fun open() {
        val devices = Bluetooth.discover(context, setOfNotNull(selector, hrSelector))
        val device = Bluetooth.select(devices, selector)
        val strap = hrSelector?.let { Bluetooth.select(devices, it) }
        name = devices.firstOrNull { it.second == device }?.first?.name ?: selector
        try {
            val trainer = Link(context, device, { uuid, data -> notified(uuid, data) }, ::disconnected)
            client = trainer
            trainer.connect("Trainer connection")
            if (!trainer.has(Ftms.BIKE_DATA)) throw TrainerError("Selected trainer does not expose FTMS Indoor Bike Data.")
            trainer.subscribe(Ftms.BIKE_DATA, "Indoor bike subscription")
            setupControl(trainer)
            if (strap != null) {
                val link = if (strap.address == device.address) trainer
                else Link(context, strap, { uuid, data -> notified(uuid, data) }, {}).also {
                    hrClient = it
                    it.connect("Heart-rate connection")
                }
                hrClient = link
                if (!link.has(Ftms.HR_DATA)) throw TrainerError("Selected device does not expose Heart Rate Measurement.")
                link.subscribe(Ftms.HR_DATA, "Heart-rate subscription")
            } else if (trainer.has(Ftms.HR_DATA)) {
                hrClient = trainer
                trainer.subscribe(Ftms.HR_DATA, "Integrated heart-rate subscription")
            }
        } catch (e: Exception) {
            close()
            throw e as? TrainerError ?: TrainerError(e.message ?: e.toString(), e)
        }
    }

    private fun setupControl(trainer: Link) {
        if (!trainer.has(Ftms.FEATURE) || !trainer.has(Ftms.CONTROL)) {
            controlIssue = "FTMS control not available; telemetry only."
            return
        }
        try {
            val target = Ftms.targetFeatures(trainer.read(Ftms.FEATURE, "Read FTMS features"))
            if (Ftms.canErg(target)) {
                try {
                    powerRange = Ftms.powerRange(trainer.read(Ftms.POWER_RANGE, "Read power range"))
                } catch (e: TrainerError) {
                    controlIssue = "ERG unavailable: ${e.message}"
                }
            }
            canSimulate = Ftms.canSimulate(target)
            if (canErg || canSimulate) {
                trainer.subscribe(Ftms.CONTROL, "Control point subscription")
                if (trainer.has(Ftms.STATUS)) trainer.subscribe(Ftms.STATUS, "Fitness machine status subscription")
            } else if (controlIssue == null) {
                controlIssue = "Trainer advertises neither ERG nor simulation control."
            }
        } catch (e: TrainerError) {
            controlIssue = "FTMS control unavailable: ${e.message}"
            powerRange = null
            canSimulate = false
        }
    }

    private fun command(data: ByteArray) {
        val link = client
        if (link == null || !link.connected) throw TrainerError("Trainer disconnected.")
        val opcode = data[0].toInt() and 0xFF
        val future = CompletableFuture<Int>()
        reply = opcode to future
        val label = String.format("0x%02x", opcode)
        try {
            link.write(Ftms.CONTROL, data, "FTMS write $label")
            val result = try {
                future.get(Ftms.IO_TIMEOUT_MS, TimeUnit.MILLISECONDS)
            } catch (e: TimeoutException) {
                throw TrainerError("FTMS operation $label: no confirmation")
            } catch (e: ExecutionException) {
                throw e.cause as? TrainerError ?: TrainerError("FTMS operation $label: ${e.cause}")
            }
            if (result != 1) {
                if (result == 5) {
                    if (ownsControl && mode != null) controlLost = true
                    ownsControl = false
                }
                throw TrainerError("FTMS operation $label: ${Ftms.ERRORS[result] ?: "code $result"}")
            }
        } finally {
            reply = null
        }
    }

    private fun setTarget(data: ByteArray, newMode: String) {
        if (controlLost) throw TrainerError("Trainer control permission lost.")
        if (!ownsControl) {
            command(Ftms.REQUEST_CONTROL)
            if (controlLost) throw TrainerError("Trainer control permission lost.")
            ownsControl = true
        }
        // Set the target before starting, so a trainer cannot start at an old target.
        mode = newMode
        command(data)
        if (!running) resume()
    }

    /** The nearest advertised power step for [watts]; throws if out of range or ERG is unsupported. */
    fun supportedPower(watts: Double): Int {
        val range = powerRange ?: throw TrainerError(controlIssue ?: "Trainer does not support ERG.")
        return Ftms.supportedPower(range, watts)
    }

    fun setPower(watts: Int) {
        val target = supportedPower(watts.toDouble())
        if (target != watts) {
            throw TrainerError("Target power must use ${powerRange!![2]} W increments from ${powerRange!![0]} W.")
        }
        setTarget(Ftms.setPower(target), "erg")
    }

    fun setGrade(fraction: Double) {
        if (!canSimulate) throw TrainerError(controlIssue ?: "Trainer does not support simulation control.")
        setTarget(Ftms.setGrade(fraction), "sim")
    }

    fun pause() {
        if (mode != null && !connected) throw TrainerError("Trainer disconnected.")
        if (mode != null && !ownsControl) throw TrainerError(controlIssue ?: "Trainer control permission lost.")
        if (ownsControl && running) {
            command(Ftms.PAUSE)
            running = false
        }
    }

    fun resume() {
        if (mode != null && !connected) throw TrainerError("Trainer disconnected.")
        if (mode != null && !ownsControl) throw TrainerError(controlIssue ?: "Trainer control permission lost.")
        if (mode != null && ownsControl && !running) {
            command(Ftms.START_RESUME)
            running = true
        }
    }

    private fun releaseLoad() {
        val errors = ArrayList<String>()
        for (data in listOf(Ftms.neutral(mode, powerRange), Ftms.STOP)) {
            if (data == null) continue
            try {
                command(data)
            } catch (e: TrainerError) {
                errors += e.message.orEmpty()
            }
        }
        if (errors.isNotEmpty()) throw TrainerError(errors.joinToString("; "))
        running = false
        mode = null
    }

    /** Neutralises and stops active control, keeping the telemetry connection. */
    fun freeRide() {
        if (mode != null) {
            if (!ownsControl) throw TrainerError(controlIssue ?: "Trainer control permission lost.")
            releaseLoad()
        }
    }

    /** Leaves the trainer at no load and disconnects everything. Returns what could not be confirmed. */
    fun close(): String? {
        val errors = ArrayList<String>()
        if (connected && ownsControl) {
            try {
                releaseLoad()
            } catch (e: TrainerError) {
                errors += e.message.orEmpty()
            }
        }
        for (link in listOfNotNull(hrClient, client).distinct()) {
            try {
                link.close()
            } catch (e: Exception) {
                errors += e.message ?: e.toString()
            }
        }
        hrClient = null
        client = null
        ownsControl = false
        running = false
        return if (errors.isEmpty()) null else "Trainer shutdown could not be fully confirmed: " + errors.joinToString("; ")
    }
}
