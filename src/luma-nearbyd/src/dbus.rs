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
    ["/usr/bin/gnome-shell", "/usr/bin/gnome-control-center", "/usr/libexec/luma-nearbyd"].iter().any(|p| exe == std::path::Path::new(p))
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
        check_caller(conn, &hdr, true).await?;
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
