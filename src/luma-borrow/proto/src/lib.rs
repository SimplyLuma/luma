// SPDX-License-Identifier: Apache-2.0
//! The contract between two luma-borrowd: docs/borrow/wire.md. No I/O, no dependencies.

mod control;
mod frame;
mod lanes;
mod wire;

pub use control::*;
pub use frame::*;
pub use lanes::*;
pub use wire::*;

/// QUIC ALPN. A change that old readers cannot skip gets a new number.
pub const ALPN: &[u8] = b"luma-borrow/1";
pub const VERSION: u16 = 1;
/// Set in a message type: a reader that does not know it skips it.
pub const OPTIONAL: u16 = 0x8000;
