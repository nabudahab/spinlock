//! Load cycling workouts and save locally created workouts as Zwift (.zwo) files.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::fs;
use std::io::{ErrorKind, Write as _};
use std::path::Path;

use spinlock_engine::workout::{Step, Workout};

pub const MAX_STEPS: usize = 10_000;
pub const MAX_WATTS: i64 = 32_767;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Block {
    pub seconds: u32,
    pub percent: Option<u32>,
}

pub fn save_workout(name: &str, blocks: &[Block], ftp: i64) -> Result<String, String> {
    save_workout_in(&crate::config::directory().join("workouts"), name, blocks, ftp)
}

fn save_workout_in(dir: &Path, name: &str, blocks: &[Block], ftp: i64) -> Result<String, String> {
    let name = name.trim();
    if name.is_empty() || matches!(name, "." | "..") {
        return Err("Enter a workout name.".into());
    }
    if name.len() > 200 || name.chars().any(|c| c.is_control() || matches!(c, '\u{fffe}' | '\u{ffff}')) {
        return Err("Use a workout name of at most 200 bytes without control characters.".into());
    }
    if !(1..=MAX_WATTS).contains(&ftp) {
        return Err(format!("FTP must be from 1 to {MAX_WATTS} W."));
    }
    if blocks.is_empty() || blocks.len() > MAX_STEPS {
        return Err(format!("Add between 1 and {MAX_STEPS} workout blocks."));
    }

    let title = name.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    let mut xml = format!("<workout_file>\n  <name>{title}</name>\n  <sportType>bike</sportType>\n  <workout>\n");
    for (index, &Block { seconds, percent }) in blocks.iter().enumerate() {
        if seconds == 0 {
            return Err(format!("Block {} must last at least one second.", index + 1));
        }
        if let Some(percent) = percent {
            let power = f64::from(percent) / 100.0;
            if power * ftp as f64 > MAX_WATTS as f64 {
                return Err(format!("Block {} exceeds {MAX_WATTS} W at your FTP.", index + 1));
            }
            writeln!(xml, "    <SteadyState Duration=\"{seconds}\" Power=\"{power}\"/>").unwrap();
        } else {
            writeln!(xml, "    <FreeRide Duration=\"{seconds}\"/>").unwrap();
        }
    }
    xml.push_str("  </workout>\n</workout_file>\n");

    let stem: String = name
        .chars()
        .map(|c| if matches!(c, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') { '_' } else { c })
        .collect();
    let stem = stem.trim_matches(['.', ' ']);
    let stem = if stem.is_empty() { "Workout" } else { stem };
    let device = stem.split('.').next().unwrap_or_default().trim_end().to_ascii_uppercase();
    let reserved = matches!(device.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || device.strip_prefix("COM").or_else(|| device.strip_prefix("LPT"))
            .is_some_and(|n| n.len() == 1 && n.as_bytes()[0].is_ascii_digit() || matches!(n, "¹" | "²" | "³"));
    let stem = if reserved { format!("_{stem}") } else { stem.to_owned() };
    if dir.to_str().is_none() {
        return Err("The saved workouts folder path must be valid UTF-8.".into());
    }
    fs::create_dir_all(dir).map_err(|e| format!("Cannot create {}: {e}", dir.display()))?;
    let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos();
    let staged = dir.join(format!(".workout-{}-{stamp}.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new().write(true).create_new(true).open(&staged)
        .map_err(|e| format!("Cannot start saving workout: {e}"))?;
    let written = file.write_all(xml.as_bytes()).and_then(|_| file.sync_all());
    drop(file);

    // Publish the complete file without replacing an existing path.
    let result = written.and_then(|_| {
        let mut number = 1u64;
        loop {
            let filename = if number == 1 { format!("{stem}.zwo") } else { format!("{stem} ({number}).zwo") };
            let path = dir.join(filename);
            match fs::hard_link(&staged, &path) {
                Ok(()) => return Ok(path.into_os_string().into_string().expect("UTF-8 path")),
                Err(e) if e.kind() == ErrorKind::AlreadyExists => number += 1,
                Err(e) => return Err(e),
            }
        }
    });
    let _ = fs::remove_file(staged);
    result.map_err(|e| format!("Cannot save workout in {}: {e}", dir.display()))
}

pub fn saved_workouts() -> Result<Vec<String>, String> {
    saved_workouts_in(&crate::config::directory().join("workouts"))
}

fn saved_workouts_in(dir: &Path) -> Result<Vec<String>, String> {
    let read_error = |e| format!("Cannot read saved workouts in {}: {e}", dir.display());
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(read_error(e)),
    };
    let mut workouts = Vec::new();
    for entry in entries {
        let entry = entry.map_err(read_error)?;
        let path = entry.path();
        if path.extension().and_then(|ext| ext.to_str()).is_some_and(|ext| ext.eq_ignore_ascii_case("zwo"))
            && entry.file_type().map_err(read_error)?.is_file()
        {
            if let Ok(path) = path.into_os_string().into_string() {
                workouts.push(path);
            }
        }
    }
    workouts.sort();
    Ok(workouts)
}

pub(crate) fn make_step(label: impl Into<String>, duration: f64, start: Option<f64>, end: Option<f64>, flat_road: bool) -> Result<Step, String> {
    if !duration.is_finite() || duration <= 0.0 {
        return Err("Workout step duration must be positive and finite".into());
    }
    if start.is_some() != end.is_some() {
        return Err("Incomplete power target".into());
    }
    for v in [start, end].into_iter().flatten() {
        if !v.is_finite() || v < 0.0 || v > MAX_WATTS as f64 {
            return Err("Power target out of range".into());
        }
    }
    Ok(Step { label: label.into(), duration, start_watts: start, end_watts: end, flat_road })
}

fn constant(label: impl Into<String>, duration: f64, power: Option<f64>) -> Result<Step, String> {
    make_step(label, duration, power, power, false)
}

fn range_target(low: f64, high: f64) -> Result<f64, String> {
    if !low.is_finite() || !high.is_finite() || low < 0.0 || low > high || high > MAX_WATTS as f64 {
        return Err("Invalid power range".into());
    }
    Ok((low + high) / 2.0)
}

fn repeat_steps(steps: &mut Vec<Step>, block: &[Step], count: usize) -> Result<(), String> {
    if block.is_empty() || count < 1 {
        return Err("Invalid workout repeat".into());
    }
    if count > MAX_STEPS.saturating_sub(steps.len()) / block.len() {
        return Err("Workout has too many repeated steps".into());
    }
    for _ in 0..count {
        steps.extend(block.iter().cloned());
    }
    Ok(())
}

pub fn load_workout(name_or_path: &str, ftp: i64) -> Result<Workout, String> {
    if ftp <= 0 || ftp > MAX_WATTS {
        return Err("FTP must be a positive number of watts".into());
    }
    if name_or_path == "intervals" {
        return Ok(Workout::intervals(ftp as f64));
    }
    let path = Path::new(name_or_path);
    match path.extension().and_then(|e| e.to_str()).map(|s| s.to_ascii_lowercase()).as_deref() {
        Some("zwo") => load_zwo(path, ftp as f64),
        Some("fit") => load_fit(path, ftp as f64),
        _ => Err("Workout must be 'intervals', a .fit file or a .zwo file".into()),
    }
}

// ---------------------------------------------------------------------------
// Minimal XML parser for .zwo files
// ---------------------------------------------------------------------------

#[derive(Debug)]
struct XmlNode {
    tag: String,
    attrs: HashMap<String, String>,
    text: String,
    children: Vec<XmlNode>,
}

impl XmlNode {
    fn find(&self, name: &str) -> Option<&XmlNode> {
        self.children.iter().find(|c| c.tag == name)
    }

    fn find_all(&self, name: &str) -> Vec<&XmlNode> {
        self.children.iter().filter(|c| c.tag == name).collect()
    }

    fn find_text<'a>(&'a self, name: &str) -> Option<&'a str> {
        self.find(name).map(|c| c.text.as_str())
    }
}

fn unescape_xml(s: &str) -> String {
    s.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

fn parse_xml(input: &str) -> Result<XmlNode, String> {
    let bytes = input.trim_start_matches('\u{feff}').as_bytes();
    let mut pos = 0usize;

    fn skip_ws(b: &[u8], pos: &mut usize) {
        while *pos < b.len() && b[*pos].is_ascii_whitespace() {
            *pos += 1;
        }
    }

    fn skip_misc(b: &[u8], pos: &mut usize) -> Result<(), String> {
        loop {
            skip_ws(b, pos);
            if b[*pos..].starts_with(b"<?") {
                let end = b[*pos..].windows(2).position(|w| w == b"?>").ok_or("unterminated XML declaration")?;
                *pos += end + 2;
            } else if b[*pos..].starts_with(b"<!--") {
                let end = b[*pos..].windows(3).position(|w| w == b"-->").ok_or("unterminated XML comment")?;
                *pos += end + 3;
            } else {
                return Ok(());
            }
        }
    }

    fn parse_name(b: &[u8], pos: &mut usize) -> Result<String, String> {
        let start = *pos;
        while *pos < b.len() && !b[*pos].is_ascii_whitespace() && !matches!(b[*pos], b'>' | b'/' | b'=') {
            *pos += 1;
        }
        if *pos == start {
            return Err(format!("expected XML name at byte {start}"));
        }
        Ok(String::from_utf8_lossy(&b[start..*pos]).into_owned())
    }

    fn parse_node(b: &[u8], pos: &mut usize, depth: usize) -> Result<XmlNode, String> {
        if depth > 64 {
            return Err("XML nesting limit exceeded".into());
        }
        skip_misc(b, pos)?;
        if b.get(*pos) != Some(&b'<') {
            return Err(format!("expected '<' at byte {}", *pos));
        }
        *pos += 1;
        let tag = parse_name(b, pos)?;
        let mut attrs = HashMap::new();
        loop {
            skip_ws(b, pos);
            if b[*pos..].starts_with(b"/>") {
                *pos += 2;
                return Ok(XmlNode { tag, attrs, text: String::new(), children: vec![] });
            }
            if b.get(*pos) == Some(&b'>') {
                *pos += 1;
                break;
            }
            let key = parse_name(b, pos)?;
            skip_ws(b, pos);
            if b.get(*pos) != Some(&b'=') {
                return Err(format!("expected '=' after attribute {key}"));
            }
            *pos += 1;
            skip_ws(b, pos);
            let quote = *b.get(*pos).ok_or("expected attribute quote")?;
            if quote != b'"' && quote != b'\'' {
                return Err("attribute value must be quoted".into());
            }
            *pos += 1;
            let start = *pos;
            while *pos < b.len() && b[*pos] != quote {
                *pos += 1;
            }
            if *pos >= b.len() {
                return Err("unterminated attribute value".into());
            }
            let val = unescape_xml(&String::from_utf8_lossy(&b[start..*pos]));
            *pos += 1;
            if attrs.insert(key, val).is_some() {
                return Err(format!("duplicate attribute in <{tag}>"));
            }
        }

        let mut text = String::new();
        let mut children = Vec::new();
        loop {
            if *pos >= b.len() {
                return Err(format!("unclosed XML tag <{tag}>"));
            }
            if b[*pos..].starts_with(b"</") {
                *pos += 2;
                let close = parse_name(b, pos)?;
                skip_ws(b, pos);
                if b.get(*pos) != Some(&b'>') {
                    return Err(format!("expected '>' closing </{close}>"));
                }
                *pos += 1;
                if close != tag {
                    return Err(format!("mismatched closing tag </{close}> for <{tag}>"));
                }
                return Ok(XmlNode { tag, attrs, text, children });
            }
            if b[*pos..].starts_with(b"<!--") {
                let end = b[*pos..].windows(3).position(|w| w == b"-->").ok_or("unterminated XML comment")?;
                *pos += end + 3;
            } else if b[*pos..].starts_with(b"<![CDATA[") {
                *pos += 9;
                let end = b[*pos..].windows(3).position(|w| w == b"]]>").ok_or("unterminated CDATA")?;
                text.push_str(&String::from_utf8_lossy(&b[*pos..*pos + end]));
                *pos += end + 3;
            } else if b[*pos] == b'<' {
                children.push(parse_node(b, pos, depth + 1)?);
            } else {
                let start = *pos;
                while *pos < b.len() && b[*pos] != b'<' {
                    *pos += 1;
                }
                text.push_str(&unescape_xml(&String::from_utf8_lossy(&b[start..*pos])));
            }
        }
    }

    let root = parse_node(bytes, &mut pos, 0)?;
    skip_misc(bytes, &mut pos)?;
    if pos != bytes.len() {
        return Err("unexpected text after the workout".into());
    }
    Ok(root)
}

fn load_zwo(path: &Path, default_ftp: f64) -> Result<Workout, String> {
    let raw = fs::read_to_string(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?;
    let root = parse_xml(&raw).map_err(|e| format!("Invalid ZWO file: {e}"))?;
    if root.tag != "workout_file" || root.find_all("workout").len() != 1 {
        return Err("Invalid ZWO workout".into());
    }
    let sport = root.find_text("sportType").unwrap_or("bike").trim().to_ascii_lowercase();
    if sport != "bike" && sport != "cycling" {
        return Err("Only cycling workouts are supported".into());
    }
    let dur_type = root.find_text("durationType").unwrap_or("time").trim().to_ascii_lowercase();
    if dur_type != "time" {
        return Err("Only time-based workouts are supported".into());
    }
    if root.find("ftpFemaleOverride").is_some() || root.find("ftpMaleOverride").is_some() {
        return Err("Gender-specific ZWO FTP overrides are not supported".into());
    }
    let ftp = match root.find_text("ftpOverride").map(str::trim).filter(|s| !s.is_empty()) {
        Some(ov) => ov.parse::<f64>().map_err(|_| "Invalid ZWO FTP".to_string())?,
        None => default_ftp,
    };
    if !ftp.is_finite() || ftp <= 0.0 {
        return Err("Invalid ZWO FTP".into());
    }

    let mut steps = Vec::new();
    let workout_node = root.find("workout").ok_or("Invalid ZWO workout")?;
    for el in &workout_node.children {
        let tag = el.tag.to_ascii_lowercase();
        if tag == "textevent" || tag == "textnotification" {
            continue;
        }
        let attr = |key: &str| -> Result<&str, String> {
            el.attrs.get(key).map(String::as_str).ok_or_else(|| format!("Missing {key} in ZWO {}", el.tag))
        };
        let attr_f = |key: &str| -> Result<f64, String> {
            attr(key)?.parse::<f64>().map_err(|_| format!("Invalid {key} in ZWO {}", el.tag))
        };
        let power = |key: &str| -> Result<f64, String> { Ok(attr_f(key)? * ftp) };
        let target = |key: &str, low: &str, high: &str| -> Result<f64, String> {
            if el.attrs.contains_key(key) {
                power(key)
            } else {
                range_target(power(low)?, power(high)?)
            }
        };

        match tag.as_str() {
            "intervalst" => {
                let block = [
                    constant("Work", attr_f("OnDuration")?, Some(target("OnPower", "PowerOnLow", "PowerOnHigh")?))?,
                    constant("Recovery", attr_f("OffDuration")?, Some(target("OffPower", "PowerOffLow", "PowerOffHigh")?))?,
                ];
                let count: usize = attr("Repeat")?.parse().map_err(|_| "Invalid workout repeat".to_string())?;
                repeat_steps(&mut steps, &block, count)?;
            }
            "warmup" | "cooldown" | "ramp" => {
                let start = if el.attrs.contains_key("PowerLow") { power("PowerLow")? } else { power("Power")? };
                let end = if el.attrs.contains_key("PowerHigh") { power("PowerHigh")? } else { power("Power")? };
                steps.push(make_step(&el.tag, attr_f("Duration")?, Some(start), Some(end), false)?);
            }
            "steadystate" | "solidstate" => {
                steps.push(constant("Steady", attr_f("Duration")?, Some(target("Power", "PowerLow", "PowerHigh")?))?);
            }
            "freeride" | "maxeffort" => {
                let flat = el.attrs.get("FlatRoad").map(String::as_str).unwrap_or("0");
                if flat != "0" && flat != "1" {
                    return Err("ZWO FlatRoad must be 0 or 1".into());
                }
                steps.push(make_step("Free ride", attr_f("Duration")?, None, None, flat == "1")?);
            }
            _ => return Err(format!("Unsupported ZWO step: {}", el.tag)),
        }
    }
    let name = root
        .find_text("name")
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| path.file_stem().and_then(|s| s.to_str()).unwrap_or("Workout").to_string());
    Workout::new(&name, steps)
}

// ---------------------------------------------------------------------------
// Zero-dependency Garmin FIT binary workout decoder
// ---------------------------------------------------------------------------

#[derive(Clone)]
struct FitFieldDef {
    num: u8,
    size: u8,
    base_type: u8,
}

#[derive(Clone)]
struct FitDef {
    global_mesg: u16,
    big_endian: bool,
    fields: Vec<FitFieldDef>,
    dev_size: usize,
}

#[derive(Clone, Debug)]
enum FitVal {
    Uint(u64),
    Str(String),
}

impl FitVal {
    fn as_u64(&self) -> Option<u64> {
        match self {
            FitVal::Uint(v) => Some(*v),
            _ => None,
        }
    }

    fn as_str(&self) -> Option<&str> {
        match self {
            FitVal::Str(s) => Some(s),
            _ => None,
        }
    }
}

fn fit_invalid(base_type: u8, val: u64) -> bool {
    match base_type & 0x1F {
        0 | 2 | 13 => val == 0xFF,
        1 => val == 0x7F,
        3 => val == 0x7FFF,
        4 | 11 => val == 0xFFFF,
        5 => val == 0x7FFF_FFFF,
        6 | 12 => val == 0xFFFF_FFFF,
        _ => false,
    }
}

fn read_fit_field(bytes: &[u8], base_type: u8, big_endian: bool) -> Option<FitVal> {
    match base_type & 0x1F {
        7 => {
            let end = bytes.iter().position(|&b| b == 0).unwrap_or(bytes.len());
            let s = String::from_utf8_lossy(&bytes[..end]).into_owned();
            if s.is_empty() { None } else { Some(FitVal::Str(s)) }
        }
        0 | 1 | 2 | 10 | 13 if !bytes.is_empty() => {
            let v = bytes[0] as u64;
            (!fit_invalid(base_type, v)).then_some(FitVal::Uint(v))
        }
        3 | 4 | 11 if bytes.len() >= 2 => {
            let v = if big_endian {
                u16::from_be_bytes([bytes[0], bytes[1]]) as u64
            } else {
                u16::from_le_bytes([bytes[0], bytes[1]]) as u64
            };
            (!fit_invalid(base_type, v)).then_some(FitVal::Uint(v))
        }
        5 | 6 | 12 if bytes.len() >= 4 => {
            let v = if big_endian {
                u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]) as u64
            } else {
                u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]) as u64
            };
            (!fit_invalid(base_type, v)).then_some(FitVal::Uint(v))
        }
        _ => None,
    }
}

fn heart_rate_label(fields: &HashMap<u8, FitVal>) -> Result<String, String> {
    let zone = fields.get(&4).and_then(FitVal::as_u64).unwrap_or(0);
    let low = fields.get(&5).and_then(FitVal::as_u64);
    let high = fields.get(&6).and_then(FitVal::as_u64);
    if zone > 0 {
        if low.unwrap_or(0) != 0 || high.unwrap_or(0) != 0 {
            return Err("FIT heart-rate zone conflicts with custom range".into());
        }
        return Ok(format!("HR zone {zone}"));
    }
    let (Some(mut lo), Some(mut hi)) = (low, high) else {
        return Err("FIT heart-rate target needs a valid range".into());
    };
    if lo > hi {
        return Err("FIT heart-rate target needs a valid range".into());
    }
    if lo <= 100 && hi > 100 {
        return Err("Mixed FIT heart-rate %HRmax and BPM range".into());
    }
    let unit = if hi <= 100 {
        "% HRmax"
    } else {
        lo -= 100;
        hi -= 100;
        "bpm"
    };
    if hi == 0 || (unit == "bpm" && hi > 255) {
        return Err("Invalid FIT heart-rate target".into());
    }
    let value = if lo == hi { format!("{lo}") } else { format!("{lo}-{hi}") };
    Ok(format!("HR {value} {unit}"))
}

fn load_fit(path: &Path, ftp: f64) -> Result<Workout, String> {
    let data = fs::read(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?;
    if data.len() < 14 {
        return Err("Invalid FIT file: too short".into());
    }
    let hdr_size = data[0] as usize;
    if hdr_size < 12 || data.len() < hdr_size + 2 || &data[8..12] != b".FIT" {
        return Err("Invalid FIT file: bad header".into());
    }
    let data_size = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
    let end = hdr_size.checked_add(data_size).ok_or("Invalid FIT file: overflow")?;
    if end > data.len() {
        return Err("Invalid FIT file: truncated data".into());
    }

    let mut defs: [Option<FitDef>; 16] = std::array::from_fn(|_| None);
    let mut file_ids = Vec::new();
    let mut workouts = Vec::new();
    let mut raw_steps = Vec::new();

    let mut pos = hdr_size;
    while pos < end {
        let record_hdr = data[pos];
        pos += 1;
        let is_compressed = (record_hdr & 0x80) != 0;
        let is_def = !is_compressed && (record_hdr & 0x40) != 0;
        let has_dev = !is_compressed && (record_hdr & 0x20) != 0;
        let local_num = if is_compressed { ((record_hdr >> 5) & 0x03) as usize } else { (record_hdr & 0x0F) as usize };

        if is_def {
            if pos + 5 > end {
                return Err("Invalid FIT file: truncated definition".into());
            }
            let arch = data[pos + 1];
            let big_endian = arch != 0;
            let global_mesg = if big_endian {
                u16::from_be_bytes([data[pos + 2], data[pos + 3]])
            } else {
                u16::from_le_bytes([data[pos + 2], data[pos + 3]])
            };
            let nfields = data[pos + 4] as usize;
            pos += 5;
            if pos + nfields * 3 > end {
                return Err("Invalid FIT file: truncated field defs".into());
            }
            let mut fields = Vec::with_capacity(nfields);
            for _ in 0..nfields {
                fields.push(FitFieldDef { num: data[pos], size: data[pos + 1], base_type: data[pos + 2] });
                pos += 3;
            }
            let mut dev_size = 0usize;
            if has_dev {
                if pos >= end {
                    return Err("Invalid FIT file: truncated dev fields".into());
                }
                let ndev = data[pos] as usize;
                pos += 1;
                if pos + ndev * 3 > end {
                    return Err("Invalid FIT file: truncated dev defs".into());
                }
                for _ in 0..ndev {
                    dev_size += data[pos + 1] as usize;
                    pos += 3;
                }
            }
            defs[local_num] = Some(FitDef { global_mesg, big_endian, fields, dev_size });
        } else {
            let def = defs[local_num].as_ref().ok_or("Invalid FIT file: undefined local message")?;
            let mut map = HashMap::new();
            for f in &def.fields {
                let sz = f.size as usize;
                if pos + sz > end {
                    return Err("Invalid FIT file: truncated data record".into());
                }
                if let Some(val) = read_fit_field(&data[pos..pos + sz], f.base_type, def.big_endian) {
                    map.insert(f.num, val);
                }
                pos += sz;
            }
            pos += def.dev_size;
            if pos > end {
                return Err("Invalid FIT file: truncated dev data".into());
            }
            match def.global_mesg {
                0 => file_ids.push(map),
                26 => workouts.push(map),
                27 => raw_steps.push(map),
                _ => {}
            }
        }
    }

    // FIT file_id.type == 5 is "workout"; workout.sport == 2 is "cycling"
    if file_ids.len() != 1 || file_ids[0].get(&0).and_then(FitVal::as_u64) != Some(5) || workouts.len() != 1 {
        return Err("FIT file is not a single workout".into());
    }
    let wkt = &workouts[0];
    if wkt.get(&4).and_then(FitVal::as_u64) != Some(2) {
        return Err("Only cycling FIT workouts are supported".into());
    }
    if wkt.get(&6).and_then(FitVal::as_u64) != Some(raw_steps.len() as u64) {
        return Err("FIT workout step count does not match".into());
    }
    if raw_steps.len() > MAX_STEPS {
        return Err("Too many FIT workout steps".into());
    }
    raw_steps.sort_by_key(|s| s.get(&254).and_then(FitVal::as_u64).unwrap_or(u64::MAX));
    for (idx, s) in raw_steps.iter().enumerate() {
        if s.get(&254).and_then(FitVal::as_u64) != Some(idx as u64) {
            return Err("Invalid FIT workout step indices".into());
        }
    }

    let decode_watts = |v: u64| -> f64 {
        if v > 1000 { (v - 1000) as f64 } else { ftp * v as f64 / 100.0 }
    };

    let mut steps: Vec<Step> = Vec::new();
    let mut starts: Vec<usize> = Vec::new();
    for (index, s) in raw_steps.iter().enumerate() {
        starts.push(steps.len());
        let dur_type = s.get(&1).and_then(FitVal::as_u64);
        let target_type = s.get(&3).and_then(FitVal::as_u64);
        // duration_type == 6 is repeat_until_steps_cmplt
        if dur_type == Some(6) {
            let start = s.get(&2).and_then(FitVal::as_u64).map(|v| v as usize);
            let count = s.get(&4).and_then(FitVal::as_u64).map(|v| v as usize);
            let (Some(st), Some(cnt)) = (start, count) else {
                return Err("Invalid FIT repeat".into());
            };
            if st >= index || cnt < 1 {
                return Err("Invalid FIT repeat".into());
            }
            if cnt > 1 {
                let block = steps[starts[st]..].to_vec();
                repeat_steps(&mut steps, &block, cnt - 1)?;
            }
            continue;
        }
        // duration_type == 0 is time (milliseconds)
        if dur_type != Some(0) {
            return Err(format!("Unsupported FIT duration: {dur_type:?}"));
        }
        let duration_ms = s.get(&2).and_then(FitVal::as_u64).ok_or("FIT step missing duration")?;
        let duration = duration_ms as f64 / 1000.0;
        let intensity = match s.get(&7).and_then(FitVal::as_u64) {
            Some(0) => "Active",
            Some(1) => "Rest",
            Some(2) => "Warmup",
            Some(3) => "Cooldown",
            Some(4) => "Recovery",
            Some(5) => "Interval",
            _ => "Steady",
        };
        let label = s.get(&0).and_then(FitVal::as_str).unwrap_or(intensity);
        // secondary_target_type (field 19): None, 2=open, 3=cadence
        if let Some(sec) = s.get(&19).and_then(FitVal::as_u64) {
            if sec != 2 && sec != 3 {
                return Err(format!("Unsupported FIT secondary target: {sec}"));
            }
        }
        match target_type {
            Some(2) => steps.push(constant("Free ride", duration, None)?), // open
            Some(1) => steps.push(constant(format!("{label} / {}", heart_rate_label(s)?), duration, None)?), // heart_rate
            Some(4) => {
                // power
                let zone = s.get(&4).and_then(FitVal::as_u64).unwrap_or(0);
                let low = s.get(&5).and_then(FitVal::as_u64);
                let high = s.get(&6).and_then(FitVal::as_u64);
                let (Some(lo), Some(hi)) = (low, high) else {
                    return Err("FIT power-zone target needs an explicit power range".into());
                };
                if zone != 0 {
                    return Err("FIT power-zone target needs an explicit power range".into());
                }
                steps.push(constant(label, duration, Some(range_target(decode_watts(lo), decode_watts(hi))?))?);
            }
            _ => return Err(format!("Unsupported FIT target: {target_type:?}")),
        }
    }
    let name = wkt
        .get(&8)
        .and_then(FitVal::as_str)
        .map(str::to_string)
        .unwrap_or_else(|| path.file_stem().and_then(|s| s.to_str()).unwrap_or("Workout").to_string());
    Workout::new(&name, steps)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saved_workouts_roundtrip_without_replacing_files() {
        let dir = std::env::temp_dir().join(format!("spinlock-save-workout-test-{}", std::process::id()));
        assert!(saved_workouts_in(&dir).unwrap().is_empty());
        let blocks = [Block { seconds: 30, percent: Some(85) }, Block { seconds: 60, percent: None }];
        let name = "../Mix & <go>";
        let first = save_workout_in(&dir, name, &blocks, 200).unwrap();
        let second = save_workout_in(&dir, name, &blocks[..1], 200).unwrap();
        assert_ne!(first, second);
        assert_eq!(Path::new(&first).parent(), Some(dir.as_path()));
        let loaded = load_workout(&first, 300).unwrap();
        assert_eq!(loaded.name, name);
        assert_eq!(loaded.duration(), 90.0);
        assert_eq!(loaded.at(0.0).watts, Some(255));
        assert_eq!(loaded.at(30.0).watts, None);
        fs::write(dir.join("ignore.txt"), "").unwrap();
        fs::create_dir(dir.join("ignore.zwo")).unwrap();
        let mut expected = vec![first, second];
        expected.sort();
        assert_eq!(saved_workouts_in(&dir).unwrap(), expected);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn invalid_blocks_are_rejected_before_saving() {
        let dir = std::env::temp_dir().join(format!("spinlock-invalid-workout-test-{}", std::process::id()));
        let steady = Block { seconds: 30, percent: Some(100) };
        assert!(save_workout_in(&dir, " ", &[steady], 200).is_err());
        assert!(save_workout_in(&dir, "Test", &[], 200).is_err());
        assert!(save_workout_in(&dir, "Test", &[steady], 0).is_err());
        assert!(save_workout_in(&dir, "Test", &[Block { seconds: 0, ..steady }], 200).is_err());
        assert!(save_workout_in(&dir, "Test", &[Block { percent: Some(u32::MAX), ..steady }], 200).is_err());
        assert!(!dir.exists());
    }

    #[test]
    fn malformed_workouts_return_errors_without_panicking() {
        let block = [constant("Work", 10.0, Some(200.0)).unwrap()];
        assert!(repeat_steps(&mut block.to_vec(), &block, usize::MAX).is_err());
        assert!(parse_xml(&"<a>".repeat(10_000)).is_err());
        assert!(parse_xml("<a/><b/>").is_err());
        assert!(parse_xml("<a Power='1' Power='2'/>").is_err());
        assert_eq!(parse_xml("\u{feff}<a>&amp;lt;</a>").unwrap().text, "&lt;");
    }

    #[test]
    fn parses_zwo_workout() {
        let dir = std::env::temp_dir().join(format!("spinlock-zwo-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let file = dir.join("sample.zwo");
        fs::write(
            &file,
            r#"<workout_file>
  <name>Test ZWO</name>
  <sportType>bike</sportType>
  <workout>
    <Warmup Duration="60" PowerLow="0.5" PowerHigh="0.75"/>
    <IntervalsT Repeat="2" OnDuration="30" OffDuration="30" OnPower="1.0" OffPower="0.5"/>
    <FreeRide Duration="60" FlatRoad="1"/>
  </workout>
</workout_file>"#,
        )
        .unwrap();
        let w = load_workout(file.to_str().unwrap(), 200).unwrap();
        assert_eq!(w.name, "Test ZWO");
        assert_eq!(w.steps.len(), 6);
        assert_eq!(w.at(0.0).watts, Some(100));
        assert_eq!(w.at(65.0).watts, Some(200));
        assert!(w.at(185.0).flat_road);
        let _ = fs::remove_file(&file);
        let _ = fs::remove_dir(&dir);
    }
}
