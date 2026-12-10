package app.spinlock

import java.io.ByteArrayOutputStream
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** Workout files against the desktop app's `tests/test_workouts.py`. */
class WorkoutsTest {
    private class Expected(val label: String, val duration: Double, val start: Double?, val end: Double? = start, val flatRoad: Boolean = false)

    private fun assertSteps(expected: List<Expected>, workout: LoadedWorkout) {
        assertEquals(expected.size, workout.steps.size)
        for ((want, got) in expected.zip(workout.steps)) {
            assertEquals(want.label, got.label)
            assertEquals(want.duration, got.duration, 1e-9)
            if (want.start == null) assertNull(got.startWatts) else assertEquals(want.start, got.startWatts!!, 1e-9)
            if (want.end == null) assertNull(got.endWatts) else assertEquals(want.end, got.endWatts!!, 1e-9)
            assertEquals(want.flatRoad, got.flatRoad)
        }
    }

    private fun error(name: String, bytes: ByteArray, ftp: Int = 200): String =
        assertThrows(IllegalArgumentException::class.java) { Workouts.load(name, bytes, ftp) }.message!!

    // ---------------------------------------------------------------- ZWO

    private fun zwo(body: String, metadata: String = "") =
        "<workout_file><name>JOIN test</name><sportType>bike</sportType>$metadata<workout>$body</workout></workout_file>"
            .toByteArray()

    @Test
    fun zwoRampIntervalsRangeAndFreeRide() {
        val workout = Workouts.load("join.zwo", zwo("""
            <Warmup Duration="60" PowerLow="0.4" PowerHigh="0.8"/>
            <IntervalsT Repeat="2" OnDuration="30" OffDuration="15" OnPower="1.1" OffPower="0.5">
              <textevent timeoffset="0" message="Push"/>
            </IntervalsT>
            <!-- comments are not steps -->
            <SteadyState Duration="20" PowerLow="0.75" PowerHigh="0.85"/>
            <FreeRide Duration="20" FlatRoad="1"/>
            <Cooldown Duration="60" PowerLow="0.7" PowerHigh="0.3"/>
        """), 200)
        assertEquals("JOIN test", workout.name)
        assertSteps(listOf(
            Expected("Warmup", 60.0, 80.0, 160.0),
            Expected("Work", 30.0, 220.0), Expected("Recovery", 15.0, 100.0),
            Expected("Work", 30.0, 220.0), Expected("Recovery", 15.0, 100.0),
            Expected("Steady", 20.0, 160.0),
            Expected("Free ride", 20.0, null, flatRoad = true),
            Expected("Cooldown", 60.0, 140.0, 60.0),
        ), workout)
        assertEquals(250.0, workout.steps.sumOf { it.duration }, 0.0)
    }

    @Test
    fun zwoFreeRideTerrain() {
        val workout = Workouts.load("join.zwo", zwo("""
            <FreeRide Duration="20" FlatRoad="0"/>
            <FreeRide Duration="20"/>
            <FreeRide Duration="20" FlatRoad="1"/>
        """), 200)
        assertEquals(listOf(false, false, true), workout.steps.map { it.flatRoad })
        assertEquals("ZWO FlatRoad must be 0 or 1", error("join.zwo", zwo("""<FreeRide Duration="20" FlatRoad="2"/>""")))
    }

    @Test
    fun zwoFtpOverrideAndFtpCheck() {
        val workout = Workouts.load("join.zwo", zwo("""<SteadyState Duration="30" Power="1.25"/>""", "<ftpOverride>100</ftpOverride>"), 250)
        assertEquals(125.0, workout.steps[0].startWatts!!, 1e-9)
        val fallback = Workouts.load("join.zwo", zwo("""<SteadyState Duration="30" Power="1.0"/>""", "<ftpOverride/>"), 240)
        assertEquals(240.0, fallback.steps[0].startWatts!!, 1e-9)
        for (ftp in listOf(0, -1, 32768)) {
            assertEquals("FTP must be a positive number of watts", error("join.zwo", zwo("""<FreeRide Duration="20"/>"""), ftp))
        }
    }

    @Test
    fun badZwo() {
        for ((body, message) in listOf(
            """<SteadyState Duration="30" Zone="3"/>""" to "Missing PowerLow in ZWO SteadyState",
            """<SteadyState Duration="0" Power="1"/>""" to "Workout step duration must be positive and finite",
            """<SteadyState Duration="30" Power="nan"/>""" to "Power target out of range",
            """<SteadyState Duration="30" Power="-0.1"/>""" to "Power target out of range",
            """<SteadyState Duration="30" Power="1f"/>""" to "could not convert string to float: '1f'",
            """<Unknown Duration="30"/>""" to "Unsupported ZWO step: Unknown",
            """<IntervalsT Repeat="100000000" OnDuration="30" OffDuration="30" OnPower="1" OffPower="1"/>""" to
                "Workout has too many repeated steps",
            """<IntervalsT Repeat="0" OnDuration="30" OffDuration="30" OnPower="1" OffPower="1"/>""" to "Invalid workout repeat",
            "" to "Workout must contain between 1 and 10000 steps",
        )) {
            assertEquals(body, message, error("join.zwo", zwo(body)))
        }
        assertEquals("Only cycling workouts are supported",
            error("join.zwo", "<workout_file><sportType> Run </sportType><workout/></workout_file>".toByteArray()))
        assertEquals("Invalid ZWO workout", error("join.zwo", "<workout_file/>".toByteArray()))
        assertTrue(error("join.zwo", "<workout_file>".toByteArray()).startsWith("Invalid ZWO file: "))
        assertTrue(error("join.zwo", "<!DOCTYPE x [<!ENTITY a \"b\">]><workout_file/>".toByteArray()).startsWith("Invalid ZWO file: "))
        assertEquals("Workout must be 'intervals', a .fit file or a .zwo file", error("join.txt", zwo("")))
        assertEquals("Workout must be 'intervals', a .fit file or a .zwo file", error(".zwo", zwo("")))
    }

    @Test
    fun zwoNameFallsBackToTheFileStem() {
        val body = """<workout_file><workout><FreeRide Duration="20"/></workout></workout_file>""".toByteArray()
        assertEquals("my.ride", Workouts.load("my.ride.ZWO", body, 200).name)
    }

    // ---------------------------------------------------------------- FIT

    /** A FIT field value: base type, size in bytes, and a Long or String. */
    private class F(val baseType: Int, val size: Int, val value: Any)

    private fun enum(value: Long) = F(0x00, 1, value)
    private fun u16(value: Long) = F(0x84, 2, value)
    private fun u32(value: Long) = F(0x86, 4, value)
    private fun string(value: String) = F(0x07, value.toByteArray().size + 1, value)

    /** A tiny FIT encoder: one definition before every data message. */
    private class FitWriter(private val bigEndian: Boolean = false) {
        private val records = ByteArrayOutputStream()

        fun message(global: Int, fields: Map<Int, F>, local: Int = 0, timeOffset: Int? = null, developer: ByteArray? = null) {
            records.write(0x40 or (if (developer != null) 0x20 else 0) or local)
            records.write(0)
            records.write(if (bigEndian) 1 else 0)
            number(global.toLong(), 2)
            records.write(fields.size)
            for ((num, f) in fields) {
                records.write(num); records.write(f.size); records.write(f.baseType)
            }
            if (developer != null) {
                records.write(1); records.write(0); records.write(developer.size); records.write(0)
            }
            records.write(if (timeOffset != null) 0x80 or (local shl 5) or (timeOffset and 0x1F) else local)
            for (f in fields.values) {
                when (val v = f.value) {
                    is String -> records.write(v.toByteArray() + 0.toByte())
                    is Long -> number(v, f.size)
                }
            }
            developer?.let { records.write(it) }
        }

        private fun number(value: Long, size: Int) {
            for (i in 0 until size) {
                records.write((value shr (8 * if (bigEndian) size - 1 - i else i)).toInt() and 0xFF)
            }
        }

        fun bytes(headerSize: Int = 14): ByteArray {
            val data = records.toByteArray()
            val header = ByteArray(headerSize)
            header[0] = headerSize.toByte()
            header[1] = 0x20
            le(header, 2, 2132, 2)
            le(header, 4, data.size.toLong(), 4)
            ".FIT".toByteArray().copyInto(header, 8)
            if (headerSize == 14) le(header, 12, crc(header.copyOf(12)).toLong(), 2)
            val body = header + data
            return body + ByteArray(2).also { le(it, 0, crc(body).toLong(), 2) }
        }

        companion object {
            fun le(into: ByteArray, at: Int, value: Long, size: Int) {
                for (i in 0 until size) into[at + i] = (value shr (8 * i)).toByte()
            }

            /** Bitwise CRC-16/ARC, independent of the decoder's nibble table. */
            fun crc(bytes: ByteArray): Int {
                var crc = 0
                for (b in bytes) {
                    crc = crc xor (b.toInt() and 0xFF)
                    repeat(8) { crc = if (crc and 1 != 0) (crc ushr 1) xor 0xA001 else crc ushr 1 }
                }
                return crc
            }
        }
    }

    private fun fit(
        steps: List<Map<Int, F>>,
        sport: Long = CYCLING,
        fileType: Long = WORKOUT,
        name: String? = "JOIN FIT test",
        validSteps: Int = steps.size,
        writer: FitWriter = FitWriter(),
        headerSize: Int = 14,
        timeOffset: Int? = null,
        developer: ByteArray? = null,
    ): ByteArray {
        writer.message(0, mapOf(0 to enum(fileType)))
        writer.message(26, buildMap {
            put(4, enum(sport))
            name?.let { put(8, string(it)) }
            put(6, u16(validSteps.toLong()))
        })
        for ((index, step) in steps.withIndex()) {
            writer.message(27, mapOf(254 to u16(index.toLong())) + step, local = 1, timeOffset = timeOffset, developer = developer)
        }
        return writer.bytes(headerSize)
    }

    private fun load(bytes: ByteArray) = Workouts.load("join.fit", bytes, 200)
    private fun fitError(bytes: ByteArray) = error("join.fit", bytes)

    // Raw uint32 duration_value is milliseconds. Absolute watts have +1000.
    private val warmup = mapOf(1 to enum(TIME), 2 to u32(60000), 3 to enum(POWER), 4 to u32(0),
        5 to u32(1050), 6 to u32(1150), 7 to enum(WARMUP))
    private val work = warmup + mapOf(2 to u32(20000), 5 to u32(110), 6 to u32(120), 7 to enum(ACTIVE))
    private val recovery = warmup + mapOf(2 to u32(10000), 5 to u32(55), 6 to u32(55), 7 to enum(RECOVERY))
    private val repeatStep = mapOf(1 to enum(REPEAT), 2 to u32(1), 3 to enum(OPEN), 4 to u32(3))
    private val free = mapOf(1 to enum(TIME), 2 to u32(40000), 3 to enum(OPEN))
    private val expected = listOf(
        Expected("Warmup", 60.0, 100.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Free ride", 40.0, null),
    )

    @Test
    fun fitAbsoluteRelativeRepeatFreeRide() {
        val workout = load(fit(listOf(warmup, work, recovery, repeatStep, free)))
        assertEquals("JOIN FIT test", workout.name)
        assertSteps(expected, workout)
        assertEquals(190.0, workout.steps.sumOf { it.duration }, 0.0)
    }

    @Test
    fun fitBigEndianCompressedTimestampsDeveloperFieldsAndShortHeader() {
        val writer = FitWriter(bigEndian = true)
        writer.message(20, mapOf(253 to u32(1000), 7 to u16(250)), local = 2, developer = byteArrayOf(1, 2, 3))  // a record to skip
        val bytes = fit(listOf(warmup, work, recovery, repeatStep, free), writer = writer, headerSize = 12,
            timeOffset = 5, developer = byteArrayOf(9, 9))
        assertSteps(expected, load(bytes))
    }

    @Test
    fun fitStepNamesAndFallbacks() {
        val named = free + mapOf(3 to enum(POWER), 5 to u32(100), 6 to u32(100), 0 to string("Sprint"))
        val unnamed = free + mapOf(3 to enum(POWER), 5 to u32(100), 6 to u32(100), 7 to enum(99))
        val workout = Workouts.load("my ride.FIT", fit(listOf(named, unnamed), name = null), 250)
        assertEquals("my ride", workout.name)
        assertSteps(listOf(Expected("Sprint", 40.0, 250.0), Expected("99", 40.0, 250.0)), workout)
    }

    @Test
    fun fitHeartRateGuidanceWithoutErg() {
        val base = mapOf(1 to enum(TIME), 2 to u32(30000), 3 to enum(HEART_RATE), 4 to u32(0))
        val workout = load(fit(listOf(
            base + mapOf(5 to u32(235), 6 to u32(250)),
            base + mapOf(5 to u32(75), 6 to u32(85)),
            base + mapOf(4 to u32(3)),
            base + mapOf(5 to u32(240), 6 to u32(240)),
        )))
        assertSteps(listOf(
            Expected("Steady / HR 135-150 bpm", 30.0, null),
            Expected("Steady / HR 75-85 % HRmax", 30.0, null),
            Expected("Steady / HR zone 3", 30.0, null),
            Expected("Steady / HR 140 bpm", 30.0, null),
        ), workout)
    }

    @Test
    fun fitRejectsInvalidHeartRateTargets() {
        val base = mapOf(1 to enum(TIME), 2 to u32(30000), 3 to enum(HEART_RATE), 4 to u32(0))
        for ((step, message) in listOf(
            base to "FIT heart-rate target needs a valid range",
            base + mapOf(5 to u32(80), 6 to u32(250)) to "Mixed FIT heart-rate %HRmax and BPM range",
            base + mapOf(5 to u32(250), 6 to u32(240)) to "FIT heart-rate target needs a valid range",
            base + mapOf(4 to u32(3), 5 to u32(80), 6 to u32(90)) to "FIT heart-rate zone conflicts with custom range",
            base + mapOf(4 to u32(3), 19 to enum(POWER)) to "Unsupported FIT secondary target: power",
        )) {
            assertEquals(message, fitError(fit(listOf(step))))
        }
    }

    @Test
    fun fitRejectsBadTargetDurationAndFile() {
        val base = mapOf(1 to enum(TIME), 2 to u32(30000), 3 to enum(POWER), 4 to u32(3))
        for ((step, message) in listOf(
            base to "FIT power-zone target needs an explicit power range",
            base + mapOf(4 to u32(0), 5 to u32(0xFFFFFFFF), 6 to u32(100)) to "FIT power-zone target needs an explicit power range",
            base + mapOf(3 to enum(SPEED)) to "Unsupported FIT target: speed",
            base + mapOf(1 to enum(DISTANCE)) to "Unsupported FIT duration: distance",
            base + mapOf(1 to enum(99)) to "Unsupported FIT duration: 99",
            base + mapOf(1 to enum(REPEAT)) to "Invalid FIT repeat",
            base + mapOf(2 to u32(0xFFFFFFFF)) to "FIT step missing duration",
            base + mapOf(2 to u32(0), 4 to u32(0), 5 to u32(100), 6 to u32(100)) to "Workout step duration must be positive and finite",
        )) {
            assertEquals(message, fitError(fit(listOf(step))))
        }
        assertEquals("FIT file is not a single workout", fitError(fit(listOf(free), fileType = 4)))
        assertEquals("Only cycling FIT workouts are supported", fitError(fit(listOf(free), sport = 1)))
        assertEquals("FIT workout step count does not match", fitError(fit(listOf(free), validSteps = 2)))
        assertEquals("Workout must contain between 1 and 10000 steps", fitError(fit(emptyList())))

        val good = fit(listOf(free))
        assertTrue(fitError(good.copyOf(good.size - 1)).startsWith("Invalid FIT file: "))
        val corrupt = good.copyOf().also { it[20] = (it[20] + 1).toByte() }
        assertTrue(fitError(corrupt).startsWith("Invalid FIT file: "))
        val badHeader = good.copyOf().also { it[2] = (it[2] + 1).toByte() }  // profile version, under the header CRC
        assertTrue(fitError(badHeader).startsWith("Invalid FIT file: "))
        assertTrue(fitError(byteArrayOf()).startsWith("Invalid FIT file: "))
    }

    private companion object {
        const val WORKOUT = 5L  // file
        const val CYCLING = 2L  // sport
        const val TIME = 0L; const val DISTANCE = 1L; const val REPEAT = 6L  // wkt_step_duration
        const val SPEED = 0L; const val HEART_RATE = 1L; const val OPEN = 2L; const val POWER = 4L  // wkt_step_target
        const val ACTIVE = 0L; const val WARMUP = 2L; const val RECOVERY = 4L  // intensity
    }
}
