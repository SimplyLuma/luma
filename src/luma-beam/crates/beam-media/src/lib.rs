//! Beam media pipeline (GStreamer).
//!
//! Sender: portal ScreenCast (PipeWire) or a test source, hardware encode
//! (VA-API, V4L2, NVENC) with software fallback, H.264 and HEVC Annex B access
//! units out. Receiver: access units in, hardware decode, low-latency render.
//! Opus audio both ways.

pub mod audio;
pub mod codecs;
pub mod compose;
pub mod marks;
pub mod mutter;
pub mod navigation;
pub mod player;
pub mod portal;
pub mod video_recv;
pub mod video_send;

pub use codecs::Codec;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("GStreamer: {0}")]
    Gst(String),
    #[error("no usable {0}")]
    NoElement(String),
    #[error("portal: {0}")]
    Portal(String),
}

pub type Result<T> = std::result::Result<T, Error>;

impl From<gst::glib::BoolError> for Error {
    fn from(e: gst::glib::BoolError) -> Self {
        Self::Gst(e.to_string())
    }
}

impl From<gst::StateChangeError> for Error {
    fn from(e: gst::StateChangeError) -> Self {
        Self::Gst(e.to_string())
    }
}

pub fn init() -> Result<()> {
    gst::init().map_err(|e| Error::Gst(e.to_string()))
}

/// CLOCK_MONOTONIC in microseconds: the clock Beam timestamps use on each
/// device, and the clock GStreamer's system clock and PipeWire run on.
pub fn now_us() -> u64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: valid pointer to a timespec; CLOCK_MONOTONIC always exists.
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as u64 * 1_000_000 + ts.tv_nsec as u64 / 1000
}

/// Whether a GStreamer element factory is installed.
pub fn has_element(factory: &str) -> bool {
    gst::ElementFactory::find(factory).is_some()
}

pub(crate) fn make(factory: &str) -> Result<gst::Element> {
    gst::ElementFactory::make(factory).build().map_err(|_| Error::NoElement(factory.into()))
}

/// Watch a pipeline's bus on a thread and log errors and warnings. The
/// returned receiver holds the first error text.
pub(crate) fn watch_bus(pipeline: &gst::Pipeline, what: &'static str) -> tokio::sync::watch::Receiver<Option<String>> {
    use gst::prelude::*;
    let (tx, rx) = tokio::sync::watch::channel(None);
    let bus = pipeline.bus().expect("pipeline has a bus");
    std::thread::Builder::new()
        .name(format!("{what}-bus"))
        .spawn(move || {
            loop {
                let Some(msg) = bus.timed_pop(gst::ClockTime::from_mseconds(250)) else {
                    // The owner dropped its receiver: the pipeline is gone.
                    if tx.is_closed() {
                        break;
                    }
                    continue;
                };
                match msg.view() {
                    gst::MessageView::Error(e) => {
                        let text = format!(
                            "{}: {} ({})",
                            e.src().map(|s| s.name().to_string()).unwrap_or_default(),
                            e.error(),
                            e.debug().unwrap_or_default()
                        );
                        log::error!("{what}: {text}");
                        let _ = tx.send(Some(text));
                        break;
                    }
                    gst::MessageView::Warning(w) => log::warn!("{what}: {}", w.error()),
                    gst::MessageView::Eos(_) => break,
                    _ => {}
                }
            }
        })
        .expect("spawn bus thread");
    rx
}
