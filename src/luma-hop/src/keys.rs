// SPDX-License-Identifier: Apache-2.0
//! The device's Hop key: Ed25519, used as a TLS 1.3 raw public key (RFC 7250). Kept in the person's Secret
//! Service (the login keyring), never in a plain file; without a Secret Service it lives in memory for this run.
use ring::rand::SystemRandom;
use ring::signature::{Ed25519KeyPair, KeyPair};
use std::process::Stdio;
use tokio::io::AsyncWriteExt;

/// DER prefix of an Ed25519 SubjectPublicKeyInfo (RFC 8410); the raw 32-byte key follows.
pub const SPKI_PREFIX: [u8; 12] = [0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00];

pub struct DeviceKey { pub pkcs8: Vec<u8>, pub public: [u8; 32] }

pub fn spki(public: &[u8]) -> Vec<u8> { [&SPKI_PREFIX[..], public].concat() }

/// The raw key in an Ed25519 SPKI, or None for anything else.
pub fn raw_from_spki(der: &[u8]) -> Option<[u8; 32]> {
    (der.len() == 44 && der[..12] == SPKI_PREFIX).then(|| der[12..].try_into().unwrap())
}

impl DeviceKey {
    pub fn generate() -> DeviceKey {
        let doc = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).expect("Ed25519 key generation");
        DeviceKey::from_pkcs8(doc.as_ref().to_vec()).expect("a key just made parses")
    }
    pub fn from_pkcs8(pkcs8: Vec<u8>) -> Option<DeviceKey> {
        let pair = Ed25519KeyPair::from_pkcs8_maybe_unchecked(&pkcs8).ok()?;
        let public = pair.public_key().as_ref().try_into().ok()?;
        Some(DeviceKey { pkcs8, public })
    }
    /// The same key as luma-hop-net's transport identity (its 32-byte seed sits after the PKCS#8 header).
    pub fn identity(&self) -> Option<luma_hop_net::Identity> {
        const HEAD: [u8; 4] = [0x04, 0x22, 0x04, 0x20];
        let at = self.pkcs8.windows(4).position(|w| w == HEAD)? + 4;
        let id = luma_hop_net::Identity::from_seed(self.pkcs8.get(at..at + 32)?.try_into().ok()?);
        (id.public().0 == self.public).then_some(id)
    }
}

const ATTRS: [&str; 4] = ["xdg:schema", "org.projectluma.Hop.DeviceKey", "key", "hop-transport"];

/// The stored key, or a new one stored now. `None` from the keyring: an in-memory key for this run.
pub async fn load_or_create() -> (DeviceKey, bool) {
    if let Ok(out) = tokio::process::Command::new("secret-tool").arg("lookup").args(ATTRS).output().await {
        if out.status.success() {
            if let Some(k) = crate::peers::unhex(String::from_utf8_lossy(&out.stdout).trim()).and_then(DeviceKey::from_pkcs8) {
                return (k, true);
            }
        }
    }
    let key = DeviceKey::generate();
    let stored = store(&key).await;
    (key, stored)
}

async fn store(key: &DeviceKey) -> bool {
    let Ok(mut child) = tokio::process::Command::new("secret-tool")
        .args(["store", "--label=Hop device key"]).args(ATTRS)
        .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null()).spawn() else { return false };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(crate::peers::hex(&key.pkcs8).as_bytes()).await;
    }
    matches!(child.wait().await, Ok(s) if s.success())
}

#[cfg(test)]
mod tests {
    #[test]
    fn transport_identity_is_the_same_key() {
        let k = super::DeviceKey::generate();
        assert_eq!(k.identity().unwrap().public().0, k.public);
    }
    #[test]
    fn spki_roundtrip() {
        let k = super::DeviceKey::generate();
        assert_eq!(super::raw_from_spki(&super::spki(&k.public)), Some(k.public));
        assert_eq!(super::raw_from_spki(&[0u8; 44]), None);
    }
}
