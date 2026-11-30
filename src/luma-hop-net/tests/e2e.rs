// SPDX-License-Identifier: Apache-2.0
//! Two nodes and a rendezvous in one process on loopback: candidate exchange through the rendezvous,
//! a direct route, the relay route, refusal of a key outside the account, and data both ways.
use luma_hop_net::rendezvous::{parse_admit_file, run, RvConfig};
use luma_hop_net::{Config, Identity, Node, PeerKey, RouteKind, Trust};
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;
#[allow(unused_imports)]
use tokio::io::{AsyncReadExt, AsyncWriteExt};

/// A free run of 21 UDP ports for relay sessions.
fn free_run() -> u16 {
    loop {
        let p = std::net::UdpSocket::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
        if p < 65000 && (p..p + 21).all(|q| std::net::UdpSocket::bind(("127.0.0.1", q)).is_ok()) {
            return p;
        }
    }
}

fn free_pair() -> u16 {
    loop {
        let a = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        let p = a.local_addr().unwrap().port();
        if p < 65000 && std::net::UdpSocket::bind(("127.0.0.1", p + 1)).is_ok() {
            return p;
        }
    }
}

const ACCOUNT: [u8; 32] = [7; 32];

/// The tests pick free loopback ports; run them one at a time so two can't pick the same ones.
static SERIAL: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

async fn rendezvous(keys: &[PeerKey], _relay_base: u16) -> SocketAddr {
    let port = free_pair();
    let relay_base = free_run();
    let admit: String = keys.iter().map(|k| format!("{} {}\n", hex::encode(ACCOUNT), k.to_hex())).collect();
    let cfg = RvConfig { listen: format!("127.0.0.1:{port}").parse().unwrap(), admit: parse_admit_file(&admit), relay_ports: (relay_base, relay_base + 20), relay_rate: 8 << 20 };
    tokio::spawn(run(cfg));
    tokio::time::sleep(Duration::from_millis(100)).await;
    format!("127.0.0.1:{port}").parse().unwrap()
}

fn trust(keys: Vec<PeerKey>) -> Trust {
    Arc::new(move |k| keys.contains(k))
}

async fn pair(direct: bool, relay_base: u16) -> (Node, Node) {
    let _ = env_logger::builder().is_test(true).try_init();
    let (a, b) = (Identity::generate(), Identity::generate());
    let keys = vec![a.public(), b.public()];
    let rv = rendezvous(&keys, relay_base).await;
    let cfg = Config { rendezvous: Some(rv), account: ACCOUNT, port_mapping: false, direct, ..Default::default() };
    let na = Node::bind(a, trust(keys.clone()), cfg.clone()).await.unwrap();
    let nb = Node::bind(b, trust(keys), cfg).await.unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    (na, nb)
}

async fn echo_server(n: Node) {
    while let Some(c) = n.accept().await {
        tokio::spawn(async move {
            while let Ok((mut s, mut r)) = c.conn.accept_bi().await {
                tokio::spawn(async move {
                    let mut buf = vec![0u8; 4096];
                    while let Ok(Some(k)) = r.read(&mut buf).await {
                        if s.write_all(&buf[..k]).await.is_err() {
                            break;
                        }
                    }
                    let _ = s.finish();
                });
            }
        });
    }
}

async fn round_trip(c: &luma_hop_net::Conn) {
    let (mut s, mut r) = c.conn.open_bi().await.unwrap();
    let msg = vec![42u8; 100_000];
    s.write_all(&msg).await.unwrap();
    s.finish().unwrap();
    let got = r.read_to_end(1 << 20).await.unwrap();
    assert_eq!(got, msg);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn direct_route_through_rendezvous() {
    let _serial = SERIAL.lock().await;
    let (a, b) = pair(true, 41000).await;
    tokio::spawn(echo_server(b.clone()));
    let c = tokio::time::timeout(Duration::from_secs(10), a.connect(b.key())).await.unwrap().unwrap();
    round_trip(&c).await;
    let r = c.route().unwrap();
    assert_ne!(r.route, RouteKind::Relay, "{r:?}");
    assert!(r.path_rtt_ms.is_some(), "{r:?}");
    assert!(c.setup < Duration::from_secs(5), "setup {:?}", c.setup);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn relay_route_when_no_direct_path() {
    let _serial = SERIAL.lock().await;
    let (a, b) = pair(false, 42000).await;
    tokio::spawn(echo_server(b.clone()));
    let c = tokio::time::timeout(Duration::from_secs(12), a.connect(b.key())).await.unwrap().unwrap();
    round_trip(&c).await;
    let r = c.route().unwrap();
    assert_eq!(r.route, RouteKind::Relay, "{r:?}");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn stranger_is_refused() {
    let _serial = SERIAL.lock().await;
    let (a, b) = pair(true, 43000).await;
    let stranger = Node::bind(Identity::generate(), trust(vec![b.key()]), Config { port_mapping: false, reflector: None, ..Default::default() }).await.unwrap();
    tokio::spawn(echo_server(b.clone()));
    // The trust check refuses before anything goes on the wire.
    assert!(a.connect(Identity::generate().public()).await.is_err());
    // A device outside b's trust set dialling b's port directly fails the TLS handshake.
    let addr: SocketAddr = format!("127.0.0.1:{}", b.local().port).parse().unwrap();
    // TLS 1.3: the client may finish its side before the server refuses its key, so the refusal shows
    // as a closed connection: no stream gets through.
    let refused = match tokio::time::timeout(Duration::from_secs(5), stranger.connect_direct(b.key(), addr)).await.unwrap() {
        Err(_) => true,
        Ok(c) => match c.conn.open_bi().await {
            Err(_) => true,
            Ok((mut s, mut r)) => {
                let _ = s.write_all(b"e1").await;
                let _ = s.finish();
                tokio::time::timeout(Duration::from_secs(5), r.read_to_end(16)).await.map(|x| x.is_err()).unwrap_or(true)
            }
        },
    };
    assert!(refused);
    drop(a);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn direct_lan_dial_without_rendezvous() {
    let _serial = SERIAL.lock().await;
    let (a, b) = (Identity::generate(), Identity::generate());
    let keys = vec![a.public(), b.public()];
    let cfg = Config { port_mapping: false, reflector: None, ..Default::default() };
    let na = Node::bind(a, trust(keys.clone()), cfg.clone()).await.unwrap();
    let nb = Node::bind(b, trust(keys), cfg).await.unwrap();
    tokio::spawn(echo_server(nb.clone()));
    let addr: SocketAddr = format!("127.0.0.1:{}", nb.local().port).parse().unwrap();
    let c = na.connect_direct(nb.key(), addr).await.unwrap();
    round_trip(&c).await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn link_byte_stream() {
    let _serial = SERIAL.lock().await;
    let (a, b) = pair(true, 0).await;
    let bk = b.key();
    let server = tokio::spawn(async move {
        let mut l = luma_hop_net::link::accept(&b).await.unwrap();
        let mut buf = [0u8; 5];
        l.stream.read_exact(&mut buf).await.unwrap();
        l.stream.write_all(&buf).await.unwrap();
        l.stream.flush().await.unwrap();
        tokio::time::sleep(Duration::from_millis(200)).await;
    });
    let mut l = luma_hop_net::link::dial(&a, bk).await.unwrap();
    l.stream.write_all(b"hello").await.unwrap();
    let mut buf = [0u8; 5];
    l.stream.read_exact(&mut buf).await.unwrap();
    assert_eq!(&buf, b"hello");
    assert!(l.route().is_some());
    server.await.unwrap();
}

/// Signals carried by another channel (nearbyd's LAN control channel, a Connect Sync room), and
/// security.md N-1: a replayed signal is refused.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn external_signals_and_replay_refusal() {
    let _serial = SERIAL.lock().await;
    let (a, b) = (Identity::generate(), Identity::generate());
    let keys = vec![a.public(), b.public()];
    let cfg = Config { port_mapping: false, reflector: None, account: ACCOUNT, ..Default::default() };
    let na = Node::bind(a, trust(keys.clone()), cfg.clone()).await.unwrap();
    let nb = Node::bind(b, trust(keys), cfg).await.unwrap();
    let mut a_out = na.signal_channel();
    let mut b_out = nb.signal_channel();
    tokio::spawn(echo_server(nb.clone()));
    let (na2, bk) = (na.clone(), nb.key());
    let dial = tokio::spawn(async move { na2.connect(bk).await });
    let (to, offer) = a_out.recv().await.unwrap();
    assert_eq!(to, nb.key());
    nb.handle_signal(&offer);
    let (to, answer) = b_out.recv().await.unwrap();
    assert_eq!(to, na.key());
    na.handle_signal(&answer);
    let c = tokio::time::timeout(Duration::from_secs(10), dial).await.unwrap().unwrap().unwrap();
    round_trip(&c).await;
    // The same offer again: refused, so no second answer.
    nb.handle_signal(&offer);
    assert!(tokio::time::timeout(Duration::from_millis(500), b_out.recv()).await.is_err(), "a replayed offer was answered");
}

/// Luma's deployment: a reflector-only server (no mailbox, no relay) and signals over another channel.
/// The reflector answers padded Binding requests only; with direct paths off, `connect` reports
/// `Unreachable::NoDirectRoute` instead of waiting for a relay that isn't there.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn reflector_only_and_no_direct_route() {
    let _serial = SERIAL.lock().await;
    let port = free_pair();
    tokio::spawn(luma_hop_net::rendezvous::run_reflector(format!("127.0.0.1:{port}").parse().unwrap()));
    tokio::time::sleep(Duration::from_millis(100)).await;
    // A bare 20-byte request gets no answer (it would be amplified); a padded one does.
    let s = tokio::net::UdpSocket::bind("127.0.0.1:0").await.unwrap();
    let bare = luma_hop_net::stun::Msg::new(luma_hop_net::stun::BINDING, luma_hop_net::stun::CLASS_REQUEST, [3; 12]).encode();
    s.send_to(&bare, ("127.0.0.1", port)).await.unwrap();
    let mut buf = [0u8; 128];
    assert!(tokio::time::timeout(Duration::from_millis(300), s.recv_from(&mut buf)).await.is_err(), "bare request answered");
    for p in [port, port + 1] {
        s.send_to(&luma_hop_net::stun::binding_request([4; 12]), ("127.0.0.1", p)).await.unwrap();
        let (n, _) = tokio::time::timeout(Duration::from_secs(1), s.recv_from(&mut buf)).await.unwrap().unwrap();
        let m = luma_hop_net::stun::Msg::decode(&buf[..n]).unwrap();
        let a = luma_hop_net::stun::parse_xor_addr(m.get(luma_hop_net::stun::ATTR_XOR_MAPPED).unwrap(), &m.txid).unwrap();
        assert_eq!(a, s.local_addr().unwrap());
    }
    // A REGISTER (mailbox) is not served.
    let reg = luma_hop_net::stun::Msg::new(luma_hop_net::stun::REGISTER, luma_hop_net::stun::CLASS_REQUEST, [5; 12]).with(luma_hop_net::stun::ATTR_PADDING, vec![0u8; 64]).encode();
    s.send_to(&reg, ("127.0.0.1", port)).await.unwrap();
    assert!(tokio::time::timeout(Duration::from_millis(300), s.recv_from(&mut buf)).await.is_err(), "register answered");

    let (a, b) = (Identity::generate(), Identity::generate());
    let keys = vec![a.public(), b.public()];
    let cfg = Config { port_mapping: false, direct: false, reflector: Some(format!("127.0.0.1:{port}")), account: ACCOUNT, ..Default::default() };
    let na = Node::bind(a, trust(keys.clone()), cfg.clone()).await.unwrap();
    let nb = Node::bind(b, trust(keys), cfg).await.unwrap();
    let (mut a_out, mut b_out) = (na.signal_channel(), nb.signal_channel());
    let (na2, nb2) = (na.clone(), nb.clone());
    tokio::spawn(async move {
        while let Some((_, s)) = a_out.recv().await {
            nb2.handle_signal(&s);
        }
    });
    tokio::spawn(async move {
        while let Some((_, s)) = b_out.recv().await {
            na2.handle_signal(&s);
        }
    });
    tokio::time::sleep(Duration::from_millis(1500)).await;
    assert_eq!(na.local().mapping, "endpoint-independent", "the node asked the reflector on both ports");
    let t = std::time::Instant::now();
    let e = na.connect(nb.key()).await.err().expect("connected without a direct path or relay");
    assert_eq!(luma_hop_net::unreachable(&e), Some(luma_hop_net::Unreachable::NoDirectRoute), "{e}");
    assert!(t.elapsed() < Duration::from_secs(9), "took {:?}", t.elapsed());
}
