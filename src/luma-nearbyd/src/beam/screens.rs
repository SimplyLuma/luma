// SPDX-License-Identifier: Apache-2.0
//! The Beam screen table (docs/beam/routes.md §3, §4): route entries merged into one entry per physical
//! screen, stable `scr-` ids kept in screens.json with per-screen preferences, probe cache and route choice.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::store;

pub const MODES: [&str; 5] = ["mirror", "extend", "window", "stage", "media"];
const STRONG: [&str; 6] = ["mac", "p2p-mac", "uuid", "airplay-id", "serial", "nearby"];
pub const PROBE_TTL: i64 = 24 * 3600;
const KEEP_UNSEEN: i64 = 90 * 24 * 3600;

/// One screen as one route reports it (routes.md §2).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Entry {
    pub route: String,
    pub endpoint_id: String,
    pub name: String,
    pub kind: String,
    pub identifiers: Vec<String>,
    pub addresses: Vec<String>,
    pub available: bool,
    pub reason: String,
    pub modes_hint: Vec<String>,
    /// Luma screens (the beam route): trust and verified from nearbyd; other vendors: "other".
    pub trust: String,
    pub verified: bool,
}

/// Probe result (routes.md §4), the keys the table uses.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Caps {
    pub modes: Vec<String>,
    pub audio: bool,
    pub input: Vec<String>,
    pub pairing: String,
    pub latency: String,
    pub ready: bool,
    pub at: i64,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Prefs {
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub preferred_mode: String,
    #[serde(default)]
    pub route: String,
    #[serde(default)]
    pub allow_input: Option<bool>,
}

/// What a route's descriptor says that matters for choosing (routes.md §1, §4).
#[derive(Clone, Debug, Default)]
pub struct RouteMeta {
    pub class: String,
    pub priority: i32,
    pub protocols: Vec<String>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
struct Known {
    id: String,
    name: String,
    identifiers: BTreeSet<String>,
    #[serde(default)]
    prefs: Prefs,
    #[serde(default)]
    last_seen: i64,
}

#[derive(Default, Serialize, Deserialize)]
struct Stored {
    v: u32,
    screens: Vec<Known>,
}

#[derive(Clone, Debug, Default)]
pub struct Screen {
    pub id: String,
    pub entries: Vec<Entry>,
    pub caps: BTreeMap<String, Caps>,
    pub prefs: Prefs,
    pub last_seen: i64,
    pub probing: bool,
}

/// The chosen view of a screen (api.md §5.1).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct View {
    pub name: String,
    pub kind: String,
    pub trust: String,
    pub verified: bool,
    pub routes: BTreeMap<String, String>,
    pub modes: Vec<String>,
    pub default_mode: String,
    pub route: String,
    pub media_only: bool,
    pub needs_code: bool,
    pub audio: bool,
    pub input: Vec<String>,
    pub available: bool,
    pub reason: String,
    pub protocols: Vec<String>,
}

pub fn class_rank(class: &str) -> u8 {
    match class {
        "beam" => 0,
        "native" => 1,
        "receiver-app" => 2,
        "media" => 3,
        _ => 4,
    }
}

fn latency_rank(l: &str) -> u8 {
    match l {
        "low" => 0,
        "normal" | "" => 1,
        _ => 2,
    }
}

fn trust_rank(t: &str) -> u8 {
    match t {
        "mine" => 0,
        "contact" => 1,
        "known" => 2,
        "everyone" => 3,
        _ => 4,
    }
}

/// Names compared for an ip-only match: lower case, punctuation gone, trailing protocol/model words dropped.
pub fn normalise(name: &str) -> String {
    let lower = name.to_lowercase();
    let mut cleaned: String = lower.chars().map(|c| if c.is_alphanumeric() { c } else { ' ' }).collect();
    loop {
        let words: Vec<&str> = cleaned.split_whitespace().collect();
        match words.last() {
            Some(w) if words.len() > 1 && ["airplay", "tv", "cast", "chromecast", "dlna", "miracast", "roku", "dial", "screen"].contains(w) => {
                cleaned = words[..words.len() - 1].join(" ");
            }
            _ => return words.join(" "),
        }
    }
}

fn strong(ids: &[String]) -> impl Iterator<Item = &String> {
    ids.iter().filter(|i| STRONG.iter().any(|t| i.split_once(':').map(|(k, _)| k == *t).unwrap_or(false)))
}

/// Whether two identifier sets (with names) are the same physical screen (routes.md §3).
pub fn same(a_ids: &[String], a_name: &str, b_ids: &[String], b_name: &str) -> bool {
    if strong(a_ids).any(|i| b_ids.contains(i)) {
        return true;
    }
    let ip = |ids: &[String]| ids.iter().filter(|i| i.starts_with("ip:")).cloned().collect::<BTreeSet<_>>();
    !ip(a_ids).is_disjoint(&ip(b_ids)) && normalise(a_name) == normalise(b_name) && !normalise(a_name).is_empty()
}

pub struct Table {
    path: Option<PathBuf>,
    known: BTreeMap<String, Known>,
    pub screens: BTreeMap<String, Screen>,
}

impl Table {
    pub fn load(dir: Option<&Path>) -> Table {
        let path = dir.map(|d| d.join("screens.json"));
        let stored: Stored = path.as_ref().and_then(|p| store::read_json(p).ok().flatten()).unwrap_or_default();
        let cutoff = crate::core::now() - KEEP_UNSEEN;
        let known = stored.screens.into_iter().filter(|k| k.last_seen >= cutoff || k.prefs.pinned).map(|k| (k.id.clone(), k)).collect();
        Table { path, known, screens: BTreeMap::new() }
    }

    fn save(&self) {
        if let Some(p) = &self.path {
            let _ = store::write_json_private(p, &Stored { v: 1, screens: self.known.values().cloned().collect() });
        }
    }

    fn ids_of(entries: &[Entry]) -> Vec<String> {
        let mut ids: Vec<String> = entries.iter().flat_map(|e| e.identifiers.iter().cloned()).collect();
        ids.extend(entries.iter().flat_map(|e| e.addresses.iter().map(|a| format!("ip:{a}"))));
        ids.sort();
        ids.dedup();
        ids
    }

    fn new_id(ids: &[String], name: &str) -> String {
        let seed = strong(ids).next().cloned().unwrap_or_else(|| {
            let mut r = [0u8; 16];
            rand::RngCore::fill_bytes(&mut rand::rngs::OsRng, &mut r);
            format!("random:{}:{}", name, store::b64(&r))
        });
        let h = Sha256::digest(seed.as_bytes());
        format!("scr-{}", h[..8].iter().map(|b| format!("{b:02x}")).collect::<String>())
    }

    /// Put one route entry in the table; returns the ids whose screens changed (merges may empty one: removed).
    pub fn upsert(&mut self, entry: Entry) -> (Vec<String>, Vec<String>) {
        let mut changed = vec![];
        let mut removed = vec![];
        // Take the entry out of wherever it was. What was probed stays: a route tells of its screens again and again.
        let mut probed = None;
        if let Some(old) = self.locate(&entry.route, &entry.endpoint_id) {
            let s = self.screens.get_mut(&old).unwrap();
            probed = s.caps.get(&entry.route).cloned();
            s.entries.retain(|e| !(e.route == entry.route && e.endpoint_id == entry.endpoint_id));
            if s.entries.is_empty() {
                self.screens.remove(&old);
                removed.push(old);
            } else {
                changed.push(old);
            }
        }
        let mut ids = Self::ids_of(std::slice::from_ref(&entry));
        // Join every live screen it matches (merging them if it bridges two).
        let matches: Vec<String> = self
            .screens
            .values()
            .filter(|s| same(&ids, &entry.name, &Self::ids_of(&s.entries), &s.entries[0].name))
            .map(|s| s.id.clone())
            .collect();
        let target = if let Some(first) = matches.first().cloned() {
            for other in &matches[1..] {
                let o = self.screens.remove(other).unwrap();
                let t = self.screens.get_mut(&first).unwrap();
                t.entries.extend(o.entries);
                t.caps.extend(o.caps);
                removed.push(other.clone());
            }
            first
        } else {
            // A screen seen before keeps its id and preferences.
            let id = self
                .known
                .values()
                .find(|k| same(&ids, &entry.name, &k.identifiers.iter().cloned().collect::<Vec<_>>(), &k.name))
                .map(|k| k.id.clone())
                .unwrap_or_else(|| Self::new_id(&ids, &entry.name));
            let prefs = self.known.get(&id).map(|k| k.prefs.clone()).unwrap_or_default();
            self.screens.insert(id.clone(), Screen { id: id.clone(), prefs, ..Default::default() });
            id
        };
        let now = crate::core::now();
        let s = self.screens.get_mut(&target).unwrap();
        if let Some(caps) = probed {
            s.caps.entry(entry.route.clone()).or_insert(caps);
        }
        s.entries.push(entry);
        s.last_seen = now;
        ids = Self::ids_of(&s.entries);
        let k = self.known.entry(target.clone()).or_insert_with(|| Known { id: target.clone(), ..Default::default() });
        k.name = s.entries[0].name.clone();
        k.identifiers.extend(ids);
        k.prefs = s.prefs.clone();
        k.last_seen = now;
        removed.retain(|r| *r != target);
        changed.retain(|c| *c != target && !removed.contains(c));
        changed.push(target);
        self.save();
        (changed, removed)
    }

    /// A route stopped reporting an endpoint.
    pub fn remove(&mut self, route: &str, endpoint_id: &str) -> (Vec<String>, Vec<String>) {
        let Some(id) = self.locate(route, endpoint_id) else { return (vec![], vec![]) };
        let s = self.screens.get_mut(&id).unwrap();
        s.entries.retain(|e| !(e.route == route && e.endpoint_id == endpoint_id));
        s.caps.remove(route);
        if s.entries.is_empty() {
            self.screens.remove(&id);
            (vec![], vec![id])
        } else {
            (vec![id], vec![])
        }
    }

    /// Every entry of a route went away (route exited).
    pub fn drop_route(&mut self, route: &str) -> (Vec<String>, Vec<String>) {
        let eps: Vec<String> = self.screens.values().flat_map(|s| s.entries.iter()).filter(|e| e.route == route).map(|e| e.endpoint_id.clone()).collect();
        let (mut c, mut r) = (vec![], vec![]);
        for ep in eps {
            let (c1, r1) = self.remove(route, &ep);
            c.extend(c1);
            r.extend(r1);
        }
        c.retain(|x| !r.contains(x));
        c.dedup();
        (c, r)
    }

    pub fn locate(&self, route: &str, endpoint_id: &str) -> Option<String> {
        self.screens.values().find(|s| s.entries.iter().any(|e| e.route == route && e.endpoint_id == endpoint_id)).map(|s| s.id.clone())
    }

    pub fn set_caps(&mut self, id: &str, route: &str, caps: Caps) -> bool {
        match self.screens.get_mut(id) {
            Some(s) => s.caps.insert(route.into(), caps.clone()) != Some(caps),
            None => false,
        }
    }

    pub fn set_prefs(&mut self, id: &str, f: impl FnOnce(&mut Prefs)) -> bool {
        let Some(s) = self.screens.get_mut(id) else {
            return match self.known.get_mut(id) {
                Some(k) => {
                    f(&mut k.prefs);
                    self.save();
                    true
                }
                None => false,
            };
        };
        f(&mut s.prefs);
        if let Some(k) = self.known.get_mut(id) {
            k.prefs = s.prefs.clone();
        }
        self.save();
        true
    }

    /// Forget a screen: its id, preferences and cached probes. Live entries come back under a new id.
    pub fn forget(&mut self, id: &str) -> bool {
        let had = self.known.remove(id).is_some() | self.screens.contains_key(id);
        if let Some(s) = self.screens.get_mut(id) {
            s.caps.clear();
            s.prefs = Prefs::default();
        }
        self.save();
        had
    }

    /// Route choice and the screen dictionary's values (routes.md §4, api.md §5.1).
    pub fn view(&self, id: &str, meta: &BTreeMap<String, RouteMeta>) -> Option<View> {
        let s = self.screens.get(id)?;
        let now = crate::core::now();
        let lead = s.entries.iter().min_by_key(|e| (trust_rank(&e.trust), class_rank(meta.get(&e.route).map(|m| m.class.as_str()).unwrap_or(""))))?;
        let mut v = View { name: lead.name.clone(), kind: lead.kind.clone(), trust: lead.trust.clone(), verified: lead.verified, ..Default::default() };
        if v.kind.is_empty() {
            v.kind = "other".into();
        }
        if v.trust.is_empty() {
            v.trust = "other".into();
        }
        let modes_of = |e: &Entry| -> (Vec<String>, Option<&Caps>) {
            match s.caps.get(&e.route).filter(|c| c.ready && now - c.at < PROBE_TTL) {
                Some(c) => (c.modes.clone(), Some(c)),
                None => (e.modes_hint.clone(), None),
            }
        };
        let live: Vec<&Entry> = s.entries.iter().filter(|e| e.available).collect();
        for mode in MODES {
            let mut best: Option<(&Entry, (u8, i32, u8))> = None;
            for e in &live {
                let (modes, caps) = modes_of(e);
                if !modes.iter().any(|m| m == mode) {
                    continue;
                }
                let m = meta.get(&e.route).cloned().unwrap_or_default();
                let mut key = (class_rank(&m.class), m.priority, latency_rank(caps.map(|c| c.latency.as_str()).unwrap_or("")));
                if s.prefs.route == e.route {
                    key = (0, i32::MIN, 0);
                }
                if best.as_ref().map(|(_, k)| key < *k).unwrap_or(true) {
                    best = Some((e, key));
                }
            }
            if let Some((e, _)) = best {
                v.routes.insert(mode.into(), e.route.clone());
                v.modes.push(mode.into());
            }
        }
        v.default_mode = if !s.prefs.preferred_mode.is_empty() && v.modes.contains(&s.prefs.preferred_mode) {
            s.prefs.preferred_mode.clone()
        } else if v.modes.iter().any(|m| m == "mirror") {
            "mirror".into()
        } else {
            v.modes.first().cloned().unwrap_or_default()
        };
        v.route = v.routes.get(&v.default_mode).cloned().unwrap_or_default();
        v.media_only = !v.modes.is_empty() && !v.modes.iter().any(|m| m == "mirror");
        if let Some(c) = s.caps.get(&v.route) {
            v.needs_code = matches!(c.pairing.as_str(), "pin" | "code" | "room-code" | "homekit");
            v.audio = c.audio;
            v.input = c.input.clone();
        }
        v.available = !live.is_empty() && !v.modes.is_empty();
        v.reason = if v.available {
            String::new()
        } else if live.is_empty() {
            s.entries.iter().map(|e| e.reason.clone()).find(|r| !r.is_empty()).unwrap_or_else(|| "offline".into())
        } else {
            "route-unavailable".into()
        };
        let mut protocols: BTreeSet<String> = BTreeSet::new();
        for e in &s.entries {
            match meta.get(&e.route) {
                Some(m) if !m.protocols.is_empty() => protocols.extend(m.protocols.iter().cloned()),
                _ => {
                    protocols.insert(e.route.clone());
                }
            }
        }
        v.protocols = protocols.into_iter().collect();
        Some(v)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn e(route: &str, ep: &str, name: &str, ids: &[&str], addr: &str, modes: &[&str]) -> Entry {
        Entry {
            route: route.into(),
            endpoint_id: ep.into(),
            name: name.into(),
            kind: "tv".into(),
            identifiers: ids.iter().map(|s| s.to_string()).collect(),
            addresses: if addr.is_empty() { vec![] } else { vec![addr.into()] },
            available: true,
            modes_hint: modes.iter().map(|s| s.to_string()).collect(),
            ..Default::default()
        }
    }

    fn meta() -> BTreeMap<String, RouteMeta> {
        let m = |c: &str, p| RouteMeta { class: c.into(), priority: p, protocols: vec![] };
        [("beam", m("beam", 0)), ("googlecast", m("native", 10)), ("miracast", m("native", 20)), ("dlna", m("media", 10))]
            .into_iter()
            .map(|(k, v)| (k.to_string(), v))
            .collect()
    }

    #[test]
    fn names_normalise() {
        assert_eq!(normalise("Living Room TV (AirPlay)"), "living room");
        assert_eq!(normalise("[TV] Samsung Q80"), "tv samsung q80");
        assert_eq!(normalise("TV"), "tv");
    }

    #[test]
    fn merge_by_strong_id_and_ip_name_and_keep_ids() {
        let dir = std::env::temp_dir().join(format!("nearbyd-screens-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let mut t = Table::load(Some(&dir));
        t.upsert(e("googlecast", "g1", "Living Room", &["uuid:abc"], "192.0.2.5", &["mirror", "media"]));
        t.upsert(e("dlna", "d1", "Living Room TV", &["uuid:abc"], "", &["media"]));
        t.upsert(e("miracast", "m1", "living room (Miracast)", &[], "192.0.2.5", &["mirror"]));
        t.upsert(e("dlna", "d2", "Kitchen", &["uuid:zzz"], "192.0.2.5", &["media"]));
        assert_eq!(t.screens.len(), 2, "same ip, other name and id: a separate screen");
        let id = t.locate("googlecast", "g1").unwrap();
        assert_eq!(t.locate("miracast", "m1").as_deref(), Some(id.as_str()));
        let v = t.view(&id, &meta()).unwrap();
        assert_eq!(v.routes.get("mirror").map(String::as_str), Some("googlecast"));
        assert_eq!(v.routes.get("media").map(String::as_str), Some("googlecast"));
        assert_eq!((v.default_mode.as_str(), v.media_only, v.available), ("mirror", false, true));
        // Probe says miracast is low latency and googlecast can't mirror now: mirror moves to miracast.
        t.set_caps(&id, "googlecast", Caps { modes: vec!["media".into()], ready: true, at: crate::core::now(), ..Default::default() });
        assert_eq!(t.view(&id, &meta()).unwrap().routes.get("mirror").map(String::as_str), Some("miracast"));
        // Preference forces a route that can do the mode.
        t.set_prefs(&id, |p| { p.route = "dlna".into(); p.pinned = true; });
        assert_eq!(t.view(&id, &meta()).unwrap().routes.get("media").map(String::as_str), Some("dlna"));
        // Restart: same id and preferences.
        let mut t2 = Table::load(Some(&dir));
        t2.upsert(e("dlna", "d9", "Living Room TV", &["uuid:abc"], "", &["media"]));
        let id2 = t2.locate("dlna", "d9").unwrap();
        assert_eq!(id2, id);
        assert!(t2.screens[&id2].prefs.pinned);
        // Removal.
        let (_, removed) = t2.remove("dlna", "d9");
        assert_eq!(removed, vec![id.clone()]);
        assert!(t.forget(&id));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn a_screen_told_of_again_keeps_what_was_probed() {
        let mut t = Table::load(None);
        t.upsert(e("googlecast", "g1", "Living Room", &["uuid:abc"], "192.0.2.5", &["mirror"]));
        let id = t.locate("googlecast", "g1").unwrap();
        t.set_caps(&id, "googlecast", Caps { modes: vec!["mirror".into()], audio: true, ready: true, at: crate::core::now(), ..Default::default() });
        t.upsert(e("googlecast", "g1", "Living Room", &["uuid:abc"], "192.0.2.6", &["mirror"]));
        assert!(t.view(&id, &meta()).unwrap().audio);
        t.remove("googlecast", "g1");
        t.upsert(e("googlecast", "g1", "Living Room", &["uuid:abc"], "192.0.2.6", &["mirror"]));
        assert!(!t.view(&id, &meta()).unwrap().audio, "gone in between: probed anew");
    }

    #[test]
    fn media_only_and_unavailable() {
        let mut t = Table::load(None);
        t.upsert(e("dlna", "d1", "Speaker", &["uuid:s"], "", &["media"]));
        let id = t.locate("dlna", "d1").unwrap();
        let v = t.view(&id, &meta()).unwrap();
        assert!(v.media_only);
        assert_eq!(v.trust, "other");
        let mut gone = e("dlna", "d1", "Speaker", &["uuid:s"], "", &["media"]);
        gone.available = false;
        gone.reason = "offline".into();
        t.upsert(gone);
        let v = t.view(&id, &meta()).unwrap();
        assert_eq!((v.available, v.reason.as_str()), (false, "offline"));
    }

    #[test]
    fn bridging_entry_merges_two_screens() {
        let mut t = Table::load(None);
        t.upsert(e("googlecast", "g", "A", &["uuid:1"], "", &["mirror"]));
        t.upsert(e("dlna", "d", "A", &["mac:aa:bb"], "", &["media"]));
        assert_eq!(t.screens.len(), 2);
        let (_, removed) = t.upsert(e("miracast", "m", "A", &["uuid:1", "mac:aa:bb"], "", &["mirror"]));
        assert_eq!((t.screens.len(), removed.len()), (1, 1));
    }
}
