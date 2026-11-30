//! Beam receiver session.

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use anyhow::bail;
use beam_media::audio::AudioReceiver;
use beam_media::codecs::{self, Codec};
use beam_media::now_us;
use beam_media::video_recv::{ReceiverConfig, Sink, VideoReceiver};
use beam_proto::*;
use beam_transport::Connection;

use super::stats::ReceiverReport;
use super::{code, send_unordered, spawn_incoming, Control};
use crate::clock::ClockSync;

#[derive(Clone)]
pub struct ReceiverOptions {
    pub name: String,
    pub sink: Sink,
    pub read_marks: bool,
    pub decoder: Option<String>,
    pub allow_hw: bool,
    pub allow_sw: bool,
    /// Codecs this receiver accepts, preferred first (default: HEVC, H.264).
    pub codecs: Vec<Codec>,
    /// None plays audio on the default output; Some("none") refuses audio.
    pub audio_sink: Option<String>,
    /// Native display for Extend and Stage.
    pub native: Option<Resolution>,
    /// Input classes this receiver wants to send back.
    pub input_wanted: u64,
    /// Send synthetic input (pointer circle, a key) to exercise the back-channel.
    pub synthetic_input: bool,
    /// Accept media mode (the receiver plays a sender's URL).
    pub media: bool,
    /// Let media mode open file:// URLs (tests only).
    pub media_files: bool,
    pub verbose: bool,
    /// Seconds of start-up excluded from latency figures.
    pub warmup: Duration,
    pub hooks: super::Hooks,
}

struct Assembly {
    parts: Vec<Option<Vec<u8>>>,
    got: u16,
    start_time: u64,
    key: bool,
    first: Instant,
}

struct Pending {
    payload: Vec<u8>,
    capture_us: u64,
    key: bool,
}

pub async fn run<C: Connection>(conn: C, opts: ReceiverOptions) -> anyhow::Result<ReceiverReport> {
    let r = run_inner(conn.clone(), opts).await;
    conn.close(if r.is_ok() { code::DONE } else { code::PROTOCOL }, "done");
    r
}

async fn run_inner<C: Connection>(conn: C, opts: ReceiverOptions) -> anyhow::Result<ReceiverReport> {
    let mut incoming = spawn_incoming(conn.clone());
    let mut ctl = Control::open(&conn).await?;
    let mut report = ReceiverReport::default();
    let mut clock = ClockSync::default();
    let mut video: Option<VideoReceiver> = None;
    let mut audio: Option<AudioReceiver> = None;
    let mut session_id = 0u64;
    let mut epoch = 0u64;
    let mut granted = 0u64;
    let mut fps_hint = 60u64;

    // Ordering state for video frames, which arrive on independent streams.
    let mut reorder: BTreeMap<u64, Pending> = BTreeMap::new();
    let mut assembly: std::collections::HashMap<u64, Assembly> = std::collections::HashMap::new();
    let mut expected: Option<u64> = None;
    let mut waiting_key = true;
    let mut gap_since: Option<Instant> = None;
    let mut last_kf_req = Instant::now() - Duration::from_secs(1);

    // Interval counters for feedback.
    let mut iv_frames = 0u64;
    let mut iv_lost = 0u64;
    let mut iv_bytes = 0u64;
    let mut iv_owd: Vec<i64> = Vec::new();
    // Means of recent intervals: their minimum is the uncongested baseline.
    // Interval means smooth out per-frame encoder jitter, which a per-frame
    // minimum would count as queuing.
    let mut owd_means: std::collections::VecDeque<i64> = std::collections::VecDeque::new();
    let mut arrivals: std::collections::HashMap<u64, u64> = std::collections::HashMap::new();
    let mut highest = 0u64;
    let mut sec_decoded = 0u64;
    let mut sec_lat = super::stats::Latencies::default();

    let mut first_decode: Option<Instant> = None;
    let mut started: Option<Instant> = None;
    let mut clock_tick = tokio::time::interval(Duration::from_millis(100));
    let mut feedback = tokio::time::interval(Duration::from_millis(250));
    let mut gap_tick = tokio::time::interval(Duration::from_millis(10));
    let mut sec = tokio::time::interval(Duration::from_secs(1));
    let mut input_tick = tokio::time::interval(Duration::from_millis(16));
    let mut input_phase = 0u64;
    let mut clock_rid = 0u64;
    let mut clock_count = 0u64;
    let mut decoded_rx: Option<tokio::sync::mpsc::UnboundedReceiver<beam_media::video_recv::Decoded>> = None;
    let mut errors_rx: Option<tokio::sync::watch::Receiver<Option<String>>> = None;
    let closed = conn.closed();
    tokio::pin!(closed);
    let stop = super::Hooks::stopped(opts.hooks.stop.clone());
    tokio::pin!(stop);
    let policy = super::media::MediaPolicy {
        allow: opts.media,
        allow_files: opts.media_files,
        sink: if opts.sink == Sink::Fake { beam_media::player::PlayerSink::Fake } else { beam_media::player::PlayerSink::Auto },
    };
    let mut playback: Option<super::media::Playback> = None;
    let mut media_events: Option<tokio::sync::mpsc::UnboundedReceiver<beam_media::player::PlayerEvent>> = None;
    let mut nav_rx: Option<tokio::sync::mpsc::UnboundedReceiver<beam_media::navigation::NavEvent>> = None;

    macro_rules! request_keyframe {
        () => {
            if last_kf_req.elapsed() > Duration::from_millis(150) {
                last_kf_req = Instant::now();
                report.keyframe_requests += 1;
                ctl.send(&Message::KeyframeRequest { session_id, encoding_id: 1, last_decoded: expected.map(|e| e.saturating_sub(1)) }).await?;
            }
        };
    }

    macro_rules! on_frame {
        ($seq:expr, $start_time:expr, $key:expr, $payload:expr, $at:expr) => {{
            let (seq, start_time, key, payload, at_us): (u64, u64, bool, Vec<u8>, u64) = ($seq, $start_time, $key, $payload, $at);
            let capture_us = epoch + start_time * 100 / 9;
            report.frames_received += 1;
            report.bytes += payload.len() as u64;
            iv_frames += 1;
            iv_bytes += payload.len() as u64;
            highest = highest.max(seq);
            if clock.ready() {
                let owd = at_us as i64 - clock.to_local(capture_us) as i64;
                iv_owd.push(owd);
                report.network.push(owd.max(0) as u64);
            }
            arrivals.insert(capture_us, at_us);
            if arrivals.len() > 600 { arrivals.retain(|c, _| *c + 5_000_000 > capture_us); }
            let exp = *expected.get_or_insert(seq);
            if seq < exp {
                report.frames_late += 1;
            } else {
                reorder.insert(seq, Pending { payload, capture_us, key });
            }
        }};
    }

    loop {
        tokio::select! {
            inc = incoming.recv() => {
                let Some(inc) = inc else { break };
                if super::media::handle_receiver(&inc.msg, &policy, &mut playback, &mut ctl, opts.verbose).await? {
                    if matches!(inc.msg, Message::RemotePlaybackStartRequest { .. }) {
                        media_events = playback.as_mut().map(|p| std::mem::replace(&mut p.player.events, tokio::sync::mpsc::unbounded_channel().1));
                    }
                    continue;
                }
                match inc.msg {
                    Message::AgentInfoRequest { request_id } => {
                        ctl.send(&Message::AgentInfoResponse { request_id, info: super::sender::agent_info(&opts.name, true) }).await?;
                    }
                    Message::StreamingCapabilitiesRequest { request_id } => {
                        let video_caps = codecs::receivable()
                            .into_iter()
                            .filter(|(c, _)| opts.codecs.contains(c))
                            .filter(|(c, _)| opts.decoder.as_deref().is_none_or(|d| codecs::decoder_by_name(d).is_some_and(|s| s.codec == *c)))
                            .map(|(c, hw)| ReceiveVideoCapability {
                                codec: c.rfc6381().into(),
                                max_resolution: Some(if hw && c == Codec::H265 { Resolution { width: 3840, height: 2160 } } else { Resolution { width: 1920, height: 1080 } }),
                                max_fps: Some(Ratio { num: 60, den: 1 }),
                                max_pixels_per_second: None,
                                min_bit_rate: None,
                                native_resolutions: opts.native.into_iter().collect(),
                                supports_scaling: Some(true),
                            })
                            .collect();
                        let audio_caps = if opts.audio_sink.as_deref() == Some("none") { vec![] } else {
                            vec![ReceiveAudioCapability { codec: "opus".into(), max_channels: Some(2), min_bit_rate: None }]
                        };
                        ctl.send(&Message::StreamingCapabilitiesResponse { request_id, capabilities: StreamingCapabilities { audio: audio_caps, video: video_caps } }).await?;
                    }
                    Message::BeamStartRequest { request_id, session_id: sid, mode, media_epoch_us, display, input_offered, .. } => {
                        // Approval belongs to luma-nearbyd and the Shell's card;
                        // this entry point is reached only after it.
                        session_id = sid;
                        epoch = media_epoch_us;
                        if let Some(d) = display {
                            report.width = d.width;
                            report.height = d.height;
                            fps_hint = (d.refresh_mhz / 1000).max(1);
                        }
                        let reply_display = match mode {
                            Mode::Extend | Mode::Stage => opts.native.map(|r| DisplayParams { width: r.width, height: r.height, refresh_mhz: 60_000, scale_percent: 100 }),
                            _ => None,
                        };
                        ctl.send(&Message::BeamStartResponse { request_id, result: result::SUCCESS, display: reply_display, input_wanted: opts.input_wanted & input_offered }).await?;
                        if opts.verbose { eprintln!("recv: session {sid} mode {mode:?}"); }
                    }
                    Message::InputGrantEvent { granted: g, .. } => granted = g,
                    Message::StreamingSessionStartRequest { request_id, session_id: sid, offers, .. } => {
                        let mut requests = Vec::new();
                        let mut chosen = None;
                        'pick: for (c, _hw) in codecs::receivable().into_iter().filter(|(c, _)| opts.codecs.contains(c)) {
                            for o in &offers {
                                for v in &o.video {
                                    if Codec::from_rfc6381(&v.codec_name) == Some(c) {
                                        chosen = Some((c, o.media_stream_id, v.encoding_id));
                                        break 'pick;
                                    }
                                }
                            }
                        }
                        let Some((c, stream_id, enc)) = chosen else {
                            ctl.send(&Message::StreamingSessionStartResponse { request_id, result: result::PERMANENT_ERROR, requests: vec![], stats_interval_us: 0 }).await?;
                            ctl.send(&Message::EndEvent { session_id: sid, reason: end_reason::UNSUPPORTED, message: Some("no common codec".into()) }).await?;
                            bail!("no offered codec is decodable here");
                        };
                        let mut rv = VideoReceiver::new(&ReceiverConfig {
                            codec: c,
                            decoder: opts.decoder.clone(),
                            allow_hw: opts.allow_hw,
                            allow_sw: opts.allow_sw,
                            sink: opts.sink.clone(),
                            read_marks: opts.read_marks,
                        })?;
                        rv.start()?;
                        report.codec = c.name().into();
                        report.decoder = rv.decoder_name().into();
                        report.decoder_hw = rv.hardware();
                        report.sink = rv.sink_name.clone();
                        decoded_rx = Some(std::mem::replace(&mut rv.decoded, tokio::sync::mpsc::unbounded_channel().1));
                        errors_rx = Some(rv.errors.clone());
                        if opts.sink != Sink::Fake && opts.input_wanted != 0 {
                            nav_rx = Some(rv.navigation());
                        }
                        video = Some(rv);
                        let audio_offer = offers.iter().find_map(|o| o.audio.iter().find(|a| a.codec_name == "opus").map(|a| a.encoding_id));
                        let audio_id = match (audio_offer, opts.audio_sink.as_deref()) {
                            (Some(_), Some("none")) | (None, _) => None,
                            (Some(id), sink) => {
                                let a = AudioReceiver::new(sink)?;
                                a.start()?;
                                audio = Some(a);
                                Some(id)
                            }
                        };
                        requests.push(MediaStreamRequest {
                            media_stream_id: stream_id,
                            audio: audio_id,
                            video: Some(VideoEncodingRequest { encoding_id: enc, target_resolution: None, max_fps: None }),
                        });
                        ctl.send(&Message::StreamingSessionStartResponse { request_id, result: result::SUCCESS, requests, stats_interval_us: 1_000_000 }).await?;
                        if opts.verbose {
                            eprintln!("recv: {} via {} ({}) to {}", c.name(), report.decoder, if report.decoder_hw { "hw" } else { "sw" }, report.sink);
                        }
                        started = Some(Instant::now());
                    }
                    Message::VideoFrame { .. } | Message::VideoFragment(_) | Message::AudioFrame { .. } if opts.hooks.paused() => {}
                    Message::VideoFrame { sequence_number: seq, depends_on, start_time, payload, .. } => {
                        on_frame!(seq, start_time, depends_on.is_empty(), payload, inc.at_us);
                    }
                    Message::VideoFragment(f) => {
                        let seq = f.sequence_number;
                        if expected.is_some_and(|e| seq < e) {
                            continue;
                        }
                        let a = assembly.entry(seq).or_insert_with(|| Assembly {
                            parts: vec![None; f.count as usize],
                            got: 0,
                            start_time: f.start_time,
                            key: f.keyframe,
                            first: Instant::now(),
                        });
                        if let Some(slot) = a.parts.get_mut(f.index as usize) {
                            if slot.is_none() {
                                *slot = Some(f.payload);
                                a.got += 1;
                            }
                        }
                        if a.got as usize == a.parts.len() {
                            let a = assembly.remove(&seq).expect("present");
                            let payload: Vec<u8> = a.parts.into_iter().flatten().flatten().collect();
                            on_frame!(seq, a.start_time, a.key, payload, inc.at_us);
                        } else if assembly.len() > 64 {
                            assembly.retain(|_, a| a.first.elapsed() < Duration::from_secs(1));
                        }
                    }
                    Message::AudioFrame { payload, .. } => {
                        if let Some(a) = &audio { a.push(payload); }
                    }
                    Message::ClockSyncResponse { request_id, t0_us, t1_us, t2_us } if request_id == clock_rid => {
                        clock.add(t0_us, t1_us, t2_us, inc.at_us);
                        report.clock_rtt_us = clock.best().map(|s| s.rtt_us);
                    }
                    Message::ClockSyncRequest { request_id, t0_us } => {
                        ctl.send(&Message::ClockSyncResponse { request_id, t0_us, t1_us: inc.at_us, t2_us: now_us() }).await?;
                    }
                    Message::EndEvent { reason, .. } => {
                        report.end_reason = Some(reason);
                        break;
                    }
                    Message::StreamingSessionTerminateEvent { .. } => break,
                    Message::StreamingSessionTerminateRequest { request_id, .. } => {
                        ctl.send(&Message::StreamingSessionTerminateResponse { request_id }).await?;
                        break;
                    }
                    _ => {}
                }
                // Hand every in-order frame to the decoder.
                while let Some(exp) = expected {
                    let Some(p) = reorder.remove(&exp) else { break };
                    expected = Some(exp + 1);
                    gap_since = None;
                    if waiting_key && !p.key {
                        continue;
                    }
                    waiting_key = false;
                    if let Some(v) = &video { v.push(p.payload, p.capture_us, p.key); }
                }
                if !reorder.is_empty() && gap_since.is_none() {
                    gap_since = Some(Instant::now());
                }
            }
            _ = gap_tick.tick() => {
                // A missing frame that has not arrived in ~3 frame times was
                // reset by the sender or lost with its connection: skip it and
                // restart from a keyframe.
                let limit = Duration::from_micros((3_000_000 / fps_hint).max(40_000));
                if let (Some(since), Some(exp)) = (gap_since, expected) {
                    if since.elapsed() > limit {
                        if let Some((&next, _)) = reorder.iter().next() {
                            let lost = next - exp;
                            report.frames_lost += lost;
                            iv_lost += lost;
                            expected = Some(next);
                            waiting_key = true;
                            gap_since = None;
                            request_keyframe!();
                            while let Some(exp) = expected {
                                let Some(p) = reorder.remove(&exp) else { break };
                                expected = Some(exp + 1);
                                if waiting_key && !p.key { continue; }
                                waiting_key = false;
                                if let Some(v) = &video { v.push(p.payload, p.capture_us, p.key); }
                            }
                            if !reorder.is_empty() { gap_since = Some(Instant::now()); }
                        }
                    }
                }
                if waiting_key && video.is_some() && expected.is_some() {
                    request_keyframe!();
                }
            }
            d = async { match decoded_rx.as_mut() { Some(r) => r.recv().await, None => std::future::pending().await } } => {
                let Some(d) = d else { continue };
                report.frames_decoded += 1;
                sec_decoded += 1;
                let first = *first_decode.get_or_insert_with(Instant::now);
                let warm = first.elapsed() >= opts.warmup;
                if clock.ready() && warm {
                    let lat = d.at_us.saturating_sub(clock.to_local(d.capture_us));
                    report.latency.push(lat);
                    sec_lat.push(lat);
                }
                if let Some(arr) = arrivals.remove(&d.capture_us) {
                    if warm { report.decode.push(d.at_us.saturating_sub(arr)); }
                }
                if opts.read_marks {
                    report.marks.add(d.mark);
                    if let (Some(m), true, true) = (d.mark, clock.ready(), warm) {
                        report.mark_latency.push(d.at_us.saturating_sub(clock.to_local(m.capture_us)));
                    }
                }
            }
            _ = clock_tick.tick() => {
                // Fast at first, then once a second.
                if clock_count < 20 || clock_count % 10 == 0 {
                    clock_rid += 1;
                    ctl.send(&Message::ClockSyncRequest { request_id: clock_rid, t0_us: now_us() }).await?;
                }
                clock_count += 1;
            }
            _ = feedback.tick(), if video.is_some() => {
                let transit_delta = if iv_owd.is_empty() { 0 } else {
                    let mean = iv_owd.iter().sum::<i64>() / iv_owd.len() as i64;
                    owd_means.push_back(mean);
                    if owd_means.len() > 40 { owd_means.pop_front(); }
                    mean - owd_means.iter().min().copied().unwrap_or(mean)
                };
                let msg = Message::NetworkFeedback {
                    session_id,
                    encoding_id: 1,
                    highest_sequence: highest,
                    frames_received: std::mem::take(&mut iv_frames),
                    frames_lost: std::mem::take(&mut iv_lost),
                    bytes_received: std::mem::take(&mut iv_bytes),
                    interval_us: 250_000,
                    transit_delta_us: transit_delta,
                    present_latency_us: sec_lat.pct(50.0).map(|ms| (ms * 1000.0) as u64),
                };
                iv_owd.clear();
                let _ = send_unordered(&conn, &msg, i32::MAX - 2).await;
            }
            ev = async { match media_events.as_mut() { Some(r) => r.recv().await, None => std::future::pending().await } } => {
                match ev {
                    Some(ev) => {
                        super::media::on_player_event(ev, &mut playback, &mut ctl).await?;
                        if let Some(p) = playback.as_ref() { opts.hooks.media(&p.state()); }
                    }
                    None => media_events = None,
                }
                if playback.is_none() { media_events = None; }
            }
            ev = async { match nav_rx.as_mut() { Some(r) => r.recv().await, None => std::future::pending().await } } => {
                let Some(ev) = ev else { nav_rx = None; continue };
                let inputs = crate::input::from_nav(&ev, granted);
                let motion_only = inputs.len() == 1 && matches!(inputs[0], Input::PointerMotion { .. } | Input::Touch { phase: 1, .. });
                for input in inputs {
                    let msg = Message::InputEvent { session_id, time_us: now_us(), input };
                    if motion_only {
                        let _ = send_unordered(&conn, &msg, i32::MAX - 3).await;
                    } else {
                        ctl.send(&msg).await?;
                    }
                }
            }
            _ = input_tick.tick(), if opts.synthetic_input && granted & input_class::POINTER != 0 => {
                input_phase += 1;
                let a = input_phase as f64 / 30.0;
                // A key press every 2 s, released on the next tick.
                let input = if input_phase % 120 < 2 && granted & input_class::KEYBOARD != 0 {
                    Input::Key { keycode: 30, pressed: input_phase % 120 == 0 }
                } else {
                    Input::PointerMotion { x: (32768.0 + 16000.0 * a.cos()) as u64, y: (32768.0 + 16000.0 * a.sin()) as u64 }
                };
                let msg = Message::InputEvent { session_id, time_us: now_us(), input };
                let _ = send_unordered(&conn, &msg, i32::MAX - 3).await;
            }
            _ = sec.tick() => {
                if let (true, Some(_)) = (opts.verbose, started) {
                    let f = |v: Option<f64>| v.map(|x| format!("{x:.1}")).unwrap_or_else(|| "-".into());
                    let st = conn.stats();
                    eprintln!("recv t={:.0}s fps={} received={} lost={} late={} lat_p50={}ms lat_p95={}ms rtt={:.1}ms marks_ok={} skipped={}",
                        started.map(|s| s.elapsed().as_secs_f64()).unwrap_or(0.0), sec_decoded, report.frames_received,
                        report.frames_lost, report.frames_late, f(sec_lat.pct(50.0)), f(sec_lat.pct(95.0)),
                        st.rtt.as_secs_f64() * 1000.0, report.marks.valid, report.marks.skipped);
                }
                if video.is_some() {
                    let _ = ctl.send(&Message::ReceiverStatsEvent {
                        session_id,
                        system_time_us: now_us(),
                        video: vec![ReceiverStatsVideo {
                            encoding_id: 1,
                            cumulative_decoded_frames: Some(report.frames_decoded),
                            cumulative_lost_frames: Some(report.frames_lost),
                            cumulative_buffer_delay_us: None,
                            cumulative_decode_delay_us: None,
                        }],
                    }).await;
                }
                if let Some(p) = playback.as_ref() {
                    let st = p.state();
                    if st.paused == Some(false) {
                        let _ = ctl.send(&Message::RemotePlaybackStateEvent { remote_playback_id: p.id, state: st }).await;
                    }
                }
                if started.is_some() {
                    let f = |v: Option<f64>| v.unwrap_or(-1.0);
                    opts.hooks.stats(vec![
                        ("fps", sec_decoded as f64),
                        ("frames_received", report.frames_received as f64),
                        ("frames_lost", report.frames_lost as f64),
                        ("latency_ms", f(sec_lat.pct(50.0))),
                        ("latency_p95_ms", f(sec_lat.pct(95.0))),
                        ("rtt_ms", conn.stats().rtt.as_secs_f64() * 1000.0),
                    ]);
                }
                sec_decoded = 0;
                sec_lat.clear();
            }
            changed = async { match errors_rx.as_mut() { Some(r) => r.changed().await, None => std::future::pending().await } } => {
                if changed.is_err() { errors_rx = None; continue; }
                let e = errors_rx.as_ref().and_then(|r| r.borrow().clone());
                if let Some(e) = e {
                    let _ = ctl.send(&Message::EndEvent { session_id, reason: end_reason::ERROR, message: Some(e.clone()) }).await;
                    bail!("receiver pipeline: {e}");
                }
            }
            _ = &mut closed => break,
            _ = &mut stop => {
                report.end_reason = Some(end_reason::RECEIVER_STOPPED);
                let _ = ctl.send(&Message::EndEvent { session_id, reason: end_reason::RECEIVER_STOPPED, message: None }).await;
                tokio::time::sleep(Duration::from_millis(200)).await;
                break;
            }
        }
    }
    // Let the decoder drain what it holds before reporting.
    tokio::time::sleep(Duration::from_millis(200)).await;
    if let Some(rx) = decoded_rx.as_mut() {
        while let Ok(d) = rx.try_recv() {
            report.frames_decoded += 1;
            if opts.read_marks {
                report.marks.add(d.mark);
            }
        }
    }
    report.seconds = started.map(|s| s.elapsed().as_secs_f64()).unwrap_or(0.0);
    drop(playback);
    drop(video);
    drop(audio);
    conn.close(code::DONE, "done");
    Ok(report)
}
