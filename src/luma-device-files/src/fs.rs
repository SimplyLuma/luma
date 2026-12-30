// SPDX-License-Identifier: Apache-2.0
//! The other device as a folder here (FUSE). Only this person can see the mount: no allow_other.
use crate::client::*;
use crate::poke::Op;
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

/// Files that came with their neighbours, until somebody opens them. In order of arrival; 16 MB at most.
#[derive(Default)]
struct Smalls { have: HashMap<u64, (Attr, Bytes)>, order: std::collections::VecDeque<u64>, bytes: usize,
                /// For each folder that is being read through: small files opened, when, and how far was asked ahead.
                run: HashMap<u64, Run> }
struct Run { opened: u32, at: Instant, next: usize, busy: bool }
const SMALLS_KEPT: usize = 16 << 20;
const SMALLS_AHEAD: usize = 4 << 20;

/// The last lists, and for watched folders every name in them: one that isn't there needn't be asked for.
#[derive(Default)]
struct Lists { last: std::collections::VecDeque<(u64, Arc<Vec<Entry>>)>, names: HashMap<u64, std::collections::HashSet<Vec<u8>>>,
               /// For each folder, new files in a row and when the last was made.
               made: HashMap<u64, (u32, Instant)> }

struct Open { small: Option<Bytes>, src: Source, readers: Vec<Arc<Reader>>, expect: u64, write: bool, append: bool }

pub struct Shared { link: Arc<Link>, tree: Mutex<Tree>, open: Mutex<HashMap<u64, Arc<Mutex<Open>>>>, dirs: Mutex<HashMap<u64, Arc<Vec<Entry>>>>, lists: Mutex<Lists>, smalls: Mutex<Smalls>, next: std::sync::atomic::AtomicU64,
                    watched: std::sync::atomic::AtomicBool, uid: u32, gid: u32, poke: Arc<crate::poke::Poke>,
                    /// Names that a program here is making (true) or taking away: the other device's word about it often comes first.
                    ours: Mutex<HashMap<(u64, Vec<u8>, bool), Instant>> }

pub struct Fs { s: Arc<Shared>, rt: tokio::runtime::Handle }

impl Fs {
    pub fn new(link: Arc<Link>, rt: tokio::runtime::Handle) -> Fs {
        let mut t = Tree { next: 1, ..Default::default() };
        t.nodes.insert(1, Node { parent: 1, name: vec![], looked: 1, attr: None, was: None, cached: None, writer: None, writers: 0, size: None });
        Fs { rt, s: Arc::new(Shared { link, tree: Mutex::new(t), open: Default::default(), dirs: Default::default(), lists: Default::default(), smalls: Default::default(), next: 1.into(), watched: false.into(), poke: Default::default(),
             uid: rustix::process::getuid().as_raw(), gid: rustix::process::getgid().as_raw(), ours: Default::default() }) }
    }
    pub fn shared(&self) -> Arc<Shared> { self.s.clone() }
}

/// Listens for changes made on the other device, drops what is remembered of them and lets programs here know.
pub async fn watch(s: Arc<Shared>, n: Notifier, mount: std::path::PathBuf) {
    use std::sync::atomic::Ordering::Relaxed;
    let (tell, ops) = tokio::sync::mpsc::channel(4096);
    tokio::spawn(crate::poke::run(s.poke.clone(), mount, ops));
    loop {
        let up = s.link.up.notified();
        // The service has connected before there was a folder to show: then nothing is waited for.
        let Some(c) = s.link.live().await else { up.await; continue };
        let run = async {
            let (mut tx, mut rx) = c.conn.open_bi().await.map_err(std::io::Error::other)?;
            crate::proto::send(&mut tx, &Req::Events).await?;
            while let Some(r) = crate::proto::recv::<Rsp>(&mut rx).await? {
                match r {
                    Rsp::Ok => {
                        s.watched.store(true, Relaxed);
                        // What changed while nobody told: the folders that are open somewhere are read again and compared.
                        let (me, tell) = (s.clone(), tell.clone());
                        let old = s.lists.lock().unwrap().last.clone();
                        let more: Vec<_> = s.link.looks.lock().unwrap().iter().filter_map(|p| s.tree.lock().unwrap().find(p)).filter(|p| !old.iter().any(|(d, _)| d == p)).collect();
                        if old.len() + more.len() > 0 { let n = n.clone(); tokio::spawn(async move {
                            for (p, l) in old { me.compare(p, &l, &n, &tell).await; }
                            for p in more { let _ = me.list(p).await; }
                        }); }
                    }
                    Rsp::Drives(d) => { s.link.drives_now.send_replace(d); }
                    Rsp::Changed { dir, name, now } => {
                        log::debug!("there: {} in {}", String::from_utf8_lossy(&name), String::from_utf8_lossy(&dir));
                        { let p = s.tree.lock().unwrap().find(&dir); if let Some(l) = p.and_then(|p| s.lists.lock().unwrap().names.get_mut(&p).map(|l| { l.insert(name.clone()); })) { let _ = l; } }
                        let hit = { let mut t = s.tree.lock().unwrap();
                                    t.find(&dir).map(|p| { let i = t.by.get(&(p, name.clone())).copied(); let mut was = None;
                                        if let Some(n) = i.and_then(|i| t.nodes.get_mut(&i)) { was = n.was; if n.writers == 0 { n.attr = now.map(|a| (a, Instant::now())); n.was = now.or(was); } else { was = now; } } (p, i, was) }) };
                        if let Some((p, i, was)) = hit {
                            if let Some((_, l)) = s.lists.lock().unwrap().last.iter_mut().find(|(d, _)| *d == p) { // stays true for `compare`
                                let l = Arc::make_mut(l);
                                match (l.iter().position(|e| e.name == name), now) {
                                    (Some(k), Some(a)) => l[k].attr = a,
                                    (Some(k), None) => { l.remove(k); }
                                    (None, Some(attr)) => l.push(Entry { name: name.clone(), attr }),
                                    (None, None) => {}
                                }
                            }
                            use crate::poke::Op;
                            // What was changed from here everybody here has heard of already.
                            let op = match (was, now) { (None, Some(a)) => Some(Op::New(a)), (Some(w), None) => Some(Op::Gone(w)),
                                (Some(w), Some(a)) if w.kind != a.kind => Some(Op::New(a)), (Some(w), Some(a)) if !w.same(&a) || w.mode != a.mode => Some(Op::Changed(a.kind)), _ => None };
                            let op = op.filter(|o| match o { Op::New(_) => !s.was_ours(p, &name, true), Op::Gone(_) => !s.was_ours(p, &name, false), _ => true });
                            // Only what never waits in the kernel. Names and pages would: for a lock that an app's request
                            // holds until we answer it, and if we were killed then, it would hang for good.
                            if let Some(i) = i { let _ = n.inval_inode(i, -1, 0); }
                            let _ = n.inval_inode(p, -1, 0);
                            let path = if dir.is_empty() { name.clone() } else { [&dir[..], b"/", &name].concat() };
                            if let Some(op) = op { let _ = tell.try_send((p, path, name, op)); }
                        }
                    }
                    _ => break,
                }
            }
            Ok::<_, std::io::Error>(())
        };
        let _ = run.await;
        s.watched.store(false, Relaxed);
        s.lists.lock().unwrap().names.clear();
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

impl Shared {
    async fn compare(&self, p: u64, old: &[Entry], n: &Notifier, tell: &tokio::sync::mpsc::Sender<(u64, Path, Vec<u8>, Op)>) {
        let Ok(new) = self.list(p).await else { return };
        let dir = self.tree.lock().unwrap().path(p);
        let mut was: HashMap<&[u8], Attr> = old.iter().map(|e| (&e.name[..], e.attr)).collect();
        // Made from here after the list was read, and gone since: a save that was called off while the device was away.
        let mine: Vec<(Vec<u8>, Attr)> = { let t = self.tree.lock().unwrap(); t.by.iter().filter(|((d, _), _)| *d == p).filter_map(|((_, name), i)| t.nodes.get(i).filter(|n| n.writers == 0).and_then(|n| Some((name.clone(), n.was?)))).collect() };
        for (name, a) in &mine { was.entry(name).or_insert(*a); }
        let mut ops = vec![];
        for e in new.iter() { match was.remove(&e.name[..]) { None => ops.push((&e.name[..], Op::New(e.attr))), Some(w) if !w.same(&e.attr) || w.mode != e.attr.mode => ops.push((&e.name[..], Op::Changed(e.attr.kind))), _ => {} } }
        ops.extend(was.into_iter().map(|(name, a)| (name, Op::Gone(a))));
        log::debug!("{} changes while nobody told, {} here, {} there", ops.len(), old.len(), new.len());
        if ops.is_empty() { return; }
        for (name, op) in &ops {
            let mut t = self.tree.lock().unwrap();
            if let Some(x) = t.by.get(&(p, name.to_vec())).copied().and_then(|i| t.nodes.get_mut(&i).map(|x| (i, x))) { if x.1.writers == 0 { x.1.attr = None; } if !matches!(op, Op::New(_)) { let _ = n.inval_inode(x.0, -1, 0); } }
        }
        let _ = n.inval_inode(p, -1, 0);
        for (name, op) in ops.into_iter().take(4000) { let _ = tell.send((p, if dir.is_empty() { name.to_vec() } else { [&dir[..], b"/", name].concat() }, name.to_vec(), op)).await; }
    }
    fn doing(&self, p: u64, name: &OsStr, new: bool) {
        let mut o = self.ours.lock().unwrap();
        if o.len() > 4096 { o.retain(|_, at| at.elapsed() < Duration::from_secs(3)); }
        o.insert((p, name.as_bytes().to_vec(), new), Instant::now());
    }
    /// Told once by the kernel already. Once only: the same may happen there a moment later.
    fn was_ours(&self, p: u64, name: &[u8], new: bool) -> bool { self.ours.lock().unwrap().remove(&(p, name.to_vec(), new)).is_some_and(|at| at.elapsed() < Duration::from_secs(3)) }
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
        let mut a = match have { Some((a, at)) if at.elapsed() < self.ttl() || size.is_some() => a, _ => match self.link.stat_known(path).await {
            Ok(a) => { self.remember(i, a); a }
            // It's away: as it was. Whoever wants what is in it finds out when opening it.
            Err(e @ libc::EHOSTUNREACH) => self.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.was).ok_or(e)?,
            Err(e) => return Err(e),
        } };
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
        if self.watched.load(std::sync::atomic::Ordering::Relaxed) && self.lists.lock().unwrap().names.get(&p).is_some_and(|l| !l.contains(name.as_bytes())) { return Err(libc::ENOENT); }
        let known = self.remembered(p, name.as_bytes());
        match if known.is_some() { self.link.stat_known(path).await } else { self.link.stat(path).await } {
            Ok(a) => Ok((self.tree.lock().unwrap().put(p, name.as_bytes(), a, true), a)),
            // The device is away. What was there is still there, as far as anybody can say: an app that wants to save it
            // finds it, and waits when it opens it; one that clears up what it made finds the name for that.
            Err(e @ libc::EHOSTUNREACH) => { let a = known.ok_or(e)?; let mut t = self.tree.lock().unwrap(); let i = t.put(p, name.as_bytes(), a, true); if let Some(n) = t.nodes.get_mut(&i) { n.attr = None; } Ok((i, a)) }
            Err(e) => { if e == libc::ENOENT { self.tree.lock().unwrap().drop_name(p, name.as_bytes()); } Err(e) }
        }
    }
    /// As it was when last seen. The kernel lets go of what nobody uses, the list of its folder doesn't.
    fn remembered(&self, p: u64, name: &[u8]) -> Option<Attr> {
        let t = { let t = self.tree.lock().unwrap(); t.by.get(&(p, name.to_vec())).and_then(|i| t.nodes.get(i)?.was) };
        t.or_else(|| self.lists.lock().unwrap().last.iter().find(|(d, _)| *d == p)?.1.iter().find(|e| e.name == name).map(|e| e.attr))
    }
    /// A copy of many files into a folder whose names are all known here. The kernel lets one name be made at a time in a
    /// folder, so waiting for the other device each time would be the slowest part: the save begins without asking, and
    /// the name appears there with the whole file. Was one made there at the same moment, this save gets its own name, as
    /// always. Lock files, and the first few of any program, are asked for.
    fn bulk(&self, p: u64, name: &[u8]) -> bool {
        let mut l = self.lists.lock().unwrap();
        if l.made.len() > 64 { l.made.retain(|_, (_, at)| at.elapsed() < Duration::from_secs(5)); }
        let m = l.made.entry(p).or_insert((0, Instant::now()));
        if m.1.elapsed() > Duration::from_secs(5) { m.0 = 0; }
        *m = (m.0 + 1, Instant::now());
        let many = m.0 > 3 || cfg!(feature = "faults") && std::env::var_os("LUMA_BULK").is_some();
        many && name[0] != b'.' && !name.to_ascii_lowercase().windows(4).any(|w| w == b"lock") && self.watched.load(std::sync::atomic::Ordering::Relaxed) && l.names.get(&p).is_some_and(|n| !n.contains(name))
    }
    /// A name that is there now, or may be.
    fn named(&self, p: u64, name: &[u8]) { if let Some(l) = self.lists.lock().unwrap().names.get_mut(&p) { l.insert(name.to_vec()); } }
    async fn list(&self, i: u64) -> Res<Arc<Vec<Entry>>> {
        let path = self.tree.lock().unwrap().path(i);
        let watched = self.watched.load(std::sync::atomic::Ordering::Relaxed);
        if watched { self.lists.lock().unwrap().names.insert(i, Default::default()); } // what appears while the list is on its way
        let l = Arc::new(self.link.list(path).await.inspect_err(|_| { self.lists.lock().unwrap().names.remove(&i); })?);
        // Somebody looks at the device's page: how much room its drives have, as it is now.
        if i == 1 { let link = self.link.clone(); tokio::spawn(async move { if let Ok(d) = link.drives().await { link.drives_now.send_if_modified(|had| { let new = *had != d; *had = d; new }); } }); }
        let mut k = self.lists.lock().unwrap();
        k.last.retain(|(d, _)| *d != i);
        k.last.push_back((i, l.clone()));
        // An open folder stays among them although its viewer counts what is in each folder it shows.
        while k.last.len() > 1 && (k.last.len() > 64 || k.last.iter().map(|(_, l)| l.len()).sum::<usize>() > 100_000) { k.last.pop_front(); }
        // The device watches the first 1,024 folders; a folder that is huge or one of many is asked about as before.
        if watched && l.len() <= 20_000 && k.names.len() <= 256 { if let Some(n) = k.names.get_mut(&i) { n.extend(l.iter().map(|e| e.name.clone())); } } else { k.names.remove(&i); }
        if let Some(r) = self.smalls.lock().unwrap().run.get_mut(&i) { r.next = 0; }
        Ok(l)
    }
    /// A small file is opened for reading. Its content, if it came with its neighbours; and when a folder is read
    /// through, the next ones are asked for in one go.
    fn small(self: &Arc<Self>, i: u64, a: &Attr) -> Option<Bytes> {
        if a.size == 0 || a.size > crate::proto::SMALL { return None; }
        let (p, name) = { let t = self.tree.lock().unwrap(); let n = t.nodes.get(&i)?; (n.parent, n.name.clone()) };
        let mut s = self.smalls.lock().unwrap();
        let hit = s.have.remove(&i).inspect(|(_, b)| s.bytes -= b.len()).filter(|(h, _)| h.same(a)).map(|(_, b)| b);
        if s.run.len() > 64 { s.run.retain(|_, r| r.at.elapsed() < Duration::from_secs(5)); }
        let r = s.run.entry(p).or_insert(Run { opened: 0, at: Instant::now(), next: 0, busy: false });
        if r.at.elapsed() > Duration::from_secs(5) { (r.opened, r.next) = (0, 0); }
        (r.at, r.opened) = (Instant::now(), r.opened + 1);
        let (go, from) = (r.opened >= 2 && !r.busy, r.next);
        if !go || s.bytes > SMALLS_AHEAD / 2 { return hit; }
        let list = self.lists.lock().unwrap().last.iter().find(|(d, _)| *d == p).map(|(_, l)| l.clone())?;
        // In the order of the list, from the file opened now on: whoever reads all of it comes by every one.
        let from = if from == 0 { list.iter().position(|e| e.name == name).map_or(0, |k| k + 1) } else { from };
        let (mut next, mut bytes, mut names) = (from, 0, vec![]);
        while let Some(e) = list.get(next % list.len().max(1)) {
            if next >= from + list.len() || names.len() == crate::proto::SMALLS || bytes > SMALLS_AHEAD / 2 { break; }
            next += 1;
            if e.attr.kind == Kind::File && e.attr.size > 0 && e.attr.size <= crate::proto::SMALL && e.name != name { bytes += e.attr.size as usize; names.push(e.name.clone()); }
        }
        if names.is_empty() || from >= 2 * list.len() { return hit; }
        if let Some(r) = s.run.get_mut(&p) { (r.next, r.busy) = (next, true); }
        drop(s);
        let me = self.clone();
        tokio::spawn(async move {
            let dir = me.tree.lock().unwrap().path(p);
            me.link.smalls(dir, names, |n, a, b| {
                let i = { let mut t = me.tree.lock().unwrap(); if !t.nodes.contains_key(&p) { return; } match t.by.get(&(p, n.to_vec())) { Some(i) => *i, None => t.put(p, n, a, false) } };
                let mut s = me.smalls.lock().unwrap();
                s.bytes += b.len();
                if let Some((_, o)) = s.have.insert(i, (a, b)) { s.bytes -= o.len(); }
                s.order.push_back(i);
                while s.bytes > SMALLS_KEPT || s.order.len() > 8192 { let Some(o) = s.order.pop_front() else { break }; if let Some((_, b)) = s.have.remove(&o) { s.bytes -= b.len(); } }
            }).await;
            if let Some(r) = me.smalls.lock().unwrap().run.get_mut(&p) { r.busy = false; }
        });
        hit
    }
    fn new_open(&self, src: Source, flags: i32) -> u64 { self.new_open_with(src, flags, None) }
    fn new_open_with(&self, src: Source, flags: i32, small: Option<Bytes>) -> u64 {
        let fh = self.next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        self.open.lock().unwrap().insert(fh, Arc::new(Mutex::new(Open { small, src, readers: vec![], expect: 0, write: flags & libc::O_ACCMODE != libc::O_RDONLY, append: flags & libc::O_APPEND != 0 })));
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
        match self.s.poke.op(r.pid(), p, name.as_bytes()) {
            Some(Op::New(_)) => return reply.error(libc::ENOENT),
            Some(Op::Gone(a)) => { let i = self.s.tree.lock().unwrap().put(p, name.as_bytes(), a, true); return reply.entry(&Duration::ZERO, &self.s.show(i, &a), 0) }
            _ => {}
        }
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
        if self.poked(r, i) { return self.getattr(r, i, fh, reply); }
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
    /// Only for our own notices (poke.rs): nothing else makes files this way.
    fn mknod(&mut self, r: &Request<'_>, p: u64, name: &OsStr, _m: u32, _u: u32, _d: u32, reply: ReplyEntry) {
        match self.s.poke.op(r.pid(), p, name.as_bytes()) { Some(op) => self.noticed(p, name, op, reply), None => reply.error(libc::ENOSYS) }
    }
    fn readlink(&mut self, r: &Request<'_>, i: u64, reply: ReplyData) {
        go!(self, r, s, { let path = s.tree.lock().unwrap().path(i); match s.link.ask(Req::Readlink { path: path.clone() }).await {
            // Looked at here too: whatever the other device says, a link never leads out of its folder into this one's files.
            Ok(Rsp::Link(l)) => match crate::jail::link(b"", &path, &l).filter(|_| l.first() != Some(&b'/')) { Some(l) => reply.data(&l), None => reply.error(libc::EACCES) }, Ok(_) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
    fn mkdir(&mut self, r: &Request<'_>, p: u64, name: &OsStr, mode: u32, _u: u32, reply: ReplyEntry) {
        let name = name.to_owned();
        if let Some(op) = self.s.poke.op(r.pid(), p, name.as_bytes()) { return self.noticed(p, &name, op, reply); }
        go!(self, r, s, { let path = s.tree.lock().unwrap().child(p, &name);
            s.named(p, name.as_bytes()); s.doing(p, &name, true);
            match s.link.change(Change::Mkdir { path, mode: mode as u16 & 0o777 }, None).await { Ok(Some(a)) => { let i = s.tree.lock().unwrap().put(p, name.as_bytes(), a, true);
                // Whoever makes a folder fills it: known as empty and watched, no name in it needs asking.
                let me = s.clone(); tokio::spawn(async move { let _ = me.list(i).await; }); reply.entry(&TTL, &s.show(i, &a), 0) } Ok(None) => reply.error(libc::EIO), Err(e) => reply.error(e) } })
    }
    fn symlink(&mut self, r: &Request<'_>, p: u64, name: &OsStr, target: &std::path::Path, reply: ReplyEntry) {
        let (name, target) = (name.to_owned(), target.as_os_str().as_bytes().to_vec());
        if let Some(op) = self.s.poke.op(r.pid(), p, name.as_bytes()) { return self.noticed(p, &name, op, reply); }
        go!(self, r, s, { let path = s.tree.lock().unwrap().child(p, &name);
            s.named(p, name.as_bytes()); s.doing(p, &name, true);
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
                s.named(np, nname.as_bytes()); s.doing(p, &name, false); s.doing(np, &nname, true);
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
        if self.poked(r, i) { return reply.opened(0, 0); } // no such open file: closing it does nothing
        go!(self, r, s, {
            let r = async {
                let write = flags & libc::O_ACCMODE != libc::O_RDONLY;
                let (path, w) = { let t = s.tree.lock().unwrap(); (t.path(i), t.nodes.get(&i).is_some_and(|n| n.writer.is_some())) };
                let a = {
                          // Looked at just now, or watched since: asking again would only cost a trip there and back.
                          let known = s.tree.lock().unwrap().nodes.get(&i).and_then(|n| n.attr).filter(|(_, at)| !write && at.elapsed() < s.ttl() && s.link.connected());
                          if w { s.stat(i).await? } else if let Some((a, _)) = known { a } else { let a = if write { s.link.stat_to_save(path).await? } else { s.link.stat(path).await? }; s.remember(i, a); a } };
                let (path, keep) = { let mut t = s.tree.lock().unwrap(); let p = t.path(i); let n = t.nodes.get_mut(&i).ok_or(libc::ENOENT)?;
                    let keep = n.cached.is_some_and(|c| c.same(&a)); n.cached = Some(a); if write { n.writers += 1; } (p, keep) };
                if write && flags & libc::O_TRUNC != 0 { let w = s.writer(i, true)?; w.add(What::Size(0), Bytes::new()).await?; if let Some(n) = s.tree.lock().unwrap().nodes.get_mut(&i) { n.size = Some(0); } }
                let small = if write || w { None } else { s.small(i, &a) };
                Ok((s.new_open_with(Source { path, dev: a.dev, ino: a.ino, save: None }, flags, small), if keep && !write { consts::FOPEN_KEEP_CACHE } else { 0 }))
            }.await;
            // Known here and gone there, as the empty name of a save that was called off: the kernel then looks once more, and
            // whoever wants to write gets a new file instead of "no such file".
            let r = r.map_err(|e| if e == libc::ENOENT { if let Some(n) = s.tree.lock().unwrap().nodes.get_mut(&i) { (n.attr, n.cached) = (None, None); } libc::ESTALE } else { e });
            match r { Ok((fh, f)) => reply.opened(fh, f), Err(e) => reply.error(e) }
        })
    }
    fn create(&mut self, r: &Request<'_>, p: u64, name: &OsStr, mode: u32, _u: u32, flags: i32, reply: ReplyCreate) {
        let name = name.to_owned();
        go!(self, r, s, {
            let r = async {
                let path = s.tree.lock().unwrap().child(p, &name);
                let save = rand::random();
                let bulk = s.bulk(p, name.as_bytes());
                s.named(p, name.as_bytes()); s.doing(p, &name, true);
                if bulk {
                    let mode = mode as u16 & 0o777;
                    let a = Attr { kind: Kind::File, mode, size: 0, blocks: 0, mtime: mt(TimeOrNow::Now), dev: 0, ino: rand::random() };
                    s.link.made(&a);
                    let i = { let mut t = s.tree.lock().unwrap(); let i = t.put(p, name.as_bytes(), a, true); let n = t.nodes.get_mut(&i).unwrap(); n.writers += 1; n.cached = None; n.attr = None; i };
                    let w = s.writer_as(i, true, save)?; // without an earlier file (`attr` is empty)
                    w.begun();
                    if let Some(n) = s.tree.lock().unwrap().nodes.get_mut(&i) { n.attr = Some((a, Instant::now())); }
                    w.add(What::Mode(mode), Bytes::new()).await?;
                    return Ok((i, a, s.new_open(Source { path, dev: a.dev, ino: a.ino, save: None }, flags)));
                }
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
                if let Some(b) = o.lock().unwrap().small.clone() { let from = (off as usize).min(b.len()); return Ok(b[from..(from + len).min(b.len())].to_vec()); }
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
            match s.list(i).await {
                Ok(l) => { let fh = s.next.fetch_add(1, std::sync::atomic::Ordering::Relaxed); s.dirs.lock().unwrap().insert(fh, l); reply.opened(fh, 0) }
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
    /// A new name for the kernel: it is there already.
    fn noticed(&self, p: u64, name: &OsStr, op: Op, reply: ReplyEntry) {
        let Op::New(a) = op else { return reply.error(libc::EEXIST) };
        let i = self.s.tree.lock().unwrap().put(p, name.as_bytes(), a, true);
        reply.entry(&TTL, &self.s.show(i, &a), 0)
    }
    fn poked(&self, r: &Request<'_>, i: u64) -> bool {
        let at = { let t = self.s.tree.lock().unwrap(); t.nodes.get(&i).map(|n| (n.parent, n.name.clone())) };
        at.is_some_and(|(p, n)| matches!(self.s.poke.op(r.pid(), p, &n), Some(Op::Changed(_))))
    }
    fn remove(&mut self, r: &Request<'_>, p: u64, name: &OsStr, dir: bool, reply: ReplyEmpty) {
        let name = name.to_owned();
        if let Some(op) = self.s.poke.op(r.pid(), p, name.as_bytes()) {
            if !matches!(op, Op::Gone(_)) { return reply.error(libc::EEXIST); }
            self.s.tree.lock().unwrap().drop_name(p, name.as_bytes());
            return reply.ok();
        }
        go!(self, r, s, { s.doing(p, &name, false); let (path, was) = { let t = s.tree.lock().unwrap(); (t.child(p, &name), t.by.get(&(p, name.as_bytes().to_vec())).and_then(|i| t.nodes.get(i)?.was)) };
            match s.link.change(Change::Remove { path, dir }, was).await { Ok(_) => { s.tree.lock().unwrap().drop_name(p, name.as_bytes()); reply.ok() }
                // It was here and went by itself, as an unfinished save does: only an answer without an error is told to who looks at the folder.
                Err(libc::ENOENT | libc::ESTALE) if was.is_some() => { s.tree.lock().unwrap().drop_name(p, name.as_bytes()); reply.ok() }
                Err(e) => reply.error(e) } })
    }
}
