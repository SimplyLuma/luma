// SPDX-License-Identifier: Apache-2.0
//! `luma-nearby`: the command-line client of org.projectluma.Nearby1 (docs/beam/api.md §7).

use std::collections::HashMap;

use futures_util::StreamExt;
use zbus::zvariant::OwnedValue;

#[zbus::proxy(interface = "org.projectluma.Nearby1", default_service = "org.projectluma.Nearby1", default_path = "/org/projectluma/Nearby1")]
trait Nearby {
    #[zbus(property)]
    fn reach(&self) -> zbus::Result<String>;
    #[zbus(property)]
    fn device(&self) -> zbus::Result<HashMap<String, OwnedValue>>;
    fn set_reach(&self, reach: &str) -> zbus::Result<()>;
    fn set_device_name(&self, name: &str) -> zbus::Result<()>;
    fn start_discovery(&self, options: HashMap<String, OwnedValue>) -> zbus::Result<()>;
    fn get_devices(&self) -> zbus::Result<Vec<HashMap<String, OwnedValue>>>;
    fn get_trusted(&self) -> zbus::Result<Vec<HashMap<String, OwnedValue>>>;
    fn start_pairing(&self, device_id: &str) -> zbus::Result<String>;
    fn submit_pairing_code(&self, pairing_id: &str, code: &str) -> zbus::Result<()>;
    fn trust(&self, device_id: &str, r#as: &str, options: HashMap<String, OwnedValue>) -> zbus::Result<()>;
    fn forget(&self, device_id: &str) -> zbus::Result<()>;
    fn block(&self, device_id: &str) -> zbus::Result<()>;
    #[zbus(signal)]
    fn pairing_code_shown(&self, pairing_id: String, peer: HashMap<String, OwnedValue>, code: String) -> zbus::Result<()>;
    #[zbus(signal)]
    fn pairing_finished(&self, pairing_id: String, outcome: String, device_id: String) -> zbus::Result<()>;
}

fn s(d: &HashMap<String, OwnedValue>, k: &str) -> String {
    d.get(k).and_then(|v| String::try_from(v.try_clone().ok()?).ok()).unwrap_or_default()
}

fn b(d: &HashMap<String, OwnedValue>, k: &str) -> bool {
    d.get(k).and_then(|v| bool::try_from(v).ok()).unwrap_or(false)
}

fn print_devices(list: &[HashMap<String, OwnedValue>]) {
    for d in list {
        println!("{}\t{}\t{}\t{}\t{}", s(d, "id"), s(d, "trust"), if b(d, "verified") { "verified" } else { "unverified" }, s(d, "kind"), s(d, "name"));
    }
}

const USAGE: &str = "usage: luma-nearby status | devices [SECONDS] | trusted | reach nobody|my-devices|contacts|everyone | name NAME
       | pair DEVICE (reads the code from stdin) | show-codes | trust DEVICE device|contact | forget DEVICE | block DEVICE
       | screens [SECONDS] | probe SCREEN | cast SCREEN MODE [ROUTE|-] [KEY=VALUE...] | code SESSION CODE | stop SESSION
       | receiver on|off|room-mode on|off|code on|off|new-code | requests | respond REQUEST allow|allow-always|deny|block";

pub async fn run(args: Vec<String>) -> i32 {
    match run_inner(&args).await {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("luma-nearby: {e}");
            1
        }
    }
}

async fn run_inner(args: &[String]) -> Result<(), String> {
    let cmd = args.first().map(String::as_str).unwrap_or("status");
    if cmd == "help" || cmd == "--help" {
        println!("{USAGE}");
        return Ok(());
    }
    let conn = zbus::Connection::session().await.map_err(|e| format!("no session bus: {e}"))?;
    let p = NearbyProxy::new(&conn).await.map_err(|e| e.to_string())?;
    let arg = |i: usize| args.get(i).cloned().ok_or_else(|| USAGE.to_string());
    let e = |e: zbus::Error| e.to_string();
    match cmd {
        "status" => {
            let d = p.device().await.map_err(e)?;
            println!("{}\t{}\t{}\treach {}", s(&d, "id"), s(&d, "kind"), s(&d, "name"), p.reach().await.map_err(e)?);
        }
        "devices" => {
            let secs: u64 = args.get(1).and_then(|s| s.parse().ok()).unwrap_or(3);
            p.start_discovery(HashMap::new()).await.map_err(e)?;
            tokio::time::sleep(std::time::Duration::from_secs(secs)).await;
            print_devices(&p.get_devices().await.map_err(e)?);
        }
        "trusted" => print_devices(&p.get_trusted().await.map_err(e)?),
        "reach" => p.set_reach(&arg(1)?).await.map_err(e)?,
        "name" => p.set_device_name(&arg(1)?).await.map_err(e)?,
        "pair" => {
            p.start_discovery(HashMap::new()).await.map_err(e)?;
            tokio::time::sleep(std::time::Duration::from_secs(2)).await;
            let mut finished = p.receive_pairing_finished().await.map_err(e)?;
            let id = p.start_pairing(&arg(1)?).await.map_err(e)?;
            loop {
                eprint!("code shown on the other device: ");
                let mut line = String::new();
                std::io::stdin().read_line(&mut line).map_err(|e| e.to_string())?;
                p.submit_pairing_code(&id, line.trim()).await.map_err(e)?;
                while let Some(sig) = finished.next().await {
                    let a = sig.args().map_err(e)?;
                    if a.pairing_id != id {
                        continue;
                    }
                    println!("{}", a.outcome);
                    if a.outcome == "wrong-code" && a.device_id.is_empty() {
                        break;
                    }
                    return if a.outcome == "paired" { Ok(()) } else { Err(a.outcome.clone()) };
                }
            }
        }
        "show-codes" => {
            let mut shown = p.receive_pairing_code_shown().await.map_err(e)?;
            while let Some(sig) = shown.next().await {
                let a = sig.args().map_err(e)?;
                println!("{}\t{}\t{}", a.pairing_id, s(&a.peer, "name"), a.code);
            }
        }
        "trust" => p.trust(&arg(1)?, &arg(2)?, HashMap::new()).await.map_err(e)?,
        "forget" => p.forget(&arg(1)?).await.map_err(e)?,
        "block" => p.block(&arg(1)?).await.map_err(e)?,
        "screens" | "probe" | "cast" | "code" | "stop" | "receiver" | "requests" | "respond" => return beam(&conn, args).await,
        _ => return Err(USAGE.into()),
    }
    Ok(())
}

fn show(d: &HashMap<String, OwnedValue>) -> String {
    let mut keys: Vec<&String> = d.keys().collect();
    keys.sort();
    keys.iter().map(|k| format!("{k}={:?}", &*d[*k])).collect::<Vec<_>>().join(" ")
}

/// Beam1: `screens [SECONDS]`, `probe SCREEN`, `cast SCREEN MODE [ROUTE|-] [KEY=VALUE...]` (waits for the end; Ctrl-C stops), `code SESSION CODE`,
/// `stop SESSION`, `receiver on|off|room-mode on|off|code on|off|new-code`, `requests`, `respond ID RESPONSE`.
async fn beam(conn: &zbus::Connection, args: &[String]) -> Result<(), String> {
    let e = |e: zbus::Error| e.to_string();
    let arg = |i: usize| args.get(i).cloned().ok_or_else(|| USAGE.to_string());
    let p = zbus::Proxy::new(conn, "org.projectluma.Beam1", "/org/projectluma/Beam1", "org.projectluma.Beam1").await.map_err(e)?;
    let r = zbus::Proxy::new(conn, "org.projectluma.Beam1", "/org/projectluma/Beam1", "org.projectluma.Beam1.Receiver").await.map_err(e)?;
    let none: HashMap<String, OwnedValue> = HashMap::new();
    match args[0].as_str() {
        "screens" => {
            p.call::<_, _, ()>("StartDiscovery", &(none.clone(),)).await.map_err(e)?;
            let secs = args.get(1).and_then(|s| s.parse().ok()).unwrap_or(3u64);
            tokio::time::sleep(std::time::Duration::from_secs(secs)).await;
            let (list,): (Vec<HashMap<String, OwnedValue>>,) = p.call("GetScreens", &()).await.map_err(e)?;
            for d in &list {
                println!("{}", show(d));
            }
        }
        "probe" => {
            let (d,): (HashMap<String, OwnedValue>,) = p.call("ProbeScreen", &(arg(1)?, true)).await.map_err(e)?;
            println!("{}", show(&d));
        }
        "cast" => {
            // cast <screen> <mode> [route|-] [key=value ...]: true/false are booleans, digits u32, else strings.
            // `code` is always a string: room codes are digits and may start with 0.
            let mut o = HashMap::new();
            if let Some(route) = args.get(3).filter(|r| r.as_str() != "-" && !r.contains('=')) {
                o.insert("route".to_string(), OwnedValue::from(zbus::zvariant::Str::from(route.clone())));
            }
            for kv in args.iter().skip(3) {
                let Some((k, v)) = kv.split_once('=') else { continue };
                let v = match v {
                    s if k == "code" => OwnedValue::from(zbus::zvariant::Str::from(s.to_string())),
                    "true" => OwnedValue::from(true),
                    "false" => OwnedValue::from(false),
                    n if !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()) => OwnedValue::from(n.parse::<u32>().map_err(|x| x.to_string())?),
                    s => OwnedValue::from(zbus::zvariant::Str::from(s.to_string())),
                };
                o.insert(k.to_string(), v);
            }
            // Listen before casting: a screen that answers at once can end the session before Cast returns.
            let rule = zbus::MatchRule::builder()
                .msg_type(zbus::message::Type::Signal)
                .sender("org.projectluma.Beam1")
                .map_err(e)?
                .interface("org.projectluma.Beam1.Session")
                .map_err(e)?
                .member("StateChanged")
                .map_err(e)?
                .build();
            let mut states = zbus::MessageStream::for_match_rule(rule, conn, None).await.map_err(e)?;
            let (path,): (zbus::zvariant::OwnedObjectPath,) = p.call("Cast", &(arg(1)?, arg(2)?, o)).await.map_err(e)?;
            println!("{}", path.as_str());
            let s = zbus::Proxy::new(conn, "org.projectluma.Beam1", path.clone(), "org.projectluma.Beam1.Session").await.map_err(e)?;
            loop {
                tokio::select! {
                    m = states.next() => {
                        let Some(m) = m else { break };
                        let m = m.map_err(e)?;
                        if m.header().path().map(|p| p.as_str()) != Some(path.as_str()) {
                            continue;
                        }
                        let (state, reason): (String, String) = m.body().deserialize().map_err(e)?;
                        println!("{state} {reason}");
                        if state == "ended" {
                            break;
                        }
                    }
                    _ = tokio::signal::ctrl_c() => {
                        s.call::<_, _, ()>("Stop", &()).await.map_err(e)?;
                    }
                }
            }
        }
        "code" => {
            let path = zbus::zvariant::OwnedObjectPath::try_from(arg(1)?).map_err(|x| x.to_string())?;
            let s = zbus::Proxy::new(conn, "org.projectluma.Beam1", path, "org.projectluma.Beam1.Session").await.map_err(e)?;
            s.call::<_, _, ()>("SubmitCode", &(arg(2)?,)).await.map_err(e)?;
        }
        "stop" => {
            let path = zbus::zvariant::OwnedObjectPath::try_from(arg(1)?).map_err(|x| x.to_string())?;
            let s = zbus::Proxy::new(conn, "org.projectluma.Beam1", path, "org.projectluma.Beam1.Session").await.map_err(e)?;
            s.call::<_, _, ()>("Stop", &()).await.map_err(e)?;
        }
        "receiver" => {
            let on = |i: usize| -> Result<bool, String> { Ok(arg(i)? == "on") };
            match arg(1)?.as_str() {
                "on" | "off" => r.call::<_, _, ()>("SetEnabled", &(on(1)?,)).await.map_err(e)?,
                "room-mode" => r.call::<_, _, ()>("SetRoomMode", &(on(2)?,)).await.map_err(e)?,
                "code" => r.call::<_, _, ()>("SetRoomCodeRequired", &(on(2)?,)).await.map_err(e)?,
                "new-code" => println!("{}", r.call::<_, _, String>("NewRoomCode", &()).await.map_err(e)?),
                _ => return Err(USAGE.into()),
            }
        }
        "requests" => {
            let (list,): (Vec<HashMap<String, OwnedValue>>,) = r.call("GetPendingRequests", &()).await.map_err(e)?;
            for d in &list {
                println!("{}", show(d));
            }
        }
        "respond" => r.call::<_, _, ()>("Respond", &(arg(1)?, arg(2)?, none)).await.map_err(e)?,
        _ => return Err(USAGE.into()),
    }
    Ok(())
}
