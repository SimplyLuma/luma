// SPDX-License-Identifier: Apache-2.0
//! What this computer's Shell and Hop know (docs/borrow/shell.md): its windows, the one a person moves in Hop, and who
//! looks at this screen right now.
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use luma_borrow_proto as wire;
use luma_borrow_proto::Text;
use luma_hop_net::quinn;
use tokio::sync::{mpsc, Semaphore};
use zbus::zvariant::OwnedValue;

use crate::bus::Dict;
use crate::grants::{boottime, Decision, For, Grants, Peer};
use crate::host;

const HOP: &str = "org.projectluma.Hop1";
const HOP_UNIT: &str = "luma-hop.service";
const PATH: &str = "/org/projectluma/BorrowShell";
const NAME: &str = "org.projectluma.BorrowShell1";
/// Moving something in Hop asks this once each time.
const ANSWER: Duration = Duration::from_secs(3);

fn number(d: &Dict, k: &str) -> f64 {
    d.get(k).and_then(|v| f64::try_from(v).ok().or_else(|| i32::try_from(v).ok().map(f64::from)).or_else(|| u32::try_from(v).ok().map(f64::from))).filter(|v| v.is_finite()).unwrap_or(0.0)
}
fn id(d: &Dict) -> u64 { d.get("window").and_then(|v| u64::try_from(v).ok()).unwrap_or(0) }
fn text<const N: usize>(d: &Dict, k: &str) -> Text<N> { Text::new(d.get(k).and_then(|v| <&str>::try_from(v).ok()).unwrap_or("")) }

#[derive(Clone)]
pub struct Shell { pub bus: zbus::Connection }

impl Shell {
    async fn call<B: serde::Serialize + zbus::zvariant::DynamicType>(&self, method: &str, body: &B) -> Option<zbus::Message> {
        let name = crate::dev("LUMA_BORROW_SHELL").unwrap_or_else(|| "org.gnome.Shell".into());
        match tokio::time::timeout(ANSWER, self.bus.call_method(Some(name.as_str()), PATH, Some(NAME), method, body)).await {
            Ok(Ok(m)) => Some(m),
            Ok(Err(e)) => { log::info!("{method}: {e}"); None }
            Err(_) => { log::info!("{method}: no answer"); None }
        }
    }

    pub async fn windows(&self) -> Vec<wire::Lendable> {
        let Some(v) = self.call("Windows", &()).await.and_then(|m| m.body().deserialize::<Vec<Dict>>().ok()) else { return vec![] };
        v.iter().filter(|d| id(d) != 0).take(128).map(|d| wire::Lendable { window: id(d), session: [0; 16], app_id: text(d, "app_id"), title: text(d, "title"),
            x: number(d, "x") as i32, y: number(d, "y") as i32, width: side(d, "width"), height: side(d, "height") }).collect()
    }

    /// Does this device look at this screen in Hop, now? Hop's own word, and only from Hop's own service: it knows its
    /// viewers by the key of their connection.
    pub async fn hopped(&self, device: &str) -> bool {
        let ask = async {
            if crate::dev("LUMA_BORROW_ANY_SYNC").is_none() {
                let pid = zbus::fdo::DBusProxy::new(&self.bus).await.ok()?.get_connection_unix_process_id(HOP.try_into().ok()?).await.ok()?;
                if !std::fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?.trim_end().ends_with(&format!("/{HOP_UNIT}")) { return None; }
            }
            let m = self.bus.call_method(Some(HOP), "/org/projectluma/Hop1", Some("org.freedesktop.DBus.Properties"), "Get", &(HOP, "Sessions")).await.ok()?;
            let v: Vec<Dict> = m.body().deserialize::<OwnedValue>().ok()?.try_into().ok()?;
            Some(looks(&v, device))
        };
        matches!(tokio::time::timeout(ANSWER, ask).await, Ok(Some(true)))
    }

    async fn drag_out(&self, device: &str, request: u32) -> wire::DragWindow {
        let nothing = wire::DragWindow { request, scale120: 120, ..Default::default() };
        let Some(d) = self.call("DragOut", &(device,)).await.and_then(|m| m.body().deserialize::<Dict>().ok()) else { return nothing };
        let part = |k| (number(&d, k).clamp(0.0, 1.0) * 65535.0).round() as u16;
        let scale = number(&d, "scale");
        let w = wire::DragWindow { request, window: id(&d), app_id: text(&d, "app_id"), title: text(&d, "title"), x: number(&d, "x") as i32, y: number(&d, "y") as i32,
            width: side(&d, "width"), height: side(&d, "height"), grab_x: part("grab_x"), grab_y: part("grab_y"), radius: number(&d, "radius").clamp(0.0, 200.0) as u16,
            scale120: if scale > 0.0 { (scale * 120.0).round().clamp(30.0, 1200.0) as u32 } else { 120 } };
        if w.window != 0 && w.width > 0 && w.height > 0 { w } else { nothing }
    }

    async fn picture(&self, window: u64) -> Vec<u8> {
        self.call("DragPicture", &(window,)).await.and_then(|m| m.body().deserialize::<Vec<u8>>().ok()).filter(|p| p.len() <= wire::MAX_PICTURE as usize).unwrap_or_default()
    }

    async fn drag_back(&self, window: u64, moving: bool) { self.call("DragBack", &(window, moving)).await; }
}

fn side(d: &Dict, k: &str) -> u32 { number(d, k).clamp(0.0, 32768.0) as u32 }

fn looks(sessions: &[Dict], device: &str) -> bool {
    let is = |d: &Dict, k: &str, v: &str| d.get(k).and_then(|x| <&str>::try_from(x).ok()) == Some(v);
    !device.is_empty() && sessions.iter().any(|d| is(d, "direction", "incoming") && is(d, "state", "active") && is(d, "device", device))
}

/// The window one connection holds: from the Shell's answer until it is shown there, goes back, or the connection ends.
pub struct Drags {
    shell: Shell,
    grants: Arc<Grants>,
    conn: quinn::Connection,
    device: String,
    say: mpsc::UnboundedSender<wire::Control>,
    held: Arc<Mutex<u64>>,
    /// One at a time; more are answered with nothing.
    one: Arc<Semaphore>,
}

impl Drags {
    pub fn new(shell: Shell, grants: Arc<Grants>, conn: quinn::Connection, device: String) -> (Drags, mpsc::UnboundedReceiver<wire::Control>) {
        let (say, rx) = mpsc::unbounded_channel();
        (Drags { shell, grants, conn, device, say, held: Default::default(), one: Arc::new(Semaphore::new(1)) }, rx)
    }

    /// Whoever has the right to borrow, or sees this screen in Hop at this moment. `Grants` decides, this only asks Hop.
    async fn may(shell: &Shell, grants: &Grants, peer: &Peer, device: &str) -> bool {
        grants.allowed(peer, For::Drag { hopped: false }, boottime()) == Decision::Allowed ||
            (grants.allowed(peer, For::Drag { hopped: true }, boottime()) == Decision::Allowed && shell.hopped(device).await)
    }

    pub fn out(&self, request: u32, peer: Peer) {
        let nothing = || { let _ = self.say.send(wire::Control::DragWindow(wire::DragWindow { request, scale120: 120, ..Default::default() })); };
        let Ok(turn) = self.one.clone().try_acquire_owned() else { return nothing() };
        self.end();
        let (shell, grants, conn, device, say, held) = (self.shell.clone(), self.grants.clone(), self.conn.clone(), self.device.clone(), self.say.clone(), self.held.clone());
        tokio::spawn(async move {
            let _turn = turn;
            let w = if Self::may(&shell, &grants, &peer, &device).await { shell.drag_out(&device, request).await } else { wire::DragWindow { request, scale120: 120, ..Default::default() } };
            let window = w.window;
            *held.lock().unwrap() = window;
            if say.send(wire::Control::DragWindow(w)).is_err() || conn.close_reason().is_some() { back(&shell, &held); return; }
            if window == 0 { return; }
            let png = shell.picture(window).await;
            // It is asked again: the picture is what matters, and Hop may have ended.
            if !Self::may(&shell, &grants, &peer, &device).await { back(&shell, &held); return; }
            if *held.lock().unwrap() != window { return; }
            let Ok(mut s) = conn.open_uni().await else { return };
            let _ = s.set_priority(1);
            let mut head = vec![wire::STREAM_PICTURE];
            wire::Wire::put(&wire::PictureStream { request, length: png.len() as u32 }, &mut head);
            if s.write_all(&head).await.is_ok() && s.write_all(&png).await.is_ok() && s.finish().is_ok() { let _ = s.stopped().await; }
        });
    }

    pub fn is_held(&self, request: u32, peer: Peer) {
        let (shell, grants, device, say) = (self.shell.clone(), self.grants.clone(), self.device.clone(), self.say.clone());
        tokio::spawn(async move {
            let held = Self::may(&shell, &grants, &peer, &device).await && shell.call("Held", &(device.as_str(),)).await.is_some_and(|m| m.body().deserialize::<bool>().unwrap_or(false));
            let _ = say.send(wire::Control::HeldNow(wire::HeldNow { request, held }));
        });
    }

    /// Only the window this connection holds.
    pub fn back(&self, window: u64, moving: bool) {
        { let mut held = self.held.lock().unwrap(); if window == 0 || *held != window { return; } *held = 0; }
        let shell = self.shell.clone();
        tokio::spawn(async move { shell.drag_back(window, moving).await });
    }

    /// It is a borrowed window now.
    pub fn taken(&self, window: u64) { let mut held = self.held.lock().unwrap(); if *held == window { *held = 0; } }

    fn end(&self) { back(&self.shell, &self.held); }
}

impl Drop for Drags { fn drop(&mut self) { self.end(); } }

fn back(shell: &Shell, held: &Mutex<u64>) {
    let window = std::mem::take(&mut *held.lock().unwrap());
    if window == 0 { return; }
    let shell = shell.clone();
    tokio::spawn(async move { shell.drag_back(window, false).await });
}

/// The session of each window that is out already.
pub fn with_sessions(mut v: Vec<wire::Lendable>, lent: &[host::Info]) -> Vec<wire::Lendable> {
    let of: HashMap<u64, wire::SessionId> = lent.iter().flat_map(|i| i.windows.iter().map(|w| (*w, i.id))).collect();
    for w in &mut v { w.session = of.get(&w.window).copied().unwrap_or_default(); }
    v
}

#[cfg(test)]
mod tests {
    use super::*;
    use zbus::zvariant::Value;
    #[test]
    fn who_looks() {
        let s = |direction: &str, state: &str, device: &str| -> Dict { [("direction", direction), ("state", state), ("device", device)].map(|(k, v)| (k.to_owned(), Value::from(v.to_owned()).try_into().unwrap())).into() };
        assert!(looks(&[s("outgoing", "active", "d"), s("incoming", "active", "d")], "d"));
        for v in [s("outgoing", "active", "d"), s("incoming", "authenticating", "d"), s("incoming", "active", "e")] { assert!(!looks(&[v], "d")); }
        assert!(!looks(&[s("incoming", "active", "")], "") && !looks(&[], "d"));
    }
}
