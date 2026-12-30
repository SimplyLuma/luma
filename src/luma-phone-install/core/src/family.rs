// SPDX-License-Identifier: Apache-2.0
//! The fixed safety list. Nothing outside this file decides what may be
//! written to a phone. A new kind of phone is a change here, reviewed as code.

use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Slot {
    A,
    B,
}

impl Slot {
    pub fn letter(self) -> &'static str {
        match self {
            Slot::A => "a",
            Slot::B => "b",
        }
    }
}

/// Where the helper on the phone writes Luma.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Target {
    Userdata,
    Sdcard,
}

impl Target {
    pub fn name(self) -> &'static str {
        match self {
            Target::Userdata => "userdata",
            Target::Sdcard => "sdcard",
        }
    }
}

/// How the helper gets started.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum HelperStart {
    /// `fastboot boot`: memory only, nothing on the phone changes.
    Memory,
    /// Written to the phone's Luma boot partition, for bootloaders without `boot`.
    Partition,
}

/// How Luma starts the first time.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum FirstStart {
    Restart,
    /// `fastboot boot`, for phones where a normal restart would be wrong at that
    /// moment: a Pixel would start Android, a Fairphone erase its modem settings.
    Memory,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Unlock {
    Flashing,
    Critical,
}

/// A partition the computer may write. Only [`Family::writable`] makes one, so
/// no other name can reach a `flash` command.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Writable(&'static str);

impl Writable {
    pub fn name(self) -> &'static str {
        self.0
    }
}

#[derive(Debug)]
pub struct Family {
    pub id: &'static str,
    /// `getvar product` answers that belong to this family.
    pub products: &'static [&'static str],
    /// The only partitions the computer may ever write.
    pub flash: &'static [&'static str],
    /// The only places the helper may write Luma to.
    pub targets: &'static [Target],
    pub helper_start: &'static [HelperStart],
    pub first_start: FirstStart,
    /// Luma writes its own boot partitions during its first start and says over
    /// the cable how far it is. Until then nothing but userdata was written.
    pub first_start_reports: bool,
    pub unlock: &'static [Unlock],
    /// Slots that may be made active.
    pub set_active: &'static [Slot],
    /// The slot Android must run from, where the other one gets overwritten.
    pub android_slot: Option<Slot>,
    /// What the helper must hold in memory before anything is erased.
    pub must_save: &'static [&'static str],
}

pub const FAMILIES: &[Family] = &[
    Family {
        id: "google-pixel",
        products: &["tokay"],
        flash: &[],
        targets: &[Target::Userdata],
        helper_start: &[HelperStart::Memory],
        first_start: FirstStart::Memory,
        first_start_reports: true,
        unlock: &[Unlock::Flashing],
        set_active: &[],
        android_slot: None,
        must_save: &[],
    },
    // Luma lives on the microSD card and in slot a; Android stays on slot b.
    Family {
        id: "unihertz-titan2",
        products: &["titan2elite"],
        flash: &["boot_a"],
        targets: &[Target::Sdcard],
        helper_start: &[HelperStart::Partition],
        first_start: FirstStart::Restart,
        first_start_reports: false,
        unlock: &[Unlock::Flashing],
        set_active: &[Slot::A],
        android_slot: Some(Slot::B),
        must_save: &[],
    },
    // A normal restart right after Fairphone's firmware lets the bootloader
    // erase modemst1/modemst2, where the IMEI lives.
    Family {
        id: "fairphone-6",
        products: &["FP6"],
        flash: &["boot_a", "boot_b", "dtbo_a", "dtbo_b"],
        targets: &[Target::Userdata],
        helper_start: &[HelperStart::Memory],
        first_start: FirstStart::Memory,
        first_start_reports: false,
        unlock: &[Unlock::Flashing, Unlock::Critical],
        set_active: &[],
        android_slot: Some(Slot::A),
        must_save: &["modemst1", "modemst2", "fsg", "fsc"],
    },
];

/// The lowest battery level at which an installation starts, in percent.
pub const BATTERY_FLOOR: u8 = 40;

/// Where a bootloader gives only a voltage, in mV. Under the first a lithium
/// battery is well below 40 %, over the second well above it, whatever the
/// phone. In between, and without an answer, the person is asked.
pub const VOLTAGE_LOW: u64 = 3700;
pub const VOLTAGE_ENOUGH: u64 = 3950;

/// Parts of partition names that no family may ever list.
pub const NEVER: &[&str] = &[
    "modem", "efs", "fsg", "fsc", "persist", "nvram", "nvdata", "nvcfg", "protect", "proinfo", "md_sec", "sec",
    "otp", "frp", "gpt", "vbmeta", "abl", "bl1", "bl2", "bl31", "pbl", "xbl", "tzsw", "ldfw", "gsa", "lk_",
    "preloader", "devinfo", "mfg", "misc", "metadata", "super", "vendor", "init_boot", "radio", "bootloader",
    "connsys", "userdata", "study", "ufs", "dram", "fips", "dpm", "gcf", "trusty", "pvmfw",
];

impl Family {
    pub fn of(product: &str) -> Option<&'static Family> {
        FAMILIES.iter().find(|f| f.products.contains(&product))
    }

    pub fn writable(&'static self, name: &str) -> Option<Writable> {
        let known = self.flash.iter().find(|p| **p == name)?;
        if NEVER.iter().any(|n| known.contains(n)) {
            return None;
        }
        Some(Writable(known))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_list_never_names_what_cannot_be_replaced() {
        for f in FAMILIES {
            for p in f.flash {
                assert!(f.writable(p).is_some(), "{}: {p} is on the never list", f.id);
            }
        }
    }

    #[test]
    fn a_product_belongs_to_one_family() {
        let mut all: Vec<_> = FAMILIES.iter().flat_map(|f| f.products).collect();
        let n = all.len();
        all.sort();
        all.dedup();
        assert_eq!(n, all.len());
        assert!(Family::of("komodo").is_none());
        assert!(Family::of("").is_none());
    }

    #[test]
    fn only_listed_names_can_be_written() {
        for f in FAMILIES {
            assert!(f.first_start != FirstStart::Restart || f.set_active.len() == 1, "{} would restart into Android", f.id);
            for p in ["userdata", "modem_a", "efs", "modemst1", "persist", "nvdata", "BOOT_A", "boot", "boot_a ", "vbmeta_a", ""] {
                assert!(f.writable(p).is_none(), "{} allows {p:?}", f.id);
            }
        }
    }
}
