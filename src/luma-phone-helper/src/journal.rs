// SPDX-License-Identifier: Apache-2.0
//! What has been written so far, kept at the end of `userdata`.
//!
//! One 4096-byte record per step, each with its own checksum, the number of
//! this installation and its place in the list. A record is only added after
//! the data it speaks of is on the storage, so a record that can be read is
//! true, and a torn one ends the list. The installed Luma later grows over
//! this area; an old list can then be damaged but not wrong, because the
//! whole image is read back before anything counts as done.

use crate::guard::Disk;
use crate::install::Extra;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io;

pub const RECORD: usize = 4096;
/// The area at the end of `userdata`.
pub const TAIL: u64 = 64 << 20;
const MOST: u64 = TAIL / RECORD as u64;
const MAGIC: &[u8; 8] = b"LUMAREC1";

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Record {
    Begin {
        sha256: String,
        bytes: u64,
    },
    Piece {
        offset: u64,
        length: u64,
        sha256: String,
    },
    /// The piece at this offset doesn't count any more.
    Drop {
        offset: u64,
    },
    Extra {
        extra: Extra,
        sha256: String,
        bytes: u64,
    },
    /// The whole image was read back and is right.
    Verified,
    Done {
        android: String,
    },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Piece {
    pub length: u64,
    pub sha256: String,
}

#[derive(Debug, Default)]
pub struct Journal {
    run: [u8; 16],
    next: u64,
    pub begin: Option<(String, u64)>,
    pub pieces: BTreeMap<u64, Piece>,
    pub extras: BTreeMap<Extra, (String, u64)>,
    pub verified: bool,
    pub done: bool,
}

fn place(size: u64, index: u64) -> u64 {
    (size & !(RECORD as u64 - 1)) - TAIL + index * RECORD as u64
}

fn encode(run: &[u8; 16], index: u64, record: &Record) -> Vec<u8> {
    let text = serde_json::to_vec(record).unwrap_or_default();
    let mut out = vec![0; RECORD];
    out[..8].copy_from_slice(MAGIC);
    out[8..24].copy_from_slice(run);
    out[24..32].copy_from_slice(&index.to_le_bytes());
    out[32..36].copy_from_slice(&(text.len() as u32).to_le_bytes());
    out[36..36 + text.len()].copy_from_slice(&text);
    let sum = Sha256::digest(&out[..RECORD - 32]);
    out[RECORD - 32..].copy_from_slice(&sum);
    out
}

fn decode(data: &[u8], index: u64) -> Option<([u8; 16], Record)> {
    if &data[..8] != MAGIC || Sha256::digest(&data[..RECORD - 32])[..] != data[RECORD - 32..] {
        return None;
    }
    if data[24..32] != index.to_le_bytes() {
        return None;
    }
    let length = u32::from_le_bytes(data[32..36].try_into().ok()?) as usize;
    let record = serde_json::from_slice(data.get(36..36 + length)?).ok()?;
    Some((data[8..24].try_into().ok()?, record))
}

impl Journal {
    pub fn load(disk: &dyn Disk) -> io::Result<Journal> {
        let mut journal = Journal::default();
        let mut block = vec![0; RECORD];
        while journal.next < MOST {
            disk.read(place(disk.size(), journal.next), &mut block)?;
            let Some((run, record)) = decode(&block, journal.next) else { break };
            if journal.next == 0 {
                if !matches!(record, Record::Begin { .. }) {
                    break;
                }
                journal.run = run;
            } else if run != journal.run {
                break;
            }
            journal.apply(record);
            journal.next += 1;
        }
        Ok(journal)
    }

    /// Start a new list. Until this returns the old one is gone and the new
    /// one may not exist: the phone then counts as new.
    pub fn start(disk: &dyn Disk, run: [u8; 16], sha256: &str, bytes: u64) -> io::Result<Journal> {
        let mut journal = Journal { run, ..Journal::default() };
        journal.add(disk, Record::Begin { sha256: sha256.into(), bytes })?;
        Ok(journal)
    }

    pub fn erase(disk: &dyn Disk) -> io::Result<()> {
        disk.write(place(disk.size(), 0), &[0; RECORD])?;
        disk.sync()
    }

    pub fn add(&mut self, disk: &dyn Disk, record: Record) -> io::Result<()> {
        if self.next >= MOST {
            return Err(io::Error::other("the list of steps is full"));
        }
        disk.write(place(disk.size(), self.next), &encode(&self.run, self.next, &record))?;
        disk.sync()?;
        self.next += 1;
        self.apply(record);
        Ok(())
    }

    fn apply(&mut self, record: Record) {
        match record {
            Record::Begin { sha256, bytes } => self.begin = Some((sha256, bytes)),
            Record::Piece { offset, length, sha256 } => {
                self.pieces.insert(offset, Piece { length, sha256 });
            }
            Record::Drop { offset } => {
                self.pieces.remove(&offset);
                self.verified = false;
            }
            Record::Extra { extra, sha256, bytes } => {
                self.extras.insert(extra, (sha256, bytes));
            }
            Record::Verified => self.verified = true,
            Record::Done { .. } => self.done = true,
        }
    }

    /// Bytes written without a gap from the start.
    pub fn without_gap(&self) -> u64 {
        let mut end = 0;
        for (offset, piece) in &self.pieces {
            if *offset > end {
                break;
            }
            end = end.max(offset + piece.length);
        }
        end
    }

    /// Pieces that share bytes with `offset..offset + length`.
    pub fn touching(&self, offset: u64, length: u64) -> Vec<u64> {
        self.pieces.range(..offset + length).filter(|(o, p)| **o + p.length > offset).map(|(o, _)| *o).collect()
    }
}

pub fn new_run() -> io::Result<[u8; 16]> {
    use std::io::Read;
    let mut run = [0; 16];
    std::fs::File::open("/dev/urandom")?.read_exact(&mut run)?;
    Ok(run)
}
