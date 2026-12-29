// SPDX-License-Identifier: Apache-2.0
//! Who can Hop into this device, and into whom, is the signed-in account's: Desk runs the luma-hop daemon beside a
//! stand-in luma-connect-syncd, luma-hop-auth and RDP host; TV is a device of account A that keeps what it was given
//! for Desk and the right password, whatever happens there. Unattended access needs no one at Desk, so what ends
//! TV's access is this.
#![allow(dead_code)]
use std::collections::HashMap;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tokio::io::{AsyncReadExt, AsyncWriteExt, BufReader};

#[path = "../src/account.rs"]
mod account;
#[path = "../src/keys.rs"]
mod keys;
#[path = "../src/peers.rs"]
mod peers;
#[path = "../src/proto.rs"]
mod proto;
#[path = "../src/tls.rs"]
mod tls;
use proto::{recv, send, Msg};

const SYNC: &str = "org.projectluma.ConnectSync1";
const SYNC_PATH: &str = "/org/projectluma/ConnectSync1";
const DESK: &str = "127.0.0.1:47130";
/// Hop's port is fixed: one Desk at a time.
static PORT: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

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
enum SyncError { #[zbus(error)] ZBus(zbus::Error), SignedOut(String), NotMember(String), Failed(String) }

/// What each method answers: JSON, or the error's name.
type Answer = Result<String, &'static str>;
#[derive(Clone)]
struct World { state: Answer, peers: Answer, devices: Answer, offers: Vec<Vec<u8>>, /* HopPeers and ListDevices take this long (ms): the Hub doesn't answer */ slow: u64 }

struct FakeSync(Arc<Mutex<World>>);
fn say(a: &Answer) -> Result<String, SyncError> {
    a.clone().map_err(|e| match e { "SignedOut" => SyncError::SignedOut(String::new()), "NotMember" => SyncError::NotMember(String::new()),
                                    e => SyncError::Failed(e.into()) })
}
#[zbus::interface(name = "org.projectluma.ConnectSync1")]
impl FakeSync {
    fn get_state(&self) -> Result<String, SyncError> { say(&self.0.lock().unwrap().state) }
    async fn hop_peers(&self) -> Result<String, SyncError> { let (a, ms) = { let w = self.0.lock().unwrap(); (w.peers.clone(), w.slow) }; sleep(ms).await; say(&a) }
    async fn list_devices(&self) -> Result<String, SyncError> { let (a, ms) = { let w = self.0.lock().unwrap(); (w.devices.clone(), w.slow) }; sleep(ms).await; say(&a) }
    fn publish_hop_offer(&self, _port: u32, key: Vec<u8>) -> Result<String, SyncError> {
        let mut w = self.0.lock().unwrap();
        say(&w.peers)?;
        w.offers.push(key);
        Ok("published".into())
    }
    fn withdraw_hop_offer(&self) {}
}
fn state(device: &str) -> Answer { Ok(serde_json::json!({"state": "up_to_date", "this_device": device, "attention": null}).to_string()) }
fn members(ids: &[&str]) -> Answer {
    Ok(serde_json::Value::from(ids.iter().enumerate().map(|(i, d)| serde_json::json!({"device": d, "name": d, "class": "computer",
        "state": "member", "this_device": i == 0})).collect::<Vec<_>>()).to_string())
}

// ---- Desk ----

struct Desk { dir: PathBuf, bus: String, dbus: std::process::Child, daemon: Option<std::process::Child>, world: Arc<Mutex<World>>,
              conn: Option<zbus::Connection>, auth: Arc<Mutex<Vec<String>>>, env: HashMap<String, String> }
impl Drop for Desk {
    fn drop(&mut self) {
        if let Some(d) = self.daemon.as_mut() { let _ = d.kill(); let _ = d.wait(); }
        let _ = self.dbus.kill(); let _ = self.dbus.wait();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

/// luma-hop-auth: "right" is the owner's password, nobody at Desk is asked. Returns the requests it saw.
fn fake_auth(path: PathBuf) -> Arc<Mutex<Vec<String>>> {
    let seen = Arc::new(Mutex::new(vec![]));
    let log = seen.clone();
    // SAFETY: plain libc socket calls on fds this thread owns.
    let fd = unsafe {
        let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        let mut addr: libc::sockaddr_un = std::mem::zeroed();
        addr.sun_family = libc::AF_UNIX as _;
        for (i, b) in path.to_str().unwrap().bytes().enumerate() { addr.sun_path[i] = b as _; }
        assert_eq!(libc::bind(fd, &addr as *const _ as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_un>() as _), 0);
        assert_eq!(libc::listen(fd, 8), 0);
        fd
    };
    std::thread::spawn(move || loop {
        let mut buf = [0u8; 4096];
        unsafe {
            let c = libc::accept(fd, std::ptr::null_mut(), std::ptr::null_mut());
            if c < 0 { return; }
            let n = libc::recv(c, buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0).max(0) as usize;
            let text = String::from_utf8_lossy(&buf[..n]).into_owned();
            let reply = match () {
                _ if text.starts_with("op=state") => "result=ok\ntarget=locked\n",
                _ if text.starts_with("op=verify") && text.ends_with("\n\nright") => "result=ok\naction=unlocked\npresence=unattended\napproval=none\n",
                // Checking and unlocking take a moment (PAM, then logind; a GDM sign-in takes longer).
                _ if text.starts_with("op=verify") && text.ends_with("\n\nright, slowly") => {
                    std::thread::sleep(Duration::from_secs(2));
                    log.lock().unwrap().push("unlocked".into());
                    "result=ok\naction=unlocked\npresence=unattended\napproval=none\n"
                }
                _ if text.starts_with("op=verify") => "result=wrong\n",
                _ => "result=ok\n",
            };
            log.lock().unwrap().push(text.lines().next().unwrap_or("").to_string());
            libc::send(c, reply.as_ptr() as *const libc::c_void, reply.len(), 0);
            libc::close(c);
        }
    });
    seen
}

impl Desk {
    /// Signed in to account A with TV and Pad in it, serving.
    async fn start(tv: &Device) -> Desk {
        static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let dir = std::env::temp_dir().join(format!("hop-sign-in-{}-{}", std::process::id(), N.fetch_add(1, std::sync::atomic::Ordering::SeqCst)));
        for d in ["bin", "run/luma-hop", "home"] { std::fs::create_dir_all(dir.join(d)).unwrap(); }
        std::fs::set_permissions(dir.join("run"), std::fs::Permissions::from_mode(0o700)).unwrap();
        let rdp = std::os::unix::net::UnixListener::bind(dir.join("grd.sock")).unwrap();
        std::thread::spawn(move || for c in rdp.incoming() {
            let Ok(mut c) = c else { return };
            std::thread::spawn(move || { let mut r = c.try_clone().unwrap(); let _ = std::io::copy(&mut r, &mut c); });
        });
        for (name, body) in [
            ("grdctl", "cat >/dev/null\n".to_string()),
            ("openssl", format!("case $1 in req) for a; do last=$a; done; touch \"$last\";; *) echo fp={};; esac\n", ["AB"; 32].join(":"))),
            ("systemctl", format!("case \"$*\" in *restart*) ln -sf {0}/grd.sock {0}/run/luma-hop/rdp.sock;; *stop*) [ -e {0}/slow-stop ] && sleep 3;; esac; exit 0\n", dir.display())),
            ("secret-tool", format!("case $1 in store) cat > {0}/stored;; *) cat {0}/stored;; esac\n", dir.display())),
            ("luma-hop-viewer", format!("read -r pw; echo \"${{1#/v:}}\" > {0}/viewer; exec cat >/dev/null\n", dir.display())),
        ] {
            let p = dir.join("bin").join(name);
            std::fs::write(&p, format!("#!/bin/sh\n{body}")).unwrap();
            std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        let mut dbus = std::process::Command::new("dbus-daemon").args(["--session", "--nofork", "--print-address", &format!("--address=unix:path={}/bus", dir.display())])
            .stdout(std::process::Stdio::piped()).spawn().expect("dbus-daemon");
        let mut line = String::new();
        std::io::BufRead::read_line(&mut std::io::BufReader::new(dbus.stdout.as_mut().unwrap()), &mut line).unwrap();
        let bus = line.trim().to_string();
        let world = Arc::new(Mutex::new(World { state: state("desk"), peers: Ok(tv.offer()), devices: members(&["desk", "tv", "pad"]), offers: vec![], slow: 0 }));
        let auth = fake_auth(dir.join("auth.sock"));
        let d = |s: &str| dir.join(s).display().to_string();
        let env = HashMap::from([("DBUS_SESSION_BUS_ADDRESS", bus.clone()), ("DBUS_SYSTEM_BUS_ADDRESS", bus.clone()), ("HOME", d("home")),
            ("XDG_CONFIG_HOME", d("home/config")), ("XDG_DATA_HOME", d("home/data")), ("XDG_RUNTIME_DIR", d("run")), ("LUMA_HOP_ALLOW", "1".into()),
            ("LUMA_HOP_AUTH_SOCKET", d("auth.sock")), ("PATH", format!("{}:{}", d("bin"), std::env::var("PATH").unwrap()))]
            .map(|(k, v)| (k.to_string(), v)));
        let mut desk = Desk { dir, bus, dbus, daemon: None, world, conn: None, auth, env };
        desk.sync_starts().await;
        desk.run().await;
        desk
    }
    async fn run(&mut self) {
        let bin = std::env::var("LUMA_HOP_BIN").unwrap_or(env!("CARGO_BIN_EXE_luma-hop").into());
        let before = self.world.lock().unwrap().offers.len();
        self.daemon = Some(std::process::Command::new(bin).arg("daemon").env_remove("WAYLAND_DISPLAY").envs(&self.env).spawn().unwrap());
        let world = self.world.clone();
        if world.lock().unwrap().peers.is_ok() { until(10, "Desk's offer", || (world.lock().unwrap().offers.len() > before).then_some(())).await; }
        until(10, "Desk listens", || std::net::TcpStream::connect(DESK).ok()).await;
    }
    async fn sync_starts(&mut self) {
        let c = zbus::connection::Builder::address(self.bus.as_str()).unwrap().serve_at(SYNC_PATH, FakeSync(self.world.clone())).unwrap();
        self.conn = Some(c.name(SYNC).unwrap().build().await.unwrap());
    }
    async fn says(&self, signal: &str) { self.conn.as_ref().unwrap().emit_signal(None::<&str>, SYNC_PATH, SYNC, signal, &()).await.unwrap(); }
    /// From now on the service answers this, and says so; then what systemd does with the daemon (luma-hop.service).
    async fn becomes(&mut self, signals: &[&str], change: impl FnOnce(&mut World)) {
        change(&mut self.world.lock().unwrap());
        for s in signals { self.says(s).await; }
        for _ in 0..30 {
            sleep(100).await;
            if let Some(status) = self.daemon.as_mut().unwrap().try_wait().unwrap() {
                assert_eq!(status.code(), Some(75));
                self.run().await;
                return;
            }
        }
    }
    fn key(&self) -> [u8; 32] { self.world.lock().unwrap().offers.last().unwrap().clone().try_into().unwrap() }
    async fn hop1<B: serde::Serialize + zbus::zvariant::DynamicType>(&self, method: &str, body: &B) -> zbus::Result<zbus::Message> {
        self.conn.as_ref().unwrap().call_method(Some("org.projectluma.Hop1"), "/org/projectluma/Hop1", Some("org.projectluma.Hop1"), method, body).await
    }
}

// ---- a device of account A ----

struct Device { id: &'static str, key: keys::DeviceKey, port: u16, listener: Option<std::net::TcpListener> }
type Link = BufReader<tokio_rustls::client::TlsStream<tokio::net::TcpStream>>;

impl Device {
    fn new(id: &'static str) -> Device {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        Device { id, key: keys::DeviceKey::generate(), port: l.local_addr().unwrap().port(), listener: Some(l) }
    }
    fn offer(&self) -> String {
        serde_json::json!([{"device": self.id, "name": self.id, "class": "tv", "addresses": ["127.0.0.1"], "port": self.port,
                            "key": b64(&self.key.public), "expires": 4_000_000_000u64, "same_network": true}]).to_string()
    }
    /// Hop into Desk with the right password, as far as RDP: what TV types and sees goes through this link.
    async fn hops_into(&self, desk: [u8; 32]) -> Result<Link, String> { self.hops_in(desk, "right", async {}).await }
    /// The same with this password, `held` between the handshake and the first message.
    async fn hops_in(&self, desk: [u8; 32], pw: &str, held: impl std::future::Future<Output = ()>) -> Result<Link, String> {
        let go = async {
            let e = |e: std::io::Error| e.to_string();
            let tcp = tokio::net::TcpStream::connect(DESK).await.map_err(e)?;
            let name = rustls::pki_types::ServerName::try_from("hop.invalid").unwrap();
            let mut io = BufReader::new(tokio_rustls::TlsConnector::from(tls::client(&self.key, desk)).connect(name, tcp).await.map_err(e)?);
            held.await;
            send(&mut io, &Msg::Hello { v: 1, name: self.id.into() }).await.map_err(e)?;
            let Msg::Auth { .. } = recv(&mut io).await.map_err(e)? else { return Err("no password request".into()) };
            send(&mut io, &Msg::Password { password: pw.into() }).await.map_err(e)?;
            match recv(&mut io).await.map_err(e)? { Msg::Ready { .. } => Ok(io), m => Err(format!("{m:?}")) }
        };
        tokio::time::timeout(Duration::from_secs(8), go).await.map_err(|_| "timeout".to_string())?
    }
}

/// Still carrying RDP, both ways.
async fn works<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(l: &mut S) -> bool {
    let go = async { l.write_all(b"type").await?; l.flush().await?; let mut b = [0u8; 4]; l.read_exact(&mut b).await?; Ok::<_, std::io::Error>(&b == b"type") };
    matches!(tokio::time::timeout(Duration::from_secs(2), go).await, Ok(Ok(true)))
}

/// Desk's sign-in ends or changes while TV is in: TV's session ends, TV can't come back, Desk's key is another.
async fn sign_in_ends(signals: &[&str], change: impl FnOnce(&mut World)) {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let mut desk = Desk::start(&tv).await;
    let old = desk.key();
    let mut link = tv.hops_into(old).await.expect("TV is the account's");
    assert!(works(&mut link).await);
    desk.becomes(signals, change).await;
    let open = works(&mut link).await;
    drop(link);
    sleep(300).await;
    let again = tv.hops_into(old).await.is_ok();
    assert!(!open && !again, "TV's open session goes on: {open}; TV can Hop in again: {again}");
    assert!(desk.auth.lock().unwrap().iter().any(|o| o == "op=end"), "locked again");
    // Back in the account: TV is let in at once, with Desk's new key.
    desk.becomes(&["StateChanged", "HopPeersChanged"], |w| { w.state = state("desk-2"); w.peers = Ok(tv.offer()); w.devices = members(&["desk-2", "tv"]) }).await;
    desk.daemon.as_mut().unwrap().kill().unwrap();
    let _ = desk.daemon.as_mut().unwrap().wait();
    desk.run().await;
    assert_ne!(desk.key(), old);
    let mut link = tv.hops_into(desk.key()).await.expect("TV is the account's again");
    assert!(works(&mut link).await);
}
const BOTH: &[&str] = &["StateChanged", "HopPeersChanged"];

#[tokio::test(flavor = "multi_thread")]
async fn signed_out() {
    sign_in_ends(BOTH, |w| { w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut") }).await;
}
#[tokio::test(flavor = "multi_thread")]
async fn another_account_not_joined() {
    sign_in_ends(BOTH, |w| { w.state = state("b1"); w.peers = Err("NotMember"); w.devices = Ok("[]".into()) }).await;
}
#[tokio::test(flavor = "multi_thread")]
async fn another_account_joined() {
    sign_in_ends(BOTH, |w| { w.state = state("b1"); w.peers = Ok("[]".into()); w.devices = members(&["b1"]) }).await;
}
/// luma-coeditd: counts who asks for the live channel. Each question starts the service where it isn't running.
struct FakeCoedit(Arc<std::sync::atomic::AtomicUsize>);
#[zbus::interface(name = "org.projectluma.Coedit1")]
impl FakeCoedit { fn join(&self, _doc: String) -> String { self.0.fetch_add(1, std::sync::atomic::Ordering::SeqCst); "{}".into() } }

/// Signed out, Hop doesn't ask for the live channel; it does as soon as somebody signs in.
#[tokio::test(flavor = "multi_thread")]
async fn no_live_channel_is_asked_for_while_signed_out() {
    let _one = PORT.lock().await;
    let mut desk = Desk::start(&Device::new("tv")).await;
    let asked = Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let conn = desk.conn.clone().unwrap();
    conn.object_server().at("/org/projectluma/Coedit1", FakeCoedit(asked.clone())).await.unwrap();
    conn.request_name("org.projectluma.Coedit1").await.unwrap();
    let asked = || asked.load(std::sync::atomic::Ordering::SeqCst);
    sleep(500).await; // the first daemon's own question
    let before = asked();
    desk.becomes(BOTH, |w| { w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut") }).await;
    sleep(3000).await;
    assert_eq!(asked(), before, "asked while signed out");
    desk.becomes(BOTH, |w| { w.state = state("desk-2"); w.peers = Ok("[]".into()); w.devices = members(&["desk-2"]) }).await;
    until(10, "the live channel is asked for after the sign-in", || (asked() > before).then_some(())).await;
}

/// The service still runs for a device that was removed and says only StateChanged.
#[tokio::test(flavor = "multi_thread")]
async fn this_device_removed() {
    sign_in_ends(&["StateChanged"], |w| {
        w.state = Ok(r#"{"state": "attention", "this_device": "desk", "attention": {"reason": "revoked"}}"#.into());
        w.peers = Ok("[]".into());
        w.devices = Ok("[]".into());
    }).await;
}

/// TV was lost and removed from the account elsewhere; its offer is still there, as it is for up to ten minutes.
#[tokio::test(flavor = "multi_thread")]
async fn other_device_removed() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let mut desk = Desk::start(&tv).await;
    let mut link = tv.hops_into(desk.key()).await.unwrap();
    desk.becomes(&["StateChanged"], |w| w.devices = members(&["desk", "tv"])).await;
    assert!(works(&mut link).await, "another device was removed");
    desk.world.lock().unwrap().devices = members(&["desk"]);
    let t = Instant::now();
    desk.says("StateChanged").await;
    let mut b = [0u8; 1];
    assert_eq!(tokio::time::timeout(Duration::from_secs(3), link.read(&mut b)).await.expect("TV's session goes on").unwrap_or(0), 0);
    eprintln!("ended {} ms after StateChanged", t.elapsed().as_millis());
    drop(link);
    sleep(300).await;
    assert!(tv.hops_into(desk.key()).await.is_err(), "TV can Hop in again");
    desk.says("HopPeersChanged").await;
    sleep(500).await;
    assert!(tv.hops_into(desk.key()).await.is_err(), "TV's old offer lets it in again");
    // Let in again by the account, with the same Hop key.
    desk.becomes(&["StateChanged", "HopPeersChanged"], |w| w.devices = members(&["desk", "tv"])).await;
    assert!(tv.hops_into(desk.key()).await.is_ok());
}

/// Nothing here says TV left the account: its session goes on, and it can come back.
#[tokio::test(flavor = "multi_thread")]
async fn passing_troubles_change_nothing() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let mut desk = Desk::start(&tv).await;
    let key = desk.key();
    let mut link = tv.hops_into(key).await.unwrap();
    let well = desk.world.lock().unwrap().clone();
    let failing: [(&str, World); 4] = [
        ("the same again", well.clone()),
        ("nobody can tell", World { state: Err("OSError"), peers: Err("OSError"), devices: Err("OSError"), ..well.clone() }),
        ("the Hub is away", World { peers: Err("Offline"), devices: Err("Offline"), ..well.clone() }),
        ("an empty list", World { devices: Ok("[]".into()), ..well.clone() }),
    ];
    for (what, answers) in failing {
        desk.becomes(BOTH, |w| *w = World { offers: w.offers.clone(), ..answers }).await;
        assert!(works(&mut link).await, "{what}: TV's session ended");
        drop(link);
        sleep(500).await;
        link = tv.hops_into(key).await.unwrap_or_else(|e| panic!("{what}: TV can't Hop in: {e}"));
    }
    // Offers expire while nobody can renew them: a session doesn't end with them.
    desk.becomes(BOTH, |w| { w.peers = Ok("[]".into()); w.devices = well.devices.clone() }).await;
    assert!(works(&mut link).await, "TV's offer expired: its session ended");
    // The service restarts.
    desk.conn.take().unwrap().close().await.unwrap();
    sleep(500).await;
    desk.sync_starts().await;
    desk.becomes(BOTH, |w| *w = World { offers: w.offers.clone(), ..well }).await;
    assert!(works(&mut link).await, "the service restarted: TV's session ended");
    assert_eq!(desk.key(), key);
}

/// TV's side of a Hop from Desk. (Without a keyring, as here, Desk makes a key for each Hop out.)
async fn tv_serves(tv: &Device, listener: std::net::TcpListener) {
    listener.set_nonblocking(true).unwrap();
    let (tcp, _) = tokio::net::TcpListener::from_std(listener).unwrap().accept().await.unwrap();
    let mut io = BufReader::new(tokio_rustls::TlsAcceptor::from(tls::server(&tv.key, Arc::new(|_| true))).accept(tcp).await.unwrap());
    let Msg::Hello { .. } = recv(&mut io).await.unwrap() else { panic!() };
    send(&mut io, &Msg::Auth { method: "password".into(), user: "u".into(), target: String::new() }).await.unwrap();
    let Msg::Password { .. } = recv(&mut io).await.unwrap() else { panic!() };
    send(&mut io, &Msg::Ready { rdp_user: "u".into(), rdp_password: "p".into(), cert_sha256: "ab".repeat(32) }).await.unwrap();
    let mut b = [0u8; 64];
    while let Ok(n) = io.read(&mut b).await { if n == 0 || io.write_all(&b[..n]).await.is_err() || io.flush().await.is_err() { return; } }
}

/// The other way round: Desk is in TV when Desk signs out, or TV is removed.
async fn out_of_tv(change: impl FnOnce(&mut World)) {
    let _one = PORT.lock().await;
    let mut tv = Device::new("tv");
    let listener = tv.listener.take().unwrap();
    let mut desk = Desk::start(&tv).await;
    let tv = Arc::new(tv);
    let serving = tokio::spawn({ let tv = tv.clone(); async move { tv_serves(&tv, listener).await } });
    let id: String = desk.hop1("Connect", &("tv",)).await.unwrap().body().deserialize().unwrap();
    let (mut sent, start) = (false, Instant::now());
    let sock = loop {
        assert!(start.elapsed() < Duration::from_secs(20), "the viewer didn't open");
        if !sent { sent = desk.hop1("Authenticate", &(id.as_str(), "right")).await.is_ok(); }
        if let Some(s) = std::fs::read_to_string(desk.dir.join("viewer")).ok().filter(|s| s.ends_with('\n')) { break s.trim().to_string(); }
        sleep(100).await;
    };
    let mut window = tokio::net::UnixStream::connect(sock).await.unwrap();
    assert!(works(&mut window).await);
    desk.becomes(&["StateChanged"], change).await;
    assert!(!works(&mut window).await, "Desk is still in TV");
    tokio::time::timeout(Duration::from_secs(3), serving).await.expect("TV's side goes on").unwrap();
}
#[tokio::test(flavor = "multi_thread")]
async fn into_the_other_device_signed_out() { out_of_tv(|w| { w.state = Err("SignedOut"); w.peers = Err("SignedOut") }).await; }
#[tokio::test(flavor = "multi_thread")]
async fn into_the_other_device_removed() { out_of_tv(|w| w.devices = members(&["desk"])).await; }

// ---- in the middle of starting ----

/// TV is removed while luma-hop-auth checks its password: the check still ends by unlocking Desk, with nobody there.
#[tokio::test(flavor = "multi_thread")]
async fn removed_while_its_password_is_checked() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let desk = Desk::start(&tv).await;
    let removal = async { sleep(1000).await; desk.world.lock().unwrap().devices = members(&["desk"]); desk.says("StateChanged").await; };
    let key = desk.key();
    let (link, ()) = tokio::join!(tv.hops_in(key, "right, slowly", async {}), removal);
    assert!(link.is_err(), "TV is in");
    sleep(3000).await;
    let seen = desk.auth.lock().unwrap().clone();
    let unlocked = seen.iter().position(|o| o == "unlocked").expect("the check ended");
    assert!(seen[unlocked..].iter().any(|o| o == "op=end"), "Desk stays unlocked, nobody is told: {seen:?}");
}

/// TV is through the handshake and says nothing; it goes on once it was removed.
#[tokio::test(flavor = "multi_thread")]
async fn removed_between_the_handshake_and_hello() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let desk = Desk::start(&tv).await;
    let held = async { desk.world.lock().unwrap().devices = members(&["desk"]); desk.says("StateChanged").await; sleep(1000).await };
    assert!(tv.hops_in(desk.key(), "right", held).await.is_err(), "TV is in");
    assert!(!desk.auth.lock().unwrap().iter().any(|o| o == "op=verify"), "its password was still checked");
}

/// The same over a sign-out: Desk is on its way out (the RDP host takes a moment to stop) when TV goes on.
#[tokio::test(flavor = "multi_thread")]
async fn signed_out_between_the_handshake_and_hello() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let desk = Desk::start(&tv).await;
    std::fs::write(desk.dir.join("slow-stop"), "").unwrap();
    let held = async {
        { let mut w = desk.world.lock().unwrap(); w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut"); }
        desk.says("StateChanged").await;
        sleep(1000).await
    };
    let link = tv.hops_in(desk.key(), "right", held).await;
    let checked = desk.auth.lock().unwrap().iter().any(|o| o == "op=verify");
    assert!(link.is_err() && !checked, "TV is in: {}; Desk was unlocked for it: {checked}", link.is_ok());
}

/// The Hub takes the connection and never answers (a captive portal): the sign-out isn't kept waiting for it.
#[tokio::test(flavor = "multi_thread")]
async fn signed_out_while_the_hub_does_not_answer() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let desk = Desk::start(&tv).await;
    let mut link = tv.hops_into(desk.key()).await.unwrap();
    desk.world.lock().unwrap().slow = 20_000;
    desk.says("HopPeersChanged").await;
    sleep(500).await;
    { let mut w = desk.world.lock().unwrap(); w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut"); }
    desk.says("StateChanged").await;
    let (t, mut b) = (Instant::now(), [0u8; 1]);
    let _ = tokio::time::timeout(Duration::from_secs(60), link.read(&mut b)).await.expect("TV's session goes on");
    assert!(t.elapsed() < Duration::from_secs(5), "TV's session went on for {} s after the sign-out", t.elapsed().as_secs());
}

/// TV is on the list again once the account has it again, also when only the list changed (StateChanged, no offer moved).
#[tokio::test(flavor = "multi_thread")]
async fn back_in_the_account_is_let_in_at_once() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let mut desk = Desk::start(&tv).await;
    desk.becomes(&["StateChanged"], |w| w.devices = members(&["desk", "pad"])).await;
    assert!(tv.hops_into(desk.key()).await.is_err());
    sleep(1000).await;
    desk.becomes(&["StateChanged"], |w| w.devices = members(&["desk", "tv", "pad"])).await;
    // Each refused knock also makes Desk read its list again, at most every 30 s: that one was spent above.
    if let Err(e) = tv.hops_into(desk.key()).await { panic!("TV is still refused: {e}"); }
}

// ---- this device's key ----

/// The login keyring: there, and locked or not.
struct Keyring(Arc<std::sync::atomic::AtomicBool>);
#[zbus::interface(name = "org.freedesktop.Secret.Service")]
impl Keyring { fn read_alias(&self, _name: &str) -> zbus::zvariant::OwnedObjectPath { zbus::zvariant::ObjectPath::try_from("/c").unwrap().into() } }
struct Login(Arc<std::sync::atomic::AtomicBool>);
#[zbus::interface(name = "org.freedesktop.Secret.Collection")]
impl Login { #[zbus(property)] fn locked(&self) -> bool { self.0.load(std::sync::atomic::Ordering::SeqCst) } }

/// The keyring can't be written while Desk signs out: the key in it is never used again all the same.
#[tokio::test(flavor = "multi_thread")]
async fn keyring_locked_at_the_sign_out() {
    let _one = PORT.lock().await;
    let tv = Device::new("tv");
    let mut desk = Desk::start(&tv).await;
    let locked = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let _keyring = zbus::connection::Builder::address(desk.bus.as_str()).unwrap()
        .serve_at("/org/freedesktop/secrets", Keyring(locked.clone())).unwrap().serve_at("/c", Login(locked.clone())).unwrap()
        .name("org.freedesktop.secrets").unwrap().build().await.unwrap();
    async fn again(desk: &mut Desk) -> [u8; 32] {
        desk.daemon.as_mut().unwrap().kill().unwrap();
        let _ = desk.daemon.as_mut().unwrap().wait();
        desk.run().await;
        desk.key()
    }
    let old = again(&mut desk).await;
    assert_eq!(again(&mut desk).await, old, "a restart keeps the stored key");
    locked.store(true, std::sync::atomic::Ordering::SeqCst);
    desk.becomes(&["StateChanged"], |w| { w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut") }).await;
    desk.becomes(BOTH, |w| { w.state = state("desk-2"); w.peers = Ok(tv.offer()); w.devices = members(&["desk-2", "tv"]) }).await;
    assert_ne!(again(&mut desk).await, old, "the keyring is still locked");
    locked.store(false, std::sync::atomic::Ordering::SeqCst);
    let new = again(&mut desk).await;
    assert_ne!(new, old, "the old key is back once the keyring opens");
    assert_eq!(again(&mut desk).await, new, "the new one is kept");
}

// ---- `luma-hop view` on a terminal ----

async fn view_ends(change: impl FnOnce(&mut World)) {
    let _one = PORT.lock().await;
    let mut tv = Device::new("tv");
    let listener = tv.listener.take().unwrap();
    let mut desk = Desk::start(&tv).await;
    let tv = Arc::new(tv);
    let serving = tokio::spawn({ let tv = tv.clone(); async move { tv_serves(&tv, listener).await } });
    let bin = std::env::var("LUMA_HOP_BIN").unwrap_or(env!("CARGO_BIN_EXE_luma-hop").into());
    let mut view = tokio::process::Command::new(bin).args(["view", "tv", "--no-client", "--password-stdin"]).env_remove("WAYLAND_DISPLAY").envs(&desk.env)
        .stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).kill_on_drop(true).spawn().unwrap();
    view.stdin.as_mut().unwrap().write_all(b"right\n").await.unwrap();
    let mut sock = String::new();
    tokio::io::AsyncBufReadExt::read_line(&mut BufReader::new(view.stdout.as_mut().unwrap()), &mut sock).await.unwrap();
    let mut window = tokio::net::UnixStream::connect(sock.trim()).await.unwrap();
    assert!(works(&mut window).await);
    desk.becomes(&["StateChanged"], |w| w.devices = members(&["desk", "tv"])).await;
    assert!(works(&mut window).await, "Pad was removed, not TV");
    desk.becomes(&["StateChanged"], change).await;
    assert!(!works(&mut window).await, "Desk is still in TV");
    tokio::time::timeout(Duration::from_secs(3), serving).await.expect("TV's side goes on").unwrap();
    assert!(!tokio::time::timeout(Duration::from_secs(3), view.wait()).await.expect("luma-hop view goes on").unwrap().success());
}
#[tokio::test(flavor = "multi_thread")]
async fn view_on_a_terminal_signed_out() { view_ends(|w| { w.state = Err("SignedOut"); w.peers = Err("SignedOut"); w.devices = Err("SignedOut") }).await; }
#[tokio::test(flavor = "multi_thread")]
async fn view_on_a_terminal_removed() { view_ends(|w| w.devices = members(&["desk"])).await; }
