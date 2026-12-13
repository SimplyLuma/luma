// SPDX-License-Identifier: Apache-2.0
//! "My devices" are the signed-in account's. Desk runs beside a stand-in luma-connect-syncd; TV is a device of
//! account A that keeps A's Desk in its own list whatever happens on Desk, as a device that kept what it was given.

use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine as _;
use rand::RngCore;

const BIN: &str = env!("CARGO_BIN_EXE_luma-nearbyd");
const ENGINE: &str = env!("CARGO_BIN_EXE_luma-nearby-fake-engine");
const SYNC: &str = "org.projectluma.ConnectSync1";
const SYNC_PATH: &str = "/org/projectluma/ConnectSync1";

fn b64(b: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(b)
}

fn random32() -> [u8; 32] {
    let mut b = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut b);
    b
}

// ---- luma-connect-syncd ----

#[derive(Debug, zbus::DBusError)]
#[zbus(prefix = "org.projectluma.ConnectSync1.Error")]
enum SyncError {
    #[zbus(error)]
    ZBus(zbus::Error),
    SignedOut(String),
    NotMember(String),
    Offline(String),
    Failed(String),
}

#[derive(Clone)]
enum Answer {
    SignedOut,
    /// The device was dropped from the account and the service still runs for it (signed out behind its back).
    Revoked(&'static str),
    /// Signed in with this device id, Connect Sync not joined.
    NotJoined(&'static str),
    Joined(&'static str, serde_json::Value),
    /// Nobody can tell who is signed in.
    Failing,
    /// Signed in with this device id; everything that needs the Hub fails.
    Offline(&'static str),
}

struct World {
    answer: Answer,
    /// Every offer: the sign-in it went to and its "my devices" token.
    offers: Vec<(String, Vec<u8>)>,
    asked: usize,
}

struct FakeSync(Arc<Mutex<World>>);

#[zbus::interface(name = "org.projectluma.ConnectSync1")]
impl FakeSync {
    fn get_state(&self) -> Result<String, SyncError> {
        let mut w = self.0.lock().unwrap();
        w.asked += 1;
        let (device, state, attention) = match &w.answer {
            Answer::SignedOut => return Err(SyncError::SignedOut("Sign in to Luma Connect first.".into())),
            Answer::Failing => return Err(SyncError::Failed("OSError".into())),
            Answer::Revoked(d) => (d, "attention", serde_json::json!({"reason": "revoked", "detail": "", "at": 1})),
            Answer::NotJoined(d) => (d, "off", serde_json::Value::Null),
            Answer::Joined(d, _) => (d, "up_to_date", serde_json::Value::Null),
            Answer::Offline(d) => (d, "paused", serde_json::Value::Null),
        };
        Ok(serde_json::json!({"state": state, "this_device": device, "attention": attention}).to_string())
    }

    fn publish_nearby_offer(&self, _port: u32, _key: Vec<u8>, token: Vec<u8>) -> Result<String, SyncError> {
        let mut w = self.0.lock().unwrap();
        w.asked += 1;
        match w.answer.clone() {
            Answer::SignedOut => Err(SyncError::SignedOut("Sign in to Luma Connect first.".into())),
            Answer::Failing => Err(SyncError::Failed("OSError".into())),
            Answer::Offline(_) | Answer::Revoked(_) => Err(SyncError::Offline("Can't reach Luma's server.".into())),
            Answer::NotJoined(_) => Ok("no_readers".into()),
            Answer::Joined(d, _) => {
                w.offers.push((d.into(), token));
                Ok("published".into())
            }
        }
    }

    fn withdraw_nearby_offer(&self) {}

    fn nearby_peers(&self) -> Result<String, SyncError> {
        let w = self.0.lock().unwrap();
        match &w.answer {
            Answer::SignedOut => Err(SyncError::SignedOut("Sign in to Luma Connect first.".into())),
            Answer::NotJoined(_) => Err(SyncError::NotMember("This device has not joined Sync.".into())),
            Answer::Joined(_, peers) => Ok(peers.to_string()),
            _ => Err(SyncError::Offline("Can't reach Luma's server.".into())),
        }
    }
}

struct Sync {
    world: Arc<Mutex<World>>,
    bus: String,
    conn: Option<zbus::Connection>,
}

impl Sync {
    async fn start(&mut self) {
        let conn = zbus::connection::Builder::address(self.bus.as_str()).unwrap().serve_at(SYNC_PATH, FakeSync(self.world.clone())).unwrap();
        self.conn = Some(conn.name(SYNC).unwrap().build().await.unwrap());
    }

    async fn stop(&mut self) {
        self.conn.take().unwrap().close().await.unwrap();
    }

    /// From now on answer this, and say so.
    async fn becomes(&self, answer: Answer) {
        self.world.lock().unwrap().answer = answer;
        self.conn.as_ref().unwrap().emit_signal(None::<&str>, SYNC_PATH, SYNC, "NearbyPeersChanged", &()).await.unwrap();
    }

    /// Wait until the daemon asked again, then long enough for it to act on the answer.
    async fn asked_again(&self) {
        let before = self.world.lock().unwrap().asked;
        self.conn.as_ref().unwrap().emit_signal(None::<&str>, SYNC_PATH, SYNC, "NearbyPeersChanged", &()).await.unwrap();
        until(5, "Desk asks Connect Sync again", || (self.world.lock().unwrap().asked > before).then_some(())).await;
        tokio::time::sleep(Duration::from_millis(500)).await;
    }

    fn last_offer(&self) -> Option<(String, Vec<u8>)> {
        self.world.lock().unwrap().offers.last().cloned()
    }
}

// ---- the daemons ----

struct Node {
    name: String,
    bus: String,
    state: PathBuf,
    disc: PathBuf,
    out: PathBuf,
    public: [u8; 32],
    mine_token: [u8; 32],
    contacts_token: [u8; 32],
    dbus: Child,
    daemon: Option<Child>,
    others: Vec<Child>,
}

impl Node {
    fn new(root: &Path, name: &str) -> Node {
        let (state, disc, out) = (root.join(name), root.join("disc"), root.join(format!("{name}-engine")));
        for d in [&state, &disc, &out] {
            std::fs::create_dir_all(d).unwrap();
        }
        let secret = random32();
        let public = ed25519_dalek::SigningKey::from_bytes(&secret).verifying_key().to_bytes();
        let (mine_token, contacts_token) = (random32(), random32());
        let keys = serde_json::json!({"v": 1, "transport": b64(&secret), "mine_token": b64(&mine_token), "contacts_token": b64(&contacts_token)});
        std::fs::write(state.join("keys.json"), keys.to_string()).unwrap();
        let socket = root.join(format!("{name}.bus"));
        let mut dbus = Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--nopidfile", "--print-address", &format!("--address=unix:path={}", socket.display())])
            .stdout(Stdio::piped())
            .spawn()
            .expect("dbus-daemon");
        let mut line = String::new();
        BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut line).unwrap();
        Node { name: name.into(), bus: line.trim().into(), state, disc, out, public, mine_token, contacts_token, dbus, daemon: None, others: vec![] }
    }

    fn offer(&self) -> serde_json::Value {
        serde_json::json!({"device": self.name, "name": self.name, "class": "computer", "key": b64(&self.public), "token": b64(&self.mine_token)})
    }

    /// trust.json as the account's offers (`mine`) and earlier pairings (`paired`) left it.
    fn trusts(&self, mine: &[&Node], paired: &[&Node]) {
        let peer = |n: &&Node, trust: &str, token: &[u8; 32], source: &str| serde_json::json!({"key": b64(&n.public), "name": n.name, "trust": trust, "kind": "computer", "token_keys": [b64(token)], "source": source});
        let mut peers: Vec<_> = paired.iter().map(|n| peer(n, "known", &n.contacts_token, "saved")).collect();
        peers.extend(mine.iter().map(|n| peer(n, "mine", &n.mine_token, "connect-sync")));
        std::fs::write(self.state.join("trust.json"), serde_json::json!({"v": 1, "peers": peers}).to_string()).unwrap();
    }

    fn start(&mut self) {
        let child = Command::new(BIN)
            .env("DBUS_SESSION_BUS_ADDRESS", &self.bus)
            .env("LUMA_NEARBY_STATE_DIR", &self.state)
            .env("LUMA_NEARBY_DISCOVERY", format!("dir:{}", self.disc.display()))
            .env("LUMA_NEARBY_NAME", &self.name)
            .env("LUMA_NEARBY_KIND", "computer")
            .env("LUMA_BEAM_ENGINE", ENGINE)
            .env("LUMA_FAKE_ENGINE_OUT", &self.out)
            .spawn()
            .expect("luma-nearbyd");
        self.daemon = Some(child);
    }

    async fn up(&mut self) {
        self.start();
        until(15, "the daemon is up", || self.try_cli(&["status"])).await;
    }

    fn kill(&mut self) {
        let mut d = self.daemon.take().unwrap();
        let _ = d.kill();
        let _ = d.wait();
    }

    fn try_cli(&self, args: &[&str]) -> Option<String> {
        let o = Command::new(BIN).args(args).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).output().unwrap();
        o.status.success().then(|| String::from_utf8_lossy(&o.stdout).to_string())
    }

    /// (name, trust) of every device this one knows, by name.
    fn known(&self) -> Vec<(String, String)> {
        let mut v: Vec<_> = self
            .try_cli(&["trusted"])
            .unwrap()
            .lines()
            .map(|l| {
                let f: Vec<&str> = l.split('\t').collect();
                (f[4].trim().to_string(), f[1].to_string())
            })
            .collect();
        v.sort();
        v
    }

    /// The same from trust.json.
    fn stored(&self) -> Vec<(String, String)> {
        let t: serde_json::Value = serde_json::from_slice(&std::fs::read(self.state.join("trust.json")).unwrap()).unwrap();
        let mut v: Vec<_> = t["peers"].as_array().unwrap().iter().map(|p| (p["name"].as_str().unwrap().to_string(), p["trust"].as_str().unwrap().to_string())).collect();
        v.sort();
        v
    }

    fn stored_token(&self) -> Vec<u8> {
        let k: serde_json::Value = serde_json::from_slice(&std::fs::read(self.state.join("keys.json")).unwrap()).unwrap();
        URL_SAFE_NO_PAD.decode(k["mine_token"].as_str().unwrap()).unwrap()
    }

    async fn knows(&self, what: &str, want: &[(&str, &str)]) {
        let want: Vec<_> = want.iter().map(|(a, b)| (a.to_string(), b.to_string())).collect();
        until(8, &format!("{what}: {want:?}"), || (self.known() == want && self.stored() == want).then_some(())).await;
    }

    /// Keep discovering for the rest of the test.
    fn discover(&mut self) {
        let holder = Command::new(BIN).args(["screens", "600"]).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).stdout(Stdio::null()).spawn().unwrap();
        self.others.push(holder);
    }

    /// The available beam screen called `name`.
    fn screen(&self, name: &str) -> Option<String> {
        let out = self.try_cli(&["screens", "2"])?;
        let line = out.lines().find(|l| l.contains(name) && l.contains("beam"))?;
        line.split(|c: char| !(c.is_ascii_alphanumeric() || c == '-')).find(|t| t.starts_with("scr-")).map(str::to_string)
    }

    /// `luma-nearby cast`: the states it prints.
    fn cast(&mut self, screen: &str) -> std::sync::mpsc::Receiver<String> {
        let mut cast = Command::new(BIN).args(["cast", screen, "mirror", "-", "monitor=TEST-1"]).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).stdout(Stdio::piped()).spawn().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let stdout = cast.stdout.take().unwrap();
        self.others.push(cast);
        std::thread::spawn(move || {
            for l in BufReader::new(stdout).lines().map_while(Result::ok) {
                let _ = tx.send(l);
            }
        });
        rx
    }
}

impl Drop for Node {
    fn drop(&mut self) {
        for p in self.others.iter_mut().chain(self.daemon.iter_mut()).chain([&mut self.dbus]) {
            let _ = p.kill();
            let _ = p.wait();
        }
    }
}

async fn until<T>(secs: u64, what: &str, mut f: impl FnMut() -> Option<T>) -> T {
    let deadline = Instant::now() + Duration::from_secs(secs);
    loop {
        if let Some(v) = f() {
            return v;
        }
        assert!(Instant::now() < deadline, "timed out: {what}");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

async fn line(rx: &std::sync::mpsc::Receiver<String>, secs: u64, want: &str) -> Vec<String> {
    let mut seen = vec![];
    until(secs, want, || {
        seen.extend(rx.try_iter());
        seen.iter().any(|l| l.starts_with(want)).then_some(())
    })
    .await;
    seen
}

struct Lab {
    root: PathBuf,
    desk: Node,
    tv: Node,
    phone: Node,
    sync: Sync,
}

/// Desk signed in as A (device "desk-a") with TV; Phone is paired by hand and also one of A's devices.
async fn lab(test: &str) -> Lab {
    let root = std::env::temp_dir().join(format!("nsi-{test}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(&root).unwrap();
    let (mut desk, mut tv, phone) = (Node::new(&root, "Desk"), Node::new(&root, "TV"), Node::new(&root, "Phone"));
    desk.trusts(&[], &[&phone]);
    let world = World { answer: Answer::Joined("desk-a", serde_json::json!([tv.offer(), phone.offer()])), offers: vec![], asked: 0 };
    let mut sync = Sync { world: Arc::new(Mutex::new(world)), bus: desk.bus.clone(), conn: None };
    sync.start().await;
    desk.up().await;
    until(8, "both of A's devices are mine", || (desk.known() == [("Phone".into(), "mine".into()), ("TV".into(), "mine".into())]).then_some(())).await;
    // What A's devices were given for Desk.
    let (to, token) = sync.last_offer().unwrap();
    assert_eq!(to, "desk-a");
    desk.mine_token = token.try_into().unwrap();
    tv.trusts(&[&desk], &[]);
    tv.up().await;
    Lab { root, desk, tv, phone, sync }
}

const PAIRED: &[(&str, &str)] = &[("Phone", "known")];

#[tokio::test(flavor = "multi_thread")]
async fn signing_out_ends_what_the_accounts_devices_may_do() {
    let Lab { root, mut desk, mut tv, phone, mut sync } = lab("out").await;
    desk.try_cli(&["receiver", "on"]).unwrap();
    tv.discover();
    let screen = until(30, "TV finds Desk", || tv.screen("Desk")).await;
    let cast = tv.cast(&screen);
    let seen = line(&cast, 20, "active").await;
    assert!(!seen.iter().any(|l| l.starts_with("waiting")), "one of my devices beams without being asked for: {seen:?}");

    sync.becomes(Answer::SignedOut).await;
    desk.knows("only the paired device is left", PAIRED).await;
    line(&cast, 8, "ended").await;
    let token = desk.stored_token();
    assert_ne!(token, desk.mine_token, "a new token, on disk");
    until(10, "TV no longer finds Desk", || tv.screen("Desk").is_none().then_some(())).await;

    // It stays so after a restart, with or without the service.
    desk.kill();
    desk.up().await;
    sync.asked_again().await;
    desk.knows("after a restart", PAIRED).await;
    assert_eq!(desk.stored_token(), token, "renewed once");

    // A again: a new sign-in, its devices are back, and they are given the new token.
    sync.becomes(Answer::Joined("desk-a2", serde_json::json!([tv.offer()]))).await;
    desk.knows("A again", &[("Phone", "known"), ("TV", "mine")]).await;
    let (to, offered) = sync.last_offer().unwrap();
    assert_eq!(to, "desk-a2");
    assert_ne!(offered, desk.mine_token);
    assert_eq!(offered, desk.stored_token());

    // Signed out while neither service ran.
    desk.kill();
    sync.stop().await;
    sync.world.lock().unwrap().answer = Answer::SignedOut;
    desk.up().await;
    sync.start().await;
    desk.knows("signed out while the services were down", PAIRED).await;
    drop((desk, tv, phone));
    let _ = std::fs::remove_dir_all(&root);
}

#[tokio::test(flavor = "multi_thread")]
async fn another_account_never_gets_the_last_ones_devices() {
    let Lab { root, desk, tv, phone, sync } = lab("other").await;
    sync.becomes(Answer::NotJoined("desk-b")).await;
    desk.knows("B signed in, not joined", PAIRED).await;
    let token = desk.stored_token();
    assert_ne!(token, desk.mine_token);

    let laptop = Node::new(&root, "Laptop");
    sync.becomes(Answer::Joined("desk-b", serde_json::json!([laptop.offer()]))).await;
    desk.knows("B joined", &[("Laptop", "mine"), ("Phone", "known")]).await;
    assert_eq!(sync.last_offer().unwrap(), ("desk-b".into(), token), "joining keeps the sign-in's token");

    // Straight back to A, then dropped by the Hub while the service still runs for A.
    sync.becomes(Answer::Joined("desk-a2", serde_json::json!([tv.offer()]))).await;
    desk.knows("A again", &[("Phone", "known"), ("TV", "mine")]).await;
    let given = |to: &str| sync.world.lock().unwrap().offers.iter().filter(|(d, _)| d == to).map(|(_, t)| t.clone()).collect::<Vec<_>>();
    assert!(given("desk-a2").iter().all(|t| !given("desk-b").contains(t) && !given("desk-a").contains(t)), "no account is given another's token");
    sync.becomes(Answer::Revoked("desk-a2")).await;
    desk.knows("dropped from the account", PAIRED).await;
    drop((desk, tv, phone, laptop));
    let _ = std::fs::remove_dir_all(&root);
}

#[tokio::test(flavor = "multi_thread")]
async fn a_passing_error_drops_nothing() {
    let Lab { root, mut desk, mut tv, phone, mut sync } = lab("error").await;
    let mine: &[(&str, &str)] = &[("Phone", "mine"), ("TV", "mine")];
    let known = |d: &Node| d.known().iter().map(|(a, b)| (a.clone(), b.clone())).collect::<Vec<_>>();
    let want: Vec<_> = mine.iter().map(|(a, b)| (a.to_string(), b.to_string())).collect();
    desk.try_cli(&["receiver", "on"]).unwrap();
    tv.discover();
    let screen = until(30, "TV finds Desk", || tv.screen("Desk")).await;
    let cast = tv.cast(&screen);
    line(&cast, 20, "active").await;

    for answer in [Answer::Offline("desk-a"), Answer::Failing] {
        sync.becomes(answer).await;
        sync.asked_again().await;
        assert_eq!(known(&desk), want);
    }
    sync.stop().await;
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(known(&desk), want, "the service stopped");
    sync.world.lock().unwrap().answer = Answer::Joined("desk-a", serde_json::json!([tv.offer(), phone.offer()]));
    sync.start().await;
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(known(&desk), want, "the service is back");
    assert!(!cast.try_iter().any(|l| l.starts_with("ended")), "the session goes on");
    assert_eq!(sync.last_offer().unwrap().1, desk.mine_token, "the same token");

    // Started without the service: as it was left.
    sync.stop().await;
    desk.kill();
    desk.up().await;
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(known(&desk), want, "started without the service");
    drop((desk, tv, phone));
    let _ = std::fs::remove_dir_all(&root);
}
