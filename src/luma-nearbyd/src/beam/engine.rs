// SPDX-License-Identifier: Apache-2.0
//! The luma-beam engine for a cast (docs/beam/api.md §6): start /usr/libexec/luma-beam-engine with fd 3 = a
//! peer-to-peer D-Bus connection and fd 4 = a SOCK_SEQPACKET socket, and map that socket's channels onto the
//! nearby QUIC session (protocol.md §2.1). The engine never sees keys.
//!
//! On QUIC: unreliable channels (1, 2) are datagrams `channel ‖ message`; each reliable channel (0, 3, 4) is
//! one unidirectional stream `STREAM_BEAM_RELIABLE ‖ channel ‖ bytes`, carried without framing of its own.

use std::collections::HashMap;
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use tokio::io::unix::AsyncFd;
use tokio::sync::mpsc;
use zbus::zvariant::{OwnedValue, Value};

use crate::proto::STREAM_BEAM_RELIABLE;

pub const ENGINE: &str = "/usr/libexec/luma-beam-engine";
pub const PATH: &str = "/org/projectluma/Beam1/Engine";
pub const IFACE: &str = "org.projectluma.Beam1.Engine";
/// Largest packet the engine sends (luma-beam seqpacket.rs).
const MAX_PACKET: usize = 60 * 1024;
const LOCAL_STATS: u8 = 0x80;

pub fn path() -> String {
    std::env::var("LUMA_BEAM_ENGINE").unwrap_or_else(|_| ENGINE.into())
}

pub fn installed() -> bool {
    std::path::Path::new(&path()).exists()
}

fn reliable(ch: u8) -> bool {
    matches!(ch, 0 | 3 | 4)
}

fn socketpair(ty: i32) -> io::Result<(OwnedFd, OwnedFd)> {
    let mut fds = [0; 2];
    // SAFETY: socketpair fills two new descriptors that we take ownership of.
    if unsafe { libc::socketpair(libc::AF_UNIX, ty | libc::SOCK_CLOEXEC, 0, fds.as_mut_ptr()) } < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: both are fresh descriptors owned by nobody else.
    Ok(unsafe { (OwnedFd::from_raw_fd(fds[0]), OwnedFd::from_raw_fd(fds[1])) })
}

/// Move a descriptor above 9 so dup2 onto 3 and 4 in the child cannot clobber the other one.
fn high(fd: OwnedFd) -> io::Result<OwnedFd> {
    // SAFETY: F_DUPFD_CLOEXEC returns a new descriptor we own.
    let n = unsafe { libc::fcntl(fd.as_raw_fd(), libc::F_DUPFD_CLOEXEC, 10) };
    if n < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: as above.
    Ok(unsafe { OwnedFd::from_raw_fd(n) })
}

pub enum Event {
    State(String, String),
    Stats(HashMap<String, OwnedValue>),
    MediaStatus(HashMap<String, OwnedValue>),
}

pub struct Engine {
    pub conn: zbus::Connection,
    pub child: tokio::process::Child,
    pub events: mpsc::UnboundedReceiver<Event>,
}

impl Engine {
    /// Start an engine; returns it and luma-nearbyd's end of the transport socket.
    pub async fn spawn() -> io::Result<(Engine, OwnedFd)> {
        let (dbus_ours, dbus_theirs) = socketpair(libc::SOCK_STREAM)?;
        let (seq_ours, seq_theirs) = socketpair(libc::SOCK_SEQPACKET)?;
        let (a, b) = (high(dbus_theirs)?, high(seq_theirs)?);
        let (ra, rb) = (a.as_raw_fd(), b.as_raw_fd());
        let mut cmd = tokio::process::Command::new(path());
        cmd.kill_on_drop(true).stdin(std::process::Stdio::null());
        // SAFETY: only async-signal-safe dup2 between fork and exec; dup2 clears FD_CLOEXEC on 3 and 4.
        unsafe {
            cmd.pre_exec(move || {
                if libc::dup2(ra, 3) < 0 || libc::dup2(rb, 4) < 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let child = cmd.spawn()?;
        drop((a, b));
        let s = std::os::unix::net::UnixStream::from(dbus_ours);
        s.set_nonblocking(true)?;
        let conn = zbus::connection::Builder::unix_stream(tokio::net::UnixStream::from_std(s)?)
            .p2p()
            .build()
            .await
            .map_err(io::Error::other)?;
        let (tx, events) = mpsc::unbounded_channel();
        let mut stream = zbus::MessageStream::from(&conn);
        tokio::spawn(async move {
            while let Some(Ok(m)) = stream.next().await {
                let h = m.header();
                if h.message_type() != zbus::message::Type::Signal || !h.interface().is_some_and(|i| i.as_str() == IFACE) {
                    continue;
                }
                let ev = match h.member().map(|m| m.as_str()) {
                    Some("StateChanged") => m.body().deserialize::<(String, String)>().ok().map(|(s, r)| Event::State(s, r)),
                    Some("Stats") => m.body().deserialize().ok().map(Event::Stats),
                    Some("MediaStatus") => m.body().deserialize().ok().map(Event::MediaStatus),
                    _ => None,
                };
                if let Some(ev) = ev {
                    if tx.send(ev).is_err() {
                        break;
                    }
                }
            }
        });
        Ok((Engine { conn, child, events }, seq_ours))
    }
}

pub async fn call<B>(conn: &zbus::Connection, method: &str, body: &B) -> zbus::Result<()>
where
    B: serde::Serialize + zbus::zvariant::DynamicType,
{
    conn.call_method(None::<&str>, PATH, Some(IFACE), method, body).await.map(|_| ())
}

pub fn to_map(d: &HashMap<String, OwnedValue>) -> HashMap<&str, Value<'static>> {
    d.iter().filter_map(|(k, v)| v.try_clone().ok().map(|v| (k.as_str(), Value::from(v)))).collect()
}

struct Seq(AsyncFd<OwnedFd>);

impl Seq {
    async fn recv(&self, buf: &mut [u8]) -> io::Result<usize> {
        loop {
            let mut g = self.0.readable().await?;
            // SAFETY: recv into a buffer we own on a socket we own.
            match g.try_io(|fd| match unsafe { libc::recv(fd.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0) } {
                n if n < 0 => Err(io::Error::last_os_error()),
                n => Ok(n as usize),
            }) {
                Ok(r) => return r,
                Err(_) => continue,
            }
        }
    }

    async fn send(&self, p: &[u8]) -> io::Result<()> {
        loop {
            let mut g = self.0.writable().await?;
            // SAFETY: send from a buffer we own on a socket we own.
            match g.try_io(|fd| match unsafe { libc::send(fd.as_raw_fd(), p.as_ptr().cast(), p.len(), libc::MSG_NOSIGNAL) } {
                n if n < 0 => Err(io::Error::last_os_error()),
                _ => Ok(()),
            }) {
                Ok(r) => return r,
                Err(_) => continue,
            }
        }
    }
}

/// The 0x80 packet: text-keyed CBOR map of unsigned integers; `max_datagram` counts the channel byte.
fn stats_packet(conn: &quinn::Connection) -> Vec<u8> {
    let st = conn.stats();
    let rtt = conn.rtt().as_micros().max(1) as u64;
    let bw = (st.path.cwnd as u128 * 8 * 1_000_000 / rtt as u128) as u64;
    let maxd = conn.max_datagram_size().unwrap_or(0) as u64;
    let mut p = vec![LOCAL_STATS, 0xa4];
    for (k, v) in [("rtt_us", rtt), ("bandwidth_bps", bw), ("lost", st.path.lost_packets), ("max_datagram", maxd)] {
        p.push(0x60 | k.len() as u8);
        p.extend_from_slice(k.as_bytes());
        p.push(0x1b);
        p.extend_from_slice(&v.to_be_bytes());
    }
    p
}

/// Carry the engine socket over the QUIC session until either side ends.
pub async fn bridge(seq: OwnedFd, conn: quinn::Connection) {
    // SAFETY: setting O_NONBLOCK on a descriptor we own.
    unsafe {
        let fl = libc::fcntl(seq.as_raw_fd(), libc::F_GETFL);
        libc::fcntl(seq.as_raw_fd(), libc::F_SETFL, fl | libc::O_NONBLOCK);
    }
    #[allow(deprecated)] // AsyncFd::register is not in every tokio this builds with
    let Ok(fd) = AsyncFd::new(seq) else { return };
    let seq = Arc::new(Seq(fd));
    let (tx, mut rx) = mpsc::channel::<Vec<u8>>(256);

    let writer = {
        let seq = seq.clone();
        async move {
            while let Some(p) = rx.recv().await {
                if seq.send(&p).await.is_err() {
                    break;
                }
            }
        }
    };

    let outbound = {
        let (seq, conn) = (seq.clone(), conn.clone());
        async move {
            let mut buf = vec![0u8; 256 * 1024];
            // One writer task per reliable channel, so a keyframe waiting on flow control
            // never holds back datagrams, control or input queued behind it.
            // Bounded: a stream the path cannot drain pushes back on the engine.
            let mut streams: HashMap<u8, mpsc::Sender<bytes::Bytes>> = HashMap::new();
            let mut writers = tokio::task::JoinSet::new();
            loop {
                let n = tokio::select! {
                    r = seq.recv(&mut buf) => match r {
                        Ok(0) | Err(_) => break,
                        Ok(n) => n,
                    },
                    Some(_) = writers.join_next() => break,
                };
                let ch = buf[0];
                if reliable(ch) {
                    let tx = streams.entry(ch).or_insert_with(|| {
                        let (tx, mut rx) = mpsc::channel::<bytes::Bytes>(16);
                        let conn = conn.clone();
                        writers.spawn(async move {
                            let Ok(mut s) = conn.open_uni().await else { return };
                            if s.write_all(&[STREAM_BEAM_RELIABLE, ch]).await.is_err() {
                                return;
                            }
                            let _ = s.set_priority(if ch == 3 { 2 } else if ch == 0 { 1 } else { 0 });
                            while let Some(b) = rx.recv().await {
                                if s.write_all(&b).await.is_err() {
                                    return;
                                }
                            }
                            let _ = s.finish();
                        });
                        tx
                    });
                    if tx.send(bytes::Bytes::copy_from_slice(&buf[1..n])).await.is_err() {
                        break;
                    }
                } else if ch == 1 || ch == 2 {
                    // A datagram the path cannot carry is dropped like any lost datagram.
                    let _ = conn.send_datagram(bytes::Bytes::copy_from_slice(&buf[..n]));
                }
            }
            drop(streams);
            while writers.join_next().await.is_some() {}
        }
    };

    let datagrams = {
        let (tx, conn) = (tx.clone(), conn.clone());
        async move {
            while let Ok(d) = conn.read_datagram().await {
                if matches!(d.first(), Some(1 | 2)) && tx.send(d.to_vec()).await.is_err() {
                    break;
                }
            }
        }
    };

    let streams = {
        let (tx, conn) = (tx.clone(), conn.clone());
        async move {
            while let Ok(mut r) = conn.accept_uni().await {
                let tx = tx.clone();
                tokio::spawn(async move {
                    let mut head = [0u8; 2];
                    if r.read_exact(&mut head).await.is_err() || head[0] != STREAM_BEAM_RELIABLE || !reliable(head[1]) {
                        let _ = r.stop(0u32.into());
                        return;
                    }
                    while let Ok(Some(chunk)) = r.read_chunk(MAX_PACKET - 1, true).await {
                        let mut p = Vec::with_capacity(chunk.bytes.len() + 1);
                        p.push(head[1]);
                        p.extend_from_slice(&chunk.bytes);
                        if tx.send(p).await.is_err() {
                            break;
                        }
                    }
                });
            }
        }
    };

    let stats = {
        let (tx, conn) = (tx.clone(), conn.clone());
        async move {
            let mut t = tokio::time::interval(Duration::from_millis(500));
            loop {
                t.tick().await;
                if tx.send(stats_packet(&conn)).await.is_err() {
                    break;
                }
            }
        }
    };
    drop(tx);

    tokio::select! {
        _ = writer => {}
        _ = outbound => {}
        _ = datagrams => {}
        _ = streams => {}
        _ = stats => {}
    }
}
