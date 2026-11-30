// SPDX-License-Identifier: Apache-2.0
//! Route plug-in descriptors and the caller check for org.projectluma.Beam1.RouteHost (docs/beam/routes.md §1).

use std::collections::{BTreeMap, HashMap};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

use zbus::zvariant::{OwnedValue, Value};

use super::screens::{Caps, Entry, RouteMeta};

pub const ROUTE_PATH: &str = "/org/projectluma/Beam1/Route";
pub const ROUTE_IFACE: &str = "org.projectluma.Beam1.Route";

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Descriptor {
    pub name: String,
    pub bus_name: String,
    pub exec: PathBuf,
    pub direction: String,
    pub class: String,
    pub priority: i32,
    pub protocols: Vec<String>,
    pub modes: Vec<String>,
}

impl Descriptor {
    pub fn meta(&self) -> RouteMeta {
        RouteMeta { class: self.class.clone(), priority: self.priority, protocols: self.protocols.clone() }
    }
}

/// GKeyFile `[Route]` group; None when a required key is missing or a value is out of range.
pub fn parse(text: &str) -> Option<Descriptor> {
    let mut in_group = false;
    let mut kv = HashMap::new();
    for line in text.lines().map(str::trim) {
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') {
            in_group = line == "[Route]";
            continue;
        }
        if let (true, Some((k, v))) = (in_group, line.split_once('=')) {
            kv.insert(k.trim().to_string(), v.trim().to_string());
        }
    }
    let list = |k: &str| kv.get(k).map(|v| v.split(';').filter(|s| !s.is_empty()).map(String::from).collect()).unwrap_or_default();
    let d = Descriptor {
        name: kv.get("Name")?.clone(),
        bus_name: kv.get("BusName")?.clone(),
        exec: PathBuf::from(kv.get("Exec")?),
        direction: kv.get("Direction").cloned().unwrap_or_else(|| "out".into()),
        class: kv.get("Class").cloned().unwrap_or_else(|| "media".into()),
        priority: kv.get("Priority").and_then(|p| p.parse().ok()).unwrap_or(50),
        protocols: list("Protocols"),
        modes: list("Modes"),
    };
    let name_ok = !d.name.is_empty() && d.name.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') && d.name != "beam";
    let ok = name_ok
        && d.bus_name.starts_with("org.projectluma.Beam1.Route.")
        && d.exec.is_absolute()
        && matches!(d.direction.as_str(), "out" | "in")
        && matches!(d.class.as_str(), "beam" | "native" | "receiver-app" | "media")
        && d.class != "beam";
    ok.then_some(d)
}

/// Descriptor directories: /usr/share, then /etc (root-installed local routes). LUMA_NEARBYD_ROUTES replaces
/// both (tests; it is read from the service's own environment only).
pub fn dirs() -> Vec<PathBuf> {
    match std::env::var_os("LUMA_NEARBYD_ROUTES") {
        Some(d) => vec![PathBuf::from(d)],
        None => vec![PathBuf::from("/usr/share/luma-nearbyd/routes"), PathBuf::from("/etc/luma-nearbyd/routes")],
    }
}

pub fn scan(dirs: &[PathBuf]) -> BTreeMap<String, Descriptor> {
    let mut out = BTreeMap::new();
    for dir in dirs {
        let Ok(rd) = std::fs::read_dir(dir) else { continue };
        let mut files: Vec<PathBuf> = rd.flatten().map(|e| e.path()).filter(|p| p.extension().map(|x| x == "route").unwrap_or(false)).collect();
        files.sort();
        for f in files {
            match std::fs::read_to_string(&f).ok().as_deref().and_then(parse) {
                Some(d) => {
                    out.entry(d.name.clone()).or_insert(d);
                }
                None => eprintln!("luma-nearbyd: ignoring route descriptor {}", f.display()),
            }
        }
    }
    out
}

/// The connection's process runs the descriptor's Exec (routes.md §1).
pub fn runs(pid: u32, exec: &Path) -> bool {
    let Ok(exe) = std::fs::read_link(format!("/proc/{pid}/exe")) else { return false };
    if exe == exec {
        return true;
    }
    // Interpreted routes (python3 /usr/libexec/luma-cast-…): the script is argv[1] of an interpreter.
    let Ok(cmd) = std::fs::read(format!("/proc/{pid}/cmdline")) else { return false };
    let args: Vec<&[u8]> = cmd.split(|b| *b == 0).collect();
    let interp = exe.file_name().and_then(|n| n.to_str()).map(|n| n.starts_with("python3") || n == "gjs").unwrap_or(false);
    let script = args.iter().skip(1).find(|a| !a.starts_with(b"-"));
    interp && script.map(|a| Path::new(std::ffi::OsStr::from_bytes(a)) == exec).unwrap_or(false)
}

// ---- a{sv} helpers ----

pub fn s(d: &HashMap<String, OwnedValue>, k: &str) -> String {
    match d.get(k).map(|v| &**v) {
        Some(Value::Str(x)) => x.to_string(),
        _ => String::new(),
    }
}

pub fn b(d: &HashMap<String, OwnedValue>, k: &str, default: bool) -> bool {
    match d.get(k).map(|v| &**v) {
        Some(Value::Bool(x)) => *x,
        _ => default,
    }
}

pub fn strs(d: &HashMap<String, OwnedValue>, k: &str) -> Vec<String> {
    match d.get(k).map(|v| &**v) {
        Some(Value::Array(a)) => a.iter().filter_map(|v| if let Value::Str(x) = v { Some(x.to_string()) } else { None }).collect(),
        _ => vec![],
    }
}

/// A route's screen dictionary (routes.md §2) as a table entry; None without the required keys.
pub fn entry(route: &str, d: &HashMap<String, OwnedValue>) -> Option<Entry> {
    let endpoint_id = s(d, "endpoint_id");
    let name = s(d, "name");
    if endpoint_id.is_empty() || name.is_empty() {
        return None;
    }
    let identifiers = strs(d, "identifiers").into_iter().map(|i| i.to_lowercase()).filter(|i| i.contains(':') && !i.starts_with("nearby:")).collect();
    Some(Entry {
        route: route.into(),
        endpoint_id,
        name,
        kind: s(d, "kind"),
        identifiers,
        addresses: strs(d, "addresses"),
        available: b(d, "available", true),
        reason: s(d, "reason"),
        modes_hint: strs(d, "modes_hint"),
        trust: "other".into(),
        verified: false,
    })
}

pub fn caps(d: &HashMap<String, OwnedValue>) -> Caps {
    Caps {
        modes: strs(d, "modes"),
        audio: b(d, "audio", false),
        input: strs(d, "input"),
        pairing: s(d, "pairing"),
        latency: s(d, "latency"),
        ready: b(d, "ready", false),
        at: crate::core::now(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn descriptor() {
        let d = parse("[Route]\nName=googlecast\nBusName=org.projectluma.Beam1.Route.googlecast\nExec=/usr/libexec/luma-cast-googlecast\nDirection=out\nClass=native\nPriority=10\nProtocols=googlecast\nModes=mirror;media\n").unwrap();
        assert_eq!((d.class.as_str(), d.priority, d.modes.len()), ("native", 10, 2));
        assert!(parse("[Route]\nName=x\nBusName=org.example.X\nExec=/x\n").is_none(), "bus name outside the route namespace");
        assert!(parse("[Route]\nName=beam\nBusName=org.projectluma.Beam1.Route.beam\nExec=/x\nClass=beam\n").is_none(), "beam is built in");
        assert!(parse("[Route]\nName=x\nBusName=org.projectluma.Beam1.Route.x\nExec=relative\n").is_none());
    }

    #[test]
    fn route_entries_never_claim_nearby_ids() {
        let mut d = HashMap::new();
        d.insert("endpoint_id".to_string(), OwnedValue::from(zbus::zvariant::Str::from("e1")));
        d.insert("name".to_string(), OwnedValue::from(zbus::zvariant::Str::from("TV")));
        d.insert("identifiers".to_string(), OwnedValue::try_from(Value::from(vec!["UUID:AB", "nearby:nd-x", "junk"])).unwrap());
        let e = entry("dlna", &d).unwrap();
        assert_eq!(e.identifiers, vec!["uuid:ab".to_string()]);
    }
}
