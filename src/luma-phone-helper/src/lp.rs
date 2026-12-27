// SPDX-License-Identifier: Apache-2.0
//! Android's `super` partition: which pieces of it make up `vendor`.
//!
//! The table has a copy per slot, each with checksums. Only plain (linear)
//! pieces of `super` itself are accepted.
//!
//! An Android update leaves its marks in the table: the attribute "updated" and
//! partitions named `-cow`. Android never takes them away again, so they say
//! that there was an update, not whether it is finished. While it isn't, the
//! content read through this table is not the new one; whoever reads it
//! compares it with known digests anyway.

use crate::guard::Slot;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io;
use std::os::unix::fs::FileExt;
use std::sync::Arc;

const GEOMETRY: u64 = 4096;
const GEOMETRY_MAGIC: u32 = 0x616c_4467;
const HEADER_MAGIC: u32 = 0x414c_5030;
const SECTOR: u64 = 512;
/// Partition attribute: came with an update, not from a factory image.
const UPDATED: u32 = 1 << 2;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Piece {
    pub offset: u64,
    pub length: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Found {
    /// The name isn't in the table or has no content.
    Nothing,
    Pieces {
        pieces: Vec<Piece>,
        /// It came with an update, which may not be finished.
        updated: bool,
    },
}

pub trait ReadAt {
    fn read_at(&self, offset: u64, data: &mut [u8]) -> io::Result<()>;
}

impl ReadAt for File {
    fn read_at(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
        self.read_exact_at(data, offset)
    }
}

fn bad(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, format!("super: {what}"))
}

fn u32_at(b: &[u8], at: usize) -> io::Result<u32> {
    let end = at.checked_add(4).ok_or_else(|| bad("number"))?;
    Ok(u32::from_le_bytes(b.get(at..end).ok_or_else(|| bad("table is cut off"))?.try_into().unwrap()))
}

fn u64_at(b: &[u8], at: usize) -> io::Result<u64> {
    Ok(u32_at(b, at)? as u64 | (u32_at(b, at + 4)? as u64) << 32)
}

struct Tables {
    header: Vec<u8>,
    tables: Vec<u8>,
}

fn tables(device: &dyn ReadAt, slot: Slot) -> io::Result<Tables> {
    let mut geometry = vec![0; 4096];
    device.read_at(GEOMETRY, &mut geometry)?;
    let good = |g: &[u8]| -> io::Result<bool> {
        let size = u32_at(g, 4)? as usize;
        if u32_at(g, 0)? != GEOMETRY_MAGIC || !(52..=4096).contains(&size) {
            return Ok(false);
        }
        let mut copy = g[..size].to_vec();
        copy[8..40].fill(0);
        Ok(Sha256::digest(&copy)[..] == g[8..40])
    };
    if !good(&geometry)? {
        device.read_at(GEOMETRY + 4096, &mut geometry)?;
        if !good(&geometry)? {
            return Err(bad("no geometry"));
        }
    }
    let most = u32_at(&geometry, 40)? as u64;
    let slots = u32_at(&geometry, 44)? as u64;
    if most == 0 || most > 1 << 20 || most % 4096 != 0 || slots <= slot as u64 || slots > 16 {
        return Err(bad("geometry"));
    }
    let first = GEOMETRY + 2 * 4096;
    let mut last = bad("no table");
    for copy in 0..2 {
        match table_at(device, first + copy * slots * most + slot as u64 * most, most) {
            Ok(t) => return Ok(t),
            Err(e) => last = e,
        }
    }
    Err(last)
}

fn table_at(device: &dyn ReadAt, offset: u64, most: u64) -> io::Result<Tables> {
    let mut block = vec![0; most as usize];
    device.read_at(offset, &mut block)?;
    if u32_at(&block, 0)? != HEADER_MAGIC || u32_at(&block, 4)? & 0xffff != 10 {
        return Err(bad("no table"));
    }
    let header = u32_at(&block, 8)? as usize;
    let size = u32_at(&block, 44)? as usize;
    if !(128..=4096).contains(&header) || header + size > block.len() {
        return Err(bad("table size"));
    }
    let mut copy = block[..header].to_vec();
    copy[12..44].fill(0);
    let tables = &block[header..header + size];
    if Sha256::digest(&copy)[..] != block[12..44] || Sha256::digest(tables)[..] != block[48..80] {
        return Err(bad("table is damaged"));
    }
    Ok(Tables { header: block[..header].to_vec(), tables: tables.to_vec() })
}

/// Where a logical partition lies. `slot` chooses the copy of the table.
pub fn find(device: &dyn ReadAt, slot: Slot, name: &str, super_size: u64) -> io::Result<Found> {
    let Tables { header, tables } = tables(device, slot)?;
    let list = |n: usize| -> io::Result<(usize, usize, usize)> {
        let at = 80 + 12 * n;
        let (offset, count, size) =
            (u32_at(&header, at)? as usize, u32_at(&header, at + 4)? as usize, u32_at(&header, at + 8)? as usize);
        let end = count.checked_mul(size).and_then(|l| l.checked_add(offset)).ok_or_else(|| bad("table"))?;
        if end > tables.len() || count > 4096 { Err(bad("table")) } else { Ok((offset, count, size)) }
    };
    let (parts, part_count, part_size) = list(0)?;
    let (extents, extent_count, extent_size) = list(1)?;
    if part_size < 52 || extent_size < 24 {
        return Err(bad("entry size"));
    }
    let name_at = |i: usize| {
        let raw = &tables[parts + i * part_size..][..36];
        &raw[..raw.iter().position(|b| *b == 0).unwrap_or(36)]
    };
    let snapshot = format!("{name}-cow");
    let snapshot = (0..part_count).any(|i| name_at(i) == snapshot.as_bytes());
    let Some(i) = (0..part_count).find(|i| name_at(*i) == name.as_bytes()) else { return Ok(Found::Nothing) };
    let at = parts + i * part_size;
    let updated = snapshot || u32_at(&tables, at + 36)? & UPDATED != 0;
    let (first, count) = (u32_at(&tables, at + 40)? as usize, u32_at(&tables, at + 44)? as usize);
    if first.checked_add(count).is_none_or(|end| end > extent_count) {
        return Err(bad("piece list"));
    }
    let mut pieces = Vec::new();
    for e in first..first + count {
        let at = extents + e * extent_size;
        let (sectors, kind) = (u64_at(&tables, at)?, u32_at(&tables, at + 8)?);
        let (data, source) = (u64_at(&tables, at + 12)?, u32_at(&tables, at + 20)?);
        if kind != 0 || source != 0 {
            return Err(bad("a piece that isn't plain"));
        }
        let (Some(offset), Some(length)) = (data.checked_mul(SECTOR), sectors.checked_mul(SECTOR)) else {
            return Err(bad("piece"));
        };
        if offset.checked_add(length).is_none_or(|end| end > super_size) {
            return Err(bad("a piece outside"));
        }
        pieces.push(Piece { offset, length });
    }
    Ok(if pieces.is_empty() { Found::Nothing } else { Found::Pieces { pieces, updated } })
}

/// The pieces, read as one device.
#[derive(Clone)]
pub struct Joined {
    pub device: Arc<File>,
    pub pieces: Vec<Piece>,
}

impl ReadAt for Joined {
    fn read_at(&self, mut offset: u64, mut data: &mut [u8]) -> io::Result<()> {
        for piece in &self.pieces {
            if data.is_empty() {
                break;
            }
            if offset >= piece.length {
                offset -= piece.length;
                continue;
            }
            let take = data.len().min((piece.length - offset) as usize);
            let (now, rest) = data.split_at_mut(take);
            self.device.read_exact_at(now, piece.offset + offset)?;
            data = rest;
            offset = 0;
        }
        if data.is_empty() { Ok(()) } else { Err(io::ErrorKind::UnexpectedEof.into()) }
    }
}

impl ext4_view::Ext4Read for Joined {
    fn read(&mut self, start: u64, data: &mut [u8]) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
        self.read_at(start, data).map_err(Into::into)
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;

    impl ReadAt for Vec<u8> {
        fn read_at(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
            let at = offset as usize;
            data.copy_from_slice(self.get(at..at + data.len()).ok_or(io::ErrorKind::UnexpectedEof)?);
            Ok(())
        }
    }

    type Entry = (&'static str, u32, Vec<(u64, u64, u32)>);

    fn build(parts: &[Entry]) -> Vec<u8> {
        let (mut table, mut extents) = (Vec::new(), Vec::new());
        for (name, attributes, pieces) in parts {
            let mut e = vec![0u8; 52];
            e[..name.len()].copy_from_slice(name.as_bytes());
            e[36..40].copy_from_slice(&attributes.to_le_bytes());
            e[40..44].copy_from_slice(&((extents.len() / 24) as u32).to_le_bytes());
            e[44..48].copy_from_slice(&(pieces.len() as u32).to_le_bytes());
            table.extend(e);
            for (sectors, data, kind) in pieces {
                extents.extend(sectors.to_le_bytes());
                extents.extend(kind.to_le_bytes());
                extents.extend(data.to_le_bytes());
                extents.extend(0u32.to_le_bytes());
            }
        }
        let count = parts.len() as u32;
        let extent_at = table.len() as u32;
        let extent_count = (extents.len() / 24) as u32;
        table.extend(extents);
        let mut h = vec![0u8; 128];
        h[0..4].copy_from_slice(&HEADER_MAGIC.to_le_bytes());
        h[4..6].copy_from_slice(&10u16.to_le_bytes());
        h[8..12].copy_from_slice(&128u32.to_le_bytes());
        h[44..48].copy_from_slice(&(table.len() as u32).to_le_bytes());
        h[48..80].copy_from_slice(&Sha256::digest(&table));
        for (n, v) in [0, count, 52, extent_at, extent_count, 24].into_iter().enumerate() {
            h[80 + 4 * n..84 + 4 * n].copy_from_slice(&v.to_le_bytes());
        }
        let sum = Sha256::digest(&h);
        h[12..44].copy_from_slice(&sum);
        let mut g = vec![0u8; 4096];
        g[0..4].copy_from_slice(&GEOMETRY_MAGIC.to_le_bytes());
        g[4..8].copy_from_slice(&52u32.to_le_bytes());
        g[40..44].copy_from_slice(&65536u32.to_le_bytes());
        g[44..48].copy_from_slice(&2u32.to_le_bytes());
        let sum = Sha256::digest(&g[..52]);
        g[8..40].copy_from_slice(&sum);
        let mut out = vec![0u8; 12288 + 4 * 65536];
        out[4096..8192].copy_from_slice(&g);
        out[8192..12288].copy_from_slice(&g);
        for copy in 0..4 {
            out[12288 + copy * 65536..][..128].copy_from_slice(&h);
            out[12288 + copy * 65536 + 128..][..table.len()].copy_from_slice(&table);
        }
        out
    }

    const SIZE: u64 = 1 << 30;

    #[test]
    fn pieces_are_found_in_order() {
        let d = build(&[
            ("system_a", 1, vec![(8, 100, 0)]),
            ("vendor_a", 1, vec![(16, 2048, 0), (8, 4096, 0)]),
            ("vendor_b", 1, vec![]),
        ]);
        let Found::Pieces { pieces: p, updated: false } = find(&d, Slot::A, "vendor_a", SIZE).unwrap() else { panic!() };
        assert_eq!(p, [Piece { offset: 2048 * 512, length: 8192 }, Piece { offset: 4096 * 512, length: 4096 }]);
        assert_eq!(find(&d, Slot::A, "vendor_b", SIZE).unwrap(), Found::Nothing);
        assert_eq!(find(&d, Slot::B, "vendor", SIZE).unwrap(), Found::Nothing);
    }

    #[test]
    fn an_update_leaves_its_marks() {
        for parts in [
            vec![("vendor_b", 1 | UPDATED, vec![(8, 100, 0)])],
            vec![("vendor_b", 1, vec![(8, 100, 0)]), ("vendor_b-cow", 0, vec![(8, 200, 0)])],
        ] {
            let found = find(&build(&parts), Slot::B, "vendor_b", SIZE).unwrap();
            assert_eq!(found, Found::Pieces { pieces: vec![Piece { offset: 51200, length: 4096 }], updated: true });
        }
    }

    #[test]
    fn a_damaged_copy_falls_back_to_the_other() {
        let mut d = build(&[("vendor_a", 1, vec![(8, 100, 0)])]);
        d[12288 + 200] ^= 1;
        assert!(matches!(find(&d, Slot::A, "vendor_a", SIZE).unwrap(), Found::Pieces { .. }));
        d[12288 + 2 * 65536 + 200] ^= 1;
        assert!(find(&d, Slot::A, "vendor_a", SIZE).is_err());
        let mut d = build(&[]);
        d[4100] ^= 1;
        assert_eq!(find(&d, Slot::A, "vendor_a", SIZE).unwrap(), Found::Nothing);
        d[8200] ^= 1;
        assert!(find(&d, Slot::A, "vendor_a", SIZE).is_err());
    }

    #[test]
    fn pieces_outside_or_of_another_kind_are_errors() {
        assert!(find(&build(&[("vendor_a", 1, vec![(8, SIZE / 512, 0)])]), Slot::A, "vendor_a", SIZE).is_err());
        assert!(find(&build(&[("vendor_a", 1, vec![(u64::MAX, 1, 0)])]), Slot::A, "vendor_a", SIZE).is_err());
        assert!(find(&build(&[("vendor_a", 1, vec![(8, 1, 1)])]), Slot::A, "vendor_a", SIZE).is_err());
    }

    #[test]
    fn damaged_bytes_never_panic() {
        let good = build(&[("vendor_a", 1, vec![(8, 100, 0)])]);
        for at in (4096..4160).chain(12288..12288 + 260) {
            for value in [0, 0x7f, 0xff] {
                let mut d = good.clone();
                d[at] = value;
                let _ = find(&d, Slot::A, "vendor_a", SIZE);
            }
        }
    }
}
