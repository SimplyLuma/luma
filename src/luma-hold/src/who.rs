//! Who is at the other end of an app's line. For the desktop every app is this program; so each socket gets a name before it connects, which nobody can
//! change afterwards, with what the kernel told us about the app: `\0luma-hold/1 PID ID KIND TYPE NUMBER`. ID is the inode number of the process'
//! pidfd: a process number is used again, this isn't until the computer restarts. The desktop looks the process up itself and believes the name only of
//! this service's processes (meta-wayland-client-hold.h in Mutter, where the fields are told). What isn't certain isn't said.
//! The service channel connects for others and says for whom in the same way: `\0luma-channel/1 PID ID TYPE NUMBER`.
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

pub const CHANNEL: &str = "luma-channel/1 ";
const SO_PEERPIDFD: i32 = 77;
const PID_FS_MAGIC: i64 = 0x5049_4446;

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Who {
    pub pid: i32,
    pub id: u64,
    /// Asked for by the channel, in the name of this process: for what (MetaServiceClientType).
    pub given: Option<u32>,
}
/// The number that a process has for itself alone; nothing when the kernel doesn't give one, or the process has ended.
pub fn id_of(process: &OwnedFd) -> Option<u64> {
    unsafe {
        let f = process.as_raw_fd();
        let (mut fs, mut st): (libc::statfs, libc::stat) = (std::mem::zeroed(), std::mem::zeroed());
        let mut p = libc::pollfd { fd: f, events: libc::POLLIN, revents: 0 };
        (libc::fstatfs(f, &mut fs) == 0 && fs.f_type as i64 == PID_FS_MAGIC && libc::fstat(f, &mut st) == 0 && libc::poll(&mut p, 1, 0) == 0)
            .then_some(st.st_ino)
            .filter(|i| *i != 0)
    }
}
pub fn process(pid: i32) -> Option<OwnedFd> {
    let f = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) } as i32;
    (f >= 0).then(|| unsafe { OwnedFd::from_raw_fd(f) })
}
fn option<T: Copy>(s: i32, name: i32, empty: T) -> Option<T> {
    let (mut v, mut l) = (empty, std::mem::size_of::<T>() as u32);
    (unsafe { libc::getsockopt(s, libc::SOL_SOCKET, name, &mut v as *mut T as _, &mut l) } == 0).then_some(v)
}
/// The name the other end was given, if it has one that isn't a file.
fn name_of(s: i32) -> Option<String> {
    unsafe {
        let mut a: libc::sockaddr_un = std::mem::zeroed();
        let mut l = std::mem::size_of_val(&a) as u32;
        let from = std::mem::size_of_val(&a.sun_family) + 1;
        if libc::getpeername(s, &mut a as *mut _ as _, &mut l) != 0 || l as usize <= from || a.sun_path[0] != 0 {
            return None;
        }
        String::from_utf8(a.sun_path[1..].iter().take(l as usize - from).map(|c| *c as u8).collect()).ok()
    }
}
/// Gives a socket its name, with a number that nobody can know before. It has to be there before the connection is.
pub fn bind(s: i32, name: &str) -> bool {
    (0..3).any(|_| {
        let mut n = [0u8; 8];
        (unsafe { libc::getrandom(n.as_mut_ptr() as _, n.len(), 0) }) == 8 && bind_to(s, &format!("{name} {}", u64::from_ne_bytes(n)))
    })
}
fn bind_to(s: i32, name: &str) -> bool {
    unsafe {
        let mut a: libc::sockaddr_un = std::mem::zeroed();
        a.sun_family = libc::AF_UNIX as _;
        if name.len() >= a.sun_path.len() {
            return false;
        }
        for (d, c) in a.sun_path[1..].iter_mut().zip(name.bytes()) {
            *d = c as _
        }
        libc::bind(s, &a as *const _ as _, (std::mem::size_of_val(&a.sun_family) + 1 + name.len()) as _) == 0
    }
}
#[allow(dead_code)] // by the channel, not by the hold
pub fn channel_name(who: Option<(i32, u64)>, kind: u32) -> String {
    let (pid, id) = who.unwrap_or_default();
    format!("{CHANNEL}{pid} {id} {kind}")
}
fn given(name: &str) -> Option<Who> {
    let v: Vec<&str> = name.strip_prefix(CHANNEL)?.split(' ').collect();
    let [pid, id, kind, _] = v[..] else { return None };
    let w = Who { pid: pid.parse().ok()?, id: id.parse().ok()?, given: Some(kind.parse().ok()?) };
    (w.pid > 1 && w.id != 0).then_some(w)
}
/// Is this the group of the person's own service of that name? A program in a sandbox can start a file of the system, but not in this group.
fn is_channel(group: &str, uid: u32) -> bool {
    let of = |g: &str| {
        let g = g.strip_prefix(&format!("/user.slice/user-{uid}.slice/user@{uid}.service/"))?.strip_suffix("luma-channel.service")?.to_string();
        // below a service there may be groups that its processes made, with any names
        g.split_terminator('/').all(|p| p.ends_with(".slice")).then_some(())
    };
    of(group).is_some()
}
/// The channel itself: its file and its group.
fn channel(pid: i32, group: &str) -> bool {
    use std::os::unix::fs::MetadataExt;
    let file = |p: &str| std::fs::metadata(p).ok().map(|m| (m.dev(), m.ino()));
    let f = file("/usr/libexec/luma-swap/channel");
    f.is_some() && f == file(&format!("/proc/{pid}/exe")) && is_channel(group, unsafe { libc::getuid() })
}
impl Who {
    /// The process, as long as it is that one and lives.
    pub fn process(&self) -> Option<OwnedFd> {
        process(self.pid).filter(|f| id_of(f) == Some(self.id))
    }
    /// Who has just connected here. `unconfined`: is that process in no sandbox for certain?
    pub fn of(s: &impl AsRawFd, unconfined: impl Fn(&Who) -> bool) -> Option<Who> {
        Who::of_with(s, |w, group| channel(w.pid, group) && unconfined(w))
    }
    fn of_with(s: &impl AsRawFd, is_channel: impl Fn(&Who, &str) -> bool) -> Option<Who> {
        let s = s.as_raw_fd();
        let c = option(s, libc::SO_PEERCRED, libc::ucred { pid: 0, uid: 0, gid: 0 })?;
        let f = option(s, SO_PEERPIDFD, -1i32).filter(|f| *f >= 0)?;
        let f = unsafe { OwnedFd::from_raw_fd(f) };
        let id = id_of(&f)?;
        let group = std::fs::read_to_string(format!("/proc/{}/cgroup", c.pid)).ok()?;
        let me = Who { pid: c.pid, id, given: None };
        let w = if is_channel(&me, group.lines().find_map(|l| l.strip_prefix("0::"))?) {
            let w = given(&name_of(s)?)?;
            w.process().map(|_| w)?
        } else {
            me
        };
        // what was read was about this process if it still lives
        id_of(&f).map(|_| w)
    }
    /// `many`: this app has the windows of many (X11).
    pub fn name(&self, many: bool) -> String {
        let k = if self.given.is_some() { 'c' } else if many { 'm' } else { 'a' };
        format!("luma-hold/1 {} {} {k} {}", self.pid, self.id, self.given.unwrap_or(0))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_name_has_all_or_is_none() {
        let w = Who { pid: 7, id: u64::MAX, given: Some(2) };
        assert_eq!(given(&(channel_name(Some((7, u64::MAX)), 2) + " 1")), Some(w));
        assert_eq!(given(&(channel_name(None, 0) + " 1")), None);
        for n in ["", "luma-channel/1 ", "luma-channel/1 7 9 0", "luma-channel/1 7 9 0 1 1", "luma-channel/1 -7 9 0 1", "luma-channel/2 7 9 0 1", "luma-channel/1 7 0 0 1"] {
            assert_eq!(given(n), None, "{n}")
        }
        assert_eq!(w.name(false), "luma-hold/1 7 18446744073709551615 c 2");
        assert_eq!(Who { given: None, ..w }.name(true), "luma-hold/1 7 18446744073709551615 m 0");
        // the longest there can be fits into a socket's name
        assert!(Who { pid: i32::MAX, ..w }.name(false).len() + 1 + u64::MAX.to_string().len() <= 107);
    }
    /// A line whose end has that name, if any: both ends.
    fn line(name: Option<&str>) -> (OwnedFd, OwnedFd) {
        unsafe {
            let new = || OwnedFd::from_raw_fd(libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0));
            let (l, c) = (new(), new());
            let mut a: libc::sockaddr_un = std::mem::zeroed();
            a.sun_family = libc::AF_UNIX as _;
            let mut n = std::mem::size_of_val(&a.sun_family) as u32;
            assert_eq!(libc::bind(l.as_raw_fd(), &a as *const _ as _, n), 0);
            n = std::mem::size_of_val(&a) as _;
            assert_eq!(libc::getsockname(l.as_raw_fd(), &mut a as *mut _ as _, &mut n), 0);
            assert_eq!(libc::listen(l.as_raw_fd(), 1), 0);
            assert!(name.is_none_or(|n| bind(c.as_raw_fd(), n)));
            assert_eq!(libc::connect(c.as_raw_fd(), &a as *const _ as _, n), 0);
            (OwnedFd::from_raw_fd(libc::accept4(l.as_raw_fd(), std::ptr::null_mut(), std::ptr::null_mut(), libc::SOCK_CLOEXEC)), c)
        }
    }
    #[test]
    fn a_name_is_given_and_a_number_that_differs() {
        let (a, b) = (line(Some("luma-hold/1 7 9 a 0")), line(Some("luma-hold/1 7 9 a 0")));
        let (a, b) = (name_of(a.0.as_raw_fd()).unwrap(), name_of(b.0.as_raw_fd()).unwrap());
        assert!(a.starts_with("luma-hold/1 7 9 a 0 ") && b.starts_with("luma-hold/1 7 9 a 0 ") && a != b, "{a} {b}");
        // one that is taken is not given twice
        let c = unsafe { OwnedFd::from_raw_fd(libc::socket(libc::AF_UNIX, libc::SOCK_STREAM, 0)) };
        let l = line(Some("luma-hold/1 7 9 a 0"));
        assert!(!bind_to(c.as_raw_fd(), &name_of(l.0.as_raw_fd()).unwrap()));
    }
    #[test]
    fn only_the_channel_speaks_for_others() {
        let mut c = std::process::Command::new("sleep").arg("60").spawn().unwrap();
        let pid = c.id() as i32;
        let id = id_of(&process(pid).unwrap()).unwrap();
        let me = std::process::id() as i32;
        let good = line(Some(&channel_name(Some((pid, id)), 2)));
        assert_eq!(Who::of_with(&good.0, |_, _| true), Some(Who { pid, id, given: Some(2) }));
        // out of its group it is a program like the others, whatever it is called
        let w = Who::of(&good.0, |_| true).unwrap();
        assert!(w.pid == me && w.given.is_none() && w.process().is_some());
        for bad in [line(None), line(Some(&channel_name(None, 0))), line(Some(&channel_name(Some((pid, id + 1)), 0)))] {
            assert_eq!(Who::of_with(&bad.0, |_, _| true), None)
        }
        c.kill().unwrap();
        c.wait().unwrap();
        assert_eq!(Who::of_with(&good.0, |_, _| true), None);
        assert!(Who { pid, id, given: None }.process().is_none());
    }
    #[test]
    fn the_channel_is_known_by_its_group() {
        assert!(is_channel("/user.slice/user-1000.slice/user@1000.service/session.slice/luma-channel.service", 1000));
        assert!(is_channel("/user.slice/user-1000.slice/user@1000.service/luma-channel.service", 1000));
        for g in ["/luma-channel.service", "/system.slice/luma-channel.service", "/user.slice/user-1001.slice/user@1001.service/a/luma-channel.service", "/user.slice/user-1000.slice/user@1000.service/a.slice/luma-channel.service/b", "/user.slice/user-1000.slice/user@1000.service/a.service/luma-channel.service", "/user.slice/user-1000.slice/user@1000.service/a.scope/b.slice/luma-channel.service", "/user.slice/user-1000.slice/user@1000.service/a/xluma-channel.service"] {
            assert!(!is_channel(g, 1000), "{g}")
        }
    }
    #[test]
    fn a_process_that_ended_is_nobody() {
        let mut c = std::process::Command::new("sleep").arg("60").spawn().unwrap();
        let f = process(c.id() as i32).unwrap();
        let id = id_of(&f);
        assert!(id.is_some() && id_of(&process(c.id() as i32).unwrap()) == id && id_of(&process(std::process::id() as i32).unwrap()) != id);
        c.kill().unwrap();
        assert!((0..200).any(|_| {
            std::thread::sleep(std::time::Duration::from_millis(5));
            id_of(&f).is_none()
        }));
        let _ = c.wait();
    }
}
