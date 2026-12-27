// SPDX-License-Identifier: Apache-2.0
//! The pretend phone on a cable that isn't there.

use crate::auto::{Helpful, phone, troubles};
use crate::phone::{Gone, Phone};
use luma_phone_wire::{Seen, Usb, UsbError};
use std::cell::RefCell;
use std::time::{Duration, Instant};

pub struct PretendUsb {
    inner: RefCell<(Phone, Helpful)>,
    start: Instant,
}

impl PretendUsb {
    pub fn new(kind: &str, trouble: &str, storage: usize) -> Result<PretendUsb, String> {
        let mut p = phone(kind, storage)?;
        troubles(&mut p, trouble)?;
        Ok(PretendUsb { inner: RefCell::new((p, Helpful::default())), start: Instant::now() })
    }

    /// The phone as it is now.
    pub fn look<T>(&self, f: impl FnOnce(&mut Phone) -> T) -> T {
        f(&mut self.inner.borrow_mut().0)
    }

    fn with<T>(&self, f: impl FnOnce(&mut Phone) -> Result<T, Gone>) -> Result<T, UsbError> {
        let mut i = self.inner.borrow_mut();
        let (p, h) = &mut *i;
        h.look(p, self.start.elapsed().as_millis() as u64);
        f(p).map_err(|_| UsbError::Gone)
    }
}

impl Usb for PretendUsb {
    type Bytes = Vec<u8>;

    async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
        self.with(|p| Ok(p.on_bus().then(|| Seen { id: "pretend".into(), serial: Some(p.serial.clone()) }).into_iter().collect()))
    }

    async fn open(&self, _: &str, reset: bool) -> Result<(), UsbError> {
        self.with(|p| {
            if !p.on_bus() {
                return Err(Gone);
            }
            if reset {
                p.fresh_connection();
            }
            Ok(())
        })
    }

    async fn close(&self) {}

    async fn send(&self, data: &[u8], _: Duration) -> Result<(), UsbError> {
        self.with(|p| p.send(data))
    }

    async fn send_bytes(&self, data: &Vec<u8>, _: Duration) -> Result<(), UsbError> {
        data.chunks(1 << 20).try_for_each(|d| self.with(|p| p.send(d)))
    }

    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError> {
        let end = Instant::now() + limit;
        loop {
            if let Some(a) = self.with(|p| p.receive())? {
                return Ok(a);
            }
            if Instant::now() > end {
                return Err(UsbError::Timeout);
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}
