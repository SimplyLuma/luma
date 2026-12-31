//! luma-channel: owns org.gnome.Mutter.ServiceChannel before any desktop does. Mutter hands out compositor connections there,
//! past the hold; Filer uses it for its own windows and would be lost with the desktop. Apps get a connection to the hold instead;
//! Mutter's own portal helper is passed on to the desktop that runs, with the rights it needs, and ends with it.
#[path = "../who.rs"]
#[allow(dead_code)]
mod who;
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixStream;
type P = *mut c_void;
macro_rules! sd {
    ($l:expr, $n:literal, $t:ty) => {
        std::mem::transmute::<P, $t>({
            let p = libc::dlsym($l, concat!($n, "\0").as_ptr() as _);
            assert!(!p.is_null(), $n);
            p
        })
    };
}
fn s(p: *const c_char) -> String {
    if p.is_null() {
        String::new()
    } else {
        unsafe { CStr::from_ptr(p) }.to_string_lossy().into()
    }
}
const PID: u64 = 1;
const PIDFD: u64 = 1 << 34;
/// A connection to the hold that says for whom it is. Without that it is one of nobody knows whom.
fn line(path: &str, name: &str) -> std::io::Result<UnixStream> {
    let s = unsafe { OwnedFd::from_raw_fd(cvt(libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0))?) };
    if !who::bind(s.as_raw_fd(), name) {
        eprintln!("for whom it is can't be said: {}", std::io::Error::last_os_error())
    }
    let mut a: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    a.sun_family = libc::AF_UNIX as _;
    if path.len() >= a.sun_path.len() {
        return Err(std::io::ErrorKind::InvalidInput.into());
    }
    for (d, c) in a.sun_path.iter_mut().zip(path.bytes()) {
        *d = c as _
    }
    cvt(unsafe { libc::connect(s.as_raw_fd(), &a as *const _ as _, std::mem::size_of_val(&a) as _) })?;
    Ok(s.into())
}
fn cvt(r: c_int) -> std::io::Result<c_int> {
    if r < 0 { Err(std::io::Error::last_os_error()) } else { Ok(r) }
}
fn main() {
    unsafe {
        let l = libc::dlopen(c"libsystemd.so.0".as_ptr(), libc::RTLD_NOW);
        assert!(!l.is_null());
        let open = sd!(l, "sd_bus_open_user", extern "C" fn(*mut P) -> c_int);
        let request = sd!(l, "sd_bus_request_name", extern "C" fn(P, *const c_char, u64) -> c_int);
        let process = sd!(l, "sd_bus_process", extern "C" fn(P, *mut P) -> c_int);
        let wait = sd!(l, "sd_bus_wait", extern "C" fn(P, u64) -> c_int);
        let unref = sd!(l, "sd_bus_message_unref", extern "C" fn(P) -> P);
        let is_call = sd!(l, "sd_bus_message_is_method_call", extern "C" fn(P, *const c_char, *const c_char) -> c_int);
        let read = sd!(l, "sd_bus_message_read", unsafe extern "C" fn(P, *const c_char, ...) -> c_int);
        let reply = sd!(l, "sd_bus_reply_method_return", unsafe extern "C" fn(P, *const c_char, ...) -> c_int);
        let fail = sd!(l, "sd_bus_reply_method_errnof", unsafe extern "C" fn(P, c_int, *const c_char, ...) -> c_int);
        let sender = sd!(l, "sd_bus_message_get_sender", extern "C" fn(P) -> *const c_char);
        let creds = sd!(l, "sd_bus_get_name_creds", extern "C" fn(P, *const c_char, u64, *mut P) -> c_int);
        let pid_of = sd!(l, "sd_bus_creds_get_pid", extern "C" fn(P, *mut i32) -> c_int);
        let process_of = sd!(l, "sd_bus_creds_get_pidfd_dup", extern "C" fn(P, *mut c_int) -> c_int);
        let creds_unref = sd!(l, "sd_bus_creds_unref", extern "C" fn(P) -> P);
        let call = sd!(
            l,
            "sd_bus_call_method",
            unsafe extern "C" fn(P, *const c_char, *const c_char, *const c_char, *const c_char, P, *mut P, *const c_char, ...) -> c_int
        );
        let i = c"org.gnome.Mutter.ServiceChannel";
        let path = c"/org/gnome/Mutter/ServiceChannel";
        let mut b: P = std::ptr::null_mut();
        if open(&mut b) < 0 || request(b, i.as_ptr(), 2) < 0 {
            eprintln!("the name is taken");
            std::process::exit(1)
        }
        let file = |p: &str| std::fs::metadata(p).ok().map(|m| (m.dev(), m.ino()));
        loop {
            let mut m: P = std::ptr::null_mut();
            let r = process(b, &mut m);
            if r < 0 {
                return;
            }
            if m.is_null() {
                if r == 0 {
                    wait(b, u64::MAX);
                }
                continue;
            }
            if is_call(m, i.as_ptr(), c"OpenWaylandServiceConnection".as_ptr()) > 0
                || is_call(m, i.as_ptr(), c"OpenWaylandConnection".as_ptr()) > 0
            {
                let service = is_call(m, i.as_ptr(), c"OpenWaylandServiceConnection".as_ptr()) > 0;
                let mut kind: u32 = 0;
                if service {
                    read(m, c"u".as_ptr(), &mut kind as *mut u32);
                }
                let mut c: P = std::ptr::null_mut();
                let mut pid = 0;
                let who = sender(m);
                // the process, and the number that is its own: the hold and the desktop judge the app by it, not this program
                let mut app = None;
                if creds(b, who, PID | PIDFD, &mut c) >= 0 {
                    let mut f = -1;
                    if pid_of(c, &mut pid) >= 0 && process_of(c, &mut f) >= 0 {
                        let id = |f: &OwnedFd| who::id_of(f);
                        app = id(&OwnedFd::from_raw_fd(f)).filter(|i| who::process(pid).as_ref().and_then(id) == Some(*i)).map(|i| (pid, i))
                    }
                    creds_unref(c);
                }
                let part = service
                    && file("/usr/libexec/xdg-desktop-portal-gnome").is_some()
                    && file(&format!("/proc/{pid}/exe")) == file("/usr/libexec/xdg-desktop-portal-gnome")
                    && app.is_some_and(|(pid, id)| who::Who { pid, id, given: None }.process().is_some());
                let mut a: P = std::ptr::null_mut();
                let mut fd: c_int = -1;
                if part
                    && call(
                        b,
                        c"org.gnome.Shell".as_ptr(),
                        path.as_ptr(),
                        i.as_ptr(),
                        c"OpenWaylandServiceConnection".as_ptr(),
                        std::ptr::null_mut(),
                        &mut a,
                        c"u".as_ptr(),
                        kind,
                    ) >= 0
                {
                    read(a, c"h".as_ptr(), &mut fd as *mut c_int);
                    reply(m, c"h".as_ptr(), fd);
                    unref(a);
                } else {
                    let d = std::env::var("XDG_RUNTIME_DIR").unwrap_or_default();
                    match line(&format!("{d}/wayland-0"), &who::channel_name(app, kind)) {
                        Ok(s) => {
                            reply(m, c"h".as_ptr(), s.as_raw_fd());
                        }
                        Err(e) => {
                            let t = CString::new(e.to_string()).unwrap();
                            fail(m, 111, c"%s".as_ptr(), t.as_ptr());
                        }
                    }
                }
                eprintln!("{} pid {pid} kind {kind} {}", s(who), if part { "to the desktop" } else { "to the hold" });
            }
            unref(m);
        }
    }
}
