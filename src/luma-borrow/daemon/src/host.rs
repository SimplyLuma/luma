// SPDX-License-Identifier: Apache-2.0
//! This computer's windows on their way out: the client of Mutter's luma_borrow_host_v1, and the sessions.
//! One task owns all of it. A viewer's connection (serve.rs) talks to it by messages, and every window, surface
//! and session a message names is looked up for that connection: what isn't shown there doesn't exist.
//! The end of this process, for any reason, brings every window back (Mutter sees the connection end).
use std::collections::{BTreeMap, HashMap, HashSet};
use std::os::fd::{AsFd, OwnedFd};
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};

use luma_borrow_proto as wire;
use luma_borrow_proto::{Control, InputEvent, Problem, SessionId, Text};
use tokio::io::unix::AsyncFd;
use tokio::sync::{mpsc, watch};
use wayland_client::protocol::wl_registry;
use wayland_client::{event_created_child, Connection, Dispatch, EventQueue, Proxy, QueueHandle, WEnum};

use luma_borrow_pixels::Rect;

/// One picture of a surface, BGRA premultiplied, rows without padding.
pub struct Pic {
    pub width: i32,
    pub height: i32,
    pub opaque: bool,
    pub data: Vec<u8>,
    /// Since the picture before it. None: everything.
    pub damage: Option<Vec<Rect>>,
}

mod generated {
    #![allow(non_upper_case_globals, non_camel_case_types, unused, clippy::all)]
    use wayland_client;
    pub mod __interfaces { wayland_scanner::generate_interfaces!("../protocols/luma-borrow-host-v1.xml"); }
    use self::__interfaces::*;
    wayland_scanner::generate_client_code!("../protocols/luma-borrow-host-v1.xml");
}
use generated::{luma_borrow_manager_v1 as wl_manager, luma_borrow_output_v1 as wl_output, luma_borrow_seat_v1 as wl_seat,
                luma_borrow_surface_v1 as wl_surface, luma_borrow_window_v1 as wl_window};

const MAX_SESSIONS: usize = 64;
const MAX_WINDOWS: usize = 256;
const MAX_SURFACES: usize = 256;
const ANYWHERE: i32 = 8192;

pub type ConnId = u64;

pub enum ToHost {
    Take { conn: ConnId, device: String, take: wire::Take, keymap: wire::Keymap, out: mpsc::UnboundedSender<FromHost> },
    /// From a connection: a window or session message.
    Do { conn: ConnId, what: Control },
    Input { conn: ConnId, what: InputEvent },
    Motion { conn: ConnId, at: wire::Motion },
    Keymap { conn: ConnId, keymap: wire::Keymap },
    /// The next frame may be drawn.
    FrameDone { conn: ConnId, session: SessionId },
    /// The line is silent, or the viewer locked: keep the windows, ask for nothing. None: everything again.
    Wait { conn: ConnId, why: Option<wire::Why> },
    /// The connection ended: its sessions wait.
    Gone { conn: ConnId },
    /// From this computer: Bring back. None: everything.
    Return { session: Option<SessionId> },
    /// The Shell of this computer asks something for the application of this window (MetaWindow id), or no longer.
    Asking { window: u64, asking: bool },
    /// This computer goes to sleep; the viewers hear it before the line ends. None: it is awake again.
    Sleep(Option<tokio::sync::oneshot::Sender<()>>),
}

pub enum FromHost {
    Say(Control),
    /// A state and the pictures that are new in it, by surface. The connection numbers both.
    Frame { session: SessionId, state: wire::WindowState, new: Vec<(u32, Pic)> },
    SurfaceGone(u32),
    WindowGone(u32),
}

#[derive(Clone, PartialEq, Debug)]
pub struct Info {
    pub id: SessionId,
    pub device: String,
    pub app_id: String,
    pub title: String,
    pub state: wire::State,
    /// MetaWindow ids of the toplevels.
    pub windows: Vec<u64>,
    pub why: wire::Why,
}

struct Session {
    output: wl_output::LumaBorrowOutputV1,
    seat: wl_seat::LumaBorrowSeatV1,
    n: u32,
    device: String,
    conn: Option<ConnId>,
    waiting: bool,
    why: wire::Why,
    /// The Take this session was made by, until Mutter answered.
    asked: Option<u32>,
    first: u64,
    app_id: String,
    title: String,
    /// The window the viewer's keys go to; kept while the session waits.
    focus: u32,
    keys: HashSet<u32>,
    buttons: HashSet<u32>,
    /// Closed while nobody was told: said first when the viewer is back.
    gone: Vec<u32>,
    /// The text field that wants an input method.
    text: wire::TextInput,
}

struct Window {
    proxy: wl_window::LumaBorrowWindowV1,
    session: SessionId,
    native: u64,
    kind: wire::Kind,
    parent: u32,
    app_id: String,
    title: String,
    limits: Option<[u32; 4]>,
    /// WindowOpen was sent to the viewer that has it now.
    open: bool,
    /// It was sent to a viewer once.
    known: bool,
    /// The viewer's screen stays on.
    awake: bool,
    /// This computer asks something in front of it: Mutter says so of a window, the Shell of its own dialogs.
    asks: (bool, bool),
    surfaces: HashSet<u32>,
}

#[derive(Default, Debug, PartialEq, Clone, Copy)]
struct Hands { pointer: Option<SessionId>, keys: Option<SessionId> }

impl Hands {
    /// The session that is told the pointer or the focus left it. `to`: where they are now.
    fn point(&mut self, to: Option<SessionId>) -> Option<SessionId> { std::mem::replace(&mut self.pointer, to).filter(|old| Some(*old) != to) }
    fn focus(&mut self, to: Option<SessionId>) -> Option<SessionId> { std::mem::replace(&mut self.keys, to).filter(|old| Some(*old) != to) }
}

#[derive(Default)]
struct Place { x: i32, y: i32, order: u32, width: u32, height: u32 }

struct Map { at: *const u8, len: usize, width: usize, height: usize, stride: usize, opaque: bool }
// SAFETY: a private read-only mapping, used by the task that owns it.
unsafe impl Send for Map {}
impl Drop for Map {
    fn drop(&mut self) { unsafe { libc::munmap(self.at as *mut _, self.len); } }
}

struct Surface {
    proxy: wl_surface::LumaBorrowSurfaceV1,
    window: u32,
    place: Place,
    maps: HashMap<u32, Map>,
    /// A picture came since the last `done`.
    new: Option<Pic>,
    damage: Vec<Rect>,
    shown: bool,
}

/// Numbers of windows, surfaces and outputs: never used twice.
fn number() -> u32 {
    static N: AtomicU32 = AtomicU32::new(1);
    N.fetch_add(1, Relaxed)
}

pub struct Host {
    qh: QueueHandle<Host>,
    manager: Option<wl_manager::LumaBorrowManagerV1>,
    sessions: BTreeMap<SessionId, Session>,
    windows: HashMap<u32, Window>,
    surfaces: HashMap<u32, Surface>,
    conns: HashMap<ConnId, mpsc::UnboundedSender<FromHost>>,
    /// Every session has its own seat in Mutter, the viewer has one pair of hands: the session its pointer is in, and
    /// the one its keys go to.
    hands: HashMap<ConnId, Hands>,
    /// Where the pointer was last, by connection.
    at: HashMap<ConnId, (u32, f64, f64)>,
    table: watch::Sender<Vec<Info>>,
}

/// Mutter's side of things as `main` got it: before the group was dropped.
pub struct Mutter { conn: Connection, queue: EventQueue<Host>, host: Host }

impl Mutter {
    /// On the connection `stream`. None: this compositor doesn't offer it (to us).
    pub fn new(stream: std::os::unix::net::UnixStream, table: watch::Sender<Vec<Info>>) -> Result<Option<Mutter>, String> {
        let conn = Connection::from_socket(stream).map_err(|e| e.to_string())?;
        let mut queue = conn.new_event_queue();
        let qh = queue.handle();
        conn.display().get_registry(&qh, ());
        let mut host = Host { qh, manager: None, sessions: BTreeMap::new(), windows: HashMap::new(), surfaces: HashMap::new(), conns: HashMap::new(), hands: HashMap::new(), at: HashMap::new(), table };
        queue.roundtrip(&mut host).map_err(|e| e.to_string())?;
        Ok(host.manager.is_some().then_some(Mutter { conn, queue, host }))
    }

    /// Until Mutter goes away.
    pub async fn run(self, mut rx: mpsc::Receiver<ToHost>) -> String {
        let Mutter { conn, mut queue, mut host } = self;
        // SAFETY: the AsyncFd owns its copy of the descriptor; it stays the same open file.
        let fd = match conn.as_fd().try_clone_to_owned().and_then(|f| unsafe { AsyncFd::register(f) }.map_err(Into::into)) { Ok(fd) => fd, Err(e) => return e.to_string() };
        loop {
            if let Err(e) = queue.dispatch_pending(&mut host) { return e.to_string(); }
            if let Err(e) = queue.flush() { return e.to_string(); }
            let Some(guard) = queue.prepare_read() else { continue };
            tokio::select! {
                biased;
                r = fd.readable() => {
                    let Ok(mut r) = r else { return "no event loop".into() };
                    match guard.read() {
                        Ok(_) => {}
                        Err(wayland_client::backend::WaylandError::Io(e)) if e.kind() == std::io::ErrorKind::WouldBlock => {}
                        Err(e) => return e.to_string(),
                    }
                    r.clear_ready();
                }
                m = rx.recv() => { drop(guard); match m { Some(m) => host.handle(m), None => return "stopped".into() } }
            }
        }
    }
}

fn fixed(v: i32) -> f64 { v as f64 / 256.0 }

/// Mutter went away: nothing is out any more.
impl Drop for Host { fn drop(&mut self) { self.table.send_replace(vec![]); } }

impl Host {
    fn say(&self, conn: Option<ConnId>, m: FromHost) {
        if let Some(out) = conn.and_then(|c| self.conns.get(&c)) { let _ = out.send(m); }
    }

    fn publish(&self) {
        let v: Vec<Info> = self.sessions.iter().filter(|(_, s)| s.asked.is_none()).map(|(id, s)| Info {
            id: *id, device: s.device.clone(), app_id: s.app_id.clone(), title: s.title.clone(),
            state: if s.conn.is_some() && !s.waiting { wire::State::Shown } else { wire::State::Waiting },
            windows: self.windows.values().filter(|w| w.session == *id && w.kind == wire::Kind::Toplevel).map(|w| w.native).collect(), why: s.why,
        }).collect();
        self.table.send_if_modified(|t| *t != v && { *t = v; true });
    }

    fn mine(&self, conn: ConnId, window: u32) -> Option<&Window> {
        self.windows.get(&window).filter(|w| self.sessions.get(&w.session).is_some_and(|s| s.conn == Some(conn)))
    }

    fn handle(&mut self, m: ToHost) {
        match m {
            ToHost::Take { conn, device, take, keymap, out } => {
                self.conns.insert(conn, out);
                if let Err(p) = self.take(conn, device, &take, &keymap) {
                    self.say(Some(conn), FromHost::Say(Control::Failed(wire::Failed { request: take.request, problem: p, detail: Text::default() })));
                }
            }
            ToHost::Do { conn, what } => self.control(conn, what),
            ToHost::Motion { conn, at } => {
                let Some(id) = self.mine(conn, at.window).map(|w| w.session) else { return };
                self.point(conn, Some(id));
                if let Some((w, s)) = self.mine(conn, at.window).map(|w| (w, &self.sessions[&w.session])) { s.seat.pointer_motion(Some(&w.proxy), fixed(at.x), fixed(at.y)); }
                self.at.insert(conn, (at.window, fixed(at.x), fixed(at.y)));
            }
            ToHost::Input { conn, what } => self.input(conn, what),
            ToHost::Keymap { conn, keymap } => for s in self.sessions.values().filter(|s| s.conn == Some(conn)) { set_keymap(&s.seat, &keymap); },
            ToHost::FrameDone { conn, session } => {
                if let Some(s) = self.sessions.get(&session).filter(|s| s.conn == Some(conn) && !s.waiting) { s.output.frame_done(); }
            }
            ToHost::Wait { conn, why } => {
                let ids: Vec<_> = self.sessions.iter().filter(|(_, s)| s.conn == Some(conn) && !(s.waiting && why.is_some())).map(|(id, s)| (*id, s.waiting)).collect();
                for (id, waits) in ids {
                    let Some(why) = why else {
                        // Awake already, because this computer woke up before the line was back: what it drew until now
                        // went nowhere, and it has to draw everything again.
                        if !waits { self.pause(&id, wire::Why::Line); }
                        self.wake(&id);
                        continue;
                    };
                    self.pause(&id, why);
                }
            }
            ToHost::Sleep(None) => for id in self.sessions.iter().filter(|(_, s)| s.conn.is_some() && s.why == wire::Why::Asleep).map(|(id, _)| *id).collect::<Vec<_>>() { self.wake(&id); },
            ToHost::Sleep(Some(told)) => {
                let ids: Vec<_> = self.sessions.iter().filter(|(_, s)| s.conn.is_some()).map(|(id, _)| *id).collect();
                for id in ids {
                    self.pause(&id, wire::Why::Asleep);
                    self.say(self.sessions[&id].conn, FromHost::Say(waiting(id, wire::Why::Asleep)));
                }
                let _ = told.send(());
            }
            ToHost::Gone { conn } => {
                self.conns.remove(&conn);
                self.hands.remove(&conn);
                self.at.remove(&conn);
                let ids: Vec<_> = self.sessions.iter().filter(|(_, s)| s.conn == Some(conn)).map(|(id, _)| *id).collect();
                for id in ids {
                    let why = if self.sessions[&id].waiting { self.sessions[&id].why } else { wire::Why::Line };
                    self.pause(&id, why);
                    self.sessions.get_mut(&id).unwrap().conn = None;
                }
            }
            ToHost::Asking { window, asking } => for n in self.windows.iter().filter(|(_, w)| w.native == window).map(|(n, _)| *n).collect::<Vec<_>>() { self.asks(n, |a| a.1 = asking); },
            ToHost::Return { session: Some(id) } => self.end(&id, true),
            ToHost::Return { session: None } => for id in self.sessions.keys().copied().collect::<Vec<_>>() { self.end(&id, true); },
        }
        self.publish();
    }

    fn take(&mut self, conn: ConnId, device: String, t: &wire::Take, keymap: &wire::Keymap) -> Result<(), Problem> {
        if t.viewer != 0 || t.engine != wire::Engine::Luma { return Err(Problem::NotFound); }
        // The window may be out already.
        let known = if t.window != 0 { self.windows.values().find(|w| w.native == t.window && w.kind == wire::Kind::Toplevel).map(|w| w.session) } else { Some(t.session) };
        if let Some(id) = known {
            let s = self.sessions.get(&id).filter(|s| s.asked.is_none()).ok_or(Problem::NotFound)?;
            if s.device != device {
                if !t.force { return Err(Problem::Busy); }
                let old = s.conn;
                let shown_on = Text::new(&device);
                self.say(old, FromHost::Say(Control::SessionState(wire::SessionState { session: id, state: wire::State::Shown, shown_on, why: Default::default() })));
            }
            self.pause(&id, wire::Why::Line);
            let s = self.sessions.get_mut(&id).unwrap();
            (s.conn, s.device) = (Some(conn), device);
            s.output.set_mode(t.scale120, t.refresh_mhz);
            set_keymap(&s.seat, keymap);
            self.say(Some(conn), FromHost::Say(Control::Shown(wire::Shown { request: t.request, session: id, viewer: 0 })));
            self.wake(&id);
            return Ok(());
        }
        if self.sessions.len() >= MAX_SESSIONS { return Err(Problem::TooMany); }
        let manager = self.manager.as_ref().ok_or(Problem::HostFailed)?;
        let n = number();
        let output = manager.create_output(t.scale120, t.refresh_mhz, &self.qh, n);
        let seat = output.get_seat(&self.qh, n);
        set_keymap(&seat, keymap);
        output.attach_window((t.window >> 32) as u32, t.window as u32, t.width as i32, t.height as i32);
        self.sessions.insert(luma_hop_net::keys::random(), Session { output, seat, n, device, conn: Some(conn), waiting: false, why: Default::default(), asked: Some(t.request), first: t.window,
            app_id: String::new(), title: String::new(), focus: 0, keys: HashSet::new(), buttons: HashSet::new(), gone: vec![], text: Default::default() });
        Ok(())
    }

    /// Lift everything that is held down, then keep the windows without a viewer.
    fn pause(&mut self, id: &SessionId, why: wire::Why) {
        let Some(s) = self.sessions.get_mut(id) else { return };
        s.why = why;
        s.keys.drain().for_each(|k| s.seat.key(k, 0));
        s.buttons.drain().for_each(|b| s.seat.pointer_button(b, 0));
        s.seat.touch_cancel();
        s.seat.pen(None, 0.0, 0.0, 0, 0.0, 0.0, 0, wl_seat::Contact::empty());
        s.seat.modifiers(0, 0, 0, 0);
        s.seat.keyboard_focus(None);
        s.seat.pointer_motion(None, 0.0, 0.0);
        if !std::mem::replace(&mut s.waiting, true) { s.output.set_waiting(1); }
        self.windows.values_mut().filter(|w| w.session == *id).for_each(|w| w.open = false);
    }

    /// Mutter sends every surface in full after this.
    fn wake(&mut self, id: &SessionId) {
        let Some(s) = self.sessions.get_mut(id) else { return };
        (s.waiting, s.why) = (false, Default::default());
        let (conn, gone) = (s.conn, std::mem::take(&mut s.gone));
        for window in gone { self.say(conn, FromHost::Say(Control::WindowClosed(wire::WindowClosed { window }))); }
        for f in self.surfaces.values_mut().filter(|f| self.windows.get(&f.window).is_some_and(|w| w.session == *id)) { (f.shown, f.new) = (false, None); }
        let s = &self.sessions[id];
        s.output.set_waiting(0);
        s.output.frame_done();
        // The keys are where they were, from the first one on: the viewer says so again only with the first picture, and
        // what is typed until then would go nowhere.
        if conn.and_then(|c| self.hands.get(&c)).is_some_and(|h| h.keys == Some(*id)) {
            if let Some(w) = self.windows.get(&s.focus).filter(|w| w.session == *id) { s.seat.keyboard_focus(Some(&w.proxy)); }
        }
    }

    /// The session is over; its windows are on this computer's screen again, or closed.
    fn end(&mut self, id: &SessionId, back: bool) {
        let Some(s) = self.sessions.remove(id) else { return };
        let wins: Vec<u32> = self.windows.iter().filter(|(_, w)| w.session == *id).map(|(n, _)| *n).collect();
        for n in wins { self.drop_window(n, s.conn); }
        s.seat.destroy();
        s.output.destroy();
        let state = if back { wire::State::Here } else { wire::State::Ended };
        self.say(s.conn, FromHost::Say(Control::SessionState(wire::SessionState { session: *id, state, ..Default::default() })));
    }

    fn asks(&mut self, n: u32, set: impl FnOnce(&mut (bool, bool))) {
        let Some(w) = self.windows.get_mut(&n) else { return };
        let before = w.asks.0 || w.asks.1;
        set(&mut w.asks);
        let asking = w.asks.0 || w.asks.1;
        let (open, session) = (w.open, w.session);
        if asking != before && open { self.say(self.sessions.get(&session).and_then(|s| s.conn), FromHost::Say(Control::WindowAsking(wire::WindowAsking { window: n, asking }))); }
    }

    fn drop_window(&mut self, n: u32, conn: Option<ConnId>) {
        let Some(w) = self.windows.remove(&n) else { return };
        for s in &w.surfaces {
            if let Some(s) = self.surfaces.remove(s) { s.proxy.destroy(); }
            self.say(conn, FromHost::SurfaceGone(*s));
        }
        w.proxy.give_back();
        if w.open { self.say(conn, FromHost::Say(Control::WindowClosed(wire::WindowClosed { window: n }))); }
        else if let Some(s) = self.sessions.get_mut(&w.session).filter(|s| w.known && s.gone.len() < 4096) { s.gone.push(n); }
        self.say(conn, FromHost::WindowGone(n));
    }

    fn control(&mut self, conn: ConnId, m: Control) {
        let owns = |h: &Host, id: &SessionId| h.sessions.get(id).is_some_and(|s| s.conn == Some(conn));
        match m {
            Control::WindowConfigure(c) => if let Some(w) = self.mine(conn, c.window) {
                self.sessions[&w.session].output.set_mode(c.scale120, c.refresh_mhz);
                if w.kind != wire::Kind::Popup { w.proxy.configure(c.width as i32, c.height as i32, wl_window::State::from_bits_truncate(c.states)); }
            },
            Control::WorkArea(a) => if let Some(w) = self.mine(conn, a.window) { w.proxy.set_work_area(a.x, a.y, a.width.min(65536) as i32, a.height.min(65536) as i32); },
            Control::WindowClose(c) => if let Some(w) = self.mine(conn, c.window) { w.proxy.close(); },
            Control::GiveBack(g) => if owns(self, &g.session) { self.end(&g.session, true); },
            Control::PutAway(p) => if owns(self, &p.session) {
                self.pause(&p.session, wire::Why::PutAway);
                self.sessions.get_mut(&p.session).unwrap().conn = None;
                self.say(Some(conn), FromHost::Say(waiting(p.session, wire::Why::PutAway)));
            },
            Control::ListSessions(_) => {
                let v = self.sessions.iter().filter(|(_, s)| s.asked.is_none()).map(|(id, s)| wire::Session {
                    id: *id, app_id: Text::new(&s.app_id), title: Text::new(&s.title), engine: wire::Engine::Luma,
                    state: if s.waiting { wire::State::Waiting } else { wire::State::Shown }, shown_on: Text::new(if s.waiting { "" } else { &s.device }) }).collect();
                self.say(Some(conn), FromHost::Say(Control::Sessions(wire::Sessions { sessions: wire::List::new(v).unwrap() })));
            }
            _ => {}
        }
    }

    fn point(&mut self, conn: ConnId, to: Option<SessionId>) {
        let left = self.hands.entry(conn).or_default().point(to);
        if let Some(s) = left.and_then(|id| self.sessions.get(&id)) { s.seat.pointer_motion(None, 0.0, 0.0); }
    }

    fn focus(&mut self, conn: ConnId, to: Option<SessionId>) {
        let left = self.hands.entry(conn).or_default().focus(to);
        if let Some(s) = left.and_then(|id| self.sessions.get_mut(&id)) {
            s.keys.drain().for_each(|k| s.seat.key(k, 0));
            s.seat.keyboard_focus(None);
        }
    }

    /// An event that names a window goes to its session, a press to the one the hands are in. A release goes to
    /// whoever has the key or button down.
    fn input(&mut self, conn: ConnId, e: InputEvent) {
        let named = match &e { InputEvent::Focus { window } | InputEvent::TouchDown { window, .. } | InputEvent::Move { window, .. } | InputEvent::Pen { window, .. } => *window, _ => 0 };
        let target = self.mine(conn, named).map(|w| (w.session, w.proxy.clone()));
        if named != 0 && target.is_none() { return; }
        match &e {
            InputEvent::Leave => { self.at.remove(&conn); self.point(conn, None) }
            InputEvent::Move { window, x, y } => { self.at.insert(conn, (*window, fixed(*x), fixed(*y))); self.point(conn, target.as_ref().map(|t| t.0)) }
            // A menu that a click closed leaves the pointer in no window until it moves (Mutter): the next click counts too.
            InputEvent::Button { down: true, .. } => if let Some((w, x, y)) = self.at.get(&conn).copied() {
                if let Some((w, s)) = self.mine(conn, w).map(|w| (w, &self.sessions[&w.session])) { if !s.waiting && s.buttons.is_empty() { s.seat.pointer_motion(Some(&w.proxy), x, y); } }
            },
            InputEvent::Focus { .. } => self.focus(conn, target.as_ref().map(|t| t.0)),
            _ => {}
        }
        let hands = self.hands.get(&conn).copied().unwrap_or_default();
        let only = match &e {
            InputEvent::Button { down: true, .. } | InputEvent::Axis { .. } => Some(hands.pointer),
            InputEvent::Key { down: true, .. } | InputEvent::Commit { .. } | InputEvent::Preedit { .. } | InputEvent::Delete { .. } => Some(hands.keys),
            _ => None,
        };
        for (_, s) in self.sessions.iter_mut().filter(|(id, s)| s.conn == Some(conn) && !s.waiting && target.as_ref().map_or(true, |t| t.0 == **id) && only.map_or(true, |o| o == Some(**id))) {
            let (seat, w) = (&s.seat, target.as_ref().map(|t| &t.1));
            match &e {
                InputEvent::Leave => seat.pointer_motion(None, 0.0, 0.0),
                InputEvent::Move { x, y, .. } => seat.pointer_motion(w, fixed(*x), fixed(*y)),
                InputEvent::Button { button, down } => if (0x110..0x120).contains(button) && if *down { s.buttons.insert(*button) } else { s.buttons.remove(button) } { seat.pointer_button(*button, *down as u32) },
                InputEvent::Axis { source, dx, dy, v120_x, v120_y, stop } => if *source < 4 { seat.pointer_axis(*source as u32, fixed(*dx), fixed(*dy), *v120_x, *v120_y, *stop as u32) },
                InputEvent::Focus { window } => { s.focus = *window; seat.keyboard_focus(w) }
                InputEvent::Key { key, down } => if *key < 0x300 && if *down { s.keys.insert(*key) } else { s.keys.remove(key) } { seat.key(*key, *down as u32) },
                InputEvent::Modifiers { depressed, latched, locked, group } => seat.modifiers(*depressed, *latched, *locked, *group),
                InputEvent::TouchDown { id, x, y, .. } => if let Some(w) = w { seat.touch_down(w, *id, fixed(*x), fixed(*y)) },
                InputEvent::TouchMove { id, x, y } => seat.touch_motion(*id, fixed(*x), fixed(*y)),
                InputEvent::TouchUp { id } => seat.touch_up(*id),
                InputEvent::TouchCancel => seat.touch_cancel(),
                InputEvent::DismissPopups => seat.dismiss_popups(),
                InputEvent::Commit { text } => seat.text_commit(plain(text)),
                InputEvent::Preedit { text, begin, end } => seat.text_preedit(plain(text), *begin, *end),
                InputEvent::Delete { before, after } => seat.text_delete(*before, *after),
                InputEvent::Pen { x, y, pressure, tilt_x, tilt_y, eraser, contact, .. } =>
                    seat.pen(w, fixed(*x), fixed(*y), *pressure as u32, *tilt_x as f64 / 100.0, *tilt_y as f64 / 100.0, *eraser as u32, wl_seat::Contact::from_bits_truncate(*contact as u32)),
            }
        }
    }

    fn session_of(&self, n: u32) -> Option<SessionId> { self.sessions.iter().find(|(_, s)| s.n == n).map(|(id, _)| *id) }
}

fn waiting(session: SessionId, why: wire::Why) -> Control { Control::SessionState(wire::SessionState { session, state: wire::State::Waiting, why, ..Default::default() }) }

/// Wayland's strings end at a zero.
fn plain(t: &Text<1000>) -> String { t.as_str().replace('\0', "") }

fn set_keymap(seat: &wl_seat::LumaBorrowSeatV1, k: &wire::Keymap) {
    let Some(text) = crate::keymap::compile(k) else { return };
    match memfd(text.as_bytes()) {
        Ok(fd) => seat.keymap(fd.as_fd(), text.len() as u32 + 1),
        Err(e) => log::warn!("keymap: {e}"),
    }
}

fn memfd(text: &[u8]) -> std::io::Result<OwnedFd> {
    use std::io::Write;
    use std::os::fd::FromRawFd;
    // SAFETY: a new descriptor that belongs to the file made of it.
    let fd = unsafe { libc::memfd_create(c"keymap".as_ptr(), libc::MFD_CLOEXEC | libc::MFD_ALLOW_SEALING) };
    if fd < 0 { return Err(std::io::Error::last_os_error()); }
    let mut f = unsafe { std::fs::File::from_raw_fd(fd) };
    f.write_all(text)?;
    f.write_all(&[0])?;
    unsafe { libc::fcntl(fd, libc::F_ADD_SEALS, libc::F_SEAL_SHRINK | libc::F_SEAL_GROW | libc::F_SEAL_WRITE | libc::F_SEAL_SEAL) };
    Ok(f.into())
}

impl Dispatch<wl_registry::WlRegistry, ()> for Host {
    fn event(h: &mut Host, r: &wl_registry::WlRegistry, e: wl_registry::Event, _: &(), _: &Connection, qh: &QueueHandle<Host>) {
        if let wl_registry::Event::Global { name, interface, .. } = e {
            if interface == wl_manager::LumaBorrowManagerV1::interface().name { h.manager = Some(r.bind(name, 1, qh, ())); }
        }
    }
}
impl Dispatch<wl_manager::LumaBorrowManagerV1, ()> for Host {
    fn event(_: &mut Host, _: &wl_manager::LumaBorrowManagerV1, _: wl_manager::Event, _: &(), _: &Connection, _: &QueueHandle<Host>) {}
}

impl Dispatch<wl_output::LumaBorrowOutputV1, u32> for Host {
    fn event(h: &mut Host, _: &wl_output::LumaBorrowOutputV1, e: wl_output::Event, n: &u32, _: &Connection, _: &QueueHandle<Host>) {
        let Some(id) = h.session_of(*n) else {
            // It went while the event was on its way: the new window goes straight back.
            if let wl_output::Event::Window { window, .. } = e { window.give_back(); }
            return;
        };
        match e {
            wl_output::Event::Window { window, id_hi, id_lo, kind, parent } => {
                if h.windows.len() >= MAX_WINDOWS { window.give_back(); return; }
                let kind = match kind { WEnum::Value(wl_window::Kind::Dialog) => wire::Kind::Dialog, WEnum::Value(wl_window::Kind::Popup) => wire::Kind::Popup, _ => wire::Kind::Toplevel };
                let native = (id_hi as u64) << 32 | id_lo as u64;
                // Before its first menu. Where it is on the viewer's screen only the viewer's Shell knows, and says so once it is
                // there (WorkArea); until then a menu may open to any side, and the view keeps it on its screen.
                if kind == wire::Kind::Toplevel { window.set_work_area(-ANYWHERE, -ANYWHERE, 2 * ANYWHERE, 2 * ANYWHERE); }
                let w = *window.data::<u32>().unwrap();
                let parent = parent.and_then(|p| p.data::<u32>().copied()).unwrap_or(0);
                h.windows.insert(w, Window { proxy: window, session: id, native, kind, parent, app_id: String::new(), title: String::new(), limits: None, open: false, known: false, awake: false, asks: (false, false), surfaces: HashSet::new() });
                let s = h.sessions.get_mut(&id).unwrap();
                if s.first == native {
                    if let Some(request) = s.asked.take() {
                        let conn = s.conn;
                        h.say(conn, FromHost::Say(Control::Shown(wire::Shown { request, session: id, viewer: 0 })));
                    }
                }
            }
            wl_output::Event::Failed { reason, .. } => {
                let s = h.sessions.remove(&id).unwrap();
                s.seat.destroy();
                s.output.destroy();
                let problem = match reason { WEnum::Value(wl_output::Failure::Busy) => Problem::Busy, WEnum::Value(wl_output::Failure::Refused) => Problem::CantLeave, _ => Problem::NotFound };
                h.say(s.conn, FromHost::Say(Control::Failed(wire::Failed { request: s.asked.unwrap_or(0), problem, detail: Text::default() })));
            }
        }
        h.publish();
    }
    event_created_child!(Host, wl_output::LumaBorrowOutputV1, [ wl_output::EVT_WINDOW_OPCODE => (wl_window::LumaBorrowWindowV1, number()) ]);
}

impl Dispatch<wl_window::LumaBorrowWindowV1, u32> for Host {
    fn event(h: &mut Host, _: &wl_window::LumaBorrowWindowV1, e: wl_window::Event, n: &u32, _: &Connection, _: &QueueHandle<Host>) {
        let Some(id) = h.windows.get(n).map(|w| w.session) else { return };
        let conn = h.sessions.get(&id).and_then(|s| s.conn);
        let w = h.windows.get_mut(n).unwrap();
        let (open, top) = (w.open, w.kind == wire::Kind::Toplevel);
        match e {
            wl_window::Event::Title { title } => {
                w.title = title;
                let title = Text::new(&w.title);
                if top { h.sessions.get_mut(&id).unwrap().title = title.as_str().to_owned(); h.publish(); }
                if open { h.say(conn, FromHost::Say(Control::WindowTitle(wire::WindowTitle { window: *n, title }))); }
            }
            wl_window::Event::AppId { app_id } => {
                w.app_id = app_id;
                if top { h.sessions.get_mut(&id).unwrap().app_id = h.windows[n].app_id.clone(); h.publish(); }
            }
            wl_window::Event::SizeLimits { min_width, min_height, max_width, max_height } => {
                w.limits = Some([min_width, min_height, max_width, max_height].map(|v| v.max(0) as u32));
                if open { h.say(conn, FromHost::Say(limits(*n, h.windows[n].limits.unwrap()))); }
            }
            wl_window::Event::Ask { what: WEnum::Value(what), value } => {
                let what = u32::from(what) as u8;
                if let Ok(ask) = <wire::Ask as wire::Wire>::get(&mut wire::Reader(&[what])) { h.say(conn, FromHost::Say(Control::WindowAsk(wire::WindowAsk { window: *n, ask, value }))); }
            }
            wl_window::Event::Surface { surface } => {
                let s = *surface.data::<u32>().unwrap();
                if w.surfaces.len() >= MAX_SURFACES { surface.destroy(); return; }
                w.surfaces.insert(s);
                h.surfaces.insert(s, Surface { proxy: surface, window: *n, place: Place::default(), maps: HashMap::new(), new: None, damage: Vec::new(), shown: false });
            }
            wl_window::Event::Done { x, y, width, height, geometry_x, geometry_y, .. } => {
                // Without any picture yet (the first one failed) there is no window to show; it comes with a later frame.
                if h.sessions[&id].waiting || !w.surfaces.iter().any(|s| h.surfaces.get(s).is_some_and(|f| f.shown)) { return; }
                if !open {
                    (w.open, w.known) = (true, true);
                    let m = Control::WindowOpen(wire::WindowOpen { session: id, viewer: 0, window: *n, kind: w.kind, parent: w.parent, app_id: Text::new(&w.app_id), title: Text::new(&w.title) });
                    // What was said while nobody was told.
                    let also = [w.limits.map(|l| limits(*n, l)), w.awake.then_some(Control::WindowAwake(wire::WindowAwake { window: *n, awake: true })),
                        (w.asks.0 || w.asks.1).then_some(Control::WindowAsking(wire::WindowAsking { window: *n, asking: true }))];
                    h.say(conn, FromHost::Say(m));
                    for m in also.into_iter().flatten() { h.say(conn, FromHost::Say(m)); }
                }
                let mut new = Vec::new();
                let mut list: Vec<(u32, wire::Surface)> = Vec::new();
                for s in h.windows[n].surfaces.clone() {
                    let Some(f) = h.surfaces.get_mut(&s) else { continue };
                    if let Some(p) = f.new.take() { new.push((s, p)); }
                    if f.shown { list.push((f.place.order, wire::Surface { surface: s, lane: wire::Lane::Pixels, frame: 0, x: f.place.x, y: f.place.y, width: f.place.width, height: f.place.height })); }
                }
                list.sort_by_key(|(o, _)| *o);
                let surfaces = wire::List::new(list.into_iter().map(|(_, s)| s).collect()).unwrap();
                let state = wire::WindowState { window: *n, frame: 0, x, y, width: width.max(0) as u32, height: height.max(0) as u32, geometry_x, geometry_y, surfaces };
                h.say(conn, FromHost::Frame { session: id, state, new });
            }
            wl_window::Event::Asking { active } => h.asks(*n, |a| a.0 = active != 0),
            wl_window::Event::IdleInhibit { active } => { w.awake = active != 0; if open { h.say(conn, FromHost::Say(Control::WindowAwake(wire::WindowAwake { window: *n, awake: active != 0 }))); } }
            wl_window::Event::Closed => {
                h.drop_window(*n, conn);
                if !h.windows.values().any(|w| w.session == id && w.kind == wire::Kind::Toplevel) { h.end(&id, false); }
                h.publish();
            }
            _ => {}
        }
    }
    event_created_child!(Host, wl_window::LumaBorrowWindowV1, [ wl_window::EVT_SURFACE_OPCODE => (wl_surface::LumaBorrowSurfaceV1, number()) ]);
}

fn limits(window: u32, l: [u32; 4]) -> Control {
    Control::WindowLimits(wire::WindowLimits { window, min_width: l[0], min_height: l[1], max_width: l[2], max_height: l[3] })
}

impl Dispatch<wl_surface::LumaBorrowSurfaceV1, u32> for Host {
    fn event(h: &mut Host, _: &wl_surface::LumaBorrowSurfaceV1, e: wl_surface::Event, n: &u32, _: &Connection, _: &QueueHandle<Host>) {
        let Some(s) = h.surfaces.get_mut(n) else { return };
        match e {
            wl_surface::Event::Place { x, y, order, width, height } => s.place = Place { x, y, order, width: width.max(0) as u32, height: height.max(0) as u32 },
            wl_surface::Event::ShmBuffer { buffer, fd, width, height, stride, format } => {
                match map(fd, width, height, stride, format) { Some(m) => { s.maps.insert(buffer, m); } None => log::warn!("a buffer that can't be mapped") }
            }
            wl_surface::Event::BufferGone { buffer } => { s.maps.remove(&buffer); }
            wl_surface::Event::Attach { buffer } => {
                if let Some(m) = s.maps.get(&buffer) {
                    // Damage counts from the picture before; one that was never handed on goes with it.
                    let mut d = std::mem::take(&mut s.damage);
                    let whole = !s.shown || match s.new.take() { Some(Pic { damage: Some(old), .. }) => { d.extend(old); false } Some(_) => true, None => false };
                    (s.new, s.shown) = (Some(copy(m, (!whole).then_some(d))), true);
                }
                s.proxy.release_buffer(buffer);
            }
            wl_surface::Event::Damage { x, y, width, height } => if s.damage.len() < 1024 { s.damage.push(Rect { x, y, width, height }) } else { s.damage = vec![Rect { x: 0, y: 0, width: 32768, height: 32768 }] },
            wl_surface::Event::Gone => {
                let window = s.window;
                h.surfaces.remove(n).unwrap().proxy.destroy();
                let conn = h.windows.get_mut(&window).and_then(|w| { w.surfaces.remove(n); h.sessions.get(&w.session) }).and_then(|s| s.conn);
                h.say(conn, FromHost::SurfaceGone(*n));
            }
            // Scenes and GPU buffers were not asked for.
            _ => {}
        }
    }
}

fn map(fd: OwnedFd, width: i32, height: i32, stride: i32, format: u32) -> Option<Map> {
    use std::os::fd::AsRawFd;
    let (w, h, stride) = (usize::try_from(width).ok()?, usize::try_from(height).ok()?, usize::try_from(stride).ok()?);
    let opaque = match &format.to_le_bytes() { b"AR24" => false, b"XR24" => true, _ => return None };
    if w == 0 || h == 0 || w > 16384 || h > 16384 || stride < w * 4 || w * h * 4 > wire::MAX_PIXELS as usize { return None; }
    let len = stride.checked_mul(h)?;
    // SAFETY: a new read-only mapping of `len` bytes; Mutter's file is at least that long.
    let at = unsafe { libc::mmap(std::ptr::null_mut(), len, libc::PROT_READ, libc::MAP_SHARED, fd.as_raw_fd(), 0) };
    (at != libc::MAP_FAILED).then_some(Map { at: at as *const u8, len, width: w, height: h, stride, opaque })
}

fn copy(m: &Map, damage: Option<Vec<Rect>>) -> Pic {
    let mut data = Vec::with_capacity(m.width * m.height * 4);
    // SAFETY: rows inside the mapping (`map` checked the numbers); Mutter doesn't write until release_buffer.
    let all = unsafe { std::slice::from_raw_parts(m.at, m.len) };
    for y in 0..m.height { data.extend_from_slice(&all[y * m.stride..y * m.stride + m.width * 4]); }
    Pic { width: m.width as i32, height: m.height as i32, opaque: m.opaque, data, damage }
}

impl Dispatch<wl_seat::LumaBorrowSeatV1, u32> for Host {
    fn event(h: &mut Host, _: &wl_seat::LumaBorrowSeatV1, e: wl_seat::Event, n: &u32, _: &Connection, _: &QueueHandle<Host>) {
        let conn = h.session_of(*n).and_then(|id| h.sessions[&id].conn);
        match e {
            wl_seat::Event::Cursor { shape } => h.say(conn, FromHost::Say(Control::Cursor(wire::Cursor { shape }))),
            wl_seat::Event::Drag { active } => h.say(conn, FromHost::Say(Control::Drag(wire::Drag { active: active != 0 }))),
            wl_seat::Event::CursorPicture { fd, width, height, hotspot_x, hotspot_y, scale120 } => {
                // At most what fits a message: 120 x 120.
                let Some(m) = Some((width, height)).filter(|(w, h)| (1..=120).contains(w) && (1..=120).contains(h)).and_then(|_| map(fd, width, height, width * 4, u32::from_le_bytes(*b"AR24"))) else { return };
                if let Ok(pixels) = wire::List::new(copy(&m, None).data) {
                    h.say(conn, FromHost::Say(Control::CursorPicture(wire::CursorPicture { width: width as u16, height: height as u16, hotspot_x: hotspot_x as i16, hotspot_y: hotspot_y as i16, scale120: scale120 as u16, pixels })));
                }
            }
            wl_seat::Event::TextInput { active, hint, purpose } => if let Some(s) = h.session_of(*n).and_then(|id| h.sessions.get_mut(&id)) {
                (s.text.active, s.text.hint, s.text.purpose) = (active != 0, hint, purpose);
                if active == 0 || s.text.window != 0 { let t = s.text.clone(); h.say(conn, FromHost::Say(Control::TextInput(t))); }
            },
            wl_seat::Event::TextPlace { window, x, y, width, height } => if let Some(s) = h.session_of(*n).and_then(|id| h.sessions.get_mut(&id)) {
                s.text = wire::TextInput { window: window.data::<u32>().copied().unwrap_or(0), x, y, width, height, ..s.text.clone() };
                let t = s.text.clone();
                if t.active && t.window != 0 { h.say(conn, FromHost::Say(Control::TextInput(t))); }
            },
            wl_seat::Event::TextSurrounding { text, cursor, anchor } => {
                // Too long for a message: the input method does without.
                if text.len() <= 4000 { h.say(conn, FromHost::Say(Control::TextAround(wire::TextAround { text: Text::new(&text), cursor, anchor }))); }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    /// Two sessions, one pair of hands: the one that is left is told so once, and only when it is another.
    #[test]
    fn one_pair_of_hands() {
        let (a, b) = ([1; 16], [2; 16]);
        let mut h = Hands::default();
        assert_eq!((h.point(Some(a)), h.focus(Some(a))), (None, None));
        assert_eq!(h.point(Some(a)), None);
        assert_eq!(h.point(Some(b)), Some(a), "a click in b must not press in a");
        assert_eq!(h, Hands { pointer: Some(b), keys: Some(a) });
        assert_eq!(h.focus(Some(b)), Some(a));
        assert_eq!((h.point(None), h.point(None)), (Some(b), None));
    }
}
