//! Beam sender session.

use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Context};
use beam_media::audio::{AudioSender, AudioSource};
use beam_media::codecs::{self, Codec};
use beam_media::portal::{Capture, CaptureKind};
use beam_media::video_send::{VideoConfig, VideoSender, VideoSource};
use beam_media::now_us;
use beam_proto::*;
use beam_transport::{Connection, SendStream};

use super::{code, send_unordered, spawn_incoming, Control, Incoming};
use crate::rate::{RateController, Signals};

pub enum SourceSpec {
    Test { marks: bool },
    Portal(CaptureKind),
    /// A monitor or window the Shell already chose: mutter's ScreenCast
    /// directly (no second dialog), the portal if that fails.
    Chosen(beam_media::mutter::Target),
}

/// How video frames travel (protocol.md "Video carriage").
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Carriage {
    /// Every frame on its own QUIC stream (OSP).
    Streams,
    /// Delta frames as datagram fragments, keyframes on streams.
    Datagrams,
}

pub trait InputSink: Send {
    fn input(&mut self, input: &Input);
    /// The grant shrank: release anything held down.
    fn revoked(&mut self) {}
}

pub struct SenderOptions {
    pub name: String,
    pub mode: Mode,
    pub source: SourceSpec,
    /// Codecs to offer, preferred first.
    pub codecs: Vec<Codec>,
    pub encoder: Option<String>,
    pub allow_hw: bool,
    pub allow_sw: bool,
    pub width: u32,
    pub height: u32,
    pub fps: u32,
    pub bitrate: u32,
    pub min_bitrate: u32,
    pub max_bitrate: u32,
    pub adaptive: bool,
    pub audio: Option<AudioSource>,
    pub duration: Option<Duration>,
    pub carriage: Carriage,
    pub max_inflight: usize,
    pub deadline: Duration,
    pub input_offered: u64,
    /// The sender's live permission for input (a class mask); granted input
    /// is offered & wanted & allowed by the portal & this. None = offered.
    pub input_control: Option<tokio::sync::watch::Receiver<u64>>,
    pub hooks: super::Hooks,
    pub verbose: bool,
}

#[derive(Debug, Default)]
pub struct SenderReport {
    pub codec: String,
    pub encoder: String,
    pub encoder_hw: bool,
    pub frames_sent: u64,
    pub frames_dropped: u64,
    pub frames_stale: u64,
    pub keyframe_requests: u64,
    pub bitrate_changes: u64,
    pub final_bitrate: u32,
    pub inputs: u64,
    pub end_reason: Option<u64>,
}

const VIDEO_ENCODING: u64 = 1;
const AUDIO_ENCODING: u64 = 2;
const SESSION: u64 = 1;

/// Wait for a message matching `want`, answering clock sync meanwhile.
async fn wait_for<S: SendStream>(
    incoming: &mut tokio::sync::mpsc::UnboundedReceiver<Incoming>,
    ctl: &mut Control<S>,
    timeout: Duration,
    mut want: impl FnMut(&Message) -> bool,
) -> anyhow::Result<Message> {
    let deadline = tokio::time::Instant::now() + timeout;
    loop {
        let inc = tokio::time::timeout_at(deadline, incoming.recv())
            .await
            .map_err(|_| anyhow!("timed out waiting for the receiver"))?
            .ok_or_else(|| anyhow!("connection closed"))?;
        if let Message::ClockSyncRequest { request_id, t0_us } = inc.msg {
            ctl.send(&Message::ClockSyncResponse { request_id, t0_us, t1_us: inc.at_us, t2_us: now_us() }).await?;
            continue;
        }
        if let Message::EndEvent { reason, message, .. } = &inc.msg {
            bail!("receiver ended the session (reason {reason}{})", message.as_deref().map(|m| format!(": {m}")).unwrap_or_default());
        }
        if want(&inc.msg) {
            return Ok(inc.msg);
        }
    }
}

pub async fn run<C: Connection>(
    conn: C,
    opts: SenderOptions,
    input_sink: Option<Box<dyn InputSink>>,
) -> anyhow::Result<SenderReport> {
    let r = run_inner(conn.clone(), opts, input_sink).await;
    conn.close(if r.is_ok() { code::DONE } else { code::PROTOCOL }, "done");
    r
}

async fn run_inner<C: Connection>(
    conn: C,
    mut opts: SenderOptions,
    mut input_sink: Option<Box<dyn InputSink>>,
) -> anyhow::Result<SenderReport> {
    let mut incoming = spawn_incoming(conn.clone());
    let mut ctl = Control::open(&conn).await?;
    let mut report = SenderReport::default();

    // Capabilities: what the receiver decodes, hardware decoders first.
    let rid = ctl.request_id();
    ctl.send(&Message::StreamingCapabilitiesRequest { request_id: rid }).await?;
    let caps = match wait_for(&mut incoming, &mut ctl, Duration::from_secs(10), |m| {
        matches!(m, Message::StreamingCapabilitiesResponse { request_id, .. } if *request_id == rid)
    })
    .await?
    {
        Message::StreamingCapabilitiesResponse { capabilities, .. } => capabilities,
        _ => unreachable!(),
    };
    let mut codec = None;
    for cap in &caps.video {
        let Some(c) = Codec::from_rfc6381(&cap.codec) else { continue };
        if !opts.codecs.contains(&c) {
            continue;
        }
        let usable = match &opts.encoder {
            Some(e) => codecs::encoder_by_name(e).is_some_and(|s| s.codec == c),
            None => !codecs::encoders(c, opts.allow_hw, opts.allow_sw).is_empty(),
        };
        if usable {
            codec = Some(c);
            break;
        }
    }
    let codec = codec.ok_or_else(|| anyhow!("no codec both sides support (receiver: {:?})", caps.video.iter().map(|v| &v.codec).collect::<Vec<_>>()))?;
    report.codec = codec.name().into();

    // Extend and Stage: a virtual monitor at the receiver's native size.
    if matches!(opts.mode, Mode::Extend | Mode::Stage) {
        if let Some(r) = caps.video.iter().find_map(|v| v.native_resolutions.first()) {
            opts.width = r.width as u32;
            opts.height = r.height as u32;
        }
    }

    let epoch = now_us();
    let rid = ctl.request_id();
    ctl.send(&Message::BeamStartRequest {
        request_id: rid,
        session_id: SESSION,
        mode: opts.mode,
        media_epoch_us: epoch,
        display: Some(DisplayParams {
            width: opts.width as u64,
            height: opts.height as u64,
            refresh_mhz: opts.fps as u64 * 1000,
            scale_percent: 100,
        }),
        window_title: None,
        input_offered: opts.input_offered,
    })
    .await?;
    let wanted = match wait_for(&mut incoming, &mut ctl, Duration::from_secs(120), |m| {
        matches!(m, Message::BeamStartResponse { request_id, .. } if *request_id == rid)
    })
    .await?
    {
        Message::BeamStartResponse { result, display, input_wanted, .. } => {
            if result != result::SUCCESS {
                bail!("receiver declined (result {result})");
            }
            if let (Some(d), true) = (display, matches!(opts.mode, Mode::Extend | Mode::Stage)) {
                opts.width = d.width as u32;
                opts.height = d.height as u32;
            }
            input_wanted & opts.input_offered
        }
        _ => unreachable!(),
    };
    // Input the portal session allows; a test source injects nowhere real.
    let mut portal_allowed = if matches!(opts.source, SourceSpec::Test { .. }) { u64::MAX } else { 0 };
    let permitted = |c: &Option<tokio::sync::watch::Receiver<u64>>| c.as_ref().map(|r| *r.borrow()).unwrap_or(u64::MAX);
    let mut granted = wanted & portal_allowed & permitted(&opts.input_control);
    if granted != 0 {
        ctl.send(&Message::InputGrantEvent { session_id: SESSION, granted }).await?;
    }

    let rid = ctl.request_id();
    ctl.send(&Message::StreamingSessionStartRequest {
        request_id: rid,
        session_id: SESSION,
        offers: vec![MediaStreamOffer {
            media_stream_id: 1,
            display_name: Some(opts.name.clone()),
            audio: opts
                .audio
                .is_some()
                .then(|| EncodingOffer {
                    encoding_id: AUDIO_ENCODING,
                    codec_name: "opus".into(),
                    time_scale: beam_media::audio::RATE as u64,
                    default_duration: Some(beam_media::audio::FRAME),
                })
                .into_iter()
                .collect(),
            video: vec![EncodingOffer {
                encoding_id: VIDEO_ENCODING,
                codec_name: codec.rfc6381().into(),
                time_scale: 90_000,
                default_duration: Some(90_000 / opts.fps as u64),
            }],
        }],
        stats_interval_us: 1_000_000,
    })
    .await?;
    let requests = match wait_for(&mut incoming, &mut ctl, Duration::from_secs(10), |m| {
        matches!(m, Message::StreamingSessionStartResponse { request_id, .. } if *request_id == rid)
    })
    .await?
    {
        Message::StreamingSessionStartResponse { result, requests, .. } => {
            if result != result::SUCCESS {
                bail!("receiver refused the stream (result {result})");
            }
            requests
        }
        _ => unreachable!(),
    };
    let want_audio = requests.iter().any(|r| r.audio == Some(AUDIO_ENCODING));
    if let Some(v) = requests.iter().find_map(|r| r.video.as_ref()) {
        if let (Some(r), Mode::Mirror | Mode::Window) = (v.target_resolution, opts.mode) {
            // The receiver asked for a smaller picture than offered.
            opts.width = opts.width.min(r.width as u32);
            opts.height = opts.height.min(r.height as u32);
        }
    }

    // Window mode is composed on the sender's wallpaper, as luma-cast does.
    let window = match opts.mode {
        Mode::Window => Some(beam_media::compose::Settings::current().await),
        _ => None,
    };
    let mut _capture = None;
    let source = match &opts.source {
        SourceSpec::Test { marks } => VideoSource::Test { marks: *marks },
        SourceSpec::Portal(_) | SourceSpec::Chosen(_) => {
            let devices = crate::input::devices_for(wanted);
            let mut c = match &opts.source {
                SourceSpec::Chosen(target) => match Capture::mutter(target, devices).await {
                    Ok(c) => c,
                    Err(e) => {
                        log::warn!("{e}; asking through the portal");
                        let kind = match target {
                            beam_media::mutter::Target::Monitor(_) => CaptureKind::Monitor,
                            beam_media::mutter::Target::Window(_) => CaptureKind::Window,
                        };
                        Capture::start(kind, None, devices).await.context("screen capture")?
                    }
                },
                SourceSpec::Portal(kind) => Capture::start(*kind, None, devices).await.context("screen capture")?,
                SourceSpec::Test { .. } => unreachable!(),
            };
            let fd = c.fd.take().expect("fresh capture has a fd");
            let node_id = c.node_id;
            if let Some(remote) = c.remote.take() {
                portal_allowed = crate::input::classes_for(remote.devices);
                input_sink = Some(Box::new(crate::input::PortalInput::spawn(remote, opts.mode, (opts.width, opts.height), window.as_ref().map(|w| w.view.clone()))));
                granted = wanted & portal_allowed & permitted(&opts.input_control);
                if granted != 0 {
                    ctl.send(&Message::InputGrantEvent { session_id: SESSION, granted }).await?;
                }
            }
            _capture = Some(c);
            VideoSource::PipeWire { fd, node_id }
        }
    };
    let vcfg = VideoConfig {
        codec,
        encoder: opts.encoder.clone(),
        allow_hw: opts.allow_hw,
        allow_sw: opts.allow_sw,
        width: opts.width,
        height: opts.height,
        fps: opts.fps,
        bitrate: opts.bitrate,
        screen: !matches!(opts.source, SourceSpec::Test { .. }),
        window,
    };
    // Some drivers accept a pipeline and then fail every frame without an
    // error message: an encoder that yields nothing in 3 s is replaced by the
    // next candidate.
    let candidates: Vec<String> = match &opts.encoder {
        Some(e) => vec![e.clone()],
        None => codecs::encoders(codec, opts.allow_hw, opts.allow_sw).iter().map(|s| s.element.to_string()).collect(),
    };
    let mut chosen = None;
    for name in &candidates {
        let cfg = VideoConfig { encoder: Some(name.clone()), ..vcfg.clone() };
        let mut v = match VideoSender::new(source.try_clone()?, &cfg) {
            Ok(v) => v,
            Err(e) => {
                log::warn!("{name}: {e}");
                continue;
            }
        };
        v.start()?;
        match tokio::time::timeout(Duration::from_secs(3), v.frames.recv()).await {
            Ok(Some(first)) => {
                chosen = Some((v, first));
                break;
            }
            _ => {
                if opts.verbose {
                    eprintln!("send: {name} produced no frames; trying the next encoder");
                }
                v.stop();
            }
        }
    }
    let (mut video, first_frame) = chosen.ok_or_else(|| anyhow!("no {} encoder produced frames", codec.name()))?;
    drop(source);
    let mut first_frame = Some(first_frame);
    report.encoder = video.encoder_name().into();
    report.encoder_hw = video.hardware();
    let audio = match (&opts.audio, want_audio) {
        (Some(AudioSource::Test), true) => Some(AudioSender::new(AudioSource::Test, 64_000)?),
        (Some(AudioSource::System), true) => Some(AudioSender::new(AudioSource::System, 64_000)?),
        _ => None,
    };
    let (mut audio_rx, audio_keep) = match audio {
        Some(mut a) => {
            a.start()?;
            let rx = std::mem::replace(&mut a.packets, tokio::sync::mpsc::channel(1).1);
            (Some(rx), Some(a))
        }
        None => (None, None),
    };
    if opts.verbose {
        eprintln!("send: {} {}x{}@{} via {} ({}), audio {}", codec.name(), opts.width, opts.height, opts.fps, report.encoder, if report.encoder_hw { "hw" } else { "sw" }, if audio_keep.is_some() { "opus" } else { "off" });
    }

    let mut rate = RateController::new(opts.bitrate, opts.min_bitrate, opts.max_bitrate);
    let inflight = Arc::new(AtomicUsize::new(0));
    let stale = Arc::new(AtomicU64::new(0));
    let mut seen_stale = 0u64;
    let mut seq: u64 = 0;
    let mut skipping = false;
    let mut local_drops = 0u64;
    let mut last_kf = Instant::now() - Duration::from_secs(1);
    let mut signals = Signals::default();
    let started = Instant::now();
    let mut tick = tokio::time::interval(Duration::from_millis(250));
    let mut sec = tokio::time::interval(Duration::from_secs(1));
    let mut sent_this_sec = 0u64;
    let mut encode_us_sum = 0u64;
    let mut min_rtt = Duration::MAX;
    let mut video_errors = video.errors.clone();
    let stop = opts.hooks.stop.clone();
    let end = async {
        let timer = async {
            match opts.duration {
                Some(d) => tokio::time::sleep(d).await,
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            _ = timer => {}
            _ = super::Hooks::stopped(stop) => {}
        }
    };
    tokio::pin!(end);
    let closed = conn.closed();
    tokio::pin!(closed);
    let mut control = opts.input_control.clone();

    loop {
        tokio::select! {
            changed = async { match control.as_mut() { Some(r) => r.changed().await, None => std::future::pending().await } } => {
                if changed.is_err() { control = None; continue; }
                let now = wanted & portal_allowed & permitted(&control);
                if now != granted {
                    if granted & !now != 0 {
                        if let Some(s) = input_sink.as_mut() { s.revoked(); }
                    }
                    granted = now;
                    ctl.send(&Message::InputGrantEvent { session_id: SESSION, granted }).await?;
                }
            }
            Some(frame) = async { match first_frame.take() { Some(f) => Some(f), None => video.frames.recv().await } } => {
                if opts.hooks.paused() {
                    // Restart from a keyframe on resume.
                    skipping = true;
                    continue;
                }
                let s = stale.load(Ordering::Relaxed);
                if s != seen_stale {
                    report.frames_stale += s - seen_stale;
                    local_drops += s - seen_stale;
                    seen_stale = s;
                    skipping = true;
                }
                if skipping && !frame.keyframe {
                    report.frames_dropped += 1;
                    if last_kf.elapsed() > Duration::from_millis(100) {
                        video.force_keyframe();
                        last_kf = Instant::now();
                    }
                    continue;
                }
                if inflight.load(Ordering::Relaxed) >= opts.max_inflight {
                    // The path is full: drop, and restart from a keyframe.
                    report.frames_dropped += 1;
                    local_drops += 1;
                    skipping = true;
                    if last_kf.elapsed() > Duration::from_millis(100) {
                        video.force_keyframe();
                        last_kf = Instant::now();
                    }
                    continue;
                }
                skipping = false;
                encode_us_sum += frame.encode_us;
                if opts.carriage == Carriage::Datagrams && !frame.keyframe {
                    if let Some(max) = conn.max_datagram_size() {
                        let start_time = frame.capture_us.saturating_sub(epoch) * 9 / 100;
                        let mut ok = true;
                        for f in Fragment::split(seq, start_time, false, VIDEO_ENCODING as u8, &frame.data, max) {
                            if conn.send_datagram(bytes::Bytes::from(encode(&Message::VideoFragment(f)))).is_err() {
                                ok = false;
                            }
                        }
                        seq += 1;
                        sent_this_sec += 1;
                        if ok { report.frames_sent += 1; } else { report.frames_dropped += 1; local_drops += 1; }
                        continue;
                    }
                }
                let start_time = frame.capture_us.saturating_sub(epoch) * 9 / 100;
                let msg = Message::VideoFrame {
                    encoding_id: VIDEO_ENCODING,
                    sequence_number: seq,
                    depends_on: if frame.keyframe || seq == 0 { vec![] } else { vec![seq as i64 - 1] },
                    start_time,
                    duration: Some(90_000 / opts.fps as u64),
                    payload: frame.data,
                    rotation: None,
                };
                // Older frames first: the decoder needs them in order.
                let priority = (1 << 30) - (seq % (1 << 29)) as i32;
                seq += 1;
                report.frames_sent += 1;
                sent_this_sec += 1;
                inflight.fetch_add(1, Ordering::Relaxed);
                let (c, inf, st, deadline) = (conn.clone(), inflight.clone(), stale.clone(), opts.deadline);
                tokio::spawn(async move {
                    let wire = encode(&msg);
                    if let Ok(mut s) = c.open_uni().await {
                        s.set_priority(priority);
                        match tokio::time::timeout(deadline, s.write_all(&wire)).await {
                            Ok(Ok(())) => { let _ = s.finish(); }
                            Ok(Err(_)) => {}
                            Err(_) => {
                                s.reset(code::STALE_FRAME);
                                st.fetch_add(1, Ordering::Relaxed);
                            }
                        }
                    }
                    inf.fetch_sub(1, Ordering::Relaxed);
                });
            }
            Some(pkt) = async { match audio_rx.as_mut() { Some(r) => r.recv().await, None => std::future::pending().await } } => {
                if opts.hooks.paused() { continue; }
                let msg = Message::AudioFrame {
                    encoding_id: AUDIO_ENCODING,
                    start_time: pkt.capture_us.saturating_sub(epoch) * 48 / 1000,
                    payload: pkt.data,
                    duration: None,
                };
                let _ = send_unordered(&conn, &msg, i32::MAX - 1).await;
            }
            Some(inc) = incoming.recv() => match inc.msg {
                Message::ClockSyncRequest { request_id, t0_us } => {
                    ctl.send(&Message::ClockSyncResponse { request_id, t0_us, t1_us: inc.at_us, t2_us: now_us() }).await?;
                }
                Message::KeyframeRequest { .. } => {
                    report.keyframe_requests += 1;
                    if last_kf.elapsed() > Duration::from_millis(100) {
                        video.force_keyframe();
                        last_kf = Instant::now();
                    }
                }
                Message::NetworkFeedback { transit_delta_us, frames_lost, .. } => {
                    signals.transit_delta_us = signals.transit_delta_us.max(transit_delta_us);
                    signals.frames_lost += frames_lost;
                }
                Message::BitrateLimitRequest { max_bitrate, .. } => {
                    rate.max = (max_bitrate as u32).max(rate.min);
                }
                Message::InputEvent { input, .. } => {
                    report.inputs += 1;
                    let class = match &input {
                        Input::PointerMotion { .. } | Input::PointerButton { .. } | Input::Scroll { .. } => input_class::POINTER,
                        Input::Key { .. } => input_class::KEYBOARD,
                        Input::Touch { .. } => input_class::TOUCH,
                        Input::RemoteKey { .. } => input_class::REMOTE_KEYS,
                        Input::Text { .. } => input_class::TEXT,
                    };
                    if granted & class != 0 {
                        if let Some(s) = input_sink.as_mut() { s.input(&input); }
                    }
                }
                Message::EndEvent { reason, .. } => { report.end_reason = Some(reason); break; }
                Message::StreamingSessionTerminateEvent { .. } => { report.end_reason = Some(end_reason::RECEIVER_STOPPED); break; }
                Message::StreamingSessionTerminateRequest { request_id, .. } => {
                    ctl.send(&Message::StreamingSessionTerminateResponse { request_id }).await?;
                    report.end_reason = Some(end_reason::RECEIVER_STOPPED);
                    break;
                }
                Message::AgentInfoRequest { request_id } => {
                    ctl.send(&Message::AgentInfoResponse { request_id, info: agent_info(&opts.name, false) }).await?;
                }
                _ => {}
            },
            _ = tick.tick() => {
                signals.local_drops = std::mem::take(&mut local_drops);
                // Sender-side queuing signal: smoothed RTT above the path minimum.
                let rtt = conn.stats().rtt;
                min_rtt = min_rtt.min(rtt);
                let inflation = rtt.saturating_sub(min_rtt).as_micros() as i64;
                signals.transit_delta_us = signals.transit_delta_us.max(inflation);
                if opts.adaptive {
                    if let Some(t) = rate.update(std::mem::take(&mut signals), 250) {
                        video.set_bitrate(t);
                        if let Some(a) = &audio_keep { a.set_bitrate(if t < 1_500_000 { 32_000 } else { 64_000 }); }
                        report.bitrate_changes += 1;
                    }
                } else {
                    signals = Signals::default();
                }
            }
            _ = sec.tick() => {
                if opts.verbose {
                    let st = conn.stats();
                    eprintln!("send t={:.0}s sent/s={} encode={:.1}ms target={:.2}Mb/s inflight={} dropped={} stale={} rtt={:.1}ms lost_pkts={}",
                        started.elapsed().as_secs_f64(), sent_this_sec, encode_us_sum as f64 / 1000.0 / sent_this_sec.max(1) as f64, rate.target() as f64 / 1e6,
                        inflight.load(Ordering::Relaxed), report.frames_dropped, report.frames_stale,
                        st.rtt.as_secs_f64() * 1000.0, st.lost_packets);
                }
                let st = conn.stats();
                opts.hooks.stats(vec![
                    ("fps", sent_this_sec as f64),
                    ("bitrate", rate.target() as f64),
                    ("rtt_ms", st.rtt.as_secs_f64() * 1000.0),
                    ("encode_ms", encode_us_sum as f64 / 1000.0 / sent_this_sec.max(1) as f64),
                    ("frames_sent", report.frames_sent as f64),
                    ("frames_dropped", report.frames_dropped as f64),
                ]);
                sent_this_sec = 0;
                encode_us_sum = 0;
            }
            _ = video_errors.changed() => {
                let e = video_errors.borrow().clone();
                if let Some(e) = e {
                    let _ = ctl.send(&Message::EndEvent { session_id: SESSION, reason: end_reason::ERROR, message: Some(e.clone()) }).await;
                    bail!("sender pipeline: {e}");
                }
            }
            _ = &mut end => {
                report.end_reason = Some(end_reason::SENDER_STOPPED);
                ctl.send(&Message::EndEvent { session_id: SESSION, reason: end_reason::SENDER_STOPPED, message: None }).await?;
                ctl.send(&Message::StreamingSessionTerminateEvent { session_id: SESSION }).await?;
                tokio::time::sleep(Duration::from_millis(300)).await;
                break;
            }
            reason = &mut closed => {
                report.end_reason = Some(end_reason::NETWORK);
                log::info!("connection closed: {reason}");
                break;
            }
        }
    }
    video.stop();
    report.final_bitrate = rate.target();
    conn.close(code::DONE, "done");
    Ok(report)
}

pub fn agent_info(name: &str, receiver: bool) -> AgentInfo {
    let mut caps = vec![capability::LUMA_BEAM_1, capability::LUMA_INPUT_BACK_CHANNEL];
    if receiver {
        caps.extend([
            capability::RECEIVE_AUDIO,
            capability::RECEIVE_VIDEO,
            capability::RECEIVE_STREAMING,
            capability::RECEIVE_REMOTE_PLAYBACK,
            capability::LUMA_EXTEND,
            capability::LUMA_WINDOW,
            capability::LUMA_STAGE,
        ]);
    } else {
        caps.extend([capability::SEND_STREAMING, capability::CONTROL_REMOTE_PLAYBACK]);
    }
    AgentInfo {
        display_name: name.into(),
        model_name: "Luma".into(),
        capabilities: caps,
        state_token: format!("{:08x}", now_us() as u32),
        locales: vec![],
    }
}
