// SPDX-License-Identifier: Apache-2.0
//! Rotating discovery tokens (docs/beam/protocol-outline.md §1).

use hmac::{Hmac, Mac};
use sha2::Sha256;

pub const EPOCH_SECONDS: u64 = 900;

pub fn now() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

pub fn epoch(unix: u64) -> u64 {
    unix / EPOCH_SECONDS
}

pub fn token(key: &[u8; 32], epoch: u64) -> [u8; 32] {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("HMAC key");
    mac.update(b"luma-nearby/1 token");
    mac.update(&epoch.to_be_bytes());
    mac.finalize().into_bytes().into()
}

/// The first `len` bytes of the token for `key` at `epoch`.
pub fn short(key: &[u8; 32], epoch: u64, len: usize) -> Vec<u8> {
    token(key, epoch)[..len].to_vec()
}

/// Whether `seen` (a prefix of 8 or 16 bytes) is the token of `key` in the epoch of `unix`, or the one
/// before or after it.
pub fn matches(key: &[u8; 32], seen: &[u8], unix: u64) -> bool {
    if seen.len() < 8 || seen.len() > 32 {
        return false;
    }
    let e = epoch(unix);
    [e.saturating_sub(1), e, e + 1].iter().any(|&x| constant_eq(&token(key, x)[..seen.len()], seen))
}

fn constant_eq(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tokens_rotate_and_match_neighbours() {
        let k = [1u8; 32];
        let t = 1_800_000_000;
        assert_ne!(short(&k, epoch(t), 16), short(&k, epoch(t) + 1, 16));
        assert!(matches(&k, &short(&k, epoch(t), 16), t));
        assert!(matches(&k, &short(&k, epoch(t) + 1, 8), t));
        assert!(!matches(&k, &short(&k, epoch(t) + 2, 16), t));
        assert!(!matches(&[2u8; 32], &short(&k, epoch(t), 16), t));
        assert!(!matches(&k, &[0u8; 4], t));
    }
}
