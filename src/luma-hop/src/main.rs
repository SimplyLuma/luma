// SPDX-License-Identifier: Apache-2.0
//! luma-hop: remote access to a person's own Luma devices.
//!
//!   luma-hop daemon            session service: org.projectluma.Hop1; serves Hop while allow-incoming is on
//!   luma-hop view <device>     open a Hop window into a device (password prompt on the terminal for now)
//!   luma-hop peers             devices that offer Hop
//!   luma-hop key               this device's Hop public key (hex)
mod grd;
mod host;
mod keys;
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

async fn allowed() -> bool {
    if std::env::var_os("LUMA_HOP_ALLOW").is_some_and(|v| v == "1") { return true; }
    tokio::process::Command::new("gsettings").args(["get", "org.projectluma.hop", "allow-incoming"]).output().await
        .map(|o| String::from_utf8_lossy(&o.stdout).trim() == "true").unwrap_or(false)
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
    {
        let (bus, dir) = (bus.clone(), dir.clone());
        tokio::spawn(async move {
            use futures_util::StreamExt;
            let Ok(rule) = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface("org.projectluma.ConnectSync1")
                .and_then(|b| b.member("HopPeersChanged")).map(|b| b.build()) else { return };
            let Ok(mut s) = zbus::MessageStream::for_match_rule(rule, &bus, None).await else { return };
            let mut tick = tokio::time::interval(std::time::Duration::from_secs(300));
            loop {
                tokio::select! { _ = s.next() => {}, _ = tick.tick() => {} }
                dir.refresh(Some(&bus)).await;
            }
        });
    }
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
    if !allow {
        eprintln!("luma-hop: incoming Hop is off (org.projectluma.hop allow-incoming)");
        tokio::select! { _ = term.recv() => {}, _ = tokio::signal::ctrl_c() => {}, _ = wait_allowed() => { return 75; } }
        return 0;
    }
    match grd::start().await {
        Ok(fp) => *state.cert_sha256.lock().unwrap() = fp,
        Err(e) => { eprintln!("luma-hop: RDP host: {e}"); grd::stop().await; return 1; }
    }
    let listener = match transport::listen(transport::PORT).await { Ok(l) => l, Err(e) => { eprintln!("luma-hop: listen: {e}"); grd::stop().await; return 1; } };
    publish(&bus, &key).await;
    if let Ok(i) = bus.object_server().interface::<_, service::Hop>(service::PATH).await {
        i.get_mut().await.listening = true;
        let _ = i.get().await.listening_changed(i.signal_emitter()).await;
    }
    eprintln!("luma-hop: listening on port {} with key {}", transport::PORT, peers::hex(&key.public));
    let d2 = dir.clone();
    let acceptor = tokio_rustls::TlsAcceptor::from(tls::server(&key, Arc::new(move |k| d2.by_key(k).is_some())));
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
                let (acceptor, dir, state, bus) = (acceptor.clone(), dir.clone(), state.clone(), bus.clone());
                tokio::spawn(async move {
                    let Ok(Ok(tls)) = tokio::time::timeout(std::time::Duration::from_secs(10), acceptor.accept(tcp)).await else {
                        host::audit(&format!("refused a handshake from {addr}"));
                        return;
                    };
                    let Some(peer) = tls::peer_key(tls.get_ref().1.peer_certificates()).and_then(|k| dir.by_key(&k)) else { return };
                    let rtt: Box<dyn Fn() -> Option<f64> + Send + Sync> = Box::new(move || transport::tcp_rtt(fd));
                    host::serve(state, Some(bus), peer, transport::Route::Local, tls, Some(rtt)).await;
                });
            }
        }
    };
    for s in state.list() { state.stop(&s.id); }
    withdraw(&bus).await;
    grd::stop().await;
    code
}

async fn publish(bus: &zbus::Connection, key: &keys::DeviceKey) {
    let _ = bus.call_method(Some("org.projectluma.ConnectSync1"), "/org/projectluma/ConnectSync1", Some("org.projectluma.ConnectSync1"),
                            "PublishHopOffer", &(transport::PORT as u32, key.public.to_vec())).await;
}
async fn withdraw(bus: &zbus::Connection) {
    let _ = bus.call_method(Some("org.projectluma.ConnectSync1"), "/org/projectluma/ConnectSync1", Some("org.projectluma.ConnectSync1"),
                            "WithdrawHopOffer", &()).await;
}

async fn watch(want: bool) {
    loop {
        tokio::time::sleep(std::time::Duration::from_secs(2)).await;
        if allowed().await == want { return; }
    }
}
async fn wait_allowed() { watch(true).await }
async fn wait_disallowed() { watch(false).await }
