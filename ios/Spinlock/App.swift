import UIKit

/** One screen of the app. Screens draw the whole page each frame and take button names as actions. */
protocol Screen: AnyObject {
    func draw(_ now: Int64)
    func action(_ name: String)
}

/** What the screens need from iOS. Calls come from the main thread. */
protocol Host: AnyObject {
    func exit()
    /** True while Spinlock lacks the Bluetooth permission it needs to scan for and connect to sensors. */
    func bluetoothMissing() -> Bool
    /** Asks for the Bluetooth permission; the answer arrives as the "permissions" action. */
    func requestBluetooth()
    /** Opens [url] in the browser; false if nothing can. */
    func openUrl(_ url: String) -> Bool
    /** The clipboard's text, or nil. */
    func clipboard() -> String?
    /** Opens the document picker; the file arrives through app.imported(Imported). */
    func pickWorkout()
    /// Strava sign-in in an ASWebAuthenticationSession; [done] runs on the main thread with the
    /// redirect URL, or an error (cancelled or failed).
    func signIn(_ url: URL, callbackScheme: String, done: @escaping (Result<URL, Error>) -> Void)
}

/** A workout file the rider picked: its display name and bytes, or why it could not be read. */
final class Imported {
    let name: String
    let bytes: Data?
    let problem: String?

    init(_ name: String, _ bytes: Data?, _ problem: String?) {
        self.name = name
        self.bytes = bytes
        self.problem = problem
    }
}

/** Kotlin's conversions and string helpers that Swift spells differently or traps on. */
private enum KotlinLike {
    /** `Double.toInt()`: NaN is 0 and out-of-range values clamp, where Swift's Int(_:) would trap. */
    static func int(_ v: Double) -> Int {
        if v.isNaN { return 0 }
        if v >= Double(Int.max) { return Int.max }
        if v <= Double(Int.min) { return Int.min }
        return Int(v)
    }

    /** `Double.roundToInt()`: half up, like Math.round. */
    static func round(_ v: Double) -> Int { int((v + 0.5).rounded(.down)) }

    /** `Int.mod`: the floor modulus, never negative for a positive [m]. */
    static func mod(_ a: Int, _ m: Int) -> Int { ((a % m) + m) % m }

    static func before(_ s: String, _ delimiter: String) -> String {
        guard let r = s.range(of: delimiter) else { return s }
        return String(s[..<r.lowerBound])
    }

    static func after(_ s: String, _ delimiter: String) -> String {
        guard let r = s.range(of: delimiter) else { return s }
        return String(s[r.upperBound...])
    }

    static func beforeLast(_ s: String, _ delimiter: String) -> String {
        guard let r = s.range(of: delimiter, options: .backwards) else { return s }
        return String(s[..<r.lowerBound])
    }

    static func afterLast(_ s: String, _ delimiter: String) -> String {
        guard let r = s.range(of: delimiter, options: .backwards) else { return s }
        return String(s[r.upperBound...])
    }

    /** `Char.isISOControl()`: U+0000 to U+001F and U+007F to U+009F. */
    static func isISOControl(_ c: Unicode.Scalar) -> Bool { c.value <= 0x1f || (0x7f...0x9f).contains(c.value) }

    /** JSON null for a missing value, as `JSONObject.NULL`. */
    static func orNull(_ value: Any?) -> Any { value ?? NSNull() }

    /** JSON null for NaN. */
    static func json(_ value: Double) -> Any { value.isNaN ? NSNull() : value }

    /** `JSONObject.isNull`: missing or null. */
    static func isNull(_ o: [String: Any], _ key: String) -> Bool { o[key] == nil || o[key] is NSNull }

    static func number(_ value: Any?, _ what: String) throws -> Double {
        if let n = value as? NSNumber { return n.doubleValue }
        if let t = value as? String, let d = Double(t) { return d }
        throw AppError("\(what) is not a number.")
    }

    static func getDouble(_ o: [String: Any], _ key: String) throws -> Double {
        guard let value = o[key] else { throw AppError("JSONObject[\"\(key)\"] not found.") }
        return try number(value, "JSONObject[\"\(key)\"]")
    }

    static func getLong(_ o: [String: Any], _ key: String) throws -> Int64 {
        if let n = o[key] as? NSNumber { return n.int64Value }
        return try Int64(int(getDouble(o, key)))
    }

    static func getString(_ o: [String: Any], _ key: String) throws -> String {
        guard let value = o[key] else { throw AppError("JSONObject[\"\(key)\"] not found.") }
        if let s = value as? String { return s }
        if value is NSNull { throw AppError("JSONObject[\"\(key)\"] is not a string.") }
        return "\(value)"
    }
}

/** Stands in for the first screen while [App] is being built. */
private final class Blank: Screen {
    func draw(_ now: Int64) {}
    func action(_ name: String) {}
}

/**
 * The desktop GUI's screens (`spinlock/gui.py`) on the 960 x 600 page: ride setup, the ride itself,
 * settings, a number prompt and saved rides. Everything here runs on the main thread.
 */
final class App {
    let host: Host
    let dataDir: URL
    let exports: URL
    let configFile: URL
    let workoutsDir: URL
    let page = Page()
    let courses: [(String, String)] = Engine.courses().components(separatedBy: "\n")
        .map { (KotlinLike.before($0, "\t"), KotlinLike.after($0, "\t")) }
    var settings = Settings()
    var settingsProblem = ""
    var course = 0
    var workout: String?   // nil for a free ride, "intervals", or a file in [workoutsDir]
    var trainer: String?   // the chosen trainer's address; nil rides demo sensors
    var hr: String?        // a separate heart-rate strap's address
    var sensorName = App.DEMO_SENSORS
    let seed = Int64.random(in: 0..<1_000_000)
    var screen: Screen
    var ride: RideScreen?  // the ride in progress, even while its settings are open
    private var scene: Bitmap?

    init(_ host: Host, _ dataDir: URL, _ exports: URL, _ configFile: URL, _ workoutsDir: URL) {
        self.host = host
        self.dataDir = dataDir
        self.exports = exports
        self.configFile = configFile
        self.workoutsDir = workoutsDir
        screen = Blank()
        Rides.dataDir = dataDir
        loadSettings()
        screen = Setup(self)
    }

    func loadSettings() {
        do {
            settings = try Settings.load(configFile)
            settingsProblem = ""
        } catch {
            settings = Settings()
            settingsProblem = error.message.isEmpty ? "Cannot read settings." : error.message
        }
    }

    /** Demo workouts ride at the saved FTP, or 200 W as on the desktop. */
    var ftp: Int { settings.ftp ?? App.DEMO_FTP }

    func exit() { host.exit() }

    /** The app went to the background: stop the ride clock. */
    func background() {
        do {
            try ride?.pause()
        } catch {
            wentWrong(error)
        }
    }

    /** Saves a running ride for later, as the desktop app does when it is closed mid-ride. */
    func close() {
        _ = try? ride?.end(finish: false, quietly: true)
        closePreview()
    }

    /**
     * Keeps the app usable after a failure (the Android render loop's guard): save any ride for
     * later, show what went wrong and go back to setup. With [now], the notice draws this frame.
     */
    func wentWrong(_ e: Error, _ now: Int64? = nil) {
        _ = try? ride?.end(finish: false, quietly: true)
        let setup = Setup(self)
        screen = Notice(self, "Something went wrong", e.message, "Back") { self.screen = setup }
        if let now { screen.draw(now) }
    }

    private var previewSession: Session?
    private var previewCourse = -1
    private var previewImage: CGImage?
    private(set) var previewInfo = [Double](repeating: 0, count: 2)
    private(set) var previewElevations = [Double](repeating: 0, count: 207)
    private(set) var previewName = ""

    func closePreview() {
        if let s = previewSession { Engine.close(s) }
        previewSession = nil
        previewCourse = -1
    }

    /** The setup screen's still of the chosen course, with the rider standing 18% of the way round. */
    func preview() throws -> CGImage {
        // Drawn again after the page changes size, so the preview stays sharp.
        if previewCourse != course || previewSession == nil || previewImage == nil
            || previewImage?.width != Int(page.pixels(App.GARAGE_ROAD).width) {
            closePreview()
            let session = try Engine.open(dataDir.path, courses[course].0, seed)
            previewSession = session
            previewInfo = try Engine.routeInfo(session)
            previewElevations = try Engine.elevations(session, 207)
            try Engine.setRide(session, 0.0, previewInfo[0] * 0.18, 0.0, .nan, .nan, .nan)
            previewName = try Engine.routeName(session)
            var stats = [Double](repeating: .nan, count: Engine.STATS)
            try Engine.stats(session, &stats)
            page.header("RIDE SETUP")
            try world(session, true, App.GARAGE_ROAD)
            rider(App.GARAGE_ROAD, stats, true)
            guard let image = page.image()?.cropping(to: page.pixels(App.GARAGE_ROAD)) else {
                throw AppError("Cannot draw the course preview.")
            }
            previewImage = image
            previewCourse = course
        }
        return previewImage!
    }

    /** Runs [body], showing any failure on a notice that returns to [back]. */
    func attempt(_ title: String, _ back: @escaping () -> Screen, _ body: () throws -> Void) {
        do {
            try body()
        } catch {
            screen = Notice(self, title, error.message, "Back") { self.screen = back() }
        }
    }

    /** Draws the world (no rider) for [session] into [area], with the desktop's 320-pixel scene. */
    func world(_ session: Session, _ paused: Bool, _ area: CGRect) throws {
        // Rows to match the area's shape on the display, where the page may be stretched across.
        let rows = Int((area.height * page.squeeze * CGFloat(App.SCENE_WIDTH) / (2.0 * area.width)).rounded())
        if scene?.height != rows * 2 {
            scene = Bitmap(App.SCENE_WIDTH, rows * 2)
        }
        let bitmap = scene!
        let height = try Engine.render(session, paused, App.SCENE_WIDTH, rows, &bitmap.pixels)
        guard height > 0,
              let image = bitmap.image()?.cropping(to: CGRect(x: 0, y: 0, width: App.SCENE_WIDTH, height: height)) else { return }
        page.draw(image, area)
    }

    /** The rider, centred a little right of the road like the desktop GUI. */
    func rider(_ area: CGRect, _ s: [Double], _ paused: Bool) {
        let cadence = s[Engine.CADENCE].isNaN ? 0.0 : s[Engine.CADENCE]
        let phase = paused ? 0 : KotlinLike.mod(KotlinLike.int((s[Engine.ELAPSED] * cadence / 15).rounded(.down)), 4)
        let watts = s[Engine.WATTS].isNaN ? 0.0 : s[Engine.WATTS]
        let sway = !paused && s[Engine.GRADE] >= 0.06 && watts >= 170 ? [-2, 0, 2, 0][phase] : 0
        let blink = !paused && KotlinLike.int((s[Engine.ELAPSED] * 3.5).rounded(.down)) % 2 == 0
        let sprite = Rider.sprite(phase, blink)
        let left = Int(area.minX), right = Int(area.maxX)
        let width = Int((CGFloat(sprite.width) * page.squeeze).rounded())  // keep its shape on a stretched page
        let x = (left + right) / 2 + Int(area.width) / 10 + sway - width / 2
        page.draw(sprite, CGRect(x: x, y: Int(area.maxY) - 13 - sprite.height, width: width, height: sprite.height))
    }

    /** The setup screen's workout chip (`gui.garage`): the workout and the FTP it rides at. */
    func workoutLabel() -> String {
        guard let name = workout else { return "Free ride" }
        let watts = trainer != nil && settings.ftp == nil ? "set FTP" : "\(settings.ftp ?? App.DEMO_FTP) W"
        return "\(KotlinLike.beforeLast(name, ".")) / \(watts)"
    }

    /** Workout files imported earlier, newest first. */
    func workoutFiles() -> [String] {
        let keys: [URLResourceKey] = [.isRegularFileKey, .contentModificationDateKey]
        let files = (try? FileManager.default.contentsOfDirectory(at: workoutsDir, includingPropertiesForKeys: keys)) ?? []
        return files.compactMap { url -> (Date, String)? in
            guard let values = try? url.resourceValues(forKeys: Set(keys)), values.isRegularFile == true else { return nil }
            return (values.contentModificationDate ?? .distantPast, url.lastPathComponent)
        }.sorted { $0.0 > $1.0 }.map { $0.1 }
    }

    /** Keeps a picked FIT or ZWO file once it loads, and rides it. */
    func imported(_ file: Imported) {
        let back: () -> Screen = { Setup(self) }
        attempt("Cannot use workout", back) {
            if let problem = file.problem { throw AppError(problem) }
            guard let bytes = file.bytes else { throw AppError("Cannot open \(file.name).") }
            // Keep only the last path part of the name and nothing that would hide or escape the folder.
            let last = KotlinLike.afterLast(file.name, "/")
            let cleaned = last.replacingOccurrences(of: "[\\u0000-\\u001f\\\\:*?\"<>|]", with: "_", options: .regularExpression)
            let name = String(cleaned.drop(while: { $0 == "." }))
            _ = try Workouts.load(name, bytes, settings.ftp ?? App.DEMO_FTP)  // reject a broken file now, not at the start
            try FileManager.default.createDirectory(at: workoutsDir, withIntermediateDirectories: true)
            let staged = workoutsDir.appendingPathComponent(".\(name).tmp")
            try bytes.write(to: staged)
            if rename(staged.path, workoutsDir.appendingPathComponent(name).path) != 0 {
                throw AppError("Could not save \(name).")
            }
            workout = name
            screen = Setup(self)
        }
    }

    /** Loads the chosen workout into [session] at [ftp] watts. */
    private func useWorkout(_ session: Session, _ ftp: Int) throws {
        guard let name = workout else { return }
        if name == "intervals" {
            try Engine.useIntervals(session, Double(ftp))
            return
        }
        let file = workoutsDir.appendingPathComponent(name)
        var directory: ObjCBool = false
        if !FileManager.default.fileExists(atPath: file.path, isDirectory: &directory) || directory.boolValue {
            throw AppError("\(name) is no longer in Spinlock's workouts. Import it again.")
        }
        let loaded = try Workouts.load(name, Data(contentsOf: file), ftp)
        var numbers = [Double](repeating: 0, count: loaded.steps.count * 4)
        for (i, step) in loaded.steps.enumerated() {
            numbers[i * 4] = step.duration
            numbers[i * 4 + 1] = step.startWatts ?? .nan
            numbers[i * 4 + 2] = step.endWatts ?? .nan
            numbers[i * 4 + 3] = step.flatRoad ? 1.0 : 0.0
        }
        let labels = loaded.steps.map { $0.label.replacingOccurrences(of: "\n", with: " ") }.joined(separator: "\n")
        try Engine.useWorkout(session, Double(ftp), loaded.name, labels, numbers)
    }

    /**
     * Checks every ERG target in the session's workout against the trainer before the ride starts
     * (`__main__.preflight`), so an unreachable target fails now rather than mid-interval.
     */
    private func preflight(_ session: Session, _ trainer: Trainer) throws {
        let numbers = try Engine.workoutNumbers(session)
        for i in stride(from: 0, to: numbers.count, by: 4) {
            if numbers[i + 1].isNaN { continue }
            if !trainer.canErg { throw TrainerError(trainer.controlIssue ?? "This trainer does not support ERG target power.") }
            for endpoint in [numbers[i + 1], numbers[i + 2]] {
                _ = try trainer.supportedPower(endpoint.rounded(.toNearestOrEven))
            }
        }
    }

    /**
     * Finds and connects [selector] (and a strap) on the Bluetooth queue behind a notice, then
     * hands the trainer to [then]. Back stops waiting and disconnects it once the attempt ends.
     */
    func connect(_ selector: String, _ strap: String?, _ label: String, _ back: @escaping () -> Screen,
                 _ then: @escaping (Trainer) -> Void) {
        let trainer = Trainer(selector, strap)
        let opening = Bluetooth.submit { try trainer.open() }
        screen = Waiting(self, "Connecting", "\(label). Back cancels.", opening,
                         cancel: {
                             self.release(trainer)
                             self.screen = back()
                         },
                         failed: { e in
                             self.screen = Notice(self, "Cannot connect", e.message, "Back") { self.screen = back() }
                         },
                         done: { _ in then(trainer) })
    }

    /** Opens a ride session for the course and workout chosen on the setup screen, with [trainer] or demo sensors. */
    func startRide(_ trainer: Trainer?) throws {
        let key = courses[course].0
        let session = try Engine.open(dataDir.path, key, seed)
        do {
            // Trainer workouts need the rider's FTP (asked for before connecting); demos ride at 200 W without one.
            let ftp: Int?
            if workout == nil {
                ftp = settings.ftp
            } else if let saved = settings.ftp {
                ftp = saved
            } else if trainer == nil {
                ftp = App.DEMO_FTP
            } else {
                throw AppError("Enter your FTP in watts.")
            }
            if let ftp { try useWorkout(session, ftp) }
            if let trainer { try preflight(session, trainer) }
            let start = Date()
            let prefix = trainer == nil ? "demo-" : "ride-"
            let stem = prefix + App.stamp(start)
            let name = try Engine.routeName(session)
            let labels = try Engine.workoutLabels(session).components(separatedBy: "\n")
            let numbers = try Engine.workoutNumbers(session)
            let riding = workout != nil
            var workoutJson: Any = NSNull()
            if riding {
                var steps: [Any] = []
                for i in 1..<max(1, labels.count) {
                    let n = (i - 1) * 4
                    steps.append([labels[i], numbers[n], KotlinLike.json(numbers[n + 1]), KotlinLike.json(numbers[n + 2]),
                                  numbers[n + 3] != 0.0] as [Any])
                }
                workoutJson = ["name": labels[0], "steps": steps] as [String: Any]
            }
            // The desktop journal's header (`journal.settings_for`), so either app can resume or export it.
            let header: [String: Any] = [
                "start": Journal.isoformat(start),
                "name": name + (riding ? " / \(labels[0])" : ""),
                "route": key,
                "seed": seed,
                "workout": workoutJson,
                "source": KotlinLike.orNull(workout),
                "ftp": KotlinLike.orNull(ftp),
                "mass": settings.mass,
                "cda": settings.dragArea,
                "demo": trainer == nil,
                "trainer": KotlinLike.orNull(trainer?.selector),
                "hr": KotlinLike.orNull(trainer?.hrSelector),
                "gpx": "\(stem).gpx",
            ]
            let writer = try JournalWriter.create(exports.appendingPathComponent(stem + Journal.SUFFIX), header)
            screen = try RideScreen(self, session, writer, start, settings.mass, settings.dragArea, resumed: false, trainer: trainer)
        } catch {
            Engine.close(session)
            throw error
        }
    }

    /** yyyyMMdd-HHmmss-SSSSSS in UTC, the journal and GPX filename stamp. */
    private static func stamp(_ time: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyyMMdd-HHmmss"
        let seconds = time.timeIntervalSince1970
        let micros = KotlinLike.int(((seconds - seconds.rounded(.down)) * 1_000_000).rounded(.down))
        return f.string(from: time) + fmt("-%06d", min(micros, 999_999))
    }

    /**
     * Carries a saved ride on from its last sample, with its own course, workout, mass and CdA. A
     * trainer ride first reconnects the trainer and strap it was ridden with.
     */
    func resume(_ saved: Journal, _ back: @escaping () -> Screen) throws {
        let s = saved.settings
        if saved.optBoolean("demo", true) {
            try resume(saved, trainer: nil)
            return
        }
        guard let selector = s["trainer"] as? String, !selector.isEmpty else {
            throw AppError("That ride names no trainer to reconnect.")
        }
        let strap = (s["hr"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        connect(selector, strap, "Resuming with \(selector)", back) { trainer in
            do {
                try self.resume(saved, trainer: trainer)
            } catch {
                self.release(trainer)
                self.screen = Notice(self, "Cannot resume", error.message, "Back") { self.screen = back() }
            }
        }
    }

    private func resume(_ saved: Journal, trainer: Trainer?) throws {
        let s = saved.settings
        let session = try Engine.open(dataDir.path, KotlinLike.getString(s, "route"), KotlinLike.getLong(s, "seed"))
        do {
            let ftp = try KotlinLike.isNull(s, "ftp") ? 0.0 : KotlinLike.getDouble(s, "ftp")
            if let workout = s["workout"] as? [String: Any] {
                guard let steps = workout["steps"] as? [Any] else { throw AppError("JSONObject[\"steps\"] not found.") }
                var labels: [String] = []
                var numbers = [Double](repeating: 0, count: steps.count * 4)
                for (i, raw) in steps.enumerated() {
                    guard let step = raw as? [Any], step.count >= 2 else { throw AppError("JSONArray[\(i)] is not a workout step.") }
                    func at(_ k: Int) -> Any { k < step.count ? step[k] : NSNull() }
                    labels.append((step[0] as? String) ?? "\(step[0])")
                    numbers[i * 4] = try KotlinLike.number(step[1], "JSONArray[1]")
                    numbers[i * 4 + 1] = try at(2) is NSNull ? .nan : KotlinLike.number(at(2), "JSONArray[2]")
                    numbers[i * 4 + 2] = try at(3) is NSNull ? .nan : KotlinLike.number(at(3), "JSONArray[3]")
                    numbers[i * 4 + 3] = (at(4) as? Bool) ?? false ? 1.0 : 0.0
                }
                try Engine.useWorkout(session, ftp, KotlinLike.getString(workout, "name"), labels.joined(separator: "\n"), numbers)
            }
            if let trainer { try preflight(session, trainer) }
            let last = saved.samples.last
            if let last {
                try Engine.setRide(session, last.elapsed, last.distance, last.gain, last.watts.map { Double($0) } ?? .nan,
                                   last.cadence.map { Double($0) } ?? .nan, last.hr.map { Double($0) } ?? .nan)
            }
            let mass = try KotlinLike.getDouble(s, "mass")
            let cda = try KotlinLike.isNull(s, "cda") ? Settings.FALLBACK_CDA : KotlinLike.getDouble(s, "cda")
            // Carry the wall clock on from now, or a second after the last sample if the clock went back.
            let millis = KotlinLike.int((last?.wall ?? 0.0) * 1000) + (last != nil ? 1000 : 0)
            let after = try saved.start.addingTimeInterval(Double(millis) / 1000)
            let origin = max(Date(), after)
            let writer = try JournalWriter.resume(saved)
            screen = try RideScreen(self, session, writer, origin, mass, cda, resumed: true, trainer: trainer)
        } catch {
            Engine.close(session)
            throw error
        }
    }

    /** Leaves [trainer] at no load and disconnects it, on the Bluetooth queue. */
    func release(_ trainer: Trainer) {
        _ = Bluetooth.submit { () -> Void in
            if let issue = trainer.close() { NSLog("Spinlock: %@", issue) }
        }
    }

    static let SCENE_WIDTH = 320  // the desktop GUI's native scene width
    static let DEMO_FTP = 200
    static let DEMO_SENSORS = "Demo / scan sensors"
    private static let workQueue = DispatchQueue(label: "spinlock-work", attributes: .concurrent)

    /** Runs network or file work off the main thread. */
    static func work<T>(_ body: @escaping () throws -> T) -> Future<T> { Future<T>.run(on: workQueue, body) }

    static let GARAGE_ROAD = CGRect(x: 0, y: 36, width: Page.W, height: 444)
    static let ROAD = CGRect(x: 0, y: 36, width: Page.W, height: 504)
}

/**
 * A message with one button, or none while work is under way (`gui.notice`). [extra] adds a
 * second button left of it, as the upload result's View on Strava or Retry.
 */
final class Notice: Screen {
    private let app: App
    private let title: String
    private let detail: String
    private let button: String?
    private let extra: String?
    private let onExtra: () -> Void
    private let done: () -> Void

    init(_ app: App, _ title: String, _ detail: String, _ button: String?, extra: String? = nil,
         onExtra: @escaping () -> Void = {}, done: @escaping () -> Void) {
        self.app = app
        self.title = title
        self.detail = detail
        self.button = button
        self.extra = extra
        self.onExtra = onExtra
        self.done = done
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header("")
        p.text(title, 32, 170, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        if let button { p.button("continue", 775, 532, 168, 44, button, primary: true) }
        if let extra { p.button("extra", 595, 532, 168, 44, extra) }
    }

    func action(_ name: String) {
        if button != nil && (name == "continue" || name == "escape") { done() }
        if extra != nil && name == "extra" { onExtra() }
    }
}

/**
 * A notice while [future] runs off the main thread (`gui.during`). Its result goes to [done], or
 * its failure to [failed]; Back calls [cancel], if given, and the result is then ignored.
 * iOS has no Back key, so a cancellable wait shows a Back button.
 */
final class Waiting<T>: Screen {
    private let app: App
    private let title: String
    private let detail: String
    private let future: Future<T>
    private let cancel: (() -> Void)?
    private let failed: (Error) -> Void
    private let done: (T) -> Void

    init(_ app: App, _ title: String, _ detail: String, _ future: Future<T>, cancel: (() -> Void)? = nil,
         failed: @escaping (Error) -> Void, done: @escaping (T) -> Void) {
        self.app = app
        self.title = title
        self.detail = detail
        self.future = future
        self.cancel = cancel
        self.failed = failed
        self.done = done
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header("")
        p.text(title, 32, 170, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        if cancel != nil { p.button("cancel", 33, 532, 120, 44, "Back") }
        if !future.isDone || app.screen !== self { return }
        let result: T
        do {
            result = try future.get()
        } catch {
            failed(error)
            return
        }
        done(result)
    }

    func action(_ name: String) {
        if name == "escape" || name == "cancel", let cancel { cancel() }
    }
}

/** The ride setup screen (`gui.setup`): course, workout, settings and saved rides. */
final class Setup: Screen {
    private let app: App

    init(_ app: App) { self.app = app }

    func draw(_ now: Int64) {
        let p = app.page
        let image: CGImage
        do {
            image = try app.preview()
        } catch {
            app.wentWrong(error, now)
            return
        }
        let info = app.previewInfo
        p.header("RIDE SETUP")
        p.draw(image, App.GARAGE_ROAD)
        p.text(KotlinLike.before(app.previewName, " ("), 16, 488, 34)
        p.text(fmt("%.2f KM    /    %.0f M ASCENT", info[0] / 1000, info[1]), 17, 524, 17, Page.MUTED)
        p.button("left", 387, 496, 49, 37, " <")
        p.button("right", 444, 496, 49, 37, " >")
        p.button("settings", 507, 496, 112, 37, "Settings")
        p.profile(app.previewName, app.previewElevations, 0.0, 735, 501)
        p.rect(0, 551, Page.W, Page.H - 551, Page.DECK)
        p.text("SENSORS", 16, 569, 16, Page.MUTED)
        p.button("source", 80, 558, 251, 35, app.sensorName)
        p.text("WORKOUT", 353, 569, 16, Page.MUTED)
        p.button("workout", 430, 558, 230, 35, app.workoutLabel())
        p.button("rides", 672, 558, 110, 35, "Saved rides")
        p.button("start", 792, 558, 151, 35, "Start ride    >", primary: true)
    }

    func action(_ name: String) {
        let n = app.courses.count
        switch name {
        case "escape": app.exit()
        case "left": app.course = (app.course - 1 + n) % n
        case "right": app.course = (app.course + 1) % n
        case "workout": chooseWorkout()
        case "source": Sensors(app) { self.app.screen = self }.start()
        case "settings": app.screen = SettingsScreen(app, riding: false) { self.app.screen = self }
        case "rides": app.screen = SavedRides(app) { self.app.screen = self }
        case "start": start()
        default: break
        }
    }

    /** Free ride, the built-in intervals, an imported FIT or ZWO file, or a new import. */
    private func chooseWorkout() {
        let choices: [(String, String)] = [("Free ride", ""), ("Intervals", "intervals")] +
            app.workoutFiles().map { ($0, $0) } + [("Import a FIT or ZWO file...", Setup.IMPORT)]
        app.screen = Choose(app, "Workout", choices, "WORKOUT",
                            detail: "Imported files stay here. FIT workouts from JOIN and ZWO files work.") { picked in
            if let picked {
                if picked == Setup.IMPORT {
                    self.app.host.pickWorkout()
                } else {
                    self.app.workout = picked.isEmpty ? nil : picked
                }
            }
            self.app.screen = self
        }
    }

    /** Asks for an FTP a trainer workout needs, connects the trainer, then starts (`gui.garage` start). */
    private func start() {
        guard let address = app.trainer else {
            app.attempt("Cannot start ride", { self }) { try self.app.startRide(nil) }
            return
        }
        if app.workout != nil && app.settings.ftp == nil {
            app.screen = Prompt<Double>(app, "Functional threshold power",
                                        "Enter your FTP in watts for this trainer workout. It is saved in your settings.", "", "W",
                                        check: { text in
                                            guard let ftp = try Settings.check("ftp", text) else {
                                                throw AppError("Enter your FTP in watts.")
                                            }
                                            return ftp
                                        },
                                        button: "Use FTP") { saved, value in
                self.app.screen = self
                if saved, let value {
                    self.app.attempt("Could not save settings", { self }) {
                        let updated = self.app.settings.with("ftp", value)
                        try Settings.save(self.app.configFile, updated)
                        self.app.settings = updated
                        self.start()
                    }
                }
            }
            return
        }
        app.connect(address, app.hr, app.sensorName, { self }) { trainer in
            self.app.attempt("Cannot start ride", { self }) {
                do {
                    try self.app.startRide(trainer)
                } catch {
                    self.app.release(trainer)
                    throw error
                }
            }
        }
    }

    private static let IMPORT = "\u{0}import"
}

/**
 * Sends trainer targets (`__main__.RideControl`): at most one write a second while a ramp or the
 * road changes, but at once at a step or mode boundary. Writes run on the Bluetooth queue, one at
 * a time; a failed one surfaces through [check] and stops the ride.
 */
final class RideControl {
    private let trainer: Trainer?
    var last: (String, Double?)?
    private var lastChange = -Double.infinity
    private var stepIndex: Int?
    private var inflight: [Future<Void>] = []

    init(_ trainer: Trainer?) { self.trainer = trainer }

    /** Runs [op] on the Bluetooth queue after the writes already queued. */
    func send(_ op: @escaping (Trainer) throws -> Void) {
        guard let t = trainer else { return }
        inflight.append(Bluetooth.submit { try op(t) })
    }

    /** Rethrows the failure of any finished write. */
    func check() throws {
        while let first = inflight.first, first.isDone {
            inflight.removeFirst()
            do {
                try first.get()
            } catch let e as TrainerError {
                throw e
            } catch {
                throw TrainerError(error.message.isEmpty ? "Trainer write failed." : error.message, cause: error)
            }
        }
    }

    /** Applies the step's target (NaN [watts] for none) or the road [grade]. Returns the mode and setting in force. */
    @discardableResult
    func apply(_ watts: Double, _ flatRoad: Bool, _ index: Int?, _ grade: Double, _ elapsed: Double) throws -> (String, Double?)? {
        try check()
        if !inflight.isEmpty { return last }  // the trainer is still taking the previous write
        let command: (String, Double?)
        if !watts.isNaN {
            if let trainer {
                let power = try trainer.supportedPower(watts)
                command = ("ERG", Double(power))
            } else {
                command = ("ERG", watts)
            }
        } else if trainer.map({ $0.canSimulate }) ?? true {
            command = ("SLOPE", flatRoad ? 0.0 : (grade * 1000).rounded(.toNearestOrEven) / 1000 + 0.0)
        } else {
            command = ("METERS ONLY", nil)
        }
        let previous = last
        if !RideControl.same(command, previous) {
            let boundary = previous == nil || previous!.0 != command.0 || stepIndex != index
            if boundary || elapsed - lastChange >= 1 {
                switch command.0 {
                case "ERG":
                    let target = KotlinLike.int(command.1 ?? 0)
                    send { try $0.setPower(target) }
                case "SLOPE":
                    let target = command.1 ?? 0
                    send { try $0.setGrade(target) }
                default:
                    send { try $0.freeRide() }
                }
                last = command
                lastChange = elapsed
            }
        }
        stepIndex = index
        return last
    }

    private static func same(_ a: (String, Double?), _ b: (String, Double?)?) -> Bool {
        guard let b else { return false }
        return a.0 == b.0 && a.1 == b.1
    }
}

/**
 * A ride (`gui.draw` and `__main__.ride_loop`): the world and rider, the header with lap and
 * course profile, the stats bar, and Pause, Finish and Save for later. Samples go to the ride
 * journal about once a second. With a [trainer], readings come from it and workout targets or the
 * road's grade go to it; without one, the engine's demo sensors ride.
 */
final class RideScreen: Screen {
    private let app: App
    private let session: Session
    private let writer: JournalWriter
    private let origin: Date
    var mass: Double
    var cda: Double
    private let trainer: Trainer?
    private var s = [Double](repeating: .nan, count: Engine.STATS)
    private let info: [Double]
    private let elevations: [Double]
    private let course: String
    private let offset: Double  // wall seconds at startClock
    private let control: RideControl
    private var startClock: Int64 = 0
    private var previous: Int64 = 0
    private var lastSample = -Double.infinity
    private var lastWall: Double?
    private var newSegment: Bool
    private var paused = false
    private var ended = false

    init(_ app: App, _ session: Session, _ writer: JournalWriter, _ origin: Date, _ mass: Double, _ cda: Double,
         resumed: Bool, trainer: Trainer? = nil) throws {
        self.app = app
        self.session = session
        self.writer = writer
        self.origin = origin
        self.mass = mass
        self.cda = cda
        self.trainer = trainer
        newSegment = resumed
        offset = origin.timeIntervalSince(writer.start)
        control = RideControl(trainer)
        app.closePreview()
        info = try Engine.routeInfo(session)
        elevations = try Engine.elevations(session, 118)
        course = try Engine.routeName(session)
        try Engine.stats(session, &s)
        app.ride = self
    }

    private func record(_ now: Int64) throws {
        let wall = offset + Double(now - startClock) / 1e9
        if lastWall == nil || wall - lastWall! >= 0.001 {
            try writer.append(wall, s, newSegment)
            newSegment = false
            lastWall = wall
        }
        lastSample = s[Engine.ELAPSED]
    }

    func pause() throws {
        if paused || ended { return }
        // Close the segment at the last active moment, not when the pause ends.
        if lastWall != nil && s[Engine.ELAPSED] > lastSample + 0.001 { try record(previous) }
        control.send { try $0.pause() }
        try Engine.stop(session)
        try Engine.stats(session, &s)
        paused = true
    }

    private func unpause(_ now: Int64) {
        control.last = nil  // reapply this block's target before the trainer resumes
        paused = false
        newSegment = true
        previous = now
    }

    private func readings(_ dt: Double) throws {
        if let t = trainer {
            let (watts, cadence, hr) = t.telemetry()
            try Engine.tickLive(session, dt, mass, cda, watts ?? .nan, cadence ?? .nan, hr ?? .nan)
        } else {
            try Engine.tickDemo(session, dt, mass, cda)
        }
        try Engine.stats(session, &s)
    }

    private func tick(_ now: Int64) throws {
        if let t = trainer, !t.connected || t.controlLost {
            throw TrainerError("Trainer disconnected or control was lost. Ride stopped.")
        }
        try control.check()
        if paused { return }
        let index: Int? = s[Engine.STEP_INDEX].isNaN ? nil : KotlinLike.int(s[Engine.STEP_INDEX])
        try control.apply(s[Engine.TARGET], s[Engine.FLAT_ROAD] == 1.0, index, s[Engine.GRADE], s[Engine.ELAPSED])
        if startClock == 0 {
            startClock = now
            previous = now
            try readings(0.0)  // the first sensor reading
            try record(now)
            return
        }
        let end = s[Engine.WORKOUT_LEN].isNaN ? Double.infinity : s[Engine.WORKOUT_LEN]
        let boundary = min(end - s[Engine.ELAPSED], s[Engine.STEP_LEFT].isNaN ? Double.infinity : s[Engine.STEP_LEFT])
        // Stop exactly on step boundaries; cap long gaps so a stalled frame does not leap ahead.
        let dt = min(min(Double(now - previous) / 1e9, RideScreen.MAX_STEP), boundary)
        previous = now
        try readings(max(0.0, dt))
        if s[Engine.ELAPSED] - lastSample >= 1 { try record(now) }
        if s[Engine.ELAPSED] >= end { try self.end(finish: true) }
    }

    /**
     * Finish (sync, export the GPX and drop the journal, then upload it if Strava wants it) or save
     * for later (keep the journal). Either way the trainer is left at no load and disconnected.
     */
    func end(finish: Bool, quietly: Bool = false) throws {
        if ended { return }
        ended = true
        app.ride = nil
        do {
            defer {
                Engine.close(session)
                if let t = trainer { app.release(t) }
            }
            if lastWall != nil && s[Engine.ELAPSED] > lastSample + 0.001 { try record(previous) }
            try writer.close()
        }
        if quietly { return }
        let setup: () -> Screen = { Setup(self.app) }
        app.attempt("Cannot finish ride", setup) {
            if !FileManager.default.fileExists(atPath: self.writer.file.path) {
                self.app.screen = Setup(self.app)
            } else if finish {
                let gpx = try Journal.export(Journal.read(self.writer.file))
                if Strava.wantsUpload(demo: self.trainer == nil) {
                    Upload(self.app, gpx: gpx) { self.app.screen = Setup(self.app) }.start()
                } else {
                    self.app.screen = Notice(self.app, "Ride saved", gpx.path, "Close") { self.app.screen = Setup(self.app) }
                }
            } else {
                self.app.screen = Notice(self.app, "Saved for later",
                                         "Resume it from Saved rides on the setup screen. \(self.writer.file.path)", "Close") {
                    self.app.screen = Setup(self.app)
                }
            }
        }
    }

    /** A trainer failure: keep the ride for later and say why it stopped (`gui.launch`). */
    private func stopped(_ e: TrainerError) throws {
        try end(finish: false, quietly: true)
        let kept = FileManager.default.fileExists(atPath: writer.file.path) ? " The ride is saved; resume it from Saved rides." : ""
        app.screen = Notice(app, "Ride stopped", e.message + kept, "Close") { self.app.screen = Setup(self.app) }
    }

    func draw(_ now: Int64) {
        do {
            do {
                try tick(now)
            } catch let e as TrainerError {
                try stopped(e)
                return
            }
            if ended { return }
            let p = app.page
            let setting = control.last
            let target = setting?.0 == "ERG" ? (setting?.1 ?? .nan) : Double.nan
            let source = trainer == nil ? "DEMO" : "LIVE"
            p.header(paused ? "PAUSED" : "\(source) / \(setting?.0 ?? "SLOPE")", KotlinLike.before(course, " ("))
            try app.world(session, paused, App.ROAD)
            app.rider(App.ROAD, s, paused)
            let laps = 1 + KotlinLike.int((s[Engine.DISTANCE] / info[0]).rounded(.down))
            p.text(fmt("LAP %02d    %.2f KM", laps, s[Engine.DISTANCE] / 1000), 490, 11, 18, Page.MUTED)
            p.profile(course, elevations, s[Engine.DISTANCE].truncatingRemainder(dividingBy: info[0]) / info[0], 651, 8, 118, 20)
            let cells: [(Int, String, String, String, UInt32)] = [
                (14, "POWER", whole(s[Engine.WATTS]), "W", Page.ORANGE),
                (149, "SPEED", fmt("%.1f", s[Engine.SPEED] * 3.6), "km/h", Page.PAPER),
                (285, "CADENCE", whole(s[Engine.CADENCE]), "rpm", Page.PAPER),
                (407, "HEART RATE", whole(s[Engine.HR]), "bpm", Page.MINT),
            ]
            for (x, label, value, unit, color) in cells {
                if x != 14 { p.line(x - 10, 548, x - 10, 592, Page.LINE) }
                p.text(label, CGFloat(x), 546, 17, Page.MUTED)
                let width = p.text(value, CGFloat(x), 560, 43, color)
                p.text(unit, CGFloat(x) + width + 4, 577, 19, Page.MUTED)
            }
            p.text("RIDE TIME", 536, 546, 17, Page.MUTED)
            p.text(clock(s[Engine.ELAPSED]), 536, 568, 29)
            p.text(fmt("%+.1f%% grade", s[Engine.GRADE] * 100), 640, 548, 19)
            p.text(fmt("%.0f m climbed", s[Engine.GAIN]), 640, 576, 18, Page.MUTED)
            p.gear("settings", 752, 554, 34, 34)
            p.button("pause", 794, 544, 62, 26, paused ? "Resume" : "Pause")
            p.button("finish", 864, 544, 82, 26, "Finish")
            p.button("save", 794, 573, 152, 26, "Save for later")
            if paused || !s[Engine.WORKOUT_LEN].isNaN {
                var label = paused ? "Paused" : "\(Engine.stepLabel(session))   \(clock(s[Engine.STEP_LEFT]))"
                if !target.isNaN && !paused { label += "   \(KotlinLike.round(target)) W" }
                let width = min(CGFloat(Page.W) - 30, 20 + p.textWidth(label, 20))
                p.rect(14, 49, Int(width), 27, Page.INK)
                p.text(label, 24, 55, 20, Page.ORANGE)
            }
        } catch {
            app.wentWrong(error, now)
        }
    }

    func action(_ name: String) {
        do {
            switch name {
            case "pause", "escape":
                if paused { unpause(nanoTime()) } else { try pause() }
            case "finish": try end(finish: true)
            case "save": try end(finish: false)
            case "settings":
                // Settings open over a paused ride; weight and CdA changes reach the next tick.
                try pause()
                app.screen = SettingsScreen(app, riding: true) {
                    self.mass = self.app.settings.mass
                    self.cda = self.app.settings.dragArea
                    self.app.screen = self
                }
            default: break
            }
        } catch {
            app.wentWrong(error)
        }
    }

    private func whole(_ v: Double) -> String { v.isNaN ? "--" : String(KotlinLike.round(v)) }

    private static let MAX_STEP = 0.25
}

/** The settings page (`gui.settings_page`): rider and bike weight, FTP and CdA. */
final class SettingsScreen: Screen {
    private let app: App
    private let riding: Bool
    private let done: () -> Void

    init(_ app: App, riding: Bool, done: @escaping () -> Void) {
        self.app = app
        self.riding = riding
        self.done = done
    }

    func draw(_ now: Int64) {
        let p = app.page
        let settings = app.settings
        p.header("SETTINGS")
        p.text("Rider settings", 24, 58, 42)
        let hints: [String: String] = [
            "rider_kg": "Climbing mass, and the CdA estimate when CdA is auto",
            "bike_kg": fmt("Added to rider weight: %.1f kg in total", settings.mass),
            "ftp": "Workout targets. Empty rides demo workouts at \(App.DEMO_FTP) W",
            "cda": "Drag area. Clear it to estimate from rider weight",
        ]
        for (row, entry) in Settings.FIELDS.enumerated() {
            let key = entry.0
            let field = entry.1
            let y = 112 + row * 62
            let value = settings[key]
            let shown: String
            if key == "cda" && value == nil {
                shown = fmt("auto  %.3f ", settings.dragArea) + field.unit
            } else if let value {
                shown = "\(Settings.g(value)) \(field.unit)"
            } else {
                shown = "not set"
            }
            p.text(field.label, 24, CGFloat(y + 12), 25)
            p.button(key, 220, y, 250, 44, shown)
            p.text(hints[key] ?? "", 490, CGFloat(y + 14), 19, Page.MUTED)
        }
        let account: String
        do {
            let data = try Strava.load()
            account = Strava.linked(data) ? "On: \((data["athlete"] as? String) ?? "")" : "Set up"
        } catch {
            account = "Needs attention"
        }
        p.text("Strava", 24, 372, 25)
        p.button("strava", 220, 360, 250, 44, account)
        p.text("Upload finished rides to your Strava account", 490, 374, 19, Page.MUTED)
        if riding { p.text("Weight and CdA apply now. Workout targets keep the FTP the ride started with.", 24, 424, 19, Page.MINT) }
        if !app.settingsProblem.isEmpty { p.textBlock(app.settingsProblem, 24, 452) }
        p.text("Saved in \(app.configFile.path)", 24, 510, 17, Page.MUTED)
        p.button("done", 775, 532, 168, 44, "Done", primary: true)
    }

    func action(_ name: String) {
        if name == "done" || name == "escape" {
            done()
            return
        }
        if name == "strava" {
            app.screen = StravaScreen(app) { self.app.screen = self }
            return
        }
        guard let field = Settings.FIELDS.first(where: { $0.0 == name })?.1 else { return }
        var detail = "From \(Settings.g(field.low)) to \(Settings.g(field.high)) \(field.unit)."
        if field.optional {
            detail += name == "cda" ? " Leave it empty to estimate it from rider weight."
                : " Leave it empty to be asked before a trainer workout. Demos ride at \(App.DEMO_FTP) W."
        }
        let current = app.settings[name]
        app.screen = Prompt<Double?>(app, field.label, detail, current.map { Settings.g($0) } ?? "", field.unit,
                                     check: { text in try Settings.check(name, text) }) { saved, value in
            if saved {
                do {
                    let updated = self.app.settings.with(name, value ?? nil)
                    try Settings.save(self.app.configFile, updated)
                    self.app.settings = updated
                    self.app.settingsProblem = ""
                } catch {
                    self.app.settingsProblem = "Could not save settings: \(error.message)"
                }
            }
            self.app.screen = self
        }
    }
}

/** The on-screen keypads: Prompt.NUMBER_KEYS, DIGIT_KEYS and HEX_KEYS. */
enum PromptKeys {
    case number, digits, hex

    static let NUMBER_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", ".", "Del"]
    static let DIGIT_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "Del"]
    static let HEX_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "a", "b", "c", "d", "e", "f", "Del"]

    var list: [String] {
        switch self {
        case .number: return PromptKeys.NUMBER_KEYS
        case .digits: return PromptKeys.DIGIT_KEYS
        case .hex: return PromptKeys.HEX_KEYS
        }
    }
}

/**
 * Edits one line with an on-screen keypad (`gui.prompt`). The current value starts selected, so
 * typing replaces it. [check] throws to keep the prompt open. [keys] is the keypad; [paste] adds a
 * Paste button for the clipboard, and [secret] shows stars.
 */
final class Prompt<T>: Screen {
    private let app: App
    private let title: String
    private let detail: String
    private let unit: String
    private let check: (String) throws -> T
    private let keys: PromptKeys
    private let paste: Bool
    private let secret: Bool
    private let button: String
    private let done: (_ saved: Bool, _ value: T?) -> Void
    private var value: String
    private var selected: Bool
    private var problem = ""
    private let longest: Int

    init(_ app: App, _ title: String, _ detail: String, _ start: String, _ unit: String,
         check: @escaping (String) throws -> T, keys: PromptKeys = .number, paste: Bool = false,
         secret: Bool = false, button: String = "Save", done: @escaping (_ saved: Bool, _ value: T?) -> Void) {
        self.app = app
        self.title = title
        self.detail = detail
        self.unit = unit
        self.check = check
        self.keys = keys
        self.paste = paste
        self.secret = secret
        self.button = button
        self.done = done
        value = start
        selected = !start.isEmpty
        longest = keys == .number ? 12 : 200
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header("")
        p.text(title, 32, 170, 49, Page.ORANGE)
        p.textBlock(detail, 33, 230)
        let x = 33
        let y = 300
        p.rect(x, y, Page.W - 66, 58, Page.DECK)
        p.rect(x, y, Page.W - 66, 1, Page.ORANGE); p.rect(x, y + 57, Page.W - 66, 1, Page.ORANGE)
        p.rect(x, y, 1, 58, Page.ORANGE); p.rect(Page.W - 34, y, 1, 58, Page.ORANGE)
        let shown = String((secret ? String(repeating: "*", count: value.count) : value).suffix(44))
        if selected { p.rect(x + 10, y + 10, Int(p.textWidth(shown, 38)) + 8, 36, Page.LINE) }
        let width = p.text(shown, CGFloat(x + 14), CGFloat(y + 15), 38)
        if !selected && (now / 500_000_000) % 2 == 0 { p.rect(x + 16 + Int(width), y + 13, 3, 32, Page.ORANGE) }
        if !unit.isEmpty { p.text(unit, CGFloat(Page.W - 47), CGFloat(y + 19), 25, Page.MUTED, right: true) }
        if !problem.isEmpty { p.text(problem, 33, 372, 21, Page.ORANGE) }
        let list = keys.list
        if list.count <= 12 {
            for (i, key) in list.enumerated() { p.button("key\(key)", 33 + i * 74, 404, 70, 56, key, size: 30, center: true) }
        } else {
            for (i, key) in list.enumerated() {
                p.button("key\(key)", 33 + i % 12 * 74, 400 + i / 12 * 58, 70, 52, key, size: 30, center: true)
            }
        }
        p.button("cancel", 33, 532, 120, 44, "Back")
        p.button("clear", 166, 532, 120, 44, "Clear")
        if paste { p.button("paste", 299, 532, 120, 44, "Paste") }
        p.button("continue", 775, 532, 168, 44, button, primary: true)
    }

    func action(_ name: String) {
        if name == "cancel" || name == "escape" {
            done(false, nil)
        } else if name == "clear" {
            value = ""
            selected = false
        } else if name == "paste" && paste {
            let text = app.host.clipboard().map { s in
                String(String.UnicodeScalarView(s.unicodeScalars.filter { !KotlinLike.isISOControl($0) }))
            }
            if let text, !text.isEmpty {
                value = String(((selected ? "" : value) + text).prefix(longest))
                selected = false
            } else {
                problem = "The clipboard is empty. Copy the value first."
            }
        } else if name == "keyDel" {
            value = selected ? "" : String(value.dropLast())
            selected = false
        } else if name.hasPrefix("key") {
            value = String(((selected ? "" : value) + String(name.dropFirst(3))).prefix(longest))
            selected = false
        } else if name == "continue" {
            let checked: T
            do {
                checked = try check(value.trimmingCharacters(in: .whitespacesAndNewlines))
            } catch {
                problem = error.message.isEmpty ? "Not a valid value." : error.message
                return
            }
            done(true, checked)
        }
    }
}

/** Rows to pick from, six a page (`gui.choose`). [picked] gets the row's value, or nil for Back. */
final class Choose<T>: Screen {
    private let app: App
    private let title: String
    private let choices: [(String, T)]
    private let section: String
    private let detail: String?
    private let extra: String?
    private let onExtra: () -> Void
    private let picked: (T?) -> Void
    private var page = 0

    init(_ app: App, _ title: String, _ choices: [(String, T)], _ section: String, detail: String? = nil,
         extra: String? = nil, onExtra: @escaping () -> Void = {}, picked: @escaping (T?) -> Void) {
        self.app = app
        self.title = title
        self.choices = choices
        self.section = section
        self.detail = detail
        self.extra = extra
        self.onExtra = onExtra
        self.picked = picked
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header(section)
        p.text(title, 24, 52, 42)
        if let detail { p.text(detail, 24, 99, 21, Page.MUTED) }
        for (row, choice) in choices.dropFirst(page * 6).prefix(6).enumerated() {
            p.button("\(page * 6 + row)", 24, 133 + row * 54, 912, 44, choice.0)
        }
        p.button("cancel", 24, 523, 108, 40, "Back")
        if let extra { p.button("extra", 147, 523, 108, 40, extra) }
        if page > 0 { p.button("left", 681, 523, 120, 40, "Previous") }
        if (page + 1) * 6 < choices.count { p.button("right", 816, 523, 120, 40, "Next") }
    }

    func action(_ name: String) {
        if let index = Int(name), choices.indices.contains(index) {
            picked(choices[index].1)
        } else if name == "cancel" || name == "escape" {
            picked(nil)
        } else if name == "extra" && extra != nil {
            onExtra()
        } else if name == "left" && page > 0 {
            page -= 1
        } else if name == "right" && (page + 1) * 6 < choices.count {
            page += 1
        }
    }
}

/** Saved rides (`gui.saved_rides`): resume, finish and export, or remove a ride journal. */
final class SavedRides: Screen {
    private let app: App
    private let back: () -> Void
    private var next: Screen?

    init(_ app: App, _ back: @escaping () -> Void) {
        self.app = app
        self.back = back
    }

    func draw(_ now: Int64) {
        let screen = next ?? list()
        next = screen
        app.screen = screen
        screen.draw(now)
    }

    func action(_ name: String) {}

    private func again() {
        next = nil
        app.screen = self
    }

    private func list() -> Screen {
        let entries: [(String, URL)] = Journal.cached(app.exports).map { ($0.0, $0.1) }
        if entries.isEmpty {
            return Notice(app, "No saved rides", "Rides you save for later appear here.", "Back", done: back)
        }
        return Choose(app, "Select a saved ride", entries, "SAVED RIDES") { file in
            if let file { self.open(file) } else { self.back() }
        }
    }

    private func open(_ file: URL) {
        var detail = ""
        var actions: [(String, String)] = []
        var saved: Journal?
        do {
            let journal = try Journal.read(file)
            saved = journal
            detail = try journal.summary()
            let finished = try journal.finished
            if !finished { actions.append(("Resume ride", "resume")) }
            actions.append(("Finish ride and export GPX", "finish"))
        } catch {
            detail = "Cannot read ride: \(error.message)"
        }
        actions.append(("Remove from ride cache", "remove"))
        let journal = saved
        app.screen = Choose(app, file.lastPathComponent, actions, "SAVED RIDES", detail: detail) { action in
            let stay: () -> Screen = {
                self.next = nil
                return self
            }
            self.app.attempt("Cannot update ride", stay) {
                switch action {
                case nil:
                    self.again()
                case "resume"?:
                    try self.app.resume(journal!, stay)
                case "finish"?:
                    let gpx = try Journal.export(journal!)
                    if Strava.wantsUpload(demo: journal!.optBoolean("demo", true)) {
                        Upload(self.app, gpx: gpx) { self.again() }.start()
                    } else {
                        self.app.screen = Notice(self.app, "Ride exported", gpx.path, "Back") { self.again() }
                    }
                case "remove"?:
                    self.app.screen = Choose(self.app, "Remove this cached ride?", [("Remove cached ride", true)],
                                             "SAVED RIDES", detail: "\(file.lastPathComponent) will be deleted. Any GPX is kept.") { confirm in
                        if confirm == true { try? FileManager.default.removeItem(at: file) }
                        self.again()
                    }
                default:
                    break
                }
            }
        }
    }
}
