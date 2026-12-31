// SPDX-License-Identifier: MPL-2.0
//! The one answer to "may I restart the radio, the modem, its services or the phone now?".
//!
//! Everything that would do so by itself asks `luma-call-guard busy` (or `wait`) first. The answer is "wait" while
//! - a call is listed by ModemManager or by Luma's IMS service (dialling, ringing, held and running alike),
//! - an emergency call was up in the last 15 minutes: the emergency centre may call back,
//! - a service that was asked doesn't answer. That is no proof that there is no call, so it counts as one, but only for
//!   a limited time: two minutes, or 15 when a call was up at the last answer. A dead service never blocks a repair.
//!
//! `luma-call-guard watch` runs from start to end. It notes emergency calls nobody asked about while they were up, and
//! holds a logind lock against restart, power off and sleep as long as a call runs.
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
use std::time::Duration;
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
/// A call that was created but isn't started yet has the state "unknown". One nobody ever starts is no call.
const CREATED: f64 = 120.0;
/// ModemManager's MMCallState, MMCallDirection and MMModem3gppRegistrationState.
const STATE_UNKNOWN: i32 = 0;
const STATE_TERMINATED: i32 = 7;
const OUTGOING: i32 = 2;
const SERVED: [u32; 6] = [1, 5, 6, 7, 9, 10];
/// UPower's WarningLevel at which it takes its critical action.
const LEVEL_ACTION: u32 = 5;

type Properties = HashMap<String, OwnedValue>;
type Objects = HashMap<OwnedObjectPath, HashMap<String, Properties>>;

/// A call as one of the services lists it.
#[derive(Clone, Debug, PartialEq)]
struct Call { id: String, started: bool, emergency: bool }

/// What is known, kept across the asking programs. Times are seconds since the start of the phone, sleep included.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct Known {
    /// A call was up at the last answer.
    call: bool,
    /// A service that lists calls has answered since the start: from then on its silence means something.
    seen: bool,
    emergency: Option<f64>,
    unknown_since: Option<f64>,
    /// Calls not started yet, and since when.
    created: BTreeMap<String, f64>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Why { Call, Unknown, Callback }

impl Why {
    fn text(self) -> &'static str {
        match self {
            Why::Call => "a call is up",
            Why::Unknown => "can't tell yet whether a call is up",
            Why::Callback => "an emergency call was up less than 15 minutes ago",
        }
    }
}

impl Known {
    /// Take in one look: the calls listed, or None when a service that should answer didn't.
    fn learn(&mut self, look: Option<Vec<Call>>, now: f64) -> Option<Why> {
        let Some(calls) = look else {
            let since = *self.unknown_since.get_or_insert(now);
            if now - since < if self.call { UNKNOWN_IN_CALL } else { UNKNOWN } { return Some(Why::Unknown); }
            return self.callback(now);
        };
        self.unknown_since = None;
        let before = std::mem::take(&mut self.created);
        self.created = calls.iter().filter(|c| !c.started)
            .map(|c| (c.id.clone(), before.get(&c.id).copied().unwrap_or(now))).collect();
        let up: Vec<&Call> = calls.iter().filter(|c| c.started || now - self.created[&c.id] < CREATED).collect();
        self.call = !up.is_empty();
        if up.iter().any(|c| c.emergency) { self.emergency = Some(now); }
        if self.call { Some(Why::Call) } else { self.callback(now) }
    }

    fn callback(&self, now: f64) -> Option<Why> {
        self.emergency.filter(|at| (0.0..CALLBACK).contains(&(now - at))).map(|_| Why::Callback)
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
        Some(Call { id: path.to_string(), started: state != STATE_UNKNOWN, emergency: out && (only_emergency || short(number)) })
    }).collect()
}

/// The calls of Luma's IMS service.
fn ims_calls(listed: &[Properties]) -> Vec<Call> {
    listed.iter().enumerate().filter_map(|(n, call)| {
        let text = |name| property::<&str>(call, name).unwrap_or_default();
        if text("state") == "terminated" { return None; }
        let id = Some(text("uni")).filter(|uni| !uni.is_empty()).map_or_else(|| format!("ims-{n}"), str::to_string);
        Some(Call { id, started: true, emergency: text("direction") == "outgoing" && short(text("number")) })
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
    let writable = file.is_ok();
    let mut text = String::new();
    if let Ok(mut file) = file.or_else(|_| std::fs::File::open(&path)) {
        // SAFETY: flock on a descriptor this function owns; it is let go when the file is closed.
        if writable { unsafe { flock(file.as_raw_fd(), LOCK_EX) }; }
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
extern "C" { fn flock(fd: i32, operation: i32) -> i32; }

/// Ask both services. None: one that should answer didn't.
async fn look(bus: &Bus) -> (Option<Vec<Call>>, bool) {
    let (mut calls, mut heard, mut silent) = (Vec::new(), false, false);
    if bus.has_owner(MM.name).await {
        match bus.call::<_, Objects>(MM, "GetManagedObjects", &(), 10, false).await {
            Ok(objects) => { heard = true; calls.extend(calls_of(&objects)); }
            Err(_) => silent = true,
        }
    }
    if bus.has_owner(IMS.name).await {
        match bus.call::<_, Vec<Properties>>(IMS, "GetCalls", &(), 10, false).await {
            Ok(listed) => { heard = true; calls.extend(ims_calls(&listed)); }
            Err(_) => silent = true,
        }
    }
    // A call that is seen is seen, whatever the other service does.
    if silent && calls.is_empty() { (None, heard) } else { (Some(calls), heard) }
}

/// One look, taken in. No service at all is silence only where one was there before.
async fn ask(bus: Option<&Bus>) -> Option<Why> {
    let (look, heard) = match bus { Some(bus) => look(bus).await, None => (None, false) };
    let at = now();
    with_known(|known| {
        let gone = !heard && look.as_ref().is_some_and(Vec::is_empty) && known.seen && known.call;
        known.seen |= heard;
        known.learn(if gone { None } else { look }, at)
    })
}

/// Is a call running? For the guards themselves.
pub async fn up(bus: &Bus) -> bool { matches!(ask(Some(bus)).await, Some(Why::Call | Why::Unknown)) }

/// `busy`: exit 0 while everybody has to wait, 1 when the way is free. `wait [SECONDS]`: come back when it is free
/// (exit 0), at the latest after SECONDS (exit 75).
pub async fn asked(verb: &str, limit: Option<u64>) -> i32 {
    let bus = Bus::system().await.ok();
    let mut why = ask(bus.as_ref()).await;
    if verb == "busy" {
        if let Some(why) = why { println!("{}", why.text()); }
        return i32::from(why.is_none());
    }
    let start = tokio::time::Instant::now();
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

/// logind's lock against restart, power off and sleep; gone when the file is closed.
async fn hold(bus: &Bus) -> Option<OwnedFd> {
    bus.call(LOGIN, "Inhibit", &("shutdown:sleep", "Luma", "A call is running", "block"), 10, true).await
        .map_err(|error| eprintln!("<4>luma-call-guard: no lock from logind: {error}")).ok()
}

/// UPower turns off once when the battery is empty, and the lock refused that. Do it now that the call is over.
async fn empty_battery(bus: &Bus) {
    let level = bus.get::<u32>(BATTERY, "WarningLevel").await.unwrap_or(0);
    if level == LEVEL_ACTION {
        eprintln!("<4>luma-call-guard: the battery is empty and the call is over: powering off");
        let _ = bus.call::<_, ()>(LOGIN, "PowerOff", &(false,), 25, true).await;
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
    let mut lock: Option<OwnedFd> = None;
    loop {
        let why = ask(Some(&bus)).await;
        // The lock is for the call itself; the 15 minutes after an emergency call don't keep anybody from
        // turning the phone off or letting it sleep.
        if matches!(why, Some(Why::Call)) || (lock.is_some() && why == Some(Why::Unknown)) {
            if lock.is_none() { lock = hold(&bus).await; }
        } else if lock.take().is_some() {
            empty_battery(&bus).await;
        }
        let again = async {
            match why {
                Some(Why::Call | Why::Unknown) => tokio::time::sleep(Duration::from_secs(15)).await,
                _ => std::future::pending().await,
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

    fn call(started: bool, emergency: bool) -> Option<Vec<Call>> { Some(vec![Call { id: "1".into(), started, emergency }]) }
    fn none() -> Option<Vec<Call>> { Some(vec![]) }

    #[test]
    fn a_call_waits_and_its_end_frees() {
        let mut known = Known::default();
        assert_eq!(known.learn(none(), 10.0), None);
        assert_eq!(known.learn(call(true, false), 20.0), Some(Why::Call));
        assert_eq!(known.learn(call(true, false), 90_000.0), Some(Why::Call));      // a day-long call is a call
        assert_eq!(known.learn(none(), 90_001.0), None);
    }

    #[test]
    fn an_emergency_call_waits_for_a_call_back() {
        let mut known = Known::default();
        assert_eq!(known.learn(call(true, true), 100.0), Some(Why::Call));
        assert_eq!(known.learn(none(), 200.0), Some(Why::Callback));
        assert_eq!(known.learn(none(), 999.0), Some(Why::Callback));
        assert_eq!(known.learn(none(), 1000.0), None);
    }

    #[test]
    fn silence_is_a_call_for_a_limited_time() {
        let mut known = Known::default();
        assert_eq!(known.learn(None, 10.0), Some(Why::Unknown));
        assert_eq!(known.learn(None, 129.0), Some(Why::Unknown));
        assert_eq!(known.learn(None, 131.0), None);
        assert_eq!(known.learn(None, 5000.0), None);                                // it doesn't start again by itself
        known.learn(call(true, false), 6000.0);
        assert_eq!(known.learn(None, 6100.0), Some(Why::Unknown));
        assert_eq!(known.learn(None, 6900.0), Some(Why::Unknown));
        assert_eq!(known.learn(None, 7001.0), None);
        known.learn(call(true, true), 8000.0);                                      // silence after an emergency call
        assert_eq!(known.learn(None, 8700.0), Some(Why::Unknown));
        assert_eq!(known.learn(None, 9700.0), None);
    }

    #[test]
    fn a_call_nobody_starts_is_none() {
        let mut known = Known::default();
        assert_eq!(known.learn(call(false, true), 10.0), Some(Why::Call));
        assert_eq!(known.learn(call(false, false), 129.0), Some(Why::Call));
        known.emergency = None;
        assert_eq!(known.learn(call(false, false), 131.0), None);
    }

    #[test]
    fn short_numbers() {
        for number in ["112", "1-1-2", "+112", "+48112", "08", "1669", "10111", "+2710111"] { assert!(short(number), "{number}"); }
        for number in ["5550100", "+15550100", "+48 555 010 0"] { assert!(!short(number), "{number}"); }
    }

    #[test]
    fn every_rule_can_be_built() { assert_eq!(rules().unwrap().len(), 7); }
}
