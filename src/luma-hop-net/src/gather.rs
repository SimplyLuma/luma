// SPDX-License-Identifier: Apache-2.0
//! Candidate gathering: this device's interface addresses (LAN IPv4, global and ULA IPv6) and router
//! port mappings (PCP, NAT-PMP, UPnP-IGD). Server-reflexive addresses come from the node, which asks the
//! reflector over the shared socket so the mapping is the one QUIC will use.
use serde::{Deserialize, Serialize};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV4};
use std::time::Duration;
use tokio::net::UdpSocket;
use tokio::time::timeout;

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[serde(rename_all = "lowercase")]
pub enum CandKind {
    /// An interface address.
    Host,
    /// A router port mapping (PCP, NAT-PMP or UPnP).
    Mapped,
    /// The address a reflector saw.
    Srflx,
    /// An address a peer's check arrived from.
    Prflx,
    /// A relay port.
    Relay,
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Candidate {
    pub addr: SocketAddr,
    pub kind: CandKind,
}

/// The route a path takes, in order of preference (ADR-059 §4 radio ladder, off-network part).
#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
#[serde(rename_all = "kebab-case")]
pub enum RouteKind {
    Lan,
    Ipv6,
    Ipv4,
    Relay,
}

impl RouteKind {
    /// The viewer's readout (Hop PLAN: Local / Direct / Relayed).
    pub fn label(&self) -> &'static str {
        match self {
            RouteKind::Lan => "Local",
            RouteKind::Ipv6 | RouteKind::Ipv4 => "Direct",
            RouteKind::Relay => "Relayed",
        }
    }
}

pub fn is_private(ip: &IpAddr) -> bool {
    match ip {
        IpAddr::V4(v) => v.is_private() || v.is_link_local(),
        IpAddr::V6(v) => (v.segments()[0] & 0xfe00) == 0xfc00 || (v.segments()[0] & 0xffc0) == 0xfe80,
    }
}

pub fn route_kind(kind: CandKind, addr: &SocketAddr) -> RouteKind {
    if kind == CandKind::Relay {
        RouteKind::Relay
    } else if is_private(&addr.ip()) {
        RouteKind::Lan
    } else if addr.is_ipv6() {
        RouteKind::Ipv6
    } else {
        RouteKind::Ipv4
    }
}

const VIRTUAL_IFACES: &[&str] = &["docker", "br-", "virbr", "veth", "cni", "podman", "lxc", "vnet", "tun", "tap", "wg", "tailscale", "lo"];

/// Interface addresses worth offering, LAN first, at most `max`.
pub fn host_candidates(port: u16, max: usize) -> Vec<Candidate> {
    let mut out: Vec<Candidate> = Vec::new();
    let Ok(ifs) = if_addrs::get_if_addrs() else { return out };
    for i in ifs {
        if i.is_loopback() || VIRTUAL_IFACES.iter().any(|p| i.name.starts_with(p)) {
            continue;
        }
        let ip = i.ip();
        match ip {
            // Link-local IPv6 needs a scope id the peer can't use.
            IpAddr::V6(v) if (v.segments()[0] & 0xffc0) == 0xfe80 => continue,
            IpAddr::V6(v) if v.is_loopback() || v.is_unspecified() => continue,
            IpAddr::V4(v) if v.is_loopback() || v.is_unspecified() || v.is_link_local() => continue,
            _ => {}
        }
        let c = Candidate { addr: SocketAddr::new(ip, port), kind: CandKind::Host };
        if !out.contains(&c) {
            out.push(c);
        }
    }
    out.sort_by_key(|c| (route_kind(c.kind, &c.addr), c.addr.is_ipv6()));
    out.truncate(max);
    out
}

/// The IPv4 default gateway from /proc/net/route.
pub fn default_gateway() -> Option<Ipv4Addr> {
    let text = std::fs::read_to_string("/proc/net/route").ok()?;
    for line in text.lines().skip(1) {
        let f: Vec<&str> = line.split_whitespace().collect();
        if f.len() > 2 && f[1] == "00000000" {
            let g = u32::from_str_radix(f[2], 16).ok()?;
            return Some(Ipv4Addr::from(g.swap_bytes()));
        }
    }
    None
}

/// The local IPv4 address that routes towards `gw`.
fn local_ip_towards(gw: Ipv4Addr) -> Option<Ipv4Addr> {
    let s = std::net::UdpSocket::bind("0.0.0.0:0").ok()?;
    s.connect((gw, 9)).ok()?;
    match s.local_addr().ok()?.ip() {
        IpAddr::V4(v) => Some(v),
        _ => None,
    }
}

/// Asks the router for a UDP mapping of `port`: PCP, then NAT-PMP, then UPnP-IGD. Returns the public
/// address and the protocol that gave it.
pub async fn port_mapping(port: u16, lifetime: u32) -> Option<(SocketAddr, &'static str)> {
    let gw = default_gateway()?;
    let local = local_ip_towards(gw)?;
    if let Some(a) = pcp_map(gw, local, port, lifetime).await {
        return Some((a, "pcp"));
    }
    if let Some(a) = natpmp_map(gw, port, lifetime).await {
        return Some((a, "nat-pmp"));
    }
    upnp_map(local, port, lifetime).await.map(|a| (a, "upnp"))
}

async fn exchange(gw: Ipv4Addr, req: &[u8], tries: u32) -> Option<Vec<u8>> {
    let s = UdpSocket::bind("0.0.0.0:0").await.ok()?;
    let mut buf = [0u8; 1100];
    for t in 0..tries {
        s.send_to(req, (gw, 5351)).await.ok()?;
        if let Ok(Ok((n, from))) = timeout(Duration::from_millis(250 << t), s.recv_from(&mut buf)).await {
            if from.ip() == IpAddr::V4(gw) {
                return Some(buf[..n].to_vec());
            }
        }
    }
    None
}

/// RFC 6887 MAP for UDP.
async fn pcp_map(gw: Ipv4Addr, local: Ipv4Addr, port: u16, lifetime: u32) -> Option<SocketAddr> {
    let mut r = vec![2u8, 1, 0, 0];
    r.extend_from_slice(&lifetime.to_be_bytes());
    r.extend_from_slice(&local.to_ipv6_mapped().octets());
    r.extend_from_slice(&crate::keys::random::<12>());
    r.push(17);
    r.extend_from_slice(&[0, 0, 0]);
    r.extend_from_slice(&port.to_be_bytes());
    r.extend_from_slice(&port.to_be_bytes());
    r.extend_from_slice(&Ipv4Addr::UNSPECIFIED.to_ipv6_mapped().octets());
    let resp = exchange(gw, &r, 2).await?;
    if resp.len() < 60 || resp[0] != 2 || resp[1] != 0x81 || resp[3] != 0 || resp[24..36] != r[24..36] {
        return None;
    }
    let ext_port = u16::from_be_bytes([resp[42], resp[43]]);
    let ip = Ipv6Addr::from(<[u8; 16]>::try_from(&resp[44..60]).ok()?);
    Some(SocketAddr::new(ip.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(IpAddr::V6(ip)), ext_port))
}

/// RFC 6886: the public address, then a UDP mapping.
async fn natpmp_map(gw: Ipv4Addr, port: u16, lifetime: u32) -> Option<SocketAddr> {
    let a = exchange(gw, &[0, 0], 2).await?;
    if a.len() < 12 || a[1] != 128 || a[2..4] != [0, 0] {
        return None;
    }
    let ip = Ipv4Addr::new(a[8], a[9], a[10], a[11]);
    let mut r = vec![0u8, 1, 0, 0];
    r.extend_from_slice(&port.to_be_bytes());
    r.extend_from_slice(&port.to_be_bytes());
    r.extend_from_slice(&lifetime.to_be_bytes());
    let m = exchange(gw, &r, 2).await?;
    if m.len() < 16 || m[1] != 129 || m[2..4] != [0, 0] {
        return None;
    }
    Some(SocketAddr::new(ip.into(), u16::from_be_bytes([m[10], m[11]])))
}

async fn upnp_map(local: Ipv4Addr, port: u16, lifetime: u32) -> Option<SocketAddr> {
    use igd_next::aio::tokio::search_gateway;
    let opts = igd_next::SearchOptions { timeout: Some(Duration::from_millis(1500)), ..Default::default() };
    let gw = timeout(Duration::from_secs(2), search_gateway(opts)).await.ok()?.ok()?;
    let ext = gw.get_external_ip().await.ok()?;
    let local = SocketAddr::V4(SocketAddrV4::new(local, port));
    gw.add_port(igd_next::PortMappingProtocol::UDP, port, local, lifetime, "Luma Hop").await.ok()?;
    Some(SocketAddr::new(ext, port))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn route_classes() {
        let a = |s: &str| s.parse::<SocketAddr>().unwrap();
        assert_eq!(route_kind(CandKind::Host, &a("192.168.1.5:1")), RouteKind::Lan);
        assert_eq!(route_kind(CandKind::Prflx, &a("10.0.0.5:1")), RouteKind::Lan);
        assert_eq!(route_kind(CandKind::Host, &a("[fd00::5]:1")), RouteKind::Lan);
        assert_eq!(route_kind(CandKind::Host, &a("[2001:db8::5]:1")), RouteKind::Ipv6);
        assert_eq!(route_kind(CandKind::Srflx, &a("203.0.113.5:1")), RouteKind::Ipv4);
        // Carrier-grade NAT space is not a LAN.
        assert_eq!(route_kind(CandKind::Srflx, &a("100.64.0.9:1")), RouteKind::Ipv4);
        assert_eq!(route_kind(CandKind::Relay, &a("203.0.113.9:40000")), RouteKind::Relay);
        assert!(RouteKind::Lan < RouteKind::Ipv6 && RouteKind::Ipv6 < RouteKind::Ipv4 && RouteKind::Ipv4 < RouteKind::Relay);
    }
}
