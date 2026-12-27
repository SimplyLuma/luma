// SPDX-License-Identifier: Apache-2.0
//! For the pretend phone outside the test bench: troubles written as text, and
//! somebody who does what the installer asks for.

use crate::phone::{Make, Mode, Phone, Point, Trouble, What};

pub fn phone(kind: &str, storage: usize) -> Result<Phone, String> {
    let make = match kind {
        "pixel-9" => Make::pixel_9(),
        "titan-2-elite" => Make::titan_2_elite(),
        "fairphone-6" => Make::fairphone_6(),
        "pixel-9-pro" => Make { product: "caiman", ..Make::pixel_9() },
        _ => return Err(format!("{kind}: pixel-9, titan-2-elite, fairphone-6 or pixel-9-pro")),
    };
    // The boot slots as large as the real ones: Luma's boot image must fill them.
    let boot = if make.reports { 64 << 20 } else { 96 << 20 };
    let mut p = Phone::new(make, "PRETEND0001");
    let real = |n: &str| if n.starts_with("boot_") { boot } else { 32 << 20 };
    for n in ["boot_a", "boot_b", "dtbo_a", "dtbo_b"] {
        if let Some(d) = p.parts.get_mut(n) {
            d.resize(real(n), 0);
        }
    }
    Ok(if storage > 0 { p.with_storage(storage) } else { p })
}

/// Lives as long as the program, like the phone.
fn lasting(s: &str) -> &'static str {
    Box::leak(s.to_string().into_boxed_str())
}

/// `what@when`, separated by commas. What: `cable`, `power`, `restart`,
/// `silent`, `hang`, `short`, `garbage`, `damage`, `fail`, and without a time
/// `locked-by-carrier`, `low-battery`, `says-no-battery`, `old-bootloader`, `old-android`, `no-firmware`,
/// `unlocked`, `bootloader=VERSION`, `radio=VERSION`. When: `event:N`, `data:BYTES`, or the start of a command and
/// optionally `#N`, as in `power@oem luma-write#4`.
pub fn troubles(p: &mut Phone, list: &str) -> Result<(), String> {
    for t in list.split(',').map(str::trim).filter(|t| !t.is_empty()) {
        match t {
            "locked-by-carrier" => p.unlock_ability = false,
            "low-battery" => p.battery = 20,
            "says-no-battery" => p.make.tells_battery = false,
            "old-bootloader" => p.make.bootloader = "ripcurrentpro-16.4-13291550",
            "old-android" => p.make.android = "16 pretend".into(),
            "no-firmware" => p.has_firmware = false,
            "unlocked" => p.locked = false,
            _ if t.starts_with("bootloader=") => p.make.bootloader = lasting(&t[11..]),
            _ if t.starts_with("radio=") => p.make.radio = lasting(&t[6..]),
            _ => {
                let (what, at) = t.split_once('@').ok_or(format!("{t}: unknown trouble"))?;
                let what = match what {
                    "cable" => What::CableOut,
                    "power" => What::PowerLost,
                    "restart" => What::Restarts,
                    "silent" => What::Silent,
                    "hang" => What::Hangs,
                    "short" => What::ShortAnswer(3),
                    "garbage" => What::Garbage,
                    "damage" => What::DamagedData,
                    "fail" => What::Fails("pretended"),
                    _ => return Err(format!("{t}: unknown trouble")),
                };
                let number = |n: &str| n.parse().map_err(|_| format!("{t}: not a number"));
                let at = if let Some(n) = at.strip_prefix("event:") {
                    Point::Event(number(n)?)
                } else if let Some(n) = at.strip_prefix("data:") {
                    Point::Data(number(n)?)
                } else {
                    let (c, n) = at.split_once('#').unwrap_or((at, "1"));
                    Point::Command(lasting(c), number(n)? as u32)
                };
                p.troubles.push(Trouble { at, what });
            }
        }
    }
    Ok(())
}

/// Confirms the unlock, plugs the cable back in, holds the buttons.
#[derive(Default)]
pub struct Helpful {
    idle_since: Option<u64>,
}

impl Helpful {
    pub fn look(&mut self, p: &mut Phone, now: u64) {
        p.tick(now);
        let needed = p.asking || !p.cable || matches!(p.mode, Mode::Off | Mode::Android | Mode::Stuck);
        if !needed {
            self.idle_since = None;
            return;
        }
        if now - *self.idle_since.get_or_insert(now) < 4000 {
            return;
        }
        self.idle_since = None;
        if p.asking {
            p.answer_unlock(true);
        } else if !p.cable {
            p.plug_in();
        } else {
            p.open_fastboot();
        }
    }
}
