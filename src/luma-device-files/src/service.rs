// SPDX-License-Identifier: Apache-2.0
//! `org.projectluma.Files1`: what Filer and Settings talk to. A device is connected when somebody opens it and mounted
//! at `<place>/<name>` from then on; nothing asks for it before. That it went away is heard from its connection.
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
use zbus::zvariant::{OwnedFd, OwnedValue, Value};

type Dict = HashMap<String, OwnedValue>;

#[derive(Clone, Copy, PartialEq, Debug)]
enum State { Idle, Connecting, Here, Away }
struct Device { link: Arc<Link>, name: String, state: State, needs: Door, way: &'static str, drives: Vec<DriveInfo>, mount: Option<fuser::BackgroundSession>, watched: bool }

struct Service { id: Mutex<Option<Identity>>, node: tokio::sync::Mutex<Option<Node>>, members: crate::Members, place: PathBuf, patience: Duration, start: u64, open: Mutex<HashMap<String, Device>>, bus: std::sync::OnceLock<zbus::Connection> }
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
    /// The account's devices: id, key, name, kind, address if it is a fixed one (tests).
    fn devices(&self) -> Vec<(String, PeerKey, serde_json::Value)> {
        let mut all: Vec<_> = self.members.lock().unwrap().iter().filter(|(_, v)| v["this"] != true).map(|(k, v)| (v["device"].as_str().unwrap_or("").to_string(), *k, v.clone())).filter(|(id, ..)| !id.is_empty()).collect();
        all.sort_by(|a, b| a.2["name"].as_str().cmp(&b.2["name"].as_str()).then_with(|| a.0.cmp(&b.0)));
        all
    }
    async fn link(&self, id: &str) -> io::Result<Arc<Link>> {
        let mut node = self.node.lock().await; // one after another, so that nothing is made twice
        if let Some(d) = self.open.lock().unwrap().get(id) { return Ok(d.link.clone()); }
        let (_, key, v) = self.devices().into_iter().find(|d| d.0 == id).ok_or(io::ErrorKind::NotFound)?;
        if node.is_none() {
            let own = self.id.lock().unwrap().take().ok_or_else(|| io::Error::other("no key"))?;
            let m = self.members.clone();
            *node = Some(Node::bind(own, Arc::new(move |k: &PeerKey| m.lock().unwrap().contains_key(k)), Config { port_mapping: false, relay: false, alpn: crate::proto::ALPN.to_vec(), transport: crate::proto::transport, ..Default::default() }).await?);
        }
        let addr = v["addresses"][0].as_str().and_then(|a| Some(std::net::SocketAddr::new(a.parse().ok()?, v["port"].as_u64()? as u16)));
        let link = Link::new(node.clone().unwrap(), key, addr, self.patience, self.start);
        // Two devices of one name are two folders.
        let mut name = folder(v["name"].as_str().unwrap_or("Device"));
        let mut open = self.open.lock().unwrap();
        while open.values().any(|d| d.name == name) { name.push_str(" 2"); }
        open.insert(id.into(), Device { link: link.clone(), name, state: State::Idle, needs: Door::Open, way: "", drives: vec![], mount: None, watched: false });
        Ok(link)
    }
    fn set(&self, id: &str, f: impl FnOnce(&mut Device)) { if let Some(d) = self.open.lock().unwrap().get_mut(id) { f(d); } }

    /// Connects, asks what there is, and shows it. What is needed first, if anything.
    async fn open(self: &Arc<Self>, id: &str) -> io::Result<Door> {
        let link = self.link(id).await?;
        self.set(id, |d| if d.state != State::Here { d.state = State::Connecting });
        self.changed().await;
        let r = link.drives().await;
        let needs = *link.door.lock().unwrap();
        let there = r.is_ok() || r == Err(libc::EACCES) && needs != Door::Open;
        let conn = if r.is_ok() { link.conn().await.ok() } else { None };
        let way = conn.as_ref().and_then(|c| c.route()).map_or("", |r| if format!("{:?}", r.label).to_lowercase().contains("lan") || self.fixed(id) { "near" } else { "internet" });
        self.set(id, |d| { d.state = if there { State::Here } else { State::Away }; d.needs = if there { needs } else { Door::Open }; d.way = way; if let Ok(all) = r.clone() { d.drives = all; } });
        if r.is_ok() { self.show(id, &link)?; }
        if let Some(c) = conn { self.watch(id, link, c); }
        self.changed().await;
        match r { Ok(_) => Ok(Door::Open), Err(_) if there => Ok(needs), Err(e) => Err(io::Error::from_raw_os_error(e)) }
    }
    fn fixed(&self, id: &str) -> bool { self.devices().iter().any(|d| d.0 == id && d.2["addresses"][0].is_string()) }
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
    async fn list(&self) -> (Vec<Dict>, Vec<Dict>, bool) {
        let s = &self.0;
        let open = s.open.lock().unwrap();
        let all = s.devices().into_iter().map(|(id, _, v)| {
            let d = open.get(&id);
            let name = d.map_or_else(|| folder(v["name"].as_str().unwrap_or("Device")), |d| d.name.clone());
            let at = s.place.join(&name);
            let _ = std::fs::create_dir(&at); // empty until it is opened; Filer goes there first
            let drives: Vec<HashMap<&str, Value>> = d.map_or(&[][..], |d| &d.drives).iter().map(|r| HashMap::from([
                ("id", Value::from(r.name.as_str())), ("name", r.name.as_str().into()), ("kind", r.kind.as_str().into()), ("note", r.note.as_str().into()),
                ("size", r.size.into()), ("free", r.free.into()), ("here", r.here.into()), ("path", at.join(&r.name).to_string_lossy().into_owned().into())])).collect();
            let state = match d.map_or(State::Idle, |d| d.state) { State::Idle => "idle", State::Connecting => "connecting", State::Here => "here", State::Away => "away" };
            HashMap::from([
                ("id".into(), val(id.as_str())), ("name".into(), val(v["name"].as_str().unwrap_or("Device"))), ("kind".into(), val(v["kind"].as_str().unwrap_or("computer"))),
                ("owner".into(), val(v["owner"].as_str().unwrap_or(""))), ("state".into(), val(state)), ("needs".into(), val(d.map_or("none", |d| door(d.needs)))),
                ("way".into(), val(d.map_or("", |d| d.way))), ("path".into(), val(at.to_string_lossy().as_ref())), ("drives".into(), val(drives))])
        }).collect();
        (all, vec![], false)
    }
    /// open, confirm. What it needs afterwards.
    #[zbus(name = "Do")]
    async fn act(&self, id: &str, what: &str) -> zbus::fdo::Result<String> {
        let s = &self.0;
        match what {
            "open" => Ok(door(s.open(id).await.map_err(failed)?).into()),
            // The person here has to be asked first, by polkit; until that is connected nobody gets past it.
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
    #[zbus(signal)]
    async fn changed(e: &SignalEmitter<'_>) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn trouble(e: &SignalEmitter<'_>, device: &str, what: &str, file: &str) -> zbus::Result<()>;
}

pub async fn run(id: Identity, members: crate::Members, place: PathBuf, patience: u64, start: u64) -> io::Result<()> {
    let s = Arc::new(Service { id: Mutex::new(Some(id)), node: Default::default(), members, place, patience: Duration::from_secs(patience), start, open: Default::default(), bus: Default::default() });
    let bus = zbus::connection::Builder::session().and_then(|b| b.serve_at("/org/projectluma/Files1", Files1(s.clone()))).map_err(io::Error::other)?.build().await.map_err(io::Error::other)?;
    let _ = s.bus.set(bus.clone());
    bus.request_name("org.projectluma.Files1").await.map_err(io::Error::other)?;
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {} }
    for (_, d) in s.open.lock().unwrap().drain() { drop(d.mount); }
    Ok(())
}
