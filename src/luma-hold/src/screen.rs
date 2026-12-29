//! What the screens show right now, read from the kernel: every screen with all its planes (the pointer left out), whatever order the card keeps them in.
use crate::gl::{Gl, Plane, AR24, XR24};
use std::collections::BTreeMap;
use std::fs::File;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
fn io<T>(f: &File, nr: u64, v: &mut T) -> bool {
    let c = (3u64 << 30) | ((std::mem::size_of::<T>() as u64) << 16) | (0x64 << 8) | nr;
    unsafe { libc::ioctl(f.as_raw_fd(), c as _, v as *mut T) == 0 }
}
fn driver(f: &File) -> String {
    #[repr(C)]
    struct V {
        v: [i32; 3],
        n: usize,
        name: *mut u8,
        dn: usize,
        date: *mut u8,
        pn: usize,
        desc: *mut u8,
    }
    let mut b = [0u8; 32];
    let z = std::ptr::null_mut();
    let mut v = V { v: [0; 3], n: 31, name: b.as_mut_ptr(), dn: 0, date: z, pn: 0, desc: z };
    io(f, 0x00, &mut v);
    String::from_utf8_lossy(&b).trim_end_matches('\0').into()
}
fn props(f: &File, id: u32, kind: u32) -> BTreeMap<String, u64> {
    #[repr(C)]
    struct L {
        p: u64,
        v: u64,
        n: u32,
        id: u32,
        kind: u32,
    }
    #[repr(C)]
    struct One {
        v: u64,
        e: u64,
        id: u32,
        flags: u32,
        name: [u8; 32],
        nv: u32,
        ne: u32,
    }
    let (mut p, mut v) = ([0u32; 128], [0u64; 128]);
    let mut l = L { p: p.as_mut_ptr() as u64, v: v.as_mut_ptr() as u64, n: 128, id, kind };
    if !io(f, 0xB9, &mut l) {
        return BTreeMap::new();
    }
    (0..l.n.min(128) as usize)
        .filter_map(|k| {
            let mut o = One { v: 0, e: 0, id: p[k], flags: 0, name: [0; 32], nv: 0, ne: 0 };
            io(f, 0xAA, &mut o).then(|| (String::from_utf8_lossy(&o.name).trim_end_matches('\0').to_string(), v[k]))
        })
        .collect()
}
struct Fb {
    p: Plane,
    handles: Vec<u32>,
}
fn picture(f: &File, fb: u32) -> Result<Fb, String> {
    #[repr(C)]
    #[derive(Default)]
    struct Fb2 {
        id: u32,
        w: u32,
        h: u32,
        format: u32,
        flags: u32,
        handles: [u32; 4],
        pitches: [u32; 4],
        offsets: [u32; 4],
        modifier: [u64; 4],
    }
    #[repr(C)]
    struct Prime {
        handle: u32,
        flags: u32,
        fd: i32,
    }
    let mut q = Fb2 { id: fb, ..Default::default() };
    if !io(f, 0xCE, &mut q) {
        #[repr(C)]
        #[derive(Default)]
        struct Old {
            id: u32,
            w: u32,
            h: u32,
            pitch: u32,
            bpp: u32,
            depth: u32,
            handle: u32,
        } // an old driver
        let mut b = Old { id: fb, ..Default::default() };
        if !io(f, 0xAD, &mut b) || b.bpp != 32 {
            return Err(format!("picture {fb}: {}", std::io::Error::last_os_error()));
        }
        q = Fb2 { w: b.w, h: b.h, format: XR24, handles: [b.handle, 0, 0, 0], pitches: [b.pitch, 0, 0, 0], ..Default::default() }
    }
    let handles: Vec<u32> = q.handles.iter().copied().filter(|h| *h != 0).collect();
    if handles.is_empty() {
        return Err("no right to the picture".into());
    }
    let mut fds = vec![];
    for h in &handles {
        let mut p = Prime { handle: *h, flags: libc::O_CLOEXEC as u32, fd: -1 };
        if !io(f, 0x2D, &mut p) {
            return Err("the picture can't be handed on".into());
        }
        fds.push(unsafe { OwnedFd::from_raw_fd(p.fd) })
    }
    Ok(Fb {
        p: Plane {
            format: q.format,
            w: q.w,
            h: q.h,
            modifier: (q.flags & 2 != 0).then_some(q.modifier[0]),
            fds,
            offsets: q.offsets,
            pitches: q.pitches,
            src: [0., 0., q.w as f32, q.h as f32],
            at: [0., 0., q.w as f32, q.h as f32],
        },
        handles,
    })
}
/// A picture in plain memory, line by line.
fn plain(f: &File, b: &Fb) -> Result<Vec<u8>, String> {
    #[repr(C)]
    #[derive(Default)]
    struct Map {
        h: u32,
        pad: u32,
        off: u64,
    }
    let p = &b.p;
    let mut m = Map { h: b.handles[0], ..Default::default() };
    if !io(f, 0xB3, &mut m) {
        return Err("not a plain picture".into());
    }
    let n = (p.pitches[0] * p.h) as usize;
    let a = unsafe { libc::mmap(std::ptr::null_mut(), n, libc::PROT_READ, libc::MAP_SHARED, f.as_raw_fd(), m.off as i64) };
    if a as isize == -1 {
        return Err("map".into());
    }
    let s = unsafe { std::slice::from_raw_parts(a as *const u8, n) };
    let mut v = Vec::with_capacity((p.w * p.h * 4) as usize);
    for y in 0..p.h {
        let o = (y * p.pitches[0]) as usize;
        v.extend_from_slice(&s[o..o + p.w as usize * 4])
    }
    unsafe { libc::munmap(a, n) };
    Ok(v)
}
const KINDS: [&str; 21] = [
    "Unknown",
    "VGA",
    "DVI-I",
    "DVI-D",
    "DVI-A",
    "Composite",
    "SVIDEO",
    "LVDS",
    "Component",
    "DIN",
    "DP",
    "HDMI-A",
    "HDMI-B",
    "TV",
    "eDP",
    "Virtual",
    "DSI",
    "DPI",
    "Writeback",
    "SPI",
    "USB",
];
pub struct Shot {
    pub name: String,
    pub w: u32,
    pub h: u32,
    pub data: Vec<u8>,
}
/// One graphics card; what it takes long to get ready is done before it is needed.
pub struct Card {
    f: File,
    plain: bool,
    gl: Option<Gl>,
}
impl Card {
    pub fn all() -> Vec<Card> {
        let mut l: Vec<_> = std::fs::read_dir("/dev/dri")
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.file_name().unwrap().to_string_lossy().starts_with("card"))
            .collect();
        l.sort();
        l.iter()
            .filter_map(|p| {
                let f = File::options().read(true).write(true).open(p).ok()?;
                unsafe { libc::ioctl(f.as_raw_fd(), 0x641F) }; // never the owner of the screen, only a reader
                for c in [2u64, 3] {
                    let mut v = [c, 1];
                    let k = (1u64 << 30) | (16 << 16) | (0x64 << 8) | 0x0D;
                    unsafe { libc::ioctl(f.as_raw_fd(), k as _, v.as_mut_ptr()) };
                }
                let d = driver(&f);
                let plain = d.starts_with("virtio")
                    || ["simpledrm", "vkms", "evdi", "udl", "bochs-drm", "cirrus", "ast", "mgag200"].contains(&d.as_str());
                let gl = if plain {
                    None
                } else {
                    match f.try_clone().map_err(|e| e.to_string()).and_then(|x| Gl::open(x.into())) {
                        Ok(g) => Some(g),
                        Err(e) => {
                            eprintln!("{d}: {e}: no last picture here");
                            None
                        }
                    }
                };
                Some(Card { f, plain, gl })
            })
            .collect()
    }
    /// The screens this card drives, with the name of their connector.
    fn screens(&self) -> Vec<(String, u32, bool)> {
        #[repr(C)]
        #[derive(Default)]
        struct Res {
            fb: u64,
            crtc: u64,
            conn: u64,
            enc: u64,
            nfb: u32,
            ncrtc: u32,
            nconn: u32,
            nenc: u32,
            a: [u32; 4],
        }
        #[repr(C)]
        #[derive(Default)]
        struct Conn {
            enc: u64,
            modes: u64,
            props: u64,
            vals: u64,
            nm: u32,
            np: u32,
            ne: u32,
            now: u32,
            id: u32,
            kind: u32,
            nr: u32,
            there: u32,
            a: [u32; 4],
        }
        let mut ids = [0u32; 64];
        let mut r = Res { conn: ids.as_mut_ptr() as u64, nconn: 64, ..Default::default() };
        if !io(&self.f, 0xA0, &mut r) {
            return vec![];
        }
        let mut v = vec![];
        for id in ids.iter().take(r.nconn.min(64) as usize) {
            let mut mode = [0u8; 68];
            let mut c = Conn { id: *id, nm: 1, modes: mode.as_mut_ptr() as u64, ..Default::default() }; // one mode asked for: otherwise the kernel looks at the cable again, which takes long
            if !io(&self.f, 0xA7, &mut c) || c.now == 0 {
                continue;
            }
            let mut e = [c.now, 0, 0, 0, 0u32];
            if !io(&self.f, 0xA6, &mut e) || e[2] == 0 {
                continue;
            }
            v.push((
                format!("{}-{}", KINDS.get(c.kind as usize).unwrap_or(&"Unknown"), c.nr),
                e[2],
                props(&self.f, *id, 0xc0c0c0c0).get("HDR_OUTPUT_METADATA").copied().unwrap_or(0) != 0,
            ))
        }
        v
    }
    fn planes(&self, crtc: u32) -> Vec<(u32, BTreeMap<String, u64>)> {
        #[repr(C)]
        struct L {
            p: u64,
            n: u32,
        }
        #[repr(C)]
        #[derive(Default)]
        struct P {
            id: u32,
            crtc: u32,
            fb: u32,
            possible: u32,
            gamma: u32,
            nf: u32,
            f: u64,
        }
        let mut ids = [0u32; 128];
        let mut l = L { p: ids.as_mut_ptr() as u64, n: 128 };
        if !io(&self.f, 0xB5, &mut l) {
            return vec![];
        }
        let mut v: Vec<_> = ids
            .iter()
            .take(l.n.min(128) as usize)
            .filter_map(|i| {
                let mut p = P { id: *i, ..Default::default() };
                (io(&self.f, 0xB6, &mut p) && p.crtc == crtc && p.fb != 0).then(|| (p.fb, props(&self.f, *i, 0xeeeeeeee)))
            })
            .filter(|p| p.1.get("type") != Some(&2))
            .collect();
        v.sort_by_key(|p| p.1.get("zpos").copied().unwrap_or((p.1.get("type") != Some(&1)) as u64));
        v
    }
    pub fn read(&self) -> Vec<Shot> {
        let mut v = vec![];
        for (name, crtc, hdr) in self.screens() {
            #[repr(C)]
            #[derive(Default)]
            struct Crtc {
                set: u64,
                n: u32,
                crtc: u32,
                fb: u32,
                x: u32,
                y: u32,
                gamma: u32,
                valid: u32,
                mode: [u32; 17],
            }
            let mut c = Crtc { crtc, ..Default::default() };
            if !io(&self.f, 0xA1, &mut c) || c.valid == 0 {
                continue;
            }
            let (w, h) = (c.mode[1] & 0xffff, c.mode[3] >> 16);
            let (w, h) = if w > 0 && h > 0 { (w, h) } else { continue };
            if hdr {
                eprintln!("{name}: brighter than a plain picture can be (HDR): a cut there");
                continue;
            }
            let mut l = vec![];
            let mut bad = None;
            for (fb, p) in self.planes(crtc) {
                match picture(&self.f, fb) {
                    Ok(mut b) => {
                        let g = |k: &str| p.get(k).copied();
                        if let (Some(sw), Some(cw)) = (g("SRC_W"), g("CRTC_W")) {
                            if sw > 0 && cw > 0 {
                                let q = |k: &str| g(k).unwrap_or(0) as f32 / 65536.;
                                let i = |k: &str| g(k).unwrap_or(0) as i32 as f32;
                                b.p.src = [q("SRC_X"), q("SRC_Y"), q("SRC_W"), q("SRC_H")];
                                b.p.at = [i("CRTC_X"), i("CRTC_Y"), i("CRTC_W"), i("CRTC_H")]
                            }
                        }
                        l.push(b)
                    }
                    Err(e) => bad = Some(e),
                }
            }
            if l.is_empty() && bad.is_none() && c.fb != 0 {
                match picture(&self.f, c.fb) {
                    Ok(b) => l.push(b),
                    Err(e) => bad = Some(e),
                }
            }
            if let Some(e) = bad {
                eprintln!("{name}: {e}");
                continue;
            }
            let whole = |b: &Fb| b.p.w == w && b.p.h == h && b.p.at == [0., 0., w as f32, h as f32];
            let simple = l.len() == 1
                && whole(&l[0])
                && matches!(l[0].p.format, XR24 | AR24)
                && (l[0].p.modifier == Some(0) || self.plain && l[0].p.modifier.is_none());
            let r = match &self.gl {
                Some(g) => {
                    let m: Vec<Plane> = l.into_iter().map(|b| b.p).collect();
                    g.read(w, h, &m)
                }
                None if simple => plain(&self.f, &l[0]),
                None => Err("a picture of a kind this program can't read".into()),
            };
            match r {
                Ok(data) => v.push(Shot { name, w, h, data }),
                Err(e) => eprintln!("{name}: {e}"),
            }
        }
        v
    }
}
