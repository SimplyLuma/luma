// SPDX-License-Identifier: Apache-2.0
//! This computer's password, checked by luma-hop-auth (`op=check`: right or wrong, with Hop's lockout; nothing is
//! unlocked or signed in).
//!
//! luma-hop-auth answers by the caller's group, as the kernel reports it. The service gives that group up before it hears
//! from anybody; a child that does nothing else keeps it and carries packets between a socket pair and luma-hop-auth.
//! `serve`, which hears from the other devices, gets the other end of the pair and never the group. Borrow's auth.rs has
//! the same shape; one crate for both once both are in.
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::Mutex;

const SOCKET: &str = "/run/luma-hop/auth.sock";
const MAX_PACKET: usize = 4096;

/// Each question has a random mark, and only the answer with that mark counts: `serve` may have been started anew while
/// the answer to an earlier one was on its way.
const MARK: usize = 16;

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Answer { Right, Wrong, /// The system lets nobody try again for a while.
                  LockedOut }

fn wipe(b: &mut [u8]) { for x in b { unsafe { std::ptr::write_volatile(x, 0) } } } // SAFETY: a byte of ours
/// One header value: a single printable line.
fn clean(v: &str) -> String { v.chars().filter(|c| !c.is_control()).take(128).collect() }

/// Starts the child. Before any thread, and while this process has its group.
pub fn open_door() -> io::Result<OwnedFd> {
    // Another socket only in a build for tests: whoever chooses it chooses the answer.
    let path = if cfg!(feature = "faults") { std::env::var("LUMA_FILES_AUTH_SOCKET").unwrap_or_else(|_| SOCKET.into()) } else { SOCKET.into() };
    let mut fds = [0; 2];
    // SAFETY: plain calls; there is one thread, so the child may go on as it is.
    unsafe {
        if libc::socketpair(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0, fds.as_mut_ptr()) != 0 { return Err(io::Error::last_os_error()); }
        let (ours, theirs) = (OwnedFd::from_raw_fd(fds[0]), OwnedFd::from_raw_fd(fds[1]));
        match libc::fork() {
            -1 => Err(io::Error::last_os_error()),
            0 => { drop(ours); carry(&theirs, &path); libc::_exit(0) }
            _ => Ok(ours),
        }
    }
}

/// The group is given up, in every thread and for good.
pub fn leave_group() -> io::Result<()> {
    // SAFETY: plain calls.
    unsafe {
        let g = libc::getgid();
        if libc::setresgid(g, g, g) != 0 { return Err(io::Error::last_os_error()); }
    }
    Ok(())
}

fn carry(parent: &OwnedFd, path: &str) {
    // SAFETY: plain calls on this process.
    unsafe {
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0);
        libc::prctl(libc::PR_SET_NAME, c"luma-files-pw".as_ptr());
        libc::signal(libc::SIGINT, libc::SIG_IGN);
    }
    let mut buf = vec![0u8; MAX_PACKET];
    unsafe { libc::mlock(buf.as_ptr() as *const _, buf.len()) };
    loop {
        // SAFETY: into a buffer of that size.
        let n = unsafe { libc::recv(parent.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), 0) };
        if n <= 0 { return; }
        if n < MARK as isize { return; }
        let mut reply = buf[..MARK].to_vec();
        reply.extend(exchange(path, &buf[MARK..n as usize]).unwrap_or_else(|e| format!("error={e}\n")).into_bytes());
        wipe(&mut buf);
        if unsafe { libc::send(parent.as_raw_fd(), reply.as_ptr() as *const _, reply.len(), libc::MSG_NOSIGNAL) } < 0 { return; }
    }
}

fn timeout(fd: &OwnedFd, seconds: i64) {
    let tv = libc::timeval { tv_sec: seconds, tv_usec: 0 };
    for opt in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] { unsafe { libc::setsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, opt, &tv as *const _ as *const _, std::mem::size_of_val(&tv) as _); } }
}
fn talk(fd: &OwnedFd, packet: &[u8]) -> io::Result<Vec<u8>> {
    // SAFETY: from a buffer of that size.
    if unsafe { libc::send(fd.as_raw_fd(), packet.as_ptr() as *const _, packet.len(), libc::MSG_NOSIGNAL) } < 0 { return Err(io::Error::last_os_error()); }
    hear(fd)
}
fn hear(fd: &OwnedFd) -> io::Result<Vec<u8>> {
    let mut buf = vec![0u8; MAX_PACKET];
    // SAFETY: into a buffer of that size.
    match unsafe { libc::recv(fd.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), 0) } { 0 => Err(io::ErrorKind::UnexpectedEof.into()), n if n < 0 => Err(io::Error::last_os_error()), n => { buf.truncate(n as usize); Ok(buf) } }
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
        talk(&fd, packet).map(|r| String::from_utf8_lossy(&r).into_owned())
    }
}

/// The way to the child. Closed for good once an answer was missed: a later one would be taken for it.
pub struct Way(Mutex<Option<OwnedFd>>);
impl Way {
    pub fn new(fd: OwnedFd) -> Way { timeout(&fd, 150); Way(Mutex::new(Some(fd))) }
    pub fn check(&self, device: &str, name: &str, password: &[u8]) -> io::Result<Answer> {
        let mut packet = Vec::with_capacity(MAX_PACKET); // never grows: nothing of it is left behind in memory
        let mark: [u8; MARK] = rand::random();
        packet.extend_from_slice(&mark);
        packet.extend_from_slice(format!("op=check\ndevice={}\nname={}\n\n", clean(device), clean(name)).as_bytes());
        if packet.len() + password.len() > MAX_PACKET { return Ok(Answer::Wrong); }
        packet.extend_from_slice(password);
        let mut way = self.0.lock().unwrap();
        let r = way.as_ref().ok_or_else(|| io::ErrorKind::NotConnected.into()).and_then(|d| talk(d, &packet)).and_then(|mut r| { let d = way.as_ref().unwrap();
            while !r.starts_with(&mark) { r = hear(d)?; }
            Ok(String::from_utf8_lossy(&r[MARK..]).into_owned()) });
        wipe(&mut packet);
        if r.is_err() { *way = None; }
        read(&r?)
    }
}
/// Anything unexpected is no answer, and no answer lets nobody in.
fn read(reply: &str) -> io::Result<Answer> {
    let mut results = reply.lines().filter_map(|l| l.strip_prefix("result="));
    match (results.next(), results.next()) {
        (Some("ok"), None) => Ok(Answer::Right),
        (Some("wrong"), None) => Ok(Answer::Wrong),
        (Some("locked-out" | "paused"), None) => Ok(Answer::LockedOut),
        _ => Err(io::Error::other(format!("luma-hop-auth: {}", clean(reply)))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_ok_is_yes() {
        assert_eq!(read("result=ok\n").unwrap(), Answer::Right);
        assert_eq!(read("result=wrong\nretry-after=0\n").unwrap(), Answer::Wrong);
        assert_eq!(read("result=locked-out\nretry-after=900\n").unwrap(), Answer::LockedOut);
        for r in ["", "ok", "result=okay\n", "result=error\n", "result=off\n", "result=wrong\nresult=ok\n", "result=ok\nresult=wrong\n", "error=result=ok\n"] { assert!(read(r).is_err(), "{r}"); }
    }
}
