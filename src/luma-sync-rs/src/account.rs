// SPDX-License-Identifier: Apache-2.0
//! Which Luma account's data the app holds, zone by zone, so that after a switch its writes don't reach another one's.
//!
//! It moves on only when the app calls [`crate::Store::status`] (every zone), or has fetched the zone from the start to
//! the end. What the library asks or hears by itself moves nothing.

use std::collections::HashMap;

use crate::types::Changes;

/// An account as `StatusInfo::account` has it; `None` from an older Luma, which is never sent a name.
pub(crate) type Account = Option<String>;

/// No account's value: the app holds data of two, or of nobody knows whom, so the service refuses its writes.
const MIXED: &str = "-";

#[derive(Debug, Default)]
pub(crate) struct Held {
    /// For every zone without its own. `None`: not asked yet.
    all: Option<Account>,
    /// `all` is what the app saw, not what the library asked before the app's first call.
    seen: bool,
    /// The account the service was told last, whose data it gives this connection; `None` after a question for the status.
    pub now: Option<Account>,
    zones: HashMap<String, Zone>,
}

#[derive(Debug, Default)]
struct Zone {
    held: Option<Account>,
    /// A fetch from the start that goes on with this token, and the account it is of.
    run: Option<(String, Account)>,
}

impl Held {
    pub fn of(&self, zone: &str) -> Option<Account> {
        self.zones.get(zone).and_then(|z| z.held.clone()).or_else(|| self.all.clone())
    }

    /// The app saw the status.
    pub fn saw(&mut self, account: Account) {
        (self.all, self.seen) = (Some(account), true);
        self.zones.values_mut().for_each(|zone| zone.held = None);
    }

    /// The library asked. That counts for the app only before its first call.
    pub fn first(&mut self, account: &Account) {
        self.all.get_or_insert_with(|| account.clone());
    }

    /// Whose changes the app means by `token`.
    pub fn named(&self, zone: &str, token: &str) -> Option<Account> {
        let run = self.zones.get(zone).and_then(|z| z.run.as_ref()).filter(|(next, _)| next == token);
        run.map(|(_, account)| account.clone()).or_else(|| self.of(zone))
    }

    /// The app is about to get `changes` of `account`, fetched from `token`.
    pub fn fetched(&mut self, zone: &str, token: &str, account: Account, changes: &Changes) {
        let mixed = account.is_some().then(|| MIXED.to_owned());
        let (held, seen) = (self.of(zone), self.seen);
        let zone = self.zones.entry(zone.to_owned()).or_default();
        let whole =
            token.is_empty() || zone.run.as_ref().is_some_and(|run| *run == (token.to_owned(), account.clone()));
        if whole {
            zone.run = None;
        }
        if changes.reset() {
            // A token from an earlier run of an app that never looked at the account: nobody knows whose data it has.
            if !seen && zone.held.is_none() {
                zone.held = Some(mixed);
            }
        } else if whole && changes.more {
            if held.as_ref() != Some(&account) {
                zone.held = Some(mixed);
            }
            zone.run = Some((changes.next_token.clone(), account));
        } else if whole {
            zone.held = Some(account);
        }
    }

    pub fn is_mixed(account: &Account) -> bool {
        account.as_deref() == Some(MIXED)
    }
}
