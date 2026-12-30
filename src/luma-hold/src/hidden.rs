//! libluma-hidden.so, preloaded into a compositor that would not start whole while its login session is not on the screen. KWin has no
//! screens then, so Plasma's panels wait for the moment they are seen; Hyprland does not start at all. A question "would this mode work?" is
//! answered yes as long as the kernel says only "not your turn"; a picture it wants to show counts as shown at the screen's next refresh, so
//! panels and wallpaper are drawn before anybody sees them; and libseat users (Hyprland) are told their session is active. Nothing else changes; the first real picture comes when the session really is shown.
//! A GNOME Shell starts by itself, but asleep: it woke up only on the screen, in the middle of the change, and set up its screens a second time. Told that its
//! session is active it is awake and drawn before, and the change costs it nothing.
//! It takes itself out of the environment, so programs the desktop starts never load it.
use std::collections::BTreeMap;
use std::ffi::{c_char, c_int, c_ulong, c_void};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::sync::Mutex;
type P = *mut c_void;
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Listener {
    enable: extern "C" fn(P, P),
    disable: extern "C" fn(P, P),
}
struct Me {
    l: Listener,
    data: P,
    on: bool,
    real: bool,
}
static SHELL: AtomicBool = AtomicBool::new(false); // a GNOME Shell, which finds its own way without 3D
static SHOWN: AtomicBool = AtomicBool::new(false); // once it has really had the screen nothing is touched any more

#[used]
#[link_section = ".init_array"]
static INIT: extern "C" fn() = init;
extern "C" fn init() {
    unsafe {
        let me = std::env::current_exe().ok().and_then(|e| e.file_name().map(|n| n.to_string_lossy().into_owned())).unwrap_or_default();
        SHELL.store(me == "gnome-shell", SeqCst);
        HYPRLAND.store(me == "Hyprland", SeqCst);
        if me == "cosmic-comp" {
            COSMIC.store(true, SeqCst);
            libc::unsetenv(c"LD_PRELOAD".as_ptr());
            trap::on();
            return;
        }
        if !libc::dlsym(libc::RTLD_DEFAULT, c"drmModeAtomicCommit".as_ptr()).is_null() {
            libc::unsetenv(c"LD_PRELOAD".as_ptr());
        }
    }
} // a launcher in front passes it on
static HYPRLAND: AtomicBool = AtomicBool::new(false);
/// Hyprland has an X server of its own and names it to every program it starts; an app that went there would end with Hyprland. They get the one that stays.
#[no_mangle]
pub unsafe extern "C" fn setenv(name: *const c_char, value: *const c_char, over: c_int) -> c_int {
    let real: extern "C" fn(*const c_char, *const c_char, c_int) -> c_int = std::mem::transmute(next(c"setenv".as_ptr()));
    let ours = HYPRLAND.load(SeqCst) && !name.is_null() && std::ffi::CStr::from_ptr(name) == c"DISPLAY";
    real(name, if ours { c":0".as_ptr() } else { value }, over)
}
/// GNOME Shell and Prairie ask the login service through GLib whether their session is on the screen. "Yes" until it really is; from then on the truth.
#[no_mangle]
pub unsafe extern "C" fn g_dbus_proxy_get_cached_property(p: P, name: *const c_char) -> P {
    let real: extern "C" fn(P, *const c_char) -> P = std::mem::transmute(next(c"g_dbus_proxy_get_cached_property".as_ptr()));
    let v = real(p, name);
    if v.is_null() || SHOWN.load(SeqCst) || std::ffi::CStr::from_ptr(name) != c"Active" {
        return v;
    }
    let of: extern "C" fn(P) -> *const c_char = std::mem::transmute(next(c"g_dbus_proxy_get_interface_name".as_ptr()));
    if std::ffi::CStr::from_ptr(of(p)) != c"org.freedesktop.login1.Session" {
        return v;
    }
    let (yes, keep, drop): (extern "C" fn(c_int) -> P, extern "C" fn(P) -> P, extern "C" fn(P)) = (
        std::mem::transmute(next(c"g_variant_new_boolean".as_ptr())),
        std::mem::transmute(next(c"g_variant_ref_sink".as_ptr())),
        std::mem::transmute(next(c"g_variant_unref".as_ptr())),
    );
    drop(v);
    keep(yes(1))
}
unsafe fn next(n: *const c_char) -> P {
    let p = libc::dlsym(libc::RTLD_NEXT, n);
    if p.is_null() {
        libc::abort()
    }
    p
}

extern "C" fn enable(s: P, d: P) {
    let m = unsafe { &mut *(d as *mut Me) };
    m.real = true;
    m.on = true;
    (m.l.enable)(s, m.data)
}
extern "C" fn disable(s: P, d: P) {
    let m = unsafe { &mut *(d as *mut Me) };
    if !m.real {
        let ack: extern "C" fn(P) -> c_int = unsafe { std::mem::transmute(next(c"libseat_disable_seat".as_ptr())) };
        ack(s);
        return;
    } // "not on the screen yet": the compositor need not know
    m.on = false;
    (m.l.disable)(s, m.data)
}
#[no_mangle]
pub unsafe extern "C" fn libseat_open_seat(l: *const Listener, data: P) -> P {
    let open: extern "C" fn(*const Listener, P) -> P = std::mem::transmute(next(c"libseat_open_seat".as_ptr()));
    let turn: extern "C" fn(P, c_int) -> c_int = std::mem::transmute(next(c"libseat_dispatch".as_ptr()));
    static OURS: Listener = Listener { enable, disable };
    let m = Box::leak(Box::new(Me { l: *l, data, on: false, real: false }));
    let s = open(&OURS, m as *mut Me as P);
    if s.is_null() {
        return s;
    }
    turn(s, 0);
    if !m.on {
        m.on = true;
        (m.l.enable)(s, data)
    }
    s
}
unsafe fn sys<T>(fd: c_int, nr: u64, v: *mut T) -> c_int {
    libc::syscall(libc::SYS_ioctl, fd, nr, v) as c_int
}
fn dbg() -> bool {
    static ON: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ON.get_or_init(|| std::path::Path::new("/run/luma-swap/debug").exists())
}
unsafe fn errno() -> c_int {
    *libc::__errno_location()
}
const ATOMIC: u64 = 0xC038_64BC;
const EVENT: u32 = 1;
const TEST_ONLY: u32 = 0x100;
const MODESET: u32 = 0x400;
#[repr(C)]
#[derive(Clone, Copy)]
struct Atomic {
    flags: u32,
    n: u32,
    objs: *const u32,
    counts: *const u32,
    props: *const u32,
    vals: *const u64,
    zero: u64,
    user: u64,
}
/// The screen a hidden compositor believes it has: what it asked for so far, and the pictures it waits to hear about.
struct Screen {
    want: BTreeMap<(u32, u32), u64>,
    names: BTreeMap<u32, [u8; 32]>,
    crtcs: Vec<u32>,
    waits: Vec<(u64, u64, u32)>,
    next: u64,
}
static SCREEN: Mutex<Screen> = Mutex::new(Screen { want: BTreeMap::new(), names: BTreeMap::new(), crtcs: vec![], waits: vec![], next: 1 });
static WAITS: AtomicUsize = AtomicUsize::new(0);
static LATE: AtomicUsize = AtomicUsize::new(0); // LUMA_HIDDEN_LATE: hold back so many of the first real pictures
const COOKIE: u64 = 0x4C55_4D41 << 32;
impl Screen {
    unsafe fn name(&mut self, fd: c_int, p: u32) -> [u8; 32] {
        *self.names.entry(p).or_insert_with(|| {
            #[repr(C)]
            struct G {
                v: u64,
                e: u64,
                id: u32,
                fl: u32,
                name: [u8; 32],
                nv: u32,
                ne: u32,
            }
            let mut g = G { v: 0, e: 0, id: p, fl: 0, name: [0; 32], nv: 0, ne: 0 };
            sys(fd, 0xC040_64AA, &mut g);
            g.name
        })
    }
    unsafe fn is(&mut self, fd: c_int, p: u32, n: &[u8]) -> bool {
        let x = self.name(fd, p);
        x.starts_with(n) && x[n.len()] == 0
    }
    /// As if the picture had been shown: the kernel tells at the next refresh of the screen, whoever has it now.
    unsafe fn pretend(&mut self, fd: c_int, a: &Atomic, l: &[(u32, u32, u64)]) -> bool {
        if self.crtcs.is_empty() {
            #[repr(C)]
            #[derive(Default)]
            struct Res {
                fb: u64,
                crtc: u64,
                conn: u64,
                enc: u64,
                n: [u32; 4],
                a: [u32; 4],
            }
            let mut ids = [0u32; 64];
            let mut r = Res { crtc: ids.as_mut_ptr() as u64, n: [0, 64, 0, 0], ..Default::default() };
            sys(fd, 0xC040_64A0, &mut r);
            self.crtcs = ids[..(r.n[1] as usize).min(64)].to_vec();
        }
        let mut on = vec![];
        for (o, p, v) in l {
            if self.crtcs.contains(o) {
                on.push(*o)
            }
            if self.is(fd, *p, b"CRTC_ID") && *v != 0 {
                on.push(*v as u32)
            }
        }
        on.sort();
        on.dedup();
        if a.flags & EVENT != 0 {
            for c in on {
                let id = COOKIE | self.next;
                self.next += 1;
                #[repr(C)]
                struct Q {
                    crtc: u32,
                    fl: u32,
                    seq: u64,
                    user: u64,
                }
                let mut q = Q { crtc: c, fl: 1, seq: 1, user: id };
                let r = sys(fd, 0xC018_643C, &mut q);
                if dbg() {
                    eprintln!("hidden: picture for {c} on {fd}: {r} {}", errno())
                }
                if r != 0 {
                    return false;
                }
                self.waits.push((id, a.user, c));
                WAITS.fetch_add(1, SeqCst);
            }
        }
        eye::open(fd);
        for (o, p, v) in l {
            if self.is(fd, *p, b"IN_FENCE_FD") && *v as i32 >= 0 {
                let mut f = libc::pollfd { fd: *v as i32, events: libc::POLLIN, revents: 0 }; // nobody waits for a hidden desktop: what the eye sees is finished
                libc::poll(&mut f, 1, 100);
            }
            if self.is(fd, *p, b"OUT_FENCE_PTR") {
                if *v != 0 {
                    *(*v as *mut i32) = -1
                }
                continue;
            }
            if self.is(fd, *p, b"IN_FENCE_FD") || self.is(fd, *p, b"FB_DAMAGE_CLIPS") {
                continue;
            }
            self.want.insert((*o, *p), *v);
        }
        true
    }
}
const SETCRTC: u64 = 0xC068_64A2;
const PAGE_FLIP: u64 = 0xC018_64B0;
const RMFB: u64 = 0xC004_64AF;
const ADDFB2: u64 = 0xC068_64B8;
/// A compositor that lets go of its pictures when it leaves the screen would leave it black: the last one stays until the next desktop shows its own.
unsafe fn closefb(fd: c_int, id: *mut u32) -> c_int {
    eye::gone(*id);
    let mut c = [*id, 0];
    let r = sys(fd, 0xC008_64D0, &mut c);
    if r == 0 {
        0
    } else {
        sys(fd, RMFB, id)
    }
}
unsafe fn atomic(fd: c_int, arg: *mut Atomic) -> c_int {
    let a = *arg;
    if dbg() {
        eprintln!("hidden: atomic flags {:x} objects {}", a.flags, a.n)
    }
    if a.flags & TEST_ONLY != 0 {
        let r = sys(fd, ATOMIC, arg);
        return if r < 0 && errno() == libc::EACCES { 0 } else { r };
    }
    let mut l = vec![];
    let mut k = 0;
    for i in 0..a.n as usize {
        for _ in 0..*a.counts.add(i) {
            l.push((*a.objs.add(i), *a.props.add(k), *a.vals.add(k)));
            k += 1
        }
    }
    let Ok(mut s) = SCREEN.lock() else { return sys(fd, ATOMIC, arg) };
    // the first picture for real: everything asked for while hidden goes with it, for the desktop before may have left the screen otherwise
    let mut w = s.want.clone();
    for (o, p, v) in &l {
        w.insert((*o, *p), *v);
    }
    let (mut objs, mut counts, mut props, mut vals): (Vec<u32>, Vec<u32>, Vec<u32>, Vec<u64>) = Default::default();
    for ((o, p), v) in &w {
        if objs.last() != Some(o) {
            objs.push(*o);
            counts.push(0)
        }
        *counts.last_mut().unwrap() += 1;
        props.push(*p);
        vals.push(*v)
    }
    let mut b = Atomic {
        flags: a.flags | MODESET,
        n: objs.len() as u32,
        objs: objs.as_ptr(),
        counts: counts.as_ptr(),
        props: props.as_ptr(),
        vals: vals.as_ptr(),
        zero: 0,
        user: a.user,
    };
    // the first pictures for real were drawn before the curtain and the windows were there: the screen keeps what the desktop before left on it
    if !s.want.is_empty() && LATE.load(SeqCst) > 0 {
        b.flags = TEST_ONLY | MODESET;
        b.user = 0;
        let ours = sys(fd, ATOMIC, &mut b) == 0;
        b.flags = a.flags | MODESET;
        b.user = a.user;
        if ours && a.flags & EVENT != 0 {
            LATE.fetch_sub(1, SeqCst);
            if s.pretend(fd, &a, &l) {
                return 0;
            }
        }
    }
    let mut r = if s.want.is_empty() { sys(fd, ATOMIC, arg) } else { sys(fd, ATOMIC, &mut b) };
    if r < 0 && errno() != libc::EACCES {
        r = sys(fd, ATOMIC, arg)
    }
    if r >= 0 {
        SHOWN.store(true, SeqCst);
        s.want.clear();
        eye::close();
        return r;
    }
    if errno() == libc::EACCES {
        if std::env::var_os("LUMA_HIDDEN_PLAIN").is_none() && s.pretend(fd, &a, &l) {
            return 0;
        }
        *libc::__errno_location() = libc::EACCES
    }
    r
}
#[no_mangle]
pub unsafe extern "C" fn ioctl(fd: c_int, nr: c_ulong, arg: P) -> c_int {
    if nr as u32 as u64 == ATOMIC && !SHOWN.load(SeqCst) {
        return atomic(fd, arg as *mut Atomic);
    }
    if nr as u32 as u64 == RMFB {
        return closefb(fd, arg as *mut u32);
    }
    if nr as u32 as u64 == ADDFB2 && !SHOWN.load(SeqCst) {
        return eye::add(fd, arg as *mut eye::Fb);
    }
    let r = libc::syscall(libc::SYS_ioctl, fd, nr, arg) as c_int;
    if nr >> 8 & 0xff == 0x64 && dbg() && !SHOWN.load(SeqCst) {
        let e = errno();
        eprintln!("hidden: {:x} on {fd}: {r} {}", nr as u32, if r < 0 { e } else { 0 });
        *libc::__errno_location() = e
    }
    if matches!(nr as u32 as u64, SETCRTC | PAGE_FLIP) && !SHOWN.load(SeqCst) {
        plainly(fd, nr as u32 as u64, arg, r)
    }
    r
}
/// The older way to show a picture, which Mutter takes with some drivers. It asks again by itself once it has the screen, so the kernel's "not your turn"
/// stays as it is; only the eye is told which picture it would have been.
unsafe fn plainly(fd: c_int, nr: u64, arg: P, r: c_int) {
    let e = errno();
    if r == 0 {
        SHOWN.store(true, SeqCst);
        eye::close()
    } else if e == libc::EACCES {
        let w = std::slice::from_raw_parts(arg as *const u32, if nr == SETCRTC { 13 } else { 2 });
        if nr == SETCRTC {
            eye::plain(w[3], w[4], Some((w[10] & 0xffff, w[12] >> 16)).filter(|_| w[8] != 0))
        // the mode: a clock, then two bytes each
        } else {
            eye::plain(w[0], w[1], None)
        }
        eye::open(fd)
    }
    *libc::__errno_location() = e
}
#[no_mangle]
pub unsafe extern "C" fn read(fd: c_int, buf: P, n: usize) -> isize {
    let r = libc::syscall(libc::SYS_read, fd, buf, n) as isize;
    if r < 32 || WAITS.load(SeqCst) == 0 {
        return r;
    }
    let b = std::slice::from_raw_parts_mut(buf as *mut u8, r as usize);
    let g = |b: &[u8], i: usize| u64::from_ne_bytes(b[i..i + 8].try_into().unwrap());
    let mut i = 0;
    while i + 32 <= b.len() {
        let h = g(b, i);
        let (ty, len) = (h as u32, (h >> 32) as usize);
        if len < 8 || i + len > b.len() {
            break;
        }
        let u = g(b, i + 8);
        if dbg() {
            eprintln!("hidden: event {ty} {len} {u:x} on {fd}")
        }
        if ty == 3 && len == 32 && u >> 32 == COOKIE >> 32 {
            if let Ok(mut s) = SCREEN.lock() {
                if let Some(k) = s.waits.iter().position(|w| w.0 == u) {
                    let (_, user, crtc) = s.waits.remove(k);
                    WAITS.fetch_sub(1, SeqCst);
                    let (ns, seq) = (g(b, i + 16), g(b, i + 24));
                    b[i..i + 4].copy_from_slice(&2u32.to_ne_bytes());
                    b[i + 8..i + 16].copy_from_slice(&user.to_ne_bytes());
                    b[i + 16..i + 20].copy_from_slice(&((ns / 1_000_000_000) as u32).to_ne_bytes());
                    b[i + 20..i + 24].copy_from_slice(&((ns % 1_000_000_000 / 1000) as u32).to_ne_bytes());
                    b[i + 24..i + 28].copy_from_slice(&(seq as u32).to_ne_bytes());
                    b[i + 28..i + 32].copy_from_slice(&crtc.to_ne_bytes());
                }
            }
        }
        i += len
    }
    r
}
// A virtual screen without 3D (test machines) can make pictures only through the screen's own node; aquamarine takes that road only while it
// is the master, so the other road is closed here.
#[repr(C)]
struct Version {
    v: [c_int; 4],
    name: *const c_char,
}
unsafe fn no_3d(fd: c_int) -> bool {
    let ver: extern "C" fn(c_int) -> *const Version = std::mem::transmute(next(c"drmGetVersion".as_ptr()));
    let v = ver(fd);
    if v.is_null() {
        return false;
    }
    let n = std::ffi::CStr::from_ptr((*v).name).to_bytes() == b"virtio_gpu";
    if !n {
        return false;
    }
    let mut x: c_int = 0;
    let mut q: [u64; 2] = [1, &mut x as *mut c_int as u64];
    libc::syscall(libc::SYS_ioctl, fd, 0xC010_6443u64, q.as_mut_ptr());
    x == 0
}
#[no_mangle]
pub unsafe extern "C" fn drmGetRenderDeviceNameFromFd(fd: c_int) -> *mut c_char {
    if !SHELL.load(SeqCst) && no_3d(fd) {
        return std::ptr::null_mut();
    }
    let f: extern "C" fn(c_int) -> *mut c_char = std::mem::transmute(next(c"drmGetRenderDeviceNameFromFd".as_ptr()));
    f(fd)
}

/// COSMIC without a graphics card (test machines) falls over now and then: Mesa's software renderer, asked for a fence as a file, walks through the list of all
/// contexts while another thread changes it (lp_fence.c, lp_fence_get_fd). Without /dev/udmabuf it offers no such fences, and COSMIC waits in its own way.
unsafe fn plain_open(p: *const c_char, flags: c_int, mode: libc::mode_t) -> c_int {
    if COSMIC.load(SeqCst) && !p.is_null() && std::ffi::CStr::from_ptr(p) == c"/dev/udmabuf" {
        *libc::__errno_location() = libc::ENODEV;
        return -1;
    }
    let f = libc::syscall(libc::SYS_openat, libc::AT_FDCWD, p, flags, mode) as c_int;
    // Behind the lock nobody has the screen after a fall, and the kernel gives it to whoever opens it first: Hyprland's second way in, which never shows anything.
    // The one the login service hands out then never got it, and the screen stayed black
    if f >= 0 && std::ffi::CStr::from_ptr(p).to_bytes().starts_with(b"/dev/dri/card") {
        let e = errno();
        libc::syscall(libc::SYS_ioctl, f, DROP_MASTER, 0);
        *libc::__errno_location() = e
    }
    f
}
const DROP_MASTER: u64 = 0x641F;
#[no_mangle]
#[allow(invalid_runtime_symbol_definitions)]
pub unsafe extern "C" fn open(p: *const c_char, flags: c_int, mode: libc::mode_t) -> c_int {
    plain_open(p, flags, mode)
}
#[no_mangle]
#[allow(invalid_runtime_symbol_definitions)]
pub unsafe extern "C" fn open64(p: *const c_char, flags: c_int, mode: libc::mode_t) -> c_int {
    plain_open(p, flags, mode)
}
static COSMIC: AtomicBool = AtomicBool::new(false);

/// cosmic-comp talks to the kernel without the C library, so its requests can't be answered by name. The kernel itself stops this one request
/// (SIGSYS, a few microseconds, only for changing the screen and for reading its events) and the answer is given here.
/// Lets the person's own program look at the picture a hidden desktop would show: on LUMA_DESK.eye in the hold's folder every connection gets one, the planes of
/// each screen as lines of text and the memory they lie in as files. Whoever may connect there is the person already; once the desktop is on the screen it closes.
mod eye {
    use super::*;
    use std::io::Write;
    use std::os::fd::AsRawFd;
    use std::os::unix::net::{UnixListener, UnixStream};
    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    pub struct Fb {
        id: u32,
        w: u32,
        h: u32,
        format: u32,
        flags: u32,
        handles: [u32; 4],
        pitches: [u32; 4],
        offsets: [u32; 4],
        modifier: [u64; 4],
    }
    static FBS: Mutex<BTreeMap<u32, (Fb, Vec<c_int>)>> = Mutex::new(BTreeMap::new());
    static OPEN: AtomicBool = AtomicBool::new(false);
    /// Screens whose picture is asked for the older way: the picture, width and height.
    static PLAIN: Mutex<BTreeMap<u32, (u32, u32, u32)>> = Mutex::new(BTreeMap::new());
    pub fn plain(crtc: u32, fb: u32, size: Option<(u32, u32)>) {
        let Ok(mut m) = PLAIN.lock() else { return };
        match (fb, size.or(m.get(&crtc).map(|o| (o.1, o.2)))) {
            (0, _) => drop(m.remove(&crtc)),
            (_, Some((w, h))) => drop(m.insert(crtc, (fb, w, h))),
            _ => {}
        }
    }
    fn path() -> Option<String> {
        Some(format!("{}/luma-hold/{}.eye", std::env::var("XDG_RUNTIME_DIR").ok()?, std::env::var("LUMA_DESK").ok()?))
    }
    /// The memory of a picture is kept as a file from the start: some compositors forget its number as soon as the picture has one.
    pub unsafe fn add(fd: c_int, a: *mut Fb) -> c_int {
        let r = sys(fd, ADDFB2, a);
        if r != 0 {
            return r;
        }
        let f = *a;
        let mut l = vec![];
        for h in f.handles.iter().filter(|h| **h != 0) {
            let mut p = [*h, libc::O_CLOEXEC as u32, u32::MAX];
            if sys(fd, 0xC00C_642D, &mut p) != 0 {
                break;
            }
            l.push(p[2] as c_int)
        }
        if let Ok(mut m) = FBS.lock() {
            if let Some(o) = m.insert(f.id, (f, l)) {
                shut(&o.1)
            }
        }
        *libc::__errno_location() = 0;
        r
    }
    fn shut(l: &[c_int]) {
        for f in l {
            unsafe { libc::close(*f) };
        }
    }
    pub fn gone(id: u32) {
        if let Some(o) = FBS.lock().ok().and_then(|mut m| m.remove(&id)) {
            shut(&o.1)
        }
    }
    pub fn close() {
        if let Ok(mut m) = FBS.lock() {
            for (_, o) in std::mem::take(&mut *m) {
                shut(&o.1)
            }
        }
        if let Some(p) = path().filter(|_| OPEN.load(SeqCst)) {
            let _ = std::fs::remove_file(p);
        }
    }
    pub fn open(fd: c_int) {
        if OPEN.swap(true, SeqCst) {
            return;
        }
        let Some(p) = path() else { return };
        let _ = std::fs::remove_file(&p);
        let l = match UnixListener::bind(&p) {
            Ok(l) => l,
            Err(e) => return eprintln!("hidden: {p}: {e}"),
        };
        std::thread::spawn(move || {
            for s in l.incoming().flatten() {
                if SHOWN.load(SeqCst) {
                    return;
                }
                unsafe { give(fd, s) }
            }
        });
    }
    unsafe fn props(fd: c_int, id: u32) -> BTreeMap<String, u64> {
        #[repr(C)]
        struct L {
            p: u64,
            v: u64,
            n: u32,
            id: u32,
            kind: u32,
        }
        let (mut p, mut v) = ([0u32; 128], [0u64; 128]);
        let mut l = L { p: p.as_mut_ptr() as u64, v: v.as_mut_ptr() as u64, n: 128, id, kind: 0xeeee_eeee };
        if sys(fd, 0xC020_64B9, &mut l) != 0 {
            return BTreeMap::new();
        }
        let Ok(mut s) = SCREEN.lock() else { return BTreeMap::new() };
        (0..l.n.min(128) as usize).map(|k| (text(&s.name(fd, p[k])), v[k])).collect()
    }
    fn text(n: &[u8; 32]) -> String {
        String::from_utf8_lossy(n).trim_end_matches('\0').into()
    }
    /// crtc zpos | width height format modifier (or -) | pitches | offsets | source, in 1/65536 | place | number of files
    unsafe fn give(fd: c_int, mut s: UnixStream) {
        let mut on: BTreeMap<u32, BTreeMap<String, u64>> = BTreeMap::new();
        {
            let Ok(mut c) = SCREEN.lock() else { return };
            let l: Vec<_> = c.want.iter().map(|(k, v)| (*k, *v)).collect();
            for ((o, p), v) in l {
                let n = text(&c.name(fd, p));
                on.entry(o).or_default().insert(n, v);
            }
        }
        let (mut t, mut files) = (String::new(), vec![]);
        for (id, w) in on.iter().filter(|w| w.1.get("FB_ID").map(|f| *f != 0).unwrap_or(false)) {
            let mut p = props(fd, *id);
            p.extend(w.iter().map(|(k, v)| (k.clone(), *v)));
            if p.get("type") == Some(&2) {
                continue;
            } // the pointer
            let Ok(m) = FBS.lock() else { return };
            let Some((f, l)) = m.get(&(p["FB_ID"] as u32)) else { continue };
            let n = |k: &str| p.get(k).copied().unwrap_or(0);
            let z = p.get("zpos").copied().unwrap_or((n("type") != 1) as u64);
            let md = if f.flags & 2 != 0 { f.modifier[0].to_string() } else { "-".into() };
            t += &format!(
                "{} {z} {} {} {} {md} {} {} {} {} {} {} {} {} {} {} {} {} {} {} {} {} {}\n",
                n("CRTC_ID"),
                f.w,
                f.h,
                f.format,
                f.pitches[0],
                f.pitches[1],
                f.pitches[2],
                f.pitches[3],
                f.offsets[0],
                f.offsets[1],
                f.offsets[2],
                f.offsets[3],
                n("SRC_X"),
                n("SRC_Y"),
                n("SRC_W"),
                n("SRC_H"),
                n("CRTC_X") as i32,
                n("CRTC_Y") as i32,
                n("CRTC_W"),
                n("CRTC_H"),
                l.len()
            );
            files.extend(l.iter().map(|f| libc::dup(*f)).filter(|f| *f >= 0));
        }
        for (crtc, (fb, w, h)) in PLAIN.lock().map(|m| m.clone()).unwrap_or_default() {
            let Ok(m) = FBS.lock() else { return };
            let Some((f, l)) = m.get(&fb) else { continue };
            let md = if f.flags & 2 != 0 { f.modifier[0].to_string() } else { "-".into() };
            let four = |v: [u32; 4]| v.map(|x| x.to_string()).join(" ");
            t += &format!(
                "{crtc} 0 {} {} {} {md} {} {} 0 0 {} {} 0 0 {w} {h} {}\n",
                f.w,
                f.h,
                f.format,
                four(f.pitches),
                four(f.offsets),
                (w as u64) << 16,
                (h as u64) << 16,
                l.len()
            );
            files.extend(l.iter().map(|f| libc::dup(*f)).filter(|f| *f >= 0));
        }
        let mut b = [b'\n'; 1];
        let len = std::mem::size_of_val(&files[..]).min(28 * 4);
        let mut io = libc::iovec { iov_base: b.as_mut_ptr() as P, iov_len: 1 };
        let mut c = [0u64; 32];
        let mut h: libc::msghdr = std::mem::zeroed();
        h.msg_iov = &mut io;
        h.msg_iovlen = 1;
        if len > 0 {
            h.msg_control = c.as_mut_ptr() as P;
            h.msg_controllen = libc::CMSG_SPACE(len as u32) as _;
            let k = libc::CMSG_FIRSTHDR(&h);
            (*k).cmsg_level = libc::SOL_SOCKET;
            (*k).cmsg_type = libc::SCM_RIGHTS;
            (*k).cmsg_len = libc::CMSG_LEN(len as u32) as _;
            std::ptr::copy_nonoverlapping(files.as_ptr() as *const u8, libc::CMSG_DATA(k), len);
        }
        libc::sendmsg(s.as_raw_fd(), &h, libc::MSG_NOSIGNAL);
        shut(&files);
        let _ = s.write_all(t.as_bytes());
    }
}
mod trap {
    use super::*;
    static FD: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(-1);
    #[cfg(target_arch = "x86_64")]
    const ARCH: u32 = 0xC000_003E;
    #[cfg(target_arch = "aarch64")]
    const ARCH: u32 = 0xC000_00B7;
    /// Stop system call `nr` when argument `n` is `v`, unless it is made by the C library, which is how the answers themselves ask the kernel.
    unsafe fn filter(nr: i64, n: u32, v: u32) {
        let f = |code: u32, jt: u8, jf: u8, k: u32| libc::sock_filter { code: code as u16, jt, jf, k };
        let (ld, jeq, jge, ret) = (0x20, 0x15, 0x35, 0x06);
        let lo = next(c"syscall".as_ptr()) as u64;
        let hi = lo + 96;
        let mut p = [
            f(ld, 0, 0, 4),
            f(jeq, 0, 9, ARCH),
            f(ld, 0, 0, 0),
            f(jeq, 0, 7, nr as u32),
            f(ld, 0, 0, 16 + 8 * n),
            f(jeq, 0, 5, v),
            f(ld, 0, 0, 12),
            f(jeq, 0, 4, (lo >> 32) as u32),
            f(ld, 0, 0, 8),
            f(jge, 0, 2, lo as u32),
            f(jge, 1, 0, hi as u32),
            f(ret, 0, 0, 0x7fff_0000),
            f(ret, 0, 0, 0x0003_0000),
        ];
        // the last two: let it through | stop it. Everything outside the C library's own door ends at "stop"
        p[1] = f(jeq, 0, 9, ARCH);
        p[3] = f(jeq, 0, 7, nr as u32);
        p[5] = f(jeq, 0, 5, v);
        p[7] = f(jeq, 0, 4, (lo >> 32) as u32);
        p[9] = f(jge, 0, 2, lo as u32);
        p[10] = f(jge, 1, 0, hi as u32);
        let g = libc::sock_fprog { len: p.len() as u16, filter: p.as_mut_ptr() };
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        if libc::syscall(libc::SYS_seccomp, 1, 1, &g as *const _) != 0 {
            eprintln!("hidden: {}", std::io::Error::last_os_error())
        }
    }
    extern "C" fn stopped(_: c_int, i: *mut libc::siginfo_t, u: *mut c_void) {
        unsafe {
            let nr = *((i as *const u8).add(24) as *const i32) as i64;
            let m = &mut (*(u as *mut libc::ucontext_t)).uc_mcontext;
            #[cfg(target_arch = "x86_64")]
            let (a, b, c) = (m.gregs[8] as c_int, m.gregs[9] as u64, m.gregs[12] as P);
            #[cfg(target_arch = "aarch64")]
            let (a, b, c) = (m.regs[0] as c_int, m.regs[1], m.regs[2] as P);
            let keep = errno();
            let r = if nr == libc::SYS_ioctl && b as u32 as u64 == RMFB {
                closefb(a, c as *mut u32) as isize
            } else if nr == libc::SYS_ioctl && b as u32 as u64 == ADDFB2 {
                (if SHOWN.load(SeqCst) { sys(a, ADDFB2, c) } else { eye::add(a, c as *mut eye::Fb) }) as isize
            } else if nr == libc::SYS_ioctl {
                let r = if SHOWN.load(SeqCst) { sys(a, ATOMIC, c) } else { atomic(a, c as *mut Atomic) };
                if WAITS.load(SeqCst) > 0 && FD.swap(a, SeqCst) != a {
                    filter(libc::SYS_read, 0, a as u32)
                }
                r as isize
            } else {
                read(a, b as P, c as usize)
            };
            let r = if r < 0 { -(errno() as isize) } else { r };
            *libc::__errno_location() = keep;
            #[cfg(target_arch = "x86_64")]
            {
                m.gregs[13] = r as i64
            }
            #[cfg(target_arch = "aarch64")]
            {
                m.regs[0] = r as u64
            }
        }
    }
    pub unsafe fn on() {
        let mut s: libc::sigaction = std::mem::zeroed();
        s.sa_sigaction = stopped as extern "C" fn(c_int, *mut libc::siginfo_t, *mut c_void) as usize;
        s.sa_flags = libc::SA_SIGINFO | libc::SA_NODEFER;
        libc::sigaction(libc::SIGSYS, &s, std::ptr::null_mut());
        filter(libc::SYS_ioctl, 1, ATOMIC as u32);
        filter(libc::SYS_ioctl, 1, RMFB as u32);
        filter(libc::SYS_ioctl, 1, ADDFB2 as u32);
    }
}
