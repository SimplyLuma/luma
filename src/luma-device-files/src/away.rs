// SPDX-License-Identifier: Apache-2.0
//! Two of my devices that aren't in one network. They find each other as Hop does (docs/hop/connectivity.md): a sealed,
//! signed offer travels through a room of Connect's live relay (org.projectluma.Coedit1, document "signals") that only this
//! account's devices can read, both try the addresses in it, and what follows goes straight between the two. No file and
//! no name of one ever passes Luma's server, and where no straight way exists, that is what the person is told.
//!
//! The process that serves has no bus: it hands its signals to the service, on its output, and gets its own on its input.
//! Both of them have this device's key, so a signal says which of the two it is for.
use luma_hop_net::{Config, PeerKey};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::mpsc;

const COEDIT: &str = "org.projectluma.Coedit1";
const PATH: &str = "/org/projectluma/Coedit1";
const DOC: &str = "signals";
const AGAIN: Duration = Duration::from_secs(60);

/// Which of the two processes there a signal is for: the one that serves, or the one that asks.
#[derive(Clone, Copy, PartialEq, Debug)]
#[repr(u8)]
pub enum For { Serves = b's', Asks = b'a' }

pub fn base64(b: &[u8]) -> String {
    const A: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(b.len() * 4 / 3 + 4);
    for c in b.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for i in 0..=c.len() { out.push(A[(n >> (18 - 6 * i) & 63) as usize] as char); }
    }
    out
}

/// The room's key belongs to the account, and only keys of its devices are answered: who sent a signal is known twice over.
/// The tag only keeps these signals and Hop's apart.
pub fn config() -> Config {
    #[allow(unused_mut)]
    let mut c = Config { relay: false, account: *b"luma-files-on-my-devices-tag-v1\0", alpn: crate::proto::ALPN.to_vec(), transport: crate::proto::transport, ..Default::default() };
    #[cfg(feature = "faults")]
    if let Ok(r) = std::env::var("LUMA_FILES_REFLECTOR") { (c.reflector, c.port_mapping) = ((r != "off").then_some(r), false); }
    c
}

/// What a connection wants to know: is there a room, and is the other device in this network?
#[derive(Clone, Default)]
pub struct Far(Arc<Inner>);
#[derive(Default)]
struct Inner { on: AtomicBool, near: Mutex<HashSet<PeerKey>>, out: std::sync::OnceLock<mpsc::UnboundedSender<Vec<u8>>> }
impl Far {
    pub fn on(&self) -> bool { self.0.on.load(Relaxed) }
    /// Whether there is a room, for whoever comes just before it.
    pub async fn comes(&self) -> bool { for _ in 0..30 { if self.on() { return true; } tokio::time::sleep(Duration::from_millis(100)).await; } false }
    pub fn near(&self, k: &PeerKey) -> bool { self.0.near.lock().unwrap().contains(k) }
    pub fn who_is_near(&self, all: HashSet<PeerKey>) { *self.0.near.lock().unwrap() = all; }
    pub fn send(&self, to: For, signal: &[u8]) { if let Some(o) = self.0.out.get() { let _ = o.send([&[to as u8], signal].concat()); } }
    /// Everything a node of this process wants to say.
    pub fn carry(&self, node: &luma_hop_net::Node, to: For) {
        let (mut rx, me) = (node.signal_channel(), self.clone());
        tokio::spawn(async move { while let Some((_, s)) = rx.recv().await { me.send(to, &s); } });
    }

    /// In the room from now on, for as long as this process runs; `heard` gets what the other devices say.
    pub fn join(&self, bus: &zbus::Connection, heard: impl Fn(For, &[u8]) + Send + Sync + 'static) {
        let (tx, mut rx) = mpsc::unbounded_channel::<Vec<u8>>();
        if self.0.out.set(tx).is_err() { return; }
        let (me, bus) = (self.clone(), bus.clone());
        tokio::spawn(async move {
            use futures_util::StreamExt;
            let rule = format!("type='signal',sender='{COEDIT}',path='{PATH}',interface='{COEDIT}',member='Message'");
            let mut said = loop { match zbus::MessageStream::for_match_rule(rule.as_str(), &bus, Some(64)).await { Ok(s) => break s, Err(e) => { log::warn!("the live channel: {e}"); tokio::time::sleep(AGAIN).await; } } };
            // Asked again every minute: the room is lost when Connect is started anew.
            let mut again = tokio::time::interval(AGAIN);
            loop {
                tokio::select! {
                    _ = again.tick() => { me.enter(&bus).await; }
                    m = said.next() => { let Some(m) = m else { return };
                        let Ok((doc, b, _)) = m.and_then(|m| m.body().deserialize::<(String, Vec<u8>, String)>()) else { continue };
                        log::debug!("heard a signal of {} bytes for {:?}", b.len(), b.first().map(|c| *c as char));
                        match b.split_first() { Some((b's', s)) if doc == DOC => heard(For::Serves, s), Some((b'a', s)) if doc == DOC => heard(For::Asks, s), _ => {} } }
                    s = rx.recv() => { let Some(s) = s else { return };
                        log::debug!("a signal of {} bytes for {:?} goes out", s.len(), s[0] as char);
                        if !me.say(&bus, &s).await && me.enter(&bus).await { me.say(&bus, &s).await; } }
                }
            }
        });
    }
    async fn enter(&self, bus: &zbus::Connection) -> bool {
        let r = tokio::time::timeout(Duration::from_secs(20), bus.call_method(Some(COEDIT), PATH, Some(COEDIT), "Join", &(DOC,))).await;
        let ok = matches!(r, Ok(Ok(_)));
        if self.0.on.swap(ok, Relaxed) != ok { if ok { log::info!("devices in other networks can be reached"); } else { log::info!("only in this network: {r:?}"); } }
        ok
    }
    async fn say(&self, bus: &zbus::Connection, s: &[u8]) -> bool {
        matches!(tokio::time::timeout(Duration::from_secs(10), bus.call_method(Some(COEDIT), PATH, Some(COEDIT), "Send", &(DOC, s))).await, Ok(Ok(_)))
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn there_and_back() { for n in 0..70usize { let b: Vec<u8> = (0..n).map(|i| (i * 37 + n) as u8).collect(); assert_eq!(crate::base64(&super::base64(&b)).unwrap(), b); } }
}
