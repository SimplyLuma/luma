// SPDX-License-Identifier: Apache-2.0
//! The viewing side: dial the device, prove the person, then run the RDP client against a private unix socket
//! that leads into the tunnel. The RDP client never touches the network.
use crate::proto::{recv, send, Msg};
use std::io::Write;
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;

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

pub async fn run(device: &str, opts: Options) -> Result<(), String> {
    let (key, _) = crate::keys::load_or_create().await;
    let bus = zbus::Connection::session().await.ok();
    let dir = crate::peers::Directory::default();
    dir.refresh(bus.as_ref()).await;
    let peer = dir.find(device).ok_or_else(|| format!("{device} does not offer Hop (luma-hop peers lists who does)"))?;
    let t0 = Instant::now();
    let link = crate::transport::Dialer::dial(&crate::transport::Lan, &peer).await.map_err(|e| format!("cannot reach {}: {e}", peer.name))?;
    let (rtt_fd, route) = (link.fd, link.route);
    let con = tokio_rustls::TlsConnector::from(crate::tls::client(&key, peer.key));
    let name = rustls::pki_types::ServerName::try_from("hop.invalid").unwrap();
    let tls = tokio::time::timeout(Duration::from_secs(10), con.connect(name, link.stream)).await
        .map_err(|_| "the handshake timed out".to_string())?.map_err(|e| format!("{} is not the device it claims to be, or refused this one: {e}", peer.name))?;
    let shake = t0.elapsed();
    let mut io = tokio::io::BufReader::new(tls);
    let me = crate::host::user_name();
    send(&mut io, &Msg::Hello { v: 1, name: me }).await.map_err(|e| e.to_string())?;
    let creds = loop {
        match recv(&mut io).await.map_err(|e| format!("{} closed the connection: {e}", peer.name))? {
            Msg::Auth { method, .. } if method == "approval" => eprintln!("Waiting for someone at {} to allow it...", peer.name),
            Msg::Approved => eprintln!("Allowed on {}.", peer.name),
            Msg::Auth { user, .. } => {
                let pw = read_password(&format!("Password for {user} on {}: ", peer.name), opts.password_stdin).map_err(|e| e.to_string())?;
                send(&mut io, &Msg::Password { password: pw }).await.map_err(|e| e.to_string())?;
            }
            Msg::Retry { left } => {
                let pw = read_password(&format!("Wrong password, {left} tries left: "), opts.password_stdin).map_err(|e| e.to_string())?;
                send(&mut io, &Msg::Password { password: pw }).await.map_err(|e| e.to_string())?;
            }
            Msg::Ready { rdp_user, rdp_password, cert_sha256 } => break (rdp_user, rdp_password, cert_sha256),
            Msg::End { reason } => return Err(format!("{}: {reason}", peer.name)),
            _ => return Err("unexpected message".into()),
        }
    };
    let rtt = rtt_fd.and_then(crate::transport::tcp_rtt);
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
    let pending = io.buffer().to_vec();
    let mut tls = io.into_inner();
    if !pending.is_empty() { local.write_all(&pending).await.map_err(|e| e.to_string())?; }
    let pump = tokio::io::copy_bidirectional(&mut local, &mut tls);
    tokio::pin!(pump);
    let mut tick = tokio::time::interval(Duration::from_secs(5));
    loop {
        tokio::select! {
            r = &mut pump => { let _ = r; break; }
            _ = tick.tick() => if let Some(r) = rtt_fd.and_then(crate::transport::tcp_rtt) { eprintln!("route {} rtt {r:.1} ms", route.as_str()); },
        }
    }
    if let Some(mut c) = child { let _ = c.wait().await; }
    Ok(())
}

