// SPDX-License-Identifier: Apache-2.0
//! Signed documents. A [`Signed`] exists only when its signature was right, and
//! the engine takes nothing else.

use minisign_verify::{PublicKey, Signature};

/// The Luma update-graph key (config/os/keys/luma-update-graph.pub), the one
/// Imager's catalogue is signed with.
const LUMA: &str = "RWRDS3jtjw9qdvQCeGSjoTFyrfbPMTjDcFHlKOy7Gr9Ot+nH0ASjW48c";

pub struct Trust(PublicKey);

impl Trust {
    pub fn luma() -> Trust {
        Trust(PublicKey::from_base64(LUMA).expect("built-in key"))
    }

    /// `key` is the second line of a minisign .pub file.
    #[cfg(feature = "testing")]
    pub fn testing(key: &str) -> Option<Trust> {
        PublicKey::from_base64(key.trim()).ok().map(Trust)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Catalogue,
    ChunkList,
}

impl Kind {
    /// The signed comment starts with this, so one kind of document can't be
    /// passed off as another.
    fn comment(self) -> &'static str {
        match self {
            Kind::Catalogue => "luma-imager-catalog ",
            Kind::ChunkList => "luma-chunk-list ",
        }
    }
}

#[derive(Debug)]
pub struct Signed(Vec<u8>);

impl Signed {
    pub fn check(trust: &Trust, kind: Kind, data: Vec<u8>, signature: &[u8]) -> Result<Signed, String> {
        let text = std::str::from_utf8(signature).map_err(|_| "signature is not text".to_string())?;
        let sig = Signature::decode(text).map_err(|e| format!("signature: {e}"))?;
        trust.0.verify(&data, &sig, true).map_err(|e| format!("signature: {e}"))?;
        if !sig.trusted_comment().starts_with(kind.comment()) {
            return Err(format!("signed as something else: {:?}", sig.trusted_comment()));
        }
        Ok(Signed(data))
    }

    pub fn bytes(&self) -> &[u8] {
        &self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_built_in_key_is_the_one_in_the_repository() {
        let file = include_str!("../../../../config/os/keys/luma-update-graph.pub");
        assert_eq!(file.lines().nth(1).unwrap().trim(), LUMA);
        Trust::luma();
    }
}
