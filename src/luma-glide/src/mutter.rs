// SPDX-License-Identifier: Apache-2.0
//! Mutter's in-session input APIs (the ones xdg-desktop-portal-gnome wraps), called directly:
//! the person is signed in and Glide is a system component, so there is no portal dialog.
//! Both refuse while the screen is locked ("Session creation inhibited") and close on lock.
use std::collections::HashMap;
use zbus::zvariant::{OwnedFd, OwnedObjectPath, Value};

#[zbus::proxy(
    interface = "org.gnome.Mutter.InputCapture",
    default_service = "org.gnome.Mutter.InputCapture",
    default_path = "/org/gnome/Mutter/InputCapture"
)]
pub trait InputCapture {
    fn create_session(&self, capabilities: u32) -> zbus::Result<OwnedObjectPath>;
}

#[zbus::proxy(interface = "org.gnome.Mutter.InputCapture.Session", default_service = "org.gnome.Mutter.InputCapture")]
pub trait InputCaptureSession {
    fn get_zones(&self) -> zbus::Result<(u32, Vec<(u32, u32, i32, i32)>)>;
    fn add_barrier(&self, serial: u32, position: &(i32, i32, i32, i32)) -> zbus::Result<u32>;
    fn clear_barriers(&self) -> zbus::Result<()>;
    fn enable(&self) -> zbus::Result<()>;
    fn disable(&self) -> zbus::Result<()>;
    #[zbus(name = "ConnectToEIS")]
    fn connect_to_eis(&self) -> zbus::Result<OwnedFd>;
    fn release(&self, options: HashMap<&str, Value<'_>>) -> zbus::Result<()>;
    fn close(&self) -> zbus::Result<()>;
    #[zbus(signal)]
    fn activated(&self, barrier_id: u32, activation_id: u32, cursor_position: (f64, f64)) -> zbus::Result<()>;
    #[zbus(signal)]
    fn deactivated(&self, activation_id: u32) -> zbus::Result<()>;
    #[zbus(signal)]
    fn zones_changed(&self) -> zbus::Result<()>;
    #[zbus(signal)]
    fn disabled(&self) -> zbus::Result<()>;
    #[zbus(signal)]
    fn closed(&self) -> zbus::Result<()>;
}

pub mod rd {
    use std::collections::HashMap;
    use zbus::zvariant::{OwnedFd, OwnedObjectPath, Value};

#[zbus::proxy(
    interface = "org.gnome.Mutter.RemoteDesktop",
    default_service = "org.gnome.Mutter.RemoteDesktop",
    default_path = "/org/gnome/Mutter/RemoteDesktop"
)]
pub trait RemoteDesktop {
    fn create_session(&self) -> zbus::Result<OwnedObjectPath>;
}

#[zbus::proxy(interface = "org.gnome.Mutter.RemoteDesktop.Session", default_service = "org.gnome.Mutter.RemoteDesktop")]
pub trait RemoteDesktopSession {
    fn start(&self) -> zbus::Result<()>;
    fn stop(&self) -> zbus::Result<()>;
    #[zbus(name = "ConnectToEIS")]
    fn connect_to_eis(&self, options: HashMap<&str, Value<'_>>) -> zbus::Result<OwnedFd>;
    #[zbus(signal)]
    fn closed(&self) -> zbus::Result<()>;
}

}
pub use rd::{RemoteDesktopProxy, RemoteDesktopSessionProxy};

/// InputCapture capability bits.
pub const CAP_KEYBOARD: u32 = 1;
pub const CAP_POINTER: u32 = 2;
/// RemoteDesktop device types.
pub const DEV_KEYBOARD: u32 = 1;
pub const DEV_POINTER: u32 = 2;
