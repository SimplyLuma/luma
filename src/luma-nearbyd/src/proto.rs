// SPDX-License-Identifier: Apache-2.0
//! Nearby session messages (docs/beam/protocol-outline.md §3): a stream type byte, then
//! `varint length ‖ CBOR` messages.

use quinn::{RecvStream, SendStream};
use serde::{Deserialize, Serialize};

pub const STREAM_CONTROL: u8 = 0x01;
pub const STREAM_PAIRING: u8 = 0x02;
pub const STREAM_BEAM_CONTROL: u8 = 0x10;
pub const STREAM_BEAM_RELIABLE: u8 = 0x11;

/// Largest message accepted on any stream.
pub const MAX_MESSAGE: usize = 1 << 20;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "kebab-case")]
pub enum Msg {
    Hello { v: u32, name: String, kind: String, services: Vec<String> },
    Bye { reason: String },
    PairRequest {},
    PakeB {
        #[serde(with = "serde_bytes_vec")]
        msg: Vec<u8>,
        attempt: u32,
    },
    PakeA {
        #[serde(with = "serde_bytes_vec")]
        msg: Vec<u8>,
        #[serde(with = "serde_bytes_vec")]
        confirm: Vec<u8>,
        #[serde(with = "serde_bytes_vec")]
        token_key: Vec<u8>,
    },
    ConfirmB {
        #[serde(with = "serde_bytes_vec")]
        confirm: Vec<u8>,
        #[serde(with = "serde_bytes_vec")]
        token_key: Vec<u8>,
    },
    PairResult { outcome: String },
    /// Sender to receiver on a STREAM_BEAM_CONTROL stream; repeated with a code after `needs-code`.
    BeamRequest { mode: String, audio: bool, input: bool, code: String },
    /// `waiting` (approval asked), then `accepted`, or `needs-code` | `wrong-code` | `declined` | `busy` |
    /// `receiver-off` | `unsupported`.
    BeamReply { outcome: String },
}

/// CBOR byte strings for `Vec<u8>` (serde's default would be an array of integers).
mod serde_bytes_vec {
    use serde::{Deserializer, Serializer};

    pub fn serialize<S: Serializer>(v: &[u8], s: S) -> Result<S::Ok, S::Error> {
        s.serialize_bytes(v)
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<u8>, D::Error> {
        struct V;
        impl<'de> serde::de::Visitor<'de> for V {
            type Value = Vec<u8>;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("bytes")
            }
            fn visit_bytes<E>(self, v: &[u8]) -> Result<Vec<u8>, E> {
                Ok(v.to_vec())
            }
            fn visit_byte_buf<E>(self, v: Vec<u8>) -> Result<Vec<u8>, E> {
                Ok(v)
            }
            fn visit_seq<A: serde::de::SeqAccess<'de>>(self, mut seq: A) -> Result<Vec<u8>, A::Error> {
                let mut out = Vec::new();
                while let Some(b) = seq.next_element::<u8>()? {
                    out.push(b);
                }
                Ok(out)
            }
        }
        d.deserialize_bytes(V)
    }
}

/// QUIC variable-length integer (RFC 9000 §16).
pub fn put_varint(out: &mut Vec<u8>, v: u64) {
    if v < 1 << 6 {
        out.push(v as u8);
    } else if v < 1 << 14 {
        out.extend_from_slice(&((v as u16) | 0x4000).to_be_bytes());
    } else if v < 1 << 30 {
        out.extend_from_slice(&((v as u32) | 0x8000_0000).to_be_bytes());
    } else {
        out.extend_from_slice(&(v | 0xc000_0000_0000_0000).to_be_bytes());
    }
}

/// Decode a varint from the front of `buf`: (value, bytes used).
pub fn get_varint(buf: &[u8]) -> Option<(u64, usize)> {
    let first = *buf.first()?;
    let len = 1usize << (first >> 6);
    if buf.len() < len {
        return None;
    }
    let mut v = (first & 0x3f) as u64;
    for b in &buf[1..len] {
        v = (v << 8) | *b as u64;
    }
    Some((v, len))
}

pub fn encode(msg: &Msg) -> Vec<u8> {
    let mut body = Vec::new();
    ciborium::into_writer(msg, &mut body).expect("CBOR encode");
    let mut out = Vec::with_capacity(body.len() + 4);
    put_varint(&mut out, body.len() as u64);
    out.extend_from_slice(&body);
    out
}

#[derive(Debug)]
pub enum ProtoError {
    Closed,
    TooLarge,
    Bad(String),
    Io(String),
}

impl std::fmt::Display for ProtoError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ProtoError::Closed => write!(f, "stream closed"),
            ProtoError::TooLarge => write!(f, "message too large"),
            ProtoError::Bad(e) => write!(f, "bad message: {e}"),
            ProtoError::Io(e) => write!(f, "{e}"),
        }
    }
}

pub async fn send(stream: &mut SendStream, msg: &Msg) -> Result<(), ProtoError> {
    stream.write_all(&encode(msg)).await.map_err(|e| ProtoError::Io(e.to_string()))
}

pub async fn recv(stream: &mut RecvStream) -> Result<Msg, ProtoError> {
    let mut first = [0u8; 1];
    read_exact(stream, &mut first).await?;
    let len = 1usize << (first[0] >> 6);
    let mut head = vec![first[0]; len];
    if len > 1 {
        read_exact(stream, &mut head[1..]).await?;
    }
    let (size, _) = get_varint(&head).ok_or_else(|| ProtoError::Bad("varint".into()))?;
    if size as usize > MAX_MESSAGE {
        return Err(ProtoError::TooLarge);
    }
    let mut body = vec![0u8; size as usize];
    read_exact(stream, &mut body).await?;
    ciborium::from_reader(body.as_slice()).map_err(|e| ProtoError::Bad(e.to_string()))
}

async fn read_exact(stream: &mut RecvStream, buf: &mut [u8]) -> Result<(), ProtoError> {
    stream.read_exact(buf).await.map_err(|e| match e {
        quinn::ReadExactError::FinishedEarly(_) => ProtoError::Closed,
        quinn::ReadExactError::ReadError(e) => ProtoError::Io(e.to_string()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn varints() {
        for v in [0u64, 63, 64, 16383, 16384, (1 << 30) - 1, 1 << 30, 1 << 40] {
            let mut b = Vec::new();
            put_varint(&mut b, v);
            assert_eq!(get_varint(&b), Some((v, b.len())));
        }
    }

    #[test]
    fn messages_round_trip_as_cbor() {
        let m = Msg::PakeA { msg: vec![1, 2, 3], confirm: vec![4; 32], token_key: vec![5; 32] };
        let bytes = encode(&m);
        let (len, used) = get_varint(&bytes).unwrap();
        assert_eq!(len as usize, bytes.len() - used);
        let back: Msg = ciborium::from_reader(&bytes[used..]).unwrap();
        assert_eq!(back, m);
        let h = Msg::Hello { v: 1, name: "TV".into(), kind: "tv".into(), services: vec!["beam-in".into()] };
        let back: Msg = ciborium::from_reader(&encode(&h)[1..]).unwrap();
        assert_eq!(back, h);
    }
}
