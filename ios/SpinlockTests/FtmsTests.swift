import XCTest
@testable import Spinlock

/** The FTMS and heart-rate protocol, against the desktop's `tests/test_bluetooth.py` cases. */
final class FtmsTests: XCTestCase {
    private func le(_ shorts: Int...) -> [UInt8] {
        var out: [UInt8] = []
        for s in shorts {
            let v = UInt16(truncatingIfNeeded: s)
            out.append(UInt8(v & 0xFF))
            out.append(UInt8(v >> 8))
        }
        return out
    }

    private func bytes(_ values: Int...) -> [UInt8] { values.map { UInt8(truncatingIfNeeded: $0) } }

    /// The error [body] throws, failing the test when it throws nothing or another type.
    private func thrown<E: Error>(_ type: E.Type, file: StaticString = #filePath, line: UInt = #line,
                                  _ body: () throws -> Void) -> E? {
        do {
            try body()
        } catch let e as E {
            return e
        } catch {
            XCTFail("expected \(E.self), got \(error)", file: file, line: line)
            return nil
        }
        XCTFail("expected \(E.self) to be thrown", file: file, line: line)
        return nil
    }

    func testBikeOptionalFieldsSignedPowerAndHalfRpm() throws {
        let flags = (1...12).reduce(0) { $0 + (1 << $1) }
        var packet = le(flags, 100, 101, 161, 162)
        packet += [UInt8](repeating: 0, count: 3)
        packet += le(2, -123, 45)
        packet += [UInt8](repeating: 0, count: 5)
        packet += bytes(142, 2)
        packet += [UInt8](repeating: 0, count: 4)
        XCTAssertEqual(["cadence": 80.5, "power": -123.0, "hr": 142.0], try Ftms.parseBikeData(packet))
    }

    func testSplitAndTruncatedRecords() throws {
        let packet = le(0x41, 201)
        XCTAssertEqual(["power": 201.0], try Ftms.parseBikeData(packet))
        XCTAssertNotNil(thrown(AppError.self) { _ = try Ftms.parseBikeData(Array(packet.prefix(3))) })
        XCTAssertNotNil(thrown(AppError.self) { _ = try Ftms.parseBikeData(self.bytes(0, 0)) })
        XCTAssertNotNil(thrown(AppError.self) { _ = try Ftms.parseBikeData(self.bytes(0)) })
    }

    func testSpeedCadencePowerAndHeartRate() throws {
        // flags 0x244: speed present, cadence, power, heart rate
        var packet = le(0x244, 0, 160, 178)
        packet += bytes(146)
        XCTAssertEqual(["cadence": 80.0, "power": 178.0, "hr": 146.0], try Ftms.parseBikeData(packet))
    }

    func testHeartRate8And16BitAndContact() throws {
        XCTAssertEqual(143, try Ftms.parseHeartRate(bytes(0x00, 0x8f)))
        XCTAssertEqual(300, try Ftms.parseHeartRate(bytes(0x01, 0x2c, 0x01)))
        XCTAssertNil(try Ftms.parseHeartRate(bytes(0x04, 0x8f)))
        XCTAssertNotNil(thrown(AppError.self) { _ = try Ftms.parseHeartRate(self.bytes(0x01, 0x2c)) })
        XCTAssertNotNil(thrown(AppError.self) { _ = try Ftms.parseHeartRate([]) })
    }

    func testFeaturesAndPowerRange() throws {
        let target32 = UInt32((1 << 3) | (1 << 13))
        let features: [UInt8] = [0, 0, 0, 0, UInt8(target32 & 0xFF), UInt8(target32 >> 8 & 0xFF), UInt8(target32 >> 16 & 0xFF), UInt8(target32 >> 24)]
        let target = try Ftms.targetFeatures(features)
        XCTAssertTrue(Ftms.canErg(target))
        XCTAssertTrue(Ftms.canSimulate(target))
        XCTAssertFalse(Ftms.canErg(try Ftms.targetFeatures([UInt8](repeating: 0, count: 8))))
        XCTAssertNotNil(thrown(TrainerError.self) { _ = try Ftms.targetFeatures([UInt8](repeating: 0, count: 7)) })
        let range = try Ftms.powerRange(le(10, 500, 5))
        XCTAssertEqual([10, 500, 5], range)
        XCTAssertNotNil(thrown(TrainerError.self) { _ = try Ftms.powerRange(self.le(500, 10, 5)) })
        XCTAssertNotNil(thrown(TrainerError.self) { _ = try Ftms.powerRange(self.le(10, 500, 0)) })
    }

    func testSupportedPowerRoundsToTheAdvertisedStep() throws {
        let range = [10, 500, 5]
        XCTAssertEqual(120, try Ftms.supportedPower(range, 121.5))
        XCTAssertEqual(125, try Ftms.supportedPower(range, 124.0))
        XCTAssertEqual(500, try Ftms.supportedPower(range, 500.0))
        XCTAssertEqual("Target power must be between 10 and 500 W.",
                       thrown(TrainerError.self) { _ = try Ftms.supportedPower(range, 501.0) }?.message)
        XCTAssertNotNil(thrown(TrainerError.self) { _ = try Ftms.supportedPower(range, Double.nan) })
    }

    func testControlPointCommands() throws {
        XCTAssertEqual(bytes(0x05, 150, 0), Ftms.setPower(150))
        var grade = bytes(0x11, 0, 0)
        grade += le(-250)
        grade += bytes(40, 51)
        XCTAssertEqual(grade, try Ftms.setGrade(-0.025))
        XCTAssertNotNil(thrown(TrainerError.self) { _ = try Ftms.setGrade(4.0) })
        // Ending control leaves the lowest non-negative power, or a flat road with no resistance.
        XCTAssertEqual(Ftms.setPower(10), try Ftms.neutral("erg", [10, 500, 5]))
        XCTAssertEqual(Ftms.setPower(3), try Ftms.neutral("erg", [-7, 500, 5]))
        XCTAssertEqual(bytes(0x11, 0, 0, 0, 0, 0, 0), try Ftms.neutral("sim", nil))
        XCTAssertNil(try Ftms.neutral(nil, nil))
    }
}
