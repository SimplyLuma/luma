//! Frame marks: a two-row barcode painted into the luma plane of test frames.
//!
//! Row 0 holds the 64-bit capture time (sender monotonic microseconds), row 1
//! a 32-bit frame number, a 16-bit magic and a 16-bit check. Blocks are 16x16
//! pixels at luma 16 or 235, so they survive lossy coding at any sane bitrate.
//! The receiver reads them from decoded pictures: frame identity (no frame
//! lost, repeated or reordered without being counted) and per-frame latency
//! measured through the real picture path.

pub const BLOCK: usize = 16;
const MAGIC: u16 = 0xbea0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Mark {
    pub capture_us: u64,
    pub frame: u32,
}

fn check(m: &Mark) -> u16 {
    let mut x = m.capture_us ^ ((m.frame as u64) << 17) ^ 0x9e37_79b9_7f4a_7c15;
    x ^= x >> 29;
    x = x.wrapping_mul(0xbf58_476d_1ce4_e5b9);
    x ^= x >> 32;
    (x as u16) ^ ((x >> 16) as u16)
}

fn bits(m: &Mark) -> [u64; 2] {
    [m.capture_us, ((m.frame as u64) << 32) | ((MAGIC as u64) << 16) | check(m) as u64]
}

/// Minimum frame size that can carry a mark.
pub fn fits(width: usize, height: usize) -> bool {
    width >= 64 * BLOCK && height >= 2 * BLOCK
}

/// Paint `m` into a luma plane with the given stride.
pub fn write(y: &mut [u8], stride: usize, m: &Mark) {
    for (row, word) in bits(m).iter().enumerate() {
        for bit in 0..64 {
            let v = if (word >> (63 - bit)) & 1 == 1 { 235 } else { 16 };
            for py in 0..BLOCK {
                let off = (row * BLOCK + py) * stride + bit * BLOCK;
                y[off..off + BLOCK].fill(v);
            }
        }
    }
}

/// Read a mark; None if the magic or check does not match.
pub fn read(y: &[u8], stride: usize) -> Option<Mark> {
    let mut words = [0u64; 2];
    for (row, word) in words.iter_mut().enumerate() {
        for bit in 0..64 {
            // Average the 4x4 centre of the block.
            let mut sum = 0u32;
            for py in 6..10 {
                let off = (row * BLOCK + py) * stride + bit * BLOCK + 6;
                sum += y.get(off..off + 4)?.iter().map(|v| *v as u32).sum::<u32>();
            }
            *word = (*word << 1) | u64::from(sum / 16 > 125);
        }
    }
    let m = Mark { capture_us: words[0], frame: (words[1] >> 32) as u32 };
    let ok = (words[1] >> 16) as u16 == MAGIC && words[1] as u16 == check(&m);
    ok.then_some(m)
}

/// Read a mark from a luma plane in Broadcom SAND128 layout (Raspberry Pi
/// HEVC decoder output): 128-byte-wide columns, each `column_lines` lines
/// tall, stored one after another.
pub fn read_sand128(y: &[u8], column_lines: usize) -> Option<Mark> {
    // Gather the 64x32 marked region into a linear buffer, then read it.
    let (w, h) = (64 * BLOCK, 2 * BLOCK);
    let mut lin = vec![0u8; w * h];
    for row in 0..h {
        for col in 0..w / 128 {
            let src = col * 128 * column_lines + row * 128;
            lin[row * w + col * 128..row * w + col * 128 + 128].copy_from_slice(y.get(src..src + 128)?);
        }
    }
    read(&lin, w)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_with_noise() {
        let (w, h) = (1280usize, 64usize);
        let mut y = vec![128u8; w * h];
        let m = Mark { capture_us: 123_456_789_012, frame: 77 };
        write(&mut y, w, &m);
        // Coding noise of +-40 must not flip a bit.
        for (i, v) in y.iter_mut().enumerate() {
            let n = ((i * 7919) % 81) as i32 - 40;
            *v = (*v as i32 + n).clamp(0, 255) as u8;
        }
        assert_eq!(read(&y, w), Some(m));
    }

    #[test]
    fn sand128_layout() {
        let (w, h, lines) = (1920usize, 64usize, 1632usize);
        let mut linear = vec![128u8; w * h];
        let m = Mark { capture_us: 42, frame: 9 };
        write(&mut linear, w, &m);
        let cols = w.div_ceil(128);
        let mut sand = vec![0u8; cols * 128 * lines];
        for y in 0..h {
            for x in 0..w {
                sand[(x / 128) * 128 * lines + y * 128 + x % 128] = linear[y * w + x];
            }
        }
        assert_eq!(read_sand128(&sand, lines), Some(m));
        assert_eq!(read_sand128(&sand, lines - 8), None);
    }

    #[test]
    fn unmarked_frames_read_none() {
        let w = 1280usize;
        assert_eq!(read(&vec![16u8; w * 64], w), None);
        assert_eq!(read(&vec![235u8; w * 64], w), None);
        assert!(!fits(640, 480));
        assert!(fits(1280, 720));
    }
}
