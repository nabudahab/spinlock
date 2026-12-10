import Foundation

/// A problem to show the rider, like Kotlin's IllegalArgumentException or IOException in the Android app.
struct AppError: LocalizedError, CustomStringConvertible {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
    var description: String { message }
}

extension Error {
    /// The text to show for any error: an [AppError]'s message, else the localized description.
    var message: String {
        if let e = self as? LocalizedError, let text = e.errorDescription { return text }
        return localizedDescription
    }
}

/// `String.format` that always writes "1.5", never a locale's "1,5".
func fmt(_ pattern: String, _ args: CVarArg...) -> String {
    String(format: pattern, locale: Locale(identifier: "en_US_POSIX"), arguments: args)
}

/// `screen.clock`: mm:ss, or h:mm:ss from an hour.
func clock(_ seconds: Double) -> String {
    let s = seconds.isNaN ? 0 : max(0, Int(seconds))
    return s >= 3600 ? fmt("%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60) : fmt("%02d:%02d", s / 60, s % 60)
}

/// Monotonic nanoseconds, like Java's System.nanoTime.
func nanoTime() -> Int64 { Int64(DispatchTime.now().uptimeNanoseconds) }

/// Where the app keeps course tables and ride journals. Set once by [App].
enum Rides {
    static var dataDir: URL!
}

/// The result of background work, polled by screens each frame (Java's Future/CompletableFuture).
final class Future<T> {
    private let lock = NSCondition()
    private var result: Result<T, Error>?

    init() {}

    var isDone: Bool { lock.lock(); defer { lock.unlock() }; return result != nil }

    /// Completes the future once; later calls are ignored. Returns whether this call completed it.
    @discardableResult
    func complete(_ value: Result<T, Error>) -> Bool {
        lock.lock(); defer { lock.unlock() }
        if result != nil { return false }
        result = value
        lock.broadcast()
        return true
    }

    /// Waits up to [timeout] seconds (forever when nil) for the result; throws its error, or AppError on timeout.
    func get(timeout: TimeInterval? = nil) throws -> T {
        lock.lock()
        let deadline = timeout.map { Date().addingTimeInterval($0) }
        while result == nil {
            if let deadline {
                if !lock.wait(until: deadline) && result == nil { lock.unlock(); throw AppError("Timed out") }
            } else {
                lock.wait()
            }
        }
        let r = result!
        lock.unlock()
        return try r.get()
    }

    /// Runs [body] on [queue] and completes the returned future with its result.
    static func run(on queue: DispatchQueue, _ body: @escaping () throws -> T) -> Future<T> {
        let f = Future<T>()
        queue.async { f.complete(Result { try body() }) }
        return f
    }
}

/// An atomic flag shared between threads (Java's AtomicBoolean).
final class AtomicFlag {
    private let lock = NSLock()
    private var value: Bool
    init(_ value: Bool = false) { self.value = value }
    func get() -> Bool { lock.lock(); defer { lock.unlock() }; return value }
    func set(_ v: Bool) { lock.lock(); value = v; lock.unlock() }
}
