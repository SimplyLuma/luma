// SPDX-License-Identifier: Apache-2.0
//! The password of this computer's owner, checked by luma-hop-auth (`op=check`: right or wrong, with Hop's
//! lockout, and nothing is unlocked or signed in). One SOCK_SEQPACKET packet each way.
//!
//! luma-hop-auth answers the group `luma-borrow` only, as the kernel reports it for the caller. This program gives the
//! group up before it hears from anybody, so a child that never does anything else keeps it: it carries packets
//! between a socketpair and luma-hop-auth, and ends with its parent.
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::{Mutex, OnceLock};

const SOCKET: &str = "/run/luma-hop/auth.sock";
const MAX_PACKET: usize = 4096;

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Answer { Right, Wrong, LockedOut, Broken }

fn wipe(b: &mut [u8]) { for x in b { unsafe { std::ptr::write_volatile(x, 0) } } }

/// One header value: a single printable line.
fn clean(v: &str) -> String { v.chars().filter(|c| !c.is_control()).take(64).collect() }

/// To the child. None once an answer was missed: later ones would be taken for it.
static DOOR: OnceLock<Mutex<Option<OwnedFd>>> = OnceLock::new();

/// Starts the child. Before any thread, and while this process has its group.
pub fn open_door() -> io::Result<()> {
    let path = crate::dev("LUMA_BORROW_AUTH_SOCKET").unwrap_or_else(|| SOCKET.into());
    let mut fds = [0; 2];
    // SAFETY: plain calls; there is one thread, so the child may go on as it is.
    unsafe {
        if libc::socketpair(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0, fds.as_mut_ptr()) != 0 { return Err(io::Error::last_os_error()); }
        let (ours, theirs) = (OwnedFd::from_raw_fd(fds[0]), OwnedFd::from_raw_fd(fds[1]));
        match libc::fork() {
            -1 => return Err(io::Error::last_os_error()),
            0 => { drop(ours); carry(&theirs, &path); libc::_exit(0) }
            _ => { timeout(&ours, 150); let _ = DOOR.set(Mutex::new(Some(ours))); }
        }
    }
    Ok(())
}

fn carry(parent: &OwnedFd, path: &str) {
    unsafe {
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0);
        libc::prctl(libc::PR_SET_NAME, c"luma-borrow-pw".as_ptr());
        libc::signal(libc::SIGINT, libc::SIG_IGN);
    }
    let mut buf = vec![0u8; MAX_PACKET];
    unsafe { libc::mlock(buf.as_ptr() as *const _, buf.len()) };
    loop {
        // SAFETY: into a buffer of that size.
        let n = unsafe { libc::recv(parent.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), 0) };
        if n <= 0 { return; }
        let reply = exchange(path, &buf[..n as usize]).unwrap_or_else(|e| format!("error={e}\n"));
        wipe(&mut buf);
        if unsafe { libc::send(parent.as_raw_fd(), reply.as_ptr() as *const _, reply.len(), libc::MSG_NOSIGNAL) } < 0 { return; }
    }
}

fn timeout(fd: &OwnedFd, seconds: i64) {
    let tv = libc::timeval { tv_sec: seconds, tv_usec: 0 };
    for opt in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] { unsafe { libc::setsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, opt, &tv as *const _ as *const _, std::mem::size_of_val(&tv) as _); } }
}

fn talk(fd: &OwnedFd, packet: &[u8]) -> io::Result<String> {
    let mut buf = [0u8; MAX_PACKET];
    // SAFETY: from and into buffers of those sizes.
    let n = unsafe {
        if libc::send(fd.as_raw_fd(), packet.as_ptr() as *const _, packet.len(), libc::MSG_NOSIGNAL) < 0 { return Err(io::Error::last_os_error()); }
        libc::recv(fd.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), 0)
    };
    match n { 0 => Err(io::ErrorKind::UnexpectedEof.into()), n if n < 0 => Err(io::Error::last_os_error()), n => Ok(String::from_utf8_lossy(&buf[..n as usize]).into_owned()) }
}

pub async fn check(device: &str, name: &str, password: &str) -> Answer {
    let mut packet = Vec::with_capacity(MAX_PACKET);
    packet.extend_from_slice(format!("op=check\ndevice={}\nname={}\n\n", clean(device), clean(name)).as_bytes());
    packet.extend_from_slice(password.as_bytes());
    if packet.len() > MAX_PACKET { wipe(&mut packet); return Answer::Wrong; }
    let ask = move || {
        let mut door = DOOR.get().ok_or(io::ErrorKind::NotConnected)?.lock().unwrap();
        let r = door.as_ref().ok_or_else(|| io::ErrorKind::NotConnected.into()).and_then(|d| talk(d, &packet));
        wipe(&mut packet);
        if r.is_err() { *door = None; }
        r
    };
    match tokio::task::spawn_blocking(ask).await {
        Ok(Ok(reply)) => { if let Some(e) = reply.strip_prefix("error=") { log::error!("{SOCKET}: {}", e.trim()); } read(&reply) }
        Ok(Err(e)) => { log::error!("{SOCKET}: {e}"); Answer::Broken }
        Err(_) => Answer::Broken,
    }
}

/// Anything unexpected is no.
fn read(reply: &str) -> Answer {
    let mut results = reply.lines().filter_map(|l| l.strip_prefix("result="));
    match (results.next(), results.next()) {
        (Some("ok"), None) => Answer::Right,
        (Some("wrong"), None) => Answer::Wrong,
        (Some("locked-out" | "paused"), None) => Answer::LockedOut,
        _ => Answer::Broken,
    }
}

fn exchange(path: &str, packet: &[u8]) -> io::Result<String> {
    // SAFETY: plain socket calls on a descriptor this function owns.
    unsafe {
        let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        if fd < 0 { return Err(io::Error::last_os_error()); }
        let fd = OwnedFd::from_raw_fd(fd);
        timeout(&fd, 60);
        let mut addr: libc::sockaddr_un = std::mem::zeroed();
        addr.sun_family = libc::AF_UNIX as _;
        if path.len() >= addr.sun_path.len() { return Err(io::ErrorKind::InvalidInput.into()); }
        for (i, b) in path.bytes().enumerate() { addr.sun_path[i] = b as _; }
        if libc::connect(fd.as_raw_fd(), &addr as *const _ as *const _, std::mem::size_of_val(&addr) as _) != 0 { return Err(io::Error::last_os_error()); }
        talk(&fd, packet)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_ok_is_yes() {
        assert_eq!(read("result=ok\n"), Answer::Right);
        assert_eq!(read("result=wrong\nretry-after=0\n"), Answer::Wrong);
        assert_eq!(read("result=paused\n"), Answer::LockedOut);
        for r in ["", "ok", "result=okay\n", "result=error\n", "result=off\n", "result=wrong\nresult=ok\n", "result=ok\nresult=wrong\n", "error=result=ok\n"] { assert_ne!(read(r), Answer::Right, "{r}"); }
    }

    /// Through the child and back, and what a dead door says. (`fork` in a test program with threads: the child only
    /// calls what `carry` calls.)
    #[tokio::test(flavor = "multi_thread")]
    async fn through_the_door() {
        let dir = std::env::temp_dir().join(format!("borrow-door-{}", std::process::id()));
        let _ = std::fs::remove_file(&dir);
        std::env::set_var("LUMA_BORROW_AUTH_SOCKET", &dir);
        let listener = unsafe {
            let fd = OwnedFd::from_raw_fd(libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0));
            let mut a: libc::sockaddr_un = std::mem::zeroed();
            a.sun_family = libc::AF_UNIX as _;
            for (i, b) in dir.to_str().unwrap().bytes().enumerate() { a.sun_path[i] = b as _; }
            assert_eq!(libc::bind(fd.as_raw_fd(), &a as *const _ as *const _, std::mem::size_of_val(&a) as _), 0);
            assert_eq!(libc::listen(fd.as_raw_fd(), 4), 0);
            fd
        };
        std::thread::spawn(move || for _ in 0..2 { unsafe {
            let c = OwnedFd::from_raw_fd(libc::accept(listener.as_raw_fd(), std::ptr::null_mut(), std::ptr::null_mut()));
            let mut b = [0u8; MAX_PACKET];
            let n = libc::recv(c.as_raw_fd(), b.as_mut_ptr() as *mut _, b.len(), 0) as usize;
            let r: &[u8] = if &b[..n] == b"op=check\ndevice=d\nname=N\n\nright" { b"result=ok\n" } else { b"result=wrong\nretry-after=0\n" };
            libc::send(c.as_raw_fd(), r.as_ptr() as *const _, r.len(), 0);
        } });
        open_door().unwrap();
        assert_eq!(check("d", "N", "wrong").await, Answer::Wrong);
        assert_eq!(check("d", "N\n", "right").await, Answer::Right);
        std::fs::remove_file(&dir).unwrap();
        assert_eq!(check("d", "N", "right").await, Answer::Broken, "nobody listens");
    }
}
