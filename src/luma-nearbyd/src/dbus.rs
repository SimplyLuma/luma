// SPDX-License-Identifier: Apache-2.0
//! org.projectluma.Nearby1 (docs/beam/api.md §4).

use std::collections::HashMap;
use std::sync::Arc;

use futures_util::StreamExt;
use zbus::message::Header;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{OwnedValue, Value};

use crate::core::{Core, CoreError, Device, Notice};
use crate::trust::Reach;

pub const NEARBY_NAME: &str = "org.projectluma.Nearby1";
pub const NEARBY_PATH: &str = "/org/projectluma/Nearby1";
pub const VERSION: u32 = 1;

#[derive(Debug, zbus::DBusError)]
#[zbus(prefix = "org.projectluma.Nearby1.Error")]
pub enum NearbyError {
    #[zbus(error)]
    ZBus(zbus::Error),
    NotFound(String),
    InvalidArgs(String),
    PermissionDenied(String),
    Unavailable(String),
    Busy(String),
    Failed(String),
}

impl From<CoreError> for NearbyError {
    fn from(e: CoreError) -> Self {
        match e {
            CoreError::NotFound(m) => NearbyError::NotFound(m),
            CoreError::InvalidArgs(m) => NearbyError::InvalidArgs(m),
            CoreError::Unavailable(m) => NearbyError::Unavailable(m),
            CoreError::Busy(m) => NearbyError::Busy(m),
            CoreError::Failed(m) => NearbyError::Failed(m),
        }
    }
}

impl From<std::io::Error> for NearbyError {
    fn from(e: std::io::Error) -> Self {
        NearbyError::Failed(e.to_string())
    }
}

pub fn ov<'a, T: Into<Value<'a>>>(v: T) -> OwnedValue {
    OwnedValue::try_from(v.into()).expect("plain value")
}

pub fn device_dict(d: &Device) -> HashMap<String, OwnedValue> {
    let mut m = HashMap::new();
    m.insert("id".into(), ov(d.id.as_str()));
    m.insert("name".into(), ov(d.name.as_str()));
    m.insert("verified".into(), ov(d.verified));
    m.insert("trust".into(), ov(d.trust.as_str()));
    m.insert("contact".into(), ov(d.contact.as_str()));
    m.insert("kind".into(), ov(d.kind.as_str()));
    m.insert("services".into(), ov(d.services.clone()));
    m.insert("radios".into(), ov(d.radios.clone()));
    m.insert("last_seen".into(), ov(d.last_seen));
    m.insert("bridge".into(), ov(""));
    m
}

/// Who is calling: refuse sandboxed apps everywhere; `restricted` methods also need a system UI or our CLI.
pub async fn check_caller(conn: &zbus::Connection, hdr: &Header<'_>, restricted: bool) -> Result<String, NearbyError> {
    let sender = hdr.sender().map(|s| s.to_string()).unwrap_or_default();
    let dbus = zbus::fdo::DBusProxy::new(conn).await?;
    let bus_name = zbus::names::BusName::try_from(sender.as_str()).map_err(|e| NearbyError::Failed(e.to_string()))?;
    let pid = dbus.get_connection_unix_process_id(bus_name).await.map_err(|e| NearbyError::Failed(e.to_string()))?;
    if sandboxed(pid) {
        return Err(NearbyError::PermissionDenied("sandboxed apps use the portal".into()));
    }
    if restricted && !trusted_ui(pid) {
        return Err(NearbyError::PermissionDenied("only the Shell, Settings and luma-nearby may do this".into()));
    }
    Ok(sender)
}

fn sandboxed(pid: u32) -> bool {
    if std::path::Path::new(&format!("/proc/{pid}/root/.flatpak-info")).exists() {
        return true;
    }
    std::fs::read_to_string(format!("/proc/{pid}/cgroup")).map(|c| c.contains("app-flatpak-") || c.contains("/snap.")).unwrap_or(true)
}

fn trusted_ui(pid: u32) -> bool {
    let Ok(exe) = std::fs::read_link(format!("/proc/{pid}/exe")) else { return false };
    if std::env::current_exe().map(|own| own == exe).unwrap_or(false) {
        return true;
    }
    trusted_programs(std::path::Path::new(SESSION_SHELLS_D), 0).iter().any(|p| exe == std::path::Path::new(p))
}

/// Session providers: read-only data in the OS image, one file per session (see gnome.conf there). Their
/// `Executables=` are the shells that may use the restricted methods (GNOME Shell in the default session).
pub const SESSION_SHELLS_D: &str = "/usr/lib/luma-os/session-shells.d";
/// The default session's shell, when gnome.conf is missing, unreadable or predates `Executables=`.
const DEFAULT_SHELLS: &[&str] = &["/usr/bin/gnome-shell"];
/// Trusted in every session besides its shell: Settings and this program's CLI.
const OTHER_UI: &[&str] = &["/usr/bin/gnome-control-center", "/usr/libexec/luma-nearbyd"];

/// `KEY=value` of a regular, root-owned file no group or other user can write (the first of each key); empty for
/// anything else. Read as data, never run.
fn provider_keys(file: &std::path::Path, root_uid: u32) -> HashMap<String, String> {
    use std::io::Read;
    use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
    let mut keys = HashMap::new();
    let Ok(mut stream) = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC)
        .open(file)
    else {
        return keys;
    };
    let Ok(info) = stream.metadata() else { return keys };
    if !info.file_type().is_file() || info.uid() != root_uid || info.mode() & 0o022 != 0 {
        return keys;
    }
    let mut bytes = Vec::new();
    if (&mut stream).take(65536).read_to_end(&mut bytes).is_err() {
        return keys;
    }
    for line in String::from_utf8_lossy(&bytes).lines() {
        if let Some((key, value)) = line.split_once('=') {
            if !key.starts_with('#') {
                keys.entry(key.to_string()).or_insert_with(|| value.to_string());
            }
        }
    }
    keys
}

fn bus_name(name: &str) -> bool {
    let element = |part: &str| {
        let mut chars = part.chars();
        matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_' || c == '-')
            && chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    };
    let parts: Vec<&str> = name.split('.').collect();
    parts.len() >= 2 && parts.iter().all(|part| element(part))
}

fn shell_programs(keys: &HashMap<String, String>) -> Vec<String> {
    programs(keys, "Executables")
}

fn programs(keys: &HashMap<String, String>, key: &str) -> Vec<String> {
    if !keys.get("BusName").is_some_and(|name| bus_name(name)) {
        return Vec::new();
    }
    let normal = |path: &str| {
        path.starts_with('/')
            && !path.chars().any(char::is_whitespace)
            && !path.ends_with('/')
            && !path.contains("//")
            && path.split('/').all(|part| part != "." && part != "..")
    };
    keys.get(key)
        .map(|list| list.split(';').filter(|path| normal(path)).map(str::to_string).collect())
        .unwrap_or_default()
}

/// Every provider's shell programs, gnome.conf's first (or, without any, GNOME Shell's as before); none but the
/// default unless the folder is root's alone.
pub fn session_shells(dir: &std::path::Path, root_uid: u32) -> Vec<String> {
    use std::os::unix::fs::MetadataExt;
    let trusted_dir = std::fs::symlink_metadata(dir)
        .map(|info| info.file_type().is_dir() && info.uid() == root_uid && info.mode() & 0o022 == 0)
        .unwrap_or(false);
    let mut others: Vec<std::path::PathBuf> = Vec::new();
    let mut found = Vec::new();
    if trusted_dir {
        found = shell_programs(&provider_keys(&dir.join("gnome.conf"), root_uid));
        if let Ok(entries) = std::fs::read_dir(dir) {
            others = entries
                .filter_map(|entry| entry.ok().map(|entry| entry.path()))
                .filter(|path| {
                    path.extension().is_some_and(|ext| ext == "conf") && path.file_name().is_some_and(|name| name != "gnome.conf")
                })
                .collect();
            others.sort();
        }
    }
    if found.is_empty() {
        found = DEFAULT_SHELLS.iter().map(|path| path.to_string()).collect();
    }
    for file in others {
        for path in shell_programs(&provider_keys(&file, root_uid)) {
            if !found.contains(&path) {
                found.push(path);
            }
        }
    }
    found
}

/// Luma's approvers (`Approvers=` of a provider file, e.g. luma-approvals.conf): (program, the bus name it must
/// own). They reach the approval methods only (`check_approval_caller`), and never a program already trusted.
pub fn session_approvers(dir: &std::path::Path, root_uid: u32) -> Vec<(String, String)> {
    use std::os::unix::fs::MetadataExt;
    let trusted_dir = std::fs::symlink_metadata(dir)
        .map(|info| info.file_type().is_dir() && info.uid() == root_uid && info.mode() & 0o022 == 0)
        .unwrap_or(false);
    if !trusted_dir {
        return Vec::new();
    }
    let taken = trusted_programs(dir, root_uid);
    let mut files: Vec<std::path::PathBuf> = std::fs::read_dir(dir)
        .map(|entries| entries.filter_map(|entry| entry.ok().map(|entry| entry.path())).collect())
        .unwrap_or_default();
    files.retain(|path| path.extension().is_some_and(|ext| ext == "conf"));
    files.sort_by_key(|path| (path.file_name().is_none_or(|name| name != "gnome.conf"), path.clone()));
    let mut found: Vec<(String, String)> = Vec::new();
    for file in files {
        let keys = provider_keys(&file, root_uid);
        let Some(name) = keys.get("BusName").filter(|name| bus_name(name)) else { continue };
        for path in programs(&keys, "Approvers") {
            if !taken.contains(&path) && !found.iter().any(|(known, _)| *known == path) {
                found.push((path, name.clone()));
            }
        }
    }
    found
}

/// The approval methods (Beam's GetPendingRequests and Respond, CancelPairing): whoever may use the restricted
/// methods, and Luma's approvers, each running its own program and owning its bus name.
pub async fn check_approval_caller(conn: &zbus::Connection, hdr: &Header<'_>) -> Result<String, NearbyError> {
    let sender = hdr.sender().map(|s| s.to_string()).unwrap_or_default();
    let dbus = zbus::fdo::DBusProxy::new(conn).await?;
    let bus_name = zbus::names::BusName::try_from(sender.as_str()).map_err(|e| NearbyError::Failed(e.to_string()))?;
    let pid = dbus.get_connection_unix_process_id(bus_name).await.map_err(|e| NearbyError::Failed(e.to_string()))?;
    if sandboxed(pid) {
        return Err(NearbyError::PermissionDenied("sandboxed apps use the portal".into()));
    }
    if trusted_ui(pid) {
        return Ok(sender);
    }
    let Ok(exe) = std::fs::read_link(format!("/proc/{pid}/exe")) else {
        return Err(NearbyError::PermissionDenied("only the Shell, Settings and luma-nearby may do this".into()));
    };
    for (path, name) in session_approvers(std::path::Path::new(SESSION_SHELLS_D), 0) {
        if exe != std::path::Path::new(&path) {
            continue;
        }
        let Ok(well_known) = zbus::names::BusName::try_from(name.as_str()) else { continue };
        if dbus.get_name_owner(well_known).await.map(|owner| owner.as_str() == sender).unwrap_or(false) {
            return Ok(sender);
        }
    }
    Err(NearbyError::PermissionDenied("only the Shell, Settings and luma-nearby may do this".into()))
}

/// Programs that may use the restricted methods besides this daemon itself: the providers' shells, Settings and
/// the CLI.
pub fn trusted_programs(dir: &std::path::Path, root_uid: u32) -> Vec<String> {
    let mut found = session_shells(dir, root_uid);
    for path in OTHER_UI {
        if !found.iter().any(|known| known == path) {
            found.push(path.to_string());
        }
    }
    found
}

pub struct Nearby {
    pub core: Arc<Core>,
}

#[zbus::interface(name = "org.projectluma.Nearby1")]
impl Nearby {
    #[zbus(property)]
    fn version(&self) -> u32 {
        VERSION
    }

    #[zbus(property)]
    async fn device(&self) -> HashMap<String, OwnedValue> {
        let s = self.core.state.lock().await;
        let mut m = HashMap::new();
        m.insert("id".into(), ov(s.keys.id()));
        m.insert("name".into(), ov(s.settings.name.clone()));
        m.insert("kind".into(), ov(s.kind.as_str()));
        m
    }

    #[zbus(property)]
    async fn reach(&self) -> String {
        self.core.state.lock().await.settings.reach.as_str().into()
    }

    #[zbus(property)]
    async fn reach_reverts_at(&self) -> i64 {
        self.core.state.lock().await.settings.reach_reverts_at
    }

    #[zbus(property)]
    async fn ask_first(&self) -> bool {
        self.core.state.lock().await.settings.effective_ask_first()
    }

    #[zbus(property)]
    async fn radios(&self) -> HashMap<String, HashMap<String, OwnedValue>> {
        let advertising = self.core.state.lock().await.settings.reach != Reach::Nobody;
        let scanning = self.core.discovering().await;
        let lan = self.core.lan_available;
        let mut m = HashMap::new();
        let mut l = HashMap::new();
        l.insert("available".to_string(), ov(lan));
        l.insert("advertising".to_string(), ov(lan && advertising));
        l.insert("scanning".to_string(), ov(lan && scanning));
        l.insert("reason".to_string(), ov(if lan { "" } else { "no-network" }));
        m.insert("lan".to_string(), l);
        let (ble, ble_adv, ble_scan) = self.core.ble_state().await;
        let mut b = HashMap::new();
        b.insert("available".to_string(), ov(ble));
        b.insert("advertising".to_string(), ov(ble && ble_adv));
        b.insert("scanning".to_string(), ov(ble && ble_scan));
        b.insert("reason".to_string(), ov(if ble { "" } else { "no-adapter" }));
        m.insert("ble".to_string(), b);
        m
    }

    #[zbus(property)]
    async fn discovering(&self) -> bool {
        self.core.discovering().await
    }

    async fn set_reach(&self, reach: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        let r = Reach::parse(&reach).ok_or_else(|| NearbyError::InvalidArgs(format!("unknown reach {reach:?}")))?;
        self.core.set_reach(r).await?;
        Ok(())
    }

    async fn set_ask_first(&self, ask_first: bool, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        self.core.update_settings(|s| s.ask_first = ask_first).await?;
        Ok(())
    }

    async fn set_device_name(&self, name: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        let name = name.trim().to_string();
        if name.is_empty() || name.chars().count() > 63 {
            return Err(NearbyError::InvalidArgs("a name is 1 to 63 characters".into()));
        }
        self.core.update_settings(|s| s.name = name).await?;
        Ok(())
    }

    async fn start_discovery(&self, _options: HashMap<String, OwnedValue>, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        let sender = check_caller(conn, &hdr, false).await?;
        self.core.start_discovery(&sender).await;
        Ok(())
    }

    async fn stop_discovery(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        let sender = check_caller(conn, &hdr, false).await?;
        self.core.stop_discovery(&sender, false).await;
        Ok(())
    }

    async fn get_devices(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<Vec<HashMap<String, OwnedValue>>, NearbyError> {
        check_caller(conn, &hdr, false).await?;
        let s = self.core.state.lock().await;
        let mut list: Vec<&Device> = s.devices.values().collect();
        list.sort_by(|a, b| a.trust.cmp(&b.trust).then(a.name.cmp(&b.name)));
        Ok(list.into_iter().map(device_dict).collect())
    }

    async fn get_trusted(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<Vec<HashMap<String, OwnedValue>>, NearbyError> {
        check_caller(conn, &hdr, false).await?;
        let s = self.core.state.lock().await;
        Ok(s.trust
            .peers()
            .map(|p| {
                let seen = s.devices.get(&p.id());
                device_dict(&Device {
                    id: p.id(),
                    name: p.name.clone(),
                    verified: p.trust != crate::trust::Trust::Blocked,
                    trust: p.trust,
                    contact: p.contact.clone(),
                    kind: p.kind.clone(),
                    services: seen.map(|d| d.services.clone()).unwrap_or_default(),
                    radios: seen.map(|d| d.radios.clone()).unwrap_or_default(),
                    last_seen: seen.map(|d| d.last_seen).unwrap_or(0),
                    addrs: vec![],
                    key: p.public(),
                })
            })
            .collect())
    }

    async fn start_pairing(&self, device_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<String, NearbyError> {
        check_caller(conn, &hdr, true).await?;
        Ok(self.core.start_pairing(&device_id).await?)
    }

    async fn submit_pairing_code(&self, pairing_id: String, code: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        Ok(self.core.submit_code(&pairing_id, &code).await?)
    }

    async fn cancel_pairing(&self, pairing_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_approval_caller(conn, &hdr).await?;
        Ok(self.core.cancel_pairing(&pairing_id).await?)
    }

    async fn trust(&self, device_id: String, r#as: String, options: HashMap<String, OwnedValue>, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        let contact = options.get("contact").and_then(|v| String::try_from(v.try_clone().ok()?).ok()).unwrap_or_default();
        Ok(self.core.trust(&device_id, &r#as, &contact).await?)
    }

    async fn forget(&self, device_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        Ok(self.core.forget(&device_id).await?)
    }

    async fn block(&self, device_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        Ok(self.core.block(&device_id, true).await?)
    }

    async fn unblock(&self, device_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), NearbyError> {
        check_caller(conn, &hdr, true).await?;
        Ok(self.core.block(&device_id, false).await?)
    }

    #[zbus(signal)]
    async fn devices_changed(emitter: &SignalEmitter<'_>, added_or_changed: Vec<HashMap<String, OwnedValue>>, removed_ids: Vec<String>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn pairing_code_shown(emitter: &SignalEmitter<'_>, pairing_id: &str, peer: HashMap<String, OwnedValue>, code: &str) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn pairing_finished(emitter: &SignalEmitter<'_>, pairing_id: &str, outcome: &str, device_id: &str) -> zbus::Result<()>;
}

/// Serve the bus: export the objects, own the name, relay core notices as signals, and release the
/// discovery references of callers that leave the bus.
pub async fn serve(core: Arc<Core>, mut notices: tokio::sync::mpsc::UnboundedReceiver<Notice>) -> zbus::Result<zbus::Connection> {
    let conn = zbus::connection::Builder::session()?
        .serve_at(NEARBY_PATH, Nearby { core: core.clone() })?
        .name(NEARBY_NAME)?
        .build()
        .await?;
    let iface = conn.object_server().interface::<_, Nearby>(NEARBY_PATH).await?;
    tokio::spawn(async move {
        while let Some(n) = notices.recv().await {
            let e = iface.signal_emitter();
            let r = match n {
                Notice::DevicesChanged { changed, removed } => Nearby::devices_changed(e, changed.iter().map(device_dict).collect(), removed).await,
                Notice::PairingCodeShown { pairing_id, peer, code } => Nearby::pairing_code_shown(e, &pairing_id, device_dict(&peer), &code).await,
                Notice::PairingFinished { pairing_id, outcome, device_id } => Nearby::pairing_finished(e, &pairing_id, &outcome, &device_id).await,
                Notice::SettingsChanged => {
                    let i = iface.get().await;
                    let _ = i.reach_changed(e).await;
                    let _ = i.reach_reverts_at_changed(e).await;
                    let _ = i.ask_first_changed(e).await;
                    let _ = i.radios_changed(e).await;
                    i.device_changed(e).await
                }
                Notice::DiscoveringChanged => {
                    let i = iface.get().await;
                    let _ = i.radios_changed(e).await;
                    i.discovering_changed(e).await
                }
            };
            if let Err(err) = r {
                eprintln!("luma-nearbyd: signal: {err}");
            }
        }
    });
    let dbus = zbus::fdo::DBusProxy::new(&conn).await?;
    let mut owners = dbus.receive_name_owner_changed().await?;
    tokio::spawn(async move {
        while let Some(sig) = owners.next().await {
            let Ok(a) = sig.args() else { continue };
            if a.name().starts_with(':') && a.new_owner().is_none() {
                core.stop_discovery(a.name().as_str(), true).await;
            }
        }
    });
    Ok(conn)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    use std::path::{Path, PathBuf};

    // The keys of image/luma-desktop/rootfs/usr/lib/luma-os/session-shells.d/gnome.conf this reads
    // (tests/unit/test_session_shell_providers.py holds that file to them).
    const GNOME_CONF: &str = "# comment\nLabel=GNOME Shell\nDesktops=gnome;GNOME;gdm\nBusName=org.gnome.Shell\nExecutables=/usr/bin/gnome-shell\nPostureReporter=org.gnome.Shell\n";

    fn folder(name: &str) -> (PathBuf, u32) {
        let dir = std::env::temp_dir().join(format!("nearbyd-shells-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o755)).unwrap();
        let uid = std::fs::metadata(&dir).unwrap().uid();
        (dir, uid)
    }

    fn write(dir: &Path, name: &str, text: &str, mode: u32) {
        let file = dir.join(name);
        std::fs::write(&file, text).unwrap();
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(mode)).unwrap();
    }

    fn today() -> Vec<String> {
        ["/usr/bin/gnome-shell", "/usr/bin/gnome-control-center", "/usr/libexec/luma-nearbyd"].map(String::from).to_vec()
    }

    #[test]
    fn gnome_admits_what_it_always_did() {
        let (dir, uid) = folder("gnome");
        write(&dir, "gnome.conf", GNOME_CONF, 0o644);
        assert_eq!(trusted_programs(&dir, uid), today());
        // No folder, or a gnome.conf from before Executables=: the same list.
        assert_eq!(trusted_programs(&dir.join("missing"), uid), today());
        write(&dir, "gnome.conf", "BusName=org.gnome.Shell\n", 0o644);
        assert_eq!(trusted_programs(&dir, uid), today());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn an_added_provider_is_admitted_and_others_are_not() {
        let (dir, uid) = folder("plasma");
        write(&dir, "gnome.conf", GNOME_CONF, 0o644);
        write(&dir, "plasma.conf", "Desktops=KDE\nBusName=org.kde.plasmashell\nExecutables=/usr/bin/plasmashell\n", 0o644);
        let programs = trusted_programs(&dir, uid);
        assert!(programs.iter().any(|p| p == "/usr/bin/plasmashell"));
        assert!(programs.iter().any(|p| p == "/usr/bin/gnome-shell"));
        assert!(!programs.iter().any(|p| p == "/usr/bin/kwin_wayland" || p == "/usr/bin/evil"));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn approvers_are_their_own_list() {
        let (dir, uid) = folder("approvers");
        write(&dir, "gnome.conf", GNOME_CONF, 0o644);
        // No approver file (GNOME today): nobody, and the restricted list is unchanged.
        assert!(session_approvers(&dir, uid).is_empty());
        write(&dir, "luma-approvals.conf", "BusName=org.projectluma.Approvals1\nApprovers=/usr/libexec/luma-approvals\n", 0o644);
        assert_eq!(session_approvers(&dir, uid), vec![("/usr/libexec/luma-approvals".to_string(), "org.projectluma.Approvals1".to_string())]);
        assert_eq!(trusted_programs(&dir, uid), today(), "an approver is never a restricted-method caller");
        // An approver can't name a trusted program, and needs a bus name and a file root alone can write.
        write(&dir, "evil.conf", "BusName=org.example.Evil\nApprovers=/usr/bin/gnome-shell;/usr/bin/evil\n", 0o644);
        write(&dir, "noname.conf", "Approvers=/usr/bin/noname\n", 0o644);
        write(&dir, "open.conf", "BusName=org.example.Open\nApprovers=/usr/bin/open\n", 0o666);
        let approvers: Vec<String> = session_approvers(&dir, uid).into_iter().map(|(path, _)| path).collect();
        assert_eq!(approvers, vec!["/usr/bin/evil".to_string(), "/usr/libexec/luma-approvals".to_string()]);
        assert!(session_approvers(&dir, uid + 1).is_empty());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn only_files_root_alone_can_write_count() {
        let (dir, uid) = folder("untrusted");
        write(&dir, "gnome.conf", GNOME_CONF, 0o644);
        write(&dir, "open.conf", "BusName=org.example.Open\nExecutables=/usr/bin/open\n", 0o664);
        write(&dir, "noname.conf", "Executables=/usr/bin/noname\n", 0o644);
        write(&dir, "relative.conf", "BusName=org.example.Rel\nExecutables=bin/rel;/usr/bin/../bin/sh;/usr/bin/ok\n", 0o644);
        std::os::unix::fs::symlink(dir.join("gnome.conf"), dir.join("link.conf")).unwrap();
        let programs = trusted_programs(&dir, uid);
        let expected: Vec<String> =
            ["/usr/bin/gnome-shell", "/usr/bin/ok", "/usr/bin/gnome-control-center", "/usr/libexec/luma-nearbyd"].map(String::from).to_vec();
        assert_eq!(programs, expected);
        assert!(!programs.iter().any(|p| p == "/usr/bin/open" || p == "/usr/bin/noname" || p == "bin/rel" || p == "/usr/bin/../bin/sh"));
        assert!(programs.iter().any(|p| p == "/usr/bin/ok"));
        // A folder others can write: only the default shell.
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o777)).unwrap();
        assert_eq!(trusted_programs(&dir, uid), today());
        // Not root's at all.
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o755)).unwrap();
        assert_eq!(trusted_programs(&dir, uid + 1), today());
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
