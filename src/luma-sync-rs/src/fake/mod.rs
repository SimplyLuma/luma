// SPDX-License-Identifier: Apache-2.0
//! Sync in memory, for an app's tests (cargo feature `fake`).
//!
//! A [`Fake`] holds one person's devices and the service between them. Give your code a [`Client`] instead of
//! calling [`Store::open`](crate::Store::open) inside it, and the same code runs on [`Client::portal`] in the app
//! and on [`FakeDevice::client`] in a test. Nothing here touches a bus or waits: writes are answered at once, they
//! reach the other devices when the test calls [`FakeDevice::sync`], and time moves only with [`Fake::advance`].
//!
//! ```
//! use luma_sync::{fake::Fake, DeviceClass, OnConflict, Outcome, Put};
//!
//! let fake = Fake::new();
//! let (tv, laptop) = (fake.device("Living room TV", DeviceClass::Tv), fake.device("Laptop", DeviceClass::Computer));
//! let (on_tv, on_laptop) = (tv.client().store("saves")?, laptop.client().store("saves")?);
//!
//! // Both write a new record before they hear of each other: nothing is lost.
//! on_tv.put(&[Put { name: "slot1", value: b"level 3", base: "" }], OnConflict::KeepBoth)?;
//! let written = on_laptop.put(&[Put { name: "slot1", value: b"level 4", base: "" }], OnConflict::KeepBoth)?;
//! assert_eq!(written[0].outcome, Outcome::Saved);
//! fake.sync_all();
//!
//! let record = on_tv.get("slot1")?.expect("slot1");
//! assert_eq!(record.value, b"level 4");
//! assert_eq!(record.siblings[0].writer.as_ref().expect("writer").name, "Living room TV");
//! # Ok::<(), luma_sync::Error>(())
//! ```
//!
//! ## What it keeps to
//!
//! The service's rules for statuses, outcomes, versions and siblings, queued, held and local writes, deletes,
//! change tokens, leases, assets, zones, and which connection hears which event. A test may rely on the order of
//! versions and on the times: they come from the fake's own clock.
//!
//! ## What it leaves out
//!
//! - Quotas and rate limits, except the number of zones, versions, leases and assets. Use [`FakeDevice::fail_next`]
//!   with [`ErrorKind::Quota`](crate::ErrorKind::Quota) or [`ErrorKind::RateLimited`](crate::ErrorKind::RateLimited).
//!   [`Usage`] counts plain bytes, without the padding the service adds.
//! - Devices whose clocks disagree.
//! - Whether an asset's descriptor is sealed or on FUSE. A regular file is taken as it is, into memory.
//! - Restoring a deleted zone, and metered connections.
//! - Real time: [`Client::with_timeout`] changes nothing here. Use [`FakeDevice::time_out_next`].

mod rules;
mod world;

use std::os::fd::BorrowedFd;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use crate::client::{Backend, Client, Delete, LeftOut, OtherState, Put};
use crate::error::{Error, ErrorKind, Result};
use crate::signals::{Mailbox, Signals};
use crate::types::*;
use world::{Fault, Subscription, World};

type Shared = Arc<Mutex<World>>;

fn lock(world: &Shared) -> MutexGuard<'_, World> {
    world.lock().unwrap_or_else(|e| e.into_inner())
}

/// One person's Sync: their devices and what is between them.
#[derive(Clone, Default)]
pub struct Fake {
    world: Shared,
}

impl Fake {
    /// No device yet, every zone label approved.
    pub fn new() -> Fake {
        Fake::default()
    }

    /// Adds a device on which the app is installed, approved and allowed to sync ([`Status::Available`]).
    pub fn device(&self, name: &str, class: DeviceClass) -> FakeDevice {
        FakeDevice { world: self.world.clone(), index: lock(&self.world).add_device(name, class) }
    }

    /// Moves the clock: leases run out, and a device that hasn't synced for 10 minutes is "offline".
    pub fn advance(&self, time: Duration) {
        lock(&self.world).advance(time);
    }

    /// Syncs every device until nothing moves any more.
    pub fn sync_all(&self) {
        lock(&self.world).sync_all();
    }

    /// The zone labels Luma approved. Any other label is [`Status::NotApproved`] from now on.
    pub fn set_labels(&self, labels: &[&str]) {
        lock(&self.world).labels = Some(labels.iter().map(|l| (*l).to_owned()).collect());
    }
}

impl std::fmt::Debug for Fake {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Fake").finish_non_exhaustive()
    }
}

/// One of the person's devices in a [`Fake`].
#[derive(Clone)]
pub struct FakeDevice {
    world: Shared,
    index: usize,
}

impl FakeDevice {
    /// The app on this device. Each call is another copy of the app with its own connection: one copy hears
    /// [`Event::Changed`] for what the other writes. Clone a client for more of the same copy.
    pub fn client(&self) -> Client {
        let connection = lock(&self.world).connect();
        Client::new(Arc::new(App { world: self.world.clone(), device: self.index, connection }))
    }

    /// One sync cycle of this device: it fetches what others sent, then sends what waits here.
    pub fn sync(&self) {
        lock(&self.world).sync(self.index);
    }

    /// Changes the app's status here and sends [`Event::StatusChanged`]. What it means for writes already waiting
    /// happens in the next [`sync`](FakeDevice::sync), as on a device.
    ///
    /// [`Status::Unavailable`] takes the portal away without a signal. Any status after it brings the portal back,
    /// as [`restart_portal`](FakeDevice::restart_portal) does.
    pub fn set_status(&self, status: Status) {
        lock(&self.world).set_status(self.index, status);
    }

    /// The next call on this device fails with `error` and does nothing. Several wait in line.
    pub fn fail_next(&self, error: Error) {
        lock(&self.world).devices[self.index].faults.push_back(Fault::Fail(error));
    }

    /// The next call on this device is done, but the app gets [`ErrorKind::TimedOut`](crate::ErrorKind::TimedOut).
    pub fn time_out_next(&self) {
        lock(&self.world).devices[self.index].faults.push_back(Fault::TimeOut);
    }

    /// The portal stopped and came back: subscribers get their status and [`Event::Changed`] with `missed`.
    pub fn restart_portal(&self) {
        lock(&self.world).portal_is_back(self.index);
    }

    /// Another Luma account signs in on this device, named as the test likes (every device begins with `""`). It has
    /// its own data, its own writes waiting and its own devices; signing in to the first again brings its back.
    ///
    /// Subscribers get [`Event::StatusChanged`] and [`Event::Changed`] with `reset`. As on a device, until a client
    /// asks for the status its other calls fail with [`ErrorKind::Failed`](crate::ErrorKind::Failed), and
    /// `fetch_changes` answers no records, an empty token and `more`, and fails when it is asked from `""` again.
    pub fn sign_in(&self, account: &str) {
        lock(&self.world).sign_in(self.index, account);
    }

    /// The Sync service stopped and came back, as with an update: subscribers get [`Event::Changed`] with `reset` and
    /// their status. It no longer knows which versions it has given the app.
    pub fn restart_service(&self) {
        lock(&self.world).service_is_back(self.index);
    }

    /// A state of the app from another device waits to be merged here ([`Client::other_state`]); `None`: no longer.
    /// `path` is a folder the test made.
    pub fn set_other_state(&self, other: Option<OtherState>) {
        lock(&self.world).folders.entry(self.index).or_default().0 = other;
    }

    /// The files of the app's folder that only another device has ([`Client::left_out`]).
    pub fn set_left_out(&self, files: Vec<LeftOut>) {
        lock(&self.world).folders.entry(self.index).or_default().2 = files;
    }

    /// What the app last named with [`Client::set_device_files`] on this device.
    pub fn device_files(&self) -> Vec<String> {
        lock(&self.world).folders.entry(self.index).or_default().1.clone()
    }

    /// This device lost its copy of the data, with the writes that hadn't left. Tokens from before start over.
    pub fn lose_store(&self) {
        lock(&self.world).lose_store(self.index);
    }
}

impl std::fmt::Debug for FakeDevice {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FakeDevice").finish_non_exhaustive()
    }
}

/// One connection of the app on one device.
#[derive(Clone)]
struct App {
    world: Shared,
    device: usize,
    connection: u64,
}

impl App {
    fn call<T>(&self, work: impl FnOnce(&mut World) -> Result<T>) -> Result<T> {
        let mut world = lock(&self.world);
        world.mount(self.device);
        let device = &mut world.devices[self.device];
        match device.faults.pop_front() {
            Some(Fault::Fail(error)) => Err(error),
            fault => {
                let answer = match device.status {
                    Status::Unavailable => Err(Error::unavailable()),
                    _ => work(&mut world),
                };
                fault.map_or(answer, |_| Err(Error::timed_out()))
            }
        }
    }

    /// A call on the app's data, which an app nobody can verify doesn't have.
    fn data<T>(&self, work: impl FnOnce(&mut World) -> Result<T>) -> Result<T> {
        self.call(|world| {
            world.check_verified(self.device)?;
            world.check_account(self.device, self.connection)?;
            work(world)
        })
    }

    /// A call whose answer gives the app records: from then on this connection may resolve over them.
    fn records<T>(
        &self,
        zone: &str,
        work: impl FnOnce(&mut World) -> Result<T>,
        given: impl FnOnce(&T) -> Vec<&Record>,
    ) -> Result<T> {
        let answer = self.data(work)?;
        let mut world = lock(&self.world);
        for record in given(&answer) {
            world.note_given(self.device, self.connection, zone, record);
        }
        Ok(answer)
    }

    fn results(
        &self,
        zone: &str,
        work: impl FnOnce(&mut World) -> Result<Vec<WriteResult>>,
    ) -> Result<Vec<WriteResult>> {
        self.records(zone, work, |results| results.iter().map(|r| &r.record).collect())
    }

    fn result(&self, zone: &str, work: impl FnOnce(&mut World) -> Result<WriteResult>) -> Result<WriteResult> {
        self.records(zone, work, |result| vec![&result.record])
    }
}

impl Backend for App {
    fn with_timeout(&self, _: Duration) -> Arc<dyn Backend> {
        Arc::new(self.clone())
    }

    fn status(&self, zone: &str) -> Result<StatusInfo> {
        self.call(|w| {
            w.told(self.device, self.connection);
            Ok(w.status(self.device, Some(zone)))
        })
    }

    fn put(&self, zone: &str, records: &[Put<'_>], on_conflict: OnConflict) -> Result<Vec<WriteResult>> {
        self.results(zone, |w| w.put(self.device, self.connection, zone, records, on_conflict))
    }

    fn delete(&self, zone: &str, records: &[Delete<'_>]) -> Result<Vec<WriteResult>> {
        self.results(zone, |w| w.delete(self.device, self.connection, zone, records))
    }

    fn get(&self, zone: &str, name: &str) -> Result<Option<Record>> {
        self.records(zone, |w| Ok(w.get(self.device, zone, name)), |record| record.iter().collect())
    }

    fn list(&self, zone: &str, after: &str, limit: u32) -> Result<Page> {
        self.records(zone, |w| Ok(w.list(self.device, zone, after, limit)), |page| page.records.iter().collect())
    }

    fn fetch_changes(&self, zone: &str, token: &str, limit: u32) -> Result<Changes> {
        let reset = self.call(|w| w.starts_over(self.device, self.connection, token));
        match reset {
            Ok(true) => return Ok(Changes { more: true, ..Changes::default() }),
            Ok(false) => {}
            Err(error) => return Err(error),
        }
        let fetch = |w: &mut World| w.fetch_changes(self.device, self.connection, zone, token, limit);
        self.records(zone, fetch, |changes| changes.records.iter().collect())
    }

    fn put_asset(
        &self,
        zone: &str,
        record: &str,
        name: &str,
        file: BorrowedFd<'_>,
        base: &str,
        on_demand: bool,
    ) -> Result<WriteResult> {
        self.result(zone, |w| w.put_asset(self.device, self.connection, zone, (record, name), file, base, on_demand))
    }

    fn remove_asset(&self, zone: &str, record: &str, name: &str, base: &str) -> Result<WriteResult> {
        self.result(zone, |w| w.remove_asset(self.device, self.connection, zone, record, name, base))
    }

    fn open_asset(&self, zone: &str, record: &str, name: &str, version: &str) -> Result<AssetState> {
        self.data(|w| w.open_asset(self.device, zone, record, name, version))
    }

    fn request_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply> {
        self.data(|w| w.request_asset(self.device, zone, record, name))
    }

    fn pin_asset(&self, zone: &str, record: &str, name: &str, pinned: bool) -> Result<AssetReply> {
        self.data(|w| Ok(w.pin_asset(self.device, zone, record, name, pinned)))
    }

    fn evict_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply> {
        self.data(|w| Ok(w.evict_asset(self.device, zone, record, name)))
    }

    fn lease(&self, zone: &str, record: &str, seconds: u32, take_over: bool) -> Result<Lease> {
        self.data(|w| w.lease(self.device, zone, record, seconds, take_over))
    }

    fn release(&self, zone: &str, record: &str) -> Result<Lease> {
        self.data(|w| w.release(self.device, zone, record))
    }

    fn get_lease(&self, zone: &str, record: &str) -> Result<Lease> {
        self.data(|w| Ok(w.lease_out(self.device, zone, record)))
    }

    fn resolve_siblings(&self, zone: &str, record: &str, keep: &str) -> Result<WriteResult> {
        self.result(zone, |w| w.resolve_siblings(self.device, self.connection, zone, record, keep))
    }

    fn other_state(&self) -> Result<Option<OtherState>> {
        self.call(|w| Ok(w.folders.entry(self.device).or_default().0.clone()))
    }

    fn merged(&self, id: &str) -> Result<()> {
        self.call(|w| {
            let other = &mut w.folders.entry(self.device).or_default().0;
            if other.as_ref().is_none_or(|o| o.id != id) {
                return Err(Error::new(ErrorKind::NotFound, "That isn't the other state of this app any more."));
            }
            *other = None;
            Ok(())
        })
    }

    fn left_out(&self) -> Result<Vec<LeftOut>> {
        self.call(|w| Ok(w.folders.entry(self.device).or_default().2.clone()))
    }

    fn set_device_files(&self, globs: &[&str]) -> Result<()> {
        let bad = |g: &&str| {
            g.is_empty() || g.len() > 200 || g.trim_end_matches('/').split('/').any(|p| matches!(p, "" | "." | ".."))
        };
        if globs.len() > 64 || globs.iter().any(bad) {
            return Err(Error::new(ErrorKind::Invalid, "A device file is a path from the top of the app's folder."));
        }
        let globs = globs.iter().map(|g| (*g).to_owned()).collect();
        self.call(|w| {
            w.folders.entry(self.device).or_default().1 = globs;
            Ok(())
        })
    }

    fn delete_zone(&self, zone: &str) -> Result<()> {
        self.data(|w| w.delete_zone(self.device, self.connection, zone))
    }

    fn subscribe(&self, zones: &[&str]) -> Result<Signals> {
        self.data(|w| {
            let mailbox = Arc::new(Mailbox::default());
            let zones = zones.iter().map(|z| (*z).to_owned()).collect();
            w.subscribe(self.device, Subscription { connection: self.connection, zones, mailbox: mailbox.clone() });
            Ok(Signals::new(mailbox, None))
        })
    }
}
