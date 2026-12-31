// SPDX-License-Identifier: Apache-2.0
//! luma-borrowd: shows a window of one of a person's computers on another (docs/borrow). It is both ends: the
//! host for windows that go out, the viewer for windows that come in.
mod account;
mod auth;
mod bus;
mod grants;
mod host;
mod idle;
mod keymap;
mod line;
mod offering;
mod serve;
mod shell;
mod view;

use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use luma_borrow_proto as wire;
use luma_borrow_proto::{Problem, ScreenLock, SessionId, State};
use luma_hop_net::{Config, Node, PeerKey};
use tokio::sync::{mpsc, watch};

use grants::{boottime, Grants};

/// Started with the group Mutter asks for: nothing the environment says is believed then.
fn secure() -> bool { unsafe { libc::getauxval(libc::AT_SECURE) != 0 } }

/// A development setting. Never read in the installed, setgid program.
pub fn dev(name: &str) -> Option<String> { if secure() { None } else { std::env::var(name).ok() } }

struct Paths { runtime: PathBuf, state: PathBuf, config: PathBuf }

fn paths() -> Paths {
    let env = |n: &str| dev(n).filter(|v| !v.is_empty()).map(PathBuf::from);
    // SAFETY: called once, before any thread; the strings are copied.
    let home = env("HOME").unwrap_or_else(|| unsafe {
        let p = libc::getpwuid(libc::getuid());
        assert!(!p.is_null(), "no such user");
        std::ffi::CStr::from_ptr((*p).pw_dir).to_string_lossy().into_owned().into()
    });
    Paths { runtime: env("XDG_RUNTIME_DIR").unwrap_or_else(|| format!("/run/user/{}", unsafe { libc::getuid() }).into()),
            state: env("XDG_STATE_HOME").unwrap_or_else(|| home.join(".local/state")).join("luma-borrow"),
            config: env("XDG_CONFIG_HOME").unwrap_or_else(|| home.join(".config")).join("luma-borrow") }
}

type Stream = std::io::Result<std::os::unix::net::UnixStream>;

/// Prairie's own socket in a session of luma-hold, where wayland-0, which every app has, is luma-hold's: Mutter believes the
/// group of a peer only, so luma-borrowd is not an app like the others there. A drop-in of luma-hold names this one.
const OWN: &str = "wayland-prairie";
const SHELL: &str = "/usr/bin/gnome-shell";

/// Whether it is this person's Shell that answers there. Against mistakes: what may be lent is Mutter's to decide.
fn is_shell(s: &std::os::unix::net::UnixStream, shell: &str) -> bool {
    use std::os::{fd::AsRawFd, unix::fs::MetadataExt};
    let mut c = libc::ucred { pid: 0, uid: u32::MAX, gid: 0 };
    let mut l = std::mem::size_of_val(&c) as libc::socklen_t;
    // SAFETY: a plain call with a buffer of the size it is told.
    if unsafe { libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, (&raw mut c).cast(), &mut l) } != 0 || c.uid != unsafe { libc::getuid() } { return false; }
    let file = |p: &str| std::fs::metadata(p).map(|m| (m.dev(), m.ino()));
    match file(&format!("/proc/{}/exe", c.pid)) {
        Ok(f) => file(shell).is_ok_and(|s| s == f),
        Err(e) => unseen(&e, c.pid).inspect(|w| eprintln!("luma-borrowd: {w}")).is_some(),
    }
}
/// One with rights of its own can't be looked at: it counts as the Shell, and the journal says that this is all that is known.
fn unseen(e: &std::io::Error, pid: i32) -> Option<String> {
    (e.kind() == std::io::ErrorKind::PermissionDenied).then(|| format!("which program answers at {OWN} can't be read (process {pid}: {e}): taken for the Shell"))
}

/// Mutter, Connect Sync (through the bus) and luma-hop-auth know this program by the group it connects with: connect
/// to all of them, then give the group up for good, before anything is read from anybody.
fn doors(p: &Paths) -> (Stream, Stream, bool) {
    use std::os::unix::net::UnixStream;
    let address = dev("DBUS_SESSION_BUS_ADDRESS").and_then(|a| Some(PathBuf::from(a.strip_prefix("unix:path=")?.split(',').next()?)));
    let bus = UnixStream::connect(address.unwrap_or_else(|| p.runtime.join("bus")));
    if let Err(e) = auth::open_door() { eprintln!("luma-borrowd: {e}; no password can be checked"); }
    let name = std::env::var("WAYLAND_DISPLAY").unwrap_or_else(|_| "wayland-0".into());
    let ok = name.strip_prefix("wayland-").is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_alphanumeric()));
    let held = name == OWN;
    let wayland = if ok { UnixStream::connect(p.runtime.join(name)) } else { Err(std::io::ErrorKind::InvalidInput.into()) };
    // SAFETY: plain calls, before any thread.
    unsafe {
        let g = libc::getgid();
        if libc::setresgid(g, g, g) != 0 || libc::getegid() != g { eprintln!("luma-borrowd: can't give up its group"); std::process::exit(1); }
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0);
    }
    let wayland = wayland.and_then(|s| if !held || is_shell(&s, SHELL) { Ok(s) } else { Err(std::io::Error::other("it isn't the Shell that answers")) });
    (wayland, bus, held)
}

/// Exit status 69, which luma-borrowd.service knows.
const NO_COMPOSITOR: &str = "no compositor";

fn main() {
    let paths = paths();
    let (stream, bus, held) = doors(&paths);
    // luma-borrow-view is an app like every other.
    if held { std::env::set_var("WAYLAND_DISPLAY", "wayland-0"); }
    if secure() {
        // For the libraries and for luma-borrow-view.
        std::env::set_var("XDG_RUNTIME_DIR", &paths.runtime);
        std::env::set_var("DBUS_SESSION_BUS_ADDRESS", format!("unix:path={}/bus", paths.runtime.display()));
        for v in ["RUST_LOG", "DBUS_SYSTEM_BUS_ADDRESS"] { std::env::remove_var(v); }
    }
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info,zbus=warn,quinn=warn,tracing=warn")).format_timestamp(None).init();
    let r = tokio::runtime::Builder::new_multi_thread().worker_threads(3).enable_all().build().unwrap().block_on(run(paths, stream, bus, held));
    if let Err(e) = r { log::error!("{e}"); std::process::exit(if e.starts_with(NO_COMPOSITOR) { 69 } else { 1 }); }
}

struct Main {
    grants: Arc<Grants>,
    around: Arc<view::Around>,
    /// Where each one was last. One that took its offer back is not in it; one whose offer ran out is: without the Hub it
    /// still answers there.
    offers: HashMap<String, account::Offer>,
    /// Whose offer is good now.
    there: HashSet<String>,
    /// The account has said who that is.
    heard: bool,
    /// Name and class of each of the account's devices, also of one that isn't there.
    members: HashMap<String, (String, String)>,
    remotes: HashMap<String, (watch::Sender<view::Where>, mpsc::Sender<view::Do>)>,
    borrowed: BTreeMap<String, Vec<view::Info>>,
    lent: watch::Receiver<Vec<host::Info>>,
    /// Which device a request went to.
    requests: VecDeque<(u32, String)>,
    host: mpsc::Sender<host::ToHost>,
    mutter: bool,
    /// "Allow my devices to borrow": off, this computer lends nothing. Borrowing works.
    allowed: bool,
    /// This file is there when it is off.
    off: PathBuf,
    /// ShowOn: which request a window went out by.
    sent: VecDeque<(u32, String, u64)>,
}

async fn run(paths: Paths, stream: Stream, bus: Stream, held: bool) -> Result<(), String> {
    let bus = bus.and_then(|b| { b.set_nonblocking(true)?; tokio::net::UnixStream::from_std(b) }).map_err(|e| format!("the session bus: {e}"))?;
    let session = zbus::connection::Builder::unix_stream(bus).build().await.map_err(|e| format!("the session bus: {e}"))?;
    let system = zbus::Connection::system().await.ok();
    let grants = Arc::new(Grants::open(paths.state.join("grants.json")));
    let off = paths.config.join("off");

    let (table, lent) = watch::channel(vec![]);
    let compositor = match stream { Ok(s) => host::Mutter::new(s, table)?, 
        // Not there yet: only a new start has the group to try again, and systemd makes one.
        Err(e) => return Err(format!("{NO_COMPOSITOR}: {e}")) };
    let (to_host, host_rx) = mpsc::channel(1024);
    let has_mutter = compositor.is_some();
    // The group is given up: it could never ask again. Prairie starts it when it is there again.
    if held && !has_mutter { return Err(format!("{NO_COMPOSITOR}: it doesn't lend windows")); }
    if !has_mutter { log::warn!("this compositor doesn't lend windows; borrowing works"); }
    let mut gone = tokio::spawn(async move { match compositor { Some(m) => m.run(host_rx).await, None => { let mut rx = host_rx; while rx.recv().await.is_some() {} String::new() } } });

    let id = account::identity(&session).await;
    let g = grants.clone();
    let cfg = Config { alpn: wire::ALPN.to_vec(), transport: line::transport, reflector: None, port_mapping: false, relay: false, port: dev("LUMA_BORROW_PORT").and_then(|p| p.parse().ok()).unwrap_or(0), ..Default::default() };
    // Another port after every start on purpose: the new address tells the viewers at once that the old connection is dead.
    let node = Node::bind(id, Arc::new(move |k: &PeerKey| g.device(&k.0, boottime()).is_some()), cfg).await.map_err(|e| e.to_string())?;
    let port = node.local().port;

    let (me_tx, me) = watch::channel(Default::default());
    let (env_tx, env) = watch::channel(environment(system.as_ref()).await);
    let (said_tx, mut said) = mpsc::unbounded_channel();
    let (woke_tx, woke) = watch::channel(0);
    let around = Arc::new(view::Around { node: node.clone(), me: me.clone(), env, said: said_tx, woke: woke.clone() });
    let (invites_tx, mut invites) = mpsc::channel(4);
    let shared = Arc::new(serve::Shared { grants: grants.clone(), host: to_host.clone(), me: me.clone(), invites: invites_tx, shell: shell::Shell { bus: session.clone() }, lent: lent.clone() });
    tokio::spawn(sleep(system.clone(), to_host.clone(), woke_tx));
    tokio::spawn(accept(node.clone(), shared));

    let (ask_tx, mut ask) = mpsc::channel(64);
    session.object_server().at(bus::PATH, bus::Service { shown: Default::default(), ask: ask_tx }).await.map_err(|e| e.to_string())?;

    // Everything slow or outside goes on beside the loop and arrives as news.
    let (news_tx, mut news) = mpsc::channel(4);
    let (offer, wanted) = watch::channel(true);
    let (withdrew, mut withdrawn) = watch::channel(false);
    tokio::spawn(watch_account(session.clone(), node.clone(), port, news_tx, woke, wanted, withdrew));
    tokio::spawn(watch_environment(session.clone(), system, env_tx));

    let mut m = Main { grants: grants.clone(), around, offers: HashMap::new(), there: HashSet::new(), heard: false, members: HashMap::new(), remotes: HashMap::new(), borrowed: BTreeMap::new(), lent, requests: VecDeque::new(), host: to_host, mutter: has_mutter, allowed: !off.exists(), off, sent: VecDeque::new() };
    grants.set_on(m.allowed);
    let mut changed = grants.changed();
    let mut awake: Option<u32> = None;
    let mut idle = idle::Idle::new(paths.state.join("used"));
    let mut end = idle::End::default();
    let mut tick = tokio::time::interval(Duration::from_secs(30));
    let mut home = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::user_defined1()).map_err(|e| e.to_string())?;
    // Mutter went away while windows of other computers are open here: they stay, as every app does.
    let mut left: Option<String> = None;
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).map_err(|e| e.to_string())?;
    // The name comes last. Who waits for it asks for everything the moment it is there, and a change in that same moment
    // would reach him before the answer that is older than it: a Shell that then believes nothing can be shown.
    if let Ok(Some(n)) = tokio::time::timeout(Duration::from_secs(2), news.recv()).await { m.news(n, &me_tx); }
    bus::update(&session, m.shown()).await.map_err(|e| e.to_string())?;
    session.request_name(bus::NAME).await.map_err(|e| e.to_string())?;
    loop {
        tokio::select! {
            _ = tick.tick() => {}
            _ = tokio::time::sleep(Duration::from_secs(1)), if end.near() => {}
            Ok(()) = withdrawn.changed() => {}
            Some(n) = news.recv() => m.news(n, &me_tx),
            Some(a) = ask.recv() => { if a.person() { idle.asked(); } m.ask(a, &session).await }
            Some(i) = invites.recv() => {
                let i: serve::Invite = i;
                let r = if m.around.env.borrow().lock != ScreenLock::Unlocked { Err(Problem::ViewerLocked) } else { m.borrow(0, &i.device, view::Do::Borrow { request: 0, session: None, window: i.window, force: false, size: (0, 0) }) };
                let _ = i.answer.send(r);
            }
            Some(s) = said.recv() => match s {
                view::Said::Sessions(d, v) => { if v.is_empty() { m.borrowed.remove(&d); } else { m.borrowed.insert(d, v); } }
                // Asked by the other computer: nobody here waits for an answer.
                view::Said::Failed(0, _) | view::Said::Unreachable(0) => {}
                view::Said::Failed(r, p) => emit(&session, r, bus::reason(p)).await,
                view::Said::Unreachable(r) => emit(&session, r, "unreachable").await,
            },
            // Nobody says anything here any more once Mutter is gone, or where it doesn't lend.
            Ok(()) = m.lent.changed() => {}
            _ = changed.changed() => {}
            e = &mut gone, if left.is_none() => {
                if !has_mutter { return Ok(()); }
                log::info!("Mutter went away");
                m.mutter = false;
                left = Some(e.unwrap_or_default());
            }
            // Another desktop comes: what is out comes home before the apps go there.
            Some(()) = home.recv() => { let _ = m.host.send(host::ToHost::Return { session: None }).await; }
            _ = term.recv() => return Ok(()),
        }
        // Only a new start has the group to connect again.
        if let Some(e) = left.as_ref().filter(|_| !held || m.borrowed.is_empty()) { return Err(format!("Mutter: {e}")); }
        let out = m.lent.borrow_and_update().iter().any(|s| s.state == State::Shown);
        if out && awake.is_none() { awake = account::inhibit(&session).await; } else if !out { if let Some(c) = awake.take() { account::uninhibit(&session, c).await; } }
        if let Err(e) = bus::update(&session, m.shown()).await { log::warn!("D-Bus: {e}"); }
        if m.heard { idle.begin(!m.there.is_empty()); }
        idle.look(!m.borrowed.is_empty() || !m.lent.borrow().is_empty(), !m.there.is_empty());
        let near = end.near();
        if end.now(idle.over(), *withdrawn.borrow(), !m.there.is_empty()) { return Ok(()); }
        if end.near() != near {
            log::info!("{}", if near { "somebody needs it again" } else { "nobody needs it: it ends" });
            let _ = offer.send(!end.near());
        }
    }
}

async fn emit(bus: &zbus::Connection, request: u32, reason: &str) {
    log::info!("request {request}: {reason}");
    if let Ok(r) = bus.object_server().interface::<_, bus::Service>(bus::PATH).await { let _ = bus::Service::failed(r.signal_emitter(), request, reason).await; }
}

async fn environment(system: Option<&zbus::Connection>) -> wire::Environment {
    wire::Environment { input: 1 | 8, text_percent: 100, keymap: account::keymap().await, lock: account::lock(system).await, ..Default::default() }
}

/// The keyboard and the screen lock, when they change: programs that only sleep are no load.
async fn watch_environment(session: zbus::Connection, system: Option<zbus::Connection>, tx: watch::Sender<wire::Environment>) {
    use futures_util::StreamExt;
    let rule = || zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal);
    let dconf = rule().interface("ca.desrt.dconf.Writer").unwrap().member("Notify").unwrap().build();
    let mut settings = zbus::MessageStream::for_match_rule(dconf, &session, None).await.ok();
    let mut lock = match &system {
        Some(bus) => {
            let r = rule().sender("org.freedesktop.login1").unwrap().interface("org.freedesktop.DBus.Properties").unwrap().path_namespace("/org/freedesktop/login1/session").unwrap().build();
            zbus::MessageStream::for_match_rule(r, bus, None).await.ok()
        }
        None => None,
    };
    // A file says it in a rig, and a file doesn't call. Without the signals it is asked for as well.
    let every = Duration::from_secs(if dev("LUMA_BORROW_LOCK").is_some() || lock.is_none() || settings.is_none() { 1 } else { 300 });
    loop {
        let e = environment(system.as_ref()).await;
        tx.send_if_modified(|o| *o != e && { *o = e; true });
        if tx.is_closed() { return; }
        let wait = tokio::time::sleep(every);
        tokio::pin!(wait);
        loop {
            let (s, l) = (async { match &mut settings { Some(s) => s.next().await, None => std::future::pending().await } }, async { match &mut lock { Some(s) => s.next().await, None => std::future::pending().await } });
            tokio::select! {
                _ = &mut wait => break,
                m = s => match m { Some(Ok(m)) => if account::ours(&m) { break } else { continue }, Some(Err(_)) => continue, None => { settings = None; wait.as_mut().await; break } },
                m = l => { if m.is_none() { lock = None; wait.as_mut().await; } break }
            }
        }
    }
}

/// Tells the viewers that this computer goes to sleep, while the line is still there, and everybody here that it woke up.
async fn sleep(system: Option<zbus::Connection>, host: mpsc::Sender<host::ToHost>, woke: watch::Sender<u32>) -> Option<()> {
    use futures_util::StreamExt;
    const LOGIN: (&str, &str, &str) = ("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager");
    let bus = system?;
    let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).sender(LOGIN.0).ok()?.interface(LOGIN.2).ok()?.member("PrepareForSleep").ok()?.build();
    let mut signals = zbus::MessageStream::for_match_rule(rule, &bus, None).await.ok()?;
    let delay = || async {
        let r = bus.call_method(Some(LOGIN.0), LOGIN.1, Some(LOGIN.2), "Inhibit", &("sleep", "luma-borrowd", "Windows used elsewhere say that they wait", "delay")).await.ok()?;
        r.body().deserialize::<zbus::zvariant::OwnedFd>().ok()
    };
    let mut held = delay().await;
    while let Some(Ok(m)) = signals.next().await {
        if !m.body().deserialize::<bool>().unwrap_or(false) { woke.send_modify(|n| *n += 1); held = delay().await; let _ = host.send(host::ToHost::Sleep(None)).await; continue; }
        let (told, rx) = tokio::sync::oneshot::channel();
        let _ = host.send(host::ToHost::Sleep(Some(told))).await;
        // Said, and a moment for it to leave this computer.
        if tokio::time::timeout(Duration::from_secs(1), rx).await.is_ok() { tokio::time::sleep(Duration::from_millis(150)).await; }
        held.take();
    }
    Some(())
}

/// Reads the account every two minutes, when Connect Sync says something changed and after a sleep (who is in it counts for
/// an hour), and offers this device.
async fn watch_account(bus: zbus::Connection, node: Node, port: u16, tx: mpsc::Sender<account::News>, mut woke: watch::Receiver<u32>, mut wanted: watch::Receiver<bool>, withdrew: watch::Sender<bool>) {
    use futures_util::StreamExt;
    let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface("org.projectluma.ConnectSync1").unwrap().build();
    let mut signals = zbus::MessageStream::for_match_rule(rule, &bus, None).await.ok();
    let quick = dev("LUMA_BORROW_ANY_SYNC").is_some();
    let mut offering = offering::Offering::default();
    loop {
        let at = node.local().candidates;
        if !*wanted.borrow_and_update() {
            if !*withdrew.borrow() { account::withdraw(&bus).await; withdrew.send_replace(true); }
            offering = Default::default();
        } else if offering.due(&at) {
            withdrew.send_replace(false);
            let went = account::publish(&bus, port, &node.key()).await;
            offering.went(went, at.clone());
        }
        if tx.send(account::read(&bus).await).await.is_err() { return; }
        let wait = tokio::time::sleep(offering.wait().min(Duration::from_secs(if quick { 1 } else { 120 })));
        let signal = async { match &mut signals { Some(s) => { s.next().await; tokio::time::sleep(Duration::from_millis(200)).await } None => std::future::pending().await } };
        // Another network, or one again (the node looks every second): only while the address didn't go out.
        let failed = offering.failed();
        let network = async { while !failed || node.local().candidates == at { tokio::time::sleep(Duration::from_secs(if failed { 1 } else { 3600 })).await; } };
        tokio::select! { _ = wait => {} _ = signal => {} _ = network => {} Ok(()) = woke.changed() => offering = Default::default(), Ok(()) = wanted.changed() => {} }
    }
}

/// At most 30 connections a minute and four at once for each device.
async fn accept(node: Node, shared: Arc<serve::Shared>) {
    let mut seen: HashMap<PeerKey, (VecDeque<Instant>, Arc<tokio::sync::Semaphore>)> = HashMap::new();
    while let Some(c) = node.accept().await {
        let (times, slots) = seen.entry(c.peer).or_insert_with(|| (VecDeque::new(), Arc::new(tokio::sync::Semaphore::new(4))));
        let now = Instant::now();
        while times.front().is_some_and(|t| now - *t > Duration::from_secs(60)) { times.pop_front(); }
        let slot = slots.clone().try_acquire_owned();
        if times.len() >= 30 || slot.is_err() { log::warn!("too many connections from {}", c.peer); c.conn.close(1u32.into(), b""); continue; }
        times.push_back(now);
        let shared = shared.clone();
        tokio::spawn(async move { let _slot = slot; serve::connection(c, shared).await });
    }
}

impl Main {
    fn news(&mut self, n: account::News, me_tx: &watch::Sender<(String, String)>) {
        if let Some(me) = n.me { self.grants.set_account(&me.0); me_tx.send_if_modified(|o| *o != me && { *o = me; true }); }
        if let Some(all) = n.members { self.grants.set_members(&all.keys().cloned().collect(), boottime()); self.members = all; }
        if let Some(o) = n.offers { self.offers(o); }
    }

    fn offers(&mut self, v: Vec<account::Offer>) {
        self.grants.set_keys(&v.iter().map(|o| (o.device.clone(), o.key.0)).collect::<Vec<_>>());
        self.heard = true;
        self.there = v.iter().map(|o| o.device.clone()).collect();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
        self.offers.retain(|d, o| self.there.contains(d) || o.ran_out(now));
        for o in v {
            if let Some((w, _)) = self.remotes.get(&o.device) { w.send_if_modified(|w| (w.key, &w.addrs) != (o.key, &o.addrs) && { *w = place(&o); true }); }
            self.offers.insert(o.device.clone(), o);
        }
        let members: HashSet<String> = self.grants.devices().into_iter().map(|d| d.0).collect();
        self.offers.retain(|d, _| members.contains(d));
        self.there.retain(|d| members.contains(d));
        // Removed: what came from there goes with it.
        self.remotes.retain(|d, _| members.contains(d));
        self.borrowed.retain(|d, _| members.contains(d));
    }

    fn borrow(&mut self, request: u32, device: &str, what: view::Do) -> Result<(), Problem> {
        self.requests.push_back((request, device.to_owned()));
        if self.requests.len() > 64 { self.requests.pop_front(); }
        self.to(device, what)
    }

    /// To the task that has the connection to this device, or makes one.
    fn to(&mut self, device: &str, what: view::Do) -> Result<(), Problem> {
        if self.remotes.get(device).map_or(true, |r| r.1.is_closed()) {
            let o = self.offers.get(device).ok_or(Problem::NotFound)?;
            let ((w, wr), (tx, rx)) = (watch::channel(place(o)), mpsc::channel(32));
            tokio::spawn(view::device(self.around.clone(), wr, rx));
            self.remotes.insert(device.to_owned(), (w, tx));
        }
        self.remotes[device].1.try_send(what).map_err(|_| Problem::TooMany)
    }

    /// Off: nothing goes out, and what is out comes home.
    async fn allow(&mut self, allowed: bool) {
        if std::mem::replace(&mut self.allowed, allowed) == allowed { return; }
        self.grants.set_on(allowed);
        if !allowed { let _ = self.host.send(host::ToHost::Return { session: None }).await; }
    }

    fn store(&self, allowed: bool) -> std::io::Result<()> {
        if !allowed { std::fs::create_dir_all(self.off.parent().unwrap())?; return std::fs::write(&self.off, ""); }
        match std::fs::remove_file(&self.off) { Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e), _ => Ok(()) }
    }

    fn whose(&self, id: &SessionId) -> Option<String> { self.borrowed.iter().find(|(_, v)| v.iter().any(|i| i.id == *id)).map(|(d, _)| d.clone()) }

    /// "Show on": the other computer is asked to borrow the window. It comes and takes it over a connection of its own.
    fn inviter(&self, request: u32, device: String, window: u64, bus: &zbus::Connection) -> impl std::future::Future<Output = ()> + Send + 'static {
        let (around, lent, bus) = (self.around.clone(), self.lent.clone(), bus.clone());
        let to = self.offers.get(&device).map(place);
        async move {
            let me = around.me.borrow().clone();
            let r = match &to { Some(to) => view::invite(&around.node, &me, to, window).await, None => Err(Problem::HostFailed) };
            if let Err(p) = r { return emit(&bus, request, if p == Problem::HostFailed { "unreachable" } else { bus::reason(p) }).await; }
            // What goes wrong over there nobody sees here.
            for _ in 0..75 {
                if lent.borrow().iter().any(|i| i.device == device && i.windows.contains(&window)) { return; }
                tokio::time::sleep(Duration::from_millis(200)).await;
            }
            emit(&bus, request, "failed").await;
        }
    }
    fn invite(&self, request: u32, device: String, window: u64, bus: &zbus::Connection) { tokio::spawn(self.inviter(request, device, window, bus)); }

    async fn ask(&mut self, a: bus::Ask, bus: &zbus::Connection) {
        use bus::Ask;
        match a {
            Ask::Borrow { request, device, session, window, force, size } => if let Err(p) = self.borrow(request, &device, view::Do::Borrow { request, session, window, force, size }) { emit(bus, request, if p == Problem::NotFound { "unreachable" } else { bus::reason(p) }).await },
            Ask::ShowOn { request, device, window } => {
                let Some(o) = self.offers.get(&device).filter(|_| self.mutter) else { return emit(bus, request, "unreachable").await };
                if !self.allowed { return emit(bus, request, "off").await; }
                let peer = grants::Peer { key: o.key.0, lock: grants::Lock::Unsaid };
                self.sent.push_back((request, device.clone(), window));
                if self.sent.len() > 64 { self.sent.pop_front(); }
                // It is this computer's password, and the person who knows it is here, not at the other one.
                match self.grants.allowed(&peer, grants::For::Connect, boottime()) {
                    grants::Decision::Allowed => self.invite(request, device, window, bus),
                    grants::Decision::No(p) => emit(bus, request, bus::reason(p)).await,
                }
            }
            Ask::GiveBack(id) => match self.whose(&id) { Some(d) => { let _ = self.remotes[&d].1.try_send(view::Do::GiveBack(id)); } None => { let _ = self.host.send(host::ToHost::Return { session: Some(id) }).await; } },
            Ask::PutAway(id) => if let Some(d) = self.whose(&id) { let _ = self.remotes[&d].1.try_send(view::Do::PutAway(id)); },
            // Nobody waits for it any more, and nobody hears of it again.
            Ask::Cancel(request) => {
                self.sent.retain(|s| s.0 != request);
                if let Some(r) = self.requests.iter().find(|r| r.0 == request).and_then(|r| self.remotes.get(&r.1)) { let _ = r.1.try_send(view::Do::Cancel(request)); }
            }
            Ask::Password { request, password } if self.sent.iter().any(|s| s.0 == request) => {
                let (_, device, window) = self.sent.iter().find(|s| s.0 == request).cloned().unwrap();
                let Some(o) = self.offers.get(&device) else { return emit(bus, request, "unreachable").await };
                let proof = match self.grants.begin_proof(&grants::Peer { key: o.key.0, lock: grants::Lock::Unsaid }, boottime()) { Ok(p) => p, Err(p) => return emit(bus, request, bus::reason(p)).await };
                let (grants, name, bus, invite) = (self.grants.clone(), o.name.clone(), bus.clone(), self.inviter(request, device, window, bus));
                tokio::spawn(async move {
                    let p = match auth::check(proof.device(), &name, password.reveal()).await {
                        auth::Answer::Right => match grants.finish_proof(proof, boottime()) { Ok(()) => return invite.await, Err(p) => p },
                        auth::Answer::Wrong => Problem::WrongPassword,
                        auth::Answer::LockedOut => Problem::LockedOut,
                        auth::Answer::Broken => Problem::HostFailed,
                    };
                    emit(&bus, request, bus::reason(p)).await;
                });
            }
            Ask::Password { request, password } => {
                let to = self.requests.iter().find(|r| r.0 == request).and_then(|r| self.remotes.get(&r.1));
                match to { Some(r) => { let _ = r.1.try_send(view::Do::Password { request, password }); } None => emit(bus, request, "not-found").await }
            }
            // Without a place to send it to the answer is dropped, and that is an answer.
            Ask::Asking { window, asking } => { let _ = self.host.send(host::ToHost::Asking { window, asking }).await; }
            Ask::To(device, what) => { let _ = self.to(&device, what); }
            Ask::Session(id, what) => if let Some(d) = self.whose(&id) { let _ = self.to(&d, what); },
            Ask::Allow { allowed, done } => { let stored = self.store(allowed).is_ok(); self.allow(allowed).await; let _ = done.send(stored); }
            Ask::Revoke { device, done } => { let _ = done.send(self.grants.revoke(&device).is_ok()); }
        }
    }

    fn shown(&self) -> bus::Shown {
        let name = |d: &str| self.members.get(d).map(|m| m.0.clone()).or_else(|| self.offers.get(d).map(|o| o.name.clone())).unwrap_or_default();
        let lent = self.lent.borrow().iter().map(|i| bus::Row { id: i.id, device: i.device.clone(), name: name(&i.device), borrowed: false, app_id: i.app_id.clone(), title: i.title.clone(), state: i.state, windows: i.windows.clone(), line: "good", pid: 0,
            request: self.sent.iter().rev().find(|s| s.1 == i.device && i.windows.contains(&s.2)).map_or(0, |s| s.0), why: i.why, asking: false }).collect::<Vec<_>>();
        let borrowed = self.borrowed.iter().flat_map(|(d, v)| v.iter().map(move |i| (d, i))).map(|(d, i)| bus::Row { id: i.id, device: d.clone(), name: name(d), borrowed: true, app_id: i.app_id.clone(), title: i.title.clone(), state: i.state, windows: vec![], line: i.line, pid: i.pid, request: i.request, why: i.why, asking: i.asking });
        let devices = self.grants.devices().into_iter().filter_map(|(d, granted)| {
            // A window is for a computer: phones and televisions come later.
            let class = self.members.get(&d).map(|m| m.1.clone()).filter(|c| c == "computer")?;
            Some((d.clone(), name(&d), class, self.offers.contains_key(&d), granted))
        }).collect();
        bus::Shown { available: true, allowed: self.allowed, sessions: lent.into_iter().chain(borrowed).collect(), devices }
    }
}

fn place(o: &account::Offer) -> view::Where { view::Where { device: o.device.clone(), key: o.key, addrs: o.addrs.clone() } }

#[cfg(test)]
mod tests {
    #[test]
    fn only_the_shell_counts_on_its_socket() {
        let (a, _b) = std::os::unix::net::UnixStream::pair().unwrap();
        // This program is the peer.
        assert!(super::is_shell(&a, std::env::current_exe().unwrap().to_str().unwrap()));
        assert!(!super::is_shell(&a, "/usr/bin/env"));
        assert!(!super::is_shell(&a, "/nowhere/gnome-shell"));
        // One that can't be read counts, and that is said; one that is gone doesn't.
        let e = |n| std::io::Error::from_raw_os_error(n);
        assert!(super::unseen(&e(libc::EACCES), 7).is_some_and(|w| w.contains("process 7") && w.contains("can't be read")));
        assert!(super::unseen(&e(libc::ENOENT), 7).is_none());
    }
}
