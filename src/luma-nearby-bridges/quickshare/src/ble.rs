// SPDX-License-Identifier: GPL-3.0-or-later
//! Quick Share BLE fast-init: while the bridge discovers, BlueZ broadcasts the
//! 0xFE2C service data that makes nearby Android phones show their Quick Share
//! receiver, the same advertisement rqs_lib's hdl/blea.rs makes through bluer.
//! Talks to BlueZ over the system bus with zbus; never powers the adapter on.

use std::collections::HashMap;
use std::time::Duration;

use zbus::zvariant::{OwnedObjectPath, OwnedValue, Value};
use zbus::{interface, Connection};

const SERVICE_UUID: &str = "0000fe2c-0000-1000-8000-00805f9b34fb";
// rqs_lib 378d8ae9 src/hdl/blea.rs SERVICE_DATA (docs/nearby/provenance/quickshare.md).
const SERVICE_DATA: [u8; 24] = [
    252, 18, 142, 1, 66, 0, 0, 0, 0, 0, 0, 0, 0, 0, 191, 45, 91, 160, 225, 216, 117, 36, 202, 0,
];
const PATH: &str = "/org/projectluma/Nearby1/quickshare/fastinit";
const ADV_MANAGER: &str = "org.bluez.LEAdvertisingManager1";
const TIMEOUT: Duration = Duration::from_secs(3);

struct Advertisement;

#[interface(name = "org.bluez.LEAdvertisement1")]
impl Advertisement {
    fn release(&self) {}

    #[zbus(property, name = "Type")]
    fn kind(&self) -> String {
        "broadcast".into()
    }

    #[zbus(property)]
    fn service_data(&self) -> HashMap<String, OwnedValue> {
        let data = OwnedValue::try_from(Value::from(SERVICE_DATA.to_vec())).expect("byte array value");
        HashMap::from([(SERVICE_UUID.to_string(), data)])
    }
}

/// A registered advertisement; `stop` unregisters it (dropping the connection also does).
pub struct FastInit {
    conn: Connection,
    adapter: OwnedObjectPath,
}

type Managed = HashMap<OwnedObjectPath, HashMap<String, HashMap<String, OwnedValue>>>;

async fn first_adapter(conn: &Connection) -> zbus::Result<Option<OwnedObjectPath>> {
    let reply = conn
        .call_method(Some("org.bluez"), "/", Some("org.freedesktop.DBus.ObjectManager"), "GetManagedObjects", &())
        .await?;
    let objects: Managed = reply.body().deserialize()?;
    let mut adapters: Vec<_> = objects
        .into_iter()
        .filter(|(_, ifaces)| {
            ifaces.contains_key(ADV_MANAGER)
                && ifaces
                    .get("org.bluez.Adapter1")
                    .and_then(|a| a.get("Powered"))
                    .and_then(|p| bool::try_from(p).ok())
                    .unwrap_or(false)
        })
        .map(|(p, _)| p)
        .collect();
    adapters.sort_by(|a, b| a.as_str().cmp(b.as_str()));
    Ok(adapters.into_iter().next())
}

impl FastInit {
    /// Ok(None) when there is no powered adapter that can advertise.
    pub async fn start() -> zbus::Result<Option<Self>> {
        tokio::time::timeout(TIMEOUT, Self::start_inner())
            .await
            .map_err(|_| zbus::Error::Failure("BlueZ did not answer".into()))?
    }

    async fn start_inner() -> zbus::Result<Option<Self>> {
        let conn = Connection::system().await?;
        let Some(adapter) = first_adapter(&conn).await? else { return Ok(None) };
        conn.object_server().at(PATH, Advertisement).await?;
        let opts: HashMap<String, OwnedValue> = HashMap::new();
        let path = zbus::zvariant::ObjectPath::try_from(PATH)?;
        conn.call_method(Some("org.bluez"), adapter.as_str(), Some(ADV_MANAGER), "RegisterAdvertisement", &(path, opts))
            .await?;
        Ok(Some(Self { conn, adapter }))
    }

    pub fn adapter(&self) -> &str {
        self.adapter.as_str()
    }

    pub async fn stop(self) {
        let path = zbus::zvariant::ObjectPath::try_from(PATH).expect("static path");
        let _ = tokio::time::timeout(
            TIMEOUT,
            self.conn.call_method(Some("org.bluez"), self.adapter.as_str(), Some(ADV_MANAGER), "UnregisterAdvertisement", &(path,)),
        )
        .await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn service_data_is_the_fast_init_frame() {
        let adv = Advertisement;
        let sd = adv.service_data();
        let v = sd.get(SERVICE_UUID).expect("0xFE2C entry");
        let bytes: Vec<u8> = v.try_clone().unwrap().try_into().unwrap();
        assert_eq!(bytes.len(), 24);
        assert_eq!(&bytes[..2], &[252, 18]);
        assert_eq!(adv.kind(), "broadcast");
    }
}
