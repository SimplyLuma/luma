// SPDX-License-Identifier: Apache-2.0
//! "Drives are shared. Gadgets aren't. You can flip any of them, once, and Luma remembers."
//! What a disk is, from what udev knows about it and what lies at its top; who it is, whatever port it hangs on; and
//! what the person said about it. Nothing here touches a disk: `Facts` come from udev and the mount table.
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, HashMap};

/// One block device with a file system (or a lock), or a network place that is mounted here.
#[derive(Clone, Debug, Default)]
pub struct Facts {
    /// udev's properties of the device itself.
    pub own: HashMap<String, String>,
    /// Those of the USB device it hangs on, if any.
    pub usb: HashMap<String, String>,
    /// udev's properties of the devices below it: the partition under a lock, the disks under a RAID.
    pub below: Vec<HashMap<String, String>>,
    pub node: String,
    pub size: u64,
    pub removable: bool,
    /// Where it is mounted, if it is; "" when not.
    pub at: String,
    /// Which time it was mounted: pulled out and plugged in again within a moment it looks the same otherwise.
    pub mounted: u32,
    /// Mounted for writing, closed by the system since: its tables are damaged.
    pub hurt: bool,
    /// File system type from the mount table: network places have no udev record.
    pub mounted_as: String,
    /// Names at the top of the disk, those in `Users` or `home` as `Users/maya`; a folder at the top that is a person's
    /// home as `person/maya` too.
    pub top: BTreeSet<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Why { Gadget, Installer, OtherSystem, Network, Disc, Image }

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    Storage,
    /// Listed, off until somebody turns it on.
    Off(Why),
    /// Storage behind a lock: there once it is unlocked here.
    Locked,
    /// Never listed: a part of a system, or of another disk.
    Part,
}

/// Partitions that belong to a system, by GPT type (or MBR number).
const SYSTEM_PARTS: [&str; 17] = [
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "e3c9e316-0b5c-4db8-817d-f92df00215ae", "de94bba4-06d1-4d40-a16a-bfd50179d6ac", // EFI, MSR, Windows recovery
    "21686148-6449-6e6f-744e-656564454649", "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f", "bc13c2ff-59e6-4262-a352-b275fd6f7172", // BIOS boot, swap, /boot
    "4f68bce3-e8cd-4db1-96e7-fbcaf984b709", "b921b045-1df0-41c3-af44-4c6f280d3fae", "8484680c-9521-48c6-9c11-b0720656f69e", // Linux root x86-64, ARM64, /usr
    "4d21b016-b534-45c2-a9fb-5c16e091fd2d", "426f6f74-0000-11aa-aa11-00306543ecac", "52637672-7900-11aa-aa11-00306543ecac", // /var, Apple boot, Apple recovery
    "fe3a2a5d-4f32-41a7-b725-accc3285a309", "3cb8e202-3b7e-47dd-8a3c-7ff2a13cfcec", // ChromeOS
    "0xef", "0x27", "0x82",
];
/// Makers of things that are not disks, though some show themselves as one.
const GADGET_MAKERS: [&str; 25] = [
    "1949", "2237", "057e", "28de", "05ac", // Amazon Kindle, Kobo, Nintendo, Valve, Apple (iPod)
    "18d1", "22b8", "2717", "2a70", "0fce", "0e8d", "2a45", "2d95", "0bb4", // phones: Google, Motorola, Xiaomi, OnePlus, Sony, MediaTek, Meizu, vivo, HTC
    "04b0", "04a9", "04cb", "07b4", "2672", "2ca3", // cameras: Nikon, Canon, Fujifilm, Olympus, GoPro, DJI
    "091e", "1493", "041e", "2972", "0483", // Garmin, Suunto, Creative, FiiO, boards with an ST chip
];

fn get<'a>(m: &'a HashMap<String, String>, k: &str) -> &'a str { m.get(k).map_or("", String::as_str) }

/// A USB device that can do more than keep files: debugging, pictures by PTP, sound, network. ":080650:ff4201:"
fn more_than_a_disk(interfaces: &str) -> bool {
    interfaces.split(':').filter(|i| i.len() == 6).any(|i| matches!(&i[..2], "01" | "02" | "06" | "0a" | "0e" | "e0") || i.starts_with("ff42"))
}

fn plain(s: &str) -> String { s.chars().filter(|c| c.is_alphanumeric()).flat_map(char::to_lowercase).collect() }

pub fn network(kind: &str) -> bool { ["nfs", "nfs4", "cifs", "smb3", "fuse.sshfs", "davfs", "fuse.rclone", "ceph", "9p", "afs"].contains(&kind) }
/// A place the system itself lives in.
pub fn system_place(at: &str) -> bool {
    let under = |d: &str| at == d || at.strip_prefix(d).is_some_and(|r| r.starts_with('/'));
    at == "/" || at == "/home" || ["/boot", "/efi", "/sysroot", "/ostree", "/usr", "/etc", "/opt", "/root", "/nix", "/run", "/var"].iter().any(|d| under(d)) && !["/run/media/", "/var/mnt/", "/var/home/", "/var/srv/", "/var/run/media/"].iter().any(|d| at.starts_with(d))
}

/// `me`: this person's user name and full name.
pub fn class(f: &Facts, me: &[&str]) -> Class {
    use Class::*;
    let (fs, usage) = (get(&f.own, "ID_FS_TYPE"), get(&f.own, "ID_FS_USAGE"));
    let top = |n: &str| f.top.iter().any(|t| t.eq_ignore_ascii_case(n));
    let kind = if f.mounted_as.is_empty() { fs } else { f.mounted_as.as_str() };
    if network(kind) { return Off(Why::Network); }
    // Part of something else, or of the system that runs here.
    if ["swap", "LVM2_member", "linux_raid_member", "ddf_raid_member", "isw_raid_member", "zfs_member", "bcache", "squashfs", "erofs"].contains(&fs) || f.node.starts_with("zram") || f.node.starts_with("nbd") { return Part; }
    if system_place(&f.at) || get(&f.own, "UDISKS_IGNORE") == "1" { return Part; }
    if SYSTEM_PARTS.contains(&get(&f.own, "ID_PART_ENTRY_TYPE").to_ascii_lowercase().as_str()) { return Part; }
    if usage.is_empty() && f.at.is_empty() { return Part; } // no file system, an empty card reader
    if get(&f.own, "ID_CDROM") == "1" { return Off(Why::Disc); }
    if f.node.starts_with("loop") { return Off(Why::Image); }
    // Gadgets before anything about their content.
    let usb = &f.usb;
    if ["ID_MEDIA_PLAYER", "ID_MTP_DEVICE", "ID_GPHOTO2", "LIBMTP"].iter().any(|k| !get(usb, k).is_empty() || !get(&f.own, k).is_empty())
        || more_than_a_disk(get(usb, "ID_USB_INTERFACES")) || GADGET_MAKERS.contains(&get(usb, "ID_VENDOR_ID").to_ascii_lowercase().as_str()) { return Off(Why::Gadget); }
    if fs == "crypto_LUKS" || fs == "BitLocker" || usage == "crypto" { return Locked; }
    // Something to install or start a system from.
    if ["iso9660", "udf"].contains(&fs) { return Off(Why::Installer); }
    let label = get(&f.own, "ID_FS_LABEL").to_ascii_lowercase();
    if ["ventoy", "vtoyefi", "esd-usb", "ccsa", "persistence", "casper-rw"].iter().any(|l| label.starts_with(l)) || top("ventoy") || top("bootmgr") && top("sources") || top("casper") || top("LiveOS") || top("arch") && top("EFI") { return Off(Why::Installer); }
    // Somebody's system. This person's own, by the name of their folder in it, is a drive like any other.
    let windows = top("Windows") && (top("Users") || top("Program Files"));
    let mac = top("System") && top("Library") && top("Users");
    let linux = (top("etc") || top("ostree")) && (top("usr") || top("ostree")) || ["rootfs-a", "rootfs-b", "var-a", "var-b"].contains(&label.as_str());
    let people: Vec<String> = f.top.iter().filter_map(|t| t.split_once('/')).filter(|(d, _)| ["Users", "home"].iter().any(|h| h.eq_ignore_ascii_case(d))).map(|(_, n)| plain(n))
        .filter(|n| !["public", "default", "defaultuser", "allusers", "shared", "guest", "desktopini", "lostfound", ""].contains(&n.as_str())).collect();
    if windows || mac || linux { return if !people.is_empty() && people.iter().all(|p| me.iter().any(|m| plain(m) == *p)) { Storage } else { Off(Why::OtherSystem) }; }
    // A disk that is somebody's /home, or a copy of one: whoever it belongs to decides on their own computer.
    let homes: Vec<String> = f.top.iter().filter_map(|t| t.strip_prefix("person/")).map(plain).collect();
    if !homes.is_empty() && !homes.iter().all(|p| me.iter().any(|m| plain(m) == *p)) { return Off(Why::OtherSystem); }
    if f.top.contains("LOST.DIR") && top("Android") && top("Alarms") { return Off(Why::Gadget); } // a phone's own memory in "USB drive" mode
    Storage
}

/// The same drive on another port, in another reader, locked or unlocked. None: nothing about it lasts.
pub fn identity(f: &Facts) -> Option<String> {
    let id = |m: &HashMap<String, String>| { let u = get(m, "ID_FS_UUID"); if u.is_empty() || u.bytes().all(|b| b == b'0' || b == b'-') { None } else { Some(u.to_string()) } };
    if network(&f.mounted_as) { return Some(format!("net:{}", f.node)); }
    if let Some(l) = f.below.iter().find(|b| get(b, "ID_FS_USAGE") == "crypto").and_then(id) { return Some(format!("lock:{l}")); }
    if get(&f.own, "ID_FS_USAGE") == "crypto" { return id(&f.own).map(|u| format!("lock:{u}")); }
    match (id(&f.own), get(&f.own, "ID_PART_ENTRY_UUID")) {
        // FAT and exFAT have only 32 bits, NTFS 64: the size with it. Never the serial: for a card that's the reader's.
        (Some(u), _) if u.len() < 20 => Some(format!("fs:{u}:{}", f.size)),
        (Some(u), _) => Some(format!("fs:{u}")),
        (None, p) if p.len() > 11 => Some(format!("part:{p}")),
        _ => None,
    }
}

pub fn can_be_pulled(f: &Facts) -> bool { f.removable || !f.usb.is_empty() || get(&f.own, "ID_BUS") == "usb" || get(&f.own, "ID_DRIVE_FLASH_SD") == "1" || f.node.starts_with("mmcblk") && f.removable }

fn kind(f: &Facts) -> &'static str {
    let model = get(&f.usb, "ID_MODEL").to_lowercase();
    if get(&f.own, "ID_DRIVE_FLASH_SD") == "1" || f.node.starts_with("mmcblk") || f.removable && !f.usb.is_empty() && (model.contains("reader") || model.contains("sd/mmc") || model.contains("crw")) { "card" }
    else if !f.usb.is_empty() && f.removable { "usb" } else { "disk" }
}

/// What people call it: its own name, else the maker's, else the size.
pub fn name(f: &Facts) -> String {
    if network(&f.mounted_as) { if let Some(n) = f.node.trim_end_matches('/').rsplit(['/', ':']).find(|n| !n.is_empty()) { return n.into(); } }
    let label = get(&f.own, "ID_FS_LABEL").trim();
    if !label.is_empty() && !["new volume", "volume", "no name", "untitled", "usb drive", "root", "data"].contains(&label.to_lowercase().as_str()) { return label.replace('/', "-"); }
    let m = [&f.own, &f.usb].into_iter().chain(&f.below).map(|p| get(p, "ID_MODEL").replace('_', " ")).find(|m| !m.trim().is_empty()).unwrap_or_default();
    let v = get(if f.usb.is_empty() { &f.own } else { &f.usb }, "ID_VENDOR").replace('_', " ");
    let (m, v) = (m.trim(), v.trim());
    let size = if f.size >= 950_000_000_000 { format!("{:.0} TB", f.size as f64 / 1e12) } else { format!("{:.0} GB", (f.size as f64 / 1e9).max(1.0)) };
    let v = if v.len() < 3 || m.to_lowercase().contains(&v.to_lowercase()) || ["generic", "ata", "usb", "mass"].contains(&v.to_lowercase().as_str()) { "" } else { v };
    let known = !m.is_empty() && m.len() <= 24 && !m.to_lowercase().contains("storage") && !m.to_lowercase().contains("reader") && !m.to_lowercase().contains("sd/mmc");
    if known { format!("{v} {m}").trim().replace('/', "-") } else { format!("{size} drive") }
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct Known {
    pub name: String,
    /// What the person said; without a word the class decides.
    pub share: Option<bool>,
    /// Its one notification was shown.
    pub told: bool,
    pub seen: u64,
    pub size: u64,
    pub off: Option<Why>,
    #[serde(default)]
    pub kind: String,
    /// Its content was in view once: before that nobody knows whose it is.
    #[serde(default)]
    pub looked: bool,
}
impl Known { fn kind(&self) -> &'static str { match self.kind.as_str() { "usb" => "usb", "card" => "card", _ => "disk" } } }

#[derive(Clone, Debug, PartialEq)]
pub struct Drive { pub id: String, pub name: String, pub at: String, pub shared: bool, pub locked: bool, /// Its icon: usb, card or disk.
                   pub kind: &'static str, pub looked: bool, pub hurt: bool, pub node: String, pub here: bool, pub off: Option<Why>, pub size: u64, pub mounted: u32 }

/// Every drive this computer has seen, by identity; a small file in the person's own settings.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Book { pub drives: BTreeMap<String, Known> }

/// An unplugged drive stays on the other devices, grey, this long.
const REMEMBER: u64 = 30 * 86400;

impl Book {
    /// What is plugged in now. Returns the list for the other devices and for Settings, and the drives to tell about.
    pub fn look(&mut self, now: u64, all: &[Facts], me: &[&str]) -> (Vec<Drive>, Vec<Drive>) {
        let (mut out, mut tell): (Vec<Drive>, Vec<Drive>) = (vec![], vec![]);
        for f in all {
            let c = class(f, me);
            if c == Class::Part { continue; }
            let Some(mut id) = identity(f) else { continue };
            // A Btrfs over several disks has one record for each: the mounted one counts, or the first.
            if let Some(o) = out.iter_mut().find(|o| o.id == id) {
                let many = !get(&f.own, "ID_FS_UUID_SUB").is_empty();
                if many || o.at == f.at {
                    if let (true, false, Some(k)) = (o.at.is_empty(), f.at.is_empty(), self.drives.get_mut(&id)) {
                        k.looked = true;
                        k.off = if let Class::Off(w) = c { Some(w) } else { None };
                        (o.at, o.mounted, o.hurt, o.node, o.looked, o.off, o.shared) = (f.at.clone(), f.mounted, f.hurt, f.node.clone(), true, k.off, k.share.unwrap_or(k.off.is_none()));
                    }
                    continue;
                }
                // Two copies of one disk at once: the second by its own number.
                id = format!("{id}:{}", get(&f.own, "ID_SERIAL_SHORT"));
                if out.iter().any(|o| o.id == id) { continue; }
            }
            let off = if let Class::Off(w) = c { Some(w) } else { None };
            let new = !self.drives.contains_key(&id);
            let k = self.drives.entry(id.clone()).or_insert_with(|| Known { name: String::new(), share: None, told: false, seen: now, size: f.size, off, kind: String::new(), looked: false });
            // The name stays when only the port or the lock changed; a new label is a new name.
            if k.name.is_empty() || c != Class::Locked && !get(&f.own, "ID_FS_LABEL").is_empty() { k.name = name(f); }
            (k.seen, k.size) = (now, f.size);
            k.kind = kind(f).into();
            // What it is can be told only with its content in view: locked or not opened yet says nothing new.
            if !f.at.is_empty() { k.looked = true; k.off = off; } else if off.is_some() { k.off = off; }
            let locked = c == Class::Locked;
            let shared = !locked && k.share.unwrap_or(k.off.is_none());
            let mut name = k.name.clone();
            let mut n = 2;
            while out.iter().any(|o| o.name.eq_ignore_ascii_case(&name)) { name = format!("{} {n}", k.name); n += 1; }
            let d = Drive { id, name, at: f.at.clone(), shared, locked, kind: kind(f), looked: k.looked, hurt: f.hurt, node: f.node.clone(), here: true, off: k.off, size: f.size, mounted: f.mounted };
            if shared && !k.told && k.share.is_none() && can_be_pulled(f) && !f.at.is_empty() { k.told = true; tell.push(d.clone()); }
            let _ = new;
            out.push(d);
        }
        self.drives.retain(|_, k| now.saturating_sub(k.seen) < REMEMBER || k.share.is_some());
        for (id, k) in &self.drives {
            if out.iter().any(|o| o.id == *id) || now.saturating_sub(k.seen) >= REMEMBER { continue; }
            out.push(Drive { id: id.clone(), name: k.name.clone(), at: String::new(), shared: k.share.unwrap_or(k.off.is_none()), locked: false, kind: k.kind(), looked: k.looked, hurt: false, node: String::new(), here: false, off: k.off, size: k.size, mounted: 0 });
        }
        (out, tell)
    }
    /// Whether anything is new that has to last. That a drive is still here is written down once an hour.
    pub fn differs(&self, was: &Book) -> bool {
        self.drives.len() != was.drives.len() || self.drives.iter().any(|(id, k)| was.drives.get(id).is_none_or(|w| k.seen.saturating_sub(w.seen) > 3600 || Known { seen: 0, ..k.clone() } != Known { seen: 0, ..w.clone() }))
    }
    /// The tick in Filer, the switch in Settings, "Don't Share" in the notification.
    pub fn set(&mut self, id: &str, share: bool) { if let Some(k) = self.drives.get_mut(id) { k.share = Some(share); k.told = true; } }
}

#[cfg(test)]
#[path = "drives_test.rs"]
mod tests;
