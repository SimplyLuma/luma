//! Wayland's side of a piece: surfaces filled from plain memory, at the monitor's own scale.
pub use {wayland_client, wayland_protocols, wayland_protocols_wlr};

use crate::paint::Canvas;
use std::os::fd::{AsFd, AsRawFd, FromRawFd, OwnedFd};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use wayland_client::protocol::{wl_buffer::WlBuffer, wl_shm::{Format, WlShm}, wl_shm_pool::WlShmPool, wl_surface::WlSurface};
use wayland_client::{Dispatch, QueueHandle};
use wayland_protocols::wp::viewporter::client::wp_viewport::WpViewport;

/// A buffer's user data: true while the compositor may still read it.
pub type Busy = Arc<AtomicBool>;

struct Buffer {
    buffer: WlBuffer,
    busy: Busy,
    at: *mut u32,
    w: usize,
    h: usize,
}

impl Buffer {
    fn new<D>(shm: &WlShm, qh: &QueueHandle<D>, w: usize, h: usize) -> Option<Buffer>
    where
        D: Dispatch<WlShmPool, ()> + Dispatch<WlBuffer, Busy> + 'static,
    {
        let bytes = w * h * 4;
        unsafe {
            let fd = libc::memfd_create(c"luma-piece".as_ptr(), libc::MFD_CLOEXEC);
            if fd < 0 {
                return None;
            }
            let fd = OwnedFd::from_raw_fd(fd);
            if libc::ftruncate(fd.as_raw_fd(), bytes as i64) != 0 {
                return None;
            }
            let at = libc::mmap(std::ptr::null_mut(), bytes, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, fd.as_raw_fd(), 0);
            if at == libc::MAP_FAILED {
                return None;
            }
            let busy = Busy::default();
            let pool = shm.create_pool(fd.as_fd(), bytes as i32, qh, ());
            let buffer = pool.create_buffer(0, w as i32, h as i32, w as i32 * 4, Format::Argb8888, qh, busy.clone());
            pool.destroy();
            Some(Buffer { buffer, busy, at: at.cast(), w, h })
        }
    }
}

impl Drop for Buffer {
    fn drop(&mut self) {
        self.buffer.destroy();
        unsafe { libc::munmap(self.at.cast(), self.w * self.h * 4) };
    }
}

/// A surface and the memory behind it. Memory the compositor has given back is kept only for
/// a sheet that is drawn again and again (`lasting`).
pub struct Sheet {
    pub surface: WlSurface,
    viewport: Option<WpViewport>,
    buffers: Vec<Buffer>,
    lasting: bool,
}

impl Sheet {
    pub fn new(surface: WlSurface, viewport: Option<WpViewport>, lasting: bool) -> Sheet {
        Sheet { surface, viewport, buffers: vec![], lasting }
    }

    /// Gives back what is no longer read.
    pub fn tidy(&mut self) {
        if !self.lasting {
            self.buffers.retain(|b| b.busy.load(Ordering::Relaxed));
        }
    }

    pub fn free(&mut self) {
        self.buffers.retain(|b| b.busy.load(Ordering::Relaxed));
    }

    /// Draws and attaches; the caller commits. `size`: logical; `damage`: in real pixels, else all.
    pub fn draw<D>(&mut self, shm: &WlShm, qh: &QueueHandle<D>, size: (i32, i32), k: f32, damage: Option<[i32; 4]>, draw: impl FnOnce(&mut Canvas)) -> bool
    where
        D: Dispatch<WlShmPool, ()> + Dispatch<WlBuffer, Busy> + 'static,
    {
        let (w, h) = (((size.0 as f32 * k).round() as usize).max(1), ((size.1 as f32 * k).round() as usize).max(1));
        self.buffers.retain(|b| b.busy.load(Ordering::Relaxed) || (b.w, b.h) == (w, h));
        let i = match self.buffers.iter().position(|b| !b.busy.load(Ordering::Relaxed)) {
            Some(i) => i,
            None => {
                let Some(b) = Buffer::new(shm, qh, w, h) else { return false };
                self.buffers.push(b);
                self.buffers.len() - 1
            }
        };
        let b = &self.buffers[i];
        draw(&mut Canvas { px: unsafe { std::slice::from_raw_parts_mut(b.at, w * h) }, w, h });
        b.busy.store(true, Ordering::Relaxed);
        self.surface.attach(Some(&b.buffer), 0, 0);
        if let Some(v) = &self.viewport {
            v.set_destination(size.0, size.1);
        }
        let [x, y, dw, dh] = damage.unwrap_or([0, 0, w as i32, h as i32]);
        self.surface.damage_buffer(x, y, dw, dh);
        true
    }

    pub fn hide(&mut self) {
        self.surface.attach(None, 0, 0);
        self.surface.commit();
    }
}

/// Is there something to read, within `ms`?
pub fn ready(fd: i32, ms: i32) -> bool {
    let mut on = libc::pollfd { fd, events: libc::POLLIN, revents: 0 };
    unsafe { libc::poll(&mut on, 1, ms) > 0 }
}

/// Waits for the compositor, the shell, or the next moment something is due. True: the shell spoke.
pub fn wait(wayland: i32, until: Option<f64>) -> (bool, bool) {
    let left = until.map_or(-1, |t| (t - crate::motion::now_ms()).max(0.).ceil() as i32);
    let mut on = [libc::pollfd { fd: wayland, events: libc::POLLIN, revents: 0 }, libc::pollfd { fd: 0, events: libc::POLLIN, revents: 0 }];
    unsafe { libc::poll(on.as_mut_ptr(), 2, left) };
    (on[0].revents != 0, on[1].revents != 0)
}
