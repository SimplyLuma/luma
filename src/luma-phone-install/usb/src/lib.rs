// SPDX-License-Identifier: Apache-2.0
//! USB through the operating system.
//!
//! macOS needs nothing else: no driver of the system claims a fastboot
//! interface, so an ordinary program may, without a password or a profile.
//! A Mac may ask once whether the accessory is allowed to connect. Its "reset"
//! makes the phone leave the bus for a moment and come back as a new device.

use luma_phone_wire::{Seen, Usb, UsbError};
use nusb::transfer::{Buffer, Bulk, Direction, In, Out, TransferError};
use nusb::{DeviceInfo, Endpoint, MaybeFuture};
use std::cell::RefCell;
use std::time::{Duration, Instant};

/// 1 MiB at a time, four on their way: full speed on every system, and far
/// below Linux's 16 MiB for all transfers together.
const PIECE: usize = 1 << 20;
const IN_FLIGHT: usize = 4;
const ANSWER: usize = 4096;

#[derive(Default)]
pub struct NativeUsb(RefCell<Option<Open>>);

struct Open {
    out: Endpoint<Bulk, Out>,
    inp: Endpoint<Bulk, In>,
}

fn interface(d: &DeviceInfo) -> Option<u8> {
    d.interfaces().find(|i| (i.class(), i.subclass(), i.protocol()) == (0xff, 0x42, 0x03)).map(|i| i.interface_number())
}

fn from_nusb(e: nusb::Error) -> UsbError {
    use nusb::ErrorKind::*;
    match e.kind() {
        Disconnected | NotFound => UsbError::Gone,
        PermissionDenied | Busy => UsbError::Denied(e.to_string()),
        _ => UsbError::Other(e.to_string()),
    }
}

fn from_transfer(e: TransferError) -> UsbError {
    match e {
        TransferError::Disconnected => UsbError::Gone,
        TransferError::Cancelled => UsbError::Timeout,
        e => UsbError::Other(e.to_string()),
    }
}

fn fastboot_devices() -> Result<Vec<DeviceInfo>, UsbError> {
    let all = nusb::list_devices().wait().map_err(from_nusb)?;
    Ok(all
        .filter(|d| interface(d).is_some())
        // A test build never talks to a real phone.
        .filter(|d| !cfg!(feature = "testing") || d.serial_number().is_some_and(|s| s.starts_with("PRETEND")))
        .collect())
}

impl NativeUsb {
    fn with<T>(&self, f: impl FnOnce(&mut Open) -> Result<T, UsbError>) -> Result<T, UsbError> {
        f(self.0.borrow_mut().as_mut().ok_or(UsbError::Other("not open".into()))?)
    }
}

impl Usb for NativeUsb {
    type Bytes = Vec<u8>;

    async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
        Ok(fastboot_devices()?.iter().map(|d| Seen { id: format!("{:?}", d.id()), serial: d.serial_number().map(Into::into) }).collect())
    }

    async fn open(&self, id: &str, reset: bool) -> Result<(), UsbError> {
        self.0.take();
        let info = fastboot_devices()?.into_iter().find(|d| format!("{:?}", d.id()) == id).ok_or(UsbError::Gone)?;
        let number = interface(&info).ok_or(UsbError::Gone)?;
        let mut device = info.open().wait().map_err(from_nusb)?;
        if reset {
            // Not possible everywhere; opening anew then has to do.
            let _ = device.reset().wait();
            drop(device);
            let end = Instant::now() + Duration::from_secs(5);
            let info = loop {
                std::thread::sleep(Duration::from_millis(500));
                match fastboot_devices()?.into_iter().find(|d| d.serial_number() == info.serial_number()) {
                    Some(info) => break info,
                    None if Instant::now() > end => return Err(UsbError::Gone),
                    None => (),
                }
            };
            device = info.open().wait().map_err(from_nusb)?;
        }
        let interface = device.detach_and_claim_interface(number).wait().map_err(from_nusb)?;
        let (mut o, mut i) = (None, None);
        for e in interface.descriptor().ok_or(UsbError::Gone)?.endpoints() {
            match e.direction() {
                Direction::Out => o = o.or(Some(e.address())),
                Direction::In => i = i.or(Some(e.address())),
            }
        }
        let (Some(o), Some(i)) = (o, i) else { return Err(UsbError::Other("no endpoints".into())) };
        let out = interface.endpoint::<Bulk, Out>(o).map_err(from_nusb)?;
        let inp = interface.endpoint::<Bulk, In>(i).map_err(from_nusb)?;
        *self.0.borrow_mut() = Some(Open { out, inp });
        Ok(())
    }

    async fn close(&self) {
        self.0.take();
    }

    async fn send(&self, data: &[u8], limit: Duration) -> Result<(), UsbError> {
        self.with(|o| o.out.transfer_blocking(Buffer::from(data.to_vec()), limit).status.map_err(from_transfer))
    }

    async fn send_bytes(&self, data: &Vec<u8>, limit: Duration) -> Result<(), UsbError> {
        self.with(|o| {
            let end = Instant::now() + limit;
            let mut parts = data.chunks(PIECE);
            let mut done = Ok(());
            loop {
                while done.is_ok() && o.out.pending() < IN_FLIGHT {
                    let Some(p) = parts.next() else { break };
                    o.out.submit(Buffer::from(p));
                }
                if o.out.pending() == 0 {
                    return done;
                }
                let left = end.saturating_duration_since(Instant::now());
                match o.out.wait_next_complete(left) {
                    Some(c) => {
                        if let Err(e) = c.status {
                            o.out.cancel_all();
                            done = done.and(Err(from_transfer(e)));
                        }
                    }
                    None => {
                        o.out.cancel_all();
                        done = Err(UsbError::Timeout);
                        if o.out.wait_next_complete(Duration::from_secs(2)).is_none() {
                            return done;
                        }
                    }
                }
            }
        })
    }

    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError> {
        self.with(|o| {
            let c = o.inp.transfer_blocking(Buffer::new(ANSWER), limit);
            c.status.map_err(from_transfer)?;
            Ok(c.buffer[..c.actual_len].to_vec())
        })
    }
}
