//! Socket I/O with file descriptors, and message coding.
use crate::proto::{Msg, K};
use std::collections::VecDeque;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::rc::Rc;

pub struct Conn {
    pub fd: OwnedFd,
    pub inb: Vec<u8>,
    pub infd: VecDeque<OwnedFd>,
    pub out: VecDeque<(Vec<u8>, Vec<Rc<OwnedFd>>)>,
    pub eof: bool,
    /// More files came than anybody sends who means well, or some were lost on the way.
    pub flood: bool,
}
/// Files that may wait for their message.
const FILES: usize = 1024;
/// Bytes taken at one go: whoever talks without end doesn't keep the other side waiting.
const GO: usize = 4 * 65536;
/// For the tests: LUMA_HOLD_LATE makes everybody late by up to so many milliseconds, one time in eight.
pub fn late() {
    use std::sync::OnceLock;
    static MOST: OnceLock<u64> = OnceLock::new();
    let m = *MOST.get_or_init(|| std::env::var("LUMA_HOLD_LATE").ok().and_then(|m| m.parse().ok()).unwrap_or(0));
    if m > 0 {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|t| t.subsec_nanos() as u64 / 100).unwrap_or(0);
        let n = (n ^ (std::process::id() as u64) << 7).wrapping_mul(0x9e37_79b9_7f4a_7c15) >> 20;
        if n % 8 == 0 {
            std::thread::sleep(std::time::Duration::from_millis(n / 8 % m))
        }
    }
}
/// One line for the log. It never waits for a log that is full and is never a fault; whoever talks without end is cut short.
pub fn log(a: std::fmt::Arguments) {
    use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::Relaxed};
    static SINCE: AtomicU64 = AtomicU64::new(0);
    static LINES: AtomicU32 = AtomicU32::new(0);
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|t| t.as_secs() / 10).unwrap_or(0);
    if SINCE.swap(t, Relaxed) != t {
        LINES.store(0, Relaxed)
    }
    if LINES.fetch_add(1, Relaxed) > 200 && std::env::var_os("LUMA_HOLD_DEBUG").is_none() {
        return;
    }
    let mut s = std::fmt::format(a);
    s.truncate((0..=s.len().min(2000)).rev().find(|k| s.is_char_boundary(*k)).unwrap_or(0));
    s.push('\n');
    unsafe {
        if libc::send(2, s.as_ptr() as _, s.len(), libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL) < 0
            && std::io::Error::last_os_error().raw_os_error() == Some(libc::ENOTSOCK)
        {
            libc::write(2, s.as_ptr() as _, s.len());
        }
    }
}
impl Conn {
    pub fn new(fd: OwnedFd) -> Conn {
        Conn { fd, inb: vec![], infd: VecDeque::new(), out: VecDeque::new(), eof: false, flood: false }
    }
    pub fn raw(&self) -> RawFd {
        self.fd.as_raw_fd()
    }
    pub fn read(&mut self) {
        let mut buf = std::mem::MaybeUninit::<[u8; 65536]>::uninit(); // not cleared: that alone cost more than the message
        let mut cb = [0u64; 64];
        let mut all = 0;
        loop {
            let mut iov = libc::iovec { iov_base: buf.as_mut_ptr() as _, iov_len: 65536 };
            let mut h: libc::msghdr = unsafe { std::mem::zeroed() };
            h.msg_iov = &mut iov;
            h.msg_iovlen = 1;
            h.msg_control = cb.as_mut_ptr() as _;
            h.msg_controllen = 512;
            let n = unsafe { libc::recvmsg(self.raw(), &mut h, libc::MSG_DONTWAIT | libc::MSG_CMSG_CLOEXEC) };
            if n == 0 {
                self.eof = true;
                return;
            }
            if n < 0 {
                let e = std::io::Error::last_os_error();
                if e.raw_os_error() == Some(libc::EINTR) {
                    continue;
                }
                if e.raw_os_error() != Some(libc::EAGAIN) {
                    self.eof = true
                }
                return;
            }
            unsafe {
                let mut c = libc::CMSG_FIRSTHDR(&h);
                while !c.is_null() {
                    if (*c).cmsg_type == libc::SCM_RIGHTS {
                        let cnt = ((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / 4;
                        let d = libc::CMSG_DATA(c) as *const i32;
                        for i in 0..cnt {
                            self.infd.push_back(OwnedFd::from_raw_fd(d.add(i).read_unaligned()))
                        }
                    }
                    c = libc::CMSG_NXTHDR(&h, c);
                }
            }
            self.inb.extend_from_slice(unsafe { std::slice::from_raw_parts(buf.as_ptr() as *const u8, n as usize) });
            all += n as usize;
            if h.msg_flags & libc::MSG_CTRUNC != 0 || self.infd.len() > FILES {
                self.flood = true;
                return;
            }
            if (n as usize) < 65536 || all >= GO {
                return;
            }
        }
    }
    pub fn push(&mut self, b: Vec<u8>, f: Vec<Rc<OwnedFd>>) {
        if let Some(l) = self.out.back_mut() {
            if l.0.len() + b.len() < 16384 && l.1.len() + f.len() <= 20 {
                l.0.extend(b);
                l.1.extend(f);
                return;
            }
        }
        self.out.push_back((b, f));
    }
    pub fn queued(&self) -> usize {
        self.out.iter().map(|x| x.0.len()).sum()
    }
    /// Bytes as they came; descriptors go with the first ones, never more than libwayland takes at once.
    pub fn push_raw(&mut self, mut b: Vec<u8>, f: VecDeque<OwnedFd>) {
        let mut f: VecDeque<Rc<OwnedFd>> = f.into_iter().map(Rc::new).collect();
        while f.len() > 20 && b.len() > 4 {
            let r = b.split_off(4);
            self.out.push_back((b, f.drain(..20).collect()));
            b = r
        }
        self.out.push_back((b, f.into()));
    }
    pub fn pending(&self) -> bool {
        !self.out.is_empty()
    }
    pub fn flush(&mut self) {
        while let Some((b, f)) = self.out.front_mut() {
            let mut iov = libc::iovec { iov_base: b.as_mut_ptr() as _, iov_len: b.len() };
            let mut h: libc::msghdr = unsafe { std::mem::zeroed() };
            let mut cb = [0u64; 32];
            h.msg_iov = &mut iov;
            h.msg_iovlen = 1;
            if !f.is_empty() {
                unsafe {
                    h.msg_control = cb.as_mut_ptr() as _;
                    h.msg_controllen = libc::CMSG_SPACE(4 * f.len() as u32) as _;
                    let c = libc::CMSG_FIRSTHDR(&h);
                    (*c).cmsg_level = libc::SOL_SOCKET;
                    (*c).cmsg_type = libc::SCM_RIGHTS;
                    (*c).cmsg_len = libc::CMSG_LEN(4 * f.len() as u32) as _;
                    for (i, x) in f.iter().enumerate() {
                        (libc::CMSG_DATA(c) as *mut i32).add(i).write_unaligned(x.as_raw_fd())
                    }
                }
            }
            let n = unsafe { libc::sendmsg(self.fd.as_raw_fd(), &h, libc::MSG_DONTWAIT | libc::MSG_NOSIGNAL) };
            if n < 0 {
                let e = std::io::Error::last_os_error().raw_os_error();
                if e == Some(libc::EINTR) {
                    continue;
                }
                // too many files on their way for this person: it gets better
                if e != Some(libc::EAGAIN) && e != Some(libc::ETOOMANYREFS) && e != Some(libc::ENOBUFS) && e != Some(libc::ENOMEM) {
                    if e != Some(libc::EPIPE) {
                        log(format_args!("send: error {e:?}, {} bytes, {} descriptors", b.len(), f.len()))
                    }
                    self.eof = true;
                    self.out.clear();
                }
                return;
            }
            f.clear();
            if n as usize == b.len() {
                self.out.pop_front();
            } else {
                b.drain(..n as usize);
                return;
            }
        }
    }
}

/// A decoded argument; object ids are raw here.
#[derive(Clone, Debug)]
pub enum R {
    I(u32),
    S(Option<Vec<u8>>),
    Id(u32),
    NewGen(Vec<u8>, u32, u32),
    A(Vec<u8>),
    F(Rc<OwnedFd>),
}

fn u(b: &[u8], p: &mut usize) -> Option<u32> {
    let v = u32::from_ne_bytes(b.get(*p..*p + 4)?.try_into().ok()?);
    *p += 4;
    Some(v)
}
fn bytes(b: &[u8], p: &mut usize) -> Option<Vec<u8>> {
    let n = u(b, p)? as usize;
    let v = b.get(*p..p.checked_add(n)?)?.to_vec();
    *p += (n + 3) & !3;
    Some(v)
}
/// A string: ends in its zero byte and has no other.
fn text(b: &[u8], p: &mut usize) -> Option<Vec<u8>> {
    let s = bytes(b, p)?;
    if s.is_empty() || s.iter().position(|c| *c == 0) == Some(s.len() - 1) {
        Some(s)
    } else {
        None
    }
}
/// File descriptors a message needs; one that came without them is broken, not early: they travel with its first byte.
pub fn fds_of(m: &Msg) -> usize {
    m.args.iter().filter(|a| a.0 == K::Fd).count()
}

/// None: the message is broken.
pub fn decode(m: &Msg, b: &[u8], fds: &mut VecDeque<OwnedFd>) -> Option<Vec<R>> {
    let mut p = 0;
    let mut v = vec![];
    for (k, ifc, _) in &m.args {
        v.push(match k {
            K::Int | K::Uint | K::Fixed | K::Serial => R::I(u(b, &mut p)?),
            K::Obj => R::Id(u(b, &mut p)?),
            K::New if ifc.is_none() => {
                let s = text(b, &mut p)?;
                let ver = u(b, &mut p)?;
                R::NewGen(s, ver, u(b, &mut p)?)
            }
            K::New => R::Id(u(b, &mut p)?),
            K::Str => {
                let s = text(b, &mut p)?;
                R::S(if s.is_empty() { None } else { Some(s) })
            }
            K::Arr => R::A(bytes(b, &mut p)?),
            K::Fd => R::F(Rc::new(fds.pop_front()?)),
        });
    }
    Some(v)
}
pub fn encode(id: u32, op: u16, a: &[R]) -> (Vec<u8>, Vec<Rc<OwnedFd>>) {
    let mut b = vec![0u8; 8];
    let mut f = vec![];
    let by = |b: &mut Vec<u8>, s: &[u8]| {
        b.extend((s.len() as u32).to_ne_bytes());
        b.extend(s);
        while b.len() % 4 != 0 {
            b.push(0)
        }
    };
    for x in a {
        match x {
            R::I(v) | R::Id(v) => b.extend(v.to_ne_bytes()),
            R::S(None) => b.extend([0; 4]),
            R::S(Some(s)) | R::A(s) => by(&mut b, s),
            R::NewGen(s, v, i) => {
                by(&mut b, s);
                b.extend(v.to_ne_bytes());
                b.extend(i.to_ne_bytes())
            }
            R::F(x) => f.push(x.clone()),
        }
    }
    b[0..4].copy_from_slice(&id.to_ne_bytes());
    let l = b.len() as u32;
    b[4..8].copy_from_slice(&((l << 16) | op as u32).to_ne_bytes());
    (b, f)
}
