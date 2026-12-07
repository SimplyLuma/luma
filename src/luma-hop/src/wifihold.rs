// SPDX-License-Identifier: Apache-2.0
//! Wi-Fi low latency while a Hop session is active on this device, on both ends: the host serving it and the
//! device viewing it (Hop1.Connect). A radio in 802.11 power save wakes once per beacon (~100 ms) to collect what
//! was sent to it; luma-vitals turns power save off while any hold on org.projectluma.WifiPower1 exists.
//!
//! `State` flips a watch channel (`WifiHold::set`, no await) whenever its sessions change. One task owns the
//! system-bus connection and the cookie and makes every D-Bus call. The hold belongs to that connection, so it
//! also ends when the daemon does. Without the service (an older image) the task logs once and Hop carries on.
use std::future::Future;
use std::time::Duration;
use tokio::sync::watch;

pub const WHO: &str = "hop";
const REASON: &str = "Hop session with";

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
    /// Active, with these peers.
    Live(String),
}

/// The daemon's handle. Dropping it releases the hold.
pub struct WifiHold { tx: watch::Sender<Want> }

impl Default for WifiHold {
    fn default() -> Self { WifiHold { tx: watch::channel(Want::Off).0 } }
}

impl WifiHold {
    /// Start the task that owns the hold (inside the runtime).
    pub fn spawn<P: WifiPower>(&self, power: P) {
        tokio::spawn(run(power, self.tx.subscribe()));
    }

    /// `live`: who the active sessions are with; `None`: no active session (released now). Never waits.
    pub fn set(&self, live: Option<&str>) {
        self.tx.send_if_modified(|w| {
            let same = match (live, &*w) { (Some(p), Want::Live(q)) => p == q, (None, Want::Off) => true, _ => false };
            if !same { *w = live.map_or(Want::Off, |p| Want::Live(p.into())); }
            !same
        });
    }
}

async fn run<P: WifiPower>(mut power: P, mut rx: watch::Receiver<Want>) {
    let mut held: Option<(u32, String)> = None;
    let mut told_absent = false;
    loop {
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
            Want::Off => if let Some((cookie, _)) = held.take() { power.release(cookie).await; log("Wi-Fi low latency off"); },
        }
        if rx.changed().await.is_err() { break; }
    }
    // The daemon is gone (stop, or its task died).
    if let Some((cookie, _)) = held.take() { power.release(cookie).await; }
}

fn log(s: &str) { eprintln!("luma-hop: {s}"); }

/// A recorder in place of the service, for tests here and in host.rs.
#[cfg(test)]
pub mod testing {
    use super::*;
    use tokio::sync::mpsc;

    #[derive(Debug, PartialEq)]
    pub enum Call { Hold(String, String, u32), Release(u32), Absent }

    pub struct Recorder { calls: mpsc::UnboundedSender<Call>, absent: bool, next: u32 }

    impl WifiPower for Recorder {
        async fn hold(&mut self, who: &str, reason: &str) -> Result<u32, HoldError> {
            if self.absent { let _ = self.calls.send(Call::Absent); return Err(HoldError::Absent); }
            self.next += 1;
            let _ = self.calls.send(Call::Hold(who.into(), reason.into(), self.next));
            Ok(self.next)
        }
        async fn release(&mut self, cookie: u32) { let _ = self.calls.send(Call::Release(cookie)); }
    }

    /// Serve `h` from a recorder; its calls come out of the receiver.
    pub fn record(h: &WifiHold, absent: bool) -> mpsc::UnboundedReceiver<Call> {
        let (tx, rx) = mpsc::unbounded_channel();
        h.spawn(Recorder { calls: tx, absent, next: 0 });
        rx
    }

    pub async fn next(rx: &mut mpsc::UnboundedReceiver<Call>) -> Call {
        tokio::time::timeout(Duration::from_secs(2), rx.recv()).await.expect("no call").expect("task gone")
    }

    pub async fn nothing(rx: &mut mpsc::UnboundedReceiver<Call>, within: Duration) {
        // (None: the task ended without another call)
        if let Ok(Some(c)) = tokio::time::timeout(within, rx.recv()).await { panic!("unexpected {c:?}"); }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::testing::*;
    use tokio::sync::mpsc;

    fn start(absent: bool) -> (WifiHold, mpsc::UnboundedReceiver<Call>) {
        let h = WifiHold::default();
        let rx = record(&h, absent);
        (h, rx)
    }

    #[tokio::test]
    async fn held_while_active() {
        let (h, mut rx) = start(false);
        nothing(&mut rx, Duration::from_millis(50)).await;
        h.set(Some("XPS"));
        assert_eq!(next(&mut rx).await, Call::Hold("hop".into(), "Hop session with XPS".into(), 1));
        // every session update repeats the same state: one hold
        for _ in 0..100 { h.set(Some("XPS")); }
        nothing(&mut rx, Duration::from_millis(50)).await;
        h.set(None);
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    #[tokio::test]
    async fn new_peers_take_a_new_hold_first() {
        let (h, mut rx) = start(false);
        h.set(Some("XPS"));
        assert_eq!(next(&mut rx).await, Call::Hold("hop".into(), "Hop session with XPS".into(), 1));
        h.set(Some("A16, XPS"));
        assert_eq!(next(&mut rx).await, Call::Hold("hop".into(), "Hop session with A16, XPS".into(), 2));
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    /// The daemon stops or its task dies mid-session: the handle drops and the hold goes with it.
    #[tokio::test]
    async fn daemon_gone_mid_session_releases() {
        let (h, mut rx) = start(false);
        h.set(Some("XPS"));
        assert_eq!(next(&mut rx).await, Call::Hold("hop".into(), "Hop session with XPS".into(), 1));
        let daemon = tokio::spawn(async move { let _h = h; std::future::pending::<()>().await });
        tokio::task::yield_now().await;
        daemon.abort();
        assert_eq!(next(&mut rx).await, Call::Release(1));
    }

    #[tokio::test]
    async fn absent_service_is_tried_per_session_and_never_released() {
        let (h, mut rx) = start(true);
        h.set(Some("XPS"));
        assert_eq!(next(&mut rx).await, Call::Absent);
        h.set(None);
        nothing(&mut rx, Duration::from_millis(50)).await;
        h.set(Some("XPS"));
        assert_eq!(next(&mut rx).await, Call::Absent);
        drop(h);
        nothing(&mut rx, Duration::from_millis(50)).await;
    }

    /// The real client with no bus to reach: absent, quickly, no panic.
    #[tokio::test]
    async fn system_bus_unreachable_is_absent() {
        let mut bus = SystemBus::at("unix:path=/nonexistent/luma-hop-test-bus");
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
