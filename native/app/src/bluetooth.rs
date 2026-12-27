//! Bluetooth FTMS and Heart Rate Service parser & transport (`btleplug`).

#[cfg(feature = "ble")]
use std::time::Instant;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;
use std::time::Duration;

pub const STALE_AFTER: Duration = Duration::from_secs(5);
pub const IO_TIMEOUT: Duration = Duration::from_secs(8);
pub const SCAN_TIMEOUT: Duration = Duration::from_secs(5);

const OP_REQUEST_CONTROL: &[u8] = &[0x00];
const OP_SET_POWER: u8 = 0x05;
const OP_START_RESUME: &[u8] = &[0x07];
const OP_STOP: &[u8] = &[0x08, 0x01];
const OP_PAUSE: &[u8] = &[0x08, 0x02];
const OP_SET_SIMULATION: u8 = 0x11;
const OP_RESPONSE: u8 = 0x80;
const STATUS_CONTROL_LOST: u8 = 0xFF;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DeviceInfo {
    pub name: String,
    pub address: String,
    pub roles: Vec<&'static str>,
    /// Signal strength in dBm, or None for a device the system remembers but does not hear.
    pub rssi: Option<i16>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct BikeSample {
    pub power: Option<f64>,
    pub cadence: Option<f64>,
    pub hr: Option<f64>,
}

/// Decode one FTMS Indoor Bike Data (0x2AD2) notification.
pub fn parse_bike_data(data: &[u8]) -> Result<BikeSample, String> {
    if data.len() < 2 {
        return Err("Truncated indoor bike data".into());
    }
    let flags = u16::from_le_bytes([data[0], data[1]]);
    let mut offset = if flags & 1 != 0 { 2usize } else { 4usize };
    if offset > data.len() {
        return Err("Truncated indoor bike data".into());
    }
    // (flag_bit, byte_size, field_kind: 0=skip, 1=cadence, 2=power, 3=hr)
    const FIELDS: [(u16, usize, u8); 12] = [
        (1, 2, 0), (2, 2, 1), (3, 2, 0),
        (4, 3, 0), (5, 2, 0), (6, 2, 2), (7, 2, 0),
        (8, 5, 0), (9, 1, 3), (10, 1, 0), (11, 2, 0),
        (12, 2, 0),
    ];
    let mut out = BikeSample::default();
    for (bit, size, kind) in FIELDS {
        if flags & (1 << bit) == 0 {
            continue;
        }
        if offset + size > data.len() {
            return Err("Truncated indoor bike data".into());
        }
        match kind {
            1 => {
                let raw = u16::from_le_bytes([data[offset], data[offset + 1]]);
                out.cadence = Some(raw as f64 / 2.0);
            }
            2 => {
                let raw = i16::from_le_bytes([data[offset], data[offset + 1]]);
                out.power = Some(raw as f64);
            }
            3 => {
                out.hr = Some(data[offset] as f64);
            }
            _ => {}
        }
        offset += size;
    }
    Ok(out)
}

/// Decode one Heart Rate Measurement (0x2A37) notification.
pub fn parse_heart_rate(data: &[u8]) -> Result<Option<f64>, String> {
    if data.is_empty() {
        return Err("Empty heart rate measurement".into());
    }
    let flags = data[0];
    let size = if flags & 1 != 0 { 2usize } else { 1usize };
    if data.len() < 1 + size {
        return Err("Truncated heart rate measurement".into());
    }
    if flags & 0x06 == 0x04 {
        return Ok(None); // Contact supported, not detected
    }
    let bpm = if size == 2 {
        u16::from_le_bytes([data[1], data[2]]) as f64
    } else {
        data[1] as f64
    };
    Ok(Some(bpm))
}

pub fn snap_power(range: (i16, i16, u16), watts: f64) -> Result<i16, String> {
    let (min_w, max_w, step) = range;
    if step == 0 || min_w > max_w {
        return Err("Invalid trainer power range.".into());
    }
    if !watts.is_finite() || watts < min_w as f64 || watts > max_w as f64 {
        return Err(format!("Target power must be between {min_w} and {max_w} W."));
    }
    let step_i = step as i32;
    let max_idx = (max_w as i32 - min_w as i32) / step_i;
    let idx = (((watts - min_w as f64) / step as f64).round() as i32).clamp(0, max_idx);
    Ok((min_w as i32 + step_i * idx) as i16)
}

pub fn encode_power(watts: i16) -> [u8; 3] {
    let b = watts.to_le_bytes();
    [OP_SET_POWER, b[0], b[1]]
}

pub fn encode_simulation(grade_fraction: f64, grade_range: Option<(f64, f64)>) -> Result<[u8; 7], String> {
    if !grade_fraction.is_finite() || !(-3.2768..=3.2767).contains(&grade_fraction) {
        return Err("Grade outside FTMS representable range.".into());
    }
    let clamped = match grade_range {
        Some((lo, hi)) => grade_fraction.clamp(lo, hi),
        None => grade_fraction,
    };
    let grade = (clamped * 10_000.0).round() as i16;
    let g = grade.to_le_bytes();
    Ok([OP_SET_SIMULATION, 0, 0, g[0], g[1], 40, 51])
}

fn ftms_error_desc(code: u8) -> &'static str {
    match code {
        2 => "not supported",
        3 => "invalid parameter",
        4 => "operation failed",
        5 => "control not permitted",
        _ => "unknown error",
    }
}

#[cfg(feature = "ble")]
mod ble_impl {
    use super::*;
    use btleplug::api::{BDAddr, Central, CentralEvent, Characteristic, Manager as _, Peripheral as _, ScanFilter, WriteType};
    use btleplug::platform::{Adapter, Manager, Peripheral};
    use futures_lite::StreamExt;
    use std::sync::atomic::Ordering;
    use std::sync::Mutex;
    use tokio::sync::{mpsc, oneshot};
    use uuid::Uuid;

    const fn sig_uuid(num: u16) -> Uuid {
        Uuid::from_u128(0x0000_0000_0000_1000_8000_0080_5f9b_34fb | ((num as u128) << 96))
    }

    const FTMS: Uuid = sig_uuid(0x1826);
    const HEART_RATE: Uuid = sig_uuid(0x180D);
    const BIKE_DATA: Uuid = sig_uuid(0x2AD2);
    const FEATURE: Uuid = sig_uuid(0x2ACC);
    const CONTROL: Uuid = sig_uuid(0x2AD9);
    const STATUS: Uuid = sig_uuid(0x2ADA);
    const POWER_RANGE: Uuid = sig_uuid(0x2AD8);
    const INCLINATION_RANGE: Uuid = sig_uuid(0x2AD5);
    const HR_DATA: Uuid = sig_uuid(0x2A37);

    #[derive(Default)]
    struct SharedTelemetry {
        power: Option<(f64, Instant)>,
        cadence: Option<(f64, Instant)>,
        hr: Option<(f64, Instant)>,
        strap: Option<(f64, Instant)>,
        connected: bool,
        hr_connected: bool,
        control_lost: bool,
        control_issue: Option<String>,
    }

    enum Cmd {
        SetPower(i16, oneshot::Sender<Result<(), String>>),
        SetGrade(f64, oneshot::Sender<Result<(), String>>),
        Pause(oneshot::Sender<Result<(), String>>),
        FreeRide { release: bool, reply: oneshot::Sender<Result<(), String>> },
        Shutdown(oneshot::Sender<()>),
    }

    pub struct Trainer {
        has_hr_strap: bool,
        pub can_simulate: bool,
        pub power_range: Option<(i16, i16, u16)>,
        pub grade_range: Option<(f64, f64)>,
        shared: Arc<Mutex<SharedTelemetry>>,
        tx: Option<mpsc::UnboundedSender<Cmd>>,
        thread: Option<std::thread::JoinHandle<()>>,
    }

    async fn get_adapter() -> Result<Adapter, String> {
        let manager = Manager::new().await.map_err(|e| format!("Bluetooth init failed: {e}"))?;
        let adapters = manager.adapters().await.map_err(|e| format!("Bluetooth adapter lookup failed: {e}"))?;
        adapters.into_iter().next().ok_or_else(|| "No Bluetooth adapter found.".into())
    }

    async fn discover_all(adapter: &Adapter) -> Result<Vec<(DeviceInfo, Peripheral)>, String> {
        adapter
            .start_scan(ScanFilter::default())
            .await
            .map_err(|e| format!("Bluetooth scan failed: {e}"))?;
        tokio::time::sleep(SCAN_TIMEOUT).await;
        let _ = adapter.stop_scan().await;
        list_devices(adapter).await
    }

    async fn list_devices(adapter: &Adapter) -> Result<Vec<(DeviceInfo, Peripheral)>, String> {
        let peripherals = adapter.peripherals().await.map_err(|e| format!("Bluetooth scan failed: {e}"))?;
        let mut out = Vec::new();
        for p in peripherals {
            let props = p.properties().await.ok().flatten();
            let addr = props
                .as_ref()
                .filter(|pr| pr.address != BDAddr::default()) // macOS hides the address
                .map(|pr| pr.address.to_string())
                .unwrap_or_else(|| p.id().to_string());
            let name = props
                .as_ref()
                .and_then(|pr| pr.local_name.clone())
                .filter(|n| !n.is_empty())
                .unwrap_or_else(|| addr.clone());
            let services = props.as_ref().map(|pr| &pr.services[..]).unwrap_or(&[]);
            let mut roles = Vec::new();
            if services.contains(&FTMS) {
                roles.push("trainer");
            }
            if services.contains(&HEART_RATE) {
                roles.push("heart-rate");
            }
            let rssi = props.as_ref().and_then(|pr| pr.rssi);
            out.push((DeviceInfo { name, address: addr, roles, rssi }, p));
        }
        out.sort_by(|a, b| {
            a.0.roles
                .is_empty()
                .cmp(&b.0.roles.is_empty())
                .then_with(|| a.0.name.to_lowercase().cmp(&b.0.name.to_lowercase()))
                .then_with(|| a.0.address.cmp(&b.0.address))
        });
        Ok(out)
    }

    fn select_device<'a>(devices: &'a [(DeviceInfo, Peripheral)], selector: &str) -> Result<&'a Peripheral, String> {
        let sel = selector.to_lowercase();
        let mut matches: Vec<&Peripheral> = devices
            .iter()
            .filter(|(info, _)| info.address.to_lowercase() == sel)
            .map(|(_, p)| p)
            .collect();
        if matches.is_empty() {
            matches = devices
                .iter()
                .filter(|(info, _)| info.name.to_lowercase() == sel)
                .map(|(_, p)| p)
                .collect();
        }
        match matches.len() {
            0 => Err(format!("Bluetooth device '{selector}' not found; scan and check that it is awake.")),
            1 => Ok(matches[0]),
            _ => Err(format!("Multiple devices named '{selector}'; select an address from the scan.")),
        }
    }

    fn find_char(p: &Peripheral, uuid: Uuid) -> Option<Characteristic> {
        p.characteristics().into_iter().find(|c| c.uuid == uuid)
    }

    pub fn scan_devices() -> Result<Vec<DeviceInfo>, String> {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|e| format!("BLE runtime failed: {e}"))?;
        rt.block_on(async {
            let adapter = get_adapter().await?;
            let found = discover_all(&adapter).await?;
            Ok(found.into_iter().map(|(info, _)| info).collect())
        })
    }

    /// Scan until dropped, sending the devices seen so far about once a second. A failed scan sends its
    /// error and tries again, so turning Bluetooth on is enough to recover.
    pub struct LiveScan {
        updates: std::sync::mpsc::Receiver<Result<Vec<DeviceInfo>, String>>,
    }

    impl LiveScan {
        pub fn start() -> Self {
            let (tx, updates) = std::sync::mpsc::channel();
            std::thread::spawn(move || {
                let rt = match tokio::runtime::Builder::new_current_thread().enable_all().build() {
                    Ok(r) => r,
                    Err(e) => {
                        let _ = tx.send(Err(format!("BLE runtime failed: {e}")));
                        return;
                    }
                };
                rt.block_on(async {
                    loop {
                        let scan: Result<(), String> = async {
                            let adapter = get_adapter().await?;
                            adapter
                                .start_scan(ScanFilter::default())
                                .await
                                .map_err(|e| format!("Bluetooth scan failed: {e}"))?;
                            loop {
                                tokio::time::sleep(Duration::from_millis(800)).await;
                                let found = list_devices(&adapter).await?;
                                if tx.send(Ok(found.into_iter().map(|(info, _)| info).collect())).is_err() {
                                    let _ = adapter.stop_scan().await;
                                    return Ok(());
                                }
                            }
                        }
                        .await;
                        // A closed channel means the scan screen is gone.
                        let Err(problem) = scan else { return };
                        if tx.send(Err(problem)).is_err() {
                            return;
                        }
                        tokio::time::sleep(Duration::from_secs(2)).await;
                    }
                });
            });
            Self { updates }
        }

        /// The newest update since the last call, if any.
        pub fn latest(&self) -> Option<Result<Vec<DeviceInfo>, String>> {
            self.updates.try_iter().last()
        }
    }

    impl Trainer {
        /// Connect, or give up and disconnect soon after `cancel` is set or a signal asks Spinlock to stop.
        pub fn connect(selector: String, hr_selector: Option<String>, cancel: Arc<AtomicBool>) -> Result<Self, String> {
            let shared = Arc::new(Mutex::new(SharedTelemetry::default()));
            let (init_tx, init_rx) = std::sync::mpsc::channel::<Result<(bool, Option<(i16, i16, u16)>, Option<(f64, f64)>), String>>();
            let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel::<Cmd>();
            let has_hr_strap = hr_selector.is_some();
            let shared_bg = Arc::clone(&shared);

            let thread = std::thread::spawn(move || {
                let rt = match tokio::runtime::Builder::new_current_thread().enable_all().build() {
                    Ok(r) => r,
                    Err(e) => {
                        let _ = init_tx.send(Err(format!("BLE runtime failed: {e}")));
                        return;
                    }
                };
                rt.block_on(async move {
                    let mut scanner: Option<Adapter> = None;
                    let mut conn_trainer: Option<Peripheral> = None;
                    let mut conn_strap: Option<Peripheral> = None;
                    let cancelled = async {
                        while !crate::interrupted() && !cancel.load(Ordering::Relaxed) {
                            tokio::time::sleep(Duration::from_millis(100)).await;
                        }
                        Err("Interrupted while connecting to trainer.".to_string())
                    };
                    let connecting = async {
                        let adapter = get_adapter().await?;
                        scanner = Some(adapter.clone());
                        let devices = discover_all(&adapter).await?;
                        scanner = None;
                        let trainer = select_device(&devices, &selector)?.clone();
                        let strap = match &hr_selector {
                            Some(sel) => Some(select_device(&devices, sel)?.clone()),
                            None => None,
                        };
                        conn_trainer = Some(trainer.clone());
                        tokio::time::timeout(IO_TIMEOUT, trainer.connect())
                            .await
                            .map_err(|_| "Trainer connection timed out.".to_string())?
                            .map_err(|e| format!("Trainer connection failed: {e}"))?;
                        tokio::time::timeout(IO_TIMEOUT, trainer.discover_services())
                            .await
                            .map_err(|_| "Service discovery timed out.".to_string())?
                            .map_err(|e| format!("Service discovery failed: {e}"))?;

                        let bike_char = find_char(&trainer, BIKE_DATA)
                            .ok_or_else(|| "Selected trainer does not expose FTMS Indoor Bike Data.".to_string())?;
                        tokio::time::timeout(IO_TIMEOUT, trainer.subscribe(&bike_char))
                            .await
                            .map_err(|_| "Indoor bike subscription timed out.".to_string())?
                            .map_err(|e| format!("Indoor bike subscription failed: {e}"))?;

                        let mut power_range = None;
                        let mut grade_range = None;
                        let mut can_simulate = false;
                        let control_char = find_char(&trainer, CONTROL);
                        if let (Some(feat_char), Some(ctrl)) = (find_char(&trainer, FEATURE), &control_char) {
                            let data = tokio::time::timeout(IO_TIMEOUT, trainer.read(&feat_char))
                                .await
                                .map_err(|_| "FTMS feature read timed out.".to_string())?
                                .map_err(|e| format!("FTMS feature read failed: {e}"))?;
                            if data.len() >= 8 {
                                let target = u32::from_le_bytes([data[4], data[5], data[6], data[7]]);
                                if target & (1 << 3) != 0 {
                                    if let Some(pr_char) = find_char(&trainer, POWER_RANGE) {
                                        let pr = tokio::time::timeout(IO_TIMEOUT, trainer.read(&pr_char))
                                            .await
                                            .map_err(|_| "FTMS power range read timed out.".to_string())?
                                            .map_err(|e| format!("FTMS power range read failed: {e}"))?;
                                        if pr.len() >= 6 {
                                            let lo = i16::from_le_bytes([pr[0], pr[1]]);
                                            let hi = i16::from_le_bytes([pr[2], pr[3]]);
                                            let step = u16::from_le_bytes([pr[4], pr[5]]);
                                            if lo <= hi && step > 0 {
                                                power_range = Some((lo, hi, step));
                                            }
                                        }
                                    }
                                }
                                can_simulate = (target & (1 << 13)) != 0;
                                if can_simulate {
                                    if let Some(ir_char) = find_char(&trainer, INCLINATION_RANGE) {
                                        let ir = tokio::time::timeout(IO_TIMEOUT, trainer.read(&ir_char))
                                            .await
                                            .map_err(|_| "FTMS inclination range read timed out.".to_string())?
                                            .map_err(|e| format!("FTMS inclination range read failed: {e}"))?;
                                        if ir.len() >= 6 {
                                            let lo = i16::from_le_bytes([ir[0], ir[1]]);
                                            let hi = i16::from_le_bytes([ir[2], ir[3]]);
                                            if lo <= hi {
                                                grade_range = Some((lo as f64 / 1000.0, hi as f64 / 1000.0));
                                            }
                                        }
                                    }
                                }
                                if power_range.is_some() || can_simulate {
                                    tokio::time::timeout(IO_TIMEOUT, trainer.subscribe(ctrl))
                                        .await
                                        .map_err(|_| "FTMS control point subscription timed out.".to_string())?
                                        .map_err(|e| format!("FTMS control point subscription failed: {e}"))?;
                                    if let Some(st_char) = find_char(&trainer, STATUS) {
                                        tokio::time::timeout(IO_TIMEOUT, trainer.subscribe(&st_char))
                                            .await
                                            .map_err(|_| "FTMS status subscription timed out.".to_string())?
                                            .map_err(|e| format!("FTMS status subscription failed: {e}"))?;
                                    }
                                }
                            }
                        }


                        let mut hr_peripheral = None;
                        if let Some(s) = strap {
                            if s.id() != trainer.id() {
                                conn_strap = Some(s.clone());
                                tokio::time::timeout(IO_TIMEOUT, s.connect())
                                    .await
                                    .map_err(|_| "Heart-rate connection timed out.".to_string())?
                                    .map_err(|e| format!("Heart-rate connection failed: {e}"))?;
                                tokio::time::timeout(IO_TIMEOUT, s.discover_services())
                                    .await
                                    .map_err(|_| "Heart-rate service discovery timed out.".to_string())?
                                    .map_err(|e| format!("Heart-rate service discovery failed: {e}"))?;
                            }
                            let hr_char = find_char(&s, HR_DATA)
                                .ok_or_else(|| "Selected device does not expose Heart Rate Measurement.".to_string())?;
                            tokio::time::timeout(IO_TIMEOUT, s.subscribe(&hr_char))
                                .await
                                .map_err(|_| "Heart-rate subscription timed out.".to_string())?
                                .map_err(|e| format!("Heart-rate subscription failed: {e}"))?;
                            hr_peripheral = Some(s);
                        } else if let Some(hr_char) = find_char(&trainer, HR_DATA) {
                            let _ = tokio::time::timeout(IO_TIMEOUT, trainer.subscribe(&hr_char)).await;
                        }

                        {
                            let mut st = shared_bg.lock().unwrap();
                            st.connected = true;
                            st.hr_connected = hr_peripheral.is_some();
                        }
                        Ok((adapter, trainer, hr_peripheral, control_char, can_simulate, power_range, grade_range))
                    };
                    let setup: Result<(Adapter, Peripheral, Option<Peripheral>, Option<Characteristic>, bool, Option<(i16, i16, u16)>, Option<(f64, f64)>), String> = futures_lite::future::or(connecting, cancelled).await;

                    let (adapter, trainer, hr_peripheral, control_char, _can_simulate, _power_range, grade_range) = match setup {
                        Ok(ok) => {
                            let _ = init_tx.send(Ok((ok.4, ok.5, ok.6)));
                            ok
                        }
                        Err(e) => {
                            if let Some(ref scanning) = scanner {
                                let _ = tokio::time::timeout(Duration::from_secs(3), scanning.stop_scan()).await;
                            }
                            // Clean up any partially established BLE links so BlueZ doesn't hold the device
                            if let Some(ref s) = conn_strap {
                                let _ = tokio::time::timeout(Duration::from_secs(3), s.disconnect()).await;
                            }
                            if let Some(ref t) = conn_trainer {
                                let _ = tokio::time::timeout(Duration::from_secs(3), t.disconnect()).await;
                            }
                            let _ = init_tx.send(Err(e));
                            return;
                        }
                    };

                    let same_device_hr = hr_peripheral.as_ref().is_some_and(|s| s.id() == trainer.id());
                    let trainer_id = trainer.id();
                    let distinct_strap_id = hr_peripheral
                        .as_ref()
                        .filter(|s| s.id() != trainer_id)
                        .map(|s| s.id());
                    let mut bg_tasks = Vec::new();
                    let (disc_tx, disc_rx) = tokio::sync::watch::channel(false);

                    // Notification listener for trainer
                    let (resp_tx, mut resp_rx) = mpsc::unbounded_channel::<(u8, u8)>();
                    let shared_notif = Arc::clone(&shared_bg);
                    let mut stream = trainer.notifications().await.ok();
                    let resp_tx_bg = resp_tx.clone();
                    let disc_tx_notif = disc_tx.clone();
                    bg_tasks.push(tokio::spawn(async move {
                        if let Some(ref mut strm) = stream {
                            while let Some(n) = strm.next().await {
                                let now = Instant::now();
                                if n.uuid == BIKE_DATA {
                                    if let Ok(s) = parse_bike_data(&n.value) {
                                        let mut st = shared_notif.lock().unwrap();
                                        if let Some(p) = s.power { st.power = Some((p, now)); }
                                        if let Some(c) = s.cadence { st.cadence = Some((c, now)); }
                                        if let Some(h) = s.hr { st.hr = Some((h, now)); }
                                    }
                                } else if n.uuid == HR_DATA {
                                    if let Ok(Some(bpm)) = parse_heart_rate(&n.value) {
                                        let mut st = shared_notif.lock().unwrap();
                                        st.hr = Some((bpm, now));
                                        if same_device_hr {
                                            st.strap = Some((bpm, now));
                                        }
                                    }
                                } else if n.uuid == CONTROL {
                                    if n.value.len() >= 3 && n.value[0] == OP_RESPONSE {
                                        let _ = resp_tx_bg.send((n.value[1], n.value[2]));
                                    }
                                } else if n.uuid == STATUS && n.value.first() == Some(&STATUS_CONTROL_LOST) {
                                    let mut st = shared_notif.lock().unwrap();
                                    st.control_lost = true;
                                    st.control_issue = Some("Trainer control permission lost.".into());
                                }
                            }
                        }
                        let mut st = shared_notif.lock().unwrap();
                        st.connected = false;
                        if same_device_hr {
                            st.hr_connected = false;
                        }
                        let _ = disc_tx_notif.send(true);
                    }));

                    if let Some(ref strap) = hr_peripheral {
                        if strap.id() != trainer_id {
                            let shared_hr = Arc::clone(&shared_bg);
                            if let Ok(mut hr_stream) = strap.notifications().await {
                                bg_tasks.push(tokio::spawn(async move {
                                    while let Some(n) = hr_stream.next().await {
                                        if n.uuid == HR_DATA {
                                            if let Ok(Some(bpm)) = parse_heart_rate(&n.value) {
                                                shared_hr.lock().unwrap().strap = Some((bpm, Instant::now()));
                                            }
                                        }
                                    }
                                    shared_hr.lock().unwrap().hr_connected = false;
                                }));
                            }
                        }
                    }

                    // Adapter event listener + bounded periodic connection check (handles BlueZ drops & adapter loss)
                    if let Ok(mut events) = adapter.events().await {
                        let shared_ev = Arc::clone(&shared_bg);
                        let t_id = trainer_id.clone();
                        let s_id = distinct_strap_id.clone();
                        let disc_tx_ev = disc_tx.clone();
                        bg_tasks.push(tokio::spawn(async move {
                            while let Some(ev) = events.next().await {
                                if let CentralEvent::DeviceDisconnected(id) = ev {
                                    let mut st = shared_ev.lock().unwrap();
                                    if id == t_id {
                                        st.connected = false;
                                        if same_device_hr {
                                            st.hr_connected = false;
                                        }
                                        let _ = disc_tx_ev.send(true);
                                    }
                                    if s_id.as_ref() == Some(&id) {
                                        st.hr_connected = false;
                                    }
                                }
                            }
                        }));
                    }
                    {
                        let shared_poll = Arc::clone(&shared_bg);
                        let trainer_poll = trainer.clone();
                        let strap_poll = hr_peripheral.as_ref().filter(|s| s.id() != trainer_id).cloned();
                        let disc_tx_poll = disc_tx.clone();
                        bg_tasks.push(tokio::spawn(async move {
                            let mut interval = tokio::time::interval(Duration::from_millis(500));
                            interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                            let mut trainer_errs = 0u8;
                            let mut strap_errs = 0u8;
                            loop {
                                interval.tick().await;
                                match tokio::time::timeout(Duration::from_millis(1500), trainer_poll.is_connected()).await {
                                    Ok(Ok(true)) => trainer_errs = 0,
                                    Ok(Ok(false)) => {
                                        let mut st = shared_poll.lock().unwrap();
                                        st.connected = false;
                                        if same_device_hr {
                                            st.hr_connected = false;
                                        }
                                        let _ = disc_tx_poll.send(true);
                                        break;
                                    }
                                    _ => {
                                        trainer_errs = trainer_errs.saturating_add(1);
                                        if trainer_errs >= 3 {
                                            let mut st = shared_poll.lock().unwrap();
                                            st.connected = false;
                                            if same_device_hr {
                                                st.hr_connected = false;
                                            }
                                            let _ = disc_tx_poll.send(true);
                                            break;
                                        }
                                    }
                                }
                                if let Some(ref s) = strap_poll {
                                    match tokio::time::timeout(Duration::from_millis(1500), s.is_connected()).await {
                                        Ok(Ok(true)) => {
                                            strap_errs = 0;
                                            shared_poll.lock().unwrap().hr_connected = true;
                                        }
                                        Ok(Ok(false)) => {
                                            shared_poll.lock().unwrap().hr_connected = false;
                                        }
                                        _ => {
                                            strap_errs = strap_errs.saturating_add(1);
                                            if strap_errs >= 3 {
                                                shared_poll.lock().unwrap().hr_connected = false;
                                            }
                                        }
                                    }
                                }
                            }
                        }));
                    }

                    let mut owns_control = false;
                    let mut running = false;
                    let mut mode: Option<&'static str> = None;

                    async fn wait_disconnected(disc_rx: &mut tokio::sync::watch::Receiver<bool>) {
                        loop {
                            if *disc_rx.borrow() {
                                return;
                            }
                            if disc_rx.changed().await.is_err() {
                                return;
                            }
                        }
                    }

                    async fn send_cmd(
                        trainer: &Peripheral,
                        ctrl: &Option<Characteristic>,
                        resp_rx: &mut mpsc::UnboundedReceiver<(u8, u8)>,
                        disc_rx: &mut tokio::sync::watch::Receiver<bool>,
                        data: &[u8],
                    ) -> Result<(), String> {
                        if *disc_rx.borrow() {
                            return Err("Trainer disconnected.".into());
                        }
                        let ctrl = ctrl.as_ref().ok_or_else(|| "FTMS control not available.".to_string())?;
                        while resp_rx.try_recv().is_ok() {}
                        let op = data[0];
                        enum WriteOrDisc {
                            Done(Result<Result<(), btleplug::Error>, tokio::time::error::Elapsed>),
                            Disconnected,
                        }
                        let write_res = futures_lite::future::or(
                            async {
                                WriteOrDisc::Done(
                                    tokio::time::timeout(IO_TIMEOUT, trainer.write(ctrl, data, WriteType::WithResponse))
                                        .await,
                                )
                            },
                            async {
                                wait_disconnected(disc_rx).await;
                                WriteOrDisc::Disconnected
                            },
                        )
                        .await;
                        match write_res {
                            WriteOrDisc::Disconnected => return Err("Trainer disconnected.".into()),
                            WriteOrDisc::Done(res) => res
                                .map_err(|_| format!("FTMS write 0x{op:02x} timed out"))?
                                .map_err(|e| format!("FTMS write 0x{op:02x} failed: {e}"))?,
                        }
                        let deadline = Instant::now() + IO_TIMEOUT;
                        loop {
                            if *disc_rx.borrow() {
                                return Err("Trainer disconnected.".into());
                            }
                            let left = deadline.saturating_duration_since(Instant::now());
                            if left.is_zero() {
                                return Err(format!("FTMS operation 0x{op:02x}: no confirmation"));
                            }
                            enum RecvOrDisc {
                                Msg(Result<Option<(u8, u8)>, tokio::time::error::Elapsed>),
                                Disconnected,
                            }
                            let recv_res = futures_lite::future::or(
                                async { RecvOrDisc::Msg(tokio::time::timeout(left, resp_rx.recv()).await) },
                                async {
                                    wait_disconnected(disc_rx).await;
                                    RecvOrDisc::Disconnected
                                },
                            )
                            .await;
                            match recv_res {
                                RecvOrDisc::Disconnected => return Err("Trainer disconnected.".into()),
                                RecvOrDisc::Msg(Ok(Some((ack_op, code)))) if ack_op == op => {
                                    if code == 1 {
                                        return Ok(());
                                    }
                                    return Err(format!("FTMS operation 0x{op:02x}: {}", ftms_error_desc(code)));
                                }
                                RecvOrDisc::Msg(Ok(Some(_))) => continue,
                                RecvOrDisc::Msg(_) => {
                                    return Err(format!("FTMS operation 0x{op:02x}: no confirmation"));
                                }
                            }
                        }
                    }

                    let mut cmd_disc_rx = disc_rx.clone();
                    while let Some(cmd) = cmd_rx.recv().await {
                        match cmd {
                            Cmd::SetPower(watts, reply) => {
                                let res = async {
                                    if !owns_control {
                                        send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_REQUEST_CONTROL).await?;
                                        owns_control = true;
                                    }
                                    send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, &encode_power(watts)).await?;
                                    mode = Some("erg");
                                    if !running {
                                        send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_START_RESUME).await?;
                                        running = true;
                                    }
                                    Ok(())
                                }
                                .await;
                                let _ = reply.send(res);
                            }
                            Cmd::SetGrade(grade, reply) => {
                                let res = async {
                                    let pkt = encode_simulation(grade, grade_range)?;
                                    if !owns_control {
                                        send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_REQUEST_CONTROL).await?;
                                        owns_control = true;
                                    }
                                    send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, &pkt).await?;
                                    mode = Some("sim");
                                    if !running {
                                        send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_START_RESUME).await?;
                                        running = true;
                                    }
                                    Ok(())
                                }
                                .await;
                                let _ = reply.send(res);
                            }
                            Cmd::Pause(reply) => {
                                let res = if owns_control && running {
                                    let r = send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_PAUSE).await;
                                    if r.is_ok() {
                                        running = false;
                                    }
                                    r
                                } else {
                                    Ok(())
                                };
                                let _ = reply.send(res);
                            }
                            Cmd::FreeRide { release, reply } => {
                                let res = if owns_control && mode.is_some() {
                                    let r = send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_STOP).await;
                                    if r.is_ok() {
                                        running = false;
                                        mode = None;
                                    }
                                    r
                                } else {
                                    Ok(())
                                };
                                // Keep control after a failed Stop so shutdown can retry before disconnecting.
                                if release && res.is_ok() {
                                    owns_control = false;
                                }
                                let _ = reply.send(res);
                            }
                            Cmd::Shutdown(done) => {
                                if owns_control && shared_bg.lock().unwrap().connected {
                                    let _ = send_cmd(&trainer, &control_char, &mut resp_rx, &mut cmd_disc_rx, OP_STOP).await;
                                }
                                for handle in bg_tasks.drain(..) {
                                    handle.abort();
                                }
                                if let Some(ref s) = hr_peripheral {
                                    if s.id() != trainer_id {
                                        let _ = tokio::time::timeout(IO_TIMEOUT, s.disconnect()).await;
                                    }
                                }
                                let _ = tokio::time::timeout(IO_TIMEOUT, trainer.disconnect()).await;
                                let _ = done.send(());
                                break;
                            }
                        }
                    }
                });
            });

            let (can_simulate, power_range, grade_range) = init_rx
                .recv()
                .map_err(|_| "Bluetooth worker stopped unexpectedly.".to_string())??;
            Ok(Self {
                has_hr_strap,
                can_simulate,
                power_range,
                grade_range,
                shared,
                tx: Some(cmd_tx),
                thread: Some(thread),
            })
        }

        pub fn connected(&self) -> bool {
            self.shared.lock().unwrap().connected
        }

        pub fn control_lost(&self) -> bool {
            self.shared.lock().unwrap().control_lost
        }

        pub fn stop_reason(&self) -> Option<String> {
            let st = self.shared.lock().unwrap();
            if st.control_lost {
                Some(st.control_issue.clone().unwrap_or_else(|| "Trainer control permission lost.".into()))
            } else if !st.connected {
                Some("Trainer disconnected. Ride stopped.".into())
            } else {
                None
            }
        }

        /// True once a separate heart-rate strap has dropped its connection.
        #[cfg(feature = "gui")]
        pub fn strap_lost(&self) -> bool {
            self.has_hr_strap && !self.shared.lock().unwrap().hr_connected
        }

        pub fn can_erg(&self) -> bool {
            self.power_range.is_some()
        }

        pub fn supported_power(&self, watts: f64) -> Result<i16, String> {
            let range = self.power_range.ok_or_else(|| "Trainer does not support ERG.".to_string())?;
            snap_power(range, watts)
        }

        pub fn telemetry(&self) -> (Option<f64>, Option<f64>, Option<f64>) {
            let st = self.shared.lock().unwrap();
            let now = Instant::now();
            let fresh = |slot: Option<(f64, Instant)>| -> Option<f64> {
                slot.and_then(|(v, t)| (now.saturating_duration_since(t) <= STALE_AFTER).then_some(v))
            };
            let power = if st.connected { fresh(st.power) } else { None };
            let cadence = if st.connected { fresh(st.cadence) } else { None };
            let hr = if self.has_hr_strap {
                if st.hr_connected { fresh(st.strap) } else { None }
            } else if st.connected {
                fresh(st.hr)
            } else {
                None
            };
            (power, cadence, hr)
        }

        pub fn set_power(&self, watts: i16) -> Result<(), String> {
            let (tx, rx) = oneshot::channel();
            self.tx.as_ref().ok_or("Trainer closed")?.send(Cmd::SetPower(watts, tx)).map_err(|_| "Trainer closed")?;
            rx.blocking_recv().map_err(|_| "Trainer closed".to_string())?
        }

        pub fn set_grade(&self, grade: f64) -> Result<(), String> {
            let (tx, rx) = oneshot::channel();
            self.tx.as_ref().ok_or("Trainer closed")?.send(Cmd::SetGrade(grade, tx)).map_err(|_| "Trainer closed")?;
            rx.blocking_recv().map_err(|_| "Trainer closed".to_string())?
        }

        pub fn pause(&self) -> Result<(), String> {
            let (tx, rx) = oneshot::channel();
            self.tx.as_ref().ok_or("Trainer closed")?.send(Cmd::Pause(tx)).map_err(|_| "Trainer closed")?;
            rx.blocking_recv().map_err(|_| "Trainer closed".to_string())?
        }

        pub fn free_ride(&self) -> Result<(), String> {
            self.end_resistance(false)
        }

        /// Take off the resistance and give up control between rides. The connection and its readings stay.
        #[cfg(feature = "gui")]
        pub fn release(&self) -> Result<(), String> {
            self.end_resistance(true)
        }

        fn end_resistance(&self, release: bool) -> Result<(), String> {
            let (reply, rx) = oneshot::channel();
            self.tx.as_ref().ok_or("Trainer closed")?.send(Cmd::FreeRide { release, reply }).map_err(|_| "Trainer closed")?;
            rx.blocking_recv().map_err(|_| "Trainer closed".to_string())?
        }
    }

    impl Drop for Trainer {
        fn drop(&mut self) {
            if let Some(tx) = self.tx.take() {
                let (done_tx, done_rx) = oneshot::channel();
                let _ = tx.send(Cmd::Shutdown(done_tx));
                let _ = done_rx.blocking_recv();
            }
            if let Some(h) = self.thread.take() {
                let _ = h.join();
            }
        }
    }
}

#[cfg(not(feature = "ble"))]
mod ble_impl {
    use super::*;

    pub struct Trainer {
        pub can_simulate: bool,
    }

    pub fn scan_devices() -> Result<Vec<DeviceInfo>, String> {
        Err("This build was compiled without Bluetooth support (enable the 'ble' feature).".into())
    }

    pub struct LiveScan;

    impl LiveScan {
        pub fn start() -> Self { Self }
        pub fn latest(&self) -> Option<Result<Vec<DeviceInfo>, String>> { Some(scan_devices()) }
    }

    impl Trainer {
        pub fn connect(_selector: String, _hr_selector: Option<String>, _cancel: Arc<AtomicBool>) -> Result<Self, String> {
            Err("This build was compiled without Bluetooth support (enable the 'ble' feature).".into())
        }
        pub fn connected(&self) -> bool { false }
        pub fn control_lost(&self) -> bool { false }
        pub fn stop_reason(&self) -> Option<String> { None }
        pub fn can_erg(&self) -> bool { false }
        pub fn supported_power(&self, _watts: f64) -> Result<i16, String> { Err("No BLE".into()) }
        pub fn telemetry(&self) -> (Option<f64>, Option<f64>, Option<f64>) { (None, None, None) }
        pub fn set_power(&self, _watts: i16) -> Result<(), String> { Ok(()) }
        pub fn set_grade(&self, _grade: f64) -> Result<(), String> { Ok(()) }
        pub fn pause(&self) -> Result<(), String> { Ok(()) }
        pub fn free_ride(&self) -> Result<(), String> { Ok(()) }
        #[cfg(feature = "gui")]
        pub fn release(&self) -> Result<(), String> { Ok(()) }
        #[cfg(feature = "gui")]
        pub fn strap_lost(&self) -> bool { false }
    }
}

#[cfg(feature = "gui")]
pub use ble_impl::LiveScan;
pub use ble_impl::{scan_devices, Trainer};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_ftms_bike_and_hr_packets() {
        // flags: bit0=1 (no speed), bit2=1 (cadence), bit6=1 (power), bit9=1 (hr)
        let flags: u16 = (1 << 0) | (1 << 2) | (1 << 6) | (1 << 9);
        let mut pkt = Vec::new();
        pkt.extend_from_slice(&flags.to_le_bytes());
        pkt.extend_from_slice(&176u16.to_le_bytes()); // 88.0 rpm
        pkt.extend_from_slice(&245i16.to_le_bytes()); // 245 W
        pkt.push(148u8); // 148 bpm
        let sample = parse_bike_data(&pkt).unwrap();
        assert_eq!(sample.cadence, Some(88.0));
        assert_eq!(sample.power, Some(245.0));
        assert_eq!(sample.hr, Some(148.0));
        assert_eq!(parse_heart_rate(&[0x00, 152]).unwrap(), Some(152.0));
        assert_eq!(parse_heart_rate(&[0x04, 152]).unwrap(), None);
    }

    #[test]
    fn clamps_ftms_grade_to_trainer_range() {
        let pkt = encode_simulation(0.18, Some((-0.10, 0.12))).unwrap();
        assert_eq!(i16::from_le_bytes([pkt[3], pkt[4]]), 1200);
    }

    #[test]
    fn snap_power_rejects_zero_step_and_snaps_valid() {
        assert!(snap_power((50, 350, 0), 200.0).is_err());
        assert_eq!(snap_power((50, 350, 5), 202.0).unwrap(), 200);
        assert_eq!(snap_power((50, 350, 5), 203.0).unwrap(), 205);
    }
}
