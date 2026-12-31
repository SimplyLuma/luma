// SPDX-License-Identifier: MPL-2.0
//! luma-vitals-power-guard: no Performance power mode left running on battery.
//!
//! Measured on a ThinkPad X1 (ADR-046 §5): the Performance profile, chosen while plugged in, stayed on after the
//! charger came out and across reboots, pinning every core to its performance settings on battery.
//!
//! When the machine starts running on battery and the profile is Performance, it switches to Balanced. When power
//! returns it puts back the profile the person chose on mains power. It never lowers the profile while the machine is
//! plugged in.
//!
//! - It only switches through the power-profiles D-Bus API, so the Quick Options toggle and everything else that reads
//!   the profile keep showing the truth.
//! - The choice made on mains power is remembered here, because tuned-ppd saves its own state the moment the profile
//!   changes, the guard's own Balanced included, and would otherwise hand that back after a restart.
//! - A profile the person picks while on battery is respected until the next time the machine is plugged in.
//! - Holds (an application asking for a profile for a while) are not a choice and are never overridden.
//! - Every switch, and every choice it records, is logged to Vitals: `journalctl -t luma-vitals
//!   LUMA_VITALS_KIND=power-profile`.
//!
//! It also keeps the battery floor while plugged in. UPower takes its critical action only on battery: a charger that
//! gives less than the machine draws counts as mains power, so the battery runs flat and the machine loses power
//! without shutting down. Measured on a Fairphone 6 on a laptop's USB port (2026-11-22): 5-9 W drawn against 2.5 W
//! supplied, 69 brownouts in one night. When every system battery is at 2% or less and discharging, on mains power,
//! for a minute, the guard powers off cleanly (logind PowerOff). A phone then comes back in charger mode
//! (luma-charger.target) and charges.
//!
//! UPower also says 0% and "empty" for a battery whose level the kernel can't read, such as a fuel gauge that lost its
//! model. The floor leaves those alone: at 0% it asks the kernel whether there is a level at all.
use crate::bus::{Bus, Target, PROPERTIES};
use crate::journal::{json as spaced, Log};
use futures_util::stream::{select_all, StreamExt};
use serde_json::{json, Value};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::time::Duration;
use tokio::time::Instant;
use zbus::zvariant::{OwnedObjectPath, OwnedValue, Value as Variant};

const LOG: Log = Log { unit: "luma-vitals-power-guard.service" };
/// What the guard steps Performance down to on battery.
const ON_BATTERY: &str = "balanced";
/// An echo of the guard's own switch that arrives later than this is not one.
const ECHO: Duration = Duration::from_secs(10);

const UPOWER: Target = Target { name: "org.freedesktop.UPower", path: "/org/freedesktop/UPower", interface: "org.freedesktop.UPower" };
/// Both names are served by tuned-ppd and power-profiles-daemon with one shared state; the first one present is used.
const PROFILES: [Target; 2] = [
    Target { name: "org.freedesktop.UPower.PowerProfiles", path: "/org/freedesktop/UPower/PowerProfiles", interface: "org.freedesktop.UPower.PowerProfiles" },
    Target { name: "net.hadess.PowerProfiles", path: "/net/hadess/PowerProfiles", interface: "net.hadess.PowerProfiles" },
];
const LOGIN: Target = Target { name: "org.freedesktop.login1", path: "/org/freedesktop/login1", interface: "org.freedesktop.login1.Manager" };
const DEVICE: &str = "org.freedesktop.UPower.Device";
/// The battery floor on mains power: UPower's own PercentageAction default.
const FLOOR_PERCENT: f64 = 2.0;
/// UPower device Type and State values.
const TYPE_BATTERY: u32 = 2;
const CHARGING: u32 = 1;
const DISCHARGING: u32 = 2;
const EMPTY: u32 = 3;

/// Only ever compared: higher means more power. None for a profile the guard doesn't know.
fn rank(profile: &str) -> Option<u8> {
    ["power-saver", "balanced", "performance"].iter().position(|p| *p == profile).map(|p| p as u8)
}

fn event(priority: u8, message: &str, details: Value) { LOG.event(priority, "power-profile", message, details) }

/// Whether a 0% from UPower is a reading and not a missing one.
fn level_known(supplies: &Path, native_path: &str, percentage: f64) -> bool {
    percentage > 0.0 || Path::new(native_path).file_name().is_some_and(|name| {
        ["capacity", "energy_now", "charge_now"].iter().any(|level| {
            std::fs::read_to_string(supplies.join(name).join(level)).is_ok_and(|text| text.trim().parse::<f64>().is_ok())
        })
    })
}

/// What survives a restart.
#[derive(Clone, Debug, Default, PartialEq)]
struct State {
    /// The profile the person last chose on mains power.
    ac_choice: Option<String>,
    /// The power state the guard last acted on (None: never).
    on_battery: Option<bool>,
    /// The guard stepped Performance down during this battery run.
    lowered: bool,
    /// The person picked a profile during this battery run.
    battery_choice: bool,
}

impl State {
    fn read(path: &Path) -> State {
        let saved: Value = std::fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or(Value::Null);
        State {
            ac_choice: saved["ac_choice"].as_str().filter(|p| rank(p).is_some()).map(str::to_string),
            on_battery: saved["on_battery"].as_bool(),
            lowered: saved["lowered"].as_bool().unwrap_or(false),
            battery_choice: saved["battery_choice"].as_bool().unwrap_or(false),
        }
    }

    fn write(&self, path: &Path) -> std::io::Result<()> {
        let folder = path.parent().unwrap_or(Path::new("."));
        std::fs::create_dir_all(folder)?;
        let new = folder.join(format!(".power-guard.{}", std::process::id()));
        let _ = std::fs::remove_file(&new);
        let mut out = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
        out.write_all(spaced(&json!({"ac_choice": self.ac_choice, "on_battery": self.on_battery, "lowered": self.lowered,
            "battery_choice": self.battery_choice})).as_bytes())?;
        out.sync_all()?;
        std::fs::rename(new, path)
    }
}

/// A switch the policy asks for: the profile and why.
#[derive(Debug, PartialEq)]
struct Switch { profile: String, reason: &'static str }

/// The whole policy, without the bus: facts in, at most one switch out.
struct Guard {
    path: PathBuf,
    state: State,
    pending: Option<(String, Instant)>,
    /// A hold was in force at the last look, and the profile in force before it.
    held: bool,
    unheld: Option<String>,
}

impl Guard {
    fn new(path: PathBuf) -> Guard {
        Guard { state: State::read(&path), path, pending: None, held: false, unheld: None }
    }

    fn save(&self) {
        if let Err(error) = self.state.write(&self.path) {
            event(3, &format!("The power mode choice could not be saved: {error}"), json!({}));
        }
    }

    /// The profile changed on the bus: the guard's own echo, a hold, or the person.
    fn profile_changed(&mut self, active: &str, holds: bool) {
        let was_held = std::mem::replace(&mut self.held, holds);
        if holds { return; }
        let before_hold = self.unheld.replace(active.to_string());
        if let Some((profile, when)) = self.pending.take() {
            if profile == active && when.elapsed() < ECHO { return; }
        }
        if rank(active).is_none() { return; }
        // A hold released: back to what was there, nobody chose it.
        if was_held && before_hold.as_deref() == Some(active) { return; }
        // The profile service handing back the guard's own Balanced (a hold released, or it restarted) is not the
        // person choosing it.
        if self.state.lowered && active == ON_BATTERY { return; }
        if self.state.on_battery == Some(true) {
            self.state.battery_choice = true;
            self.state.lowered = false;
            event(5, &format!("Power mode {active} chosen on battery; kept until the computer is plugged in"),
                json!({"profile": active, "on_battery": true, "reason": "chosen"}));
        } else {
            if self.state.ac_choice.as_deref() == Some(active) && !self.state.lowered { return; }
            self.state.ac_choice = Some(active.to_string());
            self.state.lowered = false;
            event(5, &format!("Power mode {active} chosen on mains power; restored whenever power returns"),
                json!({"profile": active, "on_battery": false, "reason": "chosen"}));
        }
        self.save();
    }

    /// Bring the profile in line with the power state (start, plug event, resume).
    fn evaluate(&mut self, on_battery: bool, active: &str, holds: bool, why: &str) -> Option<Switch> {
        self.held = holds;
        if !holds { self.unheld = Some(active.to_string()); }
        let now = rank(active)?;
        let mut dirty = false;
        // Coming back to mains after the guard stepped down, or after the person picked a profile for the battery run:
        // the mains choice comes back.
        let restore = self.state.lowered || (!on_battery && self.state.on_battery == Some(true) && self.state.battery_choice);
        if self.state.on_battery != Some(on_battery) {
            // A plug event, including one missed while suspended or stopped: a choice made during the last battery run
            // no longer holds.
            self.state.on_battery = Some(on_battery);
            self.state.battery_choice = false;
            event(6, &format!("{} ({why})", if on_battery { "On battery" } else { "On mains power" }),
                json!({"on_battery": on_battery, "profile": active, "reason": why}));
            dirty = true;
        }
        if !on_battery && !self.state.lowered && self.state.ac_choice.is_none() {
            self.state.ac_choice = Some(active.to_string());  // first start: what is in force is the choice
            dirty = true;
        }
        if dirty { self.save(); }
        if holds { return None; }
        if on_battery {
            if active != "performance" || self.state.battery_choice { return None; }
            // Performance in force when power went is the choice to come back to.
            if !self.state.lowered { self.state.ac_choice = Some(active.to_string()); }
            self.state.lowered = true;
            self.save();
            return Some(Switch { profile: ON_BATTERY.into(), reason: "running on battery" });
        }
        let target = self.state.ac_choice.clone();
        if self.state.lowered {
            self.state.lowered = false;
            self.save();
        }
        let target = target.filter(|t| restore && t != active)?;
        if rank(&target)? < now {
            // Never lower the profile on mains power.
            event(6, &format!("Kept power mode {active} on mains power rather than lowering it to {target}"),
                json!({"profile": active, "remembered": target, "reason": "never-lower-on-mains"}));
            return None;
        }
        Some(Switch { profile: target, reason: "power returned; restoring the person's choice" })
    }
}

/// A battery: its percentage and UPower state.
type Level = (f64, u32);

/// Power off cleanly when the battery runs flat on a charger too weak for the load. On battery UPower's
/// CriticalPowerAction applies, so the floor stays out of it.
struct Floor { since: Option<Instant>, wait: Duration }

impl Floor {
    fn at(on_battery: bool, batteries: &[Level]) -> bool {
        !on_battery && !batteries.is_empty() && batteries.iter().all(|b| b.0 <= FLOOR_PERCENT && b.1 != CHARGING)
            && batteries.iter().any(|b| matches!(b.1, DISCHARGING | EMPTY))
    }

    /// Whether to power off now.
    fn observe(&mut self, on_battery: bool, batteries: &[Level]) -> bool {
        if !Floor::at(on_battery, batteries) {
            if self.since.take().is_some() { LOG.event(6, "battery-floor", "Battery off the floor", json!({"batteries": batteries})); }
            return false;
        }
        let since = *self.since.get_or_insert_with(|| {
            let top = batteries.iter().map(|b| b.0).fold(0.0, f64::max);
            LOG.event(4, "battery-floor", &format!("Battery at {top:.0}% and discharging on mains power; powering off in {:.0} s unless it starts charging",
                self.wait.as_secs_f64()), json!({"batteries": batteries}));
            Instant::now()
        });
        since.elapsed() >= self.wait
    }
}

struct Service { bus: Bus, guard: Guard, floor: Floor, floor_timer: Option<Instant>, supplies: PathBuf, powering_off: bool }

impl Service {
    /// The profile service there is, and the profile in force.
    async fn profiles(&self) -> Option<(Target<'static>, String)> {
        for target in PROFILES {
            if let Ok(active) = self.bus.get::<String>(target, "ActiveProfile").await { return Some((target, active)); }
        }
        None
    }

    async fn sync(&mut self, why: &str, changed: bool) {
        let Some((target, active)) = self.profiles().await else { return };
        let Ok(on_battery) = self.bus.get::<bool>(UPOWER, "OnBattery").await else { return };
        // A list of holds (a{sv}s); only whether there is one matters.
        let Ok(holds) = self.bus.get::<OwnedValue>(target, "ActiveProfileHolds").await else { return };
        let holds = matches!(&*holds, Variant::Array(list) if !list.is_empty());
        LOG.event(7, "power-profile", &format!("Checked ({why})"),
            json!({"on_battery": on_battery, "profile": active, "holds": holds, "reason": why}));
        if changed { self.guard.profile_changed(&active, holds); }
        let Some(Switch { profile, reason }) = self.guard.evaluate(on_battery, &active, holds, why) else { return };
        self.guard.pending = Some((profile.clone(), Instant::now()));
        let set = self.bus.call::<_, ()>(Target { interface: PROPERTIES, ..target }, "Set",
            &(target.interface, "ActiveProfile", Variant::from(profile.as_str())), 5, false).await;
        match set {
            Ok(()) => event(5, &format!("Power mode {active} → {profile}: {reason}"),
                json!({"profile": profile, "previous": active, "on_battery": on_battery, "reason": reason})),
            Err(error) => {
                self.guard.pending = None;
                event(3, &format!("Could not switch the power mode to {profile}: {reason} ({error})"),
                    json!({"profile": profile, "previous": active}));
            }
        }
    }

    async fn batteries(&self) -> zbus::Result<Vec<Level>> {
        let mut found = Vec::new();
        for device in self.bus.call::<_, Vec<OwnedObjectPath>>(UPOWER, "EnumerateDevices", &(), 5, false).await? {
            let device = Target { path: device.as_str(), interface: DEVICE, ..UPOWER };
            if self.bus.get::<u32>(device, "Type").await? != TYPE_BATTERY || !self.bus.get::<bool>(device, "PowerSupply").await?
                || !self.bus.get::<bool>(device, "IsPresent").await? { continue; }
            let percentage: f64 = self.bus.get(device, "Percentage").await?;
            // One unknown level: no verdict on the whole machine.
            if !level_known(&self.supplies, &self.bus.get::<String>(device, "NativePath").await?, percentage) { return Ok(vec![]); }
            found.push((percentage, self.bus.get(device, "State").await?));
        }
        Ok(found)
    }

    async fn check_floor(&mut self, why: &str) {
        self.floor_timer = None;
        if self.powering_off { return; }
        let Ok(on_battery) = self.bus.get::<bool>(UPOWER, "OnBattery").await else { return };
        let Ok(batteries) = self.batteries().await else { return };
        if self.floor.observe(on_battery, &batteries) {
            if crate::calls::hold_on(&self.bus).await {
                // The call gets what is left of the battery, and so does a call back from an emergency centre.
                self.floor_timer = Some(Instant::now() + Duration::from_secs(15));
                return;
            }
            self.powering_off = true;
            LOG.event(2, "battery-floor", "Battery empty on a charger that cannot keep up: powering off",
                json!({"batteries": batteries, "reason": why}));
            if let Err(error) = self.bus.call::<_, ()>(LOGIN, "PowerOff", &(false,), 25, true).await {
                self.powering_off = false;
                LOG.event(3, "battery-floor", &format!("Powering off failed: {error}"), json!({}));
            }
        } else if let Some(since) = self.floor.since {
            // Look again when the minute is up, whether or not UPower reports.
            self.floor_timer = Some((since + self.floor.wait).max(Instant::now()) + Duration::from_secs(1));
        }
    }

    async fn heard(&mut self, message: zbus::Message) {
        let header = message.header();
        let member = header.member().map(|m| m.as_str().to_string()).unwrap_or_default();
        let body = message.body();
        match member.as_str() {
            "PrepareForSleep" => if body.deserialize::<bool>() == Ok(false) { self.sync("resumed", false).await; },
            // The profile service or UPower (re)starting is when a stale profile appears.
            "NameOwnerChanged" => {
                let Ok((name, _, new)) = body.deserialize::<(String, String, String)>() else { return };
                if !new.is_empty() { self.appeared(&name).await; }
            }
            "PropertiesChanged" => {
                let Ok((interface, changed, _)) = body.deserialize::<(String, std::collections::HashMap<String, OwnedValue>, Vec<String>)>() else { return };
                let any = |names: &[&str]| names.iter().any(|n| changed.contains_key(*n));
                if interface == UPOWER.interface {
                    if any(&["OnBattery"]) {
                        self.sync("power source changed", false).await;
                        self.check_floor("power source changed").await;
                    }
                } else if interface == DEVICE {
                    if any(&["Percentage", "State", "IsPresent"]) { self.check_floor("battery changed").await; }
                } else if any(&["ActiveProfile", "ActiveProfileHolds"]) {
                    self.sync("profile changed", true).await;
                }
            }
            _ => {}
        }
    }

    async fn appeared(&mut self, name: &str) {
        self.sync(&format!("{name} appeared"), false).await;
        if name == UPOWER.name { self.check_floor("UPower appeared").await; }
    }
}

fn rules() -> zbus::Result<Vec<zbus::MatchRule<'static>>> {
    let signal = || zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal);
    let properties = |of: &'static str| signal().interface(PROPERTIES)?.member("PropertiesChanged")?.arg(0, of);
    let mut rules = vec![
        properties(UPOWER.interface)?.sender(UPOWER.name)?.path(UPOWER.path)?.build(),
        properties(DEVICE)?.sender(UPOWER.name)?.build(),
        signal().sender(LOGIN.name)?.interface(LOGIN.interface)?.member("PrepareForSleep")?.path(LOGIN.path)?.build(),
    ];
    for of in PROFILES { rules.push(properties(of.interface)?.sender(of.name)?.path(of.path)?.build()); }
    for name in [UPOWER.name, PROFILES[0].name, PROFILES[1].name] {
        rules.push(signal().sender("org.freedesktop.DBus")?.interface("org.freedesktop.DBus")?.member("NameOwnerChanged")?.arg(0, name)?.build());
    }
    Ok(rules)
}

fn state_path() -> PathBuf {
    let folders = std::env::var("STATE_DIRECTORY").unwrap_or_else(|_| "/var/lib/luma-vitals-power-guard".into());
    Path::new(folders.split(':').next().unwrap_or_default()).join("state.json")
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    use tokio::signal::unix::{signal, SignalKind};
    let (mut term, mut interrupt) = (signal(SignalKind::terminate())?, signal(SignalKind::interrupt())?);
    let seconds = std::env::var("LUMA_POWER_GUARD_FLOOR_SECONDS").ok().and_then(|s| s.parse().ok()).unwrap_or(60.0);
    let bus = Bus::system().await?;
    let mut streams = Vec::new();
    for rule in rules()? { streams.push(bus.signals(rule).await?); }
    let mut signals = select_all(streams);
    let mut service = Service {
        guard: Guard::new(state_path()), floor: Floor { since: None, wait: Duration::from_secs_f64(seconds) }, floor_timer: None,
        supplies: std::env::var_os("LUMA_POWER_GUARD_SYSFS").map_or_else(|| "/sys/class/power_supply".into(), PathBuf::from),
        powering_off: false, bus,
    };
    let work = async {
        service.sync("started", false).await;
        for name in [UPOWER.name, PROFILES[0].name, PROFILES[1].name] {
            if service.bus.has_owner(name).await { service.appeared(name).await; }
        }
        loop {
            let timer = service.floor_timer;
            tokio::select! {
                message = signals.next() => match message {
                    Some(Ok(message)) => service.heard(message).await,
                    Some(Err(error)) => return Err(error),
                    None => return Err(zbus::Error::Failure("the system bus is gone".into())),
                },
                _ = async { tokio::time::sleep_until(timer.unwrap()).await }, if timer.is_some() => service.check_floor("battery floor timer").await,
            }
        }
    };
    tokio::select! {
        ended = work => ended.map_err(Into::into),
        _ = term.recv() => Ok(()),
        _ = interrupt.recv() => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn guard() -> (tempfile::TempDir, Guard) {
        let folder = tempfile::tempdir().unwrap();
        let guard = Guard::new(folder.path().join("state/state.json"));
        (folder, guard)
    }

    #[test]
    fn a_plug_brings_the_choice_back_and_a_restart_forgets_nothing() {
        let (_folder, mut g) = guard();
        assert_eq!(g.evaluate(false, "performance", false, "started"), None);
        assert_eq!(g.evaluate(true, "performance", false, "unplugged").unwrap().profile, "balanced");
        let mut again = Guard::new(g.path.clone());
        assert_eq!(again.state, g.state);
        assert_eq!(again.evaluate(false, "balanced", false, "plugged").unwrap().profile, "performance");
    }

    #[test]
    fn the_python_guards_state_is_read_and_nonsense_is_not() {
        let (folder, _) = guard();
        let path = folder.path().join("s.json");
        std::fs::write(&path, r#"{"ac_choice": "performance", "battery_choice": false, "lowered": true, "on_battery": true}"#).unwrap();
        assert_eq!(State::read(&path), State { ac_choice: Some("performance".into()), on_battery: Some(true), lowered: true, battery_choice: false });
        for text in ["[]", "{", r#"{"ac_choice": "turbo", "lowered": "yes"}"#] {
            std::fs::write(&path, text).unwrap();
            assert_eq!(State::read(&path), State::default(), "{text}");
        }
    }

    #[test]
    fn the_floor_needs_every_battery_flat_and_none_charging() {
        assert!(Floor::at(false, &[(2.0, DISCHARGING), (0.0, EMPTY)]));
        for (on_battery, batteries) in [(true, vec![(1.0, DISCHARGING)]), (false, vec![]), (false, vec![(1.0, DISCHARGING), (3.0, DISCHARGING)]),
            (false, vec![(1.0, DISCHARGING), (1.0, CHARGING)]), (false, vec![(1.0, 4)])] {
            assert!(!Floor::at(on_battery, &batteries), "{on_battery} {batteries:?}");
        }
    }

    #[test]
    fn every_rule_can_be_built() { assert_eq!(rules().unwrap().len(), 8); }
}
