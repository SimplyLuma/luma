//! luma-beam-engine: one Beam cast driven by luma-nearbyd (docs/beam/api.md §6).
//!
//! fd 3 is a peer-to-peer D-Bus connection on which this process is the
//! server and exports `org.projectluma.Beam1.Engine`; fd 4 is the cast's
//! SOCK_SEQPACKET transport (protocol.md §2.1).

use std::collections::HashMap;
use std::os::fd::OwnedFd;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use beam_media::audio::AudioSource;
use beam_media::codecs::Codec;
use beam_media::video_recv::Sink;
use beam_proto::{end_reason, input_class, Mode, PlaybackState};
use tokio::sync::{mpsc, oneshot, watch};
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{OwnedValue, Value};

use crate::seqpacket::SeqpacketConnection;
use crate::session::media::{self, MediaCommand};
use crate::session::receiver::{self, ReceiverOptions};
use crate::session::sender::{self, Carriage, SenderOptions, SourceSpec};
use crate::session::Hooks;

pub const PATH: &str = "/org/projectluma/Beam1/Engine";
pub const VERSION: u32 = 1;

const INPUT_ALL: u64 = input_class::POINTER | input_class::KEYBOARD | input_class::REMOTE_KEYS;

/// Start/Update keys (unknown keys are ignored). `source` (`test`) and
/// `sink` (`fake`) are for tests and are not part of the contract.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Config {
    pub role: Option<String>,
    pub mode: Option<String>,
    pub monitor: Option<String>,
    pub window: Option<u64>,
    pub stage_app: Option<String>,
    pub uri: Option<String>,
    pub audio: Option<bool>,
    pub allow_input: Option<bool>,
    pub video_codecs: Option<Vec<String>>,
    pub max_width: Option<u32>,
    pub max_height: Option<u32>,
    pub max_fps: Option<u32>,
    pub max_datagram: Option<u32>,
    pub transport: Option<String>,
    pub peer_name: Option<String>,
    pub source: Option<String>,
    pub sink: Option<String>,
}

fn uint(v: &Value) -> Option<u64> {
    match v {
        Value::U8(n) => Some(*n as u64),
        Value::U16(n) => Some(*n as u64),
        Value::U32(n) => Some(*n as u64),
        Value::U64(n) => Some(*n),
        Value::I16(n) => u64::try_from(*n).ok(),
        Value::I32(n) => u64::try_from(*n).ok(),
        Value::I64(n) => u64::try_from(*n).ok(),
        Value::Value(v) => uint(v),
        _ => None,
    }
}

fn text(v: &Value) -> Option<String> {
    match v {
        Value::Str(s) => Some(s.to_string()),
        Value::Value(v) => text(v),
        _ => None,
    }
}

impl Config {
    pub fn parse(map: &HashMap<String, OwnedValue>) -> Self {
        let get = |k: &str| map.get(k).map(|v| &**v);
        let s = |k: &str| get(k).and_then(text);
        let b = |k: &str| match get(k) {
            Some(Value::Bool(b)) => Some(*b),
            _ => None,
        };
        let u = |k: &str| get(k).and_then(uint).map(|n| n.min(u32::MAX as u64) as u32);
        let codecs = match get("video_codecs") {
            Some(Value::Array(a)) => Some(a.iter().filter_map(text).collect()),
            _ => None,
        };
        Self {
            role: s("role"),
            mode: s("mode"),
            monitor: s("monitor").filter(|m| !m.is_empty()),
            window: get("window").and_then(uint).filter(|w| *w != 0),
            stage_app: s("stage_app"),
            uri: s("uri").filter(|u| !u.is_empty()),
            audio: b("audio"),
            allow_input: b("allow_input"),
            video_codecs: codecs,
            max_width: u("max_width"),
            max_height: u("max_height"),
            max_fps: u("max_fps"),
            max_datagram: u("max_datagram"),
            transport: s("transport"),
            peer_name: s("peer_name"),
            source: s("source"),
            sink: s("sink"),
        }
    }

    fn sender(&self) -> bool {
        self.role.as_deref() == Some("sender")
    }

    fn codecs(&self) -> Vec<Codec> {
        let c: Vec<Codec> = self.video_codecs.iter().flatten().filter_map(|c| Codec::parse(c)).collect();
        if c.is_empty() {
            vec![Codec::H265, Codec::H264]
        } else {
            c
        }
    }

    /// Why this cast cannot run, as an api.md end reason.
    pub fn refusal(&self) -> Option<&'static str> {
        if !matches!(self.role.as_deref(), Some("sender" | "receiver")) {
            return Some("route-error");
        }
        if !matches!(self.transport.as_deref(), None | Some("quic")) {
            return Some("unsupported");
        }
        if !self.sender() {
            return None;
        }
        match self.mode.as_deref() {
            None | Some("mirror") => None,
            Some("window") if self.window.is_some() || self.source.is_some() => None,
            Some("media") if self.uri.is_some() => None,
            // Extend and Stage paint on a virtual monitor, whose stream would
            // carry windows hidden from capture (ADR-053) until mutter keeps
            // them out of virtual monitor views.
            _ => Some("unsupported"),
        }
    }
}

enum Event {
    Stats(Vec<(&'static str, f64)>),
    Media(PlaybackState),
}

struct Shared {
    state: String,
    start: Option<oneshot::Sender<Config>>,
    stop: watch::Sender<bool>,
    pause: watch::Sender<bool>,
    input: watch::Sender<u64>,
    media: Option<mpsc::UnboundedSender<MediaCommand>>,
    stop_reason: Option<String>,
}

pub struct Engine {
    shared: Arc<Mutex<Shared>>,
}

fn failed(msg: &str) -> zbus::fdo::Error {
    zbus::fdo::Error::Failed(msg.into())
}

#[zbus::interface(name = "org.projectluma.Beam1.Engine")]
impl Engine {
    #[zbus(property, name = "Version")]
    fn version(&self) -> u32 {
        VERSION
    }

    #[zbus(property, name = "State")]
    fn current_state(&self) -> String {
        self.shared.lock().unwrap().state.clone()
    }

    async fn start(&self, config: HashMap<String, OwnedValue>) -> zbus::fdo::Result<()> {
        let tx = self.shared.lock().unwrap().start.take().ok_or_else(|| failed("already started"))?;
        tx.send(Config::parse(&config)).map_err(|_| failed("engine is ending"))
    }

    async fn update(&self, config: HashMap<String, OwnedValue>) -> zbus::fdo::Result<()> {
        let c = Config::parse(&config);
        if let Some(allow) = c.allow_input {
            let _ = self.shared.lock().unwrap().input.send(if allow { INPUT_ALL } else { 0 });
        }
        Ok(())
    }

    async fn pause(&self, #[zbus(signal_emitter)] em: SignalEmitter<'_>) -> zbus::fdo::Result<()> {
        self.set_paused(true, &em).await
    }

    async fn resume(&self, #[zbus(signal_emitter)] em: SignalEmitter<'_>) -> zbus::fdo::Result<()> {
        self.set_paused(false, &em).await
    }

    async fn stop(&self, reason: String) -> zbus::fdo::Result<()> {
        let mut s = self.shared.lock().unwrap();
        s.stop_reason.get_or_insert(if reason.is_empty() { "stopped".into() } else { reason });
        if let Some(m) = &s.media {
            let _ = m.send(MediaCommand::Stop);
        }
        let _ = s.stop.send(true);
        // Not started yet: end now.
        if let Some(tx) = s.start.take() {
            drop(tx);
        }
        Ok(())
    }

    async fn deliver_signal(&self, _message: HashMap<String, OwnedValue>) -> zbus::fdo::Result<()> {
        Err(zbus::fdo::Error::NotSupported("transport webrtc is not supported".into()))
    }

    #[zbus(signal, name = "StateChanged")]
    async fn emit_state(em: &SignalEmitter<'_>, state: &str, reason: &str) -> zbus::Result<()>;

    #[zbus(signal, name = "Stats")]
    async fn emit_stats(em: &SignalEmitter<'_>, stats: HashMap<&str, Value<'_>>) -> zbus::Result<()>;

    #[zbus(signal, name = "MediaStatus")]
    async fn emit_media_status(em: &SignalEmitter<'_>, status: HashMap<&str, Value<'_>>) -> zbus::Result<()>;

    #[zbus(signal, name = "Signal")]
    async fn emit_signal(em: &SignalEmitter<'_>, message: HashMap<&str, Value<'_>>) -> zbus::Result<()>;
}

impl Engine {
    async fn set_paused(&self, paused: bool, em: &SignalEmitter<'_>) -> zbus::fdo::Result<()> {
        let changed = {
            let mut s = self.shared.lock().unwrap();
            let want = if paused { "paused" } else { "active" };
            match s.state.as_str() {
                "active" | "paused" if s.state != want => {
                    s.state = want.into();
                    let _ = s.pause.send(paused);
                    if let Some(m) = &s.media {
                        let _ = m.send(if paused { MediaCommand::Pause } else { MediaCommand::Play });
                    }
                    true
                }
                "active" | "paused" => false,
                _ => return Err(failed("not active")),
            }
        };
        if changed {
            let _ = Self::emit_state(em, if paused { "paused" } else { "active" }, "").await;
            let _ = self.state_changed(em).await;
        }
        Ok(())
    }
}

struct Handle {
    shared: Arc<Mutex<Shared>>,
    conn: zbus::Connection,
}

impl Handle {
    async fn set_state(&self, state: &str, reason: &str) {
        {
            let mut s = self.shared.lock().unwrap();
            if s.state == state {
                return;
            }
            s.state = state.into();
        }
        if let Ok(iface) = self.conn.object_server().interface::<_, Engine>(PATH).await {
            let em = iface.signal_emitter();
            let _ = Engine::emit_state(em, state, reason).await;
            let _ = iface.get().await.state_changed(em).await;
        }
    }

    fn state(&self) -> String {
        self.shared.lock().unwrap().state.clone()
    }

    async fn emit(&self, ev: Event) {
        let Ok(iface) = self.conn.object_server().interface::<_, Engine>(PATH).await else { return };
        let em = iface.signal_emitter();
        match ev {
            Event::Stats(figures) => {
                let mut m: HashMap<&str, Value> = HashMap::new();
                for (k, v) in figures {
                    if v < 0.0 {
                        continue;
                    }
                    m.insert(k, if k == "bitrate" { Value::U32(v as u32) } else { Value::F64(v) });
                }
                let _ = Engine::emit_stats(em, m).await;
            }
            Event::Media(st) => {
                let _ = Engine::emit_media_status(em, media_status(&st)).await;
            }
        }
    }
}

fn media_status(st: &PlaybackState) -> HashMap<&'static str, Value<'static>> {
    let state = if st.ended == Some(true) {
        "ended"
    } else if st.stalled == Some(true) || st.loading.is_some_and(|l| l > 0) {
        "buffering"
    } else {
        match st.paused {
            Some(true) => "paused",
            Some(false) => "playing",
            None => "idle",
        }
    };
    let mut m = HashMap::new();
    m.insert("state", Value::from(state));
    for (k, v) in [("position", st.position), ("duration", st.duration), ("volume", st.volume)] {
        if let Some(v) = v {
            m.insert(k, Value::F64(v));
        }
    }
    if let Some(src) = &st.source {
        m.insert("title", Value::from(src.url.clone()));
    }
    m
}

fn reason_for(code: Option<u64>, local_stop: u64) -> &'static str {
    match code {
        Some(c) if c == local_stop => "stopped",
        Some(end_reason::SENDER_STOPPED | end_reason::RECEIVER_STOPPED) => "stopped-by-peer",
        Some(end_reason::RECEIVER_DECLINED) => "declined",
        Some(end_reason::WINDOW_CLOSED | end_reason::CAPTURE_REVOKED) => "capture-ended",
        Some(end_reason::NETWORK) => "network-lost",
        Some(end_reason::UNSUPPORTED) => "unsupported",
        _ => "route-error",
    }
}

/// Run one cast; returns the end reason.
async fn run_cast(cfg: Config, transport: OwnedFd, hooks: Hooks, input: watch::Receiver<u64>, media_rx: Option<mpsc::UnboundedReceiver<MediaCommand>>) -> String {
    let max_dgram = cfg.max_datagram.unwrap_or(1200) as usize;
    let conn = match SeqpacketConnection::new(transport, max_dgram) {
        Ok(c) => c,
        Err(e) => {
            log::error!("engine socket: {e}");
            return "route-error".into();
        }
    };
    let test = cfg.source.as_deref() == Some("test");
    let name = cfg.peer_name.clone().unwrap_or_else(|| "Luma".into());
    if cfg.sender() {
        if let (Some(url), Some(commands)) = (cfg.uri.clone(), media_rx) {
            let (stx, mut srx) = mpsc::unbounded_channel();
            let h = hooks.clone();
            tokio::spawn(async move {
                while let Some(st) = srx.recv().await {
                    h.media(&st);
                }
            });
            let source = beam_proto::PlaybackSource { url, mime: String::new() };
            let initial = beam_proto::PlaybackControls { paused: Some(false), ..Default::default() };
            return match media::run_sender(conn, source, Some(initial), commands, Some(stx)).await {
                Ok(r) => reason_for(r.end_reason, end_reason::SENDER_STOPPED).into(),
                Err(e) => {
                    log::warn!("media: {e:#}");
                    "media-error".into()
                }
            };
        }
        let mode = match cfg.mode.as_deref() {
            Some("window") => Mode::Window,
            _ => Mode::Mirror,
        };
        let source = if test {
            SourceSpec::Test { marks: true }
        } else if let Some(w) = cfg.window.filter(|_| mode == Mode::Window) {
            SourceSpec::Chosen(beam_media::mutter::Target::Window(w))
        } else if let Some(m) = cfg.monitor.clone() {
            SourceSpec::Chosen(beam_media::mutter::Target::Monitor(m))
        } else {
            SourceSpec::Portal(beam_media::portal::CaptureKind::Monitor)
        };
        let bitrate = 8_000_000;
        let opts = SenderOptions {
            name,
            mode,
            source,
            codecs: cfg.codecs(),
            encoder: None,
            allow_hw: true,
            allow_sw: true,
            width: cfg.max_width.unwrap_or(1920),
            height: cfg.max_height.unwrap_or(1080),
            fps: cfg.max_fps.unwrap_or(60).clamp(1, 240),
            bitrate,
            min_bitrate: 1_000_000,
            max_bitrate: 2 * bitrate,
            adaptive: true,
            audio: match (cfg.audio, test) {
                (Some(true), true) => Some(AudioSource::Test),
                (Some(true), false) => Some(AudioSource::System),
                _ => None,
            },
            duration: None,
            // Every frame reliable and in order on one stream: Wi-Fi loses and reorders
            // packets, and a datagram frame missing one fragment cost a keyframe each time.
            carriage: Carriage::Streams,
            max_inflight: 6,
            deadline: Duration::from_millis(250),
            input_offered: INPUT_ALL,
            input_control: Some(input),
            hooks,
            verbose: false,
        };
        let input_sink: Option<Box<dyn sender::InputSink>> = None;
        match sender::run(conn, opts, input_sink).await {
            Ok(r) => reason_for(r.end_reason, end_reason::SENDER_STOPPED).into(),
            Err(e) => {
                log::warn!("sender: {e:#}");
                "route-error".into()
            }
        }
    } else {
        let opts = ReceiverOptions {
            name,
            sink: match cfg.sink.as_deref() {
                Some("fake") => Sink::Fake,
                _ => Sink::Auto,
            },
            read_marks: test,
            decoder: None,
            allow_hw: true,
            allow_sw: true,
            codecs: cfg.codecs(),
            audio_sink: if cfg.audio == Some(false) { Some("none".into()) } else { None },
            native: None,
            input_wanted: if cfg.allow_input == Some(false) { 0 } else { INPUT_ALL },
            synthetic_input: false,
            media: true,
            media_files: false,
            hooks,
            verbose: false,
            warmup: Duration::from_secs(1),
        };
        match receiver::run(conn, opts).await {
            Ok(r) => reason_for(r.end_reason, end_reason::RECEIVER_STOPPED).into(),
            Err(e) => {
                log::warn!("receiver: {e:#}");
                "route-error".into()
            }
        }
    }
}

/// Serve one engine instance on `dbus` (fd 3) with `transport` (fd 4).
pub async fn serve(dbus: OwnedFd, transport: OwnedFd) -> anyhow::Result<()> {
    let (start_tx, start_rx) = oneshot::channel();
    let (stop_tx, stop_rx) = watch::channel(false);
    let (pause_tx, pause_rx) = watch::channel(false);
    let (input_tx, input_rx) = watch::channel(0u64);
    let shared = Arc::new(Mutex::new(Shared {
        state: "idle".into(),
        start: Some(start_tx),
        stop: stop_tx,
        pause: pause_tx,
        input: input_tx,
        media: None,
        stop_reason: None,
    }));

    let stream = std::os::unix::net::UnixStream::from(dbus);
    stream.set_nonblocking(true)?;
    let stream = tokio::net::UnixStream::from_std(stream)?;
    let conn = zbus::connection::Builder::unix_stream(stream)
        .server(zbus::Guid::generate())?
        .p2p()
        .serve_at(PATH, Engine { shared: shared.clone() })?
        .build()
        .await?;
    let h = Handle { shared: shared.clone(), conn: conn.clone() };

    // The peer hanging up ends everything.
    let (gone_tx, mut gone) = watch::channel(false);
    {
        let conn = conn.clone();
        tokio::spawn(async move {
            use futures_lite::StreamExt;
            let mut s = zbus::MessageStream::from(&conn);
            loop {
                match s.next().await {
                    None | Some(Err(zbus::Error::InputOutput(_))) => break,
                    _ => {}
                }
            }
            let _ = gone_tx.send(true);
        });
    }

    let cfg = tokio::select! {
        c = start_rx => c.ok(),
        _ = gone.wait_for(|g| *g) => return Ok(()),
    };
    let Some(cfg) = cfg else {
        let reason = shared.lock().unwrap().stop_reason.clone().unwrap_or_else(|| "stopped".into());
        h.set_state("ended", &reason).await;
        tokio::time::sleep(Duration::from_millis(100)).await;
        return Ok(());
    };
    log::info!("start: {cfg:?}");
    if let Some(reason) = cfg.refusal() {
        h.set_state("ended", reason).await;
        tokio::time::sleep(Duration::from_millis(100)).await;
        return Ok(());
    }
    let _ = shared.lock().unwrap().input.send(if cfg.allow_input == Some(true) { INPUT_ALL } else { 0 });
    let media_rx = if cfg.sender() && cfg.uri.is_some() {
        let (tx, rx) = mpsc::unbounded_channel();
        shared.lock().unwrap().media = Some(tx);
        Some(rx)
    } else {
        None
    };
    h.set_state("starting", "").await;

    let (ev_tx, mut ev_rx) = mpsc::unbounded_channel::<Event>();
    let (stats_tx, mut stats_rx) = mpsc::unbounded_channel();
    let (media_tx, mut mstate_rx) = mpsc::unbounded_channel();
    {
        let ev = ev_tx.clone();
        tokio::spawn(async move {
            while let Some(s) = stats_rx.recv().await {
                if ev.send(Event::Stats(s)).is_err() {
                    break;
                }
            }
        });
        tokio::spawn(async move {
            while let Some(s) = mstate_rx.recv().await {
                if ev_tx.send(Event::Media(s)).is_err() {
                    break;
                }
            }
        });
    }
    let hooks = Hooks { stop: Some(stop_rx), paused: Some(pause_rx), stats: Some(stats_tx), media: Some(media_tx) };
    let cast = run_cast(cfg, transport, hooks, input_rx, media_rx);
    tokio::pin!(cast);
    let reason = loop {
        tokio::select! {
            r = &mut cast => break r,
            Some(ev) = ev_rx.recv() => {
                if h.state() == "starting" {
                    h.set_state("active", "").await;
                }
                h.emit(ev).await;
            }
            _ = gone.wait_for(|g| *g) => {
                let _ = shared.lock().unwrap().stop.send(true);
                // Give the session a moment to tell the peer.
                let _ = tokio::time::timeout(Duration::from_secs(1), &mut cast).await;
                return Ok(());
            }
        }
    };
    let reason = shared.lock().unwrap().stop_reason.clone().unwrap_or(reason);
    h.set_state("ended", &reason).await;
    tokio::time::sleep(Duration::from_millis(100)).await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(pairs: &[(&str, Value<'static>)]) -> Config {
        Config::parse(&pairs.iter().map(|(k, v)| (k.to_string(), OwnedValue::try_from(v.try_clone().unwrap()).unwrap())).collect())
    }

    #[test]
    fn parses_keys_and_refuses_what_would_leak() {
        let c = cfg(&[
            ("role", Value::from("sender")),
            ("monitor", Value::from("eDP-1")),
            ("window", Value::U64(0)),
            ("max_width", Value::I32(1280)),
            ("video_codecs", Value::from(vec!["av1", "hevc"])),
            ("unknown", Value::Bool(true)),
        ]);
        assert_eq!(c.monitor.as_deref(), Some("eDP-1"));
        assert_eq!((c.window, c.max_width), (None, Some(1280)));
        assert_eq!(c.codecs(), vec![Codec::H265]);
        assert_eq!(c.refusal(), None);
        for mode in ["extend", "stage"] {
            assert_eq!(cfg(&[("role", Value::from("sender")), ("mode", Value::from(mode))]).refusal(), Some("unsupported"));
        }
        assert_eq!(cfg(&[("role", Value::from("sender")), ("transport", Value::from("webrtc"))]).refusal(), Some("unsupported"));
        assert_eq!(cfg(&[("role", Value::from("sender")), ("mode", Value::from("media"))]).refusal(), Some("unsupported"));
        assert_eq!(cfg(&[("role", Value::from("receiver")), ("mode", Value::from("extend"))]).refusal(), None);
        assert_eq!(cfg(&[]).refusal(), Some("route-error"));
    }
}
