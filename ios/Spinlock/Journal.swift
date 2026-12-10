import Compression
import Foundation

/** One journal record: a sample of the ride, as `spinlock/journal.py` stores it. */
struct Sample {
    let wall: Double
    let elapsed: Double
    let distance: Double
    let gain: Double
    let speed: Double
    let watts: Int?
    let cadence: Int?
    let hr: Int?
    let segment: Bool
}

/**
 * The desktop app's `.spin` ride journal (`spinlock/journal.py`), byte for byte: a zlib-compressed
 * JSON header with the course, seed, workout steps, FTP, mass and CdA, then one 24-byte record per
 * sample. A journal written here resumes or exports in the desktop app too, and the other way round.
 */
final class Journal {
    let file: URL
    let settings: [String: Any]
    let samples: [Sample]
    let body: Int

    init(_ file: URL, _ settings: [String: Any], _ samples: [Sample], _ body: Int) {
        self.file = file
        self.settings = settings
        self.samples = samples
        self.body = body
    }

    var start: Date { get throws { try Journal.parseStart(try string("start")) } }
    var gpx: URL { get throws { file.deletingLastPathComponent().appendingPathComponent(try string("gpx")) } }
    var name: String { get throws { try string("name") } }

    var duration: Double? {
        get throws {
            guard let workout = settings["workout"] as? [String: Any], let steps = workout["steps"] as? [Any] else { return nil }
            var total = 0.0
            for (index, step) in steps.enumerated() {
                guard let fields = step as? [Any] else { throw AppError("JSONArray[\(index)] is not a JSONArray.") }
                guard fields.count > 1, let seconds = fields[1] as? NSNumber else { throw AppError("JSONArray[1] is not a number.") }
                total += seconds.doubleValue
            }
            return total
        }
    }

    var finished: Bool {
        get throws {
            guard let total = try duration, let last = samples.last else { return false }
            return last.elapsed >= total
        }
    }

    /// org.json's `getString`: the header's text value for [key].
    func string(_ key: String) throws -> String {
        guard let value = settings[key] else { throw AppError("JSONObject[\"\(key)\"] not found.") }
        guard let text = value as? String else { throw AppError("JSONObject[\"\(key)\"] is not a string.") }
        return text
    }

    /// org.json's `optBoolean`: a JSON boolean (or "true"/"false" text) for [key], else [fallback].
    func optBoolean(_ key: String, _ fallback: Bool) -> Bool {
        if let n = settings[key] as? NSNumber, CFGetTypeID(n as CFTypeRef) == CFBooleanGetTypeID() { return n.boolValue }
        if let s = settings[key] as? String {
            if s.lowercased() == "true" { return true }
            if s.lowercased() == "false" { return false }
        }
        return fallback
    }

    func summary() throws -> String {
        let last = samples.last
        let total = Int(last?.elapsed ?? 0.0)
        let km = (last?.distance ?? 0.0) / 1000
        let formatter = DateFormatter()
        formatter.dateFormat = "dd MMM HH:mm"
        formatter.timeZone = TimeZone.current
        let began = try start
        let title = try name
        let when = formatter.string(from: began)
        return fmt("%@  |  %@  |  %d:%02d:%02d  |  %.2f km", title, when, total / 3600, total / 60 % 60, total % 60, km)
    }

    static let MAGIC: [UInt8] = [0x53, 0x50, 0x4E, 0x4C, 1]  // "SPNL", version 1
    static let SUFFIX = ".spin"
    static let RECORD = 24
    static let SYNC = 0xA5
    static let SEGMENT = 1
    static let MISSING8 = 0xFF
    static let MISSING16 = 0xFFFF
    static let MAX_HEADER = 4 << 20
    static let SYNC_EVERY = 30  // fsync about every 30 samples, so a power cut loses well under a minute

    /** Python's `datetime.isoformat()` for a UTC time: microseconds and +00:00. */
    static func isoformat(_ time: Date) -> String {
        let micros = Int64((time.timeIntervalSince1970 * 1_000_000).rounded(.down))
        let seconds = floorDiv(micros, 1_000_000)
        let (y, mo, d, h, mi, s) = civil(seconds)
        return fmt("%04d-%02d-%02dT%02d:%02d:%02d.%06d+00:00", y, mo, d, h, mi, s, Int(micros - seconds * 1_000_000))
    }

    static func parseStart(_ text: String) throws -> Date {
        let nanos = try parseStartNanos(text)
        let seconds = floorDiv(nanos, 1_000_000_000)
        return Date(timeIntervalSince1970: Double(seconds) + Double(nanos - seconds * 1_000_000_000) / 1e9)
    }

    private static let OFFSET_DATE_TIME = try! NSRegularExpression(
        pattern: "^(\\d{4})-(\\d{2})-(\\d{2})T(\\d{2}):(\\d{2})(?::(\\d{2})(?:\\.(\\d{1,9}))?)?(Z|[+-]\\d{2}:\\d{2}(?::\\d{2})?)$")

    /// `OffsetDateTime.parse(text)` as nanoseconds since 1970 UTC, exact (a Date is a Double).
    static func parseStartNanos(_ text: String) throws -> Int64 {
        let failure = AppError("Text '\(text)' could not be parsed")
        guard let m = OFFSET_DATE_TIME.firstMatch(in: text, options: [], range: NSRange(text.startIndex..<text.endIndex, in: text)) else {
            throw failure
        }
        func group(_ i: Int) -> String? { Range(m.range(at: i), in: text).map { String(text[$0]) } }
        func number(_ i: Int) -> Int64 { group(i).flatMap { Int64($0) } ?? 0 }
        let year = number(1), month = number(2), day = number(3), hour = number(4), minute = number(5), second = number(6)
        guard (1...12).contains(month), (1...31).contains(day), hour < 24, minute < 60, second < 60 else { throw failure }
        var fraction: Int64 = 0
        if let digits = group(7) {
            fraction = Int64(digits.padding(toLength: 9, withPad: "0", startingAt: 0)) ?? 0
        }
        var offset: Int64 = 0
        if let zone = group(8), zone != "Z" {
            let parts = zone.dropFirst().split(separator: ":").map { Int64($0) ?? 0 }
            offset = parts[0] * 3600 + (parts.count > 1 ? parts[1] * 60 : 0) + (parts.count > 2 ? parts[2] : 0)
            if zone.hasPrefix("-") { offset = -offset }
        }
        let days = daysFromCivil(year, month, day)
        let seconds = days * 86400 + hour * 3600 + minute * 60 + second - offset
        return seconds * 1_000_000_000 + fraction
    }

    static func floorDiv(_ a: Int64, _ b: Int64) -> Int64 {
        let q = a / b
        return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q
    }

    /// Days since 1970-01-01 of a proleptic Gregorian date (Howard Hinnant's days_from_civil).
    private static func daysFromCivil(_ year: Int64, _ month: Int64, _ day: Int64) -> Int64 {
        let y = month <= 2 ? year - 1 : year
        let era = (y >= 0 ? y : y - 399) / 400
        let yoe = y - era * 400
        let doy = (153 * (month + (month > 2 ? -3 : 9)) + 2) / 5 + day - 1
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        return era * 146097 + doe - 719468
    }

    /// UTC year, month, day, hour, minute and second of [seconds] since 1970 (civil_from_days).
    static func civil(_ seconds: Int64) -> (Int, Int, Int, Int, Int, Int) {
        let days = floorDiv(seconds, 86400)
        let time = seconds - days * 86400
        let z = days + 719468
        let era = (z >= 0 ? z : z - 146096) / 146097
        let doe = z - era * 146097
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100)
        let mp = (5 * doy + 2) / 153
        let d = doy - (153 * mp + 2) / 5 + 1
        let m = mp < 10 ? mp + 3 : mp - 9
        let y = yoe + era * 400 + (m <= 2 ? 1 : 0)
        return (Int(y), Int(m), Int(d), Int(time / 3600), Int(time / 60 % 60), Int(time % 60))
    }

    /** Reads a journal, keeping every whole record before any torn or zero-filled tail. */
    static func read(_ file: URL) throws -> Journal {
        let bytes = [UInt8](try Data(contentsOf: file))
        let name = file.lastPathComponent
        if bytes.count < MAGIC.count + 4 || Array(bytes[0..<MAGIC.count]) != MAGIC {
            throw AppError("\(name) is not a Spinlock ride journal.")
        }
        func u32(_ at: Int) -> Int64 {
            Int64(bytes[at]) | Int64(bytes[at + 1]) << 8 | Int64(bytes[at + 2]) << 16 | Int64(bytes[at + 3]) << 24
        }
        func u16(_ at: Int) -> Int { Int(bytes[at]) | Int(bytes[at + 1]) << 8 }
        let size = Int(u32(MAGIC.count))
        let body = MAGIC.count + 4 + size
        if size <= 0 || size > MAX_HEADER || body > bytes.count { throw AppError("\(name) has a damaged header.") }
        guard let header = try? inflate(Array(bytes[(MAGIC.count + 4)..<body])),
              let parsed = try? JSONSerialization.jsonObject(with: Data(header), options: []),
              let settings = parsed as? [String: Any] else {
            throw AppError("\(name) has a damaged header.")
        }
        var samples: [Sample] = []
        var wall: Int64 = -1
        var elapsed: Int64 = -1
        var offset = body
        while offset + RECORD <= bytes.count {
            let sync = Int(bytes[offset])
            let flags = Int(bytes[offset + 1])
            let wallMs = u32(offset + 2)
            let activeMs = u32(offset + 6)
            let mm = u32(offset + 10)
            let cm = u32(offset + 14)
            let speed = u16(offset + 18)
            let watts = u16(offset + 20)
            let cadence = Int(bytes[offset + 22])
            let hr = Int(bytes[offset + 23])
            if sync != SYNC || wallMs < wall || activeMs < elapsed { break }
            wall = wallMs
            elapsed = activeMs
            samples.append(Sample(
                wall: Double(wallMs) / 1000.0, elapsed: Double(activeMs) / 1000.0, distance: Double(mm) / 1000.0,
                gain: Double(cm) / 100.0, speed: Double(speed) / 1000.0,
                watts: watts != MISSING16 ? watts : nil, cadence: cadence != MISSING8 ? cadence : nil,
                hr: hr != MISSING8 ? hr : nil, segment: flags & SEGMENT != 0))
            offset += RECORD
        }
        return Journal(file, settings, samples, body)
    }

    // ---------------------------------------------------------------- zlib (java.util.zip / Python zlib format)

    private struct ZlibError: Error {}

    /// zlib's Adler-32 checksum.
    private static func adler32(_ data: [UInt8]) -> UInt32 {
        var a: UInt32 = 1
        var b: UInt32 = 0
        for byte in data {
            a = (a + UInt32(byte)) % 65521
            b = (b + a) % 65521
        }
        return (b << 16) | a
    }

    /// Runs Apple's raw-deflate codec (COMPRESSION_ZLIB) over [input]; stops past [limit] output bytes.
    private static func codec(_ input: [UInt8], _ operation: compression_stream_operation, limit: Int) throws -> [UInt8] {
        let stream = UnsafeMutablePointer<compression_stream>.allocate(capacity: 1)
        defer { stream.deallocate() }
        guard compression_stream_init(stream, operation, COMPRESSION_ZLIB) == COMPRESSION_STATUS_OK else { throw ZlibError() }
        defer { compression_stream_destroy(stream) }
        let chunk = 8192
        let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity: chunk)
        defer { buffer.deallocate() }
        var out: [UInt8] = []
        try input.withUnsafeBufferPointer { (source: UnsafeBufferPointer<UInt8>) -> Void in
            guard let base = source.baseAddress else { throw ZlibError() }
            stream.pointee.src_ptr = base
            stream.pointee.src_size = source.count
            while true {
                stream.pointee.dst_ptr = buffer
                stream.pointee.dst_size = chunk
                let before = stream.pointee.src_size
                let status = compression_stream_process(stream, Int32(COMPRESSION_STREAM_FINALIZE.rawValue))
                let produced = chunk - stream.pointee.dst_size
                out.append(contentsOf: UnsafeBufferPointer(start: buffer, count: produced))
                if out.count > limit { throw ZlibError() }
                if status == COMPRESSION_STATUS_END { return }
                if status != COMPRESSION_STATUS_OK { throw ZlibError() }
                if produced == 0 && stream.pointee.src_size == before { throw ZlibError() }  // truncated: no progress
            }
        }
        return out
    }

    /// Inflates a zlib stream (2-byte header, deflate data, big-endian Adler-32), as java.util.zip.Inflater does.
    private static func inflate(_ data: [UInt8]) throws -> [UInt8] {
        guard data.count >= 6 else { throw ZlibError() }
        let cmf = Int(data[0]), flg = Int(data[1])
        guard cmf & 0x0F == 8, cmf >> 4 <= 7, (cmf << 8 | flg) % 31 == 0, flg & 0x20 == 0 else { throw ZlibError() }
        let n = data.count
        let out = try codec(Array(data[2..<(n - 4)]), COMPRESSION_STREAM_DECODE, limit: MAX_HEADER * 4)
        let check = UInt32(data[n - 4]) << 24 | UInt32(data[n - 3]) << 16 | UInt32(data[n - 2]) << 8 | UInt32(data[n - 1])
        guard check == adler32(out) else { throw ZlibError() }
        return out
    }

    /// A zlib stream of [data], as java.util.zip.Deflater and Python's zlib.compress write.
    fileprivate static func deflate(_ data: [UInt8]) throws -> [UInt8] {
        let raw = try codec(data, COMPRESSION_STREAM_ENCODE, limit: Int.max)
        let check = adler32(data)
        return [0x78, 0x9C] + raw + [UInt8(check >> 24), UInt8(check >> 16 & 0xFF), UInt8(check >> 8 & 0xFF), UInt8(check & 0xFF)]
    }

    // ---------------------------------------------------------------- cache and export

    /** Saved journals in [folder], newest first. Completed workouts are exported to GPX on the way. */
    static func cached(_ folder: URL) -> [(String, URL)] {
        var entries: [(Date, URL, String)] = []
        let keys: [URLResourceKey] = [.isRegularFileKey, .contentModificationDateKey]
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: keys)) ?? []
        for file in files where file.lastPathComponent.hasSuffix(SUFFIX) {
            let values = try? file.resourceValues(forKeys: Set(keys))
            guard values?.isRegularFile == true else { continue }
            var label = file.lastPathComponent
            do {
                let saved = try read(file)
                label = try saved.summary()
                if try saved.finished, !saved.samples.isEmpty {
                    _ = try export(saved)
                    continue
                }
            } catch {
                // Keep a damaged journal visible for the rider to manage.
            }
            entries.append((values?.contentModificationDate ?? Date.distantPast, file, label))
        }
        return entries.sorted { $0.0 > $1.0 }.map { ($0.2, $0.1) }
    }

    /** Writes the ride's GPX from its journal, then removes the journal. Returns the GPX. */
    @discardableResult
    static func export(_ saved: Journal) throws -> URL {
        if saved.samples.isEmpty { throw AppError("This ride has no samples to export.") }
        let target = try saved.gpx
        let targetName = target.lastPathComponent
        let stem = targetName.hasSuffix(".gpx") ? String(targetName.dropLast(4)) : targetName
        if stem + SUFFIX != saved.file.lastPathComponent {
            throw AppError("The journal and its export must share a filename stem.")
        }
        guard let seed = saved.settings["seed"] as? NSNumber else { throw AppError("JSONObject[\"seed\"] not found.") }
        let session = try Engine.open(Rides.dataDir.path, try saved.string("route"), seed.int64Value)
        defer { Engine.close(session) }
        let staged = URL(fileURLWithPath: target.path + ".tmp")
        try Gpx.write(staged, saved, session)
        if rename(staged.path, target.path) != 0 { throw AppError("Could not write \(target.path)") }
        try? FileManager.default.removeItem(at: saved.file)
        return target
    }
}

/** Appends samples to a new or resumed journal, flushing every sample and syncing every 30. */
final class JournalWriter {
    let file: URL
    let start: Date
    private let handle: FileHandle
    private var count: Int

    private init(_ file: URL, _ start: Date, _ handle: FileHandle, _ count: Int) {
        self.file = file
        self.start = start
        self.handle = handle
        self.count = count
    }

    func append(_ wallSeconds: Double, _ s: [Double], _ segment: Bool) throws {
        guard s.count > max(Engine.ELAPSED, Engine.DISTANCE, Engine.GAIN, Engine.SPEED, Engine.WATTS, Engine.CADENCE, Engine.HR) else {
            throw AppError("Ride stats are incomplete.")
        }
        let distance = s[Engine.DISTANCE] * 1000
        if !distance.isFinite || !s[Engine.GAIN].isFinite { return }
        var record: [UInt8] = []
        record.reserveCapacity(Journal.RECORD)
        func put16(_ v: Int) { record.append(UInt8(v & 0xFF)); record.append(UInt8(v >> 8 & 0xFF)) }
        func put32(_ v: UInt32) { for i in 0..<4 { record.append(UInt8(truncatingIfNeeded: v >> (8 * UInt32(i)))) } }
        record.append(UInt8(Journal.SYNC))
        record.append(segment ? UInt8(Journal.SEGMENT) : 0)
        put32(JournalWriter.u32(wallSeconds * 1000))
        put32(JournalWriter.u32(s[Engine.ELAPSED] * 1000))
        put32(JournalWriter.u32(distance))
        put32(JournalWriter.u32(s[Engine.GAIN] * 100))
        put16(JournalWriter.encode(s[Engine.SPEED] * 1000, Journal.MISSING16))
        put16(JournalWriter.encode(s[Engine.WATTS], Journal.MISSING16))
        record.append(UInt8(JournalWriter.encode(s[Engine.CADENCE], Journal.MISSING8)))
        record.append(UInt8(JournalWriter.encode(s[Engine.HR], Journal.MISSING8)))
        try handle.write(contentsOf: Data(record))
        count += 1
        if count % Journal.SYNC_EVERY == 0 { try handle.synchronize() }
    }

    func close() throws {
        try handle.synchronize()
        try handle.close()
        if count == 0 { try? FileManager.default.removeItem(at: file) }
    }

    /// Kotlin's Double.toLong(): NaN is 0, out-of-range values saturate.
    private static func toLong(_ value: Double) -> Int64 {
        if value.isNaN { return 0 }
        if value >= 9.223372036854775807e18 { return Int64.max }
        if value <= -9.223372036854775808e18 { return Int64.min }
        return Int64(value)
    }

    // Python's round() ties to even, as Math.rint does.
    private static func u32(_ value: Double) -> UInt32 {
        UInt32(min(0xFFFF_FFFF, max(0, toLong(value.rounded(.toNearestOrEven)))))
    }

    private static func encode(_ value: Double, _ missing: Int) -> Int {
        value.isNaN ? missing : Int(min(Int64(missing - 1), max(0, toLong(value.rounded(.toNearestOrEven)))))
    }

    /** Creates a journal for a new ride; fails if [file] exists. */
    static func create(_ file: URL, _ settings: [String: Any]) throws -> JournalWriter {
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        let fd = open(file.path, O_WRONLY | O_CREAT | O_EXCL, 0o644)
        if fd < 0 {
            if errno == EEXIST { throw AppError("\(file.lastPathComponent) already exists.") }
            throw AppError("Could not create \(file.path): \(String(cString: strerror(errno)))")
        }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        let start: Date
        do {
            guard let text = settings["start"] as? String else { throw AppError("JSONObject[\"start\"] not found.") }
            start = try Journal.parseStart(text)
            guard JSONSerialization.isValidJSONObject(settings) else { throw AppError("The ride settings are not valid JSON.") }
            let json = try JSONSerialization.data(withJSONObject: settings, options: [.withoutEscapingSlashes])
            let header = try Journal.deflate([UInt8](json))
            let size = UInt32(header.count)
            var bytes = Journal.MAGIC
            bytes += [UInt8(size & 0xFF), UInt8(size >> 8 & 0xFF), UInt8(size >> 16 & 0xFF), UInt8(size >> 24)]
            bytes += header
            try handle.write(contentsOf: Data(bytes))
            try handle.synchronize()
        } catch {
            try? handle.close()
            try? FileManager.default.removeItem(at: file)
            throw error
        }
        return JournalWriter(file, start, handle, 0)
    }

    /** Reopens [saved] for appending, dropping any torn tail so new records stay aligned. */
    static func resume(_ saved: Journal) throws -> JournalWriter {
        let start = try saved.start
        let handle = try FileHandle(forUpdating: saved.file)
        let end = saved.body + saved.samples.count * Journal.RECORD
        do {
            try handle.truncate(atOffset: UInt64(end))
            _ = try handle.seekToEnd()
        } catch {
            try? handle.close()
            throw error
        }
        return JournalWriter(saved.file, start, handle, saved.samples.count)
    }
}

/** The desktop app's GPX 1.1 layout (`spinlock/ride.py` GpxLog), positions rebuilt from the course. */
enum Gpx {
    /// yyyy-MM-dd'T'HH:mm:ss.SSS'Z' in UTC, truncated to milliseconds.
    private static func stamp(_ nanos: Int64) -> String {
        let millis = Journal.floorDiv(nanos, 1_000_000)
        let seconds = Journal.floorDiv(millis, 1000)
        let (y, mo, d, h, mi, s) = Journal.civil(seconds)
        return fmt("%04d-%02d-%02dT%02d:%02d:%02d.%03dZ", y, mo, d, h, mi, s, Int(millis - seconds * 1000))
    }

    private static func escape(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }

    static func write(_ file: URL, _ saved: Journal, _ session: Session) throws {
        let demo = saved.optBoolean("demo", true)
        let ride = try saved.name
        let name = (demo ? "Demo - " : "Virtual ride - ") + ride
        let start = try Journal.parseStartNanos(try saved.string("start"))
        var out = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        out += "<gpx xmlns=\"http://www.topografix.com/GPX/1/1\" version=\"1.1\" creator=\"Spinlock\" " +
            "xmlns:gpxtpx=\"http://www.garmin.com/xmlschemas/TrackPointExtension/v1\">\n"
        out += "<metadata><time>\(stamp(start))</time></metadata>\n"
        out += "<trk><name>\(escape(name))</name><type>cycling</type><trkseg>\n"
        for (index, s) in saved.samples.enumerated() {
            let point = try Engine.position(session, s.distance)
            guard point.count >= 3 else { throw AppError("spinlock engine error") }
            var tags = ""
            if let watts = s.watts { tags += "<power>\(watts)</power>" }
            var sensor = ""
            if let hr = s.hr { sensor += "<gpxtpx:hr>\(hr)</gpxtpx:hr>" }
            if let cadence = s.cadence { sensor += "<gpxtpx:cad>\(cadence)</gpxtpx:cad>" }
            if !sensor.isEmpty { tags += "<gpxtpx:TrackPointExtension>\(sensor)</gpxtpx:TrackPointExtension>" }
            let extensions = tags.isEmpty ? "" : "<extensions>\(tags)</extensions>"
            let boundary = s.segment && index > 0 ? "</trkseg><trkseg>\n" : ""
            let time = start + Int64(s.wall * 1e9)
            out += fmt("%@<trkpt lat=\"%.7f\" lon=\"%.7f\"><ele>%.2f</ele><time>%@</time>%@</trkpt>\n",
                       boundary, point[0], point[1], point[2], stamp(time), extensions)
        }
        out += "</trkseg></trk></gpx>\n"
        try Data(out.utf8).write(to: file)
    }
}
