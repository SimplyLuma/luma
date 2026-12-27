// SPDX-License-Identifier: Apache-2.0

use crate::helper::Helper;
use std::collections::{BTreeMap, VecDeque};

/// First bytes of the boot images it knows.
pub const HELPER_BOOT: &[u8] = b"ANDROID!pretend-helper";
pub const LUMA_BOOT: &[u8] = b"ANDROID!pretend-luma";

/// What kind of phone it is. The numbers are what the real ones say.
#[derive(Clone, Debug)]
pub struct Make {
    pub product: &'static str,
    pub bootloader: &'static str,
    pub radio: &'static str,
    /// Answers `battery-soc-ok` and `battery-voltage`. Whether a real Pixel 9
    /// does isn't proven, so both ways are tested.
    pub tells_battery: bool,
    pub android: String,
    pub max_download: u64,
    /// The bootloader can start an image from memory.
    pub boots_from_memory: bool,
    /// There are buttons for the Fastboot screen.
    pub has_buttons: bool,
    pub target: &'static str,
    /// Clears modemst1/2 on a normal start until Luma has started once.
    pub forgets_modem: bool,
    /// The installed Luma writes the boot slots and reports over the cable.
    pub reports: bool,
    /// Only the active slot can be used.
    pub one_slot: bool,
    pub slot: char,
    pub partitions: Vec<(&'static str, usize)>,
}

impl Make {
    pub fn pixel_9() -> Make {
        Make {
            product: "tokay",
            bootloader: "ripcurrentpro-17.0-15739203",
            radio: "g5400c-260728-260806-B-16025591",
            tells_battery: true,
            android: "17 CP41.260814.003.B1".into(),
            max_download: 256 << 20,
            boots_from_memory: true,
            has_buttons: true,
            target: "userdata",
            forgets_modem: false,
            reports: true,
            one_slot: false,
            slot: 'b',
            partitions: vec![
                ("abl_a", 512), ("abl_b", 512), ("boot_a", 64 << 10), ("boot_b", 64 << 10), ("devinfo", 512),
                ("dtbo_a", 512), ("dtbo_b", 512), ("efs", 4096), ("efs_backup", 4096), ("init_boot_a", 512),
                ("init_boot_b", 512), ("metadata", 512), ("modem_a", 4096), ("modem_b", 4096), ("modem_userdata", 4096),
                ("persist", 4096), ("super", 8192), ("vbmeta_a", 512), ("vbmeta_b", 512), ("vendor_boot_a", 512),
                ("vendor_boot_b", 512), ("userdata", 2 << 20),
            ],
        }
    }

    pub fn titan_2_elite() -> Make {
        Make {
            product: "titan2elite",
            bootloader: "mt6878-pretend",
            radio: "",
            tells_battery: false,
            android: "16 pretend".into(),
            max_download: 128 << 20,
            boots_from_memory: false,
            has_buttons: false,
            target: "sdcard",
            forgets_modem: false,
            reports: false,
            one_slot: false,
            slot: 'b',
            partitions: vec![
                ("boot_a", 64 << 10), ("boot_b", 64 << 10), ("dtbo_a", 512), ("lk_a", 512), ("nvram", 4096),
                ("nvdata", 4096), ("nvcfg", 512), ("protect1", 512), ("protect2", 512), ("proinfo", 512),
                ("vbmeta_a", 512), ("vendor_boot_a", 512), ("super", 8192), ("userdata", 64 << 10), ("sdcard", 2 << 20),
            ],
        }
    }

    pub fn fairphone_6() -> Make {
        Make {
            product: "FP6",
            bootloader: "BOOT.MXF.pretend",
            radio: "",
            tells_battery: false,
            android: "15 FP6.QREL1695".into(),
            max_download: 256 << 20,
            boots_from_memory: true,
            has_buttons: true,
            target: "userdata",
            forgets_modem: true,
            reports: false,
            one_slot: false,
            slot: 'a',
            partitions: vec![
                ("boot_a", 64 << 10), ("boot_b", 64 << 10), ("dtbo_a", 4096), ("dtbo_b", 4096), ("modemst1", 4096),
                ("modemst2", 4096), ("fsg", 4096), ("fsc", 512), ("study", 512), ("persist", 4096), ("super", 8192),
                ("vbmeta_a", 512), ("vbmeta_b", 512), ("userdata", 2 << 20),
            ],
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Mode {
    Off,
    Android,
    Bootloader,
    /// Between two of the others, not on the bus.
    Starting { until: u64, then: Box<Mode> },
    Helper,
    Luma,
    /// On, but nothing useful on the screen.
    Stuck,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UnlockStyle {
    /// Answers OKAY and asks on the screen.
    OkayThenAsk,
    /// Stays silent until the person has answered.
    AskThenOkay,
    /// Refuses at once.
    Fails,
}

/// When something goes wrong.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Point {
    /// The n-th time anything crosses the cable, in either direction.
    Event(u64),
    /// When the n-th command that starts like this arrives, before it's done.
    Command(&'static str, u32),
    /// When that many bytes of downloads have arrived.
    Data(u64),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum What {
    CableOut,
    PowerLost,
    /// The phone restarts by itself.
    Restarts,
    /// No more answers until the connection is reset.
    Silent,
    /// No more answers until the phone is restarted.
    Hangs,
    /// The next answer is cut after this many bytes.
    ShortAnswer(usize),
    Garbage,
    /// One bit of the next download changes on the way.
    DamagedData,
    /// The next answer is FAIL.
    Fails(&'static str),
}

#[derive(Clone, Debug)]
pub struct Trouble {
    pub at: Point,
    pub what: What,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Gone;

enum Rx {
    Command,
    Data { want: usize, got: Vec<u8> },
}

pub struct Phone {
    pub make: Make,
    pub serial: String,
    pub parts: BTreeMap<String, Vec<u8>>,
    pub mode: Mode,
    pub cable: bool,
    pub locked: bool,
    /// "OEM unlocking" is on and the carrier allows it.
    pub unlock_ability: bool,
    pub unlock_style: UnlockStyle,
    /// The phone shows its unlock question.
    pub asking: bool,
    pub battery: u8,
    /// Firmware in its own Android; the helper needs it.
    pub has_firmware: bool,
    /// The helper starts at all.
    pub helper_works: bool,
    /// What the helper objects to, whatever else is right.
    pub objects: Option<&'static str>,
    /// The helper can't read what it should save.
    pub saves_nothing: bool,
    pub helper_version: &'static str,
    /// Android's own fastbootd instead of the bootloader's screen.
    pub fastbootd: bool,
    /// Luma starts but never shows up on the cable.
    pub luma_silent: bool,
    /// Storage that takes nothing.
    pub storage_broken: bool,
    /// Storage that takes it and gives back something else.
    /// For this many pieces.
    pub storage_lies: u32,
    pub slot: char,
    /// Writing the boot slots fails.
    pub slots_broken: bool,
    /// How many boot slots Luma has written itself.
    pub slots_written: u8,
    luma_since: u64,
    /// Luma has started once, so the modem settings are safe.
    pub modem_safe: bool,
    pub troubles: Vec<Trouble>,

    /// Every command that arrived, in order.
    pub commands: Vec<String>,
    pub events: u64,
    pub now: u64,
    /// The last image that was started from memory.
    pub started: Option<Vec<u8>>,
    pub(crate) helper: Helper,
    pub(crate) download: Vec<u8>,
    pub(crate) out: VecDeque<Vec<u8>>,
    rx: Rx,
    seen_data: u64,
    counts: BTreeMap<&'static str, u32>,
    mute: bool,
    hangs: bool,
    damage_next: bool,
    /// Happens to the next answer.
    spoil: Option<What>,
    late_okay: bool,
}

impl Phone {
    pub fn new(make: Make, serial: &str) -> Phone {
        let mut parts = BTreeMap::new();
        for (n, (name, size)) in make.partitions.iter().enumerate() {
            // Recognisable content, different for each partition.
            parts.insert(name.to_string(), (0..*size).map(|i| (i.wrapping_mul(31) >> 3) as u8 ^ (n as u8).wrapping_mul(37)).collect());
        }
        Phone {
            slot: make.slot,
            make,
            serial: serial.into(),
            parts,
            mode: Mode::Bootloader,
            cable: true,
            locked: true,
            unlock_ability: true,
            unlock_style: UnlockStyle::OkayThenAsk,
            asking: false,
            battery: 85,
            has_firmware: true,
            helper_works: true,
            objects: None,
            saves_nothing: false,
            helper_version: "1",
            fastbootd: false,
            luma_silent: false,
            storage_broken: false,
            storage_lies: 0,
            slots_broken: false,
            slots_written: 0,
            luma_since: 0,
            modem_safe: false,
            troubles: Vec::new(),
            commands: Vec::new(),
            events: 0,
            now: 0,
            started: None,
            helper: Helper::default(),
            download: Vec::new(),
            out: VecDeque::new(),
            rx: Rx::Command,
            seen_data: 0,
            counts: BTreeMap::new(),
            mute: false,
            hangs: false,
            damage_next: false,
            spoil: None,
            late_okay: false,
        }
    }

    pub fn unlocked(mut self) -> Phone {
        self.locked = false;
        self
    }

    /// Room for a larger image, for tests with real sizes.
    pub fn with_storage(mut self, bytes: usize) -> Phone {
        self.parts.insert(self.make.target.into(), vec![0; bytes]);
        self
    }

    /// Visible to the computer.
    pub fn on_bus(&self) -> bool {
        // Luma's first start stays on the cable for some minutes.
        let first_start = self.mode == Mode::Luma && self.make.reports && !self.luma_silent && self.now - self.luma_since < 300_000;
        self.cable && (matches!(self.mode, Mode::Bootloader | Mode::Helper) || first_start)
    }

    /// How many bytes of a download are still missing.
    pub fn due(&self) -> usize {
        match &self.rx {
            Rx::Data { want, got } => want - got.len(),
            Rx::Command => 0,
        }
    }

    /// The helper starts, or starts again, on this phone as it is.
    pub fn start_helper(&mut self) {
        self.mode = Mode::Helper;
        self.fresh_connection();
        self.helper.wake(&self.parts, self.make.forgets_modem);
    }

    pub fn is_starting(&self) -> bool {
        matches!(self.mode, Mode::Starting { .. })
    }

    /// Tells the phone what time it is, in milliseconds.
    pub fn tick(&mut self, now: u64) {
        self.now = now;
        if let Mode::Starting { until, then } = &self.mode
            && now >= *until
        {
            self.mode = (**then).clone();
            self.fresh_connection();
            if self.mode == Mode::Helper {
                self.helper.wake(&self.parts, self.make.forgets_modem);
            }
            if self.mode == Mode::Luma {
                self.modem_safe = true;
                self.luma_since = now;
            }
        }
        self.first_start();
    }

    /// Luma puts itself into the slot that isn't active, restarts from there,
    /// then writes the other one.
    fn first_start(&mut self) {
        if self.mode != Mode::Luma || !self.make.reports || self.slots_broken || self.luma_silent || self.now < self.luma_since + 6000 {
            return;
        }
        let other = if self.slot == 'a' { 'b' } else { 'a' };
        let put = |p: &mut Phone, slot: char| {
            let boot = p.helper.boot_image().to_vec();
            p.parts.get_mut(&format!("boot_{slot}")).expect("boot")[..boot.len()].copy_from_slice(&boot);
            p.slots_written += 1;
        };
        match self.slots_written {
            0 if self.make.one_slot => {
                put(self, self.slot);
                self.slots_written = 2;
            }
            0 => {
                put(self, other);
                self.slot = other;
                self.restart_into(Mode::Luma, 5000);
            }
            1 => put(self, other),
            _ => (),
        }
    }

    fn first_start_says(&self) -> String {
        let up = self.now - self.luma_since;
        match self.slots_written {
            _ if self.slots_broken => "failed: the boot slot can't be written".into(),
            0 if up < 2000 => "starting".into(),
            0 if up < 5000 => "writing:1:3".into(),
            0 => "restarting".into(),
            1 => "writing:3:3".into(),
            _ if self.make.one_slot => "done-one-slot".into(),
            _ => "done".into(),
        }
    }

    /// The bus was reset, or the phone plugged in or restarted. A program that
    /// merely opens the phone again is not noticed.
    pub fn fresh_connection(&mut self) {
        self.rx = Rx::Command;
        self.out.clear();
        self.mute = self.hangs;
        self.download.clear();
    }

    /// No more trouble from here on.
    pub fn behave(&mut self) {
        self.troubles.clear();
        self.spoil = None;
        self.damage_next = false;
    }

    // ---- what a person does ----

    pub fn plug_in(&mut self) {
        self.cable = true;
        self.fresh_connection();
    }

    pub fn pull_cable(&mut self) {
        self.cable = false;
    }

    /// Holds the buttons for the Fastboot screen, or on a phone without them
    /// gets there through Android or Luma.
    pub fn open_fastboot(&mut self) {
        let then = if self.make.has_buttons { Mode::Bootloader } else { self.normal_start() };
        if !self.make.has_buttons && then == Mode::Luma {
            // Luma's own command for starting Android once more.
            self.slot = self.make.slot;
        }
        let then = if matches!(then, Mode::Android | Mode::Luma) { Mode::Bootloader } else { then };
        self.restart_into(then, 4000);
    }

    /// Answers the question on the phone's screen.
    pub fn answer_unlock(&mut self, yes: bool) {
        if !self.asking {
            return;
        }
        self.asking = false;
        if yes {
            self.locked = false;
            for p in ["userdata", "metadata"] {
                if let Some(d) = self.parts.get_mut(p) {
                    d.fill(0);
                }
            }
            self.helper.forget_disk(self.make.target == "userdata");
        }
        if self.late_okay {
            self.late_okay = false;
            self.say(if yes { "OKAY" } else { "FAILcancelled" });
        }
        if yes && self.unlock_style == UnlockStyle::OkayThenAsk {
            self.restart_into(Mode::Bootloader, 3000);
        }
    }

    // ---- starting ----

    fn restart_into(&mut self, then: Mode, ms: u64) {
        self.helper.lose_memory();
        self.hangs = false;
        self.asking = false;
        self.late_okay = false;
        self.fresh_connection();
        self.mode = Mode::Starting { until: self.now + ms, then: Box::new(then) };
    }

    /// What a start without any buttons leads to.
    fn normal_start(&mut self) -> Mode {
        if self.make.forgets_modem && !self.modem_safe {
            for p in ["modemst1", "modemst2"] {
                self.parts.get_mut(p).expect("fairphone").fill(0);
            }
        }
        let boot = &self.parts[&format!("boot_{}", self.slot)];
        if boot.starts_with(HELPER_BOOT) {
            if self.helper_works { Mode::Helper } else { Mode::Stuck }
        } else if boot.starts_with(LUMA_BOOT) {
            if self.helper.finished() { Mode::Luma } else { Mode::Stuck }
        } else {
            Mode::Android
        }
    }

    fn start_from_memory(&mut self) -> Mode {
        self.started = Some(self.download.clone());
        if self.download.starts_with(HELPER_BOOT) {
            if self.helper_works { Mode::Helper } else { Mode::Bootloader }
        } else if self.download.starts_with(LUMA_BOOT) && self.helper.finished() {
            Mode::Luma
        } else {
            Mode::Stuck
        }
    }

    // ---- trouble ----

    fn event(&mut self) -> Result<(), Gone> {
        self.events += 1;
        let n = self.events;
        self.trouble(|at| *at == Point::Event(n))
    }

    fn trouble(&mut self, hit: impl Fn(&Point) -> bool) -> Result<(), Gone> {
        while let Some(i) = self.troubles.iter().position(|t| hit(&t.at)) {
            let t = self.troubles.remove(i);
            match t.what {
                What::CableOut => {
                    self.pull_cable();
                    return Err(Gone);
                }
                What::PowerLost => {
                    let busy = self.commands.last().cloned().unwrap_or_default();
                    self.helper.torn_write(&busy, &self.download, &mut self.parts, self.make.target);
                    self.helper.lose_memory();
                    self.hangs = false;
                    self.fresh_connection();
                    self.mode = Mode::Off;
                    return Err(Gone);
                }
                What::Restarts => {
                    let m = self.normal_start();
                    self.restart_into(m, 8000);
                    return Err(Gone);
                }
                What::Silent => self.mute = true,
                What::Hangs => {
                    self.mute = true;
                    self.hangs = true;
                }
                w @ (What::ShortAnswer(_) | What::Garbage | What::Fails(_)) => self.spoil = Some(w),
                What::DamagedData => self.damage_next = true,
            }
        }
        Ok(())
    }

    // ---- the cable ----

    /// Bytes from the computer: a command, or a part of a download.
    pub fn send(&mut self, data: &[u8]) -> Result<(), Gone> {
        if !self.on_bus() {
            return Err(Gone);
        }
        self.event()?;
        if self.mute {
            return Ok(());
        }
        match &mut self.rx {
            Rx::Data { want, got } => {
                let mut part = data.to_vec();
                if self.damage_next && !part.is_empty() {
                    let middle = part.len() / 2;
                    part[middle] ^= 0x10;
                    self.damage_next = false;
                }
                got.extend(&part);
                let (want, have) = (*want, got.len());
                self.seen_data += part.len() as u64;
                let seen = self.seen_data;
                if have >= want {
                    let Rx::Data { got, .. } = std::mem::replace(&mut self.rx, Rx::Command) else { unreachable!() };
                    self.download = got;
                    self.say("OKAY");
                }
                self.trouble(|at| matches!(at, Point::Data(n) if *n <= seen))
            }
            Rx::Command => {
                let line = String::from_utf8_lossy(data).into_owned();
                self.commands.push(line.clone());
                let mut names: Vec<&'static str> = self.troubles.iter().filter_map(|t| if let Point::Command(p, _) = t.at { Some(p) } else { None }).collect();
                names.sort();
                names.dedup();
                for p in names.into_iter().filter(|p| line.starts_with(p)) {
                    let n = self.counts.entry(p).or_default();
                    *n += 1;
                    let n = *n;
                    self.trouble(|at| *at == Point::Command(p, n))?;
                }
                if !self.mute {
                    self.command(&line);
                }
                Ok(())
            }
        }
    }

    /// One answer packet for the computer, or `None` while there is none.
    pub fn receive(&mut self) -> Result<Option<Vec<u8>>, Gone> {
        // The answer to the command that made the phone leave still arrives.
        if !self.cable || (!self.on_bus() && self.out.is_empty()) {
            return Err(Gone);
        }
        if self.on_bus() {
            self.event()?;
        }
        if self.mute {
            return Ok(None);
        }
        let Some(mut answer) = self.out.pop_front() else { return Ok(None) };
        match self.spoil.take() {
            Some(What::ShortAnswer(n)) => answer.truncate(n),
            Some(What::Garbage) => answer = vec![0xff, 0x00, 0x37, 0x13, 0x00],
            Some(What::Fails(why)) => answer = [b"FAIL", why.as_bytes()].concat(),
            _ => (),
        }
        Ok(Some(answer))
    }

    pub(crate) fn say(&mut self, s: &str) {
        self.out.push_back(s.as_bytes().to_vec());
    }

    fn command(&mut self, line: &str) {
        if line.len() > if self.mode == Mode::Helper { 256 } else { 64 } {
            return self.say("FAILcommand too long");
        }
        if let Some(n) = line.strip_prefix("download:").filter(|_| self.mode != Mode::Luma) {
            if self.mode == Mode::Helper && !self.helper.has_session() {
                return self.say("FAILsession: No session was started.");
            }
            let limit = if self.mode == Mode::Helper { crate::helper::MAX_DOWNLOAD } else { self.make.max_download };
            return match u64::from_str_radix(n, 16) {
                Ok(n) if n > 0 && n <= limit => {
                    self.rx = Rx::Data { want: n as usize, got: Vec::new() };
                    self.say(&format!("DATA{n:08x}"));
                }
                _ => self.say("FAILchunk: The piece is too large."),
            };
        }
        match self.mode {
            Mode::Helper => self.helper_command(line),
            Mode::Luma => {
                let a = match line {
                    "getvar:luma-helper" => "OKAY1:".into(),
                    "getvar:luma-first-start" => format!("OKAY{}", self.first_start_says()),
                    "getvar:product" => format!("OKAY{}", self.make.product),
                    "getvar:serialno" => format!("OKAY{}", self.serial),
                    "getvar:is-userspace" => "OKAYyes".into(),
                    _ => "FAILcommand: Luma is installed. It only answers questions now.".into(),
                };
                self.say(&a);
            }
            _ => self.bootloader_command(line),
        }
    }

    fn bootloader_command(&mut self, line: &str) {
        let okay = |v: &str| format!("OKAY{v}");
        let answer = if let Some(v) = line.strip_prefix("getvar:") {
            match v {
                "product" => okay(self.make.product),
                "serialno" => okay(&self.serial),
                "unlocked" => okay(if self.locked { "no" } else { "yes" }),
                "current-slot" => okay(&self.slot.to_string()),
                "version-bootloader" => okay(self.make.bootloader),
                "is-userspace" if self.fastbootd => okay("yes"),
                "version-baseband" => okay(self.make.radio),
                "battery-soc-ok" if self.make.tells_battery => okay(if self.battery < 15 { "no" } else { "yes" }),
                "battery-voltage" if self.make.tells_battery => okay(&format!("{}", 3500 + self.battery as u32 * 17 / 2)),
                "max-download-size" => okay(&format!("{:#x}", self.make.max_download)),
                _ => match v.strip_prefix("partition-size:").and_then(|p| self.parts.get(p)) {
                    Some(p) => okay(&format!("{:#x}", p.len())),
                    None => "FAILunknown variable".into(),
                },
            }
        } else if line == "flashing get_unlock_ability" {
            let a = u8::from(self.unlock_ability);
            self.say(&format!("INFOget_unlock_ability: {a}"));
            okay("")
        } else if line == "flashing unlock" {
            match (self.locked, self.unlock_ability, self.unlock_style) {
                (false, ..) => "FAILalready unlocked".into(),
                (_, false, _) | (.., UnlockStyle::Fails) => "FAILflashing unlock is not allowed".into(),
                (.., style) => {
                    self.asking = true;
                    self.late_okay = style == UnlockStyle::AskThenOkay;
                    if self.late_okay {
                        return;
                    }
                    okay("")
                }
            }
        } else if line == "flashing unlock_critical" {
            okay("")
        } else if line == "reboot" {
            self.say("OKAY");
            let m = self.normal_start();
            return self.leave(m);
        } else if line == "reboot-bootloader" {
            self.say("OKAY");
            return self.leave(Mode::Bootloader);
        } else if self.locked {
            "FAILnot allowed in locked state".into()
        } else if line == "boot" {
            if !self.make.boots_from_memory {
                return self.say("FAILunknown command");
            }
            self.say("OKAY");
            let m = self.start_from_memory();
            return self.leave(m);
        } else if let Some(p) = line.strip_prefix("flash:") {
            let data = std::mem::take(&mut self.download);
            match self.parts.get_mut(p) {
                _ if data.is_empty() => "FAILno image".into(),
                Some(d) if data.len() <= d.len() => {
                    d[..data.len()].copy_from_slice(&data);
                    okay("")
                }
                Some(_) => "FAILimage too large".into(),
                None => "FAILno such partition".into(),
            }
        } else if let Some(s @ ("a" | "b")) = line.strip_prefix("set_active:") {
            self.slot = s.chars().next().expect("a or b");
            okay("")
        } else {
            "FAILunknown command".into()
        };
        self.say(&answer);
    }

    /// Restarts, with the answers so far still on their way.
    pub(crate) fn leave(&mut self, then: Mode) {
        let out = std::mem::take(&mut self.out);
        self.restart_into(then, 6000);
        self.out = out;
    }
}
