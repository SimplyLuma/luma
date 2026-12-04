// SPDX-License-Identifier: Apache-2.0
//! Hop across networks: one luma-hop-net node per daemon (QUIC, IPv6 direct and hole-punched IPv4, docs/hop/connectivity.md).
//! Its key is the device's Hop key, so the device the QUIC layer admitted is the one Hop's TLS pins. Offers and
//! answers (candidates sealed to the recipient and signed: security.md N-1) travel in the account's Hop room on
//! Connect Sync's live relay (org.projectluma.Coedit1, doc "signals"); addresses come from Luma's reflector
//! (luma_hop_net::DEFAULT_REFLECTOR). There is no relay: two networks that can't hole-punch end as NoDirectRoute.
//! Hop's own TLS 1.3 runs end to end over a link stream, exactly as over LAN TCP.
use std::collections::HashSet;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use luma_hop_net::{link, Node, PeerKey, RouteKind, Unreachable};

use crate::transport::Route;

const COEDIT: &str = "org.projectluma.Coedit1";
const COEDIT_PATH: &str = "/org/projectluma/Coedit1";
/// The Hop room's document; the room id is the same on every device of the account and opaque to the Hub.
pub const SIGNAL_DOC: &str = "signals";
/// Join again this often: Connect Sync's live service may have restarted and forgotten the room.
const REJOIN: Duration = Duration::from_secs(30);
/// How long a dial waits for the reflector's answer so the offer carries the public address.
const SETTLE: Duration = Duration::from_millis(1500);

/// Who serves incoming links (None while incoming Hop is off: links are refused).
pub type Host = (tokio_rustls::TlsAcceptor, crate::peers::Directory, Arc<crate::host::State>);

pub struct Net {
    pub node: Node,
    host: Mutex<Option<Host>>,
    conns: Mutex<HashSet<usize>>,
}

static NET: OnceLock<Arc<Net>> = OnceLock::new();

/// The node, once `start` has bound it.
pub fn get() -> Option<Arc<Net>> { NET.get().cloned() }

/// Account tag for signals (security.md N-1): derived from the Hop room id, which only the account's devices can
/// compute (an HMAC under the account's naming key).
pub fn account_tag(room: &str) -> [u8; 32] {
    let d = ring::digest::digest(&ring::digest::SHA256, &[b"luma-hop-account-v1\0", room.as_bytes()].concat());
    d.as_ref().try_into().unwrap()
}

/// Joins the Hop room on Connect Sync's live relay; the room id.
async fn join(bus: &zbus::Connection) -> Result<String, String> {
    let reply = bus.call_method(Some(COEDIT), COEDIT_PATH, Some(COEDIT), "Join", &(SIGNAL_DOC,)).await.map_err(|e| e.to_string())?;
    let json: String = reply.body().deserialize().map_err(|e| e.to_string())?;
    let v: serde_json::Value = serde_json::from_str(&json).map_err(|e| e.to_string())?;
    v["room"].as_str().filter(|r| !r.is_empty()).map(str::to_string).ok_or_else(|| "no room in the answer".into())
}

/// Binds the node and starts carrying its signals; does nothing when it is already running. Without Sync's live
/// channel (signed out, not joined) Hop stays LAN only and this says why.
pub async fn start(bus: &zbus::Connection, key: &crate::keys::DeviceKey, trust: impl Fn(&[u8; 32]) -> bool + Send + Sync + 'static)
    -> Result<Arc<Net>, String> {
    if let Some(n) = get() { return Ok(n); }
    let id = luma_hop_net::Identity::from_pkcs8(&key.pkcs8).ok_or("the Hop key can't be read as Ed25519")?;
    if id.public().0 != key.public { return Err("the Hop key's public half doesn't match".into()); }
    // Incoming signals first, so nothing sent in answer to the join is missed.
    let messages = message_stream(bus).await?;
    let room = join(bus).await.map_err(|e| format!("Connect Sync's live channel: {e}"))?;
    let cfg = luma_hop_net::Config { account: account_tag(&room), relay: false, ..Default::default() };
    let trust: luma_hop_net::Trust = Arc::new(move |k: &PeerKey| trust(&k.0));
    let node = Node::bind(id, trust, cfg).await.map_err(|e| format!("cannot bind the Hop network socket: {e}"))?;
    let net = Arc::new(Net { node, host: Mutex::new(None), conns: Mutex::new(HashSet::new()) });
    if NET.set(net.clone()).is_err() { return Ok(get().unwrap()); }
    tokio::spawn(pump_out(bus.clone(), net.node.signal_channel()));
    tokio::spawn(pump_in(bus.clone(), net.clone(), messages));
    tokio::spawn(accept_loop(net.clone()));
    eprintln!("luma-hop: across networks on udp port {} (reflector {})", net.node.local().port, luma_hop_net::DEFAULT_REFLECTOR);
    Ok(net)
}

async fn message_stream(bus: &zbus::Connection) -> Result<zbus::MessageStream, String> {
    let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface(COEDIT)
        .and_then(|b| b.member("Message")).map(|b| b.build()).map_err(|e| e.to_string())?;
    zbus::MessageStream::for_match_rule(rule, bus, None).await.map_err(|e| e.to_string())
}

async fn pump_out(bus: zbus::Connection, mut rx: tokio::sync::mpsc::UnboundedReceiver<(PeerKey, Vec<u8>)>) {
    while let Some((peer, signal)) = rx.recv().await {
        if let Err(e) = bus.call_method(Some(COEDIT), COEDIT_PATH, Some(COEDIT), "Send", &(SIGNAL_DOC, signal)).await {
            eprintln!("luma-hop: a signal to {} was not sent: {e}", peer.short());
        }
    }
}

async fn pump_in(bus: zbus::Connection, net: Arc<Net>, mut messages: zbus::MessageStream) {
    use futures_util::StreamExt;
    let mut rejoin = tokio::time::interval(REJOIN);
    rejoin.tick().await;
    loop {
        tokio::select! {
            m = messages.next() => {
                let Some(Ok(m)) = m else { return };
                if let Ok((doc, signal, _device)) = m.body().deserialize::<(String, Vec<u8>, String)>() {
                    if doc == SIGNAL_DOC { net.node.handle_signal(&signal); }
                }
            }
            _ = rejoin.tick() => { if let Err(e) = join(&bus).await { eprintln!("luma-hop: Hop room: {e}"); } }
        }
    }
}

/// Serve incoming links while `host` is set (incoming Hop on).
pub fn serve(net: &Net, host: Option<Host>) { *net.host.lock().unwrap() = host; }

async fn accept_loop(net: Arc<Net>) {
    while let Some(conn) = net.node.accept().await { watch(&net, conn); }
}

/// Every link a device opens on `conn`, for as long as it lasts: a connection either side dialled carries Hops
/// both ways (a later dial reuses it).
fn watch(net: &Arc<Net>, conn: luma_hop_net::Conn) {
    let id = conn.conn.stable_id();
    if !net.conns.lock().unwrap().insert(id) { return; }
    let net = net.clone();
    tokio::spawn(async move {
        while let Ok(l) = link::accept_on(&conn).await { incoming(&net, l); }
        net.conns.lock().unwrap().remove(&id);
    });
}

fn incoming(net: &Net, l: link::Link) {
    let Some((acceptor, dir, state)) = net.host.lock().unwrap().clone() else {
        crate::host::audit(&format!("refused a link from {}: incoming Hop is off", l.peer.short()));
        return;
    };
    let quic_peer = l.peer.0;
    let (stream, conn) = l.into_parts();
    tokio::spawn(async move {
        let route = route_of(&conn);
        let from = conn.route().map(|r| r.remote.to_string()).unwrap_or_default();
        let Ok(Ok(tls)) = tokio::time::timeout(Duration::from_secs(10), acceptor.accept(stream)).await else {
            crate::host::audit(&format!("refused a handshake from {from} ({})", PeerKey(quic_peer).short()));
            return;
        };
        // The key Hop's TLS proved must be the one the QUIC layer admitted.
        let Some(peer) = crate::tls::peer_key(tls.get_ref().1.peer_certificates()).filter(|k| *k == quic_peer).and_then(|k| dir.by_key(&k)) else { return };
        let rtt: Box<dyn Fn() -> Option<f64> + Send + Sync> = Box::new(move || rtt_of(&conn));
        crate::host::serve(state, peer, route, tls, Some(rtt)).await;
    });
}

pub fn route_of(conn: &luma_hop_net::Conn) -> Route {
    match conn.route().map(|r| r.route) { Some(RouteKind::Lan) | None => Route::Local, Some(_) => Route::Direct }
}
pub fn rtt_of(conn: &luma_hop_net::Conn) -> Option<f64> {
    conn.route().map(|r| r.path_rtt_ms.unwrap_or(r.quic_rtt_ms)).filter(|r| *r > 0.0)
}

/// Why a dial across networks failed.
#[derive(Debug, PartialEq)]
pub enum DialError { NoDirectRoute, NoAnswer, Other(String) }

impl std::fmt::Display for DialError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DialError::NoDirectRoute => f.write_str("no direct path between the two networks"),
            DialError::NoAnswer => f.write_str("no answer to the offer"),
            DialError::Other(e) => f.write_str(e),
        }
    }
}

pub fn dial_error(e: &std::io::Error) -> DialError {
    match luma_hop_net::unreachable(e) {
        Some(Unreachable::NoDirectRoute) => DialError::NoDirectRoute,
        Some(Unreachable::NoAnswer) => DialError::NoAnswer,
        None => DialError::Other(e.to_string()),
    }
}

/// A link to `peer` over the best route luma-hop-net finds (LAN, IPv6, hole-punched IPv4).
pub async fn dial(net: &Arc<Net>, peer: [u8; 32]) -> Result<(link::Link, std::net::SocketAddr), DialError> {
    // A node bound a moment ago may not have heard from the reflector yet: wait for its public address briefly.
    let t0 = tokio::time::Instant::now();
    while t0.elapsed() < SETTLE && !net.node.local().candidates.iter().any(|c| c.kind != luma_hop_net::CandKind::Host) {
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    let l = link::dial(&net.node, PeerKey(peer)).await.map_err(|e| dial_error(&e))?;
    let remote = l.route().map(|r| r.remote).unwrap_or_else(|| std::net::SocketAddr::from(([0, 0, 0, 0], 0)));
    Ok((l, remote))
}

/// Watch the connection a dial made, so links the other side opens on it are served too.
pub fn adopt(net: &Arc<Net>, conn: &luma_hop_net::Conn) { watch(net, conn.clone()); }

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_hop_key_is_the_network_key() {
        let k = crate::keys::DeviceKey::generate();
        let id = luma_hop_net::Identity::from_pkcs8(&k.pkcs8).expect("ring's PKCS#8 reads");
        assert_eq!(id.public().0, k.public);
    }

    #[test]
    fn account_tags_follow_the_room() {
        assert_eq!(account_tag("ab12"), account_tag("ab12"));
        assert_ne!(account_tag("ab12"), account_tag("ab13"));
    }

    /// Two nodes, signals carried by a channel the way the Hop room carries them, reflector off: the dial gets a
    /// link, Hop's TLS pins the device key over it, bytes flow both ways, and the route reads Local.
    #[tokio::test]
    async fn hop_tls_runs_over_a_link() {
        let (ka, kb) = (Arc::new(crate::keys::DeviceKey::generate()), Arc::new(crate::keys::DeviceKey::generate()));
        let both = [ka.public, kb.public];
        let cfg = luma_hop_net::Config { reflector: None, port_mapping: false, relay: false, account: [7; 32], ..Default::default() };
        let mk = |k: &crate::keys::DeviceKey| luma_hop_net::Node::bind(luma_hop_net::Identity::from_pkcs8(&k.pkcs8).unwrap(),
            Arc::new(move |p: &PeerKey| both.contains(&p.0)), cfg.clone());
        let (a, b) = (mk(&ka).await.unwrap(), mk(&kb).await.unwrap());
        if a.local().candidates.is_empty() { eprintln!("no network interface besides loopback: skipped"); return; }
        for (from, to) in [(a.clone(), b.clone()), (b.clone(), a.clone())] {
            let mut rx = from.signal_channel();
            tokio::spawn(async move { while let Some((_, s)) = rx.recv().await { to.handle_signal(&s); } });
        }
        let net = Arc::new(Net { node: a, host: Mutex::new(None), conns: Mutex::new(HashSet::new()) });
        let server = tokio::spawn({
            let (b, kb) = (b.clone(), kb.clone());
            async move {
                let l = link::accept(&b).await.unwrap();
                assert_eq!(l.peer.0, both[0]);
                let acc = tokio_rustls::TlsAcceptor::from(crate::tls::server(&kb, Arc::new(move |k: &[u8; 32]| *k == both[0])));
                let mut tls = acc.accept(l.stream).await.unwrap();
                use tokio::io::{AsyncReadExt, AsyncWriteExt};
                let mut buf = [0u8; 5];
                tls.read_exact(&mut buf).await.unwrap();
                tls.write_all(b"world").await.unwrap();
                tls.flush().await.unwrap();
                buf
            }
        });
        let (l, _) = dial(&net, kb.public).await.unwrap();
        let (stream, conn) = l.into_parts();
        assert_eq!(route_of(&conn), Route::Local);
        let con = tokio_rustls::TlsConnector::from(crate::tls::client(&ka, kb.public));
        let mut tls = con.connect(rustls::pki_types::ServerName::try_from("hop.invalid").unwrap(), stream).await.unwrap();
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        tls.write_all(b"hello").await.unwrap();
        tls.flush().await.unwrap();
        let mut buf = [0u8; 5];
        tls.read_exact(&mut buf).await.unwrap();
        assert_eq!(&buf, b"world");
        assert_eq!(&server.await.unwrap(), b"hello");
    }

    #[test]
    fn reasons_read_back() {
        let e = std::io::Error::new(std::io::ErrorKind::HostUnreachable, Unreachable::NoDirectRoute);
        assert_eq!(dial_error(&e), DialError::NoDirectRoute);
        let e = std::io::Error::new(std::io::ErrorKind::TimedOut, Unreachable::NoAnswer);
        assert_eq!(dial_error(&e), DialError::NoAnswer);
        assert!(matches!(dial_error(&std::io::Error::other("x")), DialError::Other(_)));
    }
}
