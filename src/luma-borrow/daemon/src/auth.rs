// SPDX-License-Identifier: Apache-2.0
//! The password of this computer's owner, checked by luma-hop-auth (`op=check`: right or wrong, with Hop's
//! lockout, and nothing is unlocked or signed in). One SOCK_SEQPACKET packet each way.
use std::io;

const SOCKET: &str = "/run/luma-hop/auth.sock";
const MAX_PACKET: usize = 4096;

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Answer { Right, Wrong, LockedOut, Broken }

fn wipe(b: &mut [u8]) { for x in b { unsafe { std::ptr::write_volatile(x, 0) } } }

/// One header value: a single printable line.
fn clean(v: &str) -> String { v.chars().filter(|c| !c.is_control()).take(64).collect() }

pub async fn check(device: &str, name: &str, password: &str) -> Answer {
    let mut packet = Vec::with_capacity(MAX_PACKET);
    packet.extend_from_slice(format!("op=check\ndevice={}\nname={}\n\n", clean(device), clean(name)).as_bytes());
    packet.extend_from_slice(password.as_bytes());
    if packet.len() > MAX_PACKET { wipe(&mut packet); return Answer::Wrong; }
    let path = crate::dev("LUMA_BORROW_AUTH_SOCKET").unwrap_or_else(|| SOCKET.into());
    match tokio::task::spawn_blocking(move || exchange(&path, packet)).await {
        Ok(Ok(reply)) => read(&reply),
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

fn exchange(path: &str, mut packet: Vec<u8>) -> io::Result<String> {
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    // SAFETY: plain socket calls on a descriptor this function owns.
    let r = unsafe {
        let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        if fd < 0 { wipe(&mut packet); return Err(io::Error::last_os_error()); }
        let fd = OwnedFd::from_raw_fd(fd);
        let tv = libc::timeval { tv_sec: 60, tv_usec: 0 };
        for opt in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] { libc::setsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, opt, &tv as *const _ as *const _, std::mem::size_of_val(&tv) as _); }
        let mut addr: libc::sockaddr_un = std::mem::zeroed();
        addr.sun_family = libc::AF_UNIX as _;
        if path.len() >= addr.sun_path.len() { wipe(&mut packet); return Err(io::ErrorKind::InvalidInput.into()); }
        for (i, b) in path.bytes().enumerate() { addr.sun_path[i] = b as _; }
        let mut buf = [0u8; MAX_PACKET];
        let ok = libc::connect(fd.as_raw_fd(), &addr as *const _ as *const _, std::mem::size_of_val(&addr) as _) == 0
            && libc::send(fd.as_raw_fd(), packet.as_ptr() as *const _, packet.len(), libc::MSG_NOSIGNAL) >= 0;
        let n = if ok { libc::recv(fd.as_raw_fd(), buf.as_mut_ptr() as *mut _, buf.len(), 0) } else { -1 };
        if n > 0 { Ok(String::from_utf8_lossy(&buf[..n as usize]).into_owned()) } else if n == 0 { Err(io::ErrorKind::UnexpectedEof.into()) } else { Err(io::Error::last_os_error()) }
    };
    wipe(&mut packet);
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_ok_is_yes() {
        assert_eq!(read("result=ok\n"), Answer::Right);
        assert_eq!(read("result=wrong\nretry-after=0\n"), Answer::Wrong);
        assert_eq!(read("result=paused\n"), Answer::LockedOut);
        for r in ["", "ok", "result=okay\n", "result=error\n", "result=off\n", "result=wrong\nresult=ok\n", "result=ok\nresult=wrong\n"] { assert_ne!(read(r), Answer::Right, "{r}"); }
    }
}
