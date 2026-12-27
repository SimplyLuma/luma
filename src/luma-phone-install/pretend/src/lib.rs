// SPDX-License-Identifier: Apache-2.0
//! A pretend phone: behaves like a maker's bootloader, then like Luma's helper
//! (contract version 1), and misbehaves on request.

pub mod auto;
#[cfg(feature = "cable")]
pub mod cable;
#[cfg(feature = "bench")]
pub mod bench;
#[cfg(feature = "contract")]
pub mod contract;
#[cfg(feature = "bench")]
pub mod states;
mod helper;
pub mod phone;

pub use phone::{Make, Mode, Phone, Point, Trouble, UnlockStyle, What};
