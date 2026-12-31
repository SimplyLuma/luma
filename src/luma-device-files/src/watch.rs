// SPDX-License-Identifier: Apache-2.0
//! Which drives are here, by the kernel's list of what is mounted and udev's records; `drives.rs` says what each one is.
//! News comes as events, from that list and from UDisks2; between them nothing runs and no drive is touched.
use crate::drives::Facts;
use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::sync::Notify;

type Props = HashMap<String, String>;

#[derive(Debug, PartialEq)]
struct Mount { id: u32, dev: String, root: String, at: String, kind: String, source: String, /// Closed for writing by the system, not by whoever mounted it.
               hurt: bool }

/// `\040` is a space.
pub fn plain(s: &str) -> String {
    let (b, mut out, mut i) = (s.as_bytes(), vec![], 0);
    while i < b.len() {
        match (b[i] == b'\\').then(|| s.get(i + 1..i + 4).and_then(|o| u8::from_str_radix(o, 8).ok())).flatten() { Some(c) => { out.push(c); i += 4; } None => { out.push(b[i]); i += 1; } }
    }
    String::from_utf8_lossy(&out).into_owned()
}
fn mounts(info: &str) -> Vec<Mount> {
    info.lines().filter_map(|l| {
        let (a, b) = l.split_once(" - ")?;
        let (a, mut b): (Vec<&str>, _) = (a.split(' ').collect(), b.split(' '));
        Some(Mount { id: a.first()?.parse().ok()?, dev: a.get(2)?.to_string(), root: plain(a.get(3)?), at: plain(a.get(4)?), kind: b.next()?.into(), source: plain(b.next()?), hurt: a.get(5)?.split(',').any(|o| o == "rw") && b.next()?.split(',').any(|o| o == "ro" || o == "emergency_ro") })
    }).collect()
}

fn record(udev: &Path, which: &str) -> Props {
    std::fs::read_to_string(udev.join(which)).unwrap_or_default().lines().filter_map(|l| l.strip_prefix("E:")?.split_once('=')).map(|(k, v)| (k.into(), v.into())).collect()
}
fn word(p: PathBuf) -> String { std::fs::read_to_string(p).unwrap_or_default().trim().to_string() }

/// The names at the top of a drive, read once for each time it is mounted.
fn top(at: &str) -> BTreeSet<String> {
    let names = |p: &Path| -> Vec<String> { std::fs::read_dir(p).into_iter().flatten().take(4096).filter_map(|e| Some(e.ok()?.file_name().to_str()?.to_string())).collect() };
    let (mut out, mut homes) = (BTreeSet::new(), 0);
    for n in names(Path::new(at)) {
        if n.eq_ignore_ascii_case("users") || n.eq_ignore_ascii_case("home") { out.extend(names(&Path::new(at).join(&n)).into_iter().map(|p| format!("{n}/{p}"))); }
        // A disk that is a /home, or a copy of one. Few are looked into: it may be a slow drive with many folders.
        if homes < 64 && !n.starts_with('.') && Path::new(at).join(&n).is_dir() {
            homes += 1;
            if [".bashrc", ".bash_profile", ".profile", ".zshrc", "NTUSER.DAT"].iter().any(|f| Path::new(at).join(&n).join(f).symlink_metadata().is_ok()) { out.insert(format!("person/{n}")); }
        }
        out.insert(n);
    }
    out
}

pub struct Watch { sys: PathBuf, udev: PathBuf, info: PathBuf, tops: HashMap<(u32, String), BTreeSet<String>> }
impl Default for Watch { fn default() -> Watch { Watch { sys: "/sys".into(), udev: "/run/udev/data".into(), info: "/proc/self/mountinfo".into(), tops: HashMap::new() } } }

impl Watch {
    pub fn look(&mut self) -> Vec<Facts> {
        let all = mounts(&std::fs::read_to_string(&self.info).unwrap_or_default());
        let (mut out, mut tops) = (vec![], HashMap::new());
        let mut nodes: Vec<_> = std::fs::read_dir(self.sys.join("class/block")).into_iter().flatten().flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect();
        nodes.sort();
        for node in nodes {
            let dir = self.sys.join("class/block").join(&node);
            let Ok(real) = dir.canonicalize() else { continue };
            let below = self.below(&real, 0);
            let own = record(&self.udev, &format!("b{}", word(real.join("dev"))));
            // Unlocked: what is inside is a disk of its own, and this one's number is found below it.
            if own.get("ID_FS_USAGE").is_some_and(|u| u == "crypto") && real.join("holders").read_dir().is_ok_and(|mut d| d.next().is_some()) { continue; }
            let dev = word(real.join("dev"));
            // Btrfs has a number of its own in this list; there the source says it.
            let hit = |m: &&Mount| m.dev == dev || m.dev.starts_with("0:") && m.source.starts_with("/dev/") && Path::new(&m.source).canonicalize().map_or_else(|_| m.source.ends_with(&format!("/{node}")), |p| p.file_name().is_some_and(|n| n == node.as_str()));
            let here: Vec<&Mount> = all.iter().filter(hit).collect();
            // One place of the system's is enough to be the system's. Otherwise the whole disk, not one folder of it.
            let m = here.iter().find(|m| crate::drives::system_place(&m.at)).or_else(|| here.iter().find(|m| m.root == "/")).or(here.first());
            let parent = real.parent().filter(|p| p.join("removable").exists()).unwrap_or(&real);
            let usb = real.ancestors().find(|p| p.join("idVendor").exists()).map(|p| {
                let mut u = word(p.join("dev")).split_once(':').map(|(_, n)| record(&self.udev, &format!("c189:{n}"))).unwrap_or_default();
                u.entry("ID_VENDOR_ID".into()).or_insert_with(|| word(p.join("idVendor")));
                u
            }).unwrap_or_default();
            let mut f = Facts { own, usb, below, removable: word(parent.join("removable")) == "1", size: word(real.join("size")).parse::<u64>().unwrap_or(0) * 512, node, ..Default::default() };
            if let Some(m) = m {
                (f.at, f.mounted_as, f.hurt, f.mounted) = (m.at.clone(), m.kind.clone(), m.hurt, m.id);
                if !crate::drives::system_place(&m.at) { let k = (m.id, m.at.clone()); f.top = self.tops.remove(&k).unwrap_or_else(|| top(&m.at)); tops.insert(k, f.top.clone()); }
            }
            out.push(f);
        }
        for m in all.iter().filter(|m| crate::drives::network(&m.kind)) {
            if !out.iter().any(|f| f.node == m.source) { out.push(Facts { node: m.source.clone(), at: m.at.clone(), mounted_as: m.kind.clone(), ..Default::default() }); }
        }
        self.tops = tops;
        out
    }
    fn below(&self, dir: &Path, deep: u32) -> Vec<Props> {
        let mut out = vec![];
        for e in dir.join("slaves").read_dir().into_iter().flatten().flatten() {
            let Ok(p) = e.path().canonicalize() else { continue };
            out.push(record(&self.udev, &format!("b{}", word(p.join("dev")))));
            if deep < 8 { out.extend(self.below(&p, deep + 1)); }
        }
        out
    }
}

/// Wakes `news` when something was plugged in, pulled out, mounted, locked or unlocked.
pub async fn hear(news: Arc<Notify>) {
    use tokio::io::{unix::AsyncFd, Interest};
    let mounts = async {
        match std::fs::File::open("/proc/self/mountinfo").and_then(|f| AsyncFd::with_interest(f, Interest::PRIORITY)) {
            Ok(f) => while let Ok(mut g) = f.ready(Interest::PRIORITY).await { g.clear_ready(); news.notify_one(); },
            Err(e) => log::error!("drives plugged in later aren't noticed: {e}"),
        }
    };
    tokio::join!(mounts, plugged(&news));
}
async fn plugged(news: &Notify) {
    use futures_util::StreamExt;
    let Ok(bus) = zbus::Connection::system().await else { return };
    let rule = "type='signal',sender='org.freedesktop.UDisks2',path_namespace='/org/freedesktop/UDisks2'";
    let Ok(mut heard) = zbus::MessageStream::for_match_rule(rule, &bus, Some(64)).await else { return };
    while let Some(m) = heard.next().await {
        // How warm a disk is, is no news here.
        let Ok(m) = m else { continue };
        let what: Option<String> = m.body().deserialize::<(String, HashMap<String, zbus::zvariant::OwnedValue>, Vec<String>)>().ok().map(|b| b.0);
        if what.is_none_or(|w| w.ends_with(".Block") || w.ends_with(".Filesystem") || w.ends_with(".Encrypted")) { news.notify_one(); }
    }
}

/// Closes a drive, has it repaired and opens it again: what is on it stays, only its tables are put right.
pub async fn mend(node: &str) -> Result<bool, zbus::Error> {
    let bus = zbus::Connection::system().await?;
    let path = format!("/org/freedesktop/UDisks2/block_devices/{}", node.replace('-', "_2d"));
    let how = || HashMap::from([("auth.no_user_interaction", zbus::zvariant::Value::from(true))]);
    let ask = |what: &'static str| { let (b, p) = (bus.clone(), path.clone()); async move { b.call_method(Some("org.freedesktop.UDisks2"), p.as_str(), Some("org.freedesktop.UDisks2.Filesystem"), what, &(how(),)).await } };
    let mut tries = 0;
    while let Err(e) = ask("Unmount").await { tries += 1; if tries > 10 { return Err(e); } tokio::time::sleep(std::time::Duration::from_secs(1)).await; }
    let r = ask("Repair").await.and_then(|m| m.body().deserialize::<bool>());
    // Also when it couldn't be repaired: then it can still be read. The desktop may have been quicker.
    if let Err(e) = ask("Mount").await { log::info!("{node}: {e}"); }
    r
}

/// A disk inside this computer that was open before: opened as Filer would, if that needs no question.
pub async fn open(node: &str) -> bool {
    let Ok(bus) = zbus::Connection::system().await else { return false };
    let how = HashMap::from([("auth.no_user_interaction", zbus::zvariant::Value::from(true))]);
    let path = format!("/org/freedesktop/UDisks2/block_devices/{}", node.replace('-', "_2d"));
    bus.call_method(Some("org.freedesktop.UDisks2"), path.as_str(), Some("org.freedesktop.UDisks2.Filesystem"), "Mount", &(how,)).await.inspect_err(|e| log::info!("{node} stays closed: {e}")).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::drives::{Book, Class, Why};
    use std::os::unix::fs::symlink;

    /// A made-up /sys, /run/udev and mount table: a USB disk, a locked disk that is open, a Btrfs, the system, a server.
    struct Fake(PathBuf);
    impl Fake {
        fn new(n: &str) -> Fake { let p = std::env::temp_dir().join(format!("watch-{n}-{}", std::process::id())); let _ = std::fs::remove_dir_all(&p); std::fs::create_dir_all(p.join("sys/class/block")).unwrap(); std::fs::create_dir_all(p.join("udev")).unwrap(); Fake(p.canonicalize().unwrap()) }
        fn put(&self, f: &str, s: &str) { let p = self.0.join(f); std::fs::create_dir_all(p.parent().unwrap()).unwrap(); std::fs::write(p, s).unwrap(); }
        fn disk(&self, dir: &str, dev: &str, gb: u64, props: &str) {
            let n = dir.rsplit('/').next().unwrap();
            self.put(&format!("sys/devices/{dir}/dev"), dev); self.put(&format!("sys/devices/{dir}/size"), &(gb * 1_000_000_000 / 512).to_string());
            self.put(&format!("udev/b{dev}"), &props.split(' ').map(|p| format!("E:{p}\n")).collect::<String>());
            symlink(self.0.join("sys/devices").join(dir), self.0.join("sys/class/block").join(n)).unwrap();
        }
        fn watch(&self) -> Watch { Watch { sys: self.0.join("sys"), udev: self.0.join("udev"), info: self.0.join("mountinfo"), tops: HashMap::new() } }
    }
    impl Drop for Fake { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }

    /// `Wants=` starts a unit also when the condition of the one that wants it says no.
    #[test]
    fn starts_when_needed() {
        let (on, main) = (include_str!("../data/luma-device-files-on.service"), include_str!("../data/luma-device-files.service"));
        assert!(!on.lines().any(|l| ["Wants=", "Requires=", "BindsTo=", "Upholds="].iter().any(|k| l.starts_with(k))) && on.contains("\nConditionPathExists=%S/luma-device-files/on\n"));
        assert!(!main.contains("[Install]") && main.contains("\nConditionPathExists=%D/luma/connect/device.json\n") && main.contains("\nExecStopPost="));
    }
    #[test]
    fn looks() {
        let f = Fake::new("looks");
        f.put("sys/devices/usb1/1-2/idVendor", "04e8\n"); f.put("sys/devices/usb1/1-2/dev", "189:5\n");
        f.put("udev/c189:5", "E:ID_VENDOR=Samsung\nE:ID_MODEL=PSSD_T7\nE:ID_VENDOR_ID=04e8\nE:ID_USB_INTERFACES=:080650:\n");
        f.put("sys/devices/usb1/1-2/sda/removable", "0\n");
        f.disk("usb1/1-2/sda/sda1", "8:1", 1000, "ID_FS_TYPE=exfat ID_FS_USAGE=filesystem ID_FS_UUID=1111-2222 ID_FS_LABEL=Films");
        f.disk("pci/nvme0n1/nvme0n1p3", "259:3", 500, "ID_FS_TYPE=btrfs ID_FS_USAGE=filesystem ID_FS_UUID=aaaaaaaa-0000-4000-8000-000000000001");
        f.disk("pci/sdb/sdb1", "8:17", 4000, "ID_FS_TYPE=crypto_LUKS ID_FS_USAGE=crypto ID_FS_UUID=aaaaaaaa-0000-4000-8000-000000000002");
        f.disk("virtual/dm-1", "253:1", 4000, "ID_FS_TYPE=btrfs ID_FS_USAGE=filesystem ID_FS_UUID=aaaaaaaa-0000-4000-8000-000000000003 ID_FS_LABEL=Vault");
        f.put("sys/devices/pci/sdb/sdb1/holders/dm-1", ""); f.put("sys/devices/virtual/dm-1/slaves/x", "");
        std::fs::remove_file(f.0.join("sys/devices/virtual/dm-1/slaves/x")).unwrap(); symlink(f.0.join("sys/devices/pci/sdb/sdb1"), f.0.join("sys/devices/virtual/dm-1/slaves/sdb1")).unwrap();
        let films = f.0.join("My Films"); f.put("My Films/a", ""); f.put("vault/Users/maya/x", "");
        f.put("mountinfo", &format!("21 1 0:33 /root / rw shared:1 - btrfs /dev/nvme0n1p3 rw\n22 21 0:33 /home /var/home rw - btrfs /dev/nvme0n1p3 rw\n40 21 8:1 / {} rw - exfat /dev/sda1 rw\n41 21 0:50 / {} rw - btrfs /dev/dm-1 rw\n50 21 0:61 / /mnt/work rw - cifs //server/share rw\n51 21 0:62 / /x rw - fuse.luma-device luma-device rw\n", films.display().to_string().replace(' ', "\\040"), f.0.join("vault").display()));
        let mut w = f.watch();
        let all = w.look();
        let (out, tell) = Book::default().look(1, &all, &["maya"]);
        let by = |n: &str| out.iter().find(|d| d.name == n).unwrap_or_else(|| panic!("{n} in {out:?}"));
        assert_eq!(out.len(), 3, "{out:?}");
        assert!(by("Films").shared && by("Films").at == films.display().to_string() && by("Films").id.starts_with("fs:1111-2222"));
        assert_eq!((by("Vault").id.as_str(), by("Vault").shared), ("lock:aaaaaaaa-0000-4000-8000-000000000002", true));
        assert_eq!((by("share").off, by("share").shared), (Some(Why::Network), false));
        assert_eq!(tell.iter().map(|d| d.name.as_str()).collect::<Vec<_>>(), ["Films"], "said once, and only about what can be pulled out");
        assert!(all.iter().any(|f| f.top.contains("Users/maya")));
        // Not touched again while it stays mounted.
        std::fs::remove_file(films.join("a")).unwrap();
        assert!(w.look().iter().any(|f| f.top.contains("a")));
        assert_eq!(crate::drives::class(&Facts { node: "sda1".into(), at: "/var/lib/containers".into(), own: all.iter().find(|f| f.node == "sda1").unwrap().own.clone(), ..Default::default() }, &[]), Class::Part);
    }
}
