// SPDX-License-Identifier: Apache-2.0
//! The viewing side: dial the device, prove the person, then run the RDP client against a private unix socket
//! that leads into the tunnel. The RDP client never touches the network.
use crate::proto::{recv, send, Msg};
use std::io::Write;
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;
use crate::host::{AuthInfo, Session, State, Stop};
use std::sync::Arc;

pub struct Options { pub password_stdin: bool, pub client: Option<String>, pub extra: Vec<String>, pub no_client: bool }

const CLIENTS: [&str; 6] = ["sdl-freerdp3", "sdl-freerdp", "wlfreerdp3", "wlfreerdp", "xfreerdp3", "xfreerdp"];
/// The Hop viewer app: libexec first, then PATH. It takes FreeRDP-style arguments and reads status lines on stdin.
pub const HOP_VIEWER: &str = "luma-hop-viewer";
const LIBEXEC: [&str; 2] = ["/usr/libexec", "/usr/local/libexec"];

fn find_client() -> Option<String> {
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/bin".into());
    find_client_in(&LIBEXEC, &path)
}

fn find_client_in(libexec: &[&str], path: &str) -> Option<String> {
    let in_path = |c: &str| path.split(':').filter(|d| !d.is_empty()).map(|d| std::path::Path::new(d).join(c)).find(|p| p.is_file());
    libexec.iter().map(|d| std::path::Path::new(d).join(HOP_VIEWER)).find(|p| p.is_file())
        .or_else(|| in_path(HOP_VIEWER))
        .or_else(|| CLIENTS.iter().find_map(|c| in_path(c)))
        .map(|p| p.to_string_lossy().into_owned())
}

/// The Hop viewer binary on its own (libexec, then PATH), for the window-first `view`.
pub fn find_hop_viewer() -> Option<String> {
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/bin".into());
    find_client_in(&LIBEXEC, &path).filter(|c| is_hop_viewer(c))
}

/// The client is the Hop viewer (it keeps stdin open for status lines) rather than a FreeRDP binary.
pub fn is_hop_viewer(client: &str) -> bool {
    std::path::Path::new(client).file_name().is_some_and(|n| n == HOP_VIEWER)
}

/// Status line for the Hop viewer's stdin, one per tick.
/// The RDP client's command line: FreeRDP's arguments for any client; the Hop viewer also gets the session it
/// belongs to (the window that ran Connect) and the device's name and class, so it never parses the title.
fn client_command(client: &str, sock: &std::path::Path, user: &str, cert: &str, name: &str, class: &str,
                  session: Option<&str>, extra: &[String]) -> tokio::process::Command {
    let hop = is_hop_viewer(client);
    let mut cmd = tokio::process::Command::new(client);
    cmd.arg(format!("/v:{}", sock.display())).arg(format!("/u:{user}")).arg("/d:").arg("/from-stdin:force")
        .arg(format!("/cert:fingerprint:sha256:{cert}")).arg(format!("/title:Hop into {name}"))
        .args(["/network:lan", "/gfx:AVC444", "+clipboard", "/dynamic-resolution", "-wallpaper", "/audio-mode:0"])
        .args(extra).stdin(Stdio::piped()).kill_on_drop(!hop);
    if hop {
        if let Some(id) = session { cmd.env("LUMA_HOP_SESSION", id); }
        cmd.env("LUMA_HOP_DEVICE_NAME", name).env("LUMA_HOP_DEVICE_CLASS", class);
    }
    cmd
}

fn status_line(route: &str, rtt_ms: Option<f64>) -> String { format!("route={route} rtt_ms={:.1}\n", rtt_ms.unwrap_or(0.0)) }
fn end_line(reason: &str) -> String { format!("end reason={reason}\n") }

/// One password line per attempt. A closed input or an empty line ends the session: sending an empty password
/// would only spend one of the host's attempts.
fn password_line(r: &mut impl std::io::BufRead) -> Result<String, String> {
    let mut line = String::new();
    r.read_line(&mut line).map_err(|e| e.to_string())?;
    let pw = line.trim_end_matches(['\r', '\n']);
    if pw.is_empty() { return Err("no password given".into()); }
    Ok(pw.to_string())
}

fn read_password(prompt: &str, from_stdin: bool) -> Result<String, String> {
    let stdin = std::io::stdin();
    let mut input = stdin.lock();
    if from_stdin { return password_line(&mut input); }
    eprint!("{prompt}");
    std::io::stderr().flush().map_err(|e| e.to_string())?;
    // SAFETY: termios on fd 0, restored afterwards.
    let mut t: libc::termios = unsafe { std::mem::zeroed() };
    let tty = unsafe { libc::tcgetattr(0, &mut t) } == 0;
    if tty { let mut q = t; q.c_lflag &= !libc::ECHO; unsafe { libc::tcsetattr(0, libc::TCSANOW, &q) }; }
    let r = password_line(&mut input);
    if tty { unsafe { libc::tcsetattr(0, libc::TCSANOW, &t) }; eprintln!(); }
    r
}

/// After a password prompt that was cut off.
fn echo_on() {
    // SAFETY: termios on fd 0.
    let mut t: libc::termios = unsafe { std::mem::zeroed() };
    if unsafe { libc::tcgetattr(0, &mut t) } == 0 { t.c_lflag |= libc::ECHO; unsafe { libc::tcsetattr(0, libc::TCSANOW, &t) }; }
}

/// A session the daemon runs for Hop1.Connect: progress goes to `state`, passwords come from Hop1.Authenticate.
struct Ctl { state: Arc<State>, id: String, passwords: tokio::sync::mpsc::Receiver<String>, stop: Stop }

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
    if !state.dir.allows(&peer) { stop.ask(); }   // removed, or signed out, since the caller looked it up
    let ctl = Ctl { state: state.clone(), id: id.clone(), passwords: rx, stop: stop.clone() };
    let opts = Options { password_stdin: false, client: None, extra: vec![], no_client: false };
    tokio::spawn(async move {
        let (state, id) = (ctl.state.clone(), ctl.id.clone());
        let reason = match session(peer.clone(), opts, Some(ctl), stop).await { Ok(()) => "closed", Err(e) => failed(&peer, &e) };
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
    if e.starts_with("cannot reach ") && e.contains(" directly from this network") { return "no-direct-route"; }
    if e.starts_with("cannot reach ") { return "unreachable"; }
    let tail = e.rsplit(": ").next().unwrap_or(e);
    ["stopped", "closed", "auth-failed", "denied", "locked-out", "paused", "off", "busy"].into_iter().find(|r| *r == tail).unwrap_or("error")
}

/// `luma-hop view` on a terminal: a run of its own beside the daemon, for as long as this device is signed in as it is
/// now and the other one is in the account.
pub async fn run(device: &str, opts: Options) -> Result<(), String> {
    let bus = zbus::Connection::session().await.ok();
    let state = Arc::new(State::default());
    let dir = state.dir.clone();
    let follow = match &bus {
        Some(bus) => Some(crate::Follow::start(bus, &state, Arc::default()).await),
        None => { dir.by_hand("no session bus"); None }
    };
    let peer = dir.find(device).ok_or_else(|| format!("{device} does not offer Hop (luma-hop peers lists who does)"))?;
    let stop = state.add(Session { id: crate::host::session_id(), direction: "outgoing", device: peer.device.clone(), name: peer.name.clone(),
                                   state: "authenticating", route: crate::transport::Route::Local, rtt_ms: 0.0,
                                   started: crate::host::now_us(), auth: AuthInfo::default() });
    if let Some(follow) = follow {
        let state = state.clone();
        tokio::spawn(async move { follow.until_it_ends().await; state.end_all(); });
    }
    tokio::spawn({
        let stop = stop.clone();
        async move {
            stop.wait().await;
            // The session closes its client and returns; one waiting at the password prompt can't.
            tokio::time::sleep(Duration::from_secs(2)).await;
            echo_on();
            eprintln!("luma-hop: stopped");
            std::process::exit(1);
        }
    });
    if let Some(bus) = &bus {
        let key = crate::keys::load_or_create().await.0;
        if let Err(e) = crate::p2p::start(bus, &key, dir.admit(Arc::default())).await { eprintln!("luma-hop: LAN only: {e}"); }
    }
    // The terminal path runs outside the daemon's sessions: Wi-Fi low latency for the whole run (wifihold.rs).
    let wifi = crate::wifihold::WifiHold::default();
    wifi.spawn(crate::wifihold::SystemBus::default());
    wifi.set(Some(&peer.name));
    session(peer.clone(), opts, None, stop).await.inspect_err(|e| { failed(&peer, e); })
}

async fn password(ctl: &mut Option<Ctl>, prompt: &str, ask: &mut impl FnMut(&str) -> Result<String, String>) -> Result<String, String> {
    match ctl {
        Some(c) => tokio::select! {
            biased;
            _ = c.stop.wait() => Err("stopped".into()),
            p = c.passwords.recv() => p.ok_or_else(|| "stopped".to_string()),
        },
        None => ask(prompt),
    }
}

/// How a password exchange ended short of Ready: the link dropped (dial again), or the session is over.
enum AuthEnd { Lost(String), Over(String) }

impl AuthEnd {
    fn text(self) -> String { match self { AuthEnd::Lost(e) | AuthEnd::Over(e) => e } }
}

/// Hello sent; answer Auth and Retry until the host is Ready. Each attempt asks once and sends that answer once;
/// when there is no answer the session ends without sending anything. `resend`: the password last sent, which a
/// redialled link's first ask gets without asking the person twice; never kept past Ready.
async fn authenticate<S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin>(
    io: &mut tokio::io::BufReader<S>, peer: &str, ctl: &mut Option<Ctl>, ask: &mut impl FnMut(&str) -> Result<String, String>,
    resend: &mut Option<String>,
) -> Result<(String, String, String), AuthEnd> {
    loop {
        let stop = ctl.as_ref().map(|c| c.stop.clone());
        let m = match &stop {
            Some(n) => tokio::select! { biased; _ = n.wait() => return Err(AuthEnd::Over("stopped".into())), m = recv(io) => m },
            None => recv(io).await,
        };
        let pw = match m.map_err(|e| AuthEnd::Lost(e.to_string()))? {
            Msg::Auth { method, .. } if method == "approval" => {
                match &ctl {
                    Some(c) => c.set(|s| { s.state = "awaiting-approval"; s.auth.error.clear(); }),
                    None => eprintln!("Waiting for someone at {peer} to allow it..."),
                }
                continue;
            }
            Msg::Approved => { if ctl.is_none() { eprintln!("Allowed on {peer}.") } continue; }
            Msg::Auth { user, target, .. } => {
                if let Some(c) = &ctl { c.set(|s| { s.state = "authenticating"; s.auth.target = target.clone(); }); }
                match resend.take() {
                    Some(pw) => pw,
                    None => password(ctl, &format!("Password for {user} on {peer}: "), ask).await.map_err(AuthEnd::Over)?,
                }
            }
            Msg::Retry { left } => {
                if let Some(c) = &ctl { c.set(|s| { s.auth.error = "wrong-password".into(); s.auth.attempts_left = left as i32; }); }
                password(ctl, &format!("Wrong password, {left} tries left: "), ask).await.map_err(AuthEnd::Over)?
            }
            Msg::Ready { rdp_user, rdp_password, cert_sha256 } => { resend.take(); return Ok((rdp_user, rdp_password, cert_sha256)); }
            Msg::End { reason } => return Err(AuthEnd::Over(format!("{peer}: {reason}"))),
            _ => return Err(AuthEnd::Over("unexpected message".into())),
        };
        *resend = Some(pw.clone());
        send(io, &Msg::Password { password: pw }).await.map_err(|e| AuthEnd::Lost(e.to_string()))?;
    }
}

type Tunnel = tokio::io::BufReader<tokio_rustls::client::TlsStream<Box<dyn crate::transport::Stream>>>;

/// Where a tunnel's round trip comes from: the kernel's TCP estimate, or the QUIC path under a link.
#[derive(Clone)]
enum Rtt { Tcp(std::os::fd::RawFd), Quic(luma_hop_net::Conn) }
impl Rtt {
    fn get(&self) -> Option<f64> {
        match self { Rtt::Tcp(fd) => crate::transport::tcp_rtt(*fd), Rtt::Quic(c) => crate::p2p::rtt_of(c) }
    }
}

/// Hop's TLS over `stream`, against the device's pinned key.
async fn handshake(key: &Arc<crate::keys::DeviceKey>, pinned: [u8; 32], stream: Box<dyn crate::transport::Stream>) -> Result<Tunnel, String> {
    let con = tokio_rustls::TlsConnector::from(crate::tls::client(key, pinned));
    let name = rustls::pki_types::ServerName::try_from("hop.invalid").unwrap();
    let tls = tokio::time::timeout(Duration::from_secs(10), con.connect(name, stream)).await
        .map_err(|_| "the handshake timed out".to_string())?
        .map_err(|e| format!("not the device it claims to be, or it refused this one: {e}"))?;
    Ok(tokio::io::BufReader::new(tls))
}

/// How a dial ended without a link: "cannot reach <name> (…)" (reason unreachable) or, when the device answered
/// across networks but no direct path works, "cannot reach <name> directly from this network (…)" (no-direct-route).
fn unreachable_text(name: &str, lan: &[(std::net::SocketAddr, String)], p2p: Option<&crate::p2p::DialError>) -> String {
    let mut tried = crate::transport::tried(lan);
    if let Some(e) = p2p { tried = format!("{tried}; across networks: {e}"); }
    match p2p {
        Some(crate::p2p::DialError::NoDirectRoute) => format!("cannot reach {name} directly from this network ({tried})"),
        _ => format!("cannot reach {name} ({tried})"),
    }
}

/// Every address the device offers, raced over TCP, and from STAGGER on a link across networks (luma-hop-net:
/// LAN, IPv6, hole-punched IPv4, with offers through the account's Hop room). Each attempt must finish the TLS
/// handshake against the device's pinned key to win. `last`: the address of a link that just dropped, tried after
/// the others.
async fn dial(peer: &crate::peers::Peer, key: &Arc<crate::keys::DeviceKey>, last: Option<std::net::SocketAddr>)
    -> Result<(Tunnel, std::net::SocketAddr, Option<Rtt>, crate::transport::Route), String> {
    let mut addrs = peer.addrs.clone();
    if let Some(l) = last { addrs.sort_by_key(|a| *a == l); }
    let pinned = peer.key;
    let lan = {
        let key = key.clone();
        crate::transport::race(&addrs, crate::transport::STAGGER, move |a| {
            let key = key.clone();
            async move {
                let link = crate::transport::dial(a).await?;
                let fd = link.fd;
                let io = handshake(&key, pinned, link.stream).await?;
                Ok((io, fd.map(Rtt::Tcp), link.route))
            }
        })
    };
    let (net, no_lan) = (crate::p2p::get(), addrs.is_empty());
    let across = {
        let (key, net) = (key.clone(), net.clone());
        async move {
            let Some(net) = net else { return Err(crate::p2p::DialError::Other("Connect Sync's live channel isn't available".into())) };
            if !no_lan { tokio::time::sleep(crate::transport::STAGGER).await; }
            let (l, remote) = crate::p2p::dial(&net, pinned).await?;
            let (stream, conn) = l.into_parts();
            crate::p2p::adopt(&net, &conn);
            let route = crate::p2p::route_of(&conn);
            let io = handshake(&key, pinned, Box::new(stream)).await.map_err(crate::p2p::DialError::Other)?;
            Ok((remote, (io, Some(Rtt::Quic(conn)), route)))
        }
    };
    tokio::pin!(lan, across);
    let (mut lan_err, mut p2p_err) = (None, None);
    let won = loop {
        tokio::select! {
            r = &mut lan, if lan_err.is_none() => match r { Ok(w) => break w, Err(f) => lan_err = Some(f) },
            r = &mut across, if p2p_err.is_none() => match r { Ok(w) => break w, Err(e) => p2p_err = Some(e) },
        }
        if lan_err.is_some() && p2p_err.is_some() {
            return Err(unreachable_text(&peer.name, lan_err.as_deref().unwrap_or(&[]), p2p_err.as_ref()));
        }
    };
    let (a, (io, rtt, route)) = won;
    eprintln!("luma-hop: Hop into {}: reached via {a} ({})", peer.name, route.as_str());
    Ok((io, a, rtt, route))
}

/// Times a device that refused this one's key is asked again, a second apart (peers::UNKNOWN_RELOAD_GAP and a bit).
const UNKNOWN_TRIES: u32 = 35;
fn is_unknown(e: &str) -> bool { e.contains("AccessDenied") }

/// Times a dropped link is dialled again, over any route, before the password exchange gives up.
const REDIALS: u32 = 2;

async fn session(peer: crate::peers::Peer, opts: Options, mut ctl: Option<Ctl>, stop: Stop) -> Result<(), String> {
    let key = crate::keys::load_or_create().await.0;
    let _known = crate::Known::new(&key).await;
    let mut unknown = 0;
    let t0 = Instant::now();
    let me = crate::host::user_name();
    // A link that drops mid-exchange is dialled again and the device asks again (authenticate's `resend`).
    let mut resend: Option<String> = None;
    let (mut via, mut redials) = (None, 0);
    let (io, rtt_fd, route, shake, creds) = 'dial: loop {
        let (mut io, addr, rtt_fd, route) = tokio::select! { biased; _ = stop.wait() => return Err("stopped".into()), d = dial(&peer, &key, via) => d? };
        if let Some(old) = via { eprintln!("luma-hop: Hop into {}: link via {old} dropped; continuing via {addr}", peer.name); }
        via = Some(addr);
        let shake = t0.elapsed();
        if let Some(c) = &ctl { c.set(|s| s.route = route); }
        macro_rules! lost {
            ($e:expr) => {{
                let e = $e;
                // It doesn't know this device's key yet: it reads the account's list again when that happens.
                if is_unknown(&e.to_string()) && unknown < UNKNOWN_TRIES {
                    unknown += 1;
                    tokio::select! { biased; _ = stop.wait() => return Err("stopped".into()), _ = tokio::time::sleep(Duration::from_secs(1)) => {} }
                    continue 'dial;
                }
                if redials < REDIALS { redials += 1; eprintln!("luma-hop: Hop into {}: link via {addr} lost ({e}); dialling again", peer.name); continue 'dial; }
                return Err(format!("{} stopped answering via {addr}: {e}", peer.name));
            }};
        }
        if let Err(e) = send(&mut io, &Msg::Hello { v: 1, name: me.clone() }).await { lost!(e) }
        let mut ask = |p: &str| read_password(p, opts.password_stdin);
        match authenticate(&mut io, &peer.name, &mut ctl, &mut ask, &mut resend).await {
            Ok(creds) => break (io, rtt_fd, route, shake, creds),
            Err(AuthEnd::Lost(e)) => lost!(e),
            Err(AuthEnd::Over(e)) => return Err(e),
        }
    };
    let rtt = rtt_fd.as_ref().and_then(Rtt::get);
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
    if stop.asked() { let _ = std::fs::remove_file(&sock); return Err("stopped".into()); }
    let mut child = None;
    let mut status: Option<tokio::process::ChildStdin> = None;
    if !opts.no_client {
        let client = opts.client.clone().or_else(find_client).ok_or("no Hop viewer or FreeRDP client installed")?;
        let hop = is_hop_viewer(&client);
        let mut cmd = client_command(&client, &sock, &creds.0, &creds.2, &peer.name, &peer.class,
                                     ctl.as_ref().map(|c| c.id.as_str()), &opts.extra);
        if hop { cmd.env("LUMA_HOP_DEVICE", &peer.device); }
        let mut c = cmd.spawn().map_err(|e| format!("{client}: {e}"))?;
        let mut stdin = c.stdin.take().unwrap();
        stdin.write_all(format!("{}\n", creds.1).as_bytes()).await.map_err(|e| e.to_string())?;
        if hop {
            let _ = stdin.write_all(status_line(route.as_str(), rtt).as_bytes()).await;
            status = Some(stdin);
        } else {
            drop(stdin);
        }
        child = Some(c);
    } else {
        // Measurement and tests: print where to connect and with what (stdout only).
        println!("{}\n{}\n{}\n{}", sock.display(), creds.0, creds.1, creds.2);
    }
    let client = tokio::select! {
        biased;
        _ = stop.wait() => None,
        c = tokio::time::timeout(Duration::from_secs(30), listener.accept()) => Some(c),
    };
    let _ = std::fs::remove_file(&sock);
    let Some(client) = client else {
        if let Some(c) = child.as_mut() { let _ = c.kill().await; }
        return Err("stopped".into());
    };
    let (mut local, _) = client.map_err(|_| "the RDP client did not connect".to_string())?.map_err(|e| e.to_string())?;
    if let Some(c) = &ctl { c.set(|s| s.state = "active"); }
    let pending = io.buffer().to_vec();
    let mut tls = io.into_inner();
    if !pending.is_empty() { local.write_all(&pending).await.map_err(|e| e.to_string())?; }
    let pump = tokio::io::copy_bidirectional(&mut local, &mut tls);
    tokio::pin!(pump);
    let mut tick = tokio::time::interval(Duration::from_secs(if ctl.is_some() || status.is_some() { 1 } else { 5 }));
    let (mut stopped, mut lost) = (false, None);
    loop {
        tokio::select! {
            biased;
            _ = stop.wait() => { stopped = true; break; }
            r = &mut pump => { if let Err(e) = r { lost = Some(e); } break; }
            _ = tick.tick() => {
                let r = rtt_fd.as_ref().and_then(Rtt::get);
                if let Some(w) = status.as_mut() {
                    if w.write_all(status_line(route.as_str(), r).as_bytes()).await.is_err() { status = None; }
                }
                if let Some(r) = r {
                    match &ctl { Some(c) => c.set(|s| s.rtt_ms = r), None => if status.is_none() { eprintln!("route {} rtt {r:.1} ms", route.as_str()) } }
                }
            }
        }
    }
    // The Hop viewer shows why it ended and closes on its own; a FreeRDP client is stopped with the session.
    if let Some(mut w) = status.take() {
        let _ = w.write_all(end_line(if stopped { "stopped" } else { "closed" }).as_bytes()).await;
        drop(w);
        if let Some(c) = child.take() { tokio::spawn(async move { let mut c = c; let _ = c.wait().await; }); }
    }
    if stopped { if let Some(c) = child.as_mut() { let _ = c.kill().await; } return Err("stopped".into()); }
    if let Some(mut c) = child { let _ = c.wait().await; }
    match lost { Some(e) => Err(format!("{} stopped answering via {}: {e}", peer.name, via.map(|a| a.to_string()).unwrap_or_default())), None => Ok(()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn touch(dir: &std::path::Path, name: &str) {
        std::fs::create_dir_all(dir).unwrap();
        std::fs::write(dir.join(name), b"").unwrap();
    }

    #[test]
    fn prefers_the_hop_viewer() {
        let t = std::env::temp_dir().join(format!("hop-client-{}", std::process::id()));
        let (lx, bin) = (t.join("libexec"), t.join("bin"));
        touch(&bin, "sdl-freerdp3");
        let path = bin.to_string_lossy().into_owned();
        let lx_s = lx.to_string_lossy().into_owned();
        assert_eq!(find_client_in(&[&lx_s], &path).unwrap(), bin.join("sdl-freerdp3").to_string_lossy());
        touch(&bin, HOP_VIEWER);
        assert_eq!(find_client_in(&[&lx_s], &path).unwrap(), bin.join(HOP_VIEWER).to_string_lossy());
        touch(&lx, HOP_VIEWER);
        assert_eq!(find_client_in(&[&lx_s], &path).unwrap(), lx.join(HOP_VIEWER).to_string_lossy());
        assert_eq!(find_client_in(&[], ""), None);
        std::fs::remove_dir_all(&t).unwrap();
    }

    #[test]
    fn hop_viewer_detection() {
        assert!(is_hop_viewer("/usr/libexec/luma-hop-viewer"));
        assert!(is_hop_viewer("luma-hop-viewer"));
        assert!(!is_hop_viewer("/usr/bin/sdl-freerdp3"));
        assert!(!is_hop_viewer("/usr/bin/luma-hop-viewer-old"));
    }

    #[test]
    fn client_arguments() {
        let sock = std::path::Path::new("/run/user/1000/hop/view-7.sock");
        let extra = vec!["/f".to_string()];
        let env = |c: &tokio::process::Command| -> Vec<(String, String)> {
            c.as_std().get_envs().map(|(k, v)| (k.to_string_lossy().into(), v.unwrap().to_string_lossy().into())).collect()
        };
        let cmd = client_command("/usr/libexec/luma-hop-viewer", sock, "hop-3f", "ab", "Surface Pro 11", "tablet", Some("s7"), &extra);
        let args: Vec<_> = cmd.as_std().get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(args, ["/v:/run/user/1000/hop/view-7.sock", "/u:hop-3f", "/d:", "/from-stdin:force", "/cert:fingerprint:sha256:ab",
                          "/title:Hop into Surface Pro 11", "/network:lan", "/gfx:AVC444", "+clipboard", "/dynamic-resolution",
                          "-wallpaper", "/audio-mode:0", "/f"]);
        let mut e = env(&cmd);
        e.sort();
        assert_eq!(e, [("LUMA_HOP_DEVICE_CLASS".into(), "tablet".into()), ("LUMA_HOP_DEVICE_NAME".into(), "Surface Pro 11".into()),
                       ("LUMA_HOP_SESSION".into(), "s7".into())]);
        let cmd = client_command("/usr/libexec/luma-hop-viewer", sock, "u", "ab", "Desk", "laptop", None, &[]);
        assert!(env(&cmd).iter().all(|(k, _)| k != "LUMA_HOP_SESSION"), "no session without Connect");
        let cmd = client_command("/usr/bin/sdl-freerdp3", sock, "u", "ab", "Desk", "laptop", Some("s7"), &[]);
        assert!(env(&cmd).is_empty(), "a FreeRDP client gets FreeRDP arguments only");
    }

    #[test]
    fn status_lines() {
        assert_eq!(status_line("direct", Some(18.04)), "route=direct rtt_ms=18.0\n");
        assert_eq!(status_line("local", None), "route=local rtt_ms=0.0\n");
        assert_eq!(end_line("stopped"), "end reason=stopped\n");
    }

    /// Runs `authenticate` with `input` as --password-stdin against a host that answers every password with
    /// Retry, or for `good` with Ready (after asking the person there when `approval`: own devices come in
    /// without it unless that is on); returns the passwords the host received and how the client ended.
    async fn exchange(input: &'static [u8], good: Option<&str>, approval: bool) -> (Vec<String>, Result<(String, String, String), String>) {
        let (client, host) = tokio::io::duplex(4096);
        let viewer = tokio::spawn(async move {
            let mut io = tokio::io::BufReader::new(client);
            let mut stdin = std::io::Cursor::new(input);
            authenticate(&mut io, "Surface", &mut None, &mut |_: &str| password_line(&mut stdin), &mut None).await.map_err(AuthEnd::text)
        });
        let mut host = tokio::io::BufReader::new(host);
        send(&mut host, &Msg::Auth { method: "password".into(), user: "nick".into(), target: "unlocked".into() }).await.unwrap();
        let (mut got, mut left) = (vec![], 5);
        while let Ok(Msg::Password { password }) = recv(&mut host).await {
            let ok = good == Some(password.as_str());
            got.push(password);
            left -= 1;
            if ok && approval {
                send(&mut host, &Msg::Auth { method: "approval".into(), user: "nick".into(), target: String::new() }).await.unwrap();
                send(&mut host, &Msg::Approved).await.unwrap();
            }
            let reply = if ok { Msg::Ready { rdp_user: "u".into(), rdp_password: "p".into(), cert_sha256: "c".into() } } else { Msg::Retry { left } };
            send(&mut host, &reply).await.unwrap();
        }
        (got, viewer.await.unwrap())
    }

    #[tokio::test]
    async fn one_send_per_attempt_and_a_closed_stdin_ends() {
        let (got, r) = exchange(b"wrong\n", None, false).await;
        assert_eq!(got, ["wrong"], "one wrong password costs one attempt");
        assert_eq!(r.unwrap_err(), "no password given");
        let (got, r) = exchange(b"one\r\ntwo\n", None, false).await;
        assert_eq!(got, ["one", "two"]);
        assert!(r.is_err());
        let (got, r) = exchange(b"", None, false).await;
        assert!(got.is_empty() && r.is_err(), "no input, nothing sent");
        let (got, r) = exchange(b"\nright\n", Some("right"), false).await;
        assert!(got.is_empty() && r.is_err(), "an empty line is never sent");
    }

    #[tokio::test]
    async fn the_entered_password_is_sent_once() {
        let (got, r) = exchange(b"bad\nright\nextra\n", Some("right"), false).await;
        assert_eq!(got, ["bad", "right"]);
        assert_eq!(r.unwrap(), ("u".into(), "p".into(), "c".into()));
        let (got, r) = exchange(b"right", Some("right"), false).await;
        assert_eq!(got, ["right"], "a last line without a newline still counts once");
        assert!(r.is_ok());
        let (got, r) = exchange(b"right\n", Some("right"), true).await;
        assert_eq!(got, ["right"], "approval asks nothing more of the viewer");
        assert!(r.is_ok());
    }

    #[tokio::test]
    async fn a_redialled_link_gets_the_last_password_without_asking() {
        let (client, host) = tokio::io::duplex(4096);
        let viewer = tokio::spawn(async move {
            let mut io = tokio::io::BufReader::new(client);
            let mut resend = Some("right".to_string());
            let r = authenticate(&mut io, "Surface", &mut None, &mut |_: &str| Err("asked".into()), &mut resend).await;
            (r.map_err(AuthEnd::text), resend)
        });
        let mut host = tokio::io::BufReader::new(host);
        send(&mut host, &Msg::Auth { method: "password".into(), user: "nick".into(), target: "unlocked".into() }).await.unwrap();
        match recv(&mut host).await.unwrap() { Msg::Password { password } => assert_eq!(password, "right"), _ => panic!("no password") }
        send(&mut host, &Msg::Ready { rdp_user: "u".into(), rdp_password: "p".into(), cert_sha256: "c".into() }).await.unwrap();
        let (r, resend) = viewer.await.unwrap();
        assert!(r.is_ok());
        assert!(resend.is_none(), "not kept past Ready");
    }

    #[tokio::test]
    async fn a_dropped_link_is_lost_not_over() {
        let (client, host) = tokio::io::duplex(4096);
        drop(host);
        let mut io = tokio::io::BufReader::new(client);
        let r = authenticate(&mut io, "Surface", &mut None, &mut |_: &str| Err("asked".into()), &mut None).await;
        assert!(matches!(r, Err(AuthEnd::Lost(_))));
    }

    #[test]
    fn end_reasons() {
        assert_eq!(reason_of("Surface: busy"), "busy");
        assert_eq!(reason_of("stopped"), "stopped");
        assert_eq!(reason_of("cannot reach Surface: refused"), "unreachable");
    }

    #[test]
    fn a_refused_key_is_asked_again() {
        assert!(is_unknown("received fatal alert: AccessDenied"));
        assert!(!is_unknown("connection reset by peer"));
    }

    #[test]
    fn dial_failures_end_as_unreachable() {
        assert_eq!(reason_of("cannot reach Fairphone (192.168.11.42:47130: no answer in 4 s)"), "unreachable");
        assert_eq!(reason_of("Fairphone: denied"), "denied");
        assert_eq!(reason_of("Fairphone stopped answering via 192.168.11.42:47130: broken pipe"), "error");
    }

    #[test]
    fn no_direct_path_across_networks_has_its_own_reason() {
        use crate::p2p::DialError;
        let lan = [("192.168.1.228:47130".parse().unwrap(), "no answer in 4 s".to_string())];
        let t = unreachable_text("nicks-luma", &lan, Some(&DialError::NoDirectRoute));
        assert_eq!(t, "cannot reach nicks-luma directly from this network (192.168.1.228:47130: no answer in 4 s; across networks: no direct path between the two networks)");
        assert_eq!(reason_of(&t), "no-direct-route");
        let t = unreachable_text("nicks-luma", &lan, Some(&DialError::NoAnswer));
        assert_eq!(reason_of(&t), "unreachable");
        assert_eq!(reason_of(&unreachable_text("nicks-luma", &[], None)), "unreachable");
    }
}
