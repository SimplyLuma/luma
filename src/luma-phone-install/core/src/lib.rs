// SPDX-License-Identifier: Apache-2.0
//! Installs Luma on a phone that is connected with a USB cable.
//!
//! [`engine::Engine`] does the whole installation. It asks a [`host`] for
//! everything that differs between a browser and a native program (USB, the
//! network, time, the person) and never touches any of it itself.
//!
//! What may be written to a phone stands in [`family`]. A recipe from the
//! signed catalogue can narrow that, never widen it.

pub mod chunks;
pub mod engine;
pub mod family;
pub mod fastboot;
pub mod host;
pub mod recipe;
pub mod signed;
pub mod words;
