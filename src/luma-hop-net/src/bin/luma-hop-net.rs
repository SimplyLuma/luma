// SPDX-License-Identifier: Apache-2.0
//! luma-hop-net: run a node, dial a device, or forward a local port to one (Hop H1's tunnel transport).
//!
//!   luma-hop-net key     --key PATH
//!   luma-hop-net serve   --key PATH --trust FILE [--reflector HOST:PORT|off] [--account HEX] [--port N]
//!                        [--signal-in PATH --signal-out PATH] [--rendezvous HOST:PORT]
//!                        [--forward HOST:PORT|unix:PATH] [--no-port-mapping] [--no-relay] [--no-direct]
//!   luma-hop-net dial    ... --peer HEX [--pings N] [--watch SECONDS]
//!   luma-hop-net forward ... --peer HEX --listen 127.0.0.1:PORT [--status PATH]
//!   luma-hop-net local   ...
//!
//! Streams start with one byte: `e` echo (latency probes), `f` forward to the serve side's --forward
//! target. Without --rendezvous, the reflector (default luma_hop_net::DEFAULT_REFLECTOR) gives the public
//! address and signals travel as hex lines: written to --signal-out, read from --signal-in (files, FIFOs,
//! /dev/stdin, /dev/stdout; whatever carries them, like an SSH session). The trust file lists the account's device transport keys, one hex key a line; it is read again
//! on every check, so a device removed from it is refused from the next connection on.
use luma_hop_net::{Config, Conn, Identity, Node, PeerKey, Trust};
use std::collections::HashMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;

struct Args {
    cmd: String,
    opts: HashMap<String, String>,
    flags: Vec<String>,
}

fn args() -> Args {
    let mut it = std::env::args().skip(1);
    let cmd = it.next().unwrap_or_default();
    let mut opts = HashMap::new();
    let mut flags = Vec::new();
    let rest: Vec<String> = it.collect();
    let mut i = 0;
    while i < rest.len() {
        let a = rest[i].trim_start_matches("--").to_string();
        if a.starts_with("no-") {
            flags.push(a);
        } else if i + 1 < rest.len() {
            opts.insert(a, rest[i + 1].clone());
            i += 1;
        }
        i += 1;
    }
    Args { cmd, opts, flags }
}

fn die(msg: &str) -> ! {
    eprintln!("luma-hop-net: {msg}");
    std::process::exit(2)
}

fn trust_from(path: Option<PathBuf>) -> Trust {
    Arc::new(move |k: &PeerKey| {
        let Some(p) = &path else { return false };
        std::fs::read_to_string(p).map(|t| t.lines().any(|l| PeerKey::from_hex(l) == Some(*k))).unwrap_or(false)
    })
}

async fn node(a: &Args) -> Node {
    let key = PathBuf::from(a.opts.get("key").cloned().unwrap_or_else(|| die("--key is required")));
    let id = Identity::load_or_create(&key).unwrap_or_else(|e| die(&format!("key: {e}")));
    let mut cfg = Config::default();
    cfg.port = a.opts.get("port").and_then(|p| p.parse().ok()).unwrap_or(0);
    cfg.rendezvous = a.opts.get("rendezvous").map(|r| {
        use std::net::ToSocketAddrs;
        r.to_socket_addrs().ok().and_then(|mut x| x.next()).unwrap_or_else(|| die("bad --rendezvous"))
    });
    if let Some(acct) = a.opts.get("account") {
        cfg.account = hex::decode(acct).ok().and_then(|v| v.try_into().ok()).unwrap_or_else(|| die("--account is 32 bytes of hex"));
    }
    match a.opts.get("reflector").map(String::as_str) {
        Some("off") => cfg.reflector = None,
        Some(r) => cfg.reflector = Some(r.to_string()),
        None => {}
    }
    cfg.port_mapping = !a.flags.iter().any(|f| f == "no-port-mapping");
    cfg.relay = !a.flags.iter().any(|f| f == "no-relay");
    cfg.direct = !a.flags.iter().any(|f| f == "no-direct");
    let trust = trust_from(a.opts.get("trust").map(PathBuf::from));
    let n = Node::bind(id, trust, cfg).await.unwrap_or_else(|e| die(&format!("bind: {e}")));
    if let Some(out) = a.opts.get("signal-out").cloned() {
        let mut rx = n.signal_channel();
        tokio::task::spawn_blocking(move || {
            use std::io::Write;
            let mut f = std::fs::OpenOptions::new().write(true).open(&out).unwrap_or_else(|e| die(&format!("--signal-out: {e}")));
            while let Some((_, sig)) = rx.blocking_recv() {
                if writeln!(f, "{}", hex::encode(sig)).and_then(|_| f.flush()).is_err() {
                    return;
                }
            }
        });
    }
    if let Some(inp) = a.opts.get("signal-in").cloned() {
        let n2 = n.clone();
        tokio::task::spawn_blocking(move || {
            use std::io::BufRead;
            let f = std::fs::File::open(&inp).unwrap_or_else(|e| die(&format!("--signal-in: {e}")));
            for line in std::io::BufReader::new(f).lines() {
                let Ok(line) = line else { return };
                if let Ok(sig) = hex::decode(line.trim()) {
                    n2.handle_signal(&sig);
                }
            }
        });
    }
    n
}

fn peer(a: &Args) -> PeerKey {
    a.opts.get("peer").and_then(|p| PeerKey::from_hex(p)).unwrap_or_else(|| die("--peer HEX is required"))
}

async fn serve_conn(c: Conn, forward: Option<String>) {
    eprintln!("accepted {} in {:.1} ms: {}", c.peer, c.setup.as_secs_f64() * 1000.0, serde_json::to_string(&c.route()).unwrap_or_default());
    while let Ok((mut send, mut recv)) = c.conn.accept_bi().await {
        let forward = forward.clone();
        tokio::spawn(async move {
            let mut kind = [0u8; 1];
            if recv.read_exact(&mut kind).await.is_err() {
                return;
            }
            match (kind[0], forward) {
                (b'e', _) => {
                    let mut buf = vec![0u8; 65536];
                    while let Ok(Some(n)) = recv.read(&mut buf).await {
                        if send.write_all(&buf[..n]).await.is_err() {
                            break;
                        }
                    }
                    let _ = send.finish();
                }
                (b'f', Some(target)) => {
                    if let Some(path) = target.strip_prefix("unix:") {
                        if let Ok(s) = tokio::net::UnixStream::connect(path).await {
                            splice(s, send, recv).await;
                        }
                    } else if let Ok(s) = tokio::net::TcpStream::connect(&target).await {
                        let _ = s.set_nodelay(true);
                        splice(s, send, recv).await;
                    }
                }
                _ => {
                    let _ = send.reset(1u32.into());
                }
            }
        });
    }
}

async fn splice<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(s: S, mut send: quinn::SendStream, mut recv: quinn::RecvStream) {
    let (mut r, mut w) = tokio::io::split(s);
    let up = async {
        let _ = tokio::io::copy(&mut recv, &mut w).await;
        let _ = w.shutdown().await;
    };
    let down = async {
        let _ = tokio::io::copy(&mut r, &mut send).await;
        let _ = send.finish();
    };
    tokio::join!(up, down);
}

async fn pings(c: &Conn, n: usize) -> Vec<f64> {
    let Ok((mut send, mut recv)) = c.conn.open_bi().await else { return vec![] };
    if send.write_all(b"e").await.is_err() {
        return vec![];
    }
    let mut out = Vec::new();
    let mut buf = [0u8; 8];
    for i in 0..n {
        let t = Instant::now();
        if send.write_all(&(i as u64).to_be_bytes()).await.is_err() || recv.read_exact(&mut buf).await.is_err() {
            break;
        }
        out.push(t.elapsed().as_secs_f64() * 1000.0);
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    out
}

fn stats(v: &[f64]) -> serde_json::Value {
    if v.is_empty() {
        return serde_json::Value::Null;
    }
    let mut s = v.to_vec();
    s.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let med = s[s.len() / 2];
    let p95 = s[(s.len() * 95 / 100).min(s.len() - 1)];
    serde_json::json!({"n": s.len(), "min_ms": s[0], "median_ms": med, "p95_ms": p95, "max_ms": s[s.len()-1]})
}

#[tokio::main]
async fn main() {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).format_timestamp_millis().init();
    let a = args();
    match a.cmd.as_str() {
        "key" => {
            let key = PathBuf::from(a.opts.get("key").cloned().unwrap_or_else(|| die("--key is required")));
            println!("{}", Identity::load_or_create(&key).unwrap_or_else(|e| die(&e.to_string())).public().to_hex());
        }
        "local" => {
            let n = node(&a).await;
            tokio::time::sleep(Duration::from_millis(2500)).await;
            println!("{}", serde_json::to_string_pretty(&n.local()).unwrap());
        }
        "serve" => {
            let n = node(&a).await;
            eprintln!("serving as {} on port {}", n.key().to_hex(), n.local().port);
            let forward = a.opts.get("forward").cloned();
            while let Some(c) = n.accept().await {
                tokio::spawn(serve_conn(c, forward.clone()));
            }
        }
        "dial" => {
            let n = node(&a).await;
            let p = peer(&a);
            // Let the reflector answer so the offer carries the public address.
            tokio::time::sleep(Duration::from_millis(a.opts.get("settle-ms").and_then(|s| s.parse().ok()).unwrap_or(600))).await;
            let t = Instant::now();
            let c = match n.connect(p).await {
                Ok(c) => c,
                Err(e) => {
                    let why = luma_hop_net::unreachable(&e);
                    let message = match why {
                        Some(luma_hop_net::Unreachable::NoDirectRoute) => format!("Can't reach {} directly from this network.", &p.to_hex()[..8]),
                        Some(luma_hop_net::Unreachable::NoAnswer) => format!("{} didn't answer.", &p.to_hex()[..8]),
                        None => e.to_string(),
                    };
                    println!("{}", serde_json::json!({"ok": false, "unreachable": why, "error": message, "after_ms": t.elapsed().as_secs_f64()*1000.0, "local": n.local()}));
                    std::process::exit(1);
                }
            };
            let count = a.opts.get("pings").and_then(|s| s.parse().ok()).unwrap_or(20);
            let rtts = pings(&c, count).await;
            println!("{}", serde_json::json!({"ok": true, "setup_ms": c.setup.as_secs_f64()*1000.0, "route": c.route(), "rtt": stats(&rtts), "local": n.local()}));
            let watch: u64 = a.opts.get("watch").and_then(|s| s.parse().ok()).unwrap_or(0);
            if watch > 0 {
                // One echo stream kept busy; each second print the route and the probe RTT.
                let Ok((mut send, mut recv)) = c.conn.open_bi().await else { return };
                let _ = send.write_all(b"e").await;
                let end = Instant::now() + Duration::from_secs(watch);
                let mut buf = [0u8; 8];
                while Instant::now() < end {
                    let t = Instant::now();
                    let ok = send.write_all(&[0u8; 8]).await.is_ok() && tokio::time::timeout(Duration::from_secs(10), recv.read_exact(&mut buf)).await.map(|r| r.is_ok()).unwrap_or(false);
                    let r = c.route();
                    println!("{}", serde_json::json!({"t_s": (Instant::now() + Duration::from_secs(watch) - end).as_secs_f64(), "echo_ok": ok, "echo_ms": t.elapsed().as_secs_f64()*1000.0, "route": r.as_ref().map(|r| r.route), "remote": r.as_ref().map(|r| r.remote), "quic_rtt_ms": r.as_ref().map(|r| r.quic_rtt_ms)}));
                    tokio::time::sleep(Duration::from_millis(1000)).await;
                }
            }
            // The --signal-in reader blocks in a read; don't wait for it.
            std::process::exit(0);
        }
        "forward" => {
            let n = node(&a).await;
            let p = peer(&a);
            let listen: SocketAddr = a.opts.get("listen").and_then(|l| l.parse().ok()).unwrap_or_else(|| die("--listen 127.0.0.1:PORT is required"));
            if !listen.ip().is_loopback() {
                die("--listen must be a loopback address");
            }
            let l = tokio::net::TcpListener::bind(listen).await.unwrap_or_else(|e| die(&e.to_string()));
            let status = a.opts.get("status").map(PathBuf::from);
            let n2 = n.clone();
            tokio::spawn(async move {
                loop {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                    if let Some(path) = &status {
                        let tmp = path.with_extension("tmp");
                        let body = serde_json::to_vec(&n2.routes()).unwrap_or_default();
                        if std::fs::write(&tmp, body).is_ok() {
                            let _ = std::fs::rename(&tmp, path);
                        }
                    }
                }
            });
            eprintln!("forwarding {listen} to {p}");
            loop {
                let Ok((tcp, _)) = l.accept().await else { continue };
                let _ = tcp.set_nodelay(true);
                let n = n.clone();
                tokio::spawn(async move {
                    let c = match n.connect(p).await {
                        Ok(c) => c,
                        Err(e) => return eprintln!("connect: {e}"),
                    };
                    let Ok((mut send, recv)) = c.conn.open_bi().await else { return };
                    if send.write_all(b"f").await.is_ok() {
                        splice(tcp, send, recv).await;
                    }
                });
            }
        }
        _ => die("usage: luma-hop-net key|local|serve|dial|forward --key PATH [options]"),
    }
}
