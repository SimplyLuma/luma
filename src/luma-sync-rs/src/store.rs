// SPDX-License-Identifier: Apache-2.0
//! [`Store`]: one zone of the app's synced data, through the portal.

use std::collections::HashMap;
use std::fs::File;
use std::os::fd::AsFd;
use std::sync::OnceLock;

use zbus::blocking::{Connection, MessageIterator};
use zbus::message::Type as MessageType;
use zbus::zvariant::{Fd, OwnedValue, Value};
use zbus::MatchRule;

use crate::error::{Error, ErrorKind, Result};
use crate::types::*;

/// The bus name the portal is on.
pub const PORTAL_BUS_NAME: &str = "org.freedesktop.portal.Desktop";
/// The portal's object path.
pub const PORTAL_PATH: &str = "/org/freedesktop/portal/desktop";
/// The portal interface.
pub const PORTAL_INTERFACE: &str = "org.projectluma.portal.Sync";

type Dict = HashMap<String, OwnedValue>;

/// The session bus, connected once per process on first use; `None` when there is none.
fn connection() -> Option<&'static Connection> {
    static CONNECTION: OnceLock<Option<Connection>> = OnceLock::new();
    CONNECTION.get_or_init(|| Connection::session().ok()).as_ref()
}

fn call<B, R>(method: &str, body: &B) -> Result<R>
where
    B: zbus::export::serde::Serialize + zbus::zvariant::DynamicType,
    R: for<'d> zbus::zvariant::DynamicDeserialize<'d>,
{
    let conn = connection().ok_or_else(Error::unavailable)?;
    let reply = conn.call_method(Some(PORTAL_BUS_NAME), PORTAL_PATH, Some(PORTAL_INTERFACE), method, body)?;
    reply.body().deserialize::<R>().map_err(|e| Error::new(ErrorKind::Failed, format!("{method}: {e}")))
}

fn call_unit<B>(method: &str, body: &B) -> Result<()>
where
    B: zbus::export::serde::Serialize + zbus::zvariant::DynamicType,
{
    let conn = connection().ok_or_else(Error::unavailable)?;
    conn.call_method(Some(PORTAL_BUS_NAME), PORTAL_PATH, Some(PORTAL_INTERFACE), method, body)?;
    Ok(())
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

fn options(pairs: &[(&'static str, Value<'static>)]) -> HashMap<&'static str, Value<'static>> {
    pairs.iter().map(|(k, v)| (*k, v.try_clone().expect("plain values clone"))).collect()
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
    /// The version the delete was decided over. A delete on a stale base never wins.
    pub base: &'a str,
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
#[derive(Debug, Clone)]
pub struct Store {
    zone: String,
}

impl Store {
    /// A store for zone `zone`, a label of `[a-z0-9][a-z0-9._-]{0,31}`. A bad label fails at once with
    /// [`ErrorKind::Invalid`].
    pub fn open(zone: &str) -> Result<Store> {
        if !is_valid_label(zone) {
            return Err(Error::new(
                ErrorKind::Invalid,
                "A zone label is 1 to 32 of a-z, 0-9, '.', '_' and '-', starting with a letter or digit.",
            ));
        }
        Ok(Store { zone: zone.to_owned() })
    }

    /// The zone label.
    pub fn zone(&self) -> &str {
        &self.zone
    }

    /// The store's status, this device and the app's usage. Never fails for lack of a portal: that is
    /// [`Status::Unavailable`].
    pub fn status(&self) -> Result<StatusInfo> {
        match call::<_, (Dict,)>("GetStatus", &()) {
            Ok((status,)) => Ok(StatusInfo::from_map(&status, Some(&self.zone))),
            Err(e) if e.kind() == ErrorKind::Unavailable => Ok(StatusInfo::unavailable()),
            Err(e) => Err(e),
        }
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
        let wire: Vec<(&str, &[u8], &str)> = records.iter().map(|r| (r.name, r.value, r.base)).collect();
        let opts = options(&[("on_conflict", Value::from(on_conflict.as_str()))]);
        let (results,): (Vec<Dict>,) = call("Save", &(self.zone.as_str(), wire, opts))?;
        Ok(results.iter().map(WriteResult::from_map).collect())
    }

    /// Deletes up to 100 records. A delete over a stale base answers [`Outcome::Conflict`] with the current value.
    pub fn delete(&self, records: &[Delete<'_>]) -> Result<Vec<WriteResult>> {
        if records.is_empty() || records.len() > MAX_RECORDS_PER_CALL {
            return Err(Error::new(ErrorKind::Invalid, "delete takes 1 to 100 records."));
        }
        for r in records {
            check_name(r.name)?;
        }
        let wire: Vec<(&str, &str)> = records.iter().map(|r| (r.name, r.base)).collect();
        let (results,): (Vec<Dict>,) = call("Delete", &(self.zone.as_str(), wire, options(&[])))?;
        Ok(results.iter().map(WriteResult::from_map).collect())
    }

    /// The current version of a record with its siblings, or `None`. Local read.
    pub fn get(&self, name: &str) -> Result<Option<Record>> {
        check_name(name)?;
        let (found, record): (bool, Dict) = call("Get", &(self.zone.as_str(), name))?;
        Ok(found.then(|| Record::from_map(&record)))
    }

    /// Records after `after` (`""`: from the start) in name order, at most `limit` (0: the service's default).
    /// Local read.
    pub fn list(&self, after: &str, limit: u32) -> Result<Page> {
        let (records, next): (Vec<Dict>, String) = call("List", &(self.zone.as_str(), after, limit))?;
        Ok(Page { records: records.iter().map(Record::from_map).collect(), next })
    }

    /// What changed since `token` (`""`: everything). The token is the app's: save `next_token` only once the
    /// records are applied, and call again while `more` is true. Local read.
    pub fn fetch_changes(&self, token: &str) -> Result<Changes> {
        let (records, next_token, more): (Vec<Dict>, String, bool) =
            call("FetchChanges", &(self.zone.as_str(), token, options(&[])))?;
        Ok(Changes { records: records.iter().map(Record::from_map).collect(), next_token, more })
    }

    /// Adds or replaces asset `name` of `record`. `file` must be a sealed memfd or a regular file outside
    /// FUSE; the service copies it, and the caller keeps its descriptor. `on_demand` makes an on-demand asset
    /// (device-held, up to 16 GB) instead of an inline one (up to 64 MiB).
    pub fn put_asset(&self, record: &str, name: &str, file: impl AsFd, base: &str, on_demand: bool) -> Result<WriteResult> {
        check_name(record)?;
        check_name(name)?;
        let fd = Fd::from(file.as_fd());
        let opts = options(&[("on_demand", Value::from(on_demand))]);
        let (result,): (Dict,) = call("PutAsset", &(self.zone.as_str(), record, name, fd, base, opts))?;
        Ok(WriteResult::from_map(&result))
    }

    /// Drops asset `name` of `record`. A stale base is a conflict like any write.
    pub fn remove_asset(&self, record: &str, name: &str, base: &str) -> Result<WriteResult> {
        check_name(record)?;
        check_name(name)?;
        let (result,): (Dict,) = call("RemoveAsset", &(self.zone.as_str(), record, name, base))?;
        Ok(WriteResult::from_map(&result))
    }

    /// Opens asset `name` of `record`. `version` `""` means the current version; it may name any live sibling.
    pub fn open_asset(&self, record: &str, name: &str, version: &str) -> Result<AssetState> {
        check_name(record)?;
        check_name(name)?;
        let (state, info): (String, Dict) = call("OpenAsset", &(self.zone.as_str(), record, name, version))?;
        match state.as_str() {
            "here" => {
                let fd = match info.get("fd").map(|v| &**v) {
                    Some(Value::Fd(fd)) => fd.as_fd().try_clone_to_owned(),
                    _ => return Err(Error::new(ErrorKind::Failed, "OpenAsset answered here without a descriptor.")),
                };
                let fd = fd.map_err(|e| Error::new(ErrorKind::Failed, e.to_string()))?;
                Ok(AssetState::Here(File::from(fd)))
            }
            "not-here" => {
                let f = Fields::from_map(&info);
                Ok(AssetState::NotHere { r#where: f.str("where"), holder: f.dict("holder").map(|d| Device::from_fields(&d)) })
            }
            "fetching" => Ok(AssetState::Fetching),
            _ => Ok(AssetState::Gone),
        }
    }

    /// Marks `record` as in use on this device for `seconds` (1 to 3600), renewable. With `take_over` it takes
    /// the lease from another device. Answers who holds it; advisory, it never blocks a write.
    pub fn lease(&self, record: &str, seconds: u32, take_over: bool) -> Result<Lease> {
        check_name(record)?;
        if seconds == 0 || seconds > MAX_LEASE_SECONDS {
            return Err(Error::new(ErrorKind::Invalid, "A lease lasts 1 to 3600 seconds."));
        }
        let (lease,): (Dict,) = call("Lease", &(self.zone.as_str(), record, seconds, take_over))?;
        Ok(Lease::from_map(&lease))
    }

    /// Gives up this device's lease on `record`.
    pub fn release(&self, record: &str) -> Result<Lease> {
        check_name(record)?;
        let (lease,): (Dict,) = call("Release", &(self.zone.as_str(), record))?;
        Ok(Lease::from_map(&lease))
    }

    /// Reads `record`'s lease without taking it ("Playing on Living room TV"). Local read.
    pub fn get_lease(&self, record: &str) -> Result<Lease> {
        check_name(record)?;
        let (lease,): (Dict,) = call("GetLease", &(self.zone.as_str(), record))?;
        Ok(Lease::from_map(&lease))
    }

    /// The person chose version `keep` (the current one or a sibling). The kept content gets a new version.
    pub fn resolve_siblings(&self, record: &str, keep: &str) -> Result<WriteResult> {
        check_name(record)?;
        let (result,): (Dict,) = call("ResolveSiblings", &(self.zone.as_str(), record, keep))?;
        Ok(WriteResult::from_map(&result))
    }

    /// Deletes this zone on every device. Settings keeps it 30 days, where the person can restore it.
    pub fn delete_zone(&self) -> Result<()> {
        call_unit("DeleteZone", &(self.zone.as_str(),))
    }

    /// Subscribes to this store's zone: see [`subscribe`].
    pub fn subscribe(&self) -> Result<Signals> {
        subscribe(&[self.zone.as_str()])
    }
}

/// Starts receiving [`Event::Changed`] and [`Event::AssetChanged`] for `zones`, and [`Event::StatusChanged`],
/// on the returned iterator. The iterator blocks; run it on its own thread and hand events to your UI.
///
/// Signals reach only this app, and only from the portal. Fetch once from your saved token after subscribing,
/// so nothing that changed before is missed.
pub fn subscribe(zones: &[&str]) -> Result<Signals> {
    for zone in zones {
        if !is_valid_label(zone) {
            return Err(Error::new(ErrorKind::Invalid, format!("Not a zone label: {zone:?}")));
        }
    }
    let conn = connection().ok_or_else(Error::unavailable)?;
    let rule = MatchRule::builder()
        .msg_type(MessageType::Signal)
        .interface(PORTAL_INTERFACE)
        .and_then(|b| b.path(PORTAL_PATH))
        .map_err(Error::from)?
        .build();
    // The iterator exists before Subscribe, so no signal sent in between is lost.
    let messages = MessageIterator::for_match_rule(rule, conn, Some(64))?;
    call_unit("Subscribe", &(zones.to_vec(),))?;
    let (portal,): (String,) = conn
        .call_method(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            Some("org.freedesktop.DBus"),
            "GetNameOwner",
            &(PORTAL_BUS_NAME,),
        )?
        .body()
        .deserialize()
        .map_err(|e| Error::new(ErrorKind::Failed, e.to_string()))?;
    Ok(Signals { messages, portal })
}

/// Portal signals for the subscribed zones; see [`subscribe`]. Ends when the bus connection closes.
pub struct Signals {
    messages: MessageIterator,
    portal: String,
}

impl Iterator for Signals {
    type Item = Event;

    fn next(&mut self) -> Option<Event> {
        loop {
            let message = match self.messages.next()? {
                Ok(message) => message,
                Err(_) => continue,
            };
            let header = message.header();
            if header.sender().map(|s| s.as_str()) != Some(self.portal.as_str()) {
                continue; // only the portal speaks for the service
            }
            let member = header.member().map(|m| m.to_string()).unwrap_or_default();
            let body = message.body();
            let event = match member.as_str() {
                "Changed" => body.deserialize::<(String, Dict)>().ok().map(|(zone, details)| {
                    let f = Fields::from_map(&details);
                    Event::Changed { zone, siblings: f.strs("siblings"), leases: f.strs("leases"), reset: f.bool("reset") }
                }),
                "AssetChanged" => body.deserialize::<(String, String, String, Dict)>().ok().map(|(zone, record, name, p)| {
                    let f = Fields::from_map(&p);
                    Event::AssetChanged {
                        zone,
                        record,
                        name,
                        place: AssetPlace::from_wire(&f.str("state")),
                        done: f.int("done"),
                        total: f.int("total"),
                    }
                }),
                "StatusChanged" => {
                    body.deserialize::<(Dict,)>().ok().map(|(status,)| Event::StatusChanged(StatusInfo::from_map(&status, None)))
                }
                _ => None,
            };
            if let Some(event) = event {
                return Some(event);
            }
        }
    }
}
