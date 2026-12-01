// SPDX-License-Identifier: Apache-2.0
//! The viewing side: dial the device, prove the person, then run the RDP client against a private unix socket
//! that leads into the tunnel. The RDP client never touches the network.
use crate::proto::{recv, send, Msg};
use std::io::Write;
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;
use crate::host::{AuthInfo, Session, State};
use std::sync::Arc;
use tokio::sync::Notify;

pub struct Options { pub password_stdin: bool, pub client: Option<String>, pub extra: Vec<String>, pub no_client: bool }

const CLIENTS: [&str; 6] = ["sdl-freerdp3", "sdl-freerdp", "wlfreerdp3", "wlfreerdp", "xfreerdp3", "xfreerdp"];

fn find_client() -> Option<String> {
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/bin".into());
    CLIENTS.iter().find_map(|c| path.split(':').map(|d| std::path::Path::new(d).join(c)).find(|p| p.exists()))
        .map(|p| p.to_string_lossy().into_owned())
}

fn read_password(prompt: &str, from_stdin: bool) -> std::io::Result<String> {
    let mut line = String::new();
    if from_stdin { std::io::stdin().read_line(&mut line)?; return Ok(line.trim_end_matches(['\r', '\n']).to_string()); }
    eprint!("{prompt}");
    std::io::stderr().flush()?;
    // SAFETY: termios on fd 0, restored afterwards.
    let mut t: libc::termios = unsafe { std::mem::zeroed() };
    let tty = unsafe { libc::tcgetattr(0, &mut t) } == 0;
    if tty { let mut q = t; q.c_lflag &= !libc::ECHO; unsafe { libc::tcsetattr(0, libc::TCSANOW, &q) }; }
    let r = std::io::stdin().read_line(&mut line);
    if tty { unsafe { libc::tcsetattr(0, libc::TCSANOW, &t) }; eprintln!(); }
    r?;
    Ok(line.trim_end_matches(['\r', '\n']).to_string())
}

/// A session the daemon runs for Hop1.Connect: progress goes to `state`, passwords come from Hop1.Authenticate.
struct Ctl { state: Arc<State>, id: String, passwords: tokio::sync::mpsc::Receiver<String>, stop: Arc<Notify> }

impl Ctl {
    fn set(&self, f: impl FnOnce(&mut Session)) { self.state.update(&self.id, f) }
}

/// Hop1.Connect: start an outgoing session in the daemon and return its id at once.
pub fn start(state: Arc<State>, peer: crate::peers::Peer) -> String {
    let id = crate::host::session_id();
    let (tx, rx) = tokio::sync::mpsc::channel(1);
    state.passwords.lock().unwrap().insert(id.clone(), tx);
    let stop = state.add(Session { id: id.clone(), direction: "outgoing", device: peer.device.clone(), name: peer.name.clone(),
                                   state: "authenticating", route: crate::transport::Route::Local, rtt_ms: 0.0,
                                   started: crate::host::now_us(), auth: AuthInfo::default() });
    let ctl = Ctl { state: state.clone(), id: id.clone(), passwords: rx, stop };
    let opts = Options { password_stdin: false, client: None, extra: vec![], no_client: false };
    tokio::spawn(async move {
        let (state, id) = (ctl.state.clone(), ctl.id.clone());
        let reason = match session(peer.clone(), opts, Some(ctl)).await { Ok(()) => "closed", Err(e) => failed(&peer, &e) };
        state.end(&id, reason);
    });
    id
}

/// Every failed Hop is logged: which device, the addresses it offers, what went wrong. "stopped" is the person's own.
fn failed(peer: &crate::peers::Peer, e: &str) -> &'static str {
    let reason = reason_of(e);
    if e != "stopped" {
        let offered = peer.addrs.iter().map(|a| a.to_string()).collect::<Vec<_>>().join(", ");
        eprintln!("luma-hop: Hop into {} ({}) failed [{reason}]: {e} (offered: {})", peer.name, peer.device,
                  if offered.is_empty() { "no address" } else { &offered });
    }
    reason
}

/// SessionEnded reasons (api.md); anything else is `error`.
fn reason_of(e: &str) -> &'static str {
    if e.starts_with("cannot reach ") { return "unreachable"; }
    let tail = e.rsplit(": ").next().unwrap_or(e);
    ["stopped", "closed", "auth-failed", "denied", "locked-out", "paused", "off", "busy"].into_iter().find(|r| *r == tail).unwrap_or("error")
}

pub async fn run(device: &str, opts: Options) -> Result<(), String> {
    let bus = zbus::Connection::session().await.ok();
    let dir = crate::peers::Directory::default();
    dir.refresh(bus.as_ref()).await;
    let peer = dir.find(device).ok_or_else(|| format!("{device} does not offer Hop (luma-hop peers lists who does)"))?;
    session(peer.clone(), opts, None).await.inspect_err(|e| { failed(&peer, e); })
}

async fn password(ctl: &mut Option<Ctl>, prompt: &str, stdin: bool) -> Result<String, String> {
    match ctl {
        Some(c) => tokio::select! {
            p = c.passwords.recv() => p.ok_or_else(|| "stopped".to_string()),
            _ = c.stop.notified() => Err("stopped".into()),
        },
        None => read_password(prompt, stdin).map_err(|e| e.to_string()),
    }
}

type Tunnel = tokio::io::BufReader<tokio_rustls::client::TlsStream<Box<dyn crate::transport::Stream>>>;

/// Every address the device offers, raced; each attempt must finish the TLS handshake against the device's pinned
/// key to win. `last`: the address of a link that just dropped, tried after the others.
async fn dial(peer: &crate::peers::Peer, key: &Arc<crate::keys::DeviceKey>, last: Option<std::net::SocketAddr>)
    -> Result<(Tunnel, std::net::SocketAddr, Option<std::os::fd::RawFd>, crate::transport::Route), String> {
    let mut addrs = peer.addrs.clone();
    if let Some(l) = last { addrs.sort_by_key(|a| *a == l); }
    let (key, pinned) = (key.clone(), peer.key);
    let won = crate::transport::race(&addrs, crate::transport::STAGGER, move |a| {
        let con = tokio_rustls::TlsConnector::from(crate::tls::client(&key, pinned));
        async move {
            let link = crate::transport::dial(a).await?;
            let name = rustls::pki_types::ServerName::try_from("hop.invalid").unwrap();
            let tls = tokio::time::timeout(Duration::from_secs(10), con.connect(name, link.stream)).await
                .map_err(|_| "the handshake timed out".to_string())?
                .map_err(|e| format!("not the device it claims to be, or it refused this one: {e}"))?;
            Ok((tokio::io::BufReader::new(tls), link.fd, link.route))
        }
    }).await;
    match won {
        Ok((a, (io, fd, route))) => {
            if addrs.len() > 1 { eprintln!("luma-hop: Hop into {}: reached via {a}", peer.name); }
            Ok((io, a, fd, route))
        }
        Err(failed) => Err(format!("cannot reach {} ({})", peer.name, crate::transport::tried(&failed))),
    }
}

/// Times a dropped link is dialled again, over any route, before the password exchange gives up.
const REDIALS: u32 = 2;

async fn session(peer: crate::peers::Peer, opts: Options, mut ctl: Option<Ctl>) -> Result<(), String> {
    let key = Arc::new(crate::keys::load_or_create().await.0);
    let t0 = Instant::now();
    let me = crate::host::user_name();
    // The password last sent: a link that drops mid-exchange is dialled again and the device asks again; it gets
    // the same answer without asking the person twice. Never kept past "ready".
    let mut resend: Option<String> = None;
    let (mut via, mut redials) = (None, 0);
    let (io, rtt_fd, route, shake, creds) = 'dial: loop {
        let (mut io, addr, rtt_fd, route) = dial(&peer, &key, via).await?;
        if let Some(old) = via { eprintln!("luma-hop: Hop into {}: link via {old} dropped; continuing via {addr}", peer.name); }
        via = Some(addr);
        let shake = t0.elapsed();
        if let Some(c) = &ctl { c.set(|s| s.route = route); }
        macro_rules! lost {
            ($e:expr) => {{
                let e = $e;
                if redials < REDIALS { redials += 1; eprintln!("luma-hop: Hop into {}: link via {addr} lost ({e}); dialling again", peer.name); continue 'dial; }
                return Err(format!("{} stopped answering via {addr}: {e}", peer.name));
            }};
        }
        if let Err(e) = send(&mut io, &Msg::Hello { v: 1, name: me.clone() }).await { lost!(e) }
        let creds = loop {
            let stop = ctl.as_ref().map(|c| c.stop.clone());
            let m = match &stop {
                Some(n) => tokio::select! { m = recv(&mut io) => m, _ = n.notified() => return Err("stopped".into()) },
                None => recv(&mut io).await,
            };
            let m = match m { Ok(m) => m, Err(e) => lost!(e) };
            match m {
                Msg::Auth { method, .. } if method == "approval" => match &ctl {
                    Some(c) => c.set(|s| { s.state = "awaiting-approval"; s.auth.error.clear(); }),
                    None => eprintln!("Waiting for someone at {} to allow it...", peer.name),
                },
                Msg::Approved => if ctl.is_none() { eprintln!("Allowed on {}.", peer.name) },
                Msg::Auth { user, target, .. } => {
                    if let Some(c) = &ctl { c.set(|s| { s.state = "authenticating"; s.auth.target = target.clone(); }); }
                    let pw = match resend.take() {
                        Some(pw) => pw,
                        None => password(&mut ctl, &format!("Password for {user} on {}: ", peer.name), opts.password_stdin).await?,
                    };
                    resend = Some(pw.clone());
                    if let Err(e) = send(&mut io, &Msg::Password { password: pw }).await { lost!(e) }
                }
                Msg::Retry { left } => {
                    if let Some(c) = &ctl { c.set(|s| { s.auth.error = "wrong-password".into(); s.auth.attempts_left = left as i32; }); }
                    let pw = password(&mut ctl, &format!("Wrong password, {left} tries left: "), opts.password_stdin).await?;
                    resend = Some(pw.clone());
                    if let Err(e) = send(&mut io, &Msg::Password { password: pw }).await { lost!(e) }
                }
                Msg::Ready { rdp_user, rdp_password, cert_sha256 } => break (rdp_user, rdp_password, cert_sha256),
                Msg::End { reason } => return Err(format!("{}: {reason}", peer.name)),
                _ => return Err("unexpected message".into()),
            }
        };
        drop(resend.take());
        break (io, rtt_fd, route, shake, creds);
    };
    let rtt = rtt_fd.and_then(crate::transport::tcp_rtt);
    if let Some(c) = &ctl { c.state.passwords.lock().unwrap().remove(&c.id); c.set(|s| { s.auth.error.clear(); s.rtt_ms = rtt.unwrap_or(0.0); }); }
    eprintln!("Hop into {}: route {}, handshake {} ms, rtt {}", peer.name, route.as_str(), shake.as_millis(),
              rtt.map(|r| format!("{r:.1} ms")).unwrap_or_else(|| "?".into()));

    // A socket only this user can reach, removed as soon as the RDP client is in.
    let rt = crate::grd::runtime_dir();
    std::fs::create_dir_all(&rt).map_err(|e| e.to_string())?;
    std::fs::set_permissions(&rt, std::os::unix::fs::PermissionsExt::from_mode(0o700)).map_err(|e| e.to_string())?;
    let sock = rt.join(format!("view-{}.sock", std::process::id()));
    let _ = std::fs::remove_file(&sock);
    let listener = tokio::net::UnixListener::bind(&sock).map_err(|e| e.to_string())?;
    let mut child = None;
    if !opts.no_client {
        let client = opts.client.clone().or_else(find_client).ok_or("no FreeRDP client installed")?;
        let mut cmd = tokio::process::Command::new(&client);
        cmd.arg(format!("/v:{}", sock.display())).arg(format!("/u:{}", creds.0)).arg("/d:").arg("/from-stdin:force")
            .arg(format!("/cert:fingerprint:sha256:{}", creds.2)).arg(format!("/title:Hop into {}", peer.name))
            .args(["/network:lan", "/gfx:AVC444", "+clipboard", "/dynamic-resolution", "-wallpaper", "/audio-mode:0"])
            .args(&opts.extra).stdin(Stdio::piped()).kill_on_drop(true);
        let mut c = cmd.spawn().map_err(|e| format!("{client}: {e}"))?;
        let mut stdin = c.stdin.take().unwrap();
        stdin.write_all(format!("{}\n", creds.1).as_bytes()).await.map_err(|e| e.to_string())?;
        drop(stdin);
        child = Some(c);
    } else {
        // Measurement and tests: print where to connect and with what (stdout only).
        println!("{}\n{}\n{}\n{}", sock.display(), creds.0, creds.1, creds.2);
    }
    let (mut local, _) = tokio::time::timeout(Duration::from_secs(30), listener.accept()).await
        .map_err(|_| "the RDP client did not connect".to_string())?.map_err(|e| e.to_string())?;
    let _ = std::fs::remove_file(&sock);
    if let Some(c) = &ctl { c.set(|s| s.state = "active"); }
    let pending = io.buffer().to_vec();
    let mut tls = io.into_inner();
    if !pending.is_empty() { local.write_all(&pending).await.map_err(|e| e.to_string())?; }
    let pump = tokio::io::copy_bidirectional(&mut local, &mut tls);
    tokio::pin!(pump);
    let mut tick = tokio::time::interval(Duration::from_secs(if ctl.is_some() { 1 } else { 5 }));
    let stop = ctl.as_ref().map(|c| c.stop.clone()).unwrap_or_default();
    let (mut stopped, mut lost) = (false, None);
    loop {
        tokio::select! {
            r = &mut pump => { if let Err(e) = r { lost = Some(e); } break; }
            _ = stop.notified() => { stopped = true; break; }
            _ = tick.tick() => if let Some(r) = rtt_fd.and_then(crate::transport::tcp_rtt) {
                match &ctl { Some(c) => c.set(|s| s.rtt_ms = r), None => eprintln!("route {} rtt {r:.1} ms", route.as_str()) }
            },
        }
    }
    if stopped { if let Some(c) = child.as_mut() { let _ = c.kill().await; } return Err("stopped".into()); }
    if let Some(mut c) = child { let _ = c.wait().await; }
    match lost { Some(e) => Err(format!("{} stopped answering via {}: {e}", peer.name, via.map(|a| a.to_string()).unwrap_or_default())), None => Ok(()) }
}


#[cfg(test)]
mod tests {
    #[test]
    fn dial_failures_end_as_unreachable() {
        assert_eq!(super::reason_of("cannot reach Fairphone (192.168.11.42:47130: no answer in 4 s)"), "unreachable");
        assert_eq!(super::reason_of("Fairphone: denied"), "denied");
        assert_eq!(super::reason_of("Fairphone stopped answering via 192.168.11.42:47130: broken pipe"), "error");
    }
}
