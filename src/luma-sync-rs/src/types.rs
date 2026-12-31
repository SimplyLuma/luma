// SPDX-License-Identifier: Apache-2.0
//! The portal's values as Rust types, and how they are read from its `a{sv}` dictionaries.
//!
//! Times are milliseconds since the Unix epoch, UTC (`_ms`, `i64`), and sizes are as the wire carries them.

use std::collections::HashMap;
use std::fmt;
use std::fs::File;

use zbus::zvariant::{OwnedValue, Value};

// ---------------------------------------------------------------- enums

/// Whether the app's data leaves the device.
///
/// When several apply, the first of these wins: `Revoked`, `Suspended`, `Unverified`, `Unavailable`,
/// `NotApproved`, `NoAccount`, `Off`, `NotAllowed`, `Offered`, `Available`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Status {
    /// The app's data syncs.
    Available,
    /// The person turned Sync off. Writes are kept and answered `Queued`.
    Off,
    /// The device isn't in Luma Connect Sync (not signed in, or the account isn't approved for Sync).
    /// Writes are kept and answered `Queued`.
    NoAccount,
    /// The person turned sync off for this app. Writes are kept and answered `Queued`.
    NotAllowed,
    /// The person hasn't answered the offer to sync this app yet. Writes are kept and answered `Queued`.
    Offered,
    /// The app's publisher can't be verified (unsigned or local build): nothing is stored and every call but
    /// status is refused.
    Unverified,
    /// Luma hasn't approved this app, or this zone label, or approved another publisher's build.
    /// Writes are kept and answered `Queued`.
    NotApproved,
    /// Luma paused the app's approval. Writes are answered `Local` and stay on this device.
    Suspended,
    /// Luma withdrew the app's approval. Writes are answered `Local` and stay on this device.
    Revoked,
    /// There is no Sync portal on this system. The app keeps its own data; nothing syncs.
    Unavailable,
}

impl Status {
    /// The wire name (`"available"`, `"not-approved"`, …).
    pub fn as_str(self) -> &'static str {
        match self {
            Status::Available => "available",
            Status::Off => "off",
            Status::NoAccount => "no-account",
            Status::NotAllowed => "not-allowed",
            Status::Offered => "offered",
            Status::Unverified => "unverified",
            Status::NotApproved => "not-approved",
            Status::Suspended => "suspended",
            Status::Revoked => "revoked",
            Status::Unavailable => "unavailable",
        }
    }

    /// The status for a wire name; an unknown name is `Unavailable`.
    pub fn from_wire(text: &str) -> Status {
        match text {
            "available" => Status::Available,
            "off" => Status::Off,
            "no-account" => Status::NoAccount,
            "not-allowed" => Status::NotAllowed,
            "offered" => Status::Offered,
            "unverified" => Status::Unverified,
            "not-approved" => Status::NotApproved,
            "suspended" => Status::Suspended,
            "revoked" => Status::Revoked,
            _ => Status::Unavailable,
        }
    }

    /// True when writes are kept on the device and leave once the status changes (`Off`, `NoAccount`,
    /// `NotAllowed`, `Offered`, `NotApproved`).
    pub fn queues(self) -> bool {
        matches!(self, Status::Off | Status::NoAccount | Status::NotAllowed | Status::Offered | Status::NotApproved)
    }
}

impl fmt::Display for Status {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// What a write did.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Outcome {
    /// Written over the base the app named; leaves in the next sync cycle.
    Saved,
    /// The base was stale: the write was kept and the other version became a sibling (or the other way round).
    KeptBoth,
    /// The base was stale and the write asked [`OnConflict::Fail`], or it was a delete: nothing changed and the
    /// result carries the current record.
    Conflict,
    /// It would have made a fifth version: nothing changed. Resolve the siblings first.
    TooManySiblings,
    /// Kept on the device; it leaves when Sync can send it, and always resolves as keep-both.
    Queued,
    /// Saved on this device only and never synced (Luma suspended or revoked the app).
    Local,
    /// An outcome this crate doesn't know yet, by its wire name.
    Other(String),
}

impl Outcome {
    /// The outcome for a wire name (`"saved"`, `"kept-both"`, …).
    pub fn from_wire(text: &str) -> Outcome {
        match text {
            "saved" => Outcome::Saved,
            "kept-both" => Outcome::KeptBoth,
            "conflict" => Outcome::Conflict,
            "too-many-siblings" => Outcome::TooManySiblings,
            "queued" => Outcome::Queued,
            "local" => Outcome::Local,
            other => Outcome::Other(other.to_owned()),
        }
    }
}

/// What a write over a stale base does.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum OnConflict {
    /// Keep both versions; the older one becomes a sibling (default).
    #[default]
    KeepBoth,
    /// Fail with the current value so the app merges. Only for a write answered while the app waits: a queued
    /// write has no one to fail to and always keeps both.
    Fail,
}

impl OnConflict {
    /// The wire name.
    pub fn as_str(self) -> &'static str {
        match self {
            OnConflict::KeepBoth => "keep-both",
            OnConflict::Fail => "fail",
        }
    }
}

/// The class of one of the person's devices.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum DeviceClass {
    /// Not known.
    #[default]
    Unknown,
    /// A laptop or desktop.
    Computer,
    /// A phone, tablet or handheld console.
    Handheld,
    /// A TV or set-top box.
    Tv,
}

impl DeviceClass {
    /// The class for a wire name (`"computer"`, `"handheld"`, `"tv"`).
    pub fn from_wire(text: &str) -> DeviceClass {
        match text {
            "computer" => DeviceClass::Computer,
            "handheld" => DeviceClass::Handheld,
            "tv" => DeviceClass::Tv,
            _ => DeviceClass::Unknown,
        }
    }
}

/// Where an asset's bytes are, as `AssetChanged` reports it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum AssetPlace {
    /// On this device.
    Here,
    /// On another device (on-demand assets).
    NotHere,
    /// On its way to this device.
    Fetching,
    /// No such asset or version.
    Gone,
}

impl AssetPlace {
    /// The place for a wire name; an unknown name is `Gone`.
    pub fn from_wire(text: &str) -> AssetPlace {
        match text {
            "here" => AssetPlace::Here,
            "not-here" => AssetPlace::NotHere,
            "fetching" => AssetPlace::Fetching,
            _ => AssetPlace::Gone,
        }
    }
}

/// The answer to opening an asset.
#[derive(Debug)]
pub enum AssetState {
    /// The bytes are here: a read-only file of a private, sealed copy.
    Here(File),
    /// The bytes are on another device (an on-demand asset).
    NotHere {
        /// Where, for people: "On Dell XPS 14 · offline". May be empty.
        r#where: String,
        /// The device that holds them, when known.
        holder: Option<Device>,
    },
    /// On its way to this device; `AssetChanged` reports progress.
    Fetching,
    /// No such asset or version, or the version was resolved.
    Gone,
}

/// The answer to asking for, pinning or evicting an asset.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AssetReply {
    /// Where the bytes are now.
    pub place: AssetPlace,
    /// For [`AssetPlace::NotHere`]: where, for people ("On Dell XPS 14 · offline"). May be empty.
    pub r#where: String,
}

// ---------------------------------------------------------------- flags

macro_rules! flags {
    ($(#[$doc:meta])* $name:ident { $($(#[$fdoc:meta])* $flag:ident = $value:expr,)* }) => {
        $(#[$doc])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
        pub struct $name(pub u32);

        impl $name {
            $($(#[$fdoc])* pub const $flag: $name = $name($value);)*

            /// No flag set.
            pub const fn empty() -> $name {
                $name(0)
            }

            /// The raw bits.
            pub const fn bits(self) -> u32 {
                self.0
            }

            /// True when every flag in `other` is set.
            pub const fn contains(self, other: $name) -> bool {
                self.0 & other.0 == other.0
            }

            /// True when no flag is set.
            pub const fn is_empty(self) -> bool {
                self.0 == 0
            }
        }

        impl std::ops::BitOr for $name {
            type Output = $name;
            fn bitor(self, other: $name) -> $name {
                $name(self.0 | other.0)
            }
        }

        impl std::ops::BitAnd for $name {
            type Output = $name;
            fn bitand(self, other: $name) -> $name {
                $name(self.0 & other.0)
            }
        }
    };
}

flags! {
    /// What is special about one version of a record (`LumaSyncRecordFlags`).
    RecordFlags {
        /// The record was deleted (only in changes).
        DELETED = 1 << 0,
        /// This device's write is still waiting to leave.
        QUEUED = 1 << 1,
        /// A queued write would have made a fifth version and is held until the app resolves the siblings.
        HELD = 1 << 2,
        /// A queued delete was dropped: another device had written a version it wasn't made over. Nothing is lost.
        DELETE_DROPPED = 1 << 3,
        /// This is a sibling, not the current version.
        SIBLING = 1 << 4,
        /// Written by this device.
        MINE = 1 << 5,
        /// Written while Luma had suspended or revoked the app; it stays on this device.
        LOCAL_ONLY = 1 << 6,
    }
}

flags! {
    /// What an asset is and where its bytes are (`LumaSyncAssetFlags`). No flag: an inline asset.
    AssetFlags {
        /// An on-demand asset: device-held, at most 16 GB; the bytes move when a device asks or pins.
        ON_DEMAND = 1 << 0,
        /// The bytes are on this device now.
        HERE = 1 << 1,
        /// The person or the app pinned it here.
        PINNED = 1 << 2,
    }
}

// ---------------------------------------------------------------- values

/// One of the person's devices as this app sees it.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Device {
    /// A handle stable for this app only; two apps get different handles for one device.
    pub handle: String,
    /// The name the person gave the device ("Living room TV").
    pub name: String,
    /// The device's class.
    pub class: DeviceClass,
    /// True for this device.
    pub mine: bool,
}

/// One asset of a record, without its bytes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AssetInfo {
    /// The asset's name.
    pub name: String,
    /// Its size in bytes.
    pub size: u64,
    /// Inline or on-demand, and whether the bytes are here.
    pub flags: AssetFlags,
}

/// One version of a record: the current one or a sibling.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Record {
    /// The record's name.
    pub name: String,
    /// The version; empty for a record that doesn't exist (deleted).
    pub version: String,
    /// The opaque value.
    pub value: Vec<u8>,
    /// When it was written, in milliseconds since the Unix epoch, UTC (from the hybrid logical clock).
    pub time_ms: i64,
    /// Flags.
    pub flags: RecordFlags,
    /// The record's assets.
    pub assets: Vec<AssetInfo>,
    /// The other live versions, each to show "from Living room TV, 21:04".
    pub siblings: Vec<Record>,
    /// The device that wrote this version.
    pub writer: Option<Device>,
    /// The device that resolved siblings into this version, if any.
    pub resolved_by: Option<Device>,
}

/// What one record's write did, and the record as it now is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WriteResult {
    /// The record's name.
    pub name: String,
    /// What happened.
    pub outcome: Outcome,
    /// The record now (for a conflict or too-many-siblings: the current record with its siblings).
    pub record: Record,
}

/// Records changed since a token.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Changes {
    /// The changed records, deleted ones with [`RecordFlags::DELETED`] and no value.
    pub records: Vec<Record>,
    /// The next token. Save it only once the records are applied.
    pub next_token: String,
    /// More changes wait: fetch again with `next_token`.
    pub more: bool,
}

impl Changes {
    /// The token was from before the zone was deleted, restored or lost on this device, so no change could say what
    /// went. `next_token` is empty and `more` is true: going on from it fetches everything there is now. A record
    /// you have that doesn't come isn't in Sync any more; keep your own copy of it.
    pub fn reset(&self) -> bool {
        self.more && self.next_token.is_empty()
    }
}

/// One page of [`crate::Store::list`].
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Page {
    /// Records in name order.
    pub records: Vec<Record>,
    /// The name to pass as `after` for the next page; empty on the last page.
    pub next: String,
}

/// Who holds a record's lease and until when. Advisory: it never blocks a write.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Lease {
    /// The record's name.
    pub record: String,
    /// The holder; `None` when there is no lease.
    pub holder: Option<Device>,
    /// Until when, in milliseconds since the Unix epoch, UTC; 0 when there is no lease.
    pub until_ms: i64,
    /// True when this device holds it.
    pub mine: bool,
    /// True while an unexpired lease exists.
    pub active: bool,
}

/// The app's usage on this account and its limits, as the device knows them.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Usage {
    /// Record bytes stored.
    pub record_bytes: i64,
    /// Record bytes allowed.
    pub record_bytes_limit: i64,
    /// Inline asset bytes stored.
    pub asset_bytes: i64,
    /// Inline asset bytes allowed.
    pub asset_bytes_limit: i64,
    /// Live records.
    pub records: i64,
    /// Records allowed.
    pub records_limit: i64,
    /// Zones.
    pub zones: i64,
    /// Zones allowed.
    pub zones_limit: i64,
    /// Bytes waiting in the outbox.
    pub outbox_bytes: i64,
    /// The outbox cap.
    pub outbox_bytes_limit: i64,
    /// Writes held until the app resolves siblings.
    pub held: i64,
    /// The limit holding writes back, if any (`record_bytes`, `outbox_bytes`, …); empty when none.
    pub limited_by: String,
}

/// The answer to `GetStatus`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StatusInfo {
    /// The status for the store's zone: the app's, or `NotApproved` for a label Luma hasn't approved.
    pub status: Status,
    /// The app's status as the service sent it.
    pub app_status: Status,
    /// This device, with this app's handle for it.
    pub device: Option<Device>,
    /// This device's class.
    pub device_class: DeviceClass,
    /// Usage and limits; `None` when the service keeps nothing for the app.
    pub usage: Option<Usage>,
    /// The zone labels Luma approved for the app; `None` when the service didn't say.
    pub labels: Option<Vec<String>>,
    /// Whose data this is: one value for each sign-in on this device, the same once it joins Sync, and another for
    /// every app and every device. `""` before anybody signed in; `None` from an older Luma, which doesn't say. Keep
    /// it beside the data you keep. When it is another one than that data's, put the data aside and fetch every zone
    /// from `""`; from `""` to a value nothing changes. After [`crate::Store::status`] your writes are for this account.
    pub account: Option<String>,
    /// The status of each zone the app has on this device.
    pub zones: HashMap<String, Status>,
}

impl StatusInfo {
    /// The status when there is no portal.
    pub fn unavailable() -> StatusInfo {
        StatusInfo {
            status: Status::Unavailable,
            app_status: Status::Unavailable,
            device: None,
            device_class: DeviceClass::Unknown,
            usage: None,
            labels: None,
            account: None,
            zones: HashMap::new(),
        }
    }

    /// The status for zone `label`: the app's, or `NotApproved` when Luma hasn't approved that label.
    pub fn for_zone(&self, label: &str) -> Status {
        let app = self.app_status;
        let overrides = matches!(app, Status::Revoked | Status::Suspended | Status::Unverified | Status::Unavailable);
        match &self.labels {
            Some(labels) if !overrides && !labels.iter().any(|l| l == label) => Status::NotApproved,
            _ => app,
        }
    }
}

/// A signal from the portal, after [`crate::Client::subscribe`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Event {
    /// Something changed in `zone` on another device, or a queued write has an outcome: fetch from your token.
    /// Never sent for a write answered while the app waited.
    Changed {
        /// The zone label.
        zone: String,
        /// Records that gained or lost siblings; the person may want to choose.
        siblings: Vec<String>,
        /// Records whose lease changed.
        leases: Vec<String>,
        /// The zone was deleted or restored, or the service restarted: fetch from an empty token.
        reset: bool,
        /// The portal restarted and signals may have been missed: fetch, and read again any lease you show.
        missed: bool,
    },
    /// An asset's bytes moved.
    AssetChanged {
        /// The zone label.
        zone: String,
        /// The record's name.
        record: String,
        /// The asset's name.
        name: String,
        /// Where the bytes are now.
        place: AssetPlace,
        /// Bytes here.
        done: i64,
        /// The asset's size.
        total: i64,
    },
    /// The app's status changed. Use [`StatusInfo::for_zone`] for one zone.
    StatusChanged(StatusInfo),
}

// ---------------------------------------------------------------- reading a{sv}

/// A borrowed view of one `a{sv}` dictionary.
pub(crate) struct Fields<'a>(Vec<(&'a str, &'a Value<'a>)>);

fn text(value: &Value<'_>) -> String {
    match value {
        Value::Value(boxed) => text(boxed),
        Value::Str(s) => s.as_str().to_owned(),
        _ => String::new(),
    }
}

fn inner<'a>(value: &'a Value<'a>) -> &'a Value<'a> {
    match value {
        Value::Value(boxed) => inner(boxed),
        other => other,
    }
}

impl<'a> Fields<'a> {
    pub(crate) fn from_map(map: &'a HashMap<String, OwnedValue>) -> Fields<'a> {
        Fields(map.iter().map(|(k, v)| (k.as_str(), &**v)).collect())
    }

    pub(crate) fn from_value(value: &'a Value<'a>) -> Option<Fields<'a>> {
        match inner(value) {
            Value::Dict(dict) => Some(Fields(
                dict.iter()
                    .filter_map(|(k, v)| match inner(k) {
                        Value::Str(s) => Some((s.as_str(), v)),
                        _ => None,
                    })
                    .collect(),
            )),
            _ => None,
        }
    }

    pub(crate) fn get(&self, key: &str) -> Option<&'a Value<'a>> {
        self.0.iter().find(|(k, _)| *k == key).map(|(_, v)| inner(v))
    }

    pub(crate) fn str(&self, key: &str) -> String {
        self.get(key).map(text).unwrap_or_default()
    }

    pub(crate) fn int(&self, key: &str) -> i64 {
        match self.get(key) {
            Some(Value::U8(n)) => i64::from(*n),
            Some(Value::I16(n)) => i64::from(*n),
            Some(Value::U16(n)) => i64::from(*n),
            Some(Value::I32(n)) => i64::from(*n),
            Some(Value::U32(n)) => i64::from(*n),
            Some(Value::I64(n)) => *n,
            Some(Value::U64(n)) => i64::try_from(*n).unwrap_or(i64::MAX),
            _ => 0,
        }
    }

    pub(crate) fn bool(&self, key: &str) -> bool {
        matches!(self.get(key), Some(Value::Bool(true)))
    }

    pub(crate) fn bytes(&self, key: &str) -> Vec<u8> {
        match self.get(key) {
            Some(Value::Array(array)) => {
                array.inner().iter().filter_map(|v| if let Value::U8(b) = v { Some(*b) } else { None }).collect()
            }
            _ => Vec::new(),
        }
    }

    pub(crate) fn strs(&self, key: &str) -> Vec<String> {
        match self.get(key) {
            Some(Value::Array(array)) => array
                .inner()
                .iter()
                .filter_map(|v| if let Value::Str(s) = inner(v) { Some(s.as_str().to_owned()) } else { None })
                .collect(),
            _ => Vec::new(),
        }
    }

    pub(crate) fn dict(&self, key: &str) -> Option<Fields<'a>> {
        self.get(key).and_then(Fields::from_value)
    }

    pub(crate) fn dicts(&self, key: &str) -> Vec<Fields<'a>> {
        match self.get(key) {
            Some(Value::Array(array)) => array.inner().iter().filter_map(Fields::from_value).collect(),
            _ => Vec::new(),
        }
    }
}

impl Device {
    pub(crate) fn from_fields(f: &Fields<'_>) -> Device {
        Device {
            handle: f.str("handle"),
            name: f.str("name"),
            class: DeviceClass::from_wire(&f.str("class")),
            mine: f.bool("mine"),
        }
    }
}

impl Record {
    pub(crate) fn from_fields(f: &Fields<'_>) -> Record {
        Record {
            name: f.str("name"),
            version: f.str("version"),
            value: f.bytes("value"),
            time_ms: f.int("time_ms"),
            flags: RecordFlags(f.int("flags") as u32),
            assets: f
                .dicts("assets")
                .iter()
                .map(|a| AssetInfo {
                    name: a.str("name"),
                    size: a.int("size").max(0) as u64,
                    flags: AssetFlags(a.int("flags") as u32),
                })
                .collect(),
            siblings: f.dicts("siblings").iter().map(Record::from_fields).collect(),
            writer: f.dict("writer").map(|d| Device::from_fields(&d)),
            resolved_by: f.dict("resolved_by").map(|d| Device::from_fields(&d)),
        }
    }

    pub(crate) fn from_map(map: &HashMap<String, OwnedValue>) -> Record {
        Record::from_fields(&Fields::from_map(map))
    }
}

impl WriteResult {
    pub(crate) fn from_map(map: &HashMap<String, OwnedValue>) -> WriteResult {
        let f = Fields::from_map(map);
        WriteResult {
            name: f.str("name"),
            outcome: Outcome::from_wire(&f.str("outcome")),
            record: f.dict("record").map(|r| Record::from_fields(&r)).unwrap_or_default(),
        }
    }
}

impl Lease {
    pub(crate) fn from_map(map: &HashMap<String, OwnedValue>) -> Lease {
        let f = Fields::from_map(map);
        Lease {
            record: f.str("record"),
            holder: f.dict("holder").map(|d| Device::from_fields(&d)),
            until_ms: f.int("until_ms"),
            mine: f.bool("mine"),
            active: f.bool("active"),
        }
    }
}

impl StatusInfo {
    /// Reads a `GetStatus` answer; `zone` names the store it is for (`None`: the app's status as sent).
    pub(crate) fn from_map(map: &HashMap<String, OwnedValue>, zone: Option<&str>) -> StatusInfo {
        let f = Fields::from_map(map);
        let usage = f.dict("usage").map(|u| {
            let limits = f.dict("limits");
            let limit = |key: &str| limits.as_ref().map_or(0, |l| l.int(key));
            Usage {
                record_bytes: u.int("record_bytes"),
                record_bytes_limit: limit("record_bytes"),
                asset_bytes: u.int("asset_bytes"),
                asset_bytes_limit: limit("asset_bytes"),
                records: u.int("records"),
                records_limit: limit("records"),
                zones: u.int("zones"),
                zones_limit: limit("zones"),
                outbox_bytes: u.int("outbox_bytes"),
                outbox_bytes_limit: limit("outbox_bytes"),
                held: u.int("held"),
                limited_by: u.str("limited_by"),
            }
        });
        let zones = f
            .dict("zones")
            .map(|z| z.0.iter().map(|(k, v)| (k.to_string(), Status::from_wire(&text(v)))).collect())
            .unwrap_or_default();
        let app_status = Status::from_wire(&f.str("status"));
        let mut info = StatusInfo {
            status: app_status,
            app_status,
            device: f.dict("device").map(|d| Device::from_fields(&d)),
            device_class: DeviceClass::from_wire(&f.str("device_class")),
            usage,
            labels: f.get("labels").map(|_| f.strs("labels")),
            account: f.get("account").map(|_| f.str("account")),
            zones,
        };
        if let Some(zone) = zone {
            info.status = info.for_zone(zone);
        }
        info
    }
}

// ---------------------------------------------------------------- validation

/// The longest record or asset name, in UTF-8 bytes.
pub const MAX_NAME_BYTES: usize = 255;
/// The largest record value.
pub const MAX_VALUE_BYTES: usize = 256 * 1024;
/// The most records in one call.
pub const MAX_RECORDS_PER_CALL: usize = 100;
/// The most assets on one record.
pub const MAX_ASSETS_PER_RECORD: usize = 32;
/// The largest inline asset.
pub const MAX_INLINE_ASSET_BYTES: u64 = 64 * 1024 * 1024;
/// The largest on-demand asset.
pub const MAX_ON_DEMAND_ASSET_BYTES: u64 = 16 * 1000 * 1000 * 1000;
/// The current version and up to three siblings.
pub const MAX_VERSIONS: usize = 4;
/// The longest lease, renewable.
pub const MAX_LEASE_SECONDS: u32 = 3600;

/// True for a zone label: `[a-z0-9][a-z0-9._-]{0,31}`.
pub fn is_valid_label(label: &str) -> bool {
    let bytes = label.as_bytes();
    let first = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    !bytes.is_empty()
        && bytes.len() <= 32
        && first(&bytes[0])
        && bytes[1..].iter().all(|b| first(b) || matches!(b, b'.' | b'_' | b'-'))
}

/// True for a record or asset name: 1 to 255 bytes of UTF-8 with no control characters.
pub fn is_valid_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= MAX_NAME_BYTES && !name.chars().any(|c| c < '\u{20}' || c == '\u{7f}')
}
