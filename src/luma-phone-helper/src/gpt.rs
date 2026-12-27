// SPDX-License-Identifier: Apache-2.0
//! The partition table inside Luma's image. `userdata` holds a complete disk
//! with 4096-byte sectors.

use crate::guard::Disk;
use std::io;

pub const SECTOR: u64 = 4096;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Part {
    pub name: String,
    pub offset: u64,
    pub length: u64,
}

fn number(b: &[u8], at: usize) -> u64 {
    u64::from_le_bytes(b[at..at + 8].try_into().unwrap())
}

pub fn read(disk: &dyn Disk, limit: u64) -> io::Result<Vec<Part>> {
    let bad = || io::Error::new(io::ErrorKind::InvalidData, "no partition table in the image");
    let mut head = vec![0; SECTOR as usize];
    disk.read(SECTOR, &mut head)?;
    let count = u32::from_le_bytes(head[80..84].try_into().unwrap()) as usize;
    let size = u32::from_le_bytes(head[84..88].try_into().unwrap()) as usize;
    if &head[..8] != b"EFI PART" || !(1..=1024).contains(&count) || !(128..=4096).contains(&size) {
        return Err(bad());
    }
    let at = number(&head, 72).checked_mul(SECTOR).filter(|a| *a < limit).ok_or_else(bad)?;
    let mut table = vec![0; (count * size).next_multiple_of(SECTOR as usize)];
    disk.read(at, &mut table)?;
    let mut parts = Vec::new();
    for entry in table.chunks_exact(size).take(count).filter(|e| e[..16] != [0; 16]) {
        let (first, last) = (number(entry, 32), number(entry, 40));
        let end = last.checked_add(1).and_then(|n| n.checked_mul(SECTOR)).filter(|e| *e <= limit).ok_or_else(bad)?;
        let offset = first.checked_mul(SECTOR).filter(|o| *o < end).ok_or_else(bad)?;
        let name: Vec<u16> =
            entry[56..128].as_chunks().0.iter().map(|c| u16::from_le_bytes(*c)).take_while(|c| *c != 0).collect();
        parts.push(Part { name: String::from_utf16_lossy(&name), offset, length: end - offset });
    }
    Ok(parts)
}

pub fn find(disk: &dyn Disk, limit: u64, name: &str) -> io::Result<Part> {
    let mut all = read(disk, limit)?.into_iter().filter(|p| p.name == name);
    match (all.next(), all.next()) {
        (Some(p), None) => Ok(p),
        _ => Err(io::Error::new(io::ErrorKind::InvalidData, format!("the image has no partition {name}"))),
    }
}
