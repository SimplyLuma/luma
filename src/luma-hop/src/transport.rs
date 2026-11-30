// SPDX-License-Identifier: Apache-2.0
//! Where the bytes go. Hop's TLS runs end to end over any reliable, ordered byte stream, so remote routes
//! (stream H2: IPv6 direct, hole punching, the end-to-end encrypted relay) only supply a `Link`. This file has the
//! LAN route: TCP with Nagle off.
use std::net::SocketAddr;
use tokio::io::{AsyncRead, AsyncWrite};

pub trait Stream: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> Stream for T {}

#[derive(Clone, Copy, Debug, PartialEq)]
#[allow(dead_code)] // Direct and Relayed come from the remote routes (luma-hop-net).
pub enum Route { Local, Direct, Relayed }
impl Route { pub fn as_str(self) -> &'static str { match self { Route::Local => "local", Route::Direct => "direct", Route::Relayed => "relayed" } } }

/// `fd`: the TCP socket under the stream when there is one, for the kernel's round-trip readout.
#[allow(dead_code)]
pub struct Link { pub stream: Box<dyn Stream>, pub route: Route, pub remote: Option<SocketAddr>, pub fd: Option<std::os::fd::RawFd> }

pub trait Dialer: Send + Sync {
    fn dial<'a>(&'a self, peer: &'a crate::peers::Peer) -> std::pin::Pin<Box<dyn std::future::Future<Output = std::io::Result<Link>> + Send + 'a>>;
}

pub const PORT: u16 = 47130;

pub struct Lan;
impl Dialer for Lan {
    fn dial<'a>(&'a self, peer: &'a crate::peers::Peer) -> std::pin::Pin<Box<dyn std::future::Future<Output = std::io::Result<Link>> + Send + 'a>> {
        Box::pin(async move {
            let mut last = std::io::Error::new(std::io::ErrorKind::NotFound, "the device offers no address");
            for addr in &peer.addrs {
                match tokio::time::timeout(std::time::Duration::from_secs(4), tokio::net::TcpStream::connect(addr)).await {
                    Ok(Ok(s)) => {
                        s.set_nodelay(true)?;
                        dead_peer_timeout(std::os::fd::AsRawFd::as_raw_fd(&s));
                        let fd = Some(std::os::fd::AsRawFd::as_raw_fd(&s));
                        return Ok(Link { stream: Box::new(s), route: Route::Local, remote: Some(*addr), fd });
                    }
                    Ok(Err(e)) => last = e,
                    Err(_) => last = std::io::Error::new(std::io::ErrorKind::TimedOut, format!("{addr} did not answer")),
                }
            }
            Err(last)
        })
    }
}

/// The LAN acceptor: every address, both families.
pub async fn listen(port: u16) -> std::io::Result<tokio::net::TcpListener> {
    let sock = tokio::net::TcpSocket::new_v6()?;
    let fd = std::os::fd::AsRawFd::as_raw_fd(&sock);
    let off: libc::c_int = 0;
    // SAFETY: setsockopt on a socket we own, with a c_int option value.
    unsafe { libc::setsockopt(fd, libc::IPPROTO_IPV6, libc::IPV6_V6ONLY, &off as *const _ as *const libc::c_void, 4) };
    sock.set_reuseaddr(true)?;
    sock.bind(SocketAddr::from((std::net::Ipv6Addr::UNSPECIFIED, port)))?;
    sock.listen(16)
}

/// A peer that vanishes (network gone, sleep) errors the socket within ~20 s instead of the
/// kernel's ~15 min retransmit/persist limit, so the host ends the session and relocks (S-3).
#[cfg(target_os = "linux")]
pub fn dead_peer_timeout(fd: std::os::fd::RawFd) {
    let set = |level: libc::c_int, name: libc::c_int, value: libc::c_int| {
        // SAFETY: setsockopt on a socket the caller owns, with a c_int option value.
        unsafe { libc::setsockopt(fd, level, name, &value as *const _ as *const libc::c_void, 4) };
    };
    set(libc::SOL_SOCKET, libc::SO_KEEPALIVE, 1);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPIDLE, 5);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPINTVL, 5);
    set(libc::IPPROTO_TCP, libc::TCP_KEEPCNT, 3);
    set(libc::IPPROTO_TCP, libc::TCP_USER_TIMEOUT, 20_000);
}
#[cfg(not(target_os = "linux"))]
pub fn dead_peer_timeout(_fd: std::os::fd::RawFd) {}

/// Smoothed round trip of a TCP socket in milliseconds (the kernel's tcpi_rtt).
#[cfg(target_os = "linux")]
pub fn tcp_rtt(fd: std::os::fd::RawFd) -> Option<f64> {
    let mut info: libc::tcp_info = unsafe { std::mem::zeroed() };
    let mut len = std::mem::size_of::<libc::tcp_info>() as libc::socklen_t;
    // SAFETY: TCP_INFO into a zeroed tcp_info of the given length.
    let r = unsafe { libc::getsockopt(fd, libc::IPPROTO_TCP, libc::TCP_INFO, &mut info as *mut _ as *mut libc::c_void, &mut len) };
    (r == 0 && info.tcpi_rtt > 0).then(|| info.tcpi_rtt as f64 / 1000.0)
}
#[cfg(not(target_os = "linux"))]
pub fn tcp_rtt(_fd: std::os::fd::RawFd) -> Option<f64> { None }
