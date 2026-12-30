//! What a desktop that is not on the screen yet would show: asked of the desktop itself (see `eye` in hidden.rs) and read with the person's own rights.
use crate::gl::{Gl, Plane, AR24, XR24};
use crate::wire::Conn;
use std::collections::BTreeMap;
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::time::Instant;

pub struct Shot {
    pub crtc: u32,
    pub w: u32,
    pub h: u32,
    pub data: Vec<u8>,
}
/// The ways to draw here, made ready before they are needed. A test machine without a card has none and its pictures are plain memory.
pub fn cards() -> Vec<Gl> {
    let mut l: Vec<_> = std::fs::read_dir("/dev/dri").into_iter().flatten().flatten().map(|e| e.path()).collect();
    l.retain(|p| p.file_name().unwrap().to_string_lossy().starts_with("renderD"));
    l.sort();
    l.iter().filter_map(|p| Gl::open(std::fs::File::options().read(true).write(true).open(p).ok()?.into()).ok()).collect()
}
fn plain(p: &Plane) -> Option<Vec<u8>> {
    let n = (p.offsets[0] + p.pitches[0] * p.h) as usize;
    let a = unsafe { libc::mmap(std::ptr::null_mut(), n, libc::PROT_READ, libc::MAP_SHARED, p.fds[0].as_raw_fd(), 0) };
    if a as isize == -1 {
        return None;
    }
    let s = unsafe { std::slice::from_raw_parts(a as *const u8, n) };
    let mut v = Vec::with_capacity((p.w * p.h * 4) as usize);
    for y in 0..p.h {
        let o = (p.offsets[0] + y * p.pitches[0]) as usize;
        v.extend_from_slice(&s[o..o + p.w as usize * 4])
    }
    unsafe { libc::munmap(a, n) };
    Some(v)
}
pub fn look(sock: &str, cards: &[Gl]) -> Result<Vec<Shot>, String> {
    let mut c = Conn::new(OwnedFd::from(UnixStream::connect(sock).map_err(|e| e.to_string())?));
    let t = Instant::now();
    while !c.eof {
        let left = 500 - t.elapsed().as_millis() as i32;
        let mut p = libc::pollfd { fd: c.raw(), events: libc::POLLIN, revents: 0 };
        if left <= 0 || unsafe { libc::poll(&mut p, 1, left) } < 0 {
            return Err("the desktop does not answer".into());
        }
        c.read()
    }
    let told = t.elapsed().as_millis();
    let text = String::from_utf8_lossy(&c.inb.drain(..).collect::<Vec<_>>()).to_string();
    let mut on: BTreeMap<u32, Vec<(i64, Plane)>> = BTreeMap::new();
    for l in text.lines().filter(|l| !l.is_empty()) {
        let w: Vec<&str> = l.split(' ').collect();
        let n = |k: usize| w.get(k).and_then(|x| x.parse::<i64>().ok()).unwrap_or(0);
        let four = |k: usize| [n(k) as u32, n(k + 1) as u32, n(k + 2) as u32, n(k + 3) as u32];
        let fds: Vec<OwnedFd> = (0..n(22)).filter_map(|_| c.infd.pop_front()).collect();
        if w.len() != 23 || fds.is_empty() || fds.len() != n(22) as usize {
            return Err("a picture without its memory".into());
        }
        // drawing that is still under way is waited for
        for f in &fds {
            let mut p = libc::pollfd { fd: f.as_raw_fd(), events: libc::POLLIN, revents: 0 };
            unsafe { libc::poll(&mut p, 1, 100) };
        }
        let q = |k: usize| n(k) as f32 / 65536.;
        let p = Plane {
            w: n(2) as u32,
            h: n(3) as u32,
            format: n(4) as u32,
            modifier: w[5].parse().ok(),
            fds,
            pitches: four(6),
            offsets: four(10),
            src: [q(14), q(15), q(16), q(17)],
            at: [n(18) as f32, n(19) as f32, n(20) as f32, n(21) as f32],
        };
        on.entry(n(0) as u32).or_default().push((n(1), p))
    }
    let mut v = vec![];
    for (crtc, mut l) in on {
        l.sort_by_key(|p| p.0);
        let l: Vec<Plane> = l.into_iter().map(|p| p.1).collect();
        let (w, h) = l.iter().fold((0, 0), |m, p| (m.0.max((p.at[0] + p.at[2]) as u32), m.1.max((p.at[1] + p.at[3]) as u32)));
        if w == 0 || h == 0 || w > 16384 || h > 16384 {
            continue;
        }
        let p = &l[0];
        let whole = l.len() == 1 && p.w == w && p.h == h && matches!(p.format, XR24 | AR24) && p.modifier.unwrap_or(0) == 0;
        // drawn without a card, the memory is the picture; Mesa's software renderer falls over some of them
        let soft = cards.iter().all(|g| ["llvmpipe", "softpipe", "swrast"].iter().any(|n| g.name().contains(n)));
        let own = if whole && soft { plain(p) } else { None };
        let r = own.or_else(|| cards.iter().find_map(|g| g.read(w, h, &l).ok())).or_else(|| if whole { plain(p) } else { None });
        match r {
            Some(data) => v.push(Shot { crtc, w, h, data }),
            None => eprintln!(
                "screen {crtc}: a picture of a kind this program can't read ({} planes, {:x}, {:?})",
                l.len(),
                p.format,
                p.modifier
            ),
        }
    }
    let ms = t.elapsed().as_millis();
    if ms > 250 {
        eprintln!("the picture took {ms} ms, {told} of them to be told: {}", text.trim())
    }
    Ok(v)
}
