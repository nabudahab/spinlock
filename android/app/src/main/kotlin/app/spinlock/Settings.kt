package app.spinlock

import java.io.File
import java.math.BigDecimal
import java.math.MathContext
import kotlin.math.pow
import kotlin.math.roundToLong
import org.json.JSONException
import org.json.JSONObject

/**
 * Rider settings in config.json, the same keys and limits as the desktop app's `spinlock/config.py`,
 * so the file can move between them. Kept in the app's private files folder.
 */
data class Settings(
    val riderKg: Double = 75.0,
    val bikeKg: Double = 8.0,
    val ftp: Int? = null,     // watts; null rides demo workouts at 200 W
    val cda: Double? = null,  // m²; null estimates it from rider weight
) {
    val mass get() = riderKg + bikeKg
    val dragArea get() = cda ?: estimateCda(riderKg)

    operator fun get(key: String): Double? = when (key) {
        "rider_kg" -> riderKg
        "bike_kg" -> bikeKg
        "ftp" -> ftp?.toDouble()
        "cda" -> cda
        else -> error("unknown setting $key")
    }

    fun with(key: String, value: Double?): Settings = when (key) {
        "rider_kg" -> copy(riderKg = value!!)
        "bike_kg" -> copy(bikeKg = value!!)
        "ftp" -> copy(ftp = value?.toInt())
        "cda" -> copy(cda = value)
        else -> error("unknown setting $key")
    }

    class Field(val label: String, val unit: String, val low: Double, val high: Double, val whole: Boolean, val optional: Boolean)

    companion object {
        const val FILE = "config.json"
        const val FALLBACK_CDA = 0.32
        const val MAX_WATTS = 32767.0

        val FIELDS = linkedMapOf(
            "rider_kg" to Field("Rider weight", "kg", 25.0, 250.0, whole = false, optional = false),
            "bike_kg" to Field("Bike weight", "kg", 3.0, 40.0, whole = false, optional = false),
            "ftp" to Field("FTP", "W", 1.0, MAX_WATTS, whole = true, optional = true),
            "cda" to Field("CdA", "m²", 0.1, 1.0, whole = false, optional = true),
        )

        private fun frontalArea(riderKg: Double) = 0.0293 * 1.75.pow(0.725) * riderKg.pow(0.425) + 0.0604

        /** A rough hoods-position CdA in m² that grows with rider mass (0.32 at 75 kg). */
        fun estimateCda(riderKg: Double) = FALLBACK_CDA * frontalArea(riderKg) / frontalArea(75.0)

        /** Validates one setting typed as text. Returns null for an empty optional field. */
        fun check(key: String, text: String): Double? {
            val f = FIELDS.getValue(key)
            if (text.isBlank()) {
                if (f.optional) return null
                throw IllegalArgumentException("${f.label} needs a value.")
            }
            val number = text.trim().toDoubleOrNull() ?: throw IllegalArgumentException("${f.label} must be a number.")
            if (!number.isFinite() || number < f.low || number > f.high || (f.whole && number != Math.floor(number))) {
                val kind = if (f.whole) "a whole number" else "a number"
                throw IllegalArgumentException("${f.label} must be $kind from ${g(f.low)} to ${g(f.high)} ${f.unit}.")
            }
            return if (f.whole) number else (number * 1000).roundToLong() / 1000.0
        }

        /** Python's `{value:g}`: six significant digits without trailing zeros. */
        fun g(value: Double): String =
            BigDecimal(value).round(MathContext(6)).stripTrailingZeros().toPlainString()

        private fun raw(file: File): JSONObject {
            if (!file.exists()) return JSONObject()
            return try {
                JSONObject(file.readText())
            } catch (e: JSONException) {
                throw IllegalArgumentException("Cannot read settings $file: ${e.message}. Saving a setting replaces the file.")
            }
        }

        /** Reads [file]. Missing keys take their defaults; a bad value or file throws IllegalArgumentException. */
        fun load(file: File): Settings {
            val data = raw(file)
            var settings = Settings()
            for (key in FIELDS.keys) {
                if (!data.has(key)) continue
                val value = if (data.isNull(key)) "" else data.get(key).toString()
                val checked = try {
                    check(key, value)
                } catch (e: IllegalArgumentException) {
                    throw IllegalArgumentException("${e.message} Saving a setting replaces the file.")
                }
                settings = settings.with(key, checked)
            }
            return settings
        }

        /** Writes [settings] atomically, keeping keys this version does not know about. */
        fun save(file: File, settings: Settings) {
            val data = try { raw(file) } catch (e: IllegalArgumentException) { JSONObject() }
            data.put("rider_kg", settings.riderKg)
            data.put("bike_kg", settings.bikeKg)
            data.put("ftp", settings.ftp ?: JSONObject.NULL)
            data.put("cda", settings.cda ?: JSONObject.NULL)
            file.parentFile?.mkdirs()
            val temporary = File(file.path + ".tmp")
            temporary.writeText(data.toString(2) + "\n")
            if (!temporary.renameTo(file)) throw java.io.IOException("Could not replace $file")
        }
    }
}
