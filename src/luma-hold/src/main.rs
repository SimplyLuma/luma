//! luma-hold: keeps the apps' Wayland connections while desktops come and go.
//! This is the keeper. It owns the sockets, hears the controller, knows whose the clipboard is, and has a process of its own for every app (app.rs):
//! what goes wrong with one app ends in that process. The keeper itself holds no app: when it ends, by a fault or to go on as a newer program,
//! the service manager keeps the lines to those processes (FDSTORE), the next keeper finds them again and the apps notice nothing.
//! Started by the controller with its sockets passed in (LISTEN_FDS: "app", "ctl"), or for tests: luma-hold APP_SOCKET CONTROL_SOCKET [COMPOSITOR_SOCKET]
//! control: "swap PATH" | "listen" + socket | "shell EXE..." | "drop-old" | "renew" | "status" | "debug 0|1" | "record DIR"
mod app;
mod client;
mod keys;
mod proto;
mod record;
mod sync;
mod talk;
#[cfg(test)]
mod tests;
mod who;
mod wire;
mod x11;
use app::{change, pf};
use client::*;
use keys::{forget, last, later, note, Ev};
use std::collections::{BTreeMap, HashSet, VecDeque};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::fs::FileExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::rc::Rc;
use std::time::Instant;
use talk::*;
use wire::{log, Conn};

/// What apps are always promised, whatever desktop runs. Missing pieces are answered here.
const PROMISED: &[(&str, u32)] = &[
    ("wl_compositor", 6),
    ("wl_shm", 1),
    ("wl_subcompositor", 1),
    ("wl_output", 4),
    ("wl_seat", 8),
    ("wl_data_device_manager", 3),
    ("xdg_wm_base", 6),
    ("zxdg_decoration_manager_v1", 1),
    ("wp_viewporter", 1),
    ("wp_fractional_scale_manager_v1", 1),
    ("wp_cursor_shape_manager_v1", 1),
    ("zwp_linux_dmabuf_v1", 4),
    ("zwp_text_input_manager_v3", 1),
    ("xdg_activation_v1", 1),
    ("zwp_idle_inhibit_manager_v1", 1),
    ("wp_presentation", 1),
    ("zwp_relative_pointer_manager_v1", 1),
    ("zwp_pointer_constraints_v1", 1),
    ("zwp_pointer_gestures_v1", 3),
    ("zwp_primary_selection_device_manager_v1", 1),
    ("wp_single_pixel_buffer_manager_v1", 1),
    ("zxdg_output_manager_v1", 3),
    ("wp_content_type_manager_v1", 1),
    ("wp_tearing_control_manager_v1", 1),
    ("xdg_wm_dialog_v1", 1),
    ("xdg_toplevel_icon_manager_v1", 1),
    ("xdg_toplevel_tag_manager_v1", 1),
    ("zwp_keyboard_shortcuts_inhibit_manager_v1", 1),
    ("xdg_system_bell_v1", 1),
];
/// What an app hears of only where the desktop has it: left out here, it would be gone for everybody on the hold. In a desktop that lacks one of them its
/// requests end here (see `stub`), and an app that came before the desktop had it is told as soon as it does.
/// Not in this list although Prairie has them: colours (a desktop ends an app that asks for what it can't do), fifo.
pub const OFFERED: &[(&str, u32)] = &[
    ("luma_window_capture_manager_v1", 1),
    ("luma_window_shape_manager_v1", 1),
    ("ext_background_effect_manager_v1", 1),
    ("zxdg_exporter_v2", 1),
    ("zxdg_importer_v2", 1),
    ("xdg_toplevel_drag_manager_v1", 1),
    ("wp_pointer_warp_v1", 1),
    ("zwlr_layer_shell_v1", 5),
    ("gtk_shell1", 7),
    ("zwp_tablet_manager_v2", 2),
];
/// The exit code that asks to be started again at once, as the program that is installed now.
const AGAIN: i32 = 75;
/// How long an app's process may take to answer: one that hangs is left out, the others don't wait for it. The one with the keyboard gets more
/// time, or a busy computer would cost it its keys, unless it stands still.
const ANSWER: u128 = 250;
const PATIENCE: u128 = 1500;
/// New connections in one round, and pastes of what a closed app has copied that may run at once.
const TURN: usize = 32;
const PASTES: usize = 32;
/// So often a part of a desktop may connect within a second.
const OFTEN: u32 = 8;
/// Connections of one program, and of all.
const EACH: usize = 200;
const ALL: usize = 3000;
/// The service manager starts the keeper again when it hears nothing for longer than WatchdogSec.
const ALIVE: u64 = 10_000;

struct Ctl {
    id: u64,
    c: Conn,
    /// It has sent keys: when it goes, nobody reads them any more.
    keys: bool,
    /// Its keys go nowhere: the desktop has the keyboard.
    deaf: bool,
}
/// The process of one app.
struct Kid {
    k: Chan,
    pid: i32,
    comm: String,
    relay: bool,
    /// Known to the service manager.
    stored: bool,
    moving: bool,
    mapped: Option<Instant>,
    /// It said that it ends.
    bye: bool,
    /// The app itself, and whether the service channel asked for this connection in its name.
    who: Option<(OwnedFd, bool)>,
    /// The hold's process for it.
    own: i32,
    /// It had the keyboard when it last said something.
    used: bool,
}
enum What {
    /// A change is about to begin: no process keeps a letter down.
    Taps,
    Swap(Vec<String>),
    Focus(i32),
    Behind,
    Status,
    Quiet,
}
struct Question {
    n: u64,
    ctl: u64,
    what: What,
    left: HashSet<u64>,
    got: BTreeMap<u64, Info>,
    since: Instant,
}
/// Whose turn it is: windows come back in the order in which they were used, though every app has a process of its own.
struct Turns {
    order: Vec<u64>,
    waiting: Vec<u64>,
    now: Option<(u64, Instant)>,
    since: Instant,
}
impl Turns {
    fn new(order: Vec<u64>) -> Turns {
        Turns { order, waiting: vec![], now: None, since: Instant::now() }
    }
    fn did(&mut self, id: u64) {
        if self.now.map(|n| n.0 == id).unwrap_or(false) {
            self.now = None
        }
        self.order.retain(|x| *x != id);
        self.waiting.retain(|x| *x != id);
        self.since = Instant::now()
    }
    fn next(&mut self, patient: bool) -> Option<u64> {
        if self.waiting.is_empty() || self.now.map(|n| n.1.elapsed().as_millis() < 100).unwrap_or(false) {
            return None;
        }
        let first = self.order.first().copied();
        let id = match first {
            Some(f) if self.waiting.contains(&f) => f,
            Some(_) if patient || self.since.elapsed().as_millis() < 60 => return None, // it is on its way
            _ => self.order.iter().find(|x| self.waiting.contains(x)).copied().unwrap_or(self.waiting[0]),
        };
        // who was before it and is not ready has lost its place, and is not waited for again
        let k = self.order.iter().position(|x| *x == id).map(|k| k + 1).unwrap_or(0);
        self.order.drain(..k);
        self.waiting.retain(|x| *x != id);
        self.now = Some((id, Instant::now()));
        self.since = Instant::now();
        Some(id)
    }
}
struct Move {
    ctl: u64,
    since: Instant,
    turns: [Turns; 2],
    last: Option<u64>,
}
/// The app that has the keys, and the last one sent to it; when it was asked to end that.
struct Feeding {
    id: u64,
    last: u32,
    ends: Option<Instant>,
}
#[derive(Default)]
struct Clip {
    owner: Option<(u64, u64)>,
    foreign: bool,
    mimes: Vec<Vec<u8>>,
    saved: Vec<(Vec<u8>, Rc<OwnedFd>)>,
    gen: u64,
}
struct Keeper {
    sh: Option<Shared>,
    kids: BTreeMap<u64, Kid>,
    ctls: Vec<Ctl>,
    listen: Vec<(UnixListener, Option<String>)>,
    desks: Vec<String>,
    target: Option<String>,
    shell: Vec<(u64, u64)>,
    next: u64,
    asked: Vec<Question>,
    count: u64,
    moving: Option<Move>,
    feed: Option<Feeding>,
    early: VecDeque<(u32, u32, u32)>,
    clip: [Clip; 2],
    leaving: Option<(i32, Instant)>,
    staying: Option<u64>,
    /// For the tests: with LUMA_HOLD_STEPS every window waits for a "step" before it shows itself, so that the desktop has seen the one before.
    steps: Option<usize>,
    kept: bool,
    leave: bool,
    pause: Option<Instant>,
    state: Option<std::fs::File>,
    writes: u64,
    /// Apps the desktop ended, and since when.
    ended: Vec<((OwnedFd, bool), i32, Instant)>,
    pastes: Vec<i32>,
    /// Parts of a desktop that connect all the time: since when and how often, and those that wait for it.
    often: std::collections::HashMap<i32, (Instant, u32)>,
    later: Vec<(Instant, usize, UnixStream, i32)>,
}

fn peer(s: &UnixStream) -> (i32, u32) {
    let mut c = libc::ucred { pid: 0, uid: u32::MAX, gid: 0 };
    let mut l = std::mem::size_of_val(&c) as u32;
    unsafe { libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, &mut c as *mut _ as _, &mut l) };
    (c.pid, c.uid)
}
/// Programs that belong to the desktop itself, as files: a sandbox can show another file under the same name, and paths differ between mount namespaces.
fn programs(l: &str) -> Vec<(u64, u64)> {
    use std::os::unix::fs::MetadataExt;
    let id = |p: &str| std::fs::metadata(p).ok().map(|m| (m.dev(), m.ino()));
    let mut v = vec![];
    let mut not = vec![];
    for w in l.split_whitespace() {
        if let Some(n) = w.strip_prefix('!') {
            not.extend(id(n))
        } else if let Some((d, n)) = w.strip_suffix('*').and_then(|p| p.rsplit_once('/')) {
            for e in std::fs::read_dir(d).into_iter().flatten().flatten() {
                if e.file_name().to_string_lossy().starts_with(n) {
                    v.extend(id(&e.path().to_string_lossy()))
                }
            }
        } else {
            v.extend(id(w))
        }
    }
    v.retain(|x| !not.contains(x));
    v
}
fn is_shell(pid: i32, l: &[(u64, u64)]) -> bool {
    use std::os::unix::fs::MetadataExt;
    std::fs::metadata(format!("/proc/{pid}/exe")).map(|m| l.contains(&(m.dev(), m.ino()))).unwrap_or(false)
}
/// All processes of the Flatpak this one belongs to: they have one group, which the service manager made for them.
fn instance(pid: i32) -> Vec<OwnedFd> {
    let group = |p: i32| {
        let g = std::fs::read_to_string(format!("/proc/{p}/cgroup")).ok()?;
        g.lines().find_map(|l| l.strip_prefix("0::")).map(String::from)
    };
    let Some(g) = group(pid).filter(|g| g.rsplit('/').next().is_some_and(|l| l.starts_with("app-flatpak-") && l.ends_with(".scope"))) else { return vec![] };
    let all = std::fs::read_to_string(format!("/sys/fs/cgroup{g}/cgroup.procs")).unwrap_or_default();
    let one = |p: i32| who::process(p).filter(|_| p > 1 && group(p).as_ref() == Some(&g));
    all.lines().filter_map(|p| one(p.parse().ok()?)).collect()
}
/// The desktop ended a line of an app that hangs: does the app end with it? `flatpak`: how many processes were found for one that the channel spoke for.
/// All the windows of such a one have the number of the same proxy, so another line with that number is no sign that somebody still answers there.
fn ends(flatpak: usize, another_line: bool) -> bool {
    flatpak > 0 || !another_line
}
fn listener(f: OwnedFd) -> UnixListener {
    let l = UnixListener::from(f);
    let _ = l.set_nonblocking(true);
    l
}
const SYNC: &str = "wp_linux_drm_syncobj_manager_v1";
/// Apps may say when a picture is finished: promised once a graphics card is known that can tell. A desktop that does not know it gets the pictures when they are.
fn promise_sync(sh: &mut Shared) {
    if !sh.globals.iter().any(|g| g.iface == SYNC) {
        sh.globals.push(Global { iface: SYNC, ver: 1, index: 0, gone: false })
    }
}
fn shared() -> Shared {
    Shared {
        protos: proto::Protos::load(),
        globals: PROMISED.iter().chain(OFFERED).map(|(n, v)| Global { iface: n, ver: *v, index: 0, gone: false }).collect(),
        epoch: 1,
        sel: Default::default(),
        out: vec![],
        debug: false,
        record: None,
        feed: None,
        passing: None,
        arrived: None,
        told: Default::default(),
        told_at: None,
        came: None,
        seen: Default::default(),
        seen_at: None,
        taps: None,
        until: None,
        new: false,
        locks: (0, 0),
        tiles: false,
        gpu: None,
        at: String::new(),
        stays: false,
        leaving: false,
        ordered: false,
    }
}
/// This program is newer than the apps' processes and speaks another way: it goes on as the program they still are.
fn as_before() {
    use std::os::unix::process::CommandExt;
    let at = std::fs::read_to_string("/proc/self/cgroup").unwrap_or_default();
    let at = at.trim().strip_prefix("0::").unwrap_or("/none").to_string();
    let l = std::fs::read_to_string(format!("/sys/fs/cgroup{at}/cgroup.procs")).unwrap_or_default();
    let n = |f: &str| unsafe { libc::fcntl(f.parse().unwrap_or(-1), libc::F_SETFD, 0) };
    let me = std::process::id().to_string();
    let ours = |p: &&str| {
        let e = std::fs::read_link(format!("/proc/{p}/exe")).unwrap_or_default();
        e.file_name().map(|n| n.to_string_lossy().starts_with("luma-hold")).unwrap_or(false)
    };
    let Some(p) = l.lines().filter(|p| *p != me).find(ours) else { return log(format_args!("the apps' processes speak another way")) };
    (3..3 + std::env::var("LISTEN_FDS").ok().and_then(|n| n.parse().ok()).unwrap_or(0)).for_each(|f: i32| {
        n(&f.to_string());
    });
    log(format_args!("newer than the apps' processes: goes on as the program they are"));
    let e = std::process::Command::new(format!("/proc/{p}/exe")).args(std::env::args().skip(1)).exec();
    log(format_args!("which can't be started: {e}"))
}
/// Does this process stand still (stopped, or being looked at)?
fn still(p: i32) -> bool {
    let s = std::fs::read_to_string(format!("/proc/{p}/stat")).unwrap_or_default();
    s.rsplit(") ").next().map(|r| r.starts_with(['T', 't', 'Z'])).unwrap_or(true)
}
/// What is pasted when the app it was copied in is gone. A process of its own, so that nobody waits for a slow reader.
fn serve(from: &OwnedFd, to: OwnedFd) -> Option<i32> {
    app::fork(&[from.as_raw_fd(), to.as_raw_fd()], || {
        unsafe { libc::alarm(30) };
        let f = std::fs::File::from(from.try_clone().unwrap());
        let mut b = [0u8; 65536];
        let mut at = 0u64;
        while let Ok(n) = f.read_at(&mut b, at) {
            if n == 0 {
                break;
            }
            let mut p = pf(to.as_raw_fd(), libc::POLLOUT);
            unsafe { libc::poll(&mut p, 1, 30000) };
            let w = unsafe { libc::write(to.as_raw_fd(), b.as_ptr() as _, n) };
            if w > 0 {
                at += w as u64
            } else if std::io::Error::last_os_error().raw_os_error() != Some(libc::EAGAIN) {
                break;
            }
        }
    })
}

impl Keeper {
    fn new(sh: Shared) -> Keeper {
        Keeper {
            sh: Some(sh),
            kids: BTreeMap::new(),
            ctls: vec![],
            listen: vec![],
            desks: vec![],
            target: None,
            shell: vec![],
            next: 0,
            asked: vec![],
            count: 0,
            moving: None,
            feed: None,
            early: VecDeque::new(),
            clip: Default::default(),
            leaving: None,
            staying: None,
            steps: std::env::var_os("LUMA_HOLD_STEPS").map(|_| 0),
            kept: false,
            leave: false,
            pause: None,
            state: None,
            writes: 0,
            ended: vec![],
            pastes: vec![],
            often: Default::default(),
            later: vec![],
        }
    }
    fn sh(&mut self) -> &mut Shared {
        self.sh.as_mut().unwrap()
    }
    // ---- what the next keeper has to know ----
    /// Written twice in turn, with a number behind it: one that ends in the middle of writing leaves the one before.
    fn note(&mut self) {
        let Some(f) = &self.state else { return };
        self.writes += 1;
        let w = W::new().n(self.next).s(self.target.as_deref().unwrap_or("").as_bytes());
        let w = w.l(&self.shell, |w, s| w.n(s.0).n(s.1)).l(&self.desks, |w, d| w.s(d.as_bytes()));
        let at = (self.writes % 2) << 20;
        let b = W::new().s(&w.n(FORMAT).0).n(self.writes).0;
        if b.len() > 1 << 20 || f.write_all_at(&b, at).is_err() {
            log(format_args!("the state is not written"))
        }
    }
    fn recall(&mut self, f: std::fs::File) {
        let mut best = None;
        for k in 0..2u64 {
            let mut b = vec![0; 1 << 20];
            let n = f.read_at(&mut b, k << 20).unwrap_or(0);
            let mut r = Rd(&b[..n]);
            let (Some(s), Some(w)) = (r.s(), r.n()) else { continue };
            if w > 0 && best.as_ref().map(|b: &(u64, Vec<u8>)| b.0 < w).unwrap_or(true) {
                best = Some((w, s))
            }
        }
        self.state = Some(f);
        let Some((w, s)) = best else { return };
        let mut r = Rd(&s);
        let format = (|| {
            let _ = (r.n()?, r.text()?, r.l(|r| Some((r.n()?, r.n()?)))?, r.l(|r| r.text())?);
            r.n()
        })();
        if format.unwrap_or(1) != FORMAT {
            as_before()
        }
        self.writes = w;
        let mut r = Rd(&s);
        let mut read = || Some((r.n()?, r.text()?, r.l(|r| Some((r.n()?, r.n()?)))?, r.l(|r| r.text())?));
        if let Some((n, t, p, d)) = read() {
            self.next = n;
            self.target = Some(t).filter(|t| !t.is_empty());
            self.shell = p;
            self.desks = d;
            self.kept = true
        }
    }
    fn sockets(&mut self, av: &[String]) -> UnixListener {
        let mut ctl = None;
        if let (Ok(n), Ok(names)) = (std::env::var("LISTEN_FDS"), std::env::var("LISTEN_FDNAMES")) {
            let mut at: Vec<(usize, UnixListener)> = vec![];
            let mut lines = vec![];
            for (i, name) in names.split(':').take(n.parse().unwrap_or(0)).enumerate() {
                let f = unsafe {
                    libc::fcntl(3 + i as i32, libc::F_SETFD, libc::FD_CLOEXEC);
                    OwnedFd::from_raw_fd(3 + i as i32)
                };
                match name {
                    "ctl" => ctl = Some(listener(f)),
                    "state" => self.recall(f.into()),
                    "line" => lines.push(f),
                    "gpu" => {
                        self.gpu(f, true);
                    }
                    _ => match name.strip_prefix("at-").and_then(|k| k.parse().ok()) {
                        Some(k) => at.push((k, listener(f))),
                        None => self.listen.push((listener(f), None)),
                    },
                }
            }
            for (k, l) in at {
                let d = self.desks.get(k).cloned().filter(|d| !d.is_empty());
                self.listen.push((l, d))
            }
            if !lines.is_empty() {
                self.kept = true;
                log(format_args!("goes on with {} apps", lines.len()))
            }
            // who they are they say themselves; until then they have a number above all others
            for (k, f) in lines.into_iter().enumerate() {
                let kid = Kid {
                    k: Chan::new(f),
                    pid: 0,
                    comm: String::new(),
                    relay: false,
                    stored: true,
                    moving: false,
                    mapped: None,
                    bye: false,
                    who: None,
                    own: 0,
                    used: false,
                };
                let id = u64::MAX - k as u64;
                self.kids.insert(id, kid);
                self.say(id, to::HELLO, W::new(), None)
            }
        } else if av.len() > 2 {
            let b = |p: &str| {
                let _ = std::fs::remove_file(p);
                let l = UnixListener::bind(p).unwrap();
                l.set_nonblocking(true).unwrap();
                l
            };
            self.listen.push((b(&av[1]), None));
            ctl = Some(b(&av[2]));
            self.target = av.get(3).cloned()
        }
        if self.state.is_none() {
            let m = unsafe { libc::memfd_create(c"luma-hold".as_ptr(), libc::MFD_CLOEXEC) };
            if m >= 0 {
                let f = unsafe { OwnedFd::from_raw_fd(m) };
                tell("FDSTORE=1\nFDNAME=state\nFDPOLL=0", Some(f.as_raw_fd()));
                self.state = Some(f.into())
            }
            self.note()
        }
        ctl.expect("no control socket")
    }
    fn gpu(&mut self, f: OwnedFd, stored: bool) -> bool {
        let able = sync::able_fd(&f) && std::env::var("LUMA_HOLD_SYNC").as_deref() != Ok("0");
        if !stored {
            tell("FDSTOREREMOVE=1\nFDNAME=gpu", None);
            tell("FDSTORE=1\nFDNAME=gpu\nFDPOLL=0", Some(f.as_raw_fd()));
            if let Ok(f) = f.try_clone() {
                let f = Rc::new(f);
                for id in self.ids() {
                    self.say(id, to::GPU, W::new(), Some(f.clone()))
                }
            }
        }
        let sh = self.sh();
        sh.gpu = Some(f.into());
        if able {
            promise_sync(sh)
        }
        able
    }

    // ---- the apps' processes ----
    fn ids(&self) -> Vec<u64> {
        self.kids.keys().copied().collect()
    }
    fn say(&mut self, id: u64, kind: u8, w: W, f: Option<Rc<OwnedFd>>) {
        if let Some(k) = self.kids.get_mut(&id) {
            if !k.k.say(kind, w, f) {
                log(format_args!("[{id} {}] does not listen", k.comm))
            }
        }
    }
    fn all(&mut self, kind: u8, w: impl Fn() -> W) {
        for id in self.ids() {
            self.say(id, kind, w(), None)
        }
    }
    fn join(&mut self, id: u64) {
        if let Some(t) = self.target.clone() {
            self.say(id, to::JOIN, W::new().s(t.as_bytes()), None)
        }
    }
    fn accept(&mut self, l: usize) {
        let mut n = 0;
        while let Some(Ok((s, _))) = (n < TURN).then(|| self.listen[l].0.accept()).map(|r| {
            r.inspect_err(|e| {
                if e.kind() != std::io::ErrorKind::WouldBlock {
                    log(format_args!("no app can be taken in: {e}"));
                    self.pause = Some(Instant::now())
                }
            })
        }) {
            n += 1;
            let (pid, uid) = peer(&s);
            let me = unsafe { libc::getuid() };
            if uid != me && uid != 0 || s.set_nonblocking(true).is_err() {
                continue;
            }
            // a part of a desktop that is gone may come again and again without a pause; an answer that comes late is one it waits for
            let relay = is_shell(pid, &self.shell);
            let old = self.often.get(&pid).filter(|o| o.0.elapsed().as_secs() < 1).copied();
            let (since, n) = old.unwrap_or((Instant::now(), 0));
            if relay {
                self.often.insert(pid, (since, n + 1));
                if n >= OFTEN {
                    if self.later.len() < 256 {
                        self.later.push((Instant::now(), l, s, pid))
                    }
                    continue;
                }
            }
            self.take_in(l, s, pid)
        }
    }
    fn late_ones(&mut self) {
        self.often.retain(|_, o| o.0.elapsed().as_secs() < 1);
        while self.later.first().map(|w| w.0.elapsed().as_secs() >= 1).unwrap_or(false) {
            let (_, l, s, pid) = self.later.remove(0);
            self.take_in(l, s, pid)
        }
    }
    fn take_in(&mut self, l: usize, s: UnixStream, pid: i32) {
        if self.kids.len() >= ALL || self.kids.values().filter(|k| k.pid == pid).count() >= EACH {
            log(format_args!("too many connections: pid {pid} is turned away"));
            return;
        }
        let relay = is_shell(pid, &self.shell);
        // a connection the service channel asked for belongs to the app it asked for
        let who = who::Who::of(&s, client::unconfined);
        let pid = who.map(|w| w.pid).unwrap_or(pid);
        let own = self.listen[l].1.clone().filter(|p| std::path::Path::new(p).exists());
        let path = if relay { own.or(self.target.clone()) } else { self.target.clone() };
        if relay && !path.as_ref().map(|p| !matches!(app::dial(p, None), app::Dial::No)).unwrap_or(false) {
            return; // its desktop is gone
        }
        let Ok((a, b)) = Chan::pair() else { return };
        self.next += 1;
        let id = self.next;
        let comm = comm(pid);
        let gpu = self.sh().gpu.as_ref().map(|g| g.as_raw_fd()).unwrap_or(0);
        let keep = [s.as_raw_fd(), b.fd.as_raw_fd(), gpu];
        // what the clipboard holds
        for k in 0..2 {
            let c = &self.clip[k];
            self.sh.as_mut().unwrap().sel[k] =
                Selection { is: c.owner.is_some() || !c.saved.is_empty(), foreign: c.foreign, mimes: c.mimes.clone(), gen: c.gen }
        }
        let passing = self.feed.is_some().then(Instant::now);
        self.sh().new = passing.is_some();
        self.sh().passing = passing;
        let (sh, early) = (&mut self.sh, &mut self.early);
        let done = app::fork(&keep, || {
            early.iter_mut().for_each(|k| *k = (0, 0, 0));
            if relay {
                app::relay(b, s.into(), id, pid, who, &path.unwrap_or_default())
            } else {
                app::App::new(b, s.into(), id, pid, who, sh.take().unwrap(), path).run()
            }
        });
        if done.is_none() {
            return;
        }
        let who = who.and_then(|w| Some((w.process()?, w.given.is_some())));
        self.kids.insert(
            id,
            Kid {
                k: a,
                pid,
                comm,
                relay,
                stored: relay,
                moving: false,
                mapped: None,
                bye: false,
                who,
                own: done.unwrap_or(0),
                used: false,
            },
        );
        self.note();
        self.store()
    }
    /// The service manager keeps the lines; when an app's process ends it forgets its line by itself.
    fn store(&mut self) {
        for k in self.kids.values_mut().filter(|k| !k.stored) {
            if !tell("FDSTORE=1\nFDNAME=line", Some(k.k.fd.as_raw_fd())) {
                break;
            }
            k.stored = true
        }
    }
    fn heard(&mut self, id: u64) {
        while let Some((kind, b, f)) = self.kids.get_mut(&id).and_then(|k| k.k.next()) {
            let mut r = Rd(&b);
            if kind == from::HELLO {
                self.hello(id, &mut r);
                if !self.kids.contains_key(&id) {
                    return; // it has its own number now
                }
            } else if self.word(id, kind, &mut r, f).is_none() {
                log(format_args!("[{id}] says {kind}, which can't be understood"))
            }
        }
    }
    fn hello(&mut self, was: u64, r: &mut Rd) -> Option<()> {
        let (id, pid, comm, relay, joined) = (r.n()?, r.n()? as i32, r.text()?, r.n()? != 0, r.n()? != 0);
        if self.kids.contains_key(&id) && id != was {
            return None;
        }
        let mut k = self.kids.remove(&was)?;
        (k.pid, k.comm, k.relay, k.who) = (pid, comm, relay, None);
        self.kids.insert(id, k);
        self.next = self.next.max(id);
        if !joined {
            self.join(id)
        }
        for c in 0..2 {
            let (gen, own, mimes) = (r.n()?, r.n()?, r.l(|r| r.s())?);
            let c = &mut self.clip[c];
            c.gen = c.gen.max(gen);
            if own != 0 {
                c.owner = Some((id, own));
                c.mimes = mimes
            }
        }
        if let (Some(p), Some(k)) = (r.n(), self.kids.get_mut(&id)) {
            k.own = p as i32;
            // the process of that number may be another by now
            if let (Some(id), Some(given)) = (r.n(), r.n()) {
                k.who = who::Who { pid, id, given: None }.process().map(|f| (f, given != 0))
            }
        }
        self.heard(id);
        Some(())
    }
    fn word(&mut self, id: u64, kind: u8, r: &mut Rd, f: Option<OwnedFd>) -> Option<()> {
        match kind {
            from::INFO => {
                let n = r.n()?;
                let i = Info::read(r)?;
                if let Some(k) = self.kids.get_mut(&id) {
                    k.used = i.in_use[0].is_some()
                }
                if let Some(q) = self.asked.iter_mut().find(|q| q.n == n) {
                    if q.left.remove(&id) {
                        q.got.insert(id, i);
                    }
                }
            }
            from::BYE => self.kids.get_mut(&id)?.bye = true,
            from::WANT => {
                let s = r.n()? as usize;
                match &mut self.moving {
                    Some(m) => m.turns.get_mut(s)?.waiting.push(id),
                    None => self.say(id, to::TURN, W::new().n(s as u64), None),
                }
            }
            from::DID => {
                let s = r.n()? as usize;
                if let Some(m) = &mut self.moving {
                    m.turns.get_mut(s)?.did(id)
                }
            }
            from::MAPPED => {
                self.kids.get_mut(&id)?.mapped = Some(Instant::now());
            }
            from::COPIED => {
                let (k, o, mimes) = (r.n()? as usize, r.n()?, r.l(|r| r.s())?);
                self.clip.get(k)?;
                self.disown(k);
                let c = &mut self.clip[k];
                *c = Clip { owner: (o != 0).then_some((id, o)), foreign: false, mimes, saved: vec![], gen: c.gen + 1 };
                self.announce(k)
            }
            from::FOREIGN => {
                let k = r.n()? as usize;
                self.clip.get(k)?;
                self.disown(k);
                let c = &mut self.clip[k];
                *c = Clip { foreign: true, gen: c.gen + 1, ..Default::default() };
                self.announce(k)
            }
            from::WANTS => {
                let (k, gen, mime) = (r.n()? as usize, r.n()?, r.s()?);
                let (c, f) = (self.clip.get(k)?, f?);
                if c.gen != gen {
                    return Some(());
                }
                match c.owner {
                    Some((o, n)) => self.say(o, to::PASTE, W::new().n(n).s(&mime), Some(Rc::new(f))),
                    None => {
                        if let Some(s) = c.saved.iter().find(|s| s.0 == mime) {
                            // one that takes no more than it is given ends after 30 seconds
                            self.pastes.retain(|p| unsafe { libc::kill(*p, 0) } == 0);
                            if self.pastes.len() < PASTES {
                                self.pastes.extend(serve(&s.1, f))
                            }
                        }
                    }
                }
            }
            from::SAVED => {
                let (o, mime) = (r.n()?, r.s()?);
                let c = &mut self.clip[0];
                if c.owner == Some((id, o)) && c.saved.len() < 4 {
                    c.saved.push((mime, Rc::new(f?)))
                }
            }
            from::GIVES_UP => {
                let (k, o) = (r.n()? as usize, r.n()?);
                if self.clip.get(k)?.owner == Some((id, o)) {
                    self.inherit(k)
                }
            }
            // from the app that had the keys: up to there. From another: the person has clicked there, then
            from::ASKS => {
                if let Some(f) = self.feed.as_ref().filter(|f| f.id != id && f.ends.is_none()) {
                    self.say(f.id, to::KEYS_ASKED, W::new(), None)
                }
            }
            from::STOP_KEYS => {
                let t = r.n()?;
                let kept = r.l(|r| Some((r.n()? as u32, r.n()? as u32, r.n()? as u32)))?;
                match &self.feed {
                    Some(f) if f.id != id => self.say(f.id, to::KEYS_UNTIL, W::new().n(t), None),
                    // asked to end at once: the screen is locked, and what waited is for nobody
                    Some(f) if f.ends.is_some() => self.feed_over(Some(id), t as u32, &[]),
                    _ => self.feed_over(Some(id), t as u32, &kept),
                }
            }
            _ => return None,
        }
        Some(())
    }
    fn disown(&mut self, k: usize) {
        if let Some((c, o)) = self.clip[k].owner.take() {
            self.say(c, to::CANCEL, W::new().n(o), None)
        }
    }
    fn announce(&mut self, k: usize) {
        for id in self.ids() {
            let c = &self.clip[k];
            let is = c.owner.is_some() || !c.saved.is_empty();
            let w = W::new().n(k as u64).n(c.gen).n(c.foreign as u64).n(is as u64).l(&c.mimes, |w, m| w.s(m));
            self.say(id, to::SELECTION, w, None)
        }
    }
    fn bury(&mut self) {
        let dead: Vec<u64> = self.kids.iter().filter(|k| k.1.k.gone).map(|k| *k.0).collect();
        for id in dead {
            if let Some(Kid { bye: false, relay: false, who: Some(w), pid, comm, .. }) = self.kids.remove(&id) {
                log(format_args!("[{id} {comm}] was ended"));
                self.ended.push((w, pid, Instant::now()))
            }
            for q in &mut self.asked {
                q.left.remove(&id);
            }
            if let Some(m) = &mut self.moving {
                m.turns.iter_mut().for_each(|t| t.did(id));
                if m.last == Some(id) {
                    m.last = None
                }
            }
            if self.staying == Some(id) {
                self.staying = None
            }
            if self.feed.as_ref().map(|f| f.id == id).unwrap_or(false) {
                // the window that got the keys is gone: the desktop decides
                let t = self.feed.as_ref().map(|f| f.last).unwrap_or(0);
                self.feed_over(Some(id), t, &[])
            }
            for k in 0..2 {
                if self.clip[k].owner.map(|o| o.0 == id).unwrap_or(false) {
                    self.inherit(k)
                }
            }
        }
    }
    /// The app something was copied in is gone: what was read of it in time stays.
    fn inherit(&mut self, k: usize) {
        let c = &mut self.clip[k];
        c.owner = None;
        c.mimes = c.saved.iter().map(|s| s.0.clone()).collect();
        c.gen += 1;
        self.announce(k)
    }
    /// The desktop ended what it took for the app. One that hangs would go on without a window: it is ended for real, after a moment to do it by itself.
    fn finish(&mut self) {
        let kids = &self.kids;
        self.ended.retain(|(f, pid, t)| {
            if t.elapsed().as_millis() < 1500 {
                return true;
            }
            // who asked the channel for a connection may do so for another process of the app: a Flatpak's D-Bus proxy for the app itself
            let all = if f.1 { instance(*pid) } else { vec![] };
            // what was read by the number was about that process only if it still lives
            let all = if who::id_of(&f.0).is_some() { all } else { vec![] };
            if ends(all.len(), kids.values().any(|k| k.pid == *pid)) {
                for f in all.iter().chain([&f.0]) {
                    unsafe { libc::syscall(libc::SYS_pidfd_send_signal, f.as_raw_fd(), libc::SIGKILL, 0, 0) };
                }
            }
            false
        })
    }
    /// The app that has the keys ends that, and says up to which one it had them.
    fn feed_ends(&mut self) {
        self.early.clear();
        if let Some(f) = self.feed.as_mut().filter(|f| f.ends.is_none()) {
            f.ends = Some(Instant::now());
            let id = f.id;
            self.say(id, to::KEYS_END, W::new(), None)
        }
    }
    /// The keyboard is the desktop's again; what it delivered after that key counts, wherever it did.
    fn feed_over(&mut self, id: Option<u64>, t: u32, kept: &[Ev]) {
        self.early.clear();
        self.feed = None;
        for c in self.ctls.iter_mut().filter(|c| c.keys) {
            c.deaf = true;
            c.c.eof = true // so that the controller stops reading
        }
        for i in self.ids().into_iter().filter(|i| Some(*i) != id) {
            let w = W::new().n(t as u64).l(kept, |w, k| w.n(k.0 as u64).n(k.1 as u64).n(k.2 as u64));
            self.say(i, to::KEYS_OVER, w, None)
        }
    }

    // ---- the controller ----
    fn answer(&mut self, ctl: u64, s: String) {
        if let Some(c) = self.ctls.iter_mut().find(|c| c.id == ctl) {
            c.c.push((s + "\n").into_bytes(), vec![]);
            c.c.flush()
        }
    }
    fn ask(&mut self, ctl: u64, what: What) {
        self.count += 1;
        let n = self.count;
        let left: HashSet<u64> = self.ids().into_iter().collect();
        self.asked.push(Question { n, ctl, what, left, got: BTreeMap::new(), since: Instant::now() });
        let how = match self.asked.last().map(|q| &q.what) {
            Some(What::Taps) => ask::TAPS,
            Some(What::Swap(w)) if w.iter().any(|w| w == "keys") => ask::SWAP,
            _ => 0,
        };
        self.all(to::ASK, || W::new().n(n).n(how))
    }
    fn control(&mut self, i: usize) {
        self.ctls[i].c.read();
        let id = self.ctls[i].id;
        while let Some(e) = self.ctls[i].c.inb.iter().position(|c| *c == b'\n') {
            let line = String::from_utf8_lossy(&self.ctls[i].c.inb.drain(..=e).collect::<Vec<_>>()).trim().to_string();
            if let Some(a) = self.line(i, id, &line) {
                self.answer(id, a)
            }
        }
        if self.ctls[i].c.inb.len() > 65536 || self.ctls[i].c.flood {
            self.ctls[i].c.eof = true
        }
    }
    fn line(&mut self, i: usize, id: u64, line: &str) -> Option<String> {
        let mut w = line.split_whitespace();
        let ok = || Some("ok".to_string());
        match (w.next(), w.next()) {
            (Some("swap"), Some(path)) => {
                if matches!(app::dial(path, None), app::Dial::No) {
                    return Some(format!("error {path}: nobody is there"));
                }
                self.ask(id, What::Swap(std::iter::once(path).chain(w).map(String::from).collect()));
                None
            }
            (Some("key"), Some(t)) => {
                let n: Vec<u32> = std::iter::once(t).chain(w).filter_map(|x| x.parse().ok()).collect();
                self.ctls[i].keys = true;
                if n.len() != 3 || self.ctls[i].deaf {
                    return None;
                }
                match &mut self.feed {
                    Some(f) => {
                        if n[2] < 2 && n[1] < keys::HAND {
                            f.last = n[0]
                        }
                        let f = f.id;
                        self.say(f, to::KEY, W::new().n(n[0] as u64).n(n[1] as u64).n(n[2] as u64), None)
                    }
                    None => note(&mut self.early, (n[0], n[1], n[2])),
                }
                None
            }
            // the controller is about to take the screen away from the desktop
            (Some("keys-begin"), _) => {
                self.ask(id, What::Taps);
                None
            }
            // the keyboard is wanted elsewhere, a lock for example
            (Some("keys-end" | "keys-over"), _) => {
                self.feed_ends();
                ok()
            }
            (Some("focus"), not) => {
                self.ask(id, What::Focus(not.and_then(|n| n.parse().ok()).unwrap_or(0)));
                None
            }
            (Some("step"), _) => {
                self.steps = self.steps.map(|n| n + 1);
                ok()
            }
            (Some("behind"), _) => {
                self.ask(id, What::Behind);
                None
            }
            (Some("quiet"), _) => {
                self.ask(id, What::Quiet);
                None
            }
            (Some("status"), _) => {
                self.ask(id, What::Status);
                None
            }
            (Some("format"), _) => Some(format!("{FORMAT:x}\nok")),
            (Some("where"), _) => Some(format!("{}\nok", self.target.as_deref().unwrap_or(""))),
            (Some("drop-old"), _) => {
                let t = self.target.clone().unwrap_or_default();
                self.staying = None;
                self.all(to::DROP_OLD, || W::new().s(t.as_bytes()));
                ok()
            }
            (Some("listen"), d) => match self.ctls[i].c.infd.pop_front() {
                Some(f) => {
                    let k = self.desks.len();
                    tell(&format!("FDSTORE=1\nFDNAME=at-{k}\nFDPOLL=0"), Some(f.as_raw_fd()));
                    self.desks.push(d.unwrap_or("").into());
                    self.listen.push((listener(f), d.map(String::from)));
                    self.note();
                    ok()
                }
                None => Some("error no socket".into()),
            },
            (Some("shell"), _) => {
                self.shell = programs(line[5..].trim());
                self.note();
                Some(format!("{}\nok", self.shell.len()))
            }
            (Some("gpu"), _) => match self.ctls[i].c.infd.pop_front() {
                Some(f) => Some(format!("{}ok", if self.gpu(f, false) { "sync " } else { "" })),
                None => Some("error no file".into()),
            }, // the hold itself can open no device
            (Some("renew"), _) => {
                if self.feed.is_some() || self.moving.is_some() || self.kids.values().any(|k| !k.stored) {
                    Some("error busy".into())
                } else {
                    self.leave = true;
                    ok()
                }
            }
            (Some("kept"), _) => Some(if self.kept { "kept\nok" } else { "new\nok" }.into()),
            (Some("debug"), v) => {
                let v = v == Some("1");
                self.sh().debug = v;
                self.all(to::DEBUG, || W::new().n(v as u64));
                ok()
            }
            (Some("record"), v) => {
                self.sh().record = v.map(String::from);
                self.all(to::RECORD, || W::new().s(v.unwrap_or("").as_bytes()));
                ok()
            }
            _ => Some("error unknown".into()),
        }
    }
    fn enough(&self, q: &Question) -> bool {
        let t = q.since.elapsed().as_millis();
        q.left.is_empty()
            || t > PATIENCE * 3
            || t > PATIENCE && !q.left.iter().filter_map(|i| self.kids.get(i)).any(|k| k.used && !still(k.own))
            || t > ANSWER
                && !q.left.iter().filter_map(|i| self.kids.get(i)).any(|k| match q.what {
                    What::Taps => !still(k.own),
                    What::Swap(_) => k.used && !still(k.own),
                    _ => false,
                })
    }
    /// Everybody has answered, or has had the time to.
    fn answers(&mut self) {
        while let Some(k) = self.asked.iter().position(|q| self.enough(q)) {
            let q = self.asked.remove(k);
            for id in &q.left {
                log(format_args!("[{id} {}] does not answer", self.kids.get(id).map(|k| k.comm.as_str()).unwrap_or("")))
            }
            let (ctl, got) = (q.ctl, &q.got);
            let apps = || got.iter().filter(|g| !g.1.relay);
            let s = match q.what {
                What::Taps => "ok".to_string(),
                What::Swap(w) => {
                    self.swap(ctl, &w, &q.got);
                    continue;
                }
                What::Quiet => {
                    let r = || got.values().filter(|g| g.relay);
                    format!("{} {}\nok", r().count(), r().map(|r| r.busy).min().unwrap_or(0))
                } // is the desktop itself still drawing?
                What::Behind => {
                    let n: u64 = apps().map(|g| g.1.behind).sum();
                    let ago = apps().filter_map(|g| g.1.asked).min().unwrap_or(9999);
                    format!("{n} {ago}\n") + &apps().map(|g| g.1.late.as_str()).collect::<String>() + "ok"
                } // windows not yet as the desktop wants them, and how long ago it wanted something
                What::Status => {
                    let mut s = String::new();
                    for (id, g) in apps() {
                        let Some(k) = self.kids.get(id) else { continue };
                        s += &format!("{id} pid={} {} objects={} ready={} waiting={}\n", k.pid, k.comm, g.objects, g.ready, g.unmapped)
                    }
                    for id in &q.left {
                        let Some(k) = self.kids.get(id) else { continue };
                        s += &format!("{id} pid={} {} does-not-answer\n", k.pid, k.comm)
                    }
                    s += &apps().map(|g| g.1.windows.as_str()).collect::<String>();
                    for k in got.iter().filter(|g| g.1.relay).filter_map(|g| self.kids.get(g.0)) {
                        s += &format!("shell {}\n", k.comm)
                    }
                    s + "ok"
                }
                // the window with the keyboard, the window under the pointer
                What::Focus(not) => {
                    let kids = &self.kids;
                    let others = || {
                        apps().filter(|g| kids.get(g.0).map(|k| k.pid != not).unwrap_or(false) && !(not < 0 && Some(*g.0) == self.staying))
                    };
                    let f = |k: usize| {
                        others()
                            .filter_map(|g| g.1.in_use[k].clone().map(|t| (g.1.focus_at, t)))
                            .max_by_key(|x| x.0)
                            .map(|x| x.1)
                            .unwrap_or_default()
                    };
                    let first = if not == 0 {
                        f(0)
                    } else {
                        others().filter_map(|g| g.1.used.clone()).max_by_key(|x| x.0).map(|x| x.1).unwrap_or_default()
                    };
                    let agreed = apps().any(|g| Some(*g.0) != self.staying && g.1.agreed);
                    let name = |f: fn(&Info) -> &String| apps().map(|g| f(g.1).clone()).find(|s| !s.is_empty());
                    let how = if agreed {
                        "agreed".to_string()
                    } else {
                        format!("- the desktop gave it to {:?}, it belongs to {:?}", name(|i| &i.given), name(|i| &i.typed))
                    };
                    format!("{first}\n{}\n{how}\nok", f(1))
                }
            };
            self.answer(ctl, s)
        }
    }
    fn swap(&mut self, ctl: u64, w: &[String], got: &BTreeMap<u64, Info>) {
        let path = &w[0];
        let has = |s: &str| w[1..].iter().any(|x| x == s);
        let after = |s: &str| w[1..].iter().find_map(|x| x.strip_prefix(s));
        self.target = Some(path.clone());
        self.note();
        let apps: Vec<u64> = self.kids.iter().filter(|k| !k.1.relay).map(|k| *k.0).collect();
        let pid = |k: &Keeper, id: u64| k.kids.get(&id).map(|k| k.pid).unwrap_or(0);
        let info = |id: &u64| got.get(id);
        self.leaving = after("without=").and_then(|p| p.parse().ok()).map(|p| (p, Instant::now()));
        // "staying=app:ID" or a process: the gallery the change was asked in stays in the desktop before, on the screen, until it closes
        self.staying = after("staying=").and_then(|w| match w.strip_prefix("app:") {
            Some(a) => apps
                .iter()
                .filter(|i| info(i).map(|g| g.apps.iter().any(|x| x == a)).unwrap_or(false))
                .max_by_key(|i| info(i).map(|g| g.focus_at))
                .copied(),
            None => apps.iter().find(|i| w.parse() == Ok(pid(self, **i))).copied(),
        });
        let gallery = self.leaving.map(|l| l.0).or(self.staying.map(|s| pid(self, s)));
        let used = |i: &&u64| info(i).and_then(|g| g.used.as_ref()).map(|u| u.0);
        let next = gallery.and_then(|p| apps.iter().filter(|i| pid(self, **i) != p && used(i).is_some()).max_by_key(used).copied());
        self.feed = None;
        let to_feed = if !has("keys") {
            None
        } else if gallery.is_some() && next.is_some() {
            next
        } else {
            let typed = |i: &&u64| info(i).map(|g| !g.typed.is_empty()).unwrap_or(false);
            apps.iter().filter(typed).max_by_key(|i| info(i).map(|g| g.focus_at)).copied()
        };
        let locks = got.values().max_by_key(|g| g.focus_at).map(|g| g.locks).unwrap_or((0, 0));
        // the last key the desktop before has told anybody; or, when it has given the keyboard to somebody else and no key since then, that moment
        let now = app::now64() as u32;
        let late = |a: Option<u32>, b: Option<u32>| match (a, b) {
            (Some(a), Some(b)) => Some(if later(b, a) { b } else { a }),
            (a, b) => a.or(b),
        };
        let young = |t: &u32| now.wrapping_sub(*t) < keys::KEYS;
        let told = |g: &Info| last(&g.keys.iter().copied().collect());
        let key = got.values().fold(None, |a, g| late(a, late(told(g).0, g.had).filter(young)));
        let newest = |f: fn(&Info) -> Option<u32>| got.values().filter_map(f).filter(young).reduce(|a, b| if later(b, a) { b } else { a });
        let (came, at) = (newest(|g| g.came), newest(|g| g.told_at));
        let elsewhere = came.filter(|c| at.map(|a| later(*c, a)).unwrap_or(true));
        let mark = elsewhere.or(key).unwrap_or(now.wrapping_sub(keys::KEYS));
        let after = |k: &&Ev| elsewhere.map(|c| !later(c, k.0)).unwrap_or(true);
        let texts = to_feed
            .and_then(|i| got.get(&i))
            .map(|g| g.keys.iter().rev().take_while(|k| k.1 == keys::TEXT).filter(after).count())
            .unwrap_or(0);
        let keys: Vec<Ev> = got.values().flat_map(|g| g.keys.iter().copied()).filter(|k| k.0 == mark).take(64).collect();
        let mut order = apps.clone();
        order.sort_by_key(|i| info(i).map(|g| g.focus_at));
        if has("largest") {
            order.reverse()
        } // where windows share the screen the first one gets the most of it: the one in use
        let stays = self.staying;
        for id in &apps {
            let mut f = change::ORDERED;
            for (is, b) in [
                (has("tiles"), change::TILES),
                (self.leaving.is_some(), change::LEAVING),
                (Some(*id) == stays, change::STAYS),
                (to_feed.is_some(), change::PASSING),
                (Some(*id) == to_feed, change::FEED),
                (Some(*id) == next, change::TAKES_OVER),
            ] {
                if is {
                    f |= b
                }
            }
            let k: &[_] = if Some(*id) == to_feed { &keys } else { &[] };
            let w = W::new().s(path.as_bytes()).n(f).l(k, |w, k| w.n(k.0 as u64).n(k.1 as u64).n(k.2 as u64));
            let w = w.n(mark as u64).n(texts as u64);
            self.say(*id, to::CHANGE, w.n(locks.0 as u64).n(locks.1 as u64), None);
            if let Some(k) = self.kids.get_mut(id) {
                k.mapped = None;
                k.moving = Some(*id) != stays
            }
        }
        if let Some(f) = to_feed {
            log(format_args!("the keys go to [{f}], the desktop's last one was {} ms ago", now.wrapping_sub(mark) as i32));
            self.feed = Some(Feeding { id: f, last: mark, ends: None });
            for (t, k, v) in std::mem::take(&mut self.early) {
                if let Some(f) = self.feed.as_mut().filter(|_| v < 2 && k < keys::HAND) {
                    f.last = t
                }
                self.say(f, to::KEY, W::new().n(t as u64).n(k as u64).n(v as u64), None)
            }
        } else {
            self.early.clear()
        }
        order.retain(|i| Some(*i) != stays && self.leaving.map(|l| l.0 != pid(self, *i)).unwrap_or(true));
        let shown: Vec<u64> = order.iter().filter(|i| info(i).map(|g| g.windows.contains(" shown ")).unwrap_or(false)).copied().collect();
        // the app in use comes last, on top, where nobody puts it there
        let last = if has("together") || order.len() < 2 { None } else { order.last().copied() };
        for id in &order {
            if Some(*id) != last {
                self.join(*id)
            }
        }
        if let Some(m) = self.moving.take() {
            self.answer(m.ctl, "error another change".into())
        }
        self.moving = Some(Move { ctl, since: Instant::now(), turns: [Turns::new(order), Turns::new(shown)], last })
    }
    /// A change goes on: whose turn it is, and whether all are there.
    fn moves(&mut self) {
        if let Some((p, t)) = self.leaving {
            if t.elapsed().as_millis() > 1500 {
                self.leaving = None;
                let l: Vec<u64> = self.kids.iter().filter(|k| k.1.pid == p).map(|k| *k.0).collect();
                for id in l {
                    self.join(id)
                }
            }
        } // it stayed after all
        let Some(m) = &mut self.moving else { return };
        let mut go = vec![];
        for (s, t) in m.turns.iter_mut().enumerate() {
            let steps = self.steps.as_mut().filter(|_| s == 1);
            if steps.as_ref().is_some_and(|n| **n == 0) {
                continue;
            }
            if let Some(id) = t.next(steps.is_some()) {
                steps.into_iter().for_each(|n| *n -= 1);
                go.push((id, s as u64))
            }
        }
        let (ctl, since) = (m.ctl, m.since);
        let gone = self.leaving.map(|l| l.0).unwrap_or(-1);
        let left: Vec<u64> =
            self.kids.iter().filter(|(_, k)| !k.relay && k.moving && k.mapped.is_none() && k.pid != gone).map(|k| *k.0).collect();
        let last = m.last.filter(|l| left.iter().all(|x| x == l) || since.elapsed().as_millis() > 600);
        if last.is_some() {
            m.last = None
        }
        for (id, s) in go {
            self.say(id, to::TURN, W::new().n(s), None)
        }
        if let Some(l) = last {
            self.join(l)
        }
        if left.is_empty() || since.elapsed().as_millis() > 4000 {
            let ms = |t: Instant| t.saturating_duration_since(since).as_secs_f64() * 1e3;
            let each: Vec<String> =
                self.kids.values().filter(|k| k.moving).filter_map(|k| k.mapped.map(|t| format!("{}={:.0}ms", k.comm, ms(t)))).collect();
            let late: Vec<&str> = left.iter().filter_map(|i| self.kids.get(i)).map(|k| k.comm.as_str()).collect();
            let n = self.kids.values().filter(|k| !k.relay).count();
            let s = format!("swapped clients={n} ms={:.1} left={late:?} {}", ms(Instant::now()), each.join(" "));
            // who still waits for its turn doesn't any more
            let rest: Vec<(u64, u64)> = self
                .moving
                .take()
                .map(|m| m.turns.iter().enumerate().flat_map(|(s, t)| t.waiting.iter().map(move |i| (*i, s as u64))).collect())
                .unwrap_or_default();
            for (id, s) in rest {
                self.say(id, to::TURN, W::new().n(s), None)
            }
            self.kids.values_mut().for_each(|k| k.moving = false);
            self.all(to::ARM, W::new);
            self.answer(ctl, s)
        }
    }
    /// One round. `sig`: the wish to end.
    fn round(&mut self, ctl: &UnixListener, sig: i32, alive: &mut u64) {
        let mut p = vec![pf(ctl.as_raw_fd(), libc::POLLIN), pf(sig, libc::POLLIN)];
        if self.pause.map(|t| t.elapsed().as_millis() > 200).unwrap_or(false) {
            self.pause = None
        }
        for l in &self.listen {
            p.push(pf(if self.pause.is_some() { -1 } else { l.0.as_raw_fd() }, libc::POLLIN))
        }
        let k0 = p.len();
        let ids = self.ids();
        for id in &ids {
            let k = &self.kids[id].k;
            p.push(pf(k.fd.as_raw_fd(), libc::POLLIN | if k.pending() { libc::POLLOUT } else { 0 }))
        }
        let c0 = p.len();
        for c in &self.ctls {
            p.push(pf(c.c.raw(), libc::POLLIN | if c.c.pending() { libc::POLLOUT } else { 0 }))
        }
        let c1 = self.ctls.len();
        let wait = if self.moving.is_some() {
            5
        } else if !self.asked.is_empty()
            || self.leaving.is_some()
            || self.pause.is_some()
            || !self.later.is_empty()
            || !self.ended.is_empty()
            || self.kids.values().any(|k| !k.stored)
        {
            50
        } else if !self.early.is_empty() {
            1000
        } else {
            i32::MAX
        };
        let dog = std::env::var_os("WATCHDOG_USEC").is_some();
        let rest = (*alive + ALIVE).saturating_sub(app::now64()) as i32;
        let wait = if dog { wait.min(rest) } else { wait };
        if unsafe { libc::poll(p.as_mut_ptr(), p.len() as _, if wait == i32::MAX { -1 } else { wait }) } < 0 {
            return;
        }
        if dog && app::now64() >= *alive + ALIVE {
            *alive = app::now64();
            tell("WATCHDOG=1", None);
        }
        if p[1].revents != 0 {
            log(format_args!("ends, as it was asked to"));
            self.all(to::END, W::new);
            std::process::exit(0)
        }
        for (k, id) in ids.iter().enumerate() {
            if p[k0 + k].revents != 0 {
                if let Some(k) = self.kids.get_mut(id) {
                    k.k.flush()
                }
                self.heard(*id)
            }
        }
        for i in 0..c1 {
            if p[c0 + i].revents & !libc::POLLOUT != 0 {
                self.control(i)
            }
            self.ctls[i].c.flush()
        }
        wire::late();
        self.bury();
        self.finish();
        let n = self.ctls.iter().filter(|c| c.c.eof && c.keys && !c.deaf).count();
        self.ctls.retain(|c| !c.c.eof);
        if n > 0 && !self.ctls.iter().any(|c| c.keys && !c.deaf) {
            // the controller is gone in the middle of a change: the desktop has the keyboard, or nobody would
            self.feed_ends()
        }
        forget(&mut self.early, app::now64() as u32);
        if let Some((id, t)) =
            self.feed.as_ref().filter(|f| f.ends.map(|t| t.elapsed().as_secs() >= 2).unwrap_or(false)).map(|f| (f.id, f.last))
        {
            self.feed_over(Some(id), t, &[])
        }
        self.answers();
        self.moves();
        self.late_ones();
        for l in 0..k0 - 2 {
            if p[2 + l].revents != 0 {
                self.accept(l)
            }
        }
        if p[0].revents != 0 {
            while let Ok((s, _)) = ctl.accept() {
                let u = peer(&s).1;
                if (u == unsafe { libc::getuid() } || u == 0) && s.set_nonblocking(true).is_ok() && self.ctls.len() < 64 {
                    self.count += 1;
                    self.ctls.push(Ctl { id: self.count, c: Conn::new(s.into()), keys: false, deaf: false })
                }
            }
        }
        self.store();
        if std::mem::take(&mut self.leave) {
            log(format_args!("goes on as the program that is installed now, {} apps", self.kids.len()));
            std::process::exit(AGAIN)
        }
    }
}

fn main() {
    let av: Vec<String> = std::env::args().collect();
    if av.get(1).map(|a| a == "--format").unwrap_or(false) {
        println!("{FORMAT:x}");
        return;
    }
    if av.get(1).map(|a| a == "--end-x11").unwrap_or(false) {
        x11::end_one();
        return;
    }
    std::panic::set_hook(Box::new(|i| log(format_args!("FAULT of the keeper, the apps go on: {i}"))));
    let sig = unsafe {
        libc::umask(0o077);
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::signal(libc::SIGCHLD, libc::SIG_IGN); // nobody has to be waited for
        let mut r: libc::rlimit = std::mem::zeroed();
        libc::getrlimit(libc::RLIMIT_NOFILE, &mut r);
        r.rlim_cur = r.rlim_max;
        libc::setrlimit(libc::RLIMIT_NOFILE, &r);
        // its memory has what was typed and the titles of windows
        libc::setrlimit(libc::RLIMIT_CORE, &libc::rlimit { rlim_cur: 0, rlim_max: 0 });
        let mut s: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut s);
        libc::sigaddset(&mut s, libc::SIGTERM);
        libc::sigaddset(&mut s, libc::SIGINT);
        libc::sigprocmask(libc::SIG_BLOCK, &s, std::ptr::null_mut());
        libc::signalfd(-1, &s, libc::SFD_CLOEXEC | libc::SFD_NONBLOCK)
    };
    let mut sh = shared();
    sh.debug = std::env::var("LUMA_HOLD_DEBUG").map(|v| v == "1").unwrap_or(false);
    sh.record = std::env::var("LUMA_HOLD_RECORD").ok().filter(|r| !r.is_empty());
    let mut k = Keeper::new(sh);
    if let Some(g) = sync::open() {
        k.gpu(g.into(), false);
    }
    let ctl = k.sockets(&av);
    let mut alive = 0;
    loop {
        k.round(&ctl, sig, &mut alive)
    }
}
