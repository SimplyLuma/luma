// SPDX-License-Identifier: Apache-2.0
//! Every kind of trouble at every single moment something crosses the cable,
//! on every phone. Afterwards:
//!
//! - nothing outside the write list was sent or changed;
//! - the phone is as it was, or in a state the installer doesn't understate;
//! - running the installer again finishes the job.

use luma_phone_install::words::{Outcome, PhoneIs};
use luma_phone_publish::sha256;
use luma_pretend_phone::bench::{Bench, Condition, Release, check_commands, condition, limits};
use luma_pretend_phone::{Make, Mode, Phone, Point, Trouble, What};
use std::collections::BTreeMap;

struct Case {
    name: &'static str,
    make: fn() -> Make,
    locked: bool,
    /// Fairphone: a restart by itself before Luma's first start erases its
    /// modem settings whatever a computer does. No installer can test that away.
    may_restart: bool,
}

const CASES: &[Case] = &[
    Case { name: "pixel 9, locked", make: Make::pixel_9, locked: true, may_restart: true },
    Case { name: "pixel 9, unlocked", make: Make::pixel_9, locked: false, may_restart: true },
    Case { name: "titan 2 elite", make: Make::titan_2_elite, locked: true, may_restart: true },
    Case { name: "fairphone 6", make: Make::fairphone_6, locked: true, may_restart: false },
];

fn phone(c: &Case) -> Phone {
    let mut p = Phone::new((c.make)(), "PRETEND0001");
    // The locked Pixel keeps quiet, so that the question is part of it.
    p.make.tells_battery &= !c.locked;
    if c.locked { p } else { p.unlocked() }
}

fn whats(c: &Case) -> Vec<What> {
    let mut w = vec![
        What::CableOut,
        What::PowerLost,
        What::Silent,
        What::Hangs,
        What::ShortAnswer(3),
        What::ShortAnswer(6),
        What::Garbage,
        What::DamagedData,
        What::Fails("pretend"),
    ];
    if c.may_restart {
        w.push(What::Restarts);
    }
    w
}

/// One disturbed run and an undisturbed one after it.
fn check(c: &Case, r: &Release, troubles: Vec<Trouble>, tally: &mut BTreeMap<String, u32>) {
    let what = format!("{}: {troubles:?}", c.name);
    let before = phone(c);
    let mut p = phone(c);
    p.troubles = troubles;
    let mut b = Bench::new(r, p);
    let out = b.run(r.options());
    if let (Outcome::Ended { todo, .. }, true) = (&out, b.phones.borrow()[0].asking) {
        assert!(todo.starts_with("If the phone still asks, choose not to"), "{what}: {todo}");
        b.unlocks = Some(false);
    }
    b.pass_time(120);
    let mut p = b.phones.borrow_mut().remove(0);
    let (writable, plain_restart) = limits(&p);
    let is = condition(&before, &p, writable);
    check_commands(&p, writable, plain_restart);
    let key = match &out {
        Outcome::Installed { .. } => {
            assert_eq!(p.installed(), Some(sha256(&r.image)), "{what}");
            assert_eq!(is, Condition::Installed, "{what}");
            "installed".to_string()
        }
        Outcome::Ended { problem, phone_is, .. } => {
            let claim = match phone_is {
                PhoneIs::Untouched => Condition::Untouched,
                PhoneIs::Unlocked => Condition::Unlocked,
                PhoneIs::Unfinished => Condition::Installed, // or anything before it
            };
            assert!(claim >= is, "{what}: says {phone_is:?}, is {is:?}, {problem:?}\n{:#?}", b.log.borrow());
            format!("ended, {is:?}")
        }
    };
    *tally.entry(key).or_default() += 1;

    // Again: whatever happened, a second try gets there.
    p.behave();
    p.plug_in();
    if p.mode == Mode::Luma {
        p.open_fastboot();
    } else if matches!(p.mode, Mode::Bootloader | Mode::Helper) {
        // "Restart the phone and start again."
        p.open_fastboot();
    }
    let sent = p.commands.len();
    b = Bench::new(r, p);
    b.begin_at(1_000_000_000);
    let out = b.run(r.options());
    assert!(matches!(out, Outcome::Installed { .. }), "{what}, second run: {out:#?}\n{:#?}", b.log.borrow());
    b.pass_time(120);
    let p = b.phones.borrow_mut().remove(0);
    assert_eq!(p.mode, Mode::Luma, "{what}");
    assert_eq!(p.installed(), Some(sha256(&r.image)), "{what}");
    assert_eq!(condition(&before, &p, writable), Condition::Installed, "{what}");
    check_commands(&p, writable, plain_restart);
    assert!(p.commands.len() > sent);
}

fn events(c: &Case, r: &Release) -> u64 {
    let b = Bench::new(r, phone(c));
    assert!(matches!(b.run(r.options()), Outcome::Installed { .. }));
    b.phones.borrow()[0].events
}

fn sweep(c: &Case) {
    let r = Release::new(600_000, 128 << 10, |_| ());
    let n = events(c, &r);
    let mut tally = BTreeMap::new();
    for what in whats(c) {
        for k in 1..=n {
            check(c, &r, vec![Trouble { at: Point::Event(k), what: what.clone() }], &mut tally);
        }
    }
    println!("{}: {n} moments x {} troubles: {tally:?}", c.name, whats(c).len());
}

#[test]
fn pixel_9_locked() {
    sweep(&CASES[0]);
}
#[test]
fn pixel_9_unlocked() {
    sweep(&CASES[1]);
}
#[test]
fn titan_2_elite() {
    sweep(&CASES[2]);
}
#[test]
fn fairphone_6() {
    sweep(&CASES[3]);
}

/// Several troubles in one run, at moments and of kinds drawn from a fixed seed.
#[test]
fn one_thing_after_another() {
    let r = Release::new(600_000, 128 << 10, |_| ());
    let mut x = 0x2026_1226u32;
    let mut next = |n: u64| {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        x as u64 % n
    };
    for c in CASES {
        let n = events(c, &r);
        let kinds = whats(c);
        let mut tally = BTreeMap::new();
        for _ in 0..600 {
            let troubles = (0..2 + next(4)).map(|_| Trouble { at: Point::Event(1 + next(n)), what: kinds[next(kinds.len() as u64) as usize].clone() }).collect();
            check(c, &r, troubles, &mut tally);
        }
        println!("{}: 600 runs with 2 to 5 troubles: {tally:?}", c.name);
    }
}
