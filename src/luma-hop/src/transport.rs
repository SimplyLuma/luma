// SPDX-License-Identifier: Apache-2.0
//! Where the bytes go. Hop's TLS runs end to end over a luma-hop-net link: one QUIC stream on the node's
//! connection to the device, framed as `luma_hop_net::link` frames it. The route (LAN, IPv6 direct,
//! hole-punched IPv4, or the end-to-end encrypted relay) is read live and can change under a running session.
//! LAN addresses from the device's offer are dialled directly; other routes need a rendezvous.
use luma_hop_net::{link, Config, Conn, Node, PeerKey, RouteKind};
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncRead, AsyncWrite};

pub trait Stream: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> Stream for T {}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Route { Local, Direct, Relayed }
impl Route { pub fn as_str(self) -> &'static str { match self { Route::Local => "local", Route::Direct => "direct", Route::Relayed => "relayed" } } }
impl From<RouteKind> for Route {
    fn from(r: RouteKind) -> Route { match r { RouteKind::Lan => Route::Local, RouteKind::Ipv6 | RouteKind::Ipv4 => Route::Direct, RouteKind::Relay => Route::Relayed } }
}

pub struct Link { pub stream: Box<dyn Stream>, conn: Conn }
impl Link {
    pub fn remote(&self) -> SocketAddr { self.conn.conn.remote_address() }
    /// A live readout for the session: route and round trip in milliseconds (path RTT, else QUIC's).
    pub fn meter(&self) -> Meter { Meter(self.conn.clone()) }
}
#[derive(Clone)]
pub struct Meter(Conn);
impl Meter {
    pub fn route(&self) -> Route { self.0.route().map(|r| r.route.into()).unwrap_or(Route::Local) }
    pub fn rtt_ms(&self) -> Option<f64> { self.0.route().map(|r| r.path_rtt_ms.unwrap_or(r.quic_rtt_ms)) }
}

/// UDP: the node's one socket carries QUIC and its connectivity checks.
pub const PORT: u16 = 47130;

/// The rendezvous and account tag (ADR-054) come from Connect once it serves them; until then from
/// LUMA_HOP_RENDEZVOUS=host:port and LUMA_HOP_ACCOUNT=<64 hex>, else Hop is LAN only.
fn config(port: u16) -> Config {
    let rendezvous = std::env::var("LUMA_HOP_RENDEZVOUS").ok().and_then(|s| s.parse().ok());
    let account = std::env::var("LUMA_HOP_ACCOUNT").ok().and_then(|s| crate::peers::unhex(&s)).and_then(|v| v.try_into().ok());
    let (rendezvous, account) = match (rendezvous, account) { (Some(r), Some(a)) => (Some(r), a), _ => (None, [0; 32]) };
    Config { port, rendezvous, account, port_mapping: rendezvous.is_some(), ..Config::default() }
}

pub fn remote_routes() -> bool { config(0).rendezvous.is_some() }

/// A node with the device key as its transport identity. `trust`: is this key one of the person's devices.
pub async fn bind(key: &crate::keys::DeviceKey, port: u16, trust: Arc<dyn Fn(&[u8; 32]) -> bool + Send + Sync>) -> std::io::Result<Node> {
    let id = key.identity().ok_or_else(|| std::io::Error::other("the device key is not an Ed25519 seed key"))?;
    Node::bind(id, Arc::new(move |k: &PeerKey| trust(&k.0)), config(port)).await
}

async fn open(conn: Conn) -> std::io::Result<Link> {
    let (mut send, recv) = conn.conn.open_bi().await.map_err(std::io::Error::other)?;
    send.write_all(&[link::LINK_STREAM]).await?;
    Ok(Link { stream: Box::new(tokio::io::join(recv, send)), conn })
}

/// The offer's LAN addresses first, then (with a rendezvous) the best remote route.
pub async fn dial(node: &Node, peer: &crate::peers::Peer) -> std::io::Result<Link> {
    let key = PeerKey(peer.key);
    let mut last = std::io::Error::new(std::io::ErrorKind::NotFound, "the device offers no address");
    for addr in &peer.addrs {
        match tokio::time::timeout(Duration::from_secs(4), node.connect_direct(key, *addr)).await {
            Ok(Ok(c)) => return open(c).await,
            Ok(Err(e)) => last = e,
            Err(_) => last = std::io::Error::new(std::io::ErrorKind::TimedOut, format!("{addr} did not answer")),
        }
    }
    if remote_routes() { return open(node.connect(key).await?).await; }
    Err(last)
}

/// Every link the person's devices open. One QUIC connection may carry several (a reconnect, a second
/// session), so each connection gets its own reader.
pub fn accept(node: Node) -> tokio::sync::mpsc::Receiver<Link> {
    let (tx, rx) = tokio::sync::mpsc::channel(8);
    tokio::spawn(async move {
        while let Some(conn) = node.accept().await {
            let tx = tx.clone();
            tokio::spawn(async move {
                while let Ok(l) = link::accept_on(&conn).await {
                    if tx.send(Link { stream: Box::new(l.stream), conn: conn.clone() }).await.is_err() { return; }
                }
            });
        }
    });
    rx
}
