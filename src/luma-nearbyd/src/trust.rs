// SPDX-License-Identifier: Apache-2.0
//! Who this device knows (ADR-059 §2): my devices, contacts, saved devices, blocked devices.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::keys;
use crate::store;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Trust {
    Mine,
    Contact,
    Known,
    Everyone,
    Blocked,
}

impl Trust {
    pub fn as_str(self) -> &'static str {
        match self {
            Trust::Mine => "mine",
            Trust::Contact => "contact",
            Trust::Known => "known",
            Trust::Everyone => "everyone",
            Trust::Blocked => "blocked",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Reach {
    Nobody,
    MyDevices,
    Contacts,
    Everyone,
}

impl Reach {
    pub fn parse(s: &str) -> Option<Reach> {
        Some(match s {
            "nobody" => Reach::Nobody,
            "my-devices" => Reach::MyDevices,
            "contacts" => Reach::Contacts,
            "everyone" => Reach::Everyone,
            _ => return None,
        })
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Reach::Nobody => "nobody",
            Reach::MyDevices => "my-devices",
            Reach::Contacts => "contacts",
            Reach::Everyone => "everyone",
        }
    }

    /// Whether a peer with `trust` may reach this device.
    pub fn admits(self, trust: Trust) -> bool {
        match trust {
            Trust::Blocked => false,
            Trust::Mine => self != Reach::Nobody,
            Trust::Contact | Trust::Known => matches!(self, Reach::Contacts | Reach::Everyone),
            Trust::Everyone => self == Reach::Everyone,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Peer {
    /// Ed25519 transport public key, base64url.
    pub key: String,
    pub name: String,
    pub trust: Trust,
    #[serde(default)]
    pub contact: String,
    #[serde(default)]
    pub kind: String,
    /// Token keys this peer advertises with (its mine key for my devices, its contacts key otherwise).
    #[serde(default)]
    pub token_keys: Vec<String>,
    /// Where the entry came from: "connect-sync" (my devices, refreshed from offers) or "saved".
    #[serde(default)]
    pub source: String,
}

impl Peer {
    pub fn public(&self) -> Option<[u8; 32]> {
        store::unb64_32(&self.key)
    }

    pub fn id(&self) -> String {
        self.public().map(|k| keys::device_id(&k)).unwrap_or_default()
    }

    pub fn token_keys(&self) -> Vec<[u8; 32]> {
        self.token_keys.iter().filter_map(|k| store::unb64_32(k)).collect()
    }
}

#[derive(Default, Serialize, Deserialize)]
struct Stored {
    v: u32,
    peers: Vec<Peer>,
}

/// The trust store: `trust.json` in the state directory, keyed by device id.
pub struct TrustStore {
    path: PathBuf,
    peers: BTreeMap<String, Peer>,
}

impl TrustStore {
    pub fn load(dir: &Path) -> std::io::Result<TrustStore> {
        let path = dir.join("trust.json");
        let stored: Stored = store::read_json(&path)?.unwrap_or_default();
        let peers = stored.peers.into_iter().filter(|p| p.public().is_some()).map(|p| (p.id(), p)).collect();
        Ok(TrustStore { path, peers })
    }

    fn save(&self) -> std::io::Result<()> {
        store::write_json_private(&self.path, &Stored { v: 1, peers: self.peers.values().cloned().collect() })
    }

    pub fn get(&self, id: &str) -> Option<&Peer> {
        self.peers.get(id)
    }

    pub fn by_key(&self, public: &[u8; 32]) -> Option<&Peer> {
        self.peers.get(&keys::device_id(public))
    }

    pub fn trust_of(&self, public: &[u8; 32]) -> Trust {
        self.by_key(public).map(|p| p.trust).unwrap_or(Trust::Everyone)
    }

    pub fn peers(&self) -> impl Iterator<Item = &Peer> {
        self.peers.values()
    }

    pub fn put(&mut self, peer: Peer) -> std::io::Result<()> {
        self.peers.insert(peer.id(), peer);
        self.save()
    }

    pub fn remove(&mut self, id: &str) -> std::io::Result<bool> {
        let removed = self.peers.remove(id).is_some();
        if removed {
            self.save()?;
        }
        Ok(removed)
    }

    // Fed by Connect Sync's nearby offers (next step); exercised by the tests now.
    #[allow(dead_code)]
    /// Replace every "connect-sync" entry with the current member offers. A device that left the account
    /// stops being "mine" here.
    pub fn replace_mine(&mut self, members: Vec<Peer>) -> std::io::Result<()> {
        self.peers.retain(|_, p| p.source != "connect-sync");
        for m in members {
            let id = m.id();
            if self.peers.get(&id).map(|p| p.trust == Trust::Blocked).unwrap_or(false) {
                continue;
            }
            self.peers.insert(id, m);
        }
        self.save()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reach_admits() {
        assert!(!Reach::Nobody.admits(Trust::Mine));
        assert!(Reach::MyDevices.admits(Trust::Mine));
        assert!(!Reach::MyDevices.admits(Trust::Contact));
        assert!(Reach::Contacts.admits(Trust::Known));
        assert!(!Reach::Contacts.admits(Trust::Everyone));
        assert!(Reach::Everyone.admits(Trust::Everyone));
        assert!(!Reach::Everyone.admits(Trust::Blocked));
    }

    #[test]
    fn store_round_trip_and_mine_refresh() {
        let dir = std::env::temp_dir().join(format!("nearby-trust-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut t = TrustStore::load(&dir).unwrap();
        let peer = |k: u8, trust, source: &str| Peer {
            key: store::b64(&[k; 32]),
            name: format!("p{k}"),
            trust,
            contact: String::new(),
            kind: "computer".into(),
            token_keys: vec![],
            source: source.into(),
        };
        t.put(peer(1, Trust::Mine, "connect-sync")).unwrap();
        t.put(peer(2, Trust::Known, "saved")).unwrap();
        t.replace_mine(vec![peer(3, Trust::Mine, "connect-sync")]).unwrap();
        let t = TrustStore::load(&dir).unwrap();
        assert_eq!(t.trust_of(&[1; 32]), Trust::Everyone);
        assert_eq!(t.trust_of(&[2; 32]), Trust::Known);
        assert_eq!(t.trust_of(&[3; 32]), Trust::Mine);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
