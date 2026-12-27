// SPDX-License-Identifier: Apache-2.0
//! The signed list of the pieces of an image: `<image>.chunks.json`.
//!
//! The image is one file of zstd frames, one frame per piece, so a piece is a
//! range request and unpacks on its own.

use crate::signed::Signed;
use serde::{Deserialize, Serialize};

/// Largest piece, packed or unpacked. The phone holds one of each in memory.
pub const MAX_PIECE: u64 = 32 << 20;
pub const KIND: &str = "luma-chunk-list";

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ChunkList {
    pub kind: String,
    pub version: u32,
    /// What this is an image of, e.g. `luma-aarch64` or `kit-google-tokay`.
    pub image: String,
    pub build: String,
    /// The packed file, next to the list.
    pub file: String,
    pub compressed_bytes: u64,
    /// The unpacked image.
    pub bytes: u64,
    pub sha256: String,
    pub chunks: Vec<Chunk>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Chunk {
    pub offset: u64,
    pub length: u64,
    pub compressed_length: u64,
    pub sha256: String,
    pub compressed_sha256: String,
}

pub fn is_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn hex(b: &[u8]) -> String {
    b.iter().map(|b| format!("{b:02x}")).collect()
}

impl ChunkList {
    pub fn read(doc: &Signed, image: &str) -> Result<ChunkList, String> {
        let l: ChunkList = serde_json::from_slice(doc.bytes()).map_err(|e| format!("chunk list: {e}"))?;
        l.check()?;
        if l.image != image {
            return Err(format!("chunk list is for {}, not {image}", l.image));
        }
        Ok(l)
    }

    pub fn check(&self) -> Result<(), String> {
        let bad = |m: String| Err(format!("chunk list: {m}"));
        if self.kind != KIND || self.version != 1 {
            return bad(format!("{} version {}", self.kind, self.version));
        }
        let plain = |c: char| c.is_ascii_alphanumeric() || "._-+".contains(c);
        if self.file.is_empty() || self.file.starts_with('.') || !self.file.chars().all(plain) {
            return bad("file name".into());
        }
        if !is_sha256(&self.sha256) || self.chunks.is_empty() {
            return bad("no digest or no chunks".into());
        }
        let (mut at, mut packed) = (0u64, 0u64);
        for (i, c) in self.chunks.iter().enumerate() {
            if c.offset != at || c.length == 0 || c.length > MAX_PIECE || c.compressed_length == 0 || c.compressed_length > MAX_PIECE {
                return bad(format!("chunk {i} is out of place or too large"));
            }
            if !is_sha256(&c.sha256) || !is_sha256(&c.compressed_sha256) {
                return bad(format!("chunk {i} has no digest"));
            }
            at += c.length;
            packed += c.compressed_length;
        }
        if at != self.bytes || packed != self.compressed_bytes {
            return bad("sizes don't add up".into());
        }
        Ok(())
    }

    /// Where a piece starts in the packed file.
    pub fn packed_offset(&self, index: usize) -> u64 {
        self.chunks[..index].iter().map(|c| c.compressed_length).sum()
    }

    /// The first piece that isn't completely on the phone yet.
    pub fn first_missing(&self, written: u64) -> usize {
        self.chunks.iter().position(|c| c.offset + c.length > written).unwrap_or(self.chunks.len())
    }
}
