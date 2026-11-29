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

use ashpd::desktop::screencast::{CursorMode, Screencast, SourceType};
use ashpd::desktop::{PersistMode, Session};

use crate::{Error, Result};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CaptureKind {
    Monitor,
    Window,
    Virtual,
}

pub struct Capture {
    pub fd: Option<OwnedFd>,
    pub node_id: u32,
    pub size: Option<(i32, i32)>,
    /// Pass back next time to skip the picker for the same choice.
    pub restore_token: Option<String>,
    _session: Session<'static, Screencast<'static>>,
    _proxy: Screencast<'static>,
}

impl Capture {
    pub async fn start(kind: CaptureKind, restore_token: Option<&str>) -> Result<Self> {
        let err = |e: ashpd::Error| Error::Portal(e.to_string());
        let proxy = Screencast::new().await.map_err(err)?;
        let session = proxy.create_session().await.map_err(err)?;
        let source = match kind {
            CaptureKind::Monitor => SourceType::Monitor,
            CaptureKind::Window => SourceType::Window,
            CaptureKind::Virtual => SourceType::Virtual,
        };
        let cursors = proxy.available_cursor_modes().await.map_err(err)?;
        let cursor = if cursors.contains(CursorMode::Embedded) { CursorMode::Embedded } else { CursorMode::Hidden };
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
        Ok(Self { fd: Some(fd), node_id, size, restore_token, _session: session, _proxy: proxy })
    }
}
