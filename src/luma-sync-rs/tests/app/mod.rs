// SPDX-License-Identifier: Apache-2.0
//! Code as an app would write it, given a [`Client`]: the tests run it on the portal and on the fake.

use std::io::{Read, Write};

use luma_sync::*;

/// Writes, reads, attaches a file and deletes again, in a zone with nothing in it.
pub fn uses_sync(client: &Client) {
    let saves = client.store("saves").unwrap();
    let status = saves.status().unwrap();
    assert_eq!((status.status, status.device_class), (Status::Available, DeviceClass::Computer));
    assert_eq!(status.usage.unwrap().outbox_bytes_limit, 64_000_000);

    // Records.
    let first = saves.put(&[Put { name: "slot1", value: b"level 3", base: "" }], OnConflict::KeepBoth).unwrap();
    assert_eq!(first[0].outcome, Outcome::Saved);
    let version = first[0].record.version.clone();
    let record = saves.get("slot1").unwrap().unwrap();
    assert_eq!((record.value.as_slice(), record.version.as_str()), (&b"level 3"[..], version.as_str()));
    assert_eq!(record.writer.unwrap().name, "Test desk");
    assert!(record.flags.contains(RecordFlags::MINE) && record.siblings.is_empty());
    assert!(saves.get("missing").unwrap().is_none());
    let stale = saves.put(&[Put { name: "slot1", value: b"level 4", base: "" }], OnConflict::Fail).unwrap();
    assert_eq!((&stale[0].outcome, stale[0].record.value.as_slice()), (&Outcome::Conflict, &b"level 3"[..]));
    let changes = saves.fetch_changes("", 0).unwrap();
    assert_eq!((changes.records.len(), changes.more), (1, false));
    assert!(!changes.next_token.is_empty());
    let page = saves.list("", 0).unwrap();
    assert_eq!((page.records.len(), page.next.as_str()), (1, ""));

    // Assets go as descriptors both ways.
    let put = saves.put_asset("slot1", "state", file(b"save state"), &version, false).unwrap();
    assert_eq!((put.outcome, put.record.assets[0].size), (Outcome::Saved, 10));
    let AssetState::Here(mut bytes) = saves.open_asset("slot1", "state", "").unwrap() else { panic!("not here") };
    let mut read = vec![];
    bytes.read_to_end(&mut read).unwrap();
    assert_eq!(read, b"save state");
    assert!(matches!(saves.open_asset("slot1", "nope", "").unwrap(), AssetState::Gone));
    assert_eq!(saves.request_asset("slot1", "state").unwrap().place, AssetPlace::Here);
    assert_eq!(saves.pin_asset("slot1", "state", true).unwrap().place, AssetPlace::Here);
    assert_eq!(saves.evict_asset("slot1", "nope").unwrap().place, AssetPlace::Gone);

    // Leases.
    let lease = saves.lease("slot1", 600, false).unwrap();
    assert!(lease.active && lease.mine && lease.until_ms > 0);
    assert!(saves.get_lease("slot1").unwrap().active);
    assert!(!saves.release("slot1").unwrap().active);

    // Delete.
    let current = saves.get("slot1").unwrap().unwrap().version;
    let deleted = saves.delete(&[Delete { name: "slot1", base: &current }]).unwrap();
    assert_eq!(deleted[0].outcome, Outcome::Saved);
    assert!(saves.get("slot1").unwrap().is_none());
    saves.delete_zone().unwrap();
}

/// A file with `bytes`, gone from the folder already.
pub fn file(bytes: &[u8]) -> std::fs::File {
    static FILES: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
    let n = FILES.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let path = std::env::temp_dir().join(format!("luma-sync-test-{}-{n}", std::process::id()));
    let mut file = std::fs::OpenOptions::new().read(true).write(true).create_new(true).open(&path).unwrap();
    std::fs::remove_file(&path).unwrap();
    file.write_all(bytes).unwrap();
    file
}
