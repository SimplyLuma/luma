// SPDX-License-Identifier: Apache-2.0
//! Who may borrow from this computer (docs/borrow/wire.md, "Who may borrow"). One function decides,
//! `Grants::allowed`; everything that gives a device something asks it, and asks again whenever
//! `changed` says so. No D-Bus, no network and no wall clock in here: times are CLOCK_BOOTTIME, so
//! setting the clock moves nothing and sleeping counts.
use std::collections::{BTreeMap, HashMap, HashSet};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use luma_borrow_proto::Problem;
use serde::{Deserialize, Serialize};
use tokio::sync::watch;

/// Connect Sync has to have said who the members are within this time. It answers from its own signed copy
/// when the network is away, so this only runs out when the service itself is gone.
pub const MEMBERS_MAX_AGE: Duration = Duration::from_secs(3600);
const MAX_FILE: u64 = 256 * 1024;
const MAX_PAIRS: usize = 256;

pub type Key = [u8; 32];

/// What the viewer says about itself. The host can't check it; the viewer's own luma-borrowd holds to it too.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Lock {
    /// No Environment yet.
    Unsaid,
    /// It has no screen lock.
    None,
    Locked,
    Unlocked,
}

/// The other side: the key its TLS handshake proved, never a name or id it sent.
#[derive(Clone, Copy, Debug)]
pub struct Peer {
    pub key: Key,
    pub lock: Lock,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum For {
    /// To be told `Granted`. Its Environment comes after that.
    Connect,
    /// To see something, to use it, or to know what runs here.
    Show,
    /// To pull a window it sees over the edge of Hop. `hopped`: this computer's Hop shows it this screen now.
    Drag { hopped: bool },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Allowed,
    No(Problem),
}

/// A password check under way. Worth nothing once the device was revoked or removed, or its key changed.
#[derive(Debug)]
pub struct Proof {
    device: String,
    key: Key,
    round: u64,
}

impl Proof {
    pub fn device(&self) -> &str { &self.device }
}

#[derive(Clone, Serialize, Deserialize, PartialEq, Debug)]
struct Pair {
    key: String,
    /// Wall clock, for Settings only.
    since: u64,
}

#[derive(Serialize, Deserialize, Default)]
struct File {
    v: u32,
    /// This device's id in the account the pairs belong to.
    me: String,
    pairs: BTreeMap<String, Pair>,
}

#[derive(Default)]
struct Inner {
    /// The feature and "Allow my devices to borrow".
    on: bool,
    me: String,
    /// The account's other devices; None until Connect Sync said it, and after the sign-in ended.
    members: Option<HashSet<String>>,
    said: Duration,
    /// The key each member offered last. An offer that ran out says nothing; a new key replaces the old one.
    keys: HashMap<String, Key>,
    pairs: BTreeMap<String, Pair>,
    /// Goes up when a device loses its pair, so that a password check from before can't bring it back.
    rounds: HashMap<String, u64>,
}

pub struct Grants {
    inner: Mutex<Inner>,
    file: PathBuf,
    epoch: watch::Sender<u64>,
}

impl Grants {
    /// The pairs of the last run. A file that isn't plainly ours counts as none: the password is asked again.
    pub fn open(file: PathBuf) -> Grants {
        let mut inner = Inner::default();
        match read(&file) {
            Ok(f) => {
                inner.me = f.me;
                inner.pairs = f.pairs;
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) => eprintln!("luma-borrowd: {}: {e}; every device needs the password again", file.display()),
        }
        Grants { inner: Mutex::new(inner), file, epoch: watch::channel(0).0 }
    }

    /// Changes when an answer of `allowed` may have changed.
    pub fn changed(&self) -> watch::Receiver<u64> { self.epoch.subscribe() }
    fn bump(&self) { self.epoch.send_modify(|e| *e += 1) }

    /// May this peer? `now` is `boottime()`.
    pub fn allowed(&self, peer: &Peer, what: For, now: Duration) -> Decision {
        let inner = self.inner.lock().unwrap();
        if !inner.on { return Decision::No(Problem::Off); }
        let Some(device) = inner.member(&peer.key, now) else { return Decision::No(Problem::NotMine) };
        let hopped = what == For::Drag { hopped: true };
        if !hopped && !inner.pairs.get(device).is_some_and(|p| p.key == hex(&peer.key)) { return Decision::No(Problem::NeedPassword); }
        match (peer.lock, what) {
            (Lock::Unlocked, _) | (Lock::Unsaid, For::Connect) => Decision::Allowed,
            (Lock::Unsaid, _) if hopped => Decision::Allowed,
            _ => Decision::No(Problem::ViewerLocked),
        }
    }

    /// The member this key belongs to now. For the handshake and for `Hello.device`.
    pub fn device(&self, key: &Key, now: Duration) -> Option<String> {
        self.inner.lock().unwrap().member(key, now).map(str::to_owned)
    }

    /// Before a password is passed on. Only a member may try, and only when it needs to.
    pub fn begin_proof(&self, peer: &Peer, now: Duration) -> Result<Proof, Problem> {
        match self.allowed(peer, For::Connect, now) {
            Decision::No(Problem::NeedPassword) => {}
            Decision::No(p) => return Err(p),
            Decision::Allowed => return Err(Problem::Protocol),
        }
        let inner = self.inner.lock().unwrap();
        let device = inner.member(&peer.key, now).ok_or(Problem::NotMine)?.to_owned();
        let round = inner.rounds.get(&device).copied().unwrap_or(0);
        Ok(Proof { device, key: peer.key, round })
    }

    /// The password was right. Used up by this; refused when anything about the device changed meanwhile.
    pub fn finish_proof(&self, proof: Proof, now: Duration) -> Result<(), Problem> {
        let mut inner = self.inner.lock().unwrap();
        if !inner.on { return Err(Problem::Off); }
        if inner.member(&proof.key, now) != Some(proof.device.as_str()) { return Err(Problem::NotMine); }
        if inner.rounds.get(&proof.device).copied().unwrap_or(0) != proof.round { return Err(Problem::NeedPassword); }
        if inner.pairs.len() >= MAX_PAIRS && !inner.pairs.contains_key(&proof.device) { return Err(Problem::TooMany); }
        let since = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
        inner.pairs.insert(proof.device, Pair { key: hex(&proof.key), since });
        // Not stored: it holds for this run and the password is asked again after it.
        if let Err(e) = self.store(&inner) { eprintln!("luma-borrowd: {}: {e}", self.file.display()); }
        drop(inner);
        self.bump();
        Ok(())
    }

    /// The device needs the password again. In force when this returns, whatever happens to the file; an error
    /// means it may come back with the next start, and the caller has to say so.
    pub fn revoke(&self, device: &str) -> io::Result<()> {
        let mut inner = self.inner.lock().unwrap();
        inner.lose(device);
        let stored = self.store(&inner);
        drop(inner);
        self.bump();
        stored
    }

    pub fn set_on(&self, on: bool) {
        let mut inner = self.inner.lock().unwrap();
        if std::mem::replace(&mut inner.on, on) == on { return; }
        drop(inner);
        self.bump();
    }

    /// The sign-in: this device's id. Another one, or none: a different account, nothing of the old one holds.
    pub fn set_account(&self, me: &str) {
        let mut inner = self.inner.lock().unwrap();
        if inner.me == me && !me.is_empty() { return; }
        let had: HashSet<String> = inner.pairs.keys().chain(inner.members.iter().flatten()).cloned().collect();
        had.iter().for_each(|d| inner.lose(d));
        (inner.members, inner.keys) = (None, HashMap::new());
        inner.me = me.to_owned();
        if let Err(e) = self.store(&inner) { eprintln!("luma-borrowd: {}: {e}", self.file.display()); }
        drop(inner);
        self.bump();
    }

    /// Connect Sync said who is in the account now (ids of all members, this device among them). A device that
    /// isn't loses its pair for good: when it joins again it needs the password again.
    pub fn set_members(&self, all: &HashSet<String>, now: Duration) {
        let mut inner = self.inner.lock().unwrap();
        if inner.me.is_empty() || !all.contains(&inner.me) { return; }
        let members: HashSet<String> = all.iter().filter(|d| **d != inner.me).cloned().collect();
        let gone: Vec<String> = inner.pairs.keys().filter(|d| !members.contains(*d)).cloned().collect();
        // One without a pair may have a password check under way.
        let left: Vec<String> = inner.members.iter().flatten().filter(|d| !members.contains(*d)).cloned().collect();
        gone.iter().chain(&left).for_each(|d| inner.lose(d));
        inner.keys.retain(|d, _| members.contains(d));
        let same = inner.members.as_ref() == Some(&members) && inner.fresh(now);
        inner.members = Some(members);
        inner.said = now;
        if !gone.is_empty() {
            if let Err(e) = self.store(&inner) { eprintln!("luma-borrowd: {}: {e}", self.file.display()); }
        }
        drop(inner);
        if !same { self.bump(); }
    }

    /// The keys in the members' current offers.
    pub fn set_keys(&self, offers: &[(String, Key)]) {
        let mut inner = self.inner.lock().unwrap();
        let mut changed = false;
        for (device, key) in offers {
            if inner.members.as_ref().is_some_and(|m| m.contains(device)) {
                changed |= inner.keys.insert(device.clone(), *key) != Some(*key);
            }
        }
        drop(inner);
        if changed { self.bump(); }
    }

    /// The members, and whether the password was given for each. For Settings and the Shell.
    pub fn devices(&self) -> Vec<(String, bool)> {
        let inner = self.inner.lock().unwrap();
        let mut v: Vec<_> = inner.members.iter().flatten().map(|d| {
            let granted = inner.pairs.get(d).is_some_and(|p| inner.keys.get(d).map_or(true, |k| hex(k) == p.key));
            (d.clone(), granted)
        }).collect();
        v.sort();
        v
    }

    fn store(&self, inner: &Inner) -> io::Result<()> {
        let f = File { v: 1, me: inner.me.clone(), pairs: inner.pairs.clone() };
        write(&self.file, &serde_json::to_vec(&f)?)
    }
}

impl Inner {
    fn fresh(&self, now: Duration) -> bool { now.checked_sub(self.said).is_some_and(|age| age <= MEMBERS_MAX_AGE) }

    fn member(&self, key: &Key, now: Duration) -> Option<&str> {
        if !self.fresh(now) { return None; }
        let members = self.members.as_ref()?;
        let mut found = self.keys.iter().filter(|(_, k)| *k == key);
        let (device, _) = found.next()?;
        // Two devices that say they have one key: neither is believed.
        (found.next().is_none() && members.contains(device)).then_some(device.as_str())
    }

    fn lose(&mut self, device: &str) {
        self.pairs.remove(device);
        *self.rounds.entry(device.to_owned()).or_default() += 1;
    }
}

pub fn hex(b: &[u8]) -> String { b.iter().map(|x| format!("{x:02x}")).collect() }

/// Time since the start of this computer, sleep included. Nobody can set it.
pub fn boottime() -> Duration {
    let mut t = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: a plain call that fills `t`.
    unsafe { libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut t) };
    Duration::new(t.tv_sec as u64, t.tv_nsec as u32)
}

fn read(path: &Path) -> io::Result<File> {
    let f = std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC).open(path)?;
    let m = f.metadata()?;
    let bad = |s: &str| io::Error::new(io::ErrorKind::InvalidData, s.to_owned());
    // SAFETY: no arguments, can't fail.
    if !m.is_file() || m.uid() != unsafe { libc::geteuid() } || m.mode() & 0o022 != 0 { return Err(bad("not ours alone")); }
    let mut text = String::new();
    f.take(MAX_FILE).read_to_string(&mut text)?;
    let f: File = serde_json::from_str(&text)?;
    if f.v != 1 || f.pairs.len() > MAX_PAIRS { return Err(bad("not a grants file")); }
    Ok(f)
}

fn write(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let dir = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    std::fs::create_dir_all(dir)?;
    let new = path.with_extension("new");
    let _ = std::fs::remove_file(&new);
    let mut f = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    std::fs::rename(&new, path)?;
    std::fs::File::open(dir)?.sync_all()
}

#[cfg(test)]
#[path = "grants_tests.rs"]
mod tests;
