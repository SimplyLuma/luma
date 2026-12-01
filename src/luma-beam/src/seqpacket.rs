//! `Connection` over the engine socket luma-nearbyd hands the engine
//! (api.md §6, protocol.md §2.1): a SOCK_SEQPACKET socket whose packets are
//! one channel byte and a payload. luma-nearbyd owns keys and maps channels
//! onto its QUIC session.
//!
//! - Reliable channels (0 control, 3 input, 4 bulk) are ordered byte streams
//!   of self-delimiting messages (type key + CBOR); a message larger than one
//!   packet continues in the next packets of the same channel.
//! - Unreliable channels (1 video, 2 audio and the rest) carry one message
//!   per packet, as datagrams.
//! - Channel 0x80 comes from luma-nearbyd only: path statistics.
//!
//! A stream the session opens takes its channel from its first message:
//! `video-frame` goes to 4, `input-event` to 3, everything else to 0. Several
//! streams on one channel share it, one whole message at a time, with no reset:
//! a write past a sender's deadline still completes. The engine sends every
//! frame on 4 (stream carriage); the receiver puts them back in order.

use std::collections::HashMap;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use beam_proto::key;
use beam_transport::{Connection, Error, PathStats, RecvStream, Result, SendStream};
use bytes::Bytes;
use tokio::io::unix::AsyncFd;
use tokio::sync::{mpsc, watch, Mutex as AsyncMutex};

pub mod channel {
    pub const CONTROL: u8 = 0;
    pub const VIDEO: u8 = 1;
    pub const AUDIO: u8 = 2;
    pub const INPUT: u8 = 3;
    pub const BULK: u8 = 4;
    pub const LOCAL_STATS: u8 = 0x80;
}

/// Payload bytes per packet; larger messages on reliable channels continue
/// in further packets.
const MAX_PACKET: usize = 60 * 1024;

struct Inner {
    fd: AsyncFd<OwnedFd>,
    write: AsyncMutex<()>,
    uni: AsyncMutex<mpsc::UnboundedReceiver<SeqRecv>>,
    dgrams: AsyncMutex<mpsc::UnboundedReceiver<Bytes>>,
    max_datagram: AtomicUsize,
    stats: Mutex<PathStats>,
    closed: watch::Sender<Option<String>>,
    shut: AtomicBool,
}

#[derive(Clone)]
pub struct SeqpacketConnection(Arc<Inner>);

fn set_nonblocking(fd: RawFd) -> std::io::Result<()> {
    // SAFETY: fcntl on a descriptor we own.
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    if flags < 0 || unsafe { libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

/// A connected SOCK_SEQPACKET pair (tests, and a direct engine-to-engine link).
pub fn pair() -> std::io::Result<(OwnedFd, OwnedFd)> {
    let mut fds = [0; 2];
    // SAFETY: fds has room for the two descriptors socketpair writes.
    if unsafe { libc::socketpair(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0, fds.as_mut_ptr()) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    // SAFETY: socketpair returned two fresh descriptors we now own.
    Ok(unsafe { (OwnedFd::from_raw_fd(fds[0]), OwnedFd::from_raw_fd(fds[1])) })
}

impl SeqpacketConnection {
    /// Take over a connected SOCK_SEQPACKET socket. `max_datagram` is the
    /// datagram size luma-nearbyd allows (Start's `max_datagram`); stats on
    /// channel 0x80 update it.
    pub fn new(fd: OwnedFd, max_datagram: usize) -> std::io::Result<Self> {
        set_nonblocking(fd.as_raw_fd())?;
        let (utx, urx) = mpsc::unbounded_channel();
        let (dtx, drx) = mpsc::unbounded_channel();
        #[allow(deprecated)] // AsyncFd::register is the unsafe spelling of the same thing.
        let fd = AsyncFd::new(fd)?;
        let inner = Arc::new(Inner {
            fd,
            write: AsyncMutex::new(()),
            uni: AsyncMutex::new(urx),
            dgrams: AsyncMutex::new(drx),
            max_datagram: AtomicUsize::new(max_datagram.saturating_sub(1)),
            stats: Mutex::new(PathStats::default()),
            closed: watch::channel(None).0,
            shut: AtomicBool::new(false),
        });
        tokio::spawn(reader(inner.clone(), utx, dtx));
        Ok(Self(inner))
    }

    async fn send_packet(&self, ch: u8, payload: &[u8]) -> Result<()> {
        let mut pkt = Vec::with_capacity(payload.len() + 1);
        pkt.push(ch);
        pkt.extend_from_slice(payload);
        loop {
            if self.0.shut.load(Ordering::Relaxed) {
                return Err(Error::Closed("engine socket closed".into()));
            }
            let mut g = self.0.fd.writable().await.map_err(|e| Error::Other(e.to_string()))?;
            match g.try_io(|fd| {
                // SAFETY: send of an initialised buffer on our socket.
                let n = unsafe { libc::send(fd.as_raw_fd(), pkt.as_ptr().cast(), pkt.len(), libc::MSG_NOSIGNAL) };
                if n < 0 { Err(std::io::Error::last_os_error()) } else { Ok(()) }
            }) {
                Ok(Ok(())) => return Ok(()),
                Ok(Err(e)) => {
                    self.fail(&e.to_string());
                    return Err(Error::Closed(e.to_string()));
                }
                Err(_would_block) => continue,
            }
        }
    }

    async fn send_reliable(&self, ch: u8, data: &[u8]) -> Result<()> {
        // A reliable channel is a byte stream without framing of its own: a message cut
        // short (a sender's deadline dropping this future) would corrupt every later one.
        // The packets go out from a task of their own, which finishes the message even if
        // the caller stops waiting; one writer at a time keeps its packets together.
        let (conn, data) = (self.clone(), data.to_vec());
        let task = tokio::spawn(async move {
            let _g = conn.0.write.lock().await;
            for part in data.chunks(MAX_PACKET) {
                conn.send_packet(ch, part).await?;
            }
            Ok(())
        });
        task.await.map_err(|e| Error::Other(e.to_string()))?
    }

    fn fail(&self, why: &str) {
        fail(&self.0, why);
    }
}

fn fail(inner: &Inner, why: &str) {
    if !inner.shut.swap(true, Ordering::Relaxed) {
        let _ = inner.closed.send(Some(why.to_string()));
    }
}

fn parse_stats(payload: &[u8], inner: &Inner) {
    let Ok(v) = beam_proto::cbor::text_uint_map(payload) else { return };
    let mut s = inner.stats.lock().unwrap();
    for (k, val) in v {
        match (k.as_str(), val) {
            ("rtt_us", n) => s.rtt = Duration::from_micros(n),
            ("lost", n) => s.lost_packets = n,
            ("max_datagram", n) if n > 1 => inner.max_datagram.store(n as usize - 1, Ordering::Relaxed),
            ("bandwidth_bps", n) => s.cwnd = n / 8 / 10, // bytes per 100 ms, a window stand-in
            _ => {}
        }
    }
}

async fn reader(inner: Arc<Inner>, uni: mpsc::UnboundedSender<SeqRecv>, dgrams: mpsc::UnboundedSender<Bytes>) {
    let mut streams: HashMap<u8, mpsc::UnboundedSender<Bytes>> = HashMap::new();
    let mut buf = vec![0u8; MAX_PACKET + 1 + 4096];
    loop {
        let Ok(mut g) = inner.fd.readable().await else { break };
        let r = g.try_io(|fd| {
            // SAFETY: recv into our buffer on our socket.
            let n = unsafe { libc::recv(fd.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0) };
            if n < 0 { Err(std::io::Error::last_os_error()) } else { Ok(n as usize) }
        });
        let n = match r {
            Ok(Ok(0)) => {
                fail(&inner, "engine socket closed by luma-nearbyd");
                break;
            }
            Ok(Ok(n)) => n,
            Ok(Err(e)) => {
                fail(&inner, &e.to_string());
                break;
            }
            Err(_would_block) => continue,
        };
        let (ch, payload) = (buf[0], Bytes::copy_from_slice(&buf[1..n]));
        match ch {
            channel::LOCAL_STATS => parse_stats(&payload, &inner),
            channel::CONTROL | channel::INPUT | channel::BULK => {
                let tx = streams.entry(ch).or_insert_with(|| {
                    let (tx, rx) = mpsc::unbounded_channel();
                    let _ = uni.send(SeqRecv { rx, pending: None });
                    tx
                });
                let _ = tx.send(payload);
            }
            _ => {
                let _ = dgrams.send(payload);
            }
        }
    }
}

pub struct SeqSend {
    conn: SeqpacketConnection,
    channel: Option<u8>,
}

impl SendStream for SeqSend {
    async fn write_all(&mut self, data: &[u8]) -> Result<()> {
        let ch = *self.channel.get_or_insert_with(|| match beam_proto::varint::read(data) {
            Ok((key::VIDEO_FRAME, _)) => channel::BULK,
            Ok((key::INPUT_EVENT, _)) => channel::INPUT,
            _ => channel::CONTROL,
        });
        self.conn.send_reliable(ch, data).await
    }
    fn finish(&mut self) -> Result<()> {
        Ok(())
    }
    fn reset(&mut self, _code: u64) {}
    fn set_priority(&mut self, _priority: i32) {}
}

pub struct SeqRecv {
    rx: mpsc::UnboundedReceiver<Bytes>,
    pending: Option<Bytes>,
}

impl RecvStream for SeqRecv {
    async fn read_chunk(&mut self) -> Result<Option<Bytes>> {
        if let Some(p) = self.pending.take() {
            return Ok(Some(p));
        }
        Ok(self.rx.recv().await)
    }
    async fn read_to_end(&mut self, limit: usize) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        while let Some(c) = self.read_chunk().await? {
            out.extend_from_slice(&c);
            if out.len() > limit {
                return Err(Error::Other("stream too long".into()));
            }
        }
        Ok(out)
    }
    fn stop(&mut self, _code: u64) {
        self.rx.close();
    }
}

impl Connection for SeqpacketConnection {
    type Send = SeqSend;
    type Recv = SeqRecv;

    async fn open_uni(&self) -> Result<SeqSend> {
        if self.0.shut.load(Ordering::Relaxed) {
            return Err(Error::Closed("engine socket closed".into()));
        }
        Ok(SeqSend { conn: self.clone(), channel: None })
    }

    async fn accept_uni(&self) -> Result<SeqRecv> {
        self.0.uni.lock().await.recv().await.ok_or_else(|| Error::Closed("engine socket closed".into()))
    }

    fn send_datagram(&self, data: Bytes) -> Result<()> {
        if data.len() > self.0.max_datagram.load(Ordering::Relaxed) {
            return Err(Error::Datagram);
        }
        let ch = match beam_proto::varint::read(&data) {
            Ok((key::VIDEO_FRAGMENT, _)) => channel::VIDEO,
            _ => channel::AUDIO,
        };
        let mut pkt = Vec::with_capacity(data.len() + 1);
        pkt.push(ch);
        pkt.extend_from_slice(&data);
        // Datagrams never wait: a full socket drops them, as a congested path would.
        // SAFETY: send of an initialised buffer on our socket.
        let n = unsafe { libc::send(self.0.fd.get_ref().as_raw_fd(), pkt.as_ptr().cast(), pkt.len(), libc::MSG_NOSIGNAL | libc::MSG_DONTWAIT) };
        if n < 0 {
            let e = std::io::Error::last_os_error();
            if e.kind() != std::io::ErrorKind::WouldBlock {
                self.fail(&e.to_string());
                return Err(Error::Closed(e.to_string()));
            }
        }
        Ok(())
    }

    async fn read_datagram(&self) -> Result<Bytes> {
        self.0.dgrams.lock().await.recv().await.ok_or_else(|| Error::Closed("engine socket closed".into()))
    }

    fn max_datagram_size(&self) -> Option<usize> {
        Some(self.0.max_datagram.load(Ordering::Relaxed)).filter(|m| *m > 0)
    }

    fn stats(&self) -> PathStats {
        *self.0.stats.lock().unwrap()
    }

    fn close(&self, _code: u64, reason: &str) {
        // SAFETY: shutdown on our socket; luma-nearbyd sees EOF.
        unsafe { libc::shutdown(self.0.fd.get_ref().as_raw_fd(), libc::SHUT_RDWR) };
        self.fail(reason);
    }

    async fn closed(&self) -> String {
        let mut rx = self.0.closed.subscribe();
        loop {
            if let Some(r) = rx.borrow().clone() {
                return r;
            }
            if rx.changed().await.is_err() {
                return "engine socket closed".into();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A reliable write the caller gives up on (a sender's frame deadline) still puts the
    /// whole message on the channel, so the byte stream stays parseable.
    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn cancelled_reliable_write_completes() {
        let (ours, theirs) = pair().unwrap();
        let conn = SeqpacketConnection::new(ours, 1400).unwrap();
        let msg: Vec<u8> = (0..1_000_000u32).map(|i| (i % 251) as u8).collect();
        let mut s = conn.open_uni().await.unwrap();
        // Nobody reads yet: the socket fills and the write cannot finish in time.
        assert!(tokio::time::timeout(Duration::from_millis(20), s.write_all(&msg)).await.is_err());
        let got = tokio::task::spawn_blocking(move || {
            let mut got = Vec::new();
            let mut buf = vec![0u8; MAX_PACKET + 1];
            while got.len() < 1_000_000 {
                // SAFETY: blocking recv into a buffer we own on a socket we own.
                let n = unsafe { libc::recv(theirs.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0) };
                assert!(n > 1, "socket closed after {} bytes", got.len());
                assert_eq!(buf[0], channel::CONTROL);
                got.extend_from_slice(&buf[1..n as usize]);
            }
            got
        })
        .await
        .unwrap();
        assert!(got == msg, "message changed on the way ({} bytes)", got.len());
    }
}
