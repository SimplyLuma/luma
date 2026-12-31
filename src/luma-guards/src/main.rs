// SPDX-License-Identifier: MPL-2.0
//! Luma's small system guards in one program. Each is started under its own name (a link to this file) by its own
//! unit, with that unit's sandbox; what they share is the code in memory.
mod bus;
mod calls;
mod journal;
mod power;

fn main() {
    let mut args = std::env::args_os();
    let base = |name: std::ffi::OsString| std::path::Path::new(&name).file_name().and_then(|n| n.to_str()).unwrap_or_default().to_string();
    let called = base(args.next().unwrap_or_default());
    // `luma-guards NAME` runs a guard too, for tests and by hand.
    let name = if called == "luma-guards" { args.next().map_or(called, base) } else { called };
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("no event loop");
    let ended = match name.as_str() {
        "luma-vitals-power-guard" => runtime.block_on(power::run()),
        "luma-call-guard" => {
            let verb = args.next().and_then(|v| v.into_string().ok()).unwrap_or_default();
            let limit = args.next().map(|v| v.to_str().and_then(|v| v.parse::<u64>().ok()));
            match (verb.as_str(), limit) {
                ("watch", None) => runtime.block_on(calls::watch()),
                ("busy", None) => std::process::exit(runtime.block_on(calls::asked("busy", None))),
                ("wait", None) => std::process::exit(runtime.block_on(calls::asked("wait", None))),
                ("wait", Some(Some(limit))) => std::process::exit(runtime.block_on(calls::asked("wait", Some(limit)))),
                _ => {
                    eprintln!("usage: luma-call-guard busy | wait [SECONDS] | watch");
                    std::process::exit(2);
                }
            }
        }
        _ => {
            eprintln!("luma-guards: unknown guard {name:?}; known: luma-vitals-power-guard, luma-call-guard");
            std::process::exit(2);
        }
    };
    if let Err(error) = ended {
        eprintln!("<3>{name}: {error}");
        std::process::exit(1);
    }
}
