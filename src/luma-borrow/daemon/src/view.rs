// SPDX-License-Identifier: Apache-2.0
//! The viewer's end: one task for each device this one borrows from, and one luma-borrow-view for each session
//! (docs/borrow/view.md). What the host sends is checked for size and for belonging to a session of ours, then
//! handed on; pictures are never looked into here.
use std::collections::{HashMap, HashSet};
use std::io;
use std::net::SocketAddr;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::Arc;
use std::time::{Duration, Instant};

use luma_borrow_proto as wire;
use luma_borrow_proto::{Control, Datagram, Problem, SessionId, Text};
use luma_hop_net::{Conn, Node, PeerKey};
use tokio::io::unix::AsyncFd;
use tokio::sync::{mpsc, oneshot, watch, Semaphore};

use crate::grants::hex;
use crate::line::{self, Control as Lane, InputTx, Line};

const MAX_WINDOWS: usize = 256;
/// KiB of pictures on their way at once.
const MAX_TRANSIT: usize = 256 * 1024;
const PACKET: usize = 128 * 1024;
const INLINE: usize = 64 * 1024;

pub enum Do {
    Borrow { request: u32, session: Option<SessionId>, window: u64, force: bool, size: (u32, u32) },
    GiveBack(SessionId),
    PutAway(SessionId),
    Password { request: u32, password: wire::Secret<1024> },
    /// The person closed the box.
    Cancel(u32),
    /// Something is pulled out of Hop. No answer: nothing.
    DragOut(oneshot::Sender<wire::DragWindow>),
    Held(oneshot::Sender<bool>),
    DragPicture { window: u64, answer: oneshot::Sender<Rgba> },
    DragBack { window: u64, moving: bool },
    Windows(oneshot::Sender<Vec<wire::Lendable>>),
    /// Where the Shell has a window, and the free part of the screen, in stage coordinates.
    Placed { session: SessionId, window: u64, frame: Rect, area: Rect },
    /// Don't wait for the next try.
    Wake,
}

pub type Rect = (i32, i32, i32, i32);
/// Width, height, pixels.
pub type Rgba = (u32, u32, Vec<u8>);

#[derive(Clone, PartialEq, Debug)]
pub struct Info { pub id: SessionId, pub app_id: String, pub title: String, pub state: wire::State, pub line: &'static str, pub pid: u32, pub request: u32, pub why: wire::Why, pub asking: bool }

pub enum Said { Sessions(String, Vec<Info>), Failed(u32, Problem), Unreachable(u32) }

pub struct Around {
    pub node: Node,
    pub me: watch::Receiver<(String, String)>,
    pub env: watch::Receiver<wire::Environment>,
    pub said: mpsc::UnboundedSender<Said>,
    /// Counts how often this computer woke up.
    pub woke: watch::Receiver<u32>,
}

#[derive(Clone)]
pub struct Where { pub device: String, pub key: PeerKey, pub addrs: Vec<SocketAddr> }

/// The other device over whichever of its addresses answers first.
pub async fn dial(node: &Node, to: &Where) -> io::Result<Conn> {
    let mut tries = tokio::task::JoinSet::new();
    for a in to.addrs.iter().take(8).copied() {
        let (node, key) = (node.clone(), to.key);
        tries.spawn(async move { tokio::time::timeout(Duration::from_secs(5), node.connect_direct(key, a)).await.map_err(io::Error::other)? });
    }
    let mut last = io::Error::from(io::ErrorKind::HostUnreachable);
    while let Some(r) = tries.join_next().await {
        match r { Ok(Ok(c)) => return Ok(c), Ok(Err(e)) => last = e, Err(_) => {} }
    }
    Err(last)
}

/// Hello both ways; the other side must be the device that was dialled.
pub async fn greet(conn: &Conn, me: &(String, String), device: &str) -> Result<Lane, Problem> {
    let mut lane = Lane::open(conn).await?;
    let mine = line::hello(&me.0, &me.1);
    lane.say(&Control::Hello(mine.clone())).await?;
    let m = tokio::time::timeout(Duration::from_secs(10), lane.next(false)).await.map_err(|_| Problem::Protocol)??;
    match m {
        Control::Hello(h) if h.device.as_str() == device => { wire::agree(&mine, &h).ok_or(Problem::Version)?; Ok(lane) }
        Control::Goodbye(g) => Err(g.problem),
        _ => Err(Problem::Protocol),
    }
}

/// "Show on": asks `to` to borrow a window of this computer.
pub async fn invite(node: &Node, me: &(String, String), to: &Where, window: u64) -> Result<(), Problem> {
    let conn = dial(node, to).await.map_err(|_| Problem::HostFailed)?;
    let r = async {
        let mut lane = greet(&conn, me, &to.device).await?;
        lane.say(&Control::Invite(wire::Invite { request: 1, window })).await?;
        loop {
            match tokio::time::timeout(Duration::from_secs(15), lane.next(false)).await.map_err(|_| Problem::HostFailed)?? {
                Control::Shown(s) if s.request == 1 => return Ok(()),
                Control::Failed(f) if f.request == 1 => return Err(f.problem),
                Control::Goodbye(g) => return Err(g.problem),
                _ => {}
            }
        }
    }.await;
    conn.conn.close(0u32.into(), b"");
    r
}

/// The process that shows one session, and the socket to it.
struct View {
    /// The host opened a window again that this has: it had let go of everything, for whatever reason.
    awake: bool,
    fd: Arc<AsyncFd<OwnedFd>>,
    windows: HashSet<u32>,
    /// In front of these the other computer asks something.
    asking: HashSet<u32>,
    info: Info,
    /// Killed with this.
    _child: tokio::process::Child,
}

fn pair() -> io::Result<(OwnedFd, OwnedFd)> {
    let mut fds = [0; 2];
    // SAFETY: two new descriptors, owned from here on.
    if unsafe { libc::socketpair(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0, fds.as_mut_ptr()) } != 0 { return Err(io::Error::last_os_error()); }
    let (a, b) = unsafe { (OwnedFd::from_raw_fd(fds[0]), OwnedFd::from_raw_fd(fds[1])) };
    let size: libc::c_int = 1 << 20;
    for fd in [&a, &b] { unsafe { libc::setsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, libc::SO_SNDBUF, &size as *const _ as *const _, 4); } }
    unsafe { libc::fcntl(a.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) };
    Ok((a, b))
}

impl View {
    fn start(id: SessionId, request: u32, from: mpsc::Sender<(SessionId, Option<Vec<u8>>)>) -> io::Result<View> {
        let (ours, theirs) = pair()?;
        let program = crate::dev("LUMA_BORROW_VIEW").unwrap_or_else(|| "/usr/libexec/luma-borrow-view".into());
        let mut c = tokio::process::Command::new(program);
        c.env("LUMA_BORROW_SESSION", hex(&id)).env("LUMA_BORROW_VIEW_FD", "3").kill_on_drop(true).stdin(std::process::Stdio::null());
        let fd = theirs.as_raw_fd();
        // SAFETY: only async-signal-safe calls between fork and exec.
        unsafe { c.pre_exec(move || {
            if fd == 3 { if libc::fcntl(3, libc::F_SETFD, 0) < 0 { return Err(io::Error::last_os_error()); } }
            else if libc::dup2(fd, 3) < 0 { return Err(io::Error::last_os_error()); }
            Ok(())
        }) };
        let child = c.spawn()?;
        let pid = child.id().unwrap_or(0);
        // SAFETY: the AsyncFd owns the descriptor; it stays the same open file.
        let fd = Arc::new(unsafe { AsyncFd::register(ours) }?);
        let reader = fd.clone();
        tokio::spawn(async move {
            let mut buf = vec![0u8; PACKET];
            loop {
                let Ok(mut ready) = reader.readable().await else { break };
                // SAFETY: into a buffer of that size. A descriptor sent along is not taken: the kernel closes it.
                let n = ready.try_io(|f| match unsafe { libc::recv(f.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), libc::MSG_DONTWAIT) } { n if n < 0 => Err(io::Error::last_os_error()), n => Ok(n as usize) });
                match n { Err(_) => continue, Ok(Ok(n)) if n > 0 => if from.send((id, Some(buf[..n].to_vec()))).await.is_err() { return }, _ => break }
            }
            let _ = from.send((id, None)).await;
        });
        Ok(View { awake: false, fd, windows: HashSet::new(), asking: HashSet::new(), info: Info { id, app_id: String::new(), title: String::new(), state: wire::State::Shown, line: "good", pid, request, why: Default::default(), asking: false }, _child: child })
    }

    /// A view that doesn't read for ten seconds is gone.
    async fn send(&self, packet: &[u8], fd: Option<RawFd>) -> bool {
        let all = async {
            loop {
                let mut ready = self.fd.writable().await?;
                match ready.try_io(|f| send_with(f.as_raw_fd(), packet, fd)) { Ok(r) => return r, Err(_) => continue }
            }
        };
        matches!(tokio::time::timeout(Duration::from_secs(10), all).await, Ok(Ok(())))
    }

    async fn control(&self, m: &Control) -> bool {
        let mut p = vec![b'c'];
        p.extend_from_slice(&m.id().to_le_bytes());
        p.extend_from_slice(&m.body());
        self.send(&p, None).await
    }

    async fn picture(&self, head: &wire::PixelStream, data: &[u8]) -> bool {
        let mut p = vec![b'p'];
        wire::Wire::put(head, &mut p);
        if data.len() <= INLINE { p.extend_from_slice(data); return self.send(&p, None).await; }
        match sealed(data) { Ok(fd) => self.send(&p, Some(fd.as_raw_fd())).await, Err(e) => { log::error!("memfd: {e}"); false } }
    }
}

fn send_with(sock: RawFd, packet: &[u8], fd: Option<RawFd>) -> io::Result<()> {
    // SAFETY: the buffers live through the call; the control buffer is large enough for one descriptor.
    unsafe {
        let mut iov = libc::iovec { iov_base: packet.as_ptr() as *mut _, iov_len: packet.len() };
        let mut space = [0u64; 4];
        let mut m: libc::msghdr = std::mem::zeroed();
        (m.msg_iov, m.msg_iovlen) = (&mut iov, 1);
        if let Some(fd) = fd {
            (m.msg_control, m.msg_controllen) = (space.as_mut_ptr() as *mut _, libc::CMSG_SPACE(4) as _);
            let c = libc::CMSG_FIRSTHDR(&m);
            ((*c).cmsg_level, (*c).cmsg_type, (*c).cmsg_len) = (libc::SOL_SOCKET, libc::SCM_RIGHTS, libc::CMSG_LEN(4) as _);
            std::ptr::write_unaligned(libc::CMSG_DATA(c) as *mut RawFd, fd);
        }
        if libc::sendmsg(sock, &m, libc::MSG_NOSIGNAL | libc::MSG_DONTWAIT) < 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
    }
}

fn sealed(data: &[u8]) -> io::Result<OwnedFd> {
    use std::io::Write;
    // SAFETY: a new descriptor that belongs to the file made of it.
    let mut f = unsafe {
        let fd = libc::memfd_create(c"borrow-picture".as_ptr(), libc::MFD_CLOEXEC | libc::MFD_ALLOW_SEALING);
        if fd < 0 { return Err(io::Error::last_os_error()); }
        std::fs::File::from_raw_fd(fd)
    };
    f.write_all(data)?;
    unsafe { libc::fcntl(f.as_raw_fd(), libc::F_ADD_SEALS, libc::F_SEAL_SHRINK | libc::F_SEAL_GROW | libc::F_SEAL_WRITE | libc::F_SEAL_SEAL) };
    Ok(f.into())
}

/// Why the requests end that waited when a connection did. The other computer waits two minutes for a password: asking
/// for it once more would put the box over whatever the person does by then, and it could not work.
fn over(p: Problem) -> Problem { if p == Problem::NeedPassword { Problem::HostFailed } else { p } }

struct Want { session: Option<SessionId>, window: u64, force: bool, size: (u32, u32), sent: bool, tries: u8 }

/// A connection stays this long after a drag or a list: the next thing is likely to be the borrowing.
const LINGER: Duration = Duration::from_secs(20);

/// The window in the hand. Its picture arrives by itself.
#[derive(Default)]
struct Held { request: u32, answer: Option<oneshot::Sender<wire::DragWindow>>, window: u64, picture: Option<Rgba>, wants: Option<oneshot::Sender<Rgba>>, failed: bool }

/// Which session's view the person's pointer and keys are in. The views are programs of their own: one says that the
/// focus left it after the next one said that it has it, and that must not take it away again.
#[derive(Default)]
struct In {
    pointer: Option<SessionId>,
    keys: Option<SessionId>,
    /// The window with the keys, and the last word on shift and caps lock: said again after a break, because the host
    /// lets go of everything while a session waits and the view has no reason to repeat it.
    window: u32,
    modifiers: Option<wire::InputEvent>,
}

impl In {
    fn passes(&mut self, from: SessionId, e: &wire::InputEvent) -> bool {
        use wire::InputEvent as E;
        match e {
            E::Focus { window } if *window != 0 || self.keys == Some(from) => self.window = *window,
            E::Modifiers { .. } => self.modifiers = Some(e.clone()),
            _ => {}
        }
        let (place, window) = match e {
            E::Focus { window } => (&mut self.keys, *window),
            E::Leave => (&mut self.pointer, 0),
            E::Move { window, .. } => (&mut self.pointer, *window),
            _ => return true,
        };
        if window != 0 { *place = Some(from); return true; }
        if *place == Some(from) { *place = None; true } else { false }
    }
}

/// Requests of this program's own, to have a session back. Those of the bus count up from 1.
const RESUME: u32 = 1 << 31;

struct Remote {
    hands: In,
    /// Which session each resume asked for.
    resumes: HashMap<u32, SessionId>,
    /// Of these, the ones the host refused because this screen is locked: asked for again when it isn't.
    locked: Vec<u32>,
    around: Arc<Around>,
    device: String,
    views: HashMap<SessionId, View>,
    windows: HashMap<u32, SessionId>,
    surfaces: HashMap<u32, SessionId>,
    /// Pictures of surfaces no state has named yet.
    early: Vec<(wire::PixelStream, Vec<u8>)>,
    wants: HashMap<u32, Want>,
    granted: bool,
    input: InputTx,
    from_view: mpsc::Sender<(SessionId, Option<Vec<u8>>)>,
    size: (u32, u32),
    line: &'static str,
    held: Held,
    lists: HashMap<u32, oneshot::Sender<Vec<wire::Lendable>>>,
    looks: HashMap<u32, oneshot::Sender<bool>>,
    /// Asked for before there was a connection.
    first: Vec<Do>,
    asked: u32,
    used: Option<Instant>,
}

/// Until nothing is borrowed from `device` any more and nobody asks for more.
pub async fn device(around: Arc<Around>, mut to: watch::Receiver<Where>, mut rx: mpsc::Receiver<Do>) {
    let (tx, mut views) = mpsc::channel(256);
    let device = to.borrow().device.clone();
    let mut r = Remote { hands: In::default(), resumes: HashMap::new(), locked: vec![], around, device, views: HashMap::new(), windows: HashMap::new(), surfaces: HashMap::new(), early: vec![], wants: HashMap::new(), granted: false,
                         input: InputTx::default(), from_view: tx, size: (120, 60_000), line: "good", held: Held::default(), lists: HashMap::new(), looks: HashMap::new(), first: vec![], asked: 0, used: None };
    let mut pause = Duration::from_millis(500);
    let mut waited = false;
    let mut woke = r.around.woke.clone();
    woke.mark_unchanged();
    // Until then every second or two is worth a try: the network takes its time after a sleep.
    let mut eager = Instant::now();
    loop {
        if r.idle() {
            waited = false;
            match rx.recv().await { Some(m) => r.offline(m), None => return }
            continue;
        }
        let at = to.borrow_and_update().clone();
        match dial(&r.around.node, &at).await {
            Ok(conn) => {
                waited = false;
                let t = Instant::now();
                let end = r.connected(&conn, &to, &mut rx, &mut views).await;
                conn.conn.close(0u32.into(), b"");
                log::info!("connection to {} ended: {end:?}", r.device);
                if t.elapsed() > Duration::from_secs(30) { pause = Duration::from_millis(500); }
                // Said no: trying again changes nothing. The windows wait on the host.
                if let Err(p) = end { if p != Problem::HostFailed { r.fail_all(over(p)); r.forget(); } }
            }
            Err(e) => {
                log::info!("{}: {e}", r.device);
                // It may have started again and listens elsewhere: its new address is on its way.
                if !std::mem::replace(&mut waited, true) && !r.wants.is_empty() && matches!(tokio::time::timeout(Duration::from_secs(6), to.changed()).await, Ok(Ok(()))) { continue; }
                for id in r.wants.drain().map(|(id, _)| id).collect::<Vec<_>>() { let _ = r.around.said.send(Said::Unreachable(id)); }
                r.first.clear();
            }
        }
        r.lost().await;
        if woke.has_changed().unwrap_or(false) { woke.mark_unchanged(); (pause, eager) = (Duration::from_millis(500), Instant::now() + Duration::from_secs(120)); }
        let next = tokio::time::Instant::now() + pause;
        let here = r.around.node.local().candidates;
        let mut look = tokio::time::interval(Duration::from_secs(1));
        loop {
            tokio::select! {
                _ = tokio::time::sleep_until(next) => { pause = (pause * 2).min(Duration::from_secs(if Instant::now() < eager { 2 } else { 15 })); break }
                Ok(()) = woke.changed() => { (pause, eager) = (Duration::from_millis(500), Instant::now() + Duration::from_secs(120)); break }
                // Another network, or one again.
                _ = look.tick() => if r.around.node.local().candidates != here { pause = Duration::from_millis(500); break },
                _ = to.changed() => break,
                m = rx.recv() => { match m { Some(m) => r.offline(m), None => return } break }
                Some((id, m)) = views.recv() => match m {
                    None => { r.close(&id); break }
                    // Only where the keys are counts now.
                    Some(m) => if let Some((b'e', b)) = m.split_first() { if let Some(Ok(e)) = b.get(4..).map(|b| <wire::InputEvent as wire::Wire>::get(&mut wire::Reader(b))) { r.hands.passes(id, &e); } }
                },
            }
        }
    }
}

impl Remote {
    fn tell(&self) {
        let v = self.views.values().map(|v| Info { line: self.line, asking: !v.asking.is_empty() && v.info.state == wire::State::Shown, ..v.info.clone() }).collect();
        let _ = self.around.said.send(Said::Sessions(self.device.clone(), v));
    }
    fn failed(&self, request: u32, p: Problem) { let _ = self.around.said.send(Said::Failed(request, p)); }
    fn fail_all(&mut self, p: Problem) { for id in self.wants.drain().map(|(id, _)| id).collect::<Vec<_>>() { self.failed(id, p); } }

    fn close(&mut self, id: &SessionId) {
        if self.views.remove(id).is_some() {
            self.windows.retain(|_, s| s != id);
            self.surfaces.retain(|_, s| s != id);
        }
        self.tell();
    }

    /// Every view, and which window was whose: the host keeps the session, and its windows come again with the same numbers.
    fn forget(&mut self) { self.views.clear(); self.windows.clear(); self.surfaces.clear(); }

    /// Nothing borrowed, nothing asked for.
    fn idle(&self) -> bool { self.views.is_empty() && self.wants.is_empty() && self.first.is_empty() && self.lists.is_empty() }

    fn offline(&mut self, m: Do) {
        match m {
            Do::DragOut(_) | Do::Held(_) | Do::Windows(_) => self.first.push(m),
            // What was in the hand went back when the line ended. Dropped: no answer.
            Do::DragPicture { .. } | Do::DragBack { .. } | Do::Placed { .. } | Do::Wake => {}
            Do::Borrow { request, session, window, force, size } => { self.wants.insert(request, Want { session, window, force, size, sent: false, tries: 0 }); }
            Do::Cancel(request) => { self.wants.remove(&request); }
            Do::GiveBack(id) | Do::PutAway(id) => self.close(&id),
            Do::Password { request, .. } => self.failed(request, Problem::HostFailed),
        }
    }

    /// No line: the last picture stays, and the view knows.
    async fn lost(&mut self) {
        (self.granted, self.line) = (false, "lost");
        self.early.clear();
        self.surfaces.clear();
        self.held = Held::default();
        self.lists.clear();
        self.looks.clear();
        self.used = None;
        // Asked over a line that was dead already, as after a restart of the other computer: asked again over the next one.
        // Had it arrived after all, the host gives the session it has.
        self.wants.values_mut().for_each(|w| w.sent = false);
        for v in self.views.values_mut() {
            if v.info.why != wire::Why::Asleep { v.info.why = wire::Why::Line; }
            v.info.state = wire::State::Waiting;
            v.control(&Control::SessionState(wire::SessionState { session: v.info.id, state: wire::State::Waiting, ..Default::default() })).await;
        }
        self.tell();
    }

    async fn connected(&mut self, conn: &Conn, to: &watch::Receiver<Where>, rx: &mut mpsc::Receiver<Do>, views: &mut mpsc::Receiver<(SessionId, Option<Vec<u8>>)>) -> Result<(), Problem> {
        let me = self.around.me.borrow().clone();
        let mut lane = greet(conn, &me, &self.device).await?;
        let mut env = self.around.env.clone();
        env.mark_unchanged();
        let mut woke = self.around.woke.clone();
        woke.mark_unchanged();
        self.input = InputTx::default();
        let (pics_tx, mut pics) = mpsc::channel(8);
        for m in std::mem::take(&mut self.first) { self.pull(&mut lane, m).await?; }
        let room = Arc::new(Semaphore::new(MAX_TRANSIT));
        let mut line = Line::new(conn);
        let mut tick = tokio::time::interval(Duration::from_millis(500));
        let mut asked_password = false;
        loop {
            let due = self.input.due(conn.conn.rtt());
            tokio::select! {
                biased;
                // The clocks of a connection stand still in a sleep, the other computer's don't: it may have given this one
                // up long ago. A new one costs a moment.
                Ok(()) = woke.changed() => return Err(Problem::HostFailed),
                m = views.recv() => { let (id, m) = m.unwrap(); self.from_view(&mut lane, conn, id, m).await?; }
                m = lane.next(false) => match m? {
                    Control::Failed(f) if f.request == 0 || !self.granted => {
                        if f.problem == Problem::NeedPassword || f.problem == Problem::WrongPassword || f.problem == Problem::LockedOut { asked_password = true; }
                        // It took the permission back meanwhile, and its windows with it. Nobody asked for anything here, so
                        // nobody would hear it: what is left of them goes.
                        if self.wants.is_empty() && !self.views.is_empty() && self.held.answer.is_none() { return Err(f.problem); }
                        self.wants.keys().for_each(|id| self.failed(*id, f.problem));
                    }
                    Control::Goodbye(g) => return Err(g.problem),
                    Control::Granted(_) if !self.granted => {
                        self.granted = true;
                        let e = env.borrow_and_update().clone();
                        lane.say(&Control::Environment(e)).await?;
                        // What was here comes back; what was asked for meanwhile comes now.
                        self.locked.clear();
                        self.resumes = self.views.keys().enumerate().map(|(n, id)| (RESUME + n as u32, *id)).collect();
                        for request in self.resumes.keys().copied().collect::<Vec<_>>() { self.resume(&mut lane, request).await?; }
                        self.wants(&mut lane).await?;
                    }
                    // Before Granted too: Hop shows that screen already.
                    Control::DragWindow(w) => if let Some(m) = self.dragged(w) { lane.say(&m).await?; },
                    Control::HeldNow(h) => if let Some(a) = self.looks.remove(&h.request) { let _ = a.send(h.held); },
                    m if self.granted => { self.said(&mut lane, m).await?; if self.refocus() { let p = self.input.packet(false); let _ = conn.send_datagram(p); } }
                    _ => return Err(Problem::Protocol),
                },
                d = conn.read_datagram() => if let Ok(Datagram::InputAck(a)) = Datagram::parse(&d.map_err(|_| Problem::HostFailed)?) { self.input.ack(a.sequence) },
                s = conn.conn.accept_uni() => {
                    let s = s.map_err(|_| Problem::HostFailed)?;
                    let held = if self.held.window != 0 || self.held.answer.is_some() { self.held.request } else { 0 };
                    tokio::spawn(picture(s, self.granted, held, room.clone(), pics_tx.clone()));
                }
                p = pics.recv() => match p.unwrap() { Came::Pixels(head, data) => self.picture(head, data).await, Came::Drag(request, p) => self.drag_picture(request, p), Came::Broken => return Err(Problem::Protocol) },
                m = rx.recv() => match m {
                    None => return Ok(()),
                    Some(m @ (Do::DragOut(_) | Do::Held(_) | Do::DragPicture { .. } | Do::DragBack { .. } | Do::Windows(_) | Do::Placed { .. } | Do::Wake)) => self.pull(&mut lane, m).await?,
                    Some(Do::Borrow { request, session, window, force, size }) => {
                        self.wants.insert(request, Want { session, window, force, size, sent: false, tries: 0 });
                        if self.granted { self.wants(&mut lane).await?; } else if asked_password { self.failed(request, Problem::NeedPassword); }
                    }
                    Some(Do::Password { password, .. }) if !self.granted => lane.say(&Control::Prove(wire::Prove { password })).await?,
                    Some(Do::Password { .. }) => {}
                    // Before the password there is nothing else to stay for.
                    Some(Do::Cancel(request)) => { self.wants.remove(&request); if !self.granted && self.idle() && self.held.answer.is_none() { return Ok(()); } }
                    Some(Do::GiveBack(id)) => { if self.granted { lane.say(&Control::GiveBack(wire::GiveBack { session: id })).await?; } else { self.close(&id); } }
                    Some(Do::PutAway(id)) => { if self.granted { lane.say(&Control::PutAway(wire::PutAway { session: id })).await?; } self.close(&id); }
                },
                _ = env.changed() => { let e = env.borrow_and_update().clone(); if self.granted {
                    let free = e.lock == wire::ScreenLock::Unlocked;
                    lane.say(&Control::Environment(e)).await?;
                    if free { for request in std::mem::take(&mut self.locked) { self.resume(&mut lane, request).await?; } }
                } }
                _ = async { match due { Some(t) => tokio::time::sleep_until(t.into()).await, None => std::future::pending().await } } => { let p = self.input.packet(true); let _ = conn.send_datagram(p); }
                _ = tick.tick() => {
                    let l = if line.lost() { "lost" } else if line.slow() { "slow" } else { "good" };
                    if l != self.line && self.granted { self.line = l; self.tell(); }
                    // It started again and listens elsewhere, or somebody waits for an answer: no use in waiting for this
                    // connection to run out.
                    if line.quiet() && (to.has_changed().unwrap_or(false) || self.wants.values().any(|w| w.sent)) { return Err(Problem::HostFailed); }
                    if self.input.stuck() { return Err(Problem::HostFailed); }
                    // Nothing borrowed and nothing asked for: no reason to stay.
                    if self.idle() && self.held.answer.is_none() && self.used.map_or(self.granted, |t| t.elapsed() > LINGER) { return Ok(()); }
                }
            }
        }
    }

    /// The window of a session that was here before this connection.
    async fn resume(&mut self, lane: &mut Lane, request: u32) -> Result<(), Problem> {
        match self.resumes.get(&request).copied().filter(|id| self.views.contains_key(id)) { Some(id) => self.take(lane, request, Some(id), 0, false, (0, 0)).await, None => Ok(()) }
    }

    /// The session with the keys is awake again: the host hears where they are.
    fn refocus(&mut self) -> bool {
        let Some(v) = self.hands.keys.and_then(|id| self.views.get_mut(&id)).filter(|v| v.awake && v.windows.contains(&self.hands.window)) else { return false };
        v.awake = false;
        self.input.event(wire::InputEvent::Focus { window: self.hands.window });
        if let Some(m) = self.hands.modifiers.clone() { self.input.event(m); }
        true
    }

    async fn wants(&mut self, lane: &mut Lane) -> Result<(), Problem> {
        for id in self.wants.iter().filter(|(_, w)| !w.sent).map(|(id, _)| *id).collect::<Vec<_>>() {
            let w = self.wants.get_mut(&id).unwrap();
            (w.sent, w.tries) = (true, w.tries + 1);
            if w.tries > 3 { self.wants.remove(&id); self.failed(id, Problem::HostFailed); continue; }
            let (session, window, force, size) = (w.session, w.window, w.force, w.size);
            self.take(lane, id, session, window, force, size).await?;
        }
        Ok(())
    }

    async fn take(&self, lane: &mut Lane, request: u32, session: Option<SessionId>, window: u64, force: bool, (width, height): (u32, u32)) -> Result<(), Problem> {
        lane.say(&Control::Take(wire::Take { request, session: session.unwrap_or_default(), window, way: if session.is_some() { wire::Way::Resumed } else { wire::Way::Taken },
            engine: wire::Engine::Luma, viewer: 0, force, width, height, scale120: self.size.0, refresh_mhz: self.size.1 })).await
    }

    /// What the Shell asks for beside the sessions.
    async fn pull(&mut self, lane: &mut Lane, m: Do) -> Result<(), Problem> {
        self.used = Some(Instant::now());
        match m {
            Do::DragOut(answer) => {
                self.asked += 1;
                // The host lets go of the one before by itself.
                self.held = Held { request: self.asked, answer: Some(answer), ..Default::default() };
                lane.say(&Control::DragOut(wire::DragOut { request: self.asked })).await
            }
            Do::Held(answer) => {
                self.asked += 1;
                self.looks.insert(self.asked, answer);
                lane.say(&Control::Held(wire::Held { request: self.asked })).await
            }
            Do::DragPicture { window, answer } => {
                if window == 0 || window != self.held.window || self.held.failed { return Ok(()); }
                match self.held.picture.take() { Some(p) => { let _ = answer.send(p); } None => self.held.wants = Some(answer) }
                Ok(())
            }
            Do::DragBack { window, moving } => {
                if window == self.held.window { self.held = Held::default(); }
                lane.say(&Control::DragBack(wire::DragBack { window, moving })).await
            }
            // Asked from a device that never gave the password: nothing to say, and no reason to ask for it.
            Do::Windows(answer) if self.granted => {
                self.asked += 1;
                self.lists.insert(self.asked, answer);
                lane.say(&Control::ListWindows(wire::ListWindows { request: self.asked })).await
            }
            Do::Placed { session, window, frame, area } => {
                let Some(window) = u32::try_from(window).ok().filter(|w| self.granted && self.views.get(&session).is_some_and(|v| v.windows.contains(w))) else { return Ok(()) };
                let side = |v: i32| v.clamp(0, 32768) as u32;
                lane.say(&Control::WorkArea(wire::WorkArea { window, x: area.0.saturating_sub(frame.0), y: area.1.saturating_sub(frame.1), width: side(area.2), height: side(area.3) })).await
            }
            _ => Ok(()),
        }
    }

    /// What it returns goes back: the Shell waited four seconds and no longer, and over there the window can't be seen.
    fn dragged(&mut self, w: wire::DragWindow) -> Option<Control> {
        if w.request != self.held.request { return None; }
        self.held.window = w.window;
        let window = self.held.answer.take()?.send(w).err()?.window;
        (window != 0).then_some(Control::DragBack(wire::DragBack { window, moving: false }))
    }

    fn drag_picture(&mut self, request: u32, p: Option<Rgba>) {
        if request != self.held.request { return; }
        match (p, self.held.wants.take()) { (Some(p), Some(a)) => { let _ = a.send(p); } (Some(p), None) => self.held.picture = Some(p), (None, _) => self.held.failed = true }
    }

    /// From the host, after Granted.
    async fn said(&mut self, lane: &mut Lane, m: Control) -> Result<(), Problem> {
        match m {
            Control::Shown(s) => {
                if let Some(v) = self.views.get_mut(&s.session) { (v.info.state, v.info.why, v.awake) = (wire::State::Shown, Default::default(), true); self.wants.remove(&s.request); }
                else if self.wants.remove(&s.request).is_some() {
                    match View::start(s.session, s.request, self.from_view.clone()) {
                        Ok(v) => { self.views.insert(s.session, v); }
                        Err(e) => { log::error!("luma-borrow-view: {e}"); self.failed(s.request, Problem::HostFailed); lane.say(&Control::GiveBack(wire::GiveBack { session: s.session })).await?; }
                    }
                } else { return Err(Problem::Protocol); }
                self.line = "good";
                self.tell();
            }
            Control::Windows(w) => if let Some(a) = self.lists.remove(&w.request) { let _ = a.send(w.windows.as_slice().to_vec()); },
            Control::Failed(f) => {
                self.lists.remove(&f.request);
                if self.wants.remove(&f.request).is_some() { self.failed(f.request, f.problem); }
                // A session of before that is gone there: its program ended, or luma-borrowd did and the window went home.
                else if f.problem == Problem::ViewerLocked && self.resumes.contains_key(&f.request) {
                    // Unlocked meanwhile: the host has read that by now.
                    if self.around.env.borrow().lock == wire::ScreenLock::Unlocked { self.resume(lane, f.request).await?; } else { self.locked.push(f.request); }
                }
                else if let Some(id) = self.resumes.remove(&f.request) { self.close(&id); }
            }
            Control::SessionState(s) => match s.state {
                wire::State::Waiting => if let Some(v) = self.views.get_mut(&s.session) { (v.info.state, v.info.why) = (s.state, s.why); v.control(&Control::SessionState(s)).await; self.tell(); },
                _ => self.close(&s.session),
            },
            Control::WindowOpen(w) => {
                let Some(v) = self.views.get_mut(&w.session) else { return Ok(()) };
                if !v.windows.contains(&w.window) && (self.windows.contains_key(&w.window) || self.windows.len() >= MAX_WINDOWS) { return Err(Problem::Protocol); }
                let new = v.windows.insert(w.window);
                v.awake |= !new;
                // It slept and this connection outlived it: only a session that is awake has its windows opened.
                (v.info.state, v.info.why) = (wire::State::Shown, Default::default());
                // It is said again if it still is so.
                v.asking.remove(&w.window);
                self.windows.insert(w.window, w.session);
                if w.kind == wire::Kind::Toplevel && v.info.app_id.is_empty() || w.parent == 0 { (v.info.app_id, v.info.title) = (w.app_id.as_str().into(), w.title.as_str().into()); }
                // After a break the host opens everything again; the view has kept its windows.
                let m = if new { Control::WindowOpen(w) } else { Control::WindowTitle(wire::WindowTitle { window: w.window, title: Text::new(w.title.as_str()) }) };
                v.control(&m).await;
                self.tell();
            }
            Control::Cursor(_) | Control::CursorPicture(_) | Control::Drag(_) | Control::TextAround(_) => for v in self.views.values() { v.control(&m).await; },
            Control::Sessions(_) | Control::Skipped(_) => {}
            m => {
                let window = match &m {
                    Control::WindowTitle(w) => w.window, Control::WindowLimits(w) => w.window, Control::WindowAsk(w) => w.window, Control::WindowClosed(w) => w.window,
                    Control::WindowState(w) => w.window, Control::TextInput(w) => w.window, Control::WindowAwake(w) => w.window, Control::WindowAsking(w) => w.window, _ => return Err(Problem::Protocol),
                };
                // A window of a session that was just put away.
                let Some(id) = self.windows.get(&window).copied() else { return Ok(()) };
                let v = self.views.get_mut(&id).unwrap();
                // The Shell says it, on the window's tab; the view has no words.
                if let Control::WindowAsking(a) = &m {
                    if if a.asking { v.asking.insert(window) } else { v.asking.remove(&window) } { self.tell(); }
                    return Ok(());
                }
                v.control(&m).await;
                match m {
                    Control::WindowState(s) => {
                        for f in s.surfaces.as_slice() {
                            if *self.surfaces.entry(f.surface).or_insert(id) != id { return Err(Problem::Protocol); }
                        }
                        if self.surfaces.len() > 4096 { return Err(Problem::Protocol); }
                        for (head, data) in std::mem::take(&mut self.early) { self.picture(head, data).await; }
                    }
                    Control::WindowTitle(t) => { v.info.title = t.title.as_str().into(); self.tell(); }
                    Control::WindowClosed(_) => { v.windows.remove(&window); self.windows.remove(&window); if v.asking.remove(&window) { self.tell(); } }
                    _ => {}
                }
            }
        }
        Ok(())
    }

    async fn picture(&mut self, head: wire::PixelStream, data: Vec<u8>) {
        match self.surfaces.get(&head.surface).and_then(|id| self.views.get(id)) {
            Some(v) => { v.picture(&head, &data).await; }
            None => {
                // Of a window that isn't known yet: a moment's worth, not all that somebody sends.
                self.early.push((head, data));
                while self.early.len() > wire::MAX_STREAMS || self.early.iter().map(|e| e.1.len()).sum::<usize>() > wire::MAX_PIXELS as usize { self.early.remove(0); }
            }
        }
    }

    /// From luma-borrow-view, which decodes hostile pictures: it may only speak for its own windows.
    async fn from_view(&mut self, lane: &mut Lane, conn: &Conn, id: SessionId, m: Option<Vec<u8>>) -> Result<(), Problem> {
        let Some(v) = self.views.get(&id) else { return Ok(()) };
        // Nothing goes to the host while this computer is locked. Such an event gets no number either: the host counts on
        // for the whole connection and takes no gap for lost and no lower one for new.
        let may = self.granted && self.around.env.borrow().lock == wire::ScreenLock::Unlocked;
        let ok = m.as_deref().and_then(|m| {
            let (kind, body) = m.split_first()?;
            let mine = |w: u32| w == 0 || v.windows.contains(&w);
            match kind {
                b'm' => <wire::Motion as wire::Wire>::get(&mut wire::Reader(body)).ok().map(|m| { if mine(m.window) { self.hands.pointer = Some(id); if may { self.input.motion(m); } } None }),
                b'e' => <wire::InputEvent as wire::Wire>::get(&mut wire::Reader(body.get(4..)?)).ok().map(|e| {
                    let w = match &e { wire::InputEvent::Focus { window } | wire::InputEvent::TouchDown { window, .. } | wire::InputEvent::Move { window, .. } | wire::InputEvent::Pen { window, .. } => *window, _ => 0 };
                    if mine(w) && self.hands.passes(id, &e) && may { self.input.event(e); }
                    None
                }),
                b'c' => {
                    let m = Control::parse(u16::from_le_bytes([*body.first()?, *body.get(1)?]), &body[2..]).ok()?;
                    let w = match &m { Control::WindowConfigure(c) => c.window, Control::WorkArea(c) => c.window, Control::WindowClose(c) => c.window, Control::FrameShown(c) => c.window, Control::Refresh(_) => 0, _ => return None };
                    if let Control::WindowConfigure(c) = &m { wire::check(&m).ok()?; self.size = (c.scale120, c.refresh_mhz); }
                    Some(mine(w).then_some(m))
                }
                _ => None,
            }
        });
        match ok {
            // It ended, or says what it can't: the window waits on the host.
            None => { log::warn!("luma-borrow-view ended"); if self.granted { lane.say(&Control::PutAway(wire::PutAway { session: id })).await?; } self.close(&id); }
            Some(Some(m)) => if self.granted { lane.say(&m).await? },
            Some(None) => if may { let p = self.input.packet(false); let _ = conn.send_datagram(p); },
        }
        Ok(())
    }
}

enum Came { Pixels(wire::PixelStream, Vec<u8>), Drag(u32, Option<Rgba>), Broken }

/// One stream, whole. A stream that was reset is nothing. `held`: the DragOut a picture may answer.
async fn picture(mut s: luma_hop_net::quinn::RecvStream, granted: bool, held: u32, room: Arc<Semaphore>, tx: mpsc::Sender<Came>) {
    let read = async {
        let mut kind = [0u8];
        s.read_exact(&mut kind).await.ok()?;
        if kind[0] == wire::STREAM_PICTURE {
            let mut head = [0u8; 8];
            s.read_exact(&mut head).await.ok()?;
            let p = <wire::PictureStream as wire::Wire>::get(&mut wire::Reader(&head)).ok()?;
            // Of a drag that is over, or an old one: not worth the bytes.
            if held == 0 || p.request != held { return None; }
            if p.length > wire::MAX_PICTURE { return Some(Came::Broken); }
            let _room = room.acquire_many(p.length / 1024 + 1).await.ok()?;
            let mut data = vec![0; p.length as usize];
            s.read_exact(&mut data).await.ok()?;
            return Some(Came::Drag(p.request, decoded(data).await));
        }
        let mut head = [0u8; 29];
        if !granted || kind[0] != wire::STREAM_PIXELS { return Some(Came::Broken); }
        s.read_exact(&mut head).await.ok()?;
        let p = <wire::PixelStream as wire::Wire>::get(&mut wire::Reader(&head)).ok().filter(|p| p.length <= wire::MAX_PIXELS && p.length > 0
            && (1..=16384).contains(&p.width) && (1..=16384).contains(&p.height) && p.width as u64 * p.height as u64 * 4 <= 4 * wire::MAX_PIXELS as u64 && p.frame > p.base);
        let Some(p) = p else { return Some(Came::Broken) };
        let _room = room.acquire_many(p.length / 1024 + 1).await.ok()?;
        let mut data = vec![0; p.length as usize];
        s.read_exact(&mut data).await.ok()?;
        Some(Came::Pixels(p, data))
    };
    if let Ok(Some(p)) = tokio::time::timeout(Duration::from_secs(60), read).await { let _ = tx.send(p).await; }
}

/// The PNG as pixels, made by a program that can do nothing else (luma-borrow-picture).
async fn decoded(png: Vec<u8>) -> Option<Rgba> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    if png.is_empty() { return None; }
    let program = crate::dev("LUMA_BORROW_PICTURE").unwrap_or_else(|| "/usr/libexec/luma-borrow-picture".into());
    let mut c = tokio::process::Command::new(program).env_clear().stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::null()).kill_on_drop(true).spawn()
        .map_err(|e| log::error!("luma-borrow-picture: {e}")).ok()?;
    let (mut to, from) = (c.stdin.take()?, c.stdout.take()?);
    let work = async {
        let most = 8 + (wire::MAX_PICTURE_SIDE as u64).pow(2) * 4;
        let (mut out, mut from) = (Vec::new(), from.take(most));
        let (sent, got) = tokio::join!(async move { to.write_all(&png).await }, from.read_to_end(&mut out));
        sent.and(got).ok()?;
        let side = |at: usize| Some(u32::from_le_bytes(out.get(at..at + 4)?.try_into().ok()?)).filter(|v| (1..=wire::MAX_PICTURE_SIDE).contains(v));
        let (w, h) = (side(0)?, side(4)?);
        if out.len() != 8 + w as usize * h as usize * 4 { return None; }
        out.drain(..8);
        Some((w, h, out))
    };
    let p = tokio::time::timeout(Duration::from_secs(10), work).await.ok().flatten();
    if p.is_none() { log::warn!("a picture that can't be read"); }
    p
}

#[cfg(test)]
mod tests {
    use super::*;
    use wire::InputEvent as E;
    #[test]
    fn the_password_is_asked_for_once() {
        assert!(over(Problem::NeedPassword) == Problem::HostFailed, "two minutes later the box would come back");
        assert!(over(Problem::LockedOut) == Problem::LockedOut);
    }
    #[test]
    fn a_late_goodbye_takes_nothing_away() {
        let (one, two, mut h) = ([1; 16], [2; 16], In::default());
        assert!(h.passes(one, &E::Focus { window: 5 }) && h.passes(two, &E::Focus { window: 9 }));
        assert!(!h.passes(one, &E::Focus { window: 0 }), "it is in two already");
        assert!(h.passes(two, &E::Focus { window: 0 }) && !h.passes(two, &E::Focus { window: 0 }));
        assert!(h.passes(one, &E::Move { window: 5, x: 0, y: 0 }) && h.passes(two, &E::Move { window: 9, x: 0, y: 0 }));
        assert!(!h.passes(one, &E::Leave) && h.passes(two, &E::Leave) && h.passes(one, &E::Key { key: 1, down: false }));
    }
}
