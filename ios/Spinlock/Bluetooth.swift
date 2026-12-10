import CoreBluetooth
import Foundation

/**
 * Bluetooth work runs on one app-wide queue, so GATT operations never overlap and a trainer
 * still shutting down finishes before the next one connects. The render thread never waits on it.
 */
enum Bluetooth {
    private static let worker = DispatchQueue(label: "spinlock-bluetooth")

    static func submit<T>(_ task: @escaping () throws -> T) -> Future<T> { Future<T>.run(on: worker, task) }

    /// True until the rider has allowed Spinlock to use Bluetooth.
    static func missing() -> Bool { CBManager.authorization != .allowedAlways }

    /// Creates the central manager, which shows the iOS Bluetooth prompt the first time.
    /// [done] runs on the main queue once the rider has answered (at once if they already had).
    static func ask(_ done: @escaping () -> Void) {
        let c = Central.shared
        c.queue.async {
            c.start()
            if CBManager.authorization != .notDetermined {
                DispatchQueue.main.async(execute: done)
            } else {
                c.askers.append(done)
            }
        }
    }

    /// Waits for the central manager to power on; throws a message for the rider if it cannot.
    private static func ready() throws {
        let c = Central.shared
        let f = Future<Void>()
        c.queue.async {
            c.start()
            c.waiters.append(f)
            c.settle()
        }
        guard let result = outcome(f, Double(Ftms.IO_TIMEOUT_MS) / 1000) else {
            throw TrainerError("Bluetooth did not start. Check that it is on and that Spinlock may use it.")
        }
        try result.get()
    }

    /// Lists advertising devices for [Ftms.SCAN_MS], trainers and straps first (`bluetooth.scan_devices`).
    static func scan() throws -> [Device] {
        try discover([]).map { $0.0 }.sorted { a, b in
            if a.roles.isEmpty != b.roles.isEmpty { return !a.roles.isEmpty }
            let an = a.name.lowercased(), bn = b.name.lowercased()
            if an != bn { return an < bn }
            return a.address < b.address
        }
    }

    /**
     * Scans until every address in [wanted] has advertised, or for the full scan time.
     * Peripherals iOS already knows by identifier count as seen without scanning.
     * Returns what it saw with each CoreBluetooth peripheral.
     */
    static func discover(_ wanted: Set<String>) throws -> [(Device, CBPeripheral)] {
        try ready()
        let c = Central.shared
        let seen = Seen()
        let lowered = Set(wanted.map { $0.lowercased() })
        let complete: () -> Bool = {
            !lowered.isEmpty && lowered.isSubset(of: Set(seen.order.map { $0.lowercased() }))
        }
        let ids = wanted.compactMap { UUID(uuidString: $0) }
        if !ids.isEmpty {
            let known = c.queue.sync { c.manager.retrievePeripherals(withIdentifiers: ids) }
            for p in known { seen.add(p, [:]) }
        }
        if !complete() {
            let done = Future<Void>()
            c.queue.sync {
                c.scanDone = done
                c.scanner = { p, advertisement in
                    seen.add(p, advertisement)
                    if complete() { done.complete(.success(())) }
                }
                c.manager.scanForPeripherals(withServices: nil, options: nil)
            }
            // nil is the normal end of a scan: the full scan time passed.
            let result = outcome(done, Double(Ftms.SCAN_MS) / 1000)
            c.queue.sync {
                c.manager.stopScan()
                c.scanner = nil
                c.scanDone = nil
            }
            if case .failure(let e)? = result {
                throw e as? TrainerError ?? TrainerError("Bluetooth scan failed: \(e.message)")
            }
        }
        let trainer = uuidKey(Ftms.SERVICE), heartRate = uuidKey(Ftms.HEART_RATE)
        return seen.order.compactMap { address -> (Device, CBPeripheral)? in
            guard let entry = seen.entries[address] else { return nil }
            var roles: [String] = []
            if entry.services.contains(trainer) { roles.append("trainer") }
            if entry.services.contains(heartRate) { roles.append("heart-rate") }
            let name = entry.name.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
            return (Device(name: name ?? address, address: address, roles: roles), entry.peripheral)
        }
    }

    /// The device with this address, else this exact name (`bluetooth._select`).
    static func select(_ devices: [(Device, CBPeripheral)], _ selector: String) throws -> CBPeripheral {
        var matches = devices.filter { $0.0.address.caseInsensitiveCompare(selector) == .orderedSame }
        if matches.isEmpty { matches = devices.filter { $0.0.name.caseInsensitiveCompare(selector) == .orderedSame } }
        if matches.isEmpty { throw TrainerError("Bluetooth device '\(selector)' not found; scan and check that it is awake.") }
        if matches.count > 1 { throw TrainerError("Multiple devices named '\(selector)'; select an address from the scan.") }
        return matches[0].1
    }
}

/// What one scan has seen, by address; touched on the central queue while scanning, then by the scan's caller.
private final class Seen {
    var order: [String] = []
    var entries: [String: (name: String?, services: Set<String>, peripheral: CBPeripheral)] = [:]

    func add(_ p: CBPeripheral, _ advertisement: [String: Any]) {
        let address = p.identifier.uuidString
        if entries[address] == nil { order.append(address) }
        let old = entries[address]
        let name = advertisement[CBAdvertisementDataLocalNameKey] as? String ?? old?.name ?? p.name
        var services = old?.services ?? []
        for key in [CBAdvertisementDataServiceUUIDsKey, CBAdvertisementDataOverflowServiceUUIDsKey] {
            for uuid in advertisement[key] as? [CBUUID] ?? [] { services.insert(uuidKey(uuid.uuidString)) }
        }
        entries[address] = (name, services, p)
    }
}

/// A UUID as lowercase 128-bit text, so CoreBluetooth's short "2AD2" matches the full form.
private func uuidKey(_ text: String) -> String {
    let t = text.lowercased()
    switch t.count {
    case 4: return "0000\(t)-0000-1000-8000-00805f9b34fb"
    case 8: return "\(t)-0000-1000-8000-00805f9b34fb"
    default: return t
    }
}

/// The future's result, or nil when [seconds] pass first (the future is then closed, so a late reply is ignored).
private func outcome<T>(_ future: Future<T>, _ seconds: Double) -> Result<T, Error>? {
    do {
        return .success(try future.get(timeout: seconds))
    } catch {
        if future.complete(.failure(error)) { return nil }
        return Result { try future.get() }
    }
}

/**
 * The one CBCentralManager. Its delegate callbacks, and every call into CoreBluetooth, run on
 * [queue], which never blocks; the Bluetooth work queue waits on it instead. Peripheral callbacks
 * go to the [Link] attached for that peripheral's identifier.
 */
private final class Central: NSObject, CBCentralManagerDelegate, CBPeripheralDelegate {
    static let shared = Central()

    let queue = DispatchQueue(label: "spinlock-bluetooth-central")
    // Everything below is touched only on [queue].
    private(set) var manager: CBCentralManager!
    var waiters: [Future<Void>] = []
    var askers: [() -> Void] = []
    var scanner: ((CBPeripheral, [String: Any]) -> Void)?
    var scanDone: Future<Void>?
    private var links: [UUID: Link] = [:]

    private override init() { super.init() }

    func start() {
        if manager == nil { manager = CBCentralManager(delegate: self, queue: queue) }
    }

    func attach(_ link: Link) {
        links[link.device.identifier] = link
        link.device.delegate = self
    }

    func detach(_ link: Link) {
        if links[link.device.identifier] === link { links[link.device.identifier] = nil }
    }

    /// Answers the power-on waiters once the state is settled; Bluetooth going away drops every link.
    func settle() {
        guard let manager = manager else { return }
        let problem: TrainerError?
        switch manager.state {
        case .poweredOn: problem = nil
        case .poweredOff: problem = TrainerError("Bluetooth is off. Turn it on and scan again.")
        case .unauthorized:
            problem = TrainerError("Spinlock may not use Bluetooth. Allow Bluetooth for Spinlock in Settings > Spinlock > Bluetooth.")
        case .unsupported: problem = TrainerError("This phone has no Bluetooth.")
        default: return  // unknown or resetting: wait for the next update
        }
        let ready = waiters
        waiters = []
        for f in ready {
            if let problem = problem { f.complete(.failure(problem)) } else { f.complete(.success(())) }
        }
        if let problem = problem {
            scanDone?.complete(.failure(problem))
            for link in links.values { link.didDisconnect() }
        }
    }

    // MARK: CBCentralManagerDelegate

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        settle()
        if CBManager.authorization != .notDetermined && !askers.isEmpty {
            let done = askers
            askers = []
            DispatchQueue.main.async { done.forEach { $0() } }
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        scanner?(peripheral, advertisementData)
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        links[peripheral.identifier]?.didConnect()
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral, error: Error?) {
        links[peripheral.identifier]?.didFailToConnect(error)
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: Error?) {
        links[peripheral.identifier]?.didDisconnect()
    }

    // MARK: CBPeripheralDelegate

    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        links[peripheral.identifier]?.didDiscoverServices(error)
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        links[peripheral.identifier]?.didDiscoverCharacteristics(error)
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic, error: Error?) {
        links[peripheral.identifier]?.didUpdateValue(characteristic, error)
    }

    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: Error?) {
        links[peripheral.identifier]?.finish(error)
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateNotificationStateFor characteristic: CBCharacteristic,
                    error: Error?) {
        links[peripheral.identifier]?.finish(error)
    }
}

/// A value shared between the Bluetooth queues and the render thread (Kotlin's @Volatile).
@propertyWrapper
final class Synced<Value> {
    private let lock = NSLock()
    private var value: Value
    init(wrappedValue: Value) { value = wrappedValue }
    var wrappedValue: Value {
        get { lock.lock(); defer { lock.unlock() }; return value }
        set { lock.lock(); value = newValue; lock.unlock() }
    }
}

/**
 * One GATT connection. Each operation starts one CoreBluetooth request and blocks the Bluetooth
 * queue until its callback, or [Ftms.IO_TIMEOUT_MS]. Notifications go to [onNotify] on the central
 * queue, with the characteristic's UUID as lowercase 128-bit text.
 */
final class Link {
    let device: CBPeripheral
    private let onNotify: (String, [UInt8]) -> Void
    private let onDisconnect: () -> Void
    private let lock = NSLock()
    private var isConnected = false
    private var attached = false            // Android's `gatt != null`
    private var pending: Future<Any?>?
    private var pendingRead: CBCharacteristic?
    private var disconnecting = false
    private var undiscovered = 0            // services still discovering characteristics (central queue only)

    init(_ device: CBPeripheral, onNotify: @escaping (String, [UInt8]) -> Void, onDisconnect: @escaping () -> Void) {
        self.device = device
        self.onNotify = onNotify
        self.onDisconnect = onDisconnect
    }

    private func locked<R>(_ body: () throws -> R) rethrows -> R {
        lock.lock()
        defer { lock.unlock() }
        return try body()
    }

    var connected: Bool { locked { isConnected } }

    // MARK: callbacks, on the central queue

    func finish(_ error: Error?, _ value: Any? = nil) {
        guard let op = locked({ pending }) else { return }
        if let error = error {
            op.complete(.failure(TrainerError(error.localizedDescription)))
        } else {
            op.complete(.success(value))
        }
    }

    func didConnect() {
        let op: Future<Any?>? = locked {
            isConnected = true
            return pending
        }
        op?.complete(.success(nil))
    }

    func didFailToConnect(_ error: Error?) {
        let (op, closing): (Future<Any?>?, Bool) = locked { (pending, disconnecting) }
        if closing {
            op?.complete(.success(nil))
            return
        }
        op?.complete(.failure(TrainerError("could not connect (\(error?.localizedDescription ?? "no reason given"))")))
    }

    func didDisconnect() {
        let (was, op, closing): (Bool, Future<Any?>?, Bool) = locked {
            let was = isConnected
            isConnected = false
            return (was, pending, disconnecting)
        }
        if closing {
            op?.complete(.success(nil))
            return
        }
        if !was { return }  // a cancelled connection attempt, or already dropped
        op?.complete(.failure(TrainerError("the connection dropped")))
        onDisconnect()
    }

    func didDiscoverServices(_ error: Error?) {
        if error != nil {
            finish(error)
            return
        }
        let services = device.services ?? []
        undiscovered = services.count
        if services.isEmpty { finish(nil) }
        for service in services { device.discoverCharacteristics(nil, for: service) }
    }

    func didDiscoverCharacteristics(_ error: Error?) {
        if error != nil {
            undiscovered = 0
            finish(error)
            return
        }
        if undiscovered <= 0 { return }
        undiscovered -= 1
        if undiscovered == 0 { finish(nil) }
    }

    func didUpdateValue(_ c: CBCharacteristic, _ error: Error?) {
        let reading = locked { pendingRead === c }
        if reading {
            finish(error, [UInt8](c.value ?? Data()))
        } else if error == nil, let value = c.value {
            onNotify(uuidKey(c.uuid.uuidString), [UInt8](value))
        }
    }

    // MARK: operations, on the Bluetooth queue

    /// Runs one GATT request: [start] runs on the central queue and its callback answers.
    private func op(_ label: String, reading: CBCharacteristic? = nil, _ start: (CBCentralManager) -> Void) throws -> Any? {
        let future = Future<Any?>()
        locked {
            pending = future
            pendingRead = reading
        }
        defer {
            locked {
                pending = nil
                pendingRead = nil
            }
        }
        let c = Central.shared
        c.queue.sync { start(c.manager) }
        guard let result = outcome(future, Double(Ftms.IO_TIMEOUT_MS) / 1000) else {
            throw TrainerError("\(label) failed: no reply in \(Ftms.IO_TIMEOUT_MS / 1000) s")
        }
        switch result {
        case .success(let value): return value
        case .failure(let e): throw TrainerError("\(label) failed: \(e.message)")
        }
    }

    func connect(_ label: String) throws {
        // A first LE connection sometimes fails; one retry clears most of them.
        for attempt in 1...2 {
            do {
                locked { attached = true }
                _ = try op(label) { manager in
                    Central.shared.attach(self)
                    manager.connect(device, options: nil)
                }
                if !connected { throw TrainerError("\(label) failed: the device did not connect") }
                _ = try op("Service discovery") { _ in device.discoverServices(nil) }
                return
            } catch {
                try? close()
                if attempt == 2 { throw error }
            }
        }
    }

    private func requireAttached() throws {
        if !locked({ attached }) { throw TrainerError("Bluetooth device not connected") }
    }

    func characteristic(_ uuid: String) -> CBCharacteristic? {
        if !locked({ attached }) { return nil }
        let key = uuidKey(uuid)
        return Central.shared.queue.sync {
            (device.services ?? []).flatMap { $0.characteristics ?? [] }.first { uuidKey($0.uuid.uuidString) == key }
        }
    }

    func has(_ uuid: String) -> Bool { characteristic(uuid) != nil }

    func read(_ uuid: String, _ label: String) throws -> [UInt8] {
        guard let c = characteristic(uuid) else { throw TrainerError("\(label) failed: characteristic missing") }
        try requireAttached()
        let value = try op(label, reading: c) { _ in device.readValue(for: c) }
        return value as? [UInt8] ?? []
    }

    func write(_ uuid: String, _ value: [UInt8], _ label: String) throws {
        guard let c = characteristic(uuid) else { throw TrainerError("\(label) failed: characteristic missing") }
        try requireAttached()
        _ = try op(label) { _ in device.writeValue(Data(value), for: c, type: .withResponse) }
    }

    /// Turns on notifications, or indications for a characteristic that only indicates (CoreBluetooth picks).
    func subscribe(_ uuid: String, _ label: String) throws {
        guard let c = characteristic(uuid) else { throw TrainerError("\(label) failed: characteristic missing") }
        try requireAttached()
        if !c.properties.contains(.notify) && !c.properties.contains(.indicate) {
            throw TrainerError("\(label) failed: no notification descriptor")
        }
        _ = try op(label) { _ in device.setNotifyValue(true, for: c) }
    }

    /// Disconnects, waiting a moment for the device to confirm, and releases the connection.
    func close() throws {
        if !locked({ attached }) { return }
        locked { disconnecting = true }
        defer {
            locked {
                disconnecting = false
                isConnected = false
                attached = false
            }
            let c = Central.shared
            c.queue.sync { c.detach(self) }
        }
        if connected {
            _ = try op("Bluetooth disconnect") { manager in manager.cancelPeripheralConnection(device) }
        } else {
            // Cancels a connection attempt still pending; iOS would otherwise keep trying.
            let c = Central.shared
            c.queue.sync { c.manager.cancelPeripheralConnection(device) }
        }
    }
}

/**
 * An FTMS trainer and an optional heart-rate strap (`bluetooth.Trainer`). [open], the control
 * calls and [close] block, so they run on [Bluetooth]'s queue; [telemetry] is safe anywhere.
 */
final class Trainer {
    private struct Reading {
        let value: Double?
        let time: Int64
    }

    let selector: String
    let hrSelector: String?
    @Synced private var client: Link? = nil
    @Synced private var hrClient: Link? = nil
    @Synced private var samples: [String: Reading] = [:]
    @Synced private var reply: (Int, Future<Int>)? = nil
    @Synced private var ownsControl = false
    @Synced private var running = false
    @Synced private var mode: String? = nil
    @Synced private var powerRange: [Int]? = nil
    @Synced private(set) var name: String
    @Synced private(set) var canSimulate = false
    @Synced private(set) var controlIssue: String? = nil
    @Synced private(set) var controlLost = false

    init(_ selector: String, _ hrSelector: String?) {
        self.selector = selector
        self.hrSelector = hrSelector
        self.name = selector
    }

    var connected: Bool { client?.connected == true }
    var canErg: Bool { powerRange != nil }
    private var heartRateConnected: Bool { hrClient?.connected == true }

    /// Power W, cadence rpm and heart rate bpm, each nil when missing or older than five seconds.
    func telemetry() -> (power: Double?, cadence: Double?, hr: Double?) {
        let now = nanoTime()
        let samples = self.samples
        func fresh(_ key: String) -> Double? {
            guard let r = samples[key] else { return nil }
            return now - r.time <= Int64(Ftms.STALE_MS) * 1_000_000 ? r.value : nil
        }
        let live = connected
        let power = live ? fresh("power") : nil
        let cadence = live ? fresh("cadence") : nil
        var hr = live ? fresh("hr") : nil
        if hrSelector != nil { hr = heartRateConnected ? fresh("strap") : nil }
        return (power, cadence, hr)
    }

    private func notified(_ uuid: String, _ data: [UInt8]) {
        let now = nanoTime()
        switch uuid {
        case uuidKey(Ftms.BIKE_DATA):
            if let fields = try? Ftms.parseBikeData(data) {
                var s = samples
                for (key, value) in fields { s[key] = Reading(value: value, time: now) }
                samples = s
            }
        // A chosen strap's readings, even from the trainer itself, replace the trainer's own heart rate.
        case uuidKey(Ftms.HR_DATA):
            do {
                let bpm = try Ftms.parseHeartRate(data)
                samples[hrSelector != nil ? "strap" : "hr"] = Reading(value: bpm.map { Double($0) }, time: now)
            } catch {}
        case uuidKey(Ftms.CONTROL):
            if let waiting = reply, data.count >= 3, Int(data[0]) == Int(Ftms.OP_RESPONSE), Int(data[1]) == waiting.0 {
                waiting.1.complete(.success(Int(data[2])))
            }
        case uuidKey(Ftms.STATUS):
            if !data.isEmpty && Int(data[0]) == Int(Ftms.STATUS_CONTROL_LOST) {
                controlLost = true
                ownsControl = false
                running = false
                let issue = "Trainer control permission lost."
                controlIssue = issue
                reply?.1.complete(.failure(TrainerError(issue)))
            }
        default:
            break
        }
    }

    private func disconnected() {
        if ownsControl && mode != nil { controlLost = true }
        ownsControl = false
        running = false
        reply?.1.complete(.failure(TrainerError("Trainer disconnected during control operation.")))
    }

    private func link(_ device: CBPeripheral, onDisconnect: @escaping () -> Void) -> Link {
        Link(device, onNotify: { [weak self] uuid, data in self?.notified(uuid, data) }, onDisconnect: onDisconnect)
    }

    /// Finds and connects the trainer and strap, subscribes to their data and checks for control.
    func open() throws {
        let devices = try Bluetooth.discover(Set([selector, hrSelector].compactMap { $0 }))
        let device = try Bluetooth.select(devices, selector)
        let strap = try hrSelector.map { try Bluetooth.select(devices, $0) }
        name = devices.first(where: { $0.1 === device })?.0.name ?? selector
        do {
            let trainer = link(device, onDisconnect: { [weak self] in self?.disconnected() })
            client = trainer
            try trainer.connect("Trainer connection")
            if !trainer.has(Ftms.BIKE_DATA) { throw TrainerError("Selected trainer does not expose FTMS Indoor Bike Data.") }
            try trainer.subscribe(Ftms.BIKE_DATA, "Indoor bike subscription")
            setupControl(trainer)
            if let strap = strap {
                let hrLink: Link
                if strap.identifier == device.identifier {
                    hrLink = trainer
                } else {
                    hrLink = link(strap, onDisconnect: {})
                    hrClient = hrLink
                    try hrLink.connect("Heart-rate connection")
                }
                hrClient = hrLink
                if !hrLink.has(Ftms.HR_DATA) { throw TrainerError("Selected device does not expose Heart Rate Measurement.") }
                try hrLink.subscribe(Ftms.HR_DATA, "Heart-rate subscription")
            } else if trainer.has(Ftms.HR_DATA) {
                hrClient = trainer
                try trainer.subscribe(Ftms.HR_DATA, "Integrated heart-rate subscription")
            }
        } catch {
            _ = close()
            throw error as? TrainerError ?? TrainerError(error.message)
        }
    }

    private func setupControl(_ trainer: Link) {
        if !trainer.has(Ftms.FEATURE) || !trainer.has(Ftms.CONTROL) {
            controlIssue = "FTMS control not available; telemetry only."
            return
        }
        do {
            let target = try Ftms.targetFeatures(trainer.read(Ftms.FEATURE, "Read FTMS features"))
            if Ftms.canErg(target) {
                do {
                    powerRange = try Ftms.powerRange(trainer.read(Ftms.POWER_RANGE, "Read power range"))
                } catch {
                    controlIssue = "ERG unavailable: \(error.message)"
                }
            }
            canSimulate = Ftms.canSimulate(target)
            if canErg || canSimulate {
                try trainer.subscribe(Ftms.CONTROL, "Control point subscription")
                if trainer.has(Ftms.STATUS) { try trainer.subscribe(Ftms.STATUS, "Fitness machine status subscription") }
            } else if controlIssue == nil {
                controlIssue = "Trainer advertises neither ERG nor simulation control."
            }
        } catch {
            controlIssue = "FTMS control unavailable: \(error.message)"
            powerRange = nil
            canSimulate = false
        }
    }

    private func command(_ data: [UInt8]) throws {
        guard let link = client, link.connected else { throw TrainerError("Trainer disconnected.") }
        let opcode = Int(data[0])
        let future = Future<Int>()
        reply = (opcode, future)
        defer { reply = nil }
        let label = fmt("0x%02lx", opcode)
        try link.write(Ftms.CONTROL, data, "FTMS write \(label)")
        guard let answer = outcome(future, Double(Ftms.IO_TIMEOUT_MS) / 1000) else {
            throw TrainerError("FTMS operation \(label): no confirmation")
        }
        let result: Int
        switch answer {
        case .success(let code): result = code
        case .failure(let e): throw e as? TrainerError ?? TrainerError("FTMS operation \(label): \(e.message)")
        }
        if result != 1 {
            if result == 5 {
                if ownsControl && mode != nil { controlLost = true }
                ownsControl = false
            }
            throw TrainerError("FTMS operation \(label): \(Ftms.ERRORS[result] ?? "code \(result)")")
        }
    }

    private func setTarget(_ data: [UInt8], _ newMode: String) throws {
        if controlLost { throw TrainerError("Trainer control permission lost.") }
        if !ownsControl {
            try command(Ftms.REQUEST_CONTROL)
            if controlLost { throw TrainerError("Trainer control permission lost.") }
            ownsControl = true
        }
        // Set the target before starting, so a trainer cannot start at an old target.
        mode = newMode
        try command(data)
        if !running { try resume() }
    }

    /// The nearest advertised power step for [watts]; throws if out of range or ERG is unsupported.
    func supportedPower(_ watts: Double) throws -> Int {
        guard let range = powerRange else { throw TrainerError(controlIssue ?? "Trainer does not support ERG.") }
        return try Ftms.supportedPower(range, watts)
    }

    func setPower(_ watts: Int) throws {
        let target = try supportedPower(Double(watts))
        if target != watts, let range = powerRange {
            throw TrainerError("Target power must use \(range[2]) W increments from \(range[0]) W.")
        }
        try setTarget(Ftms.setPower(target), "erg")
    }

    func setGrade(_ fraction: Double) throws {
        if !canSimulate { throw TrainerError(controlIssue ?? "Trainer does not support simulation control.") }
        try setTarget(Ftms.setGrade(fraction), "sim")
    }

    func pause() throws {
        if mode != nil && !connected { throw TrainerError("Trainer disconnected.") }
        if mode != nil && !ownsControl { throw TrainerError(controlIssue ?? "Trainer control permission lost.") }
        if ownsControl && running {
            try command(Ftms.PAUSE)
            running = false
        }
    }

    func resume() throws {
        if mode != nil && !connected { throw TrainerError("Trainer disconnected.") }
        if mode != nil && !ownsControl { throw TrainerError(controlIssue ?? "Trainer control permission lost.") }
        if mode != nil && ownsControl && !running {
            try command(Ftms.START_RESUME)
            running = true
        }
    }

    private func releaseLoad() throws {
        var errors: [String] = []
        let neutral: [UInt8]? = try Ftms.neutral(mode, powerRange)
        for data in [neutral, Ftms.STOP] {
            guard let data = data else { continue }
            do {
                try command(data)
            } catch {
                errors.append(error.message)
            }
        }
        if !errors.isEmpty { throw TrainerError(errors.joined(separator: "; ")) }
        running = false
        mode = nil
    }

    /// Neutralises and stops active control, keeping the telemetry connection.
    func freeRide() throws {
        if mode != nil {
            if !ownsControl { throw TrainerError(controlIssue ?? "Trainer control permission lost.") }
            try releaseLoad()
        }
    }

    /// Leaves the trainer at no load and disconnects everything. Returns what could not be confirmed.
    @discardableResult
    func close() -> String? {
        var errors: [String] = []
        if connected && ownsControl {
            do {
                try releaseLoad()
            } catch {
                errors.append(error.message)
            }
        }
        var links: [Link] = []
        for link in [hrClient, client].compactMap({ $0 }) where !links.contains(where: { $0 === link }) {
            links.append(link)
        }
        for link in links {
            do {
                try link.close()
            } catch {
                errors.append(error.message)
            }
        }
        hrClient = nil
        client = nil
        ownsControl = false
        running = false
        return errors.isEmpty ? nil : "Trainer shutdown could not be fully confirmed: " + errors.joined(separator: "; ")
    }
}
