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
    /// My devices: its id in the account.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub device: String,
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mine_for: Option<String>,
    peers: Vec<Peer>,
}

/// The trust store: `trust.json` in the state directory, keyed by device id. What the person saved or blocked and
/// the signed-in account's devices are kept apart, so a paired device outlives the account it is also in.
pub struct TrustStore {
    path: PathBuf,
    saved: BTreeMap<String, Peer>,
    mine: BTreeMap<String, Peer>,
    /// The sign-in `mine` is for. The keys say it too, but a locked keyring can't be written when the sign-in ends:
    /// then this one tells the next start that the token it finds there is from before.
    pub mine_for: Option<String>,
}

const CONNECT_SYNC: &str = "connect-sync";

impl TrustStore {
    pub fn load(dir: &Path) -> std::io::Result<TrustStore> {
        let path = dir.join("trust.json");
        let stored: Stored = store::read_json(&path)?.unwrap_or_default();
        let mine_for = stored.mine_for;
        let (mine, saved) = stored
            .peers
            .into_iter()
            .filter(|p| p.public().is_some())
            .map(|p| (p.id(), p))
            .partition(|(_, p): &(String, Peer)| p.source == CONNECT_SYNC);
        Ok(TrustStore { path, saved, mine, mine_for })
    }

    pub fn save(&self) -> std::io::Result<()> {
        // Saved first: a version that keeps one entry per device takes the last one.
        store::write_json_private(&self.path, &Stored { v: 1, mine_for: self.mine_for.clone(), peers: self.saved.values().chain(self.mine.values()).cloned().collect() })
    }

    /// A blocked device is blocked; else the account's entry goes before the saved one.
    pub fn get(&self, id: &str) -> Option<&Peer> {
        let saved = self.saved.get(id);
        saved.filter(|p| p.trust == Trust::Blocked).or_else(|| self.mine.get(id)).or(saved)
    }

    pub fn by_key(&self, public: &[u8; 32]) -> Option<&Peer> {
        self.get(&keys::device_id(public))
    }

    pub fn trust_of(&self, public: &[u8; 32]) -> Trust {
        self.by_key(public).map(|p| p.trust).unwrap_or(Trust::Everyone)
    }

    pub fn peers(&self) -> impl Iterator<Item = &Peer> {
        let only_mine = self.mine.keys().filter(|id| !self.saved.contains_key(*id));
        self.saved.keys().chain(only_mine).filter_map(|id| self.get(id))
    }

    /// The signed-in account's devices, blocked ones too.
    pub fn mine(&self) -> &BTreeMap<String, Peer> {
        &self.mine
    }

    /// Save a device the person paired, or block one.
    pub fn put(&mut self, peer: Peer) -> std::io::Result<()> {
        self.saved.insert(peer.id(), peer);
        self.save()
    }

    /// Forget a saved or blocked device.
    pub fn remove(&mut self, id: &str) -> std::io::Result<bool> {
        let removed = self.saved.remove(id).is_some();
        if removed {
            self.save()?;
        }
        Ok(removed)
    }

    /// The account's devices are exactly `members` now. A device that left the account stops being "mine" here.
    pub fn replace_mine(&mut self, members: Vec<Peer>) -> std::io::Result<()> {
        self.mine = members.into_iter().map(|m| (m.id(), m)).collect();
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
            device: String::new(),
        };
        t.replace_mine(vec![peer(1, Trust::Mine, "connect-sync")]).unwrap();
        t.put(peer(2, Trust::Known, "saved")).unwrap();
        t.replace_mine(vec![peer(3, Trust::Mine, "connect-sync")]).unwrap();
        let t = TrustStore::load(&dir).unwrap();
        assert_eq!(t.trust_of(&[1; 32]), Trust::Everyone);
        assert_eq!(t.trust_of(&[2; 32]), Trust::Known);
        assert_eq!(t.trust_of(&[3; 32]), Trust::Mine);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_saved_device_outlives_the_account_it_is_in() {
        let dir = std::env::temp_dir().join(format!("nearby-trust-saved-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let peer = |k: u8, trust, source: &str| Peer {
            key: store::b64(&[k; 32]),
            name: format!("{source} {k}"),
            trust,
            contact: String::new(),
            kind: String::new(),
            token_keys: vec![],
            source: source.into(),
            device: String::new(),
        };
        let mut t = TrustStore::load(&dir).unwrap();
        t.put(peer(1, Trust::Known, "saved")).unwrap();
        t.put(peer(2, Trust::Blocked, "saved")).unwrap();
        t.replace_mine((1..=3).map(|k| peer(k, Trust::Mine, "connect-sync")).collect()).unwrap();
        let mut t = TrustStore::load(&dir).unwrap();
        let trust = |t: &TrustStore| [1u8, 2, 3].map(|k| t.trust_of(&[k; 32]));
        assert_eq!(trust(&t), [Trust::Mine, Trust::Blocked, Trust::Mine]);
        assert_eq!(t.peers().count(), 3);
        t.replace_mine(vec![]).unwrap();
        let t = TrustStore::load(&dir).unwrap();
        assert_eq!(trust(&t), [Trust::Known, Trust::Blocked, Trust::Everyone]);
        assert_eq!(t.peers().count(), 2);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
