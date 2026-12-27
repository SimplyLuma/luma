// SPDX-License-Identifier: Apache-2.0
//! What the server side of the phone installer needs: images cut into pieces
//! with a signed list, and recipes turned into catalogue entries.

pub mod catalogue;
pub mod cut;
pub mod serve;
pub mod sign;
pub mod sparse;

use sha2::{Digest, Sha256};

pub fn sha256(data: &[u8]) -> String {
    luma_phone_install::chunks::hex(&Sha256::digest(data))
}

/// A chunk list as it is signed and published.
pub fn list_json(l: &luma_phone_install::chunks::ChunkList) -> Vec<u8> {
    serde_json::to_vec_pretty(l).expect("json")
}
