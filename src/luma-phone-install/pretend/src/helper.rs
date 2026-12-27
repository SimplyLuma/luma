// SPDX-License-Identifier: Apache-2.0
//! Luma's helper as the contract describes it.

use crate::phone::{Mode, Phone};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Read;

pub const MAX_DOWNLOAD: u64 = 32 << 20;

#[derive(Default)]
pub struct Helper {
    // Memory: gone after a restart.
    session: String,
    saved: BTreeMap<String, Vec<u8>>,
    kit: Option<Kit>,
    boot: Option<Kit>,
    bad: Vec<u64>,
    // On disk.
    disk: Option<Journal>,
    log: String,
}

struct Kit {
    sha256: String,
    data: Vec<u8>,
    got: u64,
}

#[derive(Clone)]
struct Journal {
    sha256: String,
    bytes: u64,
    written: u64,
    done: bool,
    /// Offset, length and digest of what was written.
    pieces: BTreeMap<u64, (u64, String)>,
    boot: Vec<u8>,
}

fn digest(d: &[u8]) -> String {
    Sha256::digest(d).iter().map(|b| format!("{b:02x}")).collect()
}

fn unpack(z: &[u8], length: u64) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(length as usize);
    ruzstd::decoding::StreamingDecoder::new(z).ok()?.take(length + 1).read_to_end(&mut out).ok()?;
    (out.len() as u64 == length).then_some(out)
}

impl Helper {
    pub(crate) fn wake(&mut self, _parts: &BTreeMap<String, Vec<u8>>, _forgets_modem: bool) {
        self.lose_memory();
        self.log = "helper started\n".into();
    }

    pub(crate) fn lose_memory(&mut self) {
        self.session.clear();
        self.saved.clear();
        self.kit = None;
        self.boot = None;
        self.bad.clear();
    }

    pub(crate) fn forget_disk(&mut self, userdata: bool) {
        if userdata {
            self.disk = None;
        }
    }

    pub(crate) fn has_session(&self) -> bool {
        !self.session.is_empty()
    }

    pub(crate) fn boot_image(&self) -> &[u8] {
        self.disk.as_ref().map_or(&[], |d| &d.boot)
    }

    pub fn finished(&self) -> bool {
        self.disk.as_ref().is_some_and(|d| d.done)
    }

    /// Power went away in the middle of a write: half of it is there, and
    /// nobody has written that down.
    pub(crate) fn torn_write(&mut self, command: &str, packed: &[u8], parts: &mut BTreeMap<String, Vec<u8>>, target: &str) {
        let Some(rest) = command.strip_prefix("oem luma-write ") else { return };
        let mut w = rest.split(' ').map(|n| n.parse::<u64>().unwrap_or(0));
        let (at, len) = (w.next().unwrap_or(0) as usize, w.next().unwrap_or(0));
        if let Some(raw) = unpack(packed, len) {
            let disk = parts.get_mut(target).expect("target");
            if at + raw.len() <= disk.len() && self.disk.is_some() {
                disk[at..at + raw.len() / 2].copy_from_slice(&raw[..raw.len() / 2]);
            }
        }
    }
}

impl Phone {
    /// The digest of what stands where Luma belongs.
    pub fn installed(&self) -> Option<String> {
        let d = self.helper.disk.as_ref().filter(|d| d.done)?;
        Some(digest(&self.parts[self.make.target][..d.bytes as usize]))
    }

    /// Takes over what the other one has written about its own disk.
    pub fn adopt_disk(&mut self, other: &Phone) {
        self.helper.disk = other.helper.disk.clone();
        self.modem_safe = other.modem_safe;
        self.slots_written = other.slots_written;
    }

    pub fn half_installed(&self) -> bool {
        self.helper.disk.as_ref().is_some_and(|d| !d.done)
    }

    pub(crate) fn helper_command(&mut self, line: &str) {
        match self.helper_answer(line) {
            Ok(v) => self.say(&format!("OKAY{v}")),
            Err(e) => {
                self.helper.log += &format!("{}: {e}\n", line.split(' ').take(2).collect::<Vec<_>>().join(" "));
                self.say(&format!("FAIL{e}"));
            }
        }
        match line {
            "reboot-bootloader" => self.leave(Mode::Bootloader),
            "reboot" => {
                let m = if self.helper.finished() { Mode::Luma } else { Mode::Android };
                self.leave(m);
            }
            _ => (),
        }
    }

    /// Everything that must be right before an erase, checked at both chances.
    fn objections(&self) -> Result<(), String> {
        if let Some(why) = self.objects {
            return Err(why.into());
        }
        let known = self.make.android == "17 CP41.260814.003.B1" || !self.make.reports;
        for (wrong, why) in [
            (self.battery < 10, "battery: too low"),
            (!known, "android: a version this helper doesn't know"),
            (!self.has_firmware, "firmware: not found in this phone's Android"),
            (self.make.target == "sdcard" && !self.parts.contains_key("sdcard"), "card: none"),
        ] {
            if wrong {
                return Err(why.into());
            }
        }
        Ok(())
    }

    fn helper_answer(&mut self, line: &str) -> Result<String, String> {
        let target = self.make.target;
        if let Some(v) = line.strip_prefix("getvar:") {
            return Ok(match v {
                "product" => self.make.product.into(),
                "serialno" => self.serial.clone(),
                "is-userspace" => "yes".into(),
                "max-download-size" => MAX_DOWNLOAD.to_string(),
                "luma-helper" => format!("{}:{}", self.helper_version, self.helper.session),
                "luma-battery" => self.battery.to_string(),
                "luma-android" => self.make.android.clone(),
                "luma-target" => target.into(),
                "luma-saved" => self.helper.saved.keys().cloned().collect::<Vec<_>>().join(","),
                "luma-image" => self.helper.disk.as_ref().map(|d| d.sha256.clone()).unwrap_or_default(),
                "luma-bad" => self.helper.bad.iter().take(8).map(|o| o.to_string()).collect::<Vec<_>>().join(","),
                "luma-state" => match &self.helper.disk {
                    None => "new".into(),
                    Some(d) if d.done => "done".into(),
                    Some(d) => format!("partial:{}", d.written),
                },
                _ => return Err("unknown variable".into()),
            });
        }
        let words: Vec<&str> = line.split(' ').collect();
        let number = |s: &str| s.parse::<u64>().map_err(|_| "image: not a number".to_string());
        match words[..] {
            ["reboot-bootloader"] | ["reboot"] | ["oem", "luma-log"] => Ok(String::new()),
            ["upload"] => {
                let log = self.helper.log.clone();
                self.say(&format!("DATA{:08x}", log.len()));
                self.say(&log);
                Ok(String::new())
            }
            ["oem", "luma-session", s] => {
                if !self.helper.session.is_empty() && self.helper.session != s {
                    return Err("session: another one is active".into());
                }
                self.helper.session = s.into();
                Ok(String::new())
            }
            _ if self.helper.session.is_empty() => Err("session: none".into()),
            ["oem", "luma-check"] => {
                self.objections()?;
                for p in ["modemst1", "modemst2", "fsg", "fsc", "study"] {
                    if let Some(d) = self.parts.get(p).filter(|_| !self.saves_nothing) {
                        self.helper.saved.insert(p.into(), d.clone());
                    }
                }
                Ok(String::new())
            }
            ["oem", "luma-begin", sha, bytes, ref more @ ..] => {
                self.objections()?;
                let bytes = number(bytes)?;
                if bytes > self.parts[target].len() as u64 {
                    return Err("space: too small".into());
                }
                let afresh = more == ["new"];
                let same = self.helper.disk.as_ref().is_some_and(|d| d.sha256 == sha && d.bytes == bytes);
                if afresh || !same {
                    if self.storage_broken {
                        return Err("storage: write error".into());
                    }
                    self.parts.get_mut(target).expect("target").fill(0);
                    self.helper.disk = Some(Journal { sha256: sha.into(), bytes, written: 0, done: false, pieces: BTreeMap::new(), boot: Vec::new() });
                    self.slots_written = 0;
                }
                Ok(String::new())
            }
            ["oem", "luma-write", offset, length, sha] => {
                let (at, length) = (number(offset)?, number(length)?);
                let packed = std::mem::take(&mut self.download);
                let raw = unpack(&packed, length).filter(|r| digest(r) == sha).ok_or("chunk: damaged")?;
                let d = self.helper.disk.as_mut().filter(|d| !d.done).ok_or("image: not begun")?;
                if at > d.written || at + length > d.bytes {
                    return Err("image: out of order".into());
                }
                if self.storage_broken {
                    return Err("storage: write error".into());
                }
                let disk = self.parts.get_mut(target).expect("target");
                disk[at as usize..(at + length) as usize].copy_from_slice(&raw);
                if self.storage_lies > 0 {
                    self.storage_lies -= 1;
                    disk[at as usize] ^= 1;
                }
                d.pieces.insert(at, (length, sha.into()));
                d.written = d.written.max(at + length);
                Ok(String::new())
            }
            ["oem", what @ ("luma-kit-begin" | "luma-boot-begin"), sha, bytes] => {
                let k = Some(Kit { sha256: sha.into(), data: vec![0; number(bytes)? as usize], got: 0 });
                *(if what == "luma-kit-begin" { &mut self.helper.kit } else { &mut self.helper.boot }) = k;
                Ok(String::new())
            }
            ["oem", what @ ("luma-kit" | "luma-boot"), offset, length, sha] => {
                let (at, length) = (number(offset)?, number(length)?);
                let packed = std::mem::take(&mut self.download);
                let raw = unpack(&packed, length).filter(|r| digest(r) == sha).ok_or("chunk: damaged")?;
                let k = if what == "luma-kit" { &mut self.helper.kit } else { &mut self.helper.boot };
                let k = k.as_mut().ok_or("kit: not begun")?;
                if at > k.got || at + length > k.data.len() as u64 {
                    return Err("kit: out of order".into());
                }
                k.data[at as usize..(at + length) as usize].copy_from_slice(&raw);
                k.got = k.got.max(at + length);
                Ok(String::new())
            }
            ["oem", "luma-finish", sha] => {
                let d = self.helper.disk.as_mut().filter(|d| d.sha256 == sha).ok_or("image: not begun")?;
                if d.done {
                    return Ok(String::new());
                }
                if d.written != d.bytes {
                    return Err("image: incomplete".into());
                }
                let whole = |k: &Kit| digest(&k.data) == k.sha256;
                if !self.helper.kit.as_ref().is_none_or(whole) {
                    return Err("kit: incomplete".into());
                }
                if self.make.reports && !self.helper.boot.as_ref().is_some_and(whole) {
                    return Err("boot: incomplete".into());
                }
                let bytes = d.bytes;
                let same = digest(&self.parts[target][..bytes as usize]) == sha;
                for i in 1..=4 {
                    self.say(&format!("INFOprogress:{}:{bytes}", bytes / 4 * i));
                }
                let d = self.helper.disk.as_mut().expect("begun");
                if !same {
                    let disk = &self.parts[target];
                    let wrong = |at: u64, len: u64, sha: &str| digest(&disk[at as usize..(at + len) as usize]) != sha;
                    self.helper.bad = d.pieces.iter().filter(|(at, (len, sha))| wrong(**at, *len, sha)).map(|(at, _)| *at).collect();
                    d.written = self.helper.bad.first().copied().unwrap_or(0);
                    return Err("image: differs".into());
                }
                d.boot = self.helper.boot.take().map(|k| k.data).unwrap_or_default();
                d.done = true;
                Ok(String::new())
            }
            _ => Err("unknown command".into()),
        }
    }
}
