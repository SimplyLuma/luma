//! How the keeper and the process of one app speak: whole messages over a socket of their own, so nothing is ever cut in half,
//! not even when the keeper ends in between and another one goes on. Neither side ever waits for the other, and neither believes it blindly.
use std::collections::VecDeque;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::rc::Rc;

/// The way both sides speak, as a number: a keeper that speaks another way can't take over.
pub const FORMAT: u64 = 2;
/// The longest message.
const MOST: usize = 128 << 10;
/// Messages, and bytes of them, that may wait for a side that does not read.
const WAITING: usize = 4096;
const BYTES: usize = 4 << 20;

/// With a question: letters stay down no longer; the desktops change, and nothing the one before says after this answer counts.
pub mod ask {
    pub const TAPS: u64 = 1;
    pub const SWAP: u64 = 2;
}
/// keeper to app
pub mod to {
    pub const JOIN: u8 = 1; // path
    pub const ASK: u8 = 2; // number
    pub const CHANGE: u8 = 3; // see app.rs
    pub const KEY: u8 = 4; // time key value
    pub const KEYS_END: u8 = 5; // at once
    pub const KEYS_OVER: u8 = 6; // time | keys: another app had the stream up to there; these nobody had
    pub const KEYS_UNTIL: u8 = 19; // time
    pub const KEYS_ASKED: u8 = 20; // a program that came after the change has the keyboard, and keeps it
    pub const SELECTION: u8 = 7; // which generation foreign owned client object kinds
    pub const PASTE: u8 = 8; // object kind + file
    pub const CANCEL: u8 = 9; // object
    pub const DROP_OLD: u8 = 10; // path
    pub const GPU: u8 = 11; // + file
    pub const DEBUG: u8 = 12; // flag
    pub const RECORD: u8 = 13; // directory
    pub const TURN: u8 = 14; // stage
    pub const ARM: u8 = 15; // the apps have arrived
    pub const END: u8 = 16;
    pub const HELLO: u8 = 17;
}
/// app to keeper
pub mod from {
    pub const HELLO: u8 = 1; // id pid comm relay joined
    pub const INFO: u8 = 2; // number, see Info
    pub const BYE: u8 = 3; // the app is gone or was sent away; without this word the desktop has ended it
    pub const WANT: u8 = 4; // stage
    pub const DID: u8 = 5; // stage
    pub const MAPPED: u8 = 6;
    pub const COPIED: u8 = 7; // which object kinds (object 0: nothing)
    pub const FOREIGN: u8 = 8; // which: something was copied in the desktop itself
    pub const WANTS: u8 = 9; // which generation kind + file
    pub const STOP_KEYS: u8 = 10; // time
    pub const SAVED: u8 = 11; // object kind + file
    pub const GIVES_UP: u8 = 12; // which object: it is destroyed
    pub const ASKS: u8 = 13; // it came after the change, and the desktop has given it the keyboard to keep
}

#[derive(Default)]
pub struct W(pub Vec<u8>);
impl W {
    pub fn new() -> W {
        W(vec![])
    }
    pub fn n(mut self, v: u64) -> W {
        self.0.extend(v.to_le_bytes());
        self
    }
    pub fn s(mut self, v: &[u8]) -> W {
        self = self.n(v.len() as u64);
        self.0.extend(v);
        self
    }
    pub fn l<T>(mut self, v: &[T], f: impl Fn(W, &T) -> W) -> W {
        self = self.n(v.len() as u64);
        for x in v {
            self = f(self, x)
        }
        self
    }
}
/// Reads what W wrote. What is missing is None, never a fault.
pub struct Rd<'a>(pub &'a [u8]);
impl Rd<'_> {
    pub fn n(&mut self) -> Option<u64> {
        let (a, b) = self.0.split_first_chunk::<8>()?;
        self.0 = b;
        Some(u64::from_le_bytes(*a))
    }
    pub fn s(&mut self) -> Option<Vec<u8>> {
        let n = self.n()? as usize;
        let v = self.0.get(..n)?.to_vec();
        self.0 = &self.0[n..];
        Some(v)
    }
    pub fn text(&mut self) -> Option<String> {
        self.s().map(|s| String::from_utf8_lossy(&s).into())
    }
    pub fn l<T>(&mut self, f: impl Fn(&mut Self) -> Option<T>) -> Option<Vec<T>> {
        let n = self.n()? as usize;
        if n > self.0.len() {
            return None;
        }
        (0..n).map(|_| f(self)).collect()
    }
}

/// What an app's process tells about it.
#[derive(Default, Clone)]
pub struct Info {
    pub relay: bool,
    pub busy: u64,
    pub focus_at: u64,
    pub agreed: bool,
    pub given: String,
    pub typed: String,
    pub in_use: [Option<String>; 2],
    pub used: Option<(u64, String)>,
    pub apps: Vec<String>,
    pub keys: Vec<(u32, u32, u32)>,
    pub had: Option<u32>,
    pub came: Option<u32>,
    pub told_at: Option<u32>,
    pub locks: (u32, u32),
    pub objects: u64,
    pub ready: bool,
    pub unmapped: u64,
    pub behind: u64,
    pub asked: Option<u64>,
    pub late: String,
    pub windows: String,
}
fn some(w: W, s: &Option<String>) -> W {
    w.n(s.is_some() as u64).s(cut(s.as_deref().unwrap_or(""), 4))
}
/// So many kB of it: a window can call itself what it wants, and the whole must fit into one message.
fn cut(s: &str, kb: usize) -> &[u8] {
    &s.as_bytes()[..s.len().min(kb << 10)]
}
impl Info {
    pub fn write(&self, w: W) -> W {
        let w = w.n(self.relay as u64).n(self.busy).n(self.focus_at).n(self.agreed as u64).s(cut(&self.given, 4)).s(cut(&self.typed, 4));
        let w = some(some(w, &self.in_use[0]), &self.in_use[1]);
        let u = self.used.clone().unwrap_or_default();
        let w = w.n(u.0).s(cut(&u.1, 4)).l(&self.apps[..self.apps.len().min(64)], |w, a| w.s(&a.as_bytes()[..a.len().min(200)]));
        let w = w.l(&self.keys, |w, k| w.n(k.0 as u64).n(k.1 as u64).n(k.2 as u64)).n(self.locks.0 as u64).n(self.locks.1 as u64);
        let o = |x: Option<u32>| x.map(|x| x as u64 + 1).unwrap_or(0);
        w.n(o(self.had))
            .n(o(self.came))
            .n(o(self.told_at))
            .n(self.objects)
            .n(self.ready as u64)
            .n(self.unmapped)
            .n(self.behind)
            .n(self.asked.map(|a| a + 1).unwrap_or(0))
            .s(cut(&self.late, 24))
            .s(cut(&self.windows, 24))
    }
    pub fn read(r: &mut Rd) -> Option<Info> {
        let opt = |r: &mut Rd| {
            let is = r.n()? != 0;
            let s = r.text()?;
            Some(is.then_some(s))
        };
        Some(Info {
            relay: r.n()? != 0,
            busy: r.n()?,
            focus_at: r.n()?,
            agreed: r.n()? != 0,
            given: r.text()?,
            typed: r.text()?,
            in_use: [opt(r)?, opt(r)?],
            used: Some((r.n()?, r.text()?)).filter(|u| u.0 != 0),
            apps: r.l(|r| r.text())?,
            keys: r.l(|r| Some((r.n()? as u32, r.n()? as u32, r.n()? as u32)))?,
            locks: (r.n()? as u32, r.n()? as u32),
            had: r.n()?.checked_sub(1).map(|x| x as u32),
            came: r.n()?.checked_sub(1).map(|x| x as u32),
            told_at: r.n()?.checked_sub(1).map(|x| x as u32),
            objects: r.n()?,
            ready: r.n()? != 0,
            unmapped: r.n()?,
            behind: r.n()?,
            asked: r.n()?.checked_sub(1),
            late: r.text()?,
            windows: r.text()?,
        })
    }
}

pub struct Chan {
    pub fd: OwnedFd,
    out: VecDeque<(Vec<u8>, Option<Rc<OwnedFd>>)>,
    bytes: usize,
    /// Nothing can be said any more. What the other side said last is still there to be read; only then it is gone.
    deaf: bool,
    pub gone: bool,
}
impl Chan {
    pub fn new(fd: OwnedFd) -> Chan {
        Chan { fd, out: VecDeque::new(), bytes: 0, deaf: false, gone: false }
    }
    pub fn pair() -> std::io::Result<(Chan, Chan)> {
        let mut f = [0i32; 2];
        let how = libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK;
        if unsafe { libc::socketpair(libc::AF_UNIX, how, 0, f.as_mut_ptr()) } < 0 {
            return Err(std::io::Error::last_os_error());
        }
        let f = f.map(|f| unsafe { OwnedFd::from_raw_fd(f) });
        let [a, b] = f;
        Ok((Chan::new(a), Chan::new(b)))
    }
    /// False: the other side does not read any more, or the message is too long. Then it is not sent.
    pub fn say(&mut self, kind: u8, w: W, f: Option<Rc<OwnedFd>>) -> bool {
        if self.deaf || self.gone {
            return true;
        }
        if self.out.len() >= WAITING || w.0.len() >= MOST || self.bytes + w.0.len() > BYTES {
            return false;
        }
        let mut b = w.0;
        b.insert(0, kind);
        self.bytes += b.len();
        self.out.push_back((b, f));
        self.flush();
        true
    }
    pub fn pending(&self) -> bool {
        !self.out.is_empty()
    }
    pub fn flush(&mut self) {
        while let Some((b, f)) = self.out.front_mut() {
            let mut iov = libc::iovec { iov_base: b.as_mut_ptr() as _, iov_len: b.len() };
            let mut h: libc::msghdr = unsafe { std::mem::zeroed() };
            let mut cb = [0u64; 4];
            h.msg_iov = &mut iov;
            h.msg_iovlen = 1;
            if let Some(f) = f {
                unsafe {
                    h.msg_control = cb.as_mut_ptr() as _;
                    h.msg_controllen = libc::CMSG_SPACE(4) as _;
                    let c = libc::CMSG_FIRSTHDR(&h);
                    (*c).cmsg_level = libc::SOL_SOCKET;
                    (*c).cmsg_type = libc::SCM_RIGHTS;
                    (*c).cmsg_len = libc::CMSG_LEN(4) as _;
                    (libc::CMSG_DATA(c) as *mut i32).write_unaligned(f.as_raw_fd())
                }
            }
            if unsafe { libc::sendmsg(self.fd.as_raw_fd(), &h, libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL) } < 0 {
                match std::io::Error::last_os_error().raw_os_error() {
                    Some(libc::EINTR) => continue,
                    Some(libc::EAGAIN | libc::ENOBUFS | libc::ENOMEM | libc::ETOOMANYREFS) => return,
                    Some(libc::EMSGSIZE) => {} // never: it is thrown away
                    _ => {
                        self.deaf = true;
                        self.out.clear();
                        self.bytes = 0;
                        return;
                    }
                }
            }
            self.bytes -= self.out.pop_front().map(|m| m.0.len()).unwrap_or(0).min(self.bytes)
        }
    }
    /// Everything said has to be on its way before this program ends.
    pub fn last_words(&mut self) {
        let t = std::time::Instant::now();
        while self.pending() && t.elapsed().as_secs() < 2 {
            let mut p = libc::pollfd { fd: self.fd.as_raw_fd(), events: libc::POLLOUT, revents: 0 };
            unsafe { libc::poll(&mut p, 1, 100) };
            self.flush()
        }
    }
    pub fn next(&mut self) -> Option<(u8, Vec<u8>, Option<OwnedFd>)> {
        let mut buf = std::mem::MaybeUninit::<[u8; MOST]>::uninit();
        loop {
            let mut cb = [0u64; 8];
            let mut iov = libc::iovec { iov_base: buf.as_mut_ptr() as _, iov_len: MOST };
            let mut h: libc::msghdr = unsafe { std::mem::zeroed() };
            h.msg_iov = &mut iov;
            h.msg_iovlen = 1;
            h.msg_control = cb.as_mut_ptr() as _;
            h.msg_controllen = std::mem::size_of_val(&cb) as _;
            let n = unsafe { libc::recvmsg(self.fd.as_raw_fd(), &mut h, libc::MSG_DONTWAIT | libc::MSG_CMSG_CLOEXEC) };
            if n < 0 {
                match std::io::Error::last_os_error().raw_os_error() {
                    // it left without reading everything: this is said once, before its own last words
                    Some(libc::EINTR | libc::ECONNRESET) => continue,
                    Some(libc::EAGAIN) => {}
                    _ => self.gone = true,
                }
                return None;
            }
            if n == 0 {
                self.gone = true;
                return None;
            }
            let mut f = vec![];
            unsafe {
                let mut c = libc::CMSG_FIRSTHDR(&h);
                while !c.is_null() {
                    if (*c).cmsg_type == libc::SCM_RIGHTS {
                        for i in 0..((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / 4 {
                            f.push(OwnedFd::from_raw_fd((libc::CMSG_DATA(c) as *const i32).add(i).read_unaligned()))
                        }
                    }
                    c = libc::CMSG_NXTHDR(&h, c)
                }
            }
            if h.msg_flags & libc::MSG_TRUNC != 0 {
                continue;
            }
            let b = unsafe { std::slice::from_raw_parts(buf.as_ptr() as *const u8, n as usize) };
            return Some((b[0], b[1..].to_vec(), f.into_iter().next()));
        }
    }
}

/// A word to the service manager, with a file.
pub fn tell(text: &str, f: Option<i32>) -> bool {
    use std::os::linux::net::SocketAddrExt;
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::net::{SocketAddr, UnixDatagram};
    let Some(p) = std::env::var_os("NOTIFY_SOCKET") else { return true };
    let b = p.as_bytes();
    let a = if b.first() == Some(&b'@') { SocketAddr::from_abstract_name(&b[1..]) } else { SocketAddr::from_pathname(&p) };
    let (Ok(a), Ok(s)) = (a, UnixDatagram::unbound()) else { return false };
    if s.connect_addr(&a).is_err() {
        return false;
    }
    let mut c = Chan::new(s.into());
    let f = match f.map(|f| unsafe { std::os::fd::BorrowedFd::borrow_raw(f) }.try_clone_to_owned()) {
        Some(Ok(f)) => Some(Rc::new(f)),
        Some(Err(_)) => return false,
        None => None,
    };
    c.out.push_back((text.as_bytes().to_vec(), f));
    c.flush();
    !c.deaf && !c.pending()
}
