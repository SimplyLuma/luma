// SPDX-License-Identifier: Apache-2.0
//! luma-hop: remote access to a person's own Luma devices.
//!
//!   luma-hop daemon            session service: org.projectluma.Hop1; serves Hop while HopAuth1.Enabled is on
//!   luma-hop view <device>     open a Hop window into a device (password prompt on the terminal for now)
//!   luma-hop peers             devices that offer Hop
//!   luma-hop key               this device's Hop public key (hex)
mod account;
mod auth;
mod grd;
mod host;
mod keys;
mod netwatch;
mod offer;
mod p2p;
mod peers;
mod proto;
mod service;
mod tls;
mod transport;
mod viewer;
mod wifihold;

use std::sync::Arc;

fn usage() -> ! {
    eprintln!("usage: luma-hop daemon | view <device> [--password-stdin] [--client PATH] [--no-client] [-- RDP-CLIENT-ARGS] | peers | key");
    std::process::exit(2)
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("daemon") => std::process::exit(daemon().await),
        Some("view") | Some("connect") => {
            let Some(device) = args.get(1) else { usage() };
            // In a graphical session the Hop window runs the whole session (window first, Hop1.Connect).
            if window_first(&args[2..], graphical_session()) {
                if let Some(v) = viewer::find_hop_viewer() {
                    use std::os::unix::process::CommandExt;
                    let e = std::process::Command::new(&v).args(["--device", device]).exec();
                    eprintln!("luma-hop: {v}: {e}");
                    std::process::exit(1);
                }
            }
            let mut opts = viewer::Options { password_stdin: false, client: None, extra: vec![], no_client: false };
            let mut it = args[2..].iter();
            while let Some(a) = it.next() {
                match a.as_str() {
                    "--password-stdin" => opts.password_stdin = true,
                    "--no-client" => opts.no_client = true,
                    "--client" => opts.client = it.next().cloned(),
                    "--" => { opts.extra = it.cloned().collect(); break; }
                    _ => usage(),
                }
            }
            if let Err(e) = viewer::run(device, opts).await { eprintln!("luma-hop: {e}"); std::process::exit(1); }
        }
        Some("peers") => {
            let bus = zbus::Connection::session().await.ok();
            let d = peers::Directory::default();
            d.load(bus.as_ref()).await;
            for p in d.list().into_iter().filter(|p| p.hosts) {
                println!("{}\t{}\t{}\t{}", p.device, p.name, p.addrs.iter().map(|a| a.to_string()).collect::<Vec<_>>().join(","), peers::hex(&p.key));
            }
        }
        // Which screen-share mode a Hop into this device would use now (diagnostics and tests).
        Some("share-mode") => {
            let bus = zbus::Connection::session().await.ok();
            let screens = match &bus { Some(b) => grd::active_screens(b).await, None => None };
            println!("{}\t{}", screens.map(|n| n.to_string()).unwrap_or_else(|| "unknown".into()), grd::ShareMode::for_screens(screens).setting());
        }
        Some("key") => { let (k, stored) = keys::load_or_create().await; println!("{}{}", peers::hex(&k.public), if stored { "" } else { "\t(not stored: no Secret Service)" }); }
        _ => usage(),
    }
}

fn graphical_session() -> bool {
    ["WAYLAND_DISPLAY", "DISPLAY"].iter().any(|k| std::env::var_os(k).is_some_and(|v| !v.is_empty()))
}

/// `view <device>` with no terminal options opens the Hop window; --client, --no-client and --password-stdin keep the
/// terminal path (tests, measurement, scripts).
fn window_first(opts: &[String], graphical: bool) -> bool {
    graphical && opts.is_empty()
}

/// Incoming Hop is on: luma-hop-auth's admin-gated switch, for this account (security.md O-2).
async fn allowed() -> bool {
    let system = zbus::Connection::system().await.ok();
    auth::enabled(system.as_ref()).await
}

async fn daemon() -> i32 {
    let bus = match zbus::Connection::session().await { Ok(b) => b, Err(e) => { eprintln!("luma-hop: no session bus: {e}"); return 1; } };
    let (key, stored) = keys::load_or_create().await;
    if !stored { eprintln!("luma-hop: no open login keyring; this run's Hop key is in memory only"); }
    let state = Arc::new(host::State::default());
    let dir = state.dir.clone();
    state.wifi.spawn(wifihold::SystemBus::default());
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    *state.events.lock().unwrap() = Some(tx);
    let iface = service::Hop { state: state.clone(), dir: dir.clone(), allowed: false, listening: false };
    if let Err(e) = bus.object_server().at(service::PATH, iface).await { eprintln!("luma-hop: {e}"); return 1; }
    if let Err(e) = bus.request_name(service::NAME).await { eprintln!("luma-hop: {} is taken: {e}", service::NAME); return 1; }
    tokio::spawn(service::pump(bus.clone(), rx));
    tokio::spawn(service::watch_stop(bus.clone(), state.clone()));
    let reload = Arc::new(tokio::sync::Notify::new());
    let (quit_tx, quit) = tokio::sync::watch::channel(None);
    let quit_tx = Arc::new(quit_tx);
    let follow = Follow::start(&bus, &state, reload.clone()).await;
    tokio::spawn({
        let (bus, state, quit) = (bus.clone(), state.clone(), quit_tx.clone());
        async move {
            follow.until_it_ends().await;
            // The key, the p2p node and every connection still coming up were that sign-in's: start again.
            state.end_all();
            keys::void();
            peers_changed(&bus).await;
            state.stop_and_wait().await;
            keys::replace().await;
            let _ = quit.send(Some(SIGN_IN_ENDED));
        }
    });
    tokio::spawn(async move {
        let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
        tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {} }
        let _ = quit_tx.send(Some(0));
    });
    tokio::spawn(start_p2p(bus.clone(), key.clone(), dir.clone(), reload.clone()));
    let ctx = Ctx { bus, key, dir, state, reload, quit };
    let on = allowed().await;
    let code = cycle(on, || serve(&ctx), || idle(&ctx)).await;
    let asked = *ctx.quit.borrow();
    if code == 0 { asked.unwrap_or(0) } else { code }
}

/// Exit status when the sign-in this run belonged to ended; luma-hop.service starts it again.
const SIGN_IN_ENDED: i32 = 75;

/// ConnectSync1's StateChanged (sign-in, removals: after each of its looks at the account) and HopPeersChanged.
async fn connect_signals(bus: &zbus::Connection) -> Option<zbus::MessageStream> {
    let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface("org.projectluma.ConnectSync1").ok()?.build();
    zbus::MessageStream::for_match_rule(rule, bus, None).await.ok()
}

/// Follows Connect Sync for one sign-in: `State::dir` says who is allowed, and a device that was removed loses its
/// sessions. GetState answers from what the service knows; HopPeers and ListDevices answer as late as the Hub does,
/// minutes on a network that swallows everything. So the lists are read beside this, and a sign-out never waits for them.
pub struct Follow {
    bus: zbus::Connection, state: Arc<host::State>, reload: Arc<tokio::sync::Notify>, signals: Option<zbus::MessageStream>,
    signed_in: Option<String>,
}

#[derive(PartialEq)]
enum SignIn { Same, New, None, Ended }

impl Follow {
    /// Looks once: who is signed in, and the offers.
    pub async fn start(bus: &zbus::Connection, state: &Arc<host::State>, reload: Arc<tokio::sync::Notify>) -> Follow {
        let signals = connect_signals(bus).await;
        let mut f = Follow { bus: bus.clone(), state: state.clone(), reload, signals, signed_in: None };
        if f.look(true).await == SignIn::New { state.dir.refresh(bus).await; }
        f
    }

    /// Nobody is allowed any more once this says `Ended`: signed out, another sign-in, or this device was removed.
    async fn look(&mut self, offers: bool) -> SignIn {
        let dir = &self.state.dir;
        let now = match account::sign_in(account::ask(&self.bus, "GetState").await) {
            Ok(now) => now,
            // Nobody can tell: keep what is known. Before the first answer, the hand-written list or nothing.
            Err(e) => { if self.signed_in.is_none() { dir.by_hand(&format!("GetState: {e}")); } return SignIn::None; }
        };
        let was = self.signed_in.replace(now.clone());
        if was.as_ref().is_some_and(|w| !w.is_empty() && *w != now) {
            dir.close();
            eprintln!("luma-hop: {}", if now.is_empty() { "signed out of Luma Connect" } else { "another Luma Connect sign-in" });
            return SignIn::Ended;
        }
        if now.is_empty() {
            if was.is_none() || offers { dir.by_hand("signed out of Luma Connect"); }
            return SignIn::None;
        }
        if was.as_ref() == Some(&now) { SignIn::Same } else { SignIn::New }
    }

    pub async fn until_it_ends(mut self) {
        let wanted = Arc::new(Wanted::default());
        let lists = tokio::spawn(lists(self.bus.clone(), self.state.clone(), wanted.clone()));
        if self.signed_in.as_ref().is_some_and(|s| !s.is_empty()) { wanted.read(false); }
        let mut signals = match self.signals.take() { Some(s) => s, None => std::future::pending().await };
        let mut tick = tokio::time::interval(std::time::Duration::from_secs(300));
        tick.tick().await;
        loop {
            use futures_util::StreamExt;
            let offers = tokio::select! {
                m = signals.next() => {
                    let Some(Ok(m)) = m else { std::future::pending().await };
                    match m.header().member().map(|n| n.as_str()) { Some("HopPeersChanged") => true, Some("StateChanged") => false, _ => continue }
                }
                _ = tick.tick() => true,
                _ = self.reload.notified() => { eprintln!("luma-hop: a device with a key not on the list tried to connect: reading the list again"); true }
            };
            match self.look(offers).await {
                SignIn::Ended => break,
                SignIn::None => {}
                now => wanted.read(offers || now == SignIn::New),
            }
        }
        lists.abort();
    }
}

#[derive(Default)]
struct Wanted { wake: tokio::sync::Notify, offers: std::sync::atomic::AtomicBool }
impl Wanted {
    fn read(&self, offers: bool) {
        if offers { self.offers.store(true, std::sync::atomic::Ordering::SeqCst); }
        self.wake.notify_one();
    }
}

async fn peers_changed(bus: &zbus::Connection) {
    if let Ok(i) = bus.object_server().interface::<_, service::Hop>(service::PATH).await {
        let _ = service::Hop::peers_changed(i.signal_emitter()).await;
    }
}

/// Reads the account's devices, and the offers when asked to, each time `wanted` says so. (The Hub may be slow: one
/// read at a time, and what was asked for meanwhile is read once after it.)
async fn lists(bus: zbus::Connection, state: Arc<host::State>, wanted: Arc<Wanted>) {
    let mut seen = account::Seen::default();
    let mut missed = false;
    loop {
        wanted.wake.notified().await;
        let offers = wanted.offers.swap(false, std::sync::atomic::Ordering::SeqCst) || missed;
        let before = state.dir.list();
        if offers { missed = !state.dir.refresh(&bus).await; }
        if let Some(members) = account::devices(account::ask(&bus, "ListDevices").await) {
            let gone = seen.gone(&members);
            // Off the list first: a session that starts meanwhile sees that, one that started is ended here.
            let back = state.dir.remove(gone.clone());
            state.end_removed(&gone);
            // Back in the account: its offer may have been read while it was out.
            if back && !offers { missed = !state.dir.refresh(&bus).await; }
        }
        if state.dir.list() != before { peers_changed(&bus).await; }
    }
}

/// Hop across networks (p2p.rs), tried again every minute until Sync's live channel is there. Signed out it can't be:
/// then nothing is asked until the account changes (each try would start luma-coeditd for a minute).
async fn start_p2p(bus: zbus::Connection, key: Arc<keys::DeviceKey>, dir: peers::Directory, reload: Arc<tokio::sync::Notify>) {
    use futures_util::StreamExt;
    let mut said = String::new();
    let mut waiting = |e: String| if e != said { eprintln!("luma-hop: Hop across networks is waiting: {e}"); said = e; };
    loop {
        // Before the question, so a sign-in right after it is heard.
        let signals = connect_signals(&bus).await;
        if account::sign_in(account::ask(&bus, "GetState").await).is_ok_and(|device| device.is_empty()) {
            waiting("signed out of Luma Connect".into());
            // The five minutes are for a signal that was missed.
            let missed = tokio::time::sleep(std::time::Duration::from_secs(300));
            match signals { Some(mut s) => tokio::select! { _ = s.next() => {} _ = missed => {} }, None => missed.await }
            continue;
        }
        drop(signals);
        match p2p::start(&bus, &key, dir.admit(reload.clone())).await { Ok(_) => return, Err(e) => waiting(e) }
        tokio::time::sleep(std::time::Duration::from_secs(60)).await;
    }
}

/// How a serving run ended.
#[derive(Debug, PartialEq)]
enum Ended { Quit, Off, Failed(i32) }

/// The daemon's whole life: serve while incoming Hop is on, idle while it is off, until the session ends. Switching
/// off never ends the process: it keeps Hop in (this device viewing others) working, and switching back on (from
/// Settings or straight through HopAuth1.SetEnabled) serves and offers Hop again within seconds, with nothing
/// having to start the unit. `idle` returns true when the switch turns on, false to quit.
async fn cycle<S, SF, I, IF>(mut on: bool, mut serve: S, mut idle: I) -> i32
where S: FnMut() -> SF, SF: std::future::Future<Output = Ended>, I: FnMut() -> IF, IF: std::future::Future<Output = bool> {
    loop {
        if on {
            match serve().await { Ended::Quit => return 0, Ended::Failed(code) => return code, Ended::Off => on = false }
        } else {
            if !idle().await { return 0; }
            on = true;
        }
    }
}

struct Ctx {
    bus: zbus::Connection, key: Arc<keys::DeviceKey>, dir: peers::Directory, state: Arc<host::State>,
    reload: Arc<tokio::sync::Notify>, quit: tokio::sync::watch::Receiver<Option<i32>>,
}

async fn quitting(ctx: &Ctx) { let mut q = ctx.quit.clone(); let _ = q.wait_for(|q| q.is_some()).await; }

/// Hop1.Allowed and Hop1.Listening, with PropertiesChanged.
async fn flags(bus: &zbus::Connection, allowed: bool, listening: bool) {
    let Ok(i) = bus.object_server().interface::<_, service::Hop>(service::PATH).await else { return };
    let (was_allowed, was_listening) = { let h = i.get().await; (h.allowed, h.listening) };
    { let mut h = i.get_mut().await; h.allowed = allowed; h.listening = listening; }
    let h = i.get().await;
    if was_allowed != allowed { let _ = h.allowed_changed(i.signal_emitter()).await; }
    if was_listening != listening { let _ = h.listening_changed(i.signal_emitter()).await; }
}

async fn idle(ctx: &Ctx) -> bool {
    flags(&ctx.bus, false, false).await;
    eprintln!("luma-hop: incoming Hop is off (Settings › Sync › Hop, org.projectluma.HopAuth1.Enabled)");
    tokio::select! { _ = quitting(ctx) => false, _ = wait_allowed() => { eprintln!("luma-hop: incoming Hop switched on"); true } }
}

async fn serve(ctx: &Ctx) -> Ended {
    let (bus, key, dir, state) = (&ctx.bus, &ctx.key, &ctx.dir, &ctx.state);
    match grd::start().await {
        Ok(fp) => *state.cert_sha256.lock().unwrap() = fp,
        Err(e) => { eprintln!("luma-hop: RDP host: {e}"); grd::stop().await; return Ended::Failed(1); }
    }
    let listener = match transport::listen(transport::PORT).await { Ok(l) => l, Err(e) => { eprintln!("luma-hop: listen: {e}"); grd::stop().await; return Ended::Failed(1); } };
    let offering = tokio::spawn({
        let (bus, public) = (bus.clone(), key.public.to_vec());
        let said = Arc::new(std::sync::Mutex::new(String::new()));
        offer::keep(move || {
            let (bus, public, said) = (bus.clone(), public.clone(), said.clone());
            async move {
                let now = publish(&bus, public).await;
                let mut said = said.lock().unwrap();
                if now != "unchanged" && *said != now { eprintln!("luma-hop: offer: {now}"); *said = now; }
            }
        }, offer::address_changes())
    });
    flags(bus, true, true).await;
    eprintln!("luma-hop: listening on port {} with key {}", transport::PORT, peers::hex(&key.public));
    let acceptor = tokio_rustls::TlsAcceptor::from(tls::server(key, Arc::new(dir.admit(ctx.reload.clone()))));
    let host: p2p::Host = (acceptor.clone(), dir.clone(), state.clone());
    // Links across networks are served while this run lasts; the node may come up later (start_p2p).
    let across = tokio::spawn(async move {
        loop {
            if let Some(n) = p2p::get() { p2p::serve(&n, Some(host)); return; }
            tokio::time::sleep(std::time::Duration::from_secs(1)).await;
        }
    });
    let mut off = Box::pin(wait_disallowed());
    let ended = loop {
        tokio::select! {
            _ = quitting(ctx) => break Ended::Quit,
            _ = &mut off => break Ended::Off,
            r = listener.accept() => {
                let Ok((tcp, addr)) = r else { continue };
                let _ = tcp.set_nodelay(true);
                let fd = std::os::fd::AsRawFd::as_raw_fd(&tcp);
                transport::dead_peer_timeout(fd);
                let (acceptor, dir, state) = (acceptor.clone(), dir.clone(), state.clone());
                tokio::spawn(async move {
                    let Ok(Ok(tls)) = tokio::time::timeout(std::time::Duration::from_secs(10), acceptor.accept(tcp)).await else {
                        host::audit(&format!("refused a handshake from {addr}"));
                        return;
                    };
                    let Some(peer) = tls::peer_key(tls.get_ref().1.peer_certificates()).and_then(|k| dir.by_key(&k)) else { return };
                    let rtt: Box<dyn Fn() -> Option<f64> + Send + Sync> = Box::new(move || transport::tcp_rtt(fd));
                    host::serve(state, peer, transport::Route::Local, tls, Some(rtt)).await;
                });
            }
        }
    };
    offering.abort();
    across.abort();
    if let Some(n) = p2p::get() { p2p::serve(&n, None); }
    drop(listener);
    for s in state.list() { if s.direction == "incoming" { state.stop(&s.id); } }
    withdraw(bus).await;
    grd::stop().await;
    if ended == Ended::Off { eprintln!("luma-hop: incoming Hop switched off: offer withdrawn, RDP host stopped"); }
    ended
}

/// Connect Sync's answer ("unchanged" when it had nothing new to write), or the error.
async fn publish(bus: &zbus::Connection, public: Vec<u8>) -> String { publish_at(bus, transport::PORT as u32, public).await }

async fn publish_at(bus: &zbus::Connection, port: u32, public: Vec<u8>) -> String {
    match bus.call_method(Some("org.projectluma.ConnectSync1"), "/org/projectluma/ConnectSync1", Some("org.projectluma.ConnectSync1"),
                          "PublishHopOffer", &(port, public)).await {
        Ok(reply) => reply.body().deserialize::<String>().unwrap_or_else(|e| e.to_string()),
        Err(e) => e.to_string(),
    }
}

/// Sessions from this device to others.
static OUT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

/// While it lives, the account's other devices know this one by its Hop key. A device that serves offers it anyway; one
/// whose incoming Hop is off tells its key with port 0 for as long as it Hops out: they admit only keys they know.
pub struct Known { renew: tokio::task::JoinHandle<()>, bus: Option<zbus::Connection> }

impl Known {
    pub async fn new(key: &keys::DeviceKey) -> Known {
        OUT.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        let bus = zbus::Connection::session().await.ok();
        let public = key.public.to_vec();
        if let Some(bus) = &bus { tell(bus, &public).await; }
        let renew = tokio::spawn({
            let bus = bus.clone();
            async move {
                loop {
                    tokio::time::sleep(offer::RENEW).await;
                    if let Some(bus) = &bus { tell(bus, &public).await; }
                }
            }
        });
        Known { renew, bus }
    }
}

impl Drop for Known {
    fn drop(&mut self) {
        self.renew.abort();
        if OUT.fetch_sub(1, std::sync::atomic::Ordering::SeqCst) != 1 { return; }
        let Some(bus) = self.bus.take() else { return };
        tokio::spawn(async move { if !allowed().await { withdraw(&bus).await; } });   // else it runs out in ten minutes
    }
}

async fn tell(bus: &zbus::Connection, public: &[u8]) {
    if allowed().await { return; }
    let said = publish_at(bus, 0, public.to_vec()).await;
    if said != "published" && said != "unchanged" { eprintln!("luma-hop: this device's key wasn't told to the others: {said}"); }
}

async fn withdraw(bus: &zbus::Connection) {
    let _ = bus.call_method(Some("org.projectluma.ConnectSync1"), "/org/projectluma/ConnectSync1", Some("org.projectluma.ConnectSync1"),
                            "WithdrawHopOffer", &()).await;
}

/// Wait until the switch reads `want`: on HopAuth1's PropertiesChanged, and every 30 s (it exits when idle).
async fn watch(want: bool) {
    use futures_util::StreamExt;
    let system = zbus::Connection::system().await.ok();
    let mut changes = match &system {
        Some(bus) => {
            let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface("org.freedesktop.DBus.Properties")
                .and_then(|b| b.member("PropertiesChanged")).and_then(|b| b.path("/org/projectluma/HopAuth1")).map(|b| b.build());
            match rule { Ok(r) => zbus::MessageStream::for_match_rule(r, bus, None).await.ok(), Err(_) => None }
        }
        None => None,
    };
    let mut tick = tokio::time::interval(std::time::Duration::from_secs(30));
    tick.tick().await;
    // A flip between the caller's last read and this subscription would otherwise wait for the 30 s poll.
    if auth::enabled(system.as_ref()).await == want { return; }
    loop {
        let ended = match &mut changes {
            Some(s) => tokio::select! { r = s.next() => r.is_none(), _ = tick.tick() => false },
            None => { tick.tick().await; false }
        };
        if ended { changes = None; }
        if auth::enabled(system.as_ref()).await == want { return; }
    }
}
async fn wait_allowed() { watch(true).await }
async fn wait_disallowed() { watch(false).await }

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    /// Off, on, off, on again, then the session ends: the daemon serves after every "on" and never quits on "off"
    /// (it used to exit 0 on "off", which Restart=on-failure left down until something D-Bus-activated it).
    #[tokio::test]
    async fn switching_off_and_on_serves_again_without_exiting() {
        let served = RefCell::new(Vec::new());
        let runs = RefCell::new(vec![Ended::Quit, Ended::Off, Ended::Off]);
        let idles = RefCell::new(0);
        let code = cycle(false,
            || { let e = runs.borrow_mut().pop().unwrap(); served.borrow_mut().push(format!("{e:?}")); async move { e } },
            || { *idles.borrow_mut() += 1; async { true } }).await;
        assert_eq!(code, 0);
        assert_eq!(*served.borrow(), ["Off", "Off", "Quit"]);
        assert_eq!(*idles.borrow(), 3);
    }

    #[tokio::test]
    async fn a_failed_host_start_exits_with_its_code_and_quit_while_off_exits_cleanly() {
        assert_eq!(cycle(true, || async { Ended::Failed(1) }, || async { true }).await, 1);
        assert_eq!(cycle(false, || async { Ended::Quit }, || async { false }).await, 0);
    }

    #[test]
    fn view_opens_the_window_only_without_terminal_options() {
        let v = |a: &[&str]| a.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert!(window_first(&v(&[]), true));
        assert!(!window_first(&v(&[]), false));
        for o in [&["--client", "x"][..], &["--no-client"], &["--password-stdin"], &["--", "/f"]] {
            assert!(!window_first(&v(o), true), "{o:?}");
        }
    }
}
