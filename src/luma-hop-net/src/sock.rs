// SPDX-License-Identifier: Apache-2.0
//! One UDP socket for everything: candidate gathering, rendezvous, connectivity checks, relay and QUIC.
//! Keeping one socket means the NAT mapping a check opened is the one QUIC then uses.
//!
//! quinn sees each remote device at a stable virtual address (fd68:6f70::/32, port 1). This layer maps it
//! to the current real path (LAN, IPv6, hole-punched IPv4 or a relay port) on send, and maps every
//! validated real address of that device back to it on receive. Switching route is a table update: the
//! QUIC connection, its keys and connection IDs carry on, the way iroh's magicsock does it.
use crate::stun;
use std::collections::HashMap;
use std::fmt;
use std::future::Future;
use std::io;
use std::net::{IpAddr, Ipv6Addr, SocketAddr};
use std::pin::Pin;
use std::sync::{Arc, RwLock};
use std::task::{ready, Context, Poll};
use tokio::sync::mpsc;

pub type Control = (SocketAddr, Vec<u8>);

#[derive(Default)]
pub struct PathMap {
    real_to_virt: HashMap<SocketAddr, SocketAddr>,
    virt_to_real: HashMap<SocketAddr, SocketAddr>,
}

impl PathMap {
    /// Makes `real` an address of the device behind `virt` (incoming packets from it map to `virt`).
    pub fn add(&mut self, virt: SocketAddr, real: SocketAddr) {
        self.real_to_virt.insert(real, virt);
    }
    /// Sends to `virt` go to `real` from now on.
    pub fn select(&mut self, virt: SocketAddr, real: SocketAddr) {
        self.real_to_virt.insert(real, virt);
        self.virt_to_real.insert(virt, real);
    }
    pub fn forget(&mut self, virt: SocketAddr) {
        self.real_to_virt.retain(|_, v| *v != virt);
        self.virt_to_real.remove(&virt);
    }
    pub fn forget_real(&mut self, real: SocketAddr) {
        self.real_to_virt.remove(&real);
    }
    pub fn selected(&self, virt: &SocketAddr) -> Option<SocketAddr> {
        self.virt_to_real.get(virt).copied()
    }
}

pub fn virtual_addr(index: u32) -> SocketAddr {
    let b = index.to_be_bytes();
    SocketAddr::new(Ipv6Addr::new(0xfd68, 0x6f70, 0, 0, 0, 0, u16::from_be_bytes([b[0], b[1]]), u16::from_be_bytes([b[2], b[3]])).into(), 1)
}

pub fn is_virtual(a: &SocketAddr) -> bool {
    matches!(a.ip(), IpAddr::V6(v) if v.segments()[0] == 0xfd68 && v.segments()[1] == 0x6f70) && a.port() == 1
}

/// v4-mapped IPv6 back to IPv4.
pub fn normalize(a: SocketAddr) -> SocketAddr {
    match a.ip() {
        IpAddr::V6(v) => match v.to_ipv4_mapped() {
            Some(v4) => SocketAddr::new(v4.into(), a.port()),
            None => a,
        },
        _ => a,
    }
}

pub struct Shared {
    pub io: tokio::net::UdpSocket,
    /// Many packets per system call (GSO, GRO, ECN) where the kernel has them.
    udp: quinn::udp::UdpSocketState,
    dual: bool,
    pub map: RwLock<PathMap>,
    ctl: mpsc::UnboundedSender<Control>,
}

impl Shared {
    /// Binds `[::]:port` dual-stack, or `0.0.0.0:port` where IPv6 is off.
    pub fn bind(port: u16) -> io::Result<(Arc<Shared>, mpsc::UnboundedReceiver<Control>)> {
        use socket2::{Domain, Protocol, Socket, Type};
        let (sock, dual) = match Socket::new(Domain::IPV6, Type::DGRAM, Some(Protocol::UDP)) {
            Ok(s) if s.set_only_v6(false).is_ok() && s.bind(&SocketAddr::new(Ipv6Addr::UNSPECIFIED.into(), port).into()).is_ok() => (s, true),
            _ => {
                let s = Socket::new(Domain::IPV4, Type::DGRAM, Some(Protocol::UDP))?;
                s.bind(&SocketAddr::new(std::net::Ipv4Addr::UNSPECIFIED.into(), port).into())?;
                (s, false)
            }
        };
        sock.set_nonblocking(true)?;
        let _ = sock.set_recv_buffer_size(4 << 20);
        let _ = sock.set_send_buffer_size(4 << 20);
        let io = tokio::net::UdpSocket::from_std(sock.into())?;
        let udp = quinn::udp::UdpSocketState::new((&io).into())?;
        let (tx, rx) = mpsc::unbounded_channel();
        Ok((Arc::new(Shared { io, udp, dual, map: RwLock::new(PathMap::default()), ctl: tx }), rx))
    }

    fn wire(&self, a: SocketAddr) -> Option<SocketAddr> {
        match (a.ip(), self.dual) {
            (IpAddr::V4(v4), true) => Some(SocketAddr::new(v4.to_ipv6_mapped().into(), a.port())),
            (IpAddr::V6(_), false) => None,
            _ => Some(a),
        }
    }

    /// Sends a control packet (or relayed bytes) straight to a real address.
    pub fn send_raw(&self, to: SocketAddr, bytes: &[u8]) {
        if let Some(w) = self.wire(to) {
            let _ = self.io.try_send_to(bytes, w);
        }
    }

    pub fn port(&self) -> u16 {
        self.io.local_addr().map(|a| a.port()).unwrap_or(0)
    }
}

#[derive(Clone)]
pub struct HopSocket(pub Arc<Shared>);

impl fmt::Debug for HopSocket {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("HopSocket")
    }
}

type WritableFut = Pin<Box<dyn Future<Output = io::Result<()>> + Send + Sync>>;

struct Poller {
    shared: Arc<Shared>,
    fut: Option<WritableFut>,
}

impl fmt::Debug for Poller {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Poller")
    }
}

impl quinn::UdpPoller for Poller {
    fn poll_writable(self: Pin<&mut Self>, cx: &mut Context) -> Poll<io::Result<()>> {
        let this = self.get_mut();
        if this.fut.is_none() {
            let s = this.shared.clone();
            this.fut = Some(Box::pin(async move { s.io.writable().await }));
        }
        let r = ready!(this.fut.as_mut().unwrap().as_mut().poll(cx));
        this.fut = None;
        Poll::Ready(r)
    }
}

impl quinn::AsyncUdpSocket for HopSocket {
    fn create_io_poller(self: Arc<Self>) -> Pin<Box<dyn quinn::UdpPoller>> {
        Box::pin(Poller { shared: self.0.clone(), fut: None })
    }

    fn try_send(&self, t: &quinn::udp::Transmit) -> io::Result<()> {
        let dest = if is_virtual(&t.destination) {
            match self.0.map.read().unwrap().selected(&t.destination) {
                Some(real) => real,
                // No route right now: drop, as a lossy path would. QUIC retransmits once one is back.
                None => return Ok(()),
            }
        } else {
            normalize(t.destination)
        };
        let Some(w) = self.0.wire(dest) else { return Ok(()) };
        let t = quinn::udp::Transmit { destination: w, ecn: t.ecn, contents: t.contents, segment_size: t.segment_size, src_ip: None };
        match self.0.io.try_io(tokio::io::Interest::WRITABLE, || self.0.udp.try_send((&self.0.io).into(), &t)) {
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => Err(e),
            // Unreachable networks during a switch are loss, not a fatal endpoint error.
            _ => Ok(()),
        }
    }

    fn poll_recv(&self, cx: &mut Context, bufs: &mut [io::IoSliceMut<'_>], meta: &mut [quinn::udp::RecvMeta]) -> Poll<io::Result<usize>> {
        loop {
            ready!(self.0.io.poll_recv_ready(cx))?;
            let n = match self.0.io.try_io(tokio::io::Interest::READABLE, || self.0.udp.recv((&self.0.io).into(), bufs, meta)) {
                Ok(n) => n,
                // Not ready after all, or an ICMP error, which is not fatal to the endpoint.
                Err(_) => continue,
            };
            let mut left = 0;
            for (m, b) in meta[..n].iter_mut().zip(bufs.iter_mut()) {
                let from = normalize(m.addr);
                m.len = take_control(b, m.len, m.stride, |c| { let _ = self.0.ctl.send((from, c.to_vec())); });
                left += m.len;
                // quinn on a dual-stack socket keeps IPv4 peers as v4-mapped IPv6, so unmapped sources go up as received.
                if let Some(v) = self.0.map.read().unwrap().real_to_virt.get(&from) { m.addr = *v; }
            }
            if left > 0 { return Poll::Ready(Ok(n)); }
        }
    }

    fn max_transmit_segments(&self) -> usize {
        self.0.udp.max_gso_segments()
    }
    fn max_receive_segments(&self) -> usize {
        self.0.udp.gro_segments()
    }
    fn may_fragment(&self) -> bool {
        self.0.udp.may_fragment()
    }

    fn local_addr(&self) -> io::Result<SocketAddr> {
        self.0.io.local_addr()
    }
}

/// Hands the control packets among `len` bytes of `stride`-long packets to `f` and closes the gaps; what is left. The
/// kernel may join a check to the QUIC packets before it, so each packet is looked at.
fn take_control(buf: &mut [u8], len: usize, stride: usize, mut f: impl FnMut(&[u8])) -> usize {
    let (mut at, mut out) = (0, 0);
    while at < len {
        let end = (at + stride.max(1)).min(len);
        if stun::is_stun(&buf[at..end]) {
            f(&buf[at..end]);
        } else {
            if out != at { buf.copy_within(at..end, out); }
            out += end - at;
        }
        at = end;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn control_packets_leave_a_joined_read() {
        let check = stun::binding_request([7; 12]);
        let quic = vec![0x41u8; check.len()];
        let mut buf = [&quic[..], &check, &quic, &check[..]].concat();
        let (n, stride, mut seen) = (buf.len(), check.len(), 0);
        assert_eq!(take_control(&mut buf, n, stride, |c| { assert_eq!(c, &check[..]); seen += 1; }), 2 * stride);
        assert_eq!(seen, 2);
        assert!(buf[..2 * stride].iter().all(|b| *b == 0x41));
    }
    #[test]
    fn virtual_addresses() {
        let v = virtual_addr(7);
        assert!(is_virtual(&v));
        assert!(!is_virtual(&"[fd68:6f70::7]:2".parse().unwrap()));
        assert!(!is_virtual(&"10.0.0.1:1".parse().unwrap()));
        assert_eq!(normalize("[::ffff:10.1.2.3]:5".parse().unwrap()), "10.1.2.3:5".parse().unwrap());
        let mut m = PathMap::default();
        let r: SocketAddr = "198.51.100.1:4000".parse().unwrap();
        m.select(v, r);
        assert_eq!(m.selected(&v), Some(r));
        m.forget(v);
        assert_eq!(m.selected(&v), None);
    }
}
