// SPDX-License-Identifier: Apache-2.0
//! My devices from Luma Connect Sync (nearby.py in luma-connect-sync): offer this device's transport key and
//! "my devices" token key to the account's other devices, and treat exactly the keys in their current offers as
//! trust "mine". Renewed every five minutes (offers live ten) and whenever ConnectSync1 says the zone changed.
//! Without Connect Sync (signed out, not running) nothing is offered and the "mine" set is left as it was.

use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use serde::Deserialize;

use crate::core::Core;
use crate::store;
use crate::trust::{Peer, Trust};

const NAME: &str = "org.projectluma.ConnectSync1";
const PATH: &str = "/org/projectluma/ConnectSync1";
const RENEW: Duration = Duration::from_secs(300);

#[derive(Deserialize)]
struct Offer {
    device: String,
    name: String,
    #[serde(default)]
    class: String,
    key: String,
    token: String,
}

/// Peers from a NearbyPeers JSON reply; entries without a valid 32-byte key or token are dropped.
pub fn parse_peers(json: &str) -> Vec<Peer> {
    let offers: Vec<Offer> = serde_json::from_str(json).unwrap_or_default();
    offers
        .into_iter()
        .filter_map(|o| {
            let key = store::unb64_32(&o.key)?;
            let token = store::unb64_32(&o.token)?;
            Some(Peer {
                key: store::b64(&key),
                name: if o.name.is_empty() { o.device } else { o.name },
                trust: Trust::Mine,
                contact: String::new(),
                kind: o.class,
                token_keys: vec![store::b64(&token)],
                source: "connect-sync".into(),
            })
        })
        .collect()
}

async fn proxy(conn: &zbus::Connection) -> zbus::Result<zbus::Proxy<'static>> {
    zbus::Proxy::new(conn, NAME, PATH, NAME).await
}

async fn refresh(core: &Core, conn: &zbus::Connection) -> zbus::Result<()> {
    let p = proxy(conn).await?;
    let (public, token) = {
        let s = core.state.lock().await;
        (s.keys.public(), s.keys.mine_token)
    };
    let _status: String = p.call("PublishNearbyOffer", &(core.port() as u32, public.to_vec(), token.to_vec())).await?;
    let json: String = p.call("NearbyPeers", &()).await?;
    core.set_mine(parse_peers(&json)).await.map_err(|e| zbus::Error::Failure(e.to_string()))
}

/// Runs for the life of the service.
pub async fn run(core: Arc<Core>, conn: zbus::Connection) {
    let mut changed = match proxy(&conn).await {
        Ok(p) => p.receive_signal("NearbyPeersChanged").await.ok(),
        Err(_) => None,
    };
    let mut tick = tokio::time::interval(RENEW);
    loop {
        match changed.as_mut() {
            Some(stream) => tokio::select! {
                _ = tick.tick() => {}
                _ = stream.next() => {}
            },
            None => {
                tick.tick().await;
            }
        }
        if let Err(e) = refresh(&core, &conn).await {
            if !matches!(&e, zbus::Error::MethodError(n, _, _) if n.as_str() == "org.freedesktop.DBus.Error.ServiceUnknown") {
                eprintln!("luma-nearbyd: Connect Sync: {e}");
            }
        }
    }
}

/// Withdraw this device's offer when the service stops.
pub async fn withdraw(conn: &zbus::Connection) {
    if let Ok(p) = proxy(conn).await {
        let _: zbus::Result<()> = p.call("WithdrawNearbyOffer", &()).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn peers_from_offers() {
        let k = store::b64(&[7u8; 32]);
        let t = store::b64(&[9u8; 32]);
        let json = format!(r#"[{{"device":"d1","name":"Dell","class":"computer","key":"{k}","token":"{t}","port":1}},
            {{"device":"d2","name":"","key":"short","token":"{t}"}}]"#);
        let peers = parse_peers(&json);
        assert_eq!(peers.len(), 1);
        assert_eq!((peers[0].trust, peers[0].source.as_str(), peers[0].name.as_str()), (Trust::Mine, "connect-sync", "Dell"));
        assert_eq!(peers[0].token_keys(), vec![[9u8; 32]]);
        assert!(parse_peers("not json").is_empty());
    }
}
