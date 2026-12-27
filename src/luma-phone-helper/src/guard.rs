// SPDX-License-Identifier: Apache-2.0
//! The only place that opens a partition for writing.
//!
//! 1. Before anything else every disk and partition is locked against writing
//!    in the kernel ([`lock_everything`]), `userdata` included.
//! 2. The partition table is compared with what this phone must have. Only
//!    then, and only for the one partition named [`TARGET`], is the lock taken
//!    off again ([`Guard::target`]).
//! 3. [`Guard::read`] opens the others, read-only.
//!
//! The installed Luma's slot step uses the same rules with its own short list
//! ([`SlotDoor`]). The helper program never makes one; `tests/one_door.rs`
//! checks that, and that no other module opens a device for writing.

use crate::phone::Phone;
use crate::{Outcome, Refusal, log, storage, sys};
use std::fs::{File, OpenOptions};
use std::io;
use std::os::unix::fs::{FileExt, FileTypeExt, MetadataExt, OpenOptionsExt};
use std::path::Path;

/// The only partition the helper ever writes.
pub const TARGET: &str = "userdata";
/// The partitions the installed Luma may write its boot image to.
pub const BOOT_SLOTS: [&str; 2] = ["boot_a", "boot_b"];
/// Holds the slot flags, and the phone's own settings next to them.
pub const FLAGS: &str = "devinfo";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Block {
    /// Kernel name, e.g. `sda34`.
    pub node: String,
    /// Name in the partition table; empty for a whole disk.
    pub name: String,
    /// The disk this partition is on; its own name for a whole disk.
    pub disk: String,
    pub start: u64,
    pub size: u64,
    pub number: (u32, u32),
}

fn field<'a>(uevent: &'a str, key: &str) -> Option<&'a str> {
    uevent.lines().find_map(|l| l.strip_prefix(key)?.strip_prefix('='))
}

fn number(path: &Path) -> Option<u64> {
    std::fs::read_to_string(path).ok()?.trim().parse().ok()
}

/// Every disk and partition of the phone. Loop, RAM and mapped devices are not
/// the phone's own storage and are left out.
pub fn scan() -> io::Result<Vec<Block>> {
    let mut found = Vec::new();
    for entry in std::fs::read_dir("/sys/class/block")? {
        let entry = entry?;
        let node = entry.file_name().to_string_lossy().into_owned();
        if ["loop", "ram", "dm-", "zram", "nbd", "md"].iter().any(|p| node.starts_with(p)) {
            continue;
        }
        let path = std::fs::canonicalize(entry.path())?;
        let uevent = std::fs::read_to_string(path.join("uevent"))?;
        let part = field(&uevent, "DEVTYPE") == Some("partition");
        let number_of = |key| field(&uevent, key).and_then(|v| v.parse().ok());
        let (Some(major), Some(minor)) = (number_of("MAJOR"), number_of("MINOR")) else { continue };
        let disk = if part {
            path.parent().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()
        } else {
            node.clone()
        };
        found.push(Block {
            name: if part { field(&uevent, "PARTNAME").unwrap_or("").to_string() } else { String::new() },
            disk,
            start: number(&path.join("start")).unwrap_or(0) * 512,
            size: number(&path.join("size")).unwrap_or(0) * 512,
            number: (major, minor),
            node,
        });
    }
    found.sort_by(|a, b| a.disk.cmp(&b.disk).then(a.start.cmp(&b.start)).then(a.node.cmp(&b.node)));
    Ok(found)
}

fn open_node(block: &Block, write: bool) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    if write {
        // Exclusive: nothing may have it mounted or in use.
        options.write(true).custom_flags(libc::O_EXCL);
    }
    let file = options.open(format!("/dev/{}", block.node))?;
    // The name in /dev is only a name; the numbers say which device this is.
    let meta = file.metadata()?;
    let (major, minor) = (libc::major(meta.rdev() as _) as u32, libc::minor(meta.rdev() as _) as u32);
    if !meta.file_type().is_block_device() || (major, minor) != block.number {
        return Err(io::Error::other(format!("/dev/{} is not {}:{}", block.node, block.number.0, block.number.1)));
    }
    Ok(file)
}

/// Lock every disk and partition against writing. The disk that holds
/// `userdata` itself stays unlocked, because the kernel counts that lock for
/// all its partitions; nothing here ever opens a whole disk for writing.
pub fn lock_everything(blocks: &[Block]) -> Outcome<()> {
    let target_disk: Vec<_> = blocks.iter().filter(|b| b.name == TARGET).map(|b| b.disk.clone()).collect();
    for block in blocks {
        if block.name.is_empty() && target_disk.contains(&block.disk) {
            continue;
        }
        let locked = open_node(block, false).and_then(|f| {
            sys::set_read_only(&f, true)?;
            sys::is_read_only(&f)
        });
        match locked {
            Ok(true) => {}
            Ok(false) => return Err(storage("lock", format!("{} stayed writable", block.node))),
            Err(e) => return Err(storage("lock", format!("{}: {e}", block.node))),
        }
    }
    Ok(())
}

/// Compare the partition table with the phone's. Returns `userdata`.
pub fn recognise<'a>(blocks: &'a [Block], phone: &Phone) -> Outcome<&'a Block> {
    let refuse = |what: String| {
        log::line(&format!("guard: {what}"));
        Err(Refusal::new(
            "phone",
            format!("The storage of this phone isn't laid out like a {}'s. Nothing was changed.", phone.name),
        ))
    };
    let one = |name: &str| {
        let mut all = blocks.iter().filter(|b| b.name == name);
        match (all.next(), all.next()) {
            (Some(b), None) => Ok(b),
            (None, _) => Err(format!("no partition {name}")),
            _ => Err(format!("{name} exists more than once")),
        }
    };
    let target = match one(TARGET) {
        Ok(t) => t,
        Err(e) => return refuse(e),
    };
    if target.size < phone.smallest_target {
        return refuse(format!("{TARGET} is only {} bytes", target.size));
    }
    for name in &phone.absent {
        if blocks.iter().any(|b| b.name == *name) {
            return refuse(format!("unexpected partition {name}"));
        }
    }
    for (name, size) in &phone.partitions {
        match one(name) {
            Ok(b) if b.size == *size => {}
            Ok(b) => return refuse(format!("{name} is {} bytes, not {size}", b.size)),
            Err(e) => return refuse(e),
        }
    }
    for name in &phone.before_target {
        match one(name) {
            Ok(b) if b.disk == target.disk && b.start + b.size <= target.start => {}
            Ok(_) => return refuse(format!("{name} is not in front of {TARGET}")),
            Err(e) => return refuse(e),
        }
    }
    if blocks.iter().any(|b| b.disk == target.disk && !b.name.is_empty() && b.start > target.start) {
        return refuse(format!("{TARGET} is not the last partition"));
    }
    Ok(target)
}

pub struct Guard {
    blocks: Vec<Block>,
    target: Block,
}

impl Guard {
    /// Lock everything, then recognise the phone. A phone that isn't
    /// recognised stays locked.
    pub fn new(phone: &Phone) -> Outcome<Guard> {
        let blocks = scan().map_err(|e| storage("scan", e))?;
        lock_everything(&blocks)?;
        let target = recognise(&blocks, phone)?.clone();
        log::line(&format!("guard: {} partitions locked, {} is {} ({} bytes)", blocks.len(), TARGET, target.node, target.size));
        Ok(Guard { blocks, target })
    }

    fn block(&self, name: &str) -> io::Result<&Block> {
        self.blocks.iter().find(|b| b.name == name).ok_or_else(|| io::ErrorKind::NotFound.into())
    }

    pub fn target_size(&self) -> u64 {
        self.target.size
    }

    /// Open a partition for reading.
    pub fn read(&self, name: &str) -> io::Result<File> {
        open_node(self.block(name)?, false)
    }

    /// Open `userdata`, and only `userdata`, for writing.
    pub fn target(&self) -> Outcome<Target> {
        let open = || {
            let node = open_node(&self.target, false)?;
            sys::set_read_only(&node, false)?;
            drop(node);
            let file = open_node(&self.target, true)?;
            if sys::device_size(&file)? != self.target.size {
                return Err(io::Error::other("the size changed"));
            }
            Ok(file)
        };
        let file = open().map_err(|e| storage("open userdata", e))?;
        Ok(Target { file, size: self.target.size })
    }
}

/// The installed Luma's door: the two boot slots and the slot flags. The
/// system runs from `userdata` here, so nothing is locked; everything that
/// isn't on this short list is opened read-only as before.
pub struct SlotDoor {
    blocks: Vec<Block>,
}

impl SlotDoor {
    pub fn new(phone: &Phone) -> Outcome<SlotDoor> {
        let blocks = scan().map_err(|e| storage("scan", e))?;
        recognise(&blocks, phone)?;
        Ok(SlotDoor { blocks })
    }

    fn open(&self, name: &str, write: bool) -> io::Result<(File, u64)> {
        let block = self.blocks.iter().find(|b| b.name == name).ok_or(io::ErrorKind::NotFound)?;
        Ok((open_node(block, write)?, block.size))
    }

    pub fn read(&self, name: &str) -> io::Result<(File, u64)> {
        self.open(name, false)
    }

    pub fn boot_slot(&self, slot: Slot) -> io::Result<(File, u64)> {
        self.open(BOOT_SLOTS[slot as usize], true)
    }

    pub fn slot_flags(&self) -> io::Result<(File, u64)> {
        self.open(FLAGS, true)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slot {
    A = 0,
    B = 1,
}

impl Slot {
    pub const BOTH: [Slot; 2] = [Slot::A, Slot::B];

    pub fn suffix(self) -> &'static str {
        ["_a", "_b"][self as usize]
    }

    pub fn other(self) -> Slot {
        [Slot::B, Slot::A][self as usize]
    }

    pub fn from_suffix(suffix: &str) -> Option<Slot> {
        Slot::BOTH.into_iter().find(|s| s.suffix() == suffix)
    }
}

/// `userdata`, opened for writing.
pub struct Target {
    file: File,
    size: u64,
}

/// What the installation needs of a storage device. A trait so that the tests
/// can cut the power at every single step.
pub trait Disk {
    fn size(&self) -> u64;
    fn write(&self, offset: u64, data: &[u8]) -> io::Result<()>;
    fn read(&self, offset: u64, data: &mut [u8]) -> io::Result<()>;
    /// Returns when everything written so far survives a loss of power.
    fn sync(&self) -> io::Result<()>;
    /// The next read comes from the storage, not from memory.
    fn forget(&self) -> io::Result<()>;
    fn discard(&self, offset: u64, length: u64) -> io::Result<()>;
}

pub fn inside(size: u64, offset: u64, length: usize) -> io::Result<()> {
    match offset.checked_add(length as u64) {
        Some(end) if end <= size => Ok(()),
        _ => Err(io::Error::other(format!("{length} bytes at {offset} are outside"))),
    }
}

impl Disk for Target {
    fn size(&self) -> u64 {
        self.size
    }

    fn write(&self, offset: u64, data: &[u8]) -> io::Result<()> {
        inside(self.size, offset, data.len())?;
        self.file.write_all_at(data, offset)
    }

    fn read(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
        inside(self.size, offset, data.len())?;
        self.file.read_exact_at(data, offset)
    }

    fn sync(&self) -> io::Result<()> {
        self.file.sync_data()
    }

    fn forget(&self) -> io::Result<()> {
        sys::forget_cache(&self.file)
    }

    fn discard(&self, offset: u64, length: u64) -> io::Result<()> {
        inside(self.size, offset, 0)?;
        sys::discard(&self.file, offset, length.min(self.size - offset))
    }
}

impl Target {
    /// A partition inside the installed image, as a device that can be mounted.
    pub fn window(&self, offset: u64, length: u64, read_only: bool) -> io::Result<sys::Window> {
        if offset.checked_add(length).is_none_or(|end| end > self.size) {
            return Err(io::Error::other("the window is outside"));
        }
        sys::Window::open(&self.file, offset, length, crate::gpt::SECTOR as u32, read_only)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn phone() -> Phone {
        Phone {
            product: "test".into(),
            name: "Test Phone".into(),
            compatible: "x".into(),
            smallest_target: 1000,
            partitions: BTreeMap::from([("efs".into(), 64), ("super".into(), 500)]),
            before_target: vec!["efs".into(), "super".into()],
            absent: vec!["zoned_device".into()],
            boot_image: 1,
            mark_good: "m".into(),
            on_trial: "t".into(),
            var: "v".into(),
            firmware: "f".into(),
            android_slot: "s".into(),
        }
    }

    fn table() -> Vec<Block> {
        let b = |node: &str, name: &str, disk: &str, start, size, minor| Block {
            node: node.into(),
            name: name.into(),
            disk: disk.into(),
            start,
            size,
            number: (8, minor),
        };
        vec![
            b("sda", "", "sda", 0, 5000, 0),
            b("sda1", "efs", "sda", 10, 64, 1),
            b("sda2", "super", "sda", 100, 500, 2),
            b("sda3", "userdata", "sda", 600, 4000, 3),
            b("sdb", "", "sdb", 0, 100, 16),
        ]
    }

    #[test]
    fn the_right_table_is_recognised() {
        assert_eq!(recognise(&table(), &phone()).unwrap().node, "sda3");
    }

    #[test]
    fn every_difference_is_refused() {
        let change = |f: &dyn Fn(&mut Vec<Block>)| {
            let mut t = table();
            f(&mut t);
            assert_eq!(recognise(&t, &phone()).unwrap_err().code, "phone");
        };
        change(&|t| t[3].name = "data".into());
        change(&|t| t[3].size = 999);
        change(&|t| t[1].size = 65);
        change(&|t| t[1].name = "EFS".into());
        change(&|t| t[2].disk = "sdb".into());
        change(&|t| t[2].start = 5000);
        change(&|t| t.push(Block { node: "sdb1".into(), disk: "sdb".into(), ..table()[3].clone() }));
        change(&|t| t.push(Block { node: "sdb1".into(), name: "zoned_device".into(), ..table()[4].clone() }));
        change(&|t| t.push(Block { node: "sda4".into(), name: "more".into(), start: 4700, ..table()[3].clone() }));
        change(&|t| t.clear());
    }

    #[test]
    fn nothing_reaches_past_the_end() {
        assert!(inside(100, 90, 10).is_ok());
        assert!(inside(100, 91, 10).is_err());
        assert!(inside(100, u64::MAX, 10).is_err());
    }
}
