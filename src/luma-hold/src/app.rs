//! The process of one app, or of one part of the desktop itself. Whatever goes wrong here, by itself or because the app wants it to, ends here:
//! the other apps have processes of their own. It connects to the desktop itself, so that for the desktop this process is the app:
//! when the desktop ends a window that does not answer, it ends this one.
use crate::client::*;
use crate::keys::{Ev, Feed};
use crate::talk::*;
use crate::who::{self, Who};
use crate::wire::{log, Conn, R};
use std::collections::VecDeque;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::rc::Rc;
use std::time::{Duration, Instant};

/// An app that stops reading is let go when this much waits for it, as a compositor does.
const BACKLOG: usize = 16 << 20;
/// Memory one app can make its process take.
const MEMORY: u64 = 512 << 20;
/// How long the keeper is waited for when it says whose turn it is.
const TURN: u128 = 300;

pub fn pf(fd: i32, ev: i16) -> libc::pollfd {
    libc::pollfd { fd, events: ev, revents: 0 }
}
fn waits(c: &Conn) -> i16 {
    if c.pending() {
        libc::POLLOUT
    } else {
        0
    }
}
/// The kernel's clock, the same for every process here. Never 0.
pub fn stamp(t: Instant) -> u64 {
    now64().saturating_sub(t.elapsed().as_millis() as u64).max(1)
}
pub fn now64() -> u64 {
    unsafe {
        let mut t: libc::timespec = std::mem::zeroed();
        libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut t);
        t.tv_sec as u64 * 1000 + t.tv_nsec as u64 / 1_000_000
    }
}
pub enum Dial {
    Is(OwnedFd),
    Busy,
    No,
}
/// `who`: the app this line is for, which the desktop reads from the name of the socket. Without a name it is a line of nobody knows whom.
fn connect(f: &OwnedFd, path: &str, who: Option<&str>) -> bool {
    unsafe {
        if who.is_some_and(|n| !who::bind(f.as_raw_fd(), n)) {
            log(format_args!("who it is can't be said: {}", std::io::Error::last_os_error()))
        }
        let mut a: libc::sockaddr_un = std::mem::zeroed();
        a.sun_family = libc::AF_UNIX as _;
        if path.len() >= a.sun_path.len() {
            return false;
        }
        for (d, s) in a.sun_path.iter_mut().zip(path.bytes()) {
            *d = s as _
        }
        libc::connect(f.as_raw_fd(), &a as *const _ as _, std::mem::size_of_val(&a) as _) == 0
    }
}
/// Never waits: a desktop that takes nobody in is asked again later.
pub fn dial(path: &str, who: Option<&str>) -> Dial {
    unsafe {
        let f = libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK, 0);
        if f < 0 {
            return Dial::No;
        }
        let f = OwnedFd::from_raw_fd(f);
        if connect(&f, path, who) {
            return Dial::Is(f);
        }
        let e = std::io::Error::last_os_error();
        if e.raw_os_error() == Some(libc::EAGAIN) {
            return Dial::Busy;
        }
        log(format_args!("connect {path}: {e}"));
        Dial::No
    }
}

/// A connection made by a process of its own, which then only waits until this one ends: a desktop that wants to end the app ends that.
fn trip(path: &str, who: Option<&str>) -> Option<(OwnedFd, OwnedFd)> {
    use std::os::unix::net::UnixStream;
    let (a, b) = UnixStream::pair().ok()?;
    let f = unsafe { OwnedFd::from_raw_fd(libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK, 0)) };
    fork(&[f.as_raw_fd(), b.as_raw_fd()], || {
        let mut c = [connect(&f, path, who) as u8];
        let _ = std::io::Write::write_all(&mut &b, &c);
        unsafe { libc::close(f.as_raw_fd()) };
        let _ = std::io::Read::read(&mut &b, &mut c);
    })?;
    drop(b);
    let mut c = [0];
    a.set_read_timeout(Some(Duration::from_millis(1000))).ok()?;
    (std::io::Read::read(&mut &a, &mut c).ok()? == 1 && c[0] == 1).then(|| (f, a.into()))
}
/// The line to the keeper, for a last word.
static LINE: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(-1);

/// A new process that keeps only the files named; it never returns from `f`.
pub fn fork(keep: &[i32], f: impl FnOnce()) -> Option<i32> {
    unsafe {
        let p = libc::fork();
        if p < 0 {
            log(format_args!("no process for an app: {}", std::io::Error::last_os_error()));
            return None;
        }
        if p > 0 {
            return Some(p);
        }
        let mut k = keep.to_vec();
        k.extend([0, 1, 2]);
        k.sort();
        let mut from = 0;
        for x in k.into_iter().chain([i32::MAX]) {
            if x > from && libc::syscall(libc::SYS_close_range, from, x - 1, 0) != 0 {
                for f in from..x.min(from + 4096) {
                    libc::close(f);
                }
            }
            from = x.saturating_add(1)
        }
        let mut s: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut s);
        libc::sigprocmask(libc::SIG_SETMASK, &s, std::ptr::null_mut());
        std::panic::set_hook(Box::new(|i| {
            log(format_args!("FAULT, only this app ends: {i}"));
            // the app hears it too and may still save what it has
            libc::send(
                LINE.load(std::sync::atomic::Ordering::Relaxed),
                &from::BYE as *const u8 as _,
                1,
                libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL,
            );
            libc::_exit(101)
        }));
        f();
        libc::_exit(0)
    }
}
pub fn call_it(name: &str) {
    let n = std::ffi::CString::new(format!("hold:{}", name.replace('\0', ""))).unwrap_or_default();
    // the keeper is spared when memory runs out; one that an app has made big is not
    let _ = std::fs::write("/proc/self/oom_score_adj", "0");
    unsafe {
        libc::prctl(libc::PR_SET_NAME, n.as_ptr());
        let m = libc::rlimit { rlim_cur: MEMORY as _, rlim_max: MEMORY as _ };
        libc::setrlimit(libc::RLIMIT_AS, &m);
    }
}

/// A part of the desktop itself (panel, wallpaper): joined to its own compositor directly and gone with it.
pub fn relay(mut k: Chan, app: OwnedFd, id: u64, pid: i32, who: Option<Who>, path: &str) {
    let name = comm(pid);
    call_it(&name);
    let t = Instant::now();
    let comp = loop {
        match dial(path, who.map(|w| w.name(false)).as_deref()) {
            Dial::Is(f) => break f,
            Dial::Busy if t.elapsed().as_secs() < 5 => std::thread::sleep(Duration::from_millis(10)),
            _ => return,
        }
    };
    log(format_args!("[shell {name}] connected pid {pid}"));
    let (mut a, mut c) = (Conn::new(app), Conn::new(comp));
    let mut busy = Instant::now();
    let pass = |a: &mut Conn, b: &mut Conn| {
        if !a.inb.is_empty() {
            b.push_raw(std::mem::take(&mut a.inb), std::mem::take(&mut a.infd))
        }
        b.flush()
    };
    loop {
        let mut p = [
            pf(k.fd.as_raw_fd(), libc::POLLIN | if k.pending() { libc::POLLOUT } else { 0 }),
            pf(a.raw(), if c.queued() < BACKLOG { libc::POLLIN } else { 0 } | waits(&a)),
            pf(c.raw(), libc::POLLIN | waits(&c)),
        ];
        if k.gone {
            p[0].fd = -1
        }
        unsafe { libc::poll(p.as_mut_ptr(), 3, -1) };
        k.flush();
        while let Some((kind, b, _)) = k.next() {
            match kind {
                to::ASK => {
                    let i = Info { relay: true, busy: busy.elapsed().as_millis() as u64, ..Default::default() };
                    k.say(from::INFO, i.write(W::new().n(Rd(&b).n().unwrap_or(0))), None);
                }
                to::HELLO => {
                    k.say(from::HELLO, W::new().n(id).n(pid as u64).s(name.as_bytes()).n(1).n(1), None);
                }
                to::END => return,
                _ => {}
            }
        }
        if p[1].revents & !libc::POLLOUT != 0 {
            a.read();
            busy = Instant::now()
        }
        if p[2].revents & !libc::POLLOUT != 0 {
            c.read()
        }
        pass(&mut a, &mut c);
        pass(&mut c, &mut a);
        if a.eof || c.eof || a.flood || c.flood || a.queued() > BACKLOG {
            log(format_args!("[shell {name}] closed"));
            return;
        }
    }
}

pub struct App {
    pub c: Client,
    pub sh: Shared,
    pub k: Chan,
    path: Option<(String, Instant)>, // the desktop to go to, and since when it is tried
    since: Option<Instant>,          // the change began
    wire: Option<OwnedFd>,           // the process that made the connection, for xwayland-satellite
    cut: Option<Instant>,            // when that was ended
}
impl App {
    pub fn new(k: Chan, fd: OwnedFd, id: u64, pid: i32, who: Option<Who>, sh: Shared, path: Option<String>) -> App {
        App { c: Client::new(id, fd, pid, who, &sh), sh, k, path: path.map(|p| (p, Instant::now())), since: None, wire: None, cut: None }
    }
    pub fn run(mut self) {
        call_it(&self.c.comm);
        self.c.many = self.c.comm.starts_with("xwayland-satell");
        LINE.store(self.k.fd.as_raw_fd(), std::sync::atomic::Ordering::Relaxed);
        log(format_args!("[{} {}] connected pid {}", self.c.id, self.c.comm, self.c.pid));
        while self.turn(-1) {}
        self.c.down.flush();
        self.k.say(from::BYE, W::new(), None);
        self.k.last_words();
        log(format_args!("[{} {}] closed{}", self.c.id, self.c.comm, if self.c.dead { "" } else { " by itself" }));
        unsafe { libc::_exit(0) } // what is left goes with the process
    }
    fn go(&mut self) {
        let Some((p, t)) = &self.path else { return };
        let who = self.c.who.map(|w| w.name(self.c.many));
        let how = if self.c.many {
            self.wire = None;
            trip(p, who.as_deref()).map(|(f, w)| {
                self.wire = Some(w);
                Dial::Is(f)
            })
        } else {
            None
        };
        match how.unwrap_or_else(|| dial(p, who.as_deref())) {
            Dial::Is(f) => {
                self.c.connect(f);
                if self.c.t_swap.is_none() {
                    self.sh.at = p.clone()
                }
            }
            Dial::Busy if t.elapsed().as_secs() < 5 => return,
            _ => {}
        }
        self.path = None
    }
    /// The desktop has ended "the program" that has the windows of all X11 apps. The person meant one: that one ends, the others get a new connection.
    fn ended(&mut self) {
        // some desktops still say which window it was
        if !self.cut.map(|t| t.elapsed().as_millis() > 60).unwrap_or(false) && self.c.hit.is_none() {
            return;
        }
        (self.cut, self.wire) = (None, None);
        if let Some((title, class)) = self.c.meant() {
            if !class.is_empty() {
                log(format_args!("[{} {}] one window's app is ended, the others stay", self.c.id, self.c.comm))
            }
            let at = std::path::Path::new(&self.sh.at).with_file_name("x11-end");
            if let Ok(mut s) = std::os::unix::net::UnixStream::connect(at) {
                let one = |s: &str| s.replace(['\t', '\n'], " ");
                let _ = s.set_write_timeout(Some(Duration::from_millis(100)));
                let _ = std::io::Write::write_all(&mut s, format!("{}\t{}\n", title.replace(['\t', '\n'], " "), one(&class)).as_bytes());
            }
        }
        self.sh.ordered = false;
        self.c.detach(&self.sh);
        self.c.old = None;
        self.path = Some((self.sh.at.clone(), Instant::now())).filter(|p| !p.0.is_empty());
        self.go()
    }
    /// How long nothing has to be done by itself.
    fn rest(&self) -> i32 {
        let (c, sh) = (&self.c, &self.sh);
        if self.path.is_some() || self.cut.is_some() || c.dismiss_at.is_some() || c.keeps {
            5
        } else if sh.feed.as_ref().map(|f| f.taken.is_some()).unwrap_or(false)
            || sh.until.is_some()
            || self.since.is_some()
            || c.replay_at.is_some()
            || c.maps_at.is_some()
        {
            20
        } else if sh.passing.is_some() || sh.feed.is_some() {
            100
        } else if sh.seen_at.is_some() || sh.taps.is_some() || !sh.told.is_empty() || !c.saving.is_empty() {
            2500
        } else {
            -1
        }
    }
    /// One round; false when it is over.
    pub fn turn(&mut self, most: i32) -> bool {
        let c = &self.c;
        // until the next desktop answers the app's requests wait in its socket; also while the compositor is behind
        let up = c.up.as_ref();
        let takes = c.ready && c.fence.is_none() && up.map(|u| u.queued() < BACKLOG).unwrap_or(true);
        let mut p = vec![
            pf(self.k.fd.as_raw_fd(), libc::POLLIN | if self.k.pending() { libc::POLLOUT } else { 0 }),
            pf(c.down.raw(), if takes { libc::POLLIN } else { 0 } | waits(&c.down)),
            match up {
                // while it waits for its turn there is nothing to read
                Some(u) => pf(u.raw(), if c.replay_at.is_some() { 0 } else { libc::POLLIN } | waits(u)),
                None => pf(-1, 0),
            },
            pf(c.fence.as_ref().map(|f| f.as_raw_fd()).unwrap_or(-1), libc::POLLIN),
        ];
        let w = p.len();
        p.push(pf(self.wire.as_ref().filter(|_| self.cut.is_none()).map(|w| w.as_raw_fd()).unwrap_or(-1), libc::POLLIN));
        p.extend(c.saving.iter().map(|s| pf(s.file.as_raw_fd(), libc::POLLIN)));
        if self.k.gone {
            p[0].fd = -1
        }
        let r = self.rest();
        let r = if most >= 0 && (r < 0 || most < r) { most } else { r };
        if unsafe { libc::poll(p.as_mut_ptr(), p.len() as _, r) } < 0 {
            return true;
        }
        crate::wire::late();
        self.k.flush();
        while let Some((kind, b, f)) = self.k.next() {
            if self.keeper(kind, &b, f).is_none() {
                return false;
            }
        }
        crate::wire::late();
        if self.path.is_some() {
            self.go()
        }
        let (c, sh) = (&mut self.c, &mut self.sh);
        let (d, u) = (p[1].revents, p[2].revents);
        if p[w].revents != 0 {
            self.cut = Some(Instant::now())
        }
        if d & libc::POLLIN != 0 {
            c.down.read();
        }
        if d & (libc::POLLHUP | libc::POLLERR) != 0 && d & libc::POLLIN == 0 {
            c.down.eof = true
        }
        if u & (libc::POLLIN | libc::POLLHUP) != 0 {
            if let Some(x) = &mut c.up {
                x.read()
            }
        }
        c.from_comp(sh);
        if p[3].revents != 0 && c.fence.is_some() {
            c.go_on(sh)
        } else {
            c.from_app(sh)
        }
        if c.up.as_ref().map(|u| u.eof).unwrap_or(false) {
            log(format_args!("[{} {}] compositor gone; holding", c.id, c.comm));
            sh.ordered = false;
            c.detach(sh);
            c.old = None;
        }
        self.ended();
        self.clocks();
        let (c, sh) = (&mut self.c, &mut self.sh);
        for (kind, w, f) in std::mem::take(&mut sh.out) {
            if !self.k.say(kind, w, f) {
                log(format_args!("[{} {}] the keeper does not listen", c.id, c.comm))
            }
        }
        c.down.flush();
        if let Some(u) = &mut c.up {
            u.flush()
        }
        if c.down.queued() > BACKLOG {
            log(format_args!("[{} {}] does not read any more: let go", c.id, c.comm));
            c.dead = true
        }
        // the keeper is gone for good, and the desktop too: nobody comes any more
        !(c.dead || c.down.eof || self.k.gone && c.up.is_none())
    }
    /// What comes with time.
    fn clocks(&mut self) {
        let ms = |t: &Option<Instant>| t.map(|t| t.elapsed().as_millis()).unwrap_or(0);
        if ms(&self.c.replay_at) > TURN {
            self.my_turn(0)
        }
        let (c, sh) = (&mut self.c, &mut self.sh);
        if ms(&c.maps_at) > TURN {
            c.map(sh)
        }
        c.tick(sh);
        c.pass_on();
        c.overdue(sh);
        if !c.saving.is_empty() {
            c.save_on(sh)
        }
        if self.since.is_some() {
            if c.ready && c.unmapped > 0 && c.only_menus() {
                if c.menus_at.get_or_insert_with(Instant::now).elapsed().as_millis() > 150 {
                    c.give_up_popups()
                }
            } else {
                c.menus_at = None
            }
            if c.t_mapped.is_some() && !c.said_mapped {
                c.said_mapped = true;
                sh.out.push((from::MAPPED, W::new(), None))
            }
            if c.said_mapped || ms(&self.since) > 4500 {
                self.since = None
            }
        }
    }
    fn my_turn(&mut self, stage: u64) {
        let (c, sh) = (&mut self.c, &mut self.sh);
        if stage == 0 {
            if c.replay_at.take().is_some() {
                c.replay(sh);
                c.screens(sh);
                c.from_comp(sh)
            }
        } else {
            c.map(sh)
        }
        if let Some(u) = &mut c.up {
            u.flush()
        }
        sh.out.push((from::DID, W::new().n(stage), None))
    }
    /// A word of the keeper. None: the end.
    fn keeper(&mut self, kind: u8, b: &[u8], f: Option<OwnedFd>) -> Option<()> {
        let mut r = Rd(b);
        let (c, sh) = (&mut self.c, &mut self.sh);
        match kind {
            to::END => return None,
            to::JOIN => {
                if let Some(p) = r.text() {
                    if c.up.is_none() {
                        self.path = Some((p, Instant::now()));
                        self.go()
                    }
                }
            }
            to::ASK => {
                let (n, how) = (r.n().unwrap_or(0), r.n().unwrap_or(0));
                if how != 0 {
                    // what the desktop has said until now counts
                    if let Some(u) = &mut self.c.up {
                        u.read()
                    }
                    self.c.from_comp(&mut self.sh)
                }
                if how == ask::TAPS {
                    self.c.taps(&mut self.sh)
                }
                let i = self.info();
                if how == ask::SWAP {
                    // and from now on nothing: the answer is final
                    self.sh.passing = Some(Instant::now());
                    self.sh.arrived = None
                }
                self.k.say(from::INFO, i.write(W::new().n(n)), None);
            }
            to::HELLO => {
                let w = W::new().n(c.id).n(c.pid as u64).s(c.comm.as_bytes()).n(0).n((c.up.is_some() || self.path.is_some()) as u64);
                let w = (0..2).fold(w, |w, k| w.n(sh.sel[k].gen).n(c.owns[k].0).l(&c.owns[k].1, |w, m| w.s(m)));
                let who = c.who.map(|w| (w.id, w.given.is_some() as u64)).unwrap_or_default();
                self.k.say(from::HELLO, w.n(std::process::id() as u64).n(who.0).n(who.1), None);
                // a new keeper: what the one before had begun with the keys nobody ends; the app that has them tells the others
                if sh.feed.is_some() {
                    c.end_feed(sh)
                } else if sh.passing.is_some() && sh.arrived.is_none() {
                    sh.arrived = Some(Instant::now())
                }
            }
            to::CHANGE => {
                self.change(&mut r);
            }
            to::KEY => {
                if let (Some(t), Some(k), Some(v)) = (r.n(), r.n(), r.n()) {
                    c.stream(sh, (t as u32, k as u32, v as u32))
                }
            }
            to::KEYS_END => c.end_feed(sh),
            to::KEYS_ASKED => c.asked(sh),
            to::KEYS_UNTIL => c.until(sh, r.n().unwrap_or(0) as u32),
            to::KEYS_OVER => {
                let t = r.n().unwrap_or(0) as u32;
                c.over(sh, t, r.l(|r| Some((r.n()? as u32, r.n()? as u32, r.n()? as u32))).unwrap_or_default())
            }
            to::ARM => {
                sh.arrived = Some(Instant::now());
                if let (Some(f), Some(a), Some(b)) = (&mut sh.feed, c.typed_into(), c.given()) {
                    if Rc::ptr_eq(&a, &b) {
                        f.agree()
                    }
                }
            }
            to::SELECTION => {
                let (Some(k), Some(gen), Some(foreign), Some(is)) = (r.n(), r.n(), r.n(), r.n()) else { return Some(()) };
                let Some(mimes) = r.l(|r| r.s()) else { return Some(()) };
                if let Some(s) = sh.sel.get_mut(k as usize) {
                    *s = Selection { is: is != 0, foreign: foreign != 0, mimes, gen };
                    c.give_selection(sh)
                }
            }
            to::PASTE => {
                if let (Some(o), Some(m), Some(f)) = (r.n(), r.s(), f) {
                    c.source_ev(o, "send", &[R::S(Some(m)), R::F(Rc::new(f))])
                }
            }
            to::CANCEL => c.source_ev(r.n().unwrap_or(0), "cancelled", &[]),
            to::DROP_OLD => {
                c.old = None;
                // a gallery that did not close is an app like the others now
                if std::mem::take(&mut sh.stays) {
                    sh.ordered = false;
                    c.detach(sh);
                    c.old = None;
                    self.path = r.text().filter(|p| !p.is_empty()).map(|p| (p, Instant::now()));
                    self.go()
                }
            }
            to::GPU => sh.gpu = f.map(std::fs::File::from),
            to::DEBUG => sh.debug = r.n() == Some(1),
            to::RECORD => sh.record = r.text().filter(|p| !p.is_empty()),
            to::TURN => self.my_turn(r.n().unwrap_or(0)),
            _ => {}
        }
        Some(())
    }
    /// The desktops change: path | flags | the last key the desktop before delivered to anybody, and all of that moment | texts after it | locks
    fn change(&mut self, r: &mut Rd) -> Option<()> {
        let (c, sh) = (&mut self.c, &mut self.sh);
        let path = r.text()?;
        let f = r.n()?;
        let keys = r.l(|r| Some((r.n()? as u32, r.n()? as u32, r.n()? as u32)))?;
        let (mark, texts) = (r.n()? as u32, r.n()? as u32);
        let locks = (r.n()? as u32, r.n()? as u32);
        let is = |b: u64| f & b != 0;
        c.from_comp(sh);
        c.from_app(sh);
        sh.epoch += 1;
        sh.arrived = None;
        sh.until = None;
        // a change after a change: what the app had from the stream the next desktop may still bring
        if let Some(f) = sh.feed.take() {
            sh.seen = f.seen;
            sh.seen_at = Some(Instant::now());
            c.pressed = f.down
        }
        sh.tiles = is(change::TILES);
        sh.leaving = is(change::LEAVING);
        sh.stays = is(change::STAYS);
        sh.ordered = is(change::ORDERED);
        sh.new = false;
        sh.passing = is(change::PASSING).then(Instant::now);
        if sh.passing.is_none() {
            sh.taps = None
        }
        c.desk.clear();
        sh.locks = locks;
        if is(change::TAKES_OVER) {
            c.take_over(sh)
        }
        if is(change::FEED) {
            c.taps(sh);
            let mut f = Feed::new(mark, texts, &keys.into(), std::mem::take(&mut c.pressed), now());
            f.repeat = c.repeat;
            f.said = c.mods;
            f.waiting = c.waiting.clone();
            f.seen = std::mem::take(&mut sh.seen);
            sh.seen_at = None;
            c.said_mods = None;
            sh.feed = Some(f)
        }
        if sh.stays {
            return Some(());
        }
        self.path = None;
        c.detach(sh);
        sh.at = path.clone();
        c.foresee(sh);
        c.down.flush();
        self.since = Some(Instant::now());
        Some(())
    }
    fn info(&self) -> Info {
        let c = &self.c;
        let (t, g) = (c.typed_into(), c.given());
        let used = c.used_last();
        Info {
            relay: false,
            busy: 0,
            focus_at: c.focus_at.map(stamp).unwrap_or(0),
            agreed: matches!((&t, &g), (Some(a), Some(b)) if Rc::ptr_eq(a, b)),
            given: g.map(|w| c.named(&w)).unwrap_or_default(),
            typed: t.map(|w| c.named(&w)).unwrap_or_default(),
            in_use: [c.in_use(0), c.in_use(1)],
            used: used.map(|u| (stamp(u.0), u.1)),
            apps: c.apps(),
            keys: {
                let end = |l: &VecDeque<Ev>| l.iter().skip(l.len().saturating_sub(64)).copied().collect::<Vec<_>>();
                [end(self.sh.feed.as_ref().map(|f| &f.seen).unwrap_or(&self.sh.seen)), end(&self.sh.told)].concat()
            },
            had: self.sh.feed.as_ref().map(|f| f.end()).or(self.sh.seen.back().map(|k| k.0)),
            came: self.sh.came,
            told_at: if self.sh.feed.is_some() { Some(now()) } else { self.sh.told_at },
            locks: self.sh.locks,
            objects: c.live.len() as u64,
            ready: c.ready,
            unmapped: c.unmapped as u64,
            behind: c.behind() as u64,
            asked: c.asked_at.map(|t| t.elapsed().as_millis() as u64),
            late: c.late(),
            windows: c.windows(),
        }
    }
}
pub mod change {
    pub const TILES: u64 = 1;
    pub const LEAVING: u64 = 2;
    pub const STAYS: u64 = 4;
    pub const PASSING: u64 = 8;
    pub const FEED: u64 = 16;
    pub const TAKES_OVER: u64 = 32;
    pub const ORDERED: u64 = 64;
}
