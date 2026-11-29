// SPDX-License-Identifier: Apache-2.0
//! Which devices Glide may talk to: the account's own devices with a current Glide offer.
//!
//! Source of truth is Luma Connect Sync (`glide` zone, ADR-063 §3): sealed, signed offers of current
//! member devices, read through `org.projectluma.ConnectSync1.GlidePeers`. For bring-up without
//! Connect, `$XDG_CONFIG_HOME/luma-glide/peers.json` can list peers by hand (development only).
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

#[derive(Clone, Debug, PartialEq)]
pub struct Peer {
    pub device: String,
    pub name: String,
    pub class: String,
    pub addrs: Vec<SocketAddr>,
    pub pubkey: Vec<u8>,
    /// One of its addresses is in one of this device's subnets (Connect Sync's same_network): on this LAN.
    pub same_network: bool,
}

#[derive(Clone, Debug, Default)]
pub struct Me { pub device: String, pub name: String }

#[derive(serde::Deserialize)]
struct FilePeer { device: String, name: String, #[serde(default)] class: String, addr: String, pubkey: String }
#[derive(serde::Deserialize)]
struct File { me: FileMe, #[serde(default)] peers: Vec<FilePeer> }
#[derive(serde::Deserialize)]
struct FileMe { device: String, name: String }

#[derive(Clone)]
pub struct Directory {
    pub me: Me,
    peers: Arc<Mutex<Vec<Peer>>>,
    file: Option<PathBuf>,
    wake: Option<tokio::sync::mpsc::Sender<()>>,
    last_wake: Arc<Mutex<Option<std::time::Instant>>>,
}

pub fn hex(b: &[u8]) -> String { b.iter().map(|x| format!("{x:02x}")).collect() }
pub fn unhex(s: &str) -> Option<Vec<u8>> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok()).collect()
}

pub fn config_dir() -> PathBuf {
    std::env::var_os("XDG_CONFIG_HOME").map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".config"))
        .join("luma-glide")
}

impl Directory {
    pub fn load() -> Directory {
        let path = config_dir().join("peers.json");
        let mut d = Directory { me: Me::default(), peers: Arc::new(Mutex::new(Vec::new())), file: None, wake: None, last_wake: Arc::new(Mutex::new(None)) };
        if path.exists() { d.file = Some(path); d.refresh(); }
        d
    }
    pub fn from_file(&self) -> bool { self.file.is_some() }

    /// Re-read the hand-written list (Connect-fed lists are replaced by `set`).
    pub fn refresh(&mut self) {
        let Some(path) = &self.file else { return };
        let Ok(text) = std::fs::read_to_string(path) else { return };
        let Ok(f) = serde_json::from_str::<File>(&text) else { crate::daemon::log("peers.json does not parse"); return };
        self.me = Me { device: f.me.device, name: f.me.name };
        let v = f.peers.into_iter().filter_map(|p| Some(Peer {
            addrs: vec![p.addr.parse().ok()?], pubkey: unhex(&p.pubkey).filter(|k| k.len() == 32)?, device: p.device, name: p.name,
            class: if p.class.is_empty() { "computer".into() } else { p.class }, same_network: true,
        })).collect();
        *self.peers.lock().unwrap() = v;
    }
    pub fn set(&self, peers: Vec<Peer>) { *self.peers.lock().unwrap() = peers; }
    pub fn set_waker(&mut self, tx: tokio::sync::mpsc::Sender<()>) { self.wake = Some(tx); }
    /// Ask the Connect task to read the offers again (at most twice a second). True when it was asked.
    pub fn wake(&self) -> bool {
        let Some(tx) = &self.wake else { return false };
        let mut last = self.last_wake.lock().unwrap();
        if last.is_some_and(|t| t.elapsed() < std::time::Duration::from_millis(500)) { return false; }
        *last = Some(std::time::Instant::now());
        tx.try_send(()).is_ok()
    }
    pub fn list(&self) -> Vec<Peer> { self.peers.lock().unwrap().clone() }
    pub fn find(&self, device: &str) -> Option<Peer> {
        self.peers.lock().unwrap().iter().find(|p| p.device == device || p.name == device).cloned()
    }
    pub fn by_key(&self, key: &[u8]) -> Option<Peer> {
        self.peers.lock().unwrap().iter().find(|p| p.pubkey == key).cloned()
    }
}

/// Peers from Connect Sync's GlidePeers JSON.
pub fn from_connect(json: &str) -> Vec<Peer> {
    #[derive(serde::Deserialize)]
    struct P { device: String, name: String, class: String, addresses: Vec<String>, port: u16, key: String,
               #[serde(default = "unknown")] same_network: bool }
    // An older Connect Sync doesn't say: assume reachable rather than hide the device.
    fn unknown() -> bool { true }
    let Ok(list) = serde_json::from_str::<Vec<P>>(json) else { return vec![] };
    list.into_iter().filter_map(|p| {
        let key = b64(&p.key).filter(|k| k.len() == 32)?;
        let addrs: Vec<SocketAddr> = p.addresses.iter().filter_map(|a| a.parse::<std::net::IpAddr>().ok())
            .map(|ip| SocketAddr::new(ip, p.port)).collect();
        (!addrs.is_empty()).then(|| Peer { device: p.device, name: p.name, class: p.class, addrs, pubkey: key, same_network: p.same_network })
    }).collect()
}

/// Standard base64 (with or without padding).
pub fn b64(s: &str) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let (mut acc, mut bits) = (0u32, 0);
    for c in s.bytes() {
        let v = match c { b'A'..=b'Z' => c - b'A', b'a'..=b'z' => c - b'a' + 26, b'0'..=b'9' => c - b'0' + 52,
                          b'+' | b'-' => 62, b'/' | b'_' => 63, b'=' => break, _ => return None } as u32;
        acc = (acc << 6) | v; bits += 6;
        if bits >= 8 { bits -= 8; out.push((acc >> bits) as u8); acc &= (1 << bits) - 1; }
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    #[test]
    fn connect_json() {
        let j = r#"[{"device":"d1","name":"Surface","class":"computer","addresses":["192.168.1.71","fe80::1"],"port":47120,
                    "key":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=","expires":1}]"#;
        let p = super::from_connect(j);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].pubkey, (0u8..32).collect::<Vec<_>>());
        assert_eq!(p[0].addrs.len(), 2);
        assert_eq!(p[0].addrs[0].to_string(), "192.168.1.71:47120");
        assert!(p[0].same_network, "no flag: assumed reachable");
        let j = j.replace(r#""expires":1"#, r#""expires":1,"same_network":false"#);
        assert!(!super::from_connect(&j)[0].same_network);
    }
}
