// SPDX-License-Identifier: Apache-2.0
//! The installed Luma's slot step: from "started once from memory" to "starts
//! by itself", without a moment in which a loss of power leaves the phone
//! with a half-written image in the slot it starts from.
//!
//! 1. Write the slot that isn't active, and read it back.
//! 2. Give it one try and restart into it.
//! 3. The system that then runs is the proof: once its screen has stayed on
//!    for a while it marks its slot good and writes the other one.
//!
//! What comes next is always decided from what is on the phone, never from
//! memory, so that it can stop anywhere and be started again. A phone with
//! only one usable slot gets its image written directly and is recorded as
//! having no way back.

use crate::guard::{Slot, SlotDoor};
use crate::phone::Phone;
use crate::{log, sha256, sys};
use std::fs::{self, File};
use std::io;
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

/// Tries before the other slot counts as not usable. A cable pulled in the
/// wrong second costs one.
pub const TRIES: u8 = 3;

/// The slot flags of one slot: tries left, then bits.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Flags {
    pub tries: u8,
    pub bits: u8,
}

const UNBOOTABLE: u8 = 1;
const SUCCESSFUL: u8 = 2;
const ACTIVE: u8 = 4;
const FASTBOOT_OK: u8 = 8;

impl Flags {
    pub fn good(self) -> bool {
        self.bits & (UNBOOTABLE | SUCCESSFUL) == SUCCESSFUL
    }

    fn one_try(self) -> Flags {
        Flags { tries: 1, bits: self.bits & !(UNBOOTABLE | SUCCESSFUL | ACTIVE) | FASTBOOT_OK }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Seen {
    pub active: Slot,
    pub flags: [Flags; 2],
    /// Which slots hold Luma's boot image, complete.
    pub ours: [bool; 2],
    /// The other slot has the rest of what a start needs.
    pub complete: bool,
    /// Tries the other slot has had.
    pub tried: u8,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Next {
    Write(Slot),
    /// Give this slot one try and restart into it.
    Try(Slot),
    MarkGood,
    Done {
        fallback: bool,
    },
}

pub fn next(s: &Seen) -> Next {
    let (this, other) = (s.active, s.active.other());
    let (mine, theirs) = (s.flags[this as usize], s.flags[other as usize]);
    // An update of Android marks a slot unbootable while it is half-written:
    // such a slot is not touched and not counted on.
    let usable = s.complete && theirs.bits & UNBOOTABLE == 0;
    if s.ours[this as usize] {
        if !mine.good() {
            return Next::MarkGood;
        }
        // The other one ran before (it is marked good), so with the same
        // image it can run again.
        return match (usable && theirs.good(), s.ours[other as usize]) {
            (true, false) => Next::Write(other),
            (fallback, _) => Next::Done { fallback },
        };
    }
    if usable && s.tried < TRIES {
        return if s.ours[other as usize] { Next::Try(other) } else { Next::Write(other) };
    }
    Next::Write(this)
}

/// What the slot step sees and does. A trait so that the tests can stand in
/// for the phone and its bootloader.
pub trait Slots {
    fn look(&mut self) -> io::Result<Seen>;
    fn write(&mut self, slot: Slot) -> io::Result<()>;
    /// Only returns when the restart did not happen.
    fn one_try(&mut self, slot: Slot) -> io::Result<()>;
    fn mark_good(&mut self) -> io::Result<()>;
    fn record(&mut self, active: Slot, fallback: bool) -> io::Result<()>;
}

pub fn run(slots: &mut dyn Slots, report: &mut dyn FnMut(&str)) -> io::Result<bool> {
    // Every step moves forward; more rounds than this mean that a step did
    // not do what it said.
    for _ in 0..6 {
        let seen = slots.look()?;
        let next = next(&seen);
        log::line(&format!("slots: {seen:?} -> {next:?}"));
        match next {
            Next::Write(slot) => {
                let second = seen.ours[seen.active as usize];
                report(if second { "writing:3:3" } else { "writing:1:3" });
                slots.write(slot)?;
            }
            Next::Try(slot) => {
                report("restarting");
                slots.one_try(slot)?;
                return Err(io::Error::other("the restart did not happen"));
            }
            Next::MarkGood => slots.mark_good()?,
            Next::Done { fallback } => {
                slots.record(seen.active, fallback)?;
                report(if fallback { "done" } else { "done-one-slot" });
                return Ok(fallback);
            }
        }
    }
    Err(io::Error::other("the slot step does not come to an end"))
}

/// One of these runs when Luma's own screen has started.
const SCREENS: [&str; 2] = ["gnome-shell", "phosh"];
/// How long it has to stay before the slot it started from counts as good. A
/// screen that can't use the display ends within a few seconds.
const STEADY: Duration = Duration::from_secs(20);

/// The process that draws Luma's screen, by number.
pub fn screen() -> Option<u32> {
    fs::read_dir("/proc").ok()?.flatten().find_map(|p| {
        let name = fs::read_to_string(p.path().join("comm")).ok()?;
        SCREENS.contains(&name.trim()).then(|| p.file_name().to_string_lossy().parse().ok())?
    })
}

fn wait_for_a_steady_screen() -> io::Result<()> {
    let start = Instant::now();
    let mut seen = (None, Instant::now());
    while start.elapsed() < Duration::from_secs(300) {
        let now = screen();
        if now != seen.0 {
            seen = (now, Instant::now());
        } else if now.is_some() && seen.1.elapsed() >= STEADY {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(500));
    }
    Err(io::Error::other("Luma's screen doesn't stay on"))
}

/// Where the slot flags are in `devinfo`: four bytes per slot, two used.
const FLAGS_AT: usize = 48;
const FLAGS_SIZE: usize = 8;

/// Change two bytes of the slot flags. Everything else in the partition is
/// compared before and after; a difference is put back.
fn change_flags(door: &SlotDoor, slot: Slot, to: Flags) -> io::Result<()> {
    let (file, size) = door.slot_flags()?;
    let mut before = vec![0; size as usize];
    file.read_exact_at(&mut before, 0)?;
    if &before[..4] != b"DEVI" {
        return Err(io::Error::other("the slot flags are not where they should be"));
    }
    let mut wanted = before.clone();
    let at = FLAGS_AT + 4 * slot as usize;
    wanted[at..at + 2].copy_from_slice(&[to.tries, to.bits]);
    file.write_all_at(&wanted[at..at + 2], at as u64)?;
    sys::forget_cache(&file)?;
    let mut after = vec![0; size as usize];
    file.read_exact_at(&mut after, 0)?;
    if after != wanted {
        let outside = |b: &[u8]| [&b[..FLAGS_AT], &b[FLAGS_AT + FLAGS_SIZE..]].concat();
        let harmed = outside(&after) != outside(&before);
        let back = if harmed { 0..before.len() } else { FLAGS_AT..FLAGS_AT + FLAGS_SIZE };
        file.write_all_at(&before[back.clone()], back.start as u64)?;
        sys::forget_cache(&file)?;
        return Err(io::Error::other(if harmed { "devinfo changed outside the flags" } else { "the slot flags did not change" }));
    }
    Ok(())
}

pub struct Pixel<'a> {
    pub door: SlotDoor,
    pub phone: &'a Phone,
    /// `/var/lib/luma-phone`
    pub folder: PathBuf,
    pub image: Vec<u8>,
}

impl Pixel<'_> {
    fn on_trial(&self) -> PathBuf {
        Path::new("/var").join(&self.phone.on_trial)
    }

    fn trial_over(&self) -> io::Result<()> {
        match fs::remove_file(self.on_trial()) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => Err(e),
            _ => Ok(()),
        }
    }

    fn tries_file(&self) -> PathBuf {
        self.folder.join("slot-tries")
    }

    fn flags(&self) -> io::Result<[Flags; 2]> {
        let (file, _) = self.door.read(crate::guard::FLAGS)?;
        sys::forget_cache(&file)?;
        let mut b = [0; FLAGS_AT + FLAGS_SIZE];
        file.read_exact_at(&mut b, 0)?;
        if &b[..4] != b"DEVI" {
            return Err(io::Error::other("the slot flags are not where they should be"));
        }
        Ok([0, 1].map(|s| Flags { tries: b[FLAGS_AT + 4 * s], bits: b[FLAGS_AT + 4 * s + 1] }))
    }

    fn holds_image(&self, slot: Slot) -> io::Result<bool> {
        let (file, size) = self.door.read(crate::guard::BOOT_SLOTS[slot as usize])?;
        if size != self.image.len() as u64 {
            return Ok(false);
        }
        sys::forget_cache(&file)?;
        let mut data = vec![0; size as usize];
        file.read_exact_at(&mut data, 0)?;
        Ok(data == self.image)
    }

    /// Does this slot have what the bootloader needs besides the boot image?
    fn complete(&self, slot: Slot) -> bool {
        let start = |name: &str| {
            let (file, _) = self.door.read(&format!("{name}{}", slot.suffix())).ok()?;
            let mut b = [0; 8];
            file.read_exact_at(&mut b, 0).ok()?;
            Some(b)
        };
        let known: [(&str, &[u8]); 4] =
            [("init_boot", b"ANDROID!"), ("vendor_boot", b"VNDRBOOT"), ("dtbo", &[0xd7, 0xb7, 0xab, 0x1e]), ("vbmeta", b"AVB0")];
        let firmware = ["bl1", "pbl", "bl2", "bl31", "abl", "tzsw", "gsa", "ldfw"];
        let missing: Vec<_> = known
            .iter()
            .filter(|(name, magic)| !start(name).is_some_and(|b| b.starts_with(magic)))
            .map(|(name, _)| *name)
            .chain(firmware.into_iter().filter(|name| start(name).is_none_or(|b| b == [0; 8] || b == [0xff; 8])))
            .collect();
        if !missing.is_empty() {
            log::line(&format!("slots: slot {} lacks {}", slot.suffix(), missing.join(", ")));
        }
        missing.is_empty()
    }
}

impl Slots for Pixel<'_> {
    fn look(&mut self) -> io::Result<Seen> {
        let active = match sys::boot_unit(None)? {
            1 => Slot::A,
            2 => Slot::B,
            other => return Err(io::Error::other(format!("the phone starts from boot unit {other}"))),
        };
        Ok(Seen {
            active,
            flags: self.flags()?,
            ours: [self.holds_image(Slot::A)?, self.holds_image(Slot::B)?],
            complete: self.complete(active.other()),
            tried: fs::read_to_string(self.tries_file()).ok().and_then(|t| t.trim().parse().ok()).unwrap_or(0),
        })
    }

    fn write(&mut self, slot: Slot) -> io::Result<()> {
        {
            let (file, size) = self.door.boot_slot(slot)?;
            if size != self.image.len() as u64 {
                return Err(io::Error::other("the boot image doesn't have the slot's size"));
            }
            file.write_all_at(&self.image, 0)?;
            file.sync_all()?;
        }
        if self.holds_image(slot)? { Ok(()) } else { Err(io::Error::other("the boot image reads back wrong")) }
    }

    fn one_try(&mut self, slot: Slot) -> io::Result<()> {
        let tried = self.look()?.tried + 1;
        // Only this step decides that the slot is good, not the clock.
        let on_trial = self.on_trial();
        if let Some(folder) = on_trial.parent() {
            fs::create_dir_all(folder)?;
        }
        fs::write(&on_trial, "")?;
        fs::write(self.tries_file(), format!("{tried}\n"))?;
        sys::sync_filesystem(&File::open(&self.folder)?)?;
        let old = self.flags()?[slot as usize];
        change_flags(&self.door, slot, old.one_try())?;
        let unit = [1, 2][slot as usize];
        match sys::boot_unit(Some(unit)) {
            Ok(now) if now == unit => {}
            result => {
                change_flags(&self.door, slot, old)?;
                return Err(io::Error::other(format!("the start slot did not change ({result:?})")));
            }
        }
        // Give the computer a moment to read "restarting".
        std::thread::sleep(Duration::from_secs(3));
        let _ = std::process::Command::new("systemctl").arg("reboot").status();
        std::thread::sleep(Duration::from_secs(120));
        Ok(())
    }

    /// The step every start of Luma has used since the first Pixels.
    fn mark_good(&mut self) -> io::Result<()> {
        wait_for_a_steady_screen()?;
        self.trial_over()?;
        let status = std::process::Command::new("systemctl").args(["start", &self.phone.mark_good]).status()?;
        let slot = self.look()?.active;
        if self.flags()?[slot as usize].good() {
            Ok(())
        } else {
            Err(io::Error::other(format!("the running slot was not marked good ({status})")))
        }
    }

    fn record(&mut self, active: Slot, fallback: bool) -> io::Result<()> {
        self.trial_over()?;
        let slots: Vec<_> = if fallback { vec![active, active.other()] } else { vec![active] };
        let text = serde_json::json!({
            "slots": slots.iter().map(|s| s.suffix()).collect::<Vec<_>>(),
            "fallback": fallback,
            "boot": sha256(&self.image),
            // Without a fallback this copy is the only way back from a bad
            // kernel: an update keeps it until the new one has started.
            "copy": self.folder.join("boot.img"),
        });
        let path = self.folder.join("boot-slots.json");
        let new = path.with_extension("new");
        fs::write(&new, serde_json::to_vec_pretty(&text)?)?;
        File::open(&new)?.sync_all()?;
        fs::rename(&new, &path)?;
        sys::sync_filesystem(&File::open(&self.folder)?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Boot {
        Android,
        Luma,
        Torn,
    }

    /// The phone and its first bootloader stage, as read from bl1 (Pixel 9
    /// notes, RESUME 4): it takes the slot from the boot unit, starts a slot
    /// marked successful, counts down the tries of one that isn't, and goes
    /// back to the other slot when they are used up and that one is good.
    #[derive(Clone, Debug)]
    struct Model {
        unit: Slot,
        flags: [Flags; 2],
        boot: [Boot; 2],
        complete: [bool; 2],
        tried: u8,
        /// Steps until the power goes.
        left: Option<u32>,
        recorded: Option<bool>,
        restarted: bool,
        steps: u32,
    }

    #[derive(Debug, PartialEq)]
    enum Start {
        Android,
        Luma,
        Bootloader,
    }

    impl Model {
        fn new() -> Model {
            Model {
                unit: Slot::A,
                flags: [Flags { tries: 7, bits: 0x1e }, Flags { tries: 2, bits: 0x1a }],
                boot: [Boot::Android; 2],
                complete: [true; 2],
                tried: 0,
                left: None,
                recorded: None,
                restarted: false,
                steps: 0,
            }
        }

        fn step(&mut self) -> io::Result<()> {
            self.steps += 1;
            match &mut self.left {
                Some(0) => Err(io::Error::other("no power")),
                Some(n) => {
                    *n -= 1;
                    Ok(())
                }
                None => Ok(()),
            }
        }

        fn start(&mut self) -> Start {
            self.left = None;
            self.restarted = false;
            for _ in 0..2 {
                let s = self.unit as usize;
                let o = self.unit.other();
                let f = &mut self.flags[s];
                let start = if f.good() {
                    true
                } else if f.bits & UNBOOTABLE == 0 && f.tries > 0 {
                    f.tries -= 1;
                    true
                } else {
                    false
                };
                if start {
                    if !self.complete[s] {
                        return Start::Bootloader;
                    }
                    self.flags[s].bits |= ACTIVE;
                    self.flags[o as usize].bits &= !ACTIVE;
                    return match self.boot[s] {
                        Boot::Android => Start::Android,
                        Boot::Luma => Start::Luma,
                        Boot::Torn => Start::Bootloader,
                    };
                }
                if !self.flags[o as usize].good() {
                    return Start::Bootloader;
                }
                self.unit = o;
            }
            Start::Bootloader
        }
    }

    impl Slots for Model {
        fn look(&mut self) -> io::Result<Seen> {
            Ok(Seen {
                active: self.unit,
                flags: self.flags,
                ours: self.boot.map(|b| b == Boot::Luma),
                complete: self.complete[self.unit.other() as usize],
                tried: self.tried,
            })
        }
        fn write(&mut self, slot: Slot) -> io::Result<()> {
            self.step()?;
            self.boot[slot as usize] = Boot::Torn;
            self.step()?;
            self.boot[slot as usize] = Boot::Luma;
            Ok(())
        }
        fn one_try(&mut self, slot: Slot) -> io::Result<()> {
            self.step()?;
            self.tried += 1;
            self.step()?;
            self.flags[slot as usize] = self.flags[slot as usize].one_try();
            self.step()?;
            self.unit = slot;
            self.step()?;
            self.restarted = true;
            Err(io::Error::other("restart"))
        }
        fn mark_good(&mut self) -> io::Result<()> {
            self.step()?;
            let f = &mut self.flags[self.unit as usize];
            *f = Flags { tries: 7, bits: (f.bits | SUCCESSFUL) & !UNBOOTABLE };
            Ok(())
        }
        fn record(&mut self, _: Slot, fallback: bool) -> io::Result<()> {
            self.step()?;
            self.recorded = Some(fallback);
            Ok(())
        }
    }

    /// Go on until done. When the phone starts into Android or stops in the
    /// bootloader, the computer starts Luma from memory. Returns how often.
    fn finish(m: &mut Model) -> u32 {
        let mut helped = 0;
        for _ in 0..12 {
            if run(m, &mut |_| ()).is_ok() {
                return helped;
            }
            if m.start() != Start::Luma {
                helped += 1;
            }
        }
        panic!("no end: {m:?}");
    }

    #[test]
    fn two_slots_one_restart() {
        let mut m = Model::new();
        assert_eq!(finish(&mut m), 0);
        assert_eq!((m.recorded, m.boot, m.unit, m.tried), (Some(true), [Boot::Luma; 2], Slot::B, 1));
        assert!(m.flags.iter().all(|f| f.good()));
        assert_eq!(m.start(), Start::Luma);
        let mut m = Model { unit: Slot::B, ..Model::new() };
        finish(&mut m);
        assert_eq!((m.recorded, m.unit), (Some(true), Slot::A));
    }

    #[test]
    fn the_slot_in_use_is_never_half_written_with_two_slots() {
        let all = {
            let mut m = Model::new();
            finish(&mut m);
            m.steps
        };
        assert!(all >= 9);
        for cut in 0..all {
            let mut m = Model::new();
            m.left = Some(cut);
            // Power may go in the first run or, after the trial restart, in the second.
            while run(&mut m, &mut |_| ()).is_err() && m.restarted {
                let left = m.left;
                assert_eq!(m.start(), Start::Luma);
                m.left = left;
            }
            assert_ne!(m.boot[m.unit as usize], Boot::Torn, "cut {cut}: {m:?}");
            let start = m.start();
            assert_ne!(start, Start::Bootloader, "cut {cut}");
            finish(&mut m);
            assert_eq!((m.recorded, m.boot), (Some(true), [Boot::Luma; 2]), "cut {cut}");
            assert_eq!(m.start(), Start::Luma, "cut {cut}");
        }
    }

    #[test]
    fn one_usable_slot_is_written_directly_and_said_so() {
        for change in [(|m: &mut Model| m.complete[1] = false) as fn(&mut Model), |m| m.flags[1].bits |= UNBOOTABLE] {
            for cut in (0..8).map(Some).chain([None]) {
                let mut m = Model::new();
                change(&mut m);
                m.left = cut;
                let _ = run(&mut m, &mut |_| ());
                m.start();
                finish(&mut m);
                assert_eq!((m.recorded, m.boot, m.unit), (Some(false), [Boot::Luma, Boot::Android], Slot::A), "{cut:?}");
                assert_eq!(m.start(), Start::Luma);
            }
        }
    }

    #[test]
    fn a_slot_that_never_starts_is_given_up_after_three_tries() {
        let mut m = Model::new();
        let mut helped = 0;
        for _ in 0..12 {
            if run(&mut m, &mut |_| ()).is_ok() {
                break;
            }
            // The try hangs: the bootloader has used it up and goes back.
            m.flags[m.unit as usize].tries = 0;
            assert_eq!(m.start(), Start::Android);
            helped += 1;
        }
        assert_eq!((helped, m.recorded, m.unit, m.boot[0]), (3, Some(false), Slot::A, Boot::Luma));
        assert_eq!(m.start(), Start::Luma);
    }

    #[test]
    fn done_stays_done() {
        let mut m = Model::new();
        finish(&mut m);
        let (boot, flags) = (m.boot, m.flags);
        m.steps = 0;
        assert!(run(&mut m, &mut |_| ()).unwrap());
        assert_eq!((m.boot, m.flags, m.steps), (boot, flags, 1));
    }

    #[test]
    fn a_try_uses_the_bytes_that_worked_on_the_phone() {
        assert_eq!(Flags { tries: 2, bits: 0x1a }.one_try(), Flags { tries: 1, bits: 0x18 });
        assert!(Flags { tries: 7, bits: 0x1e }.good());
        assert!(!Flags { tries: 7, bits: 0x1f }.good());
    }
}
