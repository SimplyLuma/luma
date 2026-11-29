use super::*;

fn samples() -> Vec<Message> {
    let info = AgentInfo {
        display_name: "Living room".into(),
        model_name: "Raspberry Pi 5".into(),
        capabilities: vec![capability::RECEIVE_STREAMING, capability::LUMA_BEAM_1],
        state_token: "a1b2".into(),
        locales: vec!["en-US".into()],
    };
    let display = DisplayParams { width: 1920, height: 1080, refresh_mhz: 60000, scale_percent: 100 };
    vec![
        Message::AgentInfoRequest { request_id: 1 },
        Message::AgentInfoResponse { request_id: 1, info: info.clone() },
        Message::AgentInfoEvent { info },
        Message::AudioFrame { encoding_id: 2, start_time: 960, payload: vec![1, 2, 3], duration: Some(960) },
        Message::AudioFrame { encoding_id: 2, start_time: 0, payload: vec![], duration: None },
        Message::VideoFrame {
            encoding_id: 1,
            sequence_number: 42,
            depends_on: vec![41],
            start_time: 3000,
            duration: Some(1500),
            payload: vec![0, 0, 0, 1, 0x65],
            rotation: None,
        },
        Message::StreamingCapabilitiesRequest { request_id: 2 },
        Message::StreamingCapabilitiesResponse {
            request_id: 2,
            capabilities: StreamingCapabilities {
                audio: vec![ReceiveAudioCapability { codec: "opus".into(), max_channels: Some(2), min_bit_rate: None }],
                video: vec![ReceiveVideoCapability {
                    codec: "hvc1.1.6.L120.B0".into(),
                    max_resolution: Some(Resolution { width: 3840, height: 2160 }),
                    max_fps: Some(Ratio { num: 60, den: 1 }),
                    max_pixels_per_second: Some(3840 * 2160 * 60),
                    min_bit_rate: None,
                    native_resolutions: vec![Resolution { width: 1920, height: 1080 }],
                    supports_scaling: Some(true),
                }],
            },
        },
        Message::StreamingSessionStartRequest {
            request_id: 3,
            session_id: 7,
            offers: vec![MediaStreamOffer {
                media_stream_id: 1,
                display_name: Some("screen".into()),
                audio: vec![EncodingOffer { encoding_id: 2, codec_name: "opus".into(), time_scale: 48000, default_duration: Some(960) }],
                video: vec![EncodingOffer { encoding_id: 1, codec_name: "avc1.42E02A".into(), time_scale: 90000, default_duration: None }],
            }],
            stats_interval_us: 1_000_000,
        },
        Message::StreamingSessionStartResponse {
            request_id: 3,
            result: result::SUCCESS,
            requests: vec![MediaStreamRequest {
                media_stream_id: 1,
                audio: Some(2),
                video: Some(VideoEncodingRequest {
                    encoding_id: 1,
                    target_resolution: Some(Resolution { width: 1920, height: 1080 }),
                    max_fps: Some(Ratio { num: 60, den: 1 }),
                }),
            }],
            stats_interval_us: 1_000_000,
        },
        Message::StreamingSessionModifyRequest { request_id: 4, session_id: 7, requests: vec![] },
        Message::StreamingSessionModifyResponse { request_id: 4, result: 1 },
        Message::StreamingSessionTerminateRequest { request_id: 5, session_id: 7 },
        Message::StreamingSessionTerminateResponse { request_id: 5 },
        Message::StreamingSessionTerminateEvent { session_id: 7 },
        Message::SenderStatsEvent {
            session_id: 7,
            system_time_us: 99,
            video: vec![SenderStatsVideo {
                encoding_id: 1,
                cumulative_sent_duration_us: Some(1),
                cumulative_encode_delay_us: Some(2),
                cumulative_dropped_frames: Some(3),
            }],
        },
        Message::ReceiverStatsEvent {
            session_id: 7,
            system_time_us: 99,
            video: vec![ReceiverStatsVideo {
                encoding_id: 1,
                cumulative_decoded_frames: Some(10),
                cumulative_lost_frames: Some(0),
                cumulative_buffer_delay_us: None,
                cumulative_decode_delay_us: Some(4000),
            }],
        },
        Message::RemotePlaybackStartRequest {
            request_id: 6,
            remote_playback_id: 1,
            sources: vec![PlaybackSource { url: "https://example.org/a.mp4".into(), mime: "video/mp4".into() }],
            headers: vec![("Referer".into(), "https://example.org/".into())],
            controls: Some(PlaybackControls { paused: Some(false), seek: Some(12.5), ..Default::default() }),
        },
        Message::RemotePlaybackStartResponse {
            request_id: 6,
            state: Some(PlaybackState { position: Some(12.5), paused: Some(false), ..Default::default() }),
        },
        Message::RemotePlaybackModifyRequest {
            request_id: 7,
            remote_playback_id: 1,
            controls: PlaybackControls { volume: Some(0.5), muted: Some(true), ..Default::default() },
        },
        Message::RemotePlaybackModifyResponse { request_id: 7, result: 1, state: None },
        Message::RemotePlaybackStateEvent {
            remote_playback_id: 1,
            state: PlaybackState { duration: Some(60.0), ended: Some(true), ..Default::default() },
        },
        Message::RemotePlaybackTerminationRequest { request_id: 8, remote_playback_id: 1, reason: 11 },
        Message::RemotePlaybackTerminationResponse { request_id: 8, result: 1 },
        Message::RemotePlaybackTerminationEvent { remote_playback_id: 1, reason: 2 },
        Message::ClockSyncRequest { request_id: 9, t0_us: 1000 },
        Message::ClockSyncResponse { request_id: 9, t0_us: 1000, t1_us: 5000, t2_us: 5010 },
        Message::BeamStartRequest {
            request_id: 10,
            session_id: 7,
            mode: Mode::Extend,
            media_epoch_us: 123_456,
            display: Some(display),
            window_title: None,
            input_offered: input_class::POINTER | input_class::KEYBOARD,
        },
        Message::BeamStartResponse { request_id: 10, result: 1, display: Some(display), input_wanted: input_class::POINTER },
        Message::KeyframeRequest { session_id: 7, encoding_id: 1, last_decoded: Some(40) },
        Message::NetworkFeedback {
            session_id: 7,
            encoding_id: 1,
            highest_sequence: 42,
            frames_received: 15,
            frames_lost: 1,
            bytes_received: 400_000,
            interval_us: 250_000,
            transit_delta_us: -350,
            present_latency_us: Some(41_000),
        },
        Message::BitrateLimitRequest { session_id: 7, encoding_id: 1, max_bitrate: 8_000_000 },
        Message::InputGrantEvent { session_id: 7, granted: input_class::POINTER },
        Message::InputEvent { session_id: 7, time_us: 1, input: Input::PointerMotion { x: 32768, y: 100 } },
        Message::InputEvent { session_id: 7, time_us: 2, input: Input::PointerButton { button: 0x110, pressed: true } },
        Message::InputEvent { session_id: 7, time_us: 3, input: Input::Scroll { dx: 0.0, dy: -1.0, discrete: true } },
        Message::InputEvent { session_id: 7, time_us: 4, input: Input::Key { keycode: 30, pressed: false } },
        Message::InputEvent { session_id: 7, time_us: 5, input: Input::Touch { id: 0, phase: 1, x: 5, y: 6 } },
        Message::InputEvent { session_id: 7, time_us: 6, input: Input::RemoteKey { key: remote_key::NEXT, pressed: true } },
        Message::InputEvent { session_id: 7, time_us: 7, input: Input::Text { text: "héllo".into() } },
        Message::PauseEvent { session_id: 7, paused: true },
        Message::EndEvent { session_id: 7, reason: end_reason::WINDOW_CLOSED, message: None },
        Message::WindowEvent { session_id: 7, width: 800, height: 600, title: Some("Notes".into()) },
        Message::StageStateEvent { session_id: 7, slide: 3, slide_count: Some(20) },
    ]
}

#[test]
fn every_message_round_trips() {
    for msg in samples() {
        let wire = encode(&msg);
        let back = decode(&wire).unwrap_or_else(|e| panic!("{msg:?}: {e}"));
        assert_eq!(back, msg);
    }
}

#[test]
fn stream_decoder_handles_any_split() {
    let all: Vec<u8> = samples().iter().flat_map(encode).collect();
    for chunk in [1, 2, 3, 7, 64, 4096] {
        let mut d = StreamDecoder::new();
        let mut got = Vec::new();
        for part in all.chunks(chunk) {
            d.push(part);
            while let Some(m) = d.next().unwrap() {
                got.push(m);
            }
        }
        assert_eq!(got, samples(), "chunk size {chunk}");
        assert_eq!(d.buffered(), 0);
    }
}

#[test]
fn osp_wire_bytes_are_fixed() {
    // agent-info-request {0: 1}: type key 10, then CBOR map(1) {0: 1}.
    assert_eq!(encode(&Message::AgentInfoRequest { request_id: 1 }), [0x0a, 0xa1, 0x00, 0x01]);
    // Luma keys take two varint bytes: 14110 = 0x371e -> 0x771e.
    let w = encode(&Message::ClockSyncRequest { request_id: 0, t0_us: 0 });
    assert_eq!(&w[..2], &[0x77, 0x1e]);
}

#[test]
fn unknown_type_and_garbage_are_errors() {
    let mut w = Vec::new();
    varint::write(9999, &mut w);
    w.extend_from_slice(&[0xa0]);
    assert!(matches!(decode(&w), Err(Error::UnknownType(9999))));
    assert!(decode(&[0x0a, 0xff]).is_err());
    let mut d = StreamDecoder::new();
    d.push(&[0x0a, 0xbf]); // indefinite map: rejected
    assert!(d.next().is_err());
}

#[test]
fn unknown_map_keys_are_ignored() {
    // A future field (key 99) must not break an older decoder.
    let v = cbor::MapBuilder::new().put(0, 5u64).put(99, "x").build();
    let mut w = Vec::new();
    varint::write(key::AGENT_INFO_REQUEST, &mut w);
    ciborium::into_writer(&v, &mut w).unwrap();
    assert_eq!(decode(&w).unwrap(), Message::AgentInfoRequest { request_id: 5 });
}

#[test]
fn datagram_eligibility() {
    assert!(Message::AudioFrame { encoding_id: 1, start_time: 0, payload: vec![], duration: None }.datagram_ok());
    assert!(!Message::KeyframeRequest { session_id: 1, encoding_id: 1, last_decoded: None }.datagram_ok());
}

#[test]
fn fragments_split_and_round_trip() {
    let au: Vec<u8> = (0..5000u32).map(|i| i as u8).collect();
    let frags = Fragment::split(7, 900, false, 1, &au, 1200);
    assert_eq!(frags.len(), 5000usize.div_ceil(1200 - FRAGMENT_HEADER - 2));
    let mut joined = Vec::new();
    for f in &frags {
        let wire = encode(&Message::VideoFragment(f.clone()));
        assert!(wire.len() <= 1200);
        match decode(&wire).unwrap() {
            Message::VideoFragment(g) => {
                assert_eq!(&g, f);
                joined.extend_from_slice(&g.payload);
            }
            other => panic!("{other:?}"),
        }
    }
    assert_eq!(joined, au);
    assert!(Fragment::read(&[0; 10]).is_err());
}

#[test]
fn fragment_test_vector() {
    let f = Fragment { sequence_number: 7, start_time: 900, index: 0, count: 5, keyframe: false, encoding_id: 1, payload: vec![0xaa] };
    assert_eq!(
        encode(&Message::VideoFragment(f)),
        [0x77, 0x2b, 0, 0, 0, 0, 0, 0, 0, 7, 0, 0, 0, 0, 0, 0, 0x03, 0x84, 0, 0, 0, 5, 0, 1, 0xaa]
    );
}
