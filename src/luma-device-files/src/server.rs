// SPDX-License-Identifier: Apache-2.0
//! The device that has the files.
use crate::grants::{Door, Grants};
use crate::jail;
use crate::fault::point;
use crate::save::*;
use crate::proto::*;
use bytes::Bytes;
use luma_hop_net::quinn::{RecvStream, SendStream};
use luma_hop_net::{Conn, Node, PeerKey};
use rustix::fs::{self as rfs, AtFlags, Mode, OFlags, RenameFlags, Timespec, Timestamps};
use rustix::io::Errno;
use std::collections::{HashMap, VecDeque};
use std::ffi::OsStr;
use std::fs::File;
use std::io;
use std::os::fd::{AsFd, AsRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::FileExt;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const OPEN_FILES: usize = 256;
const ANSWERS: usize = 4096;
/// So much may lie between two moments at which a big save is known to be on the disk.
const CHECKPOINT: u64 = 16 << 20;

/// Who may use the files right now; asked for every request, so taking a device back ends it at once.
pub type Allowed = Arc<dyn Fn(&PeerKey) -> bool + Send + Sync>;

/// This computer's password: right or not. luma-hop-auth in the service (op=check), a fixed one in tests.
pub type Check = Arc<dyn Fn(&PeerKey, &[u8]) -> io::Result<crate::auth::Answer> + Send + Sync>;

pub struct Server {
    /// The first time a device needs the password. None: whoever is in the account gets in (tests).
    grants: Option<(Arc<Grants>, Check)>,
    /// The disks. With one that has no name its folder is the device's folder; otherwise each is a folder there.
    vols: std::sync::RwLock<Vec<Arc<Volume>>>,
    name: String,
    allowed: Allowed,
    /// Files being read, so that one replaced meanwhile is read to its end as on a local disk.
    files: Mutex<VecDeque<((u64, u64), Arc<File>)>>,
    answers: Mutex<VecDeque<((PeerKey, u64), Rsp)>>,
    saves: Mutex<HashMap<(PeerKey, u64), Arc<tokio::sync::Mutex<Save>>>>,
    runs: Mutex<HashMap<PeerKey, u64>>,
    /// Names of disks that were here.
    known: Mutex<std::collections::HashSet<String>>,
    /// What is said about them, also about those that aren't plugged in.
    about: Mutex<Vec<DriveInfo>>,
    /// A drive came or went: who looks at files here is told.
    plugged: tokio::sync::watch::Sender<()>,
    /// Who may come has changed: whoever is connected is looked at again.
    who: tokio::sync::watch::Sender<()>,
    /// There is a save that may have to be cleaned up.
    work: tokio::sync::Notify,
    /// Who asked for something last, and when.
    using: Mutex<HashMap<PeerKey, Instant>>,
    /// Told when a device begins to use files here and when it has been quiet for a minute.
    pub says: std::sync::OnceLock<Box<dyn Fn(&PeerKey, bool) + Send + Sync>>,
}
const QUIET: Duration = Duration::from_secs(60);
const TIDY: Duration = Duration::from_secs(120);

type Watch = Arc<Mutex<Option<(OwnedFd, HashMap<i32, Path>)>>>;

fn eno(e: Errno) -> i32 { e.raw_os_error() }
async fn block<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> T { tokio::task::spawn_blocking(f).await.expect("no panics") }

impl Server {
    pub fn new(name: String, allowed: Allowed, grants: Option<(Arc<Grants>, Check)>) -> Arc<Server> {
        Arc::new(Server { grants, vols: Default::default(), name, allowed, files: Default::default(), answers: Default::default(), saves: Default::default(), runs: Default::default(), known: Default::default(), about: Default::default(), plugged: Default::default(), who: Default::default(), work: Default::default(), using: Default::default(), says: Default::default() })
    }
    fn door(&self, peer: &PeerKey) -> Door { self.grants.as_ref().map_or(Door::Open, |(g, _)| g.door(&peer.to_hex())) }
    /// In the account, and let in. Asked at every request.
    fn open_for(&self, peer: &PeerKey) -> bool { (self.allowed)(peer) && self.door(peer) == Door::Open }
    fn password(&self, peer: &PeerKey, password: &[u8]) -> io::Result<Door> {
        let Some((g, check)) = &self.grants else { return Ok(Door::Open) };
        let id = peer.to_hex();
        // Only when it is needed: nobody gets to guess behind an open door.
        if password.len() > 1024 || g.door(&id) != Door::Password { return Ok(g.door(&id)); }
        let round = g.round(&id);
        use crate::auth::Answer::*;
        let answer = check(peer, password)?;
        if answer != Right { log::warn!("{peer}: password: {answer:?}"); }
        if answer == LockedOut { return Ok(g.wait(&id)); }
        g.password(&id, round, answer == Right)
    }
    /// A disk is there. What was under way on it goes on.
    pub fn add(&self, v: Volume) {
        let v = Arc::new(v);
        self.work.notify_one();
        for s in v.recover() { self.saves.lock().unwrap().insert((s.peer, s.id), Arc::new(tokio::sync::Mutex::new(s))); }
        self.vols.write().unwrap().push(v);
    }
    /// `peer` changed more than a person does in a minute (keep.rs). The one that was refused hears it first, then it is let out.
    pub fn too_many(self: &Arc<Self>, peer: PeerKey) {
        if self.grants.is_none() { return; }
        let s = self.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            s.revoke(&peer.to_hex());
            if s.door(&peer) == Door::Open { return; } // it couldn't be written down: refused as before
            for v in s.vols.read().unwrap().iter() { v.keep.go_on(peer); }
        });
    }
    /// Edits in place that aren't finished go back: from now on nobody is here to finish them, or to put them right.
    /// Whole saves aren't in anybody's way and can go on.
    fn edits_back(&self, on: impl Fn(&Arc<Volume>) -> bool) {
        let all: Vec<_> = self.saves.lock().unwrap().values().cloned().collect();
        let end = Instant::now() + Duration::from_millis(1200);
        for s in all {
            let mut s = loop { if let Ok(s) = s.try_lock() { break Some(s); } if Instant::now() > end { break None; } std::thread::sleep(Duration::from_millis(10)); };
            if let Some(s) = s.as_mut().filter(|s| s.edits() && on(&s.vol)) { s.let_go(); }
        }
    }
    pub fn end(&self) { self.edits_back(|_| true); }
    fn tidy(&self) { let v = self.vols.read().unwrap().clone(); std::thread::spawn(move || v.iter().for_each(|v| v.tidy())); }
    /// A disk was pulled out. Its saves stay as they are on it, with their notes.
    pub fn remove(self: &Arc<Self>, name: &str) {
        let mut v = self.vols.write().unwrap();
        let Some(i) = v.iter().position(|v| v.name == name) else { return };
        let v = v.remove(i);
        // Switched off, not pulled out: it is still there.
        if !v.gone() { self.edits_back(|w| Arc::ptr_eq(w, &v)); }
        v.away.store(true, std::sync::atomic::Ordering::Relaxed);
        v.left.notify_waiters();
        self.known.lock().unwrap().insert(name.to_string());
        let dev = v.jail.stat(b"").map(|a| a.dev).ok();
        self.files.lock().unwrap().retain(|((d, _), _)| Some(*d) != dev);
        let mut busy = vec![];
        self.saves.lock().unwrap().retain(|k, s| match s.try_lock() { Ok(s) => !Arc::ptr_eq(&s.vol, &v), Err(_) => { busy.push((*k, s.clone())); true } });
        // What is being written this moment lets go of the disk as soon as that write has failed: until then it can't be
        // unmounted, and not repaired.
        if busy.is_empty() { return; }
        let me = self.clone();
        std::thread::spawn(move || for (k, s) in busy { let ours = Arc::ptr_eq(&s.blocking_lock().vol, &v); if ours { me.let_go_of(&k, &s); } });
    }
    fn let_go_of(&self, k: &(PeerKey, u64), s: &Arc<tokio::sync::Mutex<Save>>) {
        let mut all = self.saves.lock().unwrap();
        if all.get(k).is_some_and(|now| Arc::ptr_eq(now, s)) { all.remove(k); } // not the one that went on with the disk back
    }
    /// The disks there are now, by the list that says it (`--drives FILE`: [{"name", "path"}]).
    pub fn drives(self: &Arc<Self>, now: &[(String, std::path::PathBuf)], brake: usize) {
        let had = self.vols.read().unwrap().clone();
        for v in had.iter().filter(|v| !v.name.is_empty()) { if !now.iter().any(|(n, p)| *n == v.name && v.is_at(p)) { log::info!("{} is gone", v.name); self.remove(&v.name); } }
        drop(had);
        let have: Vec<String> = self.vols.read().unwrap().iter().map(|v| v.name.clone()).collect();
        for (n, p) in now {
            if have.contains(n) || n.is_empty() || n.contains('/') { continue; }
            match Volume::new(p, n.clone(), brake) { Ok(v) => { log::info!("{n} is here"); self.add(v); self.tidy(); } Err(e) => log::warn!("{n} can't be used: {e}") }
        }
    }
    fn at<'a>(&self, path: &'a [u8]) -> Result<(Arc<Volume>, &'a [u8]), Errno> {
        let v = self.vols.read().unwrap();
        let (first, rest) = match path.iter().position(|b| *b == b'/') { Some(i) => (&path[..i], &path[i + 1..]), None => (path, &b""[..]) };
        let named = v.iter().find(|v| !v.name.is_empty() && v.name.as_bytes() == first).cloned();
        // The person's own folder has no name: what isn't a disk is in it.
        let home = v.iter().find(|v| v.name.is_empty()).cloned().filter(|_| named.is_none() && !std::str::from_utf8(first).is_ok_and(|f| self.known.lock().unwrap().contains(f)));
        if let Some(h) = home { return Ok((h, path)); }
        let v = named;
        // Not plugged in is not the same as never heard of: whoever saves there waits.
        let v = v.ok_or_else(|| if std::str::from_utf8(first).is_ok_and(|f| self.known.lock().unwrap().contains(f)) { Errno::NODEV } else { Errno::NOENT })?;
        if v.away.load(std::sync::atomic::Ordering::Relaxed) { return Err(Errno::NODEV); }
        Ok((v, rest))
    }

    /// The errors of a disk that was pulled out come before the news of it, and each file system has its own: a dead XFS
    /// says EIO to everything. Told is ENODEV, and who asked waits for the disk.
    fn why(&self, path: &[u8], e: Errno) -> i32 {
        if !matches!(e, Errno::IO | Errno::ROFS | Errno::NODEV | Errno::NXIO | Errno::NOENT) { return eno(e); }
        match self.at(path) { Err(Errno::NODEV) => libc::ENODEV, Ok((v, _)) if v.name.is_empty() && e != Errno::NOENT && v.gone() || !v.name.is_empty() && v.pulled(e) => libc::ENODEV, _ => eno(e) }
    }

    pub fn about(&self, all: Vec<DriveInfo>) {
        let mut k = self.known.lock().unwrap();
        for d in &all { k.insert(d.name.clone()); }
        *self.about.lock().unwrap() = all;
        self.plugged.send_replace(());
    }
    fn disks(&self) -> Vec<DriveInfo> {
        let mut all = self.about.lock().unwrap().clone();
        let vols = self.vols.read().unwrap().clone();
        for d in &mut all {
            let room = vols.iter().find(|v| v.name == d.name).and_then(|v| rfs::fstatvfs(v.jail.dir(b"").ok()?).ok());
            d.here = room.is_some();
            if let Some(s) = room { (d.size, d.free) = (s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize); if d.free < d.size / 1000 { d.note = "full".into(); } }
            if vols.iter().any(|v| v.name == d.name && v.jail.fixed) { d.note = if vols.iter().any(|v| v.name == d.name && v.jail.old_format()) { "old-format" } else { "read-only" }.into(); }
        }
        all
    }

    pub fn who_changed(&self) { self.who.send_replace(()); }
    pub fn revoke(&self, device: &str) { if let Some((g, _)) = &self.grants { if let Err(e) = g.revoke(device) { log::error!("taking {device} back: {e}"); } } self.who_changed(); }
    /// Somebody asked for a file or changed one. The first time, and once it was quiet for a minute, it is told.
    fn uses(self: &Arc<Self>, peer: PeerKey) {
        if self.says.get().is_none() || self.using.lock().unwrap().insert(peer, Instant::now()).is_some() { return; }
        let s = self.clone();
        tokio::spawn(async move {
            (s.says.get().unwrap())(&peer, true);
            let mut tidied = Instant::now();
            loop {
                // Who writes for hours doesn't fill the disk with what was there before.
                if tidied.elapsed() > TIDY { tidied = Instant::now(); s.tidy(); }
                let Some(at) = s.using.lock().unwrap().get(&peer).copied() else { return };
                let left = QUIET.saturating_sub(at.elapsed());
                // A long copy is one request: its connection is asked for, too.
                let busy = s.saves.lock().unwrap().iter().any(|(k, v)| k.0 == peer && v.try_lock().map_or(true, |v| v.streams.load(std::sync::atomic::Ordering::Relaxed) > 0));
                if left.is_zero() && !busy { break; }
                tokio::time::sleep(left.max(Duration::from_secs(5))).await;
            }
            s.using.lock().unwrap().remove(&peer);
            (s.says.get().unwrap())(&peer, false);
            s.tidy();
        });
    }

    pub async fn run(self: Arc<Self>, node: Node) {
        self.tidy();
        // Both sleep until there is something to do.
        let s = self.clone();
        tokio::spawn(async move { loop { while s.saves.lock().unwrap().is_empty() { s.work.notified().await; } tokio::time::sleep(Duration::from_secs(10)).await; s.sweep().await; } });
        let s = self.clone(); // a power cut costs a second at most
        tokio::spawn(async move { loop { DIRTY.notified().await; tokio::time::sleep(Duration::from_secs(1)).await; let v = s.vols.read().unwrap().clone(); block(move || v.iter().for_each(|v| v.sync())).await; } });
        while let Some(conn) = node.accept().await {
            log::info!("{} connected ({:?})", conn.peer, conn.route().map(|r| r.label));
            tokio::spawn(self.clone().connection(conn));
        }
    }

    async fn sweep(&self) {
        use std::sync::atomic::Ordering::Relaxed;
        let all: Vec<_> = self.saves.lock().unwrap().iter().map(|(k, v)| (*k, v.clone())).collect();
        for (k, s) in all {
            let ok = self.open_for(&k.0);
            let Ok(mut s) = s.try_lock_owned() else { continue };
            if s.vol.away.load(Relaxed) { let m = tokio::sync::OwnedMutexGuard::mutex(&s).clone(); self.let_go_of(&k, &m); continue; }
            if ok && s.streams.load(Relaxed) > 0 { continue; }
            let t = s.seen.elapsed();
            if !ok || t > PART_WAITS || !s.waiting() && !s.edits() && t > HOLD_WAITS { self.saves.lock().unwrap().remove(&k); block(move || s.drop_all()).await; }
            else if s.holds() && t > HOLD_WAITS || s.edits() && t > EDIT_WAITS { block(move || s.let_go()).await; }
        }
    }
    /// Saves of `peer` that nobody will go on with.
    async fn forget(&self, peer: PeerKey, which: impl Fn(&Save) -> bool) {
        let all: Vec<_> = self.saves.lock().unwrap().iter().filter(|(k, _)| k.0 == peer).map(|(k, v)| (*k, v.clone())).collect();
        for (k, s) in all {
            let mut s = s.lock_owned().await;
            if which(&s) { self.saves.lock().unwrap().remove(&k); block(move || s.drop_all()).await; }
        }
    }

    async fn connection(self: Arc<Self>, conn: Conn) {
        let watch: Watch = Default::default();
        // Set by the greeting itself: taken back a moment later is taken back, too.
        let let_in = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let guard = { // taken back while it is connected
            let (s, c, was) = (self.clone(), conn.clone(), let_in.clone());
            tokio::spawn(async move {
                let mut news = s.who.subscribe();
                while (s.allowed)(&c.peer) {
                    // Taken back or stopped while it's in use: everything under way ends. It may come back and ask.
                    let open = s.door(&c.peer) == Door::Open;
                    if was.load(std::sync::atomic::Ordering::Relaxed) && !open { log::info!("{} was let out", c.peer); c.conn.close(2u32.into(), b"taken back"); return; }
                    let _ = tokio::time::timeout(Duration::from_secs(3600), news.changed()).await; // thirty days end without news
                }
                log::info!("{} is no longer allowed: closed", c.peer);
                c.conn.close(1u32.into(), b"not allowed");
            })
        };
        while let Ok((tx, rx)) = conn.conn.accept_bi().await {
            let (s, peer, watch, let_in) = (self.clone(), conn.peer, watch.clone(), let_in.clone());
            tokio::spawn(async move { if let Err(e) = s.stream(peer, tx, rx, watch, &let_in).await { log::debug!("{peer}: {e}"); } });
        }
        guard.abort();
        log::info!("{} disconnected", conn.peer);
    }

    async fn stream(self: Arc<Self>, peer: PeerKey, mut tx: SendStream, mut rx: RecvStream, watch: Watch, let_in: &std::sync::atomic::AtomicBool) -> io::Result<()> {
        let Some(req) = recv::<Req>(&mut rx).await? else { return Ok(()) };
        if !(self.allowed)(&peer) { return send(&mut tx, &Rsp::Err(libc::EACCES)).await; }
        let req = match req {
            Req::Password { mut password } => {
                let s = self.clone();
                let d = block(move || { let d = s.password(&peer, &password); for b in &mut password { unsafe { std::ptr::write_volatile(b, 0) } } d }).await; // SAFETY: a byte of ours
                return send(&mut tx, &d.map_or_else(|e| { log::error!("the password can't be checked: {e}"); Rsp::Err(libc::EIO) }, Rsp::Door)).await;
            }
            Req::Confirmed => { let d = match &self.grants { Some((g, _)) => g.confirmed(&peer.to_hex())?, None => Door::Open }; return send(&mut tx, &Rsp::Door(d)).await; }
            Req::Hello { v, run, open, start } => {
                if let Some((g, _)) = &self.grants { let d = g.hello(&peer.to_hex(), start); if d != Door::Open { return send(&mut tx, &Rsp::Door(d)).await; } }
                Req::Hello { v, run, open, start }
            }
            r => r,
        };
        if !self.open_for(&peer) { return send(&mut tx, &Rsp::Err(libc::EACCES)).await; }
        // Looking through folders is no use of files, and Filer does it by itself.
        if matches!(req, Req::Read { .. } | Req::Write { .. } | Req::Change { .. }) { self.uses(peer); }
        match req {
            Req::Read { path, dev, ino, save, off, len } => self.read(peer, tx, path, (dev, ino), save, off, len).await,
            Req::Hello { run, open, .. } => {
                let_in.store(true, std::sync::atomic::Ordering::Relaxed);
                self.who_changed();
                self.runs.lock().unwrap().insert(peer, run);
                self.forget(peer, |s| s.run != run || !open.contains(&s.id)).await;
                send(&mut tx, &Rsp::Hello { v: VERSION, name: self.name.clone() }).await
            }
            Req::Never { save } => { self.forget(peer, |s| s.id == save).await; send(&mut tx, &Rsp::Ok).await }
            Req::Smalls { dir, names } => self.smalls(tx, dir, names).await,
            Req::Write { .. } => self.write(peer, tx, rx, req).await,
            Req::List { path } => self.list(tx, path, watch).await,
            Req::Events => self.events(tx, watch).await,
            Req::Drives => { let s = self.clone(); let d = block(move || s.disks()).await; send(&mut tx, &Rsp::Drives(d)).await }
            other => {
                let s = self.clone();
                let about = match &other { Req::Stat { path } | Req::Readlink { path } | Req::Space { path } => path.clone(), _ => vec![] };
                let r = block(move || s.simple(peer, other).unwrap_or_else(|e| Rsp::Err(s.why(&about, e)))).await;
                send(&mut tx, &r).await
            }
        }
    }

    fn simple(&self, peer: PeerKey, req: Req) -> Result<Rsp, Errno> {
        Ok(match req {
            Req::Stat { path } if path.is_empty() => Rsp::Attr(Attr { kind: Kind::Dir, mode: 0o700, size: 0, blocks: 0, mtime: (0, 0), dev: 0, ino: 1 }),
            Req::Stat { path } => { let (v, p) = self.at(&path)?; Rsp::Attr(v.jail.stat(p)?) }
            Req::Readlink { path } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split(path)?;
                Rsp::Link(jail::link(v.root.as_os_str().as_bytes(), path, rfs::readlinkat(d, n, vec![])?.as_bytes()).ok_or(Errno::ACCESS)?)
            }
            Req::Space { path } => {
                let (v, _) = self.at(&path)?;
                let s = rfs::fstatvfs(v.jail.dir(b"")?)?;
                Rsp::Space { size: s.f_blocks * s.f_frsize, free: s.f_bavail * s.f_frsize, files: s.f_files, files_free: s.f_ffree }
            }
            Req::Change { id, again, was, change } => {
                if let Some((_, r)) = self.answers.lock().unwrap().iter().find(|(k, _)| *k == (peer, id)) { return Ok(r.clone()); }
                point("change: asked");
                let had = if again { self.happened(peer, was, &change) } else { None };
                let on = match &change { Change::Rename { from: p, .. } | Change::Mkdir { path: p, .. } | Change::Symlink { path: p, .. } | Change::Remove { path: p, .. } | Change::Set { path: p, .. } | Change::Create { path: p, .. } => self.at(p).ok().map(|(v, _)| v) };
                let r = had.unwrap_or_else(|| self.change(peer, change).unwrap_or_else(|e| Rsp::Err(if on.is_some_and(|v| v.pulled(e)) { libc::ENODEV } else { eno(e) })));
                if matches!(r, Rsp::Err(libc::ENODEV)) { return Ok(r); } // it is asked again when the disk is back
                point("change: done");
                let mut a = self.answers.lock().unwrap();
                if a.len() >= ANSWERS { a.pop_front(); }
                a.push_back(((peer, id), r.clone()));
                r
            }
            _ => return Err(Errno::INVAL),
        })
    }

    /// Asked again after this service was started anew: did the change happen before? What is there says so.
    fn happened(&self, peer: PeerKey, was: Option<(u64, u64)>, c: &Change) -> Option<Rsp> {
        let look = |p: &Path| -> Option<Attr> { let (v, p) = self.at(p).ok()?; v.jail.stat(p).ok() };
        match c {
            Change::Mkdir { path, .. } => look(path).filter(|a| a.kind == Kind::Dir).map(Rsp::Attr),
            Change::Symlink { path, .. } => look(path).filter(|a| a.kind == Kind::Link).map(Rsp::Attr),
            Change::Rename { from, to, .. } if look(from).is_none_or(|a| was.is_some_and(|w| w != a.id())) => look(to).filter(|a| was == Some(a.id())).map(Rsp::Attr),
            // The app knows only the empty file it made; a save that finished without an answer took its place.
            Change::Remove { path, .. } if look(path).is_none_or(|a| was.is_some_and(|w| w != a.id() && self.at(path).map_or(true, |(v, _)| v.keep.now(w) != a.id()))) => Some(Rsp::Ok),
            Change::Create { path, save, .. } if self.saves.lock().unwrap().contains_key(&(peer, *save)) => look(path).map(Rsp::Attr),
            _ => None,
        }
    }

    fn change(&self, peer: PeerKey, c: Change) -> Result<Rsp, Errno> {
        use std::sync::atomic::Ordering::Relaxed;
        Ok(match c {
            Change::Mkdir { path, mode } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split_to_change(path)?;
                rfs::mkdirat(&d, n, Mode::from_raw_mode((mode & 0o777).into()))?;
                v.touch();
                Rsp::Attr(jail::stat_at(&d, n)?)
            }
            Change::Symlink { path, target } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split_to_change(path)?;
                rfs::symlinkat(OsStr::from_bytes(&target), &d, n)?;
                v.touch();
                Rsp::Attr(jail::stat_at(&d, n)?)
            }
            Change::Rename { from, to, keep } => {
                let ((v, from), (w, to)) = (self.at(&from)?, self.at(&to)?);
                if !Arc::ptr_eq(&v, &w) { return Err(Errno::XDEV); }
                let ((fd, f), (td, t)) = (v.jail.split_to_change(from)?, v.jail.split_to_change(to)?);
                let a = jail::stat_at(&fd, f)?;
                if keep { rfs::renameat_with(&fd, f, &td, t, RenameFlags::NOREPLACE)?; }
                else {
                    let free = jail::stat_at(&td, t).is_ok_and(|b| b.id() != a.id()) && v.keep.replaced(peer, &td, t, to)?;
                    point("rename: old one kept");
                    if let Err(e) = rfs::renameat(&fd, f, &td, t) { if free { v.keep.restore(&v.root, &td, t, to); } return Err(e); }
                    if free { jail::settle(&td, t); rfs::fsync(&td)?; v.keep.moved_on(to); }
                }
                jail::settle(&td, t);
                rfs::fsync(&td)?; // how most apps save: "done" is said once it survives a power cut
                v.touch();
                let a = jail::stat_at(&td, t)?;
                v.keep.left(peer, "rename", to, Some(from), &a);
                Rsp::Attr(a)
            }
            Change::Remove { path, dir } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split_to_change(path)?;
                let mine: Vec<_> = self.saves.lock().unwrap().iter().filter(|(k, _)| k.0 == peer).map(|(_, s)| s.clone()).collect();
                for s in mine { let mut s = s.blocking_lock(); if Arc::ptr_eq(&s.vol, &v) && s.path == path && !dir { s.deleted(); } }
                if dir { rfs::unlinkat(&d, n, AtFlags::REMOVEDIR)?; }
                else if !v.keep.removed(peer, &d, n, path)? { rfs::unlinkat(&d, n, AtFlags::empty())?; }
                v.touch();
                Rsp::Ok
            }
            Change::Create { path, mode, excl, save } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split_to_change(path)?;
                let new = match jail::stat_at(&d, n) { Ok(_) => false, Err(Errno::NOENT) => true, Err(e) => return Err(e) };
                if new { v.create(&d, n, mode)?; } else if excl { return Err(Errno::EXIST); }
                let a = jail::stat_at(&d, n)?;
                if new { v.keep.made(peer, a.id()); }
                point("create: name held");
                if new || a.size == 0 {
                    let run = self.runs.lock().unwrap().get(&peer).copied().unwrap_or(0);
                    match Save::begin(&v, peer, run, save, &path.to_vec(), true, None, new.then_some(a), 0) {
                        Ok(s) => { self.saves.lock().unwrap().insert((peer, save), Arc::new(tokio::sync::Mutex::new(s))); self.work.notify_one(); }
                        Err(e) => { if new { let _ = rfs::unlinkat(&d, n, AtFlags::empty()); } return Err(e); }
                    }
                }
                Rsp::Attr(a)
            }
            Change::Set { path, mode, size, mtime } => {
                let (v, path) = self.at(&path)?;
                let (d, n) = v.jail.split_to_change(path)?;
                let a = jail::stat_at(&d, n)?;
                if a.kind == Kind::Link { return Ok(Rsp::Attr(a)); }
                if let Some(m) = mode { match rfs::chmodat(&d, n, Mode::from_raw_mode((m & 0o777).into()), AtFlags::empty()) { Ok(()) | Err(Errno::PERM) => {} Err(e) => return Err(e) } } // FAT has none
                if let Some(s) = size {
                    // The same way as any other edit in place, in one go.
                    let mut e = Save::begin(&v, peer, 0, rand::random(), &path.to_vec(), false, None, None, 0)?;
                    for (seq, what) in [(1, What::Size(s)), (2, What::Finish { sync: false })] { if let Rsp::Err(e) = e.apply(Op { seq, what }, &[]) { return Err(Errno::from_raw_os_error(e)); } }
                    e.drop_all();
                }
                if let Some((s, ns)) = mtime {
                    let t = Timespec { tv_sec: s, tv_nsec: ns.min(999_999_999) as _ };
                    rfs::utimensat(&d, n, &Timestamps { last_access: Timespec { tv_sec: 0, tv_nsec: rfs::UTIME_OMIT as _ }, last_modification: t }, AtFlags::SYMLINK_NOFOLLOW)?;
                }
                v.touch();
                let a = jail::stat_at(&d, n)?;
                if mtime.is_some() && a.kind == Kind::File { v.keep.left(peer, "is", path, None, &a); }
                Rsp::Attr(a)
            }
        })
    }

    async fn list(self: Arc<Self>, mut tx: SendStream, path: Path, watch: Watch) -> io::Result<()> {
        let (out, mut batches) = tokio::sync::mpsc::channel::<Rsp>(4);
        let s = self.clone();
        tokio::task::spawn_blocking(move || {
            let run = || -> Result<(), Errno> {
                let home = s.vols.read().unwrap().iter().any(|v| v.name.is_empty());
                if path.is_empty() && (!home || s.vols.read().unwrap().len() > 1) {
                    let all = s.vols.read().unwrap().iter().filter(|v| !v.name.is_empty()).filter_map(|v| Some(Entry { name: v.name.clone().into(), attr: v.jail.stat(b"").ok()? })).collect::<Vec<_>>();
                    if !all.is_empty() { let _ = out.blocking_send(Rsp::Entries(all)); }
                    if !home { let _ = out.blocking_send(Rsp::Entries(vec![])); return Ok(()); }
                }
                let (v, rest) = s.at(&path)?;
                let dir = v.jail.dir(rest)?;
                if let Some((ino, map)) = watch.lock().unwrap().as_mut() { // before reading, so nothing falls between
                    use rfs::inotify::WatchFlags as W;
                    let link = format!("/proc/self/fd/{}", dir.as_raw_fd());
                    if map.len() < 1024 {
                        if let Ok(w) = rfs::inotify::add_watch(&*ino, link.as_str(), W::CREATE | W::DELETE | W::MOVE | W::CLOSE_WRITE | W::ATTRIB | W::ONLYDIR) { map.insert(w, path.clone()); }
                    }
                }
                let (mut batch, mut size) = (Vec::with_capacity(512), 0);
                for e in rfs::Dir::read_from(&dir)? {
                    let e = e?;
                    let name = e.file_name().to_bytes();
                    if path.is_empty() && std::str::from_utf8(name).is_ok_and(|n| s.known.lock().unwrap().contains(n)) { continue; } // a disk has that name
                    if !jail::good_name(name) || jail::closed(name, v.jail.home && rest.is_empty()) { continue; }
                    let attr = match jail::stat_at(&dir, OsStr::from_bytes(name)) { Ok(a) => v.jail.seen(a), Err(Errno::IO) => return Err(Errno::IO), Err(_) => continue }; // never a short list that looks whole
                    size += name.len() + 64;
                    batch.push(Entry { name: name.to_vec(), attr });
                    if size > MAX_FRAME / 2 {
                        size = 0;
                        if out.blocking_send(Rsp::Entries(std::mem::take(&mut batch))).is_err() { return Ok(()); }
                    }
                }
                if !batch.is_empty() { let _ = out.blocking_send(Rsp::Entries(batch)); }
                let _ = out.blocking_send(Rsp::Entries(vec![]));
                Ok(())
            };
            if let Err(e) = run() { let _ = out.blocking_send(Rsp::Err(s.why(&path, e))); }
        });
        while let Some(b) = batches.recv().await { send(&mut tx, &b).await?; }
        let _ = tx.finish();
        Ok(())
    }

    async fn smalls(self: Arc<Self>, mut tx: SendStream, dir: Path, names: Vec<Vec<u8>>) -> io::Result<()> {
        if names.len() > SMALLS { return send(&mut tx, &Rsp::Err(libc::EINVAL)).await; }
        let (out, mut ready) = tokio::sync::mpsc::channel::<(Rsp, Vec<u8>)>(8);
        let s = self.clone();
        tokio::task::spawn_blocking(move || for n in names {
            let one = || -> Result<(Attr, Vec<u8>), Errno> {
                let path = if dir.is_empty() { n.clone() } else { [&dir[..], b"/", &n].concat() };
                let (v, p) = s.at(&path)?;
                let f = File::from(v.jail.open(p, OFlags::RDONLY)?);
                let a = jail::stat_fd(&f)?;
                if a.kind != Kind::File || a.size > SMALL { return Err(Errno::FBIG); }
                let mut b = vec![0; a.size as usize];
                f.read_exact_at(&mut b, 0).map_err(|_| Errno::IO)?;
                // Written to meanwhile: the usual way sorts that out.
                if !jail::stat_fd(&f)?.same(&a) { return Err(Errno::AGAIN); }
                Ok((v.jail.seen(a), b))
            };
            if out.blocking_send(match one() { Ok((a, b)) => (Rsp::Small(a), b), Err(e) => (Rsp::Err(s.why(&dir, e)), vec![]) }).is_err() { return; }
        });
        while let Some((r, b)) = ready.recv().await { send(&mut tx, &r).await?; if !b.is_empty() { tx.write_chunk(b.into()).await.map_err(io::Error::other)?; } }
        let _ = tx.finish();
        Ok(())
    }

    fn file(&self, path: &[u8], id: (u64, u64)) -> Result<Arc<File>, Errno> {
        // On FAT two files may have the same number: the path with it.
        let key = if jail::loose(id.0) { use std::hash::{Hash, Hasher}; let mut h = std::collections::hash_map::DefaultHasher::new(); (path, id.1).hash(&mut h); (id.0, h.finish()) } else { id };
        let mut f = self.files.lock().unwrap();
        if let Some(i) = f.iter().position(|(k, _)| *k == key) {
            let e = f.remove(i).unwrap();
            f.push_back(e.clone());
            return Ok(e.1);
        }
        let (v, path) = self.at(path)?;
        let fd = v.jail.open(path, OFlags::RDONLY)?;
        let a = jail::stat_fd(&fd)?;
        if a.kind != Kind::File { return Err(Errno::ISDIR); }
        if (a.dev, a.ino) != id { return Err(Errno::STALE); }
        let file = Arc::new(File::from(fd));
        if f.len() >= OPEN_FILES { f.pop_front(); }
        f.push_back((key, file.clone()));
        Ok(file)
    }

    #[allow(clippy::too_many_arguments)]
    async fn read(self: Arc<Self>, peer: PeerKey, mut tx: SendStream, path: Path, id: (u64, u64), save: Option<u64>, mut off: u64, len: u64) -> io::Result<()> {
        let saved = save.and_then(|n| self.saves.lock().unwrap().get(&(peer, n)).cloned());
        let file = match saved {
            Some(s) => Ok(s.lock().await.file.clone()),
            None => { let s = self.clone(); block(move || s.file(&path, id).map_err(|e| s.why(&path, e))).await }
        };
        let file = match file { Ok(f) => f, Err(e) => return send(&mut tx, &Rsp::Err(e)).await };
        let f = file.clone();
        let a = match block(move || jail::stat_fd(f.as_fd())).await { Ok(a) => a, Err(e) => return send(&mut tx, &Rsp::Err(eno(e))).await };
        send(&mut tx, &Rsp::Attr(a)).await?;
        let end = off.saturating_add(len);
        let piece = |off: u64| {
            let (f, n) = (file.clone(), (end - off).min(CHUNK as u64) as usize);
            tokio::task::spawn_blocking(move || {
                let mut b = vec![0u8; n];
                let mut got = 0;
                while got < n {
                    match f.read_at(&mut b[got..], off + got as u64) { Ok(0) => break, Ok(k) => got += k, Err(e) if e.kind() == io::ErrorKind::Interrupted => {}, Err(e) => return Err(e) }
                }
                b.truncate(got);
                Ok(Bytes::from(b))
            })
        };
        let mut next = piece(off);
        while off < end {
            let b = match next.await.expect("no panics") {
                Ok(b) => b,
                Err(e) => { log::warn!("reading: {e}"); let gone = self.vols.read().unwrap().iter().any(|v| v.jail.stat(b"").map_or(true, |a| a.dev == id.0) && v.gone()); let _ = tx.reset(if gone { 3u32 } else { 2 }.into()); return Ok(()); } // a failing disk: never short data that looks whole
            };
            if b.is_empty() { break; }
            off += b.len() as u64;
            self.uses(peer);
            next = piece(off);
            tx.write_chunk(b).await.map_err(io::Error::other)?;
        }
        let _ = tx.finish();
        Ok(())
    }

    async fn write(self: Arc<Self>, peer: PeerKey, mut tx: SendStream, mut rx: RecvStream, req: Req) -> io::Result<()> {
        let Req::Write { save: id, path, whole, base, from, fin } = req else { return Ok(()) };
        let known = self.saves.lock().unwrap().get(&(peer, id)).cloned();
        let save = match known {
            Some(s) => { s.lock().await.resumed(fin); s }
            None => {
                let (s, run) = (self.clone(), self.runs.lock().unwrap().get(&peer).copied().unwrap_or(0));
                match block(move || { let begin = || { let (v, p) = s.at(&path)?; Save::begin(&v, peer, run, id, &p.to_vec(), whole, base, None, from)
                    // A disk that is being pulled out says first that there is no such file: the news of it comes a moment later.
                    .map_err(|e| if e == Errno::NOENT && !v.name.is_empty() && v.gone_soon() { Errno::NODEV } else { e }) }; begin().map_err(|e| s.why(&path, e)) }).await {
                    Ok(s) => { let s = Arc::new(tokio::sync::Mutex::new(s)); self.saves.lock().unwrap().insert((peer, id), s.clone()); self.work.notify_one(); s }
                    Err(e) => return send(&mut tx, &Rsp::Err(e)).await,
                }
            }
        };
        struct Here(Arc<std::sync::atomic::AtomicU32>);
        impl Drop for Here { fn drop(&mut self) { self.0.fetch_sub(1, std::sync::atomic::Ordering::Relaxed); } }
        let (here, hello) = { let s = save.lock().await; s.streams.fetch_add(1, std::sync::atomic::Ordering::Relaxed); (Here(s.streams.clone()), s.done()) };
        // Answers have their own task: a checkpoint reports while the next piece is still arriving.
        let (out, mut answers) = tokio::sync::mpsc::channel::<Rsp>(64);
        let _ = out.send(hello).await;
        let answering = tokio::spawn(async move { while let Some(a) = answers.recv().await { if send(&mut tx, &a).await.is_err() { return; } } let _ = tx.finish(); });
        let busy = Arc::new(tokio::sync::Mutex::new(()));
        // After a cut the device may have sent all it can hold, and waits to hear that it is safe: nothing else would say so.
        tokio::spawn(checkpoints(save.clone(), busy.clone(), out.clone(), 1));
        let vol = save.lock().await.vol.clone();
        loop {
            let left = vol.left.notified();
            let op = if vol.away.load(std::sync::atomic::Ordering::Relaxed) { None } else { tokio::select! { op = recv::<Op>(&mut rx) => Some(op?), _ = left => None } };
            // Pulled out while the app has nothing to say: it hears of it now, and the disk isn't held by us.
            let Some(op) = op else {
                self.let_go_of(&(peer, id), &save);
                let _ = out.send(Rsp::Err(libc::ENODEV)).await;
                drop(out);
                let _ = answering.await;
                return Ok(());
            };
            let Some(op) = op else { break };
            let data = match op.what {
                What::Data { len, .. } if len as usize > CHUNK => return Err(bad("piece too long")),
                What::Data { len, .. } => { let mut b = vec![0u8; len as usize]; rx.read_exact(&mut b).await.map_err(io::Error::other)?; b }
                _ => vec![],
            };
            if !self.open_for(&peer) { return Err(bad("not allowed any more")); }
            let mut s = save.clone().lock_owned().await;
            let (r, due) = block(move || { let r = s.apply(op, &data); (r, s.unsynced >= CHECKPOINT) }).await;
            if due { tokio::spawn(checkpoints(save.clone(), busy.clone(), out.clone(), CHECKPOINT)); }
            point("answer");
            if matches!(r, Rsp::Err(libc::ENODEV)) { self.saves.lock().unwrap().remove(&(peer, id)); let _ = out.send(r).await; drop(out); let _ = answering.await; return Ok(()); }
            if out.send(r).await.is_err() { return Err(io::Error::other("cut")); }
        }
        // The device closed the file. What never got a `Finish` is dropped, the file there is as it was.
        drop(here);
        let _one = busy.lock().await;
        let ended = self.saves.lock().unwrap().remove(&(peer, id));
        if let Some(s) = ended { let mut s = s.lock_owned().await; block(move || s.drop_all()).await; }
        drop(out);
        let _ = answering.await;
        Ok(())
    }
}

/// Brings what has arrived onto the disk and says so, until less than `due` bytes are left. One at a time (`busy`).
async fn checkpoints(save: Arc<tokio::sync::Mutex<Save>>, busy: Arc<tokio::sync::Mutex<()>>, out: tokio::sync::mpsc::Sender<Rsp>, mut due: u64) {
    loop {
        let Ok(one) = busy.clone().try_lock_owned() else { return };
        loop {
            let c = { let mut s = save.lock().await; if s.unsynced < due || s.err.is_some() { None } else { s.checkpoint() } };
            let Some(c) = c else { break };
            due = CHECKPOINT;
            if !block(c).await { return; } // the next write finds out what is wrong
            let d = save.lock().await.done();
            if out.send(d).await.is_err() { return; }
        }
        drop(one);
        // Something may have arrived while the others saw us busy.
        // A save that has failed has nothing left to bring there: it, and with it the disk, is let go of.
        let s = save.lock().await;
        if s.unsynced < due || s.err.is_some() { return; }
    }
}

impl Server {
async fn events(self: Arc<Self>, mut tx: SendStream, watch: Watch) -> io::Result<()> {
    use rfs::inotify;
    let fd = inotify::init(inotify::CreateFlags::CLOEXEC | inotify::CreateFlags::NONBLOCK)?;
    // SAFETY: the descriptor is owned by `poll` and stays open for as long as it does.
    let poll = unsafe { tokio::io::unix::AsyncFd::register(fd.try_clone()?)? };
    *watch.lock().unwrap() = Some((fd, HashMap::new()));
    let mut plugged = self.plugged.subscribe();
    let of = |all: &[DriveInfo]| all.iter().map(|d| (d.name.clone(), d.here, d.note.clone())).collect::<Vec<_>>();
    let mut had = { let s = self.clone(); block(move || s.disks()).await };
    send(&mut tx, &Rsp::Ok).await?;
    send(&mut tx, &Rsp::Drives(had.clone())).await?;
    loop {
        let mut ready = tokio::select! { r = poll.readable() => r?, _ = tx.stopped() => break, _ = plugged.changed() => {
            let s = self.clone();
            let now = block(move || s.disks()).await;
            if of(&now) == of(&had) { continue; }
            // Each is a folder of this computer's page, so it appears like one. It doesn't go like one: what is being
            // saved in it goes on when it is plugged in again.
            let here = |all: &[DriveInfo]| all.iter().filter(|d| d.here).map(|d| d.name.clone()).collect::<std::collections::BTreeSet<_>>();
            for name in here(&now).difference(&here(&had)) {
                let (s, n) = (self.clone(), name.clone());
                let a = block(move || s.at(n.as_bytes()).and_then(|(v, p)| v.jail.stat(p)).ok()).await;
                send(&mut tx, &Rsp::Changed { dir: vec![], name: name.clone().into_bytes(), now: a }).await?;
            }
            send(&mut tx, &Rsp::Drives(now.clone())).await?;
            had = now;
            continue;
        } };
        let mut out: Vec<(Path, Vec<u8>)> = vec![];
        {
            let mut buf = [std::mem::MaybeUninit::uninit(); 16384];
            let mut r = inotify::Reader::new(poll.get_ref(), &mut buf);
            let w = watch.lock().unwrap();
            let map = &w.as_ref().unwrap().1;
            while let Ok(e) = r.next() {
                if let (Some(dir), Some(n)) = (map.get(&e.wd()), e.file_name()) {
                    if jail::good_name(n.to_bytes()) { out.push((dir.clone(), n.to_bytes().to_vec())); }
                }
                if out.len() > 4096 { break; }
            }
        }
        ready.clear_ready();
        let mut seen = std::collections::HashSet::new();
        out.retain(|e| seen.insert(e.clone()));
        let s = self.clone();
        let out = block(move || out.into_iter().filter_map(|(dir, name)| {
            let path = if dir.is_empty() { name.clone() } else { [&dir[..], b"/", &name].concat() };
            // What this device may not see it doesn't hear of either.
            let now = match s.at(&path).and_then(|(v, p)| v.jail.stat(p)) { Ok(a) => Some(a), Err(Errno::NOENT) => None, Err(_) => return None };
            Some(Rsp::Changed { dir, name, now })
        }).collect::<Vec<_>>()).await;
        for e in &out { send(&mut tx, e).await?; }
        // A file that is written all the time is told of a few times a second, not each time.
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    *watch.lock().unwrap() = None;
    Ok(())
}
}
