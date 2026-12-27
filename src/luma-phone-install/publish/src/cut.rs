// SPDX-License-Identifier: Apache-2.0
//! Cuts an image into pieces: one file of zstd frames and the list of them.

use crate::sha256;
use luma_phone_install::chunks::{Chunk, ChunkList, KIND, MAX_PIECE, hex};
use sha2::{Digest, Sha256};
use std::io::{self, Read, Write};

pub struct Cut<'a> {
    /// What it is an image of: `luma-aarch64`, `kit-google-tokay`.
    pub image: &'a str,
    pub build: &'a str,
    /// The name of the packed file.
    pub file: &'a str,
    pub piece: u64,
    pub level: i32,
}

/// One MiB less than the limit, so that a piece that doesn't compress still
/// fits when packed.
pub const PIECE: u64 = MAX_PIECE - (1 << 20);

fn read_full(r: &mut impl Read, n: usize) -> io::Result<Vec<u8>> {
    let mut b = Vec::with_capacity(n);
    r.take(n as u64).read_to_end(&mut b)?;
    Ok(b)
}

impl Cut<'_> {
    pub fn run(&self, mut raw: impl Read, mut packed: impl Write) -> io::Result<ChunkList> {
        if self.piece == 0 || self.piece > PIECE || !self.piece.is_multiple_of(4096) {
            return Err(io::Error::other(format!("piece size must be a multiple of 4096, at most {PIECE}")));
        }
        let workers = std::thread::available_parallelism().map_or(4, |n| n.get()).min(16);
        let mut whole = Sha256::new();
        let mut l = ChunkList {
            kind: KIND.into(),
            version: 1,
            image: self.image.into(),
            build: self.build.into(),
            file: self.file.into(),
            compressed_bytes: 0,
            bytes: 0,
            sha256: String::new(),
            chunks: Vec::new(),
        };
        loop {
            let mut batch = Vec::new();
            while batch.len() < workers {
                let b = read_full(&mut raw, self.piece as usize)?;
                if b.is_empty() {
                    break;
                }
                whole.update(&b);
                batch.push(b);
            }
            if batch.is_empty() {
                break;
            }
            let level = self.level;
            let done: Vec<io::Result<(Vec<u8>, String, String)>> = std::thread::scope(|s| {
                let work: Vec<_> = batch
                    .iter()
                    .map(|b| {
                        s.spawn(move || {
                            let z = zstd::bulk::compress(b, level)?;
                            let (raw, packed) = (sha256(b), sha256(&z));
                            Ok((z, raw, packed))
                        })
                    })
                    .collect();
                work.into_iter().map(|w| w.join().expect("compressor")).collect()
            });
            for (b, d) in batch.iter().zip(done) {
                let (z, raw_sha, packed_sha) = d?;
                packed.write_all(&z)?;
                l.chunks.push(Chunk {
                    offset: l.bytes,
                    length: b.len() as u64,
                    compressed_length: z.len() as u64,
                    sha256: raw_sha,
                    compressed_sha256: packed_sha,
                });
                l.bytes += b.len() as u64;
                l.compressed_bytes += z.len() as u64;
            }
        }
        packed.flush()?;
        l.sha256 = hex(&whole.finalize());
        l.check().map_err(io::Error::other)?;
        Ok(l)
    }
}
