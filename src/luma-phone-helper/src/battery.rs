// SPDX-License-Identifier: Apache-2.0
//! The battery, as the kernel's fuel gauge reports it.

use std::fs;

/// The lowest level at which an installation starts, in percent.
pub const FLOOR: u8 = 40;

/// Percent, or nothing when there is no gauge that answers.
pub fn level() -> Option<u8> {
    let mut all: Vec<_> = fs::read_dir("/sys/class/power_supply").ok()?.flatten().map(|e| e.path()).collect();
    all.sort();
    all.iter()
        .filter(|p| fs::read_to_string(p.join("type")).is_ok_and(|t| t.trim() == "Battery"))
        .find_map(|p| fs::read_to_string(p.join("capacity")).ok()?.trim().parse().ok())
        .filter(|l| *l <= 100)
}
