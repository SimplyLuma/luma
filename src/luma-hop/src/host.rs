// SPDX-License-Identifier: Apache-2.0
//! The host side: accept a tunnel from one of the account's devices, prove the person (approval on this device
//! when someone is at it, else this account's password through the PAM helper), then hand the tunnel to grd.
use crate::proto::{recv, send, Msg};
use crate::transport::Route;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;
use tokio::sync::{oneshot, Notify};

pub const FAILURES: usize = 5;
pub const WINDOW: Duration = Duration::from_secs(15 * 60);
const ATTEMPTS_PER_CONNECTION: u32 = 3;
const APPROVAL_WAIT: Duration = Duration::from_secs(30);

#[derive(Clone, Debug)]
pub struct Session {
    pub id: String, pub direction: &'static str, pub device: String, pub name: String,
    pub state: &'static str, pub route: Route, pub rtt_ms: f64, pub started: i64,
}

pub enum Event { Changed(Session), Ended(String, &'static str), Approval(String, String, String), Withdrawn(String) }

#[derive(Default)]
pub struct State {
    pub sessions: Mutex<HashMap<String, (Session, Arc<Notify>)>>,
    pub approvals: Mutex<HashMap<String, oneshot::Sender<bool>>>,
    failures: Mutex<HashMap<String, Vec<Instant>>>,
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
        if self.sessions.lock().unwrap().remove(id).is_some() { self.emit(Event::Ended(id.into(), reason)); }
    }
    pub fn stop(&self, id: &str) { if let Some((_, n)) = self.sessions.lock().unwrap().get(id) { n.notify_one(); } }
    pub fn list(&self) -> Vec<Session> { self.sessions.lock().unwrap().values().map(|(s, _)| s.clone()).collect() }

    /// Recent failures from this device, after dropping old ones.
    fn failures(&self, device: &str) -> usize {
        let mut m = self.failures.lock().unwrap();
        let v = m.entry(device.into()).or_default();
        v.retain(|t| t.elapsed() < WINDOW);
        v.len()
    }
    fn fail(&self, device: &str) -> usize {
        let mut m = self.failures.lock().unwrap();
        let v = m.entry(device.into()).or_default();
        v.push(Instant::now());
        v.len()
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

/// Someone is at this device: the screen is unlocked and there was input in the last five minutes.
pub async fn someone_present(bus: &zbus::Connection) -> bool {
    let locked = bus.call_method(Some("org.gnome.ScreenSaver"), "/org/gnome/ScreenSaver", Some("org.gnome.ScreenSaver"), "GetActive", &())
        .await.ok().and_then(|r| r.body().deserialize::<bool>().ok()).unwrap_or(true);
    if locked { return false; }
    let idle = bus.call_method(Some("org.gnome.Mutter.IdleMonitor"), "/org/gnome/Mutter/IdleMonitor/Core",
                               Some("org.gnome.Mutter.IdleMonitor"), "GetIdletime", &())
        .await.ok().and_then(|r| r.body().deserialize::<u64>().ok()).unwrap_or(u64::MAX);
    idle < 5 * 60 * 1000
}

pub enum Verdict { Ok, Wrong, Locked, Refused }

/// The H4 hook: `/usr/libexec/luma-hop-auth --user <name>`, password on stdin. No helper: refused.
pub async fn check_password(user: &str, password: &str) -> Verdict {
    let helper = std::env::var("LUMA_HOP_AUTH_HELPER").unwrap_or_else(|_| "/usr/libexec/luma-hop-auth".into());
    let Ok(mut child) = tokio::process::Command::new(&helper).args(["--user", user]).stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).kill_on_drop(true).spawn() else { return Verdict::Refused };
    let mut stdin = child.stdin.take().unwrap();
    let _ = stdin.write_all(password.as_bytes()).await;
    let _ = stdin.write_all(b"\n").await;
    drop(stdin);
    match tokio::time::timeout(Duration::from_secs(15), child.wait()).await {
        Ok(Ok(s)) => match s.code() { Some(0) => Verdict::Ok, Some(1) => Verdict::Wrong, Some(2) => Verdict::Locked, _ => Verdict::Refused },
        _ => Verdict::Refused,
    }
}

/// One incoming tunnel, already TLS-authenticated as `peer`.
pub async fn serve<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin + Send>(
    state: Arc<State>, bus: Option<zbus::Connection>, peer: crate::peers::Peer, route: Route,
    tls: S, rtt: Option<Box<dyn Fn() -> Option<f64> + Send + Sync>>) {
    let mut io = tokio::io::BufReader::new(tls);
    let dev = peer.device.clone();
    if state.failures(&dev) >= FAILURES {
        audit(&format!("refused {} ({dev}): locked out", peer.name));
        let _ = send(&mut io, &Msg::End { reason: "locked-out".into() }).await;
        return;
    }
    let Ok(_guard) = state.busy.try_lock() else {
        let _ = send(&mut io, &Msg::End { reason: "busy".into() }).await;
        return;
    };
    match tokio::time::timeout(Duration::from_secs(15), recv(&mut io)).await {
        Ok(Ok(Msg::Hello { v: 1, .. })) => {}
        _ => return,
    }
    let id = session_id();
    let stop = state.add(Session { id: id.clone(), direction: "incoming", device: dev.clone(), name: peer.name.clone(),
                                   state: "authenticating", route, rtt_ms: rtt.as_ref().and_then(|f| f()).unwrap_or(0.0), started: now_us() });
    audit(&format!("{} ({dev}) connected over {}", peer.name, route.as_str()));
    let user = user_name();
    let result = async {
        let mut approved = false;
        if let Some(bus) = &bus {
            if someone_present(bus).await {
                state.update(&id, |s| s.state = "awaiting-approval");
                send(&mut io, &Msg::Auth { method: "approval".into(), user: user.clone() }).await?;
                let (tx, rx) = oneshot::channel();
                state.approvals.lock().unwrap().insert(id.clone(), tx);
                state.emit(Event::Approval(id.clone(), dev.clone(), peer.name.clone()));
                let answer = tokio::time::timeout(APPROVAL_WAIT, rx).await;
                state.approvals.lock().unwrap().remove(&id);
                match answer {
                    Ok(Ok(true)) => { approved = true; send(&mut io, &Msg::Approved).await?; audit(&format!("{} approved on this device", peer.name)); }
                    Ok(Ok(false)) => { audit(&format!("{} denied on this device", peer.name)); return Ok::<_, std::io::Error>(Err("denied")); }
                    _ => state.emit(Event::Withdrawn(id.clone())),
                }
                state.update(&id, |s| s.state = "authenticating");
            }
        }
        if !approved {
            send(&mut io, &Msg::Auth { method: "password".into(), user: user.clone() }).await?;
            let mut tries = 0;
            loop {
                let Msg::Password { password } = tokio::time::timeout(Duration::from_secs(120), recv(&mut io)).await
                    .map_err(|_| std::io::Error::from(std::io::ErrorKind::TimedOut))?? else { return Ok(Err("closed")) };
                match check_password(&user, &password).await {
                    Verdict::Ok => { audit(&format!("{} signed in with the password", peer.name)); break; }
                    Verdict::Locked => { audit(&format!("{}: account locked", peer.name)); return Ok(Err("locked-out")); }
                    Verdict::Refused => { audit(&format!("{}: password check unavailable", peer.name)); return Ok(Err("auth-failed")); }
                    Verdict::Wrong => {
                        tries += 1;
                        let total = state.fail(&dev);
                        audit(&format!("{}: wrong password ({total} in 15 min)", peer.name));
                        if total >= FAILURES { return Ok(Err("locked-out")); }
                        if tries >= ATTEMPTS_PER_CONNECTION { return Ok(Err("auth-failed")); }
                        send(&mut io, &Msg::Retry { left: (ATTEMPTS_PER_CONNECTION - tries).min((FAILURES - total) as u32) }).await?;
                    }
                }
            }
        }
        Ok(Ok(()))
    };
    let outcome = tokio::select! { r = result => r, _ = stop.notified() => Ok(Err("stopped")) };
    match outcome {
        Ok(Ok(())) => {}
        Ok(Err(reason)) => { let _ = send(&mut io, &Msg::End { reason: reason.into() }).await; state.end(&id, if reason == "closed" { "closed" } else { leak(reason) }); return; }
        Err(_) => { state.end(&id, "closed"); return; }
    }
    let (rdp_user, rdp_password) = match crate::grd::rotate().await {
        Ok(c) => c,
        Err(e) => { audit(&format!("grd credentials: {e}")); let _ = send(&mut io, &Msg::End { reason: "error".into() }).await; state.end(&id, "error"); return; }
    };
    let cert = state.cert_sha256.lock().unwrap().clone();
    let mut grd = match tokio::net::UnixStream::connect(crate::grd::socket()).await {
        Ok(s) => s,
        Err(e) => { audit(&format!("grd socket: {e}")); let _ = send(&mut io, &Msg::End { reason: "error".into() }).await; state.end(&id, "error"); return; }
    };
    if send(&mut io, &Msg::Ready { rdp_user, rdp_password, cert_sha256: cert }).await.is_err() { state.end(&id, "closed"); return; }
    state.update(&id, |s| s.state = "active");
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
    audit(&format!("{} session ended: {reason}", peer.name));
    state.end(&id, reason);
}

fn leak(s: &'static str) -> &'static str { s }
