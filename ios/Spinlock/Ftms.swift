import Foundation

/** A Bluetooth or FTMS failure worth showing the rider (`bluetooth.TrainerError`). */
struct TrainerError: LocalizedError, CustomStringConvertible {
    let message: String
    let cause: Error?
    init(_ message: String, cause: Error? = nil) {
        self.message = message
        self.cause = cause
    }
    var errorDescription: String? { message }
    var description: String { message }
}

/** A device seen in a scan. [roles] holds "trainer" and/or "heart-rate". [address] is the peripheral's UUID string. */
final class Device {
    let name: String
    let address: String
    let roles: [String]
    init(name: String, address: String, roles: [String]) {
        self.name = name
        self.address = address
        self.roles = roles
    }
}

/**
 * The FTMS and Heart Rate Service protocol, without any Bluetooth calls, so the unit tests
 * cover it (`spinlock/bluetooth.py`). Spec: Bluetooth SIG Fitness Machine Service 1.0.1.
 */
enum Ftms {
    /// A 16-bit SIG UUID on the Bluetooth base UUID, as lowercase 128-bit text (Kotlin's UUID.toString()).
    private static func uuid(_ number: Int) -> String { fmt("0000%04x-0000-1000-8000-00805f9b34fb", number) }

    static let SERVICE = uuid(0x1826)      // Fitness Machine Service
    static let HEART_RATE = uuid(0x180D)   // Heart Rate Service
    static let BIKE_DATA = uuid(0x2AD2)    // Indoor Bike Data
    static let FEATURE = uuid(0x2ACC)      // Fitness Machine Feature bitmask
    static let CONTROL = uuid(0x2AD9)      // Fitness Machine Control Point (write/indicate)
    static let STATUS = uuid(0x2ADA)       // Fitness Machine Status notifications
    static let POWER_RANGE = uuid(0x2AD8)  // Supported Power Range (min, max, increment)
    static let HR_DATA = uuid(0x2A37)      // Heart Rate Measurement
    static let CCCD = uuid(0x2902)         // Client Characteristic Configuration descriptor

    static let IO_TIMEOUT_MS: Int64 = 8000
    static let SCAN_MS: Int64 = 5000
    static let STALE_MS: Int64 = 5000

    // Control Point opcodes (FTMS 1.0.1, Table 4.15)
    static let OP_REQUEST_CONTROL = 0x00
    static let OP_SET_POWER = 0x05
    static let OP_START_RESUME = 0x07
    static let OP_STOP_PAUSE = 0x08
    static let OP_SET_SIMULATION = 0x11
    static let OP_RESPONSE = 0x80
    static let STATUS_CONTROL_LOST = 0xFF

    static let REQUEST_CONTROL: [UInt8] = [UInt8(OP_REQUEST_CONTROL)]
    static let START_RESUME: [UInt8] = [UInt8(OP_START_RESUME)]
    static let STOP: [UInt8] = [UInt8(OP_STOP_PAUSE), 1]
    static let PAUSE: [UInt8] = [UInt8(OP_STOP_PAUSE), 2]

    static let ERRORS: [Int: String] = [2: "not supported", 3: "invalid parameter", 4: "operation failed", 5: "control not permitted"]

    // Indoor Bike Data optional fields: flag bit, size in bytes, name or nil.
    private static let BIKE_FIELDS: [(bit: Int, size: Int, name: String?)] = [
        (1, 2, nil), (2, 2, "cadence"), (3, 2, nil),
        (4, 3, nil), (5, 2, nil), (6, 2, "power"), (7, 2, nil),
        (8, 5, nil), (9, 1, "hr"), (10, 1, nil), (11, 2, nil),
        (12, 2, nil),
    ]

    /** The fields present in one Indoor Bike Data notification. Throws AppError if truncated. */
    static func parseBikeData(_ data: [UInt8]) throws -> [String: Double] {
        guard data.count >= 2 else { throw AppError("Truncated indoor bike data") }
        let flags = Int(data[0]) | (Int(data[1]) << 8)
        // Bit 0 clear means instantaneous speed (uint16) follows the flags.
        var offset = flags & 1 != 0 ? 2 : 4
        var result: [String: Double] = [:]
        for (bit, size, name) in BIKE_FIELDS {
            if flags & (1 << bit) == 0 { continue }
            guard offset + size <= data.count else { throw AppError("Truncated indoor bike data") }
            if let name {
                var raw = 0
                for i in stride(from: size - 1, through: 0, by: -1) { raw = (raw << 8) | Int(data[offset + i]) }
                if name == "power" && raw >= 0x8000 { raw -= 0x10000 }
                result[name] = name == "cadence" ? Double(raw) / 2.0 : Double(raw)
            }
            offset += size
        }
        guard offset <= data.count else { throw AppError("Truncated indoor bike data") }
        return result
    }

    /** Beats per minute, or nil when the strap reports no skin contact. */
    static func parseHeartRate(_ data: [UInt8]) throws -> Int? {
        guard !data.isEmpty else { throw AppError("Empty heart rate measurement") }
        let flags = Int(data[0])
        let size = flags & 1 != 0 ? 2 : 1
        guard data.count >= 1 + size else { throw AppError("Truncated heart rate measurement") }
        if flags & 0x06 == 0x04 { return nil }  // contact supported but not detected
        return size == 2 ? Int(data[1]) | (Int(data[2]) << 8) : Int(data[1])
    }

    /** The target-setting feature bits from the 8-byte Fitness Machine Feature value. */
    static func targetFeatures(_ data: [UInt8]) throws -> Int64 {
        if data.count != 8 { throw TrainerError("unpack requires a buffer of 8 bytes") }
        return Int64(data[4]) | (Int64(data[5]) << 8) | (Int64(data[6]) << 16) | (Int64(data[7]) << 24)
    }

    static func canErg(_ target: Int64) -> Bool { target & (1 << 3) != 0 }
    static func canSimulate(_ target: Int64) -> Bool { target & (1 << 13) != 0 }

    /** Minimum, maximum and increment in watts from the Supported Power Range value. */
    static func powerRange(_ data: [UInt8]) throws -> [Int] {
        if data.count != 6 { throw TrainerError("unpack requires a buffer of 6 bytes") }
        func u16(_ at: Int) -> UInt16 { UInt16(data[at]) | (UInt16(data[at + 1]) << 8) }
        let minimum = Int(Int16(bitPattern: u16(0)))
        let maximum = Int(Int16(bitPattern: u16(2)))
        let step = Int(u16(4))
        if minimum > maximum || step == 0 { throw TrainerError("Invalid power range") }
        return [minimum, maximum, step]
    }

    /** The nearest advertised power step; rejects out-of-range watts (`Trainer.supported_power`). */
    static func supportedPower(_ range: [Int], _ watts: Double) throws -> Int {
        guard range.count == 3, range[2] != 0 else { throw TrainerError("Invalid power range") }
        let minimum = range[0], maximum = range[1], step = range[2]
        if !watts.isFinite || watts < Double(minimum) || watts > Double(maximum) {
            throw TrainerError("Target power must be between \(minimum) and \(maximum) W.")
        }
        // Math.rint: halves go to the even neighbour.
        let index = Int(min(Double((maximum - minimum) / step), ((watts - Double(minimum)) / Double(step)).rounded(.toNearestOrEven)))
        return minimum + step * index
    }

    static func setPower(_ watts: Int) -> [UInt8] {
        let value = UInt16(truncatingIfNeeded: watts)
        return [UInt8(OP_SET_POWER), UInt8(value & 0xFF), UInt8(value >> 8)]
    }

    /** Simulation parameters: wind 0, grade in 0.01 %, Crr 0.0040 and wind resistance 0.51 kg/m. */
    static func setGrade(_ fraction: Double) throws -> [UInt8] {
        if !fraction.isFinite || fraction < -3.2768 || fraction > 3.2767 { throw TrainerError("Grade outside FTMS representable range.") }
        return simulation(Int((fraction * 10_000).rounded(.toNearestOrEven)), 40, 51)
    }

    static func simulation(_ grade: Int, _ crr: Int, _ cw: Int) -> [UInt8] {
        let g = UInt16(truncatingIfNeeded: grade)
        return [UInt8(OP_SET_SIMULATION), 0, 0, UInt8(g & 0xFF), UInt8(g >> 8),
                UInt8(truncatingIfNeeded: crr), UInt8(truncatingIfNeeded: cw)]
    }

    /**
     * The load to leave a trainer at when control ends: the lowest non-negative power, or a flat road.
     * "erg" needs the trainer's power range.
     */
    static func neutral(_ mode: String?, _ range: [Int]?) throws -> [UInt8]? {
        switch mode {
        case "erg":
            guard let range, range.count == 3, range[2] > 0 else { throw TrainerError("Invalid power range") }
            let minimum = range[0], maximum = range[1], step = range[2]
            let index = min((maximum - minimum) / step, Int((Double(max(0, -minimum)) / Double(step)).rounded(.up)))
            return setPower(minimum + index * step)
        case "sim":
            return simulation(0, 0, 0)
        default:
            return nil
        }
    }
}
