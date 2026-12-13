// SPDX-License-Identifier: Apache-2.0
//! The portal behind a [`crate::Client`]: D-Bus calls with a timeout, and signals that follow the portal's owner.

use std::collections::HashMap;
use std::fs::File;
use std::future::{pending, Future};
use std::os::fd::{AsFd, BorrowedFd};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::time::Duration;

use async_io::Timer;
use futures_lite::{future, StreamExt};
use zbus::export::serde::Serialize;
use zbus::message::{Sequence, Type as MessageType};
use zbus::zvariant::{DynamicDeserialize, DynamicType, Fd, OwnedValue, Value};
use zbus::{Connection, MatchRule, Message, MessageStream};

use crate::account::{Account, Held};
use crate::client::{Backend, Delete, Put};
use crate::error::{Error, ErrorKind, Result};
use crate::signals::{Mailbox, Signals};
use crate::types::*;

/// The bus name the portal is on.
pub const PORTAL_BUS_NAME: &str = "org.freedesktop.portal.Desktop";
/// The portal's object path.
pub const PORTAL_PATH: &str = "/org/freedesktop/portal/desktop";
/// The portal interface.
pub const PORTAL_INTERFACE: &str = "org.projectluma.portal.Sync";
/// How long a call waits for an answer unless [`crate::Client::with_timeout`] says otherwise: a little longer than
/// the service's own deadline of 10 s, whose typed answer then arrives first.
pub const DEFAULT_TIMEOUT: Duration = Duration::from_secs(15);
/// What the service allows for copying an asset, added to the timeout of [`crate::Store::put_asset`].
const COPY_TIME: Duration = Duration::from_secs(120);

const BUS: &str = "org.freedesktop.DBus";
const QUEUED_SIGNALS: usize = 256;
const RETRY: (Duration, Duration) = (Duration::from_secs(1), Duration::from_secs(60));

type Dict = HashMap<String, OwnedValue>;

static CONNECTION: Mutex<Option<Connection>> = Mutex::new(None);
/// The status in the newest message that had one, an answer or a signal, and its place on the bus. A signal can wait to
/// be read while a later answer is here already: the app would end on the older one, and it names another account.
static STATUS: Mutex<Option<(Sequence, StatusInfo)>> = Mutex::new(None);

fn heard(message: &Message, status: &StatusInfo) {
    let mut newest = STATUS.lock().unwrap_or_else(|e| e.into_inner());
    let place = message.recv_position();
    if newest.as_ref().is_none_or(|(before, _)| *before < place) {
        *newest = Some((place, status.clone()));
    }
}

fn newest_status() -> Option<StatusInfo> {
    STATUS.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|(_, status)| status.clone())
}

static HELD: LazyLock<Mutex<Held>> = LazyLock::new(Mutex::default);
/// A well-formed token of no store: the service checks the account and gives nothing.
const NOTHING: &str = "v1.-.0";

fn cached() -> std::sync::MutexGuard<'static, Option<Connection>> {
    CONNECTION.lock().unwrap_or_else(|e| e.into_inner())
}

/// The session bus, shared by every client in the process: the portal knows the app's copies by their connection.
/// No bus, or a lost one, is tried again by the next call.
async fn connection() -> Result<Connection> {
    if let Some(conn) = cached().clone() {
        return Ok(conn);
    }
    let conn = Connection::session().await.map_err(|e| Error::new(ErrorKind::Unavailable, e.to_string()))?;
    Ok(cached().get_or_insert(conn).clone())
}

async fn method<B>(conn: &Connection, name: &str, body: &B) -> Result<Message>
where
    B: Serialize + DynamicType,
{
    let reply = conn.call_method(Some(PORTAL_BUS_NAME), PORTAL_PATH, Some(PORTAL_INTERFACE), name, body).await;
    if let Err(zbus::Error::InputOutput(_)) = &reply {
        let mut shared = cached();
        if shared.as_ref().is_some_and(|c| c.unique_name() == conn.unique_name()) {
            *shared = None; // the bus went away: the next call connects again
            *STATUS.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
    }
    Ok(reply?)
}

async fn within<T>(timeout: Duration, work: impl Future<Output = Result<T>>) -> Result<T> {
    let late = async {
        Timer::after(timeout).await;
        Err(Error::timed_out())
    };
    future::or(work, late).await
}

fn parse<R>(reply: &Message) -> Result<R>
where
    R: for<'d> DynamicDeserialize<'d>,
{
    reply.body().deserialize::<R>().map_err(|e| Error::new(ErrorKind::Failed, format!("unexpected answer: {e}")))
}

fn options(pairs: Vec<(&'static str, Value<'static>)>, account: Account) -> HashMap<&'static str, Value<'static>> {
    pairs.into_iter().chain(account.map(|account| ("account", account.into()))).collect()
}

/// The real Sync portal.
#[derive(Debug, Clone)]
pub(crate) struct Portal {
    pub(crate) timeout: Duration,
}

impl Portal {
    fn send<B>(&self, timeout: Duration, name: &str, body: &B) -> Result<Message>
    where
        B: Serialize + DynamicType,
    {
        async_io::block_on(within(timeout, async { method(&connection().await?, name, body).await }))
    }

    fn call<B, R>(&self, name: &str, body: &B) -> Result<R>
    where
        B: Serialize + DynamicType,
        R: for<'d> DynamicDeserialize<'d>,
    {
        parse(&self.send(self.timeout, name, body)?)
    }

    fn asset(&self, name: &str, body: &(impl Serialize + DynamicType)) -> Result<AssetReply> {
        let (state, info): (String, Dict) = self.call(name, body)?;
        Ok(AssetReply { place: AssetPlace::from_wire(&state), r#where: Fields::from_map(&info).str("where") })
    }
}

fn results(results: &[Dict]) -> Vec<WriteResult> {
    results.iter().map(WriteResult::from_map).collect()
}

impl Backend for Portal {
    fn with_timeout(&self, timeout: Duration) -> Arc<dyn Backend> {
        Arc::new(Portal { timeout })
    }

    fn held(&self) -> MutexGuard<'_, Held> {
        HELD.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn account(&self) -> Result<Account> {
        Ok(self.status("")?.account)
    }

    fn name(&self, zone: &str, account: &str) -> Result<()> {
        self.send(self.timeout, "FetchChanges", &(zone, NOTHING, options(vec![], Some(account.to_owned())))).map(drop)
    }

    fn status(&self, zone: &str) -> Result<StatusInfo> {
        let reply = self.send(self.timeout, "GetStatus", &())?;
        let (status,): (Dict,) = parse(&reply)?;
        heard(&reply, &StatusInfo::from_map(&status, None));
        Ok(StatusInfo::from_map(&status, Some(zone)))
    }

    fn put(
        &self,
        zone: &str,
        records: &[Put<'_>],
        on_conflict: OnConflict,
        account: Account,
    ) -> Result<Vec<WriteResult>> {
        let wire: Vec<(&str, &[u8], &str)> = records.iter().map(|r| (r.name, r.value, r.base)).collect();
        let opts = options(vec![("on_conflict", on_conflict.as_str().into())], account);
        let (answer,): (Vec<Dict>,) = self.call("Save", &(zone, wire, opts))?;
        Ok(results(&answer))
    }

    fn delete(&self, zone: &str, records: &[Delete<'_>], account: Account) -> Result<Vec<WriteResult>> {
        let wire: Vec<(&str, &str)> = records.iter().map(|r| (r.name, r.base)).collect();
        let (answer,): (Vec<Dict>,) = self.call("Delete", &(zone, wire, options(vec![], account)))?;
        Ok(results(&answer))
    }

    fn get(&self, zone: &str, name: &str) -> Result<Option<Record>> {
        let (found, record): (bool, Dict) = self.call("Get", &(zone, name))?;
        Ok(found.then(|| Record::from_map(&record)))
    }

    fn list(&self, zone: &str, after: &str, limit: u32) -> Result<Page> {
        let (records, next): (Vec<Dict>, String) = self.call("List", &(zone, after, limit))?;
        Ok(Page { records: records.iter().map(Record::from_map).collect(), next })
    }

    fn fetch_changes(&self, zone: &str, token: &str, limit: u32, account: Account) -> Result<Changes> {
        let limit = if limit > 0 { vec![("limit", i64::from(limit).into())] } else { vec![] };
        let opts = options(limit, account);
        let (records, next_token, more): (Vec<Dict>, String, bool) = self.call("FetchChanges", &(zone, token, opts))?;
        Ok(Changes { records: records.iter().map(Record::from_map).collect(), next_token, more })
    }

    fn put_asset(
        &self,
        zone: &str,
        (record, name): (&str, &str),
        file: BorrowedFd<'_>,
        base: &str,
        on_demand: bool,
        account: Account,
    ) -> Result<WriteResult> {
        let body = (zone, record, name, Fd::from(file), base, options(vec![("on_demand", on_demand.into())], account));
        let (result,): (Dict,) = parse(&self.send(self.timeout.saturating_add(COPY_TIME), "PutAsset", &body)?)?;
        Ok(WriteResult::from_map(&result))
    }

    fn remove_asset(&self, zone: &str, record: &str, name: &str, base: &str) -> Result<WriteResult> {
        let (result,): (Dict,) = self.call("RemoveAsset", &(zone, record, name, base))?;
        Ok(WriteResult::from_map(&result))
    }

    fn open_asset(&self, zone: &str, record: &str, name: &str, version: &str) -> Result<AssetState> {
        let (state, info): (String, Dict) = self.call("OpenAsset", &(zone, record, name, version))?;
        match AssetPlace::from_wire(&state) {
            AssetPlace::Here => match info.get("fd").map(|v| &**v) {
                Some(Value::Fd(fd)) => {
                    let fd =
                        fd.as_fd().try_clone_to_owned().map_err(|e| Error::new(ErrorKind::Failed, e.to_string()))?;
                    Ok(AssetState::Here(File::from(fd)))
                }
                _ => Err(Error::new(ErrorKind::Failed, "OpenAsset answered here without a descriptor.")),
            },
            AssetPlace::NotHere => {
                let f = Fields::from_map(&info);
                Ok(AssetState::NotHere {
                    r#where: f.str("where"),
                    holder: f.dict("holder").map(|d| Device::from_fields(&d)),
                })
            }
            AssetPlace::Fetching => Ok(AssetState::Fetching),
            AssetPlace::Gone => Ok(AssetState::Gone),
        }
    }

    fn request_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply> {
        self.asset("RequestAsset", &(zone, record, name))
    }

    fn pin_asset(&self, zone: &str, record: &str, name: &str, pinned: bool) -> Result<AssetReply> {
        self.asset("PinAsset", &(zone, record, name, pinned))
    }

    fn evict_asset(&self, zone: &str, record: &str, name: &str) -> Result<AssetReply> {
        self.asset("EvictAsset", &(zone, record, name))
    }

    fn lease(&self, zone: &str, record: &str, seconds: u32, take_over: bool) -> Result<Lease> {
        let (lease,): (Dict,) = self.call("Lease", &(zone, record, seconds, take_over))?;
        Ok(Lease::from_map(&lease))
    }

    fn release(&self, zone: &str, record: &str) -> Result<Lease> {
        let (lease,): (Dict,) = self.call("Release", &(zone, record))?;
        Ok(Lease::from_map(&lease))
    }

    fn get_lease(&self, zone: &str, record: &str) -> Result<Lease> {
        let (lease,): (Dict,) = self.call("GetLease", &(zone, record))?;
        Ok(Lease::from_map(&lease))
    }

    fn resolve_siblings(&self, zone: &str, record: &str, keep: &str) -> Result<WriteResult> {
        let (result,): (Dict,) = self.call("ResolveSiblings", &(zone, record, keep))?;
        Ok(WriteResult::from_map(&result))
    }

    fn delete_zone(&self, zone: &str) -> Result<()> {
        self.send(self.timeout, "DeleteZone", &(zone,)).map(drop)
    }

    fn subscribe(&self, zones: &[&str]) -> Result<Signals> {
        let zones: Vec<String> = zones.iter().map(|z| (*z).to_owned()).collect();
        async_io::block_on(within(self.timeout, async {
            let conn = connection().await?;
            let signals = MatchRule::builder()
                .msg_type(MessageType::Signal)
                .interface(PORTAL_INTERFACE)?
                .path(PORTAL_PATH)?
                .build();
            let owners = MatchRule::builder()
                .msg_type(MessageType::Signal)
                .sender(BUS)?
                .interface(BUS)?
                .member("NameOwnerChanged")?
                .arg(0, PORTAL_BUS_NAME)?
                .build();
            // Both streams exist before Subscribe, so nothing sent in between is lost.
            let owners = MessageStream::for_match_rule(owners, &conn, Some(QUEUED_SIGNALS)).await?;
            let signals = MessageStream::for_match_rule(signals, &conn, Some(QUEUED_SIGNALS)).await?;
            let owner = start(&conn, &zones).await?;
            let mailbox = Arc::new(Mailbox::with_status(newest_status));
            let pump = Pump { conn: conn.clone(), zones, owner: Some(owner), mailbox: mailbox.clone() };
            // On the connection's executor, so the bus is read whether or not the app reads its signals: a full
            // stream would hold up every call on the connection.
            let task = conn.executor().spawn(pump.run(signals, owners), "luma-sync signals");
            Ok(Signals::new(mailbox, Some(Box::new(task))))
        }))
    }
}

/// Subscribes, and answers the unique name of the portal that took it: the answer comes from the name's owner, and
/// the bus, not the sender, writes it.
async fn start(conn: &Connection, zones: &[String]) -> Result<String> {
    let reply = method(conn, "Subscribe", &(zones,)).await?;
    let owner = reply.header().sender().map(|s| s.to_string());
    owner.ok_or_else(|| Error::new(ErrorKind::Failed, "The portal's answer has no sender."))
}

struct Pump {
    conn: Connection,
    zones: Vec<String>,
    /// The portal that has our subscription; `None` while it is away. Only its signals are taken.
    owner: Option<String>,
    mailbox: Arc<Mailbox>,
}

enum Step {
    Signal(Option<zbus::Result<Message>>),
    Owner(Option<zbus::Result<Message>>),
    Retry,
}

impl Pump {
    async fn run(mut self, mut signals: MessageStream, mut owners: MessageStream) {
        let mut wait = RETRY.0;
        loop {
            let away = self.owner.is_none();
            let retry = async {
                if !away {
                    pending::<()>().await;
                }
                Timer::after(wait).await;
                Step::Retry
            };
            let messages =
                future::or(async { Step::Owner(owners.next().await) }, async { Step::Signal(signals.next().await) });
            match future::or(messages, retry).await {
                Step::Signal(None) | Step::Owner(None) => break self.mailbox.end(),
                Step::Signal(Some(Err(_))) | Step::Owner(Some(Err(_))) => {}
                Step::Signal(Some(Ok(message))) => {
                    let from_portal =
                        self.owner.is_some() && message.header().sender().map(|s| s.as_str()) == self.owner.as_deref();
                    if from_portal && !read(&message, &self.zones).is_none_or(|event| self.mailbox.push(event)) {
                        break;
                    }
                }
                Step::Owner(Some(Ok(message))) => {
                    if message.header().sender().map(|s| s.as_str()) != Some(BUS) {
                        continue; // only the bus says who owns a name
                    }
                    let Ok((_, _, new)) = message.body().deserialize::<(String, String, String)>() else {
                        continue;
                    };
                    if self.owner.as_deref() == Some(new.as_str()) {
                        continue; // the start of the portal that already has our subscription
                    }
                    (self.owner, wait) = (None, RETRY.0);
                    if !new.is_empty() && !self.again().await {
                        wait *= 2;
                    }
                }
                // Nobody has the name: this call starts the portal, as any call does.
                Step::Retry => wait = if self.again().await { RETRY.0 } else { (wait * 2).min(RETRY.1) },
            }
        }
    }

    /// Subscribes to a portal that came back, and tells the app to fetch what it may have missed.
    async fn again(&mut self) -> bool {
        let Ok(owner) = within(DEFAULT_TIMEOUT, start(&self.conn, &self.zones)).await else {
            return false;
        };
        self.owner = Some(owner);
        HELD.lock().unwrap_or_else(|e| e.into_inner()).now = None;
        let status = within(DEFAULT_TIMEOUT, method(&self.conn, "GetStatus", &())).await;
        if let Ok((reply, (status,))) = status.and_then(|reply| parse::<(Dict,)>(&reply).map(|status| (reply, status)))
        {
            let status = StatusInfo::from_map(&status, None);
            heard(&reply, &status);
            self.mailbox.push(Event::StatusChanged(status));
        }
        for zone in &self.zones {
            let (siblings, leases) = (vec![], vec![]);
            self.mailbox.push(Event::Changed { zone: zone.clone(), siblings, leases, reset: false, missed: true });
        }
        true
    }
}

/// The event in a portal signal; `None` for an unknown signal or a zone another subscription of this app asked for.
fn read(message: &Message, zones: &[String]) -> Option<Event> {
    let header = message.header();
    let body = message.body();
    match header.member()?.as_str() {
        "Changed" => {
            let (zone, details): (String, Dict) = body.deserialize().ok()?;
            let f = Fields::from_map(&details);
            zones.contains(&zone).then(|| Event::Changed {
                zone,
                siblings: f.strs("siblings"),
                leases: f.strs("leases"),
                reset: f.bool("reset"),
                missed: false,
            })
        }
        "AssetChanged" => {
            let (zone, record, name, progress): (String, String, String, Dict) = body.deserialize().ok()?;
            let f = Fields::from_map(&progress);
            let place = AssetPlace::from_wire(&f.str("state"));
            zones.contains(&zone).then(|| Event::AssetChanged {
                zone,
                record,
                name,
                place,
                done: f.int("done"),
                total: f.int("total"),
            })
        }
        "StatusChanged" => {
            let (status,): (Dict,) = body.deserialize().ok()?;
            let status = StatusInfo::from_map(&status, None);
            heard(message, &status);
            Some(Event::StatusChanged(status))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_call_without_an_answer_times_out_as_its_own_error() {
        let silent = within(Duration::from_millis(10), pending::<Result<()>>());
        assert_eq!(async_io::block_on(silent).unwrap_err().kind(), ErrorKind::TimedOut);
        assert_eq!(async_io::block_on(within(Duration::MAX, async { Ok(1) })), Ok(1));
        for name in ["org.freedesktop.DBus.Error.NoReply", "org.projectluma.portal.Sync.Error.TimedOut"] {
            assert_eq!(Error::from_dbus(name, "late").kind(), ErrorKind::TimedOut);
        }
    }
}
