// SPDX-License-Identifier: Apache-2.0
//! This device's Ed25519 transport key and token keys (ADR-059 §2, ADR-054 §1.1).

use std::path::Path;
use std::sync::Arc;

use ed25519_dalek::pkcs8::EncodePrivateKey;
use ed25519_dalek::SigningKey;
use rand::RngCore;
use rustls::pki_types::{CertificateDer, PrivatePkcs8KeyDer, SubjectPublicKeyInfoDer};
use rustls::sign::CertifiedKey;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::store;

/// DER prefix of an Ed25519 SubjectPublicKeyInfo (RFC 8410).
const SPKI_PREFIX: [u8; 12] = [0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00];

pub fn spki(public: &[u8; 32]) -> Vec<u8> {
    let mut der = SPKI_PREFIX.to_vec();
    der.extend_from_slice(public);
    der
}

/// The raw Ed25519 key inside an SPKI, if it is one.
pub fn public_from_spki(der: &[u8]) -> Option<[u8; 32]> {
    if der.len() == 44 && der[..12] == SPKI_PREFIX {
        der[12..].try_into().ok()
    } else {
        None
    }
}

/// `nd-` + the first 16 hex characters of SHA-256 over the public key.
pub fn device_id(public: &[u8; 32]) -> String {
    let digest = Sha256::digest(public);
    format!("nd-{}", hex(&digest[..8]))
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[derive(Serialize, Deserialize)]
struct Stored {
    v: u32,
    transport: String,
    mine_token: String,
    contacts_token: String,
    /// Absent from a version that didn't keep it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mine_for: Option<String>,
}

pub const KEYS_FILE: &str = "keys.json";

#[derive(Clone)]
pub struct Keys {
    signing: SigningKey,
    pub mine_token: [u8; 32],
    pub contacts_token: [u8; 32],
    /// The Connect sign-in (its device id, "" when signed out) that `mine_token` and the "mine" list are for.
    pub mine_for: Option<String>,
}

fn random32() -> [u8; 32] {
    let mut b = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut b);
    b
}

impl Keys {
    /// Load the keys from `dir/keys.json` (0600), creating them on first use.
    pub fn load_or_create(dir: &Path) -> std::io::Result<Keys> {
        if let Some(keys) = Keys::from_file(dir)? {
            return Ok(keys);
        }
        let keys = Keys::generate();
        keys.save(dir)?;
        Ok(keys)
    }

    pub fn generate() -> Keys {
        Keys { signing: SigningKey::from_bytes(&random32()), mine_token: random32(), contacts_token: random32(), mine_for: None }
    }

    /// The keys in `dir/keys.json`, if the file exists.
    pub fn from_file(dir: &Path) -> std::io::Result<Option<Keys>> {
        match store::read_json::<Stored>(&dir.join(KEYS_FILE))? {
            Some(stored) => Keys::from_stored(stored).map(Some),
            None => Ok(None),
        }
    }

    fn from_stored(stored: Stored) -> std::io::Result<Keys> {
        let t = store::unb64_32(&stored.transport);
        let m = store::unb64_32(&stored.mine_token);
        let c = store::unb64_32(&stored.contacts_token);
        if let (Some(t), Some(m), Some(c)) = (t, m, c) {
            return Ok(Keys { signing: SigningKey::from_bytes(&t), mine_token: m, contacts_token: c, mine_for: stored.mine_for });
        }
        Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "stored keys are damaged"))
    }

    /// Another sign-in, or none: a new "my devices" token, so whoever was given the old one can't find this device by it.
    pub fn renew_mine(&mut self, sign_in: &str) {
        self.mine_token = random32();
        self.mine_for = Some(sign_in.to_string());
    }

    fn stored(&self) -> Stored {
        Stored {
            v: 1,
            transport: store::b64(self.signing.as_bytes()),
            mine_token: store::b64(&self.mine_token),
            contacts_token: store::b64(&self.contacts_token),
            mine_for: self.mine_for.clone(),
        }
    }

    /// The keys as the JSON document kept in keys.json or the Secret Service.
    pub fn to_json(&self) -> Vec<u8> {
        serde_json::to_vec(&self.stored()).expect("keys JSON")
    }

    pub fn from_json(bytes: &[u8]) -> std::io::Result<Keys> {
        let stored = serde_json::from_slice::<Stored>(bytes)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        Keys::from_stored(stored)
    }

    pub fn save(&self, dir: &Path) -> std::io::Result<()> {
        store::write_json_private(&dir.join(KEYS_FILE), &self.stored())
    }

    pub fn public(&self) -> [u8; 32] {
        self.signing.verifying_key().to_bytes()
    }

    pub fn id(&self) -> String {
        device_id(&self.public())
    }

    /// The rustls key for RFC 7250 raw public key authentication.
    pub fn certified(&self) -> Arc<CertifiedKey> {
        let pkcs8 = self.signing.to_pkcs8_der().expect("Ed25519 PKCS#8");
        let der = PrivatePkcs8KeyDer::from(pkcs8.as_bytes().to_vec());
        let signer = rustls::crypto::ring::sign::any_eddsa_type(&der).expect("Ed25519 signer");
        let spki = SubjectPublicKeyInfoDer::from(spki(&self.public()));
        Arc::new(CertifiedKey::new(vec![CertificateDer::from(spki.to_vec())], signer))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spki_round_trip_and_id() {
        let k = [7u8; 32];
        assert_eq!(public_from_spki(&spki(&k)), Some(k));
        assert_eq!(public_from_spki(&[0u8; 44]), None);
        let id = device_id(&k);
        assert!(id.starts_with("nd-") && id.len() == 19);
    }

    #[test]
    fn keys_persist() {
        let dir = std::env::temp_dir().join(format!("nearby-keys-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let a = Keys::load_or_create(&dir).unwrap();
        let b = Keys::load_or_create(&dir).unwrap();
        assert_eq!(a.public(), b.public());
        assert_eq!(a.mine_token, b.mine_token);
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(dir.join("keys.json")).unwrap().permissions().mode();
        assert_eq!(mode & 0o077, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
