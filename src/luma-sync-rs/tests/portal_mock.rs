// SPDX-License-Identifier: Apache-2.0
//! The client against a python-dbusmock stand-in of the portal (tests/templates/luma_portal_sync.py).
//!
//! Needs Linux, python-dbusmock and a private session bus:
//!
//! ```sh
//! dbus-run-session --config-file=tests/session.conf -- cargo test -- --ignored
//! ```

use std::io::{Read, Seek, SeekFrom, Write};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use luma_sync::*;
use zbus::zvariant::Value;

struct Mock(Child);

impl Drop for Mock {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn dbusmock_available() -> bool {
    std::env::var_os("DBUS_SESSION_BUS_ADDRESS").is_some()
        && Command::new("python3").args(["-c", "import dbusmock"]).status().is_ok_and(|s| s.success())
}

#[test]
#[ignore = "needs python-dbusmock and a private session bus; see the file's doc comment"]
fn portal_round_trip() {
    if !dbusmock_available() {
        eprintln!("skipped: no session bus or no python-dbusmock");
        return;
    }
    let saves = Store::open("saves").unwrap();

    // No portal yet: status says so and writes refuse.
    assert_eq!(saves.status().unwrap().status, Status::Unavailable);
    let err = saves.put(&[Put { name: "slot1", value: b"x", base: "" }], OnConflict::KeepBoth).unwrap_err();
    assert_eq!(err.kind(), ErrorKind::Unavailable);

    let template = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/templates/luma_portal_sync.py");
    let _mock = Mock(
        Command::new("python3")
            .args(["-m", "dbusmock", "--session", "--template", template])
            .stdout(Stdio::null())
            .spawn()
            .expect("python3 -m dbusmock"),
    );
    let start = Instant::now();
    let status = loop {
        let status = saves.status().unwrap();
        if status.status != Status::Unavailable || start.elapsed() > Duration::from_secs(15) {
            break status;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    assert_eq!(status.status, Status::Available);
    assert_eq!(status.device_class, DeviceClass::Computer);
    assert_eq!(status.usage.as_ref().unwrap().outbox_bytes_limit, 64_000_000);
    assert_eq!(Store::open("extras").unwrap().status().unwrap().status, Status::NotApproved);

    // Records.
    let first = saves.put(&[Put { name: "slot1", value: b"level 3", base: "" }], OnConflict::KeepBoth).unwrap();
    assert_eq!(first[0].outcome, Outcome::Saved);
    let v1 = first[0].record.version.clone();
    let got = saves.get("slot1").unwrap().unwrap();
    assert_eq!((got.value.as_slice(), got.version.as_str()), (&b"level 3"[..], v1.as_str()));
    assert_eq!(got.writer.unwrap().name, "Test desk");
    assert!(saves.get("missing").unwrap().is_none());
    let stale = saves.put(&[Put { name: "slot1", value: b"level 4", base: "" }], OnConflict::Fail).unwrap();
    assert_eq!(stale[0].outcome, Outcome::Conflict);
    assert_eq!(stale[0].record.value, b"level 3");
    let changes = saves.fetch_changes("", 0).unwrap();
    assert_eq!(changes.records.len(), 1);
    assert!(!changes.more && !changes.next_token.is_empty());
    assert_eq!(saves.list("", 0).unwrap().records.len(), 1);

    // Typed errors.
    let quota = saves.put(&[Put { name: "quota", value: b"", base: "" }], OnConflict::KeepBoth).unwrap_err();
    assert_eq!((quota.kind(), quota.limit()), (ErrorKind::Quota, Some("record_bytes")));

    // Assets go as descriptors both ways.
    let mut file = temp_file();
    file.write_all(b"save state").unwrap();
    let put = saves.put_asset("slot1", "state", &file, &v1, false).unwrap();
    assert_eq!(put.outcome, Outcome::Saved);
    assert_eq!(put.record.assets[0].size, 10);
    match saves.open_asset("slot1", "state", "").unwrap() {
        AssetState::Here(mut f) => {
            let mut bytes = Vec::new();
            f.seek(SeekFrom::Start(0)).unwrap();
            f.read_to_end(&mut bytes).unwrap();
            assert_eq!(bytes, b"save state");
        }
        other => panic!("expected here, got {other:?}"),
    }
    assert!(
        matches!(saves.open_asset("slot1", "remote", "").unwrap(), AssetState::NotHere { r#where, .. } if r#where.contains("Living room TV"))
    );
    assert!(matches!(saves.open_asset("slot1", "nope", "").unwrap(), AssetState::Gone));

    // Leases.
    let lease = saves.lease("slot1", 600, false).unwrap();
    assert!(lease.active && lease.mine && lease.until_ms > 0);
    assert!(saves.get_lease("slot1").unwrap().active);
    assert!(!saves.release("slot1").unwrap().active);

    // Signals from the portal reach the iterator.
    let mut signals = saves.subscribe().unwrap();
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        if let Some(event) = signals.next() {
            let _ = tx.send(event);
        }
    });
    let conn = zbus::blocking::Connection::session().unwrap();
    let details: std::collections::HashMap<&str, Value> =
        [("siblings", Value::from(vec!["slot1"]))].into_iter().collect();
    conn.call_method(
        Some(PORTAL_BUS_NAME),
        PORTAL_PATH,
        Some("org.freedesktop.DBus.Mock"),
        "EmitSignal",
        &(PORTAL_INTERFACE, "Changed", "sa{sv}", vec![Value::from("saves"), Value::from(details)]),
    )
    .unwrap();
    let event = rx.recv_timeout(Duration::from_secs(5)).expect("a Changed signal");
    assert_eq!(
        event,
        Event::Changed {
            zone: "saves".into(),
            siblings: vec!["slot1".into()],
            leases: vec![],
            reset: false,
            missed: false
        }
    );

    // Delete.
    let current = saves.get("slot1").unwrap().unwrap().version;
    let deleted = saves.delete(&[Delete { name: "slot1", base: &current }]).unwrap();
    assert_eq!(deleted[0].outcome, Outcome::Saved);
    assert!(saves.get("slot1").unwrap().is_none());
    saves.delete_zone().unwrap();
}

fn temp_file() -> std::fs::File {
    let path = std::env::temp_dir().join(format!("luma-sync-test-{}", std::process::id()));
    let file = std::fs::OpenOptions::new().read(true).write(true).create(true).truncate(true).open(&path).unwrap();
    std::fs::remove_file(&path).unwrap();
    file
}
