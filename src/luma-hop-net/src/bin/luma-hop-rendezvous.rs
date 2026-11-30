// SPDX-License-Identifier: Apache-2.0
//! luma-hop-rendezvous --listen [::]:3478 --admit FILE [--relay-ports 40000-40199 | --no-relay] [--relay-rate BYTES]
//! luma-hop-rendezvous --listen [::]:3478 --reflector-only
//! Reflector on the listen port and the next one, sealed-signal mailbox, and relay sessions; or the
//! reflector alone, rate limited and without amplification (`rendezvous::run_reflector`).
use luma_hop_net::rendezvous::{parse_admit_file, run, run_reflector, RvConfig};

#[tokio::main(flavor = "current_thread")]
async fn main() {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).format_timestamp_millis().init();
    let mut listen = "[::]:3478".to_string();
    let mut admit = None;
    let mut ports = (40000u16, 40199u16);
    let mut rate = 4u64 << 20;
    let a: Vec<String> = std::env::args().skip(1).collect();
    let no_relay = a.iter().any(|x| x == "--no-relay");
    let reflector_only = a.iter().any(|x| x == "--reflector-only");
    let a: Vec<String> = a.into_iter().filter(|x| x != "--reflector-only").filter(|x| {
        if x == "--no-relay" {
            ports = (0, 0);
            false
        } else {
            true
        }
    }).collect();
    for w in a.chunks(2) {
        match (w[0].as_str(), w.get(1)) {
            ("--listen", Some(v)) => listen = v.clone(),
            ("--admit", Some(v)) => admit = Some(v.clone()),
            ("--relay-ports", Some(v)) => {
                let (lo, hi) = v.split_once('-').expect("--relay-ports LO-HI");
                ports = (lo.parse().expect("port"), hi.parse().expect("port"));
            }
            ("--relay-rate", Some(v)) => rate = v.parse().expect("bytes a second"),
            _ => {
                eprintln!("usage: luma-hop-rendezvous --listen ADDR (--reflector-only | --admit FILE [--relay-ports LO-HI | --no-relay] [--relay-rate BYTES])");
                std::process::exit(2);
            }
        }
    }
    if reflector_only {
        if let Err(e) = run_reflector(listen.parse().expect("--listen")).await {
            eprintln!("luma-hop-rendezvous: {e}");
            std::process::exit(1);
        }
        return;
    }
    let admit = admit.unwrap_or_else(|| {
        eprintln!("--admit FILE is required");
        std::process::exit(2)
    });
    let text = std::fs::read_to_string(&admit).expect("admit file");
    if no_relay {
        ports = (0, 0);
    }
    let cfg = RvConfig { listen: listen.parse().expect("--listen"), admit: parse_admit_file(&text), relay_ports: ports, relay_rate: rate };
    if let Err(e) = run(cfg).await {
        eprintln!("luma-hop-rendezvous: {e}");
        std::process::exit(1);
    }
}
