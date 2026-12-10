package app.spinlock

import java.io.File
import java.nio.file.Files
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

/** config.json rules shared with the desktop app's `spinlock/config.py`. */
class SettingsTest {
    private val file = File(Files.createTempDirectory("settings").toFile(), Settings.FILE)

    @Test
    fun checksLikeTheDesktop() {
        assertEquals(72.346, Settings.check("rider_kg", " 72.3456 ")!!, 0.0)
        assertEquals(250.0, Settings.check("ftp", "250")!!, 0.0)
        assertNull(Settings.check("cda", ""))
        assertEquals("Rider weight needs a value.", assertThrows(IllegalArgumentException::class.java) { Settings.check("rider_kg", "") }.message)
        assertEquals("FTP must be a whole number from 1 to 32767 W.",
            assertThrows(IllegalArgumentException::class.java) { Settings.check("ftp", "250.5") }.message)
        assertEquals("CdA must be a number from 0.1 to 1 m².",
            assertThrows(IllegalArgumentException::class.java) { Settings.check("cda", "2") }.message)
        assertEquals("Bike weight must be a number.", assertThrows(IllegalArgumentException::class.java) { Settings.check("bike_kg", "x") }.message)
    }

    @Test
    fun estimatesCdaFromRiderWeight() {
        assertEquals(0.32, Settings.estimateCda(75.0), 1e-12)
        assertEquals(0.32, Settings().dragArea, 1e-12)
        assertEquals(0.3, Settings(cda = 0.3).dragArea, 0.0)
        assertEquals(83.0, Settings().mass, 0.0)
    }

    @Test
    fun savesAndLoadsKeepingUnknownKeys() {
        file.writeText("""{"rider_kg": 70, "theme": "dark"}""")
        assertEquals(70.0, Settings.load(file).riderKg, 0.0)
        Settings.save(file, Settings(riderKg = 68.5, ftp = 240))
        val data = JSONObject(file.readText())
        assertEquals("dark", data.getString("theme"))
        assertEquals(Settings(riderKg = 68.5, ftp = 240), Settings.load(file))
        assertEquals(true, data.isNull("cda"))
    }

    @Test
    fun aDamagedFileIsReportedAndCanBeReplaced() {
        file.writeText("{not json")
        assertThrows(IllegalArgumentException::class.java) { Settings.load(file) }
        file.writeText("""{"ftp": 0}""")
        assertThrows(IllegalArgumentException::class.java) { Settings.load(file) }
        Settings.save(file, Settings(ftp = 200))
        assertEquals(200, Settings.load(file).ftp)
    }

    @Test
    fun formatsLikePythonG() {
        assertEquals("75", Settings.g(75.0))
        assertEquals("0.325", Settings.g(0.325))
        assertEquals("32767", Settings.g(32767.0))
        assertEquals("0.1", Settings.g(0.1))
    }
}
