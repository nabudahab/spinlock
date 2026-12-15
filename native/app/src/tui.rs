//! Zero-subprocess raw-mode terminal display using the Rust engine's half-block renderer.

use std::io::{self, Read, Write};

use spinlock_engine::{render, ColorMode, Ride, Route, Workout};

pub struct Terminal {
    enabled: bool,
    ftp: Option<f64>,
    color: ColorMode,
    #[cfg(unix)]
    saved_termios: Option<libc::termios>,
}

impl Terminal {
    pub fn enter(enabled: bool, ftp: Option<i64>) -> Self {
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
                        saved_termios = Some(orig);
                        let mut raw = orig;
                        raw.c_lflag &= !(libc::ICANON | libc::ECHO | libc::ISIG);
                        raw.c_cc[libc::VMIN] = 0;
                        raw.c_cc[libc::VTIME] = 0;
                        libc::tcsetattr(libc::STDIN_FILENO, libc::TCSANOW, &raw);
                    }
                }
            }
            let mut out = io::stdout().lock();
            let _ = write!(out, "\x1b[?1049h\x1b[?25l");
            let _ = out.flush();
        }

        Self {
            enabled,
            ftp: ftp.map(|v| v as f64),
            color,
            #[cfg(unix)]
            saved_termios,
        }
    }

    pub fn key(&self) -> Option<char> {
        if !self.enabled {
            return None;
        }
        #[cfg(unix)]
        {
            if self.saved_termios.is_none() {
                return None;
            }
            let mut buf = [0u8; 1];
            if io::stdin().read(&mut buf).unwrap_or(0) == 1 {
                return Some((buf[0] as char).to_ascii_lowercase());
            }
        }
        None
    }

    pub fn draw(&self, route: &Route, ride: &Ride, workout: Option<&Workout>, status: &str, paused: bool, target: Option<i64>) {
        if !self.enabled {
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
        if self.enabled {
            let mut out = io::stdout().lock();
            let _ = write!(out, "\x1b[0m\x1b[?25h\x1b[?1049l");
            let _ = out.flush();
            #[cfg(unix)]
            if let Some(orig) = self.saved_termios.take() {
                unsafe {
                    libc::tcsetattr(libc::STDIN_FILENO, libc::TCSANOW, &orig);
                }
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
    #[cfg(unix)]
    unsafe {
        libc::isatty(libc::STDIN_FILENO) == 1 && libc::isatty(libc::STDOUT_FILENO) == 1
    }
    #[cfg(not(unix))]
    {
        true
    }
}
