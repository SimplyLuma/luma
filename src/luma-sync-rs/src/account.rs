// SPDX-License-Identifier: Apache-2.0
//! Which Luma account's data the app holds, zone by zone, so that after a switch its writes don't reach another one's.
//!
//! It moves on only when the app calls [`crate::Store::status`] (every zone), or has read the zone from the start to the
//! end. What the library asks or hears by itself moves nothing.

use std::collections::{HashMap, HashSet};
use std::sync::{Mutex, MutexGuard, RwLock};

/// An account as `StatusInfo::account` has it; `None` from an older Luma, which is never sent a name.
pub(crate) type Account = Option<String>;

/// No account's value: the app holds data of two, or of nobody knows whom, so the service refuses its calls.
const MIXED: &str = "-";

/// One for each connection: the service knows the app's copies by it.
#[derive(Debug, Default)]
pub(crate) struct Held {
    /// The account the service was told last. Nobody names another one while a call without options relies on it.
    pub now: RwLock<Option<Account>>,
    zones: Mutex<Zones>,
}

#[derive(Debug, Default)]
struct Zones {
    /// For every zone without its own. `None`: not asked yet.
    all: Option<Account>,
    /// `all` is what the app saw, not what the library asked before the app's first call.
    seen: bool,
    own: HashMap<String, Zone>,
}

#[derive(Debug, Default)]
struct Zone {
    held: Option<Account>,
    /// Reads from the start that aren't at the end yet: whose data, and where they go on ([`Held::read`]'s `next`).
    run: Option<(Account, HashSet<String>)>,
}

fn is_mixed(account: &Account) -> bool {
    account.as_deref() == Some(MIXED)
}

impl Zones {
    fn of(&self, zone: &str) -> Option<Account> {
        self.own.get(zone).and_then(|z| z.held.clone()).or_else(|| self.all.clone())
    }
}

impl Held {
    fn zones(&self) -> MutexGuard<'_, Zones> {
        self.zones.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Whose data the app holds; `None`: the library has to ask first.
    pub fn of(&self, zone: &str) -> Option<Account> {
        self.zones().of(zone)
    }

    /// Whose data the app means by going on at `from` (`""`: the start); `None`: whoever is signed in.
    pub fn at(&self, zone: &str, from: &str) -> Option<Account> {
        let zones = self.zones();
        let run = zones.own.get(zone).and_then(|z| z.run.as_ref()).filter(|(_, next)| next.contains(from));
        match run {
            Some((account, _)) => Some(account.clone()),
            None => zones.of(zone).filter(|account| !(from.is_empty() && is_mixed(account))),
        }
    }

    /// Whose data a read of one record is about: while the app starts over, the account's it starts over with.
    pub fn reading(&self, zone: &str) -> Option<Account> {
        let zones = self.zones();
        let run = zones.own.get(zone).and_then(|z| z.run.as_ref()).map(|(account, _)| account.clone());
        zones.of(zone).map(|held| if is_mixed(&held) { run.unwrap_or(held) } else { held })
    }

    /// The app saw the status.
    pub fn saw(&self, account: Account) {
        let mut zones = self.zones();
        (zones.all, zones.seen) = (Some(account), true);
        zones.own.values_mut().for_each(|zone| zone.held = None);
    }

    /// The library asked. That counts for the app only before its first call.
    pub fn first(&self, account: &Account) {
        self.zones().all.get_or_insert_with(|| account.clone());
    }

    /// The app is about to get a part of `account`'s data, read from `from`; it goes on at `next`, `""` at the end.
    pub fn read(&self, zone: &str, from: &str, account: Account, next: &str) {
        let mut zones = self.zones();
        let held = zones.of(zone);
        let zone = zones.own.entry(zone.to_owned()).or_default();
        let run = zone.run.take().filter(|run| run.0 == account);
        if !from.is_empty() && !run.as_ref().is_some_and(|(_, at)| at.contains(from)) {
            zone.run = run;
        } else if next.is_empty() {
            zone.held = Some(account);
        } else {
            if held.as_ref() != Some(&account) {
                zone.held = Some(account.as_ref().map(|_| MIXED.to_owned()));
            }
            let mut at = run.map(|(_, at)| at).unwrap_or_default();
            at.insert(next.to_owned());
            zone.run = Some((account, at));
        }
    }

    /// The app is about to hear that it has to start over. `refused`: what it holds is of another account than is signed
    /// in; else a token from an earlier run of an app that never looked at the account: nobody knows whose data it has.
    pub fn starts_over(&self, zone: &str, account: &Account, refused: bool) {
        let mut zones = self.zones();
        let seen = zones.seen;
        let zone = zones.own.entry(zone.to_owned()).or_default();
        if account.is_some() && (refused || (!seen && zone.held.is_none())) {
            zone.held = Some(Some(MIXED.to_owned()));
        }
        if refused {
            zone.run.take_if(|run| run.0 == *account);
        }
    }
}
