// SPDX-License-Identifier: Apache-2.0
//! Device transport keys (ADR-054 §1, §6a): Ed25519, used as the TLS 1.3 raw public key (RFC 7250) of
//! every QUIC connection and to sign candidate offers. Offers are sealed to the recipient's key, converted
//! to X25519, so a rendezvous carries ciphertext only.
use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::ChaCha20Poly1305;
use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use hkdf::Hkdf;
use rand::rngs::OsRng;
use rand::RngCore;
use sha2::{Digest, Sha256};
use std::fmt;
use std::io;
use std::path::Path;

/// A device's Ed25519 transport public key.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct PeerKey(pub [u8; 32]);

impl PeerKey {
    pub fn to_hex(&self) -> String {
        hex::encode(self.0)
    }
    pub fn from_hex(s: &str) -> Option<Self> {
        let v = hex::decode(s.trim()).ok()?;
        Some(PeerKey(v.try_into().ok()?))
    }
    /// Short form for logs and the viewer: first 8 bytes of SHA-256, hex.
    pub fn short(&self) -> String {
        hex::encode(&Sha256::digest(self.0)[..8])
    }
    /// SubjectPublicKeyInfo DER of the Ed25519 key, the RFC 7250 certificate entry.
    pub fn spki(&self) -> Vec<u8> {
        let mut v = SPKI_PREFIX.to_vec();
        v.extend_from_slice(&self.0);
        v
    }
    pub fn from_spki(der: &[u8]) -> Option<Self> {
        if der.len() == 44 && der[..12] == SPKI_PREFIX {
            Some(PeerKey(der[12..].try_into().ok()?))
        } else {
            None
        }
    }
    fn x25519(&self) -> Option<x25519_dalek::PublicKey> {
        let vk = VerifyingKey::from_bytes(&self.0).ok()?;
        Some(x25519_dalek::PublicKey::from(vk.to_montgomery().to_bytes()))
    }
}

impl fmt::Debug for PeerKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "PeerKey({})", self.short())
    }
}
impl fmt::Display for PeerKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.short())
    }
}

const SPKI_PREFIX: [u8; 12] = [0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00];
const SIGNAL_CONTEXT: &[u8] = b"luma-hop-signal-v1";
const SEAL_INFO: &[u8] = b"luma-hop-offer-v1";

/// This device's transport key pair.
#[derive(Clone)]
pub struct Identity {
    signing: SigningKey,
}

impl Identity {
    pub fn generate() -> Self {
        Identity { signing: SigningKey::generate(&mut OsRng) }
    }
    pub fn from_seed(seed: [u8; 32]) -> Self {
        Identity { signing: SigningKey::from_bytes(&seed) }
    }
    /// Loads the 32-byte seed at `path`, making it (mode 0600) when it does not exist.
    pub fn load_or_create(path: &Path) -> io::Result<Self> {
        match std::fs::read(path) {
            Ok(bytes) => {
                let seed: [u8; 32] = bytes
                    .try_into()
                    .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "key file is not 32 bytes"))?;
                Ok(Self::from_seed(seed))
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                let id = Self::generate();
                if let Some(dir) = path.parent() {
                    std::fs::create_dir_all(dir)?;
                }
                use std::io::Write;
                use std::os::unix::fs::OpenOptionsExt;
                let mut f = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(path)?;
                f.write_all(&id.signing.to_bytes())?;
                Ok(id)
            }
            Err(e) => Err(e),
        }
    }
    /// The key from an Ed25519 PKCS#8 document (v1, or v2 with the public key, as ring writes it).
    pub fn from_pkcs8(der: &[u8]) -> Option<Self> {
        use ed25519_dalek::pkcs8::DecodePrivateKey;
        SigningKey::from_pkcs8_der(der).ok().map(|signing| Identity { signing })
    }
    pub fn public(&self) -> PeerKey {
        PeerKey(self.signing.verifying_key().to_bytes())
    }
    pub fn pkcs8(&self) -> Vec<u8> {
        use ed25519_dalek::pkcs8::EncodePrivateKey;
        self.signing.to_pkcs8_der().expect("ed25519 pkcs8").as_bytes().to_vec()
    }
    pub fn sign(&self, msg: &[u8]) -> [u8; 64] {
        self.signing.sign(msg).to_bytes()
    }
    fn x25519(&self) -> x25519_dalek::StaticSecret {
        x25519_dalek::StaticSecret::from(self.signing.to_scalar_bytes())
    }
}

pub fn verify(key: &PeerKey, msg: &[u8], sig: &[u8]) -> bool {
    let Ok(vk) = VerifyingKey::from_bytes(&key.0) else { return false };
    let Ok(sig) = Signature::from_slice(sig) else { return false };
    vk.verify_strict(msg, &sig).is_ok()
}

/// A signal: `from ‖ to ‖ ephemeral X25519 ‖ ciphertext ‖ signature(from)`. The plaintext is sealed with
/// ChaCha20-Poly1305 under HKDF(ECDH(ephemeral, to)), associated data `from ‖ to`; the signature covers
/// the context string and everything before it.
pub fn seal_signal(me: &Identity, to: &PeerKey, plaintext: &[u8]) -> Option<Vec<u8>> {
    let from = me.public();
    let eph = x25519_dalek::StaticSecret::random_from_rng(OsRng);
    let eph_pub = x25519_dalek::PublicKey::from(&eph);
    let shared = eph.diffie_hellman(&to.x25519()?);
    let key = seal_key(shared.as_bytes(), eph_pub.as_bytes(), &to.0);
    let mut ad = from.0.to_vec();
    ad.extend_from_slice(&to.0);
    let ct = ChaCha20Poly1305::new((&key).into())
        .encrypt(&[0u8; 12].into(), Payload { msg: plaintext, aad: &ad })
        .ok()?;
    let mut out = Vec::with_capacity(96 + ct.len() + 64);
    out.extend_from_slice(&from.0);
    out.extend_from_slice(&to.0);
    out.extend_from_slice(eph_pub.as_bytes());
    out.extend_from_slice(&ct);
    let mut signed = SIGNAL_CONTEXT.to_vec();
    signed.extend_from_slice(&out);
    out.extend_from_slice(&me.sign(&signed));
    Some(out)
}

/// The sender of a signal, without opening it (a rendezvous routes on `from` and `to`).
pub fn signal_route(signal: &[u8]) -> Option<(PeerKey, PeerKey)> {
    if signal.len() < 96 + 16 + 64 {
        return None;
    }
    Some((PeerKey(signal[..32].try_into().ok()?), PeerKey(signal[32..64].try_into().ok()?)))
}

/// Checks the signature and opens a signal addressed to `me`. Returns the sender and the plaintext.
pub fn open_signal(me: &Identity, signal: &[u8]) -> Option<(PeerKey, Vec<u8>)> {
    let (from, to) = signal_route(signal)?;
    if to != me.public() {
        return None;
    }
    let (body, sig) = signal.split_at(signal.len() - 64);
    let mut signed = SIGNAL_CONTEXT.to_vec();
    signed.extend_from_slice(body);
    if !verify(&from, &signed, sig) {
        return None;
    }
    let eph_pub: [u8; 32] = body[64..96].try_into().ok()?;
    let shared = me.x25519().diffie_hellman(&x25519_dalek::PublicKey::from(eph_pub));
    let key = seal_key(shared.as_bytes(), &eph_pub, &to.0);
    let mut ad = from.0.to_vec();
    ad.extend_from_slice(&to.0);
    let pt = ChaCha20Poly1305::new((&key).into())
        .decrypt(&[0u8; 12].into(), Payload { msg: &body[96..], aad: &ad })
        .ok()?;
    Some((from, pt))
}

fn seal_key(shared: &[u8], eph: &[u8], to: &[u8]) -> [u8; 32] {
    let mut salt = eph.to_vec();
    salt.extend_from_slice(to);
    let mut okm = [0u8; 32];
    Hkdf::<Sha256>::new(Some(&salt), shared).expand(SEAL_INFO, &mut okm).expect("hkdf");
    okm
}

pub fn random<const N: usize>() -> [u8; N] {
    let mut b = [0u8; N];
    OsRng.fill_bytes(&mut b);
    b
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signal_round_trip_and_tamper() {
        let a = Identity::generate();
        let b = Identity::generate();
        let c = Identity::generate();
        let s = seal_signal(&a, &b.public(), b"candidates").unwrap();
        assert_eq!(signal_route(&s), Some((a.public(), b.public())));
        assert_eq!(open_signal(&b, &s), Some((a.public(), b"candidates".to_vec())));
        assert!(open_signal(&c, &s).is_none(), "only the recipient opens it");
        for i in [0, 40, 70, 100, s.len() - 1] {
            let mut t = s.clone();
            t[i] ^= 1;
            assert!(open_signal(&b, &t).is_none(), "byte {i} flipped");
        }
    }

    #[test]
    fn spki_round_trip() {
        let a = Identity::generate().public();
        assert_eq!(PeerKey::from_spki(&a.spki()), Some(a));
        assert_eq!(PeerKey::from_hex(&a.to_hex()), Some(a));
    }
}
