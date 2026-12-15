// SPDX-License-Identifier: Apache-2.0
//! `luma-nearby cast` on a private bus: a session that ends before Cast has returned still reports its result.

use std::collections::HashMap;
use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use zbus::zvariant::{OwnedObjectPath, OwnedValue};

const BIN: &str = env!("CARGO_BIN_EXE_luma-nearbyd");
const SESSION: &str = "/org/projectluma/Beam1/session/s1";
const OTHER: &str = "/org/projectluma/Beam1/session/s0";

struct Kill(Child);
impl Drop for Kill {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

struct Screens;

#[zbus::interface(name = "org.projectluma.Beam1")]
impl Screens {
    async fn cast(&self, #[zbus(connection)] conn: &zbus::Connection, _screen: String, _mode: String, _options: HashMap<String, OwnedValue>) -> OwnedObjectPath {
        for (path, state, reason) in [(OTHER, "ended", "another session"), (SESSION, "connecting", ""), (SESSION, "ended", "declined")] {
            conn.emit_signal(None::<zbus::names::BusName<'_>>, path, "org.projectluma.Beam1.Session", "StateChanged", &(state, reason)).await.unwrap();
        }
        OwnedObjectPath::try_from(SESSION).unwrap()
    }
}

#[tokio::test(flavor = "current_thread")]
async fn a_result_before_cast_returns_is_not_missed() {
    let mut dbus = Command::new("dbus-daemon")
        .args(["--session", "--nofork", "--nopidfile", "--print-address"])
        .stdout(Stdio::piped())
        .spawn()
        .expect("dbus-daemon");
    let mut bus = String::new();
    BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut bus).unwrap();
    let _dbus = Kill(dbus);
    let bus = bus.trim().to_string();
    let _service = zbus::connection::Builder::address(bus.as_str())
        .unwrap()
        .name("org.projectluma.Beam1")
        .unwrap()
        .serve_at("/org/projectluma/Beam1", Screens)
        .unwrap()
        .build()
        .await
        .unwrap();
    let cast = tokio::process::Command::new(BIN)
        .args(["cast", "scr-1", "mirror"])
        .env("DBUS_SESSION_BUS_ADDRESS", &bus)
        .kill_on_drop(true)
        .output();
    let out = tokio::time::timeout(Duration::from_secs(10), cast).await.expect("cast waits for a result that already came").unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    assert_eq!(String::from_utf8_lossy(&out.stdout), format!("{SESSION}\nconnecting \nended declined\n"));
}
