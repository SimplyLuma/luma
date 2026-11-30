//! Capture through mutter's own ScreenCast and RemoteDesktop D-Bus API for a
//! monitor or window the Shell's Beam UI already chose, so the person is not
//! asked a second time in a portal dialog.
//!
//! Mutter keeps no caller allowlist on `org.gnome.Mutter.ScreenCast` or
//! `org.gnome.Mutter.RemoteDesktop`; a session's methods answer only the peer
//! that created it, and the session ends when that peer leaves the bus.
//! Monitor streams honour hidden-from-capture windows (mutter 0042), window
//! streams carry only the window, and casts pause while the session is locked
//! (mutter 0035). Virtual monitors are not offered here.

use std::collections::HashMap;
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;

use futures_lite::StreamExt;
use zbus::zvariant::{OwnedObjectPath, Value};
use zbus::{Connection, Proxy};

use crate::portal::{Action, Devices};
use crate::{Error, Result};

const BUS: &str = "org.gnome.Mutter.ScreenCast";
const RD_BUS: &str = "org.gnome.Mutter.RemoteDesktop";

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Target {
    /// Connector name, e.g. "eDP-1".
    Monitor(String),
    /// Mutter window id (MetaWindow id, as the Shell reports it).
    Window(u64),
}

fn err(e: zbus::Error) -> Error {
    Error::Portal(format!("mutter: {e}"))
}

/// Input injection into a mutter RemoteDesktop session.
pub struct RemoteSession {
    session: Proxy<'static>,
    stream: OwnedObjectPath,
}

impl RemoteSession {
    pub async fn apply(&self, a: Action) -> Result<()> {
        let s = &self.session;
        let st = self.stream.as_str();
        let r: zbus::Result<()> = match a {
            Action::Key { code, pressed } => s.call("NotifyKeyboardKeycode", &(code as u32, pressed)).await,
            Action::Keysym { keysym, pressed } => s.call("NotifyKeyboardKeysym", &(keysym as u32, pressed)).await,
            Action::Button { code, pressed } => s.call("NotifyPointerButton", &(code, pressed)).await,
            Action::MotionAbsolute { x, y } => s.call("NotifyPointerMotionAbsolute", &(st, x, y)).await,
            // Flag 1 = finish, as the portal sends it.
            Action::Axis { dx, dy } => s.call("NotifyPointerAxis", &(dx, dy, 1u32)).await,
            Action::AxisDiscrete { vertical, steps } => {
                s.call("NotifyPointerAxisDiscrete", &(if vertical { 0u32 } else { 1u32 }, steps)).await
            }
            Action::TouchDown { slot, x, y } => s.call("NotifyTouchDown", &(st, slot, x, y)).await,
            Action::TouchMotion { slot, x, y } => s.call("NotifyTouchMotion", &(st, slot, x, y)).await,
            Action::TouchUp { slot } => s.call("NotifyTouchUp", &(slot,)).await,
        };
        r.map_err(err)
    }

    pub async fn close(&self) {
        let _: zbus::Result<()> = self.session.call("Stop", &()).await;
    }
}

pub struct Started {
    pub fd: OwnedFd,
    pub node_id: u32,
    pub size: Option<(i32, i32)>,
    pub remote: Option<(RemoteSession, Devices)>,
    /// Keeps the sessions alive: mutter closes them when this peer leaves.
    pub conn: Connection,
    pub session: Proxy<'static>,
}

/// The PipeWire daemon socket the session's compositor publishes to.
fn pipewire_socket() -> std::io::Result<OwnedFd> {
    let remote = std::env::var("PIPEWIRE_REMOTE").unwrap_or_else(|_| "pipewire-0".into());
    let path = if remote.starts_with('/') {
        PathBuf::from(remote)
    } else {
        let dir = std::env::var_os("PIPEWIRE_RUNTIME_DIR")
            .or_else(|| std::env::var_os("XDG_RUNTIME_DIR"))
            .ok_or_else(|| std::io::Error::other("no XDG_RUNTIME_DIR"))?;
        PathBuf::from(dir).join(remote)
    };
    Ok(UnixStream::connect(path)?.into())
}

async fn proxy(conn: &Connection, bus: &'static str, path: OwnedObjectPath, iface: &'static str) -> Result<Proxy<'static>> {
    Proxy::new(conn, bus, path, iface).await.map_err(err)
}

/// Start a stream of `target`. With `devices`, the stream runs inside a
/// RemoteDesktop session so absolute input lands on it.
pub async fn start(target: &Target, devices: Devices) -> Result<Started> {
    let conn = Connection::session().await.map_err(err)?;
    let sc = Proxy::new(&conn, BUS, "/org/gnome/Mutter/ScreenCast", BUS).await.map_err(err)?;

    let mut remote = None;
    let mut props: HashMap<&str, Value> = HashMap::new();
    if devices.any() {
        let rd = Proxy::new(&conn, RD_BUS, "/org/gnome/Mutter/RemoteDesktop", RD_BUS).await.map_err(err)?;
        // Bits: 1 keyboard, 2 pointer, 4 touchscreen.
        let supported: u32 = rd.get_property("SupportedDeviceTypes").await.map_err(err)?;
        let allowed = Devices {
            keyboard: devices.keyboard && supported & 1 != 0,
            pointer: devices.pointer && supported & 2 != 0,
            touch: devices.touch && supported & 4 != 0,
        };
        if allowed.any() {
            let path: OwnedObjectPath = rd.call("CreateSession", &()).await.map_err(err)?;
            let session = proxy(&conn, RD_BUS, path, "org.gnome.Mutter.RemoteDesktop.Session").await?;
            let id: String = session.get_property("SessionId").await.map_err(err)?;
            props.insert("remote-desktop-session-id", Value::from(id));
            remote = Some((session, allowed));
        }
    }
    let path: OwnedObjectPath = sc.call("CreateSession", &(props,)).await.map_err(err)?;
    let session = proxy(&conn, BUS, path, "org.gnome.Mutter.ScreenCast.Session").await?;

    // cursor-mode 1 = embedded; is-recording off (a cast, not a recording).
    let mut rec: HashMap<&str, Value> = HashMap::new();
    rec.insert("cursor-mode", Value::U32(1));
    let stream_path: OwnedObjectPath = match target {
        Target::Monitor(connector) => session.call("RecordMonitor", &(connector.as_str(), rec)).await,
        Target::Window(id) => {
            rec.insert("window-id", Value::U64(*id));
            session.call("RecordWindow", &(rec,)).await
        }
    }
    .map_err(err)?;
    let stream = proxy(&conn, BUS, stream_path.clone(), "org.gnome.Mutter.ScreenCast.Stream").await?;
    let mut added = stream.receive_signal("PipeWireStreamAdded").await.map_err(err)?;

    match &remote {
        Some((rd, _)) => rd.call::<_, _, ()>("Start", &()).await,
        None => session.call::<_, _, ()>("Start", &()).await,
    }
    .map_err(err)?;

    let msg = tokio::time::timeout(std::time::Duration::from_secs(10), added.next())
        .await
        .map_err(|_| Error::Portal("mutter: no PipeWire stream within 10 s".into()))?
        .ok_or_else(|| Error::Portal("mutter: stream closed".into()))?;
    let (node_id,): (u32,) = msg.body().deserialize().map_err(err)?;
    let size = match stream.get_property::<HashMap<String, zbus::zvariant::OwnedValue>>("Parameters").await {
        Ok(p) => p.get("size").and_then(|v| <(i32, i32)>::try_from(v.clone()).ok()),
        Err(_) => None,
    };
    let fd = pipewire_socket().map_err(|e| Error::Portal(format!("PipeWire socket: {e}")))?;
    let remote = remote.map(|(session, devices)| (RemoteSession { session, stream: stream_path }, devices));
    Ok(Started { fd, node_id, size, remote, conn, session })
}
