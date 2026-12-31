// SPDX-License-Identifier: MPL-2.0
//! The one answer to "may I restart the radio, the modem, its services or the phone now?".
//!
//! Everything that would do so by itself asks `luma-call-guard busy` (or `wait`) first. The answer is "wait" while
//! - a call is listed by ModemManager or by Luma's IMS service (dialling, ringing, held and running alike),
//! - the last call ended less than ten seconds ago: it may only move from one service or network to another,
//! - an emergency call was up in the last 15 minutes: the emergency centre may call back,
//! - a service that was asked doesn't answer. That is no proof that there is no call, so it counts as one, but only for
//!   a limited time: two minutes, or 15 when it had a call at its last answer. A dead service never blocks a repair.
//!
//! No entry counts for ever either: see `Stage::limit`.
//!
//! `luma-call-guard watch` runs from start to end. It notes emergency calls nobody asked about while they were up, and
//! holds a logind lock against restart, power off and sleep as long as the answer is "wait" for a call. A person isn't
//! bound by it: the Shell reads the reason (`Reason`), asks, and has the lock let go (`LetGo`). Those two never say
//! "emergency": a short number may be one, that is all that is known.
//!
//! What both know is in one small file under /run. No number is ever written or logged.
use crate::bus::{Bus, Target, PROPERTIES};
use futures_util::stream::{select_all, StreamExt};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::time::Instant;
use zbus::zvariant::{OwnedFd, OwnedObjectPath, OwnedValue, Value};

const MM: Target = Target { name: "org.freedesktop.ModemManager1", path: "/org/freedesktop/ModemManager1", interface: "org.freedesktop.DBus.ObjectManager" };
const IMS: Target = Target { name: "net.catcrafts.IMS1", path: "/net/catcrafts/IMS1", interface: "net.catcrafts.IMS1" };
const LOGIN: Target = Target { name: "org.freedesktop.login1", path: "/org/freedesktop/login1", interface: "org.freedesktop.login1.Manager" };
const BATTERY: Target = Target { name: "org.freedesktop.UPower", path: "/org/freedesktop/UPower/devices/DisplayDevice", interface: "org.freedesktop.UPower.Device" };

/// After an emergency call the radio stays as it is: the emergency centre may call back.
const CALLBACK: f64 = 900.0;
/// How long no answer counts as a call: after an answer without one, and after an answer with one.
const UNKNOWN: f64 = 120.0;
const UNKNOWN_IN_CALL: f64 = 900.0;
/// A call that ended may go on elsewhere in a moment: handed from 4G to 3G or 2G, or dialled again.
const SETTLE: f64 = 10.0;
/// ModemManager's MMCallState, MMCallDirection and MMModem3gppRegistrationState.
const STATE_UNKNOWN: i32 = 0;
const STATE_RINGING_IN: i32 = 3;
const STATE_WAITING: i32 = 6;
const STATE_TERMINATED: i32 = 7;
const OUTGOING: i32 = 2;
const SERVED: [u32; 6] = [1, 5, 6, 7, 9, 10];
/// MMModemState: from "enabled" on the calls are read. A failed or locked modem (no SIM) lists what it has as well.
const STATE_FAILED: i32 = -1;
const STATE_LOCKED: i32 = 2;
const STATE_ENABLED: i32 = 6;
/// UPower's WarningLevel at which it takes its critical action.
const LEVEL_ACTION: u32 = 5;

type Properties = HashMap<String, OwnedValue>;
type Objects = HashMap<OwnedObjectPath, HashMap<String, Properties>>;

/// How far a call is.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Stage { Created, RingingIn, Up }

impl Stage {
    /// An entry that stays longer than this is one its service forgot, not a call. It would keep the phone from
    /// sleeping, updating and repairing itself for good.
    fn limit(self) -> f64 {
        match self {
            Stage::Created => 120.0,            // one nobody ever starts
            Stage::RingingIn => 600.0,          // no network rings that long
            Stage::Up => 86_400.0,
        }
    }
}

/// A call as one of the services lists it.
#[derive(Clone, Debug, PartialEq)]
struct Call { id: String, stage: Stage, emergency: bool }

/// What one service says.
#[derive(Clone, Debug, PartialEq)]
enum Answer {
    /// It isn't there.
    Absent,
    /// It is there and doesn't answer.
    Silent,
    /// Its calls; `whole` is false while ModemManager has no modem that is ready: after it was started anew an empty
    /// list says nothing yet.
    Listed { calls: Vec<Call>, whole: bool },
}

/// What is known, kept across the asking programs. Times are seconds since the start of the phone, sleep included.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct Known {
    /// The service had a call at its last answer: ModemManager, the IMS service. On a phone with both, one of them
    /// answering says nothing about the calls of the other.
    had: [bool; 2],
    emergency: Option<f64>,
    ended: Option<f64>,
    unknown_since: Option<f64>,
    /// The calls listed, by stage, and since when.
    since: BTreeMap<String, f64>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Why { Call, Unknown, Ended, Callback }

impl Why {
    fn text(self) -> &'static str {
        match self {
            Why::Call => "a call is up",
            Why::Unknown => "can't tell yet whether a call is up",
            Why::Ended => "a call ended a moment ago",
            Why::Callback => "a call to an emergency or other short number was up less than 15 minutes ago",
        }
    }
}

impl Known {
    /// Take in one look at both services.
    fn learn(&mut self, look: [Answer; 2], now: f64) -> Option<Why> {
        let before = self.had.contains(&true);
        let seen = std::mem::take(&mut self.since);
        let (mut up, mut emergency, mut unknown) = (false, false, None::<f64>);
        for (answer, had) in look.into_iter().zip(&mut self.had) {
            let silence = match answer {
                Answer::Listed { calls, whole } if whole || !*had || !calls.is_empty() => {
                    *had = false;
                    for call in calls {
                        let key = format!("{} {:?}", call.id, call.stage);
                        let since = seen.get(&key).copied().unwrap_or(now);
                        self.since.insert(key, since);
                        if now - since >= call.stage.limit() { continue; }
                        *had = true;
                        emergency |= call.emergency;
                    }
                    up |= *had;
                    continue;
                }
                Answer::Listed { .. } => UNKNOWN,
                Answer::Absent if !*had => continue,
                Answer::Absent => UNKNOWN_IN_CALL,
                Answer::Silent => if *had { UNKNOWN_IN_CALL } else { UNKNOWN },
            };
            unknown = Some(unknown.map_or(silence, |other| other.max(silence)));
        }
        if unknown.is_none() { self.unknown_since = None; }
        if emergency { self.emergency = Some(now); }
        // A call that is seen is seen, whatever the other service does.
        if up {
            self.ended = None;
            return Some(Why::Call);
        }
        if let Some(limit) = unknown {
            if now - *self.unknown_since.get_or_insert(now) < limit { return Some(Why::Unknown); }
        }
        if before && !self.had.contains(&true) { self.ended = Some(now); }
        let within = |at: Option<f64>, limit: f64| at.is_some_and(|at| (0.0..limit).contains(&(now - at)));
        if within(self.ended, SETTLE) { return Some(Why::Ended); }
        within(self.emergency, CALLBACK).then_some(Why::Callback)
    }
}

/// Emergency numbers differ by country and SIM, and are all short: up to four digits, five in South Africa, with or
/// without a country code of up to three in front. A short service number taken for one only delays a repair.
fn short(number: &str) -> bool {
    let digits = number.chars().filter(|c| c.is_ascii_digit()).count();
    digits <= if number.trim_start().starts_with('+') { 7 } else { 5 }
}

fn property<'a, T: TryFrom<&'a Value<'a>>>(from: &'a Properties, name: &str) -> Option<T> {
    from.get(name).and_then(|value| T::try_from(value).ok())
}

/// The calls among ModemManager's objects.
fn calls_of(objects: &Objects) -> Vec<Call> {
    const PREFIX: &str = "org.freedesktop.ModemManager1";
    // Without a network of its own the phone can only make emergency calls.
    let only_emergency = objects.values().any(|interfaces| {
        interfaces.get(&format!("{PREFIX}.Modem.Voice")).and_then(|v| property::<bool>(v, "EmergencyOnly")) == Some(true)
            || interfaces.get(&format!("{PREFIX}.Modem.Modem3gpp")).and_then(|v| property::<u32>(v, "RegistrationState"))
                .is_some_and(|state| !SERVED.contains(&state))
    });
    objects.iter().filter_map(|(path, interfaces)| {
        let call = interfaces.get(&format!("{PREFIX}.Call"))?;
        // A state that can't be read is no proof that the call is over.
        let state = property::<i32>(call, "State").unwrap_or(-1);
        if state == STATE_TERMINATED { return None; }
        let out = property::<i32>(call, "Direction") == Some(OUTGOING);
        let number = property::<&str>(call, "Number").unwrap_or_default();
        let stage = match state {
            STATE_UNKNOWN => Stage::Created,
            STATE_RINGING_IN | STATE_WAITING => Stage::RingingIn,
            _ => Stage::Up,
        };
        Some(Call { id: path.to_string(), stage, emergency: out && (only_emergency || short(number)) })
    }).collect()
}

/// Whether ModemManager has a modem whose calls it has read.
fn modem_ready(objects: &Objects) -> bool {
    objects.values().filter_map(|interfaces| interfaces.get("org.freedesktop.ModemManager1.Modem"))
        .filter_map(|modem| property::<i32>(modem, "State"))
        .any(|state| state >= STATE_ENABLED || [STATE_FAILED, STATE_LOCKED].contains(&state))
}

/// The calls of Luma's IMS service.
fn ims_calls(listed: &[Properties]) -> Vec<Call> {
    listed.iter().enumerate().filter_map(|(n, call)| {
        let text = |name| property::<&str>(call, name).unwrap_or_default();
        if text("state") == "terminated" { return None; }
        let id = Some(text("uni")).filter(|uni| !uni.is_empty()).map_or_else(|| format!("ims-{n}"), str::to_string);
        let stage = if ["incoming", "waiting"].contains(&text("state")) { Stage::RingingIn } else { Stage::Up };
        Some(Call { id, stage, emergency: text("direction") == "outgoing" && short(text("number")) })
    }).collect()
}

/// Seconds since the start of the phone, sleep included.
fn now() -> f64 {
    std::env::var("LUMA_CALL_GUARD_NOW").ok().and_then(|v| v.parse().ok()).unwrap_or_else(|| {
        std::fs::read_to_string("/proc/uptime").ok().and_then(|s| s.split(' ').next()?.parse().ok()).unwrap_or(0.0)
    })
}

fn state_path() -> PathBuf {
    std::env::var_os("LUMA_CALL_GUARD_STATE").map_or_else(|| "/run/luma-call-guard/state.json".into(), PathBuf::from)
}

/// Change what is known, one program at a time. Whoever may only read (a person's session) decides on a copy.
fn with_known<R>(change: impl FnOnce(&mut Known) -> R) -> R {
    let path = state_path();
    let _ = path.parent().map(std::fs::create_dir_all);
    let file = std::fs::OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o644).open(&path);
    let mut writable = file.is_ok();
    let mut text = String::new();
    if let Ok(mut file) = file.or_else(|_| std::fs::File::open(&path)) {
        // Never wait for good: whoever may read the file can lock it. Then decide on a copy.
        for turn in 0..40 {
            // SAFETY: flock on a descriptor this function owns; it is let go when the file is closed.
            if !writable || unsafe { flock(file.as_raw_fd(), LOCK_EX | LOCK_NB) } == 0 { break; }
            if turn == 39 { writable = false; }
            std::thread::sleep(Duration::from_millis(25));
        }
        let _ = file.read_to_string(&mut text);
        let mut known: Known = serde_json::from_str(&text).unwrap_or_default();
        let before = known.clone();
        let result = change(&mut known);
        if writable && (known != before || text.is_empty()) {
            let new = serde_json::to_vec(&known).expect("plain data is always JSON");
            let _ = file.seek(SeekFrom::Start(0)).and_then(|_| file.write_all(&new)).and_then(|_| file.set_len(new.len() as u64));
        }
        return result;
    }
    change(&mut Known::default())
}

const LOCK_EX: i32 = 2;
const LOCK_NB: i32 = 4;
extern "C" { fn flock(fd: i32, operation: i32) -> i32; }

/// Ask both services.
async fn look(bus: &Bus) -> [Answer; 2] {
    let mut look = [Answer::Absent, Answer::Absent];
    if bus.has_owner(MM.name).await {
        look[0] = bus.call::<_, Objects>(MM, "GetManagedObjects", &(), 10, false).await.map_or(Answer::Silent, |objects|
            Answer::Listed { calls: calls_of(&objects), whole: modem_ready(&objects) });
    }
    if bus.has_owner(IMS.name).await {
        look[1] = bus.call::<_, Vec<Properties>>(IMS, "GetCalls", &(), 10, false).await.map_or(Answer::Silent, |listed|
            Answer::Listed { calls: ims_calls(&listed), whole: true });
    }
    look
}

/// One look, taken in.
async fn ask(bus: Option<&Bus>) -> Option<Why> {
    let look = match bus { Some(bus) => look(bus).await, None => [Answer::Silent, Answer::Silent] };
    let at = now();
    with_known(|known| known.learn(look, at))
}

/// Does the phone have to stay on? For the guards themselves.
pub async fn hold_on(bus: &Bus) -> bool { ask(Some(bus)).await.is_some() }

/// `busy`: exit 0 while everybody has to wait, 1 when the way is free. `wait [SECONDS]`: come back when it is free
/// (exit 0), at the latest after SECONDS (exit 75).
pub async fn asked(verb: &str, limit: Option<u64>) -> i32 {
    let bus = Bus::system().await.ok();
    let mut why = ask(bus.as_ref()).await;
    if verb == "busy" {
        if let Some(why) = why { println!("{}", why.text()); }
        return i32::from(why.is_none());
    }
    let start = Instant::now();
    let mut said = None;
    while let Some(reason) = why {
        if said != Some(reason) { eprintln!("luma-call-guard: waiting, {}", reason.text()); }
        said = Some(reason);
        if limit.is_some_and(|limit| start.elapsed().as_secs() >= limit) { return 75; }
        tokio::time::sleep(Duration::from_secs(2)).await;
        why = ask(bus.as_ref()).await;
    }
    0
}

/// The guard's own name on the system bus (packaged policy: only root may have it).
const NAME: &str = "org.projectluma.CallGuard1";
const PATH: &str = "/org/projectluma/CallGuard1";
/// How long the lock stays off once a person decided to restart or turn off all the same.
const LET_GO: Duration = Duration::from_secs(60);

/// logind's lock against restart, power off and sleep; gone when `fd` is closed.
#[derive(Default)]
struct Lock { fd: Option<OwnedFd>, text: &'static str, reason: &'static str, let_go: Option<Instant> }

impl Lock {
    fn is_let_go(&self) -> bool { self.let_go.is_some_and(|until| Instant::now() < until) }
}

type Shared = Arc<Mutex<Lock>>;

/// What the Shell asks before it restarts or turns off. Whether somebody may do that stays logind's decision.
struct Face { bus: Bus, lock: Shared }

#[zbus::interface(name = "org.projectluma.CallGuard1")]
impl Face {
    /// Why the phone should stay on: "call", "callback" (a call to an emergency or other short number just ended, they
    /// may call back) or "".
    fn reason(&self) -> &'static str { self.lock.lock().unwrap().reason }

    /// The person was asked and wants it all the same: the lock is off when this returns, for a minute.
    async fn let_go(&self) {
        let held = {
            let mut lock = self.lock.lock().unwrap();
            // Nothing to let go: a call that begins in the next minute is kept as ever.
            if lock.fd.is_none() && lock.reason.is_empty() { return; }
            lock.let_go = Some(Instant::now() + LET_GO);
            lock.fd.take()
        };
        if held.is_none() { return; }
        eprintln!("<5>luma-call-guard: a person restarts, turns off or sleeps during a call: lock let go");
        give_back(&self.bus, held).await;
    }
}

/// Close the lock and come back once it is off: logind takes note of that after everything else, a request to power
/// off included.
async fn give_back(bus: &Bus, held: Option<OwnedFd>) {
    drop(held);
    for _ in 0..40 {
        let listed: Vec<(String, String, String, String, u32, u32)> =
            bus.call(LOGIN, "ListInhibitors", &(), 2, false).await.unwrap_or_default();
        if !listed.iter().any(|row| row.5 == std::process::id()) { return; }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

async fn hold(bus: &Bus, text: &str) -> Option<OwnedFd> {
    bus.call(LOGIN, "Inhibit", &("shutdown:sleep", "Luma", text, "block"), 10, true).await
        .map_err(|error| eprintln!("<4>luma-call-guard: no lock from logind: {error}")).ok()
}

/// UPower turns off once when the battery is empty, and the lock refused that. Do it now that nothing holds it.
async fn empty_battery(bus: &Bus) {
    let level = bus.get::<u32>(BATTERY, "WarningLevel").await.unwrap_or(0);
    if level == LEVEL_ACTION {
        eprintln!("<4>luma-call-guard: the battery is empty and the call is over: powering off");
        let _ = bus.call::<_, ()>(LOGIN, "PowerOff", &(false,), 25, true).await;
    }
}

/// Bring the lock in line with the answer.
async fn keep_lock(bus: &Bus, shared: &Shared, why: Option<Why>) {
    let (held, text) = { let lock = shared.lock().unwrap(); (lock.fd.is_some(), lock.text) };
    let wanted = match why {
        Some(Why::Call) => Some(("A call is running", "call")),
        // Asleep or off the phone can't be called back. The words fit every call: a voicemail's number is as short as
        // an emergency one.
        Some(Why::Callback) => Some(("A call just ended, they may call back", "callback")),
        Some(Why::Unknown) if held => Some((text, "call")),
        Some(Why::Ended) if held => Some((text, "")),
        _ => None,
    };
    let let_go = {
        let mut lock = shared.lock().unwrap();
        lock.reason = wanted.map_or("", |(_, reason)| reason);
        lock.is_let_go()
    };
    match wanted {
        Some((new, _)) if !let_go && (!held || new != text) => {
            let fd = hold(bus, new).await;
            let mut lock = shared.lock().unwrap();
            // A person may have decided meanwhile. The old lock goes only once the new one is there.
            if fd.is_some() && !lock.is_let_go() { (lock.fd, lock.text) = (fd, new); }
        }
        Some(_) => {}
        None => {
            let held = shared.lock().unwrap().fd.take();
            if held.is_some() {
                give_back(bus, held).await;
                empty_battery(bus).await;
            }
        }
    }
}

fn rules() -> zbus::Result<Vec<zbus::MatchRule<'static>>> {
    let signal = || zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal);
    let bus = "org.freedesktop.DBus";
    let mut rules = vec![
        signal().sender(IMS.name)?.interface(IMS.interface)?.build(),
        signal().sender(MM.name)?.interface("org.freedesktop.ModemManager1.Modem.Voice")?.build(),
        signal().sender(MM.name)?.interface("org.freedesktop.ModemManager1.Call")?.build(),
        signal().sender(MM.name)?.interface(MM.interface)?.build(),
        signal().sender(MM.name)?.interface(PROPERTIES)?.arg(0, "org.freedesktop.ModemManager1.Modem.Voice")?.build(),
    ];
    for name in [MM.name, IMS.name] {
        rules.push(signal().sender(bus)?.interface(bus)?.member("NameOwnerChanged")?.arg(0, name)?.build());
    }
    Ok(rules)
}

/// Watch for calls. Asleep between signals; while something is open it looks again by itself.
pub async fn watch() -> Result<(), Box<dyn std::error::Error>> {
    let bus = Bus::system().await?;
    let mut streams = Vec::new();
    for rule in rules()? { streams.push(bus.signals(rule).await?); }
    let mut signals = select_all(streams);
    let mut end = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let lock = Shared::default();
    bus.0.object_server().at(PATH, Face { bus: bus.clone(), lock: lock.clone() }).await?;
    if let Err(error) = bus.0.request_name(NAME).await { eprintln!("<3>luma-call-guard: nobody can ask for the reason: {error}"); }
    loop {
        let why = ask(Some(&bus)).await;
        keep_lock(&bus, &lock, why).await;
        let again = async {
            match why {
                Some(Why::Call | Why::Unknown) => tokio::time::sleep(Duration::from_secs(15)).await,
                Some(Why::Ended) => tokio::time::sleep(Duration::from_secs_f64(SETTLE + 0.1)).await,
                Some(Why::Callback) => tokio::time::sleep(Duration::from_secs(60)).await,
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            message = signals.next() => {
                if message.is_none() { return Err("the system bus went away".into()); }
                // Several come at once: one look answers them all.
                tokio::time::sleep(Duration::from_millis(50)).await;
                while futures_util::FutureExt::now_or_never(signals.next()).flatten().is_some() {}
            }
            _ = again => {}
            _ = end.recv() => return Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn listed(calls: Vec<Call>) -> Answer { Answer::Listed { calls, whole: true } }
    fn call(stage: Stage, emergency: bool) -> [Answer; 2] { [listed(vec![Call { id: "1".into(), stage, emergency }]), Answer::Absent] }
    fn none() -> [Answer; 2] { [listed(vec![]), Answer::Absent] }
    fn silent() -> [Answer; 2] { [Answer::Silent, Answer::Absent] }

    #[test]
    fn a_call_waits_and_its_end_frees() {
        let mut known = Known::default();
        assert_eq!(known.learn(none(), 10.0), None);
        assert_eq!(known.learn(call(Stage::Up, false), 20.0), Some(Why::Call));
        assert_eq!(known.learn(call(Stage::Up, false), 40_000.0), Some(Why::Call));     // eleven hours are a call
        assert_eq!(known.learn(none(), 40_001.0), Some(Why::Ended));
        assert_eq!(known.learn(none(), 40_010.0), Some(Why::Ended));
        assert_eq!(known.learn(none(), 40_011.0), None);
    }

    #[test]
    fn an_entry_its_service_forgot_is_no_call_for_ever() {
        for (stage, limit) in [(Stage::Created, 120.0), (Stage::RingingIn, 600.0), (Stage::Up, 86_400.0)] {
            let mut known = Known::default();
            assert_eq!(known.learn(call(stage, false), 10.0), Some(Why::Call));
            assert_eq!(known.learn(call(stage, false), 9.0 + limit), Some(Why::Call));
            assert_eq!(known.learn(call(stage, false), 10.0 + limit), Some(Why::Ended));
            assert_eq!(known.learn(call(stage, false), 20.0 + limit), None);
        }
        let mut known = Known::default();                                               // answered: it counts anew
        assert_eq!(known.learn(call(Stage::RingingIn, false), 10.0), Some(Why::Call));
        assert_eq!(known.learn(call(Stage::Up, false), 60.0), Some(Why::Call));
        assert_eq!(known.learn(call(Stage::Up, false), 5000.0), Some(Why::Call));
    }

    #[test]
    fn an_emergency_call_waits_for_a_call_back() {
        let mut known = Known::default();
        assert_eq!(known.learn(call(Stage::Up, true), 100.0), Some(Why::Call));
        assert_eq!(known.learn(none(), 200.0), Some(Why::Ended));
        assert_eq!(known.learn(none(), 210.0), Some(Why::Callback));
        assert_eq!(known.learn(none(), 999.0), Some(Why::Callback));
        assert_eq!(known.learn(none(), 1000.0), None);
    }

    #[test]
    fn silence_is_a_call_for_a_limited_time() {
        let mut known = Known::default();
        assert_eq!(known.learn(silent(), 10.0), Some(Why::Unknown));
        assert_eq!(known.learn(silent(), 129.0), Some(Why::Unknown));
        assert_eq!(known.learn(silent(), 131.0), None);
        assert_eq!(known.learn(silent(), 5000.0), None);                                // it doesn't start again by itself
        known.learn(call(Stage::Up, false), 6000.0);
        assert_eq!(known.learn(silent(), 6100.0), Some(Why::Unknown));
        assert_eq!(known.learn(silent(), 6900.0), Some(Why::Unknown));
        assert_eq!(known.learn(silent(), 7001.0), None);
        known.learn(call(Stage::Up, true), 8000.0);                                     // silence after an emergency call
        assert_eq!(known.learn(silent(), 8700.0), Some(Why::Unknown));
        assert_eq!(known.learn(silent(), 9700.0), None);
    }

    #[test]
    fn modemmanager_starts_anew_under_a_call() {
        // The IMS service answers all the while: it has no call, and says nothing about ModemManager's.
        let with = |mm: Answer| [mm, listed(vec![])];
        let anew = || Answer::Listed { calls: vec![], whole: false };
        let mut known = Known::default();
        known.learn([call(Stage::Up, false)[0].clone(), listed(vec![])], 100.0);
        assert_eq!(known.learn(with(Answer::Absent), 101.0), Some(Why::Unknown));
        assert_eq!(known.learn(with(anew()), 110.0), Some(Why::Unknown));
        let mut back = known.clone();                                                   // its modem still has the call
        assert_eq!(back.learn([call(Stage::Up, false)[0].clone(), listed(vec![])], 130.0), Some(Why::Call));
        let mut over = known.clone();
        assert_eq!(over.learn(with(listed(vec![])), 130.0), Some(Why::Ended));
        assert_eq!(over.learn(with(listed(vec![])), 141.0), None);
        assert_eq!(known.learn(with(anew()), 222.0), None);                             // no modem comes back: repair it
        assert_eq!(Known::default().learn(with(anew()), 10.0), None);
    }

    #[test]
    fn one_of_two_calls_ends_and_a_call_moves_between_the_services() {
        let one = |id: &str, stage| Call { id: id.into(), stage, emergency: false };
        let mut known = Known::default();
        let two = vec![one("1", Stage::Up), one("2", Stage::RingingIn)];                // call waiting
        assert_eq!(known.learn([listed(two), Answer::Absent], 10.0), Some(Why::Call));
        assert_eq!(known.learn([listed(vec![one("2", Stage::Up)]), Answer::Absent], 20.0), Some(Why::Call));
        let mut known = Known::default();                                               // 4G to 3G
        assert_eq!(known.learn([listed(vec![]), listed(vec![one("a", Stage::Up)])], 10.0), Some(Why::Call));
        assert_eq!(known.learn([listed(vec![]), listed(vec![])], 20.0), Some(Why::Ended));
        assert_eq!(known.learn([listed(vec![one("1", Stage::Up)]), listed(vec![])], 23.0), Some(Why::Call));
    }

    #[test]
    fn short_numbers() {
        for number in ["112", "1-1-2", "+112", "+48112", "08", "1669", "10111", "+2710111"] { assert!(short(number), "{number}"); }
        for number in ["5550100", "+15550100", "+48 555 010 0"] { assert!(!short(number), "{number}"); }
    }

    #[test]
    fn every_rule_can_be_built() { assert_eq!(rules().unwrap().len(), 7); }
}
