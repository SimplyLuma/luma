// SPDX-License-Identifier: Apache-2.0
//! Each failure once, by name: what the person reads, and what the phone's
//! memory looks like afterwards.

use luma_phone_install::engine::Options;
use luma_phone_install::family::{Slot, Target};
use luma_phone_install::recipe::{Allow, State};
use luma_phone_install::words::{Outcome, PhoneIs, Problem, Step};
use luma_phone_publish::sha256;
use luma_pretend_phone::bench::{BASE, Bench, Condition, NetTrouble, Release, check_commands, condition, limits};
use luma_pretend_phone::{Make, Mode, Phone, Point, Trouble, UnlockStyle, What};

const IMAGE: usize = 1_300_000;
const PIECE: u64 = 256 << 10;

fn release() -> Release {
    Release::new(IMAGE, PIECE, |_| ())
}

fn pixel() -> Phone {
    Phone::new(Make::pixel_9(), "PRETEND0001")
}

struct Expect {
    problem: Problem,
    phone: Condition,
}

/// Runs the installation, checks the claim about the phone against the phone,
/// then shows that an undisturbed second run finishes the job.
fn ends(r: &Release, b: &Bench, want: Expect) {
    let before = fresh_copy(&b.phones.borrow()[0]);
    let out = b.run(r.options());
    let Outcome::Ended { problem, phone_is, what, .. } = out else { panic!("installed, wanted {:?}", want.problem) };
    assert_eq!(std::mem::discriminant(&problem), std::mem::discriminant(&want.problem), "{problem:?}, log {:#?}", b.log.borrow());
    let phone = b.phones.borrow_mut().remove(0);
    let (writable, plain_restart) = limits(&phone);
    let is = condition(&before, &phone, writable);
    assert_eq!(is, want.phone, "{what}");
    assert_eq!(phone_is, claim(is), "{what}");
    check_commands(&phone, writable, plain_restart);
    if is == Condition::Untouched {
        assert!(!phone.commands.iter().any(|c| c.starts_with("flash:") || c.starts_with("oem luma-begin")), "{:?}", phone.commands);
    }
}

fn claim(c: Condition) -> PhoneIs {
    match c {
        Condition::Untouched => PhoneIs::Untouched,
        Condition::Unlocked => PhoneIs::Unlocked,
        _ => PhoneIs::Unfinished,
    }
}

fn fresh_copy(p: &Phone) -> Phone {
    let mut n = Phone::new(p.make.clone(), &p.serial);
    n.parts = p.parts.clone();
    n.locked = p.locked;
    n.slot = p.slot;
    n
}

fn installs(r: &Release, b: &Bench) -> Phone {
    let before = fresh_copy(&b.phones.borrow()[0]);
    let out = b.run(r.options());
    assert!(matches!(out, Outcome::Installed { .. }), "{out:#?}\nlog {:#?}\nsteps {:?}", b.log.borrow(), b.steps());
    b.pass_time(60);
    let phone = b.phones.borrow_mut().remove(0);
    assert_eq!(phone.mode, Mode::Luma);
    assert_eq!(phone.installed(), Some(sha256(&r.image)));
    let (writable, plain_restart) = limits(&phone);
    assert_eq!(condition(&before, &phone, writable), Condition::Installed);
    check_commands(&phone, writable, plain_restart);
    phone
}

#[test]
fn a_locked_pixel_9_gets_luma() {
    let r = release();
    let b = Bench::new(&r, pixel());
    let p = installs(&r, &b);
    assert_eq!(p.slots_written, 2);
    assert_eq!(*b.asked.borrow(), ["erase"]);
    use Step::*;
    let want = [
        Catalogue, CheckPhone, GetReady, AskErase, Unlock, PhoneRestarts, StartHelper, PhoneRestarts, CheckAndroid, Erase, Copy, WriteStart, Compare,
        WriteStart, PhoneRestarts, WriteStart, StartLuma, FirstStart, StartLuma, FirstStart,
    ];
    // Nobody is told to plug in a cable that never came out.
    assert_eq!(b.steps(), want);
    // Everything asked for before the erase was still possible to stop for free.
    // The computer writes no partition and never sends a plain restart.
    assert!(!p.commands.iter().any(|c| c.starts_with("flash:") || c.starts_with("set_active") || c == "reboot"));
    assert_eq!(p.commands.iter().filter(|c| *c == "boot").count(), 2, "helper, then Luma");
    let at = |s: &str| p.commands.iter().position(|c| c.starts_with(s)).unwrap();
    assert!(at("oem luma-check") < at("oem luma-begin"));
}

#[test]
fn every_android_version_of_the_recipe_installs() {
    let r = release();
    for (android, bootloader, radio) in [
        ("17 CP41.260814.003.B1", "ripcurrentpro-17.0-15739203", "g5400c-260728-260806-B-16025591"),
        ("17 CP4A.261205.008.B2", "ripcurrentpro-17.0-16433847", "g5400c-260818-261007-B-16536938"),
    ] {
        let mut p = pixel();
        (p.make.android, p.make.bootloader, p.make.radio) = (android.into(), bootloader, radio);
        installs(&r, &Bench::new(&r, p));
        // Bootloader and radio of two different ones belong to neither.
        let mut p = pixel();
        p.make.bootloader = "ripcurrentpro-17.0-16433847";
        ends(&r, &Bench::new(&r, p), Expect { problem: Problem::BootloaderVersion { has: String::new() }, phone: Condition::Untouched });
    }
}

#[test]
fn an_unlocked_pixel_9_is_not_unlocked_again() {
    let r = release();
    let b = Bench::new(&r, pixel().unlocked());
    let p = installs(&r, &b);
    assert!(!p.commands.iter().any(|c| c == "flashing unlock"));
}

#[test]
fn the_drafts_hold_on_the_other_two_phones() {
    let r = release();
    let b = Bench::new(&r, Phone::new(Make::titan_2_elite(), "PRETEND0002"));
    let p = installs(&r, &b);
    // Android's slot and everything on the phone itself stay.
    assert!(!p.commands.iter().any(|c| c == "boot" || c.contains("boot_b")));
    assert_eq!(p.commands.iter().filter(|c| *c == "flash:boot_a").count(), 2, "helper, then Luma");

    let b = Bench::new(&r, Phone::new(Make::fairphone_6(), "PRETEND0003"));
    let before = b.phones.borrow()[0].parts.clone();
    let p = installs(&r, &b);
    // A plain restart would have cleared these.
    for m in ["modemst1", "modemst2", "fsg", "fsc"] {
        assert_eq!(p.parts[m], before[m]);
    }
    assert!(!p.commands.iter().any(|c| c == "reboot"));
}

#[test]
fn drafts_are_switched_off() {
    let r = release();
    let run = |r: &Release, make: Make, allow: Allow| {
        let b = Bench::new(r, Phone::new(make, "PRETEND0002"));
        let out = b.run(Options { allow, ..r.options() });
        assert!(b.phones.borrow()[0].commands.iter().all(|c| c.starts_with("getvar:")) || matches!(out, Outcome::Installed { .. }));
        out
    };
    let refused = |o: Outcome| matches!(o, Outcome::Ended { problem: Problem::NotYet(_), phone_is: PhoneIs::Untouched, .. });
    // Not even a developer's switch runs a draft.
    for allow in [Allow::Ready, Allow::Testing] {
        assert!(refused(run(&r, Make::titan_2_elite(), allow)));
        assert!(refused(run(&r, Make::fairphone_6(), allow)));
    }
    // The Pixel 9 is still being tested: only with the switch, whatever the
    // catalogue calls it.
    assert!(refused(run(&r, Make::pixel_9(), Allow::default())));
    let soon = |change: fn(&mut luma_phone_install::recipe::Recipe)| Release::with(IMAGE, PIECE, "coming_soon", luma_pretend_phone::bench::DATE, change);
    assert!(matches!(run(&soon(|_| ()), Make::pixel_9(), Allow::Testing), Outcome::Installed { .. }));
    // Ready, but the catalogue still says "coming soon"; then neither.
    assert!(refused(run(&soon(|r| r.state = State::Ready), Make::pixel_9(), Allow::Ready)));
    let r = Release::new(IMAGE, PIECE, |r| r.state = State::Ready);
    assert!(matches!(run(&r, Make::pixel_9(), Allow::Ready), Outcome::Installed { .. }));
}

#[test]
fn refuses_before_anything_changes() {
    let r = release();
    let none = |s: &str| s.to_string();
    let cases: Vec<(&str, Box<dyn Fn(&mut Phone)>, Problem)> = vec![
        ("wrong product", Box::new(|p| p.make.product = "komodo"), Problem::UnknownPhone(none(""))),
        ("no product", Box::new(|p| p.make.product = ""), Problem::UnknownPhone(none(""))),
        ("carrier-locked, unlock ability 0", Box::new(|p| p.unlock_ability = false), Problem::CantUnlock),
        ("unlock refused by the bootloader", Box::new(|p| p.unlock_style = UnlockStyle::Fails), Problem::UnlockRefused),
        ("battery nearly empty", Box::new(|p| p.battery = 9), Problem::BatteryLow { needs: 40 }),
        ("voltage of a low battery", Box::new(|p| p.battery = 20), Problem::BatteryLow { needs: 40 }),
        ("radio of another release", Box::new(|p| p.make.radio = "g5400c-251201-260127-B-14784805"), Problem::BootloaderVersion { has: none("") }),
        ("radio not told", Box::new(|p| p.make.radio = ""), Problem::BootloaderVersion { has: none("") }),
        ("bootloader version not told", Box::new(|p| p.make.bootloader = ""), Problem::BootloaderVersion { has: none("") }),
        ("bootloader of an old Android", Box::new(|p| p.make.bootloader = "ripcurrentpro-16.4-13291550"), Problem::BootloaderVersion { has: none("") }),
        ("small download limit", Box::new(|p| p.make.max_download = 2000), Problem::TooSmall(none(""))),
    ];
    for (name, change, problem) in cases {
        println!("-- {name}");
        let mut p = pixel();
        change(&mut p);
        let b = Bench::new(&r, p);
        let sent = !matches!(problem, Problem::UnlockRefused);
        ends(&r, &b, Expect { problem, phone: Condition::Untouched });
        if sent {
            assert!(!b.steps().contains(&Step::Unlock) && b.asked.borrow().is_empty(), "{name}: known before the unlock, said before the unlock");
        }
    }
}

/// Two releases in a recipe: the bootloader of one with the radio of the other
/// is neither of them.
#[test]
fn bootloader_and_radio_belong_together() {
    let r = Release::new(IMAGE, PIECE, |r| {
        if r.product == "tokay" {
            let mut n = r.needs.releases[0].clone();
            (n.android, n.bootloader, n.radio) = ("17 NEXT".into(), Some("next-boot".into()), Some("next-radio".into()));
            r.needs.releases.push(n);
        }
    });
    installs(&r, &Bench::new(&r, pixel()));
    let mut p = pixel();
    p.make.radio = "next-radio";
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::BootloaderVersion { has: String::new() }, phone: Condition::Untouched });
    // Two versions can share a bootloader: the helper looks again.
    let mut p = pixel().unlocked();
    p.make.android = "17 CP3A.261005.005".into();
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::AndroidVersion { has: String::new() }, phone: Condition::Untouched });
}

/// A monthly Android after the listed ones: taken when the bootloader's numbers
/// lie in the recipe's range, with a word about it before the unlock. Outside of
/// it, or known to be bad: refused before the unlock.
#[test]
fn a_later_android_version() {
    let r = release();
    let phone = |android: &str, bootloader: &'static str, radio: &'static str| {
        let mut p = pixel();
        (p.make.android, p.make.bootloader, p.make.radio) = (android.into(), bootloader, radio);
        p
    };
    let (boot, radio) = ("ripcurrentpro-17.0-16600000", "g5400c-261010-261111-B-16700000");
    let later = "17 CP4A.270105.003.A1";
    let b = Bench::new(&r, phone(later, boot, radio));
    installs(&r, &b);
    let untouched = |p: Phone, problem: Problem| ends(&r, &Bench::new(&r, p), Expect { problem, phone: Condition::Untouched });
    let pair = || Problem::BootloaderVersion { has: String::new() };
    for (boot, radio) in [
        ("ripcurrentpro-17.0-16433846", radio),
        ("ripcurrentpro-17.0-17000000", radio),
        ("ripcurrentpro-17.1-16600000", radio),
        ("ripcurrentpro-17.0-+16600000", radio),
        (boot, "g5400c-270301-270302-B-17000001"),
        (boot, "g5400d-261010-261111-B-16700000"),
        (boot, ""),
    ] {
        untouched(phone(later, boot, radio), pair());
    }
    // The bootloader fits and Android doesn't: said before the erase at least.
    let android = || Problem::AndroidVersion { has: String::new() };
    for other in ["17 CP5A.270401.001", "17 CP4A.270305.001", "17 CP4A.261204.001", "17 CP4A.27010.001"] {
        untouched(phone(other, boot, radio).unlocked(), android());
    }
    let r = Release::new(IMAGE, PIECE, |r| {
        let mut bad = r.needs.releases[0].clone();
        (bad.android, bad.bootloader, bad.radio) = ("17 CP4A.270105.003.A1".into(), Some("ripcurrentpro-17.0-16600000".into()), Some("g5400c-261010-261111-B-16700000".into()));
        r.needs.bad.push(bad);
    });
    ends(&r, &Bench::new(&r, phone(later, boot, radio)), Expect { problem: pair(), phone: Condition::Untouched });
    ends(&r, &Bench::new(&r, phone(later, "ripcurrentpro-17.0-16600001", radio).unlocked()), Expect { problem: android(), phone: Condition::Untouched });
}

/// Where the bootloader keeps quiet about the battery, the person is asked, and
/// only where the unlock would erase something.
#[test]
fn a_battery_nobody_tells_about() {
    let r = release();
    let quiet = |locked: bool, battery: u8| {
        let mut p = pixel();
        p.make.tells_battery = false;
        p.locked = locked;
        p.battery = battery;
        Bench::new(&r, p)
    };
    let b = quiet(true, 85);
    installs(&r, &b);
    assert_eq!(*b.asked.borrow(), ["battery", "erase"]);

    let mut b = quiet(true, 20);
    b.battery_is_full = false;
    ends(&r, &b, Expect { problem: Problem::BatteryLow { needs: 40 }, phone: Condition::Untouched });
    assert_eq!(*b.asked.borrow(), ["battery"]);

    // Between "surely low" and "surely enough" the voltage settles nothing.
    let mut p = pixel();
    p.battery = 45;
    let b = Bench::new(&r, p);
    installs(&r, &b);
    assert_eq!(*b.asked.borrow(), ["battery", "erase"]);

    let b = quiet(false, 85);
    installs(&r, &b);
    assert_eq!(*b.asked.borrow(), ["erase"]);
    let b = quiet(false, 39);
    ends(&r, &b, Expect { problem: Problem::BatteryLow { needs: 40 }, phone: Condition::Untouched });
    assert!(b.asked.borrow().is_empty());

    // Asked once, although the phone goes away while the person looks.
    let b = quiet(true, 85);
    b.phones.borrow_mut()[0].troubles.push(Trouble { at: Point::Command("flashing unlock", 1), what: What::CableOut });
    installs(&r, &b);
    assert_eq!(*b.asked.borrow(), ["battery", "erase"]);
}

#[test]
fn the_helper_refuses_before_the_erase() {
    let r = release();
    let cases: Vec<(&str, Box<dyn Fn(&mut Phone)>, Problem)> = vec![
        ("battery under 40 %", Box::new(|p| p.battery = 39), Problem::BatteryLow { needs: 40 }),
        ("another build of the same Android", Box::new(|p| p.make.android = "17 CP3A.261005.005".into()), Problem::AndroidVersion { has: String::new() }),
        ("wrong Android", Box::new(|p| p.make.android = "16 BP4A".into()), Problem::AndroidVersion { has: String::new() }),
        ("no Android", Box::new(|p| p.make.android = String::new()), Problem::AndroidVersion { has: String::new() }),
        ("no firmware on the phone", Box::new(|p| p.has_firmware = false), Problem::HelperSaysNo { code: String::new(), text: String::new() }),
        ("helper for another target", Box::new(|p| p.make.target = "sdcard"), Problem::RecipeUnsafe(String::new())),
        ("helper doesn't start", Box::new(|p| p.helper_works = false), Problem::HelperDoesntStart),
    ];
    for (name, change, problem) in cases {
        println!("-- {name}");
        let mut p = pixel().unlocked();
        p.parts.insert("sdcard".into(), vec![0; 10]);
        change(&mut p);
        ends(&r, &Bench::new(&r, p), Expect { problem, phone: Condition::Untouched });
    }
    // On a phone that had to be unlocked first, that much has happened.
    let mut p = pixel();
    p.make.android = "16 BP4A".into();
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::AndroidVersion { has: String::new() }, phone: Condition::Unlocked });
}

#[test]
fn what_the_person_does() {
    let r = release();
    let mut b = Bench::new(&r, pixel());
    b.agrees = false;
    ends(&r, &b, Expect { problem: Problem::SaidNo, phone: Condition::Untouched });
    assert_eq!(*b.asked.borrow(), ["erase"]);

    let mut b = Bench::new(&r, pixel());
    b.unlocks = Some(false);
    ends(&r, &b, Expect { problem: Problem::UnlockRefused, phone: Condition::Untouched });

    let mut b = Bench::new(&r, pixel());
    b.unlocks = None;
    ends(&r, &b, Expect { problem: Problem::UnlockRefused, phone: Condition::Untouched });

    for style in [UnlockStyle::AskThenOkay, UnlockStyle::OkayThenAsk] {
        let mut p = pixel();
        p.unlock_style = style;
        installs(&r, &Bench::new(&r, p));
    }

    let mut b = Bench::new(&r, pixel());
    b.plugs_back = false;
    b.phones.borrow_mut()[0].troubles.push(Trouble { at: Point::Data(150_000), what: What::CableOut });
    ends(&r, &b, Expect { problem: Problem::PhoneGone, phone: Condition::Unfinished });
}

#[test]
fn stop_is_free_until_the_erase() {
    let r = release();
    use Step::*;
    for (step, phone) in [
        (Catalogue, Condition::Untouched),
        (CheckPhone, Condition::Untouched),
        (GetReady, Condition::Untouched),
        (AskErase, Condition::Untouched),
        (StartHelper, Condition::Untouched),
        (PhoneRestarts, Condition::Untouched),
        (CheckAndroid, Condition::Untouched),
        (Copy, Condition::Unfinished),
        (WriteStart, Condition::Unfinished),
        (FirstStart, Condition::Unfinished),
    ] {
        println!("-- stop at {step:?}");
        let mut b = Bench::new(&r, pixel().unlocked());
        b.stops_at = Some(step);
        ends(&r, &b, Expect { problem: Problem::Stopped, phone });
    }
    // While the phone asks and nobody has answered yet.
    let mut b = Bench::new(&r, pixel());
    b.unlocks = None;
    b.stops_at = Some(Unlock);
    ends(&r, &b, Expect { problem: Problem::Stopped, phone: Condition::Untouched });
}

#[test]
fn two_phones() {
    let r = release();
    let b = Bench::new(&r, pixel());
    b.phones.borrow_mut().push(Phone::new(Make::pixel_9(), "PRETEND0009"));
    ends(&r, &b, Expect { problem: Problem::TwoPhones, phone: Condition::Untouched });
    assert!(b.phones.borrow().iter().all(|p| p.commands.is_empty()), "neither was spoken to");

    // One more appears later. Nothing is written until it's gone again.
    for step in [Step::GetReady, Step::AskErase, Step::StartHelper, Step::CheckAndroid] {
        let mut b = Bench::new(&r, pixel().unlocked());
        b.obeys = false;
        *b.second_phone_at.borrow_mut() = Some((step, Phone::new(Make::pixel_9(), "PRETEND0009").unlocked()));
        ends(&r, &b, Expect { problem: Problem::TwoPhones, phone: Condition::Untouched });
    }
    let b = Bench::new(&r, pixel().unlocked());
    *b.second_phone_at.borrow_mut() = Some((Step::WriteStart, Phone::new(Make::pixel_9(), "PRETEND0009").unlocked()));
    installs(&r, &b);
    assert!(b.steps().contains(&Step::OnePhoneOnly));
}

#[test]
fn another_phone_after_the_break_is_left_alone() {
    let r = release();
    let mut p = pixel().unlocked();
    p.troubles.push(Trouble { at: Point::Data(150_000), what: What::CableOut });
    let mut b = Bench::new(&r, p);
    b.plugs_back = false;
    *b.second_phone_at.borrow_mut() = Some((Step::PlugBackIn, Phone::new(Make::pixel_9(), "PRETEND0009").unlocked()));
    let Outcome::Ended { problem: Problem::OtherPhone, phone_is: PhoneIs::Unfinished, .. } = b.run(r.options()) else { panic!() };
    assert!(b.steps().contains(&Step::OtherPhone));
    assert!(b.phones.borrow()[1].commands.is_empty(), "not even spoken to");
}

#[test]
fn interruptions_go_on_where_they_were() {
    let r = release();
    for what in [What::CableOut, What::PowerLost, What::Restarts, What::Silent] {
        for at in [
            Point::Command("flashing unlock", 1),
            Point::Command("boot", 1),
            Point::Command("oem luma-check", 1),
            Point::Command("oem luma-begin", 1),
            Point::Data(150_000),
            Point::Command("oem luma-write", 3),
            Point::Command("oem luma-boot ", 1),
            Point::Command("oem luma-finish", 1),
            Point::Command("reboot-bootloader", 1),
            Point::Command("boot", 2),
            Point::Command("getvar:luma-first-start", 2),
            Point::Command("getvar:luma-first-start", 4),
        ] {
            println!("-- {what:?} at {at:?}");
            let mut p = pixel();
            p.troubles.push(Trouble { at: at.clone(), what: what.clone() });
            let b = Bench::new(&r, p);
            if what == What::Silent && at == Point::Command("flashing unlock", 1) {
                // Silence looks like a person who doesn't answer.
                ends(&r, &b, Expect { problem: Problem::UnlockRefused, phone: Condition::Untouched });
                continue;
            }
            let p = installs(&r, &b);
            assert!(p.troubles.is_empty(), "the fault never happened");
        }
    }
}

#[test]
fn power_lost_after_half_of_the_image() {
    let r = release();
    let mut p = pixel().unlocked();
    p.troubles.push(Trouble { at: Point::Command("oem luma-write", 4), what: What::PowerLost });
    let b = Bench::new(&r, p);
    let p = installs(&r, &b);
    let offsets: Vec<&str> = p.commands.iter().filter_map(|c| c.strip_prefix("oem luma-write ")).map(|c| c.split(' ').next().unwrap()).collect();
    // The torn piece comes again; the first three don't.
    let all = ["0", "262144", "524288", "786432", "786432", "1048576"];
    assert_eq!(offsets, all);
    assert_eq!(*b.asked.borrow(), ["erase"], "asked once");
}

#[test]
fn damaged_on_the_cable() {
    let r = release();
    let mut p = pixel().unlocked();
    p.troubles.push(Trouble { at: Point::Data(100_000), what: What::DamagedData });
    p.troubles.push(Trouble { at: Point::Command("oem luma-boot ", 1), what: What::DamagedData });
    installs(&r, &Bench::new(&r, p));

    // A cable that damages every piece ends it.
    let mut p = pixel().unlocked();
    for n in 0..40 {
        p.troubles.push(Trouble { at: Point::Command("oem luma-write", n), what: What::DamagedData });
    }
    p.troubles.push(Trouble { at: Point::Command("oem luma-begin", 1), what: What::DamagedData });
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::PhoneMakesNoSense(String::new()), phone: Condition::Unfinished });
}

#[test]
fn short_and_strange_answers() {
    let r = release();
    for what in [What::ShortAnswer(0), What::ShortAnswer(2), What::ShortAnswer(7), What::Garbage] {
        for at in ["getvar:product", "getvar:unlocked", "download", "oem luma-begin", "oem luma-write", "getvar:luma-state"] {
            println!("-- {what:?} at {at}");
            let mut p = pixel().unlocked();
            p.troubles.push(Trouble { at: Point::Command(at, 1), what: what.clone() });
            // A cut-off product name is another product: that must end it, untouched.
            let b = Bench::new(&r, p);
            if at == "getvar:product" && what == What::ShortAnswer(7) {
                ends(&r, &b, Expect { problem: Problem::UnknownPhone(String::new()), phone: Condition::Untouched });
            } else {
                installs(&r, &b);
            }
        }
    }
    let mut p = pixel();
    for n in 1..60 {
        p.troubles.push(Trouble { at: Point::Event(n * 2), what: What::Garbage });
    }
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::PhoneMakesNoSense(String::new()), phone: Condition::Untouched });
}

#[test]
fn a_phone_that_hangs() {
    let r = release();
    for (at, phone) in [("getvar:unlocked", Condition::Untouched), ("oem luma-check", Condition::Untouched), ("oem luma-write", Condition::Unfinished)] {
        let mut p = pixel().unlocked();
        p.troubles.push(Trouble { at: Point::Command(at, 1), what: What::Hangs });
        ends(&r, &Bench::new(&r, p), Expect { problem: Problem::PhoneSilent, phone });
    }
}

#[test]
fn storage_that_fails_or_lies() {
    let r = release();
    let mut p = pixel().unlocked();
    p.storage_broken = true;
    let b = Bench::new(&r, p);
    let Outcome::Ended { problem: Problem::WriteFailed(_), phone_is: PhoneIs::Unfinished, .. } = b.run(r.options()) else { panic!() };

    let mut p = pixel().unlocked();
    p.storage_lies = u32::MAX;
    let b = Bench::new(&r, p);
    ends(&r, &b, Expect { problem: Problem::ImageDiffers, phone: Condition::Unfinished });

    // Once wrong, then right: only from the wrong piece on, and nobody is asked.
    let mut p = pixel().unlocked();
    p.storage_lies = 1;
    let b = Bench::new(&r, p);
    installs(&r, &b);
    assert_eq!(*b.asked.borrow(), ["erase"]);
}

#[test]
fn luma_starts_for_the_first_time() {
    let r = release();
    // One usable slot.
    let mut p = pixel().unlocked();
    p.make.one_slot = true;
    installs(&r, &Bench::new(&r, p));

    // Power goes away before Luma can start on its own: Android shows up, the
    // person opens the Fastboot screen, Luma is started again.
    let mut p = pixel().unlocked();
    p.troubles.push(Trouble { at: Point::Command("getvar:luma-first-start", 2), what: What::Restarts });
    let b = Bench::new(&r, p);
    let p = installs(&r, &b);
    assert_eq!(p.commands.iter().filter(|c| *c == "boot").count(), 3, "helper, Luma, Luma");
    assert_eq!(p.commands.iter().filter(|c| c.starts_with("oem luma-finish")).count(), 1);

    let mut p = pixel().unlocked();
    p.slots_broken = true;
    let b = Bench::new(&r, p);
    ends(&r, &b, Expect { problem: Problem::FirstStartFailed(String::new()), phone: Condition::Unfinished });

    // The page was closed in between: it only watches, and asks nothing.
    let mut b = Bench::new(&r, pixel().unlocked());
    b.stops_at = Some(Step::FirstStart);
    let Outcome::Ended { problem: Problem::Stopped, .. } = b.run(r.options()) else { panic!() };
    b.stops_at = None;
    b.stop.set(false);
    b.asked.borrow_mut().clear();
    let Outcome::Installed { .. } = b.run(r.options()) else { panic!("{:?}", b.log.borrow()) };
    assert!(b.asked.borrow().is_empty());
}

#[test]
fn a_changed_server() {
    let r = release();
    // One changed byte in each file, for good.
    for (name, problem, phone) in [
        ("catalog.json", Problem::CatalogueNotSigned(String::new()), Condition::Untouched),
        ("luma-aarch64.chunks.json", Problem::FileWrong(String::new()), Condition::Untouched),
        ("boot-google-tokay.chunks.json", Problem::FileWrong(String::new()), Condition::Untouched),
        ("luma-helper-google-tokay.bin", Problem::FileWrong(String::new()), Condition::Untouched),
        ("luma-boot-google-tokay.bin", Problem::FileWrong(String::new()), Condition::Untouched),
        ("luma-aarch64.img.zst", Problem::FileWrong(String::new()), Condition::Untouched),
        ("boot-google-tokay.img.zst", Problem::FileWrong(String::new()), Condition::Unfinished),
    ] {
        println!("-- {name}");
        let mut b = Bench::new(&r, pixel().unlocked());
        b.always = Some((name.into(), NetTrouble::Damaged));
        ends(&r, &b, Expect { problem, phone });
    }
    // An altered piece in the middle, once: fetched again.
    let b = Bench::new(&r, pixel().unlocked());
    b.net.borrow_mut().extend(std::iter::repeat_n(NetTrouble::Fine, 11));
    b.net.borrow_mut().push_back(NetTrouble::Damaged);
    installs(&r, &b);

    // Signed by somebody else, or as something else.
    let other = release();
    let mut b = Bench::new(&r, pixel());
    b.files = other.files.clone();
    ends(&r, &b, Expect { problem: Problem::CatalogueNotSigned(String::new()), phone: Condition::Untouched });
    let mut b = Bench::new(&r, pixel());
    b.files.insert("catalog.json".into(), r.files["luma-aarch64.chunks.json"].clone());
    b.files.insert("catalog.json.minisig".into(), r.files["luma-aarch64.chunks.json.minisig"].clone());
    ends(&r, &b, Expect { problem: Problem::CatalogueNotSigned(String::new()), phone: Condition::Untouched });
    // Another list in place of the image's: right signature, wrong thing.
    let mut b = Bench::new(&r, pixel());
    for s in ["", ".minisig"] {
        b.files.insert(format!("luma-aarch64.chunks.json{s}"), r.files[&format!("boot-google-tokay.chunks.json{s}")].clone());
    }
    ends(&r, &b, Expect { problem: Problem::FileWrong(String::new()), phone: Condition::Untouched });

    // An older image than the catalogue speaks of, with a right signature.
    let newer = Release::new(IMAGE, PIECE, |r| r.image.min_build = Some("20261226.10".into()));
    ends(&newer, &Bench::new(&newer, pixel()), Expect { problem: Problem::FileWrong(String::new()), phone: Condition::Untouched });

    // An old catalogue with a right signature.
    let b = Bench::new(&r, pixel());
    let mut o = r.options();
    o.newest_catalogue = Some("2026-12-27T00:00:00Z".into());
    let Outcome::Ended { problem: Problem::CatalogueOld, phone_is: PhoneIs::Untouched, .. } = b.run(o) else { panic!() };
    // The same on a computer that never saw a newer one.
    let old = Release::with(IMAGE, PIECE, "available", "2026-12-25T23:59:59Z", |_| ());
    ends(&old, &Bench::new(&old, pixel()), Expect { problem: Problem::CatalogueOld, phone: Condition::Untouched });
}

#[test]
fn the_network_goes_away() {
    let r = release();
    // Off for a while in the middle of the image: waits, then goes on.
    for before in 0..14 {
        let b = Bench::new(&r, pixel().unlocked());
        b.net.borrow_mut().extend(std::iter::repeat_n(NetTrouble::Fine, before));
        b.net.borrow_mut().extend(std::iter::repeat_n(NetTrouble::Down, 4));
        installs(&r, &b);
        assert!(b.steps().contains(&Step::WaitForNetwork));
    }
    let mut b = Bench::new(&r, pixel());
    b.always = Some((BASE.into(), NetTrouble::Down));
    ends(&r, &b, Expect { problem: Problem::NoNetwork(String::new()), phone: Condition::Untouched });
    let mut b = Bench::new(&r, pixel());
    b.always = Some(("luma-boot".into(), NetTrouble::NotFound));
    ends(&r, &b, Expect { problem: Problem::NoNetwork(String::new()), phone: Condition::Untouched });
}

fn write(r: &mut luma_phone_install::recipe::Recipe, partition: &str) {
    r.write.push(luma_phone_install::recipe::Write { partition: partition.into(), file: "boot".into() });
}

#[test]
fn a_recipe_cannot_widen_the_list() {
    use luma_phone_install::recipe::Recipe;
    let changes: Vec<(&str, fn(&mut Recipe))> = vec![
        ("modem", |r| write(r, "modem_a")),
        ("efs", |r| write(r, "efs")),
        ("a boot slot", |r| write(r, "boot_a")),
        ("userdata by the computer", |r| write(r, "userdata")),
        ("vbmeta", |r| write(r, "vbmeta_a")),
        ("bootloader", |r| write(r, "bootloader")),
        ("a plain restart", |r| {
            r.first_start = luma_phone_install::family::FirstStart::Restart;
            r.first_start_file = None
        }),
        ("no boot image for the slots", |r| r.boot = None),
        ("target", |r| r.target = Target::Sdcard),
        ("slot b", |r| r.activate = Some(Slot::B)),
        ("critical unlock", |r| r.unlock.push(luma_phone_install::family::Unlock::Critical)),
        ("another family", |r| r.family = "fairphone-6".into()),
        ("start from a partition", |r| {
            r.helper.start = luma_phone_install::family::HelperStart::Partition;
            r.helper.partition = Some("init_boot_a".into())
        }),
        ("plain http", |r| r.files.get_mut("boot").unwrap().url = "http://test.invalid/x".into()),
        ("no digest", |r| r.files.get_mut("boot").unwrap().sha256 = "00".into()),
        ("missing file", |r| r.first_start_file = Some("nothing".into())),
        ("no Android version", |r| r.needs.releases.clear()),
        ("a range without an end", |r| r.needs.later.as_mut().expect("later").radio.until = 0),
        ("a range of everything", |r| r.needs.later.as_mut().expect("later").bootloader.starts = String::new()),
        ("a version without its radio", |r| r.needs.releases[0].radio = None),
    ];
    for (name, change) in changes {
        println!("-- {name}");
        let r = Release::new(IMAGE, PIECE, |r| if r.product == "tokay" { change(r) });
        let b = Bench::new(&r, pixel().unlocked());
        ends(&r, &b, Expect { problem: Problem::RecipeUnsafe(String::new()), phone: Condition::Untouched });
    }
    // The phones the computer does write to: one name more is one too many.
    for (product, make, name) in [("FP6", Make::fairphone_6 as fn() -> Make, "modemst1"), ("titan2elite", Make::titan_2_elite, "boot_b"), ("titan2elite", Make::titan_2_elite, "boot_a nvram")] {
        let r = Release::new(IMAGE, PIECE, |r| if r.product == product { write(r, name) });
        let b = Bench::new(&r, Phone::new(make(), "PRETEND0003").unlocked());
        ends(&r, &b, Expect { problem: Problem::RecipeUnsafe(String::new()), phone: Condition::Untouched });
    }
    // The Fairphone's recipe can't forget the modem settings or restart plainly.
    for change in [
        (|r| r.save.retain(|s| s != "modemst2")) as fn(&mut Recipe),
        |r| {
            r.first_start = luma_phone_install::family::FirstStart::Restart;
            r.first_start_file = None
        },
    ] {
        let r = Release::new(IMAGE, PIECE, |r| if r.product == "FP6" { change(r) });
        let b = Bench::new(&r, Phone::new(Make::fairphone_6(), "PRETEND0003").unlocked());
        let Outcome::Ended { problem: Problem::RecipeUnsafe(_), phone_is: PhoneIs::Untouched, .. } = b.run(r.options()) else { panic!() };
    }
    // A battery limit below the floor is raised, and a newer version refused.
    let r = Release::new(IMAGE, PIECE, |r| r.needs.battery = 5);
    let mut p = pixel().unlocked();
    p.battery = 30;
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::BatteryLow { needs: 40 }, phone: Condition::Untouched });
    let r = Release::new(IMAGE, PIECE, |r| r.version = 2);
    ends(&r, &Bench::new(&r, pixel()), Expect { problem: Problem::InstallerTooOld(String::new()), phone: Condition::Untouched });
}

#[test]
fn titan_keeps_android_when_it_runs_from_the_other_slot() {
    let r = release();
    let mut p = Phone::new(Make::titan_2_elite(), "PRETEND0002").unlocked();
    p.slot = 'a';
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::WrongSlot, phone: Condition::Untouched });
    let mut p = Phone::new(Make::titan_2_elite(), "PRETEND0002");
    p.parts.insert("sdcard".into(), vec![0; 1000]);
    ends(&r, &Bench::new(&r, p), Expect { problem: Problem::HelperSaysNo { code: String::new(), text: String::new() }, phone: Condition::Unfinished });
}

/// An answer that comes late is read as the answer to the next question. The
/// serial number is the first one asked for, so it could land anywhere.
#[test]
fn the_serial_number_is_never_shown() {
    let r = release();
    for wrong in 0..4 {
        let mut p = pixel().unlocked();
        match wrong {
            0 => p.make.product = "PRETEND0001",
            1 => p.make.bootloader = "PRETEND0001",
            2 => p.make.android = "17 PRETEND0001".into(),
            _ => p.objects = Some("other: PRETEND0001 isn't right"),
        }
        let b = Bench::new(&r, p);
        let out = b.run(r.options());
        let said = format!("{out:?} {:?} {:?}", b.log.borrow(), b.shown.borrow());
        assert!(matches!(out, Outcome::Ended { .. }) && !said.contains("PRETEND0001"), "{said}");
    }
}

#[test]
fn a_phone_that_already_has_luma() {
    let r = release();
    let first = installs(&r, &Bench::new(&r, pixel()));
    let again = |keep: bool| {
        let mut p = fresh_copy(&first);
        p.adopt_disk(&first);
        p.mode = Mode::Bootloader;
        let mut b = Bench::new(&r, p);
        b.again = !keep;
        let p = installs(&r, &b);
        assert_eq!(*b.asked.borrow(), ["again"]);
        p.commands.iter().filter(|c| c.starts_with("oem luma-write")).count()
    };
    assert_eq!(again(true), 0, "nothing is copied");
    assert_eq!(again(false), IMAGE.div_ceil(PIECE as usize));
}

#[test]
fn a_second_window_is_noticed() {
    let r = release();
    let mut b = Bench::new(&r, pixel().unlocked());
    b.stops_at = Some(Step::Copy);
    let Outcome::Ended { problem: Problem::Stopped, .. } = b.run(r.options()) else { panic!() };
    // Same phone, still in the helper, another session.
    b.stops_at = None;
    b.stop.set(false);
    let mut o = r.options();
    o.session = "ffffffffffffffff".into();
    let Outcome::Ended { problem: Problem::OtherSession, .. } = b.run(o) else { panic!() };
    // The same session goes on.
    let done = b.phones.borrow()[0].commands.len();
    let Outcome::Installed { .. } = b.run(r.options()) else { panic!("{:?}", b.log.borrow()) };
    let boots = b.phones.borrow()[0].commands[done..].iter().filter(|c| *c == "boot").count();
    assert_eq!(boots, 1, "Luma, and no new helper");
}

#[test]
fn progress_is_honest() {
    let r = release();
    let mut b = Bench::new(&r, pixel().unlocked());
    b.part = 1000;
    let out = b.run(r.options());
    assert!(matches!(out, Outcome::Installed { .. }));
    for step in [Step::Copy, Step::Compare] {
        let p: Vec<_> = b.shown.borrow().iter().filter(|s| s.step == step).filter_map(|s| s.progress).collect();
        assert!(p.windows(2).all(|w| w[0].done <= w[1].done && w[0].total == w[1].total), "{step:?} {p:?}");
        assert_eq!(p.last().unwrap().done / 4, p.last().unwrap().total / 4);
        assert_eq!(p[0].seconds_left, None);
    }
}

#[test]
fn every_sentence_is_a_sentence() {
    let r = release();
    let b = Bench::new(&r, pixel());
    installs(&r, &b);
    for s in b.shown.borrow().iter() {
        for t in [Some(&s.now), s.on_phone.as_ref()].into_iter().flatten() {
            assert!(t.ends_with('.') && !t.contains('!') && !t.contains("fastboot "), "{t}");
        }
        assert!(!s.title.ends_with('.'));
    }
}
