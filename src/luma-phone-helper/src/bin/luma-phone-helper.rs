// SPDX-License-Identifier: Apache-2.0
//! The only program of the helper's boot image. As the first process it sets
//! up what the kernel offers and keeps a second copy of itself running, which
//! does the work: a fault there costs a second and nothing else.

use luma_phone_helper::commands::{FOOT, Helper, working};
use luma_phone_helper::screen::{Screen, View};
use luma_phone_helper::usb::Usb;
use luma_phone_helper::{fastboot, log, phone, sys};
use std::path::Path;
use std::sync::atomic::Ordering;
use std::time::Duration;

fn main() {
    if std::process::id() == 1 { first_process() } else { work() }
}

fn first_process() -> ! {
    let mounts: [(&str, &str); 5] =
        [("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"), ("tmpfs", "/run"), ("configfs", "/sys/kernel/config")];
    for (kind, path) in mounts {
        let _ = std::fs::create_dir_all(path);
        if is_mounted(path) {
            continue;
        }
        if let Err(e) = sys::mount(kind, Path::new(path), kind, 0, "") {
            log::line(&format!("start: {path}: {e}"));
        }
    }
    sys::open_standard_files();
    // Keep the kernel's messages: the helper reads there which Wi-Fi chip the
    // phone has.
    let _ = std::fs::write("/proc/sys/kernel/printk_devkmsg", "on");
    let mut failures = 0;
    loop {
        let status = std::process::Command::new("/proc/self/exe").status();
        failures += 1;
        log::line(&format!("start: the helper ended ({status:?}), time {failures}"));
        if failures == 5 {
            // Never into Android: it would offer to erase the phone.
            let error = sys::restart(Some("bootloader"));
            log::line(&format!("start: {error}"));
        }
        std::thread::sleep(Duration::from_secs(1));
        sys::reap();
    }
}

fn is_mounted(path: &str) -> bool {
    use std::os::unix::fs::MetadataExt;
    let device = |p: &Path| std::fs::metadata(p).map(|m| m.dev()).ok();
    device(Path::new(path)) != device(&Path::new(path).join(".."))
}

fn work() {
    let screen = Screen::start(working("Getting ready", None));
    let mut helper = match Helper::new(Path::new(phone::CONFIG), screen.clone()) {
        Ok(h) => h,
        Err(e) => {
            log::line(&format!("start: {e}"));
            screen.show(|v| *v = View { title: "Luma can't be installed".into(), progress: None, text: e.text, foot: "".into() });
            std::thread::sleep(Duration::from_secs(30));
            std::process::exit(1);
        }
    };
    if let Some(serial) = helper.serial() {
        log::hide(serial);
    }
    let mut usb = match Usb::start(helper.serial()) {
        Ok(usb) => usb,
        Err(e) => {
            log::line(&format!("usb: {e}"));
            std::process::exit(1);
        }
    };
    let plugged = usb.plugged.clone();
    let foot = screen.clone();
    std::thread::spawn(move || {
        loop {
            let text = if plugged.load(Ordering::Relaxed) { FOOT } else { "Plug the cable back in" };
            foot.show(|v| v.foot = text.into());
            std::thread::sleep(Duration::from_millis(500));
        }
    });
    screen.show(|v| *v = working("Go on at your computer", None));
    loop {
        if let Err(e) = fastboot::serve(&mut usb, &mut helper) {
            log::line(&format!("usb: {e}"));
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}
