// SPDX-License-Identifier: Apache-2.0
//! # luma-sync
//!
//! Connect Sync for apps on Luma: an app's own data, kept the same on every device of the person's Luma
//! account, end-to-end encrypted. This crate is a small client of the `org.projectluma.portal.Sync` portal,
//! the same API `LumaSyncStore` (GObject introspection namespace `LumaSync 1`) wraps for C, Python,
//! JavaScript and Vala. It needs no GTK and no async runtime: every call is a short blocking D-Bus call that
//! answers from the device at once.
//!
//! ## Model
//!
//! - A **zone** is a short label (`saves`, `library`). Open one [`Store`] per zone.
//! - A **record** is a name and an opaque value (at most 256 KiB) with a version. Every write names the
//!   version it was made over (its *base*, `""` for a new record).
//! - A write over a stale base never loses data: by default both versions are kept and the older becomes a
//!   **sibling** ("from Living room TV, 21:04") until the app calls [`Store::resolve_siblings`].
//! - **Assets** are files attached to a record, passed as descriptors.
//! - A **lease** marks a record as in use on one device. It is advisory.
//! - [`Event::Changed`] is a nudge: fetch with [`Store::fetch_changes`] from your saved token.
//!
//! ## When another Luma account signs in
//!
//! What an app holds belongs to the account it got it from. Its calls for a zone fail with
//! [`ErrorKind::AccountChanged`], and its next fetch answers a [reset](Changes::reset). Then look at
//! [`StatusInfo::account`]: put the copy aside under the old value, open the new account's or start empty, and fetch.
//! Unsent changes wait with the old copy until that account is back. `examples/accounts.rs` does it in full.
//!
//! The app's calls go through again once it has read the zone from `""` to the end ([`Store::fetch_changes`] or
//! [`Store::list`]), or called [`Store::status`] (then for every zone). One that only uses `get` and `put` has to call
//! `status`. From there on what it writes is the new account's, so change the copy first.
//!
//! ## Without the portal
//!
//! On another OS, an older Luma or without a session bus, [`Store::status`] answers [`Status::Unavailable`]
//! and the other calls fail with [`ErrorKind::Unavailable`]. Keep your own data as you always would and let
//! Sync mirror it; then the app works the same everywhere, and nothing is lost if Sync is off.
//!
//! ## Timeouts
//!
//! A call waits [`DEFAULT_TIMEOUT`], or what [`Client::with_timeout`] says, and then fails with
//! [`ErrorKind::TimedOut`]. A write that timed out may still have happened: read the record before writing again.
//!
//! ## Tests
//!
//! The cargo feature `fake` has Sync in memory, with as many devices as a test needs (`luma_sync::fake`). Write your
//! app against a [`Client`], and the same code runs on [`Client::portal`] and on a fake device's client.
//!
//! ## Example
//!
//! ```no_run
//! use luma_sync::{OnConflict, Put, Status, Store};
//!
//! let saves = Store::open("saves")?;
//! if saves.status()?.status == Status::Unavailable {
//!     return Ok(()); // no Sync here: the app's own files are all there is
//! }
//! let current = saves.get("slot1")?;
//! let base = current.as_ref().map_or("", |r| r.version.as_str());
//! let result = saves.put(&[Put { name: "slot1", value: b"level 3", base }], OnConflict::KeepBoth)?;
//! println!("{:?}", result[0].outcome);
//! # Ok::<(), luma_sync::Error>(())
//! ```

#![warn(missing_docs)]
#![cfg_attr(docsrs, feature(doc_cfg))]

mod account;
mod client;
mod error;
#[cfg(feature = "fake")]
pub mod fake;
mod portal;
mod signals;
mod types;

pub use client::{Client, Delete, Put, Store};
pub use error::{Error, ErrorKind, Result, ERROR_PREFIX};
pub use portal::{DEFAULT_TIMEOUT, PORTAL_BUS_NAME, PORTAL_INTERFACE, PORTAL_PATH};
pub use signals::{Signals, Stopper};
pub use types::{
    is_valid_label, is_valid_name, AssetFlags, AssetInfo, AssetPlace, AssetReply, AssetState, Changes, Device,
    DeviceClass, Event, Lease, OnConflict, Outcome, Page, Record, RecordFlags, Status, StatusInfo, Usage, WriteResult,
    MAX_ASSETS_PER_RECORD, MAX_INLINE_ASSET_BYTES, MAX_LEASE_SECONDS, MAX_NAME_BYTES, MAX_ON_DEMAND_ASSET_BYTES,
    MAX_RECORDS_PER_CALL, MAX_VALUE_BYTES, MAX_VERSIONS,
};

#[cfg(test)]
mod tests;
