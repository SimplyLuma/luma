// SPDX-License-Identifier: Apache-2.0
//! Runs in the installed Luma until its boot image is in the boot slots, and
//! tells the computer at the other end of the cable how far it is.

use luma_phone_helper::boot::{self, Pixel};
use luma_phone_helper::fastboot::{self, Answer, Handler, Reply};
use luma_phone_helper::guard::SlotDoor;
use luma_phone_helper::phone::{self, Phone};
use luma_phone_helper::usb::Usb;
use luma_phone_helper::{Refusal, is_sha256, log, sha256};
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// How long the last word stays on the cable.
const AFTER: Duration = Duration::from_secs(300);

/// Written once the computer has heard the end, or nobody asked for a while.
/// Until then every start reports again: the power may have gone between the
/// last step and the last word, and the computer still waits for it.
const REPORTED: &str = "/var/lib/luma-phone/reported";

fn reported() {
    let written = std::fs::write(REPORTED, "").and_then(|()| std::fs::File::open(REPORTED)?.sync_all());
    if let Err(e) = written {
        log::line(&format!("first start: {REPORTED}: {e}"));
    }
}

struct Report {
    state: Arc<Mutex<String>>,
    product: String,
    serial: Option<String>,
}

impl Handler for Report {
    fn command(&mut self, command: &str, _: Vec<u8>, _: &mut dyn FnMut(&str)) -> Reply {
        let text = match command {
            "getvar:luma-helper" => "1:".into(),
            "getvar:is-userspace" => "yes".into(),
            "getvar:version" => "0.4".into(),
            "getvar:product" => self.product.clone(),
            "getvar:serialno" => self.serial.clone().unwrap_or_default(),
            "getvar:luma-first-start" => {
                let state = self.state.lock().map(|s| s.clone()).unwrap_or_default();
                if state.starts_with("done") {
                    reported();
                }
                state
            }
            _ => return Err(Refusal::new("command", "Luma is installed. It only answers questions now.")),
        };
        Ok(Answer::Okay(text))
    }
    fn download(&mut self, _: usize) -> Result<(), Refusal> {
        Err(Refusal::new("command", "Luma is installed. It only answers questions now."))
    }
    fn restart(&mut self, _: bool) {}
}

/// A word on the phone's own screen. Nice to have, so a failure is no failure.
fn tell(title: &str, text: &str) {
    let _ = std::process::Command::new("systemd-run")
        .args(["-q", "--machine=luma@", "--user", "notify-send", "-a", "Luma", title, text])
        .stderr(std::process::Stdio::null())
        .status();
}

fn work(phone: &Phone, folder: &Path, state: &Mutex<String>) -> Result<(), String> {
    let start = Instant::now();
    while boot::screen().is_none() {
        if start.elapsed() > Duration::from_secs(1200) {
            return Err("Luma's screen did not start.".into());
        }
        std::thread::sleep(Duration::from_secs(1));
    }
    tell("Keep the cable connected", "Luma is finishing its installation. The phone restarts once by itself.");
    let damaged = |e: String| {
        log::line(&format!("first start: {e}"));
        "Luma's boot image on the phone is damaged.".to_string()
    };
    let receipt = std::fs::read(folder.join("receipt.json")).map_err(|e| damaged(e.to_string()))?;
    let receipt: serde_json::Value = serde_json::from_slice(&receipt).map_err(|e| damaged(e.to_string()))?;
    let digest = receipt["boot"].as_str().filter(|d| is_sha256(d)).ok_or_else(|| damaged("no digest".into()))?;
    let image = std::fs::read(folder.join("boot.img")).map_err(|e| damaged(e.to_string()))?;
    if sha256(&image) != digest || image.len() as u64 != phone.boot_image {
        return Err(damaged("wrong digest or size".into()));
    }
    let door = SlotDoor::new(phone).map_err(|e| e.text)?;
    let mut pixel = Pixel { door, phone, folder: folder.into(), image };
    boot::run(&mut pixel, &mut |text| {
        log::line(&format!("first start: {text}"));
        if let Ok(mut state) = state.lock() {
            *state = text.into();
        }
    })
    .map(drop)
    .map_err(|e| {
        log::line(&format!("first start: {e}"));
        "Luma could not make itself start by its own.".into()
    })
}

fn main() {
    let config = std::env::args().nth(1).unwrap_or_else(|| phone::CONFIG.into());
    let phone = match Phone::load(Path::new(&config)) {
        Ok(p) if phone::is_running_on(&p) => p,
        Ok(_) => return log::line("first start: another phone"),
        Err(e) => return log::line(&format!("first start: {e}")),
    };
    let folder = Path::new("/var/lib/luma-phone");
    let serial = phone::serial();
    if let Some(serial) = &serial {
        log::hide(serial);
    }
    let state = Arc::new(Mutex::new("starting".to_string()));
    let mut report = Report { state: state.clone(), product: phone.product.clone(), serial: serial.clone() };
    // The slots matter more than the report: they go on without a cable.
    std::thread::spawn(move || match Usb::start(serial.as_deref()) {
        Ok(mut usb) => loop {
            if let Err(e) = fastboot::serve(&mut usb, &mut report) {
                log::line(&format!("usb: {e}"));
                std::thread::sleep(Duration::from_millis(100));
            }
        },
        Err(e) => log::line(&format!("usb: {e}")),
    });
    let result = work(&phone, folder, &state);
    match &result {
        Ok(()) => tell("Luma is installed", "You can unplug the cable."),
        Err(reason) => {
            if let Ok(mut state) = state.lock() {
                *state = format!("failed: {reason}");
            }
        }
    }
    std::thread::sleep(AFTER);
    if result.is_ok() {
        reported();
    }
    luma_phone_helper::usb::stop();
    std::process::exit(result.is_err().into());
}
