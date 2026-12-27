// SPDX-License-Identifier: Apache-2.0

use luma_phone_check::look::{Helper, NEEDS, Person, Stop, look};
use luma_phone_wire::Usb;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

const HELP: &str = "\
A first look at a phone for Luma: starts Luma's helper from the phone's memory,
asks it whether it could install, and restarts the phone. It writes nothing.

  luma-phone-check FOLDER

FOLDER holds the helper image. The report goes to the screen and to
FOLDER/report.txt, without serial number, IMEI or addresses.
";

struct Terminal(std::time::Instant);

impl Person for Terminal {
    fn say(&self, text: &str) {
        println!("{text}");
    }
    fn pause(&self, text: &str) {
        print!("{text} ");
        let _ = std::io::stdout().flush();
        let _ = std::io::stdin().read_line(&mut String::new());
    }
    fn sleep(&self, time: Duration) {
        std::thread::sleep(time);
    }
    fn now(&self) -> Duration {
        self.0.elapsed()
    }
}

fn run<U: Usb<Bytes = Vec<u8>>>(usb: &U, helper: &Helper, folder: Option<&PathBuf>) -> ExitCode {
    println!("{NEEDS}\n");
    match pollster::block_on(look(usb, helper, &Terminal(std::time::Instant::now()))) {
        Ok(report) => {
            let text = report.text();
            println!("\n{}", text.split("\nThe helper's own log:").next().unwrap_or(&text));
            if let Some(path) = folder.map(|f| f.join("report.txt")) {
                match std::fs::write(&path, &text) {
                    Ok(()) => println!("The same with the helper's log: {}", path.display()),
                    Err(e) => println!("{}: {e}", path.display()),
                }
            }
            if report.good { ExitCode::SUCCESS } else { ExitCode::FAILURE }
        }
        Err(Stop(why)) => {
            println!("\n{why}");
            ExitCode::FAILURE
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    #[cfg(feature = "testing")]
    if args.first().is_some_and(|a| a == "--pretend") {
        let trouble = args.get(1).map_or("unlocked", |s| s);
        let usb = match luma_pretend_phone::cable::PretendUsb::new("pixel-9", trouble, 0) {
            Ok(usb) => usb,
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(2);
            }
        };
        let mut data = luma_pretend_phone::phone::HELPER_BOOT.to_vec();
        data.resize(1 << 20, 0);
        return run(&usb, &Helper { product: "tokay".into(), sha256: "pretended".into(), data }, None);
    }
    let [folder] = &args[..] else {
        print!("{HELP}\n{NEEDS}\n");
        return ExitCode::from(2);
    };
    if folder.starts_with('-') {
        print!("{HELP}\n{NEEDS}\n");
        return ExitCode::from(if folder == "--help" || folder == "-h" { 0 } else { 2 });
    }
    let folder = PathBuf::from(folder);
    match luma_phone_check::helper(&folder) {
        Ok(helper) => run(&luma_phone_usb::NativeUsb::default(), &helper, Some(&folder)),
        Err(e) => {
            println!("{e}\nNo phone was touched.");
            ExitCode::from(2)
        }
    }
}
