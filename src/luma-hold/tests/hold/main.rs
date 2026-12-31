//! The real program between made-up apps and made-up desktops.
//! LUMA_HOLD_BIN: another build of it. LUMA_FUZZ=SECONDS cargo test --release -- --ignored: nonsense for that long.
mod letters;
#[path = "../../src/proto.rs"]
#[allow(dead_code)]
mod proto;
#[path = "../../src/wire.rs"]
#[allow(dead_code)]
mod wire;
use proto::{Iface, Protos, K};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::{UnixDatagram, UnixListener, UnixStream};
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use wire::{decode, encode, Conn, R};

fn s(t: &str) -> R {
    R::S(Some([t.as_bytes(), b"\0"].concat()))
}
fn now() -> u32 {
    unsafe {
        let mut t: libc::timespec = std::mem::zeroed();
        libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut t);
        (t.tv_sec * 1000 + t.tv_nsec / 1_000_000) as u32
    }
}
fn wait<T>(ms: u64, mut f: impl FnMut() -> Option<T>) -> Option<T> {
    let t = Instant::now();
    loop {
        if let Some(x) = f() {
            return Some(x);
        }
        if t.elapsed().as_millis() as u64 > ms {
            return None;
        }
        std::thread::sleep(Duration::from_millis(2))
    }
}
/// How much slower than alone this computer is now.
fn slow() -> f64 {
    let l = std::fs::read_to_string("/proc/loadavg").unwrap_or_default();
    let l: f64 = l.split(' ').next().and_then(|l| l.parse().ok()).unwrap_or(0.0);
    (l / std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1) as f64).clamp(1.0, 8.0)
}
fn nap(ms: u64) {
    std::thread::sleep(Duration::from_millis((ms as f64 * slow()) as u64))
}
fn mem(name: &str, bytes: usize) -> OwnedFd {
    let n = std::ffi::CString::new(name).unwrap();
    let f = unsafe { OwnedFd::from_raw_fd(libc::memfd_create(n.as_ptr(), libc::MFD_CLOEXEC)) };
    unsafe { libc::ftruncate(f.as_raw_fd(), bytes as _) };
    f
}

// ---------------------------------------------------------------- a desktop
#[derive(Default, Clone)]
struct Seen {
    /// Who is connected: process, and what its windows are called.
    who: Vec<(i32, Vec<String>)>,
    /// Pictures shown, by title, in their order.
    shown: Vec<String>,
    /// Requests that break the protocol.
    wrong: Vec<String>,
    calls: Vec<(String, String)>,
    /// What each line that came in was called, the first letter (which can't be seen) left out.
    names: Vec<String>,
}
enum Do {
    Focus(String),
    Glance(String), // the keyboard for no time at all, as Alt+Tab in KWin gives it to the window before
    Blur,
    Key(u32, u32, u32),
    Mods(u32),
    Click(String),
    Close(String),
    /// "Force Quit", and it says of which window, as Mutter does.
    Out(String),
    Screens(usize),
    /// A pen comes over the window and goes down on it, with one of its buttons held.
    Pen(String),
}
struct Desk {
    path: PathBuf,
    seen: Arc<Mutex<Seen>>,
    tell: Sender<Do>,
    end: Option<std::thread::JoinHandle<()>>,
}
impl Desk {
    fn new(path: PathBuf) -> Desk {
        let _ = std::fs::remove_file(&path);
        let l = UnixListener::bind(&path).unwrap();
        l.set_nonblocking(true).unwrap();
        let seen = Arc::new(Mutex::new(Seen::default()));
        let (tell, hear) = channel();
        let se = seen.clone();
        let rich = path.file_name().unwrap().to_string_lossy().starts_with("rich");
        let end = Some(std::thread::spawn(move || desktop(l, se, hear, rich)));
        Desk { path, seen, tell, end }
    }
    fn say(&self, d: Do) {
        self.tell.send(d).unwrap();
        nap(30)
    }
    fn see(&self) -> Seen {
        self.seen.lock().unwrap().clone()
    }
    fn pid(&self, title: &str) -> Option<i32> {
        wait(3000, || self.see().who.iter().find(|w| w.1.iter().any(|t| t == title)).map(|w| w.0))
    }
    fn shows(&self, title: &str) -> bool {
        wait(12000, || self.see().shown.iter().any(|t| t == title).then_some(())).is_some()
    }
    fn stop(&mut self) {
        let (a, _) = channel();
        self.tell = a;
        if let Some(e) = self.end.take() {
            let _ = e.join();
            let _ = std::fs::remove_file(&self.path);
        }
    }
}
impl Drop for Desk {
    fn drop(&mut self) {
        self.stop()
    }
}
struct Guest {
    rich: bool,
    c: Conn,
    pid: i32,
    ob: HashMap<u32, (&'static Iface, u32, u32)>, // what, parent object, version
    titles: HashMap<u32, String>,                 // by wl_surface
    up: HashMap<u32, u32>,                        // xdg_toplevel to xdg_surface, xdg_surface to wl_surface
    told: Vec<u32>,
    pic: HashMap<u32, u32>,
    frames: Vec<u32>,
    regs: Vec<u32>,
    serial: u32,
    /// Sizes a window was asked for and has not answered yet.
    open: HashMap<u32, Vec<u32>>,
    over: bool,
    /// An input method that writes the letters itself: switched on (asked for, so), and by how many commits.
    im: (bool, bool, u32),
    mods: u32,
}
const HAS: &[(&str, u32)] = &[
    ("wl_compositor", 6),
    ("wl_shm", 1),
    ("wl_subcompositor", 1),
    ("wl_seat", 8),
    ("wl_data_device_manager", 3),
    ("xdg_wm_base", 6),
    ("wp_viewporter", 1),
    ("zxdg_decoration_manager_v1", 1),
    ("zwp_text_input_manager_v3", 1),
    ("zwp_primary_selection_device_manager_v1", 1),
    ("wp_presentation", 1),
    ("zwp_linux_dmabuf_v1", 3),
    ("zxdg_output_manager_v1", 3),
];
/// A desktop called "rich.." has these too, as Prairie does.
const MORE: &[(&str, u32)] = &[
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
fn has(rich: bool) -> impl Iterator<Item = &'static (&'static str, u32)> {
    HAS.iter().chain(if rich { MORE } else { &[] })
}
const SCREEN: u32 = 100;
impl Guest {
    fn ev(&mut self, id: u32, name: &str, a: &[R]) {
        if let Some(o) = self.ob.get(&id) {
            let (b, f) = encode(id, o.0.eop(name), a);
            self.c.push(b, f)
        }
    }
    fn all(&self, i: &str) -> Vec<u32> {
        let mut v: Vec<u32> = self.ob.iter().filter(|o| o.1 .0.name == i).map(|o| *o.0).collect();
        v.sort();
        v
    }
    /// The xdg_toplevel of a wl_surface.
    fn top_of(&self, w: u32) -> Option<u32> {
        self.up.iter().find(|u| self.up.get(u.1) == Some(&w)).map(|u| *u.0)
    }
}
fn desktop(l: UnixListener, seen: Arc<Mutex<Seen>>, hear: Receiver<Do>, rich: bool) {
    let pr = Protos::load();
    let mut g: Vec<Guest> = vec![];
    let mut focus: Option<String> = None;
    let mut screens = 1;
    let new = |id: u32, f: OwnedFd| {
        let mut c = libc::ucred { pid: 0, uid: 0, gid: 0 };
        let mut n = std::mem::size_of_val(&c) as u32;
        unsafe { libc::getsockopt(f.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, &mut c as *mut _ as _, &mut n) };
        Guest {
            rich,
            c: Conn::new(f),
            pid: c.pid,
            ob: [(1, (pr.get("wl_display"), 0, 1))].into(),
            titles: HashMap::new(),
            up: HashMap::new(),
            told: vec![],
            pic: HashMap::new(),
            frames: vec![],
            regs: vec![],
            serial: 1000 + id,
            open: HashMap::new(),
            over: false,
            im: (false, false, 0),
            mods: 0,
        }
    };
    // who speaks first is heard first, as in a real one
    let ep = unsafe { OwnedFd::from_raw_fd(libc::epoll_create1(libc::EPOLL_CLOEXEC)) };
    loop {
        let mut p = vec![libc::pollfd { fd: l.as_raw_fd(), events: libc::POLLIN, revents: 0 }];
        p.extend(g.iter().map(|g| libc::pollfd {
            fd: g.c.raw(),
            events: libc::POLLIN | if g.c.pending() { libc::POLLOUT } else { 0 },
            revents: 0,
        }));
        unsafe { libc::poll(p.as_mut_ptr(), p.len() as _, 5) };
        while let Ok((s, _)) = l.accept() {
            s.set_nonblocking(true).unwrap();
            let n = s.peer_addr().unwrap();
            let n = std::os::linux::net::SocketAddrExt::as_abstract_name(&n).unwrap_or_default().to_vec();
            seen.lock().unwrap().names.push(String::from_utf8(n).unwrap());
            let mut e = libc::epoll_event { events: libc::EPOLLIN as u32, u64: s.as_raw_fd() as u64 };
            unsafe { libc::epoll_ctl(ep.as_raw_fd(), libc::EPOLL_CTL_ADD, s.as_raw_fd(), &mut e) };
            g.push(new(g.len() as u32, s.into()))
        }
        loop {
            match hear.try_recv() {
                Ok(Do::Focus(t)) => {
                    blur(&mut g);
                    enter(&mut g, &t);
                    focus = Some(t)
                }
                Ok(Do::Glance(t)) => {
                    blur(&mut g);
                    enter(&mut g, &t);
                    blur(&mut g);
                    focus = None
                }
                Ok(Do::Pen(t)) => {
                    for x in &mut g {
                        let w = x.titles.iter().find(|w| *w.1 == t).map(|w| *w.0);
                        let (Some(w), Some(b), Some(p)) = (w, x.all("zwp_tablet_v2").pop(), x.all("zwp_tablet_tool_v2").pop()) else { continue };
                        x.serial += 1;
                        x.ev(p, "proximity_in", &[R::I(x.serial), R::Id(b), R::Id(w)]);
                        x.ev(p, "button", &[R::I(x.serial), R::I(0x14b), R::I(1)]);
                        x.ev(p, "down", &[R::I(x.serial)]);
                        x.ev(p, "pressure", &[R::I(4000)]);
                        x.ev(p, "frame", &[R::I(now())])
                    }
                }
                Ok(Do::Blur) => {
                    blur(&mut g);
                    focus = None
                }
                Ok(Do::Key(t, k, v)) => {
                    for x in g.iter_mut().filter(|x| x.titles.values().any(|n| Some(n) == focus.as_ref())) {
                        x.serial += 1;
                        if x.im.1 && v == 1 && k != 42 {
                            for b in x.all("zwp_text_input_v3") {
                                x.ev(b, "commit_string", &[s(&format!("{t} {k} {}", x.mods))]);
                                x.ev(b, "done", &[R::I(x.im.2)])
                            }
                            continue;
                        }
                        for b in x.all("wl_keyboard") {
                            x.ev(b, "key", &[R::I(x.serial), R::I(t), R::I(k), R::I(v)])
                        }
                    }
                }
                Ok(Do::Mods(m)) => {
                    g.iter_mut().for_each(|x| x.mods = m);
                    for x in g.iter_mut().filter(|x| x.titles.values().any(|n| Some(n) == focus.as_ref())) {
                        for b in x.all("wl_keyboard") {
                            x.ev(b, "modifiers", &[R::I(x.serial), R::I(m), R::I(0), R::I(0), R::I(0)])
                        }
                    }
                }
                Ok(Do::Click(t)) => {
                    for x in g.iter_mut() {
                        let Some(w) = x.titles.iter().find(|n| *n.1 == t).map(|n| *n.0) else { continue };
                        x.serial += 1;
                        for b in x.all("wl_pointer") {
                            x.ev(b, "enter", &[R::I(x.serial), R::Id(w), R::I(0), R::I(0)]);
                            x.ev(b, "button", &[R::I(x.serial), R::I(now()), R::I(0x110), R::I(1)])
                        }
                    }
                }
                Ok(Do::Close(t)) => {
                    for x in g.iter_mut() {
                        let Some(w) = x.titles.iter().find(|n| *n.1 == t).map(|n| *n.0) else { continue };
                        let Some(p) = x.top_of(w) else { continue };
                        x.ev(p, "close", &[])
                    }
                }
                Ok(Do::Out(t)) => {
                    for x in g.iter_mut() {
                        let Some(w) = x.titles.iter().find(|n| *n.1 == t).map(|n| *n.0) else { continue };
                        x.ev(1, "error", &[R::Id(w), R::I(2), s("no memory")])
                    }
                }
                Ok(Do::Screens(n)) => {
                    for x in g.iter_mut() {
                        for r in x.regs.clone() {
                            for k in n..screens {
                                x.ev(r, "global_remove", &[R::I(SCREEN + k as u32)])
                            }
                            for k in screens..n {
                                x.ev(r, "global", &[R::I(SCREEN + k as u32), s("wl_output"), R::I(4)])
                            }
                        }
                    }
                    screens = n
                }
                Err(std::sync::mpsc::TryRecvError::Disconnected) => return,
                Err(_) => break,
            }
        }
        // one after the other, and asked anew each time: who speaks while another is being heard has its place behind those that spoke before
        let mut heard = 0;
        loop {
            let mut e = libc::epoll_event { events: 0, u64: 0 };
            heard += 1;
            if heard > 256 || unsafe { libc::epoll_wait(ep.as_raw_fd(), &mut e, 1, 0) } < 1 {
                break;
            }
            let Some(x) = g.iter_mut().find(|x| x.c.raw() as u64 == { e.u64 } && !x.c.eof && !x.over) else { continue };
            x.c.read();
            let mut wrong = vec![];
            while let Some(e) = request(&pr, x, &seen, screens, &focus) {
                if let Err(e) = e {
                    wrong.push(e);
                    x.over = true;
                    x.ev(1, "error", &[R::Id(1), R::I(1), s("nonsense")]);
                    break;
                }
            }
            seen.lock().unwrap().wrong.extend(wrong)
        }
        for x in &mut g {
            for f in std::mem::take(&mut x.frames) {
                if x.ob.contains_key(&f) {
                    x.ev(f, "done", &[R::I(now())]);
                    x.ob.remove(&f);
                    x.ev(1, "delete_id", &[R::I(f)])
                }
            }
            x.c.flush()
        }
        g.retain(|x| !x.c.eof && !x.over);
        let mut s = seen.lock().unwrap();
        s.who = g.iter().map(|x| (x.pid, x.titles.values().cloned().collect())).collect();
        s.shown.retain(|t| g.iter().any(|x| x.titles.values().any(|n| n == t)));
    }
}
fn blur(g: &mut [Guest]) {
    for x in g {
        for b in x.all("zwp_text_input_v3") {
            for w in x.told.clone() {
                x.ev(b, "leave", &[R::Id(w)])
            }
        }
        for b in x.all("wl_keyboard") {
            for w in x.titles.keys().copied().collect::<Vec<_>>() {
                if x.told.contains(&w) {
                    x.serial += 1;
                    x.ev(b, "leave", &[R::I(x.serial), R::Id(w)])
                }
            }
        }
        x.told.clear()
    }
}
fn enter(g: &mut [Guest], t: &str) {
    for x in g {
        let Some(w) = x.titles.iter().find(|n| n.1 == t).map(|n| *n.0) else { continue };
        for b in x.all("wl_keyboard") {
            x.serial += 1;
            x.ev(b, "enter", &[R::I(x.serial), R::Id(w), R::A(vec![])]);
            x.ev(b, "modifiers", &[R::I(x.serial), R::I(x.mods), R::I(0), R::I(0), R::I(0)]);
        }
        for b in x.all("zwp_text_input_v3") {
            x.ev(b, "enter", &[R::Id(w)])
        }
        x.told = vec![w]
    }
}
fn request(pr: &Protos, x: &mut Guest, seen: &Arc<Mutex<Seen>>, screens: usize, focus: &Option<String>) -> Option<Result<(), String>> {
    let b = &x.c.inb;
    if b.len() < 8 {
        return None;
    }
    let w = |k: usize| u32::from_ne_bytes(b[k..k + 4].try_into().unwrap());
    let (id, op, len) = (w(0), w(4) as u16, (w(4) >> 16) as usize);
    if b.len() < len {
        return None;
    }
    let bad = |s: String| Some(Err(s));
    let Some((ifc, parent, ver)) = x.ob.get(&id).copied() else { return bad(format!("no object {id} for request {op}")) };
    let Some(m) = ifc.req.get(op as usize) else { return bad(format!("{} has no {op}", ifc.name)) };
    if m.since > ver {
        return bad(format!("{}.{} in version {ver}", ifc.name, m.name));
    }
    let body = b[8..len].to_vec();
    let Some(a) = decode(m, &body, &mut x.c.infd) else { return bad(format!("{}.{} is broken", ifc.name, m.name)) };
    x.c.inb.drain(..len);
    for (k, (v, t)) in a.iter().zip(&m.args).enumerate() {
        if let (R::Id(n), K::Obj) = (v, t.0) {
            let is = x.ob.get(n).map(|o| o.0.name);
            if *n == 0 && m.must[k] || *n != 0 && (is.is_none() || t.1.is_some() && is != t.1) {
                return bad(format!("{}.{} {}: {n} is {is:?}", ifc.name, m.name, t.2));
            }
        }
        let new = match (v, t.0) {
            (R::Id(n), K::New) => Some((*n, pr.get(t.1.unwrap()), ver)),
            (R::NewGen(s, v, n), _) => match pr.0.get(String::from_utf8_lossy(&s[..s.len() - 1]).as_ref()) {
                Some(i) => Some((*n, *i, *v)),
                None => return bad("bind of nothing".into()),
            },
            _ => None,
        };
        if let Some((n, i, v)) = new {
            if x.ob.insert(n, (i, id, v)).is_some() {
                return bad(format!("{}.{}: number {n} is in use", ifc.name, m.name));
            }
        }
    }
    let n = |k: usize| match a.get(k) {
        Some(R::Id(n) | R::I(n) | R::NewGen(_, _, n)) => *n,
        _ => 0,
    };
    let _ = parent;
    seen.lock().unwrap().calls.push((ifc.name.into(), m.name.into()));
    if let ("set_visibility", Some(R::I(v))) = (m.name, a.first()) {
        seen.lock().unwrap().calls.push(("said".into(), format!("{} {v}", m.name)))
    }
    if let ("set_aspect_ratio", [R::I(w), R::I(h), ..]) = (m.name, &a[..]) {
        seen.lock().unwrap().calls.push(("said".into(), format!("{} {w}:{h}", m.name)))
    }
    if m.name == "export_toplevel" {
        // as in Mutter: an app that names a surface without a window is ended
        if x.top_of(n(1)).is_none() {
            return bad("export_toplevel: exported surface had an invalid role".into());
        }
        x.ev(n(0), "handle", &[s("rich-window")])
    }
    let l = seen.lock().unwrap().calls.len();
    if l > 20000 {
        seen.lock().unwrap().calls.drain(..10000);
    }
    match (ifc.name, m.name) {
        ("wl_display", "sync") => x.frames.push(n(0)),
        ("wl_surface", "frame") => x.frames.push(n(0)),
        ("wl_display", "get_registry") => {
            x.regs.push(n(0));
            for (k, (i, v)) in has(x.rich).enumerate() {
                x.ev(n(0), "global", &[R::I(k as u32 + 1), s(i), R::I(*v)])
            }
            for k in 0..screens {
                x.ev(n(0), "global", &[R::I(SCREEN + k as u32), s("wl_output"), R::I(4)])
            }
        }
        ("wl_registry", "bind") => {
            let i = x.ob[&n(1)].0.name;
            let g = n(0);
            let ok = if i == "wl_output" {
                g >= SCREEN && g < SCREEN + screens as u32 + 9
            } else {
                has(x.rich).nth(g as usize - 1).map(|h| h.0 == i).unwrap_or(false)
            };
            if !ok {
                return bad(format!("bind {i} as {g}"));
            }
            match i {
                "wl_seat" => x.ev(n(1), "capabilities", &[R::I(3)]),
                "wl_shm" => {
                    for f in [0x3432_4241, 0, 1] {
                        x.ev(n(1), "format", &[R::I(f)])
                    }
                }
                "wl_output" => {
                    let v = [g, 0, 300, 200, 0].map(R::I);
                    x.ev(n(1), "geometry", &[&v[..], &[s("made"), s("up"), R::I(0)]].concat());
                    x.ev(n(1), "done", &[])
                }
                _ => {}
            }
        }
        ("zwp_text_input_v3", "enable") => x.im.0 = true,
        ("zwp_text_input_v3", "disable") => x.im.0 = false,
        ("zwp_text_input_v3", "commit") => {
            x.im.1 = x.im.0;
            x.im.2 += 1
        }
        ("wl_seat", "get_keyboard") => {
            // a keyboard that comes late learns where it is
            let w = x.titles.iter().find(|t| Some(t.1) == focus.as_ref()).map(|t| *t.0);
            if let Some(w) = w {
                x.serial += 1;
                x.ev(n(0), "enter", &[R::I(x.serial), R::Id(w), R::A(vec![])]);
                x.told = vec![w]
            }
        }
        ("xdg_wm_base", "get_xdg_surface") => {
            x.up.insert(n(0), n(1));
        }
        ("xdg_surface", "get_toplevel" | "get_popup") => {
            x.up.insert(n(0), id);
        }
        ("xdg_toplevel", "set_title") => {
            if let (Some(R::S(Some(t))), Some(sf)) = (a.first(), x.up.get(&id).and_then(|s| x.up.get(s))) {
                x.titles.insert(*sf, String::from_utf8_lossy(&t[..t.len() - 1]).into());
            }
        }
        ("zwp_tablet_manager_v2", "get_tablet_seat") => {
            let k = 0xff00_0100 + 2 * id;
            for (at, what, i) in [(k, "tablet_added", "zwp_tablet_v2"), (k + 1, "tool_added", "zwp_tablet_tool_v2")] {
                x.ob.insert(at, (pr.get(i), id, ver));
                x.ev(n(0), what, &[R::Id(at)]);
                x.ev(at, "done", &[])
            }
        }
        ("zwlr_layer_shell_v1", "get_layer_surface") => {
            if x.pic.get(&n(1)).copied().unwrap_or(0) != 0 {
                return bad("a layer surface that has a picture already".into());
            }
            if let Some(R::S(Some(t))) = a.get(4) {
                x.titles.insert(n(1), String::from_utf8_lossy(&t[..t.len() - 1]).into());
            }
            x.up.insert(n(0), n(1));
        }
        ("zwlr_layer_surface_v1", "set_size") => {
            seen.lock().unwrap().calls.push(("said".into(), format!("{} {} {}", m.name, n(0), n(1))));
        }
        ("xdg_surface" | "zwlr_layer_surface_v1", "ack_configure") => {
            let l = x.open.entry(id).or_default();
            let Some(k) = l.iter().position(|s| *s == n(0)) else { return bad(format!("wrong configure serial {}", n(0))) };
            l.drain(..=k);
        }
        ("wl_surface", "attach") => {
            x.pic.insert(id, n(0));
        }
        ("wl_surface", "commit") => {
            let xs = x.up.iter().find(|u| *u.1 == id && x.ob.get(u.0).map(|o| o.0.name == "xdg_surface").unwrap_or(false)).map(|u| *u.0);
            let layer = x.up.iter().find(|u| *u.1 == id && x.ob.get(u.0).is_some_and(|o| o.0.name == "zwlr_layer_surface_v1")).map(|u| *u.0);
            if let Some(l) = layer {
                if x.pic.get(&id).copied().unwrap_or(0) == 0 {
                    x.serial += 1;
                    x.ev(l, "configure", &[R::I(x.serial), R::I(300), R::I(80)]);
                    x.open.entry(l).or_default().push(x.serial)
                } else if x.open.get(&l).is_none_or(|o| !o.is_empty()) {
                    return bad("a picture before the answer".into());
                } else if let Some(t) = x.titles.get(&id).cloned() {
                    let mut s = seen.lock().unwrap();
                    if !s.shown.contains(&t) {
                        s.shown.push(t)
                    }
                }
            }
            let role = xs.and_then(|xs| x.up.iter().find(|u| *u.1 == xs && x.ob.contains_key(u.0)).map(|u| *u.0));
            if let (Some(xs), Some(r)) = (xs, role) {
                if x.pic.get(&id).copied().unwrap_or(0) == 0 {
                    // some change their mind before the window has answered
                    for _ in 0..3 {
                        x.serial += 1;
                        if x.ob[&r].0.name == "xdg_toplevel" {
                            x.ev(r, "configure", &[R::I(0), R::I(0), R::A(vec![])])
                        } else {
                            x.ev(r, "configure", &[R::I(0), R::I(0), R::I(9), R::I(9)])
                        }
                        x.ev(xs, "configure", &[R::I(x.serial)]);
                        x.open.entry(xs).or_default().push(x.serial)
                    }
                } else if let Some(t) = x.titles.get(&id).cloned() {
                    let mut s = seen.lock().unwrap();
                    if !s.shown.contains(&t) {
                        s.shown.push(t)
                    }
                    drop(s);
                    if x.titles.get(&id) == focus.as_ref() && !x.told.contains(&id) {
                        for b in x.all("wl_keyboard") {
                            x.serial += 1;
                            x.ev(b, "enter", &[R::I(x.serial), R::Id(id), R::A(vec![])])
                        }
                        x.told = vec![id]
                    }
                }
                let b = x.pic.get(&id).copied().unwrap_or(0);
                if b != 0 && x.ob.get(&b).map(|o| o.0.name == "wl_buffer").unwrap_or(false) {
                    x.ev(b, "release", &[])
                }
            }
        }
        _ => {}
    }
    if m.destructor {
        x.titles.remove(&id);
        x.up.remove(&id);
        x.open.remove(&id);
        x.pic.retain(|k, v| *k != id && *v != id);
        x.ob.remove(&id);
        x.regs.retain(|r| *r != id);
        if id < 0xff00_0000 {
            x.ev(1, "delete_id", &[R::I(id)])
        }
    }
    Some(Ok(()))
}

// ---------------------------------------------------------------- an app
struct App {
    c: Conn,
    pr: Rc<Protos>,
    next: u32,
    free: Vec<u32>,
    ob: HashMap<u32, &'static Iface>,
    glob: Vec<(u32, String, u32)>,
    serial: u32,
    log: Vec<(String, String, Vec<R>)>,
    count: HashMap<(&'static str, &'static str), usize>,
    gone: bool,
    evil: bool,
    /// Uses the desktop's input method.
    writes: bool,
}
impl App {
    fn new(at: &PathBuf, pr: &Rc<Protos>) -> App {
        let s = UnixStream::connect(at).unwrap();
        s.set_nonblocking(true).unwrap();
        let mut a = App {
            c: Conn::new(s.into()),
            pr: pr.clone(),
            next: 2,
            free: vec![],
            ob: [(1, pr.get("wl_display"))].into(),
            glob: vec![],
            serial: 0,
            log: vec![],
            count: HashMap::new(),
            gone: false,
            evil: false,
            writes: false,
        };
        let r = a.make(1, "get_registry", "wl_registry", &[]);
        assert_eq!(r, 2);
        a.trip();
        a
    }
    fn id(&mut self) -> u32 {
        self.free.pop().unwrap_or_else(|| {
            self.next += 1;
            self.next - 1
        })
    }
    fn req(&mut self, o: u32, name: &str, a: &[R]) {
        let (b, f) = encode(o, self.ob[&o].rop(name), a);
        self.c.push(b, f)
    }
    /// A request whose first argument is the new object.
    fn make(&mut self, o: u32, name: &str, i: &str, a: &[R]) -> u32 {
        let n = self.id();
        self.ob.insert(n, self.pr.get(i));
        self.req(o, name, &[&[R::Id(n)], a].concat());
        n
    }
    fn bind(&mut self, i: &str, v: u32) -> u32 {
        let g = self.glob.iter().find(|g| g.1 == i).unwrap().0;
        self.bind_to(g, i, v)
    }
    fn bind_to(&mut self, g: u32, i: &str, v: u32) -> u32 {
        let n = self.id();
        self.ob.insert(n, self.pr.get(i));
        self.req(2, "bind", &[R::I(g), R::NewGen([i.as_bytes(), b"\0"].concat(), v, n)]);
        n
    }
    fn end(&mut self, o: u32, name: &str) {
        self.req(o, name, &[]);
        self.ob.remove(&o);
    }
    fn pump(&mut self) {
        self.c.flush();
        self.c.read();
        let mut at = 0;
        while self.c.inb.len() >= at + 8 {
            let w = |k: usize| u32::from_ne_bytes(self.c.inb[at + k..at + k + 4].try_into().unwrap());
            let (id, op, len) = (w(0), (w(4) & 0xffff) as usize, (w(4) >> 16) as usize);
            if self.c.inb.len() < at + len {
                break;
            }
            let b = self.c.inb[at + 8..at + len].to_vec();
            at += len;
            let Some(i) = self.ob.get(&id).copied() else { continue };
            let a = i.ev.get(op).and_then(|e| decode(e, &b, &mut self.c.infd));
            let Some(a) = a else {
                // one that lied about a number may misunderstand the answer
                assert!(self.evil, "the hold says something broken");
                self.gone = true;
                break;
            };
            for (v, t) in a.iter().zip(&i.ev[op].args) {
                match (v, t.0) {
                    (R::I(s), K::Serial) => self.serial = *s,
                    (R::Id(n), K::New) => {
                        self.ob.insert(*n, self.pr.get(t.1.unwrap()));
                    }
                    _ => {}
                }
            }
            match (i.name, i.ev[op].name) {
                ("wl_registry", "global") => {
                    if let (R::I(n), R::S(Some(s)), R::I(v)) = (&a[0], &a[1], &a[2]) {
                        self.glob.push((*n, String::from_utf8_lossy(&s[..s.len() - 1]).into(), *v))
                    }
                }
                ("wl_registry", "global_remove") => {
                    if let R::I(n) = &a[0] {
                        self.glob.retain(|g| g.0 != *n)
                    }
                }
                ("wl_display", "delete_id") => {
                    if let R::I(n) = a[0] {
                        self.ob.remove(&n);
                        self.free.push(n)
                    }
                }
                ("xdg_surface", "configure") if !self.evil => {
                    if let R::I(s) = a[0] {
                        self.req(id, "ack_configure", &[R::I(s)])
                    }
                }
                ("wl_display", "error") => self.gone = true,
                ("zwp_text_input_v3", e @ ("enter" | "leave")) if self.writes => {
                    self.req(id, if e == "enter" { "enable" } else { "disable" }, &[]);
                    self.req(id, "commit", &[])
                }
                _ => {}
            }
            *self.count.entry((i.name, i.ev[op].name)).or_default() += 1;
            self.log.push((i.name.into(), i.ev[op].name.into(), a));
            if self.log.len() > 5000 {
                self.log.drain(..2500);
            }
        }
        self.c.inb.drain(..at);
        self.gone |= self.c.eof
    }
    fn trip(&mut self) -> Option<Duration> {
        let t = Instant::now();
        let n = self.make(1, "sync", "wl_callback", &[]);
        wait(12000, || {
            self.pump();
            (self.gone || !self.ob.contains_key(&n)).then_some(())
        })?;
        (!self.gone).then(|| t.elapsed())
    }
    fn alive(&mut self) -> bool {
        self.trip().is_some()
    }
    fn heard(&mut self, i: &str, e: &str) -> usize {
        self.pump();
        self.count.iter().find(|c| c.0 .0 == i && c.0 .1 == e).map(|c| *c.1).unwrap_or(0)
    }
    fn hears(&mut self, i: &str, e: &str) -> bool {
        wait(2000, || (self.heard(i, e) > 0).then_some(())).is_some()
    }
    /// The keys that arrived, as (key, up or down).
    fn keys(&mut self) -> Vec<(u32, u32)> {
        self.pump();
        let k = |l: &(String, String, Vec<R>)| match (&l.2[2], &l.2[3]) {
            (R::I(k), R::I(v)) => (*k, *v),
            _ => (0, 0),
        };
        self.log.iter().filter(|l| l.0 == "wl_keyboard" && l.1 == "key").map(k).collect()
    }
}
/// The parts of an app with one window.
struct Win {
    comp: u32,
    shm: u32,
    wm: u32,
    seat: u32,
    dev: u32,
    man: u32,
    sf: u32,
    top: u32,
}
fn window(a: &mut App, title: &str, bytes: usize) -> Win {
    let (comp, shm, wm, seat, man) = (
        a.bind("wl_compositor", 6),
        a.bind("wl_shm", 1),
        a.bind("xdg_wm_base", 6),
        a.bind("wl_seat", 8),
        a.bind("wl_data_device_manager", 3),
    );
    a.make(seat, "get_keyboard", "wl_keyboard", &[]);
    a.make(seat, "get_pointer", "wl_pointer", &[]);
    let dev = a.make(man, "get_data_device", "wl_data_device", &[R::Id(seat)]);
    let (sf, _, top) = one(a, comp, shm, wm, title, bytes);
    Win { comp, shm, wm, seat, dev, man, sf, top }
}
fn one(a: &mut App, comp: u32, shm: u32, wm: u32, title: &str, bytes: usize) -> (u32, u32, u32) {
    let sf = a.make(comp, "create_surface", "wl_surface", &[]);
    let (xs, top) = open(a, sf, shm, wm, title, bytes);
    (sf, xs, top)
}
/// A window on a surface that is there.
fn open(a: &mut App, sf: u32, shm: u32, wm: u32, title: &str, bytes: usize) -> (u32, u32) {
    let xs = a.make(wm, "get_xdg_surface", "xdg_surface", &[R::Id(sf)]);
    let top = a.make(xs, "get_toplevel", "xdg_toplevel", &[]);
    a.req(top, "set_title", &[s(title)]);
    a.req(top, "set_app_id", &[s(title)]);
    a.req(sf, "commit", &[]);
    let n = a.heard("xdg_surface", "configure");
    wait(2000, || (a.heard("xdg_surface", "configure") > n || a.gone).then_some(()));
    if a.evil {
        a.req(xs, "ack_configure", &[R::I(a.serial)])
    }
    let pool = a.make(shm, "create_pool", "wl_shm_pool", &[R::F(Rc::new(mem("picture", bytes))), R::I(bytes as u32)]);
    let buf = a.make(pool, "create_buffer", "wl_buffer", &[R::I(0), R::I(4), R::I(4), R::I(16), R::I(0)]);
    a.req(sf, "attach", &[R::Id(buf), R::I(0), R::I(0)]);
    a.make(sf, "frame", "wl_callback", &[]);
    a.req(sf, "commit", &[]);
    a.pump();
    (xs, top)
}
/// As GTK and Electron hide a window: it goes, its surface stays.
fn hide(a: &mut App, w: &Win) {
    let xs = *a.ob.iter().find(|o| o.1.name == "xdg_surface").unwrap().0;
    a.end(w.top, "destroy");
    a.end(xs, "destroy");
    a.req(w.sf, "attach", &[R::Id(0), R::I(0), R::I(0)]);
    a.req(w.sf, "commit", &[]);
    assert!(a.alive())
}

// ---------------------------------------------------------------- the hold, with a service manager as systemd is one
struct Hold {
    dir: PathBuf,
    p: Child,
    app: UnixListener,
    ctl: UnixListener,
    notify: UnixDatagram,
    kept: Vec<(String, OwnedFd)>,
}
fn bin() -> String {
    if let (Ok(b), true) =
        (std::env::var("LUMA_OLD_BIN"), std::thread::current().name() == Some("a_keeper_newer_than_the_apps_goes_on_as_the_one_before"))
    {
        // the first one started is the old one
        static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        if N.fetch_add(1, std::sync::atomic::Ordering::SeqCst) == 0 {
            return b;
        }
    }
    std::env::var("LUMA_HOLD_BIN").unwrap_or(env!("CARGO_BIN_EXE_luma-hold").into())
}
impl Hold {
    fn new(name: &str) -> Hold {
        let dir = std::env::temp_dir().join(format!("hold-{}-{name}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let bind = |n: &str| {
            let p = dir.join(n);
            let _ = std::fs::remove_file(&p);
            p
        };
        let app = UnixListener::bind(bind("app")).unwrap();
        let ctl = UnixListener::bind(bind("ctl")).unwrap();
        let notify = UnixDatagram::bind(bind("notify")).unwrap();
        notify.set_nonblocking(true).unwrap();
        let one = 1i32;
        unsafe { libc::setsockopt(notify.as_raw_fd(), libc::SOL_SOCKET, libc::SO_RCVBUF, &(1 << 20) as *const i32 as _, 4) };
        let _ = one;
        let p = start(&dir, &app, &ctl, &[]);
        Hold { dir, p, app, ctl, notify, kept: vec![] }
    }
    fn app(&self) -> PathBuf {
        self.dir.join("app")
    }
    fn desk(&self, n: &str) -> Desk {
        Desk::new(self.dir.join(n))
    }
    fn say(&self, l: &str) -> String {
        let mut c = UnixStream::connect(self.dir.join("ctl")).unwrap();
        c.set_read_timeout(Some(Duration::from_secs(40))).unwrap();
        c.write_all(format!("{l}\n").as_bytes()).unwrap();
        let mut b = vec![0; 65536];
        let mut s = String::new();
        while !(s.ends_with("ok\n") || s.starts_with("swapped") && s.ends_with('\n') || s.starts_with("error") && s.ends_with('\n')) {
            match c.read(&mut b) {
                Ok(n) if n > 0 => s += &String::from_utf8_lossy(&b[..n]),
                _ => return format!("nothing: {s}"),
            }
        }
        s
    }
    fn swap(&self, d: &Desk, how: &str) -> String {
        self.say(&format!("swap {} {how}", d.path.display()))
    }
    fn alive(&mut self) -> bool {
        self.p.try_wait().unwrap().is_none()
    }
    /// What the service manager does all the time: takes the files that are given to it.
    fn manage(&mut self) {
        loop {
            let mut b = [0u8; 4096];
            let mut cb = [0u64; 64];
            let mut iov = libc::iovec { iov_base: b.as_mut_ptr() as _, iov_len: 4096 };
            let mut h: libc::msghdr = unsafe { std::mem::zeroed() };
            (h.msg_iov, h.msg_iovlen, h.msg_control, h.msg_controllen) = (&mut iov, 1, cb.as_mut_ptr() as _, 512);
            let n = unsafe { libc::recvmsg(self.notify.as_raw_fd(), &mut h, libc::MSG_CMSG_CLOEXEC | libc::MSG_DONTWAIT) };
            if n < 0 {
                break;
            }
            let t = String::from_utf8_lossy(&b[..n as usize]).to_string();
            let name = t.lines().find_map(|l| l.strip_prefix("FDNAME=")).unwrap_or("").to_string();
            if t.contains("FDSTOREREMOVE") {
                self.kept.retain(|k| k.0 != name)
            }
            unsafe {
                let c = libc::CMSG_FIRSTHDR(&h);
                if !c.is_null() {
                    let f = OwnedFd::from_raw_fd((libc::CMSG_DATA(c) as *const i32).read_unaligned());
                    if t.contains("FDSTORE=1") {
                        self.kept.push((name, f))
                    }
                }
            }
        }
        self.kept.retain(|k| {
            let mut p = libc::pollfd { fd: k.1.as_raw_fd(), events: 0, revents: 0 };
            k.0 != "line" || unsafe { libc::poll(&mut p, 1, 0) } == 0 || p.revents & libc::POLLHUP == 0
        })
    }
    /// It has ended; the service manager starts it again with all it kept.
    fn again(&mut self) {
        self.p.wait().unwrap();
        self.manage();
        self.p = start(&self.dir, &self.app, &self.ctl, &self.kept)
    }
    fn kill(&self) {
        unsafe { libc::kill(self.p.id() as i32, libc::SIGKILL) };
    }
    /// All processes of it.
    fn all(&self) -> Vec<i32> {
        let me = self.dir.join("notify").to_string_lossy().to_string();
        let mine = |p: &std::path::Path| {
            let b = std::fs::read(p.join("environ")).unwrap_or_default();
            b.windows(me.len()).any(|w| w == me.as_bytes())
        };
        let l = std::fs::read_dir("/proc").unwrap().flatten().map(|e| e.path());
        l.filter(|p| mine(p)).filter_map(|p| p.file_name()?.to_string_lossy().parse().ok()).collect()
    }
    /// Files named "picture" that are still open somewhere in it.
    fn pictures(&self) -> usize {
        let l = |p: i32| {
            std::fs::read_dir(format!("/proc/{p}/fd")).into_iter().flatten().flatten().filter_map(|f| std::fs::read_link(f.path()).ok())
        };
        self.all().into_iter().flat_map(l).filter(|l| l.to_string_lossy().contains("picture")).count()
    }
    /// Memory in kB, shared pages counted once.
    fn memory(&self) -> u64 {
        self.all().into_iter().map(memory).sum()
    }
}
fn memory(p: i32) -> u64 {
    let t = std::fs::read_to_string(format!("/proc/{p}/smaps_rollup")).unwrap_or_default();
    t.lines().find_map(|l| l.strip_prefix("Pss:")?.split_whitespace().next()?.parse::<u64>().ok()).unwrap_or(0)
}
impl Drop for Hold {
    fn drop(&mut self) {
        unsafe { libc::kill(self.p.id() as i32, libc::SIGTERM) };
        if wait(1000, || self.p.try_wait().unwrap()).is_none() {
            self.kill()
        }
        let _ = self.p.wait();
        let log = std::fs::read(self.dir.join("log")).unwrap_or_default();
        let log = String::from_utf8_lossy(&log);
        let faults: Vec<&str> = log.lines().filter(|l| l.contains("FAULT")).collect();
        let _ = std::fs::remove_dir_all(&self.dir);
        if !std::thread::panicking() {
            assert!(faults.is_empty(), "{} faults: {:?}", faults.len(), &faults[..faults.len().min(5)])
        }
    }
}
fn start(dir: &std::path::Path, app: &UnixListener, ctl: &UnixListener, kept: &[(String, OwnedFd)]) -> Child {
    let mut fds = vec![app.as_raw_fd(), ctl.as_raw_fd()];
    fds.extend(kept.iter().map(|k| k.1.as_raw_fd()));
    let mut names = "app:ctl".to_string();
    kept.iter().for_each(|k| names += &format!(":{}", k.0));
    let mut c = Command::new(bin());
    c.env("LISTEN_FDS", fds.len().to_string()).env("LISTEN_FDNAMES", names).env("NOTIFY_SOCKET", dir.join("notify"));
    c.env("LUMA_HOLD_DEBUG", "0");
    if dir.to_string_lossy().contains("in-steps") {
        c.env("LUMA_HOLD_STEPS", "");
    }
    if dir.to_string_lossy().contains("-late-") {
        c.env("LUMA_HOLD_LATE", "500");
    }
    if std::env::var_os("LUMA_TEST_LOUD").is_none() {
        let log = std::fs::File::options().create(true).append(true).open(dir.join("log")).unwrap();
        c.stderr(log).stdout(Stdio::null());
    }
    unsafe {
        c.pre_exec(move || {
            libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM);
            // out of the way first, then to 3, 4, ..
            let up: Vec<i32> = fds.iter().map(|f| libc::fcntl(*f, libc::F_DUPFD_CLOEXEC, 1000)).collect();
            for (k, f) in up.iter().enumerate() {
                libc::dup2(*f, 3 + k as i32);
            }
            Ok(())
        });
    }
    c.spawn().unwrap()
}
fn protos() -> Rc<Protos> {
    Rc::new(Protos::load())
}

// ---------------------------------------------------------------- what must hold
#[test]
fn a_desktop_that_ends_one_app_ends_only_that_one() {
    for sig in [libc::SIGKILL, libc::SIGTERM] {
        let (mut h, pr) = (Hold::new(&format!("kill{sig}")), protos());
        let d = h.desk("d1");
        h.swap(&d, "");
        let (mut a, mut b) = (App::new(&h.app(), &pr), App::new(&h.app(), &pr));
        window(&mut a, "letter", 64);
        window(&mut b, "other", 64);
        assert!(d.shows("letter") && d.shows("other"));
        let p = d.pid("letter").unwrap();
        assert_ne!(p, d.pid("other").unwrap(), "for the desktop both are one program");
        unsafe { libc::kill(p, sig) };
        assert!(wait(2000, || {
            a.pump();
            a.gone.then_some(())
        })
        .is_some());
        assert!(h.alive() && b.alive());
        assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
    }
}
#[test]
fn wrong_messages_end_only_the_app_that_sends_them() {
    let (mut h, pr) = (Hold::new("wrong"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut b = App::new(&h.app(), &pr);
    window(&mut b, "other", 64);
    type Bad = fn(&mut App, &Win);
    let l: &[(&str, Bad)] = &[
        ("a window is copied", |a, w| {
            a.req(w.dev, "set_selection", &[R::Id(w.sf), R::I(a.serial)]);
            a.req(w.dev, "set_selection", &[R::Id(0), R::I(a.serial)])
        }),
        ("a role for nothing", |a, w| {
            a.make(w.wm, "get_xdg_surface", "xdg_surface", &[R::Id(0)]);
        }),
        ("a role for a keyboard", |a, w| {
            a.make(w.wm, "get_xdg_surface", "xdg_surface", &[R::Id(w.seat)]);
        }),
        ("a parent that is a seat", |a, w| a.req(w.top, "set_parent", &[R::Id(w.seat)])),
        ("a subsurface of nothing", |a, w| {
            let sub = a.bind("wl_subcompositor", 1);
            a.make(sub, "get_subsurface", "wl_subsurface", &[R::Id(w.sf), R::Id(0)]);
        }),
        ("number zero from the registry", |a, _| a.req(2, "bind", &[R::I(0), R::NewGen(b"wl_shm\0".to_vec(), 1, 99)])),
        ("another thing than promised", |a, w| {
            let _ = w;
            a.req(2, "bind", &[R::I(1), R::NewGen(b"wl_seat\0".to_vec(), 1, 99)])
        }),
        ("a number twice", |a, w| {
            let (b, f) = encode(w.comp, 0, &[R::Id(w.sf)]);
            a.c.push(b, f)
        }),
        ("a file that is missing", |a, w| {
            let (b, f) = encode(w.shm, 0, &[R::Id(98), R::I(9)]);
            a.c.push(b, f)
        }),
        ("a source that is gone", |a, w| {
            let x = a.make(w.man, "create_data_source", "wl_data_source", &[]);
            a.req(x, "destroy", &[]);
            a.req(w.dev, "set_selection", &[R::Id(x), R::I(a.serial)])
        }),
        ("a length of nothing", |a, _| a.c.push(vec![1, 0, 0, 0, 0, 0, 0, 0], vec![])),
        ("a length that is no number of words", |a, _| a.c.push(vec![1, 0, 0, 0, 0, 0, 9, 0, 0], vec![])),
    ];
    for (n, f) in l {
        let mut a = App::new(&h.app(), &pr);
        let w = window(&mut a, "bad", 64);
        f(&mut a, &w);
        a.pump();
        let ended = wait(1500, || {
            a.pump();
            a.gone.then_some(())
        });
        assert!(h.alive(), "{n}: everything ended");
        assert!(b.alive(), "{n}: the other app ended");
        assert!(ended.is_some(), "{n}: nothing happened");
    }
    assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
}
#[test]
fn an_app_that_hangs_is_really_gone_when_the_desktop_ends_it() {
    if let Ok(at) = std::env::var("LUMA_TEST_APP") {
        // the app: a process of its own, that hangs
        let mut a = App::new(&at.into(), &protos());
        window(&mut a, "letter", 64);
        a.trip();
        std::thread::sleep(Duration::from_secs(60));
        return;
    }
    // the same after the keeper has ended: the one after it learns who the apps are from their processes
    frozen("frozen", |_| {});
    frozen("frozen-again", |h| {
        h.manage();
        h.kill();
        h.again();
        assert!(h.say("kept").starts_with("kept"))
    })
}
fn frozen(name: &str, before: impl FnOnce(&mut Hold)) {
    let mut h = Hold::new(name);
    let d = h.desk("d1");
    h.swap(&d, "");
    let me = std::env::current_exe().unwrap();
    let mut c = Command::new(me);
    c.args(["--exact", "an_app_that_hangs_is_really_gone_when_the_desktop_ends_it"]).env("LUMA_TEST_APP", h.app());
    let mut p = c.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    assert!(d.shows("letter"));
    before(&mut h);
    unsafe { libc::kill(d.pid("letter").unwrap(), libc::SIGKILL) };
    let r = wait(4000, || p.try_wait().unwrap());
    let _ = p.kill();
    let _ = p.wait();
    assert!(r.is_some(), "its window is gone and it goes on")
}
#[test]
fn an_app_that_leaves_by_itself_is_left_alone() {
    // this program is the app: were it ended, there would be no result
    let (h, pr) = (Hold::new("leaves"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let on = std::sync::atomic::AtomicBool::new(true);
    std::thread::scope(|s| {
        s.spawn(|| {
            while on.load(std::sync::atomic::Ordering::Relaxed) {
                h.say("status");
            }
        });
        for _ in 0..300 {
            App::new(&h.app(), &pr);
        }
        on.store(false, std::sync::atomic::Ordering::Relaxed)
    });
    std::thread::sleep(Duration::from_millis(2000));
}
/// A window that had the keyboard, and the desktop after it: the controller reads the keys.
fn typing(name: &str) -> (Hold, Desk, Desk, App, App, UnixStream) {
    let (h, pr) = (Hold::new(name), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let (mut a, mut b) = (App::new(&h.app(), &pr), App::new(&h.app(), &pr));
    window(&mut a, "letter", 64);
    window(&mut b, "other", 64);
    assert!(d.shows("letter") && d.shows("other"));
    d.say(Do::Focus("letter".into()));
    assert!(a.hears("wl_keyboard", "enter"));
    let k = UnixStream::connect(h.dir.join("ctl")).unwrap();
    let s = h.swap(&e, "keys together");
    assert!(s.starts_with("swapped") && s.contains("left=[]"), "{s}");
    assert!(e.shows("letter") && e.shows("other"));
    (h, d, e, a, b, k)
}
fn key(k: &mut UnixStream, n: u32) {
    let t = now();
    let _ = k.write_all(format!("key {t} {n} 1\nkey {t} {n} 0\n").as_bytes()); // the hold listens no longer than it needs them
    nap(60)
}
#[test]
fn keys_go_on_through_a_change_and_none_when_the_keyboard_is_taken() {
    let (h, _d, e, mut a, mut b, mut k) = typing("lock");
    key(&mut k, 30);
    assert_eq!(a.keys(), [(30, 1), (30, 0)], "a key during the change");
    e.say(Do::Focus("letter".into()));
    key(&mut k, 48);
    assert_eq!(a.keys().len(), 4);
    e.say(Do::Blur); // the lock has it
    for n in [25, 30, 31, 28] {
        key(&mut k, n)
    }
    assert_eq!((a.keys().len(), b.keys().len()), (4, 0), "typed into the lock and into the app");
    h.say(&format!("keys-end {}", now()));
    h.say(&format!("keys-over {}", now()));
    e.say(Do::Focus("other".into()));
    e.say(Do::Key(now(), 44, 1));
    wait(5000, || (!b.keys().is_empty()).then_some(()));
    assert_eq!((a.keys().len(), b.keys().first().copied()), (4, Some((44, 1))));
}
#[test]
fn a_desktop_that_changes_its_mind_costs_no_letter() {
    if slow() > 1.2 {
        return; // half a second is over too soon here
    }
    let (_h, _d, e, mut a, _b, mut k) = typing("mind");
    e.say(Do::Focus("letter".into()));
    key(&mut k, 30);
    e.say(Do::Focus("other".into()));
    key(&mut k, 31);
    e.say(Do::Focus("letter".into()));
    key(&mut k, 32);
    assert_eq!(a.keys(), [(30, 1), (30, 0), (31, 1), (31, 0), (32, 1), (32, 0)]);
}
#[test]
fn a_window_that_had_the_keyboard_for_no_time_at_all_was_not_the_last_one_used() {
    let (h, _d, e, _a, _b, _k) = typing("glance");
    nap(2200);
    e.say(Do::Focus("letter".into()));
    nap(300);
    e.say(Do::Glance("other".into()));
    nap(300);
    assert_eq!(h.say("focus 1").lines().next(), Some("letter\tletter"));
    e.say(Do::Focus("other".into()));
    nap(300);
    e.say(Do::Blur);
    nap(100);
    assert_eq!(h.say("focus 1").lines().next(), Some("other\tother"));
}
#[test]
fn a_desktop_that_chooses_another_window_costs_no_letter() {
    let (_h, _d, e, mut a, mut b, mut k) = typing("other");
    e.say(Do::Focus("letter".into()));
    key(&mut k, 30);
    e.say(Do::Blur);
    key(&mut k, 31); // the desktop tells nobody
    key(&mut k, 32);
    e.say(Do::Focus("other".into()));
    let t = now();
    let _ = k.write_all(format!("key {t} 33 1\nkey {t} 33 0\n").as_bytes());
    e.say(Do::Key(t, 33, 1));
    e.say(Do::Key(t, 33, 0));
    assert!(wait(9000, || (b.keys().len() == 6).then_some(())).is_some(), "{:?} {:?}", a.keys(), b.keys());
    assert_eq!(b.keys(), [(31, 1), (31, 0), (32, 1), (32, 0), (33, 1), (33, 0)]);
    assert_eq!(a.keys(), [(30, 1), (30, 0)])
}
#[test]
fn a_click_ends_the_feed() {
    let (_h, _d, e, mut a, mut b, mut k) = typing("click");
    key(&mut k, 30);
    e.say(Do::Click("other".into()));
    assert!(b.hears("wl_pointer", "button"));
    nap(30);
    key(&mut k, 31);
    assert_eq!(a.keys().len(), 2, "the person clicked elsewhere and the text went to the window before");
    e.say(Do::Focus("other".into()));
    e.say(Do::Key(now(), 44, 1));
    wait(5000, || (!b.keys().is_empty()).then_some(()));
    assert_eq!(b.keys().first(), Some(&(44, 1)))
}
#[test]
fn a_key_for_the_desktop_ends_the_feed() {
    let (_h, _d, _e, mut a, _b, mut k) = typing("logo");
    k.write_all(format!("key {} 125 1\nkey {} 38 1\nkey {} 38 0\nkey {} 125 0\n", now() + 1, now() + 2, now() + 3, now() + 4).as_bytes())
        .unwrap();
    nap(50);
    key(&mut k, 25);
    assert!(a.keys().is_empty(), "Super+L, and then the password: {:?}", a.keys());
}
#[test]
fn the_feed_ends_by_itself() {
    let (h, _d, e, mut a, _b, k) = typing("alone");
    drop(k); // the controller ended before the first key
    e.say(Do::Focus("letter".into()));
    std::thread::sleep(Duration::from_millis(9300));
    e.say(Do::Key(now(), 44, 1));
    wait(5000, || (!a.keys().is_empty()).then_some(()));
    assert_eq!(a.keys().first(), Some(&(44, 1)), "no app gets a key any more"); // on a busy computer its release comes at once: see tapped
    drop(h)
}
#[test]
fn twenty_five_days_later_keys_still_arrive() {
    let (h, _d, e, mut a, _b, mut k) = typing("days");
    key(&mut k, 30);
    e.say(Do::Focus("letter".into()));
    h.say(&format!("keys-end {}", now()));
    h.say(&format!("keys-over {}", now()));
    std::thread::sleep(Duration::from_millis(10_500));
    for (n, days) in [24u32, 25, 49, 50].into_iter().enumerate() {
        e.say(Do::Key(now().wrapping_add(days.wrapping_mul(86_400_000)), 40 + n as u32, 1));
        // a busy computer may stand still for seconds
        assert!(wait(6000, || (a.keys().last() == Some(&(40 + n as u32, 1))).then_some(())).is_some(), "after {days} days: {:?}", a.keys())
    }
}
#[test]
fn an_app_that_ends_leaves_nothing() {
    let (h, pr) = (Hold::new("leak"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut b = App::new(&h.app(), &pr);
    window(&mut b, "other", 64);
    std::thread::sleep(Duration::from_millis(100));
    let (p, m) = (h.pictures(), h.memory());
    for k in 0..100 {
        let mut a = App::new(&h.app(), &pr);
        let w = window(&mut a, &format!("w{k}"), 2 << 20);
        let sub = a.bind("wl_subcompositor", 1);
        let c = a.make(w.comp, "create_surface", "wl_surface", &[]);
        a.make(sub, "get_subsurface", "wl_subsurface", &[R::Id(c), R::Id(w.sf)]);
        a.trip();
    }
    assert!(wait(3000, || (h.pictures() <= p).then_some(())).is_some(), "{} pictures are left", h.pictures() - p);
    let n = h.memory();
    assert!(n < m + 600, "{m} kB before, {n} kB after")
}
#[test]
fn one_that_floods_is_alone_with_it() {
    let (h, pr) = (Hold::new("flood"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut b = App::new(&h.app(), &pr);
    window(&mut b, "other", 64);
    let at = h.app();
    let (stop, on) = channel::<()>();
    let t = std::thread::spawn(move || {
        let mut a = App::new(&at, &protos());
        let w = window(&mut a, "flood", 64);
        while on.try_recv() == Err(std::sync::mpsc::TryRecvError::Empty) && !a.gone {
            for _ in 0..2000 {
                a.req(w.top, "set_title", &[s("flood")])
            }
            while a.c.pending() && !a.gone {
                a.pump()
            }
        }
    });
    std::thread::sleep(Duration::from_millis(300));
    // a question the hold answers itself: the desktop here is slow too
    let mut l = vec![];
    for _ in 0..60 {
        let (t, n) = (Instant::now(), b.heard("wl_registry", "global"));
        b.make(1, "get_registry", "wl_registry", &[]);
        if wait(3000, || (b.heard("wl_registry", "global") > n).then_some(())).is_some() {
            l.push(t.elapsed().as_micros())
        }
    }
    drop(stop);
    t.join().unwrap();
    l.sort();
    assert!(l.len() == 60 && l[45] < 20_000, "round trips in microseconds: {:?}", [l.first(), l.get(30), l.get(45), l.last()]);
}
#[test]
fn files_nobody_asked_for_end_only_the_one_that_sends_them() {
    let (mut h, pr) = (Hold::new("files"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut b = App::new(&h.app(), &pr);
    window(&mut b, "other", 64);
    let mut a = App::new(&h.app(), &pr);
    let w = window(&mut a, "bad", 64);
    let f = Rc::new(mem("picture", 64));
    for _ in 0..200 {
        let (m, _) = encode(w.sf, a.ob[&w.sf].rop("damage"), &[R::I(0), R::I(0), R::I(1), R::I(1)]);
        a.c.push(m, vec![f.clone(); 20]);
        a.pump()
    }
    assert!(wait(2000, || {
        a.pump();
        a.gone.then_some(())
    })
    .is_some());
    assert!(h.alive() && b.alive())
}
fn copy(a: &mut App, w: &Win, what: &str) {
    let x = a.make(w.man, "create_data_source", "wl_data_source", &[]);
    a.req(x, "offer", &[s("text/plain;charset=utf-8")]);
    a.req(x, "offer", &[s("x-own/thing")]);
    a.req(w.dev, "set_selection", &[R::Id(x), R::I(a.serial)]);
    let n = a.heard("wl_data_source", "send");
    if wait(700, || (a.heard("wl_data_source", "send") > n).then_some(())).is_some() {
        give(a, what)
    }
}
/// Answers the last question for what was copied.
fn give(a: &mut App, what: &str) {
    let k = a.log.iter().rposition(|l| l.0 == "wl_data_source" && l.1 == "send").unwrap();
    let l = a.log.remove(k);
    if let R::F(f) = &l.2[1] {
        std::fs::File::from(f.try_clone().unwrap()).write_all(what.as_bytes()).unwrap()
    }
}
fn paste(a: &mut App) -> Option<String> {
    let o = wait(1000, || {
        a.pump();
        a.log.iter().rev().find(|l| l.0 == "wl_data_device" && l.1 == "selection").map(|l| l.2[0].clone())
    });
    let Some(R::Id(o)) = o else { return None };
    if o == 0 {
        return None;
    }
    let mut p = [0i32; 2];
    unsafe { libc::pipe2(p.as_mut_ptr(), libc::O_CLOEXEC) };
    let [r, w] = p.map(|p| unsafe { OwnedFd::from_raw_fd(p) });
    a.req(o, "receive", &[s("text/plain;charset=utf-8"), R::F(Rc::new(w))]);
    a.pump();
    a.trip();
    let mut p = libc::pollfd { fd: r.as_raw_fd(), events: libc::POLLIN, revents: 0 };
    unsafe { libc::poll(&mut p, 1, 2000) };
    let mut b = [0u8; 100];
    let n = std::fs::File::from(r).read(&mut b).unwrap();
    Some(String::from_utf8_lossy(&b[..n]).into())
}
#[test]
fn what_was_copied_stays_when_the_app_closes() {
    let (h, pr) = (Hold::new("copy"), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let (mut a, mut b) = (App::new(&h.app(), &pr), App::new(&h.app(), &pr));
    let w = window(&mut a, "letter", 64);
    let v = window(&mut b, "other", 64);
    assert!(d.shows("letter") && d.shows("other"));
    d.say(Do::Focus("letter".into()));
    a.hears("wl_keyboard", "enter");
    copy(&mut a, &w, "a sentence");
    a.trip();
    // one without the keyboard can't put something else there
    let x = b.make(v.man, "create_data_source", "wl_data_source", &[]);
    b.req(x, "offer", &[s("text/plain;charset=utf-8")]);
    b.req(v.dev, "set_selection", &[R::Id(x), R::I(b.serial)]);
    assert!(b.hears("wl_data_source", "cancelled"));
    h.swap(&e, "together");
    drop(a);
    std::thread::sleep(Duration::from_millis(100));
    e.say(Do::Focus("other".into()));
    assert_eq!(wait(8000, || paste(&mut b)).as_deref(), Some("a sentence"));
}
#[test]
fn screens_come_and_go() {
    let (h, pr) = (Hold::new("screens"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut a = App::new(&h.app(), &pr);
    let w = window(&mut a, "letter", 64);
    let outs = |a: &mut App| {
        a.trip();
        a.glob.iter().filter(|g| g.1 == "wl_output").map(|g| g.0).collect::<Vec<_>>()
    };
    assert_eq!(outs(&mut a).len(), 1);
    let first = a.bind("wl_output", 4);
    d.say(Do::Screens(3));
    let l = outs(&mut a);
    assert_eq!(l.len(), 3);
    let o = a.bind_to(l[2], "wl_output", 4);
    a.req(w.top, "set_fullscreen", &[R::Id(o)]);
    assert!(a.alive());
    d.say(Do::Screens(1));
    // it asks for the one that was just taken away, and closes what it had
    let late = a.bind_to(l[2], "wl_output", 4);
    a.req(w.top, "set_fullscreen", &[R::Id(late)]);
    assert!(a.alive());
    assert_eq!(outs(&mut a).len(), 1);
    a.end(o, "release");
    d.say(Do::Screens(0));
    assert!(a.alive());
    d.say(Do::Screens(2));
    assert_eq!(outs(&mut a).len(), 2);
    let e = h.desk("d2");
    h.swap(&e, "together");
    assert_eq!(outs(&mut a).len(), 1);
    a.end(first, "release");
    assert!(a.alive() && e.shows("letter"));
    for d in [&d, &e] {
        assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
    }
}
#[test]
fn the_keeper_ends_and_no_app_notices() {
    let (mut h, pr) = (Hold::new("keeper"), protos());
    let (d, e, f) = (h.desk("d1"), h.desk("d2"), h.desk("d3"));
    h.swap(&d, "");
    let mut l: Vec<App> = (0..5).map(|_| App::new(&h.app(), &pr)).collect();
    for (k, a) in l.iter_mut().enumerate() {
        window(a, &format!("w{k}"), 64);
    }
    assert!((0..5).all(|k| d.shows(&format!("w{k}"))));
    h.manage();
    h.kill(); // a fault
    h.again();
    assert!(h.say("kept").starts_with("kept"));
    assert!(l.iter_mut().all(|a| a.alive()));
    let s = h.swap(&e, "together");
    assert!(s.contains("clients=5") && s.contains("left=[]"), "{s}");
    assert!((0..5).all(|k| e.shows(&format!("w{k}"))));
    assert_eq!(h.say("renew"), "ok\n"); // a newer program
    h.again();
    let mut n = App::new(&h.app(), &pr);
    window(&mut n, "new", 64);
    assert!(e.shows("new"));
    // and in the middle of a change
    h.manage();
    let mut c = UnixStream::connect(h.dir.join("ctl")).unwrap();
    c.write_all(format!("swap {} together\n", f.path.display()).as_bytes()).unwrap();
    std::thread::sleep(Duration::from_millis(3));
    h.kill();
    h.again();
    let s = h.swap(&f, "together");
    assert!(s.contains("left=[]"), "{s}");
    assert!(l.iter_mut().all(|a| a.alive()) && n.alive());
    assert!((0..5).all(|k| f.shows(&format!("w{k}"))));
    for d in [&d, &e, &f] {
        assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
    }
}
#[test]
fn an_app_whose_process_hangs_holds_nobody_up() {
    let (h, pr) = (Hold::new("hang"), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let mut l: Vec<App> = (0..3).map(|_| App::new(&h.app(), &pr)).collect();
    for (k, a) in l.iter_mut().enumerate() {
        window(a, &format!("w{k}"), 64);
    }
    assert!((0..3).all(|k| d.shows(&format!("w{k}"))));
    unsafe { libc::kill(d.pid("w1").unwrap(), libc::SIGSTOP) };
    let t = Instant::now();
    let p = d.pid("w1").unwrap();
    let c = std::thread::scope(|s| {
        let c = s.spawn(|| h.swap(&e, "together"));
        assert!(e.shows("w0") && e.shows("w2"));
        assert!(t.elapsed().as_millis() < (1000.0 * slow()) as u128, "{:?}", t.elapsed());
        c.join().unwrap()
    });
    assert!(c.contains("clients=3"), "{c}");
    unsafe { libc::kill(p, libc::SIGCONT) };
    assert!(e.shows("w1"));
    assert!(l.iter_mut().all(|a| a.alive()))
}
#[test]
fn windows_come_back_in_their_order_with_what_was_said_meanwhile() {
    let (h, pr) = (Hold::new("in-steps"), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let mut l: Vec<App> = (0..8).map(|_| App::new(&h.app(), &pr)).collect();
    for (k, a) in l.iter_mut().enumerate() {
        window(a, &format!("w{k}"), 64);
        assert!(d.shows(&format!("w{k}")));
    }
    let want = [5, 2, 7, 0, 3, 1, 6, 4];
    for k in want {
        d.say(Do::Focus(format!("w{k}")));
        assert!(l[k].hears("wl_keyboard", "enter"));
        nap(80) // one that has the keyboard for no time at all was not used
    }
    // the next one shows itself when the desktop has seen the one before: how fast this computer is doesn't matter
    let swap = |d: &Desk, how: &str, names: &[String]| {
        std::thread::scope(|s| {
            let t = s.spawn(|| h.swap(d, how));
            for k in names {
                h.say("step");
                assert!(wait(3000, || (d.see().shown.last() == Some(k)).then_some(())).is_some(), "{k} of {names:?}: {:?}", d.see().shown)
            }
            t.join().unwrap()
        })
    };
    let names: Vec<String> = want.iter().map(|k| format!("w{k}")).collect();
    let said = swap(&e, "together", &names);
    assert_eq!(e.see().shown, names, "{said}");
    let names: Vec<String> = names.into_iter().rev().collect();
    let said = swap(&d, "together largest", &names);
    assert_eq!(d.see().shown, names, "{said}");
}
/// A day in minutes, or as long as LUMA_FUZZ says: windows by the thousand, changes, and clocks that jump.
#[test]
#[ignore]
fn a_day() {
    let (mut h, pr) = (Hold::new("day"), protos());
    let mut d = [h.desk("d1"), h.desk("d2")];
    h.swap(&d[0], "");
    let mut a = App::new(&h.app(), &pr);
    let w = window(&mut a, "letter", 64);
    let end = Instant::now() + Duration::from_secs(std::env::var("LUMA_FUZZ").ok().and_then(|f| f.parse().ok()).unwrap_or(120));
    let (mut n, mut first, mut last) = (0u64, vec![], vec![]);
    let mut t = now();
    while Instant::now() < end {
        for _ in 0..200 {
            let (sf, xs, top) = one(&mut a, w.comp, w.shm, w.wm, "short", 4096);
            // the picture and its file go too
            for (i, e) in [("wl_buffer", "destroy"), ("wl_shm_pool", "destroy")] {
                for o in a.ob.iter().filter(|o| o.1.name == i).map(|o| *o.0).collect::<Vec<_>>() {
                    a.end(o, e)
                }
            }
            a.end(top, "destroy");
            a.end(xs, "destroy");
            a.end(sf, "destroy");
            n += 1
        }
        let k = (n / 200 % 2) as usize;
        d[1 - k].say(Do::Focus("letter".into()));
        t = t.wrapping_add(40 * 60 * 1000 * 7); // hours between keys
        d[1 - k].say(Do::Key(t, 30, 1));
        d[1 - k].say(Do::Key(t, 30, 0));
        let s = h.swap(&d[k], "keys together");
        assert!(s.contains("left=[]"), "{s}");
        h.say(&format!("keys-end {}", now()));
        h.say(&format!("keys-over {}", now()));
        assert!(a.alive(), "the app is gone");
        assert!(h.alive(), "the keeper is gone");
        assert!(d[k].shows("letter"), "no window after {n}");
        h.manage();
        if n % 2000 == 0 {
            h.kill();
            h.again()
        }
        let m = h.memory();
        if first.len() < 5 {
            first.push(m)
        } else {
            last.push(m)
        }
        if n % 2000 == 200 {
            println!("{n}: {:?} {}", h.all().into_iter().map(memory).collect::<Vec<_>>(), h.say("status").lines().next().unwrap_or(""))
        }
        for d in &mut d {
            assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
        }
    }
    let f = *first.iter().max().unwrap();
    let l = *last.iter().rev().take(5).max().unwrap();
    println!("{n} windows, {} changes, memory {f} kB at first, {l} kB at the end, {} pictures open", n / 200, h.pictures());
    assert!(l < f + 4000)
}
include!("fuzz.rs");
#[test]
fn ending_one_x11_app_leaves_the_others() {
    if let Ok(at) = std::env::var("LUMA_TEST_APP") {
        // all X11 apps come through one program
        std::fs::write(format!("/proc/{}/comm", std::process::id()), "xwayland-satell").unwrap();
        let mut a = App::new(&at.into(), &protos());
        let w = window(&mut a, "xa", 64);
        one(&mut a, w.comp, w.shm, w.wm, "xb", 64);
        while a.alive() {
            nap(10)
        }
        std::process::exit(3)
    }
    let h = Hold::new("many");
    let d = h.desk("d1");
    let end = UnixListener::bind(h.dir.join("x11-end")).unwrap();
    end.set_nonblocking(true).unwrap();
    h.swap(&d, "");
    let mut c = Command::new(std::env::current_exe().unwrap());
    c.args(["--exact", "ending_one_x11_app_leaves_the_others"]).env("LUMA_TEST_APP", h.app());
    let mut p = c.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    assert!(d.shows("xa") && d.shows("xb"));
    d.say(Do::Focus("xb".into()));
    for says in [false, true] {
        let was = d.pid("xb").unwrap();
        assert_ne!(was, p.id() as i32);
        if says {
            d.say(Do::Focus("xa".into()));
            d.say(Do::Out("xb".into()))
        } else {
            d.say(Do::Close("xb".into())); // it hangs: it doesn't even draw any more
            nap(300);
            unsafe { libc::kill(was, libc::SIGKILL) };
        }
        let said = wait(4000, || end.accept().ok()).map(|(mut s, _)| {
            s.set_nonblocking(false).unwrap();
            let mut l = String::new();
            let _ = s.read_to_string(&mut l);
            l
        });
        assert!(said.as_deref().unwrap_or("").starts_with("xb\t"), "{said:?}");
        let new = wait(4000, || d.see().who.iter().find(|w| w.0 != was && w.1.len() == 2).map(|w| w.0));
        assert!(new.is_some() && d.shows("xa") && d.shows("xb"), "the others come back: {:?}", d.see().who);
        d.say(Do::Focus("xb".into()));
    }
    let l: Vec<String> = d.see().names.into_iter().filter(|n| !n.is_empty()).collect();
    assert!(l.len() > 2 && l.iter().all(|n| n.starts_with(&format!("luma-hold/1 {} ", p.id())) && n.contains(" m 0 ")), "{l:?}");
    assert!(p.try_wait().unwrap().is_none(), "all X11 apps are gone");
    let _ = p.kill();
    let _ = p.wait();
}
/// LUMA_OLD_BIN: a luma-hold that speaks another way (`--format`).
#[test]
fn a_keeper_newer_than_the_apps_goes_on_as_the_one_before() {
    if std::env::var_os("LUMA_OLD_BIN").is_none() {
        return;
    }
    let (mut h, pr) = (Hold::new("older"), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let mut a = App::new(&h.app(), &pr);
    window(&mut a, "letter", 64);
    assert!(d.shows("letter"));
    h.manage();
    let f = h.say("format");
    h.kill();
    h.again();
    assert!(a.alive() && h.say("format") == f, "{f:?} {:?}", h.say("format"));
    let s = h.swap(&e, "");
    assert!(s.starts_with("swapped") && e.shows("letter") && a.alive(), "{s}")
}
#[test]
fn the_desktops_menu_a_while_after_the_change() {
    let (_h, _d, e, mut a, _b, mut k) = typing("menu1");
    e.say(Do::Focus("letter".into()));
    nap(2500); // the person looks at the new desktop
    e.say(Do::Blur); // and opens its menu with the mouse
    for n in [25, 30, 31, 28] {
        key(&mut k, n)
    }
    nap(500);
    e.say(Do::Focus("letter".into()));
    nap(300);
    assert!(a.keys().is_empty(), "typed into the desktop's menu, came into the app too: {:?}", a.keys());
}
#[test]
fn what_the_desktops_menu_started_gets_none_of_the_search() {
    let (_h, _d, e, _a, mut b, mut k) = typing("menu2");
    e.say(Do::Focus("letter".into()));
    nap(2500);
    e.say(Do::Blur);
    for n in [25, 30, 31, 28] {
        key(&mut k, n)
    }
    e.say(Do::Focus("other".into())); // what the menu started
    nap(5000);
    assert!(b.keys().is_empty(), "typed into the desktop's menu, came into the next app: {:?}", b.keys());
}
#[test]
fn force_quit_on_an_x11_app_that_is_not_in_use() {
    if let Ok(at) = std::env::var("LUMA_TEST_APP") {
        std::fs::write(format!("/proc/{}/comm", std::process::id()), "xwayland-satell").unwrap();
        let mut a = App::new(&at.into(), &protos());
        let w = window(&mut a, "xa", 64);
        one(&mut a, w.comp, w.shm, w.wm, "xb", 64);
        while a.alive() {
            nap(10)
        }
        std::process::exit(3)
    }
    let h = Hold::new("x11b");
    let d = h.desk("d1");
    let end = UnixListener::bind(h.dir.join("x11-end")).unwrap();
    end.set_nonblocking(true).unwrap();
    h.swap(&d, "");
    let mut c = Command::new(std::env::current_exe().unwrap());
    c.args(["--exact", "force_quit_on_an_x11_app_that_is_not_in_use"]).env("LUMA_TEST_APP", h.app());
    let mut p = c.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    assert!(d.shows("xa") && d.shows("xb"));
    d.say(Do::Focus("xa".into())); // the person works in xa and ends the frozen xb with the kill cursor
    unsafe { libc::kill(d.pid("xb").unwrap(), libc::SIGTERM) };
    let said = wait(4000, || end.accept().ok()).map(|(mut s, _)| {
        s.set_nonblocking(false).unwrap();
        let mut l = String::new();
        let _ = s.read_to_string(&mut l);
        l
    });
    let _ = p.kill();
    let _ = p.wait();
    assert_eq!(said.as_deref(), Some("\t\n"), "nobody knows that it was xb: nothing is killed, and the person hears of it");
}
fn hand(k: &mut UnixStream) {
    let t = now();
    let _ = k.write_all(format!("key {t} 272 1\nkey {t} 272 0\n").as_bytes());
    nap(60)
}
/// "pass" and Enter, or not.
fn secret(k: &mut UnixStream, enter: bool) {
    for n in [25, 30, 31, 31, 28].into_iter().take(4 + enter as usize) {
        key(k, n)
    }
}
#[test]
fn a_password_in_a_prompt_right_after_the_change() {
    let (_h, _d, e, mut a, mut b, mut k) = typing("ask1");
    e.say(Do::Focus("letter".into()));
    nap(400);
    e.say(Do::Blur); // too early to know that it is meant
    nap(100);
    secret(&mut k, true);
    e.say(Do::Focus("letter".into()));
    nap(5000);
    assert_eq!((a.keys(), b.keys()), (vec![], vec![]));
}
/// Whether the desktop reads the keyboard already or not: every letter once and in order, and none in the window that had the keyboard before.
#[test]
fn a_program_that_comes_after_the_change_and_asks_gets_what_is_typed_soon() {
    for reads in [false, true] {
        let (h, _d, e, mut a, _b, mut k) = typing(&format!("ask6{reads}"));
        let mut c = App::new(&h.app(), &protos());
        e.say(Do::Focus("letter".into()));
        key(&mut k, 44);
        window(&mut c, "asks", 64);
        assert!(e.shows("asks"));
        e.say(Do::Focus("asks".into()));
        // real time, not this computer's: a third of a second later the stream has ended and the desktop is the only one that brings a letter
        std::thread::sleep(Duration::from_millis(40));
        for n in [25, 30, 31, 32] {
            let t = now();
            let _ = k.write_all(format!("key {t} {n} 1\nkey {t} {n} 0\n").as_bytes());
            if reads {
                e.say(Do::Key(t, n, 1));
                e.say(Do::Key(t, n, 0))
            }
            std::thread::sleep(Duration::from_millis(4))
        }
        let want = |l: &[u32]| l.iter().flat_map(|k| [(*k, 1), (*k, 0)]).collect::<Vec<_>>();
        wait(3000, || (c.keys().len() == 8).then_some(()));
        assert_eq!((a.keys(), c.keys()), (want(&[44]), want(&[25, 30, 31, 32])), "the desktop reads: {reads}");
        nap(400);
        e.say(Do::Key(now(), 48, 1));
        e.say(Do::Key(now(), 48, 0));
        wait(3000, || (c.keys().len() == 10).then_some(()));
        assert_eq!((a.keys(), c.keys()), (want(&[44]), want(&[25, 30, 31, 32, 48])), "later, the desktop reads: {reads}")
    }
}
/// The desktop reads, and somebody goes on typing past the moment the stream ends (300 ms): there a letter could be lost, or come from both.
#[test]
fn letters_on_both_sides_of_the_end_of_the_stream() {
    let (h, _d, e, mut a, _b, mut k) = typing("ask7");
    let mut c = App::new(&h.app(), &protos());
    e.say(Do::Focus("letter".into()));
    key(&mut k, 44);
    window(&mut c, "asks", 64);
    assert!(e.shows("asks"));
    e.say(Do::Focus("asks".into()));
    let (t0, l) = (Instant::now(), 16..31);
    for n in l.clone() {
        let t = now();
        let _ = k.write_all(format!("key {t} {n} 1\nkey {t} {n} 0\n").as_bytes());
        e.tell.send(Do::Key(t, n, 1)).unwrap();
        e.tell.send(Do::Key(t, n, 0)).unwrap();
        std::thread::sleep(Duration::from_millis(40))
    }
    assert!(t0.elapsed().as_millis() > 500);
    let want = |l: &mut dyn Iterator<Item = u32>| l.flat_map(|k| [(k, 1), (k, 0)]).collect::<Vec<_>>();
    wait(3000, || (c.keys().len() == 30).then_some(()));
    nap(300); // one too many would come now
    assert_eq!((a.keys(), c.keys()), (want(&mut [44].into_iter()), want(&mut l.clone())))
}
#[test]
fn a_menu_opened_and_closed_with_the_mouse_right_after_the_change() {
    let (_h, _d, e, mut a, mut b, mut k) = typing("ask2");
    e.say(Do::Focus("letter".into()));
    nap(300);
    hand(&mut k);
    e.say(Do::Blur);
    secret(&mut k, false);
    hand(&mut k);
    e.say(Do::Focus("letter".into()));
    nap(5000);
    assert_eq!((a.keys(), b.keys()), (vec![], vec![]));
}
#[test]
fn a_prompt_that_is_there_before_the_window_in_use_has_the_keyboard() {
    let (_h, _d, e, mut a, mut b, mut k) = typing("ask3");
    key(&mut k, 44); // still blind: for the app
    nap(1300);
    secret(&mut k, true);
    e.say(Do::Focus("letter".into()));
    nap(5000);
    let (a, b) = (a.keys(), b.keys());
    assert!(b.is_empty() && a.iter().all(|k| k.0 == 44), "{a:?} {b:?}"); // on a busy computer the first one may come too late, too
}
#[test]
fn a_slow_desktop_gives_the_keyboard_late_and_no_letter_is_lost() {
    for n in 0..5 {
        let (_h, _d, e, mut a, _b, mut k) = typing(&format!("ask4-{n}"));
        let t = Instant::now();
        nap(1300);
        secret(&mut k, false);
        nap(1200);
        assert!(a.keys().is_empty());
        e.say(Do::Focus("letter".into()));
        let got = wait(8000, || (a.keys().len() == 8).then_some(()));
        // the hold keeps them for four seconds, from one second after the change on: a computer that stood still for so long says nothing
        if got.is_some() || t.elapsed().as_millis() < 4000 {
            return assert_eq!(a.keys().len(), 8);
        }
        println!("{:?} late, once more", t.elapsed())
    }
}
#[test]
fn a_password_typed_into_the_desktop_before_the_change() {
    for wait in [0, 10_500] {
        let (h, pr) = (Hold::new(&format!("ask5-{wait}")), protos());
        let (d, e) = (h.desk("d1"), h.desk("d2"));
        h.swap(&d, "");
        let mut a = App::new(&h.app(), &pr);
        window(&mut a, "letter", 64);
        assert!(d.shows("letter"));
        d.say(Do::Focus("letter".into()));
        assert!(a.hears("wl_keyboard", "enter"));
        d.say(Do::Blur); // its prompt, or the menu the gallery is in
        nap(100 + wait);
        let t = now();
        nap(200);
        h.say("keys-begin");
        let mut k = UnixStream::connect(h.dir.join("ctl")).unwrap();
        for n in [25, 30, 31, 28] {
            let _ = k.write_all(format!("key {} {n} 1\nkey {} {n} 0\n", t + n, t + n + 1).as_bytes());
        }
        nap(100);
        key(&mut k, 44); // after the click
        let s = h.swap(&e, "keys together");
        assert!(s.starts_with("swapped") && e.shows("letter"), "{s}");
        e.say(Do::Focus("letter".into()));
        nap(300);
        assert_eq!(a.keys(), []);
    }
}
/// Where in the desktop's list of calls something is.
fn at(d: &Desk, i: &str, m: &str) -> Option<usize> {
    wait(2000, || d.see().calls.iter().position(|c| c.0 == i && c.1 == m))
}
#[test]
fn what_prairie_can_do_more_reaches_apps_and_comes_back_after_a_change() {
    let (h, pr) = (Hold::new("offered"), protos());
    let (p, k) = (h.desk("rich"), h.desk("d2"));
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    assert!(a.alive());
    // a window that is not to be seen in recordings, and a file dialog that wants to be tied to it
    let m = a.bind("luma_window_capture_manager_v1", 1);
    let e = a.bind("zxdg_exporter_v2", 1);
    let b = a.bind("ext_background_effect_manager_v1", 1);
    let w = window(&mut a, "secret", 64);
    let c = a.make(m, "get_window_capture", "luma_window_capture_v1", &[R::Id(w.sf)]);
    a.make(b, "get_background_effect", "ext_background_effect_surface_v1", &[R::Id(w.sf)]);
    a.req(c, "set_visibility", &[R::I(1)]);
    a.req(w.sf, "commit", &[]);
    assert!(a.alive());
    assert!(at(&p, "said", "set_visibility 1").is_some(), "the desktop never heard that the window is hidden");
    let x = a.make(e, "export_toplevel", "zxdg_exported_v2", &[R::Id(w.sf)]);
    assert!(a.hears("zxdg_exported_v2", "handle"));
    // a desktop without all that: nothing is asked of it that it doesn't know, and nobody waits for an answer
    h.swap(&k, "");
    assert!(k.shows("secret") && a.alive());
    assert!(k.see().wrong.is_empty(), "{:?}", k.see().wrong);
    assert!(wait(2000, || (a.heard("ext_background_effect_manager_v1", "capabilities") > 0).then_some(())).is_some());
    a.end(x, "destroy");
    let n = a.heard("zxdg_exported_v2", "handle");
    a.make(e, "export_toplevel", "zxdg_exported_v2", &[R::Id(w.sf)]);
    assert!(wait(2000, || (a.heard("zxdg_exported_v2", "handle") > n).then_some(())).is_some(), "the file dialog never opens");
    let mut late = App::new(&h.app(), &pr);
    assert!(late.alive() && !late.glob.iter().any(|g| g.1.starts_with("luma_")), "promised where it isn't");
    // and back: hidden again before its first picture, and the app that came meanwhile hears what there is
    let r = h.desk("rich2");
    h.swap(&r, "");
    assert!(r.shows("secret") && a.alive() && late.alive());
    let hidden = at(&r, "said", "set_visibility 1").expect("visible in recordings after the change");
    assert!(hidden < at(&r, "wl_surface", "attach").unwrap(), "seen for a moment");
    assert_eq!(a.heard("zxdg_exported_v2", "handle"), n + 1, "a second name for the same window");
    assert_eq!(late.glob.iter().filter(|g| g.1 == "luma_window_capture_manager_v1").count(), 1);
    assert_eq!(a.glob.iter().filter(|g| g.1 == "luma_window_capture_manager_v1").count(), 1);
    assert!(r.see().wrong.is_empty() && p.see().wrong.is_empty(), "{:?} {:?}", r.see().wrong, p.see().wrong);
}
/// A chat app that has sent a file and is closed to the tray: what it told a file dialog about its window outlives the window, and the next desktop would end
/// an app that says it of none.
#[test]
fn a_window_that_is_gone_or_hidden_is_not_named_to_the_next_desktop() {
    for how in ["hidden", "closed", "shown again"] {
        let (h, pr) = (Hold::new(&format!("tray{}", how.len())), protos());
        let p = h.desk("rich");
        h.swap(&p, "");
        let mut a = App::new(&h.app(), &pr);
        let e = a.bind("zxdg_exporter_v2", 1);
        let w = window(&mut a, "chat", 64);
        a.make(e, "export_toplevel", "zxdg_exported_v2", &[R::Id(w.sf)]);
        assert!(a.hears("zxdg_exported_v2", "handle") && a.alive());
        hide(&mut a, &w);
        match how {
            "closed" => a.end(w.sf, "destroy"),
            "shown again" => {
                open(&mut a, w.sf, w.shm, w.wm, "chat", 64);
                assert!(p.shows("chat"))
            }
            _ => {}
        }
        assert!(a.alive());
        let mut last = p;
        for n in ["rich2", "d3", "rich4"] {
            let d = h.desk(n);
            h.swap(&d, "");
            assert!(a.alive(), "{how}: the change to {n} has ended the app: {:?}", d.see().wrong);
            if how == "shown again" {
                assert!(d.shows("chat"));
                assert_eq!(at_once(&d, "zxdg_exporter_v2", "export_toplevel"), n != "d3", "{n}")
            }
            assert!(d.see().wrong.is_empty(), "{how} {n}: {:?}", d.see().wrong);
            last = d
        }
        assert_eq!(a.heard("zxdg_exported_v2", "handle"), 1);
        if how != "closed" {
            // and one hidden now can be shown and named once more
            let n = a.heard("zxdg_exported_v2", "handle");
            if how == "hidden" {
                open(&mut a, w.sf, w.shm, w.wm, "chat", 64);
            }
            a.make(e, "export_toplevel", "zxdg_exported_v2", &[R::Id(w.sf)]);
            let named = wait(2000, || (a.heard("zxdg_exported_v2", "handle") > n).then_some(())).is_some();
            assert!(named && a.alive(), "{how}: {named} {:?}", last.see().wrong)
        }
    }
}
fn at_once(d: &Desk, i: &str, m: &str) -> bool {
    d.see().calls.iter().any(|c| c.0 == i && c.1 == m)
}
/// What one desktop said and did stays there: the name of somebody else's window, a tab that was being dragged, a pointer that was moved. The shape comes along.
#[test]
fn what_was_said_to_one_desktop_only_is_not_said_to_the_next() {
    let (h, pr) = (Hold::new("once"), protos());
    let p = h.desk("rich");
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    let (i, g, t, l) = (
        a.bind("zxdg_importer_v2", 1),
        a.bind("xdg_toplevel_drag_manager_v1", 1),
        a.bind("wp_pointer_warp_v1", 1),
        a.bind("luma_window_shape_manager_v1", 1),
    );
    let w = window(&mut a, "dialog", 64);
    let x = a.make(i, "import_toplevel", "zxdg_imported_v2", &[s("rich-window")]);
    a.req(x, "set_parent_of", &[R::Id(w.sf)]);
    let o = a.make(l, "get_window_shape", "luma_window_shape_v1", &[R::Id(w.sf)]);
    a.req(o, "set_aspect_ratio", &[R::I(16), R::I(9), R::I(0), R::I(0)]);
    let c = a.make(w.man, "create_data_source", "wl_data_source", &[]);
    let d = a.make(g, "get_xdg_toplevel_drag", "xdg_toplevel_drag_v1", &[R::Id(c)]);
    a.req(d, "attach", &[R::Id(w.top), R::I(1), R::I(1)]);
    p.say(Do::Click("dialog".into()));
    a.pump();
    let k = *a.ob.iter().find(|o| o.1.name == "wl_pointer").unwrap().0;
    a.req(t, "warp_pointer", &[R::Id(w.sf), R::Id(k), R::I(0), R::I(0), R::I(a.serial)]);
    assert!(a.alive());
    for (i, m) in [("zxdg_imported_v2", "set_parent_of"), ("xdg_toplevel_drag_v1", "attach"), ("said", "set_aspect_ratio 16:9")] {
        assert!(at(&p, i, m).is_some(), "{m} never arrived")
    }
    for n in ["rich2", "d3", "rich4"] {
        let d = h.desk(n);
        h.swap(&d, "");
        assert!(d.shows("dialog") && a.alive() && d.see().wrong.is_empty(), "{n}: {:?}", d.see().wrong);
        for (i, m) in [
            ("zxdg_importer_v2", "import_toplevel"),
            ("zxdg_imported_v2", "set_parent_of"),
            ("xdg_toplevel_drag_v1", "attach"),
            ("wp_pointer_warp_v1", "warp_pointer"),
        ] {
            assert!(!at_once(&d, i, m), "{n} hears {m}")
        }
        assert_eq!(at_once(&d, "said", "set_aspect_ratio 16:9"), n != "d3", "{n}: the shape");
        assert_eq!(a.heard("zxdg_imported_v2", "destroyed"), 1, "{n}: the app doesn't know that the tie is gone, or hears it twice")
    }
}
/// Graphics drivers ask for a new list again and again, and none ever goes away: the thousandth costs what the first did.
#[test]
fn thousands_of_registries_cost_nothing() {
    let (h, pr) = (Hold::new("lists"), protos());
    let p = h.desk("rich");
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    let t = Instant::now();
    for _ in 0..30 {
        for _ in 0..100 {
            a.make(1, "get_registry", "wl_registry", &[]);
        }
        assert!(a.alive())
    }
    let first = t.elapsed();
    assert!(first.as_secs_f64() < 15.0 * slow(), "{first:?}");
    assert_eq!(a.heard("wl_registry", "global") % 3001, 0, "not all heard the same")
}
/// The window of a call that comes in, a note that stays on the desktop: they have a place of their own, and need it again after a change.
#[test]
fn a_window_with_a_place_of_its_own_is_there_again_after_a_change() {
    let (h, pr) = (Hold::new("layer"), protos());
    let (p, k, r) = (h.desk("rich"), h.desk("d2"), h.desk("rich2"));
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    assert!(a.alive());
    let (comp, shm, ls) = (a.bind("wl_compositor", 6), a.bind("wl_shm", 1), a.bind("zwlr_layer_shell_v1", 5));
    let out = a.bind("wl_output", 4);
    let sf = a.make(comp, "create_surface", "wl_surface", &[]);
    let l = a.make(ls, "get_layer_surface", "zwlr_layer_surface_v1", &[R::Id(sf), R::Id(out), R::I(2), s("call")]);
    a.req(l, "set_size", &[R::I(300), R::I(80)]);
    a.req(sf, "commit", &[]);
    assert!(a.hears("zwlr_layer_surface_v1", "configure"));
    let last = |a: &App| a.log.iter().rev().find(|l| l.0 == "zwlr_layer_surface_v1" && l.1 == "configure").map(|l| l.2[0].clone()).unwrap();
    let z = last(&a);
    a.req(l, "ack_configure", &[z]);
    let pool = a.make(shm, "create_pool", "wl_shm_pool", &[R::F(Rc::new(mem("call", 300 * 80 * 4))), R::I(300 * 80 * 4)]);
    let pic = a.make(pool, "create_buffer", "wl_buffer", &[R::I(0), R::I(300), R::I(80), R::I(1200), R::I(0)]);
    a.req(sf, "attach", &[R::Id(pic), R::I(0), R::I(0)]);
    a.req(sf, "commit", &[]);
    assert!(p.shows("call") && a.alive(), "{:?}", p.see().wrong);
    // a desktop that knows no such place: the change doesn't wait for it, and the app lives on
    let t = Instant::now();
    let w = h.swap(&k, "");
    assert!(w.starts_with("swapped") && w.contains("left=[]"), "{w}");
    assert!(t.elapsed().as_millis() < 3000 * slow() as u128, "the change waited for a window that can't come");
    a.req(sf, "commit", &[]);
    assert!(a.alive() && k.see().shown.is_empty() && k.see().wrong.is_empty(), "{:?}", k.see().wrong);
    // and one that does: in its place and size, with the same picture, though the app draws nothing new
    let w = h.swap(&r, "");
    assert!(w.contains("left=[]"), "{w}");
    assert!(r.shows("call") && a.alive(), "{:?}", r.see().wrong);
    assert!(at(&r, "said", "set_size 300 80").unwrap() < at(&r, "wl_surface", "commit").unwrap());
    assert!(r.see().wrong.is_empty() && p.see().wrong.is_empty(), "{:?} {:?}", r.see().wrong, p.see().wrong);
}
/// Tablets are the desktop's: the pen goes up before the desktop does, and the next one's is another.
#[test]
fn a_pen_goes_up_with_its_desktop_and_there_is_one_in_the_next() {
    let (h, pr) = (Hold::new("pen"), protos());
    let (p, k, r) = (h.desk("rich"), h.desk("d2"), h.desk("rich2"));
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    assert!(a.alive());
    let (seat, m) = (a.bind("wl_seat", 8), a.bind("zwp_tablet_manager_v2", 2));
    a.make(m, "get_tablet_seat", "zwp_tablet_seat_v2", &[R::Id(seat)]);
    window(&mut a, "drawing", 64);
    assert!(p.shows("drawing") && a.hears("zwp_tablet_tool_v2", "done"));
    p.say(Do::Pen("drawing".into()));
    assert!(a.hears("zwp_tablet_tool_v2", "pressure") && a.alive());
    let from = a.log.len();
    h.swap(&k, "");
    assert!(a.hears("zwp_tablet_v2", "removed") && a.alive());
    let l: Vec<String> = a.log[from..].iter().filter(|l| l.0.starts_with("zwp_tablet")).map(|l| l.1.clone()).collect();
    assert_eq!(l, ["button", "up", "proximity_out", "frame", "removed", "removed"], "the pen first, then its tablet");
    for i in ["zwp_tablet_tool_v2", "zwp_tablet_v2"] {
        let o = *a.ob.iter().find(|o| o.1.name == i).unwrap().0;
        a.req(o, "destroy", &[]);
        a.ob.remove(&o);
    }
    assert!(a.alive() && k.see().wrong.is_empty(), "{:?}", k.see().wrong);
    let (was, n) = (a.heard("zwp_tablet_tool_v2", "down"), a.heard("zwp_tablet_seat_v2", "tool_added"));
    h.swap(&r, "");
    assert!(r.shows("drawing") && wait(2000, || (a.heard("zwp_tablet_seat_v2", "tool_added") > n).then_some(())).is_some());
    r.say(Do::Pen("drawing".into()));
    assert!(wait(2000, || (a.heard("zwp_tablet_tool_v2", "down") > was).then_some(())).is_some(), "the next desktop's pen draws");
    assert!(a.alive() && r.see().wrong.is_empty() && p.see().wrong.is_empty(), "{:?} {:?}", r.see().wrong, p.see().wrong);
}
/// What GTK tells a GNOME desktop about a window goes with it; in a desktop that doesn't know it the window can still be resized and maximized.
#[test]
fn what_gtk_says_of_a_window_goes_with_it() {
    let (h, pr) = (Hold::new("gtk"), protos());
    let (p, k, r, q) = (h.desk("rich"), h.desk("d2"), h.desk("rich2"), h.desk("rich3"));
    h.swap(&p, "");
    let mut a = App::new(&h.app(), &pr);
    assert!(a.alive());
    let (seat, g) = (a.bind("wl_seat", 8), a.bind("gtk_shell1", 7));
    let w = window(&mut a, "dialog", 64);
    let s = a.make(g, "get_gtk_surface", "gtk_surface1", &[R::Id(w.sf)]);
    a.req(s, "set_modal", &[]);
    assert!(a.alive() && at(&p, "gtk_surface1", "set_modal").is_some());
    assert_eq!(a.heard("gtk_surface1", "configure_edges"), 0, "the desktop says that itself");
    h.swap(&k, "");
    assert!(k.shows("dialog") && a.hears("gtk_surface1", "configure_edges"));
    let e = a.log.iter().rev().find(|l| l.1 == "configure_edges").unwrap().2[0].clone();
    assert!(matches!(e, R::A(e) if e.len() == 16), "every edge can be moved");
    a.req(s, "titlebar_gesture", &[R::I(a.serial), R::Id(seat), R::I(1)]);
    assert!(a.alive() && at(&k, "xdg_toplevel", "set_maximized").is_some(), "a double click on the title bar does nothing");
    h.swap(&r, "");
    assert!(r.shows("dialog") && at(&r, "gtk_surface1", "set_modal").is_some() && !at_once(&r, "gtk_surface1", "titlebar_gesture"));
    a.req(s, "unset_modal", &[]);
    assert!(a.alive());
    h.swap(&q, "");
    assert!(q.shows("dialog") && a.alive() && !at_once(&q, "gtk_surface1", "set_modal"));
    for d in [&p, &k, &r, &q] {
        assert!(d.see().wrong.is_empty(), "{:?}", d.see().wrong)
    }
}
/// The desktop sees this program where it looks for the app: the line says which process it is for, as the kernel said it, the same after a change.
#[test]
fn a_line_says_which_app_it_is_for() {
    let (h, pr) = (Hold::new("who"), protos());
    let (d, e) = (h.desk("d1"), h.desk("d2"));
    h.swap(&d, "");
    let mut a = App::new(&h.app(), &pr);
    window(&mut a, "letter", 64);
    assert!(d.shows("letter") && h.swap(&e, "").starts_with("swapped") && e.shows("letter"));
    let mut b = App::new(&h.app(), &pr);
    assert!(b.alive());
    let me = std::process::id();
    let f = unsafe { OwnedFd::from_raw_fd(libc::syscall(libc::SYS_pidfd_open, me, 0) as i32) };
    let id = std::os::unix::fs::MetadataExt::ino(&std::fs::File::from(f).metadata().unwrap());
    let want = format!("luma-hold/1 {me} {id} a 0 ");
    let l: Vec<String> = [&d, &e].iter().flat_map(|d| d.see().names).filter(|n| !n.is_empty()).collect();
    assert!(l.len() == 3 && l.iter().all(|n| n.starts_with(&want)), "wanted {want}, got {l:?}");
    assert_eq!(l.iter().collect::<std::collections::HashSet<_>>().len(), 3, "each has a name of its own");
}
#[test]
fn apps_hear_only_of_the_picture_formats_every_desktop_takes() {
    let (h, pr) = (Hold::new("formats"), protos());
    let d = h.desk("d1");
    h.swap(&d, "");
    let mut a = App::new(&h.app(), &pr);
    window(&mut a, "letter", 64);
    assert!(d.shows("letter"));
    wait(2000, || (a.heard("wl_shm", "format") >= 2).then_some(()));
    let mut l: Vec<u32> =
        a.log.iter().filter(|l| l.1 == "format").filter_map(|l| if let R::I(f) = l.2[0] { Some(f) } else { None }).collect();
    l.sort();
    l.dedup();
    assert_eq!(l, [0, 1]);
}
#[test]
fn apps_hear_of_the_seats_devices_only_once() {
    let (_h, _d, e, mut a, _b, _k) = typing("seat");
    e.say(Do::Focus("letter".into()));
    nap(1500);
    assert_eq!(a.heard("wl_seat", "capabilities"), 1, "Chromium takes a new keyboard each time");
    assert_eq!((a.heard("wl_keyboard", "enter"), a.heard("wl_keyboard", "leave")), (1, 0));
}
