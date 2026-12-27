//! Upload finished rides to Strava through the rider's own Strava API application.

use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ureq::tls::{RootCerts, TlsConfig, TlsProvider};

use crate::config;
use crate::json::{self, Value};

pub const FILE: &str = "strava.json";
pub const APP_PAGE: &str = "https://www.strava.com/settings/api";
pub const AUTHORIZE: &str = "https://www.strava.com/oauth/authorize";
pub const TOKEN: &str = "https://www.strava.com/oauth/token";
pub const REVOKE: &str = "https://www.strava.com/oauth/revoke";
pub const UPLOADS: &str = "https://www.strava.com/api/v3/uploads";
pub const ACTIVITIES: &str = "https://www.strava.com/api/v3/activities";
pub const ACTIVITY: &str = "https://www.strava.com/activities/";
const SCOPE: &str = "read,activity:write";
const TIMEOUT: Duration = Duration::from_secs(60);
const POLL_TIMEOUT: Duration = Duration::from_secs(15);
const RELINK: &str = "Strava no longer accepts Spinlock's access. Run spinlock --strava-link again.";
const UPLOAD_BOX: &str = "Keep the \"Upload your activities from Spinlock to Strava\" box ticked.";

#[derive(Debug, Clone)]
pub struct StravaError {
    pub message: String,
    pub status: Option<u16>,
    pub url: Option<String>,
}

impl StravaError {
    pub fn msg(message: impl Into<String>) -> Self {
        Self { message: message.into(), status: None, url: None }
    }
}

impl std::fmt::Display for StravaError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

pub fn path() -> PathBuf {
    config::directory().join(FILE)
}

pub fn load() -> Result<BTreeMap<String, Value>, StravaError> {
    let file = path();
    let text = match fs::read_to_string(&file) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(e) => return Err(StravaError::msg(format!("Cannot read {}: {e}. Delete it and set up Strava again.", file.display()))),
    };
    let val = json::parse(&text)
        .map_err(|e| StravaError::msg(format!("Cannot read {}: {e}. Delete it and set up Strava again.", file.display())))?;
    match val {
        Value::Object(map) => Ok(map),
        _ => Err(StravaError::msg(format!("{} must hold a JSON object. Delete it and set up Strava again.", file.display()))),
    }
}

pub fn save(data: &BTreeMap<String, Value>) -> Result<PathBuf, StravaError> {
    let file = path();
    let text = Value::Object(data.clone()).to_json_pretty() + "\n";
    config::write_atomic(&file, &text).map_err(StravaError::msg)?;
    Ok(file)
}

pub fn linked(data: &BTreeMap<String, Value>) -> bool {
    data.get("refresh_token").and_then(Value::as_str).is_some_and(|s| !s.is_empty())
}

pub fn wants_upload(demo: bool) -> bool {
    if demo {
        return false;
    }
    match load() {
        Err(_) => true,
        Ok(data) => linked(&data) && data.get("auto_upload").and_then(Value::as_bool).unwrap_or(true),
    }
}

pub fn check_client_id(text: &str) -> Result<String, String> {
    let s = text.trim();
    if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err("The Client ID is the number shown under My API Application.".into());
    }
    Ok(s.to_string())
}

pub fn check_secret(text: &str) -> Result<String, String> {
    let s = text.trim();
    if s.len() < 20 || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("The Client Secret is a long string of letters a-f and digits. Copy it from the API page.".into());
    }
    Ok(s.to_ascii_lowercase())
}

pub fn set_app(client_id: &str, client_secret: &str) -> Result<BTreeMap<String, Value>, StravaError> {
    let cid = check_client_id(client_id).map_err(StravaError::msg)?;
    let sec = check_secret(client_secret).map_err(StravaError::msg)?;
    let _lock = config::locked(&path()).map_err(StravaError::msg)?;
    let mut data = load()?;
    let same = data.get("client_id").and_then(Value::as_str) == Some(cid.as_str())
        && data.get("client_secret").and_then(Value::as_str) == Some(sec.as_str());
    if !same {
        let auto = data.get("auto_upload").and_then(Value::as_bool).unwrap_or(true);
        data.clear();
        data.insert("auto_upload".into(), Value::Bool(auto));
    }
    data.insert("client_id".into(), Value::Str(cid));
    data.insert("client_secret".into(), Value::Str(sec));
    save(&data)?;
    Ok(data)
}

pub fn forget() -> Result<(), StravaError> {
    let _lock = config::locked(&path()).map_err(StravaError::msg)?;
    let _ = fs::remove_file(path());
    Ok(())
}

fn rand_hex(bytes: usize) -> Result<String, StravaError> {
    let mut random = vec![0; bytes];
    getrandom::fill(&mut random).map_err(|e| StravaError::msg(format!("Cannot generate a Strava request ID: {e}")))?;
    Ok(random.iter().map(|byte| format!("{byte:02x}")).collect())
}

fn url_encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

fn url_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'+' {
            out.push(b' ');
            i += 1;
        } else if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Some(hex) = s.get(i + 1..i + 3).and_then(|pair| u8::from_str_radix(pair, 16).ok()) {
                out.push(hex);
                i += 3;
                continue;
            }
            out.push(b'%');
            i += 1;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn parse_query(q: &str) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    for pair in q.split('&').filter(|p| !p.is_empty()) {
        let (k, v) = pair.split_once('=').unwrap_or((pair, ""));
        out.insert(url_decode(k), url_decode(v));
    }
    out
}

fn encode_form(fields: &[(&str, &str)]) -> String {
    fields
        .iter()
        .map(|(k, v)| format!("{}={}", url_encode(k), url_encode(v)))
        .collect::<Vec<_>>()
        .join("&")
}

fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = chunk.get(1).copied().unwrap_or(0) as u32;
        let b2 = chunk.get(2).copied().unwrap_or(0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 63) as usize] as char);
        out.push(TABLE[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 { TABLE[((n >> 6) & 63) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { TABLE[(n & 63) as usize] as char } else { '=' });
    }
    out
}

fn gzip_compress(data: &[u8]) -> Vec<u8> {
    let deflated = miniz_oxide::deflate::compress_to_vec(data, 6);
    let mut out = Vec::with_capacity(18 + deflated.len());
    out.extend_from_slice(&[0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 3]);
    out.extend_from_slice(&deflated);
    let crc = crc32(data);
    out.extend_from_slice(&crc.to_le_bytes());
    out.extend_from_slice(&(data.len() as u32).to_le_bytes());
    out
}

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            crc = if crc & 1 != 0 { (crc >> 1) ^ 0xEDB8_8320 } else { crc >> 1 };
        }
    }
    !crc
}

pub fn multipart(fields: &[(&str, &str)], filename: &str, content: &[u8]) -> Result<(Vec<u8>, String), StravaError> {
    let boundary = format!("spinlock-{}", rand_hex(16)?);
    let mut body = Vec::with_capacity(content.len() + 512);
    for (name, value) in fields {
        body.extend_from_slice(
            format!("--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").as_bytes(),
        );
    }
    let clean_name = filename.replace('"', "");
    body.extend_from_slice(
        format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{clean_name}\"\r\n\
             Content-Type: application/octet-stream\r\n\r\n"
        )
        .as_bytes(),
    );
    body.extend_from_slice(content);
    body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
    Ok((body, format!("multipart/form-data; boundary={boundary}")))
}

fn http_agent(timeout: Duration) -> ureq::Agent {
    let tls = TlsConfig::builder()
        .provider(TlsProvider::NativeTls)
        .root_certs(RootCerts::PlatformVerifier)
        .build();
    ureq::Agent::config_builder()
        .tls_config(tls)
        .timeout_global(Some(timeout))
        .http_status_as_error(false)
        .build()
        .into()
}

fn http_call(
    method: &str,
    url: &str,
    body: Option<&[u8]>,
    content_type: Option<&str>,
    token: Option<&str>,
    basic: Option<(&str, &str)>,
    timeout: Duration,
) -> Result<Value, StravaError> {
    let agent = http_agent(timeout);
    let auth = if let Some(t) = token {
        Some(format!("Bearer {t}"))
    } else {
        basic.map(|(u, p)| format!("Basic {}", base64_encode(format!("{u}:{p}").as_bytes())))
    };

    let response = match method {
        "GET" => {
            let mut req = agent.get(url).header("Accept", "application/json");
            if let Some(a) = &auth {
                req = req.header("Authorization", a);
            }
            req.call()
        }
        "POST" => {
            let mut req = agent.post(url).header("Accept", "application/json");
            if let Some(ct) = content_type {
                req = req.header("Content-Type", ct);
            }
            if let Some(a) = &auth {
                req = req.header("Authorization", a);
            }
            req.send(body.unwrap_or(&[]))
        }
        "PUT" => {
            let mut req = agent.put(url).header("Accept", "application/json");
            if let Some(ct) = content_type {
                req = req.header("Content-Type", ct);
            }
            if let Some(a) = &auth {
                req = req.header("Authorization", a);
            }
            req.send(body.unwrap_or(&[]))
        }
        _ => return Err(StravaError::msg(format!("Unsupported HTTP method: {method}"))),
    }
    .map_err(|e| StravaError::msg(format!("Could not reach Strava ({e}). Check the internet connection.")))?;

    let status = response.status().as_u16();
    let text = response
        .into_body()
        .read_to_string()
        .map_err(|e| StravaError::msg(format!("Could not read Strava reply ({e}).")))?;
    if status >= 400 {
        return Err(refused_error(status, &text));
    }
    if text.trim().is_empty() {
        return Ok(Value::Object(BTreeMap::new()));
    }
    json::parse(&text).map_err(|_| StravaError::msg("Strava sent a reply Spinlock cannot read. Try again later."))
}

fn refused_error(status: u16, body: &str) -> StravaError {
    if status == 429 {
        return StravaError {
            message: "Strava's rate limit for your API application is used up. \
                      Try again in 15 minutes, or tomorrow if the daily limit is reached."
                .into(),
            status: Some(429),
            url: None,
        };
    }
    if status >= 500 {
        return StravaError {
            message: format!("Strava is having trouble (HTTP {status}). Try again later."),
            status: Some(status),
            url: None,
        };
    }
    let detail = json::parse(body)
        .ok()
        .and_then(|v| v.get("message").and_then(Value::as_str).map(str::to_string))
        .unwrap_or_else(|| body.chars().take(120).collect());
    StravaError {
        message: format!("Strava refused the request (HTTP {status}: {detail})."),
        status: Some(status),
        url: None,
    }
}

fn extract_tokens(reply: &Value) -> Result<(String, String, i64), StravaError> {
    let access = reply.get("access_token").and_then(Value::as_str);
    let refresh = reply.get("refresh_token").and_then(Value::as_str);
    let expires = reply.get("expires_at").and_then(Value::as_i64);
    match (access, refresh, expires) {
        (Some(a), Some(r), Some(e)) if !a.is_empty() && !r.is_empty() && e > 0 => Ok((a.to_string(), r.to_string(), e)),
        _ => Err(StravaError::msg("Strava sent a reply Spinlock cannot read. Try again later.")),
    }
}

pub fn access_token(data: &mut BTreeMap<String, Value>, refresh: bool) -> Result<String, StravaError> {
    if !linked(data) {
        return Err(StravaError::msg("Strava is not connected. Run spinlock --strava-link."));
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as i64;
    let expires_at = data.get("expires_at").and_then(Value::as_i64).unwrap_or(0);
    if refresh || expires_at < now + 600 || data.get("access_token").and_then(Value::as_str).is_none_or(str::is_empty) {
        let cid = data.get("client_id").and_then(Value::as_str).unwrap_or("").to_string();
        let sec = data.get("client_secret").and_then(Value::as_str).unwrap_or("").to_string();
        let rt = data.get("refresh_token").and_then(Value::as_str).unwrap_or("").to_string();
        let login_id = data.get("login").and_then(Value::as_str).map(str::to_string);
        let form = encode_form(&[
            ("client_id", &cid),
            ("client_secret", &sec),
            ("grant_type", "refresh_token"),
            ("refresh_token", &rt),
        ]);
        let reply = match http_call(
            "POST",
            TOKEN,
            Some(form.as_bytes()),
            Some("application/x-www-form-urlencoded"),
            None,
            None,
            TIMEOUT,
        ) {
            Ok(r) => r,
            Err(exc) => {
                if !matches!(exc.status, Some(400 | 401)) {
                    return Err(exc);
                }
                if let Ok(current) = load() {
                    if linked(&current)
                        && current.get("login").and_then(Value::as_str).map(str::to_string) == login_id
                        && current.get("refresh_token").and_then(Value::as_str) != Some(rt.as_str())
                    {
                        for k in ["access_token", "refresh_token", "expires_at"] {
                            if let Some(v) = current.get(k) {
                                data.insert(k.into(), v.clone());
                            }
                        }
                        return Ok(data.get("access_token").and_then(Value::as_str).unwrap_or("").to_string());
                    }
                }
                return Err(StravaError { message: RELINK.into(), status: Some(401), url: None });
            }
        };
        let (a, r, e) = extract_tokens(&reply)?;
        data.insert("access_token".into(), Value::Str(a.clone()));
        data.insert("refresh_token".into(), Value::Str(r.clone()));
        data.insert("expires_at".into(), Value::Num(e as f64));
        let _lock = config::locked(&path()).map_err(StravaError::msg)?;
        if let Ok(mut current) = load() {
            if linked(&current)
                && current.get("login").and_then(Value::as_str).map(str::to_string) == login_id
                && current.get("refresh_token").and_then(Value::as_str) == Some(rt.as_str())
            {
                current.insert("access_token".into(), Value::Str(a));
                current.insert("refresh_token".into(), Value::Str(r));
                current.insert("expires_at".into(), Value::Num(e as f64));
                save(&current)?;
            }
        }
    }
    Ok(data.get("access_token").and_then(Value::as_str).unwrap_or("").to_string())
}

fn api_call(
    data: &mut BTreeMap<String, Value>,
    method: &str,
    url: &str,
    body: Option<&[u8]>,
    kind: Option<&str>,
    stop: Option<&AtomicBool>,
    timeout: Duration,
) -> Result<Value, StravaError> {
    let token = access_token(data, false)?;
    if stop.is_some_and(|s| s.load(Ordering::Relaxed)) {
        return Err(StravaError::msg("Stopped waiting for Strava."));
    }
    match http_call(method, url, body, kind, Some(&token), None, timeout) {
        Ok(v) => return Ok(v),
        Err(exc) if exc.status != Some(401) || stop.is_some_and(|s| s.load(Ordering::Relaxed)) => return Err(exc),
        Err(_) => {}
    }
    let token = access_token(data, true)?;
    if stop.is_some_and(|s| s.load(Ordering::Relaxed)) {
        return Err(StravaError::msg("Stopped waiting for Strava."));
    }
    http_call(method, url, body, kind, Some(&token), None, timeout).map_err(|exc| {
        if exc.status == Some(401) {
            StravaError { message: format!("{RELINK} {UPLOAD_BOX}"), status: Some(401), url: None }
        } else {
            exc
        }
    })
}

pub fn disconnect() -> Result<BTreeMap<String, Value>, StravaError> {
    let detached = {
        let _lock = config::locked(&path()).map_err(StravaError::msg)?;
        let mut data = load()?;
        if !linked(&data) {
            return Ok(data);
        }
        let copy = data.clone();
        for k in ["access_token", "refresh_token", "expires_at", "athlete", "login"] {
            data.remove(k);
        }
        save(&data)?;
        copy
    };
    let cid = detached.get("client_id").and_then(Value::as_str).unwrap_or("");
    let sec = detached.get("client_secret").and_then(Value::as_str).unwrap_or("");
    let rt = detached.get("refresh_token").and_then(Value::as_str).unwrap_or("");
    let form = encode_form(&[("token", rt), ("token_type_hint", "refresh_token")]);
    http_call(
        "POST",
        REVOKE,
        Some(form.as_bytes()),
        Some("application/x-www-form-urlencoded"),
        None,
        Some((cid, sec)),
        TIMEOUT,
    )
    .map_err(|e| StravaError::msg(format!(
        "Strava disconnected on this device. Revocation was not confirmed ({e}). Check https://www.strava.com/settings/apps."
    )))?;
    load()
}

/// Extract the `<trk><name>...</name>` from a Spinlock GPX file.
pub fn ride_name(gpx: &Path) -> Option<String> {
    let text = fs::read_to_string(gpx).ok()?;
    let trk = text.find("<trk>")?;
    let after_trk = &text[trk + 5..];
    let limit = after_trk.find("<trkpt").unwrap_or(after_trk.len());
    let header = &after_trk[..limit];
    let n0 = header.find("<name>")?;
    let rest = &header[n0 + 6..];
    let n1 = rest.find("</name>")?;
    Some(
        rest[..n1]
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&amp;", "&"),
    )
}

pub fn upload(gpx: &Path, patience: Duration, stop: Option<&AtomicBool>) -> Result<String, StravaError> {
    if gpx.with_extension("spin").exists() {
        return Err(StravaError::msg(
            "This ride is saved for later and can still be resumed. Finish it first \
             (press F during the ride).",
        ));
    }
    let name = ride_name(gpx);
    let Some(ride_title) = name.as_deref().and_then(|n| n.strip_prefix("Virtual ride - ")) else {
        let msg = if name.as_deref().is_some_and(|n| n.starts_with("Demo - ")) {
            "Demo rides use simulated sensors, so Spinlock never uploads them to Strava.".to_string()
        } else {
            format!(
                "{} is not a ride Spinlock recorded from a trainer.",
                gpx.file_name().and_then(|n| n.to_str()).unwrap_or("file")
            )
        };
        return Err(StravaError::msg(msg));
    };
    let mut data = load()?;
    if !linked(&data) {
        return Err(StravaError::msg("Strava is not connected. Run spinlock --strava-link."));
    }
    let raw = fs::read(gpx).map_err(|e| StravaError::msg(format!("Cannot read {}: {e}", gpx.display())))?;
    let gz = gzip_compress(&raw);
    let stem = gpx.file_stem().and_then(|s| s.to_str()).unwrap_or("spinlock");
    let fname = format!("{}.gz", gpx.file_name().and_then(|s| s.to_str()).unwrap_or("ride.gpx"));
    let (body, kind) = multipart(
        &[
            ("data_type", "gpx.gz"),
            ("name", ride_title),
            ("trainer", "1"),
            ("activity_type", "VirtualRide"),
            ("sport_type", "VirtualRide"),
            ("external_id", stem),
            ("description", "Ridden in Spinlock"),
        ],
        &fname,
        &gz,
    )?;
    let mut status = api_call(&mut data, "POST", UPLOADS, Some(&body), Some(&kind), stop, TIMEOUT)?;
    let deadline = Instant::now() + patience;
    loop {
        if let Some(err) = status.get("error").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            if err.to_ascii_lowercase().contains("duplicate") {
                let digits = err
                    .split(|c: char| !c.is_ascii_digit())
                    .filter(|s| s.len() >= 5)
                    .last();
                let url = digits
                    .map(|id| format!("{ACTIVITY}{id}"))
                    .unwrap_or_else(|| "https://www.strava.com/athlete/training".into());
                return Ok(url);
            }
            return Err(StravaError::msg(format!("Strava could not import the ride: {err}")));
        }
        if let Some(activity_id) = status.get("activity_id").and_then(Value::as_i64) {
            let url = format!("{ACTIVITY}{activity_id}");
            // Explicitly set VirtualRide + trainer on the created activity so GPX coordinates
            // never cause Strava to classify it as an outdoor Ride.
            let payload = br#"{"sport_type":"VirtualRide","trainer":true}"#;
            if let Err(exc) = api_call(
                &mut data,
                "PUT",
                &format!("{ACTIVITIES}/{activity_id}"),
                Some(payload),
                Some("application/json"),
                None,
                POLL_TIMEOUT,
            ) {
                return Err(StravaError {
                    message: format!(
                        "Uploaded to Strava, but could not mark it as a Virtual Ride ({exc}). \
                         Change its sport type on Strava so it stays off outdoor leaderboards."
                    ),
                    status: exc.status,
                    url: Some(url),
                });
            }
            return Ok(url);
        }
        if Instant::now() > deadline || stop.is_some_and(|s| s.load(Ordering::Relaxed)) {
            return Err(StravaError::msg(
                "Strava is still processing the ride. It should appear in your feed shortly.",
            ));
        }
        std::thread::sleep(Duration::from_secs(2));
        let upload_id = status
            .get("id_str")
            .and_then(Value::as_str)
            .map(str::to_string)
            .or_else(|| status.get("id").and_then(Value::as_i64).map(|v| v.to_string()))
            .ok_or_else(|| StravaError::msg("Strava did not return an upload id."))?;
        status = api_call(&mut data, "GET", &format!("{UPLOADS}/{upload_id}"), None, None, stop, POLL_TIMEOUT)?;
    }
}

pub struct Login {
    data: BTreeMap<String, Value>,
    pub state: String,
    pub url: String,
    listener: TcpListener,
    reply: Option<String>,
}

impl Login {
    pub fn start(data: BTreeMap<String, Value>) -> Result<Self, StravaError> {
        let cid = data.get("client_id").and_then(Value::as_str).unwrap_or("");
        let sec = data.get("client_secret").and_then(Value::as_str).unwrap_or("");
        if cid.is_empty() || sec.is_empty() {
            return Err(StravaError::msg(
                "Enter your Strava API application's Client ID and Client Secret first.",
            ));
        }
        let listener = TcpListener::bind("127.0.0.1:0")
            .map_err(|e| StravaError::msg(format!("Cannot listen on localhost: {e}")))?;
        listener.set_nonblocking(true).ok();
        let port = listener.local_addr().map_err(|e| StravaError::msg(e.to_string()))?.port();
        let state = rand_hex(16)?;
        let redirect_uri = format!("http://127.0.0.1:{port}/strava");
        let query = encode_form(&[
            ("client_id", cid),
            ("redirect_uri", &redirect_uri),
            ("response_type", "code"),
            ("approval_prompt", "auto"),
            ("scope", SCOPE),
            ("state", &state),
        ]);
        let url = format!("{AUTHORIZE}?{query}");
        Ok(Self { data, state, url, listener, reply: None })
    }

    pub fn poll(&mut self) -> Option<String> {
        if let Some(r) = &self.reply {
            return Some(r.clone());
        }
        if let Ok((mut stream, _)) = self.listener.accept() {
            let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
            let mut buf = [0u8; 4096];
            let n = stream.read(&mut buf).unwrap_or(0);
            let req = String::from_utf8_lossy(&buf[..n]);
            let target = req.lines().next().and_then(|l| l.split_whitespace().nth(1)).unwrap_or("/");
            let (req_path, query_str) = target.split_once('?').unwrap_or((target, ""));
            let q = parse_query(query_str);
            let found = req_path == "/strava"
                && (q.contains_key("code") || q.contains_key("error"))
                && q.get("state").map(String::as_str) == Some(self.state.as_str());
            if found {
                self.reply = Some(query_str.to_string());
            }
            let (status, body) = if found {
                ("200 OK", "<h1>Spinlock received Strava's answer</h1><p>Close this tab and return to Spinlock.</p>")
            } else {
                ("404 Not Found", "<h1>Spinlock</h1><p>Waiting for Strava.</p>")
            };
            let resp = format!(
                "HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(resp.as_bytes());
        }
        self.reply.clone()
    }

    pub fn finish(&mut self, answer: &str) -> Result<BTreeMap<String, Value>, StravaError> {
        let trimmed = answer.trim();
        let query_str = trimmed.split_once('?').map_or(trimmed, |(_, q)| q);
        let q = parse_query(query_str);
        if q.contains_key("error") {
            return Err(StravaError::msg("Strava access was not granted. Select Connect and choose Authorize."));
        }
        let code = q
            .get("code")
            .filter(|s| !s.is_empty())
            .ok_or_else(|| StravaError::msg("Paste the whole address from the browser. It contains code=."))?;
        if q.get("state").map(String::as_str) != Some(self.state.as_str()) {
            return Err(StravaError::msg("That address belongs to an older Connect attempt. Use the newest one."));
        }
        if let Some(scope) = q.get("scope") {
            if !scope.split(|c: char| c == ',' || c.is_whitespace()).any(|s| s == "activity:write") {
                return Err(StravaError::msg(format!(
                    "Strava did not grant permission to upload rides. Connect again. {UPLOAD_BOX}"
                )));
            }
        }
        let cid = self.data.get("client_id").and_then(Value::as_str).unwrap_or("").to_string();
        let sec = self.data.get("client_secret").and_then(Value::as_str).unwrap_or("").to_string();
        let form = encode_form(&[
            ("client_id", &cid),
            ("client_secret", &sec),
            ("code", code),
            ("grant_type", "authorization_code"),
        ]);
        let reply = http_call(
            "POST",
            TOKEN,
            Some(form.as_bytes()),
            Some("application/x-www-form-urlencoded"),
            None,
            None,
            TIMEOUT,
        )
        .map_err(|exc| {
            if matches!(exc.status, Some(400 | 401)) {
                StravaError {
                    message: format!(
                        "Strava rejected the approval. Check the Client ID and Client Secret on {APP_PAGE} and connect again."
                    ),
                    status: exc.status,
                    url: None,
                }
            } else {
                exc
            }
        })?;
        let (access, refresh, expires) = extract_tokens(&reply)?;
        let athlete = reply.get("athlete");
        let first = athlete.and_then(|a| a.get("firstname")).and_then(Value::as_str).unwrap_or("");
        let last = athlete.and_then(|a| a.get("lastname")).and_then(Value::as_str).unwrap_or("");
        let name = format!("{first} {last}").trim().to_string();
        let _lock = config::locked(&path()).map_err(StravaError::msg)?;
        let mut current = load()?;
        if current.get("client_id").and_then(Value::as_str) != Some(cid.as_str())
            || current.get("client_secret").and_then(Value::as_str) != Some(sec.as_str())
        {
            return Err(StravaError::msg("The app keys changed while connecting. Select Connect again."));
        }
        let auto = current.get("auto_upload").and_then(Value::as_bool).unwrap_or(true);
        current.insert("access_token".into(), Value::Str(access));
        current.insert("refresh_token".into(), Value::Str(refresh));
        current.insert("expires_at".into(), Value::Num(expires as f64));
        current.insert("athlete".into(), Value::Str(if name.is_empty() { "your Strava account".into() } else { name }));
        current.insert("login".into(), Value::Str(rand_hex(8)?));
        current.insert("auto_upload".into(), Value::Bool(auto));
        save(&current)?;
        self.data = current.clone();
        Ok(current)
    }
}

pub fn open_browser(url: &str) -> bool {
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open").arg(url).spawn().is_ok()
    }
    #[cfg(target_os = "windows")]
    {
        std::process::Command::new("cmd").args(["/C", "start", "", url]).spawn().is_ok()
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        if std::env::var_os("DISPLAY").is_none() && std::env::var_os("WAYLAND_DISPLAY").is_none() {
            return false;
        }
        std::process::Command::new("xdg-open").arg(url).spawn().is_ok()
    }
}

pub fn link_terminal() -> Result<(), StravaError> {
    let data = load()?;
    println!(
        "Spinlock uploads rides through your own Strava API application.\n\
         1. Open {APP_PAGE} and create an application (a Strava subscription is needed).\n\
            Any name works. Category: Training. Website: http://localhost\n\
         2. Set Authorization Callback Domain to: localhost\n\
         3. Copy the Client ID and Client Secret below. They are saved in {} (mode 0600).",
        path().display()
    );
    let existing_id = data.get("client_id").and_then(Value::as_str).unwrap_or("");
    let existing_sec = data.get("client_secret").and_then(Value::as_str).unwrap_or("");
    let cid = prompt(&format!("Client ID [{existing_id}] > "));
    let cid = if cid.is_empty() { existing_id.to_string() } else { cid };
    let sec = prompt("Client Secret (Enter keeps the saved one) > ");
    let sec = if sec.is_empty() { existing_sec.to_string() } else { sec };
    let data = set_app(&cid, &sec)?;
    let mut login = Login::start(data)?;
    println!("\nOpen this address, sign in and choose Authorize. {UPLOAD_BOX}\n\n  {}\n", login.url);
    let mut reply = None;
    if open_browser(&login.url) {
        println!("Waiting for the browser (up to 2 minutes)...");
        let deadline = Instant::now() + Duration::from_secs(120);
        while Instant::now() < deadline {
            if let Some(r) = login.poll() {
                reply = Some(r);
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }
    let answer = match reply {
        Some(r) => r,
        None => {
            println!("On another device the last page will not load. That is expected: copy its address.");
            prompt("Paste the address from the browser > ")
        }
    };
    let saved = login.finish(&answer)?;
    let who = saved.get("athlete").and_then(Value::as_str).unwrap_or("your Strava account");
    let auto = saved.get("auto_upload").and_then(Value::as_bool).unwrap_or(true);
    let status = if auto { "Finished rides upload automatically." } else { "Automatic uploads are off." };
    println!("Connected as {who}. {status}");
    Ok(())
}

fn prompt(label: &str) -> String {
    print!("{label}");
    let _ = std::io::stdout().flush();
    let mut line = String::new();
    let _ = std::io::stdin().read_line(&mut line);
    line.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_use_the_compiled_tls_provider_and_system_roots() {
        let agent = http_agent(TIMEOUT);
        let tls = agent.config().tls_config();
        assert!(matches!(tls.provider(), TlsProvider::NativeTls));
        assert!(matches!(tls.root_certs(), RootCerts::PlatformVerifier));
    }

    #[test]
    fn refuses_empty_tokens_before_saving_them() {
        let data = json::parse(r#"{"access_token":"abc","refresh_token":"","expires_at":2000000000}"#).unwrap();
        assert!(extract_tokens(&data).is_err());
    }

    #[test]
    fn handles_unicode_in_an_incomplete_escape() {
        assert_eq!(url_decode("A%20B+%雪"), "A B %雪");
    }

    #[test]
    fn gzip_round_trip_with_engine_gunzip() {
        let sample = b"<gpx><trk><name>Virtual ride - Kerber</name><type>VirtualRide</type></trk></gpx>";
        let compressed = gzip_compress(sample);
        let back = spinlock_engine::gzip::gunzip(&compressed).unwrap();
        assert_eq!(back, sample);
    }
}
