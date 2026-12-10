package app.spinlock

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.zip.DataFormatException
import java.util.zip.Deflater
import java.util.zip.Inflater
import kotlin.math.max
import kotlin.math.min
import org.json.JSONException
import org.json.JSONObject

/** One journal record: a sample of the ride, as `spinlock/journal.py` stores it. */
class Sample(
    val wall: Double, val elapsed: Double, val distance: Double, val gain: Double, val speed: Double,
    val watts: Int?, val cadence: Int?, val hr: Int?, val segment: Boolean,
)

/**
 * The desktop app's `.spin` ride journal (`spinlock/journal.py`), byte for byte: a zlib-compressed
 * JSON header with the course, seed, workout steps, FTP, mass and CdA, then one 24-byte record per
 * sample. A journal written here resumes or exports in the desktop app too, and the other way round.
 */
class Journal(val file: File, val settings: JSONObject, val samples: List<Sample>, val body: Long) {
    val start: Instant get() = parseStart(settings.getString("start"))
    val gpx: File get() = File(file.parentFile, settings.getString("gpx"))
    val name: String get() = settings.getString("name")

    val duration: Double?
        get() {
            val steps = settings.optJSONObject("workout")?.optJSONArray("steps") ?: return null
            return (0 until steps.length()).sumOf { steps.getJSONArray(it).getDouble(1) }
        }

    val finished: Boolean
        get() = duration?.let { samples.isNotEmpty() && samples.last().elapsed >= it } ?: false

    fun summary(): String {
        val last = samples.lastOrNull()
        val total = (last?.elapsed ?: 0.0).toInt()
        val km = (last?.distance ?: 0.0) / 1000
        val `when` = DateTimeFormatter.ofPattern("dd MMM HH:mm").withZone(ZoneId.systemDefault()).format(start)
        return fmt("%s  |  %s  |  %d:%02d:%02d  |  %.2f km", name, `when`, total / 3600, total / 60 % 60, total % 60, km)
    }

    companion object {
        val MAGIC = byteArrayOf('S'.code.toByte(), 'P'.code.toByte(), 'N'.code.toByte(), 'L'.code.toByte(), 1)
        const val SUFFIX = ".spin"
        const val RECORD = 24
        const val SYNC = 0xA5
        const val SEGMENT = 1
        const val MISSING8 = 0xFF
        const val MISSING16 = 0xFFFF
        const val MAX_HEADER = 4 shl 20
        const val SYNC_EVERY = 30  // fsync about every 30 samples, so a power cut loses well under a minute

        /** Python's `datetime.isoformat()` for a UTC time: microseconds and +00:00. */
        fun isoformat(time: Instant): String =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSSxxx").withZone(ZoneId.of("UTC")).format(time)

        fun parseStart(text: String): Instant = java.time.OffsetDateTime.parse(text).toInstant()

        /** Reads a journal, keeping every whole record before any torn or zero-filled tail. */
        fun read(file: File): Journal {
            val bytes = file.readBytes()
            if (bytes.size < MAGIC.size + 4 || !bytes.copyOfRange(0, MAGIC.size).contentEquals(MAGIC)) {
                throw IOException("${file.name} is not a Spinlock ride journal.")
            }
            val size = ByteBuffer.wrap(bytes, MAGIC.size, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong() and 0xFFFFFFFFL
            val body = MAGIC.size + 4 + size
            if (size <= 0 || size > MAX_HEADER || body > bytes.size) throw IOException("${file.name} has a damaged header.")
            val settings = try {
                JSONObject(inflate(bytes, MAGIC.size + 4, size.toInt()))
            } catch (e: Exception) {
                when (e) { is DataFormatException, is JSONException -> throw IOException("${file.name} has a damaged header."); else -> throw e }
            }
            val samples = ArrayList<Sample>()
            val buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
            var wall = -1L
            var elapsed = -1L
            var offset = body.toInt()
            while (offset + RECORD <= bytes.size) {
                buffer.position(offset)
                val sync = buffer.get().toInt() and 0xFF
                val flags = buffer.get().toInt() and 0xFF
                val wallMs = buffer.int.toLong() and 0xFFFFFFFFL
                val activeMs = buffer.int.toLong() and 0xFFFFFFFFL
                val mm = buffer.int.toLong() and 0xFFFFFFFFL
                val cm = buffer.int.toLong() and 0xFFFFFFFFL
                val speed = buffer.short.toInt() and 0xFFFF
                val watts = buffer.short.toInt() and 0xFFFF
                val cadence = buffer.get().toInt() and 0xFF
                val hr = buffer.get().toInt() and 0xFF
                if (sync != SYNC || wallMs < wall || activeMs < elapsed) break
                wall = wallMs
                elapsed = activeMs
                samples += Sample(wallMs / 1000.0, activeMs / 1000.0, mm / 1000.0, cm / 100.0, speed / 1000.0,
                    watts.takeIf { it != MISSING16 }, cadence.takeIf { it != MISSING8 }, hr.takeIf { it != MISSING8 },
                    flags and SEGMENT != 0)
                offset += RECORD
            }
            return Journal(file, settings, samples, body)
        }

        private fun inflate(bytes: ByteArray, offset: Int, length: Int): String {
            val inflater = Inflater()
            try {
                inflater.setInput(bytes, offset, length)
                val out = ByteArrayOutputStream()
                val chunk = ByteArray(8192)
                while (!inflater.finished()) {
                    val n = inflater.inflate(chunk)
                    if (n == 0 && (inflater.needsInput() || inflater.needsDictionary())) throw DataFormatException("truncated")
                    out.write(chunk, 0, n)
                    if (out.size() > MAX_HEADER * 4) throw DataFormatException("too large")
                }
                return out.toString("UTF-8")
            } finally {
                inflater.end()
            }
        }

        /** Saved journals in [folder], newest first. Completed workouts are exported to GPX on the way. */
        fun cached(folder: File): List<Pair<String, File>> {
            val entries = ArrayList<Triple<Long, File, String>>()
            for (file in folder.listFiles { f -> f.isFile && f.name.endsWith(SUFFIX) }.orEmpty()) {
                var label = file.name
                try {
                    val saved = read(file)
                    label = saved.summary()
                    if (saved.finished && saved.samples.isNotEmpty()) {
                        export(saved)
                        continue
                    }
                } catch (e: Exception) {
                    // Keep a damaged journal visible for the rider to manage.
                }
                entries += Triple(file.lastModified(), file, label)
            }
            return entries.sortedByDescending { it.first }.map { it.third to it.second }
        }

        /** Writes the ride's GPX from its journal, then removes the journal. Returns the GPX. */
        fun export(saved: Journal): File {
            if (saved.samples.isEmpty()) throw IOException("This ride has no samples to export.")
            val target = saved.gpx
            if (target.name.removeSuffix(".gpx") + SUFFIX != saved.file.name) {
                throw IOException("The journal and its export must share a filename stem.")
            }
            val session = Engine.open(Rides.dataDir.path, saved.settings.getString("route"), saved.settings.getLong("seed"))
            try {
                val staged = File(target.path + ".tmp")
                Gpx.write(staged, saved, session)
                if (!staged.renameTo(target)) throw IOException("Could not write $target")
            } finally {
                Engine.close(session)
            }
            saved.file.delete()
            return target
        }
    }
}

/** Appends samples to a new or resumed journal, flushing every sample and syncing every 30. */
class JournalWriter private constructor(val file: File, val start: Instant, private val raf: RandomAccessFile, private var count: Int) {
    private val record = ByteBuffer.allocate(Journal.RECORD).order(ByteOrder.LITTLE_ENDIAN)

    fun append(wallSeconds: Double, s: DoubleArray, segment: Boolean) {
        val distance = s[Engine.DISTANCE] * 1000
        if (!distance.isFinite() || !s[Engine.GAIN].isFinite()) return
        record.clear()
        record.put(Journal.SYNC.toByte())
        record.put((if (segment) Journal.SEGMENT else 0).toByte())
        record.putInt(u32(wallSeconds * 1000))
        record.putInt(u32(s[Engine.ELAPSED] * 1000))
        record.putInt(u32(distance))
        record.putInt(u32(s[Engine.GAIN] * 100))
        record.putShort(encode(s[Engine.SPEED] * 1000, Journal.MISSING16).toShort())
        record.putShort(encode(s[Engine.WATTS], Journal.MISSING16).toShort())
        record.put(encode(s[Engine.CADENCE], Journal.MISSING8).toByte())
        record.put(encode(s[Engine.HR], Journal.MISSING8).toByte())
        raf.write(record.array())
        count += 1
        if (count % Journal.SYNC_EVERY == 0) raf.fd.sync()
    }

    fun close() {
        raf.fd.sync()
        raf.close()
        if (count == 0) file.delete()
    }

    companion object {
        // Python's round() ties to even, as Math.rint does.
        private fun u32(value: Double) = min(0xFFFFFFFFL, max(0L, Math.rint(value).toLong())).toInt()

        private fun encode(value: Double, missing: Int) =
            if (value.isNaN()) missing else min((missing - 1).toLong(), max(0L, Math.rint(value).toLong())).toInt()

        /** Creates a journal for a new ride; fails if [file] exists. */
        fun create(file: File, settings: JSONObject): JournalWriter {
            file.parentFile?.mkdirs()
            if (!file.createNewFile()) throw IOException("${file.name} already exists.")
            val raf = RandomAccessFile(file, "rw")
            try {
                val deflater = Deflater(9)
                val header = try {
                    deflater.setInput(settings.toString().toByteArray(Charsets.UTF_8))
                    deflater.finish()
                    val out = ByteArrayOutputStream()
                    val chunk = ByteArray(8192)
                    while (!deflater.finished()) out.write(chunk, 0, deflater.deflate(chunk))
                    out.toByteArray()
                } finally {
                    deflater.end()
                }
                raf.write(Journal.MAGIC)
                raf.write(ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(header.size).array())
                raf.write(header)
                raf.fd.sync()
            } catch (e: Exception) {
                raf.close()
                file.delete()
                throw e
            }
            return JournalWriter(file, Journal.parseStart(settings.getString("start")), raf, 0)
        }

        /** Reopens [saved] for appending, dropping any torn tail so new records stay aligned. */
        fun resume(saved: Journal): JournalWriter {
            val raf = RandomAccessFile(saved.file, "rw")
            val end = saved.body + saved.samples.size.toLong() * Journal.RECORD
            raf.setLength(end)
            raf.seek(end)
            return JournalWriter(saved.file, saved.start, raf, saved.samples.size)
        }
    }
}

/** The desktop app's GPX 1.1 layout (`spinlock/ride.py` GpxLog), positions rebuilt from the course. */
object Gpx {
    private val STAMP = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneId.of("UTC"))

    private fun stamp(time: Instant) = STAMP.format(time.truncatedTo(ChronoUnit.MILLIS))

    private fun escape(text: String) = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    fun write(file: File, saved: Journal, session: Long) {
        val demo = saved.settings.optBoolean("demo", true)
        val name = (if (demo) "Demo - " else "Virtual ride - ") + saved.name
        val point = DoubleArray(3)
        FileOutputStream(file).bufferedWriter(Charsets.UTF_8).use { out ->
            out.write("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n")
            out.write("<gpx xmlns=\"http://www.topografix.com/GPX/1/1\" version=\"1.1\" creator=\"Spinlock\" " +
                "xmlns:gpxtpx=\"http://www.garmin.com/xmlschemas/TrackPointExtension/v1\">\n")
            out.write("<metadata><time>${stamp(saved.start)}</time></metadata>\n")
            out.write("<trk><name>${escape(name)}</name><type>cycling</type><trkseg>\n")
            for ((index, s) in saved.samples.withIndex()) {
                Engine.position(session, s.distance, point)
                val tags = StringBuilder()
                if (s.watts != null) tags.append("<power>${s.watts}</power>")
                val sensor = StringBuilder()
                if (s.hr != null) sensor.append("<gpxtpx:hr>${s.hr}</gpxtpx:hr>")
                if (s.cadence != null) sensor.append("<gpxtpx:cad>${s.cadence}</gpxtpx:cad>")
                if (sensor.isNotEmpty()) tags.append("<gpxtpx:TrackPointExtension>$sensor</gpxtpx:TrackPointExtension>")
                val extensions = if (tags.isEmpty()) "" else "<extensions>$tags</extensions>"
                val boundary = if (s.segment && index > 0) "</trkseg><trkseg>\n" else ""
                val time = saved.start.plusNanos((s.wall * 1e9).toLong())
                out.write(fmt("%s<trkpt lat=\"%.7f\" lon=\"%.7f\"><ele>%.2f</ele><time>%s</time>%s</trkpt>\n",
                    boundary, point[0], point[1], point[2], stamp(time), extensions))
            }
            out.write("</trkseg></trk></gpx>\n")
            out.flush()
        }
    }
}
