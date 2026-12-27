// SPDX-License-Identifier: Apache-2.0
//! The Android on the phone: which version it is, and the firmware Luma takes
//! from it.
//!
//! A version is a file in `/etc/luma-phone/android`: the build's fingerprint
//! and the files with their digests. Another Android version is one more file
//! there and no new code. Everything is read through read-only descriptors by
//! an ext4 reader in this program; no Android partition is ever mounted, so
//! nothing can be replayed or repaired by accident.

use crate::guard::{Guard, Slot};
use crate::lp::{self, Found, Joined};
use crate::{Outcome, Refusal, log, sha256, storage};
use ext4_view::Ext4;
use serde::Deserialize;
use std::path::Path;
use std::sync::Arc;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Version {
    /// `ro.vendor.build.fingerprint`.
    pub fingerprint: String,
    /// The bootloader this build comes with. The computer asks for it, and for
    /// the modem software, before the unlock: the recipe in
    /// `src/luma-phone-install` names the same ones (compared in tests/joined).
    pub bootloader: String,
    /// The modem software this build comes with.
    pub modem: String,
    pub files: Vec<Copy>,
    /// One entry per Wi-Fi chip Luma's driver knows.
    pub wifi: Vec<Wifi>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Copy {
    /// Path in Android's `vendor`.
    pub from: String,
    /// Path below the installed Luma's firmware folder.
    pub to: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Wifi {
    /// What the driver asks for when it has recognised the chip.
    pub driver: String,
    pub files: Vec<Copy>,
}

impl Version {
    fn check(&self) -> Result<(), String> {
        let files = self.files.iter().chain(self.wifi.iter().flat_map(|w| &w.files));
        for f in files {
            if !crate::phone::is_plain_path(&f.from) || !crate::phone::is_plain_path(&f.to) {
                return Err(format!("path {} -> {}", f.from, f.to));
            }
            if !crate::is_sha256(&f.sha256) || f.size == 0 || f.size > 256 << 20 {
                return Err(format!("size or digest of {}", f.from));
            }
        }
        if self.fingerprint.is_empty()
            || self.bootloader.is_empty()
            || self.modem.is_empty()
            || self.files.is_empty()
            || self.wifi.is_empty()
        {
            return Err("empty".into());
        }
        Ok(())
    }

    /// `17 CP41.260814.003.B1`
    pub fn short(&self) -> String {
        short(&self.fingerprint)
    }
}

fn short(fingerprint: &str) -> String {
    // brand/product/device:release/id/incremental:type/keys
    let mut parts = fingerprint.split([':', '/']).skip(3);
    match (parts.next(), parts.next()) {
        (Some(release), Some(id)) => format!("{release} {id}"),
        _ => "unknown".into(),
    }
}

pub fn versions(config: &Path) -> Outcome<Vec<Version>> {
    let damaged = |e: String| {
        log::line(&format!("android: {e}"));
        Refusal::new("android", "The helper's list of Android versions is damaged.")
    };
    let mut all = Vec::new();
    let folder = std::fs::read_dir(config.join("android")).map_err(|e| damaged(e.to_string()))?;
    for entry in folder {
        let path = entry.map_err(|e| damaged(e.to_string()))?.path();
        if path.extension().is_none_or(|e| e != "json") {
            continue;
        }
        let text = std::fs::read(&path).map_err(|e| damaged(e.to_string()))?;
        let version: Version = serde_json::from_slice(&text).map_err(|e| damaged(format!("{}: {e}", path.display())))?;
        version.check().map_err(|e| damaged(format!("{}: {e}", path.display())))?;
        all.push(version);
    }
    all.sort_by(|a, b| a.fingerprint.cmp(&b.fingerprint));
    Ok(all)
}

/// A file of the firmware, checked and held in memory.
pub struct Firmware {
    pub to: String,
    pub sha256: String,
    pub data: Vec<u8>,
}

pub struct Android {
    pub slot: Slot,
    pub version: Version,
    pub firmware: Vec<Firmware>,
}

fn property(text: &str, key: &str) -> Option<String> {
    text.lines().find_map(|l| l.strip_prefix(key)?.strip_prefix('=')).map(|v| v.trim().to_string())
}

/// Android's `vendor`, and whether it came with an update.
struct Vendor {
    fs: Ext4,
    updated: bool,
}

fn unfinished() -> Refusal {
    Refusal::new(
        "update",
        "An Android update isn't finished on this phone. Start Android, leave it on for a few minutes, then try again.",
    )
}

fn open_vendor(guard: &Guard, slot: Slot) -> Outcome<Option<Vendor>> {
    let device = guard.read("super").map_err(|e| storage("super", e))?;
    let size = crate::sys::device_size(&device).map_err(|e| storage("super", e))?;
    let name = format!("vendor{}", slot.suffix());
    let (pieces, updated) = match lp::find(&device, slot, &name, size) {
        Ok(Found::Pieces { pieces, updated }) => (pieces, updated),
        Ok(Found::Nothing) => return Ok(None),
        Err(e) => {
            log::line(&format!("android: {name}: {e}"));
            return Ok(None);
        }
    };
    match Ext4::load(Box::new(Joined { device: Arc::new(device), pieces })) {
        Ok(fs) => Ok(Some(Vendor { fs, updated })),
        Err(e) => {
            log::line(&format!("android: {name}: {e}"));
            if updated { Err(unfinished()) } else { Ok(None) }
        }
    }
}

/// The version string of the Android on the phone, known or not.
pub fn describe(guard: &Guard) -> Option<String> {
    Slot::BOTH.into_iter().find_map(|slot| {
        let Vendor { fs, .. } = open_vendor(guard, slot).ok()??;
        let properties = fs.read_to_string("/build.prop").ok()?;
        property(&properties, "ro.vendor.build.fingerprint").map(|f| short(&f))
    })
}

/// Find Android, recognise its version and read every file Luma needs.
/// `first` is the slot the bootloader named; `wifi` is the driver's name for
/// the Wi-Fi chip, when it has recognised one.
pub fn read(guard: &Guard, versions: &[Version], first: Option<Slot>, wifi: Option<&str>) -> Outcome<Android> {
    let first = first.unwrap_or(Slot::A);
    let mut seen = None;
    let mut halfway = None;
    for slot in [first, first.other()] {
        let Vendor { fs, updated } = match open_vendor(guard, slot) {
            Ok(Some(vendor)) => vendor,
            Ok(None) => continue,
            Err(e) => {
                halfway = Some(e);
                continue;
            }
        };
        let fingerprint =
            fs.read_to_string("/build.prop").ok().and_then(|t| property(&t, "ro.vendor.build.fingerprint")).unwrap_or_default();
        let Some(version) = versions.iter().find(|v| v.fingerprint == fingerprint) else {
            log::line(&format!("android: slot {} has {fingerprint}, not on the list", slot.suffix()));
            seen.get_or_insert(short(&fingerprint));
            continue;
        };
        log::line(&format!("android: slot {} has {}", slot.suffix(), version.short()));
        modem(guard, slot, version)?;
        let wifi = match wifi {
            None => version.wifi.first(),
            Some(name) => version.wifi.iter().find(|w| w.driver == name),
        };
        let wifi = wifi.ok_or_else(|| Refusal::new("chip", "This phone has a Wi-Fi chip that Luma doesn't support yet."))?;
        let mut firmware = Vec::new();
        for file in version.files.iter().chain(&wifi.files) {
            // The content of an update that isn't finished is not what the table
            // says; the digests notice.
            firmware.push(take(&fs, file).map_err(|e| if updated { unfinished() } else { e })?);
        }
        return Ok(Android { slot, version: version.clone(), firmware });
    }
    if let Some(e) = halfway {
        return Err(e);
    }
    let known = versions.iter().map(Version::short).collect::<Vec<_>>().join(", ");
    Err(Refusal::new(
        "android",
        match seen {
            Some(v) => format!("Luma doesn't know the Android version on this phone yet ({v}). It works with: {known}."),
            None => format!("No complete Android was found on this phone. Luma needs one of: {known}."),
        },
    ))
}

fn take(fs: &Ext4, file: &Copy) -> Outcome<Firmware> {
    let missing = |why: String| {
        log::line(&format!("android: {}: {why}", file.from));
        Refusal::new("firmware", "A file Luma needs is missing or damaged in this phone's Android.")
    };
    let path = format!("/{}", file.from);
    let size = fs.metadata(path.as_str()).map_err(|e| missing(e.to_string()))?.len();
    if size != file.size {
        return Err(missing(format!("{size} bytes, not {}", file.size)));
    }
    let data = fs.read(path.as_str()).map_err(|e| missing(e.to_string()))?;
    if sha256(&data) != file.sha256 {
        return Err(missing("wrong digest".into()));
    }
    Ok(Firmware { to: file.to.clone(), sha256: file.sha256.clone(), data })
}

/// The modem software stays where it is; Luma reads it there at each start. It
/// must be the one that belongs to this Android version.
fn modem(guard: &Guard, slot: Slot, version: &Version) -> Outcome<()> {
    let wrong = |why: String| {
        log::line(&format!("android: modem{}: {why}", slot.suffix()));
        Refusal::new("firmware", "The modem software on this phone doesn't belong to its Android version.")
    };
    let device = guard.read(&format!("modem{}", slot.suffix())).map_err(|e| wrong(e.to_string()))?;
    let length = crate::sys::device_size(&device).map_err(|e| wrong(e.to_string()))?;
    let whole = Joined { device: Arc::new(device), pieces: vec![lp::Piece { offset: 0, length }] };
    let fs = Ext4::load(Box::new(whole)).map_err(|e| wrong(e.to_string()))?;
    let link = fs.read_link("/images/default").map_err(|e| wrong(e.to_string()))?;
    let name = String::from_utf8_lossy(link.as_ref()).into_owned();
    let name = name.rsplit('/').next().unwrap_or_default();
    if name != version.modem {
        return Err(wrong(format!("{name}, not {}", version.modem)));
    }
    for file in ["modem.bin", "hardware_config.json"] {
        let path = format!("/images/default/{file}");
        if !fs.exists(path.as_str()).unwrap_or(false) {
            return Err(wrong(format!("no {file}")));
        }
    }
    Ok(())
}

/// What the Wi-Fi driver said about the chip while it started.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Chip {
    /// The driver hasn't reported a chip.
    Silent,
    Known {
        driver: String,
        chip: String,
    },
    Unknown {
        chip: String,
    },
}

pub fn wifi_chip(messages: &str) -> Chip {
    let mut found = Chip::Silent;
    for line in messages.lines().filter(|l| l.contains("brcmf_fw_alloc_request")) {
        if let Some((driver, chip)) = line.split_once("using ").and_then(|(_, r)| r.split_once(" for chip ")) {
            found = Chip::Known { driver: driver.trim().into(), chip: chip.trim().into() };
        } else if let Some((_, chip)) = line.split_once("Unknown chip ") {
            found = Chip::Unknown { chip: chip.trim().into() };
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_list_in_the_repository_is_sound() {
        let all = versions(Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/phones/tokay"))).unwrap();
        assert!(!all.is_empty());
        for v in all {
            assert!(v.fingerprint.contains("/tokay:"), "{}", v.fingerprint);
            assert_ne!(v.short(), "unknown");
        }
    }

    #[test]
    fn a_fingerprint_gives_a_short_name() {
        assert_eq!(short("google/tokay_beta/tokay:17/CP41.260814.003.B1/16166531:user/release-keys"), "17 CP41.260814.003.B1");
        assert_eq!(short(""), "unknown");
    }

    #[test]
    fn the_driver_names_the_chip() {
        assert_eq!(
            wifi_chip("6,1,2,-;brcmfmac: brcmf_fw_alloc_request: using brcm/brcmfmac4390b1-pcie for chip BCM4390/5\n"),
            Chip::Known { driver: "brcm/brcmfmac4390b1-pcie".into(), chip: "BCM4390/5".into() }
        );
        assert_eq!(
            wifi_chip("3,1,2,-;ieee80211 phy0: brcmf_fw_alloc_request: Unknown chip BCM4390/3"),
            Chip::Unknown { chip: "BCM4390/3".into() }
        );
        assert_eq!(wifi_chip("usb 1-1: Unknown chip X"), Chip::Silent);
    }
}
