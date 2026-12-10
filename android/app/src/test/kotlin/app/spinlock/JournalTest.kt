package app.spinlock

import java.io.File
import java.nio.file.Files
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The `.spin` journal against one written by the desktop app's `spinlock/journal.py`. */
class JournalTest {
    private val dir: File = Files.createTempDirectory("journal").toFile()

    private fun python(): File {
        val file = File(dir, "python.spin")
        javaClass.getResourceAsStream("/python.spin")!!.use { input -> file.outputStream().use { input.copyTo(it) } }
        return file
    }

    private fun stats(elapsed: Double, distance: Double, gain: Double, speed: Double, watts: Double, cadence: Double, hr: Double) =
        DoubleArray(Engine.STATS) { Double.NaN }.apply {
            this[Engine.ELAPSED] = elapsed; this[Engine.DISTANCE] = distance; this[Engine.GAIN] = gain
            this[Engine.SPEED] = speed; this[Engine.WATTS] = watts; this[Engine.CADENCE] = cadence; this[Engine.HR] = hr
        }

    @Test
    fun readsTheDesktopJournalAndDropsATornTail() {
        val saved = Journal.read(python())
        assertEquals(3, saved.samples.size)
        assertEquals("kerber", saved.settings.getString("route"))
        assertEquals(42L, saved.settings.getLong("seed"))
        assertEquals("python.gpx", saved.gpx.name)
        assertEquals(480.0, saved.duration!!, 0.0)
        assertFalse(saved.finished)
        val last = saved.samples.last()
        assertEquals(7.25, last.wall, 0.0)
        assertEquals(12.346, last.distance, 0.0)
        assertEquals(140, last.watts)
        assertNull(last.hr)
        assertTrue(last.segment)
        assertNull(saved.samples[1].cadence)
        assertEquals(1.0, saved.samples[1].wall, 0.0)  // 1000.5 ms rounds half to even, as in Python
    }

    @Test
    fun writesTheSameRecordsAsTheDesktop() {
        val reference = python()
        val saved = Journal.read(reference)
        val header = JSONObject(saved.settings.toString()).put("gpx", "kotlin.gpx")
        val writer = JournalWriter.create(File(dir, "kotlin.spin"), header)
        writer.append(0.0, stats(0.0, 0.0, 0.0, 0.0, 120.0, 82.0, 105.0), false)
        writer.append(1.0005, stats(1.0, 4.5678, 0.25, 4.5, 131.0, Double.NaN, 106.0), false)
        writer.append(7.25, stats(2.5, 12.3456, 0.75, 6.25, 140.0, 85.0, Double.NaN), true)
        writer.close()
        val ours = Journal.read(writer.file)
        assertEquals(saved.start, ours.start)
        assertEquals(saved.settings.getJSONObject("workout").toString(), ours.settings.getJSONObject("workout").toString())
        val records = 3 * Journal.RECORD
        val expected = reference.readBytes().copyOfRange(saved.body.toInt(), saved.body.toInt() + records)
        val actual = writer.file.readBytes().copyOfRange(ours.body.toInt(), ours.body.toInt() + records)
        assertArrayEquals(expected, actual)
        assertEquals(ours.body + records, writer.file.length())
    }

    @Test
    fun resumingTruncatesTheTornTailBeforeAppending() {
        val file = python()
        val saved = Journal.read(file)
        val writer = JournalWriter.resume(saved)
        writer.append(9.0, stats(3.5, 20.0, 1.0, 7.0, 150.0, 86.0, 110.0), true)
        writer.close()
        val resumed = Journal.read(file)
        assertEquals(4, resumed.samples.size)
        assertEquals(20.0, resumed.samples.last().distance, 0.0)
        assertEquals(saved.body + 4 * Journal.RECORD, file.length())
    }

    @Test
    fun finishedOnceTheWorkoutIsDone() {
        val saved = Journal.read(python())
        val writer = JournalWriter.resume(saved)
        writer.append(500.0, stats(480.0, 3000.0, 10.0, 7.0, 150.0, 86.0, 110.0), false)
        writer.close()
        assertTrue(Journal.read(saved.file).finished)
    }
}
