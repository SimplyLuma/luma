// SPDX-License-Identifier: Apache-2.0
//! Every state a person can see, by name, as the engine really shows it: each
//! one is recorded from an installation on the pretend phone. A state that is
//! added to the engine and not here doesn't compile, or fails the test.

use crate::bench::{Bench, NetTrouble, Release, Shot};
use crate::{Make, Phone, Point, Trouble, UnlockStyle, What};
use luma_phone_install::engine::Options;
use luma_phone_install::words::{Outcome, PhoneIs, Problem, Progress, Status, Step, time_left};
use serde_json::{Value, json};
use std::time::Duration;

/// Sizes of a real installation. The pretend one is small and slow, so that
/// its times are right; its sizes are shown larger by these factors.
const COPY: u64 = 3_400_000_000;
const COMPARE: u64 = 9_400_000_000;

pub struct Entry {
    pub name: String,
    pub group: &'static str,
    pub when: &'static str,
    pub phone: &'static str,
    /// The same state at different moments: (label, what the page gets).
    pub frames: Vec<(String, Value)>,
}

pub struct All {
    pub states: Vec<Entry>,
    /// A whole installation of a locked Pixel 9: (milliseconds, what the page gets).
    pub run: Vec<(u64, Value)>,
}

fn step(s: Step) -> (usize, &'static str) {
    match s {
        Step::Catalogue => (0, "Right after Start."),
        Step::Connect => (1, "No phone on its Fastboot screen yet. In a browser this is where the button that lets the page use the phone belongs."),
        Step::CheckPhone => (2, "A phone is there. A second or two."),
        Step::AskBattery => (3, "Behind the question `battery`."),
        Step::GetReady => (4, "Downloads about 200 MB and checks it, before anything changes."),
        Step::AskErase => (5, "Behind the questions `erase` and `again`."),
        Step::Unlock => (6, "The phone shows its own question. Up to two minutes."),
        Step::StartHelper => (7, "A few seconds."),
        Step::PhoneRestarts => (8, "The phone leaves and comes back by itself. Under a minute."),
        Step::CheckAndroid => (9, "The helper looks at the phone from inside. A few seconds."),
        Step::Erase => (10, "The first moment that can't be undone. A few seconds."),
        Step::Copy => (11, "The long part: depends on the internet connection. Time left appears once it can be known."),
        Step::CopyKit => (12, "Only phones with their own package; not the Pixel 9."),
        Step::Compare => (13, "One to three minutes, with progress."),
        Step::WriteStart => (14, "Seconds, twice."),
        Step::StartLuma => (15, "The phone starts Luma. Up to five minutes."),
        Step::FirstStart => (16, "Luma runs and finishes by itself, with one more restart. Only the Pixel 9."),
        Step::PlugBackIn => (17, "The phone went away without being told to. Goes on by itself when it's back."),
        Step::OnePhoneOnly => (18, "A second phone was plugged in during the installation."),
        Step::OtherPhone => (19, "Another phone was plugged in instead."),
        Step::WaitForNetwork => (20, "The internet is gone. Goes on by itself."),
    }
}
const STEPS: usize = 21;

fn problem(p: &Problem) -> (usize, &'static str) {
    match p {
        Problem::Stopped => (0, "The person pressed Stop."),
        Problem::SaidNo => (1, "The answer to `erase` was Cancel."),
        Problem::CatalogueNotSigned(_) => (2, "The signature is wrong. Practically never, unless someone tampers with the network."),
        Problem::CatalogueOld => (3, "Somebody serves an old list."),
        Problem::NoNetwork(_) => (4, "No internet for 15 minutes, or a file is missing on the server."),
        Problem::FileWrong(_) => (5, "A download arrived three times with the wrong content."),
        Problem::TwoPhones => (6, "Two phones at the beginning."),
        Problem::OtherPhone => (7, "Another phone stayed connected for half an hour."),
        Problem::UnknownPhone(_) => (8, "A phone Luma doesn't support."),
        Problem::NotYet(_) => (9, "Supported soon."),
        Problem::InstallerTooOld(_) => (10, "The page or Imager is out of date."),
        Problem::RecipeUnsafe(_) => (11, "A mistake of ours."),
        Problem::UsbDenied(_) => (12, "Another program has the phone, or a driver is missing."),
        Problem::AndroidFastboot => (13, "The phone is on the wrong one of two similar screens."),
        Problem::BatteryLow { .. } => (14, "Too little battery."),
        Problem::BootloaderVersion { .. } => (15, "Known before the unlock: this Android isn't one Luma knows."),
        Problem::AndroidVersion { .. } => (16, "Found by the helper: the bootloader fits, but Android is another build."),
        Problem::WrongSlot => (17, "Titan 2 Elite and Fairphone 6 only."),
        Problem::TooSmall(_) => (18, "A phone that isn't laid out as we know it."),
        Problem::CantUnlock => (19, "OEM unlocking is off, or a carrier forbids it."),
        Problem::UnlockRefused => (20, "Nobody confirmed on the phone, or it said no."),
        Problem::HelperDoesntStart => (21, "Three tries failed."),
        Problem::HelperTooNew(_) => (22, "The page and the helper don't belong together."),
        Problem::OtherSession => (23, "A second window or computer."),
        Problem::HelperSaysNo { .. } => (24, "The helper found something else; one text for each reason."),
        Problem::NotSaved(_) => (25, "Fairphone 6 only."),
        Problem::WriteFailed(_) => (26, "Storage fails."),
        Problem::ImageDiffers => (27, "Compared wrong three times."),
        Problem::PhoneSilent => (28, "The phone hangs."),
        Problem::PhoneMakesNoSense(_) => (29, "Usually a bad cable."),
        Problem::PhoneGone => (30, "Away for half an hour."),
        Problem::FirstStartFailed(_) => (31, "Luma runs, but couldn't make itself start on its own."),
        Problem::LumaDoesntReport => (32, "Luma was started six times and never showed up."),
    }
}
const PROBLEMS: usize = 33;

/// The stable name, as the page gets it.
fn key(v: &Value) -> String {
    let (step, problem) = (v["status"]["step"].as_str(), v["outcome"]["problem"].as_str());
    step.or(problem).or(v["question"]["key"].as_str()).unwrap_or("installed").to_string()
}

fn larger(p: Progress, total: u64) -> Progress {
    Progress { done: (p.done as u128 * total as u128 / p.total.max(1) as u128) as u64, total, ..p }
}

fn status(s: &Status) -> Value {
    let mut s = s.clone();
    s.progress = s.progress.map(|p| match s.step {
        Step::Copy => larger(p, COPY),
        Step::CopyKit => larger(p, 105_000_000),
        Step::WriteStart => larger(p, 64_000_000),
        Step::Compare => larger(p, COMPARE),
        _ => p,
    });
    json!({ "status": s })
}

fn shot(s: &Shot) -> Value {
    match s {
        Shot::Status(s) => status(s),
        Shot::Question(q) => json!({ "question": q }),
    }
}

fn pixel() -> Phone {
    Phone::new(Make::pixel_9(), "PRETEND0001")
}

fn trouble(at: Point, what: What) -> Phone {
    let mut p = pixel().unlocked();
    p.troubles.push(Trouble { at, what });
    p
}

fn first_word_of(p: &Phone) -> &'static str {
    match p.make.product {
        "titan2elite" => "Titan 2 Elite",
        "FP6" => "Fairphone 6",
        _ => "Pixel 9",
    }
}

/// Records everything. Takes a moment.
pub fn record() -> All {
    let r = Release::new(1_300_000, 16 << 10, |_| ());
    let other = |change: fn(&mut luma_phone_install::recipe::Recipe)| Release::new(200_000, 64 << 10, change);
    let mut states: Vec<Entry> = Vec::new();

    // ---- a whole installation, at the speed of a real one ----
    let mut b = {
        let mut p = pixel();
        p.make.tells_battery = false;
        Bench::new(&r, p)
    };
    b.rate = 1500;
    b.part = 1500;
    b.compare = Duration::from_secs(25);
    let out = b.run(r.options());
    let mut run: Vec<(u64, Value)> = b.tape.borrow().iter().map(|(t, s)| (*t, shot(s))).collect();
    run.dedup_by(|a, b| a.1 == b.1);
    run.push((b.now.get(), json!({ "outcome": out })));

    let mut steps: Vec<Option<Entry>> = (0..STEPS).map(|_| None).collect();
    let mut keep_steps = |b: &Bench| {
        for (_, s) in b.tape.borrow().iter() {
            let Shot::Status(s) = s else { continue };
            let (n, when) = step(s.step);
            let e = steps[n].get_or_insert_with(|| Entry { name: String::new(), group: "step", when, phone: first_word_of(&b.phones.borrow()[0]), frames: Vec::new() });
            // Only what the first scenario that shows it shows.
            if e.phone == first_word_of(&b.phones.borrow()[0]) {
                e.frames.push((String::new(), status(s)));
            }
        }
    };
    keep_steps(&b);
    for (n, p) in [trouble(Point::Command("oem luma-write", 40), What::CableOut), Phone::new(Make::titan_2_elite(), "PRETEND0002")].into_iter().enumerate() {
        let b = Bench::new(&r, p);
        if n == 0 {
            *b.second_phone_at.borrow_mut() = Some((Step::Compare, Phone::new(Make::pixel_9(), "PRETEND0009")));
            b.net.borrow_mut().extend(std::iter::repeat_n(NetTrouble::Fine, 30));
            b.net.borrow_mut().extend(std::iter::repeat_n(NetTrouble::Down, 4));
        }
        b.run(r.options());
        keep_steps(&b);
    }
    let mut b = Bench::new(&r, trouble(Point::Command("oem luma-write", 3), What::CableOut));
    b.plugs_back = false;
    *b.second_phone_at.borrow_mut() = Some((Step::PlugBackIn, Phone::new(Make::pixel_9(), "PRETEND0009")));
    let other_phone = b.run(r.options());
    keep_steps(&b);
    // A phone that isn't on its Fastboot screen yet.
    let mut p = pixel();
    p.cable = false;
    let b = Bench::new(&r, p);
    b.run(r.options());
    keep_steps(&b);
    for e in steps {
        let mut e = e.expect("a step no scenario shows");
        e.name = key(&e.frames[0].1);
        e.frames = moments(e.frames);
        states.push(e);
    }

    // ---- questions ----
    let mut ask = |name: &str, when: &'static str, frames: Vec<(&str, Phone, &Release)>| {
        let phone = first_word_of(&frames[0].1);
        let frames = frames
            .into_iter()
            .map(|(label, p, r)| {
                let b = Bench::new(r, p);
                b.run(r.options());
                let t = b.tape.borrow();
                let q = t.iter().map(|(_, s)| shot(s)).find(|v| v["question"]["key"] == name);
                (label.to_string(), q.expect("the question"))
            })
            .collect();
        states.push(Entry { name: name.into(), group: "question", when, phone, frames });
    };
    let mut quiet = pixel();
    quiet.make.tells_battery = false;
    ask("battery", "Only on a locked phone, and only where the phone itself doesn't tell. No ends in `battery_low`.", vec![("", quiet, &r)]);
    ask(
        "erase",
        "Once in every installation. Nothing has been changed until the answer is yes.",
        vec![
            ("locked phone", pixel(), &r),
            ("phone already unlocked", pixel().unlocked(), &r),
            ("Titan 2 Elite", Phone::new(Make::titan_2_elite(), "PRETEND0002"), &r),
        ],
    );
    let b = Bench::new(&r, pixel());
    b.run(r.options());
    let mut again = b.phones.borrow_mut().remove(0);
    again.behave();
    again.open_fastboot();
    let b = Bench::new(&r, again);
    b.begin_at(1_000_000_000);
    b.run(r.options());
    let q = b.tape.borrow().iter().map(|(_, s)| shot(s)).find(|v| v["question"]["key"] == "again").expect("again");
    states.push(Entry { name: "again".into(), group: "question", when: "Instead of `erase`, when the same Luma is already on the phone.", phone: "Pixel 9", frames: vec![("".into(), q)] });

    // ---- ends ----
    states.push(Entry { name: "installed".into(), group: "end", when: "Finished.", phone: "Pixel 9", frames: vec![("".into(), run.last().expect("run").1.clone())] });
    let mut ends: Vec<Entry> = Vec::new();
    let mut end = |label: &str, phone: &'static str, out: Outcome| {
        let Outcome::Ended { problem: p, .. } = &out else { panic!("{label}: installed") };
        let when = problem(p).1;
        let v = json!({ "outcome": out });
        let name = key(&v);
        match ends.iter_mut().find(|e| e.name == name) {
            Some(e) => e.frames.push((label.into(), v)),
            None => ends.push(Entry { name, group: "end", when, phone, frames: vec![(label.into(), v)] }),
        }
    };
    let go = |r: &Release, p: Phone, set: &dyn Fn(&mut Bench)| {
        let mut b = Bench::new(r, p);
        set(&mut b);
        b.run(r.options())
    };
    let nothing = |_: &mut Bench| ();
    let with = |change: &dyn Fn(&mut Phone)| {
        let mut p = pixel();
        change(&mut p);
        p
    };
    let titan = || Phone::new(Make::titan_2_elite(), "PRETEND0002");

    end("before the unlock", "Pixel 9", go(&r, pixel(), &|b| b.stops_at = Some(Step::GetReady)));
    end("after the unlock", "Pixel 9", go(&r, pixel(), &|b| b.stops_at = Some(Step::CheckAndroid)));
    end("while copying", "Pixel 9", go(&r, pixel(), &|b| b.stops_at = Some(Step::Copy)));
    end("", "Pixel 9", go(&r, pixel(), &|b| b.agrees = false));
    end("", "Pixel 9", go(&r, pixel(), &|b| b.always = Some(("catalog.json".into(), NetTrouble::Damaged))));
    let b = Bench::new(&r, pixel());
    end("", "Pixel 9", b.run(Options { newest_catalogue: Some("2027".into()), ..r.options() }));
    end("before anything changed", "Pixel 9", go(&r, pixel(), &|b| b.always = Some(("luma-boot".into(), NetTrouble::NotFound))));
    end("before anything changed", "Pixel 9", go(&r, pixel(), &|b| b.always = Some(("luma-helper".into(), NetTrouble::Damaged))));
    end("while installing", "Pixel 9", go(&r, pixel(), &|b| b.always = Some(("boot-google-tokay.img".into(), NetTrouble::Damaged))));
    end("", "Pixel 9", go(&r, pixel(), &|b| b.phones.borrow_mut().push(Phone::new(Make::pixel_9(), "PRETEND0009"))));
    end("", "Pixel 9", other_phone);
    end("", "another phone", go(&r, with(&|p| p.make.product = "komodo"), &nothing));
    let b = Bench::new(&r, titan());
    end("", "Titan 2 Elite", b.run(Options { allow: Default::default(), ..r.options() }));
    let newer = other(|r| r.version = 2);
    end("", "Pixel 9", go(&newer, pixel(), &nothing));
    let wrong = other(|r| r.target = luma_phone_install::family::Target::Sdcard);
    end("", "Pixel 9", go(&wrong, pixel(), &nothing));
    end("", "Pixel 9", go(&r, pixel(), &|b| b.usb_denied = true));
    end("", "Pixel 9", go(&r, with(&|p| p.fastbootd = true), &nothing));
    end("before the unlock", "Pixel 9", go(&r, with(&|p| p.battery = 9), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.make.bootloader = "ripcurrentpro-16.4-13291550"), &nothing));
    end("phone was already unlocked", "Pixel 9", go(&r, with(&|p| (p.make.android, p.locked) = ("17 CP3A.261005.005".into(), false)), &nothing));
    end("phone was locked", "Pixel 9", go(&r, with(&|p| p.make.android = "17 CP3A.261005.005".into()), &nothing));
    let mut p = titan();
    p.slot = 'a';
    end("", "Titan 2 Elite", go(&r, p, &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.make.max_download = 2000), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.unlock_ability = false), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.unlock_style = UnlockStyle::Fails), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.helper_works = false), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.helper_version = "2"), &nothing));
    let mut b = Bench::new(&r, pixel().unlocked());
    b.stops_at = Some(Step::Copy);
    b.run(r.options());
    b.stops_at = None;
    b.stop.set(false);
    end("", "Pixel 9", b.run(Options { session: "ffffffffffffffff".into(), ..r.options() }));
    for (label, why) in [
        ("firmware", "firmware: missing"),
        ("space", "space: too small"),
        ("chip", "chip: unknown"),
        ("phone", "phone: partition table"),
        ("update", "update: not merged"),
        ("anything else", "kit: The package is not complete."),
    ] {
        end(label, "Pixel 9", go(&r, with(&|p| (p.objects, p.locked) = (Some(why), false)), &nothing));
    }
    let mut p = titan();
    p.objects = Some("card: none");
    end("card (Titan 2 Elite)", "Pixel 9", go(&r, p, &nothing));
    let mut p = Phone::new(Make::fairphone_6(), "PRETEND0003");
    p.saves_nothing = true;
    end("", "Fairphone 6", go(&r, p, &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.storage_broken = true), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.storage_lies = u32::MAX), &nothing));
    end("", "Pixel 9", go(&r, trouble(Point::Command("oem luma-write", 3), What::Hangs), &nothing));
    let mut p = pixel().unlocked();
    p.troubles.extend((1..60).map(|n| Trouble { at: Point::Event(n * 2), what: What::Garbage }));
    end("", "Pixel 9", go(&r, p, &nothing));
    end("", "Pixel 9", go(&r, trouble(Point::Command("oem luma-write", 3), What::CableOut), &|b| b.plugs_back = false));
    end("", "Pixel 9", go(&r, with(&|p| p.slots_broken = true), &nothing));
    end("", "Pixel 9", go(&r, with(&|p| p.luma_silent = true), &nothing));
    assert_eq!(ends.len(), PROBLEMS, "an end no scenario leads to: {:?}", ends.iter().map(|e| &e.name).collect::<Vec<_>>());
    states.extend(ends);
    All { states, run }
}

/// Of many moments of one state, those that look different.
fn moments(all: Vec<(String, Value)>) -> Vec<(String, Value)> {
    let of = |v: &Value| (v["status"]["progress"]["done"].as_u64(), v["status"]["progress"]["total"].as_u64(), v["status"]["progress"]["seconds_left"].as_u64());
    let bar: Vec<&Value> = all.iter().map(|(_, v)| v).filter(|v| of(v).0.is_some()).collect();
    let mut out: Vec<(String, Value)> = Vec::new();
    let mut add = |label: &str, v: Option<&Value>| {
        if let Some(v) = v
            && !out.iter().any(|(_, o)| o == v)
        {
            out.push((label.into(), v.clone()));
        }
    };
    let first = &all[0].1;
    if of(first).0.is_none() {
        add("", Some(first));
    }
    if first["status"]["step"] == "first_start" {
        for v in &bar {
            add(&format!("step {} of {}", of(v).0.unwrap_or(0), of(v).1.unwrap_or(0)), Some(v));
        }
        return out;
    }
    add("at the beginning", bar.first().copied());
    let timed: Vec<&&Value> = bar.iter().filter(|v| of(v).2.is_some_and(|s| s > 0)).collect();
    add("time left known", timed.first().map(|v| **v));
    add("in the middle", timed.get(timed.len() / 2).map(|v| **v));
    add("nearly done", timed.last().map(|v| **v));
    out
}

/// For the page: opens without a server.
pub fn script(all: &All) -> String {
    let states: Vec<Value> = all
        .states
        .iter()
        .map(|e| {
            let frames: Vec<Value> = e.frames.iter().map(|(l, v)| json!({ "label": l, "show": tidy(v) })).collect();
            json!({ "name": e.name, "group": e.group, "when": e.when, "phone": e.phone, "frames": frames })
        })
        .collect();
    let run: Vec<Value> = all.run.iter().map(|(t, v)| json!([t, tidy(v)])).collect();
    let lines = |v: &[Value]| v.iter().map(|v| v.to_string()).collect::<Vec<_>>().join(",\n");
    format!(
        "// SPDX-License-Identifier: Apache-2.0\n// Recorded from the engine with the pretend phone. Don't edit:\n// cargo run -p luma-pretend-phone --features bench --bin states -- web/page/demo\nwindow.STATES = [\n{}\n];\nwindow.RUN = [\n{}\n];\n",
        lines(&states),
        lines(&run)
    )
}

/// Without the technical detail, which no page shows.
fn tidy(v: &Value) -> Value {
    let mut v = v.clone();
    if let Some(o) = v.get_mut("outcome").and_then(|o| o.as_object_mut()) {
        o.remove("detail");
    }
    v
}

/// The same as a list to read.
pub fn list(all: &All) -> String {
    let mut s = String::from(LIST_HEAD);
    let text = |v: &Value| v.as_str().unwrap_or("").to_string();
    for (group, title) in [("step", "Steps"), ("question", "Questions"), ("end", "Ends")] {
        s += &format!("\n## {title}\n");
        for e in all.states.iter().filter(|e| e.group == group) {
            s += &format!("\n### `{}`{}\n{}\n\n", e.name, if e.phone == "Pixel 9" { String::new() } else { format!(" ({})", e.phone) }, e.when);
            let mut said: Vec<String> = Vec::new();
            for (label, v) in &e.frames {
                let mut lines = Vec::new();
                if let Some(st) = v.get("status") {
                    let p = &st["progress"];
                    let known = p["seconds_left"].as_u64().map(|n| format!(", {}", time_left(n).to_lowercase())).unwrap_or_default();
                    let words = [format!("**{}**", text(&st["title"])), text(&st["now"])].join("  \n");
                    if !said.contains(&words) {
                        lines.push(words.clone());
                        if !st["on_phone"].is_null() {
                            lines.push(format!("On the phone: {}", text(&st["on_phone"])));
                        }
                        said.push(words);
                    }
                    if e.name == "first_start" && !p.is_null() {
                        lines.push(format!("Progress: {label}"));
                    } else if !p.is_null() {
                        let mb = |n: &Value| n.as_u64().unwrap_or(0) / 1_000_000;
                        lines.push(format!("Progress, {label}: {} of {} MB{known}", mb(&p["done"]), mb(&p["total"])));
                    }
                } else if let Some(q) = v.get("question") {
                    if !label.is_empty() {
                        lines.push(format!("_{label}_"));
                    }
                    lines.push(format!("**{}**", text(&q["title"])));
                    lines.push(text(&q["text"]));
                    lines.push(format!("[{}] [{}]", text(&q["yes"]), text(&q["no"])));
                } else {
                    let o = &v["outcome"];
                    if !label.is_empty() {
                        lines.push(format!("_{label}_"));
                    }
                    lines.push(format!("**{}**", text(if o["title"].is_null() { &o["what"] } else { &o["title"] })));
                    for k in ["text", "todo", "phone"] {
                        let t = text(&o[k]);
                        if !t.is_empty() {
                            lines.push(if k == "phone" { format!("Phone: {t}") } else { t });
                        }
                    }
                    if !o["back_to_android"].is_null() {
                        lines.push("Link: back to Android".into());
                    }
                }
                s += &lines.join("  \n");
                s += if v.get("status").is_some() { "  \n" } else { "\n\n" };
            }
        }
    }
    s += "\n## What the phone is like after an early end\n\n";
    for p in [PhoneIs::Untouched, PhoneIs::Unlocked, PhoneIs::Unfinished] {
        s += &format!("- `{}`: {}\n", serde_json::to_value(p).expect("json").as_str().expect("text"), p.sentence());
    }
    s
}

const LIST_HEAD: &str = "\
# Phone installer: every state, with its sentences

Recorded from the engine with the pretend phone, so these are the words people get. See them on the page: `web/page/demo/index.html` in `src/luma-phone-install` opens by double click; `#copy` in the address goes straight to a state.

How it fits together:
- A page shows one **step** at a time: title, what is happening, sometimes what to do **on the phone**, sometimes a progress bar. Steps come and go by themselves.
- A **question** stands over its step and has two buttons. There are three, and most people see one or two.
- An **end** replaces everything: what happened, what to do, what the phone is like now, and a link back to Android where the phone was changed.
- Stop is always there. Next to it one sentence says what stopping means: \"You can stop now. Nothing on the phone was changed.\" / \"You can stop now. The phone is empty and starts Android as if it were new.\" / \"You can stop now and go on later. Until then the phone can't be used.\"
- Time left stays away until it can be known (10 seconds and 2 % in). Then: \"Less than a minute left\", \"About 4 minutes left\".
- A usual Pixel 9: connect, check_phone, battery?, get_ready, erase?, unlock, start_helper, phone_restarts, check_android, erase, copy, write_start, compare, write_start, start_luma, first_start, installed.
- In a browser one more button is needed at `connect`, and only there: it opens the browser's own list of phones. Once chosen, the phone stays allowed.

Texts are for the Pixel 9 unless a phone is named.
";
