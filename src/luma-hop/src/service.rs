// SPDX-License-Identifier: Apache-2.0
//! org.projectluma.Hop1 on the session bus (docs/hop/api.md).
use crate::host::{Event, Session, State};
use std::collections::HashMap;
use std::sync::Arc;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::Value;

pub const PATH: &str = "/org/projectluma/Hop1";
pub const NAME: &str = "org.projectluma.Hop1";

pub struct Hop { pub state: Arc<State>, pub dir: crate::peers::Directory, pub allowed: bool, pub listening: bool }

type Dict = HashMap<String, Value<'static>>;

pub fn dict(s: &Session) -> Dict {
    let mut d = Dict::new();
    d.insert("id".into(), Value::from(s.id.clone()));
    d.insert("direction".into(), Value::from(s.direction.to_string()));
    d.insert("device".into(), Value::from(s.device.clone()));
    d.insert("name".into(), Value::from(s.name.clone()));
    d.insert("state".into(), Value::from(s.state.to_string()));
    d.insert("route".into(), Value::from(s.route.as_str().to_string()));
    d.insert("rtt_ms".into(), Value::from(s.rtt_ms));
    d.insert("started".into(), Value::from(s.started));
    d.insert("target".into(), Value::from(s.auth.target.clone()));
    d.insert("error".into(), Value::from(s.auth.error.clone()));
    d.insert("attempts_left".into(), Value::from(s.auth.attempts_left));
    d.insert("retry_after".into(), Value::from(s.auth.retry_after));
    d
}

fn denied() -> zbus::fdo::Error { zbus::fdo::Error::AccessDenied("sandboxed callers may not use Hop".into()) }

/// Flatpak and Snap apps, and anything we cannot place, are refused.
async fn sandboxed(conn: &zbus::Connection, hdr: &zbus::message::Header<'_>) -> bool {
    let Some(sender) = hdr.sender() else { return true };
    let Ok(dbus) = zbus::fdo::DBusProxy::new(conn).await else { return true };
    let Ok(pid) = dbus.get_connection_unix_process_id(sender.clone().into()).await else { return true };
    if std::path::Path::new(&format!("/proc/{pid}/root/.flatpak-info")).exists() { return true; }
    let cg = std::fs::read_to_string(format!("/proc/{pid}/cgroup")).unwrap_or_default();
    cg.contains("app-flatpak-") || cg.contains("/snap.")
}

#[zbus::interface(name = "org.projectluma.Hop1")]
impl Hop {
    #[zbus(property)]
    fn allowed(&self) -> bool { self.allowed }
    #[zbus(property)]
    fn listening(&self) -> bool { self.listening }
    #[zbus(property)]
    fn sessions(&self) -> Vec<Dict> { self.state.list().iter().map(dict).collect() }

    async fn stop(&self, id: String, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<()> {
        if sandboxed(c, &h).await { return Err(denied()); }
        self.state.stop(&id);
        Ok(())
    }
    async fn stop_all(&self, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<()> {
        if sandboxed(c, &h).await { return Err(denied()); }
        for s in self.state.list() { self.state.stop(&s.id); }
        Ok(())
    }
    async fn approve(&self, request: String, allow: bool, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<()> {
        if sandboxed(c, &h).await { return Err(denied()); }
        if let Some(tx) = self.state.approvals.lock().unwrap().remove(&request) { let _ = tx.send(allow); }
        Ok(())
    }
    async fn peers(&self, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<Vec<Dict>> {
        if sandboxed(c, &h).await { return Err(denied()); }
        Ok(self.dir.list().into_iter().filter(|p| p.hosts).map(|p| {
            let mut d = Dict::new();
            d.insert("device".into(), Value::from(p.device));
            d.insert("name".into(), Value::from(p.name));
            d.insert("class".into(), Value::from(p.class));
            d.insert("same_network".into(), Value::from(p.same_network));
            d
        }).collect())
    }
    async fn connect(&self, device: String, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<String> {
        if sandboxed(c, &h).await { return Err(denied()); }
        let Some(peer) = self.dir.find(&device) else { return Err(zbus::fdo::Error::InvalidArgs("no such device offers Hop".into())) };
        // The session runs here; the Shell's auth box answers with Authenticate and the RDP client opens once in.
        Ok(crate::viewer::start(self.state.clone(), peer))
    }
    /// The password for an outgoing session's target, from the Shell's auth box. It goes into the tunnel only.
    async fn authenticate(&self, id: String, password: String, #[zbus(connection)] c: &zbus::Connection, #[zbus(header)] h: zbus::message::Header<'_>) -> zbus::fdo::Result<()> {
        if sandboxed(c, &h).await { return Err(denied()); }
        let tx = self.state.passwords.lock().unwrap().get(&id).cloned();
        match tx {
            Some(tx) => tx.try_send(password).map_err(|_| zbus::fdo::Error::Failed("no password is being asked for".into())),
            None => Err(zbus::fdo::Error::InvalidArgs("no such session".into())),
        }
    }

    #[zbus(signal)]
    pub async fn peers_changed(e: &SignalEmitter<'_>) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn session_changed(e: &SignalEmitter<'_>, session: Dict) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn session_ended(e: &SignalEmitter<'_>, id: &str, reason: &str) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn approval_requested(e: &SignalEmitter<'_>, request: &str, who: Dict) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn approval_withdrawn(e: &SignalEmitter<'_>, request: &str) -> zbus::Result<()>;
}

/// Turn host events into signals, property changes and the fallback notification.
pub async fn pump(conn: zbus::Connection, mut rx: tokio::sync::mpsc::UnboundedReceiver<Event>) {
    let Ok(iface) = conn.object_server().interface::<_, Hop>(PATH).await else { return };
    let mut notes: HashMap<String, u32> = HashMap::new();
    while let Some(e) = rx.recv().await {
        let em = iface.signal_emitter();
        match e {
            Event::Changed(s) => {
                let _ = Hop::session_changed(em, dict(&s)).await;
                if s.direction == "incoming" && s.state == "active" && !notes.contains_key(&s.id) {
                    if let Some(n) = notify(&conn, &s, 0).await { notes.insert(s.id.clone(), n); }
                }
            }
            Event::Ended(id, reason) => {
                let _ = Hop::session_ended(em, &id, reason).await;
                if let Some(n) = notes.remove(&id) { close(&conn, n).await; }
            }
            Event::Approval(req, device, name) => {
                let mut who = Dict::new();
                who.insert("device".into(), Value::from(device));
                who.insert("name".into(), Value::from(name));
                let _ = Hop::approval_requested(em, &req, who).await;
            }
            Event::Withdrawn(req) => { let _ = Hop::approval_withdrawn(em, &req).await; }
        }
        let _ = iface.get().await.sessions_changed(em).await;
    }
}

/// "Being viewed from <name>" with Stop, unless the shell's indicator owns org.projectluma.HopIndicator.
async fn notify(conn: &zbus::Connection, s: &Session, replaces: u32) -> Option<u32> {
    let dbus = zbus::fdo::DBusProxy::new(conn).await.ok()?;
    if dbus.name_has_owner("org.projectluma.HopIndicator".try_into().ok()?).await.unwrap_or(false) { return None; }
    let mut hints: HashMap<&str, Value> = HashMap::new();
    hints.insert("resident", Value::from(true));
    hints.insert("urgency", Value::from(2u8));
    hints.insert("x-luma-hop-session", Value::from(s.id.as_str()));
    let r = conn.call_method(Some("org.freedesktop.Notifications"), "/org/freedesktop/Notifications", Some("org.freedesktop.Notifications"), "Notify",
        &("Hop", replaces, "video-display", format!("Being viewed from {}", s.name), "Another of your devices is using this one.",
          vec!["stop", "Stop"], hints, 0i32)).await.ok()?;
    r.body().deserialize::<u32>().ok()
}

async fn close(conn: &zbus::Connection, id: u32) {
    let _ = conn.call_method(Some("org.freedesktop.Notifications"), "/org/freedesktop/Notifications", Some("org.freedesktop.Notifications"), "CloseNotification", &(id,)).await;
}

/// Stop pressed on the fallback notification.
pub async fn watch_stop(conn: zbus::Connection, state: Arc<State>) {
    use futures_util::StreamExt;
    let Ok(rule) = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal)
        .interface("org.freedesktop.Notifications").and_then(|b| b.member("ActionInvoked")).map(|b| b.build()) else { return };
    let Ok(mut stream) = zbus::MessageStream::for_match_rule(rule, &conn, None).await else { return };
    while let Some(Ok(m)) = stream.next().await {
        if let Ok((_id, action)) = m.body().deserialize::<(u32, String)>() {
            if action == "stop" { for s in state.list() { if s.direction == "incoming" { state.stop(&s.id); } } }
        }
    }
}
