//! Media mode over loopback QUIC: the receiver plays a URL with playbin and
//! the sender drives it as a remote.

use std::time::Duration;

use beam_media::video_recv::Sink;
use beam_proto::{PlaybackControls, PlaybackSource};
use beam_transport::quic;
use luma_beam::session::media::{self, MediaCommand};
use luma_beam::session::receiver::{self, ReceiverOptions};

fn receiver_opts(media: bool) -> ReceiverOptions {
    ReceiverOptions {
        name: "test-receiver".into(),
        sink: Sink::Fake,
        read_marks: false,
        decoder: None,
        allow_hw: false,
        allow_sw: true,
        codecs: vec![],
        audio_sink: Some("none".into()),
        native: None,
        input_wanted: 0,
        synthetic_input: false,
        media,
        media_files: true,
        hooks: Default::default(),
        verbose: false,
        warmup: Duration::from_millis(0),
    }
}

/// A 4 s 8 kHz mono WAV of silence.
fn wav(path: &std::path::Path) {
    let samples = 8000 * 4;
    let data = samples * 2;
    let mut b = Vec::new();
    b.extend_from_slice(b"RIFF");
    b.extend_from_slice(&(36 + data as u32).to_le_bytes());
    b.extend_from_slice(b"WAVEfmt ");
    b.extend_from_slice(&16u32.to_le_bytes());
    b.extend_from_slice(&1u16.to_le_bytes());
    b.extend_from_slice(&1u16.to_le_bytes());
    b.extend_from_slice(&8000u32.to_le_bytes());
    b.extend_from_slice(&16000u32.to_le_bytes());
    b.extend_from_slice(&2u16.to_le_bytes());
    b.extend_from_slice(&16u16.to_le_bytes());
    b.extend_from_slice(b"data");
    b.extend_from_slice(&(data as u32).to_le_bytes());
    b.resize(b.len() + data, 0);
    std::fs::write(path, b).unwrap();
}

fn can_play() -> bool {
    beam_media::init().unwrap();
    ["wavparse", "fakesink", "fakevideosink"].iter().all(|f| beam_media::has_element(f))
        && (beam_media::has_element("playbin3") || beam_media::has_element("playbin"))
}

async fn pair(media: bool) -> (std::net::SocketAddr, tokio::task::JoinHandle<anyhow::Result<luma_beam::session::stats::ReceiverReport>>) {
    let server = quic::Server::bind("127.0.0.1:0".parse().unwrap(), beam_proto::ALPN).unwrap();
    let addr = server.local_addr();
    let rx = tokio::spawn(async move {
        let conn = server.accept().await?;
        receiver::run(conn, receiver_opts(media)).await
    });
    (addr, rx)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn media_mode_plays_and_obeys_the_remote() {
    if !can_play() {
        eprintln!("skipped: playbin or wavparse missing");
        return;
    }
    let dir = std::env::temp_dir().join(format!("beam-media-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("tone.wav");
    wav(&file);
    let (addr, rx) = pair(true).await;
    let conn = quic::connect(addr, beam_proto::ALPN, None).await.unwrap();
    let (tx, crx) = tokio::sync::mpsc::unbounded_channel();
    let (stx, mut srx) = tokio::sync::mpsc::unbounded_channel();
    let source = PlaybackSource { url: format!("file://{}", file.display()), mime: "audio/wav".into() };
    let sender = tokio::spawn(media::run_sender(conn, source, Some(PlaybackControls { paused: Some(false), ..Default::default() }), crx, Some(stx)));

    // Wait until it plays, then pause, seek, set volume, play, stop.
    let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
    loop {
        let st = tokio::time::timeout_at(deadline, srx.recv()).await.expect("playing state").unwrap();
        if st.paused == Some(false) && st.position.unwrap_or(0.0) > 0.2 {
            break;
        }
    }
    tx.send(MediaCommand::Pause).unwrap();
    tx.send(MediaCommand::Seek(2.5)).unwrap();
    tx.send(MediaCommand::Volume(0.25)).unwrap();
    tx.send(MediaCommand::Mute(true)).unwrap();
    let mut saw = None;
    let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
    while let Ok(Some(st)) = tokio::time::timeout_at(deadline, srx.recv()).await {
        if st.paused == Some(true) && st.muted == Some(true) && st.volume.is_some_and(|v| (v - 0.25).abs() < 1e-6) && st.position.is_some_and(|p| p >= 2.4) {
            saw = Some(st);
            break;
        }
    }
    let st = saw.expect("paused at 2.5 s, volume 0.25, muted");
    assert!(st.duration.is_some_and(|d| (d - 4.0).abs() < 0.1), "duration {:?}", st.duration);
    tx.send(MediaCommand::Play).unwrap();
    tx.send(MediaCommand::Stop).unwrap();
    let r = sender.await.unwrap().unwrap();
    assert_eq!(r.end_reason, Some(media::reason::CONTROLLER_TERMINATED));
    assert!(r.states >= 3);
    let _ = rx.await;
    let _ = std::fs::remove_dir_all(&dir);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn media_mode_refuses_loopback_urls_and_when_off() {
    beam_media::init().unwrap();
    for (media, url) in [(true, "http://127.0.0.1:8080/x.mp4"), (true, "ftp://example.org/x.mp4"), (false, "https://example.org/x.mp4")] {
        let (addr, rx) = pair(media).await;
        let conn = quic::connect(addr, beam_proto::ALPN, None).await.unwrap();
        let (_tx, crx) = tokio::sync::mpsc::unbounded_channel();
        let source = PlaybackSource { url: url.into(), mime: String::new() };
        let r = media::run_sender(conn, source, None, crx, None).await;
        assert!(r.is_err(), "{url} must be refused");
        let _ = rx.await;
    }
}

#[test]
fn url_policy() {
    use media::check_url;
    assert!(check_url("https://example.org/a.mp4", false).is_ok());
    assert!(check_url("http://192.168.1.20:8000/movie.mkv", false).is_ok());
    assert!(check_url("http://user:pw@[fe80::1]:80/x", false).is_ok());
    assert!(check_url("rtsp://cam.local/stream", false).is_ok());
    assert!(check_url("http://localhost/x", false).is_err());
    assert!(check_url("http://LOCALHOST:631/", false).is_err());
    assert!(check_url("http://127.0.0.53/", false).is_err());
    assert!(check_url("http://[::1]:8080/", false).is_err());
    assert!(check_url("http://0.0.0.0/", false).is_err());
    assert!(check_url("file:///home/x", false).is_err());
    assert!(check_url("file:///tmp/x.wav", true).is_ok());
    assert!(check_url("javascript:alert(1)", false).is_err());
    assert!(check_url("http:///nohost", false).is_err());
}

#[test]
fn media_commands_parse() {
    assert_eq!(MediaCommand::parse("seek 12.5"), Some(MediaCommand::Seek(12.5)));
    assert_eq!(MediaCommand::parse(" pause \n"), Some(MediaCommand::Pause));
    assert_eq!(MediaCommand::parse("volume x"), None);
    assert_eq!(MediaCommand::parse("unmute"), Some(MediaCommand::Mute(false)));
}
