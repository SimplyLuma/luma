// SPDX-License-Identifier: Apache-2.0
//! The helper's answers to the computer: the contract, version 1.

use crate::android::{self, Android, Chip, Version};
use crate::fastboot::{Answer, Handler, Reply};
use crate::guard::{Disk, Guard, Slot, TARGET, Target};
use crate::install::{Extra, Install, PACKED, State};
use crate::journal;
use crate::phone::{self, Phone};
use crate::rule::Rule;
use crate::screen::{Screen, View};
use crate::{Outcome, Refusal, battery, install, log, place, storage, sys};
use std::fs::File;
use std::io;
use std::os::unix::fs::FileExt;
use std::path::Path;
use std::time::{Duration, Instant};

pub const FOOT: &str = "Keep the cable connected";
/// Going on after an interruption needs less than starting: stopping halfway
/// leaves the person with nothing.
const FLOOR_AGAIN: u8 = 10;
const CHIP_WAIT: Duration = Duration::from_secs(12);

/// `userdata`, for looking only.
struct Look {
    file: File,
    size: u64,
}

impl Disk for Look {
    fn size(&self) -> u64 {
        self.size
    }
    fn read(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
        crate::guard::inside(self.size, offset, data.len())?;
        self.file.read_exact_at(data, offset)
    }
    fn write(&self, _: u64, _: &[u8]) -> io::Result<()> {
        Err(io::ErrorKind::PermissionDenied.into())
    }
    fn sync(&self) -> io::Result<()> {
        Err(io::ErrorKind::PermissionDenied.into())
    }
    fn forget(&self) -> io::Result<()> {
        Ok(())
    }
    fn discard(&self, _: u64, _: u64) -> io::Result<()> {
        Err(io::ErrorKind::PermissionDenied.into())
    }
}

pub struct Helper {
    phone: Phone,
    guard: Outcome<Guard>,
    versions: Vec<Version>,
    /// For Android versions that aren't on the list.
    rule: Option<Rule>,
    session: Option<String>,
    serial: Option<String>,
    install: Option<Install<Target>>,
    android: Option<Android>,
    log: Option<Vec<u8>>,
    started: Instant,
    screen: Screen,
}

fn arguments<const N: usize>(text: &str) -> Outcome<[&str; N]> {
    let words: Vec<_> = text.split(' ').collect();
    words.try_into().map_err(|_| Refusal::new("command", "The command has the wrong number of parts."))
}

fn number(text: &str) -> Outcome<u64> {
    // Digits only: no sign, no blanks, no other base.
    let digits = !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit());
    text.parse().ok().filter(|_| digits).ok_or_else(|| Refusal::new("command", "A number in the command is not valid."))
}

impl Helper {
    pub fn new(config: &Path, screen: Screen) -> Outcome<Helper> {
        let phone = Phone::load(config)?;
        let versions = android::versions(config)?;
        let rule = Rule::load(config).unwrap_or_else(|e| {
            log::line(&format!("android: no rule for other versions: {e}"));
            None
        });
        let guard = if phone::is_running_on(&phone) {
            wait_for_storage();
            Guard::new(&phone)
        } else {
            Err(Refusal::new("phone", format!("This is not a {}. Nothing was changed.", phone.name)))
        };
        if let Err(e) = &guard {
            log::line(&format!("guard: {e}"));
        }
        let serial = phone::serial();
        Ok(Helper {
            phone,
            guard,
            versions,
            rule,
            session: None,
            serial,
            install: None,
            android: None,
            log: None,
            started: Instant::now(),
            screen,
        })
    }

    pub fn serial(&self) -> Option<&str> {
        self.serial.as_deref()
    }

    fn guard(&self) -> Outcome<&Guard> {
        self.guard.as_ref().map_err(Clone::clone)
    }

    fn look(&self) -> Option<Install<Look>> {
        let guard = self.guard.as_ref().ok()?;
        Install::open(Look { file: guard.read(TARGET).ok()?, size: guard.target_size() }).ok()
    }

    fn state(&self) -> State {
        match &self.install {
            Some(install) => install.state(),
            None => self.look().map_or(State::New, |i| i.state()),
        }
    }

    fn image(&self) -> String {
        match &self.install {
            Some(install) => install.image().map(str::to_string),
            None => self.look().and_then(|i| i.image().map(str::to_string)),
        }
        .unwrap_or_default()
    }

    fn session(&self) -> Outcome<()> {
        self.session.as_ref().map(|_| ()).ok_or_else(|| Refusal::new("session", "No session was started."))
    }

    fn chip(&self) -> Chip {
        loop {
            let chip = android::wifi_chip(&kernel_messages());
            if chip != Chip::Silent || self.started.elapsed() > CHIP_WAIT {
                return chip;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    /// Is everything there? Writes nothing.
    fn check(&mut self, floor: u8, info: &mut dyn FnMut(&str)) -> Outcome<()> {
        self.android = None;
        self.session()?;
        let guard = self.guard()?;
        match battery::level() {
            Some(level) if level >= floor => info(&format!("battery {level}%")),
            Some(level) => {
                return Err(Refusal::new(
                    "battery",
                    format!("The battery is at {level}%. Charge the phone to {floor}% and try again."),
                ));
            }
            None => {
                return Err(Refusal::new("battery", "The phone doesn't say how full its battery is. Restart it and try again."));
            }
        }
        let chip = match self.chip() {
            Chip::Known { driver, chip } => {
                info(&format!("Wi-Fi chip {chip}"));
                Some(driver)
            }
            Chip::Unknown { chip } => {
                log::line(&format!("check: Wi-Fi chip {chip}"));
                return Err(Refusal::new("chip", format!("This phone has a Wi-Fi chip that Luma doesn't support yet ({chip}).")));
            }
            Chip::Silent => {
                info("Wi-Fi chip not seen yet");
                None
            }
        };
        let first = phone::from_bootloader("slot_suffix").and_then(|s| Slot::from_suffix(&s));
        let android = android::read(guard, &self.versions, self.rule.as_ref(), first, chip.as_deref())?;
        let how = if android.unlisted { ", not on the list, signed and close enough" } else { "" };
        info(&format!("Android {}, {} files{how}", android.version.short(), android.firmware.len()));
        self.android = Some(android);
        Ok(())
    }

    fn begin(&mut self, digest: &str, bytes: u64, fresh: bool, info: &mut dyn FnMut(&str)) -> Outcome<()> {
        install::acceptable(digest, bytes, self.guard()?.target_size())?;
        let again = !fresh && self.state() != State::New && self.image() == digest;
        self.check(if again { FLOOR_AGAIN } else { battery::FLOOR }, info)?;
        if self.install.is_none() {
            // The first moment at which anything on this phone can be written.
            let target = self.guard()?.target()?;
            self.install = Some(Install::open(target)?);
        }
        let run = journal::new_run().map_err(|e| storage("random number", e))?;
        self.screen.show(|v| *v = working("Getting the storage ready", None));
        let installing = self.install.as_mut().ok_or_else(|| storage("open", "gone"))?;
        installing.begin(digest, bytes, fresh, run, &mut |done, all| info(&format!("progress:{done}:{all}")))?;
        if installing.state() == State::Done {
            // Finished before: only its last step is done again.
            place::slot_step_again(&installing.disk, &self.phone)?;
        }
        self.show_written();
        Ok(())
    }

    fn installing(&mut self) -> Outcome<&mut Install<Target>> {
        self.install.as_mut().ok_or_else(|| Refusal::new("image", "Nothing was begun."))
    }

    fn show_written(&self) {
        let Some(install) = &self.install else { return };
        if let State::Partial(have) = install.state() {
            let part = have as f32 / install.total().max(1) as f32;
            self.screen.show(|v| *v = working(&format!("{:.0}%", (part * 100.0).floor()), Some(part)));
        }
    }

    fn finish(&mut self, digest: &str, info: &mut dyn FnMut(&str)) -> Outcome<()> {
        if self.state() == State::Done && self.image() == digest {
            return Ok(());
        }
        let Some(android) = &self.android else { return Err(Refusal::new("image", "Nothing was begun.")) };
        let install = self.install.as_mut().ok_or_else(|| Refusal::new("image", "Nothing was begun."))?;
        if install.image() != Some(digest) {
            return Err(Refusal::new("image", "Another image was begun."));
        }
        if install.has(Extra::Boot).is_none() {
            return Err(Refusal::new("boot", "Luma's boot image is not complete."));
        }
        let (screen, phone) = (&self.screen, &self.phone);
        screen.show(|v| *v = working("Checking everything once more", Some(0.0)));
        let mut last = Instant::now();
        install.finish(
            digest,
            &android.version.fingerprint,
            &mut |done, all| {
                screen.show(|v| v.progress = Some(done as f32 / all.max(1) as f32));
                if last.elapsed() > Duration::from_millis(500) || done == all {
                    info(&format!("progress:{done}:{all}"));
                    last = Instant::now();
                }
            },
            &mut |target, image, boot| place::firmware(target, image, digest, phone, android, boot.as_deref()),
        )?;
        screen.show(|v| *v = working("Luma is on your phone and starts next", Some(1.0)));
        Ok(())
    }

    fn variable(&mut self, name: &str) -> Reply {
        let text = |t: &str| Ok(Answer::Okay(t.to_string()));
        match name {
            "luma-helper" => Ok(Answer::Okay(format!("1:{}", self.session.as_deref().unwrap_or("")))),
            "product" => text(&self.phone.product),
            "serialno" => text(self.serial.as_deref().unwrap_or("")),
            "is-userspace" => text("yes"),
            "version" => text("0.4"),
            "max-download-size" => Ok(Answer::Okay(format!("{PACKED:#x}"))),
            "luma-target" => text(TARGET),
            "luma-saved" => text(""),
            "luma-battery" => Ok(Answer::Okay(battery::level().map_or("unknown".into(), |l| l.to_string()))),
            "luma-android" => {
                let found = self.guard.as_ref().ok().and_then(android::describe);
                Ok(Answer::Okay(found.unwrap_or_else(|| "unknown".into())))
            }
            "luma-wifi" => Ok(Answer::Okay(match android::wifi_chip(&kernel_messages()) {
                Chip::Known { chip, .. } => chip,
                Chip::Unknown { chip } => format!("{chip} (not supported)"),
                Chip::Silent => "unknown".into(),
            })),
            "luma-state" => Ok(Answer::Okay(match self.state() {
                State::New => "new".into(),
                State::Partial(n) => format!("partial:{n}"),
                State::Done => "done".into(),
            })),
            "luma-image" => Ok(Answer::Okay(self.image())),
            "luma-bad" => {
                let bad = self.install.as_ref().map(|i| &i.bad[..i.bad.len().min(8)]).unwrap_or_default();
                Ok(Answer::Okay(bad.iter().map(u64::to_string).collect::<Vec<_>>().join(",")))
            }
            _ => Err(Refusal::new("command", "Unknown variable.")),
        }
    }

    fn luma(&mut self, command: &str, data: Vec<u8>, info: &mut dyn FnMut(&str)) -> Outcome<()> {
        let (name, rest) = command.split_once(' ').unwrap_or((command, ""));
        match name {
            "session" => {
                let [id] = arguments(rest)?;
                if id.len() != 16 || !id.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
                    return Err(Refusal::new("session", "The session number is not valid."));
                }
                match &self.session {
                    Some(own) if own != id => Err(Refusal::new("session", "Another installation is running on this phone.")),
                    _ => {
                        self.session = Some(id.to_string());
                        Ok(())
                    }
                }
            }
            "log" => {
                self.log = Some(log::text().into_bytes());
                Ok(())
            }
            "check" => {
                self.screen.show(|v| *v = working("Checking your phone", None));
                let again = self.state() != State::New;
                self.check(if again { FLOOR_AGAIN } else { battery::FLOOR }, info)?;
                self.screen.show(|v| *v = working("Ready. Go on at your computer.", None));
                Ok(())
            }
            _ => {
                self.session()?;
                match name {
                    "begin" => {
                        let fresh = rest.strip_suffix(" new");
                        let [digest, bytes] = arguments(fresh.unwrap_or(rest))?;
                        self.begin(digest, number(bytes)?, fresh.is_some(), info)
                    }
                    "write" => {
                        let [offset, length, digest] = arguments(rest)?;
                        let (offset, length) = (number(offset)?, number(length)?);
                        self.installing()?.write(offset, length, digest, &data)?;
                        self.show_written();
                        Ok(())
                    }
                    "kit-begin" | "boot-begin" => {
                        let [digest, bytes] = arguments(rest)?;
                        let bytes = number(bytes)?;
                        let extra = if name == "kit-begin" { Extra::Kit } else { Extra::Boot };
                        if extra == Extra::Boot && bytes != self.phone.boot_image {
                            return Err(Refusal::new("boot", "Luma's boot image has the wrong size."));
                        }
                        self.installing()?.extra_begin(extra, digest, bytes)
                    }
                    "kit" | "boot" => {
                        let [offset, length, digest] = arguments(rest)?;
                        let (offset, length) = (number(offset)?, number(length)?);
                        let extra = if name == "kit" { Extra::Kit } else { Extra::Boot };
                        self.installing()?.extra_write(extra, offset, length, digest, &data)
                    }
                    "finish" => {
                        let [digest] = arguments(rest)?;
                        self.finish(digest, info)
                    }
                    _ => Err(Refusal::new("command", "Unknown command.")),
                }
            }
        }
    }
}

pub fn working(text: &str, progress: Option<f32>) -> View {
    View { title: "Installing Luma".into(), progress, text: text.into(), foot: FOOT.into() }
}

fn kernel_messages() -> String {
    use std::io::Read;
    let Ok(mut file) = sys::kernel_messages() else { return String::new() };
    let mut text = String::new();
    let mut line = [0; 8192];
    loop {
        match file.read(&mut line) {
            Ok(n) if n > 0 => {
                text.push_str(&String::from_utf8_lossy(&line[..n]));
            }
            // The oldest message was overwritten while reading: go on.
            Err(e) if e.raw_os_error() == Some(libc::EPIPE) => {}
            _ => return text,
        }
    }
}

/// The phone's storage shows up a moment after the start.
fn wait_for_storage() {
    let start = Instant::now();
    let mut last = 0;
    while start.elapsed() < Duration::from_secs(30) {
        let blocks = crate::guard::scan().unwrap_or_default();
        // Settled: userdata is there and nothing was added since the last look.
        if blocks.iter().any(|b| b.name == TARGET) && blocks.len() == last {
            return;
        }
        last = blocks.len();
        std::thread::sleep(Duration::from_millis(500));
    }
    log::line("storage: userdata did not show up");
}

impl Handler for Helper {
    fn command(&mut self, command: &str, data: Vec<u8>, info: &mut dyn FnMut(&str)) -> Reply {
        if let Some(name) = command.strip_prefix("getvar:") {
            return self.variable(name);
        }
        match command {
            "reboot-bootloader" => return Ok(Answer::Restart(true)),
            "reboot" => return Ok(Answer::Restart(false)),
            "upload" => {
                return self.log.take().map(Answer::Data).ok_or_else(|| Refusal::new("command", "Nothing is ready to be read."));
            }
            _ => {}
        }
        let Some(rest) = command.strip_prefix("oem luma-") else {
            log::line("command: refused one that isn't Luma's");
            return Err(Refusal::new("command", "Luma's helper doesn't do this."));
        };
        let result = self.luma(rest, data, info);
        if let Err(e) = &result {
            log::line(&format!("{}: {e}", rest.split(' ').next().unwrap_or("")));
            // A damaged or misplaced piece is simply sent again.
            if !matches!(e.code, "chunk" | "command" | "session") {
                let text = e.text.clone();
                self.screen
                    .show(|v| *v = View { title: "Luma isn't installed yet".into(), progress: None, text, foot: v.foot.clone() });
            }
        }
        result.map(|()| Answer::Okay(String::new()))
    }

    fn download(&mut self, size: usize) -> Result<(), Refusal> {
        self.session()?;
        if size as u64 > PACKED {
            return Err(Refusal::new("chunk", "The piece is too large."));
        }
        Ok(())
    }

    fn restart(&mut self, bootloader: bool) {
        // Let the last answer reach the computer.
        std::thread::sleep(Duration::from_millis(300));
        self.install = None;
        let error = sys::restart(bootloader.then_some("bootloader"));
        log::line(&format!("restart: {error}"));
    }
}
