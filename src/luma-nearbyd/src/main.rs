// SPDX-License-Identifier: Apache-2.0
//! luma-nearbyd: nearby trust, discovery and sessions for Hand and Beam (ADR-059, ADR-060).
//! Run as `luma-nearbyd` (the service) or as `luma-nearby <command>` (the client).

mod beam;
mod cli;
mod connect;
mod core;
mod dbus;
mod discovery;
mod keys;
mod net;
mod pairing;
mod proto;
mod secret;
mod settings;
mod store;
mod token;
mod trust;

fn main() {
    let argv0 = std::env::args().next().unwrap_or_default();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let as_client = argv0.rsplit('/').next() == Some("luma-nearby");
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("tokio runtime");
    let code = if as_client || args.first().map(|a| a != "--service").unwrap_or(false) {
        rt.block_on(cli::run(args))
    } else {
        rt.block_on(service())
    };
    std::process::exit(code);
}

async fn service() -> i32 {
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    let core = match core::Core::start(tx).await {
        Ok(c) => c,
        Err(e) => {
            eprintln!("luma-nearbyd: cannot start: {e}");
            return 1;
        }
    };
    let conn = match dbus::serve(core.clone(), rx).await {
        Ok(c) => c,
        Err(e) => {
            eprintln!("luma-nearbyd: D-Bus: {e}");
            return 1;
        }
    };
    eprintln!("luma-nearbyd: serving {} on UDP {}", core.state.lock().await.keys.id(), core.port());
    if let Err(e) = beam::service::serve(core.clone(), conn.clone()).await {
        eprintln!("luma-nearbyd: Beam1: {e}");
        return 1;
    }
    tokio::spawn(connect::run(core.clone(), conn.clone()));
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).expect("SIGTERM");
    tokio::select! {
        _ = term.recv() => {}
        _ = tokio::signal::ctrl_c() => {}
    }
    connect::withdraw(&conn).await;
    core.endpoint.close(0u32.into(), b"bye");
    0
}
