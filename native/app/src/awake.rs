//! Keeps the screen from dimming or locking while a ride is on. Where the system offers no way to ask, rides
//! go on without it.

/// Holds the screen awake until dropped.
pub struct Awake {
    #[cfg(all(target_os = "linux", feature = "gui"))]
    _session: Option<dbus::blocking::Connection>,
    #[cfg(target_os = "macos")]
    caffeinate: Option<std::process::Child>,
}

/// The desktop lifts the request when the connection that made it closes.
#[cfg(all(target_os = "linux", feature = "gui"))]
fn inhibit() -> Result<dbus::blocking::Connection, dbus::Error> {
    let session = dbus::blocking::Connection::new_session()?;
    let saver = session.with_proxy(
        "org.freedesktop.ScreenSaver",
        "/org/freedesktop/ScreenSaver",
        std::time::Duration::from_secs(2),
    );
    let _: (u32,) = saver.method_call("org.freedesktop.ScreenSaver", "Inhibit", ("Spinlock", "Riding"))?;
    Ok(session)
}

#[cfg(windows)]
fn set_execution_state(flags: u32) {
    #[link(name = "kernel32")]
    extern "system" {
        fn SetThreadExecutionState(flags: u32) -> u32;
    }
    // SAFETY: a plain Win32 call that takes and returns flag bits.
    unsafe { SetThreadExecutionState(flags) };
}

#[cfg(windows)]
const ES_CONTINUOUS: u32 = 0x8000_0000;
#[cfg(windows)]
const ES_SYSTEM_AND_DISPLAY_REQUIRED: u32 = 0x0000_0003;

impl Awake {
    pub fn hold() -> Self {
        #[cfg(windows)]
        set_execution_state(ES_CONTINUOUS | ES_SYSTEM_AND_DISPLAY_REQUIRED);
        Self {
            #[cfg(all(target_os = "linux", feature = "gui"))]
            _session: inhibit().ok(),
            // -w ends it with this process, even after a crash.
            #[cfg(target_os = "macos")]
            caffeinate: std::process::Command::new("caffeinate")
                .args(["-d", "-i", "-w", &std::process::id().to_string()])
                .spawn()
                .ok(),
        }
    }
}

impl Drop for Awake {
    fn drop(&mut self) {
        #[cfg(windows)]
        set_execution_state(ES_CONTINUOUS);
        #[cfg(target_os = "macos")]
        if let Some(child) = &mut self.caffeinate {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
