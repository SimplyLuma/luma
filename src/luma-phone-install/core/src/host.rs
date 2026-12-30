// SPDX-License-Identifier: Apache-2.0
//! What the engine needs from the program it runs in.
#![allow(async_fn_in_trait)]

use crate::words::{Question, Status};
use std::time::Duration;

pub use luma_phone_wire::{Seen, Usb, UsbError};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum NetError {
    /// Worth trying again: no network, a cut connection, a busy server.
    Later(String),
    /// Trying again won't help: not found, no range requests, too large.
    Never(String),
}

pub trait Net {
    type Bytes;
    /// `range` is (first byte, length). The result has exactly that length; a
    /// server that ignores ranges is an error. Never returns more than `max`.
    async fn fetch(&self, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<Self::Bytes, NetError>;
    async fn sha256(&self, data: &Self::Bytes) -> [u8; 32];
    fn len(&self, data: &Self::Bytes) -> u64;
    fn to_vec(&self, data: &Self::Bytes) -> Vec<u8>;
}

/// The person in front of the computer, and the clock on the wall.
pub trait Person {
    fn show(&self, status: &Status);
    async fn ask(&self, question: &Question) -> bool;
    /// True once the person has pressed Stop.
    fn wants_to_stop(&self) -> bool;
    /// One technical line for a problem report. Never holds the serial number.
    fn log(&self, line: &str);
    fn now(&self) -> Duration;
    async fn sleep(&self, time: Duration);
}
