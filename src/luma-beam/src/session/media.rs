//! Media mode (protocol.md §8.5): the receiver plays a URL itself and the
//! sender is a remote control, over OSP remote playback.

use std::time::Duration;

use anyhow::{anyhow, bail};
use beam_media::player::{Player, PlayerEvent, PlayerSink, Snapshot};
use beam_proto::*;
use beam_transport::{Connection, SendStream};
use tokio::sync::mpsc;

use super::{code, spawn_incoming, Control};

/// Termination reasons (OSP remote-playback-termination).
pub mod reason {
    pub const CONTROLLER_TERMINATED: u64 = 1;
    pub const RECEIVER_TERMINATED: u64 = 2;
    pub const ENDED: u64 = 3;
    pub const REFUSED: u64 = 10;
    pub const ERROR: u64 = 255;
}

/// Whether a receiver may open `url` for a sender. Network media only: a
/// sender never reads the receiver's own files or loopback services.
pub fn check_url(url: &str, allow_files: bool) -> Result<(), &'static str> {
    let (scheme, rest) = url.split_once("://").ok_or("not a URL")?;
    match scheme.to_ascii_lowercase().as_str() {
        "http" | "https" | "rtsp" | "rtsps" => {}
        "file" if allow_files => return Ok(()),
        _ => return Err("scheme not allowed"),
    }
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let hostport = authority.rsplit_once('@').map(|(_, h)| h).unwrap_or(authority);
    let host = if let Some(h) = hostport.strip_prefix('[') {
        h.split(']').next().unwrap_or("")
    } else {
        hostport.split(':').next().unwrap_or("")
    }
    .to_ascii_lowercase();
    if host.is_empty() {
        return Err("no host");
    }
    if host == "localhost" || host.ends_with(".localhost") {
        return Err("loopback host");
    }
    if let Ok(ip) = host.parse::<std::net::IpAddr>() {
        if ip.is_loopback() || ip.is_unspecified() {
            return Err("loopback host");
        }
    }
    Ok(())
}

pub fn state_of(s: &Snapshot, source: Option<&PlaybackSource>) -> PlaybackState {
    PlaybackState {
        source: source.cloned(),
        // HTML media readyState: 0 nothing, 1 metadata, 4 enough data.
        loading: Some(if s.loaded { 4 } else { 0 }),
        duration: s.duration,
        position: s.position,
        playback_rate: Some(s.rate),
        paused: Some(s.paused),
        stalled: Some(s.stalled),
        ended: Some(s.ended),
        volume: Some(s.volume),
        muted: Some(s.muted),
    }
}

/// Apply remote-playback controls to a player.
pub fn apply(p: &Player, c: &PlaybackControls) -> beam_media::Result<()> {
    if let Some(v) = c.volume {
        p.set_volume(v);
    }
    if let Some(m) = c.muted {
        p.set_muted(m);
    }
    if let Some(r) = c.playback_rate {
        p.set_rate(r)?;
    }
    if let Some(t) = c.seek {
        p.seek(t)?;
    }
    match c.paused {
        Some(true) => p.pause()?,
        Some(false) => p.play()?,
        None => {}
    }
    Ok(())
}

/// Receiver-side media playback inside a Beam connection.
pub struct Playback {
    pub id: u64,
    pub player: Player,
    pub source: PlaybackSource,
}

pub struct MediaPolicy {
    pub allow: bool,
    pub allow_files: bool,
    pub sink: PlayerSink,
}

impl Playback {
    pub fn start(policy: &MediaPolicy, id: u64, sources: &[PlaybackSource], controls: Option<&PlaybackControls>) -> Result<Self, String> {
        if !policy.allow {
            return Err("media mode is off on this receiver".into());
        }
        let mut last = String::from("no source");
        for src in sources {
            if let Err(e) = check_url(&src.url, policy.allow_files) {
                last = format!("{}: {e}", src.url);
                continue;
            }
            let player = Player::new(&src.url, policy.sink.clone()).map_err(|e| e.to_string())?;
            let paused = controls.and_then(|c| c.paused).unwrap_or(false);
            if let Some(c) = controls {
                // Position, volume, mute and rate first; play state last.
                let c = PlaybackControls { paused: None, ..c.clone() };
                if c.seek.is_some() || c.playback_rate.is_some() {
                    // Seeking needs a prerolled pipeline.
                    player.pause().map_err(|e| e.to_string())?;
                }
                apply(&player, &c).map_err(|e| e.to_string())?;
            }
            if paused { player.pause() } else { player.play() }.map_err(|e| e.to_string())?;
            return Ok(Self { id, player, source: src.clone() });
        }
        Err(last)
    }

    pub fn state(&self) -> PlaybackState {
        state_of(&self.player.snapshot(), Some(&self.source))
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum MediaCommand {
    Play,
    Pause,
    Seek(f64),
    Volume(f64),
    Mute(bool),
    Rate(f64),
    Stop,
}

impl MediaCommand {
    /// One command line: play, pause, seek SECONDS, volume 0..1, mute,
    /// unmute, rate R, stop.
    pub fn parse(line: &str) -> Option<Self> {
        let mut w = line.split_whitespace();
        let cmd = w.next()?;
        let num = |w: &mut std::str::SplitWhitespace| w.next().and_then(|v| v.parse::<f64>().ok());
        Some(match cmd {
            "play" => Self::Play,
            "pause" => Self::Pause,
            "seek" => Self::Seek(num(&mut w)?),
            "volume" => Self::Volume(num(&mut w)?),
            "mute" => Self::Mute(true),
            "unmute" => Self::Mute(false),
            "rate" => Self::Rate(num(&mut w)?),
            "stop" => Self::Stop,
            _ => return None,
        })
    }

    fn controls(&self) -> Option<PlaybackControls> {
        let mut c = PlaybackControls::default();
        match *self {
            Self::Play => c.paused = Some(false),
            Self::Pause => c.paused = Some(true),
            Self::Seek(t) => c.seek = Some(t),
            Self::Volume(v) => c.volume = Some(v),
            Self::Mute(m) => c.muted = Some(m),
            Self::Rate(r) => c.playback_rate = Some(r),
            Self::Stop => return None,
        }
        Some(c)
    }
}

#[derive(Debug, Default)]
pub struct MediaReport {
    pub states: u64,
    pub last: Option<PlaybackState>,
    pub end_reason: Option<u64>,
}

const PLAYBACK: u64 = 1;

/// Sender side: start playback of `source` on the receiver, then forward
/// `commands` and report every state the receiver sends on `states`.
pub async fn run_sender<C: Connection>(
    conn: C,
    source: PlaybackSource,
    initial: Option<PlaybackControls>,
    mut commands: mpsc::UnboundedReceiver<MediaCommand>,
    states: Option<mpsc::UnboundedSender<PlaybackState>>,
) -> anyhow::Result<MediaReport> {
    let r = sender_inner(conn.clone(), source, initial, &mut commands, states).await;
    conn.close(if r.is_ok() { code::DONE } else { code::PROTOCOL }, "done");
    r
}

async fn sender_inner<C: Connection>(
    conn: C,
    source: PlaybackSource,
    initial: Option<PlaybackControls>,
    commands: &mut mpsc::UnboundedReceiver<MediaCommand>,
    states: Option<mpsc::UnboundedSender<PlaybackState>>,
) -> anyhow::Result<MediaReport> {
    let mut incoming = spawn_incoming(conn.clone());
    let mut ctl = Control::open(&conn).await?;
    let mut report = MediaReport::default();
    let rid = ctl.request_id();
    ctl.send(&Message::RemotePlaybackStartRequest { request_id: rid, remote_playback_id: PLAYBACK, sources: vec![source], headers: vec![], controls: initial })
        .await?;
    let note = |report: &mut MediaReport, st: PlaybackState| {
        report.states += 1;
        if let Some(tx) = &states {
            let _ = tx.send(st.clone());
        }
        report.last = Some(st);
    };
    let deadline = tokio::time::Instant::now() + Duration::from_secs(30);
    loop {
        let inc = tokio::time::timeout_at(deadline, incoming.recv()).await.map_err(|_| anyhow!("timed out waiting for the receiver"))?.ok_or_else(|| anyhow!("connection closed"))?;
        match inc.msg {
            Message::RemotePlaybackStartResponse { request_id, state } if request_id == rid => match state {
                Some(st) => {
                    note(&mut report, st);
                    break;
                }
                None => bail!("receiver refused playback"),
            },
            Message::RemotePlaybackTerminationEvent { reason, .. } => bail!("receiver ended playback (reason {reason})"),
            _ => {}
        }
    }
    let closed = conn.closed();
    tokio::pin!(closed);
    let mut stopping: Option<u64> = None;
    loop {
        tokio::select! {
            cmd = commands.recv(), if stopping.is_none() => {
                let cmd = cmd.unwrap_or(MediaCommand::Stop);
                let request_id = ctl.request_id();
                match cmd.controls() {
                    Some(controls) => ctl.send(&Message::RemotePlaybackModifyRequest { request_id, remote_playback_id: PLAYBACK, controls }).await?,
                    None => {
                        ctl.send(&Message::RemotePlaybackTerminationRequest { request_id, remote_playback_id: PLAYBACK, reason: reason::CONTROLLER_TERMINATED }).await?;
                        stopping = Some(request_id);
                    }
                }
            }
            inc = incoming.recv() => {
                let Some(inc) = inc else { break };
                match inc.msg {
                    Message::RemotePlaybackStateEvent { state, .. } => note(&mut report, state),
                    Message::RemotePlaybackModifyResponse { result, state, .. } => {
                        if result != result::SUCCESS { log::warn!("receiver refused a control (result {result})"); }
                        if let Some(st) = state { note(&mut report, st); }
                    }
                    Message::RemotePlaybackTerminationResponse { request_id, .. } if Some(request_id) == stopping => {
                        report.end_reason = Some(reason::CONTROLLER_TERMINATED);
                        break;
                    }
                    Message::RemotePlaybackTerminationEvent { reason, .. } => {
                        report.end_reason = Some(reason);
                        break;
                    }
                    _ => {}
                }
            }
            _ = tokio::time::sleep(Duration::from_secs(5)), if stopping.is_some() => break,
            _ = &mut closed => break,
        }
    }
    Ok(report)
}

/// Receiver side: handle one remote-playback message. Returns false when the
/// message was not a media message.
pub async fn handle_receiver<S: SendStream>(
    msg: &Message,
    policy: &MediaPolicy,
    playback: &mut Option<Playback>,
    ctl: &mut Control<S>,
    verbose: bool,
) -> beam_transport::Result<bool> {
    match msg {
        Message::RemotePlaybackStartRequest { request_id, remote_playback_id, sources, controls, .. } => {
            *playback = None;
            match Playback::start(policy, *remote_playback_id, sources, controls.as_ref()) {
                Ok(p) => {
                    if verbose {
                        eprintln!("recv: media {}", p.source.url);
                    }
                    ctl.send(&Message::RemotePlaybackStartResponse { request_id: *request_id, state: Some(p.state()) }).await?;
                    *playback = Some(p);
                }
                Err(e) => {
                    if verbose {
                        eprintln!("recv: media refused: {e}");
                    }
                    ctl.send(&Message::RemotePlaybackStartResponse { request_id: *request_id, state: None }).await?;
                    ctl.send(&Message::RemotePlaybackTerminationEvent { remote_playback_id: *remote_playback_id, reason: reason::REFUSED }).await?;
                }
            }
        }
        Message::RemotePlaybackModifyRequest { request_id, remote_playback_id, controls } => {
            let (result, state) = match playback.as_ref().filter(|p| p.id == *remote_playback_id) {
                Some(p) => match apply(&p.player, controls) {
                    Ok(()) => (result::SUCCESS, Some(p.state())),
                    Err(e) => {
                        log::warn!("media control: {e}");
                        (result::PERMANENT_ERROR, Some(p.state()))
                    }
                },
                None => (result::PERMANENT_ERROR, None),
            };
            ctl.send(&Message::RemotePlaybackModifyResponse { request_id: *request_id, result, state }).await?;
        }
        Message::RemotePlaybackTerminationRequest { request_id, remote_playback_id, .. } => {
            let ok = playback.as_ref().is_some_and(|p| p.id == *remote_playback_id);
            if ok {
                *playback = None;
            }
            ctl.send(&Message::RemotePlaybackTerminationResponse { request_id: *request_id, result: if ok { result::SUCCESS } else { result::PERMANENT_ERROR } })
                .await?;
        }
        _ => return Ok(false),
    }
    Ok(true)
}

/// Receiver side: react to a player event. Returns false when playback ended.
pub async fn on_player_event<S: SendStream>(ev: PlayerEvent, playback: &mut Option<Playback>, ctl: &mut Control<S>) -> beam_transport::Result<()> {
    let Some(p) = playback.as_ref() else { return Ok(()) };
    let id = p.id;
    match ev {
        PlayerEvent::Changed | PlayerEvent::Ended => {
            ctl.send(&Message::RemotePlaybackStateEvent { remote_playback_id: id, state: p.state() }).await?;
        }
        PlayerEvent::Error(e) => {
            log::warn!("media: {e}");
            *playback = None;
            ctl.send(&Message::RemotePlaybackTerminationEvent { remote_playback_id: id, reason: reason::ERROR }).await?;
        }
    }
    Ok(())
}
