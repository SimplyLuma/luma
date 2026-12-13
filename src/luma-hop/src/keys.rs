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
}

const ATTRS: [&str; 4] = ["xdg:schema", "org.projectluma.Hop.DeviceKey", "key", "hop-transport"];

/// The login keyring is there and open: the Secret Service has a default collection and it is unlocked. Asked over
/// D-Bus, which never prompts; secret-tool would create a missing collection or unlock a locked one, and both ask the
/// person for a password (a keyring dialog at every automatic sign-in, from a service nobody started by hand).
async fn keyring_open() -> bool {
    let Ok(bus) = zbus::Connection::session().await else { return false };
    let ask = async {
        let reply = bus
            .call_method(Some("org.freedesktop.secrets"), "/org/freedesktop/secrets",
                Some("org.freedesktop.Secret.Service"), "ReadAlias", &("default",))
            .await.ok()?;
        let path: zbus::zvariant::OwnedObjectPath = reply.body().deserialize().ok()?;
        if path.as_str() == "/" { return None; }
        let collection = zbus::Proxy::new(&bus, "org.freedesktop.secrets", path.as_str(), "org.freedesktop.Secret.Collection")
            .await.ok()?;
        collection.get_property::<bool>("Locked").await.ok()
    };
    matches!(tokio::time::timeout(std::time::Duration::from_secs(5), ask).await, Ok(Some(false)))
}

/// The stored key, or a new one stored now. Without an open keyring: an in-memory key for this run, and no prompt.
pub async fn load_or_create() -> (DeviceKey, bool) {
    if !keyring_open().await { return (DeviceKey::generate(), false); }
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

/// A new key in place of the stored one. Without an open keyring the next run makes its own (load_or_create).
pub async fn replace() { if keyring_open().await { store(&DeviceKey::generate()).await; } }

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
    fn spki_roundtrip() {
        let k = super::DeviceKey::generate();
        assert_eq!(super::raw_from_spki(&super::spki(&k.public)), Some(k.public));
        assert_eq!(super::raw_from_spki(&[0u8; 44]), None);
    }
}
