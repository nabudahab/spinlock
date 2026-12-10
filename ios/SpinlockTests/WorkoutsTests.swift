import XCTest
@testable import Spinlock

/** A FIT field value: base type, size in bytes, and an integer or a string. */
fileprivate struct F {
    enum Value { case long(Int64), string(String) }
    let baseType: Int
    let size: Int
    let value: Value
}

/// Kotlin's `map + map`: the right-hand entries win.
fileprivate func + (lhs: [Int: F], rhs: [Int: F]) -> [Int: F] { lhs.merging(rhs) { $1 } }

fileprivate func enumF(_ value: Int64) -> F { F(baseType: 0x00, size: 1, value: .long(value)) }
fileprivate func u16(_ value: Int64) -> F { F(baseType: 0x84, size: 2, value: .long(value)) }
fileprivate func u32(_ value: Int64) -> F { F(baseType: 0x86, size: 4, value: .long(value)) }
fileprivate func string(_ value: String) -> F { F(baseType: 0x07, size: Array(value.utf8).count + 1, value: .string(value)) }

fileprivate let WORKOUT: Int64 = 5  // file
fileprivate let CYCLING: Int64 = 2  // sport
fileprivate let TIME: Int64 = 0, DISTANCE: Int64 = 1, REPEAT: Int64 = 6  // wkt_step_duration
fileprivate let SPEED: Int64 = 0, HEART_RATE: Int64 = 1, OPEN: Int64 = 2, POWER: Int64 = 4  // wkt_step_target
fileprivate let ACTIVE: Int64 = 0, WARMUP: Int64 = 2, RECOVERY: Int64 = 4  // intensity

/** A tiny FIT encoder: one definition before every data message. */
fileprivate final class FitWriter {
    private let bigEndian: Bool
    private var records: [UInt8] = []

    init(bigEndian: Bool = false) { self.bigEndian = bigEndian }

    private func write(_ value: Int) { records.append(UInt8(truncatingIfNeeded: value)) }

    func message(_ global: Int, _ fields: [Int: F], local: Int = 0, timeOffset: Int? = nil, developer: [UInt8]? = nil) {
        let numbers = fields.keys.sorted()
        write(0x40 | (developer != nil ? 0x20 : 0) | local)
        write(0)
        write(bigEndian ? 1 : 0)
        number(Int64(global), 2)
        write(fields.count)
        for num in numbers {
            let f = fields[num]!
            write(num); write(f.size); write(f.baseType)
        }
        if let developer {
            write(1); write(0); write(developer.count); write(0)
        }
        if let timeOffset {
            write(0x80 | (local << 5) | (timeOffset & 0x1F))
        } else {
            write(local)
        }
        for num in numbers {
            switch fields[num]!.value {
            case .string(let v): records.append(contentsOf: Array(v.utf8) + [0])
            case .long(let v): number(v, fields[num]!.size)
            }
        }
        if let developer { records.append(contentsOf: developer) }
    }

    private func number(_ value: Int64, _ size: Int) {
        for i in 0..<size {
            write(Int((value >> Int64(8 * (bigEndian ? size - 1 - i : i))) & 0xFF))
        }
    }

    func bytes(_ headerSize: Int = 14) -> Data {
        let data = records
        var header = [UInt8](repeating: 0, count: headerSize)
        header[0] = UInt8(headerSize)
        header[1] = 0x20
        FitWriter.le(&header, 2, 2132, 2)
        FitWriter.le(&header, 4, Int64(data.count), 4)
        header.replaceSubrange(8..<12, with: Array(".FIT".utf8))
        if headerSize == 14 { FitWriter.le(&header, 12, Int64(FitWriter.crc(Array(header[0..<12]))), 2) }
        let body = header + data
        var check = [UInt8](repeating: 0, count: 2)
        FitWriter.le(&check, 0, Int64(FitWriter.crc(body)), 2)
        return Data(body + check)
    }

    static func le(_ into: inout [UInt8], _ at: Int, _ value: Int64, _ size: Int) {
        for i in 0..<size { into[at + i] = UInt8(truncatingIfNeeded: value >> Int64(8 * i)) }
    }

    /** Bitwise CRC-16/ARC, independent of the decoder's nibble table. */
    static func crc(_ bytes: [UInt8]) -> Int {
        var crc = 0
        for b in bytes {
            crc ^= Int(b)
            for _ in 0..<8 { crc = crc & 1 != 0 ? (crc >> 1) ^ 0xA001 : crc >> 1 }
        }
        return crc
    }
}

// Raw uint32 duration_value is milliseconds. Absolute watts have +1000.
fileprivate let warmup: [Int: F] = [1: enumF(TIME), 2: u32(60000), 3: enumF(POWER), 4: u32(0),
                                    5: u32(1050), 6: u32(1150), 7: enumF(WARMUP)]
fileprivate let work: [Int: F] = warmup + [2: u32(20000), 5: u32(110), 6: u32(120), 7: enumF(ACTIVE)]
fileprivate let recovery: [Int: F] = warmup + [2: u32(10000), 5: u32(55), 6: u32(55), 7: enumF(RECOVERY)]
fileprivate let repeatStep: [Int: F] = [1: enumF(REPEAT), 2: u32(1), 3: enumF(OPEN), 4: u32(3)]
fileprivate let freeRide: [Int: F] = [1: enumF(TIME), 2: u32(40000), 3: enumF(OPEN)]

/** Workout files against the desktop app's `tests/test_workouts.py`. */
final class WorkoutsTests: XCTestCase {
    private struct Expected {
        let label: String
        let duration: Double
        let start: Double?
        let end: Double?
        let flatRoad: Bool

        init(_ label: String, _ duration: Double, _ start: Double?, flatRoad: Bool = false) {
            self.init(label, duration, start, start, flatRoad: flatRoad)
        }

        init(_ label: String, _ duration: Double, _ start: Double?, _ end: Double?, flatRoad: Bool = false) {
            self.label = label
            self.duration = duration
            self.start = start
            self.end = end
            self.flatRoad = flatRoad
        }
    }

    private func assertSteps(_ expected: [Expected], _ workout: LoadedWorkout, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(expected.count, workout.steps.count, file: file, line: line)
        for (want, got) in zip(expected, workout.steps) {
            XCTAssertEqual(want.label, got.label, file: file, line: line)
            XCTAssertEqual(want.duration, got.duration, accuracy: 1e-9, file: file, line: line)
            if let start = want.start {
                XCTAssertEqual(start, got.startWatts ?? .nan, accuracy: 1e-9, file: file, line: line)
            } else {
                XCTAssertNil(got.startWatts, file: file, line: line)
            }
            if let end = want.end {
                XCTAssertEqual(end, got.endWatts ?? .nan, accuracy: 1e-9, file: file, line: line)
            } else {
                XCTAssertNil(got.endWatts, file: file, line: line)
            }
            XCTAssertEqual(want.flatRoad, got.flatRoad, file: file, line: line)
        }
    }

    /// The AppError message loading [bytes] gives.
    private func loadError(_ name: String, _ bytes: Data, _ ftp: Int = 200, file: StaticString = #filePath, line: UInt = #line) -> String {
        do {
            _ = try Workouts.load(name, bytes, ftp)
        } catch let e as AppError {
            return e.message
        } catch {
            XCTFail("expected AppError, got \(error)", file: file, line: line)
            return ""
        }
        XCTFail("expected AppError to be thrown", file: file, line: line)
        return ""
    }

    private func total(_ workout: LoadedWorkout) -> Double { workout.steps.reduce(0.0) { $0 + $1.duration } }

    // ---------------------------------------------------------------- ZWO

    private func zwo(_ body: String, _ metadata: String = "") -> Data {
        Data("<workout_file><name>JOIN test</name><sportType>bike</sportType>\(metadata)<workout>\(body)</workout></workout_file>".utf8)
    }

    func testZwoRampIntervalsRangeAndFreeRide() throws {
        let workout = try Workouts.load("join.zwo", zwo("""
            <Warmup Duration="60" PowerLow="0.4" PowerHigh="0.8"/>
            <IntervalsT Repeat="2" OnDuration="30" OffDuration="15" OnPower="1.1" OffPower="0.5">
              <textevent timeoffset="0" message="Push"/>
            </IntervalsT>
            <!-- comments are not steps -->
            <SteadyState Duration="20" PowerLow="0.75" PowerHigh="0.85"/>
            <FreeRide Duration="20" FlatRoad="1"/>
            <Cooldown Duration="60" PowerLow="0.7" PowerHigh="0.3"/>
        """), 200)
        XCTAssertEqual("JOIN test", workout.name)
        assertSteps([
            Expected("Warmup", 60.0, 80.0, 160.0),
            Expected("Work", 30.0, 220.0), Expected("Recovery", 15.0, 100.0),
            Expected("Work", 30.0, 220.0), Expected("Recovery", 15.0, 100.0),
            Expected("Steady", 20.0, 160.0),
            Expected("Free ride", 20.0, nil, flatRoad: true),
            Expected("Cooldown", 60.0, 140.0, 60.0),
        ], workout)
        XCTAssertEqual(250.0, total(workout), accuracy: 0.0)
    }

    func testZwoFreeRideTerrain() throws {
        let workout = try Workouts.load("join.zwo", zwo("""
            <FreeRide Duration="20" FlatRoad="0"/>
            <FreeRide Duration="20"/>
            <FreeRide Duration="20" FlatRoad="1"/>
        """), 200)
        XCTAssertEqual([false, false, true], workout.steps.map { $0.flatRoad })
        XCTAssertEqual("ZWO FlatRoad must be 0 or 1", loadError("join.zwo", zwo(#"<FreeRide Duration="20" FlatRoad="2"/>"#)))
    }

    func testZwoFtpOverrideAndFtpCheck() throws {
        let workout = try Workouts.load("join.zwo", zwo(#"<SteadyState Duration="30" Power="1.25"/>"#, "<ftpOverride>100</ftpOverride>"), 250)
        XCTAssertEqual(125.0, try XCTUnwrap(workout.steps[0].startWatts), accuracy: 1e-9)
        let fallback = try Workouts.load("join.zwo", zwo(#"<SteadyState Duration="30" Power="1.0"/>"#, "<ftpOverride/>"), 240)
        XCTAssertEqual(240.0, try XCTUnwrap(fallback.steps[0].startWatts), accuracy: 1e-9)
        for ftp in [0, -1, 32768] {
            XCTAssertEqual("FTP must be a positive number of watts", loadError("join.zwo", zwo(#"<FreeRide Duration="20"/>"#), ftp))
        }
    }

    func testBadZwo() {
        let cases: [(String, String)] = [
            (#"<SteadyState Duration="30" Zone="3"/>"#, "Missing PowerLow in ZWO SteadyState"),
            (#"<SteadyState Duration="0" Power="1"/>"#, "Workout step duration must be positive and finite"),
            (#"<SteadyState Duration="30" Power="nan"/>"#, "Power target out of range"),
            (#"<SteadyState Duration="30" Power="-0.1"/>"#, "Power target out of range"),
            (#"<SteadyState Duration="30" Power="1f"/>"#, "could not convert string to float: '1f'"),
            (#"<Unknown Duration="30"/>"#, "Unsupported ZWO step: Unknown"),
            (#"<IntervalsT Repeat="100000000" OnDuration="30" OffDuration="30" OnPower="1" OffPower="1"/>"#,
             "Workout has too many repeated steps"),
            (#"<IntervalsT Repeat="0" OnDuration="30" OffDuration="30" OnPower="1" OffPower="1"/>"#, "Invalid workout repeat"),
            ("", "Workout must contain between 1 and 10000 steps"),
        ]
        for (body, message) in cases {
            XCTAssertEqual(message, loadError("join.zwo", zwo(body)), body)
        }
        XCTAssertEqual("Only cycling workouts are supported",
                       loadError("join.zwo", Data("<workout_file><sportType> Run </sportType><workout/></workout_file>".utf8)))
        XCTAssertEqual("Invalid ZWO workout", loadError("join.zwo", Data("<workout_file/>".utf8)))
        XCTAssertTrue(loadError("join.zwo", Data("<workout_file>".utf8)).hasPrefix("Invalid ZWO file: "))
        XCTAssertTrue(loadError("join.zwo", Data("<!DOCTYPE x [<!ENTITY a \"b\">]><workout_file/>".utf8)).hasPrefix("Invalid ZWO file: "))
        XCTAssertEqual("Workout must be 'intervals', a .fit file or a .zwo file", loadError("join.txt", zwo("")))
        XCTAssertEqual("Workout must be 'intervals', a .fit file or a .zwo file", loadError(".zwo", zwo("")))
    }

    func testZwoNameFallsBackToTheFileStem() throws {
        let body = Data(#"<workout_file><workout><FreeRide Duration="20"/></workout></workout_file>"#.utf8)
        XCTAssertEqual("my.ride", try Workouts.load("my.ride.ZWO", body, 200).name)
    }

    // ---------------------------------------------------------------- FIT

    private func fit(
        _ steps: [[Int: F]],
        sport: Int64 = CYCLING,
        fileType: Int64 = WORKOUT,
        name: String? = "JOIN FIT test",
        validSteps: Int? = nil,
        writer: FitWriter = FitWriter(),
        headerSize: Int = 14,
        timeOffset: Int? = nil,
        developer: [UInt8]? = nil
    ) -> Data {
        writer.message(0, [0: enumF(fileType)])
        var workout: [Int: F] = [4: enumF(sport)]
        if let name { workout[8] = string(name) }
        workout[6] = u16(Int64(validSteps ?? steps.count))
        writer.message(26, workout)
        for (index, step) in steps.enumerated() {
            writer.message(27, [254: u16(Int64(index))] + step, local: 1, timeOffset: timeOffset, developer: developer)
        }
        return writer.bytes(headerSize)
    }

    private func loadFit(_ bytes: Data) throws -> LoadedWorkout { try Workouts.load("join.fit", bytes, 200) }
    private func fitError(_ bytes: Data, file: StaticString = #filePath, line: UInt = #line) -> String {
        loadError("join.fit", bytes, file: file, line: line)
    }

    private let expected = [
        Expected("Warmup", 60.0, 100.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Active", 20.0, 230.0), Expected("Recovery", 10.0, 110.0),
        Expected("Free ride", 40.0, nil),
    ]

    func testFitAbsoluteRelativeRepeatFreeRide() throws {
        let workout = try loadFit(fit([warmup, work, recovery, repeatStep, freeRide]))
        XCTAssertEqual("JOIN FIT test", workout.name)
        assertSteps(expected, workout)
        XCTAssertEqual(190.0, total(workout), accuracy: 0.0)
    }

    func testFitBigEndianCompressedTimestampsDeveloperFieldsAndShortHeader() throws {
        let writer = FitWriter(bigEndian: true)
        writer.message(20, [253: u32(1000), 7: u16(250)], local: 2, developer: [1, 2, 3])  // a record to skip
        let bytes = fit([warmup, work, recovery, repeatStep, freeRide], writer: writer, headerSize: 12,
                        timeOffset: 5, developer: [9, 9])
        assertSteps(expected, try loadFit(bytes))
    }

    func testFitStepNamesAndFallbacks() throws {
        let named = freeRide + [3: enumF(POWER), 5: u32(100), 6: u32(100), 0: string("Sprint")]
        let unnamed = freeRide + [3: enumF(POWER), 5: u32(100), 6: u32(100), 7: enumF(99)]
        let workout = try Workouts.load("my ride.FIT", fit([named, unnamed], name: nil), 250)
        XCTAssertEqual("my ride", workout.name)
        assertSteps([Expected("Sprint", 40.0, 250.0), Expected("99", 40.0, 250.0)], workout)
    }

    func testFitHeartRateGuidanceWithoutErg() throws {
        let base: [Int: F] = [1: enumF(TIME), 2: u32(30000), 3: enumF(HEART_RATE), 4: u32(0)]
        let workout = try loadFit(fit([
            base + [5: u32(235), 6: u32(250)],
            base + [5: u32(75), 6: u32(85)],
            base + [4: u32(3)],
            base + [5: u32(240), 6: u32(240)],
        ]))
        assertSteps([
            Expected("Steady / HR 135-150 bpm", 30.0, nil),
            Expected("Steady / HR 75-85 % HRmax", 30.0, nil),
            Expected("Steady / HR zone 3", 30.0, nil),
            Expected("Steady / HR 140 bpm", 30.0, nil),
        ], workout)
    }

    func testFitRejectsInvalidHeartRateTargets() {
        let base: [Int: F] = [1: enumF(TIME), 2: u32(30000), 3: enumF(HEART_RATE), 4: u32(0)]
        let cases: [([Int: F], String)] = [
            (base, "FIT heart-rate target needs a valid range"),
            (base + [5: u32(80), 6: u32(250)], "Mixed FIT heart-rate %HRmax and BPM range"),
            (base + [5: u32(250), 6: u32(240)], "FIT heart-rate target needs a valid range"),
            (base + [4: u32(3), 5: u32(80), 6: u32(90)], "FIT heart-rate zone conflicts with custom range"),
            (base + [4: u32(3), 19: enumF(POWER)], "Unsupported FIT secondary target: power"),
        ]
        for (step, message) in cases {
            XCTAssertEqual(message, fitError(fit([step])))
        }
    }

    func testFitRejectsBadTargetDurationAndFile() {
        let base: [Int: F] = [1: enumF(TIME), 2: u32(30000), 3: enumF(POWER), 4: u32(3)]
        let cases: [([Int: F], String)] = [
            (base, "FIT power-zone target needs an explicit power range"),
            (base + [4: u32(0), 5: u32(0xFFFF_FFFF), 6: u32(100)], "FIT power-zone target needs an explicit power range"),
            (base + [3: enumF(SPEED)], "Unsupported FIT target: speed"),
            (base + [1: enumF(DISTANCE)], "Unsupported FIT duration: distance"),
            (base + [1: enumF(99)], "Unsupported FIT duration: 99"),
            (base + [1: enumF(REPEAT)], "Invalid FIT repeat"),
            (base + [2: u32(0xFFFF_FFFF)], "FIT step missing duration"),
            (base + [2: u32(0), 4: u32(0), 5: u32(100), 6: u32(100)], "Workout step duration must be positive and finite"),
        ]
        for (step, message) in cases {
            XCTAssertEqual(message, fitError(fit([step])))
        }
        XCTAssertEqual("FIT file is not a single workout", fitError(fit([freeRide], fileType: 4)))
        XCTAssertEqual("Only cycling FIT workouts are supported", fitError(fit([freeRide], sport: 1)))
        XCTAssertEqual("FIT workout step count does not match", fitError(fit([freeRide], validSteps: 2)))
        XCTAssertEqual("Workout must contain between 1 and 10000 steps", fitError(fit([])))

        let good = [UInt8](fit([freeRide]))
        XCTAssertTrue(fitError(Data(good.prefix(good.count - 1))).hasPrefix("Invalid FIT file: "))
        var corrupt = good
        corrupt[20] = corrupt[20] &+ 1
        XCTAssertTrue(fitError(Data(corrupt)).hasPrefix("Invalid FIT file: "))
        var badHeader = good
        badHeader[2] = badHeader[2] &+ 1  // profile version, under the header CRC
        XCTAssertTrue(fitError(Data(badHeader)).hasPrefix("Invalid FIT file: "))
        XCTAssertTrue(fitError(Data()).hasPrefix("Invalid FIT file: "))
    }
}
