// SPDX-License-Identifier: Apache-2.0
//! The device's Hop key: Ed25519, used as a TLS 1.3 raw public key (RFC 7250). Kept in the person's Secret
//! Service (the login keyring), never in a plain file; without a Secret Service it lives in memory for this run.
//! A run has one key: what it offers is what it hops out with, also when the keyring opens later.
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

/// While this file is there the key in the keyring is void: its sign-in ended, maybe with the keyring locked.
fn void_mark() -> std::path::PathBuf {
    std::env::var_os("XDG_STATE_HOME").filter(|d| !d.is_empty()).map(std::path::PathBuf::from)
        .unwrap_or_else(|| std::path::PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".local/state"))
        .join("luma-hop/key-void")
}
/// Anything but a plain "no such file" counts as void: a new key is always safe.
fn is_void() -> bool { !matches!(std::fs::symlink_metadata(void_mark()), Err(e) if e.kind() == std::io::ErrorKind::NotFound) }

/// The stored key is never used again, from now on and after a restart. On disk before this returns.
pub fn void() {
    let mark = void_mark();
    let write = || {
        let dir = mark.parent().unwrap();
        std::fs::create_dir_all(dir)?;
        std::fs::File::create(&mark)?.sync_all()?;
        std::fs::File::open(dir)?.sync_all()
    };
    if let Err(e) = write() { eprintln!("luma-hop: {}: {e}", mark.display()); }
}

/// This run's key and whether it is stored: the stored one, or a new one stored now. Without an open keyring: an
/// in-memory key, and no prompt.
pub async fn load_or_create() -> (std::sync::Arc<DeviceKey>, bool) {
    static RUN: tokio::sync::OnceCell<(std::sync::Arc<DeviceKey>, bool)> = tokio::sync::OnceCell::const_new();
    RUN.get_or_init(|| async { let (k, stored) = load().await; (std::sync::Arc::new(k), stored) }).await.clone()
}

async fn load() -> (DeviceKey, bool) {
    if !keyring_open().await { return (DeviceKey::generate(), false); }
    if is_void() { return new_key().await; }
    if let Ok(out) = tokio::process::Command::new("secret-tool").arg("lookup").args(ATTRS).output().await {
        if out.status.success() {
            if let Some(k) = crate::peers::unhex(String::from_utf8_lossy(&out.stdout).trim()).and_then(DeviceKey::from_pkcs8) {
                return (k, true);
            }
        }
    }
    new_key().await
}

async fn new_key() -> (DeviceKey, bool) {
    let key = DeviceKey::generate();
    let stored = store(&key).await;
    if stored { let _ = std::fs::remove_file(void_mark()); }
    (key, stored)
}

/// A new key in place of the void one, for the next run. Without an open keyring the mark stays until there is one.
pub async fn replace() { if keyring_open().await { new_key().await; } }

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
