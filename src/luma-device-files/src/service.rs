// SPDX-License-Identifier: Apache-2.0
//! `org.projectluma.Files1`: what Filer and Settings talk to. A device is connected when somebody opens it and mounted
//! at `<place>/<name>` from then on; nothing asks for it before. That it went away is heard from its connection.
//!
//! It runs while the switch is on, a device is open or a program that asked for the list is there (Filer), and ends a
//! minute after none of that is true.
use crate::account::{self, Peer};
use crate::client::Link;
use crate::grants::Door;
use crate::proto::DriveInfo;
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
struct Device { link: Arc<Link>, name: String, state: State, needs: Door, way: &'static str, drives: Vec<DriveInfo>, mount: Option<fuser::BackgroundSession>, watched: bool }

pub type Peers = Arc<Mutex<Vec<Peer>>>;

/// The process that shows this computer's files, while the switch is on.
struct Serving { child: tokio::process::Child, feed: tokio::process::ChildStdin, port: u16 }
/// Only in a person's session: tests of the other half do without.
struct Session { key: String, public: PeerKey, door: OwnedFdStd, home: PathBuf, media: PathBuf, state: PathBuf, serving: tokio::sync::Mutex<Option<Serving>>, /// What was last offered, and when.
                 offered: tokio::sync::Mutex<Option<((u16, bool), std::time::Instant)>>, on: std::sync::atomic::AtomicBool, news: tokio::sync::Notify, used: Mutex<std::time::Instant>,
                 /// Who has asked for the list and wants to hear of changes.
                 listeners: Mutex<std::collections::HashSet<String>>,
                 /// Devices that have shared: off now, but not forgotten.
                 shared: Mutex<std::collections::BTreeSet<String>> }

struct Service { id: Mutex<Option<Identity>>, node: tokio::sync::Mutex<Option<Node>>, members: Peers, session: Option<Session>, place: PathBuf, patience: Duration, start: u64, open: Mutex<HashMap<String, Device>>, bus: std::sync::OnceLock<zbus::Connection> }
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
    async fn link(&self, id: &str) -> io::Result<Arc<Link>> {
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
            *node = Some(Node::bind(own, Arc::new(move |k: &PeerKey| m.lock().unwrap().iter().any(|p| p.key == Some(*k))), Config { port_mapping: false, relay: false, alpn: crate::proto::ALPN.to_vec(), transport: crate::proto::transport, ..Default::default() }).await?);
        }
        let link = Link::new(node.clone().unwrap(), key, p.addrs, self.patience, self.start);
        // Two devices of one name are two folders.
        let mut name = folder(&p.name);
        let mut open = self.open.lock().unwrap();
        while open.values().any(|d| d.name == name) { name.push_str(" 2"); }
        open.insert(id.into(), Device { link: link.clone(), name, state: State::Idle, needs: Door::Open, way: "", drives: vec![], mount: None, watched: false });
        Ok(link)
    }
    fn set(&self, id: &str, f: impl FnOnce(&mut Device)) { if let Some(d) = self.open.lock().unwrap().get_mut(id) { f(d); } }

    /// Connects, asks what there is, and shows it. What is needed first, if anything.
    async fn open(self: &Arc<Self>, id: &str) -> io::Result<Door> {
        let link = self.link(id).await?;
        if let Some(s) = &self.session { s.news.notify_one(); } // the other device has to know this one's key
        self.set(id, |d| if d.state != State::Here { d.state = State::Connecting });
        self.changed().await;
        let r = link.drives().await;
        let needs = *link.door.lock().unwrap();
        let there = r.is_ok() || r == Err(libc::EACCES) && needs != Door::Open;
        let conn = if r.is_ok() { link.conn().await.ok() } else { None };
        let way = conn.as_ref().and_then(|c| c.route()).map_or("", |r| if format!("{:?}", r.label).to_lowercase().contains("lan") || self.near(id) { "near" } else { "internet" });
        self.set(id, |d| { d.state = if there { State::Here } else { State::Away }; d.needs = if there { needs } else { Door::Open }; d.way = way; if let Ok(all) = r.clone() { d.drives = all; } });
        if r.is_ok() { self.show(id, &link)?; }
        if let Some(c) = conn { self.watch(id, link, c); }
        self.changed().await;
        match r { Ok(_) => Ok(Door::Open), Err(_) if there => Ok(needs), Err(e) => Err(io::Error::from_raw_os_error(e)) }
    }
    fn near(&self, id: &str) -> bool { self.devices().iter().any(|d| d.device == id && d.near) }
    fn show(&self, id: &str, link: &Arc<Link>) -> io::Result<()> {
        let mut open = self.open.lock().unwrap();
        let Some(d) = open.get_mut(id).filter(|d| d.mount.is_none()) else { return Ok(()) };
        let at = self.place.join(&d.name);
        std::fs::create_dir_all(&at)?;
        let f = crate::fs::Fs::new(link.clone(), tokio::runtime::Handle::current());
        let shared = f.shared();
        use fuser::MountOption::*;
        let s = fuser::spawn_mount2(f, &at, &[FSName("luma-device".into()), Subtype("luma-device".into()), NoSuid, NoDev, DefaultPermissions])?;
        tokio::spawn(crate::fs::watch(shared, s.notifier()));
        d.mount = Some(s);
        Ok(())
    }
    /// Hears that the connection ended, by itself or because it was taken back.
    fn watch(self: &Arc<Self>, id: &str, link: Arc<Link>, c: luma_hop_net::Conn) {
        let mut first = false;
        self.set(id, |d| first = !std::mem::replace(&mut d.watched, true));
        if !first { return; }
        let (s, id) = (self.clone(), id.to_string());
        tokio::spawn(async move {
            let why = c.conn.closed().await;
            s.set(&id, |d| d.watched = false);
            if matches!(why, luma_hop_net::quinn::ConnectionError::LocallyClosed) { return; } // nobody used it
            // Who saves goes on by itself; the person hears of it when it isn't back in a moment.
            let (quick, name) = (tokio::time::timeout(Duration::from_secs(4), link.drives()).await, s.open.lock().unwrap().get(&id).map(|d| d.name.clone()).unwrap_or_default());
            if !matches!(quick, Ok(Ok(_))) { if let Some(file) = link.saving() { s.trouble(&name, "away-saving", &file).await; } }
            let _ = Box::pin(s.open(&id)).await;
            // A save that waits brings it back; then its page is there again.
            if link.saving().is_some() { let _ = tokio::time::timeout(s.patience, link.up.notified()).await; let _ = Box::pin(s.open(&id)).await; }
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
            let state = if !p.here && state != "here" { "off" } else { state };
            HashMap::from([
                ("id".into(), val(id.as_str())), ("name".into(), val(p.name.as_str())), ("kind".into(), val(p.kind.as_str())), ("seen".into(), val(p.seen)), ("owner".into(), val("")), ("state".into(), val(state)), ("needs".into(), val(d.map_or("none", |d| door(d.needs)))),
                ("way".into(), val(d.map_or("", |d| d.way))), ("path".into(), val(at.to_string_lossy().as_ref())), ("drives".into(), val(drives))])
        }).collect();
        (all, vec![], s.session.as_ref().is_some_and(|s| s.on.load(Relaxed)))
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
        s.serve(bus).await.map_err(failed)?;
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
    async fn serve(&self, bus: &zbus::Connection) -> io::Result<()> {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
        let Some(x) = &self.session else { return Ok(()) };
        let mut now = x.serving.lock().await;
        if !x.on.load(Relaxed) {
            if let Some(mut s) = now.take() { drop(s.feed); let _ = tokio::time::timeout(Duration::from_secs(2), s.child.wait()).await; let _ = s.child.kill().await; }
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
                let start = crate::Start { key: x.key.clone(), name, home: x.home.clone(), media: vec![x.media.clone()], state: x.state.clone() };
                feed.write_all(format!("{}\n", serde_json::to_string(&start)?).as_bytes()).await?;
                let mut out = tokio::io::BufReader::new(child.stdout.take().unwrap()).lines();
                let port = tokio::time::timeout(Duration::from_secs(20), out.next_line()).await.map_err(io::Error::other)??.and_then(|l| l.strip_prefix("port ")?.parse().ok()).ok_or_else(|| io::Error::other("the files' process didn't start"))?;
                *now = Some(Serving { child, feed, port });
            }
            let members = self.members.lock().unwrap().iter().filter_map(|p| Some(crate::Member { key: p.key?.to_hex(), device: p.device.clone(), name: p.name.clone() })).collect();
            let line = format!("{}\n", serde_json::to_string(&crate::News { members: Some(members), ..Default::default() })?);
            now.as_mut().unwrap().feed.write_all(line.as_bytes()).await?;
        }
        let port = match &*now { Some(s) => Some((s.port, true)), None => { let n = self.node.lock().await; n.as_ref().map(|n| (n.local().port, false)) } };
        // Said again before it runs out, or when it is another one. Not at every news: each offer is news to the others.
        let mut last = x.offered.lock().await;
        match port {
            Some(p) => if !last.is_some_and(|(was, at)| was == p && at.elapsed() < Duration::from_secs(280)) { *last = account::publish(bus, p.0, &x.public, p.1).await.then(|| (p, std::time::Instant::now())); }
            None => if last.take().is_some() { account::withdraw(bus).await; }
        }
        Ok(())
    }
    /// The list again, from Connect. A device that is no longer in the account is out at once.
    async fn refresh(self: &Arc<Self>, bus: &zbus::Connection) {
        let (Some(x), Some(mut new)) = (&self.session, account::read(bus).await) else { return };
        {
            let mut seen = x.shared.lock().unwrap();
            let was = seen.clone();
            seen.retain(|id| new.iter().any(|p| &p.device == id));
            for p in &new { if p.shares { seen.insert(p.device.clone()); } else if p.key.is_some() { seen.remove(&p.device); } }
            if *seen != was { if let Ok(b) = serde_json::to_vec(&*seen) { let (f, t) = (x.state.join("shared.json"), x.state.join("shared.new")); let _ = std::fs::write(&t, b).and_then(|_| std::fs::rename(&t, &f)); } }
        }
        account::keep(&mut new, &self.members.lock().unwrap());
        let left: Vec<String> = { let m = self.members.lock().unwrap(); new.iter().filter(|p| !p.here && m.iter().any(|o| o.device == p.device && o.here)).map(|p| p.device.clone()).collect() };
        let changed = { let mut m = self.members.lock().unwrap(); let c = *m != new; *m = new; c };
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
        loop {
            self.refresh(&bus).await;
            if let Err(e) = self.serve(&bus).await { log::error!("serving: {e}"); }
            let mut busy = x.on.load(Relaxed) || !self.open.lock().unwrap().is_empty();
            if !busy {
                let dbus = zbus::fdo::DBusProxy::new(&bus).await.map_err(io::Error::other)?;
                let all: Vec<String> = x.listeners.lock().unwrap().iter().cloned().collect();
                for l in all {
                    let there = match zbus::names::BusName::try_from(l.as_str()) { Ok(n) => dbus.name_has_owner(n).await.unwrap_or(false), Err(_) => false };
                    if there { busy = true; } else { x.listeners.lock().unwrap().remove(&l); }
                }
            }
            // An offer is good for ten minutes. Without the switch and without an open device nothing is left to do here.
            let until = tokio::time::Instant::now() + Duration::from_secs(if self.node.lock().await.is_some() || x.on.load(Relaxed) { 290 } else { 60 });
            tokio::select! {
                _ = x.news.notified() => {}
                _ = tokio::time::sleep_until(until) => { if !busy && x.used.lock().unwrap().elapsed() > Duration::from_secs(55) { return Ok(()); } }
            }
            tokio::time::sleep(Duration::from_millis(200)).await; // several at once are one
        }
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
        let mut place = media.join("devices");
        if !place.is_dir() { place = env("XDG_RUNTIME_DIR").ok_or_else(|| io::Error::other("no place"))?.join("luma-devices"); std::fs::create_dir_all(&place)?; }
        let shared = std::fs::read(state.join("shared.json")).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        let x = Session { key: account::hex(&id.pkcs8()), public: id.public(), door, home, media, on: state.join("on").exists().into(), state, serving: Default::default(), offered: Default::default(), news: Default::default(), used: Mutex::new(std::time::Instant::now()), listeners: Default::default(), shared: Mutex::new(shared) };
        let s = Arc::new(Service { id: Mutex::new(Some(id)), node: Default::default(), members: Default::default(), session: Some(x), place, patience: Duration::from_secs(120), start: crate::this_start(std::env::var("LUMA_FILES_START").ok().filter(|_| cfg!(feature = "faults"))), open: Default::default(), bus: Default::default() });
        let _ = s.bus.set(bus.clone());
        s.refresh(&bus).await; // before the name: the first list is a true one
        bus.object_server().at("/org/projectluma/Files1", Files1(s.clone())).await.map_err(io::Error::other)?;
        bus.request_name("org.projectluma.Files1").await.map_err(io::Error::other)?;
        let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
        let r = tokio::select! { r = s.clone().keep_up(bus.clone()) => r, _ = term.recv() => Ok(()), _ = tokio::signal::ctrl_c() => Ok(()) };
        s.open.lock().unwrap().clear();
        s.session.as_ref().unwrap().serving.lock().await.take(); // its line ends, and it with it
        account::withdraw(&bus).await;
        r
    })
}

pub async fn run(id: Identity, members: Peers, place: PathBuf, patience: u64, start: u64) -> io::Result<()> {
    let s = Arc::new(Service { id: Mutex::new(Some(id)), node: Default::default(), members, session: None, place, patience: Duration::from_secs(patience), start, open: Default::default(), bus: Default::default() });
    let bus = zbus::connection::Builder::session().and_then(|b| b.serve_at("/org/projectluma/Files1", Files1(s.clone()))).map_err(io::Error::other)?.build().await.map_err(io::Error::other)?;
    let _ = s.bus.set(bus.clone());
    bus.request_name("org.projectluma.Files1").await.map_err(io::Error::other)?;
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {} }
    for (_, d) in s.open.lock().unwrap().drain() { drop(d.mount); }
    Ok(())
}
