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
       | pair DEVICE (reads the code from stdin) | show-codes | trust DEVICE device|contact | forget DEVICE | block DEVICE";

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
        _ => return Err(USAGE.into()),
    }
    Ok(())
}
