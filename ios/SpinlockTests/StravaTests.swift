import XCTest
@testable import Spinlock

/// Strava keys, sign-in answers, GPX names and upload bodies: the parts that need no network (`tests/test_strava.py`).
final class StravaTests: XCTestCase {
    static let SECRET = "0123456789abcdef0123456789abcdef01234567"
    static let GPX = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<gpx><trk><name>%NAME%</name><type>cycling</type><trkseg>\n" +
        "<trkpt lat=\"40.4\" lon=\"-86.9\"><ele>190.00</ele><time>2026-12-09T10:00:00.000Z</time></trkpt>\n" +
        "</trkseg></trk></gpx>\n"

    private var folder: URL!
    private var savedFile: URL?

    override func setUpWithError() throws {
        folder = FileManager.default.temporaryDirectory.appendingPathComponent("spinlock-strava-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        savedFile = Strava.file
        Strava.file = folder.appendingPathComponent(Strava.FILE)
    }

    override func tearDownWithError() throws {
        Strava.file = savedFile
        try? FileManager.default.removeItem(at: folder)
    }

    private func link(_ values: [String: Any] = [:]) throws {
        var data: [String: Any] = ["client_id": "12345", "client_secret": Self.SECRET, "access_token": "a0",
                                   "refresh_token": "r0", "expires_at": Date().timeIntervalSince1970 + 3600,
                                   "athlete": "Ada L", "login": "ada", "auto_upload": true]
        for (key, value) in values { data[key] = value }
        try Strava.save(data)
    }

    private func ride(_ name: String = "Virtual ride - Kerber Hill", stem: String = "ride-20261209-100000") throws -> URL {
        let gpx = folder.appendingPathComponent(stem + ".gpx")
        try Self.GPX.replacingOccurrences(of: "%NAME%", with: name).write(to: gpx, atomically: true, encoding: .utf8)
        return gpx
    }

    private func assertRefused(_ words: String, file: StaticString = #filePath, line: UInt = #line, _ body: () throws -> Any?) {
        XCTAssertThrowsError(try body(), file: file, line: line) { error in
            XCTAssertTrue(error is StravaError, "\(error)", file: file, line: line)
            XCTAssertTrue(error.message.contains(words), "\(error.message) lacks \(words)", file: file, line: line)
        }
    }

    // MARK: keys

    func testClientIdIsDigits() throws {
        XCTAssertEqual(try Strava.checkClientId(" 12345 \n"), "12345")
        for bad in ["", "   ", "12a45", "12 45", "-1", "１２３"] {
            assertRefused("Client ID is the number") { try Strava.checkClientId(bad) }
        }
    }

    func testSecretIsLongHexAndLowercased() throws {
        XCTAssertEqual(try Strava.checkSecret("  " + Self.SECRET.uppercased() + " "), Self.SECRET)
        XCTAssertEqual(try Strava.checkSecret("0123456789abcdef0123"), "0123456789abcdef0123")  // 20 is enough
        for bad in ["", "0123456789abcdef012", "0123456789abcdef0123456789abcdefg", "0123456789 abcdef0123456789"] {
            assertRefused("Client Secret is a long string") { try Strava.checkSecret(bad) }
        }
    }

    // MARK: strava.json

    func testSaveAndLoadRoundTrip() throws {
        XCTAssertTrue(try Strava.load().isEmpty)  // no file yet
        try link(["expires_at": 4_000_000_000])
        let data = try Strava.load()
        XCTAssertEqual(Strava.optString(data, "client_id"), "12345")
        XCTAssertEqual(Strava.optString(data, "refresh_token"), "r0")
        XCTAssertEqual(Strava.optLong(data, "expires_at"), 4_000_000_000)
        XCTAssertTrue(Strava.autoUpload(data))
        XCTAssertTrue(Strava.linked(data))
        XCTAssertTrue(try String(contentsOf: Strava.file, encoding: .utf8).hasSuffix("}\n"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: Strava.file.path + ".tmp"))

        let changed = try Strava.change("auto_upload", false)
        XCTAssertFalse(Strava.autoUpload(changed))
        XCTAssertFalse(Strava.autoUpload(try Strava.load()))

        Strava.forget()
        XCTAssertFalse(FileManager.default.fileExists(atPath: Strava.file.path))
        XCTAssertTrue(try Strava.load().isEmpty)
    }

    func testUnreadableFileSaysSo() throws {
        try "{broken".write(to: Strava.file, atomically: true, encoding: .utf8)
        assertRefused("Set up Strava again") { try Strava.load() }
        try "[1, 2]".write(to: Strava.file, atomically: true, encoding: .utf8)
        assertRefused("Cannot read") { try Strava.load() }
    }

    func testEnteringKeysRepairsAnUnreadableFile() throws {
        try "{broken".write(to: Strava.file, atomically: true, encoding: .utf8)
        try Strava.setApp("12345", Self.SECRET)
        XCTAssertEqual(Strava.optString(try Strava.load(), "client_id"), "12345")
    }

    func testNewKeysDropTheOldLink() throws {
        try link(["auto_upload": false])
        try Strava.setApp("12345", Self.SECRET.uppercased())  // the same keys keep the link
        XCTAssertTrue(Strava.linked(try Strava.load()))
        let data = try Strava.setApp("67890", Self.SECRET)
        XCTAssertFalse(Strava.linked(data))
        XCTAssertNil(data["athlete"])
        XCTAssertFalse(Strava.autoUpload(data))  // the rider's choice survives new keys
        XCTAssertEqual(Strava.optString(try Strava.load(), "client_id"), "67890")
    }

    func testWantsUpload() throws {
        XCTAssertFalse(Strava.wantsUpload(demo: false))  // nothing set up
        try Strava.setApp("12345", Self.SECRET)
        XCTAssertFalse(Strava.wantsUpload(demo: false))  // keys but no link
        try link()
        XCTAssertTrue(Strava.wantsUpload(demo: false))
        XCTAssertFalse(Strava.wantsUpload(demo: true))  // demo rides never upload
        try Strava.change("auto_upload", false)
        XCTAssertFalse(Strava.wantsUpload(demo: false))
        try "{broken".write(to: Strava.file, atomically: true, encoding: .utf8)
        XCTAssertTrue(Strava.wantsUpload(demo: false))  // the upload then explains the broken file
        XCTAssertFalse(Strava.wantsUpload(demo: true))
    }

    // MARK: sign-in answers

    func testQueryReadsAddressesAndBareQueries() {
        XCTAssertEqual(Strava.query(" spinlock://localhost/strava?state=s1&code=a%2Bb&scope=read,activity:write&code=late "),
                       ["state": "s1", "code": "a+b", "scope": "read,activity:write"])
        XCTAssertEqual(Strava.query("code=x+y&bad=%zz&plain"), ["code": "x y"])
        XCTAssertEqual(Strava.query("spinlock://localhost/strava"), [:])
    }

    func testLoginNeedsKeys() {
        assertRefused("Client ID and Client Secret first") { try Strava.Login(["client_id": "12345"]) }
    }

    func testLoginAddressAndAnswers() throws {
        let login = try Strava.Login(["client_id": "12345", "client_secret": Self.SECRET])
        XCTAssertTrue(login.url.hasPrefix("https://www.strava.com/oauth/authorize?client_id=12345&"))
        XCTAssertTrue(login.url.contains("redirect_uri=spinlock%3A%2F%2Flocalhost%2Fstrava"))
        XCTAssertTrue(login.url.contains("response_type=code&approval_prompt=auto&scope=read%2Cactivity%3Awrite"))
        XCTAssertTrue(login.url.hasSuffix("&state=" + login.state))
        XCTAssertGreaterThanOrEqual(login.state.count, 20)
        XCTAssertNotEqual(login.state, try Strava.Login(["client_id": "1", "client_secret": Self.SECRET]).state)

        let base = "spinlock://localhost/strava?state=\(login.state)"
        XCTAssertEqual(try login.code(base + "&code=abc&scope=read,activity:write"), "abc")
        XCTAssertEqual(try login.code(base + "&code=abc"), "abc")  // no scope listed: the token reply decides
        assertRefused("not granted") { try login.code(base + "&error=access_denied") }
        assertRefused("older Connect attempt") { try login.code("spinlock://localhost/strava?state=old&code=abc") }
        assertRefused("permission to upload rides") { try login.code(base + "&code=abc&scope=read") }
        assertRefused("It contains code=") { try login.code(base) }
    }

    // MARK: GPX and upload bodies

    func testRideNameIsTheTrackName() throws {
        XCTAssertEqual(try Strava.rideName(try ride()), "Virtual ride - Kerber Hill")
        XCTAssertEqual(try Strava.rideName(try ride("Virtual ride - A &amp; B &lt;3&gt;", stem: "escaped")),
                       "Virtual ride - A & B <3>")
        let mixed = folder.appendingPathComponent("mixed.gpx")
        try ("<?xml version=\"1.0\"?><gpx><metadata><name>Virtual ride - edited</name></metadata>" +
             "<trk><name>Demo - Kerber Hill</name><trkseg/></trk></gpx>").write(to: mixed, atomically: true, encoding: .utf8)
        XCTAssertEqual(try Strava.rideName(mixed), "Demo - Kerber Hill")
        let stranger = folder.appendingPathComponent("stranger.gpx")
        try "<?xml version=\"1.0\"?><gpx><trk><trkseg/></trk></gpx>".write(to: stranger, atomically: true, encoding: .utf8)
        XCTAssertNil(try Strava.rideName(stranger))
        let late = folder.appendingPathComponent("late.gpx")
        try "<gpx><trk><trkseg><trkpt lat=\"1\" lon=\"2\"/></trkseg><trk><name>Virtual ride - X</name></trk></gpx>"
            .write(to: late, atomically: true, encoding: .utf8)
        XCTAssertNil(try Strava.rideName(late))  // only the head before the first point counts
    }

    func testUnfinishedUnknownAndDemoRidesNeverUpload() throws {
        try link()
        let stop = AtomicFlag(false)
        let saved = try ride(stem: "saved")
        try Data().write(to: folder.appendingPathComponent("saved" + Journal.SUFFIX))
        assertRefused("Finish it first") { try Strava.upload(saved, stop: stop) }
        let stranger = folder.appendingPathComponent("stranger.gpx")
        try "<?xml version=\"1.0\"?><gpx><trk><trkseg/></trk></gpx>".write(to: stranger, atomically: true, encoding: .utf8)
        assertRefused("not a ride Spinlock recorded") { try Strava.upload(stranger, stop: stop) }
        let demo = try ride("Demo - Kerber Hill", stem: "demo")
        assertRefused("Demo rides") { try Strava.upload(demo, stop: stop) }
    }

    func testUploadNeedsALink() throws {
        try Strava.setApp("12345", Self.SECRET)
        let gpx = try ride()
        assertRefused("Strava is not connected") { try Strava.upload(gpx, stop: AtomicFlag(false)) }
    }

    func testMultipartLayout() throws {
        let content = Data([0x1F, 0x8B, 0x00, 0xFF])
        let (body, kind) = Strava.multipart([("data_type", "gpx.gz"), ("name", "Kerber Hill")],
                                            filename: "ride\"1\".gpx.gz", content: content)
        XCTAssertTrue(kind.hasPrefix("multipart/form-data; boundary=spinlock-"))
        let boundary = String(kind.dropFirst("multipart/form-data; boundary=".count))
        XCTAssertEqual(boundary.count, "spinlock-".count + 32)
        var expected = Data(("--\(boundary)\r\nContent-Disposition: form-data; name=\"data_type\"\r\n\r\ngpx.gz\r\n" +
            "--\(boundary)\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\nKerber Hill\r\n" +
            "--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"ride1.gpx.gz\"\r\n" +
            "Content-Type: application/octet-stream\r\n\r\n").utf8)
        expected.append(content)
        expected.append(Data("\r\n--\(boundary)--\r\n".utf8))
        XCTAssertEqual(body, expected)
        XCTAssertNotEqual(Strava.multipart([], filename: "a", content: Data()).kind, kind)  // a fresh boundary each time
    }

    func testGzipHeaderTrailerAndDeflate() throws {
        XCTAssertEqual(Strava.crc32(Data("123456789".utf8)), 0xCBF4_3926)
        XCTAssertEqual(Strava.crc32(Data()), 0)
        let gpx = Data(Self.GPX.replacingOccurrences(of: "%NAME%", with: "Virtual ride - Kerber Hill").utf8)
        let zipped = try Strava.gzip(gpx)
        XCTAssertEqual(Array(zipped.prefix(4)), [0x1F, 0x8B, 8, 0])
        let trailer = Array(zipped.suffix(8))
        func le(_ bytes: ArraySlice<UInt8>) -> UInt32 {
            bytes.reversed().reduce(0) { $0 << 8 | UInt32($1) }
        }
        XCTAssertEqual(le(trailer[0..<4]), Strava.crc32(gpx))
        XCTAssertEqual(le(trailer[4..<8]), UInt32(gpx.count))
        let deflated = zipped.subdata(in: 10..<(zipped.count - 8))
        XCTAssertEqual(try (deflated as NSData).decompressed(using: .zlib) as Data, gpx)
    }
}
