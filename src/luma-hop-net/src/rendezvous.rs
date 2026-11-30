// SPDX-License-Identifier: Apache-2.0
//! The minimal rendezvous: a reflector (STUN Binding on two ports), a mailbox that forwards sealed signals
//! between registered devices of one account, and a relay that pairs two devices on a ticket and forwards
//! their QUIC datagrams. It holds no keys, stores nothing on disk and can read no signal or packet: signals
//! are sealed to the recipient's transport key and relayed packets are QUIC between the two devices.
use crate::keys::{self, PeerKey};
use crate::node::verify_msg;
use crate::stun::{self, Msg};
use std::collections::HashMap;
use std::io;
use std::net::{IpAddr, SocketAddr};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::net::UdpSocket;

const MAX_SKEW_MS: u64 = 120_000;
const MAILBOX_TTL: Duration = Duration::from_secs(90);
const RELAY_IDLE: Duration = Duration::from_secs(60);

/// Whether `key` is a device of `account`. Tests use a file; production asks the Hub.
pub type Admit = Arc<dyn Fn(&[u8; 32], &PeerKey) -> bool + Send + Sync>;

pub struct RvConfig {
    pub listen: SocketAddr,
    pub admit: Admit,
    pub relay_ports: (u16, u16),
    /// Bytes a second per relay session (ADR-054: 4 MB/s per connection).
    pub relay_rate: u64,
}

struct Mailbox {
    addr: SocketAddr,
    account: [u8; 32],
    seen: Instant,
    time_ms: u64,
    tokens: f64,
    at: Instant,
}

struct RelaySession {
    port: u16,
    account: [u8; 32],
    keys: Vec<PeerKey>,
    seen: Instant,
}

#[derive(Default)]
struct RvState {
    mail: HashMap<PeerKey, Mailbox>,
    relays: HashMap<[u8; 16], RelaySession>,
    ports_in_use: std::collections::HashSet<u16>,
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn fresh(m: &Msg) -> Option<u64> {
    let t = u64::from_be_bytes(m.get(stun::ATTR_TIME)?.try_into().ok()?);
    (now_ms().abs_diff(t) <= MAX_SKEW_MS).then_some(t)
}

pub fn parse_admit_file(text: &str) -> Admit {
    let mut map: HashMap<[u8; 32], Option<Vec<PeerKey>>> = HashMap::new();
    for line in text.lines() {
        let f: Vec<&str> = line.split_whitespace().collect();
        if f.len() != 2 || f[0].starts_with('#') {
            continue;
        }
        let Ok(Ok(acct)) = hex::decode(f[0]).map(<[u8; 32]>::try_from) else { continue };
        let e = map.entry(acct).or_insert_with(|| Some(Vec::new()));
        if f[1] == "*" {
            *e = None;
        } else if let (Some(list), Some(k)) = (e.as_mut(), PeerKey::from_hex(f[1])) {
            list.push(k);
        }
    }
    Arc::new(move |a, k| match map.get(a) {
        Some(None) => true,
        Some(Some(list)) => list.contains(k),
        None => false,
    })
}

pub async fn run(cfg: RvConfig) -> io::Result<()> {
    let main = Arc::new(bind(cfg.listen).await?);
    let alt = bind(SocketAddr::new(cfg.listen.ip(), cfg.listen.port() + 1)).await?;
    log::info!("rendezvous on {} and {}", main.local_addr()?, alt.local_addr()?);
    let state = Arc::new(Mutex::new(RvState::default()));
    tokio::spawn(async move {
        let mut buf = vec![0u8; 2048];
        while let Ok((n, from)) = alt.recv_from(&mut buf).await {
            if let Some(r) = binding_response(&buf[..n], from) {
                let _ = alt.send_to(&r, from).await;
            }
        }
    });
    let cfg = Arc::new(cfg);
    let mut buf = vec![0u8; 2048];
    loop {
        let (n, from) = match main.recv_from(&mut buf).await {
            Ok(x) => x,
            Err(_) => continue,
        };
        let from = crate::sock::normalize(from);
        let Some(m) = Msg::decode(&buf[..n]) else { continue };
        log::debug!("rendezvous: method {:#06x} class {:#06x} from {from}", m.method, m.class);
        let reply = handle(&cfg, &state, &main, from, &m).await;
        if let Some(r) = reply {
            let _ = main.send_to(&r.encode(), from).await;
        }
    }
}

// Reflector-only limits: answers a second per source (an IPv4 address or an IPv6 /64), its burst, all
// sources together, and how many sources are tracked at once (about 3 MB at the cap).
const SOURCE_RATE: f32 = 5.0;
const SOURCE_BURST: f32 = 20.0;
const GLOBAL_RATE: f64 = 2000.0;
const MAX_SOURCES: usize = 65_536;
const COUNTERS_EVERY: Duration = Duration::from_secs(3600);

/// Per-source and global token buckets for the reflector.
pub struct Limiter {
    per: HashMap<IpAddr, (f32, Instant)>,
    global: f64,
    at: Instant,
}

impl Default for Limiter {
    fn default() -> Self {
        Limiter { per: HashMap::new(), global: GLOBAL_RATE, at: Instant::now() }
    }
}

impl Limiter {
    fn source(ip: IpAddr) -> IpAddr {
        match ip {
            IpAddr::V6(v6) if v6.to_ipv4_mapped().is_none() => {
                let s = v6.segments();
                IpAddr::V6(std::net::Ipv6Addr::new(s[0], s[1], s[2], s[3], 0, 0, 0, 0))
            }
            IpAddr::V6(v6) => IpAddr::V4(v6.to_ipv4_mapped().unwrap()),
            v4 => v4,
        }
    }

    /// Whether one more answer to `ip` is allowed now.
    pub fn allow(&mut self, ip: IpAddr, now: Instant) -> bool {
        self.global = (self.global + now.duration_since(self.at).as_secs_f64() * GLOBAL_RATE).min(GLOBAL_RATE);
        self.at = now;
        if self.global < 1.0 {
            return false;
        }
        let ip = Self::source(ip);
        if !self.per.contains_key(&ip) && self.per.len() >= MAX_SOURCES {
            self.prune(now);
            if self.per.len() >= MAX_SOURCES {
                return false;
            }
        }
        let e = self.per.entry(ip).or_insert((SOURCE_BURST, now));
        e.0 = (e.0 + now.duration_since(e.1).as_secs_f32() * SOURCE_RATE).min(SOURCE_BURST);
        e.1 = now;
        if e.0 < 1.0 {
            return false;
        }
        e.0 -= 1.0;
        self.global -= 1.0;
        true
    }

    /// Forgets sources whose bucket is full again (idle for a whole burst).
    pub fn prune(&mut self, now: Instant) {
        let full = Duration::from_secs_f32(SOURCE_BURST / SOURCE_RATE);
        self.per.retain(|_, (_, t)| now.duration_since(*t) < full);
    }
}

#[derive(Default)]
struct Counters {
    answered: AtomicU64,
    limited: AtomicU64,
    short: AtomicU64,
    ignored: AtomicU64,
}

/// A reflector and nothing else (`--reflector-only`): STUN Binding on the listen port and the next one.
/// No mailbox, no relay, no admission list. Abuse limits: a request shorter than its answer gets none (no
/// byte amplification; Luma clients pad theirs, `stun::binding_request`), each source gets `SOURCE_RATE`
/// answers a second (burst `SOURCE_BURST`), all sources together `GLOBAL_RATE`. It never logs an address,
/// only hourly totals.
pub async fn run_reflector(listen: SocketAddr) -> io::Result<()> {
    let main = bind(listen).await?;
    let alt = bind(SocketAddr::new(listen.ip(), listen.port() + 1)).await?;
    log::info!("reflector on ports {} and {}", listen.port(), listen.port() + 1);
    let lim = Arc::new(Mutex::new(Limiter::default()));
    let c = Arc::new(Counters::default());
    let (lim2, c2) = (lim.clone(), c.clone());
    tokio::spawn(async move {
        let mut every = tokio::time::interval(COUNTERS_EVERY);
        every.tick().await;
        loop {
            every.tick().await;
            let sources = {
                let mut l = lim2.lock().unwrap();
                l.prune(Instant::now());
                l.per.len()
            };
            log::info!(
                "last hour: answered {}, rate-limited {}, shorter than the answer {}, not a Binding request {}; sources tracked {sources}",
                c2.answered.swap(0, Relaxed),
                c2.limited.swap(0, Relaxed),
                c2.short.swap(0, Relaxed),
                c2.ignored.swap(0, Relaxed)
            );
        }
    });
    tokio::spawn(reflect(alt, lim.clone(), c.clone()));
    reflect(main, lim, c).await;
    Ok(())
}

async fn reflect(sock: UdpSocket, lim: Arc<Mutex<Limiter>>, c: Arc<Counters>) {
    let mut buf = [0u8; 576];
    loop {
        let Ok((n, from)) = sock.recv_from(&mut buf).await else { continue };
        let Some(r) = binding_response(&buf[..n], from) else {
            c.ignored.fetch_add(1, Relaxed);
            continue;
        };
        if r.len() > n {
            c.short.fetch_add(1, Relaxed);
            continue;
        }
        if !lim.lock().unwrap().allow(from.ip(), Instant::now()) {
            c.limited.fetch_add(1, Relaxed);
            continue;
        }
        c.answered.fetch_add(1, Relaxed);
        let _ = sock.send_to(&r, from).await;
    }
}

async fn bind(addr: SocketAddr) -> io::Result<UdpSocket> {
    UdpSocket::from_std(bind_std(addr)?)
}

fn bind_std(addr: SocketAddr) -> io::Result<std::net::UdpSocket> {
    use socket2::{Domain, Protocol, Socket, Type};
    let s = Socket::new(if addr.is_ipv6() { Domain::IPV6 } else { Domain::IPV4 }, Type::DGRAM, Some(Protocol::UDP))?;
    if addr.is_ipv6() {
        let _ = s.set_only_v6(false);
    }
    s.set_nonblocking(true)?;
    s.bind(&addr.into())?;
    Ok(s.into())
}

fn binding_response(b: &[u8], from: SocketAddr) -> Option<Vec<u8>> {
    let m = Msg::decode(b)?;
    if m.method != stun::BINDING || m.class != stun::CLASS_REQUEST {
        return None;
    }
    let from = crate::sock::normalize(from);
    Some(Msg::new(stun::BINDING, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_XOR_MAPPED, stun::xor_addr(from, &m.txid)).encode())
}

fn error(m: &Msg, code: u16, why: &str) -> Msg {
    let mut v = vec![0, 0, (code / 100) as u8, (code % 100) as u8];
    v.extend_from_slice(why.as_bytes());
    Msg::new(m.method, stun::CLASS_ERROR, m.txid).with(stun::ATTR_ERROR, v)
}

async fn handle(cfg: &Arc<RvConfig>, state: &Arc<Mutex<RvState>>, sock: &Arc<UdpSocket>, from: SocketAddr, m: &Msg) -> Option<Msg> {
    match (m.method, m.class) {
        (stun::BINDING, stun::CLASS_REQUEST) if m.encode().len() < stun::MAX_BINDING_ANSWER => None,
        (stun::BINDING, stun::CLASS_REQUEST) => Some(Msg::new(stun::BINDING, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_XOR_MAPPED, stun::xor_addr(from, &m.txid))),
        (stun::REGISTER, stun::CLASS_REQUEST) => {
            let key = PeerKey(m.get32(stun::ATTR_KEY)?);
            let account = m.get32(stun::ATTR_ACCOUNT)?;
            let Some(t) = fresh(m) else { return Some(error(m, 401, "stale")) };
            if !verify_msg(&key, b"luma-hop-register-v1", m) || !(cfg.admit)(&account, &key) {
                return Some(error(m, 403, "not admitted"));
            }
            let mut st = state.lock().unwrap();
            let now = Instant::now();
            st.mail.retain(|_, b| now.duration_since(b.seen) < MAILBOX_TTL);
            if let Some(b) = st.mail.get(&key) {
                // Replays of an older registration can't move the mailbox.
                if t <= b.time_ms {
                    return Some(error(m, 409, "replayed"));
                }
            }
            let tokens = st.mail.get(&key).map(|b| b.tokens).unwrap_or(20.0);
            st.mail.insert(key, Mailbox { addr: from, account, seen: now, time_ms: t, tokens, at: now });
            Some(Msg::new(stun::REGISTER, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_XOR_MAPPED, stun::xor_addr(from, &m.txid)))
        }
        (stun::SIGNAL, stun::CLASS_INDICATION) => {
            let payload = m.get(stun::ATTR_PAYLOAD)?;
            let (src, dst) = keys::signal_route(payload)?;
            let to = {
                let mut st = state.lock().unwrap();
                let now = Instant::now();
                let s = st.mail.get_mut(&src)?;
                // Only from the sender's registered address, ten signals a second, burst twenty.
                if s.addr != from {
                    return None;
                }
                s.tokens = (s.tokens + now.duration_since(s.at).as_secs_f64() * 10.0).min(20.0);
                s.at = now;
                if s.tokens < 1.0 {
                    return None;
                }
                s.tokens -= 1.0;
                let account = s.account;
                let d = st.mail.get(&dst)?;
                if d.account != account || now.duration_since(d.seen) > MAILBOX_TTL {
                    return None;
                }
                d.addr
            };
            let fwd = Msg::new(stun::SIGNAL, stun::CLASS_INDICATION, m.txid).with(stun::ATTR_PAYLOAD, payload.to_vec());
            let _ = sock.send_to(&fwd.encode(), to).await;
            None
        }
        // A reflector and mailbox without a relay (`--no-relay`: relay ports 0-0).
        (stun::RELAY_OPEN, stun::CLASS_REQUEST) if cfg.relay_ports.0 == 0 => Some(error(m, 403, "no relay here")),
        (stun::RELAY_OPEN, stun::CLASS_REQUEST) => {
            let key = PeerKey(m.get32(stun::ATTR_KEY)?);
            let account = m.get32(stun::ATTR_ACCOUNT)?;
            let ticket: [u8; 16] = m.get(stun::ATTR_TICKET)?.try_into().ok()?;
            if fresh(m).is_none() || !verify_msg(&key, b"luma-hop-relay-v1", m) || !(cfg.admit)(&account, &key) {
                return Some(error(m, 403, "not admitted"));
            }
            let port = {
                let mut st = state.lock().unwrap();
                let now = Instant::now();
                if let Some(r) = st.relays.get_mut(&ticket) {
                    if r.account != account || (r.keys.len() >= 2 && !r.keys.contains(&key)) {
                        return Some(error(m, 403, "ticket taken"));
                    }
                    if !r.keys.contains(&key) {
                        r.keys.push(key);
                    }
                    r.seen = now;
                    r.port
                } else {
                    // The first free port that binds (another service may hold one in the range).
                    let (port, sock) = (cfg.relay_ports.0..=cfg.relay_ports.1)
                        .filter(|p| !st.ports_in_use.contains(p))
                        .find_map(|p| bind_std(SocketAddr::new(cfg.listen.ip(), p)).ok().map(|s| (p, s)))?;
                    st.ports_in_use.insert(port);
                    st.relays.insert(ticket, RelaySession { port, account, keys: vec![key], seen: now });
                    let (cfg2, state2) = (cfg.clone(), state.clone());
                    tokio::spawn(async move {
                        if let Err(e) = relay_port(cfg2, state2.clone(), ticket, port, sock).await {
                            log::warn!("relay port {port}: {e}");
                        }
                        let mut st = state2.lock().unwrap();
                        st.relays.remove(&ticket);
                        st.ports_in_use.remove(&port);
                    });
                    port
                }
            };
            Some(Msg::new(stun::RELAY_OPEN, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_PORT, port.to_be_bytes().to_vec()))
        }
        _ => None,
    }
}

/// One relay session: binds two device addresses, then forwards datagrams between them, rate limited.
async fn relay_port(cfg: Arc<RvConfig>, state: Arc<Mutex<RvState>>, ticket: [u8; 16], port: u16, sock: std::net::UdpSocket) -> io::Result<()> {
    let sock = UdpSocket::from_std(sock)?;
    let mut sides: [Option<(PeerKey, SocketAddr)>; 2] = [None, None];
    let mut buf = vec![0u8; 2048];
    let mut tokens = cfg.relay_rate as f64;
    let mut at = Instant::now();
    let mut last = Instant::now();
    let mut bytes: u64 = 0;
    loop {
        let r = tokio::time::timeout(Duration::from_secs(5), sock.recv_from(&mut buf)).await;
        if last.elapsed() > RELAY_IDLE {
            log::info!("relay port {port} idle, closed after {bytes} bytes");
            return Ok(());
        }
        let Ok(Ok((n, from))) = r else { continue };
        let from = crate::sock::normalize(from);
        let data = &buf[..n];
        if let Some(m) = Msg::decode(data).filter(|m| m.method == stun::RELAY_BIND && m.class == stun::CLASS_REQUEST) {
            let Some(key) = m.get32(stun::ATTR_KEY).map(PeerKey) else { continue };
            let allowed = state.lock().unwrap().relays.get(&ticket).map(|r| r.keys.contains(&key)).unwrap_or(false);
            if m.get(stun::ATTR_TICKET) != Some(&ticket[..]) || fresh(&m).is_none() || !allowed || !verify_msg(&key, b"luma-hop-relay-v1", &m) {
                continue;
            }
            let slot = sides.iter().position(|s| matches!(s, Some((k, _)) if *k == key)).or_else(|| sides.iter().position(|s| s.is_none()));
            if let Some(i) = slot {
                sides[i] = Some((key, from));
                last = Instant::now();
                let ok = Msg::new(stun::RELAY_BIND, stun::CLASS_SUCCESS, m.txid).with(stun::ATTR_XOR_MAPPED, stun::xor_addr(from, &m.txid));
                let _ = sock.send_to(&ok.encode(), from).await;
            }
            continue;
        }
        let (Some(a), Some(b)) = (sides[0], sides[1]) else { continue };
        let to = if from == a.1 { b.1 } else if from == b.1 { a.1 } else { continue };
        let now = Instant::now();
        tokens = (tokens + now.duration_since(at).as_secs_f64() * cfg.relay_rate as f64).min(cfg.relay_rate as f64);
        at = now;
        if tokens < n as f64 {
            continue;
        }
        tokens -= n as f64;
        bytes += n as u64;
        last = now;
        let _ = sock.send_to(data, to).await;
        if let Some(r) = state.lock().unwrap().relays.get_mut(&ticket) {
            r.seen = now;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn limiter_per_source_and_ipv6_prefix() {
        let mut l = Limiter::default();
        let t = Instant::now();
        let a: IpAddr = "203.0.113.7".parse().unwrap();
        assert_eq!((0..40).filter(|_| l.allow(a, t)).count(), SOURCE_BURST as usize);
        assert!(l.allow("203.0.113.8".parse().unwrap(), t));
        // One second later the source has SOURCE_RATE more.
        assert_eq!((0..40).filter(|_| l.allow(a, t + Duration::from_secs(1))).count(), SOURCE_RATE as usize);
        // Addresses inside one IPv6 /64 share a bucket.
        let n = (0..40u16).filter(|i| l.allow(format!("2001:db8:1:2::{i:x}").parse().unwrap(), t)).count();
        assert_eq!(n, SOURCE_BURST as usize);
    }

    #[test]
    fn no_answer_longer_than_the_request() {
        let from: SocketAddr = "[2001:db8::1]:4000".parse().unwrap();
        let bare = Msg::new(stun::BINDING, stun::CLASS_REQUEST, [1; 12]).encode();
        assert!(binding_response(&bare, from).unwrap().len() > bare.len());
        let padded = stun::binding_request([1; 12]);
        assert_eq!(padded.len(), stun::MAX_BINDING_ANSWER);
        assert!(binding_response(&padded, from).unwrap().len() <= padded.len());
    }
}
