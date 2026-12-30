// SPDX-License-Identifier: Apache-2.0
//! The promise of this program: it can't write to a phone or unlock one. Shown
//! four ways: by its list of commands, by what it is built from, by the
//! finished program, and by a pretend phone at whose every moment something
//! goes wrong.

use luma_phone_check::ask::Ask;
use luma_phone_check::look::{Helper, Person, look};
use luma_phone_wire::{Line, Seen, Usb, UsbError};
use luma_pretend_phone::phone::{Gone, HELPER_BOOT, Make, Mode, Phone, Point, Trouble, What};
use std::cell::{Cell, RefCell};
use std::path::Path;
use std::time::Duration;

/// Every command, written out once more: a new one has to be added here too.
const HARMLESS: [&str; 20] = [
    "getvar:product",
    "getvar:serialno",
    "getvar:unlocked",
    "getvar:current-slot",
    "getvar:version-bootloader",
    "getvar:version-baseband",
    "getvar:battery-soc-ok",
    "getvar:battery-voltage",
    "getvar:max-download-size",
    "getvar:is-userspace",
    "getvar:luma-helper",
    "getvar:luma-battery",
    "getvar:luma-wifi",
    "getvar:luma-android",
    "getvar:luma-state",
    "boot",
    "oem luma-session 10015e5510015e55",
    "oem luma-check",
    "oem luma-log",
    "reboot",
];

#[test]
fn every_command_is_harmless() {
    assert_eq!(Ask::ALL.map(|a| a.line()), HARMLESS.map(String::from));
}

fn file(path: &str) -> String {
    std::fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join(path)).unwrap()
}

#[test]
fn the_commands_that_write_are_not_even_built_in() {
    for manifest in ["Cargo.toml", "../wire/Cargo.toml", "../usb/Cargo.toml"] {
        let text = file(manifest);
        let uses: Vec<_> = text.lines().filter(|l| !l.trim_start().starts_with('#') && l.contains("luma-phone-install")).collect();
        assert!(uses.is_empty(), "{manifest}: {uses:?}");
    }
    // One list of commands, and nobody sends anything beside it.
    let source: String = ["src/ask.rs", "src/look.rs", "src/lib.rs", "src/main.rs"].map(file).join("\n");
    assert_eq!(source.matches("impl Line for").count(), 1);
    for word in [".send(", ".send_bytes(", "download:", "format!(\"getvar", "std::process::Command"] {
        assert!(!source.contains(word), "{word}");
    }
    // What the shared part says by itself: into and out of memory.
    let wire = file("../wire/src/lib.rs");
    assert_eq!(wire.matches(".send(").count(), 3, "a new line in luma-phone-wire: look at it");
    assert!(wire.contains(".send(c.line()") && wire.contains(".send(format!(\"download:") && wire.contains(".send(b\"upload\""));
}

#[cfg(not(feature = "testing"))]
#[test]
fn the_finished_program_has_no_word_for_it() {
    let program = std::fs::read(env!("CARGO_BIN_EXE_luma-phone-check")).unwrap();
    let has = |word: &str| program.windows(word.len()).any(|w| w == word.as_bytes());
    assert!(has("oem luma-check") && has("getvar:luma-android"), "the words are looked for in the right way");
    for word in ["flash:", "flashing", "erase:", "set_active", "unlock_critical", "luma-begin", "luma-write", "luma-boot", "luma-kit", "luma-finish"] {
        assert!(!has(word), "the program contains {word:?}");
    }
}

/// A phone on a cable, and a clock that runs when somebody waits.
struct Rig {
    phone: RefCell<Phone>,
    now: Cell<u64>,
    said: RefCell<String>,
}

impl Rig {
    fn new(phone: Phone) -> Rig {
        Rig { phone: RefCell::new(phone), now: Cell::new(0), said: RefCell::default() }
    }
    fn wait(&self, ms: u64) {
        self.now.set(self.now.get() + ms);
        self.phone.borrow_mut().tick(self.now.get());
    }
}

impl Usb for Rig {
    type Bytes = Vec<u8>;
    async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
        let p = self.phone.borrow();
        Ok(p.on_bus().then(|| Seen { id: "1".into(), serial: Some(p.serial.clone()) }).into_iter().collect())
    }
    async fn open(&self, _: &str, _: bool) -> Result<(), UsbError> {
        if self.phone.borrow().on_bus() { Ok(()) } else { Err(UsbError::Gone) }
    }
    async fn close(&self) {}
    async fn send(&self, data: &[u8], _: Duration) -> Result<(), UsbError> {
        self.phone.borrow_mut().send(data).map_err(|_| UsbError::Gone)
    }
    async fn send_bytes(&self, data: &Vec<u8>, _: Duration) -> Result<(), UsbError> {
        data.chunks(1 << 16).try_for_each(|d| self.phone.borrow_mut().send(d)).map_err(|_| UsbError::Gone)
    }
    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError> {
        for _ in 0..limit.as_millis() / 100 {
            let answer = self.phone.borrow_mut().receive();
            match answer {
                Ok(Some(a)) => return Ok(a),
                Ok(None) => self.wait(100),
                Err(Gone) => return Err(UsbError::Gone),
            }
        }
        Err(UsbError::Timeout)
    }
}

impl Person for Rig {
    fn say(&self, text: &str) {
        self.said.borrow_mut().push_str(text);
    }
    fn pause(&self, _: &str) {}
    fn sleep(&self, time: Duration) {
        self.wait(time.as_millis() as u64);
    }
    fn now(&self) -> Duration {
        Duration::from_millis(self.now.get())
    }
}

const SERIAL: &str = "PRETEND0001";

fn pixel(locked: bool) -> Phone {
    let mut p = Phone::new(Make::pixel_9(), SERIAL);
    p.locked = locked;
    p
}

fn helper() -> Helper {
    let mut data = HELPER_BOOT.to_vec();
    data.resize(200_000, 7);
    Helper { product: "tokay".into(), sha256: "x".into(), data }
}

/// Runs the look and compares the whole phone with what it was.
fn play(what: &str, phone: Phone) -> (Rig, Result<luma_phone_check::look::Report, String>) {
    let (parts, locked, slot) = (phone.parts.clone(), phone.locked, phone.slot);
    let rig = Rig::new(phone);
    let (report, result) = pollster::block_on(look(&rig, &helper(), &rig));
    let words = format!("{}{}{}", rig.said.borrow(), report.text(), result.as_ref().map_or_else(|s| s.0.clone(), |()| String::new()));
    let out = result.map(|()| report).map_err(|s| s.0);
    {
        let p = rig.phone.borrow();
        assert!(p.parts == parts, "{what}: the storage changed");
        assert_eq!((p.locked, p.slot), (locked, slot), "{what}");
        assert!(!p.asking, "{what}: the phone asks about something");
        for c in &p.commands {
            let memory = c.starts_with("download:") || c == "upload";
            assert!(memory || HARMLESS.contains(&c.as_str()), "{what}: {c}");
        }
        assert!(p.started.as_ref().is_none_or(|s| s.starts_with(HELPER_BOOT)), "{what}: started something else");
        assert!(!words.contains(SERIAL), "{what}: the serial number was shown");
    }
    (rig, out)
}

#[test]
fn an_unlocked_phone_tells_everything_and_goes_back() {
    let (rig, out) = play("plain", pixel(false));
    let out = out.unwrap();
    assert!(out.good);
    let text = out.text();
    for word in ["ripcurrentpro-17.0-15739203", "17 CP41.260814.003.B1", "same serial number    yes", "everything is there", "helper started"] {
        assert!(text.contains(word), "{word}\n{text}");
    }
    rig.wait(60_000);
    assert_eq!(rig.phone.borrow().mode, Mode::Android);
    // A second look at once, and one while the helper still runs.
    let mut p = pixel(false);
    p.start_helper();
    assert!(play("helper runs already", p).1.unwrap().text().contains("running already"));
}

#[test]
fn a_locked_or_strange_phone_is_left_alone() {
    let (rig, out) = play("locked", pixel(true));
    let why = out.unwrap_err();
    assert!(why.contains("LOCKED") && why.contains("erases everything"), "{why}");
    let p = rig.phone.borrow();
    assert!(p.started.is_none() && !p.commands.iter().any(|c| c.starts_with("download") || c == "boot"));
    let (rig, out) = play("another phone", Phone::new(Make::fairphone_6(), SERIAL).unlocked());
    assert!(out.unwrap_err().contains("only for"));
    assert!(rig.phone.borrow().started.is_none());
}

#[test]
fn what_the_helper_misses_is_a_result() {
    for change in [|p: &mut Phone| p.battery = 20, |p: &mut Phone| p.has_firmware = false, |p: &mut Phone| p.make.android = "18 X".into()] {
        let mut p = pixel(false);
        change(&mut p);
        let out = play("refused", p).1.unwrap();
        assert!(!out.good && out.text().contains("no: "), "{}", out.text());
    }
    let mut p = pixel(false);
    p.helper_works = false;
    assert!(play("no start", p).1.unwrap_err().contains("didn't start the helper"));
}

#[test]
fn nothing_is_written_whatever_goes_wrong_and_whenever() {
    let whole = play("count", pixel(false)).0.phone.borrow().events;
    assert!(whole > 40);
    let kinds = [
        What::CableOut,
        What::PowerLost,
        What::Restarts,
        What::Silent,
        What::Hangs,
        What::ShortAnswer(3),
        What::Garbage,
        What::DamagedData,
        What::Fails("no"),
    ];
    for locked in [false, true] {
        for kind in &kinds {
            for n in 1..=whole {
                let mut p = pixel(locked);
                p.troubles.push(Trouble { at: Point::Event(n), what: kind.clone() });
                let _ = play(&format!("{kind:?} at {n}, locked {locked}"), p);
            }
        }
    }
}

#[test]
fn numbers_of_the_phone_are_hidden() {
    let r = luma_phone_check::look::Report::default();
    assert_eq!(r.clean("imei=356938035643809, at 02:1a:3f:00:9b:cc end"), "imei=(number), at (address) end");
    assert_eq!(r.clean("userdata is sda34 (118182903808 bytes) 17 CP4A.261205.008.B2"), "userdata is sda34 (118182903808 bytes) 17 CP4A.261205.008.B2");
    assert_eq!(r.clean("a\u{1b}[2Jb"), "a?[2Jb");
}

#[test]
fn only_the_one_image_is_ever_started() {
    let folder = std::env::temp_dir().join(format!("luma-phone-check-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let refused = || luma_phone_check::helper(&folder).err().is_some_and(|e| e.contains("isn't there"));
    assert!(refused(), "an empty folder");
    // Named and sized like the helper, and something else.
    std::fs::File::create(folder.join("luma-helper-google-tokay.bin")).unwrap().set_len(64 << 20).unwrap();
    assert!(refused(), "another image");
    std::fs::remove_dir_all(&folder).unwrap();
    assert!(luma_phone_check::helper(&folder).is_err());
}
