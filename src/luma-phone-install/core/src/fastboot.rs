// SPDX-License-Identifier: Apache-2.0
//! Fastboot as the engine speaks it.
//!
//! A command is a value of [`Command`], never a string from outside. There is
//! no `erase`, no partition table, no lock command, and `flash` takes only a
//! [`Writable`].

use crate::family::{Slot, Unlock, Writable};
pub use luma_phone_wire::{Answer, Line, Wire, WireError};
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Var {
    Product,
    Serial,
    Unlocked,
    CurrentSlot,
    BootloaderVersion,
    RadioVersion,
    BatteryOk,
    BatteryVoltage,
    Userspace,
    MaxDownload,
    PartitionSize(Writable),
    Helper,
    HelperBattery,
    HelperAndroid,
    HelperState,
    HelperTarget,
    HelperSaved,
    /// The digest of the image the phone holds, whole or in part.
    HelperImage,
    /// Pieces that read back wrong.
    HelperBad,
    /// The installed Luma, during its first start.
    FirstStart,
}

#[derive(Clone, Copy, Debug)]
pub enum Command<'a> {
    /// Starts the downloaded image from memory.
    Boot,
    Flash(Writable),
    SetActive(Slot),
    UnlockAbility,
    Unlock(Unlock),
    Restart,
    RestartBootloader,
    // The helper on the phone.
    Session(&'a str),
    Check,
    Begin { sha256: &'a str, bytes: u64, afresh: bool },
    Write { offset: u64, length: u64, sha256: &'a str },
    KitBegin { sha256: &'a str, bytes: u64 },
    Kit { offset: u64, length: u64, sha256: &'a str },
    BootBegin { sha256: &'a str, bytes: u64 },
    /// Luma's boot image, kept on the phone. Writes no boot partition.
    BootPiece { offset: u64, length: u64, sha256: &'a str },
    Finish(&'a str),
    Log,
}

impl Line for Var {
    fn line(&self) -> String {
        match *self {
            Var::Product => "getvar:product".into(),
            Var::Serial => "getvar:serialno".into(),
            Var::Unlocked => "getvar:unlocked".into(),
            Var::CurrentSlot => "getvar:current-slot".into(),
            Var::BootloaderVersion => "getvar:version-bootloader".into(),
            Var::RadioVersion => "getvar:version-baseband".into(),
            Var::BatteryOk => "getvar:battery-soc-ok".into(),
            Var::BatteryVoltage => "getvar:battery-voltage".into(),
            Var::Userspace => "getvar:is-userspace".into(),
            Var::MaxDownload => "getvar:max-download-size".into(),
            Var::PartitionSize(p) => format!("getvar:partition-size:{}", p.name()),
            Var::Helper => "getvar:luma-helper".into(),
            Var::HelperBattery => "getvar:luma-battery".into(),
            Var::HelperAndroid => "getvar:luma-android".into(),
            Var::HelperState => "getvar:luma-state".into(),
            Var::HelperTarget => "getvar:luma-target".into(),
            Var::HelperSaved => "getvar:luma-saved".into(),
            Var::HelperImage => "getvar:luma-image".into(),
            Var::HelperBad => "getvar:luma-bad".into(),
            Var::FirstStart => "getvar:luma-first-start".into(),
        }
    }
    fn patience(&self) -> Duration {
        Duration::from_secs(5)
    }
}


impl Line for Command<'_> {
    fn line(&self) -> String {
        match *self {
            Command::Boot => "boot".into(),
            Command::Flash(p) => format!("flash:{}", p.name()),
            Command::SetActive(s) => format!("set_active:{}", s.letter()),
            Command::UnlockAbility => "flashing get_unlock_ability".into(),
            Command::Unlock(Unlock::Flashing) => "flashing unlock".into(),
            Command::Unlock(Unlock::Critical) => "flashing unlock_critical".into(),
            Command::Restart => "reboot".into(),
            Command::RestartBootloader => "reboot-bootloader".into(),
            Command::Session(s) => format!("oem luma-session {s}"),
            Command::Check => "oem luma-check".into(),
            Command::Begin { sha256, bytes, afresh } => {
                format!("oem luma-begin {sha256} {bytes}{}", if afresh { " new" } else { "" })
            }
            Command::Write { offset, length, sha256 } => format!("oem luma-write {offset} {length} {sha256}"),
            Command::KitBegin { sha256, bytes } => format!("oem luma-kit-begin {sha256} {bytes}"),
            Command::Kit { offset, length, sha256 } => format!("oem luma-kit {offset} {length} {sha256}"),
            Command::BootBegin { sha256, bytes } => format!("oem luma-boot-begin {sha256} {bytes}"),
            Command::BootPiece { offset, length, sha256 } => format!("oem luma-boot {offset} {length} {sha256}"),
            Command::Finish(sha256) => format!("oem luma-finish {sha256}"),
            Command::Log => "oem luma-log".into(),
        }
    }

    /// How long the phone may stay silent.
    fn patience(&self) -> Duration {
        Duration::from_secs(match self {
            Command::Session(_) => 5,
            // The phone may answer only once the person has.
            Command::Flash(_) | Command::Unlock(Unlock::Flashing) => 120,
            _ => 60,
        })
    }
}
