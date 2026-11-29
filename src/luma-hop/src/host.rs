// SPDX-License-Identifier: Apache-2.0
//! The host side: accept a tunnel from one of the account's devices, prove the person (this account's password
//! through luma-hop-auth on every connection, then approval here as well when someone is at this device; security.md
//! P-1, A-1), then hand the tunnel to grd. Lockout and pause are luma-hop-auth's (L-1).
use crate::proto::{recv, send, Msg};
use crate::transport::Route;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::AsyncWriteExt;
use tokio::sync::{oneshot, Notify};

const ATTEMPTS_PER_CONNECTION: u32 = 3;
const APPROVAL_WAIT: Duration = Duration::from_secs(30);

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

#[derive(Default)]
pub struct State {
    pub sessions: Mutex<HashMap<String, (Session, Arc<Notify>)>>,
    pub approvals: Mutex<HashMap<String, oneshot::Sender<bool>>>,
    /// Outgoing sessions waiting for Hop1.Authenticate.
    pub passwords: Mutex<HashMap<String, tokio::sync::mpsc::Sender<String>>>,
    pub events: Mutex<Option<tokio::sync::mpsc::UnboundedSender<Event>>>,
    busy: tokio::sync::Mutex<()>,
    pub cert_sha256: Mutex<String>,
}

pub fn now_us() -> i64 { std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_micros() as i64).unwrap_or(0) }

pub fn audit(what: &str) { eprintln!("luma-hop audit: {what}"); }

impl State {
    pub fn emit(&self, e: Event) { if let Some(tx) = &*self.events.lock().unwrap() { let _ = tx.send(e); } }
    pub fn update(&self, id: &str, f: impl FnOnce(&mut Session)) {
        let s = { let mut m = self.sessions.lock().unwrap(); m.get_mut(id).map(|(s, _)| { f(s); s.clone() }) };
        if let Some(s) = s { self.emit(Event::Changed(s)); }
    }
    pub fn add(&self, s: Session) -> Arc<Notify> {
        let stop = Arc::new(Notify::new());
        self.sessions.lock().unwrap().insert(s.id.clone(), (s.clone(), stop.clone()));
        self.emit(Event::Changed(s));
        stop
    }
    pub fn end(&self, id: &str, reason: &'static str) {
        self.passwords.lock().unwrap().remove(id);
        if self.sessions.lock().unwrap().remove(id).is_some() { self.emit(Event::Ended(id.into(), reason)); }
    }
    pub fn stop(&self, id: &str) { if let Some((_, n)) = self.sessions.lock().unwrap().get(id) { n.notify_one(); } }
    pub fn list(&self) -> Vec<Session> { self.sessions.lock().unwrap().values().map(|(s, _)| s.clone()).collect() }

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

/// One incoming tunnel, already TLS-authenticated as `peer`.
pub async fn serve<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin + Send>(
    state: Arc<State>, peer: crate::peers::Peer, route: Route,
    tls: S, rtt: Option<Box<dyn Fn() -> Option<f64> + Send + Sync>>) {
    let mut io = tokio::io::BufReader::new(tls);
    let dev = peer.device.clone();
    let id = session_id();
    let ids = crate::auth::Ids { device: &dev, name: &peer.name, connection: &id, route: route.as_str() };
    // One Hop session per target at a time (A-2).
    let Ok(_guard) = state.busy.try_lock() else {
        crate::auth::audit("tunnel-refused", &ids, "busy").await;
        let _ = send(&mut io, &Msg::End { reason: "busy".into() }).await;
        return;
    };
    match tokio::time::timeout(Duration::from_secs(15), recv(&mut io)).await {
        Ok(Ok(Msg::Hello { v: 1, .. })) => {}
        _ => return,
    }
    let stop = state.add(Session { id: id.clone(), direction: "incoming", device: dev.clone(), name: peer.name.clone(),
                                   state: "authenticating", route, rtt_ms: rtt.as_ref().and_then(|f| f()).unwrap_or(0.0), started: now_us(),
                                   auth: AuthInfo::default() });
    crate::auth::audit("tunnel-open", &ids, "").await;
    let user = user_name();
    let mut verified = false;
    let result = async {
        // Password first, on every connection (P-1).
        let target = match crate::auth::request(&[("op", "state")], None).await.ok().and_then(|r| r.get("target").cloned()).as_deref() {
            Some("locked") => "locked", Some("signed-out") => "login", Some("active" | "attended") => "unlocked", _ => "",
        };
        send(&mut io, &Msg::Auth { method: "password".into(), user: user.clone(), target: target.into() }).await?;
        let mut tries = 0;
        let presence = loop {
            let Msg::Password { password } = tokio::time::timeout(Duration::from_secs(120), recv(&mut io)).await
                .map_err(|_| std::io::Error::from(std::io::ErrorKind::TimedOut))?? else { return Ok(Err("closed")) };
            let reply = match crate::auth::verify(&ids, password).await {
                Ok(r) => r,
                Err(e) => { audit(&format!("{}: luma-hop-auth unavailable: {e}", peer.name)); return Ok(Err("auth-failed")); }
            };
            match reply.get("result").map(String::as_str).unwrap_or("error") {
                "ok" => { verified = true; break reply.get("presence").cloned().unwrap_or_default(); }
                "wrong" => {
                    tries += 1;
                    if tries >= ATTEMPTS_PER_CONNECTION { return Ok(Err("auth-failed")); }
                    send(&mut io, &Msg::Retry { left: ATTEMPTS_PER_CONNECTION - tries }).await?;
                }
                "locked-out" => return Ok(Err("locked-out")),
                "paused" => return Ok(Err("paused")),
                "off" => return Ok(Err("off")),
                "approval-limit" => return Ok(Err("denied")),
                _ => return Ok(Err("auth-failed")),
            }
        };
        // Someone is at this device: they allow it as well (A-1), default Deny after 30 s.
        if presence == "attended" {
            state.update(&id, |s| s.state = "awaiting-approval");
            send(&mut io, &Msg::Auth { method: "approval".into(), user: user.clone(), target: String::new() }).await?;
            let (tx, rx) = oneshot::channel();
            state.approvals.lock().unwrap().insert(id.clone(), tx);
            state.emit(Event::Approval(id.clone(), dev.clone(), peer.name.clone()));
            crate::auth::audit("approval-asked", &ids, "").await;
            let answer = tokio::time::timeout(APPROVAL_WAIT, rx).await;
            state.approvals.lock().unwrap().remove(&id);
            if !matches!(answer, Ok(Ok(true))) {
                if answer.is_err() { state.emit(Event::Withdrawn(id.clone())); }
                crate::auth::audit("approval-denied", &ids, if answer.is_err() { "timeout" } else { "" }).await;
                return Ok(Err("denied"));
            }
            crate::auth::audit("approval-granted", &ids, "").await;
            send(&mut io, &Msg::Approved).await?;
        }
        Ok::<_, std::io::Error>(Ok(()))
    };
    let outcome = tokio::select! { r = result => r, _ = stop.notified() => Ok(Err("stopped")) };
    match outcome {
        Ok(Ok(())) => {}
        Ok(Err(reason)) => {
            let _ = send(&mut io, &Msg::End { reason: reason.into() }).await;
            if verified { crate::auth::end(&id).await; }
            crate::auth::audit("tunnel-closed", &ids, reason).await;
            state.end(&id, reason);
            return;
        }
        Err(_) => { if verified { crate::auth::end(&id).await; } state.end(&id, "closed"); return; }
    }
    let (rdp_user, rdp_password) = match crate::grd::rotate().await {
        Ok(c) => c,
        Err(e) => { audit(&format!("grd credentials: {e}")); let _ = send(&mut io, &Msg::End { reason: "error".into() }).await; crate::auth::end(&id).await; state.end(&id, "error"); return; }
    };
    let cert = state.cert_sha256.lock().unwrap().clone();
    let mut grd = match tokio::net::UnixStream::connect(crate::grd::socket()).await {
        Ok(s) => s,
        Err(e) => { audit(&format!("grd socket: {e}")); let _ = send(&mut io, &Msg::End { reason: "error".into() }).await; crate::auth::end(&id).await; state.end(&id, "error"); return; }
    };
    if send(&mut io, &Msg::Ready { rdp_user, rdp_password, cert_sha256: cert }).await.is_err() {
        crate::auth::end(&id).await; state.end(&id, "closed"); return;
    }
    state.update(&id, |s| s.state = "active");
    crate::auth::audit("session-start", &ids, "").await;
    // Anything the viewer sent after its last control line is already RDP.
    let pending = io.buffer().to_vec();
    let mut tls = io.into_inner();
    let reason = async {
        if !pending.is_empty() { grd.write_all(&pending).await?; }
        let pump = tokio::io::copy_bidirectional(&mut tls, &mut grd);
        tokio::pin!(pump);
        let mut tick = tokio::time::interval(Duration::from_secs(1));
        loop {
            tokio::select! {
                r = &mut pump => { r?; return Ok::<_, std::io::Error>("closed"); }
                _ = stop.notified() => return Ok("stopped"),
                _ = tick.tick() => if let Some(ms) = rtt.as_ref().and_then(|f| f()) { state.update(&id, |s| s.rtt_ms = ms); },
            }
        }
    }.await.unwrap_or("closed");
    // The session's credentials stop working now.
    let _ = crate::grd::rotate().await;
    crate::auth::end(&id).await;
    crate::auth::audit("session-stop", &ids, reason).await;
    state.end(&id, reason);
}

