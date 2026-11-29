// SPDX-License-Identifier: Apache-2.0
//! Beam1 with a route plug-in on a private bus: discovery and merge, probe, route choice, a cast through its
//! states, Unsupported modes, the RouteHost caller check, approvals, and the route exiting.

use std::collections::HashMap;
use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use futures_util::StreamExt;
use zbus::zvariant::{OwnedObjectPath, OwnedValue, Value};

const BIN: &str = env!("CARGO_BIN_EXE_luma-nearbyd");
const ROUTE: &str = env!("CARGO_BIN_EXE_luma-nearby-loopback-route");
type Dict = HashMap<String, OwnedValue>;

struct Kill(Vec<Child>);
impl Drop for Kill {
    fn drop(&mut self) {
        for c in &mut self.0 {
            let _ = c.kill();
            let _ = c.wait();
        }
    }
}

fn s(d: &Dict, k: &str) -> String {
    match d.get(k).map(|v| &**v) {
        Some(Value::Str(x)) => x.to_string(),
        _ => String::new(),
    }
}

fn strs(d: &Dict, k: &str) -> Vec<String> {
    match d.get(k).map(|v| &**v) {
        Some(Value::Array(a)) => a.iter().filter_map(|v| if let Value::Str(x) = v { Some(x.to_string()) } else { None }).collect(),
        _ => vec![],
    }
}

async fn proxy(conn: &zbus::Connection, dest: &'static str, path: impl Into<String>, iface: &'static str) -> zbus::Proxy<'static> {
    zbus::proxy::Builder::new(conn)
        .destination(dest)
        .unwrap()
        .path(path.into())
        .unwrap()
        .interface(iface)
        .unwrap()
        .cache_properties(zbus::proxy::CacheProperties::No)
        .build()
        .await
        .unwrap()
}

async fn until<T, F: std::future::Future<Output = Option<T>>>(secs: u64, what: &str, mut f: impl FnMut() -> F) -> T {
    let deadline = Instant::now() + Duration::from_secs(secs);
    loop {
        if let Some(v) = f().await {
            return v;
        }
        assert!(Instant::now() < deadline, "timed out: {what}");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

#[tokio::test(flavor = "current_thread")]
async fn beam_route_host_end_to_end() {
    let root = std::env::temp_dir().join(format!("nearbyd-beam-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(root.join("routes")).unwrap();
    std::fs::create_dir_all(root.join("state")).unwrap();
    std::fs::create_dir_all(root.join("disc")).unwrap();
    std::fs::write(
        root.join("routes/loopback.route"),
        format!("[Route]\nName=loopback\nBusName=org.projectluma.Beam1.Route.loopback\nExec={ROUTE}\nDirection=out\nClass=native\nPriority=10\nProtocols=loopback\nModes=mirror;media\n"),
    )
    .unwrap();
    let mut dbus = Command::new("dbus-daemon")
        .args(["--session", "--nofork", "--nopidfile", "--print-address", &format!("--address=unix:path={}", root.join("bus").display())])
        .stdout(Stdio::piped())
        .spawn()
        .expect("dbus-daemon");
    let mut bus = String::new();
    BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut bus).unwrap();
    let bus = bus.trim().to_string();
    let route = Command::new(ROUTE).env("DBUS_SESSION_BUS_ADDRESS", &bus).spawn().unwrap();
    let daemon = Command::new(BIN)
        .env("DBUS_SESSION_BUS_ADDRESS", &bus)
        .env("LUMA_NEARBY_STATE_DIR", root.join("state"))
        .env("LUMA_NEARBY_DISCOVERY", format!("dir:{}", root.join("disc").display()))
        .env("LUMA_NEARBY_NAME", "Sender")
        .env("LUMA_NEARBYD_ROUTES", root.join("routes"))
        .spawn()
        .unwrap();
    let mut kids = Kill(vec![daemon, route, dbus]);

    let conn = zbus::connection::Builder::address(bus.as_str()).unwrap().build().await.unwrap();
    let beam = proxy(&conn, "org.projectluma.Beam1", "/org/projectluma/Beam1".to_string(), "org.projectluma.Beam1").await;
    until(15, "Beam1 up", || async { beam.get_property::<u32>("Version").await.ok() }).await;
    beam.call::<_, _, ()>("StartDiscovery", &(Dict::new(),)).await.unwrap();
    let screen = until(10, "loopback screen", || async {
        let (list,): (Vec<Dict>,) = beam.call("GetScreens", &()).await.ok()?;
        list.into_iter().find(|d| s(d, "name") == "Loopback Screen")
    })
    .await;
    let id = s(&screen, "id");
    assert!(id.starts_with("scr-"));
    assert_eq!((s(&screen, "trust").as_str(), s(&screen, "route").as_str()), ("other", "loopback"));
    assert_eq!(strs(&screen, "modes"), vec!["media".to_string()], "before a probe: modes_hint");

    let (probed,): (Dict,) = beam.call("ProbeScreen", &(id.as_str(), true)).await.unwrap();
    assert_eq!(strs(&probed, "modes"), vec!["mirror".to_string(), "media".to_string()]);
    assert_eq!(s(&probed, "default_mode"), "mirror");

    let err = beam.call::<_, _, (OwnedObjectPath,)>("Cast", &(id.as_str(), "stage", Dict::new())).await.unwrap_err();
    assert!(err.to_string().contains("Unsupported"), "{err}");

    let (path,): (OwnedObjectPath,) = beam.call("Cast", &(id.as_str(), "mirror", Dict::new())).await.unwrap();
    let session = proxy(&conn, "org.projectluma.Beam1", path.as_str().to_string(), "org.projectluma.Beam1.Session").await;
    let mut states = session.receive_signal("StateChanged").await.unwrap();
    until(10, "active", || async { (session.get_property::<String>("State").await.ok()? == "active").then_some(()) }).await;
    let busy = beam.call::<_, _, (OwnedObjectPath,)>("Cast", &(id.as_str(), "media", Dict::new())).await.unwrap_err();
    assert!(busy.to_string().contains("Busy"), "{busy}");
    session.call::<_, _, ()>("Stop", &()).await.unwrap();
    let ended = tokio::time::timeout(Duration::from_secs(10), async {
        while let Some(m) = states.next().await {
            let (state, reason): (String, String) = m.body().deserialize().unwrap();
            if state == "ended" {
                return reason;
            }
        }
        String::new()
    })
    .await
    .unwrap();
    assert_eq!(ended, "stopped");

    // Only route executables may use RouteHost.
    let host = proxy(&conn, "org.projectluma.Beam1", "/org/projectluma/Beam1/RouteHost".to_string(), "org.projectluma.Beam1.RouteHost").await;
    let denied = host.call::<_, _, (Dict,)>("GetReceiverSettings", &()).await.unwrap_err();
    assert!(denied.to_string().contains("PermissionDenied"), "{denied}");

    // Approval: the route asks, the receiver UI (here the CLI) answers.
    let receiver = proxy(&conn, "org.projectluma.Beam1", "/org/projectluma/Beam1".to_string(), "org.projectluma.Beam1.Receiver").await;
    let mut asked = receiver.receive_signal("ApprovalRequested").await.unwrap();
    let test = proxy(&conn, "org.projectluma.Beam1.Route.loopback", "/test".to_string(), "org.projectluma.Test.Loopback").await;
    let ask = test.call::<_, _, String>("Ask", &());
    let respond = async {
        let m = tokio::time::timeout(Duration::from_secs(10), asked.next()).await.unwrap().unwrap();
        let (rid, req): (String, Dict) = m.body().deserialize().unwrap();
        assert_eq!((s(&req, "route").as_str(), s(&req, "sender_name").as_str(), s(&req, "trust").as_str()), ("loopback", "Phone", "other"));
        let out = Command::new(BIN).args(["respond", &rid, "allow"]).env("DBUS_SESSION_BUS_ADDRESS", &bus).output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    };
    let (decision, ()) = tokio::join!(ask, respond);
    assert_eq!(decision.unwrap(), "allow");

    // The route exits: its screen goes.
    let mut route = kids.0.remove(1);
    let _ = route.kill();
    let _ = route.wait();
    until(10, "screen removed", || async {
        let (list,): (Vec<Dict>,) = beam.call("GetScreens", &()).await.ok()?;
        (!list.iter().any(|d| s(d, "id") == id)).then_some(())
    })
    .await;
    // The merge kept the id on disk.
    let saved = std::fs::read_to_string(root.join("state/screens.json")).unwrap();
    assert!(saved.contains(&id) && saved.contains("uuid:loopback-1") && !saved.contains("nd-forged"));
    drop(kids);
    let _ = std::fs::remove_dir_all(&root);
}
