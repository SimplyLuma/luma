//! luma-swapd: the controller, a system service. It owns the hold's control socket, starts each desktop in a login
//! session of its own, moves the apps over, and ends the desktop before. It never touches a pixel or a key.
//! Asked on /run/luma-swap/ask by the person signed in: "login NAME" (by the session program, stays connected) | "to NAME" | "status"
//! A desktop is a folder in DESKTOPS: conf (key value lines), start (run in its login session), after, end (run as the person).
#[path = "../bus.rs"]
mod bus;
#[path = "../proto.rs"]
#[allow(dead_code)]
mod proto;
#[path = "../signin.rs"]
mod signin;
#[path = "../wire.rs"]
#[allow(dead_code)]
mod wire;
use bus::{Bus, V};
use std::collections::BTreeMap;
use std::fs;
use std::io::{BufRead, BufReader, Read, Seek, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};
use wire::Conn;

const LIB: &str = "/usr/libexec/luma-swap";
fn desktops() -> PathBuf {
    std::env::var("LUMA_DESKTOPS").unwrap_or("/usr/share/luma/desktops".into()).into()
}
type Res<T> = Result<T, String>;

struct Desk {
    name: String,
    vt: u32,
    unit: String,
    session: String,
    sock: String,
    conf: BTreeMap<String, String>,
    public: Option<String>,
}
/// The person, as far as programs started for them need it; a thread can have its own.
#[derive(Clone)]
struct Who {
    uid: u32,
    gid: u32,
    user: String,
    home: String,
    rt: String,
    /// The sign-in's program, until its first desktop is there.
    waits: Option<Arc<UnixStream>>,
}
/// A desktop that starts where nobody sees it. It becomes the one on the screen with a click, or goes again without a trace.
struct Next {
    d: Desk,
    t0: Instant,
    told: bool,
    ready: bool,
    whole: bool,
    going: bool,
    looked: Instant,
    quiet: Option<Instant>,
    lent: bool,
    why: Option<String>,
    by: u64,
    until: Instant,
    took: u128,
    curtain: Option<Child>,
    camera: Option<Child>,
    eye: Option<Eye>,
    keyboards: Option<Keys>,
}
/// Looks at a desktop that is not on the screen yet (luma-curtain eye). Two files in turn: the one handed on last is never written over by the next picture.
struct Eye {
    c: Child,
    f: [OwnedFd; 2],
    k: usize,
}
impl Eye {
    fn open(uid: u32, gid: u32) -> Option<Eye> {
        let f = [0, 1].map(|_| unsafe { libc::memfd_create(c"desktop".as_ptr(), libc::MFD_CLOEXEC) });
        if f.iter().any(|f| *f < 0) {
            return None;
        }
        let mut c = Command::new(format!("{LIB}/curtain"));
        c.args(["eye", &f[0].to_string(), &f[1].to_string()]).uid(uid).gid(gid).stdin(Stdio::piped()).stdout(Stdio::piped());
        unsafe {
            c.pre_exec(move || {
                for x in f {
                    libc::fcntl(x, libc::F_SETFD, 0);
                }
                Ok(())
            })
        };
        let f = f.map(|f| unsafe { OwnedFd::from_raw_fd(f) });
        c.spawn().map_err(|e| eprintln!("eye: {e}")).ok().map(|c| Eye { c, f, k: 1 })
    }
    /// CRTC:W:H:OFFSET for each screen, and the file.
    fn look(&mut self, sock: &str) -> Option<(String, &OwnedFd)> {
        self.k = 1 - self.k;
        self.c.stdin.as_mut()?.write_all(format!("{} {sock}\n", self.k).as_bytes()).ok()?;
        let l = line_of(&mut self.c, 1200)?;
        (l != "none").then(|| (l, &self.f[self.k]))
    }
}
impl Drop for Eye {
    fn drop(&mut self) {
        let _ = self.c.kill();
        let _ = self.c.wait();
    }
}
/// The next line such a helper says, "ready" left out.
fn line_of(c: &mut Child, ms: i32) -> Option<String> {
    let o = c.stdout.as_mut()?;
    let mut b: Vec<u8> = vec![];
    let t = Instant::now();
    loop {
        let s = String::from_utf8_lossy(&b).to_string();
        if let Some(l) = s.split_inclusive('\n').find(|l| l.ends_with('\n') && *l != "ready\n") {
            return Some(l.trim().to_string());
        }
        let mut p = libc::pollfd { fd: o.as_raw_fd(), events: libc::POLLIN, revents: 0 };
        let left = ms - t.elapsed().as_millis() as i32;
        if left <= 0 || unsafe { libc::poll(&mut p, 1, left) } < 1 {
            eprintln!("no picture in time");
            return None;
        }
        let mut x = [0u8; 4096];
        let n = o.read(&mut x).ok()?;
        if n == 0 {
            return None;
        }
        b.extend_from_slice(&x[..n])
    }
}
/// The gallery a change was asked in: how to tell it something, and which of the hold's apps it is.
struct Asker {
    s: UnixStream,
    id: u64,
    pid: i32,
    app: Option<String>,
    grows: bool,
}
impl Asker {
    fn say_with(&mut self, m: &str, f: &OwnedFd) {
        let mut c = Conn::new(match self.s.try_clone() {
            Ok(s) => s.into(),
            Err(_) => return,
        });
        c.push(
            format!("{m}\n").into_bytes(),
            vec![Rc::new(match f.try_clone() {
                Ok(f) => f,
                Err(_) => return,
            })],
        );
        c.flush()
    }
}
/// The connections whose gallery has said that its card fills the screen, or that are gone.
static GROWN: std::sync::Mutex<Vec<u64>> = std::sync::Mutex::new(vec![]);
struct Ending {
    name: String,
    group: Option<String>,
    vt: u32,
    done: Arc<AtomicBool>,
}
struct Seat {
    who: Who,
    login: String,
    base: Vec<String>,
    slots: [u32; 8],
    cur: Option<Desk>,
    next: Option<Next>,
    want: Option<(String, u64, Instant)>,
    ending: Vec<Ending>,
    rest_at: Option<(Instant, Option<Desk>)>,
    before: Vec<(u32, u32)>,
    tx: Sender<Msg>,
    leader: UnixStream,
    leader_id: u64,
    /// Since when and how long the sign-in waits for its first desktop; nothing once that is there.
    asked: Option<(Instant, Duration)>,
    went: signin::Went,
    /// A Mod's desktop that fell again and again: its fault, not the hold's.
    blame: Option<String>,
    /// Its program understands "well": one that was started before an update doesn't.
    minute: bool,
    /// The desktop that comes now is a way back: what the person chose stays the one to sign in to.
    instead: bool,
    names: Vec<(String, String)>,
    ours: Vec<u64>,
    x11: bool,
    locked: bool,
    fresh: bool,
    /// From the start of a change until shortly after it: the computer doesn't sleep before the lock is seen.
    awake: Option<Awake>,
    near: Option<Instant>,
    /// The screens, while a desktop starts behind the lock and nobody has them: the kernel would give them to the first program that opens one, a wallpaper maybe,
    /// and the desktop never got them.
    screens: Vec<fs::File>,
    count: u32,
    seen: BTreeMap<String, Vec<Win>>,
    wanted: Vec<String>, // the rows of the last `place`
    last: String,
    gave: Option<String>,
    asker: Option<Asker>,
}
enum Msg {
    Ask(String, UnixStream, u64, u32),
    Left(u64),
    LeaderGone(u64),
    DesktopGone(String, Option<i32>),
    Ended,
    HoldGone(u32, u64),
    Screen,
}

fn say(s: &mut UnixStream, m: &str) {
    let _ = s.write_all(format!("{m}\n").as_bytes());
}
fn run(c: &mut Command) -> Res<String> {
    let o = c.stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
    if o.status.success() {
        Ok(String::from_utf8_lossy(&o.stdout).into())
    } else {
        Err(format!("{:?}: {}", c.get_program(), String::from_utf8_lossy(&o.stderr).trim()))
    }
}
fn peer(s: &UnixStream) -> (i32, u32) {
    let mut c = libc::ucred { pid: 0, uid: u32::MAX, gid: 0 };
    let mut l = std::mem::size_of_val(&c) as u32;
    unsafe { libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, &mut c as *mut _ as _, &mut l) };
    (c.pid, c.uid)
}
/// How a program ended, from its pidfd (the kernel tells it once somebody has collected the program, since 6.15): the status as wait() gives it.
/// One of the few conversations a person can have with this program at a time.
struct Place(u32);
static TALKING: std::sync::Mutex<BTreeMap<u32, usize>> = std::sync::Mutex::new(BTreeMap::new());
impl Place {
    fn take(uid: u32) -> Option<Place> {
        let mut m = TALKING.lock().unwrap_or_else(|e| e.into_inner());
        let n = m.entry(uid).or_default();
        (*n < 24).then(|| {
            *n += 1;
            Place(uid)
        })
    }
}
impl Drop for Place {
    fn drop(&mut self) {
        let mut m = TALKING.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(n) = m.get_mut(&self.0) {
            *n -= 1;
            if *n == 0 {
                m.remove(&self.0);
            }
        }
    }
}
/// While it lives this thread touches files with the person's rights and no others: what lies below /run/user or in their home is theirs, links included.
struct AsPerson;
impl AsPerson {
    fn new(uid: u32, gid: u32) -> AsPerson {
        unsafe {
            libc::setfsgid(gid);
            libc::setfsuid(uid)
        };
        AsPerson
    }
}
impl Drop for AsPerson {
    fn drop(&mut self) {
        unsafe {
            libc::setfsuid(libc::geteuid());
            libc::setfsgid(libc::getegid())
        };
    }
}
struct Proc {
    pid: i32,
    parent: i32,
    session: i32,
    exe: String,
}
impl Proc {
    fn of(pid: i32) -> Option<Proc> {
        let s = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        let v: Vec<&str> = s.rsplit_once(')')?.1.split_whitespace().collect();
        let exe = fs::read_link(format!("/proc/{pid}/exe")).map(|p| p.to_string_lossy().into_owned()).unwrap_or_default();
        Some(Proc { pid, parent: v.get(1)?.parse().ok()?, session: v.get(3)?.parse().ok()?, exe })
    }
}
/// Who has windows, from the hold's own list: "ID pid=PID NAME .." and "win ID ..".
fn owners(status: &str, which: impl Fn(&str) -> bool) -> Vec<i32> {
    let mut ids = BTreeMap::new();
    for l in status.lines() {
        let v: Vec<&str> = l.split_whitespace().collect();
        if let [id, pid, name, ..] = v[..] {
            if let Some(p) = pid.strip_prefix("pid=").and_then(|p| p.parse::<i32>().ok()).filter(|_| which(name)) {
                ids.insert(id.to_string(), p);
            }
        }
    }
    let mut l: Vec<i32> =
        status.lines().filter_map(|l| l.strip_prefix("win ")?.split_whitespace().next()).filter_map(|id| ids.get(id).copied()).collect();
    l.sort();
    l.dedup();
    l
}
/// The programs among these that talk to the X server.
fn x11_apps(l: &[Proc]) -> Vec<i32> {
    let ss = run(Command::new("ss").args(["-xnH"])).unwrap_or_default();
    // the server's end carries the name; the number behind it is the app's end
    let ends: Vec<String> = ss
        .lines()
        .filter(|l| l.contains(".X11-unix/X"))
        .filter_map(|l| l.split_whitespace().rev().find(|w| w.bytes().all(|b| b.is_ascii_digit())).map(|n| format!("socket:[{n}]")))
        .collect();
    l.iter()
        .filter(|p| {
            fs::read_dir(format!("/proc/{}/fd", p.pid))
                .into_iter()
                .flatten()
                .flatten()
                .filter_map(|e| fs::read_link(e.path()).ok())
                .any(|x| ends.iter().any(|e| Path::new(e) == x))
        })
        .map(|p| p.pid)
        .collect()
}
/// For each program with a window: the one the desktop started for it (a shell script, a terminal), first, and all that one has started since.
fn families(l: &[Proc], with: &[i32], main: i32, own: &dyn Fn(&str) -> bool) -> Vec<Vec<i32>> {
    let of = |p: i32| l.iter().find(|x| x.pid == p);
    let mut r: Vec<Vec<i32>> = vec![];
    for p in with.iter().filter_map(|p| of(*p)).filter(|p| !own(&p.exe) && p.pid != main) {
        let mut top = p;
        while let Some(u) = of(top.parent).filter(|u| !own(&u.exe) && u.pid != main && u.pid != top.pid) {
            top = u
        }
        if r.iter().any(|g| g.contains(&top.pid)) {
            continue;
        }
        let mut g = vec![top.pid];
        loop {
            let s: Vec<i32> = g.iter().filter_map(|p| of(*p)).filter(|p| p.session == p.pid).map(|p| p.pid).collect();
            let more: Vec<i32> = l
                .iter()
                .filter(|x| !g.contains(&x.pid) && x.pid != main && !own(&x.exe) && (g.contains(&x.parent) || s.contains(&x.session)))
                .map(|x| x.pid)
                .collect();
            if more.is_empty() {
                break;
            }
            g.extend(more)
        }
        r.push(g)
    }
    r
}
fn exit_code(fd: i32) -> Option<i32> {
    for _ in 0..200 {
        let mut b = [0u8; 64];
        b[0] = 8;
        if unsafe { libc::ioctl(fd, 0xC040_FF0Bu32 as _, b.as_mut_ptr()) } == 0 && b[0] & 8 != 0 {
            return Some(i32::from_ne_bytes(b[60..64].try_into().unwrap()));
        }
        std::thread::sleep(Duration::from_millis(5))
    }
    None
}
fn tty_ioctl(vt: u32, nr: u64, v: i64) {
    if let Ok(f) = fs::OpenOptions::new().read(true).write(true).open(format!("/dev/tty{vt}")) {
        unsafe { libc::ioctl(f.as_raw_fd(), nr as _, v) };
    }
}
/// Which picture each screen shows, as the kernel numbers them.
fn pictures() -> Vec<(u32, u32)> {
    fn io<T>(f: &fs::File, nr: u64, v: &mut T) -> bool {
        let c = (3u64 << 30) | ((std::mem::size_of::<T>() as u64) << 16) | (0x64 << 8) | nr;
        unsafe { libc::ioctl(f.as_raw_fd(), c as _, v as *mut T) == 0 }
    }
    #[repr(C)]
    #[derive(Default)]
    struct All {
        fb: u64,
        crtc: u64,
        conn: u64,
        enc: u64,
        n: [u32; 4],
        a: [u32; 4],
    }
    #[repr(C)]
    #[derive(Default)]
    struct One {
        set: u64,
        n: u32,
        crtc: u32,
        fb: u32,
        x: [u32; 4],
        mode: [u32; 17],
    }
    let mut v = vec![];
    for e in fs::read_dir("/dev/dri").into_iter().flatten().flatten() {
        if !e.file_name().to_string_lossy().starts_with("card") {
            continue;
        }
        let Ok(f) = fs::OpenOptions::new().read(true).write(true).open(e.path()) else { continue };
        unsafe { libc::ioctl(f.as_raw_fd(), 0x641F) }; // only a reader
        let mut ids = [0u32; 32];
        let mut r = All { crtc: ids.as_mut_ptr() as u64, n: [0, 32, 0, 0], ..Default::default() };
        if !io(&f, 0xA0, &mut r) {
            continue;
        }
        for i in ids.iter().take(r.n[1].min(32) as usize) {
            let mut c = One { crtc: *i, ..Default::default() };
            if io(&f, 0xA1, &mut c) && c.fb != 0 {
                v.push((*i, c.fb))
            }
        }
    }
    v
}
fn vt_to(n: u32) {
    let c = closed();
    if !c.hidden {
        tty_ioctl(0, 0x5606, n as i64)
    }
}
/// While nothing may be seen, the screen shows an empty place of its own, and `vt_to` leads nowhere else. (Not the place of the sign-in: the last picture stays there.)
const EMPTY: u32 = 63;
/// Black, and what is typed there isn't written on it; so as long as this program keeps it open. The black dot: the kernel leaves the last picture on the screen until a
/// text console has something to show.
fn empty_place() {
    static T: std::sync::OnceLock<Option<fs::File>> = std::sync::OnceLock::new();
    T.get_or_init(|| {
        let mut f = fs::OpenOptions::new().read(true).write(true).custom_flags(libc::O_NOCTTY).open(format!("/dev/tty{EMPTY}")).ok()?;
        unsafe {
            let mut t: libc::termios = std::mem::zeroed();
            libc::tcgetattr(f.as_raw_fd(), &mut t);
            t.c_lflag &= !(libc::ECHO | libc::ECHONL | libc::ISIG);
            libc::tcsetattr(f.as_raw_fd(), libc::TCSANOW, &t);
        }
        let _ = f.write_all(b"\x1b[?25l\x1b[30;40m\x1b[2J\x1b[H.");
        Some(f)
    });
}
struct Closed {
    hidden: bool,
    /// The lock was seen in this change: `Awake` hides nothing any more.
    shut: bool,
    /// The latest `Awake`: one that is over hides nothing.
    turn: u64,
}
static CLOSED: std::sync::Mutex<Closed> = std::sync::Mutex::new(Closed { hidden: false, shut: false, turn: 0 });
fn closed() -> std::sync::MutexGuard<'static, Closed> {
    CLOSED.lock().unwrap_or_else(|e| e.into_inner())
}
fn hide(c: &mut Closed) {
    if !c.hidden {
        c.hidden = true;
        tty_ioctl(0, 0x5606, EMPTY as i64)
    }
}
/// The lock stands: what is on the screen may be seen again.
fn unhide() {
    let mut c = closed();
    c.hidden = false;
    c.shut = true
}
fn vt_of(session: &str) -> Option<u32> {
    match system(
        ("org.freedesktop.login1", &session_path(session), "org.freedesktop.DBus.Properties", "Get"),
        &[V::S("org.freedesktop.login1.Session".into()), V::S("VTNr".into())],
    )
    .ok()?
    .first()
    {
        Some(V::U(n)) => Some(*n),
        _ => None,
    }
}
fn vt_now() -> u32 {
    fs::read_to_string("/sys/class/tty/tty0/active").ok().and_then(|s| s.trim().trim_start_matches("tty").parse().ok()).unwrap_or(0)
}
/// The hold's control socket: only root can open it.
fn hold(uid: u32, line: &str, fd: Option<OwnedFd>, ms: u64) -> Res<String> {
    let s = UnixStream::connect(format!("/run/luma-swap/hold-{uid}.ctl")).map_err(|e| format!("hold: {e}"))?;
    let mut c = Conn::new(OwnedFd::from(s.try_clone().unwrap()));
    c.push(format!("{line}\n").into_bytes(), fd.into_iter().map(Rc::new).collect());
    c.flush();
    s.set_read_timeout(Some(Duration::from_millis(ms))).unwrap();
    let mut b = vec![];
    let mut t = [0u8; 4096];
    loop {
        let n = (&s).read(&mut t).map_err(|e| format!("hold: {e}"))?;
        if n == 0 {
            return Err("hold closed".into());
        }
        b.extend_from_slice(&t[..n]);
        let x = String::from_utf8_lossy(&b);
        if x.ends_with("ok\n") || (x.ends_with('\n') && (x.starts_with("swapped") || x.starts_with("error"))) {
            return if x.starts_with("error") { Err(x.trim().into()) } else { Ok(x.trim().into()) };
        }
    }
}
/// A question on a bus; the connection is made once and again when it broke.
fn ask(which: &std::sync::Mutex<Option<(String, Bus)>>, path: &str, uid: u32, q: (&str, &str, &str, &str), a: &[V]) -> Res<Vec<V>> {
    let mut b = which.lock().unwrap_or_else(|e| e.into_inner());
    for turn in 0..2 {
        if b.as_ref().map(|b| b.0 != path).unwrap_or(true) {
            *b = Some((path.into(), Bus::connect(path, uid)?))
        }
        match b.as_mut().unwrap().1.call(q.0, q.1, q.2, q.3, a) {
            Err(e) if e.starts_with("bus:") => {
                *b = None;
                if turn == 1 || e.contains("os error 11") {
                    return Err(e);
                }
            }
            r => return r,
        }
    }
    Err("bus".into())
}
fn system(q: (&str, &str, &str, &str), a: &[V]) -> Res<Vec<V>> {
    static B: std::sync::Mutex<Option<(String, Bus)>> = std::sync::Mutex::new(None);
    ask(&B, "/run/dbus/system_bus_socket", 0, q, a)
}
fn session_path(session: &str) -> String {
    let p: String = session
        .bytes()
        .enumerate()
        .map(|(i, c)| if c.is_ascii_alphabetic() || i > 0 && c.is_ascii_digit() { (c as char).to_string() } else { format!("_{c:02x}") })
        .collect();
    format!("/org/freedesktop/login1/session/{p}")
}
/// Is this login session locked? None: not known.
fn is_locked(session: &str) -> Option<bool> {
    match system(
        ("org.freedesktop.login1", &session_path(session), "org.freedesktop.DBus.Properties", "Get"),
        &[V::S("org.freedesktop.login1.Session".into()), V::S("LockedHint".into())],
    )
    .ok()?
    .first()
    {
        Some(V::B(b)) => Some(*b),
        _ => None,
    }
}

/// The login session a program runs in.
fn session_of(pid: i32) -> String {
    fs::read_to_string(format!("/proc/{pid}/cgroup"))
        .unwrap_or_default()
        .split_once("/session-")
        .and_then(|x| x.1.split_once(".scope"))
        .map(|x| x.0.into())
        .unwrap_or_default()
}
/// What has to be asked about a desktop to know whether it is locked. One with a `locker` in its conf (Hyprland) has the lock screen as a program of its own, which
/// tells it to the session of the sign-in instead of the desktop's; and when that program fails the screen stays locked without it.
#[derive(Clone)]
struct Lock {
    session: String,
    login: String,
    locker: Option<String>,
    uid: u32,
}
impl Lock {
    fn programs(&self) -> Vec<i32> {
        let Some(l) = &self.locker else { return vec![] };
        let mine = |e: &fs::DirEntry| {
            e.metadata().map(|m| m.uid() == self.uid).unwrap_or(false)
                && fs::read_link(e.path().join("exe")).map(|x| x == Path::new(l)).unwrap_or(false)
        };
        fs::read_dir("/proc").into_iter().flatten().flatten().filter(mine).filter_map(|e| e.file_name().to_str()?.parse().ok()).collect()
    }
    fn there(&self) -> bool {
        !self.programs().is_empty()
    }
    /// Two that were asked for at once: only one gets the lock, the other one stays for ever, and as long as it does nothing locks any more.
    fn one_only(&self) {
        let l = self.programs();
        if l.len() > 1 {
            let began = |p: &i32| {
                let s = fs::read_to_string(format!("/proc/{p}/stat")).unwrap_or_default();
                (s.rsplit(')').next().and_then(|x| x.split_whitespace().nth(19)?.parse::<u64>().ok()).unwrap_or(u64::MAX), *p)
            };
            let first = l.iter().min_by_key(|p| began(p)).copied();
            for p in l.iter().filter(|p| Some(**p) != first) {
                eprintln!("a second lock program: ended");
                unsafe { libc::kill(*p, libc::SIGKILL) };
            }
        }
    }
    fn on(&self) -> bool {
        is_locked(&self.session) == Some(true) || self.locker.is_some() && (is_locked(&self.login) == Some(true) || self.there())
    }
    /// Not known to be open counts as locked.
    fn maybe(&self) -> bool {
        self.on() || is_locked(&self.session).is_none()
    }
    fn close(&self) -> bool {
        self.close_in(7)
    }
    fn close_in(&self, turns: u32) -> bool {
        let mut l = vec!["lock-session", &self.session];
        if self.locker.is_some() && !self.login.is_empty() {
            l.push(&self.login)
        }
        // the sign-in may still be marked from before a fault: only the lock screen itself counts. A desktop that has just started may not hear the first word
        let locked = || self.on() && (self.locker.is_none() || self.there());
        for _ in 0..turns {
            // one that is on its way is enough
            if !self.there() {
                let _ = run(Command::new("loginctl").args(&l));
            }
            let t = Instant::now();
            while t.elapsed().as_millis() < 900 {
                self.one_only();
                if locked() {
                    return true;
                }
                std::thread::sleep(Duration::from_millis(20))
            }
        }
        locked()
    }
}
/// How long the computer has slept since it started, in ms.
fn slept() -> i64 {
    let at = |c| {
        let mut t = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        unsafe { libc::clock_gettime(c, &mut t) };
        t.tv_sec as i64 * 1000 + t.tv_nsec as i64 / 1_000_000
    };
    at(libc::CLOCK_BOOTTIME) - at(libc::CLOCK_MONOTONIC)
}
const LOCKED: &str = "the screen was locked meanwhile";
const NEAR: Duration = Duration::from_secs(10);
const STAY: Duration = Duration::from_secs(60); // a desktop started ahead waits this long for a click
const AFTER: Duration = Duration::from_millis(1000); // the dissolve is over
const SETTLE: Duration = Duration::from_millis(450); // from the click on: by then the picture before dissolves, even when a slow window is still at it
const CALM: Duration = Duration::from_millis(900); // the same behind a card that moves: a little more, so that nothing jumps afterwards
const GROW: Duration = Duration::from_millis(1500); // a card that has not filled the screen by then is not waited for
const DWELL: Duration = Duration::from_millis(120); // passing over a card is no interest
fn conf(name: &str) -> Res<BTreeMap<String, String>> {
    let d = desktops().join(name);
    if name.contains('/') || !d.join("conf").exists() {
        return Err(format!("no desktop {name}"));
    }
    Ok(fs::read_to_string(d.join("conf"))
        .map_err(|e| e.to_string())?
        .lines()
        .filter_map(|l| l.split_once(' '))
        .map(|(a, b)| (a.into(), b.trim().into()))
        .collect())
}
fn attribute(p: &Path, name: &std::ffi::CStr) -> Vec<u8> {
    let (Ok(c), mut v) = (std::ffi::CString::new(p.as_os_str().as_encoded_bytes()), vec![0u8; 512]) else { return vec![] };
    let n = unsafe { libc::getxattr(c.as_ptr(), name.as_ptr(), v.as_mut_ptr().cast(), v.len()) };
    v.truncate(n.max(0) as usize);
    v
}
/// Luma's Mods, as the portals tell apps apart: by the note that Flatpak puts into the root of every app.
fn is_mods(pid: i32) -> bool {
    fs::read_to_string(format!("/proc/{pid}/root/.flatpak-info"))
        .map(|t| t.lines().any(|l| l == "name=org.projectluma.Mods"))
        .unwrap_or(false)
}
fn is_part(l: &[String], e: &str) -> bool {
    l.iter().any(|x| x.strip_suffix('*').map(|p| e.starts_with(p)).unwrap_or(x == e)) && !l.iter().any(|x| x.strip_prefix('!') == Some(e))
}
/// The compositor to start. One with rights of its own on its file (KWin has them, for its place before other programs) is started by the system without what is
/// loaded into it (hidden.rs), and is blind while it is hidden: no screens, so no panels. A copy without those rights, only root's to change, takes its place.
fn plain(exe: &str) -> String {
    let (from, dir) = (Path::new(exe), Path::new("/run/luma-swap/bin"));
    let (Some(name), Ok(m)) = (from.file_name(), fs::metadata(from)) else { return exe.into() };
    if attribute(from, c"security.capability").is_empty() {
        return exe.into();
    }
    let (to, note) = (dir.join(name), dir.join(format!(".{}", name.to_string_lossy())));
    let is = format!("{}:{}:{}:{}.{}", m.dev(), m.ino(), m.len(), m.ctime(), m.ctime_nsec());
    let copy = || -> std::io::Result<()> {
        fs::create_dir_all(dir)?;
        let new = dir.join(format!("{}.new", name.to_string_lossy()));
        let _ = fs::remove_file(&new);
        std::io::copy(&mut fs::File::open(from)?, &mut fs::File::create(&new)?)?;
        fs::set_permissions(&new, fs::Permissions::from_mode(0o755))?;
        let (l, c) = (attribute(from, c"security.selinux"), std::ffi::CString::new(new.as_os_str().as_encoded_bytes())?);
        unsafe { libc::setxattr(c.as_ptr(), c"security.selinux".as_ptr(), l.as_ptr().cast(), l.len(), 0) };
        fs::rename(&new, &to)?;
        fs::write(&note, &is)
    };
    if !to.exists() || fs::read_to_string(&note).ok().as_deref() != Some(&is) {
        if let Err(e) = copy() {
            eprintln!("{exe}: {e}");
            return exe.into();
        }
    }
    to.to_string_lossy().into()
}
/// It is on this computer: known here, and its compositor is installed.
fn here(name: &str) -> bool {
    !name.contains('/') && conf(name).ok().and_then(|c| c.get("compositor").map(|p| Path::new(p).exists())).unwrap_or(false)
}
/// The desktop to sign in to next time: the account's own session, as if it had been chosen at the login screen. So the usual session knows it too, and a
/// Luma without this program.
fn note_last(uid: u32, name: &str) {
    let name = conf(name).map(|c| entry(name, &c)).unwrap_or_default();
    std::thread::spawn(move || {
        if !Path::new(&format!("/usr/share/wayland-sessions/{name}.desktop")).exists() {
            return eprintln!("the desktop used last has no sign-in of its own: {name}");
        }
        let a = "org.freedesktop.Accounts";
        let r = run(Command::new("busctl").args(["--json=short", "call", a, "/org/freedesktop/Accounts", a, "FindUserById", "x", &uid.to_string()]))
            .and_then(|o| o.split('"').find(|p| p.starts_with("/org/")).map(String::from).ok_or("no account".into()))
            .and_then(|p| run(Command::new("busctl").args(["call", a, &p, "org.freedesktop.Accounts.User", "SetSession", "s", &name])));
        match r {
            // up to 0.1.0-1.luma.6 it stood here
            Ok(_) => drop(fs::remove_file(format!("/var/lib/luma-hold/{uid}.desktop"))),
            Err(e) => eprintln!("the desktop used last can't be noted: {e}"),
        }
    });
}
/// The name of its file in wayland-sessions: what everything on this computer knows the session by (XDG_SESSION_DESKTOP).
fn entry(name: &str, conf: &BTreeMap<String, String>) -> String {
    conf.get("entry").cloned().unwrap_or(name.into())
}
fn group(name: &str) -> Option<String> {
    fs::read_to_string(desktops().join(name).join("conf")).ok()?.lines().find_map(|l| l.strip_prefix("group ").map(String::from))
}
fn mem_free() -> u64 {
    fs::read_to_string("/proc/meminfo")
        .ok()
        .and_then(|s| s.lines().find(|l| l.starts_with("MemAvailable"))?.split_whitespace().nth(1)?.parse().ok())
        .unwrap_or(0)
        / 1024
}
/// Low on battery: it is not charged and a fifth or less is left.
fn weak() -> bool {
    let g = |p: &Path, n: &str| fs::read_to_string(p.join(n)).unwrap_or_default().trim().to_string();
    let l: Vec<PathBuf> = fs::read_dir(std::env::var("LUMA_POWER").unwrap_or("/sys/class/power_supply".into()))
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| g(p, "type") == "Battery" && g(p, "scope") != "Device")
        .collect();
    l.iter().any(|p| g(p, "status") == "Discharging" && g(p, "capacity").parse::<u32>().map(|c| c <= 20).unwrap_or(false))
}
/// Reasons not to start a desktop before it is asked for. The change itself works all the same, it only takes longer.
fn too_little() -> Option<String> {
    if mem_free() < 900 {
        // the change itself needs both at once too: this is only about somebody who then doesn't choose it
        Some("not enough free memory".into())
    } else if weak() {
        Some("low battery".into())
    } else {
        None
    }
}
fn too_little_left() -> Option<String> {
    if mem_free() < 512 {
        Some("memory is short".into())
    } else if weak() {
        Some("low battery".into())
    } else {
        None
    }
}
struct Inhibit(Option<Child>);
impl Inhibit {
    fn stop(&mut self) {
        if let Some(mut c) = self.0.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
    }
}
impl Drop for Inhibit {
    fn drop(&mut self) {
        self.stop()
    }
}

/// The computer goes to sleep, or has slept, since the latest change began, and nobody has looked after the lock yet.
static SLEEPS: AtomicBool = AtomicBool::new(false);
fn sleeps() -> bool {
    SLEEPS.load(SeqCst)
}
/// Holds a sleep off (the login service waits 5 seconds at most) and notices it. The desktop before may no longer lock then, and the next one may not have heard.
/// Whoever finds `sleeps` sees to the lock and drops this; when that takes too long the screen shows nothing before the computer sleeps.
struct Awake {
    turn: u64,
    _hold: Arc<std::sync::Mutex<Inhibit>>,
}
impl Awake {
    /// `desks`: the desktops that may be in use then. Who has turned locking off in them isn't locked by this either, and the sleep waits for nothing.
    fn new(who: &Who, desks: &[&str]) -> Awake {
        let who = who.clone();
        let desks: Vec<String> = desks.iter().map(|d| d.to_string()).collect();
        empty_place();
        let turn = {
            let mut c = closed();
            c.shut = false;
            c.turn += 1;
            c.turn
        };
        SLEEPS.store(false, SeqCst);
        // it ends with its input: also when this program ends in whatever way
        let mut c = Command::new("systemd-inhibit")
            .args(["--what=sleep", "--mode=delay", "--who=Luma", "--why=Changing the desktop", "sh", "-c", "echo; exec cat"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .ok();
        if let Some(c) = &mut c {
            line_of(c, 500);
        }
        let held = Arc::new(std::sync::Mutex::new(Inhibit(c)));
        let ours = held.clone();
        std::thread::spawn(move || {
            let (before, mut since) = (slept(), None);
            while closed().turn == turn {
                let over = slept() > before + 300;
                if over || since.is_none() && going_to_sleep() {
                    if since.is_none() {
                        eprintln!("the computer {} in a change", if over { "slept" } else { "goes to sleep" });
                        if !desks.iter().any(|d| who.locks(d)) {
                            eprintln!("locking is turned off");
                            ours.lock().unwrap_or_else(|e| e.into_inner()).stop();
                            return;
                        }
                    }
                    since.get_or_insert_with(Instant::now);
                    let c = closed();
                    if c.turn == turn {
                        SLEEPS.store(true, SeqCst)
                    }
                }
                let mut c = closed();
                if c.turn == turn && !c.shut && (over || since.is_some_and(|t: Instant| t.elapsed().as_millis() > 3500)) {
                    hide(&mut c)
                }
                drop(c);
                std::thread::sleep(Duration::from_millis(40))
            }
        });
        Awake { turn, _hold: held }
    }
}
impl Drop for Awake {
    fn drop(&mut self) {
        let mut c = closed();
        if c.turn == self.turn {
            c.turn += 1;
            SLEEPS.store(false, SeqCst)
        }
    }
}
fn going_to_sleep() -> bool {
    let q = ("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.DBus.Properties", "Get");
    let r = system(q, &[V::S("org.freedesktop.login1.Manager".into()), V::S("PreparingForSleep".into())]);
    matches!(r.as_ref().ok().and_then(|v| v.first()), Some(V::B(true)))
}

impl std::ops::Deref for Seat {
    type Target = Who;
    fn deref(&self) -> &Who {
        &self.who
    }
}
impl Who {
    /// Whether a sleep locks this desktop, as the person has set it.
    fn locks(&self, desk: &str) -> bool {
        let p = desktops().join(desk).join("locks");
        !p.exists() || run(&mut self.as_user(&format!("exec {}", p.display()))).is_ok()
    }
    /// The sign-in gave up waiting: the usual session has begun. Its Shell has the same names, services and places as one that ends here.
    fn late(&self) -> bool {
        self.waits.as_ref().is_some_and(|s| closed_by_the_other(s))
    }
    fn as_user(&self, c: &str) -> Command {
        let mut x = self.program("bash");
        x.args(["-c", c]);
        x
    }
    fn program(&self, exe: &str) -> Command {
        let mut x = Command::new(exe);
        x.uid(self.uid).gid(self.gid).current_dir(&self.home).env_clear().envs([
            ("PATH", "/usr/local/bin:/usr/bin"),
            ("HOME", &self.home),
            ("USER", &self.user),
            ("LOGNAME", &self.user),
            ("LUMA_SWAP_LIB", LIB),
            ("XDG_RUNTIME_DIR", &self.rt),
            ("DBUS_SESSION_BUS_ADDRESS", &format!("unix:path={}/bus", self.rt)),
        ]);
        #[cfg(test)]
        x.env("PATH", format!("{}/bin:/usr/bin:/bin", self.rt));
        x
    }
    /// What the person's services and all they start are told, in place of what they were told before. A login script may have put a password there, and a
    /// command line can be read by everybody on this computer: it has the names only, the values go along in the program's own surroundings. The journal gets no value either.
    fn surroundings(&self, l: &[String]) {
        let mut v: Vec<(&str, &str)> = vec![];
        for x in l {
            let (k, y) = x.split_once('=').unwrap_or((x, "\n"));
            if !name_of_one(k) || y.contains('\n') {
                eprintln!("environment: left out {k:?}");
                continue;
            }
            v.retain(|o| o.0 != k); // a name twice and the manager takes none of them
            v.push((k, y))
        }
        v.retain(|x| !["XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"].contains(&x.0)); // where the manager is found: nobody changes that
        // the socket of the SSH keys is said by its own service, once, and that one outlives every desktop
        let _ = run(&mut self.as_user("systemctl --user unset-environment $(systemctl --user show-environment | cut -d= -f1 | grep -vE '^(PATH|HOME|USER|LOGNAME|SHELL|XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS|SSH_AUTH_SOCK)$')"));
        let hand = |v: &[(&str, &str)]| {
            #[cfg(not(test))]
            let exe = "/usr/bin/systemctl".to_string(); // not as the person's PATH has it, that is on its way with the others
            #[cfg(test)]
            let exe = format!("{}/bin/systemctl", self.rt);
            run(self.program(&exe).envs(v.iter().copied()).args(["--user", "import-environment"]).args(v.iter().map(|x| x.0))).is_ok()
        };
        // one the manager does not take must not cost all the others
        if !v.is_empty() && !hand(&v) {
            let bad: Vec<&str> = v.iter().filter(|x| !hand(&[**x])).map(|x| x.0).collect();
            eprintln!("environment: not taken: {}", bad.join(" "))
        }
    }
    fn dir(&self) -> String {
        format!("{}/luma-hold", self.rt)
    }
    fn theirs(&self) -> AsPerson {
        AsPerson::new(self.uid, self.gid)
    }
    /// Its folder for sockets and notes, made by the person and nobody's link to somewhere else.
    fn own_dir(&self) -> Res<()> {
        let _me = self.theirs();
        let p = self.dir();
        let _ = fs::create_dir(&p);
        let m = fs::symlink_metadata(&p).map_err(|e| e.to_string())?;
        if !m.is_dir() || m.uid() != self.uid {
            return Err(format!("{p} is not a folder of this person"));
        }
        fs::set_permissions(&p, fs::Permissions::from_mode(0o700)).map_err(|e| e.to_string())
    }
    /// An app that the desktop started as a child of its own (Hyprland's and COSMIC's key bindings, a terminal in autostart) lives in the desktop's login session
    /// and would end with it. Everything with a window goes, with the programs it started, into a scope of the person's own, as apps opened elsewhere have.
    /// False: something could not be moved.
    fn keep(&self, d: &Desk, session: &str, own: &dyn Fn(&str) -> bool) -> bool {
        let in_group = |g: String| -> Vec<i32> {
            fs::read_to_string(format!("/sys/fs/cgroup/{g}/cgroup.procs"))
                .unwrap_or_default()
                .lines()
                .filter_map(|l| l.parse().ok())
                .collect()
        };
        let there = || {
            let mut v = in_group(format!("system.slice/{}.service", d.unit));
            if !session.is_empty() {
                v.extend(in_group(format!("user.slice/user-{}.slice/session-{session}.scope", self.uid)))
            }
            v
        };
        let l: Vec<Proc> = there().into_iter().filter_map(Proc::of).collect();
        let status = hold(self.uid, "status", None, 1000).unwrap_or_default();
        let mut with = owners(&status, |_| true);
        if !owners(&status, |c| c.starts_with("xwayland-satell")).is_empty() {
            with.extend(x11_apps(&l))
        }
        let main = run(Command::new("systemctl").args(["show", &d.unit, "-p", "MainPID", "--value"]))
            .unwrap_or_default()
            .trim()
            .parse()
            .unwrap_or(0);
        let mut all = vec![];
        for g in families(&l, &with, main, own) {
            let name = format!("app-luma-kept-{}.scope", g[0]);
            let c = format!(
                "busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager StartTransientUnit 'ssa(sv)a(sa(sv))' {name} fail 1 PIDs au {} {} 0",
                g.len(),
                g.iter().map(|p| p.to_string()).collect::<Vec<_>>().join(" ")
            );
            match run(&mut self.as_user(&c)) {
                Ok(_) => eprintln!("{name}: {} of {} goes on", g.len(), d.name),
                Err(e) => eprintln!("{name}: {e}"),
            }
            all.extend(g)
        }
        let t = Instant::now();
        while !all.is_empty() && t.elapsed().as_millis() < 1500 {
            let left = there();
            all.retain(|p| left.contains(p));
            std::thread::sleep(Duration::from_millis(10))
        }
        if !all.is_empty() {
            eprintln!("{}: {all:?} could not be moved: its session stays open for them", d.name)
        }
        all.is_empty()
    }
    /// The programs of a desktop that placed themselves elsewhere (cosmic-session puts each into a scope of the person's).
    fn parts_of(&self, d: &Desk) -> Vec<String> {
        let mut l: Vec<String> = d.conf.get("shell").map(|s| s.split_whitespace().map(String::from).collect()).unwrap_or_default();
        l.extend(d.conf.get("compositor").iter().flat_map(|c| [c.to_string(), plain(c)]));
        l
    }
    fn strike(&self, d: &Desk, signals: &[i32]) {
        let l = self.parts_of(d);
        for (k, sig) in signals.iter().enumerate() {
            let mut n = 0;
            for e in fs::read_dir("/proc").into_iter().flatten().flatten() {
                let Some(pid) = e.file_name().to_str().and_then(|s| s.parse::<i32>().ok()) else { continue };
                if e.metadata().map(|m| m.uid() != self.uid).unwrap_or(true) {
                    continue;
                }
                if let Ok(x) = fs::read_link(e.path().join("exe")) {
                    if is_part(&l, &x.to_string_lossy()) {
                        unsafe { libc::kill(pid, *sig) };
                        n += 1
                    }
                }
            }
            if n == 0 {
                break;
            }
            if k + 1 < signals.len() {
                std::thread::sleep(Duration::from_millis(150))
            }
        }
    }
    /// It fell. Its other programs look for it again and again, as fast as they can, and nobody else gets a turn: they go first, and so does the place they look at.
    fn fallen(&self, d: &Desk) {
        self.strike(d, &[libc::SIGKILL]);
        let _me = self.theirs();
        let _ = fs::remove_file(&d.sock);
    }
    /// Everything a desktop started ends with it.
    fn finish(&self, d: &Desk) {
        let p = desktops().join(&d.name).join("end");
        let s = if d.session.is_empty() { self.scope(d) } else { d.session.clone() };
        let l = self.parts_of(d);
        let own = |e: &str| is_part(&l, e);
        if self.late() {
            let _ = run(Command::new("systemctl").args(["stop", &d.unit]));
            if !s.is_empty() {
                let _ = run(Command::new("loginctl").args(["terminate-session", &s]));
            }
            let _me = self.theirs();
            let _ = fs::remove_file(&d.sock);
            return;
        }
        let stop = || {
            if let Err(e) = p.exists().then(|| run(&mut self.as_user(&format!("exec {}", p.display())))).unwrap_or(Ok(String::new())) {
                eprintln!("end {}: {e}", d.name)
            }
        };
        // services that start again by themselves when their desktop is gone are stopped before it
        let first = d.conf.contains_key("services");
        if first {
            stop()
        }
        let kept = self.keep(d, &s, &own);
        if kept {
            let _ = run(Command::new("systemctl").args(["stop", &d.unit]));
        }
        // what the desktop started lives in its login session, not in the unit; apps have scopes of their own
        if kept && !s.is_empty() {
            let _ = run(Command::new("loginctl").args(["terminate-session", &s]));
            // what doesn't go when it is told (the X server of its own that Hyprland leaves behind) would keep the session open, and the next sign-in waiting
            let g = format!("/sys/fs/cgroup/user.slice/user-{}.slice/session-{s}.scope/cgroup.procs", self.uid);
            let left = || fs::read_to_string(&g).map(|l| !l.trim().is_empty()).unwrap_or(false);
            let t = Instant::now();
            while left() && t.elapsed().as_millis() < 500 {
                std::thread::sleep(Duration::from_millis(20))
            }
            if left() {
                let _ = run(Command::new("systemctl").args(["kill", "--signal=KILL", &format!("session-{s}.scope")]));
            }
        }
        self.strike(d, &[libc::SIGTERM, libc::SIGKILL]);
        if !first {
            stop()
        }
        let _me = self.theirs();
        let _ = fs::remove_file(&d.sock);
        let _ = fs::remove_file(format!("{}.lock", d.sock));
    }
    fn scope(&self, d: &Desk) -> String {
        // the login session the desktop runs in, from its first process: an older session on the same screen may still be closing
        let pid = run(Command::new("systemctl").args(["show", &d.unit, "-p", "MainPID", "--value"])).unwrap_or_default();
        session_of(pid.trim().parse().unwrap_or(0))
    }
}
impl Seat {
    /// A socket the apps find under `name`; whoever connects reaches the hold.
    fn offer(&mut self, name: &str, desk: &str) -> Res<()> {
        let (p, t) = (format!("{}/{name}", self.rt), format!("{}/new", self.dir()));
        let (l, ino) = {
            let _me = self.theirs();
            let _ = fs::remove_file(&t);
            let l = UnixListener::bind(&t).map_err(|e| e.to_string())?;
            fs::set_permissions(&t, fs::Permissions::from_mode(0o700)).ok();
            fs::rename(&t, &p).map_err(|e| e.to_string())?;
            (l, fs::symlink_metadata(&p).map(|m| m.ino()))
        };
        self.ours.extend(ino);
        self.names.retain(|n| n.0 != name);
        self.names.push((name.into(), desk.into()));
        hold(self.uid, &format!("listen {desk}"), Some(OwnedFd::from(l)), 2000).map(|_| ())
    }
    /// An X server without a desktop behind it answers nobody, and programs wait for it: there is none until the first desktop is up.
    fn no_x11(&mut self) {
        self.x11 = false;
        let _ = run(&mut self.as_user(
            // the number stays ours with nobody there yet: a desktop with an X server of its own takes the next one, as beside any other session
            "systemctl --user stop luma-x11.socket luma-x11.service; pkill -u $UID -x Xwayland; rm -f /tmp/.X11-unix/X0 /tmp/.X0-lock; printf '%10d\\n' $(systemctl show -P MainPID user@$UID) > /tmp/.X0-lock",
        ));
    }
    /// The same while a desktop that fell starts again; X11 apps that are open keep their server.
    fn rest_x11(&mut self) {
        self.x11 = false;
        let _ = run(&mut self.as_user("systemctl --user is-active -q luma-x11.service || systemctl --user stop luma-x11.socket"));
    }
    /// A desktop that ends takes "its" socket name with it; the apps still need that name.
    fn mend(&mut self) {
        for (n, d) in self.names.clone() {
            if !Path::new(&format!("{}/{n}", self.rt)).exists() {
                if let Err(e) = self.offer(&n, &d) {
                    eprintln!("mend {n}: {e}")
                }
            }
        }
        // a lock screen that is a program of its own and fell: the desktop stays shut, and nobody could open it
        if let Some(d) = self.cur.as_ref().filter(|d| d.conf.contains_key("locker")) {
            if is_locked(&self.login) == Some(true) && !self.lock_of(d).there() {
                let p = desktops().join(&d.name).join("locked");
                if run(&mut self.as_user(&format!("exec {}", p.display()))).is_ok() && !self.lock_of(d).there() {
                    eprintln!("the lock screen of {} is gone: again", d.name);
                    self.lock_of(d).close();
                }
            }
        }
    }
    /// Take the socket a new compositor made: it moves to a place only the hold and the desktop's own parts use, and the hold answers under its old name.
    fn adopt(&mut self, exe: &str, dst: &str) -> Option<String> {
        for e in fs::read_dir(&self.rt).ok()?.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            if !n.starts_with("wayland-") || n.ends_with(".lock") || n.contains('.') {
                continue;
            }
            let p = e.path();
            if e.metadata().map(|m| self.ours.contains(&m.ino())).unwrap_or(true) {
                continue;
            }
            let Ok(s) = UnixStream::connect(&p) else { continue };
            let pid = peer(&s).0;
            if fs::read_link(format!("/proc/{pid}/exe")).ok()? != Path::new(exe) {
                continue;
            }
            {
                let _me = self.theirs();
                fs::rename(&p, dst).ok()?;
                let _ = fs::rename(p.with_extension("lock"), format!("{dst}.lock"));
            }
            if let Err(e) = self.offer(&n, dst) {
                eprintln!("adopt {n}: {e}");
                return None;
            }
            return Some(n);
        }
        None
    }
    fn setenv(&self, d: &str, names: &str, extra: &[String]) {
        // what apps started from now on see
        let mut l: Vec<String> = self
            .base
            .iter()
            .filter(|x| {
                !["WAYLAND_DISPLAY=", "DISPLAY=", "XDG_CURRENT_DESKTOP=", "XDG_SESSION_DESKTOP=", "XDG_SESSION_ID=", "XDG_VTNR="]
                    .iter()
                    .any(|k| x.starts_with(k))
            })
            .cloned()
            .collect();
        l.extend([
            "WAYLAND_DISPLAY=wayland-0".into(),
            "DISPLAY=:0".into(),
            format!("XDG_CURRENT_DESKTOP={names}"),
            format!("XDG_SESSION_DESKTOP={}", conf(d).map(|c| entry(d, &c)).unwrap_or(d.into())),
            "XDG_SESSION_TYPE=wayland".into(),
            "XDG_SESSION_CLASS=user".into(), // services that are not for the login screen start only with this
        ]);
        for e in extra {
            let k = format!("{}=", e.split('=').next().unwrap());
            l.retain(|y| !y.starts_with(&k));
            l.push(e.clone())
        } // what the desktop said about itself
        let said = {
            let _me = self.theirs();
            fs::read_to_string(format!("{}/{d}.env", self.dir())).unwrap_or_default()
        };
        for x in said.lines() {
            if let Some((k, _)) = x.split_once('=') {
                l.retain(|y| !y.starts_with(&format!("{k}=")));
                l.push(x.into())
            }
        }
        self.surroundings(&l)
    }
    fn begin(&mut self, name: &str, vt: u32) -> Res<Desk> {
        let conf = conf(name)?;
        self.count += 1;
        let unit = format!("luma-desktop-{}-{name}-{}", self.uid, self.count); // never the same name twice: news of an old one must not hit a new one
        let sock = format!("{}/{name}", self.dir());
        {
            let _me = self.theirs();
            let _ = fs::remove_file(&sock);
            let _ = fs::remove_file(format!("{sock}.told"));
        }
        let _ = fs::remove_file(format!("/run/luma-swap/{unit}.log"));
        tty_ioctl(vt, 0x4B3A, 1); // no text console may show on the way
        let _ = run(Command::new("systemctl").args(["reset-failed", &unit]));
        let (mut c, told) = self.start_of(name, &conf, &unit, vt);
        self.fresh = false;
        // the service manager reads it while it starts the desktop, and nobody else ever
        let f = env_file(&unit);
        let _ = fs::remove_file(&f);
        let r = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&f)
            .and_then(|mut f| f.write_all(told.as_bytes()))
            .map_err(|e| format!("{f}: {e}"))
            .and_then(|_| run(&mut c));
        let _ = fs::remove_file(&f);
        r?;
        let pid: i32 = run(Command::new("systemctl").args(["show", &unit, "-p", "MainPID", "--value"]))?.trim().parse().unwrap_or(0);
        self.tend(unit.clone(), pid);
        Ok(Desk { name: name.into(), vt, unit, session: String::new(), sock, conf, public: None })
    }
    /// How a desktop is started, and what it is told: in a file of its own. Everybody may ask the service manager for what stands in the call.
    fn start_of(&self, name: &str, conf: &BTreeMap<String, String>, unit: &str, vt: u32) -> (Command, String) {
        let mut c = Command::new("systemd-run");
        let names = conf.get("names").cloned().unwrap_or(name.into());
        c.args([
            "-q",
            "--collect",
            "--unit",
            unit,
            &format!("--uid={}", self.uid),
            "-p",
            "PAMName=luma-desktop",
            "-p",
            &format!("TTYPath=/dev/tty{vt}"),
            "-p",
            "TTYReset=no",
            "-p",
            "TTYVHangup=no",
            "-p",
            "KillMode=control-group",
            "-p",
            "TimeoutStopSec=2",
            "-p",
            "TimeoutStopFailureMode=kill",
            "-p",
            &format!("StandardOutput=append:/run/luma-swap/{unit}.log"),
            "-p",
            &format!("StandardError=append:/run/luma-swap/{unit}.log"),
            "-p",
            &format!("WorkingDirectory={}", self.home),
            "-p",
            "OOMScoreAdjust=-500",
            "-p",
            &format!("EnvironmentFile={}", env_file(unit)),
        ]);
        let mut l: Vec<String> = self
            .base
            .iter()
            .filter(|l| {
                !["XDG_SESSION_ID=", "XDG_VTNR=", "XDG_SEAT=", "WAYLAND_DISPLAY=", "DISPLAY=", "NOTIFY_SOCKET="]
                    .iter()
                    .any(|k| l.starts_with(k))
            })
            .cloned()
            .collect();
        l.extend([
            "XDG_SEAT=seat0".into(),
            format!("XDG_VTNR={vt}"),
            "XDG_SESSION_TYPE=wayland".into(),
            "XDG_SESSION_CLASS=user".into(),
            format!("XDG_SESSION_DESKTOP={}", entry(name, conf)),
            format!("XDG_CURRENT_DESKTOP={names}"),
            format!("LUMA_DESK={name}"),
            format!("LUMA_SWAP_LIB={LIB}"),
            format!("LUMA_COMPOSITOR={}", plain(conf.get("compositor").map(|s| s.as_str()).unwrap_or(""))),
            "DISPLAY=:0".into(),
        ]);
        if self.cur.is_none() && self.fresh {
            l.push("LUMA_FIRST=1".into());
        }
        c.args(["setpriv", "--ambient-caps", "-all", "--inh-caps", "-all"]).arg(desktops().join(name).join("start"));
        (c, l.iter().filter_map(|l| env_line(l)).collect())
    }
    /// Tells when the desktop with this process is gone, and how it ended.
    fn tend(&self, u: String, pid: i32) {
        let tx = self.tx.clone();
        let f = if pid > 0 { unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) as i32 } } else { -1 };
        std::thread::spawn(move || {
            // tells when the desktop is gone
            let mut how = None;
            if f >= 0 {
                let mut p = libc::pollfd { fd: f, events: libc::POLLIN, revents: 0 };
                while unsafe { libc::poll(&mut p, 1, -1) } < 1 {}
                how = exit_code(f);
                unsafe { libc::close(f) };
            }
            let _ = tx.send(Msg::DesktopGone(u, how));
        });
    }
    /// The compositor by itself, where it is not the first program of its desktop: Hyprland and COSMIC start a new one when it falls, which knows nothing of the apps
    /// that wait. So its fault ends the desktop. In good order it goes with the desktop, which then says how it was meant.
    fn tend_compositor(&self, d: &Desk) {
        let Ok(s) = UnixStream::connect(&d.sock) else { return };
        let pid = peer(&s).0;
        if pid <= 0
            || run(Command::new("systemctl").args(["show", &d.unit, "-p", "MainPID", "--value"]))
                .map(|m| m.trim() == pid.to_string())
                .unwrap_or(true)
        {
            return;
        }
        let f = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) as i32 };
        if f < 0 {
            return;
        }
        let (tx, u) = (self.tx.clone(), d.unit.clone());
        std::thread::spawn(move || {
            let mut p = libc::pollfd { fd: f, events: libc::POLLIN, revents: 0 };
            while unsafe { libc::poll(&mut p, 1, -1) } < 1 {}
            let how = exit_code(f);
            unsafe { libc::close(f) };
            let fault = how.map(|c| !matches!(c & 0x7f, 0 | 15)).unwrap_or(false);
            if !fault {
                std::thread::sleep(Duration::from_secs(4))
            }
            let _ = tx.send(Msg::DesktopGone(u, how.filter(|c| *c != 0)));
        });
    }
    /// The sign-in is over: the session program ends, and with it the session.
    fn over(&mut self, fault: bool) {
        let _ = fs::remove_file(SEAT);
        if let (false, Some(d)) = (fault, &self.cur) {
            failed(self.uid, &d.name).set(0)
        }
        let word = self.went.over(fault);
        say(&mut self.leader, &self.blame.take().filter(|_| fault).map(|d| format!("{word} {d}")).unwrap_or(word.into()));
        let _ = self.leader.shutdown(std::net::Shutdown::Both);
    }
    fn ready(&mut self, d: &mut Desk) -> bool {
        if d.public.is_none() {
            d.public = self.adopt(&plain(d.conf.get("compositor").map(|s| s.as_str()).unwrap_or("")), &d.sock);
            if d.public.is_none() {
                return false;
            }
            self.tend_compositor(d);
        }
        let r = d.conf.get("ready").cloned().unwrap_or_default();
        match r.split_once(':') {
            Some(("log", t)) => fs::read_to_string(format!("/run/luma-swap/{}.log", d.unit)).map(|s| s.contains(t)).unwrap_or(false),
            Some(("bus", t)) => run(&mut self.as_user(&format!("busctl --user status {t}"))).is_ok(),
            _ => true,
        }
    }
    fn vt_free(&self) -> u32 {
        // other sessions of this computer, a second person's for example
        let taken: Vec<u32> = fs::read_dir("/run/systemd/sessions")
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|e| fs::read_to_string(e.path()).ok())
            .filter_map(|s| s.lines().find_map(|l| l.strip_prefix("VTNR=").and_then(|v| v.parse().ok())))
            .collect();
        let used = |v: u32| {
            taken.contains(&v)
                || self.cur.iter().chain(self.next.iter().map(|n| &n.d)).any(|d| d.vt == v)
                || self.ending.iter().any(|e| e.vt == v && !e.done.load(SeqCst))
        };
        // a desktop that fell behind the lock leaves its place free and on the screen: what starts there is seen before it is locked
        let seen = if self.locked { vt_now() } else { 0 };
        let mut free = self.slots.iter().filter(|v| **v != seen);
        *free.clone().find(|v| !used(**v)).or(free.next()).unwrap_or(&self.slots[0])
    }
    /// End a desktop without keeping anybody waiting for it.
    fn end(&mut self, d: Desk) {
        let done = Arc::new(AtomicBool::new(false));
        let e = Ending { name: d.name.clone(), group: d.conf.get("group").cloned(), vt: d.vt, done: done.clone() };
        let (who, tx) = (self.who.clone(), self.tx.clone());
        self.ending.retain(|e| !e.done.load(SeqCst));
        self.ending.push(e);
        std::thread::spawn(move || {
            let t = Instant::now();
            who.finish(&d);
            done.store(true, SeqCst);
            if !Path::new("/run/luma-swap/debug").exists() {
                let _ = fs::remove_file(format!("/run/luma-swap/{}.log", d.unit));
                // memory; it ended because it was asked to
            }
            eprintln!("{} is gone after {} ms", d.name, t.elapsed().as_millis());
            let _ = tx.send(Msg::Ended);
        });
    }
    /// A desktop can't start while an older one of its kind still ends.
    fn in_the_way(&self, name: &str) -> bool {
        let g = group(name);
        self.ending.iter().any(|e| !e.done.load(SeqCst) && (e.name == name || g.is_some() && e.group == g))
    }
    fn settle(&mut self, which: impl Fn(&Ending) -> bool) {
        let t = Instant::now();
        while t.elapsed().as_secs() < 10 && self.ending.iter().any(|e| !e.done.load(SeqCst) && which(e)) {
            std::thread::sleep(Duration::from_millis(5))
        }
    }

    /// Somebody shows interest in a desktop: its card is pointed at, focused or touched.
    fn look(&mut self, name: &str, by: u64) -> Res<String> {
        self.afterwards(true);
        if self.cur.as_ref().map(|c| c.name == name).unwrap_or(true) {
            self.leave("not needed");
            return Ok("here".into());
        }
        if !here(name) {
            return Err(format!("no desktop {name}"));
        }
        if let Some(n) = self.next.as_mut().filter(|n| n.d.name == name) {
            n.by = by;
            n.until = Instant::now() + STAY;
            self.want = None;
            return Ok(if n.whole { "whole" } else { "starting" }.into());
        }
        self.leave("another one");
        if let Some(w) = too_little() {
            return Err(w);
        }
        self.want = Some((name.into(), by, Instant::now() + DWELL));
        Ok("starting".into())
    }
    /// The interest is over: what was started for it goes, and everything is as before.
    fn leave(&mut self, why: &str) {
        self.want = None;
        let Some(mut n) = self.next.take() else { return };
        eprintln!("{} not used: {why}", n.d.name);
        if self.late() {
            n.d.session = self.scope(&n.d) // asked before its first process is gone: all that can be ended for certain
        }
        if let Some(o) = self.cur.take() {
            if n.lent {
                self.shell(&o.name, "Reclaim", &[]);
            }
            self.tell_parts(&[&o]);
            if n.told {
                self.environment(&o, None);
            }
            self.cur = Some(o);
        }
        {
            let _me = self.theirs();
            let _ = fs::remove_file(format!("{}/{}.told", self.dir(), n.d.name));
        }
        for mut c in [n.curtain, n.camera].into_iter().flatten() {
            let _ = c.kill();
            let _ = c.wait();
        }
        // nobody was in it: nothing to put in order, and one that has only just begun doesn't hear that it is over (5 s, and a core dump, for a shell)
        let _ = run(Command::new("systemctl").args(["kill", "--signal=KILL", &n.d.unit]));
        self.end(n.d);
        self.agent(true);
    }
    /// Programs that belong to these desktops are joined to them directly.
    fn tell_parts(&self, l: &[&Desk]) {
        let _ = hold(
            self.uid,
            &format!("shell {}", l.iter().filter_map(|d| d.conf.get("shell").cloned()).collect::<Vec<_>>().join(" ")),
            None,
            2000,
        );
    }
    /// The lock is not only on its way: the desktop shows nothing else any more. Asked where the lock screen is a program of its own.
    fn covered(&self, d: &Desk, ms: u128) -> bool {
        let p = desktops().join(&d.name).join("locked");
        let t = Instant::now();
        while p.exists() && run(&mut self.as_user(&format!("exec {}", p.display()))).is_err() {
            if t.elapsed().as_millis() >= ms {
                return false;
            }
            std::thread::sleep(Duration::from_millis(30))
        }
        true
    }
    fn lock_of(&self, d: &Desk) -> Lock {
        Lock { session: d.session.clone(), login: self.login.clone(), locker: d.conf.get("locker").cloned(), uid: self.uid }
    }
    /// The surroundings the person had before any desktop of ours: whatever session follows starts from those.
    fn usual_environment(&self) {
        if !self.base.is_empty() {
            self.surroundings(&self.base)
        }
    }
    /// Screen sharing, screenshots and file dialogs go through a service that asks once, when it starts, which desktop this is. It starts anew, but not
    /// while one of its windows is open: the app behind it would wait for an answer that never comes.
    fn portals(&self) {
        let h = hold(self.uid, "status", None, 1000).unwrap_or_default();
        if owners(&h, |c| c.starts_with("xdg-desktop-por")).is_empty() {
            let mut c = self.as_user("systemctl --user try-restart --no-block xdg-desktop-portal.service");
            std::thread::spawn(move || run(&mut c));
        }
    }
    /// The person's graphical session begins with the first desktop, not before its services can be told which one that is and where its display is: many of
    /// them read this when they start and never again. Portals that start without it offer nothing of this desktop's (saved passwords, screen sharing,
    /// screenshots) for as long as they run. It is there before the desktop's own services, which would hold it up; one that is slow keeps nobody waiting.
    fn session(&self) {
        if let Err(e) = run(&mut self.as_user("timeout 4 systemctl --user start luma-session.target")) {
            eprintln!("session: {e}")
        }
    }
    /// What every service hears that starts while this desktop does; then its own are let go.
    fn tell(&self, d: &Desk, public: &str) {
        self.environment(d, Some(public));
        if self.cur.is_none() {
            self.session()
        }
        let _me = self.theirs();
        let _ = fs::write(format!("{}/{}.told", self.dir(), d.name), "");
    }
    fn environment(&self, d: &Desk, address: Option<&str>) {
        self.setenv(
            &d.name,
            d.conf.get("names").unwrap_or(&d.name),
            &address.map(|a| vec![format!("WAYLAND_DISPLAY={a}")]).unwrap_or_default(),
        )
    }

    /// The question for the administrator's password: the system wants one program per sign-in to ask it. A shell asks for this desktop only while no other
    /// one is there or on its way, so that each finds the place free; KDE, COSMIC and Hyprland have programs of their own for it.
    fn agent(&self, on: bool) {
        if let Some(d) = self.cur.as_ref().filter(|d| d.conf.get("helper").map(|h| h == "shell") == Some(true)) {
            self.shell(&d.name, "Agent", &[V::B(on)]);
        }
    }
    fn prepare(&mut self, name: &str, by: u64) -> Res<()> {
        self.want = None;
        self.agent(false);
        let t0 = Instant::now();
        // two desktops with the same names on the bus: the one on the screen lends them until the new one has started
        let lent = self.cur.as_ref().map(|o| o.conf.contains_key("group") && o.conf.get("group") == group(name).as_ref()).unwrap_or(false);
        let old = self.cur.as_ref().map(|o| o.name.clone()).unwrap_or_default();
        if lent {
            self.shell(&old, "Yield", &[]);
        }
        let vt = self.vt_free();
        if self.locked && self.cur.is_none() {
            // The system lends the screens to whoever is in front. Behind the lock that is nobody just now, and Hyprland opens them by itself: lent until it is in front
            for e in fs::read_dir("/dev/dri").into_iter().flatten().flatten() {
                if e.file_name().to_string_lossy().starts_with("card") {
                    self.screens.extend(fs::OpenOptions::new().read(true).write(true).open(e.path()));
                    let _ = run(Command::new("setfacl").arg("-m").arg(format!("u:{}:rw", self.uid)).arg(e.path()));
                }
            }
            self.keep_screens();
        }
        let d = match self.begin(name, vt) {
            Ok(d) => d,
            Err(e) => {
                if lent {
                    self.shell(&old, "Reclaim", &[]);
                }
                self.agent(true);
                return Err(e);
            }
        };
        self.tell_parts(&std::iter::once(&d).chain(&self.cur).collect::<Vec<_>>());
        // behind a locked screen nobody sees it before it is locked too
        if self.cur.is_none() && !self.locked {
            vt_to(vt)
        }
        let first = self.cur.is_none();
        self.next = Some(Next {
            d,
            t0,
            told: false,
            ready: false,
            whole: false,
            going: false,
            looked: Instant::now(),
            quiet: None,
            lent,
            why: None,
            by,
            until: Instant::now() + STAY,
            took: 0,
            curtain: None,
            camera: if first { None } else { Seat::camera() },
            eye: if first { None } else { Eye::open(self.uid, self.gid) },
            keyboards: if first { None } else { Some(Keys::open(self.uid)) },
        });
        Ok(())
    }
    /// One look at how far the hidden desktop is.
    fn keep_screens(&self) {
        for f in &self.screens {
            unsafe { libc::ioctl(f.as_raw_fd(), 0x641E as _, 0) };
        }
    }
    fn progress(&mut self) {
        self.keep_screens();
        let Some(mut n) = self.next.take() else { return };
        let old = self.cur.is_some();
        if n.whole || n.why.is_some() {
            self.next = Some(n);
            return;
        }
        let limit = if old { std::env::var("LUMA_SWAP_LIMIT").ok().and_then(|s| s.parse().ok()).unwrap_or(8) } else { 40 };
        if n.t0.elapsed() > Duration::from_secs(limit) {
            n.why = Some("did not start in time".into());
            let log = fs::read_to_string(format!("/run/luma-swap/{}.log", n.d.unit)).unwrap_or_default();
            let last: Vec<&str> = log.lines().rev().filter(|l| !l.trim().is_empty()).take(12).collect();
            let how = run(Command::new("systemctl").args(["show", &n.d.unit, "-p", "ActiveState", "-p", "SubState", "-p", "Result"]))
                .unwrap_or_default();
            eprintln!("{}: told {}, ready {}, {}; its last words:", n.d.name, n.told, n.ready, how.trim().replace('\n', " "));
            for l in last.iter().rev() {
                eprintln!("  {}", l.chars().take(200).collect::<String>())
            }
            // the youngest programs of the person: how far it came
            let ps = run(Command::new("ps").args(["-u", &self.uid.to_string(), "-o", "etimes=,wchan:24=,args=", "--sort=etimes"]))
                .unwrap_or_default();
            for l in ps.lines().take(12) {
                eprintln!("  {}", l.chars().take(140).collect::<String>())
            }
        }

        // one that ended is not waited for (its message is read only after this change)
        if n.why.is_none()
            && n.t0.elapsed().as_millis() > 300
            && !Path::new(&format!("/sys/fs/cgroup/system.slice/{}.service", n.d.unit)).exists()
        {
            n.why = Some("ended by itself".into())
        }
        if n.why.is_none() && !n.ready {
            // the services of the new desktop start while it is hidden: what they are told must lead to it, not to the one on the screen
            let r = self.ready(&mut n.d);
            if let (false, Some(p)) = (n.told, n.d.public.clone()) {
                n.told = true;
                self.tell(&n.d, &p)
            } else if r && n.told {
                n.ready = true
            }
        }
        // the panels and the wallpaper of a desktop with programs of its own: whole when they have nothing more to say
        if n.why.is_none() && n.ready {
            let done = !old || !n.d.conf.contains_key("quiet") || self.panels(&mut n);
            if done {
                let s = desktops().join(&n.d.name).join("hidden");
                if old && s.exists() {
                    let _ = run(&mut self.as_user(&format!("LUMA_DESK={} exec {}", n.d.name, s.display())));
                }
                if old {
                    n.curtain = self.hang(&n.d);
                }
                n.whole = true;
                n.took = n.t0.elapsed().as_millis();
                if old && !n.going {
                    self.rest(&mut n)
                }
            }
        }
        self.next = Some(n);
    }
    fn panels(&self, n: &mut Next) -> bool {
        let t = *n.quiet.get_or_insert_with(Instant::now);
        let ms = t.elapsed().as_millis();
        let q = hold(self.uid, "quiet", None, 500).unwrap_or_default();
        let v: Vec<u32> = q.split_whitespace().filter_map(|x| x.parse().ok()).collect();
        if ms < 1500 && !(v.len() == 2 && v[0] > 0 && v[1] >= 120) {
            return false;
        }
        if n.d.conf.get("helper").map(|h| h == "kwin") != Some(true) {
            return true;
        }
        if self.kwin(&n.d, "out(workspace.stackingOrder.some(w => w.dock && w.frameGeometry.height > 8) && workspace.stackingOrder.some(w => w.desktopWindow))").map(|s| s.contains("true")).unwrap_or(true) { return true }
        if ms >= 2500 {
            eprintln!("kde is not whole: {:?}", self.kwin(&n.d, "for (const w of workspace.stackingOrder) out([w.resourceClass, w.caption, w.dock, w.desktopWindow, w.frameGeometry.height].join(' ')); out(workspace.screens.length)"));
        }
        ms >= 2500
    }
    /// It is ready and nobody has clicked yet: names and environment belong to the desktop in use until then.
    fn rest(&mut self, n: &mut Next) {
        let Some(o) = &self.cur else { return };
        if n.lent {
            n.lent = false;
            self.gave = Some(n.d.unit.clone());
            let t = Instant::now();
            while self
                .bus((&format!("org.simplyluma.Swap.{}", n.d.name), "/org/simplyluma/Swap", "org.simplyluma.Swap", "State"), &[])
                .is_err()
                && t.elapsed().as_millis() < 1500
            {
                std::thread::sleep(Duration::from_millis(15))
            }
            self.shell(&n.d.name, "Yield", &[]);
            self.shell(&o.name, "Reclaim", &[]);
        }
        self.environment(o, None);
        eprintln!("{} waits, whole after {} ms", n.d.name, n.took);
    }
    /// Called again and again while something is started ahead.
    fn tick(&mut self) {
        self.afterwards(false);
        if let Some((name, by, at)) = self.want.clone() {
            if Instant::now() >= at && !self.in_the_way(&name) {
                self.keep_awake(&name);
                if let Err(e) = self.prepare(&name, by) {
                    eprintln!("ahead: {e}")
                }
            }
        }
        self.progress();
        let Some(n) = &mut self.next else { return };
        if let Some(w) = n.why.clone() {
            self.leave(&w);
            return;
        }
        if Instant::now() > n.until {
            self.leave("nobody came");
            return;
        }
        if n.looked.elapsed().as_millis() > 900 {
            n.looked = Instant::now();
            let g = self.cur.as_ref().map(|o| self.lock_of(o).on()).unwrap_or(false);
            if g {
                self.leave("the screen is locked");
                self.near = Some(Instant::now() + NEAR);
                self.shut()
            } else if let Some(w) = too_little_left() {
                self.leave(&w)
            }
        }
    }

    /// The change, and once more when the new desktop ended while it started: the computer may have been short of something for a moment.
    fn swap(&mut self, name: &str) -> Res<String> {
        self.keep_awake(name);
        let r = match self.swap_once(name) {
            Err(e) if self.cur.is_some() && e.ends_with("ended by itself") => {
                eprintln!("{e}: once more");
                self.swap_once(name)
            }
            r => r,
        };
        self.near = Some(Instant::now() + NEAR);
        // a lock that called the change off has to be seen: Hyprland's lock program ends by a fault when it starts just then
        if sleeps() || closed().hidden || r.as_ref().is_err_and(|e| e.contains(LOCKED) || e.contains("could not be locked")) {
            self.shut()
        }
        r
    }
    /// The word that the computer goes to sleep may fall between two desktops: the one before no longer locks, the next one hasn't heard.
    fn after_a_sleep(&mut self) {
        if self.awake.is_some() && (sleeps() || closed().hidden) {
            self.leave(LOCKED);
            self.shut()
        }
        // one that was only looked at has begun already: until it is gone or used
        if self.next.is_none() && self.near.is_none_or(|t| t < Instant::now()) {
            self.near = None;
            self.awake = None;
            if closed().hidden {
                self.shut()
            }
        }
    }
    fn keep_awake(&mut self, name: &str) {
        let desks: Vec<&str> = self.cur.iter().map(|d| d.name.as_str()).chain([name]).collect();
        self.awake = Some(Awake::new(&self.who, &desks))
    }
    /// Sees to it that the desktop in use is locked; the computer may sleep then. When that takes too long, or it has slept already, nothing is shown until the lock
    /// stands (`Awake`). A desktop that can't be locked is ended: the apps wait in the hold, and it comes back behind the lock, or another one does.
    fn shut(&mut self) {
        let Some(d) = &self.cur else { return };
        let l = self.lock_of(d);
        // a GNOME Shell says it is locked as soon as it begins: its shield, and our picture that dissolves over it, take half a second more
        let shield = d.conf.get("helper").is_some_and(|h| h == "shell");
        let stands = |ms| {
            let t = Instant::now();
            loop {
                l.one_only();
                if l.on()
                    && (l.locker.is_none() || l.there())
                    && self.covered(d, 0)
                    && (!shield || self.shell(&d.name, "Shut", &[]).is_some_and(|s| s == "yes"))
                {
                    let mut c = closed();
                    c.shut = !c.hidden;
                    return c.shut;
                }
                if t.elapsed().as_millis() >= ms || closed().hidden {
                    return false;
                }
                std::thread::sleep(Duration::from_millis(30))
            }
        };
        // while its place is away no desktop draws, and its last picture would come back first: then only a new one, behind the lock
        let hidden = || closed().hidden;
        let mut ok = !hidden() && stands(0);
        if !ok && !hidden() && !self.locks(&d.name) {
            self.near = None;
            self.awake = None;
            return;
        }
        if !ok {
            let t = Instant::now();
            // the desktop has heard it too, and starts the lock program itself
            while l.locker.is_some() && !l.there() && t.elapsed().as_millis() < 300 {
                std::thread::sleep(Duration::from_millis(20))
            }
            while !ok && t.elapsed().as_secs() < 8 && !hidden() {
                l.close_in(1);
                ok = stands(700);
                eprintln!("lock seen: {ok}, {} ms", t.elapsed().as_millis());
                // a lock program that ends again at once
                let t = Instant::now();
                while ok && l.locker.is_some() && t.elapsed().as_millis() < 1200 {
                    std::thread::sleep(Duration::from_millis(50));
                    ok = l.there()
                }
                closed().shut = ok
            }
            eprintln!("nobody had locked: {} after {} ms", if ok { "locked" } else { "it does not lock" }, t.elapsed().as_millis())
        }
        if ok {
            unhide();
            std::thread::sleep(Duration::from_millis(60)); // the last step of it is drawn
            self.near = None;
            self.awake = None
        } else {
            hide(&mut closed());
            let _ = hold(self.uid, "keys-end", None, 1000);
            let _ = run(Command::new("systemctl").args(["kill", "--signal=KILL", &d.unit]));
            self.locked = true
        }
    }
    /// The whole change. Until the apps are moved every failure ends on the desktop before, untouched.
    fn swap_once(&mut self, name: &str) -> Res<String> {
        let t0 = Instant::now();
        let mut m: Vec<(&str, u128)> = vec![];
        let debug = Path::new("/run/luma-swap/debug").exists();
        macro_rules! mark {
            ($n:expr) => {{
                m.push(($n, t0.elapsed().as_millis()));
                if debug {
                    let _ = fs::write("/dev/kmsg", format!("MARK {name} {}", $n));
                }
            }};
        }
        if self.cur.as_ref().map(|o| o.name == name).unwrap_or(false) {
            return Err(format!("{name} is already there"));
        }
        if !here(name) {
            return Err(format!("no desktop {name}"));
        }
        self.afterwards(true);
        let was = self.cur.as_ref().map(|o| self.lock_of(o));
        let lock = move || was.as_ref().map(|l| l.maybe()).unwrap_or(false);
        if lock() {
            self.leave("the screen is locked");
            return Err("the screen is locked".into());
        }
        if self.cur.is_some() && sleeps() {
            self.leave(LOCKED);
            return Err(LOCKED.into());
        }
        // sleep and power-off wait for the end of the change
        let mut inh = Inhibit(
            Command::new("systemd-inhibit")
                .args(["--what=sleep:shutdown", "--mode=delay", "--who=Luma", "--why=Changing the desktop", "sleep", "20"])
                .stdin(Stdio::null())
                .spawn()
                .ok(),
        );
        let ahead = self.next.as_ref().filter(|n| n.d.name == name && n.why.is_none()).map(|n| (n.whole, n.t0.elapsed().as_millis()));
        if ahead.is_none() {
            self.leave("another one");
            self.settle_for(name);
            mark!("free");
            self.prepare(name, 0)?;
        }
        self.next.as_mut().unwrap().going = true;
        let mut said = [false; 3];
        loop {
            self.progress();
            let n = self.next.as_ref().unwrap();
            for (k, (b, w)) in [(n.told, "environment"), (n.ready, "ready"), (n.whole, "whole")].iter().enumerate() {
                if *b && !said[k] {
                    said[k] = true;
                    mark!(*w)
                }
            }
            if n.whole || n.why.is_some() || self.cur.is_some() && sleeps() {
                break;
            }
            let pause = if n.d.public.is_none() { 2 } else { 8 };
            if !self.waiting() {
                self.next.as_mut().unwrap().why = Some(GAVE_UP.into());
                break;
            }
            std::thread::sleep(Duration::from_millis(pause))
        }
        if self.next.as_ref().unwrap().why.is_none() && (lock() || self.cur.is_some() && sleeps()) {
            self.next.as_mut().unwrap().why = Some(LOCKED.into())
        }
        if let Some(w) = self.next.as_ref().unwrap().why.clone() {
            self.leave(&w);
            return Err(format!("{name}: {w}"));
        }
        let old = self.cur.take();
        let Next { mut d, lent, mut curtain, mut camera, mut eye, keyboards, .. } = self.next.take().unwrap();
        // the desktop before stays on the screen, whole and usable, up to here; from now on this program reads the keys for the app in use
        let from = Instant::now();
        let mut keys = None;
        let mut used = None;
        if let Some(o) = &old {
            // what it has to put in order while the apps are still there; nobody waits for it
            let p = desktops().join(&o.name).join("leave");
            if p.exists() {
                let mut c = self.as_user(&format!("exec {}", p.display()));
                std::thread::spawn(move || run(&mut c));
            }
            mark!("asked");
            used = self.in_use();
            if let Some(l) = self.places(o) {
                self.seen.insert(o.name.clone(), l);
                self.last = o.name.clone();
            }
            keys = keyboards;
            if let Some(k) = &keys {
                k.start()
            }
            mark!("places")
        }
        // the last picture goes over everything in the new desktop, and that one takes the screen at once: it wakes up while the apps move in under the picture
        // a gallery that grows its card into the next desktop covers the screen itself until that one is there: no last picture, no curtain
        let grows = old.is_some() && self.asker.as_ref().map(|a| a.grows).unwrap_or(false);
        if grows {
            for mut c in [curtain.take(), camera.take()].into_iter().flatten() {
                let _ = c.kill();
                let _ = c.wait();
            }
        } else if old.is_some() {
            let pic = self.grab(camera.as_mut());
            if let Some(p) = pic {
                mark!("picture");
                self.curtain(&d, curtain.as_mut(), p);
            }
            if let Some(mut c) = camera.take() {
                drop(c.stdin.take());
                std::thread::spawn(move || {
                    let _ = c.wait();
                });
            }
            mark!("covered");
            self.before = pictures();
            if !d.conf.contains_key("wakes") {
                vt_to(d.vt)
            }
        }
        let mut teller = self.asker.take();
        let asker = teller.as_ref().map(|a| {
            let who = a.app.as_ref().map(|n| format!("app:{n}")).unwrap_or(a.pid.to_string());
            if grows {
                format!(" staying={who}")
            } else {
                format!(" without={}", a.pid)
            }
        });
        let moved = hold(
            self.uid,
            &format!(
                "swap {}{}{}{}{} together",
                d.sock,
                if self.shares(&d) { " largest" } else { "" },
                asker.as_deref().unwrap_or(""),
                if keys.as_ref().is_some_and(Keys::runs) { " keys" } else { "" },
                if old.as_ref().map(|o| o.conf.contains_key("tiles")).unwrap_or(false) { " tiles" } else { "" }
            ),
            None,
            6000,
        );
        let moved = match moved {
            Ok(x) => x,
            Err(e) => {
                // back
                if let Some(mut c) = curtain {
                    let _ = c.kill();
                    let _ = c.wait();
                }
                if let Some(o) = &old {
                    if vt_now() != o.vt {
                        vt_to(o.vt)
                    }
                    if lent {
                        self.shell(&o.name, "Reclaim", &[]);
                    }
                    self.tell_parts(&[o]);
                    self.environment(o, None);
                    let _ = hold(
                        self.uid,
                        &format!(
                            "swap {}{}{}",
                            o.sock,
                            if grows { asker.as_deref().unwrap_or("") } else { "" },
                            if keys.as_ref().is_some_and(Keys::runs) { " keys" } else { "" }
                        ),
                        None,
                        6000,
                    );
                    if let Some(k) = keys {
                        let lock = self.lock_of(o);
                        std::thread::spawn(move || k.finish(&lock, || {}));
                    }
                } // the apps had begun to move
                self.end(d);
                self.cur = old;
                self.agent(true);
                return Err(format!("{name}: {e}"));
            }
        };
        if let Some(a) = teller.as_mut().filter(|_| !grows) {
            say(&mut a.s, "moving")
        } // its window is in no desktop any more: it can close unseen
        mark!("apps");
        d.session = self.scope(&d);
        // a lock that came in the last moment locks the new desktop before it is shown
        if lock() || self.locked || sleeps() {
            if let Some(k) = &keys {
                k.cut() // first: what is typed at a lock is for nobody else
            }
            let locks = self.lock_of(&d).close() && self.covered(&d, 5000);
            // shown again now, a shell would have our picture of the apps over its lock
            let late = old.is_some() && closed().hidden && d.conf.get("helper").is_some_and(|h| h == "shell");
            if !locks || late {
                // it does not lock: nobody may see it. Back, or, when there is nothing to go back to, out
                eprintln!("{name} does not lock");
                if let Some(mut c) = curtain {
                    let _ = c.kill();
                    let _ = c.wait();
                }
                if let Some(o) = &old {
                    if vt_now() != o.vt {
                        vt_to(o.vt)
                    }
                    if lent {
                        self.shell(&o.name, "Reclaim", &[]);
                    }
                    self.tell_parts(&[o]);
                    self.environment(o, None);
                    let _ = hold(
                        self.uid,
                        &format!(
                            "swap {}{}{}",
                            o.sock,
                            if grows { asker.as_deref().unwrap_or("") } else { "" },
                            if keys.as_ref().is_some_and(Keys::runs) { " keys" } else { "" }
                        ),
                        None,
                        6000,
                    );
                }
                drop(keys);
                self.end(d);
                self.cur = old;
                self.agent(true);
                return Err(format!("{name}: the screen could not be locked"));
            }
            self.locked = false;
            unhide();
            mark!("locked")
        }
        if old.is_some() {
            self.place(&d, old.as_ref(), used.as_ref());
            mark!("placed");
            if !grows && vt_now() != d.vt {
                self.before = pictures();
                vt_to(d.vt)
            } // one that took the screen late: the desktop before went on drawing until here
              // under the picture the windows draw themselves in their new sizes; one that takes too long is seen doing it
            let t = Instant::now();
            let most = (from + if grows { CALM } else { SETTLE }).max(t + Duration::from_millis(if grows { 800 } else { 120 }));
            let mut q = String::new();
            let mut calm: Option<Instant> = None;
            while Instant::now() < most {
                q = hold(self.uid, "behind", None, 500).unwrap_or_default();
                let v: Vec<u128> = q.split_whitespace().filter_map(|x| x.parse().ok()).collect();
                if v.len() != 2 || v[0] == 0 && v[1].min(t.elapsed().as_millis()) >= 45 {
                    // a window that Mutter has shown only now stands in the middle for a moment, before it is put into its place
                    let c = *calm.get_or_insert_with(Instant::now);
                    if self.in_place(&d) || c.elapsed().as_millis() > 800 {
                        break;
                    }
                }
                std::thread::sleep(Duration::from_millis(8))
            }
            if Instant::now() >= most {
                eprintln!("{name}: not in their sizes yet: {}", q.replace('\n', " "))
            }
            mark!("settled")
        }
        // the card gets the picture of the desktop as it is now and grows; what still moves in it meanwhile comes with the next picture
        if let Some(a) = teller.as_mut().filter(|_| grows) {
            let sock = format!("{}/{name}.eye", self.dir());
            let t = Instant::now();
            let mut n = 0;
            while t.elapsed() < GROW && !GROWN.lock().unwrap().contains(&a.id) {
                match eye.as_mut().and_then(|e| e.look(&sock)) {
                    Some((l, f)) => a.say_with(&format!("picture {l}"), f),
                    None if n == 0 => say(&mut a.s, "picture none"),
                    None => {}
                }
                if n == 0 {
                    mark!("growing")
                }
                n += 1;
                let next = Instant::now() + Duration::from_millis(90);
                while Instant::now() < next && !GROWN.lock().unwrap().contains(&a.id) {
                    std::thread::sleep(Duration::from_millis(2))
                }
            }
            mark!("grown")
        }
        drop(eye);
        let behind = old.is_none() && vt_now() != d.vt;
        self.screens.clear();
        if vt_now() != d.vt {
            if old.is_some() {
                self.before = pictures()
            }
            vt_to(d.vt);
            let t = Instant::now();
            while vt_now() != d.vt && t.elapsed().as_secs() < 3 {
                std::thread::sleep(Duration::from_millis(1))
            }
        }
        mark!("shown");
        if let Some(a) = teller.as_mut().filter(|_| grows) {
            say(&mut a.s, "shown")
        }
        // KWin looks at keyboard and mouse only once, and hidden it may not open them: they are announced to it again. So does every desktop that started
        // behind the lock in place of a fallen one: without this nobody could type the password
        if old.is_some() && d.conf.contains_key("devices") || behind {
            let _ = run(Command::new("udevadm").args(["trigger", "--action=add", "--subsystem-match=input", "--sysname-match=event*"]));
            mark!("devices")
        }
        if let Some(c) = &mut curtain {
            if let Some(i) = &mut c.stdin {
                let _ = i.write_all(b"go\n");
            }
        } else if !grows {
            self.shell(name, "Go", &[]);
        }
        let over = match d.conf.get("helper").map(|h| h.as_str()) {
            Some("kwin") => {
                Some(self.as_user("busctl --user --timeout=2 call org.kde.KWin /Scripting org.kde.kwin.Scripting unloadScript s LUMASTAY"))
            }
            Some("shell") => Some(self.as_user(&format!(
                "busctl --user --timeout=2 call org.simplyluma.Swap.{name} /org/simplyluma/Swap org.simplyluma.Swap Settled"
            ))),
            _ => None,
        };
        let uid = self.uid;
        // Hyprland and COSMIC run no script of ours: they are asked like a taskbar asks, when they have not done it by themselves
        let ask = used.filter(|_| !d.conf.contains_key("helper")).map(|(a, t)| (self.who.clone(), d.sock.clone(), a, t));
        if let Some(k) = keys {
            let lock = self.lock_of(&d);
            if let Some((who, sock, app, title)) = ask {
                // and again when it changes its mind, until it is the desktop's keyboard for good
                let on = k.on.clone();
                std::thread::spawn(move || {
                    let t0 = Instant::now();
                    let known = names(&hold(uid, "status", None, 500).unwrap_or_default());
                    // apps whose windows come only now, and when that was so last: a new window takes the keyboard, and nobody has asked it to
                    let mut late: BTreeMap<String, Instant> = Default::default();
                    while t0.elapsed().as_millis() < 6000 {
                        std::thread::sleep(Duration::from_millis(80));
                        late.extend(missing(uid).into_iter().map(|n| (n, Instant::now())));
                        late.retain(|_, t| t.elapsed().as_millis() < 1500);
                        if late.is_empty() && !on.load(SeqCst) {
                            break;
                        }
                        let f = hold(uid, "focus", None, 500).unwrap_or_default();
                        if f.is_empty() || f.contains("\nagreed\n") || f.contains("it belongs to None") {
                            continue;
                        }
                        // a program that has only now opened a window wants an answer, a password maybe: nobody takes the keyboard from it
                        let to = f.split("gave it to Some(\"").nth(1).unwrap_or("");
                        if !to.is_empty() && !known.iter().any(|n| to.starts_with(&format!("{n} "))) {
                            break;
                        }
                        // taken away because the person opened something: then the hold has just ended this, and it stays taken away
                        std::thread::sleep(Duration::from_millis(30));
                        if !on.load(SeqCst) && !late.keys().any(|n| to.starts_with(&format!("{n} "))) {
                            break;
                        }
                        if let Err(e) =
                            run(Command::new(format!("{LIB}/curtain")).args(["use", &sock, &app, &title]).uid(who.uid).gid(who.gid))
                        {
                            eprintln!("{e}")
                        }
                    }
                });
            }
            std::thread::spawn(move || {
                // a script that kept the window in use in front ends when the desktop agrees; the keys end when the hold has seen the desktop deliver one
                k.finish(&lock, move || {
                    if let Some(mut c) = over {
                        let _ = run(&mut c);
                    }
                })
            });
        }
        if let Some(mut c) = curtain {
            std::thread::spawn(move || {
                for _ in 0..400 {
                    if let Ok(Some(_)) = c.try_wait() {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(10))
                }
                let _ = c.kill();
                let _ = c.wait();
            });
        }
        inh.stop();
        self.cur = Some(d);
        if !self.instead {
            note_last(self.uid, name)
        }
        let first = old.is_none();
        self.rest_at = Some((Instant::now() + if first { Duration::ZERO } else { AFTER }, old));
        if first {
            self.afterwards(true)
        }
        let a = match ahead {
            None => "no".into(),
            Some((w, t)) => format!("{} {t} ms before", if w { "whole," } else { "starting," }),
        };
        Ok(format!(
            "{{\"to\": \"{name}\", \"ahead\": \"{a}\", {}, \"hold\": \"{}\"}}",
            m.iter().map(|(k, v)| format!("\"{k}\": {v}")).collect::<Vec<_>>().join(", "),
            moved.replace('"', "'")
        ))
    }
    /// What can wait until the picture has changed: the desktop before ends, the new one gets its services. Now: something else is about to start.
    fn afterwards(&mut self, now: bool) {
        if self.rest_at.as_ref().map(|r| !now && Instant::now() < r.0).unwrap_or(true) {
            return;
        }
        // the last picture belongs to the desktop before: it must not end while a screen still shows it
        if let Some((at, Some(_))) = &mut self.rest_at {
            if !now && at.elapsed().as_secs() < 8 && {
                let p = pictures();
                p.len() < self.before.len() || p.iter().any(|p| self.before.contains(p))
            } {
                return;
            }
        }
        let (at, old) = self.rest_at.take().unwrap();
        let _ = fs::remove_file(last_picture(self.uid)); // all that was on the screen: nobody shows it any more
        if Path::new("/run/luma-swap/debug").exists() {
            eprintln!(
                "the one before may go after {} ms, on the screen {:?}, before {:?}",
                at.elapsed().as_millis() + AFTER.as_millis(),
                pictures(),
                self.before
            );
        }
        let Some(d) = self.cur.take() else {
            if let Some(o) = old {
                self.end(o)
            }
            return;
        };
        let _ = hold(self.uid, "drop-old", None, 2000);
        if let Some(o) = old {
            self.tell_parts(&[&d]);
            self.environment(&d, None);
            if d.conf.get("helper").map(|h| h == "shell") == Some(true) && self.gave.as_ref() == Some(&d.unit) {
                self.shell(&d.name, "Reclaim", &[]);
            }
            self.end(o);
            self.portals()
        } else {
            self.environment(&d, None);
            if self.count > 1 {
                self.portals()
            } // the one before fell
        } // names it gave back while it waited: it gets them as soon as the one before is gone
        let step = |n: &str| desktops().join(&d.name).join(n);
        if step("shown").exists() {
            let mut c = self.as_user(&format!("LUMA_DESK={} exec {}", d.name, step("shown").display()));
            if let Ok(mut k) = c.stdin(Stdio::null()).spawn() {
                std::thread::spawn(move || k.wait());
            }
        }
        // "after": two of one kind have the same services, so the end of the one before must not take those of the new one with it. "ask": the program that
        // asks for the administrator's password, there is room for one: when all the ones before are gone
        for (file, all) in [("after", false), ("ask", true)] {
            if !step(file).exists() {
                continue;
            }
            let before: Vec<&str> = self.ending.iter().map(|e| e.name.as_str()).collect();
            let how = format!(
                "LUMA_BEFORE='{}' exec {} >>/run/user/{}/luma-hold/after.log 2>&1",
                before.join(" "),
                step(file).display(),
                self.uid
            );
            let mut c = self.as_user(&how);
            let g = d.conf.get("group").cloned();
            let l: Vec<_> = self.ending.iter().filter(|e| all || g.is_some() && e.group == g).map(|e| e.done.clone()).collect();
            std::thread::spawn(move || {
                let t = Instant::now();
                while t.elapsed().as_secs() < 20 && l.iter().any(|d| !d.load(SeqCst)) {
                    std::thread::sleep(Duration::from_millis(20))
                }
                if let Err(e) = run(&mut c) {
                    eprintln!("{file}: {e}")
                }
            });
        }
        if !self.x11 {
            self.x11 = true;
            if let Err(e) = run(&mut self.as_user("systemctl --user start luma-x11.socket")) {
                eprintln!("x11: {e}")
            }
        }
        if !self.login.is_empty() && !self.lock_of(&d).on() && is_locked(&self.login) == Some(true)
            || d.conf.contains_key("locker") && !self.lock_of(&d).there()
        {
            let _ = system(
                ("org.freedesktop.login1", &session_path(&self.login), "org.freedesktop.login1.Session", "SetLockedHint"),
                &[V::B(false)],
            );
        }
        self.cur = Some(d);
        if self.next.is_none() {
            self.agent(true)
        }
        remember(self);
    }
    /// Does this desktop lay the windows out side by side? Always, or as the person has set it: a file in their home that says "true".
    fn shares(&self, d: &Desk) -> bool {
        match d.conf.get("shares").map(|s| s.as_str()) {
            None => false,
            Some("always") => true,
            Some(f) => {
                let _me = self.theirs();
                fs::read_to_string(format!("{}/{f}", self.home)).map(|s| s.trim() == "true").unwrap_or(false)
            }
        }
    }
    fn settle_for(&mut self, name: &str) {
        let g = group(name);
        let n = name.to_string();
        self.settle(|e| e.name == n || g.is_some() && e.group == g)
    }
    /// Whether the sign-in still waits for its first desktop, and long enough to hear of it.
    fn waiting(&self) -> bool {
        self.asked.is_none_or(|(t, p)| !gone(&self.leader) && t.elapsed() + signin::LAST < p)
    }
    /// No desktop is there: the apps wait in the hold, so giving up would close them. First the one that was there, then any other.
    fn back(&mut self, name: &str) -> Res<String> {
        self.instead = true;
        let r = self.back_to_one(name);
        self.instead = false;
        r
    }
    fn back_to_one(&mut self, name: &str) -> Res<String> {
        let mut e = String::new();
        for (k, n) in [name, name, "prairie", "prairie", "gnome", "kde", "prairie"].iter().enumerate() {
            if k > 0 {
                std::thread::sleep(Duration::from_millis(500))
            }
            match self.swap(n) {
                Ok(x) => return Ok(x),
                Err(x) => {
                    eprintln!("back to {n}: {x}");
                    e = x
                }
            }
        }
        Err(e)
    }
    /// The program that copies what the screens show; a real graphics card takes a while to get ready, so it is started with the desktop.
    fn camera() -> Option<Child> {
        Command::new(format!("{LIB}/curtain"))
            .arg("grab")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| eprintln!("camera: {e}"))
            .ok()
    }
    /// What the screens show right now: a file and where in it each screen is.
    fn grab(&self, c: Option<&mut Child>) -> Option<(String, String)> {
        let pic = last_picture(self.uid); // written by root, so not where the person could have put a link
        let _ = fs::remove_file(&pic);
        let c = c?;
        c.stdin.as_mut()?.write_all(format!("{pic}\n").as_bytes()).ok()?;
        let l = line_of(c, 1200)?;
        if l == "none" {
            return None;
        }
        fs::set_permissions(&pic, fs::Permissions::from_mode(0o600)).ok()?;
        std::os::unix::fs::chown(&pic, Some(self.uid), Some(self.gid)).ok()?;
        Some((pic, l))
    }
    /// The program that shows the last picture: it takes its place in the new desktop early and waits for the picture. Ends by itself when nobody holds the other end.
    fn hang(&self, d: &Desk) -> Option<Child> {
        if d.conf.get("helper").map(|h| h == "shell").unwrap_or(false) {
            return None;
        }
        Command::new(format!("{LIB}/curtain"))
            .arg(&d.sock)
            .uid(self.uid)
            .gid(self.gid)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| eprintln!("curtain: {e}"))
            .ok()
    }
    /// The last picture of the desktop before, over everything in the new one, in place before anybody sees the new one.
    fn curtain(&self, d: &Desk, c: Option<&mut Child>, (pic, list): (String, String)) {
        let Some(c) = c else {
            self.shell(&d.name, "Cover", &[V::S(pic), V::S(list)]);
            return;
        };
        if let Some(i) = &mut c.stdin {
            let _ = i.write_all(format!("pic {pic} {list}\n").as_bytes());
        }
        let Some(o) = &c.stdout else { return };
        let mut p = libc::pollfd { fd: o.as_raw_fd(), events: libc::POLLIN, revents: 0 };
        unsafe { libc::poll(&mut p, 1, 700) };
        if p.revents == 0 {
            eprintln!("the curtain is late")
        }
    }
    fn bus(&self, q: (&str, &str, &str, &str), a: &[V]) -> Res<Vec<V>> {
        static B: std::sync::Mutex<Option<(String, Bus)>> = std::sync::Mutex::new(None);
        ask(&B, &format!("{}/bus", self.rt), self.uid, q, a)
    }
    /// Ask the part of ours inside a GNOME Shell.
    fn shell(&self, desk: &str, what: &str, args: &[V]) -> Option<String> {
        match self.bus((&format!("org.simplyluma.Swap.{desk}"), "/org/simplyluma/Swap", "org.simplyluma.Swap", what), args) {
            Ok(v) => Some(v.first().map(|v| v.text().to_string()).unwrap_or_default()),
            Err(e) => {
                eprintln!("{desk} {what}: {e}");
                None
            }
        }
    }
    /// Where the windows are, one line each: app, title, x, y, width, height, maximized, minimized, full screen, workspace, order, in use.
    fn places(&self, d: &Desk) -> Option<Vec<Win>> {
        let s = match d.conf.get("helper").map(|s| s.as_str()) {
            Some("shell") => self.shell(&d.name, "Places", &[])?,
            Some("kwin") => self.kwin(d, "for (const [z, w] of workspace.stackingOrder.entries()) if (w.normalWindow && !w.skipTaskbar) { const r = w.frameGeometry; out([w.desktopFileName, w.caption.replace(/ <\\d+>$/, ''), r.x, r.y, r.width, r.height, w.maximizeMode, +w.minimized, +w.fullScreen, w.onAllDesktops ? -1 : workspace.desktops.indexOf(w.desktops[0]), z, +(w === workspace.activeWindow)].map(String).join('\\t')); }")?,
            _ => return None };
        Some(
            s.lines()
                .filter_map(|l| {
                    let v: Vec<String> = l.split('\t').map(String::from).collect();
                    (v.len() == 12).then_some(v)
                })
                .collect(),
        )
    }
    /// The window with the keyboard, as the hold knows it: no desktop has to be asked, and it is right in those that tell nothing.
    fn in_use(&self) -> Option<(String, String)> {
        hold(self.uid, &format!("focus {}", self.asker.as_ref().map(|a| a.pid).unwrap_or(0)), None, 1000)
            .ok()?
            .lines()
            .next()?
            .split_once('\t')
            .map(|(a, b)| (a.into(), b.into()))
    }
    /// A window returns to its own place in this desktop; one that was never here comes where it was in the desktop before, with the size it has.
    /// Whether the windows stand where `place` wanted them, as far as this desktop can say.
    fn in_place(&self, d: &Desk) -> bool {
        if d.conf.get("helper").map(|h| h.as_str()) != Some("shell") {
            return true;
        }
        let there = self.shell(&d.name, "Places", &[]).unwrap_or_default();
        let there: Vec<Vec<&str>> = there.lines().map(|l| l.split('\t').collect()).collect();
        let n = |r: &[&str], k: usize| r.get(k).and_then(|x| x.parse::<i32>().ok()).unwrap_or(0);
        self.wanted.iter().map(|l| l.split('\t').collect::<Vec<_>>()).filter(|r| r.len() == 12 && !r[2].is_empty() && r[6..9] == ["0"; 3]).all(|r| {
            let same = there.iter().filter(|w| w.len() == 12 && w[0] == r[0]).collect::<Vec<_>>();
            same.iter().any(|w| (n(w, 2) - n(&r, 2)).abs() < 3 && (n(w, 3) - n(&r, 3)).abs() < 3)
        })
    }
    fn place(&mut self, d: &Desk, old: Option<&Desk>, used: Option<&(String, String)>) {
        // Hyprland and COSMIC tell no places: then the last ones known count, with their sizes, for a tile says nothing about a window
        let own = old.and_then(|o| self.seen.get(&o.name));
        let none = vec![];
        let now = own.or(self.seen.get(&self.last)).unwrap_or(&none);
        let mut mine = self.seen.get(&d.name).cloned().unwrap_or_default();
        let mut l = vec![];
        for w in now {
            let k = mine.iter().position(|m| m[..2] == w[..2]).or_else(|| mine.iter().position(|m| m[0] == w[0]));
            let mut p = match k {
                Some(k) => mine.swap_remove(k),
                None => {
                    let mut p = w.clone();
                    if own.is_some() {
                        p[4] = "0".into();
                        p[5] = "0".into();
                    }
                    p
                }
            };
            p[1] = w[1].clone();
            p[10] = w[10].clone();
            p[11] = w[11].clone();
            l.push(p.join("\t"))
        } // order and the window in use come along
        if let Some((a, t)) = used {
            // what the hold says counts; a window nobody has a place for only gets the keyboard
            let k = l.iter().position(|r| r.starts_with(&format!("{a}\t{t}\t")));
            for (i, r) in l.iter_mut().enumerate() {
                r.truncate(r.rfind('\t').unwrap_or(0) + 1);
                r.push(if Some(i) == k { '1' } else { '0' })
            }
            if k.is_none() {
                l.push(format!("{a}\t{t}\t\t\t\t\t0\t0\t0\t-2\t9999\t1"))
            }
        }
        self.wanted = l.clone();
        if l.is_empty() {
            return;
        }
        // a window of a program that is there already and only comes late is not one that asks something. The rows don't tell: they lack windows, and have old
        // ones. Without this row no window counts as one that asks, and none without a name does
        l.extend(hold(self.uid, "status", None, 1000).ok().and_then(|s| there(&s)));
        if Path::new("/run/luma-swap/debug").exists() {
            eprintln!("places for {}:\n{}", d.name, l.join("\n"));
        }
        match d.conf.get("helper").map(|s| s.as_str()) {
            Some("shell") => {
                self.shell(&d.name, "Place", &[V::S(l.join("\n"))]);
            }
            Some("kwin") => {
                let rows = l.iter().map(|x| format!("{:?}", x)).collect::<Vec<_>>().join(",");
                self.kwin(d, &format!("const rows = [{rows}].map(x => x.split('\\t')); {}", include_str!("../place.js")));
            }
            _ => {}
        }
    }
    /// Run a script in KWin; what it says comes back through the desktop's own log.
    fn kwin(&self, d: &Desk, js: &str) -> Option<String> {
        let f = format!("{}/ask.js", self.dir());
        let stay = js.contains("windowActivated.connect");
        let mark = if stay {
            "LUMASTAY".into()
        } else {
            format!("LUMA{}", std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos())
        };
        {
            let _me = self.theirs();
            fs::write(&f, format!("const out = s => print('{mark} ' + s); {js}\nout('END');")).ok()?;
        }
        const S: &str = "org.kde.kwin.Scripting";
        let q = |p: &str, i: &str, m: &str, a: &[V]| self.bus(("org.kde.KWin", p, i, m), a);
        let n = match q("/Scripting", S, "loadScript", &[V::S(f), V::S(mark.clone())]) {
            Ok(v) => match v.first() {
                Some(V::I(n)) => *n,
                _ => return None,
            },
            Err(e) => {
                eprintln!("kwin: {e}");
                return None;
            }
        };
        if let Err(e) = q(&format!("/Scripting/Script{n}"), "org.kde.kwin.Script", "run", &[]) {
            eprintln!("kwin: {e}");
            return None;
        }
        if !stay {
            let _ = q("/Scripting", S, "unloadScript", &[V::S(mark.clone())]);
        }
        for _ in 0..300 {
            let s = fs::read_to_string(format!("/run/luma-swap/{}.log", d.unit)).unwrap_or_default();
            let l: Vec<&str> = s.lines().filter_map(|l| l.split_once(&format!("{mark} ")).map(|x| x.1)).collect();
            if l.last() == Some(&"END") {
                return Some(l[..l.len() - 1].join("\n"));
            }
            std::thread::sleep(Duration::from_millis(1))
        }
        eprintln!("kwin says nothing");
        None
    }
}
type Win = Vec<String>;

/// A key from the kernel's record: time in milliseconds, key, down or up. Also a button of the mouse or a finger on the screen, but only that it was pressed.
fn key(e: &[u8]) -> Option<(u32, u16, i32)> {
    let q = |i: usize| i64::from_ne_bytes(e[i..i + 8].try_into().unwrap());
    let (t, k, x) =
        (u16::from_ne_bytes([e[16], e[17]]), u16::from_ne_bytes([e[18], e[19]]), i32::from_ne_bytes(e[20..24].try_into().unwrap()));
    (t == 1 && (k < 256 && (0..=2).contains(&x) || matches!(k, 272..=274 | 330) && x == 1)).then_some((
        (q(0) * 1000 + q(8) / 1000) as u32,
        k,
        x,
    ))
}
/// Reads the keyboards from the moment a desktop is started ahead, so that nothing waits in the kernel until it is too much, and remembers the last ten
/// seconds, never longer than until the change or its end. With the change every key goes to the hold with the kernel's own time, first those ten
/// seconds: the hold knows which of them the desktop before has delivered. A press of the mouse goes there, too: after one the next desktop may have
/// opened something of its own, and what is typed there is for no app. The hold says when it has seen the next desktop deliver one, by closing the line;
/// see src/keys.rs.
struct Keys {
    on: std::sync::Arc<std::sync::atomic::AtomicBool>,
    go: std::sync::Arc<std::sync::Mutex<Option<UnixStream>>>,
    uid: u32,
}
impl Keys {
    fn open(uid: u32) -> Keys {
        let k = Keys { on: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(true)), go: Default::default(), uid };
        let (on, go) = (k.on.clone(), k.go.clone());
        let v = Keys::boards();
        std::thread::spawn(move || {
            unsafe {
                // whoever reads must not be the one that is late
                let p = 1i32;
                libc::syscall(libc::SYS_sched_setscheduler, 0, libc::SCHED_RR | 0x4000_0000, &p);
                // not for its children
            }
            Keys::read(uid, v, &on, &go)
        });
        k
    }
    fn boards() -> Vec<fs::File> {
        let mut v = vec![];
        for e in fs::read_dir("/dev/input").into_iter().flatten().flatten() {
            if !e.file_name().to_string_lossy().starts_with("event") {
                continue;
            }
            let Ok(f) = fs::OpenOptions::new().read(true).custom_flags(libc::O_NONBLOCK).open(e.path()) else { continue };
            let mut b = [0u8; 96];
            let mono: i32 = libc::CLOCK_MONOTONIC;
            unsafe {
                libc::ioctl(f.as_raw_fd(), 0x8060_4521u32 as _, b.as_mut_ptr());
                let has = |k: usize| b[k / 8] >> (k % 8) & 1 == 1;
                if !(has(30) && has(57) || has(272) || has(330)) {
                    continue;
                }
                libc::ioctl(f.as_raw_fd(), 0x4004_45a0, &mono);
            }
            v.push(f)
        }
        v
    }
    fn read(uid: u32, mut v: Vec<fs::File>, on: &std::sync::atomic::AtomicBool, go: &std::sync::Mutex<Option<UnixStream>>) {
        let mut last: std::collections::VecDeque<(Instant, u32, u16, i32)> = Default::default();
        let mut line: Option<UnixStream> = None;
        while on.load(SeqCst) {
            let mut new = false;
            if line.is_none() {
                line = go.lock().unwrap_or_else(|e| e.into_inner()).take();
                new = line.is_some()
            }
            let mut p: Vec<libc::pollfd> = v.iter().map(|f| libc::pollfd { fd: f.as_raw_fd(), events: libc::POLLIN, revents: 0 }).collect();
            if let Some(l) = &line {
                p.push(libc::pollfd { fd: l.as_raw_fd(), events: libc::POLLRDHUP, revents: 0 })
            }
            unsafe {
                libc::poll(
                    p.as_mut_ptr(),
                    p.len() as _,
                    if new {
                        0
                    } else if line.is_none() {
                        15
                    } else {
                        50
                    },
                )
            };
            if line.is_some() && p.last().map(|p| p.revents != 0).unwrap_or(false) {
                break; // the hold needs no more
            }
            // one that is pulled out would be ready for ever
            let mut k = 0;
            v.retain(|_| {
                k += 1;
                p[k - 1].revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) == 0
            });
            let from = last.len();
            for f in &mut v {
                let mut b = [0u8; 24 * 64];
                while let Ok(n) = f.read(&mut b) {
                    if n == 0 {
                        break;
                    }
                    // a click before the change means nothing to the next desktop
                    let l = b[..n].chunks_exact(24).filter_map(key).filter(|k| line.is_some() && !new || k.1 < 256);
                    last.extend(l.map(|(t, k, x)| (Instant::now(), t, k, x)))
                }
            }
            // two keyboards: in the order they were pressed (the clock begins anew after 49 days)
            last.make_contiguous()[from..].sort_by(|a, b| (a.1.wrapping_sub(b.1) as i32).cmp(&0));
            let Some(l) = &mut line else {
                last.retain(|k| k.0.elapsed().as_secs() < 10);
                continue;
            };
            let mut all = String::new();
            let mut over = false;
            for (n, (_, t, k, x)) in last.drain(..).enumerate() {
                if for_the_desktop(k) && x == 1 && (!new || n >= from) {
                    over = true;
                    break;
                }
                all += &format!("key {t} {k} {x}\n")
            }
            if l.write_all(all.as_bytes()).is_err() {
                break;
            }
            if over {
                let _ = hold(uid, "keys-end", None, 1000);
                break;
            }
        }
        on.store(false, SeqCst)
    }
    /// Whether anybody still reads the keyboards: the hold waits for keys only then.
    fn runs(&self) -> bool {
        self.on.load(SeqCst)
    }
    /// No app keeps a letter down from here on, every app's process has said so; then the desktop may lose the screen, and the keys go to the hold.
    fn start(&self) {
        if let Err(e) = hold(self.uid, "keys-begin", None, 6000) {
            eprintln!("{e}")
        }
        match UnixStream::connect(format!("/run/luma-swap/hold-{}.ctl", self.uid)) {
            Ok(s) => *self.go.lock().unwrap_or_else(|e| e.into_inner()) = Some(s),
            Err(_) => self.on.store(false, SeqCst),
        }
    }
    /// Until the hold has seen the desktop deliver a key; at once when the screen is locked; and not longer than it takes a desktop to give the
    /// keyboard to the window in use, or, when nothing is typed, eight seconds. `calm`: when the desktop has given it.
    fn finish(self, lock: &Lock, calm: impl FnOnce()) {
        let agreed =
            || hold(self.uid, "focus", None, 500).map(|s| s.contains("\nagreed\n") || s.contains("it belongs to None")).unwrap_or(true);
        let (t, mut calm, mut why) = (Instant::now(), Some(calm), String::new());
        let ms = || t.elapsed().as_millis();
        let read = self.on.load(SeqCst);
        while ms() < 8000 {
            if self.on.load(SeqCst) && lock.maybe() {
                self.cut()
            }
            // the person has opened something, or the desktop has: nobody pulls the keyboard away from that
            if read && !self.on.load(SeqCst) {
                calm.take().map(|c| c());
                return;
            }
            if calm.is_some() && ms() >= 1200 {
                // on a busy computer an app's window may come seconds later, and a new window takes the keyboard: so not before all are there
                let a = agreed() && missing(self.uid).is_empty();
                if a || ms() >= 6000 {
                    calm.take().unwrap()();
                    if ms() > 1300 {
                        eprintln!("the keyboard settled {} ms late: {why}", ms() - 1200)
                    }
                    if !a && !agreed() {
                        break;
                    }
                } else if why.is_empty() {
                    why = hold(self.uid, "focus", None, 500).unwrap_or_default().lines().nth(2).unwrap_or("").to_string()
                }
            }
            if calm.is_none() && !self.on.load(SeqCst) {
                return;
            }
            std::thread::sleep(Duration::from_millis(30))
        }
        self.cut()
    }
    /// At once: from now on the desktop has the keyboard, wherever it gives it.
    fn cut(&self) {
        if self.on.swap(false, SeqCst) {
            let _ = hold(self.uid, "keys-end", None, 1000);
        }
    }
}
/// The programs that have windows which are not there yet in this desktop.
fn missing(uid: u32) -> Vec<String> {
    let s = hold(uid, "status", None, 500).unwrap_or_default();
    names(&s.lines().filter(|l| !l.starts_with("win ") && !l.ends_with(" waiting=0")).collect::<Vec<_>>().join("\n"))
}
/// A row of its own for place.js and the shell's part, no window: the apps with windows in the hold. None when one doesn't answer: then nobody can say who is new.
fn there(status: &str) -> Option<String> {
    if status.lines().any(|l| l.ends_with(" does-not-answer")) {
        return None;
    }
    let mut v: Vec<&str> = status.lines().filter_map(|x| x.strip_prefix("win ")?.split(' ').nth(1)).collect();
    v.sort();
    v.dedup();
    Some(format!("luma:there\t{}\t\t\t\t\t0\t0\t0\t-2\t-1\t0", v.join("|")))
}
/// The programs in the hold's list: "ID pid=PID NAME objects=.."
fn names(status: &str) -> Vec<String> {
    let name = |l: &str| Some(l.split_once(" pid=")?.1.split_once(' ')?.1.split(" objects=").next()?.trim().to_string());
    status.lines().filter_map(name).collect()
}
/// Super (which locks the screen, opens the overview, starts apps) is never for the app: from it on the desktop has the keyboard, and a password typed next goes nowhere else.
fn for_the_desktop(k: u16) -> bool {
    matches!(k, 125 | 126)
}
impl Drop for Keys {
    fn drop(&mut self) {
        self.on.store(false, SeqCst)
    }
}

fn gpu() -> Res<OwnedFd> {
    fs::read_dir("/dev/dri")
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.file_name().to_string_lossy().starts_with("renderD"))
        .find_map(|e| fs::OpenOptions::new().read(true).write(true).open(e.path()).ok())
        .map(OwnedFd::from)
        .ok_or("none".into())
}
fn person(uid: u32, leader: UnixStream, tx: &Sender<Msg>) -> Res<Seat> {
    let pw = run(Command::new("getent").args(["passwd", &uid.to_string()]))?;
    let f: Vec<&str> = pw.trim().split(':').collect();
    let rt = format!("/run/user/{uid}");
    if fs::metadata(&rt).map(|m| m.uid()).unwrap_or(0) != uid {
        return Err("no runtime directory".into());
    }
    let login = session_of(peer(&leader).0);
    Ok(seat(login, Who { uid, gid: f[3].parse().map_err(|_| "no group")?, user: f[0].into(), home: f[5].into(), rt, waits: None }, leader, tx))
}
fn seat(login: String, who: Who, leader: UnixStream, tx: &Sender<Msg>) -> Seat {
    Seat {
        login,
        who,
        base: vec![],
        slots: [8, 9, 10, 11, 12, 13, 14, 15],
        cur: None,
        next: None,
        want: None,
        ending: vec![],
        rest_at: None,
        before: vec![],
        tx: tx.clone(),
        leader,
        leader_id: 0,
        asked: None,
        went: signin::Went::new(Instant::now()),
        blame: None,
        minute: false,
        instead: false,
        names: vec![],
        ours: vec![],
        x11: false,
        locked: false,
        fresh: true,
        awake: None,
        near: None,
        screens: vec![],
        count: 0,
        seen: BTreeMap::new(),
        wanted: vec![],
        last: String::new(),
        gave: None,
        asker: None,
    }
}
const GAVE_UP: &str = "the sign-in didn't wait";
fn open_seat(uid: u32, leader: UnixStream, patience: Duration, tx: &Sender<Msg>) -> Res<Seat> {
    let mut s = person(uid, leader, tx)?;
    s.asked = Some((Instant::now(), patience));
    s.who.waits = s.leader.try_clone().ok().map(Arc::new);
    // nothing of the person's is touched before the hold has answered: a broken one costs this sign-in no more than that
    if let Err(e) = keeper(uid) {
        let _ = run(Command::new("systemctl").args(["kill", "--signal=KILL", &format!("luma-hold@{uid}.service")]));
        let _ = run(Command::new("systemctl").args(["stop", "--no-block", &format!("luma-hold@{uid}.socket"), &format!("luma-hold@{uid}.service")]));
        return Err(e);
    }
    if !s.waiting() {
        return Err(GAVE_UP.into());
    }
    // what was begun is taken back before anybody hears of the fault: the usual session comes next, and must find everything as it is without us
    match begin(&mut s, tx) {
        Ok(()) => Ok(s),
        Err(e) => {
            close_seat(s);
            Err(e)
        }
    }
}
fn ended(s: &UnixStream, how: i16) -> bool {
    let mut p = libc::pollfd { fd: s.as_raw_fd(), events: how, revents: 0 };
    unsafe { libc::poll(&mut p, 1, 0) > 0 && p.revents & how != 0 }
}
/// Whoever is at the other end wants nothing more: a sign-in then still waits a moment for what was begun to be taken back.
fn gone(s: &UnixStream) -> bool {
    ended(s, libc::POLLRDHUP | libc::POLLHUP | libc::POLLERR)
}
/// It doesn't do that any more either.
fn closed_by_the_other(s: &UnixStream) -> bool {
    ended(s, libc::POLLHUP | libc::POLLERR)
}
/// A new hold for this person, that answers.
fn keeper(uid: u32) -> Res<()> {
    let _ = run(Command::new("systemctl").args(["stop", &format!("luma-hold@{uid}.socket"), &format!("luma-hold@{uid}.service")]));
    // this program may have been ended by force in the middle of a start: that desktop goes on by itself, with the names the next one needs
    let _ = run(Command::new("systemctl").args(["stop", &format!("luma-desktop-{uid}-*")]));
    // tries that went wrong before don't count against this sign-in
    let _ = run(Command::new("systemctl").args(["reset-failed", &format!("luma-hold@{uid}.socket"), &format!("luma-hold@{uid}.service")]));
    run(Command::new("systemctl").args(["start", &format!("luma-hold@{uid}.socket")]))?;
    hold(uid, "format", None, 700).map(|_| ())
}
fn begin(s: &mut Seat, tx: &Sender<Msg>) -> Res<()> {
    let uid = s.uid;
    s.own_dir()?;
    let _ = fs::remove_file(SEAT);
    match gpu() {
        Ok(f) => {
            if let Err(e) = hold(uid, "gpu", Some(f), 1000) {
                eprintln!("gpu: {e}")
            }
        }
        Err(e) => eprintln!("gpu: {e}"),
    }
    own_units(&s.who, true);
    s.no_x11();
    s.base = run(&mut s.as_user("systemctl --user show-environment"))?.lines().filter_map(plain_line).collect();
    watch(uid, tx);
    s.offer("wayland-0", "")?;
    // the graphical session itself comes with the first desktop, see session()
    run(&mut s.as_user("systemctl --user start luma-channel.service")).map(|_| ())
}
fn env_file(unit: &str) -> String {
    format!("/run/luma-swap/{unit}.env")
}
fn name_of_one(k: &str) -> bool {
    !k.is_empty() && !k.as_bytes()[0].is_ascii_digit() && k.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}
/// NAME=VALUE as an EnvironmentFile= has it; the last one of a name counts.
fn env_line(l: &str) -> Option<String> {
    let (k, v) = l.split_once('=')?;
    if !name_of_one(k) || v.contains(|c: char| c.is_control() && c != '\t') {
        return None;
    }
    let mut o = format!("{k}=\"");
    for c in v.chars() {
        if matches!(c, '\\' | '"' | '$' | '`') {
            o.push('\\')
        }
        o.push(c)
    }
    Some(o + "\"\n")
}
/// One line of the service manager's surroundings, without the marks it puts around values that a shell would take apart.
fn plain_line(l: &str) -> Option<String> {
    let Some((k, v)) = l.split_once("=$'") else { return Some(l.into()) };
    let (mut o, mut c) = (format!("{k}="), v.strip_suffix('\'')?.chars());
    while let Some(x) = c.next() {
        o.push(match x {
            '\\' => match c.next()? {
                't' => '\t',
                e @ ('\\' | '\'' | '"' | '$' | '`') => e,
                _ => return None, // more than one line, or a sign nobody types
            },
            x => x,
        })
    }
    Some(o)
}
const SEAT: &str = "/run/luma-swap/seat";
fn last_picture(uid: u32) -> String {
    format!("/run/luma-swap/last-{uid}.raw")
}
/// Whose sign-in an earlier run of this program looked after, while its hold still runs.
fn seat_of() -> Option<u32> {
    let u = fs::read_to_string(SEAT).ok()?.lines().find_map(|l| l.strip_prefix("uid\t")?.parse().ok())?;
    run(Command::new("systemctl").args(["is-active", &format!("luma-hold@{u}.service")])).ok().map(|_| u)
}
/// A sign-in counts when the login screen of this computer started it: not one over the network, not a program somewhere in a session.
fn at_the_screen(s: &UnixStream) -> bool {
    let id = session_of(peer(s).0);
    let o = run(Command::new("loginctl").args(["show-session", &id, "-p", "Service", "-p", "Seat", "-p", "User"])).unwrap_or_default();
    from_login_screen(&o, peer(s).1)
}
fn from_login_screen(shown: &str, uid: u32) -> bool {
    let has = |l: String| shown.lines().any(|x| x == l);
    shown.lines().any(|l| l.starts_with("Service=gdm")) && has("Seat=seat0".into()) && has(format!("User={uid}"))
}
/// What this program has to know to go on when it is started anew (an update, a fault): the desktop, the hold and the apps don't depend on it.
fn remember(s: &Seat) {
    let Some(d) = &s.cur else { return };
    let mut l = vec![
        format!("uid\t{}", s.uid),
        format!("desk\t{}\t{}\t{}\t{}\t{}\t{}", d.name, d.vt, d.unit, d.session, d.sock, d.public.as_deref().unwrap_or("")),
        format!("count\t{}", s.count),
        format!("last\t{}", s.last),
        format!("x11\t{}", s.x11 as u8),
    ];
    l.extend(s.base.iter().map(|b| format!("env\t{b}")));
    l.extend(s.names.iter().map(|n| format!("name\t{}\t{}", n.0, n.1)));
    l.extend(s.seen.iter().flat_map(|(d, w)| w.iter().map(move |w| format!("win\t{d}\t{}", w.join("\t")))));
    let t = format!("{SEAT}.new");
    let _ = fs::remove_file(&t);
    let r = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&t)
        .and_then(|mut f| f.write_all((l.join("\n") + "\n").as_bytes()))
        .and_then(|_| fs::rename(&t, SEAT));
    if let Err(e) = r {
        eprintln!("not written down: {e}")
    }
}
const MARKS: &str = "/var/lib/luma-hold";
fn failed(uid: u32, name: &str) -> signin::Failed {
    let v = signin::version(&fs::read_to_string("/etc/os-release").unwrap_or_default());
    signin::Failed::of(Path::new(MARKS), uid, name, &v)
}
/// Why Prairie came instead of the desktop used last: Mods' note says it. `twice`: from the next sign-in on Prairie comes at once.
fn tell(uid: u32, name: &str, twice: bool) {
    let title = match name {
        "kde" => "KDE Plasma",
        "gnome" => "GNOME",
        "hyprland" => "Hyprland",
        "cosmic" => "COSMIC",
        n => n,
    };
    let id = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|t| t.as_nanos()).unwrap_or(0);
    let d = "/var/lib/luma/mod-notices";
    let p = format!("{d}/{uid}.json");
    let _ = fs::create_dir_all(d);
    let text = match name {
        "prairie" => "This time your apps can't stay open when you change desktops: that part didn't start. Everything else works as usual.".into(),
        _ if twice => format!("{title} didn't start twice, so you now sign in to Prairie. You can try it again in Mods."),
        _ => format!("{title} didn't start, so you're in Prairie. Nothing was removed."),
    };
    let l = format!("{{\"id\": \"{id:x}\", \"mod\": \"{name}\", \"text\": \"{text}\"}}\n");
    if let Err(e) = fs::write(&p, l).and_then(|_| fs::set_permissions(&p, fs::Permissions::from_mode(0o644))) {
        eprintln!("{p}: {e}")
    }
}
/// Every desktop of this person but one.
fn end_desktops(uid: u32, but: &str) {
    for u in run(Command::new("systemctl").args(["list-units", "--plain", "--no-legend", &format!("luma-desktop-{uid}-*")]))
        .unwrap_or_default()
        .lines()
        .filter_map(|l| l.split_whitespace().next())
    {
        if u.trim_end_matches(".service") != but {
            let _ = run(Command::new("systemctl").args(["stop", u]));
        }
    }
}
/// Go on with a sign-in that an earlier run of this program looked after.
fn again(uid: u32, leader: UnixStream, tx: &Sender<Msg>) -> Res<Seat> {
    let t = fs::read_to_string(SEAT).map_err(|_| "nothing to go on with")?;
    let mut s = person(uid, leader, tx)?;
    let mut d = None;
    for l in t.lines() {
        let v: Vec<&str> = l.split('\t').collect();
        match v[..] {
            ["uid", u] => {
                if u != uid.to_string() {
                    return Err("someone else".into());
                }
            }
            ["desk", name, vt, unit, session, sock, public] => {
                d = Some(Desk {
                    name: name.into(),
                    vt: vt.parse().unwrap_or(0),
                    unit: unit.into(),
                    session: session.into(),
                    sock: sock.into(),
                    conf: conf(name)?,
                    public: Some(public.to_string()).filter(|p| !p.is_empty()),
                })
            }
            ["count", n] => s.count = n.parse().unwrap_or(1000),
            ["last", n] => s.last = n.into(),
            ["x11", n] => s.x11 = n == "1",
            ["env", ..] => s.base.push(l[4..].into()),
            ["name", n, d] => s.names.push((n.into(), d.into())),
            ["win", d, ..] if v.len() == 14 => s.seen.entry(d.into()).or_default().push(v[2..].iter().map(|x| x.to_string()).collect()),
            _ => {}
        }
    }
    let d = d.ok_or("no desktop")?;
    hold(uid, "drop-old", None, 2000)?;
    let pid: i32 = run(Command::new("systemctl").args(["show", &d.unit, "-p", "MainPID", "--value"]))?.trim().parse().unwrap_or(0);
    if pid <= 0 {
        return Err("the desktop is gone".into());
    }
    // what was on its way when the program ended: a desktop nobody sees, or one that was closing
    end_desktops(uid, &d.unit);
    s.fresh = false;
    s.own_dir()?;
    s.ours = s.names.iter().filter_map(|n| fs::symlink_metadata(format!("{}/{}", s.rt, n.0)).ok()).map(|m| m.ino()).collect();
    s.tend(d.unit.clone(), pid);
    s.tend_compositor(&d);
    watch(uid, tx);
    s.tell_parts(&[&d]);
    s.environment(&d, None);
    if hold(uid, "where", None, 2000)?.lines().next() != Some(d.sock.as_str()) {
        hold(uid, &format!("swap {}", d.sock), None, 6000)?;
    }
    if vt_now() != d.vt && s.slots.contains(&vt_now()) {
        vt_to(d.vt)
    }
    s.cur = Some(d);
    // ended while nothing was shown: a lock comes first
    if vt_now() == EMPTY {
        hide(&mut closed());
        s.shut()
    }
    s.mend();
    Ok(s)
}
/// Tells when the hold ends: to go on as a new program (the apps stay), or by a fault (they are gone).
/// Only the hold watched last counts: that of a sign-in that didn't come about ends too, and its word comes late.
static WATCHED: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
fn watch(uid: u32, tx: &Sender<Msg>) {
    let (tx, n) = (tx.clone(), WATCHED.fetch_add(1, SeqCst) + 1);
    std::thread::spawn(move || {
        if let Ok(mut s) = UnixStream::connect(format!("/run/luma-swap/hold-{uid}.ctl")) {
            let mut b = [0u8; 64];
            while matches!(s.read(&mut b), Ok(n) if n > 0) {}
        }
        let _ = tx.send(Msg::HoldGone(uid, n));
    });
}
/// Changes to the person's own units count for one session: they live in the runtime directory and are gone with it.
fn own_units(w: &Who, on: bool) {
    let (from, to) = ("/usr/share/luma/hold/user", format!("{}/systemd/user", w.rt));
    if !Path::new(from).exists() {
        return;
    }
    let c = if on {
        format!("mkdir -p {to} && cp -r --no-preserve=mode,ownership {from}/. {to}/")
    } else {
        format!("cd {from} && find . -type f -exec rm -f {to}/{{}} \\;")
    };
    if let Err(e) = run(&mut w.as_user(&format!("{c}; systemctl --user daemon-reload"))) {
        eprintln!("units: {e}")
    }
}
/// The sign-in itself opened the passwords, outside the person's own services. A desktop's session manager tells that program to end; on the hold there is
/// none, and as long as it runs the passwords stay open and all of the person's services go on behind the login screen.
fn close_passwords(login: &str, uid: u32) {
    if login.is_empty() {
        return;
    }
    for p in fs::read_dir("/proc").into_iter().flatten().flatten().filter_map(|e| e.file_name().to_str()?.parse::<i32>().ok()) {
        let Ok(e) = fs::read_link(format!("/proc/{p}/exe")) else { continue };
        let keeps = e.to_str().is_some_and(|e| PASSWORDS.contains(&e));
        if keeps && fs::metadata(format!("/proc/{p}")).map(|m| m.uid()).ok() == Some(uid) && session_of(p) == login {
            eprintln!("the passwords are closed");
            unsafe { libc::kill(p, libc::SIGTERM) };
        }
    }
}
const PASSWORDS: [&str; 3] = ["/usr/bin/gnome-keyring-daemon", "/usr/bin/ksecretd", "/usr/bin/kwalletd6"];
/// The end of a sign-in that had come about; one that didn't goes on with the usual session and needs its passwords.
fn sign_out(s: Seat) {
    let (login, uid) = (s.login.clone(), s.uid);
    close_seat(s);
    close_passwords(&login, uid)
}
fn close_seat(mut s: Seat) {
    s.awake = None;
    s.screens.clear();
    unhide();
    s.afterwards(true);
    s.leave("signed out");
    if let Some(d) = s.cur.take() {
        s.finish(&d)
    }
    s.settle(|_| true);
    let late = s.late();
    if !late {
        let _ = run(&mut s.as_user("systemctl --user stop luma-session.target luma-x11.socket luma-x11.service; rm -f /tmp/.X0-lock"));
    }
    let _ = run(Command::new("systemctl").args(["stop", &format!("luma-hold@{}.socket", s.uid), &format!("luma-hold@{}.service", s.uid)]));
    {
        let _me = s.theirs();
        for (n, _) in &s.names {
            let p = format!("{}/{n}", s.rt);
            // the usual session may have made its own there
            if fs::symlink_metadata(&p).is_ok_and(|m| s.ours.contains(&m.ino())) {
                let _ = fs::remove_file(p);
            }
        }
    }
    let _ = fs::remove_file(last_picture(s.uid));
    let _ = fs::remove_file(SEAT);
    // when the sign-in's program didn't wait for this, it has done it itself
    if !late {
        s.usual_environment();
        own_units(&s.who, false)
    }
}

const ASK: &str = "/run/luma-swap/ask";
fn main() {
    let a: Vec<String> = std::env::args().skip(1).collect();
    if !a.is_empty() {
        // the person's side: login NAME (the session program), to NAME, status
        if a[0] == "login" {
            let wait = signin::patience(a.get(1).map(|s| s.as_str()).unwrap_or(""));
            return signin::login(Path::new(ASK), &format!("{} minute", a[1..].join(" ")), wait, &mut std::io::stdout());
        }
        let mut s = UnixStream::connect(ASK).expect("luma-swapd");
        say(&mut s, &a.join(" "));
        let mut o = String::new();
        if a[0] == "look" {
            // as the gallery does: interested as long as this runs; more lines from the input
            let mut t = s.try_clone().unwrap();
            std::thread::spawn(move || {
                for l in std::io::stdin().lock().lines().map_while(|l| l.ok()) {
                    say(&mut t, &l)
                }
            });
            for l in BufReader::new(s).lines().map_while(|l| l.ok()) {
                println!("{l}")
            }
            return;
        }
        let _ = s.shutdown(std::net::Shutdown::Write);
        let _ = s.read_to_string(&mut o);
        print!("{o}");
        std::process::exit(o.starts_with("error") as i32)
    }
    fs::create_dir_all("/run/luma-swap").unwrap();
    let _ = fs::create_dir_all(MARKS);
    signin::Failed::forget_old(Path::new(MARKS), &signin::version(&fs::read_to_string("/etc/os-release").unwrap_or_default()));
    let _ = fs::remove_file(ASK);
    let l = UnixListener::bind(ASK).unwrap();
    fs::set_permissions(ASK, fs::Permissions::from_mode(0o666)).unwrap();
    let (tx, rx): (Sender<Msg>, Receiver<Msg>) = channel();
    let t2 = tx.clone();
    std::thread::spawn(move || {
        for (id, s) in l.incoming().flatten().enumerate() {
            let (tx, id) = (t2.clone(), id as u64 + 1);
            let uid = peer(&s).1;
            // anybody on this computer may knock: not so often that nobody else gets in
            let Some(place) = Place::take(uid) else { continue };
            std::thread::spawn(move || {
                let _place = place;
                let mut r = BufReader::new(s.try_clone().unwrap());
                let mut leader = false;
                loop {
                    let mut line = String::new();
                    if (&mut r).take(4096).read_line(&mut line).unwrap_or(0) == 0 {
                        GROWN.lock().unwrap().push(id);
                        break;
                    }
                    if line.trim() == "grown" {
                        GROWN.lock().unwrap().push(id);
                        continue;
                    }
                    let Ok(c) = s.try_clone() else { break };
                    leader |= line.starts_with("login ");
                    let _ = tx.send(Msg::Ask(line.trim().into(), c, id, uid));
                }
                let _ = tx.send(if leader { Msg::LeaderGone(id) } else { Msg::Left(id) });
            });
        }
    });
    // who comes back through the login screen is brought to the place of the sign-in, where nothing is drawn: the desktop has its own
    let t = tx.clone();
    std::thread::spawn(move || {
        let Ok(mut f) = fs::File::open("/sys/class/tty/tty0/active") else { return };
        let mut b = [0u8; 16];
        loop {
            let _ = f.seek(std::io::SeekFrom::Start(0));
            let _ = f.read(&mut b);
            let mut p = libc::pollfd { fd: f.as_raw_fd(), events: libc::POLLPRI | libc::POLLERR, revents: 0 };
            if unsafe { libc::poll(&mut p, 1, -1) } < 1 {
                std::thread::sleep(Duration::from_secs(1))
            } else if t.send(Msg::Screen).is_err() {
                return;
            }
        }
    });
    let mut seat: Option<Seat> = None;
    // the desktop that didn't start just now, and what was known of it: taken back if Prairie doesn't either, for then it isn't its fault
    let mut tried: Option<(u32, String, usize)> = None;
    loop {
        let busy = seat
            .as_ref()
            .map(|s| s.want.is_some() || s.rest_at.is_some() || s.next.as_ref().map(|n| !n.whole).unwrap_or(false))
            .unwrap_or(false);
        let msg = match rx.recv_timeout(Duration::from_millis(if busy {
            10
        } else if seat.as_ref().map(|s| s.awake.is_some()).unwrap_or(false) {
            50
        } else if seat.as_ref().map(|s| s.next.is_some()).unwrap_or(false) {
            1000
        } else {
            60_000
        })) {
            Ok(m) => Some(m),
            Err(RecvTimeoutError::Timeout) => None,
            Err(_) => return,
        };
        if let Some(s) = &mut seat {
            s.tick();
            s.after_a_sleep();
            if !busy {
                s.mend()
            }
            if s.went.well(Instant::now()) && s.minute {
                say(&mut s.leader, "well")
            }
        }
        match msg {
            None => {}
            Some(Msg::Screen) => {
                if let Some((s, d)) = seat.as_ref().and_then(|s| Some((s, s.cur.as_ref()?))) {
                    let v = vt_now();
                    if v != d.vt && (v == EMPTY || vt_of(&s.login) == Some(v)) {
                        vt_to(d.vt)
                    }
                }
            }
            Some(Msg::HoldGone(_, k)) if k != WATCHED.load(SeqCst) => {}
            Some(Msg::HoldGone(uid, _)) => {
                if let Some(n) = seat.as_mut().filter(|n| n.uid == uid) {
                    let kept = hold(uid, "kept", None, 4000).map(|s| s.starts_with("kept")).unwrap_or(false);
                    watch(uid, &tx);
                    if !kept {
                        // its apps are gone with it; the desktop starts again so that everything works from here on
                        eprintln!("the hold ended by a fault: the apps are lost");
                        let enough = n.went.fell(Instant::now(), true);
                        n.leave("the hold ended");
                        n.no_x11();
                        n.fresh = true;
                        if let Ok(f) = gpu() {
                            let _ = hold(uid, "gpu", Some(f), 1000);
                        }
                        for (a, d) in n.names.clone() {
                            if let Err(e) = n.offer(&a, &d) {
                                eprintln!("{a}: {e}")
                            }
                        }
                        if let Some(d) = n.cur.take() {
                            n.finish(&d);
                            let r = if enough { Err("over".into()) } else { n.back(&d.name) };
                            eprintln!("again: {r:?}");
                            n.went.again(Instant::now());
                            if r.is_err() {
                                let mut n = seat.take().unwrap();
                                n.over(true);
                                sign_out(n)
                            }
                        }
                    }
                }
            }
            Some(Msg::Ended) => {
                if let Some(s) = &mut seat {
                    s.mend();
                    // some leave their own address behind as they go
                    if let (None, Some(d)) = (&s.next, &s.cur) {
                        s.environment(d, None)
                    }
                }
            }
            Some(Msg::Left(id)) => {
                if let Some(s) = &mut seat {
                    if s.next.as_ref().map(|n| n.by == id).unwrap_or(false) || s.want.as_ref().map(|w| w.1 == id).unwrap_or(false) {
                        s.leave("the gallery was closed")
                    }
                }
            }
            Some(Msg::Ask(q, mut s, id, uid)) => {
                let (a, b) = q.split_once(' ').unwrap_or((&q, ""));
                let (b, how) = if a == "login" { b.split_once(' ').unwrap_or((b, "")) } else { (b, "") };
                let how = |w: &str| how.split(' ').any(|x| x == w);
                let (resume, minute) = (how("resume"), how("minute"));
                if a == "login" && !resume {
                    say(&mut s, "here")
                }
                match (a, &mut seat) {
                    ("login", _) if !at_the_screen(&s) => say(&mut s, "error not a sign-in at this screen"),
                    ("login", None) if seat_of().map(|u| u != uid).unwrap_or(false) => say(&mut s, "error someone is signed in"),
                    // it waited too long in this program's queue: the usual session has begun
                    ("login", None) if gone(&s) => {}
                    ("login", None) if resume => {
                        match s.try_clone().map_err(|e| e.to_string()).and_then(|c| again(uid, c, &tx)) {
                            Ok(mut n) => {
                                (n.leader_id, n.minute) = (id, minute);
                                eprintln!("goes on with {}", n.cur.as_ref().map(|c| c.name.as_str()).unwrap_or(""));
                                say(&mut s, "ok");
                                seat = Some(n)
                            }
                            Err(e) => {
                                eprintln!("can't go on: {e}");
                                // asked before the answer: the sign-in's program ends with it, and then nobody can say which sign-in it was
                                let n = s.try_clone().ok().and_then(|c| person(uid, c, &tx).ok());
                                say(&mut s, &format!("error {e}"));
                                let _ = fs::remove_file(SEAT);
                                if let Some(n) = n {
                                    end_desktops(uid, ""); // nobody holds it any more, and it would go on unseen
                                    sign_out(n)
                                }
                            }
                        }
                    }
                    ("login", None) if !how("instead") && failed(uid, b).count() >= signin::SKIP => {
                        eprintln!("login {b}: failed twice, left out until the person tries it again");
                        say(&mut s, "error skipped")
                    }
                    ("login", None) => match s.try_clone().map_err(|e| e.to_string()).and_then(|c| open_seat(uid, c, signin::patience(b), &tx)) {
                        Ok(mut n) => {
                            (n.leader_id, n.minute, n.instead) = (id, minute, how("instead"));
                            // counted before it is tried: one that hangs is a failure too
                            let mark = failed(uid, b);
                            let before = mark.count();
                            mark.set(before + 1);
                            // a success that comes too late is none: the usual session has begun, or is about to
                            let r = n.swap(b).and_then(|r| if n.waiting() { Ok(r) } else { Err(GAVE_UP.into()) });
                            n.instead = false;
                            eprintln!("login {b}: {r:?}");
                            match r {
                                Ok(_) => {
                                    // it is there. Those before it still count, until it was used and left in good order: it may fall again and again
                                    mark.set(before);
                                    (n.asked, n.who.waits, n.went) = (None, None, signin::Went::new(Instant::now()));
                                    say(&mut s, "ok");
                                    seat = Some(n)
                                }
                                Err(e) => {
                                    if b == "prairie" {
                                        if let Some((_, d, before)) = tried.take().filter(|t| t.0 == uid && how("instead")) {
                                            failed(uid, &d).set(before)
                                        }
                                        tell(uid, b, false)
                                    } else if conf(b).is_ok() {
                                        tell(uid, b, before + 1 >= signin::SKIP);
                                        tried = Some((uid, b.into(), before))
                                    }
                                    close_seat(n);
                                    say(&mut s, &format!("error {e}"))
                                }
                            }
                        }
                        Err(e) => {
                            eprintln!("login: {e}");
                            // the last try of a sign-in: the usual session comes next
                            if b == "prairie" {
                                if let Some((_, d, before)) = tried.take().filter(|t| t.0 == uid && how("instead")) {
                                    failed(uid, &d).set(before)
                                }
                                tell(uid, b, false)
                            }
                            say(&mut s, &format!("error {e}"))
                        }
                    },
                    ("login", Some(n)) => say(&mut s, &format!("error someone is signed in: {}", n.user)),
                    ("to", Some(n)) if uid == n.uid || uid == 0 => {
                        // "to NAME closing": a gallery that is told when the last picture is taken, and closes then; the keyboard is for the window before it
                        // "to NAME growing [APP]": one that stays on the screen. It gets the picture of the next desktop ("picture SCREEN:W:H:OFFSET .." with a file, more
                        // than once), says "grown" when its card fills the screen, and hears "shown" when that desktop is there. APP: the name of its windows, when
                        // somebody else made the connection for it.
                        let mut w = b.split(' ');
                        let b = w.next().unwrap_or("");
                        let how = w.next().unwrap_or("");
                        let app = w.next().map(String::from);
                        GROWN.lock().unwrap().clear();
                        n.asker = if how == "closing" || how == "growing" {
                            let pid = peer(&s).0;
                            s.try_clone().ok().map(|s| Asker { s, id, pid, app, grows: how == "growing" })
                        } else {
                            None
                        };
                        let r = n.swap(b);
                        n.asker = None;
                        eprintln!("to {b}: {r:?}");
                        if r.is_ok() {
                            failed(n.uid, b).set(0) // chosen anew, and it is there
                        }
                        say(
                            &mut s,
                            &match r {
                                Ok(x) => x,
                                Err(e) => format!("error {e}"),
                            },
                        )
                    }
                    ("look", Some(n)) if uid == n.uid || uid == 0 => {
                        // "later": it is not started ahead; the change itself works all the same, so this is no "error" of one
                        let r = n.look(b, id);
                        say(
                            &mut s,
                            &match r {
                                Ok(x) => x,
                                Err(e) => format!("later {e}"),
                            },
                        )
                    }
                    // the desktop in use, then those that are known here (Mods says which of them are installed)
                    ("now", Some(n)) if uid == n.uid || uid == 0 => {
                        let mut l: Vec<String> = fs::read_dir(desktops())
                            .into_iter()
                            .flatten()
                            .flatten()
                            .filter_map(|e| e.file_name().into_string().ok())
                            .filter(|d| conf(d).is_ok())
                            .collect();
                        // the one before this one first: most likely to be next
                        l.sort_by_key(|d| (*d != n.last, d.clone()));
                        say(&mut s, &format!("now {} {}", n.cur.as_ref().map(|c| c.name.as_str()).unwrap_or("none"), l.join(" ")))
                    }
                    // what is on the screen now, for Mods alone: its gallery opens out of it. Nobody else gets the screen without being asked for it
                    ("screen", Some(n))
                        if uid == n.uid && is_mods(peer(&s).0) && !n.cur.as_ref().map(|c| n.lock_of(c).maybe()).unwrap_or(true) =>
                    {
                        let mut c = Seat::camera();
                        let p = n.grab(c.as_mut());
                        if let Some(mut c) = c {
                            let _ = c.kill();
                            let _ = c.wait();
                        }
                        match p.and_then(|(p, l)| fs::File::open(&p).ok().map(|f| (l, OwnedFd::from(f)))) {
                            Some((l, f)) => {
                                let _ = fs::remove_file(last_picture(n.uid));
                                if let Ok(s) = s.try_clone() {
                                    Asker { s, id: 0, pid: 0, app: None, grows: false }.say_with(&format!("screen {l}"), &f)
                                }
                            }
                            None => say(&mut s, "screen none"),
                        }
                    }
                    ("leave", Some(n)) if uid == n.uid || uid == 0 => {
                        n.leave("changed their mind");
                        say(&mut s, "ok")
                    }
                    // a desktop that asks the windows to close and says nothing when it is done: it is done when there are none
                    ("signout", Some(n))
                        if b == "empty"
                            && (uid == n.uid || uid == 0)
                            && hold(n.uid, "status", None, 1000)
                                .map(|h| h.lines().any(|l| l.starts_with("win ") && l.contains(" shown ")))
                                .unwrap_or(false) =>
                    {
                        say(&mut s, "error windows are open")
                    }
                    ("signout", Some(n)) if uid == n.uid || uid == 0 => {
                        say(&mut s, "ok");
                        let mut n = seat.take().unwrap();
                        eprintln!("the person signs out");
                        n.over(false);
                        sign_out(n)
                    }
                    ("renew", Some(n)) if uid == 0 => {
                        // only if the program installed now can read what this one writes; otherwise it counts from the next sign-in
                        let new = run(Command::new(format!("{LIB}/luma-hold")).arg("--format")).unwrap_or_default();
                        let now = hold(n.uid, "format", None, 1000).unwrap_or_default();
                        let r = if new.trim().is_empty() || now.lines().next() != Some(new.trim()) {
                            Err("the new program writes in another way: it counts from the next sign-in".into())
                        } else {
                            hold(n.uid, "renew", None, 1000)
                        };
                        say(&mut s, &r.unwrap_or_else(|e| format!("error {e}")))
                    } // after an update of the hold
                    ("status", Some(n)) if uid == n.uid || uid == 0 => {
                        let h = if uid == 0 { hold(n.uid, "status", None, 1000).unwrap_or_else(|e| e) } else { String::new() };
                        say(
                            &mut s,
                            &format!(
                                "{} vt{} {}\n{}{h}",
                                n.cur.as_ref().map(|c| c.name.as_str()).unwrap_or("none"),
                                n.cur.as_ref().map(|c| c.vt).unwrap_or(0),
                                n.names.iter().map(|n| n.0.as_str()).collect::<Vec<_>>().join(","),
                                n.next
                                    .as_ref()
                                    .map(|x| format!("next {} {}\n", x.d.name, if x.whole { "whole" } else { "starting" }))
                                    .unwrap_or_default()
                            ),
                        )
                    }
                    (_, None) => say(&mut s, "error nobody is signed in"),
                    _ => say(&mut s, "error not allowed"),
                }
            }
            // only the end of the sign-in this seat belongs to; others that asked for one were refused
            Some(Msg::LeaderGone(id)) => {
                if let Some(n) = seat.take_if(|n| n.leader_id == id) {
                    eprintln!("signed out");
                    if let (true, Some(d)) = (n.went.was_well(), &n.cur) {
                        failed(n.uid, &d.name).set(0)
                    }
                    sign_out(n)
                }
            }
            Some(Msg::DesktopGone(u, how)) => {
                if let Some(n) = &mut seat {
                    if let Some(x) = n.next.as_mut().filter(|x| x.d.unit == u) {
                        x.why = Some("ended by itself".into())
                    } else if n.cur.as_ref().map(|c| c.unit == u).unwrap_or(false) {
                        // the desktop ended by itself. In good order: the person signed out, a desktop has no other reason. By a fault: the apps wait in the hold
                        let d = n.cur.take().unwrap();
                        let out = how == Some(0);
                        n.locked |= n.lock_of(&d).maybe(); // not known to be open: comes back locked
                        if how.map(|c| c & 0x7f != 0).unwrap_or(true) {
                            n.fallen(&d)
                        }
                        n.afterwards(true);
                        n.leave("the desktop in use ended");
                        n.rest_x11();
                        // what is left of a fallen desktop gets no word that it could answer: start-hyprland, told to end while its Hyprland is gone, ends every program of the person (it signals process -1)
                        if how.map(|c| c & 0x7f != 0).unwrap_or(true) {
                            let _ = run(Command::new("systemctl").args(["kill", "--signal=KILL", &d.unit]));
                        }
                        n.finish(&d);
                        n.mend();
                        let enough = !out && n.went.fell(Instant::now(), false);
                        eprintln!("{} ended ({how:?}), sign-out {out}, locked {}", d.name, n.locked);
                        let r = if out || enough { Err("over".into()) } else { n.back(&d.name) };
                        eprintln!("again: {r:?}");
                        n.went.again(Instant::now());
                        if r.is_err() {
                            let mut n = seat.take().unwrap();
                            if out {
                                failed(n.uid, &d.name).set(0)
                            } else if enough && d.name != "prairie" {
                                // (not when no desktop came back at all: that is the hold's)
                                let mark = failed(n.uid, &d.name);
                                mark.set(mark.count() + 1);
                                tell(n.uid, &d.name, mark.count() >= signin::SKIP);
                                n.blame = Some(d.name.clone())
                            }
                            n.over(!out); // falls again and again: counted, and then the usual session comes
                            sign_out(n)
                        }
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn the_session_begins_when_its_services_can_be_told_the_desktop() {
        let rt = std::env::temp_dir().join(format!("luma-swapd-{}", std::process::id()));
        let (bin, log) = (rt.join("bin"), rt.join("log"));
        fs::create_dir_all(&bin).unwrap();
        fs::create_dir_all(rt.join("luma-hold")).unwrap();
        fs::write(
            bin.join("systemctl"),
            // the names in the call, and what the program itself was given for them
            format!(
                "#!/bin/bash\nls {}/luma-hold >> {l}\necho \"$@\" >> {l}\n[ \"$2\" = import-environment ] || exit 0\nshift 2; for v; do [ \"$v\" != BAD ] || exit 1; done\nfor v; do echo \"given $v=${{!v}}\" >> {l}; done\n",
                rt.display(),
                l = log.display()
            ),
        )
        .unwrap();
        fs::set_permissions(bin.join("systemctl"), fs::Permissions::from_mode(0o755)).unwrap();
        let (uid, gid) = unsafe { (libc::getuid(), libc::getgid()) };
        let who = Who { uid, gid, user: "ann".into(), home: "/".into(), rt: rt.display().to_string(), waits: None };
        let mut s = seat("1".into(), who, UnixStream::pair().unwrap().0, &std::sync::mpsc::channel().0);
        s.base = vec!["SECRET=hush \"a\" 'b' $c `d` \\".into(), "PATH=/home/ann/bin:/usr/bin".into(), "XMODIFIERS=@im=fcitx".into()];
        let conf = BTreeMap::from([("names".to_string(), "KDE".to_string())]);
        let d = Desk { name: "kde".into(), vt: 8, unit: "u".into(), session: String::new(), sock: String::new(), conf, public: None };
        let at = |l: &str, w: &str| l.lines().position(|l| l.contains(w));
        s.tell(&d, "wayland-kde");
        let l = fs::read_to_string(&log).unwrap();
        let told = at(&l, "given SECRET=").filter(|_| {
            ["XDG_CURRENT_DESKTOP=KDE", "XDG_SESSION_CLASS=user", "WAYLAND_DISPLAY=wayland-kde", "PATH=/home/ann/bin:/usr/bin"]
                .iter()
                .all(|x| l.lines().any(|l| l.strip_prefix("given ") == Some(x)))
        });
        assert!(told.is_some() && told < at(&l, "start luma-session.target"), "{l}");
        // Plasma's and Hyprland's own services wait for this: they come after the session
        assert!(at(&l, "kde.told").is_none() && Path::new(&format!("{}/kde.told", s.dir())).exists(), "{l}");
        // everybody can read a command line
        let calls = |l: &str| l.lines().filter(|l| !l.starts_with("given ")).collect::<Vec<_>>().join("\n");
        assert!(l.lines().any(|l| l == format!("given {}", s.base[0])) && !calls(&l).contains("hush"), "{l}");
        // one that isn't taken doesn't cost the others, and the way back to the usual session is as silent
        fs::write(&log, "").unwrap();
        s.base.push("BAD=hush".into());
        s.usual_environment();
        let l = fs::read_to_string(&log).unwrap();
        assert!(l.contains("given SECRET=hush") && l.contains("given XMODIFIERS=@im=fcitx") && !calls(&l).contains("hush"), "{l}");
        let _ = fs::remove_dir_all(&rt);
        // and everybody can ask the service manager how a desktop was started
        let (c, f) = s.start_of("kde", &d.conf, "u", 8);
        assert!(
            !c.get_args().any(|a| a.to_string_lossy().contains("hush") || a == "-E" || a.to_string_lossy().contains("Environment=")),
            "{c:?}"
        );
        assert!(
            f.contains("SECRET=\"hush \\\"a\\\" 'b' \\$c \\`d\\` \\\\\"\n")
                && f.contains("XDG_VTNR=\"8\"\n")
                && f.contains("LUMA_DESK=\"kde\"\n"),
            "{f}"
        );
    }
    #[test]
    fn values_with_spaces_reach_the_apps_too() {
        assert_eq!(plain_line("A=b").as_deref(), Some("A=b"));
        assert_eq!(plain_line("OPTS=$'--one two\\'s \\\\ ;'").as_deref(), Some("OPTS=--one two's \\ ;"));
        assert_eq!(plain_line("A=$'b\\nc'"), None);
    }
    fn p(pid: i32, parent: i32, session: i32, exe: &str) -> Proc {
        Proc { pid, parent, session, exe: exe.into() }
    }
    #[test]
    fn apps_started_by_the_desktop_itself_are_kept_with_what_they_started() {
        // start-hyprland > Hyprland > { waybar, sh > firefox > content, kitty > zsh > vim, swww }; make was left behind by zsh
        let l = [
            p(1, 0, 1, "/usr/bin/start-hyprland"),
            p(2, 1, 1, "/usr/bin/Hyprland"),
            p(3, 2, 1, "/usr/bin/waybar"),
            p(4, 2, 1, "/usr/bin/bash"),
            p(5, 4, 1, "/usr/lib64/firefox/firefox"),
            p(6, 5, 1, "/usr/lib64/firefox/firefox"),
            p(7, 2, 1, "/usr/bin/kitty"),
            p(8, 7, 8, "/usr/bin/zsh"),
            p(9, 8, 8, "/usr/bin/vim"),
            p(10, 999, 8, "/usr/bin/make"),
            p(11, 2, 1, "/usr/bin/swww"),
        ];
        let own = |e: &str| ["/usr/bin/Hyprland", "/usr/bin/waybar"].contains(&e);
        assert_eq!(families(&l, &[3, 5, 6, 7, 77], 1, &own), [vec![4, 5, 6], vec![7, 8, 9, 10]]);
        assert!(families(&l, &[], 1, &own).is_empty());
    }
    #[test]
    fn a_sign_in_that_does_not_wait_any_more_is_noticed() {
        let (a, b) = UnixStream::pair().unwrap();
        let who = Who { uid: 1, gid: 1, user: "x".into(), home: "/".into(), rt: "/nowhere".into(), waits: a.try_clone().ok().map(Arc::new) };
        let mut s = seat("1".into(), who, a, &std::sync::mpsc::channel().0);
        assert!(s.waiting() && !s.late());
        s.asked = Some((Instant::now(), signin::LAST));
        assert!(!s.waiting()); // the word would come too late
        s.asked = Some((Instant::now(), Duration::from_secs(60)));
        assert!(s.waiting());
        // first it only wants nothing more, and waits for the way back; then it is gone
        b.shutdown(std::net::Shutdown::Write).unwrap();
        assert!(!s.waiting() && !s.late());
        drop(b);
        assert!(!s.waiting() && s.late());
        // the desktop is there: from here on its end is a sign-out like any other
        (s.asked, s.who.waits) = (None, None);
        assert!(s.waiting() && !s.late());
    }
    #[test]
    fn one_person_cannot_take_every_place() {
        let v: Vec<Place> = std::iter::from_fn(|| Place::take(4_000_001)).take(100).collect();
        assert_eq!(v.len(), 24);
        assert!(Place::take(4_000_002).is_some());
        drop(v);
        assert!(Place::take(4_000_001).is_some());
    }
    #[test]
    fn a_program_that_was_there_never_counts_as_one_that_asks() {
        let v = there("0 pid=4 y objects=2 ready=true waiting=0\nwin 0 - 3x4 shown n=3 | none\n1 pid=5 x objects=2 ready=true waiting=0\nwin 1 a_b 3x4 shown n=3 | one\nwin 2 org.c 3x4 shown n=1 | t\nwin 2 org.c 3x4 shown n=1 | u\nok").unwrap();
        assert_eq!(v, "luma:there\t-|a_b|org.c\t\t\t\t\t0\t0\t0\t-2\t-1\t0");
        assert_eq!(v.split('\t').count(), 12);
        assert_eq!(there("win 1 a 3x4 shown n=3 | one\n2 pid=5 x does-not-answer\nok"), None);
    }
    #[test]
    fn super_ends_the_keys_for_the_app() {
        assert!(for_the_desktop(125) && for_the_desktop(126));
        assert!(![29, 42, 56, 30, 28, 1].iter().any(|k| for_the_desktop(*k)));
    }
    #[test]
    fn who_has_windows() {
        let s = "10 pid=500 firefox objects=3 ready=true waiting=false\n11 pid=501 mako objects=2 ready=true waiting=false\n12 pid=502 xdg-desktop-por objects=2 ready=true waiting=false\nwin 10 x y shown\nwin 10 x z shown\nwin 12 a b shown\nok";
        assert_eq!(owners(s, |_| true), [500, 502]);
        assert_eq!(owners(s, |c| c.starts_with("xdg-desktop-por")), [502]);
    }
    #[test]
    fn a_link_in_the_persons_folder_leads_root_nowhere() {
        if unsafe { libc::geteuid() } != 0 {
            return; // only root can be led astray
        }
        let d = std::env::temp_dir().join(format!("hold-test-{}", std::process::id()));
        fs::create_dir(&d).unwrap();
        let secret = d.join("secret");
        fs::write(&secret, "root's").unwrap();
        fs::set_permissions(&secret, fs::Permissions::from_mode(0o600)).unwrap();
        let rt = d.join("run");
        fs::create_dir(&rt).unwrap();
        std::os::unix::fs::chown(&rt, Some(65534), Some(65534)).unwrap();
        let target = d.join("etc");
        fs::create_dir(&target).unwrap();
        std::os::unix::fs::symlink(&target, rt.join("luma-hold")).unwrap();
        std::os::unix::fs::symlink(&secret, rt.join("ask.js")).unwrap();
        let w = Who { uid: 65534, gid: 65534, user: "x".into(), home: "/".into(), rt: rt.to_string_lossy().into(), waits: None };
        assert!(w.own_dir().is_err());
        {
            let _me = w.theirs();
            assert!(fs::write(rt.join("ask.js"), "x").is_err());
            assert!(fs::read_to_string(rt.join("ask.js")).is_err());
        }
        assert_eq!(fs::metadata(&target).unwrap().uid(), 0);
        assert_eq!(fs::read_to_string(&secret).unwrap(), "root's");
        fs::remove_file(rt.join("luma-hold")).unwrap();
        w.own_dir().unwrap();
        assert_eq!(fs::metadata(rt.join("luma-hold")).unwrap().uid(), 65534);
        fs::remove_dir_all(&d).unwrap();
    }
    #[test]
    fn only_the_login_screen_signs_in() {
        let s = "User=1000\nSeat=seat0\nService=gdm-password";
        assert!(from_login_screen(s, 1000));
        assert!(!from_login_screen(s, 1001));
        assert!(!from_login_screen("User=1000\nSeat=\nService=sshd", 1000));
        assert!(!from_login_screen("", 1000));
    }
}
