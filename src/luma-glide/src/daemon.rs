// SPDX-License-Identifier: Apache-2.0
//! The Glide session daemon: one task, one UDP socket, Mutter capture on the controlling device,
//! Mutter injection on the controlled one. Everything runs on one thread; a datagram is sent the
//! moment Mutter's EIS frame for it arrives.
use std::collections::{BTreeSet, HashMap, HashSet};
use std::net::SocketAddr;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{Stream, StreamExt};
use crate::edges::{self, Edge};
use reis::ei;
use reis::event::{DeviceCapability, EiEvent};
use snow::{HandshakeState, StatelessTransportState};
use tokio::net::UdpSocket;
use tokio::sync::{mpsc, oneshot};
use zbus::zvariant::Value;

use crate::mutter::*;
use crate::peers::{Directory, Peer};
use crate::stats::Stats;
use crate::wire::{self, Msg, Rel};

/// Hold Esc this long on the controlling keyboard to come home.
const ESC_HOLD: Duration = Duration::from_millis(750);
/// While the pointer is away, this much silence from the target brings it home. Counted from the crossing at the
/// earliest: before it the link only heard the 1 s idle heartbeat.
const AWAY_SILENCE: Duration = Duration::from_millis(300);
/// While away, a silence longer than this is a gap worth counting (stats).
const GAP: Duration = Duration::from_millis(50);
/// A link with no packets for this long is gone.
const LINK_SILENCE: Duration = Duration::from_secs(5);
/// A session (an armed edge) ends after this long without a crossing.
const IDLE_SESSION: Duration = Duration::from_secs(60 * 60);
const HEARTBEAT_AWAY: Duration = Duration::from_millis(20);
const HEARTBEAT_IDLE: Duration = Duration::from_millis(1000);
const HANDSHAKE_RESEND: Duration = Duration::from_millis(100);
const HANDSHAKE_GIVE_UP: Duration = Duration::from_secs(3);

pub fn now_us() -> u64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as u64 * 1_000_000 + ts.tv_nsec as u64 / 1000
}

fn wall_ms() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Role { Controller, Controlled }

pub enum Command {
    Start { device: String, edge: u8, reply: oneshot::Sender<Result<(), String>> },
    Stop { reply: oneshot::Sender<()> },
    /// Stop, and use this private key from now on.
    NewKey { key: Vec<u8>, reply: oneshot::Sender<()> },
    /// These devices were removed from the account: end what is open with them, either way.
    Removed { devices: HashSet<String> },
    Bench { device: String, seconds: u32, rate: u32, reply: oneshot::Sender<Result<String, String>> },
    Stats { reply: oneshot::Sender<String> },
}

/// What the Shell hears about (StateChanged, Crossed).
pub enum Event {
    State(Status),
    /// "in": the pointer arrived on this device at (x, y); "home": it came back here at (x, y);
    /// "out": it left this device at (x, y).
    Crossed(&'static str, f64, f64),
}

#[derive(Clone, Default, Debug, serde::Serialize)]
pub struct Status {
    pub state: String,      // idle | armed | away | controlled
    pub device: String,
    pub name: String,
    pub edge: String,
}

struct Link {
    peer: Peer,
    addr: SocketAddr,
    local_sid: u32,
    remote_sid: u32,
    ts: StatelessTransportState,
    tx_nonce: u64,
    replay: wire::Replay,
    rel: wire::Reliable,
    last_heard: Instant,
    last_ping: Instant,
    ping_id: u32,
    srtt_us: f64,
    /// (offset of the peer's clock from ours in us, rtt of that sample)
    offset: Option<(i64, u64)>,
    role: Role,
}

struct Pending {
    hs: HandshakeState,
    peer: Peer,
    addrs: Vec<SocketAddr>,
    local_sid: u32,
    msg1: Vec<u8>,
    started: Instant,
    last_sent: Instant,
    edge: u8,
    reply: Option<oneshot::Sender<Result<(), String>>>,
    bench: Option<(u32, u32, oneshot::Sender<Result<String, String>>)>,
}

#[derive(Clone, Copy)]
struct Bbox { x: f64, y: f64, w: f64, h: f64 }
impl Bbox {
    fn of(rects: impl Iterator<Item = (f64, f64, f64, f64)>) -> Option<Bbox> {
        let (mut x0, mut y0, mut x1, mut y1) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
        let mut any = false;
        for (x, y, w, h) in rects { any = true; x0 = x0.min(x); y0 = y0.min(y); x1 = x1.max(x + w); y1 = y1.max(y + h); }
        any.then(|| Bbox { x: x0, y: y0, w: x1 - x0, h: y1 - y0 })
    }
    /// Position 0..1 along `edge` of the point.
    fn along(&self, edge: u8, x: f64, y: f64) -> f32 {
        let v = if edge < 2 { (y - self.y) / self.h } else { (x - self.x) / self.w };
        v.clamp(0.0, 1.0) as f32
    }
    /// A point just inside `edge` at `pos`.
    fn point(&self, edge: u8, pos: f32, inset: f64) -> (f64, f64) {
        let p = pos as f64;
        match edge {
            0 => (self.x + inset, self.y + p * self.h),
            1 => (self.x + self.w - 1.0 - inset, self.y + p * self.h),
            2 => (self.x + p * self.w, self.y + inset),
            _ => (self.x + p * self.w, self.y + self.h - 1.0 - inset),
        }
    }
}

struct Capture {
    session: InputCaptureSessionProxy<'static>,
    conn: reis::event::Connection,
    edge: u8,
    zones: Vec<(f64, f64, f64, f64)>,
    bbox: Bbox,
    /// The outer edges armed on the picked side.
    armed: Vec<Edge>,
    active: Option<u32>,
    pos: f32,
    seq: u32,
    cdx: f64,
    cdy: f64,
    scx: f64,
    scy: f64,
    sd120x: i64,
    sd120y: i64,
    motion_dirty: bool,
    scroll_dirty: bool,
    last_event_us: u64,
    out: Vec<Msg>,
    esc_since: Option<Instant>,
    esc_swallow: bool,
    held_keys: BTreeSet<u32>,
    held_buttons: BTreeSet<u32>,
    last_cross: Instant,
    /// When the pointer last went over (Activated).
    away_since: Instant,
}

struct Inject {
    session: RemoteDesktopSessionProxy<'static>,
    conn: reis::event::Connection,
    abs: Option<reis::event::Device>,
    kbd: Option<reis::event::Device>,
    sequence: u32,
    regions: Vec<(f64, f64, f64, f64)>,
    bbox: Option<Bbox>,
    /// The regions' outer edges.
    outer: Vec<Edge>,
    x: f64,
    y: f64,
    applied: (i64, i64),
    scroll_applied: (i64, i64, i64, i64),
    entered: bool,
    entry_edge: u8,
    last_seq: u32,
    held_keys: BTreeSet<u32>,
    held_buttons: BTreeSet<u32>,
    released_for_silence: bool,
    pending_enter: Option<(u8, f32, i64, i64)>,
    abs_ready: bool,
}

#[derive(Default)]
struct Streams {
    cap_events: Option<reis::tokio::EiConvertEventStream>,
    cap_activated: Option<ActivatedStream>,
    cap_deactivated: Option<DeactivatedStream>,
    cap_closed: Option<futures_util::stream::BoxStream<'static, ()>>,
    inj_events: Option<reis::tokio::EiConvertEventStream>,
    inj_closed: Option<crate::mutter::rd::ClosedStream>,
}

async fn next_of<S: Stream + Unpin>(s: &mut Option<S>) -> Option<S::Item> {
    match s {
        Some(s) => s.next().await,
        None => std::future::pending().await,
    }
}

pub struct Daemon {
    bus: zbus::Connection,
    sock: UdpSocket,
    key: Vec<u8>,
    dir: Directory,
    pending: Option<Pending>,
    controller: Option<Link>,
    controlled: Option<Link>,
    capture: Option<Capture>,
    inject: Option<Inject>,
    stats: Stats,
    bench: Option<(Instant, Duration, u32, Instant, u32, oneshot::Sender<Result<String, String>>)>,
    status: Arc<Mutex<Status>>,
    status_tx: mpsc::UnboundedSender<Event>,
    awake: crate::power::Awake,
    wifi: crate::wifihold::WifiHold,
}

impl Daemon {
    pub fn new(bus: zbus::Connection, sock: UdpSocket, key: Vec<u8>, dir: Directory,
               status: Arc<Mutex<Status>>, status_tx: mpsc::UnboundedSender<Event>) -> Self {
        Daemon { bus, sock, key, dir, pending: None, controller: None, controlled: None, capture: None,
                 inject: None, stats: Stats::default(), bench: None, status, status_tx, awake: Default::default(),
                 wifi: crate::wifihold::wifi_hold() }
    }

    pub async fn run(mut self, mut commands: mpsc::Receiver<Command>) {
        let mut st = Streams::default();
        let mut buf = vec![0u8; 2048];
        let mut tick = tokio::time::interval(Duration::from_millis(4));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut idle = tokio::time::interval(Duration::from_secs(1));
        idle.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            tokio::select! {
                biased;
                // Before the socket: a device whose session is to end can't put that off by sending without a pause.
                Some(cmd) = commands.recv() => self.on_command(cmd, &mut st).await,
                r = self.sock.recv_from(&mut buf) => {
                    if let Ok((n, from)) = r { let pkt = buf[..n].to_vec(); self.on_datagram(&pkt, from, &mut st).await; }
                }
                Some(ev) = next_of(&mut st.cap_events) => self.on_capture_event(ev).await,
                Some(ev) = next_of(&mut st.inj_events) => self.on_inject_event(ev),
                Some(sig) = next_of(&mut st.cap_activated) => {
                    if let Ok(a) = sig.args() { self.on_activated(a.activation_id, a.cursor_position).await; }
                }
                Some(_) = next_of(&mut st.cap_deactivated) => {
                    if let Some(c) = self.capture.as_mut() { c.active = None; }
                    self.publish();
                }
                Some(_) = next_of(&mut st.cap_closed) => { log("capture session closed by Mutter"); self.end_capture(&mut st).await; }
                Some(_) = next_of(&mut st.inj_closed) => { log("injection session closed by Mutter"); self.end_inject(&mut st).await; }
                // 4 ms while anything is connected; idle, one wake a second (no radio, no battery cost).
                _ = tick.tick(), if self.busy() => self.on_tick(&mut st).await,
                _ = idle.tick(), if !self.busy() => self.on_tick(&mut st).await,
            }
        }
    }

    fn busy(&self) -> bool {
        self.pending.is_some() || self.controller.is_some() || self.controlled.is_some() || self.bench.is_some()
    }

    fn publish(&self) {
        let mut s = Status::default();
        s.state = "idle".into();
        if let (Some(l), Some(c)) = (&self.controller, &self.capture) {
            s.state = if c.active.is_some() { "away" } else { "armed" }.into();
            s.device = l.peer.device.clone();
            s.name = l.peer.name.clone();
            s.edge = wire::edge_name(c.edge).into();
        } else if let Some(l) = &self.controlled {
            s.state = "controlled".into();
            s.device = l.peer.device.clone();
            s.name = l.peer.name.clone();
        }
        let mut cur = self.status.lock().unwrap();
        if cur.state != s.state || cur.device != s.device || cur.edge != s.edge {
            *cur = s.clone();
            let _ = self.status_tx.send(Event::State(s));
        }
    }

    // ---------------------------------------------------------------- commands
    async fn on_command(&mut self, cmd: Command, st: &mut Streams) {
        match cmd {
            Command::Start { device, edge, reply } => {
                if let (Some(l), Some(c)) = (&self.controller, &self.capture) {
                    if l.peer.device == device && c.edge == edge { let _ = reply.send(Ok(())); return; }
                }
                self.stop_controller(st).await;
                match self.dir.find(&device) {
                    Some(peer) => self.initiate(peer, edge, Some(reply), None).await,
                    None => { let _ = reply.send(Err(format!("{device} is not one of your devices that is online"))); }
                }
            }
            Command::Bench { device, seconds, rate, reply } => {
                self.stop_controller(st).await;
                match self.dir.find(&device) {
                    Some(peer) => self.initiate(peer, 1, None, Some((seconds, rate, reply))).await,
                    None => { let _ = reply.send(Err(format!("unknown device {device}"))); }
                }
            }
            Command::Stop { reply } => {
                self.stop_all(st).await;
                let _ = reply.send(());
            }
            Command::NewKey { key, reply } => {
                self.stop_all(st).await;
                self.key = key;
                let _ = reply.send(());
            }
            Command::Removed { devices } => {
                let gone = |l: &Link| devices.contains(&l.peer.device);
                if let Some(l) = self.controller.as_ref().filter(|l| gone(l)) {
                    log(&format!("{} was removed from the account: its session ends", l.peer.name));
                    self.stop_controller(st).await;
                } else if self.pending.as_ref().is_some_and(|p| devices.contains(&p.peer.device)) {
                    self.stop_controller(st).await;
                }
                if let Some(l) = self.controlled.as_ref().filter(|l| gone(l)) {
                    log(&format!("{} was removed from the account: its session ends", l.peer.name));
                    self.drop_controlled(st).await;
                }
            }
            Command::Stats { reply } => { let _ = reply.send(self.stats.report()); }
        }
    }

    async fn stop_all(&mut self, st: &mut Streams) {
        self.stop_controller(st).await;
        if self.controlled.is_some() { self.drop_controlled(st).await; }
    }

    async fn initiate(&mut self, peer: Peer, edge: u8, reply: Option<oneshot::Sender<Result<(), String>>>,
                      bench: Option<(u32, u32, oneshot::Sender<Result<String, String>>)>) {
        let params: snow::params::NoiseParams = wire::NOISE.parse().unwrap();
        let built = snow::Builder::new(params)
            .local_private_key(&self.key).and_then(|b| b.remote_public_key(&peer.pubkey)).and_then(|b| b.build_initiator());
        let mut hs = match built { Ok(h) => h, Err(e) => { if let Some(r) = reply { let _ = r.send(Err(e.to_string())); } return; } };
        let local_sid: u32 = rand_u32();
        let hello = serde_json::json!({"v": 1, "device": self.dir.me.device, "name": self.dir.me.name}).to_string();
        let mut m = vec![0u8; 512];
        let n = match hs.write_message(hello.as_bytes(), &mut m) { Ok(n) => n, Err(e) => { if let Some(r) = reply { let _ = r.send(Err(e.to_string())); } return; } };
        let mut msg1 = vec![wire::HS1];
        msg1.extend_from_slice(&local_sid.to_le_bytes());
        msg1.extend_from_slice(&m[..n]);
        let addrs = peer.addrs.clone();
        for a in &addrs { let _ = self.sock.send_to(&msg1, a).await; }   // every address at once; the first answer wins
        let now = Instant::now();
        self.pending = Some(Pending { hs, peer, addrs, local_sid, msg1, started: now, last_sent: now, edge, reply, bench });
    }

    // ---------------------------------------------------------------- datagrams
    async fn on_datagram(&mut self, pkt: &[u8], from: SocketAddr, st: &mut Streams) {
        let mut r = wire::R::new(pkt);
        match r.u8() {
            Some(wire::HS1) => self.on_hs1(&mut r, from, st).await,
            Some(wire::HS2) => self.on_hs2(&mut r, from, st).await,
            Some(wire::DATA) => {
                let (Some(sid), Some(nonce)) = (r.u32(), r.u64()) else { return };
                let ct = r.rest();
                let which = if self.controller.as_ref().is_some_and(|l| l.local_sid == sid) { Role::Controller }
                    else if self.controlled.as_ref().is_some_and(|l| l.local_sid == sid) { Role::Controlled } else { return };
                let link = if which == Role::Controller { self.controller.as_mut().unwrap() } else { self.controlled.as_mut().unwrap() };
                let mut plain = vec![0u8; ct.len()];
                let Ok(n) = link.ts.read_message(nonce, ct, &mut plain) else { return };
                if !link.replay.check_and_set(nonce) { return; }
                let now = Instant::now();
                if which == Role::Controller {
                    let away = self.capture.as_ref().and_then(|c| c.active.map(|_| c.away_since)).or(self.bench.as_ref().map(|b| b.0));
                    if let Some(since) = away {
                        let gap = now.duration_since(link.last_heard.max(since));
                        if gap > GAP { self.stats.gap_us.push(gap.as_micros() as u64); }
                    }
                }
                link.last_heard = now;
                link.addr = from; // roaming: answer where the peer is now
                let Some(msgs) = wire::decode(&plain[..n]) else { return };
                self.on_messages(which, msgs, st).await;
            }
            _ => {}
        }
    }

    async fn on_hs1(&mut self, r: &mut wire::R<'_>, from: SocketAddr, st: &mut Streams) {
        let Some(remote_sid) = r.u32() else { return };
        let msg = r.rest();
        let params: snow::params::NoiseParams = wire::NOISE.parse().unwrap();
        let Ok(mut hs) = snow::Builder::new(params).local_private_key(&self.key).and_then(|b| b.build_responder()) else { return };
        let mut payload = vec![0u8; 512];
        if hs.read_message(msg, &mut payload).is_err() { return; }
        let Some(rs) = hs.get_remote_static().map(|k| k.to_vec()) else { return };
        // Own devices only: the static key must be a current member's Glide key.
        self.dir.refresh();
        let Some(peer) = self.dir.by_key(&rs) else {
            // Maybe an offer this device hasn't read yet: read the zone; the initiator resends every 100 ms.
            if self.dir.wake() { log(&format!("unknown key from {from}: reading the account's Glide offers")); }
            return;
        };
        if !self.allow_control() { log(&format!("{} asked to control this device; that is turned off here", peer.name)); return; }
        if self.controlled.as_ref().is_some_and(|l| l.remote_sid == remote_sid && l.peer.device == peer.device) {
            return; // a resent HS1 of the link we already have; our HS2 was lost, the peer will retry Start
        }
        let local_sid = rand_u32();
        let hello = serde_json::json!({"v": 1, "device": self.dir.me.device, "name": self.dir.me.name}).to_string();
        let mut m = vec![0u8; 512];
        let Ok(n) = hs.write_message(hello.as_bytes(), &mut m) else { return };
        let Ok(ts) = hs.into_stateless_transport_mode() else { return };
        let mut out = vec![wire::HS2];
        out.extend_from_slice(&remote_sid.to_le_bytes());
        out.extend_from_slice(&local_sid.to_le_bytes());
        out.extend_from_slice(&m[..n]);
        let _ = self.sock.send_to(&out, from).await;
        if self.controlled.is_some() { self.drop_controlled(st).await; }
        log(&format!("{} connected from {from}", peer.name));
        let name = peer.name.clone();
        self.controlled = Some(new_link(peer, from, local_sid, remote_sid, ts, Role::Controlled));
        if let Err(e) = self.start_inject(st).await {
            log(&format!("cannot inject: {e}"));
            self.drop_controlled(st).await;
        } else {
            self.awake.hold(&name).await;
        }
        self.publish();
    }

    async fn on_hs2(&mut self, r: &mut wire::R<'_>, from: SocketAddr, st: &mut Streams) {
        let (Some(sid_i), Some(sid_r)) = (r.u32(), r.u32()) else { return };
        let msg = r.rest();
        let Some(mut p) = self.pending.take() else { return };
        if p.local_sid != sid_i { self.pending = Some(p); return; }
        let mut payload = vec![0u8; 512];
        if p.hs.read_message(msg, &mut payload).is_err() { self.pending = Some(p); return; }
        let Ok(ts) = p.hs.into_stateless_transport_mode() else { return };
        log(&format!("connected to {} at {from}", p.peer.name));
        self.controller = Some(new_link(p.peer, from, p.local_sid, sid_r, ts, Role::Controller));
        if let Some((secs, rate, reply)) = p.bench {
            let now = Instant::now();
            self.stats = Stats::default();
            self.bench = Some((now, Duration::from_secs(secs as u64), rate.max(1), now, 0, reply));
            return;
        }
        let res = self.start_capture(p.edge, st).await;
        if let Err(e) = &res { log(&format!("cannot capture: {e}")); self.stop_controller(st).await; }
        if let Some(reply) = p.reply { let _ = reply.send(res); }
        self.publish();
    }

    fn allow_control(&self) -> bool { crate::options::get().allow_control }

    async fn send(&mut self, role: Role, msgs: &[Msg]) {
        let link = match role { Role::Controller => self.controller.as_mut(), Role::Controlled => self.controlled.as_mut() };
        let Some(link) = link else { return };
        send_on(&self.sock, link, msgs).await;
    }

    async fn on_messages(&mut self, from: Role, msgs: Vec<Msg>, st: &mut Streams) {
        let mut reply = Vec::new();
        let mut delivered = Vec::new();
        let t_recv = now_us();
        for m in msgs {
            match m {
                Msg::Ping { id, t1 } => reply.push(Msg::Pong { id, t1, t2: now_us() }),
                Msg::Pong { t1, t2, .. } => {
                    let link = self.link_mut(from);
                    if let Some(link) = link {
                        let now = now_us();
                        let rtt = now.saturating_sub(t1);
                        link.srtt_us = if link.srtt_us == 0.0 { rtt as f64 } else { link.srtt_us * 0.875 + rtt as f64 * 0.125 };
                        let off = t2 as i64 - ((t1 + now) / 2) as i64;
                        if link.offset.is_none_or(|(_, best)| rtt <= best + 200) { link.offset = Some((off, rtt)); }
                        self.stats.rtt.push(rtt);
                    }
                }
                Msg::Ack { rseq } => { if let Some(l) = self.link_mut(from) { l.rel.acked(rseq); } }
                Msg::Rel { rseq, rel } => {
                    if let Some(l) = self.link_mut(from) { delivered.extend(l.rel.accept(rseq, rel)); }
                }
                Msg::Motion { seq, cdx, cdy, t_us } => {
                    if from == Role::Controlled {
                        let t_inj = self.inject_motion(seq, cdx, cdy);
                        if let Some(t_inj) = t_inj {
                            if seq % 2 == 0 { reply.push(Msg::MotionAck { seq, t_recv, t_inj }); }
                        }
                        let _ = t_us;
                    }
                }
                Msg::Scroll { cx, cy, cdx120, cdy120 } => { if from == Role::Controlled { self.inject_scroll(cx, cy, cdx120, cdy120); } }
                Msg::MotionAck { seq, t_recv, t_inj } => self.on_motion_ack(seq, t_recv, t_inj),
            }
        }
        for rel in delivered { self.on_rel(from, rel, st).await; }
        if let Some(l) = self.link_mut(from) { if l.rel.ack_due { reply.push(l.rel.ack()); } }
        if !reply.is_empty() { self.send(from, &reply).await; }
    }

    fn link_mut(&mut self, role: Role) -> Option<&mut Link> {
        match role { Role::Controller => self.controller.as_mut(), Role::Controlled => self.controlled.as_mut() }
    }

    async fn on_rel(&mut self, from: Role, rel: Rel, st: &mut Streams) {
        match (from, rel) {
            (Role::Controlled, Rel::Enter { edge, pos, clip_ms, cdx, cdy }) => {
                let _ = clip_ms; // Universal Clipboard: ask Connect Sync to read the clipboard zone now (follow-up hook)
                self.inject_enter(wire::opposite(edge), pos, cdx, cdy);
            }
            (Role::Controlled, Rel::Key { code, down }) => self.inject_key(code, down),
            (Role::Controlled, Rel::Button { code, down, cdx, cdy }) => self.inject_button(code, down, cdx, cdy),
            (Role::Controlled, Rel::ScrollStop { x, y }) => self.inject_scroll_stop(x, y),
            (Role::Controlled, Rel::ReleaseAll) => {
                // the controller only sends this when the pointer is home: Esc held, Stop, silence
                if let Some(i) = self.inject.as_mut().filter(|i| i.entered) {
                    i.entered = false;
                    let _ = self.status_tx.send(Event::Crossed("out", i.x, i.y));
                }
                self.inject_release_all();
            }
            (Role::Controlled, Rel::Bye) => { log("controller said bye"); self.drop_controlled(st).await; }
            (Role::Controller, Rel::Leave { edge, pos }) => {
                let _ = edge;
                self.come_home(Some(pos)).await;
            }
            (Role::Controller, Rel::Bye) => { log("target said bye"); self.stop_controller(st).await; }
            _ => {}
        }
    }

    // ---------------------------------------------------------------- timers
    async fn on_tick(&mut self, st: &mut Streams) {
        let now = Instant::now();
        // handshake resend / give up
        if let Some(p) = self.pending.as_mut() {
            if now.duration_since(p.started) > HANDSHAKE_GIVE_UP {
                let p = self.pending.take().unwrap();
                let msg = format!("{} did not answer", p.peer.name);
                log(&msg);
                self.dir.wake();   // it may have moved: read the account's Glide offers again
                if let Some(r) = p.reply { let _ = r.send(Err(msg.clone())); }
                if let Some((_, _, r)) = p.bench { let _ = r.send(Err(msg)); }
            } else if now.duration_since(p.last_sent) > HANDSHAKE_RESEND {
                p.last_sent = now;
                for a in &p.addrs { let _ = self.sock.send_to(&p.msg1, a).await; }
            }
        }
        // Esc held: come home
        let mut esc_fire = false;
        if let Some(c) = self.capture.as_mut() {
            if let Some(t) = c.esc_since { if now.duration_since(t) >= ESC_HOLD { c.esc_since = None; c.esc_swallow = true; esc_fire = true; } }
        }
        if esc_fire { log("Esc held: coming home"); self.come_home(None).await; }
        // links: heartbeat, resend, silence
        for role in [Role::Controller, Role::Controlled] {
            // since when the pointer is away (controller) or here from the other device (controlled)
            let away_since = match role {
                Role::Controller => self.capture.as_ref().and_then(|c| c.active.map(|_| c.away_since)).or(self.bench.as_ref().map(|b| b.0)),
                Role::Controlled => self.inject.as_ref().filter(|i| i.entered).map(|_| now),   // (silence counts from last_heard)
            };
            let away = away_since.is_some();
            let link = match role { Role::Controller => self.controller.as_mut(), Role::Controlled => self.controlled.as_mut() };
            let Some(link) = link else { continue };
            let silent = now.duration_since(link.last_heard);
            if silent > LINK_SILENCE {
                log(&format!("{} went quiet", link.peer.name));
                match role { Role::Controller => self.stop_controller(st).await, Role::Controlled => self.drop_controlled(st).await }
                continue;
            }
            let mut out = Vec::new();
            let hb = if away { HEARTBEAT_AWAY } else { HEARTBEAT_IDLE };
            if now.duration_since(link.last_ping) >= hb {
                link.last_ping = now;
                link.ping_id = link.ping_id.wrapping_add(1);
                out.push(Msg::Ping { id: link.ping_id, t1: now_us() });
            }
            let rto = Duration::from_micros((link.srtt_us * 2.0).max(8000.0) as u64);
            out.extend(link.rel.due(now_us(), rto));
            if !out.is_empty() { send_on(&self.sock, link, &out).await; }
            let quiet_from = away_since.map(|t| if role == Role::Controller { link.last_heard.max(t) } else { link.last_heard });
            if quiet_from.is_some_and(|t| now.duration_since(t) > AWAY_SILENCE) {
                match role {
                    Role::Controller if self.bench.is_none() => { log("target silent: pointer comes home"); self.come_home(None).await; }
                    Role::Controlled => {
                        if let Some(i) = self.inject.as_mut() { if !i.released_for_silence { i.released_for_silence = true; } }
                        self.inject_release_all();
                    }
                    _ => {}
                }
            }
        }
        if let Some(c) = &self.capture {
            if c.active.is_none() && now.duration_since(c.last_cross) > IDLE_SESSION { log("session idle for an hour: ending"); self.stop_controller(st).await; }
        }
        self.bench_tick().await;
        self.sync_wifi();
    }

    /// Wi-Fi low latency while the pointer is away from here or here from another device (wifihold.rs).
    fn sync_wifi(&self) {
        let away = self.capture.as_ref().is_some_and(|c| c.active.is_some()) || self.bench.is_some();
        let here = self.inject.as_ref().is_some_and(|i| i.entered);
        let live = match (&self.controller, &self.controlled) {
            (Some(l), _) if away => Some(l.peer.name.as_str()),
            (_, Some(l)) if here => Some(l.peer.name.as_str()),
            _ => None,
        };
        self.wifi.set(live, self.controller.is_some() || self.controlled.is_some());
    }

    // ---------------------------------------------------------------- capture (controlling device)
    async fn start_capture(&mut self, edge: u8, st: &mut Streams) -> Result<(), String> {
        let ic = InputCaptureProxy::new(&self.bus).await.map_err(es)?;
        let path = ic.create_session(CAP_KEYBOARD | CAP_POINTER).await.map_err(es)?;
        let session = InputCaptureSessionProxy::builder(&self.bus).path(path).map_err(es)?.build().await.map_err(es)?;
        let (serial, zones) = session.get_zones().await.map_err(es)?;
        let zones: Vec<(f64, f64, f64, f64)> = zones.iter().map(|&(w, h, x, y)| (x as f64, y as f64, w as f64, h as f64)).collect();
        let bbox = Bbox::of(zones.iter().copied()).ok_or("no screens")?;
        // Every screen's own edge on that side that no other screen shares,
        // not only the ones on the layout's bounding box.
        let mut armed = Vec::new();
        for e in edges::outer(&zones).into_iter().filter(|e| e.side == edge) {
            match session.add_barrier(serial, &edges::barrier(&e)).await {
                Ok(_) => armed.push(e),
                Err(err) => log(&format!("barrier {:?} refused: {err}", edges::barrier(&e))),
            }
        }
        if armed.is_empty() { let _ = session.close().await; return Err("no barrier fits that edge".into()); }
        st.cap_activated = Some(session.receive_activated().await.map_err(es)?);
        st.cap_deactivated = Some(session.receive_deactivated().await.map_err(es)?);
        let closed = session.receive_closed().await.map_err(es)?.map(|_| ());
        let disabled = session.receive_disabled().await.map_err(es)?.map(|_| ());
        st.cap_closed = Some(futures_util::stream::select(closed, disabled).boxed());
        let fd = session.connect_to_eis().await.map_err(es)?;
        let fd: std::os::fd::OwnedFd = fd.into();
        let ctx = ei::Context::new(UnixStream::from(fd)).map_err(es)?;
        let (conn, events) = ctx.handshake_tokio("luma-glide", ei::handshake::ContextType::Receiver).await.map_err(es)?;
        st.cap_events = Some(events);
        session.enable().await.map_err(es)?;
        let now = Instant::now();
        self.capture = Some(Capture {
            session, conn, edge, zones, bbox, armed, active: None, pos: 0.5, seq: 0, cdx: 0.0, cdy: 0.0, scx: 0.0, scy: 0.0,
            sd120x: 0, sd120y: 0, motion_dirty: false, scroll_dirty: false, last_event_us: 0, out: Vec::new(),
            esc_since: None, esc_swallow: false, held_keys: BTreeSet::new(), held_buttons: BTreeSet::new(), last_cross: now,
            away_since: now,
        });
        log(&format!("armed the {} edge", wire::edge_name(edge)));
        Ok(())
    }

    async fn on_activated(&mut self, activation_id: u32, (x, y): (f64, f64)) {
        let Some(c) = self.capture.as_mut() else { return };
        c.active = Some(activation_id);
        c.pos = c.bbox.along(c.edge, x, y);
        c.last_cross = Instant::now();
        c.away_since = c.last_cross;
        c.esc_since = None;
        c.esc_swallow = false;
        let _ = self.status_tx.send(Event::Crossed("out", x, y));
        let enter = Rel::Enter { edge: c.edge, pos: c.pos, clip_ms: wall_ms(), cdx: c.cdx as i64, cdy: c.cdy as i64 };
        let Some(link) = self.controller.as_mut() else { return };
        let m = link.rel.push(enter, now_us());
        send_on(&self.sock, link, &[m]).await;
        self.publish();
    }

    async fn on_capture_event(&mut self, ev: Result<EiEvent, reis::Error>) {
        let Ok(ev) = ev else { return };
        let Some(c) = self.capture.as_mut() else { return };
        match ev {
            EiEvent::SeatAdded(s) => {
                s.seat.bind_capabilities(DeviceCapability::Pointer | DeviceCapability::Keyboard | DeviceCapability::Button
                    | DeviceCapability::Scroll | DeviceCapability::PointerAbsolute);
                let _ = c.conn.flush();
            }
            EiEvent::PointerMotion(m) => { c.cdx += m.dx as f64 * wire::FIXED; c.cdy += m.dy as f64 * wire::FIXED; c.motion_dirty = true; c.last_event_us = m.time; }
            EiEvent::ScrollDelta(s) => { c.scx += s.dx as f64 * wire::FIXED; c.scy += s.dy as f64 * wire::FIXED; c.scroll_dirty = true; }
            EiEvent::ScrollDiscrete(s) => { c.sd120x += s.discrete_dx as i64; c.sd120y += s.discrete_dy as i64; c.scroll_dirty = true; }
            EiEvent::ScrollStop(s) => { let rel = Rel::ScrollStop { x: s.x, y: s.y }; queue_rel(c, &mut self.controller, rel); }
            EiEvent::Button(b) => {
                let down = b.state == ei::button::ButtonState::Press;
                if down { c.held_buttons.insert(b.button); } else { c.held_buttons.remove(&b.button); }
                let rel = Rel::Button { code: b.button, down, cdx: c.cdx as i64, cdy: c.cdy as i64 };
                queue_rel(c, &mut self.controller, rel);
            }
            EiEvent::KeyboardKey(k) => {
                let down = k.state == ei::keyboard::KeyState::Press;
                if k.key == 1 {
                    // Esc: held = come home; a tap still reaches the target.
                    if down { if c.esc_since.is_none() && !c.esc_swallow { c.esc_since = Some(Instant::now()); } return; }
                    if c.esc_swallow { c.esc_swallow = false; return; }
                    if c.esc_since.take().is_some() {
                        queue_rel(c, &mut self.controller, Rel::Key { code: 1, down: true });
                        queue_rel(c, &mut self.controller, Rel::Key { code: 1, down: false });
                    }
                } else {
                    if down { c.held_keys.insert(k.key); } else { c.held_keys.remove(&k.key); }
                    queue_rel(c, &mut self.controller, Rel::Key { code: k.key, down });
                }
            }
            EiEvent::Frame(f) => {
                if c.active.is_none() { c.out.clear(); c.motion_dirty = false; c.scroll_dirty = false; return; }
                let t = if f.time > 0 { f.time } else { c.last_event_us };
                if c.motion_dirty {
                    c.seq = c.seq.wrapping_add(1);
                    c.out.insert(0, Msg::Motion { seq: c.seq, cdx: c.cdx as i64, cdy: c.cdy as i64, t_us: t });
                    self.stats.capture_us.push(now_us().saturating_sub(t));
                    self.stats.sent.insert(c.seq, (t, now_us()));
                    c.motion_dirty = false;
                }
                if c.scroll_dirty {
                    c.out.push(Msg::Scroll { cx: c.scx as i64, cy: c.scy as i64, cdx120: c.sd120x, cdy120: c.sd120y });
                    c.scroll_dirty = false;
                }
                if c.out.is_empty() { return; }
                let out = std::mem::take(&mut c.out);
                if let Some(link) = self.controller.as_mut() { send_on(&self.sock, link, &out).await; }
            }
            _ => {}
        }
    }

    /// The pointer returns to this device: at `pos` along the armed edge, else where it left.
    async fn come_home(&mut self, pos: Option<f32>) {
        let Some(c) = self.capture.as_mut() else { return };
        let Some(_aid) = c.active.take() else { return };
        let pos = pos.unwrap_or(c.pos);
        let (x, y) = c.bbox.point(c.edge, pos, 0.0);
        let (x, y) = edges::nearest(&c.armed, x, y, 2.0).unwrap_or_else(|| clamp_into(&c.zones, x, y));
        let mut opts = HashMap::new();
        opts.insert("cursor_position", Value::from((x, y)));
        if let Err(e) = c.session.release(opts).await { log(&format!("release: {e}")); }
        let _ = self.status_tx.send(Event::Crossed("home", x, y));
        c.held_keys.clear();
        c.held_buttons.clear();
        c.esc_since = None;
        c.last_cross = Instant::now();
        if let Some(link) = self.controller.as_mut() {
            let m = link.rel.push(Rel::ReleaseAll, now_us());
            send_on(&self.sock, link, &[m]).await;
        }
        self.publish();
    }

    async fn end_capture(&mut self, st: &mut Streams) {
        st.cap_events = None; st.cap_activated = None; st.cap_deactivated = None; st.cap_closed = None;
        if let Some(c) = self.capture.take() { let _ = c.session.close().await; }
        self.publish();
    }

    async fn stop_controller(&mut self, st: &mut Streams) {
        self.pending = None;
        self.come_home(None).await;
        if let Some(link) = self.controller.as_mut() {
            let m = link.rel.push(Rel::Bye, now_us());
            send_on(&self.sock, link, &[m.clone()]).await;
            send_on(&self.sock, link, &[m]).await;
        }
        self.controller = None;
        if let Some((_, _, _, _, _, reply)) = self.bench.take() { let _ = reply.send(Err("stopped".into())); }
        self.end_capture(st).await;
    }

    // ---------------------------------------------------------------- injection (controlled device)
    async fn start_inject(&mut self, st: &mut Streams) -> Result<(), String> {
        if self.inject.is_some() { return Ok(()); }
        let rd = RemoteDesktopProxy::new(&self.bus).await.map_err(es)?;
        let path = rd.create_session().await.map_err(es)?;
        let session = RemoteDesktopSessionProxy::builder(&self.bus).path(path).map_err(es)?.build().await.map_err(es)?;
        st.inj_closed = Some(session.receive_closed().await.map_err(es)?);
        session.start().await.map_err(es)?;
        let mut opts = HashMap::new();
        opts.insert("device-types", Value::from(DEV_KEYBOARD | DEV_POINTER));
        let fd = session.connect_to_eis(opts).await.map_err(es)?;
        let fd: std::os::fd::OwnedFd = fd.into();
        let ctx = ei::Context::new(UnixStream::from(fd)).map_err(es)?;
        let (conn, events) = ctx.handshake_tokio("luma-glide", ei::handshake::ContextType::Sender).await.map_err(es)?;
        st.inj_events = Some(events);
        self.inject = Some(Inject {
            session, conn, abs: None, kbd: None, sequence: 1, regions: Vec::new(), bbox: None, outer: Vec::new(),
            x: 0.0, y: 0.0, applied: (0, 0), scroll_applied: (0, 0, 0, 0), entered: false, entry_edge: 0, last_seq: 0,
            held_keys: BTreeSet::new(), held_buttons: BTreeSet::new(), released_for_silence: false, pending_enter: None, abs_ready: false,
        });
        Ok(())
    }

    fn on_inject_event(&mut self, ev: Result<EiEvent, reis::Error>) {
        let Ok(ev) = ev else { return };
        let Some(i) = self.inject.as_mut() else { return };
        match ev {
            EiEvent::SeatAdded(s) => {
                s.seat.bind_capabilities(DeviceCapability::PointerAbsolute | DeviceCapability::Keyboard
                    | DeviceCapability::Button | DeviceCapability::Scroll);
                let _ = i.conn.flush();
            }
            EiEvent::DeviceAdded(d) => {
                let dev = d.device;
                debug(&format!("inject device {:?} abs={} kbd={} regions={:?}", dev.name(), dev.has_capability(DeviceCapability::PointerAbsolute),
                    dev.has_capability(DeviceCapability::Keyboard), dev.regions()));
                if dev.has_capability(DeviceCapability::PointerAbsolute) && i.abs.is_none() {
                    i.regions = dev.regions().iter().map(|r| (r.x as f64, r.y as f64, r.width as f64, r.height as f64)).collect();
                    i.bbox = Bbox::of(i.regions.iter().copied());
                    i.outer = edges::outer(&i.regions);
                    i.abs = Some(dev);
                } else if dev.has_capability(DeviceCapability::Keyboard) && i.kbd.is_none() {
                    i.kbd = Some(dev);
                }
            }
            EiEvent::DeviceResumed(d) => {
                d.device.device().start_emulating(d.serial, i.sequence);
                i.sequence += 1;
                let _ = i.conn.flush();
                if i.abs.as_ref() == Some(&d.device) {
                    i.abs_ready = true;
                    if let Some((e, p, x, y)) = i.pending_enter.take() { self.inject_enter(e, p, x, y); return; }
                }
                let _ = i.conn.flush();
            }
            EiEvent::DeviceRemoved(d) => {
                if i.abs.as_ref() == Some(&d.device) { i.abs = None; }
                if i.kbd.as_ref() == Some(&d.device) { i.kbd = None; }
            }
            EiEvent::Disconnected(d) => log(&format!("EIS disconnected: {:?} {:?}", d.reason, d.explanation)),
            other => debug(&format!("inject event {other:?}")),
        }
    }

    fn inject_enter(&mut self, entry_edge: u8, pos: f32, cdx: i64, cdy: i64) {
        debug(&format!("enter at {} {pos:.3}; inject={} bbox={}", wire::edge_name(entry_edge), self.inject.is_some(),
            self.inject.as_ref().is_some_and(|i| i.bbox.is_some())));
        let Some(i) = self.inject.as_mut() else { return };
        let (Some(b), true) = (i.bbox, i.abs_ready) else { i.pending_enter = Some((entry_edge, pos, cdx, cdy)); return };
        let (x, y) = b.point(entry_edge, pos, 0.0);
        let on_side: Vec<Edge> = i.outer.iter().filter(|e| e.side == entry_edge).copied().collect();
        let (x, y) = edges::nearest(&on_side, x, y, 1.0).unwrap_or_else(|| clamp_into(&i.regions, x, y));
        i.x = x; i.y = y;
        i.applied = (cdx, cdy);
        i.entered = true;
        i.entry_edge = entry_edge;
        i.released_for_silence = false;
        abs_move(i, x, y);
        let _ = self.status_tx.send(Event::Crossed("in", x, y));
    }

    fn inject_motion(&mut self, seq: u32, cdx: i64, cdy: i64) -> Option<u64> {
        let i = self.inject.as_mut()?;
        if !i.entered { return None; }
        if (seq.wrapping_sub(i.last_seq) as i32) <= 0 && i.last_seq != 0 { return None; }
        i.last_seq = seq;
        i.released_for_silence = false;
        let left = apply_motion(i, cdx, cdy);
        let t = now_us();
        if let Some((edge, pos, x, y)) = left {
            i.entered = false;
            let _ = self.status_tx.send(Event::Crossed("out", x, y));
            debug(&format!("left through {} at {pos:.3}", wire::edge_name(edge)));
            let rel = Rel::Leave { edge, pos };
            if let Some(link) = self.controlled.as_mut() {
                let m = link.rel.push(rel, now_us());
                let sock = &self.sock;
                // sent from the tick if this immediate send is lost
                let mut buf = Vec::new();
                wire::encode(&[m], &mut buf);
                let _ = send_raw(sock, link, &buf);
            }
        }
        Some(t)
    }

    fn inject_button(&mut self, code: u32, down: bool, cdx: i64, cdy: i64) {
        debug(&format!("inject button {code:#x} {down}"));
        let Some(i) = self.inject.as_mut() else { return };
        if !i.entered && down { return; }
        // the click lands where the pointer was when it was pressed
        if (cdx, cdy) != i.applied && i.entered { let _ = apply_motion(i, cdx, cdy); }
        let Some(dev) = i.abs.clone() else { return };
        let Some(btn) = dev.interface::<ei::Button>() else { return };
        btn.button(code, if down { ei::button::ButtonState::Press } else { ei::button::ButtonState::Released });
        if down { i.held_buttons.insert(code); } else { i.held_buttons.remove(&code); }
        dev.device().frame(i.conn.serial(), now_us());
        let _ = i.conn.flush();
    }

    fn inject_key(&mut self, code: u32, down: bool) {
        debug(&format!("inject key {code} {down}"));
        let Some(i) = self.inject.as_mut() else { return };
        let Some(dev) = i.kbd.clone() else { return };
        let Some(k) = dev.interface::<ei::Keyboard>() else { return };
        if down { i.held_keys.insert(code); } else if !i.held_keys.remove(&code) { return; }
        k.key(code, if down { ei::keyboard::KeyState::Press } else { ei::keyboard::KeyState::Released });
        dev.device().frame(i.conn.serial(), now_us());
        let _ = i.conn.flush();
    }

    fn inject_scroll(&mut self, cx: i64, cy: i64, d120x: i64, d120y: i64) {
        let Some(i) = self.inject.as_mut() else { return };
        let (ax, ay, adx, ady) = i.scroll_applied;
        i.scroll_applied = (cx, cy, d120x, d120y);
        if !i.entered { return; }
        let Some(dev) = i.abs.clone() else { return };
        let Some(s) = dev.interface::<ei::Scroll>() else { return };
        let (dx, dy) = ((cx - ax) as f64 / wire::FIXED, (cy - ay) as f64 / wire::FIXED);
        if dx != 0.0 || dy != 0.0 { s.scroll(dx as f32, dy as f32); }
        let (ddx, ddy) = (d120x - adx, d120y - ady);
        if ddx != 0 || ddy != 0 { s.scroll_discrete(ddx as i32, ddy as i32); }
        dev.device().frame(i.conn.serial(), now_us());
        let _ = i.conn.flush();
    }

    fn inject_scroll_stop(&mut self, x: bool, y: bool) {
        let Some(i) = self.inject.as_mut() else { return };
        let Some(dev) = i.abs.clone() else { return };
        let Some(s) = dev.interface::<ei::Scroll>() else { return };
        s.scroll_stop(x as u32, y as u32, 0);
        dev.device().frame(i.conn.serial(), now_us());
        let _ = i.conn.flush();
    }

    fn inject_release_all(&mut self) {
        let Some(i) = self.inject.as_mut() else { return };
        let keys: Vec<u32> = i.held_keys.iter().copied().collect();
        let buttons: Vec<u32> = i.held_buttons.iter().copied().collect();
        if let (Some(dev), false) = (i.kbd.clone(), keys.is_empty()) {
            if let Some(k) = dev.interface::<ei::Keyboard>() {
                for c in &keys { k.key(*c, ei::keyboard::KeyState::Released); }
                dev.device().frame(i.conn.serial(), now_us());
            }
        }
        if let (Some(dev), false) = (i.abs.clone(), buttons.is_empty()) {
            if let Some(b) = dev.interface::<ei::Button>() {
                for c in &buttons { b.button(*c, ei::button::ButtonState::Released); }
                dev.device().frame(i.conn.serial(), now_us());
            }
        }
        i.held_keys.clear();
        i.held_buttons.clear();
        let _ = i.conn.flush();
    }

    async fn end_inject(&mut self, st: &mut Streams) {
        self.inject_release_all();
        st.inj_events = None;
        st.inj_closed = None;
        if let Some(i) = self.inject.take() { let _ = i.session.stop().await; }
    }

    async fn drop_controlled(&mut self, st: &mut Streams) {
        self.end_inject(st).await;
        self.controlled = None;
        self.awake.release();
        self.publish();
    }

    // ---------------------------------------------------------------- latency
    fn on_motion_ack(&mut self, seq: u32, t_recv: u64, t_inj: u64) {
        let Some((t_event, t_sent)) = self.stats.sent.remove(&seq) else { return };
        let now = now_us();
        self.stats.ack_rtt.push(now.saturating_sub(t_sent));
        self.stats.target_us.push(t_inj.saturating_sub(t_recv));
        if let Some(link) = &self.controller {
            if let Some((off, _)) = link.offset {
                let recv_local = t_recv as i64 - off;
                self.stats.oneway_us.push((recv_local - t_sent as i64).max(0) as u64);
                self.stats.e2e_us.push((t_inj as i64 - off - t_event as i64).max(0) as u64);
            }
        }
        if self.stats.sent.len() > 4096 { let keep = seq.wrapping_sub(2048); self.stats.sent.retain(|s, _| s.wrapping_sub(keep) as i32 > 0); }
    }

    async fn bench_tick(&mut self) {
        let Some((start, dur, rate, last, n, _)) = self.bench.as_mut() else { return };
        let now = Instant::now();
        if now.duration_since(*start) >= *dur {
            let (_, _, _, _, _, reply) = self.bench.take().unwrap();
            let _ = reply.send(Ok(self.stats.report()));
            if let Some(link) = self.controller.as_mut() {
                let m = link.rel.push(Rel::Bye, now_us());
                send_on(&self.sock, link, &[m]).await;
            }
            self.controller = None;
            return;
        }
        if *n == 0 {
            // first: enter the target at its left edge, middle
            *n = 1;
            if let Some(link) = self.controller.as_mut() {
                let m = link.rel.push(Rel::Enter { edge: 1, pos: 0.5, clip_ms: wall_ms(), cdx: 0, cdy: 0 }, now_us());
                send_on(&self.sock, link, &[m]).await;
            }
            *last = now;
            return;
        }
        let period = Duration::from_micros(1_000_000 / *rate as u64);
        let mut msgs = Vec::new();
        while now.duration_since(*last) >= period {
            *last += period;
            *n += 1;
            // a small circle 40 px from the entry point: the cursor stays put on the target
            let a = *n as f64 * 0.05;
            let (cx, cy) = ((40.0 + 30.0 * a.cos()) * wire::FIXED, (30.0 * a.sin()) * wire::FIXED);
            let t = now_us();
            self.stats.sent.insert(*n, (t, t));
            msgs = vec![Msg::Motion { seq: *n, cdx: cx as i64, cdy: cy as i64, t_us: t }];
        }
        if !msgs.is_empty() { if let Some(link) = self.controller.as_mut() { send_on(&self.sock, link, &msgs).await; } }
    }
}

fn queue_rel(c: &mut Capture, link: &mut Option<Link>, rel: Rel) {
    if c.active.is_none() { return; }
    if let Some(l) = link.as_mut() { let m = l.rel.push(rel, now_us()); c.out.push(m); }
}

fn new_link(peer: Peer, addr: SocketAddr, local_sid: u32, remote_sid: u32, ts: StatelessTransportState, role: Role) -> Link {
    let now = Instant::now();
    Link { peer, addr, local_sid, remote_sid, ts, tx_nonce: 0, replay: wire::Replay::default(), rel: wire::Reliable::default(),
           last_heard: now, last_ping: now - Duration::from_secs(10), ping_id: 0, srtt_us: 0.0, offset: None, role }
}

fn send_raw(sock: &UdpSocket, link: &mut Link, plain: &[u8]) -> std::io::Result<usize> {
    let mut pkt = Vec::with_capacity(plain.len() + 32);
    pkt.push(wire::DATA);
    pkt.extend_from_slice(&link.remote_sid.to_le_bytes());
    pkt.extend_from_slice(&link.tx_nonce.to_le_bytes());
    let mut ct = vec![0u8; plain.len() + 16];
    let n = link.ts.write_message(link.tx_nonce, plain, &mut ct).map_err(|e| std::io::Error::other(e.to_string()))?;
    link.tx_nonce += 1;
    pkt.extend_from_slice(&ct[..n]);
    sock.try_send_to(&pkt, link.addr)
}

async fn send_on(sock: &UdpSocket, link: &mut Link, msgs: &[Msg]) {
    let mut plain = Vec::with_capacity(64);
    wire::encode(msgs, &mut plain);
    if plain.len() > wire::MAX_DATAGRAM - 32 {
        // split: never happens for input, but keep each datagram under one MTU
        for m in msgs { let mut p = Vec::new(); wire::encode(std::slice::from_ref(m), &mut p); let _ = send_raw(sock, link, &p); }
        return;
    }
    if send_raw(sock, link, &plain).is_err() {
        let _ = sock.writable().await;
        let _ = send_raw(sock, link, &plain);
    }
}

fn abs_move(i: &mut Inject, x: f64, y: f64) {
    let Some(dev) = i.abs.clone() else { return };
    let Some(p) = dev.interface::<ei::PointerAbsolute>() else { return };
    p.motion_absolute(x as f32, y as f32);
    dev.device().frame(i.conn.serial(), now_us());
    let _ = i.conn.flush();
}

/// Apply cumulative motion; returns (edge, pos) if the pointer left through the entry edge.
/// Some((edge, pos, x, y)) when the pointer leaves through the entry edge at (x, y).
fn apply_motion(i: &mut Inject, cdx: i64, cdy: i64) -> Option<(u8, f32, f64, f64)> {
    let dx = (cdx - i.applied.0) as f64 / wire::FIXED;
    let dy = (cdy - i.applied.1) as f64 / wire::FIXED;
    i.applied = (cdx, cdy);
    let b = i.bbox?;
    let (nx, ny) = (i.x + dx, i.y + dy);
    let on_side: Vec<Edge> = i.outer.iter().filter(|e| e.side == i.entry_edge).copied().collect();
    let out = edges::leaves(&on_side, i.x, i.y, nx, ny);
    let (cx, cy) = clamp_into(&i.regions, nx, ny);
    if out {
        // the pointer stays where it was (a move onto the edge would press the Shell's barrier there)
        return Some((i.entry_edge, b.along(i.entry_edge, nx, ny), cx, cy));
    }
    i.x = cx; i.y = cy;
    abs_move(i, cx, cy);
    None
}

/// The nearest point inside any of the rectangles.
fn clamp_into(rects: &[(f64, f64, f64, f64)], x: f64, y: f64) -> (f64, f64) {
    let mut best = (x, y);
    let mut bd = f64::MAX;
    for &(rx, ry, rw, rh) in rects {
        let cx = x.clamp(rx, rx + rw - 1.0);
        let cy = y.clamp(ry, ry + rh - 1.0);
        let d = (cx - x).powi(2) + (cy - y).powi(2);
        if d < bd { bd = d; best = (cx, cy); }
    }
    best
}

fn rand_u32() -> u32 {
    let mut b = [0u8; 4];
    unsafe { libc::getrandom(b.as_mut_ptr() as *mut libc::c_void, 4, 0) };
    u32::from_le_bytes(b) | 1
}

fn es<E: std::fmt::Display>(e: E) -> String { e.to_string() }

pub fn log(s: &str) { eprintln!("luma-glide: {s}"); }
pub fn debug(s: &str) { if std::env::var_os("LUMA_GLIDE_DEBUG").is_some() { log(s); } }
