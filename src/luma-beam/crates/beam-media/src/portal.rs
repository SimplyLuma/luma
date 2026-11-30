//! Capture through xdg-desktop-portal ScreenCast.
//!
//! Every Beam capture goes through Mutter's screen cast (via the portal), never
//! a scanout grab: Mutter leaves windows hidden from capture (ADR-053) out of
//! monitor and virtual-monitor streams, so Beam inherits that rule instead of
//! re-implementing it. A window stream shows its window by the person's
//! choice, as ADR-053 section 2 says.
//!
//! - Mirror: a monitor stream.
//! - Window: a window stream; Mutter follows the window across workspaces.
//! - Extend and Stage: a virtual source. Mutter creates a virtual monitor whose
//!   size and rate are the ones negotiated on the PipeWire stream, so the
//!   sender's caps carry the receiver's display parameters.

use std::os::fd::OwnedFd;

use ashpd::desktop::remote_desktop::{Axis, DeviceType, KeyState, RemoteDesktop};
use ashpd::desktop::screencast::{CursorMode, Screencast, SourceType};
use ashpd::desktop::{PersistMode, Session};
use ashpd::enumflags2::BitFlags;

use crate::{Error, Result};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CaptureKind {
    Monitor,
    Window,
    Virtual,
}

/// Input devices a capture session may inject into (RemoteDesktop portal).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Devices {
    pub keyboard: bool,
    pub pointer: bool,
    pub touch: bool,
}

impl Devices {
    pub fn any(&self) -> bool {
        self.keyboard || self.pointer || self.touch
    }

    fn flags(&self) -> BitFlags<DeviceType> {
        let mut f = BitFlags::empty();
        if self.keyboard {
            f |= DeviceType::Keyboard;
        }
        if self.pointer {
            f |= DeviceType::Pointer;
        }
        if self.touch {
            f |= DeviceType::Touchscreen;
        }
        f
    }

    fn from_flags(f: BitFlags<DeviceType>) -> Self {
        Self {
            keyboard: f.contains(DeviceType::Keyboard),
            pointer: f.contains(DeviceType::Pointer),
            touch: f.contains(DeviceType::Touchscreen),
        }
    }
}

/// One injected input action, in the stream's logical coordinates.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Action {
    /// Linux evdev key code.
    Key { code: i32, pressed: bool },
    /// X keysym (committed text).
    Keysym { keysym: i32, pressed: bool },
    /// Linux evdev button code.
    Button { code: i32, pressed: bool },
    MotionAbsolute { x: f64, y: f64 },
    Axis { dx: f64, dy: f64 },
    AxisDiscrete { vertical: bool, steps: i32 },
    TouchDown { slot: u32, x: f64, y: f64 },
    TouchMotion { slot: u32, x: f64, y: f64 },
    TouchUp { slot: u32 },
}

/// Input injection into a started RemoteDesktop session. The compositor
/// applies its own policy; the person granted the devices in the portal dialog.
pub struct Remote {
    backend: Backend,
    /// PipeWire node of the stream absolute coordinates refer to.
    pub stream: u32,
    /// Logical size of that stream (absolute coordinates run over it).
    pub size: Option<(i32, i32)>,
    /// Devices the person allowed.
    pub devices: Devices,
}

enum Backend {
    Portal { proxy: RemoteDesktop<'static>, session: Session<'static, RemoteDesktop<'static>> },
    Mutter(crate::mutter::RemoteSession),
}

impl Remote {
    pub async fn apply(&self, a: Action) -> Result<()> {
        let err = |e: ashpd::Error| Error::Portal(e.to_string());
        let st = |p: bool| if p { KeyState::Pressed } else { KeyState::Released };
        let (p, s) = match &self.backend {
            Backend::Portal { proxy, session } => (proxy, session),
            Backend::Mutter(m) => return m.apply(a).await,
        };
        match a {
            Action::Key { code, pressed } => p.notify_keyboard_keycode(s, code, st(pressed)).await,
            Action::Keysym { keysym, pressed } => p.notify_keyboard_keysym(s, keysym, st(pressed)).await,
            Action::Button { code, pressed } => p.notify_pointer_button(s, code, st(pressed)).await,
            Action::MotionAbsolute { x, y } => p.notify_pointer_motion_absolute(s, self.stream, x, y).await,
            Action::Axis { dx, dy } => p.notify_pointer_axis(s, dx, dy, true).await,
            Action::AxisDiscrete { vertical, steps } => {
                p.notify_pointer_axis_discrete(s, if vertical { Axis::Vertical } else { Axis::Horizontal }, steps).await
            }
            Action::TouchDown { slot, x, y } => p.notify_touch_down(s, self.stream, slot, x, y).await,
            Action::TouchMotion { slot, x, y } => p.notify_touch_motion(s, self.stream, slot, x, y).await,
            Action::TouchUp { slot } => p.notify_touch_up(s, slot).await,
        }
        .map_err(err)
    }

    pub async fn close(&self) {
        match &self.backend {
            Backend::Portal { session, .. } => {
                let _ = session.close().await;
            }
            Backend::Mutter(m) => m.close().await,
        }
    }
}

pub struct Capture {
    pub fd: Option<OwnedFd>,
    pub node_id: u32,
    pub size: Option<(i32, i32)>,
    /// Pass back next time to skip the picker for the same choice.
    pub restore_token: Option<String>,
    /// Set when input devices were asked for and the person allowed some.
    pub remote: Option<Remote>,
    /// The screen cast session; with input, the Remote owns the session.
    _session: Option<Session<'static, Screencast<'static>>>,
    _proxy: Option<Screencast<'static>>,
    _mutter: Option<crate::mutter::Started>,
}

impl Capture {
    /// Start a capture. With `devices`, the screen cast runs inside a
    /// RemoteDesktop session, so one portal dialog covers the picture and the
    /// input, and absolute input lands on the captured stream.
    pub async fn start(kind: CaptureKind, restore_token: Option<&str>, devices: Devices) -> Result<Self> {
        let err = |e: ashpd::Error| Error::Portal(e.to_string());
        let proxy = Screencast::new().await.map_err(err)?;
        let source = match kind {
            CaptureKind::Monitor => SourceType::Monitor,
            CaptureKind::Window => SourceType::Window,
            CaptureKind::Virtual => SourceType::Virtual,
        };
        let cursors = proxy.available_cursor_modes().await.map_err(err)?;
        let cursor = if cursors.contains(CursorMode::Embedded) { CursorMode::Embedded } else { CursorMode::Hidden };

        if devices.any() {
            let rd = RemoteDesktop::new().await.map_err(err)?;
            let session = rd.create_session().await.map_err(err)?;
            let offered = rd.available_device_types().await.map_err(err)? & devices.flags();
            rd.select_devices(&session, offered, None, PersistMode::DoNot).await.map_err(err)?;
            proxy
                .select_sources(&session, cursor, source.into(), false, restore_token, PersistMode::DoNot)
                .await
                .map_err(err)?;
            let started = rd.start(&session, None).await.map_err(err)?.response().map_err(err)?;
            let stream = started.streams().and_then(|s| s.first()).ok_or_else(|| Error::Portal("no stream selected".into()))?;
            let node_id = stream.pipe_wire_node_id();
            let size = stream.size();
            let restore_token = started.restore_token().map(str::to_owned);
            let allowed = Devices::from_flags(started.devices());
            let fd = proxy.open_pipe_wire_remote(&session).await.map_err(err)?;
            let remote = Remote { backend: Backend::Portal { proxy: rd, session }, stream: node_id, size, devices: allowed };
            return Ok(Self { fd: Some(fd), node_id, size, restore_token, remote: Some(remote), _session: None, _proxy: Some(proxy), _mutter: None });
        }

        let session = proxy.create_session().await.map_err(err)?;
        proxy
            .select_sources(&session, cursor, source.into(), false, restore_token, PersistMode::ExplicitlyRevoked)
            .await
            .map_err(err)?;
        let streams = proxy.start(&session, None).await.map_err(err)?.response().map_err(err)?;
        let stream = streams.streams().first().ok_or_else(|| Error::Portal("no stream selected".into()))?;
        let node_id = stream.pipe_wire_node_id();
        let size = stream.size();
        let restore_token = streams.restore_token().map(str::to_owned);
        let fd = proxy.open_pipe_wire_remote(&session).await.map_err(err)?;
        Ok(Self { fd: Some(fd), node_id, size, restore_token, remote: None, _session: Some(session), _proxy: Some(proxy), _mutter: None })
    }

    /// Capture a monitor or window the Shell already chose, through mutter
    /// directly: no portal dialog (see mutter.rs).
    pub async fn mutter(target: &crate::mutter::Target, devices: Devices) -> Result<Self> {
        let mut m = crate::mutter::start(target, devices).await?;
        let fd = m.fd.try_clone().map_err(|e| Error::Portal(e.to_string()))?;
        let (node_id, size) = (m.node_id, m.size);
        let remote = m.remote.take().map(|(r, allowed)| Remote { backend: Backend::Mutter(r), stream: node_id, size, devices: allowed });
        Ok(Self { fd: Some(fd), node_id, size, restore_token: None, remote, _session: None, _proxy: None, _mutter: Some(m) })
    }
}
