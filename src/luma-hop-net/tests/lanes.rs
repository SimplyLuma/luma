// SPDX-License-Identifier: Apache-2.0
//! A second service beside Hop: its own ALPN, datagrams, and streams that go before others.
use luma_hop_net::{tls, Config, Conn, Identity, Node, PeerKey, Trust};
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

const OTHER: &[u8] = b"luma-test/1";

async fn node(alpn: &[u8], transport: fn(&mut quinn::TransportConfig)) -> Node {
    let trust: Trust = Arc::new(|_: &PeerKey| true);
    let cfg = Config { reflector: None, port_mapping: false, relay: false, alpn: alpn.to_vec(), transport, ..Default::default() };
    Node::bind(Identity::generate(), trust, cfg).await.unwrap()
}

async fn dial(a: &Node, b: &Node) -> std::io::Result<Conn> {
    let at: SocketAddr = ([127, 0, 0, 1], b.local().port).into();
    tokio::time::timeout(Duration::from_secs(5), a.connect_direct(b.key(), at)).await.unwrap()
}

#[tokio::test]
async fn services_do_not_mix() {
    assert_eq!(Config::default().alpn, tls::ALPN, "Hop's own stays the default");
    let (hop, other) = (node(tls::ALPN, |_| {}).await, node(OTHER, |_| {}).await);
    let accept = |n: Node| tokio::spawn(async move { while n.accept().await.is_some() {} });
    let _tasks = (accept(hop.clone()), accept(other.clone()));
    assert!(dial(&hop, &hop).await.is_ok());
    assert!(dial(&other, &other).await.is_ok());
    assert!(dial(&other, &hop).await.is_err());
    assert!(dial(&hop, &other).await.is_err());
}

#[tokio::test]
async fn datagrams_both_ways() {
    let tune = |t: &mut quinn::TransportConfig| { t.datagram_send_buffer_size(64 * 1024); };
    let (a, b) = (node(OTHER, tune).await, node(OTHER, tune).await);
    let (ca, cb) = tokio::join!(dial(&a, &b), b.accept());
    let (ca, cb) = (ca.unwrap(), cb.unwrap());
    assert!(ca.conn.max_datagram_size().unwrap() >= 1100);
    ca.send_datagram(vec![1; 1100]).unwrap();
    assert_eq!(cb.read_datagram().await.unwrap(), vec![1; 1100]);
    cb.send_datagram(b"back".to_vec()).unwrap();
    assert_eq!(ca.read_datagram().await.unwrap(), b"back");
}

/// 4 MiB wait on a stream of priority 0; a word on one of priority 4, written after them, is there first.
#[tokio::test]
async fn a_higher_stream_overtakes() {
    let (a, b) = (node(OTHER, |_| {}).await, node(OTHER, |_| {}).await);
    let (ca, cb) = tokio::join!(dial(&a, &b), b.accept());
    let (ca, cb) = (ca.unwrap(), cb.unwrap());
    let mut low = ca.open_uni(0).await.unwrap();
    let (mut high, _r) = ca.open_bi(4).await.unwrap();
    let bulk = tokio::spawn(async move { low.write_all(&vec![0u8; 4 << 20]).await.unwrap(); low.finish().unwrap(); low });
    tokio::time::sleep(Duration::from_millis(5)).await;
    high.write_all(b"now").await.unwrap();
    let mut slow = cb.conn.accept_uni().await.unwrap();
    let (_s, mut fast) = cb.conn.accept_bi().await.unwrap();
    let mut word = [0; 3];
    fast.read_exact(&mut word).await.unwrap();
    assert_eq!(&word, b"now");
    assert!(!bulk.is_finished(), "nothing of the bulk was read yet");
    assert_eq!(slow.read_to_end(5 << 20).await.unwrap().len(), 4 << 20);
    bulk.await.unwrap();
}
