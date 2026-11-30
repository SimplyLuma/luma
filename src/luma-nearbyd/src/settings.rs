// SPDX-License-Identifier: Apache-2.0
//! Reach, ask-first, device name and the Beam receiver settings (docs/beam/api.md §4, §5.3).

use std::path::{Path, PathBuf};

use rand::Rng;
use serde::{Deserialize, Serialize};

use crate::store;
use crate::trust::Reach;

pub const EVERYONE_MINUTES: u64 = 10;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Settings {
    pub reach: Reach,
    /// Reach to go back to when an "everyone" reach expires.
    pub previous_reach: Reach,
    /// Unix time when "everyone" reverts; 0 = never.
    pub reach_reverts_at: i64,
    pub ask_first: bool,
    pub name: String,
    pub receiver_enabled: bool,
    pub room_mode: bool,
    pub room_code_required: bool,
    pub room_code: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Computer,
    Handheld,
    Tablet,
    Tv,
}

impl Kind {
    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Computer => "computer",
            Kind::Handheld => "handheld",
            Kind::Tablet => "tablet",
            Kind::Tv => "tv",
        }
    }

    pub fn parse(s: &str) -> Option<Kind> {
        Some(match s {
            "computer" => Kind::Computer,
            "handheld" => Kind::Handheld,
            "tablet" => Kind::Tablet,
            "tv" => Kind::Tv,
            _ => return None,
        })
    }

    /// `$LUMA_NEARBY_KIND`, `/etc/luma/device-class`, else CHASSIS in /etc/machine-info, else DMI.
    pub fn detect() -> Kind {
        if let Some(k) = std::env::var("LUMA_NEARBY_KIND").ok().and_then(|k| Kind::parse(&k)) {
            return k;
        }
        if let Some(k) = std::fs::read_to_string("/etc/luma/device-class").ok().and_then(|k| Kind::parse(k.trim())) {
            return k;
        }
        let chassis = machine_info("CHASSIS").unwrap_or_default();
        match chassis.as_str() {
            "handset" | "watch" => return Kind::Handheld,
            "tablet" => return Kind::Tablet,
            _ => {}
        }
        match std::fs::read_to_string("/sys/class/dmi/id/chassis_type").ok().and_then(|t| t.trim().parse::<u32>().ok()) {
            Some(30) => Kind::Tablet,
            Some(11) => Kind::Handheld,
            _ => Kind::Computer,
        }
    }

    /// Whether "everyone" reverts after ten minutes (phones and laptops; ADR-059 §2.5).
    pub fn everyone_reverts(self) -> bool {
        match self {
            Kind::Tv => false,
            Kind::Handheld | Kind::Tablet => true,
            Kind::Computer => is_portable(),
        }
    }
}

fn is_portable() -> bool {
    if machine_info("CHASSIS").map(|c| c == "desktop" || c == "server").unwrap_or(false) {
        return false;
    }
    !matches!(
        std::fs::read_to_string("/sys/class/dmi/id/chassis_type").ok().and_then(|t| t.trim().parse::<u32>().ok()),
        Some(3..=7) | Some(13) | Some(15..=17) | Some(23..=29)
    )
}

fn machine_info(key: &str) -> Option<String> {
    let text = std::fs::read_to_string("/etc/machine-info").ok()?;
    text.lines().find_map(|l| l.strip_prefix(key)?.strip_prefix('=').map(|v| v.trim_matches('"').to_string()))
}

pub fn default_name() -> String {
    if let Ok(n) = std::env::var("LUMA_NEARBY_NAME") {
        return n;
    }
    if let Some(n) = machine_info("PRETTY_HOSTNAME").filter(|n| !n.is_empty()) {
        return n;
    }
    std::fs::read_to_string("/etc/hostname").map(|h| h.trim().to_string()).ok().filter(|h| !h.is_empty()).unwrap_or_else(|| "Luma".into())
}

pub fn new_room_code() -> String {
    format!("{:04}", rand::rngs::OsRng.gen_range(0..10_000))
}

impl Settings {
    fn defaults(kind: Kind) -> Settings {
        let tv = kind == Kind::Tv;
        Settings {
            reach: Reach::Contacts,
            previous_reach: Reach::Contacts,
            reach_reverts_at: 0,
            ask_first: true,
            name: default_name(),
            receiver_enabled: kind != Kind::Handheld,
            room_mode: false,
            room_code_required: false,
            room_code: if tv { new_room_code() } else { String::new() },
        }
    }

    pub fn load(dir: &Path, kind: Kind) -> std::io::Result<(Settings, PathBuf)> {
        let path = dir.join("settings.json");
        let s = store::read_json(&path)?.unwrap_or_else(|| Settings::defaults(kind));
        Ok((s, path))
    }

    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        store::write_json_private(path, self)
    }

    /// Set the reach; "everyone" reverts after ten minutes where `kind` says so, unless room mode holds it.
    pub fn set_reach(&mut self, reach: Reach, kind: Kind, now: i64) {
        if reach == Reach::Everyone && self.reach != Reach::Everyone {
            self.previous_reach = self.reach;
        }
        self.reach = reach;
        self.reach_reverts_at = if reach == Reach::Everyone && kind.everyone_reverts() && !self.room_mode {
            now + (EVERYONE_MINUTES * 60) as i64
        } else {
            0
        };
    }

    /// Apply an expired "everyone"; true when the reach changed.
    pub fn expire(&mut self, now: i64) -> bool {
        if self.reach == Reach::Everyone && self.reach_reverts_at != 0 && now >= self.reach_reverts_at {
            self.reach = self.previous_reach;
            self.reach_reverts_at = 0;
            return true;
        }
        false
    }

    /// Ask first is always on for "everyone", except in room mode.
    pub fn effective_ask_first(&self) -> bool {
        if self.room_mode {
            return false;
        }
        self.ask_first || self.reach == Reach::Everyone
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn everyone_reverts_on_phones_not_tvs() {
        let mut s = Settings::defaults(Kind::Handheld);
        s.set_reach(Reach::Everyone, Kind::Handheld, 1000);
        assert_eq!(s.reach_reverts_at, 1600);
        assert!(!s.expire(1599));
        assert!(s.expire(1600));
        assert_eq!(s.reach, Reach::Contacts);
        let mut tv = Settings::defaults(Kind::Tv);
        tv.set_reach(Reach::Everyone, Kind::Tv, 1000);
        assert_eq!(tv.reach_reverts_at, 0);
        assert_eq!(tv.room_code.len(), 4);
    }

    #[test]
    fn ask_first_forced_for_everyone_unless_room_mode() {
        let mut s = Settings::defaults(Kind::Tv);
        s.ask_first = false;
        s.reach = Reach::Everyone;
        assert!(s.effective_ask_first());
        s.room_mode = true;
        assert!(!s.effective_ask_first());
    }
}
