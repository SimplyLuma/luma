// SPDX-License-Identifier: Apache-2.0
//! The pretend phone as a USB device: FunctionFS on a UDC, in tests the
//! emulated one of `dummy_hcd`. Needs root and mounted configfs, so it belongs
//! in a VM (tests/vm).
//!
//!   luma-pretend-usb UDC KIND [TROUBLES] [STORAGE-MB] [SERIAL] [BOOTLOADER]
//!
//! With BOOTLOADER, a folder, it is nothing but the bootloader of a phone whose
//! other parts are real: it ends as soon as the phone would start something,
//! and says on standard output what (`memory`, `normal`, `bootloader`, or
//! `unlocked` after the person said yes). An image from the computer is then in
//! BOOTLOADER/started.img.

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("Linux only");
}

#[cfg(target_os = "linux")]
fn main() {
    if let Err(e) = linux::run() {
        eprintln!("pretend phone: {e}");
        std::process::exit(1);
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use luma_pretend_phone::auto::{Helpful, phone, troubles};
    use luma_pretend_phone::phone::{Mode, Phone};
    use std::fs::{File, create_dir, create_dir_all, write};
    use std::io::{Read, Write};
    use std::path::{Path, PathBuf};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    type Result<T> = std::result::Result<T, String>;

    fn put(path: PathBuf, text: &str) -> Result<()> {
        write(&path, text).map_err(|e| format!("{}: {e}", path.display()))
    }

    /// Interface ff/42/03 with one bulk endpoint each way, for each USB speed.
    fn descriptors() -> Vec<u8> {
        let interface = [9u8, 4, 0, 0, 2, 0xff, 0x42, 0x03, 1];
        let endpoint = |address: u8, packet: u16| [7, 5, address, 2, packet as u8, (packet >> 8) as u8, 0];
        let speed = |packet: u16, companion: &[u8]| [&interface[..], &endpoint(0x81, packet), companion, &endpoint(0x02, packet), companion].concat();
        let body = [speed(64, &[]), speed(512, &[]), speed(1024, &[6, 0x30, 15, 0, 0, 0])].concat();
        // magic v2, length, full + high + super speed, descriptors of each
        let head = [3, 24 + body.len() as u32, 1 | 2 | 4, 3, 3, 5];
        [head.iter().flat_map(|v| v.to_le_bytes()).collect(), body].concat()
    }

    fn strings() -> Vec<u8> {
        let name = b"fastboot\0";
        let head = [2, 18 + name.len() as u32, 1, 1];
        [head.iter().flat_map(|v| v.to_le_bytes()).collect(), vec![0x09, 0x04], name.to_vec()].concat()
    }

    fn gadget(name: &str, serial: &str) -> Result<(PathBuf, PathBuf)> {
        let g = Path::new("/sys/kernel/config/usb_gadget").join(name);
        let ffs = PathBuf::from("/run").join(name);
        let make = |p: PathBuf| create_dir(&p).map_err(|e| format!("{}: {e}", p.display()));
        make(g.clone())?;
        // What Google's bootloaders show. The browser keeps its permission for
        // the same three: vendor, product, serial number.
        put(g.join("idVendor"), "0x18d1")?;
        put(g.join("idProduct"), "0x4ee0")?;
        put(g.join("bcdUSB"), "0x0320")?;
        make(g.join("strings/0x409"))?;
        put(g.join("strings/0x409/serialnumber"), serial)?;
        put(g.join("strings/0x409/manufacturer"), "Pretend")?;
        put(g.join("strings/0x409/product"), "Android")?;
        make(g.join("configs/c.1"))?;
        make(g.join(format!("functions/ffs.{name}")))?;
        std::os::unix::fs::symlink(g.join(format!("functions/ffs.{name}")), g.join(format!("configs/c.1/ffs.{name}"))).map_err(|e| e.to_string())?;
        create_dir_all(&ffs).map_err(|e| e.to_string())?;
        let m = std::process::Command::new("mount").args(["-t", "functionfs", name]).arg(&ffs).status().map_err(|e| e.to_string())?;
        if m.success() { Ok((g, ffs)) } else { Err("mount functionfs".into()) }
    }

    pub fn run() -> Result<()> {
        let a: Vec<String> = std::env::args().skip(1).collect();
        let [udc, kind, more @ ..] = &a[..] else { return Err("UDC KIND [TROUBLES] [STORAGE-MB] [SERIAL] [BOOTLOADER]".into()) };
        let storage = more.get(1).map_or(Ok(0), |s| s.parse::<usize>()).map_err(|e| e.to_string())?;
        let mut p = phone(kind, storage << 20)?;
        if let Some(s) = more.get(2) {
            p.serial = s.clone();
        }
        troubles(&mut p, more.first().map_or("", |t| t))?;
        let bootloader = more.get(3).map(PathBuf::from);
        let was_locked = p.locked;
        let name = format!("phone{}", std::process::id());
        let (g, ffs) = gadget(&name, &p.serial)?;
        let mut ep0 = File::options().read(true).write(true).open(ffs.join("ep0")).map_err(|e| e.to_string())?;
        ep0.write_all(&descriptors()).and_then(|()| ep0.write_all(&strings())).map_err(|e| format!("descriptors: {e}"))?;
        let mut tx = File::options().write(true).open(ffs.join("ep1")).map_err(|e| e.to_string())?;
        let mut rx = File::open(ffs.join("ep2")).map_err(|e| e.to_string())?;

        let start = Instant::now();
        let now = move || start.elapsed().as_millis() as u64;
        let shared = Arc::new(Mutex::new(p));

        // A bus reset or a new configuration: whatever was half done is gone.
        let theirs = shared.clone();
        std::thread::spawn(move || {
            let mut e = [0u8; 12 * 4];
            while let Ok(n) = ep0.read(&mut e) {
                for event in e[..n].chunks(12) {
                    eprintln!("usb: {}", ["bind", "unbind", "enable", "disable", "setup", "suspend", "resume"].get(event[8] as usize).unwrap_or(&"?"));
                    if event[8] == 2 {
                        theirs.lock().expect("phone").fresh_connection();
                    }
                }
            }
        });

        // The person, the restarts, and the cable.
        let (theirs, udc) = (shared.clone(), udc.clone());
        std::thread::spawn(move || {
            let mut helpful = Helpful::default();
            let (mut bound, mut last) = (false, Mode::Off);
            loop {
                let (on, mode) = {
                    let mut p = theirs.lock().expect("phone");
                    helpful.look(&mut p, now());
                    (p.on_bus(), p.mode.clone())
                };
                if std::mem::discriminant(&mode) != std::mem::discriminant(&last) {
                    eprintln!("phone: {mode:?}");
                    if mode == Mode::Luma {
                        let p = theirs.lock().expect("phone");
                        eprintln!("installed: {}", p.installed().unwrap_or_default());
                        for c in p.commands.iter().filter(|c| !c.starts_with("getvar") && !c.starts_with("download") && !c.contains("luma-write")) {
                            eprintln!("got: {c}");
                        }
                    }
                    last = mode;
                }
                if on != bound {
                    if !on {
                        // Lets the last answer through.
                        std::thread::sleep(Duration::from_millis(100));
                    }
                    match put(g.join("UDC"), if on { &udc } else { "\n" }) {
                        Ok(()) => bound = on,
                        Err(e) => eprintln!("{e}"),
                    }
                    if let Some(folder) = bootloader.as_ref().filter(|_| !on) {
                        let p = theirs.lock().expect("phone");
                        let next = match (&p.started, p.commands.last().map(String::as_str)) {
                            _ if was_locked && !p.locked => "unlocked",
                            (Some(image), _) => {
                                write(folder.join("started.img"), image).expect("started.img");
                                "memory"
                            }
                            (None, Some("reboot-bootloader")) => "bootloader",
                            _ => "normal",
                        };
                        println!("{next}");
                        std::process::exit(0);
                    }
                }
                std::thread::sleep(Duration::from_millis(50));
            }
        });

        let mut buffer = vec![0u8; 1 << 20];
        let mut answer = |p: &Mutex<Phone>| {
            loop {
                let a = p.lock().expect("phone").receive();
                match a {
                    Ok(Some(a)) => {
                        if let Err(e) = tx.write_all(&a) {
                            eprintln!("answer: {e}");
                            return;
                        }
                    }
                    _ => return,
                }
            }
        };
        loop {
            // Exactly what is due: a transfer that fills whole packets has no end mark.
            let want = shared.lock().expect("phone").due().clamp(1024, buffer.len());
            match rx.read(&mut buffer[..want]) {
                Ok(n) => {
                    let _ = shared.lock().expect("phone").send(&buffer[..n]);
                    answer(&shared);
                }
                Err(_) => std::thread::sleep(Duration::from_millis(20)),
            }
        }
    }
}
