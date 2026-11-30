//! Message types. Field numbers match the OSP CDDL (messages_appendix.cddl)
//! and docs/beam/protocol.md for the Luma extension.

use ciborium::Value;

use crate::cbor::{array, as_array, as_uint, bytes, int, text, uint, Map, MapBuilder};
use crate::Error;

pub mod key {
    // OSP
    pub const AGENT_INFO_REQUEST: u64 = 10;
    pub const AGENT_INFO_RESPONSE: u64 = 11;
    pub const AGENT_INFO_EVENT: u64 = 120;
    pub const REMOTE_PLAYBACK_MODIFY_REQUEST: u64 = 19;
    pub const REMOTE_PLAYBACK_MODIFY_RESPONSE: u64 = 20;
    pub const REMOTE_PLAYBACK_STATE_EVENT: u64 = 21;
    pub const AUDIO_FRAME: u64 = 22;
    pub const VIDEO_FRAME: u64 = 23;
    pub const REMOTE_PLAYBACK_START_REQUEST: u64 = 115;
    pub const REMOTE_PLAYBACK_START_RESPONSE: u64 = 116;
    pub const REMOTE_PLAYBACK_TERMINATION_REQUEST: u64 = 117;
    pub const REMOTE_PLAYBACK_TERMINATION_RESPONSE: u64 = 118;
    pub const REMOTE_PLAYBACK_TERMINATION_EVENT: u64 = 119;
    pub const STREAMING_CAPABILITIES_REQUEST: u64 = 122;
    pub const STREAMING_CAPABILITIES_RESPONSE: u64 = 123;
    pub const STREAMING_SESSION_START_REQUEST: u64 = 124;
    pub const STREAMING_SESSION_START_RESPONSE: u64 = 125;
    pub const STREAMING_SESSION_MODIFY_REQUEST: u64 = 126;
    pub const STREAMING_SESSION_MODIFY_RESPONSE: u64 = 127;
    pub const STREAMING_SESSION_TERMINATE_REQUEST: u64 = 128;
    pub const STREAMING_SESSION_TERMINATE_RESPONSE: u64 = 129;
    pub const STREAMING_SESSION_TERMINATE_EVENT: u64 = 130;
    pub const STREAMING_SESSION_SENDER_STATS_EVENT: u64 = 131;
    pub const STREAMING_SESSION_RECEIVER_STATS_EVENT: u64 = 132;
    // Luma mirroring extension
    pub const CLOCK_SYNC_REQUEST: u64 = 14110;
    pub const CLOCK_SYNC_RESPONSE: u64 = 14111;
    pub const BEAM_START_REQUEST: u64 = 14112;
    pub const BEAM_START_RESPONSE: u64 = 14113;
    pub const KEYFRAME_REQUEST: u64 = 14114;
    pub const NETWORK_FEEDBACK: u64 = 14115;
    pub const BITRATE_LIMIT_REQUEST: u64 = 14116;
    pub const INPUT_GRANT_EVENT: u64 = 14117;
    pub const INPUT_EVENT: u64 = 14118;
    pub const PAUSE_EVENT: u64 = 14119;
    pub const END_EVENT: u64 = 14120;
    pub const WINDOW_EVENT: u64 = 14121;
    pub const STAGE_STATE_EVENT: u64 = 14122;
    /// Binary, not CBOR: see `Fragment`.
    pub const VIDEO_FRAGMENT: u64 = 14123;
}

/// One datagram's share of a delta video frame (protocol.md "Video
/// carriage"). Header after the type key, big-endian: sequence number (8),
/// start time (8), fragment index (2), fragment count (2), flags (1, bit 0
/// keyframe), encoding id (1); the rest of the datagram is payload.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Fragment {
    pub sequence_number: u64,
    pub start_time: u64,
    pub index: u16,
    pub count: u16,
    pub keyframe: bool,
    pub encoding_id: u8,
    pub payload: Vec<u8>,
}

pub const FRAGMENT_HEADER: usize = 22;

impl Fragment {
    pub fn write(&self, out: &mut Vec<u8>) {
        out.extend_from_slice(&self.sequence_number.to_be_bytes());
        out.extend_from_slice(&self.start_time.to_be_bytes());
        out.extend_from_slice(&self.index.to_be_bytes());
        out.extend_from_slice(&self.count.to_be_bytes());
        out.push(self.keyframe as u8);
        out.push(self.encoding_id);
        out.extend_from_slice(&self.payload);
    }

    pub fn read(b: &[u8]) -> Result<Self, Error> {
        if b.len() < FRAGMENT_HEADER {
            return Err(Error::Truncated);
        }
        let u64_at = |i: usize| u64::from_be_bytes(b[i..i + 8].try_into().unwrap());
        let u16_at = |i: usize| u16::from_be_bytes(b[i..i + 2].try_into().unwrap());
        let f = Self {
            sequence_number: u64_at(0),
            start_time: u64_at(8),
            index: u16_at(16),
            count: u16_at(18),
            keyframe: b[20] & 1 == 1,
            encoding_id: b[21],
            payload: b[FRAGMENT_HEADER..].to_vec(),
        };
        if f.count == 0 || f.index >= f.count {
            return Err(Error::Schema("fragment index"));
        }
        Ok(f)
    }

    /// Split an access unit into fragments that fit `max_datagram` bytes
    /// including the type key.
    pub fn split(seq: u64, start_time: u64, keyframe: bool, encoding_id: u8, au: &[u8], max_datagram: usize) -> Vec<Self> {
        let room = max_datagram.saturating_sub(FRAGMENT_HEADER + 2).max(1);
        let chunks: Vec<&[u8]> = if au.is_empty() { vec![&[][..]] } else { au.chunks(room).collect() };
        let count = chunks.len().min(u16::MAX as usize) as u16;
        chunks
            .into_iter()
            .enumerate()
            .map(|(i, c)| Self {
                sequence_number: seq,
                start_time,
                index: i as u16,
                count,
                keyframe,
                encoding_id,
                payload: c.to_vec(),
            })
            .collect()
    }
}

/// OSP `result`.
pub mod result {
    pub const SUCCESS: u64 = 1;
    pub const INVALID_URL: u64 = 10;
    pub const TIMEOUT: u64 = 100;
    pub const TRANSIENT_ERROR: u64 = 101;
    pub const PERMANENT_ERROR: u64 = 102;
    pub const TERMINATING: u64 = 103;
    pub const UNKNOWN_ERROR: u64 = 199;
}

#[derive(Clone, Debug, PartialEq)]
pub struct AgentInfo {
    pub display_name: String,
    pub model_name: String,
    pub capabilities: Vec<u64>,
    pub state_token: String,
    pub locales: Vec<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Resolution {
    pub width: u64,
    pub height: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Ratio {
    pub num: u64,
    pub den: u64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ReceiveAudioCapability {
    pub codec: String,
    pub max_channels: Option<u64>,
    pub min_bit_rate: Option<u64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ReceiveVideoCapability {
    pub codec: String,
    pub max_resolution: Option<Resolution>,
    pub max_fps: Option<Ratio>,
    pub max_pixels_per_second: Option<u64>,
    pub min_bit_rate: Option<u64>,
    pub native_resolutions: Vec<Resolution>,
    pub supports_scaling: Option<bool>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct StreamingCapabilities {
    pub audio: Vec<ReceiveAudioCapability>,
    pub video: Vec<ReceiveVideoCapability>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct EncodingOffer {
    pub encoding_id: u64,
    pub codec_name: String,
    pub time_scale: u64,
    pub default_duration: Option<u64>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct MediaStreamOffer {
    pub media_stream_id: u64,
    pub display_name: Option<String>,
    pub audio: Vec<EncodingOffer>,
    pub video: Vec<EncodingOffer>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct VideoEncodingRequest {
    pub encoding_id: u64,
    pub target_resolution: Option<Resolution>,
    pub max_fps: Option<Ratio>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct MediaStreamRequest {
    pub media_stream_id: u64,
    pub audio: Option<u64>,
    pub video: Option<VideoEncodingRequest>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct SenderStatsVideo {
    pub encoding_id: u64,
    pub cumulative_sent_duration_us: Option<u64>,
    pub cumulative_encode_delay_us: Option<u64>,
    pub cumulative_dropped_frames: Option<u64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ReceiverStatsVideo {
    pub encoding_id: u64,
    pub cumulative_decoded_frames: Option<u64>,
    pub cumulative_lost_frames: Option<u64>,
    pub cumulative_buffer_delay_us: Option<u64>,
    pub cumulative_decode_delay_us: Option<u64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PlaybackSource {
    pub url: String,
    pub mime: String,
}

/// Subset of OSP `remote-playback-controls` that Beam's media mode uses.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct PlaybackControls {
    pub source: Option<PlaybackSource>,
    pub paused: Option<bool>,
    pub muted: Option<bool>,
    pub volume: Option<f64>,
    pub seek: Option<f64>,
    pub playback_rate: Option<f64>,
}

/// Subset of OSP `remote-playback-state`.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct PlaybackState {
    pub source: Option<PlaybackSource>,
    pub loading: Option<u64>,
    pub duration: Option<f64>,
    pub position: Option<f64>,
    pub playback_rate: Option<f64>,
    pub paused: Option<bool>,
    pub stalled: Option<bool>,
    pub ended: Option<bool>,
    pub volume: Option<f64>,
    pub muted: Option<bool>,
}

/// Beam session modes (docs/beam/protocol.md, "Modes").
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Mirror = 0,
    Extend = 1,
    Window = 2,
    Stage = 3,
}

impl Mode {
    pub fn from_u64(v: u64) -> Result<Self, Error> {
        Ok(match v {
            0 => Self::Mirror,
            1 => Self::Extend,
            2 => Self::Window,
            3 => Self::Stage,
            _ => return Err(Error::Schema("unknown mode")),
        })
    }
}

/// Input classes, as a bit mask in input grants.
pub mod input_class {
    pub const POINTER: u64 = 1;
    pub const KEYBOARD: u64 = 2;
    pub const TOUCH: u64 = 4;
    pub const REMOTE_KEYS: u64 = 8;
    pub const TEXT: u64 = 16;
}

/// Why a Beam session ended.
pub mod end_reason {
    pub const SENDER_STOPPED: u64 = 1;
    pub const RECEIVER_STOPPED: u64 = 2;
    pub const RECEIVER_DECLINED: u64 = 3;
    pub const WINDOW_CLOSED: u64 = 4;
    pub const CAPTURE_REVOKED: u64 = 5;
    pub const NETWORK: u64 = 6;
    pub const UNSUPPORTED: u64 = 7;
    pub const ERROR: u64 = 255;
}

/// Remote-control keys (TV remotes, CEC, presentation clickers).
pub mod remote_key {
    pub const UP: u64 = 1;
    pub const DOWN: u64 = 2;
    pub const LEFT: u64 = 3;
    pub const RIGHT: u64 = 4;
    pub const SELECT: u64 = 5;
    pub const BACK: u64 = 6;
    pub const HOME: u64 = 7;
    pub const MENU: u64 = 8;
    pub const PLAY_PAUSE: u64 = 9;
    pub const STOP: u64 = 10;
    pub const NEXT: u64 = 11;
    pub const PREVIOUS: u64 = 12;
    pub const FAST_FORWARD: u64 = 13;
    pub const REWIND: u64 = 14;
    pub const VOLUME_UP: u64 = 15;
    pub const VOLUME_DOWN: u64 = 16;
    pub const MUTE: u64 = 17;
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DisplayParams {
    pub width: u64,
    pub height: u64,
    /// Refresh rate in millihertz (60000 = 60 Hz).
    pub refresh_mhz: u64,
    /// Scale in percent (100, 125, 200...).
    pub scale_percent: u64,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Input {
    /// Absolute position in the video frame, 0..=65535 on each axis.
    PointerMotion { x: u64, y: u64 },
    /// Linux evdev button code (BTN_LEFT = 0x110).
    PointerButton { button: u64, pressed: bool },
    /// Scroll in logical pixels, or in wheel detents when `discrete`.
    Scroll { dx: f64, dy: f64, discrete: bool },
    /// Linux evdev key code (KEY_A = 30).
    Key { keycode: u64, pressed: bool },
    /// Touch point; phase 0 down, 1 motion, 2 up, 3 cancel.
    Touch { id: u64, phase: u64, x: u64, y: u64 },
    RemoteKey { key: u64, pressed: bool },
    Text { text: String },
}

#[derive(Clone, Debug, PartialEq)]
pub enum Message {
    AgentInfoRequest { request_id: u64 },
    AgentInfoResponse { request_id: u64, info: AgentInfo },
    AgentInfoEvent { info: AgentInfo },
    AudioFrame { encoding_id: u64, start_time: u64, payload: Vec<u8>, duration: Option<u64> },
    VideoFrame {
        encoding_id: u64,
        sequence_number: u64,
        depends_on: Vec<i64>,
        start_time: u64,
        duration: Option<u64>,
        payload: Vec<u8>,
        rotation: Option<u64>,
    },
    StreamingCapabilitiesRequest { request_id: u64 },
    StreamingCapabilitiesResponse { request_id: u64, capabilities: StreamingCapabilities },
    StreamingSessionStartRequest {
        request_id: u64,
        session_id: u64,
        offers: Vec<MediaStreamOffer>,
        stats_interval_us: u64,
    },
    StreamingSessionStartResponse {
        request_id: u64,
        result: u64,
        requests: Vec<MediaStreamRequest>,
        stats_interval_us: u64,
    },
    StreamingSessionModifyRequest { request_id: u64, session_id: u64, requests: Vec<MediaStreamRequest> },
    StreamingSessionModifyResponse { request_id: u64, result: u64 },
    StreamingSessionTerminateRequest { request_id: u64, session_id: u64 },
    StreamingSessionTerminateResponse { request_id: u64 },
    StreamingSessionTerminateEvent { session_id: u64 },
    SenderStatsEvent { session_id: u64, system_time_us: u64, video: Vec<SenderStatsVideo> },
    ReceiverStatsEvent { session_id: u64, system_time_us: u64, video: Vec<ReceiverStatsVideo> },
    RemotePlaybackStartRequest {
        request_id: u64,
        remote_playback_id: u64,
        sources: Vec<PlaybackSource>,
        headers: Vec<(String, String)>,
        controls: Option<PlaybackControls>,
    },
    RemotePlaybackStartResponse { request_id: u64, state: Option<PlaybackState> },
    RemotePlaybackModifyRequest { request_id: u64, remote_playback_id: u64, controls: PlaybackControls },
    RemotePlaybackModifyResponse { request_id: u64, result: u64, state: Option<PlaybackState> },
    RemotePlaybackStateEvent { remote_playback_id: u64, state: PlaybackState },
    RemotePlaybackTerminationRequest { request_id: u64, remote_playback_id: u64, reason: u64 },
    RemotePlaybackTerminationResponse { request_id: u64, result: u64 },
    RemotePlaybackTerminationEvent { remote_playback_id: u64, reason: u64 },
    // Luma extension
    ClockSyncRequest { request_id: u64, t0_us: u64 },
    ClockSyncResponse { request_id: u64, t0_us: u64, t1_us: u64, t2_us: u64 },
    BeamStartRequest {
        request_id: u64,
        session_id: u64,
        mode: Mode,
        media_epoch_us: u64,
        display: Option<DisplayParams>,
        window_title: Option<String>,
        input_offered: u64,
    },
    BeamStartResponse { request_id: u64, result: u64, display: Option<DisplayParams>, input_wanted: u64 },
    KeyframeRequest { session_id: u64, encoding_id: u64, last_decoded: Option<u64> },
    NetworkFeedback {
        session_id: u64,
        encoding_id: u64,
        highest_sequence: u64,
        frames_received: u64,
        frames_lost: u64,
        bytes_received: u64,
        interval_us: u64,
        transit_delta_us: i64,
        present_latency_us: Option<u64>,
    },
    BitrateLimitRequest { session_id: u64, encoding_id: u64, max_bitrate: u64 },
    InputGrantEvent { session_id: u64, granted: u64 },
    InputEvent { session_id: u64, time_us: u64, input: Input },
    PauseEvent { session_id: u64, paused: bool },
    EndEvent { session_id: u64, reason: u64, message: Option<String> },
    WindowEvent { session_id: u64, width: u64, height: u64, title: Option<String> },
    StageStateEvent { session_id: u64, slide: u64, slide_count: Option<u64> },
    VideoFragment(Fragment),
}

fn res_v(r: &Resolution) -> Value {
    MapBuilder::new().put(0, r.height).put(1, r.width).build()
}
fn res_d(v: &Value) -> Result<Resolution, Error> {
    let m = Map::from(v)?;
    Ok(Resolution { height: m.uint(0)?, width: m.uint(1)? })
}
fn ratio_v(r: &Ratio) -> Value {
    array([uint(r.num), uint(r.den)])
}
fn ratio_d(v: &Value) -> Result<Ratio, Error> {
    match as_array(v)? {
        [a, b] => Ok(Ratio { num: as_uint(a)?, den: as_uint(b)? }),
        _ => Err(Error::Schema("ratio")),
    }
}
fn fmt_v(codec: &str) -> Value {
    MapBuilder::new().put(0, codec).build()
}
fn fmt_d(v: &Value) -> Result<String, Error> {
    Map::from(v)?.text(0)
}

fn agent_info_v(i: &AgentInfo) -> Value {
    MapBuilder::new()
        .put(0, i.display_name.as_str())
        .put(1, i.model_name.as_str())
        .put(2, array(i.capabilities.iter().map(|c| uint(*c))))
        .put(3, i.state_token.as_str())
        .put(4, array(i.locales.iter().map(|l| text(l))))
        .build()
}
fn agent_info_d(v: &Value) -> Result<AgentInfo, Error> {
    let m = Map::from(v)?;
    Ok(AgentInfo {
        display_name: m.text(0)?,
        model_name: m.text(1)?,
        capabilities: m.array(2)?.iter().map(as_uint).collect::<Result<_, _>>()?,
        state_token: m.text(3)?,
        locales: m.opt_array(4)?.iter().map(crate::cbor::as_text).collect::<Result<_, _>>()?,
    })
}

fn caps_v(c: &StreamingCapabilities) -> Value {
    let audio = c.audio.iter().map(|a| {
        MapBuilder::new().put(0, fmt_v(&a.codec)).opt(1, a.max_channels).opt(2, a.min_bit_rate).build()
    });
    let video = c.video.iter().map(|v| {
        MapBuilder::new()
            .put(0, fmt_v(&v.codec))
            .opt(1, v.max_resolution.as_ref().map(res_v))
            .opt(2, v.max_fps.as_ref().map(ratio_v))
            .opt(3, v.max_pixels_per_second)
            .opt(4, v.min_bit_rate)
            .opt(
                7,
                (!v.native_resolutions.is_empty()).then(|| array(v.native_resolutions.iter().map(res_v))),
            )
            .opt(8, v.supports_scaling)
            .build()
    });
    MapBuilder::new().put(0, array(audio)).put(1, array(video)).put(2, array([])).build()
}
fn caps_d(v: &Value) -> Result<StreamingCapabilities, Error> {
    let m = Map::from(v)?;
    let audio = m
        .opt_array(0)?
        .iter()
        .map(|a| {
            let a = Map::from(a)?;
            Ok(ReceiveAudioCapability {
                codec: fmt_d(a.req(0)?)?,
                max_channels: a.opt_uint(1)?,
                min_bit_rate: a.opt_uint(2)?,
            })
        })
        .collect::<Result<_, Error>>()?;
    let video = m
        .opt_array(1)?
        .iter()
        .map(|v| {
            let v = Map::from(v)?;
            Ok(ReceiveVideoCapability {
                codec: fmt_d(v.req(0)?)?,
                max_resolution: v.get(1).map(res_d).transpose()?,
                max_fps: v.get(2).map(ratio_d).transpose()?,
                max_pixels_per_second: v.opt_uint(3)?,
                min_bit_rate: v.opt_uint(4)?,
                native_resolutions: v.opt_array(7)?.iter().map(res_d).collect::<Result<_, _>>()?,
                supports_scaling: v.opt_bool(8)?,
            })
        })
        .collect::<Result<_, Error>>()?;
    Ok(StreamingCapabilities { audio, video })
}

fn enc_offer_v(o: &EncodingOffer) -> Value {
    MapBuilder::new()
        .put(0, o.encoding_id)
        .put(1, o.codec_name.as_str())
        .put(2, o.time_scale)
        .opt(3, o.default_duration)
        .build()
}
fn enc_offer_d(v: &Value) -> Result<EncodingOffer, Error> {
    let m = Map::from(v)?;
    Ok(EncodingOffer {
        encoding_id: m.uint(0)?,
        codec_name: m.text(1)?,
        time_scale: m.uint(2)?,
        default_duration: m.opt_uint(3)?,
    })
}
fn offer_v(o: &MediaStreamOffer) -> Value {
    MapBuilder::new()
        .put(0, o.media_stream_id)
        .opt(1, o.display_name.as_deref())
        .opt(2, (!o.audio.is_empty()).then(|| array(o.audio.iter().map(enc_offer_v))))
        .opt(3, (!o.video.is_empty()).then(|| array(o.video.iter().map(enc_offer_v))))
        .build()
}
fn offer_d(v: &Value) -> Result<MediaStreamOffer, Error> {
    let m = Map::from(v)?;
    Ok(MediaStreamOffer {
        media_stream_id: m.uint(0)?,
        display_name: m.opt_text(1)?,
        audio: m.opt_array(2)?.iter().map(enc_offer_d).collect::<Result<_, _>>()?,
        video: m.opt_array(3)?.iter().map(enc_offer_d).collect::<Result<_, _>>()?,
    })
}
fn req_v(r: &MediaStreamRequest) -> Value {
    MapBuilder::new()
        .put(0, r.media_stream_id)
        .opt(1, r.audio.map(|id| MapBuilder::new().put(0, id).build()))
        .opt(
            2,
            r.video.as_ref().map(|v| {
                MapBuilder::new()
                    .put(0, v.encoding_id)
                    .opt(1, v.target_resolution.as_ref().map(res_v))
                    .opt(2, v.max_fps.as_ref().map(ratio_v))
                    .build()
            }),
        )
        .build()
}
fn req_d(v: &Value) -> Result<MediaStreamRequest, Error> {
    let m = Map::from(v)?;
    Ok(MediaStreamRequest {
        media_stream_id: m.uint(0)?,
        audio: m.get(1).map(|a| Map::from(a)?.uint(0)).transpose()?,
        video: m
            .get(2)
            .map(|v| {
                let v = Map::from(v)?;
                Ok::<_, Error>(VideoEncodingRequest {
                    encoding_id: v.uint(0)?,
                    target_resolution: v.get(1).map(res_d).transpose()?,
                    max_fps: v.get(2).map(ratio_d).transpose()?,
                })
            })
            .transpose()?,
    })
}

fn source_v(s: &PlaybackSource) -> Value {
    MapBuilder::new().put(0, s.url.as_str()).put(1, s.mime.as_str()).build()
}
fn source_d(v: &Value) -> Result<PlaybackSource, Error> {
    let m = Map::from(v)?;
    Ok(PlaybackSource { url: m.text(0)?, mime: m.text(1)? })
}
fn controls_v(c: &PlaybackControls) -> Value {
    MapBuilder::new()
        .opt(0, c.source.as_ref().map(source_v))
        .opt(3, c.paused)
        .opt(4, c.muted)
        .opt(5, c.volume)
        .opt(6, c.seek)
        .opt(8, c.playback_rate)
        .build()
}
fn controls_d(v: &Value) -> Result<PlaybackControls, Error> {
    let m = Map::from(v)?;
    Ok(PlaybackControls {
        source: m.get(0).map(source_d).transpose()?,
        paused: m.opt_bool(3)?,
        muted: m.opt_bool(4)?,
        volume: m.opt_f64(5)?,
        seek: m.opt_f64(6)?,
        playback_rate: m.opt_f64(8)?,
    })
}
fn state_v(s: &PlaybackState) -> Value {
    MapBuilder::new()
        .opt(1, s.source.as_ref().map(source_v))
        .opt(2, s.loading)
        .opt(6, s.duration)
        .opt(10, s.position)
        .opt(11, s.playback_rate)
        .opt(12, s.paused)
        .opt(14, s.stalled)
        .opt(15, s.ended)
        .opt(16, s.volume)
        .opt(17, s.muted)
        .build()
}
fn state_d(v: &Value) -> Result<PlaybackState, Error> {
    let m = Map::from(v)?;
    // duration may be null (unknown) in OSP.
    let duration = match m.get(6) {
        Some(Value::Null) | None => None,
        Some(v) => Some(crate::cbor::as_f64(v)?),
    };
    Ok(PlaybackState {
        source: m.get(1).map(source_d).transpose()?,
        loading: m.opt_uint(2)?,
        duration,
        position: m.opt_f64(10)?,
        playback_rate: m.opt_f64(11)?,
        paused: m.opt_bool(12)?,
        stalled: m.opt_bool(14)?,
        ended: m.opt_bool(15)?,
        volume: m.opt_f64(16)?,
        muted: m.opt_bool(17)?,
    })
}

fn display_v(d: &DisplayParams) -> Value {
    MapBuilder::new()
        .put(0, d.width)
        .put(1, d.height)
        .put(2, d.refresh_mhz)
        .put(3, d.scale_percent)
        .build()
}
fn display_d(v: &Value) -> Result<DisplayParams, Error> {
    let m = Map::from(v)?;
    Ok(DisplayParams {
        width: m.uint(0)?,
        height: m.uint(1)?,
        refresh_mhz: m.uint(2)?,
        scale_percent: m.opt_uint(3)?.unwrap_or(100),
    })
}

fn input_fields(b: MapBuilder, i: &Input) -> MapBuilder {
    match i {
        Input::PointerMotion { x, y } => b.put(2, 1u64).put(3, *x).put(4, *y),
        Input::PointerButton { button, pressed } => b.put(2, 2u64).put(3, *button).put(4, *pressed),
        Input::Scroll { dx, dy, discrete } => b.put(2, 3u64).put(3, *dx).put(4, *dy).put(5, *discrete),
        Input::Key { keycode, pressed } => b.put(2, 4u64).put(3, *keycode).put(4, *pressed),
        Input::Touch { id, phase, x, y } => b.put(2, 5u64).put(3, *id).put(4, *phase).put(5, *x).put(6, *y),
        Input::RemoteKey { key, pressed } => b.put(2, 6u64).put(3, *key).put(4, *pressed),
        Input::Text { text } => b.put(2, 7u64).put(3, text.as_str()),
    }
}
fn input_d(m: &Map) -> Result<Input, Error> {
    let b = |k| m.opt_bool(k).and_then(|v| v.ok_or(Error::Missing(k)));
    let f = |k| m.opt_f64(k).and_then(|v| v.ok_or(Error::Missing(k)));
    Ok(match m.uint(2)? {
        1 => Input::PointerMotion { x: m.uint(3)?, y: m.uint(4)? },
        2 => Input::PointerButton { button: m.uint(3)?, pressed: b(4)? },
        3 => Input::Scroll { dx: f(3)?, dy: f(4)?, discrete: m.opt_bool(5)?.unwrap_or(false) },
        4 => Input::Key { keycode: m.uint(3)?, pressed: b(4)? },
        5 => Input::Touch { id: m.uint(3)?, phase: m.uint(4)?, x: m.uint(5)?, y: m.uint(6)? },
        6 => Input::RemoteKey { key: m.uint(3)?, pressed: b(4)? },
        7 => Input::Text { text: m.text(3)? },
        _ => return Err(Error::Schema("unknown input kind")),
    })
}

impl Message {
    pub fn type_key(&self) -> u64 {
        use key::*;
        match self {
            Self::AgentInfoRequest { .. } => AGENT_INFO_REQUEST,
            Self::AgentInfoResponse { .. } => AGENT_INFO_RESPONSE,
            Self::AgentInfoEvent { .. } => AGENT_INFO_EVENT,
            Self::AudioFrame { .. } => AUDIO_FRAME,
            Self::VideoFrame { .. } => VIDEO_FRAME,
            Self::StreamingCapabilitiesRequest { .. } => STREAMING_CAPABILITIES_REQUEST,
            Self::StreamingCapabilitiesResponse { .. } => STREAMING_CAPABILITIES_RESPONSE,
            Self::StreamingSessionStartRequest { .. } => STREAMING_SESSION_START_REQUEST,
            Self::StreamingSessionStartResponse { .. } => STREAMING_SESSION_START_RESPONSE,
            Self::StreamingSessionModifyRequest { .. } => STREAMING_SESSION_MODIFY_REQUEST,
            Self::StreamingSessionModifyResponse { .. } => STREAMING_SESSION_MODIFY_RESPONSE,
            Self::StreamingSessionTerminateRequest { .. } => STREAMING_SESSION_TERMINATE_REQUEST,
            Self::StreamingSessionTerminateResponse { .. } => STREAMING_SESSION_TERMINATE_RESPONSE,
            Self::StreamingSessionTerminateEvent { .. } => STREAMING_SESSION_TERMINATE_EVENT,
            Self::SenderStatsEvent { .. } => STREAMING_SESSION_SENDER_STATS_EVENT,
            Self::ReceiverStatsEvent { .. } => STREAMING_SESSION_RECEIVER_STATS_EVENT,
            Self::RemotePlaybackStartRequest { .. } => REMOTE_PLAYBACK_START_REQUEST,
            Self::RemotePlaybackStartResponse { .. } => REMOTE_PLAYBACK_START_RESPONSE,
            Self::RemotePlaybackModifyRequest { .. } => REMOTE_PLAYBACK_MODIFY_REQUEST,
            Self::RemotePlaybackModifyResponse { .. } => REMOTE_PLAYBACK_MODIFY_RESPONSE,
            Self::RemotePlaybackStateEvent { .. } => REMOTE_PLAYBACK_STATE_EVENT,
            Self::RemotePlaybackTerminationRequest { .. } => REMOTE_PLAYBACK_TERMINATION_REQUEST,
            Self::RemotePlaybackTerminationResponse { .. } => REMOTE_PLAYBACK_TERMINATION_RESPONSE,
            Self::RemotePlaybackTerminationEvent { .. } => REMOTE_PLAYBACK_TERMINATION_EVENT,
            Self::ClockSyncRequest { .. } => CLOCK_SYNC_REQUEST,
            Self::ClockSyncResponse { .. } => CLOCK_SYNC_RESPONSE,
            Self::BeamStartRequest { .. } => BEAM_START_REQUEST,
            Self::BeamStartResponse { .. } => BEAM_START_RESPONSE,
            Self::KeyframeRequest { .. } => KEYFRAME_REQUEST,
            Self::NetworkFeedback { .. } => NETWORK_FEEDBACK,
            Self::BitrateLimitRequest { .. } => BITRATE_LIMIT_REQUEST,
            Self::InputGrantEvent { .. } => INPUT_GRANT_EVENT,
            Self::InputEvent { .. } => INPUT_EVENT,
            Self::PauseEvent { .. } => PAUSE_EVENT,
            Self::EndEvent { .. } => END_EVENT,
            Self::WindowEvent { .. } => WINDOW_EVENT,
            Self::StageStateEvent { .. } => STAGE_STATE_EVENT,
            Self::VideoFragment(_) => VIDEO_FRAGMENT,
        }
    }

    pub fn to_value(&self) -> Value {
        let m = MapBuilder::new;
        match self {
            Self::AgentInfoRequest { request_id } => m().put(0, *request_id).build(),
            Self::AgentInfoResponse { request_id, info } => {
                m().put(0, *request_id).put(1, agent_info_v(info)).build()
            }
            Self::AgentInfoEvent { info } => m().put(0, agent_info_v(info)).build(),
            Self::AudioFrame { encoding_id, start_time, payload, duration } => {
                let mut a = vec![uint(*encoding_id), uint(*start_time), bytes(payload)];
                if let Some(d) = duration {
                    a.push(m().put(0, *d).build());
                }
                Value::Array(a)
            }
            Self::VideoFrame { encoding_id, sequence_number, depends_on, start_time, duration, payload, rotation } => m()
                .put(0, *encoding_id)
                .put(1, *sequence_number)
                .opt(2, (!depends_on.is_empty()).then(|| array(depends_on.iter().map(|d| int(*d)))))
                .put(3, *start_time)
                .opt(4, *duration)
                .put(5, bytes(payload))
                .opt(6, *rotation)
                .build(),
            Self::StreamingCapabilitiesRequest { request_id } => m().put(0, *request_id).build(),
            Self::StreamingCapabilitiesResponse { request_id, capabilities } => {
                m().put(0, *request_id).put(1, caps_v(capabilities)).build()
            }
            Self::StreamingSessionStartRequest { request_id, session_id, offers, stats_interval_us } => m()
                .put(0, *request_id)
                .put(1, *session_id)
                .put(2, array(offers.iter().map(offer_v)))
                .put(3, *stats_interval_us)
                .build(),
            Self::StreamingSessionStartResponse { request_id, result, requests, stats_interval_us } => m()
                .put(0, *request_id)
                .put(1, *result)
                .put(2, array(requests.iter().map(req_v)))
                .put(3, *stats_interval_us)
                .build(),
            Self::StreamingSessionModifyRequest { request_id, session_id, requests } => m()
                .put(0, *request_id)
                .put(1, *session_id)
                .put(2, array(requests.iter().map(req_v)))
                .build(),
            Self::StreamingSessionModifyResponse { request_id, result } => {
                m().put(0, *request_id).put(1, *result).build()
            }
            Self::StreamingSessionTerminateRequest { request_id, session_id } => {
                m().put(0, *request_id).put(1, *session_id).build()
            }
            Self::StreamingSessionTerminateResponse { request_id } => m().put(0, *request_id).build(),
            Self::StreamingSessionTerminateEvent { session_id } => m().put(0, *session_id).build(),
            Self::SenderStatsEvent { session_id, system_time_us, video } => m()
                .put(0, *session_id)
                .put(1, *system_time_us)
                .opt(
                    3,
                    (!video.is_empty()).then(|| {
                        array(video.iter().map(|s| {
                            m().put(0, s.encoding_id)
                                .opt(1, s.cumulative_sent_duration_us)
                                .opt(2, s.cumulative_encode_delay_us)
                                .opt(3, s.cumulative_dropped_frames)
                                .build()
                        }))
                    }),
                )
                .build(),
            Self::ReceiverStatsEvent { session_id, system_time_us, video } => m()
                .put(0, *session_id)
                .put(1, *system_time_us)
                .opt(
                    3,
                    (!video.is_empty()).then(|| {
                        array(video.iter().map(|s| {
                            m().put(0, s.encoding_id)
                                .opt(1, s.cumulative_decoded_frames)
                                .opt(2, s.cumulative_lost_frames)
                                .opt(3, s.cumulative_buffer_delay_us)
                                .opt(4, s.cumulative_decode_delay_us)
                                .build()
                        }))
                    }),
                )
                .build(),
            Self::RemotePlaybackStartRequest { request_id, remote_playback_id, sources, headers, controls } => m()
                .put(0, *request_id)
                .put(1, *remote_playback_id)
                .opt(2, (!sources.is_empty()).then(|| array(sources.iter().map(source_v))))
                .opt(
                    4,
                    (!headers.is_empty())
                        .then(|| array(headers.iter().map(|(k, v)| array([text(k), text(v)])))),
                )
                .opt(5, controls.as_ref().map(controls_v))
                .build(),
            Self::RemotePlaybackStartResponse { request_id, state } => {
                m().put(0, *request_id).opt(1, state.as_ref().map(state_v)).build()
            }
            Self::RemotePlaybackModifyRequest { request_id, remote_playback_id, controls } => m()
                .put(0, *request_id)
                .put(1, *remote_playback_id)
                .put(2, controls_v(controls))
                .build(),
            Self::RemotePlaybackModifyResponse { request_id, result, state } => m()
                .put(0, *request_id)
                .put(1, *result)
                .opt(2, state.as_ref().map(state_v))
                .build(),
            Self::RemotePlaybackStateEvent { remote_playback_id, state } => {
                m().put(0, *remote_playback_id).put(1, state_v(state)).build()
            }
            Self::RemotePlaybackTerminationRequest { request_id, remote_playback_id, reason } => m()
                .put(0, *request_id)
                .put(1, *remote_playback_id)
                .put(2, *reason)
                .build(),
            Self::RemotePlaybackTerminationResponse { request_id, result } => {
                m().put(0, *request_id).put(1, *result).build()
            }
            Self::RemotePlaybackTerminationEvent { remote_playback_id, reason } => {
                m().put(0, *remote_playback_id).put(1, *reason).build()
            }
            Self::ClockSyncRequest { request_id, t0_us } => m().put(0, *request_id).put(1, *t0_us).build(),
            Self::ClockSyncResponse { request_id, t0_us, t1_us, t2_us } => m()
                .put(0, *request_id)
                .put(1, *t0_us)
                .put(2, *t1_us)
                .put(3, *t2_us)
                .build(),
            Self::BeamStartRequest {
                request_id,
                session_id,
                mode,
                media_epoch_us,
                display,
                window_title,
                input_offered,
            } => m()
                .put(0, *request_id)
                .put(1, *session_id)
                .put(2, *mode as u64)
                .put(3, *media_epoch_us)
                .opt(4, display.as_ref().map(display_v))
                .opt(5, window_title.as_deref())
                .put(6, *input_offered)
                .build(),
            Self::BeamStartResponse { request_id, result, display, input_wanted } => m()
                .put(0, *request_id)
                .put(1, *result)
                .opt(2, display.as_ref().map(display_v))
                .put(3, *input_wanted)
                .build(),
            Self::KeyframeRequest { session_id, encoding_id, last_decoded } => m()
                .put(0, *session_id)
                .put(1, *encoding_id)
                .opt(2, *last_decoded)
                .build(),
            Self::NetworkFeedback {
                session_id,
                encoding_id,
                highest_sequence,
                frames_received,
                frames_lost,
                bytes_received,
                interval_us,
                transit_delta_us,
                present_latency_us,
            } => m()
                .put(0, *session_id)
                .put(1, *encoding_id)
                .put(2, *highest_sequence)
                .put(3, *frames_received)
                .put(4, *frames_lost)
                .put(5, *bytes_received)
                .put(6, *interval_us)
                .put(7, *transit_delta_us)
                .opt(8, *present_latency_us)
                .build(),
            Self::BitrateLimitRequest { session_id, encoding_id, max_bitrate } => m()
                .put(0, *session_id)
                .put(1, *encoding_id)
                .put(2, *max_bitrate)
                .build(),
            Self::InputGrantEvent { session_id, granted } => m().put(0, *session_id).put(1, *granted).build(),
            Self::InputEvent { session_id, time_us, input } => {
                input_fields(m().put(0, *session_id).put(1, *time_us), input).build()
            }
            Self::PauseEvent { session_id, paused } => m().put(0, *session_id).put(1, *paused).build(),
            Self::EndEvent { session_id, reason, message } => m()
                .put(0, *session_id)
                .put(1, *reason)
                .opt(2, message.as_deref())
                .build(),
            Self::WindowEvent { session_id, width, height, title } => m()
                .put(0, *session_id)
                .put(1, *width)
                .put(2, *height)
                .opt(3, title.as_deref())
                .build(),
            Self::StageStateEvent { session_id, slide, slide_count } => m()
                .put(0, *session_id)
                .put(1, *slide)
                .opt(2, *slide_count)
                .build(),
            Self::VideoFragment(_) => unreachable!("fragments are binary; encode() writes them"),
        }
    }

    pub fn from_value(type_key: u64, v: &Value) -> Result<Self, Error> {
        use key::*;
        if type_key == AUDIO_FRAME {
            let a = as_array(v)?;
            if a.len() < 3 {
                return Err(Error::Schema("audio-frame"));
            }
            let duration = a.get(3).map(|o| Map::from(o)?.opt_uint(0)).transpose()?.flatten();
            return Ok(Self::AudioFrame {
                encoding_id: as_uint(&a[0])?,
                start_time: as_uint(&a[1])?,
                payload: crate::cbor::as_bytes(&a[2])?,
                duration,
            });
        }
        let m = Map::from(v)?;
        Ok(match type_key {
            AGENT_INFO_REQUEST => Self::AgentInfoRequest { request_id: m.uint(0)? },
            AGENT_INFO_RESPONSE => {
                Self::AgentInfoResponse { request_id: m.uint(0)?, info: agent_info_d(m.req(1)?)? }
            }
            AGENT_INFO_EVENT => Self::AgentInfoEvent { info: agent_info_d(m.req(0)?)? },
            VIDEO_FRAME => Self::VideoFrame {
                encoding_id: m.uint(0)?,
                sequence_number: m.uint(1)?,
                depends_on: m.opt_array(2)?.iter().map(crate::cbor::as_int).collect::<Result<_, _>>()?,
                start_time: m.uint(3)?,
                duration: m.opt_uint(4)?,
                payload: m.bytes(5)?,
                rotation: m.opt_uint(6)?,
            },
            STREAMING_CAPABILITIES_REQUEST => Self::StreamingCapabilitiesRequest { request_id: m.uint(0)? },
            STREAMING_CAPABILITIES_RESPONSE => Self::StreamingCapabilitiesResponse {
                request_id: m.uint(0)?,
                capabilities: caps_d(m.req(1)?)?,
            },
            STREAMING_SESSION_START_REQUEST => Self::StreamingSessionStartRequest {
                request_id: m.uint(0)?,
                session_id: m.uint(1)?,
                offers: m.array(2)?.iter().map(offer_d).collect::<Result<_, _>>()?,
                stats_interval_us: m.uint(3)?,
            },
            STREAMING_SESSION_START_RESPONSE => Self::StreamingSessionStartResponse {
                request_id: m.uint(0)?,
                result: m.uint(1)?,
                requests: m.opt_array(2)?.iter().map(req_d).collect::<Result<_, _>>()?,
                stats_interval_us: m.opt_uint(3)?.unwrap_or(0),
            },
            STREAMING_SESSION_MODIFY_REQUEST => Self::StreamingSessionModifyRequest {
                request_id: m.uint(0)?,
                session_id: m.uint(1)?,
                requests: m.array(2)?.iter().map(req_d).collect::<Result<_, _>>()?,
            },
            STREAMING_SESSION_MODIFY_RESPONSE => {
                Self::StreamingSessionModifyResponse { request_id: m.uint(0)?, result: m.uint(1)? }
            }
            STREAMING_SESSION_TERMINATE_REQUEST => {
                Self::StreamingSessionTerminateRequest { request_id: m.uint(0)?, session_id: m.uint(1)? }
            }
            STREAMING_SESSION_TERMINATE_RESPONSE => {
                Self::StreamingSessionTerminateResponse { request_id: m.uint(0)? }
            }
            STREAMING_SESSION_TERMINATE_EVENT => Self::StreamingSessionTerminateEvent { session_id: m.uint(0)? },
            STREAMING_SESSION_SENDER_STATS_EVENT => Self::SenderStatsEvent {
                session_id: m.uint(0)?,
                system_time_us: m.uint(1)?,
                video: m
                    .opt_array(3)?
                    .iter()
                    .map(|s| {
                        let s = Map::from(s)?;
                        Ok(SenderStatsVideo {
                            encoding_id: s.uint(0)?,
                            cumulative_sent_duration_us: s.opt_uint(1)?,
                            cumulative_encode_delay_us: s.opt_uint(2)?,
                            cumulative_dropped_frames: s.opt_uint(3)?,
                        })
                    })
                    .collect::<Result<_, Error>>()?,
            },
            STREAMING_SESSION_RECEIVER_STATS_EVENT => Self::ReceiverStatsEvent {
                session_id: m.uint(0)?,
                system_time_us: m.uint(1)?,
                video: m
                    .opt_array(3)?
                    .iter()
                    .map(|s| {
                        let s = Map::from(s)?;
                        Ok(ReceiverStatsVideo {
                            encoding_id: s.uint(0)?,
                            cumulative_decoded_frames: s.opt_uint(1)?,
                            cumulative_lost_frames: s.opt_uint(2)?,
                            cumulative_buffer_delay_us: s.opt_uint(3)?,
                            cumulative_decode_delay_us: s.opt_uint(4)?,
                        })
                    })
                    .collect::<Result<_, Error>>()?,
            },
            REMOTE_PLAYBACK_START_REQUEST => Self::RemotePlaybackStartRequest {
                request_id: m.uint(0)?,
                remote_playback_id: m.uint(1)?,
                sources: m.opt_array(2)?.iter().map(source_d).collect::<Result<_, _>>()?,
                headers: m
                    .opt_array(4)?
                    .iter()
                    .map(|h| match as_array(h)? {
                        [k, v] => Ok((crate::cbor::as_text(k)?, crate::cbor::as_text(v)?)),
                        _ => Err(Error::Schema("http-header")),
                    })
                    .collect::<Result<_, _>>()?,
                controls: m.get(5).map(controls_d).transpose()?,
            },
            REMOTE_PLAYBACK_START_RESPONSE => Self::RemotePlaybackStartResponse {
                request_id: m.uint(0)?,
                state: m.get(1).map(state_d).transpose()?,
            },
            REMOTE_PLAYBACK_MODIFY_REQUEST => Self::RemotePlaybackModifyRequest {
                request_id: m.uint(0)?,
                remote_playback_id: m.uint(1)?,
                controls: controls_d(m.req(2)?)?,
            },
            REMOTE_PLAYBACK_MODIFY_RESPONSE => Self::RemotePlaybackModifyResponse {
                request_id: m.uint(0)?,
                result: m.uint(1)?,
                state: m.get(2).map(state_d).transpose()?,
            },
            REMOTE_PLAYBACK_STATE_EVENT => Self::RemotePlaybackStateEvent {
                remote_playback_id: m.uint(0)?,
                state: state_d(m.req(1)?)?,
            },
            REMOTE_PLAYBACK_TERMINATION_REQUEST => Self::RemotePlaybackTerminationRequest {
                request_id: m.uint(0)?,
                remote_playback_id: m.uint(1)?,
                reason: m.uint(2)?,
            },
            REMOTE_PLAYBACK_TERMINATION_RESPONSE => {
                Self::RemotePlaybackTerminationResponse { request_id: m.uint(0)?, result: m.uint(1)? }
            }
            REMOTE_PLAYBACK_TERMINATION_EVENT => {
                Self::RemotePlaybackTerminationEvent { remote_playback_id: m.uint(0)?, reason: m.uint(1)? }
            }
            CLOCK_SYNC_REQUEST => Self::ClockSyncRequest { request_id: m.uint(0)?, t0_us: m.uint(1)? },
            CLOCK_SYNC_RESPONSE => Self::ClockSyncResponse {
                request_id: m.uint(0)?,
                t0_us: m.uint(1)?,
                t1_us: m.uint(2)?,
                t2_us: m.uint(3)?,
            },
            BEAM_START_REQUEST => Self::BeamStartRequest {
                request_id: m.uint(0)?,
                session_id: m.uint(1)?,
                mode: Mode::from_u64(m.uint(2)?)?,
                media_epoch_us: m.uint(3)?,
                display: m.get(4).map(display_d).transpose()?,
                window_title: m.opt_text(5)?,
                input_offered: m.opt_uint(6)?.unwrap_or(0),
            },
            BEAM_START_RESPONSE => Self::BeamStartResponse {
                request_id: m.uint(0)?,
                result: m.uint(1)?,
                display: m.get(2).map(display_d).transpose()?,
                input_wanted: m.opt_uint(3)?.unwrap_or(0),
            },
            KEYFRAME_REQUEST => Self::KeyframeRequest {
                session_id: m.uint(0)?,
                encoding_id: m.uint(1)?,
                last_decoded: m.opt_uint(2)?,
            },
            NETWORK_FEEDBACK => Self::NetworkFeedback {
                session_id: m.uint(0)?,
                encoding_id: m.uint(1)?,
                highest_sequence: m.uint(2)?,
                frames_received: m.uint(3)?,
                frames_lost: m.uint(4)?,
                bytes_received: m.uint(5)?,
                interval_us: m.uint(6)?,
                transit_delta_us: m.int(7)?,
                present_latency_us: m.opt_uint(8)?,
            },
            BITRATE_LIMIT_REQUEST => Self::BitrateLimitRequest {
                session_id: m.uint(0)?,
                encoding_id: m.uint(1)?,
                max_bitrate: m.uint(2)?,
            },
            INPUT_GRANT_EVENT => Self::InputGrantEvent { session_id: m.uint(0)?, granted: m.uint(1)? },
            INPUT_EVENT => Self::InputEvent { session_id: m.uint(0)?, time_us: m.uint(1)?, input: input_d(&m)? },
            PAUSE_EVENT => Self::PauseEvent {
                session_id: m.uint(0)?,
                paused: m.opt_bool(1)?.ok_or(Error::Missing(1))?,
            },
            END_EVENT => Self::EndEvent { session_id: m.uint(0)?, reason: m.uint(1)?, message: m.opt_text(2)? },
            WINDOW_EVENT => Self::WindowEvent {
                session_id: m.uint(0)?,
                width: m.uint(1)?,
                height: m.uint(2)?,
                title: m.opt_text(3)?,
            },
            STAGE_STATE_EVENT => Self::StageStateEvent {
                session_id: m.uint(0)?,
                slide: m.uint(1)?,
                slide_count: m.opt_uint(2)?,
            },
            other => return Err(Error::UnknownType(other)),
        })
    }

    /// Messages that may travel as QUIC datagrams (loss-tolerant, latest wins).
    pub fn datagram_ok(&self) -> bool {
        matches!(
            self,
            Self::AudioFrame { .. }
                | Self::NetworkFeedback { .. }
                | Self::InputEvent { input: Input::PointerMotion { .. }, .. }
                | Self::InputEvent { input: Input::Touch { phase: 1, .. }, .. }
                | Self::VideoFragment(_)
        )
    }
}
