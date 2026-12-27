// SPDX-License-Identifier: Apache-2.0
//! Stage A of the first installation on a real phone: does Luma's helper start
//! on it, and does it find what it needs? This program can't write or unlock
//! anything. The commands that could are in `luma-phone-install`, which it
//! doesn't use.

pub mod ask;
pub mod look;

use look::Helper;
use sha2::{Digest, Sha256};
use std::path::Path;

const HELPERS: &str = include_str!("../helpers.txt");

/// The helper image in `folder`: `luma-helper-*.bin` or `boot.img`, whichever
/// has a digest on the list.
pub fn helper(folder: &Path) -> Result<Helper, String> {
    let known: Vec<(&str, u64, &str)> = HELPERS
        .lines()
        .filter(|l| !l.starts_with('#'))
        .filter_map(|l| {
            let mut w = l.split_whitespace();
            Some((w.next()?, w.next()?.parse().ok()?, w.next()?))
        })
        .collect();
    let all = std::fs::read_dir(folder).map_err(|e| format!("{}: {e}", folder.display()))?;
    for path in all.flatten().map(|e| e.path()) {
        let size = std::fs::metadata(&path).map_or(0, |m| if m.is_file() { m.len() } else { 0 });
        if !known.iter().any(|k| k.1 == size) {
            continue;
        }
        let data = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let sha256: String = Sha256::digest(&data).iter().map(|b| format!("{b:02x}")).collect();
        if let Some(k) = known.iter().find(|k| k.2 == sha256) {
            return Ok(Helper { product: k.0.into(), sha256, data });
        }
    }
    Err(format!("{}: the helper image isn't there, or it is another one than this program was made for.", folder.display()))
}
