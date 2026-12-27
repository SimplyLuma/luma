// SPDX-License-Identifier: Apache-2.0
//! What the helper knows about the phone it is built for: `phone.json`.

use crate::{Outcome, Refusal};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::Path;

pub const CONFIG: &str = "/etc/luma-phone";

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Phone {
    pub product: String,
    pub name: String,
    /// The device tree's first word for this phone.
    pub compatible: String,
    /// The smallest `userdata` that can be this phone's.
    pub smallest_target: u64,
    /// Partitions of a known size. The phone must have every one of them, once,
    /// with exactly this size: that is how the helper knows the table.
    pub partitions: BTreeMap<String, u64>,
    /// Partitions of the same disk as `userdata`, in front of it.
    pub before_target: Vec<String>,
    /// Partitions this phone must not have.
    pub absent: Vec<String>,
    /// The size of Luma's own boot image. The installed Luma writes it to the
    /// boot slots, so the installation isn't complete without it.
    pub boot_image: u64,
    /// The unit of the installed Luma that marks the running slot good.
    pub mark_good: String,
    /// While this file is there (below `/var`), that unit marks nothing: the
    /// slot is on trial.
    pub on_trial: String,
    /// `/var` of the installed Luma, inside its root file system.
    pub var: String,
    /// Where the installed Luma looks for the firmware, inside `/var`.
    pub firmware: String,
    /// The file that tells the installed Luma which slot Android is in.
    pub android_slot: String,
}

impl Phone {
    pub fn load(config: &Path) -> Outcome<Phone> {
        let path = config.join("phone.json");
        let text = std::fs::read(&path).map_err(|e| Refusal::new("phone", format!("The helper is incomplete ({e}).")))?;
        let phone: Phone =
            serde_json::from_slice(&text).map_err(|e| Refusal::new("phone", format!("The helper is damaged ({e}).")))?;
        for path in [&phone.var, &phone.firmware, &phone.android_slot, &phone.on_trial] {
            if !is_plain_path(path) {
                return Err(Refusal::new("phone", "The helper is damaged (a path in phone.json)."));
            }
        }
        Ok(phone)
    }
}

/// A relative path without `.`, `..` or empty parts.
pub fn is_plain_path(path: &str) -> bool {
    !path.is_empty() && path.split('/').all(|p| !p.is_empty() && p != "." && p != ".." && !p.contains('\0'))
}

/// The phone's serial number, the one the bootloader shows on USB. Pixels hand
/// it over as `dsn` (device serial number) beside the board's data.
pub fn serial() -> Option<String> {
    std::fs::read("/proc/device-tree/chosen/config/dsn")
        .ok()
        .and_then(|b| String::from_utf8(b).ok())
        .map(|s| s.trim_end_matches('\0').to_string())
        .filter(|s| !s.is_empty() && s.len() <= 64 && s.bytes().all(|b| b.is_ascii_alphanumeric()))
        .or_else(|| from_bootloader("serialno"))
}

/// A value the bootloader handed over in its command line, `androidboot.<key>=`.
pub fn from_bootloader(key: &str) -> Option<String> {
    let mut text = String::new();
    for path in ["/proc/device-tree/chosen/luma,bootloader-bootargs", "/proc/bootconfig", "/proc/cmdline"] {
        if let Ok(bytes) = std::fs::read(path) {
            text.push_str(&String::from_utf8_lossy(&bytes).replace(['\0', '\n'], " "));
            text.push(' ');
        }
    }
    find_argument(&text, &format!("androidboot.{key}"))
}

fn find_argument(text: &str, key: &str) -> Option<String> {
    let text = text.replace(" = ", "=");
    text.split_whitespace()
        .filter_map(|word| word.split_once('='))
        .find(|(k, _)| *k == key)
        .map(|(_, v)| v.trim_matches('"').to_string())
        .filter(|v| !v.is_empty() && v.len() <= 64 && v.bytes().all(|b| b.is_ascii_graphic()))
}

/// Is this the hardware the helper was built for? A test machine has no
/// Google device tree and says so on its command line.
pub fn is_running_on(phone: &Phone) -> bool {
    match std::fs::read("/proc/device-tree/compatible") {
        Ok(words) if !words.starts_with(b"linux,dummy-virt") => {
            words.split(|b| *b == 0).any(|w| w == phone.compatible.as_bytes())
        }
        _ => std::fs::read_to_string("/proc/cmdline").is_ok_and(|c| c.split_whitespace().any(|w| w == "luma.phone=test")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bootloader_arguments_in_both_spellings() {
        let text = "a=1 androidboot.serialno=TEST01 androidboot.slot_suffix = \"_b\" x";
        assert_eq!(find_argument(text, "androidboot.serialno").as_deref(), Some("TEST01"));
        assert_eq!(find_argument(text, "androidboot.slot_suffix").as_deref(), Some("_b"));
        assert_eq!(find_argument(text, "androidboot.serial"), None);
        assert_eq!(find_argument("androidboot.serialno=", "androidboot.serialno"), None);
    }

    #[test]
    fn paths_stay_inside() {
        assert!(is_plain_path("var/lib/x.bin"));
        for bad in ["", "/etc", "a/../b", "a//b", "./a", "a/"] {
            assert!(!is_plain_path(bad), "{bad}");
        }
    }
}
