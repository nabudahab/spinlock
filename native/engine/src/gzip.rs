//! A small gzip reader (RFC 1951 and 1952) for the bundled `.csv.gz` course tables.
//!
//! The inflater follows zlib's `puff.c`: a bit reader that takes bytes least significant bit
//! first, canonical Huffman tables kept as a count per code length plus the symbols in code
//! order, and the three block types. It is slower than zlib but small and has no dependencies,
//! and the tables are only read once per course.

use std::path::Path;

const MAXBITS: usize = 15;

struct Input<'a> {
    data: &'a [u8],
    pos: usize,
    buf: u64,
    cnt: u32,
}

impl<'a> Input<'a> {
    fn bits(&mut self, need: u32) -> Result<u32, String> {
        let mut val = self.buf;
        while self.cnt < need {
            let byte = *self.data.get(self.pos).ok_or("gzip: data ends early")?;
            self.pos += 1;
            val |= (byte as u64) << self.cnt;
            self.cnt += 8;
        }
        self.buf = val >> need;
        self.cnt -= need;
        Ok((val & ((1u64 << need) - 1)) as u32)
    }

    fn byte(&mut self) -> Result<u8, String> {
        let byte = *self.data.get(self.pos).ok_or("gzip: data ends early")?;
        self.pos += 1;
        Ok(byte)
    }
}

struct Huffman {
    count: [u16; MAXBITS + 1],
    symbol: Vec<u16>,
}

impl Huffman {
    /// Build the decoding table from code lengths. Returns 0 for a complete code, a positive
    /// number for an incomplete one and a negative number for an over-subscribed one.
    fn new(lengths: &[u16]) -> (Huffman, i32) {
        let mut h = Huffman { count: [0; MAXBITS + 1], symbol: vec![0; lengths.len()] };
        for &len in lengths {
            h.count[len as usize] += 1;
        }
        if h.count[0] as usize == lengths.len() {
            return (h, 0);
        }
        let mut left: i32 = 1;
        for len in 1..=MAXBITS {
            left <<= 1;
            left -= h.count[len] as i32;
            if left < 0 {
                return (h, left);
            }
        }
        let mut offs = [0u16; MAXBITS + 1];
        for len in 1..MAXBITS {
            offs[len + 1] = offs[len] + h.count[len];
        }
        for (symbol, &len) in lengths.iter().enumerate() {
            if len != 0 {
                h.symbol[offs[len as usize] as usize] = symbol as u16;
                offs[len as usize] += 1;
            }
        }
        (h, left)
    }

    fn decode(&self, input: &mut Input) -> Result<usize, String> {
        let (mut code, mut first, mut index) = (0i32, 0i32, 0i32);
        for len in 1..=MAXBITS {
            code |= input.bits(1)? as i32;
            let count = self.count[len] as i32;
            if code - count < first {
                return Ok(self.symbol[(index + (code - first)) as usize] as usize);
            }
            index += count;
            first = (first + count) << 1;
            code <<= 1;
        }
        Err("gzip: bad Huffman code".into())
    }
}

const LBASE: [u16; 29] =
    [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
const LEXT: [u8; 29] = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const DBASE: [u16; 30] = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097,
    6145, 8193, 12289, 16385, 24577,
];
const DEXT: [u8; 30] = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];

fn codes(input: &mut Input, out: &mut Vec<u8>, start: usize, lencode: &Huffman, distcode: &Huffman) -> Result<(), String> {
    loop {
        let symbol = lencode.decode(input)?;
        if symbol < 256 {
            out.push(symbol as u8);
        } else if symbol == 256 {
            return Ok(());
        } else {
            let symbol = symbol - 257;
            if symbol >= 29 {
                return Err("gzip: bad length code".into());
            }
            let len = LBASE[symbol] as usize + input.bits(LEXT[symbol] as u32)? as usize;
            let symbol = distcode.decode(input)?;
            if symbol >= 30 {
                return Err("gzip: bad distance code".into());
            }
            let dist = DBASE[symbol] as usize + input.bits(DEXT[symbol] as u32)? as usize;
            if dist > out.len() - start {
                return Err("gzip: distance too far back".into());
            }
            for _ in 0..len {
                out.push(out[out.len() - dist]);
            }
        }
    }
}

fn stored(input: &mut Input, out: &mut Vec<u8>) -> Result<(), String> {
    input.buf = 0;
    input.cnt = 0;
    let lo = |i: &mut Input| -> Result<usize, String> { Ok(i.byte()? as usize | (i.byte()? as usize) << 8) };
    let len = lo(input)?;
    if lo(input)? != !len & 0xffff {
        return Err("gzip: stored block length check".into());
    }
    let end = input.pos + len;
    let bytes = input.data.get(input.pos..end).ok_or("gzip: data ends early")?;
    out.extend_from_slice(bytes);
    input.pos = end;
    Ok(())
}

fn fixed() -> (Huffman, Huffman) {
    let mut lengths = [0u16; 288];
    for (symbol, len) in lengths.iter_mut().enumerate() {
        *len = if symbol < 144 { 8 } else if symbol < 256 { 9 } else if symbol < 280 { 7 } else { 8 };
    }
    (Huffman::new(&lengths).0, Huffman::new(&[5u16; 30]).0)
}

fn dynamic(input: &mut Input) -> Result<(Huffman, Huffman), String> {
    const ORDER: [usize; 19] = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];
    let nlen = input.bits(5)? as usize + 257;
    let ndist = input.bits(5)? as usize + 1;
    let ncode = input.bits(4)? as usize + 4;
    if nlen > 286 || ndist > 30 {
        return Err("gzip: bad dynamic block counts".into());
    }
    let mut lengths = [0u16; 320];
    for &slot in ORDER.iter().take(ncode) {
        lengths[slot] = input.bits(3)? as u16;
    }
    let (lencode, err) = Huffman::new(&lengths[..19]);
    if err != 0 {
        return Err("gzip: incomplete code-length code".into());
    }
    let mut index = 0;
    while index < nlen + ndist {
        let mut symbol = lencode.decode(input)?;
        if symbol < 16 {
            lengths[index] = symbol as u16;
            index += 1;
            continue;
        }
        let mut len = 0;
        if symbol == 16 {
            if index == 0 {
                return Err("gzip: repeat with no first length".into());
            }
            len = lengths[index - 1];
            symbol = 3 + input.bits(2)? as usize;
        } else if symbol == 17 {
            symbol = 3 + input.bits(3)? as usize;
        } else {
            symbol = 11 + input.bits(7)? as usize;
        }
        if index + symbol > nlen + ndist {
            return Err("gzip: too many lengths".into());
        }
        for _ in 0..symbol {
            lengths[index] = len;
            index += 1;
        }
    }
    if lengths[256] == 0 {
        return Err("gzip: no end-of-block code".into());
    }
    let (lencode, err) = Huffman::new(&lengths[..nlen]);
    if err < 0 || (err > 0 && nlen - lencode.count[0] as usize != 1) {
        return Err("gzip: bad literal/length code".into());
    }
    let (distcode, err) = Huffman::new(&lengths[nlen..nlen + ndist]);
    if err < 0 || (err > 0 && ndist - distcode.count[0] as usize != 1) {
        return Err("gzip: bad distance code lengths".into());
    }
    Ok((lencode, distcode))
}

/// Inflate one raw deflate stream from `input`, appending to `out`.
fn inflate(input: &mut Input, out: &mut Vec<u8>) -> Result<(), String> {
    let start = out.len();
    loop {
        let last = input.bits(1)?;
        match input.bits(2)? {
            0 => stored(input, out)?,
            1 => {
                let (lencode, distcode) = fixed();
                codes(input, out, start, &lencode, &distcode)?
            }
            2 => {
                let (lencode, distcode) = dynamic(input)?;
                codes(input, out, start, &lencode, &distcode)?
            }
            _ => return Err("gzip: bad block type".into()),
        }
        if last == 1 {
            return Ok(());
        }
    }
}

fn crc32(bytes: &[u8]) -> u32 {
    let mut table = [0u32; 256];
    for (n, slot) in table.iter_mut().enumerate() {
        let mut c = n as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
        }
        *slot = c;
    }
    !bytes.iter().fold(!0u32, |c, &b| table[((c ^ b as u32) & 0xff) as usize] ^ (c >> 8))
}

/// Decompress a gzip file's bytes (every member, as Python's `gzip` module does).
pub fn gunzip(data: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(data.len() * 4);
    let mut input = Input { data, pos: 0, buf: 0, cnt: 0 };
    loop {
        if input.byte()? != 0x1f || input.byte()? != 0x8b {
            return Err("gzip: not a gzip file".into());
        }
        if input.byte()? != 8 {
            return Err("gzip: unknown compression method".into());
        }
        let flags = input.byte()?;
        input.pos += 6; // mtime, extra flags, OS
        if flags & 4 != 0 {
            let xlen = input.byte()? as usize | (input.byte()? as usize) << 8;
            input.pos += xlen;
        }
        for flag in [8u8, 16] {
            if flags & flag != 0 {
                while input.byte()? != 0 {}
            }
        }
        if flags & 2 != 0 {
            input.pos += 2;
        }
        let start = out.len();
        input.buf = 0;
        input.cnt = 0;
        inflate(&mut input, &mut out)?;
        let mut word = || -> Result<u32, String> {
            let mut v = 0u32;
            for shift in [0, 8, 16, 24] {
                v |= (input.byte()? as u32) << shift;
            }
            Ok(v)
        };
        let (crc, size) = (word()?, word()?);
        if crc != crc32(&out[start..]) || size != (out.len() - start) as u32 {
            return Err("gzip: checksum mismatch".into());
        }
        // Python's reader stops at the end of the data and skips zero padding between members.
        while input.data.get(input.pos) == Some(&0) {
            input.pos += 1;
        }
        if input.pos >= data.len() {
            return Ok(out);
        }
    }
}

pub(crate) fn embedded_table(stem: &str) -> Option<&'static [u8]> {
    match stem {
        "advanced" => Some(include_bytes!("../../../data/advanced.csv.gz")),
        "excommunicated" => Some(include_bytes!("../../../data/excommunicated.csv.gz")),
        "kerber" => Some(include_bytes!("../../../data/kerber.csv.gz")),
        "landmarks" => Some(include_bytes!("../../../data/landmarks.csv.gz")),
        "nicotine" => Some(include_bytes!("../../../data/nicotine.csv.gz")),
        "plans" => Some(include_bytes!("../../../data/plans.csv.gz")),
        "roadsides" => Some(include_bytes!("../../../data/roadsides.csv.gz")),
        "sugar-crash" => Some(include_bytes!("../../../data/sugar-crash.csv.gz")),
        "late-for-class" => Some(include_bytes!("../../../data/late-for-class.csv.gz")),
        _ => None,
    }
}

/// Read a bundled data table: `<stem>.csv.gz` or `<stem>.csv` in `data` if present, else embedded bytes.
pub fn read_table(data: &Path, stem: &str) -> Result<String, String> {
    let gz = data.join(format!("{stem}.csv.gz"));
    if gz.exists() {
        let bytes = std::fs::read(&gz).map_err(|e| format!("{stem}.csv.gz: {e}"))?;
        let text = gunzip(&bytes).map_err(|e| format!("{stem}.csv.gz: {e}"))?;
        return String::from_utf8(text).map_err(|e| format!("{stem}.csv.gz: {e}"));
    }
    let csv = data.join(format!("{stem}.csv"));
    if csv.exists() {
        return std::fs::read_to_string(csv).map_err(|e| format!("{stem}.csv: {e}"));
    }
    if let Some(bytes) = embedded_table(stem) {
        let text = gunzip(bytes).map_err(|e| format!("{stem}.csv.gz: {e}"))?;
        return String::from_utf8(text).map_err(|e| format!("{stem}.csv.gz: {e}"));
    }
    Err(format!("{stem}.csv: not found"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crc_of_known_text() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
    }

    #[test]
    fn stored_and_fixed_members() {
        // "hello\n" as a stored block, then "hi\n" as a fixed-Huffman member (gzip -c output).
        let stored = [
            0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 3, 1, 6, 0, 0xf9, 0xff, b'h', b'e', b'l', b'l', b'o', b'\n', 0x20, 0x30,
            0x3a, 0x36, 6, 0, 0, 0,
        ];
        assert_eq!(gunzip(&stored).unwrap(), b"hello\n");
        let fixed = [
            0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 3, 0xcb, 0xc8, 0xe4, 2, 0, 0x7a, 0x7a, 0x6f, 0xed, 3, 0, 0, 0,
        ];
        assert_eq!(gunzip(&fixed).unwrap(), b"hi\n");
        let both: Vec<u8> = stored.iter().chain(fixed.iter()).copied().collect();
        assert_eq!(gunzip(&both).unwrap(), b"hello\nhi\n");
    }
}
