// SPDX-License-Identifier: Apache-2.0
//! The host's end of one connection: who is there, what it may, pictures out, input in.
//! Nothing is taken from the other side before `Grants::allowed` said yes, and it is asked again before the next
//! message, datagram or picture whenever its answer may have changed.
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::Arc;
use std::time::{Duration, Instant};

use luma_borrow_proto as wire;
use luma_borrow_proto::{Control, Datagram, Problem, SessionId, Text, Why};
use luma_hop_net::Conn;
use tokio::sync::{mpsc, watch};

use crate::auth;
use crate::grants::{boottime, Decision, For, Grants, Lock, Peer};
use crate::host::{FromHost, Pic, ToHost};
use crate::line::{self, Control as Lane, Line};
use crate::shell::{with_sessions, Drags, Shell};
use luma_borrow_pixels::{Encoder, Picture};

const HELLO: Duration = Duration::from_secs(10);
const PROVE: Duration = Duration::from_secs(120);
const TRIES: u32 = 3;
const TAKES_A_MINUTE: usize = 100;
/// `FrameShown` missing for this long: the session waits.
const SHOWN: Duration = Duration::from_secs(5);
/// A picture at rest becomes exact after this long.
const REST: Duration = Duration::from_millis(150);
/// Surfaces of one viewer: each has an encoder with a few pictures.
const MAX_SURFACES: usize = 256;

pub struct Shared {
    pub grants: Arc<Grants>,
    pub host: mpsc::Sender<ToHost>,
    pub me: watch::Receiver<(String, String)>,
    /// "Show on": another of the account's devices asks this one to borrow its window.
    pub invites: mpsc::Sender<Invite>,
    pub shell: Shell,
    pub lent: watch::Receiver<Vec<crate::host::Info>>,
}

pub struct Invite { pub device: String, pub window: u64, pub answer: tokio::sync::oneshot::Sender<Result<(), Problem>> }

/// LUMA_BORROW_TRACE, in a rig: what happens when, by the clock luma-borrow-view's trace uses.
macro_rules! trace { ($($a:tt)*) => { if tracing() { eprintln!("HOST t={} {}", boottime().as_micros(), format_args!($($a)*)); } } }
fn tracing() -> bool { static T: std::sync::OnceLock<bool> = std::sync::OnceLock::new(); *T.get_or_init(|| crate::dev("LUMA_BORROW_TRACE").is_some()) }

/// Why a connection ends; said to the other side in `Goodbye`.
type End = Problem;

pub async fn connection(conn: Conn, shared: Arc<Shared>) {
    let r = run(&conn, &shared).await;
    if let Err((lane, p)) = r {
        if let Some(mut lane) = lane {
            let _ = lane.say(&Control::Goodbye(wire::Goodbye { problem: p, detail: Text::default() })).await;
            let _ = lane.tx.finish();
            // Let it arrive.
            let _ = tokio::time::timeout(Duration::from_millis(500), lane.tx.stopped()).await;
        }
        log::info!("connection from {} ended: {p:?}", conn.peer);
    }
    conn.conn.close(0u32.into(), b"");
}

async fn run(conn: &Conn, shared: &Arc<Shared>) -> Result<(), (Option<Lane>, End)> {
    let Ok(Ok(mut lane)) = tokio::time::timeout(HELLO, Lane::accept(conn)).await else { return Err((None, Problem::Protocol)) };
    let device = shared.grants.device(&conn.peer.0, boottime()).unwrap_or_default();
    let (drags, mut dragged) = Drags::new(shared.shell.clone(), shared.grants.clone(), conn.conn.clone(), device);
    match greet(conn, shared, &mut lane, &drags, &mut dragged).await {
        Ok(Some(peer)) => {
            static N: AtomicU64 = AtomicU64::new(1);
            let id = N.fetch_add(1, Relaxed);
            let r = Serve::new(conn, shared, peer, id, drags).run(&mut lane, dragged).await;
            let _ = shared.host.send(ToHost::Gone { conn: id }).await;
            r.map_err(|p| (Some(lane), p))
        }
        Ok(None) => Ok(()),
        Err(p) => Err((Some(lane), p)),
    }
}

/// Hello, then the password if it is needed. None: it only came to invite.
async fn greet(conn: &Conn, shared: &Arc<Shared>, lane: &mut Lane, drags: &Drags, dragged: &mut mpsc::UnboundedReceiver<Control>) -> Result<Option<Peer>, End> {
    let g = &shared.grants;
    let me = shared.me.borrow().clone();
    let hello = line::hello(&me.0, &me.1);
    lane.say(&Control::Hello(hello.clone())).await?;
    let Control::Hello(theirs) = tokio::time::timeout(HELLO, lane.next(true)).await.map_err(|_| Problem::Protocol)?? else { return Err(Problem::Protocol) };
    let peer = Peer { key: conn.peer.0, lock: Lock::Unsaid };
    // The name it gives must be the member's whose key the handshake proved.
    if g.device(&peer.key, boottime()).as_deref() != Some(theirs.device.as_str()) { return Err(Problem::NotMine); }
    let version = wire::agree(&hello, &theirs).ok_or(Problem::Version)?;
    let mut tries = 0;
    let mut deadline = tokio::time::Instant::now() + PROVE;
    let mut asked = false;
    loop {
        match g.allowed(&peer, For::Connect, boottime()) {
            Decision::Allowed => { lane.say(&Control::Granted(wire::Granted { version })).await?; return Ok(Some(peer)); }
            Decision::No(Problem::NeedPassword) => {}
            Decision::No(p) => return Err(p),
        }
        if !std::mem::replace(&mut asked, true) { lane.fail(0, Problem::NeedPassword).await?; }
        let m = tokio::select! {
            m = tokio::time::timeout_at(deadline, lane.next(true)) => m.map_err(|_| Problem::NeedPassword)??,
            Some(m) = dragged.recv() => { deadline = tokio::time::Instant::now() + PROVE; lane.say(&m).await?; continue }
        };
        match m {
            Control::DragOut(d) => drags.out(d.request, peer),
            Control::Held(h) => drags.is_held(h.request, peer),
            Control::DragBack(d) => drags.back(d.window, d.moving),
            Control::Goodbye(_) => return Ok(None),
            Control::Invite(i) => { invited(shared, lane, theirs.device.as_str(), &i).await?; }
            Control::Prove(p) => {
                tries += 1;
                if tries > TRIES { return Err(Problem::LockedOut); }
                let proof = g.begin_proof(&peer, boottime())?;
                // Revoked or removed meanwhile: `finish_proof` knows.
                match auth::check(proof.device(), theirs.name.as_str(), p.password.reveal()).await {
                    auth::Answer::Right => g.finish_proof(proof, boottime())?,
                    auth::Answer::Wrong => lane.fail(0, Problem::WrongPassword).await?,
                    auth::Answer::LockedOut => { lane.fail(0, Problem::LockedOut).await?; return Err(Problem::LockedOut); }
                    auth::Answer::Broken => { lane.fail(0, Problem::HostFailed).await?; return Err(Problem::HostFailed); }
                }
            }
            _ => return Err(Problem::Protocol),
        }
    }
}

/// The answer says whether this device started to borrow; the window comes over a connection of its own.
async fn invited(shared: &Arc<Shared>, lane: &mut Lane, device: &str, i: &wire::Invite) -> Result<(), End> {
    let (answer, rx) = tokio::sync::oneshot::channel();
    shared.invites.try_send(Invite { device: device.to_owned(), window: i.window, answer }).map_err(|_| Problem::TooMany)?;
    match rx.await.unwrap_or(Err(Problem::HostFailed)) {
        Ok(()) => lane.say(&Control::Shown(wire::Shown { request: i.request, ..Default::default() })).await,
        Err(p) => lane.fail(i.request, p).await,
    }
}

/// The highest number any connection used: a viewer that comes back takes a lower one for an old picture.
static FRAMES: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

/// One surface: its encoder keeps the pictures the next one may build on.
struct Drawn { encoder: std::sync::Mutex<Encoder>, frame: u32, size: (u32, u32), since: Instant }

#[derive(Default)]
struct Out {
    /// Of states and pictures alike, going up.
    frame: u32,
    surfaces: HashMap<u32, Drawn>,
    /// By window: states the viewer hasn't shown, with their surfaces' frames.
    states: HashMap<u32, VecDeque<(u32, Instant, Vec<(u32, u32)>)>>,
    last: HashMap<u32, wire::WindowState>,
    window_of: HashMap<u32, SessionId>,
    pace: HashMap<SessionId, Pace>,
}

impl Out {
    /// From the moment the host has a session, before any window opened: a first picture that failed in Mutter comes
    /// again only when it is asked for.
    fn paced(&mut self, session: SessionId, now: Instant) { self.pace.entry(session).or_insert(Pace { last: now, active: now, mhz: 60_000 }); }

    /// The sessions whose next frame is due. Only states the viewer hasn't shown hold one back: a frame that brought
    /// nothing, or never came, doesn't.
    fn due(&mut self, now: Instant, rtt: Duration) -> Vec<SessionId> {
        let mut due = Vec::new();
        for (id, p) in self.pace.iter_mut() {
            let hz = p.mhz as f64 / 1000.0;
            let out: usize = self.states.iter().filter(|(w, _)| self.window_of.get(w) == Some(id)).map(|(_, s)| s.len()).max().unwrap_or(0);
            if out >= ((1.0 + rtt.as_secs_f64() * hz) as usize).clamp(1, 8) { continue; }
            // Awake while something moves; an app at rest is asked ten times a second.
            let gap = if now - p.active < Duration::from_secs(1) { Duration::from_secs_f64(0.9 / hz) } else { Duration::from_millis(100) };
            if now - p.last >= gap { p.last = now; due.push(*id); }
        }
        due
    }
}

struct Pace { last: Instant, active: Instant, mhz: u32 }

struct Serve<'a> {
    conn: &'a Conn,
    shared: &'a Arc<Shared>,
    peer: Peer,
    id: u64,
    device: String,
    keymap: wire::Keymap,
    to_me: mpsc::UnboundedSender<FromHost>,
    from_host: Option<mpsc::UnboundedReceiver<FromHost>>,
    out: Out,
    takes: VecDeque<Instant>,
    input: line::InputRx,
    waiting: bool,
    unacked: Arc<AtomicU64>,
    drags: Drags,
    /// The Take of a window this connection holds.
    drag_take: Option<(u32, u64)>,
}

impl<'a> Serve<'a> {
    fn new(conn: &'a Conn, shared: &'a Arc<Shared>, peer: Peer, id: u64, drags: Drags) -> Self {
        let (to_me, from_host) = mpsc::unbounded_channel();
        let device = shared.grants.device(&peer.key, boottime()).unwrap_or_default();
        Serve { conn, shared, peer, id, device, keymap: Default::default(), to_me, from_host: Some(from_host), out: Out { frame: FRAMES.load(Relaxed), ..Default::default() }, takes: VecDeque::new(),
                input: Default::default(), waiting: false, unacked: Default::default(), drags, drag_take: None }
    }

    async fn host(&self, m: ToHost) { let _ = self.shared.host.send(m).await; }

    async fn run(mut self, lane: &mut Lane, mut dragged: mpsc::UnboundedReceiver<Control>) -> Result<(), End> {
        let mut changed = self.shared.grants.changed();
        let mut from_host = self.from_host.take().unwrap();
        let mut line = Line::new(self.conn);
        let mut tick = tokio::time::interval(Duration::from_millis(4));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            tokio::select! {
                biased;
                _ = changed.changed() => self.ask().await?,
                m = lane.next(true) => { let m = m?; if changed.has_changed().unwrap_or(true) { self.ask().await?; } if self.control(lane, m).await? { return Ok(()); } }
                d = self.conn.read_datagram() => {
                    let d = d.map_err(|_| Problem::HostFailed)?;
                    if changed.has_changed().unwrap_or(true) { self.ask().await?; }
                    if let Ok(Datagram::Input(p)) = Datagram::parse(&d) { self.input(p).await; }
                }
                m = from_host.recv() => self.from_host(lane, m.unwrap()).await?,
                Some(m) = dragged.recv() => lane.say(&m).await?,
                _ = tick.tick() => {
                    if line.lost() != self.waiting && self.may_show() { self.wait(line.lost().then_some(Why::Line)).await; }
                    self.pace().await;
                    self.rest(lane).await?;
                }
            }
        }
    }

    fn next(&mut self) { self.out.frame += 1; FRAMES.fetch_max(self.out.frame, Relaxed); }

    fn may_show(&self) -> bool { self.shared.grants.allowed(&self.peer, For::Show, boottime()) == Decision::Allowed }

    /// Still allowed? A viewer that locked keeps its connection and sees nothing.
    async fn ask(&mut self) -> Result<(), End> {
        match self.shared.grants.allowed(&self.peer, For::Show, boottime()) {
            Decision::Allowed => Ok(()),
            Decision::No(Problem::ViewerLocked) => { self.wait(Some(Why::Locked)).await; Ok(()) }
            Decision::No(p) => Err(p),
        }
    }

    /// None: it goes on.
    async fn wait(&mut self, why: Option<Why>) {
        if std::mem::replace(&mut self.waiting, why.is_some()) == why.is_some() { return; }
        if why.is_some() { self.forget(); }
        self.host(ToHost::Wait { conn: self.id, why }).await;
    }

    fn forget(&mut self) {
        self.out.surfaces.clear();
        self.out.states.clear();
        self.out.last.clear();
    }

    /// True: it said goodbye.
    async fn control(&mut self, lane: &mut Lane, m: Control) -> Result<bool, End> {
        match m {
            Control::Goodbye(_) => return Ok(true),
            Control::Environment(e) => {
                self.peer.lock = match e.lock { wire::ScreenLock::None => Lock::None, wire::ScreenLock::Locked => Lock::Locked, wire::ScreenLock::Unlocked => Lock::Unlocked };
                if self.keymap != e.keymap {
                    self.keymap = e.keymap.clone();
                    self.host(ToHost::Keymap { conn: self.id, keymap: e.keymap }).await;
                }
                self.ask().await?;
                if self.may_show() { self.wait(None).await; }
            }
            Control::Invite(i) => { let d = self.device.clone(); invited(self.shared, lane, &d, &i).await?; }
            Control::Hello(_) | Control::Prove(_) => return Err(Problem::Protocol),
            Control::Skipped(_) => {}
            Control::DragOut(d) => self.drags.out(d.request, self.peer),
            Control::Held(h) => self.drags.is_held(h.request, self.peer),
            Control::DragBack(d) => self.drags.back(d.window, d.moving),
            // From here on it is about what runs on this computer.
            Control::GiveBack(_) | Control::PutAway(_) | Control::WindowClose(_) if self.waiting => self.host(ToHost::Do { conn: self.id, what: m }).await,
            m => match self.shared.grants.allowed(&self.peer, For::Show, boottime()) {
                Decision::Allowed => self.show(lane, m).await?,
                Decision::No(p) => match m { Control::Take(wire::Take { request, .. }) | Control::ListWindows(wire::ListWindows { request }) => lane.fail(request, p).await?, _ => {} },
            },
        }
        Ok(false)
    }

    async fn show(&mut self, lane: &mut Lane, m: Control) -> Result<(), End> {
        match m {
            Control::Take(take) => {
                let now = Instant::now();
                while self.takes.front().is_some_and(|t| now - *t > Duration::from_secs(60)) { self.takes.pop_front(); }
                if self.takes.len() >= TAKES_A_MINUTE { return lane.fail(take.request, Problem::TooMany).await; }
                self.takes.push_back(now);
                self.drag_take = Some((take.request, take.window));
                self.host(ToHost::Take { conn: self.id, device: self.device.clone(), take, keymap: self.keymap.clone(), out: self.to_me.clone() }).await;
            }
            Control::ListWindows(l) => {
                let v = with_sessions(self.shared.shell.windows().await, &self.shared.lent.borrow().clone());
                lane.say(&Control::Windows(wire::Windows { request: l.request, windows: wire::List::new(v).unwrap() })).await?;
            }
            Control::FrameShown(f) => self.shown(f.window, f.frame),
            Control::Refresh(_) => { self.wait(Some(Why::Line)).await; self.wait(None).await; }
            Control::WindowConfigure(c) => {
                if let Some(p) = self.out.window_of.get(&c.window).and_then(|s| self.out.pace.get_mut(s)) { p.mhz = c.refresh_mhz; }
                self.host(ToHost::Do { conn: self.id, what: Control::WindowConfigure(c) }).await;
            }
            m => self.host(ToHost::Do { conn: self.id, what: m }).await,
        }
        Ok(())
    }

    async fn input(&mut self, p: wire::InputPacket) {
        let may = !self.waiting && self.may_show();
        let (todo, ack) = self.input.take(p);
        let _ = self.conn.send_datagram(Datagram::InputAck(wire::InputAck { sequence: ack }).encode());
        if !may { return; }
        if !todo.is_empty() { trace!("input {ack} rtt {}", self.conn.conn.rtt().as_micros()); }
        let now = Instant::now();
        self.out.pace.values_mut().for_each(|p| p.active = now);
        for t in todo {
            self.host(match t { line::Todo::Event(what) => ToHost::Input { conn: self.id, what }, line::Todo::Motion(at) => ToHost::Motion { conn: self.id, at } }).await;
        }
    }

    fn shown(&mut self, window: u32, frame: u32) {
        let Some(states) = self.out.states.get_mut(&window) else { return };
        let Some(at) = states.iter().position(|s| s.0 == frame) else { return };
        trace!("shown {frame} of {}", states.len());
        let (_, _, surfaces) = states.drain(..=at).last().unwrap();
        for (s, f) in surfaces { if let Some(d) = self.out.surfaces.get_mut(&s) { d.encoder.get_mut().unwrap().shown(f); } }
    }

    async fn from_host(&mut self, lane: &mut Lane, m: FromHost) -> Result<(), End> {
        match m {
            FromHost::Say(Control::WindowOpen(w)) => {
                self.out.window_of.insert(w.window, w.session);
                lane.say(&Control::WindowOpen(w)).await
            }
            FromHost::Say(m) => {
                match &m { Control::SessionState(s) if s.state != wire::State::Waiting => { self.out.pace.remove(&s.session); } Control::Shown(s) => { self.out.paced(s.session, Instant::now()); if let Some((_, w)) = self.drag_take.take_if(|t| t.0 == s.request) { self.drags.taken(w); } } _ => {} }
                lane.say(&m).await
            }
            FromHost::SurfaceGone(s) => { self.out.surfaces.remove(&s); Ok(()) }
            FromHost::WindowGone(w) => { self.out.window_of.remove(&w); self.out.states.remove(&w); self.out.last.remove(&w); Ok(()) }
            FromHost::Frame { session, state, new } => {
                if self.waiting || !self.may_show() { return Ok(()); }
                self.next();
                for (surface, pic) in new { self.picture(surface, Some(&pic)).await?; }
                if let Some(p) = self.out.pace.get_mut(&session) { p.active = Instant::now(); }
                self.state(lane, state).await
            }
        }
    }

    /// Names the frame each surface has, and sends it.
    async fn state(&mut self, lane: &mut Lane, mut state: wire::WindowState) -> Result<(), End> {
        state.frame = self.out.frame;
        let named: Vec<wire::Surface> = state.surfaces.as_slice().iter().filter_map(|s| Some(wire::Surface { frame: self.out.surfaces.get(&s.surface)?.frame, ..s.clone() })).collect();
        let frames = named.iter().map(|s| (s.surface, s.frame)).collect();
        state.surfaces = wire::List::new(named).unwrap();
        self.out.states.entry(state.window).or_default().push_back((state.frame, Instant::now(), frames));
        self.out.last.insert(state.window, state.clone());
        lane.say(&Control::WindowState(state)).await
    }

    /// Photos may lose something in a frame that is larger than the line takes in four refreshes.
    fn budget(&self) -> usize {
        let p = self.conn.conn.stats().path;
        let hz = self.out.pace.values().map(|p| p.mhz as f64 / 1000.0).fold(1.0, f64::max);
        ((4.0 * p.cwnd as f64 / (p.rtt.as_secs_f64().max(0.0005) * hz)) as usize).clamp(24 * 1024, wire::MAX_PIXELS as usize)
    }

    /// `pic` None: the same one again, exact.
    async fn picture(&mut self, surface: u32, pic: Option<&Pic>) -> Result<(), End> {
        let (budget, frame, input) = (self.budget(), self.out.frame, self.input.last());
        if !self.out.surfaces.contains_key(&surface) {
            if self.out.surfaces.len() >= MAX_SURFACES { return Err(Problem::TooMany); }
            self.out.surfaces.insert(surface, Drawn { encoder: Encoder::new(0, 0).map_err(|_| Problem::HostFailed)?.into(), frame: 0, size: (0, 0), since: Instant::now() });
        }
        let d = self.out.surfaces.get_mut(&surface).unwrap();
        d.since = Instant::now();
        let encoder = d.encoder.get_mut().unwrap();
        let coded = tokio::task::block_in_place(|| match pic {
            Some(p) => encoder.encode(frame, &Picture { pixels: &p.data, width: p.width, height: p.height, stride: p.width * 4, opaque: p.opaque, damage: p.damage.as_deref() }, budget),
            None => encoder.refine(frame, budget),
        }).map_err(|e| { log::error!("{e}"); Problem::HostFailed })?;
        if coded.data.is_empty() { return Ok(()); }
        let (width, height) = pic.map_or(d.size, |p| (p.width as u32, p.height as u32));
        let head = wire::PixelStream { surface, frame, base: coded.base, input, width, height, codec: wire::PixelCodec::Blocks, length: coded.data.len() as u32 };
        let mut data = vec![wire::STREAM_PIXELS];
        wire::Wire::put(&head, &mut data);
        data.extend_from_slice(coded.data);
        (d.frame, d.size) = (frame, (width, height));
        trace!("picture {frame} input {input} bytes {} unacked {} cwnd {}", data.len(), self.unacked.load(Relaxed), self.conn.conn.stats().path.cwnd);
        let mut s = self.conn.open_uni(line::PIXELS).await.map_err(|_| Problem::HostFailed)?;
        let (unacked, n) = (self.unacked.clone(), data.len() as u64);
        unacked.fetch_add(n, Relaxed);
        tokio::spawn(async move {
            if s.write_all(&data).await.is_ok() && s.finish().is_ok() { let _ = s.stopped().await; }
            unacked.fetch_sub(n, Relaxed);
        });
        Ok(())
    }

    /// What was sent lossy becomes exact once it rests.
    async fn rest(&mut self, lane: &mut Lane) -> Result<(), End> {
        if self.waiting || self.unacked.load(Relaxed) > 0 { return Ok(()); }
        let Some(s) = self.out.surfaces.iter().find(|(_, d)| d.since.elapsed() > REST && d.encoder.lock().unwrap().inexact()).map(|(s, _)| *s) else { return Ok(()) };
        let Some(state) = self.out.last.values().find(|w| w.surfaces.as_slice().iter().any(|f| f.surface == s)).cloned() else { return Ok(()) };
        self.next();
        self.picture(s, None).await?;
        self.state(lane, state).await
    }

    /// Ask Mutter for the next frame of each session, when the viewer keeps up and the line has room.
    async fn pace(&mut self) {
        if self.waiting { return; }
        let now = Instant::now();
        if self.out.states.values().flatten().any(|s| now - s.1 > SHOWN) { log::info!("no FrameShown for 5 s"); self.wait(Some(Why::Line)).await; return; }
        let stats = self.conn.conn.stats().path;
        if self.unacked.load(Relaxed) > (stats.cwnd / 2).max(32 * 1024) { return; }
        let due = self.out.due(now, stats.rtt);
        for session in due { trace!("frame_done"); self.host(ToHost::FrameDone { conn: self.id, session }).await; }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A picture that failed in Mutter is owed and comes with a later frame_done: silence here would freeze the window.
    #[test]
    fn a_picture_that_never_came_is_asked_for_again() {
        let (mut out, start, rtt) = (Out::default(), Instant::now(), Duration::from_millis(20));
        let id = [7; 16];
        out.paced(id, start);
        // The first one failed: no window, no state. Asked at the refresh for a second, then ten times a second.
        let asked = (1..=3000).filter(|ms| !out.due(start + Duration::from_millis(*ms), rtt).is_empty()).count();
        assert!((60..90).contains(&asked), "{asked} times in 3 s");
        // A later one failed: nothing is out, so nothing holds the next one back.
        out.window_of.insert(1, id);
        out.states.insert(1, VecDeque::new());
        assert_eq!(out.due(start + Duration::from_millis(3200), rtt), vec![id]);
        // States the viewer hasn't shown do.
        out.states.get_mut(&1).unwrap().extend((0..2).map(|f| (f, start, vec![])));
        assert!(out.due(start + Duration::from_millis(3400), rtt).is_empty());
    }
}
