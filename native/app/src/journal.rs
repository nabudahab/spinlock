//! Compact, crash-safe ride journal (`.spin`), byte-compatible with Python Spinlock journals.

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use spinlock_engine::terrain::{make_route, Route};
use spinlock_engine::workout::{Step, Workout};
use spinlock_engine::Ride;

use crate::config::FALLBACK_CDA;
use crate::gpx::GpxLog;
use crate::json::{self, Value};
use crate::time_util::Timestamp;

pub const MAGIC: &[u8] = b"SPNL\x01";
pub const SUFFIX: &str = ".spin";
pub const RECORD_SIZE: usize = 24;
const SYNC: u8 = 0xA5;
const SEGMENT: u8 = 1;
const MISSING8: u8 = 0xFF;
const MISSING16: u16 = 0xFFFF;
const MAX_HEADER: usize = 4 << 20;
const SYNC_EVERY: usize = 30;
pub const MAX_WALL_SECS: f64 = (0xFFFF_FFFFu32 as f64) / 1000.0 - 7.0 * 86_400.0;
const EDITABLE: &[&str] = &["ftp", "mass", "cda", "from_settings"];

#[derive(Clone, Debug)]
pub struct Sample {
    pub wall: f64,
    pub elapsed: f64,
    pub distance: f64,
    pub gain: f64,
    pub speed: f64,
    pub watts: Option<i64>,
    pub cadence: Option<i64>,
    pub hr: Option<i64>,
    pub segment: bool,
}

#[derive(Clone, Debug)]
pub struct Journal {
    pub path: PathBuf,
    pub settings: BTreeMap<String, Value>,
    pub samples: Vec<Sample>,
    pub body: usize,
}

impl Journal {
    pub fn start(&self) -> Result<Timestamp, String> {
        let s = self.settings.get("start").and_then(Value::as_str).ok_or("journal missing start")?;
        Timestamp::parse_iso(s)
    }

    pub fn gpx(&self) -> PathBuf {
        let name = self.settings.get("gpx").and_then(Value::as_str).unwrap_or("ride.gpx");
        self.path.with_file_name(name)
    }

    pub fn name(&self) -> &str {
        self.settings.get("name").and_then(Value::as_str).unwrap_or("Ride")
    }

    /// The course, by its present name: rides saved by version 0.1 use the older ones.
    pub fn route_slug(&self) -> &str {
        match self.settings.get("route").and_then(Value::as_str).unwrap_or("kerber") {
            "urban-sprawl" => "late-for-class",
            "rolling" => "random",
            slug => slug,
        }
    }

    pub fn seed(&self) -> i64 {
        self.settings.get("seed").and_then(Value::as_i64).unwrap_or(0)
    }

    pub fn demo(&self) -> bool {
        self.settings.get("demo").and_then(Value::as_bool).unwrap_or(true)
    }

    pub fn ftp(&self) -> Option<i64> {
        self.settings.get("ftp").and_then(Value::as_i64)
    }

    pub fn mass(&self) -> f64 {
        self.settings.get("mass").and_then(Value::as_f64).unwrap_or(83.0)
    }

    pub fn cda(&self) -> f64 {
        self.settings.get("cda").and_then(Value::as_f64).unwrap_or(FALLBACK_CDA)
    }

    pub fn trainer(&self) -> Option<String> {
        self.settings.get("trainer").and_then(Value::as_str).map(str::to_string)
    }

    pub fn hr(&self) -> Option<String> {
        self.settings.get("hr").and_then(Value::as_str).map(str::to_string)
    }

    pub fn source(&self) -> Option<String> {
        self.settings.get("source").and_then(Value::as_str).map(str::to_string)
    }

    pub fn workout(&self) -> Option<Workout> {
        let saved = self.settings.get("workout")?.as_obj()?;
        let name = saved.get("name")?.as_str()?;
        let raw_steps = saved.get("steps")?.as_array()?;
        let mut steps = Vec::with_capacity(raw_steps.len());
        for s in raw_steps {
            let arr = s.as_array()?;
            if arr.len() < 4 {
                return None;
            }
            steps.push(Step {
                label: arr[0].as_str()?.to_string(),
                duration: arr[1].as_f64()?,
                start_watts: arr[2].as_f64(),
                end_watts: arr[3].as_f64(),
                flat_road: arr.get(4).and_then(Value::as_bool).unwrap_or(false),
            });
        }
        Workout::new(name, steps).ok()
    }

    pub fn expired(&self) -> bool {
        self.start().map(|s| Timestamp::now().diff_secs(s) > MAX_WALL_SECS).unwrap_or(true)
    }

    pub fn finished(&self) -> bool {
        if let (Some(w), Some(last)) = (self.workout(), self.samples.last()) {
            last.elapsed >= w.duration()
        } else {
            false
        }
    }

    pub fn ride(&self) -> Ride {
        match self.samples.last() {
            None => Ride::default(),
            Some(last) => Ride {
                elapsed: last.elapsed,
                distance: last.distance,
                gain: last.gain,
                speed: last.speed,
                watts: last.watts.map(|v| v as f64),
                cadence: last.cadence.map(|v| v as f64),
                hr: last.hr.map(|v| v as f64),
            },
        }
    }

    pub fn summary(&self) -> String {
        let ride = self.ride();
        let total = ride.elapsed as i64;
        let when = self.start().map(Timestamp::short_label).unwrap_or_else(|_| "??".into());
        format!(
            "{}  |  {}  |  {}:{:02}:{:02}  |  {:.2} km",
            self.name(),
            when,
            total / 3600,
            (total / 60) % 60,
            total % 60,
            ride.distance / 1000.0
        )
    }

    pub fn owns_gpx(&self) -> bool {
        let gpx_path = self.gpx();
        let Ok(text) = fs::read_to_string(&gpx_path) else {
            return true;
        };
        let Ok(start) = self.start() else {
            return false;
        };
        let expected = start.utc_stamp();
        if let Some(meta_start) = text.find("<metadata>") {
            if let Some(t0) = text[meta_start..].find("<time>") {
                let after = &text[meta_start + t0 + 6..];
                if let Some(t1) = after.find("</time>") {
                    return after[..t1].trim() == expected;
                }
            }
        }
        // Empty or torn before <trk>
        !text.contains("<trk>")
    }

    pub fn identity(&self) -> BTreeMap<String, Value> {
        self.settings
            .iter()
            .filter(|(k, _)| !EDITABLE.contains(&k.as_str()))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect()
    }
}

pub fn read(path: &Path) -> Result<Journal, String> {
    let raw = fs::read(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?;
    if !raw.starts_with(MAGIC) {
        return Err(format!("{} is not a Spinlock ride journal.", path.display()));
    }
    if raw.len() < MAGIC.len() + 4 {
        return Err(format!("{} has a damaged header.", path.display()));
    }
    let size = u32::from_le_bytes([raw[5], raw[6], raw[7], raw[8]]) as usize;
    let body_start = MAGIC.len() + 4 + size;
    if size == 0 || size > MAX_HEADER || body_start > raw.len() {
        return Err(format!("{} has a damaged header.", path.display()));
    }
    let decompressed = miniz_oxide::inflate::decompress_to_vec_zlib(&raw[9..body_start])
        .map_err(|_| format!("{} has a damaged header.", path.display()))?;
    let json_text = String::from_utf8(decompressed).map_err(|_| format!("{} has a damaged header.", path.display()))?;
    let settings = match json::parse(&json_text).map_err(|_| format!("{} has a damaged header.", path.display()))? {
        Value::Object(m) => m,
        _ => return Err(format!("{} has a damaged header.", path.display())),
    };

    let mut samples = Vec::new();
    let mut prev = (-1i64, -1i64, -1i64, -1i64);
    let body = &raw[body_start..];
    for chunk in body.chunks_exact(RECORD_SIZE) {
        let sync = chunk[0];
        let flags = chunk[1];
        let wall_ms = u32::from_le_bytes([chunk[2], chunk[3], chunk[4], chunk[5]]) as i64;
        let active_ms = u32::from_le_bytes([chunk[6], chunk[7], chunk[8], chunk[9]]) as i64;
        let mm = u32::from_le_bytes([chunk[10], chunk[11], chunk[12], chunk[13]]) as i64;
        let cm = u32::from_le_bytes([chunk[14], chunk[15], chunk[16], chunk[17]]) as i64;
        let speed = u16::from_le_bytes([chunk[18], chunk[19]]);
        let watts = u16::from_le_bytes([chunk[20], chunk[21]]);
        let cadence = chunk[22];
        let hr = chunk[23];
        if sync != SYNC || wall_ms < prev.0 || active_ms < prev.1 || mm < prev.2 || cm < prev.3 {
            break;
        }
        prev = (wall_ms, active_ms, mm, cm);
        samples.push(Sample {
            wall: wall_ms as f64 / 1000.0,
            elapsed: active_ms as f64 / 1000.0,
            distance: mm as f64 / 1000.0,
            gain: cm as f64 / 100.0,
            speed: speed as f64 / 1000.0,
            watts: (watts != MISSING16).then_some(watts as i64),
            cadence: (cadence != MISSING8).then_some(cadence as i64),
            hr: (hr != MISSING8).then_some(hr as i64),
            segment: (flags & SEGMENT) != 0,
        });
    }
    Ok(Journal { path: path.to_path_buf(), settings, samples, body: body_start })
}

pub fn replay(journal: &Journal, route: &Route, log: &mut GpxLog) -> Result<(), String> {
    let start = journal.start()?;
    for s in &journal.samples {
        log.new_segment = log.new_segment || s.segment;
        log.append(
            start.add_secs(s.wall),
            route.at(s.distance),
            s.watts.map(|v| v as f64),
            s.cadence.map(|v| v as f64),
            s.hr.map(|v| v as f64),
        )?;
    }
    Ok(())
}

pub fn sync_dir(folder: &Path) {
    #[cfg(unix)]
    {
        if let Ok(f) = File::open(folder) {
            let _ = f.sync_all();
        }
    }
    #[cfg(not(unix))]
    let _ = folder;
}

pub struct ClaimGuard {
    _file: File,
    lock_path: PathBuf,
}

impl Drop for ClaimGuard {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.lock_path);
    }
}

pub fn claim(path: &Path) -> Result<ClaimGuard, String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
    }
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("ride.spin");
    let lock_path = path.with_file_name(format!("{name}.lock"));
    let busy = format!("{name} is in use by another ride.");
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&lock_path)
        .map_err(|_| busy.clone())?;
    #[cfg(unix)]
    {
        use std::os::unix::io::AsRawFd;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            return Err(busy);
        }
    }
    Ok(ClaimGuard { _file: file, lock_path })
}

pub fn busy(path: &Path) -> bool {
    claim(path).is_err()
}

pub fn export_saved(path: &Path, completed_only: bool, expired_only: bool) -> Result<Option<PathBuf>, String> {
    let _guard = claim(path)?;
    let saved = read(path)?;
    if (completed_only && !saved.finished()) || (expired_only && !saved.expired()) {
        return Ok(None);
    }
    if saved.samples.is_empty() {
        return Err("This ride has no samples to export.".into());
    }
    let target = saved.gpx();
    if target == path || target.with_extension("spin") != path {
        return Err("The journal and its export must share a filename stem.".into());
    }
    if !saved.owns_gpx() {
        return Err(format!(
            "{} belongs to another ride. Spinlock will not replace it.",
            target.file_name().and_then(|n| n.to_str()).unwrap_or("gpx")
        ));
    }
    let route = make_route(&spinlock_engine::default_data_dir(), saved.route_slug(), saved.seed())?;
    let staged = target.with_extension("gpx.tmp");
    {
        let mut log = GpxLog::create(staged.clone(), saved.name(), saved.demo(), saved.start()?, true)?;
        replay(&saved, &route, &mut log)?;
        log.sync()?;
    }
    fs::rename(&staged, &target).map_err(|e| format!("cannot publish {}: {e}", target.display()))?;
    if let Some(parent) = target.parent() {
        sync_dir(parent);
    }
    let _ = fs::remove_file(path);
    Ok(Some(target))
}

pub fn cached_rides(folder: &Path) -> Vec<(String, PathBuf)> {
    let mut entries = Vec::new();
    let Ok(rd) = fs::read_dir(folder) else {
        return Vec::new();
    };
    for entry in rd.flatten() {
        let p = entry.path();
        if p.extension().and_then(|e| e.to_str()) != Some("spin") || !p.is_file() {
            continue;
        }
        let mtime = entry
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let mut label = p.file_name().and_then(|n| n.to_str()).unwrap_or("ride.spin").to_string();
        if let Ok(saved) = read(&p) {
            label = saved.summary();
            if saved.finished() && matches!(export_saved(&p, true, false), Ok(Some(_))) {
                continue;
            }
        }
        entries.push((mtime, p, label));
    }
    entries.sort_by(|a, b| b.0.cmp(&a.0));
    entries.into_iter().map(|(_, p, label)| (label, p)).collect()
}

pub fn settings_map(
    route_slug: &str,
    route_name: &str,
    seed: i64,
    workout: Option<&Workout>,
    source: Option<&str>,
    ftp: Option<i64>,
    mass: f64,
    cda: f64,
    demo: bool,
    trainer: Option<&str>,
    hr: Option<&str>,
    gpx: &Path,
    start: Timestamp,
) -> BTreeMap<String, Value> {
    let mut m = BTreeMap::new();
    let name = match workout {
        Some(w) => format!("{route_name} / {}", w.name),
        None => route_name.to_string(),
    };
    m.insert("start".into(), Value::Str(start.isoformat()));
    m.insert("name".into(), Value::Str(name));
    m.insert("route".into(), Value::Str(route_slug.to_string()));
    m.insert("seed".into(), Value::Num(seed as f64));
    let wkt_val = match workout {
        Some(w) => {
            let mut wm = BTreeMap::new();
            wm.insert("name".into(), Value::Str(w.name.clone()));
            let steps = w
                .steps
                .iter()
                .map(|s| {
                    Value::Array(vec![
                        Value::Str(s.label.clone()),
                        Value::Num(s.duration),
                        s.start_watts.map(Value::Num).unwrap_or(Value::Null),
                        s.end_watts.map(Value::Num).unwrap_or(Value::Null),
                        Value::Bool(s.flat_road),
                    ])
                })
                .collect();
            wm.insert("steps".into(), Value::Array(steps));
            Value::Object(wm)
        }
        None => Value::Null,
    };
    m.insert("workout".into(), wkt_val);
    m.insert("source".into(), source.map(|s| Value::Str(s.to_string())).unwrap_or(Value::Null));
    m.insert("ftp".into(), ftp.map(|v| Value::Num(v as f64)).unwrap_or(Value::Null));
    m.insert("mass".into(), Value::Num(mass));
    m.insert("cda".into(), Value::Num(cda));
    m.insert("demo".into(), Value::Bool(demo));
    m.insert("trainer".into(), trainer.map(|s| Value::Str(s.to_string())).unwrap_or(Value::Null));
    m.insert("hr".into(), hr.map(|s| Value::Str(s.to_string())).unwrap_or(Value::Null));
    m.insert(
        "gpx".into(),
        Value::Str(gpx.file_name().and_then(|n| n.to_str()).unwrap_or("ride.gpx").to_string()),
    );
    m.insert("from_settings".into(), Value::Array(vec![]));
    m
}

pub struct JournalWriter {
    pub path: PathBuf,
    pub settings: BTreeMap<String, Value>,
    pub start: Timestamp,
    file: Option<File>,
    pub count: usize,
    high: (u32, u32, u32, u32),
}

fn encode_u16(val: Option<f64>) -> u16 {
    match val {
        None => MISSING16,
        Some(v) => (v.round() as i64).clamp(0, (MISSING16 - 1) as i64) as u16,
    }
}

fn encode_u8(val: Option<f64>) -> u8 {
    match val {
        None => MISSING8,
        Some(v) => (v.round() as i64).clamp(0, (MISSING8 - 1) as i64) as u8,
    }
}

impl JournalWriter {
    pub fn create(path: PathBuf, settings: BTreeMap<String, Value>) -> Result<Self, String> {
        let start_str = settings.get("start").and_then(Value::as_str).ok_or("missing start")?;
        let start = Timestamp::parse_iso(start_str)?;
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .map_err(|e| format!("cannot create {}: {e}", path.display()))?;
        let json_bytes = Value::Object(settings.clone()).to_json_compact().into_bytes();
        let header = miniz_oxide::deflate::compress_to_vec_zlib(&json_bytes, 6);
        let res = file
            .write_all(MAGIC)
            .and_then(|_| file.write_all(&(header.len() as u32).to_le_bytes()))
            .and_then(|_| file.write_all(&header))
            .and_then(|_| file.sync_all());
        if let Err(e) = res {
            drop(file);
            let _ = fs::remove_file(&path);
            return Err(format!("cannot write journal header: {e}"));
        }
        Ok(Self { path, settings, start, file: Some(file), count: 0, high: (0, 0, 0, 0) })
    }

    pub fn resume(path: PathBuf) -> Result<Self, String> {
        let journal = read(&path)?;
        let start = journal.start()?;
        let count = journal.samples.len();
        let high = journal
            .samples
            .last()
            .map(|last| {
                (
                    (last.wall * 1000.0).round() as u32,
                    (last.elapsed * 1000.0).round() as u32,
                    (last.distance * 1000.0).round() as u32,
                    (last.gain * 100.0).round() as u32,
                )
            })
            .unwrap_or((0, 0, 0, 0));
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&path)
            .map_err(|e| format!("cannot open {}: {e}", path.display()))?;
        let keep = (journal.body + count * RECORD_SIZE) as u64;
        file.set_len(keep).map_err(|e| format!("cannot truncate journal: {e}"))?;
        file.seek(SeekFrom::End(0)).map_err(|e| format!("cannot seek journal: {e}"))?;
        Ok(Self { path, settings: journal.settings, start, file: Some(file), count, high })
    }

    pub fn append(&mut self, when: Timestamp, ride: &Ride, segment: bool) -> Result<(), String> {
        let wall = when.diff_millis(self.start).max(0);
        if wall >= u32::MAX as i64 {
            return Err(format!(
                "{} has run for too many days to record more. Finish it to export its GPX.",
                self.path.display()
            ));
        }
        let dist_mm = ride.distance * 1000.0;
        if !dist_mm.is_finite() || !ride.gain.is_finite() {
            return Ok(());
        }
        let wall_ms = self.high.0.max(wall as u32);
        let active_ms = self.high.1.max((ride.elapsed * 1000.0).round().clamp(0.0, u32::MAX as f64) as u32);
        let mm = self.high.2.max(dist_mm.round().clamp(0.0, u32::MAX as f64) as u32);
        let cm = self.high.3.max((ride.gain * 100.0).round().clamp(0.0, u32::MAX as f64) as u32);
        self.high = (wall_ms, active_ms, mm, cm);

        let mut rec = [0u8; RECORD_SIZE];
        rec[0] = SYNC;
        rec[1] = if segment { SEGMENT } else { 0 };
        rec[2..6].copy_from_slice(&wall_ms.to_le_bytes());
        rec[6..10].copy_from_slice(&active_ms.to_le_bytes());
        rec[10..14].copy_from_slice(&mm.to_le_bytes());
        rec[14..18].copy_from_slice(&cm.to_le_bytes());
        rec[18..20].copy_from_slice(&encode_u16(Some(ride.speed * 1000.0)).to_le_bytes());
        rec[20..22].copy_from_slice(&encode_u16(ride.watts).to_le_bytes());
        rec[22] = encode_u8(ride.cadence);
        rec[23] = encode_u8(ride.hr);

        let f = self.file.as_mut().ok_or("journal closed")?;
        f.write_all(&rec).map_err(|e| format!("journal write failed: {e}"))?;
        self.count += 1;
        if self.count % SYNC_EVERY == 0 {
            let _ = f.sync_all();
        } else {
            let _ = f.flush();
        }
        Ok(())
    }

    pub fn update_header(&mut self, ftp: Option<i64>, mass: f64, cda: f64) -> Result<(), String> {
        self.settings.insert("ftp".into(), ftp.map(|v| Value::Num(v as f64)).unwrap_or(Value::Null));
        self.settings.insert("mass".into(), Value::Num(mass));
        self.settings.insert("cda".into(), Value::Num(cda));
        if let Some(f) = self.file.take() {
            let _ = f.sync_all();
        }
        let mut old = Vec::new();
        File::open(&self.path)
            .and_then(|mut f| f.read_to_end(&mut old))
            .map_err(|e| format!("cannot read journal for header update: {e}"))?;
        let old_size = u32::from_le_bytes([old[5], old[6], old[7], old[8]]) as usize;
        let tail = &old[MAGIC.len() + 4 + old_size..];
        let json_bytes = Value::Object(self.settings.clone()).to_json_compact().into_bytes();
        let header = miniz_oxide::deflate::compress_to_vec_zlib(&json_bytes, 6);
        let staged = self.path.with_extension("spin.tmp");
        {
            let mut out = File::create(&staged).map_err(|e| format!("cannot stage journal: {e}"))?;
            out.write_all(MAGIC)
                .and_then(|_| out.write_all(&(header.len() as u32).to_le_bytes()))
                .and_then(|_| out.write_all(&header))
                .and_then(|_| out.write_all(tail))
                .and_then(|_| out.sync_all())
                .map_err(|e| format!("cannot write staged journal: {e}"))?;
        }
        fs::rename(&staged, &self.path).map_err(|e| format!("cannot replace journal: {e}"))?;
        if let Some(parent) = self.path.parent() {
            sync_dir(parent);
        }
        let f = OpenOptions::new()
            .append(true)
            .open(&self.path)
            .map_err(|e| format!("cannot reopen journal: {e}"))?;
        self.file = Some(f);
        Ok(())
    }
}

impl Drop for JournalWriter {
    fn drop(&mut self) {
        if let Some(f) = self.file.take() {
            let _ = f.sync_all();
        }
        if self.count == 0 {
            let _ = fs::remove_file(&self.path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn journal_round_trip() {
        let dir = std::env::temp_dir().join(format!("spinlock-jrn-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let gpx = dir.join("ride.gpx");
        let spin = dir.join("ride.spin");
        let _ = fs::remove_file(&spin);
        let start = Timestamp::parse_iso("2026-12-09T10:00:00.000Z").unwrap();
        let settings = settings_map("kerber", "Kerber Hill", 7, None, None, Some(220), 83.0, 0.32, false, None, None, &gpx, start);
        {
            let mut w = JournalWriter::create(spin.clone(), settings).unwrap();
            let ride = Ride { elapsed: 5.0, distance: 40.0, gain: 2.5, speed: 8.0, watts: Some(200.0), cadence: Some(85.0), hr: Some(140.0) };
            w.append(start.add_secs(5.0), &ride, false).unwrap();
        }
        let j = read(&spin).unwrap();
        assert_eq!(j.samples.len(), 1);
        assert_eq!(j.samples[0].watts, Some(200));
        assert_eq!(j.samples[0].hr, Some(140));
        let _ = fs::remove_file(&spin);
        let _ = fs::remove_dir(&dir);
    }

    #[test]
    fn rides_saved_under_old_course_names_open_their_course() {
        let ride_on = |slug: &str| Journal {
            path: PathBuf::new(),
            settings: settings_map(slug, slug, 7, None, None, None, 83.0, 0.32, true, None, None, Path::new("a.gpx"), Timestamp::now()),
            samples: Vec::new(),
            body: 0,
        };
        assert_eq!(ride_on("urban-sprawl").route_slug(), "late-for-class");
        assert_eq!(ride_on("rolling").route_slug(), "random");
        assert_eq!(ride_on("nicotine").route_slug(), "nicotine");
    }
}
