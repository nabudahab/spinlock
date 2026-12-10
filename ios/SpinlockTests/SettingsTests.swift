import XCTest
@testable import Spinlock

/** config.json rules shared with the desktop app's `spinlock/config.py`. */
final class SettingsTests: XCTestCase {
    private var file: URL!

    override func setUpWithError() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("settings-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        file = dir.appendingPathComponent(Settings.FILE)
    }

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

    private func write(_ text: String) throws { try Data(text.utf8).write(to: file) }

    func testChecksLikeTheDesktop() throws {
        XCTAssertEqual(try XCTUnwrap(Settings.check("rider_kg", " 72.3456 ")), 72.346, accuracy: 0.0)
        XCTAssertEqual(try XCTUnwrap(Settings.check("ftp", "250")), 250.0, accuracy: 0.0)
        XCTAssertNil(try Settings.check("cda", ""))
        XCTAssertEqual("Rider weight needs a value.", thrown(AppError.self) { _ = try Settings.check("rider_kg", "") }?.message)
        XCTAssertEqual("FTP must be a whole number from 1 to 32767 W.",
                       thrown(AppError.self) { _ = try Settings.check("ftp", "250.5") }?.message)
        XCTAssertEqual("CdA must be a number from 0.1 to 1 m².",
                       thrown(AppError.self) { _ = try Settings.check("cda", "2") }?.message)
        XCTAssertEqual("Bike weight must be a number.", thrown(AppError.self) { _ = try Settings.check("bike_kg", "x") }?.message)
    }

    func testEstimatesCdaFromRiderWeight() {
        XCTAssertEqual(0.32, Settings.estimateCda(75.0), accuracy: 1e-12)
        XCTAssertEqual(0.32, Settings().dragArea, accuracy: 1e-12)
        XCTAssertEqual(0.3, Settings(cda: 0.3).dragArea, accuracy: 0.0)
        XCTAssertEqual(83.0, Settings().mass, accuracy: 0.0)
    }

    func testSavesAndLoadsKeepingUnknownKeys() throws {
        try write("""
        {"rider_kg": 70, "theme": "dark"}
        """)
        XCTAssertEqual(70.0, try Settings.load(file).riderKg, accuracy: 0.0)
        try Settings.save(file, Settings(riderKg: 68.5, ftp: 240))
        let data = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
        XCTAssertEqual("dark", data["theme"] as? String)
        XCTAssertEqual(Settings(riderKg: 68.5, ftp: 240), try Settings.load(file))
        XCTAssertTrue(data["cda"] is NSNull)
    }

    func testADamagedFileIsReportedAndCanBeReplaced() throws {
        try write("{not json")
        XCTAssertNotNil(thrown(AppError.self) { _ = try Settings.load(self.file) })
        try write("""
        {"ftp": 0}
        """)
        XCTAssertNotNil(thrown(AppError.self) { _ = try Settings.load(self.file) })
        try Settings.save(file, Settings(ftp: 200))
        XCTAssertEqual(200, try Settings.load(file).ftp)
    }

    func testFormatsLikePythonG() {
        XCTAssertEqual("75", Settings.g(75.0))
        XCTAssertEqual("0.325", Settings.g(0.325))
        XCTAssertEqual("32767", Settings.g(32767.0))
        XCTAssertEqual("0.1", Settings.g(0.1))
    }
}
