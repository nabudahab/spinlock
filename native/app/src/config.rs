//! Rider settings in a small JSON file, atomic 0600 writes, and cross-process file locks.

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::json::{self, Value};
use crate::workouts::MAX_WATTS;

pub const FILE: &str = "config.json";
pub const FALLBACK_CDA: f64 = 0.32;

pub fn directory() -> PathBuf {
    if let Ok(override_dir) = std::env::var("SPINLOCK_CONFIG_DIR") {
        if !override_dir.is_empty() {
            return PathBuf::from(override_dir);
        }
    }
    #[cfg(target_os = "windows")]
    {
        let base = std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home_dir().join("AppData").join("Roaming"));
        return base.join("Spinlock");
    }
    #[cfg(target_os = "macos")]
    {
        return home_dir().join("Library").join("Application Support").join("Spinlock");
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        let base = std::env::var_os("XDG_CONFIG_HOME")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| home_dir().join(".config"));
        base.join("spinlock")
    }
}

fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn path() -> PathBuf {
    directory().join(FILE)
}

/// Replace `file` atomically with `text`, mode 0600 on Unix.
pub fn write_atomic(file: &Path, text: &str) -> Result<(), String> {
    if let Some(parent) = file.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
    }
    let parent = file.parent().unwrap_or_else(|| Path::new("."));
    let name = file.file_name().and_then(|n| n.to_str()).unwrap_or("file");
    let pid = std::process::id();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let staged = parent.join(format!("{name}.{pid}.{nanos}.tmp"));

    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut handle = opts.open(&staged).map_err(|e| format!("cannot stage {}: {e}", staged.display()))?;
    let write_res = handle.write_all(text.as_bytes()).and_then(|_| handle.sync_all());
    drop(handle);
    if let Err(e) = write_res {
        let _ = fs::remove_file(&staged);
        return Err(format!("cannot write {}: {e}", file.display()));
    }
    if let Err(e) = fs::rename(&staged, file) {
        let _ = fs::remove_file(&staged);
        return Err(format!("cannot replace {}: {e}", file.display()));
    }
    Ok(())
}

/// Exclusive cross-process lock guard held until dropped.
pub struct FileLock {
    _file: File,
}

#[cfg(unix)]
fn flock_file(file: &File, flags: i32) -> std::io::Result<()> {
    use std::os::unix::io::AsRawFd;
    let rc = unsafe { libc::flock(file.as_raw_fd(), flags) };
    if rc == 0 {
        Ok(())
    } else {
        Err(std::io::Error::last_os_error())
    }
}

pub fn locked(file: &Path) -> Result<FileLock, String> {
    if let Some(parent) = file.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
    }
    let lock_path = file.with_file_name(format!(
        "{}.lock",
        file.file_name().and_then(|n| n.to_str()).unwrap_or("spinlock")
    ));
    let handle = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&lock_path)
        .map_err(|e| format!("cannot open lock {}: {e}", lock_path.display()))?;
    #[cfg(unix)]
    flock_file(&handle, libc::LOCK_EX).map_err(|e| format!("cannot lock {}: {e}", lock_path.display()))?;
    Ok(FileLock { _file: handle })
}

pub fn only_instance() -> Result<FileLock, String> {
    let dir = directory();
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    let lock_path = dir.join("spinlock.lock");
    let handle = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&lock_path)
        .map_err(|e| format!("cannot open {}: {e}", lock_path.display()))?;
    #[cfg(unix)]
    {
        if let Err(e) = flock_file(&handle, libc::LOCK_EX | libc::LOCK_NB) {
            if e.kind() == std::io::ErrorKind::WouldBlock {
                return Err("Spinlock is already running. Close the other window first.".into());
            }
            return Err(format!("cannot lock {}: {e}", lock_path.display()));
        }
    }
    Ok(FileLock { _file: handle })
}

fn frontal_area(rider_kg: f64) -> f64 {
    0.0293 * 1.75_f64.powf(0.725) * rider_kg.powf(0.425) + 0.0604
}

pub fn estimate_cda(rider_kg: f64) -> f64 {
    FALLBACK_CDA * frontal_area(rider_kg) / frontal_area(75.0)
}

/// A Bluetooth sensor to connect again by itself.
#[derive(Clone, Debug, PartialEq)]
pub struct Sensor {
    pub name: String,
    pub address: String,
}

impl Sensor {
    fn read(data: &BTreeMap<String, Value>, key: &str) -> Option<Self> {
        let Some(Value::Object(map)) = data.get(key) else { return None };
        let text = |key: &str| map.get(key).and_then(Value::as_str).filter(|t| !t.is_empty()).map(str::to_string);
        let address = text("address")?;
        Some(Self { name: text("name").unwrap_or_else(|| address.clone()), address })
    }

    fn write(sensor: &Option<Self>) -> Value {
        let Some(s) = sensor else { return Value::Null };
        Value::Object([("name", &s.name), ("address", &s.address)].map(|(k, v)| (k.to_string(), Value::Str(v.clone()))).into())
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Settings {
    pub rider_kg: f64,
    pub bike_kg: f64,
    pub ftp: Option<i64>,
    pub cda: Option<f64>,
    pub trainer: Option<Sensor>,
    pub strap: Option<Sensor>,
}

impl Default for Settings {
    fn default() -> Self {
        Self { rider_kg: 75.0, bike_kg: 8.0, ftp: None, cda: None, trainer: None, strap: None }
    }
}

impl Settings {
    pub fn mass(&self) -> f64 {
        self.rider_kg + self.bike_kg
    }

    pub fn drag_area(&self) -> f64 {
        self.cda.unwrap_or_else(|| estimate_cda(self.rider_kg))
    }
}

pub fn check_f64(label: &str, unit: &str, low: f64, high: f64, optional: bool, raw: &str) -> Result<Option<f64>, String> {
    let text = raw.trim();
    if text.is_empty() {
        return if optional { Ok(None) } else { Err(format!("{label} needs a value.")) };
    }
    let n: f64 = text.parse().map_err(|_| format!("{label} must be a number."))?;
    if !n.is_finite() || n < low || n > high {
        return Err(format!("{label} must be a number from {low} to {high} {unit}."));
    }
    Ok(Some((n * 1000.0).round() / 1000.0))
}

pub fn check_ftp(raw: &str, optional: bool) -> Result<Option<i64>, String> {
    let text = raw.trim();
    if text.is_empty() {
        return if optional { Ok(None) } else { Err("FTP needs a value.".into()) };
    }
    let n: f64 = text.parse().map_err(|_| "FTP must be a number.".to_string())?;
    if !n.is_finite() || n < 1.0 || n > MAX_WATTS as f64 || n.fract() != 0.0 {
        return Err(format!("FTP must be a whole number from 1 to {MAX_WATTS} W."));
    }
    Ok(Some(n as i64))
}

fn read_raw(file: &Path) -> Result<BTreeMap<String, Value>, String> {
    let text = match fs::read_to_string(file) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(e) => return Err(format!("Cannot read settings {}: {e}. Fix or delete the file.", file.display())),
    };
    let val = json::parse(&text)
        .map_err(|e| format!("Cannot read settings {}: {e}. Fix or delete the file.", file.display()))?;
    match val {
        Value::Object(map) => Ok(map),
        _ => Err(format!("Settings {} must hold a JSON object. Fix or delete the file.", file.display())),
    }
}

pub fn load() -> Result<Settings, String> {
    let file = path();
    let data = read_raw(&file)?;
    let mut s = Settings { trainer: Sensor::read(&data, "trainer"), strap: Sensor::read(&data, "strap"), ..Settings::default() };
    if let Some(v) = data.get("rider_kg") {
        let n = v.as_f64().ok_or_else(|| format!("Rider weight must be a number. Fix it in {}.", file.display()))?;
        if !n.is_finite() || !(25.0..=250.0).contains(&n) {
            return Err(format!("Rider weight must be a number from 25 to 250 kg. Fix it in {}.", file.display()));
        }
        s.rider_kg = (n * 1000.0).round() / 1000.0;
    }
    if let Some(v) = data.get("bike_kg") {
        let n = v.as_f64().ok_or_else(|| format!("Bike weight must be a number. Fix it in {}.", file.display()))?;
        if !n.is_finite() || !(3.0..=40.0).contains(&n) {
            return Err(format!("Bike weight must be a number from 3 to 40 kg. Fix it in {}.", file.display()));
        }
        s.bike_kg = (n * 1000.0).round() / 1000.0;
    }
    if let Some(v) = data.get("ftp") {
        if *v != Value::Null {
            let n = v.as_i64().ok_or_else(|| format!("FTP must be a whole number. Fix it in {}.", file.display()))?;
            if !(1..=MAX_WATTS).contains(&n) {
                return Err(format!("FTP must be a whole number from 1 to {MAX_WATTS} W. Fix it in {}.", file.display()));
            }
            s.ftp = Some(n);
        }
    }
    if let Some(v) = data.get("cda") {
        if *v != Value::Null {
            let n = v.as_f64().ok_or_else(|| format!("CdA must be a number. Fix it in {}.", file.display()))?;
            if !n.is_finite() || !(0.1..=1.0).contains(&n) {
                return Err(format!("CdA must be a number from 0.1 to 1 m². Fix it in {}.", file.display()));
            }
            s.cda = Some((n * 1000.0).round() / 1000.0);
        }
    }
    Ok(s)
}

pub fn save(settings: &Settings) -> Result<PathBuf, String> {
    let file = path();
    let mut data = read_raw(&file).unwrap_or_default();
    data.insert("rider_kg".into(), Value::Num(settings.rider_kg));
    data.insert("bike_kg".into(), Value::Num(settings.bike_kg));
    data.insert("ftp".into(), settings.ftp.map(|v| Value::Num(v as f64)).unwrap_or(Value::Null));
    data.insert("cda".into(), settings.cda.map(Value::Num).unwrap_or(Value::Null));
    data.insert("trainer".into(), Sensor::write(&settings.trainer));
    data.insert("strap".into(), Sensor::write(&settings.strap));
    write_atomic(&file, &(Value::Object(data).to_json_pretty() + "\n"))?;
    Ok(file)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn estimate_cda_at_75kg_matches_fallback() {
        assert!((estimate_cda(75.0) - FALLBACK_CDA).abs() < 1e-12);
        assert!(estimate_cda(90.0) > FALLBACK_CDA);
        assert!(estimate_cda(60.0) < FALLBACK_CDA);
    }

    #[test]
    fn sensors_read_back_as_written() {
        let kickr = Some(Sensor { name: "KICKR \"5\"".into(), address: "AA:BB".into() });
        let text = Value::Object([("trainer".to_string(), Sensor::write(&kickr)), ("strap".to_string(), Sensor::write(&None))].into()).to_json_pretty();
        let Ok(Value::Object(data)) = json::parse(&text) else { panic!("{text}") };
        assert_eq!((Sensor::read(&data, "trainer"), Sensor::read(&data, "strap")), (kickr, None));
    }
}
