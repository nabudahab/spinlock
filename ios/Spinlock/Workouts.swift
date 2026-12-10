import Foundation

/** One timed piece of a workout; a nil power target means free ride (no ERG). */
final class WorkoutStep: CustomStringConvertible {
    let label: String
    let duration: Double
    let startWatts: Double?
    let endWatts: Double?
    let flatRoad: Bool

    init(_ label: String, _ duration: Double, _ startWatts: Double?, _ endWatts: Double?, _ flatRoad: Bool = false) throws {
        guard duration.isFinite && duration > 0 else { throw AppError("Workout step duration must be positive and finite") }
        guard (startWatts == nil) == (endWatts == nil) else { throw AppError("Incomplete power target") }
        for value in [startWatts, endWatts] {
            if let value, !(0.0 <= value && value <= Double(Workouts.MAX_WATTS)) { throw AppError("Power target out of range") }
        }
        self.label = label
        self.duration = duration
        self.startWatts = startWatts
        self.endWatts = endWatts
        self.flatRoad = flatRoad
    }

    var description: String {
        let start = startWatts.map { "\($0)" } ?? "null"
        let end = endWatts.map { "\($0)" } ?? "null"
        return "WorkoutStep(\(label), \(duration) s, \(start)..\(end) W, flatRoad=\(flatRoad))"
    }
}

final class LoadedWorkout {
    let name: String
    let steps: [WorkoutStep]

    init(_ name: String, _ steps: [WorkoutStep]) throws {
        guard !steps.isEmpty && steps.count <= Workouts.MAX_STEPS else {
            throw AppError("Workout must contain between 1 and 10000 steps")
        }
        self.name = name
        self.steps = steps
    }
}

/**
 * FIT and ZWO workout files, the same rules and messages as the desktop app's `spinlock/workouts.py`.
 * The FIT decoder is a minimal hand-written one covering what garmin-fit-sdk gives the desktop app.
 */
enum Workouts {
    static let MAX_STEPS = 10000
    static let MAX_WATTS = 32767  // FTMS target power is signed 16-bit.

    /** [name] is the file's display name (e.g. "join.fit"): its suffix picks the format and its stem is the fallback name. */
    static func load(_ name: String, _ bytes: Data, _ ftp: Int) throws -> LoadedWorkout {
        guard 1...MAX_WATTS ~= ftp else { throw AppError("FTP must be a positive number of watts") }
        // pathlib's suffix/stem: a leading dot or a trailing dot is not a suffix.
        let base: String
        if let slash = name.range(of: "/", options: .backwards) { base = String(name[slash.upperBound...]) } else { base = name }
        let chars = Array(base)
        let dot = chars.lastIndex(of: ".") ?? -1
        let hasSuffix = dot > 0 && dot < chars.count - 1
        let stem = hasSuffix ? String(chars[0..<dot]) : base
        switch hasSuffix ? String(chars[dot...]).lowercased() : "" {
        case ".zwo": return try zwo(stem, bytes, ftp)
        case ".fit": return try fit(stem, bytes, ftp)
        default: throw AppError("Workout must be 'intervals', a .fit file or a .zwo file")
        }
    }

    private static func constant(_ label: String, _ duration: Double, _ power: Double?) throws -> WorkoutStep {
        try WorkoutStep(label, duration, power, power)
    }

    private static func rangeTarget(_ low: Double, _ high: Double) throws -> Double {
        guard 0.0 <= low && low <= high && high <= Double(MAX_WATTS) else { throw AppError("Invalid power range") }
        return (low + high) / 2
    }

    private static func repeatBlock(_ steps: inout [WorkoutStep], _ block: [WorkoutStep], _ count: Int) throws {
        guard !block.isEmpty && count >= 1 else { throw AppError("Invalid workout repeat") }
        // steps + block * count <= MAX_STEPS, without overflow for huge counts.
        let room = MAX_STEPS - steps.count
        guard room >= 0 && count <= room / block.count else { throw AppError("Workout has too many repeated steps") }
        for _ in 0..<count { steps.append(contentsOf: block) }
    }

    // ---------------------------------------------------------------- Python number parsing

    private static let DIGITS = "[0-9](?:_?[0-9])*"
    private static let FLOAT = regex("[+-]?(?:\(DIGITS)(?:\\.(?:\(DIGITS))?)?|\\.\(DIGITS))(?:[eE][+-]?\(DIGITS))?")
    private static let SPECIAL = regex("([+-]?)(inf|infinity|nan)", caseInsensitive: true)
    private static let INT = regex("[+-]?\(DIGITS)")

    private static func regex(_ pattern: String, caseInsensitive: Bool = false) -> NSRegularExpression {
        // The patterns are constants, so a failure here is a programming error.
        try! NSRegularExpression(pattern: "^(?:\(pattern))$", options: caseInsensitive ? [.caseInsensitive] : [])
    }

    private static func matchEntire(_ re: NSRegularExpression, _ s: String) -> NSTextCheckingResult? {
        re.firstMatch(in: s, options: [], range: NSRange(s.startIndex..<s.endIndex, in: s))
    }

    /** Python's float(str): no hex, no Java "1f"/"1d" suffixes. */
    static func pyFloat(_ text: String) throws -> Double {
        let s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if matchEntire(FLOAT, s) != nil, let value = Double(s.replacingOccurrences(of: "_", with: "")) { return value }
        if let m = matchEntire(SPECIAL, s), let sign = Range(m.range(at: 1), in: s), let word = Range(m.range(at: 2), in: s) {
            if s[word].lowercased() == "nan" { return Double.nan }
            return s[sign] == "-" ? -Double.infinity : Double.infinity
        }
        throw AppError("could not convert string to float: '\(text)'")
    }

    /** Python's int(str), saturated to Int's range (beyond it every count here is already too many). */
    static func pyInt(_ text: String) throws -> Int {
        let s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if matchEntire(INT, s) != nil {
            let digits = s.replacingOccurrences(of: "_", with: "")
            if let value = Int(digits) { return value }
            return digits.hasPrefix("-") ? Int.min : Int.max
        }
        throw AppError("invalid literal for int() with base 10: '\(text)'")
    }

    // ---------------------------------------------------------------- ZWO

    fileprivate struct MissingKey: Error { let key: String }

    private static func zwo(_ stem: String, _ bytes: Data, _ ftpWatts: Int) throws -> LoadedWorkout {
        let root = try parseXml(bytes)
        if root.tag != "workout_file" || root.elements().filter({ $0.tag == "workout" }).count != 1 {
            throw AppError("Invalid ZWO workout")
        }
        guard ["bike", "cycling"].contains((root.findText("sportType") ?? "bike").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) else {
            throw AppError("Only cycling workouts are supported")
        }
        guard (root.findText("durationType") ?? "time").trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "time" else {
            throw AppError("Only time-based workouts are supported")
        }
        guard root.find("ftpFemaleOverride") == nil && root.find("ftpMaleOverride") == nil else {
            throw AppError("Gender-specific ZWO FTP overrides are not supported")
        }
        let override = (root.findText("ftpOverride") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let ftp = try (!override.isEmpty ? pyFloat(override) : Double(ftpWatts))
        guard ftp.isFinite && ftp > 0 else { throw AppError("Invalid ZWO FTP") }

        var steps: [WorkoutStep] = []
        guard let workout = root.find("workout") else { throw AppError("Invalid ZWO workout") }
        for element in workout.elements() {
            let attrs = element.attrs
            let tag = element.tag.lowercased()
            func need(_ key: String) throws -> String {
                guard let value = attrs[key] else { throw MissingKey(key: key) }
                return value
            }
            func power(_ key: String) throws -> Double { try pyFloat(try need(key)) * ftp }
            func target(_ key: String, _ low: String, _ high: String) throws -> Double {
                try (attrs[key] != nil ? power(key) : rangeTarget(power(low), power(high)))
            }

            if tag == "textevent" || tag == "textnotification" { continue }
            do {
                switch tag {
                case "intervalst":
                    let block = [
                        try constant("Work", try pyFloat(try need("OnDuration")), try target("OnPower", "PowerOnLow", "PowerOnHigh")),
                        try constant("Recovery", try pyFloat(try need("OffDuration")), try target("OffPower", "PowerOffLow", "PowerOffHigh")),
                    ]
                    try repeatBlock(&steps, block, try pyInt(try need("Repeat")))
                case "warmup", "cooldown", "ramp":
                    // In ZWO PowerLow is the starting power, even for descending ramps.
                    let start = try (attrs["PowerLow"] != nil ? power("PowerLow") : power("Power"))
                    let end = try (attrs["PowerHigh"] != nil ? power("PowerHigh") : power("Power"))
                    steps.append(try WorkoutStep(element.tag, try pyFloat(try need("Duration")), start, end))
                case "steadystate", "solidstate":
                    steps.append(try constant("Steady", try pyFloat(try need("Duration")), try target("Power", "PowerLow", "PowerHigh")))
                case "freeride", "maxeffort":
                    let flatRoad = attrs["FlatRoad"] ?? "0"
                    guard flatRoad == "0" || flatRoad == "1" else { throw AppError("ZWO FlatRoad must be 0 or 1") }
                    steps.append(try WorkoutStep("Free ride", try pyFloat(try need("Duration")), nil, nil, flatRoad == "1"))
                default:
                    throw AppError("Unsupported ZWO step: \(element.tag)")
                }
            } catch let e as MissingKey {
                throw AppError("Missing \(e.key) in ZWO \(element.tag)")
            }
        }
        let name = root.findText("name").flatMap { $0.isEmpty ? nil : $0 } ?? stem
        return try LoadedWorkout(name, steps)
    }

    private static let DOCTYPE: [[UInt8]] = {
        let ascii = Array("<!DOCTYPE".utf8)
        return [ascii, ascii.flatMap { [$0, 0] }, ascii.flatMap { [0, $0] }]  // UTF-8, UTF-16LE, UTF-16BE
    }()

    private static func containsBytes(_ bytes: [UInt8], _ pattern: [UInt8]) -> Bool {
        if bytes.count < pattern.count { return false }
        for i in 0...(bytes.count - pattern.count) where bytes[i] == pattern[0] {
            var all = true
            for j in 1..<pattern.count where bytes[i + j] != pattern[j] {
                all = false
                break
            }
            if all { return true }
        }
        return false
    }

    /// ElementTree's view of an element: "{uri}local" tags, text before the first child, no xmlns attributes.
    fileprivate final class XmlElement {
        let tag: String
        let attrs: [String: String]
        var children: [XmlElement] = []
        var text = ""

        init(_ tag: String, _ attrs: [String: String]) {
            self.tag = tag
            self.attrs = attrs
        }

        func elements() -> [XmlElement] { children }

        func find(_ tag: String) -> XmlElement? { children.first { $0.tag == tag } }

        func findText(_ tag: String) -> String? { find(tag)?.text }
    }

    /// Builds the element tree from XMLParser events, resolving namespace prefixes itself.
    fileprivate final class XmlBuilder: NSObject, XMLParserDelegate {
        var root: XmlElement?
        private var stack: [XmlElement] = []
        private var scopes: [[String: String]] = [[:]]  // prefix ("" for the default) to namespace URI

        private func resolve(_ qualified: String, element: Bool) -> String {
            let scope = scopes.last ?? [:]
            if let colon = qualified.firstIndex(of: ":") {
                let prefix = String(qualified[..<colon])
                let local = String(qualified[qualified.index(after: colon)...])
                if let uri = scope[prefix] { return "{\(uri)}\(local)" }
                return qualified
            }
            // Unprefixed attributes have no namespace; unprefixed elements take the default one.
            if element, let uri = scope[""], !uri.isEmpty { return "{\(uri)}\(qualified)" }
            return qualified
        }

        func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?,
                    qualifiedName qName: String?, attributes attributeDict: [String: String] = [:]) {
            var scope = scopes.last ?? [:]
            for (key, value) in attributeDict {
                if key == "xmlns" {
                    scope[""] = value
                } else if key.hasPrefix("xmlns:") {
                    scope[String(key.dropFirst(6))] = value
                }
            }
            scopes.append(scope)
            var attrs: [String: String] = [:]
            for (key, value) in attributeDict where key != "xmlns" && !key.hasPrefix("xmlns:") {
                attrs[resolve(key, element: false)] = value
            }
            let element = XmlElement(resolve(elementName, element: true), attrs)
            if let parent = stack.last { parent.children.append(element) } else if root == nil { root = element }
            stack.append(element)
        }

        func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
            _ = stack.popLast()
            _ = scopes.popLast()
        }

        private func append(_ text: String) {
            guard let current = stack.last, current.children.isEmpty else { return }
            current.text += text
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) { append(string) }

        func parser(_ parser: XMLParser, foundCDATA CDATABlock: Data) {  // CDATA sections are text too
            append(String(decoding: CDATABlock, as: UTF8.self))
        }
    }

    private static func parseXml(_ bytes: Data) throws -> XmlElement {
        // No DTDs at all, so no entity expansion or external fetches.
        let raw = [UInt8](bytes)
        if DOCTYPE.contains(where: { containsBytes(raw, $0) }) { throw AppError("Invalid ZWO file: DOCTYPE is not allowed") }
        let parser = XMLParser(data: bytes)
        parser.shouldProcessNamespaces = false
        parser.shouldReportNamespacePrefixes = false
        parser.shouldResolveExternalEntities = false
        let builder = XmlBuilder()
        parser.delegate = builder
        if !parser.parse() {
            let reason = parser.parserError.map { $0.localizedDescription } ?? "not well-formed"
            throw AppError("Invalid ZWO file: \(reason)")
        }
        guard let root = builder.root else { throw AppError("Invalid ZWO file: no root element") }
        return root
    }

    // ---------------------------------------------------------------- FIT

    /// A decoded FIT field value, like garmin-fit-sdk's: an integer, a float, a string or an array of them.
    fileprivate enum FitValue: Equatable {
        case int(Int64)
        case double(Double)
        case string(String)
        case list([FitValue?])

        var long: Int64? {
            if case .int(let value) = self { return value }
            return nil
        }
    }

    // Profile enum names, so messages read like garmin-fit-sdk's string values.
    private static let DURATION_TYPES: [String?] = [
        "time", "distance", "hr_less_than", "hr_greater_than", "calories", "open", "repeat_until_steps_cmplt",
        "repeat_until_time", "repeat_until_distance", "repeat_until_calories", "repeat_until_hr_less_than",
        "repeat_until_hr_greater_than", "repeat_until_power_less_than", "repeat_until_power_greater_than",
        "power_less_than", "power_greater_than", "training_peaks_tss", "repeat_until_power_last_lap_less_than",
        "repeat_until_max_power_last_lap_less_than", "power_3s_less_than", "power_10s_less_than",
        "power_30s_less_than", "power_3s_greater_than", "power_10s_greater_than", "power_30s_greater_than",
        "power_lap_less_than", "power_lap_greater_than", "repeat_until_training_peaks_tss", "repetition_time", "reps",
        nil, "time_only",
    ]
    private static let TARGET_TYPES: [String?] = [
        "speed", "heart_rate", "open", "cadence", "power", "grade", "resistance", "power_3s", "power_10s",
        "power_30s", "power_lap", "swim_stroke", "speed_lap", "heart_rate_lap",
    ]
    private static let INTENSITIES: [String?] = ["active", "rest", "warmup", "cooldown", "recovery", "interval", "other"]

    private static let FILE_ID = 0
    private static let WORKOUT = 26
    private static let WORKOUT_STEP = 27
    private static let TIME: Int64 = 0
    private static let REPEAT_UNTIL_STEPS_CMPLT: Int64 = 6
    private static let HEART_RATE: Int64 = 1
    private static let POWER: Int64 = 4

    /** The SDK's value for an enum field: its profile name, or the number when the profile has none. */
    private static func enumValue(_ value: FitValue?, _ names: [String?]) -> FitValue? {
        if let v = value?.long, v >= 0, v < Int64(names.count), let name = names[Int(v)] { return .string(name) }
        return value
    }

    private static func pyStr(_ value: FitValue?) -> String {
        guard let value else { return "None" }
        switch value {
        case .int(let v): return String(v)
        case .double(let v): return String(v)
        case .string(let s): return s
        case .list(let items):
            return "[" + items.map { item -> String in
                if case .string(let s)? = item { return "'\(s)'" }
                return pyStr(item)
            }.joined(separator: ", ") + "]"
        }
    }

    private static func truthy(_ value: FitValue?) -> Bool {
        guard let value else { return false }
        switch value {
        case .string(let s): return !s.isEmpty
        case .int(let v): return v != 0
        case .double(let v): return v != 0.0
        case .list(let items): return !items.isEmpty
        }
    }

    private static func heartRateLabel(_ step: [Int: FitValue]) throws -> String {
        // FIT reserves 0–100 for %HRmax and offsets absolute BPM by 100.
        let zone = step[4]?.long ?? 0  // target_hr_zone
        let lowRaw = step[5]?.long  // custom_target_heart_rate_low
        let highRaw = step[6]?.long
        if zone > 0 {
            guard (lowRaw == nil || lowRaw == 0) && (highRaw == nil || highRaw == 0) else {
                throw AppError("FIT heart-rate zone conflicts with custom range")
            }
            return "HR zone \(zone)"
        }
        guard var low = lowRaw, var high = highRaw, 0 <= low && low <= high else {
            throw AppError("FIT heart-rate target needs a valid range")
        }
        guard !(low <= 100 && 100 < high) else { throw AppError("Mixed FIT heart-rate %HRmax and BPM range") }
        let unit: String
        if high <= 100 {
            unit = "% HRmax"
        } else {
            low -= 100
            high -= 100
            unit = "bpm"
        }
        guard !(high == 0 || (unit == "bpm" && high > 255)) else { throw AppError("Invalid FIT heart-rate target") }
        return "HR \(low == high ? "\(low)" : "\(low)-\(high)") \(unit)"
    }

    private static func fit(_ stem: String, _ bytes: Data, _ ftp: Int) throws -> LoadedWorkout {
        let messages: [Int: [[Int: FitValue]]]
        do {
            messages = try FitDecoder([UInt8](bytes)).read()
        } catch let e as FitError {
            throw AppError("Invalid FIT file: \(e.message)")
        }
        let files = messages[FILE_ID] ?? []
        let workouts = messages[WORKOUT] ?? []
        var raw: [[Int: FitValue]] = messages[WORKOUT_STEP] ?? []
        if files.count != 1 || files[0][0]?.long != 5 || workouts.count != 1 {  // file_id.type == workout
            throw AppError("FIT file is not a single workout")
        }
        let workout = workouts[0]
        guard workout[4]?.long == 2 else { throw AppError("Only cycling FIT workouts are supported") }  // sport == cycling
        guard workout[6]?.long == Int64(raw.count) else { throw AppError("FIT workout step count does not match") }  // num_valid_steps
        guard raw.count <= MAX_STEPS else { throw AppError("Too many FIT workout steps") }
        raw = raw.sorted { ($0[254]?.long ?? -1) < ($1[254]?.long ?? -1) }  // message_index
        guard raw.indices.allSatisfy({ raw[$0][254]?.long == Int64($0) }) else { throw AppError("Invalid FIT workout step indices") }

        // https://developer.garmin.com/fit/cookbook/encoding-workout-files/
        // FIT custom targets reserve 0–1000 for %FTP; larger values encode watts + 1000.
        func watts(_ value: Int64) -> Double { value > 1000 ? Double(value - 1000) : Double(Int64(ftp) &* value) / 100.0 }

        var steps: [WorkoutStep] = []
        var starts: [Int] = []
        for (index, step) in raw.enumerated() {
            starts.append(steps.count)
            let durationRaw = step[1]
            let targetRaw = step[3]
            let durationType = enumValue(durationRaw, DURATION_TYPES)
            let target = enumValue(targetRaw, TARGET_TYPES)
            if durationRaw?.long == REPEAT_UNTIL_STEPS_CMPLT {
                let start = step[2]?.long  // duration_step
                let count = step[4]?.long  // repeat_steps
                guard let start, 0 <= start && start < Int64(index), let count, count >= 1 else {
                    throw AppError("Invalid FIT repeat")
                }
                if count > 1 { try repeatBlock(&steps, Array(steps[starts[Int(start)]...]), Int(count - 1)) }
                continue
            }
            guard durationRaw?.long == TIME else { throw AppError("Unsupported FIT duration: \(pyStr(durationType))") }
            guard let durationMs = step[2]?.long else { throw AppError("FIT step missing duration") }  // duration_time, scale 1000
            let duration = Double(durationMs) / 1000.0
            let label: String
            if let name = step[0], truthy(name) {
                label = pyStr(name)
            } else if let intensity = step[7] {
                label = capitalize(pyStr(enumValue(intensity, INTENSITIES)))
            } else {
                label = "Steady"
            }
            let secondary = enumValue(step[19], TARGET_TYPES)
            guard secondary == nil || secondary == .string("open") || secondary == .string("cadence") else {
                throw AppError("Unsupported FIT secondary target: \(pyStr(secondary))")
            }
            switch targetRaw?.long ?? -1 {
            case 2:  // open
                steps.append(try constant("Free ride", duration, nil))
            case HEART_RATE:
                let guidance = try heartRateLabel(step)
                steps.append(try constant("\(label) / \(guidance)", duration, nil))
            case POWER:
                let zone = step[4]  // target_power_zone
                let low = step[5]?.long  // custom_target_power_low
                let high = step[6]?.long
                guard !truthy(zone), let low, let high else {
                    throw AppError("FIT power-zone target needs an explicit power range")
                }
                steps.append(try constant(label, duration, try rangeTarget(watts(low), watts(high))))
            default:
                throw AppError("Unsupported FIT target: \(pyStr(target))")
            }
        }
        let name = workout[8].flatMap { truthy($0) ? pyStr($0) : nil } ?? stem  // wkt_name
        return try LoadedWorkout(name, steps)
    }

    /** Python's str.capitalize(). */
    private static func capitalize(_ s: String) -> String {
        s.isEmpty ? s : s.prefix(1).uppercased() + s.dropFirst().lowercased()
    }

    fileprivate struct FitError: Error {
        let message: String
        init(_ message: String) { self.message = message }
    }

    fileprivate struct Definition {
        let global: Int
        let bigEndian: Bool
        let fields: [(number: Int, size: Int, baseType: Int)]
        let developerBytes: Int
    }

    /**
     * Minimal FIT reader: header and file CRCs, definition and data messages (normal and compressed-timestamp
     * headers), developer fields skipped. Keeps file_id, workout and workout_step messages as field number →
     * value, where invalid values are absent like in garmin-fit-sdk.
     */
    fileprivate final class FitDecoder {
        private let data: [UInt8]
        private var messages: [Int: [[Int: FitValue]]] = [:]

        init(_ data: [UInt8]) { self.data = data }

        func read() throws -> [Int: [[Int: FitValue]]] {
            var pos = 0
            repeat {  // FIT files may be chained
                pos = try readFile(pos)
            } while pos < data.count
            return messages
        }

        private func u8(_ at: Int) -> Int { Int(data[at]) }
        private func u16le(_ at: Int) -> Int { u8(at) | (u8(at + 1) << 8) }

        private func readFile(_ start: Int) throws -> Int {
            if data.count - start < 12 { throw FitError("file is too short for a FIT header") }
            let headerSize = u8(start)
            if headerSize != 12 && headerSize != 14 { throw FitError("invalid header size \(headerSize)") }
            if data.count - start < headerSize + 2 { throw FitError("file is too short for a FIT header") }
            if Array(data[(start + 8)..<(start + 12)]) != Array(".FIT".utf8) { throw FitError("missing .FIT signature") }
            let dataSize = u16le(start + 4) | (u16le(start + 6) << 16)
            let end = start + headerSize + dataSize
            if end + 2 > data.count { throw FitError("file is shorter than its header says") }
            if headerSize == 14 {
                let headerCrc = u16le(start + 12)
                if headerCrc != 0 && headerCrc != FitDecoder.crc(data, start, start + 12) { throw FitError("header CRC mismatch") }
            }
            if FitDecoder.crc(data, start, end) != u16le(end) { throw FitError("file CRC mismatch") }
            try readRecords(start + headerSize, end)
            return end + 2
        }

        private func readRecords(_ start: Int, _ end: Int) throws {
            var definitions = [Definition?](repeating: nil, count: 16)
            var pos = start
            func need(_ count: Int) throws {
                if end - pos < count { throw FitError("record runs past the end of the data") }
            }
            while pos < end {
                let header = u8(pos)
                pos += 1
                let local: Int
                if header & 0x80 != 0 {
                    local = (header >> 5) & 0x03  // compressed timestamp
                } else if header & 0x40 != 0 {  // definition
                    try need(5)
                    let arch = u8(pos + 1)
                    if arch > 1 { throw FitError("invalid architecture \(arch)") }
                    let bigEndian = arch == 1
                    let global = bigEndian ? (u8(pos + 2) << 8) | u8(pos + 3) : u16le(pos + 2)
                    let count = u8(pos + 4)
                    pos += 5
                    try need(count * 3)
                    let at = pos
                    let fields = (0..<count).map { (number: u8(at + $0 * 3), size: u8(at + $0 * 3 + 1), baseType: u8(at + $0 * 3 + 2)) }
                    pos += count * 3
                    var developerBytes = 0
                    if header & 0x20 != 0 {
                        try need(1)
                        let devCount = u8(pos)
                        pos += 1
                        try need(devCount * 3)
                        for i in 0..<devCount { developerBytes += u8(pos + i * 3 + 1) }
                        pos += devCount * 3
                    }
                    definitions[header & 0x0F] = Definition(global: global, bigEndian: bigEndian, fields: fields, developerBytes: developerBytes)
                    continue
                } else {
                    local = header & 0x0F
                }
                guard let definition = definitions[local] else {
                    throw FitError("data message without a definition for local type \(local)")
                }
                let keep = definition.global == Workouts.FILE_ID || definition.global == Workouts.WORKOUT || definition.global == Workouts.WORKOUT_STEP
                var values: [Int: FitValue] = [:]
                for field in definition.fields {
                    try need(field.size)
                    if keep, let v = value(pos, field.size, field.baseType, definition.bigEndian) { values[field.number] = v }
                    pos += field.size
                }
                try need(definition.developerBytes)
                pos += definition.developerBytes
                if keep { messages[definition.global, default: []].append(values) }
            }
        }

        private func value(_ at: Int, _ size: Int, _ baseType: Int, _ bigEndian: Bool) -> FitValue? {
            if size == 0 { return nil }
            let type = baseType & 0x1F
            if type == 0x07 {  // string, NUL-terminated UTF-8
                var length = 0
                while length < size && data[at + length] != 0 { length += 1 }
                let text = String(decoding: data[at..<(at + length)], as: UTF8.self)
                return text.isEmpty ? nil : .string(text)
            }
            let known = FitDecoder.BASE_TYPES[type]
            var (width, signed, invalid) = known ?? FitDecoder.BASE_TYPES[0x0D]!
            var isByte = type == 0x0D || known == nil
            if size % width != 0 {  // not a whole number of elements: read it as bytes
                width = 1; signed = false; invalid = 0xFF; isByte = true
            }
            let raw: [UInt64] = (0..<(size / width)).map { index in
                var bits: UInt64 = 0
                for i in 0..<width {
                    let b = UInt64(data[at + index * width + (bigEndian ? width - 1 - i : i)])
                    bits |= b << UInt64(8 * i)
                }
                return bits
            }
            let values: [FitValue?]
            if isByte {
                if raw.allSatisfy({ $0 == 0xFF }) { return nil }  // a byte field is invalid only when every byte is 0xFF
                values = raw.map { FitValue.int(Int64(bitPattern: $0)) }
            } else {
                values = raw.map { bits -> FitValue? in
                    if bits == UInt64(bitPattern: invalid) { return nil }
                    if type == 0x08 { return .double(Double(Float(bitPattern: UInt32(truncatingIfNeeded: bits)))) }
                    if type == 0x09 { return .double(Double(bitPattern: bits)) }
                    if signed && width < 8 {
                        let shift = Int64(64 - 8 * width)
                        return .int(Int64(bitPattern: bits << UInt64(shift)) >> shift)
                    }
                    return .int(Int64(bitPattern: bits))
                }
            }
            if values.allSatisfy({ $0 == nil }) { return nil }
            return values.count == 1 ? values[0] : FitValue.list(values)
        }

        // base type number → (size, signed, invalid bits)
        private static let BASE_TYPES: [Int: (Int, Bool, Int64)] = [
            0x00: (1, false, 0xFF),                 // enum
            0x01: (1, true, 0x7F),                  // sint8
            0x02: (1, false, 0xFF),                 // uint8
            0x03: (2, true, 0x7FFF),                // sint16
            0x04: (2, false, 0xFFFF),               // uint16
            0x05: (4, true, 0x7FFF_FFFF),           // sint32
            0x06: (4, false, 0xFFFF_FFFF),          // uint32
            0x08: (4, false, 0xFFFF_FFFF),          // float32
            0x09: (8, false, -1),                   // float64
            0x0A: (1, false, 0),                    // uint8z
            0x0B: (2, false, 0),                    // uint16z
            0x0C: (4, false, 0),                    // uint32z
            0x0D: (1, false, 0xFF),                 // byte
            0x0E: (8, true, 0x7FFF_FFFF_FFFF_FFFF), // sint64
            0x0F: (8, false, -1),                   // uint64
            0x10: (8, false, 0),                    // uint64z
        ]

        private static let CRC_TABLE: [Int] = [
            0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
            0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
        ]

        /** Garmin's FIT CRC-16 over data[from, to). */
        static func crc(_ data: [UInt8], _ from: Int, _ to: Int) -> Int {
            var crc = 0
            for i in from..<to {
                let byte = Int(data[i])
                var tmp = CRC_TABLE[crc & 0xF]
                crc = (crc >> 4) & 0x0FFF
                crc = crc ^ tmp ^ CRC_TABLE[byte & 0xF]
                tmp = CRC_TABLE[crc & 0xF]
                crc = (crc >> 4) & 0x0FFF
                crc = crc ^ tmp ^ CRC_TABLE[(byte >> 4) & 0xF]
            }
            return crc
        }
    }
}
