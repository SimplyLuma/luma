// SPDX-License-Identifier: Apache-2.0
//! The fake against the service's rules, case by case.
#![cfg(feature = "fake")]

mod app;

use std::io::Read;
use std::sync::mpsc::RecvTimeoutError;
use std::time::Duration;

use luma_sync::fake::{Fake, FakeDevice};
use luma_sync::*;

const KEEP: OnConflict = OnConflict::KeepBoth;

fn desk() -> (Fake, FakeDevice, Store) {
    let fake = Fake::new();
    let device = fake.device("Test desk", DeviceClass::Computer);
    let store = device.client().store("saves").unwrap();
    (fake, device, store)
}

/// A desk and a TV that both follow the zone.
fn pair() -> (Fake, [FakeDevice; 2], [Store; 2], [Signals; 2]) {
    let (fake, desk, at_desk) = desk();
    let tv = fake.device("Living room TV", DeviceClass::Tv);
    let on_tv = tv.client().store("saves").unwrap();
    let signals = [at_desk.subscribe().unwrap(), on_tv.subscribe().unwrap()];
    (fake, [desk, tv], [at_desk, on_tv], signals)
}

fn put(store: &Store, name: &str, value: &str, base: &str) -> WriteResult {
    store.put(&[Put { name, value: value.as_bytes(), base }], KEEP).unwrap().remove(0)
}

fn save(store: &Store, name: &str, value: &str) -> WriteResult {
    let base = store.get(name).unwrap().map(|r| r.version).unwrap_or_default();
    put(store, name, value, &base)
}

fn delete(store: &Store, name: &str, base: &str) -> Outcome {
    store.delete(&[Delete { name, base }]).unwrap().remove(0).outcome
}

/// The current value, then the siblings'.
fn values(store: &Store, name: &str) -> Vec<String> {
    let Some(record) = store.get(name).unwrap() else { return vec![] };
    let text = |r: &Record| String::from_utf8(r.value.clone()).unwrap();
    std::iter::once(text(&record)).chain(record.siblings.iter().map(text)).collect()
}

fn flags(store: &Store, name: &str) -> RecordFlags {
    store.get(name).unwrap().unwrap().flags
}

fn events(signals: &mut Signals) -> Vec<Event> {
    std::iter::from_fn(|| signals.recv_timeout(Duration::ZERO).ok()).collect()
}

fn changed(siblings: &[&str]) -> Event {
    let siblings = siblings.iter().map(|s| s.to_string()).collect();
    Event::Changed { zone: "saves".into(), siblings, leases: vec![], reset: false, missed: false }
}

fn read(state: AssetState) -> Vec<u8> {
    let AssetState::Here(mut file) = state else { panic!("expected here, got {state:?}") };
    let mut bytes = vec![];
    file.read_to_end(&mut bytes).unwrap();
    bytes
}

#[test]
fn the_same_app_runs_on_the_fake() {
    let (_fake, device, _) = desk();
    app::uses_sync(&device.client());
}

#[test]
fn a_write_reaches_the_other_devices_when_both_sync() {
    let (fake, [desk, tv], [at_desk, on_tv], [mut heard_at_desk, mut heard_on_tv]) = pair();
    assert_eq!(put(&at_desk, "slot1", "a", "").outcome, Outcome::Saved);
    assert!(flags(&at_desk, "slot1").contains(RecordFlags::QUEUED | RecordFlags::MINE));
    tv.sync();
    assert!(on_tv.get("slot1").unwrap().is_none());
    desk.sync();
    assert_eq!(flags(&at_desk, "slot1"), RecordFlags::MINE);
    tv.sync();
    let record = on_tv.get("slot1").unwrap().unwrap();
    assert_eq!((record.value.as_slice(), record.flags), (&b"a"[..], RecordFlags::empty()));
    assert_eq!(record.writer.unwrap().class, DeviceClass::Computer);
    assert_eq!(events(&mut heard_on_tv), [changed(&["slot1"])]);
    fake.sync_all();
    assert_eq!(events(&mut heard_at_desk), []); // its own write, answered while it waited
}

#[test]
fn a_device_fetches_only_zones_it_subscribed_to_or_wrote_in() {
    let (fake, _, at_desk) = desk();
    let on_tv = fake.device("Living room TV", DeviceClass::Tv).client().store("saves").unwrap();
    put(&at_desk, "slot1", "a", "");
    fake.sync_all();
    assert!(on_tv.get("slot1").unwrap().is_none());
    drop(on_tv.subscribe().unwrap());
    fake.sync_all();
    assert_eq!(values(&on_tv, "slot1"), ["a"]);
}

#[test]
fn a_stale_base_keeps_both_or_fails_and_a_fifth_version_is_refused() {
    let (_fake, _, store) = desk();
    put(&store, "slot1", "a", "");
    let both = put(&store, "slot1", "b", "");
    assert_eq!(both.outcome, Outcome::KeptBoth);
    assert!(both.record.siblings[0].flags.contains(RecordFlags::SIBLING));
    let fail = store.put(&[Put { name: "slot1", value: b"x", base: "" }], OnConflict::Fail).unwrap();
    assert_eq!((&fail[0].outcome, fail[0].record.value.as_slice()), (&Outcome::Conflict, &b"b"[..]));
    put(&store, "slot1", "c", "");
    put(&store, "slot1", "d", "");
    assert_eq!(values(&store, "slot1"), ["d", "c", "b", "a"]);
    assert_eq!(put(&store, "slot1", "e", "").outcome, Outcome::TooManySiblings);
    assert_eq!(values(&store, "slot1"), ["d", "c", "b", "a"]);

    // Over the current version only that one goes; over a sibling only the sibling.
    assert_eq!(save(&store, "slot1", "e").outcome, Outcome::Saved);
    assert_eq!(values(&store, "slot1"), ["e", "c", "b", "a"]);
    let oldest = store.get("slot1").unwrap().unwrap().siblings[2].version.clone();
    assert_eq!(put(&store, "slot1", "f", &oldest).outcome, Outcome::KeptBoth);
    assert_eq!(values(&store, "slot1"), ["f", "e", "c", "b"]);
}

#[test]
fn bad_arguments_are_refused_before_anything_is_written() {
    let (_fake, _, store) = desk();
    let twice = [Put { name: "a", value: b"", base: "" }, Put { name: "a", value: b"", base: "" }];
    let base = [Put { name: "a", value: b"", base: "" }, Put { name: "b", value: b"", base: "v1" }];
    for records in [twice, base] {
        assert_eq!(store.put(&records, KEEP).unwrap_err().kind(), ErrorKind::Invalid);
    }
    assert!(store.list("", 0).unwrap().records.is_empty());
    for token in ["1", "v2.0.1", "v1.0.x", "v1.0."] {
        assert_eq!(store.fetch_changes(token, 0).unwrap_err().kind(), ErrorKind::Invalid, "{token}");
    }
}

#[test]
fn writes_on_two_devices_become_siblings_until_resolved() {
    let (fake, _, [at_desk, on_tv], [mut heard_at_desk, mut heard_on_tv]) = pair();
    put(&at_desk, "slot1", "start", "");
    fake.sync_all();
    save(&at_desk, "slot1", "desk");
    save(&on_tv, "slot1", "tv");
    events(&mut heard_at_desk);
    events(&mut heard_on_tv);
    fake.sync_all();
    for (store, heard) in [(&at_desk, &mut heard_at_desk), (&on_tv, &mut heard_on_tv)] {
        assert_eq!(values(store, "slot1"), ["tv", "desk"]);
        assert_eq!(events(heard), [changed(&["slot1"])]);
    }

    let record = on_tv.get("slot1").unwrap().unwrap();
    let chosen = record.siblings[0].clone();
    let resolved = on_tv.resolve_siblings("slot1", &chosen.version).unwrap();
    assert_eq!(resolved.outcome, Outcome::Saved);
    assert_ne!(resolved.record.version, chosen.version);
    assert_eq!((resolved.record.time_ms, resolved.record.value), (chosen.time_ms, chosen.value));
    fake.sync_all();
    let record = at_desk.get("slot1").unwrap().unwrap();
    assert!(record.siblings.is_empty() && record.flags.contains(RecordFlags::MINE));
    assert_eq!(record.resolved_by.unwrap().name, "Living room TV");
    assert_eq!(on_tv.resolve_siblings("slot1", &chosen.version).unwrap().outcome, Outcome::Conflict);
}

#[test]
fn a_version_that_arrives_after_a_resolve_stays_a_sibling() {
    let (fake, _, [at_desk, on_tv], _signals) = pair();
    put(&at_desk, "slot1", "a", "");
    put(&at_desk, "slot1", "b", "");
    put(&on_tv, "slot1", "tv", "");
    let current = at_desk.get("slot1").unwrap().unwrap().version;
    at_desk.resolve_siblings("slot1", &current).unwrap();
    fake.sync_all();
    assert_eq!(values(&at_desk, "slot1"), ["tv", "b"]);
    assert_eq!(values(&on_tv, "slot1"), ["tv", "b"]);
}

#[test]
fn unsent_writes_to_one_record_leave_as_one_version() {
    let (fake, _, [at_desk, on_tv], _signals) = pair();
    put(&at_desk, "slot1", "a", "");
    fake.sync_all();
    for value in ["b", "c", "d"] {
        save(&at_desk, "slot1", value);
    }
    fake.sync_all();
    assert_eq!(values(&on_tv, "slot1"), ["d"]);
}

#[test]
fn queued_writes_wait_for_the_status_and_then_say_so() {
    let (fake, [desk, _], [at_desk, on_tv], [mut heard, _]) = pair();
    for status in [Status::Off, Status::NoAccount, Status::NotAllowed, Status::Offered, Status::NotApproved] {
        desk.set_status(status);
        assert_eq!(at_desk.status().unwrap().status, status);
        assert_eq!(save(&at_desk, "slot1", status.as_str()).outcome, Outcome::Queued);
        fake.sync_all();
        assert!(on_tv.get("slot1").unwrap().is_none());
    }
    assert_eq!(put(&at_desk, "slot1", "stale", "").outcome, Outcome::KeptBoth);
    events(&mut heard);
    desk.set_status(Status::Available);
    fake.sync_all();
    assert_eq!(values(&on_tv, "slot1"), ["stale", "not-approved"]);
    let heard = events(&mut heard);
    assert!(matches!(&heard[0], Event::StatusChanged(s) if s.status == Status::Available));
    assert_eq!(heard[1..], [changed(&[])]);
}

#[test]
fn a_queued_write_that_would_make_a_fifth_version_is_held() {
    let (fake, [desk, _], [at_desk, on_tv], [mut heard, _]) = pair();
    for value in ["1", "2", "3", "4"] {
        put(&on_tv, "slot1", value, "");
    }
    desk.set_status(Status::Off);
    put(&at_desk, "slot1", "mine", "");
    fake.sync_all();
    desk.set_status(Status::Available);
    events(&mut heard);
    fake.sync_all();
    assert!(flags(&at_desk, "slot1").contains(RecordFlags::HELD | RecordFlags::QUEUED));
    assert_eq!(at_desk.status().unwrap().usage.unwrap().held, 1);
    assert_eq!(values(&on_tv, "slot1").len(), 4);
    assert_eq!(events(&mut heard), [changed(&["slot1"])]);

    let record = at_desk.get("slot1").unwrap().unwrap();
    assert_eq!((record.value.as_slice(), record.siblings.len()), (&b"mine"[..], 4));
    at_desk.resolve_siblings("slot1", &record.version).unwrap();
    fake.sync_all();
    assert_eq!(values(&on_tv, "slot1"), ["mine"]);
    assert!(!flags(&at_desk, "slot1").contains(RecordFlags::HELD));
}

#[test]
fn a_stopped_app_keeps_its_writes_here_until_it_is_approved_again() {
    for stopped in [Status::Suspended, Status::Revoked] {
        let (fake, [desk, _], [at_desk, on_tv], _signals) = pair();
        put(&at_desk, "before", "a", "");
        desk.set_status(stopped);
        fake.sync_all();
        assert_eq!(flags(&at_desk, "before"), RecordFlags::LOCAL_ONLY | RecordFlags::MINE);
        assert_eq!(put(&at_desk, "during", "b", "").outcome, Outcome::Local);
        assert!(on_tv.list("", 0).unwrap().records.is_empty());
        put(&on_tv, "during", "tv", "");
        desk.set_status(Status::Available);
        fake.sync_all();
        assert_eq!(values(&on_tv, "before"), ["a"]);
        assert_eq!(values(&on_tv, "during"), ["tv", "b"]);
        assert_eq!(flags(&at_desk, "before"), RecordFlags::MINE);
    }
}

#[test]
fn an_unverified_app_gets_only_its_status() {
    let (_fake, device, store) = desk();
    device.set_status(Status::Unverified);
    let status = store.status().unwrap();
    assert_eq!((status.status, status.usage, status.labels), (Status::Unverified, None, None));
    assert_eq!(status.device.unwrap().handle, "");
    assert_eq!(store.get("slot1").unwrap_err().kind(), ErrorKind::Refused);
    assert_eq!(store.subscribe().unwrap_err().kind(), ErrorKind::Refused);
}

#[test]
fn without_a_portal_status_answers_and_everything_else_fails() {
    let (_fake, device, store) = desk();
    let mut signals = store.subscribe().unwrap();
    device.set_status(Status::Unavailable);
    assert_eq!(store.status().unwrap(), StatusInfo::unavailable());
    assert_eq!(store.fetch_changes("", 0).unwrap_err().kind(), ErrorKind::Unavailable);
    assert_eq!(store.subscribe().unwrap_err().kind(), ErrorKind::Unavailable);
    assert_eq!(events(&mut signals), []);
    device.set_status(Status::Available);
    let heard = events(&mut signals);
    assert!(matches!(&heard[0], Event::StatusChanged(s) if s.status == Status::Available));
    assert!(matches!(&heard[1], Event::Changed { missed: true, .. }));
}

#[test]
fn an_unapproved_label_waits_while_the_others_sync() {
    let (fake, _, [at_desk, on_tv], _signals) = pair();
    fake.set_labels(&["saves"]);
    let client = fake.device("Tablet", DeviceClass::Handheld).client();
    let (saves, extras) = (client.store("saves").unwrap(), client.store("extras").unwrap());
    assert_eq!(put(&extras, "x", "1", "").outcome, Outcome::Queued);
    assert_eq!(put(&saves, "slot1", "a", "").outcome, Outcome::Saved);
    let status = extras.status().unwrap();
    assert_eq!((status.status, status.app_status), (Status::NotApproved, Status::Available));
    assert_eq!((status.zones["saves"], status.zones["extras"]), (Status::Available, Status::NotApproved));
    fake.sync_all();
    assert_eq!((values(&at_desk, "slot1"), values(&on_tv, "slot1")), (vec!["a".into()], vec!["a".into()]));
    assert!(flags(&extras, "x").contains(RecordFlags::QUEUED));
}

#[test]
fn a_delete_wins_only_over_the_current_version() {
    let (fake, [desk, _], [at_desk, on_tv], [mut heard, _]) = pair();
    let first = put(&at_desk, "slot1", "a", "").record.version;
    let second = put(&at_desk, "slot1", "b", "").record.version;
    assert_eq!(delete(&at_desk, "slot1", &first), Outcome::Conflict);
    fake.sync_all();
    assert_eq!(delete(&at_desk, "slot1", &second), Outcome::Saved); // the sibling goes too
    assert_eq!(delete(&at_desk, "nothing", ""), Outcome::Saved);
    fake.sync_all();
    assert!(on_tv.get("slot1").unwrap().is_none());
    let gone = on_tv.fetch_changes("", 0).unwrap().records.remove(0);
    assert!(gone.flags.contains(RecordFlags::DELETED) && gone.version.is_empty() && gone.value.is_empty());

    // Queued, and older than an edit elsewhere: the edit stays.
    let base = put(&at_desk, "slot2", "a", "").record.version;
    fake.sync_all();
    desk.set_status(Status::Off);
    assert_eq!(delete(&at_desk, "slot2", &base), Outcome::Queued);
    save(&on_tv, "slot2", "edited");
    fake.sync_all();
    desk.set_status(Status::Available);
    events(&mut heard);
    fake.sync_all();
    assert_eq!(values(&at_desk, "slot2"), ["edited"]);
    assert!(flags(&at_desk, "slot2").contains(RecordFlags::DELETE_DROPPED));
    assert!(!events(&mut heard).is_empty());
    save(&at_desk, "slot2", "again");
    assert!(!flags(&at_desk, "slot2").contains(RecordFlags::DELETE_DROPPED));
}

#[test]
fn deleting_an_unsent_write_also_deletes_what_it_was_written_over() {
    let (fake, _, [at_desk, on_tv], _signals) = pair();
    put(&at_desk, "slot1", "a", "");
    fake.sync_all();
    let unsent = save(&at_desk, "slot1", "b").record.version;
    delete(&at_desk, "slot1", &unsent);
    fake.sync_all();
    assert!(on_tv.get("slot1").unwrap().is_none());

    // And a new record over an unsent delete replaces it, without a sibling.
    let base = put(&at_desk, "slot2", "a", "").record.version;
    fake.sync_all();
    delete(&at_desk, "slot2", &base);
    put(&at_desk, "slot2", "new", "");
    fake.sync_all();
    assert_eq!(values(&on_tv, "slot2"), ["new"]);
}

#[test]
fn changes_come_in_order_with_own_writes_and_from_the_token() {
    let (fake, device, store) = desk();
    for name in ["a", "b", "c"] {
        put(&store, name, "1", "");
    }
    let names = |changes: &Changes| changes.records.iter().map(|r| r.name.clone()).collect::<Vec<_>>();
    let first = store.fetch_changes("", 2).unwrap();
    assert_eq!((names(&first), first.more), (vec!["a".into(), "b".into()], true));
    save(&store, "a", "2");
    let rest = store.fetch_changes(&first.next_token, 2).unwrap();
    assert_eq!((names(&rest), rest.more), (vec!["c".into(), "a".into()], false));
    assert!(store.fetch_changes(&rest.next_token, 0).unwrap().records.is_empty());

    // A write comes back when it was sent, with the version the app already has.
    fake.sync_all();
    let sent = store.fetch_changes(&rest.next_token, 0).unwrap();
    assert_eq!(sent.records.len(), 3);
    assert_eq!(sent.records[2].flags, RecordFlags::MINE);

    // A store that was lost starts over, whatever the token says.
    device.lose_store();
    assert!(store.get("a").unwrap().is_none());
    put(&store, "d", "1", "");
    fake.sync_all();
    assert_eq!(start_over(&store, &sent.next_token).0.len(), 4);

    let page = store.list("a", 2).unwrap();
    assert_eq!((page.records.len(), page.next.as_str()), (2, "c"));
    assert_eq!(store.list(&page.next, 2).unwrap().next, "");
}

#[test]
fn another_copy_of_the_app_hears_a_write_and_the_writer_does_not() {
    let (_fake, device, store) = desk();
    let window = device.client().store("saves").unwrap();
    let (mut own, mut other) = (store.subscribe().unwrap(), window.subscribe().unwrap());
    put(&store, "slot1", "a", "");
    assert_eq!(events(&mut other), [changed(&[])]);
    put(&store, "slot1", "b", "");
    assert_eq!(events(&mut other), [changed(&["slot1"])]);
    assert_eq!(events(&mut own), []);
    other.stopper().stop();
    put(&store, "slot2", "c", "");
    assert_eq!(other.recv_timeout(Duration::ZERO), Err(RecvTimeoutError::Disconnected));
}

#[test]
fn an_inline_asset_travels_with_its_record() {
    let (fake, [desk, tv], [at_desk, on_tv], [_, mut heard]) = pair();
    // An asset may make the record; the value that names it follows.
    let first = at_desk.put_asset("slot1", "state-1", app::file(b"bytes"), "", false).unwrap();
    assert_eq!((first.outcome, first.record.value.len()), (Outcome::Saved, 0));
    assert_eq!(first.record.assets[0].flags, AssetFlags::HERE);
    let second = put(&at_desk, "slot1", "state-1", &first.record.version);
    assert_eq!(second.record.assets.len(), 1);
    assert_eq!(at_desk.evict_asset("slot1", "state-1").unwrap().place, AssetPlace::Here); // the only copy
    let stale = at_desk.put_asset("slot1", "state-2", app::file(b""), &first.record.version, false).unwrap();
    assert_eq!(stale.outcome, Outcome::Conflict);

    desk.sync();
    events(&mut heard);
    tv.sync();
    let here = Event::AssetChanged {
        zone: "saves".into(),
        record: "slot1".into(),
        name: "state-1".into(),
        place: AssetPlace::Here,
        done: 5,
        total: 5,
    };
    assert_eq!(events(&mut heard), [changed(&["slot1"]), here.clone()]);
    assert_eq!(read(on_tv.open_asset("slot1", "state-1", "").unwrap()), b"bytes");

    // Let go, it comes back with the next cycle.
    assert_eq!(on_tv.evict_asset("slot1", "state-1").unwrap().place, AssetPlace::Fetching);
    assert!(matches!(on_tv.open_asset("slot1", "state-1", "").unwrap(), AssetState::Fetching));
    tv.sync();
    assert_eq!(events(&mut heard), [here]);

    let version = on_tv.get("slot1").unwrap().unwrap().version;
    let missing = on_tv.remove_asset("slot1", "nope", &version).unwrap_err();
    assert_eq!(missing.kind(), ErrorKind::NotFound);
    let removed = on_tv.remove_asset("slot1", "state-1", &version).unwrap();
    assert!(removed.outcome == Outcome::Saved && removed.record.assets.is_empty());
    fake.sync_all();
    assert!(matches!(at_desk.open_asset("slot1", "state-1", "").unwrap(), AssetState::Gone));
}

#[test]
fn an_on_demand_asset_stays_where_it_is() {
    let (fake, [desk, _], [at_desk, on_tv], _signals) = pair();
    at_desk.put_asset("slot1", "film", app::file(b"large"), "", true).unwrap();
    fake.sync_all();
    let record = on_tv.get("slot1").unwrap().unwrap();
    assert_eq!((record.assets[0].size, record.assets[0].flags), (5, AssetFlags::ON_DEMAND));
    let AssetState::NotHere { r#where, holder } = on_tv.open_asset("slot1", "film", "").unwrap() else { panic!() };
    assert_eq!((r#where.as_str(), holder.unwrap().name.as_str()), ("On Test desk", "Test desk"));
    fake.advance(Duration::from_secs(601));
    assert_eq!(on_tv.request_asset("slot1", "film").unwrap().r#where, "On Test desk · offline");
    desk.sync();
    assert_eq!(on_tv.request_asset("slot1", "film").unwrap().r#where, "On Test desk");
    on_tv.request_asset("slot1", "film").unwrap();
    let fourth = on_tv.request_asset("slot1", "film").unwrap_err();
    assert_eq!((fourth.kind(), fourth.limit()), (ErrorKind::RateLimited, Some("rerequests")));
    fake.advance(Duration::from_secs(86_400));
    on_tv.request_asset("slot1", "film").unwrap();

    assert_eq!(at_desk.evict_asset("slot1", "film").unwrap().place, AssetPlace::Here);
    at_desk.pin_asset("slot1", "film", true).unwrap();
    let flags = at_desk.get("slot1").unwrap().unwrap().assets[0].flags;
    assert_eq!(flags, AssetFlags::ON_DEMAND | AssetFlags::HERE | AssetFlags::PINNED);
}

#[test]
fn only_a_file_can_be_an_asset_and_a_record_has_32() {
    let (_fake, _, store) = desk();
    let folder = std::fs::File::open(std::env::temp_dir()).unwrap();
    assert_eq!(store.put_asset("r", "a", folder, "", false).unwrap_err().kind(), ErrorKind::BadDescriptor);
    let large = app::file(b"");
    large.set_len(MAX_INLINE_ASSET_BYTES + 1).unwrap();
    assert_eq!(store.put_asset("r", "a", large, "", false).unwrap_err().kind(), ErrorKind::TooLarge);
    let mut base = String::new();
    for n in 0..MAX_ASSETS_PER_RECORD {
        base = store.put_asset("r", &format!("a{n}"), app::file(b"x"), &base, false).unwrap().record.version;
    }
    assert_eq!(store.put_asset("r", "more", app::file(b"x"), &base, false).unwrap_err().kind(), ErrorKind::TooLarge);
    assert_eq!(store.put_asset("r", "a0", app::file(b"y"), &base, false).unwrap().outcome, Outcome::Saved);
}

#[test]
fn a_lease_needs_no_record_and_is_held_until_it_ends_or_is_taken_over() {
    let (fake, _, [at_desk, on_tv], [_, mut heard]) = pair();
    let lease = at_desk.lease("slot1", 60, false).unwrap();
    assert!(lease.mine && lease.active);
    fake.sync_all();
    assert_eq!(
        events(&mut heard),
        [Event::Changed {
            zone: "saves".into(),
            siblings: vec![],
            leases: vec!["slot1".into()],
            reset: false,
            missed: false
        }]
    );
    let theirs = on_tv.lease("slot1", 60, false).unwrap();
    assert_eq!((theirs.mine, theirs.active, theirs.holder.unwrap().name.as_str()), (false, true, "Test desk"));
    assert!(on_tv.lease("slot1", 60, true).unwrap().mine);
    fake.sync_all();
    assert_eq!(at_desk.get_lease("slot1").unwrap().holder.unwrap().name, "Living room TV");
    assert!(at_desk.release("slot1").unwrap().active); // not ours to give up
    fake.advance(Duration::from_secs(61));
    assert_eq!(at_desk.get_lease("slot1").unwrap().holder, None);
    assert!(at_desk.lease("slot1", 60, false).unwrap().mine);
    assert!(!at_desk.release("slot1").unwrap().active);
}

#[test]
fn two_leases_taken_apart_the_first_to_arrive_holds() {
    let (fake, _, [at_desk, on_tv], _signals) = pair();
    at_desk.lease("slot1", 60, false).unwrap();
    assert!(on_tv.lease("slot1", 600, false).unwrap().mine); // it hasn't heard yet
    fake.sync_all();
    assert!(at_desk.get_lease("slot1").unwrap().mine);
    assert!(!on_tv.get_lease("slot1").unwrap().mine);
}

#[test]
fn an_app_has_16_zones_and_64_leases() {
    let (_fake, device, store) = desk();
    for n in 0..64 {
        store.lease(&format!("r{n}"), 60, false).unwrap();
    }
    assert_eq!(store.lease("more", 60, false).unwrap_err().limit(), Some("leases"));
    assert!(store.lease("r0", 60, false).unwrap().mine);
    let client = device.client();
    for n in 1..16 {
        put(&client.store(&format!("z{n}")).unwrap(), "r", "", "");
    }
    let more = client.store("more").unwrap();
    assert!(more.get("r").unwrap().is_none()); // reading makes no zone
    let error = more.put(&[Put { name: "r", value: b"", base: "" }], KEEP).unwrap_err();
    assert_eq!((error.kind(), error.limit()), (ErrorKind::Quota, Some("zones")));
}

#[test]
fn a_deleted_zone_goes_everywhere_but_keeps_what_was_written_after() {
    let (fake, [desk, _], [at_desk, on_tv], [mut heard_at_desk, mut heard_on_tv]) = pair();
    put(&at_desk, "slot1", "a", "");
    fake.sync_all();
    events(&mut heard_at_desk);
    events(&mut heard_on_tv);
    at_desk.delete_zone().unwrap();
    put(&at_desk, "slot2", "new", "");
    desk.sync();
    assert_eq!(values(&on_tv, "slot1"), ["a"]);
    fake.sync_all();
    assert!(on_tv.get("slot1").unwrap().is_none());
    assert_eq!(values(&on_tv, "slot2"), ["new"]);
    assert_eq!(events(&mut heard_at_desk), []);
    assert!(matches!(&events(&mut heard_on_tv)[..], [Event::Changed { reset: true, .. }]));
}

/// The app starts over with a token from before a reset; gives the names it finds and the new token.
fn start_over(store: &Store, token: &str) -> (Vec<String>, String) {
    let reset = store.fetch_changes(token, 0).unwrap();
    assert!(reset.reset() && reset.records.is_empty());
    let changes = store.fetch_changes(&reset.next_token, 0).unwrap();
    assert!(!changes.reset() && !changes.more);
    (changes.records.into_iter().map(|r| r.name).collect(), changes.next_token)
}

#[test]
fn a_token_from_before_a_reset_starts_over() {
    let (fake, [desk, tv], [at_desk, on_tv], _signals) = pair();
    put(&at_desk, "slot1", "a", "");
    fake.sync_all();
    let (mine, theirs) = (at_desk.fetch_changes("", 0).unwrap(), on_tv.fetch_changes("", 0).unwrap());
    at_desk.delete_zone().unwrap();
    put(&at_desk, "slot2", "b", "");
    fake.sync_all();
    assert_eq!(start_over(&at_desk, &mine.next_token).0, ["slot2"]);
    let (names, token) = start_over(&on_tv, &theirs.next_token);
    assert_eq!(names, ["slot2"]);
    assert_eq!(on_tv.fetch_changes(&token, 0).unwrap().records, []);
    tv.lose_store();
    fake.sync_all();
    assert_eq!(start_over(&on_tv, &token).0, ["slot2"]);
    desk.restart_service();
    assert!(!at_desk.fetch_changes("", 0).unwrap().reset());
}

/// The TV wrote over the base of the desk's save, and the desk's app was given only its own.
fn unseen_sibling() -> (Fake, [FakeDevice; 2], [Store; 2], [Signals; 2], String) {
    let (fake, devices, [at_desk, on_tv], signals) = pair();
    let base = put(&at_desk, "slot1", "a", "").record.version;
    fake.sync_all();
    put(&on_tv, "slot1", "tv", &base);
    let mine = put(&at_desk, "slot1", "desk", &base).record.version;
    fake.sync_all();
    (fake, devices, [at_desk, on_tv], signals, mine)
}

#[test]
fn resolving_keeps_a_version_the_app_was_never_given() {
    let (_fake, [desk, _], [at_desk, _], _signals, mine) = unseen_sibling();
    desk.time_out_next();
    assert!(at_desk.get("slot1").is_err()); // an answer that came too late gave nothing
    let answer = at_desk.resolve_siblings("slot1", &mine).unwrap();
    assert_eq!((answer.outcome, answer.record.siblings.len()), (Outcome::Conflict, 1));

    // Another copy of the app, and this one after the service restarted, have to look first as well.
    let other = desk.client().store("saves").unwrap();
    assert_eq!(other.resolve_siblings("slot1", &mine).unwrap().outcome, Outcome::Conflict);
    desk.restart_service();
    assert_eq!(at_desk.resolve_siblings("slot1", &mine).unwrap().outcome, Outcome::Conflict);
    assert_eq!(at_desk.resolve_siblings("slot1", &mine).unwrap().outcome, Outcome::Saved);
    assert_eq!(values(&at_desk, "slot1"), ["desk"]);
}

#[test]
fn deleting_keeps_a_version_the_app_was_never_given() {
    let (fake, [desk, _], [at_desk, on_tv], _signals, mine) = unseen_sibling();
    let answer = at_desk.delete(&[Delete { name: "slot1", base: &mine }]).unwrap().remove(0);
    assert_eq!((answer.outcome, answer.record.siblings.len()), (Outcome::Conflict, 1));
    let other = desk.client().store("saves").unwrap();
    assert_eq!(delete(&other, "slot1", &mine), Outcome::Conflict);
    assert_eq!(delete(&at_desk, "slot1", &mine), Outcome::Saved);
    fake.sync_all();
    assert!(on_tv.get("slot1").unwrap().is_none());
}

#[test]
fn a_queued_delete_keeps_a_version_that_was_on_its_way() {
    let (fake, [desk, tv], [at_desk, on_tv], _signals) = pair();
    let base = put(&at_desk, "slot1", "a", "").record.version;
    fake.sync_all();
    put(&on_tv, "slot1", "tv", &base);
    let mine = put(&at_desk, "slot1", "desk", &base).record.version;
    desk.sync();
    desk.set_status(Status::Off);
    assert_eq!(delete(&at_desk, "slot1", &mine), Outcome::Queued);
    tv.sync();
    desk.set_status(Status::Available);
    fake.sync_all();
    assert_eq!(
        (values(&at_desk, "slot1"), values(&on_tv, "slot1")),
        (vec!["desk".into(), "tv".into()], vec!["desk".into(), "tv".into()])
    );
    assert!(flags(&at_desk, "slot1").contains(RecordFlags::DELETE_DROPPED));

    // Over both, queued: both go.
    desk.set_status(Status::Off);
    assert_eq!(delete(&at_desk, "slot1", &mine), Outcome::Queued);
    desk.set_status(Status::Available);
    fake.sync_all();
    assert_eq!((values(&at_desk, "slot1"), values(&on_tv, "slot1")), (vec![], vec![]));
}

#[test]
fn a_queued_delete_over_unsent_siblings_takes_what_they_replaced() {
    let (fake, [desk, _], [at_desk, on_tv], _signals) = pair();
    let base = put(&at_desk, "slot1", "a", "").record.version;
    fake.sync_all();
    desk.set_status(Status::Off);
    put(&at_desk, "slot1", "b", &base);
    let top = put(&at_desk, "slot1", "c", &base).record.version;
    assert_eq!(delete(&at_desk, "slot1", &top), Outcome::Queued);
    desk.set_status(Status::Available);
    fake.sync_all();
    assert_eq!((values(&at_desk, "slot1"), values(&on_tv, "slot1")), (vec![], vec![]));
}

#[test]
fn a_token_says_what_the_app_has_after_a_restart() {
    let (_fake, [desk, _], [at_desk, _], _signals, mine) = unseen_sibling();
    desk.sync();
    let token = at_desk.fetch_changes("", 0).unwrap().next_token;
    desk.restart_service();
    let again = desk.client().store("saves").unwrap();
    assert_eq!(again.fetch_changes(&token, 0).unwrap().records, []);
    assert_eq!(again.resolve_siblings("slot1", &mine).unwrap().outcome, Outcome::Saved);
}

#[test]
fn giving_up_a_take_over_that_never_left_answers_who_still_holds() {
    let (fake, _, [at_desk, on_tv], [mut heard, _]) = pair();
    at_desk.lease("slot1", 600, false).unwrap();
    fake.sync_all();
    events(&mut heard);
    assert!(on_tv.lease("slot1", 60, true).unwrap().mine);
    let left = on_tv.release("slot1").unwrap();
    assert!(left.active && !left.mine);
    assert_eq!(left.holder.unwrap().name, "Test desk");
    fake.sync_all();
    assert!(at_desk.get_lease("slot1").unwrap().mine);
    assert_eq!(events(&mut heard), []);

    // Renewed before it went out, it still takes over.
    on_tv.lease("slot1", 60, true).unwrap();
    on_tv.lease("slot1", 60, false).unwrap();
    fake.sync_all();
    assert_eq!(at_desk.get_lease("slot1").unwrap().holder.unwrap().name, "Living room TV");
}

#[test]
fn faults_come_in_line_and_a_late_answer_was_still_a_write() {
    let (_fake, device, store) = desk();
    device.fail_next(Error::new(ErrorKind::Quota, "record_bytes: full"));
    device.time_out_next();
    let write = || store.put(&[Put { name: "slot1", value: b"a", base: "" }], KEEP);
    assert_eq!(write().unwrap_err().limit(), Some("record_bytes"));
    assert!(store_is_empty(&device));
    device.time_out_next();
    assert_eq!(write().unwrap_err().kind(), ErrorKind::TimedOut);
    assert_eq!(values(&store, "slot1"), ["a"]);
}

/// Reads through the time-out that is next in line.
fn store_is_empty(device: &FakeDevice) -> bool {
    let store = device.client().store("saves").unwrap();
    assert_eq!(store.get("slot1").unwrap_err().kind(), ErrorKind::TimedOut);
    store.get("slot1").unwrap().is_none()
}

#[test]
fn a_restarted_portal_tells_subscribers_to_fetch() {
    let (_fake, device, store) = desk();
    let mut signals = device.client().subscribe(&["saves", "library"]).unwrap();
    put(&store, "slot1", "a", "");
    events(&mut signals);
    device.restart_portal();
    let heard = events(&mut signals);
    assert!(matches!(heard[0], Event::StatusChanged(_)));
    let missed: Vec<_> = heard[1..].iter().filter(|e| matches!(e, Event::Changed { missed: true, .. })).collect();
    assert_eq!(missed.len(), 2);
    assert_eq!(values(&store, "slot1"), ["a"]);
}

#[test]
fn another_account_signs_in() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    let den = fake.device("Den", DeviceClass::Computer);
    let app = desk.client();
    let there = den.client().store("saves").unwrap();
    let _hears = den.client().subscribe(&["saves"]).unwrap();
    let store = app.store("saves").unwrap();
    let mut signals = app.subscribe(&["saves"]).unwrap();
    let first = store.status().unwrap().account;
    let put = |value: &[u8]| store.put(&[Put { name: "slot", value, base: "" }], OnConflict::KeepBoth).map(|_| ());
    put(b"first").unwrap();
    assert_ne!(first, there.status().unwrap().account, "the value is for one device");
    let token = store.fetch_changes("", 0).unwrap().next_token;
    desk.sign_in("other");
    let events: Vec<Event> = std::iter::from_fn(|| signals.recv_timeout(Duration::ZERO).ok()).collect();
    assert!(events.iter().any(|e| matches!(e, Event::Changed { reset: true, .. })));
    assert!(events.iter().any(|e| matches!(e, Event::StatusChanged(s) if s.account != first)));
    assert_eq!(put(b"made under the first").unwrap_err().kind(), ErrorKind::AccountChanged);
    let page = store.fetch_changes(&token, 0).unwrap();
    assert!(page.records.is_empty() && page.next_token.is_empty() && page.more);
    assert_ne!(store.status().unwrap().account, first);
    assert!(store.get("slot").unwrap().is_none());
    put(b"second").unwrap();
    fake.sync_all();
    // The write of the first account waited on the desk; nothing of the second reached the den.
    assert!(there.get("slot").unwrap().is_none());
    desk.sign_in("");
    fake.sync_all();
    assert_eq!(there.get("slot").unwrap().unwrap().value, b"first");
    assert_eq!(store.status().unwrap().account, first);
    den.sign_in("other");
    there.status().unwrap();
    assert!(there.get("slot").unwrap().is_none());
    fake.sync_all();
    assert_eq!(there.get("slot").unwrap().unwrap().value, b"second");
}

#[test]
fn the_first_account_is_back_before_the_app_has_asked() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    let app = desk.client();
    let store = app.store("saves").unwrap();
    let mut signals = app.subscribe(&["saves"]).unwrap();
    let first = store.status().unwrap().account;
    let put = || store.put(&[Put { name: "slot", value: b"1", base: "" }], OnConflict::KeepBoth).map(|_| ());
    let mut told = || {
        let heard = std::iter::from_fn(|| signals.recv_timeout(Duration::ZERO).ok());
        heard.filter_map(|e| if let Event::StatusChanged(s) = e { Some(s.account) } else { None }).last()
    };
    desk.sign_in("other");
    assert!(told().is_some_and(|account| account != first));
    desk.sign_in("");
    assert_eq!(told(), Some(first.clone()));
    put().unwrap(); // it never had anything of the other's
}

/// An app that never looks at accounts: it keeps a token and what came with it.
struct Simple {
    store: Store,
    token: String,
    has: Vec<String>,
}

impl Simple {
    fn new(client: &Client, zone: &str) -> Simple {
        Simple { store: client.store(zone).unwrap(), token: String::new(), has: vec![] }
    }

    fn page(&mut self, limit: u32) -> bool {
        let page = self.store.fetch_changes(&self.token, limit).unwrap();
        if page.reset() {
            self.has.clear();
        }
        self.has.extend(page.records.into_iter().map(|r| r.name));
        self.token = page.next_token;
        page.more
    }

    fn fetch(&mut self) -> Vec<String> {
        while self.page(0) {}
        self.has.sort();
        self.has.clone()
    }

    fn put(&self, name: &str) -> std::result::Result<(), ErrorKind> {
        let put = [Put { name, value: b"1", base: "" }];
        self.store.put(&put, OnConflict::KeepBoth).map(drop).map_err(|e| e.kind())
    }
}

const CHANGED: std::result::Result<(), ErrorKind> = Err(ErrorKind::AccountChanged);

#[test]
fn an_app_that_never_looks_at_accounts_starts_over_and_goes_on() {
    let desk = Fake::new().device("Desk", DeviceClass::Computer);
    let client = desk.client();
    let (mut app, mut other) = (Simple::new(&client, "saves"), Simple::new(&client, "library"));
    app.put("mine").unwrap();
    other.put("mine").unwrap();
    assert_eq!((app.fetch(), other.fetch()), (vec!["mine".to_owned()], vec!["mine".to_owned()]));
    desk.sign_in("other");
    assert_eq!(app.put("late"), CHANGED);
    assert_eq!(app.store.get("mine").unwrap_err().kind(), ErrorKind::AccountChanged);
    assert!(app.fetch().is_empty());
    app.put("theirs").unwrap();
    // What was fetched of one zone says nothing about another, and one zone's refusal doesn't hold up the other.
    for _ in 0..2 {
        assert_eq!(other.put("late"), CHANGED);
        assert_eq!(other.store.get("mine").unwrap_err().kind(), ErrorKind::AccountChanged);
        assert_eq!(other.store.delete_zone().unwrap_err().kind(), ErrorKind::AccountChanged);
        app.store.lease("theirs", 60, false).unwrap();
        assert!(app.store.get("theirs").unwrap().is_some());
    }
    desk.sign_in("");
    assert_eq!(app.put("late"), CHANGED);
    other.put("more").unwrap(); // the first one's again, and that is what it has
    assert_eq!((app.fetch(), other.fetch()), (vec!["mine".to_owned()], vec!["mine".to_owned(), "more".to_owned()]));
    app.put("more").unwrap();
}

#[test]
fn every_write_waits_until_the_zone_was_fetched_or_the_app_asked() {
    let desk = Fake::new().device("Desk", DeviceClass::Computer);
    let app = Simple::new(&desk.client(), "saves");
    app.put("slot").unwrap();
    desk.sign_in("other");
    let (store, file) = (&app.store, std::fs::File::open("Cargo.toml").unwrap());
    let kinds = || {
        [
            store.put_asset("slot", "a", &file, "", false).map(drop),
            store.remove_asset("slot", "a", "").map(drop),
            store.pin_asset("slot", "a", true).map(drop),
            store.evict_asset("slot", "a").map(drop),
            store.lease("slot", 60, false).map(drop),
            store.release("slot").map(drop),
            store.resolve_siblings("slot", "x").map(drop),
            store.delete(&[Delete { name: "slot", base: "" }]).map(drop),
            store.delete_zone(),
        ]
        .map(|answer| answer.map_err(|e| e.kind()))
    };
    assert_eq!(kinds(), [CHANGED; 9]);
    store.status().unwrap();
    assert!(!kinds().contains(&CHANGED));
    app.put("slot").unwrap();
}

#[test]
fn a_fetch_crosses_a_switch() {
    let desk = Fake::new().device("Desk", DeviceClass::Computer);
    let mut app = Simple::new(&desk.client(), "saves");
    for name in ["a", "b", "c"] {
        app.put(name).unwrap();
    }
    assert!(app.page(1));
    desk.sign_in("other");
    Simple::new(&desk.client(), "saves").put("x").unwrap();
    Simple::new(&desk.client(), "saves").put("y").unwrap();
    assert!(app.page(1) && app.has.is_empty(), "told to start over");
    assert!(app.page(1) && app.has == ["x"]);
    // It has some of the other one's data and not all: its writes are nobody's, whoever signs in.
    assert_eq!(app.put("late"), CHANGED);
    desk.sign_in("");
    assert_eq!(app.put("late"), CHANGED);
    assert_eq!(app.fetch(), ["a", "b", "c"]);
    app.put("d").unwrap();
    desk.sign_in("other");
    assert_eq!(app.fetch(), ["x", "y"]);
    app.put("z").unwrap();
}

#[test]
fn a_token_kept_from_an_earlier_run_of_the_app() {
    let desk = Fake::new().device("Desk", DeviceClass::Computer);
    let mut before = Simple::new(&desk.client(), "saves");
    before.put("mine").unwrap();
    before.fetch();
    desk.sign_in("other");
    let mut app = Simple { store: desk.client().store("saves").unwrap(), ..before };
    assert!(app.page(0));
    assert_eq!(app.put("late"), CHANGED);
    assert!(app.fetch().is_empty());
    app.put("theirs").unwrap();
}

/// Two windows of one app, each with its own fetch loop, and more than two pages of records.
#[test]
fn two_loops_over_one_zone_get_to_the_end() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    let store = desk.client().store("saves").unwrap();
    desk.sign_in("other");
    store.status().unwrap();
    for i in 0..6 {
        store.put(&[Put { name: &format!("r{i}"), value: b"x", base: "" }], OnConflict::KeepBoth).unwrap();
    }
    desk.sign_in("");
    store.status().unwrap();
    store.fetch_changes("", 0).unwrap();
    desk.sign_in("other");
    let mut loops = [(String::new(), false), (String::new(), false)];
    let mut calls = 0;
    while loops.iter().any(|l| !l.1) {
        for (token, done) in loops.iter_mut().filter(|l| !l.1) {
            let changes = store.fetch_changes(token, 2).unwrap();
            (*token, *done) = (changes.next_token.clone(), !changes.more);
            calls += 1;
            assert!(calls < 20, "neither loop ends");
        }
    }
    store.put(&[Put { name: "mine", value: b"x", base: "" }], OnConflict::KeepBoth).unwrap();
}

/// An app without tokens hears it once; a list from the start to the end is a fetch.
#[test]
fn an_app_that_lists_goes_on() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    let store = desk.client().store("saves").unwrap();
    let put = |name: &str| store.put(&[Put { name, value: b"x", base: "" }], OnConflict::KeepBoth).map(drop);
    ["a", "b", "c"].iter().for_each(|name| put(name).unwrap());
    desk.sign_in("other");
    let changed = |e: luma_sync::Error| e.kind() == ErrorKind::AccountChanged;
    assert!(store.list("", 2).is_err_and(changed));
    assert!(store.list("", 2).unwrap().records.is_empty());
    put("a").unwrap();
    desk.sign_in("");
    assert!(store.list("", 2).is_err_and(changed));
    let next = store.list("", 2).unwrap().next;
    assert!(put("late").is_err_and(changed), "the app has half of it");
    assert_eq!(store.list(&next, 2).unwrap().next, "");
    put("d").unwrap();
}

#[test]
fn what_was_written_before_anybody_signed_in_is_the_first_ones() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    desk.nobody_yet();
    let store = desk.client().store("saves").unwrap();
    let (status, put) = (store.status().unwrap(), [Put { name: "a", value: b"x", base: "" }]);
    assert_eq!((status.status, status.account.as_deref()), (Status::NoAccount, Some("")));
    store.put(&put, OnConflict::KeepBoth).unwrap();
    desk.sign_in("ann");
    store.put(&[Put { name: "b", value: b"x", base: "" }], OnConflict::KeepBoth).unwrap();
    assert_eq!(store.list("", 0).unwrap().records.len(), 2);
    desk.sign_in("ben");
    assert!(store.put(&put, OnConflict::KeepBoth).is_err());
}

#[path = "../examples/accounts.rs"]
mod accounts;

/// The guide's example, over A, B and A again, with an edit that each switch catches on its way.
#[test]
fn the_guides_app_keeps_accounts_apart() {
    let fake = Fake::new();
    let desk = fake.device("Desk", DeviceClass::Computer);
    let mut app = accounts::App::new(desk.client().store("saves").unwrap());
    let names = |app: &accounts::App| app.copy.records.keys().cloned().collect::<Vec<_>>().join(" ");
    app.fetch().unwrap();
    app.save("diary", b"ann's").unwrap();
    for round in 0..2 {
        desk.sign_in("ben");
        assert_eq!(app.save("diary", b"ann's day").unwrap_err().kind(), ErrorKind::AccountChanged);
        app.fetch().unwrap();
        assert_eq!(names(&app), if round == 0 { "" } else { "ben's late" });
        app.save("ben's", b"1").unwrap();
        desk.sign_in("");
        assert_eq!(app.save("late", b"ben's").unwrap_err().kind(), ErrorKind::AccountChanged);
        app.fetch().unwrap();
        assert_eq!((names(&app).as_str(), &app.copy.records["diary"].0[..]), ("diary", &b"ann's day"[..]));
    }
}

/// The guide shows what is compiled here.
#[test]
fn the_guide_has_the_example() {
    let Ok(guide) = std::fs::read_to_string("../../docs/developer/platform/connect-sync.md") else { return };
    let example = include_str!("../examples/accounts.rs").split("// [guide]\n").nth(1).unwrap();
    assert!(guide.contains(example.split("// [/guide]").next().unwrap()));
}
