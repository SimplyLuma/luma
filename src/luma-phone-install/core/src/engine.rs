// SPDX-License-Identifier: Apache-2.0
//! The installation.
//!
//! It keeps no script of what comes next. Each turn asks the phone what it is
//! and what it already has, and does the next thing. A pulled cable, a restart
//! or a closed page therefore need no special path: the next turn looks again.

use crate::chunks::{ChunkList, hex};
use crate::family::{FirstStart, HelperStart, Slot, VOLTAGE_ENOUGH, VOLTAGE_LOW};
use crate::fastboot::{Command, Var, Wire, WireError};
use crate::host::{Net, NetError, Person, Seen, Usb, UsbError};
use crate::recipe::{Allow, Catalogue, File, Image, NoPlan, Plan};
use crate::signed::{Kind, Signed, Trust};
use crate::words::{Outcome, PhoneIs, Problem, Progress, Question, Status, Step, StopMeans};
use std::cell::{Cell, RefCell};
use std::future::Future;
use std::pin::pin;
use std::rc::Rc;
use std::task::Poll;
use std::time::Duration;

pub struct Options {
    pub trust: Trust,
    /// Address of `catalog.json`; its signature is at the same address + `.minisig`.
    pub catalogue: String,
    /// `generated_utc` of the newest catalogue seen so far. An older one is refused.
    pub newest_catalogue: Option<String>,
    /// 16 hex digits, new for each installation. Keep it to go on after a reload.
    pub session: String,
    /// Which recipes run besides the finished ones.
    pub allow: Allow,
}

/// Where nothing is remembered, on a first installation, an old signed
/// catalogue would pass for the current one. None before this has a recipe.
/// Raise it when a release turns out to be harmful.
const OLDEST_CATALOGUE: &str = "2026-12-26T00:00:00Z";
const SECOND: Duration = Duration::from_secs(1);
/// How long a phone may take to come back before the installation ends.
const COME_BACK: Duration = Duration::from_secs(30 * 60);
const UNLOCK_LIMIT: Duration = Duration::from_secs(120);
const NETWORK_LIMIT: Duration = Duration::from_secs(15 * 60);
const TRIES: u32 = 3;
/// How long Luma may take until it reports.
const LUMA_COMES_UP: Duration = Duration::from_secs(5 * 60);
const RESTART: Duration = Duration::from_secs(90);

/// A restart we caused: what to show meanwhile and for how long.
type Expected = Option<(Step, Duration)>;

enum Trip {
    End(Problem),
    Wire(WireError),
}

impl From<Problem> for Trip {
    fn from(p: Problem) -> Self {
        Trip::End(p)
    }
}
impl From<WireError> for Trip {
    fn from(e: WireError) -> Self {
        Trip::Wire(e)
    }
}
impl From<UsbError> for Trip {
    fn from(e: UsbError) -> Self {
        Trip::Wire(WireError::Usb(e))
    }
}

#[derive(PartialEq)]
enum Next {
    /// The phone restarts because we told it to.
    Restarts,
    /// Luma starts for the first time and will report over the cable.
    LumaStarts,
    Again,
    Done,
}

struct Kept<B> {
    plan: Rc<Plan>,
    image: ChunkList,
    image_url: String,
    kit: Option<(ChunkList, String)>,
    boot: Option<(ChunkList, String)>,
    /// The first piece of the image, until it's sent.
    first: RefCell<Option<B>>,
    helper: B,
    writes: Vec<B>,
    first_start: Option<B>,
}

pub struct Engine<'a, U: Usb, N: Net<Bytes = U::Bytes>, P: Person> {
    usb: &'a U,
    net: &'a N,
    person: &'a P,
    options: Options,

    catalogue: RefCell<Option<Catalogue>>,
    kept: RefCell<Option<Rc<Kept<U::Bytes>>>>,
    plan: RefCell<Option<Rc<Plan>>>,
    serial: RefCell<Option<String>>,
    phone_is: Cell<PhoneIs>,
    agreed: Cell<bool>,
    afresh: Cell<bool>,
    unlock_sent: Cell<Option<Duration>>,
    unlock_asks: Cell<u32>,
    battery_seen: Cell<bool>,
    unknown_version: Cell<bool>,
    /// The bootloader and radio fit, but no listed release has them.
    unlisted: Cell<bool>,
    critical_sent: Cell<bool>,
    helper_starts: Cell<u32>,
    helper_done: Cell<bool>,
    finish_starts: Cell<u32>,
    differs: Cell<u32>,
    first_start: Cell<bool>,
    strange: Cell<bool>,
    lost: Cell<bool>,
    odd: Cell<u32>,
    reset: Cell<bool>,
}

impl<'a, U: Usb, N: Net<Bytes = U::Bytes>, P: Person> Engine<'a, U, N, P> {
    pub fn new(usb: &'a U, net: &'a N, person: &'a P, options: Options) -> Self {
        Engine {
            usb,
            net,
            person,
            options,
            catalogue: RefCell::default(),
            kept: RefCell::new(None),
            plan: RefCell::default(),
            serial: RefCell::default(),
            phone_is: Cell::new(PhoneIs::Untouched),
            agreed: Cell::default(),
            afresh: Cell::default(),
            unlock_sent: Cell::default(),
            unlock_asks: Cell::default(),
            battery_seen: Cell::default(),
            unknown_version: Cell::default(),
            unlisted: Cell::default(),
            critical_sent: Cell::default(),
            helper_starts: Cell::default(),
            helper_done: Cell::default(),
            finish_starts: Cell::default(),
            differs: Cell::default(),
            first_start: Cell::default(),
            strange: Cell::default(),
            lost: Cell::default(),
            odd: Cell::default(),
            reset: Cell::default(),
        }
    }

    /// `generated_utc` of the catalogue in use, to pass as `newest_catalogue`
    /// the next time.
    pub fn catalogue_date(&self) -> Option<String> {
        self.catalogue.borrow().as_ref().map(|c| c.generated_utc.clone())
    }

    /// Runs until Luma is on the phone or something ends it.
    pub async fn run(&self) -> Outcome {
        let end = self.turns().await;
        self.usb.close().await;
        let plan = self.plan.borrow().clone();
        match end {
            Ok(()) => {
                let plan = plan.expect("installed with a plan");
                Outcome::Installed {
                    title: format!("Luma is on {}", plan.name),
                    text: if plan.family.first_start_reports {
                        "It's running and starts on its own from now on. Set it up on the phone. You can unplug it.".into()
                    } else {
                        "The phone starts it now. The first start takes a few minutes; then the phone asks you to set it up. You can unplug it.".into()
                    },
                    back_to_android: plan.recipe.words.back_to_android.clone(),
                }
            }
            Err(problem) => {
                let (what, mut todo) = problem.sentences(plan.as_deref());
                let phone_is = self.phone_is.get();
                if self.unlock_asks.get() > 0 {
                    todo = format!("If the phone still asks, choose not to unlock it. {todo}").trim().into();
                }
                self.log(&format!("ended: {problem:?}, phone {phone_is:?}"));
                Outcome::Ended {
                    problem,
                    what,
                    todo,
                    phone_is,
                    phone: phone_is.sentence(),
                    back_to_android: plan.filter(|_| phone_is != PhoneIs::Untouched).map(|p| p.recipe.words.back_to_android.clone()),
                }
            }
        }
    }

    async fn turns(&self) -> Result<(), Problem> {
        self.show(Step::Catalogue, None);
        let catalogue = self.load_catalogue().await?;
        *self.catalogue.borrow_mut() = Some(catalogue);
        let mut expected: Expected = None;
        loop {
            let seen = self.wait_for_phone(expected.take()).await?;
            let trip = match self.usb.open(&seen.id, self.reset.take()).await {
                Ok(()) => match self.turn().await {
                    Ok(Next::Done) => return Ok(()),
                    Ok(next) => {
                        expected = match next {
                            Next::Restarts => Some((Step::PhoneRestarts, RESTART)),
                            Next::LumaStarts => Some((Step::StartLuma, LUMA_COMES_UP)),
                            _ => None,
                        };
                        self.lost.set(false);
                        self.usb.close().await;
                        if expected.is_some() {
                            // Don't take the phone that is just leaving for the one coming back.
                            self.person.sleep(SECOND * 2).await;
                        }
                        continue;
                    }
                    Err(t) => t,
                },
                Err(e) => e.into(),
            };
            self.usb.close().await;
            match trip {
                Trip::End(p) => return Err(p),
                Trip::Wire(e) => {
                    self.log(&format!("trip: {e:?}"));
                    match e {
                        WireError::Usb(UsbError::Gone) | WireError::Left => {
                            self.lost.set(true);
                            // Restarting once more is part of Luma's first start.
                            if self.first_start.get() {
                                expected = Some((Step::StartLuma, RESTART));
                            }
                        }
                        WireError::Usb(UsbError::Denied(why)) => return Err(Problem::UsbDenied(why)),
                        WireError::Refused(why) => {
                            self.odd(Problem::WriteFailed(self.short(&why)))?;
                        }
                        WireError::Usb(UsbError::Timeout) => self.odd(Problem::PhoneSilent)?,
                        WireError::Usb(UsbError::Other(why)) | WireError::Nonsense(why) => self.odd(Problem::PhoneMakesNoSense(self.short(&why)))?,
                    }
                    self.person.sleep(SECOND).await;
                }
            }
        }
    }

    /// Counts a hiccup; too many without progress in between end it.
    fn odd(&self, p: Problem) -> Result<(), Problem> {
        self.odd.set(self.odd.get() + 1);
        self.reset.set(true);
        if self.odd.get() > TRIES { Err(p) } else { Ok(()) }
    }

    // ---- the person ----

    fn stop_means(&self) -> StopMeans {
        match self.phone_is.get() {
            PhoneIs::Untouched => StopMeans::NothingChanged,
            PhoneIs::Unlocked => StopMeans::AndroidAsNew,
            PhoneIs::Unfinished => StopMeans::GoOnLater,
        }
    }

    fn show(&self, step: Step, progress: Option<Progress>) {
        let plan = self.plan.borrow().clone();
        let mut s = Status::new(step, plan.as_deref(), self.stop_means());
        s.progress = progress;
        self.person.show(&s);
    }

    /// Nothing the phone says is passed on with its serial number in it, even if
    /// the answer to one question arrives as the answer to the next.
    fn hide(&self, line: &str) -> String {
        match &*self.serial.borrow() {
            Some(s) if s.len() > 3 => line.replace(s.as_str(), "(serial number)"),
            _ => line.into(),
        }
    }

    /// The log may end up in a terminal: a phone must not steer it.
    fn log(&self, line: &str) {
        self.person.log(&self.hide(line).chars().map(|c| if c.is_control() { ' ' } else { c }).collect::<String>());
    }

    /// Text from the phone, made safe to show.
    fn short(&self, s: &str) -> String {
        short(&self.hide(s))
    }

    fn check_stop(&self) -> Result<(), Problem> {
        if self.person.wants_to_stop() { Err(Problem::Stopped) } else { Ok(()) }
    }

    fn worse(&self, p: PhoneIs) {
        self.phone_is.set(self.phone_is.get().max(p));
    }

    // ---- the network ----

    async fn fetch(&self, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<U::Bytes, Problem> {
        let start = self.person.now();
        let mut pause = SECOND;
        loop {
            self.check_stop()?;
            match self.net.fetch(url, range, max).await {
                Ok(b) => return Ok(b),
                Err(NetError::Never(why)) => return Err(Problem::NoNetwork(format!("{url}: {why}"))),
                Err(NetError::Later(why)) => {
                    self.log(&format!("network: {why}"));
                    if self.person.now() - start > NETWORK_LIMIT {
                        return Err(Problem::NoNetwork(why));
                    }
                    self.show(Step::WaitForNetwork, None);
                    self.person.sleep(pause).await;
                    pause = (pause * 2).min(SECOND * 30);
                }
            }
        }
    }

    async fn signed(&self, url: &str, kind: Kind, max: u64) -> Result<Signed, Problem> {
        let mut n = 1;
        loop {
            let sig = self.fetch(&format!("{url}.minisig"), None, 4096).await?;
            let data = self.fetch(url, None, max).await?;
            match Signed::check(&self.options.trust, kind, self.net.to_vec(&data), &self.net.to_vec(&sig)) {
                Ok(s) => return Ok(s),
                // Both may have been replaced between the two requests.
                Err(why) if n < TRIES => self.log(&format!("{url}: {why}")),
                Err(why) => return Err(Problem::FileWrong(format!("{url}: {why}"))),
            }
            n += 1;
            self.person.sleep(SECOND * 2).await;
        }
    }

    async fn load_catalogue(&self) -> Result<Catalogue, Problem> {
        let doc = self.signed(&self.options.catalogue, Kind::Catalogue, 1 << 20).await.map_err(|p| match p {
            Problem::FileWrong(why) => Problem::CatalogueNotSigned(why),
            p => p,
        })?;
        let c = Catalogue::read(&doc).map_err(Problem::CatalogueNotSigned)?;
        if c.generated_utc.as_str() < OLDEST_CATALOGUE || self.options.newest_catalogue.as_ref().is_some_and(|n| c.generated_utc < *n) {
            return Err(Problem::CatalogueOld);
        }
        Ok(c)
    }

    async fn list(&self, image: &Image) -> Result<(ChunkList, String), Problem> {
        let doc = self.signed(&image.list, Kind::ChunkList, 4 << 20).await?;
        let l = ChunkList::read(&doc, &image.id).map_err(Problem::FileWrong)?;
        if image.min_build.as_ref().is_some_and(|m| older(&l.build, m)) {
            return Err(Problem::FileWrong(format!("{} build {} is too old", l.image, l.build)));
        }
        let base = image.list.rsplit_once('/').map_or("", |(b, _)| b);
        let url = format!("{base}/{}", l.file);
        Ok((l, url))
    }

    /// Bytes with exactly this digest, or an end.
    async fn exact(&self, url: &str, range: Option<(u64, u64)>, bytes: u64, sha256: &str) -> Result<U::Bytes, Problem> {
        for n in 1.. {
            let b = self.fetch(url, range, bytes).await?;
            if self.net.len(&b) == bytes && hex(&self.net.sha256(&b).await) == sha256 {
                return Ok(b);
            }
            self.log(&format!("{url} {range:?}: wrong content, try {n}"));
            if n == TRIES {
                break;
            }
            self.person.sleep(SECOND).await;
        }
        Err(Problem::FileWrong(url.to_string()))
    }

    async fn file(&self, f: &File) -> Result<U::Bytes, Problem> {
        self.exact(&f.url, None, f.bytes, &f.sha256).await
    }

    async fn piece(&self, list: &ChunkList, url: &str, i: usize) -> Result<U::Bytes, Problem> {
        let c = &list.chunks[i];
        self.exact(url, Some((list.packed_offset(i), c.compressed_length)), c.compressed_length, &c.compressed_sha256).await
    }

    /// Everything small, before anything on the phone changes. The first piece
    /// is part of it: a server without range requests shows itself here.
    async fn get_ready(&self, plan: Rc<Plan>) -> Result<Rc<Kept<U::Bytes>>, Problem> {
        if let Some(k) = self.kept.borrow().as_ref() {
            return Ok(k.clone());
        }
        self.show(Step::GetReady, None);
        let (image, image_url) = self.list(&plan.recipe.image).await?;
        let kit = match &plan.recipe.kit {
            Some(k) => Some(self.list(k).await?),
            None => None,
        };
        let boot = match &plan.recipe.boot {
            Some(b) => {
                let (list, url) = self.list(b).await?;
                // What the phone keeps must be what it's started with.
                if plan.first_start_file.as_ref().is_none_or(|f| f.sha256 != list.sha256 || f.bytes != list.bytes) {
                    return Err(Problem::FileWrong(format!("{url}: not the boot image of this recipe")));
                }
                Some((list, url))
            }
            None => None,
        };
        let first = RefCell::new(Some(self.piece(&image, &image_url, 0).await?));
        let mut writes = Vec::new();
        for (_, f) in &plan.writes {
            writes.push(self.file(f).await?);
        }
        let helper = self.file(&plan.helper_file).await?;
        let first_start = match &plan.first_start_file {
            Some(f) => Some(self.file(f).await?),
            None => None,
        };
        let kept = Rc::new(Kept { plan, image, image_url, kit, boot, first, helper, writes, first_start });
        *self.kept.borrow_mut() = Some(kept.clone());
        Ok(kept)
    }

    // ---- the phone ----

    async fn wait_for_phone(&self, expected: Expected) -> Result<Seen, Problem> {
        // A phone restarts once its owner has confirmed the unlock.
        let expected = expected.or((self.unlock_asks.get() > 0).then_some((Step::PhoneRestarts, RESTART)));
        let start = self.person.now();
        let mut shown = None;
        loop {
            let phones = match self.usb.phones().await {
                Ok(p) => p,
                Err(UsbError::Denied(why)) => return Err(Problem::UsbDenied(why)),
                Err(e) => {
                    self.log(&format!("list: {e:?}"));
                    Vec::new()
                }
            };
            let waited = self.person.now() - start;
            let begun = self.serial.borrow().is_some();
            // The one we began with, as far as the computer can tell without opening it.
            let ours = |s: &Seen| match (&*self.serial.borrow(), &s.serial) {
                (Some(a), Some(b)) => a == b,
                _ => true,
            };
            let step = match phones.len() {
                1 if ours(&phones[0]) => return Ok(phones.into_iter().next().expect("one")),
                1 => match expected {
                    Some((step, limit)) if waited < limit => step,
                    _ => Step::OtherPhone,
                },
                0 if !begun => Step::Connect,
                0 => match expected {
                    Some((step, limit)) if waited < limit => step,
                    _ => Step::PlugBackIn,
                },
                _ if !begun => return Err(Problem::TwoPhones),
                _ => Step::OnePhoneOnly,
            };
            self.check_stop()?;
            if begun && waited > COME_BACK {
                return Err(match phones.len() {
                    0 => Problem::PhoneGone,
                    1 => Problem::OtherPhone,
                    _ => Problem::TwoPhones,
                });
            }
            if shown != Some(step) {
                self.show(step, None);
                shown = Some(step);
            }
            self.person.sleep(SECOND).await;
        }
    }

    /// Exactly one phone, checked again right before anything is written.
    async fn still_alone(&self) -> Result<(), Trip> {
        match self.usb.phones().await?.len() {
            1 => Ok(()),
            0 => Err(UsbError::Gone.into()),
            _ if self.phone_is.get() == PhoneIs::Untouched => Err(Problem::TwoPhones.into()),
            // Later on, the next turn waits until the other one is unplugged.
            _ => Err(UsbError::Gone.into()),
        }
    }

    async fn turn(&self) -> Result<Next, Trip> {
        let wire = Wire(self.usb);
        if !self.lost.get() && self.serial.borrow().is_none() {
            self.show(Step::CheckPhone, None);
        }
        // Who is this? Asked first, always, and nothing else until it's clear.
        let Some(serial) = wire.get(Var::Serial).await? else {
            return Err(WireError::Nonsense("no serial number".into()).into());
        };
        let product = wire.get(Var::Product).await?.unwrap_or_default();
        let pinned = self.serial.borrow().clone();
        match pinned {
            Some(p) if p != serial => return Err(self.other_phone()),
            Some(_) => (),
            None => *self.serial.borrow_mut() = Some(serial),
        }
        let known = self.plan.borrow().clone();
        let plan = match known {
            Some(p) if p.recipe.product == product => {
                self.strange.set(false);
                p
            }
            Some(_) => return Err(self.other_phone()),
            None => {
                let p = self.catalogue.borrow().as_ref().expect("loaded").plan(&product, self.options.allow);
                let p = Rc::new(p.map_err(|n| match n {
                    NoPlan::Unknown => Problem::UnknownPhone(self.short(&product)),
                    NoPlan::NotYet(name) => Problem::NotYet(name),
                    NoPlan::TooNew(name) => Problem::InstallerTooOld(name),
                    NoPlan::Unsafe(why) => Problem::RecipeUnsafe(why),
                })?);
                *self.plan.borrow_mut() = Some(p.clone());
                p
            }
        };
        match wire.get(Var::Helper).await? {
            Some(h) if plan.family.first_start_reports && h == "1:" => match wire.get(Var::FirstStart).await? {
                Some(state) => self.first_start_turn(&wire, state).await,
                None => self.helper_turn(&wire, plan, &h).await,
            },
            Some(h) => self.helper_turn(&wire, plan, &h).await,
            None if wire.get(Var::Userspace).await?.as_deref() == Some("yes") => Err(Problem::AndroidFastboot.into()),
            None => self.bootloader_turn(&wire, plan).await,
        }
    }

    /// An answer can arrive garbled, so it's asked again before it's believed.
    fn other_phone(&self) -> Trip {
        if self.strange.replace(true) { Problem::OtherPhone.into() } else { WireError::Nonsense("another serial number or product".into()).into() }
    }

    async fn ask_erase(&self, plan: &Plan, locked: bool) -> Result<(), Problem> {
        self.check_stop()?;
        if !self.agreed.get() {
            self.show(Step::AskErase, None);
            if !self.person.ask(&Question::erase(plan, locked, self.unlisted.get())).await {
                return Err(Problem::SaidNo);
            }
            self.agreed.set(true);
        }
        self.check_stop()
    }

    async fn bootloader_turn(&self, wire: &Wire<'_, U>, plan: Rc<Plan>) -> Result<Next, Trip> {
        self.first_start.set(false);
        let locked = match wire.get(Var::Unlocked).await?.as_deref() {
            Some("yes") => false,
            Some("no") => true,
            v => return Err(WireError::Nonsense(format!("unlocked: {:?}", v.map(short))).into()),
        };
        if self.helper_done.get() && !locked {
            return self.last_writes(wire).await;
        }
        if locked && self.phone_is.get() == PhoneIs::Unlocked {
            // It says so itself: nothing was erased.
            self.phone_is.set(PhoneIs::Untouched);
        }
        if !locked && self.unlock_asks.take() > 0 {
            self.unlock_sent.set(None);
            self.worse(PhoneIs::Unlocked);
            self.odd.set(0);
        }
        let waiting = self.unlock_sent.get();
        let mut charge = Charge::Enough;
        if waiting.is_none() || !locked {
            charge = self.check_bootloader(wire, &plan).await?;
        }
        if locked && waiting.is_none() {
            let ability = wire.command(Command::UnlockAbility).await;
            let ability = match ability {
                Ok(a) => a.info.iter().chain([&a.value]).any(|l| l.trim().ends_with('1')),
                // Not every bootloader knows the question.
                Err(WireError::Refused(_)) => true,
                Err(e) => return Err(e.into()),
            };
            if !ability {
                return Err(Problem::CantUnlock.into());
            }
            // An unlocked phone hears it from the helper before the erase. Here
            // the unlock is the erase, and only the person can know.
            if charge == Charge::Unknown && !self.battery_seen.get() {
                self.check_stop()?;
                self.show(Step::AskBattery, None);
                if !self.person.ask(&Question::battery(&plan)).await {
                    self.check_stop()?;
                    return Err(Problem::BatteryLow { needs: plan.battery }.into());
                }
                self.battery_seen.set(true);
            }
        }
        let kept = self.get_ready(plan.clone()).await?;
        // Starting the helper from memory changes nothing; it knows better what
        // there is to erase.
        if locked || plan.recipe.helper.start == HelperStart::Partition {
            self.ask_erase(&plan, locked).await?;
        }
        self.check_stop()?;
        if locked {
            return self.unlock(wire).await;
        }
        self.start_helper(wire, &kept).await
    }

    /// Everything the bootloader can tell, before it's unlocked.
    async fn check_bootloader(&self, wire: &Wire<'_, U>, plan: &Plan) -> Result<Charge, Trip> {
        let ok = wire.get(Var::BatteryOk).await?;
        let charge = Charge::read(ok.as_deref(), millivolts(wire.get(Var::BatteryVoltage).await?.as_deref()));
        if charge == Charge::Low {
            return Err(Problem::BatteryLow { needs: plan.battery }.into());
        }
        let needs = &plan.recipe.needs;
        if !needs.no_pairs() {
            let bootloader = wire.get(Var::BootloaderVersion).await?.unwrap_or_default();
            let radio = wire.get(Var::RadioVersion).await?.unwrap_or_default();
            if !needs.knows_pair(&bootloader, &radio) {
                let has = format!("{} / {}", self.short(&bootloader), self.short(&radio));
                // An answer can arrive garbled, so it's asked again before it's believed.
                if !self.unknown_version.replace(true) {
                    return Err(WireError::Nonsense(format!("unknown versions {has}")).into());
                }
                return Err(Problem::BootloaderVersion { has }.into());
            }
            self.unknown_version.set(false);
            self.unlisted.set(!needs.lists_pair(&bootloader, &radio));
        }
        // Once the helper sits in the boot partition the slot has been changed by us.
        if let Some(slot) = plan.family.android_slot.filter(|_| self.helper_starts.get() == 0 && !self.helper_done.get()) {
            let has = wire.get(Var::CurrentSlot).await?.unwrap_or_default();
            if has.trim_start_matches('_') != slot.letter() {
                return Err(Problem::WrongSlot.into());
            }
        }
        let room = number(wire.get(Var::MaxDownload).await?);
        let files = plan.writes.iter().map(|(_, f)| f).chain([&plan.helper_file]).chain(&plan.first_start_file);
        if let Some(f) = files.into_iter().find(|f| room.is_some_and(|r| f.bytes > r)) {
            return Err(Problem::TooSmall(format!("a download of {} bytes", f.bytes)).into());
        }
        for (p, bytes) in plan.writes.iter().map(|(p, f)| (*p, f.bytes)).chain(plan.helper_partition.map(|p| (p, plan.helper_file.bytes))) {
            let size = number(wire.get(Var::PartitionSize(p)).await?);
            if size.is_some_and(|s| bytes > s) {
                return Err(Problem::TooSmall(format!("{} holds {size:?}, needs {bytes}", p.name())).into());
            }
        }
        Ok(charge)
    }

    async fn unlock(&self, wire: &Wire<'_, U>) -> Result<Next, Trip> {
        let now = self.person.now();
        match self.unlock_sent.get() {
            None => {
                self.still_alone().await?;
                self.show(Step::Unlock, None);
                self.check_stop()?;
                // From here on the person can say yes on the phone at any moment.
                self.unlock_sent.set(Some(now));
                self.unlock_asks.set(self.unlock_asks.get() + 1);
                self.worse(PhoneIs::Unlocked);
                match wire.command(Command::Unlock(crate::family::Unlock::Flashing)).await {
                    Ok(_) => (),
                    // Asked before the cable came out, and the question still stands.
                    Err(WireError::Refused(_)) if self.unlock_asks.get() > 1 => (),
                    Err(WireError::Refused(why)) => {
                        // Looks once more before believing it: a phone that asks
                        // all the same may still be unlocked by its owner.
                        self.log(&format!("unlock: {why}"));
                        self.unlock_sent.set(Some(now.saturating_sub(UNLOCK_LIMIT - SECOND * 8)));
                    }
                    // Some bootloaders stay silent until the person has answered.
                    Err(WireError::Usb(UsbError::Timeout)) => self.reset.set(true),
                    Err(e) => {
                        // Perhaps it never arrived. The next turn asks again.
                        if self.unlock_asks.get() < TRIES {
                            self.unlock_sent.set(None);
                        }
                        return Err(e.into());
                    }
                }
            }
            Some(sent) if now - sent > UNLOCK_LIMIT => {
                return Err(Problem::UnlockRefused.into());
            }
            Some(_) => {
                self.check_stop()?;
                self.show(Step::Unlock, None);
                self.worse(PhoneIs::Unlocked);
            }
        }
        self.person.sleep(SECOND * 2).await;
        Ok(Next::Again)
    }

    async fn start_helper(&self, wire: &Wire<'_, U>, kept: &Kept<U::Bytes>) -> Result<Next, Trip> {
        let plan = &kept.plan;
        if self.helper_starts.get() >= TRIES {
            return Err(Problem::HelperDoesntStart.into());
        }
        self.still_alone().await?;
        self.show(Step::StartHelper, None);
        if plan.recipe.unlock.contains(&crate::family::Unlock::Critical) && !self.critical_sent.get() {
            self.critical_sent.set(true);
            match wire.command(Command::Unlock(crate::family::Unlock::Critical)).await {
                Ok(_) => (),
                // Already unlocked answers FAIL.
                Err(WireError::Refused(why)) => self.log(&format!("unlock critical: {why}")),
                Err(e) => return Err(e.into()),
            }
        }
        wire.download(&kept.helper, plan.helper_file.bytes).await?;
        self.helper_starts.set(self.helper_starts.get() + 1);
        match (plan.recipe.helper.start, plan.helper_partition) {
            (HelperStart::Memory, _) => leaving(wire.command(Command::Boot).await)?,
            (HelperStart::Partition, Some(p)) => {
                self.worse(PhoneIs::Unfinished);
                wire.command(Command::Flash(p)).await?;
                wire.command(Command::SetActive(plan.recipe.activate.unwrap_or(Slot::A))).await?;
                leaving(wire.command(Command::Restart).await)?;
            }
            (HelperStart::Partition, None) => unreachable!("checked in Recipe::admit"),
        }
        self.show(Step::PhoneRestarts, None);
        Ok(Next::Restarts)
    }

    async fn helper_turn(&self, wire: &Wire<'_, U>, plan: Rc<Plan>, version: &str) -> Result<Next, Trip> {
        let (v, session) = version.split_once(':').unwrap_or((version, ""));
        if v != "1" {
            return Err(Problem::HelperTooNew(self.short(version)).into());
        }
        if session.is_empty() {
            match wire.command(Command::Session(&self.options.session)).await {
                Ok(_) => (),
                Err(WireError::Refused(_)) => return Err(Problem::OtherSession.into()),
                Err(e) => return Err(e.into()),
            }
        } else if session != self.options.session {
            return Err(Problem::OtherSession.into());
        }
        if self.helper_done.get() {
            return self.leave_helper(wire).await;
        }
        // Whoever left it half done, it is half done.
        let state = HelperState::read(wire.get(Var::HelperState).await?.as_deref())?;
        if state != HelperState::New {
            self.worse(PhoneIs::Unfinished);
        }

        if self.phone_is.get() != PhoneIs::Unfinished {
            self.show(Step::CheckAndroid, None);
        }
        let target = wire.get(Var::HelperTarget).await?.unwrap_or_default();
        if target != plan.recipe.target.name() {
            return Err(Problem::RecipeUnsafe(format!("the helper would write to {:?}", self.short(&target))).into());
        }
        if let Some(level) = number(wire.get(Var::HelperBattery).await?).filter(|l| *l < plan.battery as u64) {
            // Once it's erased, a charging phone may as well go on, unless it is about to die.
            if state == HelperState::New || level < 10 {
                return Err(Problem::BatteryLow { needs: plan.battery }.into());
            }
        }
        let android = wire.get(Var::HelperAndroid).await?.unwrap_or_default();
        if !plan.recipe.needs.knows_android(&android) {
            return Err(Problem::AndroidVersion { has: self.short(&android) }.into());
        }
        let kept = self.get_ready(plan.clone()).await?;
        self.helper_command(wire, Command::Check, |_| ()).await?;
        let saved = wire.get(Var::HelperSaved).await?.unwrap_or_default();
        if state == HelperState::New
            && let Some(p) = plan.recipe.save.iter().find(|p| !saved.split(',').any(|s| s.trim() == p.as_str()))
        {
            return Err(Problem::NotSaved(p.clone()).into());
        }

        let same = wire.get(Var::HelperImage).await?.as_deref() == Some(&kept.image.sha256);
        if state == HelperState::Done && same && !self.agreed.get() {
            self.check_stop()?;
            self.show(Step::AskErase, None);
            self.afresh.set(self.person.ask(&Question::again(&plan)).await);
            self.agreed.set(true);
        }
        self.ask_erase(&plan, false).await?;
        let done = self.copy_all(wire, &kept).await?;
        if done {
            self.helper_done.set(true);
            self.odd.set(0);
            return self.leave_helper(wire).await;
        }
        Ok(Next::Again)
    }

    /// A helper command whose FAIL has a meaning.
    async fn helper_command(&self, wire: &Wire<'_, U>, c: Command<'_>, info: impl FnMut(&str)) -> Result<(), Trip> {
        match wire.command_with(c, info).await {
            Ok(_) => Ok(()),
            Err(WireError::Refused(why)) => Err(self.helper_refused(wire, &why).await),
            Err(e) => Err(e.into()),
        }
    }

    async fn helper_refused(&self, wire: &Wire<'_, U>, why: &str) -> Trip {
        self.log(&format!("helper: {why}"));
        if let Ok(log) = wire.text(Command::Log).await {
            for l in log.lines().rev().take(40).collect::<Vec<_>>().into_iter().rev() {
                self.log(&format!("phone: {l}"));
            }
        }
        let (code, text) = why.split_once(':').unwrap_or(("", why));
        let plan = self.plan.borrow().clone();
        let needs = plan.map_or(crate::family::BATTERY_FLOOR, |p| p.battery);
        Trip::End(match code.trim() {
            "battery" => Problem::BatteryLow { needs },
            "session" => Problem::OtherSession,
            "storage" => Problem::WriteFailed(self.short(text)),
            "image" => Problem::ImageDiffers,
            "android" => Problem::AndroidVersion { has: self.short(text) },
            c => Problem::HelperSaysNo { code: self.short(c), text: self.short(text) },
        })
    }

    /// Erases, copies and compares. Goes on where the phone says it is.
    async fn copy_all(&self, wire: &Wire<'_, U>, kept: &Kept<U::Bytes>) -> Result<bool, Trip> {
        let image = &kept.image;
        self.still_alone().await?;
        self.check_stop()?;
        if self.phone_is.get() != PhoneIs::Unfinished {
            self.show(Step::Erase, None);
        }
        self.worse(PhoneIs::Unfinished);
        self.helper_command(wire, Command::Begin { sha256: &image.sha256, bytes: image.bytes, afresh: self.afresh.get() }, |_| ()).await?;
        // Only once: an interruption after this goes on instead of starting over.
        self.afresh.set(false);
        let written = match HelperState::read(wire.get(Var::HelperState).await?.as_deref())? {
            HelperState::Done => return Ok(true),
            HelperState::New => 0,
            HelperState::Partial(n) if n <= image.bytes => n,
            HelperState::Partial(n) => return Err(WireError::Nonsense(format!("partial:{n} of {}", image.bytes)).into()),
        };

        let first = image.first_missing(written);
        let meter = Meter::new(self.person.now(), image.packed_offset(first), image.compressed_bytes);
        let ahead = kept.first.take().filter(|_| first == 0);
        self.pieces(wire, image, &kept.image_url, first, ahead, Step::Copy, Some(&meter)).await?;
        if let Some((kit, url)) = &kept.kit {
            self.helper_command(wire, Command::KitBegin { sha256: &kit.sha256, bytes: kit.bytes }, |_| ()).await?;
            self.pieces(wire, kit, url, 0, None, Step::CopyKit, None).await?;
        }

        if let Some((boot, url)) = &kept.boot {
            self.helper_command(wire, Command::BootBegin { sha256: &boot.sha256, bytes: boot.bytes }, |_| ()).await?;
            self.pieces(wire, boot, url, 0, None, Step::WriteStart, None).await?;
        }

        self.check_stop()?;
        self.show(Step::Compare, None);
        let meter = Meter::new(self.person.now(), 0, image.bytes);
        let finish = wire.command_with(Command::Finish(&image.sha256), |line| {
            let mut n = line.strip_prefix("progress:").unwrap_or("").split(':').map(|n| n.trim().parse::<u64>());
            if let (Some(Ok(done)), Some(Ok(total)), None) = (n.next(), n.next(), n.next())
                && done <= total
            {
                self.show(Step::Compare, Some(Meter { total, ..meter }.at(self.person.now(), done)));
            }
        });
        match finish.await {
            Ok(_) => Ok(true),
            // The helper no longer counts what read back wrong; copy that again.
            Err(WireError::Refused(why)) if why.starts_with("image") && self.differs.get() < TRIES => {
                self.differs.set(self.differs.get() + 1);
                self.log(&format!("{why}; wrong: {}", wire.get(Var::HelperBad).await?.unwrap_or_default()));
                Ok(false)
            }
            Err(WireError::Refused(why)) => Err(self.helper_refused(wire, &why).await),
            Err(e) => Err(e.into()),
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn pieces(
        &self,
        wire: &Wire<'_, U>,
        list: &ChunkList,
        url: &str,
        first: usize,
        mut ahead: Option<U::Bytes>,
        step: Step,
        meter: Option<&Meter>,
    ) -> Result<(), Trip> {
        let progress = |i: usize| {
            let done = list.packed_offset(i);
            let p = match meter {
                Some(m) => m.at(self.person.now(), done),
                None => Progress { done, total: list.compressed_bytes, seconds_left: None },
            };
            self.show(step, Some(p));
        };
        let count = list.chunks.len();
        progress(first);
        for i in first..count {
            self.check_stop()?;
            let data = match ahead.take() {
                Some(d) => d,
                None => {
                    let d = self.piece(list, url, i).await?;
                    progress(i);
                    d
                }
            };
            // The next piece comes in while this one goes out.
            let next = async {
                if i + 1 == count {
                    return None;
                }
                let c = &list.chunks[i + 1];
                let b = self.net.fetch(url, Some((list.packed_offset(i + 1), c.compressed_length)), c.compressed_length).await.ok()?;
                (hex(&self.net.sha256(&b).await) == c.compressed_sha256).then_some(b)
            };
            let (next, sent) = both(next, self.put(wire, list, i, &data, step)).await;
            sent?;
            ahead = next;
            self.odd.set(0);
            progress(i + 1);
        }
        Ok(())
    }

    async fn put(&self, wire: &Wire<'_, U>, list: &ChunkList, i: usize, data: &U::Bytes, step: Step) -> Result<(), Trip> {
        let c = &list.chunks[i];
        for n in 1.. {
            let sent = async {
                wire.download(data, c.compressed_length).await?;
                let (offset, length, sha256) = (c.offset, c.length, c.sha256.as_str());
                wire.command(match step {
                    Step::CopyKit => Command::Kit { offset, length, sha256 },
                    Step::WriteStart => Command::BootPiece { offset, length, sha256 },
                    _ => Command::Write { offset, length, sha256 },
                })
                .await
            };
            match sent.await {
                Ok(_) => return Ok(()),
                // Damaged on the way: the phone hasn't written it.
                Err(WireError::Refused(why)) if why.starts_with("chunk") && n < TRIES => {
                    self.log(&format!("piece {i} again: {why}"));
                }
                Err(WireError::Refused(why)) if why.starts_with("chunk") => {
                    return Err(Problem::PhoneMakesNoSense(self.short(&why)).into());
                }
                Err(WireError::Refused(why)) => return Err(self.helper_refused(wire, &why).await),
                Err(e) => return Err(e.into()),
            }
        }
        unreachable!()
    }

    async fn leave_helper(&self, wire: &Wire<'_, U>) -> Result<Next, Trip> {
        self.again_or_end()?;
        self.show(Step::WriteStart, None);
        leaving(wire.command(Command::RestartBootloader).await)?;
        Ok(Next::Restarts)
    }

    fn again_or_end(&self) -> Result<(), Problem> {
        self.finish_starts.set(self.finish_starts.get() + 1);
        if self.finish_starts.get() > TRIES * 4 {
            let reports = self.plan.borrow().as_ref().is_some_and(|p| p.family.first_start_reports);
            return Err(if reports { Problem::LumaDoesntReport } else { Problem::PhoneGone });
        }
        Ok(())
    }

    /// Luma is on the phone and compared. Make it start.
    async fn last_writes(&self, wire: &Wire<'_, U>) -> Result<Next, Trip> {
        self.again_or_end()?;
        let kept = self.kept.borrow().clone().expect("the helper ran with it");
        let plan = &kept.plan;
        self.still_alone().await?;
        self.show(Step::WriteStart, None);
        for ((p, f), data) in plan.writes.iter().zip(&kept.writes) {
            wire.download(data, f.bytes).await?;
            wire.command(Command::Flash(*p)).await?;
        }
        if let Some(s) = plan.recipe.activate {
            wire.command(Command::SetActive(s)).await?;
        }
        self.show(Step::StartLuma, None);
        match (plan.recipe.first_start, &kept.first_start, &plan.first_start_file) {
            (FirstStart::Restart, ..) => leaving(wire.command(Command::Restart).await)?,
            (FirstStart::Memory, Some(data), Some(f)) => {
                wire.download(data, f.bytes).await?;
                leaving(wire.command(Command::Boot).await)?;
            }
            _ => unreachable!("checked in Recipe::admit"),
        }
        Ok(if plan.family.first_start_reports { Next::LumaStarts } else { Next::Done })
    }

    /// The installed Luma writes its own boot partitions and says how far it is.
    async fn first_start_turn(&self, wire: &Wire<'_, U>, mut state: String) -> Result<Next, Trip> {
        self.worse(PhoneIs::Unfinished);
        self.odd.set(0);
        self.first_start.set(true);
        loop {
            self.log(&format!("first start: {}", self.short(&state)));
            let (word, rest) = state.split_once(':').unwrap_or((&state, ""));
            let progress = match word {
                "done" | "done-one-slot" => return Ok(Next::Done),
                "failed" => return Err(Problem::FirstStartFailed(self.short(rest)).into()),
                "restarting" => {
                    self.show(Step::FirstStart, None);
                    self.person.sleep(SECOND * 2).await;
                    return Ok(Next::LumaStarts);
                }
                "writing" => rest.split_once(':').and_then(|(a, b)| Some((a.parse().ok()?, b.parse().ok()?))),
                _ => None,
            };
            self.show(Step::FirstStart, progress.filter(|(a, b)| a <= b).map(|(done, total)| Progress { done, total, seconds_left: None }));
            self.check_stop()?;
            self.person.sleep(SECOND * 2).await;
            match wire.get(Var::FirstStart).await? {
                Some(s) => state = s,
                None => return Err(WireError::Nonsense("luma-first-start went away".into()).into()),
            }
        }
    }
}

#[derive(PartialEq, Clone, Copy)]
enum HelperState {
    New,
    Partial(u64),
    Done,
}

impl HelperState {
    fn read(s: Option<&str>) -> Result<HelperState, WireError> {
        match s {
            Some("new") => Ok(HelperState::New),
            Some("done") => Ok(HelperState::Done),
            Some(s) if s.starts_with("partial:") => {
                s[8..].parse().map(HelperState::Partial).map_err(|_| WireError::Nonsense(short(s)))
            }
            s => Err(WireError::Nonsense(format!("luma-state {:?}", s.map(short)))),
        }
    }
}

/// A phone that restarts may be gone before its OKAY arrives.
fn leaving(r: Result<crate::fastboot::Answer, WireError>) -> Result<(), WireError> {
    match r {
        Ok(_) | Err(WireError::Left) => Ok(()),
        Err(e) => Err(e),
    }
}

/// Bootloaders write numbers as `0x10000000`, `268435456` or `10000000` (hex).
fn number(s: Option<String>) -> Option<u64> {
    let s = s?;
    match s.strip_prefix("0x").or(s.strip_prefix("0X")) {
        Some(h) => u64::from_str_radix(h, 16).ok(),
        None => s.trim_end_matches('%').parse().ok(),
    }
}

/// The battery, as far as a bootloader tells.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Charge {
    Low,
    Enough,
    Unknown,
}

impl Charge {
    /// `battery-soc-ok: yes` means "not nearly empty", which isn't enough here.
    fn read(ok: Option<&str>, millivolts: Option<u64>) -> Charge {
        match (ok, millivolts) {
            (Some("no"), _) => Charge::Low,
            (_, Some(v)) if v < VOLTAGE_LOW => Charge::Low,
            (_, Some(v)) if v >= VOLTAGE_ENOUGH => Charge::Enough,
            _ => Charge::Unknown,
        }
    }
}

/// `4012`, `4012mV`, `4012000` (microvolts) or `4.012V`. Anything a phone's
/// battery can't have is no answer.
fn millivolts(s: Option<&str>) -> Option<u64> {
    let s = s?.trim().to_ascii_lowercase();
    let n = match s.strip_suffix("mv").or(s.strip_suffix("uv")) {
        Some(n) => n.trim().parse().ok()?,
        None => match s.strip_suffix('v') {
            Some(v) => (v.trim().parse::<f64>().ok()? * 1000.0).round() as u64,
            None => s.parse().ok()?,
        },
    };
    let n = if n > 1_000_000 { n / 1000 } else { n };
    (2500..=4700).contains(&n).then_some(n)
}

/// Text from the phone, made safe to show: one line, and nothing that turns the
/// direction of the text around it or can't be seen.
fn short(s: &str) -> String {
    s.trim().chars().filter(|c| c.is_ascii_graphic() || *c == ' ').take(80).collect()
}

/// `20261226.2` is older than `20261226.10`.
fn older(build: &str, than: &str) -> bool {
    let parts = |b: &str| b.split('.').map(|p| p.parse::<u64>().unwrap_or(0)).collect::<Vec<_>>();
    parts(build) < parts(than)
}

/// Time left, once there's enough to go by.
#[derive(Clone, Copy)]
struct Meter {
    start: Duration,
    from: u64,
    total: u64,
}

impl Meter {
    fn new(start: Duration, from: u64, total: u64) -> Meter {
        Meter { start, from, total }
    }

    fn at(&self, now: Duration, done: u64) -> Progress {
        let (moved, time) = (done.saturating_sub(self.from), (now - self.start).as_secs_f64());
        let known = time >= 10.0 && moved > 0 && moved >= (self.total - self.from) / 50;
        let left = || ((self.total - done) as f64 * time / moved as f64).ceil() as u64;
        Progress { done, total: self.total, seconds_left: known.then(left) }
    }
}

/// Runs both to the end. `a` gets the first go.
async fn both<A, B>(a: impl Future<Output = A>, b: impl Future<Output = B>) -> (A, B) {
    let (mut a, mut b) = (pin!(a), pin!(b));
    let (mut ra, mut rb) = (None, None);
    std::future::poll_fn(move |cx| {
        if ra.is_none()
            && let Poll::Ready(v) = a.as_mut().poll(cx)
        {
            ra = Some(v);
        }
        if rb.is_none()
            && let Poll::Ready(v) = b.as_mut().poll(cx)
        {
            rb = Some(v);
        }
        if ra.is_some() && rb.is_some() { Poll::Ready((ra.take().expect("a"), rb.take().expect("b"))) } else { Poll::Pending }
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn time_left_waits_until_it_can_be_known() {
        let m = Meter::new(Duration::ZERO, 0, 1000);
        assert_eq!(m.at(SECOND * 5, 500).seconds_left, None);
        assert_eq!(m.at(SECOND * 60, 10).seconds_left, None);
        assert_eq!(m.at(SECOND * 60, 500).seconds_left, Some(60));
        // Going on after a break counts only what was sent since.
        let m = Meter::new(SECOND * 100, 500, 1000);
        assert_eq!(m.at(SECOND * 120, 600).seconds_left, Some(80));
    }

    #[test]
    fn a_battery_counts_only_when_it_is_sure() {
        for s in ["4012", "4012mV", " 4012 mv", "4012000", "4012000uV", "4.012V"] {
            assert_eq!(millivolts(Some(s)), Some(4012), "{s}");
        }
        for s in ["", "85", "85%", "ok", "0", "12000", "-4012", "99999999999999999999"] {
            assert_eq!(millivolts(Some(s)), None, "{s}");
        }
        assert_eq!(Charge::read(Some("no"), Some(4200)), Charge::Low);
        assert_eq!(Charge::read(Some("yes"), Some(3600)), Charge::Low);
        assert_eq!(Charge::read(None, Some(4100)), Charge::Enough);
        for (ok, v) in [(Some("yes"), None), (None, None), (Some("yes"), Some(3800))] {
            assert_eq!(Charge::read(ok, v), Charge::Unknown);
        }
    }

    #[test]
    fn builds_are_numbers() {
        assert!(older("20261226.2", "20261226.10") && older("20261225.9", "20261226.1") && older("nonsense", "20261226.1"));
        assert!(!older("20261226.10", "20261226.2") && !older("20261226.1", "20261226.1"));
    }

    #[test]
    fn text_from_a_phone_is_plain() {
        assert_eq!(short(" 17 CP41\n\u{1b}[2J\u{202e}abc\u{200b} "), "17 CP41[2Jabc");
        assert_eq!(short(&"x".repeat(500)).len(), 80);
    }

    #[test]
    fn numbers_as_bootloaders_write_them() {
        assert_eq!(number(Some("0x10000000".into())), Some(256 << 20));
        assert_eq!(number(Some("268435456".into())), Some(256 << 20));
        assert_eq!(number(Some("85%".into())), Some(85));
        assert_eq!(number(Some("lots".into())), None);
    }
}
