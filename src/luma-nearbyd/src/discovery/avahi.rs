// SPDX-License-Identifier: Apache-2.0
//! DNS-SD through Avahi on the system bus (org.freedesktop.Avahi.Server2, API 0.8: ServiceBrowserPrepare is not on Server).

use std::collections::{BTreeMap, HashMap};
use std::net::{IpAddr, SocketAddr, SocketAddrV6};

use futures_util::StreamExt;
use tokio::sync::mpsc;
use zbus::zvariant::OwnedObjectPath;

use super::{Advert, Event, Record, SERVICE};

const IF_UNSPEC: i32 = -1;
const PROTO_UNSPEC: i32 = -1;

#[zbus::proxy(interface = "org.freedesktop.Avahi.Server2", default_service = "org.freedesktop.Avahi", default_path = "/")]
trait Server {
    fn entry_group_new(&self) -> zbus::Result<OwnedObjectPath>;
    fn service_browser_prepare(&self, interface: i32, protocol: i32, kind: &str, domain: &str, flags: u32) -> zbus::Result<OwnedObjectPath>;
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn resolve_service(
        &self,
        interface: i32,
        protocol: i32,
        name: &str,
        kind: &str,
        domain: &str,
        aprotocol: i32,
        flags: u32,
    ) -> zbus::Result<(i32, i32, String, String, String, String, i32, String, u16, Vec<Vec<u8>>, u32)>;
}

#[zbus::proxy(interface = "org.freedesktop.Avahi.EntryGroup", default_service = "org.freedesktop.Avahi")]
trait EntryGroup {
    #[allow(clippy::too_many_arguments)]
    fn add_service(&self, interface: i32, protocol: i32, flags: u32, name: &str, kind: &str, domain: &str, host: &str, port: u16, txt: Vec<Vec<u8>>) -> zbus::Result<()>;
    fn commit(&self) -> zbus::Result<()>;
    fn reset(&self) -> zbus::Result<()>;
    fn free(&self) -> zbus::Result<()>;
}

#[zbus::proxy(interface = "org.freedesktop.Avahi.ServiceBrowser", default_service = "org.freedesktop.Avahi")]
trait ServiceBrowser {
    fn start(&self) -> zbus::Result<()>;
    fn free(&self) -> zbus::Result<()>;
    #[zbus(signal)]
    fn item_new(&self, interface: i32, protocol: i32, name: String, kind: String, domain: String, flags: u32) -> zbus::Result<()>;
    #[zbus(signal)]
    fn item_remove(&self, interface: i32, protocol: i32, name: String, kind: String, domain: String, flags: u32) -> zbus::Result<()>;
}

pub struct Avahi {
    bus: zbus::Connection,
    events: mpsc::UnboundedSender<Event>,
    group: Option<EntryGroupProxy<'static>>,
    browser: Option<(ServiceBrowserProxy<'static>, tokio::task::JoinHandle<()>)>,
}

impl Avahi {
    pub async fn new(events: mpsc::UnboundedSender<Event>) -> zbus::Result<Avahi> {
        let bus = zbus::Connection::system().await?;
        // Fails fast when Avahi is not there.
        ServerProxy::new(&bus).await?.entry_group_new().await.map(|_| ())?;
        Ok(Avahi { bus, events, group: None, browser: None })
    }

    pub async fn publish(&mut self, advert: Option<&Advert>) -> zbus::Result<()> {
        if let Some(g) = self.group.take() {
            let _ = g.free().await;
        }
        let Some(a) = advert else { return Ok(()) };
        let server = ServerProxy::new(&self.bus).await?;
        let path = server.entry_group_new().await?;
        let group = EntryGroupProxy::builder(&self.bus).path(path)?.build().await?;
        let txt = a.txt.iter().map(|(k, v)| format!("{k}={v}").into_bytes()).collect();
        group.add_service(IF_UNSPEC, PROTO_UNSPEC, 0, &a.instance, SERVICE, "", "", a.port, txt).await?;
        group.commit().await?;
        self.group = Some(group);
        Ok(())
    }

    pub async fn browse(&mut self, on: bool) -> zbus::Result<()> {
        if !on {
            if let Some((b, task)) = self.browser.take() {
                task.abort();
                let _ = b.free().await;
            }
            return Ok(());
        }
        if self.browser.is_some() {
            return Ok(());
        }
        let server = ServerProxy::new(&self.bus).await?;
        let path = server.service_browser_prepare(IF_UNSPEC, PROTO_UNSPEC, SERVICE, "", 0).await?;
        let browser = ServiceBrowserProxy::builder(&self.bus).path(path)?.build().await?;
        let mut new = browser.receive_item_new().await?;
        let mut removed = browser.receive_item_remove().await?;
        browser.start().await?;
        let events = self.events.clone();
        let bus = self.bus.clone();
        let task = tokio::spawn(async move {
            // instance -> (interface, protocol) pairs it is seen on
            let mut seen: HashMap<String, Vec<(i32, i32)>> = HashMap::new();
            let mut records: HashMap<String, Record> = HashMap::new();
            loop {
                tokio::select! {
                    Some(item) = new.next() => {
                        let Ok(a) = item.args() else { continue };
                        let (iface, proto, name) = (a.interface, a.protocol, a.name.clone());
                        seen.entry(name.clone()).or_default().push((iface, proto));
                        let Ok(server) = ServerProxy::new(&bus).await else { continue };
                        match server.resolve_service(iface, proto, &name, SERVICE, &a.domain, PROTO_UNSPEC, 0).await {
                            Ok((_, _, _, _, _, _, _, address, port, txt, _)) => {
                                let Some(addr) = socket_addr(&address, port, iface) else { continue };
                                let rec = records.entry(name.clone()).or_insert_with(|| Record { instance: name.clone(), addrs: vec![], txt: BTreeMap::new() });
                                if !rec.addrs.contains(&addr) {
                                    rec.addrs.push(addr);
                                }
                                rec.txt = parse_txt(&txt);
                                let _ = events.send(Event::Found(rec.clone()));
                            }
                            Err(e) => eprintln!("luma-nearbyd: resolving {name}: {e}"),
                        }
                    }
                    Some(item) = removed.next() => {
                        let Ok(a) = item.args() else { continue };
                        if let Some(list) = seen.get_mut(&a.name) {
                            list.retain(|x| *x != (a.interface, a.protocol));
                            if list.is_empty() {
                                seen.remove(&a.name);
                                records.remove(&a.name);
                                let _ = events.send(Event::Lost(a.name.clone()));
                            }
                        }
                    }
                    else => break,
                }
            }
        });
        self.browser = Some((browser, task));
        Ok(())
    }
}

fn socket_addr(address: &str, port: u16, iface: i32) -> Option<SocketAddr> {
    match address.parse::<IpAddr>().ok()? {
        IpAddr::V4(v4) => Some(SocketAddr::new(IpAddr::V4(v4), port)),
        IpAddr::V6(v6) => {
            let scope = if (v6.segments()[0] & 0xffc0) == 0xfe80 { iface.max(0) as u32 } else { 0 };
            Some(SocketAddr::V6(SocketAddrV6::new(v6, port, 0, scope)))
        }
    }
}

pub fn parse_txt(txt: &[Vec<u8>]) -> BTreeMap<String, String> {
    txt.iter()
        .filter_map(|e| {
            let s = String::from_utf8_lossy(e);
            let (k, v) = s.split_once('=')?;
            Some((k.to_ascii_lowercase(), v.to_string()))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn txt_and_addresses() {
        let t = parse_txt(&[b"v=1".to_vec(), b"T0=abc".to_vec(), b"junk".to_vec()]);
        assert_eq!(t.get("v").map(String::as_str), Some("1"));
        assert_eq!(t.get("t0").map(String::as_str), Some("abc"));
        assert_eq!(t.len(), 2);
        assert_eq!(socket_addr("fe80::1", 5, 3).unwrap().to_string(), "[fe80::1%3]:5");
        assert_eq!(socket_addr("192.168.1.2", 5, 3).unwrap().to_string(), "192.168.1.2:5");
    }
}
