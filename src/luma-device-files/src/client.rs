// SPDX-License-Identifier: Apache-2.0
//! The device that opens the files: one connection, made when something is asked and dropped when nothing is, that
//! comes back by itself. Reads and saves go on where they stopped.
use crate::proto::*;
use bytes::Bytes;
use luma_hop_net::{Conn, Node, PeerKey};
use std::collections::VecDeque;
use std::io;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

pub type Res<T> = Result<T, i32>;

const IDLE: Duration = Duration::from_secs(300);
/// Reading ahead starts small and doubles while somebody reads on.
const AHEAD_MIN: u64 = 1 << 20;
const AHEAD_MAX: u64 = 32 << 20;
/// Kept behind the reader: the kernel asks out of order.
const BEHIND: u64 = 2 << 20;
/// Kept here until it is known to be on the other device's disk, so a power cut there costs nothing.
const UNSAFE: usize = 64 << 20;
/// Looking at something doesn't wait as long as saving does.
const LOOK: Duration = Duration::from_secs(10);
/// A copy that has come this far waits a day, for the device or for a drive that was
/// pulled out of it: starting over costs more. Who ends the app ends the waiting (fs.rs).
const FAR: u64 = 64 << 20;
const FAR_WAITS: Duration = Duration::from_secs(86400);

pub struct Link {
    node: Node,
    pub peer: PeerKey,
    /// Where it said it is; tried at once, the first that answers.
    addrs: Mutex<Vec<SocketAddr>>,
    conn: tokio::sync::Mutex<Option<Conn>>,
    used: Mutex<Instant>,
    /// How long an app waits for a device that went away before it gets an error.
    patience: Duration,
    /// The other device was waited for in vain: until it's back nobody waits long again.
    away: Mutex<Option<Instant>>,
    run: u64,
    /// This start of the computer; another number after a lock-out here.
    start: u64,
    /// What the other device wants first.
    pub door: Mutex<crate::grants::Door>,
    /// Saves under way: told at every connection, the other side forgets all others.
    live: Mutex<std::collections::HashMap<u64, Path>>,
    /// Files that their app couldn't delete.
    litter: Mutex<Vec<(Path, (u64, u64))>>,
    /// Files made here, by (dev, ino).
    made: Mutex<std::collections::HashSet<(u64, u64)>>,
    /// Folders that somebody has in front of them: they want to hear of changes, so the connection stays.
    pub looks: Mutex<Vec<Path>>,
    pub up: Arc<Notify>,
    /// It says that it is somewhere else: a call to the old place needn't end first.
    moved: Notify,
    /// Somebody saves while the device is away, or a save is over.
    pub waits: Arc<Notify>,
    /// The drives there as they are now, whenever one came or went.
    pub drives_now: tokio::sync::watch::Sender<Vec<DriveInfo>>,
    fresh: Arc<Notify>,
    /// What an app only hears as an error number, for the person: what happened, and to which file.
    /// The person called off what was going on with this file, or with everything in this folder.
    quit: tokio::sync::watch::Sender<Path>,
    pub says: std::sync::OnceLock<Box<dyn Fn(&'static str, String) + Send + Sync>>,
    pub times: AtomicU64,
    /// Its signals get to the other device while the two aren't in one network (away.rs).
    pub far: std::sync::OnceLock<crate::away::Far>,
    /// It answered, but between its network and this one there is no way.
    pub no_way: std::sync::atomic::AtomicBool,
    /// Bytes in a second, as the last big read came in. 0: none yet.
    pub pace: AtomicU64,
}

/// The other device doesn't take this one's key (any more): asking again is no use.
fn refused(c: &Conn) -> bool {
    use luma_hop_net::quinn::ConnectionError::*;
    match c.conn.close_reason() { Some(ApplicationClosed(a)) => a.error_code == 1u32.into(), Some(ConnectionClosed(c)) => (0x100..0x200).contains(&u64::from(c.error_code)), _ => false }
}
fn gone(e: &io::Error) -> bool { e.kind() != io::ErrorKind::InvalidData }

impl Drop for Link { fn drop(&mut self) { self.up.notify_waiters(); self.fresh.notify_one(); self.waits.notify_one(); } }
impl Link {
    pub fn new(node: Node, peer: PeerKey, addrs: Vec<SocketAddr>, patience: Duration, start: u64) -> Arc<Link> {
        let l = Arc::new(Link { node, peer, addrs: Mutex::new(addrs), conn: Default::default(), used: Mutex::new(Instant::now()), patience, away: Default::default(), run: rand::random(), start, door: Mutex::new(crate::grants::Door::Open), live: Default::default(), litter: Default::default(), made: Default::default(), looks: Default::default(), up: Default::default(), moved: Notify::new(), waits: Default::default(), drives_now: Default::default(), fresh: Default::default(), says: Default::default(), quit: tokio::sync::watch::channel(vec![]).0, times: 0.into(), far: Default::default(), no_way: false.into(), pace: 0.into() });
        // Closes a connection nobody has used for a while; without one it sleeps.
        let w = Arc::downgrade(&l);
        tokio::spawn(async move {
            loop {
                let Some(l) = w.upgrade() else { return };
                if l.conn.lock().await.is_none() {
                    let up = l.fresh.clone();
                    drop(l); // it may end while nobody is there
                    up.notified().await;
                    continue;
                }
                let left = if l.looks.lock().unwrap().is_empty() { IDLE.saturating_sub(l.used.lock().unwrap().elapsed()) } else { IDLE };
                if left.is_zero() { if let Some(c) = l.conn.lock().await.take() { c.conn.close(0u32.into(), b"idle"); } continue; }
                drop(l);
                tokio::time::sleep(left + Duration::from_millis(100)).await;
            }
        });
        l
    }

    /// For looking at something: once the device was waited for in vain, nobody waits long again until it's back.
    /// A program that looks at several things in a row waits once, not each time.
    async fn look_until(&self, end: Instant) -> Res<Conn> {
        let away = *self.away.lock().unwrap();
        if away.is_some_and(|at| at.elapsed() < Duration::from_secs(3)) && !self.connected() { return Err(libc::EHOSTUNREACH); }
        // It said that it goes: started anew it is there again in a moment, switched off it isn't.
        let said = self.conn.try_lock().is_ok_and(|c| c.as_ref().is_some_and(|c| matches!(c.conn.close_reason(), Some(luma_hop_net::quinn::ConnectionError::ApplicationClosed(a)) if a.error_code == 0u32.into() && a.reason[..] == *b"gone")));
        let end = if said { end.min(Instant::now() + Duration::from_secs(3)) } else { end };
        self.conn_until(if away.is_some() { end.min(Instant::now() + Duration::from_secs(1)) } else { end }).await
    }
    async fn conn_until(&self, end: Instant) -> Res<Conn> {
        *self.used.lock().unwrap() = Instant::now();
        // Somebody more patient may be calling the other device right now: nobody waits longer for that than for a call of their own.
        let Ok(mut c) = tokio::time::timeout_at((end + Duration::from_millis(500)).into(), self.conn.lock()).await else { return self.lost() };
        loop {
            if let Some(c) = c.as_ref().filter(|c| c.conn.close_reason().is_none()) { return Ok(c.clone()); }
            if let Some(quinn_reason) = c.as_ref().and_then(|c| c.conn.close_reason()) {
                if matches!(&quinn_reason, luma_hop_net::quinn::ConnectionError::ApplicationClosed(a) if a.error_code == 1u32.into()) { return Err(libc::EACCES); }
            }
            let moved = self.moved.notified();
            let dial = async { tokio::select! { r = self.dial() => r, _ = moved => Err(io::Error::other("it is somewhere else now")) } };
            match tokio::time::timeout(Duration::from_secs(8).min(end.saturating_duration_since(Instant::now()) + Duration::from_millis(500)), dial).await {
                Ok(Ok(new)) => {
                    log::info!("connected in {:?}, {:?}", new.setup, new.route().map(|r| r.label));
                    if let Err(e) = self.hello(&new).await { log::debug!("hello: {e}"); if refused(&new) || e.kind() == io::ErrorKind::PermissionDenied { return Err(libc::EACCES); } new.conn.close(0u32.into(), b"hello"); if Instant::now() >= end { return self.lost(); } continue; }
                    *self.away.lock().unwrap() = None;
                    self.no_way.store(false, Ordering::Relaxed);
                    *c = Some(new.clone());
                    self.times.fetch_add(1, Ordering::Relaxed);
                    self.up.notify_waiters();
                    self.fresh.notify_one();
                    return Ok(new);
                }
                Ok(Err(e)) => log::debug!("connect: {e}"),
                Err(_) => log::debug!("connect: no answer"),
            }
            if Instant::now() >= end { return self.lost(); }
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    }
    /// It said that it ends: whoever waits for it finds out now.
    pub async fn leave(&self) { if let Some(c) = self.conn.lock().await.take() { c.conn.close(0u32.into(), b"gone"); } }
    pub fn moved_to(&self, addrs: Vec<SocketAddr>) { let mut a = self.addrs.lock().unwrap(); if !addrs.is_empty() && *a != addrs { *a = addrs; *self.away.lock().unwrap() = None; self.moved.notify_waiters(); } }
    /// The connection if there is one. Nobody is called.
    pub async fn live(&self) -> Option<Conn> { self.conn.lock().await.as_ref().filter(|c| c.conn.close_reason().is_none()).cloned() }
    async fn dial(&self) -> io::Result<Conn> {
        let all = self.addrs.lock().unwrap().clone();
        // At home the address answers at once. The way between two networks takes a second or two, so it is begun beside
        // that, and what is there first counts.
        let Some(far) = self.far.get() else { return if all.is_empty() { self.node.connect(self.peer).await } else { self.direct(all).await } };
        let near = async { match self.direct(all).await { Ok(c) => Ok(c), Err(e) if !far.comes().await => Err(e), Err(_) => std::future::pending().await } };
        let away = async {
            if !far.comes().await { return std::future::pending().await; }
            if far.near(&self.peer) { tokio::time::sleep(Duration::from_millis(700)).await; }
            // Just started, it doesn't know yet how it looks from outside: an offer without that leads nowhere.
            for _ in 0..15 { if self.node.local().candidates.iter().any(|c| matches!(c.kind, luma_hop_net::CandKind::Srflx)) { break; } tokio::time::sleep(Duration::from_millis(100)).await; }
            let r = self.node.connect(self.peer).await;
            if let Err(e) = &r { self.no_way.store(luma_hop_net::unreachable(e) == Some(luma_hop_net::Unreachable::NoDirectRoute), Ordering::Relaxed); }
            r
        };
        tokio::select! { r = near => r, r = away => r }
    }
    async fn direct(&self, all: Vec<SocketAddr>) -> io::Result<Conn> {
        let mut tries = tokio::task::JoinSet::new();
        for a in all { let (n, p) = (self.node.clone(), self.peer); tries.spawn(async move { n.connect_direct(p, a).await }); }
        let mut last = io::Error::from(io::ErrorKind::HostUnreachable);
        while let Some(r) = tries.join_next().await { match r { Ok(Ok(c)) => return Ok(c), Ok(Err(e)) => last = e, Err(_) => {} } }
        Err(last)
    }
    pub fn made(&self, a: &Attr) { let mut m = self.made.lock().unwrap(); if m.len() > 4096 { m.clear(); } m.insert(a.id()); }
    pub fn made_here(&self, a: &Attr) -> bool { self.made.lock().unwrap().contains(&a.id()) }
    /// Cancel: whoever waits with this file, or one in this folder, hears so at once instead of when patience ends.
    pub fn give_up(&self, path: Path) { self.quit.send_replace(path); }
    async fn given_up(&self, mut quit: tokio::sync::watch::Receiver<Path>, path: &[u8]) -> i32 {
        loop {
            if quit.changed().await.is_err() { return std::future::pending().await; }
            let file = quit.borrow_and_update();
            // GLib replaces a file by way of one beside it.
            let beside = |p: &[u8]| p.iter().rposition(|b| *b == b'/').map_or(0, |i| i + 1);
            let part = path[beside(path)..].starts_with(b".goutputstream-") && path[..beside(path)] == file[..beside(&file)];
            if part || path.strip_prefix(file.as_slice()).is_some_and(|r| r.is_empty() || r[0] == b'/') { return libc::ECANCELED; }
        }
    }
    pub fn let_go(&self, save: u64) { self.live.lock().unwrap().remove(&save); self.waits.notify_one(); }
    fn lost<T>(&self) -> Res<T> { *self.away.lock().unwrap() = Some(Instant::now()); Err(libc::EHOSTUNREACH) }
    /// First thing on a connection: what the other side may forget.
    async fn hello(&self, c: &Conn) -> io::Result<()> {
        let open = self.live.lock().unwrap().keys().copied().collect();
        let r = tokio::time::timeout(Duration::from_secs(5), self.once(c, &Req::Hello { v: VERSION, run: self.run, open, start: self.start })).await.map_err(io::Error::other)??;
        *self.door.lock().unwrap() = if let Rsp::Door(d) = r { d } else { crate::grants::Door::Open };
        if let Rsp::Door(d) = r { return Err(io::Error::new(io::ErrorKind::PermissionDenied, format!("{d:?}"))); }
        if !matches!(r, Rsp::Hello { .. }) { return Err(io::Error::other("refused")); }
        let l = std::mem::take(&mut *self.litter.lock().unwrap());
        for (path, id) in l {
            let q = Req::Change { id: rand::random(), again: true, was: Some(id), change: Change::Remove { path: path.clone(), dir: false } };
            if self.once(c, &q).await.is_err() { self.litter.lock().unwrap().push((path, id)); }
        }
        Ok(())
    }
    /// How long a change waits; looking gives up sooner.
    fn wait(&self, req: &Req) -> Duration { if matches!(req, Req::Change { .. }) { self.patience } else { self.patience.min(LOOK) } }
    pub async fn conn(&self) -> Res<Conn> { self.conn_until(Instant::now() + self.patience).await }

    async fn once(&self, c: &Conn, req: &Req) -> io::Result<Rsp> {
        let (mut tx, mut rx) = c.conn.open_bi().await.map_err(io::Error::other)?;
        send(&mut tx, req).await?;
        let _ = tx.finish();
        recv(&mut rx).await?.ok_or_else(|| io::Error::other("no answer"))
    }

    /// Asks until there is an answer or patience ends. Every request can be asked twice (`Req::Change` has its id).
    pub async fn ask(&self, req: Req) -> Res<Rsp> { let (long, patient) = (self.wait(&req), matches!(req, Req::Change { .. })); self.ask_for(req, long, patient).await }
    async fn ask_for(&self, req: Req, long: Duration, patient: bool) -> Res<Rsp> {
        let what = log::log_enabled!(log::Level::Debug).then(|| format!("{req:?}"));
        // What a copy waits for before its first byte can be called off as well. A change that takes something away can't:
        // whether it has happened must be known.
        let path = match &req { Req::Stat { path } | Req::Change { change: Change::Create { path, .. } | Change::Set { path, .. } | Change::Mkdir { path, .. }, .. } if long > LOOK => path.clone(), _ => return self.asked_and_said(req, long, patient, what).await };
        let quit = self.quit.subscribe();
        tokio::select! { r = self.asked_and_said(req, long, patient, what) => r, e = self.given_up(quit, &path) => Err(e) }
    }
    async fn asked_and_said(&self, req: Req, long: Duration, patient: bool, what: Option<String>) -> Res<Rsp> {
        let r = self.asked(req, long, patient).await;
        if let (Some(what), Err(libc::EHOSTUNREACH)) = (what, &r) { log::debug!("no answer within {long:?}: {what}"); }
        r
    }
    async fn asked(&self, mut req: Req, long: Duration, patient: bool) -> Res<Rsp> {
        let end = Instant::now() + long;
        loop {
            let c = if patient { self.conn_until(end).await? } else { self.look_until(end).await? };
            match self.once(&c, &req).await {
                Ok(Rsp::Err(libc::ENODEV)) if Instant::now() < end => { if let Req::Change { change: Change::Create { path, .. } | Change::Set { path, .. }, .. } = &req { self.say(libc::ENODEV, path); } tokio::time::sleep(Duration::from_millis(500)).await } // its drive isn't plugged in
                Ok(Rsp::Err(e)) => return Err(e),
                Ok(r) => return Ok(r),
                Err(e) if !gone(&e) => return Err(libc::EIO),
                Err(_) if Instant::now() >= end => return self.lost(),
                Err(_) => { if let Req::Change { again, .. } = &mut req { *again = true; } tokio::time::sleep(Duration::from_millis(50)).await }
            }
        }
    }
    fn say(&self, e: i32, path: &[u8]) {
        let part = |mut p: std::slice::Split<'_, u8, fn(&u8) -> bool>, last: bool| String::from_utf8_lossy(if last { p.next_back() } else { p.next() }.unwrap_or(path)).into_owned();
        let parts = || path.split((|b| *b == b'/') as fn(&u8) -> bool);
        let (what, name) = match e {
            // An app that looks for a place of its own, as the trash does: nobody asked for that file.
            libc::EPERM if crate::jail::closed(path, true) => return,
            libc::EPERM if crate::jail::fixed(path, true) => ("starts-programs", part(parts(), true)),
            libc::EPERM => ("many-changes", String::new()),
            libc::ENOSPC | libc::EDQUOT => ("full", String::from_utf8_lossy(path).into_owned()), // whole: a drive may be what is full
            libc::ENODEV => ("unplugged", part(parts(), false)),
            libc::EROFS => ("read-only", part(parts(), false)),
            _ => return,
        };
        if let Some(f) = self.says.get() { f(what, name); }
    }
    /// `was`: the file meant, as it was last seen here.
    pub async fn change(&self, change: Change, was: Option<Attr>) -> Res<Option<Attr>> {
        let was = was.map(|a| a.id());
        if let Change::Create { save, path, .. } = &change { self.live.lock().unwrap().insert(*save, path.clone()); }
        let r = self.ask(Req::Change { id: rand::random(), again: false, was, change: change.clone() }).await;
        match (&r, &change, was) {
            (Ok(Rsp::Attr(a)), Change::Create { .. }, _) => self.made(a),
            // An app clears away its own unfinished file and can't reach it: done when the device is back.
            (Err(libc::EHOSTUNREACH), Change::Remove { path, dir: false }, Some(w)) if self.made.lock().unwrap().contains(&w) => self.litter.lock().unwrap().push((path.clone(), w)),
            (Err(_), Change::Create { save, .. }, _) => self.let_go(*save),
            _ => {}
        }
        if let Err(e) = r {
            let (Change::Mkdir { path, .. } | Change::Symlink { path, .. } | Change::Remove { path, .. } | Change::Set { path, .. } | Change::Create { path, .. } | Change::Rename { from: path, .. }) = &change;
            let to = if let Change::Rename { to, .. } = &change { Some(to) } else { None };
            self.say(e, to.filter(|_| !crate::jail::fixed(path, true)).unwrap_or(path));
        }
        match r? { Rsp::Attr(a) => Ok(Some(a)), _ => Ok(None) }
    }
    /// The name of a file that is being saved right now.
    pub fn saving(&self) -> Option<String> { self.live.lock().unwrap().values().next().map(|p| String::from_utf8_lossy(p.rsplit(|b| *b == b'/').next().unwrap_or(p)).into_owned()) }
    pub async fn drives(&self) -> Res<Vec<DriveInfo>> { let long = if self.away.lock().unwrap().is_some() { Duration::from_secs(1) } else { self.patience.min(LOOK) }; match self.ask_for(Req::Drives, long, true).await? { Rsp::Drives(d) => Ok(d), _ => Err(libc::EIO) } }
    pub async fn stat(&self, path: Path) -> Res<Attr> {
        match self.ask(Req::Stat { path }).await? { Rsp::Attr(a) => Ok(a), _ => Err(libc::EIO) }
    }
    /// The same for something that is known here: whoever only wants to see it gets the old answer soon.
    pub async fn stat_known(&self, path: Path) -> Res<Attr> {
        match self.ask_for(Req::Stat { path }, Duration::from_secs(2), false).await? { Rsp::Attr(a) => Ok(a), _ => Err(libc::EIO) }
    }
    /// Somebody opens a file to save into it: that waits for the device as long as the save itself would.
    pub async fn stat_to_save(&self, path: Path) -> Res<Attr> {
        let id = rand::random();
        self.live.lock().unwrap().insert(id, path.clone());
        let _done = Waiting(self, id);
        if !self.connected() { self.waits.notify_one(); }
        match self.ask_for(Req::Stat { path }, self.patience, true).await? { Rsp::Attr(a) => Ok(a), _ => Err(libc::EIO) }
    }
    pub async fn list(&self, path: Path) -> Res<Vec<Entry>> {
        let end = Instant::now() + self.patience.min(LOOK);
        loop {
            let c = self.look_until(end).await?;
            let all = async {
                let (mut tx, mut rx) = c.conn.open_bi().await.map_err(io::Error::other)?;
                send(&mut tx, &Req::List { path: path.clone() }).await?;
                let _ = tx.finish();
                let mut all = vec![];
                loop {
                    match recv::<Rsp>(&mut rx).await? {
                        Some(Rsp::Entries(e)) if e.is_empty() => return Ok(Ok(all)),
                        Some(Rsp::Entries(e)) => all.extend(e.into_iter().filter(|e| crate::jail::good_name(&e.name))),
                        Some(Rsp::Err(e)) => return Ok(Err(e)),
                        _ => return Err(io::Error::other("cut")),
                    }
                }
            };
            match all.await { Ok(r) => return r, Err::<_, io::Error>(_) if Instant::now() < end => tokio::time::sleep(Duration::from_millis(50)).await, Err(_) => return self.lost() }
        }
    }
    /// Small files of `dir`, whole, given to `f` as they arrive. Best effort: what doesn't come is read the usual way.
    pub async fn smalls(&self, dir: Path, names: Vec<Vec<u8>>, f: impl Fn(&[u8], Attr, Bytes)) {
        let Ok(c) = self.look_until(Instant::now() + LOOK).await else { return };
        let _ = async {
            let (mut tx, mut rx) = c.conn.open_bi().await.map_err(io::Error::other)?;
            send(&mut tx, &Req::Smalls { dir, names: names.clone() }).await?;
            let _ = tx.finish();
            for n in &names {
                match recv::<Rsp>(&mut rx).await? {
                    Some(Rsp::Small(a)) if a.size <= SMALL => { let mut b = vec![0; a.size as usize]; rx.read_exact(&mut b).await.map_err(io::Error::other)?; f(n, a, b.into()); }
                    Some(Rsp::Err(_)) => {}
                    _ => return Err(io::Error::other("cut")),
                }
            }
            Ok::<_, io::Error>(())
        }.await;
    }
    /// Answers the door: with the other device's password, or None after a finger, face or PIN here.
    pub async fn knock(&self, password: Option<Vec<u8>>) -> io::Result<crate::grants::Door> {
        let dial = self.dial();
        let c = tokio::time::timeout(LOOK, dial).await.map_err(io::Error::other)??;
        let hello = Req::Hello { v: VERSION, run: self.run, open: self.live.lock().unwrap().keys().copied().collect(), start: self.start };
        let mut r = self.once(&c, &hello).await?;
        if matches!(r, Rsp::Door(_)) { r = self.once(&c, &match password { Some(password) => Req::Password { password }, None => Req::Confirmed }).await?; }
        c.conn.close(0u32.into(), b"done");
        // The connection that was thrown out is history now, and whoever asks next needn't believe that nobody is there.
        if matches!(r, Rsp::Door(crate::grants::Door::Open) | Rsp::Hello { .. }) { *self.away.lock().unwrap() = None; self.leave().await; }
        match r { Rsp::Door(d) => Ok(d), Rsp::Hello { .. } => Ok(crate::grants::Door::Open), Rsp::Err(e) => Err(io::Error::from_raw_os_error(e)), _ => Err(bad("answer")) }
    }
    pub fn connected(&self) -> bool { self.conn.try_lock().is_ok_and(|c| c.as_ref().is_some_and(|c| c.conn.close_reason().is_none())) }
}

/// A save that hasn't begun: over also when its app is ended.
struct Waiting<'a>(&'a Link, u64);
impl Drop for Waiting<'_> { fn drop(&mut self) { self.0.let_go(self.1); } }

/// The file somebody opened.
#[derive(Clone)]
pub struct Source { pub path: Path, pub dev: u64, pub ino: u64, pub save: Option<u64> }

/// `patient`: somebody is in the middle of it. Who only begins hears soon that the device is away.
async fn start(link: &Link, s: &Source, off: u64, len: u64, end: Instant, patient: bool) -> Res<Result<(luma_hop_net::quinn::RecvStream, Attr), ()>> {
    let c = if patient { link.conn_until(end).await? } else { link.look_until(end).await? };
    let go = async {
        let (mut tx, mut rx) = c.conn.open_bi().await.map_err(io::Error::other)?;
        send(&mut tx, &Req::Read { path: s.path.clone(), dev: s.dev, ino: s.ino, save: s.save, off, len }).await?;
        let _ = tx.finish();
        let r = recv::<Rsp>(&mut rx).await?.ok_or_else(|| io::Error::other("no answer"))?;
        Ok::<_, io::Error>((r, rx))
    };
    match go.await { Ok((Rsp::Err(libc::ENODEV), _)) if Instant::now() < end => { tokio::time::sleep(Duration::from_millis(500)).await; Ok(Err(())) } Ok((Rsp::Attr(a), rx)) => Ok(Ok((rx, a))), Ok((Rsp::Err(e), _)) => Err(e), Ok(_) => Err(libc::EIO), Err(_) => Ok(Err(())) }
}

/// One piece, for reading here and there.
pub async fn read_once(link: &Link, s: &Source, off: u64, len: usize) -> Res<Vec<u8>> {
    let end = Instant::now() + link.patience;
    while Instant::now() < end {
        let Ok((mut rx, _)) = start(link, s, off, len as u64, end, s.save.is_some()).await? else { tokio::time::sleep(Duration::from_millis(50)).await; continue };
        match rx.read_to_end(len).await {
            Ok(b) => return Ok(b),
            Err(luma_hop_net::quinn::ReadToEndError::Read(luma_hop_net::quinn::ReadError::Reset(_))) => return Err(libc::EIO),
            Err(_) => continue,
        }
    }
    link.lost()
}

#[derive(Default)]
struct Ahead { from: u64, to: u64, /// With their offsets, in order: packets, so there are thousands.
               pieces: VecDeque<(u64, Bytes)>, eof: bool, err: Option<i32>, pos: u64, window: u64, /// Nobody is woken before this much is here.
               want: u64 }

/// Reads on ahead of somebody who reads in order.
pub struct Reader { st: Arc<(Mutex<Ahead>, Notify, Notify)>, task: tokio::task::JoinHandle<()> }

impl Drop for Reader { fn drop(&mut self) { self.task.abort(); } }

impl Reader {
    pub fn new(link: Arc<Link>, src: Source, off: u64) -> Reader {
        let st = Arc::new((Mutex::new(Ahead { from: off, to: off, pos: off, window: AHEAD_MIN, ..Default::default() }), Notify::new(), Notify::new()));
        let (s, quit) = (st.clone(), link.quit.subscribe());
        let task = tokio::spawn(async move {
            let r = tokio::select! { r = fill(&link, &src, &s) => r, e = link.given_up(quit, &src.path) => Err(e) };
            let mut a = s.0.lock().unwrap();
            match r { Ok(()) => a.eof = true, Err(e) => a.err = Some(e) }
            drop(a);
            s.1.notify_waiters();
        });
        Reader { st, task }
    }
    pub fn covers(&self, off: u64) -> bool {
        let a = self.st.0.lock().unwrap();
        a.err.is_none() && off >= a.from && off <= a.to + AHEAD_MIN
    }
    pub async fn read(&self, off: u64, len: usize) -> Res<Vec<u8>> {
        let end = off + len as u64;
        loop {
            let more = self.st.1.notified();
            tokio::pin!(more);
            more.as_mut().enable();
            {
                let mut a = self.st.0.lock().unwrap();
                if end > a.pos {
                    a.pos = end;
                    let read = a.pos.saturating_sub(a.from);
                    if read * 2 > a.window { a.window = (a.window * 2).min(AHEAD_MAX); }
                    self.st.2.notify_one();
                }
                if a.to >= end || a.eof {
                    let mut out = Vec::with_capacity(len);
                    for (at, p) in a.pieces.range(a.pieces.partition_point(|(at, p)| at + p.len() as u64 <= off)..) {
                        if *at >= end { break; }
                        let (s, e) = (off.max(*at), end.min(at + p.len() as u64));
                        out.extend_from_slice(&p[(s - at) as usize..(e - at) as usize]);
                    }
                    return Ok(out);
                }
                if let Some(e) = a.err { return Err(e); }
                a.want = if a.want > a.to { a.want.min(end) } else { end };
            }
            more.await;
        }
    }
}

async fn fill(link: &Link, src: &Source, st: &(Mutex<Ahead>, Notify, Notify)) -> Res<()> {
    let mut at = st.0.lock().unwrap().from;
    // Opening is looking: only who has begun to read waits for the rest.
    let mut end = Instant::now() + link.patience.min(LOOK);
    let mut first: Option<Attr> = None;
    let src_from = at;
    let mut pace = (Instant::now(), at);
    loop {
        let Ok((mut rx, a)) = start(link, src, at, u64::MAX - at, end, at > src_from).await? else {
            if Instant::now() > end { return link.lost(); }
            tokio::time::sleep(Duration::from_millis(50)).await; continue };
        // Half of one version and half of the next is worse than an error.
        if src.save.is_none() && first.get_or_insert(a).mtime != a.mtime { return Err(libc::ESTALE); }
        loop {
            loop { // no further ahead than the window
                let go = st.2.notified();
                { let a = st.0.lock().unwrap(); if a.to < a.pos + a.window { break; } }
                go.await;
                pace = (Instant::now(), at); // it waited for the reader, not for the line
            }
            let mut some: [Bytes; 64] = std::array::from_fn(|_| Bytes::new());
            match rx.read_chunks(&mut some).await {
                Ok(Some(n)) => {
                    let mut a = st.0.lock().unwrap();
                    for b in &mut some[..n] { let b = std::mem::take(b); let l = b.len() as u64; a.pieces.push_back((at, b)); at += l; }
                    a.to = at;
                    let t = pace.0.elapsed();
                    if t > Duration::from_secs(1) { link.pace.store((((at - pace.1) as f64 / t.as_secs_f64()) as u64).max(1), Ordering::Relaxed); pace = (Instant::now(), at); }
                    let behind = a.pos.saturating_sub(BEHIND);
                    while a.pieces.front().is_some_and(|(o, p)| o + p.len() as u64 <= behind) { let (o, p) = a.pieces.pop_front().unwrap(); a.from = o + p.len() as u64; }
                    let wake = a.to >= a.want;
                    drop(a);
                    if wake { st.1.notify_waiters(); }
                    end = Instant::now() + if at - src_from > FAR { FAR_WAITS.max(link.patience) } else { link.patience };
                }
                Ok(None) => return Ok(()),
                Err(luma_hop_net::quinn::ReadError::Reset(c)) if c != 3u32.into() => return Err(libc::EIO),
                Err(_) => break, // the connection: from here again
            }
        }
    }
}

struct Queue {
    /// Everything the other device might still lose.
    ops: VecDeque<(Op, Bytes)>, bytes: usize, next: u64, acked: u64, safe: u64, err: Option<i32>, closed: bool,
    /// The file as of the last answered `Finish`, which was `fin`.
    last: Option<Attr>, fin: u64, base: Option<Attr>, kept_as: Option<Vec<u8>>, done: u64, wrote: bool,
}

/// A save under way.
/// `finish` had nothing to do.
pub const NOTHING_YET: i32 = -1;
pub struct Writer { pub id: u64, whole: bool, q: Arc<(Mutex<Queue>, Notify, Notify)> }

impl Drop for Writer { fn drop(&mut self) { self.q.0.lock().unwrap().closed = true; self.q.1.notify_one(); } }

impl Writer {
    pub fn new(link: Arc<Link>, id: u64, path: Path, whole: bool, base: Option<Attr>) -> Writer {
        let q = Arc::new((Mutex::new(Queue { ops: VecDeque::new(), bytes: 0, next: 0, acked: 0, safe: 0, err: None, closed: false, last: None, fin: 0, base, kept_as: None, done: 0, wrote: false }), Notify::new(), Notify::new()));
        let s = q.clone();
        link.live.lock().unwrap().insert(id, path.clone());
        let quit = link.quit.subscribe();
        tokio::spawn(async move {
            if let Err(e) = tokio::select! { r = push(&link, id, &path, whole, &s) => r, e = link.given_up(quit, &path) => Err(e) } {
                link.say(e, &path);
                let e = { let mut q = s.0.lock().unwrap(); q.ops.clear(); q.bytes = 0; *q.err.get_or_insert(e) };
                log::warn!("a save ended without being complete: {}", io::Error::from_raw_os_error(e));
            }
            link.let_go(id);
            s.2.notify_waiters();
            // Away it hears so with the first words when it's back, which name the saves that go on.
            let called_off = s.0.lock().unwrap().err == Some(libc::ECANCELED);
            if called_off { let _ = link.ask_for(Req::Never { save: id }, LOOK, false).await; }
        });
        Writer { id, whole, q }
    }
    /// The file is meant to be there even if nothing is written: a close ends the save.
    pub fn begun(&self) { self.q.0.lock().unwrap().wrote = true; }
    async fn until<T>(&self, mut f: impl FnMut(&mut Queue) -> Option<Res<T>>) -> Res<T> {
        loop {
            let news = self.q.2.notified();
            tokio::pin!(news);
            news.as_mut().enable();
            if let Some(r) = f(&mut self.q.0.lock().unwrap()) { return r; }
            news.await;
        }
    }
    pub async fn add(&self, what: What, data: Bytes) -> Res<u64> {
        self.until(|q| {
            if let Some(e) = q.err { return Some(Err(e)); }
            if q.bytes >= UNSAFE && matches!(what, What::Data { .. }) { return None; }
            q.next += 1;
            q.wrote |= matches!(what, What::Data { .. });
            q.bytes += data.len();
            q.ops.push_back((Op { seq: q.next, what }, data.clone()));
            self.q.1.notify_one();
            Some(Ok(q.next))
        }).await
    }
    /// Until everything written so far is the file there. Under which name, when it isn't the one asked for.
    pub async fn finish(&self, sync: bool, last: bool) -> Res<(Attr, Option<Vec<u8>>)> {
        // Closed twice without a change in between: that answer still holds.
        if let Some(r) = { let q = self.q.0.lock().unwrap(); if q.err.is_none() && !sync && q.fin > 0 && q.fin == q.next { q.last.map(|a| (a, q.kept_as.clone())) } else { None } } { return Ok(r); }
        // A shell that starts a program with `> file` closes its own copy of it before the first byte: the save has not
        // begun yet and must not end. The last close (fs.rs, release) ends it.
        if !sync && !last && { let q = self.q.0.lock().unwrap(); q.fin == 0 && self.whole && !q.wrote } { self.arrived().await?; return Err(NOTHING_YET); }
        let seq = self.add(What::Finish { sync }, Bytes::new()).await?;
        self.until(|q| if let Some(e) = q.err { Some(Err(e)) } else if q.fin >= seq { Some(q.last.ok_or(libc::EIO).map(|a| (a, q.kept_as.clone()))) } else { None }).await
    }
    /// Until everything written so far has arrived. The file there stays the old one.
    pub async fn arrived(&self) -> Res<()> {
        let seq = self.q.0.lock().unwrap().next;
        self.until(|q| if let Some(e) = q.err { Some(Err(e)) } else if q.acked >= seq { Some(Ok(())) } else { None }).await
    }
}

fn answer(q: &mut Queue, r: Rsp) {
    if matches!(r, Rsp::Err(libc::ENODEV)) { return; } // the drive was pulled out: the stream ends, and the save goes on when it's back
    let Rsp::Done { seq, safe, attr, kept_as } = r else { q.err.get_or_insert(if let Rsp::Err(e) = r { e } else { libc::EIO }); return };
    (q.acked, q.safe) = (q.acked.max(seq), q.safe.max(safe));
    if let (Some(a), Some(f)) = (attr, q.ops.iter().rev().find(|(o, _)| o.seq <= seq && matches!(o.what, What::Finish { .. })).map(|(o, _)| o.seq)) {
        if f > q.fin { (q.last, q.base, q.fin, q.safe) = (Some(a), Some(a), f, q.safe.max(f)); }
    }
    if kept_as.is_some() { q.kept_as = kept_as; }
    while q.ops.front().is_some_and(|(o, _)| o.seq <= q.safe) { let (_, d) = q.ops.pop_front().unwrap(); q.bytes -= d.len(); q.done += d.len() as u64; }
}

async fn push(link: &Link, id: u64, path: &Path, whole: bool, st: &Arc<(Mutex<Queue>, Notify, Notify)>) -> Res<()> {
    let mut end = Instant::now() + link.patience;
    let mut anew = true;
    { // a small file is complete a moment after it was begun: then all of it goes in one trip
        let until = tokio::time::Instant::now() + Duration::from_millis(15);
        loop {
            let more = st.1.notified();
            { let q = st.0.lock().unwrap(); if q.closed || q.bytes > 64 << 10 || q.ops.iter().any(|(o, _)| matches!(o.what, What::Finish { .. })) { break; } }
            if tokio::time::timeout_at(until, more).await.is_err() { break; }
        }
    }
    loop {
        let mut early = 0;
        // An app that has gone away with nothing left to answer: the other side needs to know, but nobody waits.
        { let q = st.0.lock().unwrap(); if q.closed && q.acked >= q.next { return Ok(()); } }
        let c = link.conn_until(end).await?;
        let once = async {
            let (mut tx, mut rx) = c.conn.open_bi().await.map_err(io::Error::other)?;
            let (from, fin, base, whole) = { let q = st.0.lock().unwrap(); let from = q.ops.front().map_or(q.next, |(o, _)| o.seq - 1);
                let fin = q.ops.iter().find(|(o, _)| matches!(o.what, What::Finish { .. })).map(|(o, _)| o.seq);
                // After the first finish it is an edit in place; that can start over only from there.
                (from, fin, if q.fin == from { q.base } else { None }, whole && q.fin == 0) };
            send(&mut tx, &Req::Write { save: id, path: path.clone(), whole, base, from, fin }).await?;
            // A new save has nothing to go on with there: its first bytes don't wait for the answer, a trip saved.
            if from == 0 && std::mem::take(&mut anew) {
                let some: Vec<_> = { let q = st.0.lock().unwrap(); let mut n = 0; q.ops.iter().take_while(|(_, d)| { n += d.len(); n <= 256 << 10 }).cloned().collect() };
                for (op, data) in &some { let mut f = encode(op); f.extend_from_slice(data); tx.write_all(&f).await.map_err(io::Error::other)?; early = op.seq; }
            }
            let first = recv::<Rsp>(&mut rx).await?.ok_or_else(|| io::Error::other("no answer"))?;
            let mut sent = match &first { Rsp::Done { seq, .. } => (*seq).max(early), Rsp::Err(libc::ENODEV) => { link.say(libc::ENODEV, path); tokio::time::sleep(Duration::from_millis(500)).await; return Err(io::Error::other("its drive isn't plugged in")) } Rsp::Err(e) => return Ok(Err(*e)), _ => return Ok(Err(libc::EIO)) };
            { // what the other side no longer has must still be here
                let mut q = st.0.lock().unwrap();
                if sent < from { log::debug!("save {id:x}: safe up to {from} here, {sent} there"); return Ok(Err(libc::ESTALE)); }
                answer(&mut q, first);
            }
            st.2.notify_waiters();
            let s = st.clone();
            let acks = Aborting(tokio::spawn(async move {
                while let Ok(Some(r)) = recv::<Rsp>(&mut rx).await { let gone = matches!(r, Rsp::Err(libc::ENODEV)); answer(&mut s.0.lock().unwrap(), r); s.2.notify_waiters(); if gone { break; } }
            }));
            loop {
                let more = st.1.notified();
                let (next, closed) = { let q = st.0.lock().unwrap(); if let Some(e) = q.err { return Ok(Err(e)); }
                    let i = q.ops.front().map_or(0, |(o, _)| (sent + 1).saturating_sub(o.seq) as usize); (q.ops.get(i).filter(|(o, _)| o.seq > sent).cloned(), q.closed) };
                match next {
                    Some((op, data)) => {
                        let mut f = encode(&op);
                        if data.len() < 65536 { f.extend_from_slice(&data); tx.write_all(&f).await.map_err(io::Error::other)?; }
                        else { tx.write_all(&f).await.map_err(io::Error::other)?; tx.write_chunk(data).await.map_err(io::Error::other)?; }
                        sent = op.seq;
                    }
                    None if closed => { let _ = tx.finish(); let _ = acks.wait().await; return if st.0.lock().unwrap().acked >= sent { Ok(Ok(())) } else { Err(io::Error::other("cut")) }; }
                    None => tokio::select! { _ = more => {}, _ = st.2.notified() => {}, _ = c.conn.closed() => return Err(io::Error::other("cut")), _ = tx.stopped() => return Err(io::Error::other("its drive was pulled out")) },
                }
            }
        };
        let was = st.0.lock().unwrap().acked;
        match once.await {
            Ok(r) => return r,
            Err::<_, io::Error>(e) => { let q = st.0.lock().unwrap(); if let Some(e) = q.err { return Err(e); }
                link.waits.notify_one();
                log::info!("a save was cut ({e}), {} bytes not safe there yet: going on when the device is back", q.bytes);
                // Counted from the last sign of progress.
                if q.acked > was { end = Instant::now() + if q.done > FAR { FAR_WAITS.max(link.patience) } else { link.patience }; } }
        }
        if Instant::now() > end { return link.lost(); }
        if c.conn.close_reason().is_none() { tokio::time::sleep(Duration::from_millis(50)).await; }
    }
}

struct Aborting(tokio::task::JoinHandle<()>);
impl Aborting { async fn wait(mut self) { let _ = (&mut self.0).await; } }
impl Drop for Aborting { fn drop(&mut self) { self.0.abort(); } }
