//! "Force Quit" for one X11 app. All X11 apps come through one xwayland-satellite, so for a desktop they are one program, and a desktop ends programs.
//! The hold's connection for the satellite is therefore made by a process of its own that does nothing else: when a desktop ends that one, the hold
//! knows what the person wanted, and asks this program (started for each request, beside the X server) to end the app that has the window.
use std::io::{Read, Write};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixStream};

struct X {
    s: UnixStream,
    root: u32,
}
fn n32(b: &[u8], at: usize) -> u32 {
    b.get(at..at + 4).map(|b| u32::from_ne_bytes(b.try_into().unwrap())).unwrap_or(0)
}
fn n16(b: &[u8], at: usize) -> usize {
    b.get(at..at + 2).map(|b| u16::from_ne_bytes(b.try_into().unwrap()) as usize).unwrap_or(0)
}
impl X {
    fn new(d: &str) -> Option<X> {
        let n = d.trim_start_matches(':').split('.').next()?;
        let at = format!("/tmp/.X11-unix/X{n}");
        // the name without a file first, as Xlib does: the file may be another server's
        let mut s = SocketAddr::from_abstract_name(at.as_bytes())
            .and_then(|a| UnixStream::connect_addr(&a))
            .or_else(|_| UnixStream::connect(&at))
            .map_err(|e| eprintln!("no X server at {at}: {e}"))
            .ok()?;
        s.set_read_timeout(Some(std::time::Duration::from_secs(5))).ok()?;
        s.write_all(&[if cfg!(target_endian = "little") { b'l' } else { b'B' }, 0]).ok()?;
        s.write_all(&[11u16, 0, 0, 0, 0].iter().flat_map(|x| x.to_ne_bytes()).collect::<Vec<_>>()).ok()?;
        let mut h = [0; 8];
        s.read_exact(&mut h).ok()?;
        let mut b = vec![0; n16(&h, 6) * 4];
        s.read_exact(&mut b).ok()?;
        if h[0] != 1 {
            eprintln!("the X server lets nobody in");
            return None;
        }
        let root = n32(&b, 32 + n16(&b, 16).next_multiple_of(4) + 8 * *b.get(21)? as usize);
        Some(X { s, root })
    }
    /// A request and its answer; what else the server says is of no interest.
    fn ask(&mut self, op: u8, x: u8, body: &[u8]) -> Option<Vec<u8>> {
        self.send(op, x, body)?;
        loop {
            let mut h = vec![0; 32];
            self.s.read_exact(&mut h).ok()?;
            if h[0] == 0 {
                return None;
            }
            if h[0] == 1 {
                let mut b = vec![0; (n32(&h, 4) as usize * 4).min(4 << 20)];
                self.s.read_exact(&mut b).ok()?;
                h.extend(b);
                return Some(h);
            }
        }
    }
    fn send(&mut self, op: u8, x: u8, body: &[u8]) -> Option<()> {
        let mut b = vec![op, x];
        b.extend((1 + body.len().div_ceil(4) as u16).to_ne_bytes());
        b.extend(body);
        b.resize(b.len().next_multiple_of(4), 0);
        self.s.write_all(&b).ok()
    }
    fn named(&mut self, op: u8, name: &str) -> Option<Vec<u8>> {
        let mut b = (name.len() as u16).to_ne_bytes().to_vec();
        b.extend([0, 0]);
        b.extend(name.bytes());
        self.ask(op, 0, &b)
    }
    fn text(&mut self, w: u32, atom: u32) -> String {
        let b: Vec<u8> = [w, atom, 0, 0, 1024].iter().flat_map(|x| x.to_ne_bytes()).collect();
        let r = self.ask(20, 0, &b).unwrap_or_default();
        String::from_utf8_lossy(r.get(32..32 + n32(&r, 16) as usize).unwrap_or(&[])).into()
    }
    /// The process that has this window, as the server sees it, not as the app says.
    fn pid(&mut self, w: u32) -> Option<i32> {
        let r = self.named(98, "X-Resource")?;
        if r[8] == 0 {
            return None;
        }
        let b: Vec<u8> = [1, w, 2].iter().flat_map(|x: &u32| x.to_ne_bytes()).collect();
        let r = self.ask(r[9], 4, &b)?;
        (n32(&r, 8) > 0 && n32(&r, 40) >= 4).then(|| n32(&r, 44) as i32).filter(|p| *p > 1)
    }
}
/// Which of the windows (name, class) is meant: all right, or the name alone, or the class alone, if only one app has it. `app`: the process of a window.
pub fn pick(l: &[(String, String)], title: &str, class: &str, mut app: impl FnMut(usize) -> Option<i32>) -> Option<usize> {
    let c = |x: &str| !class.is_empty() && x.split('\0').any(|x| x.eq_ignore_ascii_case(class));
    let fits: [&dyn Fn(&(String, String)) -> bool; 3] =
        [&|w| w.0 == title && c(&w.1), &|w| !title.is_empty() && w.0 == title, &|w| c(&w.1)];
    let v: Vec<usize> = fits.iter().map(|f| (0..l.len()).filter(|k| f(&l[*k])).collect::<Vec<_>>()).find(|v| !v.is_empty())?;
    let p = if v.len() > 1 { Some(app(v[0])?) } else { None }; // two terminals are called the same: then it is not certain
    v[1..].iter().all(|k| app(*k) == p).then(|| v[0])
}
/// One request comes in: the window's name and class.
pub fn end_one() -> Option<()> {
    let mut l = String::new();
    std::io::stdin().take(8192).read_to_string(&mut l).ok()?;
    let (title, class) = l.trim_end_matches('\n').split_once('\t')?;
    if title.is_empty() && class.is_empty() {
        let text = ["Luma can’t tell which app you want to end", "Close it with its own close button first. If it doesn’t answer, end it again."];
        let to = ["--user", "call", "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify"];
        let _ = std::process::Command::new("busctl").args(to).args(["susssasa{sv}i", "Luma", "0", "dialog-information", text[0], text[1], "0", "0", "-1"]).status();
        return None;
    }
    let mut x = X::new(&std::env::var("DISPLAY").unwrap_or(":0".into()))?;
    let name = x.named(16, "_NET_WM_NAME").map(|r| n32(&r, 8)).unwrap_or(0);
    let root = x.root;
    let r = x.ask(15, 0, &root.to_ne_bytes())?;
    let mut ids = vec![];
    let mut all = vec![];
    for w in r[32..].chunks_exact(4).map(|c| n32(c, 0)) {
        let c = x.text(w, 67);
        if c.is_empty() {
            continue;
        }
        let t = Some(x.text(w, name)).filter(|t| !t.is_empty()).unwrap_or_else(|| x.text(w, 39));
        ids.push(w);
        all.push((t.trim_end_matches('\0').to_string(), c))
    }
    let Some(k) = pick(&all, title, class, |k| x.pid(ids[k])) else {
        eprintln!("no X11 window is called that, or more than one app's, of {}", all.len());
        return None;
    };
    let p = x.pid(ids[k]);
    x.send(113, 0, &ids[k].to_ne_bytes())?;
    let _ = x.named(16, "WM_NAME"); // it has arrived
    if let Some(p) = p {
        unsafe { libc::kill(p, libc::SIGKILL) };
    }
    eprintln!("an X11 app was ended, as the person wanted (process {p:?})");
    Some(())
}
