// SPDX-License-Identifier: Apache-2.0
//! luma-hop: remote access to a person's own Luma devices.
//!
//!   luma-hop daemon            session service: org.projectluma.Hop1; serves Hop while HopAuth1.Enabled is on
//!   luma-hop view <device>     open a Hop window into a device (password prompt on the terminal for now)
//!   luma-hop peers             devices that offer Hop
//!   luma-hop key               this device's Hop public key (hex)
mod auth;
mod grd;
mod host;
mod keys;
mod netwatch;
mod offer;
mod peers;
mod proto;
mod service;
mod tls;
mod transport;
mod viewer;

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
            d.refresh(bus.as_ref()).await;
            for p in d.list() {
                println!("{}\t{}\t{}\t{}", p.device, p.name, p.addrs.iter().map(|a| a.to_string()).collect::<Vec<_>>().join(","), peers::hex(&p.key));
            }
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
    if !stored { eprintln!("luma-hop: no Secret Service; this run's Hop key is in memory only"); }
    let key = Arc::new(key);
    let dir = peers::Directory::default();
    dir.refresh(Some(&bus)).await;
    let state = Arc::new(host::State::default());
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    *state.events.lock().unwrap() = Some(tx);
    let allow = allowed().await;
    let iface = service::Hop { state: state.clone(), dir: dir.clone(), allowed: allow, listening: false };
    if let Err(e) = bus.object_server().at(service::PATH, iface).await { eprintln!("luma-hop: {e}"); return 1; }
    if let Err(e) = bus.request_name(service::NAME).await { eprintln!("luma-hop: {} is taken: {e}", service::NAME); return 1; }
    tokio::spawn(service::pump(bus.clone(), rx));
    tokio::spawn(service::watch_stop(bus.clone(), state.clone()));
    let reload = Arc::new(tokio::sync::Notify::new());
    {
        let (bus, dir, reload) = (bus.clone(), dir.clone(), reload.clone());
        tokio::spawn(async move {
            use futures_util::StreamExt;
            let Ok(rule) = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface("org.projectluma.ConnectSync1")
                .and_then(|b| b.member("HopPeersChanged")).map(|b| b.build()) else { return };
            let Ok(mut s) = zbus::MessageStream::for_match_rule(rule, &bus, None).await else { return };
            let mut tick = tokio::time::interval(std::time::Duration::from_secs(300));
            loop {
                tokio::select! {
                    _ = s.next() => {}, _ = tick.tick() => {},
                    _ = reload.notified() => eprintln!("luma-hop: a device with a key not on the list tried to connect: reading the list again"),
                }
                let before = dir.list();
                dir.refresh(Some(&bus)).await;
                if dir.list() != before {
                    if let Ok(i) = bus.object_server().interface::<_, service::Hop>(service::PATH).await {
                        let _ = service::Hop::peers_changed(i.signal_emitter()).await;
                    }
                }
            }
        });
    }
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
    if !allow {
        eprintln!("luma-hop: incoming Hop is off (Settings › Sync › Hop, org.projectluma.HopAuth1.Enabled)");
        tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {}, _ = wait_allowed() => { return 75; } }
        return 0;
    }
    match grd::start().await {
        Ok(fp) => *state.cert_sha256.lock().unwrap() = fp,
        Err(e) => { eprintln!("luma-hop: RDP host: {e}"); grd::stop().await; return 1; }
    }
    let listener = match transport::listen(transport::PORT).await { Ok(l) => l, Err(e) => { eprintln!("luma-hop: listen: {e}"); grd::stop().await; return 1; } };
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
    if let Ok(i) = bus.object_server().interface::<_, service::Hop>(service::PATH).await {
        i.get_mut().await.listening = true;
        let _ = i.get().await.listening_changed(i.signal_emitter()).await;
    }
    eprintln!("luma-hop: listening on port {} with key {}", transport::PORT, peers::hex(&key.public));
    let acceptor = tokio_rustls::TlsAcceptor::from(tls::server(&key, Arc::new(dir.admit(reload.clone()))));
    let mut off = Box::pin(wait_disallowed());
    let code = loop {
        tokio::select! {
            _ = term.recv() => break 0,
            _ = tokio::signal::ctrl_c() => break 0,
            _ = &mut off => break 0,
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
    for s in state.list() { state.stop(&s.id); }
    withdraw(&bus).await;
    grd::stop().await;
    code
}

/// Connect Sync's answer ("unchanged" when it had nothing new to write), or the error.
async fn publish(bus: &zbus::Connection, public: Vec<u8>) -> String {
    match bus.call_method(Some("org.projectluma.ConnectSync1"), "/org/projectluma/ConnectSync1", Some("org.projectluma.ConnectSync1"),
                          "PublishHopOffer", &(transport::PORT as u32, public)).await {
        Ok(reply) => reply.body().deserialize::<String>().unwrap_or_else(|e| e.to_string()),
        Err(e) => e.to_string(),
    }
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
    use super::window_first;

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
