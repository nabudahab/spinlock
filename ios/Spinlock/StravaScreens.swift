import AuthenticationServices
import UIKit

/// Settings > Strava (`gui.strava_page`): app keys, Connect, auto-upload, Disconnect and uploading a finished ride.
final class StravaScreen: Screen {
    private let app: App
    private var problem: String
    private let done: () -> Void
    private var data: [String: Any] = [:]

    init(_ app: App, problem: String = "", done: @escaping () -> Void) {
        self.app = app
        self.problem = problem
        self.done = done
    }

    func draw(_ now: Int64) {
        do {
            data = try Strava.load()
        } catch {
            if problem.isEmpty { problem = "\(error.message) Enter keys replaces the file." }
            data = [:]
        }
        let p = app.page
        p.header("STRAVA")
        p.text("Strava uploads", 24, 58, 42)
        if Strava.linked(data) {
            p.text("Connected as \(Strava.optString(data, "athlete"))", 24, 118, 34, Page.MINT)
            p.textBlock("Rides upload when you finish them. Demo rides never do. If an upload fails, the GPX stays " +
                "in exports/ and Upload a finished ride sends it later.", 24, 162)
            p.text("Auto-upload", 24, 262, 25)
            p.button("auto", 220, 250, 250, 44, Strava.autoUpload(data) ? "On" : "Off")
            p.text("Off keeps rides on this device only", 490, 264, 19, Page.MUTED)
            p.button("disconnect", 220, 312, 250, 44, "Disconnect")
            p.text("Revokes Spinlock's access. Your app keys stay saved", 490, 326, 19, Page.MUTED)
            p.button("upload", 24, 532, 260, 44, "Upload a finished ride")
        } else {
            // Spinlock has no shared Strava app, so each rider makes one: a minute's work on Strava.
            // The sign-in returns to spinlock://localhost/strava, so the callback domain is still localhost.
            let steps = [
                "1.  Sign in at Strava's API page. Creating an app needs a Strava subscription.",
                "2.  Create an application. Any name, category Training, website http://localhost",
                "3.  Set Authorization Callback Domain to  localhost",
                "4.  Copy its Client ID and Client Secret into Enter keys below",
                "5.  Select Connect and approve. Keep the box for uploading activities ticked.",
            ]
            for (row, step) in steps.enumerated() { p.text(step, 24, CGFloat(112 + row * 30), 22) }
            p.text(Strava.APP_PAGE, 50, 270, 22, Page.MINT)
            let id = Strava.optString(data, "client_id")
            p.text(!id.isEmpty ? "App keys saved: Client ID \(id)" : "No app keys yet", 24, 306, 22, Page.MUTED)
            p.button("website", 24, 340, 210, 44, "Open API page")
            p.button("keys", 246, 340, 180, 44, !id.isEmpty ? "Change keys" : "Enter keys")
            if !id.isEmpty {
                p.button("connect", 438, 340, 160, 44, "Connect", primary: true)
                p.button("forget", 610, 340, 180, 44, "Remove keys")
            }
        }
        if !problem.isEmpty { p.textBlock(problem, 24, 400) }
        // The full iOS container path is too long for one line; Application Support is private to the app.
        p.text("Keys and tokens: \(Strava.file.lastPathComponent) in Spinlock's app storage (only Spinlock can read it)",
               24, 510, 17, Page.MUTED)
        p.button("done", 775, 532, 168, 44, "Done", primary: true)
    }

    func action(_ name: String) {
        if name == "done" || name == "escape" {
            done()
            return
        }
        if !app.page.buttons.contains(where: { $0.0 == name }) { return }
        problem = ""
        do {
            switch name {
            case "website":
                if !app.host.openUrl(Strava.APP_PAGE) { problem = "No browser opened. Visit \(Strava.APP_PAGE) on any device." }
            case "keys":
                keys()
            case "connect":
                let login = try Strava.Login(data)
                app.screen = StravaConnect(app, login) { problem in
                    self.problem = problem
                    self.app.screen = self
                }
            case "auto":
                try Strava.change("auto_upload", !Strava.autoUpload(data))
            case "disconnect":
                app.screen = Waiting<Void>(app, "Disconnecting", "Revoking Spinlock's access on Strava.",
                                           App.work { try Strava.disconnect() },
                                           failed: { e in
                                               self.problem = e.message
                                               self.app.screen = self
                                           }) { _ in self.app.screen = self }
            case "forget":
                Strava.forget()
            case "upload":
                chooseRide()
            default:
                break
            }
        } catch {
            problem = error.message
        }
    }

    /// Client ID on the digit keypad, then the Client Secret, pasted or typed in hex (`gui.strava_keys`).
    private func keys() {
        let current = data
        app.screen = Prompt<String>(app, "Strava Client ID", "The number beside Client ID on your Strava API page.",
                                    Strava.optString(current, "client_id"), "", check: Strava.checkClientId,
                                    keys: .digits, paste: true, button: "Next") { saved, clientId in
            if saved, let clientId = clientId { self.secret(current, clientId) } else { self.app.screen = self }
        }
    }

    private func secret(_ current: [String: Any], _ clientId: String) {
        let saved = Strava.optString(current, "client_secret")
        let kept: String? = clientId == Strava.optString(current, "client_id") && !saved.isEmpty ? saved : nil
        app.screen = Prompt<String>(app, "Strava Client Secret",
                                    "Copy the Client Secret from your Strava API page, then select Paste." +
                                        (kept != nil ? " Leave it empty to keep the saved one." : ""),
                                    "", "", check: { text in
                                        if text.isEmpty, let kept = kept { return kept }
                                        return try Strava.checkSecret(text)
                                    },
                                    keys: .hex, paste: true, secret: true) { ok, secret in
            if ok, let secret = secret {
                do {
                    try Strava.setApp(clientId, secret)
                } catch {
                    self.problem = error.message
                }
            }
            self.app.screen = self
        }
    }

    /// Finished trainer rides in exports/, newest first: the phone's `spinlock --strava-upload`.
    private func chooseRide() {
        let files = (try? FileManager.default.contentsOfDirectory(
            at: app.exports, includingPropertiesForKeys: [.isRegularFileKey, .contentModificationDateKey])) ?? []
        func modified(_ url: URL) -> Date {
            (try? url.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate ?? .distantPast
        }
        let rides = files.filter { f in
            let name = f.lastPathComponent
            let regular = (try? f.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile ?? false
            return regular && name.hasPrefix("ride-") && name.hasSuffix(".gpx") &&
                !FileManager.default.fileExists(atPath: f.deletingLastPathComponent()
                    .appendingPathComponent(String(name.dropLast(".gpx".count)) + Journal.SUFFIX).path)
        }.sorted { modified($0) > modified($1) }
        if rides.isEmpty {
            problem = "No finished trainer rides in \(app.exports.path) yet."
            return
        }
        app.screen = Choose<URL>(app, "Upload a finished ride", rides.map { ($0.lastPathComponent, $0) }, "STRAVA") { gpx in
            if let gpx = gpx {
                Upload(self.app, gpx: gpx) { self.app.screen = self }.start()
            } else {
                self.app.screen = self
            }
        }
    }
}

/**
 * Approves Spinlock on Strava (`gui.strava_connect`). On iOS the approval happens in an
 * ASWebAuthenticationSession sheet that returns Strava's redirect to `spinlock://localhost/strava`,
 * so there is no local listener and no pasted address. Closing the sheet goes back to Settings > Strava.
 */
final class StravaConnect: Screen {
    private let app: App
    private let login: Strava.Login
    private let done: (_ problem: String) -> Void
    private var problem = ""
    private var signingIn = false

    init(_ app: App, _ login: Strava.Login, done: @escaping (_ problem: String) -> Void) {
        self.app = app
        self.login = login
        self.done = done
        signIn()
    }

    /// Opens Strava's approval page in the sign-in sheet; its redirect comes back to [finish].
    private func signIn() {
        guard !signingIn else { return }
        guard let url = URL(string: login.url) else {
            problem = "No browser opened. Open this address on any device: \(login.url)"
            return
        }
        signingIn = true
        problem = ""
        app.host.signIn(url, callbackScheme: Strava.CALLBACK_SCHEME) { [weak self] result in
            guard let self = self else { return }
            self.signingIn = false
            guard self.app.screen === self else { return }
            switch result {
            case .success(let redirect):
                self.finish(redirect.absoluteString)
            case .failure(let e):
                if let e = e as? ASWebAuthenticationSessionError, e.code == .canceledLogin {
                    self.done("")
                } else {
                    self.problem = e.message
                }
            }
        }
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header("")
        p.text("Connect Strava", 32, 170, 49, Page.ORANGE)
        p.textBlock(problem.isEmpty
            ? "Approve Spinlock in Strava's sign-in window. Keep the box for uploading activities ticked."
            : problem, 33, 230)
        p.button("cancel", 24, 532, 120, 44, "Back")
        p.button("open", 156, 532, 200, 44, "Open sign-in")
    }

    func action(_ name: String) {
        switch name {
        case "cancel", "escape":
            done("")
        case "open":
            signIn()
        default:
            break
        }
    }

    private func finish(_ answer: String) {
        let login = self.login
        app.screen = Waiting<[String: Any]>(app, "Connecting", "Collecting the Strava sign-in.",
                                            App.work { try login.finish(answer) },
                                            failed: { e in self.done(e.message) }) { _ in self.done("") }
    }
}

/**
 * Sends a finished ride to Strava and shows where it went (`gui.upload`). The GPX stays in
 * exports/ either way; Back stops waiting.
 */
final class Upload {
    private let app: App
    private let gpx: URL
    private let then: () -> Void

    init(_ app: App, gpx: URL, then: @escaping () -> Void) {
        self.app = app
        self.gpx = gpx
        self.then = then
    }

    func start() {
        let stop = AtomicFlag(false)
        let gpx = self.gpx
        app.screen = Waiting<String>(app, "Uploading to Strava", "Saved \(gpx.path). Back stops waiting.",
            App.work { try Strava.upload(gpx, stop: stop) },
            cancel: {
                stop.set(true)  // the worker stops polling instead of holding a thread
                self.then()
            },
            failed: { e in
                stop.set(true)
                let url = (e as? StravaError)?.url
                var detail = "\(e.message) The ride is saved in \(gpx.path)."
                if url == nil { detail += " Retry now, or later from Settings > Strava > Upload a finished ride." }
                self.app.screen = Notice(self.app, url != nil ? "Already on Strava" : "Strava upload failed", detail, "Close",
                    extra: url != nil ? "View on Strava" : "Retry",
                    onExtra: {
                        if let url = url { _ = self.app.host.openUrl(url) } else { self.start() }
                    }, done: self.then)
            }) { url in
            self.app.screen = Notice(self.app, "On Strava", "\(url)    The GPX stays in \(gpx.path).", "Close",
                extra: "View on Strava", onExtra: { _ = self.app.host.openUrl(url) }, done: self.then)
        }
    }
}
