// SPDX-License-Identifier: Apache-2.0
//! Test stand-in for /usr/libexec/luma-beam-engine (tests/beam.rs): serves org.projectluma.Beam1.Engine on
//! fd 3 and pushes known bytes through the fd 4 channels, writing what it saw to
//! $LUMA_FAKE_ENGINE_OUT/<role>.json. Not packaged.

use std::collections::HashMap;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::{Arc, Mutex};

use tokio::sync::mpsc;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::OwnedValue;

/// Sender's channel 0 payload: larger than one packet, so it spans packets and QUIC frames.
const BULK: usize = 150_000;

#[derive(Default, Clone, serde::Serialize)]
struct Seen {
    role: String,
    mode: String,
    peer_name: String,
    max_datagram: u32,
    reliable_bytes: usize,
    reliable_ok: bool,
    input_bytes: usize,
    datagrams: usize,
    local_stats: usize,
    stopped: String,
}

struct Eng {
    seen: Arc<Mutex<Seen>>,
    start: mpsc::UnboundedSender<()>,
    stop: mpsc::UnboundedSender<()>,
}

#[zbus::interface(name = "org.projectluma.Beam1.Engine")]
impl Eng {
    #[zbus(property)]
    fn version(&self) -> u32 {
        1
    }

    async fn start(&self, config: HashMap<String, OwnedValue>, #[zbus(signal_emitter)] e: SignalEmitter<'_>) {
        {
            let mut s = self.seen.lock().unwrap();
            let get = |k: &str| config.get(k).and_then(|v| String::try_from(v.try_clone().unwrap()).ok()).unwrap_or_default();
            s.role = get("role");
            s.mode = get("mode");
            s.peer_name = get("peer_name");
            s.max_datagram = config.get("max_datagram").and_then(|v| u32::try_from(v).ok()).unwrap_or(0);
        }
        let _ = Eng::state_changed(&e, "active", "").await;
        let _ = self.start.send(());
    }

    fn update(&self, _config: HashMap<String, OwnedValue>) {}
    fn pause(&self) {}
    fn resume(&self) {}

    async fn stop(&self, reason: String, #[zbus(signal_emitter)] e: SignalEmitter<'_>) {
        self.seen.lock().unwrap().stopped = reason.clone();
        let _ = Eng::state_changed(&e, "ended", &reason).await;
        let _ = self.stop.send(());
    }

    #[zbus(signal)]
    async fn state_changed(e: &SignalEmitter<'_>, state: &str, reason: &str) -> zbus::Result<()>;
}

fn save(seen: &Seen) {
    if let Some(dir) = std::env::var_os("LUMA_FAKE_ENGINE_OUT") {
        let p = std::path::Path::new(&dir).join(format!("{}.json", seen.role));
        let tmp = p.with_extension("tmp");
        std::fs::write(&tmp, serde_json::to_string(seen).unwrap()).unwrap();
        std::fs::rename(tmp, p).unwrap();
    }
}

fn send(fd: i32, p: &[u8]) {
    // SAFETY: blocking send on the transport socket this process owns.
    unsafe { libc::send(fd, p.as_ptr().cast(), p.len(), libc::MSG_NOSIGNAL) };
}

fn io(fd: OwnedFd, seen: Arc<Mutex<Seen>>) {
    let raw = fd.as_raw_fd();
    let role = seen.lock().unwrap().role.clone();
    if role == "sender" {
        let bulk: Vec<u8> = (0..BULK).map(|i| (i % 251) as u8).collect();
        for chunk in bulk.chunks(60 * 1024 - 1) {
            let mut p = vec![0u8];
            p.extend_from_slice(chunk);
            send(raw, &p);
        }
        for _ in 0..5 {
            send(raw, b"\x01dgram");
        }
    } else {
        let mut p = vec![3u8];
        p.extend_from_slice(&[7u8; 1000]);
        send(raw, &p);
    }
    let mut buf = vec![0u8; 256 * 1024];
    let mut expect = 0usize;
    let mut ok = true;
    loop {
        // SAFETY: blocking recv into our buffer.
        let n = unsafe { libc::recv(raw, buf.as_mut_ptr().cast(), buf.len(), 0) };
        if n <= 0 {
            break;
        }
        let p = &buf[..n as usize];
        let mut s = seen.lock().unwrap();
        match p[0] {
            0 => {
                for b in &p[1..] {
                    ok &= *b == (expect % 251) as u8;
                    expect += 1;
                }
                s.reliable_bytes = expect;
                s.reliable_ok = ok && expect == BULK;
            }
            1 => s.datagrams += 1,
            3 => s.input_bytes += p.len() - 1,
            0x80 => s.local_stats += 1,
            _ => {}
        }
        save(&s);
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    // SAFETY: luma-nearbyd hands this process fds 3 and 4.
    let (dbus, seq) = unsafe { (OwnedFd::from_raw_fd(3), OwnedFd::from_raw_fd(4)) };
    let s = std::os::unix::net::UnixStream::from(dbus);
    s.set_nonblocking(true).unwrap();
    let seen = Arc::new(Mutex::new(Seen::default()));
    let (start_tx, mut start) = mpsc::unbounded_channel();
    let (stop_tx, mut stop) = mpsc::unbounded_channel();
    let _conn = zbus::connection::Builder::unix_stream(tokio::net::UnixStream::from_std(s).unwrap())
        .server(zbus::Guid::generate())
        .unwrap()
        .p2p()
        .serve_at("/org/projectluma/Beam1/Engine", Eng { seen: seen.clone(), start: start_tx, stop: stop_tx })
        .unwrap()
        .build()
        .await
        .unwrap();
    start.recv().await;
    let s2 = seen.clone();
    std::thread::spawn(move || {
        io(seq, s2);
        // luma-nearbyd closed the channel, or went away without a Stop.
        std::thread::sleep(std::time::Duration::from_secs(1));
        std::process::exit(0);
    });
    stop.recv().await;
    save(&seen.lock().unwrap());
    tokio::time::sleep(std::time::Duration::from_millis(200)).await;
    std::process::exit(0);
}
