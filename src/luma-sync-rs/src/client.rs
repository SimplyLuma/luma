// SPDX-License-Identifier: Apache-2.0
//! [`Client`] and [`Store`]: what an app holds, whatever answers behind them.

use std::os::fd::{AsFd, BorrowedFd};
use std::sync::Arc;
use std::time::Duration;

use crate::account::{Account, Held};
use crate::error::{Error, ErrorKind, Result};
use crate::portal::{Portal, DEFAULT_TIMEOUT};
use crate::signals::Signals;
use crate::types::*;

/// What answers a client: the portal, or the fake. Arguments are checked before they get here.
/// `account`: whose data the call is about; another one than is signed in is refused.
pub(crate) trait Backend: Send + Sync {
    fn with_timeout(&self, timeout: Duration) -> Arc<dyn Backend>;
    /// Whose data the app holds: one for the connection.
    fn held(&self) -> &Held;
    /// The library's own question whose data this is, which tells the app nothing.
    fn account(&self) -> Result<Account>;
    /// Names the account for the calls that have no options to do it in.
    fn name(&self, zone: &str, account: &str) -> Result<()>;
    fn status(&self, zone: &str) -> Result<StatusInfo>;
    fn put(
        &self,
        zone: &str,
        records: &[Put<'_>],
        on_conflict: OnConflict,
        account: Account,
    ) -> Result<Vec<WriteResult>>;
    fn delete(&self, zone: &str, records: &[Delete<'_>], account: Account) -> Result<Vec<WriteResult>>;
    fn get(&self, zone: &str, name: &str) -> Result<Option<Record>>;
    fn list(&self, zone: &str, after: &str, limit: u32) -> Result<Page>;
    fn fetch_changes(&self, zone: &str, token: &str, limit: u32, account: Account) -> Result<Changes>;
    fn put_asset(
        &self,
        zone: &str,
        asset: (&str, &str),
        file: BorrowedFd<'_>,
        base: &str,
        on_demand: bool,
        account: Account,
    ) -> Result<WriteResult>;
    fn remove_asset(&self, zone: &str, record: &str, name: &str, base: &str) -> Result<WriteResult>;
    fn open_asset(&self, zone: &str, record: &str, name: &str, version: &str) -> Result<AssetState>;
    fn request_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply>;
    fn pin_asset(&self, zone: &str, record: &str, name: &str, pinned: bool) -> Result<AssetReply>;
    fn evict_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply>;
    fn lease(&self, zone: &str, record: &str, seconds: u32, take_over: bool) -> Result<Lease>;
    fn release(&self, zone: &str, record: &str) -> Result<Lease>;
    fn get_lease(&self, zone: &str, record: &str) -> Result<Lease>;
    fn resolve_siblings(&self, zone: &str, record: &str, keep: &str) -> Result<WriteResult>;
    fn delete_zone(&self, zone: &str) -> Result<()>;
    fn subscribe(&self, zones: &[&str]) -> Result<Signals>;
}

fn check_label(label: &str) -> Result<()> {
    if is_valid_label(label) {
        return Ok(());
    }
    Err(Error::new(
        ErrorKind::Invalid,
        "A zone label is 1 to 32 of a-z, 0-9, '.', '_' and '-', starting with a letter or digit.",
    ))
}

fn check_name(name: &str) -> Result<()> {
    if name.len() > MAX_NAME_BYTES {
        return Err(Error::new(ErrorKind::TooLarge, "A name is at most 255 bytes."));
    }
    if !is_valid_name(name) {
        return Err(Error::new(ErrorKind::Invalid, "A name is 1 to 255 bytes of UTF-8 without control characters."));
    }
    Ok(())
}

/// One record to write: its name, its value and the version it was made over (`""` for a new record).
#[derive(Debug, Clone, Copy)]
pub struct Put<'a> {
    /// The record's name.
    pub name: &'a str,
    /// The new value, at most 256 KiB.
    pub value: &'a [u8],
    /// The version the value was made over, or `""` for "this record should not exist yet".
    pub base: &'a str,
}

/// One record to delete: its name and the version the delete was decided over.
#[derive(Debug, Clone, Copy)]
pub struct Delete<'a> {
    /// The record's name.
    pub name: &'a str,
    /// The version the delete was decided over. A delete on a stale base never wins, nor one of a record with a
    /// sibling this client hasn't been given.
    pub base: &'a str,
}

/// Sync for this app: opens stores and subscribes to their signals.
#[derive(Clone)]
pub struct Client {
    backend: Arc<dyn Backend>,
}

impl Client {
    #[cfg(feature = "fake")]
    pub(crate) fn new(backend: Arc<dyn Backend>) -> Client {
        Client { backend }
    }

    /// The Sync portal, with [`DEFAULT_TIMEOUT`]. Never touches the bus: the first call that needs the portal
    /// connects to it, and a call that finds no bus tries again next time.
    pub fn portal() -> Client {
        Client { backend: Arc::new(Portal { timeout: DEFAULT_TIMEOUT }) }
    }

    /// The same client with another timeout for each call; [`Store::put_asset`] gets 2 minutes more, for the copy.
    /// A call without an answer by then fails with [`ErrorKind::TimedOut`]; a write may still have happened.
    pub fn with_timeout(&self, timeout: Duration) -> Client {
        Client { backend: self.backend.with_timeout(timeout) }
    }

    /// A store for zone `zone`, a label of `[a-z0-9][a-z0-9._-]{0,31}`. A bad label fails at once with
    /// [`ErrorKind::Invalid`].
    pub fn store(&self, zone: &str) -> Result<Store> {
        check_label(zone)?;
        Ok(Store { zone: zone.to_owned(), backend: self.backend.clone() })
    }

    /// Starts receiving [`Event::Changed`] and [`Event::AssetChanged`] for `zones`, and [`Event::StatusChanged`].
    ///
    /// Signals reach only this app, and only from the portal. Fetch once from your saved token after subscribing,
    /// so nothing that changed before is missed.
    pub fn subscribe(&self, zones: &[&str]) -> Result<Signals> {
        zones.iter().try_for_each(|zone| check_label(zone))?;
        let signals = self.backend.subscribe(zones)?;
        if let Some(zone) = zones.first() {
            self.store(zone)?.held()?; // whose data it is now, before a signal can say otherwise
        }
        Ok(signals)
    }
}

impl std::fmt::Debug for Client {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Client").finish_non_exhaustive()
    }
}

/// One zone of the app's synced data.
///
/// Every call answers at once from the device: reads come from its local mirror, writes are durable on the
/// device before they return and leave when Sync can send them. Opening a store never touches the bus; the
/// first call that needs the portal connects to it.
///
/// Without the portal (another OS, an older Luma, no session bus) [`Store::status`] answers
/// [`Status::Unavailable`] and every other call fails with [`ErrorKind::Unavailable`]. Keep your own data as
/// you always would and let Sync mirror it: then the app works the same everywhere.
#[derive(Clone)]
pub struct Store {
    zone: String,
    backend: Arc<dyn Backend>,
}

impl std::fmt::Debug for Store {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Store").field("zone", &self.zone).finish_non_exhaustive()
    }
}

impl Store {
    /// A store for zone `zone` on the portal: `Client::portal().store(zone)`.
    pub fn open(zone: &str) -> Result<Store> {
        Client::portal().store(zone)
    }

    /// The zone label.
    pub fn zone(&self) -> &str {
        &self.zone
    }

    /// The store's status, this device and the app's usage. Never fails for lack of a portal: that is
    /// [`Status::Unavailable`].
    pub fn status(&self) -> Result<StatusInfo> {
        match self.backend.status(&self.zone) {
            Err(e) if e.kind() == ErrorKind::Unavailable => Ok(StatusInfo::unavailable()),
            Ok(status) => {
                self.backend.held().saw(status.account.clone());
                Ok(status)
            }
            error => error,
        }
    }

    /// The library's own question whose data this is.
    fn ask(&self) -> Result<Account> {
        let account = self.backend.account()?;
        self.backend.held().first(&account);
        Ok(account)
    }

    /// Whose data of this zone the app holds.
    fn held(&self) -> Result<Account> {
        self.backend.held().of(&self.zone).map_or_else(|| self.ask(), Ok)
    }

    /// A call that can't say whose data it is about, while the service knows that from another. With another account
    /// signed in than `account` nothing happens, and nothing is read.
    fn bound<T>(&self, account: Account, call: impl Fn() -> Result<T>) -> Result<T> {
        let Some(name) = &account else { return call() };
        let now = &self.backend.held().now;
        let answer = {
            let now = now.read().unwrap_or_else(|e| e.into_inner());
            (now.as_ref() == Some(&account)).then(&call)
        };
        match answer {
            // Not named yet, or another one was here since and perhaps this one is back.
            None => {}
            Some(Err(e)) if e.kind() == ErrorKind::AccountChanged => {}
            Some(answer) => {
                if answer.is_err() {
                    *now.write().unwrap_or_else(|e| e.into_inner()) = None; // the next call may need a new connection
                }
                return answer;
            }
        }
        let mut now = now.write().unwrap_or_else(|e| e.into_inner());
        *now = None;
        self.backend.name(&self.zone, name)?;
        *now = Some(account);
        call()
    }

    /// A call that says whose data it is about, once no call that relies on another name is under way.
    fn named<T>(&self, account: Account, call: impl FnOnce(Account) -> Result<T>) -> Result<T> {
        self.bound(account.clone(), || Ok(()))?;
        call(account)
    }

    /// A read gives nothing of another account's: what the app makes of it could be written once the first is back.
    fn read<T>(&self, read: impl Fn() -> Result<T>) -> Result<T> {
        let account = self.backend.held().reading(&self.zone);
        self.bound(account.map_or_else(|| self.ask(), Ok)?, read)
    }

    /// A part of the zone from `from` on, and where it goes on: see [`Held::read`].
    fn part<T>(
        &self,
        from: &str,
        read: impl FnOnce(Account) -> Result<T>,
        next: impl FnOnce(&T) -> Option<String>,
    ) -> Result<T> {
        let held = self.backend.held();
        let account = held.at(&self.zone, from).map_or_else(|| self.ask(), Ok)?;
        let answer = read(account.clone());
        match &answer {
            Ok(part) => match next(part) {
                Some(next) => held.read(&self.zone, from, account, &next),
                None => held.starts_over(&self.zone, &account, false),
            },
            Err(e) if e.kind() == ErrorKind::AccountChanged => held.starts_over(&self.zone, &account, true),
            Err(_) => {}
        }
        answer
    }

    /// Writes up to 100 records. Each gets its own [`WriteResult`].
    pub fn put(&self, records: &[Put<'_>], on_conflict: OnConflict) -> Result<Vec<WriteResult>> {
        if records.is_empty() {
            return Err(Error::new(ErrorKind::Invalid, "put takes at least one record."));
        }
        if records.len() > MAX_RECORDS_PER_CALL {
            return Err(Error::new(ErrorKind::TooLarge, "At most 100 records per call."));
        }
        for r in records {
            check_name(r.name)?;
            if r.value.len() > MAX_VALUE_BYTES {
                return Err(Error::new(ErrorKind::TooLarge, "A value is at most 256 KiB."));
            }
        }
        self.named(self.held()?, |account| self.backend.put(&self.zone, records, on_conflict, account))
    }

    /// Deletes up to 100 records, each with its siblings. A delete over a stale base answers [`Outcome::Conflict`]
    /// with the current record, and so does one of a record with a sibling this client hasn't been given: nothing
    /// changed, so show the record and let the person decide again.
    pub fn delete(&self, records: &[Delete<'_>]) -> Result<Vec<WriteResult>> {
        if records.is_empty() || records.len() > MAX_RECORDS_PER_CALL {
            return Err(Error::new(ErrorKind::Invalid, "delete takes 1 to 100 records."));
        }
        for r in records {
            check_name(r.name)?;
        }
        self.named(self.held()?, |account| self.backend.delete(&self.zone, records, account))
    }

    /// The current version of a record with its siblings, or `None`. Local read.
    pub fn get(&self, name: &str) -> Result<Option<Record>> {
        check_name(name)?;
        self.read(|| self.backend.get(&self.zone, name))
    }

    /// Records after `after` (`""`: from the start) in name order, at most `limit` (0: the service's default).
    /// Local read. After [`ErrorKind::AccountChanged`] start over from `""`: that gives the new account's records.
    pub fn list(&self, after: &str, limit: u32) -> Result<Page> {
        let at = |name: &str| if name.is_empty() { String::new() } else { format!("\n{name}") }; // no token is like that
        let list = |account| self.bound(account, || self.backend.list(&self.zone, after, limit));
        self.part(&at(after), list, |page| Some(at(&page.next)))
    }

    /// What changed since `token` (`""`: everything), at most `limit` records (0: the service's default of 200; it
    /// gives at most 500). The token is the app's: save `next_token` only once the records are applied, and call
    /// again while `more` is true. The app's own writes are in it too. Local read.
    pub fn fetch_changes(&self, token: &str, limit: u32) -> Result<Changes> {
        let fetch = |account| self.named(account, |a| self.backend.fetch_changes(&self.zone, token, limit, a));
        let next = |c: &Changes| (!c.reset()).then(|| if c.more { c.next_token.clone() } else { String::new() });
        match self.part(token, fetch, next) {
            Err(e) if e.kind() == ErrorKind::AccountChanged => Ok(Changes { more: true, ..Changes::default() }),
            answer => answer,
        }
    }

    /// Adds or replaces asset `name` of `record`. `file` must be a sealed memfd or a regular file outside
    /// FUSE; the service copies it, and the caller keeps its descriptor. `on_demand` makes an on-demand asset
    /// (device-held, up to 16 GB) instead of an inline one (up to 64 MiB).
    pub fn put_asset(
        &self,
        record: &str,
        name: &str,
        file: impl AsFd,
        base: &str,
        on_demand: bool,
    ) -> Result<WriteResult> {
        check_name(record)?;
        check_name(name)?;
        let (asset, file) = ((record, name), file.as_fd());
        self.named(self.held()?, |account| self.backend.put_asset(&self.zone, asset, file, base, on_demand, account))
    }

    /// Drops asset `name` of `record`. A stale base is a conflict like any write.
    pub fn remove_asset(&self, record: &str, name: &str, base: &str) -> Result<WriteResult> {
        check_name(record)?;
        check_name(name)?;
        self.bound(self.held()?, || self.backend.remove_asset(&self.zone, record, name, base))
    }

    /// Opens asset `name` of `record`. `version` `""` means the current version; it may name any live sibling.
    pub fn open_asset(&self, record: &str, name: &str, version: &str) -> Result<AssetState> {
        check_name(record)?;
        check_name(name)?;
        self.read(|| self.backend.open_asset(&self.zone, record, name, version))
    }

    /// Asks for asset `name`'s bytes: an inline asset comes with the next cycle. On-demand bytes don't move between
    /// devices yet, so the answer says where they are (at most 3 requests a day for each).
    pub fn request_asset(&self, record: &str, name: &str) -> Result<AssetReply> {
        check_name(record)?;
        check_name(name)?;
        self.read(|| self.backend.request_asset(&self.zone, record, name))
    }

    /// Keeps asset `name`'s bytes on this device, or stops doing so.
    pub fn pin_asset(&self, record: &str, name: &str, pinned: bool) -> Result<AssetReply> {
        check_name(record)?;
        check_name(name)?;
        self.bound(self.held()?, || self.backend.pin_asset(&self.zone, record, name, pinned))
    }

    /// Lets asset `name`'s bytes on this device go. The only copy never goes: it answers [`AssetPlace::Here`].
    pub fn evict_asset(&self, record: &str, name: &str) -> Result<AssetReply> {
        check_name(record)?;
        check_name(name)?;
        self.bound(self.held()?, || self.backend.evict_asset(&self.zone, record, name))
    }

    /// Marks `record` as in use on this device for `seconds` (1 to 3600), renewable. The record needn't exist. With
    /// `take_over` it takes the lease from another device. Answers who holds it; advisory, it never blocks a write.
    pub fn lease(&self, record: &str, seconds: u32, take_over: bool) -> Result<Lease> {
        check_name(record)?;
        if seconds == 0 || seconds > MAX_LEASE_SECONDS {
            return Err(Error::new(ErrorKind::Invalid, "A lease lasts 1 to 3600 seconds."));
        }
        self.bound(self.held()?, || self.backend.lease(&self.zone, record, seconds, take_over))
    }

    /// Gives up this device's lease on `record`.
    pub fn release(&self, record: &str) -> Result<Lease> {
        check_name(record)?;
        self.bound(self.held()?, || self.backend.release(&self.zone, record))
    }

    /// Reads `record`'s lease without taking it ("Playing on Living room TV"). Local read.
    pub fn get_lease(&self, record: &str) -> Result<Lease> {
        check_name(record)?;
        self.read(|| self.backend.get_lease(&self.zone, record))
    }

    /// The person chose version `keep` (the current one or a sibling). The kept content gets a new version, and the
    /// others you were given go.
    ///
    /// When `keep` was replaced, or a version came that this client hasn't been given, nothing changes and the answer
    /// is [`Outcome::Conflict`] (or [`Outcome::TooManySiblings`] for a full record) with the record as it is now: show
    /// it and let the person choose again. Reads, changes and write results all give versions; so does fetching from
    /// a token that came after them. The service forgets the first three when it restarts, so be ready for a
    /// conflict with nothing new in it.
    pub fn resolve_siblings(&self, record: &str, keep: &str) -> Result<WriteResult> {
        check_name(record)?;
        self.bound(self.held()?, || self.backend.resolve_siblings(&self.zone, record, keep))
    }

    /// Deletes this zone on every device. Settings keeps it 30 days, where the person can restore it.
    pub fn delete_zone(&self) -> Result<()> {
        self.bound(self.held()?, || self.backend.delete_zone(&self.zone))
    }

    /// Subscribes to this store's zone: see [`Client::subscribe`].
    pub fn subscribe(&self) -> Result<Signals> {
        Client { backend: self.backend.clone() }.subscribe(&[&self.zone])
    }
}
