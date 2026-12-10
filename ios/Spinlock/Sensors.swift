import Foundation

/**
 * Chooses the trainer and heart-rate source (`gui.sensors`): asks for the Bluetooth permission if
 * needed, scans, then offers Demo sensors or a trainer, and a strap when one is in range.
 */
final class Sensors {
    private let app: App
    private let back: () -> Void

    init(_ app: App, _ back: @escaping () -> Void) {
        self.app = app
        self.back = back
    }

    func start() {
        if app.host.bluetoothMissing() { app.screen = AskBluetooth(app, scan, back) } else { scan() }
    }

    private func scan() {
        let app = self.app, back = self.back
        app.screen = Waiting(app, "Finding sensors", "Wake your trainer and heart-rate strap. Back cancels.",
                             Bluetooth.submit { try Bluetooth.scan() },
                             cancel: back,
                             failed: { e in app.screen = Notice(app, "Scan failed", e.message, "Continue", done: back) },
                             done: { [self] devices in chooseTrainer(devices) })
    }

    /// The name and the start of the identifier: iOS identifiers are long UUIDs.
    private func label(_ d: Device) -> String { "\(d.name.prefix(48))    \(d.address.prefix(8))" }

    private func chooseTrainer(_ devices: [Device]) {
        let trainers: [(String, String)] = [("Demo sensors", "")] +
            devices.filter { $0.roles.contains("trainer") }.map { (label($0), $0.address) }
        let detail: String?
        if trainers.count > 1 {
            detail = nil
        } else if devices.isEmpty {
            detail = "Nothing answered. Wake the trainer and check that Bluetooth is on."
        } else {
            detail = "No device here advertises the FTMS trainer service."
        }
        app.screen = Choose(app, trainers.count > 1 ? "Select a trainer" : "No FTMS trainers found", trainers,
                            "SENSORS", detail: detail, extra: "Rescan", onExtra: scan) { [self] trainer in
            guard let trainer = trainer else {
                back()
                return
            }
            if trainer.isEmpty {
                app.trainer = nil
                app.hr = nil
                app.sensorName = App.DEMO_SENSORS
                back()
            } else {
                chooseStrap(devices, trainer)
            }
        }
    }

    private func chooseStrap(_ devices: [Device], _ trainer: String) {
        let straps = devices.filter { $0.roles.contains("heart-rate") }.map { (label($0), $0.address) }
        let chosen = { [self] (hr: String?) -> Void in
            app.trainer = trainer
            app.hr = hr
            app.sensorName = devices.first(where: { $0.address == trainer })?.name ?? trainer
            back()
        }
        if straps.isEmpty {
            chosen(nil)
            return
        }
        app.screen = Choose(app, "Heart-rate source", [("Trainer heart rate", "")] + straps, "SENSORS",
                            extra: "Rescan", onExtra: scan) { [self] hr in
            if let hr = hr { chosen(hr.isEmpty ? nil : hr) } else { back() }
        }
    }
}

/// Explains and asks for the Bluetooth permission.
final class AskBluetooth: Screen {
    private let app: App
    private let granted: () -> Void
    private let back: () -> Void
    private var refused = false

    init(_ app: App, _ granted: @escaping () -> Void, _ back: @escaping () -> Void) {
        self.app = app
        self.granted = granted
        self.back = back
    }

    func draw(_ now: Int64) {
        let p = app.page
        p.header("SENSORS")
        p.text("Allow Bluetooth", 32, 170, 49, Page.ORANGE)
        p.textBlock(refused
            ? "iOS did not allow it. Open Settings > Spinlock, turn on Bluetooth, then select Allow again."
            : "Spinlock needs the Bluetooth permission to find and connect your trainer and heart-rate strap. "
                + "Spinlock does not use your location.", 33, 230)
        p.button("cancel", 33, 532, 120, 44, "Back")
        p.button("continue", 775, 532, 168, 44, "Allow", primary: true)
    }

    func action(_ name: String) {
        switch name {
        case "cancel", "escape": back()
        case "continue": if app.host.bluetoothMissing() { app.host.requestBluetooth() } else { granted() }
        case "permissions": if app.host.bluetoothMissing() { refused = true } else { granted() }
        default: break
        }
    }
}
