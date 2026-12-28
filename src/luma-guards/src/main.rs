// SPDX-License-Identifier: MPL-2.0
//! Luma's small system guards in one program. Each is started under its own name (a link to this file) by its own
//! unit, with that unit's sandbox; what they share is the code in memory.
mod bus;
mod journal;
mod power;

fn main() {
    let mut args = std::env::args_os();
    let called = args.next().unwrap_or_default();
    // `luma-guards NAME` runs a guard too, for tests and by hand.
    let name = args.next().unwrap_or(called);
    let name = std::path::Path::new(&name).file_name().and_then(|n| n.to_str()).unwrap_or_default().to_string();
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("no event loop");
    let ended = match name.as_str() {
        "luma-vitals-power-guard" => runtime.block_on(power::run()),
        _ => {
            eprintln!("luma-guards: unknown guard {name:?}; known: luma-vitals-power-guard");
            std::process::exit(2);
        }
    };
    if let Err(error) = ended {
        eprintln!("<3>{name}: {error}");
        std::process::exit(1);
    }
}
