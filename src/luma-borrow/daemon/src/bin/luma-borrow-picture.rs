// SPDX-License-Identifier: Apache-2.0
//! The picture of a window in the hand: a PNG another computer sent, as RGBA for the Shell. Reads all of stdin, writes
//! width and height (u32, little endian) and the pixels. Before the first byte is read the process gives up everything
//! but reading, writing and ending (seccomp strict), so all its memory is there before.
use std::alloc::{GlobalAlloc, Layout};
use std::io::{Read, Write};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

const SIDE: u32 = luma_borrow_proto::MAX_PICTURE_SIDE;
const INPUT: usize = luma_borrow_proto::MAX_PICTURE as usize;
/// Input, pixels and what the decoder needs. Only what is touched is taken.
const ARENA: usize = INPUT + (SIDE * SIDE * 4) as usize + 32 * 1024 * 1024;

/// One block of memory, taken once. Nothing is given back except the newest piece.
struct Arena { at: AtomicUsize, used: AtomicUsize }
#[global_allocator]
static MEMORY: Arena = Arena { at: AtomicUsize::new(0), used: AtomicUsize::new(0) };

// SAFETY: one thread; pieces don't overlap and stay inside the block.
unsafe impl GlobalAlloc for Arena {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        if self.at.load(Relaxed) == 0 {
            let p = libc::mmap(null_mut(), ARENA, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_PRIVATE | libc::MAP_ANONYMOUS | libc::MAP_NORESERVE, -1, 0);
            if p == libc::MAP_FAILED { return null_mut(); }
            self.at.store(p as usize, Relaxed);
        }
        let base = self.at.load(Relaxed);
        let start = (base + self.used.load(Relaxed)).next_multiple_of(l.align()) - base;
        match start.checked_add(l.size()) { Some(end) if end <= ARENA => { self.used.store(end, Relaxed); (base + start) as *mut u8 } _ => null_mut() }
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        let start = p as usize - self.at.load(Relaxed);
        if start + l.size() == self.used.load(Relaxed) { self.used.store(start, Relaxed); }
    }
    // New memory is zero, but a piece that was given back isn't.
    unsafe fn alloc_zeroed(&self, l: Layout) -> *mut u8 { let p = self.alloc(l); if !p.is_null() { p.write_bytes(0, l.size()); } p }
}

fn end(code: i32) -> ! {
    // SAFETY: the only way to end that is left: exit_group isn't allowed any more.
    unsafe { libc::syscall(libc::SYS_exit, code); }
    unreachable!()
}

fn decode(data: &[u8], out: &mut Vec<u8>) -> Option<(u32, u32)> {
    let mut d = png::Decoder::new_with_limits(std::io::Cursor::new(data), png::Limits { bytes: 16 * 1024 * 1024 });
    d.set_transformations(png::Transformations::normalize_to_color8() | png::Transformations::ALPHA);
    let mut r = d.read_info().ok()?;
    let (w, h) = (r.info().width, r.info().height);
    if w > SIDE || h > SIDE || r.output_color_type() != (png::ColorType::Rgba, png::BitDepth::Eight) { return None; }
    out.resize(8 + w as usize * h as usize * 4, 0);
    r.next_frame(&mut out[8..]).ok()?;
    Some((w, h))
}

fn main() {
    let mut data = Vec::with_capacity(INPUT);
    let mut out = Vec::with_capacity(8 + (SIDE * SIDE * 4) as usize);
    let (mut stdin, mut stdout) = (std::io::stdin().lock(), std::io::stdout().lock());
    // SAFETY: plain calls.
    if unsafe { libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 || libc::prctl(libc::PR_SET_SECCOMP, libc::SECCOMP_MODE_STRICT) != 0 } { std::process::exit(3); }
    let mut piece = [0; 64 * 1024];
    loop {
        match stdin.read(&mut piece) { Ok(0) => break, Ok(n) if data.len() + n <= INPUT => data.extend_from_slice(&piece[..n]), _ => end(1) }
    }
    let Some((w, h)) = decode(&data, &mut out) else { end(1) };
    out[..4].copy_from_slice(&w.to_le_bytes());
    out[4..8].copy_from_slice(&h.to_le_bytes());
    end(if stdout.write_all(&out).and_then(|()| stdout.flush()).is_ok() { 0 } else { 1 })
}
