//! luma-channel: owns org.gnome.Mutter.ServiceChannel before any desktop does. Mutter hands out compositor connections there,
//! past the hold; Filer uses it for its own windows and would be lost with the desktop. Apps get a connection to the hold instead;
//! Mutter's own portal helper is passed on to the desktop that runs, with the rights it needs, and ends with it.
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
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
                if creds(b, who, 1, &mut c) >= 0 {
                    pid_of(c, &mut pid);
                    creds_unref(c);
                }
                let part = service
                    && file("/usr/libexec/xdg-desktop-portal-gnome").is_some()
                    && file(&format!("/proc/{pid}/exe")) == file("/usr/libexec/xdg-desktop-portal-gnome");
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
                    match std::os::unix::net::UnixStream::connect(format!("{d}/wayland-0")) {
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
