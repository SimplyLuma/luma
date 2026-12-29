//! luma-hold: keeps the apps' Wayland connections while desktops come and go.
//! Started by the controller with its sockets passed in (LISTEN_FDS: "app", "ctl"), or for tests: luma-hold APP_SOCKET CONTROL_SOCKET [COMPOSITOR_SOCKET]
//! control: "swap PATH" | "listen" + socket | "shell EXE..." | "drop-old" | "renew" | "status" | "debug 0|1" | "record DIR"
mod client;
mod proto;
mod record;
mod renew;
mod sync;
mod wire;
use client::*;
use std::io::Write;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::{UnixListener, UnixStream};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::time::Instant;
use wire::{Conn, R};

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
/// An app that stops reading is let go when this much waits for it, as a compositor does.
const BACKLOG: usize = 16 << 20;

struct Ctl {
    c: Conn,
    wait: Option<Instant>,
    keys: bool,
}
impl Ctl {
    fn say(&mut self, s: String) {
        self.c.push((s + "\n").into_bytes(), vec![]);
        self.c.flush()
    }
}
/// A part of the desktop itself (panel, wallpaper): joined to its own compositor directly and gone with it.
struct Relay {
    app: Conn,
    comp: Conn,
    comm: String,
    busy: Instant,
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
fn dial(path: &str) -> Option<OwnedFd> {
    match UnixStream::connect(path) {
        Ok(s) => {
            s.set_nonblocking(true).ok()?;
            Some(OwnedFd::from(s))
        }
        Err(e) => {
            eprintln!("connect {path}: {e}");
            None
        }
    }
}
fn join(c: &mut Client, path: &str) {
    if let Some(f) = dial(path) {
        c.connect(f)
    }
}
/// A fault in the handling of one app must never reach another one.
fn guard(c: &mut Client, sh: &mut Shared, f: impl FnOnce(&mut Client, &mut Shared)) {
    if catch_unwind(AssertUnwindSafe(|| f(c, sh))).is_err() {
        eprintln!("[{} {}] FAULT: let go", c.id, c.comm);
        c.dead = true
    }
}
fn pass(a: &mut Conn, b: &mut Conn) {
    if !a.inb.is_empty() {
        b.push_raw(std::mem::take(&mut a.inb), std::mem::take(&mut a.infd))
    }
}
fn listener(f: OwnedFd) -> UnixListener {
    let l = UnixListener::from(f);
    l.set_nonblocking(true).unwrap();
    l
}
fn sockets(av: &[String]) -> (Vec<UnixListener>, UnixListener, Option<(OwnedFd, OwnedFd)>) {
    if let (Ok(n), Ok(names)) = (std::env::var("LISTEN_FDS"), std::env::var("LISTEN_FDNAMES")) {
        let (mut a, mut c, mut s, mut t) = (vec![], None, None, None);
        for (i, name) in names.split(':').take(n.parse().unwrap()).enumerate() {
            let f = unsafe {
                libc::fcntl(3 + i as i32, libc::F_SETFD, libc::FD_CLOEXEC);
                OwnedFd::from_raw_fd(3 + i as i32)
            };
            match name {
                "ctl" => c = Some(listener(f)),
                "state" => s = Some(f),
                "files" => t = Some(f),
                _ => a.push(listener(f)),
            }
        }
        return (a, c.expect("no control socket"), s.zip(t));
    }
    let _ = std::fs::remove_file(&av[1]);
    let _ = std::fs::remove_file(&av[2]);
    let b = |p: &str| {
        let l = UnixListener::bind(p).unwrap();
        l.set_nonblocking(true).unwrap();
        l
    };
    (vec![b(&av[1])], b(&av[2]), None)
}

/// Keys read by the controller go to the app that has the keyboard through the change; the ones the desktop before had delivered already don't.
fn feed(cl: &mut [Client], sh: &mut Shared, early: &mut std::collections::VecDeque<(u32, u32, u32)>) {
    let Some(f) = &mut sh.feed else {
        early.clear();
        return;
    };
    let Some(c) = cl.iter_mut().find(|c| c.id == f.client) else { return };
    while let Some((t, k, v)) = early.pop_front() {
        let bit = client::modifier(k);
        if v == 1 {
            f.mods |= bit
        } else {
            f.mods &= !bit
        }
        if same(&sh.keys, t, k, v) || f.end.map(|e| t as i32 - e as i32 > 0).unwrap_or(false) {
            continue;
        }
        if if v == 0 { !f.down.contains(&k) } else { f.mods & 64 != 0 } {
            continue;
        } // with the logo key it is the desktop's
        f.count += 1;
        f.down.retain(|x| *x != k);
        if v == 1 {
            f.down.push(k)
        }
        if v == 1 {
            match k {
                58 => sh.locks.0 ^= 2,
                69 => sh.locks.0 ^= 16,
                _ => {}
            }
        }
        c.fed_key(t, k, v, (bit != 0 || k == 58 || k == 69).then_some((f.mods, sh.locks.0, sh.locks.1)));
    }
}

const SYNC: &str = "wp_linux_drm_syncobj_manager_v1";
/// Apps may say when a picture is finished: promised once a graphics card is known that can tell. A desktop that does not know it gets the pictures when they are.
fn promise_sync(sh: &mut Shared) {
    if !sh.globals.iter().any(|g| g.iface == SYNC) {
        sh.globals.push(Global { iface: SYNC, ver: 1, index: 0 })
    }
}
/// The way this program writes its state down, as a number: another one can't be read, and the apps would be lost.
fn format() -> u64 {
    std::iter::once(include_str!("state.rs"))
        .chain(std::iter::once(include_str!("renew.rs")))
        .chain(proto::XML.iter().copied())
        .flat_map(|s| s.bytes())
        .fold(0xcbf2_9ce4_8422_2325, |h, b| (h ^ b as u64).wrapping_mul(0x0100_0000_01b3))
}
/// The hold's own things, next to the apps.
struct Mine {
    target: Option<String>,
    shell: Vec<(u64, u64)>,
    listen: Vec<(UnixListener, Option<String>)>,
    next: u64,
}
fn write_all(cl: &[Client], rl: &[Relay], m: &Mine, sh: &Shared) -> Result<(Vec<u8>, Vec<std::rc::Rc<OwnedFd>>), String> {
    let mut w = state::Out::new();
    let mut lost = None;
    let mut file = |w: &mut state::Out, f: std::io::Result<OwnedFd>| match f {
        Ok(f) => w.fd(&std::rc::Rc::new(f)),
        Err(e) => lost = Some(e.to_string()),
    };
    w.list(&sh.globals, |w, g| {
        w.bytes(g.iface.as_bytes());
        w.n(g.ver as u64)
    }); // first: the apps' objects refer to them
    w.list(cl, |w, c| w.client(c));
    w.list(rl, |w, r| w.relay(&r.app, &r.comp, &r.comm));
    w.bytes(m.target.as_deref().unwrap_or("").as_bytes());
    w.list(&m.shell, |w, s| {
        w.n(s.0);
        w.n(s.1)
    });
    w.list(&m.listen, |w, l| {
        file(w, l.0.try_clone().map(OwnedFd::from));
        w.bytes(l.1.as_deref().unwrap_or("").as_bytes())
    });
    w.n(m.next);
    w.n(sh.epoch as u64);
    w.flag(sh.tiles);
    for s in &sh.sel {
        w.selection(s)
    }
    w.flag(sh.gpu.is_some());
    if let Some(g) = &sh.gpu {
        file(&mut w, g.try_clone().map(OwnedFd::from))
    }
    match lost {
        Some(e) => Err(e),
        None => {
            let (b, f) = w.done();
            let sync = sh.globals.iter().any(|g| g.iface == SYNC);
            Ok(([vec![sync as u8], b].concat(), f))
        }
    } // what was promised later than at the start comes first: the apps' objects refer to it
}
type Whole = (Vec<Client>, Vec<Relay>, Mine);
fn read_all(b: &[u8], fds: Vec<std::rc::Rc<OwnedFd>>, sh: &mut Shared) -> Result<Whole, String> {
    let (first, b) = b.split_first().ok_or("empty")?;
    if *first == 1 {
        promise_sync(sh)
    }
    let mut r = state::In::new(b, fds, sh)?;
    // what the apps were promised keeps its number: the list only grows at its end
    let old = r.list(|r| Ok((r.text()?, r.n()? as u32)))?;
    if old.len() > sh.globals.len() || old.iter().zip(&sh.globals).any(|(o, g)| o.0 != g.iface || o.1 > g.ver) {
        return Err("other promises".into());
    }
    let cl = r.list(|r| r.client(sh))?;
    let rl = r.list(|r| r.relay())?.into_iter().map(|(app, comp, comm)| Relay { app, comp, comm, busy: Instant::now() }).collect();
    let some = |s: String| if s.is_empty() { None } else { Some(s) };
    let target = some(r.text()?);
    let shell = r.list(|r| Ok((r.n()?, r.n()?)))?;
    let listen = r.list(|r| Ok((listener(r.file()?), some(r.text()?))))?;
    let next = r.n()?;
    sh.epoch = r.n()? as u32;
    sh.tiles = r.flag()?;
    sh.sel = [r.selection()?, r.selection()?];
    if r.flag()? {
        sh.gpu = Some(r.file()?.into())
    }
    r.end()?;
    Ok((cl, rl, Mine { target, shell, listen, next }))
}

fn main() {
    let av: Vec<String> = std::env::args().collect();
    if av.get(1).map(|a| a == "--format").unwrap_or(false) {
        println!("{:x}", format());
        return;
    }
    unsafe {
        libc::umask(0o077);
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        let mut r: libc::rlimit = std::mem::zeroed();
        libc::getrlimit(libc::RLIMIT_NOFILE, &mut r);
        r.rlim_cur = r.rlim_max;
        libc::setrlimit(libc::RLIMIT_NOFILE, &r);
    };
    let (ls, ctl, before) = sockets(&av);
    let me = unsafe { libc::getuid() }; // sockets, some with the desktop their name belongs to
    let mut m = Mine { target: av.get(3).cloned(), shell: vec![], listen: ls.into_iter().map(|l| (l, None)).collect(), next: 0 };
    let mut sh = Shared {
        protos: proto::Protos::load(),
        globals: PROMISED.iter().map(|(n, v)| Global { iface: n, ver: *v, index: 0 }).collect(),
        epoch: 1,
        sel: Default::default(),
        sends: vec![],
        cancels: vec![],
        sel_dirty: false,
        focus_dirty: None,
        debug: std::env::var("LUMA_HOLD_DEBUG").map(|v| v == "1").unwrap_or(false),
        record: std::env::var("LUMA_HOLD_RECORD").ok(),
        feed: None,
        keys: Default::default(),
        border: None,
        locks: (0, 0),
        tiles: false,
        gpu: sync::open(),
        at: av.get(3).cloned().unwrap_or_default(),
        leaving: None,
        staying: None,
    };
    if sh.gpu.as_ref().map(sync::able).unwrap_or(false) && std::env::var("LUMA_HOLD_SYNC").as_deref() != Ok("0") {
        promise_sync(&mut sh)
    }
    let mut cl: Vec<Client> = vec![];
    let mut rl: Vec<Relay> = vec![];
    let mut kept = false;
    let mut leave = false;
    if let Some((s, f)) = before {
        let t = Instant::now();
        renew::forget();
        match renew::unpack(s, f).and_then(|(b, f)| read_all(&b, f, &mut sh)) {
            Ok(x) => {
                (cl, rl, m) = x;
                kept = true;
                sh.at = m.target.clone().unwrap_or_default();
                eprintln!("goes on with {} apps after {} ms", cl.len(), t.elapsed().as_millis())
            }
            Err(e) => eprintln!("the state can't be read, the apps are lost: {e}"),
        }
    }
    let mut ctls: Vec<Ctl> = vec![];
    let mut early = std::collections::VecDeque::new();
    let mut last: Option<u64> = None;
    let pf = |fd: i32, ev: i16| libc::pollfd { fd, events: ev, revents: 0 };
    let out = |c: &Conn| if c.pending() { libc::POLLOUT } else { 0 };
    loop {
        let mut p: Vec<libc::pollfd> = vec![pf(ctl.as_raw_fd(), libc::POLLIN)];
        for l in &m.listen {
            p.push(pf(l.0.as_raw_fd(), libc::POLLIN))
        }
        let c0 = p.len();
        for c in &cl {
            // until the next desktop answers the app's requests wait in its socket; also while the compositor is behind
            let dn =
                if c.ready && c.fence.is_none() && c.up.as_ref().map(|u| u.queued() < BACKLOG).unwrap_or(true) { libc::POLLIN } else { 0 };
            p.push(pf(c.down.raw(), dn | out(&c.down)));
            p.push(match &c.up {
                Some(u) => pf(u.raw(), libc::POLLIN | out(u)),
                None => pf(-1, 0),
            });
        }
        let r0 = p.len();
        for r in &rl {
            p.push(pf(r.app.raw(), if r.comp.queued() < BACKLOG { libc::POLLIN } else { 0 } | out(&r.app)));
            p.push(pf(r.comp.raw(), libc::POLLIN | out(&r.comp)))
        }
        let t0 = p.len();
        for c in &ctls {
            p.push(pf(c.c.raw(), libc::POLLIN))
        }
        let f0 = p.len();
        for c in &cl {
            p.push(pf(c.fence.as_ref().map(|f| f.as_raw_fd()).unwrap_or(-1), libc::POLLIN))
        }
        let to = if sh.leaving.is_some() || ctls.iter().any(|c| c.wait.is_some()) || cl.iter().any(|c| c.dismiss_at.is_some() || c.keeps) {
            5
        } else {
            -1
        };
        if unsafe { libc::poll(p.as_mut_ptr(), p.len() as _, to) } < 0 {
            continue;
        }
        for (k, c) in cl.iter_mut().enumerate() {
            let (d, u) = (p[c0 + 2 * k].revents, p[c0 + 1 + 2 * k].revents);
            guard(c, &mut sh, |c, sh| {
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
                    c.from_comp(sh);
                }
                if f0 + k < p.len() && p[f0 + k].revents != 0 {
                    c.go_on(sh)
                } else if d != 0 || u != 0 {
                    c.from_app(sh)
                }
                if c.up.as_ref().map(|u| u.eof).unwrap_or(false) {
                    eprintln!("[{} {}] compositor gone; holding", c.id, c.comm);
                    c.detach(sh);
                    c.old = None;
                }
                c.tick(sh);
                c.pass_on();
            });
            if c.down.queued() > BACKLOG {
                eprintln!("[{} {}] does not read any more: let go", c.id, c.comm);
                c.dead = true
            }
        }
        for (k, r) in rl.iter_mut().enumerate() {
            if p[r0 + 2 * k].revents & !libc::POLLOUT != 0 {
                r.app.read()
            }
            if p[r0 + 2 * k + 1].revents & !libc::POLLOUT != 0 {
                r.comp.read()
            }
            if !r.app.inb.is_empty() {
                r.busy = Instant::now()
            }
            pass(&mut r.app, &mut r.comp);
            pass(&mut r.comp, &mut r.app);
            r.app.flush();
            r.comp.flush();
        }
        rl.retain(|r| {
            let g = r.app.eof || r.comp.eof || r.app.queued() > BACKLOG;
            if g {
                eprintln!("[shell {}] closed", r.comm)
            }
            !g
        });
        for i in (0..ctls.len()).rev() {
            if p[t0 + i].revents != 0 {
                ctls[i].c.read();
                if ctls[i].c.eof || ctls[i].c.inb.len() > 65536 {
                    // the controller is gone in the middle of a change: the desktop has the keyboard, or nobody would
                    if ctls.remove(i).keys && sh.feed.as_ref().map(|f| f.end.is_none()).unwrap_or(false) {
                        sh.feed = None;
                        early.clear();
                        for c in cl.iter_mut() {
                            c.settle_focus(&mut sh)
                        }
                    }
                    continue;
                }
                while let Some(e) = ctls[i].c.inb.iter().position(|c| *c == b'\n') {
                    let line = String::from_utf8_lossy(&ctls[i].c.inb.drain(..=e).collect::<Vec<_>>()).trim().to_string();
                    let mut w = line.split_whitespace();
                    let ans = match (w.next(), w.next()) {
                        (Some("swap"), Some(path)) => {
                            if let Err(e) = UnixStream::connect(path) {
                                ctls[i].say(format!("error {e}"));
                                continue;
                            }
                            m.target = Some(path.into());
                            sh.epoch += 1;
                            for c in cl.iter_mut() {
                                guard(c, &mut sh, |c, sh| {
                                    c.from_comp(sh);
                                    c.from_app(sh)
                                })
                            }
                            let more: Vec<&str> = w.collect();
                            sh.tiles = more.contains(&"tiles");
                            sh.border = None;
                            if !more.contains(&"keys") {
                                sh.feed = None
                            }
                            sh.leaving = more.iter().find_map(|m| m.strip_prefix("without=")?.parse().ok()).map(|p| (p, Instant::now()));
                            // "staying=app:ID" or a process: the gallery the change was asked in stays in the desktop before, on the screen, until it closes
                            let stays = more.iter().find_map(|m| m.strip_prefix("staying="));
                            sh.staying = stays.and_then(|w| match w.strip_prefix("app:") {
                                Some(a) => cl.iter().filter(|c| c.is_app(a)).max_by_key(|c| c.focus_at).map(|c| c.id),
                                None => cl.iter().find(|c| w.parse() == Ok(c.pid)).map(|c| c.id),
                            });
                            let gallery = sh.leaving.map(|l| l.0).or(cl.iter().find(|c| Some(c.id) == sh.staying).map(|c| c.pid));
                            if let Some(p) = gallery {
                                sh.feed = None;
                                if let Some(c) = cl
                                    .iter_mut()
                                    .filter(|c| c.pid != p && c.used_last().is_some())
                                    .max_by_key(|c| c.used_last().map(|x| x.0))
                                {
                                    guard(c, &mut sh, |c, sh| c.take_over(sh));
                                    if more.contains(&"keys") {
                                        sh.feed = Some(Feed::new(c))
                                    }
                                }
                            }
                            if more.contains(&"keys") && sh.feed.is_none() {
                                sh.feed =
                                    cl.iter_mut().filter(|c| c.typed_into().is_some()).max_by_key(|c| c.focus_at).map(|c| Feed::new(c))
                            }
                            let stays = sh.staying;
                            for c in cl.iter_mut().filter(|c| Some(c.id) != stays) {
                                guard(c, &mut sh, |c, sh| c.detach(sh))
                            }
                            sh.at = path.into();
                            for c in cl.iter_mut().filter(|c| Some(c.id) != stays) {
                                guard(c, &mut sh, |c, sh| {
                                    c.foresee(sh);
                                    c.down.flush();
                                })
                            }
                            feed(&mut cl, &mut sh, &mut early);
                            cl.sort_by_key(|c| c.focus_at);
                            if more.contains(&"largest") {
                                cl.reverse()
                            } // where windows share the screen the first one gets the most of it: the one in use
                            let n = cl.len();
                            for (k, c) in cl.iter_mut().enumerate() {
                                if sh.leaving.map(|l| l.0 == c.pid).unwrap_or(false) || Some(c.id) == sh.staying {
                                    continue;
                                }
                                if k + 1 < n || n == 1 || more.contains(&"together") {
                                    join(c, path)
                                } else {
                                    last = Some(c.id)
                                }
                            } // the app in use comes last, on top, where nobody puts it there
                            ctls[i].wait = Some(Instant::now());
                            continue;
                        }
                        (Some("listen"), d) => match ctls[i].c.infd.pop_front() {
                            Some(f) => {
                                m.listen.push((listener(f), d.map(String::from)));
                                "ok".into()
                            }
                            None => "error no socket".into(),
                        },
                        (Some("shell"), _) => {
                            m.shell = programs(line[5..].trim());
                            format!("{}\nok", m.shell.len())
                        }
                        (Some("key"), Some(t)) => {
                            let n: Vec<u32> = w.filter_map(|x| x.parse().ok()).collect();
                            if n.len() != 2 {
                                continue;
                            }
                            ctls[i].keys = true;
                            let Ok(t) = t.parse::<u32>() else { continue };
                            early.push_back((t, n[0], n[1]));
                            if early.len() > 128 {
                                early.pop_front();
                            }
                            if sh.feed.is_some() {
                                feed(&mut cl, &mut sh, &mut early)
                            }
                            continue;
                        }
                        (Some("keys-begin"), _) => {
                            sh.feed = cl.iter_mut().filter(|c| c.typed_into().is_some()).max_by_key(|c| c.focus_at).map(|c| Feed::new(c));
                            "ok".into()
                        } // the desktop before can't read them any more
                        (Some("keys-end"), Some(t)) => {
                            if sh.feed.is_some() {
                                feed(&mut cl, &mut sh, &mut early);
                                if let Some(f) = &mut sh.feed {
                                    f.end = t.parse().ok();
                                    sh.border = f.end
                                }
                                for c in cl.iter_mut() {
                                    c.settle_focus(&mut sh)
                                }
                            }
                            "ok".into()
                        } // keys after this moment are the desktop's again
                        (Some("keys-over"), Some(t)) => {
                            feed(&mut cl, &mut sh, &mut early);
                            early.clear();
                            if let Some(f) = sh.feed.take() {
                                eprintln!("{} keys came past the desktops", f.count);
                                if let Some(c) = cl.iter_mut().find(|c| c.id == f.client) {
                                    c.end_feed(&f, t.parse().unwrap_or(0), sh.locks)
                                }
                            }
                            "ok".into()
                        }
                        (Some("focus"), not) => {
                            let not: i32 = not.and_then(|n| n.parse().ok()).unwrap_or(0);
                            let f = |k| {
                                cl.iter()
                                    .filter(|c| c.pid != not && !(not < 0 && Some(c.id) == sh.staying))
                                    .filter_map(|c| c.in_use(k).map(|t| (c.focus_at, t)))
                                    .max_by_key(|x| x.0)
                                    .map(|x| x.1)
                                    .unwrap_or_default()
                            };
                            let agreed = cl.iter().filter(|c| Some(c.id) != sh.staying).any(|c| match (c.typed_into(), c.given()) {
                                (Some(a), Some(b)) => std::rc::Rc::ptr_eq(&a, &b),
                                _ => false,
                            });
                            let first = if not == 0 {
                                f(0)
                            } else {
                                cl.iter()
                                    .filter(|c| c.pid != not && !(not < 0 && Some(c.id) == sh.staying))
                                    .filter_map(|c| c.used_last())
                                    .max_by_key(|x| x.0)
                                    .map(|x| x.1)
                                    .unwrap_or_default()
                            };
                            format!(
                                "{}\n{}\n{}\nok",
                                first,
                                f(1),
                                if agreed {
                                    "agreed".to_string()
                                } else {
                                    format!(
                                        "- the desktop gave it to {:?}, it belongs to {:?}",
                                        cl.iter().find_map(|c| c.given().map(|w| c.named(&w))),
                                        cl.iter().find_map(|c| c.typed_into().map(|w| c.named(&w)))
                                    )
                                }
                            )
                        } // the window with the keyboard, the window under the pointer
                        (Some("format"), _) => format!("{:x}\nok", self::format()),
                        (Some("where"), _) => format!("{}\nok", m.target.as_deref().unwrap_or("")),
                        (Some("drop-old"), _) => {
                            for c in cl.iter_mut() {
                                c.old = None
                            }
                            // a gallery that did not close is an app like the others now
                            let s = sh.staying.take();
                            if let Some(c) = cl.iter_mut().find(|c| Some(c.id) == s) {
                                guard(c, &mut sh, |c, sh| c.detach(sh));
                                c.old = None;
                                if let Some(t) = &m.target {
                                    join(c, t)
                                }
                            }
                            "ok".into()
                        }
                        (Some("quiet"), _) => {
                            format!("{} {}\nok", rl.len(), rl.iter().map(|r| r.busy.elapsed().as_millis()).min().unwrap_or(0))
                        } // is the desktop itself still drawing?
                        (Some("behind"), _) => {
                            format!(
                                "{} {}\n",
                                cl.iter().map(|c| c.behind()).sum::<usize>(),
                                cl.iter().filter_map(|c| c.asked_at).map(|t| t.elapsed().as_millis()).min().unwrap_or(9999)
                            ) + &cl.iter().map(|c| c.late()).collect::<String>()
                                + "ok"
                        } // windows not yet as the desktop wants them, and how long ago it wanted something
                        (Some("gpu"), _) => match ctls[i].c.infd.pop_front() {
                            Some(f) => {
                                let f: std::fs::File = f.into();
                                let able = sync::able(&f) && std::env::var("LUMA_HOLD_SYNC").as_deref() != Ok("0");
                                sh.gpu = Some(f);
                                if able {
                                    promise_sync(&mut sh)
                                }
                                format!("{}ok", if able { "sync " } else { "" })
                            }
                            None => "error no file".into(),
                        }, // the hold itself can open no device
                        (Some("renew"), _) => {
                            if sh.feed.is_some() || ctls.iter().any(|c| c.wait.is_some()) {
                                "error busy".into()
                            } else {
                                leave = true;
                                "ok".into()
                            }
                        } // go on as the program that is installed now
                        (Some("kept"), _) => if kept { "kept\nok" } else { "new\nok" }.into(),
                        (Some("debug"), v) => {
                            sh.debug = v == Some("1");
                            "ok".into()
                        }
                        (Some("record"), v) => {
                            sh.record = v.map(String::from);
                            "ok".into()
                        }
                        (Some("status"), _) => {
                            let mut s = String::new();
                            for c in &cl {
                                s += &format!(
                                    "{} pid={} {} objects={} ready={} waiting={}\n",
                                    c.id,
                                    c.pid,
                                    c.comm,
                                    c.live.len(),
                                    c.ready,
                                    c.unmapped
                                )
                            }
                            for c in &cl {
                                s += &c.windows()
                            }
                            for r in &rl {
                                s += &format!("shell {}\n", r.comm)
                            }
                            s + "ok"
                        }
                        _ => "error unknown".into(),
                    };
                    ctls[i].say(ans)
                }
            }
        }
        if ctls.iter().any(|c| c.wait.is_some()) {
            if let Some(k) = cl.iter().position(|c| Some(c.id) == last && c.up.is_none()) {
                let others = cl.iter().all(|c| Some(c.id) == last || c.t_mapped.is_some() || c.t_swap.is_none());
                if others || cl[k].t_swap.map(|t| t.elapsed().as_millis() > 600).unwrap_or(true) {
                    last = None;
                    if let Some(t) = &m.target {
                        join(&mut cl[k], t)
                    }
                }
            }
            for c in cl.iter_mut() {
                if c.ready && c.unmapped > 0 && c.only_menus() {
                    if c.menus_at.get_or_insert_with(Instant::now).elapsed().as_millis() > 150 {
                        c.give_up_popups()
                    }
                } else {
                    c.menus_at = None
                }
            }
        }
        for c in ctls.iter_mut() {
            if let Some(t) = c.wait {
                let left: Vec<String> = cl
                    .iter()
                    .filter(|c| {
                        c.t_mapped.is_none()
                            && c.t_swap.is_some()
                            && sh.leaving.map(|l| l.0 != c.pid).unwrap_or(true)
                            && Some(c.id) != sh.staying
                    })
                    .map(|c| format!("{}:{}", c.comm, c.unmapped))
                    .collect();
                if left.is_empty() || t.elapsed().as_millis() > 4000 {
                    let each: Vec<String> = cl
                        .iter()
                        .filter_map(|c| {
                            c.t_mapped.map(|m| format!("{}={:.0}ms", c.comm, m.saturating_duration_since(t).as_secs_f64() * 1e3))
                        })
                        .collect();
                    c.say(format!(
                        "swapped clients={} ms={:.1} left={:?} {}",
                        cl.len(),
                        t.elapsed().as_secs_f64() * 1e3,
                        left,
                        each.join(" ")
                    ));
                    c.wait = None;
                }
            }
        }
        if let Some((p, t)) = sh.leaving {
            if t.elapsed().as_millis() > 1500 {
                sh.leaving = None;
                if let Some(t) = &m.target {
                    for c in cl.iter_mut().filter(|c| c.pid == p && c.up.is_none()) {
                        join(c, t)
                    }
                }
            }
        } // it stayed after all
          // paste requests, clipboard changes
        for (c, w, m, fd) in std::mem::take(&mut sh.sends) {
            if let Some(c) = cl.iter_mut().find(|x| x.id == c) {
                c.source_ev(&w, "send", &[R::S(Some(m)), R::F(fd)])
            }
        }
        for (c, w) in std::mem::take(&mut sh.cancels) {
            if let Some(c) = cl.iter_mut().find(|x| x.id == c) {
                c.source_ev(&w, "cancelled", &[])
            }
        }
        if std::mem::take(&mut sh.sel_dirty) {
            for c in cl.iter_mut() {
                c.give_selection(&sh)
            }
        }
        for c in cl.iter_mut() {
            c.down.flush();
            if let Some(u) = &mut c.up {
                u.flush()
            }
        }
        cl.retain_mut(|c| {
            let gone = c.dead || c.down.eof;
            if gone {
                eprintln!("[{} {}] closed", c.id, format!("{}{}", c.comm, if c.dead { "" } else { " by itself" }));
                for s in sh.sel.iter_mut() {
                    if s.owner.as_ref().map(|o| o.0 == c.id).unwrap_or(false) {
                        s.owner = None;
                        s.mimes.clear();
                        s.gen += 1;
                        sh.sel_dirty = true
                    }
                }
            }
            !gone
        });
        for l in 0..c0 - 1 {
            if p[1 + l].revents == 0 {
                continue;
            }
            while let Ok((s, _)) = m.listen[l].0.accept() {
                if s.set_nonblocking(true).is_err() {
                    continue;
                }
                let (pid, uid) = peer(&s);
                if uid != me && uid != 0 {
                    continue;
                }
                if is_shell(pid, &m.shell) {
                    if let Some(u) =
                        m.listen[l].1.as_deref().filter(|p| std::path::Path::new(p).exists()).or(m.target.as_deref()).and_then(dial)
                    {
                        let comm = comm(pid);
                        eprintln!("[shell {comm}] connected pid {pid}");
                        rl.push(Relay { app: Conn::new(OwnedFd::from(s)), comp: Conn::new(u), comm, busy: Instant::now() })
                    }
                    continue;
                }
                m.next += 1;
                let mut c = Client::new(m.next, OwnedFd::from(s), pid, &sh);
                eprintln!("[{} {}] connected pid {}", c.id, c.comm, pid);
                if let Some(t) = &m.target {
                    join(&mut c, t)
                }
                cl.push(c);
            }
        }
        if p[0].revents != 0 {
            while let Ok((s, _)) = ctl.accept() {
                let u = peer(&s).1;
                if (u == me || u == 0) && s.set_nonblocking(true).is_ok() {
                    ctls.push(Ctl { c: Conn::new(OwnedFd::from(s)), wait: None, keys: false })
                }
            }
        }
        std::io::stderr().flush().ok();
        if std::mem::take(&mut leave) {
            let t = Instant::now();
            match write_all(&cl, &rl, &m, &sh).and_then(|(b, f)| renew::give(&b, &f).map(|_| (b.len(), f.len()))) {
                Ok((b, f)) => {
                    eprintln!("hands over {} apps: {b} bytes and {f} files in {} ms", cl.len(), t.elapsed().as_millis());
                    std::process::exit(renew::AGAIN)
                }
                Err(e) => eprintln!("stays: {e}"),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::encode;
    use std::rc::Rc;

    fn shared() -> Shared {
        Shared {
            protos: proto::Protos::load(),
            globals: PROMISED.iter().map(|(n, v)| Global { iface: n, ver: *v, index: 0 }).collect(),
            epoch: 1,
            sel: Default::default(),
            sends: vec![],
            cancels: vec![],
            sel_dirty: false,
            focus_dirty: None,
            debug: false,
            record: None,
            feed: None,
            keys: Default::default(),
            border: None,
            locks: (0, 0),
            tiles: false,
            gpu: None,
            at: String::new(),
            leaving: None,
            staying: None,
        }
    }
    fn pair() -> (OwnedFd, Conn) {
        let (a, b) = UnixStream::pair().unwrap();
        a.set_nonblocking(true).unwrap();
        b.set_nonblocking(true).unwrap();
        (a.into(), Conn::new(b.into()))
    }
    fn text(s: &str) -> Vec<u8> {
        let mut v = s.as_bytes().to_vec();
        v.push(0);
        v
    }
    fn send(c: &mut Conn, id: u32, op: u16, a: &[R]) {
        let (b, f) = encode(id, op, a);
        c.push(b, f);
        c.flush()
    }
    /// An app with a window, a picture and something copied, connected to a compositor that has the usual parts.
    fn app(sh: &mut Shared) -> (Client, Conn, Conn) {
        let (a, mut app) = pair();
        let (u, mut comp) = pair();
        let mut c = Client::new(7, a, 1, sh);
        c.connect(u);
        for (k, n) in ["wl_compositor", "wl_shm", "wl_seat", "xdg_wm_base", "wl_data_device_manager"].iter().enumerate() {
            send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
        }
        send(&mut comp, 3, 0, &[R::I(0)]);
        c.up.as_mut().unwrap().read();
        c.from_comp(sh);
        assert!(c.ready);
        let n = |i: &str| PROMISED.iter().position(|p| p.0 == i).unwrap() as u32 + 1;
        send(&mut app, 1, 1, &[R::Id(2)]);
        for (id, i) in [(3, "wl_compositor"), (4, "wl_shm"), (5, "xdg_wm_base"), (6, "wl_data_device_manager")] {
            send(&mut app, 2, 0, &[R::I(n(i)), R::NewGen(text(i), 3, id)])
        }
        let pool = unsafe { OwnedFd::from_raw_fd(libc::memfd_create(c"pool".as_ptr(), 0)) };
        send(&mut app, 3, 0, &[R::Id(7)]);
        send(&mut app, 5, 2, &[R::Id(8), R::Id(7)]);
        send(&mut app, 8, 1, &[R::Id(9)]);
        send(&mut app, 9, 2, &[R::S(Some(text("A letter")))]);
        send(&mut app, 4, 0, &[R::Id(10), R::F(Rc::new(pool)), R::I(64)]);
        send(&mut app, 10, 0, &[R::Id(11), R::I(0), R::I(4), R::I(4), R::I(16), R::I(0)]);
        send(&mut app, 7, 1, &[R::Id(11), R::I(0), R::I(0)]);
        send(&mut app, 7, 6, &[]);
        send(&mut app, 6, 0, &[R::Id(12)]);
        send(&mut app, 12, 0, &[R::S(Some(text("text/plain")))]);
        for _ in 0..4 {
            c.down.read();
            c.from_app(sh)
        }
        assert!(!c.dead);
        assert!(c.windows().contains("A letter"), "{}", c.windows());
        (c, app, comp)
    }
    #[test]
    fn the_state_survives_the_way_to_the_next_program() {
        let mut sh = shared();
        let (mut c, mut app, _comp) = app(&mut sh);
        app.push(vec![1, 2, 3], vec![]);
        app.flush();
        c.down.read(); // half a message
        let m = Mine { target: Some("/run/x".into()), shell: vec![(1, 2)], listen: vec![], next: 9 };
        let l = vec![c];
        let (b, f) = write_all(&l, &[], &m, &sh).unwrap();
        let (s, t) = renew::pack(&b, &f).unwrap();
        let (b2, f2) = renew::unpack(s, t).unwrap();
        assert_eq!((b == b2, f.len()), (true, f2.len()));
        let mut sh2 = shared();
        let (cl, _, m2) = read_all(&b2, f2, &mut sh2).unwrap();
        assert_eq!((m2.next, m2.target.as_deref(), cl[0].windows()), (9, Some("/run/x"), l[0].windows()));
        assert_eq!(cl[0].down.inb, vec![1, 2, 3]);
        assert_eq!(write_all(&cl, &[], &m2, &sh2).unwrap().0.len(), b.len());
    }
    #[test]
    fn a_damaged_state_is_refused_and_never_a_fault() {
        let mut sh = shared();
        let (c, _a, _b) = app(&mut sh);
        let m = Mine { target: None, shell: vec![], listen: vec![], next: 9 };
        let (b, f) = write_all(&[c], &[], &m, &sh).unwrap();
        for k in (0..b.len()).step_by(7) {
            assert!(read_all(&b[..k], f.clone(), &mut sh).is_err());
            let mut x = b.clone();
            x[k] ^= 0x55;
            let _ = read_all(&x, f.clone(), &mut sh);
        }
    }
    #[test]
    fn nonsense_from_an_app_ends_only_that_app() {
        let mut seed = 0x2545_F491_4F6C_DD1Du64;
        let mut r = move || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        let mut sh = shared();
        for _ in 0..300 {
            let (mut c, mut a, _b) = app(&mut sh);
            for _ in 0..20 {
                let n = (r() % 9) as usize * 4 + 8;
                let mut m: Vec<u8> = (0..n).map(|_| (r() % 14) as u8).collect();
                m[0..4].copy_from_slice(&((r() % 14) as u32).to_ne_bytes());
                m[4..8].copy_from_slice(&(((n as u32) << 16) | (r() % 12) as u32).to_ne_bytes());
                a.push(m, vec![])
            }
            a.flush();
            guard(&mut c, &mut sh, |c, sh| {
                c.down.read();
                c.from_app(sh)
            });
        }
    }
    #[test]
    fn windows_come_back_in_the_next_desktop() {
        let mut sh = shared();
        let (mut c, _app, _old) = app(&mut sh);
        sh.epoch += 1;
        c.detach(&sh);
        let (u, mut comp) = pair();
        c.connect(u);
        for (k, n) in ["wl_compositor", "wl_shm", "xdg_wm_base", "wl_seat"].iter().enumerate() {
            send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
        }
        send(&mut comp, 3, 0, &[R::I(0)]);
        c.up.as_mut().unwrap().read();
        c.from_comp(&mut sh);
        c.up.as_mut().unwrap().flush();
        comp.read();
        assert!(c.ready);
        assert!(comp.inb.windows(8).any(|w| w == b"A letter"));
        assert_eq!(comp.infd.len(), 1);
    }
    #[test]
    fn a_window_draws_itself_for_the_next_desktop_while_that_one_wakes_up() {
        let mut sh = shared();
        let (mut c, mut app, _old) = app(&mut sh);
        app.read();
        app.inb.clear();
        sh.epoch += 1;
        c.detach(&sh);
        sh.at = "/b".into();
        let w = c.live.values().find(|o| o.borrow().surf.is_some()).unwrap().clone();
        {
            let mut b = w.borrow_mut();
            let s = b.surf.as_mut().unwrap();
            s.size = (100, 80);
            s.homes.push(("/b".into(), (300, 200), vec![]))
        }
        c.foresee(&sh);
        c.down.flush();
        app.read();
        let n = app.inb.len();
        let (ser, _) = (
            u32::from_ne_bytes(app.inb[n - 4..].try_into().unwrap()),
            assert!(app.inb.windows(8).any(|x| x == [300u32.to_ne_bytes(), 200u32.to_ne_bytes()].concat())),
        );
        let (u, mut comp) = pair();
        c.connect(u);
        for (k, n) in ["wl_compositor", "wl_shm", "xdg_wm_base"].iter().enumerate() {
            send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
        }
        send(&mut comp, 3, 0, &[R::I(0)]);
        c.up.as_mut().unwrap().read();
        c.from_comp(&mut sh);
        assert!(c.ready && c.unmapped == 1);
        send(&mut app, 8, 4, &[R::I(ser)]);
        send(&mut app, 7, 1, &[R::Id(11), R::I(0), R::I(0)]);
        send(&mut app, 7, 6, &[]);
        c.down.read();
        c.from_app(&mut sh);
        assert!(!c.dead && c.unmapped == 1);
        c.up.as_mut().unwrap().flush();
        comp.read();
        let sid = |o: &ORef| o.borrow().sid;
        let (sf, xdg, top) = {
            let b = w.borrow();
            let s = b.surf.as_ref().unwrap();
            (sid(&w), sid(&s.xdg.upgrade().unwrap()), sid(&s.top.upgrade().unwrap()))
        };
        let calls = |b: &[u8]| {
            let mut v = vec![];
            let mut i = 0;
            while i + 8 <= b.len() {
                let g = |k: usize| u32::from_ne_bytes(b[k..k + 4].try_into().unwrap());
                v.push((g(i), g(i + 4) as u16));
                i += (g(i + 4) >> 16) as usize
            }
            v
        };
        assert!(!calls(&comp.inb).contains(&(sf, 1)), "a picture before the desktop said yes");
        comp.inb.clear();
        send(&mut comp, top, 0, &[R::I(0), R::I(0), R::A(vec![])]);
        send(&mut comp, xdg, 0, &[R::I(5)]);
        c.up.as_mut().unwrap().read();
        c.from_comp(&mut sh);
        c.up.as_mut().unwrap().flush();
        comp.read();
        assert_eq!(c.unmapped, 0);
        assert!(calls(&comp.inb).contains(&(sf, 1)));
        assert!(calls(&comp.inb).contains(&(xdg, 4)));
    }
}
