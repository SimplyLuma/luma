// SPDX-License-Identifier: Apache-2.0
//! The host side: accept a tunnel from one of the account's devices, prove the person (this account's password
//! through luma-hop-auth on every connection, security.md P-1), then hand the tunnel to grd. The account's own
//! devices come in on the password alone, unattended; luma-hop-auth says when someone at this device must approve
//! as well (a peer that is not a verified member, or the owner chose to be asked; A-1). Lockout and pause are
//! luma-hop-auth's (L-1). The session is always visible here with a Stop (V-1, the shell's indicator).
use crate::proto::{recv, send, Msg};
use crate::transport::Route;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::oneshot;

const ATTEMPTS_PER_CONNECTION: u32 = 3;
const APPROVAL_WAIT: Duration = Duration::from_secs(30);
/// From the handshake to Hello: a viewer says it at once.
const HELLO_WAIT: Duration = Duration::from_secs(10);

#[derive(Clone, Debug)]
pub struct Session {
    pub id: String, pub direction: &'static str, pub device: String, pub name: String,
    pub state: &'static str, pub route: Route, pub rtt_ms: f64, pub started: i64,
    /// Outgoing sessions: what the auth box shows (docs/hop/api.md).
    pub auth: AuthInfo,
}

/// `target`: `unlocked`, `locked`, `login`, or empty when unknown. `error`: `wrong-password` while a retry is open.
#[derive(Clone, Debug, Default)]
pub struct AuthInfo { pub target: String, pub error: String, pub attempts_left: i32, pub retry_after: i32 }

pub enum Event { Changed(Session), Ended(String, &'static str), Approval(String, String, String), Withdrawn(String) }

/// Ends one session. Once asked it stays asked, for everyone who waits or looks, whatever the session is doing.
#[derive(Clone)]
pub struct Stop(Arc<tokio::sync::watch::Sender<bool>>);
impl Default for Stop { fn default() -> Self { Stop(Arc::new(tokio::sync::watch::channel(false).0)) } }
impl Stop {
    pub fn ask(&self) { self.0.send_replace(true); }
    pub fn asked(&self) -> bool { *self.0.borrow() }
    pub async fn wait(&self) { let _ = self.0.subscribe().wait_for(|s| *s).await; }
}

#[derive(Default)]
pub struct State {
    pub sessions: Mutex<HashMap<String, (Session, Stop)>>,
    /// Who may have a session: asked again at every step (serve, viewer::start).
    pub dir: crate::peers::Directory,
    pub approvals: Mutex<HashMap<String, oneshot::Sender<bool>>>,
    /// Outgoing sessions waiting for Hop1.Authenticate.
    pub passwords: Mutex<HashMap<String, tokio::sync::mpsc::Sender<String>>>,
    pub events: Mutex<Option<tokio::sync::mpsc::UnboundedSender<Event>>>,
    busy: tokio::sync::Mutex<()>,
    pub cert_sha256: Mutex<String>,
    /// Wi-Fi low latency while any session is active, in either direction (wifihold.rs).
    pub wifi: crate::wifihold::WifiHold,
}

pub fn now_us() -> i64 { std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_micros() as i64).unwrap_or(0) }

pub fn audit(what: &str) { eprintln!("luma-hop audit: {what}"); }

impl State {
    pub fn emit(&self, e: Event) { if let Some(tx) = &*self.events.lock().unwrap() { let _ = tx.send(e); } }
    pub fn update(&self, id: &str, f: impl FnOnce(&mut Session)) {
        let s = { let mut m = self.sessions.lock().unwrap(); m.get_mut(id).map(|(s, _)| { f(s); s.clone() }) };
        if let Some(s) = s { self.emit(Event::Changed(s)); }
        self.sync_wifi();
    }
    pub fn add(&self, s: Session) -> Stop {
        let stop = Stop::default();
        self.sessions.lock().unwrap().insert(s.id.clone(), (s.clone(), stop.clone()));
        self.emit(Event::Changed(s));
        self.sync_wifi();
        stop
    }
    pub fn end(&self, id: &str, reason: &'static str) {
        self.passwords.lock().unwrap().remove(id);
        if self.sessions.lock().unwrap().remove(id).is_some() { self.emit(Event::Ended(id.into(), reason)); }
        self.sync_wifi();
    }
    pub fn stop(&self, id: &str) { if let Some((_, n)) = self.sessions.lock().unwrap().get(id) { n.ask(); } }
    pub fn list(&self) -> Vec<Session> { self.sessions.lock().unwrap().values().map(|(s, _)| s.clone()).collect() }
    /// These devices were removed from the account: their sessions end.
    pub fn end_removed(&self, gone: &HashSet<String>) {
        for s in self.list() {
            if gone.contains(&s.device) { audit(&format!("{} was removed from the account: its session ends", s.name)); self.stop(&s.id); }
        }
    }
    pub fn end_all(&self) { for s in self.list() { self.stop(&s.id); } }
    /// Ends every session and waits until each has been closed on both sides and relocked (S-3).
    pub async fn stop_and_wait(&self) {
        for _ in 0..100 {
            if self.list().is_empty() { return; }
            self.end_all();
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    }
    fn sync_wifi(&self) {
        let mut with: Vec<String> = self.sessions.lock().unwrap().values()
            .filter(|(s, _)| s.state == "active").map(|(s, _)| s.name.clone()).collect();
        with.sort();
        let with = with.join(", ");
        self.wifi.set((!with.is_empty()).then_some(with.as_str()));
    }

}

pub fn session_id() -> String { crate::grd::random_secret(6) }

pub fn user_name() -> String {
    // SAFETY: getpwuid returns a pointer into static storage or null; read immediately.
    unsafe {
        let pw = libc::getpwuid(libc::getuid());
        if pw.is_null() { return std::env::var("USER").unwrap_or_default(); }
        std::ffi::CStr::from_ptr((*pw).pw_name).to_string_lossy().into_owned()
    }
}

/// After `result=ok`: does someone at this device have to allow it too? luma-hop-auth decides (`approval=ask|none`);
/// a reply without `approval` (an older luma-hop-auth) falls back to asking whenever someone is here.
fn needs_approval(reply: &crate::auth::Reply) -> bool {
    match reply.get("approval").map(String::as_str) {
        Some("none") => false,
        Some(_) => true,
        None => reply.get("presence").map(String::as_str) != Some("unattended"),
    }
}

/// How long the peer gets to read why a session ended; nothing waits for it.
const GOODBYE: Duration = Duration::from_secs(1);

/// One incoming tunnel, already TLS-authenticated as `peer`. The peer must be on the list (`State::dir`) at every step
/// that gives it something, not only at the handshake; a stop (Stop here, a removal, the end of the sign-in) cuts in
/// anywhere and ends what it had here before anybody is told.
pub async fn serve<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin + Send>(
    state: Arc<State>, peer: crate::peers::Peer, route: Route,
    tls: S, rtt: Option<Box<dyn Fn() -> Option<f64> + Send + Sync>>) {
    let mut io = tokio::io::BufReader::new(tls);
    let dev = peer.device.clone();
    let id = session_id();
    let ids = crate::auth::Ids { device: &dev, name: &peer.name, connection: &id, route: route.as_str(),
                                 peer: if peer.member { "member" } else { "listed" } };
    // One Hop session per target at a time (A-2).
    let Ok(_guard) = state.busy.try_lock() else {
        crate::auth::audit("tunnel-refused", &ids, "busy").await;
        let _ = tokio::time::timeout(GOODBYE, send(&mut io, &Msg::End { reason: "busy".into() })).await;
        return;
    };
    match tokio::time::timeout(HELLO_WAIT, recv(&mut io)).await {
        Ok(Ok(Msg::Hello { v: 1, .. })) => {}
        _ => return,
    }
    // Registered first, then looked up: a removal after this line stops it, one before shows in `still`.
    let stop = state.add(Session { id: id.clone(), direction: "incoming", device: dev.clone(), name: peer.name.clone(),
                                   state: "authenticating", route, rtt_ms: rtt.as_ref().and_then(|f| f()).unwrap_or(0.0), started: now_us(),
                                   auth: AuthInfo::default() });
    let still = || state.dir.allows(&peer) && !stop.asked();
    // `unlocked`: luma-hop-auth may have opened this device for this connection. `creds`: grd has its credentials.
    let (mut unlocked, mut creds, mut open) = (false, false, false);
    let reason = {
        let run = async {
            if !still() { return Ok("stopped"); }
            crate::auth::audit("tunnel-open", &ids, "").await;
            let user = user_name();
            // Password first, on every connection (P-1).
            let target = match crate::auth::request(&[("op", "state")], None).await.ok().and_then(|r| r.get("target").cloned()).as_deref() {
                Some("locked") => "locked", Some("signed-out") => "login", Some("active" | "attended") => "unlocked", _ => "",
            };
            send(&mut io, &Msg::Auth { method: "password".into(), user: user.clone(), target: target.into() }).await?;
            let mut tries = 0;
            let approval = loop {
                let Msg::Password { password } = tokio::time::timeout(Duration::from_secs(120), recv(&mut io)).await
                    .map_err(|_| std::io::Error::from(std::io::ErrorKind::TimedOut))?? else { return Ok("closed") };
                if !still() { return Ok("stopped"); }
                // Until its answer says otherwise; a stop withdraws the check and op=end follows (auth.rs Withdraw).
                unlocked = true;
                let reply = match crate::auth::verify(&ids, password).await {
                    Ok(r) => r,
                    Err(e) => { audit(&format!("{}: luma-hop-auth unavailable: {e}", peer.name)); return Ok("auth-failed"); }
                };
                let result = reply.get("result").map(String::as_str).unwrap_or("error");
                unlocked = result == "ok";
                match result {
                    "ok" => break needs_approval(&reply),
                    "wrong" => {
                        tries += 1;
                        if tries >= ATTEMPTS_PER_CONNECTION { return Ok("auth-failed"); }
                        send(&mut io, &Msg::Retry { left: ATTEMPTS_PER_CONNECTION - tries }).await?;
                    }
                    "locked-out" => return Ok("locked-out"),
                    "paused" => return Ok("paused"),
                    "off" => return Ok("off"),
                    "approval-limit" => return Ok("denied"),
                    _ => return Ok("auth-failed"),
                }
            };
            if !still() { return Ok("stopped"); }
            // luma-hop-auth wants someone at this device to allow it as well (A-1), default Deny after 30 s.
            if approval {
                state.update(&id, |s| s.state = "awaiting-approval");
                send(&mut io, &Msg::Auth { method: "approval".into(), user: user.clone(), target: String::new() }).await?;
                let (tx, rx) = oneshot::channel();
                state.approvals.lock().unwrap().insert(id.clone(), tx);
                state.emit(Event::Approval(id.clone(), dev.clone(), peer.name.clone()));
                crate::auth::audit("approval-asked", &ids, "").await;
                let answer = tokio::time::timeout(APPROVAL_WAIT, rx).await;
                if !matches!(answer, Ok(Ok(true))) {
                    crate::auth::audit("approval-denied", &ids, if answer.is_err() { "timeout" } else { "" }).await;
                    return Ok("denied");
                }
                crate::auth::audit("approval-granted", &ids, "").await;
                send(&mut io, &Msg::Approved).await?;
            }
            creds = true;
            let (rdp_user, rdp_password) = match crate::grd::rotate().await {
                Ok(c) => c,
                Err(e) => { audit(&format!("grd credentials: {e}")); return Ok("error"); }
            };
            let cert = state.cert_sha256.lock().unwrap().clone();
            let bus = zbus::Connection::session().await.ok();
            let mode = crate::grd::prepare_session(bus.as_ref()).await;
            let mut grd = match tokio::net::UnixStream::connect(crate::grd::socket()).await {
                Ok(s) => s,
                Err(e) => { audit(&format!("grd socket: {e}")); return Ok("error"); }
            };
            // Screen, input, clipboard and files are all RDP: they start with this and stop with `grd`.
            if !still() { return Ok("stopped"); }
            open = true;
            send(&mut io, &Msg::Ready { rdp_user, rdp_password, cert_sha256: cert }).await?;
            state.update(&id, |s| s.state = "active");
            crate::auth::audit("session-start", &ids, "").await;
            // Anything the viewer sent after its last control line is already RDP; `io` still has it.
            let pump = tokio::io::copy_bidirectional(&mut io, &mut grd);
            tokio::pin!(pump);
            let mut tick = tokio::time::interval(Duration::from_secs(1));
            // A mirrored screen that goes away (the TV switched off) leaves grd nothing to stream: end the session at
            // once rather than leave a frozen picture; Hop in again gets a virtual monitor.
            let gone = async { if mode == crate::grd::ShareMode::Mirror { crate::grd::screens_gone(bus).await } else { std::future::pending().await } };
            tokio::pin!(gone);
            loop {
                tokio::select! {
                    r = &mut pump => { r?; return Ok::<_, std::io::Error>("closed"); }
                    _ = &mut gone => { audit("the mirrored screen went away: session ended"); return Ok("closed"); }
                    _ = tick.tick() => if let Some(ms) = rtt.as_ref().and_then(|f| f()) { state.update(&id, |s| s.rtt_ms = ms); },
                }
            }
        };
        tokio::select! { biased; _ = stop.wait() => "stopped", r = run => r.unwrap_or("closed") }
    };
    // Nothing is carried any more. Lock and void the credentials; the goodbye waits for neither and neither for it.
    if state.approvals.lock().unwrap().remove(&id).is_some() { state.emit(Event::Withdrawn(id.clone())); }
    tokio::join!(
        async { if unlocked { crate::auth::end(&id).await; } },
        async { if creds { let _ = crate::grd::rotate().await; } },
        async {
            if !open { let _ = tokio::time::timeout(GOODBYE, send(&mut io, &Msg::End { reason: reason.into() })).await; }
            drop(io);
        },
    );
    crate::auth::audit(if open { "session-stop" } else { "tunnel-closed" }, &ids, reason).await;
    state.end(&id, reason);
}


#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex as StdMutex;
    use tokio::io::AsyncWriteExt;

    #[test]
    fn no_screen_means_a_virtual_monitor() {
        use crate::grd::ShareMode;
        assert_eq!(ShareMode::for_screens(Some(1)), ShareMode::Mirror);
        assert_eq!(ShareMode::for_screens(Some(0)), ShareMode::Extend);
        assert_eq!(ShareMode::for_screens(None), ShareMode::Extend);
        assert_eq!(ShareMode::Extend.setting(), "extend");
    }

    /// A stand-in luma-hop-auth on a SOCK_SEQPACKET socket: `op=state` says `attended`, each `op=verify` takes the
    /// next verdict, everything else is ok. Returns the ops it saw, in order.
    fn fake_auth(verdicts: Vec<&'static str>) -> (std::path::PathBuf, Arc<StdMutex<Vec<String>>>) {
        fake_auth_with("attended", "result=ok\naction=none\npresence=attended\n", verdicts)
    }

    /// As `fake_auth`, with the target state luma-hop-auth reports and its reply to a right password. Verify lines
    /// in the log carry the `peer=` header the host sent.
    fn fake_auth_with(target: &'static str, ok: &'static str, verdicts: Vec<&'static str>)
        -> (std::path::PathBuf, Arc<StdMutex<Vec<String>>>) {
        let dir = std::env::temp_dir().join(format!("hop-host-test-{}-{}", std::process::id(), session_id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("auth.sock");
        let fd = unsafe {
            let fd = libc::socket(libc::AF_UNIX, libc::SOCK_SEQPACKET, 0);
            let mut addr: libc::sockaddr_un = std::mem::zeroed();
            addr.sun_family = libc::AF_UNIX as _;
            for (i, b) in path.to_str().unwrap().bytes().enumerate() { addr.sun_path[i] = b as _; }
            assert_eq!(libc::bind(fd, &addr as *const _ as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_un>() as _), 0);
            assert_eq!(libc::listen(fd, 8), 0);
            fd
        };
        let seen = Arc::new(StdMutex::new(Vec::new()));
        let log = seen.clone();
        std::thread::spawn(move || {
            let mut verdicts = verdicts.into_iter();
            loop {
                let c = unsafe { libc::accept(fd, std::ptr::null_mut(), std::ptr::null_mut()) };
                if c < 0 { return; }
                let mut buf = [0u8; 4096];
                let n = unsafe { libc::recv(c, buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0) };
                let text = String::from_utf8_lossy(&buf[..n.max(0) as usize]).into_owned();
                let header = text.split("\n\n").next().unwrap_or("");
                let op = header.lines().find_map(|l| l.strip_prefix("op=")).unwrap_or("").to_string();
                let event = header.lines().find_map(|l| l.strip_prefix("event=")).map(|e| format!(":{e}")).unwrap_or_default();
                let reply = match op.as_str() {
                    "state" => format!("result=ok\ntarget={target}\n"),
                    "verify" => {
                        let secret = text.split_once("\n\n").map(|x| x.1).unwrap_or("");
                        let peer = header.lines().find_map(|l| l.strip_prefix("peer=")).unwrap_or("");
                        log.lock().unwrap().push(format!("verify:{secret}"));
                        log.lock().unwrap().push(format!("peer:{peer}"));
                        match verdicts.next().unwrap_or("error") {
                            "ok" => ok.into(),
                            v => format!("result={v}\nretry-after=900\n"),
                        }
                    }
                    _ => "result=ok\n".into(),
                };
                if op != "verify" { log.lock().unwrap().push(format!("{op}{event}")); }
                unsafe { libc::send(c, reply.as_ptr() as *const libc::c_void, reply.len(), 0); libc::close(c); }
            }
        });
        (path, seen)
    }

    fn peer() -> crate::peers::Peer {
        crate::peers::Peer { device: "dev1".into(), name: "Viewer".into(), class: String::new(), addrs: vec![], key: [7; 32],
                             same_network: true, member: false, hosts: true }
    }
    /// Signed in, with this device on the list.
    fn listed(p: crate::peers::Peer) -> Arc<State> { let s = Arc::new(State::default()); s.dir.set(vec![p]); s }
    fn own_device() -> crate::peers::Peer { crate::peers::Peer { member: true, ..peer() } }

    /// A stand-in grd: `grdctl` on PATH that accepts the session credentials, and the RDP socket in
    /// $XDG_RUNTIME_DIR/luma-hop that echoes what it gets. Call with TEST_SOCKET held (it sets process env).
    fn fake_grd() -> std::path::PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("hop-grd-test-{}-{}", std::process::id(), session_id()));
        std::fs::create_dir_all(dir.join("bin")).unwrap();
        std::fs::create_dir_all(dir.join("run/luma-hop")).unwrap();
        let grdctl = dir.join("bin/grdctl");
        std::fs::write(&grdctl, "#!/bin/sh\ncat >/dev/null\nexit 0\n").unwrap();
        std::fs::set_permissions(&grdctl, std::fs::Permissions::from_mode(0o755)).unwrap();
        std::env::set_var("PATH", format!("{}:{}", dir.join("bin").display(), std::env::var("PATH").unwrap_or_default()));
        std::env::set_var("XDG_RUNTIME_DIR", dir.join("run"));
        let listener = std::os::unix::net::UnixListener::bind(dir.join("run/luma-hop/rdp.sock")).unwrap();
        std::thread::spawn(move || {
            for c in listener.incoming() {
                let Ok(mut c) = c else { return };
                std::thread::spawn(move || { let mut r = c.try_clone().unwrap(); let _ = std::io::copy(&mut r, &mut c); });
            }
        });
        dir
    }

    /// The viewer side up to the password: Hello, the password request, the password.
    async fn hello_and_password<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(v: &mut tokio::io::BufReader<S>, pw: &str) -> String {
        send(v, &Msg::Hello { v: 1, name: "Viewer".into() }).await.unwrap();
        let Msg::Auth { method, target, .. } = recv(v).await.unwrap() else { panic!("no password request") };
        assert_eq!(method, "password");
        send(v, &Msg::Password { password: pw.into() }).await.unwrap();
        target
    }

    async fn approval_sender(state: &State, id_wait: Duration) -> Option<oneshot::Sender<bool>> {
        let end = tokio::time::Instant::now() + id_wait;
        while tokio::time::Instant::now() < end {
            let k = state.approvals.lock().unwrap().keys().next().cloned();
            if let Some(k) = k { return state.approvals.lock().unwrap().remove(&k); }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        None
    }

    /// P-1/A-1 (H4-1): someone at the host never replaces the password. The host asks for the password first,
    /// counts wrong ones, asks for approval only after luma-hop-auth said ok, and a refusal ends the session
    /// without RDP credentials and relocks through op=end.
    #[tokio::test]
    async fn attended_host_needs_password_then_approval() {
        let _env = crate::auth::TEST_SOCKET.lock().await;
        let (path, seen) = fake_auth(vec!["wrong", "ok"]);
        std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
        let state = listed(peer());
        let (viewer, host) = tokio::io::duplex(1 << 16);
        let task = tokio::spawn(serve(state.clone(), peer(), Route::Local, host, None));
        let mut v = tokio::io::BufReader::new(viewer);
        send(&mut v, &Msg::Hello { v: 1, name: "Viewer".into() }).await.unwrap();
        assert!(matches!(recv(&mut v).await.unwrap(), Msg::Auth { method, .. } if method == "password"));
        // Skipping the password is not a way in: approval is never offered before it.
        assert!(state.approvals.lock().unwrap().is_empty());
        send(&mut v, &Msg::Password { password: "nope".into() }).await.unwrap();
        assert_eq!(recv(&mut v).await.unwrap(), Msg::Retry { left: 2 });
        assert!(state.approvals.lock().unwrap().is_empty(), "no approval after a wrong password");
        send(&mut v, &Msg::Password { password: "right".into() }).await.unwrap();
        assert!(matches!(recv(&mut v).await.unwrap(), Msg::Auth { method, .. } if method == "approval"));
        approval_sender(&state, Duration::from_secs(5)).await.expect("approval asked").send(false).unwrap();
        assert_eq!(recv(&mut v).await.unwrap(), Msg::End { reason: "denied".into() });
        task.await.unwrap();
        let ops = seen.lock().unwrap().clone();
        let at = |op: &str| ops.iter().position(|o| o == op).unwrap_or_else(|| panic!("{op} missing from {ops:?}"));
        assert!(at("verify:nope") < at("verify:right") && at("verify:right") < at("audit:approval-asked"), "{ops:?}");
        assert!(ops.contains(&"end".to_string()), "a verified connection is ended at luma-hop-auth: {ops:?}");
        assert!(state.list().is_empty());
    }

    /// L-1 (H4-4): luma-hop-auth's lockout is final for the connection; the host keeps no count of its own. The
    /// account's own devices, which skip approval, are locked out the same way.
    #[tokio::test]
    async fn locked_out_ends_without_approval_or_rdp() {
        let _env = crate::auth::TEST_SOCKET.lock().await;
        let (path, seen) = fake_auth(vec!["locked-out"]);
        std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
        let state = listed(own_device());
        let (viewer, host) = tokio::io::duplex(1 << 16);
        let task = tokio::spawn(serve(state.clone(), own_device(), Route::Direct, host, None));
        let mut v = tokio::io::BufReader::new(viewer);
        send(&mut v, &Msg::Hello { v: 1, name: "Viewer".into() }).await.unwrap();
        let _ = recv(&mut v).await.unwrap();
        send(&mut v, &Msg::Password { password: "guess".into() }).await.unwrap();
        assert_eq!(recv(&mut v).await.unwrap(), Msg::End { reason: "locked-out".into() });
        task.await.unwrap();
        let ops = seen.lock().unwrap().clone();
        assert!(!ops.iter().any(|o| o.contains("approval") || o == "end"), "{ops:?}");
    }
    /// A-1 (owner decision 2026-11-30): one of the account's own devices with the right password comes in with
    /// nobody at this device answering anything, even when someone is here. The session is listed (the shell's
    /// indicator and resident notification read Sessions, V-1), Stop here ends it, and luma-hop-auth relocks.
    #[tokio::test]
    async fn own_device_comes_in_unattended_and_stop_ends_it() {
        let _env = crate::auth::TEST_SOCKET.lock().await;
        let (path, seen) = fake_auth_with("attended", "result=ok\naction=none\npresence=attended\napproval=none\n", vec!["ok"]);
        std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
        let _grd = fake_grd();
        let state = listed(own_device());
        *state.cert_sha256.lock().unwrap() = "ab".repeat(32);
        let (viewer, host) = tokio::io::duplex(1 << 16);
        let task = tokio::spawn(serve(state.clone(), own_device(), Route::Local, host, None));
        let mut v = tokio::io::BufReader::new(viewer);
        hello_and_password(&mut v, "right").await;
        // Straight to RDP: no approval message, no approval request on the bus.
        let Msg::Ready { rdp_user, rdp_password, cert_sha256 } = recv(&mut v).await.unwrap() else { panic!("not ready") };
        assert!(rdp_user.starts_with("hop-") && rdp_password.len() >= 24 && cert_sha256 == "ab".repeat(32));
        assert!(state.approvals.lock().unwrap().is_empty());
        // The tunnel now carries RDP to grd.
        v.get_mut().write_all(b"rdp-bytes").await.unwrap();
        let mut echo = [0u8; 9];
        tokio::io::AsyncReadExt::read_exact(&mut v, &mut echo).await.unwrap();
        assert_eq!(&echo, b"rdp-bytes");
        let s = state.list();
        assert_eq!((s.len(), s[0].state, s[0].direction, s[0].name.as_str()), (1, "active", "incoming", "Viewer"));
        state.stop(&s[0].id);
        task.await.unwrap();
        assert!(state.list().is_empty());
        let ops = seen.lock().unwrap().clone();
        assert!(ops.contains(&"peer:member".to_string()), "{ops:?}");
        assert!(!ops.iter().any(|o| o.contains("approval")), "{ops:?}");
        let at = |op: &str| ops.iter().position(|o| o == op).unwrap_or_else(|| panic!("{op} missing from {ops:?}"));
        assert!(at("audit:session-start") < at("end") && at("end") < at("audit:session-stop"), "{ops:?}");
    }

    /// Wi-Fi low latency on the host for the session's life: none while authenticating, held once it is active,
    /// released when the tunnel dies under it (no Stop, no End from the viewer).
    #[tokio::test]
    async fn wifi_hold_lasts_the_session_and_ends_with_a_dead_tunnel() {
        use crate::wifihold::testing::{next, nothing, record, Call};
        let _env = crate::auth::TEST_SOCKET.lock().await;
        let (path, _seen) = fake_auth_with("attended", "result=ok\naction=none\npresence=attended\napproval=none\n", vec!["ok"]);
        std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
        let _grd = fake_grd();
        let state = listed(own_device());
        let mut calls = record(&state.wifi, false);
        *state.cert_sha256.lock().unwrap() = "ab".repeat(32);
        let (viewer, host) = tokio::io::duplex(1 << 16);
        let task = tokio::spawn(serve(state.clone(), own_device(), Route::Local, host, None));
        let mut v = tokio::io::BufReader::new(viewer);
        send(&mut v, &Msg::Hello { v: 1, name: "Viewer".into() }).await.unwrap();
        let Msg::Auth { .. } = recv(&mut v).await.unwrap() else { panic!("no password request") };
        assert_eq!(state.list()[0].state, "authenticating");
        nothing(&mut calls, Duration::from_millis(50)).await;
        send(&mut v, &Msg::Password { password: "right".into() }).await.unwrap();
        let Msg::Ready { .. } = recv(&mut v).await.unwrap() else { panic!("not ready") };
        assert_eq!(next(&mut calls).await, Call::Hold("hop".into(), "Hop session with Viewer".into(), 1));
        drop(v);
        tokio::time::timeout(Duration::from_secs(5), task).await.expect("session did not end").unwrap();
        assert!(state.list().is_empty());
        assert_eq!(next(&mut calls).await, Call::Release(1));
    }

    /// Both directions share one hold: an outgoing session (Hop1.Connect, this device viewing) holds from active to
    /// its end like an incoming one; Wi-Fi goes back to power save only when the last one ends.
    #[tokio::test]
    async fn wifi_hold_covers_both_directions() {
        use crate::wifihold::testing::{next, nothing, record, Call};
        let state = State::default();
        let mut calls = record(&state.wifi, false);
        let session = |id: &str, direction, name: &str| Session {
            id: id.into(), direction, device: name.into(), name: name.into(), state: "authenticating",
            route: Route::Local, rtt_ms: 0.0, started: 0, auth: AuthInfo::default() };
        state.add(session("out", "outgoing", "XPS"));
        state.update("out", |s| s.state = "awaiting-approval");
        nothing(&mut calls, Duration::from_millis(50)).await;
        state.update("out", |s| s.state = "active");
        assert_eq!(next(&mut calls).await, Call::Hold("hop".into(), "Hop session with XPS".into(), 1));
        state.update("out", |s| s.rtt_ms = 3.0);
        state.add(session("in", "incoming", "A16"));
        state.update("in", |s| s.state = "active");
        assert_eq!(next(&mut calls).await, Call::Hold("hop".into(), "Hop session with A16, XPS".into(), 2));
        assert_eq!(next(&mut calls).await, Call::Release(1));
        state.end("out", "error");
        assert_eq!(next(&mut calls).await, Call::Hold("hop".into(), "Hop session with A16".into(), 3));
        assert_eq!(next(&mut calls).await, Call::Release(2));
        state.end("in", "closed");
        assert_eq!(next(&mut calls).await, Call::Release(3));
        nothing(&mut calls, Duration::from_millis(50)).await;
    }

    /// No WifiPower1 on this image: sessions run as before.
    #[tokio::test]
    async fn wifi_hold_service_absent() {
        use crate::wifihold::testing::{next, nothing, record, Call};
        let state = State::default();
        let mut calls = record(&state.wifi, true);
        state.add(Session { id: "s".into(), direction: "incoming", device: "d".into(), name: "XPS".into(), state: "active",
                            route: Route::Local, rtt_ms: 0.0, started: 0, auth: AuthInfo::default() });
        assert_eq!(next(&mut calls).await, Call::Absent);
        state.end("s", "closed");
        assert!(state.list().is_empty());
        nothing(&mut calls, Duration::from_millis(50)).await;
    }

    /// The locked and signed-out targets take the same unattended path: luma-hop-auth unlocks or signs in on the
    /// right password (S-1, S-2), the host tells the viewer which, and nothing waits for an answer here.
    #[tokio::test]
    async fn own_device_into_locked_and_signed_out_targets() {
        for (target, shown, action) in [("locked", "locked", "unlocked"), ("signed-out", "login", "signed-in")] {
            let _env = crate::auth::TEST_SOCKET.lock().await;
            let ok: &'static str = Box::leak(format!("result=ok\naction={action}\npresence=unattended\napproval=none\n").into_boxed_str());
            let (path, seen) = fake_auth_with(target, ok, vec!["ok"]);
            std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
            let _grd = fake_grd();
            let state = listed(own_device());
            let (viewer, host) = tokio::io::duplex(1 << 16);
            let task = tokio::spawn(serve(state.clone(), own_device(), Route::Direct, host, None));
            let mut v = tokio::io::BufReader::new(viewer);
            assert_eq!(hello_and_password(&mut v, "right").await, shown);
            assert!(matches!(recv(&mut v).await.unwrap(), Msg::Ready { .. }), "{target}");
            drop(v);
            task.await.unwrap();
            let ops = seen.lock().unwrap().clone();
            assert!(ops.contains(&"end".to_string()) && !ops.iter().any(|o| o.contains("approval")), "{target}: {ops:?}");
        }
    }

    /// A peer only in peers.json is not a verified account member: luma-hop-auth says `approval=ask` and the host
    /// asks someone here, as before. An older luma-hop-auth without `approval=` still gets asked when attended.
    #[tokio::test]
    async fn non_member_still_needs_approval() {
        for ok in ["result=ok\naction=none\npresence=attended\napproval=ask\n", "result=ok\naction=none\npresence=attended\n"] {
            let _env = crate::auth::TEST_SOCKET.lock().await;
            let (path, seen) = fake_auth_with("attended", ok, vec!["ok"]);
            std::env::set_var("LUMA_HOP_AUTH_SOCKET", &path);
            let state = listed(peer());
            let (viewer, host) = tokio::io::duplex(1 << 16);
            let task = tokio::spawn(serve(state.clone(), peer(), Route::Local, host, None));
            let mut v = tokio::io::BufReader::new(viewer);
            hello_and_password(&mut v, "right").await;
            assert!(matches!(recv(&mut v).await.unwrap(), Msg::Auth { method, .. } if method == "approval"));
            approval_sender(&state, Duration::from_secs(5)).await.expect("approval asked").send(false).unwrap();
            assert_eq!(recv(&mut v).await.unwrap(), Msg::End { reason: "denied".into() });
            task.await.unwrap();
            assert!(seen.lock().unwrap().contains(&"peer:listed".to_string()));
        }
    }

    #[test]
    fn approval_verdict() {
        let r = |s: &str| s.lines().filter_map(|l| l.split_once('=')).map(|(k, v)| (k.to_string(), v.to_string())).collect();
        assert!(!needs_approval(&r("presence=attended\napproval=none")));
        assert!(needs_approval(&r("presence=unattended\napproval=ask")));
        assert!(needs_approval(&r("presence=attended")));
        assert!(!needs_approval(&r("presence=unattended")));
        assert!(needs_approval(&r("approval=garbage")));
        assert!(needs_approval(&r("")), "no presence from an old luma-hop-auth: ask");
    }
}
