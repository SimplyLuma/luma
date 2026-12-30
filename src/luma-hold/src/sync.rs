//! Explicit sync: moving an app's timeline on, through the render node. Nothing is drawn here.
use std::fs::File;
use std::os::fd::{AsRawFd, OwnedFd};
fn io<T>(f: &File, nr: u64, v: &mut T) -> bool {
    let c = (3u64 << 30) | ((std::mem::size_of::<T>() as u64) << 16) | (0x64 << 8) | nr;
    unsafe { libc::ioctl(f.as_raw_fd(), c as _, v as *mut T) == 0 }
}
pub fn open() -> Option<File> {
    let mut l: Vec<_> =
        std::fs::read_dir("/dev/dri").ok()?.flatten().map(|e| e.path()).filter(|p| p.to_string_lossy().contains("renderD")).collect();
    l.sort();
    l.iter().find_map(|p| File::options().read(true).write(true).open(p).ok())
}
#[repr(C)]
struct Fd {
    handle: u32,
    flags: u32,
    fd: i32,
    pad: u32,
}
#[repr(C)]
struct Points {
    handles: u64,
    points: u64,
    n: u32,
    flags: u32,
}
/// Everything up to `p` is done, unless it is already.
pub fn signal(g: Option<&File>, f: &OwnedFd, p: u64, who: &str) {
    let Some(g) = g else { return };
    let mut h = Fd { handle: 0, flags: 0, fd: f.as_raw_fd(), pad: 0 };
    if !io(g, 0xC2, &mut h) {
        crate::wire::log(format_args!("[{who}] timeline: {}", std::io::Error::last_os_error()));
        return;
    }
    let mut now = 0u64;
    let mut q = Points { handles: &h.handle as *const u32 as u64, points: &mut now as *mut u64 as u64, n: 1, flags: 0 };
    if io(g, 0xCB, &mut q) && now < p {
        let mut q = Points { handles: &h.handle as *const u32 as u64, points: &p as *const u64 as u64, n: 1, flags: 0 };
        let ok = io(g, 0xCD, &mut q);
        crate::wire::log(format_args!("[{who}] pictures given back: {now} -> {p} {ok}"))
    }
    let mut d = [h.handle, 0];
    io(g, 0xC0, &mut d);
}
/// Can this card wait for a point in time without anybody standing by (timelines, since Linux 6.6 with an event)?
pub fn able_fd(f: &OwnedFd) -> bool {
    f.try_clone().map(|f| able(&f.into())).unwrap_or(false)
}
fn able(g: &File) -> bool {
    let mut c = [0x14u64, 0];
    io(g, 0x0C, &mut c) && c[1] == 1 && {
        let mut e = Event { handle: 0, flags: 0, point: 0, fd: -1, pad: 0 };
        !io(g, 0xCF, &mut e) && std::io::Error::last_os_error().raw_os_error() == Some(libc::ENOENT)
    }
}
#[repr(C)]
struct Event {
    handle: u32,
    flags: u32,
    point: u64,
    fd: i32,
    pad: u32,
}
fn handle(g: &File, f: &OwnedFd) -> Option<u32> {
    let mut h = Fd { handle: 0, flags: 0, fd: f.as_raw_fd(), pad: 0 };
    io(g, 0xC2, &mut h).then_some(h.handle)
}
fn drop_handle(g: &File, h: u32) {
    io(g, 0xC0, &mut [h, 0u32]);
}
/// The app's picture is not finished before point `p`: something to wait for, or nothing if it is.
pub fn wait(g: &File, f: &OwnedFd, p: u64) -> Option<OwnedFd> {
    use std::os::fd::FromRawFd;
    let h = handle(g, f)?;
    let mut now = 0u64;
    let mut q = Points { handles: &h as *const u32 as u64, points: &mut now as *mut u64 as u64, n: 1, flags: 0 };
    let r = if io(g, 0xCB, &mut q) && now >= p {
        None
    } else {
        let e = unsafe { libc::eventfd(0, libc::EFD_CLOEXEC | libc::EFD_NONBLOCK) };
        if e < 0 {
            None
        } else {
            let e = unsafe { OwnedFd::from_raw_fd(e) };
            let mut v = Event { handle: h, flags: 0, point: p, fd: e.as_raw_fd(), pad: 0 };
            io(g, 0xCF, &mut v).then_some(e)
        }
    };
    drop_handle(g, h);
    r
}
/// A desktop without points in time gave a picture back. The card may still be reading it: point `p` comes when the picture itself says it is free.
pub fn free(g: Option<&File>, f: &OwnedFd, p: u64, picture: Option<&OwnedFd>, who: &str) {
    let Some(c) = g else { return };
    let done = picture.and_then(|b| {
        let mut e = [3u32, u32::MAX];
        if unsafe { libc::ioctl(b.as_raw_fd(), 0xC008_6202u32 as _, e.as_mut_ptr()) } != 0 {
            return None;
        }
        let s = unsafe { <OwnedFd as std::os::fd::FromRawFd>::from_raw_fd(e[1] as i32) };
        let mut n = [0u32, 0];
        if !io(c, 0xBF, &mut n) {
            return None;
        }
        let mut i = Fd { handle: n[0], flags: 1, fd: s.as_raw_fd(), pad: 0 };
        let h = handle(c, f);
        #[repr(C)]
        struct Move {
            from: u32,
            to: u32,
            a: u64,
            b: u64,
            flags: u32,
            pad: u32,
        }
        let ok = h.is_some() && io(c, 0xC2, &mut i) && io(c, 0xCC, &mut Move { from: n[0], to: h.unwrap(), a: 0, b: p, flags: 0, pad: 0 });
        drop_handle(c, n[0]);
        if let Some(h) = h {
            drop_handle(c, h)
        }
        ok.then_some(())
    });
    if done.is_none() {
        signal(g, f, p, who)
    }
}
