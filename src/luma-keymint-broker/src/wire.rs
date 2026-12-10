// SPDX-License-Identifier: Apache-2.0
//! The parts of the AOSP KeyMint wire format (`system/keymint/wire`) the broker
//! needs. Requests are CBOR `[opcode, request]` (`PerformOpReq`); responses are
//! CBOR `[error_code, [] or [[opcode, response]]]`. The broker never decodes a
//! request body: it routes on the opcode alone and passes bytes through.

use std::io::{self, Read, Write};

/// Largest request the broker accepts. The Trusty channel carries at most
/// 4000 bytes per message (`TipcChannel::MAX_SIZE` in the AOSP HAL).
pub const MAX_REQUEST: usize = 4000;
/// Largest reassembled response handed back to an instance.
pub const MAX_RESPONSE: usize = 1 << 20;

/// KeyMint `ErrorCode::UNIMPLEMENTED`.
pub const ERROR_UNIMPLEMENTED: i32 = -100;
/// KeyMint `ErrorCode::INVALID_ARGUMENT`.
pub const ERROR_INVALID_ARGUMENT: i32 = -38;

pub mod op {
    pub const DEVICE_GET_HARDWARE_INFO: u32 = 0x11;
    pub const DEVICE_DELETE_ALL_KEYS: u32 = 0x18;
    pub const DEVICE_DESTROY_ATTESTATION_IDS: u32 = 0x19;
    pub const DEVICE_EARLY_BOOT_ENDED: u32 = 0x1c;
    pub const RPC_GET_HARDWARE_INFO: u32 = 0x41;
    pub const SET_HAL_INFO: u32 = 0x81;
    pub const SET_BOOT_INFO: u32 = 0x82;
    pub const SET_ATTESTATION_IDS: u32 = 0x83;
    pub const SET_HAL_VERSION: u32 = 0x84;
    pub const SET_ADDITIONAL_ATTESTATION_INFO: u32 = 0x91;
}

/// Read one length-framed message (big-endian u32 length, as `kmr_hal::read_msg`).
pub fn read_msg<R: Read>(r: &mut R, limit: usize) -> io::Result<Vec<u8>> {
    let mut len = [0u8; 4];
    r.read_exact(&mut len)?;
    let len = u32::from_be_bytes(len) as usize;
    if len > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "message too large"));
    }
    let mut data = vec![0; len];
    r.read_exact(&mut data)?;
    Ok(data)
}

/// Write one length-framed message (as `kmr_hal::write_msg`).
pub fn write_msg<W: Write>(w: &mut W, data: &[u8]) -> io::Result<()> {
    let len = u32::try_from(data.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "message too large"))?;
    w.write_all(&len.to_be_bytes())?;
    w.write_all(data)?;
    w.flush()
}

/// The opcode of a `PerformOpReq`: a 2-array whose first item is an unsigned int.
pub fn opcode(req: &[u8]) -> Option<u32> {
    if req.first() != Some(&0x82) {
        return None;
    }
    match *req.get(1)? {
        b @ 0x00..=0x17 => Some(b as u32),
        0x18 => req.get(2).map(|b| *b as u32),
        0x19 => Some(u16::from_be_bytes([*req.get(2)?, *req.get(3)?]) as u32),
        _ => None,
    }
}

fn cbor_uint(major: u8, value: u64, out: &mut Vec<u8>) {
    let m = major << 5;
    match value {
        0..=23 => out.push(m | value as u8),
        24..=0xff => out.extend([m | 24, value as u8]),
        0x100..=0xffff => {
            out.push(m | 25);
            out.extend((value as u16).to_be_bytes());
        }
        _ => {
            out.push(m | 26);
            out.extend((value as u32).to_be_bytes());
        }
    }
}

fn cbor_int(value: i32, out: &mut Vec<u8>) {
    if value >= 0 {
        cbor_uint(0, value as u64, out);
    } else {
        cbor_uint(1, (-1 - value as i64) as u64, out);
    }
}

/// `[opcode, []]`: a request whose struct has no fields (the getHardwareInfo calls).
pub fn empty_request(opcode: u32) -> Vec<u8> {
    let mut out = vec![0x82];
    cbor_uint(0, opcode as u64, &mut out);
    out.push(0x80);
    out
}

/// `[error_code, []]`: a failed operation with no response body.
pub fn error_response(code: i32) -> Vec<u8> {
    let mut out = vec![0x82];
    cbor_int(code, &mut out);
    out.push(0x80);
    out
}

/// `[0, [[opcode, []]]]`: success for an operation whose response struct is empty
/// (SetHalInfo, SetHalVersion, EarlyBootEnded).
pub fn empty_success(opcode: u32) -> Vec<u8> {
    let mut out = vec![0x82, 0x00, 0x81, 0x82];
    cbor_uint(0, opcode as u64, &mut out);
    out.push(0x80);
    out
}

/// The error code of a response, if it parses.
pub fn response_error(rsp: &[u8]) -> Option<i32> {
    if rsp.first() != Some(&0x82) {
        return None;
    }
    let b = *rsp.get(1)?;
    let (major, info) = (b >> 5, b & 0x1f);
    let value: i64 = match info {
        0..=23 => info as i64,
        24 => *rsp.get(2)? as i64,
        25 => u16::from_be_bytes([*rsp.get(2)?, *rsp.get(3)?]) as i64,
        _ => return None,
    };
    match major {
        0 => Some(value as i32),
        1 => Some((-1 - value) as i32),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn framing_round_trips() {
        let mut buf = Vec::new();
        write_msg(&mut buf, b"\x82\x11\x80").unwrap();
        assert_eq!(&buf[..4], &[0, 0, 0, 3]);
        let back = read_msg(&mut &buf[..], 16).unwrap();
        assert_eq!(back, b"\x82\x11\x80");
        assert!(read_msg(&mut &buf[..], 2).is_err());
    }

    #[test]
    fn opcodes_parse() {
        assert_eq!(opcode(&[0x82, 0x11, 0x80]), Some(0x11));
        assert_eq!(opcode(&[0x82, 0x18, 0x81, 0x83, 0x00]), Some(0x81));
        assert_eq!(opcode(&[0x82, 0x18, 0x91, 0x80]), Some(0x91));
        assert_eq!(opcode(&[0x81, 0x11]), None);
        assert_eq!(opcode(&[]), None);
        assert_eq!(empty_request(op::DEVICE_GET_HARDWARE_INFO), vec![0x82, 0x11, 0x80]);
        assert_eq!(empty_request(op::RPC_GET_HARDWARE_INFO), vec![0x82, 0x18, 0x41, 0x80]);
    }

    #[test]
    fn synthesized_responses() {
        assert_eq!(error_response(ERROR_UNIMPLEMENTED), vec![0x82, 0x38, 0x63, 0x80]);
        assert_eq!(response_error(&error_response(ERROR_UNIMPLEMENTED)), Some(-100));
        assert_eq!(empty_success(op::SET_HAL_INFO), vec![0x82, 0x00, 0x81, 0x82, 0x18, 0x81, 0x80]);
        assert_eq!(response_error(&empty_success(op::SET_HAL_INFO)), Some(0));
    }
}
