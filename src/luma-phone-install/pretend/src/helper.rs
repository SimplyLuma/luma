// SPDX-License-Identifier: Apache-2.0
//! Luma's helper as the contract describes it (contract.rs: the same list of
//! questions is asked of the real one).

use crate::phone::{Mode, Phone};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Read;

/// 32 MiB that don't compress become a little more.
pub const MAX_DOWNLOAD: u64 = 33 << 20;
const PIECE: u64 = 32 << 20;

#[derive(Default)]
pub struct Helper {
    // Memory: gone after a restart.
    session: String,
    saved: BTreeMap<String, Vec<u8>>,
    kit: Option<Kit>,
    boot: Option<Kit>,
    bad: Vec<u64>,
    /// `luma-begin` was said since the helper started.
    begun: bool,
    /// The log, once asked for.
    staged: Option<String>,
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
    done: bool,
    /// Offset, length and digest of what was written.
    pieces: BTreeMap<u64, (u64, String)>,
    boot: Vec<u8>,
}

impl Journal {
    /// Written without a gap from the start.
    fn written(&self) -> u64 {
        self.pieces.iter().fold(0, |end, (at, (len, _))| if *at > end { end } else { end.max(at + len) })
    }
}

fn is_digest(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn digest(d: &[u8]) -> String {
    Sha256::digest(d).iter().map(|b| format!("{b:02x}")).collect()
}

fn unpack(z: &[u8], length: u64) -> Option<Vec<u8>> {
    let (mut out, mut rest) = (Vec::with_capacity(length as usize), z);
    ruzstd::decoding::StreamingDecoder::new(&mut rest).ok()?.take(length + 1).read_to_end(&mut out).ok()?;
    (out.len() as u64 == length && rest.is_empty()).then_some(out)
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
        self.begun = false;
        self.staged = None;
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
        let known = ["17 CP41.260814.003.B1", "17 CP4A.261205.008.B2"].contains(&self.make.android.as_str())
            // The real one also wants the maker's signature and looks at the files.
            || self.make.android.starts_with("17 CP4A.27")
            || !self.make.reports;
        for (wrong, why) in [
            // Going on after an interruption needs less than starting.
            (self.battery < if self.helper.disk.is_none() { 40 } else { 10 }, "battery: too low"),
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

    /// What everybody may ask, session or not.
    fn helper_value(&self, name: &str) -> Result<String, String> {
        Ok(match name {
            "product" => self.make.product.into(),
            "serialno" => self.serial.clone(),
            "is-userspace" => "yes".into(),
            "version" => "0.4".into(),
            "max-download-size" => format!("{MAX_DOWNLOAD:#x}"),
            "luma-helper" => format!("{}:{}", self.helper_version, self.helper.session),
            "luma-battery" => self.battery.to_string(),
            "luma-android" => self.make.android.clone(),
            "luma-wifi" => "pretended".into(),
            "luma-target" => self.make.target.into(),
            "luma-saved" => self.helper.saved.keys().cloned().collect::<Vec<_>>().join(","),
            "luma-image" => self.helper.disk.as_ref().map(|d| d.sha256.clone()).unwrap_or_default(),
            "luma-bad" => self.helper.bad.iter().take(8).map(|o| o.to_string()).collect::<Vec<_>>().join(","),
            "luma-state" => match &self.helper.disk {
                None => "new".into(),
                Some(d) if d.done => "done".into(),
                Some(d) => format!("partial:{}", d.written()),
            },
            _ => return Err("command: Unknown variable.".into()),
        })
    }

    fn helper_answer(&mut self, line: &str) -> Result<String, String> {
        if let Some(name) = line.strip_prefix("getvar:") {
            return self.helper_value(name);
        }
        match line {
            "reboot-bootloader" | "reboot" => return Ok(String::new()),
            "upload" => {
                let log = self.helper.staged.take().ok_or("command: Nothing is ready to be read.")?;
                self.say(&format!("DATA{:08x}", log.len()));
                self.say(&log);
                return Ok(String::new());
            }
            _ => (),
        }
        let packed = std::mem::take(&mut self.download);
        let rest = line.strip_prefix("oem luma-").ok_or("command: Luma's helper doesn't do this.")?;
        let words: Vec<&str> = rest.split(' ').collect();
        match words[..] {
            ["log", ..] => {
                self.helper.staged = Some(self.helper.log.clone());
                return Ok(String::new());
            }
            ["session", ref id @ ..] => {
                let id = id.first().filter(|s| s.len() == 16 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)));
                let id = id.ok_or("session: The session number is not valid.")?;
                if !self.helper.session.is_empty() && self.helper.session != *id {
                    return Err("session: Another installation is running on this phone.".into());
                }
                self.helper.session = id.to_string();
                return Ok(String::new());
            }
            _ if self.helper.session.is_empty() => return Err("session: No session was started.".into()),
            _ => (),
        }
        match words[..] {
            ["check"] => self.check(),
            ["begin", sha, bytes] => self.begin(sha, number(bytes)?, false),
            ["begin", sha, bytes, "new"] => self.begin(sha, number(bytes)?, true),
            ["write", offset, length, sha] => self.write(number(offset)?, number(length)?, sha, &packed),
            [what @ ("kit-begin" | "boot-begin"), sha, bytes] => self.extra_begin(&what[..what.len() - 6], sha, number(bytes)?),
            [what @ ("kit" | "boot"), offset, length, sha] => self.extra_write(what, number(offset)?, number(length)?, sha, &packed),
            ["finish", sha] => self.finish(sha),
            _ => Err("command: The command has the wrong number of parts, or nobody knows it.".into()),
        }
        .map(|()| String::new())
    }

    fn check(&mut self) -> Result<(), String> {
        self.objections()?;
        for p in ["modemst1", "modemst2", "fsg", "fsc", "study"] {
            if let Some(d) = self.parts.get(p).filter(|_| !self.saves_nothing) {
                self.helper.saved.insert(p.into(), d.clone());
            }
        }
        Ok(())
    }

    fn begin(&mut self, sha: &str, bytes: u64, afresh: bool) -> Result<(), String> {
        if !is_digest(sha) || bytes == 0 || !bytes.is_multiple_of(4096) {
            return Err("image: The image's size or digest is not valid.".into());
        }
        if self.parts.get(self.make.target).is_some_and(|t| bytes > t.len() as u64) {
            return Err("space: This phone's storage is too small for Luma.".into());
        }
        self.objections()?;
        self.helper.begun = true;
        // The same image stays as it is, finished or not, until somebody asks
        // for it afresh.
        if !afresh && self.helper.disk.as_ref().is_some_and(|d| d.sha256 == sha && d.bytes == bytes) {
            return Ok(());
        }
        if self.storage_broken {
            return Err("storage: write error".into());
        }
        self.parts.get_mut(self.make.target).expect("target").fill(0);
        self.helper.kit = None;
        self.helper.boot = None;
        self.helper.bad.clear();
        self.helper.disk = Some(Journal { sha256: sha.into(), bytes, done: false, pieces: BTreeMap::new(), boot: Vec::new() });
        self.slots_written = 0;
        Ok(())
    }

    fn begun(&mut self) -> Result<&mut Journal, String> {
        self.helper.disk.as_mut().filter(|_| self.helper.begun).ok_or("image: Nothing was begun.".into())
    }

    fn write(&mut self, at: u64, length: u64, sha: &str, packed: &[u8]) -> Result<(), String> {
        let (broken, target) = (self.storage_broken, self.make.target);
        let d = self.begun()?;
        let aligned = length > 0 && length <= PIECE && at.is_multiple_of(4096) && length.is_multiple_of(4096);
        if !aligned || !is_digest(sha) || at.checked_add(length).is_none_or(|end| end > d.bytes) {
            return Err("chunk: The piece's place or size is not valid.".into());
        }
        if d.pieces.get(&at).is_some_and(|p| p.0 == length && p.1 == sha) {
            return Ok(());
        }
        if d.done {
            return Err("image: The image is complete already.".into());
        }
        let raw = unpack(packed, length).filter(|r| digest(r) == sha).ok_or("chunk: A piece arrived damaged.")?;
        if broken {
            return Err("storage: write error".into());
        }
        d.pieces.retain(|o, (l, _)| *o >= at + length || *o + *l <= at);
        d.pieces.insert(at, (length, sha.into()));
        let disk = self.parts.get_mut(target).expect("target");
        disk[at as usize..(at + length) as usize].copy_from_slice(&raw);
        if self.storage_lies > 0 {
            self.storage_lies -= 1;
            disk[at as usize] ^= 1;
        }
        Ok(())
    }

    fn extra(&mut self, what: &str) -> &mut Option<Kit> {
        if what == "kit" { &mut self.helper.kit } else { &mut self.helper.boot }
    }

    fn extra_begin(&mut self, what: &str, sha: &str, bytes: u64) -> Result<(), String> {
        let slot = self.parts.get("boot_a").map_or(0, |b| b.len() as u64);
        let done = self.begun()?.done;
        // The installed Luma writes it into the boot slots, which it must fill.
        if done || !is_digest(sha) || bytes == 0 || !bytes.is_multiple_of(4096) || (what == "boot" && bytes != slot) {
            return Err(format!("{what}: The size or digest is not valid, or it is too late."));
        }
        *self.extra(what) = Some(Kit { sha256: sha.into(), data: vec![0; bytes as usize], got: 0 });
        Ok(())
    }

    fn extra_write(&mut self, what: &str, at: u64, length: u64, sha: &str, packed: &[u8]) -> Result<(), String> {
        self.begun()?;
        let k = self.extra(what).as_mut().ok_or(format!("{what}: Nothing was begun."))?;
        if length == 0 || at > k.got || at.checked_add(length).is_none_or(|end| end > k.data.len() as u64) {
            return Err(format!("{what}: The piece's place or size is not valid."));
        }
        let raw = unpack(packed, length).filter(|r| digest(r) == sha).ok_or("chunk: A piece arrived damaged.")?;
        k.data[at as usize..(at + length) as usize].copy_from_slice(&raw);
        k.got = k.got.max(at + length);
        Ok(())
    }

    fn finish(&mut self, sha: &str) -> Result<(), String> {
        if self.helper.disk.as_ref().is_some_and(|d| d.done && d.sha256 == sha) {
            return Ok(());
        }
        let (target, reports) = (self.make.target, self.make.reports);
        if self.begun()?.sha256 != sha {
            return Err("image: Another image was begun.".into());
        }
        let whole = |k: &Kit| digest(&k.data) == k.sha256;
        if reports && !self.helper.boot.as_ref().is_some_and(whole) {
            return Err("boot: Luma's boot image is not complete.".into());
        }
        let d = self.begun()?;
        if d.written() != d.bytes {
            return Err("image: The image is not complete.".into());
        }
        let bytes = d.bytes;
        if !self.helper.kit.as_ref().is_none_or(whole) {
            return Err("kit: The phone's kit is not complete.".into());
        }
        let same = digest(&self.parts[target][..bytes as usize]) == sha;
        for i in 1..=4 {
            self.say(&format!("INFOprogress:{}:{bytes}", if i == 4 { bytes } else { bytes / 4 * i }));
        }
        let d = self.helper.disk.as_mut().expect("begun");
        if !same {
            let disk = &self.parts[target];
            let wrong = |at: u64, len: u64, sha: &str| digest(&disk[at as usize..(at + len) as usize]) != sha;
            self.helper.bad = d.pieces.iter().filter(|(at, (len, sha))| wrong(**at, *len, sha)).map(|(at, _)| *at).collect();
            for at in &self.helper.bad {
                d.pieces.remove(at);
            }
            return Err("image: Some of Luma was not stored correctly.".into());
        }
        d.boot = self.helper.boot.take().map(|k| k.data).unwrap_or_default();
        d.done = true;
        Ok(())
    }
}

fn number(s: &str) -> Result<u64, String> {
    let digits = !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    s.parse().ok().filter(|_| digits).ok_or("command: A number in the command is not valid.".into())
}
