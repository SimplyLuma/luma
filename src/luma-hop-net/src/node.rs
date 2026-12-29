// SPDX-License-Identifier: Apache-2.0
//! The node: one UDP socket, one QUIC endpoint, candidate exchange, connectivity checks, route choice and
//! route switching for every peer device.
use crate::gather::{self, CandKind, Candidate, RouteKind};
use crate::keys::{self, Identity, PeerKey};
use crate::sock::{self, HopSocket, Shared};
use crate::stun::{self, Msg};
use crate::tls::{self, Trust};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::io;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::{mpsc, Notify};

const MAX_CANDIDATES: usize = 8;
/// Without a direct path by then, both sides open the relay.
const RELAY_AFTER: Duration = Duration::from_millis(1500);
/// After the first working path, how long to wait for a better route class before dialling.
const BETTER_ROUTE_GRACE: Duration = Duration::from_millis(200);
const SETUP_TIMEOUT: Duration = Duration::from_secs(15);
/// With no relay, how long after the offer an answered session may look for a direct path. Checks run every
/// 100 ms for the first 3 s; a hole that hasn't opened by then won't.
const DIRECT_GIVE_UP: Duration = Duration::from_secs(6);
const REFLECTOR_LOOKUP_EVERY: Duration = Duration::from_secs(600);
const REFLECTOR_RETRY: Duration = Duration::from_secs(30);
const REGISTER_EVERY: Duration = Duration::from_secs(20);
const SIGNAL_MAX_AGE_MS: u64 = 60_000;
const REGISTER_CONTEXT: &[u8] = b"luma-hop-register-v1";
const RELAY_CONTEXT: &[u8] = b"luma-hop-relay-v1";

#[derive(Clone, Debug)]
pub struct Config {
    /// UDP port of the shared socket; 0 picks one.
    pub port: u16,
    /// The rendezvous (signals, reflector and relay), `host:port` of its UDP socket. When set it is also
    /// the reflector and `reflector` is not used.
    pub rendezvous: Option<SocketAddr>,
    /// The address-check reflector (STUN Binding on this port and the next), `host:port`, looked up again
    /// every 10 minutes and on network changes. Default: Luma's, `DEFAULT_REFLECTOR`. Signals then travel
    /// over another channel (`Node::signal_channel`, Connect Sync's live relay in production).
    pub reflector: Option<String>,
    /// Opaque account tag the rendezvous admits by (ADR-054 account; HMAC of the account id in production).
    pub account: [u8; 32],
    /// Ask the router for a port mapping (PCP, NAT-PMP, UPnP-IGD).
    pub port_mapping: bool,
    /// Allow the relay as the last route.
    pub relay: bool,
    /// Offer and try direct paths. Off only to force the relay (tests, or a network that must not leak
    /// addresses to the peer).
    pub direct: bool,
    /// The protocol both sides must speak (TLS ALPN). Default: Hop's, `tls::ALPN`.
    pub alpn: Vec<u8>,
    /// Last word on the QUIC transport of every connection: datagram buffers, windows, timeouts. Default: Hop's
    /// settings as they are.
    pub transport: fn(&mut quinn::TransportConfig),
}

impl Default for Config {
    fn default() -> Self {
        Config { port: 0, rendezvous: None, reflector: Some(DEFAULT_REFLECTOR.into()), account: [0; 32], port_mapping: true, relay: true, direct: true, alpn: tls::ALPN.to_vec(), transport: |_| {} }
    }
}

/// Luma's address-check reflector, on the Hub. It answers only padded STUN Binding requests, rate limited.
/// Hop has no Luma relay: devices that can't reach each other directly get `Unreachable::NoDirectRoute`.
pub const DEFAULT_REFLECTOR: &str = "hub.simplyluma.com:3478";

/// Why `connect` found no route. `unreachable(&err)` reads it back from the `io::Error`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Unreachable {
    /// The device didn't answer the offer: it is off, asleep, offline, or Hop is off there.
    NoAnswer,
    /// The device answered, but no direct path works between the two networks (both NATs map per
    /// destination, or a firewall drops UDP), and there is no relay. Say: "Can't reach <device> directly
    /// from this network."
    NoDirectRoute,
}

impl std::fmt::Display for Unreachable {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Unreachable::NoAnswer => "the device didn't answer",
            Unreachable::NoDirectRoute => "can't reach the device directly from this network",
        })
    }
}

impl std::error::Error for Unreachable {}

/// The `Unreachable` reason inside an error from `Node::connect`, if that is why it failed.
pub fn unreachable(e: &io::Error) -> Option<Unreachable> {
    e.get_ref()?.downcast_ref::<Unreachable>().copied()
}

#[derive(Serialize, Deserialize, Clone, Debug)]
struct Offer {
    v: u8,
    /// Account tag; must match the receiver's (security.md N-1).
    account: String,
    /// 128-bit nonce; a repeat inside the validity window is refused.
    nonce: String,
    expires_ms: u64,
    /// offer | answer | update
    kind: String,
    session: String,
    key: String,
    ticket: String,
    time_ms: u64,
    cands: Vec<Candidate>,
}

#[derive(Clone, Copy, Debug)]
struct Session {
    id: [u8; 16],
    key: [u8; 32],
    ticket: [u8; 16],
    initiator: bool,
    started: Instant,
    answered: bool,
}

#[derive(Clone, Debug)]
struct Path {
    route: RouteKind,
    rtt: Option<Duration>,
    last_ok: Option<Instant>,
    sent: u32,
    lost: u32,
    next: Instant,
}

impl Path {
    fn alive(&self, now: Instant) -> bool {
        matches!(self.last_ok, Some(t) if now.duration_since(t) < Duration::from_millis(3500))
    }
}

struct Peer {
    virt: SocketAddr,
    session: Option<Session>,
    paths: HashMap<SocketAddr, Path>,
    selected: Option<SocketAddr>,
    relay_port: Option<u16>,
    relay_opened: bool,
    conn: Option<quinn::Connection>,
    changed: Arc<Notify>,
    last_offer: Option<Instant>,
}

enum Pending {
    Register,
    Reflect1,
    Reflect2,
    Check { peer: PeerKey, addr: SocketAddr, sent: Instant },
    RelayOpen { peer: PeerKey },
    RelayBind,
}

#[derive(Default)]
struct State {
    host: Vec<Candidate>,
    mapped: Option<SocketAddr>,
    srflx: Option<SocketAddr>,
    srflx2: Option<SocketAddr>,
    peers: HashMap<PeerKey, Peer>,
    pending: HashMap<[u8; 12], Pending>,
    next_virt: u32,
    registered: Option<Instant>,
    nonces: HashMap<String, u64>,
}

/// The route a connection takes right now, for the viewer readout.
#[derive(Serialize, Clone, Debug)]
pub struct RouteInfo {
    pub peer: String,
    pub route: RouteKind,
    pub label: &'static str,
    pub remote: SocketAddr,
    /// Round trip of the last connectivity check on this path.
    pub path_rtt_ms: Option<f64>,
    /// quinn's smoothed RTT for the connection.
    pub quic_rtt_ms: f64,
    pub paths: Vec<(SocketAddr, RouteKind, Option<f64>)>,
}

#[derive(Serialize, Clone, Debug)]
pub struct LocalInfo {
    pub key: String,
    pub port: u16,
    pub candidates: Vec<Candidate>,
    /// "endpoint-independent" when two reflector ports saw one mapping, "endpoint-dependent" (symmetric
    /// NAT) when they differed, "unknown" before both answered.
    pub mapping: &'static str,
}

struct Inner {
    id: Identity,
    trust: Trust,
    cfg: Config,
    shared: Arc<Shared>,
    endpoint: quinn::Endpoint,
    state: Mutex<State>,
    signal_out: Mutex<Option<mpsc::UnboundedSender<(PeerKey, Vec<u8>)>>>,
    /// The reflector's resolved address and when it was last looked up.
    reflector: Mutex<(Option<SocketAddr>, Option<Instant>)>,
}

#[derive(Clone)]
pub struct Node {
    inner: Arc<Inner>,
}

/// An authenticated QUIC connection to one of the account's devices.
#[derive(Clone)]
pub struct Conn {
    pub conn: quinn::Connection,
    pub peer: PeerKey,
    /// From the connect call to an established QUIC connection.
    pub setup: Duration,
    node: Weak<Inner>,
}

impl Conn {
    pub fn route(&self) -> Option<RouteInfo> {
        let inner = self.node.upgrade()?;
        Some(route_info(&inner, &self.peer, &self.conn))
    }

    /// A stream to the peer. What waits on a stream of a higher priority goes out first; Hop's are all 0.
    pub async fn open_uni(&self, priority: i32) -> io::Result<quinn::SendStream> {
        let s = self.conn.open_uni().await.map_err(io::Error::other)?;
        s.set_priority(priority).map_err(io::Error::other)?;
        Ok(s)
    }

    pub async fn open_bi(&self, priority: i32) -> io::Result<(quinn::SendStream, quinn::RecvStream)> {
        let (s, r) = self.conn.open_bi().await.map_err(io::Error::other)?;
        s.set_priority(priority).map_err(io::Error::other)?;
        Ok((s, r))
    }

    /// Sent once, never again. The oldest unsent ones are dropped when the buffer is full.
    pub fn send_datagram(&self, data: Vec<u8>) -> io::Result<()> {
        self.conn.send_datagram(data.into()).map_err(io::Error::other)
    }

    pub async fn read_datagram(&self) -> io::Result<Vec<u8>> {
        self.conn.read_datagram().await.map(Vec::from).map_err(io::Error::other)
    }
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn route_info(inner: &Inner, peer: &PeerKey, conn: &quinn::Connection) -> RouteInfo {
    let st = inner.state.lock().unwrap();
    let p = st.peers.get(peer);
    let remote = p.and_then(|p| p.selected).unwrap_or_else(|| sock::normalize(conn.remote_address()));
    let path = p.and_then(|p| p.paths.get(&remote));
    let route = path.map(|x| x.route).unwrap_or_else(|| gather::route_kind(CandKind::Host, &remote));
    let mut paths: Vec<_> = p
        .map(|p| p.paths.iter().map(|(a, x)| (*a, x.route, x.rtt.map(|r| r.as_secs_f64() * 1000.0))).collect())
        .unwrap_or_default();
    paths.sort_by_key(|x| x.1);
    RouteInfo {
        peer: peer.short(),
        route,
        label: route.label(),
        remote,
        path_rtt_ms: path.and_then(|x| x.rtt).map(|r| r.as_secs_f64() * 1000.0),
        quic_rtt_ms: conn.rtt().as_secs_f64() * 1000.0,
        paths,
    }
}

impl Node {
    pub async fn bind(id: Identity, trust: Trust, cfg: Config) -> io::Result<Node> {
        let (shared, ctl_rx) = Shared::bind(cfg.port)?;
        // The same keys after a restart: a peer still talking to the program before is told at once that it is gone
        // (stateless reset), instead of finding out by a timeout.
        let secret = ring::hmac::Key::new(ring::hmac::HMAC_SHA256, &id.pkcs8());
        let cid = u64::from_le_bytes(ring::hmac::sign(&secret, b"luma-hop-net connection ids").as_ref()[..8].try_into().unwrap());
        let mut ecfg = quinn::EndpointConfig::new(Arc::new(secret));
        ecfg.cid_generator(move || Box::new(quinn_proto::HashedConnectionIdGenerator::from_key(cid)));
        ecfg.grease_quic_bit(false);
        let endpoint = quinn::Endpoint::new_with_abstract_socket(
            ecfg,
            Some(tls::server(&id, trust.clone(), &cfg)),
            Arc::new(HopSocket(shared.clone())),
            Arc::new(quinn::TokioRuntime),
        )?;
        let inner = Arc::new(Inner { id, trust, cfg, shared, endpoint, state: Mutex::new(State::default()), signal_out: Mutex::new(None), reflector: Mutex::new((None, None)) });
        refresh_host(&inner);
        let w = Arc::downgrade(&inner);
        tokio::spawn(control_loop(w.clone(), ctl_rx));
        tokio::spawn(tick_loop(w.clone()));
        tokio::spawn(watch_loop(w.clone()));
        if inner.cfg.port_mapping {
            let w = w.clone();
            let port = inner.shared.port();
            tokio::spawn(async move {
                if let Some((addr, how)) = gather::port_mapping(port, 3600).await {
                    log::info!("router mapping {addr} by {how}");
                    if let Some(i) = w.upgrade() {
                        i.state.lock().unwrap().mapped = Some(addr);
                    }
                }
            });
        }
        register(&inner);
        Ok(Node { inner })
    }

    /// This device goes: every connection ends now, and the other side hears it instead of waiting for it in vain.
    pub async fn close(&self) {
        self.inner.endpoint.close(0u32.into(), b"gone");
        let _ = tokio::time::timeout(Duration::from_secs(1), self.inner.endpoint.wait_idle()).await;
    }

    pub fn key(&self) -> PeerKey {
        self.inner.id.public()
    }

    pub fn local(&self) -> LocalInfo {
        let st = self.inner.state.lock().unwrap();
        LocalInfo {
            key: self.key().to_hex(),
            port: self.inner.shared.port(),
            candidates: local_candidates(&st),
            mapping: match (st.srflx, st.srflx2) {
                (Some(a), Some(b)) if a == b => "endpoint-independent",
                (Some(_), Some(_)) => "endpoint-dependent",
                _ => "unknown",
            },
        }
    }

    /// Signals for another transport to carry (nearbyd's LAN/BLE control channel, Connect Sync's live
    /// relay): each item is (recipient, sealed signal). Deliver incoming ones with `handle_signal`.
    pub fn signal_channel(&self) -> mpsc::UnboundedReceiver<(PeerKey, Vec<u8>)> {
        let (tx, rx) = mpsc::unbounded_channel();
        *self.inner.signal_out.lock().unwrap() = Some(tx);
        rx
    }

    pub fn handle_signal(&self, signal: &[u8]) {
        on_signal(&self.inner, signal);
    }

    /// Connects to `peer` over the best route that works: LAN, IPv6, hole-punched IPv4, then the relay.
    pub async fn connect(&self, peer: PeerKey) -> io::Result<Conn> {
        let inner = &self.inner;
        if !(inner.trust)(&peer) {
            return Err(io::Error::new(io::ErrorKind::PermissionDenied, "not one of this account's devices"));
        }
        if let Some(c) = self.existing(&peer) {
            return Ok(c);
        }
        let start = Instant::now();
        let changed = {
            let mut st = inner.state.lock().unwrap();
            let p = peer_entry(&mut st, peer);
            p.session = Some(Session { id: keys::random(), key: keys::random(), ticket: keys::random(), initiator: true, started: start, answered: false });
            p.paths.clear();
            p.selected = None;
            p.relay_port = None;
            p.relay_opened = false;
            p.changed.clone()
        };
        send_offer(inner, &peer, "offer");
        // Wait for a working path; give a better route class a moment once one works.
        let mut first_ok: Option<Instant> = None;
        let target = loop {
            let wait = {
                let st = inner.state.lock().unwrap();
                let p = &st.peers[&peer];
                let now = Instant::now();
                let best = best_path(p, now);
                match best {
                    Some((addr, route)) => {
                        let f = *first_ok.get_or_insert(now);
                        if route == RouteKind::Lan || now.duration_since(f) >= BETTER_ROUTE_GRACE {
                            break addr;
                        }
                        BETTER_ROUTE_GRACE.saturating_sub(now.duration_since(f))
                    }
                    None => Duration::from_millis(250),
                }
            };
            let answered = inner.state.lock().unwrap().peers[&peer].session.map(|s| s.answered).unwrap_or(false);
            let relay = inner.cfg.relay && inner.cfg.rendezvous.is_some();
            if answered && !relay && start.elapsed() > DIRECT_GIVE_UP {
                return Err(io::Error::new(io::ErrorKind::HostUnreachable, Unreachable::NoDirectRoute));
            }
            if start.elapsed() > SETUP_TIMEOUT {
                return Err(if answered {
                    io::Error::new(io::ErrorKind::HostUnreachable, Unreachable::NoDirectRoute)
                } else {
                    io::Error::new(io::ErrorKind::TimedOut, Unreachable::NoAnswer)
                });
            }
            let _ = tokio::time::timeout(wait, changed.notified()).await;
        };
        let virt = {
            let mut st = inner.state.lock().unwrap();
            let p = st.peers.get_mut(&peer).unwrap();
            p.selected = Some(target);
            let v = p.virt;
            inner.shared.map.write().unwrap().select(v, target);
            v
        };
        let conn = inner
            .endpoint
            .connect_with(tls::client(&inner.id, peer, &inner.cfg), virt, "luma-hop")
            .map_err(|e| io::Error::other(e.to_string()))?
            .await
            .map_err(|e| io::Error::other(e.to_string()))?;
        inner.state.lock().unwrap().peers.get_mut(&peer).unwrap().conn = Some(conn.clone());
        Ok(Conn { conn, peer, setup: start.elapsed(), node: Arc::downgrade(inner) })
    }

    /// Connects to a known address without the rendezvous (a LAN address from DNS-SD or BLE).
    pub async fn connect_direct(&self, peer: PeerKey, addr: SocketAddr) -> io::Result<Conn> {
        let start = Instant::now();
        let conn = self
            .inner
            .endpoint
            .connect_with(tls::client(&self.inner.id, peer, &self.inner.cfg), addr, "luma-hop")
            .map_err(|e| io::Error::other(e.to_string()))?
            .await
            .map_err(|e| io::Error::other(e.to_string()))?;
        Ok(Conn { conn, peer, setup: start.elapsed(), node: Arc::downgrade(&self.inner) })
    }

    fn existing(&self, peer: &PeerKey) -> Option<Conn> {
        let st = self.inner.state.lock().unwrap();
        let c = st.peers.get(peer)?.conn.clone()?;
        if c.close_reason().is_some() {
            return None;
        }
        Some(Conn { conn: c, peer: *peer, setup: Duration::ZERO, node: Arc::downgrade(&self.inner) })
    }

    /// The next incoming connection from one of the account's devices.
    pub async fn accept(&self) -> Option<Conn> {
        loop {
            let incoming = self.inner.endpoint.accept().await?;
            let start = Instant::now();
            let Ok(conn) = incoming.await else { continue };
            let Some(peer) = tls::peer_key(&conn) else { continue };
            if let Some(p) = self.inner.state.lock().unwrap().peers.get_mut(&peer) {
                p.conn = Some(conn.clone());
            }
            return Some(Conn { conn, peer, setup: start.elapsed(), node: Arc::downgrade(&self.inner) });
        }
    }

    pub fn routes(&self) -> Vec<RouteInfo> {
        let conns: Vec<(PeerKey, quinn::Connection)> = {
            let st = self.inner.state.lock().unwrap();
            st.peers.iter().filter_map(|(k, p)| p.conn.clone().filter(|c| c.close_reason().is_none()).map(|c| (*k, c))).collect()
        };
        conns.iter().map(|(k, c)| route_info(&self.inner, k, c)).collect()
    }

    /// Re-gathers candidates and tells connected peers (call on a network change; the node also polls).
    pub fn network_changed(&self) {
        network_changed(&self.inner);
    }
}

fn peer_entry(st: &mut State, peer: PeerKey) -> &mut Peer {
    let next = &mut st.next_virt;
    st.peers.entry(peer).or_insert_with(|| {
        *next += 1;
        Peer {
            virt: sock::virtual_addr(*next),
            session: None,
            paths: HashMap::new(),
            selected: None,
            relay_port: None,
            relay_opened: false,
            conn: None,
            changed: Arc::new(Notify::new()),
            last_offer: None,
        }
    })
}

fn best_path(p: &Peer, now: Instant) -> Option<(SocketAddr, RouteKind)> {
    p.paths
        .iter()
        .filter(|(_, x)| x.alive(now))
        .min_by_key(|(_, x)| (x.route, x.rtt.unwrap_or(Duration::from_secs(9))))
        .map(|(a, x)| (*a, x.route))
}

fn local_candidates(st: &State) -> Vec<Candidate> {
    let mut v = st.host.clone();
    for (a, k) in [(st.mapped, CandKind::Mapped), (st.srflx, CandKind::Srflx), (st.srflx2, CandKind::Srflx)] {
        if let Some(a) = a {
            let c = Candidate { addr: a, kind: k };
            if !v.iter().any(|x| x.addr == a) {
                v.push(c);
            }
        }
    }
    v.truncate(MAX_CANDIDATES);
    v
}

fn refresh_host(inner: &Inner) -> bool {
    let host = gather::host_candidates(inner.shared.port(), MAX_CANDIDATES);
    let mut st = inner.state.lock().unwrap();
    let changed = st.host != host;
    st.host = host;
    changed
}

fn register(inner: &Inner) {
    let Some(rv) = inner.cfg.rendezvous else {
        // No rendezvous: ask the reflector on both ports (the second tells symmetric NAT apart).
        let Some(refl) = inner.reflector.lock().unwrap().0 else { return };
        let (tx1, tx2) = (keys::random(), keys::random());
        {
            let mut st = inner.state.lock().unwrap();
            st.pending.insert(tx1, Pending::Reflect1);
            st.pending.insert(tx2, Pending::Reflect2);
        }
        inner.shared.send_raw(refl, &stun::binding_request(tx1));
        inner.shared.send_raw(SocketAddr::new(refl.ip(), refl.port() + 1), &stun::binding_request(tx2));
        return;
    };
    let tx = keys::random();
    let m = Msg::new(stun::REGISTER, stun::CLASS_REQUEST, tx)
        .with(stun::ATTR_KEY, inner.id.public().0.to_vec())
        .with(stun::ATTR_ACCOUNT, inner.cfg.account.to_vec())
        .with(stun::ATTR_TIME, now_ms().to_be_bytes().to_vec());
    let m = sign_msg(&inner.id, REGISTER_CONTEXT, m);
    let tx2 = keys::random();
    {
        let mut st = inner.state.lock().unwrap();
        st.pending.insert(tx, Pending::Register);
        st.pending.insert(tx2, Pending::Reflect2);
    }
    log::debug!("register {} with {rv} from port {}", inner.id.public(), inner.shared.port());
    inner.shared.send_raw(rv, &m.encode());
    // A second reflector port tells endpoint-independent mapping from symmetric NAT.
    let alt = SocketAddr::new(rv.ip(), rv.port() + 1);
    inner.shared.send_raw(alt, &stun::binding_request(tx2));
}

pub fn sign_msg(id: &Identity, context: &[u8], m: Msg) -> Msg {
    let mut signed = context.to_vec();
    signed.extend_from_slice(&m.signed_bytes());
    let sig = id.sign(&signed);
    m.with(stun::ATTR_SIG, sig.to_vec())
}

pub fn verify_msg(key: &PeerKey, context: &[u8], m: &Msg) -> bool {
    let Some(sig) = m.get(stun::ATTR_SIG) else { return false };
    let mut signed = context.to_vec();
    signed.extend_from_slice(&m.signed_bytes());
    keys::verify(key, &signed, sig)
}

fn send_offer(inner: &Inner, peer: &PeerKey, kind: &str) {
    let (offer, cands) = {
        let mut st = inner.state.lock().unwrap();
        let cands = if inner.cfg.direct { local_candidates(&st) } else { Vec::new() };
        let Some(p) = st.peers.get_mut(peer) else { return };
        let Some(s) = p.session else { return };
        p.last_offer = Some(Instant::now());
        (
            Offer { v: 1, account: hex::encode(inner.cfg.account), nonce: hex::encode(keys::random::<16>()), expires_ms: now_ms() + SIGNAL_MAX_AGE_MS, kind: kind.into(), session: hex::encode(s.id), key: hex::encode(s.key), ticket: hex::encode(s.ticket), time_ms: now_ms(), cands: cands.clone() },
            cands,
        )
    };
    log::debug!("{kind} to {peer}: {} candidates", cands.len());
    let Ok(pt) = serde_json::to_vec(&offer) else { return };
    let Some(sealed) = keys::seal_signal(&inner.id, peer, &pt) else { return };
    if let Some(rv) = inner.cfg.rendezvous {
        let m = Msg::new(stun::SIGNAL, stun::CLASS_INDICATION, keys::random()).with(stun::ATTR_PAYLOAD, sealed.clone());
        inner.shared.send_raw(rv, &m.encode());
    }
    if let Some(tx) = inner.signal_out.lock().unwrap().as_ref() {
        let _ = tx.send((*peer, sealed));
    }
}

fn on_signal(inner: &Inner, signal: &[u8]) {
    let Some((from, pt)) = keys::open_signal(&inner.id, signal) else { return };
    if !(inner.trust)(&from) {
        log::warn!("signal from {from}, not one of this account's devices");
        return;
    }
    let Ok(o) = serde_json::from_slice::<Offer>(&pt) else { return };
    // security.md N-1: right account, fresh (skew and expiry at most 60 s), nonce not seen before.
    let now = now_ms();
    if o.v != 1 || o.account != hex::encode(inner.cfg.account) || now.abs_diff(o.time_ms) > SIGNAL_MAX_AGE_MS || o.expires_ms < now || o.expires_ms > o.time_ms + SIGNAL_MAX_AGE_MS {
        log::warn!("stale or foreign signal from {from} refused");
        return;
    }
    {
        let mut st = inner.state.lock().unwrap();
        st.nonces.retain(|_, exp| *exp >= now);
        if st.nonces.insert(o.nonce.clone(), o.expires_ms).is_some() || o.nonce.len() != 32 {
            log::warn!("replayed signal from {from} refused");
            return;
        }
    }
    let (Ok(id), Ok(key), Ok(ticket)) = (hex::decode(&o.session), hex::decode(&o.key), hex::decode(&o.ticket)) else { return };
    let (Ok(id), Ok(key), Ok(ticket)) = (<[u8; 16]>::try_from(id), <[u8; 32]>::try_from(key), <[u8; 16]>::try_from(ticket)) else { return };
    let reply = {
        let mut st = inner.state.lock().unwrap();
        let p = peer_entry(&mut st, from);
        let same = p.session.map(|s| s.id == id).unwrap_or(false);
        let mut reply = None;
        match o.kind.as_str() {
            "offer" => {
                if !same {
                    p.session = Some(Session { id, key, ticket, initiator: false, started: Instant::now(), answered: true });
                    p.paths.clear();
                    p.selected = None;
                    p.relay_port = None;
                    p.relay_opened = false;
                }
                reply = Some("answer");
            }
            "answer" if same => {
                if let Some(s) = p.session.as_mut() {
                    s.answered = true;
                }
            }
            "update" if same => {
                // The peer left a network: its LAN addresses that are gone are dead now, not in 3.5 s.
                let listed: Vec<SocketAddr> = o.cands.iter().map(|c| c.addr).collect();
                let now = Instant::now();
                for (a, path) in p.paths.iter_mut() {
                    if path.route == RouteKind::Lan && !listed.contains(a) {
                        path.last_ok = now.checked_sub(Duration::from_secs(3600));
                    }
                }
                reselect(inner, p);
            }
            _ => return,
        }
        let now = Instant::now();
        for c in o.cands.iter().take(MAX_CANDIDATES) {
            if !inner.cfg.direct || c.kind == CandKind::Relay || sock::is_virtual(&c.addr) || c.addr.port() == 0 {
                continue;
            }
            p.paths.entry(c.addr).or_insert(Path { route: gather::route_kind(c.kind, &c.addr), rtt: None, last_ok: None, sent: 0, lost: 0, next: now });
        }
        p.changed.notify_waiters();
        reply
    };
    if let Some(kind) = reply {
        send_offer(inner, &from, kind);
    }
}

fn send_check(inner: &Inner, st: &mut State, peer: PeerKey, addr: SocketAddr) {
    let Some(p) = st.peers.get(&peer) else { return };
    let Some(s) = p.session else { return };
    let tx = keys::random();
    let m = Msg::new(stun::CHECK, stun::CLASS_REQUEST, tx).with(stun::ATTR_SESSION, s.id.to_vec()).with(stun::ATTR_KEY, inner.id.public().0.to_vec()).add_mac(&s.key);
    st.pending.insert(tx, Pending::Check { peer, addr, sent: Instant::now() });
    inner.shared.send_raw(addr, &m.encode());
}

fn on_control(inner: &Inner, from: SocketAddr, bytes: &[u8]) {
    let Some(m) = Msg::decode(bytes) else { return };
    let rv = inner.cfg.rendezvous;
    match (m.method, m.class) {
        (stun::SIGNAL, stun::CLASS_INDICATION) if Some(from) == rv => {
            if let Some(p) = m.get(stun::ATTR_PAYLOAD) {
                on_signal(inner, p);
            }
        }
        (stun::CHECK, stun::CLASS_REQUEST) => on_check_request(inner, from, &m),
        (_, stun::CLASS_SUCCESS) | (_, stun::CLASS_ERROR) => on_response(inner, from, &m),
        _ => {}
    }
}

fn on_check_request(inner: &Inner, from: SocketAddr, m: &Msg) {
    let (Some(sid), Some(k)) = (m.get(stun::ATTR_SESSION), m.get32(stun::ATTR_KEY)) else { return };
    let peer = PeerKey(k);
    let mut st = inner.state.lock().unwrap();
    let Some(p) = st.peers.get_mut(&peer) else { return };
    let Some(s) = p.session else { return };
    if s.id[..] != *sid || !m.check_mac(&s.key) {
        return;
    }
    let relay = rv_relay(inner, p, from);
    if !relay && !inner.cfg.direct {
        return;
    }
    let now = Instant::now();
    let fresh = !p.paths.contains_key(&from);
    p.paths.entry(from).or_insert(Path {
        route: if relay { RouteKind::Relay } else { gather::route_kind(CandKind::Prflx, &from) },
        rtt: None,
        last_ok: None,
        sent: 0,
        lost: 0,
        next: now,
    });
    let virt = p.virt;
    // The answering side has no route yet: a checked address that reaches us is good enough to answer the
    // QUIC handshake on until its own checks pick the best one (else the first flight is dropped).
    let answering = !s.initiator && p.selected.is_none();
    if answering {
        p.selected = Some(from);
        inner.shared.map.write().unwrap().select(virt, from);
    } else {
        inner.shared.map.write().unwrap().add(virt, from);
    }
    let resp = Msg::new(stun::CHECK, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_SESSION, s.id.to_vec()).with(stun::ATTR_XOR_MAPPED, stun::xor_addr(from, &m.txid)).add_mac(&s.key);
    inner.shared.send_raw(from, &resp.encode());
    if fresh {
        // Triggered check: a peer-reflexive address (symmetric NAT on the other side) is checked back at once.
        send_check(inner, &mut st, peer, from);
    }
}

fn rv_relay(inner: &Inner, p: &Peer, addr: SocketAddr) -> bool {
    match (inner.cfg.rendezvous, p.relay_port) {
        (Some(rv), Some(port)) => addr == SocketAddr::new(rv.ip(), port),
        _ => false,
    }
}

fn on_response(inner: &Inner, from: SocketAddr, m: &Msg) {
    let mut st = inner.state.lock().unwrap();
    let Some(pending) = st.pending.remove(&m.txid) else { return };
    if m.class == stun::CLASS_ERROR {
        let why = m.get(stun::ATTR_ERROR).map(|v| String::from_utf8_lossy(v.get(4..).unwrap_or_default()).into_owned()).unwrap_or_default();
        log::warn!("{from} refused method {:#06x}: {why}", m.method);
    }
    match pending {
        Pending::Register => {
            if m.class == stun::CLASS_SUCCESS {
                if let Some(a) = m.get(stun::ATTR_XOR_MAPPED).and_then(|v| stun::parse_xor_addr(v, &m.txid)) {
                    if st.srflx != Some(a) {
                        log::info!("reflexive address {a}");
                    }
                    st.srflx = Some(a);
                    st.registered = Some(Instant::now());
                }
            } else {
                log::warn!("rendezvous refused registration");
            }
        }
        Pending::Reflect1 => {
            if let Some(a) = m.get(stun::ATTR_XOR_MAPPED).and_then(|v| stun::parse_xor_addr(v, &m.txid)) {
                if st.srflx != Some(a) {
                    log::info!("reflexive address {a}");
                }
                st.srflx = Some(a);
                st.registered = Some(Instant::now());
            }
        }
        Pending::Reflect2 => {
            st.srflx2 = m.get(stun::ATTR_XOR_MAPPED).and_then(|v| stun::parse_xor_addr(v, &m.txid));
        }
        Pending::Check { peer, addr, sent } => {
            if from != addr || m.class != stun::CLASS_SUCCESS {
                return;
            }
            let Some(p) = st.peers.get_mut(&peer) else { return };
            let Some(s) = p.session else { return };
            if !m.check_mac(&s.key) {
                return;
            }
            let rtt = sent.elapsed();
            let relay = rv_relay(inner, p, addr);
            let Some(path) = p.paths.get_mut(&addr) else { return };
            if relay {
                path.route = RouteKind::Relay;
            }
            let first = path.last_ok.is_none();
            path.rtt = Some(match path.rtt {
                Some(old) => (old * 3 + rtt) / 4,
                None => rtt,
            });
            path.last_ok = Some(Instant::now());
            path.lost = 0;
            let virt = p.virt;
            inner.shared.map.write().unwrap().add(virt, addr);
            if first {
                log::info!("path to {peer} via {addr} ({:?}) works, {:.1} ms", path.route, rtt.as_secs_f64() * 1000.0);
            }
            reselect(inner, p);
            p.changed.notify_waiters();
        }
        Pending::RelayOpen { peer } => {
            log::debug!("relay open answer: {:?}", m.get(stun::ATTR_PORT));
            let Some(port) = m.get(stun::ATTR_PORT).filter(|v| v.len() == 2).map(|v| u16::from_be_bytes([v[0], v[1]])) else { return };
            let Some(rv) = inner.cfg.rendezvous else { return };
            let Some(p) = st.peers.get_mut(&peer) else { return };
            let Some(s) = p.session else { return };
            p.relay_port = Some(port);
            let raddr = SocketAddr::new(rv.ip(), port);
            let now = Instant::now();
            p.paths.entry(raddr).or_insert(Path { route: RouteKind::Relay, rtt: None, last_ok: None, sent: 0, lost: 0, next: now + Duration::from_millis(100) });
            let tx = keys::random();
            st.pending.insert(tx, Pending::RelayBind);
            let bind = relay_msg(inner, stun::RELAY_BIND, tx, &s.ticket);
            inner.shared.send_raw(raddr, &bind.encode());
        }
        Pending::RelayBind => log::debug!("relay bound via {from}"),
    }
}

fn relay_msg(inner: &Inner, method: u16, tx: [u8; 12], ticket: &[u8; 16]) -> Msg {
    let m = Msg::new(method, stun::CLASS_REQUEST, tx)
        .with(stun::ATTR_KEY, inner.id.public().0.to_vec())
        .with(stun::ATTR_ACCOUNT, inner.cfg.account.to_vec())
        .with(stun::ATTR_TICKET, ticket.to_vec())
        .with(stun::ATTR_TIME, now_ms().to_be_bytes().to_vec());
    sign_msg(&inner.id, RELAY_CONTEXT, m)
}

/// Points the device's virtual address at its best live path (the route switch).
fn reselect(inner: &Inner, p: &mut Peer) {
    let now = Instant::now();
    let best = best_path(p, now);
    let Some((addr, route)) = best else { return };
    if let Some(cur) = p.selected {
        if cur == addr {
            return;
        }
        // Stay on a live path of the same class unless the new one is clearly faster.
        if let Some(c) = p.paths.get(&cur) {
            if c.alive(now) && c.route == route {
                let (a, b) = (c.rtt.unwrap_or_default(), p.paths[&addr].rtt.unwrap_or_default());
                if b + Duration::from_millis(5) >= a {
                    return;
                }
            }
        }
        log::info!("route switch {} -> {addr} ({route:?})", cur);
    }
    // Before dialling, only the side that answered selects on its own; the dialler picks in connect().
    let dialler_waiting = p.session.map(|s| s.initiator).unwrap_or(false) && p.conn.is_none();
    if dialler_waiting {
        return;
    }
    p.selected = Some(addr);
    inner.shared.map.write().unwrap().select(p.virt, addr);
}

async fn control_loop(w: Weak<Inner>, mut rx: mpsc::UnboundedReceiver<sock::Control>) {
    while let Some((from, bytes)) = rx.recv().await {
        let Some(inner) = w.upgrade() else { return };
        on_control(&inner, from, &bytes);
    }
}

/// Checks: every 100 ms per path for the first three seconds of a session, then every second on each known
/// path (liveness, RTT, route switching). Also resends unanswered offers and opens the relay when needed.
async fn tick_loop(w: Weak<Inner>) {
    let mut last_register = Instant::now();
    loop {
        tokio::time::sleep(Duration::from_millis(50)).await;
        let Some(inner) = w.upgrade() else { return };
        let now = Instant::now();
        // Every 20 s once registered; every second until the rendezvous has answered (a lost first
        // registration would otherwise leave this device unreachable for 20 s).
        let registered = inner.state.lock().unwrap().registered.map(|t| now.duration_since(t) < REGISTER_EVERY + Duration::from_secs(5)).unwrap_or(false);
        let every = if registered { REGISTER_EVERY } else { Duration::from_secs(1) };
        if inner.cfg.rendezvous.is_none() {
            if let Some(name) = inner.cfg.reflector.clone() {
                let mut r = inner.reflector.lock().unwrap();
                let due = match r.1 {
                    None => true,
                    Some(t) => now.duration_since(t) > if r.0.is_some() { REFLECTOR_LOOKUP_EVERY } else { REFLECTOR_RETRY },
                };
                if due {
                    r.1 = Some(now);
                    let w2 = w.clone();
                    tokio::spawn(async move {
                        let found = tokio::net::lookup_host(name.as_str()).await.ok().map(|a| a.collect::<Vec<_>>()).unwrap_or_default();
                        // IPv4 first: the reflexive IPv4 address is the one hole punching needs.
                        let pick = found.iter().find(|a| a.is_ipv4()).or(found.first()).copied();
                        let Some(inner) = w2.upgrade() else { return };
                        let fresh = {
                            let mut r = inner.reflector.lock().unwrap();
                            let fresh = pick.is_some() && r.0 != pick;
                            if pick.is_some() {
                                r.0 = pick;
                            }
                            fresh
                        };
                        if fresh {
                            register(&inner);
                        }
                    });
                }
            }
        }
        if now.duration_since(last_register) > every {
            last_register = now;
            register(&inner);
        }
        let mut resend = Vec::new();
        let mut relay_open = Vec::new();
        {
            let mut guard = inner.state.lock().unwrap();
            let st = &mut *guard;
            // Expire unanswered requests and count losses.
            let mut lost = Vec::new();
            st.pending.retain(|_, p| match p {
                Pending::Check { peer, addr, sent } if now.duration_since(*sent) > Duration::from_secs(3) => {
                    lost.push((*peer, *addr));
                    false
                }
                Pending::Check { .. } => true,
                _ => true,
            });
            for (peer, addr) in lost {
                if let Some(path) = st.peers.get_mut(&peer).and_then(|p| p.paths.get_mut(&addr)) {
                    path.lost += 1;
                }
            }
            let keys: Vec<PeerKey> = st.peers.keys().copied().collect();
            for k in keys {
                let (checks, peer_resend, open) = {
                    let p = st.peers.get_mut(&k).unwrap();
                    let Some(s) = p.session else { continue };
                    let age = now.duration_since(s.started);
                    if p.conn.as_ref().map(|c| c.close_reason().is_some()).unwrap_or(false) {
                        p.conn = None;
                    }
                    // A session with no connection after the setup window has ended.
                    if p.conn.is_none() && age > SETUP_TIMEOUT + Duration::from_secs(5) {
                        p.session = None;
                        let v = p.virt;
                        p.paths.clear();
                        p.selected = None;
                        inner.shared.map.write().unwrap().forget(v);
                        continue;
                    }
                    let interval = if age < Duration::from_secs(3) { Duration::from_millis(100) } else if age < Duration::from_secs(10) { Duration::from_millis(500) } else { Duration::from_secs(1) };
                    let mut checks = Vec::new();
                    for (addr, path) in p.paths.iter_mut() {
                        // A path that never answered stops being probed after the setup window.
                        if path.last_ok.is_none() && age > SETUP_TIMEOUT {
                            continue;
                        }
                        if now >= path.next {
                            path.next = now + interval;
                            path.sent += 1;
                            checks.push(*addr);
                        }
                    }
                    let had = p.selected;
                    reselect(&inner, p);
                    if had.is_some() && had == p.selected && !p.selected.map(|a| p.paths[&a].alive(now)).unwrap_or(true) {
                        // The selected path is dead and nothing else is live: keep it, QUIC will retry.
                        log::debug!("no live path to {k}");
                    }
                    let resend = s.initiator && !s.answered && p.last_offer.map(|t| now.duration_since(t) > Duration::from_secs(1)).unwrap_or(true) && age < SETUP_TIMEOUT;
                    let direct_live = p.paths.values().any(|x| x.alive(now) && x.route != RouteKind::Relay);
                    let open = inner.cfg.relay && inner.cfg.rendezvous.is_some() && !p.relay_opened && !direct_live && age > RELAY_AFTER;
                    if open {
                        p.relay_opened = true;
                    }
                    (checks, resend, open)
                };
                for a in checks {
                    send_check(&inner, st, k, a);
                }
                if peer_resend {
                    resend.push(k);
                }
                if open {
                    relay_open.push(k);
                }
            }
        }
        for k in resend {
            send_offer(&inner, &k, "offer");
        }
        for k in relay_open {
            open_relay(&inner, k);
        }
    }
}

fn open_relay(inner: &Inner, peer: PeerKey) {
    let Some(rv) = inner.cfg.rendezvous else { return };
    let mut st = inner.state.lock().unwrap();
    let Some(s) = st.peers.get(&peer).and_then(|p| p.session) else { return };
    let tx = keys::random();
    st.pending.insert(tx, Pending::RelayOpen { peer });
    log::info!("no direct path to {peer} yet; opening the relay");
    inner.shared.send_raw(rv, &relay_msg(inner, stun::RELAY_OPEN, tx, &s.ticket).encode());
}

fn network_changed(inner: &Inner) {
    refresh_host(inner);
    // Look the reflector up again on the new network (the next tick does it).
    inner.reflector.lock().unwrap().1 = None;
    register(inner);
    let peers: Vec<PeerKey> = {
        let mut st = inner.state.lock().unwrap();
        let now = Instant::now();
        let host: Vec<SocketAddr> = st.host.iter().map(|c| c.addr).collect();
        let mut out = Vec::new();
        for (k, p) in st.peers.iter_mut().filter(|(_, p)| p.session.is_some() && p.conn.is_some()) {
            for (a, path) in p.paths.iter_mut() {
                // Probe every path again at once; a LAN path on a prefix this device left is dead.
                path.next = now;
                if path.route == RouteKind::Lan && !host.iter().any(|h| same_prefix(h, a)) {
                    path.last_ok = now.checked_sub(Duration::from_secs(3600));
                }
            }
            reselect(inner, p);
            out.push(*k);
        }
        out
    };
    for k in &peers {
        send_offer(inner, k, "update");
    }
}

fn same_prefix(a: &SocketAddr, b: &SocketAddr) -> bool {
    match (a.ip(), b.ip()) {
        (std::net::IpAddr::V4(x), std::net::IpAddr::V4(y)) => x.octets()[..3] == y.octets()[..3],
        (std::net::IpAddr::V6(x), std::net::IpAddr::V6(y)) => x.segments()[..4] == y.segments()[..4],
        _ => false,
    }
}

/// Polls interface addresses every second: on a change, re-gather and tell connected peers (route switch).
async fn watch_loop(w: Weak<Inner>) {
    let mut srflx = None;
    loop {
        tokio::time::sleep(Duration::from_secs(1)).await;
        let Some(inner) = w.upgrade() else { return };
        let changed = refresh_host(&inner);
        let s = inner.state.lock().unwrap().srflx;
        if changed {
            log::info!("network change: {:?}", inner.state.lock().unwrap().host);
            network_changed(&inner);
        } else if s != srflx && srflx.is_some() {
            log::info!("public address changed to {s:?}");
            let peers: Vec<PeerKey> = inner.state.lock().unwrap().peers.iter().filter(|(_, p)| p.conn.is_some()).map(|(k, _)| *k).collect();
            for k in &peers {
                send_offer(&inner, k, "update");
            }
        }
        srflx = s;
    }
}
