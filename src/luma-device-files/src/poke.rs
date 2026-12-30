// SPDX-License-Identifier: Apache-2.0
//! Programs here hear of what changes on the other device as they hear of any change: by the kernel's own notices
//! (inotify), which only tell of what happens on this computer. So a change there is repeated here inside the mount, by
//! a small process of ours. The file system knows that process and answers it without asking or changing anything; what
//! remains is the notice.
//!
//! It is a process of its own because such a call may wait in the kernel until an app's request for the same folder is
//! answered, by us: if we were ended just then, nobody could be.
use crate::proto::{Attr, Kind, Path};
use std::ffi::CString;
use std::io::{self, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

#[derive(Clone, Copy, Debug)]
pub enum Op { New(Attr), Changed(Kind), Gone(Attr) }

/// What the process is doing right now. Only it, only this name.
#[derive(Default)]
pub struct Poke { pid: AtomicU32, now: Mutex<Option<(u64, Vec<u8>, Op)>> }

impl Poke {
    pub fn op(&self, pid: u32, p: u64, name: &[u8]) -> Option<Op> {
        if pid == 0 || pid != self.pid.load(Ordering::Relaxed) { return None; }
        self.now.lock().unwrap().as_ref().filter(|(q, n, _)| *q == p && n == name).map(|n| n.2)
    }
}

struct Hand { child: tokio::process::Child, tx: tokio::process::ChildStdin, rx: tokio::process::ChildStdout }

/// Repeats the changes as they come; the process ends after a while without any.
pub async fn run(poke: std::sync::Arc<Poke>, mount: std::path::PathBuf, mut ops: tokio::sync::mpsc::Receiver<(u64, Path, Vec<u8>, Op)>) {
    let mut hand: Option<Hand> = None;
    // The number may be another process's once ours is gone and waited for: it's forgotten first.
    async fn end(poke: &Poke, hand: &mut Option<Hand>) { poke.pid.store(0, Ordering::Relaxed); if let Some(mut h) = hand.take() { drop(h.tx); if tokio::time::timeout(Duration::from_secs(1), h.child.wait()).await.is_err() { let _ = h.child.start_kill(); } } }
    loop {
        let next = if hand.is_some() { match tokio::time::timeout(Duration::from_secs(30), ops.recv()).await { Ok(n) => n, Err(_) => { end(&poke, &mut hand).await; continue } } } else { ops.recv().await };
        let Some((p, path, name, op)) = next else { end(&poke, &mut hand).await; return };
        if hand.is_none() { match start() { Ok(h) => { poke.pid.store(h.child.id().unwrap_or(0), Ordering::Relaxed); hand = Some(h); } Err(e) => { log::warn!("nobody tells programs what changes: {e}"); continue } } }
        let h = hand.as_mut().unwrap();
        *poke.now.lock().unwrap() = Some((p, name, op));
        let mut line = vec![match op { Op::New(a) => match a.kind { Kind::Dir => b'D', Kind::Link => b'L', Kind::File => b'F' }, Op::Changed(Kind::File) => b'c', Op::Changed(_) => b'a', Op::Gone(Attr { kind: Kind::Dir, .. }) => b'r', Op::Gone(_) => b'u' }];
        line.extend(mount.as_os_str().as_bytes()); line.push(b'/'); line.extend(&path); line.push(0);
        let r = async { h.tx.write_all(&line).await?; h.tx.flush().await?; h.rx.read_u8().await }.await;
        *poke.now.lock().unwrap() = None;
        match r { Ok(b'0') => {} Ok(_) => log::debug!("no notice for a change"), Err(e) => { log::warn!("the notices' process ended: {e}"); end(&poke, &mut hand).await; } }
    }
}

fn start() -> io::Result<Hand> {
    let mut c = tokio::process::Command::new("/proc/self/exe");
    c.arg("poke").stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).kill_on_drop(true);
    // SAFETY: only calls that are allowed between fork and exec. No new privileges: the program is setgid.
    unsafe { c.pre_exec(|| if libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 { Err(io::Error::last_os_error()) } else { Ok(()) }); }
    let mut child = c.spawn()?;
    Ok(Hand { tx: child.stdin.take().unwrap(), rx: child.stdout.take().unwrap(), child })
}

/// The process: one letter, a path, a zero byte; an answer for each.
pub fn hand() -> io::Result<()> {
    let (mut i, mut o) = (io::stdin().lock(), io::stdout().lock());
    let mut buf = vec![];
    let mut some = [0u8; 8192];
    loop {
        let n = i.read(&mut some)?;
        if n == 0 { return Ok(()); }
        buf.extend(&some[..n]);
        while let Some(end) = buf.iter().position(|b| *b == 0) {
            let line: Vec<u8> = buf.drain(..=end).collect();
            let Ok(p) = CString::new(&line[1..end.max(1)]) else { return Err(io::ErrorKind::InvalidData.into()) };
            // SAFETY: a path that ends in zero, and calls that take nothing else.
            let r = unsafe { match line[0] {
                b'F' => libc::mknod(p.as_ptr(), libc::S_IFREG | 0o600, 0),
                b'D' => libc::mkdir(p.as_ptr(), 0o700),
                b'L' => libc::symlink(c"-".as_ptr(), p.as_ptr()),
                b'u' => libc::unlink(p.as_ptr()),
                b'r' => libc::rmdir(p.as_ptr()),
                b'a' => libc::chmod(p.as_ptr(), 0o700),
                _ => { let f = libc::open(p.as_ptr(), libc::O_WRONLY | libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK); if f >= 0 { libc::close(f) } else { libc::chmod(p.as_ptr(), 0o600) } } // read-only: a smaller notice
            } };
            o.write_all(if r == 0 { b"0" } else { b"1" })?;
            o.flush()?;
        }
    }
}
