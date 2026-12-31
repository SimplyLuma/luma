//! luma-xsettings: X11 apps hear of the person's theme, fonts, cursor and double click where they look for them, in the XSETTINGS of their server. In the
//! usual session gsd-xsettings does it; here xwayland-satellite has the only place there is for it and says the scale of the screens there. So what it lacks
//! is added to its list, and again when it writes a new one. The size of the text goes into the scale it says.
use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
type P = *mut c_void;
macro_rules! g {
    ($l:expr, $n:literal, $t:ty) => {
        unsafe {
            std::mem::transmute::<P, $t>({
                let p = libc::dlsym($l, concat!($n, "\0").as_ptr() as _);
                assert!(!p.is_null(), $n);
                p
            })
        }
    };
}
#[derive(Clone, PartialEq, Debug)]
enum V {
    I(i32),
    S(String),
    C([u16; 4]),
}
type List = Vec<(String, V)>;
const DPI: &str = "Xft/DPI";
const PLAIN: &str = "Gdk/UnscaledDPI";
const TIMES: &str = "Gdk/WindowScalingFactor";
/// What the satellite said of the two above before the size of the text was added. A list with these is one that has been completed.
const WAS: [(&str, &str); 2] = [("Luma/DPI", DPI), ("Luma/UnscaledDPI", PLAIN)];

// ------------------------------------------------------------------ the list
fn four(n: usize) -> usize {
    n.div_ceil(4) * 4
}
/// The number of the list, and what is in it. None: not a list, or not in this computer's order.
fn read(b: &[u8]) -> Option<(u32, List)> {
    let two = |k: usize| Some(u16::from_le_bytes(b.get(k..k + 2)?.try_into().ok()?));
    let w = |k: usize| Some(u32::from_le_bytes(b.get(k..k + 4)?.try_into().ok()?));
    if *b.first()? != 0 {
        return None;
    }
    let (mut at, mut l) = (12, vec![]);
    for _ in 0..w(8)? {
        let (kind, n) = (*b.get(at)?, two(at + 2)? as usize);
        let name = String::from_utf8_lossy(b.get(at + 4..at + 4 + n)?).into_owned();
        at += 4 + four(n) + 4; // the number it changed at isn't used by anybody: values are compared
        let v = match kind {
            0 => V::I(w(at)? as i32),
            1 => {
                let n = w(at)? as usize;
                let s = String::from_utf8_lossy(b.get(at + 4..at.checked_add(4)?.checked_add(n)?)?).into_owned();
                at += four(n);
                V::S(s)
            }
            2 => {
                let c = V::C([two(at)?, two(at + 2)?, two(at + 4)?, two(at + 6)?]);
                at += 4;
                c
            }
            _ => return None,
        };
        at += 4;
        l.push((name, v))
    }
    Some((w(4)?, l))
}
fn write(serial: u32, l: &List) -> Vec<u8> {
    let mut b = vec![0, 0, 0, 0];
    b.extend(serial.to_le_bytes());
    b.extend((l.len() as u32).to_le_bytes());
    let text = |b: &mut Vec<u8>, s: &str| {
        b.extend(s.as_bytes());
        b.resize(four(b.len()), 0)
    };
    for (n, v) in l {
        b.extend([matches!(v, V::S(_)) as u8 + 2 * matches!(v, V::C(_)) as u8, 0]);
        b.extend((n.len() as u16).to_le_bytes());
        text(&mut b, n);
        b.extend(serial.to_le_bytes());
        match v {
            V::I(i) => b.extend(i.to_le_bytes()),
            V::S(s) => {
                b.extend((s.len() as u32).to_le_bytes());
                text(&mut b, s)
            }
            V::C(c) => c.iter().for_each(|c| b.extend(c.to_le_bytes())),
        }
    }
    b
}
/// The satellite's list with the person's settings; `text`: how large they want text.
fn whole(theirs: &List, own: &List, text: f64) -> List {
    let get = |n: &str| theirs.iter().find(|x| x.0 == n).and_then(|x| if let V::I(i) = x.1 { Some(i) } else { None });
    let mut l: List = theirs.iter().filter(|x| !WAS.iter().any(|w| w.0 == x.0) && !own.iter().any(|o| o.0 == x.0)).cloned().collect();
    for (was, n) in WAS {
        let Some(v) = get(was).or(get(n)) else { continue };
        l.retain(|x| x.0 != n);
        l.push((n.into(), V::I((v as f64 * text).round() as i32)));
        l.push((was.into(), V::I(v)))
    }
    let times = get(TIMES).unwrap_or(1).max(1);
    l.extend(own.iter().map(|(n, v)| match v {
        V::I(i) if n == "Gtk/CursorThemeSize" => (n.clone(), V::I(i.saturating_mul(times))),
        _ => (n.clone(), v.clone()),
    }));
    l.sort_by(|a, b| a.0.cmp(&b.0));
    l
}

// ------------------------------------------------------------------ the server
struct X {
    s: UnixStream,
    /// Something changed while an answer was waited for.
    news: bool,
    /// The window with the list, and the names of the place and of the list.
    win: u32,
    list: u32,
}
type E<T> = std::io::Result<T>;
fn bad(s: &str) -> std::io::Error {
    std::io::Error::other(s.to_string())
}
fn word(b: &[u8], k: usize) -> u32 {
    u32::from_le_bytes(b[k..k + 4].try_into().unwrap())
}
impl X {
    fn new(at: &str) -> E<X> {
        let mut s = UnixStream::connect(at)?;
        s.write_all(&[b'l', 0, 11, 0, 0, 0, 0, 0, 0, 0, 0, 0])?;
        let mut h = [0; 8];
        s.read_exact(&mut h)?;
        s.read_exact(&mut vec![0; u16::from_le_bytes([h[6], h[7]]) as usize * 4])?;
        if h[0] != 1 {
            return Err(bad("the server lets nobody in"));
        }
        let mut x = X { s, news: false, win: 0, list: 0 };
        let (place, list) = (x.atom("_XSETTINGS_S0")?, x.atom("_XSETTINGS_SETTINGS")?);
        x.list = list;
        // the satellite takes its place a moment after its server is there
        for _ in 0..100 {
            x.ask(23, 0, &place.to_le_bytes())?;
            x.win = word(&x.answer()?, 8);
            if x.win != 0 {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(100))
        }
        if x.win == 0 {
            return Err(bad("nobody keeps the settings of this server"));
        }
        let (win, mask, what) = (x.win, 0x800u32, 0x42_0000u32); // changes of its properties, and its end
        x.ask(2, 0, &[win, mask, what].map(u32::to_le_bytes).concat())?;
        x.news = true;
        Ok(x)
    }
    fn ask(&mut self, op: u8, detail: u8, body: &[u8]) -> E<()> {
        let mut b = vec![op, detail, 0, 0];
        b.extend(body);
        b.resize(four(b.len()), 0);
        let n = u16::try_from(b.len() / 4).map_err(|_| bad("too long"))?;
        b[2..4].copy_from_slice(&n.to_le_bytes());
        self.s.write_all(&b)
    }
    fn atom(&mut self, n: &str) -> E<u32> {
        let mut b = (n.len() as u16).to_le_bytes().to_vec();
        b.extend([0, 0]);
        b.extend(n.as_bytes());
        self.ask(16, 0, &b)?;
        Ok(word(&self.answer()?, 8))
    }
    /// The next answer; what happens meanwhile is noted.
    fn answer(&mut self) -> E<Vec<u8>> {
        loop {
            let b = self.next()?;
            if b[0] == 1 {
                return Ok(b);
            }
        }
    }
    fn next(&mut self) -> E<Vec<u8>> {
        let mut b = vec![0; 32];
        self.s.read_exact(&mut b)?;
        match b[0] & 0x7f {
            0 => return Err(bad(&format!("the server refuses: error {}", b[1]))),
            1 | 35 => {
                let n = word(&b, 4) as usize * 4;
                if n > 1 << 20 {
                    return Err(bad("an answer without end"));
                }
                b.resize(32 + n, 0);
                self.s.read_exact(&mut b[32..])?
            }
            17 if word(&b, 8) == self.win => return Err(bad("the list is gone")),
            28 if word(&b, 4) == self.win && word(&b, 8) == self.list => self.news = true,
            _ => {}
        }
        Ok(b)
    }
    /// Completes the list, if it isn't.
    fn put(&mut self, own: &List, text: f64) -> E<()> {
        self.news = false;
        self.ask(20, 0, &[self.win, self.list, 0, 0, 0xffff].map(u32::to_le_bytes).concat())?;
        let b = self.answer()?;
        let n = (word(&b, 16) as usize).min(b.len() - 32);
        let Some((serial, l)) = read(&b[32..32 + n]) else { return Ok(()) };
        let mut now = l.clone();
        now.sort_by(|a, b| a.0.cmp(&b.0));
        let want = whole(&l, own, text);
        if now == want {
            return Ok(());
        }
        let d = write(serial.wrapping_add(1), &want);
        let mut r = [self.win, self.list, self.list, 8, d.len() as u32].map(u32::to_le_bytes).concat();
        r.extend(d);
        self.ask(18, 0, &r)
    }
    fn waits(&self) -> bool {
        let mut p = libc::pollfd { fd: self.s.as_raw_fd(), events: libc::POLLIN, revents: 0 };
        unsafe { libc::poll(&mut p, 1, 0) > 0 }
    }
}

// ------------------------------------------------------------------ the person's settings
const FACE: &str = "org.gnome.desktop.interface";
const FROM: &[(&str, &[(&str, &str)])] = &[
    (
        FACE,
        &[
            ("gtk-theme", "Net/ThemeName"),
            ("icon-theme", "Net/IconThemeName"),
            ("font-name", "Gtk/FontName"),
            ("cursor-theme", "Gtk/CursorThemeName"),
            ("cursor-size", "Gtk/CursorThemeSize"),
            ("cursor-blink", "Net/CursorBlink"),
            ("cursor-blink-time", "Net/CursorBlinkTime"),
            ("gtk-key-theme", "Gtk/KeyThemeName"),
            ("gtk-im-module", "Gtk/IMModule"),
            ("gtk-enable-primary-paste", "Gtk/EnablePrimaryPaste"),
            ("enable-animations", "Gtk/EnableAnimations"),
            ("overlay-scrolling", "Gtk/OverlayScrolling"),
            ("font-antialiasing", ""),
            ("font-hinting", ""),
            ("font-rgba-order", ""),
        ],
    ),
    ("org.gnome.desktop.sound", &[("theme-name", "Net/SoundThemeName"), ("event-sounds", "Net/EnableEventSounds"), ("input-feedback-sounds", "Net/EnableInputFeedbackSounds")]),
    ("org.gnome.desktop.wm.preferences", &[("button-layout", "Gtk/DecorationLayout")]),
    ("org.gnome.desktop.peripherals.mouse", &[("double-click", "Net/DoubleClickTime"), ("drag-threshold", "Net/DndDragThreshold")]),
];
/// What X11 apps are told of a setting, as gsd-xsettings says it.
fn told(l: Vec<(&str, &str, V)>) -> List {
    let is = |k: &str| l.iter().find(|x| x.0 == k).and_then(|x| if let V::S(s) = &x.2 { Some(s.clone()) } else { None });
    let mut o: List = ["Gtk/ShellShowsAppMenu", "Gtk/ShellShowsMenubar", "Gtk/ShellShowsDesktop"].map(|n| (n.to_string(), V::I(0))).to_vec();
    o.push(("Gtk/DialogsUseHeader".into(), V::I(1)));
    if let Some(a) = is("font-antialiasing") {
        o.push(("Xft/Antialias".into(), V::I((a != "none") as i32)));
        let order = is("font-rgba-order").filter(|_| a == "rgba").unwrap_or("none".into());
        o.push(("Xft/RGBA".into(), V::S(order)))
    }
    if let Some(h) = is("font-hinting") {
        o.push(("Xft/Hinting".into(), V::I((h != "none") as i32)));
        o.push(("Xft/HintStyle".into(), V::S(format!("hint{h}"))))
    }
    o.extend(l.into_iter().filter(|x| !x.1.is_empty()).map(|(k, n, v)| match v {
        V::S(s) if k == "button-layout" => (n.to_string(), V::S(s.replace("appmenu", "menu"))),
        v => (n.to_string(), v),
    }));
    o
}
struct Settings {
    all: Vec<(P, Vec<(&'static str, &'static str)>)>,
    get: extern "C" fn(P, *const c_char) -> P,
    kind: extern "C" fn(P) -> *const c_char,
    text: extern "C" fn(P, *mut usize) -> *const c_char,
    whole: extern "C" fn(P) -> i32,
    yes: extern "C" fn(P) -> c_int,
    real: extern "C" fn(P) -> f64,
    unref: extern "C" fn(P),
}
impl Settings {
    fn new(l: P) -> Settings {
        let source = g!(l, "g_settings_schema_source_get_default", extern "C" fn() -> P)();
        let look = g!(l, "g_settings_schema_source_lookup", extern "C" fn(P, *const c_char, c_int) -> P);
        let has = g!(l, "g_settings_schema_has_key", extern "C" fn(P, *const c_char) -> c_int);
        let new = g!(l, "g_settings_new", extern "C" fn(*const c_char) -> P);
        let mut all = vec![];
        for (s, keys) in FROM.iter().filter(|_| !source.is_null()) {
            let n = CString::new(*s).unwrap();
            let schema = look(source, n.as_ptr(), 1);
            if schema.is_null() {
                continue; // asking for a schema or a key that isn't there ends the program
            }
            let mut k: Vec<_> = keys.iter().copied().filter(|k| has(schema, CString::new(k.0).unwrap().as_ptr()) != 0).collect();
            if *s == FACE && has(schema, c"text-scaling-factor".as_ptr()) != 0 {
                k.push(("text-scaling-factor", ""))
            }
            all.push((new(n.as_ptr()), k))
        }
        Settings {
            all,
            get: g!(l, "g_settings_get_value", extern "C" fn(P, *const c_char) -> P),
            kind: g!(l, "g_variant_get_type_string", extern "C" fn(P) -> *const c_char),
            text: g!(l, "g_variant_get_string", extern "C" fn(P, *mut usize) -> *const c_char),
            whole: g!(l, "g_variant_get_int32", extern "C" fn(P) -> i32),
            yes: g!(l, "g_variant_get_boolean", extern "C" fn(P) -> c_int),
            real: g!(l, "g_variant_get_double", extern "C" fn(P) -> f64),
            unref: g!(l, "g_variant_unref", extern "C" fn(P)),
        }
    }
    fn now(&self) -> (List, f64) {
        let (mut l, mut size) = (vec![], 1.0);
        for (s, keys) in &self.all {
            for (k, n) in keys {
                let v = (self.get)(*s, CString::new(*k).unwrap().as_ptr());
                match unsafe { CStr::from_ptr((self.kind)(v)) }.to_bytes() {
                    b"s" => l.push((*k, *n, V::S(unsafe { CStr::from_ptr((self.text)(v, std::ptr::null_mut())) }.to_string_lossy().into_owned()))),
                    b"i" => l.push((*k, *n, V::I((self.whole)(v)))),
                    b"b" => l.push((*k, *n, V::I((self.yes)(v)))),
                    b"d" => size = (self.real)(v),
                    _ => {}
                }
                (self.unref)(v)
            }
        }
        (told(l), if size.is_finite() { size.clamp(0.5, 3.0) } else { 1.0 })
    }
}
struct All {
    x: X,
    s: Settings,
}
impl All {
    fn put(&mut self) {
        let (own, text) = self.s.now();
        if let Err(e) = self.x.put(&own, text) {
            end(e)
        }
    }
}
/// The server ends with the last X11 app, and this with it.
fn end(e: std::io::Error) -> ! {
    if e.kind() != std::io::ErrorKind::UnexpectedEof {
        eprintln!("luma-xsettings: {e}");
        std::process::exit(1)
    }
    std::process::exit(0)
}
extern "C" fn changed(_: P, _: P, all: *mut All) {
    unsafe { &mut *all }.put()
}
extern "C" fn heard(_: c_int, _: c_int, all: *mut All) -> c_int {
    let a = unsafe { &mut *all };
    while a.x.waits() {
        if let Err(e) = a.x.next() {
            end(e)
        }
    }
    if a.x.news {
        a.put()
    }
    1
}
fn main() {
    let l = unsafe { libc::dlopen(c"libgio-2.0.so.0".as_ptr(), libc::RTLD_NOW) };
    assert!(!l.is_null());
    let x = X::new(&std::env::args().nth(1).unwrap_or("/tmp/.X11-unix/X0".into())).unwrap_or_else(|e| end(e));
    let connect = g!(l, "g_signal_connect_data", extern "C" fn(P, *const c_char, P, P, P, c_int) -> u64);
    let watch = g!(l, "g_unix_fd_add", extern "C" fn(c_int, c_int, P, P) -> u32);
    let new = g!(l, "g_main_loop_new", extern "C" fn(P, c_int) -> P);
    let run = g!(l, "g_main_loop_run", extern "C" fn(P));
    let all = Box::leak(Box::new(All { x, s: Settings::new(l) }));
    all.put(); // a setting is told of only after it was read once
    let (p, fd) = (all as *mut All, all.x.s.as_raw_fd());
    for (s, _) in &all.s.all {
        connect(*s, c"changed".as_ptr(), changed as extern "C" fn(P, P, *mut All) as P, p as P, std::ptr::null_mut(), 0);
    }
    watch(fd, 1 | 8 | 16, heard as extern "C" fn(c_int, c_int, *mut All) -> c_int as P, p as P); // in, error, end
    heard(0, 0, p); // what came before anybody listened
    run(new(std::ptr::null_mut(), 0))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn s(l: &[(&str, V)]) -> List {
        l.iter().map(|(n, v)| (n.to_string(), v.clone())).collect()
    }
    #[test]
    fn a_list_is_read_as_it_was_written() {
        let l = s(&[("Xft/DPI", V::I(-5)), ("Net/ThemeName", V::S("Prairie".into())), ("Gtk/ColorX", V::C([1, 2, 3, 65535])), ("A", V::S(String::new()))]);
        let b = write(7, &l);
        assert_eq!((b.len() % 4, read(&b)), (0, Some((7, l))));
        for n in 0..b.len() {
            assert!(read(&b[..n]).is_none(), "cut at {n}")
        }
        let mut big = b.clone();
        big[0] = 1;
        assert_eq!(read(&big), None);
        assert_eq!(read(&[0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0, b'a', 0, 0, 0, 0, 0, 0, 0, 255, 255, 255, 255]), None);
    }
    #[test]
    fn the_satellites_scale_stays_and_the_persons_settings_are_added() {
        let theirs = s(&[(DPI, V::I(196608)), (TIMES, V::I(2)), (PLAIN, V::I(98304))]);
        let own = s(&[("Net/ThemeName", V::S("Prairie".into())), ("Gtk/CursorThemeSize", V::I(24))]);
        let l = whole(&theirs, &own, 1.25);
        let is = |l: &List, n: &str| l.iter().find(|x| x.0 == n).map(|x| x.1.clone());
        assert_eq!(is(&l, DPI), Some(V::I(245760)));
        assert_eq!(is(&l, PLAIN), Some(V::I(122880)));
        assert_eq!(is(&l, TIMES), Some(V::I(2)));
        assert_eq!(is(&l, "Gtk/CursorThemeSize"), Some(V::I(48)));
        // once more changes nothing, and another size of text counts from what the satellite said
        assert_eq!(whole(&l, &own, 1.25), l);
        assert_eq!(is(&whole(&l, &own, 1.0), DPI), Some(V::I(196608)));
        // the satellite writes its own list again
        assert_eq!(whole(&theirs, &own, 1.25), l);
    }
    #[test]
    fn letters_are_drawn_as_the_person_wants() {
        let f = |a: &str, h: &str| told(vec![("font-antialiasing", "", V::S(a.into())), ("font-hinting", "", V::S(h.into())), ("font-rgba-order", "", V::S("bgr".into()))]);
        let is = |l: List, n: &str| l.into_iter().find(|x| x.0 == n).unwrap().1;
        assert_eq!(is(f("grayscale", "slight"), "Xft/RGBA"), V::S("none".into()));
        assert_eq!(is(f("rgba", "slight"), "Xft/RGBA"), V::S("bgr".into()));
        assert_eq!(is(f("none", "none"), "Xft/Antialias"), V::I(0));
        assert_eq!(is(f("none", "slight"), "Xft/HintStyle"), V::S("hintslight".into()));
        assert_eq!(told(vec![("button-layout", "Gtk/DecorationLayout", V::S("appmenu:close".into()))]).pop(), Some(("Gtk/DecorationLayout".into(), V::S("menu:close".into()))));
    }
}
