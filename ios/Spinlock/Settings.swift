import Foundation

/**
 * Rider settings in config.json, the same keys and limits as the desktop app's `spinlock/config.py`,
 * so the file can move between them. Kept in the app's private files folder.
 */
struct Settings: Equatable {
    var riderKg: Double = 75.0
    var bikeKg: Double = 8.0
    var ftp: Int? = nil       // watts; nil rides demo workouts at 200 W
    var cda: Double? = nil    // m²; nil estimates it from rider weight

    init(riderKg: Double = 75.0, bikeKg: Double = 8.0, ftp: Int? = nil, cda: Double? = nil) {
        self.riderKg = riderKg
        self.bikeKg = bikeKg
        self.ftp = ftp
        self.cda = cda
    }

    var mass: Double { riderKg + bikeKg }
    var dragArea: Double { cda ?? Settings.estimateCda(riderKg) }

    subscript(key: String) -> Double? {
        switch key {
        case "rider_kg": return riderKg
        case "bike_kg": return bikeKg
        case "ftp": return ftp.map { Double($0) }
        case "cda": return cda
        default: fatalError("unknown setting \(key)")
        }
    }

    func with(_ key: String, _ value: Double?) -> Settings {
        var copy = self
        switch key {
        case "rider_kg":
            guard let value else { fatalError("rider_kg needs a value") }
            copy.riderKg = value
        case "bike_kg":
            guard let value else { fatalError("bike_kg needs a value") }
            copy.bikeKg = value
        case "ftp":
            // Kotlin's Double.toInt(): NaN is 0, out-of-range values saturate.
            copy.ftp = value.map { v in
                v.isNaN ? 0 : (v >= Double(Int.max) ? Int.max : (v <= Double(Int.min) ? Int.min : Int(v)))
            }
        case "cda":
            copy.cda = value
        default:
            fatalError("unknown setting \(key)")
        }
        return copy
    }

    struct Field {
        let label: String
        let unit: String
        let low: Double
        let high: Double
        let whole: Bool
        let optional: Bool
    }

    static let FILE = "config.json"
    static let FALLBACK_CDA = 0.32
    static let MAX_WATTS = 32767.0

    /// The settings in display order (Kotlin's linkedMapOf). Look one up with [field].
    static let FIELDS: [(key: String, value: Field)] = [
        ("rider_kg", Field(label: "Rider weight", unit: "kg", low: 25.0, high: 250.0, whole: false, optional: false)),
        ("bike_kg", Field(label: "Bike weight", unit: "kg", low: 3.0, high: 40.0, whole: false, optional: false)),
        ("ftp", Field(label: "FTP", unit: "W", low: 1.0, high: Settings.MAX_WATTS, whole: true, optional: true)),
        ("cda", Field(label: "CdA", unit: "m²", low: 0.1, high: 1.0, whole: false, optional: true)),
    ]

    /// `FIELDS[key]`: the field for [key], or nil when there is no such setting.
    static func field(_ key: String) -> Field? { FIELDS.first { $0.key == key }?.value }

    private static func frontalArea(_ riderKg: Double) -> Double {
        0.0293 * pow(1.75, 0.725) * pow(riderKg, 0.425) + 0.0604
    }

    /** A rough hoods-position CdA in m² that grows with rider mass (0.32 at 75 kg). */
    static func estimateCda(_ riderKg: Double) -> Double { FALLBACK_CDA * frontalArea(riderKg) / frontalArea(75.0) }

    /** Validates one setting typed as text. Returns nil for an empty optional field. */
    static func check(_ key: String, _ text: String) throws -> Double? {
        guard let f = field(key) else { fatalError("unknown setting \(key)") }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            if f.optional { return nil }
            throw AppError("\(f.label) needs a value.")
        }
        guard let number = Double(trimmed) else { throw AppError("\(f.label) must be a number.") }
        if !number.isFinite || number < f.low || number > f.high || (f.whole && number != number.rounded(.down)) {
            let kind = f.whole ? "a whole number" : "a number"
            throw AppError("\(f.label) must be \(kind) from \(g(f.low)) to \(g(f.high)) \(f.unit).")
        }
        // Kotlin's roundToLong (half up); the value is positive here.
        return f.whole ? number : (number * 1000).rounded(.toNearestOrAwayFromZero) / 1000.0
    }

    /** Python's `{value:g}`: six significant digits without trailing zeros. */
    static func g(_ value: Double) -> String {
        if value == 0 { return "0" }
        if value.isNaN { return "NaN" }
        if value.isInfinite { return value < 0 ? "-Infinity" : "Infinity" }
        // The exact decimal digits of the double, then BigDecimal's HALF_UP rounding to six of them.
        let text = fmt("%.40e", abs(value)).lowercased()
        let parts = text.split(separator: "e")
        guard parts.count == 2 else { return text }
        let digits = Array(parts[0].replacingOccurrences(of: ".", with: "").utf8).map { Int($0) - 48 }
        var exponent = Int(parts[1]) ?? 0
        guard digits.count >= 7 else { return text }
        var mantissa = 0
        for i in 0..<6 { mantissa = mantissa * 10 + digits[i] }
        if digits[6] >= 5 { mantissa += 1 }
        if mantissa == 1_000_000 {
            mantissa = 100_000
            exponent += 1
        }
        // value = mantissa * 10^scale
        var scale = exponent - 5
        while mantissa % 10 == 0 {
            mantissa /= 10
            scale += 1
        }
        var s = String(mantissa)
        if scale >= 0 {
            s += String(repeating: "0", count: scale)
        } else {
            let point = s.count + scale  // digits before the decimal point
            if point > 0 {
                s = String(s.prefix(point)) + "." + String(s.dropFirst(point))
            } else {
                s = "0." + String(repeating: "0", count: -point) + s
            }
        }
        return (value < 0 ? "-" : "") + s
    }

    private static func raw(_ file: URL) throws -> [String: Any] {
        if !FileManager.default.fileExists(atPath: file.path) { return [:] }
        let data = try Data(contentsOf: file)
        let parsed: Any
        do {
            parsed = try JSONSerialization.jsonObject(with: data, options: [])
        } catch {
            throw AppError("Cannot read settings \(file.path): \(error.message). Saving a setting replaces the file.")
        }
        guard let object = parsed as? [String: Any] else {
            throw AppError("Cannot read settings \(file.path): A JSONObject text must begin with '{'. Saving a setting replaces the file.")
        }
        return object
    }

    /// org.json's `get(key).toString()` for a JSON value.
    private static func text(_ value: Any) -> String {
        if let s = value as? String { return s }
        if let n = value as? NSNumber {
            if CFGetTypeID(n as CFTypeRef) == CFBooleanGetTypeID() { return n.boolValue ? "true" : "false" }
            return String(n.doubleValue)
        }
        return "\(value)"
    }

    /** Reads [file]. Missing keys take their defaults; a bad value or file throws AppError. */
    static func load(_ file: URL) throws -> Settings {
        let data = try raw(file)
        var settings = Settings()
        for (key, _) in FIELDS {
            guard let stored = data[key] else { continue }
            let value = stored is NSNull ? "" : text(stored)
            let checked: Double?
            do {
                checked = try check(key, value)
            } catch let e as AppError {
                throw AppError("\(e.message) Saving a setting replaces the file.")
            }
            settings = settings.with(key, checked)
        }
        return settings
    }

    /** Writes [settings] atomically, keeping keys this version does not know about. */
    static func save(_ file: URL, _ settings: Settings) throws {
        var data: [String: Any]
        do { data = try raw(file) } catch is AppError { data = [:] }
        data["rider_kg"] = settings.riderKg
        data["bike_kg"] = settings.bikeKg
        data["ftp"] = settings.ftp.map { $0 as Any } ?? NSNull()
        data["cda"] = settings.cda.map { $0 as Any } ?? NSNull()
        guard JSONSerialization.isValidJSONObject(data) else { throw AppError("Could not replace \(file.path)") }
        var json = try JSONSerialization.data(withJSONObject: data, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        json.append(contentsOf: Array("\n".utf8))
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        let temporary = URL(fileURLWithPath: file.path + ".tmp")
        try json.write(to: temporary)
        if rename(temporary.path, file.path) != 0 { throw AppError("Could not replace \(file.path)") }
    }
}
