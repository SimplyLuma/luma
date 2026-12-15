// SPDX-License-Identifier: Apache-2.0
//! Client of luma-hop-auth (docs/hop/security.md P-3, L-1): one SOCK_SEQPACKET packet per request on
//! /run/luma-hop/auth.sock, `key=value` header lines, a blank line, then the password bytes (verify only).
//! The reply is `key=value` lines. Password checks, lockout and pause, unlock and sign-in all live there.
use std::collections::HashMap;
use std::io;
use std::time::Duration;

const SOCKET: &str = "/run/luma-hop/auth.sock";
const MAX_PACKET: usize = 4096;
// PAM with its fail delay, or a sign-in that waits for the session to start.
const TIMEOUT: Duration = Duration::from_secs(90);

pub type Reply = HashMap<String, String>;

fn socket_path() -> String { std::env::var("LUMA_HOP_AUTH_SOCKET").unwrap_or_else(|_| SOCKET.into()) }

/// One header value: a single printable line.
fn clean(v: &str) -> String { v.chars().filter(|c| !c.is_control()).take(128).collect() }

fn wipe(b: &mut [u8]) { for x in b.iter_mut() { unsafe { std::ptr::write_volatile(x, 0) } } }

/// Dropped before the answer is there: the request is withdrawn. luma-hop-auth looks whether its caller is still on the
/// line right before it unlocks, and ends what it can't report back.
#[derive(Default)]
struct Line { fd: Option<std::os::fd::RawFd>, withdrawn: bool }
struct Withdraw(std::sync::Arc<std::sync::Mutex<Line>>);
impl Drop for Withdraw {
    fn drop(&mut self) {
        let mut l = self.0.lock().unwrap();
        l.withdrawn = true;
        // SAFETY: the fd is open as long as it is in `Line` (exchange takes it out, under the lock, before closing it).
        if let Some(fd) = l.fd { unsafe { libc::shutdown(fd, libc::SHUT_RDWR); } }
    }
}

fn exchange(packet: &mut Vec<u8>, line: &std::sync::Mutex<Line>) -> io::Result<Reply> {
    use std::os::unix::ffi::OsStrExt;
    let path = socket_path();
    // SAFETY: plain libc socket calls on a fd this function owns and closes.
    unsafe {
        let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET | libc::SOCK_CLOEXEC, 0);
        if fd < 0 { return Err(io::Error::last_os_error()); }
        let hang_up = || { line.lock().unwrap().fd = None; libc::close(fd); };
        let close = |e: io::Error| { hang_up(); e };
        let tv = libc::timeval { tv_sec: TIMEOUT.as_secs() as _, tv_usec: 0 };
        for opt in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] {
            libc::setsockopt(fd, libc::SOL_SOCKET, opt, &tv as *const _ as *const libc::c_void, std::mem::size_of::<libc::timeval>() as _);
        }
        let mut addr: libc::sockaddr_un = std::mem::zeroed();
        addr.sun_family = libc::AF_UNIX as _;
        let p = std::ffi::OsStr::new(&path).as_bytes();
        if p.len() >= addr.sun_path.len() { return Err(close(io::Error::other("socket path too long"))); }
        for (i, b) in p.iter().enumerate() { addr.sun_path[i] = *b as _; }
        if libc::connect(fd, &addr as *const _ as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_un>() as _) != 0 {
            return Err(close(io::Error::last_os_error()));
        }
        {
            let mut l = line.lock().unwrap();
            if l.withdrawn { wipe(packet); libc::close(fd); return Err(io::Error::from(io::ErrorKind::Interrupted)); }
            l.fd = Some(fd);
        }
        let sent = libc::send(fd, packet.as_ptr() as *const libc::c_void, packet.len(), libc::MSG_NOSIGNAL);
        wipe(packet);
        if sent < 0 { return Err(close(io::Error::last_os_error())); }
        let mut buf = [0u8; MAX_PACKET];
        let n = libc::recv(fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0);
        let e = io::Error::last_os_error();
        hang_up();
        if n <= 0 { return Err(if n == 0 { io::Error::from(io::ErrorKind::UnexpectedEof) } else { e }); }
        let text = String::from_utf8_lossy(&buf[..n as usize]);
        Ok(text.lines().filter_map(|l| l.split_once('=')).map(|(k, v)| (k.to_string(), v.to_string())).collect())
    }
}

/// Send one request; `secret` follows the header and is wiped from every buffer here. Dropping this withdraws it.
pub async fn request(header: &[(&str, &str)], secret: Option<String>) -> io::Result<Reply> {
    let mut packet = Vec::with_capacity(MAX_PACKET);
    for (k, v) in header { packet.extend_from_slice(format!("{k}={}\n", clean(v)).as_bytes()); }
    packet.push(b'\n');
    if let Some(s) = secret {
        let mut s = s.into_bytes();
        packet.extend_from_slice(&s);
        wipe(&mut s);
    }
    if packet.len() > MAX_PACKET { wipe(&mut packet); return Err(io::Error::other("request too large")); }
    let line = std::sync::Arc::new(std::sync::Mutex::new(Line::default()));
    let _withdraw = Withdraw(line.clone());
    tokio::task::spawn_blocking(move || exchange(&mut packet, &line)).await.map_err(io::Error::other)?
}

/// `peer`: `member` when the viewer's key came from the account's member bundle (Connect Sync), else `listed`.
pub struct Ids<'a> { pub device: &'a str, pub name: &'a str, pub connection: &'a str, pub route: &'a str, pub peer: &'a str }

/// `op=verify`: the password of the account that turned Hop on.
pub async fn verify(ids: &Ids<'_>, password: String) -> io::Result<Reply> {
    request(&[("op", "verify"), ("device", ids.device), ("name", ids.name), ("connection", ids.connection), ("route", ids.route),
              ("peer", ids.peer)],
            Some(password)).await
}

/// `op=end`: the session is over, or its password check was withdrawn (luma-hop-auth relocks a target it unlocked or
/// signed in, S-3).
pub async fn end(connection: &str) { let _ = request(&[("op", "end"), ("connection", connection)], None).await; }

/// `op=audit`: a host event for the audit log (best effort; also on stderr for the journal).
pub async fn audit(event: &str, ids: &Ids<'_>, result: &str) {
    eprintln!("luma-hop audit: {event} {} ({}) {} {result}", ids.name, ids.device, ids.route);
    let mut h = vec![("op", "audit"), ("event", event), ("device", ids.device), ("name", ids.name), ("route", ids.route)];
    if !ids.connection.is_empty() { h.push(("connection", ids.connection)); }
    if !result.is_empty() { h.push(("result", result)); }
    let _ = request(&h, None).await;
}

/// "Allow my devices to Hop in": luma-hop-auth's admin-gated switch (HopAuth1.Enabled on the system bus),
/// and only for the account that turned it on.
pub async fn enabled(system: Option<&zbus::Connection>) -> bool {
    if std::env::var_os("LUMA_HOP_ALLOW").is_some_and(|v| v == "1") { return true; }
    let Some(bus) = system else { return false };
    let get = |prop: &'static str| async move {
        bus.call_method(Some("org.projectluma.HopAuth1"), "/org/projectluma/HopAuth1", Some("org.freedesktop.DBus.Properties"),
                        "Get", &("org.projectluma.HopAuth1", prop)).await.ok()
            .and_then(|r| r.body().deserialize::<zbus::zvariant::OwnedValue>().ok())
    };
    let on = get("Enabled").await.and_then(|v| bool::try_from(v).ok()).unwrap_or(false);
    let owner = get("Owner").await.and_then(|v| String::try_from(v).ok()).unwrap_or_default();
    on && owner == crate::host::user_name()
}

/// Tests that point LUMA_HOP_AUTH_SOCKET at a stand-in hold this, so they don't race on the variable.
#[cfg(test)]
pub static TEST_SOCKET: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn packet_format_and_reply() {
        let _env = TEST_SOCKET.lock().await;
        let dir = std::env::temp_dir().join(format!("hop-auth-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("auth.sock");
        let _ = std::fs::remove_file(&path);
        // A seqpacket listener standing in for luma-hop-auth.
        let srv = unsafe {
            let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET, 0);
            let mut addr: libc::sockaddr_un = std::mem::zeroed();
            addr.sun_family = libc::AF_UNIX as _;
            for (i, b) in path.to_str().unwrap().bytes().enumerate() { addr.sun_path[i] = b as _; }
            assert_eq!(libc::bind(fd, &addr as *const _ as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_un>() as _), 0);
            assert_eq!(libc::listen(fd, 1), 0);
            fd
        };
        let t = std::thread::spawn(move || unsafe {
            let c = libc::accept(srv, std::ptr::null_mut(), std::ptr::null_mut());
            let mut buf = [0u8; 4096];
            let n = libc::recv(c, buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0);
            let got = buf[..n as usize].to_vec();
            let reply = b"result=ok\naction=none\npresence=attended\n";
            libc::send(c, reply.as_ptr() as *const libc::c_void, reply.len(), 0);
            libc::close(c);
            libc::close(srv);
            got
        });
        std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
        let ids = Ids { device: "abc", name: "Dell\nop=end", connection: "c1", route: "local", peer: "member" };
        let r = verify(&ids, "pw".into()).await.unwrap();
        assert_eq!(r.get("result").map(String::as_str), Some("ok"));
        assert_eq!(r.get("presence").map(String::as_str), Some("attended"));
        let got = t.join().unwrap();
        assert_eq!(got, b"op=verify\ndevice=abc\nname=Dellop=end\nconnection=c1\nroute=local\npeer=member\n\npw");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
