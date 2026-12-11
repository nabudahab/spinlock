import UIKit
import XCTest
@testable import Spinlock

/**
 * Drives the app headlessly through its screens, the Android ScreensTest's tour, and saves each
 * one as a numbered PNG in $SPINLOCK_SHOTS (nothing is saved when it is unset).
 */
final class ScreensTests: XCTestCase {
    private var out: URL?
    private var n = 0
    private var now: Int64 = 1_000_000_000
    private var app: App!

    private final class FakeHost: Host {
        func exit() {}
        func bluetoothMissing() -> Bool { true }
        func requestBluetooth() {}
        func openUrl(_ url: String) -> Bool { true }
        func clipboard() -> String? { nil }
        func pickWorkout() {}
        func signIn(_ url: URL, callbackScheme: String, done: @escaping (Result<URL, Error>) -> Void) {}
    }

    private func frame(_ seconds: Double = 0.0) {
        let frames = max(1, Int(seconds * 30))
        for _ in 0..<frames {
            now += 1_000_000_000 / 30
            app.screen.draw(now)
        }
    }

    private func shot(_ name: String) throws {
        frame()
        n += 1
        guard let out else { return }
        let image = try XCTUnwrap(app.page.image())
        let png = try XCTUnwrap(UIImage(cgImage: image).pngData())
        try png.write(to: out.appendingPathComponent(String(format: "%02d-", n) + name + ".png"))
    }

    private func act(_ name: String) {
        app.screen.action(name)
        frame()
    }

    func testTour() throws {
        if let path = ProcessInfo.processInfo.environment["SPINLOCK_SHOTS"], !path.isEmpty {
            let dir = URL(fileURLWithPath: path, isDirectory: true)
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            out = dir
        }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("spin-\(nanoTime())", isDirectory: true)
        let exports = dir.appendingPathComponent("exports", isDirectory: true)
        try FileManager.default.createDirectory(at: exports, withIntermediateDirectories: true)
        Strava.file = dir.appendingPathComponent(Strava.FILE)
        let data = try XCTUnwrap(Bundle.main.url(forResource: "data", withExtension: nil), "the app bundle has no data folder")
        app = App(FakeHost(), data, exports, dir.appendingPathComponent(Settings.FILE),
                  dir.appendingPathComponent("workouts", isDirectory: true))
        // The home screen on other shapes of screen, as SpinlockView sizes the page for them.
        for (name, w, h) in [("home-iphone-se", 1334, 750),         // 16:9, no cut-out
                             ("home-iphone-max", 2442, 1290),       // iPhone 16 Pro Max clear of the cut-out
                             ("home-iphone-max-full", 2796, 1290),  // the same, edge to edge
                             ("home-ipad", 2360, 1475)] {           // iPad Air: the whole page, unstretched
            app.page.resize(w, h)
            try shot(name)
        }
        // An iPhone 16 Pro in landscape, clear of the camera cut-out: 734 x 393 points at 3 pixels a point.
        app.page.resize(2202, 1179)
        try shot("home")
        act("right"); try shot("home-next-course")
        act("left")
        act("workout"); try shot("workout-choice")
        act("1"); try shot("home-intervals")
        act("settings"); try shot("settings")
        act("strava"); try shot("strava")
        act("keys"); try shot("strava-client-id")
        act("cancel"); act("done"); act("done")
        act("source"); try shot("bluetooth-permission")
        app.screen = Waiting(app, "Finding sensors", "Wake your trainer and heart-rate strap. Back cancels.",
                             Future<Void>(), cancel: {}, failed: { _ in }, done: { _ in })
        try shot("scanning")
        app.screen = Choose(app, "Select a trainer", [("Demo sensors", ""),
            ("KICKR CORE 5A1C    E4:11:5A:1C:09:3F", "a"), ("Tacx Neo 2T 41237    C8:2A:0B:44:71:D0", "b")],
            "SENSORS", detail: nil, extra: "Rescan", onExtra: {}) { _ in }
        try shot("choose-trainer")
        app.screen = Choose(app, "Heart-rate source", [("Trainer heart rate", ""),
            ("HRM-Pro:302914    F1:03:9C:22:5E:A8", "c")], "SENSORS", extra: "Rescan", onExtra: {}) { _ in }
        try shot("choose-strap")
        app.screen = Notice(app, "Ride stopped",
            "Trainer disconnected or control was lost. Ride stopped. The ride is saved; resume it from Saved rides.", "Close") {}
        try shot("ride-stopped")
        app.screen = Setup(app)
        act("start"); frame(45.0); try shot("ride-intervals")
        act("pause"); try shot("ride-paused")
        act("pause"); frame(5.0)
        act("finish"); try shot("ride-finished")
        act("continue")
        app.workout = nil
        act("right"); act("right")
        act("start"); frame(60.0); try shot("ride-free")
        act("settings"); try shot("ride-settings")
        act("done")
        act("save"); try shot("saved-for-later")
        act("continue")
        act("rides"); try shot("saved-rides")
    }
}
