import UIKit
import XCTest

/// Exercises the shipping app through taps. Screenshots come from the simulator display.
final class GraphicsTests: XCTestCase {
    private let app = XCUIApplication(bundleIdentifier: "app.spinlock.ride")
    private var folder: URL!
    private var page = CGRect.zero
    private var events = ""

    private func shot(_ name: String) throws {
        let screenshot = XCUIScreen.main.screenshot()
        events += "\(Date().timeIntervalSince1970)\t\(name)\n"
        try screenshot.pngRepresentation.write(to: folder.appendingPathComponent(name + ".png"), options: .atomic)
        try events.write(to: folder.appendingPathComponent("events.tsv"), atomically: true, encoding: .utf8)
    }

    private func tap(_ x: CGFloat, _ y: CGFloat) {
        let position = CGVector(dx: page.minX + page.width * x / 960, dy: page.minY + page.height * y / 600)
        app.coordinate(withNormalizedOffset: position).tap()
        Thread.sleep(forTimeInterval: 0.35)
    }

    private func waitFor(_ filename: String) throws -> URL {
        let url = folder.appendingPathComponent(filename)
        let deadline = Date().addingTimeInterval(75)
        while !FileManager.default.fileExists(atPath: url.path) && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.1)
        }
        return try XCTUnwrap(FileManager.default.fileExists(atPath: url.path) ? url : nil, filename)
    }

    private func movingShots(_ phase: String, seconds: Int) throws {
        try shot(phase)
        for second in 1...seconds {
            Thread.sleep(forTimeInterval: 1)
            try shot(phase + (second == seconds ? "-end" : "-\(second)"))
        }
    }

    func testRepeatedRides() throws {
        continueAfterFailure = false
        let root = try XCTUnwrap(ProcessInfo.processInfo.environment["SPINLOCK_REVIEW"])
        for pass in 1...3 {
            folder = URL(fileURLWithPath: root).appendingPathComponent("pass-\(pass)")
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            events = ""
            XCUIDevice.shared.orientation = pass == 2 ? .landscapeRight : .landscapeLeft
            app.launch()
            XCTAssertGreaterThan(app.frame.width, app.frame.height)
            Thread.sleep(forTimeInterval: 1)
            try shot("home")
            // The recorder locates the orange Start button in the actual full-screen screenshot.
            let layout = try JSONDecoder().decode([CGFloat].self, from: Data(contentsOf: waitFor("ready.json")))
            XCTAssertEqual(layout.count, 4)
            page = CGRect(x: layout[0], y: layout[1], width: layout[2], height: layout[3])

            for _ in 0..<(2 * (pass - 1)) { tap(469, 514) }
            try shot("course")
            tap(555, 514)
            try shot("settings")
            tap(850, 554)
            try shot("back-from-settings")
            tap(540, 575)
            try shot("workouts")
            tap(370, pass == 2 ? 208 : 155)
            if pass == 1 {
                tap(726, 575)  // Saved rides
                tap(370, 155)  // Kerber forest journal supplied by the recorder
                tap(370, 155)  // Resume ride
            } else {
                tap(870, 576)
            }
            Thread.sleep(forTimeInterval: 1)
            try movingShots("moving", seconds: 7)
            tap(825, 557)
            try shot("paused")
            Thread.sleep(forTimeInterval: 1.2)
            try shot("paused-again")
            tap(825, 557)
            try movingShots("resumed", seconds: 4)
            tap(905, 556)
            try shot("finished")
            tap(850, 554)
            try shot("returned")
            Thread.sleep(forTimeInterval: 0.8)
            try Data().write(to: folder.appendingPathComponent("end"))
            _ = try waitFor("recorded")
            app.terminate()
        }
    }
}
