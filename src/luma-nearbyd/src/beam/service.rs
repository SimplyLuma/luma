// SPDX-License-Identifier: Apache-2.0
//! Beam1, Beam1.Receiver, Beam1.Session and Beam1.RouteHost objects.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use tokio::sync::Mutex;
use zbus::message::Header;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{ObjectPath, OwnedObjectPath, OwnedValue, Value};

use super::codes::{Codes, Verdict};
use super::routes::{self, Descriptor, ROUTE_IFACE, ROUTE_PATH};
use super::screens::{Caps, Entry, RouteMeta, Table, View};
use crate::core::Core;
use crate::dbus::{check_approval_caller, check_caller, ov};
use crate::trust::{Reach, Trust};

pub const BEAM_NAME: &str = "org.projectluma.Beam1";
pub const BEAM_PATH: &str = "/org/projectluma/Beam1";
pub const HOST_PATH: &str = "/org/projectluma/Beam1/RouteHost";
const VERSION: u32 = 1;
const APPROVAL_TIMEOUT: Duration = Duration::from_secs(30);
type Dict = HashMap<String, OwnedValue>;

#[derive(Debug, zbus::DBusError)]
#[zbus(prefix = "org.projectluma.Beam1.Error")]
pub enum BeamError {
    #[zbus(error)]
    ZBus(zbus::Error),
    NotFound(String),
    InvalidArgs(String),
    PermissionDenied(String),
    Unsupported(String),
    Unavailable(String),
    Busy(String),
    RouteFailed(String),
    Failed(String),
}

impl From<crate::dbus::NearbyError> for BeamError {
    fn from(e: crate::dbus::NearbyError) -> Self {
        match e {
            crate::dbus::NearbyError::PermissionDenied(m) => BeamError::PermissionDenied(m),
            other => BeamError::Failed(format!("{other:?}")),
        }
    }
}

struct Session {
    path: OwnedObjectPath,
    role: String,
    route: String,
    cast_id: String,
    screen: String,
    screen_name: String,
    peer: BTreeMap<String, String>,
    mode: String,
    state: String,
    end_reason: String,
    end_message: String,
    audio: bool,
    input_allowed: bool,
    started: i64,
}

struct Approval {
    route: String,
    request: Dict,
}

#[derive(Default)]
struct Inner {
    table: Option<Table>,
    descs: BTreeMap<String, Descriptor>,
    running: BTreeSet<String>,
    discovery: BTreeSet<String>,
    sessions: BTreeMap<u32, Session>,
    next_session: u32,
    approvals: BTreeMap<String, Approval>,
    next_request: u32,
    /// Built-in route casts by cast id.
    links: BTreeMap<String, Link>,
    /// Beam approvals waiting for Respond (or the timeout).
    waiters: BTreeMap<String, tokio::sync::oneshot::Sender<String>>,
    codes: Codes,
}

/// A built-in `beam` cast: its nearby session, its engine once started, and the code channel while it waits
/// on `needs-code`.
#[derive(Default)]
struct Link {
    conn: Option<quinn::Connection>,
    engine: Option<zbus::Connection>,
    code: Option<tokio::sync::mpsc::UnboundedSender<String>>,
}

pub struct Beam {
    core: Arc<Core>,
    conn: zbus::Connection,
    inner: Mutex<Inner>,
}

fn table(i: &mut Inner) -> &mut Table {
    i.table.get_or_insert_with(|| Table::load(Some(&crate::store::state_dir())))
}

fn meta(i: &Inner) -> BTreeMap<String, RouteMeta> {
    let mut m: BTreeMap<String, RouteMeta> = i.descs.iter().map(|(k, d)| (k.clone(), d.meta())).collect();
    m.insert("beam".into(), RouteMeta { class: "beam".into(), priority: 0, protocols: vec!["beam".into()] });
    m
}

fn screen_dict(id: &str, v: &View, t: &Table) -> Dict {
    let s = &t.screens[id];
    let mut d = Dict::new();
    d.insert("id".into(), ov(id));
    d.insert("name".into(), ov(v.name.as_str()));
    d.insert("kind".into(), ov(v.kind.as_str()));
    d.insert("trust".into(), ov(v.trust.as_str()));
    d.insert("verified".into(), ov(v.verified));
    d.insert("modes".into(), ov(v.modes.clone()));
    d.insert("route".into(), ov(v.route.as_str()));
    d.insert("routes".into(), ov(v.routes.iter().map(|(a, b)| (a.clone(), b.clone())).collect::<HashMap<String, String>>()));
    d.insert("default_mode".into(), ov(v.default_mode.as_str()));
    d.insert("media_only".into(), ov(v.media_only));
    d.insert("needs_code".into(), ov(v.needs_code));
    d.insert("audio".into(), ov(v.audio));
    d.insert("input".into(), ov(v.input.clone()));
    d.insert("available".into(), ov(v.available));
    d.insert("reason".into(), ov(v.reason.as_str()));
    d.insert("probing".into(), ov(s.probing));
    d.insert("pinned".into(), ov(s.prefs.pinned));
    d.insert("last_seen".into(), ov(s.last_seen));
    d.insert("protocols".into(), ov(v.protocols.clone()));
    d
}


fn session_path(n: u32) -> OwnedObjectPath {
    OwnedObjectPath::try_from(format!("{BEAM_PATH}/sessions/{n}")).unwrap()
}

impl Beam {
    async fn route_proxy(&self, name: &str) -> Result<zbus::Proxy<'static>, BeamError> {
        let bus = self.inner.lock().await.descs.get(name).map(|d| d.bus_name.clone()).ok_or_else(|| BeamError::NotFound(format!("route {name}")))?;
        Ok(zbus::Proxy::new(&self.conn, bus, ROUTE_PATH, ROUTE_IFACE).await?)
    }

    /// The owner of a route's bus name runs its descriptor's Exec.
    async fn owner_ok(&self, d: &Descriptor) -> bool {
        let Ok(dbus) = zbus::fdo::DBusProxy::new(&self.conn).await else { return false };
        let Ok(name) = zbus::names::BusName::try_from(d.bus_name.as_str()) else { return false };
        match dbus.get_connection_unix_process_id(name).await {
            Ok(pid) => routes::runs(pid, &d.exec),
            Err(_) => false,
        }
    }

    /// Which route a RouteHost caller is, by its executable.
    async fn caller_route(&self, hdr: &Header<'_>) -> Result<String, BeamError> {
        let sender = hdr.sender().map(|s| s.to_string()).unwrap_or_default();
        let dbus = zbus::fdo::DBusProxy::new(&self.conn).await?;
        let pid = dbus
            .get_connection_unix_process_id(zbus::names::BusName::try_from(sender.as_str()).map_err(|e| BeamError::Failed(e.to_string()))?)
            .await
            .map_err(|e| BeamError::Failed(e.to_string()))?;
        let descs = self.inner.lock().await.descs.clone();
        descs.values().find(|d| routes::runs(pid, &d.exec)).map(|d| d.name.clone()).ok_or_else(|| BeamError::PermissionDenied("not a registered route".into()))
    }

    /// Start a route (bus activation) and follow its signals; checks the owner first.
    async fn ensure_route(self: &Arc<Self>, name: &str) -> Result<(), BeamError> {
        let d = self.inner.lock().await.descs.get(name).cloned().ok_or_else(|| BeamError::NotFound(format!("route {name}")))?;
        let proxy = self.route_proxy(name).await?;
        // Reading a property activates the bus name.
        let _: zbus::Result<u32> = proxy.get_property("Version").await;
        if !self.owner_ok(&d).await {
            return Err(BeamError::RouteFailed(format!("{} is not served by {}", d.bus_name, d.exec.display())));
        }
        if !self.inner.lock().await.running.insert(name.to_string()) {
            return Ok(());
        }
        let me = self.clone();
        let route = name.to_string();
        let mut screens = proxy.receive_signal("ScreensChanged").await?;
        let mut casts = proxy.receive_signal("CastChanged").await?;
        let mut owner = proxy.receive_owner_changed().await?;
        tokio::spawn(async move {
            loop {
                tokio::select! {
                    m = screens.next() => {
                        let Some(m) = m else { break };
                        if let Ok((added, removed)) = m.body().deserialize::<(Vec<Dict>, Vec<String>)>() {
                            me.route_screens(&route, added, removed).await;
                        }
                    }
                    m = casts.next() => {
                        let Some(m) = m else { break };
                        if let Ok((cast_id, state, details)) = m.body().deserialize::<(String, String, Dict)>() {
                            me.cast_changed(&route, &cast_id, &state, &details).await;
                        }
                    }
                    o = owner.next() => {
                        if matches!(o, Some(None) | None) {
                            me.route_gone(&route).await;
                            break;
                        }
                    }
                }
            }
        });
        if let Ok((list,)) = proxy.call::<_, _, (Vec<Dict>,)>("GetScreens", &()).await {
            self.route_screens(name, list, vec![]).await;
        }
        Ok(())
    }

    async fn emit_screens(&self, changed: Vec<String>, removed: Vec<String>) {
        if changed.is_empty() && removed.is_empty() {
            return;
        }
        let dicts = {
            let mut i = self.inner.lock().await;
            let m = meta(&i);
            let t = table(&mut i);
            changed.iter().filter_map(|id| t.view(id, &m).map(|v| screen_dict(id, &v, t))).collect::<Vec<_>>()
        };
        if let Ok(e) = SignalEmitter::new(&self.conn, BEAM_PATH) {
            let _ = BeamIface::screens_changed(&e, dicts, removed).await;
        }
    }

    async fn route_screens(&self, route: &str, added: Vec<Dict>, removed: Vec<String>) {
        let (mut c, mut r) = (vec![], vec![]);
        {
            let mut i = self.inner.lock().await;
            let t = table(&mut i);
            for d in &added {
                if let Some(e) = routes::entry(route, d) {
                    let (c1, r1) = t.upsert(e);
                    c.extend(c1);
                    r.extend(r1);
                }
            }
            for ep in &removed {
                let (c1, r1) = t.remove(route, ep);
                c.extend(c1);
                r.extend(r1);
            }
        }
        c.sort();
        c.dedup();
        c.retain(|x| !r.contains(x));
        self.emit_screens(c, r).await;
    }

    async fn route_gone(&self, route: &str) {
        let (c, r, ended) = {
            let mut i = self.inner.lock().await;
            i.running.remove(route);
            let (c, r) = table(&mut i).drop_route(route);
            let ended: Vec<String> = i.sessions.values().filter(|s| s.route == route && s.state != "ended").map(|s| s.cast_id.clone()).collect();
            (c, r, ended)
        };
        for cast in ended {
            let mut d = Dict::new();
            d.insert("reason".into(), ov("route-error"));
            d.insert("message".into(), ov("The route stopped."));
            self.cast_changed(route, &cast, "ended", &d).await;
        }
        self.emit_screens(c, r).await;
    }

    async fn cast_changed(&self, route: &str, cast_id: &str, state: &str, details: &Dict) {
        let (path, emit_state, stats, media) = {
            let mut i = self.inner.lock().await;
            let Some(s) = i.sessions.values_mut().find(|s| s.route == route && s.cast_id == cast_id) else { return };
            let known = ["connecting", "needs-code", "waiting-approval", "starting", "active", "paused", "stopping", "ended"];
            let state = if known.contains(&state) { state } else if s.started > 0 { "ended" } else { "connecting" };
            let changed = s.state != state;
            s.state = state.to_string();
            if state == "active" && s.started == 0 {
                s.started = crate::core::now();
            }
            if state == "ended" {
                s.end_reason = Some(routes::s(details, "reason")).filter(|r| !r.is_empty()).unwrap_or_else(|| "route-error".into());
                s.end_message = routes::s(details, "message");
            }
            let get = |k: &str| match details.get(k).map(|v| &**v) {
                Some(Value::Dict(_)) => details.get(k).and_then(|v| v.try_clone().ok()),
                _ => None,
            };
            (s.path.clone(), changed.then(|| (state.to_string(), s.end_reason.clone())), get("stats"), get("media_status"))
        };
        let Ok(e) = SignalEmitter::new(&self.conn, path.clone()) else { return };
        if let Some((state, reason)) = emit_state {
            if let Ok(iface) = self.conn.object_server().interface::<_, SessionIface>(&path).await {
                let _ = iface.get().await.state_changed(&e).await;
            }
            let _ = SessionIface::state_signal(&e, &state, if state == "ended" { &reason } else { "" }).await;
        }
        if let Some(v) = stats.and_then(|v| Dict::try_from(v).ok()) {
            let _ = SessionIface::stats(&e, v).await;
        }
        if let Some(v) = media.and_then(|v| Dict::try_from(v).ok()) {
            let _ = SessionIface::media_status(&e, v).await;
        }
    }

    /// Luma receivers nearbyd sees become `beam` route entries.
    async fn refresh_beam_entries(&self) {
        let devices: Vec<crate::core::Device> = self.core.state.lock().await.devices.values().cloned().collect();
        let (mut c, mut r) = (vec![], vec![]);
        {
            let mut i = self.inner.lock().await;
            let t = table(&mut i);
            let live: BTreeSet<String> = devices.iter().filter(|d| d.services.iter().any(|s| s == "beam-in") && d.trust != Trust::Blocked).map(|d| d.id.clone()).collect();
            let stale: Vec<String> = t.screens.values().flat_map(|s| s.entries.iter()).filter(|e| e.route == "beam" && !live.contains(&e.endpoint_id)).map(|e| e.endpoint_id.clone()).collect();
            for ep in stale {
                let (c1, r1) = t.remove("beam", &ep);
                c.extend(c1);
                r.extend(r1);
            }
            for d in devices.iter().filter(|d| live.contains(&d.id)) {
                let e = Entry {
                    route: "beam".into(),
                    endpoint_id: d.id.clone(),
                    name: d.name.clone(),
                    kind: d.kind.clone(),
                    identifiers: vec![format!("nearby:{}", d.id)],
                    addresses: d.addrs.iter().map(|a| a.ip().to_string()).collect(),
                    available: true,
                    reason: String::new(),
                    modes_hint: ["mirror", "extend", "window", "media"].iter().map(|s| s.to_string()).collect(),
                    trust: d.trust.as_str().into(),
                    verified: d.verified,
                };
                let same = t.locate("beam", &d.id).and_then(|id| t.screens.get(&id)).and_then(|s| s.entries.iter().find(|x| x.route == "beam" && x.endpoint_id == d.id)).map(|x| *x == e).unwrap_or(false);
                if !same {
                    let (c1, r1) = t.upsert(e);
                    c.extend(c1);
                    r.extend(r1);
                }
            }
        }
        c.sort();
        c.dedup();
        c.retain(|x| !r.contains(x));
        self.emit_screens(c, r).await;
    }

    fn beam_caps(trust: &str) -> Caps {
        Caps {
            modes: ["mirror", "extend", "window", "media"].iter().map(|s| s.to_string()).collect(),
            audio: true,
            input: ["pointer", "keyboard", "touch"].iter().map(|s| s.to_string()).collect(),
            pairing: if trust == "everyone" { "code".into() } else { "none".into() },
            latency: "low".into(),
            ready: true,
            at: crate::core::now(),
        }
    }

    async fn receiver_settings(&self) -> Dict {
        let s = self.core.state.lock().await;
        let mut d = Dict::new();
        d.insert("enabled".into(), ov(s.settings.receiver_enabled && s.settings.reach != Reach::Nobody));
        d.insert("name".into(), ov(s.settings.name.as_str()));
        d.insert("reach".into(), ov(s.settings.reach.as_str()));
        d.insert("room_mode".into(), ov(s.settings.room_mode));
        d
    }

    /// Push receiver settings to every in route and emit the Receiver properties.
    async fn receiver_changed(self: &Arc<Self>) {
        let settings = self.receiver_settings().await;
        let ins: Vec<String> = self.inner.lock().await.descs.values().filter(|d| d.direction == "in").map(|d| d.name.clone()).collect();
        for name in ins {
            let enabled = routes::b(&settings, "enabled", false);
            if enabled && self.ensure_route(&name).await.is_err() {
                continue;
            }
            if let Ok(p) = self.route_proxy(&name).await {
                let s2: Dict = settings.iter().map(|(k, v)| (k.clone(), v.try_clone().unwrap())).collect();
                let _: zbus::Result<()> = p.call("SetReceiverSettings", &(s2,)).await;
            }
        }
        if let Ok(iface) = self.conn.object_server().interface::<_, ReceiverIface>(BEAM_PATH).await {
            let i = iface.get().await;
            let e = iface.signal_emitter();
            let _ = i.enabled_changed(e).await;
            let _ = i.name_changed(e).await;
            let _ = i.reach_changed(e).await;
            let _ = i.room_mode_changed(e).await;
            let _ = i.room_code_required_changed(e).await;
            let _ = i.room_code_changed(e).await;
        }
    }

    async fn new_session(&self, role: &str, route: &str, cast_id: &str, screen: &str, screen_name: &str, mode: &str, peer: BTreeMap<String, String>, audio: bool, input: bool) -> OwnedObjectPath {
        let (n, path) = {
            let mut i = self.inner.lock().await;
            i.next_session += 1;
            let n = i.next_session;
            let path = session_path(n);
            i.sessions.insert(n, Session {
                path: path.clone(),
                role: role.into(),
                route: route.into(),
                cast_id: cast_id.into(),
                screen: screen.into(),
                screen_name: screen_name.into(),
                peer,
                mode: mode.into(),
                state: "connecting".into(),
                end_reason: String::new(),
                end_message: String::new(),
                audio,
                input_allowed: input,
                started: 0,
            });
            // Ended sessions are kept for the last eight only.
            let ended: Vec<u32> = i.sessions.iter().filter(|(_, s)| s.state == "ended").map(|(k, _)| *k).collect();
            for k in ended.iter().take(ended.len().saturating_sub(8)) {
                i.sessions.remove(k);
            }
            (n, path)
        };
        let _ = self.conn.object_server().at(&path, SessionIface { n, beam: self.self_ref() }).await;
        if let Ok(iface) = self.conn.object_server().interface::<_, BeamIface>(BEAM_PATH).await {
            let _ = iface.get().await.sessions_changed(iface.signal_emitter()).await;
        }
        path
    }

    fn self_ref(&self) -> Arc<Beam> {
        SELF.get().expect("beam started").clone()
    }

    async fn session_route(&self, n: u32) -> Result<(String, String, String), BeamError> {
        let i = self.inner.lock().await;
        let s = i.sessions.get(&n).ok_or_else(|| BeamError::NotFound("session".into()))?;
        if s.state == "ended" {
            return Err(BeamError::NotFound("the session has ended".into()));
        }
        Ok((s.route.clone(), s.cast_id.clone(), s.role.clone()))
    }

    async fn control(&self, n: u32, action: &str, args: Dict) -> Result<(), BeamError> {
        let (route, cast, _) = self.session_route(n).await?;
        if route == "beam" {
            return self.beam_control(&cast, action, args).await;
        }
        let p = self.route_proxy(&route).await?;
        p.call::<_, _, ()>("Control", &(cast.as_str(), action, args)).await.map_err(|e| BeamError::RouteFailed(e.to_string()))
    }
}

static SELF: std::sync::OnceLock<Arc<Beam>> = std::sync::OnceLock::new();

// ---- org.projectluma.Beam1 ----

pub struct BeamIface {
    beam: Arc<Beam>,
}

#[zbus::interface(name = "org.projectluma.Beam1")]
impl BeamIface {
    #[zbus(property)]
    fn version(&self) -> u32 {
        VERSION
    }

    #[zbus(property)]
    async fn discovering(&self) -> bool {
        !self.beam.inner.lock().await.discovery.is_empty()
    }

    #[zbus(property)]
    fn sender_modes(&self) -> Vec<String> {
        ["mirror", "extend", "window", "stage", "media"].iter().map(|s| s.to_string()).collect()
    }

    #[zbus(property)]
    async fn sessions(&self) -> Vec<OwnedObjectPath> {
        self.beam.inner.lock().await.sessions.values().filter(|s| s.state != "ended").map(|s| s.path.clone()).collect()
    }

    async fn start_discovery(&self, _options: Dict, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection, #[zbus(signal_emitter)] e: SignalEmitter<'_>) -> Result<(), BeamError> {
        let caller = check_caller(conn, &hdr, false).await?;
        let first = {
            let mut i = self.beam.inner.lock().await;
            let first = i.discovery.is_empty();
            i.discovery.insert(caller.clone());
            first
        };
        self.beam.core.start_discovery(&format!("beam:{caller}")).await;
        if first {
            let _ = self.discovering_changed(&e).await;
            let outs: Vec<String> = self.beam.inner.lock().await.descs.values().filter(|d| d.direction == "out").map(|d| d.name.clone()).collect();
            let beam = self.beam.clone();
            tokio::spawn(async move {
                for name in outs {
                    if let Err(err) = beam.ensure_route(&name).await {
                        eprintln!("luma-nearbyd: route {name}: {err:?}");
                        continue;
                    }
                    if let Ok(p) = beam.route_proxy(&name).await {
                        let mut o = Dict::new();
                        o.insert("purpose".into(), ov("beam"));
                        let _: zbus::Result<()> = p.call("StartDiscovery", &(o,)).await;
                        if let Ok((list,)) = p.call::<_, _, (Vec<Dict>,)>("GetScreens", &()).await {
                            beam.route_screens(&name, list, vec![]).await;
                        }
                    }
                }
                beam.refresh_beam_entries().await;
            });
        }
        Ok(())
    }

    async fn stop_discovery(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection, #[zbus(signal_emitter)] e: SignalEmitter<'_>) -> Result<(), BeamError> {
        let caller = check_caller(conn, &hdr, false).await?;
        self.beam.stop_discovery_for(&caller).await;
        let _ = self.discovering_changed(&e).await;
        Ok(())
    }

    async fn get_screens(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<Vec<Dict>, BeamError> {
        check_caller(conn, &hdr, false).await?;
        let mut i = self.beam.inner.lock().await;
        let m = meta(&i);
        let t = table(&mut i);
        Ok(t.screens.keys().filter_map(|id| t.view(id, &m).map(|v| screen_dict(id, &v, t))).collect())
    }

    async fn probe_screen(&self, screen_id: String, refresh: bool, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<Dict, BeamError> {
        check_caller(conn, &hdr, false).await?;
        let entries: Vec<(Entry, bool)> = {
            let mut i = self.beam.inner.lock().await;
            let t = table(&mut i);
            let s = t.screens.get(&screen_id).ok_or_else(|| BeamError::NotFound(screen_id.clone()))?;
            let now = crate::core::now();
            s.entries.iter().map(|e| (e.clone(), refresh || s.caps.get(&e.route).map(|c| now - c.at >= super::screens::PROBE_TTL).unwrap_or(true))).collect()
        };
        for (e, stale) in entries.into_iter().filter(|(_, stale)| *stale) {
            let _ = stale;
            let caps = if e.route == "beam" {
                Beam::beam_caps(&e.trust)
            } else {
                match self.beam.route_proxy(&e.route).await {
                    Ok(p) => {
                        let mut o = Dict::new();
                        o.insert("timeout_ms".into(), ov(3000u32));
                        match p.call::<_, _, (Dict,)>("Probe", &(e.endpoint_id.as_str(), o)).await {
                            Ok((d,)) => routes::caps(&d),
                            Err(_) => Caps { ready: false, at: crate::core::now(), ..Default::default() },
                        }
                    }
                    Err(_) => continue,
                }
            };
            table(&mut *self.beam.inner.lock().await).set_caps(&screen_id, &e.route, caps);
        }
        let d = {
            let mut i = self.beam.inner.lock().await;
            let m = meta(&i);
            let t = table(&mut i);
            let v = t.view(&screen_id, &m).ok_or_else(|| BeamError::NotFound(screen_id.clone()))?;
            screen_dict(&screen_id, &v, t)
        };
        self.beam.emit_screens(vec![screen_id], vec![]).await;
        Ok(d)
    }

    async fn cast(&self, screen_id: String, mode: String, options: Dict, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<OwnedObjectPath, BeamError> {
        check_caller(conn, &hdr, false).await?;
        let (view, entry, prefs) = {
            let mut i = self.beam.inner.lock().await;
            if i.sessions.values().any(|s| s.screen == screen_id && s.role == "sender" && s.state != "ended") {
                return Err(BeamError::Busy("a session to that screen is already running".into()));
            }
            let m = meta(&i);
            let t = table(&mut i);
            let v = t.view(&screen_id, &m).ok_or_else(|| BeamError::NotFound(screen_id.clone()))?;
            let forced = routes::s(&options, "route");
            let route = if forced.is_empty() { v.routes.get(&mode).cloned() } else { Some(forced) };
            let route = route.ok_or_else(|| BeamError::Unsupported(format!("no route for {mode}")))?;
            let s = &t.screens[&screen_id];
            let e = s.entries.iter().find(|e| e.route == route).cloned().ok_or_else(|| BeamError::Unsupported(format!("{route} does not reach that screen")))?;
            if !e.available {
                return Err(BeamError::Unavailable(e.reason.clone()));
            }
            (v, e, s.prefs.clone())
        };
        if !super::screens::MODES.contains(&mode.as_str()) {
            return Err(BeamError::InvalidArgs(format!("unknown mode {mode:?}")));
        }
        let audio = routes::b(&options, "audio", true);
        let input = routes::b(&options, "allow_input", prefs.allow_input.unwrap_or(false));
        let mut peer = BTreeMap::new();
        peer.insert("name".to_string(), view.name.clone());
        peer.insert("trust".to_string(), view.trust.clone());
        peer.insert("kind".to_string(), view.kind.clone());
        if entry.route == "beam" {
            peer.insert("device_id".to_string(), entry.endpoint_id.clone());
        }
        let cast_id = if entry.route == "beam" {
            format!("beam-{}", crate::discovery::random_instance())
        } else {
            self.beam.ensure_route(&entry.route).await?;
            let p = self.beam.route_proxy(&entry.route).await?;
            let mut fwd = Dict::new();
            for (k, v) in &options {
                if k != "route" {
                    fwd.insert(k.clone(), v.try_clone().map_err(|e| BeamError::InvalidArgs(e.to_string()))?);
                }
            }
            fwd.insert("allow_input".into(), ov(input));
            fwd.insert("audio".into(), ov(audio));
            let (id,): (String,) = p.call("Start", &(entry.endpoint_id.as_str(), mode.as_str(), fwd)).await.map_err(|e| BeamError::RouteFailed(e.to_string()))?;
            id
        };
        let path = self.beam.new_session("sender", &entry.route, &cast_id, &screen_id, &view.name, &mode, peer, audio, input).await;
        if entry.route == "beam" {
            let beam = self.beam.clone();
            let device = entry.endpoint_id.clone();
            let mut config: Dict = options.iter().filter(|(k, _)| k.as_str() != "route").filter_map(|(k, v)| v.try_clone().ok().map(|v| (k.clone(), v))).collect();
            config.insert("mode".into(), ov(mode.as_str()));
            config.insert("audio".into(), ov(audio));
            config.insert("allow_input".into(), ov(input));
            config.insert("peer_name".into(), ov(view.name.as_str()));
            tokio::spawn(async move { beam.beam_cast(&cast_id, &device, config).await });
        }
        Ok(path)
    }

    async fn set_screen_preferences(&self, screen_id: String, preferences: Dict, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        let ok = table(&mut *self.beam.inner.lock().await).set_prefs(&screen_id, |p| {
            if let Some(Value::Bool(v)) = preferences.get("pinned").map(|v| &**v) {
                p.pinned = *v;
            }
            if preferences.contains_key("preferred_mode") {
                p.preferred_mode = routes::s(&preferences, "preferred_mode");
            }
            if preferences.contains_key("route") {
                p.route = routes::s(&preferences, "route");
            }
            if let Some(Value::Bool(v)) = preferences.get("allow_input").map(|v| &**v) {
                p.allow_input = Some(*v);
            }
        });
        if !ok {
            return Err(BeamError::NotFound(screen_id));
        }
        self.beam.emit_screens(vec![screen_id], vec![]).await;
        Ok(())
    }

    async fn forget_screen(&self, screen_id: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        let routes: Vec<(String, String)> = {
            let mut i = self.beam.inner.lock().await;
            let t = table(&mut i);
            let r = t.screens.get(&screen_id).map(|s| s.entries.iter().map(|e| (e.route.clone(), e.endpoint_id.clone())).collect()).unwrap_or_default();
            if !t.forget(&screen_id) {
                return Err(BeamError::NotFound(screen_id));
            }
            r
        };
        for (route, ep) in routes.into_iter().filter(|(r, _)| r != "beam") {
            if let Ok(p) = self.beam.route_proxy(&route).await {
                let _: zbus::Result<()> = p.call("Forget", &(ep.as_str(),)).await;
            }
        }
        self.beam.emit_screens(vec![screen_id], vec![]).await;
        Ok(())
    }

    #[zbus(signal)]
    async fn screens_changed(emitter: &SignalEmitter<'_>, added_or_changed: Vec<Dict>, removed_ids: Vec<String>) -> zbus::Result<()>;
}

impl Beam {
    async fn stop_discovery_for(&self, caller: &str) {
        let last = {
            let mut i = self.inner.lock().await;
            i.discovery.remove(caller) && i.discovery.is_empty()
        };
        self.core.stop_discovery(&format!("beam:{caller}"), true).await;
        if last {
            let running: Vec<String> = self.inner.lock().await.running.iter().cloned().collect();
            for name in running {
                if let Ok(p) = self.route_proxy(&name).await {
                    let _: zbus::Result<()> = p.call("StopDiscovery", &()).await;
                }
            }
        }
    }

    async fn end(&self, cast_id: &str, reason: &str, message: &str) {
        let ended = self.inner.lock().await.sessions.values().any(|s| s.route == "beam" && s.cast_id == cast_id && s.state == "ended");
        if !ended {
            let mut d = Dict::new();
            d.insert("reason".into(), ov(reason));
            d.insert("message".into(), ov(message));
            self.cast_changed("beam", cast_id, "ended", &d).await;
        }
        if let Some(l) = self.inner.lock().await.links.remove(cast_id) {
            if let Some(c) = l.conn {
                c.close(0u32.into(), reason.as_bytes());
            }
        }
    }

    async fn state_of(&self, cast_id: &str) -> String {
        self.inner.lock().await.sessions.values().find(|s| s.route == "beam" && s.cast_id == cast_id).map(|s| s.state.clone()).unwrap_or_default()
    }

    /// The built-in Beam route, sender side: open the nearby session (reach, trust and pairing are checked
    /// there), ask the receiver (room code, approval), then run the luma-beam engine over the session.
    async fn beam_cast(&self, cast_id: &str, device: &str, mut config: Dict) {
        let (conn, _key, _hello) = match self.core.open_session(device).await {
            Ok(x) => x,
            Err(e) => {
                let (reason, msg) = match e {
                    crate::core::CoreError::NotFound(m) => ("peer-unreachable", m),
                    crate::core::CoreError::Unavailable(m) => ("peer-unreachable", m),
                    other => ("route-error", format!("{other:?}")),
                };
                return self.end(cast_id, reason, &msg).await;
            }
        };
        if !super::engine::installed() {
            conn.close(0u32.into(), b"no engine");
            return self.end(cast_id, "unsupported", "The Beam engine is not installed on this device.").await;
        }
        let (code_tx, mut code_rx) = tokio::sync::mpsc::unbounded_channel();
        {
            let mut i = self.inner.lock().await;
            if !i.sessions.values().any(|s| s.route == "beam" && s.cast_id == cast_id && s.state != "ended") {
                conn.close(0u32.into(), b"stopped");
                return;
            }
            i.links.insert(cast_id.into(), Link { conn: Some(conn.clone()), engine: None, code: Some(code_tx) });
        }
        let (mut send, mut recv) = match conn.open_bi().await {
            Ok(x) => x,
            Err(e) => return self.end(cast_id, "network-lost", &e.to_string()).await,
        };
        if send.write_all(&[crate::proto::STREAM_BEAM_CONTROL]).await.is_err() {
            return self.end(cast_id, "network-lost", "").await;
        }
        let mode = routes::s(&config, "mode");
        let audio = routes::b(&config, "audio", true);
        let input = routes::b(&config, "allow_input", false);
        let mut code = routes::s(&config, "code");
        config.remove("code");
        'ask: loop {
            let req = crate::proto::Msg::BeamRequest { mode: mode.clone(), audio, input, code: code.clone() };
            if crate::proto::send(&mut send, &req).await.is_err() {
                return self.end(cast_id, "network-lost", "").await;
            }
            loop {
                // The receiver answers at once, or after its approval (30 s), so 45 s is a dead peer.
                let reply = tokio::time::timeout(Duration::from_secs(45), crate::proto::recv(&mut recv)).await;
                let outcome = match reply {
                    Ok(Ok(crate::proto::Msg::BeamReply { outcome })) => outcome,
                    Ok(_) => return self.end(cast_id, "stopped-by-peer", "").await,
                    Err(_) => return self.end(cast_id, "network-lost", "The receiver did not answer.").await,
                };
                match outcome.as_str() {
                    "waiting" => self.cast_changed("beam", cast_id, "waiting-approval", &Dict::new()).await,
                    "accepted" => break 'ask,
                    "needs-code" | "wrong-code" => {
                        self.cast_changed("beam", cast_id, "needs-code", &Dict::new()).await;
                        match code_rx.recv().await {
                            Some(c) => {
                                code = c;
                                self.cast_changed("beam", cast_id, "connecting", &Dict::new()).await;
                                continue 'ask;
                            }
                            None => return,
                        }
                    }
                    "declined" => return self.end(cast_id, "declined", "").await,
                    "busy" => return self.end(cast_id, "replaced", "The receiver is showing another cast.").await,
                    "receiver-off" => return self.end(cast_id, "peer-unreachable", "The receiver is off.").await,
                    "unsupported" => return self.end(cast_id, "unsupported", "The receiver cannot show Beam casts.").await,
                    other => return self.end(cast_id, "route-error", other).await,
                }
            }
        }
        if let Some(l) = self.inner.lock().await.links.get_mut(cast_id) {
            l.code = None;
        }
        config.insert("role".into(), ov("sender"));
        config.insert("transport".into(), ov("quic"));
        self.run_engine(cast_id, conn, config).await;
    }

    /// Both sides: start the engine, carry its socket over the session and relay its state to the session.
    async fn run_engine(&self, cast_id: &str, conn: quinn::Connection, mut config: Dict) {
        self.cast_changed("beam", cast_id, "starting", &Dict::new()).await;
        if let Some(m) = conn.max_datagram_size() {
            config.insert("max_datagram".into(), ov(m as u32));
        }
        let (mut engine, seq) = match super::engine::Engine::spawn().await {
            Ok(x) => x,
            Err(e) => return self.end(cast_id, "route-error", &format!("luma-beam-engine: {e}")).await,
        };
        if let Err(e) = super::engine::call(&engine.conn, "Start", &(super::engine::to_map(&config),)).await {
            let _ = engine.child.start_kill();
            return self.end(cast_id, "route-error", &e.to_string()).await;
        }
        match self.inner.lock().await.links.get_mut(cast_id) {
            Some(l) => l.engine = Some(engine.conn.clone()),
            None => {
                let _ = super::engine::call(&engine.conn, "Stop", &("stopped",)).await;
                return;
            }
        }
        let bridge = tokio::spawn(super::engine::bridge(seq, conn.clone()));
        let mut reason: Option<String> = None;
        loop {
            tokio::select! {
                ev = engine.events.recv() => match ev {
                    Some(super::engine::Event::State(state, r)) if state == "ended" => {
                        reason = Some(Some(r).filter(|r| !r.is_empty()).unwrap_or_else(|| "stopped".into()));
                        break;
                    }
                    Some(super::engine::Event::State(state, _)) => {
                        if matches!(state.as_str(), "starting" | "active" | "paused") {
                            self.cast_changed("beam", cast_id, &state, &Dict::new()).await;
                        }
                    }
                    Some(super::engine::Event::Stats(st)) => {
                        let mut d = Dict::new();
                        d.insert("stats".into(), ov(super::engine::to_map(&st)));
                        let state = self.state_of(cast_id).await;
                        self.cast_changed("beam", cast_id, &state, &d).await;
                    }
                    Some(super::engine::Event::MediaStatus(st)) => {
                        let mut d = Dict::new();
                        d.insert("media_status".into(), ov(super::engine::to_map(&st)));
                        let state = self.state_of(cast_id).await;
                        self.cast_changed("beam", cast_id, &state, &d).await;
                    }
                    None => break,
                },
                _ = conn.closed() => {
                    reason = Some(match conn.close_reason() {
                        Some(quinn::ConnectionError::ApplicationClosed(_)) => "stopped-by-peer".into(),
                        Some(quinn::ConnectionError::LocallyClosed) => "stopped".into(),
                        _ => "network-lost".into(),
                    });
                    break;
                }
                st = engine.child.wait() => {
                    if reason.is_none() {
                        reason = Some(format!("route-error:{}", st.map(|s| s.to_string()).unwrap_or_default()));
                    }
                    break;
                }
            }
        }
        let reason = reason.unwrap_or_else(|| "route-error".into());
        let (reason, message) = match reason.split_once(':') {
            Some((r, m)) => (r.to_string(), format!("luma-beam-engine ended: {m}")),
            None => (reason, String::new()),
        };
        let _ = tokio::time::timeout(Duration::from_secs(2), super::engine::call(&engine.conn, "Stop", &(reason.as_str(),))).await;
        self.end(cast_id, &reason, &message).await;
        bridge.abort();
        if tokio::time::timeout(Duration::from_secs(3), engine.child.wait()).await.is_err() {
            let _ = engine.child.start_kill();
            let _ = engine.child.wait().await;
        }
    }

    async fn beam_stop(&self, cast_id: &str, reason: &str) {
        let engine = self.inner.lock().await.links.get(cast_id).and_then(|l| l.engine.clone());
        if let Some(e) = engine {
            let _ = tokio::time::timeout(Duration::from_secs(2), super::engine::call(&e, "Stop", &(reason,))).await;
        }
        self.end(cast_id, reason, "").await;
    }

    async fn beam_control(&self, cast_id: &str, action: &str, args: Dict) -> Result<(), BeamError> {
        let (engine, code) = {
            let i = self.inner.lock().await;
            let l = i.links.get(cast_id).ok_or_else(|| BeamError::NotFound("the session has ended".into()))?;
            (l.engine.clone(), l.code.clone())
        };
        if action == "submit-code" {
            let code = code.ok_or_else(|| BeamError::Failed("no code is asked for".into()))?;
            let _ = code.send(routes::s(&args, "code"));
            return Ok(());
        }
        let e = engine.ok_or_else(|| BeamError::Unavailable("the cast has not started yet".into()))?;
        let r = match action {
            "pause" => super::engine::call(&e, "Pause", &()).await,
            "resume" => super::engine::call(&e, "Resume", &()).await,
            "input" => {
                let mut d = Dict::new();
                d.insert("allow_input".into(), ov(routes::b(&args, "allowed", false)));
                super::engine::call(&e, "Update", &(super::engine::to_map(&d),)).await
            }
            "update" => super::engine::call(&e, "Update", &(super::engine::to_map(&args),)).await,
            _ => return Err(BeamError::Unsupported(format!("{action} is not supported by Beam casts yet"))),
        };
        r.map_err(|e| BeamError::RouteFailed(e.to_string()))
    }

    async fn reply(send: &mut quinn::SendStream, outcome: &str) -> bool {
        crate::proto::send(send, &crate::proto::Msg::BeamReply { outcome: outcome.into() }).await.is_ok()
    }

    /// The built-in Beam route, receiver side: room code, then approval for anyone but this person's own
    /// devices, then the engine.
    async fn beam_incoming(self: Arc<Self>, inc: crate::core::BeamIn) {
        let crate::core::BeamIn { conn, key, trust, hello, mut send, mut recv } = inc;
        let (name, kind) = match &hello {
            Some(crate::proto::Msg::Hello { name, kind, .. }) => (name.clone(), kind.clone()),
            _ => (String::new(), String::new()),
        };
        let device_id = self.core.state.lock().await.devices.iter().find(|(_, d)| d.key == Some(key)).map(|(id, _)| id.clone()).unwrap_or_default();
        // Whose wrong codes these are: a stranger's key can be a new one each time, its address less easily.
        let who = if trust == Trust::Everyone { conn.remote_address().ip().to_string() } else { format!("{key:?}") };
        let (mode, audio, input) = loop {
            let req = match tokio::time::timeout(Duration::from_secs(120), crate::proto::recv(&mut recv)).await {
                Ok(Ok(crate::proto::Msg::BeamRequest { mode, audio, input, code })) => (mode, audio, input, code),
                _ => return,
            };
            let (enabled, code_required, room_code) = {
                let s = self.core.state.lock().await;
                (s.settings.receiver_enabled && s.settings.reach != Reach::Nobody, s.settings.room_code_required, s.settings.room_code.clone())
            };
            if !enabled {
                Self::reply(&mut send, "receiver-off").await;
                return;
            }
            if !super::engine::installed() || !["mirror", "window", "media"].contains(&req.0.as_str()) {
                Self::reply(&mut send, "unsupported").await;
                return;
            }
            if self.inner.lock().await.sessions.values().any(|s| s.role == "receiver" && s.state != "ended") {
                Self::reply(&mut send, "busy").await;
                return;
            }
            let verdict = match code_required {
                true => self.inner.lock().await.codes.check(&who, &req.3, &room_code, std::time::Instant::now()),
                false => Verdict::Right,
            };
            let again = match verdict {
                Verdict::Right => break (req.0, req.1, req.2),
                Verdict::Wait => {
                    Self::reply(&mut send, "declined").await;
                    return;
                }
                Verdict::Missing => "needs-code",
                Verdict::Wrong => "wrong-code",
            };
            if !Self::reply(&mut send, again).await {
                return;
            }
        };
        // Once more where it counts: the connection came in before this request, the sign-in may have ended since.
        if conn.close_reason().is_some() {
            return;
        }
        let trust = if trust == Trust::Mine { self.core.state.lock().await.trust.trust_of(&key) } else { trust };
        if trust == Trust::Blocked {
            return;
        }
        if trust != Trust::Mine {
            if !Self::reply(&mut send, "waiting").await {
                return;
            }
            let (tx, rx) = tokio::sync::oneshot::channel();
            let (id, mut d) = {
                let mut i = self.inner.lock().await;
                i.next_request += 1;
                let id = format!("req-{}", i.next_request);
                let mut d = Dict::new();
                d.insert("route".into(), ov("beam"));
                d.insert("sender_name".into(), ov(name.as_str()));
                d.insert("kind".into(), ov(kind.as_str()));
                d.insert("mode".into(), ov(mode.as_str()));
                d.insert("audio".into(), ov(audio));
                d.insert("input".into(), ov(input));
                d.insert("trust".into(), ov(trust.as_str()));
                d.insert("verified".into(), ov(matches!(trust, Trust::Contact | Trust::Known)));
                d.insert("device_id".into(), ov(device_id.as_str()));
                d.insert("expires".into(), ov(crate::core::now() + APPROVAL_TIMEOUT.as_secs() as i64));
                i.approvals.insert(id.clone(), Approval { route: "beam".into(), request: d.iter().map(|(k, v)| (k.clone(), v.try_clone().unwrap())).collect() });
                i.waiters.insert(id.clone(), tx);
                (id, d)
            };
            d.insert("request_id".into(), ov(id.as_str()));
            if let Ok(e) = SignalEmitter::new(&self.conn, BEAM_PATH) {
                let _ = ReceiverIface::approval_requested(&e, &id, d).await;
            }
            let decision = tokio::select! {
                r = tokio::time::timeout(APPROVAL_TIMEOUT, rx) => match r {
                    Ok(Ok(d)) => d,
                    _ => {
                        let _ = self.decide(&id, "timeout", "timeout").await;
                        "timeout".into()
                    }
                },
                _ = conn.closed() => {
                    let removed = {
                        let mut i = self.inner.lock().await;
                        i.waiters.remove(&id);
                        i.approvals.remove(&id).is_some()
                    };
                    if removed {
                        if let Ok(e) = SignalEmitter::new(&self.conn, BEAM_PATH) {
                            let _ = ReceiverIface::approval_cancelled(&e, &id, "withdrawn").await;
                        }
                    }
                    return;
                }
            };
            if decision != "allow" {
                Self::reply(&mut send, "declined").await;
                return;
            }
        }
        if !Self::reply(&mut send, "accepted").await {
            return;
        }
        let cast_id = format!("beam-in-{}", crate::discovery::random_instance());
        let mut peer = BTreeMap::new();
        peer.insert("name".to_string(), name.clone());
        peer.insert("trust".to_string(), trust.as_str().to_string());
        peer.insert("kind".to_string(), kind);
        peer.insert("device_id".to_string(), device_id);
        let path = self.new_session("receiver", "beam", &cast_id, "", &name, &mode, peer, audio, input).await;
        self.inner.lock().await.links.insert(cast_id.clone(), Link { conn: Some(conn.clone()), engine: None, code: None });
        if let Ok(e) = SignalEmitter::new(&self.conn, BEAM_PATH) {
            let _ = ReceiverIface::incoming_session(&e, path.as_ref()).await;
        }
        let mut config = Dict::new();
        config.insert("role".into(), ov("receiver"));
        config.insert("mode".into(), ov(mode.as_str()));
        config.insert("audio".into(), ov(audio));
        config.insert("allow_input".into(), ov(input));
        config.insert("transport".into(), ov("quic"));
        config.insert("peer_name".into(), ov(name.as_str()));
        self.run_engine(&cast_id, conn, config).await;
    }
}


// ---- org.projectluma.Beam1.Receiver ----

pub struct ReceiverIface {
    beam: Arc<Beam>,
}

#[zbus::interface(name = "org.projectluma.Beam1.Receiver")]
impl ReceiverIface {
    #[zbus(property)]
    async fn enabled(&self) -> bool {
        let s = self.beam.core.state.lock().await;
        s.settings.receiver_enabled && s.settings.reach != Reach::Nobody
    }

    #[zbus(property)]
    async fn name(&self) -> String {
        self.beam.core.state.lock().await.settings.name.clone()
    }

    #[zbus(property)]
    async fn reach(&self) -> String {
        self.beam.core.state.lock().await.settings.reach.as_str().to_string()
    }

    #[zbus(property)]
    async fn room_mode(&self) -> bool {
        self.beam.core.state.lock().await.settings.room_mode
    }

    #[zbus(property)]
    async fn room_code_required(&self) -> bool {
        self.beam.core.state.lock().await.settings.room_code_required
    }

    #[zbus(property)]
    async fn room_code(&self) -> String {
        let s = self.beam.core.state.lock().await;
        if s.settings.room_code_required { s.settings.room_code.clone() } else { String::new() }
    }

    #[zbus(property)]
    fn receiver_modes(&self) -> Vec<String> {
        if super::engine::installed() { vec!["mirror".into(), "window".into(), "media".into()] } else { vec![] }
    }

    async fn set_enabled(&self, enabled: bool, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        self.beam.core.update_settings(|s| s.receiver_enabled = enabled).await.map_err(|e| BeamError::Failed(e.to_string()))
    }

    async fn set_reach(&self, reach: String, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        let r = Reach::parse(&reach).ok_or_else(|| BeamError::InvalidArgs(format!("unknown reach {reach:?}")))?;
        self.beam.core.set_reach(r).await.map_err(|e| BeamError::Failed(e.to_string()))
    }

    async fn set_room_mode(&self, room_mode: bool, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        self.beam.core.update_settings(|s| s.room_mode = room_mode).await.map_err(|e| BeamError::Failed(e.to_string()))
    }

    async fn set_room_code_required(&self, required: bool, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, true).await?;
        self.beam.core.update_settings(|s| {
            s.room_code_required = required;
            if required && s.room_code.is_empty() {
                s.room_code = room_code();
            }
        }).await.map_err(|e| BeamError::Failed(e.to_string()))
    }

    async fn new_room_code(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<String, BeamError> {
        check_caller(conn, &hdr, true).await?;
        let code = room_code();
        let c = code.clone();
        self.beam.core.update_settings(move |s| s.room_code = c).await.map_err(|e| BeamError::Failed(e.to_string()))?;
        Ok(code)
    }

    async fn get_pending_requests(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<Vec<Dict>, BeamError> {
        check_approval_caller(conn, &hdr).await?;
        let i = self.beam.inner.lock().await;
        Ok(i.approvals.iter().map(|(id, a)| {
            let mut d: Dict = a.request.iter().map(|(k, v)| (k.clone(), v.try_clone().unwrap())).collect();
            d.insert("request_id".into(), ov(id.as_str()));
            d
        }).collect())
    }

    async fn respond(&self, request_id: String, response: String, _options: Dict, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_approval_caller(conn, &hdr).await?;
        let decision = match response.as_str() {
            "allow" | "allow-always" => "allow",
            "deny" | "block" => "deny",
            _ => return Err(BeamError::InvalidArgs(format!("unknown response {response:?}"))),
        };
        self.beam.decide(&request_id, decision, "answered").await
    }

    #[zbus(signal)]
    async fn approval_requested(emitter: &SignalEmitter<'_>, request_id: &str, request: Dict) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn approval_cancelled(emitter: &SignalEmitter<'_>, request_id: &str, reason: &str) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn incoming_session(emitter: &SignalEmitter<'_>, session: ObjectPath<'_>) -> zbus::Result<()>;
}

fn room_code() -> String {
    let n: u32 = rand::Rng::gen_range(&mut rand::rngs::OsRng, 0..10_000);
    format!("{n:04}")
}

impl Beam {
    async fn decide(&self, request_id: &str, decision: &str, reason: &str) -> Result<(), BeamError> {
        {
            let mut i = self.inner.lock().await;
            if i.approvals.remove(request_id).is_none() {
                return Err(BeamError::NotFound(request_id.into()));
            }
            if let Some(w) = i.waiters.remove(request_id) {
                let _ = w.send(decision.to_string());
            }
        }
        if let Ok(e) = SignalEmitter::new(&self.conn, HOST_PATH) {
            let _ = HostIface::approval_decided(&e, request_id, decision).await;
        }
        if let Ok(e) = SignalEmitter::new(&self.conn, BEAM_PATH) {
            let _ = ReceiverIface::approval_cancelled(&e, request_id, reason).await;
        }
        Ok(())
    }
}

// ---- org.projectluma.Beam1.Session ----

pub struct SessionIface {
    n: u32,
    beam: Arc<Beam>,
}

macro_rules! sget {
    ($self:ident, $s:ident => $e:expr) => {{
        let i = $self.beam.inner.lock().await;
        match i.sessions.get(&$self.n) {
            Some($s) => $e,
            None => Default::default(),
        }
    }};
}

#[zbus::interface(name = "org.projectluma.Beam1.Session")]
impl SessionIface {
    #[zbus(property)]
    async fn role(&self) -> String { sget!(self, s => s.role.clone()) }
    #[zbus(property)]
    async fn screen(&self) -> String { sget!(self, s => s.screen.clone()) }
    #[zbus(property)]
    async fn screen_name(&self) -> String { sget!(self, s => s.screen_name.clone()) }
    #[zbus(property)]
    async fn peer(&self) -> Dict {
        sget!(self, s => {
            let mut d: Dict = s.peer.iter().map(|(k, v)| (k.clone(), ov(v.as_str()))).collect();
            d.insert("verified".into(), ov(matches!(s.peer.get("trust").map(String::as_str), Some("mine" | "contact" | "known"))));
            d
        })
    }
    #[zbus(property)]
    async fn mode(&self) -> String { sget!(self, s => s.mode.clone()) }
    #[zbus(property)]
    async fn route(&self) -> String { sget!(self, s => s.route.clone()) }
    #[zbus(property)]
    async fn state(&self) -> String { sget!(self, s => s.state.clone()) }
    #[zbus(property)]
    async fn end_reason(&self) -> String { sget!(self, s => s.end_reason.clone()) }
    #[zbus(property)]
    async fn end_message(&self) -> String { sget!(self, s => s.end_message.clone()) }
    #[zbus(property)]
    async fn audio(&self) -> bool { sget!(self, s => s.audio) }
    #[zbus(property)]
    async fn input_allowed(&self) -> bool { sget!(self, s => s.input_allowed) }
    #[zbus(property)]
    async fn input_active(&self) -> bool { false }
    #[zbus(property)]
    async fn started(&self) -> i64 { sget!(self, s => s.started) }

    async fn pause(&self) -> Result<(), BeamError> {
        self.beam.control(self.n, "pause", Dict::new()).await
    }

    async fn resume(&self) -> Result<(), BeamError> {
        self.beam.control(self.n, "resume", Dict::new()).await
    }

    async fn stop(&self, #[zbus(header)] hdr: Header<'_>, #[zbus(connection)] conn: &zbus::Connection) -> Result<(), BeamError> {
        check_caller(conn, &hdr, false).await?;
        let (route, cast, _) = self.beam.session_route(self.n).await?;
        if route == "beam" {
            self.beam.beam_stop(&cast, "stopped").await;
            return Ok(());
        }
        let p = self.beam.route_proxy(&route).await?;
        p.call::<_, _, ()>("Stop", &(cast.as_str(), "stopped")).await.map_err(|e| BeamError::RouteFailed(e.to_string()))
    }

    async fn submit_code(&self, code: String) -> Result<(), BeamError> {
        let mut d = Dict::new();
        d.insert("code".into(), ov(code.as_str()));
        self.beam.control(self.n, "submit-code", d).await
    }

    async fn set_input_allowed(&self, allowed: bool, #[zbus(signal_emitter)] e: SignalEmitter<'_>) -> Result<(), BeamError> {
        let mut d = Dict::new();
        d.insert("allowed".into(), ov(allowed));
        self.beam.control(self.n, "input", d).await?;
        if let Some(s) = self.beam.inner.lock().await.sessions.get_mut(&self.n) {
            s.input_allowed = allowed;
        }
        let _ = self.input_allowed_changed(&e).await;
        Ok(())
    }

    async fn update(&self, options: Dict) -> Result<(), BeamError> {
        self.beam.control(self.n, "update", options).await
    }

    async fn media_control(&self, action: String, arguments: Dict) -> Result<(), BeamError> {
        let mut d: Dict = arguments;
        d.insert("media_action".into(), ov(action.as_str()));
        self.beam.control(self.n, "media", d).await
    }

    #[zbus(signal, name = "StateChanged")]
    async fn state_signal(emitter: &SignalEmitter<'_>, state: &str, reason: &str) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn stats(emitter: &SignalEmitter<'_>, stats: Dict) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn media_status(emitter: &SignalEmitter<'_>, status: Dict) -> zbus::Result<()>;
}

// ---- org.projectluma.Beam1.RouteHost ----

pub struct HostIface {
    beam: Arc<Beam>,
}

#[zbus::interface(name = "org.projectluma.Beam1.RouteHost")]
impl HostIface {
    async fn request_approval(&self, request: Dict, #[zbus(header)] hdr: Header<'_>) -> Result<String, BeamError> {
        let route = self.beam.caller_route(&hdr).await?;
        let (id, mut d) = {
            let mut i = self.beam.inner.lock().await;
            i.next_request += 1;
            let id = format!("req-{}", i.next_request);
            let mut d: Dict = request.iter().map(|(k, v)| (k.clone(), v.try_clone().unwrap())).collect();
            d.insert("route".into(), ov(route.as_str()));
            d.insert("trust".into(), ov("other"));
            d.insert("verified".into(), ov(false));
            d.insert("expires".into(), ov(crate::core::now() + APPROVAL_TIMEOUT.as_secs() as i64));
            i.approvals.insert(id.clone(), Approval { route: route.clone(), request: d.iter().map(|(k, v)| (k.clone(), v.try_clone().unwrap())).collect() });
            (id, d)
        };
        d.insert("request_id".into(), ov(id.as_str()));
        if let Ok(e) = SignalEmitter::new(&self.beam.conn, BEAM_PATH) {
            let _ = ReceiverIface::approval_requested(&e, &id, d).await;
        }
        let beam = self.beam.clone();
        let rid = id.clone();
        tokio::spawn(async move {
            tokio::time::sleep(APPROVAL_TIMEOUT).await;
            let _ = beam.decide(&rid, "timeout", "timeout").await;
        });
        Ok(id)
    }

    async fn withdraw_approval(&self, request_id: String, #[zbus(header)] hdr: Header<'_>) -> Result<(), BeamError> {
        let route = self.beam.caller_route(&hdr).await?;
        let mine = self.beam.inner.lock().await.approvals.get(&request_id).map(|a| a.route == route).unwrap_or(false);
        if !mine {
            return Err(BeamError::NotFound(request_id));
        }
        self.beam.inner.lock().await.approvals.remove(&request_id);
        if let Ok(e) = SignalEmitter::new(&self.beam.conn, BEAM_PATH) {
            let _ = ReceiverIface::approval_cancelled(&e, &request_id, "withdrawn").await;
        }
        Ok(())
    }

    async fn incoming_started(&self, cast_id: String, info: Dict, #[zbus(header)] hdr: Header<'_>) -> Result<OwnedObjectPath, BeamError> {
        let route = self.beam.caller_route(&hdr).await?;
        let mut peer = BTreeMap::new();
        peer.insert("name".to_string(), routes::s(&info, "sender_name"));
        peer.insert("trust".to_string(), "other".to_string());
        peer.insert("kind".to_string(), routes::s(&info, "kind"));
        let mode = Some(routes::s(&info, "mode")).filter(|m| !m.is_empty()).unwrap_or_else(|| "media".into());
        let path = self.beam.new_session("receiver", &route, &cast_id, "", &routes::s(&info, "sender_name"), &mode, peer, routes::b(&info, "audio", true), false).await;
        self.beam.cast_changed(&route, &cast_id, "active", &Dict::new()).await;
        if let Ok(e) = SignalEmitter::new(&self.beam.conn, BEAM_PATH) {
            let _ = ReceiverIface::incoming_session(&e, path.as_ref()).await;
        }
        Ok(path)
    }

    async fn open_engine(&self, _cast_id: String, _options: Dict, #[zbus(header)] hdr: Header<'_>) -> Result<zbus::zvariant::OwnedFd, BeamError> {
        self.beam.caller_route(&hdr).await?;
        Err(BeamError::Unsupported("the Beam engine is not installed".into()))
    }

    async fn get_receiver_settings(&self, #[zbus(header)] hdr: Header<'_>) -> Result<Dict, BeamError> {
        self.beam.caller_route(&hdr).await?;
        Ok(self.beam.receiver_settings().await)
    }

    #[zbus(signal)]
    async fn approval_decided(emitter: &SignalEmitter<'_>, request_id: &str, decision: &str) -> zbus::Result<()>;
}

/// Export Beam1 on the service connection and follow nearbyd's devices and settings.
pub async fn serve(core: Arc<Core>, conn: zbus::Connection) -> zbus::Result<Arc<Beam>> {
    let descs = routes::scan(&routes::dirs());
    let beam = Arc::new(Beam { core: core.clone(), conn: conn.clone(), inner: Mutex::new(Inner { descs, ..Default::default() }) });
    let _ = SELF.set(beam.clone());
    let os = conn.object_server();
    os.at(BEAM_PATH, BeamIface { beam: beam.clone() }).await?;
    os.at(BEAM_PATH, ReceiverIface { beam: beam.clone() }).await?;
    os.at(HOST_PATH, HostIface { beam: beam.clone() }).await?;
    conn.request_name(BEAM_NAME).await?;
    let (tx, mut incoming) = tokio::sync::mpsc::unbounded_channel();
    let _ = core.beam_in.set(tx);
    let b = beam.clone();
    tokio::spawn(async move {
        while let Some(inc) = incoming.recv().await {
            tokio::spawn(b.clone().beam_incoming(inc));
        }
    });
    let mut changes = core.changes.subscribe();
    let b = beam.clone();
    tokio::spawn(async move {
        b.receiver_changed().await;
        let mut seen = *changes.borrow_and_update();
        while changes.changed().await.is_ok() {
            let now = *changes.borrow_and_update();
            if now.0 != seen.0 {
                b.refresh_beam_entries().await;
            }
            if now.1 != seen.1 {
                b.receiver_changed().await;
            }
            seen = now;
        }
    });
    let dbus = zbus::fdo::DBusProxy::new(&conn).await?;
    let mut owners = dbus.receive_name_owner_changed().await?;
    let b = beam.clone();
    tokio::spawn(async move {
        while let Some(sig) = owners.next().await {
            let Ok(a) = sig.args() else { continue };
            if a.name().starts_with(':') && a.new_owner().is_none() && b.inner.lock().await.discovery.contains(a.name().as_str()) {
                b.stop_discovery_for(a.name().as_str()).await;
            }
        }
    });
    Ok(beam)
}
