// SPDX-License-Identifier: Apache-2.0
//! Parsing and validation, without a bus.

use std::collections::HashMap;

use zbus::zvariant::{OwnedValue, Value};

use crate::*;

fn owned(value: Value<'static>) -> OwnedValue {
    OwnedValue::try_from(value).unwrap()
}

fn dict(pairs: Vec<(&str, Value<'static>)>) -> Value<'static> {
    let map: HashMap<String, Value<'static>> = pairs.into_iter().map(|(k, v)| (k.to_owned(), v)).collect();
    Value::from(map)
}

fn map(pairs: Vec<(&str, Value<'static>)>) -> HashMap<String, OwnedValue> {
    pairs.into_iter().map(|(k, v)| (k.to_owned(), owned(v))).collect()
}

fn device(name: &str, class: &str, mine: bool) -> Value<'static> {
    dict(vec![
        ("handle", Value::from("h1")),
        ("name", Value::from(name.to_owned())),
        ("class", Value::from(class.to_owned())),
        ("mine", Value::from(mine)),
    ])
}

fn record(name: &str, version: &str, value: &[u8], flags: u32, siblings: Vec<Value<'static>>) -> Value<'static> {
    let assets: Vec<Value<'static>> =
        vec![dict(vec![("name", Value::from("state")), ("size", Value::from(1500u64)), ("flags", Value::from(2u32))])];
    dict(vec![
        ("name", Value::from(name.to_owned())),
        ("version", Value::from(version.to_owned())),
        ("value", Value::from(value.to_vec())),
        ("time_ms", Value::from(1_765_400_640_000i64)),
        ("flags", Value::from(flags)),
        ("assets", Value::from(assets)),
        ("siblings", Value::from(siblings)),
        ("writer", device("Living room TV", "tv", false)),
    ])
}

#[test]
fn labels() {
    for good in ["saves", "a", "0", "library.v2", "a_b-c", &"x".repeat(32)] {
        assert!(is_valid_label(good), "{good}");
        assert!(Store::open(good).is_ok());
    }
    for bad in ["", "Saves", "-a", ".a", "_a", "a b", "a/b", "ä", &"x".repeat(33)] {
        assert!(!is_valid_label(bad), "{bad}");
        assert_eq!(Store::open(bad).unwrap_err().kind(), ErrorKind::Invalid);
    }
}

#[test]
fn names() {
    assert!(is_valid_name("slot 1 · ünïcode"));
    assert!(is_valid_name(&"x".repeat(255)));
    assert!(!is_valid_name(&"x".repeat(256)));
    assert!(!is_valid_name(""));
    assert!(!is_valid_name("a\0b"));
    assert!(!is_valid_name("a\u{7f}"));
}

#[test]
fn local_checks_fail_before_the_bus() {
    let store = Store::open("saves").unwrap();
    let big = vec![0u8; MAX_VALUE_BYTES + 1];
    let err = store.put(&[Put { name: "s", value: &big, base: "" }], OnConflict::KeepBoth).unwrap_err();
    assert_eq!(err.kind(), ErrorKind::TooLarge);
    let err = store.put(&[], OnConflict::KeepBoth).unwrap_err();
    assert_eq!(err.kind(), ErrorKind::Invalid);
    let long = "x".repeat(256);
    assert_eq!(store.get(&long).unwrap_err().kind(), ErrorKind::TooLarge);
    assert_eq!(store.lease("s", 0, false).unwrap_err().kind(), ErrorKind::Invalid);
    assert_eq!(store.lease("s", 3601, false).unwrap_err().kind(), ErrorKind::Invalid);
    assert_eq!(Client::portal().subscribe(&["Bad"]).err().unwrap().kind(), ErrorKind::Invalid);
}

#[test]
fn records_parse_with_siblings_assets_and_writer() {
    let sibling = record("slot1", &"b".repeat(32), b"level 2", RecordFlags::SIBLING.bits(), vec![]);
    let top = map(vec![(
        "record",
        record("slot1", &"a".repeat(32), b"level 3", (RecordFlags::QUEUED | RecordFlags::MINE).bits(), vec![sibling]),
    )]);
    let mut result = top.clone();
    result.insert("name".into(), owned(Value::from("slot1")));
    result.insert("outcome".into(), owned(Value::from("kept-both")));
    let w = WriteResult::from_map(&result);
    assert_eq!(w.outcome, Outcome::KeptBoth);
    let r = &w.record;
    assert_eq!(r.value, b"level 3");
    assert_eq!(r.time_ms, 1_765_400_640_000);
    assert!(r.flags.contains(RecordFlags::QUEUED) && r.flags.contains(RecordFlags::MINE));
    assert!(!r.flags.contains(RecordFlags::HELD));
    assert_eq!(r.assets, vec![AssetInfo { name: "state".into(), size: 1500, flags: AssetFlags::HERE }]);
    let writer = r.writer.as_ref().unwrap();
    assert_eq!((writer.name.as_str(), writer.class, writer.mine), ("Living room TV", DeviceClass::Tv, false));
    assert_eq!(r.siblings.len(), 1);
    assert_eq!(r.siblings[0].value, b"level 2");
    assert!(r.siblings[0].flags.contains(RecordFlags::SIBLING));
    assert!(r.resolved_by.is_none());
}

#[test]
fn flag_values_match_luma_sync_h() {
    let record = [
        (RecordFlags::DELETED, 1),
        (RecordFlags::QUEUED, 2),
        (RecordFlags::HELD, 4),
        (RecordFlags::DELETE_DROPPED, 8),
        (RecordFlags::SIBLING, 16),
        (RecordFlags::MINE, 32),
        (RecordFlags::LOCAL_ONLY, 64),
    ];
    for (flag, bits) in record {
        assert_eq!(flag.bits(), bits);
    }
    assert_eq!((AssetFlags::ON_DEMAND.bits(), AssetFlags::HERE.bits(), AssetFlags::PINNED.bits()), (1, 2, 4));
    assert!(RecordFlags::empty().is_empty());
}

#[test]
fn outcomes_and_statuses_round_trip() {
    for (wire, outcome) in [
        ("saved", Outcome::Saved),
        ("kept-both", Outcome::KeptBoth),
        ("conflict", Outcome::Conflict),
        ("too-many-siblings", Outcome::TooManySiblings),
        ("queued", Outcome::Queued),
        ("local", Outcome::Local),
    ] {
        assert_eq!(Outcome::from_wire(wire), outcome);
    }
    assert_eq!(Outcome::from_wire("later"), Outcome::Other("later".into()));
    for status in [
        Status::Available,
        Status::Off,
        Status::NoAccount,
        Status::NotAllowed,
        Status::Offered,
        Status::Unverified,
        Status::NotApproved,
        Status::Suspended,
        Status::Revoked,
        Status::Unavailable,
    ] {
        assert_eq!(Status::from_wire(status.as_str()), status);
    }
    assert_eq!(Status::from_wire("something-new"), Status::Unavailable);
    assert!(Status::Offered.queues() && !Status::Revoked.queues() && !Status::Available.queues());
}

#[test]
fn status_parses_usage_and_zone_approval() {
    let usage = dict(vec![
        ("record_bytes", Value::from(2048i64)),
        ("outbox_bytes", Value::from(100i64)),
        ("held", Value::from(1i64)),
        ("limited_by", Value::from("outbox_bytes")),
    ]);
    let limits =
        dict(vec![("record_bytes", Value::from(100_000_000i64)), ("outbox_bytes", Value::from(64_000_000i64))]);
    let zones = dict(vec![("saves", Value::from("available")), ("extras", Value::from("not-approved"))]);
    let wire = map(vec![
        ("status", Value::from("available")),
        ("device", device("Desk", "computer", true)),
        ("device_class", Value::from("computer")),
        ("usage", usage),
        ("limits", limits),
        ("labels", Value::from(vec!["saves".to_owned(), "library".to_owned()])),
        ("zones", zones),
    ]);
    let saves = StatusInfo::from_map(&wire, Some("saves"));
    assert_eq!(saves.status, Status::Available);
    assert_eq!(saves.device_class, DeviceClass::Computer);
    assert!(saves.device.as_ref().unwrap().mine);
    let usage = saves.usage.as_ref().unwrap();
    assert_eq!(
        (usage.record_bytes, usage.record_bytes_limit, usage.outbox_bytes_limit),
        (2048, 100_000_000, 64_000_000)
    );
    assert_eq!(usage.limited_by, "outbox_bytes");
    assert_eq!(saves.zones.get("extras"), Some(&Status::NotApproved));
    let extras = StatusInfo::from_map(&wire, Some("extras"));
    assert_eq!(extras.status, Status::NotApproved, "a label Luma hasn't approved");
    assert_eq!(extras.app_status, Status::Available);

    let mut revoked = wire.clone();
    revoked.insert("status".into(), owned(Value::from("revoked")));
    assert_eq!(StatusInfo::from_map(&revoked, Some("extras")).status, Status::Revoked, "revoked outranks not-approved");

    let unverified = map(vec![("status", Value::from("unverified")), ("device_class", Value::from("tv"))]);
    let info = StatusInfo::from_map(&unverified, Some("saves"));
    assert_eq!((info.status, info.device_class), (Status::Unverified, DeviceClass::Tv));
    assert!(info.usage.is_none() && info.labels.is_none());
}

#[test]
fn leases_parse() {
    let held = map(vec![
        ("record", Value::from("slot1")),
        ("until_ms", Value::from(1_765_404_240_000i64)),
        ("mine", Value::from(false)),
        ("active", Value::from(true)),
        ("holder", device("Living room TV", "tv", false)),
    ]);
    let lease = Lease::from_map(&held);
    assert!(lease.active && !lease.mine);
    assert_eq!(lease.holder.unwrap().name, "Living room TV");
    let none = map(vec![
        ("record", Value::from("slot1")),
        ("until_ms", Value::from(0i64)),
        ("mine", Value::from(false)),
        ("active", Value::from(false)),
    ]);
    let lease = Lease::from_map(&none);
    assert!(!lease.active && lease.holder.is_none() && lease.until_ms == 0);
}

#[test]
fn errors_map_from_dbus_names() {
    let quota = Error::from_dbus(
        "org.projectluma.portal.Sync.Error.Quota",
        "record_bytes: This app's records are using all their space.",
    );
    assert_eq!(quota.kind(), ErrorKind::Quota);
    assert_eq!(quota.limit(), Some("record_bytes"));
    let rate = Error::from_dbus("org.projectluma.portal.Sync.Error.RateLimited", "rate_writes: later");
    assert_eq!((rate.kind(), rate.limit()), (ErrorKind::RateLimited, Some("rate_writes")));
    let invalid = Error::from_dbus("org.projectluma.portal.Sync.Error.Invalid", "nope: not a limit");
    assert_eq!((invalid.kind(), invalid.limit()), (ErrorKind::Invalid, None));
    for suffix in ["TooLarge", "BadDescriptor", "TimedOut", "NotFound", "Refused", "Failed", "NotSupported"] {
        let e = Error::from_dbus(&format!("{ERROR_PREFIX}{suffix}"), "x");
        assert_eq!(Some(e.kind()), ErrorKind::from_suffix(suffix));
    }
    for name in [
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownMethod",
    ] {
        assert_eq!(Error::from_dbus(name, "").kind(), ErrorKind::Unavailable, "{name}");
    }
    assert_eq!(Error::from_dbus("org.freedesktop.DBus.Error.NoReply", "late").kind(), ErrorKind::TimedOut);
    let other = Error::from_dbus("org.freedesktop.DBus.Error.AccessDenied", "no");
    assert_eq!(other.kind(), ErrorKind::Failed);
    assert!(other.message().contains("AccessDenied"));
    assert_eq!(Error::from_dbus("org.projectluma.portal.Sync.Error.Bogus", "x").kind(), ErrorKind::Failed);
}
