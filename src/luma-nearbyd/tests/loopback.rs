// SPDX-License-Identifier: Apache-2.0
//! Two daemons on one host, each on its own session bus, discovering through a shared record
//! directory: my devices find each other by token; strangers pair with a one-time code over QUIC and
//! then find each other as saved devices; a device that is not admitted stays invisible.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use futures_util::StreamExt;
use rand::RngCore;
use sha2::{Digest, Sha256};
use zbus::zvariant::OwnedValue;

const BIN: &str = env!("CARGO_BIN_EXE_luma-nearbyd");

#[zbus::proxy(interface = "org.projectluma.Nearby1", default_service = "org.projectluma.Nearby1", default_path = "/org/projectluma/Nearby1")]
trait Nearby {
    #[zbus(property)]
    fn reach(&self) -> zbus::Result<String>;
    fn start_discovery(&self, options: HashMap<String, OwnedValue>) -> zbus::Result<()>;
    fn stop_discovery(&self) -> zbus::Result<()>;
    fn get_devices(&self) -> zbus::Result<Vec<HashMap<String, OwnedValue>>>;
    fn set_reach(&self, reach: &str) -> zbus::Result<()>;
    #[zbus(signal)]
    fn pairing_code_shown(&self, pairing_id: String, peer: HashMap<String, OwnedValue>, code: String) -> zbus::Result<()>;
    #[zbus(signal)]
    fn pairing_finished(&self, pairing_id: String, outcome: String, device_id: String) -> zbus::Result<()>;
}

fn b64(b: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(b)
}

fn random32() -> [u8; 32] {
    let mut b = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut b);
    b
}

struct Node {
    name: String,
    bus: String,
    state: PathBuf,
    disc: PathBuf,
    public: [u8; 32],
    mine_token: [u8; 32],
    dbus: Child,
    daemon: Option<Child>,
}

impl Node {
    fn new(root: &Path, name: &str, disc: &Path) -> Node {
        let state = root.join(name);
        std::fs::create_dir_all(&state).unwrap();
        let secret = random32();
        let public = ed25519_dalek::SigningKey::from_bytes(&secret).verifying_key().to_bytes();
        let mine_token = random32();
        let keys = serde_json::json!({"v": 1, "transport": b64(&secret), "mine_token": b64(&mine_token), "contacts_token": b64(&random32())});
        std::fs::write(state.join("keys.json"), keys.to_string()).unwrap();
        let socket = root.join(format!("{name}.bus"));
        let mut dbus = Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--nopidfile", "--print-address", &format!("--address=unix:path={}", socket.display())])
            .stdout(Stdio::piped())
            .spawn()
            .expect("dbus-daemon");
        let mut line = String::new();
        BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut line).unwrap();
        Node { name: name.into(), bus: line.trim().into(), state, disc: disc.into(), public, mine_token, dbus, daemon: None }
    }

    fn id(&self) -> String {
        let d = Sha256::digest(self.public);
        format!("nd-{}", d[..8].iter().map(|b| format!("{b:02x}")).collect::<String>())
    }

    fn trust_mine(&self, other: &Node) {
        let t = serde_json::json!({"v": 1, "peers": [{"key": b64(&other.public), "name": other.name, "trust": "mine", "kind": "computer", "token_keys": [b64(&other.mine_token)], "source": "connect-sync"}]});
        std::fs::write(self.state.join("trust.json"), t.to_string()).unwrap();
    }

    fn start(&mut self) {
        let child = Command::new(BIN)
            .env("DBUS_SESSION_BUS_ADDRESS", &self.bus)
            .env("LUMA_NEARBY_STATE_DIR", &self.state)
            .env("LUMA_NEARBY_DISCOVERY", format!("dir:{}", self.disc.display()))
            .env("LUMA_NEARBY_NAME", &self.name)
            .env("LUMA_NEARBY_KIND", "computer")
            .spawn()
            .expect("luma-nearbyd");
        self.daemon = Some(child);
    }

    fn cli(&self, args: &[&str]) -> std::process::Output {
        Command::new(BIN).args(args).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).output().unwrap()
    }

    async fn proxy(&self) -> NearbyProxy<'static> {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            if let Ok(conn) = zbus::connection::Builder::address(self.bus.as_str()).unwrap().build().await {
                if let Ok(p) = NearbyProxy::new(&conn).await {
                    if p.reach().await.is_ok() {
                        return p;
                    }
                }
            }
            assert!(Instant::now() < deadline, "{} did not come up", self.name);
            tokio::time::sleep(Duration::from_millis(200)).await;
        }
    }
}

impl Drop for Node {
    fn drop(&mut self) {
        if let Some(mut d) = self.daemon.take() {
            let _ = d.kill();
            let _ = d.wait();
        }
        let _ = self.dbus.kill();
        let _ = self.dbus.wait();
    }
}

fn s(d: &HashMap<String, OwnedValue>, k: &str) -> String {
    d.get(k).and_then(|v| String::try_from(v.try_clone().ok()?).ok()).unwrap_or_default()
}

fn b(d: &HashMap<String, OwnedValue>, k: &str) -> bool {
    d.get(k).and_then(|v| bool::try_from(v).ok()).unwrap_or(false)
}

/// Wait until `p` lists `id` and `ok` holds for it.
async fn wait_device(p: &NearbyProxy<'_>, id: &str, secs: u64, ok: impl Fn(&HashMap<String, OwnedValue>) -> bool) -> HashMap<String, OwnedValue> {
    let deadline = Instant::now() + Duration::from_secs(secs);
    loop {
        if let Some(d) = p.get_devices().await.unwrap().into_iter().find(|d| s(d, "id") == id) {
            if ok(&d) {
                return d;
            }
        }
        assert!(Instant::now() < deadline, "device {id} not seen as expected");
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

#[tokio::test]
async fn two_daemons_find_pair_and_reconnect() {
    let root = std::env::temp_dir().join(format!("nearby-loopback-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(&root).unwrap();

    // My devices: found by token, verified, no prompt.
    let disc1 = root.join("disc1");
    let mut a = Node::new(&root, "Alpha", &disc1);
    let mut bb = Node::new(&root, "Bravo", &disc1);
    a.trust_mine(&bb);
    bb.trust_mine(&a);
    a.start();
    bb.start();
    let pa = a.proxy().await;
    let _pb = bb.proxy().await;
    pa.start_discovery(HashMap::new()).await.unwrap();
    let d = wait_device(&pa, &bb.id(), 15, |d| b(d, "verified")).await;
    assert_eq!(s(&d, "trust"), "mine");
    assert_eq!(s(&d, "name"), "Bravo");
    // Sandbox and caller rules: this test binary may not change the reach.
    assert!(pa.set_reach("everyone").await.is_err());
    drop(a);
    drop(bb);

    // Strangers: invisible at reach "contacts"; visible and pairable at "everyone".
    let disc2 = root.join("disc2");
    let mut c = Node::new(&root, "Charlie", &disc2);
    let mut dd = Node::new(&root, "Delta", &disc2);
    c.start();
    dd.start();
    let pc = c.proxy().await;
    let pd = dd.proxy().await;
    pc.start_discovery(HashMap::new()).await.unwrap();
    tokio::time::sleep(Duration::from_secs(3)).await;
    assert!(pc.get_devices().await.unwrap().iter().all(|d| s(d, "id") != dd.id()), "a stranger at reach contacts must stay invisible");

    let out = dd.cli(&["reach", "everyone"]);
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let deadline = Instant::now() + Duration::from_secs(5);
    while pd.reach().await.unwrap() != "everyone" {
        assert!(Instant::now() < deadline, "reach did not change to everyone");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let d = wait_device(&pc, &dd.id(), 15, |_| true).await;
    assert!(!b(&d, "verified"));
    assert_eq!(s(&d, "trust"), "everyone");
    assert_eq!(s(&d, "name"), "Delta");

    let mut shown = pd.receive_pairing_code_shown().await.unwrap();
    let mut finished_d = pd.receive_pairing_finished().await.unwrap();
    let mut pair = Command::new(BIN)
        .args(["pair", &dd.id()])
        .env("DBUS_SESSION_BUS_ADDRESS", &c.bus)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let sig = tokio::time::timeout(Duration::from_secs(20), shown.next()).await.expect("code shown").unwrap();
    let code = sig.args().unwrap().code.clone();
    assert_eq!(code.len(), 6);
    let wrong = if code == "000000" { "111111" } else { "000000" };
    {
        let stdin = pair.stdin.as_mut().unwrap();
        writeln!(stdin, "{wrong}").unwrap();
        stdin.flush().unwrap();
        tokio::time::sleep(Duration::from_secs(2)).await;
        writeln!(stdin, "{code}").unwrap();
    }
    let out = tokio::task::spawn_blocking(move || pair.wait_with_output()).await.unwrap().unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout).to_string();
    assert!(out.status.success(), "pair: {stdout} {}", String::from_utf8_lossy(&out.stderr));
    assert!(stdout.contains("wrong-code") && stdout.trim_end().ends_with("paired"), "{stdout}");
    let fin = tokio::time::timeout(Duration::from_secs(10), finished_d.next()).await.unwrap().unwrap();
    assert_eq!(fin.args().unwrap().outcome, "paired");
    assert_eq!(fin.args().unwrap().device_id, c.id());

    // Save each other, go back to "contacts": they now find each other by the contacts token.
    assert!(c.cli(&["trust", &dd.id(), "device"]).status.success());
    assert!(dd.cli(&["trust", &c.id(), "device"]).status.success());
    assert!(dd.cli(&["reach", "contacts"]).status.success());
    pc.stop_discovery().await.unwrap();
    pc.start_discovery(HashMap::new()).await.unwrap();
    let d = wait_device(&pc, &dd.id(), 15, |d| b(d, "verified") && s(d, "trust") == "known").await;
    assert_eq!(s(&d, "name"), "Delta");
    // Trusting a device that never paired is refused.
    assert!(!c.cli(&["trust", "nd-0000000000000000", "device"]).status.success());
    drop(c);
    drop(dd);
    let _ = std::fs::remove_dir_all(&root);
}
