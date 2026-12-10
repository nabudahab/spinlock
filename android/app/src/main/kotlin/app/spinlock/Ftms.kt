package app.spinlock

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import kotlin.math.ceil
import kotlin.math.min

/** A Bluetooth or FTMS failure worth showing the rider (`bluetooth.TrainerError`). */
class TrainerError(message: String, cause: Throwable? = null) : RuntimeException(message, cause)

/** A device seen in a scan. [roles] holds "trainer" and/or "heart-rate". */
class Device(val name: String, val address: String, val roles: List<String>)

/**
 * The FTMS and Heart Rate Service protocol, without any Android Bluetooth calls, so the JVM tests
 * cover it (`spinlock/bluetooth.py`). Spec: Bluetooth SIG Fitness Machine Service 1.0.1.
 */
object Ftms {
    private fun uuid(number: Int): UUID = UUID.fromString(String.format("0000%04x-0000-1000-8000-00805f9b34fb", number))

    val SERVICE: UUID = uuid(0x1826)      // Fitness Machine Service
    val HEART_RATE: UUID = uuid(0x180D)   // Heart Rate Service
    val BIKE_DATA: UUID = uuid(0x2AD2)    // Indoor Bike Data
    val FEATURE: UUID = uuid(0x2ACC)      // Fitness Machine Feature bitmask
    val CONTROL: UUID = uuid(0x2AD9)      // Fitness Machine Control Point (write/indicate)
    val STATUS: UUID = uuid(0x2ADA)       // Fitness Machine Status notifications
    val POWER_RANGE: UUID = uuid(0x2AD8)  // Supported Power Range (min, max, increment)
    val HR_DATA: UUID = uuid(0x2A37)      // Heart Rate Measurement
    val CCCD: UUID = uuid(0x2902)         // Client Characteristic Configuration descriptor

    const val IO_TIMEOUT_MS = 8000L
    const val SCAN_MS = 5000L
    const val STALE_MS = 5000L

    // Control Point opcodes (FTMS 1.0.1, Table 4.15)
    const val OP_REQUEST_CONTROL = 0x00
    const val OP_SET_POWER = 0x05
    const val OP_START_RESUME = 0x07
    const val OP_STOP_PAUSE = 0x08
    const val OP_SET_SIMULATION = 0x11
    const val OP_RESPONSE = 0x80
    const val STATUS_CONTROL_LOST = 0xFF

    val REQUEST_CONTROL = byteArrayOf(OP_REQUEST_CONTROL.toByte())
    val START_RESUME = byteArrayOf(OP_START_RESUME.toByte())
    val STOP = byteArrayOf(OP_STOP_PAUSE.toByte(), 1)
    val PAUSE = byteArrayOf(OP_STOP_PAUSE.toByte(), 2)

    val ERRORS = mapOf(2 to "not supported", 3 to "invalid parameter", 4 to "operation failed", 5 to "control not permitted")

    // Indoor Bike Data optional fields: flag bit, size in bytes, name or null.
    private val BIKE_FIELDS = listOf(
        Triple(1, 2, null), Triple(2, 2, "cadence"), Triple(3, 2, null),
        Triple(4, 3, null), Triple(5, 2, null), Triple(6, 2, "power"), Triple(7, 2, null),
        Triple(8, 5, null), Triple(9, 1, "hr"), Triple(10, 1, null), Triple(11, 2, null),
        Triple(12, 2, null),
    )

    /** The fields present in one Indoor Bike Data notification. Throws IllegalArgumentException if truncated. */
    fun parseBikeData(data: ByteArray): Map<String, Double> {
        require(data.size >= 2) { "Truncated indoor bike data" }
        val flags = (data[0].toInt() and 0xFF) or ((data[1].toInt() and 0xFF) shl 8)
        // Bit 0 clear means instantaneous speed (uint16) follows the flags.
        var offset = if (flags and 1 != 0) 2 else 4
        val result = LinkedHashMap<String, Double>()
        for ((bit, size, name) in BIKE_FIELDS) {
            if (flags and (1 shl bit) == 0) continue
            require(offset + size <= data.size) { "Truncated indoor bike data" }
            if (name != null) {
                var raw = 0L
                for (i in size - 1 downTo 0) raw = (raw shl 8) or (data[offset + i].toLong() and 0xFF)
                if (name == "power" && raw >= 0x8000) raw -= 0x10000
                result[name] = if (name == "cadence") raw / 2.0 else raw.toDouble()
            }
            offset += size
        }
        require(offset <= data.size) { "Truncated indoor bike data" }
        return result
    }

    /** Beats per minute, or null when the strap reports no skin contact. */
    fun parseHeartRate(data: ByteArray): Int? {
        require(data.isNotEmpty()) { "Empty heart rate measurement" }
        val flags = data[0].toInt() and 0xFF
        val size = if (flags and 1 != 0) 2 else 1
        require(data.size >= 1 + size) { "Truncated heart rate measurement" }
        if (flags and 0x06 == 0x04) return null  // contact supported but not detected
        return if (size == 2) (data[1].toInt() and 0xFF) or ((data[2].toInt() and 0xFF) shl 8) else data[1].toInt() and 0xFF
    }

    /** The target-setting feature bits from the 8-byte Fitness Machine Feature value. */
    fun targetFeatures(data: ByteArray): Long {
        if (data.size != 8) throw TrainerError("unpack requires a buffer of 8 bytes")
        return ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).getInt(4).toLong() and 0xFFFFFFFFL
    }

    fun canErg(target: Long) = target and (1L shl 3) != 0L
    fun canSimulate(target: Long) = target and (1L shl 13) != 0L

    /** Minimum, maximum and increment in watts from the Supported Power Range value. */
    fun powerRange(data: ByteArray): IntArray {
        if (data.size != 6) throw TrainerError("unpack requires a buffer of 6 bytes")
        val b = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN)
        val minimum = b.short.toInt()
        val maximum = b.short.toInt()
        val step = b.short.toInt() and 0xFFFF
        if (minimum > maximum || step == 0) throw TrainerError("Invalid power range")
        return intArrayOf(minimum, maximum, step)
    }

    /** The nearest advertised power step; rejects out-of-range watts (`Trainer.supported_power`). */
    fun supportedPower(range: IntArray, watts: Double): Int {
        val (minimum, maximum, step) = range.toList()
        if (!watts.isFinite() || watts < minimum || watts > maximum) {
            throw TrainerError("Target power must be between $minimum and $maximum W.")
        }
        val index = min(((maximum - minimum) / step).toDouble(), Math.rint((watts - minimum) / step)).toInt()
        return minimum + step * index
    }

    fun setPower(watts: Int): ByteArray =
        ByteBuffer.allocate(3).order(ByteOrder.LITTLE_ENDIAN).put(OP_SET_POWER.toByte()).putShort(watts.toShort()).array()

    /** Simulation parameters: wind 0, grade in 0.01 %, Crr 0.0040 and wind resistance 0.51 kg/m. */
    fun setGrade(fraction: Double): ByteArray {
        if (!fraction.isFinite() || fraction < -3.2768 || fraction > 3.2767) throw TrainerError("Grade outside FTMS representable range.")
        return simulation(Math.rint(fraction * 10_000).toInt(), 40, 51)
    }

    fun simulation(grade: Int, crr: Int, cw: Int): ByteArray =
        ByteBuffer.allocate(7).order(ByteOrder.LITTLE_ENDIAN)
            .put(OP_SET_SIMULATION.toByte()).putShort(0).putShort(grade.toShort()).put(crr.toByte()).put(cw.toByte()).array()

    /** The load to leave a trainer at when control ends: the lowest non-negative power, or a flat road. */
    fun neutral(mode: String?, range: IntArray?): ByteArray? = when (mode) {
        "erg" -> {
            val (minimum, maximum, step) = range!!.toList()
            val index = min((maximum - minimum) / step, ceil(maxOf(0, -minimum).toDouble() / step).toInt())
            setPower(minimum + index * step)
        }
        "sim" -> simulation(0, 0, 0)
        else -> null
    }
}
