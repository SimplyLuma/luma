// SPDX-License-Identifier: Apache-2.0
//! Who the account's devices are and where they listen, as luma-connect-syncd says (it checks the signed member list and
//! the signed offers), and this device's key. Borrow's account.rs has the same shape.
use luma_hop_net::{Identity, PeerKey};
use serde::Deserialize;
use std::collections::HashMap;
use std::net::{IpAddr, SocketAddr};
use std::time::Duration;
use zbus::zvariant::OwnedObjectPath;

pub const SYNC: &str = "org.projectluma.ConnectSync1";
const SYNC_PATH: &str = "/org/projectluma/ConnectSync1";
const SYNC_UNIT: &str = "luma-connect-syncd.service";

/// `here`: its offer holds now. Afterwards `key` and the rest stay as they were for as long as it is in the account: that
/// Connect can't be reached must not end what runs between two devices at home. `shares`: its person turned the switch on there.
#[derive(Clone, Debug, PartialEq)]
pub struct Peer { pub device: String, pub name: String, pub kind: String, pub key: Option<PeerKey>, pub addrs: Vec<SocketAddr>, pub shares: bool, pub seen: u64, pub near: bool, pub here: bool }

pub fn keep(new: &mut [Peer], old: &[Peer]) {
    for p in new.iter_mut().filter(|p| p.key.is_none()) {
        if let Some(o) = old.iter().find(|o| o.device == p.device) { (p.key, p.addrs, p.shares, p.near) = (o.key, o.addrs.clone(), o.shares, o.near); }
    }
}

/// Any program of this person could own the name while the service is away: only the real unit is believed.
async fn genuine(bus: &zbus::Connection) -> Option<()> {
    if cfg!(feature = "faults") && std::env::var_os("LUMA_FILES_ANY_SYNC").is_some() { return Some(()); }
    let dbus = zbus::fdo::DBusProxy::new(bus).await.ok()?;
    let pid = dbus.get_connection_unix_process_id(SYNC.try_into().ok()?).await.ok()?;
    std::fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?.trim_end().ends_with(&format!("/{SYNC_UNIT}")).then_some(())
}
async fn ask(bus: &zbus::Connection, method: &str) -> Result<String, String> {
    let call = bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), method, &());
    match tokio::time::timeout(Duration::from_secs(30), call).await.map_err(|_| "no answer")? {
        Err(zbus::Error::MethodError(n, _, _)) if n.as_str().ends_with(".SignedOut") => Ok("[]".into()),
        r => r.map_err(|e| e.to_string())?.body().deserialize().map_err(|e| e.to_string()),
    }
}

/// None: it doesn't say, and what was known stays. Signed out: nobody.
pub async fn read(bus: &zbus::Connection) -> Option<Vec<Peer>> {
    let list = ask(bus, "ListDevices").await.inspect_err(|e| log::info!("Connect: {e}")).ok()?; // started by D-Bus when it isn't there yet
    genuine(bus).await?;
    peers(&list, &ask(bus, "FilesPeers").await.inspect_err(|e| log::info!("Connect: {e}")).ok()?)
}
fn peers(list: &str, offers: &str) -> Option<Vec<Peer>> {
    #[derive(Deserialize)]
    struct D { device: String, #[serde(default)] name: String, state: String, #[serde(default)] class: String, #[serde(default)] this_device: bool, #[serde(default)] last_sync: Option<u64> }
    #[derive(Deserialize)]
    struct O { device: String, name: String, addresses: Vec<IpAddr>, port: u16, key: String, shares: String, #[serde(default)] same_network: bool }
    let v: Vec<D> = serde_json::from_str(list).ok()?;
    if !v.is_empty() && !v.iter().any(|d| d.this_device) { return None; } // a list this device isn't in says nothing
    let mut o: HashMap<String, O> = serde_json::from_str::<Vec<serde_json::Value>>(offers).ok()?.into_iter().filter_map(|v| serde_json::from_value::<O>(v).ok()).map(|o| (o.device.clone(), o)).collect();
    Some(v.into_iter().filter(|d| d.state == "member" && !d.this_device).map(|d| {
        let kind = if d.class.is_empty() { "computer".into() } else { d.class };
        let mut p = Peer { device: d.device, name: d.name, kind, key: None, addrs: vec![], shares: false, seen: d.last_sync.unwrap_or(0), near: false, here: false };
        if let Some(o) = o.remove(&p.device) {
            if let Some(k) = crate::base64(&o.key).and_then(|k| k.try_into().ok()) {
                p.here = true;
                (p.key, p.shares, p.near) = (Some(PeerKey(k)), crate::base64(&o.shares).is_some_and(|b| b == [1]), o.same_network);
                p.addrs = o.addresses.iter().map(|a| SocketAddr::new(*a, o.port)).collect();
                if !o.name.is_empty() { p.name = o.name; }
            }
        }
        p
    }).collect())
}
/// Where this device is, for the others: for ten minutes. `shares`: its files can be opened there.
pub async fn publish(bus: &zbus::Connection, port: u16, key: &PeerKey, shares: bool) -> bool {
    bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), "PublishFilesOffer", &(port as u32, key.0.to_vec(), shares)).await.inspect_err(|e| log::warn!("offer: {e}")).is_ok()
}
pub async fn withdraw(bus: &zbus::Connection) { let _ = tokio::time::timeout(Duration::from_secs(5), bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), "WithdrawFilesOffer", &())).await; }

const ATTRS: [&str; 4] = ["xdg:schema", "org.projectluma.Files.DeviceKey", "key", "files-transport"];
fn unhex(s: &str) -> Option<Vec<u8>> { (s.len() % 2 == 0).then(|| (0..s.len()).step_by(2).map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok()).collect())? }
pub fn hex(b: &[u8]) -> String { b.iter().map(|x| format!("{x:02x}")).collect() }
pub fn from_hex(s: &str) -> Option<Identity> { Identity::from_pkcs8(&unhex(s.trim())?) }

/// This device's key: from the login keyring, made there once. Without an open keyring one for this run, and no prompt;
/// other computers then ask for the password again.
pub async fn identity(bus: &zbus::Connection) -> Identity {
    use tokio::process::Command;
    if cfg!(feature = "faults") { if let Some(f) = std::env::var_os("LUMA_FILES_KEY") { return Identity::load_or_create(f.as_ref()).expect("key"); } }
    let new = Identity::generate();
    if !keyring_open(bus).await { log::warn!("the keyring is locked: a key for this run only"); return new; }
    let out = Command::new("/usr/bin/secret-tool").arg("lookup").args(ATTRS).output().await;
    if let Some(id) = out.ok().filter(|o| o.status.success()).and_then(|o| from_hex(&String::from_utf8_lossy(&o.stdout))) { return id; }
    if let Ok(mut c) = Command::new("/usr/bin/secret-tool").args(["store", "--label=Device key for files on my devices"]).args(ATTRS).stdin(std::process::Stdio::piped()).spawn() {
        use tokio::io::AsyncWriteExt;
        if let Some(mut i) = c.stdin.take() { let _ = i.write_all(hex(&new.pkcs8()).as_bytes()).await; }
        let _ = c.wait().await;
    }
    new
}
async fn keyring_open(bus: &zbus::Connection) -> bool {
    const S: &str = "org.freedesktop.secrets";
    let ask = async {
        let r = bus.call_method(Some(S), "/org/freedesktop/secrets", Some("org.freedesktop.Secret.Service"), "ReadAlias", &("default",)).await.ok()?;
        let p: OwnedObjectPath = r.body().deserialize().ok()?;
        if p.as_str() == "/" { return None; }
        zbus::Proxy::new(bus, S, p, "org.freedesktop.Secret.Collection").await.ok()?.get_property::<bool>("Locked").await.ok()
    };
    matches!(tokio::time::timeout(Duration::from_secs(5), ask).await, Ok(Some(false)))
}

/// Asks the person at this computer: finger, face, PIN or password, whatever they use here. `caller`: the program in whose
/// window it was asked.
pub async fn person(session: &zbus::Connection, caller: &str, action: &str) -> Result<bool, String> {
    let dbus = zbus::fdo::DBusProxy::new(session).await.map_err(|e| e.to_string())?;
    let name: zbus::names::BusName = caller.try_into().map_err(|_| "no caller")?;
    let pid = dbus.get_connection_unix_process_id(name.clone()).await.map_err(|e| e.to_string())?;
    let started = || -> Option<u64> { let s = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?; s.rsplit_once(')')?.1.split_whitespace().nth(19)?.parse().ok() };
    let start = started().ok_or("the caller has ended")?;
    if dbus.get_connection_unix_process_id(name).await.ok() != Some(pid) { return Err("the caller has ended".into()); } // still the same one
    // SAFETY: a plain call.
    let uid = unsafe { libc::getuid() } as i32;
    let system = zbus::Connection::system().await.map_err(|e| e.to_string())?;
    use zbus::zvariant::Value;
    let subject = ("unix-process", HashMap::from([("pid", Value::from(pid)), ("start-time", Value::from(start)), ("uid", Value::from(uid))]));
    let r = system.call_method(Some("org.freedesktop.PolicyKit1"), "/org/freedesktop/PolicyKit1/Authority", Some("org.freedesktop.PolicyKit1.Authority"), "CheckAuthorization",
        &(subject, action, HashMap::<&str, &str>::new(), 1u32, "")).await.map_err(|e| e.to_string())?; // 1: may ask
    let ((yes, _, _),): ((bool, bool, HashMap<String, String>),) = r.body().deserialize().map_err(|e| e.to_string())?;
    Ok(yes)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lists() {
        let k = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";
        let me = r#"{"device":"me","name":"Me","state":"member","this_device":true}"#;
        let l = format!(r#"[{me},{{"device":"a","name":"A","state":"member","class":"tv","last_sync":7}},{{"device":"b","name":"B","state":"member"}},{{"device":"c","name":"C","state":"revoked"}}]"#);
        let o = format!(r#"[{{"device":"a","name":"Big A","addresses":["10.0.0.2","fd00::1"],"port":7,"key":"{k}","shares":"AQ==","same_network":true}},{{"device":"c","name":"C","addresses":[],"port":7,"key":"{k}","shares":"AQ=="}},{{"device":"z","broken":1}}]"#);
        let p = peers(&l, &o).unwrap();
        assert_eq!(p.iter().map(|p| (p.device.as_str(), p.name.as_str(), p.shares, p.addrs.len(), p.key.is_some())).collect::<Vec<_>>(), [("a", "Big A", true, 2, true), ("b", "B", false, 0, false)], "removed devices are out whatever their offers say");
        let mut later = peers(&l, "[]").unwrap();
        keep(&mut later, &p);
        assert!(!later[0].here && later[0].shares && later[0].key == p[0].key, "its offer has run out, it is still one of mine");
        assert_eq!(peers("[]", "[]").unwrap(), [], "signed out");
        assert!(peers(r#"[{"device":"a","state":"member"}]"#, "[]").is_none() && peers(&l, "?").is_none());
    }
}
