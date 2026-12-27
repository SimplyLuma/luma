// SPDX-License-Identifier: Apache-2.0
//! Fastboot as the engine speaks it.
//!
//! A command is a value of [`Command`], never a string from outside. There is
//! no `erase`, no partition table, no lock command, and `flash` takes only a
//! [`Writable`].

use crate::family::{Slot, Unlock, Writable};
use crate::host::{Usb, UsbError};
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
    Get(Var),
    Download(u32),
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
    Upload,
}

impl Command<'_> {
    pub fn line(&self) -> String {
        match *self {
            Command::Get(v) => match v {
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
            },
            Command::Download(n) => format!("download:{n:08x}"),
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
            Command::Upload => "upload".into(),
        }
    }

    /// How long the phone may stay silent.
    fn patience(&self) -> Duration {
        Duration::from_secs(match self {
            Command::Get(_) | Command::Session(_) => 5,
            // The phone may answer only once the person has.
            Command::Flash(_) | Command::Unlock(Unlock::Flashing) => 120,
            _ => 60,
        })
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum WireError {
    Usb(UsbError),
    /// The phone took the command and was gone before it answered.
    Left,
    /// The phone said FAIL.
    Refused(String),
    /// Not a fastboot answer: cut short, or something else entirely.
    Nonsense(String),
}

impl From<UsbError> for WireError {
    fn from(e: UsbError) -> Self {
        WireError::Usb(e)
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Answer {
    pub info: Vec<String>,
    pub value: String,
}

enum Packet {
    Okay(String),
    Fail(String),
    Info(String),
    Data(u32),
}

fn read(raw: &[u8]) -> Result<Packet, WireError> {
    let odd = || WireError::Nonsense(format!("{:?}", String::from_utf8_lossy(&raw[..raw.len().min(64)])));
    if raw.len() < 4 || raw.len() > 4096 {
        return Err(odd());
    }
    let rest = String::from_utf8_lossy(&raw[4..]).trim_end_matches('\0').to_string();
    match &raw[..4] {
        b"OKAY" => Ok(Packet::Okay(rest)),
        b"FAIL" => Ok(Packet::Fail(rest)),
        b"INFO" | b"TEXT" => Ok(Packet::Info(rest)),
        b"DATA" if rest.len() == 8 => u32::from_str_radix(&rest, 16).map(Packet::Data).map_err(|_| odd()),
        _ => Err(odd()),
    }
}

/// The wire to one open phone.
pub struct Wire<'a, U: Usb>(pub &'a U);

impl<U: Usb> Wire<'_, U> {
    pub async fn command(&self, c: Command<'_>) -> Result<Answer, WireError> {
        self.command_with(c, |_| ()).await
    }

    /// Like [`Wire::command`], and hands over each INFO line as it arrives.
    pub async fn command_with(&self, c: Command<'_>, mut info: impl FnMut(&str)) -> Result<Answer, WireError> {
        self.0.send(c.line().as_bytes(), Duration::from_secs(5)).await?;
        let mut a = Answer::default();
        loop {
            let raw = self.0.receive(c.patience()).await.map_err(|e| match e {
                UsbError::Gone => WireError::Left,
                e => WireError::Usb(e),
            })?;
            match read(&raw)? {
                Packet::Okay(v) => {
                    a.value = v;
                    return Ok(a);
                }
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(line) => {
                    info(&line);
                    // A phone that never stops talking must not fill the memory.
                    if a.info.len() < 256 {
                        a.info.push(line);
                    }
                }
                Packet::Data(_) => return Err(WireError::Nonsense("DATA out of turn".into())),
            }
        }
    }

    /// The value, or `None` where the phone doesn't know the variable.
    pub async fn get(&self, v: Var) -> Result<Option<String>, WireError> {
        match self.command(Command::Get(v)).await {
            Ok(a) => Ok(Some(a.value.trim().to_string()).filter(|v| !v.is_empty())),
            Err(WireError::Refused(_)) => Ok(None),
            Err(e) => Err(e),
        }
    }

    pub async fn download(&self, data: &U::Bytes, len: u64) -> Result<(), WireError> {
        let n = u32::try_from(len).map_err(|_| WireError::Refused("too large".into()))?;
        let c = Command::Download(n);
        self.0.send(c.line().as_bytes(), Duration::from_secs(5)).await?;
        loop {
            match read(&self.0.receive(c.patience()).await?)? {
                Packet::Data(m) if m == n => break,
                Packet::Data(m) => return Err(WireError::Nonsense(format!("asked for {n} bytes, phone takes {m}"))),
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(_) => (),
                Packet::Okay(_) => return Err(WireError::Nonsense("OKAY instead of DATA".into())),
            }
        }
        // A slow cable still moves 2 MB in a second.
        self.0.send_bytes(data, Duration::from_secs(30 + len / 2_000_000)).await?;
        loop {
            match read(&self.0.receive(c.patience()).await?)? {
                Packet::Okay(_) => return Ok(()),
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(_) => (),
                Packet::Data(_) => return Err(WireError::Nonsense("DATA out of turn".into())),
            }
        }
    }

    /// The helper's log.
    pub async fn helper_log(&self) -> Result<String, WireError> {
        self.command(Command::Log).await?;
        self.0.send(Command::Upload.line().as_bytes(), Duration::from_secs(5)).await?;
        let limit = Duration::from_secs(10);
        let Packet::Data(n) = read(&self.0.receive(limit).await?)? else {
            return Err(WireError::Nonsense("no DATA for the log".into()));
        };
        let mut log = Vec::new();
        while log.len() < n.min(256 << 10) as usize {
            let part = self.0.receive(limit).await?;
            if part.is_empty() {
                break;
            }
            log.extend(part);
        }
        read(&self.0.receive(limit).await?)?;
        Ok(String::from_utf8_lossy(&log).into_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_and_strange_answers_are_not_answers() {
        for raw in [&b""[..], b"OK", b"OKA", b"DATA", b"DATA0200", b"DATA0200000g", b"DATA002000000", b"okay", b"\0\0\0\0", b"<htm"] {
            assert!(matches!(read(raw), Err(WireError::Nonsense(_))), "{raw:?}");
        }
        assert!(matches!(read(b"DATA02000000"), Ok(Packet::Data(0x200_0000))));
    }
}
