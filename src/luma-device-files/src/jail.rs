// SPDX-License-Identifier: Apache-2.0
//! The served folder. The kernel keeps every path inside it: openat2 with RESOLVE_BENEATH, no symbolic link on the
//! way, no crossing into another mounted disk. The last name is used only with *at calls on the folder that holds it.
use crate::proto::{Attr, Kind};
use rustix::fs::{self as rfs, AtFlags, FileType, Mode, OFlags, ResolveFlags, StatxFlags};
use rustix::io::Errno;
use std::ffi::OsStr;
use std::os::fd::{AsFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;

/// Names this service uses in the served folder. They are never listed and never reachable from outside.
pub const PRIVATE: &[u8] = b".luma-files-";
pub const KEPT: &str = ".luma-files-kept";

/// Passwords, keys and browser profiles: never shown, never opened, whoever asks. (Proof: the list belongs to the apps'
/// own manifests later.)
const CLOSED: [&[u8]; 9] = [b".ssh", b".gnupg", b".pki", b".mozilla", b".local/share/keyrings", b".config/chromium", b".config/google-chrome", b".config/luma-hop", b".var/app"];

pub fn closed(path: &[u8]) -> bool {
    CLOSED.iter().any(|c| path.strip_prefix(*c).is_some_and(|r| r.is_empty() || r[0] == b'/'))
}

/// Where a link may lead, seen from the folder that holds it: a way that stays inside, or nothing. An absolute one
/// would otherwise open the asking device's own file of that name.
pub fn link(root: &[u8], path: &[u8], target: &[u8]) -> Option<Vec<u8>> {
    let up = path.iter().filter(|b| **b == b'/').count();
    if target.first() == Some(&b'/') {
        let inside = target.strip_prefix(root).filter(|r| r.is_empty() || r[0] == b'/')?;
        let inside = inside.strip_prefix(b"/").unwrap_or(inside);
        if inside.split(|b| *b == b'/').any(|p| p == b"..") { return None; }
        let mut out = b"../".repeat(up);
        out.extend(if inside.is_empty() { b"." } else { inside });
        return Some(out);
    }
    let mut depth = up as i64;
    for p in target.split(|b| *b == b'/') {
        match p { b"" | b"." => {} b".." => depth -= 1, _ => depth += 1 }
        if depth < 0 { return None; }
    }
    Some(target.to_vec())
}

pub type Res<T> = Result<T, Errno>;

pub struct Jail { root: OwnedFd }

fn resolve() -> ResolveFlags {
    ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_MAGICLINKS | ResolveFlags::NO_XDEV
}

pub fn good_name(n: &[u8]) -> bool {
    !n.is_empty() && n.len() <= 255 && n != b"." && n != b".." && !n.contains(&b'/') && !n.contains(&0) && !n.starts_with(PRIVATE)
}

impl Jail {
    pub fn new(root: &std::path::Path) -> std::io::Result<Jail> {
        Ok(Jail { root: rfs::open(root, OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty())? })
    }
    fn check(path: &[u8]) -> Res<()> {
        if path.is_empty() || (path.len() <= 4096 && path.split(|b| *b == b'/').all(good_name)) && !closed(path) { Ok(()) } else { Err(Errno::PERM) }
    }
    pub fn open(&self, path: &[u8], flags: OFlags) -> Res<OwnedFd> {
        Self::check(path)?;
        let p = if path.is_empty() { OsStr::new(".") } else { OsStr::from_bytes(path) };
        loop {
            match rfs::openat2(&self.root, p, flags | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK, Mode::empty(), resolve()) {
                Err(Errno::AGAIN) => continue, // a rename raced the lookup
                r => return r,
            }
        }
    }
    pub fn dir(&self, path: &[u8]) -> Res<OwnedFd> { self.open(path, OFlags::RDONLY | OFlags::DIRECTORY) }
    /// The folder that holds `path`, and the name in it.
    pub fn split<'a>(&self, path: &'a [u8]) -> Res<(OwnedFd, &'a OsStr)> {
        Self::check(path)?;
        if path.is_empty() { return Err(Errno::PERM); }
        let (dir, name) = match path.iter().rposition(|b| *b == b'/') { Some(i) => (&path[..i], &path[i + 1..]), None => (&b""[..], path) };
        Ok((self.dir(dir)?, OsStr::from_bytes(name)))
    }
    pub fn stat(&self, path: &[u8]) -> Res<Attr> {
        if path.is_empty() { return stat_fd(self.dir(path)?); }
        let (dir, name) = self.split(path)?;
        stat_at(&dir, name)
    }
}

fn mask() -> StatxFlags { StatxFlags::BASIC_STATS }

pub fn attr(s: rfs::Statx) -> Res<Attr> {
    let kind = match FileType::from_raw_mode(s.stx_mode.into()) {
        FileType::RegularFile => Kind::File,
        FileType::Directory => Kind::Dir,
        FileType::Symlink => Kind::Link,
        _ => return Err(Errno::PERM), // sockets, pipes and devices mean nothing on another device
    };
    Ok(Attr { kind, mode: s.stx_mode & 0o777, size: s.stx_size, blocks: s.stx_blocks, mtime: (s.stx_mtime.tv_sec, s.stx_mtime.tv_nsec),
              dev: rfs::makedev(s.stx_dev_major, s.stx_dev_minor), ino: s.stx_ino })
}

pub fn stat_at(dir: impl AsFd, name: &OsStr) -> Res<Attr> {
    attr(rfs::statx(dir, name, AtFlags::SYMLINK_NOFOLLOW | AtFlags::NO_AUTOMOUNT | AtFlags::STATX_DONT_SYNC, mask())?)
}
pub fn stat_fd(fd: impl AsFd) -> Res<Attr> { attr(rfs::statx(fd, "", AtFlags::EMPTY_PATH, mask())?) }

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stays_inside() {
        let d = std::env::temp_dir().join(format!("jail-{}", std::process::id()));
        std::fs::create_dir_all(d.join("in/sub")).unwrap();
        std::fs::write(d.join("secret"), "s").unwrap();
        std::fs::write(d.join("in/sub/a"), "a").unwrap();
        std::os::unix::fs::symlink("../secret", d.join("in/out")).unwrap();
        std::os::unix::fs::symlink("..", d.join("in/up")).unwrap();
        std::os::unix::fs::symlink("/proc/self/root", d.join("in/magic")).unwrap();
        let j = Jail::new(&d.join("in")).unwrap();
        assert!(j.open(b"sub/a", OFlags::RDONLY).is_ok());
        for p in ["../secret", "/etc/passwd", "sub/../../secret", "out", "up/secret", "magic/etc/passwd", "sub//a", "./sub", ".luma-files-kept", "sub/a\0b"] {
            assert!(j.open(p.as_bytes(), OFlags::RDONLY).is_err(), "{p}");
        }
        std::fs::create_dir_all(d.join("in/.ssh")).unwrap();
        assert!(j.dir(b".ssh").is_err() && j.stat(b".ssh/id").is_err() && j.stat(b".sshx").is_err_and(|e| e == Errno::NOENT));
        assert_eq!(link(b"/home/m", b"a/b/l", b"/home/m/c").unwrap(), b"../../c");
        assert_eq!(link(b"/home/m", b"a/l", b"../c").unwrap(), b"../c");
        for t in [&b"/etc/passwd"[..], b"/home/mx/c", b"/home/m/../x", b"../../c", b"x/../../../c"] { assert!(link(b"/home/m", b"a/l", t).is_none()); }
        assert_eq!(j.stat(b"out").unwrap().kind, Kind::Link);
        assert!(j.split(b"up/secret").is_err());
        std::fs::remove_dir_all(&d).unwrap();
    }
}
