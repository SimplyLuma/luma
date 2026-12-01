//! Video sender: source, scaler, encoder, Annex B access units out.

use std::os::fd::{AsRawFd, OwnedFd};
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use gst::prelude::*;
use tokio::sync::mpsc;

use crate::codecs::{self, Codec, EncoderSpec};
use crate::compose::{self, Compositor};
use crate::{make, marks, now_us, Error, Result};

pub enum VideoSource {
    /// videotestsrc with motion; `marks` paints frame marks for measurement.
    Test { marks: bool },
    /// A portal ScreenCast stream (monitor, window or virtual monitor).
    PipeWire { fd: OwnedFd, node_id: u32 },
}

#[derive(Clone, Debug)]
pub struct VideoConfig {
    pub codec: Codec,
    /// Force an encoder element; None picks the best usable one.
    pub encoder: Option<String>,
    pub allow_hw: bool,
    pub allow_sw: bool,
    pub width: u32,
    pub height: u32,
    pub fps: u32,
    pub bitrate: u32,
    /// Screen content (tunes software encoders).
    pub screen: bool,
    /// Window mode: compose the window on the wallpaper (crate::compose).
    pub window: Option<compose::Settings>,
}

/// The window a test source paints in window mode, and its transparent
/// client-side shadow margin: the stream is the window plus the margin.
pub const TEST_WINDOW: (u32, u32) = (1200, 800);
pub const TEST_WINDOW_MARGIN: u32 = 24;
/// The test window's colour (straight RGB).
pub const TEST_WINDOW_RGB: [u8; 3] = [0x3c, 0xb4, 0x4b];

pub struct EncodedFrame {
    pub data: Vec<u8>,
    pub keyframe: bool,
    /// Sender CLOCK_MONOTONIC microseconds at capture.
    pub capture_us: u64,
    /// Microseconds the encoder held the frame (capture to encoded).
    pub encode_us: u64,
}

#[derive(Default)]
pub struct SendCounters {
    pub encoded: AtomicU64,
    pub dropped_queue: AtomicU64,
    pub bytes: AtomicU64,
}

pub struct VideoSender {
    pipeline: gst::Pipeline,
    encoder: gst::Element,
    spec: &'static EncoderSpec,
    sink: gst_app::AppSink,
    pub frames: mpsc::Receiver<EncodedFrame>,
    pub counters: Arc<SendCounters>,
    pub errors: tokio::sync::watch::Receiver<Option<String>>,
    compositor: Option<Compositor>,
    _fd: Option<OwnedFd>,
}

impl VideoSource {
    /// Another handle on the same source (the PipeWire fd is duplicated), for
    /// retrying with another encoder.
    pub fn try_clone(&self) -> std::io::Result<Self> {
        Ok(match self {
            Self::Test { marks } => Self::Test { marks: *marks },
            Self::PipeWire { fd, node_id } => Self::PipeWire { fd: fd.try_clone()?, node_id: *node_id },
        })
    }
}

impl VideoSender {
    pub fn new(source: VideoSource, cfg: &VideoConfig) -> Result<Self> {
        let spec = match &cfg.encoder {
            Some(name) => codecs::encoder_by_name(name).ok_or_else(|| Error::NoElement(name.clone()))?,
            None => *codecs::encoders(cfg.codec, cfg.allow_hw, cfg.allow_sw)
                .first()
                .ok_or_else(|| Error::NoElement(format!("{} encoder", cfg.codec.name())))?,
        };
        let pipeline = gst::Pipeline::with_name("beam-send");
        pipeline.use_clock(Some(&gst::SystemClock::obtain()));

        let mut chain: Vec<gst::Element> = Vec::new();
        let mut fd_keep = None;
        // Window mode composes on the GPU; without GL the window is sent as it is.
        let window = cfg.window.as_ref().filter(|_| {
            let ok = compose::available();
            if !ok {
                log::warn!("window mode: no GL compositor elements; sending the window uncomposed");
            }
            ok
        });
        let compositor = match window {
            Some(settings) => Some(Compositor::new(settings, cfg.width, cfg.height, cfg.fps)?),
            None => None,
        };
        let marker;
        match source {
            VideoSource::Test { marks: with_marks } if compositor.is_some() => {
                // A window: one colour inside a client-side shadow margin
                // (translucent next to the window, transparent beyond).
                let src = make("videotestsrc")?;
                codecs::set_str(&src, "is-live", "true");
                codecs::set_str(&src, "pattern", "solid-color");
                let [r, g, b] = TEST_WINDOW_RGB;
                src.set_property("foreground-color", 0xff00_0000u32 | (r as u32) << 16 | (g as u32) << 8 | b as u32);
                let m = TEST_WINDOW_MARGIN as usize;
                let (sw, sh) = (TEST_WINDOW.0 as usize + 2 * m, TEST_WINDOW.1 as usize + 2 * m);
                let caps = make("capsfilter")?;
                caps.set_property(
                    "caps",
                    gst::Caps::builder("video/x-raw")
                        .field("format", "RGBA")
                        .field("width", sw as i32)
                        .field("height", sh as i32)
                        .field("framerate", gst::Fraction::new(cfg.fps as i32, 1))
                        .build(),
                );
                caps.static_pad("src").expect("capsfilter src").add_probe(gst::PadProbeType::BUFFER, move |_, probe| {
                    if let Some(gst::PadProbeData::Buffer(ref mut buffer)) = probe.data {
                        if let Ok(mut map) = buffer.make_mut().map_writable() {
                            let data = map.as_mut_slice();
                            for y in 0..sh {
                                for x in 0..sw {
                                    let d = (m as isize - x as isize).max(x as isize - (sw - m - 1) as isize).max(m as isize - y as isize).max(y as isize - (sh - m - 1) as isize);
                                    if d > 0 && y * sw * 4 + x * 4 + 3 < data.len() {
                                        data[(y * sw + x) * 4 + 3] = if d <= 8 { 60 } else { 0 };
                                    }
                                }
                            }
                        }
                    }
                    gst::PadProbeReturn::Ok
                });
                chain.extend([src, caps]);
                marker = Some((make("identity")?, with_marks && marks::fits(cfg.width as usize, cfg.height as usize)));
            }
            VideoSource::Test { marks: with_marks } => {
                let src = make("videotestsrc")?;
                codecs::set_str(&src, "is-live", "true");
                codecs::set_str(&src, "pattern", "smpte");
                codecs::set_str(&src, "horizontal-speed", "8");
                let caps = make("capsfilter")?;
                caps.set_property(
                    "caps",
                    // NV12: what hardware encoders take; some VA drivers fail
                    // to upload three-plane I420.
                    gst::Caps::builder("video/x-raw")
                        .field("format", "NV12")
                        .field("width", cfg.width as i32)
                        .field("height", cfg.height as i32)
                        .field("framerate", gst::Fraction::new(cfg.fps as i32, 1))
                        .build(),
                );
                chain.push(src);
                chain.push(caps);
                marker = Some((make("identity")?, with_marks && marks::fits(cfg.width as usize, cfg.height as usize)));
            }
            VideoSource::PipeWire { fd, node_id } => {
                let src = make("pipewiresrc")?;
                src.set_property("fd", fd.as_raw_fd());
                codecs::set_str(&src, "path", &node_id.to_string());
                codecs::set_str(&src, "do-timestamp", "true");
                codecs::set_str(&src, "always-copy", "false");
                // Screen casts send frames on damage; repeat the last one so a
                // still screen keeps the stream and the decoder warm.
                codecs::set_str(&src, "keepalive-time", "250");
                let caps = make("capsfilter")?;
                caps.set_property(
                    "caps",
                    if compositor.is_some() {
                        // The window's alpha tells it from its client-side shadow
                        // and the stream padding (luma-cast asks the same).
                        gst::Caps::builder("video/x-raw")
                            .field("format", gst::List::new(["BGRA", "RGBA"]))
                            .field("max-framerate", gst::Fraction::new(cfg.fps as i32, 1))
                            .build()
                    } else {
                        // Ask the compositor for the receiver's size and rate (a virtual
                        // monitor takes this size).
                        gst::Caps::builder("video/x-raw")
                            .field("framerate", gst::FractionRange::new(gst::Fraction::new(0, 1), gst::Fraction::new(cfg.fps as i32, 1)))
                            .build()
                    },
                );
                chain.push(src);
                chain.push(caps);
                marker = Some((make("identity")?, false));
                fd_keep = Some(fd);
            }
        }
        if let Some(c) = &compositor {
            chain.push(c.bin.clone().upcast());
        }
        // Capture stamp (and test marks) on the picture that is encoded.
        if let Some((id, _)) = &marker {
            chain.push(id.clone());
        }

        let queue = make("queue")?;
        codecs::set_str(&queue, "max-size-buffers", "2");
        codecs::set_str(&queue, "max-size-bytes", "0");
        codecs::set_str(&queue, "max-size-time", "0");
        codecs::set_str(&queue, "leaky", "downstream");
        chain.push(queue);

        let raw_caps = make("capsfilter")?;
        if spec.va {
            let pp = make("vapostproc")?;
            codecs::set_str(&pp, "add-borders", "true");
            chain.push(pp);
            raw_caps.set_property(
                "caps",
                gst::Caps::builder("video/x-raw")
                    .features(["memory:VAMemory"])
                    .field("format", "NV12")
                    .field("width", cfg.width as i32)
                    .field("height", cfg.height as i32)
                    .build(),
            );
        } else {
            let conv = make("videoconvertscale")?;
            codecs::set_str(&conv, "add-borders", "true");
            chain.push(conv);
            let format = if spec.element.starts_with("v4l2") { "NV12" } else { "I420" };
            raw_caps.set_property(
                "caps",
                gst::Caps::builder("video/x-raw")
                    .field("format", format)
                    .field("width", cfg.width as i32)
                    .field("height", cfg.height as i32)
                    .build(),
            );
        }
        chain.push(raw_caps);

        let encoder = make(spec.element)?;
        codecs::configure_encoder(&encoder, spec, cfg.bitrate, cfg.fps, cfg.screen);
        chain.push(encoder.clone());

        let profile = make("capsfilter")?;
        profile.set_property(
            "caps",
            match cfg.codec {
                Codec::H264 => gst::Caps::builder("video/x-h264")
                    .field("profile", gst::List::new(["constrained-baseline", "baseline", "main", "high"]))
                    .build(),
                Codec::H265 => gst::Caps::builder("video/x-h265").field("profile", "main").build(),
            },
        );
        chain.push(profile);
        let parser = make(cfg.codec.parser())?;
        codecs::set_str(&parser, "config-interval", "-1");
        chain.push(parser);
        let out_caps = make("capsfilter")?;
        out_caps.set_property("caps", cfg.codec.caps());
        chain.push(out_caps);

        let sink = gst_app::AppSink::builder().sync(false).max_buffers(4).drop(false).build();
        chain.push(sink.clone().upcast());

        pipeline.add_many(&chain)?;
        gst::Element::link_many(&chain)?;

        if let Some((id, paint)) = marker {
            install_stamp(&id, paint);
        }

        let (tx, rx) = mpsc::channel(8);
        let counters = Arc::new(SendCounters::default());
        let c = counters.clone();
        sink.set_callbacks(
            gst_app::AppSinkCallbacks::builder()
                .new_sample(move |s| {
                    let sample = s.pull_sample().map_err(|_| gst::FlowError::Eos)?;
                    let Some(buf) = sample.buffer() else { return Ok(gst::FlowSuccess::Ok) };
                    let map = buf.map_readable().map_err(|_| gst::FlowError::Error)?;
                    let base = s.base_time().map(|t| t.nseconds()).unwrap_or(0);
                    // The capture stamp travels as a meta: encoders copy it to
                    // their output whatever they do to timestamps.
                    let capture_us = buf
                        .iter_meta::<gst::ReferenceTimestampMeta>()
                        .find(|m| m.reference().structure(0).is_some_and(|s| s.name() == STAMP_CAPS))
                        .map(|m| m.timestamp().useconds())
                        .or_else(|| buf.pts().map(|p| (base + p.nseconds()) / 1000))
                        .unwrap_or_else(now_us);
                    let now = now_us();
                    let frame = EncodedFrame {
                        data: map.as_slice().to_vec(),
                        keyframe: !buf.flags().contains(gst::BufferFlags::DELTA_UNIT),
                        capture_us,
                        encode_us: now.saturating_sub(capture_us),
                    };
                    c.encoded.fetch_add(1, Ordering::Relaxed);
                    c.bytes.fetch_add(frame.data.len() as u64, Ordering::Relaxed);
                    match tx.try_send(frame) {
                        Ok(()) => Ok(gst::FlowSuccess::Ok),
                        Err(mpsc::error::TrySendError::Full(_)) => {
                            c.dropped_queue.fetch_add(1, Ordering::Relaxed);
                            Ok(gst::FlowSuccess::Ok)
                        }
                        Err(mpsc::error::TrySendError::Closed(_)) => Err(gst::FlowError::Eos),
                    }
                })
                .build(),
        );

        let errors = crate::watch_bus(&pipeline, "beam-send");
        Ok(Self { pipeline, encoder, spec, sink, frames: rx, counters, errors, compositor, _fd: fd_keep })
    }

    pub fn encoder_name(&self) -> &'static str {
        self.spec.element
    }

    pub fn hardware(&self) -> bool {
        self.spec.hardware
    }

    pub fn start(&self) -> Result<()> {
        self.pipeline.set_state(gst::State::Playing)?;
        if let Some(c) = &self.compositor {
            c.push_background();
        }
        Ok(())
    }

    pub fn set_bitrate(&self, bps: u32) {
        codecs::set_bitrate(&self.encoder, self.spec, bps);
    }

    pub fn force_keyframe(&self) {
        let ev = gst_video::UpstreamForceKeyUnitEvent::builder().all_headers(true).build();
        self.sink.send_event(ev);
    }

    pub fn stop(&self) {
        let _ = self.pipeline.set_state(gst::State::Null);
    }
}

impl Drop for VideoSender {
    fn drop(&mut self) {
        self.stop();
    }
}

const STAMP_CAPS: &str = "timestamp/x-luma-beam-capture";

/// Stamp every frame with its capture time (sender CLOCK_MONOTONIC) as a
/// reference timestamp meta, and optionally paint the frame mark.
fn install_stamp(identity: &gst::Element, paint: bool) {
    let pad = identity.static_pad("src").expect("identity has a src pad");
    let frame = AtomicU32::new(0);
    let info: Mutex<Option<gst_video::VideoInfo>> = Mutex::new(None);
    let reference = gst::Caps::new_empty_simple(STAMP_CAPS);
    pad.add_probe(gst::PadProbeType::BUFFER, move |pad, probe| {
        let capture_us = now_us();
        if let Some(gst::PadProbeData::Buffer(ref mut buffer)) = probe.data {
            let buffer = buffer.make_mut();
            gst::ReferenceTimestampMeta::add(buffer, &reference, gst::ClockTime::from_useconds(capture_us), gst::ClockTime::NONE);
            if !paint {
                return gst::PadProbeReturn::Ok;
            }
            let mut guard = info.lock().unwrap();
            if guard.is_none() {
                *guard = pad.current_caps().and_then(|c| gst_video::VideoInfo::from_caps(&c).ok());
            }
            let Some(vi) = guard.as_ref() else { return gst::PadProbeReturn::Ok };
            if let Ok(mut map) = buffer.map_writable() {
                let off = vi.offset()[0];
                let stride = vi.stride()[0] as usize;
                let mark = marks::Mark { capture_us, frame: frame.fetch_add(1, Ordering::Relaxed) };
                marks::write(&mut map.as_mut_slice()[off..], stride, &mark);
            }
        }
        gst::PadProbeReturn::Ok
    });
}
