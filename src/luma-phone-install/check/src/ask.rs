// SPDX-License-Identifier: Apache-2.0
//! Everything this program can say to a phone. There is no other way to send:
//! a command is one of these, and none takes text from outside. What moves an
//! image into the phone's memory (`download`) is in `luma-phone-wire`.

use luma_phone_wire::Line;
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ask {
    Product,
    Serial,
    Unlocked,
    Slot,
    Bootloader,
    Radio,
    BatteryOk,
    BatteryVoltage,
    LargestDownload,
    Userspace,
    Helper,
    HelperBattery,
    HelperWifi,
    HelperAndroid,
    HelperState,
    /// Starts the helper from memory. The program sends nothing else to be started.
    Boot,
    Session,
    Check,
    Log,
    /// An ordinary restart, at the end.
    Restart,
}

impl Ask {
    pub const ALL: [Ask; 20] = [
        Ask::Product,
        Ask::Serial,
        Ask::Unlocked,
        Ask::Slot,
        Ask::Bootloader,
        Ask::Radio,
        Ask::BatteryOk,
        Ask::BatteryVoltage,
        Ask::LargestDownload,
        Ask::Userspace,
        Ask::Helper,
        Ask::HelperBattery,
        Ask::HelperWifi,
        Ask::HelperAndroid,
        Ask::HelperState,
        Ask::Boot,
        Ask::Session,
        Ask::Check,
        Ask::Log,
        Ask::Restart,
    ];
}

impl Line for Ask {
    fn line(&self) -> String {
        match self {
            Ask::Product => "getvar:product",
            Ask::Serial => "getvar:serialno",
            Ask::Unlocked => "getvar:unlocked",
            Ask::Slot => "getvar:current-slot",
            Ask::Bootloader => "getvar:version-bootloader",
            Ask::Radio => "getvar:version-baseband",
            Ask::BatteryOk => "getvar:battery-soc-ok",
            Ask::BatteryVoltage => "getvar:battery-voltage",
            Ask::LargestDownload => "getvar:max-download-size",
            Ask::Userspace => "getvar:is-userspace",
            Ask::Helper => "getvar:luma-helper",
            Ask::HelperBattery => "getvar:luma-battery",
            Ask::HelperWifi => "getvar:luma-wifi",
            Ask::HelperAndroid => "getvar:luma-android",
            Ask::HelperState => "getvar:luma-state",
            Ask::Boot => "boot",
            // Always the same, so that a second look at the same start works too.
            Ask::Session => "oem luma-session 10015e5510015e55",
            Ask::Check => "oem luma-check",
            Ask::Log => "oem luma-log",
            Ask::Restart => "reboot",
        }
        .into()
    }

    fn patience(&self) -> Duration {
        Duration::from_secs(match self {
            Ask::Boot | Ask::Check | Ask::Log | Ask::Restart => 60,
            _ => 5,
        })
    }
}
