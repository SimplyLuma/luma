// SPDX-License-Identifier: Apache-2.0
//! luma-glide: keyboard and mouse across a person's own Luma devices (ADR-063).
//!
//!   luma-glide daemon                      the session service (org.projectluma.Glide1)
//!   luma-glide peers | status | stats      ask the running service (peers: device, name, class, same-network|other-network)
//!   luma-glide start DEVICE EDGE           arm EDGE (left|right|top|bottom) to lead to DEVICE
//!   luma-glide stop                        end every session
//!   luma-glide bench DEVICE [SECS] [HZ]    synthetic motion to DEVICE, then the latency report
//!   luma-glide pubkey                      this device's Glide key (development peers.json)
mod account;
mod daemon;
mod edges;
mod mutter;
mod netwatch;
mod options;
mod peers;
mod power;
mod stats;
mod wifihold;
mod wire;

use std::os::fd::AsRawFd;
use std::sync::{Arc, Mutex};

use daemon::{Command, Daemon, Event, Status};
use tokio::sync::{mpsc, oneshot};
use zbus::object_server::SignalEmitter;

const BUS_NAME: &str = "org.projectluma.Glide1";
const PATH: &str = "/org/projectluma/Glide1";
const DEFAULT_PORT: u16 = 47120;

struct Service {
    tx: mpsc::Sender<Command>,
    status: Arc<Mutex<Status>>,
    dir: peers::Directory,
}

fn failed(e: impl ToString) -> zbus::fdo::Error { zbus::fdo::Error::Failed(e.to_string()) }

#[zbus::interface(name = "org.projectluma.Glide1")]
impl Service {
    /// Arm `edge` so the pointer crosses to `device`; returns once the link and capture are ready.
    async fn start(&self, device: String, edge: String) -> zbus::fdo::Result<()> {
        if !options::get().use_others { return Err(failed("Using your keyboard and mouse on other devices is turned off")); }
        let edge = wire::edge_from(&edge).ok_or_else(|| failed("edge is left, right, top or bottom"))?;
        let (reply, rx) = oneshot::channel();
        self.tx.send(Command::Start { device, edge, reply }).await.map_err(failed)?;
        rx.await.map_err(failed)?.map_err(failed)
    }
    async fn stop(&self) -> zbus::fdo::Result<()> {
        let (reply, rx) = oneshot::channel();
        self.tx.send(Command::Stop { reply }).await.map_err(failed)?;
        rx.await.map_err(failed)
    }
    /// JSON: {"state": idle|armed|away|controlled, "device", "name", "edge"}
    async fn status(&self) -> String { serde_json::to_string(&*self.status.lock().unwrap()).unwrap_or_default() }
    /// (device, name, class) of every device Glide can reach now.
    async fn peers(&self) -> Vec<(String, String, String)> {
        self.dir.list().into_iter().map(|p| (p.device, p.name, p.class)).collect()
    }
    /// (device, name, class, same_network) of every device with a current offer; same_network: it has an address in
    /// one of this device's subnets (on this LAN, so reachable). PeersChanged says when to ask again.
    async fn list_peers(&self) -> Vec<(String, String, String, bool)> {
        self.dir.list().into_iter().map(|p| (p.device, p.name, p.class, p.same_network)).collect()
    }
    #[zbus(signal)]
    async fn peers_changed(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;
    async fn stats(&self) -> zbus::fdo::Result<String> {
        let (reply, rx) = oneshot::channel();
        self.tx.send(Command::Stats { reply }).await.map_err(failed)?;
        rx.await.map_err(failed)
    }
    /// JSON {"use_others": bool, "allow_control": bool}: the two Settings switches.
    async fn get_options(&self) -> String { serde_json::to_string(&options::get()).unwrap_or_default() }
    async fn set_options(&self, use_others: bool, allow_control: bool) -> zbus::fdo::Result<()> {
        options::set(options::Options { use_others, allow_control });
        if !use_others { let _ = self.stop().await; }
        self.dir.wake();
        Ok(())
    }
    async fn bench(&self, device: String, seconds: u32, rate: u32) -> zbus::fdo::Result<String> {
        let (reply, rx) = oneshot::channel();
        self.tx.send(Command::Bench { device, seconds, rate, reply }).await.map_err(failed)?;
        rx.await.map_err(failed)?.map_err(failed)
    }
    /// "in": the pointer arrived on this device at (x, y); "home": it came back here; "out": it left here.
    /// For the Shell's halo.
    #[zbus(signal)]
    async fn crossed(emitter: &SignalEmitter<'_>, kind: &str, x: f64, y: f64) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn state_changed(emitter: &SignalEmitter<'_>, state: &str, device: &str, name: &str, edge: &str) -> zbus::Result<()>;
}

fn state_dir() -> std::path::PathBuf {
    std::env::var_os("XDG_STATE_HOME").map(std::path::PathBuf::from)
        .unwrap_or_else(|| std::path::PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".local/state"))
        .join("luma-glide")
}

/// The device's Glide key. Kept in a 0600 file for development peer lists; with Connect a fresh key is
/// made at every start and only its public half leaves the process (in the sealed offer).
fn load_key(persist: bool) -> (Vec<u8>, Vec<u8>) {
    let builder = snow::Builder::new(wire::NOISE.parse().unwrap());
    let path = state_dir().join("key");
    if persist {
        if let Some(k) = std::fs::read_to_string(&path).ok().and_then(|s| peers::unhex(s.trim())).filter(|k| k.len() == 64) {
            return (k[..32].to_vec(), k[32..].to_vec());
        }
    }
    let kp = builder.generate_keypair().expect("keypair");
    if persist {
        use std::io::Write;
        use std::os::unix::fs::OpenOptionsExt;
        let _ = std::fs::create_dir_all(state_dir());
        if let Ok(mut f) = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&path) {
            let _ = writeln!(f, "{}{}", peers::hex(&kp.private), peers::hex(&kp.public));
        }
    }
    (kp.private, kp.public)
}

#[zbus::proxy(interface = "org.projectluma.ConnectSync1", default_service = "org.projectluma.ConnectSync1",
             default_path = "/org/projectluma/ConnectSync1")]
trait ConnectSync {
    fn publish_glide_offer(&self, port: u32, key: &[u8]) -> zbus::Result<String>;
    fn withdraw_glide_offer(&self) -> zbus::Result<()>;
    fn glide_peers(&self) -> zbus::Result<String>;
    fn get_state(&self) -> zbus::Result<String>;
    fn list_devices(&self) -> zbus::Result<String>;
    #[zbus(signal)]
    fn glide_peers_changed(&self) -> zbus::Result<()>;
    #[zbus(signal)]
    fn state_changed(&self) -> zbus::Result<()>;
}

/// The sign-in in a GetState reply: this device's id in the account, "" when signed out or removed from the account
/// ("revoked"; the service may still run for it). An error when the reply doesn't say (not running, offline, busy).
fn sign_in(reply: zbus::Result<String>) -> zbus::Result<String> {
    #[derive(serde::Deserialize)]
    struct State { this_device: String, attention: Option<Attention> }
    #[derive(serde::Deserialize)]
    struct Attention { reason: String }
    let json = match reply {
        Err(zbus::Error::MethodError(name, _, _)) if name.as_str() == "org.projectluma.ConnectSync1.Error.SignedOut" => return Ok(String::new()),
        reply => reply?,
    };
    match serde_json::from_str::<State>(&json) {
        Ok(s) if s.attention.as_ref().is_some_and(|a| a.reason == "revoked") => Ok(String::new()),
        Ok(s) if !s.this_device.is_empty() => Ok(s.this_device),
        _ => Err(zbus::Error::Failure("GetState names no device".into())),
    }
}

async fn set_peers(bus: &zbus::Connection, dir: &peers::Directory, list: Vec<peers::Peer>) {
    if list == dir.list() { return; }
    daemon::log(&format!("devices: {}", list.iter().map(|p| {
        let ips: Vec<String> = p.addrs.iter().map(|a| a.ip().to_string()).collect();
        format!("{} [{}]{}", p.name, ips.join(" "), if p.same_network { "" } else { " (other network)" })
    }).collect::<Vec<_>>().join(", ")));
    dir.set(list);
    if let Ok(iface) = bus.object_server().interface::<_, Service>(PATH).await {
        let _ = Service::peers_changed(iface.signal_emitter()).await;
    }
}

/// After an address change, wait this long for the burst to settle (DHCP, IPv6 DAD and temporary addresses).
const ADDRESS_SETTLE: std::time::Duration = std::time::Duration::from_secs(2);

enum Wake { Renew, Read, State, Addresses, Settled, WatchFailed, Again(bool, bool) }

/// Connect Sync's answer, or None when StateChanged comes before it: a call can wait a minute for the Hub, the end of a
/// sign-in or a removal can't wait for the call.
async fn unless_changed<T>(state: &mut Option<StateChangedStream>, call: impl std::future::Future<Output = T>) -> Option<T> {
    use futures_util::StreamExt;
    tokio::select! {
        biased;
        Some(_) = async { match state.as_mut() { Some(s) => s.next().await, None => std::future::pending().await } } => None,
        answer = call => Some(answer),
    }
}

/// Keep this device's offer in Connect Sync's glide zone and the list of devices it may reach. The offer is renewed
/// every five minutes and offered again ADDRESS_SETTLE after this device's addresses change, so the other devices
/// dial where it is now (Connect Sync writes it only when it says something new).
///
/// The list, the sessions and this device's key are one Connect sign-in's (GetState's this_device). When that ends or
/// is another, the list is emptied, every session ends and a new key is made: the last account's devices have the old one.
/// A device that ListDevices no longer names was removed: its session ends and it leaves the list.
async fn connect_task(bus: zbus::Connection, dir: peers::Directory, port: u16, mut public: Vec<u8>, mut wake: mpsc::Receiver<()>,
                      daemon: mpsc::Sender<Command>) {
    use futures_util::StreamExt;
    let proxy = loop {
        match ConnectSyncProxy::new(&bus).await { Ok(p) => break p, Err(_) => tokio::time::sleep(std::time::Duration::from_secs(10)).await }
    };
    let mut changed = proxy.receive_glide_peers_changed().await.ok();
    let mut state = proxy.receive_state_changed().await.ok();
    let mut signed_in: Option<String> = None;
    let mut seen = account::Seen::default();
    let mut watch = match netwatch::AddrWatch::new() {
        Ok(w) => Some(w),
        Err(e) => { daemon::log(&format!("cannot watch addresses ({e}): offering every five minutes only")); None }
    };
    let mut settle: Option<tokio::time::Instant> = None;
    let mut renew = tokio::time::interval(std::time::Duration::from_secs(300));
    let mut reread = tokio::time::interval(std::time::Duration::from_secs(60));
    let mut offered = String::new();
    let mut again = None;
    loop {
        let w = if let Some((publish, read)) = again.take() { Wake::Again(publish, read) } else { tokio::select! {
            _ = renew.tick() => Wake::Renew,
            _ = reread.tick() => Wake::Read,
            Some(_) = wake.recv() => {
                if !options::get().allow_control { let p = proxy.clone(); tokio::spawn(async move { p.withdraw_glide_offer().await }); }
                Wake::Read
            }
            Some(_) = async { match changed.as_mut() { Some(c) => c.next().await, None => std::future::pending().await } } => Wake::Read,
            Some(_) = async { match state.as_mut() { Some(s) => s.next().await, None => std::future::pending().await } } => Wake::State,
            r = async { match watch.as_ref() { Some(w) => w.changed().await, None => std::future::pending().await } } =>
                if r.is_ok() { Wake::Addresses } else { Wake::WatchFailed },
            _ = async { match settle { Some(t) => tokio::time::sleep_until(t).await, None => std::future::pending().await } } => Wake::Settled,
        } };
        let (mut publish, mut read) = match w {
            Wake::Renew => (true, false),
            Wake::Read => (false, true),
            Wake::State => (false, false),
            Wake::Addresses => {
                if settle.is_none() { daemon::debug("addresses changing"); }
                settle = Some(tokio::time::Instant::now() + ADDRESS_SETTLE);
                (false, false)
            }
            Wake::WatchFailed => { daemon::log("address watch failed: offering every five minutes only"); watch = None; (false, false) }
            // My subnets changed too: read again for the same-network flags.
            Wake::Settled => { settle = None; (true, true) }
            Wake::Again(publish, read) => (publish, read),
        };
        if !publish && !read && !matches!(w, Wake::State | Wake::Again(..)) { continue; }
        let now = match sign_in(proxy.get_state().await) {
            Ok(now) => now,
            Err(e) => { daemon::debug(&format!("GetState: {e}")); continue; }
        };
        if signed_in.as_ref() != Some(&now) {
            if signed_in.is_some() {
                daemon::log(if now.is_empty() { "signed out of Luma Connect" } else { "another Luma Connect sign-in" });
                set_peers(&bus, &dir, vec![]).await;   // before the sessions end: none of them comes back
                let (key, new) = load_key(false);
                let (reply, done) = oneshot::channel();
                if daemon.send(Command::NewKey { key, reply }).await.is_err() || done.await.is_err() { return; }
                public = new;
            }
            (publish, read) = (true, true);
            signed_in = Some(now);
            seen = Default::default();
        }
        if signed_in.as_deref() == Some("") { continue; }
        let Some(listed) = unless_changed(&mut state, proxy.list_devices()).await else { again = Some((publish, read)); continue };
        if let Some(members) = account::devices(listed) {
            let devices = seen.gone(&members);
            if !devices.is_empty() {
                // The list first: then no handshake brings back a session that ends here.
                set_peers(&bus, &dir, dir.list().into_iter().filter(|p| !devices.contains(&p.device)).collect()).await;
                if daemon.send(Command::Removed { devices }).await.is_err() { return; }
            }
        }
        if publish {
            let t = std::time::Instant::now();
            let Some(r) = unless_changed(&mut state, async {
                if options::get().allow_control { proxy.publish_glide_offer(port as u32, &public).await }
                else { proxy.withdraw_glide_offer().await.map(|_| "withdrawn".to_string()) }
            }).await else { again = Some((true, read)); continue };
            let raw = match r { Ok(s) => s, Err(e) => e.to_string() };
            if matches!(w, Wake::Settled) { daemon::log(&format!("addresses changed: offer {raw} ({} ms)", t.elapsed().as_millis())); }
            let now = if raw == "unchanged" { offered.clone() } else { raw };
            if now != offered { daemon::log(&format!("offer: {now}")); offered = now; }
        }
        if read {
            let Some(peers) = unless_changed(&mut state, proxy.glide_peers()).await else { again = Some((false, true)); continue };
            match peers {
                Ok(json) => set_peers(&bus, &dir, peers::from_connect(&json)).await,
                Err(e) => daemon::debug(&format!("GlidePeers: {e}")),
            }
        }
    }
}

async fn run_daemon() -> Result<(), Box<dyn std::error::Error>> {
    let mut dir = peers::Directory::load();
    let (wake_tx, wake_rx) = mpsc::channel(4);
    let connect = !dir.from_file();
    if connect {
        dir.set_waker(wake_tx);
        let host = std::fs::read_to_string("/etc/hostname").unwrap_or_default().trim().to_string();
        dir.me = peers::Me { device: host.clone(), name: host };
    }
    let (key, public) = load_key(dir.from_file() || std::env::var_os("LUMA_GLIDE_PERSIST_KEY").is_some());
    let port: u16 = std::env::var("LUMA_GLIDE_PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(DEFAULT_PORT);
    let std_sock = std::net::UdpSocket::bind(("0.0.0.0", port)).or_else(|_| std::net::UdpSocket::bind(("0.0.0.0", 0)))?;
    std_sock.set_nonblocking(true)?;
    // DSCP EF: Linux maps it to WMM voice, Wi-Fi's lowest-latency queue.
    let tos: libc::c_int = 0xb8;
    unsafe { libc::setsockopt(std_sock.as_raw_fd(), libc::IPPROTO_IP, libc::IP_TOS, &tos as *const _ as *const libc::c_void, 4) };
    let sock = tokio::net::UdpSocket::from_std(std_sock)?;
    daemon::log(&format!("listening on udp {} as {} (key {})", sock.local_addr()?, dir.me.name, &peers::hex(&public)[..16]));

    let (tx, rx) = mpsc::channel(16);
    let status = Arc::new(Mutex::new(Status { state: "idle".into(), ..Default::default() }));
    let (status_tx, mut status_rx) = mpsc::unbounded_channel::<Event>();
    let service = Service { tx: tx.clone(), status: status.clone(), dir: dir.clone() };
    let bus = zbus::connection::Builder::session()?.name(BUS_NAME)?.serve_at(PATH, service)?.build().await?;
    let emit_bus = bus.clone();
    tokio::spawn(async move {
        while let Some(ev) = status_rx.recv().await {
            let Ok(iface) = emit_bus.object_server().interface::<_, Service>(PATH).await else { continue };
            let _ = match ev {
                Event::State(s) => Service::state_changed(iface.signal_emitter(), &s.state, &s.device, &s.name, &s.edge).await,
                Event::Crossed(kind, x, y) => Service::crossed(iface.signal_emitter(), kind, x, y).await,
            };
        }
    });
    let port = sock.local_addr()?.port();
    if connect { tokio::spawn(connect_task(bus.clone(), dir.clone(), port, public.clone(), wake_rx, tx)); }
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let wd_bus = bus.clone();
    tokio::select! {
        _ = Daemon::new(bus, sock, key, dir, status, status_tx).run(rx) => {}
        _ = term.recv() => {
            // Leaving: withdraw the offer so no device lists this one (sessions end with the process).
            if connect {
                if let Ok(p) = ConnectSyncProxy::new(&wd_bus).await {
                    let _ = tokio::time::timeout(std::time::Duration::from_secs(2), p.withdraw_glide_offer()).await;
                }
            }
        }
    }
    Ok(())
}

#[zbus::proxy(interface = "org.projectluma.Glide1", default_service = "org.projectluma.Glide1", default_path = "/org/projectluma/Glide1")]
trait Glide {
    fn start(&self, device: &str, edge: &str) -> zbus::Result<()>;
    fn stop(&self) -> zbus::Result<()>;
    fn status(&self) -> zbus::Result<String>;
    fn list_peers(&self) -> zbus::Result<Vec<(String, String, String, bool)>>;
    fn stats(&self) -> zbus::Result<String>;
    fn bench(&self, device: &str, seconds: u32, rate: u32) -> zbus::Result<String>;
}

async fn client(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let bus = zbus::Connection::session().await?;
    let g = GlideProxy::new(&bus).await?;
    match args.first().map(String::as_str) {
        Some("start") if args.len() == 3 => g.start(&args[1], &args[2]).await?,
        Some("stop") => g.stop().await?,
        Some("status") => println!("{}", g.status().await?),
        Some("stats") => print!("{}", g.stats().await?),
        Some("peers") => for (d, n, c, lan) in g.list_peers().await? {
            println!("{d}\t{n}\t{c}\t{}", if lan { "same-network" } else { "other-network" })
        },
        Some("bench") if args.len() >= 2 => {
            let secs = args.get(2).and_then(|s| s.parse().ok()).unwrap_or(10);
            let hz = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(500);
            print!("{}", g.bench(&args[1], secs, hz).await?)
        }
        _ => { eprintln!("usage: luma-glide daemon | peers | status | stats | start DEVICE EDGE | stop | bench DEVICE [SECS] [HZ] | pubkey"); std::process::exit(2) }
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("pubkey") {
        let (_, public) = load_key(true);
        println!("{}", peers::hex(&public));
        return;
    }
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("runtime");
    let res = if args.first().map(String::as_str) == Some("daemon") { rt.block_on(run_daemon()) } else { rt.block_on(client(&args)) };
    if let Err(e) = res { eprintln!("luma-glide: {e}"); std::process::exit(1); }
}

#[cfg(test)]
mod tests {
    #[test]
    fn sign_in_from_get_state() {
        let ok = |json: &str| super::sign_in(Ok(json.into()));
        assert_eq!(ok(r#"{"state": "off", "this_device": "d1", "attention": null}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "quota", "used": 1}}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "revoked"}}"#).unwrap(), "");
        assert!(ok(r#"{"this_device": ""}"#).is_err());
        assert!(ok("not json").is_err());
        assert!(super::sign_in(Err(zbus::Error::Failure("busy".into()))).is_err());
    }
}
