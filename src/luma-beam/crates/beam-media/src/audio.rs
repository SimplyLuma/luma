//! Opus audio: 10 ms packets, restricted low-delay mode, adaptive bitrate.

use gst::prelude::*;
use tokio::sync::mpsc;

use crate::{codecs, make, now_us, Result};

pub const RATE: u32 = 48_000;
pub const CHANNELS: u32 = 2;
/// Samples per packet at 48 kHz (10 ms).
pub const FRAME: u64 = 480;

pub enum AudioSource {
    Test,
    /// The default output's monitor: what the person hears.
    System,
}

pub struct AudioPacket {
    pub data: Vec<u8>,
    pub capture_us: u64,
}

pub struct AudioSender {
    pipeline: gst::Pipeline,
    encoder: gst::Element,
    pub packets: mpsc::Receiver<AudioPacket>,
    pub errors: tokio::sync::watch::Receiver<Option<String>>,
}

impl AudioSender {
    pub fn new(source: AudioSource, bitrate: u32) -> Result<Self> {
        let pipeline = gst::Pipeline::with_name("beam-audio-send");
        pipeline.use_clock(Some(&gst::SystemClock::obtain()));
        let src = match source {
            AudioSource::Test => {
                let s = make("audiotestsrc")?;
                codecs::set_str(&s, "is-live", "true");
                codecs::set_str(&s, "wave", "ticks");
                s
            }
            AudioSource::System => {
                let s = make("pulsesrc")?;
                codecs::set_str(&s, "device", "@DEFAULT_MONITOR@");
                codecs::set_str(&s, "buffer-time", "20000");
                codecs::set_str(&s, "latency-time", "10000");
                s
            }
        };
        let conv = make("audioconvert")?;
        let res = make("audioresample")?;
        let caps = make("capsfilter")?;
        caps.set_property(
            "caps",
            gst::Caps::builder("audio/x-raw")
                .field("rate", RATE as i32)
                .field("channels", CHANNELS as i32)
                .build(),
        );
        let enc = make("opusenc")?;
        codecs::set_str(&enc, "frame-size", "10");
        codecs::set_str(&enc, "audio-type", "restricted-lowdelay");
        codecs::set_str(&enc, "bitrate", &bitrate.to_string());
        codecs::set_str(&enc, "inband-fec", "true");
        codecs::set_str(&enc, "packet-loss-percentage", "5");
        let sink = gst_app::AppSink::builder().sync(false).max_buffers(16).drop(true).build();
        let chain = [src, conv, res, caps, enc.clone(), sink.clone().upcast()];
        pipeline.add_many(&chain)?;
        gst::Element::link_many(&chain)?;
        let (tx, rx) = mpsc::channel(64);
        sink.set_callbacks(
            gst_app::AppSinkCallbacks::builder()
                .new_sample(move |s| {
                    let sample = s.pull_sample().map_err(|_| gst::FlowError::Eos)?;
                    if let Some(buf) = sample.buffer() {
                        let map = buf.map_readable().map_err(|_| gst::FlowError::Error)?;
                        let base = s.base_time().map(|t| t.nseconds()).unwrap_or(0);
                        let capture_us = buf.pts().map(|p| (base + p.nseconds()) / 1000).unwrap_or_else(now_us);
                        let _ = tx.try_send(AudioPacket { data: map.as_slice().to_vec(), capture_us });
                    }
                    Ok(gst::FlowSuccess::Ok)
                })
                .build(),
        );
        let errors = crate::watch_bus(&pipeline, "beam-audio-send");
        Ok(Self { pipeline, encoder: enc, packets: rx, errors })
    }

    pub fn start(&self) -> Result<()> {
        self.pipeline.set_state(gst::State::Playing)?;
        Ok(())
    }

    pub fn set_bitrate(&self, bps: u32) {
        codecs::set_str(&self.encoder, "bitrate", &bps.clamp(6000, 510_000).to_string());
    }
}

impl Drop for AudioSender {
    fn drop(&mut self) {
        let _ = self.pipeline.set_state(gst::State::Null);
    }
}

pub struct AudioReceiver {
    pipeline: gst::Pipeline,
    src: gst_app::AppSrc,
    pub errors: tokio::sync::watch::Receiver<Option<String>>,
}

impl AudioReceiver {
    /// `sink`: None for the default output, Some("fakesink") for tests.
    pub fn new(sink: Option<&str>) -> Result<Self> {
        let pipeline = gst::Pipeline::with_name("beam-audio-recv");
        pipeline.use_clock(Some(&gst::SystemClock::obtain()));
        let src = gst_app::AppSrc::builder()
            .caps(
                &gst::Caps::builder("audio/x-opus")
                    .field("channel-mapping-family", 0i32)
                    .field("channels", CHANNELS as i32)
                    .field("rate", RATE as i32)
                    .build(),
            )
            .is_live(true)
            .format(gst::Format::Time)
            .do_timestamp(true)
            .block(false)
            .build();
        let dec = make("opusdec")?;
        codecs::set_str(&dec, "plc", "true");
        codecs::set_str(&dec, "use-inband-fec", "true");
        let conv = make("audioconvert")?;
        let res = make("audioresample")?;
        let out = make(sink.unwrap_or("autoaudiosink"))?;
        codecs::set_str(&out, "sync", "false");
        codecs::set_str(&out, "buffer-time", "40000");
        codecs::set_str(&out, "latency-time", "10000");
        let chain = [src.clone().upcast(), dec, conv, res, out];
        pipeline.add_many(&chain)?;
        gst::Element::link_many(&chain)?;
        let errors = crate::watch_bus(&pipeline, "beam-audio-recv");
        Ok(Self { pipeline, src, errors })
    }

    pub fn start(&self) -> Result<()> {
        self.pipeline.set_state(gst::State::Playing)?;
        Ok(())
    }

    pub fn push(&self, data: Vec<u8>) {
        let _ = self.src.push_buffer(gst::Buffer::from_mut_slice(data));
    }
}

impl Drop for AudioReceiver {
    fn drop(&mut self) {
        let _ = self.pipeline.set_state(gst::State::Null);
    }
}
