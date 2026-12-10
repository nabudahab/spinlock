package app.spinlock

import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.StringReader
import java.math.BigInteger
import javax.xml.XMLConstants
import javax.xml.parsers.DocumentBuilderFactory
import javax.xml.parsers.ParserConfigurationException
import org.w3c.dom.Element
import org.w3c.dom.Text
import org.xml.sax.ErrorHandler
import org.xml.sax.InputSource
import org.xml.sax.SAXException
import org.xml.sax.SAXParseException

/** One timed piece of a workout; a null power target means free ride (no ERG). */
class WorkoutStep(
    val label: String,
    val duration: Double,
    val startWatts: Double?,
    val endWatts: Double?,
    val flatRoad: Boolean = false,
) {
    init {
        require(duration.isFinite() && duration > 0) { "Workout step duration must be positive and finite" }
        require((startWatts == null) == (endWatts == null)) { "Incomplete power target" }
        for (value in listOf(startWatts, endWatts)) {
            require(value == null || (0.0 <= value && value <= Workouts.MAX_WATTS)) { "Power target out of range" }
        }
    }

    override fun toString() = "WorkoutStep($label, $duration s, $startWatts..$endWatts W, flatRoad=$flatRoad)"
}

class LoadedWorkout(val name: String, val steps: List<WorkoutStep>) {
    init {
        require(steps.isNotEmpty() && steps.size <= Workouts.MAX_STEPS) { "Workout must contain between 1 and 10000 steps" }
    }
}

/**
 * FIT and ZWO workout files, the same rules and messages as the desktop app's `spinlock/workouts.py`.
 * The FIT decoder is a minimal hand-written one covering what garmin-fit-sdk gives the desktop app.
 */
object Workouts {
    const val MAX_STEPS = 10000
    const val MAX_WATTS = 32767  // FTMS target power is signed 16-bit.

    /** [name] is the file's display name (e.g. "join.fit"): its suffix picks the format and its stem is the fallback name. */
    fun load(name: String, bytes: ByteArray, ftp: Int): LoadedWorkout {
        require(ftp in 1..MAX_WATTS) { "FTP must be a positive number of watts" }
        // pathlib's suffix/stem: a leading dot or a trailing dot is not a suffix.
        val base = name.substringAfterLast('/')
        val dot = base.lastIndexOf('.')
        val hasSuffix = dot > 0 && dot < base.length - 1
        val stem = if (hasSuffix) base.substring(0, dot) else base
        return when (if (hasSuffix) base.substring(dot).lowercase() else "") {
            ".zwo" -> zwo(stem, bytes, ftp)
            ".fit" -> fit(stem, bytes, ftp)
            else -> throw IllegalArgumentException("Workout must be 'intervals', a .fit file or a .zwo file")
        }
    }

    private fun constant(label: String, duration: Double, power: Double?) = WorkoutStep(label, duration, power, power)

    private fun rangeTarget(low: Double, high: Double): Double {
        require(0.0 <= low && low <= high && high <= MAX_WATTS) { "Invalid power range" }
        return (low + high) / 2
    }

    private fun repeatBlock(steps: MutableList<WorkoutStep>, block: List<WorkoutStep>, count: BigInteger) {
        require(block.isNotEmpty() && count >= BigInteger.ONE) { "Invalid workout repeat" }
        require(BigInteger.valueOf(steps.size.toLong()) + BigInteger.valueOf(block.size.toLong()) * count <=
            BigInteger.valueOf(MAX_STEPS.toLong())) { "Workout has too many repeated steps" }
        val copy = block.toList()  // block may be a view of steps
        repeat(count.toInt()) { steps.addAll(copy) }
    }

    // ---------------------------------------------------------------- Python number parsing

    private const val DIGITS = "[0-9](?:_?[0-9])*"
    private val FLOAT = Regex("[+-]?(?:$DIGITS(?:\\.(?:$DIGITS)?)?|\\.$DIGITS)(?:[eE][+-]?$DIGITS)?")
    private val SPECIAL = Regex("([+-]?)(inf|infinity|nan)", RegexOption.IGNORE_CASE)
    private val INT = Regex("[+-]?$DIGITS")

    /** Python's float(str): no hex, no Java "1f"/"1d" suffixes. */
    internal fun pyFloat(text: String): Double {
        val s = text.trim()
        if (FLOAT.matches(s)) return s.replace("_", "").toDouble()
        SPECIAL.matchEntire(s)?.let { m ->
            if (m.groupValues[2].equals("nan", ignoreCase = true)) return Double.NaN
            return if (m.groupValues[1] == "-") Double.NEGATIVE_INFINITY else Double.POSITIVE_INFINITY
        }
        throw IllegalArgumentException("could not convert string to float: '$text'")
    }

    /** Python's int(str), unbounded. */
    internal fun pyInt(text: String): BigInteger {
        val s = text.trim()
        if (INT.matches(s)) return BigInteger(s.replace("_", ""))
        throw IllegalArgumentException("invalid literal for int() with base 10: '$text'")
    }

    // ---------------------------------------------------------------- ZWO

    private class MissingKey(val key: String) : Exception()

    private fun zwo(stem: String, bytes: ByteArray, ftpWatts: Int): LoadedWorkout {
        val root = parseXml(bytes)
        if (root.tag != "workout_file" || root.elements().count { it.tag == "workout" } != 1) {
            throw IllegalArgumentException("Invalid ZWO workout")
        }
        require((root.findText("sportType") ?: "bike").trim().lowercase() in setOf("bike", "cycling")) {
            "Only cycling workouts are supported"
        }
        require((root.findText("durationType") ?: "time").trim().lowercase() == "time") {
            "Only time-based workouts are supported"
        }
        require(root.find("ftpFemaleOverride") == null && root.find("ftpMaleOverride") == null) {
            "Gender-specific ZWO FTP overrides are not supported"
        }
        val override = (root.findText("ftpOverride") ?: "").trim()
        val ftp = if (override.isNotEmpty()) pyFloat(override) else ftpWatts.toDouble()
        require(ftp.isFinite() && ftp > 0) { "Invalid ZWO FTP" }

        val steps = ArrayList<WorkoutStep>()
        for (element in root.find("workout")!!.elements()) {
            val attrs = element.attrs()
            val tag = element.tag.lowercase()
            fun need(key: String) = attrs[key] ?: throw MissingKey(key)
            fun power(key: String) = pyFloat(need(key)) * ftp
            fun target(key: String, low: String, high: String) =
                if (key in attrs) power(key) else rangeTarget(power(low), power(high))

            if (tag == "textevent" || tag == "textnotification") continue
            try {
                when (tag) {
                    "intervalst" -> {
                        val block = listOf(
                            constant("Work", pyFloat(need("OnDuration")), target("OnPower", "PowerOnLow", "PowerOnHigh")),
                            constant("Recovery", pyFloat(need("OffDuration")), target("OffPower", "PowerOffLow", "PowerOffHigh")),
                        )
                        repeatBlock(steps, block, pyInt(need("Repeat")))
                    }
                    "warmup", "cooldown", "ramp" -> {
                        // In ZWO PowerLow is the starting power, even for descending ramps.
                        val start = if ("PowerLow" in attrs) power("PowerLow") else power("Power")
                        val end = if ("PowerHigh" in attrs) power("PowerHigh") else power("Power")
                        steps.add(WorkoutStep(element.tag, pyFloat(need("Duration")), start, end))
                    }
                    "steadystate", "solidstate" ->
                        steps.add(constant("Steady", pyFloat(need("Duration")), target("Power", "PowerLow", "PowerHigh")))
                    "freeride", "maxeffort" -> {
                        val flatRoad = attrs["FlatRoad"] ?: "0"
                        require(flatRoad == "0" || flatRoad == "1") { "ZWO FlatRoad must be 0 or 1" }
                        steps.add(WorkoutStep("Free ride", pyFloat(need("Duration")), null, null, flatRoad == "1"))
                    }
                    else -> throw IllegalArgumentException("Unsupported ZWO step: ${element.tag}")
                }
            } catch (e: MissingKey) {
                throw IllegalArgumentException("Missing ${e.key} in ZWO ${element.tag}")
            }
        }
        return LoadedWorkout(root.findText("name")?.takeIf { it.isNotEmpty() } ?: stem, steps)
    }

    private val DOCTYPE = listOf(Charsets.UTF_8, Charsets.UTF_16LE, Charsets.UTF_16BE).map { "<!DOCTYPE".toByteArray(it) }

    private fun ByteArray.contains(pattern: ByteArray) =
        (0..size - pattern.size).any { i -> pattern.indices.all { this[i + it] == pattern[it] } }

    private fun parseXml(bytes: ByteArray): Element {
        // No DTDs at all, so no entity expansion or external fetches. Android's parser ignores most
        // of the features below, hence the byte check first.
        if (DOCTYPE.any { bytes.contains(it) }) throw IllegalArgumentException("Invalid ZWO file: DOCTYPE is not allowed")
        val factory = DocumentBuilderFactory.newInstance().apply {
            isNamespaceAware = true
            isCoalescing = true
            isIgnoringComments = true
        }
        for ((feature, on) in listOf(
            "http://apache.org/xml/features/disallow-doctype-decl" to true,
            XMLConstants.FEATURE_SECURE_PROCESSING to true,
            "http://xml.org/sax/features/external-general-entities" to false,
            "http://xml.org/sax/features/external-parameter-entities" to false,
            "http://apache.org/xml/features/nonvalidating/load-external-dtd" to false,
        )) {
            try {
                factory.setFeature(feature, on)
            } catch (e: ParserConfigurationException) {
                // unsupported here
            } catch (e: RuntimeException) {
                // unsupported here
            }
        }
        try {
            val builder = factory.newDocumentBuilder()
            builder.setEntityResolver { _, _ -> InputSource(StringReader("")) }
            builder.setErrorHandler(object : ErrorHandler {
                override fun warning(e: SAXParseException) {}
                override fun error(e: SAXParseException) { throw e }
                override fun fatalError(e: SAXParseException) { throw e }
            })
            return builder.parse(ByteArrayInputStream(bytes)).documentElement
                ?: throw IllegalArgumentException("Invalid ZWO file: no root element")
        } catch (e: SAXException) {
            throw IllegalArgumentException("Invalid ZWO file: ${e.message}", e)
        } catch (e: IOException) {
            throw IllegalArgumentException("Invalid ZWO file: ${e.message}", e)
        } catch (e: ParserConfigurationException) {
            throw IllegalArgumentException("Invalid ZWO file: ${e.message}", e)
        }
    }

    // ElementTree's view of the DOM: "{uri}local" tags, text before the first child, no xmlns attributes.
    private val Element.tag: String
        get() = localName?.let { local -> namespaceURI?.let { "{$it}$local" } ?: local } ?: tagName

    private fun Element.elements(): List<Element> =
        (0 until childNodes.length).map { childNodes.item(it) }.filterIsInstance<Element>()

    private fun Element.find(tag: String) = elements().firstOrNull { it.tag == tag }

    private fun Element.findText(tag: String): String? = find(tag)?.let { element ->
        buildString {
            for (i in 0 until element.childNodes.length) {
                when (val node = element.childNodes.item(i)) {
                    is Element -> break
                    is Text -> append(node.data)  // CDATA sections are Text too
                }
            }
        }
    }

    private fun Element.attrs(): Map<String, String> = buildMap {
        for (i in 0 until attributes.length) {
            val attr = attributes.item(i)
            if (attr.namespaceURI == XMLConstants.XMLNS_ATTRIBUTE_NS_URI) continue
            val local = attr.localName ?: attr.nodeName
            put(attr.namespaceURI?.let { "{$it}$local" } ?: local, attr.nodeValue)
        }
    }

    // ---------------------------------------------------------------- FIT

    // Profile enum names, so messages read like garmin-fit-sdk's string values.
    private val DURATION_TYPES = listOf(
        "time", "distance", "hr_less_than", "hr_greater_than", "calories", "open", "repeat_until_steps_cmplt",
        "repeat_until_time", "repeat_until_distance", "repeat_until_calories", "repeat_until_hr_less_than",
        "repeat_until_hr_greater_than", "repeat_until_power_less_than", "repeat_until_power_greater_than",
        "power_less_than", "power_greater_than", "training_peaks_tss", "repeat_until_power_last_lap_less_than",
        "repeat_until_max_power_last_lap_less_than", "power_3s_less_than", "power_10s_less_than",
        "power_30s_less_than", "power_3s_greater_than", "power_10s_greater_than", "power_30s_greater_than",
        "power_lap_less_than", "power_lap_greater_than", "repeat_until_training_peaks_tss", "repetition_time", "reps",
        null, "time_only",
    )
    private val TARGET_TYPES = listOf(
        "speed", "heart_rate", "open", "cadence", "power", "grade", "resistance", "power_3s", "power_10s",
        "power_30s", "power_lap", "swim_stroke", "speed_lap", "heart_rate_lap",
    )
    private val INTENSITIES = listOf("active", "rest", "warmup", "cooldown", "recovery", "interval", "other")

    private const val FILE_ID = 0
    private const val WORKOUT = 26
    private const val WORKOUT_STEP = 27
    private const val TIME = 0L
    private const val REPEAT_UNTIL_STEPS_CMPLT = 6L
    private const val HEART_RATE = 1L
    private const val POWER = 4L

    /** The SDK's value for an enum field: its profile name, or the number when the profile has none. */
    private fun enumValue(value: Any?, names: List<String?>): Any? =
        if (value is Long && value >= 0 && value < names.size) names[value.toInt()] ?: value else value

    private fun pyStr(value: Any?): String = when (value) {
        null -> "None"
        is List<*> -> value.joinToString(", ", "[", "]") { if (it is String) "'$it'" else pyStr(it) }
        else -> value.toString()
    }

    private fun truthy(value: Any?) = when (value) {
        null -> false
        is String -> value.isNotEmpty()
        is Long -> value != 0L
        is Double -> value != 0.0
        is List<*> -> value.isNotEmpty()
        else -> true
    }

    private fun heartRateLabel(step: Map<Int, Any>): String {
        // FIT reserves 0–100 for %HRmax and offsets absolute BPM by 100.
        val zone = step[4] as? Long ?: 0L  // target_hr_zone
        var low = step[5] as? Long  // custom_target_heart_rate_low
        var high = step[6] as? Long
        if (zone > 0) {
            require((low == null || low == 0L) && (high == null || high == 0L)) { "FIT heart-rate zone conflicts with custom range" }
            return "HR zone $zone"
        }
        if (low == null || high == null || !(0 <= low && low <= high)) {
            throw IllegalArgumentException("FIT heart-rate target needs a valid range")
        }
        require(!(low <= 100 && 100 < high)) { "Mixed FIT heart-rate %HRmax and BPM range" }
        val unit: String
        if (high <= 100) {
            unit = "% HRmax"
        } else {
            low -= 100
            high -= 100
            unit = "bpm"
        }
        require(!(high == 0L || (unit == "bpm" && high > 255))) { "Invalid FIT heart-rate target" }
        return "HR ${if (low == high) "$low" else "$low-$high"} $unit"
    }

    private fun fit(stem: String, bytes: ByteArray, ftp: Int): LoadedWorkout {
        val messages = try {
            FitDecoder(bytes).read()
        } catch (e: FitError) {
            throw IllegalArgumentException("Invalid FIT file: ${e.message}")
        }
        val files = messages[FILE_ID].orEmpty()
        val workouts = messages[WORKOUT].orEmpty()
        var raw: List<Map<Int, Any>> = messages[WORKOUT_STEP].orEmpty()
        if (files.size != 1 || files[0][0] != 5L || workouts.size != 1) {  // file_id.type == workout
            throw IllegalArgumentException("FIT file is not a single workout")
        }
        val workout = workouts[0]
        require(workout[4] == 2L) { "Only cycling FIT workouts are supported" }  // sport == cycling
        require(workout[6] == raw.size.toLong()) { "FIT workout step count does not match" }  // num_valid_steps
        require(raw.size <= MAX_STEPS) { "Too many FIT workout steps" }
        raw = raw.sortedBy { it[254] as? Long ?: -1L }  // message_index
        require(raw.indices.all { raw[it][254] == it.toLong() }) { "Invalid FIT workout step indices" }

        // https://developer.garmin.com/fit/cookbook/encoding-workout-files/
        // FIT custom targets reserve 0–1000 for %FTP; larger values encode watts + 1000.
        fun watts(value: Long): Double = if (value > 1000) (value - 1000).toDouble() else ftp * value / 100.0

        val steps = ArrayList<WorkoutStep>()
        val starts = ArrayList<Int>()
        for ((index, step) in raw.withIndex()) {
            starts.add(steps.size)
            val durationRaw = step[1]
            val targetRaw = step[3]
            val durationType = enumValue(durationRaw, DURATION_TYPES)
            val target = enumValue(targetRaw, TARGET_TYPES)
            if (durationRaw == REPEAT_UNTIL_STEPS_CMPLT) {
                val start = step[2] as? Long  // duration_step
                val count = step[4] as? Long  // repeat_steps
                if (start == null || !(0 <= start && start < index) || count == null || count < 1) {
                    throw IllegalArgumentException("Invalid FIT repeat")
                }
                if (count > 1) repeatBlock(steps, steps.subList(starts[start.toInt()], steps.size), BigInteger.valueOf(count - 1))
                continue
            }
            require(durationRaw == TIME) { "Unsupported FIT duration: ${pyStr(durationType)}" }
            val duration = (step[2] as? Long)?.let { it / 1000.0 }  // duration_time, scale 1000
                ?: throw IllegalArgumentException("FIT step missing duration")
            val label = step[0]?.takeIf { truthy(it) }?.let { pyStr(it) }
                ?: step[7]?.let { capitalize(pyStr(enumValue(it, INTENSITIES))) }
                ?: "Steady"
            val secondary = enumValue(step[19], TARGET_TYPES)
            require(secondary == null || secondary == "open" || secondary == "cadence") {
                "Unsupported FIT secondary target: ${pyStr(secondary)}"
            }
            when (targetRaw) {
                2L -> steps.add(constant("Free ride", duration, null))  // open
                HEART_RATE -> steps.add(constant("$label / ${heartRateLabel(step)}", duration, null))
                POWER -> {
                    val zone = step[4]  // target_power_zone
                    val low = step[5] as? Long  // custom_target_power_low
                    val high = step[6] as? Long
                    if (truthy(zone) || low == null || high == null) {
                        throw IllegalArgumentException("FIT power-zone target needs an explicit power range")
                    }
                    steps.add(constant(label, duration, rangeTarget(watts(low), watts(high))))
                }
                else -> throw IllegalArgumentException("Unsupported FIT target: ${pyStr(target)}")
            }
        }
        val name = workout[8]?.takeIf { truthy(it) }?.let { pyStr(it) } ?: stem  // wkt_name
        return LoadedWorkout(name, steps)
    }

    /** Python's str.capitalize(). */
    private fun capitalize(s: String) = if (s.isEmpty()) s else s.substring(0, 1).uppercase() + s.substring(1).lowercase()

    private class FitError(message: String) : Exception(message)

    private class Definition(val global: Int, val bigEndian: Boolean, val fields: List<IntArray>, val developerBytes: Int)

    /**
     * Minimal FIT reader: header and file CRCs, definition and data messages (normal and compressed-timestamp
     * headers), developer fields skipped. Keeps file_id, workout and workout_step messages as field number →
     * value, where invalid values are absent like in garmin-fit-sdk. Values are Long, Double, String or a List
     * of them for array fields.
     */
    private class FitDecoder(private val data: ByteArray) {
        private val messages = HashMap<Int, MutableList<Map<Int, Any>>>()

        fun read(): Map<Int, List<Map<Int, Any>>> {
            var pos = 0
            do {  // FIT files may be chained
                pos = readFile(pos)
            } while (pos < data.size)
            return messages
        }

        private fun u8(at: Int) = data[at].toInt() and 0xFF
        private fun u16le(at: Int) = u8(at) or (u8(at + 1) shl 8)

        private fun readFile(start: Int): Int {
            if (data.size - start < 12) throw FitError("file is too short for a FIT header")
            val headerSize = u8(start)
            if (headerSize != 12 && headerSize != 14) throw FitError("invalid header size $headerSize")
            if (data.size - start < headerSize + 2) throw FitError("file is too short for a FIT header")
            if (String(data, start + 8, 4, Charsets.ISO_8859_1) != ".FIT") throw FitError("missing .FIT signature")
            val dataSize = (u16le(start + 4).toLong() or (u16le(start + 6).toLong() shl 16))
            val endLong = start.toLong() + headerSize + dataSize
            if (endLong + 2 > data.size) throw FitError("file is shorter than its header says")
            val end = endLong.toInt()
            if (headerSize == 14) {
                val headerCrc = u16le(start + 12)
                if (headerCrc != 0 && headerCrc != crc(data, start, start + 12)) throw FitError("header CRC mismatch")
            }
            if (crc(data, start, end) != u16le(end)) throw FitError("file CRC mismatch")
            readRecords(start + headerSize, end)
            return end + 2
        }

        private fun readRecords(start: Int, end: Int) {
            val definitions = arrayOfNulls<Definition>(16)
            var pos = start
            fun need(count: Int) {
                if (end - pos < count) throw FitError("record runs past the end of the data")
            }
            while (pos < end) {
                val header = u8(pos++)
                val local: Int
                when {
                    header and 0x80 != 0 -> local = (header shr 5) and 0x03  // compressed timestamp
                    header and 0x40 != 0 -> {  // definition
                        need(5)
                        val arch = u8(pos + 1)
                        if (arch > 1) throw FitError("invalid architecture $arch")
                        val bigEndian = arch == 1
                        val global = if (bigEndian) (u8(pos + 2) shl 8) or u8(pos + 3) else u16le(pos + 2)
                        val count = u8(pos + 4)
                        pos += 5
                        need(count * 3)
                        val fields = List(count) { intArrayOf(u8(pos + it * 3), u8(pos + it * 3 + 1), u8(pos + it * 3 + 2)) }
                        pos += count * 3
                        var developerBytes = 0
                        if (header and 0x20 != 0) {
                            need(1)
                            val devCount = u8(pos++)
                            need(devCount * 3)
                            for (i in 0 until devCount) developerBytes += u8(pos + i * 3 + 1)
                            pos += devCount * 3
                        }
                        definitions[header and 0x0F] = Definition(global, bigEndian, fields, developerBytes)
                        continue
                    }
                    else -> local = header and 0x0F
                }
                val definition = definitions[local] ?: throw FitError("data message without a definition for local type $local")
                val keep = definition.global == FILE_ID || definition.global == WORKOUT || definition.global == WORKOUT_STEP
                val values = HashMap<Int, Any>()
                for ((number, size, baseType) in definition.fields.map { Triple(it[0], it[1], it[2]) }) {
                    need(size)
                    if (keep) value(pos, size, baseType, definition.bigEndian)?.let { values[number] = it }
                    pos += size
                }
                need(definition.developerBytes)
                pos += definition.developerBytes
                if (keep) messages.getOrPut(definition.global) { ArrayList() }.add(values)
            }
        }

        private fun value(at: Int, size: Int, baseType: Int, bigEndian: Boolean): Any? {
            if (size == 0) return null
            val type = baseType and 0x1F
            if (type == 0x07) {  // string, NUL-terminated UTF-8
                var length = 0
                while (length < size && data[at + length] != 0.toByte()) length++
                return String(data, at, length, Charsets.UTF_8).takeIf { it.isNotEmpty() }
            }
            var (width, signed, invalid) = BASE_TYPES[type] ?: BASE_TYPES[0x0D]!!
            var isByte = type == 0x0D || BASE_TYPES[type] == null
            if (size % width != 0) {  // not a whole number of elements: read it as bytes
                width = 1; signed = false; invalid = 0xFF; isByte = true
            }
            val raw = List(size / width) { index ->
                var bits = 0L
                for (i in 0 until width) {
                    val b = u8(at + index * width + if (bigEndian) width - 1 - i else i).toLong()
                    bits = bits or (b shl (8 * i))
                }
                bits
            }
            val values: List<Any?> = if (isByte) {
                if (raw.all { it == 0xFFL }) return null  // a byte field is invalid only when every byte is 0xFF
                raw
            } else {
                raw.map { bits ->
                    when {
                        bits == invalid -> null
                        type == 0x08 -> Float.fromBits(bits.toInt()).toDouble()
                        type == 0x09 -> Double.fromBits(bits)
                        signed && width < 8 -> (bits shl (64 - 8 * width)) shr (64 - 8 * width)
                        else -> bits
                    }
                }
            }
            if (values.all { it == null }) return null
            return if (values.size == 1) values[0] else values
        }

        companion object {
            // base type number → (size, signed, invalid bits)
            private val BASE_TYPES = mapOf(
                0x00 to Triple(1, false, 0xFFL),                // enum
                0x01 to Triple(1, true, 0x7FL),                 // sint8
                0x02 to Triple(1, false, 0xFFL),                // uint8
                0x03 to Triple(2, true, 0x7FFFL),               // sint16
                0x04 to Triple(2, false, 0xFFFFL),              // uint16
                0x05 to Triple(4, true, 0x7FFFFFFFL),           // sint32
                0x06 to Triple(4, false, 0xFFFFFFFFL),          // uint32
                0x08 to Triple(4, false, 0xFFFFFFFFL),          // float32
                0x09 to Triple(8, false, -1L),                  // float64
                0x0A to Triple(1, false, 0L),                   // uint8z
                0x0B to Triple(2, false, 0L),                   // uint16z
                0x0C to Triple(4, false, 0L),                   // uint32z
                0x0D to Triple(1, false, 0xFFL),                // byte
                0x0E to Triple(8, true, 0x7FFFFFFFFFFFFFFFL),   // sint64
                0x0F to Triple(8, false, -1L),                  // uint64
                0x10 to Triple(8, false, 0L),                   // uint64z
            )

            private val CRC_TABLE = intArrayOf(
                0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
                0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
            )

            /** Garmin's FIT CRC-16 over data[from, to). */
            fun crc(data: ByteArray, from: Int, to: Int): Int {
                var crc = 0
                for (i in from until to) {
                    val byte = data[i].toInt() and 0xFF
                    var tmp = CRC_TABLE[crc and 0xF]
                    crc = (crc shr 4) and 0x0FFF
                    crc = crc xor tmp xor CRC_TABLE[byte and 0xF]
                    tmp = CRC_TABLE[crc and 0xF]
                    crc = (crc shr 4) and 0x0FFF
                    crc = crc xor tmp xor CRC_TABLE[(byte shr 4) and 0xF]
                }
                return crc
            }
        }
    }
}
