import AuthenticationServices
import UIKit
import UniformTypeIdentifiers

/** Spinlock's entry point: one window, no storyboard and no scenes, showing [MainViewController]. */
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    private var main: MainViewController?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        let window = UIWindow(frame: UIScreen.main.bounds)
        let main = MainViewController()
        window.rootViewController = main
        window.makeKeyAndVisible()
        self.window = window
        self.main = main
        application.isIdleTimerDisabled = true  // keep the screen on during a ride
        return true
    }

    func applicationDidEnterBackground(_ application: UIApplication) {
        main?.background()  // a ride pauses when the app leaves the screen
    }

    func applicationWillTerminate(_ application: UIApplication) {
        main?.close()
    }
}

/** Spinlock: ride setup, rides, settings and saved rides on one full-screen view. */
final class MainViewController: UIViewController, Host, UIDocumentPickerDelegate,
    ASWebAuthenticationPresentationContextProviding {
    private var app: App!
    private var spinlock: SpinlockView!
    private var signInSession: ASWebAuthenticationSession?

    override func loadView() {
        let files = FileManager.default
        let support = files.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let documents = files.urls(for: .documentDirectory, in: .userDomainMask)[0]
        try? files.createDirectory(at: support, withIntermediateDirectories: true)
        // Ride journals and GPX files, shown in the Files app.
        let exports = documents.appendingPathComponent("exports", isDirectory: true)
        try? files.createDirectory(at: exports, withIntermediateDirectories: true)
        Strava.file = support.appendingPathComponent(Strava.FILE)
        app = App(self, courseData(), exports, support.appendingPathComponent(Settings.FILE),
                  support.appendingPathComponent("workouts", isDirectory: true))
        spinlock = SpinlockView(app)
        view = spinlock
    }

    /** The bundled course tables: the engine reads them in place from the app's "data" folder. */
    private func courseData() -> URL {
        Bundle.main.url(forResource: "data", withExtension: nil)
            ?? Bundle.main.bundleURL.appendingPathComponent("data", isDirectory: true)
    }

    override var prefersStatusBarHidden: Bool { true }
    override var prefersHomeIndicatorAutoHidden: Bool { true }
    override var supportedInterfaceOrientations: UIInterfaceOrientationMask { .landscape }

    /** The app went to the background: stop the ride clock. */
    func background() { app.background() }

    /** Saves a running ride for later before the app ends. */
    func close() {
        spinlock.stop()
        app.close()
    }

    // MARK: Host

    func exit() {}  // iOS apps do not close themselves

    func bluetoothMissing() -> Bool { Bluetooth.missing() }

    func requestBluetooth() {
        Bluetooth.ask { [weak self] in self?.spinlock.send("permissions") }
    }

    func openUrl(_ url: String) -> Bool {
        guard let target = URL(string: url) else { return false }
        UIApplication.shared.open(target)
        return true
    }

    func clipboard() -> String? { UIPasteboard.general.string }

    func pickWorkout() {
        let types = [("fit", UTType.data), ("zwo", UTType.xml)].map { UTType(filenameExtension: $0.0) ?? $0.1 }
        let picker = UIDocumentPickerViewController(forOpeningContentTypes: types, asCopy: true)
        picker.delegate = self
        picker.allowsMultipleSelection = false
        present(picker, animated: true)
    }

    func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
        guard let url = urls.first else { return }
        spinlock.send(MainViewController.read(url))
    }

    func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {}

    /** Reads a picked workout file, refusing one too big to be a workout. */
    private static func read(_ url: URL) -> Imported {
        let name = url.lastPathComponent.isEmpty ? "workout" : url.lastPathComponent
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        do {
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            let data = try handle.read(upToCount: MAX_WORKOUT + 1) ?? Data()
            if data.count > MAX_WORKOUT {
                throw AppError("\(name) is larger than \(MAX_WORKOUT >> 20) MB, too big for a workout.")
            }
            return Imported(name, data, nil)
        } catch {
            return Imported(name, nil, error.message)
        }
    }

    func signIn(_ url: URL, callbackScheme: String, done: @escaping (Result<URL, Error>) -> Void) {
        let session = ASWebAuthenticationSession(url: url, callbackURLScheme: callbackScheme) { [weak self] callback, error in
            DispatchQueue.main.async {
                self?.signInSession = nil
                if let callback {
                    done(.success(callback))
                } else {
                    done(.failure(error ?? AppError("Strava sign-in did not finish.")))
                }
            }
        }
        session.presentationContextProvider = self
        session.prefersEphemeralWebBrowserSession = false
        signInSession = session
        if !session.start() {
            signInSession = nil
            done(.failure(AppError("Could not open the Strava sign-in page.")))
        }
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        view.window ?? ASPresentationAnchor()
    }

    private static let MAX_WORKOUT = 4 << 20
}
