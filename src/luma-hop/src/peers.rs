// SPDX-License-Identifier: Apache-2.0
//! Which devices may Hop to and from this one: the account's own devices with a current Hop offer.
//!
//! Source of truth is Luma Connect Sync (`hop` zone): offers sealed to every member and signed with the writer's
//! identity key, read through `org.projectluma.ConnectSync1.HopPeers`; each carries the device's Hop key, port
//! and LAN addresses. For bring-up without Connect, `$XDG_CONFIG_HOME/luma-hop/peers.json` lists peers by hand
//! (development only; it holds public keys, nothing secret). A device found only there is not known to be an
//! account member, so the host keeps asking someone at it before letting it in (security.md A-1).
use std::collections::HashSet;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// How often a key not on the list may make the host read Connect Sync again.
pub const UNKNOWN_RELOAD_GAP: Duration = Duration::from_secs(30);

#[derive(Clone, Debug, PartialEq)]
pub struct Peer {
    pub device: String,
    pub name: String,
    pub class: String,
    pub addrs: Vec<SocketAddr>,
    pub key: [u8; 32],
    pub same_network: bool,
    /// The key came from the account's member bundle through Connect Sync (I-1), not from peers.json.
    pub member: bool,
    /// It lets devices Hop in. False: it only told its key, to Hop from there to this one (offer with port 0).
    pub hosts: bool,
}

pub fn hex(b: &[u8]) -> String { b.iter().map(|x| format!("{x:02x}")).collect() }
pub fn unhex(s: &str) -> Option<Vec<u8>> {
    if s.len() % 2 != 0 { return None; }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok()).collect()
}

/// Standard or URL-safe base64, padded or not.
pub fn b64(s: &str) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let (mut acc, mut bits) = (0u32, 0);
    for c in s.bytes() {
        let v = match c { b'A'..=b'Z' => c - b'A', b'a'..=b'z' => c - b'a' + 26, b'0'..=b'9' => c - b'0' + 52,
                          b'+' | b'-' => 62, b'/' | b'_' => 63, b'=' => break, b'\n' | b'\r' => continue, _ => return None } as u32;
        acc = (acc << 6) | v; bits += 6;
        if bits >= 8 { bits -= 8; out.push((acc >> bits) as u8); acc &= (1 << bits) - 1; }
    }
    Some(out)
}

pub fn config_dir() -> std::path::PathBuf {
    std::env::var_os("XDG_CONFIG_HOME").map(Into::into)
        .unwrap_or_else(|| std::path::PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".config"))
        .join("luma-hop")
}

/// Who is allowed now: the one place every step that gives a device something asks (`allows`).
#[derive(Clone, Default)]
pub struct Directory { now: Arc<Mutex<Now>> }

#[derive(Default)]
struct Now {
    peers: Vec<Peer>,
    /// Devices removed from the account, whatever their offers say.
    removed: HashSet<String>,
    /// The sign-in this run belongs to ended: nobody, for good.
    over: bool,
}

impl Directory {
    pub fn set(&self, v: Vec<Peer>) { self.now.lock().unwrap().peers = v; }
    pub fn list(&self) -> Vec<Peer> {
        let now = self.now.lock().unwrap();
        if now.over { return vec![]; }
        now.peers.iter().filter(|p| !p.member || !now.removed.contains(&p.device)).cloned().collect()
    }
    /// This device, with this key, is on the list right now.
    pub fn allows(&self, peer: &Peer) -> bool { self.by_key(&peer.key).is_some_and(|p| p.device == peer.device) }
    /// The sign-in ended: an answer still on its way changes nothing any more.
    pub fn close(&self) { self.now.lock().unwrap().over = true; }
    pub fn find(&self, device: &str) -> Option<Peer> {
        self.list().into_iter().find(|p| p.hosts && (p.device == device || p.name.eq_ignore_ascii_case(device)))
    }
    pub fn by_key(&self, key: &[u8; 32]) -> Option<Peer> { self.list().into_iter().find(|p| &p.key == key) }

    /// The host's handshake check: a key on the list gets in. Any other is refused and wakes `reload`, at most once
    /// per UNKNOWN_RELOAD_GAP: a device that restarted may have an offer this list hasn't read yet.
    pub fn admit(&self, reload: Arc<tokio::sync::Notify>) -> impl Fn(&[u8; 32]) -> bool + Send + Sync + 'static {
        let (dir, last) = (self.clone(), Mutex::new(None::<tokio::time::Instant>));
        move |k| {
            if dir.by_key(k).is_some() { return true; }
            let mut last = last.lock().unwrap();
            if last.map_or(true, |t| t.elapsed() >= UNKNOWN_RELOAD_GAP) {
                *last = Some(tokio::time::Instant::now());
                reload.notify_one();
            }
            false
        }
    }

    /// These are the removed devices now. True when one that was removed is back: the offers may have been read without it.
    pub fn remove(&self, gone: HashSet<String>) -> bool {
        let was = std::mem::replace(&mut self.now.lock().unwrap().removed, gone.clone());
        !was.is_subset(&gone)
    }

    /// Connect Sync's offers; an answer it can't give now (restarting, offline) leaves the list as it is.
    pub async fn refresh(&self, bus: &zbus::Connection) -> bool {
        match crate::account::ask(bus, "HopPeers").await.map_err(|e| e.to_string()).and_then(|j| from_connect(&j).map_err(|e| e.to_string())) {
            Ok(peers) => { self.set(peers); true }
            Err(e) => { eprintln!("luma-hop: HopPeers: {e}"); false }
        }
    }

    /// Once, for the command line: Connect Sync's offers, else the hand-written file.
    pub async fn load(&self, bus: Option<&zbus::Connection>) {
        let read = match bus { Some(bus) => self.refresh(bus).await, None => false };
        if !read { self.by_hand("no answer"); }
    }

    /// Without Connect Sync: the hand-written file, else nobody. Logged every time, with the reason: a silent
    /// fallback once hid a Connect Sync bug.
    pub fn by_hand(&self, why: &str) {
        let file = config_dir().join("peers.json");
        match std::fs::read_to_string(&file) {
            Ok(text) => {
                let peers = from_file(&text);
                eprintln!("luma-hop: WARNING: Connect Sync peers unavailable ({why}); using {} peer(s) from {} instead. \
                           They are not verified account members: when someone is at this device, they must approve each one.",
                          peers.len(), file.display());
                self.set(peers);
            }
            Err(e) => {
                eprintln!("luma-hop: WARNING: Connect Sync peers unavailable ({why}) and no {} ({e}); no device can Hop \
                           in or be hopped to until Connect Sync answers.", file.display());
                self.set(vec![]);
            }
        }
    }
}

/// Offers as Connect Sync's HopPeers returns them.
pub fn from_connect(json: &str) -> Result<Vec<Peer>, serde_json::Error> {
    #[derive(serde::Deserialize)]
    struct P { device: String, name: String, #[serde(default)] class: String, addresses: Vec<String>, port: u16, key: String,
               #[serde(default = "yes")] same_network: bool }
    fn yes() -> bool { true }
    let list = serde_json::from_str::<Vec<P>>(json)?;
    Ok(list.into_iter().filter_map(|p| {
        let key: [u8; 32] = b64(&p.key)?.try_into().ok()?;
        let addrs: Vec<SocketAddr> = p.addresses.iter().filter_map(|a| a.parse::<std::net::IpAddr>().ok())
            .map(|ip| SocketAddr::new(ip, p.port)).collect();
        Some(Peer { device: p.device, name: p.name, class: if p.class.is_empty() { "computer".into() } else { p.class },
                    addrs: if p.port == 0 { vec![] } else { addrs }, key, same_network: p.same_network, member: true, hosts: p.port != 0 })
    }).collect())
}

/// `{"peers":[{"device","name","addr":"ip:port","key":"<hex>"}]}`
pub fn from_file(text: &str) -> Vec<Peer> {
    #[derive(serde::Deserialize)]
    struct P { device: String, name: String, #[serde(default)] class: String, addr: String, key: String }
    #[derive(serde::Deserialize)]
    struct F { #[serde(default)] peers: Vec<P> }
    let Ok(f) = serde_json::from_str::<F>(text) else { return vec![] };
    f.peers.into_iter().filter_map(|p| Some(Peer {
        addrs: vec![p.addr.parse().ok()?], key: unhex(&p.key)?.try_into().ok()?, device: p.device, name: p.name,
        class: if p.class.is_empty() { "computer".into() } else { p.class }, same_network: true, member: false, hosts: true,
    })).collect()
}

#[cfg(test)]
mod tests {
    #[test]
    fn connect_and_file() {
        let j = r#"[{"device":"d1","name":"Surface","class":"computer","addresses":["192.168.1.71","fe80::1"],"port":47130,
                    "key":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=","expires":1,"same_network":false}]"#;
        let p = super::from_connect(j).unwrap();
        assert_eq!(p.len(), 1);
        assert!(p[0].member, "Connect Sync offers are account members");
        assert_eq!(p[0].key.to_vec(), (0u8..32).collect::<Vec<_>>());
        assert_eq!(p[0].addrs[0].to_string(), "192.168.1.71:47130");
        assert!(!p[0].same_network);
        // Its own incoming Hop is off: known by its key, never a place to Hop to.
        let shown = super::from_connect(&j.replace("47130", "0")).unwrap();
        assert!(!shown[0].hosts && shown[0].addrs.is_empty());
        let d = super::Directory::default();
        d.set(shown);
        assert!(d.by_key(&p[0].key).is_some() && d.find("d1").is_none());
        let f = format!(r#"{{"peers":[{{"device":"d2","name":"Pi","addr":"192.168.1.228:47130","key":"{}"}},
                         {{"device":"bad","name":"x","addr":"nope","key":"00"}}]}}"#, super::hex(&[7u8; 32]));
        let p = super::from_file(&f);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].key, [7u8; 32]);
        assert!(!p[0].member, "a hand-written peer is not a verified member");
        assert!(super::from_connect("{not json").is_err(), "a broken HopPeers reply is an error, not an empty list");
    }

    #[tokio::test(start_paused = true)]
    async fn unknown_key_reads_again_once() {
        use std::{sync::Arc, time::Duration};
        let woken = |n: &Arc<tokio::sync::Notify>| {
            let n = n.clone();
            async move { tokio::time::timeout(Duration::from_millis(1), n.notified()).await.is_ok() }
        };
        let d = super::Directory::default();
        d.set(vec![super::Peer { device: "d1".into(), name: "Surface".into(), class: "computer".into(), addrs: vec![],
                                 key: [1; 32], same_network: true, member: true, hosts: true }]);
        let reload = Arc::new(tokio::sync::Notify::new());
        let admit = d.admit(reload.clone());
        assert!(admit(&[1; 32]));
        assert!(!woken(&reload).await, "a known key reads nothing");
        assert!(!admit(&[2; 32]) && !admit(&[3; 32]));
        assert!(woken(&reload).await, "an unknown key reads the list again");
        assert!(!woken(&reload).await, "once for a burst of knocks");
        tokio::time::advance(super::UNKNOWN_RELOAD_GAP).await;
        assert!(!admit(&[2; 32]));
        assert!(woken(&reload).await, "and again after the gap");
        d.set(vec![]);
        assert!(!admit(&[1; 32]), "the list is read at each handshake");
    }
}
