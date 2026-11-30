// SPDX-License-Identifier: Apache-2.0
//! BLE presence through BlueZ on the system bus (protocol-outline §1): one non-connectable
//! LEAdvertisement1 per token slot, and an LE scan filtered to the Luma service UUID. BLE gives
//! presence only; sessions still go over the LAN. Uses the first powered adapter and never powers
//! one on. Non-connectable advertising without adapter privacy uses a non-resolvable private
//! address, drawn again whenever the advertisements are registered (every token epoch).

use std::collections::{BTreeMap, HashMap};
use std::time::Duration;

use futures_util::StreamExt;
use tokio::sync::mpsc;
use zbus::message::Type as MsgType;
use zbus::zvariant::{ObjectPath, OwnedObjectPath, OwnedValue, Value};
use zbus::{interface, Connection, MatchRule, MessageStream};

use super::{Advert, Event, Record};

pub const UUID: &str = "4c756d61-4e65-6172-6279-000000000001";
const VERSION: u8 = 1;
const TOKEN_LEN: usize = 8;
const SLOTS: u8 = 3;
const PATH: &str = "/org/projectluma/Nearby1/ble";
const BLUEZ: &str = "org.bluez";
const ADAPTER: &str = "org.bluez.Adapter1";
const ADV_MANAGER: &str = "org.bluez.LEAdvertisingManager1";
const DEVICE: &str = "org.bluez.Device1";
const TIMEOUT: Duration = Duration::from_secs(3);

/// Service data for one slot: `version << 4 | slot`, flags, the first 8 bytes of the token.
pub fn encode(slot: u8, flags: u8, token: &[u8]) -> Option<Vec<u8>> {
    if slot >= SLOTS || token.len() < TOKEN_LEN {
        return None;
    }
    let mut d = vec![VERSION << 4 | slot, flags];
    d.extend_from_slice(&token[..TOKEN_LEN]);
    Some(d)
}

/// (slot, flags, token) of version-1 service data.
pub fn decode(data: &[u8]) -> Option<(u8, u8, Vec<u8>)> {
    if data.len() < 2 + TOKEN_LEN || data[0] >> 4 != VERSION || data[0] & 0x0f >= SLOTS {
        return None;
    }
    Some((data[0] & 0x0f, data[1], data[2..2 + TOKEN_LEN].to_vec()))
}

/// The service data of each slot `advert` fills (TXT `t0`..`t2`, flags `f`).
pub fn payloads(advert: &Advert) -> Vec<(u8, Vec<u8>)> {
    let f = advert.txt.get("f").and_then(|f| u8::from_str_radix(f, 16).ok()).unwrap_or(0);
    (0..SLOTS)
        .filter_map(|slot| {
            let t = advert.txt.get(&format!("t{slot}")).and_then(|t| crate::store::unb64(t))?;
            Some((slot, encode(slot, f, &t)?))
        })
        .collect()
}

/// A record like a DNS-SD one, without addresses: `instance` = `ble-<address>`.
pub fn record(address: &str, flags: u8, slots: &BTreeMap<u8, Vec<u8>>) -> Record {
    let mut txt = BTreeMap::new();
    txt.insert("v".to_string(), VERSION.to_string());
    txt.insert("f".to_string(), format!("{flags:02x}"));
    for (slot, token) in slots {
        txt.insert(format!("t{slot}"), crate::store::b64(token));
    }
    Record { instance: format!("ble-{}", address.to_ascii_lowercase()), addrs: vec![], txt }
}

fn unwrap<'a>(v: &'a Value<'a>) -> &'a Value<'a> {
    match v {
        Value::Value(inner) => unwrap(inner),
        _ => v,
    }
}

/// The Luma entry of a Device1 `ServiceData` value (a{sv}, values ay).
pub fn service_data(v: &Value) -> Option<Vec<u8>> {
    let Value::Dict(d) = unwrap(v) else { return None };
    let (_, data) = d.iter().find(|(k, _)| matches!(unwrap(k), Value::Str(s) if s.as_str().eq_ignore_ascii_case(UUID)))?;
    let Value::Array(a) = unwrap(data) else { return None };
    a.iter().map(|x| if let Value::U8(b) = unwrap(x) { Some(*b) } else { None }).collect()
}

/// `/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF` -> `AA:BB:CC:DD:EE:FF`.
fn address_of(path: &str) -> Option<String> {
    Some(path.rsplit('/').next()?.strip_prefix("dev_")?.replace('_', ":"))
}

struct Advertisement {
    data: Vec<u8>,
}

#[interface(name = "org.bluez.LEAdvertisement1")]
impl Advertisement {
    fn release(&self) {}

    #[zbus(property, name = "Type")]
    fn kind(&self) -> String {
        "broadcast".into()
    }

    #[zbus(property)]
    fn service_data(&self) -> HashMap<String, OwnedValue> {
        let data = OwnedValue::try_from(Value::from(self.data.clone())).expect("byte array value");
        HashMap::from([(UUID.to_string(), data)])
    }
}

type Managed = HashMap<OwnedObjectPath, HashMap<String, HashMap<String, OwnedValue>>>;

pub struct Ble {
    conn: Connection,
    events: mpsc::UnboundedSender<Event>,
    adapter: Option<OwnedObjectPath>,
    /// (adapter, object path) of each registered advertisement.
    ads: Vec<(OwnedObjectPath, String)>,
    scan: Option<(OwnedObjectPath, tokio::task::JoinHandle<()>)>,
}

impl Ble {
    pub async fn new(events: mpsc::UnboundedSender<Event>) -> zbus::Result<Ble> {
        let conn = Connection::system().await?;
        let mut ble = Ble { conn, events, adapter: None, ads: vec![], scan: None };
        ble.adapter = ble.find_adapter().await;
        Ok(ble)
    }

    pub fn available(&self) -> bool {
        self.adapter.is_some()
    }

    pub fn advertising(&self) -> bool {
        !self.ads.is_empty()
    }

    pub fn scanning(&self) -> bool {
        self.scan.is_some()
    }

    async fn find_adapter(&self) -> Option<OwnedObjectPath> {
        let call = self.conn.call_method(Some(BLUEZ), "/", Some("org.freedesktop.DBus.ObjectManager"), "GetManagedObjects", &());
        let objects: Managed = tokio::time::timeout(TIMEOUT, call).await.ok()?.ok()?.body().deserialize().ok()?;
        let mut adapters: Vec<_> = objects
            .into_iter()
            .filter(|(_, i)| i.contains_key(ADV_MANAGER) && i.get(ADAPTER).and_then(|a| a.get("Powered")).and_then(|p| bool::try_from(p).ok()).unwrap_or(false))
            .map(|(p, _)| p)
            .collect();
        adapters.sort_by(|a, b| a.as_str().cmp(b.as_str()));
        adapters.into_iter().next()
    }

    async fn call<B>(&self, path: &str, iface: &str, method: &str, body: &B) -> zbus::Result<()>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        tokio::time::timeout(TIMEOUT, self.conn.call_method(Some(BLUEZ), path, Some(iface), method, body))
            .await
            .map_err(|_| zbus::Error::Failure(format!("BlueZ did not answer {method}")))?
            .map(|_| ())
    }

    /// Replace the advertisements with the slots of `advert` (none for `None`).
    pub async fn publish(&mut self, advert: Option<&Advert>) -> zbus::Result<()> {
        for (adapter, path) in std::mem::take(&mut self.ads) {
            let _ = self.call(adapter.as_str(), ADV_MANAGER, "UnregisterAdvertisement", &(ObjectPath::try_from(path.as_str())?,)).await;
            let _ = self.conn.object_server().remove::<Advertisement, _>(path.as_str()).await;
        }
        self.adapter = self.find_adapter().await;
        let (Some(adapter), Some(a)) = (self.adapter.clone(), advert) else { return Ok(()) };
        let mut first_err = None;
        for (slot, data) in payloads(a) {
            let path = format!("{PATH}/slot{slot}");
            self.conn.object_server().at(path.as_str(), Advertisement { data }).await?;
            let opts: HashMap<String, OwnedValue> = HashMap::new();
            match self.call(adapter.as_str(), ADV_MANAGER, "RegisterAdvertisement", &(ObjectPath::try_from(path.as_str())?, opts)).await {
                Ok(()) => self.ads.push((adapter.clone(), path)),
                Err(e) => {
                    let _ = self.conn.object_server().remove::<Advertisement, _>(path.as_str()).await;
                    first_err.get_or_insert(e);
                }
            }
        }
        first_err.map_or(Ok(()), Err)
    }

    pub async fn browse(&mut self, on: bool) -> zbus::Result<()> {
        if !on {
            if let Some((adapter, task)) = self.scan.take() {
                task.abort();
                let _ = self.call(adapter.as_str(), ADAPTER, "StopDiscovery", &()).await;
                let _ = self.call(adapter.as_str(), ADAPTER, "SetDiscoveryFilter", &(HashMap::<String, OwnedValue>::new(),)).await;
            }
            return Ok(());
        }
        if self.scan.is_some() {
            return Ok(());
        }
        self.adapter = self.find_adapter().await;
        let Some(adapter) = self.adapter.clone() else { return Ok(()) };
        let changed = MessageStream::for_match_rule(
            MatchRule::builder().msg_type(MsgType::Signal).sender(BLUEZ)?.interface("org.freedesktop.DBus.Properties")?.member("PropertiesChanged")?.arg(0, DEVICE)?.build(),
            &self.conn,
            None,
        )
        .await?;
        let objects = MessageStream::for_match_rule(
            MatchRule::builder().msg_type(MsgType::Signal).sender(BLUEZ)?.interface("org.freedesktop.DBus.ObjectManager")?.build(),
            &self.conn,
            None,
        )
        .await?;
        let filter: HashMap<String, OwnedValue> = HashMap::from([
            ("Transport".to_string(), OwnedValue::try_from(Value::from("le"))?),
            ("UUIDs".to_string(), OwnedValue::try_from(Value::from(vec![UUID.to_string()]))?),
            ("DuplicateData".to_string(), OwnedValue::from(true)),
        ]);
        self.call(adapter.as_str(), ADAPTER, "SetDiscoveryFilter", &(filter,)).await?;
        self.call(adapter.as_str(), ADAPTER, "StartDiscovery", &()).await?;
        let mut scanner = Scanner { prefix: format!("{}/", adapter.as_str()), events: self.events.clone(), seen: HashMap::new() };
        let call = self.conn.call_method(Some(BLUEZ), "/", Some("org.freedesktop.DBus.ObjectManager"), "GetManagedObjects", &());
        if let Ok(Ok(reply)) = tokio::time::timeout(TIMEOUT, call).await {
            if let Ok(objects) = reply.body().deserialize::<Managed>() {
                for (path, ifaces) in &objects {
                    if let Some(props) = ifaces.get(DEVICE) {
                        scanner.update(path.as_str(), props);
                    }
                }
            }
        }
        let task = tokio::spawn(scanner.run(changed, objects));
        self.scan = Some((adapter, task));
        Ok(())
    }
}

/// Per-device slot tokens of everything heard with Luma service data during one scan.
struct Scanner {
    prefix: String,
    events: mpsc::UnboundedSender<Event>,
    seen: HashMap<String, (u8, BTreeMap<u8, Vec<u8>>)>,
}

impl Scanner {
    fn update(&mut self, path: &str, props: &HashMap<String, OwnedValue>) {
        if !path.starts_with(&self.prefix) {
            return;
        }
        let Some((slot, flags, token)) = props.get("ServiceData").and_then(|v| service_data(v)).and_then(|d| decode(&d)) else { return };
        let Some(address) = address_of(path) else { return };
        let entry = self.seen.entry(path.to_string()).or_insert_with(|| (flags, BTreeMap::new()));
        if entry.0 == flags && entry.1.get(&slot) == Some(&token) {
            return;
        }
        entry.0 = flags;
        entry.1.insert(slot, token);
        let _ = self.events.send(Event::Found(record(&address, flags, &entry.1)));
    }

    fn removed(&mut self, path: &str) {
        if self.seen.remove(path).is_some() {
            if let Some(address) = address_of(path) {
                let _ = self.events.send(Event::Lost(format!("ble-{}", address.to_ascii_lowercase())));
            }
        }
    }

    async fn run(mut self, mut changed: MessageStream, mut objects: MessageStream) {
        loop {
            tokio::select! {
                Some(Ok(msg)) = changed.next() => {
                    let Some(path) = msg.header().path().map(|p| p.to_string()) else { continue };
                    if let Ok((_, props, _)) = msg.body().deserialize::<(String, HashMap<String, OwnedValue>, Vec<String>)>() {
                        self.update(&path, &props);
                    }
                }
                Some(Ok(msg)) = objects.next() => {
                    match msg.header().member().map(|m| m.as_str()) {
                        Some("InterfacesAdded") => {
                            if let Ok((path, ifaces)) = msg.body().deserialize::<(OwnedObjectPath, HashMap<String, HashMap<String, OwnedValue>>)>() {
                                if let Some(props) = ifaces.get(DEVICE) {
                                    self.update(path.as_str(), props);
                                }
                            }
                        }
                        Some("InterfacesRemoved") => {
                            if let Ok((path, ifaces)) = msg.body().deserialize::<(OwnedObjectPath, Vec<String>)>() {
                                if ifaces.iter().any(|i| i == DEVICE) {
                                    self.removed(path.as_str());
                                }
                            }
                        }
                        _ => {}
                    }
                }
                else => break,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::token;

    #[test]
    fn slots_round_trip_and_match() {
        let k = [7u8; 32];
        let t = 1_800_000_000;
        let tok = token::short(&k, token::epoch(t), 16);
        let mut txt = BTreeMap::new();
        txt.insert("v".to_string(), "1".to_string());
        txt.insert("t0".to_string(), crate::store::b64(&tok));
        txt.insert("t2".to_string(), crate::store::b64(&[9u8; 16]));
        txt.insert("f".to_string(), "65".to_string());
        let p = payloads(&Advert { instance: "x".into(), port: 1, txt });
        assert_eq!(p.iter().map(|(s, _)| *s).collect::<Vec<_>>(), vec![0, 2]);
        assert_eq!(p[0].1.len(), 10);
        assert_eq!(p[0].1[0], 0x10);
        assert_eq!(p[1].1[0], 0x12);
        let (slot, flags, short) = decode(&p[0].1).unwrap();
        assert_eq!((slot, flags), (0, 0x65));
        let rec = record("AA:BB:CC:DD:EE:FF", flags, &BTreeMap::from([(slot, short)]));
        assert_eq!(rec.instance, "ble-aa:bb:cc:dd:ee:ff");
        assert!(rec.addrs.is_empty());
        assert_eq!(rec.flags(), 0x65);
        assert!(rec.tokens().iter().any(|seen| token::matches(&k, seen, t)));
        assert!(decode(&[0x20, 0, 1, 2, 3, 4, 5, 6, 7, 8]).is_none());
        assert!(decode(&[0x13, 0, 1, 2, 3, 4, 5, 6, 7, 8]).is_none());
        assert!(decode(&[0x10, 0, 1]).is_none());
    }

    #[test]
    fn service_data_from_device_property() {
        let adv = Advertisement { data: vec![0x11, 3, 1, 2, 3, 4, 5, 6, 7, 8] };
        let sd = adv.service_data();
        let v = OwnedValue::try_from(Value::from(sd)).unwrap();
        assert_eq!(service_data(&v), Some(vec![0x11, 3, 1, 2, 3, 4, 5, 6, 7, 8]));
        let other: HashMap<String, OwnedValue> = HashMap::from([("0000fe2c-0000-1000-8000-00805f9b34fb".to_string(), OwnedValue::try_from(Value::from(vec![1u8])).unwrap())]);
        assert_eq!(service_data(&OwnedValue::try_from(Value::from(other)).unwrap()), None);
        assert_eq!(address_of("/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF").as_deref(), Some("AA:BB:CC:DD:EE:FF"));
        assert_eq!(adv.kind(), "broadcast");
    }

    #[test]
    fn scanner_merges_slots_and_reports_loss() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut s = Scanner { prefix: "/org/bluez/hci0/".into(), events: tx, seen: HashMap::new() };
        let path = "/org/bluez/hci0/dev_11_22_33_44_55_66";
        let props = |data: Vec<u8>| {
            let sd: HashMap<String, OwnedValue> = HashMap::from([(UUID.to_string(), OwnedValue::try_from(Value::from(data)).unwrap())]);
            HashMap::from([("ServiceData".to_string(), OwnedValue::try_from(Value::from(sd)).unwrap())])
        };
        s.update(path, &props(encode(0, 1, &[1; 8]).unwrap()));
        s.update(path, &props(encode(0, 1, &[1; 8]).unwrap()));
        s.update(path, &props(encode(1, 1, &[2; 8]).unwrap()));
        s.update("/org/bluez/hci1/dev_11_22_33_44_55_66", &props(encode(0, 1, &[3; 8]).unwrap()));
        let mut found = vec![];
        while let Ok(Event::Found(r)) = rx.try_recv() {
            found.push(r);
        }
        assert_eq!(found.len(), 2);
        assert_eq!(found[1].tokens().len(), 2);
        s.removed(path);
        assert!(matches!(rx.try_recv(), Ok(Event::Lost(i)) if i == "ble-11:22:33:44:55:66"));
    }
}
