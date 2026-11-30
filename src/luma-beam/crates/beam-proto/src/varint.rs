//! QUIC variable-length integers (RFC 9000 section 16), used for OSP type keys.

use crate::Error;

pub const MAX: u64 = (1 << 62) - 1;

pub fn encoded_len(v: u64) -> usize {
    match v {
        0..=63 => 1,
        64..=16_383 => 2,
        16_384..=1_073_741_823 => 4,
        _ => 8,
    }
}

pub fn write(v: u64, out: &mut Vec<u8>) {
    assert!(v <= MAX, "varint out of range");
    match encoded_len(v) {
        1 => out.push(v as u8),
        2 => out.extend_from_slice(&((v as u16) | 0x4000).to_be_bytes()),
        4 => out.extend_from_slice(&((v as u32) | 0x8000_0000).to_be_bytes()),
        _ => out.extend_from_slice(&(v | 0xc000_0000_0000_0000).to_be_bytes()),
    }
}

/// Decode a varint from the front of `buf`; returns the value and its length.
pub fn read(buf: &[u8]) -> Result<(u64, usize), Error> {
    let first = *buf.first().ok_or(Error::Truncated)?;
    let len = 1usize << (first >> 6);
    if buf.len() < len {
        return Err(Error::Truncated);
    }
    let mut v = (first & 0x3f) as u64;
    for b in &buf[1..len] {
        v = (v << 8) | *b as u64;
    }
    Ok((v, len))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rfc9000_examples() {
        // RFC 9000 appendix A.1 sample encodings.
        for (bytes, value) in [
            (&[0xc2, 0x19, 0x7c, 0x5e, 0xff, 0x14, 0xe8, 0x8c][..], 151_288_809_941_952_652u64),
            (&[0x9d, 0x7f, 0x3e, 0x7d][..], 494_878_333),
            (&[0x7b, 0xbd][..], 15_293),
            (&[0x25][..], 37),
            (&[0x40, 0x25][..], 37),
        ] {
            assert_eq!(read(bytes).unwrap(), (value, bytes.len()));
        }
        let mut out = Vec::new();
        write(15_293, &mut out);
        assert_eq!(out, [0x7b, 0xbd]);
    }

    #[test]
    fn round_trip_edges() {
        for v in [0, 63, 64, 16_383, 16_384, 1_073_741_823, 1_073_741_824, MAX] {
            let mut out = Vec::new();
            write(v, &mut out);
            assert_eq!(out.len(), encoded_len(v));
            assert_eq!(read(&out).unwrap(), (v, out.len()));
        }
        assert!(matches!(read(&[0x40]), Err(Error::Truncated)));
    }
}
