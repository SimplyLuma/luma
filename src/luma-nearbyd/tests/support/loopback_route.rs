// SPDX-License-Identifier: Apache-2.0
//! A test route plug-in (docs/beam/routes.md): one screen, probes, casts that go active, approvals through
//! RouteHost. Used by tests/beam.rs; never packaged.

use std::collections::HashMap;

use futures_util::StreamExt;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{OwnedValue, Str, Value};

type Dict = HashMap<String, OwnedValue>;
const PATH: &str = "/org/projectluma/Beam1/Route";

fn ov<'a, T: Into<Value<'a>>>(v: T) -> OwnedValue {
    OwnedValue::try_from(v.into()).unwrap()
}

fn screen() -> Dict {
    let mut d = Dict::new();
    d.insert("endpoint_id".into(), ov("ep-1"));
    d.insert("name".into(), ov("Loopback Screen"));
    d.insert("kind".into(), ov("tv"));
    d.insert("identifiers".into(), ov(vec!["uuid:loopback-1", "nearby:nd-forged"]));
    d.insert("addresses".into(), ov(vec!["192.0.2.77"]));
    d.insert("modes_hint".into(), ov(vec!["media"]));
    d
}

struct Route {
    conn: zbus::Connection,
}

#[zbus::interface(name = "org.projectluma.Beam1.Route")]
impl Route {
    #[zbus(property)]
    fn version(&self) -> u32 {
        1
    }
    #[zbus(property)]
    fn available(&self) -> bool {
        true
    }
    #[zbus(property)]
    fn unavailable_reason(&self) -> String {
        String::new()
    }
    async fn start_discovery(&self, _options: Dict, #[zbus(signal_emitter)] e: SignalEmitter<'_>) {
        let _ = Route::screens_changed(&e, vec![screen()], vec![]).await;
    }
    fn stop_discovery(&self) {}
    fn get_screens(&self) -> Vec<Dict> {
        vec![screen()]
    }
    fn probe(&self, _endpoint_id: String, _options: Dict) -> Dict {
        let mut d = Dict::new();
        d.insert("modes".into(), ov(vec!["mirror", "media"]));
        d.insert("ready".into(), ov(true));
        d.insert("audio".into(), ov(true));
        d.insert("latency".into(), ov("low"));
        d.insert("pairing".into(), ov("none"));
        d
    }
    fn start(&self, _endpoint_id: String, mode: String, _options: Dict) -> zbus::fdo::Result<String> {
        let id = format!("cast-{mode}");
        let conn = self.conn.clone();
        let cast = id.clone();
        tokio::spawn(async move {
            let e = SignalEmitter::new(&conn, PATH).unwrap();
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
            let _ = Route::cast_changed(&e, &cast, "starting", Dict::new()).await;
            let mut stats = Dict::new();
            stats.insert("fps".into(), ov(60.0f64));
            let mut d = Dict::new();
            d.insert("stats".into(), ov(Value::from(stats.iter().map(|(k, v)| (Str::from(k.as_str()), Value::from(v.try_clone().unwrap()))).collect::<HashMap<_, _>>())));
            let _ = Route::cast_changed(&e, &cast, "active", d).await;
        });
        Ok(id)
    }
    fn control(&self, _cast_id: String, _action: String, _arguments: Dict) {}
    async fn stop(&self, cast_id: String, reason: String, #[zbus(signal_emitter)] e: SignalEmitter<'_>) {
        let mut d = Dict::new();
        d.insert("reason".into(), ov(reason.as_str()));
        let _ = Route::cast_changed(&e, &cast_id, "ended", d).await;
    }
    fn forget(&self, _endpoint_id: String) {}
    fn set_receiver_settings(&self, _settings: Dict) {}
    #[zbus(signal)]
    async fn screens_changed(e: &SignalEmitter<'_>, added_or_changed: Vec<Dict>, removed_ids: Vec<String>) -> zbus::Result<()>;
    #[zbus(signal)]
    async fn cast_changed(e: &SignalEmitter<'_>, cast_id: &str, state: &str, details: Dict) -> zbus::Result<()>;
}

struct Test {
    conn: zbus::Connection,
}

#[zbus::interface(name = "org.projectluma.Test.Loopback")]
impl Test {
    /// Ask the host for approval and return its decision.
    async fn ask(&self) -> zbus::fdo::Result<String> {
        let host = zbus::Proxy::new(&self.conn, "org.projectluma.Beam1", "/org/projectluma/Beam1/RouteHost", "org.projectluma.Beam1.RouteHost").await?;
        let mut decided = host.receive_signal("ApprovalDecided").await?;
        let mut req = Dict::new();
        req.insert("sender_name".into(), ov("Phone"));
        req.insert("mode".into(), ov("media"));
        let (id,): (String,) = host.call("RequestApproval", &(req,)).await?;
        while let Some(m) = decided.next().await {
            let (rid, decision): (String, String) = m.body().deserialize()?;
            if rid == id {
                return Ok(decision);
            }
        }
        Err(zbus::fdo::Error::Failed("no decision".into()))
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let conn = zbus::Connection::session().await.expect("session bus");
    conn.object_server().at(PATH, Route { conn: conn.clone() }).await.unwrap();
    conn.object_server().at("/test", Test { conn: conn.clone() }).await.unwrap();
    conn.request_name("org.projectluma.Beam1.Route.loopback").await.unwrap();
    std::future::pending::<()>().await;
}
