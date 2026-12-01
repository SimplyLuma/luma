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

pub const PORT: u16 = 47130;

/// How long a dial waits before also trying the next address (happy eyeballs, RFC 8305's 250 ms).
pub const STAGGER: std::time::Duration = std::time::Duration::from_millis(250);

/// Try every address, the next one STAGGER after the last started (or at once when one fails), and keep the first
/// that succeeds; the others are dropped. `attempt` covers everything that proves the route works (TCP and the TLS
/// handshake), so a stray answer on one address does not win. All failed: each address with its error, in order.
pub async fn race<T, F, Fut>(addrs: &[SocketAddr], stagger: std::time::Duration, attempt: F)
    -> Result<(SocketAddr, T), Vec<(SocketAddr, String)>>
where T: Send + 'static, F: Fn(SocketAddr) -> Fut, Fut: std::future::Future<Output = Result<T, String>> + Send + 'static {
    let mut running = tokio::task::JoinSet::new();
    let (mut next, mut failed) = (0, Vec::new());
    let start = tokio::time::sleep(std::time::Duration::ZERO);
    tokio::pin!(start);
    loop {
        if next >= addrs.len() && running.is_empty() {
            failed.sort_by_key(|(a, _): &(SocketAddr, String)| addrs.iter().position(|x| x == a));
            return Err(failed);
        }
        tokio::select! {
            _ = &mut start, if next < addrs.len() => {
                let (a, f) = (addrs[next], attempt(addrs[next]));
                running.spawn(async move { (a, f.await) });
                next += 1;
                start.as_mut().reset(tokio::time::Instant::now() + stagger);
            }
            Some(done) = running.join_next(), if !running.is_empty() => match done {
                Ok((a, Ok(t))) => return Ok((a, t)),
                Ok((a, Err(e))) => { failed.push((a, e)); start.as_mut().reset(tokio::time::Instant::now()); }
                Err(e) => failed.push((addrs[next.saturating_sub(1)], e.to_string())),
            }
        }
    }
}

/// "a: error; b: error" for logs and messages.
pub fn tried(failed: &[(SocketAddr, String)]) -> String {
    if failed.is_empty() { return "it offers no address".into(); }
    failed.iter().map(|(a, e)| format!("{a}: {e}")).collect::<Vec<_>>().join("; ")
}

/// One LAN address: TCP with Nagle off and the dead-peer timeout.
pub async fn dial(addr: SocketAddr) -> Result<Link, String> {
    let s = match tokio::time::timeout(std::time::Duration::from_secs(4), tokio::net::TcpStream::connect(addr)).await {
        Ok(Ok(s)) => s,
        Ok(Err(e)) => return Err(e.to_string()),
        Err(_) => return Err("no answer in 4 s".into()),
    };
    s.set_nodelay(true).map_err(|e| e.to_string())?;
    let fd = std::os::fd::AsRawFd::as_raw_fd(&s);
    dead_peer_timeout(fd);
    Ok(Link { stream: Box::new(s), route: Route::Local, remote: Some(addr), fd: Some(fd) })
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    fn addr(i: u8) -> SocketAddr { SocketAddr::from(([192, 0, 2, i], PORT)) }

    #[tokio::test(start_paused = true)]
    async fn race_takes_a_later_address_when_the_first_hangs() {
        let addrs = [addr(1), addr(2)];
        let t0 = tokio::time::Instant::now();
        let won = race(&addrs, STAGGER, |a| async move {
            if a == addr(1) { tokio::time::sleep(Duration::from_secs(60)).await; }
            Ok::<_, String>(a)
        }).await;
        assert_eq!(won.map(|(a, _)| a), Ok(addr(2)));
        assert_eq!(t0.elapsed(), STAGGER);
    }

    #[tokio::test(start_paused = true)]
    async fn race_moves_on_at_once_when_an_address_fails() {
        let addrs = [addr(1), addr(2)];
        let t0 = tokio::time::Instant::now();
        let won = race(&addrs, Duration::from_secs(10), |a| async move {
            if a == addr(1) { Err("refused".to_string()) } else { Ok(a) }
        }).await;
        assert_eq!(won.map(|(a, _)| a), Ok(addr(2)));
        assert!(t0.elapsed() < Duration::from_secs(1));
    }

    #[tokio::test(start_paused = true)]
    async fn race_reports_every_address_when_all_fail() {
        let addrs = [addr(1), addr(2), addr(3)];
        let lost = race(&addrs, STAGGER, |a| async move {
            tokio::time::sleep(Duration::from_millis(if a == addr(1) { 900 } else { 10 })).await;
            Err::<(), _>(format!("no route to {}", a.ip()))
        }).await.unwrap_err();
        assert_eq!(lost.iter().map(|(a, _)| *a).collect::<Vec<_>>(), addrs);
        assert_eq!(tried(&lost[..1]), "192.0.2.1:47130: no route to 192.0.2.1");
        assert_eq!(tried(&[]), "it offers no address");
    }
}
