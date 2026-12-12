// SPDX-License-Identifier: Apache-2.0
//! The client against a python-dbusmock stand-in of the portal (tests/templates/luma_portal_sync.py).
//!
//! Needs Linux, python-dbusmock and a private session bus:
//!
//! ```sh
//! dbus-run-session --config-file=tests/session.conf -- cargo test -- --ignored
//! ```

mod app;

use std::collections::HashMap;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::RecvTimeoutError;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

use luma_sync::*;
use zbus::blocking::Connection;
use zbus::zvariant::Value;

/// The bus has room for one portal, so the tests take turns.
static TURN: Mutex<()> = Mutex::new(());
const SOON: Duration = Duration::from_secs(15);
const QUIET: Duration = Duration::from_millis(500);

/// The stand-in portal; dropping it kills it.
struct Mock(Child);

impl Mock {
    fn start() -> Mock {
        let template = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/templates/luma_portal_sync.py");
        let args = ["-m", "dbusmock", "--session", "--template", template];
        let mock = Mock(Command::new("python3").args(args).stdout(Stdio::null()).spawn().expect("python3 -m dbusmock"));
        wait_for_portal(true);
        mock
    }
}

impl Drop for Mock {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn wait_for_portal(there: bool) {
    let start = Instant::now();
    let saves = Store::open("saves").unwrap();
    while (saves.status().unwrap().status != Status::Unavailable) != there {
        assert!(start.elapsed() < SOON, "the portal didn't {}", if there { "start" } else { "stop" });
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// This test's turn, with no portal yet. `None`: not a system for these tests.
fn turn() -> Option<MutexGuard<'static, ()>> {
    let turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
    if std::env::var_os("DBUS_SESSION_BUS_ADDRESS").is_none()
        || !Command::new("python3").args(["-c", "import dbusmock"]).status().is_ok_and(|s| s.success())
    {
        eprintln!("skipped: no session bus or no python-dbusmock");
        return None;
    }
    wait_for_portal(false);
    Some(turn)
}

/// Has the stand-in send `Changed`, which it does only for a zone somebody subscribed to since it started.
fn nudge(conn: &Connection, zone: &str) -> bool {
    let reply = conn.call_method(Some(PORTAL_BUS_NAME), PORTAL_PATH, Some("org.projectluma.Test"), "Nudge", &(zone,));
    reply.unwrap().body().deserialize().unwrap()
}

/// Sends the same signal from a connection that isn't the portal.
fn impostor(conn: &Connection, zone: &str) {
    let details: HashMap<&str, Value> = [("siblings", Value::from(vec!["forged"]))].into_iter().collect();
    conn.emit_signal(None::<&str>, PORTAL_PATH, PORTAL_INTERFACE, "Changed", &(zone, details)).unwrap();
}

fn nudged() -> Event {
    let (zone, siblings) = ("saves".to_owned(), vec!["slot1".to_owned()]);
    Event::Changed { zone, siblings, leases: vec![], reset: false, missed: false }
}

#[test]
#[ignore = "needs python-dbusmock and a private session bus; see the file's doc comment"]
fn portal_round_trip() {
    let Some(_turn) = turn() else { return };
    let saves = Store::open("saves").unwrap();

    // No portal yet: status says so and writes refuse.
    assert_eq!(saves.status().unwrap().status, Status::Unavailable);
    let err = saves.put(&[Put { name: "slot1", value: b"x", base: "" }], OnConflict::KeepBoth).unwrap_err();
    assert_eq!(err.kind(), ErrorKind::Unavailable);

    let _mock = Mock::start();
    app::uses_sync(&Client::portal());

    assert_eq!(Store::open("extras").unwrap().status().unwrap().status, Status::NotApproved);
    let quota = saves.put(&[Put { name: "quota", value: b"", base: "" }], OnConflict::KeepBoth).unwrap_err();
    assert_eq!((quota.kind(), quota.limit()), (ErrorKind::Quota, Some("record_bytes")));
    assert!(
        matches!(saves.open_asset("slot1", "remote", "").unwrap(), AssetState::NotHere { r#where, .. } if r#where.contains("Living room TV"))
    );
    let elsewhere = saves.request_asset("slot1", "remote").unwrap();
    assert_eq!((elsewhere.place, elsewhere.r#where.as_str()), (AssetPlace::NotHere, "On Living room TV · offline"));

    // The limit travels as the service reads it.
    let puts: Vec<_> = ["a", "b", "c"].map(|name| Put { name, value: b"", base: "" }).into();
    saves.put(&puts, OnConflict::KeepBoth).unwrap();
    assert_eq!(saves.fetch_changes("", 2).unwrap().records.len(), 2);
    assert_eq!(saves.fetch_changes("", 0).unwrap().records.len(), 3);
}

#[test]
#[ignore = "needs python-dbusmock and a private session bus; see the file's doc comment"]
fn a_call_without_an_answer_times_out_and_the_next_one_works() {
    let Some(_turn) = turn() else { return };
    let _mock = Mock::start();
    let hasty = Client::portal().with_timeout(Duration::from_millis(200)).store("saves").unwrap();
    let start = Instant::now();
    assert_eq!(hasty.get("slow").unwrap_err().kind(), ErrorKind::TimedOut);
    assert!(start.elapsed() < Duration::from_millis(900), "{:?}", start.elapsed());
    assert!(Store::open("saves").unwrap().get("slot1").unwrap().is_none());
}

#[test]
#[ignore = "needs python-dbusmock and a private session bus; see the file's doc comment"]
fn signals_follow_the_portal_and_nobody_else() {
    let Some(_turn) = turn() else { return };
    let client = Client::portal();
    assert_eq!(client.subscribe(&["saves"]).unwrap_err().kind(), ErrorKind::Unavailable);

    let first = Mock::start();
    let other = Connection::session().unwrap();
    assert!(!nudge(&other, "saves"));
    let mut signals = client.subscribe(&["saves"]).unwrap();
    assert_eq!(signals.recv_timeout(QUIET), Err(RecvTimeoutError::Timeout));
    assert!(nudge(&other, "saves"));
    assert_eq!(signals.recv_timeout(SOON), Ok(nudged()));
    impostor(&other, "saves");
    assert_eq!(signals.recv_timeout(QUIET), Err(RecvTimeoutError::Timeout));

    // The portal goes away. Nobody can speak for it meanwhile.
    drop(first);
    wait_for_portal(false);
    impostor(&other, "saves");
    assert_eq!(signals.recv_timeout(QUIET), Err(RecvTimeoutError::Timeout));

    // Another one takes the name: subscribed again, and the app is told to fetch.
    let second = Mock::start();
    let event = signals.recv_timeout(SOON);
    assert!(matches!(&event, Ok(Event::StatusChanged(s)) if s.status == Status::Available), "{event:?}");
    let event = signals.recv_timeout(SOON);
    assert!(matches!(&event, Ok(Event::Changed { zone, missed: true, .. }) if zone == "saves"), "{event:?}");
    assert!(nudge(&other, "saves"), "not subscribed to the new portal");
    assert_eq!(signals.recv_timeout(SOON), Ok(nudged()));
    impostor(&other, "saves");
    assert_eq!(signals.recv_timeout(QUIET), Err(RecvTimeoutError::Timeout));

    // A blocked reader ends when it is told to, with the portal there or not.
    drop(second);
    let stopper = signals.stopper();
    let reader = std::thread::spawn(move || signals.next());
    std::thread::sleep(Duration::from_millis(50));
    stopper.stop();
    assert_eq!(reader.join().unwrap(), None);
}
