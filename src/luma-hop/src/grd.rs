// SPDX-License-Identifier: Apache-2.0
//! gnome-remote-desktop as Hop's RDP host. While Hop listens, the session's grd serves RDP on a unix socket in
//! `$XDG_RUNTIME_DIR/luma-hop/` only (patches/gnome-remote-desktop 0001, `GRD_RDP_LISTEN`), set by a runtime
//! drop-in that disappears with the session. RDP credentials live in the login keyring (grdctl → libsecret), are
//! random, and are replaced at the start and end of every Hop session, so none outlives it.
use ring::rand::SecureRandom;
use std::path::PathBuf;
use std::process::Stdio;
use tokio::io::AsyncWriteExt;
use tokio::process::Command;

pub const UNIT: &str = "gnome-remote-desktop.service";

pub fn runtime_dir() -> PathBuf {
    std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/tmp")).join("luma-hop")
}
pub fn socket() -> PathBuf { runtime_dir().join("rdp.sock") }
fn data_dir() -> PathBuf {
    std::env::var_os("XDG_DATA_HOME").map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".local/share")).join("luma-hop")
}
fn dropin() -> PathBuf {
    std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).unwrap_or_default()
        .join("systemd/user").join(format!("{UNIT}.d")).join("50-luma-hop.conf")
}

async fn run(cmd: &str, args: &[&str]) -> std::io::Result<String> {
    let out = Command::new(cmd).args(args).stdin(Stdio::null()).output().await?;
    if !out.status.success() {
        return Err(std::io::Error::other(format!("{cmd} {}: {}", args.join(" "), String::from_utf8_lossy(&out.stderr).trim())));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

pub fn random_secret(bytes: usize) -> String {
    let mut b = vec![0u8; bytes];
    ring::rand::SystemRandom::new().fill(&mut b).expect("random bytes");
    crate::peers::hex(&b)
}

/// The RDP TLS certificate grd presents inside the tunnel, made once; its SHA-256 is pinned by the viewer.
async fn certificate() -> std::io::Result<(PathBuf, PathBuf, String)> {
    let dir = data_dir();
    std::fs::create_dir_all(&dir)?;
    let (crt, key) = (dir.join("rdp-tls.crt"), dir.join("rdp-tls.key"));
    if !crt.exists() || !key.exists() {
        let old = unsafe { libc::umask(0o077) };
        let r = run("openssl", &["req", "-x509", "-newkey", "rsa:3072", "-nodes", "-sha256", "-days", "3650",
                                 "-subj", "/CN=luma-hop", "-keyout", key.to_str().unwrap(), "-out", crt.to_str().unwrap()]).await;
        unsafe { libc::umask(old) };
        r?;
    }
    let fp = run("openssl", &["x509", "-noout", "-fingerprint", "-sha256", "-in", crt.to_str().unwrap()]).await?;
    let hex: String = fp.split('=').nth(1).unwrap_or("").trim().chars().filter(|c| *c != ':').collect::<String>().to_lowercase();
    if hex.len() != 64 { return Err(std::io::Error::other("no certificate fingerprint")); }
    Ok((crt, key, hex))
}

/// The user name is an argument and only the password is read from stdin: grdctl reads each prompt through a new
/// buffered stream, so a second line on the same pipe is lost and grdctl crashes on the missing password.
pub async fn set_credentials(user: &str, password: &str) -> std::io::Result<()> {
    let mut child = Command::new("grdctl").args(["rdp", "set-credentials", user])
        .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped()).spawn()?;
    child.stdin.take().unwrap().write_all(format!("{password}\n").as_bytes()).await?;
    let out = child.wait_with_output().await?;
    if !out.status.success() { return Err(std::io::Error::other(format!("grdctl set-credentials: {}", String::from_utf8_lossy(&out.stderr).trim()))); }
    Ok(())
}

/// Fresh credentials for one session: (user, password).
pub async fn rotate() -> std::io::Result<(String, String)> {
    let user = format!("hop-{}", &random_secret(4));
    let password = random_secret(24);
    set_credentials(&user, &password).await?;
    Ok((user, password))
}

/// Bring grd up on the Hop socket. Returns the RDP certificate's SHA-256.
pub async fn start() -> std::io::Result<String> {
    let (crt, key, fp) = certificate().await?;
    let rt = runtime_dir();
    std::fs::create_dir_all(&rt)?;
    std::fs::set_permissions(&rt, std::os::unix::fs::PermissionsExt::from_mode(0o700))?;
    let d = dropin();
    std::fs::create_dir_all(d.parent().unwrap())?;
    std::fs::write(&d, "# luma-hop: RDP only on a unix socket in the session's runtime directory, while Hop listens.\n\
                        [Service]\nEnvironment=GRD_RDP_LISTEN=unix:%t/luma-hop/rdp.sock\n")?;
    run("systemctl", &["--user", "daemon-reload"]).await?;
    run("grdctl", &["rdp", "set-tls-cert", crt.to_str().unwrap()]).await?;
    run("grdctl", &["rdp", "set-tls-key", key.to_str().unwrap()]).await?;
    run("grdctl", &["rdp", "disable-view-only"]).await?;
    rotate().await?;
    run("grdctl", &["rdp", "enable"]).await?;
    let _ = std::fs::remove_file(socket());
    run("systemctl", &["--user", "restart", UNIT]).await?;
    // grd brings up its graphics stack before it listens; on a VM without a GPU that takes ~10 s.
    for _ in 0..300 {
        if socket().exists() { return Ok(fp); }
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    }
    Err(std::io::Error::other("gnome-remote-desktop did not open the Hop socket (is the GRD_RDP_LISTEN patch installed?)"))
}

/// How the next RDP session shows this device: mirror the primary monitor while mutter drives a screen, else a
/// virtual monitor at the viewer's size (grd `extend`, RecordVirtual; the viewer's display control sizes it). A TV box
/// with the TV off, or a closed laptop on a dock that went away, has no monitor, and mirroring then fails ("Unknown
/// monitor"). Since mutter 0057 a virtual monitor's stream leaves capture-hidden windows out as monitor streams do.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum ShareMode { Mirror, Extend }
impl ShareMode {
    pub fn for_screens(active: Option<usize>) -> ShareMode { if active.unwrap_or(0) > 0 { ShareMode::Mirror } else { ShareMode::Extend } }
    pub fn setting(self) -> &'static str { match self { ShareMode::Mirror => "mirror-primary", ShareMode::Extend => "extend" } }
}

const DISPLAY_CONFIG: &str = "org.gnome.Mutter.DisplayConfig";
type Mode = (String, i32, i32, f64, f64, Vec<f64>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>);
type Monitor = ((String, String, String, String), Vec<Mode>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>);
type Logical = (i32, i32, f64, u32, bool, Vec<(String, String, String, String)>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>);

/// Screens mutter shows the desktop on right now (logical monitors), or None when it can't be asked.
pub async fn active_screens(bus: &zbus::Connection) -> Option<usize> {
    let reply = bus.call_method(Some(DISPLAY_CONFIG), "/org/gnome/Mutter/DisplayConfig", Some(DISPLAY_CONFIG), "GetCurrentState", &()).await.ok()?;
    let (_serial, _monitors, logical, _props): (u32, Vec<Monitor>, Vec<Logical>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>) =
        reply.body().deserialize().ok()?;
    Some(logical.iter().filter(|l| !l.5.is_empty()).count())
}

/// Choose the share mode for the session about to start and tell grd (it reads the setting per session).
pub async fn prepare_session(bus: Option<&zbus::Connection>) -> ShareMode {
    let screens = match bus { Some(b) => active_screens(b).await, None => None };
    let mode = ShareMode::for_screens(screens);
    if let Err(e) = run("gsettings", &["set", "org.gnome.desktop.remote-desktop.rdp", "screen-share-mode", mode.setting()]).await {
        eprintln!("luma-hop: screen-share-mode: {e}");
    }
    eprintln!("luma-hop: {} screen(s) on: {}", screens.map(|n| n.to_string()).unwrap_or_else(|| "unknown".into()), mode.setting());
    mode
}

/// Resolves when the last screen goes away (mirroring has nothing left to show); pending forever without a bus.
pub async fn screens_gone(bus: Option<zbus::Connection>) {
    use futures_util::StreamExt;
    let Some(bus) = bus else { return std::future::pending().await };
    let rule = zbus::MatchRule::builder().msg_type(zbus::message::Type::Signal).interface(DISPLAY_CONFIG)
        .and_then(|b| b.member("MonitorsChanged")).map(|b| b.build());
    let Ok(rule) = rule else { return std::future::pending().await };
    let Ok(mut changes) = zbus::MessageStream::for_match_rule(rule, &bus, None).await else { return std::future::pending().await };
    while changes.next().await.is_some() {
        if active_screens(&bus).await == Some(0) { return; }
    }
    std::future::pending().await
}

pub async fn stop() {
    let _ = run("grdctl", &["rdp", "disable"]).await;
    let _ = run("grdctl", &["rdp", "clear-credentials"]).await;
    let _ = std::fs::remove_file(dropin());
    let _ = run("systemctl", &["--user", "daemon-reload"]).await;
    let _ = run("systemctl", &["--user", "stop", UNIT]).await;
}
