//! luma-beam-engine end to end: two engine processes driven over peer-to-peer
//! D-Bus on fd 3 like luma-nearbyd drives them, their fd 4 SEQPACKET sockets
//! joined by a relay that also injects luma-nearbyd's 0x80 path statistics.

use std::collections::HashMap;
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::process::CommandExt;
use std::process::{Child, Command};
use std::time::{Duration, Instant};

use beam_media::codecs::{self, Codec};
use futures_lite::StreamExt;
use luma_beam::seqpacket;
use zbus::zvariant::Value;

const PATH: &str = "/org/projectluma/Beam1/Engine";
const IFACE: &str = "org.projectluma.Beam1.Engine";

fn software_codec() -> Option<Codec> {
    beam_media::init().ok()?;
    [Codec::H264, Codec::H265]
        .into_iter()
        .find(|c| !codecs::encoders(*c, false, true).is_empty() && !codecs::decoders(*c, false, true).is_empty())
}

macro_rules! call {
    ($e:expr, $method:expr, $body:expr) => {
        $e.conn.call_method(None::<&str>, PATH, Some(IFACE), $method, $body).await.map(|_| ())
    };
}

struct Engine {
    child: Child,
    conn: zbus::Connection,
    signals: tokio::sync::mpsc::UnboundedReceiver<(String, zbus::Message)>,
}

/// Start an engine with fd 3 = our D-Bus peer and fd 4 = `transport`.
async fn spawn(transport: OwnedFd) -> Engine {
    let (ours, theirs) = std::os::unix::net::UnixStream::pair().unwrap();
    let theirs: OwnedFd = theirs.into();
    let (a, b) = (theirs.as_raw_fd(), transport.as_raw_fd());
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_luma-beam-engine"));
    cmd.env("RUST_LOG", "luma_beam=info,warn");
    // SAFETY: only async-signal-safe dup2 calls between fork and exec.
    unsafe {
        cmd.pre_exec(move || {
            // Through fds above 4 first, so neither target clobbers a source.
            if libc::dup2(a, 10) < 0 || libc::dup2(b, 11) < 0 || libc::dup2(10, 3) < 0 || libc::dup2(11, 4) < 0 {
                return Err(std::io::Error::last_os_error());
            }
            libc::close(10);
            libc::close(11);
            Ok(())
        });
    }
    let child = cmd.spawn().expect("spawn luma-beam-engine");
    drop(theirs);
    drop(transport);
    ours.set_nonblocking(true).unwrap();
    let conn = zbus::connection::Builder::unix_stream(tokio::net::UnixStream::from_std(ours).unwrap())
        .p2p()
        .build()
        .await
        .expect("p2p D-Bus to the engine");
    let (tx, signals) = tokio::sync::mpsc::unbounded_channel();
    let mut stream = zbus::MessageStream::from(&conn);
    tokio::spawn(async move {
        while let Some(Ok(m)) = stream.next().await {
            let h = m.header();
            if h.message_type() == zbus::message::Type::Signal && h.interface().is_some_and(|i| i.as_str() == IFACE) {
                let member = h.member().map(|m| m.to_string()).unwrap_or_default();
                if tx.send((member, m.clone())).is_err() {
                    break;
                }
            }
        }
    });
    Engine { child, conn, signals }
}

impl Engine {
    async fn start(&self, cfg: &[(&str, Value<'_>)]) {
        let map: HashMap<&str, &Value> = cfg.iter().map(|(k, v)| (*k, v)).collect();
        call!(self, "Start", &(map,)).expect("Start");
    }

    /// Wait for StateChanged(`state`); returns its reason. Stats seen on the
    /// way go to `stats`.
    async fn wait_state(&mut self, state: &str, stats: &mut Vec<HashMap<String, f64>>, timeout: Duration) -> String {
        let deadline = tokio::time::Instant::now() + timeout;
        loop {
            let (member, m) = tokio::time::timeout_at(deadline, self.signals.recv())
                .await
                .unwrap_or_else(|_| panic!("no {state} state within {timeout:?}"))
                .expect("engine connection closed");
            match member.as_str() {
                "StateChanged" => {
                    let (s, reason): (String, String) = m.body().deserialize().unwrap();
                    if s == state {
                        return reason;
                    }
                    assert_ne!(s, "ended", "engine ended ({reason}) while waiting for {state}");
                }
                "Stats" => stats.push(figures(&m)),
                _ => {}
            }
        }
    }

    /// Collect Stats until `pred` holds.
    async fn wait_stats(&mut self, timeout: Duration, pred: impl Fn(&HashMap<String, f64>) -> bool) -> HashMap<String, f64> {
        let deadline = tokio::time::Instant::now() + timeout;
        loop {
            let (member, m) = tokio::time::timeout_at(deadline, self.signals.recv())
                .await
                .expect("stats condition not met in time")
                .expect("engine connection closed");
            if member == "StateChanged" {
                let (s, reason): (String, String) = m.body().deserialize().unwrap();
                assert_ne!(s, "ended", "engine ended ({reason})");
            }
            if member == "Stats" {
                let f = figures(&m);
                if pred(&f) {
                    return f;
                }
            }
        }
    }

    fn wait_exit(&mut self, timeout: Duration) -> std::process::ExitStatus {
        let t = Instant::now();
        loop {
            if let Some(s) = self.child.try_wait().unwrap() {
                return s;
            }
            assert!(t.elapsed() < timeout, "engine did not exit within {timeout:?}");
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn figures(m: &zbus::Message) -> HashMap<String, f64> {
    let map: HashMap<String, zbus::zvariant::OwnedValue> = m.body().deserialize().unwrap();
    map.into_iter()
        .filter_map(|(k, v)| match &*v {
            Value::F64(x) => Some((k, *x)),
            Value::U32(x) => Some((k, *x as f64)),
            _ => None,
        })
        .collect()
}

/// luma-nearbyd's 0x80 packet: a text-keyed CBOR map of unsigned integers.
fn stats_packet() -> Vec<u8> {
    let mut p = vec![seqpacket::channel::LOCAL_STATS, 0xa4];
    for (k, v) in [("rtt_us", 2_000u64), ("bandwidth_bps", 100_000_000), ("lost", 0), ("max_datagram", 1200)] {
        p.push(0x60 | k.len() as u8);
        p.extend_from_slice(k.as_bytes());
        p.push(0x1b);
        p.extend_from_slice(&v.to_be_bytes());
    }
    p
}

fn forward(from: i32, to: i32) {
    let mut buf = vec![0u8; 256 * 1024];
    loop {
        // SAFETY: blocking recv/send on sockets the relay owns.
        let n = unsafe { libc::recv(from, buf.as_mut_ptr().cast(), buf.len(), 0) };
        if n <= 0 {
            // SAFETY: as above.
            unsafe { libc::shutdown(to, libc::SHUT_RDWR) };
            return;
        }
        if unsafe { libc::send(to, buf.as_ptr().cast(), n as usize, libc::MSG_NOSIGNAL) } < 0 {
            return;
        }
    }
}

/// The relay stands in for luma-nearbyd's QUIC session between two devices.
fn relay(a: OwnedFd, b: OwnedFd) {
    let (ra, rb) = (a.as_raw_fd(), b.as_raw_fd());
    std::thread::spawn(move || forward(ra, rb));
    std::thread::spawn(move || forward(rb, ra));
    std::thread::spawn(move || {
        let p = stats_packet();
        loop {
            for fd in [ra, rb] {
                // SAFETY: send on a socket the relay owns; failure ends the loop.
                if unsafe { libc::send(fd, p.as_ptr().cast(), p.len(), libc::MSG_NOSIGNAL) } < 0 {
                    drop((a, b));
                    return;
                }
            }
            std::thread::sleep(Duration::from_millis(500));
        }
    });
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn engine_cast_start_pause_stop() {
    let Some(codec) = software_codec() else {
        eprintln!("skipped: no software encoder and decoder pair");
        return;
    };
    let (s_engine, s_relay) = seqpacket::pair().unwrap();
    let (r_engine, r_relay) = seqpacket::pair().unwrap();
    relay(s_relay, r_relay);
    let mut rx = spawn(r_engine).await;
    let mut tx = spawn(s_engine).await;
    let codecs = Value::from(vec![codec.name()]);

    rx.start(&[
        ("role", Value::from("receiver")),
        ("mode", Value::from("mirror")),
        ("sink", Value::from("fake")),
        ("video_codecs", codecs.try_clone().unwrap()),
        ("transport", Value::from("quic")),
        ("max_datagram", Value::U32(1200)),
        ("audio", Value::Bool(false)),
        ("peer_name", Value::from("test sender")),
        ("some_future_key", Value::from("ignored")),
    ])
    .await;
    tx.start(&[
        ("role", Value::from("sender")),
        ("mode", Value::from("mirror")),
        ("source", Value::from("test")),
        ("monitor", Value::from("TEST-1")),
        ("video_codecs", codecs),
        ("max_width", Value::U32(640)),
        ("max_height", Value::U32(360)),
        ("max_fps", Value::U32(30)),
        ("max_datagram", Value::U32(1200)),
        ("transport", Value::from("quic")),
        ("allow_input", Value::Bool(false)),
        ("audio", Value::Bool(false)),
    ])
    .await;
    assert!(call!(tx, "Start", &(HashMap::<&str, Value>::new(),)).is_err(), "a second Start is refused");

    let mut seen = vec![];
    tx.wait_state("starting", &mut seen, Duration::from_secs(5)).await;
    tx.wait_state("active", &mut seen, Duration::from_secs(20)).await;
    rx.wait_state("active", &mut seen, Duration::from_secs(20)).await;
    let r = rx.wait_stats(Duration::from_secs(20), |f| f.get("frames_received").is_some_and(|n| *n >= 30.0)).await;
    assert!(r.get("fps").is_some_and(|f| *f > 0.0), "receiver decodes: {r:?}");
    let s = tx.wait_stats(Duration::from_secs(5), |f| f.contains_key("bitrate")).await;
    assert!(s.get("frames_sent").is_some_and(|n| *n > 0.0), "sender stats: {s:?}");

    call!(tx, "Update", &(HashMap::from([("allow_input", Value::Bool(true))]),)).expect("Update");

    call!(tx, "Pause", &()).expect("Pause");
    tx.wait_state("paused", &mut seen, Duration::from_secs(5)).await;
    call!(tx, "Resume", &()).expect("Resume");
    tx.wait_state("active", &mut seen, Duration::from_secs(5)).await;
    let before = rx.wait_stats(Duration::from_secs(5), |_| true).await["frames_received"];
    rx.wait_stats(Duration::from_secs(10), |f| f["frames_received"] > before + 10.0).await;

    call!(tx, "Stop", &("stopped",)).expect("Stop");
    assert_eq!(tx.wait_state("ended", &mut seen, Duration::from_secs(10)).await, "stopped");
    assert_eq!(rx.wait_state("ended", &mut seen, Duration::from_secs(10)).await, "stopped-by-peer");
    assert!(tx.wait_exit(Duration::from_secs(10)).success());
    assert!(rx.wait_exit(Duration::from_secs(10)).success());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn engine_refuses_extend_and_exits_when_fd3_closes() {
    let (e1, _r1) = seqpacket::pair().unwrap();
    let mut ext = spawn(e1).await;
    ext.start(&[("role", Value::from("sender")), ("mode", Value::from("extend")), ("transport", Value::from("quic"))]).await;
    let mut seen = vec![];
    assert_eq!(ext.wait_state("ended", &mut seen, Duration::from_secs(5)).await, "unsupported");
    assert!(ext.wait_exit(Duration::from_secs(5)).success());

    let (e2, _r2) = seqpacket::pair().unwrap();
    let mut idle = spawn(e2).await;
    let Engine { child, conn, signals } = &mut idle;
    let _ = signals;
    conn.clone().close().await.ok();
    let t = Instant::now();
    loop {
        if child.try_wait().unwrap().is_some() {
            break;
        }
        assert!(t.elapsed() < Duration::from_secs(5), "engine kept running after fd 3 closed");
        std::thread::sleep(Duration::from_millis(50));
    }
}
