//! Encoder and decoder selection. Hardware first, software last; an element
//! is used only if its factory exists and it reaches READY (the device opens).

use gst::prelude::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Codec {
    H264,
    H265,
}

impl Codec {
    pub fn parse(s: &str) -> Option<Self> {
        match s.to_ascii_lowercase().as_str() {
            "h264" | "avc" | "h.264" => Some(Self::H264),
            "h265" | "hevc" | "h.265" => Some(Self::H265),
            _ => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::H264 => "h264",
            Self::H265 => "hevc",
        }
    }
    /// RFC 6381 codec string offered on the wire (protocol.md, "Codecs").
    pub fn rfc6381(self) -> &'static str {
        match self {
            // Constrained Baseline, level 4.2 (1080p60).
            Self::H264 => "avc1.42E02A",
            // Main profile, main tier, level 5.1 (2160p60).
            Self::H265 => "hvc1.1.6.L153.B0",
        }
    }
    pub fn from_rfc6381(s: &str) -> Option<Self> {
        if s.starts_with("avc1") || s.starts_with("avc3") {
            Some(Self::H264)
        } else if s.starts_with("hvc1") || s.starts_with("hev1") {
            Some(Self::H265)
        } else {
            None
        }
    }
    pub fn caps(self) -> gst::Caps {
        let media = match self {
            Self::H264 => "video/x-h264",
            Self::H265 => "video/x-h265",
        };
        gst::Caps::builder(media).field("stream-format", "byte-stream").field("alignment", "au").build()
    }
    pub fn parser(self) -> &'static str {
        match self {
            Self::H264 => "h264parse",
            Self::H265 => "h265parse",
        }
    }
}

pub struct EncoderSpec {
    pub element: &'static str,
    pub codec: Codec,
    pub hardware: bool,
    /// Uses VA memory: feed it through vapostproc.
    pub va: bool,
    /// Bitrate property unit: bits per second (true) or kbit/s.
    pub bps: bool,
}

pub const ENCODERS: &[EncoderSpec] = &[
    EncoderSpec { element: "vah264lpenc", codec: Codec::H264, hardware: true, va: true, bps: false },
    EncoderSpec { element: "vah264enc", codec: Codec::H264, hardware: true, va: true, bps: false },
    EncoderSpec { element: "v4l2h264enc", codec: Codec::H264, hardware: true, va: false, bps: true },
    EncoderSpec { element: "nvh264enc", codec: Codec::H264, hardware: true, va: false, bps: false },
    EncoderSpec { element: "x264enc", codec: Codec::H264, hardware: false, va: false, bps: false },
    EncoderSpec { element: "openh264enc", codec: Codec::H264, hardware: false, va: false, bps: true },
    EncoderSpec { element: "vah265lpenc", codec: Codec::H265, hardware: true, va: true, bps: false },
    EncoderSpec { element: "vah265enc", codec: Codec::H265, hardware: true, va: true, bps: false },
    EncoderSpec { element: "v4l2h265enc", codec: Codec::H265, hardware: true, va: false, bps: true },
    EncoderSpec { element: "nvh265enc", codec: Codec::H265, hardware: true, va: false, bps: false },
    EncoderSpec { element: "x265enc", codec: Codec::H265, hardware: false, va: false, bps: false },
];

pub struct DecoderSpec {
    pub element: &'static str,
    pub codec: Codec,
    pub hardware: bool,
}

pub const DECODERS: &[DecoderSpec] = &[
    DecoderSpec { element: "vah264dec", codec: Codec::H264, hardware: true },
    DecoderSpec { element: "v4l2slh264dec", codec: Codec::H264, hardware: true },
    DecoderSpec { element: "v4l2h264dec", codec: Codec::H264, hardware: true },
    DecoderSpec { element: "nvh264dec", codec: Codec::H264, hardware: true },
    DecoderSpec { element: "avdec_h264", codec: Codec::H264, hardware: false },
    DecoderSpec { element: "openh264dec", codec: Codec::H264, hardware: false },
    DecoderSpec { element: "vah265dec", codec: Codec::H265, hardware: true },
    DecoderSpec { element: "v4l2slh265dec", codec: Codec::H265, hardware: true },
    DecoderSpec { element: "v4l2h265dec", codec: Codec::H265, hardware: true },
    DecoderSpec { element: "nvh265dec", codec: Codec::H265, hardware: true },
    DecoderSpec { element: "avdec_h265", codec: Codec::H265, hardware: false },
    DecoderSpec { element: "libde265dec", codec: Codec::H265, hardware: false },
];

/// The element exists and opens its device.
fn usable(name: &str) -> bool {
    let Ok(e) = gst::ElementFactory::make(name).build() else { return false };
    let ok = e.set_state(gst::State::Ready).is_ok();
    let _ = e.set_state(gst::State::Null);
    ok
}

/// Set a property from its string form if the element has it. Unknown
/// properties and values are skipped, so one table serves every version.
pub fn set_str(e: &gst::Element, name: &str, value: &str) {
    let Some(pspec) = e.find_property(name) else { return };
    match glib_value(value, &pspec) {
        Some(v) => e.set_property_from_value(name, &v),
        None => log::debug!("{}: cannot set {name}={value}", e.name()),
    }
}

fn glib_value(value: &str, pspec: &gst::glib::ParamSpec) -> Option<gst::glib::Value> {
    use gst::prelude::GstValueExt;
    gst::glib::Value::deserialize_with_pspec(value, pspec).ok()
}

pub fn encoders(codec: Codec, allow_hw: bool, allow_sw: bool) -> Vec<&'static EncoderSpec> {
    ENCODERS
        .iter()
        .filter(|s| s.codec == codec && ((s.hardware && allow_hw) || (!s.hardware && allow_sw)))
        .filter(|s| usable(s.element))
        .collect()
}

pub fn decoders(codec: Codec, allow_hw: bool, allow_sw: bool) -> Vec<&'static DecoderSpec> {
    DECODERS
        .iter()
        .filter(|s| s.codec == codec && ((s.hardware && allow_hw) || (!s.hardware && allow_sw)))
        .filter(|s| usable(s.element))
        .collect()
}

pub fn encoder_by_name(name: &str) -> Option<&'static EncoderSpec> {
    ENCODERS.iter().find(|s| s.element == name)
}

pub fn decoder_by_name(name: &str) -> Option<&'static DecoderSpec> {
    DECODERS.iter().find(|s| s.element == name)
}

/// Codecs this device can receive with hardware decode, then any decode.
pub fn receivable() -> Vec<(Codec, bool)> {
    [Codec::H265, Codec::H264]
        .into_iter()
        .filter_map(|c| {
            let d = decoders(c, true, true);
            d.first().map(|s| (c, s.hardware))
        })
        .collect()
}

/// Configure an encoder for low latency at `bitrate` bits per second.
pub fn configure_encoder(e: &gst::Element, spec: &EncoderSpec, bitrate: u32, fps: u32, screen: bool) {
    let gop = (fps * 2).max(30).to_string();
    set_bitrate(e, spec, bitrate);
    match spec.element {
        n if n.starts_with("va") => {
            set_str(e, "rate-control", "cbr");
            set_str(e, "key-int-max", &gop);
            set_str(e, "b-frames", "0");
            set_str(e, "ref-frames", "1");
            set_str(e, "target-usage", "6");
            set_str(e, "cabac", "false");
        }
        "v4l2h264enc" | "v4l2h265enc" => {
            let s = format!(
                "controls,video_bitrate={bitrate},video_bitrate_mode=1,video_gop_size={gop},h264_i_frame_period={gop},video_b_frames=0,repeat_sequence_header=1"
            );
            set_str(e, "extra-controls", &s);
        }
        "nvh264enc" | "nvh265enc" => {
            set_str(e, "gop-size", &gop);
            set_str(e, "bframes", "0");
            set_str(e, "zerolatency", "true");
            set_str(e, "rc-mode", "cbr");
            set_str(e, "preset", "low-latency-hq");
        }
        "x264enc" | "x265enc" => {
            set_str(e, "tune", "zerolatency");
            set_str(e, "speed-preset", "ultrafast");
            set_str(e, "key-int-max", &gop);
            set_str(e, "bframes", "0");
            set_str(e, "byte-stream", "true");
        }
        "openh264enc" => {
            set_str(e, "rate-control", "bitrate");
            set_str(e, "gop-size", &gop);
            set_str(e, "complexity", "low");
            set_str(e, "usage-type", if screen { "screen" } else { "camera" });
            set_str(e, "enable-frame-skip", "false");
            set_str(e, "multi-thread", "4");
        }
        _ => {}
    }
}

pub fn set_bitrate(e: &gst::Element, spec: &EncoderSpec, bitrate: u32) {
    if spec.element.starts_with("v4l2") {
        let s = format!("controls,video_bitrate={bitrate}");
        set_str(e, "extra-controls", &s);
    } else if spec.bps {
        set_str(e, "bitrate", &bitrate.to_string());
    } else {
        set_str(e, "bitrate", &(bitrate / 1000).max(1).to_string());
    }
}

pub fn configure_decoder(e: &gst::Element) {
    // Frame threading adds a frame of delay per thread; slices do not.
    set_str(e, "thread-type", "slice");
    set_str(e, "output-corrupt", "false");
    set_str(e, "discard-corrupted-frames", "true");
}
