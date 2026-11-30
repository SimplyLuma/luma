//! Video receiver: Annex B access units in, decode, render with no buffering.

use std::sync::{Arc, Mutex};

use gst::prelude::*;
use tokio::sync::mpsc;

use crate::codecs::{self, Codec, DecoderSpec};
use crate::{make, marks, now_us, Error, Result};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Sink {
    /// Fullscreen waylandsink in a session, kmssink on a bare console.
    Auto,
    /// Discard pictures after decode (headless measurement).
    Fake,
    /// A named GStreamer sink element.
    Named(String),
}

#[derive(Clone, Debug)]
pub struct ReceiverConfig {
    pub codec: Codec,
    pub decoder: Option<String>,
    pub allow_hw: bool,
    pub allow_sw: bool,
    pub sink: Sink,
    /// Read frame marks from decoded pictures (needs CPU-readable output).
    pub read_marks: bool,
}

#[derive(Clone, Copy, Debug)]
pub struct Decoded {
    /// Sender capture time carried in the buffer timestamps.
    pub capture_us: u64,
    /// Receiver CLOCK_MONOTONIC when the picture left the decoder.
    pub at_us: u64,
    pub mark: Option<marks::Mark>,
}

pub struct VideoReceiver {
    pipeline: gst::Pipeline,
    src: gst_app::AppSrc,
    spec: &'static DecoderSpec,
    pub decoded: mpsc::UnboundedReceiver<Decoded>,
    pub errors: tokio::sync::watch::Receiver<Option<String>>,
    pub sink_name: String,
    sink: gst::Element,
}

pub(crate) fn auto_sink() -> Result<(gst::Element, String)> {
    let (name, e) = if std::env::var_os("WAYLAND_DISPLAY").is_some() {
        let e = make("waylandsink")?;
        codecs::set_str(&e, "fullscreen", "true");
        ("waylandsink", e)
    } else if std::env::var_os("DISPLAY").is_some() {
        ("autovideosink", make("autovideosink")?)
    } else {
        let e = make("kmssink")?;
        codecs::set_str(&e, "skip-vsync", "false");
        ("kmssink", e)
    };
    Ok((e, name.to_string()))
}

/// Marks from a DMA_DRM picture: linear NV12 through its video meta, or the
/// Pi's SAND128 columns. The column height is not in the caps; the first
/// candidate that yields a mark with a valid check is kept.
fn read_dma_drm(pad: &gst::Pad, buf: &gst::BufferRef, sand_lines: &Mutex<Option<usize>>) -> Option<marks::Mark> {
    let caps = pad.current_caps()?;
    let drm = caps.structure(0)?.get::<String>("drm-format").ok()?;
    let meta = buf.meta::<gst_video::VideoMeta>();
    let (off0, stride0, off1) = match &meta {
        Some(m) => (m.offset()[0], m.stride()[0] as usize, m.offset().get(1).copied().unwrap_or(0)),
        None => (0, 0, 0),
    };
    let map = buf.map_readable().ok()?;
    let y = map.as_slice().get(off0..)?;
    let Some((_, modifier)) = drm.split_once(':') else {
        return marks::read(y, stride0);
    };
    // DRM_FORMAT_MOD_BROADCOM_SAND128 with any column-height parameter.
    let m = u64::from_str_radix(modifier.trim_start_matches("0x"), 16).ok()?;
    if m & 0xff00_0000_0000_00ff != 0x0700_0000_0000_0004 {
        return None;
    }
    let param = ((m >> 8) & 0xffff_ffff) as usize;
    let mut known = sand_lines.lock().unwrap();
    if let Some(lines) = *known {
        return marks::read_sand128(y, lines);
    }
    let y_lines = off1.saturating_sub(off0) / 128;
    for lines in [param, stride0, y_lines + y_lines / 2, y_lines] {
        if lines == 0 {
            continue;
        }
        if let Some(mark) = marks::read_sand128(y, lines) {
            log::info!("SAND128 column height {lines} lines (modifier {modifier}, stride {stride0}, plane 1 at {off1})");
            *known = Some(lines);
            return Some(mark);
        }
    }
    None
}

impl VideoReceiver {
    pub fn new(cfg: &ReceiverConfig) -> Result<Self> {
        let spec = match &cfg.decoder {
            Some(name) => codecs::decoder_by_name(name).ok_or_else(|| Error::NoElement(name.clone()))?,
            None => *codecs::decoders(cfg.codec, cfg.allow_hw, cfg.allow_sw)
                .first()
                .ok_or_else(|| Error::NoElement(format!("{} decoder", cfg.codec.name())))?,
        };
        let pipeline = gst::Pipeline::with_name("beam-recv");
        pipeline.use_clock(Some(&gst::SystemClock::obtain()));

        let src = gst_app::AppSrc::builder()
            .caps(&cfg.codec.caps())
            .is_live(true)
            .format(gst::Format::Time)
            .do_timestamp(false)
            .block(false)
            .max_bytes(64 << 20)
            .build();
        let parser = make(cfg.codec.parser())?;
        let decoder = make(spec.element)?;
        codecs::configure_decoder(&decoder);
        let probe = make("identity")?;
        let mut chain: Vec<gst::Element> = vec![src.clone().upcast(), parser, decoder];
        // Stateless V4L2 decoders hand out DMA-BUFs (SAND128 on the Pi);
        // the probe reads those in place. Others decode to system memory for
        // the probe.
        if cfg.read_marks && !spec.element.starts_with("v4l2sl") {
            let caps = make("capsfilter")?;
            caps.set_property("caps", gst::Caps::new_empty_simple("video/x-raw"));
            chain.push(caps);
        }
        chain.push(probe.clone());
        let queue = make("queue")?;
        codecs::set_str(&queue, "max-size-buffers", "1");
        codecs::set_str(&queue, "max-size-bytes", "0");
        codecs::set_str(&queue, "max-size-time", "0");
        codecs::set_str(&queue, "leaky", "downstream");
        chain.push(queue);
        let (sink, sink_name) = match &cfg.sink {
            Sink::Auto => auto_sink()?,
            // fakevideosink proposes GstVideoMeta, which DMA-BUF decoders
            // (the Pi's SAND128 output) need to negotiate at all.
            Sink::Fake => (make("fakevideosink")?, "fakesink".to_string()),
            Sink::Named(n) => (make(n)?, n.clone()),
        };
        // Render each picture as soon as it is decoded.
        codecs::set_str(&sink, "sync", "false");
        codecs::set_str(&sink, "async", "false");
        codecs::set_str(&sink, "qos", "false");
        chain.push(sink.clone());
        pipeline.add_many(&chain)?;
        gst::Element::link_many(&chain)?;

        let (tx, rx) = mpsc::unbounded_channel();
        let read_marks = cfg.read_marks;
        let info: Arc<Mutex<Option<gst_video::VideoInfo>>> = Arc::new(Mutex::new(None));
        let sand_lines: Mutex<Option<usize>> = Mutex::new(None);
        probe.static_pad("src").expect("identity src").add_probe(gst::PadProbeType::BUFFER, move |pad, p| {
            let at_us = now_us();
            if let Some(gst::PadProbeData::Buffer(ref buf)) = p.data {
                let capture_us = buf.pts().map(|t| t.nseconds() / 1000).unwrap_or(0);
                let mut mark = None;
                if read_marks {
                    let mut g = info.lock().unwrap();
                    if g.is_none() {
                        // DMA_DRM caps parse to a format with no planes.
                        *g = pad
                            .current_caps()
                            .and_then(|c| gst_video::VideoInfo::from_caps(&c).ok())
                            .filter(|vi| vi.n_planes() > 0);
                    }
                    if let (Some(vi), Ok(map)) = (g.as_ref(), buf.map_readable()) {
                        let off = vi.offset()[0];
                        mark = map.as_slice().get(off..).and_then(|y| marks::read(y, vi.stride()[0] as usize));
                    } else if g.is_none() {
                        mark = read_dma_drm(pad, buf, &sand_lines);
                    }
                }
                let _ = tx.send(Decoded { capture_us, at_us, mark });
            }
            gst::PadProbeReturn::Ok
        });

        let errors = crate::watch_bus(&pipeline, "beam-recv");
        Ok(Self { pipeline, src, spec, decoded: rx, errors, sink_name, sink })
    }

    /// Pointer, touch and key events over the picture (window sinks only).
    pub fn navigation(&self) -> mpsc::UnboundedReceiver<crate::navigation::NavEvent> {
        crate::navigation::watch(&self.sink)
    }

    pub fn decoder_name(&self) -> &'static str {
        self.spec.element
    }

    pub fn hardware(&self) -> bool {
        self.spec.hardware
    }

    pub fn start(&self) -> Result<()> {
        self.pipeline.set_state(gst::State::Playing)?;
        Ok(())
    }

    /// Queue one access unit. `capture_us` is the sender's capture time in the
    /// receiver's clock domain or the sender's; it comes back in `Decoded`.
    pub fn push(&self, data: Vec<u8>, capture_us: u64, keyframe: bool) {
        let mut buf = gst::Buffer::from_mut_slice(data);
        {
            let b = buf.get_mut().expect("fresh buffer is writable");
            b.set_pts(gst::ClockTime::from_useconds(capture_us));
            if !keyframe {
                b.set_flags(gst::BufferFlags::DELTA_UNIT);
            }
        }
        let _ = self.src.push_buffer(buf);
    }

    pub fn stop(&self) {
        let _ = self.src.end_of_stream();
        let _ = self.pipeline.set_state(gst::State::Null);
    }
}

impl Drop for VideoReceiver {
    fn drop(&mut self) {
        self.stop();
    }
}
