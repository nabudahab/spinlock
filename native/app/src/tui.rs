//! Zero-subprocess raw-mode terminal display using the Rust engine's half-block renderer.

use std::io::{self, IsTerminal, Write};
#[cfg(unix)]
use std::io::Read;

use spinlock_engine::{render, ColorMode, Ride, Route, Workout};

pub struct Terminal {
    enabled: bool,
    display: bool,
    ftp: Option<f64>,
    color: ColorMode,
    #[cfg(unix)]
    saved_termios: Option<libc::termios>,
}

impl Terminal {
    pub fn enter(enabled: bool, ftp: Option<i64>) -> Self {
        // Piped output needs the ride summary, not a full screen of escape codes every tick.
        let display = enabled && io::stdout().is_terminal();
        let deep = matches!(std::env::var("COLORTERM").as_deref(), Ok("truecolor") | Ok("24bit"));
        let color = if std::env::var_os("NO_COLOR").is_some() {
            ColorMode::Plain
        } else if deep {
            ColorMode::TrueColor
        } else {
            ColorMode::Ansi256
        };

        #[cfg(unix)]
        let mut saved_termios = None;

        if enabled {
            #[cfg(unix)]
            unsafe {
                if libc::isatty(libc::STDIN_FILENO) == 1 {
                    let mut orig: libc::termios = std::mem::zeroed();
                    if libc::tcgetattr(libc::STDIN_FILENO, &mut orig) == 0 {
                        let mut raw = orig;
                        raw.c_lflag &= !(libc::ICANON | libc::ECHO | libc::ISIG);
                        raw.c_cc[libc::VMIN] = 0;
                        raw.c_cc[libc::VTIME] = 0;
                        if libc::tcsetattr(libc::STDIN_FILENO, libc::TCSANOW, &raw) == 0 {
                            saved_termios = Some(orig);
                        }
                    }
                }
            }
        }
        if display {
            let mut out = io::stdout().lock();
            let _ = write!(out, "\x1b[?1049h\x1b[?25l");
            let _ = out.flush();
        }

        Self {
            enabled,
            display,
            ftp: ftp.map(|v| v as f64),
            color,
            #[cfg(unix)]
            saved_termios,
        }
    }

    /// Key controls can stay active when the ride summary is redirected.
    pub fn interactive(&self) -> bool {
        #[cfg(unix)]
        let ready = self.saved_termios.is_some();
        #[cfg(not(unix))]
        let ready = io::stdin().is_terminal();
        self.enabled && ready
    }

    pub fn key(&self) -> Option<char> {
        if !self.interactive() {
            return None;
        }
        #[cfg(unix)]
        {
            let mut buf = [0u8; 1];
            if io::stdin().read(&mut buf).unwrap_or(0) == 1 {
                return Some((buf[0] as char).to_ascii_lowercase());
            }
        }
        #[cfg(windows)]
        {
            extern "C" {
                fn _kbhit() -> i32;
                fn _getch() -> i32;
            }
            // The console returns extended keys as a prefix followed by a scan code.
            unsafe {
                if _kbhit() != 0 {
                    match _getch() {
                        0 | 224 => { _getch(); }
                        byte => return Some((byte as u8 as char).to_ascii_lowercase()),
                    }
                }
            }
        }
        None
    }

    pub fn draw(&self, route: &Route, ride: &Ride, workout: Option<&Workout>, status: &str, paused: bool, target: Option<i64>) {
        if !self.display {
            return;
        }
        let (cols, rows) = terminal_size();
        let text = render(route, ride, workout, status, paused, cols, rows, self.color, target, self.ftp);
        let mut out = io::stdout().lock();
        let _ = write!(out, "\x1b[?2026h\x1b[H{}\x1b[K\x1b[J\x1b[?2026l", text.replace('\n', "\x1b[K\r\n"));
        let _ = out.flush();
    }
}

impl Drop for Terminal {
    fn drop(&mut self) {
        if self.display {
            let mut out = io::stdout().lock();
            let _ = write!(out, "\x1b[0m\x1b[?25h\x1b[?1049l");
            let _ = out.flush();
        }
        #[cfg(unix)]
        if let Some(orig) = self.saved_termios.take() {
            unsafe {
                libc::tcsetattr(libc::STDIN_FILENO, libc::TCSANOW, &orig);
            }
        }
    }
}

pub fn terminal_size() -> (i64, i64) {
    #[cfg(unix)]
    unsafe {
        let mut ws: libc::winsize = std::mem::zeroed();
        if libc::ioctl(libc::STDOUT_FILENO, libc::TIOCGWINSZ, &mut ws) == 0 && ws.ws_col > 0 && ws.ws_row > 0 {
            return (ws.ws_col as i64, ws.ws_row as i64);
        }
    }
    let env = |k: &str, d: i64| std::env::var(k).ok().and_then(|v| v.parse().ok()).unwrap_or(d);
    (env("COLUMNS", 120), env("LINES", 30))
}

pub fn is_tty() -> bool {
    io::stdin().is_terminal() && io::stdout().is_terminal()
}
