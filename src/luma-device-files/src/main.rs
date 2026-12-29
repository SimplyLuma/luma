// SPDX-License-Identifier: Apache-2.0
//! Proof: `serve` shows one folder to the account's devices, `mount` shows it here. Who is in the account comes from
//! Connect Sync's HopPeers answer (`--members FILE`, read again when it changes).
mod client;
#[allow(dead_code)] // the daemon that feeds it comes with step 5
mod drives;
mod fault;
mod fs;
mod grants;
mod jail;
mod keep;
mod proto;
mod save;
mod server;
mod service;

use luma_hop_net::{Config, Identity, Node, PeerKey};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

type Members = Arc<Mutex<HashMap<PeerKey, serde_json::Value>>>;

fn base64(s: &str) -> Option<Vec<u8>> {
    let (mut out, mut acc, mut bits) = (vec![], 0u32, 0);
    for c in s.bytes().filter(|c| *c != b'=') {
        let v = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".iter().position(|x| *x == match c { b'-' => b'+', b'_' => b'/', c => c })? as u32;
        acc = acc << 6 | v; bits += 6;
        if bits >= 8 { bits -= 8; out.push((acc >> bits) as u8); acc &= (1 << bits) - 1; }
    }
    Some(out)
}

fn read_members(file: &std::path::Path) -> Option<HashMap<PeerKey, serde_json::Value>> {
    let list: Vec<serde_json::Value> = serde_json::from_slice(&std::fs::read(file).ok()?).ok()?;
    Some(list.into_iter().filter_map(|v| Some((PeerKey(base64(v["key"].as_str()?)?.try_into().ok()?), v))).collect())
}

fn members(file: PathBuf) -> Members {
    let m: Members = Arc::new(Mutex::new(read_members(&file).unwrap_or_default()));
    let out = m.clone();
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(500));
        // An answer that can't be read says nothing; the list stays.
        if let Some(new) = read_members(&file) { *m.lock().unwrap() = new; }
    });
    out
}

/// Whatever goes wrong in this process, it can touch only the served folder.
fn confine(root: &std::path::Path, own: Option<&std::path::Path>, media: &[PathBuf], also: &[&std::path::Path]) -> Result<bool, landlock::RulesetError> {
    use landlock::*;
    let abi = ABI::V5;
    let mut r = Ruleset::default().handle_access(AccessFs::from_all(abi))?.create()?;
    if let Ok(fd) = PathFd::new(root) { r = r.add_rule(PathBeneath::new(fd, AccessFs::from_all(abi) & !AccessFs::Execute))?; }
    if let Some(fd) = own.and_then(|p| PathFd::new(p).ok()) { r = r.add_rule(PathBeneath::new(fd, AccessFs::from_all(abi) & !AccessFs::Execute))?; }
    for p in media { if let Ok(fd) = PathFd::new(p) { r = r.add_rule(PathBeneath::new(fd, AccessFs::from_all(abi) & !AccessFs::Execute))?; } }
    for p in also { if let Ok(fd) = PathFd::new(p) { r = r.add_rule(PathBeneath::new(fd, AccessFs::from_read(abi)))?; } }
    #[cfg(feature = "faults")]
    if let Some(fd) = std::env::var("LUMA_FAULT").ok().and_then(|v| PathFd::new(v.split_once(':')?.1).ok()) { r = r.add_rule(PathBeneath::new(fd, AccessFs::from_all(abi)))?; }
    Ok(r.restrict_self()?.ruleset != RulesetStatus::NotEnforced)
}

/// luma-hop-auth's check comes with the service that has its group. Until then nobody's password is right, except the
/// one a test names, in a build for tests.
fn checker(test: Option<String>) -> server::Check {
    Arc::new(move |p: &[u8]| {
        if let (true, Some(t)) = (cfg!(feature = "faults"), &test) { return Ok(t.as_bytes() == p); }
        Err(std::io::Error::new(std::io::ErrorKind::Unsupported, "luma-hop-auth isn't connected yet"))
    })
}

/// This start of the computer. `--start` for tests.
fn this_start(given: Option<String>) -> u64 {
    let s = given.or_else(|| std::fs::read_to_string("/proc/sys/kernel/random/boot_id").ok()).unwrap_or_default();
    save::sum(s.trim().as_bytes())
}

fn main() -> std::io::Result<()> {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info,luma_hop_net=warn,quinn=error")).init();
    let args: Vec<String> = std::env::args().collect();
    let opt = |n: &str| args.iter().position(|a| a == n).and_then(|i| args.get(i + 1)).cloned();
    let need = |n: &str| opt(n).unwrap_or_else(|| { eprintln!("needs {n}"); std::process::exit(2) });
    let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(opt("--threads").and_then(|s| s.parse().ok()).unwrap_or(2)).enable_all().build()?;
    let id = || Identity::load_or_create(&PathBuf::from(need("--key")));
    let cfg = |port: u16| Config { port, reflector: opt("--reflector"), port_mapping: false, relay: false, alpn: proto::ALPN.to_vec(), transport: proto::transport, ..Default::default() };
    match args.get(1).map(String::as_str) {
        Some("key") => { use std::io::Write; writeln!(std::io::stdout(), "{}", id()?.public().to_hex()) }
        Some("undo") => {
            let since = opt("--minutes").and_then(|m| m.parse::<u64>().ok()).map_or(0, |m| keep::now() - m * 60_000);
            println!("{}", serde_json::to_string(&keep::undo(&PathBuf::from(need("--root")), since, opt("--device").as_deref(), args.iter().any(|a| a == "--look"))?)?);
            Ok(())
        }
        Some("serve") => {
            let (id, root, file) = (id()?, PathBuf::from(need("--root")), PathBuf::from(need("--members")));
            let m = members(file.clone());
            let ok: server::Allowed = Arc::new(move |k| m.lock().unwrap().contains_key(k));
            // Never open by an oversight: without grants it has to be said.
            let grants = match opt("--grants") {
                None if args.iter().any(|a| a == "--members-suffice") => None,
                None => { eprintln!("needs --grants FILE"); std::process::exit(2) }
                Some(g) => { std::fs::create_dir_all(PathBuf::from(&g).parent().unwrap())?; Some((Arc::new(grants::Grants::open(g.into())), checker(opt("--test-password")))) }
            };
            let also = grants.as_ref().map(|_| PathBuf::from(need("--grants")).parent().unwrap().to_path_buf());
            let s = server::Server::new(need("--name"), ok.clone(), grants);
            let brake = opt("--brake").and_then(|s| s.parse().ok()).unwrap_or(500);
            if let Some(f) = opt("--drives") {
                // Until the daemon that feeds `drives::Book` is there: the list from a file, looked at twice a second.
                let read = move || -> Option<Vec<(String, PathBuf)>> { Some(serde_json::from_slice::<Vec<serde_json::Value>>(&std::fs::read(&f).ok()?).ok()?.iter().filter_map(|v| Some((v["name"].as_str()?.to_string(), v["path"].as_str()?.into()))).collect()) };
                // `--home`: `root` is the person's folder and the disks stand beside what is in it.
                if args.iter().any(|a| a == "--home") { s.add(save::Volume::new(&root, String::new(), brake)?); }
                s.drives(&read().unwrap_or_default(), brake);
                let s = s.clone();
                let about = { let f = opt("--drives").unwrap(); move || -> Option<Vec<proto::DriveInfo>> { Some(serde_json::from_slice::<Vec<serde_json::Value>>(&std::fs::read(&f).ok()?).ok()?.iter().map(|v| { let t = |k: &str| v[k].as_str().unwrap_or("").to_string(); proto::DriveInfo { name: t("name"), kind: t("kind"), note: t("note"), ..Default::default() } }).collect()) } };
                if let Some(a) = about() { s.about(a); }
                std::thread::spawn(move || loop { std::thread::sleep(Duration::from_millis(500)); if let Some(l) = read() { let l: Vec<_> = l.into_iter().filter(|(_, p)| !p.as_os_str().is_empty()).collect(); s.drives(&l, brake); } if let Some(a) = about() { s.about(a); } });
            } else { s.add(save::Volume::new(&root, String::new(), brake)?); }
            // With `--drives`, `root` is the folder in which disks are mounted: one plugged in later is a new mount, which a
            // rule for the old one doesn't cover.
            // The threads of the runtime are made after this and inherit it.
            let media: Vec<PathBuf> = opt("--media").iter().flat_map(|m| m.split(',')).map(PathBuf::from).collect();
            match confine(&root, also.as_deref(), &media, &[file.parent().unwrap(), std::path::Path::new("/proc"), std::path::Path::new("/etc"), std::path::Path::new("/dev/null"), std::path::Path::new("/sys/dev/block")]) {
                Ok(true) => log::info!("confined to {}", root.display()), r => log::warn!("NOT confined: {r:?}") }
            let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?;
            rt.block_on(async move {
                let node = Node::bind(id, ok, cfg(need("--port").parse().unwrap())).await?;
                log::info!("serving {} on udp {}", root.display(), node.local().port);
                s.run(node).await;
                Ok(())
            })
        }
        Some("service") => {
            let m = members(PathBuf::from(need("--members")));
            rt.block_on(service::run(id()?, m, PathBuf::from(need("--place")), opt("--patience").and_then(|s| s.parse().ok()).unwrap_or(120), this_start(opt("--start"))))
        }
        // Taken back, from Settings here or by Stop: in force at the next request of a program that is serving.
        Some("revoke") => grants::Grants::open(need("--grants").into()).revoke(&need("--key-of")),
        Some(what @ ("mount" | "knock")) => {
            let m = members(PathBuf::from(need("--members")));
            let want = need("--device");
            let (peer, addr) = { let m = m.lock().unwrap();
                let Some((k, v)) = m.iter().find(|(_, v)| v["device"] == want.as_str() || v["name"] == want.as_str()) else { eprintln!("{want} is not one of your devices"); std::process::exit(1) };
                (*k, v["addresses"][0].as_str().and_then(|a| Some(std::net::SocketAddr::new(a.parse().ok()?, v["port"].as_u64()? as u16)))) };
            let ok: luma_hop_net::Trust = Arc::new(move |k: &PeerKey| m.lock().unwrap().contains_key(k));
            let node = rt.block_on(Node::bind(id()?, ok, cfg(0)))?;
            let patience = Duration::from_secs(opt("--patience").and_then(|s| s.parse().ok()).unwrap_or(120));
            let link = { let _g = rt.enter(); client::Link::new(node, peer, addr, patience, this_start(opt("--start"))) };
            if what == "knock" { // the other device's password on standard input, or `--confirmed`
                let p = if args.iter().any(|a| a == "--confirmed") { None } else { let mut l = String::new(); std::io::stdin().read_line(&mut l)?; Some(l.trim_end_matches('\n').as_bytes().to_vec()) };
                println!("{:?}", rt.block_on(link.knock(p))?);
                return Ok(());
            }
            if let Some(path) = opt("--read") { // how fast without the mount, for measuring
                let r: client::Res<(u64, f64)> = rt.block_on(async {
                    let a = link.stat(path.clone().into_bytes()).await?;
                    let r = client::Reader::new(link.clone(), client::Source { path: path.into_bytes(), dev: a.dev, ino: a.ino, save: None }, 0);
                    let (mut at, t) = (0, std::time::Instant::now());
                    while at < a.size { at += r.read(at, 1 << 20).await?.len() as u64; }
                    Ok((at, t.elapsed().as_secs_f64()))
                });
                return r.map(|(n, t)| println!("{:.0} MB/s", n as f64 / 1e6 / t)).map_err(std::io::Error::from_raw_os_error);
            }
            let f = fs::Fs::new(link, rt.handle().clone());
            let shared = f.shared();
            use fuser::MountOption::*;
            let mut s = fuser::Session::new(f, need("--at"), &[FSName("luma-device".into()), Subtype("luma-device".into()), NoSuid, NoDev, DefaultPermissions])?;
            rt.spawn(fs::watch(shared, s.notifier()));
            s.run()
        }
        _ => { eprintln!("luma-device-files key|serve|service|mount|knock|revoke|undo"); std::process::exit(2) }
    }
}
