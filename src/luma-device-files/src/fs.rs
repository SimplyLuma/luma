// SPDX-License-Identifier: Apache-2.0
//! The other device as a folder here (FUSE). Only this person can see the mount: no allow_other.
use crate::client::*;
use crate::proto::{Attr, Change, Entry, Kind, Path, Req, Rsp, What};
use bytes::Bytes;
use fuser::*;
use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// Without change notices an answer is good this long; with them until the other device says it changed. The kernel
/// asks us again after `TTL` in any case, and gets the answer from memory.
const TTL: Duration = Duration::from_secs(1);
const TTL_WATCHED: Duration = Duration::from_secs(60);

struct Node { parent: u64, name: Vec<u8>, looked: u64, attr: Option<(Attr, Instant)>, /// Which file it was when last seen, kept when `attr` is out of date.
              was: Option<Attr>, /// Version the page cache holds.
              cached: Option<Attr>, writer: Option<Arc<Writer>>, writers: u32, size: Option<u64> }

#[derive(Default)]
struct Tree { nodes: HashMap<u64, Node>, by: HashMap<(u64, Vec<u8>), u64>, next: u64 }

impl Tree {
    fn path(&self, mut i: u64) -> Path {
        let mut parts = vec![];
        while i != 1 { let Some(n) = self.nodes.get(&i) else { break }; parts.push(&n.name[..]); i = n.parent; }
        parts.reverse();
        parts.join(&b'/')
    }
    fn child(&self, p: u64, name: &OsStr) -> Path {
        let mut d = self.path(p);
        if !d.is_empty() { d.push(b'/'); }
        d.extend(name.as_bytes());
        d
    }
    fn put(&mut self, p: u64, name: &[u8], a: Attr, looked: bool) -> u64 {
        let i = match self.by.get(&(p, name.to_vec())) {
            Some(i) => *i,
            None => { self.next += 1; let i = self.next; self.by.insert((p, name.to_vec()), i);
                      self.nodes.insert(i, Node { parent: p, name: name.to_vec(), looked: 0, attr: None, was: None, cached: None, writer: None, writers: 0, size: None }); i }
        };
        let n = self.nodes.get_mut(&i).unwrap();
        (n.attr, n.was) = (Some((a, Instant::now())), Some(a));
        if looked { n.looked += 1; }
        i
    }
    fn drop_name(&mut self, p: u64, name: &[u8]) { if let Some(i) = self.by.remove(&(p, name.to_vec())) { if let Some(n) = self.nodes.get_mut(&i) { n.attr = None; } } }
    fn find(&self, path: &[u8]) -> Option<u64> {
        if path.is_empty() { return Some(1); }
        path.split(|b| *b == b'/').try_fold(1, |p, n| self.by.get(&(p, n.to_vec())).copied())
    }
}

struct Open { src: Source, readers: Vec<Arc<Reader>>, expect: u64, write: bool, append: bool }

pub struct Shared { link: Arc<Link>, tree: Mutex<Tree>, open: Mutex<HashMap<u64, Arc<Mutex<Open>>>>, dirs: Mutex<HashMap<u64, Arc<Vec<Entry>>>>, next: std::sync::atomic::AtomicU64,
                    watched: std::sync::atomic::AtomicBool, uid: u32, gid: u32 }

pub struct Fs { s: Arc<Shared>, rt: tokio::runtime::Handle }

impl Fs {
    pub fn new(link: Arc<Link>, rt: tokio::runtime::Handle) -> Fs {
        let mut t = Tree { next: 1, ..Default::default() };
        t.nodes.insert(1, Node { parent: 1, name: vec![], looked: 1, attr: None, was: None, cached: None, writer: None, writers: 0, size: None });
        Fs { rt, s: Arc::new(Shared { link, tree: Mutex::new(t), open: Default::default(), dirs: Default::default(), next: 1.into(), watched: false.into(),
             uid: rustix::process::getuid().as_raw(), gid: rustix::process::getgid().as_raw() }) }
    }
    pub fn shared(&self) -> Arc<Shared> { self.s.clone() }
}

/// Listens for changes made on the other device and drops what is remembered of them.
pub async fn watch(s: Arc<Shared>, n: Notifier) {
    use std::sync::atomic::Ordering::Relaxed;
    loop {
        s.link.up.notified().await;
        let Ok(c) = s.link.conn().await else { continue };
        let run = async {
            let (mut tx, mut rx) = c.conn.open_bi().await.map_err(std::io::Error::other)?;
            crate::proto::send(&mut tx, &Req::Events).await?;
            while let Some(r) = crate::proto::recv::<Rsp>(&mut rx).await? {
                match r {
                    Rsp::Ok => s.watched.store(true, Relaxed),
                    Rsp::Changed { dir, name } => {
                        let hit = { let mut t = s.tree.lock().unwrap();
                                    t.find(&dir).map(|p| { let i = t.by.get(&(p, name.clone())).copied(); if let Some(n) = i.and_then(|i| t.nodes.get_mut(&i)) { if n.writers == 0 { n.attr = None; } } (p, i) }) };
                        if let Some((p, i)) = hit {
                            // Only what never waits in the kernel. Names and pages would: for a lock that an app's request
                            // holds until we answer it, and if we were killed then, it would hang for good.
                            if let Some(i) = i { let _ = n.inval_inode(i, -1, 0); }
                            let _ = n.inval_inode(p, -1, 0);
                        }
                    }
                    _ => break,
                }
            }
            Ok::<_, std::io::Error>(())
        };
        let _ = run.await;
        s.watched.store(false, Relaxed);
    }
}

impl Shared {
    fn ttl(&self) -> Duration { if self.watched.load(std::sync::atomic::Ordering::Relaxed) { TTL_WATCHED } else { TTL } }
    fn show(&self, i: u64, a: &Attr) -> FileAttr {
        let t = |(s, n): (i64, u32)| if s >= 0 { UNIX_EPOCH + Duration::new(s as u64, n.min(999_999_999)) } else { UNIX_EPOCH };
        FileAttr { ino: i, size: a.size, blocks: a.blocks, atime: t(a.mtime), mtime: t(a.mtime), ctime: t(a.mtime), crtime: t(a.mtime),
            kind: match a.kind { Kind::File => FileType::RegularFile, Kind::Dir => FileType::Directory, Kind::Link => FileType::Symlink },
            perm: a.mode, nlink: 1, uid: self.uid, gid: self.gid, rdev: 0, blksize: 1 << 20, flags: 0 }
    }
    async fn stat(&self, i: u64) -> Res<Attr> {
        // The folder itself is always there, whether or not the device is: looking at it must not wait.
        if i == 1 { return Ok(Attr { kind: Kind::Dir, mode: 0o700, size: 0, blocks: 0, mtime: (0, 0), dev: 0, ino: 1 }); }
        let (path, have, size) = { let t = self.tree.lock().unwrap(); let n = t.nodes.get(&i).ok_or(libc::ENOENT)?; (t.path(i), n.attr, n.size) };
        let mut a = match have { Some((a, at)) if at.elapsed() < self.ttl() || size.is_some() => a, _ => { let a = self.link.stat(path).await?; self.remember(i, a); a } };
        if let Some(s) = size { a.size = s; }
        Ok(a)
    }
    fn remember(&self, i: u64, a: Attr) { if let Some(n) = self.tree.lock().unwrap().nodes.get_mut(&i) { (n.attr, n.was) = (Some((a, Instant::now())), Some(a)); } }
    async fn lookup(&self, p: u64, name: &OsStr) -> Res<(u64, Attr)> {
        let (path, have) = { let mut t = self.tree.lock().unwrap(); let i = t.by.get(&(p, name.as_bytes().to_vec())).copied();
            let ttl = self.ttl();
            let have = i.and_then(|i| { let n = t.nodes.get_mut(&i)?; let (mut a, at) = n.attr?; if at.elapsed() < ttl || n.size.is_some() { n.looked += 1; if let Some(s) = n.size { a.size = s; } Some((i, a)) } else { None } });
            (t.child(p, name), have) };
        if let Some(h) = have { return Ok(h); }
        match self.link.stat(path).await {
            Ok(a) => Ok((self.tree.lock().unwrap().put(p, name.as_bytes(), a, true), a)),
            // The device is away, and an app wants to clear up what it made there: it has to find the name for that.
            Err(libc::EHOSTUNREACH) => { let mut t = self.tree.lock().unwrap(); let i = t.by.get(&(p, name.as_bytes().to_vec())).copied();
                i.and_then(|i| { let n = t.nodes.get_mut(&i)?; let a = n.was?; if !self.link.made_here(&a) { return None; } n.looked += 1; Some((i, a)) }).ok_or(libc::EHOSTUNREACH) }
            Err(e) => { if e == libc::ENOENT { self.tree.lock().unwrap().drop_name(p, name.as_bytes()); } Err(e) }
        }
    }
    fn new_open(&self, src: Source, flags: i32) -> u64 {
        let fh = self.next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        self.open.lock().unwrap().insert(fh, Arc::new(Mutex::new(Open { src, readers: vec![], expect: 0, write: flags & libc::O_ACCMODE != libc::O_RDONLY, append: flags & libc::O_APPEND != 0 })));
        fh
    }
    /// The save this file has under way, started when there is none.
    fn writer(&self, i: u64, whole: bool) -> Res<Arc<Writer>> { self.writer_as(i, whole, rand::random()) }
    fn writer_as(&self, i: u64, whole: bool, id: u64) -> Res<Arc<Writer>> {
        let mut t = self.tree.lock().unwrap();
        let path = t.path(i);
        let n = t.nodes.get_mut(&i).ok_or(libc::ENOENT)?;
        if let Some(w) = &n.writer { return Ok(w.clone()); }
        let w = Arc::new(Writer::new(self.link.clone(), id, path, whole, n.attr.map(|a| a.0)));
        n.writer = Some(w.clone());
        n.size = Some(if whole { 0 } else { n.attr.map_or(0, |a| a.0.size) });
        Ok(w)
    }
    async fn finish(&self, i: u64, sync: bool, last: bool) -> Res<Option<Attr>> {
        let Some(w) = self.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.writer.clone()) else { return Ok(None) };
        let (a, other) = match w.finish(sync, last).await { Err(NOTHING_YET) => return Ok(None), r => r? };
        if let Some(o) = other { log::warn!("the file had been changed there: this save is {:?}", OsString::from_vec(o)); }
        let was = self.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.was);
        if was.is_some_and(|w| self.link.made_here(&w)) { self.link.made(&a); }
        self.remember(i, a);
        Ok(Some(a))
    }
}

fn mt(t: TimeOrNow) -> (i64, u32) {
    let d = match t { TimeOrNow::SpecificTime(t) => t, TimeOrNow::Now => SystemTime::now() }.duration_since(UNIX_EPOCH).unwrap_or_default();
    (d.as_secs() as i64, d.subsec_nanos())
}

/// Somebody ended the app while it waits for a device that is away. The kernel would let it wait to the end: its request
/// gives up instead (a reply that is dropped answers EIO).
async fn ended(pid: u32) {
    loop {
        tokio::time::sleep(Duration::from_millis(500)).await;
        let Ok(s) = std::fs::read_to_string(format!("/proc/{pid}/status")) else { return };
        let kill = s.lines().filter(|l| l.starts_with("SigPnd:") || l.starts_with("ShdPnd:")).any(|l| u64::from_str_radix(l[7..].trim(), 16).is_ok_and(|m| m >> 8 & 1 == 1));
        let exiting = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok().and_then(|s| s.rsplit(')').next()?.split_whitespace().nth(6)?.parse::<u64>().ok()).is_some_and(|f| f & 4 != 0);
        if kill || exiting { return; }
    }
}
macro_rules! go { ($self:ident, $r:ident, $s:ident, $body:block) => {{ let $s = $self.s.clone(); let pid = $r.pid();
    $self.rt.spawn(async move { let what = async move $body; if pid == 0 { what.await } else { tokio::select! { biased; _ = what => {}, _ = ended(pid) => {} } } }); }}; }

impl Filesystem for Fs {
    fn init(&mut self, _r: &Request<'_>, c: &mut KernelConfig) -> Result<(), i32> {
        use consts::*;
        for f in [FUSE_ASYNC_READ, FUSE_ATOMIC_O_TRUNC, FUSE_BIG_WRITES, FUSE_PARALLEL_DIROPS, FUSE_DO_READDIRPLUS, FUSE_READDIRPLUS_AUTO, FUSE_ASYNC_DIO, FUSE_MAX_PAGES, FUSE_AUTO_INVAL_DATA] { let _ = c.add_capabilities(f.into()); }
        let _ = c.set_max_write(1 << 20);
        let _ = c.set_max_readahead(1 << 20);
        let _ = c.set_max_background(64);
        Ok(())
    }
    fn lookup(&mut self, r: &Request<'_>, p: u64, name: &OsStr, reply: ReplyEntry) {
        let name = name.to_owned();
        go!(self, r, s, { match s.lookup(p, &name).await { Ok((i, a)) => reply.entry(&TTL, &s.show(i, &a), 0), Err(e) => reply.error(e) } })
    }
    fn forget(&mut self, _r: &Request<'_>, i: u64, n: u64) {
        let mut t = self.s.tree.lock().unwrap();
        if i == 1 { return; }
        let gone = t.nodes.get_mut(&i).is_some_and(|x| { x.looked = x.looked.saturating_sub(n); x.looked == 0 && x.writers == 0 });
        if gone && !t.nodes.values().any(|x| x.parent == i) { // rare for folders, cheap for files
            let n = t.nodes.remove(&i).unwrap();
            if t.by.get(&(n.parent, n.name.clone())) == Some(&i) { t.by.remove(&(n.parent, n.name)); }
        }
    }
    fn getattr(&mut self, r: &Request<'_>, i: u64, _fh: Option<u64>, reply: ReplyAttr) {
        go!(self, r, s, { match s.stat(i).await { Ok(a) => reply.attr(&TTL, &s.show(i, &a)), Err(e) => reply.error(e) } })
    }
    fn setattr(&mut self, r: &Request<'_>, i: u64, mode: Option<u32>, _u: Option<u32>, _g: Option<u32>, size: Option<u64>, _a: Option<TimeOrNow>, m: Option<TimeOrNow>,
               _c: Option<SystemTime>, fh: Option<u64>, _cr: Option<SystemTime>, _ch: Option<SystemTime>, _b: Option<SystemTime>, _f: Option<u32>, reply: ReplyAttr) {
        go!(self, r, s, {
            let r = async {
                let mut size = size;
                let busy = s.tree.lock().unwrap().nodes.get(&i).is_some_and(|n| n.writer.is_some());
                if let (Some(n), true) = (size, busy || fh.is_some()) {
                    let w = s.writer(i, n == 0)?;
                    w.add(What::Size(n), Bytes::new()).await?;
                    if let Some(x) = s.tree.lock().unwrap().nodes.get_mut(&i) { x.size = Some(n); }
                    size = None;
                }
                let mode = mode.map(|m| m as u16 & 0o777);
                let mtime = m.map(mt);
                let w = s.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.writer.clone());
                if let Some(w) = w { // part of the save: it doesn't end here
                    if let Some(m) = mode { w.add(What::Mode(m), Bytes::new()).await?; }
                    if let Some(t) = mtime { w.add(What::Time(t), Bytes::new()).await?; }
                    if let Some((a, _)) = s.tree.lock().unwrap().nodes.get_mut(&i).and_then(|n| n.attr.as_mut()) { if let Some(m) = mode { a.mode = m; } if let Some(t) = mtime { a.mtime = t; } }
                } else if mode.is_some() || size.is_some() || mtime.is_some() {
                    let path = s.tree.lock().unwrap().path(i);
                    if let Some(a) = s.link.change(Change::Set { path, mode, size, mtime }, None).await? { s.remember(i, a); }
                }
                s.stat(i).await
            }.await;
            match r { Ok(a) => reply.attr(&TTL, &s.show(i, &a)), Err(e) => reply.error(e) }
        })
    }
    fn readlink(&mut self, r: &Request<'_>, i: u64, reply: ReplyData) {
        go!(self, r, s, { let path = s.tree.lock().unwrap().path(i); match s.link.ask(Req::Readlink { path }).await { Ok(Rsp::Link(l)) => reply.data(&l), Ok(_) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
    fn mkdir(&mut self, r: &Request<'_>, p: u64, name: &OsStr, mode: u32, _u: u32, reply: ReplyEntry) {
        let name = name.to_owned();
        go!(self, r, s, { let path = s.tree.lock().unwrap().child(p, &name);
            match s.link.change(Change::Mkdir { path, mode: mode as u16 & 0o777 }, None).await { Ok(Some(a)) => { let i = s.tree.lock().unwrap().put(p, name.as_bytes(), a, true); reply.entry(&TTL, &s.show(i, &a), 0) } Ok(None) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
    fn symlink(&mut self, r: &Request<'_>, p: u64, name: &OsStr, target: &std::path::Path, reply: ReplyEntry) {
        let (name, target) = (name.to_owned(), target.as_os_str().as_bytes().to_vec());
        go!(self, r, s, { let path = s.tree.lock().unwrap().child(p, &name);
            match s.link.change(Change::Symlink { path, target }, None).await { Ok(Some(a)) => { let i = s.tree.lock().unwrap().put(p, name.as_bytes(), a, true); reply.entry(&TTL, &s.show(i, &a), 0) } Ok(None) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
    fn unlink(&mut self, r: &Request<'_>, p: u64, name: &OsStr, reply: ReplyEmpty) { self.remove(r, p, name, false, reply) }
    fn rmdir(&mut self, r: &Request<'_>, p: u64, name: &OsStr, reply: ReplyEmpty) { self.remove(r, p, name, true, reply) }
    fn rename(&mut self, r: &Request<'_>, p: u64, name: &OsStr, np: u64, nname: &OsStr, flags: u32, reply: ReplyEmpty) {
        let (name, nname) = (name.to_owned(), nname.to_owned());
        go!(self, r, s, {
            if flags & !libc::RENAME_NOREPLACE != 0 { return reply.error(libc::EINVAL); }
            let r = async {
                let (i, was, from, to) = { let t = s.tree.lock().unwrap(); let i = t.by.get(&(p, name.as_bytes().to_vec())).copied(); (i, i.and_then(|i| t.nodes.get(&i)?.was), t.child(p, &name), t.child(np, &nname)) };
                let was = match i { Some(i) => s.finish(i, false, true).await?.or(was), None => was }; // GLib renames a file it still holds open
                let a = s.link.change(Change::Rename { from, to, keep: flags & libc::RENAME_NOREPLACE != 0 }, was).await?;
                let mut t = s.tree.lock().unwrap();
                t.drop_name(np, nname.as_bytes());
                if let Some(i) = t.by.remove(&(p, name.as_bytes().to_vec())) {
                    t.by.insert((np, nname.as_bytes().to_vec()), i);
                    if let Some(n) = t.nodes.get_mut(&i) { n.parent = np; n.name = nname.as_bytes().to_vec(); n.attr = a.map(|a| (a, Instant::now())); n.was = a.or(n.was); }
                }
                Ok(())
            }.await;
            match r { Ok(()) => reply.ok(), Err(e) => reply.error(e) }
        })
    }
    fn open(&mut self, r: &Request<'_>, i: u64, flags: i32, reply: ReplyOpen) {
        go!(self, r, s, {
            let r = async {
                let write = flags & libc::O_ACCMODE != libc::O_RDONLY;
                let a = { let (path, w) = { let t = s.tree.lock().unwrap(); (t.path(i), t.nodes.get(&i).is_some_and(|n| n.writer.is_some())) };
                          // Looked at just now, or watched since: asking again would only cost a trip there and back.
                          let known = s.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.attr).filter(|(_, at)| !write && at.elapsed() < s.ttl());
                          if w { s.stat(i).await? } else if let Some((a, _)) = known { a } else { let a = s.link.stat(path).await?; s.remember(i, a); a } };
                let (path, keep) = { let mut t = s.tree.lock().unwrap(); let p = t.path(i); let n = t.nodes.get_mut(&i).ok_or(libc::ENOENT)?;
                    let keep = n.cached.is_some_and(|c| c.same(&a)); n.cached = Some(a); if write { n.writers += 1; } (p, keep) };
                if write && flags & libc::O_TRUNC != 0 { let w = s.writer(i, true)?; w.add(What::Size(0), Bytes::new()).await?; if let Some(n) = s.tree.lock().unwrap().nodes.get_mut(&i) { n.size = Some(0); } }
                Ok((s.new_open(Source { path, dev: a.dev, ino: a.ino, save: None }, flags), if keep && !write { consts::FOPEN_KEEP_CACHE } else { 0 }))
            }.await;
            match r { Ok((fh, f)) => reply.opened(fh, f), Err(e) => reply.error(e) }
        })
    }
    fn create(&mut self, r: &Request<'_>, p: u64, name: &OsStr, mode: u32, _u: u32, flags: i32, reply: ReplyCreate) {
        let name = name.to_owned();
        go!(self, r, s, {
            let r = async {
                let path = s.tree.lock().unwrap().child(p, &name);
                let save = rand::random();
                let a = s.link.change(Change::Create { path: path.clone(), mode: mode as u16 & 0o777, excl: flags & libc::O_EXCL != 0, save }, None).await?.ok_or(libc::EIO)?;
                let i = { let mut t = s.tree.lock().unwrap(); let i = t.put(p, name.as_bytes(), a, true); let n = t.nodes.get_mut(&i).unwrap(); n.writers += 1; n.cached = None; i };
                if a.size == 0 || flags & libc::O_TRUNC != 0 { s.writer_as(i, true, save)?; } else { s.link.let_go(save); }
                Ok((i, a, s.new_open(Source { path, dev: a.dev, ino: a.ino, save: None }, flags)))
            }.await;
            match r { Ok((i, a, fh)) => reply.created(&TTL, &s.show(i, &a), 0, fh, 0), Err(e) => reply.error(e) }
        })
    }
    fn read(&mut self, r: &Request<'_>, i: u64, fh: u64, off: i64, len: u32, _f: i32, _l: Option<u64>, reply: ReplyData) {
        go!(self, r, s, {
            let (off, len) = (off as u64, len as usize);
            let Some(o) = s.open.lock().unwrap().get(&fh).cloned() else { return reply.error(libc::EBADF) };
            let writer = s.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.writer.clone());
            let r = async {
                if let Some(w) = writer { // reading what was just written: from the unfinished save there
                    w.arrived().await?;
                    let mut src = o.lock().unwrap().src.clone();
                    src.save = Some(w.id);
                    return read_once(&s.link, &src, off, len).await;
                }
                let reader = { let mut o = o.lock().unwrap();
                    match o.readers.iter().position(|r| r.covers(off)) {
                        Some(k) => { let r = o.readers.remove(k); o.readers.push(r.clone()); Some(r) }
                        None if off == 0 || (off <= o.expect + (1 << 20) && off + (1 << 20) >= o.expect) => {
                            let r = Arc::new(Reader::new(s.link.clone(), o.src.clone(), off));
                            if o.readers.len() == 3 { o.readers.remove(0); }
                            o.readers.push(r.clone()); Some(r)
                        }
                        None => { o.expect = off + len as u64; None }
                    } };
                let r = match reader { Some(r) => r.read(off, len).await, None => { let src = o.lock().unwrap().src.clone(); read_once(&s.link, &src, off, len).await } };
                // Replaced there just before it was opened here: nothing was read yet, so the new one is meant.
                if r == Err(libc::ESTALE) && off == 0 {
                    let mut src = o.lock().unwrap().src.clone();
                    let a = s.link.stat(src.path.clone()).await?;
                    if a.id() != (src.dev, src.ino) {
                        s.remember(i, a);
                        (src.dev, src.ino) = a.id();
                        { let mut o = o.lock().unwrap(); o.src = src.clone(); o.readers.clear(); }
                        return read_once(&s.link, &src, off, len).await;
                    }
                }
                r
            }.await;
            match r { Ok(b) => reply.data(&b), Err(e) => reply.error(e) }
        })
    }
    fn write(&mut self, r: &Request<'_>, i: u64, fh: u64, off: i64, data: &[u8], _w: u32, _f: i32, _l: Option<u64>, reply: ReplyWrite) {
        let data = Bytes::copy_from_slice(data);
        go!(self, r, s, {
            let Some(o) = s.open.lock().unwrap().get(&fh).cloned() else { return reply.error(libc::EBADF) };
            if !o.lock().unwrap().write { return reply.error(libc::EBADF); }
            let r = async {
                let w = s.writer(i, false)?;
                let mut off = off as u64;
                if o.lock().unwrap().append { off = off.max(s.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.size).unwrap_or(0)); }
                let n = data.len();
                w.add(What::Data { off, len: n as u32 }, data).await?;
                if let Some(x) = s.tree.lock().unwrap().nodes.get_mut(&i) { x.size = Some(x.size.unwrap_or(0).max(off + n as u64)); }
                Ok(n as u32)
            }.await;
            match r { Ok(n) => reply.written(n), Err(e) => reply.error(e) }
        })
    }
    /// Somebody closed the file. Only one who could write ends the save: a reader looking at a copy under way must not.
    fn flush(&mut self, r: &Request<'_>, i: u64, fh: u64, _l: u64, reply: ReplyEmpty) { self.end(r, i, fh, false, reply) }
    fn fsync(&mut self, r: &Request<'_>, i: u64, fh: u64, _d: bool, reply: ReplyEmpty) { self.end(r, i, fh, true, reply) }
    fn release(&mut self, _r: &Request<'_>, i: u64, fh: u64, _f: i32, _l: Option<u64>, _fl: bool, reply: ReplyEmpty) {
        let o = self.s.open.lock().unwrap().remove(&fh);
        if o.is_some_and(|o| o.lock().unwrap().write) {
            let mut t = self.s.tree.lock().unwrap();
            if let Some(n) = t.nodes.get_mut(&i) { n.writers -= 1; if n.writers == 0 {
                n.size = None; n.cached = None;
                // Written through a memory map after the last close: nobody is there to be told, but it isn't left half.
                if let Some(w) = n.writer.take() { self.rt.spawn(async move { if let Err(e) = w.finish(false, true).await { log::warn!("after closing: {}", std::io::Error::from_raw_os_error(e)); } }); }
            } }
        }
        reply.ok()
    }
    fn opendir(&mut self, r: &Request<'_>, i: u64, _f: i32, reply: ReplyOpen) {
        go!(self, r, s, {
            let path = s.tree.lock().unwrap().path(i);
            match s.link.list(path).await {
                Ok(l) => { let fh = s.next.fetch_add(1, std::sync::atomic::Ordering::Relaxed); s.dirs.lock().unwrap().insert(fh, Arc::new(l)); reply.opened(fh, 0) }
                Err(e) => reply.error(e),
            }
        })
    }
    fn readdir(&mut self, _r: &Request<'_>, i: u64, fh: u64, off: i64, mut reply: ReplyDirectory) {
        let Some(l) = self.s.dirs.lock().unwrap().get(&fh).cloned() else { return reply.error(libc::EBADF) };
        for k in off as usize.. {
            let full = match k { 0 => reply.add(i, 1, FileType::Directory, "."), 1 => reply.add(i, 2, FileType::Directory, ".."),
                _ => { let Some(e) = l.get(k - 2) else { break }; reply.add(e.attr.ino.max(2), k as i64 + 1, kind(e), OsStr::from_bytes(&e.name)) } };
            if full { break; }
        }
        reply.ok()
    }
    fn readdirplus(&mut self, _r: &Request<'_>, i: u64, fh: u64, off: i64, mut reply: ReplyDirectoryPlus) {
        let Some(l) = self.s.dirs.lock().unwrap().get(&fh).cloned() else { return reply.error(libc::EBADF) };
        let me = Attr { kind: Kind::Dir, mode: 0o700, size: 0, blocks: 0, mtime: (0, 0), dev: 0, ino: 0 };
        let mut t = self.s.tree.lock().unwrap();
        for k in off as usize.. {
            if k < 2 { if reply.add(i, k as i64 + 1, if k == 0 { "." } else { ".." }, &Duration::ZERO, &self.s.show(i, &me), 0) { break; } continue; }
            let Some(e) = l.get(k - 2) else { break };
            let c = t.put(i, &e.name, e.attr, true);
            if reply.add(c, k as i64 + 1, OsStr::from_bytes(&e.name), &TTL, &self.s.show(c, &e.attr), 0) { if let Some(n) = t.nodes.get_mut(&c) { n.looked -= 1; } break; }
        }
        reply.ok()
    }
    fn releasedir(&mut self, _r: &Request<'_>, _i: u64, fh: u64, _f: i32, reply: ReplyEmpty) { self.s.dirs.lock().unwrap().remove(&fh); reply.ok() }
    fn statfs(&mut self, r: &Request<'_>, i: u64, reply: ReplyStatfs) {
        if i == 1 && !self.s.link.connected() { return reply.statfs(0, 0, 0, 0, 0, 4096, 255, 4096); }
        go!(self, r, s, { let path = s.tree.lock().unwrap().path(i); match s.link.ask(Req::Space { path }).await { Ok(Rsp::Space { size, free, files, files_free }) => reply.statfs(size / 4096, free / 4096, free / 4096, files, files_free, 4096, 255, 4096), Ok(_) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
}

fn kind(e: &Entry) -> FileType { match e.attr.kind { Kind::File => FileType::RegularFile, Kind::Dir => FileType::Directory, Kind::Link => FileType::Symlink } }

impl Fs {
    fn end(&mut self, r: &Request<'_>, i: u64, fh: u64, sync: bool, reply: ReplyEmpty) {
        let writes = self.s.open.lock().unwrap().get(&fh).cloned().is_some_and(|o| o.lock().unwrap().write);
        if !writes { return reply.ok(); }
        go!(self, r, s, { match s.finish(i, sync, false).await { Ok(_) => reply.ok(), Err(e) => reply.error(e) } })
    }
    fn remove(&mut self, r: &Request<'_>, p: u64, name: &OsStr, dir: bool, reply: ReplyEmpty) {
        let name = name.to_owned();
        go!(self, r, s, { let (path, was) = { let t = s.tree.lock().unwrap(); (t.child(p, &name), t.by.get(&(p, name.as_bytes().to_vec())).and_then(|i| t.nodes.get(i)?.was)) };
            match s.link.change(Change::Remove { path, dir }, was).await { Ok(_) => { s.tree.lock().unwrap().drop_name(p, name.as_bytes()); reply.ok() } Err(e) => reply.error(e) } })
    }
}
