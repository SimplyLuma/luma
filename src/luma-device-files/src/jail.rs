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

// In a person's home every name at the top that begins with a dot belongs to programs: keys, browsers' profiles, what
// starts at sign-in. No list of them would ever be complete, so all of it is closed: not listed, not opened, not made.
// The same places also lie elsewhere, in a copy of a home on a drive or in a folder that is linked from the home. There
// the names below are closed, at any depth.

/// Names that begin so are an app's own while it saves a file beside it, at the top of the home as anywhere.
const PASSING: &[&str] = &[".goutputstream-", ".~lock."];
/// Passwords, keys, profiles, and the folders that programs keep all of theirs in.
const CLOSED: &[&str] = &[".config", ".local", ".cache", ".var", ".ssh", ".gnupg", ".pki", ".password-store", ".netrc", "_netrc", ".git-credentials", ".aws", ".azure", ".gcloud", ".oci", ".kube", ".docker",
    ".mozilla", ".thunderbird", ".librewolf", ".waterfox", ".floorp", ".zen", ".tor-browser", ".opera", ".vivaldi", ".npmrc", ".yarnrc", ".pypirc", ".pgpass", ".my.cnf", ".mylogin.cnf", ".s3cfg", ".boto", ".terraform.d", ".gem", ".m2",
    ".vault-token", ".smbcredentials", ".putty", ".vnc", ".age", ".electrum", ".bitcoin", "AppData"];
/// What runs by itself when this person signs in, opens a terminal or plugs a drive in: another device may read it, not
/// change it, wherever it lies; a home's own often are links to a folder of such files. By the beginning of the name.
const STARTS: &[&str] = &[".bash", ".profile", ".zsh", ".zprofile", ".zlogin", ".zlogout", ".kshrc", ".cshrc", ".tcshrc", ".login", ".xprofile", ".xinitrc", ".xsession", ".xsessionrc", ".pam_environment", ".inputrc", ".gitconfig", ".vim", ".gvimrc", ".exrc", ".emacs", ".tmux", ".screenrc",
    ".envrc", ".autorun", ".pythonrc"];
/// The same at the top, without a dot: `bin` in a home comes before the system's own programs; what a drive starts.
const STARTS_HOME: &[&str] = &["bin"];
const STARTS_DRIVE: &[&str] = &["autorun", "autorun.sh", "autorun.inf"];

/// A name as the disk may take it: capitals, signs nobody sees and dots at the end don't count on some.
fn folded(n: &[u8]) -> String {
    let s: String = String::from_utf8_lossy(n).chars().filter(|c| !matches!(*c as u32, 0xad | 0x34f | 0x61c | 0x180b..=0x180f | 0x200b..=0x200f | 0x202a..=0x202e | 0x2060..=0x206f | 0xfe00..=0xfe0f | 0xfeff | 0xe0000..=0xe0fff))
        .map(|c| match c { '\u{17f}' => 's', '\u{212a}' => 'k', c => c.to_ascii_lowercase() }).collect();
    s.trim_end_matches(['.', ' ']).to_string()
}
/// Whether another device doesn't get to know that `path` exists. `home`: `path` begins in a person's home.
pub fn closed(path: &[u8], home: bool) -> bool {
    path.split(|b| *b == b'/').enumerate().any(|(i, n)| {
        if !(n.contains(&b'.') || n.len() == 7 || n.first() == Some(&b'_') || !n.is_ascii()) { return false; }
        let n = folded(n);
        home && i == 0 && n.starts_with('.') && !PASSING.iter().any(|p| n.starts_with(p)) || CLOSED.iter().any(|c| c.eq_ignore_ascii_case(&n)) || n.starts_with('.') && (n.ends_with("_history") || n.starts_with(".config."))
    })
}
/// Whether another device may not change `path`.
pub fn fixed(path: &[u8], home: bool) -> bool {
    closed(path, home) || path.split(|b| *b == b'/').enumerate().any(|(i, n)| {
        let n = folded(n);
        n.starts_with('.') && STARTS.iter().any(|c| n.starts_with(c)) || i == 0 && if home { STARTS_HOME } else { STARTS_DRIVE }.contains(&n.as_str())
    })
}

/// FAT and exFAT give a file another number each time the disk is plugged in, or whenever it was forgotten. There a file
/// is known by the moment it was made (10 ms), which a new name and new content leave alone. Not unique: compare it only
/// for one path.
static LOOSE: std::sync::RwLock<Vec<u64>> = std::sync::RwLock::new(vec![]);
pub fn loose(dev: u64) -> bool { LOOSE.read().unwrap().contains(&dev) }
/// Btrfs gives a disk another number at each mount; its own mark stays. By (number, mark).
static MARKS: std::sync::RwLock<Vec<(u64, u64)>> = std::sync::RwLock::new(vec![]);
const MADE_UP: u64 = 1 << 63;
pub fn made_up(dev: u64) -> bool { dev & MADE_UP != 0 }
fn learn(root: &OwnedFd) {
    let (Ok(s), Ok(x)) = (rfs::fstatfs(root), rfs::statx(root, "", AtFlags::EMPTY_PATH, mask())) else { return };
    let (dev, fat) = (rfs::makedev(x.stx_dev_major, x.stx_dev_minor), matches!(s.f_type as u64, 0x4d44 | 0x2011_bab0));
    if s.f_type as u64 == 0x9123_683e {
        // SAFETY: two numbers; the type has no way to read them.
        let m = MADE_UP | crate::save::sum(&unsafe { std::mem::transmute::<_, [u8; 8]>(s.f_fsid) });
        let mut all = MARKS.write().unwrap();
        all.retain(|(d, k)| *d != dev && *k != m);
        all.push((dev, m));
    } else { MARKS.write().unwrap().retain(|(d, _)| *d != dev); }
    let mut l = LOOSE.write().unwrap();
    l.retain(|d| *d != dev);
    if fat { l.push(dev); }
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
    // Up first and then down, and no further up than there is: behind a name that is itself a link ".." is somewhere else.
    let (mut left, mut down) = (up, false);
    for p in target.split(|b| *b == b'/') {
        match p { b"" | b"." => {} b".." if down || left == 0 => return None, b".." => left -= 1, _ => down = true }
    }
    Some(target.to_vec())
}

pub type Res<T> = Result<T, Errno>;

pub struct Jail { root: OwnedFd, pub loose: bool, /// It can only be read.
                  pub fixed: bool, /// It is a person's home, not a drive.
                  pub home: bool }

fn resolve() -> ResolveFlags {
    ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_MAGICLINKS | ResolveFlags::NO_XDEV
}

pub fn good_name(n: &[u8]) -> bool {
    !n.is_empty() && n.len() <= 255 && n != b"." && n != b".." && !n.contains(&b'/') && !n.contains(&0) && !(n.len() >= PRIVATE.len() && n[..PRIVATE.len()].eq_ignore_ascii_case(PRIVATE))
}

impl Jail {
    pub fn new(root: &std::path::Path) -> std::io::Result<Jail> {
        let root = rfs::open(root, OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty())?;
        learn(&root);
        let loose = stat_fd(&root).is_ok_and(|a| loose(a.dev));
        Ok(Jail { root, loose, fixed: false, home: false })
    }
    /// FAT has a second, short name for each file ("LUMA-F~1") that no list shows. Only names from the list count, or
    /// closed places would have a back door.
    fn listed(&self, path: &[u8]) -> Res<()> {
        if !self.loose || !path.contains(&b'~') { return Ok(()); }
        let mut dir = rfs::openat2(&self.root, ".", OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty(), resolve())?;
        for n in path.split(|b| *b == b'/') {
            if n.contains(&b'~') && !rfs::Dir::read_from(&dir)?.filter_map(|e| e.ok()).any(|e| e.file_name().to_bytes().eq_ignore_ascii_case(n)) {
                return match rfs::statx(&dir, OsStr::from_bytes(n), AtFlags::SYMLINK_NOFOLLOW, mask()) { Err(Errno::NOENT) => Ok(()), _ => Err(Errno::PERM) };
            }
            match rfs::openat2(&dir, OsStr::from_bytes(n), OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC, Mode::empty(), resolve()) { Ok(d) => dir = d, Err(_) => return Ok(()) }
        }
        Ok(())
    }
    /// `split`, for a change.
    /// FAT, which a repair after it was pulled out may take whole files from (save.rs). exFAT isn't one.
    pub fn old_format(&self) -> bool { rfs::fstatfs(&self.root).is_ok_and(|s| s.f_type as u64 == 0x4d44) }
    pub fn split_to_change<'a>(&self, path: &'a [u8]) -> Res<(OwnedFd, &'a OsStr)> { if self.fixed { return Err(Errno::ROFS); } if fixed(path, self.home) { return Err(Errno::PERM); } self.split(path) }
    /// What is closed isn't there for anybody who looks; making it is refused (`split_to_change`).
    fn check(&self, path: &[u8]) -> Res<()> {
        if path.is_empty() { return Ok(()); }
        if path.len() > 4096 || !path.split(|b| *b == b'/').all(good_name) { return Err(Errno::PERM); }
        if closed(path, self.home) { Err(Errno::NOENT) } else { Ok(()) }
    }
    pub fn open(&self, path: &[u8], flags: OFlags) -> Res<OwnedFd> {
        self.check(path)?;
        self.listed(path)?;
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
        self.check(path)?;
        if path.is_empty() { return Err(Errno::PERM); }
        self.listed(path)?;
        let (dir, name) = match path.iter().rposition(|b| *b == b'/') { Some(i) => (&path[..i], &path[i + 1..]), None => (&b""[..], path) };
        Ok((self.dir(dir)?, OsStr::from_bytes(name)))
    }
    pub fn stat(&self, path: &[u8]) -> Res<Attr> {
        if path.is_empty() { return Ok(self.seen(stat_fd(self.dir(path)?)?)); }
        let (dir, name) = self.split(path)?;
        Ok(self.seen(stat_at(&dir, name)?))
    }
    /// On a drive that can only be read nothing looks as if it could be changed: no app offers it.
    pub fn seen(&self, mut a: Attr) -> Attr { if self.fixed { a.mode &= 0o555; } a }
}

/// FAT gives a renamed file an entry of size 0 and fills it in when the file itself is written down: until then a power cut
/// leaves it empty. So that follows the rename at once.
pub fn settle(dir: impl AsFd, name: &OsStr) {
    if !stat_at(&dir, name).is_ok_and(|a| a.kind == Kind::File && loose(a.dev)) { return; }
    if let Ok(f) = rfs::openat(&dir, name, OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC, Mode::empty()) { let _ = rfs::fsync(&f); }
}

fn mask() -> StatxFlags { StatxFlags::BASIC_STATS | StatxFlags::BTIME }

pub fn attr(s: rfs::Statx) -> Res<Attr> {
    let kind = match FileType::from_raw_mode(s.stx_mode.into()) {
        FileType::RegularFile => Kind::File,
        FileType::Directory => Kind::Dir,
        FileType::Symlink => Kind::Link,
        _ => return Err(Errno::PERM), // sockets, pipes and devices mean nothing on another device
    };
    let dev = rfs::makedev(s.stx_dev_major, s.stx_dev_minor);
    let ino = if loose(dev) { ((s.stx_btime.tv_sec as u64) << 8 | (s.stx_btime.tv_nsec / 10_000_000) as u64) | 1 << 62 } else { s.stx_ino };
    let dev = MARKS.read().unwrap().iter().find(|(d, _)| *d == dev).map_or(dev, |(_, m)| *m);
    Ok(Attr { kind, mode: s.stx_mode & 0o777, size: s.stx_size, blocks: s.stx_blocks, mtime: (s.stx_mtime.tv_sec, s.stx_mtime.tv_nsec),
              dev, ino })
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
        // The home: by one rule, whatever program it is of.
        for p in [".ssh/id", ".SSH/id", ".config/google-chrome-beta/Default/Login Data", ".config/vivaldi", ".config/Bitwarden/data.json", ".config/gcloud", ".npmrc", ".pgpass", ".bashrc", ".bashrc.d/x.sh", ".config/git/config", ".local/share/systemd/user/x.service",
                  ".local/share/flatpak/exports/share/dbus-1/services/x.service", ".local/lib/python3.14/site-packages/x.pth", ".config", ".anything-new", "\u{200b}.ssh", "backup/.ssh/id", "backup/.config/opera/Login Data", "old/home/.var/app/x", "\u{200d}.x"] {
            assert!(closed(p.as_bytes(), true) && fixed(p.as_bytes(), true), "{p}");
        }
        for p in ["Copy/.ssh", ".SSH", ".\u{17f}\u{17f}h/id", ".ssh./id", ".ss\u{200d}h", ".netrc", ".config/chromium", "maya/.librewolf", "maya/.bash_history", "Users/Maya/AppData/Roaming"] { assert!(closed(p.as_bytes(), false), "{p}"); }
        for (p, home) in [("bin", true), ("bin/ls", true), ("dotfiles/.bashrc", true), ("dotfiles/.zshrc", true), ("d/.vim/plugin/x.vim", false), (".bashrc", false), ("autorun.inf", false), ("AUTORUN.SH", false), ("d/.bash_profile", false)] { assert!(fixed(p.as_bytes(), home) && !closed(p.as_bytes(), home), "{p}"); }
        for (p, home) in [("Projects/x/.gitignore", true), ("Projects/bin/x", true), ("Documents/a.txt", true), (".goutputstream-AB12CD", true), (".~lock.a.odt#", true), (".Trash-1000/files/a", false), (".hidden", false), ("Zdjęcia/ż.jpg", true), ("x/.env", true)] { assert!(!fixed(p.as_bytes(), home) && !closed(p.as_bytes(), home), "{p}"); }
        assert!(j.dir(b".ssh").is_err_and(|e| e == Errno::NOENT) && j.stat(b".ssh/id").is_err() && j.stat(b".sshx").is_err_and(|e| e == Errno::NOENT) && j.split_to_change(b".ssh").is_err_and(|e| e == Errno::PERM));
        assert_eq!(link(b"/home/m", b"a/b/l", b"/home/m/c").unwrap(), b"../../c");
        assert_eq!(link(b"/home/m", b"a/l", b"../c").unwrap(), b"../c");
        for t in [&b"/etc/passwd"[..], b"/home/mx/c", b"/home/m/../x", b"../../c", b"x/../../../c", b"d/../../x", b"d/.."] { assert!(link(b"/home/m", b"a/l", t).is_none()); }
        assert_eq!(j.stat(b"out").unwrap().kind, Kind::Link);
        assert!(j.split(b"up/secret").is_err());
        std::fs::remove_dir_all(&d).unwrap();
    }
}
