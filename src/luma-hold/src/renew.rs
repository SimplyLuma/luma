//! How the hold's state gets from the program that ends to the one that starts: the service manager keeps two files for us in between,
//! the written state and a socket with every open file and connection waiting in it.
use std::io::{Read, Seek, Write};
use std::mem::{size_of_val, zeroed};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::{SocketAddr, UnixDatagram, UnixStream};
use std::rc::Rc;

/// The exit code that asks to be started again at once.
pub const AGAIN: i32 = 75;
const PART: usize = 250; // files per message; the kernel takes 253

fn send(s: &impl AsRawFd, b: &[u8], fds: &[i32]) -> std::io::Result<()> {
    unsafe {
        let mut iov = libc::iovec { iov_base: b.as_ptr() as _, iov_len: b.len() };
        let mut h: libc::msghdr = zeroed();
        let mut c = [0u64; 160];
        h.msg_iov = &mut iov;
        h.msg_iovlen = 1;
        if !fds.is_empty() {
            h.msg_control = c.as_mut_ptr() as _;
            h.msg_controllen = libc::CMSG_SPACE(4 * fds.len() as u32) as _;
            let m = libc::CMSG_FIRSTHDR(&h);
            (*m).cmsg_level = libc::SOL_SOCKET;
            (*m).cmsg_type = libc::SCM_RIGHTS;
            (*m).cmsg_len = libc::CMSG_LEN(4 * fds.len() as u32) as _;
            for (i, f) in fds.iter().enumerate() {
                (libc::CMSG_DATA(m) as *mut i32).add(i).write_unaligned(*f)
            }
        }
        // never wait: nobody reads yet, and a full socket means that too much is open
        if libc::sendmsg(s.as_raw_fd(), &h, libc::MSG_NOSIGNAL | libc::MSG_DONTWAIT) < 0 {
            return Err(std::io::Error::last_os_error());
        }
    }
    Ok(())
}
fn receive(s: &UnixStream, into: &mut Vec<Rc<OwnedFd>>) -> std::io::Result<usize> {
    unsafe {
        let mut b = [0u8; 1];
        let mut iov = libc::iovec { iov_base: b.as_mut_ptr() as _, iov_len: 1 };
        let mut h: libc::msghdr = zeroed();
        let mut c = [0u64; 160];
        h.msg_iov = &mut iov;
        h.msg_iovlen = 1;
        h.msg_control = c.as_mut_ptr() as _;
        h.msg_controllen = size_of_val(&c) as _;
        let n = libc::recvmsg(s.as_raw_fd(), &mut h, libc::MSG_CMSG_CLOEXEC | libc::MSG_DONTWAIT);
        if n < 0 {
            return Err(std::io::Error::last_os_error());
        }
        let m = libc::CMSG_FIRSTHDR(&h);
        if !m.is_null() && (*m).cmsg_type == libc::SCM_RIGHTS {
            let k = ((*m).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / 4;
            for i in 0..k {
                into.push(Rc::new(OwnedFd::from_raw_fd((libc::CMSG_DATA(m) as *const i32).add(i).read_unaligned())))
            }
        }
        Ok(n as usize)
    }
}
/// A word to the service manager, with files.
fn tell(text: &str, fds: &[i32]) -> Result<(), String> {
    let p = std::env::var_os("NOTIFY_SOCKET").ok_or("no service manager")?;
    let e = |e: std::io::Error| format!("service manager: {e}");
    let b = p.as_bytes();
    let a = if b[0] == b'@' { SocketAddr::from_abstract_name(&b[1..]) } else { SocketAddr::from_pathname(&p) }.map_err(e)?;
    let s = UnixDatagram::unbound().map_err(e)?;
    s.connect_addr(&a).map_err(e)?;
    send(&s, text.as_bytes(), fds).map_err(e)
}

/// Both files, as they travel.
pub fn pack(state: &[u8], fds: &[Rc<OwnedFd>]) -> Result<(OwnedFd, OwnedFd), String> {
    let e = |e: std::io::Error| format!("state: {e}");
    let m = unsafe { libc::memfd_create(c"luma-hold-state".as_ptr(), libc::MFD_CLOEXEC) };
    if m < 0 {
        return Err(e(std::io::Error::last_os_error()));
    }
    let mut m = std::fs::File::from(unsafe { OwnedFd::from_raw_fd(m) });
    m.write_all(&(fds.len() as u64).to_le_bytes()).and_then(|_| m.write_all(state)).map_err(e)?;
    let (a, b) = UnixStream::pair().map_err(e)?;
    for part in fds.chunks(PART) {
        send(&a, b"f", &part.iter().map(|f| f.as_raw_fd()).collect::<Vec<_>>()).map_err(e)?
    }
    Ok((m.into(), b.into()))
}
pub fn unpack(state: OwnedFd, files: OwnedFd) -> Result<(Vec<u8>, Vec<Rc<OwnedFd>>), String> {
    let e = |e: std::io::Error| format!("state: {e}");
    let mut m = std::fs::File::from(state);
    let mut b = vec![];
    m.rewind().and_then(|_| m.read_to_end(&mut b)).map_err(e)?;
    if b.len() < 8 {
        return Err("state: empty".into());
    }
    let n = u64::from_le_bytes(b.drain(..8).collect::<Vec<_>>().try_into().unwrap()) as usize;
    let (s, mut fds) = (UnixStream::from(files), vec![]);
    while fds.len() < n {
        if receive(&s, &mut fds).map_err(e)? == 0 {
            return Err(format!("state: {} of {n} files", fds.len()));
        }
    }
    Ok((b, fds))
}
/// Give both to the service manager and wait until it has them. After this the program can end.
pub fn give(state: &[u8], fds: &[Rc<OwnedFd>]) -> Result<(), String> {
    let (m, s) = pack(state, fds)?;
    tell("FDSTORE=1\nFDNAME=state\nFDPOLL=0", &[m.as_raw_fd()])?;
    tell("FDSTORE=1\nFDNAME=files\nFDPOLL=0", &[s.as_raw_fd()])?;
    let (a, b) = UnixStream::pair().map_err(|e| e.to_string())?;
    tell("BARRIER=1", &[b.as_raw_fd()])?;
    drop(b);
    let mut p = libc::pollfd { fd: a.as_raw_fd(), events: libc::POLLIN, revents: 0 };
    if unsafe { libc::poll(&mut p, 1, 5000) } != 1 {
        forget();
        return Err("the service manager does not answer".into());
    }
    Ok(())
}
/// The state is in use again: an old one must never be read.
pub fn forget() {
    for n in ["state", "files"] {
        let _ = tell(&format!("FDSTOREREMOVE=1\nFDNAME={n}"), &[]);
    }
}
