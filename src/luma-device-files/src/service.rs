// SPDX-License-Identifier: Apache-2.0
//! `org.projectluma.Files1`: what Filer and Settings talk to. A device is connected when somebody opens it and mounted
//! at `<place>/<name>` from then on; nothing asks for it before. That it went away is heard from its connection.
//!
//! It runs while the switch is on, a device is open or a program that asked for the list is there (Filer), and ends a
//! minute after none of that is true.
use crate::account::{self, Peer};
use crate::client::Link;
use crate::drives::{Book, Drive, Why};
use crate::grants::Door;
use crate::proto::DriveInfo;
use crate::watch::{self, Watch};
use luma_hop_net::{Config, Identity, Node, PeerKey};
use std::collections::HashMap;
use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use zbus::object_server::SignalEmitter;
use std::os::fd::OwnedFd as OwnedFdStd;
use std::sync::atomic::Ordering::Relaxed;
use zbus::zvariant::{OwnedFd, OwnedValue, Value};

type Dict = HashMap<String, OwnedValue>;

#[derive(Clone, Copy, PartialEq, Debug)]
enum State { Idle, Connecting, Here, Away }
struct Device { link: Arc<Link>, name: String, state: State, needs: Door, way: &'static str, drives: Vec<DriveInfo>, mount: Option<fuser::BackgroundSession>, watched: bool, sought: bool }

pub type Peers = Arc<Mutex<Vec<Peer>>>;

/// The process that shows this computer's files, while the switch is on.
struct Serving { child: tokio::process::Child, feed: tokio::process::ChildStdin, port: u16, media: Vec<PathBuf> }
/// Only in a person's session: tests of the other half do without.
struct Session { key: String, public: PeerKey, door: OwnedFdStd, home: PathBuf, media: PathBuf, state: PathBuf, serving: tokio::sync::Mutex<Option<Serving>>, /// What was last offered, and when.
                 offered: tokio::sync::Mutex<Option<((u16, bool), std::time::Instant)>>, on: std::sync::atomic::AtomicBool, news: tokio::sync::Notify, used: Mutex<std::time::Instant>,
                 /// Who has asked for the list and wants to hear of changes.
                 listeners: Mutex<std::collections::HashSet<String>>,
                 /// Connect has said which devices there are. Until then nobody is alone.
                 told: std::sync::atomic::AtomicBool,
                 /// Devices that have shared: off now, but not forgotten.
                 shared: Mutex<std::collections::BTreeSet<String>>,
                 plugged: Arc<tokio::sync::Notify>, drives: Mutex<Drives>,
                 /// Devices that use files here right now, by key.
                 users: Mutex<std::collections::BTreeSet<String>>, far: crate::away::Far }
/// The drives of this computer, while the switch is on.
#[derive(Default)]
struct Drives { book: Book, watch: Watch, now: Vec<Drive>, /// Those that were tried once: whoever closes a disk means it.
                tried: std::collections::HashSet<String>, /// Those that were repaired, and when: one that is damaged again within the hour is on its way out.
                mended: HashMap<String, std::time::Instant>, /// Notifications on the screen, and the drive each is about.
                asked: HashMap<u32, String> }

struct Service { id: Mutex<Option<Identity>>, node: tokio::sync::Mutex<Option<Node>>, members: Peers, session: Option<Session>, place: PathBuf, patience: Duration, start: u64, open: Mutex<HashMap<String, Device>>, bus: std::sync::OnceLock<zbus::Connection>,
                 /// Who has which folder in front of them: (device, path).
                 looks: Mutex<HashMap<String, Vec<(String, crate::proto::Path)>>> }
#[derive(Clone)]
struct Files1(Arc<Service>);

fn val<'a>(v: impl Into<Value<'a>>) -> OwnedValue { v.into().try_into().expect("no descriptors") }
/// A device's name as a folder.
fn folder(name: &str) -> String { let n = name.replace(['/', '\0'], "-"); if n.is_empty() || n == "." || n == ".." { "Device".into() } else { n } }
fn door(d: Door) -> &'static str { match d { Door::Open => "none", Door::Password => "password", Door::Confirm => "confirm", Door::Wait => "wait" } }
fn failed(e: impl ToString) -> zbus::fdo::Error { zbus::fdo::Error::Failed(e.to_string()) }

impl Service {
    async fn changed(&self) { if let Some(b) = self.bus.get() { let _ = b.emit_signal(None::<&str>, "/org/projectluma/Files1", "org.projectluma.Files1", "Changed", &()).await; } }
    async fn trouble(&self, device: &str, what: &str, file: &str) { if let Some(b) = self.bus.get() { let _ = b.emit_signal(None::<&str>, "/org/projectluma/Files1", "org.projectluma.Files1", "Trouble", &(device, what, file)).await; } }
    /// The account's devices that show their files, also those that are off now.
    fn devices(&self) -> Vec<Peer> {
        let been = |id: &str| self.session.as_ref().is_some_and(|s| s.shared.lock().unwrap().contains(id));
        let mut all: Vec<_> = self.members.lock().unwrap().iter().filter(|p| !p.device.is_empty() && (p.shares || !p.here && been(&p.device))).cloned().collect();
        all.sort_by(|a, b| a.name.cmp(&b.name).then_with(|| a.device.cmp(&b.device)));
        all
    }
    async fn link(self: &Arc<Self>, id: &str) -> io::Result<Arc<Link>> {
        let mut node = self.node.lock().await; // one after another, so that nothing is made twice
        let p = self.devices().into_iter().find(|d| d.device == id).ok_or(io::ErrorKind::NotFound)?;
        {
            let mut open = self.open.lock().unwrap();
            if let Some(d) = open.get(id) {
                if p.key.is_none_or(|k| k == d.link.peer) { d.link.moved_to(p.addrs); return Ok(d.link.clone()); }
                open.remove(id); // it has another key now: what was open with the old one ends
            }
        }
        let key = p.key.ok_or(io::ErrorKind::HostUnreachable)?;
        if node.is_none() {
            let own = self.id.lock().unwrap().take().ok_or_else(|| io::Error::other("no key"))?;
            let m = self.members.clone();
            *node = Some(Node::bind(own, Arc::new(move |k: &PeerKey| m.lock().unwrap().iter().any(|p| p.key == Some(*k))), if self.session.is_some() { crate::away::config() } else { Config { port_mapping: false, relay: false, alpn: crate::proto::ALPN.to_vec(), transport: crate::proto::transport, ..Default::default() } }).await?);
            if let Some(x) = &self.session { x.far.carry(node.as_ref().unwrap(), crate::away::For::Serves); self.reach(); }
        }
        let link = Link::new(node.clone().unwrap(), key, p.addrs, self.patience, self.start);
        if let Some(x) = &self.session { let _ = link.far.set(x.far.clone()); }
        self.mind(id, &p.name, &link);
        // A drive that is plugged in or pulled out there: the device's page shows it at once.
        let (s, device, mut drives) = (Arc::downgrade(self), id.to_string(), link.drives_now.subscribe());
        tokio::spawn(async move {
            while drives.changed().await.is_ok() {
                let now = drives.borrow_and_update().clone();
                let Some(s) = s.upgrade() else { return };
                let mut new = false;
                s.set(&device, |d| { new = d.drives != now; if new { d.drives = now; } });
                if new { s.changed().await; }
            }
        });
        // The sentence that goes with an error, for Filer: the same one not again within half a minute.
        let (heard, mut said) = tokio::sync::mpsc::unbounded_channel::<(&'static str, String)>();
        let _ = link.says.set(Box::new(move |what, file| { let _ = heard.send((what, file)); }));
        let (s, device) = (Arc::downgrade(self), p.name.clone());
        tokio::spawn(async move {
            let mut last: HashMap<(&'static str, String), std::time::Instant> = HashMap::new();
            while let Some(k) = said.recv().await {
                last.retain(|_, t| t.elapsed() < Duration::from_secs(30));
                if last.len() > 2 || last.contains_key(&k) { continue; }
                let Some(s) = s.upgrade() else { return };
                s.trouble(&device, k.0, &k.1).await;
                last.insert(k, std::time::Instant::now());
            }
        });
        // Two devices of one name are two folders.
        let mut name = folder(&p.name);
        let mut open = self.open.lock().unwrap();
        while open.values().any(|d| d.name == name) { name.push_str(" 2"); }
        open.insert(id.into(), Device { link: link.clone(), name, state: State::Idle, needs: Door::Open, way: "", drives: vec![], mount: None, watched: false, sought: false });
        Ok(link)
    }
    fn set(&self, id: &str, f: impl FnOnce(&mut Device)) { if let Some(d) = self.open.lock().unwrap().get_mut(id) { f(d); } }

    /// Connects, asks what there is, and shows it. What is needed first, if anything.
    async fn open(self: &Arc<Self>, id: &str) -> io::Result<Door> {
        let link = self.link(id).await?;
        if let Some(s) = &self.session { s.news.notify_one(); } // the other device has to know this one's key
        self.set(id, |d| if d.state != State::Here { d.state = State::Connecting });
        self.changed().await;
        let mut r = link.drives().await;
        // The first time the other device may not have heard of this one's key: Connect tells it in a few seconds, and until
        // then it hangs up. That isn't "can't be reached".
        let been = self.open.lock().unwrap().get(id).is_some_and(|d| d.mount.is_some());
        for n in 0..12 {
            let unknown = r == Err(libc::EACCES) && *link.door.lock().unwrap() == Door::Open;
            // One that was open before and is gone is said to be gone; seek() goes on trying.
            if !unknown && (r != Err(libc::EHOSTUNREACH) || been || n > 1 || link.no_way.load(Relaxed)) || self.session.is_none() || !self.devices().iter().any(|p| p.device == id && p.here) { break; }
            tokio::time::sleep(Duration::from_millis(1500)).await;
            if unknown { link.leave().await; }
            r = link.drives().await;
        }
        let needs = *link.door.lock().unwrap();
        let there = r.is_ok() || r == Err(libc::EACCES) && needs != Door::Open;
        let conn = if r.is_ok() { link.conn().await.ok() } else { None };
        let way = conn.as_ref().and_then(|c| c.route()).map_or("", |r| if r.route == luma_hop_net::RouteKind::Lan || self.near(id) { "near" } else { "internet" });
        #[cfg(feature = "faults")]
        let way = if std::env::var_os("LUMA_FILES_FAR").is_some() && !way.is_empty() { "internet" } else { way };
        self.set(id, |d| { d.state = if there { State::Here } else { State::Away }; d.needs = if there { needs } else { Door::Open }; d.way = way; if let Ok(all) = r.clone() { d.drives = all; } });
        if r.is_ok() { self.show(id, &link)?; }
        if !there { self.seek(id, &link); }
        if let Some(c) = conn { self.watch(id, c); }
        self.changed().await;
        match r { Ok(_) => Ok(Door::Open), Err(_) if there => Ok(needs), Err(e) => Err(io::Error::from_raw_os_error(e)) }
    }
    fn looked(&self) {
        let looks = self.looks.lock().unwrap();
        for (id, d) in self.open.lock().unwrap().iter() {
            *d.link.looks.lock().unwrap() = looks.values().flatten().filter(|(i, _)| i == id).map(|(_, p)| p.clone()).collect();
        }
    }
    fn near(&self, id: &str) -> bool { self.devices().iter().any(|d| d.device == id && d.near) }
    fn show(&self, id: &str, link: &Arc<Link>) -> io::Result<()> {
        let mut open = self.open.lock().unwrap();
        let Some(d) = open.get_mut(id).filter(|d| d.mount.is_none()) else { return Ok(()) };
        let at = self.place.join(&d.name);
        clear_dead(&at);
        std::fs::create_dir_all(&at)?;
        let f = crate::fs::Fs::new(link.clone(), tokio::runtime::Handle::current());
        let shared = f.shared();
        use fuser::MountOption::*;
        let s = fuser::spawn_mount2(f, &at, &[FSName("luma-device".into()), Subtype("luma-device".into()), NoSuid, NoDev, DefaultPermissions])?;
        tokio::spawn(crate::fs::watch(shared, s.notifier(), at.clone()));
        d.mount = Some(s);
        Ok(())
    }
    /// Hears that the connection ended, by itself or because it was taken back.
    fn watch(self: &Arc<Self>, id: &str, c: luma_hop_net::Conn) {
        let mut first = false;
        self.set(id, |d| first = !std::mem::replace(&mut d.watched, true));
        if !first { return; }
        let (s, id) = (self.clone(), id.to_string());
        tokio::spawn(async move {
            let why = c.conn.closed().await;
            s.set(&id, |d| d.watched = false);
            if matches!(why, luma_hop_net::quinn::ConnectionError::LocallyClosed) { return; } // nobody used it
            let _ = Box::pin(s.open(&id)).await;
        });
    }
    /// It went away: it is tried again soon, then less and less often, for ten minutes. After that nobody calls it by himself;
    /// what an app asks may reach it, and then its page has to know.
    fn seek(self: &Arc<Self>, id: &str, link: &Arc<Link>) {
        let mut first = false;
        self.set(id, |d| first = !std::mem::replace(&mut d.sought, true));
        if !first { return; }
        let (s, id, up, w) = (self.clone(), id.to_string(), link.up.clone(), Arc::downgrade(link));
        tokio::spawn(async move {
            let mut waits = [3, 5, 5, 10, 15].into_iter().chain([30; 18]);
            loop {
                let heard = up.notified();
                let away = s.open.lock().unwrap().get(&id).is_some_and(|d| std::ptr::eq(Arc::as_ptr(&d.link), w.as_ptr()) && d.state == State::Away);
                let Some(link) = w.upgrade().filter(|_| away) else { break };
                if !link.connected() {
                    drop(link);
                    match waits.next() { Some(t) => { let _ = tokio::time::timeout(Duration::from_secs(t), heard).await; } None => heard.await }
                    let Some(link) = w.upgrade() else { break };
                    if !link.connected() && link.drives().await == Err(libc::EHOSTUNREACH) { continue; }
                }
                s.set(&id, |d| d.sought = false);
                let _ = Box::pin(s.open(&id)).await;
                return;
            }
            s.set(&id, |d| d.sought = false);
        });
    }
    /// A save that waits for the device: the person is told where they are, in the app that saves, until it is over.
    fn mind(self: &Arc<Self>, id: &str, name: &str, link: &Arc<Link>) {
        let (s, id, name, news, w) = (self.clone(), id.to_string(), name.to_string(), link.waits.clone(), Arc::downgrade(link));
        tokio::spawn(async move {
            loop {
                news.notified().await;
                let waits = || w.upgrade().is_some_and(|l| l.saving().is_some() && !l.connected());
                if w.strong_count() == 0 { return; }
                if !waits() { continue; }
                tokio::time::sleep(Duration::from_secs(3)).await; // back in a moment: nobody needs to know
                let Some(file) = w.upgrade().filter(|_| waits()).and_then(|l| l.saving()) else { continue };
                let told = match s.bus.get() { Some(b) if s.session.is_some() => waiting(b, &name, &file).await, _ => None };
                while w.upgrade().is_some_and(|l| l.saving().is_some()) { news.notified().await; }
                if let (Some(b), Some(n)) = (s.bus.get(), told) { let _ = b.call_method(Some(NOTES), "/org/freedesktop/Notifications", Some(NOTES), "CloseNotification", &n).await; }
                if w.upgrade().is_some_and(|l| l.connected()) { let _ = Box::pin(s.open(&id)).await; } // its page is there again
            }
        });
    }
}

#[zbus::interface(name = "org.projectluma.Files1")]
impl Files1 {
    async fn list(&self, #[zbus(header)] h: zbus::message::Header<'_>) -> (Vec<Dict>, Vec<Dict>, bool) {
        let s = &self.0;
        s.asked();
        if let (Some(x), Some(who)) = (&s.session, h.sender()) { x.listeners.lock().unwrap().insert(who.to_string()); }
        let open = s.open.lock().unwrap();
        let all = s.devices().into_iter().map(|p| {
            let id = p.device.clone();
            let d = open.get(&id);
            let name = d.map_or_else(|| folder(&p.name), |d| d.name.clone());
            let at = s.place.join(&name);
            let _ = std::fs::create_dir(&at); // empty until it is opened; Filer goes there first
            let drives: Vec<HashMap<&str, Value>> = d.map_or(&[][..], |d| &d.drives).iter().map(|r| HashMap::from([
                ("id", Value::from(r.name.as_str())), ("name", r.name.as_str().into()), ("kind", r.kind.as_str().into()), ("note", r.note.as_str().into()),
                ("size", r.size.into()), ("free", r.free.into()), ("here", r.here.into()), ("path", at.join(&r.name).to_string_lossy().into_owned().into())])).collect();
            let state = match d.map_or(State::Idle, |d| d.state) { State::Idle => "idle", State::Connecting => "connecting", State::Here => "here", State::Away => "away" };
            let state = if !p.here && state != "here" { "off" } else if state == "away" && d.is_some_and(|d| d.link.no_way.load(Relaxed)) { "no-route" } else { state };
            // Slower than 1 MB/s: a film doesn't play, and a big file takes minutes.
            let way = d.map_or("", |d| if state == "here" && (1..1_000_000).contains(&d.link.pace.load(Relaxed)) { "slow" } else { d.way });
            HashMap::from([
                ("id".into(), val(id.as_str())), ("name".into(), val(p.name.as_str())), ("kind".into(), val(p.kind.as_str())), ("seen".into(), val(p.seen)), ("owner".into(), val("")), ("state".into(), val(state)), ("needs".into(), val(d.map_or("none", |d| door(d.needs)))),
                ("way".into(), val(way)), ("pace".into(), val(d.map_or(0, |d| d.link.pace.load(Relaxed)))), ("path".into(), val(at.to_string_lossy().as_ref())), ("drives".into(), val(drives))])
        }).collect();
        (all, s.session.as_ref().map_or(vec![], |x| x.local()), s.session.as_ref().is_some_and(|s| s.on.load(Relaxed)))
    }
    /// "On My Other Devices" at a drive of this computer: its number in `List`.
    async fn set_shared(&self, drive: &str, on: bool) -> zbus::fdo::Result<()> {
        let s = &self.0;
        s.asked();
        let Some(x) = &s.session else { return Err(zbus::fdo::Error::NotSupported("no session".into())) };
        x.say(drive, on).ok_or_else(|| failed("no such drive"))?;
        x.plugged.notify_one();
        Ok(())
    }
    /// The devices that were let in here: id, name, since (seconds), using (now).
    async fn users(&self) -> Vec<Dict> { self.0.asked(); self.0.users() }
    /// It has to ask again, and what it does now ends: Stop, and "Remove access".
    async fn stop(&self, id: &str) -> zbus::fdo::Result<()> {
        let s = &self.0;
        s.asked();
        let k = s.key_of(id).ok_or_else(|| failed("no such device"))?;
        s.take_back(&k).await.map_err(failed)?;
        s.is_out(&[k]).await;
        s.changed().await;
        Ok(())
    }
    /// "Take Back All": every device has to ask again.
    async fn stop_all(&self) -> zbus::fdo::Result<()> {
        let s = &self.0;
        s.asked();
        let Some(x) = &s.session else { return Ok(()) };
        let all: Vec<String> = crate::grants::Grants::open(x.state.join("grants.json")).all().into_iter().map(|(k, _)| k).collect();
        for k in &all { s.take_back(k).await.map_err(failed)?; }
        s.is_out(&all).await;
        s.changed().await;
        Ok(())
    }
    /// How much the earlier versions take that are kept here of what other devices changed or deleted.
    async fn earlier_versions(&self) -> u64 {
        self.0.asked();
        let all = self.0.kept();
        tokio::task::spawn_blocking(move || all.iter().map(|p| crate::keep::size(p)).sum()).await.unwrap_or(0)
    }
    async fn clear_earlier_versions(&self) -> zbus::fdo::Result<()> {
        self.0.asked();
        let all = self.0.kept();
        tokio::task::spawn_blocking(move || all.iter().try_for_each(|p| crate::keep::clear(p))).await.map_err(failed)?.map_err(failed)
    }
    /// open, confirm. What it needs afterwards.
    #[zbus(name = "Do")]
    async fn act(&self, id: &str, what: &str, #[zbus(header)] h: zbus::message::Header<'_>, #[zbus(connection)] bus: &zbus::Connection) -> zbus::fdo::Result<String> {
        let s = &self.0;
        s.asked();
        match what {
            "open" => Ok(door(s.open(id).await.map_err(failed)?).into()),
            // After a restart here: the other device takes this one's word that its person is there, so the person is asked.
            "confirm" => {
                let link = s.link(id).await.map_err(failed)?;
                if !account::person(bus, &h.sender().ok_or_else(|| failed("no caller"))?.to_string(), "org.projectluma.files.open-device").await.map_err(failed)? { return Err(zbus::fdo::Error::AccessDenied("not confirmed".into())); }
                let d = link.knock(None).await.map_err(failed)?;
                s.set(id, |x| { x.state = State::Here; x.needs = d; });
                Ok(door(if d == Door::Open { s.open(id).await.map_err(failed)? } else { d }).into())
            }
            _ => Err(zbus::fdo::Error::NotSupported(what.into())),
        }
    }
    /// The person cancelled a copy of this file, or to it. An app that waits for a device that is away can't be told
    /// otherwise: it is inside the write that waits. False: that device is away, and keeps nothing of it by itself.
    async fn give_up(&self, path: &str) -> zbus::fdo::Result<bool> {
        let s = &self.0;
        s.asked();
        let open = s.open.lock().unwrap();
        let mut here = true;
        for d in open.values() {
            if let Ok(rest) = std::path::Path::new(path).strip_prefix(s.place.join(&d.name)) { d.link.give_up(std::os::unix::ffi::OsStrExt::as_bytes(rest.as_os_str()).to_vec()); here = d.link.connected(); }
        }
        Ok(here)
    }
    /// Somebody has this folder in front of them, or no longer: what changes there is told at once, and nothing is asked
    /// again and again for it.
    async fn look(&self, path: &str, on: bool, #[zbus(header)] h: zbus::message::Header<'_>, #[zbus(connection)] bus: &zbus::Connection) -> zbus::fdo::Result<()> {
        let s = &self.0;
        s.asked();
        let who = h.sender().ok_or_else(|| failed("no caller"))?.to_owned();
        let (id, rest, away) = {
            let open = s.open.lock().unwrap();
            let at = std::path::Path::new(path);
            let Some((id, d, rest)) = open.iter().find_map(|(id, d)| Some((id, d, at.strip_prefix(s.place.join(&d.name)).ok()?))) else { return Ok(()) };
            (id.clone(), std::os::unix::ffi::OsStrExt::as_bytes(rest.as_os_str()).to_vec(), !d.link.connected() && d.state == State::Here)
        };
        let first = {
            let mut l = s.looks.lock().unwrap();
            let first = on && !l.contains_key(who.as_str());
            let mine = l.entry(who.to_string()).or_default();
            if on { if mine.len() < 64 { mine.push((id.clone(), rest)); } } else if let Some(i) = mine.iter().position(|m| *m == (id.clone(), rest.clone())) { mine.swap_remove(i); }
            first
        };
        s.looked();
        if first {
            let (s, bus) = (s.clone(), bus.clone());
            tokio::spawn(async move {
                use futures_util::StreamExt;
                let end = async {
                    let dbus = zbus::fdo::DBusProxy::new(&bus).await.ok()?;
                    let mut heard = dbus.receive_name_owner_changed_with_args(&[(0, who.as_str())]).await.ok()?;
                    if dbus.name_has_owner(who.as_ref().into()).await.ok()? { heard.next().await; }
                    Some(())
                };
                end.await;
                s.looks.lock().unwrap().remove(who.as_str());
                s.looked();
            });
        }
        if on && away { let s = s.clone(); tokio::spawn(async move { let _ = s.open(&id).await; }); } // nobody used it for a while
        Ok(())
    }
    /// The other device's password, from a pipe.
    async fn authenticate(&self, id: &str, password: OwnedFd) -> zbus::fdo::Result<String> {
        let s = &self.0;
        let link = s.link(id).await.map_err(failed)?;
        let p = tokio::task::spawn_blocking(move || { use std::io::Read; let mut p = Vec::with_capacity(1025); std::fs::File::from(std::os::fd::OwnedFd::from(password)).take(1025).read_to_end(&mut p).map(|_| p) }).await.map_err(failed)?.map_err(failed)?;
        let d = link.knock(Some(p)).await.map_err(failed)?;
        s.set(id, |x| { x.state = State::Here; x.needs = d; });
        Ok(door(if d == Door::Open { s.open(id).await.map_err(failed)? } else { d }).into())
    }
    /// "Open this computer's files from my other devices". Turning it on asks for the person; off is off at once.
    async fn set_allowed(&self, on: bool, #[zbus(header)] h: zbus::message::Header<'_>, #[zbus(connection)] bus: &zbus::Connection) -> zbus::fdo::Result<()> {
        let s = &self.0;
        s.asked();
        let Some(x) = &s.session else { return Err(zbus::fdo::Error::NotSupported("no session".into())) };
        if on == x.on.load(Relaxed) { return Ok(()); }
        if on && !account::person(bus, &h.sender().ok_or_else(|| failed("no caller"))?.to_string(), "org.projectluma.files.share").await.map_err(failed)? { return Err(zbus::fdo::Error::AccessDenied("not confirmed".into())); }
        let flag = x.state.join("on");
        if on { std::fs::write(&flag, b"").map_err(failed)?; } else if let Err(e) = std::fs::remove_file(&flag) { if e.kind() != io::ErrorKind::NotFound { return Err(failed(e)); } }
        x.on.store(on, Relaxed);
        s.serve().await.map_err(failed)?;
        x.news.notify_one(); // the drives with it
        s.changed().await;
        Ok(())
    }
    #[zbus(signal)]
    async fn changed(e: &SignalEmitter<'_>) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn trouble(e: &SignalEmitter<'_>, device: &str, what: &str, file: &str) -> zbus::Result<()>;
}

impl Service {
    fn asked(&self) { if let Some(s) = &self.session { *s.used.lock().unwrap() = std::time::Instant::now(); } }

    /// `serve` runs exactly while the switch is on, and knows who may come. Told to the account's devices.
    async fn serve(self: &Arc<Self>) -> io::Result<()> {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
        let Some(x) = &self.session else { return Ok(()) };
        let mut now = x.serving.lock().await;
        let port = now.as_ref().map_or(0, |s| s.port);
        let disks = x.disks();
        // It is confined to these places once and for all. A drive somewhere else needs a new process.
        let media: Vec<PathBuf> = [x.media.clone()].into_iter().chain(["/mnt", "/media", "/srv"].iter().map(PathBuf::from)).filter_map(|p| p.canonicalize().ok()).collect(); // one that isn't there yet can't be named
        let more: Vec<PathBuf> = disks.iter().map(|d| d.path.clone()).filter(|p| !p.as_os_str().is_empty() && !media.iter().any(|m| p.starts_with(m))).collect();
        if now.as_ref().is_some_and(|s| disks.iter().any(|d| !d.path.as_os_str().is_empty() && !s.media.iter().any(|m| d.path.starts_with(m)))) { if let Some(s) = now.take() { s.end().await; } }
        if !x.on.load(Relaxed) {
            if let Some(s) = now.take() { s.end().await; }
        } else {
            if now.as_mut().is_some_and(|s| !matches!(s.child.try_wait(), Ok(None))) { log::error!("the files' process ended by itself: started anew"); *now = None; }
            if now.is_none() {
                let mut c = tokio::process::Command::new("/proc/self/exe");
                c.args(["serve", "--feed"]).stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).kill_on_drop(true);
                let door = std::os::fd::AsRawFd::as_raw_fd(&x.door);
                // SAFETY: only calls that are allowed between fork and exec. No new privileges: it is the same setgid file.
                unsafe { c.pre_exec(move || {
                    if libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 || libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) != 0 || libc::dup2(door, crate::DOOR) < 0 { return Err(io::Error::last_os_error()); }
                    if door == crate::DOOR && libc::fcntl(door, libc::F_SETFD, 0) != 0 { return Err(io::Error::last_os_error()); }
                    Ok(())
                }); }
                let mut child = c.spawn()?;
                let mut feed = child.stdin.take().unwrap();
                let name = std::fs::read_to_string("/etc/hostname").unwrap_or_default().trim().to_string();
                let start = crate::Start { key: x.key.clone(), name, home: x.home.clone(), media: media.iter().chain(&more).cloned().collect(), state: x.state.clone(), port };
                let media = start.media.clone();
                feed.write_all(format!("{}\n", serde_json::to_string(&start)?).as_bytes()).await?;
                let mut out = tokio::io::BufReader::new(child.stdout.take().unwrap()).lines();
                let port = tokio::time::timeout(Duration::from_secs(20), out.next_line()).await.map_err(io::Error::other)??.and_then(|l| l.strip_prefix("port ")?.parse().ok()).ok_or_else(|| io::Error::other("the files' process didn't start"))?;
                *now = Some(Serving { child, feed, port, media });
                x.users.lock().unwrap().clear();
                // Who uses files here, as it says.
                let me = self.clone();
                tokio::spawn(async move { while let Ok(Some(l)) = out.next_line().await {
                    let Some((what, key)) = l.split_once(' ') else { continue };
                    if what == "signal" { if let Some(b) = crate::base64(key) { me.session.as_ref().unwrap().far.send(crate::away::For::Asks, &b); } continue; }
                    { let x = me.session.as_ref().unwrap(); if what == "hurt" { x.plugged.notify_one(); continue; } let mut u = x.users.lock().unwrap(); if what == "uses" { u.insert(key.into()); } else { u.remove(key); } }
                    me.changed().await;
                } });
            }
            let members = self.members.lock().unwrap().iter().filter_map(|p| Some(crate::Member { key: p.key?.to_hex(), device: p.device.clone(), name: p.name.clone() })).collect();
            let line = format!("{}\n", serde_json::to_string(&crate::News { members: Some(members), drives: Some(disks), ..Default::default() })?);
            now.as_mut().unwrap().feed.write_all(line.as_bytes()).await?;
            self.reach();
        }
        Ok(())
    }
    /// Where this computer is, said to Connect. That takes as long as Connect's server does, without a network half a
    /// minute: nothing else may wait for it, least of all "Stop".
    async fn offer(&self, bus: &zbus::Connection) {
        let Some(x) = &self.session else { return };
        let port = x.serving.lock().await.as_ref().map(|s| (s.port, true));
        let port = match port { None => self.node.lock().await.as_ref().map(|n| (n.local().port, false)), p => p };
        // Said again before it runs out, or when it is another one. Not at every news: each offer is news to the others.
        let mut last = x.offered.lock().await;
        match port {
            Some(p) => if !last.is_some_and(|(was, at)| was == p && at.elapsed() < Duration::from_secs(280)) { *last = account::publish(bus, p.0, &x.public, p.1).await.then(|| (p, std::time::Instant::now())); }
            None => if last.take().is_some() { account::withdraw(bus).await; }
        }
    }
    /// From now on also in other networks: this device's signals go to the process they are for.
    fn reach(self: &Arc<Self>) {
        let (Some(x), Some(bus)) = (&self.session, self.bus.get()) else { return };
        let (s, rt) = (Arc::downgrade(self), tokio::runtime::Handle::current());
        x.far.join(bus, move |to, b| {
            let (Some(s), b) = (s.upgrade(), b.to_vec()) else { return };
            rt.spawn(async move {
                match to {
                    crate::away::For::Asks => if let Some(n) = &*s.node.lock().await { n.handle_signal(&b); },
                    crate::away::For::Serves => {
                        use tokio::io::AsyncWriteExt;
                        let Ok(l) = serde_json::to_string(&crate::News { signal: Some(crate::away::base64(&b)), ..Default::default() }) else { return };
                        if let Some(p) = &mut *s.session.as_ref().unwrap().serving.lock().await { let _ = p.feed.write_all(format!("{l}\n").as_bytes()).await; }
                    }
                }
            });
        });
    }
    /// The process that serves writes it down itself. While it doesn't run nobody else does.
    async fn take_back(&self, key: &str) -> io::Result<()> {
        let Some(x) = &self.session else { return Ok(()) };
        match x.serving.lock().await.as_mut() {
            Some(p) => { use tokio::io::AsyncWriteExt; p.feed.write_all(format!("{}\n", serde_json::to_string(&crate::News { revoke: Some(key.into()), ..Default::default() })?).as_bytes()).await }
            None => crate::grants::Grants::open(x.state.join("grants.json")).revoke(key),
        }
    }
    /// Until it is written down: whoever asks for the list next must not find them in it. A moment, on a busy computer more.
    async fn is_out(&self, keys: &[String]) {
        let Some(x) = &self.session else { return };
        for _ in 0..100 {
            tokio::time::sleep(Duration::from_millis(30)).await;
            if !crate::grants::Grants::open(x.state.join("grants.json")).all().iter().any(|(k, _)| keys.contains(k)) { return; }
        }
    }
    /// A device that left the account, by itself or because it was lost, must give the password again should it ever come
    /// back. `new`: the account's devices as they are now.
    async fn left(&self, x: &Session, new: &[Peer]) {
        let f = x.state.join("keys.json");
        let was: HashMap<String, String> = std::fs::read(&f).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        let mut now = was.clone();
        now.retain(|d, _| new.iter().any(|p| &p.device == d));
        for p in new { if let Some(k) = p.key { now.insert(p.device.clone(), k.to_hex()); } }
        if now == was { return; }
        for k in was.values().filter(|k| !now.values().any(|n| n == *k)) { if let Err(e) = self.take_back(k).await { log::error!("a device that left keeps its place: {e}"); return; } }
        if let Err(e) = serde_json::to_vec(&now).map_err(io::Error::other).and_then(|b| { let t = x.state.join("keys.new"); std::fs::write(&t, b)?; std::fs::rename(t, f) }) { log::error!("the devices' keys aren't kept: {e}"); }
    }
    fn kept(&self) -> Vec<PathBuf> {
        let Some(x) = &self.session else { return vec![] };
        std::iter::once(x.home.clone()).chain(x.drives.lock().unwrap().now.iter().filter(|d| d.shared && !d.at.is_empty()).map(|d| d.at.clone().into())).map(|p| p.join(crate::jail::KEPT)).collect()
    }
    fn users(&self) -> Vec<Dict> {
        let Some(x) = &self.session else { return vec![] };
        let (now, m) = (x.users.lock().unwrap().clone(), self.members.lock().unwrap());
        crate::grants::Grants::open(x.state.join("grants.json")).all().into_iter().filter_map(|(k, since)| {
            let p = m.iter().find(|p| p.key.is_some_and(|q| q.to_hex() == k))?;
            Some(HashMap::from([("id".into(), val(p.device.as_str())), ("name".into(), val(p.name.as_str())), ("kind".into(), val(p.kind.as_str())), ("since".into(), val(since)), ("using".into(), val(now.contains(&k)))]))
        }).collect()
    }
    fn key_of(&self, id: &str) -> Option<String> { self.members.lock().unwrap().iter().find(|p| p.device == id)?.key.map(|k| k.to_hex()) }

    /// The drives, from the moment the switch is on until it is off.
    async fn drives(self: Arc<Self>, bus: zbus::Connection) {
        use futures_util::StreamExt;
        let x = self.session.as_ref().unwrap();
        let answers = async {
            let rule = "type='signal',interface='org.freedesktop.Notifications',member='ActionInvoked'";
            let Ok(mut heard) = zbus::MessageStream::for_match_rule(rule, &bus, Some(8)).await else { return std::future::pending().await };
            while let Some(m) = heard.next().await {
                let Some((id, what)) = m.ok().and_then(|m| m.body().deserialize::<(u32, String)>().ok()) else { continue };
                let drive = x.drives.lock().unwrap().asked.remove(&id);
                if let (Some(d), "dont") = (drive, what.as_str()) { x.say(&d, false); x.plugged.notify_one(); }
            }
        };
        let looks = async {
            loop {
                let me = self.clone();
                let (changed, tell, shut) = tokio::task::spawn_blocking(move || me.session.as_ref().unwrap().look()).await.unwrap_or_default();
                for node in shut { if watch::open(&node).await { x.plugged.notify_one(); } }
                if changed {
                    let port = async || x.serving.lock().await.as_ref().map(|s| s.port);
                    let was = port().await;
                    if let Err(e) = self.serve().await { log::error!("serving: {e}"); }
                    if port().await != was { x.news.notify_one(); } // `keep_up` offers it
                    self.changed().await;
                }
                if let Some(node) = x.hurt() {
                    self.serve().await.inspect_err(|e| log::error!("serving: {e}")).ok(); // it lets go of it
                    match watch::mend(&node).await { Ok(true) => log::info!("{node} is repaired"), r => log::error!("{node} can't be repaired: {r:?}") }
                    x.plugged.notify_one();
                    x.drives.lock().unwrap().now.clear(); // whatever came of it is news
                }
                for d in tell { if let Some(id) = notify(&bus, &d).await { x.drives.lock().unwrap().asked.insert(id, d.id); } }
                x.plugged.notified().await;
                tokio::time::sleep(Duration::from_millis(400)).await; // plugging in is several events
            }
        };
        tokio::select! { _ = watch::hear(x.plugged.clone()) => {}, _ = answers => {}, _ = looks => {} }
    }

    /// The list again, from Connect. A device that is no longer in the account is out at once.
    async fn refresh(self: &Arc<Self>, bus: &zbus::Connection) {
        let (Some(x), Some(mut new)) = (&self.session, account::read(bus).await) else { return };
        x.told.store(true, Relaxed);
        {
            let mut seen = x.shared.lock().unwrap();
            let was = seen.clone();
            seen.retain(|id| new.iter().any(|p| &p.device == id));
            for p in &new { if p.shares { seen.insert(p.device.clone()); } else if p.key.is_some() { seen.remove(&p.device); } }
            if *seen != was { if let Ok(b) = serde_json::to_vec(&*seen) { let (f, t) = (x.state.join("shared.json"), x.state.join("shared.new")); let _ = std::fs::write(&t, b).and_then(|_| std::fs::rename(&t, &f)); } }
        }
        account::keep(&mut new, &self.members.lock().unwrap());
        x.far.who_is_near(new.iter().filter(|p| p.near).filter_map(|p| p.key).collect());
        self.left(x, &new).await;
        let left: Vec<String> = { let m = self.members.lock().unwrap(); new.iter().filter(|p| !p.here && m.iter().any(|o| o.device == p.device && o.here)).map(|p| p.device.clone()).collect() };
        // One that couldn't be reached and says now where it is: worth another try, and whoever looks at it makes it.
        let back: Vec<(String, Vec<std::net::SocketAddr>)> = { let m = self.members.lock().unwrap(); new.iter().filter(|p| p.here && m.iter().any(|o| o.device == p.device && (!o.here || o.addrs != p.addrs))).map(|p| (p.device.clone(), p.addrs.clone())).collect() };
        let mut again = vec![];
        // Also in the middle of a call: whoever calls the old place would go on doing so.
        for (id, addrs) in back { self.set(&id, |d| { d.link.moved_to(addrs); if d.state == State::Away { d.state = State::Idle; if d.mount.is_some() || d.sought { again.push(id.clone()); } } }); }
        let changed = { let mut m = self.members.lock().unwrap(); let c = *m != new; *m = new; c };
        for id in again { let s = self.clone(); tokio::spawn(async move { let _ = Box::pin(s.open(&id)).await; }); }
        let out: Vec<Device> = { let ids: Vec<String> = self.devices().into_iter().map(|p| p.device).collect(); let mut open = self.open.lock().unwrap(); let gone: Vec<String> = open.keys().filter(|k| !ids.contains(k)).cloned().collect(); gone.iter().filter_map(|k| open.remove(k)).collect() };
        drop(out); // unmounts
        for id in left { // its offer ran out or was taken back: is it still there?
            let Some(link) = self.open.lock().unwrap().get(&id).map(|d| d.link.clone()).filter(|l| l.connected()) else { continue };
            let s = self.clone();
            tokio::spawn(async move {
                if matches!(tokio::time::timeout(Duration::from_secs(3), link.drives()).await, Ok(Ok(_))) { return; }
                link.leave().await;
                s.set(&id, |d| d.state = State::Away);
                s.changed().await;
            });
        }
        if changed { self.changed().await; }
    }
    async fn keep_up(self: Arc<Self>, bus: zbus::Connection) -> io::Result<()> {
        use futures_util::StreamExt;
        let x = self.session.as_ref().unwrap();
        let rule = format!("type='signal',sender='{}',interface='{}'", account::SYNC, account::SYNC);
        let mut heard = zbus::MessageStream::for_match_rule(rule.as_str(), &bus, Some(32)).await.map_err(io::Error::other)?;
        // Always taken off the line: news nobody reads would hold up the answers behind it.
        let me = self.clone();
        tokio::spawn(async move { while let Some(m) = heard.next().await {
            if m.is_ok_and(|m| m.header().member().is_some_and(|n| matches!(n.as_str(), "FilesPeersChanged" | "StateChanged"))) { me.session.as_ref().unwrap().news.notify_one(); }
        } });
        let mut drives: Option<tokio::task::JoinHandle<()>> = None;
        loop {
            self.refresh(&bus).await;
            match (x.on.load(Relaxed), &drives) {
                (true, None) => drives = Some(tokio::spawn(self.clone().drives(bus.clone()))),
                (false, Some(d)) => { d.abort(); drives = None; x.drives.lock().unwrap().now.clear(); }
                _ => {}
            }
            if let Err(e) = self.serve().await { log::error!("serving: {e}"); }
            self.offer(&bus).await;
            let mut busy = x.on.load(Relaxed) || !self.open.lock().unwrap().is_empty();
            // Nobody waits for the files of other devices who has none: said once, and over, whoever is listening.
            let alone = !busy && x.told.load(Relaxed) && self.members.lock().unwrap().is_empty();
            if !busy && !alone {
                let dbus = zbus::fdo::DBusProxy::new(&bus).await.map_err(io::Error::other)?;
                let all: Vec<String> = x.listeners.lock().unwrap().iter().cloned().collect();
                for l in all {
                    let there = match zbus::names::BusName::try_from(l.as_str()) { Ok(n) => dbus.name_has_owner(n).await.unwrap_or(false), Err(_) => false };
                    if there { busy = true; } else { x.listeners.lock().unwrap().remove(&l); }
                }
            }
            // An offer is good for ten minutes. Without the switch and without an open device nothing is left to do here.
            // Connect may be busy just after signing in: until it has taken the offer nobody finds this computer.
            let unsaid = x.on.load(Relaxed) && x.offered.lock().await.is_none();
            let until = tokio::time::Instant::now() + Duration::from_secs(if alone { 6 } else if unsaid { 15 } else if self.node.lock().await.is_some() || x.on.load(Relaxed) { 290 } else { 60 });
            tokio::select! {
                _ = x.news.notified() => {}
                _ = tokio::time::sleep_until(until) => { if !busy && x.used.lock().unwrap().elapsed() > Duration::from_secs(if alone { 5 } else { 55 }) { return Ok(()); } }
            }
            tokio::time::sleep(Duration::from_millis(200)).await; // several at once are one
        }
    }
}

impl Serving {
    async fn end(mut self) { drop(self.feed); let _ = tokio::time::timeout(Duration::from_secs(2), self.child.wait()).await; let _ = self.child.start_kill();
        // One that waits for a slow disk goes when the disk has answered; nobody waits for that here.
        let _ = tokio::time::timeout(Duration::from_secs(2), self.child.wait()).await; }
}

impl Session {
    /// What is plugged in now: whether that's news, what the person should hear about, and disks inside this computer that were opened here before and aren't now. One that never was stays closed until somebody does.
    fn look(&self) -> (bool, Vec<Drive>, Vec<String>) {
        let mut d = self.drives.lock().unwrap();
        // What another person at this computer plugged in is theirs.
        let facts: Vec<_> = d.watch.look().into_iter().filter(|f| !f.at.starts_with("/run/media/") || std::path::Path::new(&f.at).starts_with(&self.media)).collect();
        let user = std::env::var("USER").unwrap_or_default();
        let full = std::fs::read_to_string("/etc/passwd").ok().and_then(|p| Some(p.lines().find(|l| l.split(':').next() == Some(&user))?.split(':').nth(4)?.split(',').next()?.to_string())).unwrap_or_default();
        let was = d.book.clone();
        let (now, tell) = d.book.look(crate::keep::now() / 1000, &facts, &[&user, &full]);
        let shut = now.iter().filter(|x| x.here && x.shared && x.looked && x.at.is_empty() && facts.iter().any(|f| f.node == x.node && !crate::drives::can_be_pulled(f)) && !d.tried.contains(&x.id)).map(|x| (x.id.clone(), x.node.clone())).collect::<Vec<_>>();
        for (id, _) in &shut { d.tried.insert(id.clone()); }
        if d.book.differs(&was) { self.write(&d.book); }
        let changed = d.now != now;
        d.now = now;
        (changed, tell, shut.into_iter().map(|(_, n)| n).collect())
    }
    /// A drive that needs a repair and gets one now. FAT and its like have no journal: without this one power cut would
    /// leave it closed until somebody knows what to do. A disk inside the computer takes a password for that: it says that
    /// it is damaged, and stays as it is.
    fn hurt(&self) -> Option<String> {
        let mut d = self.drives.lock().unwrap();
        let i = d.now.iter().position(|x| x.hurt && x.kind != "disk" && !x.at.is_empty() && !d.mended.get(&x.id).is_some_and(|t| t.elapsed() < Duration::from_secs(3600)))?;
        let (id, node) = (d.now[i].id.clone(), d.now[i].node.clone());
        d.mended.insert(id, std::time::Instant::now());
        d.now[i].at.clear();
        Some(node)
    }
    fn write(&self, b: &Book) {
        let (f, t) = (self.state.join("drives.json"), self.state.join("drives.new"));
        if let Err(e) = serde_json::to_vec(b).map_err(io::Error::other).and_then(|b| std::fs::write(&t, b)).and_then(|_| std::fs::rename(&t, &f)) { log::error!("what was said about drives isn't kept: {e}"); }
    }
    /// What the person says about a drive: by its number, or by /dev/... as Filer knows it.
    fn say(&self, drive: &str, share: bool) -> Option<()> {
        let mut d = self.drives.lock().unwrap();
        let id = d.now.iter().find(|x| x.id == drive || x.here && !x.node.is_empty() && drive.strip_prefix("/dev/") == Some(&x.node)).map(|x| x.id.clone())?;
        d.book.set(&id, share);
        self.write(&d.book);
        Some(())
    }
    /// A drive called like a folder in the person's home would hide that folder.
    fn shown(&self, name: &str) -> String { if self.home.join(name).symlink_metadata().is_ok() { format!("{name} (drive)") } else { name.into() } }
    /// For the other devices. A drive nobody has opened here yet may be anybody's: it waits until it was looked at.
    fn disks(&self) -> Vec<crate::Disk> {
        self.drives.lock().unwrap().now.iter().filter(|d| d.looked && (d.shared || d.locked && d.off.is_none())).map(|d| crate::Disk { name: self.shown(&d.name), path: d.at.clone().into(), kind: d.kind.into(), size: d.size,
            note: if d.locked { "locked" } else if d.hurt { "damaged" } else if d.here && d.at.is_empty() { "closed" } else { "" }.into() }).collect()
    }
    /// For Filer and Settings here.
    fn local(&self) -> Vec<Dict> {
        self.drives.lock().unwrap().now.iter().map(|d| HashMap::from([
            ("id".into(), val(if d.here && !d.node.is_empty() { format!("/dev/{}", d.node) } else { d.id.clone() })), ("key".into(), val(d.id.as_str())), ("name".into(), val(d.name.as_str())), ("kind".into(), val(d.kind)),
            ("path".into(), val(d.at.as_str())), ("here".into(), val(d.here)), ("shared".into(), val(d.shared)), ("locked".into(), val(d.locked)), ("size".into(), val(d.size)),
            ("free".into(), val(if d.at.is_empty() || d.off.is_some() { 0 } else { rustix::fs::statvfs(d.at.as_str()).map_or(0, |s| s.f_bavail * s.f_frsize) })),
            ("why".into(), val(match d.off { None => "", Some(Why::Gadget) => "gadget", Some(Why::Installer) => "installer", Some(Why::OtherSystem) => "other-system", Some(Why::Network) => "network", Some(Why::Disc) => "disc", Some(Why::Image) => "image" }))])).collect()
    }
}

/// The few words this service says itself, in the person's language.
fn say(en: &str) -> String {
    let l = ["LC_ALL", "LC_MESSAGES", "LANG"].iter().find_map(|v| std::env::var(v).ok().filter(|v| !v.is_empty())).unwrap_or_default();
    if !l.starts_with("pl") { return en.into(); }
    match en { "%s is on your other devices too." => "%s jest też na innych Twoich urządzeniach.", "Don't Share" => "Nie udostępniaj",
        "“%f” isn't saved yet" => "„%f” nie jest jeszcze zapisany", "%s can't be reached. It's saved as soon as %s is back." => "%s jest nieosiągalne. Zapis nastąpi, gdy tylko wróci.", _ => en }.into()
}
const NOTES: &str = "org.freedesktop.Notifications";
async fn waiting(bus: &zbus::Connection, device: &str, file: &str) -> Option<u32> {
    let hints = HashMap::from([("desktop-entry", Value::from("org.gnome.Nautilus"))]);
    bus.call_method(Some(NOTES), "/org/freedesktop/Notifications", Some(NOTES), "Notify",
        &("Filer", 0u32, "network-offline", say("“%f” isn't saved yet").replace("%f", file), say("%s can't be reached. It's saved as soon as %s is back.").replace("%s", device), Vec::<String>::new(), hints, 0i32)).await
        .inspect_err(|e| log::info!("a notification: {e}")).ok()?.body().deserialize().ok()
}
/// Once for each drive: that it is there on the other devices, and the way out.
async fn notify(bus: &zbus::Connection, d: &Drive) -> Option<u32> {
    let icon = match d.kind { "card" => "media-flash", "usb" => "media-removable", _ => "drive-harddisk" };
    let hints = HashMap::from([("desktop-entry", Value::from("org.gnome.Nautilus"))]);
    bus.call_method(Some("org.freedesktop.Notifications"), "/org/freedesktop/Notifications", Some("org.freedesktop.Notifications"), "Notify",
        &("Filer", 0u32, icon, say("%s is on your other devices too.").replace("%s", &d.name), "", vec!["dont".to_string(), say("Don't Share")], hints, -1i32)).await
        .inspect_err(|e| log::info!("a notification: {e}")).ok()?.body().deserialize().ok()
}

/// Where other devices appear, for a person's session.
pub fn place() -> Option<PathBuf> {
    let me = std::env::var("USER").unwrap_or_default();
    let p = PathBuf::from("/run/media").join(if me.is_empty() || me.contains('/') || me.starts_with('.') { "nobody".into() } else { me }).join("devices");
    if p.is_dir() { Some(p) } else { Some(std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).filter(|p| p.is_absolute())?.join("luma-devices")) }
}
/// Devices mounted at `at` or in it by a process that died there: nobody answers in them, and nothing can be opened in
/// their place. Read from the kernel's list: to look at one of them is to ask it.
fn dead(info: &str, at: &std::path::Path) -> Vec<PathBuf> {
    info.lines().filter_map(|l| { let (a, b) = l.split_once(" - ")?; let p = PathBuf::from(watch::plain(a.split(' ').nth(4)?)); (b.starts_with("fuse.luma-device ") && p.starts_with(at)).then_some(p) }).collect()
}
/// Only where this process has nothing mounted itself.
pub fn clear_dead(at: &std::path::Path) {
    for p in dead(&std::fs::read_to_string("/proc/self/mountinfo").unwrap_or_default(), at) {
        let r = std::process::Command::new("fusermount3").args(["-u", "-z", "--"]).arg(&p).status();
        log::info!("{}: left behind by an earlier run: {}", p.display(), if r.is_ok_and(|s| s.success()) { "closed" } else { "can't be closed" });
    }
}

/// What a person's session starts: `luma-device-files service`.
pub fn session() -> io::Result<()> {
    let door = crate::auth::open_door()?;
    let env = |n: &str| std::env::var_os(n).map(PathBuf::from).filter(|p| p.is_absolute());
    let home = env("HOME").ok_or_else(|| io::Error::other("no home"))?;
    let state = env("XDG_STATE_HOME").unwrap_or_else(|| home.join(".local/state")).join("luma-device-files");
    { use std::os::unix::fs::DirBuilderExt; std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&state)?; }
    let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?;
    rt.block_on(async move {
        let bus = zbus::Connection::session().await.map_err(io::Error::other)?;
        crate::auth::leave_group()?; // Connect and luma-hop-auth have seen it; nobody was heard before
        let id = account::identity(&bus).await;
        let me = std::env::var("USER").unwrap_or_default();
        let media = PathBuf::from("/run/media").join(if me.is_empty() || me.contains('/') || me.starts_with('.') { "nobody".into() } else { me });
        let place = place().ok_or_else(|| io::Error::other("no place"))?;
        std::fs::create_dir_all(&place)?;
        clear_dead(&place);
        let shared = std::fs::read(state.join("shared.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        let book: Book = std::fs::read(state.join("drives.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        let x = Session { plugged: Default::default(), drives: Mutex::new(Drives { book, ..Default::default() }), users: Default::default(), key: account::hex(&id.pkcs8()), public: id.public(), door, home, media, on: state.join("on").exists().into(), state, serving: Default::default(), offered: Default::default(), news: Default::default(), used: Mutex::new(std::time::Instant::now()), listeners: Default::default(), told: Default::default(), shared: Mutex::new(shared), far: Default::default() };
        let s = Arc::new(Service { id: Mutex::new(Some(id)), node: Default::default(), members: Default::default(), session: Some(x), place, patience: Duration::from_secs(120), start: crate::this_start(std::env::var("LUMA_FILES_START").ok().filter(|_| cfg!(feature = "faults"))), open: Default::default(), bus: Default::default(), looks: Default::default() });
        let _ = s.bus.set(bus.clone());
        s.refresh(&bus).await; // before the name: the first list is a true one
        bus.object_server().at("/org/projectluma/Files1", Files1(s.clone())).await.map_err(io::Error::other)?;
        bus.request_name("org.projectluma.Files1").await.map_err(io::Error::other)?;
        let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
        let r = tokio::select! { r = s.clone().keep_up(bus.clone()) => r, _ = term.recv() => Ok(()), _ = tokio::signal::ctrl_c() => Ok(()) };
        s.open.lock().unwrap().clear();
        if let Some(p) = s.session.as_ref().unwrap().serving.lock().await.take() { p.end().await; }
        account::withdraw(&bus).await;
        r
    })
}

#[cfg(test)]
mod tests {
    #[test]
    fn left_behind() {
        let info = "30 1 0:40 / /run/media/ann/devices/PC\\0402 rw - fuse.luma-device luma-device rw\n31 1 0:41 / /run/media/ann/STICK rw - ext4 /dev/sda1 rw\n32 1 0:42 / /run/media/eve/devices/PC rw - fuse.luma-device luma-device rw\n";
        assert_eq!(super::dead(info, std::path::Path::new("/run/media/ann/devices")), [std::path::PathBuf::from("/run/media/ann/devices/PC 2")]);
    }
}

pub async fn run(id: Identity, members: Peers, place: PathBuf, patience: u64, start: u64) -> io::Result<()> {
    let s = Arc::new(Service { id: Mutex::new(Some(id)), node: Default::default(), members, session: None, place, patience: Duration::from_secs(patience), start, open: Default::default(), bus: Default::default(), looks: Default::default() });
    clear_dead(&s.place);
    let bus = zbus::connection::Builder::session().and_then(|b| b.serve_at("/org/projectluma/Files1", Files1(s.clone()))).map_err(io::Error::other)?.build().await.map_err(io::Error::other)?;
    let _ = s.bus.set(bus.clone());
    bus.request_name("org.projectluma.Files1").await.map_err(io::Error::other)?;
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {} }
    for (_, d) in s.open.lock().unwrap().drain() { drop(d.mount); }
    Ok(())
}
