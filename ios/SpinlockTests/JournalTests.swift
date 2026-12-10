import XCTest
@testable import Spinlock

/** The `.spin` journal against one written by the desktop app's `spinlock/journal.py`. */
final class JournalTests: XCTestCase {
    /// android/app/src/test/resources/python.spin: three records and a torn tail.
    private static let PYTHON_SPIN =
        "U1BOTAHsAAAAeNpNjkFuwjAQRa8SzapVTTq2KQo+QRFdVmKBWLhkUiKS2LInbRHi7p0g0bKxPP7/Pc8ZMvvE4MCgWcy0mWl8x8pZ" +
        "dIilNnb+snjCaQAFg+9JmmtKH5SK17briocNZS7efONPxEyPxXOxGpjSl++yECmMPCHHKyIPmagGNzcKvkM6SgrufPPeg5kpZnDb" +
        "LWx86scIyiIqrbG8nY0UaaekICJQupJgeY2X//HuIqowpv3kb+/8DUdwRpTQ+ywfVVYY2NceHJZW1qupD+A4jaSAk28HWd8NY9cp" +
        "OPzdPuOPeOOJD2Eop+HyC6eCZN2lAAAAAAAAAAAAAAAAAAAAAAAAAHgAUmmlAOgDAADoAwAA2BEAABkAAACUEYMA/2qlAVIcAADE" +
        "CQAAOjAAAEsAAABqGIwAVf+lAHRvcm4="

    private var dir: URL!

    override func setUpWithError() throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("journal-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    private func python() throws -> URL {
        let file = dir.appendingPathComponent("python.spin")
        try XCTUnwrap(Data(base64Encoded: JournalTests.PYTHON_SPIN)).write(to: file)
        return file
    }

    private func stats(_ elapsed: Double, _ distance: Double, _ gain: Double, _ speed: Double, _ watts: Double,
                       _ cadence: Double, _ hr: Double) -> [Double] {
        var s = [Double](repeating: .nan, count: Engine.STATS)
        s[Engine.ELAPSED] = elapsed; s[Engine.DISTANCE] = distance; s[Engine.GAIN] = gain
        s[Engine.SPEED] = speed; s[Engine.WATTS] = watts; s[Engine.CADENCE] = cadence; s[Engine.HR] = hr
        return s
    }

    private func length(_ file: URL) throws -> Int { try Data(contentsOf: file).count }

    func testReadsTheDesktopJournalAndDropsATornTail() throws {
        let saved = try Journal.read(python())
        XCTAssertEqual(3, saved.samples.count)
        XCTAssertEqual("kerber", saved.settings["route"] as? String)
        XCTAssertEqual(42, (saved.settings["seed"] as? NSNumber)?.int64Value)
        XCTAssertEqual("python.gpx", try saved.gpx.lastPathComponent)
        let duration = try saved.duration
        XCTAssertEqual(480.0, duration)
        XCTAssertFalse(try saved.finished)
        let last = try XCTUnwrap(saved.samples.last)
        XCTAssertEqual(7.25, last.wall, accuracy: 0.0)
        XCTAssertEqual(12.346, last.distance, accuracy: 0.0)
        XCTAssertEqual(140, last.watts)
        XCTAssertNil(last.hr)
        XCTAssertTrue(last.segment)
        XCTAssertNil(saved.samples[1].cadence)
        XCTAssertEqual(1.0, saved.samples[1].wall, accuracy: 0.0)  // 1000.5 ms rounds half to even, as in Python
    }

    func testWritesTheSameRecordsAsTheDesktop() throws {
        let reference = try python()
        let saved = try Journal.read(reference)
        var header = saved.settings
        header["gpx"] = "kotlin.gpx"
        let writer = try JournalWriter.create(dir.appendingPathComponent("kotlin.spin"), header)
        try writer.append(0.0, stats(0.0, 0.0, 0.0, 0.0, 120.0, 82.0, 105.0), false)
        try writer.append(1.0005, stats(1.0, 4.5678, 0.25, 4.5, 131.0, Double.nan, 106.0), false)
        try writer.append(7.25, stats(2.5, 12.3456, 0.75, 6.25, 140.0, 85.0, Double.nan), true)
        try writer.close()
        let ours = try Journal.read(writer.file)
        XCTAssertEqual(try saved.start, try ours.start)
        let theirs = try XCTUnwrap(saved.settings["workout"] as? NSDictionary)
        XCTAssertEqual(theirs, ours.settings["workout"] as? NSDictionary)
        let records = 3 * Journal.RECORD
        let expected = Array([UInt8](try Data(contentsOf: reference))[saved.body..<(saved.body + records)])
        let actual = Array([UInt8](try Data(contentsOf: writer.file))[ours.body..<(ours.body + records)])
        XCTAssertEqual(expected, actual)
        XCTAssertEqual(ours.body + records, try length(writer.file))
    }

    func testResumingTruncatesTheTornTailBeforeAppending() throws {
        let file = try python()
        let saved = try Journal.read(file)
        let writer = try JournalWriter.resume(saved)
        try writer.append(9.0, stats(3.5, 20.0, 1.0, 7.0, 150.0, 86.0, 110.0), true)
        try writer.close()
        let resumed = try Journal.read(file)
        XCTAssertEqual(4, resumed.samples.count)
        XCTAssertEqual(20.0, try XCTUnwrap(resumed.samples.last).distance, accuracy: 0.0)
        XCTAssertEqual(saved.body + 4 * Journal.RECORD, try length(file))
    }

    func testFinishedOnceTheWorkoutIsDone() throws {
        let saved = try Journal.read(python())
        let writer = try JournalWriter.resume(saved)
        try writer.append(500.0, stats(480.0, 3000.0, 10.0, 7.0, 150.0, 86.0, 110.0), false)
        try writer.close()
        XCTAssertTrue(try Journal.read(saved.file).finished)
    }
}
