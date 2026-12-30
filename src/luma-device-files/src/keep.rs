// SPDX-License-Identifier: Apache-2.0
//! Nothing another device changes or deletes here is gone: the earlier file stays in a folder of its own on the same
//! disk, by rename or hard link, so it costs no copying. A log says who did what, and `undo` puts it back. A device
//! that changes very much very fast is let out: its person gives this computer's password again and goes on. This is what
//! ransomware looks like. Deleting alone doesn't count: what was deleted is kept anyway. In exchange for new files it does.
//!
//! Every step is written down before it is done, so a power cut leaves the file in its place or in the folder with its
//! name, never nowhere.
use crate::fault::point;
use crate::jail::{self, KEPT};
use crate::proto::{Attr, Kind};
use luma_hop_net::PeerKey;
use rustix::fs::{self as rfs, AtFlags, Mode, OFlags};
use rustix::io::Errno;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};
use std::ffi::{OsStr, OsString};
use std::io::{BufRead, Write};
use std::os::fd::OwnedFd;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// Earlier versions stay this long, and take no more than a tenth of their disk and 20 GB together, the oldest going
/// first. A file that was deleted in the last seven days has only this copy: it gives way last, and only on a full disk.
const DAYS: u64 = 86_400_000;
const KEPT_DAYS: u64 = 30 * DAYS;
const ONLY_DAYS: u64 = 7 * DAYS;
const KEPT_MOST: u64 = 20_000_000_000;

/// What a device made itself in the last hour is its own: an app's temporary files don't fill the folder.
const FRESH: Duration = Duration::from_secs(3600);

#[derive(Serialize, Deserialize, Debug, Clone, Default)]
pub struct Line { pub at: u64, pub device: String, pub what: String, pub path: Vec<u8>, pub id: String,
                  /// The name before.
                  #[serde(default, skip_serializing_if = "Option::is_none")] pub from: Option<Vec<u8>>,
                  /// Size and time of the file as the device left it: another one means somebody changed it since.
                  #[serde(default, skip_serializing_if = "Option::is_none")] pub is: Option<(u64, (i64, u32))> }

pub struct Keep {
    dir: OwnedFd,
    log: Mutex<std::fs::File>,
    fresh: Mutex<HashMap<(u64, u64), (PeerKey, Instant)>>,
    /// The empty file that held a name, and the file that has it now.
    became: Mutex<VecDeque<((u64, u64), (u64, u64))>>,
    /// When, and whether it was a deletion.
    recent: Mutex<HashMap<PeerKey, VecDeque<(Instant, bool)>>>,
    /// This many in a minute, then it is let out (`TOO_MANY`), and counted anew once it was. 0: never.
    brake: usize,
    stopped: Mutex<HashMap<PeerKey, ()>>,
}

/// Told which device changed too many files at once.
pub static TOO_MANY: std::sync::OnceLock<Box<dyn Fn(PeerKey) + Send + Sync>> = std::sync::OnceLock::new();

pub fn now() -> u64 { SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0) }

/// Names a kept file so that it can be put back even without the log: `ms-random.name`.
fn new_id(name: &[u8]) -> String {
    let mut s = format!("{:x}-{:04x}.", now(), rand::random::<u16>());
    for b in name {
        if s.len() > 240 { break; }
        if b.is_ascii_alphanumeric() || b"._-".contains(b) { s.push(*b as char) } else { s.push_str(&format!("%{b:02x}")) }
    }
    s
}
/// A move under way on a disk without hard links, one note for each path.
fn moved(path: &[u8]) -> String { format!("moved_{:016x}", crate::save::sum(path)) }
fn good_id(id: &str) -> bool { id.len() < 256 && !id.contains('/') && id.as_bytes().first().is_some_and(u8::is_ascii_hexdigit) }

/// A copy that shares the blocks where the disk can; false when it can't and nothing was made.
pub fn clone_to(from: &OwnedFd, dir: &OwnedFd, name: &str, mode: u16) -> Result<bool, Errno> {
    let to = rfs::openat(dir, name, OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::CLOEXEC, Mode::from_raw_mode(mode.into()))?;
    if rfs::ioctl_ficlone(&to, from).is_ok() { return Ok(true); }
    let _ = rfs::unlinkat(dir, name, AtFlags::empty());
    Ok(false)
}
fn copy_to(from: &OwnedFd, dir: &OwnedFd, name: &str, mode: u16) -> Result<(), Errno> {
    if clone_to(from, dir, name, mode)? { return Ok(()); }
    let to = rfs::openat(dir, name, OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::CLOEXEC, Mode::from_raw_mode(mode.into()))?;
    let r = std::io::copy(&mut std::fs::File::from(from.try_clone().map_err(|_| Errno::IO)?), &mut std::fs::File::from(to.try_clone().map_err(|_| Errno::IO)?));
    let r = r.map_err(|e| Errno::from_io_error(&e).unwrap_or(Errno::IO)).and_then(|_| rfs::fdatasync(&to));
    if r.is_err() { let _ = rfs::unlinkat(dir, name, AtFlags::empty()); }
    r
}

impl Keep {
    /// `p`: the folder it keeps things in.
    pub fn new(p: &Path, brake: usize) -> std::io::Result<Keep> {
        use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
        if !p.is_dir() { std::fs::DirBuilder::new().mode(0o700).recursive(true).create(p)?; }
        let log = std::fs::OpenOptions::new().create(true).append(true).mode(0o600).open(p.join("log.jsonl"))?;
        let mut k = Keep { dir: rfs::open(p, OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty())?, log: Mutex::new(log),
                  fresh: Default::default(), became: Default::default(), recent: Default::default(), brake, stopped: Default::default() };
        k.lost_lines(p)?;
        Ok(k)
    }

    /// Kept files the log doesn't know (the power went): back into the log by the name they carry.
    fn lost_lines(&mut self, p: &Path) -> std::io::Result<()> {
        let known: std::collections::HashSet<String> = lines(p)?.into_iter().map(|l| l.id).collect();
        for e in std::fs::read_dir(p)? {
            let Ok(id) = e?.file_name().into_string() else { continue };
            let Some((_, name)) = id.split_once('.').filter(|(a, _)| a.contains('-')) else { continue };
            if known.contains(&id) || !good_id(&id) { continue; }
            let (mut n, mut b) = (vec![], name.trim_end_matches(".undo").bytes());
            while let Some(c) = b.next() { n.push(if c == b'%' { let h = [b.next().unwrap_or(b'0'), b.next().unwrap_or(b'0')]; u8::from_str_radix(std::str::from_utf8(&h).unwrap_or("5f"), 16).unwrap_or(b'_') } else { c }); }
            log::warn!("kept file without a line in the log: {}", String::from_utf8_lossy(&n));
            self.line("", "found", &n, &id);
        }
        Ok(())
    }

    pub fn became(&self, hold: (u64, u64), file: (u64, u64)) { let mut b = self.became.lock().unwrap(); if b.len() > 1024 { b.pop_front(); } b.push_back((hold, file)); }
    pub fn now(&self, id: (u64, u64)) -> (u64, u64) { self.became.lock().unwrap().iter().rev().find(|(h, _)| *h == id).map_or(id, |(_, f)| *f) }
    pub fn made(&self, peer: PeerKey, id: (u64, u64)) {
        let mut f = self.fresh.lock().unwrap();
        if f.len() > 4096 { f.retain(|_, (_, t)| t.elapsed() < FRESH); }
        f.insert(id, (peer, Instant::now()));
    }

    fn brake(&self, peer: PeerKey, deletes: bool) -> Result<(), Errno> {
        if self.brake == 0 { return Ok(()); }
        if self.stopped.lock().unwrap().contains_key(&peer) { return Err(Errno::PERM); }
        let mut r = self.recent.lock().unwrap();
        let q = r.entry(peer).or_default();
        let minute = Duration::from_secs(60);
        while q.front().is_some_and(|(t, _)| t.elapsed() > minute) { q.pop_front(); }
        // A folder of photos that goes is one thing; a new file for each that goes is another. Each new one had two numbers,
        // the empty file's and its own.
        if deletes && q.iter().filter(|(_, d)| *d).count() >= self.fresh.lock().unwrap().values().filter(|(p, t)| *p == peer && t.elapsed() < minute).count() / 2 { return Ok(()); }
        if q.len() >= self.brake {
            self.stopped.lock().unwrap().insert(peer, ());
            log::warn!("{peer} changed {} files in a minute: it has to give the password again", q.len());
            if let Some(f) = TOO_MANY.get() { f(peer); }
            return Err(Errno::PERM);
        }
        q.push_back((Instant::now(), deletes));
        Ok(())
    }

    /// Its access was taken back: whoever is let in again begins anew.
    pub fn go_on(&self, peer: PeerKey) { self.recent.lock().unwrap().remove(&peer); self.stopped.lock().unwrap().remove(&peer); }

    fn line(&self, device: &str, what: &str, path: &[u8], id: &str) {
        self.write(&Line { at: now(), device: device.into(), what: what.into(), path: path.to_vec(), id: id.into(), ..Default::default() });
    }
    /// How a device left a file: "new", "is" for one that was there, "rename".
    pub fn left(&self, peer: PeerKey, what: &str, path: &[u8], from: Option<&[u8]>, a: &Attr) {
        self.write(&Line { at: now(), device: peer.to_hex(), what: what.into(), path: path.to_vec(), id: String::new(), from: from.map(<[u8]>::to_vec), is: (a.kind == Kind::File).then_some((a.size, a.mtime)) });
    }
    fn write(&self, l: &Line) {
        let mut l = serde_json::to_string(l).expect("plain data");
        l.push('\n');
        let _ = self.log.lock().unwrap().write_all(l.as_bytes());
    }

    /// Whether the state `a` is worth keeping before `peer` changes it; counts it.
    pub fn wants(&self, peer: PeerKey, a: &Attr) -> Result<bool, Errno> {
        if !self.worth(peer, a) { return Ok(false); }
        self.brake(peer, false)?;
        Ok(true)
    }
    fn worth(&self, peer: PeerKey, a: &Attr) -> bool {
        !(a.kind == Kind::Dir || a.size == 0 || self.fresh.lock().unwrap().get(&a.id()).is_some_and(|(p, t)| *p == peer && t.elapsed() < FRESH))
    }

    /// `name` goes away: it moves into the folder. False: nothing to keep, the caller deletes it.
    pub fn removed(&self, peer: PeerKey, dir: &OwnedFd, name: &OsStr, path: &[u8]) -> Result<bool, Errno> {
        let a = jail::stat_at(dir, name)?;
        if self.stopped.lock().unwrap().contains_key(&peer) { return Err(Errno::PERM); }
        if !self.worth(peer, &a) { return Ok(false); }
        self.brake(peer, true)?;
        let id = new_id(name.as_bytes());
        self.line(&peer.to_hex(), "remove", path, &id);
        point("remove: written down");
        match rfs::renameat(dir, name, &self.dir, id.as_str()) {
            Err(Errno::XDEV) => { // another Btrfs subvolume
                copy_to(&rfs::openat(dir, name, OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC, Mode::empty())?, &self.dir, &id, a.mode)?;
                Ok(false)
            }
            r => { r?; jail::settle(&self.dir, OsStr::new(&id)); Ok(true) }
        }
    }

    /// Something else is about to take the place of `name`. True: the name is free already (a disk without hard links);
    /// `restore` puts it back when that something never came.
    pub fn replaced(&self, peer: PeerKey, dir: &OwnedFd, name: &OsStr, path: &[u8]) -> Result<bool, Errno> {
        let a = match jail::stat_at(dir, name) { Err(Errno::NOENT) => return Ok(false), r => r? };
        if !self.wants(peer, &a)? { return Ok(false); }
        let id = new_id(name.as_bytes());
        self.line(&peer.to_hex(), "replace", path, &id);
        point("replace: written down");
        match rfs::linkat(dir, name, &self.dir, id.as_str(), AtFlags::empty()) {
            Err(Errno::XDEV | Errno::MLINK) => copy_to(&rfs::openat(dir, name, OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC, Mode::empty())?, &self.dir, &id, a.mode).map(|_| false),
            // No hard links (FAT, exFAT): the old one leaves its place before the new one takes it. Written down first, on
            // the disk, so that a power cut in between leaves nobody without the file.
            Err(Errno::PERM | Errno::OPNOTSUPP | Errno::NOSYS) => {
                let t = rfs::openat(&self.dir, moved(path), OFlags::WRONLY | OFlags::CREATE | OFlags::TRUNC | OFlags::CLOEXEC, Mode::from_raw_mode(0o600))?;
                let l = Line { at: now(), device: String::new(), what: "replace".into(), path: path.to_vec(), id: id.clone(), ..Default::default() };
                std::fs::File::from(t.try_clone().map_err(|_| Errno::IO)?).write_all(&serde_json::to_vec(&l).expect("plain data")).map_err(|e| Errno::from_io_error(&e).unwrap_or(Errno::IO))?;
                rfs::fsync(&t)?;
                rfs::fsync(&self.dir)?;
                point("replace: move written down");
                rfs::renameat(dir, name, &self.dir, id.as_str())?;
                jail::settle(&self.dir, OsStr::new(&id));
                Ok(true)
            }
            r => r.map(|_| false),
        }
    }

    /// The new file is in the place that `replaced` made free.
    pub fn moved_on(&self, path: &[u8]) { let _ = rfs::unlinkat(&self.dir, moved(path), AtFlags::empty()); }
    /// The power went between the two: the old file goes back, unless the new one is there.
    pub fn put_back_moved(&self, jail: &jail::Jail) {
        let Ok(d) = rfs::Dir::read_from(&self.dir) else { return };
        let notes: Vec<String> = d.filter_map(|e| e.ok()?.file_name().to_str().ok().filter(|n| n.starts_with("moved_")).map(str::to_owned)).collect();
        for n in notes {
            let f = rfs::openat(&self.dir, n.as_str(), OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC, Mode::empty());
            if let Some(l) = f.ok().and_then(|f| serde_json::from_reader::<_, Line>(std::fs::File::from(f)).ok()) {
                if let (Ok((dir, name)), true) = (jail.split(&l.path), good_id(&l.id)) {
                    // Empty: the new one had taken its place, but not on the disk (`settle`).
                    let (new, old) = (jail::stat_at(&dir, name).ok(), jail::stat_at(&self.dir, OsStr::new(&l.id)).ok());
                    if new.is_some_and(|a| a.size == 0) && old.is_some_and(|a| a.size > 0) { let _ = rfs::unlinkat(&dir, name, AtFlags::empty()); }
                    if matches!(jail::stat_at(&dir, name), Err(Errno::NOENT)) && rfs::renameat_with(&self.dir, l.id.as_str(), &dir, name, rfs::RenameFlags::NOREPLACE).is_ok() { jail::settle(&dir, name); let _ = rfs::fsync(&dir); log::info!("a file whose place was free is back"); }
                }
            }
            let _ = rfs::unlinkat(&self.dir, n.as_str(), AtFlags::empty());
        }
    }

    /// What `Undo` (save.rs) saved becomes the earlier version.
    pub fn edited(&self, peer: PeerKey, saves: &OwnedFd, undo: &str, whole: bool, name: &OsStr, path: &[u8]) -> Result<(), Errno> {
        let id = format!("{}{}", new_id(name.as_bytes()), if whole { "" } else { ".undo" });
        self.line(&peer.to_hex(), "edit", path, &id);
        rfs::renameat(saves, undo, &self.dir, id.as_str()).inspect(|_| jail::settle(&self.dir, OsStr::new(&id)))
    }

    /// The newest earlier version of `path` goes back to its place, if that is empty.
    pub fn restore(&self, root: &Path, dir: &OwnedFd, name: &OsStr, path: &[u8]) -> bool {
        let Ok(all) = lines(&root.join(KEPT)) else { return false };
        let Some(l) = all.iter().rev().find(|l| l.path == path && l.what == "replace" && good_id(&l.id)) else { return false };
        rfs::renameat_with(&self.dir, l.id.as_str(), dir, name, rfs::RenameFlags::NOREPLACE).is_ok()
    }

    /// Frees at least `need` bytes, the oldest versions first, what was just deleted last. False: there was nothing left to free.
    pub fn make_room(&self, root: &Path, need: u64) -> bool {
        let (p, mut all) = (root.join(KEPT), 0);
        let n = self.free(&p, false, |_, len, freed| { let go = freed < need; if go { all += len; } go });
        n + if all < need { self.free(&p, true, |_, _, freed| freed + all < need) } else { 0 } > 0
    }
    /// Takes away what is too old or too much, and the log's lines about it.
    pub fn tidy(&self, root: &Path) {
        let p = root.join(KEPT);
        let (most, short) = rfs::statvfs(&p).map_or((KEPT_MOST, 0), |s| limits(s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize));
        let (mut all, now) = (size(&p), now());
        let mut n = self.free(&p, false, |l, len, freed| { let go = now.saturating_sub(l.at) > KEPT_DAYS || all > most || freed < short; if go { all = all.saturating_sub(len); } go });
        // Somebody deletes to make room, too: a full disk doesn't stay full for a week. Not at once, only when it is needed.
        let last = rfs::statvfs(&p).map_or(0, |s| full(s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize));
        if last > 0 { n += self.free(&p, true, |_, _, freed| freed < last); }
        if n > 0 { log::info!("{n} earlier versions were old or too much: gone"); }
        self.shorten_log(&p, now);
    }
    /// The oldest first, as long as `go` says so. How many went. `all`: also what was deleted in the last days.
    fn free(&self, p: &Path, all: bool, mut go: impl FnMut(&Line, u64, u64) -> bool) -> usize {
        let (mut freed, mut n, now) = (0, 0, now());
        for l in lines(p).unwrap_or_default().iter().filter(|l| good_id(&l.id)) {
            if !all && l.what == "remove" && now.saturating_sub(l.at) < ONLY_DAYS { continue; }
            let f = p.join(&l.id);
            let Ok(m) = f.symlink_metadata() else { continue };
            if !go(l, room_of(&m), freed) { break; }
            if std::fs::remove_file(&f).is_ok() { n += 1; freed += room_of(&m); }
        }
        n
    }
    /// Lines older than the oldest version say nothing any more.
    fn shorten_log(&self, p: &Path, now: u64) {
        let mut log = self.log.lock().unwrap();
        let all = lines(p).unwrap_or_default();
        let old = |l: &Line| now.saturating_sub(l.at) > KEPT_DAYS && (l.id.is_empty() || p.join(&l.id).symlink_metadata().is_err());
        if all.iter().filter(|l| old(l)).count() < 1000 { return; } // not worth writing it anew
        let new = p.join("log.new");
        let r = (|| {
            use std::os::unix::fs::OpenOptionsExt;
            let mut f = std::io::BufWriter::new(std::fs::OpenOptions::new().create(true).truncate(true).write(true).mode(0o600).open(&new)?);
            for l in all.iter().filter(|l| !old(l)) { serde_json::to_writer(&mut f, l)?; f.write_all(b"\n")?; }
            f.into_inner().map_err(|e| e.into_error())?.sync_all()?;
            std::fs::rename(&new, p.join("log.jsonl"))?;
            std::fs::OpenOptions::new().append(true).open(p.join("log.jsonl"))
        })();
        match r { Ok(f) => *log = f, Err(e) => log::warn!("the log stays as long as it is: {e}") }
    }
}

/// For a disk of this size with so much free: how much the versions may take, and how much they have to give back now.
/// The last twentieth, or 5 GB, belongs to the person here: their own programs can't ask the versions to go.
fn limits(size: u64, free: u64) -> (u64, u64) { ((size / 10).min(KEPT_MOST), (size / 20).min(5_000_000_000).saturating_sub(free)) }

/// How much is missing until a disk isn't full: a hundredth, or 1 GB.
fn full(size: u64, free: u64) -> u64 { (size / 100).min(1_000_000_000).saturating_sub(free) }

/// What a file really takes: one that shares its blocks or has holes counts as what the disk says.
fn room_of(m: &std::fs::Metadata) -> u64 { use std::os::unix::fs::MetadataExt; m.blocks() * 512 }
fn versions(kept: &Path) -> impl Iterator<Item = std::fs::DirEntry> { std::fs::read_dir(kept).into_iter().flatten().flatten().filter(|e| e.file_name().to_str().is_some_and(|n| good_id(n) && n.contains('-'))) }
/// All earlier versions on this disk together.
pub fn size(kept: &Path) -> u64 { versions(kept).filter_map(|e| e.metadata().ok()).filter(|m| m.is_file()).map(|m| room_of(&m)).sum() }
/// The person here wants the room back: all of them go, also those of deleted files.
pub fn clear(kept: &Path) -> std::io::Result<()> { for e in versions(kept) { if e.file_type()?.is_file() { std::fs::remove_file(e.path())?; } } Ok(()) }

fn lines(kept: &Path) -> std::io::Result<Vec<Line>> {
    let f = match std::fs::File::open(kept.join("log.jsonl")) { Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(vec![]), r => r? };
    Ok(std::io::BufReader::new(f).split(b'\n').map_while(|l| l.ok()).filter_map(|l| serde_json::from_slice(&l).ok()).collect())
}

/// What `undo` did: files back, new ones put away, and those left alone because somebody changed them afterwards.
#[derive(Default, Debug, Serialize)]
pub struct Undone { pub back: usize, pub away: usize, pub left: Vec<String> }

/// Everything `device` (or any) changed since `since` (ms) goes back, the newest first: earlier versions to their place,
/// new names to the old ones, files it made into the kept folder. What somebody else changed after it stays as it is. What
/// is taken away here is kept as well, so this can be undone too. `look`: only say what would happen.
pub fn undo(root: &Path, since: u64, device: Option<&str>, look: bool) -> std::io::Result<Undone> {
    let kept = root.join(KEPT);
    let jail = jail::Jail::new(root)?;
    let all = lines(&kept)?;
    let mine = |l: &Line| l.at >= since && !l.device.is_empty() && device.is_none_or(|d| l.device == d);
    // How the device left each file; and those that have been through here already.
    let mut is: HashMap<&[u8], (u64, (i64, u32))> = HashMap::new();
    for l in all.iter().filter(|l| mine(l)) { if let Some(s) = l.is { is.insert(&l.path, s); } }
    let mut there: HashMap<&[u8], Option<Attr>> = HashMap::new(); // as it will be, also when only looking
    let (mut out, mut ours, mut log) = (Undone::default(), std::collections::HashSet::<&[u8]>::new(), std::fs::OpenOptions::new().append(true).open(kept.join("log.jsonl"))?);
    let full = |p: &[u8]| root.join(OsString::from_vec(p.to_vec()));
    let keep_too = |p: &[u8], log: &mut std::fs::File| -> std::io::Result<()> {
        let id = new_id(p.rsplit(|b| *b == b'/').next().unwrap_or(b""));
        let mut l = serde_json::to_vec(&Line { at: now(), device: String::new(), what: "undone".into(), path: p.to_vec(), id: id.clone(), ..Default::default() })?;
        l.push(b'\n');
        log.write_all(&l)?;
        std::fs::rename(full(p), kept.join(id))
    };
    for l in all.iter().rev().filter(|l| mine(l)) {
        if l.path.split(|b| *b == b'/').any(|p| !jail::good_name(p)) { continue; }
        let now = there.get(&l.path[..]).copied().unwrap_or_else(|| jail.stat(&l.path).ok());
        // Unknown (an older log) counts as untouched only for a file that isn't there.
        let touched = !ours.contains(&l.path[..]) && now.is_some_and(|a| a.kind == Kind::File && is.get(&l.path[..]).is_none_or(|s| *s != (a.size, a.mtime)));
        let leave = |out: &mut Undone| { let p = String::from_utf8_lossy(&l.path).into_owned(); if !out.left.contains(&p) { out.left.push(p); } };
        match (l.what.as_str(), &l.from) {
            ("rename", Some(from)) => {
                if now.is_none() || there.get(&from[..]).copied().unwrap_or_else(|| jail.stat(from).ok()).is_some() || from.split(|b| *b == b'/').any(|p| !jail::good_name(p)) { continue; }
                if touched { leave(&mut out); continue; }
                if !look { if let Some(p) = full(from).parent() { std::fs::create_dir_all(p)?; } std::fs::rename(full(&l.path), full(from))?; }
                if let Some(s) = is.get(&l.path[..]).copied() { is.insert(from, s); }
                ours.insert(from); ours.remove(&l.path[..]);
                there.insert(from, now); there.insert(&l.path, None);
            }
            ("new", _) if now.is_some() => { if touched { leave(&mut out); } else { if !look { keep_too(&l.path, &mut log)?; } there.insert(&l.path, None); out.away += 1; } }
            ("replace" | "edit" | "remove", _) if good_id(&l.id) && kept.join(&l.id).exists() => {
                if touched { leave(&mut out); continue; }
                let (from, to) = (kept.join(&l.id), full(&l.path));
                if !look {
                    if let Some(p) = to.parent() { std::fs::create_dir_all(p)?; }
                    if l.id.ends_with(".undo") {
                        let f = std::fs::OpenOptions::new().read(true).write(true).open(&to)?;
                        crate::save::apply_undo(&std::fs::File::open(&from)?, &f)?;
                        std::fs::remove_file(from)?;
                    } else { if now.is_some() { keep_too(&l.path, &mut log)?; } std::fs::rename(from, &to)?; }
                }
                if ours.insert(&l.path) { out.back += 1; }
                there.insert(&l.path, std::fs::symlink_metadata(if look { kept.join(&l.id) } else { full(&l.path) }).ok().and(Some(Attr { kind: Kind::File, mode: 0, size: 0, blocks: 0, mtime: (0, 0), dev: 0, ino: 0 })));
            }
            _ => {}
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn limits() {
        let root = std::env::temp_dir().join(format!("keep-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let p = root.join(KEPT);
        let k = Keep::new(&p, 0).unwrap();
        let put = |days: u64, what: &str, n: usize| { let id = new_id(format!("{what}-{days}").as_bytes()); std::fs::write(p.join(&id), vec![1; n]).unwrap(); k.write(&Line { at: now() - days * DAYS, device: "a".into(), what: what.into(), path: b"x".to_vec(), id: id.clone(), ..Default::default() }); p.join(id) };
        let (old, gone_long, older, kept) = (put(31, "replace", 8192), put(40, "remove", 8192), put(20, "edit", 8192), put(3, "remove", 8192));
        k.tidy(&root);
        assert_eq!([&old, &gone_long, &older, &kept].map(|f| f.exists()), [false, false, true, true]);
        assert_eq!(size(&p), 16384);
        assert!(k.make_room(&root, 1) && !older.exists() && kept.exists(), "the oldest gives way");
        let newer = put(1, "replace", 8192);
        assert!(k.make_room(&root, 1) && !newer.exists() && kept.exists(), "what was just deleted goes last");
        assert!(k.make_room(&root, 1) && !kept.exists() && !k.make_room(&root, 1), "but it goes: the disk is full");
        for _ in 0..1000 { k.write(&Line { at: now() - 50 * DAYS, what: "is".into(), path: b"y".to_vec(), ..Default::default() }); }
        k.tidy(&root);
        assert_eq!(lines(&p).unwrap().iter().filter(|l| l.what == "is").count(), 0);
        k.write(&Line { at: now(), what: "is".into(), ..Default::default() });
        assert_eq!(lines(&p).unwrap().iter().filter(|l| l.what == "is").count(), 1, "written into the new log");
        let gb = 1_000_000_000;
        assert_eq!([(1000 * gb, 400 * gb), (1000 * gb, 2 * gb), (100 * gb, 50 * gb), (10 * gb, 0)].map(|(s, f)| super::limits(s, f)), [(20 * gb, 0), (20 * gb, 3 * gb), (10 * gb, 0), (gb, gb / 2)]);
        assert_eq!([(1000 * gb, 2 * gb), (1000 * gb, 0), (10 * gb, 0)].map(|(s, f)| super::full(s, f)), [0, gb, gb / 10]);
        clear(&p).unwrap();
        assert!(size(&p) == 0 && p.join("log.jsonl").exists());
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// A whole folder of photos deleted at once is no reason to stop anybody; that many overwritten are, until the person
    /// has given the password again.
    #[test]
    fn too_many() {
        let root = std::env::temp_dir().join(format!("many-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let (k, me) = (Keep::new(&root.join(KEPT), 5).unwrap(), PeerKey([1; 32]));
        let dir = rfs::open(&root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
        for i in 0..30 { std::fs::write(root.join(format!("{i}.jpg")), "photo").unwrap(); }
        for i in 0..20 { let n = format!("{i}.jpg"); assert!(k.removed(me, &dir, OsStr::new(&n), n.as_bytes()).unwrap(), "{n}"); }
        let change = |i: usize| { let n = format!("{i}.jpg"); k.replaced(me, &dir, OsStr::new(&n), n.as_bytes()) };
        for i in 20..25 { assert!(change(i).is_ok()); }
        assert!(change(25) == Err(Errno::PERM) && change(26) == Err(Errno::PERM));
        k.go_on(me);
        for i in 0..12 { k.made(me, (1, i)); }
        let gone = (0..9).map(|i| { std::fs::write(root.join(format!("d{i}")), "photo").unwrap(); k.removed(me, &dir, OsStr::new(&format!("d{i}")), b"d").is_ok() }).filter(|ok| *ok).count();
        assert_eq!(gone, 5, "a new file for each that goes: that is counted");
        k.go_on(me);
        k.fresh.lock().unwrap().clear();
        for i in 25..30 { assert!(change(i).is_ok(), "let in again: counted anew"); }
        std::fs::remove_dir_all(&root).unwrap();
    }
}
