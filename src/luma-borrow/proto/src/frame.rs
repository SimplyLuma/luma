// SPDX-License-Identifier: Apache-2.0
//! Messages on a stream: u32 length of what follows, u16 type, body.

use crate::{Control, Error, Wire};

pub const MAX_CONTROL: usize = 64 * 1024;

pub fn encode(m: &Control) -> Vec<u8> {
    let body = m.body();
    let mut out = Vec::with_capacity(body.len() + 6);
    (body.len() as u32 + 2).put(&mut out);
    m.id().put(&mut out);
    out.extend_from_slice(&body);
    out
}

/// Collects bytes of one stream and gives back whole messages. It never holds more than one
/// message of the largest size; after an error the stream is unusable and must be closed.
#[derive(Default)]
pub struct Decoder {
    buffer: Vec<u8>,
    failed: Option<Error>,
}

impl Decoder {
    pub fn push(&mut self, bytes: &[u8]) -> Result<Vec<Control>, Error> {
        if let Some(e) = self.failed {
            return Err(e);
        }
        let mut out = Vec::new();
        self.buffer.extend_from_slice(bytes);
        let mut at = 0;
        let result = loop {
            let Some(head) = self.buffer.get(at..at + 4) else { break Ok(()) };
            let len = u32::from_le_bytes(head.try_into().unwrap()) as usize;
            if len > MAX_CONTROL {
                break Err(Error::TooLong { limit: MAX_CONTROL, got: len });
            }
            if len < 2 {
                break Err(Error::Short);
            }
            let Some(m) = self.buffer.get(at + 4..at + 4 + len) else { break Ok(()) };
            match Control::parse(u16::from_le_bytes([m[0], m[1]]), &m[2..]) {
                Ok(m) => out.push(m),
                Err(e) => break Err(e),
            }
            at += 4 + len;
        };
        self.buffer.drain(..at);
        match result {
            Ok(()) => Ok(out),
            Err(e) => {
                self.failed = Some(e);
                self.buffer = Vec::new();
                Err(e)
            }
        }
    }
}
