// SPDX-License-Identifier: Apache-2.0
//! Test signatures. Releases are signed where the release keys are, with
//! `minisign -S -t "<comment>"`; the comments are the ones here.

use luma_phone_install::chunks::ChunkList;
use minisign::{KeyPair, PublicKey, SecretKey};
use std::io::Cursor;

pub struct TestKey {
    public: PublicKey,
    secret: SecretKey,
}

pub fn catalogue_comment(generated_utc: &str) -> String {
    format!("luma-imager-catalog schema=1 generated_utc={generated_utc}")
}

pub fn list_comment(l: &ChunkList) -> String {
    format!("luma-chunk-list image={} build={}", l.image, l.build)
}

impl TestKey {
    pub fn new() -> TestKey {
        let KeyPair { pk, sk } = KeyPair::generate_unencrypted_keypair().expect("random numbers");
        TestKey { public: pk, secret: sk }
    }

    /// Reads what `secret_text` gave. Not minisign's own key file: a test key
    /// should not work anywhere else.
    pub fn read(secret: &str) -> Result<TestKey, String> {
        let h = secret.trim().strip_prefix("luma-test-key:").ok_or("not a test key")?;
        let bytes: Option<Vec<u8>> = (0..h.len() / 2).map(|i| u8::from_str_radix(h.get(i * 2..i * 2 + 2)?, 16).ok()).collect();
        let secret = SecretKey::from_bytes(&bytes.ok_or("not a test key")?).map_err(|e| e.to_string())?;
        let public = PublicKey::from_secret_key(&secret).map_err(|e| e.to_string())?;
        Ok(TestKey { public, secret })
    }

    pub fn secret_text(&self) -> String {
        format!("luma-test-key:{}\n", luma_phone_install::chunks::hex(&self.secret.to_bytes()))
    }

    /// The form `Trust::testing` takes.
    pub fn public_text(&self) -> String {
        self.public.to_base64()
    }

    pub fn sign(&self, data: &[u8], comment: &str) -> Vec<u8> {
        minisign::sign(Some(&self.public), &self.secret, Cursor::new(data), Some(comment), Some("signature from a TEST key"))
            .expect("sign")
            .into_string()
            .into_bytes()
    }
}

impl Default for TestKey {
    fn default() -> Self {
        TestKey::new()
    }
}
