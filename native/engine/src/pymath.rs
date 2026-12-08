//! Python's numeric and string semantics, so the port computes exactly what CPython computes.
//!
//! Floats are IEEE doubles in both languages and Rust never fuses or reorders float operations,
//! so writing each expression in Python's evaluation order gives the same bits. What differs is
//! rounding (`round` is half-to-even), integer division and modulo (floored), and string widths
//! (Python counts code points).

/// `round(x)` for a float: an int, ties to even.
#[inline]
pub fn round_i(x: f64) -> i64 {
    x.round_ties_even() as i64
}

/// `int(x)`: truncate towards zero.
#[inline]
pub fn trunc_i(x: f64) -> i64 {
    x as i64
}

/// `a % b` for floats, as CPython's float_rem.
#[inline]
pub fn fmod_py(vx: f64, wx: f64) -> f64 {
    let m = vx % wx;
    if m != 0.0 {
        if (wx < 0.0) != (m < 0.0) {
            m + wx
        } else {
            m
        }
    } else {
        0.0f64.copysign(wx)
    }
}

/// `a // b` for floats, as CPython's float_floor_div.
pub fn floordiv_py(vx: f64, wx: f64) -> f64 {
    let m = vx % wx;
    let mut div = (vx - m) / wx;
    if m != 0.0 && ((wx < 0.0) != (m < 0.0)) {
        div -= 1.0;
    }
    if div != 0.0 {
        let mut f = div.floor();
        if div - f > 0.5 {
            f += 1.0;
        }
        f
    } else {
        0.0f64.copysign(vx / wx)
    }
}

/// `divmod(a, b)` for floats.
pub fn divmod_py(vx: f64, wx: f64) -> (f64, f64) {
    (floordiv_py(vx, wx), fmod_py(vx, wx))
}

/// `a // b` for ints.
#[inline]
pub fn idiv(a: i64, b: i64) -> i64 {
    let q = a / b;
    if (a % b != 0) && ((a < 0) != (b < 0)) {
        q - 1
    } else {
        q
    }
}

/// `a % b` for ints.
#[inline]
pub fn imod(a: i64, b: i64) -> i64 {
    let r = a % b;
    if r != 0 && ((r < 0) != (b < 0)) {
        r + b
    } else {
        r
    }
}

/// `x ** y` for floats (C `pow`).
#[inline]
pub fn pw(x: f64, y: f64) -> f64 {
    x.powf(y)
}

/// The scenery hash shared by the world and the sprites (`hash2` / `_hash`).
#[inline]
pub fn hash2(a: i64, b: i64) -> i64 {
    let n: i128 = (a as i128 * 73856093) ^ (b as i128 * 19349663);
    ((n ^ (n >> 13)) & 0xFFFF) as i64
}

/// `bisect.bisect_right`.
pub fn bisect_right(a: &[f64], x: f64) -> usize {
    let (mut lo, mut hi) = (0usize, a.len());
    while lo < hi {
        let mid = (lo + hi) / 2;
        if x < a[mid] {
            hi = mid;
        } else {
            lo = mid + 1;
        }
    }
    lo
}

/// `bisect.bisect_left`.
pub fn bisect_left(a: &[f64], x: f64) -> usize {
    let (mut lo, mut hi) = (0usize, a.len());
    while lo < hi {
        let mid = (lo + hi) / 2;
        if a[mid] < x {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    lo
}

/// Python's `max(a, b)` keeps `a` unless `b > a`; on numbers the value is what matters.
#[inline]
pub fn fmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// Python's `min(a, b)` keeps `a` unless `b < a`.
#[inline]
pub fn fmin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

pub fn radians(x: f64) -> f64 {
    x * (std::f64::consts::PI / 180.0)
}

/// Neumaier-compensated `sum()` of floats, as CPython 3.12+ does it (the first item is added to int 0).
pub fn py_fsum_builtin(items: &[f64]) -> f64 {
    if items.is_empty() {
        return 0.0;
    }
    let mut f_result = 0.0 + items[0];
    let mut c = 0.0f64;
    for &x in &items[1..] {
        let t = f_result + x;
        if f_result.abs() >= x.abs() {
            c += (f_result - t) + x;
        } else {
            c += (x - t) + f_result;
        }
        f_result = t;
    }
    if c != 0.0 && c.is_finite() {
        f_result += c;
    }
    f_result
}

// --- strings, measured in code points ------------------------------------------------------

#[inline]
pub fn clen(s: &str) -> i64 {
    s.chars().count() as i64
}

/// `s[:n]`, including Python's negative stops.
pub fn pslice(s: &str, n: i64) -> String {
    let len = clen(s);
    let stop = if n < 0 { (len + n).max(0) } else { n.min(len) };
    s.chars().take(stop as usize).collect()
}

/// `s[a:]`.
pub fn pslice_from(s: &str, a: i64) -> String {
    let len = clen(s);
    let start = if a < 0 { (len + a).max(0) } else { a.min(len) };
    s.chars().skip(start as usize).collect()
}

pub fn ljust(s: &str, width: i64) -> String {
    let len = clen(s);
    if len >= width {
        return s.to_string();
    }
    let mut out = s.to_string();
    out.extend(std::iter::repeat(' ').take((width - len) as usize));
    out
}

pub fn rjust(s: &str, width: i64) -> String {
    let len = clen(s);
    if len >= width {
        return s.to_string();
    }
    let mut out: String = std::iter::repeat(' ').take((width - len) as usize).collect();
    out.push_str(s);
    out
}

/// `str.center` (CPython puts the odd space on the left when the width is odd).
pub fn center(s: &str, width: i64) -> String {
    let len = clen(s);
    if len >= width {
        return s.to_string();
    }
    let marg = width - len;
    let left = marg / 2 + (marg & width & 1);
    let right = marg - left;
    let mut out: String = std::iter::repeat(' ').take(left as usize).collect();
    out.push_str(s);
    out.extend(std::iter::repeat(' ').take(right as usize));
    out
}

/// `str.rfind`, as a code-point index.
pub fn rfind(s: &str, needle: char) -> i64 {
    let mut found = -1;
    for (i, c) in s.chars().enumerate() {
        if c == needle {
            found = i as i64;
        }
    }
    found
}

pub fn repeat(s: &str, n: i64) -> String {
    if n <= 0 {
        String::new()
    } else {
        s.repeat(n as usize)
    }
}

/// `format(x, "+.1%")` and friends: Python multiplies by 100 in double precision first.
pub fn percent(x: f64, plus: bool, prec: usize) -> String {
    let v = x * 100.0;
    if plus {
        format!("{:+.*}%", prec, v)
    } else {
        format!("{:.*}%", prec, v)
    }
}

/// Python's `str.lower()` for the scout's colour words (ASCII-only words matter here).
pub fn lower(s: &str) -> String {
    s.to_lowercase()
}

/// Python's `str.upper()`.
pub fn upper(s: &str) -> String {
    s.to_uppercase()
}

/// `screen.clean`: printable ASCII only.
pub fn clean(text: &str) -> String {
    text.chars().map(|c| if (' '..='~').contains(&c) { c } else { '?' }).collect()
}

/// `screen.clock`.
pub fn clock(seconds: f64) -> String {
    let s = trunc_i(seconds).max(0);
    if s >= 3600 {
        format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
    } else {
        format!("{:02}:{:02}", s / 60, s % 60)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_rounding_and_division() {
        assert_eq!(round_i(2.5), 2);
        assert_eq!(round_i(3.5), 4);
        assert_eq!(round_i(-2.5), -2);
        assert_eq!(fmod_py(-1.0, 4.0), 3.0);
        assert_eq!(floordiv_py(-7.5, 5.0), -2.0);
        assert_eq!(idiv(-1, 2), -1);
        assert_eq!(imod(-3, 4), 1);
        assert_eq!(center("ab", 5), "  ab ");
        assert_eq!(center("abc", 6), " abc  ");
        assert_eq!(pslice("hello", -2), "hel");
        assert_eq!(percent(0.0123, true, 1), "+1.2%");
        assert_eq!(clock(3725.0), "1:02:05");
    }
}
