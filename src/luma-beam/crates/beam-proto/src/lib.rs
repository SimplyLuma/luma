//! Beam wire format (docs/beam/protocol.md).
//!
//! Every message is a QUIC variable-length integer type key followed by one
//! CBOR item, as in the W3C Open Screen Network Protocol. Type keys below
//! 14000 are OSP's; 14100-14199 are the Luma mirroring extension.

pub mod cbor;
mod messages;
pub mod varint;

pub use messages::*;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("message truncated")]
    Truncated,
    #[error("CBOR: {0}")]
    Cbor(String),
    #[error("unknown type key {0}")]
    UnknownType(u64),
    #[error("required key {0} missing")]
    Missing(u64),
    #[error("schema: {0}")]
    Schema(&'static str),
}

/// ALPN of a Beam connection when it is not carried inside a luma-nearbyd
/// session. OSP's is "osp"; Beam adds the extension and keeps OSP framing.
pub const ALPN: &[u8] = b"luma-beam/1";

/// OSP agent-capability values plus Beam's.
pub mod capability {
    pub const RECEIVE_AUDIO: u64 = 1;
    pub const RECEIVE_VIDEO: u64 = 2;
    pub const RECEIVE_REMOTE_PLAYBACK: u64 = 5;
    pub const CONTROL_REMOTE_PLAYBACK: u64 = 6;
    pub const RECEIVE_STREAMING: u64 = 7;
    pub const SEND_STREAMING: u64 = 8;
    /// The Luma mirroring extension (type keys 14100-14199).
    pub const LUMA_BEAM_1: u64 = 14100;
    pub const LUMA_EXTEND: u64 = 14101;
    pub const LUMA_WINDOW: u64 = 14102;
    pub const LUMA_STAGE: u64 = 14103;
    pub const LUMA_INPUT_BACK_CHANNEL: u64 = 14104;
}

/// Encode a message into a fresh buffer: type key then CBOR.
pub fn encode(msg: &Message) -> Vec<u8> {
    let mut out = Vec::with_capacity(64);
    varint::write(msg.type_key(), &mut out);
    if let Message::VideoFragment(f) = msg {
        f.write(&mut out);
        return out;
    }
    ciborium::into_writer(&msg.to_value(), &mut out).expect("CBOR into Vec cannot fail");
    out
}

/// Decode one message that fills `buf` exactly (a datagram or a stream that
/// carries a single message, such as a video frame).
pub fn decode(buf: &[u8]) -> Result<Message, Error> {
    let (key, n) = varint::read(buf)?;
    if key == key::VIDEO_FRAGMENT {
        return Fragment::read(&buf[n..]).map(Message::VideoFragment);
    }
    let value: ciborium::Value =
        ciborium::from_reader(&buf[n..]).map_err(|e| Error::Cbor(e.to_string()))?;
    Message::from_value(key, &value)
}

/// Incremental decoder for a QUIC stream that carries several messages in
/// order. Feed bytes as they arrive and pull complete messages.
#[derive(Default)]
pub struct StreamDecoder {
    buf: Vec<u8>,
}

impl StreamDecoder {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn push(&mut self, data: &[u8]) {
        self.buf.extend_from_slice(data);
    }

    pub fn buffered(&self) -> usize {
        self.buf.len()
    }

    /// The next complete message, `Ok(None)` if more bytes are needed.
    pub fn next(&mut self) -> Result<Option<Message>, Error> {
        let (key, n) = match varint::read(&self.buf) {
            Ok(v) => v,
            Err(Error::Truncated) => return Ok(None),
            Err(e) => return Err(e),
        };
        if key == key::VIDEO_FRAGMENT {
            return Err(Error::Schema("video fragments travel only as datagrams"));
        }
        let Some(len) = cbor_item_len(&self.buf[n..])? else {
            return Ok(None);
        };
        let value: ciborium::Value = ciborium::from_reader(&self.buf[n..n + len])
            .map_err(|e| Error::Cbor(e.to_string()))?;
        self.buf.drain(..n + len);
        Message::from_value(key, &value).map(Some)
    }
}

/// Length of the first complete CBOR data item in `b`, or None if truncated.
/// Indefinite-length items are not used by Beam and are rejected.
fn cbor_item_len(b: &[u8]) -> Result<Option<usize>, Error> {
    fn head(b: &[u8]) -> Result<Option<(u8, u64, usize)>, Error> {
        let Some(&ib) = b.first() else { return Ok(None) };
        let major = ib >> 5;
        let info = ib & 0x1f;
        let (arg, n) = match info {
            0..=23 => (info as u64, 1),
            24..=27 => {
                let len = 1usize << (info - 24);
                if b.len() < 1 + len {
                    return Ok(None);
                }
                let mut v = 0u64;
                for x in &b[1..1 + len] {
                    v = (v << 8) | *x as u64;
                }
                (v, 1 + len)
            }
            _ => return Err(Error::Cbor("indefinite or reserved CBOR length".into())),
        };
        Ok(Some((major, arg, n)))
    }
    fn item(b: &[u8], depth: u32) -> Result<Option<usize>, Error> {
        if depth > 32 {
            return Err(Error::Cbor("CBOR nesting too deep".into()));
        }
        let Some((major, arg, n)) = head(b)? else { return Ok(None) };
        match major {
            0 | 1 | 7 => Ok(Some(n)),
            2 | 3 => {
                let end = n.checked_add(arg as usize).ok_or(Error::Truncated)?;
                Ok((b.len() >= end).then_some(end))
            }
            4 | 5 => {
                let count = if major == 5 { arg * 2 } else { arg };
                let mut off = n;
                for _ in 0..count {
                    match item(&b[off..], depth + 1)? {
                        Some(len) => off += len,
                        None => return Ok(None),
                    }
                }
                Ok(Some(off))
            }
            6 => Ok(item(&b[n..], depth + 1)?.map(|len| n + len)),
            _ => unreachable!(),
        }
    }
    item(b, 0)
}

#[cfg(test)]
mod tests;
