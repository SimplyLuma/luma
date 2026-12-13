// SPDX-License-Identifier: Apache-2.0
//! The daemon's state: keys, trust, settings, the device table, incoming and outgoing sessions,
//! and one-time code pairing.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use tokio::sync::{mpsc, Mutex};

use crate::discovery::{self, flags, Advert, Radios, Record};
use crate::keys::{self, Keys};
use crate::net::{self, close};
use crate::pairing;
use crate::proto::{self, Msg};
use crate::settings::{Kind, Settings};
use crate::store;
use crate::token;
use crate::trust::{Peer, Reach, Trust, TrustStore};

/// What the D-Bus side is told about; the dbus module turns these into signals.
#[derive(Debug, Clone)]
pub enum Notice {
    DevicesChanged { changed: Vec<Device>, removed: Vec<String> },
    PairingCodeShown { pairing_id: String, peer: Device, code: String },
    PairingFinished { pairing_id: String, outcome: String, device_id: String },
    SettingsChanged,
    DiscoveringChanged,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Device {
    pub id: String,
    pub name: String,
    pub verified: bool,
    pub trust: Trust,
    pub contact: String,
    pub kind: String,
    pub services: Vec<String>,
    pub radios: Vec<String>,
    pub last_seen: i64,
    pub addrs: Vec<SocketAddr>,
    pub key: Option<[u8; 32]>,
}

struct PendingTrust {
    key: [u8; 32],
    name: String,
    kind: String,
    token_key: Option<[u8; 32]>,
}

/// A pairing on the side that types the code, waiting for SubmitPairingCode.
struct PairingA {
    device_id: String,
    conn: quinn::Connection,
    send: quinn::SendStream,
    recv: quinn::RecvStream,
    msg_b: Vec<u8>,
    peer_key: [u8; 32],
    peer_name: String,
    peer_kind: String,
}

pub struct State {
    pub keys: Keys,
    pub trust: TrustStore,
    pub settings: Settings,
    settings_path: PathBuf,
    pub kind: Kind,
    pub devices: BTreeMap<String, Device>,
    instances: HashMap<String, String>,
    pending_trust: HashMap<String, PendingTrust>,
    pairings: HashMap<String, PairingA>,
    discovery_refs: HashMap<String, u32>,
    advert: Option<Advert>,
    advert_epoch: u64,
    /// Sessions open because the other end is one of my devices, with its id in the account; they end when the sign-in
    /// does, or when that device is removed.
    mine_links: Vec<(quinn::Connection, String)>,
    /// The sign-in changed and not all of it is on disk yet.
    sign_in_unsaved: bool,
}

impl State {
    fn rests_on_mine(&mut self, conn: &quinn::Connection, key: &[u8; 32]) {
        let device = self.trust.by_key(key).map(|p| p.device.clone()).unwrap_or_default();
        self.mine_links.retain(|(c, _)| c.close_reason().is_none());
        self.mine_links.push((conn.clone(), device));
    }

    /// My devices are exactly `members`. The devices in view whose trust that changed.
    fn set_mine(&mut self, members: Vec<Peer>) -> std::io::Result<Vec<Device>> {
        let was = self.trust.mine();
        let same = |m: &Peer| was.get(&m.id()).is_some_and(|p| p.token_keys == m.token_keys && p.name == m.name && p.device == m.device);
        if was.len() == members.len() && members.iter().all(same) {
            return Ok(vec![]);
        }
        self.trust.replace_mine(members)?;
        let mut changed = vec![];
        for (id, d) in self.devices.iter_mut() {
            let (trust, name) = match self.trust.get(id) {
                Some(p) => (p.trust, Some(p.name.clone())),
                None => (Trust::Everyone, None),
            };
            if d.trust != trust && (trust == Trust::Mine || d.trust == Trust::Mine) {
                d.trust = trust;
                d.verified = trust != Trust::Everyone;
                if let Some(n) = name {
                    d.name = n;
                }
                changed.push(d.clone());
            }
        }
        Ok(changed)
    }
}

pub struct Core {
    pub state: Mutex<State>,
    pub endpoint: quinn::Endpoint,
    discovery: Mutex<Radios>,
    pub lan_available: bool,
    /// The keys are in the Secret Service, not keys.json.
    keys_in_secret: bool,
    notices: mpsc::UnboundedSender<Notice>,
    /// Bumped on every devices (.0) and settings (.1) notice; Beam follows it.
    pub changes: tokio::sync::watch::Sender<(u64, u64)>,
    /// Incoming Beam control streams go to the Beam service.
    pub beam_in: std::sync::OnceLock<mpsc::UnboundedSender<BeamIn>>,
}

/// An incoming Beam control stream on an admitted session.
pub struct BeamIn {
    pub conn: quinn::Connection,
    pub key: [u8; 32],
    pub trust: Trust,
    pub hello: Option<Msg>,
    pub send: quinn::SendStream,
    pub recv: quinn::RecvStream,
}

pub fn now() -> i64 {
    token::now() as i64
}

/// The radios a device is heard on: `ble` for `ble-` instances, `lan` for DNS-SD ones.
fn radios_of(instances: &HashMap<String, String>, id: &str) -> Vec<String> {
    let (mut lan, mut ble) = (false, false);
    for (instance, d) in instances {
        if d == id {
            if instance.starts_with("ble-") {
                ble = true;
            } else {
                lan = true;
            }
        }
    }
    [("lan", lan), ("ble", ble)].iter().filter(|(_, on)| *on).map(|(r, _)| r.to_string()).collect()
}

fn services_from_flags(f: u8) -> Vec<String> {
    let mut s = vec![];
    if f & flags::HAND != 0 {
        s.push("hand".into());
    }
    if f & flags::BEAM_IN != 0 {
        s.push("beam-in".into());
    }
    if f & flags::BEAM_OUT != 0 {
        s.push("beam-out".into());
    }
    s
}

#[derive(Debug)]
pub enum CoreError {
    NotFound(String),
    InvalidArgs(String),
    Unavailable(String),
    Busy(String),
    Failed(String),
}

impl Core {
    pub async fn start(notices: mpsc::UnboundedSender<Notice>) -> std::io::Result<Arc<Core>> {
        let dir = store::state_dir();
        std::fs::create_dir_all(&dir)?;
        let backend = if std::env::var_os("LUMA_NEARBY_KEYS_FILE").is_some() {
            None
        } else {
            match crate::secret::SecretService::connect(&dir).await {
                Ok(s) => Some(s),
                Err(e) => {
                    eprintln!("luma-nearbyd: keys stay in {}: {e}", crate::keys::KEYS_FILE);
                    None
                }
            }
        };
        let (mut keys, source) = crate::secret::load(backend.as_ref(), &dir).await?;
        eprintln!("luma-nearbyd: device keys: {source:?}");
        let keys_in_secret = !matches!(source, crate::secret::Source::File(_));
        let trust = TrustStore::load(&dir)?;
        let stale = trust.mine_for.as_ref().filter(|now| keys.mine_for.as_ref() != Some(now)).cloned();
        if let Some(now) = &stale {
            keys.renew_mine(now);
        }
        let kind = Kind::detect();
        let (mut settings, settings_path) = Settings::load(&dir, kind)?;
        settings.expire(now());
        // QUIC on net::PORT, the port the luma-nearby firewalld service opens; when another
        // daemon holds it (tests, a second session) any free port.
        let endpoint = match std::env::var("LUMA_NEARBY_PORT").ok().and_then(|p| p.parse().ok()) {
            Some(port) => net::endpoint(&keys, port)?,
            None => net::endpoint(&keys, net::PORT).or_else(|_| net::endpoint(&keys, 0))?,
        };
        let (disc_tx, disc_rx) = mpsc::unbounded_channel();
        let backend = Radios::from_env(disc_tx).await;
        let lan_available = backend.lan.available();
        let core = Arc::new(Core {
            state: Mutex::new(State {
                keys,
                trust,
                settings,
                settings_path,
                kind,
                devices: BTreeMap::new(),
                instances: HashMap::new(),
                pending_trust: HashMap::new(),
                pairings: HashMap::new(),
                discovery_refs: HashMap::new(),
                advert: None,
                advert_epoch: 0,
                mine_links: vec![],
                sign_in_unsaved: stale.is_some(),
            }),
            endpoint,
            discovery: Mutex::new(backend),
            lan_available,
            keys_in_secret,
            notices,
            changes: tokio::sync::watch::channel((0, 0)).0,
            beam_in: std::sync::OnceLock::new(),
        });
        core.republish().await;
        tokio::spawn(Core::discovery_loop(core.clone(), disc_rx));
        tokio::spawn(Core::accept_loop(core.clone()));
        tokio::spawn(Core::tick_loop(core.clone()));
        Ok(core)
    }

    fn notify(&self, n: Notice) {
        match &n {
            Notice::DevicesChanged { .. } => self.changes.send_modify(|c| c.0 += 1),
            Notice::SettingsChanged => self.changes.send_modify(|c| c.1 += 1),
            _ => {}
        }
        let _ = self.notices.send(n);
    }

    pub fn port(&self) -> u16 {
        self.endpoint.local_addr().map(|a| a.port()).unwrap_or(0)
    }

    // ---- settings ----

    pub async fn set_reach(&self, reach: Reach) -> std::io::Result<()> {
        {
            let mut s = self.state.lock().await;
            let kind = s.kind;
            s.settings.set_reach(reach, kind, now());
            s.settings.save(&s.settings_path)?;
        }
        self.republish().await;
        self.notify(Notice::SettingsChanged);
        Ok(())
    }

    pub async fn update_settings(&self, f: impl FnOnce(&mut Settings)) -> std::io::Result<()> {
        {
            let mut s = self.state.lock().await;
            f(&mut s.settings);
            s.settings.save(&s.settings_path)?;
        }
        self.republish().await;
        self.notify(Notice::SettingsChanged);
        Ok(())
    }

    // ---- advertising ----

    fn build_advert(s: &State, port: u16) -> Option<Advert> {
        if s.settings.reach == Reach::Nobody {
            return None;
        }
        let e = token::epoch(token::now());
        let mut txt = BTreeMap::new();
        txt.insert("v".into(), "1".into());
        txt.insert("t0".into(), store::b64(&token::short(&s.keys.mine_token, e, 16)));
        if matches!(s.settings.reach, Reach::Contacts | Reach::Everyone) {
            txt.insert("t1".into(), store::b64(&token::short(&s.keys.contacts_token, e, 16)));
        }
        let mut f = flags::BEAM_OUT | flags::class(s.kind.as_str());
        if s.settings.receiver_enabled {
            f |= flags::BEAM_IN;
        }
        if s.settings.reach == Reach::Everyone {
            f |= flags::EVERYONE;
            let mut random = [0u8; 32];
            rand::RngCore::fill_bytes(&mut rand::rngs::OsRng, &mut random);
            txt.insert("t2".into(), store::b64(&random[..16]));
        }
        if s.settings.room_mode {
            f |= flags::ROOM_MODE;
            if s.settings.room_code_required {
                f |= flags::ROOM_CODE;
            }
        }
        txt.insert("f".into(), format!("{f:02x}"));
        Some(Advert { instance: discovery::random_instance(), port, txt })
    }

    /// Publish the current advertisement with a fresh instance name and tokens.
    pub async fn republish(&self) {
        let advert = {
            let mut s = self.state.lock().await;
            let a = Core::build_advert(&s, self.port());
            s.advert = a.clone();
            s.advert_epoch = token::epoch(token::now());
            a
        };
        self.discovery.lock().await.publish(advert.as_ref()).await;
    }

    async fn tick_loop(core: Arc<Core>) {
        let mut tick = tokio::time::interval(std::time::Duration::from_secs(5));
        loop {
            tick.tick().await;
            let (expired, rotate) = {
                let mut s = core.state.lock().await;
                let expired = s.settings.expire(now());
                if expired {
                    let _ = s.settings.save(&s.settings_path);
                }
                (expired, s.advert_epoch != token::epoch(token::now()))
            };
            if expired || rotate {
                core.republish().await;
            }
            if expired {
                core.notify(Notice::SettingsChanged);
            }
        }
    }

    // ---- discovery ----

    pub async fn start_discovery(&self, caller: &str) -> bool {
        let first = {
            let mut s = self.state.lock().await;
            let was = !s.discovery_refs.is_empty();
            *s.discovery_refs.entry(caller.to_string()).or_default() += 1;
            !was
        };
        if first {
            self.discovery.lock().await.browse(true).await;
            self.notify(Notice::DiscoveringChanged);
        }
        first
    }

    /// Drop one reference of `caller` (all of them with `all`).
    pub async fn stop_discovery(&self, caller: &str, all: bool) {
        let last = {
            let mut s = self.state.lock().await;
            let had = !s.discovery_refs.is_empty();
            if let Some(n) = s.discovery_refs.get_mut(caller) {
                *n = if all { 0 } else { n.saturating_sub(1) };
                if *n == 0 {
                    s.discovery_refs.remove(caller);
                }
            }
            had && s.discovery_refs.is_empty()
        };
        if last {
            self.discovery.lock().await.browse(false).await;
            let removed: Vec<String> = {
                let mut s = self.state.lock().await;
                s.instances.clear();
                let ids = s.devices.keys().cloned().collect();
                s.devices.clear();
                ids
            };
            if !removed.is_empty() {
                self.notify(Notice::DevicesChanged { changed: vec![], removed });
            }
            self.notify(Notice::DiscoveringChanged);
        }
    }

    /// (available, advertising, scanning) of BLE.
    pub async fn ble_state(&self) -> (bool, bool, bool) {
        self.discovery.lock().await.ble_state()
    }

    pub async fn discovering(&self) -> bool {
        !self.state.lock().await.discovery_refs.is_empty()
    }

    async fn discovery_loop(core: Arc<Core>, mut rx: mpsc::UnboundedReceiver<discovery::Event>) {
        while let Some(ev) = rx.recv().await {
            match ev {
                discovery::Event::Found(rec) => {
                    let core = core.clone();
                    tokio::spawn(async move { core.found(rec).await });
                }
                discovery::Event::Lost(instance) => {
                    let (changed, removed) = {
                        let mut guard = core.state.lock().await;
                        let s = &mut *guard;
                        lose(&mut s.instances, &mut s.devices, &instance)
                    };
                    if let Some(id) = removed {
                        core.notify(Notice::DevicesChanged { changed: vec![], removed: vec![id] });
                    }
                    if let Some(d) = changed {
                        core.notify(Notice::DevicesChanged { changed: vec![d], removed: vec![] });
                    }
                }
            }
        }
    }

    /// A record appeared: match its tokens against the keys we hold; ask an *everyone* device who it is.
    async fn found(&self, rec: Record) {
        let (own, matched) = {
            let s = self.state.lock().await;
            let own = s.advert.as_ref().map(|a| a.instance == rec.instance).unwrap_or(false);
            let t = token::now();
            let tokens = rec.tokens();
            let matched = s.trust.peers().find(|p| p.trust != Trust::Blocked && p.token_keys().iter().any(|k| tokens.iter().any(|seen| token::matches(k, seen, t)))).cloned();
            (own, matched)
        };
        if own {
            return;
        }
        let f = rec.flags();
        if rec.addrs.is_empty() && matched.is_none() {
            // BLE presence of a device that does not know us: nothing to probe.
            return;
        }
        let mut device = if let Some(peer) = matched {
            Device {
                id: peer.id(),
                name: peer.name.clone(),
                verified: true,
                trust: peer.trust,
                contact: peer.contact.clone(),
                kind: if peer.kind.is_empty() { flags::kind(f).to_string() } else { peer.kind.clone() },
                services: services_from_flags(f),
                radios: vec!["lan".into()],
                last_seen: now(),
                addrs: rec.addrs.clone(),
                key: peer.public(),
            }
        } else if f & flags::EVERYONE != 0 {
            match self.hello_probe(&rec.addrs).await {
                Some((key, name, kind)) => {
                    let s = self.state.lock().await;
                    let known = s.trust.by_key(&key).cloned();
                    if key == s.keys.public() {
                        return;
                    }
                    Device {
                        id: keys::device_id(&key),
                        name: known.as_ref().map(|p| p.name.clone()).unwrap_or(name),
                        verified: known.as_ref().map(|p| p.trust != Trust::Blocked).unwrap_or(false),
                        trust: known.as_ref().map(|p| p.trust).unwrap_or(Trust::Everyone),
                        contact: known.map(|p| p.contact).unwrap_or_default(),
                        kind,
                        services: services_from_flags(f),
                        radios: vec!["lan".into()],
                        last_seen: now(),
                        addrs: rec.addrs.clone(),
                        key: Some(key),
                    }
                }
                None => return,
            }
        } else {
            return;
        };
        if device.trust == Trust::Blocked {
            return;
        }
        let changed = {
            let mut s = self.state.lock().await;
            if device.trust == Trust::Mine && s.trust.get(&device.id).map(|p| p.trust) != Some(Trust::Mine) {
                return; // the sign-in changed meanwhile
            }
            s.instances.insert(rec.instance.clone(), device.id.clone());
            device.radios = radios_of(&s.instances, &device.id);
            if device.addrs.is_empty() {
                // BLE gives presence only: keep the LAN addresses.
                if let Some(old) = s.devices.get(&device.id) {
                    device.addrs = old.addrs.clone();
                }
            }
            let changed = s.devices.get(&device.id).map(|d| d.name != device.name || d.addrs != device.addrs || d.services != device.services || d.radios != device.radios).unwrap_or(true);
            s.devices.insert(device.id.clone(), device.clone());
            changed
        };
        if changed {
            self.notify(Notice::DevicesChanged { changed: vec![device], removed: vec![] });
        }
    }

    async fn hello_probe(&self, addrs: &[SocketAddr]) -> Option<([u8; 32], String, String)> {
        for addr in addrs {
            if let Ok((conn, key)) = net::connect(&self.endpoint, *addr, None).await {
                let hello = self.exchange_hello(&conn).await;
                conn.close(close::BYE.into(), b"");
                if let Ok(Msg::Hello { name, kind, .. }) = hello {
                    return Some((key, name, kind));
                }
            }
        }
        None
    }

    async fn own_hello(&self) -> Msg {
        let s = self.state.lock().await;
        let mut services = vec!["beam-out".to_string()];
        if s.settings.receiver_enabled {
            services.push("beam-in".into());
        }
        Msg::Hello { v: 1, name: s.settings.name.clone(), kind: s.kind.as_str().into(), services }
    }

    /// Dialler side of the control stream.
    async fn exchange_hello(&self, conn: &quinn::Connection) -> Result<Msg, String> {
        let (mut send, mut recv) = conn.open_bi().await.map_err(|e| e.to_string())?;
        send.write_all(&[proto::STREAM_CONTROL]).await.map_err(|e| e.to_string())?;
        proto::send(&mut send, &self.own_hello().await).await.map_err(|e| e.to_string())?;
        let reply = tokio::time::timeout(std::time::Duration::from_secs(5), proto::recv(&mut recv))
            .await
            .map_err(|_| "hello timed out".to_string())?
            .map_err(|e| e.to_string())?;
        match reply {
            m @ Msg::Hello { .. } => Ok(m),
            other => Err(format!("expected hello, got {other:?}")),
        }
    }

    /// Open an authenticated session to a device from the table.
    pub async fn open_session(&self, device_id: &str) -> Result<(quinn::Connection, [u8; 32], Msg), CoreError> {
        let device = self.state.lock().await.devices.get(device_id).cloned().ok_or_else(|| CoreError::NotFound(device_id.into()))?;
        let expect = if device.verified { device.key } else { None };
        let mut last = String::from("no address");
        for addr in &device.addrs {
            match net::connect(&self.endpoint, *addr, expect).await {
                Ok((conn, key)) => {
                    if device.key.map(|k| k != key).unwrap_or(false) {
                        conn.close(close::WRONG_KEY.into(), b"");
                        return Err(CoreError::Failed("the device's key changed".into()));
                    }
                    let hello = self.exchange_hello(&conn).await.map_err(CoreError::Failed)?;
                    if device.trust == Trust::Mine {
                        let mut s = self.state.lock().await;
                        if s.trust.trust_of(&key) != Trust::Mine {
                            conn.close(close::BYE.into(), b"");
                            return Err(CoreError::NotFound(device_id.into()));
                        }
                        s.rests_on_mine(&conn, &key);
                    }
                    return Ok((conn, key, hello));
                }
                Err(e) => last = e,
            }
        }
        Err(CoreError::Unavailable(last))
    }

    // ---- incoming ----

    async fn accept_loop(core: Arc<Core>) {
        while let Some(incoming) = core.endpoint.accept().await {
            let core = core.clone();
            tokio::spawn(async move {
                let Ok(conn) = incoming.await else { return };
                core.serve(conn).await;
            });
        }
    }

    async fn serve(&self, conn: quinn::Connection) {
        let Some(key) = net::peer_key(&conn) else {
            conn.close(close::PROTOCOL.into(), b"no key");
            return;
        };
        let (trust, reach) = {
            let mut s = self.state.lock().await;
            let trust = s.trust.trust_of(&key);
            if trust == Trust::Mine {
                s.rests_on_mine(&conn, &key);
            }
            (trust, s.settings.reach)
        };
        if trust == Trust::Blocked {
            conn.close(close::BLOCKED.into(), b"blocked");
            return;
        }
        if !reach.admits(trust) {
            conn.close(close::REACH_DENIED.into(), b"reach");
            return;
        }
        let mut peer_hello: Option<Msg> = None;
        loop {
            let Ok((mut send, mut recv)) = conn.accept_bi().await else { return };
            let mut kind = [0u8; 1];
            if recv.read_exact(&mut kind).await.is_err() {
                continue;
            }
            match kind[0] {
                proto::STREAM_CONTROL => {
                    if let Ok(m @ Msg::Hello { .. }) = proto::recv(&mut recv).await {
                        peer_hello = Some(m);
                        let _ = proto::send(&mut send, &self.own_hello().await).await;
                    }
                }
                proto::STREAM_PAIRING => {
                    let (name, kind) = match &peer_hello {
                        Some(Msg::Hello { name, kind, .. }) => (name.clone(), kind.clone()),
                        _ => (String::new(), String::new()),
                    };
                    self.pair_as_b(&conn, key, name, kind, send, recv).await;
                }
                proto::STREAM_BEAM_CONTROL => match self.beam_in.get() {
                    Some(tx) => {
                        let _ = tx.send(BeamIn { conn: conn.clone(), key, trust, hello: peer_hello.clone(), send, recv });
                    }
                    None => {
                        let _ = send.reset(0u32.into());
                    }
                },
                _ => {
                    let _ = send.reset(0u32.into());
                }
            }
        }
    }

    // ---- pairing ----

    /// The side that shows the code.
    async fn pair_as_b(&self, conn: &quinn::Connection, peer_key: [u8; 32], name: String, kind: String, mut send: quinn::SendStream, mut recv: quinn::RecvStream) {
        if !matches!(proto::recv(&mut recv).await, Ok(Msg::PairRequest {})) {
            return;
        }
        let Some(exporter) = pairing::exporter(conn) else { return };
        let code = pairing::new_code();
        let pairing_id = format!("pair-{}", discovery::random_instance());
        let device_id = keys::device_id(&peer_key);
        let (own_key, contacts_token) = {
            let s = self.state.lock().await;
            (s.keys.public(), s.keys.contacts_token)
        };
        let peer = Device {
            id: device_id.clone(),
            name: name.clone(),
            verified: false,
            trust: Trust::Everyone,
            contact: String::new(),
            kind: kind.clone(),
            services: vec![],
            radios: vec!["lan".into()],
            last_seen: now(),
            addrs: vec![conn.remote_address()],
            key: Some(peer_key),
        };
        self.notify(Notice::PairingCodeShown { pairing_id: pairing_id.clone(), peer, code: code.clone() });
        let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(pairing::TIMEOUT_SECONDS);
        let mut outcome = "failed".to_string();
        for attempt in 1..=pairing::MAX_ATTEMPTS {
            let (side, msg_b) = pairing::start_b(&code, &peer_key, &own_key);
            if proto::send(&mut send, &Msg::PakeB { msg: msg_b, attempt }).await.is_err() {
                outcome = "cancelled".into();
                break;
            }
            let reply = match tokio::time::timeout_at(deadline, proto::recv(&mut recv)).await {
                Err(_) => {
                    outcome = "timeout".into();
                    break;
                }
                Ok(Err(_)) => {
                    outcome = "cancelled".into();
                    break;
                }
                Ok(Ok(m)) => m,
            };
            let Msg::PakeA { msg, confirm, token_key } = reply else { break };
            let ok = side.finish(&msg).map(|k| (pairing::confirm_ok(&pairing::confirm(&k, &exporter, "a"), &confirm), k));
            match ok {
                Some((true, k)) => {
                    let _ = proto::send(&mut send, &Msg::ConfirmB { confirm: pairing::confirm(&k, &exporter, "b"), token_key: contacts_token.to_vec() }).await;
                    let _ = send.finish();
                    let mut s = self.state.lock().await;
                    s.pending_trust.insert(device_id.clone(), PendingTrust { key: peer_key, name: name.clone(), kind: kind.clone(), token_key: token_key.try_into().ok() });
                    outcome = "paired".into();
                    break;
                }
                _ => {
                    outcome = "wrong-code".into();
                    let _ = proto::send(&mut send, &Msg::PairResult { outcome: "wrong-code".into() }).await;
                }
            }
        }
        if outcome != "paired" && outcome != "wrong-code" {
            let _ = proto::send(&mut send, &Msg::PairResult { outcome: outcome.clone() }).await;
        }
        self.notify(Notice::PairingFinished { pairing_id, outcome, device_id });
    }

    /// The side that types the code: connect and wait for the peer's first SPAKE2 message.
    pub async fn start_pairing(&self, device_id: &str) -> Result<String, CoreError> {
        let (conn, peer_key, hello) = self.open_session(device_id).await?;
        let (mut send, mut recv) = conn.open_bi().await.map_err(|e| CoreError::Failed(e.to_string()))?;
        send.write_all(&[proto::STREAM_PAIRING]).await.map_err(|e| CoreError::Failed(e.to_string()))?;
        proto::send(&mut send, &Msg::PairRequest {}).await.map_err(|e| CoreError::Failed(e.to_string()))?;
        let msg_b = match tokio::time::timeout(std::time::Duration::from_secs(10), proto::recv(&mut recv)).await {
            Ok(Ok(Msg::PakeB { msg, .. })) => msg,
            _ => return Err(CoreError::Failed("the device did not start pairing".into())),
        };
        let (peer_name, peer_kind) = match hello {
            Msg::Hello { name, kind, .. } => (name, kind),
            _ => (String::new(), String::new()),
        };
        let pairing_id = format!("pair-{}", discovery::random_instance());
        let mut s = self.state.lock().await;
        if s.pairings.values().any(|p| p.device_id == device_id) {
            return Err(CoreError::Busy("a pairing with that device is running".into()));
        }
        s.pairings.insert(pairing_id.clone(), PairingA { device_id: device_id.into(), conn, send, recv, msg_b, peer_key, peer_name, peer_kind });
        Ok(pairing_id)
    }

    pub async fn submit_code(self: &Arc<Self>, pairing_id: &str, code: &str) -> Result<(), CoreError> {
        if !pairing::valid_code(code) {
            return Err(CoreError::InvalidArgs("the code is six digits".into()));
        }
        let mut p = self.state.lock().await.pairings.remove(pairing_id).ok_or_else(|| CoreError::NotFound(pairing_id.into()))?;
        let core = self.clone();
        let code = code.to_string();
        let pairing_id = pairing_id.to_string();
        tokio::spawn(async move {
            let (own_key, contacts_token) = {
                let s = core.state.lock().await;
                (s.keys.public(), s.keys.contacts_token)
            };
            let Some(exporter) = pairing::exporter(&p.conn) else { return };
            let (side, msg_a) = pairing::start_a(&code, &own_key, &p.peer_key);
            let key = side.finish(&p.msg_b);
            let confirm = key.as_ref().map(|k| pairing::confirm(k, &exporter, "a")).unwrap_or_else(|| vec![0; 32]);
            let mut outcome = "failed".to_string();
            if proto::send(&mut p.send, &Msg::PakeA { msg: msg_a, confirm, token_key: contacts_token.to_vec() }).await.is_ok() {
                match tokio::time::timeout(std::time::Duration::from_secs(10), proto::recv(&mut p.recv)).await {
                    Ok(Ok(Msg::ConfirmB { confirm, token_key })) => {
                        if key.map(|k| pairing::confirm_ok(&pairing::confirm(&k, &exporter, "b"), &confirm)).unwrap_or(false) {
                            outcome = "paired".into();
                            core.state.lock().await.pending_trust.insert(
                                p.device_id.clone(),
                                PendingTrust { key: p.peer_key, name: p.peer_name.clone(), kind: p.peer_kind.clone(), token_key: token_key.try_into().ok() },
                            );
                        }
                    }
                    Ok(Ok(Msg::PairResult { outcome: o })) if o == "wrong-code" => {
                        // The peer allows another attempt with a fresh SPAKE2 message.
                        if let Ok(Ok(Msg::PakeB { msg, .. })) = tokio::time::timeout(std::time::Duration::from_secs(5), proto::recv(&mut p.recv)).await {
                            p.msg_b = msg;
                            core.state.lock().await.pairings.insert(pairing_id.clone(), p);
                            core.notify(Notice::PairingFinished { pairing_id, outcome: "wrong-code".into(), device_id: String::new() });
                            return;
                        }
                        outcome = "wrong-code".into();
                    }
                    Ok(Ok(Msg::PairResult { outcome: o })) => outcome = o,
                    _ => {}
                }
            }
            p.conn.close(close::BYE.into(), b"");
            core.notify(Notice::PairingFinished { pairing_id, outcome, device_id: p.device_id });
        });
        Ok(())
    }

    pub async fn cancel_pairing(&self, pairing_id: &str) -> Result<(), CoreError> {
        let p = self.state.lock().await.pairings.remove(pairing_id).ok_or_else(|| CoreError::NotFound(pairing_id.into()))?;
        p.conn.close(close::BYE.into(), b"cancelled");
        self.notify(Notice::PairingFinished { pairing_id: pairing_id.into(), outcome: "cancelled".into(), device_id: p.device_id });
        Ok(())
    }

    // ---- trust ----

    /// Save a paired device (or change a saved one) as "device" (known) or "contact".
    pub async fn trust(&self, device_id: &str, as_: &str, contact: &str) -> Result<(), CoreError> {
        let level = match as_ {
            "device" => Trust::Known,
            "contact" => Trust::Contact,
            _ => return Err(CoreError::InvalidArgs(format!("unknown trust {as_:?}"))),
        };
        let changed = {
            let mut s = self.state.lock().await;
            let peer = if let Some(p) = s.pending_trust.remove(device_id) {
                Peer {
                    key: store::b64(&p.key),
                    name: p.name,
                    trust: level,
                    contact: contact.into(),
                    kind: p.kind,
                    token_keys: p.token_key.map(|k| vec![store::b64(&k)]).unwrap_or_default(),
                    source: "saved".into(),
                    device: String::new(),
                }
            } else if let Some(existing) = s.trust.get(device_id).cloned() {
                if existing.trust == Trust::Mine {
                    return Err(CoreError::InvalidArgs("my devices come from the account".into()));
                }
                Peer { trust: level, contact: contact.into(), ..existing }
            } else {
                return Err(CoreError::NotFound("pair with the device first".into()));
            };
            s.trust.put(peer.clone()).map_err(|e| CoreError::Failed(e.to_string()))?;
            let level = s.trust.get(device_id).map(|p| p.trust).unwrap_or(level);
            match s.devices.get_mut(device_id) {
                Some(d) => {
                    d.verified = true;
                    d.trust = level;
                    d.contact = contact.into();
                    d.name = peer.name.clone();
                    Some(d.clone())
                }
                None => None,
            }
        };
        if let Some(d) = changed {
            self.notify(Notice::DevicesChanged { changed: vec![d], removed: vec![] });
        }
        Ok(())
    }

    pub async fn forget(&self, device_id: &str) -> Result<(), CoreError> {
        let removed = {
            let mut s = self.state.lock().await;
            if s.trust.get(device_id).map(|p| p.trust == Trust::Mine).unwrap_or(false) {
                return Err(CoreError::InvalidArgs("my devices come from the account".into()));
            }
            s.pending_trust.remove(device_id);
            s.trust.remove(device_id).map_err(|e| CoreError::Failed(e.to_string()))?
        };
        if !removed {
            return Err(CoreError::NotFound(device_id.into()));
        }
        Ok(())
    }

    pub async fn block(&self, device_id: &str, blocked: bool) -> Result<(), CoreError> {
        let removed = {
            let mut s = self.state.lock().await;
            if blocked {
                let known = s.trust.get(device_id).cloned();
                let key = known.as_ref().and_then(|p| p.public()).or_else(|| s.devices.get(device_id).and_then(|d| d.key)).ok_or_else(|| CoreError::NotFound(device_id.into()))?;
                let name = known.as_ref().map(|p| p.name.clone()).or_else(|| s.devices.get(device_id).map(|d| d.name.clone())).unwrap_or_default();
                let peer = Peer { key: store::b64(&key), name, trust: Trust::Blocked, contact: String::new(), kind: String::new(), token_keys: vec![], source: "saved".into(), device: String::new() };
                s.trust.put(peer).map_err(|e| CoreError::Failed(e.to_string()))?;
                s.devices.remove(device_id).map(|_| device_id.to_string())
            } else {
                if s.trust.get(device_id).map(|p| p.trust == Trust::Blocked).unwrap_or(false) {
                    s.trust.remove(device_id).map_err(|e| CoreError::Failed(e.to_string()))?;
                }
                None
            }
        };
        if let Some(id) = removed {
            self.notify(Notice::DevicesChanged { changed: vec![], removed: vec![id] });
        }
        Ok(())
    }
    /// My devices from Connect Sync's nearby offers (connect.rs): exactly these transport keys are trust "mine".
    /// Devices in view that joined or left the set change trust at once.
    pub async fn set_mine(&self, members: Vec<Peer>) -> std::io::Result<()> {
        let changed = self.state.lock().await.set_mine(members)?;
        if !changed.is_empty() {
            self.notify(Notice::DevicesChanged { changed, removed: vec![] });
        }
        Ok(())
    }

    /// The account's devices now, by their ids there, with an offer or without. One of mine that isn't among them was
    /// removed from the account: it stops being mine and its sessions end. A missing offer alone ends no session.
    pub async fn keep_members(&self, members: &HashSet<String>) -> std::io::Result<()> {
        let gone = |device: &str| !device.is_empty() && !members.contains(device);
        let changed = {
            let mut s = self.state.lock().await;
            s.mine_links.retain(|(conn, device)| {
                if gone(device) && conn.close_reason().is_none() {
                    eprintln!("luma-nearbyd: a device was removed from the account: its session ends");
                    conn.close(close::REACH_DENIED.into(), b"reach");
                }
                !gone(device)
            });
            let left = s.trust.mine().values().filter(|p| !gone(&p.device)).cloned().collect();
            s.set_mine(left)?
        };
        if !changed.is_empty() {
            self.notify(Notice::DevicesChanged { changed, removed: vec![] });
        }
        Ok(())
    }

    /// The Connect sign-in this device has now: its device id there, "" when signed out. My devices, and the token
    /// they find this one by, are that sign-in's alone. At another one the list is emptied, the sessions that rest on
    /// it end and the token is renewed; what the person paired stays. What could not be written is tried again at the
    /// next call; until then the next start sees the old sign-in and does all of this again.
    pub async fn set_sign_in(&self, sign_in: &str) -> Result<(), String> {
        let (keys, emptied, rescan) = {
            let mut s = self.state.lock().await;
            let changed = s.keys.mine_for.as_deref() != Some(sign_in);
            if !changed && !s.sign_in_unsaved {
                return Ok(());
            }
            let had = !s.trust.mine().is_empty();
            let emptied = if changed {
                s.sign_in_unsaved = true;
                s.keys.renew_mine(sign_in);
                for (conn, _) in s.mine_links.drain(..) {
                    conn.close(close::REACH_DENIED.into(), b"reach");
                }
                s.trust.mine_for = Some(sign_in.to_string());
                s.trust.replace_mine(vec![])
            } else {
                s.trust.save()
            };
            (s.keys.clone(), emptied, changed.then_some(had))
        };
        if let Some(had) = rescan {
            self.republish().await;
            if had {
                self.rescan().await;
            }
        }
        // The list before the keys: the keys say which sign-in the list is for.
        emptied.map_err(|e| e.to_string())?;
        crate::secret::save(&keys, &store::state_dir(), self.keys_in_secret).await?;
        self.state.lock().await.sign_in_unsaved = false;
        Ok(())
    }

    /// Look at everything around again, as the devices known now.
    async fn rescan(&self) {
        let mut radios = self.discovery.lock().await;
        if !self.discovering().await {
            return;
        }
        radios.browse(false).await;
        let removed: Vec<String> = {
            let mut s = self.state.lock().await;
            s.instances.clear();
            std::mem::take(&mut s.devices).into_keys().collect()
        };
        radios.browse(true).await;
        drop(radios);
        if !removed.is_empty() {
            self.notify(Notice::DevicesChanged { changed: vec![], removed });
        }
    }
}

/// Forget `instance`: (the device, updated, when other instances still map to it; its id when none do).
fn lose(instances: &mut HashMap<String, String>, devices: &mut BTreeMap<String, Device>, instance: &str) -> (Option<Device>, Option<String>) {
    let Some(id) = instances.remove(instance) else { return (None, None) };
    if !instances.values().any(|v| *v == id) {
        return (None, devices.remove(&id).map(|_| id));
    }
    let radios = radios_of(instances, &id);
    match devices.get_mut(&id) {
        Some(d) if d.radios != radios => {
            if !radios.iter().any(|r| r == "lan") {
                d.addrs.clear();
            }
            d.radios = radios;
            (Some(d.clone()), None)
        }
        _ => (None, None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn radios_union_and_loss_keeps_or_drops_lan() {
        let dev = |radios: Vec<&str>| Device {
            id: "d1".into(),
            name: "n".into(),
            verified: true,
            trust: Trust::Everyone,
            contact: String::new(),
            kind: "computer".into(),
            services: vec![],
            radios: radios.into_iter().map(String::from).collect(),
            last_seen: 0,
            addrs: vec!["192.0.2.1:5".parse().unwrap()],
            key: None,
        };
        let mut instances: HashMap<String, String> =
            HashMap::from([("0a1b2c3d4e5f".into(), "d1".into()), ("ble-aa:bb:cc:dd:ee:ff".into(), "d1".into())]);
        assert_eq!(radios_of(&instances, "d1"), vec!["lan", "ble"]);
        let mut devices = BTreeMap::from([("d1".to_string(), dev(vec!["lan", "ble"]))]);
        let (changed, removed) = lose(&mut instances, &mut devices, "0a1b2c3d4e5f");
        let d = changed.unwrap();
        assert_eq!((d.radios.clone(), d.addrs.len(), removed), (vec!["ble".to_string()], 0, None));
        assert_eq!(lose(&mut instances, &mut devices, "ble-aa:bb:cc:dd:ee:ff"), (None, Some("d1".into())));
        assert!(devices.is_empty());
        assert_eq!(lose(&mut instances, &mut devices, "gone"), (None, None));
    }
}
