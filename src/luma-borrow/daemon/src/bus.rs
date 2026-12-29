// SPDX-License-Identifier: Apache-2.0
//! org.projectluma.Borrow1 on the session bus (docs/borrow/dbus.md): what Shell, Hop, Glide and Settings use.
use std::collections::HashMap;

use luma_borrow_proto as wire;
use luma_borrow_proto::{Problem, Secret, SessionId, State};
use tokio::sync::mpsc;
use zbus::fdo;
use zbus::message::Header;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{OwnedValue, Value};

use crate::grants::hex;
use crate::view::{Do, Rect};

pub const NAME: &str = "org.projectluma.Borrow1";
pub const PATH: &str = "/org/projectluma/Borrow1";
pub type Dict = HashMap<String, OwnedValue>;

fn v<'a>(x: impl Into<Value<'a>>) -> OwnedValue { x.into().try_into().expect("no descriptors") }

/// What a method asks `main` for.
pub enum Ask {
    Borrow { request: u32, device: String, session: Option<SessionId>, window: u64, force: bool, size: (u32, u32) },
    ShowOn { request: u32, device: String, window: u64 },
    Cancel(u32),
    GiveBack(SessionId),
    PutAway(SessionId),
    Password { request: u32, password: Secret<1024> },
    Revoke { device: String, done: tokio::sync::oneshot::Sender<bool> },
    Allow { allowed: bool, done: tokio::sync::oneshot::Sender<bool> },
    /// For the connection to that device.
    To(String, Do),
    Session(SessionId, Do),
    Asking { window: u64, asking: bool },
}

impl Ask {
    /// Somebody at this computer wants something. The rest the Shell says by itself.
    pub fn person(&self) -> bool { !matches!(self, Ask::Asking { .. } | Ask::Allow { .. } | Ask::Revoke { .. }) }
}

#[derive(Default, Clone, PartialEq)]
pub struct Shown {
    pub available: bool,
    pub allowed: bool,
    pub sessions: Vec<Row>,
    /// id, name, class, reachable, granted
    pub devices: Vec<(String, String, String, bool, bool)>,
}

#[derive(Clone, PartialEq, Debug)]
pub struct Row { pub id: SessionId, pub device: String, pub name: String, pub borrowed: bool, pub app_id: String, pub title: String, pub state: State, pub windows: Vec<u64>, pub line: &'static str, pub pid: u32, pub request: u32, pub why: wire::Why, pub asking: bool }

impl Row {
    pub fn dict(&self) -> Dict {
        let state = match self.state { State::Here => "here", State::Shown => "shown", State::Waiting => "waiting", State::Ended => "ended" };
        let why = match self.why { _ if self.state != State::Waiting => "", wire::Why::Asleep => "asleep", wire::Why::Locked => "locked", wire::Why::PutAway => "put-away", _ => "line" };
        HashMap::from([("session", v(hex(&self.id))), ("device", v(self.device.as_str())), ("name", v(self.name.as_str())), ("direction", v(if self.borrowed { "borrowed" } else { "lent" })),
            ("app_id", v(self.app_id.as_str())), ("title", v(self.title.as_str())), ("state", v(state)), ("windows", v(self.windows.clone())), ("line", v(self.line)), ("engine", v("luma")), ("pid", v(self.pid)), ("request", v(self.request)), ("why", v(why)), ("asking", v(self.asking))]
            .map(|(k, v)| (k.to_owned(), v)))
    }
}

pub fn reason(p: Problem) -> &'static str {
    match p {
        Problem::NeedPassword => "need-password", Problem::WrongPassword => "wrong-password", Problem::LockedOut => "locked-out", Problem::ViewerLocked => "viewer-locked",
        Problem::Off | Problem::NotMine => "off", Problem::NotFound => "not-found", Problem::CantLeave => "cant-leave", Problem::Busy => "busy", Problem::TooMany => "too-many",
        Problem::Protocol | Problem::Version | Problem::HostFailed => "failed",
    }
}

pub struct Service { pub shown: Shown, pub ask: mpsc::Sender<Ask> }

fn session(s: &str) -> fdo::Result<SessionId> {
    hex::decode(s).ok().and_then(|b| b.try_into().ok()).ok_or_else(|| fdo::Error::InvalidArgs("session".into()))
}

fn request() -> u32 {
    static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(1);
    N.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
}

/// Programs in a sandbox don't get to move windows between computers. The caller, when it may.
async fn outside_sandbox(bus: &zbus::Connection, h: &Header<'_>) -> fdo::Result<String> {
    let denied = || fdo::Error::AccessDenied("not from a sandbox".into());
    let sender = h.sender().ok_or_else(denied)?.to_owned();
    let pid = fdo::DBusProxy::new(bus).await?.get_connection_unix_process_id(sender.clone().into()).await?;
    let root = format!("/proc/{pid}/root");
    let sandboxed = !std::path::Path::new(&root).join("usr").exists() || [".flatpak-info", "snap/snapd/current"].iter().any(|f| std::path::Path::new(&root).join(f).exists());
    if sandboxed { return Err(denied()); }
    Ok(sender.to_string())
}

async fn the_shell(bus: &zbus::Connection, h: &Header<'_>) -> fdo::Result<()> {
    let sender = outside_sandbox(bus, h).await?;
    let shell = crate::dev("LUMA_BORROW_SHELL").unwrap_or_else(|| "org.gnome.Shell".into());
    let owner = fdo::DBusProxy::new(bus).await?.get_name_owner(shell.as_str().try_into().map_err(|_| fdo::Error::Failed("name".into()))?).await?;
    if owner.as_str() == sender { Ok(()) } else { Err(fdo::Error::AccessDenied("the Shell only".into())) }
}

fn place(window: u64, app_id: &str, title: &str, (x, y, width, height): Rect) -> Dict {
    HashMap::from([("window", v(window)), ("app_id", v(app_id)), ("title", v(title)), ("x", v(x)), ("y", v(y)), ("width", v(width)), ("height", v(height))].map(|(k, v)| (k.to_owned(), v)))
}

impl Service {
    /// None: it wasn't there, or said nothing in time.
    async fn answer<T>(&self, seconds: u64, ask: impl FnOnce(tokio::sync::oneshot::Sender<T>) -> Ask) -> Option<T> {
        let (tx, rx) = tokio::sync::oneshot::channel();
        self.ask.send(ask(tx)).await.ok()?;
        tokio::time::timeout(std::time::Duration::from_secs(seconds), rx).await.ok()?.ok()
    }
}

#[zbus::interface(name = "org.projectluma.Borrow1")]
impl Service {
    #[zbus(property)]
    fn available(&self) -> bool { self.shown.available }
    #[zbus(property)]
    fn allowed(&self) -> bool { self.shown.allowed }
    #[zbus(property)]
    fn sessions(&self) -> Vec<Dict> { self.shown.sessions.iter().map(Row::dict).collect() }
    #[zbus(property)]
    fn devices(&self) -> Vec<Dict> {
        self.shown.devices.iter().map(|(id, name, class, reachable, granted)| HashMap::from([("id", v(id.as_str())), ("name", v(name.as_str())), ("class", v(class.as_str())),
            ("reachable", v(*reachable)), ("granted", v(*granted))].map(|(k, v)| (k.to_owned(), v)))).collect()
    }

    async fn borrow(&self, device: String, session: String, window: u64, options: Dict, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<u32> {
        outside_sandbox(bus, &h).await?;
        let session = if session.is_empty() { None } else { Some(self::session(&session)?) };
        if session.is_none() && window == 0 { return Err(fdo::Error::InvalidArgs("a session or a window".into())); }
        let force = options.get("force").and_then(|v| v.downcast_ref::<bool>().ok()).unwrap_or(false);
        let side = |k: &str| options.get(k).and_then(|v| v.downcast_ref::<i32>().ok()).filter(|v| (1..=32768).contains(v)).unwrap_or(0) as u32;
        let size = (side("width"), side("height"));
        let request = request();
        let _ = self.ask.send(Ask::Borrow { request, device, session, window, force, size: if size.0 == 0 || size.1 == 0 { (0, 0) } else { size } }).await;
        Ok(request)
    }

    async fn show_on(&self, device: String, window: u64, options: Dict, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<u32> {
        outside_sandbox(bus, &h).await?;
        let _ = options;
        let request = request();
        let _ = self.ask.send(Ask::ShowOn { request, device, window }).await;
        Ok(request)
    }

    async fn give_back(&self, session: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        outside_sandbox(bus, &h).await?;
        let _ = self.ask.send(Ask::GiveBack(self::session(&session)?)).await;
        Ok(())
    }

    async fn put_away(&self, session: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        outside_sandbox(bus, &h).await?;
        let _ = self.ask.send(Ask::PutAway(self::session(&session)?)).await;
        Ok(())
    }

    /// Only the Shell shows the box a password belongs in.
    async fn authenticate(&self, request: u32, password: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        let password = Secret::new(&password);
        the_shell(bus, &h).await?;
        let _ = self.ask.send(Ask::Password { request, password }).await;
        Ok(())
    }

    /// The person closed the box without a password.
    async fn cancel(&self, request: u32, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        the_shell(bus, &h).await?;
        let _ = self.ask.send(Ask::Cancel(request)).await;
        Ok(())
    }

    async fn revoke(&self, device: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        outside_sandbox(bus, &h).await?;
        let (done, rx) = tokio::sync::oneshot::channel();
        let _ = self.ask.send(Ask::Revoke { device, done }).await;
        if rx.await.unwrap_or(false) { Ok(()) } else { Err(fdo::Error::IOError("revoked, but not stored".into())) }
    }

    /// What could be borrowed there. Empty for a device that needs the password first, or isn't there.
    async fn windows_on(&self, device: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<Vec<Dict>> {
        outside_sandbox(bus, &h).await?;
        let list = self.answer(8, |a| Ask::To(device, Do::Windows(a))).await.unwrap_or_default();
        Ok(list.iter().map(|w| {
            let mut d = place(w.window, w.app_id.as_str(), w.title.as_str(), (w.x, w.y, w.width as i32, w.height as i32));
            if w.session != [0; 16] { d.insert("session".into(), v(hex(&w.session))); }
            d
        }).collect())
    }

    async fn set_allowed(&self, allowed: bool, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        outside_sandbox(bus, &h).await?;
        let (done, rx) = tokio::sync::oneshot::channel();
        let _ = self.ask.send(Ask::Allow { allowed, done }).await;
        if rx.await.unwrap_or(false) { Ok(()) } else { Err(fdo::Error::IOError("not stored".into())) }
    }

    async fn drag_out(&self, device: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<Dict> {
        the_shell(bus, &h).await?;
        let Some(w) = self.answer(4, |a| Ask::To(device, Do::DragOut(a))).await.filter(|w| w.window != 0) else { return Ok(Dict::new()) };
        let mut d = place(w.window, w.app_id.as_str(), w.title.as_str(), (w.x, w.y, w.width as i32, w.height as i32));
        let part = |g: u16| v(g as f64 / 65535.0);
        for (k, x) in [("grab_x", part(w.grab_x)), ("grab_y", part(w.grab_y)), ("radius", v(w.radius as i32)), ("scale", v(w.scale120 as f64 / 120.0))] { d.insert(k.into(), x); }
        Ok(d)
    }

    async fn held(&self, device: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<bool> {
        the_shell(bus, &h).await?;
        Ok(self.answer(4, |a| Ask::To(device, Do::Held(a))).await.unwrap_or(false))
    }

    async fn drag_picture(&self, device: String, window: u64, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<(u32, u32, Vec<u8>)> {
        the_shell(bus, &h).await?;
        self.answer(9, |answer| Ask::To(device, Do::DragPicture { window, answer })).await.ok_or_else(|| fdo::Error::Failed("no picture".into()))
    }

    async fn drag_back(&self, device: String, window: u64, moving: bool, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        the_shell(bus, &h).await?;
        let _ = self.ask.send(Ask::To(device, Do::DragBack { window, moving })).await;
        Ok(())
    }

    async fn placed(&self, session: String, window: u64, frame: Rect, area: Rect, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        the_shell(bus, &h).await?;
        let session = self::session(&session)?;
        let _ = self.ask.send(Ask::Session(session, Do::Placed { session, window, frame, area })).await;
        Ok(())
    }

    async fn asking(&self, window: u64, asking: bool, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        the_shell(bus, &h).await?;
        let _ = self.ask.send(Ask::Asking { window, asking }).await;
        Ok(())
    }

    async fn wake(&self, session: String, #[zbus(connection)] bus: &zbus::Connection, #[zbus(header)] h: Header<'_>) -> fdo::Result<()> {
        outside_sandbox(bus, &h).await?;
        let _ = self.ask.send(Ask::Session(self::session(&session)?, Do::Wake)).await;
        Ok(())
    }

    #[zbus(signal)]
    pub async fn session_changed(e: &SignalEmitter<'_>, session: Dict) -> zbus::Result<()>;
    #[zbus(signal)]
    pub async fn failed(e: &SignalEmitter<'_>, request: u32, reason: &str) -> zbus::Result<()>;
}

/// New facts for the properties; says only what changed.
pub async fn update(bus: &zbus::Connection, new: Shown) -> zbus::Result<()> {
    let r = bus.object_server().interface::<_, Service>(PATH).await?;
    let e = r.signal_emitter();
    let old = { let mut s = r.get_mut().await; std::mem::replace(&mut s.shown, new.clone()) };
    let s = r.get().await;
    if old.available != new.available { s.available_changed(e).await?; }
    if old.allowed != new.allowed { s.allowed_changed(e).await?; }
    if old.devices != new.devices { s.devices_changed(e).await?; }
    if old.sessions != new.sessions {
        s.sessions_changed(e).await?;
        for n in new.sessions.iter().filter(|n| !old.sessions.contains(n)) { Service::session_changed(e, n.dict()).await?; }
        for o in old.sessions.iter().filter(|o| !new.sessions.iter().any(|n| (n.id, n.borrowed) == (o.id, o.borrowed))) { Service::session_changed(e, Row { state: State::Ended, windows: vec![], ..o.clone() }.dict()).await?; }
    }
    Ok(())
}
