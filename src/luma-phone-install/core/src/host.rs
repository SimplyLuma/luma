// SPDX-License-Identifier: Apache-2.0
//! What the engine needs from the program it runs in.
#![allow(async_fn_in_trait)]

use crate::words::{Question, Status};
use std::time::Duration;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum UsbError {
    /// The phone is no longer there: cable out, restarted, switched off.
    Gone,
    Timeout,
    /// The computer doesn't let us at it: permission, driver, another program.
    Denied(String),
    Other(String),
}

/// A phone on the bus that offers fastboot.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Seen {
    /// The host's own handle; may change whenever the phone restarts.
    pub id: String,
    pub serial: Option<String>,
}

/// One connection at a time. Large data stays in the host's own type `Bytes`
/// so that a browser never copies it in and out of WebAssembly.
pub trait Usb {
    type Bytes;
    /// Every connected device with a fastboot interface (class ff/42/03).
    async fn phones(&self) -> Result<Vec<Seen>, UsbError>;
    /// Opens a phone and closes any other. `reset` asks for a USB reset first,
    /// which makes the phone forget a half-received download.
    async fn open(&self, id: &str, reset: bool) -> Result<(), UsbError>;
    async fn close(&self);
    async fn send(&self, data: &[u8], limit: Duration) -> Result<(), UsbError>;
    async fn send_bytes(&self, data: &Self::Bytes, limit: Duration) -> Result<(), UsbError>;
    /// One answer packet, at most 4096 bytes.
    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError>;
}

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
