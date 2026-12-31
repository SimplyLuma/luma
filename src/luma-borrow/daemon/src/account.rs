// SPDX-License-Identifier: Apache-2.0
//! Who the account's devices are and where they listen, as luma-connect-syncd says (it checks the signed member
//! list and the signed offers), and what this computer is: its key, its screen lock, its keyboard.
use std::collections::HashMap;
use std::net::SocketAddr;

use luma_borrow_proto as wire;
use luma_borrow_proto::{ScreenLock, Text};
use luma_hop_net::{Identity, PeerKey};
use serde::Deserialize;
use zbus::zvariant::OwnedObjectPath;

const SYNC: &str = "org.projectluma.ConnectSync1";
const SYNC_PATH: &str = "/org/projectluma/ConnectSync1";
const SYNC_UNIT: &str = "luma-connect-syncd.service";

#[derive(Clone, PartialEq, Debug)]
pub struct Offer { pub device: String, pub name: String, pub class: String, pub key: PeerKey, pub addrs: Vec<SocketAddr>, pub expires: u64 }

impl Offer {
    /// Nobody renewed it: the Hub is away, or the other computer. One that is gone before that was taken back.
    pub fn ran_out(&self, now: u64) -> bool { self.expires <= now }
}

#[derive(Default, Debug)]
pub struct News {
    /// This device's id and name; "" when signed out. None: no answer.
    pub me: Option<(String, String)>,
    /// Id: name and class.
    pub members: Option<HashMap<String, (String, String)>>,
    pub offers: Option<Vec<Offer>>,
}

/// Any program of this person could own the name while the service is away: only the real unit is believed.
async fn genuine(bus: &zbus::Connection) -> Option<()> {
    if crate::dev("LUMA_BORROW_ANY_SYNC").is_some() { return Some(()); }
    let dbus = zbus::fdo::DBusProxy::new(bus).await.ok()?;
    let pid = dbus.get_connection_unix_process_id(SYNC.try_into().ok()?).await.ok()?;
    let group = std::fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?;
    group.trim_end().ends_with(&format!("/{SYNC_UNIT}")).then_some(())
}

async fn ask(bus: &zbus::Connection, method: &str) -> Result<String, String> {
    let call = bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), method, &());
    let reply = tokio::time::timeout(std::time::Duration::from_secs(30), call).await.map_err(|_| "no answer")?;
    match reply {
        Err(zbus::Error::MethodError(n, _, _)) if n.as_str().ends_with(".SignedOut") => Ok("{\"signed_out\":true}".into()),
        r => r.map_err(|e| e.to_string())?.body().deserialize().map_err(|e| e.to_string()),
    }
}

pub async fn read(bus: &zbus::Connection) -> News {
    // Started by D-Bus when it isn't there yet.
    let state = ask(bus, "GetState").await;
    if genuine(bus).await.is_none() { return News::default(); }
    News { me: state.ok().and_then(|j| me(&j)), members: ask(bus, "ListDevices").await.ok().and_then(|j| members(&j)), offers: ask(bus, "BorrowPeers").await.ok().and_then(|j| offers(&j)) }
}

/// What became of this computer's address, given to Connect Sync.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Went { Out, NobodyToTell, Failed }

pub async fn publish(bus: &zbus::Connection, port: u16, key: &PeerKey) -> Went {
    match bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), "PublishBorrowOffer", &(port as u32, key.0.to_vec())).await {
        Ok(r) => if r.body().deserialize::<String>().is_ok_and(|s| s == "no_readers") { Went::NobodyToTell } else { Went::Out },
        Err(zbus::Error::MethodError(n, _, _)) if n.as_str().ends_with(".SignedOut") => Went::NobodyToTell,
        Err(e) => { log::warn!("offer: {e}"); Went::Failed }
    }
}

pub async fn withdraw(bus: &zbus::Connection) {
    let call = bus.call_method(Some(SYNC), SYNC_PATH, Some(SYNC), "WithdrawBorrowOffer", &());
    if let Ok(Err(e)) = tokio::time::timeout(std::time::Duration::from_secs(10), call).await { log::warn!("offer: {e}"); }
}

fn me(json: &str) -> Option<(String, String)> {
    #[derive(Deserialize)]
    struct S { #[serde(default)] signed_out: bool, #[serde(default)] this_device: String, #[serde(default)] device_name: String, attention: Option<A> }
    #[derive(Deserialize)]
    struct A { reason: String }
    let s: S = serde_json::from_str(json).ok()?;
    if s.signed_out || s.attention.is_some_and(|a| a.reason == "revoked") { return Some(Default::default()); }
    (!s.this_device.is_empty()).then_some((s.this_device, s.device_name))
}

/// None: it doesn't say. A list this device isn't in says nothing either.
fn members(json: &str) -> Option<HashMap<String, (String, String)>> {
    #[derive(Deserialize)]
    struct D { device: String, state: String, #[serde(default)] name: String, #[serde(default)] class: String, #[serde(default)] this_device: bool }
    let v: Vec<D> = serde_json::from_str(json).ok()?;
    let all: Vec<_> = v.into_iter().filter(|d| d.state == "member").collect();
    all.iter().any(|d| d.this_device).then(|| all.into_iter().map(|d| (d.device, (d.name, if d.class.is_empty() { "computer".into() } else { d.class }))).collect())
}

fn offers(json: &str) -> Option<Vec<Offer>> {
    #[derive(Deserialize)]
    struct P { device: String, name: String, #[serde(default)] class: String, addresses: Vec<String>, port: u16, key: String, #[serde(default)] expires: u64 }
    let v: Vec<P> = serde_json::from_str(json).ok()?;
    Some(v.into_iter().filter_map(|p| Some(Offer {
        addrs: p.addresses.iter().filter_map(|a| Some(SocketAddr::new(a.parse().ok()?, p.port))).collect(),
        key: PeerKey(base64(&p.key)?.try_into().ok()?), device: p.device, name: p.name, class: if p.class.is_empty() { "computer".into() } else { p.class }, expires: p.expires,
    })).collect())
}

fn base64(s: &str) -> Option<Vec<u8>> {
    let (mut out, mut acc, mut bits) = (Vec::new(), 0u32, 0);
    for c in s.trim_end_matches('=').bytes() {
        let v = match c { b'A'..=b'Z' => c - b'A', b'a'..=b'z' => c - b'a' + 26, b'0'..=b'9' => c - b'0' + 52, b'+' | b'-' => 62, b'/' | b'_' => 63, _ => return None };
        acc = acc << 6 | v as u32;
        bits += 6;
        if bits >= 8 { bits -= 8; out.push((acc >> bits) as u8); acc &= (1 << bits) - 1; }
    }
    Some(out)
}

const ATTRS: [&str; 4] = ["xdg:schema", "org.projectluma.Borrow.DeviceKey", "key", "borrow-transport"];

/// This device's key: from the login keyring, made there once. Without an open keyring one for this run, and no
/// prompt; other computers then ask for the password again.
pub async fn identity(bus: &zbus::Connection) -> Identity {
    if let Some(f) = crate::dev("LUMA_BORROW_KEY") { return Identity::load_or_create(f.as_ref()).expect("key"); }
    let new = Identity::generate();
    if !keyring_open(bus).await { return new; }
    let out = tokio::process::Command::new("/usr/bin/secret-tool").arg("lookup").args(ATTRS).output().await;
    if let Some(id) = out.ok().filter(|o| o.status.success()).and_then(|o| hex::decode(String::from_utf8_lossy(&o.stdout).trim()).ok()).and_then(|d| Identity::from_pkcs8(&d)) { return id; }
    let child = tokio::process::Command::new("/usr/bin/secret-tool").args(["store", "--label=Device key for borrowed windows"]).args(ATTRS).stdin(std::process::Stdio::piped()).spawn();
    if let Ok(mut c) = child {
        use tokio::io::AsyncWriteExt;
        if let Some(mut i) = c.stdin.take() { let _ = i.write_all(hex::encode(new.pkcs8()).as_bytes()).await; }
        let _ = c.wait().await;
    }
    new
}

async fn keyring_open(bus: &zbus::Connection) -> bool {
    let ask = async {
        let r = bus.call_method(Some("org.freedesktop.secrets"), "/org/freedesktop/secrets", Some("org.freedesktop.Secret.Service"), "ReadAlias", &("default",)).await.ok()?;
        let p: OwnedObjectPath = r.body().deserialize().ok()?;
        if p.as_str() == "/" { return None; }
        zbus::Proxy::new(bus, "org.freedesktop.secrets", p, "org.freedesktop.Secret.Collection").await.ok()?.get_property::<bool>("Locked").await.ok()
    };
    matches!(tokio::time::timeout(std::time::Duration::from_secs(5), ask).await, Ok(Some(false)))
}

async fn gsetting(schema: &str, key: &str) -> Option<String> {
    let o = tokio::process::Command::new("/usr/bin/gsettings").args(["get", schema, key]).output().await.ok()?;
    o.status.success().then(|| String::from_utf8_lossy(&o.stdout).trim().to_owned())
}

/// Whether a change in dconf (`Notify`: the common part of the paths, the rest of each, a tag) is one of the settings read here.
pub fn ours(m: &zbus::Message) -> bool {
    const PATHS: [&str; 3] = ["/org/gnome/desktop/input-sources/", "/org/gnome/desktop/screensaver/", "/org/gnome/desktop/lockdown/"];
    let Ok((prefix, changes, _)) = m.body().deserialize::<(String, Vec<String>, String)>() else { return true };
    let hit = |p: &str| PATHS.iter().any(|o| p.starts_with(o) || p.ends_with('/') && o.starts_with(p));
    if changes.is_empty() { hit(&prefix) } else { changes.iter().any(|c| hit(&format!("{prefix}{c}"))) }
}

/// This computer's screen lock. What can't be found out counts as none.
pub async fn lock(system: Option<&zbus::Connection>) -> ScreenLock {
    if let Some(f) = crate::dev("LUMA_BORROW_LOCK") {
        return match std::fs::read_to_string(f).unwrap_or_default().trim() { "unlocked" => ScreenLock::Unlocked, "locked" => ScreenLock::Locked, _ => ScreenLock::None };
    }
    async {
        let bus = system?;
        const LOGIN: &str = "org.freedesktop.login1";
        let user = zbus::Proxy::new(bus, LOGIN, "/org/freedesktop/login1/user/self", "org.freedesktop.login1.User").await.ok()?;
        let (_, session): (String, OwnedObjectPath) = user.get_property("Display").await.ok()?;
        let session = zbus::Proxy::new(bus, LOGIN, session, "org.freedesktop.login1.Session").await.ok()?;
        if session.get_property::<bool>("LockedHint").await.ok()? { return Some(ScreenLock::Locked); }
        if gsetting("org.gnome.desktop.screensaver", "lock-enabled").await? != "true" || gsetting("org.gnome.desktop.lockdown", "disable-lock-screen").await? != "false" { return None; }
        const ACCOUNTS: &str = "org.freedesktop.Accounts";
        let r = bus.call_method(Some(ACCOUNTS), "/org/freedesktop/Accounts", Some(ACCOUNTS), "FindUserById", &(unsafe { libc::getuid() } as i64,)).await.ok()?;
        let user = zbus::Proxy::new(bus, ACCOUNTS, r.body().deserialize::<OwnedObjectPath>().ok()?, "org.freedesktop.Accounts.User").await.ok()?;
        // 0: it has a password.
        (user.get_property::<i32>("PasswordMode").await.ok()? == 0).then_some(ScreenLock::Unlocked)
    }.await.unwrap_or(ScreenLock::None)
}

/// The keyboard layout in use, by name.
pub async fn keymap() -> wire::Keymap {
    const SOURCES: &str = "org.gnome.desktop.input-sources";
    let mut first = None;
    for key in ["mru-sources", "sources"] {
        if first.is_none() { first = gsetting(SOURCES, key).await.and_then(|s| layout(&s)); }
    }
    let (layout, variant) = first.unwrap_or(("us".into(), String::new()));
    let options = gsetting(SOURCES, "xkb-options").await.map(|s| s.split('\'').skip(1).step_by(2).collect::<Vec<_>>().join(",")).unwrap_or_default();
    wire::Keymap { rules: Text::new("evdev"), model: Text::new("pc105"), layout: Text::new(&layout), variant: Text::new(&variant), options: Text::new(&options), repeat_rate: 30, repeat_delay: 500 }
}

/// "[('xkb', 'de+nodeadkeys'), …]"
fn layout(sources: &str) -> Option<(String, String)> {
    let name = sources.split("('xkb', '").nth(1)?.split('\'').next()?;
    let (l, v) = name.split_once('+').unwrap_or((name, ""));
    Some((l.to_owned(), v.to_owned()))
}

/// Keeps this computer from dozing off while a window of it is used elsewhere. A closed lid still wins.
pub async fn inhibit(bus: &zbus::Connection) -> Option<u32> {
    let r = bus.call_method(Some("org.gnome.SessionManager"), "/org/gnome/SessionManager", Some("org.gnome.SessionManager"), "Inhibit", &("org.projectluma.Borrow", 0u32, "A window is used on another device", 4u32)).await;
    r.ok()?.body().deserialize().ok()
}
pub async fn uninhibit(bus: &zbus::Connection, cookie: u32) {
    let _ = bus.call_method(Some("org.gnome.SessionManager"), "/org/gnome/SessionManager", Some("org.gnome.SessionManager"), "Uninhibit", &(cookie,)).await;
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn what_connect_sync_says() {
        assert_eq!(me(r#"{"this_device":"pc","device_name":"Gaming PC","attention":null}"#), Some(("pc".into(), "Gaming PC".into())));
        assert_eq!(me(r#"{"this_device":"pc","attention":{"reason":"revoked"}}"#), Some(Default::default()));
        assert_eq!(me(r#"{"signed_out":true}"#), Some(Default::default()));
        assert_eq!(me("{}"), None);
        let list = r#"[{"device":"pc","state":"member","this_device":true},{"device":"tv","state":"member","name":"Den","class":"tv"},{"device":"x","state":"pending"}]"#;
        assert_eq!(members(list).unwrap(), HashMap::from([("pc".to_owned(), (String::new(), "computer".to_owned())), ("tv".to_owned(), ("Den".to_owned(), "tv".to_owned()))]));
        assert!(members("[]").is_none() && members(r#"[{"device":"tv","state":"member"}]"#).is_none());
        let o = offers(r#"[{"device":"d","name":"S","addresses":["10.0.0.2","x"],"port":4,"expires":600,"key":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="},{"device":"e","name":"","addresses":[],"port":1,"key":"AA=="}]"#).unwrap();
        assert_eq!((o.len(), o[0].key.0[31], o[0].addrs[0].to_string()), (1, 31, "10.0.0.2:4".into()));
        assert!(!o[0].ran_out(599) && o[0].ran_out(600), "taken back at 599");
    }
    #[test]
    fn settings_that_count() {
        let m = |prefix: &str, changes: &[&str]| ours(&zbus::Message::signal("/", "ca.desrt.dconf.Writer", "Notify").unwrap().build(&(prefix, changes, "t")).unwrap());
        assert!(m("/org/gnome/desktop/input-sources/mru-sources", &[]) && m("/org/gnome/desktop/", &["interface/clock", "lockdown/disable-lock-screen"]) && m("/org/", &[]));
        assert!(!m("/org/gnome/desktop/interface/clock", &[]) && !m("/org/gnome/shell/", &["app-picker-layout"]));
    }
    #[test]
    fn layouts() {
        assert_eq!(layout("[('xkb', 'de+nodeadkeys'), ('xkb', 'us')]"), Some(("de".into(), "nodeadkeys".into())));
        assert_eq!(layout("@a(ss) []"), None);
    }
}
