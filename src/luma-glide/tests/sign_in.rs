// SPDX-License-Identifier: Apache-2.0
//! The devices Glide talks to are the signed-in account's. Desk runs luma-glide beside a stand-in luma-connect-syncd
//! and a stand-in Mutter that writes down what is injected; TV is a device of account A that keeps what it was given
//! for Desk (address and key) whatever happens there, speaking the wire protocol itself.
use std::io::{BufRead, BufReader};
use std::net::SocketAddr;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use reis::eis;
use reis::request::{DeviceCapability as Cap, EisRequest, EisRequestConverter};
use tokio::net::UdpSocket;

#[allow(dead_code)]
#[path = "../src/wire.rs"]
mod wire;
use wire::{Msg, Rel};

const BIN: &str = env!("CARGO_BIN_EXE_luma-glide");
const SYNC: &str = "org.projectluma.ConnectSync1";
const SYNC_PATH: &str = "/org/projectluma/ConnectSync1";
const KEY_A: u32 = 30;
const BTN_LEFT: u32 = 0x110;
/// Every connection a device of the account makes has its own id.
static SID: AtomicU32 = AtomicU32::new(1);

fn b64(b: &[u8]) -> String {
    const A: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    b.chunks(3).flat_map(|c| {
        let n = c.iter().fold(0u32, |n, &x| n << 8 | x as u32) << (8 * (3 - c.len()));
        (0..=c.len()).map(move |i| A[(n >> (18 - 6 * i)) as usize & 63] as char)
    }).collect()
}

async fn sleep(ms: u64) { tokio::time::sleep(Duration::from_millis(ms)).await }

async fn until<T>(secs: u64, what: &str, mut f: impl FnMut() -> Option<T>) -> T {
    let deadline = Instant::now() + Duration::from_secs(secs);
    loop {
        if let Some(v) = f() { return v; }
        assert!(Instant::now() < deadline, "timed out: {what}");
        sleep(50).await;
    }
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

#[derive(Clone, Debug)]
enum Answer {
    SignedOut,
    /// This device was removed from the account and the service still runs for it.
    Revoked(&'static str),
    /// Signed in with this device id, Connect Sync not joined.
    NotJoined(&'static str),
    Joined(&'static str, serde_json::Value),
    /// Signed in with this device id; everything that needs the Hub fails.
    Offline(&'static str),
    /// Nobody can tell who is signed in.
    Failing,
}

struct World {
    answer: Answer,
    /// Every offer: the sign-in it went to, its port and its key.
    offers: Vec<(String, u16, Vec<u8>)>,
    asked: usize,
    /// ListDevices' answer; none: the devices with an offer.
    devices: Option<serde_json::Value>,
    /// GlidePeers waits for the Hub and doesn't come back.
    stuck: bool,
}

impl World {
    fn error(&self) -> SyncError {
        match self.answer {
            Answer::SignedOut => SyncError::SignedOut("Sign in to Luma Connect first.".into()),
            Answer::NotJoined(_) => SyncError::NotMember("This device has not joined Sync.".into()),
            Answer::Failing => SyncError::Failed("OSError".into()),
            _ => SyncError::Offline("Can't reach Luma's server.".into()),
        }
    }
}

/// ListDevices as the service gives it: every device of the account, with an offer or without.
fn account(me: &str, others: &[&str]) -> serde_json::Value {
    let row = |d: &str, this: bool| serde_json::json!({"device": d, "name": d, "class": "computer", "state": "member", "this_device": this, "last_sync": 1});
    std::iter::once(row(me, true)).chain(others.iter().map(|d| row(d, false))).collect()
}

struct FakeSync(Arc<Mutex<World>>);

#[zbus::interface(name = "org.projectluma.ConnectSync1")]
impl FakeSync {
    fn get_state(&self) -> Result<String, SyncError> {
        let w = self.0.lock().unwrap();
        let (device, state, attention) = match &w.answer {
            Answer::SignedOut | Answer::Failing => return Err(w.error()),
            Answer::Revoked(d) => (d, "attention", serde_json::json!({"reason": "revoked", "detail": "", "at": 1})),
            Answer::NotJoined(d) => (d, "off", serde_json::Value::Null),
            Answer::Joined(d, _) => (d, "up_to_date", serde_json::Value::Null),
            Answer::Offline(d) => (d, "paused", serde_json::Value::Null),
        };
        Ok(serde_json::json!({"state": state, "this_device": device, "attention": attention}).to_string())
    }
    fn publish_glide_offer(&self, port: u32, key: Vec<u8>) -> Result<String, SyncError> {
        let mut w = self.0.lock().unwrap();
        let Answer::Joined(d, _) = w.answer else { return Err(w.error()) };
        w.offers.push((d.into(), port as u16, key));
        Ok("published".into())
    }
    fn withdraw_glide_offer(&self) {}
    fn list_devices(&self) -> Result<String, SyncError> {
        let w = self.0.lock().unwrap();
        match (&w.answer, &w.devices) {
            (Answer::Joined(..) | Answer::Offline(_), Some(list)) => Ok(list.to_string()),
            (Answer::Joined(me, peers), None) => Ok(account(me, &peers.as_array().unwrap().iter().map(|p| p["device"].as_str().unwrap()).collect::<Vec<_>>()).to_string()),
            _ => Err(w.error()),
        }
    }
    async fn glide_peers(&self) -> Result<String, SyncError> {
        if self.0.lock().unwrap().stuck { sleep(60_000).await; }
        let mut w = self.0.lock().unwrap();
        w.asked += 1;
        match &w.answer { Answer::Joined(_, peers) => Ok(peers.to_string()), _ => Err(w.error()) }
    }
}

struct Sync { world: Arc<Mutex<World>>, bus: String, conn: Option<zbus::Connection> }

impl Sync {
    async fn start(&mut self) {
        let conn = zbus::connection::Builder::address(self.bus.as_str()).unwrap().serve_at(SYNC_PATH, FakeSync(self.world.clone())).unwrap();
        self.conn = Some(conn.name(SYNC).unwrap().build().await.unwrap());
    }
    async fn stop(&mut self) { self.conn.take().unwrap().close().await.unwrap(); }
    async fn says(&self, signal: &str) {
        self.conn.as_ref().unwrap().emit_signal(None::<&str>, SYNC_PATH, SYNC, signal, &()).await.unwrap();
    }
    /// From now on answer this, and say so as the service does: a cycle that finds the device removed says only
    /// StateChanged, and what was last offered is offered to the next sign-in too. Then long enough for Desk to act.
    async fn becomes(&self, answer: Answer) {
        let revoked = matches!(answer, Answer::Revoked(_));
        {
            let mut w = self.world.lock().unwrap();
            let last = w.offers.last().cloned();
            if let (Answer::Joined(to, _), Answer::Joined(d, _), Some((_, port, key))) = (&w.answer, &answer, last) {
                if to != d { w.offers.push((d.to_string(), port, key)); }
            }
            w.answer = answer;
        }
        self.says("StateChanged").await;
        if !revoked { self.says("GlidePeersChanged").await; }
        sleep(2000).await;
    }
    fn last_offer(&self) -> Option<(String, u16, Vec<u8>)> { self.world.lock().unwrap().offers.last().cloned() }
}

// ---- Mutter ----

/// What reached Desk's session, and how many injection sessions are open.
#[derive(Clone, Default)]
struct Injected { events: Arc<Mutex<Vec<String>>>, open: Arc<AtomicUsize> }

impl Injected {
    /// `e` reaches the screen within three seconds.
    async fn gets(&self, e: &str) -> bool {
        for _ in 0..60 {
            if self.events.lock().unwrap().iter().any(|x| x == e) { return true; }
            sleep(50).await;
        }
        false
    }
    fn open(&self) -> usize { self.open.load(Ordering::SeqCst) }
}

struct FakeRemoteDesktop { injected: Injected, made: usize }

#[zbus::interface(name = "org.gnome.Mutter.RemoteDesktop")]
impl FakeRemoteDesktop {
    async fn create_session(&mut self, #[zbus(object_server)] server: &zbus::ObjectServer) -> zbus::zvariant::OwnedObjectPath {
        self.made += 1;
        let path = format!("/org/gnome/Mutter/RemoteDesktop/Session/u{}", self.made);
        server.at(path.as_str(), FakeSession(self.injected.clone())).await.unwrap();
        path.try_into().unwrap()
    }
}

struct FakeSession(Injected);

#[zbus::interface(name = "org.gnome.Mutter.RemoteDesktop.Session")]
impl FakeSession {
    fn start(&self) { self.0.open.fetch_add(1, Ordering::SeqCst); }
    fn stop(&self) { self.0.open.fetch_sub(1, Ordering::SeqCst); }
    #[zbus(name = "ConnectToEIS")]
    fn connect_to_eis(&self, _options: std::collections::HashMap<String, zbus::zvariant::OwnedValue>) -> zbus::zvariant::OwnedFd {
        let (ours, theirs) = UnixStream::pair().unwrap();
        let events = self.0.events.clone();
        std::thread::spawn(move || screen(ours, events));
        std::os::fd::OwnedFd::from(theirs).into()
    }
}

/// A 1920x1080 screen with a pointer and a keyboard, until the client goes.
fn screen(socket: UnixStream, events: Arc<Mutex<Vec<String>>>) {
    let ctx = eis::Context::new(socket).unwrap();
    let mut hello = reis::handshake::EisHandshaker::new(&ctx, 1);
    let mut conv: Option<EisRequestConverter> = None;
    let (mut seat, mut devices) = (None, vec![]);
    let _ = ctx.flush();
    loop {
        std::thread::sleep(Duration::from_millis(2));
        if ctx.read().is_err() { return; }   // gone; Ok(0) is nothing new
        while let Some(reis::PendingRequestResult::Request(req)) = ctx.pending_request() {
            let Some(c) = conv.as_mut() else {
                if let Some(resp) = hello.handle_request(req).unwrap() {
                    let c = EisRequestConverter::new(&ctx, resp, 1);
                    seat = Some(c.handle().add_seat(Some("seat"), Cap::PointerAbsolute | Cap::Button | Cap::Scroll | Cap::Keyboard));
                    conv = Some(c);
                }
                continue;
            };
            if let Err(e) = c.handle_request(req) { eprintln!("stand-in Mutter: {e}"); return; }
            while let Some(req) = c.next_request() {
                let said = match req {
                    EisRequest::Bind(_) => {
                        let seat = seat.as_ref().unwrap();
                        let kind = eis::device::DeviceType::Virtual;
                        devices.push(seat.add_device(Some("pointer"), kind, Cap::PointerAbsolute | Cap::Button | Cap::Scroll, |d| d.device().region(0, 0, 1920, 1080, 1.0)));
                        devices.push(seat.add_device(Some("keyboard"), kind, Cap::Keyboard.into(), |_| {}));
                        for d in &devices { d.resumed(); }
                        continue;
                    }
                    EisRequest::PointerMotionAbsolute(m) => format!("pointer {} {}", m.dx_absolute, m.dy_absolute),
                    EisRequest::Button(b) => format!("button {} {:?}", b.button, b.state),
                    EisRequest::KeyboardKey(k) => format!("key {} {:?}", k.key, k.state),
                    _ => continue,
                };
                events.lock().unwrap().push(said);
            }
        }
        let _ = match &conv { Some(c) => c.handle().flush(), None => ctx.flush() };
    }
}

// ---- a device of the account ----

struct Device { name: &'static str, private: Vec<u8>, public: Vec<u8>, sock: Arc<UdpSocket>, controlled: Arc<AtomicUsize> }

struct Session { sock: UdpSocket, to: SocketAddr, sid: u32, ts: snow::StatelessTransportState, nonce: u64, rel: wire::Reliable }

impl Device {
    /// It also answers whoever reaches it, and counts what it is told to do.
    async fn new(name: &'static str) -> Device {
        let kp = snow::Builder::new(wire::NOISE.parse().unwrap()).generate_keypair().unwrap();
        let sock = Arc::new(UdpSocket::bind("127.0.0.1:0").await.unwrap());
        let controlled = Arc::new(AtomicUsize::new(0));
        let (s, key, count) = (sock.clone(), kp.private.clone(), controlled.clone());
        tokio::spawn(async move {
            let (mut buf, mut ts) = (vec![0u8; 2048], None::<snow::StatelessTransportState>);
            while let Ok((n, from)) = s.recv_from(&mut buf).await {
                let mut r = wire::R::new(&buf[..n]);
                let mut plain = vec![0u8; 2048];
                match r.u8() {
                    Some(wire::HS1) => {
                        let sid = r.u32().unwrap();
                        let mut hs = snow::Builder::new(wire::NOISE.parse().unwrap()).local_private_key(&key).unwrap().build_responder().unwrap();
                        if hs.read_message(r.rest(), &mut plain).is_err() { continue; }
                        let n = hs.write_message(b"{}", &mut plain).unwrap();
                        let out = [&[wire::HS2][..], &sid.to_le_bytes(), &7u32.to_le_bytes(), &plain[..n]].concat();
                        s.send_to(&out, from).await.unwrap();
                        ts = Some(hs.into_stateless_transport_mode().unwrap());
                    }
                    Some(wire::DATA) => {
                        let (_, nonce) = (r.u32(), r.u64().unwrap());
                        let Some(Ok(n)) = ts.as_ref().map(|t| t.read_message(nonce, r.rest(), &mut plain)) else { continue };
                        let moves = wire::decode(&plain[..n]).unwrap().iter().filter(|m| matches!(m, Msg::Motion { .. })).count();
                        count.fetch_add(moves, Ordering::SeqCst);
                    }
                    _ => {}
                }
            }
        });
        Device { name, private: kp.private, public: kp.public, sock, controlled }
    }

    fn port(&self) -> u16 { self.sock.local_addr().unwrap().port() }

    fn offer(&self) -> serde_json::Value {
        serde_json::json!({"device": self.name, "name": self.name, "class": "computer", "addresses": ["127.0.0.1"],
                           "port": self.port(), "key": b64(&self.public), "same_network": true})
    }

    /// Connect to the device at `port` that has `key`; None when it doesn't answer.
    async fn dial(&self, port: u16, key: &[u8]) -> Option<Session> {
        let mut hs = snow::Builder::new(wire::NOISE.parse().unwrap()).local_private_key(&self.private).unwrap().remote_public_key(key).unwrap().build_initiator().unwrap();
        let mut m = [0u8; 512];
        let n = hs.write_message(b"{}", &mut m).unwrap();
        let hello = [&[wire::HS1][..], &SID.fetch_add(1, Ordering::SeqCst).to_le_bytes(), &m[..n]].concat();
        let sock = UdpSocket::bind("127.0.0.1:0").await.unwrap();
        let to: SocketAddr = ([127, 0, 0, 1], port).into();
        let mut buf = [0u8; 2048];
        for _ in 0..10 {
            sock.send_to(&hello, to).await.unwrap();
            let Ok(Ok(n)) = tokio::time::timeout(Duration::from_millis(100), sock.recv(&mut buf)).await else { continue };
            let mut r = wire::R::new(&buf[..n]);
            if r.u8() != Some(wire::HS2) { continue; }
            let (_, sid) = (r.u32(), r.u32().unwrap());
            hs.read_message(r.rest(), &mut m).unwrap();
            return Some(Session { sock, to, sid, ts: hs.into_stateless_transport_mode().unwrap(), nonce: 0, rel: Default::default() });
        }
        None
    }
}

impl Session {
    async fn send(&mut self, rel: Rel) {
        let msg = self.rel.push(rel, 0);
        let (mut plain, mut ct) = (vec![], vec![0u8; 2048]);
        wire::encode(&[msg], &mut plain);
        let n = self.ts.write_message(self.nonce, &plain, &mut ct).unwrap();
        let out = [&[wire::DATA][..], &self.sid.to_le_bytes(), &self.nonce.to_le_bytes(), &ct[..n]].concat();
        self.nonce += 1;
        let _ = self.sock.send_to(&out, self.to).await;
    }

    /// Move the pointer in, click and type `key`. True when all of it reached the screen.
    async fn uses(&mut self, desk: &Desk, key: u32) -> bool {
        desk.injected.events.lock().unwrap().clear();
        self.send(Rel::Enter { edge: 1, pos: 0.5, clip_ms: 0, cdx: 0, cdy: 0 }).await;
        desk.injected.gets("pointer 1 540").await;   // a new session injects once Mutter's devices are there
        for down in [true, false] {
            self.send(Rel::Button { code: BTN_LEFT, down, cdx: 0, cdy: 0 }).await;
            self.send(Rel::Key { code: key, down }).await;
        }
        let last = desk.injected.gets(&format!("key {key} Released")).await;
        let got = desk.injected.events.lock().unwrap().clone();
        let all = ["pointer 1 540", "button 272 Press", "button 272 Released"].iter().all(|e| got.iter().any(|g| g == e));
        assert!(if last { all } else { got.is_empty() }, "all or nothing, not {got:?}");
        last
    }
}

// ---- Desk ----

struct Desk { root: PathBuf, bus: String, dbus: Child, daemon: Option<Child>, injected: Injected, _mutter: zbus::Connection }

impl Desk {
    async fn new(test: &str) -> Desk {
        let root = std::env::temp_dir().join(format!("gsi-{test}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("luma-glide")).unwrap();
        let mut dbus = Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--nopidfile", "--print-address", &format!("--address=unix:path={}", root.join("bus").display())])
            .stdout(Stdio::piped()).spawn().expect("dbus-daemon");
        let mut line = String::new();
        BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut line).unwrap();
        let bus = line.trim().to_string();
        let injected = Injected::default();
        let mutter = zbus::connection::Builder::address(bus.as_str()).unwrap()
            .serve_at("/org/gnome/Mutter/RemoteDesktop", FakeRemoteDesktop { injected: injected.clone(), made: 0 }).unwrap()
            .name("org.gnome.Mutter.RemoteDesktop").unwrap().build().await.unwrap();
        Desk { root, bus, dbus, daemon: None, injected, _mutter: mutter }
    }
    fn command(&self, args: &[&str]) -> Command {
        let mut c = Command::new(BIN);
        c.args(args).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).env("XDG_CONFIG_HOME", &self.root).env("XDG_STATE_HOME", &self.root)
            .env("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=/nonexistent").env("LUMA_GLIDE_PORT", "0");
        c
    }
    async fn up(&mut self) {
        self.daemon = Some(self.command(&["daemon"]).spawn().unwrap());
        until(10, "luma-glide is up", || self.cli(&["status"])).await;
    }
    fn cli(&self, args: &[&str]) -> Option<String> {
        let o = self.command(args).stderr(Stdio::null()).output().unwrap();
        o.status.success().then(|| String::from_utf8_lossy(&o.stdout).trim().to_string())
    }
    /// The devices it would reach or let in.
    fn knows(&self) -> Vec<String> {
        self.cli(&["peers"]).unwrap().lines().map(|l| l.split('\t').next().unwrap().to_string()).collect()
    }
    /// Control `device` for as long as it goes (30 s); the child ends when the session does.
    fn controls(&self, device: &str) -> Child { self.command(&["bench", device, "30", "100"]).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap() }
}

impl Drop for Desk {
    fn drop(&mut self) {
        for p in self.daemon.iter_mut().chain([&mut self.dbus]) { let _ = p.kill(); let _ = p.wait(); }
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

/// Desk signed in to A as "desk-a" with TV, and what TV was given for it.
async fn lab(test: &str) -> (Desk, Device, Sync, (u16, Vec<u8>)) {
    let mut desk = Desk::new(test).await;
    let tv = Device::new("tv").await;
    let world = World { answer: Answer::Joined("desk-a", serde_json::json!([tv.offer()])), offers: vec![], asked: 0, devices: None, stuck: false };
    let mut sync = Sync { world: Arc::new(Mutex::new(world)), bus: desk.bus.clone(), conn: None };
    sync.start().await;
    desk.up().await;
    until(8, "Desk knows TV", || (desk.knows() == ["tv"]).then_some(())).await;
    let (to, port, key) = until(8, "Desk offers itself", || sync.last_offer()).await;
    assert_eq!(to, "desk-a");
    (desk, tv, sync, (port, key))
}

/// What A's TV still is or does at Desk after `case`.
async fn left(case: &'static str) -> Vec<&'static str> {
    let (desk, tv, sync, (port, key)) = lab(&case.replace([',', ' '], "")).await;
    let laptop = Device::new("laptop").await;
    let mut open = tv.dial(port, &key).await.expect("TV connects");
    assert!(open.uses(&desk, KEY_A).await, "one of my devices points, clicks and types");
    let mut controlling = desk.controls("tv");
    until(5, "Desk controls TV", || (tv.controlled.load(Ordering::SeqCst) > 10).then_some(())).await;

    sync.becomes(match case {
        "signed out" => Answer::SignedOut,
        "removed" => Answer::Revoked("desk-a"),
        "B, not joined" => Answer::NotJoined("desk-b"),
        _ => Answer::Joined("desk-b", serde_json::json!([laptop.offer()])),
    }).await;
    let mut still = vec![];
    if desk.knows().contains(&"tv".to_string()) { still.push("listed"); }
    if open.uses(&desk, KEY_A + 1).await { still.push("types in the open session"); }
    if controlling.try_wait().unwrap().is_none() { still.push("controlled from Desk"); }
    let _ = controlling.kill();
    let _ = controlling.wait();
    if let Some(mut s) = tv.dial(port, &key).await {
        still.push("connects");
        if s.uses(&desk, KEY_A + 2).await { still.push("types in a new session"); }
    }
    if case == "B, joined" {
        let (to, _, now) = sync.last_offer().unwrap();
        assert_eq!(to, "desk-b");
        if now == key { still.push("has the key B's devices are given"); }
        if tv.dial(port, &now).await.is_some() { still.push("connects to B's Desk"); }
        assert_eq!(desk.knows(), ["laptop"]);
        assert!(laptop.dial(port, &now).await.expect("B's device connects").uses(&desk, KEY_A).await);
    } else {
        sleep(500).await;
        if desk.injected.open() > 0 { still.push("holds an input session"); }
    }
    still
}

#[tokio::test(flavor = "multi_thread")]
async fn the_accounts_devices_are_out_when_the_sign_in_ends() {
    let cases = ["signed out", "removed", "B, not joined", "B, joined"].map(|case| (case, tokio::spawn(left(case))));
    let mut found = vec![];
    for (case, task) in cases { found.push((case, task.await.unwrap())); }
    assert!(found.iter().all(|(_, still)| still.is_empty()), "A's TV after A's sign-in ended: {found:#?}");
}

/// Connect Sync can wait a minute for the Hub with one answer; what it says meanwhile counts at once.
#[tokio::test(flavor = "multi_thread")]
async fn a_call_that_hangs_holds_nothing_up() {
    for removed in [false, true] {
        let (desk, tv, sync, (port, key)) = lab(if removed { "stuckremoved" } else { "stuckout" }).await;
        let mut open = tv.dial(port, &key).await.expect("TV connects");
        assert!(open.uses(&desk, KEY_A).await);
        sync.world.lock().unwrap().stuck = true;
        sync.says("GlidePeersChanged").await;
        sleep(500).await;
        if removed { sync.world.lock().unwrap().devices = Some(account("desk-a", &[])); }
        else { sync.world.lock().unwrap().answer = Answer::SignedOut; }
        sync.says("StateChanged").await;
        sleep(1000).await;
        assert!(desk.knows().is_empty(), "removed: {removed}");
        assert!(!open.uses(&desk, KEY_A + 1).await, "removed: {removed}");
        assert!(tv.dial(port, &key).await.is_none(), "removed: {removed}");
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn the_same_account_again_gives_its_devices_the_new_key() {
    let (desk, tv, sync, (port, key)) = lab("again").await;
    sync.becomes(Answer::SignedOut).await;
    assert!(desk.knows().is_empty());
    sync.becomes(Answer::Joined("desk-a2", serde_json::json!([tv.offer()]))).await;
    let (to, _, now) = sync.last_offer().unwrap();
    assert_eq!(to, "desk-a2");
    assert_ne!(now, key);
    assert!(tv.dial(port, &key).await.is_none(), "the old key is gone");
    assert!(tv.dial(port, &now).await.expect("TV connects").uses(&desk, KEY_A).await);
}

#[tokio::test(flavor = "multi_thread")]
async fn a_passing_error_changes_nothing() {
    let (desk, tv, mut sync, (port, key)) = lab("error").await;
    let mut open = tv.dial(port, &key).await.expect("TV connects");
    assert!(open.uses(&desk, KEY_A).await);
    for answer in [Answer::Offline("desk-a"), Answer::Failing] {
        sync.becomes(answer.clone()).await;
        assert_eq!(desk.knows(), ["tv"], "{answer:?}");
        assert!(open.uses(&desk, KEY_A).await, "{answer:?}: the session goes on");
    }
    sync.stop().await;
    sleep(500).await;
    assert!(open.uses(&desk, KEY_A).await, "the service stopped");
    sync.world.lock().unwrap().answer = Answer::Joined("desk-a", serde_json::json!([tv.offer()]));
    sync.start().await;
    sync.says("StateChanged").await;
    sync.says("GlidePeersChanged").await;
    sleep(500).await;
    assert_eq!(desk.knows(), ["tv"]);
    assert!(open.uses(&desk, KEY_A).await, "the service is back");
    assert!(sync.world.lock().unwrap().offers.iter().all(|o| o.2 == key), "the same key");
    assert!(tv.dial(port, &key).await.is_some());
}

/// Desk with one session open each way, one of them TV's (`tv_controls`: the one into Desk), the other the laptop's. Then
/// TV is removed from the account. What TV still is or does.
async fn removed(test: &str, tv_controls: bool) -> Vec<&'static str> {
    let (desk, tv, sync, (port, key)) = lab(test).await;
    let laptop = Device::new("laptop").await;
    sync.becomes(Answer::Joined("desk-a", serde_json::json!([laptop.offer(), tv.offer()]))).await;
    let (over, under) = if tv_controls { (&tv, &laptop) } else { (&laptop, &tv) };
    let mut open = over.dial(port, &key).await.expect("connects");
    assert!(open.uses(&desk, KEY_A).await);
    let mut controlling = desk.controls(under.name);
    until(5, "Desk controls it", || (under.controlled.load(Ordering::SeqCst) > 10).then_some(())).await;

    // The service says only StateChanged: the glide zone may not have moved.
    sync.world.lock().unwrap().answer = Answer::Joined("desk-a", serde_json::json!([laptop.offer()]));
    sync.says("StateChanged").await;
    sleep(2000).await;
    let mut still = vec![];
    if desk.knows().contains(&"tv".to_string()) { still.push("listed"); }
    // First: Device answers nothing, so Desk gives up on it after five seconds.
    let under_open = controlling.try_wait().unwrap().is_none();
    let over_open = open.uses(&desk, KEY_A + 1).await;
    let (tvs, laptops) = if tv_controls { (over_open, under_open) } else { (under_open, over_open) };
    if tvs { still.push(if tv_controls { "types in the open session" } else { "controlled from Desk" }); }
    assert!(laptops, "the laptop's session goes on");
    let _ = controlling.kill();
    let _ = controlling.wait();
    if tv.dial(port, &key).await.is_some() { still.push("connects"); }
    assert!(laptop.dial(port, &key).await.expect("the laptop connects").uses(&desk, KEY_A).await);
    still
}

#[tokio::test(flavor = "multi_thread")]
async fn a_removed_device_is_out_and_the_others_stay() {
    let (a, b) = tokio::join!(removed("removedin", true), removed("removedout", false));
    assert!(a.is_empty() && b.is_empty(), "TV after it was removed: {a:?}, {b:?}");
}

/// No Hub for an hour: every offer has expired, the service starts again, and it answers oddly on the way. Nothing
/// of that says TV was removed.
#[tokio::test(flavor = "multi_thread")]
async fn a_missing_offer_or_an_odd_list_ends_nothing() {
    let (desk, tv, mut sync, (port, key)) = lab("odd").await;
    let mut open = tv.dial(port, &key).await.expect("TV connects");
    let known = account("desk-a", &["tv"]);
    let none = serde_json::json!([]);
    for (what, answer, devices) in [
        ("offers expired", Answer::Joined("desk-a", none.clone()), known.clone()),
        ("no Hub", Answer::Offline("desk-a"), known.clone()),
        ("an empty list", Answer::Joined("desk-a", none.clone()), none.clone()),
        ("a list without this device", Answer::Joined("desk-a", none.clone()), serde_json::json!([account("x", &["laptop"])[1]])),
        ("no list", Answer::Joined("desk-a", none.clone()), serde_json::json!({})),
    ] {
        sync.world.lock().unwrap().devices = Some(devices);
        sync.becomes(answer).await;
        assert!(open.uses(&desk, KEY_A).await, "{what}: the session goes on");
    }
    sync.stop().await;
    sleep(500).await;
    sync.world.lock().unwrap().devices = Some(known);
    sync.start().await;
    sync.becomes(Answer::Joined("desk-a", serde_json::json!([tv.offer()]))).await;
    assert!(open.uses(&desk, KEY_A).await, "the service started again");
    assert_eq!(desk.knows(), ["tv"]);
    assert!(tv.dial(port, &key).await.is_some());
    assert!(sync.world.lock().unwrap().offers.iter().all(|o| o.2 == key), "the same key");
}

/// This device moves to another network: the same sign-in, every offer with new addresses.
#[tokio::test(flavor = "multi_thread")]
async fn another_network_ends_nothing() {
    let (desk, tv, sync, (port, key)) = lab("network").await;
    let mut open = tv.dial(port, &key).await.expect("TV connects");
    let mut moved = tv.offer();
    moved["addresses"] = serde_json::json!(["127.0.0.2"]);
    moved["same_network"] = serde_json::json!(false);
    sync.becomes(Answer::Joined("desk-a", serde_json::json!([moved]))).await;
    open.sock = UdpSocket::bind("127.0.0.1:0").await.unwrap();   // TV's address changes too
    assert!(open.uses(&desk, KEY_A).await);
    assert_eq!(desk.knows(), ["tv"]);
    assert!(tv.dial(port, &key).await.is_some());
}

/// peers.json, the list written by hand, is not the account's.
#[tokio::test(flavor = "multi_thread")]
async fn devices_listed_by_hand_stay() {
    let mut desk = Desk::new("hand").await;
    let tv = Device::new("tv").await;
    let hex = |b: &[u8]| b.iter().map(|x| format!("{x:02x}")).collect::<String>();
    let list = serde_json::json!({"me": {"device": "desk", "name": "Desk"},
        "peers": [{"device": "tv", "name": "TV", "addr": format!("127.0.0.1:{}", tv.port()), "pubkey": hex(&tv.public)}]});
    std::fs::write(desk.root.join("luma-glide/peers.json"), list.to_string()).unwrap();
    let mut sync = Sync { world: Arc::new(Mutex::new(World { answer: Answer::SignedOut, offers: vec![], asked: 0, devices: None, stuck: false })), bus: desk.bus.clone(), conn: None };
    sync.start().await;
    desk.up().await;
    sync.becomes(Answer::SignedOut).await;
    assert_eq!(desk.knows(), ["tv"]);
    let mut controlling = desk.controls("tv");
    until(5, "Desk controls TV", || (tv.controlled.load(Ordering::SeqCst) > 10).then_some(())).await;
    let _ = controlling.kill();
    let _ = controlling.wait();
    assert_eq!(sync.world.lock().unwrap().asked, 0);
}
