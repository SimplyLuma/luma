// SPDX-License-Identifier: Apache-2.0
//! Phones and tablets stay awake while another device controls them: a logind sleep inhibitor, held from the
//! moment a controller connects until it says bye or goes quiet. Without it a phone whose screen went off suspends
//! mid-session and its Wi-Fi stops answering (seen on the Fairphone 6).
use zbus::zvariant::OwnedFd;

#[zbus::proxy(interface = "org.freedesktop.login1.Manager", default_service = "org.freedesktop.login1",
             default_path = "/org/freedesktop/login1")]
trait Login1 {
    fn inhibit(&self, what: &str, who: &str, why: &str, mode: &str) -> zbus::Result<OwnedFd>;
}

#[zbus::proxy(interface = "org.freedesktop.hostname1", default_service = "org.freedesktop.hostname1",
             default_path = "/org/freedesktop/hostname1")]
trait Hostname1 {
    #[zbus(property)]
    fn chassis(&self) -> zbus::Result<String>;
}

const PORTABLE: [&str; 6] = ["handset", "tablet", "handheld", "phone", "mobile", "watch"];

#[derive(Default)]
pub struct Awake {
    system: Option<zbus::Connection>,
    portable: Option<bool>,
    held: Option<OwnedFd>,
}

impl Awake {
    async fn bus(&mut self) -> Option<zbus::Connection> {
        if self.system.is_none() {
            self.system = tokio::time::timeout(std::time::Duration::from_secs(2), zbus::Connection::system()).await.ok()?.ok();
        }
        self.system.clone()
    }

    /// Phone or tablet: the image's declaration (/etc/luma-device-class), else hostnamed's chassis.
    async fn portable(&mut self) -> bool {
        if let Some(p) = self.portable { return p; }
        let declared = std::fs::read_to_string("/etc/luma-device-class").unwrap_or_default();
        let mut kind = declared.split_whitespace().next().unwrap_or("").to_lowercase();
        if kind.is_empty() {
            if let Some(bus) = self.bus().await {
                if let Ok(h) = Hostname1Proxy::new(&bus).await { kind = h.chassis().await.unwrap_or_default(); }
            }
        }
        let p = PORTABLE.contains(&kind.as_str()) || std::env::var_os("LUMA_GLIDE_STAY_AWAKE").is_some();
        self.portable = Some(p);
        p
    }

    pub async fn hold(&mut self, by: &str) {
        if self.held.is_some() || !self.portable().await { return; }
        let Some(bus) = self.bus().await else { crate::daemon::log("no system bus: cannot keep this device awake"); return };
        let why = format!("{by} is using this device's keyboard and mouse");
        match Login1Proxy::new(&bus).await {
            Ok(l) => match l.inhibit("sleep", "Glide", &why, "block").await {
                Ok(fd) => { crate::daemon::log("staying awake while controlled"); self.held = Some(fd); }
                Err(e) => crate::daemon::log(&format!("sleep inhibitor: {e}")),
            },
            Err(e) => crate::daemon::log(&format!("logind: {e}")),
        }
    }

    pub fn release(&mut self) {
        if self.held.take().is_some() { crate::daemon::log("sleep allowed again"); }
    }
}
