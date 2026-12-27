// SPDX-License-Identifier: Apache-2.0

#[cfg(feature = "testing")]
mod contract;
mod net;
mod person;

use luma_phone_install::engine::{Engine, Options};
use luma_phone_install::host::Usb;
use luma_phone_install::recipe::Allow;
use luma_phone_install::signed::Trust;
use luma_phone_install::words::Outcome;
use std::path::PathBuf;
use std::process::ExitCode;

const CATALOGUE: &str = "https://media.simplyluma.com/imager/v1/catalog.json";

const HELP: &str = "\
Installs Luma on a phone that is connected with a USB cable.

  luma-phone-install [options]

  --json             talk to another program: one JSON object per line
  --verbose          technical log on standard error
  --state FILE       where to remember the session and the newest catalogue
  --catalogue URL    another signed catalogue
  --developer        also phones that are still being tested: the recipe is
                     complete, but no real phone has been installed with it
";
#[cfg(feature = "testing")]
const HELP_TESTING: &str = "
This is a TEST build. It sees no real phone.

  --yes              don't ask before erasing
  --test-key KEY     trust this key instead of Luma's
  --drafts           also run recipes that are switched off
  --pretend PHONE    pixel-9, titan-2-elite or fairphone-6, without any USB
  --trouble LIST     what the pretend phone does wrong, e.g. cable@event:80
  --pretend-size MB  storage of the pretend phone
  --contract DIR     install nothing: ask the helper on the connected phone every
                     question of the contract, with the release in DIR. The phone
                     holds no Luma, and is without it afterwards. When the line
                     \"restart the helper\" appears, somebody has to do that.
                     DIR \"first-start\": ask an installed Luma instead.
";

#[derive(Default)]
struct Args {
    json: bool,
    yes: bool,
    verbose: bool,
    developer: bool,
    state: Option<PathBuf>,
    catalogue: Option<String>,
    #[cfg(feature = "testing")]
    test_key: Option<String>,
    #[cfg(feature = "testing")]
    drafts: bool,
    #[cfg(feature = "testing")]
    pretend: Option<String>,
    #[cfg(feature = "testing")]
    trouble: String,
    #[cfg(feature = "testing")]
    pretend_size: usize,
    #[cfg(feature = "testing")]
    contract: Option<PathBuf>,
}

fn args() -> Result<Option<Args>, String> {
    let mut a = Args::default();
    let mut it = std::env::args().skip(1);
    while let Some(o) = it.next() {
        let mut value = || it.next().ok_or(format!("{o} needs a value"));
        match o.as_str() {
            "--json" => a.json = true,
            #[cfg(feature = "testing")]
            "--yes" => a.yes = true,
            "--verbose" => a.verbose = true,
            "--developer" => a.developer = true,
            "--state" => a.state = Some(value()?.into()),
            "--catalogue" => a.catalogue = Some(value()?),
            #[cfg(feature = "testing")]
            "--test-key" => a.test_key = Some(value()?),
            #[cfg(feature = "testing")]
            "--drafts" => a.drafts = true,
            #[cfg(feature = "testing")]
            "--pretend" => a.pretend = Some(value()?),
            #[cfg(feature = "testing")]
            "--trouble" => a.trouble = value()?,
            #[cfg(feature = "testing")]
            "--pretend-size" => a.pretend_size = value()?.parse().map_err(|_| "--pretend-size: a number of MB")?,
            #[cfg(feature = "testing")]
            "--contract" => a.contract = Some(value()?.into()),
            "--help" | "-h" => return Ok(None),
            _ => return Err(format!("unknown option {o}")),
        }
    }
    Ok(Some(a))
}

#[derive(Default, serde::Serialize, serde::Deserialize)]
struct State {
    session: Option<String>,
    newest_catalogue: Option<String>,
}

fn state_file(a: &Args) -> Option<PathBuf> {
    a.state.clone().or_else(|| {
        let base = std::env::var_os("XDG_STATE_HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/state")))
            .or_else(|| std::env::var_os("LOCALAPPDATA").map(PathBuf::from))?;
        Some(base.join("luma/phone-install.json"))
    })
}

/// Unique, not secret.
fn new_session() -> String {
    use sha2::{Digest, Sha256};
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    let h = Sha256::digest(format!("{} {t:?} {:p}", std::process::id(), &t));
    luma_phone_install::chunks::hex(&h[..8])
}

fn main() -> ExitCode {
    let a = match args() {
        Ok(Some(a)) => a,
        Ok(None) => {
            print!("{HELP}");
            #[cfg(feature = "testing")]
            print!("{HELP_TESTING}");
            return ExitCode::SUCCESS;
        }
        Err(e) => {
            eprintln!("{e}\n\n{HELP}");
            return ExitCode::from(2);
        }
    };
    #[cfg(feature = "testing")]
    if let Some(dir) = &a.contract {
        return contract::ask(dir, &luma_phone_usb::NativeUsb::default());
    }
    #[cfg(feature = "testing")]
    if let Some(kind) = &a.pretend {
        return match luma_pretend_phone::cable::PretendUsb::new(kind, &a.trouble, a.pretend_size << 20) {
            Ok(p) => install(&a, &p),
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(2)
            }
        };
    }
    install(&a, &luma_phone_usb::NativeUsb::default())
}

fn install<U: Usb<Bytes = Vec<u8>>>(a: &Args, usb: &U) -> ExitCode {
    let file = state_file(a);
    let mut state: State = file.as_ref().and_then(|f| std::fs::read(f).ok()).and_then(|d| serde_json::from_slice(&d).ok()).unwrap_or_default();
    let session = state.session.get_or_insert_with(new_session).clone();
    let save = |s: &State| {
        if let Some(f) = &file {
            let _ = std::fs::create_dir_all(f.parent().unwrap_or(f));
            let _ = std::fs::write(f, serde_json::to_vec(s).expect("json"));
        }
    };
    // Before it starts: a program that is killed must find its session again.
    save(&state);

    #[cfg(feature = "testing")]
    let trust = match a.test_key.as_deref().map(Trust::testing) {
        Some(Some(t)) => t,
        Some(None) => {
            eprintln!("--test-key: not a minisign public key");
            return ExitCode::from(2);
        }
        None => Trust::luma(),
    };
    #[cfg(not(feature = "testing"))]
    let trust = Trust::luma();

    let allow = if a.developer { Allow::Testing } else { Allow::Ready };
    #[cfg(feature = "testing")]
    let allow = if a.drafts { Allow::Drafts } else { allow };

    let options = Options {
        trust,
        catalogue: a.catalogue.clone().unwrap_or(CATALOGUE.into()),
        newest_catalogue: state.newest_catalogue.clone(),
        session,
        allow,
    };
    let net = net::NativeNet::default();
    let person = person::Terminal::new(a.json, a.yes, a.verbose);
    let engine = Engine::new(usb, &net, &person, options);
    let out = pollster::block_on(engine.run());
    if let Some(d) = engine.catalogue_date() {
        state.newest_catalogue = Some(d);
    }
    if matches!(out, Outcome::Installed { .. }) {
        state.session = None;
    }
    save(&state);
    person::line(a.json, serde_json::json!({ "outcome": out }));
    match &out {
        Outcome::Installed { title, text, .. } => {
            if !a.json {
                println!("\n{title}\n  {text}");
            }
            ExitCode::SUCCESS
        }
        Outcome::Ended { what, todo, phone, back_to_android, .. } => {
            if !a.json {
                println!("\n{what}\n  {todo}\n  {phone}");
                if let Some(b) = back_to_android {
                    println!("  Back to Android: {b}");
                }
            }
            ExitCode::FAILURE
        }
    }
}
