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
use tokio::io::ReadBuf;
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
        let (tx, rx) = mpsc::unbounded_channel();
        Ok((Arc::new(Shared { io, dual, map: RwLock::new(PathMap::default()), ctl: tx }), rx))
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
        match self.0.io.try_send_to(t.contents, w) {
            Ok(_) => Ok(()),
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => Err(e),
            // Unreachable networks during a switch are loss, not a fatal endpoint error.
            Err(_) => Ok(()),
        }
    }

    fn poll_recv(&self, cx: &mut Context, bufs: &mut [io::IoSliceMut<'_>], meta: &mut [quinn::udp::RecvMeta]) -> Poll<io::Result<usize>> {
        loop {
            let mut rb = ReadBuf::new(&mut bufs[0]);
            let (raw, from) = match ready!(self.0.io.poll_recv_from(cx, &mut rb)) {
                Ok(a) => (a, normalize(a)),
                // ICMP errors surface as recv errors on Linux; they are not fatal to the endpoint.
                Err(e) if e.kind() != io::ErrorKind::WouldBlock => continue,
                Err(e) => return Poll::Ready(Err(e)),
            };
            let n = rb.filled().len();
            if stun::is_stun(&bufs[0][..n]) {
                let _ = self.0.ctl.send((from, bufs[0][..n].to_vec()));
                continue;
            }
            // quinn on a dual-stack socket keeps IPv4 peers as v4-mapped IPv6, so unmapped sources go up as received.
            let src = self.0.map.read().unwrap().real_to_virt.get(&from).copied().unwrap_or(raw);
            let mut m = quinn::udp::RecvMeta::default();
            m.addr = src;
            m.len = n;
            m.stride = n;
            meta[0] = m;
            return Poll::Ready(Ok(1));
        }
    }

    fn local_addr(&self) -> io::Result<SocketAddr> {
        self.0.io.local_addr()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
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
