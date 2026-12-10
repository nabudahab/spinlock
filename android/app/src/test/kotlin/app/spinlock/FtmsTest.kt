package app.spinlock

import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** The FTMS and heart-rate protocol, against the desktop's `tests/test_bluetooth.py` cases. */
class FtmsTest {
    private fun le(vararg shorts: Int): ByteArray {
        val b = ByteBuffer.allocate(shorts.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        for (s in shorts) b.putShort(s.toShort())
        return b.array()
    }

    private fun bytes(vararg values: Int) = ByteArray(values.size) { values[it].toByte() }

    @Test
    fun bikeOptionalFieldsSignedPowerAndHalfRpm() {
        val flags = (1..12).sumOf { 1 shl it }
        val packet = le(flags, 100, 101, 161, 162) + ByteArray(3) + le(2, -123, 45) + ByteArray(5) + bytes(142, 2) + ByteArray(4)
        assertEquals(mapOf("cadence" to 80.5, "power" to -123.0, "hr" to 142.0), Ftms.parseBikeData(packet))
    }

    @Test
    fun splitAndTruncatedRecords() {
        val packet = le(0x41, 201)
        assertEquals(mapOf("power" to 201.0), Ftms.parseBikeData(packet))
        assertThrows(IllegalArgumentException::class.java) { Ftms.parseBikeData(packet.copyOf(3)) }
        assertThrows(IllegalArgumentException::class.java) { Ftms.parseBikeData(bytes(0, 0)) }
        assertThrows(IllegalArgumentException::class.java) { Ftms.parseBikeData(bytes(0)) }
    }

    @Test
    fun speedCadencePowerAndHeartRate() {
        // flags 0x244: speed present, cadence, power, heart rate
        val packet = le(0x244, 0, 160, 178) + bytes(146)
        assertEquals(mapOf("cadence" to 80.0, "power" to 178.0, "hr" to 146.0), Ftms.parseBikeData(packet))
    }

    @Test
    fun heartRate8And16BitAndContact() {
        assertEquals(143, Ftms.parseHeartRate(bytes(0x00, 0x8f)))
        assertEquals(300, Ftms.parseHeartRate(bytes(0x01, 0x2c, 0x01)))
        assertNull(Ftms.parseHeartRate(bytes(0x04, 0x8f)))
        assertThrows(IllegalArgumentException::class.java) { Ftms.parseHeartRate(bytes(0x01, 0x2c)) }
        assertThrows(IllegalArgumentException::class.java) { Ftms.parseHeartRate(ByteArray(0)) }
    }

    @Test
    fun featuresAndPowerRange() {
        val features = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN).putInt(0).putInt((1 shl 3) or (1 shl 13)).array()
        val target = Ftms.targetFeatures(features)
        assertTrue(Ftms.canErg(target))
        assertTrue(Ftms.canSimulate(target))
        assertFalse(Ftms.canErg(Ftms.targetFeatures(ByteArray(8))))
        assertThrows(TrainerError::class.java) { Ftms.targetFeatures(ByteArray(7)) }
        val range = Ftms.powerRange(le(10, 500, 5))
        assertArrayEquals(intArrayOf(10, 500, 5), range)
        assertThrows(TrainerError::class.java) { Ftms.powerRange(le(500, 10, 5)) }
        assertThrows(TrainerError::class.java) { Ftms.powerRange(le(10, 500, 0)) }
    }

    @Test
    fun supportedPowerRoundsToTheAdvertisedStep() {
        val range = intArrayOf(10, 500, 5)
        assertEquals(120, Ftms.supportedPower(range, 121.5))
        assertEquals(125, Ftms.supportedPower(range, 124.0))
        assertEquals(500, Ftms.supportedPower(range, 500.0))
        assertEquals("Target power must be between 10 and 500 W.",
            assertThrows(TrainerError::class.java) { Ftms.supportedPower(range, 501.0) }.message)
        assertThrows(TrainerError::class.java) { Ftms.supportedPower(range, Double.NaN) }
    }

    @Test
    fun controlPointCommands() {
        assertArrayEquals(bytes(0x05, 150, 0), Ftms.setPower(150))
        val grade = ByteBuffer.allocate(7).order(ByteOrder.LITTLE_ENDIAN).put(0x11).putShort(0).putShort(-250).put(40).put(51).array()
        assertArrayEquals(grade, Ftms.setGrade(-0.025))
        assertThrows(TrainerError::class.java) { Ftms.setGrade(4.0) }
        // Ending control leaves the lowest non-negative power, or a flat road with no resistance.
        assertArrayEquals(Ftms.setPower(10), Ftms.neutral("erg", intArrayOf(10, 500, 5)))
        assertArrayEquals(Ftms.setPower(3), Ftms.neutral("erg", intArrayOf(-7, 500, 5)))
        assertArrayEquals(bytes(0x11, 0, 0, 0, 0, 0, 0), Ftms.neutral("sim", null))
        assertNull(Ftms.neutral(null, null))
    }
}
