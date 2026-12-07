// SPDX-License-Identifier: Apache-2.0
//! Wi-Fi low latency while a Glide session is live on this device, on both ends: the controlling device while the
//! pointer is away, the target while the pointer is on it. A radio in 802.11 power save wakes once per beacon
//! (~100 ms) to collect what was sent to it; luma-vitals turns power save off while any hold on
//! org.projectluma.WifiPower1 exists.
//!
//! The daemon only flips a watch channel (`WifiHold::set`, no await, cheap enough for every 4 ms tick). One task
//! owns the system-bus connection and the cookie and makes every D-Bus call, off the input path. The hold belongs
//! to that connection, so it also ends when the process does. Without the service (an older image) the task logs
//! once and Glide carries on.
use std::future::Future;
use std::time::Duration;
use tokio::sync::watch;

pub const WHO: &str = "glide";
const REASON: &str = "Glide session with";
/// Pointer home with the link still up: keep the hold this long, so going straight back starts without a beacon
/// wait. A link that ends releases at once.
pub const LINGER: Duration = Duration::from_secs(10);

const SERVICE: &str = "org.projectluma.WifiPower1";

#[zbus::proxy(interface = "org.projectluma.WifiPower1", default_service = "org.projectluma.WifiPower1",
             default_path = "/org/projectluma/WifiPower1")]
trait WifiPower1 {
    fn hold(&self, who: &str, reason: &str) -> zbus::Result<u32>;
    fn release(&self, cookie: u32) -> zbus::Result<()>;
}

#[derive(Debug)]
pub enum HoldError {
    /// No WifiPower1 on this system (or no system bus).
    Absent,
    Failed(String),
}

/// The hold service (the system bus in the daemon, a recorder in tests).
pub trait WifiPower: Send + 'static {
    fn hold(&mut self, who: &str, reason: &str) -> impl Future<Output = Result<u32, HoldError>> + Send;
    fn release(&mut self, cookie: u32) -> impl Future<Output = ()> + Send;
}

/// org.projectluma.WifiPower1 on the system bus, through one connection opened on first use.
#[derive(Default)]
pub struct SystemBus {
    address: Option<String>,
    conn: Option<zbus::Connection>,
}

impl SystemBus {
    #[cfg(test)]
    fn at(address: &str) -> Self { SystemBus { address: Some(address.into()), conn: None } }

    async fn connect(&mut self) -> Option<zbus::Connection> {
        if self.conn.is_none() {
            let address = self.address.clone();
            let build = async move {
                match address {
                    Some(a) => zbus::connection::Builder::address(a.as_str())?.build().await,
                    None => zbus::Connection::system().await,
                }
            };
            self.conn = tokio::time::timeout(Duration::from_secs(2), build).await.ok()?.ok();
        }
        self.conn.clone()
    }
}

fn absent(e: &zbus::Error) -> bool {
    match e {
        zbus::Error::MethodError(name, _, _) => matches!(name.as_str(),
            "org.freedesktop.DBus.Error.ServiceUnknown" | "org.freedesktop.DBus.Error.NameHasNoOwner"
            | "org.freedesktop.DBus.Error.UnknownObject" | "org.freedesktop.DBus.Error.UnknownInterface"
            | "org.freedesktop.DBus.Error.UnknownMethod"),
        zbus::Error::FDO(f) => matches!(**f, zbus::fdo::Error::ServiceUnknown(_) | zbus::fdo::Error::NameHasNoOwner(_)
            | zbus::fdo::Error::UnknownObject(_) | zbus::fdo::Error::UnknownInterface(_) | zbus::fdo::Error::UnknownMethod(_)),
        _ => false,
    }
}

impl WifiPower for SystemBus {
    async fn hold(&mut self, who: &str, reason: &str) -> Result<u32, HoldError> {
        let Some(conn) = self.connect().await else { return Err(HoldError::Absent) };
        let proxy = WifiPower1Proxy::new(&conn).await.map_err(|e| HoldError::Failed(e.to_string()))?;
        match tokio::time::timeout(Duration::from_secs(3), proxy.hold(who, reason)).await {
            Ok(Ok(cookie)) => Ok(cookie),
            Ok(Err(e)) if absent(&e) => Err(HoldError::Absent),
            Ok(Err(e)) => Err(HoldError::Failed(e.to_string())),
            Err(_) => Err(HoldError::Failed(format!("{SERVICE} did not answer"))),
        }
    }

    async fn release(&mut self, cookie: u32) {
        let Some(conn) = self.conn.clone() else { return };
        let Ok(proxy) = WifiPower1Proxy::new(&conn).await else { return };
        if let Ok(Err(e)) = tokio::time::timeout(Duration::from_secs(3), proxy.release(cookie)).await {
            log(&format!("Wi-Fi latency hold {cookie}: release: {e}"));
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
enum Want {
    Off,
    /// The session is up but idle here: release after the linger.
    Linger,
    /// Live, with this peer.
    Live(String),
}

/// The daemon's handle. Dropping it releases the hold.
pub struct WifiHold { tx: watch::Sender<Want> }

impl Default for WifiHold {
    fn default() -> Self { WifiHold { tx: watch::channel(Want::Off).0 } }
}

/// The daemon's hold, on the system bus.
pub fn wifi_hold() -> WifiHold {
    let h = WifiHold::default();
    h.spawn(SystemBus::default(), LINGER);
    h
}

impl WifiHold {
    /// Start the task that owns the hold (inside the runtime).
    pub fn spawn<P: WifiPower>(&self, power: P, linger: Duration) {
        tokio::spawn(run(power, linger, self.tx.subscribe()));
    }

    /// `live`: the peer of the session that is live here. `None` with `up`: still connected but idle here (the
    /// hold lingers); `None` without: no session (released now). Never waits.
    pub fn set(&self, live: Option<&str>, up: bool) {
        self.tx.send_if_modified(|w| {
            let same = match (live, &*w) {
                (Some(p), Want::Live(q)) => p == q,
                (None, Want::Linger) => up,
                (None, Want::Off) => !up,
                _ => false,
            };
            if !same {
                *w = match live { Some(p) => Want::Live(p.into()), None if up => Want::Linger, None => Want::Off };
            }
            !same
        });
    }
}

async fn run<P: WifiPower>(mut power: P, linger: Duration, mut rx: watch::Receiver<Want>) {
    let mut held: Option<(u32, String)> = None;
    let mut told_absent = false;
    'run: loop {
        let want = rx.borrow_and_update().clone();
        match want {
            Want::Live(peer) => {
                let reason = format!("{REASON} {peer}");
                if held.as_ref().map(|h| &h.1) != Some(&reason) {
                    match power.hold(WHO, &reason).await {
                        Ok(cookie) => {
                            log(&format!("Wi-Fi low latency on: {reason}"));
                            if let Some((old, _)) = held.replace((cookie, reason)) { power.release(old).await; }
                        }
                        Err(HoldError::Absent) => if !told_absent {
                            told_absent = true;
                            log(&format!("no {SERVICE} here: sessions run without a Wi-Fi latency hold"));
                        },
                        Err(HoldError::Failed(e)) => log(&format!("Wi-Fi latency hold: {e}")),
                    }
                }
            }
            Want::Linger if held.is_some() => {
                tokio::select! {
                    r = rx.changed() => { if r.is_err() { break 'run; } continue 'run; }
                    _ = tokio::time::sleep(linger) => {}
                }
                if let Some((cookie, _)) = held.take() { power.release(cookie).await; log("Wi-Fi low latency off"); }
            }
            _ => if let Some((cookie, _)) = held.take() { power.release(cookie).await; log("Wi-Fi low latency off"); },
        }
        if rx.changed().await.is_err() { break; }
    }
    // The daemon is gone (stop, or its task died).
    if let Some((cookie, _)) = held.take() { power.release(cookie).await; }
}

fn log(s: &str) { crate::daemon::log(s) }

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::sync::mpsc;

    #[derive(Debug, PartialEq)]
    enum Call { Hold(String, String, u32), Release(u32), Absent }

    struct Recorder { calls: mpsc::UnboundedSender<Call>, absent: bool, next: u32 }

    impl WifiPower for Recorder {
        async fn hold(&mut self, who: &str, reason: &str) -> Result<u32, HoldError> {
            if self.absent { let _ = self.calls.send(Call::Absent); return Err(HoldError::Absent); }
            self.next += 1;
            let _ = self.calls.send(Call::Hold(who.into(), reason.into(), self.next));
            Ok(self.next)
        }
        async fn release(&mut self, cookie: u32) { let _ = self.calls.send(Call::Release(cookie)); }
    }

    fn start(absent: bool, linger: Duration) -> (WifiHold, mpsc::UnboundedReceiver<Call>) {
        let (tx, rx) = mpsc::unbounded_channel();
        let h = WifiHold::default();
        h.spawn(Recorder { calls: tx, absent, next: 0 }, linger);
        (h, rx)
    }

    async fn next(rx: &mut mpsc::UnboundedReceiver<Call>) -> Call {
        tokio::time::timeout(Duration::from_secs(2), rx.recv()).await.expect("no call").expect("task gone")
    }

    async fn nothing(rx: &mut mpsc::UnboundedReceiver<Call>, within: Duration) {
        // (None: the task ended without another call)
        if let Ok(Some(c)) = tokio::time::timeout(within, rx.recv()).await { panic!("unexpected {c:?}"); }
    }

    #[tokio::test]
    async fn held_from_session_start_to_link_end() {
        let (h, mut rx) = start(false, Duration::from_secs(60));
        nothing(&mut rx, Duration::from_millis(50)).await;
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with XPS".into(), 1));
        // every tick repeats the same state: one hold
        for _ in 0..100 { h.set(Some("XPS"), true); }
        nothing(&mut rx, Duration::from_millis(50)).await;
        // link gone (bye, silence, idle timeout): released at once, not after the linger
        h.set(None, false);
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    #[tokio::test]
    async fn pointer_home_releases_after_the_linger() {
        let (h, mut rx) = start(false, Duration::from_millis(300));
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with XPS".into(), 1));
        h.set(None, true);
        nothing(&mut rx, Duration::from_millis(100)).await;
        // back within the linger: the same hold
        h.set(Some("XPS"), true);
        nothing(&mut rx, Duration::from_millis(400)).await;
        h.set(None, true);
        assert_eq!(next(&mut rx).await, Call::Release(1));
        nothing(&mut rx, Duration::from_millis(50)).await;
        // the next crossing takes a new one
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with XPS".into(), 2));
    }

    #[tokio::test]
    async fn another_peer_takes_a_new_hold_first() {
        let (h, mut rx) = start(false, Duration::from_secs(60));
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with XPS".into(), 1));
        h.set(Some("A16"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with A16".into(), 2));
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    /// The daemon stops or its task dies mid-session: the handle drops and the hold goes with it.
    #[tokio::test]
    async fn daemon_gone_mid_session_releases() {
        let (h, mut rx) = start(false, Duration::from_secs(60));
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Hold("glide".into(), "Glide session with XPS".into(), 1));
        let daemon = tokio::spawn(async move { let _h = h; std::future::pending::<()>().await });
        tokio::task::yield_now().await;
        daemon.abort();
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    #[tokio::test]
    async fn absent_service_is_tried_per_session_and_never_released() {
        let (h, mut rx) = start(true, Duration::from_millis(10));
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Absent);
        h.set(None, false);
        nothing(&mut rx, Duration::from_millis(50)).await;
        h.set(Some("XPS"), true);
        assert_eq!(next(&mut rx).await, Call::Absent);
        drop(h);
        nothing(&mut rx, Duration::from_millis(50)).await;
    }

    /// The real client with no bus to reach: absent, quickly, no panic.
    #[tokio::test]
    async fn system_bus_unreachable_is_absent() {
        let mut bus = SystemBus::at("unix:path=/nonexistent/luma-glide-test-bus");
        let t = std::time::Instant::now();
        assert!(matches!(bus.hold(WHO, "test").await, Err(HoldError::Absent)));
        assert!(t.elapsed() < Duration::from_secs(3));
        bus.release(1).await;
    }

    #[test]
    fn missing_service_errors_count_as_absent() {
        let e = zbus::Error::FDO(Box::new(zbus::fdo::Error::ServiceUnknown("gone".into())));
        assert!(absent(&e));
        let e = zbus::Error::FDO(Box::new(zbus::fdo::Error::AccessDenied("no".into())));
        assert!(!absent(&e));
    }
}
