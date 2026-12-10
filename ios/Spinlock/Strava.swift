import Foundation

/// A problem worth showing the rider. [status] is the HTTP status, [url] an existing activity.
struct StravaError: LocalizedError, CustomStringConvertible {
    let message: String
    let status: Int?
    let url: String?
    init(_ message: String, status: Int? = nil, url: String? = nil) {
        self.message = message
        self.status = status
        self.url = url
    }
    var errorDescription: String? { message }
    var description: String { message }
}

/**
 * Uploads finished rides through the rider's own Strava API application (`spinlock/strava.py`).
 * Keys and tokens live in `strava.json` in the app's private storage, in the desktop file's format.
 * Network calls block, so they run off the main thread.
 */
enum Strava {
    static let FILE = "strava.json"
    static let APP_PAGE = "https://www.strava.com/settings/api"
    private static let AUTHORIZE = "https://www.strava.com/oauth/authorize"
    private static let TOKEN = "https://www.strava.com/oauth/token"
    private static let REVOKE = "https://www.strava.com/oauth/revoke"
    private static let UPLOADS = "https://www.strava.com/api/v3/uploads"
    static let ACTIVITY = "https://www.strava.com/activities/"
    private static let SCOPE = "read,activity:write"
    private static let TIMEOUT_MS = 60_000
    private static let POLL_TIMEOUT_MS = 15_000
    static let RELINK = "Strava no longer accepts Spinlock's access. Connect again in Settings > Strava."
    static let UPLOAD_BOX = "Keep the \"Upload your activities from Spinlock to Strava\" box ticked."
    /// The iOS sign-in returns here through ASWebAuthenticationSession (no local listener on iOS).
    static let CALLBACK_SCHEME = "spinlock"
    static let REDIRECT = "spinlock://localhost/strava"
    private static let UNREADABLE = "Strava sent a reply Spinlock cannot read. Try again later."
    private static let TOKEN_KEYS = ["access_token", "refresh_token", "expires_at"]

    /// Application Support/strava.json, set by the app at launch.
    static var file: URL!
    private static let lock = NSLock()  // every change to strava.json reads, changes and writes under this lock
    private static let session = URLSession(configuration: .ephemeral)

    private static func locked<T>(_ body: () throws -> T) rethrows -> T {
        lock.lock()
        defer { lock.unlock() }
        return try body()
    }

    // MARK: JSONObject's opt* readers

    /// `JSONObject.optString`: the value as text, or "" when missing.
    static func optString(_ data: [String: Any], _ key: String) -> String {
        switch data[key] {
        case let s as String: return s
        case let n as NSNumber: return n.stringValue
        default: return ""
        }
    }

    static func optLong(_ data: [String: Any], _ key: String, _ fallback: Int64 = 0) -> Int64 {
        switch data[key] {
        case let n as NSNumber: return n.int64Value
        case let s as String: return Int64(s) ?? fallback
        default: return fallback
        }
    }

    static func optBoolean(_ data: [String: Any], _ key: String, _ fallback: Bool) -> Bool {
        switch data[key] {
        case let b as Bool: return b
        case let s as String where s.lowercased() == "true": return true
        case let s as String where s.lowercased() == "false": return false
        default: return fallback
        }
    }

    /// `JSONObject.isNull`: missing or JSON null.
    static func isNull(_ data: [String: Any], _ key: String) -> Bool {
        guard let value = data[key] else { return true }
        return value is NSNull
    }

    /// `JSONObject.getString` for a value Spinlock wrote or Strava sent.
    private static func getString(_ data: [String: Any], _ key: String) throws -> String {
        guard let value = data[key] as? String else { throw StravaError(UNREADABLE) }
        return value
    }

    /// An error's text without its closing full stop, for quoting inside a sentence.
    private static func bare(_ text: String) -> String {
        text.hasSuffix(".") ? String(text.dropLast()) : text
    }

    // MARK: strava.json

    static func load() throws -> [String: Any] {
        if !FileManager.default.fileExists(atPath: file.path) { return [:] }
        do {
            let bytes = try Data(contentsOf: file)
            guard let data = try JSONSerialization.jsonObject(with: bytes) as? [String: Any] else {
                throw AppError("not a JSON object")
            }
            return data
        } catch {
            throw StravaError("Cannot read \(file.path): \(bare(error.message)). Set up Strava again.")
        }
    }

    /// Writes strava.json atomically, readable after the first unlock so uploads work while locked.
    static func save(_ data: [String: Any]) throws {
        do {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            var bytes = try JSONSerialization.data(withJSONObject: data,
                                                   options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
            bytes.append(0x0A)
            try bytes.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            throw AppError("Could not write \(file.path)")
        }
    }

    static func linked(_ data: [String: Any]) -> Bool { !optString(data, "refresh_token").isEmpty }

    static func autoUpload(_ data: [String: Any]) -> Bool { optBoolean(data, "auto_upload", true) }

    static func checkClientId(_ text: String) throws -> String {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty || !t.allSatisfy({ $0.isASCII && $0.isNumber }) {
            throw StravaError("The Client ID is the number shown under My API Application.")
        }
        return t
    }

    static func checkSecret(_ text: String) throws -> String {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.count < 20 || !t.allSatisfy({ $0.isASCII && $0.isHexDigit }) {
            throw StravaError("The Client Secret is a long string of letters a-f and digits. Copy it from the API page.")
        }
        return t.lowercased()
    }

    /// Saves the API application's keys. New keys drop any link made with the old ones.
    @discardableResult
    static func setApp(_ clientId: String, _ clientSecret: String) throws -> [String: Any] {
        let id = try checkClientId(clientId)
        let secret = try checkSecret(clientSecret)
        return try locked { () throws -> [String: Any] in
            var data = (try? load()) ?? [:]  // entering keys repairs an unreadable file
            if optString(data, "client_id") != id || optString(data, "client_secret") != secret {
                data = ["auto_upload": autoUpload(data)]
            }
            data["client_id"] = id
            data["client_secret"] = secret
            try save(data)
            return data
        }
    }

    @discardableResult
    static func change(_ key: String, _ value: Any) throws -> [String: Any] {
        try locked { () throws -> [String: Any] in
            var data = try load()
            data[key] = value
            try save(data)
            return data
        }
    }

    static func forget() {
        locked { _ = try? FileManager.default.removeItem(at: file) }
    }

    /// Whether a finished ride should go to Strava. An unreadable strava.json says so when uploading.
    static func wantsUpload(demo: Bool) -> Bool {
        if demo { return false }
        guard let data = try? load() else { return true }
        return linked(data) && autoUpload(data)
    }

    // MARK: HTTP

    private static let HEX = Array("0123456789abcdef")
    private static let HEX_UPPER = Array("0123456789ABCDEF")

    /// `URLEncoder.encode`: application/x-www-form-urlencoded, spaces as '+'.
    private static func encode(_ text: String) -> String {
        var out = ""
        for b in text.utf8 {
            let c = Character(UnicodeScalar(b))
            if b < 0x80 && (c.isLetter || c.isNumber || c == "." || c == "-" || c == "*" || c == "_") {
                out.append(c)
            } else if c == " " {
                out.append("+")
            } else {
                out.append("%")
                out.append(HEX_UPPER[Int(b >> 4)])
                out.append(HEX_UPPER[Int(b & 15)])
            }
        }
        return out
    }

    private static func form(_ values: [(String, String)]) -> String {
        values.map { "\(encode($0.0))=\(encode($0.1))" }.joined(separator: "&")
    }

    /// POSTs [body] (GETs without one) and returns the JSON reply. Blocks; never call on the main thread.
    private static func call(
        _ url: String, body: Data? = nil, kind: String? = nil, token: String? = nil,
        basic: (String, String)? = nil, timeout: Int = TIMEOUT_MS
    ) throws -> [String: Any] {
        guard let address = URL(string: url) else {
            throw StravaError("Could not reach Strava (bad address \(url)). Check the internet connection.")
        }
        var request = URLRequest(url: address, cachePolicy: .reloadIgnoringLocalCacheData,
                                 timeoutInterval: TimeInterval(timeout) / 1000)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let kind = kind { request.setValue(kind, forHTTPHeaderField: "Content-Type") }
        if let token = token { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let basic = basic {
            let pair = Data("\(basic.0):\(basic.1)".utf8)
            request.setValue("Basic " + pair.base64EncodedString(), forHTTPHeaderField: "Authorization")
        }
        if let body = body {
            request.httpMethod = "POST"
            request.httpBody = body
        }
        let finished = DispatchSemaphore(value: 0)
        var reply: Data?
        var response: URLResponse?
        var failure: Error?
        let task = session.dataTask(with: request) { d, r, e in
            reply = d
            response = r
            failure = e
            finished.signal()
        }
        task.resume()
        finished.wait()
        if let failure = failure {
            throw StravaError("Could not reach Strava (\(bare(failure.localizedDescription))). Check the internet connection.")
        }
        guard let http = response as? HTTPURLResponse else {
            throw StravaError("Could not reach Strava (no reply). Check the internet connection.")
        }
        let status = http.statusCode
        if status >= 400 { throw refused(status, reply, HTTPURLResponse.localizedString(forStatusCode: status)) }
        let bytes = reply ?? Data()
        if bytes.isEmpty { return [:] }
        guard let object = (try? JSONSerialization.jsonObject(with: bytes)) as? [String: Any] else {
            throw StravaError(UNREADABLE)
        }
        return object
    }

    private static func call(_ url: String, _ values: [(String, String)], basic: (String, String)? = nil) throws -> [String: Any] {
        try call(url, body: Data(form(values).utf8), kind: "application/x-www-form-urlencoded", basic: basic)
    }

    private static func refused(_ status: Int, _ body: Data?, _ reason: String?) -> StravaError {
        if status == 429 {
            return StravaError("Strava's rate limit for your API application is used up. " +
                "Try again in 15 minutes, or tomorrow if the daily limit is reached.", status: 429)
        }
        if status >= 500 { return StravaError("Strava is having trouble (HTTP \(status)). Try again later.", status: status) }
        var detail = reason ?? ""
        if let body = body, let reply = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any] {
            let errors = reply["errors"] as? [Any] ?? []
            let parts = errors.map { item -> String? in
                guard let e = item as? [String: Any] else { return nil }
                let text = "; \(optString(e, "resource")) \(optString(e, "field")) \(optString(e, "code"))"
                return String(text.reversed().drop(while: { $0.isWhitespace }).reversed())
            }
            if !parts.contains(where: { $0 == nil }) {
                detail = optString(reply, "message") + parts.compactMap { $0 }.joined()
            }
        }
        return StravaError("Strava refused the request (HTTP \(status): \(detail)).", status: status)
    }

    private static func tokens(_ reply: [String: Any], into: inout [String: Any]) throws {
        for key in TOKEN_KEYS {
            guard let value = reply[key] else { throw StravaError(UNREADABLE) }
            into[key] = value
        }
    }

    private static func scopes(_ text: String?) -> Set<String> {
        let separators = CharacterSet(charactersIn: ",").union(.whitespacesAndNewlines)
        return Set((text ?? "").components(separatedBy: separators).filter { !$0.isEmpty })
    }

    /// Random bytes from the system's secure generator.
    private static func randomBytes(_ count: Int) -> [UInt8] {
        var generator = SystemRandomNumberGenerator()
        return (0..<count).map { _ in UInt8.random(in: 0...255, using: &generator) }
    }

    private static func token(_ bytes: Int) -> String {
        String(randomBytes(bytes).flatMap { [HEX[Int($0 >> 4)], HEX[Int($0 & 15)]] })
    }

    /// The query parameters of an address, or of a bare query; the first of repeated keys wins.
    static func query(_ answer: String) -> [String: String] {
        let text = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        let raw = URLComponents(string: text)?.percentEncodedQuery ?? text
        var values: [String: String] = [:]
        for pair in raw.split(separator: "&", omittingEmptySubsequences: false) {
            guard let eq = pair.firstIndex(of: "=") else { continue }
            guard let key = String(pair[..<eq]).replacingOccurrences(of: "+", with: " ").removingPercentEncoding,
                  let value = String(pair[pair.index(after: eq)...]).replacingOccurrences(of: "+", with: " ").removingPercentEncoding
            else { continue }
            if values[key] == nil { values[key] = value }
        }
        return values
    }

    /**
     * One OAuth approval (`strava.Login`): the address to open in the sign-in window. On iOS the
     * app is suspended while a browser is open, so instead of Android's 127.0.0.1 listener Strava
     * redirects to `spinlock://localhost/strava`, which ASWebAuthenticationSession hands back.
     */
    final class Login {
        private let clientId: String
        private let clientSecret: String
        let state: String
        let url: String

        init(_ data: [String: Any]) throws {
            let id = Strava.optString(data, "client_id")
            let secret = Strava.optString(data, "client_secret")
            if id.isEmpty || secret.isEmpty {
                throw StravaError("Enter your Strava API application's Client ID and Client Secret first.")
            }
            let state = Data(Strava.randomBytes(16)).base64EncodedString()
                .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
                .replacingOccurrences(of: "=", with: "")
            clientId = id
            clientSecret = secret
            self.state = state
            url = Strava.AUTHORIZE + "?" + Strava.form([
                ("client_id", id), ("redirect_uri", Strava.REDIRECT),
                ("response_type", "code"), ("approval_prompt", "auto"), ("scope", Strava.SCOPE), ("state", state),
            ])
        }

        /**
         * The approval code from a redirect address or query. Throws StravaError if the rider
         * declined, the answer belongs to another attempt or the upload permission was unticked.
         */
        func code(_ answer: String) throws -> String {
            let value = Strava.query(answer)
            if !(value["error"] ?? "").isEmpty {
                throw StravaError("Strava access was not granted. Select Connect and choose Authorize.")
            }
            guard let code = value["code"], !code.isEmpty else {
                throw StravaError("Paste the whole address from the browser. It contains code=.")
            }
            if value["state"] != state {
                throw StravaError("That address belongs to an older Connect attempt. Use the newest one.")
            }
            if value["scope"] != nil && !Strava.scopes(value["scope"]).contains("activity:write") {
                throw StravaError("Strava did not grant permission to upload rides. Connect again. \(Strava.UPLOAD_BOX)")
            }
            return code
        }

        /// Exchanges the approval for tokens and saves them. Blocks on the network.
        func finish(_ answer: String) throws -> [String: Any] {
            let code = try self.code(answer)
            let reply: [String: Any]
            do {
                reply = try Strava.call(Strava.TOKEN, [("client_id", clientId), ("client_secret", clientSecret),
                                                       ("code", code), ("grant_type", "authorization_code")])
            } catch let e as StravaError {
                if e.status == 400 || e.status == 401 {
                    throw StravaError("Strava rejected the approval. Check the Client ID and Client Secret on \(Strava.APP_PAGE) and connect again.",
                                      status: e.status)
                }
                throw e
            }
            if reply["scope"] != nil && !Strava.scopes(Strava.optString(reply, "scope")).contains("activity:write") {
                throw StravaError("Strava did not grant permission to upload rides. Connect again. \(Strava.UPLOAD_BOX)")
            }
            let athlete = reply["athlete"] as? [String: Any] ?? [:]
            let name = [Strava.optString(athlete, "firstname"), Strava.optString(athlete, "lastname")]
                .filter { !$0.isEmpty }.joined(separator: " ")
            let clientId = self.clientId, clientSecret = self.clientSecret
            return try Strava.locked { () throws -> [String: Any] in
                var current = (try? Strava.load()) ?? [:]
                if Strava.optString(current, "client_id") != clientId || Strava.optString(current, "client_secret") != clientSecret {
                    throw StravaError("The app keys changed while connecting. Select Connect again.")
                }
                // Each login gets its own id, so a refresh can tell its own login from a newer one.
                try Strava.tokens(reply, into: &current)
                current["athlete"] = name.isEmpty ? "your Strava account" : name
                current["login"] = Strava.token(8)
                current["auto_upload"] = Strava.autoUpload(current)
                try Strava.save(current)
                return current
            }
        }
    }

    /// A current access token, refreshed and saved when it has less than ten minutes left.
    static func accessToken(_ data: inout [String: Any], refresh: Bool = false) throws -> String {
        if !linked(data) { throw StravaError("Strava is not connected. Connect it in Settings > Strava.") }
        if refresh || optLong(data, "expires_at", 0) - 600 < Int64(Date().timeIntervalSince1970) {
            let refreshToken = optString(data, "refresh_token")
            let reply: [String: Any]
            do {
                reply = try call(TOKEN, [("client_id", optString(data, "client_id")), ("client_secret", optString(data, "client_secret")),
                                         ("grant_type", "refresh_token"), ("refresh_token", refreshToken)])
            } catch let e as StravaError {
                if e.status != 400 && e.status != 401 { throw e }
                // Another upload may have refreshed first: Strava then rejects this older refresh token.
                let current = (try? load()) ?? [:]
                if linked(current) && optString(current, "login") == optString(data, "login") &&
                    optString(current, "refresh_token") != refreshToken {
                    for key in TOKEN_KEYS { data[key] = current[key] }
                    return try getString(data, "access_token")
                }
                throw StravaError(RELINK, status: 401)
            }
            try tokens(reply, into: &data)
            try locked { () throws -> Void in
                // Only while this login is still linked, and only over the token this refresh used.
                guard var current = try? load() else { return }
                if linked(current) && optString(current, "login") == optString(data, "login") &&
                    optString(current, "refresh_token") == refreshToken {
                    try tokens(reply, into: &current)
                    try save(current)
                }
            }
        }
        return try getString(data, "access_token")
    }

    private static func api(_ data: inout [String: Any], _ url: String, _ stop: AtomicFlag, body: Data? = nil,
                            kind: String? = nil, timeout: Int = TIMEOUT_MS) throws -> [String: Any] {
        var token = try accessToken(&data)
        if stop.get() { throw StravaError("Stopped waiting for Strava.") }
        do {
            return try call(url, body: body, kind: kind, token: token, timeout: timeout)
        } catch let e as StravaError {
            if e.status != 401 || stop.get() { throw e }
        }
        token = try accessToken(&data, refresh: true)
        if stop.get() { throw StravaError("Stopped waiting for Strava.") }
        do {
            return try call(url, body: body, kind: kind, token: token, timeout: timeout)
        } catch let e as StravaError {
            if e.status == 401 { throw StravaError("\(RELINK) \(UPLOAD_BOX)", status: 401) }
            throw e
        }
    }

    /// Unlinks here first, then revokes Spinlock's access if Strava can be reached. Keeps the app keys.
    static func disconnect() throws {
        let detached = try locked { () throws -> [String: Any]? in
            var data = try load()
            if !linked(data) { return nil }
            let copy = data
            for key in ["access_token", "refresh_token", "expires_at", "athlete", "login"] { data.removeValue(forKey: key) }
            try save(data)
            return copy
        }
        guard let detached = detached else { return }
        do {
            _ = try call(REVOKE, [("token", optString(detached, "refresh_token")), ("token_type_hint", "refresh_token")],
                         basic: (optString(detached, "client_id"), optString(detached, "client_secret")))
        } catch is StravaError {
            // unlinked here either way; strava.com/settings/apps can revoke access later
        }
    }

    // MARK: Uploads

    /// The first match of [pattern] in [text]: the whole match then each group ("" for a group that did not take part).
    private static func firstMatch(_ pattern: String, _ text: String) -> [String]? {
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let ns = text as NSString
        guard let match = regex.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)) else { return nil }
        return (0..<match.numberOfRanges).map { i -> String in
            let range = match.range(at: i)
            return range.location == NSNotFound ? "" : ns.substring(with: range)
        }
    }

    private static func removeSuffix(_ text: String, _ suffix: String) -> String {
        text.hasSuffix(suffix) ? String(text.dropLast(suffix.count)) : text
    }

    private static func removePrefix(_ text: String, _ prefix: String) -> String {
        text.hasPrefix(prefix) ? String(text.dropFirst(prefix.count)) : text
    }

    /// The track name in a Spinlock GPX file, or nil.
    static func rideName(_ gpx: URL) throws -> String? {
        let handle = try FileHandle(forReadingFrom: gpx)
        defer { try? handle.close() }
        let bytes = try handle.read(upToCount: 8192) ?? Data()
        let head = String(decoding: bytes, as: UTF8.self)
        let before = head.range(of: "<trkpt").map { String(head[..<$0.lowerBound]) } ?? head
        guard let match = firstMatch("<trk>\\s*<name>([^<]*)</name>", before) else { return nil }
        return match[1].replacingOccurrences(of: "&lt;", with: "<").replacingOccurrences(of: "&gt;", with: ">")
            .replacingOccurrences(of: "&amp;", with: "&")
    }

    static func multipart(_ fields: [(String, String)], filename: String, content: Data) -> (body: Data, kind: String) {
        let boundary = "spinlock-" + token(16)
        var out = Data()
        for (name, value) in fields {
            out.append(Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".utf8))
        }
        out.append(Data(("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(filename.replacingOccurrences(of: "\"", with: ""))\"\r\n" +
            "Content-Type: application/octet-stream\r\n\r\n").utf8))
        out.append(content)
        out.append(Data("\r\n--\(boundary)--\r\n".utf8))
        return (out, "multipart/form-data; boundary=\(boundary)")
    }

    private static let CRC_TABLE: [UInt32] = (0..<256).map { n -> UInt32 in
        var c = UInt32(n)
        for _ in 0..<8 { c = (c & 1) != 0 ? 0xEDB8_8320 ^ (c >> 1) : c >> 1 }
        return c
    }

    /// The CRC-32 a gzip trailer carries.
    static func crc32(_ data: Data) -> UInt32 {
        var c: UInt32 = 0xFFFF_FFFF
        for b in data { c = CRC_TABLE[Int((c ^ UInt32(b)) & 0xFF)] ^ (c >> 8) }
        return c ^ 0xFFFF_FFFF
    }

    /// Java's GZIPOutputStream: a gzip header, raw DEFLATE (Foundation's zlib is RFC 1951), CRC-32 and size.
    static func gzip(_ data: Data) throws -> Data {
        let deflated: Data
        do {
            deflated = try (data as NSData).compressed(using: .zlib) as Data
        } catch {
            throw StravaError("Could not compress the ride (\(bare(error.message))).")
        }
        var out = Data([0x1F, 0x8B, 8, 0, 0, 0, 0, 0, 0, 0xFF])
        out.append(deflated)
        for value in [crc32(data), UInt32(truncatingIfNeeded: data.count)] {
            for shift in stride(from: 0, to: 32, by: 8) { out.append(UInt8(truncatingIfNeeded: value >> UInt32(shift))) }
        }
        return out
    }

    /**
     * Uploads a finished ride and returns its activity address. Demo rides are refused. Setting
     * [stop] ends the wait for Strava's processing early.
     */
    static func upload(_ gpx: URL, stop: AtomicFlag, patienceMs: Int64 = 120_000) throws -> String {
        let stem = removeSuffix(gpx.lastPathComponent, ".gpx")
        if FileManager.default.fileExists(atPath: gpx.deletingLastPathComponent().appendingPathComponent(stem + Journal.SUFFIX).path) {
            throw StravaError("This ride is saved for later and can still be resumed. Finish it first " +
                "(Finish during the ride, or Saved rides > Finish ride).")
        }
        let found = try rideName(gpx)
        guard let name = found, name.hasPrefix("Virtual ride - ") else {
            throw StravaError(found?.hasPrefix("Demo - ") == true
                ? "Demo rides use simulated sensors, so Spinlock never uploads them to Strava."
                : "\(gpx.lastPathComponent) is not a ride Spinlock recorded from a trainer.")
        }
        var data = try load()
        if !linked(data) { throw StravaError("Strava is not connected. Connect it in Settings > Strava.") }
        let zipped = try gzip(Data(contentsOf: gpx))
        let (body, kind) = multipart([
            ("data_type", "gpx.gz"), ("name", removePrefix(name, "Virtual ride - ")), ("trainer", "1"),
            // VirtualRide keeps a virtual ride on real roads off outdoor segment leaderboards.
            ("sport_type", "VirtualRide"),
            ("external_id", stem), ("description", "Ridden in Spinlock"),
        ], filename: gpx.lastPathComponent + ".gz", content: zipped)
        var status = try api(&data, UPLOADS, stop, body: body, kind: kind)
        let deadline = nanoTime() + patienceMs * 1_000_000
        while true {
            let error = optString(status, "error")
            if !isNull(status, "error") && !error.isEmpty {
                if error.lowercased().contains("duplicate") {
                    let found = firstMatch("activit(?:y|ies)\\D{0,3}(\\d+)", error)
                    throw StravaError("This ride is already on Strava.",
                                      url: found.map { ACTIVITY + $0[1] } ?? "https://www.strava.com/athlete/training")
                }
                let plain = error.replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
                    .replacingOccurrences(of: "&lt;", with: "<").replacingOccurrences(of: "&gt;", with: ">")
                    .replacingOccurrences(of: "&quot;", with: "\"").replacingOccurrences(of: "&amp;", with: "&")
                throw StravaError("Strava could not import the ride: \(plain)")
            }
            if !isNull(status, "activity_id") && optLong(status, "activity_id") != 0 {
                return ACTIVITY + String(optLong(status, "activity_id"))
            }
            // Strava asks for at most one status check a second.
            for _ in 0..<20 {
                if stop.get() { break }
                Thread.sleep(forTimeInterval: 0.1)
            }
            if nanoTime() > deadline || stop.get() {
                throw StravaError("Strava is still processing the ride. It should appear in your feed shortly.")
            }
            var id = optString(status, "id_str")
            if id.isEmpty {
                if isNull(status, "id") { throw StravaError(UNREADABLE) }
                id = optString(status, "id")
            }
            status = try api(&data, "\(UPLOADS)/\(id)", stop, timeout: POLL_TIMEOUT_MS)
        }
    }
}
