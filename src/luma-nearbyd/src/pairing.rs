// SPDX-License-Identifier: Apache-2.0
//! One-time code pairing: SPAKE2 over the Ed25519 group, key confirmation bound to the QUIC
//! connection's TLS exporter (protocol-outline §3, stream 0x02).

use hkdf::Hkdf;
use hmac::{Hmac, Mac};
use rand::Rng;
use sha2::Sha256;
use spake2::{Ed25519Group, Identity, Password, Spake2};

pub const CODE_DIGITS: usize = 6;
pub const MAX_ATTEMPTS: u32 = 3;
pub const TIMEOUT_SECONDS: u64 = 120;
const EXPORTER_LABEL: &[u8] = b"EXPORTER-luma-nearby-pairing";

pub fn new_code() -> String {
    format!("{:06}", rand::rngs::OsRng.gen_range(0..1_000_000))
}

pub fn valid_code(code: &str) -> bool {
    code.len() == CODE_DIGITS && code.bytes().all(|b| b.is_ascii_digit())
}

/// 32 bytes of the connection's TLS exporter, so a code authenticates exactly this connection.
pub fn exporter(conn: &quinn::Connection) -> Option<[u8; 32]> {
    let mut out = [0u8; 32];
    conn.export_keying_material(&mut out, EXPORTER_LABEL, b"").ok()?;
    Some(out)
}

pub struct Side(Spake2<Ed25519Group>);

/// Start as A (the device that types the code; the dialler). `a` and `b` are the two transport keys.
pub fn start_a(code: &str, a: &[u8; 32], b: &[u8; 32]) -> (Side, Vec<u8>) {
    let (s, msg) = Spake2::<Ed25519Group>::start_a(&Password::new(code.as_bytes()), &Identity::new(a), &Identity::new(b));
    (Side(s), msg)
}

/// Start as B (the device that shows the code).
pub fn start_b(code: &str, a: &[u8; 32], b: &[u8; 32]) -> (Side, Vec<u8>) {
    let (s, msg) = Spake2::<Ed25519Group>::start_b(&Password::new(code.as_bytes()), &Identity::new(a), &Identity::new(b));
    (Side(s), msg)
}

impl Side {
    pub fn finish(self, inbound: &[u8]) -> Option<Vec<u8>> {
        self.0.finish(inbound).ok()
    }
}

/// The confirmation tag for `role` ("a" or "b") from the SPAKE2 key and the TLS exporter.
pub fn confirm(key: &[u8], exporter: &[u8; 32], role: &str) -> Vec<u8> {
    let hk = Hkdf::<Sha256>::new(Some(exporter), key);
    let mut ck = [0u8; 32];
    hk.expand(b"luma-nearby/1 pairing confirm", &mut ck).expect("HKDF");
    let mut mac = Hmac::<Sha256>::new_from_slice(&ck).expect("HMAC");
    mac.update(role.as_bytes());
    mac.finalize().into_bytes().to_vec()
}

pub fn confirm_ok(expected: &[u8], got: &[u8]) -> bool {
    expected.len() == got.len() && expected.iter().zip(got).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn same_code_agrees_wrong_code_does_not() {
        let (a, b) = ([1u8; 32], [2u8; 32]);
        let x = [9u8; 32];
        let code = new_code();
        assert!(valid_code(&code));
        let (sa, ma) = start_a(&code, &a, &b);
        let (sb, mb) = start_b(&code, &a, &b);
        let ka = sa.finish(&mb).unwrap();
        let kb = sb.finish(&ma).unwrap();
        assert!(confirm_ok(&confirm(&kb, &x, "a"), &confirm(&ka, &x, "a")));
        assert!(!confirm_ok(&confirm(&kb, &x, "b"), &confirm(&ka, &x, "a")));
        let (sa, ma) = start_a("000000", &a, &b);
        let (sb, mb) = start_b(if code == "000000" { "111111" } else { &code }, &a, &b);
        let ka = sa.finish(&mb).unwrap();
        let kb = sb.finish(&ma).unwrap();
        assert!(!confirm_ok(&confirm(&kb, &x, "a"), &confirm(&ka, &x, "a")));
        // Bound to the connection: another exporter fails.
        assert!(!confirm_ok(&confirm(&kb, &[8u8; 32], "a"), &confirm(&kb, &x, "a")));
    }
}
