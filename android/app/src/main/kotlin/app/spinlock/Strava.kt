package app.spinlock

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketException
import java.net.URI
import java.net.URL
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.SecureRandom
import java.util.Base64
import java.util.concurrent.atomic.AtomicBoolean
import java.util.zip.GZIPOutputStream
import org.json.JSONException
import org.json.JSONObject

/** A problem worth showing the rider. [status] is the HTTP status, [url] an existing activity. */
class StravaError(message: String, val status: Int? = null, val url: String? = null) : IllegalArgumentException(message)

/**
 * Uploads finished rides through the rider's own Strava API application (`spinlock/strava.py`).
 * Keys and tokens live in `strava.json` in the app's private storage, in the desktop file's format.
 * Network calls block, so they run off the render thread.
 */
object Strava {
    const val FILE = "strava.json"
    const val APP_PAGE = "https://www.strava.com/settings/api"
    private const val AUTHORIZE = "https://www.strava.com/oauth/authorize"
    private const val TOKEN = "https://www.strava.com/oauth/token"
    private const val REVOKE = "https://www.strava.com/oauth/revoke"
    private const val UPLOADS = "https://www.strava.com/api/v3/uploads"
    const val ACTIVITY = "https://www.strava.com/activities/"
    private const val SCOPE = "read,activity:write"
    private const val TIMEOUT_MS = 60_000
    private const val POLL_TIMEOUT_MS = 15_000
    const val RELINK = "Strava no longer accepts Spinlock's access. Connect again in Settings > Strava."
    const val UPLOAD_BOX = "Keep the \"Upload your activities from Spinlock to Strava\" box ticked."

    lateinit var file: File
    private val lock = Any()  // every change to strava.json reads, changes and writes under this lock
    private val random = SecureRandom()

    fun load(): JSONObject {
        if (!file.exists()) return JSONObject()
        val data = try {
            JSONObject(file.readText(Charsets.UTF_8))
        } catch (e: JSONException) {
            throw StravaError("Cannot read ${file.path}: ${e.message}. Set up Strava again.")
        } catch (e: IOException) {
            throw StravaError("Cannot read ${file.path}: ${e.message}. Set up Strava again.")
        }
        return data
    }

    private fun save(data: JSONObject) {
        val staged = File(file.path + ".tmp")
        staged.writeText(data.toString(2) + "\n", Charsets.UTF_8)
        if (!staged.renameTo(file)) throw IOException("Could not write ${file.path}")
    }

    fun linked(data: JSONObject) = data.optString("refresh_token").isNotEmpty()

    fun autoUpload(data: JSONObject) = data.optBoolean("auto_upload", true)

    fun checkClientId(text: String): String {
        val t = text.trim()
        if (t.isEmpty() || !t.all { it in '0'..'9' }) throw StravaError("The Client ID is the number shown under My API Application.")
        return t
    }

    fun checkSecret(text: String): String {
        val t = text.trim()
        if (!Regex("[0-9a-fA-F]{20,}").matches(t)) {
            throw StravaError("The Client Secret is a long string of letters a-f and digits. Copy it from the API page.")
        }
        return t.lowercase()
    }

    /** Saves the API application's keys. New keys drop any link made with the old ones. */
    fun setApp(clientId: String, clientSecret: String): JSONObject {
        val id = checkClientId(clientId)
        val secret = checkSecret(clientSecret)
        synchronized(lock) {
            var data = try { load() } catch (e: StravaError) { JSONObject() }  // entering keys repairs an unreadable file
            if (data.optString("client_id") != id || data.optString("client_secret") != secret) {
                data = JSONObject().put("auto_upload", autoUpload(data))
            }
            data.put("client_id", id).put("client_secret", secret)
            save(data)
            return data
        }
    }

    fun change(key: String, value: Any): JSONObject = synchronized(lock) {
        val data = load()
        data.put(key, value)
        save(data)
        data
    }

    fun forget() = synchronized(lock) { file.delete() }

    /** Whether a finished ride should go to Strava. An unreadable strava.json says so when uploading. */
    fun wantsUpload(demo: Boolean): Boolean {
        if (demo) return false
        val data = try { load() } catch (e: StravaError) { return true }
        return linked(data) && autoUpload(data)
    }

    private fun form(values: Map<String, String>) =
        values.entries.joinToString("&") { "${URLEncoder.encode(it.key, "UTF-8")}=${URLEncoder.encode(it.value, "UTF-8")}" }

    /** POSTs [body] (GETs without one) and returns the JSON reply. */
    private fun call(
        url: String, body: ByteArray? = null, kind: String? = null, token: String? = null,
        basic: Pair<String, String>? = null, timeout: Int = TIMEOUT_MS,
    ): JSONObject {
        val connection = try {
            URL(url).openConnection() as HttpURLConnection
        } catch (e: IOException) {
            throw StravaError("Could not reach Strava (${e.message}). Check the internet connection.")
        }
        try {
            connection.connectTimeout = timeout
            connection.readTimeout = timeout
            connection.setRequestProperty("Accept", "application/json")
            if (kind != null) connection.setRequestProperty("Content-Type", kind)
            if (token != null) connection.setRequestProperty("Authorization", "Bearer $token")
            if (basic != null) {
                val pair = "${basic.first}:${basic.second}".toByteArray()
                connection.setRequestProperty("Authorization", "Basic " + Base64.getEncoder().encodeToString(pair))
            }
            val status = try {
                if (body != null) {
                    connection.requestMethod = "POST"
                    connection.doOutput = true
                    connection.setFixedLengthStreamingMode(body.size)
                    connection.outputStream.use { it.write(body) }
                }
                connection.responseCode
            } catch (e: IOException) {
                throw StravaError("Could not reach Strava (${e.message}). Check the internet connection.")
            }
            if (status >= 400) throw refused(status, runCatching { connection.errorStream?.readBytes() }.getOrNull(), connection.responseMessage)
            val reply = try {
                connection.inputStream.use { it.readBytes() }
            } catch (e: IOException) {
                throw StravaError("Could not reach Strava (${e.message}). Check the internet connection.")
            }
            return try {
                JSONObject(if (reply.isEmpty()) "{}" else String(reply, Charsets.UTF_8))
            } catch (e: JSONException) {
                throw StravaError("Strava sent a reply Spinlock cannot read. Try again later.")
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun call(url: String, values: Map<String, String>, basic: Pair<String, String>? = null) =
        call(url, form(values).toByteArray(), "application/x-www-form-urlencoded", basic = basic)

    private fun refused(status: Int, body: ByteArray?, reason: String?): StravaError {
        if (status == 429) {
            return StravaError("Strava's rate limit for your API application is used up. " +
                "Try again in 15 minutes, or tomorrow if the daily limit is reached.", 429)
        }
        if (status >= 500) return StravaError("Strava is having trouble (HTTP $status). Try again later.", status)
        val detail = try {
            val reply = JSONObject(String(body!!, Charsets.UTF_8))
            val errors = reply.optJSONArray("errors")
            reply.optString("message") + (0 until (errors?.length() ?: 0)).joinToString("") {
                val e = errors!!.getJSONObject(it)
                "; ${e.optString("resource")} ${e.optString("field")} ${e.optString("code")}".trimEnd()
            }
        } catch (e: Exception) {
            reason ?: ""
        }
        return StravaError("Strava refused the request (HTTP $status: $detail).", status)
    }

    private fun tokens(reply: JSONObject, into: JSONObject) {
        try {
            for (key in listOf("access_token", "refresh_token", "expires_at")) into.put(key, reply.get(key))
        } catch (e: JSONException) {
            throw StravaError("Strava sent a reply Spinlock cannot read. Try again later.")
        }
    }

    private fun scopes(text: String?) = text.orEmpty().split(Regex("[,\\s]+")).filter { it.isNotEmpty() }.toSet()

    private fun token(bytes: Int): String {
        val raw = ByteArray(bytes).also { random.nextBytes(it) }
        return raw.joinToString("") { String.format("%02x", it.toInt() and 0xFF) }
    }

    /** The query parameters of an address, or of a bare query; the first of repeated keys wins. */
    fun query(answer: String): Map<String, String> {
        val text = answer.trim()
        val raw = runCatching { URI(text).rawQuery }.getOrNull() ?: text
        val values = LinkedHashMap<String, String>()
        for (pair in raw.split('&')) {
            if ('=' !in pair) continue
            runCatching {
                values.putIfAbsent(URLDecoder.decode(pair.substringBefore('='), "UTF-8"), URLDecoder.decode(pair.substringAfter('='), "UTF-8"))
            }
        }
        return values
    }

    /**
     * One OAuth approval (`strava.Login`): the address to open and a listener on 127.0.0.1 for
     * Strava's redirect, which the phone's browser can reach. Approving on another device needs
     * the final address pasted instead.
     */
    class Login(data: JSONObject) : AutoCloseable {
        private val clientId: String = data.optString("client_id")
        private val clientSecret: String = data.optString("client_secret")
        val state: String
        val url: String
        @Volatile var reply: String? = null
            private set
        private val server: ServerSocket
        private val closed = AtomicBoolean(false)

        init {
            if (clientId.isEmpty() || clientSecret.isEmpty()) {
                throw StravaError("Enter your Strava API application's Client ID and Client Secret first.")
            }
            state = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(16).also { random.nextBytes(it) })
            server = ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"))
            url = AUTHORIZE + "?" + form(linkedMapOf(
                "client_id" to clientId, "redirect_uri" to "http://127.0.0.1:${server.localPort}/strava",
                "response_type" to "code", "approval_prompt" to "auto", "scope" to SCOPE, "state" to state,
            ))
            Thread(::serve, "spinlock-strava-login").apply { isDaemon = true }.start()
        }

        private fun serve() {
            while (!closed.get()) {
                try {
                    server.accept().use { socket ->
                        socket.soTimeout = 5000
                        val line = socket.getInputStream().bufferedReader(Charsets.ISO_8859_1).readLine().orEmpty()
                        val target = line.split(' ').getOrNull(1).orEmpty()
                        val path = target.substringBefore('?')
                        val values = query(target.substringAfter('?', ""))
                        // Only Strava's redirect for this attempt counts; anything else leaves the listener waiting.
                        val found = line.startsWith("GET ") && path == "/strava" &&
                            (values.containsKey("code") || values.containsKey("error")) && values["state"] == state
                        if (found) reply = target.substringAfter('?', "")
                        val page = if (found) "<h1>Spinlock received Strava's answer</h1><p>Close this tab and return to Spinlock.</p>"
                        else "<h1>Spinlock</h1><p>Waiting for Strava.</p>"
                        val bytes = page.toByteArray(Charsets.UTF_8)
                        val head = "HTTP/1.1 ${if (found) "200 OK" else "404 Not Found"}\r\nContent-Type: text/html; charset=utf-8\r\n" +
                            "Content-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                        socket.getOutputStream().apply { write(head.toByteArray(Charsets.ISO_8859_1)); write(bytes); flush() }
                    }
                } catch (e: SocketException) {
                    if (closed.get()) return
                } catch (e: IOException) {
                    // a browser that went away; keep listening
                }
            }
        }

        override fun close() {
            if (closed.compareAndSet(false, true)) runCatching { server.close() }
        }

        /**
         * The approval code from a redirect query or a pasted address. Throws StravaError if the rider
         * declined, the answer belongs to another attempt or the upload permission was unticked.
         */
        fun code(answer: String): String {
            val value = query(answer)
            if (!value["error"].isNullOrEmpty()) throw StravaError("Strava access was not granted. Select Connect and choose Authorize.")
            val code = value["code"]
            if (code.isNullOrEmpty()) throw StravaError("Paste the whole address from the browser. It contains code=.")
            if (value["state"] != state) throw StravaError("That address belongs to an older Connect attempt. Use the newest one.")
            if (value.containsKey("scope") && "activity:write" !in scopes(value["scope"])) {
                throw StravaError("Strava did not grant permission to upload rides. Connect again. $UPLOAD_BOX")
            }
            return code
        }

        /** Exchanges the approval for tokens and saves them. Blocks on the network. */
        fun finish(answer: String): JSONObject {
            val code = code(answer)
            val reply = try {
                call(TOKEN, mapOf("client_id" to clientId, "client_secret" to clientSecret, "code" to code, "grant_type" to "authorization_code"))
            } catch (e: StravaError) {
                if (e.status == 400 || e.status == 401) {
                    throw StravaError("Strava rejected the approval. Check the Client ID and Client Secret on $APP_PAGE and connect again.", e.status)
                }
                throw e
            }
            if (reply.has("scope") && "activity:write" !in scopes(reply.optString("scope"))) {
                throw StravaError("Strava did not grant permission to upload rides. Connect again. $UPLOAD_BOX")
            }
            val athlete = reply.optJSONObject("athlete")
            val name = listOfNotNull(athlete?.optString("firstname")?.takeIf { it.isNotEmpty() }, athlete?.optString("lastname")?.takeIf { it.isNotEmpty() })
                .joinToString(" ")
            synchronized(lock) {
                val current = try { load() } catch (e: StravaError) { JSONObject() }
                if (current.optString("client_id") != clientId || current.optString("client_secret") != clientSecret) {
                    throw StravaError("The app keys changed while connecting. Select Connect again.")
                }
                // Each login gets its own id, so a refresh can tell its own login from a newer one.
                tokens(reply, current)
                current.put("athlete", name.ifEmpty { "your Strava account" }).put("login", token(8))
                    .put("auto_upload", autoUpload(current))
                save(current)
                return current
            }
        }
    }

    /** A current access token, refreshed and saved when it has less than ten minutes left. */
    fun accessToken(data: JSONObject, refresh: Boolean = false): String {
        if (!linked(data)) throw StravaError("Strava is not connected. Connect it in Settings > Strava.")
        if (refresh || data.optLong("expires_at", 0) - 600 < System.currentTimeMillis() / 1000) {
            val refreshToken = data.getString("refresh_token")
            val reply = try {
                call(TOKEN, mapOf("client_id" to data.optString("client_id"), "client_secret" to data.optString("client_secret"),
                    "grant_type" to "refresh_token", "refresh_token" to refreshToken))
            } catch (e: StravaError) {
                if (e.status != 400 && e.status != 401) throw e
                // Another upload may have refreshed first: Strava then rejects this older refresh token.
                val current = try { load() } catch (x: StravaError) { JSONObject() }
                if (linked(current) && current.optString("login") == data.optString("login") && current.getString("refresh_token") != refreshToken) {
                    for (key in listOf("access_token", "refresh_token", "expires_at")) data.put(key, current.get(key))
                    return data.getString("access_token")
                }
                throw StravaError(RELINK, 401)
            }
            tokens(reply, data)
            synchronized(lock) {
                // Only while this login is still linked, and only over the token this refresh used.
                val current = try { load() } catch (e: StravaError) { null }
                if (current != null && linked(current) && current.optString("login") == data.optString("login") &&
                    current.getString("refresh_token") == refreshToken
                ) {
                    tokens(reply, current)
                    save(current)
                }
            }
        }
        return data.getString("access_token")
    }

    private fun api(data: JSONObject, url: String, stop: AtomicBoolean, body: ByteArray? = null, kind: String? = null, timeout: Int = TIMEOUT_MS): JSONObject {
        var token = accessToken(data)
        if (stop.get()) throw StravaError("Stopped waiting for Strava.")
        try {
            return call(url, body, kind, token = token, timeout = timeout)
        } catch (e: StravaError) {
            if (e.status != 401 || stop.get()) throw e
        }
        token = accessToken(data, refresh = true)
        if (stop.get()) throw StravaError("Stopped waiting for Strava.")
        try {
            return call(url, body, kind, token = token, timeout = timeout)
        } catch (e: StravaError) {
            if (e.status == 401) throw StravaError("$RELINK $UPLOAD_BOX", 401)
            throw e
        }
    }

    /** Unlinks here first, then revokes Spinlock's access if Strava can be reached. Keeps the app keys. */
    fun disconnect() {
        val detached: JSONObject
        synchronized(lock) {
            val data = load()
            if (!linked(data)) return
            detached = JSONObject(data.toString())
            for (key in listOf("access_token", "refresh_token", "expires_at", "athlete", "login")) data.remove(key)
            save(data)
        }
        try {
            call(REVOKE, mapOf("token" to detached.getString("refresh_token"), "token_type_hint" to "refresh_token"),
                basic = detached.optString("client_id") to detached.optString("client_secret"))
        } catch (e: StravaError) {
            // unlinked here either way; strava.com/settings/apps can revoke access later
        }
    }

    /** The track name in a Spinlock GPX file, or null. */
    fun rideName(gpx: File): String? {
        val head = gpx.inputStream().use { input -> ByteArray(8192).let { String(it, 0, maxOf(0, input.read(it)), Charsets.UTF_8) } }
        val match = Regex("<trk>\\s*<name>([^<]*)</name>").find(head.substringBefore("<trkpt")) ?: return null
        return match.groupValues[1].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    }

    fun multipart(fields: Map<String, String>, filename: String, content: ByteArray): Pair<ByteArray, String> {
        val boundary = "spinlock-" + token(16)
        val out = ByteArrayOutputStream()
        for ((name, value) in fields) {
            out.write("--$boundary\r\nContent-Disposition: form-data; name=\"$name\"\r\n\r\n$value\r\n".toByteArray())
        }
        out.write(("--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"${filename.replace("\"", "")}\"\r\n" +
            "Content-Type: application/octet-stream\r\n\r\n").toByteArray())
        out.write(content)
        out.write("\r\n--$boundary--\r\n".toByteArray())
        return out.toByteArray() to "multipart/form-data; boundary=$boundary"
    }

    /**
     * Uploads a finished ride and returns its activity address. Demo rides are refused. Setting
     * [stop] ends the wait for Strava's processing early.
     */
    fun upload(gpx: File, stop: AtomicBoolean, patienceMs: Long = 120_000): String {
        if (File(gpx.parentFile, gpx.name.removeSuffix(".gpx") + Journal.SUFFIX).exists()) {
            throw StravaError("This ride is saved for later and can still be resumed. Finish it first " +
                "(Finish during the ride, or Saved rides > Finish ride).")
        }
        val name = rideName(gpx)
        if (name == null || !name.startsWith("Virtual ride - ")) {
            throw StravaError(if (name != null && name.startsWith("Demo - ")) "Demo rides use simulated sensors, so Spinlock never uploads them to Strava."
            else "${gpx.name} is not a ride Spinlock recorded from a trainer.")
        }
        val data = load()
        if (!linked(data)) throw StravaError("Strava is not connected. Connect it in Settings > Strava.")
        val zipped = ByteArrayOutputStream().also { out -> GZIPOutputStream(out).use { it.write(gpx.readBytes()) } }.toByteArray()
        val (body, kind) = multipart(linkedMapOf(
            "data_type" to "gpx.gz", "name" to name.removePrefix("Virtual ride - "), "trainer" to "1",
            // VirtualRide keeps a virtual ride on real roads off outdoor segment leaderboards.
            "sport_type" to "VirtualRide",
            "external_id" to gpx.name.removeSuffix(".gpx"), "description" to "Ridden in Spinlock",
        ), gpx.name + ".gz", zipped)
        var status = api(data, UPLOADS, stop, body, kind)
        val deadline = System.nanoTime() + patienceMs * 1_000_000
        while (true) {
            val error = status.optString("error").takeIf { !status.isNull("error") && it.isNotEmpty() }
            if (error != null) {
                if ("duplicate" in error.lowercase()) {
                    val found = Regex("activit(?:y|ies)\\D{0,3}(\\d+)").find(error)
                    throw StravaError("This ride is already on Strava.",
                        url = found?.let { ACTIVITY + it.groupValues[1] } ?: "https://www.strava.com/athlete/training")
                }
                val plain = error.replace(Regex("<[^>]+>"), "").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&amp;", "&")
                throw StravaError("Strava could not import the ride: $plain")
            }
            if (!status.isNull("activity_id") && status.optLong("activity_id") != 0L) return ACTIVITY + status.optLong("activity_id")
            // Strava asks for at most one status check a second.
            for (i in 0 until 20) {
                if (stop.get()) break
                Thread.sleep(100)
            }
            if (System.nanoTime() > deadline || stop.get()) {
                throw StravaError("Strava is still processing the ride. It should appear in your feed shortly.")
            }
            val id = status.optString("id_str").ifEmpty { status.get("id").toString() }
            status = api(data, "$UPLOADS/$id", stop, timeout = POLL_TIMEOUT_MS)
        }
    }
}
