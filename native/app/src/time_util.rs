//! Zero-dependency UTC timestamp formatting and parsing (civil calendar via Howard Hinnant's algorithm).

use std::time::{SystemTime, UNIX_EPOCH};

/// UTC timestamp as milliseconds since the Unix epoch.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Timestamp {
    pub millis: i64,
}

impl Timestamp {
    pub fn now() -> Self {
        let dur = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
        Self { millis: dur.as_millis() as i64 }
    }

    pub fn from_secs_f64(secs: f64) -> Self {
        Self { millis: (secs * 1000.0).round() as i64 }
    }

    pub fn add_secs(self, secs: f64) -> Self {
        Self { millis: self.millis + (secs * 1000.0).round() as i64 }
    }

    pub fn diff_secs(self, earlier: Self) -> f64 {
        (self.millis - earlier.millis) as f64 / 1000.0
    }

    pub fn diff_millis(self, earlier: Self) -> i64 {
        self.millis - earlier.millis
    }

    /// ISO-8601 UTC timestamp with millisecond precision ending in `Z`, matching Python `utc_stamp`.
    pub fn utc_stamp(self) -> String {
        let (y, m, d, hh, mm, ss, ms) = self.civil_utc();
        format!("{y:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}.{ms:03}Z")
    }

    /// ISO-8601 UTC timestamp with `+00:00`, matching Python `datetime.isoformat()`.
    pub fn isoformat(self) -> String {
        let (y, m, d, hh, mm, ss, ms) = self.civil_utc();
        format!("{y:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}.{ms:03}000+00:00")
    }

    /// Compact filename stamp `YYYYMMDD-HHMMSS-ffffff` matching Python `ride-{start:%Y%m%d-%H%M%S-%f}.gpx`.
    pub fn file_stamp(self) -> String {
        let (y, m, d, hh, mm, ss, ms) = self.civil_utc();
        format!("{y:04}{m:02}{d:02}-{hh:02}{mm:02}{ss:02}-{ms:03}000")
    }

    /// Short human-readable stamp like `09 Dec 10:00`.
    pub fn short_label(self) -> String {
        const MONTHS: [&str; 12] = [
            "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
        ];
        let (_, m, d, hh, mm, _, _) = self.civil_utc();
        let mon = MONTHS.get((m - 1) as usize).copied().unwrap_or("???");
        format!("{d:02} {mon} {hh:02}:{mm:02}")
    }

    pub fn civil_utc(self) -> (i64, u32, u32, u32, u32, u32, u32) {
        let secs = self.millis.div_euclid(1000);
        let ms = self.millis.rem_euclid(1000) as u32;
        let days = secs.div_euclid(86_400);
        let sod = secs.rem_euclid(86_400) as u32;
        let (y, m, d) = civil_from_days(days);
        (y, m, d, sod / 3600, (sod % 3600) / 60, sod % 60, ms)
    }

    /// Parse ISO-8601 timestamp with `Z` or `±HH:MM` offset.
    pub fn parse_iso(s: &str) -> Result<Self, String> {
        let s = s.trim();
        let (date_part, rest) = s
            .split_once('T')
            .or_else(|| s.split_once('t'))
            .or_else(|| s.split_once(' '))
            .ok_or_else(|| format!("invalid ISO timestamp: {s}"))?;
        let mut d = date_part.split('-');
        let y: i64 = d.next().and_then(|x| x.parse().ok()).ok_or("invalid year")?;
        let m: u32 = d.next().and_then(|x| x.parse().ok()).ok_or("invalid month")?;
        let day: u32 = d.next().and_then(|x| x.parse().ok()).ok_or("invalid day")?;

        if d.next().is_some() || !(1..=9999).contains(&y) || !(1..=12).contains(&m) || !(1..=31).contains(&day) {
            return Err("invalid calendar date".into());
        }
        let days = days_from_civil(y, m, day);
        if civil_from_days(days) != (y, m, day) {
            return Err("invalid calendar date".into());
        }

        let (time_part, offset_secs): (&str, i64) = if let Some(t) = rest.strip_suffix('Z').or_else(|| rest.strip_suffix('z')) {
            (t, 0)
        } else if let Some(idx) = rest.rfind(['+', '-']) {
            let (t, off) = rest.split_at(idx);
            let sign = if off.starts_with('-') { -1 } else { 1 };
            let off = &off[1..];
            let (oh, om) = off.split_once(':').ok_or("invalid timezone offset")?;
            let oh: i64 = oh.parse().map_err(|_| "invalid offset hour")?;
            let om: i64 = om.parse().map_err(|_| "invalid offset minute")?;
            if !(0..24).contains(&oh) || !(0..60).contains(&om) {
                return Err("invalid timezone offset".into());
            }
            (t, sign * (oh * 3600 + om * 60))
        } else {
            (rest, 0)
        };

        let (hms, frac) = time_part.split_once('.').map_or((time_part, ""), |(a, b)| (a, b));
        let mut t = hms.split(':');
        let hh: i64 = t.next().and_then(|x| x.parse().ok()).ok_or("invalid hour")?;
        let mm: i64 = t.next().and_then(|x| x.parse().ok()).ok_or("invalid minute")?;
        let ss: i64 = t.next().and_then(|x| x.parse().ok()).ok_or("invalid second")?;
        if t.next().is_some() || !(0..24).contains(&hh) || !(0..60).contains(&mm) || !(0..60).contains(&ss) {
            return Err("invalid time of day".into());
        }
        if time_part.ends_with('.') || !frac.bytes().all(|b| b.is_ascii_digit()) {
            return Err("invalid fractional seconds".into());
        }
        let ms: i64 = if frac.is_empty() {
            0
        } else {
            let mut padded = frac.chars().take(3).collect::<String>();
            while padded.len() < 3 {
                padded.push('0');
            }
            padded.parse().map_err(|_| "invalid fractional seconds")?
        };
        let secs = days * 86_400 + hh * 3600 + mm * 60 + ss - offset_secs;
        Ok(Self { millis: secs * 1000 + ms })
    }
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (y + i64::from(m <= 2), m as u32, d as u32)
}

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = y - i64::from(m <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = m as u64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d as u64 - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe as i64 - 719_468
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_dates_and_out_of_range_fields() {
        assert!(Timestamp::parse_iso("2024-02-29T23:59:59Z").is_ok());
        for invalid in [
            "2026-02-29T12:00:00Z", "2026-03-00T12:00:00Z", "2026-12-01T00:60:00Z",
            "2026-12-01T00:00:00.123badZ", "2026-12-01T00:00:00+9223372036854775807:00",
        ] {
            assert!(Timestamp::parse_iso(invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn iso_round_trip() {
        let ts = Timestamp::parse_iso("2026-12-09T10:00:00.123Z").unwrap();
        assert_eq!(ts.utc_stamp(), "2026-12-09T10:00:00.123Z");
        let ts2 = Timestamp::parse_iso("2026-12-09T05:00:00.123000-05:00").unwrap();
        assert_eq!(ts, ts2);
    }
}
