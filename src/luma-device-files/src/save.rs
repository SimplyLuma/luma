// SPDX-License-Identifier: Apache-2.0
//! A save on the device that has the file. Whatever happens in the middle, the file is the old version whole or the new
//! version whole:
//! - A whole save writes into a part in this service's own folder on the same disk; the part takes the name in one step.
//! - An edit in place first puts away what it is about to overwrite (`Undo`), and goes back when it isn't finished.
//! What is under way is written down in `<id>.save` beside the part, so it goes on, or is cleaned up, after a restart.
use crate::fault::point;
use crate::jail::{self, Jail, KEPT};
use crate::keep::{self, Keep};
use crate::proto::*;
use luma_hop_net::PeerKey;
use rustix::fs::{self as rfs, AtFlags, Mode, OFlags, RenameFlags, Timespec, Timestamps};
use rustix::io::Errno;
use serde::{Deserialize, Serialize};
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io::{self, Read, Seek, Write};
use std::os::fd::OwnedFd;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::FileExt;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// A part waits this long for a device that went to sleep in the middle.
pub const PART_WAITS: Duration = Duration::from_secs(24 * 3600);
/// The empty file that holds a new name, and an edit in place, wait only as long as an app does there.
pub const HOLD_WAITS: Duration = Duration::from_secs(660);
pub const EDIT_WAITS: Duration = Duration::from_secs(130);

const RD: OFlags = OFlags::RDONLY.union(OFlags::NOFOLLOW).union(OFlags::CLOEXEC);
const RW: OFlags = OFlags::RDWR.union(OFlags::NOFOLLOW).union(OFlags::CLOEXEC);

/// One disk's share: the folder that is served, and what this service keeps on the same disk.
pub struct Volume {
    pub name: String,
    pub jail: Jail,
    pub root: PathBuf,
    pub keep: Keep,
    saves: OwnedFd,
    /// Something changed since the disk was last told to write everything down.
    dirty: AtomicBool,
    /// Pulled out: nothing more is asked of it. What was under way goes on when it is plugged in again.
    pub away: AtomicBool,
    /// Said once when that happens: whoever waits with a file of it open lets go.
    pub left: tokio::sync::Notify,
    dev: u64,
    tidied: std::sync::Mutex<Option<Instant>>,
}

/// `<id>.save`
#[derive(Serialize, Deserialize, Clone, Debug)]
struct Note {
    peer: [u8; 32], run: u64, id: u64, path: Path, base: Option<Attr>,
    /// (dev, ino) of the empty file that holds the name.
    hold: Option<(u64, u64)>,
    part: Option<(u64, u64)>,
    /// The part lies beside the file, not in `saves`: another Btrfs subvolume.
    beside: bool,
    safe: u64,
    /// How long the file was at `safe`.
    len: u64,
    /// `safe` when this edit in place began: no checkpoint since if they are the same.
    from: u64,
    /// An edit in place that is complete: it is the file now as soon as its way back is gone.
    done: bool,
    /// Its way back becomes an earlier version.
    keep: bool,
    /// The time the app wants the finished edit to have.
    time: Option<(i64, u32)>,
    /// When this edit in place began.
    began: i128,
}

pub struct Save {
    pub peer: PeerKey,
    pub run: u64,
    pub id: u64,
    pub vol: Arc<Volume>,
    pub path: Path,
    dir: OwnedFd,
    pub file: Arc<File>,
    part: bool,
    beside: bool,
    base: Option<Attr>,
    hold: Option<(u64, u64)>,
    undo: Option<Undo>,
    pub applied: u64,
    pub safe: Arc<AtomicU64>,
    pub err: Option<i32>,
    last: Attr,
    fin: Option<(Attr, Option<Vec<u8>>)>,
    time: Option<(i64, u32)>,
    /// Deleted by the device that writes it: it never gets its name back.
    pub gone: bool,
    /// Found finished after a restart.
    found: bool,
    pub unsynced: u64,
    pub streams: Arc<AtomicU32>,
    /// How far the note on the disk is: a checkpoint that comes in late must not take it back.
    noted: Arc<std::sync::Mutex<u64>>,
    pub seen: Instant,
}

fn eno(e: Errno) -> i32 { e.raw_os_error() }
/// So long after its own last word a write of this service's may still be under way.
const MOMENT: i128 = 3_000_000_000;
fn ns((s, n): (i64, u32)) -> i128 { s as i128 * 1_000_000_000 + n as i128 }
fn clock() -> i128 { std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as i128) }
fn io_errno(e: io::Error) -> Errno { Errno::from_io_error(&e).unwrap_or(Errno::IO) }
fn time(f: &File, (s, ns): (i64, u32)) -> Result<(), Errno> {
    rfs::futimens(f, &Timestamps { last_access: Timespec { tv_sec: 0, tv_nsec: rfs::UTIME_OMIT as _ }, last_modification: Timespec { tv_sec: s, tv_nsec: ns.min(999_999_999) as _ } })
}

/// Where a drive that can only be read has what other drives keep on themselves. Nothing is ever put there.
pub static SPARE: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();

/// Told the name of a drive that needs a repair.
pub static HURT: std::sync::OnceLock<Box<dyn Fn(&str) + Send + Sync>> = std::sync::OnceLock::new();
pub static DIRTY: tokio::sync::Notify = tokio::sync::Notify::const_new();

impl Volume {
    pub fn new(root: &std::path::Path, name: String, brake: usize) -> io::Result<Volume> {
        use std::os::unix::fs::DirBuilderExt;
        let root = root.canonicalize()?;
        let mut jail = Jail::new(&root)?;
        jail.home = name.is_empty();
        let mut kept = root.join(KEPT);
        // A FAT that was pulled out while it was written to needs a repair, and that may take what was safely on it from one
        // file for another (seen: a save's own notes). exFAT doesn't do this. Until there is an answer to that nothing is
        // written to a FAT for another device.
        let fat = jail.old_format() && !(cfg!(feature = "faults") && std::env::var_os("LUMA_FILES_FAT").is_some());
        let first = if fat { Err(io::Error::from_raw_os_error(libc::EROFS)) } else { Keep::new(&kept, brake) };
        let keep = match (first, SPARE.get()) {
            // A card with its lock on, a Windows disk that wasn't shut down, a disk where this person may only look.
            (Err(e), Some(s)) if matches!(e.raw_os_error(), Some(libc::EROFS | libc::EACCES | libc::EPERM)) => { jail.fixed = true; kept = s.clone(); Keep::new(&kept, brake)? }
            (k, _) => k?,
        };
        let s = kept.join("saves");
        if !s.is_dir() {
            std::fs::DirBuilder::new().mode(0o700).create(&s)?;
            // FAT keeps a folder that nobody can read when the power goes just after. Elsewhere this would only take long.
            if jail.loose { rfs::syncfs(std::fs::File::open(&s)?)?; }
        }
        let dev = jail.stat(b"").map_err(io::Error::from)?.dev;
        Ok(Volume { name, away: false.into(), left: Default::default(), dev, jail, keep, saves: rfs::open(&s, OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty())?, root, dirty: false.into(), tidied: Default::default() })
    }
    /// Whether an error means that the disk is no longer there. Btrfs has made-up device numbers: there the list says it.
    pub fn gone(&self) -> bool {
        let (a, b) = (rfs::major(self.dev), rfs::minor(self.dev));
        // Asked past what is remembered: a dead XFS says EIO, ext4 and FAT close it for writing.
        let dead = self.jail.dir(b"").is_ok_and(|d| matches!(rfs::fstatvfs(&d).map(|_| ()), Err(Errno::IO)) || matches!(rfs::statx(&d, "", rfs::AtFlags::EMPTY_PATH | rfs::AtFlags::STATX_FORCE_SYNC, rfs::StatxFlags::INO), Err(Errno::IO)));
        if dead || a != 0 && !jail::made_up(self.dev) && !std::path::Path::new(&format!("/sys/dev/block/{a}:{b}")).exists() || self.hurt() { self.away.store(true, Ordering::Relaxed); }
        self.away.load(Ordering::Relaxed)
    }
    /// Whether `p` is still this disk: pulled out and plugged in again in between, it may have the same name, place and number.
    pub fn is_at(&self, p: &std::path::Path) -> bool {
        let id = |r: rustix::io::Result<rfs::Statx>| r.ok().map(|s| s.stx_mnt_id);
        !self.away.load(Ordering::Relaxed) && self.jail.dir(b"").is_ok_and(|d| {
            let ours = id(rfs::statx(d, "", AtFlags::EMPTY_PATH, rfs::StatxFlags::MNT_ID));
            ours.is_some() && ours == id(rfs::statx(rfs::CWD, p, AtFlags::empty(), rfs::StatxFlags::MNT_ID))
        })
    }
    /// The system lets nobody write to it any more: it found the disk's own tables damaged, as FAT's are after the power
    /// went. The service has it repaired; until then it counts as not plugged in, so who saves waits.
    fn hurt(&self) -> bool {
        let now = !self.jail.fixed && self.jail.dir(b"").is_ok_and(|d| rfs::fstatvfs(d).is_ok_and(|s| s.f_flag.contains(rfs::StatVfsMountFlags::RDONLY)));
        if now { self.shut(); }
        now
    }
    fn shut(&self) {
        if self.away.swap(true, Ordering::Relaxed) { return; }
        log::error!("{}: the system has closed it for writing: it needs a repair", self.name);
        if let Some(f) = HURT.get() { f(&self.name); }
    }
    /// The errors come first, the news that it was pulled out a moment later.
    pub fn gone_soon(&self) -> bool { (0..20).any(|_| self.gone() || { std::thread::sleep(Duration::from_millis(100)); false }) }
    /// Whether `e` only says that the disk was pulled out. A FAT that is gone says of every file that there is none.
    pub fn pulled(&self, e: Errno) -> bool {
        match e { // Closed for writing without saying so in its flags, as ext4 does since Linux 6.15.
            Errno::ROFS if !self.jail.fixed => self.gone_soon() || { self.shut(); true },
            Errno::IO | Errno::ROFS | Errno::NODEV | Errno::NXIO => self.gone_soon(), Errno::NOENT => self.jail.loose && !self.name.is_empty() && self.gone(), _ => false }
    }
    fn room<T>(&self, need: u64, f: impl Fn() -> Result<T, Errno>) -> Result<T, Errno> {
        match f() {
            // Earlier versions give way before anybody's own file has no room.
            Err(Errno::NOSPC | Errno::DQUOT) if self.keep.make_room(&self.root, need.max(64 << 20)) => f(),
            r => r,
        }
    }
    /// An empty file with this name, only if there is none.
    pub fn create(&self, d: &OwnedFd, n: &OsStr, mode: u16) -> Result<(), Errno> {
        self.touch();
        self.room(4096, || rfs::openat(d, n, OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC, Mode::from_raw_mode((mode & 0o777).into()))).map(|_| ())
    }
    /// FAT has no "either the old one or the new one" when a file takes the name of another: pulled out in that moment it
    /// has neither, or the old one again. There a save has two notes and writes them in turn, so the last whole one is
    /// always there; a number at the end says which one that is.
    fn last_note(&self, id: u64) -> Option<(Note, u64, usize)> {
        (0..2).filter_map(|slot| {
            let mut b = vec![];
            File::from(rfs::openat(&self.saves, note_name(id, slot).as_str(), RD, Mode::empty()).ok()?).read_to_end(&mut b).ok()?;
            let len = u32::from_le_bytes(*b.first_chunk::<4>()?) as usize;
            let (rest, s) = b.get(..len.checked_add(20)?)?.split_last_chunk::<8>()?;
            if sum(rest) != u64::from_le_bytes(*s) { return None; }
            let (rest, turn) = rest.split_last_chunk::<8>()?;
            Some((decode::<Note>(rest.get(4..)?).ok()?, u64::from_le_bytes(*turn), slot))
        }).max_by_key(|(_, turn, _)| *turn)
    }
    fn note_in_turn(&self, n: &Note, sync: bool) -> Result<(), Errno> {
        let (turn, slot) = self.last_note(n.id).map_or((0, 0), |(_, turn, slot)| (turn + 1, 1 - slot));
        let mut b = encode(n);
        b.extend(turn.to_le_bytes());
        b.extend(sum(&b).to_le_bytes());
        // Always written over the same clusters: none is given back that another file could take, which a FAT that was
        // pulled out would then have in both, and a repair takes it from one of them.
        b.resize(b.len().next_multiple_of(4096), 0);
        self.room(4096, || {
            let mut f = File::from(rfs::openat(&self.saves, note_name(n.id, slot).as_str(), OFlags::WRONLY | OFlags::CREATE | OFlags::CLOEXEC, Mode::from_raw_mode(0o600))?);
            f.write_all(&b).map_err(io_errno)?;
            if sync { rfs::fsync(&f)?; rfs::fsync(&self.saves)?; }
            Ok(())
        })
    }
    /// The save is over. Of two notes the older one goes first, and for good, or it would speak again after a restart.
    fn no_note(&self, id: u64) {
        if self.jail.old_format() {
            let last = self.last_note(id).map_or(0, |(_, _, slot)| slot);
            if rfs::unlinkat(&self.saves, note_name(id, 1 - last).as_str(), AtFlags::empty()).is_ok() { let _ = rfs::fsync(&self.saves); }
            self.rm(&note_name(id, last));
        } else { self.rm(&note_name(id, 0)); }
    }
    fn note(&self, n: &Note, sync: bool) -> Result<(), Errno> {
        if self.jail.old_format() { return self.note_in_turn(n, sync); }
        let (name, new) = (note_name(n.id, 0), format!("{:016x}.new", n.id));
        let r = self.room(4096, || {
            let mut f = File::from(rfs::openat(&self.saves, new.as_str(), OFlags::WRONLY | OFlags::CREATE | OFlags::TRUNC | OFlags::CLOEXEC, Mode::from_raw_mode(0o600))?);
            f.write_all(&encode(n)).map_err(io_errno)?;
            if sync { rfs::fdatasync(&f)?; }
            rfs::renameat(&self.saves, new.as_str(), &self.saves, name.as_str())?;
            if sync { rfs::fsync(&self.saves)?; } // the name too: without it an unfinished edit has no way back
            Ok(())
        });
        if r.is_err() { self.rm(&new); }
        r
    }
    fn rm(&self, name: &str) { let _ = rfs::unlinkat(&self.saves, name, AtFlags::empty()); }
    /// Earlier versions have limits (keep.rs). Looked at when the disk comes and after it was used, once an hour at most.
    pub fn tidy(&self) {
        let mut at = self.tidied.lock().unwrap();
        if self.jail.fixed || self.away.load(Ordering::Relaxed) || at.is_some_and(|at| at.elapsed() < Duration::from_secs(3600)) { return; }
        *at = Some(Instant::now());
        self.keep.tidy(&self.root);
    }
    /// Something was changed that isn't on the disk yet.
    pub fn touch(&self) { if !self.dirty.swap(true, Ordering::Relaxed) { DIRTY.notify_one(); } }
    pub fn sync(&self) { if self.dirty.swap(false, Ordering::Relaxed) { let _ = rfs::syncfs(&self.saves); } }

    /// The file as it is now, whole and on the disk. It may be further than the checkpoint: what is sent again fits all the same.
    fn checkpoint_of(&self, id: u64, f: &File) -> Result<(), Errno> {
        let new = format!("{id:016x}.at-new");
        self.rm(&new);
        if !self.room(0, || keep::clone_to(&f.try_clone().map_err(io_errno)?.into(), &self.saves, &new, 0o600))? { return Err(Errno::OPNOTSUPP); }
        rfs::fsync(rfs::openat(&self.saves, new.as_str(), RD, Mode::empty())?)?;
        rfs::renameat(&self.saves, new.as_str(), &self.saves, at_name(id).as_str())?;
        rfs::fsync(&self.saves)
    }
    fn note_on(&self, noted: &std::sync::Mutex<u64>, n: &Note, sync: bool) -> Result<(), Errno> {
        let mut at = noted.lock().unwrap();
        if n.safe < *at { return Ok(()); }
        self.note(n, sync)?;
        Ok(*at = n.safe)
    }

    /// What an earlier run of this service left behind: saves that can go on, the rest cleaned up.
    pub fn recover(self: &Arc<Self>) -> Vec<Save> {
        let (mut out, mut keep) = (vec![], vec![]);
        self.keep.put_back_moved(&self.jail);
        let Ok(d) = rfs::Dir::read_from(&self.saves) else { return out };
        let names: Vec<String> = d.filter_map(|e| e.ok()?.file_name().to_str().ok().map(str::to_owned)).filter(|n| !n.starts_with('.')).collect();
        let ids: std::collections::BTreeSet<u64> = names.iter().filter_map(|n| n.split_once('.').filter(|(_, e)| *e == "save" || self.jail.old_format() && *e == "save2").and_then(|(id, _)| u64::from_str_radix(id, 16).ok())).collect();
        for number in ids {
            let (n, id) = (&note_name(number, 0), &format!("{number:016x}"));
            let note = if self.jail.old_format() { self.last_note(number).map(|(note, ..)| note) } else { rfs::openat(&self.saves, n.as_str(), RD, Mode::empty()).ok().and_then(|f| { let mut b = vec![]; File::from(f).read_to_end(&mut b).ok()?; decode::<Note>(b.get(4..)?).ok() }) };
            match note.ok_or(Errno::INVAL).and_then(|note| Save::again(self, note)) {
                // Another length for a file, in one go (server.rs, `Set`): nobody goes on with it, it is asked for anew. It goes
                // back before anybody uses the file, or it would do so later, over what was written since.
                Ok(mut s) if s.run == 0 => { s.drop_all(); if self.last_note(number).is_some() || jail::stat_at(&self.saves, OsStr::new(n)).is_ok() { keep.push(id.to_string()); } }
                Ok(s) => out.push(s),
                Err(e) if !matches!(e, Errno::CANCELED | Errno::NOENT | Errno::INVAL | Errno::ISDIR | Errno::LOOP | Errno::NOTDIR) => { log::error!("a save from before stays as it is for now: {e}"); keep.push(id.to_string()); }
                Err(e) => { log::info!("a save from before can't go on ({e}): cleaned up"); self.no_note(number); self.rm(&format!("{id}.part")); }
            }
        }
        for n in &names {
            let id = n.split('.').next().unwrap_or("");
            // Written down only in part when the power went.
            if n.ends_with("new") { self.rm(n); continue; }
            if !out.iter().any(|s: &Save| format!("{:016x}", s.id) == id) && !keep.iter().any(|k| k == id) { self.rm(n); }
        }
        self.sync();
        out
    }
}

/// How an edit in place goes back.
struct Undo { /// When its own time was last written down for good (`writing`).
              told: Option<Instant>, /// When the edit began and was last written to; nanoseconds, by this computer's clock.
              began: i128, last: i128, /// Somebody else wrote to the file in between.
              mixed: bool, from: u64, /// Becomes an earlier version when the edit is complete.
              keep: bool, name: String, whole: bool, size: u64, base: Attr, log: File, have: Vec<(u64, u64)> }

#[derive(Serialize, Deserialize)]
struct UndoHead { path: Path, attr: Attr }
#[derive(Serialize, Deserialize)]
struct UndoPiece { off: u64, len: u32, sum: u64 }

fn note_name(id: u64, slot: usize) -> String { format!("{id:016x}.save{}", ["", "2"][slot]) }
pub fn sum(b: &[u8]) -> u64 { b.iter().fold(0xcbf2_9ce4_8422_2325, |h, c| (h ^ *c as u64).wrapping_mul(0x100_0000_01b3)) }
fn frame<T: serde::de::DeserializeOwned>(f: &mut impl Read) -> Option<T> {
    let mut n = [0; 4];
    f.read_exact(&mut n).ok()?;
    let n = u32::from_le_bytes(n) as usize;
    if n > MAX_FRAME { return None; }
    let mut b = vec![0; n];
    f.read_exact(&mut b).ok()?;
    decode(&b).ok()
}

/// Writes the earlier pieces of `undo` back into `f`. A last piece that isn't whole was never overwritten.
pub fn apply_undo(undo: &File, f: &File) -> io::Result<()> { apply_undo_with(undo, f, || Ok(())) }
fn apply_undo_with(undo: &File, f: &File, mut before: impl FnMut() -> io::Result<()>) -> io::Result<()> {
    let mut r = io::BufReader::with_capacity(1 << 20, undo);
    let Some(h) = frame::<UndoHead>(&mut r) else { return Ok(()) };
    while let Some(p) = frame::<UndoPiece>(&mut r) {
        let mut b = vec![0; (p.len as usize).min(CHUNK)];
        if r.read_exact(&mut b).is_err() || sum(&b) != p.sum { break; }
        before()?;
        f.write_all_at(&b, p.off)?;
    }
    f.set_len(h.attr.size)?;
    f.sync_data()?;
    let _ = time(f, h.attr.mtime);
    Ok(())
}

impl Undo {
    fn new(v: &Volume, id: u64, file: &File, path: &Path) -> Result<Undo, Errno> {
        let a = jail::stat_fd(file)?;
        let from = file.try_clone().map_err(io_errno)?.into();
        let name = format!("{id:016x}.old");
        if a.size > 0 && keep::clone_to(&from, &v.saves, &name, a.mode).unwrap_or(false) {
            let log = File::from(rfs::openat(&v.saves, name.as_str(), RD, Mode::empty())?);
            rfs::fsync(&log)?; // its name with the note
            return Ok(Undo { told: None, began: clock(), last: clock(), mixed: false, from: 0, keep: false, name, whole: true, size: a.size, base: a, log, have: vec![] });
        }
        let name = format!("{id:016x}.undo");
        let mut log = File::from(rfs::openat(&v.saves, name.as_str(), OFlags::RDWR | OFlags::CREATE | OFlags::TRUNC | OFlags::CLOEXEC, Mode::from_raw_mode(0o600))?);
        log.write_all(&encode(&UndoHead { path: path.clone(), attr: a })).map_err(io_errno)?;
        rfs::fsync(&log)?;
        rfs::fsync(&v.saves)?;
        Ok(Undo { told: None, began: clock(), last: clock(), mixed: false, from: 0, keep: false, name, whole: false, size: a.size, base: a, log, have: vec![] })
    }
    /// The way back of an edit that a restart interrupted: it goes on, and what was put away stays the state before it.
    fn again(v: &Volume, id: u64, file: &File, base: Option<Attr>, keep: bool, from: u64, began: i128) -> Result<Option<Undo>, Errno> {
        let open = |n: &str, f| match rfs::openat(&v.saves, n, f, Mode::empty()) { Ok(f) => Ok(Some(File::from(f))), Err(Errno::NOENT) => Ok(None), Err(e) => Err(e) };
        let base = match base { Some(b) => b, None => jail::stat_fd(file)? };
        let name = format!("{id:016x}.old");
        if let Some(log) = open(&name, RD)? { let last = ns(jail::stat_fd(&log)?.mtime); let size = jail::stat_fd(&log)?.size; return Ok(Some(Undo { told: None, began, last, mixed: false, from, keep, name, whole: true, size, base, log, have: vec![] })); }
        let name = format!("{id:016x}.undo");
        let Some(log) = open(&name, OFlags::RDWR | OFlags::CLOEXEC)? else { return Ok(None) };
        let a = jail::stat_fd(&log)?;
        let last = ns(a.mtime);
        let mut r = io::BufReader::with_capacity(1 << 20, &log);
        let Some(h) = frame::<UndoHead>(&mut r) else { return Ok(None) }; // not one byte was changed before this was written down
        let mut u = Undo { told: None, began, last, mixed: false, from, keep, name, whole: false, size: h.attr.size, base: h.attr, log: log.try_clone().map_err(io_errno)?, have: vec![] };
        let mut end = r.stream_position().map_err(io_errno)?;
        while let Some(p) = frame::<UndoPiece>(&mut r) {
            let mut b = vec![0; (p.len as usize).min(CHUNK)];
            if r.read_exact(&mut b).is_err() || sum(&b) != p.sum { break; }
            u.put(p.off, p.off + b.len() as u64);
            end = r.stream_position().map_err(io_errno)?;
        }
        if a.size > end { rfs::ftruncate(&log, end)?; time(&log, a.mtime)?; } // the next piece follows the last whole one
        Ok(Some(u))
    }
    fn put(&mut self, a: u64, b: u64) {
        self.have.push((a, b));
        self.have.sort_unstable();
        self.have.dedup_by(|n, p| if p.1 == n.0 { p.1 = n.1; true } else { false });
    }
    /// Puts away what lies between `a` and `b` before it is overwritten or cut off, each byte once.
    fn before(&mut self, v: &Volume, f: &File, a: u64, b: u64) -> Result<(), Errno> {
        if self.whole { return Ok(()); }
        let (mut at, b) = (a, b.min(self.size));
        let mut wrote = false;
        while at < b {
            if let Some((_, e)) = self.have.iter().find(|(s, e)| *s <= at && at < *e) { at = *e; continue; }
            let to = self.have.iter().map(|(s, _)| *s).filter(|s| *s > at).min().unwrap_or(b).min(b).min(at + CHUNK as u64);
            let mut d = vec![0; (to - at) as usize];
            f.read_exact_at(&mut d, at).map_err(io_errno)?;
            let mut out = encode(&UndoPiece { off: at, len: d.len() as u32, sum: sum(&d) });
            out.extend(d);
            let pos = self.log.metadata().map_err(io_errno)?.len();
            v.room(out.len() as u64, || self.log.write_all_at(&out, pos).map_err(io_errno))?;
            self.put(at, to);
            at = to;
            wrote = true;
        }
        if wrote { rfs::fdatasync(&self.log)?; }
        Ok(())
    }
    /// Before each write to the file: this save's own file gets the time of now. The time of the file here follows it by
    /// less than a moment, unless somebody else changes that file afterwards (`theirs`). The two lie on one disk, so it holds
    /// also after a power cut, and on another computer with another clock.
    fn writing(&mut self, f: &File) -> Result<(), Errno> {
        let now = jail::stat_fd(f)?.mtime;
        if now != self.base.mtime && ns(now) > self.last + MOMENT { self.mixed = true; }
        self.last = clock();
        time(&self.log, ((self.last / 1_000_000_000) as i64, (self.last % 1_000_000_000) as u32))?;
        // Not every disk writes down the one before the other by itself.
        if self.told.is_none_or(|t| t.elapsed() > Duration::from_secs(1)) { rfs::fsync(&self.log)?; self.told = Some(Instant::now()); }
        Ok(())
    }
    /// Whether the file at `name` isn't, or not only, what this save made of it: another one took its place, or somebody
    /// wrote to it. Then it stays as it is.
    fn theirs(&self, v: &Volume, dir: &OwnedFd, name: &OsStr) -> Result<bool, Errno> {
        let now = match jail::stat_at(dir, name) { Err(Errno::NOENT) if !v.pulled(Errno::NOENT) => return Ok(true), r => r? };
        // The number alone: a drive gets another one of its own at each plugging in.
        Ok(self.mixed || now.kind != Kind::File || now.ino != self.base.ino || now.mtime != self.base.mtime && !(self.began - MOMENT..=self.last + MOMENT).contains(&ns(now.mtime)))
    }
    /// Somebody changed the file since: nothing is written over that. What was put away becomes an earlier version.
    fn stays(&self, v: &Volume, peer: PeerKey, name: &OsStr, path: &Path) -> Result<(), Errno> {
        self.old_time();
        v.keep.edited(peer, &v.saves, &self.name, self.whole, name, path)?;
        log::warn!("an unfinished edit doesn't go back: the file was changed here since; what was before is kept");
        Ok(())
    }
    /// It goes to the earlier versions with the time the file had then.
    fn old_time(&self) { if self.whole { let _ = time(&self.log, self.base.mtime); } }
    fn back(&mut self, f: &File) -> io::Result<()> {
        self.writing(f)?;
        if self.whole {
            rfs::ioctl_ficlone(f, &self.log)?;
            f.set_len(self.size)?;
            f.sync_data()?;
            return Ok(time(f, self.base.mtime)?);
        }
        let log = File::open(format!("/proc/self/fd/{}", std::os::fd::AsRawFd::as_raw_fd(&self.log)))?;
        apply_undo_with(&log, f, || Ok(self.writing(f)?))
    }
}

impl Save {
    fn part_name(&self) -> OsString { part_name(self.id, self.beside) }
    fn part_dir(&self) -> &OwnedFd { if self.beside { &self.dir } else { &self.vol.saves } }
    fn name(&self) -> OsString { OsString::from_vec(self.path.rsplit(|b| *b == b'/').next().unwrap_or(b"").to_vec()) }
    fn note(&self) -> Result<Note, Errno> {
        let a = jail::stat_fd(&*self.file)?;
        Ok(Note { peer: self.peer.0, len: a.size, from: self.undo.as_ref().map_or(0, |u| u.from), run: self.run, id: self.id, path: self.path.clone(), base: self.base, hold: self.hold,
                  part: if self.part { Some(a.id()) } else { None }, beside: self.beside, safe: self.safe.load(Ordering::Relaxed), done: false, time: self.time, began: self.undo.as_ref().map_or(0, |u| u.began), keep: self.undo.as_ref().is_some_and(|u| u.keep) })
    }

    /// `hold`: `path` is an empty file made for this save.
    #[allow(clippy::too_many_arguments)]
    pub fn begin(vol: &Arc<Volume>, peer: PeerKey, run: u64, id: u64, path: &Path, whole: bool, base: Option<Attr>, hold: Option<Attr>, from: u64) -> Result<Save, Errno> {
        let (dir, name) = vol.jail.split_to_change(path)?;
        let now = match jail::stat_at(&dir, name) { Ok(a) => Some(a), Err(Errno::NOENT) if whole => None, Err(e) => return Err(e) };
        if now.is_some_and(|a| a.kind != Kind::File) { return Err(Errno::ISDIR); }
        if from > 0 && (whole || now.zip(base).is_none_or(|(a, b)| !a.same(&b))) { return Err(Errno::STALE); }
        let base = hold.or(base).or(now);
        let mode = base.map_or(0o600, |b| b.mode);
        let (file, beside) = if whole {
            let make = |beside: bool| { let n = part_name(id, beside); let d = if beside { &dir } else { &vol.saves };
                let _ = rfs::unlinkat(d, &n, AtFlags::empty());
                rfs::openat(d, &n, OFlags::RDWR | OFlags::CREATE | OFlags::EXCL | OFlags::CLOEXEC, Mode::from_raw_mode(0o600)) };
            let mut beside = false;
            let mut fd = vol.room(4096, || make(false))?;
            if jail::stat_fd(&fd)?.dev != jail::stat_fd(&dir)?.dev { let _ = rfs::unlinkat(&vol.saves, &part_name(id, false), AtFlags::empty()); beside = true; fd = make(true)?; }
            rfs::fchmod(&fd, Mode::from_raw_mode(mode.into())).or_else(|e| if e == Errno::PERM { Ok(()) } else { Err(e) })?; // FAT has none
            (fd, beside)
        } else { (rfs::openat(&dir, name, RW, Mode::empty())?, false) };
        let file = Arc::new(File::from(file));
        let last = match now { Some(a) => a, None => jail::stat_fd(&*file)? };
        let s = Save { peer, run, id, vol: vol.clone(), path: path.clone(), dir, file, part: whole, beside, base, hold: hold.map(|h| h.id()), undo: None, applied: from, safe: Arc::new(from.into()),
                       err: None, last, fin: None, time: None, gone: false, found: false, unsynced: 0, streams: Default::default(), noted: Default::default(), seen: Instant::now() };
        if whole { if let Err(e) = s.note().and_then(|n| vol.note_on(&s.noted, &n, false)) { let _ = rfs::unlinkat(s.part_dir(), &s.part_name(), AtFlags::empty()); return Err(e); } }
        point("save: begun");
        Ok(s)
    }

    /// Goes on with what `<id>.save` says.
    fn again(vol: &Arc<Volume>, n: Note) -> Result<Save, Errno> {
        let peer = PeerKey(n.peer);
        log::debug!("save {:x}: from before, safe up to {} since {}, done {}{}", n.id, n.safe, n.from, n.done, crate::fault::now());
        let (dir, name) = vol.jail.split(&n.path)?;
        let (mut finished, mut undo) = (None, None);
        if n.part.is_none() {
            let f = Arc::new(File::from(rfs::openat(&dir, name, RW, Mode::empty())?));
            if n.done { // written down after the new content was on the disk
                vol.rm(&at_name(n.id));
                if let Some(u) = Undo::again(vol, n.id, &f, n.base, n.keep, n.from, n.began)? {
                    if let (Some(t), false) = (n.time, u.theirs(vol, &dir, name)?) { time(&f, t)?; }
                    u.old_time();
                }
                for (u, whole) in [("old", true), ("undo", false)] { let u = format!("{:016x}.{u}", n.id); if jail::stat_at(&vol.saves, OsStr::new(&u)).is_ok() { let _ = vol.keep.edited(peer, &vol.saves, &u, whole, name, &n.path); } }
                finished = Some((jail::stat_fd(&*f)?, f));
            } else {
                // An edit in place goes on from its last checkpoint, or its beginning: everything since is sent again. A
                // disk that writes elsewhere (Btrfs) may have lost bytes beside those that were changed, so the file is
                // first made what it was then. One that writes in place has either version of each block, and writing
                // the same again is enough. The edit goes back (`let_go`) when nobody comes to finish it.
                undo = Undo::again(vol, n.id, &f, n.base, n.keep, n.from, n.began)?;
                if let Some(u) = &mut undo {
                    if u.theirs(vol, &dir, name)? { u.stays(vol, peer, name, &n.path)?; return Err(Errno::CANCELED); }
                    u.writing(&f)?;
                    if n.safe == n.from { u.back(&f).map_err(io_errno)?; }
                    else if u.whole { rfs::ioctl_ficlone(&*f, rfs::openat(&vol.saves, at_name(n.id).as_str(), RD, Mode::empty())?)?; }
                }
                shorten(&f, n.len)?;
                finished = Some((jail::stat_fd(&*f)?, f));
            }
        }
        let mut s = Save { peer, run: n.run, id: n.id, vol: vol.clone(), path: n.path.clone(), file: Arc::new(File::open("/dev/null").map_err(io_errno)?), dir, part: true, beside: n.beside, base: n.base, hold: n.hold, undo: None,
                           applied: n.safe, safe: Arc::new(n.safe.into()), err: None, last: n.base.unwrap_or(Attr { kind: Kind::File, mode: 0o600, size: 0, blocks: 0, mtime: (0, 0), dev: 0, ino: 0 }),
                           fin: None, time: None, gone: false, found: false, unsynced: 0, streams: Default::default(), noted: Default::default(), seen: Instant::now() };
        if let Some((a, f)) = finished {
            (s.file, s.part, s.last) = (f, false, a);
            if n.done { (s.fin, s.found) = (Some((a, None)), true); } else { s.undo = undo; }
            return Ok(s);
        }
        match rfs::openat(s.part_dir(), &s.part_name(), RW, Mode::empty()) {
            Ok(fd) => {
                s.file = Arc::new(File::from(fd));
                shorten(&s.file, n.len)?;
                // On a disk without hard links the old version may have left its place already.
                if n.base.is_some() && matches!(jail::stat_at(&s.dir, name), Err(Errno::NOENT)) && vol.keep.restore(&vol.root, &s.dir, name, &n.path) { log::info!("an earlier version is back in its place"); }
                Ok(s)
            }
            Err(Errno::NOENT) => { // it has taken its name: finished, only the answer is missing
                let part = n.part.unwrap();
                let hit = |name: &OsStr| jail::stat_at(&s.dir, name).ok().filter(|a| a.id() == part);
                let (a, k) = if let Some(a) = hit(name) { (a, None) }
                    else { (1..100).map(|i| other_name(name.as_bytes(), i)).find_map(|o| Some((hit(OsStr::from_bytes(&o))?, Some(o)))).ok_or(Errno::NOENT)? };
                if let Some(k) = &k { s.path.truncate(s.path.len() - name.len()); s.path.extend(k); }
                s.file = Arc::new(File::from(rfs::openat(&s.dir, &s.name(), RW, Mode::empty())?));
                (s.part, s.last, s.fin, s.found) = (false, a, Some((a, k)), true);
                Ok(s)
            }
            Err(e) => Err(e),
        }
    }

    /// The first unanswered `Finish` of a save that was found finished.
    pub fn resumed(&mut self, fin: Option<u64>) { if std::mem::take(&mut self.found) { if let Some(f) = fin { self.applied = self.applied.max(f); self.safe.fetch_max(f, Ordering::Relaxed); } } }
    pub fn done(&self) -> Rsp {
        let (attr, kept_as) = match &self.fin { Some((a, k)) => (Some(*a), k.clone()), None => (None, None) };
        Rsp::Done { seq: self.applied, safe: self.safe.load(Ordering::Relaxed), attr, kept_as }
    }

    pub fn apply(&mut self, op: Op, data: &[u8]) -> Rsp {
        self.seen = Instant::now();
        if op.seq <= self.applied { return self.done(); }
        if op.seq != self.applied + 1 { return Rsp::Err(libc::EPROTO); }
        if let Some(e) = self.err { return Rsp::Err(e); }
        let r = match op.what {
            What::Data { off, .. } => self.data(off, data),
            What::Size(n) => self.size(n),
            What::Mode(m) => rfs::fchmod(&*self.file, Mode::from_raw_mode((m & 0o777).into())).or_else(|e| if e == Errno::PERM { Ok(()) } else { Err(e) }),
            What::Time(t) => { self.time = Some(t); Ok(()) }
            What::Finish { sync } => self.finish(sync),
        };
        match r {
            Ok(()) => { self.applied = op.seq; if matches!(op.what, What::Finish { .. }) { self.safe.store(op.seq, Ordering::Relaxed); } self.done() }
            // Nothing half stays, and the room it took is free again.
            Err(e) if self.vol.pulled(e) => { self.err = Some(libc::ENODEV); let _ = e; Rsp::Err(libc::ENODEV) }
            Err(e) => { self.err = Some(eno(e)); self.drop_all(); Rsp::Err(eno(e)) }
        }
    }

    /// The first change of an edit in place.
    fn editing(&mut self) -> Result<(), Errno> {
        self.fin = None;
        self.time = None;
        self.vol.touch();
        if self.part || self.undo.is_some() || self.gone { return Ok(()); }
        self.base = Some(jail::stat_fd(&*self.file)?);
        let v = self.vol.clone();
        // Asked before the first byte changes: a device that was stopped (keep.rs) gets no further here either.
        let keep = v.keep.wants(self.peer, &self.base.unwrap())?;
        let mut u = v.room(0, || Undo::new(&v, self.id, &self.file, &self.path)).inspect_err(|_| v.rm(&format!("{:016x}.undo", self.id)))?;
        (u.keep, u.from) = (keep, self.safe.load(Ordering::Relaxed));
        self.undo = Some(u);
        point("edit: undo made");
        self.vol.note_on(&self.noted, &self.note()?, true)
    }
    fn data(&mut self, off: u64, data: &[u8]) -> Result<(), Errno> {
        self.editing()?;
        if let Some(u) = &mut self.undo { u.before(&self.vol, &self.file, off, off + data.len() as u64)?; u.writing(&self.file)?; }
        point("data: before");
        self.vol.room(data.len() as u64, || self.file.write_all_at(data, off).map_err(io_errno))?;
        self.unsynced += data.len() as u64;
        point("data: written");
        Ok(())
    }
    fn size(&mut self, n: u64) -> Result<(), Errno> {
        self.editing()?;
        if let Some(u) = &mut self.undo { u.before(&self.vol, &self.file, n, u64::MAX)?; u.writing(&self.file)?; }
        rfs::ftruncate(&*self.file, n)?;
        point("size");
        Ok(())
    }

    /// The new content takes the file's place in one step. When somebody else changed the file since this save began
    /// nobody loses: the save gets a name of its own.
    fn finish(&mut self, sync: bool) -> Result<(), Errno> {
        if let (Some(t), true) = (self.time, self.undo.is_none()) { time(&self.file, t)?; }
        if self.gone { return Ok(self.fin = Some((jail::stat_fd(&*self.file)?, None))); }
        let v = self.vol.clone();
        if !self.part {
            if self.undo.is_some() {
                rfs::fdatasync(&*self.file)?;
                point("edit: on disk");
                let mut n = self.note()?;
                (n.safe, n.done) = (self.applied + 1, true);
                // A full disk must not end here: going back needs room too, and what a shorter file gave free may be
                // taken. Without this note only an answer lost at a restart stays an open question.
                if let Err(e) = v.note_on(&self.noted, &n, true) { if !matches!(e, Errno::NOSPC | Errno::DQUOT) { return Err(e); } }
                // Not before: until then the time says whose the last write was.
                if let Some(t) = self.time { time(&self.file, t)?; }
                point("edit: time");
                let u = self.undo.take().unwrap();
                u.old_time();
                if u.keep { v.keep.edited(self.peer, &v.saves, &u.name, u.whole, &self.name(), &self.path)?; } else { v.rm(&u.name); }
                v.rm(&at_name(self.id));
                point("edit: kept");
            }
            // On FAT the time isn't on the disk yet, and after a replug it would look as if somebody else had changed it.
            if v.jail.loose { rfs::fsync(&*self.file)?; }
            self.last = jail::stat_fd(&*self.file)?;
            v.keep.made(self.peer, self.last.id());
            v.keep.left(self.peer, "is", &self.path, None, &self.last);
            if self.fin.is_none() { self.fin = Some((self.last, None)); }
            return Ok(());
        }
        v.room(0, || rfs::fdatasync(&*self.file))?;
        self.unsynced = 0;
        point("whole: part on disk");
        let name = self.name();
        let now = match jail::stat_at(&self.dir, &name) { Ok(a) => Some(a), Err(Errno::NOENT) => None, Err(e) => return Err(e) }; // a dead disk isn't an empty place
        let same = match (&now, &self.base) { (Some(a), Some(b)) => a.same(b) || self.hold == Some(a.id()) && a.size == 0, (None, _) => true, _ => false };
        let (from, part) = (self.part_dir(), self.part_name());
        let mut kept_as = None;
        if same {
            let free = now.is_none() || v.keep.replaced(self.peer, &self.dir, &name, &self.path)?;
            point("whole: old one kept");
            let r = v.room(0, || if free { rfs::renameat_with(from, &part, &self.dir, &name, RenameFlags::NOREPLACE).or_else(|e| if e == Errno::INVAL { rfs::renameat(from, &part, &self.dir, &name) } else { Err(e) }) }
                                 else { rfs::renameat(from, &part, &self.dir, &name) });
            if let Err(e) = r { if free { v.keep.restore(&v.root, &self.dir, &name, &self.path); } return Err(e); }
            if free { if v.jail.loose { rfs::fsync(&*self.file)?; } rfs::fsync(&self.dir)?; v.keep.moved_on(&self.path); }
        } else if now.is_some_and(|a| a.kind == Kind::File && a.size == jail::stat_fd(&*self.file).map_or(0, |p| p.size)) && self.already(&name) {
            // The very same content: this save, finished before a power cut that lost only its note, or an equal copy.
            let _ = rfs::unlinkat(from, &part, AtFlags::empty());
            self.file = Arc::new(File::from(rfs::openat(&self.dir, &name, RW, Mode::empty())?));
        } else {
            for n in 1..1000 {
                let other = other_name(name.as_bytes(), n);
                match rfs::renameat_with(from, &part, &self.dir, OsStr::from_bytes(&other), RenameFlags::NOREPLACE) {
                    Ok(()) => { kept_as = Some(other); break; }
                    Err(Errno::EXIST) => continue,
                    Err(e) => return Err(e),
                }
            }
            let Some(o) = &kept_as else { return Err(Errno::EXIST) };
            self.path.truncate(self.path.len() - name.len());
            self.path.extend(o);
        }
        self.part = false;
        let hold = self.hold.take();
        point("whole: in its place");
        // "Saved" is said once it survives a power cut, also to an app that didn't ask.
        let _ = sync;
        if jail::loose(self.last.dev) || v.jail.loose { rfs::fsync(&*self.file)?; }
        rfs::fsync(&self.dir)?;
        v.touch();
        self.last = jail::stat_fd(&*self.file)?;
        v.keep.made(self.peer, self.last.id());
        v.keep.left(self.peer, if hold.is_some() || kept_as.is_some() || self.base.is_none() { "new" } else { "is" }, &self.path, None, &self.last);
        if let Some(h) = hold { v.keep.became(h, self.last.id()); }
        self.fin = Some((self.last, kept_as));
        Ok(())
    }

    /// Whether the file in the place has this save's bytes.
    fn already(&self, name: &OsStr) -> bool {
        let Ok(f) = rfs::openat(&self.dir, name, RD, Mode::empty()).map(File::from) else { return false };
        let (mut a, mut b, mut at) = (vec![0; CHUNK], vec![0; CHUNK], 0);
        loop {
            let Ok(n) = self.file.read_at(&mut a, at) else { return false };
            if n == 0 { return f.read_at(&mut b, at).is_ok_and(|n| n == 0); }
            if f.read_exact_at(&mut b[..n], at).is_err() || a[..n] != b[..n] { return false; }
            at += n as u64;
        }
    }

    /// Everything written so far is on the disk, and written down as such. Runs beside the save.
    pub fn checkpoint(&mut self) -> Option<impl FnOnce() -> bool + Send + 'static> {
        self.unsynced = 0;
        let (v, f, safe, noted, seq, mut n) = (self.vol.clone(), self.file.clone(), self.safe.clone(), self.noted.clone(), self.applied, self.note().ok()?);
        n.safe = seq;
        let cloned = self.undo.as_ref().is_some_and(|u| u.whole);
        Some(move || {
            if rfs::fdatasync(&*f).is_err() { return false; }
            if cloned && v.checkpoint_of(n.id, &f).inspect_err(|e| log::warn!("a checkpoint: {e}")).is_err() { return false; }
            // Told to the other side only when a restart goes on from here: it forgets everything before.
            if v.note_on(&noted, &n, true).is_err() { return false; }
            point("checkpoint");
            safe.fetch_max(seq, Ordering::Relaxed);
            log::debug!("save {:x}: safe up to {seq}{}", n.id, crate::fault::now());
            true
        })
    }

    /// What was written so far goes. Its room is free at once, also while the app keeps the file open.
    fn no_part(&mut self) {
        if !std::mem::take(&mut self.part) { return; }
        let _ = rfs::ftruncate(&self.file, 0);
        let _ = rfs::unlinkat(self.part_dir(), &self.part_name(), AtFlags::empty());
    }
    pub fn deleted(&mut self) { self.gone = true; self.no_part(); self.vol.no_note(self.id); }

    /// Nobody waits for it any more: the empty name goes, an edit in place goes back.
    pub fn let_go(&mut self) {
        if let Some(h) = self.hold.take() {
            let name = self.name();
            if jail::stat_at(&self.dir, &name).is_ok_and(|a| a.id() == h && a.size == 0) { let _ = rfs::unlinkat(&self.dir, &name, AtFlags::empty()); }
            if self.part { self.base = None; if let Ok(n) = self.note() { let _ = self.vol.note_on(&self.noted, &n, false); } }
        }
        if let Some(mut u) = self.undo.take() {
            let name = self.name();
            let r = u.theirs(&self.vol, &self.dir, &name).map_err(io::Error::from).and_then(|theirs| if theirs { Ok(u.stays(&self.vol, self.peer, &name, &self.path)?) } else { u.back(&self.file).inspect(|_| { log::info!("an unfinished edit went back to the version before"); self.vol.rm(&u.name) }) });
            match r {
                Ok(()) => { self.vol.rm(&at_name(self.id)); self.vol.no_note(self.id); }
                Err(e) => log::error!("an unfinished edit can't go back now ({e}): at the next start"),
            }
            self.err.get_or_insert(libc::ESTALE);
        }
        self.vol.touch();
    }
    /// The save ends here, finished or not.
    pub fn drop_all(&mut self) {
        let stuck = self.undo.is_some();
        self.let_go();
        self.no_part();
        if !stuck { self.vol.rm(&at_name(self.id)); self.vol.no_note(self.id); }
    }
    pub fn waiting(&self) -> bool { self.part }
    pub fn holds(&self) -> bool { self.hold.is_some() }
    pub fn edits(&self) -> bool { self.undo.is_some() }
}

/// An edit's last checkpoint, on disks that share blocks.
fn at_name(id: u64) -> String { format!("{id:016x}.at") }
/// What came after the last checkpoint is sent again. After a power cut FAT may count a file longer than the room it has
/// for it, and the first write into that part would make the whole disk read-only.
fn shorten(f: &File, len: u64) -> Result<(), Errno> { if jail::stat_fd(f)?.size > len { rfs::ftruncate(f, len)?; } Ok(()) }

fn part_name(id: u64, beside: bool) -> OsString { if beside { format!("{}{id:016x}", std::str::from_utf8(jail::PRIVATE).unwrap()).into() } else { format!("{id:016x}.part").into() } }

fn other_name(name: &[u8], n: usize) -> Vec<u8> {
    let (stem, ext) = match name.iter().rposition(|b| *b == b'.').filter(|i| *i > 0) { Some(i) => name.split_at(i), None => (name, &b""[..]) };
    let extra = if n == 1 { " (from another device)".to_string() } else { format!(" (from another device {n})") };
    [stem, extra.as_bytes(), ext].concat()
}

#[cfg(test)]
#[path = "save_test.rs"]
mod tests;
