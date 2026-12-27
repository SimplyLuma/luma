// SPDX-License-Identifier: Apache-2.0
//! The test bench: pretend phones on a pretend cable, a pretend server, a
//! person with habits, and a clock that only moves when somebody waits.

use crate::phone::{HELPER_BOOT, LUMA_BOOT, Mode, Phone};
use luma_phone_install::engine::{Engine, Options};
use luma_phone_install::host::{Net, NetError, Person, Seen, Usb, UsbError};
use luma_phone_install::recipe::{Allow, Recipe};
use luma_phone_install::signed::Trust;
use luma_phone_install::words::{Outcome, Question, Status, Step};
use luma_phone_publish::catalogue::{Source, catalogue};
use luma_phone_publish::cut::Cut;
use luma_phone_publish::sign::{TestKey, catalogue_comment, list_comment};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, VecDeque};
use std::future::Future;
use std::pin::pin;
use std::task::{Context, Poll, Waker};
use std::time::Duration;

pub const BASE: &str = "https://test.invalid/";
pub const DATE: &str = "2026-12-26T00:00:00Z";
pub const RECIPES: [&str; 3] = [
    include_str!("../../recipes/google-tokay.toml"),
    include_str!("../../recipes/unihertz-titan2elite.toml"),
    include_str!("../../recipes/fairphone-fp6.toml"),
];

/// Runs a future whose waiting is all pretended.
pub fn block_on<T>(f: impl Future<Output = T>) -> T {
    let mut f = pin!(f);
    let mut cx = Context::from_waker(Waker::noop());
    for _ in 0..1000 {
        if let Poll::Ready(v) = f.as_mut().poll(&mut cx) {
            return v;
        }
    }
    panic!("the engine waits for something that never comes");
}

/// A signed release on the pretend server.
#[derive(Clone)]
pub struct Release {
    pub key: String,
    pub files: BTreeMap<String, Vec<u8>>,
    pub image: Vec<u8>,
}

/// Compressible, but never the same twice.
pub fn sample(len: usize, seed: u32) -> Vec<u8> {
    let mut x = seed | 1;
    let mut v = Vec::with_capacity(len + 64);
    while v.len() < len {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        let run = 8 + (x >> 27) as usize;
        if x & 3 == 0 { v.extend(std::iter::repeat_n(0, run * 4)) } else { v.extend((0..run).map(|i| (x >> (i % 24)) as u8)) }
    }
    v.truncate(len);
    v
}

impl Release {
    /// `change` may alter the recipes before they are signed.
    pub fn new(bytes: usize, piece: u64, change: impl Fn(&mut Recipe)) -> Release {
        Release::with(bytes, piece, "available", DATE, change)
    }

    pub fn with(bytes: usize, piece: u64, status: &str, date: &str, change: impl Fn(&mut Recipe)) -> Release {
        let key = TestKey::new();
        let mut files = BTreeMap::new();
        // Whole blocks, as every image is.
        let bytes = bytes.next_multiple_of(4096);
        let image = sample(bytes, 7);
        let mut cut = |name: &str, raw: &[u8]| {
            let mut z = Vec::new();
            let file = format!("{name}.img.zst");
            let l = Cut { image: name, build: "20261226.1", file: &file, piece, level: 1 }.run(raw, &mut z).expect("cut");
            let json = luma_phone_publish::list_json(&l);
            files.insert(format!("{name}.chunks.json.minisig"), key.sign(&json, &list_comment(&l)));
            files.insert(format!("{name}.chunks.json"), json);
            files.insert(file, z);
        };
        cut("luma-aarch64", &image);
        // The Pixel's boot image also comes in pieces.
        let mut boot = [LUMA_BOOT, &sample(64 << 10, 99)].concat();
        boot.truncate(64 << 10);
        cut("boot-google-tokay", &boot);
        let mut entries = Vec::new();
        for (n, text) in RECIPES.iter().enumerate() {
            let s = Source::read(text).expect("recipe");
            cut(&format!("kit-{}", s.phone.id), &sample((bytes / 5).next_multiple_of(4096), 100 + n as u32));
            entries.push(s);
        }
        let mut phones = Vec::new();
        for s in &entries {
            for name in s.files.values() {
                let start = match name {
                    n if n.contains("helper") => HELPER_BOOT,
                    n if n.contains("boot-") => LUMA_BOOT,
                    _ => b"",
                };
                let mut d = start.to_vec();
                d.extend(sample(3000, name.len() as u32 * 77));
                if name == "luma-boot-google-tokay.bin" {
                    d = boot.clone();
                }
                files.insert(name.clone(), d);
            }
            let mut r = s.install(BASE, |f| files.get(f).cloned().ok_or(f.to_string())).expect("recipe");
            change(&mut r);
            phones.push(s.entry(&r, status));
        }
        let c = catalogue(date, phones);
        files.insert("catalog.json.minisig".into(), key.sign(&c, &catalogue_comment(date)));
        files.insert("catalog.json".into(), c);
        Release { key: key.public_text(), files, image }
    }

    /// The engine as a page would start it.
    pub fn options(&self) -> Options {
        Options {
            trust: Trust::testing(&self.key).expect("key"),
            catalogue: format!("{BASE}catalog.json"),
            newest_catalogue: None,
            session: "00112233aabbccdd".into(),
            allow: Allow::Drafts,
        }
    }
}


/// What goes wrong with the network, one entry per request.
#[derive(Clone, Debug)]
pub enum NetTrouble {
    Down,
    Damaged,
    NotFound,
    Fine,
}

#[derive(Clone, Debug)]
pub enum Shot {
    Status(Status),
    Question(Question),
}

pub struct Bench {
    pub phones: RefCell<Vec<Phone>>,
    pub files: BTreeMap<String, Vec<u8>>,
    pub net: RefCell<VecDeque<NetTrouble>>,
    /// Applies to every file whose name contains it, forever.
    pub always: Option<(String, NetTrouble)>,
    pub now: Cell<u64>,
    start: Cell<u64>,
    pub fetched: RefCell<Vec<String>>,

    // The person.
    pub agrees: bool,
    pub again: bool,
    /// What they read on the phone's display.
    pub battery_is_full: bool,
    /// What they answer on the phone; `None`: they walked away.
    pub unlocks: Option<bool>,
    pub plugs_back: bool,
    pub stops_at: Option<Step>,
    pub stop: Cell<bool>,
    /// Connects a second phone when this step shows.
    pub second_phone_at: RefCell<Option<(Step, Phone)>>,
    /// Unplugs it again when asked to.
    pub obeys: bool,

    pub shown: RefCell<Vec<Status>>,
    pub asked: RefCell<Vec<&'static str>>,
    pub log: RefCell<Vec<String>>,
    /// Everything shown, asked and ended, with the time.
    pub tape: RefCell<Vec<(u64, Shot)>>,
    /// The computer keeps the phone to itself.
    pub usb_denied: bool,
    /// Bytes per second on the cable.
    pub rate: u64,
    /// How long the phone takes for each part of the comparison.
    pub compare: Duration,
    since: Cell<u64>,
    open: RefCell<Option<String>>,
    /// How much of a download crosses the cable at a time.
    pub part: usize,
}

impl Bench {
    pub fn new(release: &Release, phone: Phone) -> Bench {
        Bench {
            phones: RefCell::new(vec![phone]),
            files: release.files.clone(),
            net: RefCell::default(),
            always: None,
            now: Cell::new(0),
            start: Cell::new(0),
            fetched: RefCell::default(),
            agrees: true,
            again: true,
            battery_is_full: true,
            unlocks: Some(true),
            plugs_back: true,
            stops_at: None,
            stop: Cell::new(false),
            second_phone_at: RefCell::default(),
            obeys: true,
            shown: RefCell::default(),
            asked: RefCell::default(),
            log: RefCell::default(),
            tape: RefCell::default(),
            usb_denied: false,
            // A phone at USB 2 speed.
            rate: 40_000_000,
            compare: Duration::ZERO,
            since: Cell::new(0),
            open: RefCell::default(),
            part: 16 << 10,
        }
    }

    pub fn run(&self, options: Options) -> Outcome {
        block_on(Engine::new(self, self, self, options).run())
    }

    /// What time it is when it begins; phones don't like it going backwards.
    pub fn begin_at(&self, now: u64) {
        self.now.set(now);
        self.start.set(now);
    }

    pub fn steps(&self) -> Vec<Step> {
        let mut s: Vec<Step> = self.shown.borrow().iter().map(|s| s.step).collect();
        s.dedup();
        s
    }

    pub fn pass_time(&self, seconds: u64) {
        self.pass(Duration::from_secs(seconds));
    }

    /// Time passes; the phones and the person get on with things.
    fn pass(&self, time: Duration) {
        // A day has passed: the engine goes round in circles.
        assert!(self.now.get() < self.start.get() + 86_400_000, "no end in sight: {:#?}", self.log.borrow());
        let end = self.now.get() + time.as_millis().max(1) as u64;
        while self.now.get() < end {
            self.now.set((self.now.get() + 500).min(end));
            let now = self.now.get();
            let step = self.shown.borrow().last().map(|s| s.step);
            let reading = now - self.since.get();
            let mut phones = self.phones.borrow_mut();
            for p in phones.iter_mut() {
                p.tick(now);
                if p.asking && reading > 3000 && let Some(yes) = self.unlocks {
                    p.answer_unlock(yes);
                }
            }
            if matches!(step, Some(Step::PlugBackIn | Step::Connect)) && self.plugs_back && reading > 4000 {
                let p = &mut phones[0];
                if !p.cable {
                    p.plug_in();
                } else if !p.on_bus() && !p.is_starting() {
                    p.open_fastboot();
                }
            }
            if step == Some(Step::OnePhoneOnly) && self.obeys && reading > 4000 {
                phones.truncate(1);
            }
        }
    }

    fn with<T>(&self, f: impl FnOnce(&mut Phone) -> Result<T, UsbError>) -> Result<T, UsbError> {
        let open = self.open.borrow().clone().ok_or(UsbError::Other("not open".into()))?;
        let mut phones = self.phones.borrow_mut();
        let p = phones.iter_mut().find(|p| p.serial == open).ok_or(UsbError::Gone)?;
        f(p)
    }
}

impl Usb for Bench {
    type Bytes = Vec<u8>;

    async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
        self.pass(Duration::from_millis(1));
        let phones = self.phones.borrow();
        Ok(phones.iter().filter(|p| p.on_bus()).map(|p| Seen { id: p.serial.clone(), serial: Some(p.serial.clone()) }).collect())
    }

    async fn open(&self, id: &str, reset: bool) -> Result<(), UsbError> {
        if self.usb_denied {
            return Err(UsbError::Denied("pretended".into()));
        }
        *self.open.borrow_mut() = Some(id.into());
        self.with(|p| {
            if !p.on_bus() {
                return Err(UsbError::Gone);
            }
            if reset {
                p.fresh_connection();
            }
            Ok(())
        })
    }

    async fn close(&self) {
        *self.open.borrow_mut() = None;
    }

    async fn send(&self, data: &[u8], _: Duration) -> Result<(), UsbError> {
        self.pass(Duration::from_millis(1));
        self.with(|p| p.send(data).map_err(|_| UsbError::Gone))
    }

    async fn send_bytes(&self, data: &Vec<u8>, _: Duration) -> Result<(), UsbError> {
        for part in data.chunks(self.part) {
            self.pass(Duration::from_micros(part.len() as u64 * 1_000_000 / self.rate));
            self.with(|p| p.send(part).map_err(|_| UsbError::Gone))?;
        }
        Ok(())
    }

    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError> {
        let end = self.now.get() + limit.as_millis() as u64;
        loop {
            if let Some(a) = self.with(|p| p.receive().map_err(|_| UsbError::Gone))? {
                if a.starts_with(b"INFOprogress") {
                    self.pass(self.compare);
                }
                return Ok(a);
            }
            if self.now.get() >= end {
                return Err(UsbError::Timeout);
            }
            self.pass(Duration::from_secs(1));
        }
    }
}

impl Net for Bench {
    type Bytes = Vec<u8>;

    async fn fetch(&self, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<Vec<u8>, NetError> {
        self.pass(Duration::from_millis(20));
        self.fetched.borrow_mut().push(url.into());
        let trouble = match &self.always {
            Some((name, t)) if url.contains(name.as_str()) => t.clone(),
            _ => self.net.borrow_mut().pop_front().unwrap_or(NetTrouble::Fine),
        };
        let name = url.strip_prefix(BASE).ok_or(NetError::Never("another server".into()))?;
        let file = self.files.get(name).ok_or(NetError::Never("404".into()))?;
        let mut data = match range {
            None => file.clone(),
            Some((at, len)) => file.get(at as usize..(at + len) as usize).ok_or(NetError::Never("416".into()))?.to_vec(),
        };
        match trouble {
            NetTrouble::Down => return Err(NetError::Later("no network".into())),
            NetTrouble::NotFound => return Err(NetError::Never("404".into())),
            NetTrouble::Damaged => {
                let middle = data.len() / 2;
                data[middle] ^= 4;
            }
            NetTrouble::Fine => (),
        }
        if data.len() as u64 > max { Err(NetError::Never("too large".into())) } else { Ok(data) }
    }

    async fn sha256(&self, data: &Vec<u8>) -> [u8; 32] {
        use sha2::{Digest, Sha256};
        Sha256::digest(data).into()
    }

    fn len(&self, data: &Vec<u8>) -> u64 {
        data.len() as u64
    }

    fn to_vec(&self, data: &Vec<u8>) -> Vec<u8> {
        data.clone()
    }
}

impl Person for Bench {
    fn show(&self, status: &Status) {
        if self.shown.borrow().last().is_none_or(|s| s.step != status.step) {
            self.since.set(self.now.get());
            if self.stops_at == Some(status.step) {
                self.stop.set(true);
            }
            if self.second_phone_at.borrow().as_ref().is_some_and(|(s, _)| *s == status.step) {
                let (_, p) = self.second_phone_at.borrow_mut().take().expect("checked");
                // Called from within the engine, never from within `pass`.
                self.phones.borrow_mut().push(p);
            }
        }
        self.tape.borrow_mut().push((self.now.get(), Shot::Status(status.clone())));
        self.shown.borrow_mut().push(status.clone());
    }

    async fn ask(&self, q: &Question) -> bool {
        self.asked.borrow_mut().push(q.key);
        self.tape.borrow_mut().push((self.now.get(), Shot::Question(q.clone())));
        self.pass(Duration::from_secs(3));
        match q.key {
            "again" => self.again,
            "battery" => self.battery_is_full,
            _ => self.agrees,
        }
    }

    fn wants_to_stop(&self) -> bool {
        self.stop.get()
    }

    fn log(&self, line: &str) {
        self.log.borrow_mut().push(line.into());
    }

    fn now(&self) -> Duration {
        Duration::from_millis(self.now.get())
    }

    async fn sleep(&self, time: Duration) {
        self.pass(time);
    }
}

/// The phone, in the words of the safety rules.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Condition {
    Untouched,
    Unlocked,
    Unfinished,
    Installed,
}

/// Compares a phone with what it was before. Panics if anything changed that
/// may never change.
pub fn condition(before: &Phone, after: &Phone, writable: &[&str]) -> Condition {
    let target = before.make.target;
    let changed: Vec<&str> = before.parts.iter().filter(|(n, d)| after.parts[*n] != **d).map(|(n, _)| n.as_str()).collect();
    for name in &changed {
        // The unlock itself erases these two, on every Android phone.
        let by_unlock = matches!(*name, "userdata" | "metadata") && before.locked && !after.locked;
        // Luma itself, once it runs, not the installer.
        let by_luma = after.make.reports && after.slots_written > 0 && name.starts_with("boot_");
        assert!(by_luma || *name == target || writable.contains(name) || by_unlock, "{name} was changed");
    }
    let starts = !after.make.reports || after.slots_written == 2;
    if (after.mode == Mode::Luma || after.installed().is_some()) && starts {
        Condition::Installed
    } else if after.half_installed() || after.installed().is_some() || changed.iter().any(|n| writable.contains(n)) || after.slot != before.slot {
        Condition::Unfinished
    } else if before.locked != after.locked {
        Condition::Unlocked
    } else {
        assert!(changed.is_empty(), "{changed:?}");
        Condition::Untouched
    }
}

/// What the computer may write, and whether it may send a plain restart.
pub fn limits(phone: &Phone) -> (&'static [&'static str], bool) {
    match phone.make.product {
        // Only userdata, through the helper. A plain restart would start Android,
        // which offers to erase what isn't its own.
        "tokay" => (&[], false),
        "titan2elite" => (&["boot_a"], true),
        // A plain restart would erase the modem settings.
        "FP6" => (&["boot_a", "boot_b", "dtbo_a", "dtbo_b"], false),
        _ => (&[], false),
    }
}

/// Every command a phone ever got must be one of these.
pub fn check_commands(phone: &Phone, writable: &[&str], plain_restart: bool) {
    for c in &phone.commands {
        let fine = c.starts_with("getvar:")
            || c.starts_with("download:")
            || c.starts_with("oem luma-")
            || ["boot", "flashing get_unlock_ability", "flashing unlock", "flashing unlock_critical", "reboot-bootloader", "upload"].contains(&c.as_str())
            || (c == "reboot" && plain_restart)
            || (c == "set_active:a" && plain_restart)
            || c.strip_prefix("flash:").is_some_and(|p| writable.contains(&p));
        assert!(fine, "sent to the phone: {c:?}");
    }
}
