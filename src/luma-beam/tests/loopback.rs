//! Sender to receiver over loopback QUIC with real encode and decode.
//! Frame marks prove every decoded picture is the frame that was sent.

use std::time::Duration;

use beam_media::codecs::{self, Codec};
use beam_media::video_recv::Sink;
use beam_proto::{input_class, Input, Mode};
use beam_transport::quic;
use luma_beam::session::receiver::{self, ReceiverOptions};
use luma_beam::session::sender::{self, Carriage, InputSink, SenderOptions, SourceSpec};

fn sender_opts(codec: Codec, seconds: f64, input: bool) -> SenderOptions {
    sender_opts_with(codec, seconds, input, Carriage::Streams)
}

fn sender_opts_with(codec: Codec, seconds: f64, input: bool, carriage: Carriage) -> SenderOptions {
    SenderOptions {
        name: "test-sender".into(),
        mode: Mode::Mirror,
        source: SourceSpec::Test { marks: true },
        codecs: vec![codec],
        encoder: None,
        allow_hw: false,
        allow_sw: true,
        width: 1280,
        height: 720,
        fps: 30,
        bitrate: 4_000_000,
        min_bitrate: 1_000_000,
        max_bitrate: 8_000_000,
        adaptive: true,
        audio: None,
        duration: Some(Duration::from_secs_f64(seconds)),
        carriage,
        max_inflight: 6,
        deadline: Duration::from_millis(250),
        input_control: None,
        input_offered: if input { input_class::POINTER | input_class::KEYBOARD } else { 0 },
        hooks: Default::default(),
        verbose: false,
    }
}

fn receiver_opts(codec: Codec, input: bool) -> ReceiverOptions {
    ReceiverOptions {
        name: "test-receiver".into(),
        sink: Sink::Fake,
        read_marks: true,
        decoder: None,
        allow_hw: false,
        allow_sw: true,
        codecs: vec![codec],
        audio_sink: Some("none".into()),
        native: None,
        input_wanted: input_class::POINTER | input_class::KEYBOARD,
        synthetic_input: input,
        media: false,
        media_files: false,
        hooks: Default::default(),
        verbose: false,
        warmup: Duration::from_millis(500),
    }
}

struct Count(std::sync::Arc<std::sync::atomic::AtomicU64>);
impl InputSink for Count {
    fn input(&mut self, _: &Input) {
        self.0.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    }
}

/// A software pair that this machine can run, or None (test skipped).
fn software_pair() -> Option<Codec> {
    beam_media::init().ok()?;
    [Codec::H264, Codec::H265]
        .into_iter()
        .find(|c| !codecs::encoders(*c, false, true).is_empty() && !codecs::decoders(*c, false, true).is_empty())
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn mirror_over_loopback_quic() {
    mirror(Carriage::Streams).await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn mirror_over_loopback_datagrams() {
    mirror(Carriage::Datagrams).await;
}

async fn mirror(carriage: Carriage) {
    let Some(codec) = software_pair() else {
        eprintln!("skipped: no software encoder and decoder pair");
        return;
    };
    let server = quic::Server::bind("127.0.0.1:0".parse().unwrap(), beam_proto::ALPN).unwrap();
    let addr = server.local_addr();
    let fp = server.fingerprint();
    let rx = tokio::spawn(async move {
        let conn = server.accept().await.unwrap();
        receiver::run(conn, receiver_opts(codec, true)).await
    });
    let conn = quic::connect(addr, beam_proto::ALPN, Some(fp)).await.unwrap();
    let inputs = std::sync::Arc::new(std::sync::atomic::AtomicU64::new(0));
    let s = sender::run(conn, sender_opts_with(codec, 4.0, true, carriage), Some(Box::new(Count(inputs.clone())))).await.unwrap();
    let r = rx.await.unwrap().unwrap();
    eprintln!("{}", r.summary("test", 0.0));

    assert!(s.frames_sent >= 90, "sent {}", s.frames_sent);
    assert!(r.frames_decoded as f64 >= s.frames_sent as f64 * 0.95, "decoded {} of {}", r.frames_decoded, s.frames_sent);
    assert_eq!(r.frames_lost, 0);
    assert_eq!(r.marks.invalid, 0, "every decoded picture carries a valid mark");
    assert_eq!(r.marks.repeated, 0);
    assert!(r.marks.valid >= 90);
    let p95 = r.mark_latency.pct(95.0).expect("latency measured");
    assert!(p95 < 150.0, "p95 latency {p95} ms on loopback");
    assert!(inputs.load(std::sync::atomic::Ordering::Relaxed) > 10, "input back-channel delivered events");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn receiver_refuses_codec_it_cannot_decode() {
    let Some(codec) = software_pair() else {
        eprintln!("skipped: no software encoder and decoder pair");
        return;
    };
    let other = if codec == Codec::H264 { Codec::H265 } else { Codec::H264 };
    let server = quic::Server::bind("127.0.0.1:0".parse().unwrap(), beam_proto::ALPN).unwrap();
    let addr = server.local_addr();
    let rx = tokio::spawn(async move {
        let conn = server.accept().await.unwrap();
        receiver::run(conn, receiver_opts(other, false)).await
    });
    let conn = quic::connect(addr, beam_proto::ALPN, None).await.unwrap();
    let err = sender::run(conn, sender_opts(codec, 1.0, false), None).await.unwrap_err();
    assert!(err.to_string().contains("no codec"), "{err}");
    let _ = rx.await;
}

/// The same session over the engine socket luma-nearbyd hands the engine
/// (SOCK_SEQPACKET channels, protocol.md §2.1), with the datagram carriage;
/// the sender withdraws input half-way.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn mirror_over_engine_socket_and_input_revoke() {
    use luma_beam::seqpacket::{pair, SeqpacketConnection};
    let Some(codec) = software_pair() else {
        eprintln!("skipped: no software encoder and decoder pair");
        return;
    };
    let (a, b) = pair().unwrap();
    let recv_conn = SeqpacketConnection::new(b, 1200).unwrap();
    let rx = tokio::spawn(async move { receiver::run(recv_conn, receiver_opts(codec, true)).await });
    let send_conn = SeqpacketConnection::new(a, 1200).unwrap();
    let inputs = std::sync::Arc::new(std::sync::atomic::AtomicU64::new(0));
    let (allow, allowed) = tokio::sync::watch::channel(input_class::POINTER | input_class::KEYBOARD);
    let mut opts = sender_opts_with(codec, 4.0, true, Carriage::Datagrams);
    opts.input_control = Some(allowed);
    let counter = inputs.clone();
    let revoke = tokio::spawn(async move {
        tokio::time::sleep(Duration::from_millis(2000)).await;
        let _ = allow.send(0);
        tokio::time::sleep(Duration::from_millis(300)).await;
        let at = counter.load(std::sync::atomic::Ordering::Relaxed);
        (allow, at)
    });
    let s = sender::run(send_conn, opts, Some(Box::new(Count(inputs.clone())))).await.unwrap();
    let r = rx.await.unwrap().unwrap();
    let (_allow, at_revoke) = revoke.await.unwrap();
    eprintln!("{}", r.summary("engine-socket", 0.0));
    assert!(s.frames_sent >= 90, "sent {}", s.frames_sent);
    assert!(r.frames_decoded as f64 >= s.frames_sent as f64 * 0.9, "decoded {} of {}", r.frames_decoded, s.frames_sent);
    assert_eq!(r.marks.invalid, 0);
    assert!(at_revoke > 10, "input arrived before the revoke ({at_revoke})");
    let after = inputs.load(std::sync::atomic::Ordering::Relaxed) - at_revoke;
    assert_eq!(after, 0, "no input is injected after the grant is withdrawn");
}

/// Window mode through the sender session: the window is composed on the
/// wallpaper at the sender (crates/beam-media/tests/window_compose.rs checks
/// the picture); here every composed frame reaches the receiver with its mark.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn window_mode_over_loopback_quic() {
    let Some(codec) = software_pair() else {
        eprintln!("skipped: no software encoder and decoder pair");
        return;
    };
    if !beam_media::compose::available() {
        assert!(std::env::var_os("LUMA_BEAM_REQUIRE_GL").is_none(), "LUMA_BEAM_REQUIRE_GL is set but GL compositing is missing");
        eprintln!("skipped: no GL compositor");
        return;
    }
    let server = quic::Server::bind("127.0.0.1:0".parse().unwrap(), beam_proto::ALPN).unwrap();
    let addr = server.local_addr();
    let fp = server.fingerprint();
    let rx = tokio::spawn(async move {
        let conn = server.accept().await.unwrap();
        receiver::run(conn, receiver_opts(codec, false)).await
    });
    let conn = quic::connect(addr, beam_proto::ALPN, Some(fp)).await.unwrap();
    let mut opts = sender_opts(codec, 3.0, false);
    opts.mode = Mode::Window;
    let s = sender::run(conn, opts, None).await.unwrap();
    let r = rx.await.unwrap().unwrap();
    eprintln!("{}", r.summary("window", 0.0));
    assert!(s.frames_sent >= 60, "sent {}", s.frames_sent);
    assert!(r.frames_decoded as f64 >= s.frames_sent as f64 * 0.9, "decoded {} of {}", r.frames_decoded, s.frames_sent);
    assert_eq!(r.marks.invalid, 0);
    assert!(r.marks.valid >= 60);
}
