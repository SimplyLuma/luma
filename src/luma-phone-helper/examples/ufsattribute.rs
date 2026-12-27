// SPDX-License-Identifier: Apache-2.0
//! For the VM tests: `ufsattribute NUMBER [VALUE]` reads or writes one of the
//! storage's attributes, the way the slot step chooses the boot unit.
use luma_phone_helper::sys;

fn main() {
    let mut numbers = std::env::args().skip(1).map(|a| a.parse::<u32>().expect("a number"));
    let which = numbers.next().expect("which attribute") as u8;
    let device = sys::storage_controller().expect("no UFS");
    println!("{}", sys::attribute(&device, which, numbers.next()).expect("refused"));
}
