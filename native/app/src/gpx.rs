//! Crash-safe GPX 1.1 writer that rewrites closing tags after every sample.

use std::fs::{self, File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use spinlock_engine::terrain::Position;

use crate::time_util::Timestamp;

const FOOTER: &[u8] = b"</trkseg></trk></gpx>\n";

pub struct GpxLog {
    pub path: PathBuf,
    pub start: Timestamp,
    pub name: String,
    file: Option<File>,
    pub count: usize,
    pub new_segment: bool,
    replace: bool,
}

fn xml_escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            c => out.push(c),
        }
    }
    out
}

impl GpxLog {
    pub fn create(path: PathBuf, name: &str, demo: bool, start: Timestamp, replace: bool) -> Result<Self, String> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
        }
        let full_name = format!("{}{name}", if demo { "Demo - " } else { "Virtual ride - " });
        let mut opts = OpenOptions::new();
        opts.write(true);
        if replace {
            opts.create(true).truncate(true);
        } else {
            opts.create_new(true);
        }
        let file = opts.open(&path).map_err(|e| format!("cannot open {}: {e}", path.display()))?;
        let mut log = Self {
            path,
            start,
            name: full_name,
            file: Some(file),
            count: 0,
            new_segment: false,
            replace,
        };
        let header = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
             <gpx xmlns=\"http://www.topografix.com/GPX/1/1\" version=\"1.1\" creator=\"Spinlock\" \
             xmlns:gpxtpx=\"http://www.garmin.com/xmlschemas/TrackPointExtension/v1\">\n\
             <metadata><time>{}</time></metadata>\n\
             <trk><name>{}</name><type>VirtualRide</type><trkseg>\n",
            start.utc_stamp(),
            xml_escape(&log.name),
        );
        if let Err(e) = log.write_and_close_xml(header.as_bytes()) {
            log.file = None;
            let _ = fs::remove_file(&log.path);
            return Err(e);
        }
        Ok(log)
    }

    fn write_and_close_xml(&mut self, bytes: &[u8]) -> Result<(), String> {
        let f = self.file.as_mut().ok_or("GPX log closed")?;
        f.write_all(bytes).map_err(|e| format!("GPX write failed: {e}"))?;
        let pos = f.stream_position().map_err(|e| format!("GPX seek failed: {e}"))?;
        f.write_all(FOOTER).map_err(|e| format!("GPX footer write failed: {e}"))?;
        f.flush().map_err(|e| format!("GPX flush failed: {e}"))?;
        f.seek(SeekFrom::Start(pos)).map_err(|e| format!("GPX rewind failed: {e}"))?;
        Ok(())
    }

    pub fn append(
        &mut self,
        when: Timestamp,
        point: Position,
        watts: Option<f64>,
        cadence: Option<f64>,
        hr: Option<f64>,
    ) -> Result<(), String> {
        let mut tags = String::new();
        if let Some(w) = watts {
            tags.push_str(&format!("<power>{}</power>", (w.round() as i64).max(0)));
        }
        let mut sensor = String::new();
        if let Some(h) = hr {
            sensor.push_str(&format!("<gpxtpx:hr>{}</gpxtpx:hr>", h.round() as i64));
        }
        if let Some(c) = cadence {
            sensor.push_str(&format!("<gpxtpx:cad>{}</gpxtpx:cad>", c.round() as i64));
        }
        if !sensor.is_empty() {
            tags.push_str("<gpxtpx:TrackPointExtension>");
            tags.push_str(&sensor);
            tags.push_str("</gpxtpx:TrackPointExtension>");
        }
        let extensions = if tags.is_empty() {
            String::new()
        } else {
            format!("<extensions>{tags}</extensions>")
        };
        let boundary = if self.new_segment && self.count > 0 { "</trkseg><trkseg>\n" } else { "" };
        let line = format!(
            "{boundary}<trkpt lat=\"{:.7}\" lon=\"{:.7}\"><ele>{:.2}</ele><time>{}</time>{extensions}</trkpt>\n",
            point.lat,
            point.lon,
            point.elevation,
            when.utc_stamp(),
        );
        self.write_and_close_xml(line.as_bytes())?;
        self.count += 1;
        self.new_segment = false;
        Ok(())
    }

    pub fn sync(&mut self) -> Result<(), String> {
        if let Some(f) = self.file.as_mut() {
            f.flush().map_err(|e| format!("GPX flush failed: {e}"))?;
            f.sync_all().map_err(|e| format!("GPX fsync failed: {e}"))?;
        }
        Ok(())
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for GpxLog {
    fn drop(&mut self) {
        self.file = None;
        if self.count == 0 && !self.replace {
            let _ = fs::remove_file(&self.path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writes_virtual_ride_type_and_segments() {
        let dir = std::env::temp_dir().join(format!("spinlock-gpx-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let path = dir.join("test.gpx");
        let _ = fs::remove_file(&path);
        let start = Timestamp::parse_iso("2026-12-09T10:00:00.000Z").unwrap();
        {
            let mut log = GpxLog::create(path.clone(), "Kerber Hill", false, start, false).unwrap();
            let pos = Position { lat: 40.4, lon: -86.9, elevation: 190.0, grade: 0.02 };
            log.append(start, pos, Some(200.0), Some(85.0), Some(140.0)).unwrap();
            log.new_segment = true;
            log.append(start.add_secs(5.0), pos, Some(210.0), None, None).unwrap();
            log.sync().unwrap();
        }
        let xml = fs::read_to_string(&path).unwrap();
        assert!(xml.contains("<name>Virtual ride - Kerber Hill</name>"));
        assert!(xml.contains("<type>VirtualRide</type>"));
        assert!(xml.contains("</trkseg><trkseg>"));
        assert!(xml.ends_with("</trkseg></trk></gpx>\n"));
        let _ = fs::remove_file(&path);
        let _ = fs::remove_dir(&dir);
    }
}
