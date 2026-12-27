// SPDX-License-Identifier: Apache-2.0
//! The part of Luma's phone installer that runs on the phone.
//!
//! `luma-phone-helper` is the only program in a boot image that is started
//! from memory. It shows up as a fastboot device, writes Luma to `userdata`
//! and copies the firmware Luma needs from the phone's own Android.
//! `luma-phone-first-start` runs once in the installed Luma and writes its
//! boot image to the boot slots.
//!
//! [`guard`] is the only module that opens a partition for writing.

pub mod android;
pub mod avb;
pub mod battery;
pub mod boot;

pub mod commands;
pub mod fastboot;
pub mod gpt;
pub mod guard;
pub mod install;
pub mod journal;
pub mod log;
pub mod lp;
pub mod phone;
pub mod place;
pub mod rule;
pub mod screen;
pub mod sys;
pub mod usb;

use std::fmt;

/// A reason to stop, as the computer side and the person see it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Refusal {
    pub code: &'static str,
    pub text: String,
}

impl Refusal {
    pub fn new(code: &'static str, text: impl Into<String>) -> Refusal {
        Refusal { code, text: text.into() }
    }
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code, self.text)
    }
}

pub type Outcome<T> = Result<T, Refusal>;

/// The phone's storage failed. The cause goes to the log, not to the person.
pub fn storage(what: &str, error: impl fmt::Display) -> Refusal {
    log::line(&format!("storage: {what}: {error}"));
    Refusal::new("storage", format!("The phone's storage reported an error ({what})."))
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn sha256(bytes: &[u8]) -> String {
    use sha2::Digest;
    hex(&sha2::Sha256::digest(bytes))
}

pub fn is_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
