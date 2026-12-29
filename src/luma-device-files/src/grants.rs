// SPDX-License-Identifier: Apache-2.0
//! Which of this person's devices may open the files here. Being in the account isn't enough: the first time it needs
//! this computer's password; later, after that device was started anew or after 30 days, its person confirms there with a
//! finger or PIN. Kept here, so taking it back needs nobody else, and asked at every request, so it ends what is under way.
//! Borrow's grants.rs has the same shape; one crate for both once both are in.
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::PathBuf;
use std::sync::Mutex;

const CONFIRM_AGAIN: u64 = 30 * 86400;
const MAX_FILE: u64 = 256 * 1024;
/// Wrong passwords in a row before a device has to wait, and how long (seconds). On top of what the system counts.
const TRIES: u32 = 5;
const WAIT: u64 = 15 * 60;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Door {
    Open,
    /// This computer's password.
    Password,
    /// A finger, face or PIN on the asking device.
    Confirm,
    /// Too many wrong passwords.
    Wait,
}

#[derive(Clone, Serialize, Deserialize, Debug)]
struct Pair { since: u64, confirmed: u64, /// The asking device's start, or its last lock-out: another number asks again.
              start: u64 }
#[derive(Clone, Serialize, Deserialize, Default)]
struct File { v: u32, pairs: BTreeMap<String, Pair>, /// Goes up when a device is taken back, so a password on its way can't undo that.
              rounds: BTreeMap<String, u64> }

#[derive(Default)]
struct Inner { file: File, stamp: Option<(u64, i64, i64)>, starts: HashMap<String, u64>, wrong: HashMap<String, (u32, u64)> }

pub struct Grants { path: PathBuf, inner: Mutex<Inner> }

fn now() -> u64 { crate::keep::now() / 1000 }

impl Grants {
    pub fn open(path: PathBuf) -> Grants { Grants { path, inner: Default::default() } }

    /// Looks at the file again when it changed: Settings and `Stop` write it, whether or not this program runs. One that
    /// can't be read, or isn't ours alone, lets nobody in.
    fn fresh(&self, i: &mut Inner) {
        let stamp = std::fs::symlink_metadata(&self.path).ok().map(|m| (m.ino(), m.mtime(), m.mtime_nsec()));
        if stamp == i.stamp && stamp.is_some() { return; }
        i.stamp = stamp;
        i.file = match self.read() { Ok(f) => f, Err(e) => { if e.kind() != io::ErrorKind::NotFound { log::error!("{}: {e}: every device needs the password again", self.path.display()); } File::default() } };
    }
    fn read(&self) -> io::Result<File> {
        let f = std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC).open(&self.path)?;
        let m = f.metadata()?;
        if !m.is_file() || m.uid() != rustix::process::geteuid().as_raw() || m.mode() & 0o077 != 0 { return Err(io::Error::new(io::ErrorKind::InvalidData, "not ours alone")); }
        let mut b = vec![];
        f.take(MAX_FILE).read_to_end(&mut b)?;
        serde_json::from_slice(&b).map_err(io::Error::other)
    }
    /// The change in force and on the disk. Two programs at once: the lock file decides who is first.
    fn edit<T>(&self, f: impl FnOnce(&mut File) -> T) -> io::Result<T> {
        let dir = self.path.parent().ok_or(io::ErrorKind::InvalidInput)?;
        std::fs::create_dir_all(dir)?;
        let lock = std::fs::OpenOptions::new().create(true).truncate(false).write(true).mode(0o600).custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC).open(self.path.with_extension("lock"))?;
        rustix::fs::flock(&lock, rustix::fs::FlockOperation::LockExclusive)?;
        let mut i = self.inner.lock().unwrap();
        i.stamp = None;
        self.fresh(&mut i);
        let r = f(&mut i.file);
        i.file.v = 1;
        let new = self.path.with_extension("new");
        let _ = std::fs::remove_file(&new);
        let mut o = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
        o.write_all(&serde_json::to_vec(&i.file)?)?;
        o.sync_all()?;
        std::fs::rename(&new, &self.path)?;
        std::fs::File::open(dir)?.sync_all()?;
        i.stamp = None;
        Ok(r)
    }

    /// `start` as this device said it when it connected.
    pub fn hello(&self, device: &str, start: u64) -> Door { self.inner.lock().unwrap().starts.insert(device.into(), start); self.door(device) }
    pub fn door(&self, device: &str) -> Door {
        let mut i = self.inner.lock().unwrap();
        self.fresh(&mut i);
        let (Some(p), t) = (i.file.pairs.get(device), now()) else {
            return if i.wrong.get(device).is_some_and(|(n, at)| *n >= TRIES && now().saturating_sub(*at) < WAIT) { Door::Wait } else { Door::Password } };
        // A clock set back must not make 30 days longer.
        if i.starts.get(device) != Some(&p.start) || t.saturating_sub(p.confirmed) > CONFIRM_AGAIN || t + 86400 < p.confirmed { Door::Confirm } else { Door::Open }
    }
    /// Who was let in, and when.
    pub fn all(&self) -> Vec<(String, u64)> { let mut i = self.inner.lock().unwrap(); self.fresh(&mut i); i.file.pairs.iter().map(|(k, p)| (k.clone(), p.since)).collect() }
    /// The round a password check begins in.
    pub fn round(&self, device: &str) -> u64 { let mut i = self.inner.lock().unwrap(); self.fresh(&mut i); i.file.rounds.get(device).copied().unwrap_or(0) }
    /// The answer to a password that was passed on in `round`.
    pub fn password(&self, device: &str, round: u64, right: bool) -> io::Result<Door> {
        let start = {
            let mut i = self.inner.lock().unwrap();
            if !right { let w = i.wrong.entry(device.into()).or_insert((0, 0)); if now().saturating_sub(w.1) >= WAIT { w.0 = 0; } *w = (w.0 + 1, now()); None }
            else { i.wrong.remove(device); i.starts.get(device).copied() }
        };
        if let Some(start) = start {
            self.edit(|f| if f.rounds.get(device).copied().unwrap_or(0) == round { f.pairs.insert(device.into(), Pair { since: now(), confirmed: now(), start }); })?;
        }
        Ok(self.door(device))
    }
    /// The system lets nobody try for a while, whoever it was that tried.
    pub fn wait(&self, device: &str) -> Door { self.inner.lock().unwrap().wrong.insert(device.into(), (TRIES, now())); self.door(device) }
    /// Its person confirmed there. Counts only for a device that has given the password before.
    pub fn confirmed(&self, device: &str) -> io::Result<Door> {
        let start = self.inner.lock().unwrap().starts.get(device).copied();
        if let (Some(start), Door::Confirm) = (start, self.door(device)) { self.edit(|f| if let Some(p) = f.pairs.get_mut(device) { (p.confirmed, p.start) = (now(), start); })?; }
        Ok(self.door(device))
    }
    /// Taken back, or stopped by the person here: it needs the password again.
    pub fn revoke(&self, device: &str) -> io::Result<()> { self.edit(|f| { f.pairs.remove(device); *f.rounds.entry(device.into()).or_default() += 1; }) }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn doors() {
        let d = std::env::temp_dir().join(format!("grants-{}", std::process::id()));
        let g = Grants::open(d.join("g.json"));
        assert_eq!(g.hello("a", 1), Door::Password);
        assert_eq!(g.confirmed("a").unwrap(), Door::Password, "confirming is no way in");
        let r = g.round("a");
        assert_eq!(g.password("a", r, false).unwrap(), Door::Password);
        assert_eq!(g.password("a", r, true).unwrap(), Door::Open);
        assert_eq!(g.hello("a", 2), Door::Confirm, "started anew");
        assert_eq!(g.confirmed("a").unwrap(), Door::Open);
        assert_eq!(g.door("b"), Door::Password);
        // Taken back by another program, while a password is on its way.
        let r = g.round("a");
        Grants::open(d.join("g.json")).revoke("a").unwrap();
        assert_eq!(g.door("a"), Door::Password);
        assert_eq!(g.password("a", r, true).unwrap(), Door::Password, "it was taken back meanwhile");
        for _ in 0..TRIES { g.password("a", g.round("a"), false).unwrap(); }
        assert_eq!(g.door("a"), Door::Wait);
        g.password("b", 0, true).unwrap();
        // A file somebody else could have written lets nobody in.
        g.hello("c", 1); g.password("c", 0, true).unwrap();
        assert_eq!(g.door("c"), Door::Open);
        std::fs::set_permissions(d.join("g.json"), std::os::unix::fs::PermissionsExt::from_mode(0o666)).unwrap();
        std::fs::write(d.join("g.json"), std::fs::read(d.join("g.json")).unwrap()).unwrap();
        assert_eq!(g.door("c"), Door::Password);
        std::fs::remove_dir_all(d).unwrap();
    }
}
