//! luma-curtain SOCKET: takes its place above everything on every screen of the new desktop and waits. On stdin: "pic FILE NAME:W:H:OFFSET .." shows the last
//! pictures of the desktop before ("up" on stdout when the new desktop has them), "go" lets them dissolve from the top left. The end of stdin ends it.
//! luma-curtain grab: (root) gets the graphics cards ready; every line FILE on stdin copies what the screens show now and answers with such a list.
//! luma-curtain eye FD FD: gets the graphics cards ready; every line "0|1 SOCKET" on stdin puts what the hidden desktop there would show into that file.
#[path = "../eye.rs"]
mod eye;
#[path = "../gl.rs"]
mod gl;
#[path = "../proto.rs"]
#[allow(dead_code)]
mod proto;
#[path = "../screen.rs"]
mod screen;
#[path = "../wire.rs"]
#[allow(dead_code)]
mod wire;
use std::io::{BufRead, Seek, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::fs::OpenOptionsExt;
use std::rc::Rc;
use std::time::Instant;
use wire::{encode, Conn, R};

fn grab() {
    let c = screen::Card::all();
    println!("ready");
    let _ = std::io::stdout().flush();
    for l in std::io::stdin().lock().lines().map_while(|l| l.ok()) {
        let mut s = String::new();
        let mut at = 0;
        let f =
            std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(l.trim());
        if let Ok(mut f) = f {
            for x in c.iter().flat_map(|c| c.read()) {
                if f.write_all(&x.data).is_err() {
                    break;
                }
                s += &format!(" {}:{}:{}:{at}", x.name, x.w, x.h);
                at += x.data.len()
            }
        }
        println!("{}", if s.is_empty() { "none" } else { s.trim() });
        let _ = std::io::stdout().flush();
    }
}
fn eye(fds: &[i32]) {
    let c = eye::cards();
    println!("ready");
    let _ = std::io::stdout().flush();
    let mut f: Vec<std::fs::File> = fds.iter().map(|f| unsafe { std::fs::File::from_raw_fd(*f) }).collect();
    for l in std::io::stdin().lock().lines().map_while(|l| l.ok()) {
        let mut s = String::new();
        let (k, p) = l.split_once(' ').unwrap_or(("0", ""));
        match (f.get_mut((k == "1") as usize), eye::look(p, &c)) {
            (Some(f), Ok(v)) => {
                let _ = f.seek(std::io::SeekFrom::Start(0));
                let mut at = 0;
                for x in v {
                    if f.write_all(&x.data).is_err() {
                        break;
                    }
                    s += &format!(" {}:{}:{}:{at}", x.crtc, x.w, x.h);
                    at += x.data.len()
                }
            }
            (_, Err(e)) => eprintln!("{e}"),
            _ => {}
        }
        println!("{}", if s.is_empty() { "none" } else { s.trim() });
        let _ = std::io::stdout().flush();
    }
}
/// luma-curtain test NODE [W H]: is a picture in the card's own order read back as it was drawn? Two of them on top of each other, as a screen with a video plane has them.
fn test(node: &str, w: u32, h: u32) -> Result<(), String> {
    let t0 = Instant::now();
    let mut ms = {
        let mut last = t0;
        move |what: &str| {
            let n = Instant::now();
            println!("{what}: {:.1} ms", (n - last).as_secs_f64() * 1e3);
            last = n
        }
    };
    let g = gl::Gl::open(std::fs::File::options().read(true).write(true).open(node).map_err(|e| e.to_string())?.into())?;
    ms("ready");
    println!("{}", g.name());
    let mut a = vec![0u8; (w * h * 4) as usize];
    for (k, p) in a.chunks_exact_mut(4).enumerate() {
        let (x, y) = (k as u32 % w, k as u32 / w);
        p.copy_from_slice(&[(x * 7) as u8, (y * 5) as u8, (x ^ y) as u8, 255])
    }
    let t = g.upload(w, h, &a);
    let m = g.target_in(w, h, true)?;
    if !g.draw(&m, w, h, t, 0.) {
        return Err("not drawn".into());
    }
    ms("drawn");
    println!("order {:x}, line {}", m.modifier, m.stride);
    let plane = |src: [f32; 4], at: [f32; 4]| -> Result<gl::Plane, String> {
        Ok(gl::Plane {
            format: gl::XR24,
            w,
            h,
            modifier: (m.modifier != 0x00ff_ffff_ffff_ffff).then_some(m.modifier),
            fds: vec![m.fd.try_clone().map_err(|e| e.to_string())?],
            offsets: [0; 4],
            pitches: [m.stride, 0, 0, 0],
            src,
            at,
        })
    };
    let (fw, fh) = (w as f32, h as f32);
    let b = g.read(w, h, &[plane([0., 0., fw, fh], [0., 0., fw, fh])?])?;
    ms("read back");
    let bad = a.chunks_exact(4).zip(b.chunks_exact(4)).filter(|(a, b)| a[..3] != b[..3]).count();
    println!("different: {bad} of {}", w * h);
    let (q, v) = (w / 4, h / 4);
    let c =
        g.read(w, h, &[plane([0., 0., fw, fh], [0., 0., fw, fh])?, plane([0., 0., q as f32, v as f32], [100., 50., q as f32, v as f32])?])?;
    let bad2 = (0..w * h)
        .filter(|k| {
            let (x, y) = (k % w, k / w);
            let f = if (100..100 + q).contains(&x) && (50..50 + v).contains(&y) { (y - 50) * w + x - 100 } else { *k };
            c[(k * 4) as usize..][..3] != a[(f * 4) as usize..][..3]
        })
        .count();
    println!("with a second plane, different: {bad2}");
    ms("second");
    for k in 1..=10 {
        g.draw(&m, w, h, t, k as f32 / 10.);
    }
    ms("ten steps of the dissolve");
    if bad + bad2 == 0 {
        Ok(())
    } else {
        Err("jumbled".into())
    }
}
struct Picture {
    ids: [u32; 2],
    free: [bool; 2],
    w: usize,
    h: usize,
    how: How,
}
enum How {
    Memory(&'static mut [u8]),
    Card(u32, [gl::Made; 2]),
}
/// One screen: its surface, and what is shown there.
struct Out {
    out: u32,
    name: String,
    turn: u32,
    surf: u32,
    layer: u32,
    port: u32,
    conf: Option<(u32, u32, u32)>,
    cb: u32,
    drawn: bool,
    gone: bool,
    pic: Option<Picture>,
    data: Vec<u8>,
}
struct C {
    c: Conn,
    dma: u32,
    next: u32,
    globals: Vec<(u32, String, u32)>,
    outs: Vec<Out>,
    synced: bool,
}
const REG: u32 = 2;
const COMP: u32 = 4;
const SHM: u32 = 5;
const LSH: u32 = 6;
impl C {
    fn id(&mut self) -> u32 {
        self.next += 1;
        self.next - 1
    }
    fn req(&mut self, o: u32, op: u16, a: &[R]) {
        let (b, f) = encode(o, op, a);
        self.c.push(b, f)
    }
    fn wait(&mut self, ms: i32) {
        self.wait_or(ms, -1);
    }
    /// Also ends when there is something to read from `other`.
    fn wait_or(&mut self, ms: i32, other: i32) -> bool {
        self.c.flush();
        let pf = |fd| libc::pollfd { fd, events: libc::POLLIN, revents: 0 };
        let mut p = [pf(self.c.raw()), pf(other)];
        unsafe { libc::poll(p.as_mut_ptr(), 2, ms) };
        let more = p[1].revents != 0;
        if p[0].revents == 0 {
            return more;
        }
        self.c.read();
        if self.c.eof {
            std::process::exit(1)
        }
        while self.c.inb.len() >= 8 {
            let g = |b: &[u8], o: usize| u32::from_ne_bytes(b[o..o + 4].try_into().unwrap());
            let text = |b: &[u8], o: usize| {
                let n = g(b, o) as usize;
                String::from_utf8_lossy(&b[o + 4..o + 3 + n.max(1)]).to_string()
            };
            let (id, w) = (g(&self.c.inb, 0), g(&self.c.inb, 4));
            let l = (w >> 16) as usize;
            if l < 8 || self.c.inb.len() < l {
                break;
            }
            let m: Vec<u8> = self.c.inb.drain(..l).collect();
            let op = w & 0xffff;
            match (id, op) {
                (1, 0) => {
                    eprintln!("curtain error {}", String::from_utf8_lossy(&m[20..]));
                    std::process::exit(1)
                }
                (REG, 0) => {
                    let s = text(&m, 12);
                    let v = g(&m, l - 4);
                    self.globals.push((g(&m, 8), s, v))
                }
                (3, 0) => self.synced = true,
                _ => {
                    for o in &mut self.outs {
                        if id == o.out {
                            match op {
                                0 => o.turn = g(&m, l - 4),
                                4 => o.name = text(&m, 8),
                                _ => {}
                            }
                        }
                        if id == o.layer {
                            match op {
                                0 => o.conf = Some((g(&m, 8), g(&m, 12), g(&m, 16))),
                                _ => o.gone = true,
                            }
                        }
                        if id == o.cb && op == 0 {
                            o.drawn = true
                        }
                        if let Some(p) = &mut o.pic {
                            for k in 0..2 {
                                if id == p.ids[k] {
                                    p.free[k] = true
                                }
                            }
                        }
                    }
                }
            }
        }
        more
    }
    fn bind(&mut self, n: &str, v: u32, id: u32) -> bool {
        let Some(g) = self.globals.iter().find(|g| g.1 == n).cloned() else { return false };
        self.bind_nr(g, v, id);
        true
    }
    fn bind_nr(&mut self, g: (u32, String, u32), v: u32, id: u32) {
        let mut s = g.1.into_bytes();
        s.push(0);
        self.req(REG, 0, &[R::I(g.0), R::NewGen(s, v.min(g.2), id)])
    }
    /// Two pictures in plain memory.
    fn memory(&mut self, w: usize, h: usize) -> Picture {
        let n = w * h * 4;
        let m = unsafe { OwnedFd::from_raw_fd(libc::memfd_create(c"curtain".as_ptr(), libc::MFD_CLOEXEC)) };
        unsafe { libc::ftruncate(m.as_raw_fd(), (n * 2) as i64) };
        let mem = unsafe {
            std::slice::from_raw_parts_mut(libc::mmap(std::ptr::null_mut(), n * 2, 3, libc::MAP_SHARED, m.as_raw_fd(), 0) as *mut u8, n * 2)
        };
        let i = |x: usize| R::I(x as u32);
        let pool = self.id();
        self.req(SHM, 0, &[R::Id(pool), R::F(Rc::new(m)), i(n * 2)]);
        let ids = [self.id(), self.id()];
        for (k, b) in ids.iter().enumerate() {
            self.req(pool, 0, &[R::Id(*b), i(k * n), i(w), i(h), i(w * 4), R::I(0)])
        }
        Picture { ids, free: [true; 2], w, h, how: How::Memory(mem) }
    }
    /// Two pictures on the graphics card, if the desktop takes them: big screens dissolve smoothly and the processor rests.
    fn card(&mut self, g: &gl::Gl, w: usize, h: usize, data: &[u8]) -> Option<Picture> {
        let (a, b) = (g.target(w as u32, h as u32).map_err(|e| eprintln!("curtain: {e}")).ok()?, g.target(w as u32, h as u32).ok()?);
        let mut ids = [0; 2];
        for (k, m) in [&a, &b].iter().enumerate() {
            let p = self.id();
            self.req(self.dma, 1, &[R::Id(p)]);
            let f = m.fd.try_clone().ok()?;
            self.req(p, 1, &[R::F(Rc::new(f)), R::I(0), R::I(0), R::I(m.stride), R::I((m.modifier >> 32) as u32), R::I(m.modifier as u32)]);
            // asked first: a desktop that does not want it says so, and memory is taken instead
            self.req(p, 2, &[R::I(w as u32), R::I(h as u32), R::I(gl::AR24), R::I(0)]);
            ids[k] = self.answer(p)?;
        }
        let t = g.upload(w as u32, h as u32, data);
        g.draw(&a, w as u32, h as u32, t, 0.).then_some(Picture { ids, free: [true; 2], w, h, how: How::Card(t, [a, b]) })
    }
    /// zwp_linux_buffer_params_v1: created (with a number of the desktop's choice) or failed.
    fn answer(&mut self, p: u32) -> Option<u32> {
        let t = Instant::now();
        while t.elapsed().as_millis() < 400 {
            self.c.flush();
            let mut q = libc::pollfd { fd: self.c.raw(), events: libc::POLLIN, revents: 0 };
            if unsafe { libc::poll(&mut q, 1, 50) } < 1 {
                continue;
            }
            self.c.read();
            if self.c.eof {
                std::process::exit(1)
            }
            let mut at = 0;
            while self.c.inb.len() >= at + 8 {
                let g = |o: usize| u32::from_ne_bytes(self.c.inb[at + o..at + o + 4].try_into().unwrap());
                let (id, w) = (g(0), g(4));
                let l = (w >> 16) as usize;
                if l < 8 || self.c.inb.len() < at + l {
                    break;
                }
                if id == p {
                    let r = if w & 0xffff == 0 { Some(g(8)) } else { None };
                    self.c.inb.drain(at..at + l);
                    return r;
                }
                at += l
            }
        }
        None
    }
    fn draw(&mut self, k: usize, g: Option<&gl::Gl>, t: f32) {
        let i = R::I;
        let o = &mut self.outs[k];
        let Some(p) = &mut o.pic else { return };
        if o.gone {
            return;
        }
        let Some(f) = p.free.iter().position(|f| *f) else { return };
        p.free[f] = false;
        let (w, h) = (p.w, p.h);
        let b = p.ids[f];
        match &mut p.how {
            How::Card(x, m) => {
                if let Some(g) = g {
                    g.draw(&m[f], w as u32, h as u32, *x, t);
                }
            }
            How::Memory(mem) => {
                let n = w * h * 4;
                let d = &mut mem[f * n..(f + 1) * n];
                let pic = &o.data;
                if t <= 0. {
                    for (d, p) in d.chunks_exact_mut(4).zip(pic.chunks_exact(4)) {
                        d.copy_from_slice(&[p[0], p[1], p[2], 255])
                    }
                } else {
                    let line: Vec<f32> = (0..w).map(|x| x as f32 / w as f32 * 0.5).collect(); // 0 top left, 1 bottom right
                    for (y, (d, p)) in d.chunks_exact_mut(w * 4).zip(pic.chunks_exact(w * 4)).enumerate() {
                        let v = y as f32 / h as f32 * 0.5 - t * 1.35 + 0.35;
                        for ((d, p), u) in d.chunks_exact_mut(4).zip(p.chunks_exact(4)).zip(&line) {
                            let a = (((u + v) / 0.35).clamp(0., 1.) * 256.) as u32;
                            for q in 0..3 {
                                d[q] = (p[q] as u32 * a >> 8) as u8
                            }
                            d[3] = (a * 255 >> 8) as u8;
                        }
                    }
                }
            }
        }
        let (surf, layer, port, turn) = (o.surf, o.layer, o.port, o.turn);
        o.drawn = false;
        let conf = o.conf;
        let cb = self.id();
        self.outs[k].cb = cb;
        if let Some((s, lw, lh)) = conf {
            if s != 0 {
                self.req(layer, 6, &[i(s)]);
                self.outs[k].conf = Some((0, lw, lh))
            }
            if port != 0 && lw > 0 && lh > 0 {
                self.req(port, 2, &[i(lw), i(lh)])
            }
        }
        self.req(surf, 7, &[i(turn)]);
        self.req(surf, 1, &[R::Id(b), i(0), i(0)]);
        self.req(surf, 2, &[i(0), i(0), i(0x3fff_ffff), i(0x3fff_ffff)]);
        self.req(surf, 3, &[R::Id(cb)]);
        self.req(surf, 6, &[]);
        self.c.flush();
    }
    fn all(&self, f: impl Fn(&Out) -> bool) -> bool {
        self.outs.iter().all(|o| o.gone || o.pic.is_none() || f(o))
    }
}
/// luma-curtain use SOCKET APP TITLE: gives the keyboard to that window, in a desktop where no script of ours runs (Hyprland, COSMIC), the way a taskbar does it.
fn use_window(sock: &str, app: &str, title: &str) -> Result<(), String> {
    let mut c = Conn::new(OwnedFd::from(std::os::unix::net::UnixStream::connect(sock).map_err(|e| e.to_string())?));
    let mut send = |c: &mut Conn, o: u32, op: u16, a: &[R]| {
        let (b, f) = encode(o, op, a);
        c.push(b, f)
    };
    send(&mut c, 1, 1, &[R::Id(2)]);
    send(&mut c, 1, 0, &[R::Id(3)]);
    let mut next = 4;
    let mut globals: Vec<(u32, String, u32)> = vec![];
    let (mut seat, mut list, mut info, mut boss) = (0, 0, 0, 0);
    let mut wins: Vec<(u32, String, String)> = vec![];
    let mut last = 3;
    let mut step = 0;
    let t = Instant::now();
    while t.elapsed().as_millis() < 700 {
        c.flush();
        let mut p = libc::pollfd { fd: c.raw(), events: libc::POLLIN, revents: 0 };
        if unsafe { libc::poll(&mut p, 1, 100) } < 1 {
            continue;
        }
        c.read();
        if c.eof {
            return Err("closed".into());
        }
        while c.inb.len() >= 8 {
            let g = |b: &[u8], o: usize| u32::from_ne_bytes(b[o..o + 4].try_into().unwrap());
            let text = |b: &[u8], o: usize| {
                let n = g(b, o) as usize;
                String::from_utf8_lossy(&b[o + 4..o + 3 + n.max(1)]).to_string()
            };
            let l = (g(&c.inb, 4) >> 16) as usize;
            if l < 8 || c.inb.len() < l {
                break;
            }
            let m: Vec<u8> = c.inb.drain(..l).collect();
            let (id, op) = (g(&m, 0), g(&m, 4) & 0xffff);
            let wlr = info == 0;
            if id == 1 && op == 0 {
                return Err(String::from_utf8_lossy(&m[20..]).trim_end_matches('\0').into());
            }
            if id == 2 && op == 0 {
                globals.push((g(&m, 8), text(&m, 12), g(&m, l - 4)))
            }
            if id == list && list != 0 && op == 0 {
                wins.push((g(&m, 8), String::new(), String::new()))
            }
            if let Some(w) = wins.iter_mut().find(|w| w.0 == id) {
                match (wlr, op) {
                    (true, 0) | (false, 2) => w.2 = text(&m, 8),
                    (true, 1) | (false, 3) => w.1 = text(&m, 8),
                    _ => {}
                }
            }
            if id == last && op == 0 {
                step += 1;
                if step == 1 {
                    let mut bind = |c: &mut Conn, n: &str, v: u32| {
                        let Some(x) = globals.iter().find(|g| g.1 == n) else { return 0 };
                        let mut s = n.as_bytes().to_vec();
                        s.push(0);
                        let i = next;
                        next += 1;
                        send(c, 2, 0, &[R::I(x.0), R::NewGen(s, v.min(x.2), i)]);
                        i
                    };
                    seat = bind(&mut c, "wl_seat", 1);
                    list = bind(&mut c, "zwlr_foreign_toplevel_manager_v1", 1);
                    if list == 0 {
                        boss = bind(&mut c, "zcosmic_toplevel_manager_v1", 1);
                        info = bind(&mut c, "zcosmic_toplevel_info_v1", 2);
                        list = bind(&mut c, "ext_foreign_toplevel_list_v1", 1);
                        if list == 0 || info == 0 || boss == 0 {
                            return Err("no list of windows".into());
                        }
                    }
                    last = next;
                    next += 1;
                    send(&mut c, 1, 0, &[R::Id(last)]);
                } else if step == 2 {
                    let w = wins
                        .iter()
                        .find(|w| w.1 == app && w.2.replace(['\t', '\n'], " ") == title)
                        .or_else(|| wins.iter().find(|w| w.1 == app))
                        .ok_or("no such window")?
                        .0;
                    if wlr {
                        send(&mut c, w, 4, &[R::Id(seat)])
                    } else {
                        let i = next;
                        next += 1;
                        send(&mut c, info, 1, &[R::Id(i), R::Id(w)]);
                        send(&mut c, boss, 2, &[R::Id(i), R::Id(seat)])
                    }
                    last = next;
                    next += 1;
                    send(&mut c, 1, 0, &[R::Id(last)]);
                } else {
                    return Ok(());
                }
            }
        }
    }
    Err("no answer".into())
}
fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a[1] == "use" {
        if let Err(e) = use_window(&a[2], a.get(3).map(|s| s.as_str()).unwrap_or(""), a.get(4).map(|s| s.as_str()).unwrap_or("")) {
            eprintln!("the keyboard: {e}");
            std::process::exit(1)
        }
        return;
    }
    if a[1] == "grab" {
        return grab();
    }
    if a[1] == "eye" {
        return eye(&a[2..].iter().filter_map(|x| x.parse().ok()).collect::<Vec<_>>());
    }
    if a[1] == "test" {
        let n = |k: usize, d| a.get(k).and_then(|x| x.parse().ok()).unwrap_or(d);
        match test(&a[2], n(3, 3840), n(4, 2160)) {
            Ok(()) => println!("good"),
            Err(e) => {
                println!("BAD {e}");
                std::process::exit(1)
            }
        }
        return;
    }
    let s = loop {
        if let Ok(s) = std::os::unix::net::UnixStream::connect(&a[1]) {
            break s;
        }
        std::thread::sleep(std::time::Duration::from_millis(3))
    };
    let mut c = C { c: Conn::new(OwnedFd::from(s)), dma: 0, next: 7, globals: vec![], outs: vec![], synced: false };
    let i = R::I;
    c.req(1, 1, &[R::Id(REG)]);
    c.req(1, 0, &[R::Id(3)]);
    while !c.synced {
        c.wait(1000)
    }
    if !c.globals.iter().any(|g| g.1 == "zwlr_layer_shell_v1") {
        eprintln!("no layer shell here: plain cut");
        std::process::exit(2)
    }
    c.bind("wl_compositor", 4, COMP);
    c.bind("wl_shm", 1, SHM);
    c.bind("zwlr_layer_shell_v1", 1, LSH); // numbers follow each other without a hole: the protocol wants it so
    let own = |c: &mut C, n: &str, v| {
        if c.globals.iter().any(|g| g.1 == n) {
            let i = c.id();
            c.bind(n, v, i);
            i
        } else {
            0
        }
    };
    let view = own(&mut c, "wp_viewporter", 1);
    c.dma = own(&mut c, "zwp_linux_dmabuf_v1", 3);
    let region = c.id();
    c.req(COMP, 1, &[R::Id(region)]);
    for g in c.globals.clone().into_iter().filter(|g| g.1 == "wl_output") {
        let out = c.id();
        c.bind_nr(g, 4, out);
        let surf = c.id();
        c.req(COMP, 0, &[R::Id(surf)]);
        let mut port = 0;
        if view != 0 {
            port = c.id();
            c.req(view, 1, &[R::Id(port), R::Id(surf)])
        }
        let layer = c.id();
        c.req(LSH, 0, &[R::Id(layer), R::Id(surf), R::Id(out), i(3), R::S(Some(b"luma-curtain\0".to_vec()))]);
        c.req(layer, 1, &[i(15)]);
        c.req(layer, 2, &[i(u32::MAX)]);
        c.req(surf, 5, &[R::Id(region)]); /* clicks go through */
        c.req(surf, 6, &[]);
        c.outs.push(Out {
            out,
            name: String::new(),
            turn: 0,
            surf,
            layer,
            port,
            conf: None,
            cb: 0,
            drawn: false,
            gone: false,
            pic: None,
            data: vec![],
        });
    }
    while !c.outs.iter().all(|o| o.gone || o.conf.is_some()) {
        c.wait(1000)
    }
    let g = if c.dma != 0 && std::env::var("LUMA_CURTAIN_MEMORY").is_err() { card() } else { None };
    // everything is in its place: now the pictures
    let mut line = vec![];
    let mut next = |c: &mut C, ms: i32| -> Option<String> {
        loop {
            if let Some(e) = line.iter().position(|b| *b == b'\n') {
                return Some(String::from_utf8_lossy(&line.drain(..=e).collect::<Vec<u8>>()).trim().into());
            }
            let t = Instant::now();
            while !c.wait_or(ms, 0) {
                if ms >= 0 && t.elapsed().as_millis() as i32 >= ms {
                    return None;
                }
            }
            let mut b = [0u8; 4096];
            let n = unsafe { libc::read(0, b.as_mut_ptr() as _, 4096) };
            if n <= 0 {
                std::process::exit(0)
            }
            line.extend_from_slice(&b[..n as usize]);
        }
    };
    let l = next(&mut c, -1).unwrap();
    let mut f = l.split(' ');
    if f.next() != Some("pic") {
        return;
    }
    let file = std::fs::read(f.next().unwrap_or("")).unwrap_or_default();
    let shots: Vec<(String, usize, usize, usize)> = f
        .filter_map(|x| {
            let mut p = x.rsplitn(4, ':');
            let mut n = || p.next()?.parse::<usize>().ok();
            let (o, h, w) = (n()?, n()?, n()?);
            Some((p.next()?.to_string(), w, h, o))
        })
        .filter(|s| s.1 * s.2 > 0 && s.3 + s.1 * s.2 * 4 <= file.len())
        .collect();
    for k in 0..c.outs.len() {
        let o = &c.outs[k];
        let one = shots.len() == 1 && c.outs.len() == 1;
        let Some(s) = shots.iter().find(|s| s.0 == o.name || one) else { continue };
        let (w, h) = (s.1, s.2);
        let data = file[s.3..s.3 + w * h * 4].to_vec();
        let p = match &g {
            Some(g) => c.card(g, w, h, &data),
            None => None,
        };
        let p = p.unwrap_or_else(|| c.memory(w, h));
        if matches!(p.how, How::Memory(_)) {
            c.outs[k].data = data
        }
        c.outs[k].pic = Some(p);
        c.draw(k, g.as_ref(), 0.)
    }
    drop(file);
    // it counts as up when the desktop has drawn a picture with it, which every hidden desktop does as if it were seen
    let t = Instant::now();
    while !c.all(|o| o.drawn) && t.elapsed().as_millis() < 300 {
        c.wait(20)
    }
    println!("up");
    std::io::stdout().flush().ok();
    next(&mut c, 8000);
    // the time runs from the first picture the desktop really shows: one that needs long for it (COSMIC without a graphics card) would make a cut of it otherwise
    for k in 0..c.outs.len() {
        c.draw(k, g.as_ref(), 0.004)
    }
    let t = Instant::now();
    while !c.all(|o| o.drawn) && t.elapsed().as_millis() < 2500 {
        c.wait(5)
    }
    let t0 = Instant::now();
    let dur = 0.7;
    let mut n = 0;
    loop {
        let t = t0.elapsed().as_secs_f32() / dur;
        if t >= 1. {
            break;
        }
        let e = t * t * (3. - 2. * t);
        let t1 = Instant::now();
        while !c.outs.iter().any(|o| o.pic.is_some() && !o.gone && o.drawn) && t1.elapsed().as_millis() < 50 {
            c.wait(10)
        }
        for k in 0..c.outs.len() {
            if c.outs[k].drawn || t1.elapsed().as_millis() >= 50 {
                c.draw(k, g.as_ref(), e);
                n += 1
            }
        }
        if c.all(|_| false) {
            break;
        }
    }
    if std::env::var("LUMA_CURTAIN_TIMES").is_ok() {
        eprintln!(
            "{n} pictures in {:.2} s, {}, {:?}",
            t0.elapsed().as_secs_f32(),
            if c.outs.iter().any(|o| matches!(o.pic.as_ref().map(|p| &p.how), Some(How::Card(..)))) { "on the card" } else { "in memory" },
            c.outs.iter().map(|o| (&o.name, o.turn, o.conf)).collect::<Vec<_>>()
        )
    }
    for o in 0..c.outs.len() {
        let (l, s) = (c.outs[o].layer, c.outs[o].surf);
        c.req(l, 7, &[]);
        c.req(s, 0, &[])
    }
    c.c.flush();
}
/// The graphics card for drawing: the first one that is there, never a processor pretending to be one.
fn card() -> Option<gl::Gl> {
    let mut l: Vec<_> =
        std::fs::read_dir("/dev/dri").ok()?.flatten().map(|e| e.path()).filter(|p| p.to_string_lossy().contains("renderD")).collect();
    l.sort();
    l.iter().find_map(|p| {
        let f = std::fs::File::options().read(true).write(true).open(p).ok()?;
        let g = gl::Gl::open(f.into()).ok()?;
        let n = g.name();
        if n.contains("llvmpipe") || n.contains("softpipe") {
            None
        } else {
            Some(g)
        }
    })
}
