// SPDX-License-Identifier: MPL-2.0
//! The system bus as the guards use it: calls that never start a service and always end, and signals.
use serde::de::DeserializeOwned;
use std::time::Duration;
use zbus::proxy::{Builder, CacheProperties, MethodFlags};
use zbus::zvariant::{DynamicType, OwnedValue, Type};
use zbus::{MatchRule, MessageStream, Proxy};

pub const PROPERTIES: &str = "org.freedesktop.DBus.Properties";
/// Signals waiting while a call is answered. A full queue would hold up the answer as well.
const QUEUE: usize = 4096;

/// A service: its name, an object and an interface on it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Target<'a> { pub name: &'a str, pub path: &'a str, pub interface: &'a str }

#[derive(Clone)]
pub struct Bus(pub zbus::Connection);

impl Bus {
    pub async fn system() -> zbus::Result<Bus> { Ok(Bus(zbus::Connection::system().await?)) }

    pub async fn call<B, R>(&self, to: Target<'_>, method: &str, body: &B, seconds: u64, start: bool) -> zbus::Result<R>
    where B: serde::Serialize + DynamicType, R: DeserializeOwned + Type {
        let call = async {
            let proxy: Proxy = Builder::new(&self.0).destination(to.name)?.path(to.path)?.interface(to.interface)?
                .cache_properties(CacheProperties::No).build().await?;
            let flags = if start { Default::default() } else { MethodFlags::NoAutoStart.into() };
            proxy.call_with_flags::<_, _, R>(method, flags, body).await?
                .ok_or_else(|| zbus::Error::Failure("no answer".into()))
        };
        tokio::time::timeout(Duration::from_secs(seconds), call).await
            .unwrap_or_else(|_| Err(zbus::Error::Failure(format!("{} didn't answer {method}", to.name))))
    }

    pub async fn get<T>(&self, of: Target<'_>, property: &str) -> zbus::Result<T>
    where T: TryFrom<OwnedValue>, zbus::Error: From<T::Error> {
        let value: OwnedValue = self.call(Target { interface: PROPERTIES, ..of }, "Get", &(of.interface, property), 5, false).await?;
        Ok(value.try_into()?)
    }

    pub async fn signals(&self, rule: MatchRule<'static>) -> zbus::Result<MessageStream> {
        MessageStream::for_match_rule(rule, &self.0, Some(QUEUE)).await
    }

    pub async fn has_owner(&self, name: &str) -> bool {
        let bus = Target { name: "org.freedesktop.DBus", path: "/org/freedesktop/DBus", interface: "org.freedesktop.DBus" };
        self.call(bus, "NameHasOwner", &(name,), 5, false).await.unwrap_or(false)
    }
}
