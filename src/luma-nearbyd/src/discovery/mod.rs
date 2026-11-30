// SPDX-License-Identifier: Apache-2.0
//! Discovery (protocol-outline §1). LAN: DNS-SD `_luma-nearby._udp` through Avahi (the OS), a
//! directory of record files (tests: two daemons on one host), or none. BLE: BlueZ (`ble`).

pub mod avahi;
pub mod ble;
pub mod dir;

use std::collections::BTreeMap;
use std::net::SocketAddr;

use rand::RngCore;
use tokio::sync::mpsc;

pub const SERVICE: &str = "_luma-nearby._udp";

/// One resolved advertisement.
#[derive(Clone, Debug, PartialEq)]
pub struct Record {
    pub instance: String,
    pub addrs: Vec<SocketAddr>,
    pub txt: BTreeMap<String, String>,
}

impl Record {
    /// The advertised tokens (`t0`..`t3`, base64url).
    pub fn tokens(&self) -> Vec<Vec<u8>> {
        (0..4).filter_map(|i| self.txt.get(&format!("t{i}"))).filter_map(|t| crate::store::unb64(t)).collect()
    }

    pub fn flags(&self) -> u8 {
        self.txt.get("f").and_then(|f| u8::from_str_radix(f, 16).ok()).unwrap_or(0)
    }
}

/// What this device publishes.
#[derive(Clone, Debug, PartialEq)]
pub struct Advert {
    pub instance: String,
    pub port: u16,
    pub txt: BTreeMap<String, String>,
}

pub fn random_instance() -> String {
    let mut b = [0u8; 6];
    rand::rngs::OsRng.fill_bytes(&mut b);
    crate::keys::hex(&b)
}

pub mod flags {
    pub const HAND: u8 = 1;
    pub const BEAM_IN: u8 = 1 << 1;
    pub const BEAM_OUT: u8 = 1 << 2;
    pub const ROOM_MODE: u8 = 1 << 3;
    pub const ROOM_CODE: u8 = 1 << 4;
    pub const EVERYONE: u8 = 1 << 5;

    pub fn class(kind: &str) -> u8 {
        (match kind {
            "handheld" => 1,
            "tablet" => 2,
            "tv" => 3,
            _ => 0,
        }) << 6
    }

    pub fn kind(f: u8) -> &'static str {
        match f >> 6 {
            1 => "handheld",
            2 => "tablet",
            3 => "tv",
            _ => "computer",
        }
    }
}

#[derive(Debug)]
pub enum Event {
    Found(Record),
    Lost(String),
}

pub enum Backend {
    None,
    Dir(dir::Dir),
    Avahi(avahi::Avahi),
}

impl Backend {
    /// From `$LUMA_NEARBY_DISCOVERY`: `avahi` (default), `dir:<path>`, `none`.
    pub async fn from_env(events: mpsc::UnboundedSender<Event>) -> Backend {
        let spec = std::env::var("LUMA_NEARBY_DISCOVERY").unwrap_or_else(|_| "avahi".into());
        if let Some(path) = spec.strip_prefix("dir:") {
            return Backend::Dir(dir::Dir::new(path.into(), events));
        }
        if spec == "none" {
            return Backend::None;
        }
        match avahi::Avahi::new(events).await {
            Ok(a) => Backend::Avahi(a),
            Err(e) => {
                eprintln!("luma-nearbyd: DNS-SD unavailable: {e}");
                Backend::None
            }
        }
    }

    pub fn available(&self) -> bool {
        !matches!(self, Backend::None)
    }

    pub async fn publish(&mut self, advert: Option<&Advert>) {
        let result: Result<(), String> = match self {
            Backend::None => Ok(()),
            Backend::Dir(d) => d.publish(advert).map_err(|e| e.to_string()),
            Backend::Avahi(a) => a.publish(advert).await.map_err(|e| e.to_string()),
        };
        if let Err(e) = result {
            eprintln!("luma-nearbyd: publishing failed: {e}");
        }
    }

    pub async fn browse(&mut self, on: bool) {
        let result: Result<(), String> = match self {
            Backend::None => Ok(()),
            Backend::Dir(d) => {
                d.browse(on);
                Ok(())
            }
            Backend::Avahi(a) => a.browse(on).await.map_err(|e| e.to_string()),
        };
        if let Err(e) = result {
            eprintln!("luma-nearbyd: browsing failed: {e}");
        }
    }
}

/// The LAN backend plus BLE when BlueZ is there. `$LUMA_NEARBY_BLE`: `1` on, `0` off; by default
/// on unless `$LUMA_NEARBY_DISCOVERY` is `dir:` or `none` (tests).
pub struct Radios {
    pub lan: Backend,
    pub ble: Option<ble::Ble>,
}

fn ble_wanted() -> bool {
    match std::env::var("LUMA_NEARBY_BLE").as_deref() {
        Ok("1") => true,
        Ok("0") => false,
        _ => !std::env::var("LUMA_NEARBY_DISCOVERY").map(|d| d.starts_with("dir:") || d == "none").unwrap_or(false),
    }
}

impl Radios {
    pub async fn from_env(events: mpsc::UnboundedSender<Event>) -> Radios {
        let ble = if ble_wanted() {
            match ble::Ble::new(events.clone()).await {
                Ok(b) => Some(b),
                Err(e) => {
                    eprintln!("luma-nearbyd: BLE unavailable: {e}");
                    None
                }
            }
        } else {
            None
        };
        Radios { lan: Backend::from_env(events).await, ble }
    }

    pub async fn publish(&mut self, advert: Option<&Advert>) {
        self.lan.publish(advert).await;
        if let Some(b) = self.ble.as_mut() {
            if let Err(e) = b.publish(advert).await {
                eprintln!("luma-nearbyd: BLE advertising failed: {e}");
            }
        }
    }

    pub async fn browse(&mut self, on: bool) {
        self.lan.browse(on).await;
        if let Some(b) = self.ble.as_mut() {
            if let Err(e) = b.browse(on).await {
                eprintln!("luma-nearbyd: BLE scanning failed: {e}");
            }
        }
    }

    /// (available, advertising, scanning) of BLE.
    pub fn ble_state(&self) -> (bool, bool, bool) {
        self.ble.as_ref().map(|b| (b.available(), b.advertising(), b.scanning())).unwrap_or((false, false, false))
    }
}
