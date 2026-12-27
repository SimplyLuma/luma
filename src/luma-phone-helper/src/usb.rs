// SPDX-License-Identifier: Apache-2.0
//! The USB side: a gadget with one fastboot interface, through configfs and
//! FunctionFS. It shows the bootloader's ids, interface and serial number, so
//! a browser that was allowed to talk to the phone once may go on.

use crate::fastboot::Pipe;
use crate::log;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

const VENDOR: &str = "0x18d1";
const PRODUCT: &str = "0x4ee0";
const GADGETS: &str = "/sys/kernel/config/usb_gadget";
const ENDPOINTS: &str = "/dev/usb-ffs/luma-phone";
const NAME: &str = "luma-phone";

fn descriptors() -> Vec<u8> {
    let interface = [9, 4, 0, 0, 2, 0xff, 0x42, 0x03, 1];
    let endpoint = |address: u8, size: u16| {
        let s = size.to_le_bytes();
        [7, 5, address, 2, s[0], s[1], 0]
    };
    let companion = [6, 0x30, 15, 0, 0, 0];
    let set = |size: u16, companions: bool| {
        let mut out = interface.to_vec();
        for address in [0x81, 0x02] {
            out.extend(endpoint(address, size));
            if companions {
                out.extend(companion);
            }
        }
        out
    };
    // Tells Windows to use its own WinUSB driver.
    let mut windows = vec![0u8];
    windows.extend(35u32.to_le_bytes());
    windows.extend(1u16.to_le_bytes());
    windows.extend(4u16.to_le_bytes());
    windows.extend([1, 0, 0, 1]);
    windows.extend(b"WINUSB\0\0");
    windows.extend([0; 14]);
    let mut body = Vec::new();
    for count in [3u32, 3, 5, 1] {
        body.extend(count.to_le_bytes());
    }
    body.extend(set(64, false));
    body.extend(set(512, false));
    body.extend(set(1024, true));
    body.extend(windows);
    let mut out = Vec::new();
    for word in [3u32, body.len() as u32 + 12, 1 | 2 | 4 | 8] {
        out.extend(word.to_le_bytes());
    }
    out.extend(body);
    out
}

fn strings() -> Vec<u8> {
    let text = b"fastboot\0";
    let mut out = Vec::new();
    for word in [2u32, 16 + 2 + text.len() as u32, 1, 1] {
        out.extend(word.to_le_bytes());
    }
    out.extend(0x0409u16.to_le_bytes());
    out.extend(text);
    out
}

fn at(path: &Path) -> impl FnOnce(io::Error) -> io::Error {
    move |e| io::Error::new(e.kind(), format!("{}: {e}", path.display()))
}

fn put(path: PathBuf, text: &str) -> io::Result<()> {
    fs::write(&path, text).map_err(at(&path))
}

fn folder(path: &Path) -> io::Result<()> {
    fs::create_dir_all(path).map_err(at(path))
}

fn link(to: &Path, path: &Path) -> io::Result<()> {
    if fs::symlink_metadata(path).is_err() {
        std::os::unix::fs::symlink(to, path).map_err(at(path))?;
    }
    Ok(())
}

pub struct Usb {
    input: File,
    output: File,
    pub plugged: Arc<AtomicBool>,
}

fn controller() -> Option<String> {
    let mut all: Vec<_> =
        fs::read_dir("/sys/class/udc").ok()?.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect();
    all.sort();
    all.into_iter().next()
}

/// The gadget that had the controller before, to be given it back.
static BEFORE: std::sync::Mutex<Option<PathBuf>> = std::sync::Mutex::new(None);

/// Leave the cable, and give the controller back to whoever had it.
pub fn stop() {
    let _ = fs::write(Path::new(GADGETS).join(NAME).join("UDC"), "\n");
    if let (Some(name), Some(before)) = (controller(), BEFORE.lock().ok().and_then(|mut b| b.take())) {
        let _ = fs::write(before, name);
    }
}

/// Take every gadget off the controller, so that this one can have it.
fn release_controller() {
    for gadget in fs::read_dir(GADGETS).into_iter().flatten().flatten() {
        let path = gadget.path().join("UDC");
        if fs::read_to_string(&path).is_ok_and(|t| !t.trim().is_empty()) {
            let _ = fs::write(&path, "\n");
            if let Ok(mut before) = BEFORE.lock() {
                before.get_or_insert(path);
            }
        }
    }
}

impl Usb {
    pub fn start(serial: Option<&str>) -> io::Result<Usb> {
        let gadget = Path::new(GADGETS).join(NAME);
        let endpoints = Path::new(ENDPOINTS);
        // What an earlier run of this program left behind.
        let _ = fs::write(gadget.join("UDC"), "\n");
        while crate::sys::unmount(endpoints).is_ok() {}
        folder(&gadget)?;
        put(gadget.join("idVendor"), VENDOR)?;
        put(gadget.join("idProduct"), PRODUCT)?;
        put(gadget.join("bcdUSB"), "0x0200")?;
        let text = gadget.join("strings/0x409");
        folder(&text)?;
        put(text.join("manufacturer"), "Luma")?;
        put(text.join("product"), "Luma phone installer")?;
        if let Some(serial) = serial {
            put(text.join("serialnumber"), serial)?;
        }
        let config = gadget.join("configs/c.1");
        folder(&config.join("strings/0x409"))?;
        put(config.join("strings/0x409/configuration"), "fastboot")?;
        put(config.join("MaxPower"), "500")?;
        let function = gadget.join(format!("functions/ffs.{NAME}"));
        folder(&function)?;
        link(&function, &config.join(format!("ffs.{NAME}")))?;
        // Windows asks for these; other systems don't care.
        let windows = gadget.join("os_desc");
        if windows.is_dir() {
            put(windows.join("use"), "1")?;
            put(windows.join("b_vendor_code"), "0xcd")?;
            put(windows.join("qw_sign"), "MSFT100")?;
            link(&config, &windows.join("c.1"))?;
        }
        folder(endpoints)?;
        crate::sys::mount(NAME, endpoints, "functionfs", 0, "").map_err(at(endpoints))?;
        let mut control = OpenOptions::new().read(true).write(true).open(endpoints.join("ep0")).map_err(at(endpoints))?;
        control.write_all(&descriptors())?;
        control.write_all(&strings())?;
        let output = OpenOptions::new().read(true).write(true).open(endpoints.join("ep1"))?;
        let input = OpenOptions::new().read(true).write(true).open(endpoints.join("ep2"))?;
        let plugged = Arc::new(AtomicBool::new(false));
        let seen = plugged.clone();
        std::thread::spawn(move || events(control, &seen));
        let controller = connect(&gadget)?;
        log::line(&format!("usb: ready on {controller}"));
        Ok(Usb { input, output, plugged })
    }
}

/// The controller appears late in the start, and another gadget may have it.
fn connect(gadget: &Path) -> io::Result<String> {
    let start = Instant::now();
    loop {
        let result = match controller() {
            Some(name) => {
                release_controller();
                put(gadget.join("UDC"), &name).map(|()| name)
            }
            None => Err(io::Error::new(io::ErrorKind::NotFound, "no USB controller")),
        };
        match result {
            Ok(name) => return Ok(name),
            Err(e) if start.elapsed() > Duration::from_secs(60) => return Err(e),
            Err(_) => std::thread::sleep(Duration::from_millis(250)),
        }
    }
}

/// Follow what happens on the cable. Requests to the interface itself are not
/// part of fastboot and are turned down.
fn events(mut control: File, plugged: &AtomicBool) {
    const ENABLE: u8 = 2;
    const DISABLE: u8 = 3;
    const SETUP: u8 = 4;
    let mut events = [0u8; 12 * 4];
    loop {
        let got = match control.read(&mut events) {
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => {
                std::thread::sleep(Duration::from_millis(100));
                continue;
            }
        };
        for event in events[..got].as_chunks::<12>().0 {
            match event[8] {
                ENABLE => plugged.store(true, Ordering::Relaxed),
                DISABLE | 1 => plugged.store(false, Ordering::Relaxed),
                SETUP => {
                    // Moving data the wrong way round is how FunctionFS says "stall".
                    let to_host = event[0] & 0x80 != 0;
                    let _ = if to_host { control.read(&mut []) } else { control.write(&[]) };
                }
                _ => {}
            }
        }
    }
}

impl Pipe for Usb {
    fn receive(&mut self, data: &mut [u8]) -> io::Result<usize> {
        self.input.read(data)
    }

    fn send(&mut self, data: &[u8]) -> io::Result<()> {
        let sent = self.output.write(data)?;
        if sent != data.len() {
            return Err(io::ErrorKind::WriteZero.into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn descriptors_have_the_sizes_they_claim() {
        for d in [super::descriptors(), super::strings()] {
            assert_eq!(u32::from_le_bytes(d[4..8].try_into().unwrap()) as usize, d.len());
        }
        assert_eq!(super::descriptors().len(), 12 + 16 + 2 * 23 + 35 + 35);
    }
}
