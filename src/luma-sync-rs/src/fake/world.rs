// SPDX-License-Identifier: Apache-2.0
//! The devices, the service between them and a sync cycle: the service's `api.py`, `store.py` and `cycle.py`.

use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::fs::{File, OpenOptions};
use std::os::fd::BorrowedFd;
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use super::rules::*;
use crate::client::{Delete, Put};
use crate::error::{Error, ErrorKind, Result};
use crate::signals::Mailbox;
use crate::types::*;

/// Where the fake's clock starts.
const START_MS: i64 = 1_750_000_000_000;
const DAY_MS: i64 = 86_400_000;
const OFFLINE_AFTER_MS: i64 = 10 * 60_000;
const MAX_ZONES: usize = 16;
const MAX_LEASES: usize = 64;
const REQUESTS_A_DAY: u32 = 3;
const ANOTHER: &str = "Another Luma account is signed in on this device now.";
/// Keeps device handles apart from version ids, which count up from 1.
const HANDLES: u128 = 0xd << 124;

const QUEUED: u32 = RecordFlags::QUEUED.0;
const HELD: u32 = RecordFlags::HELD.0;
const DELETE_DROPPED: u32 = RecordFlags::DELETE_DROPPED.0;

pub(super) enum Fault {
    Fail(Error),
    TimeOut,
}

pub(super) struct Subscription {
    pub connection: u64,
    pub zones: Vec<String>,
    pub mailbox: Arc<Mailbox>,
}

#[derive(Clone, Copy, PartialEq)]
enum Mode {
    Send,
    Queue,
    Local,
}

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    /// An inline asset that hasn't left.
    Spool,
    /// An inline asset the service has too.
    Cache,
    /// An on-demand asset, held by this device.
    Held,
}

struct LocalFile {
    bytes: Arc<[u8]>,
    kind: Kind,
}

#[derive(Clone)]
struct LeaseRow {
    holder: usize,
    until: i64,
    pending: bool,
    take_over: bool,
}

#[derive(Default)]
struct Zone {
    epoch: u64,
    /// How far this device has read the zone on the service.
    token: u64,
    /// Tokens from before this start over.
    reset: u64,
    rows: BTreeMap<String, Row>,
    leases: BTreeMap<String, LeaseRow>,
    /// The service's leases as last seen, beside this device's own.
    hub_leases: BTreeMap<String, (usize, i64)>,
}

/// What the app's connections on a device have been given.
#[derive(Default)]
struct Given {
    /// The versions in the last answer with a record, by connection, zone and name; only of records with siblings.
    records: HashMap<(u64, String, String), Ids>,
    /// The highest token each connection fetched from, by zone.
    tokens: HashMap<(u64, String), u64>,
}

struct HubItem<T> {
    value: T,
    writer: usize,
    seq: u64,
}

#[derive(Default)]
struct HubZone {
    epoch: u64,
    records: BTreeMap<String, HubItem<Vec<Version>>>,
    /// Each lease's holder and end.
    leases: BTreeMap<String, HubItem<(usize, i64)>>,
}

pub(super) struct Machine {
    account: String,
    kept: HashMap<String, Kept>,
    name: String,
    class: DeviceClass,
    pub status: Status,
    pub faults: VecDeque<Fault>,
    subscriptions: Vec<Subscription>,
    zones: BTreeMap<String, Zone>,
    files: HashMap<String, LocalFile>,
    pins: BTreeSet<String>,
    /// Requests for an on-demand asset's bytes, by day and asset.
    requests: HashMap<(i64, String), u32>,
    /// Zones deleted here and not on the service yet, with the epoch they had.
    deletions: BTreeMap<String, u64>,
    given: Given,
    seq: u64,
    store: u64,
    last_seen: Option<i64>,
}

/// What a device keeps of an account that isn't signed in on it now.
#[derive(Default)]
struct Kept {
    zones: BTreeMap<String, Zone>,
    files: HashMap<String, LocalFile>,
    pins: BTreeSet<String>,
    requests: HashMap<(i64, String), u32>,
    deletions: BTreeMap<String, u64>,
    seq: u64,
    store: u64,
}

/// One account's side of the Hub.
#[derive(Default)]
struct Hub {
    zones: BTreeMap<String, HubZone>,
    seq: u64,
    files: HashMap<String, Arc<[u8]>>,
}

pub(super) struct World {
    /// The account whose Hub `hub`, `hub_seq` and `hub_files` are; the others' wait in `hubs`.
    mounted: String,
    hubs: HashMap<String, Hub>,
    stores: u64,
    /// The account each connection asked about (`None`: it heard of another one and hasn't asked since), and the one it
    /// was told to start over for.
    told: HashMap<u64, Option<String>>,
    restarted: HashMap<u64, String>,
    /// The connections that name the account in their calls: the one they named last, `None` once it was another one's.
    named: HashMap<u64, Option<String>>,
    pub devices: Vec<Machine>,
    pub labels: Option<Vec<String>>,
    now: i64,
    ids: u128,
    connections: u64,
    /// Goes up whenever data moves or changes.
    revision: u64,
    hub: BTreeMap<String, HubZone>,
    hub_seq: u64,
    hub_files: HashMap<String, Arc<[u8]>>,
}

impl Default for World {
    fn default() -> World {
        World {
            mounted: String::new(),
            hubs: HashMap::new(),
            stores: 1 << 32,
            told: HashMap::new(),
            restarted: HashMap::new(),
            named: HashMap::new(),
            devices: vec![],
            labels: None,
            now: START_MS,
            ids: 0,
            connections: 0,
            revision: 0,
            hub: BTreeMap::new(),
            hub_seq: 0,
            hub_files: HashMap::new(),
        }
    }
}

fn check_version(version: &str) -> Result<()> {
    let id = version.len() == 32 && version.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
    if version.is_empty() || id {
        return Ok(());
    }
    Err(Error::new(ErrorKind::Invalid, "That isn't a version this service gave out."))
}

fn changed(zone: &str, siblings: Vec<String>) -> Event {
    Event::Changed { zone: zone.to_owned(), siblings, leases: vec![], reset: false, missed: false }
}

fn reset(zone: &str) -> Event {
    Event::Changed { zone: zone.to_owned(), siblings: vec![], leases: vec![], reset: true, missed: false }
}

fn failed(error: std::io::Error) -> Error {
    Error::new(ErrorKind::Failed, error.to_string())
}

/// A read-only file with `bytes` that nobody else can reach.
fn private_copy(bytes: &[u8]) -> Result<File> {
    static COPIES: AtomicU64 = AtomicU64::new(0);
    let name = format!("luma-sync-fake-{}-{}", std::process::id(), COPIES.fetch_add(1, Ordering::Relaxed));
    let path = std::env::temp_dir().join(name);
    let copy = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&path).and_then(|file| {
        file.write_all_at(bytes, 0)?;
        File::open(&path)
    });
    let _ = std::fs::remove_file(&path);
    copy.map_err(failed)
}

/// The bytes behind an app's descriptor, whose offset stays as it is.
fn read_all(file: BorrowedFd<'_>, limit: u64) -> Result<Arc<[u8]>> {
    let bad = |_| Error::new(ErrorKind::BadDescriptor, "An asset is a sealed memfd or a regular file.");
    let file = File::from(file.try_clone_to_owned().map_err(bad)?);
    let info = file.metadata().map_err(bad)?;
    if !info.is_file() {
        return Err(Error::new(ErrorKind::BadDescriptor, "An asset is a sealed memfd or a regular file."));
    }
    if info.len() > limit {
        return Err(Error::new(ErrorKind::TooLarge, "asset_bytes: The asset is larger than allowed."));
    }
    let mut bytes = vec![0; info.len() as usize];
    file.read_exact_at(&mut bytes, 0).map_err(bad)?;
    Ok(bytes.into())
}

// ---------------------------------------------------------------- devices and signals

impl World {
    pub fn add_device(&mut self, name: &str, class: DeviceClass) -> usize {
        self.devices.push(Machine {
            account: String::new(),
            kept: HashMap::new(),
            name: name.to_owned(),
            class,
            status: Status::Available,
            faults: VecDeque::new(),
            subscriptions: vec![],
            zones: BTreeMap::new(),
            files: HashMap::new(),
            pins: BTreeSet::new(),
            requests: HashMap::new(),
            deletions: BTreeMap::new(),
            given: Given::default(),
            seq: 0,
            store: 1,
            last_seen: None,
        });
        self.devices.len() - 1
    }

    pub fn connect(&mut self) -> u64 {
        self.connections += 1;
        self.connections
    }

    pub fn advance(&mut self, time: Duration) {
        self.now = self.now.saturating_add(i64::try_from(time.as_millis()).unwrap_or(i64::MAX));
    }

    fn tick(&mut self) -> i64 {
        self.now += 1;
        self.now
    }

    fn new_id(&mut self) -> String {
        self.ids += 1;
        format!("{:032x}", self.ids)
    }

    pub fn check_verified(&self, d: usize) -> Result<()> {
        if self.devices[d].status == Status::Unverified {
            return Err(Error::new(ErrorKind::Refused, "This app's publisher can't be verified."));
        }
        Ok(())
    }

    fn approved(&self, d: usize, zone: &str) -> bool {
        self.devices[d].status != Status::NotApproved
            && self.labels.as_ref().is_none_or(|labels| labels.iter().any(|l| l == zone))
    }

    pub fn status(&self, d: usize, zone: Option<&str>) -> StatusInfo {
        let device = &self.devices[d];
        let mut info = StatusInfo {
            status: device.status,
            app_status: device.status,
            device: Some(self.device_out(d, d)),
            device_class: device.class,
            ..StatusInfo::unavailable()
        };
        if device.status == Status::Unverified {
            info.device = info.device.map(|device| Device { handle: String::new(), ..device });
            return info;
        }
        info.usage = Some(self.usage(d));
        info.account = Some(format!("account:{d}:{}", device.account));
        info.labels = if device.status == Status::NotApproved { Some(vec![]) } else { self.labels.clone() };
        info.zones = device.zones.keys().map(|label| (label.clone(), info.for_zone(label))).collect();
        info.status = zone.map_or(device.status, |zone| info.for_zone(zone));
        info
    }

    fn usage(&self, d: usize) -> Usage {
        let device = &self.devices[d];
        let mut usage = Usage {
            record_bytes_limit: 100_000_000,
            asset_bytes_limit: 1_000_000_000,
            records_limit: 100_000,
            zones: device.zones.len() as i64,
            zones_limit: MAX_ZONES as i64,
            outbox_bytes_limit: 64_000_000,
            ..Usage::default()
        };
        for row in device.zones.values().flat_map(|zone| zone.rows.values()) {
            let view = row.view();
            usage.records += i64::from(!view.is_empty());
            usage.held += i64::from(row.flags & HELD != 0);
            usage.outbox_bytes += row.unsent().iter().map(|v| v.value.len() as i64).sum::<i64>();
            for version in &view {
                usage.record_bytes += version.value.len() as i64;
                let inline = version.assets.values().filter(|a| a.holder.is_none());
                usage.asset_bytes += inline.map(|a| a.size as i64).sum::<i64>();
            }
        }
        usage
    }

    fn device_out(&self, viewer: usize, d: usize) -> Device {
        let Machine { name, class, .. } = &self.devices[d];
        let handle = format!("{:032x}", HANDLES | d as u128);
        Device { handle, name: name.clone(), class: *class, mine: viewer == d }
    }

    /// Sends `event` to the subscribers of its zone, or to all if it has none; never to the connection `except`.
    fn tell(&mut self, d: usize, except: Option<u64>, event: Event) {
        self.devices[d].subscriptions.retain(|sub| {
            let wanted = match &event {
                Event::Changed { zone, .. } | Event::AssetChanged { zone, .. } => sub.zones.contains(zone),
                Event::StatusChanged(_) => true,
            };
            !wanted || Some(sub.connection) == except || sub.mailbox.push(event.clone())
        });
    }

    pub fn subscribe(&mut self, d: usize, subscription: Subscription) {
        self.open_subscribed(d, &subscription.zones);
        self.devices[d].subscriptions.push(subscription);
    }

    /// A device fetches the zones its app subscribed to, if Luma approved them, and those it wrote in.
    fn open_subscribed(&mut self, d: usize, zones: &[String]) {
        for zone in zones {
            if self.approved(d, zone) {
                let _ = self.zone(d, zone); // past the limit the zone just doesn't sync
            }
        }
    }

    pub fn set_status(&mut self, d: usize, status: Status) {
        let before = std::mem::replace(&mut self.devices[d].status, status);
        match (before, status) {
            (a, b) if a == b => {}
            (_, Status::Unavailable) => {}
            (Status::Unavailable, _) => self.portal_is_back(d),
            _ => self.tell(d, None, Event::StatusChanged(self.status(d, None))),
        }
    }

    /// The Hub of the account signed in on `d`, for what comes next.
    pub fn mount(&mut self, d: usize) {
        let account = self.devices[d].account.clone();
        if account == self.mounted {
            return;
        }
        let next = self.hubs.remove(&account).unwrap_or_default();
        let hub = Hub {
            zones: std::mem::replace(&mut self.hub, next.zones),
            seq: std::mem::replace(&mut self.hub_seq, next.seq),
            files: std::mem::replace(&mut self.hub_files, next.files),
        };
        self.hubs.insert(std::mem::replace(&mut self.mounted, account), hub);
    }

    pub fn sign_in(&mut self, d: usize, account: &str) {
        if self.devices[d].account == account {
            return;
        }
        self.revision += 1;
        self.stores += 1;
        let fresh = Kept { store: self.stores, ..Kept::default() };
        let device = &mut self.devices[d];
        let next = device.kept.remove(account).unwrap_or(fresh);
        let before = Kept {
            zones: std::mem::replace(&mut device.zones, next.zones),
            files: std::mem::replace(&mut device.files, next.files),
            pins: std::mem::replace(&mut device.pins, next.pins),
            requests: std::mem::replace(&mut device.requests, next.requests),
            deletions: std::mem::replace(&mut device.deletions, next.deletions),
            seq: std::mem::replace(&mut device.seq, next.seq),
            store: std::mem::replace(&mut device.store, next.store),
        };
        let left = std::mem::replace(&mut device.account, account.to_owned());
        device.kept.insert(left, before);
        let zones: Vec<String> = device.subscriptions.iter().flat_map(|sub| sub.zones.iter().cloned()).collect();
        self.told.extend(device.subscriptions.iter().map(|sub| (sub.connection, None)));
        self.mount(d);
        self.open_subscribed(d, &zones);
        self.service_is_back(d);
    }

    /// From this answer on the connection knows whose data it works with.
    pub fn told(&mut self, d: usize, connection: u64) {
        self.told.insert(connection, Some(self.devices[d].account.clone()));
        self.restarted.remove(&connection);
    }

    /// A connection that asked about another account does nothing; a new one has nothing from before.
    pub fn check_account(&mut self, d: usize, connection: u64) -> Result<()> {
        let account = &self.devices[d].account;
        if self.told.entry(connection).or_insert_with(|| Some(account.clone())).as_ref() == Some(account) {
            return Ok(());
        }
        let kind = if self.named.contains_key(&connection) { ErrorKind::AccountChanged } else { ErrorKind::Failed };
        Err(Error::new(kind, ANOTHER))
    }

    /// The call says whose data it is about.
    pub fn name(&mut self, d: usize, connection: u64, account: &str) -> Result<()> {
        let right = self.status(d, None).account.as_deref() == Some(account);
        self.named.insert(connection, right.then(|| self.devices[d].account.clone()));
        if !right {
            return Err(Error::new(ErrorKind::AccountChanged, ANOTHER));
        }
        self.told(d, connection);
        Ok(())
    }

    /// Before a call that changes something and can't say whose data it is about.
    pub fn check_named(&self, d: usize, connection: u64) -> Result<()> {
        match self.named.get(&connection) {
            Some(named) if named.as_ref() != Some(&self.devices[d].account) => {
                Err(Error::new(ErrorKind::AccountChanged, ANOTHER))
            }
            _ => Ok(()),
        }
    }

    /// `fetch_changes` from a connection that hasn't asked since the change: told to start over, it knows once it does.
    /// Not if the change was signalled to it: then only the status says whose the records are.
    pub fn starts_over(&mut self, d: usize, connection: u64, token: &str) -> Result<bool> {
        let Err(error) = self.check_account(d, connection) else {
            return Ok(false);
        };
        let account = self.devices[d].account.clone();
        if token.is_empty() && self.restarted.get(&connection) == Some(&account) {
            if self.told.get(&connection) == Some(&None) {
                return Err(error);
            }
            self.told(d, connection);
            return Ok(false);
        }
        self.restarted.insert(connection, account);
        Ok(true)
    }

    pub fn portal_is_back(&mut self, d: usize) {
        self.tell(d, None, Event::StatusChanged(self.status(d, None)));
        let zones: BTreeSet<String> =
            self.devices[d].subscriptions.iter().flat_map(|sub| sub.zones.iter().cloned()).collect();
        for zone in zones {
            let (siblings, leases) = (vec![], vec![]);
            self.tell(d, None, Event::Changed { zone, siblings, leases, reset: false, missed: true });
        }
    }

    pub fn service_is_back(&mut self, d: usize) {
        self.devices[d].given = Given::default();
        let zones: BTreeSet<String> =
            self.devices[d].subscriptions.iter().flat_map(|sub| sub.zones.iter().cloned()).collect();
        for zone in zones {
            self.tell(d, None, reset(&zone));
        }
        self.tell(d, None, Event::StatusChanged(self.status(d, None)));
    }

    pub fn lose_store(&mut self, d: usize) {
        self.revision += 1;
        let device = &mut self.devices[d];
        device.zones.clear();
        device.files.clear();
        device.pins.clear();
        device.requests.clear();
        device.deletions.clear();
        device.given = Given::default();
        device.seq = 0;
        device.store += 1;
        let zones: Vec<String> = device.subscriptions.iter().flat_map(|sub| sub.zones.iter().cloned()).collect();
        self.open_subscribed(d, &zones);
    }
}

// ---------------------------------------------------------------- records

impl World {
    /// The zone on this device, created if need be.
    fn zone(&mut self, d: usize, zone: &str) -> Result<&mut Zone> {
        let epoch = self.hub.get(zone).map_or(0, |hub| hub.epoch);
        let zones = &mut self.devices[d].zones;
        if !zones.contains_key(zone) && zones.len() >= MAX_ZONES {
            return Err(Error::new(ErrorKind::Quota, "zones: This app has as many zones as it may have."));
        }
        Ok(zones.entry(zone.to_owned()).or_insert_with(|| Zone { epoch, ..Zone::default() }))
    }

    /// For a write: creates the zone and says how the write travels.
    fn open(&mut self, d: usize, zone: &str) -> Result<Mode> {
        self.zone(d, zone)?;
        Ok(match self.devices[d].status {
            Status::Revoked | Status::Suspended => Mode::Local,
            Status::Available if self.approved(d, zone) => Mode::Send,
            _ => Mode::Queue,
        })
    }

    fn row(&self, d: usize, zone: &str, name: &str) -> Option<&Row> {
        self.devices[d].zones.get(zone)?.rows.get(name)
    }

    fn view(&self, d: usize, zone: &str, name: &str) -> Vec<Version> {
        self.row(d, zone, name).map(Row::view).unwrap_or_default()
    }

    fn inherited(&self, d: usize, zone: &str, name: &str, base: &str) -> Ids {
        self.row(d, zone, name).map(|row| row.inherited(base)).unwrap_or_default()
    }

    /// Changes a record, which puts it at the end of the zone's changes.
    fn edit(&mut self, d: usize, zone: &str, name: &str, change: impl FnOnce(&mut Row)) {
        self.revision += 1;
        let device = &mut self.devices[d];
        device.seq += 1;
        let row = device.zones.entry(zone.to_owned()).or_default().rows.entry(name.to_owned()).or_default();
        change(row);
        row.seq = device.seq;
    }

    /// Adds `new` to the record's waiting write; waiting versions it replaces are dropped.
    fn commit(&mut self, d: usize, zone: &str, name: &str, new: Version, mode: Mode, clear: u32) {
        self.edit(d, zone, name, |row| {
            let old = row.pending.take();
            let (local, queued) = old.as_ref().map_or((false, false), |p| (p.local, p.queued));
            let mut versions = match old.map(|p| p.op) {
                Some(Op::Put(versions)) => versions,
                _ => vec![],
            };
            versions.retain(|v| !new.replaces.contains(&v.id));
            versions.push(new);
            let (local, queued) = (local || mode == Mode::Local, queued || mode == Mode::Queue);
            row.pending = Some(Pending { op: Op::Put(versions), local, queued });
            row.flags = row.flags & !clear | if mode == Mode::Local { 0 } else { QUEUED };
        });
    }

    fn version_out(&self, d: usize, name: &str, version: &Version, flags: u32) -> Record {
        let files = &self.devices[d].files;
        let asset = |(name, asset): (&String, &Asset)| {
            let on_demand = if asset.holder.is_some() { AssetFlags::ON_DEMAND } else { AssetFlags::empty() };
            let here = match (files.contains_key(&asset.id), self.devices[d].pins.contains(&asset.id)) {
                (true, true) => AssetFlags::HERE | AssetFlags::PINNED,
                (true, false) => AssetFlags::HERE,
                _ => AssetFlags::empty(),
            };
            AssetInfo { name: name.clone(), size: asset.size, flags: on_demand | here }
        };
        let mine = if version.writer == d { RecordFlags::MINE.0 } else { 0 };
        Record {
            name: name.to_owned(),
            version: version.id.clone(),
            value: version.value.clone(),
            time_ms: version.time,
            flags: RecordFlags(flags | mine),
            assets: version.assets.iter().map(asset).collect(),
            siblings: vec![],
            writer: Some(self.device_out(d, version.writer)),
            resolved_by: version.resolver.map(|r| self.device_out(d, r)),
        }
    }

    fn record_out(&self, d: usize, zone: &str, name: &str) -> Record {
        let nothing = Row::default();
        let row = self.row(d, zone, name).unwrap_or(&nothing);
        let local = row.pending.as_ref().is_some_and(|p| p.local);
        let local_only = |here: bool| if local && here { RecordFlags::LOCAL_ONLY.0 } else { 0 };
        let unsent = ids(row.unsent());
        let view = row.view();
        let Some(top) = current(&view) else {
            let flags = RecordFlags(row.flags | RecordFlags::DELETED.0 | local_only(true));
            return Record { name: name.to_owned(), flags, ..Record::default() };
        };
        let mut record = self.version_out(d, name, top, row.flags | local_only(unsent.contains(top.id.as_str())));
        record.siblings = siblings(&view)
            .into_iter()
            .map(|v| {
                let flags = RecordFlags::SIBLING.0 | local_only(unsent.contains(v.id.as_str()));
                self.version_out(d, name, v, flags)
            })
            .collect();
        record
    }

    fn result(&self, d: usize, zone: &str, name: &str, decision: Decision, mode: Mode) -> WriteResult {
        let outcome = match (decision, mode) {
            (Decision::Conflict, _) => Outcome::Conflict,
            (Decision::TooMany, _) => Outcome::TooManySiblings,
            (_, Mode::Local) => Outcome::Local,
            (Decision::Saved, Mode::Queue) => Outcome::Queued,
            (Decision::Saved, Mode::Send) => Outcome::Saved,
            (Decision::KeptBoth, _) => Outcome::KeptBoth,
        };
        WriteResult { name: name.to_owned(), outcome, record: self.record_out(d, zone, name) }
    }

    pub fn put(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        records: &[Put<'_>],
        on_conflict: OnConflict,
    ) -> Result<Vec<WriteResult>> {
        let mut names = BTreeSet::new();
        for put in records {
            check_version(put.base)?;
            if !names.insert(put.name) {
                return Err(Error::new(ErrorKind::Invalid, "A record appears twice in one call."));
            }
        }
        let mode = self.open(d, zone)?;
        let (mut results, mut wrote, mut siblings) = (vec![], false, vec![]);
        for put in records {
            let view = self.view(d, zone, put.name);
            let mut new = Version {
                id: self.new_id(),
                value: put.value.to_vec(),
                writer: d,
                time: self.tick(),
                assets: view.iter().find(|v| v.id == put.base).map(|v| v.assets.clone()).unwrap_or_default(),
                replaces: self.inherited(d, zone, put.name, put.base),
                resolver: None,
            };
            let decision = decide_put(&view, put.base, &mut new, on_conflict == OnConflict::Fail);
            if matches!(decision, Decision::Saved | Decision::KeptBoth) {
                if sibling_ids(&view) != sibling_ids(&merge(&view, std::slice::from_ref(&new))) {
                    siblings.push(put.name.to_owned());
                }
                self.commit(d, zone, put.name, new, mode, DELETE_DROPPED);
                wrote = true;
            }
            results.push(self.result(d, zone, put.name, decision, mode));
        }
        if wrote {
            self.tell(d, Some(connection), changed(zone, siblings));
        }
        Ok(results)
    }

    pub fn delete(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        records: &[Delete<'_>],
    ) -> Result<Vec<WriteResult>> {
        records.iter().try_for_each(|r| check_version(r.base))?;
        let mode = self.open(d, zone)?;
        let (mut results, mut wrote, mut siblings) = (vec![], false, vec![]);
        for &Delete { name, base } in records {
            let view = self.view(d, zone, name);
            let decision = match current(&view) {
                Some(top) if top.id != base => Decision::Conflict,
                Some(_) if !self.has_seen(d, connection, zone, name, &view, base) => Decision::Conflict,
                _ => Decision::Saved,
            };
            if decision == Decision::Saved && !view.is_empty() {
                self.edit(d, zone, name, |row| {
                    let mut replaces: Ids = view.iter().map(|v| v.id.clone()).collect();
                    replaces.extend(row.unsent().iter().flat_map(|v| v.replaces.iter().chain([&v.id])).cloned());
                    replaces.remove(base);
                    let old = row.pending.take();
                    let (local, queued) = old.map_or((false, false), |p| (p.local, p.queued));
                    let (local, queued) = (local || mode == Mode::Local, queued || mode == Mode::Queue);
                    let op = Op::Delete { base: base.to_owned(), replaces };
                    // What never left is simply gone.
                    row.pending = (!row.hub.is_empty()).then_some(Pending { op, local, queued });
                    row.flags = if row.hub.is_empty() || mode == Mode::Local { 0 } else { QUEUED };
                });
                wrote = true;
                if view.len() > 1 {
                    siblings.push(name.to_owned());
                }
            }
            results.push(self.result(d, zone, name, decision, mode));
        }
        if wrote {
            self.tell(d, Some(connection), changed(zone, siblings));
        }
        Ok(results)
    }

    pub fn get(&self, d: usize, zone: &str, name: &str) -> Option<Record> {
        (!self.view(d, zone, name).is_empty()).then(|| self.record_out(d, zone, name))
    }

    pub fn list(&self, d: usize, zone: &str, after: &str, limit: u32) -> Page {
        let limit = if limit == 0 { 100 } else { limit.min(500) } as usize;
        let rows = self.devices[d].zones.get(zone).into_iter().flat_map(|z| &z.rows);
        let mut names: Vec<&str> = rows
            .filter(|(name, row)| name.as_str() > after && !row.view().is_empty())
            .map(|(name, _)| name.as_str())
            .take(limit + 1)
            .collect();
        let more = names.len() > limit;
        names.truncate(limit);
        Page {
            next: names.last().filter(|_| more).map(|n| (*n).to_owned()).unwrap_or_default(),
            records: names.iter().map(|name| self.record_out(d, zone, name)).collect(),
        }
    }

    /// The connection has this answer.
    pub fn note_given(&mut self, d: usize, connection: u64, zone: &str, record: &Record) {
        let key = (connection, zone.to_owned(), record.name.clone());
        let given = &mut self.devices[d].given.records;
        if record.siblings.is_empty() {
            given.remove(&key);
        } else {
            let versions = record.siblings.iter().chain([record]).map(|r| r.version.clone()).collect();
            given.insert(key, versions);
        }
    }

    /// Whether the connection was given every version in `view` but `keep`, which it names itself.
    fn has_seen(&self, d: usize, connection: u64, zone: &str, name: &str, view: &[Version], keep: &str) -> bool {
        let given = &self.devices[d].given;
        let token = given.tokens.get(&(connection, zone.to_owned())).copied().unwrap_or(0);
        let seen = given.records.get(&(connection, zone.to_owned(), name.to_owned()));
        self.row(d, zone, name).is_some_and(|row| row.seq <= token)
            || view.iter().all(|v| v.id == keep || seen.is_some_and(|ids| ids.contains(&v.id)))
    }

    pub fn fetch_changes(&mut self, d: usize, connection: u64, zone: &str, token: &str, limit: u32) -> Result<Changes> {
        let device = &mut self.devices[d];
        let store = format!("{:016x}", device.store);
        let after = match token.split('.').collect::<Vec<_>>()[..] {
            [""] => 0,
            ["v1", from, seq] if !seq.is_empty() && seq.bytes().all(|b| b.is_ascii_digit()) => {
                let seq = seq.parse().unwrap_or(u64::MAX);
                let reset = device.zones.get(zone).map_or(0, |zone| zone.reset);
                if from != store || seq > device.seq || seq < reset {
                    return Ok(Changes { more: true, ..Changes::default() });
                }
                let seen = device.given.tokens.entry((connection, zone.to_owned())).or_default();
                *seen = seq.max(*seen);
                seq
            }
            _ => return Err(Error::new(ErrorKind::Invalid, "That isn't a change token this service gave out.")),
        };
        let device = &self.devices[d];
        let limit = if limit == 0 { 200 } else { limit.min(500) } as usize;
        let rows = device.zones.get(zone).into_iter().flat_map(|z| &z.rows);
        let mut rows: Vec<(u64, &str)> =
            rows.filter(|(_, row)| row.seq > after).map(|(name, row)| (row.seq, name.as_str())).collect();
        rows.sort_unstable();
        let more = rows.len() > limit;
        rows.truncate(limit);
        let last = if more { rows[limit - 1].0 } else { after.max(device.seq) };
        Ok(Changes {
            records: rows.iter().map(|(_, name)| self.record_out(d, zone, name)).collect(),
            next_token: format!("v1.{store}.{last}"),
            more,
        })
    }

    pub fn resolve_siblings(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        name: &str,
        keep: &str,
    ) -> Result<WriteResult> {
        check_version(keep)?;
        let mode = self.open(d, zone)?;
        let view = self.view(d, zone, name);
        let seen = self.has_seen(d, connection, zone, name, &view, keep);
        let Some(chosen) = view.iter().find(|v| v.id == keep).filter(|_| seen) else {
            let full = if view.len() >= MAX_VERSIONS { Decision::TooMany } else { Decision::Conflict };
            return Ok(self.result(d, zone, name, full, mode));
        };
        let mut new = Version { id: self.new_id(), resolver: Some(d), ..chosen.clone() };
        new.replaces.extend(view.iter().map(|v| v.id.clone()));
        new.replaces.extend(self.inherited(d, zone, name, keep));
        self.commit(d, zone, name, new, mode, HELD | DELETE_DROPPED);
        let siblings = if view.len() > 1 { vec![name.to_owned()] } else { vec![] };
        self.tell(d, Some(connection), changed(zone, siblings));
        Ok(self.result(d, zone, name, Decision::Saved, mode))
    }

    /// Takes the zone's data off this device and leaves it empty at `epoch`.
    fn clear_zone(&mut self, d: usize, zone: &str, epoch: u64) -> Zone {
        self.revision += 1;
        let device = &mut self.devices[d];
        device.seq += 1;
        let empty = Zone { epoch, reset: device.seq, ..Zone::default() };
        device.zones.insert(zone.to_owned(), empty).unwrap_or_default()
    }

    pub fn delete_zone(&mut self, d: usize, connection: u64, zone: &str) -> Result<()> {
        let mode = self.open(d, zone)?;
        let epoch = self.zone(d, zone)?.epoch;
        let old = self.clear_zone(d, zone, epoch + 1);
        let device = &mut self.devices[d];
        for id in old.rows.values().flat_map(Row::asset_ids) {
            device.files.remove(&id);
        }
        if mode != Mode::Local {
            device.deletions.insert(zone.to_owned(), epoch);
        }
        self.tell(d, Some(connection), reset(zone));
        Ok(())
    }
}

// ---------------------------------------------------------------- assets

impl World {
    #[allow(clippy::too_many_arguments)]
    pub fn put_asset(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        (record, name): (&str, &str),
        file: BorrowedFd<'_>,
        base: &str,
        on_demand: bool,
    ) -> Result<WriteResult> {
        check_version(base)?;
        self.open(d, zone)?;
        let bytes = read_all(file, if on_demand { MAX_ON_DEMAND_ASSET_BYTES } else { MAX_INLINE_ASSET_BYTES })?;
        let asset = Asset { id: self.new_id(), size: bytes.len() as u64, holder: on_demand.then_some(d) };
        let id = asset.id.clone();
        let result = self.write_assets(d, connection, zone, record, base, |assets| {
            if !assets.contains_key(name) && assets.len() >= MAX_ASSETS_PER_RECORD {
                return Err(Error::new(ErrorKind::TooLarge, "A record has at most 32 assets."));
            }
            assets.insert(name.to_owned(), asset);
            Ok(())
        })?;
        if matches!(result.outcome, Outcome::Saved | Outcome::Queued | Outcome::Local) {
            let kind = if on_demand { Kind::Held } else { Kind::Spool };
            self.devices[d].files.insert(id, LocalFile { bytes, kind });
            return Ok(WriteResult { record: self.record_out(d, zone, record), ..result });
        }
        Ok(result)
    }

    pub fn remove_asset(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        record: &str,
        name: &str,
        base: &str,
    ) -> Result<WriteResult> {
        check_version(base)?;
        self.open(d, zone)?;
        if self.view(d, zone, record).is_empty() {
            return Ok(self.result(d, zone, record, Decision::Conflict, Mode::Send));
        }
        self.write_assets(d, connection, zone, record, base, |assets| match assets.remove(name) {
            Some(_) => Ok(()),
            None => Err(Error::new(ErrorKind::NotFound, "The record has no asset of that name.")),
        })
    }

    /// A new version of `record` with the same value and other assets, only over the current version.
    fn write_assets(
        &mut self,
        d: usize,
        connection: u64,
        zone: &str,
        record: &str,
        base: &str,
        change: impl FnOnce(&mut Assets) -> Result<()>,
    ) -> Result<WriteResult> {
        let mode = self.open(d, zone)?;
        let view = self.view(d, zone, record);
        let top = current(&view);
        if top.map_or("", |v| &v.id) != base {
            return Ok(self.result(d, zone, record, Decision::Conflict, mode));
        }
        let mut assets = top.map(|v| v.assets.clone()).unwrap_or_default();
        change(&mut assets)?;
        let mut new = Version {
            id: self.new_id(),
            value: top.map(|v| v.value.clone()).unwrap_or_default(),
            writer: d,
            time: self.tick(),
            assets,
            replaces: self.inherited(d, zone, record, base),
            resolver: None,
        };
        let decision = decide_put(&view, base, &mut new, true);
        if decision == Decision::Saved {
            self.commit(d, zone, record, new, mode, DELETE_DROPPED);
            self.tell(d, Some(connection), changed(zone, vec![]));
        }
        Ok(self.result(d, zone, record, decision, mode))
    }

    fn asset(&self, d: usize, zone: &str, record: &str, name: &str, version: &str) -> Option<Asset> {
        let view = self.view(d, zone, record);
        let version = if version.is_empty() { current(&view) } else { view.iter().find(|v| v.id == version) };
        version?.assets.get(name).cloned()
    }

    /// Where an asset is that isn't here.
    fn elsewhere(&self, d: usize, asset: &Asset) -> AssetState {
        let Some(holder) = asset.holder else { return AssetState::Fetching };
        let seen = self.devices[holder].last_seen;
        let online = holder == d || seen.is_some_and(|seen| self.now - seen < OFFLINE_AFTER_MS);
        let r#where = format!("On {}{}", self.devices[holder].name, if online { "" } else { " · offline" });
        AssetState::NotHere { r#where, holder: Some(self.device_out(d, holder)) }
    }

    fn reply(&self, d: usize, asset: &Asset) -> AssetReply {
        let (place, r#where) = match self.elsewhere(d, asset) {
            _ if self.devices[d].files.contains_key(&asset.id) => (AssetPlace::Here, String::new()),
            AssetState::NotHere { r#where, .. } => (AssetPlace::NotHere, r#where),
            _ => (AssetPlace::Fetching, String::new()),
        };
        AssetReply { place, r#where }
    }

    pub fn open_asset(&self, d: usize, zone: &str, record: &str, name: &str, version: &str) -> Result<AssetState> {
        check_version(version)?;
        let Some(asset) = self.asset(d, zone, record, name, version) else {
            return Ok(AssetState::Gone);
        };
        match self.devices[d].files.get(&asset.id) {
            Some(file) => Ok(AssetState::Here(private_copy(&file.bytes)?)),
            None => Ok(self.elsewhere(d, &asset)),
        }
    }

    pub fn request_asset(&mut self, d: usize, zone: &str, record: &str, name: &str) -> Result<AssetReply> {
        let Some(asset) = self.asset(d, zone, record, name, "") else {
            return Ok(gone());
        };
        let reply = self.reply(d, &asset);
        if reply.place == AssetPlace::NotHere {
            let requests = self.devices[d].requests.entry((self.now / DAY_MS, asset.id)).or_default();
            if *requests >= REQUESTS_A_DAY {
                let message = "rerequests: This asset was asked for too often today.";
                return Err(Error::new(ErrorKind::RateLimited, message));
            }
            *requests += 1;
        }
        Ok(reply)
    }

    pub fn pin_asset(&mut self, d: usize, zone: &str, record: &str, name: &str, pinned: bool) -> AssetReply {
        let Some(asset) = self.asset(d, zone, record, name, "") else {
            return gone();
        };
        let reply = self.reply(d, &asset);
        let pins = &mut self.devices[d].pins;
        if pinned {
            pins.insert(asset.id);
        } else {
            pins.remove(&asset.id);
        }
        reply
    }

    pub fn evict_asset(&mut self, d: usize, zone: &str, record: &str, name: &str) -> AssetReply {
        let Some(asset) = self.asset(d, zone, record, name, "") else {
            return gone();
        };
        let files = &mut self.devices[d].files;
        if files.get(&asset.id).is_some_and(|file| file.kind == Kind::Cache) {
            files.remove(&asset.id);
        }
        AssetReply { r#where: String::new(), ..self.reply(d, &asset) }
    }
}

fn gone() -> AssetReply {
    AssetReply { place: AssetPlace::Gone, r#where: String::new() }
}

// ---------------------------------------------------------------- leases

impl World {
    /// The lease to show, its holder and end: this device's, unless that is over and another device's still runs.
    fn active_lease(&self, d: usize, zone: &str, record: &str) -> Option<(usize, i64)> {
        let zone = self.devices[d].zones.get(zone)?;
        let here = zone.leases.get(record).map(|lease| (lease.holder, lease.until));
        let there = zone.hub_leases.get(record).copied().filter(|(holder, _)| *holder != d);
        here.into_iter().chain(there).find(|(_, until)| *until > self.now)
    }

    pub fn lease_out(&self, d: usize, zone: &str, record: &str) -> Lease {
        let record = record.to_owned();
        match self.active_lease(d, zone, &record) {
            None => Lease { record, ..Lease::default() },
            Some((holder, until_ms)) => {
                Lease { record, holder: Some(self.device_out(d, holder)), until_ms, mine: holder == d, active: true }
            }
        }
    }

    fn set_lease(&mut self, d: usize, zone: &str, record: &str, lease: LeaseRow) {
        self.revision += 1;
        self.devices[d].zones.entry(zone.to_owned()).or_default().leases.insert(record.to_owned(), lease);
    }

    pub fn lease(&mut self, d: usize, zone: &str, record: &str, seconds: u32, take_over: bool) -> Result<Lease> {
        let pending = self.open(d, zone)? != Mode::Local;
        let holder = self.active_lease(d, zone, record).map(|(holder, _)| holder);
        if holder.is_some_and(|holder| holder != d) && !take_over {
            return Ok(self.lease_out(d, zone, record));
        }
        let held = self.devices[d].zones.values().flat_map(|z| z.leases.values());
        if holder != Some(d) && held.filter(|l| l.holder == d && l.until > self.now).count() >= MAX_LEASES {
            return Err(Error::new(ErrorKind::RateLimited, "leases: This app holds as many leases as it may."));
        }
        // Renewed before a take-over went out: it still takes over.
        let waiting = self.devices[d].zones[zone].leases.get(record).filter(|l| holder == Some(d) && l.pending);
        let take_over = take_over || waiting.is_some_and(|l| l.take_over);
        let until = self.now + i64::from(seconds) * 1000;
        self.set_lease(d, zone, record, LeaseRow { holder: d, until, pending, take_over });
        Ok(self.lease_out(d, zone, record))
    }

    pub fn release(&mut self, d: usize, zone: &str, record: &str) -> Result<Lease> {
        let pending = self.open(d, zone)? != Mode::Local;
        if self.active_lease(d, zone, record).is_some_and(|(holder, _)| holder == d) {
            let lease = LeaseRow { holder: d, until: self.now, pending, take_over: false };
            self.set_lease(d, zone, record, lease);
        }
        Ok(self.lease_out(d, zone, record))
    }

    /// Whether a lease waiting here may replace the service's: never another device's running one, unless it takes over
    /// and still runs; a release only ends this device's own.
    fn lease_goes_out(&self, d: usize, zone: &str, record: &str, lease: &LeaseRow) -> bool {
        let asked = lease.until > self.now;
        match self.devices[d].zones[zone].hub_leases.get(record) {
            Some((holder, until)) if *until > self.now => {
                if *holder == d {
                    true
                } else {
                    asked && lease.take_over
                }
            }
            _ => asked,
        }
    }

    /// The lease here becomes the service's.
    fn take_hub_lease(&mut self, d: usize, zone: &str, record: &str) {
        let zone = self.devices[d].zones.get_mut(zone).expect("the zone is there");
        match zone.hub_leases.get(record) {
            Some(&(holder, until)) => {
                let lease = LeaseRow { holder, until, pending: false, take_over: false };
                zone.leases.insert(record.to_owned(), lease);
            }
            None => {
                zone.leases.remove(record);
            }
        }
        self.revision += 1;
    }

    fn tell_lease(&mut self, d: usize, zone: &str, record: &str, before: Option<(usize, i64)>) {
        if self.active_lease(d, zone, record) != before {
            let (zone, leases) = (zone.to_owned(), vec![record.to_owned()]);
            self.tell(d, None, Event::Changed { zone, siblings: vec![], leases, reset: false, missed: false });
        }
    }
}

// ---------------------------------------------------------------- a sync cycle

impl World {
    pub fn sync_all(&mut self) {
        loop {
            let before = self.revision;
            (0..self.devices.len()).for_each(|d| self.sync(d));
            if self.revision == before {
                return;
            }
        }
    }

    pub fn sync(&mut self, d: usize) {
        self.mount(d);
        let status = self.devices[d].status;
        match status {
            Status::Off | Status::NoAccount | Status::Unverified | Status::Unavailable => return,
            Status::Suspended | Status::Revoked => self.keep_local(d),
            Status::Available | Status::NotAllowed | Status::Offered => self.offer_again(d),
            Status::NotApproved => {}
        }
        self.devices[d].last_seen = Some(self.now);
        if status != Status::Available {
            return;
        }
        for (zone, epoch) in std::mem::take(&mut self.devices[d].deletions) {
            let hub = self.hub.entry(zone).or_default();
            if epoch >= hub.epoch {
                *hub = HubZone { epoch: epoch + 1, ..HubZone::default() };
                self.revision += 1;
            }
        }
        let zones: Vec<String> = self.devices[d].zones.keys().cloned().collect();
        for zone in zones.iter().filter(|zone| self.approved(d, zone)).cloned().collect::<Vec<_>>() {
            self.follow_epoch(d, &zone);
            self.fetch(d, &zone);
            self.send(d, &zone);
            self.download(d, &zone);
        }
    }

    fn waiting(&self, d: usize, local: bool) -> Vec<(String, String)> {
        let mut rows = vec![];
        for (label, zone) in &self.devices[d].zones {
            for (name, row) in &zone.rows {
                if row.pending.as_ref().is_some_and(|p| p.local == local) {
                    rows.push((row.seq, label.clone(), name.clone()));
                }
            }
        }
        rows.sort_unstable();
        rows.into_iter().map(|(_, label, name)| (label, name)).collect()
    }

    /// The app was stopped: what hadn't left stays on this device.
    fn keep_local(&mut self, d: usize) {
        for (zone, name) in self.waiting(d, false) {
            self.edit(d, &zone, &name, |row| {
                row.pending.iter_mut().for_each(|p| p.local = true);
                row.flags &= !(QUEUED | HELD);
            });
        }
        for lease in self.devices[d].zones.values_mut().flat_map(|zone| zone.leases.values_mut()) {
            lease.pending = false;
        }
    }

    /// Approved again: what was kept here meanwhile may leave.
    fn offer_again(&mut self, d: usize) {
        for (zone, name) in self.waiting(d, true) {
            self.edit(d, &zone, &name, |row| {
                row.pending.iter_mut().for_each(|p| (p.local, p.queued) = (false, true));
                row.flags |= QUEUED;
            });
        }
    }

    /// Another device deleted the zone: what had synced goes, what was written while the app was stopped stays.
    fn follow_epoch(&mut self, d: usize, zone: &str) {
        let epoch = self.hub.get(zone).map_or(0, |hub| hub.epoch);
        if self.devices[d].zones[zone].epoch == epoch {
            return;
        }
        let old = self.clear_zone(d, zone, epoch);
        let (kept, gone): (Vec<_>, Vec<_>) =
            old.rows.into_iter().partition(|(_, row)| row.pending.as_ref().is_some_and(|p| p.local));
        let keep: Ids = kept.iter().flat_map(|(_, row)| row.unsent()).flat_map(asset_ids).collect();
        for id in gone.iter().chain(&kept).flat_map(|(_, row)| row.asset_ids()) {
            if !keep.contains(&id) {
                self.devices[d].files.remove(&id);
            }
        }
        for (name, old) in kept {
            self.edit(d, zone, &name, |row| *row = Row { hub: vec![], ..old });
        }
        self.tell(d, None, reset(zone));
    }

    fn fetch(&mut self, d: usize, zone: &str) {
        let token = self.devices[d].zones[zone].token;
        let Some(hub) = self.hub.get(zone) else { return };
        let records = hub.records.iter().filter(|(_, item)| item.seq > token);
        let mut records: Vec<_> =
            records.map(|(name, item)| (item.seq, name.clone(), item.value.clone(), item.writer)).collect();
        records.sort_unstable_by_key(|item| item.0);
        let leases = hub.leases.iter().filter(|(_, item)| item.seq > token);
        let leases: Vec<_> = leases.map(|(name, item)| (name.clone(), item.value)).collect();

        for (_, name, versions, writer) in records {
            let before = self.view(d, zone, &name);
            self.edit(d, zone, &name, |row| {
                if let Some(Pending { op: Op::Put(waiting), .. }) = &mut row.pending {
                    waiting.retain(|v| !versions.iter().any(|landed| landed.id == v.id));
                    if waiting.is_empty() {
                        row.pending = None;
                    }
                }
                if row.pending.is_none() {
                    row.flags &= !(QUEUED | HELD);
                }
                row.hub = versions;
            });
            let after = self.view(d, zone, &name);
            let other = ids(&before) != ids(&after);
            if writer != d || other {
                let siblings = before.len() != after.len() || (after.len() > 1 && other);
                self.tell(d, None, changed(zone, if siblings { vec![name] } else { vec![] }));
            }
        }
        for (record, (holder, until)) in leases {
            let before = self.active_lease(d, zone, &record);
            self.zone(d, zone).expect("the zone is there").hub_leases.insert(record.clone(), (holder, until));
            let mine = self.devices[d].zones[zone].leases.get(&record).filter(|lease| lease.pending);
            if !mine.is_some_and(|lease| self.lease_goes_out(d, zone, &record, lease)) {
                self.take_hub_lease(d, zone, &record);
            }
            self.tell_lease(d, zone, &record, before);
        }
        let seen = self.hub_seq;
        self.zone(d, zone).expect("the zone is there").token = seen;
    }

    fn send(&mut self, d: usize, zone: &str) {
        for (label, name) in self.waiting(d, false) {
            if label == zone {
                self.send_record(d, zone, &name);
            }
        }
        let leases = self.devices[d].zones[zone].leases.iter().filter(|(_, lease)| lease.pending);
        for (record, lease) in leases.map(|(r, l)| (r.clone(), l.clone())).collect::<Vec<_>>() {
            if !self.lease_goes_out(d, zone, &record, &lease) {
                let before = self.active_lease(d, zone, &record);
                self.take_hub_lease(d, zone, &record);
                self.tell_lease(d, zone, &record, before);
                continue;
            }
            let value = (lease.holder, lease.until);
            self.hub_seq += 1;
            let item = HubItem { value, writer: d, seq: self.hub_seq };
            self.hub.entry(zone.to_owned()).or_default().leases.insert(record.clone(), item);
            self.zone(d, zone).expect("the zone is there").hub_leases.insert(record.clone(), value);
            self.set_lease(d, zone, &record, LeaseRow { pending: false, take_over: false, ..lease });
        }
    }

    fn send_record(&mut self, d: usize, zone: &str, name: &str) {
        let Some(Row { hub, pending: Some(Pending { op, queued, .. }), flags, .. }) = self.row(d, zone, name) else {
            return;
        };
        let (hub, op, queued, held) = (hub.clone(), op.clone(), *queued, flags & HELD != 0);
        let (after, waiting) = match op {
            Op::Delete { base, replaces } => {
                if hub.iter().any(|v| v.id != base && !replaces.contains(&v.id)) {
                    self.edit(d, zone, name, |row| {
                        row.pending = None;
                        row.flags = row.flags & !(QUEUED | HELD) | DELETE_DROPPED;
                    });
                    return self.tell(d, None, changed(zone, vec![]));
                }
                (vec![], vec![])
            }
            Op::Put(mut versions) => {
                for version in &mut versions {
                    version.replaces.retain(|id| hub.iter().any(|v| v.id == *id));
                    version.assets.retain(|_, asset| self.upload(d, asset));
                }
                let after = merge(&hub, &versions);
                if after.len() > MAX_VERSIONS {
                    if !held {
                        self.edit(d, zone, name, |row| row.flags |= HELD);
                        self.tell(d, None, changed(zone, vec![name.to_owned()]));
                    }
                    return;
                }
                (after, versions)
            }
        };
        let raced = !waiting.is_empty()
            && current(&hub).is_some_and(|top| !waiting.iter().any(|version| version.replaces.contains(&top.id)));
        self.hub_seq += 1;
        let item = HubItem { value: after.clone(), writer: d, seq: self.hub_seq };
        self.hub.entry(zone.to_owned()).or_default().records.insert(name.to_owned(), item);
        for id in waiting.iter().flat_map(asset_ids) {
            self.devices[d].files.entry(id).and_modify(|file| {
                if file.kind == Kind::Spool {
                    file.kind = Kind::Cache;
                }
            });
        }
        let keep: Ids = after.iter().flat_map(asset_ids).collect();
        self.hub_files.retain(|id, _| {
            keep.contains(id) || !hub.iter().chain(&waiting).flat_map(asset_ids).any(|gone| gone == *id)
        });
        self.edit(d, zone, name, |row| {
            row.flags = if after.is_empty() { 0 } else { row.flags & !(QUEUED | HELD | DELETE_DROPPED) };
            (row.hub, row.pending) = (after, None);
        });
        if queued || raced {
            self.tell(d, None, changed(zone, if raced { vec![name.to_owned()] } else { vec![] }));
        }
    }

    /// Puts an asset's bytes on the service, if they go there. False when nobody has them any more.
    fn upload(&mut self, d: usize, asset: &Asset) -> bool {
        if asset.holder.is_some() || self.hub_files.contains_key(&asset.id) {
            return true;
        }
        let Some(file) = self.devices[d].files.get(&asset.id) else { return false };
        self.hub_files.insert(asset.id.clone(), file.bytes.clone());
        true
    }

    fn download(&mut self, d: usize, zone: &str) {
        let mut missing = vec![];
        for (record, row) in &self.devices[d].zones[zone].rows {
            for (name, asset) in row.view().iter().flat_map(|version| &version.assets) {
                let inline = asset.holder.is_none() && !self.devices[d].files.contains_key(&asset.id);
                if let Some(bytes) = self.hub_files.get(&asset.id).filter(|_| inline) {
                    missing.push((record.clone(), name.clone(), asset.id.clone(), bytes.clone()));
                }
            }
        }
        for (record, name, id, bytes) in missing {
            let size = bytes.len() as i64;
            let file = LocalFile { bytes, kind: Kind::Cache };
            if self.devices[d].files.insert(id, file).is_some() {
                continue; // two versions share it
            }
            self.revision += 1;
            let (zone, place) = (zone.to_owned(), AssetPlace::Here);
            self.tell(d, None, Event::AssetChanged { zone, record, name, place, done: size, total: size });
        }
    }
}

fn asset_ids(version: &Version) -> Vec<String> {
    version.assets.values().map(|asset| asset.id.clone()).collect()
}
