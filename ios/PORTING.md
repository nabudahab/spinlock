# Porting the Android app to iOS: shared conventions

The iOS app (`ios/Spinlock`) is a Swift port of the Android app (`android/app/src/main/kotlin/app/spinlock`).
Each Swift file mirrors one Kotlin file, keeping the Kotlin names (classes, functions, constants, comments)
so the two apps stay easy to compare. Swift 5 language mode, iOS 16+, UIKit only, no third-party packages.

## Already written (read these, don't change their API)
- `Support.swift`: `AppError(message)` (stands in for IllegalArgumentException/IOException/RuntimeException),
  `Error.message`, `fmt(pattern, args...)` (POSIX locale), `clock(seconds)`, `nanoTime()`,
  `Rides.dataDir: URL!`, `Future<T>` (isDone, complete(Result), get(timeout:), `Future.run(on: queue) { }`),
  `AtomicFlag` (AtomicBoolean).
- `Engine.swift`: `typealias Session = OpaquePointer`; `Engine.open(dataDir, course, seed) throws -> Session`,
  `Engine.position(s, distance) throws -> [Double]` (returns arrays instead of filling them),
  `Engine.stats(s, &out) throws`, `Engine.close(s)`, constants `Engine.ELAPSED` etc. Same names as Engine.kt.

## Mapping rules
- Kotlin `File` -> Foundation `URL` (file URLs). `File.path` -> `url.path`.
- Kotlin exceptions -> Swift `throws`. Throw `AppError("same message as Kotlin")`. Functions that can throw in
  Kotlin and whose callers catch must be `throws` in Swift. Keep the user-visible messages identical.
- `org.json.JSONObject` -> `[String: Any]` with `JSONSerialization`. Store numbers as Double/Int, null as `NSNull()`.
- Kotlin `Future`/`CompletableFuture`/executors -> `Future<T>` from Support.swift and `DispatchQueue`s.
- Kotlin `DoubleArray` -> `[Double]`, `ByteArray` -> `Data` or `[UInt8]`.
- Times: `Instant` -> `Date`. Monotonic -> `nanoTime()`.
- Kotlin `object X` -> `enum X` with static members (or a final class singleton when it needs state).

## The App side (written by the lead in App.swift / Page.swift; code against these signatures)
```swift
protocol Screen: AnyObject { func draw(_ now: Int64); func action(_ name: String) }

protocol Host: AnyObject {
    func exit()
    func bluetoothMissing() -> Bool            // true until the rider has allowed Bluetooth
    func requestBluetooth()                    // asks; the answer arrives as the "permissions" action
    func openUrl(_ url: String) -> Bool
    func clipboard() -> String?
    func pickWorkout()                         // the file arrives through app.imported(Imported)
    /// Strava sign-in in an ASWebAuthenticationSession; [done] runs on the main thread with the
    /// redirect URL, or an error (cancelled or failed).
    func signIn(_ url: URL, callbackScheme: String, done: @escaping (Result<URL, Error>) -> Void)
}

final class App {
    let host: Host; let page: Page; var screen: Screen
    let dataDir: URL, exports: URL, configFile: URL, workoutsDir: URL
    var settings: Settings
    var trainer: String?; var hr: String?; var sensorName: String
    static let DEMO_FTP = 200; static let DEMO_SENSORS = "Demo / scan sensors"
    static func work<T>(_ body: @escaping () throws -> T) -> Future<T>   // background queue
    func attempt(_ title: String, _ back: @escaping () -> Screen, _ body: () throws -> Void)
}

final class Notice: Screen {
    init(_ app: App, _ title: String, _ detail: String, _ button: String?, extra: String? = nil,
         onExtra: @escaping () -> Void = {}, done: @escaping () -> Void)
}
final class Waiting<T>: Screen {
    init(_ app: App, _ title: String, _ detail: String, _ future: Future<T>, cancel: (() -> Void)? = nil,
         failed: @escaping (Error) -> Void, done: @escaping (T) -> Void)
}
final class Choose<T>: Screen {
    init(_ app: App, _ title: String, _ choices: [(String, T)], _ section: String, detail: String? = nil,
         extra: String? = nil, onExtra: @escaping () -> Void = {}, picked: @escaping (T?) -> Void)
}
enum PromptKeys { case number, digits, hex }   // Prompt.NUMBER_KEYS / DIGIT_KEYS / HEX_KEYS
final class Prompt<T>: Screen {
    init(_ app: App, _ title: String, _ detail: String, _ start: String, _ unit: String,
         check: @escaping (String) throws -> T, keys: PromptKeys = .number, paste: Bool = false,
         secret: Bool = false, button: String = "Save", done: @escaping (_ saved: Bool, _ value: T?) -> Void)
}

final class Page {   // the 960 x 600 page; colours are 0xAARRGGBB UInt32
    static let W = 960, H = 600
    static let INK, DECK, LINE, PAPER, MUTED, ORANGE, MINT: UInt32
    var buttons: [(String, CGRect)]
    @discardableResult func text(_ value: String, _ x: CGFloat, _ y: CGFloat, _ size: Int = 15,
                                 _ color: UInt32 = Page.PAPER, right: Bool = false) -> CGFloat
    func textWidth(_ value: String, _ size: Int) -> CGFloat
    func rect(_ x: Int, _ y: Int, _ w: Int, _ h: Int, _ color: UInt32)
    func line(_ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int, _ color: UInt32, width: Int = 1)
    func button(_ name: String, _ x: Int, _ y: Int, _ w: Int, _ h: Int, _ title: String,
                primary: Bool = false, size: Int = 21, center: Bool = false)
    func header(_ mode: String, _ course: String = "")
    func textBlock(_ value: String, _ x: Int, _ y0: Int)
}
```
All screens and `App` state live on the main thread. Background work returns a `Future` that a `Waiting`
screen polls each frame.

## iOS differences
- Bluetooth: CoreBluetooth has no MAC addresses. A device's `address` is its `CBPeripheral.identifier.uuidString`.
- Strava sign-in: no local HTTP listener (iOS suspends the app while Safari is open). Use `Host.signIn` with
  redirect `spinlock://localhost/strava` (the callback domain on Strava's API page stays `localhost`).
- Files live in the app's Application Support directory (`Strava.file` etc. are set by the app at launch).

## More of Page.swift (already written)
- `Bitmap(width, height, fill:)` with `pixels: [UInt32]` (0xAARRGGBB), `set(x, y, color)`, `image(scale:) -> CGImage?`.
- `page.draw(image, rect)` draws a CGImage upright into a page rectangle, nearest-neighbour.
- `page.gear(name, x, y, w, h)`, `page.profile(key: String, elevations, fraction, x, y, width, height)`,
  `page.hit(x, y) -> String?`, `page.image() -> CGImage?`, `Rider.sprite(phase, blink) -> CGImage` (75 x 96).
