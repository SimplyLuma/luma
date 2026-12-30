// SPDX-License-Identifier: Apache-2.0
//! The encoder of `luma-borrow-pixels.h` for luma-borrowd. One for each surface. There is no decoder here:
//! pictures are decoded in luma-borrow-view only.
//!
//! For each frame: `encode`, send `Coded::data` on a new 'p' stream and reset the older ones that are not
//! done. For each `FrameShown`: `shown`. When a surface rests for 150 ms and `inexact`: `refine`.

use std::{ffi::c_int, ffi::c_void, fmt, ptr, slice};

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Rect { pub x: i32, pub y: i32, pub width: i32, pub height: i32 }

#[repr(C)]
struct Options { threads: c_int, max_waiting: c_int }

#[repr(C)]
struct RawPicture {
    frame: u32, pixels: *const c_void, width: c_int, height: c_int, stride: c_int, opaque: bool,
    damage: *const Rect, n_damage: u32, budget: usize, quality: c_int,
}

#[repr(C)]
struct RawCoded {
    data: *const u8, length: usize, frame: u32, base: u32, inexact: bool,
    photo_blocks: u32, moved_blocks: u32, new_blocks: u32,
}

#[repr(C)]
struct RawEncoder { _private: [u8; 0] }

extern "C" {
    fn lbp_encoder_new(o: *const Options) -> *mut RawEncoder;
    fn lbp_encoder_free(e: *mut RawEncoder);
    fn lbp_encoder_encode(e: *mut RawEncoder, p: *const RawPicture, out: *mut RawCoded) -> c_int;
    fn lbp_encoder_shown(e: *mut RawEncoder, frame: u32);
    fn lbp_encoder_dropped(e: *mut RawEncoder, frame: u32);
    fn lbp_encoder_restart(e: *mut RawEncoder);
    fn lbp_encoder_inexact(e: *const RawEncoder) -> bool;
}

/// Pixels of a buffer: B G R A premultiplied, 4 bytes each.
pub struct Picture<'a> {
    pub pixels: &'a [u8],
    pub width: i32,
    pub height: i32,
    pub stride: i32,
    /// DRM XR24: the alpha byte means nothing.
    pub opaque: bool,
    /// Since the picture before this one; None: everything.
    pub damage: Option<&'a [Rect]>,
}

pub struct Coded<'a> {
    /// Empty: nothing changed. Send nothing and name the older `frame` in WindowState.
    pub data: &'a [u8],
    pub frame: u32,
    pub base: u32,
    pub inexact: bool,
    pub photo_blocks: u32,
    pub moved_blocks: u32,
    pub new_blocks: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Error(pub i32);
impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result { write!(f, "pixel encoder: {}", self.0) }
}
impl std::error::Error for Error {}

pub struct Encoder(ptr::NonNull<RawEncoder>);
// The C side has no thread of its own that outlives a call, and no thread-local state.
unsafe impl Send for Encoder {}

impl Encoder {
    /// `threads` 0: half of the CPUs, at most 4. `waiting` 0: 8 frames may wait for `shown`.
    pub fn new(threads: i32, waiting: i32) -> Result<Self, Error> {
        let e = unsafe { lbp_encoder_new(&Options { threads, max_waiting: waiting }) };
        ptr::NonNull::new(e).map(Encoder).ok_or(Error(-1))
    }

    /// `budget` 0: everything exact. Else photos may be lossy when the frame would need more bytes.
    pub fn encode(&mut self, frame: u32, p: &Picture, budget: usize) -> Result<Coded<'_>, Error> {
        let rows = (p.stride as i64).checked_mul(p.height as i64).unwrap_or(-1);
        if p.stride < 0 || rows < 0 || (p.pixels.len() as i64) < rows {
            return Err(Error(-2));
        }
        self.run(&RawPicture {
            frame, pixels: p.pixels.as_ptr().cast(), width: p.width, height: p.height, stride: p.stride, opaque: p.opaque,
            damage: p.damage.map_or(ptr::null(), |d| if d.is_empty() { ptr::NonNull::dangling().as_ptr() } else { d.as_ptr() }),
            n_damage: p.damage.map_or(0, |d| d.len() as u32), budget, quality: 0,
        })
    }

    /// The same picture again: about `budget` bytes of what is lossy become exact.
    pub fn refine(&mut self, frame: u32, budget: usize) -> Result<Coded<'_>, Error> {
        self.run(&RawPicture {
            frame, pixels: ptr::null(), width: 0, height: 0, stride: 0, opaque: false, damage: ptr::null(), n_damage: 0,
            budget, quality: 0,
        })
    }

    fn run(&mut self, p: &RawPicture) -> Result<Coded<'_>, Error> {
        let mut out = RawCoded { data: ptr::null(), length: 0, frame: 0, base: 0, inexact: false, photo_blocks: 0, moved_blocks: 0, new_blocks: 0 };
        match unsafe { lbp_encoder_encode(self.0.as_ptr(), p, &mut out) } {
            0 => Ok(Coded {
                data: if out.length == 0 { &[] } else { unsafe { slice::from_raw_parts(out.data, out.length) } },
                frame: out.frame, base: out.base, inexact: out.inexact,
                photo_blocks: out.photo_blocks, moved_blocks: out.moved_blocks, new_blocks: out.new_blocks,
            }),
            e => Err(Error(e)),
        }
    }

    pub fn shown(&mut self, frame: u32) { unsafe { lbp_encoder_shown(self.0.as_ptr(), frame) } }
    /// Its stream was reset, or it was never sent.
    pub fn dropped(&mut self, frame: u32) { unsafe { lbp_encoder_dropped(self.0.as_ptr(), frame) } }
    /// Refresh, or a new viewer.
    pub fn restart(&mut self) { unsafe { lbp_encoder_restart(self.0.as_ptr()) } }
    pub fn inexact(&self) -> bool { unsafe { lbp_encoder_inexact(self.0.as_ptr()) } }
}

impl Drop for Encoder {
    fn drop(&mut self) { unsafe { lbp_encoder_free(self.0.as_ptr()) } }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frames() {
        let (w, h) = (300, 200);
        let mut px = vec![0xffu8; w * h * 4];
        let mut e = Encoder::new(2, 0).unwrap();
        let picture = |px: &[u8], damage: Option<&[Rect]>, e: &mut Encoder, frame| {
            let c = e.encode(frame, &Picture { pixels: px, width: w as i32, height: h as i32, stride: w as i32 * 4, opaque: false, damage }, 0).unwrap();
            (c.data.len(), c.frame, c.base)
        };
        assert_eq!(picture(&px, None, &mut e, 1).2, 0);
        e.shown(1);
        assert_eq!(picture(&px, Some(&[]), &mut e, 2), (0, 1, 1));
        px[4 * (50 * w + 20)] = 3;
        let (n, frame, base) = picture(&px, Some(&[Rect { x: 20, y: 50, width: 1, height: 1 }]), &mut e, 3);
        assert!(n > 0 && n < 100 && frame == 3 && base == 1);
        assert!(!e.inexact());
        assert_eq!(e.encode(4, &Picture { pixels: &px[..9], width: 300, height: 200, stride: 1200, opaque: false, damage: None }, 0).err(), Some(Error(-2)));
    }
}
