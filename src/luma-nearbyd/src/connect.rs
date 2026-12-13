// SPDX-License-Identifier: Apache-2.0
//! My devices from Luma Connect Sync (nearby.py in luma-connect-sync): offer this device's transport key and
//! "my devices" token key to the account's other devices, and treat exactly the keys in their current offers as
//! trust "mine". Renewed every five minutes (offers live ten), whenever ConnectSync1 says the zone changed and when
//! its service comes up. The set is the signed-in account's only: signed out, or signed in anew, it is emptied
//! (Core::set_sign_in). On StateChanged too: a device that ListDevices no longer names was removed from the account
//! (Core::keep_members); one that only has no offer was not. Whatever says nothing about the sign-in (service not
//! running, offline, busy) leaves it as it was.

use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;

use futures_util::{Stream, StreamExt};
use serde::Deserialize;

use crate::core::Core;
use crate::store;
use crate::trust::{Peer, Trust};

const NAME: &str = "org.projectluma.ConnectSync1";
const PATH: &str = "/org/projectluma/ConnectSync1";
const SIGNED_OUT: &str = "org.projectluma.ConnectSync1.Error.SignedOut";
const RENEW: Duration = Duration::from_secs(300);

/// What GetState says about the sign-in.
#[derive(Deserialize)]
struct SyncState {
    this_device: String,
    attention: Option<Attention>,
}

#[derive(Deserialize)]
struct Attention {
    reason: String,
}

/// The sign-in in a GetState reply: this device's id in the account, "" when signed out. The Hub drops a device that
/// signed out or was removed ("revoked"); a service that still runs for it says so. An error when it can't be told.
fn sign_in(reply: zbus::Result<String>) -> zbus::Result<String> {
    let json = match reply {
        Err(zbus::Error::MethodError(name, _, _)) if name.as_str() == SIGNED_OUT => return Ok(String::new()),
        reply => reply?,
    };
    match serde_json::from_str::<SyncState>(&json) {
        Ok(s) if s.attention.as_ref().is_some_and(|a| a.reason == "revoked") => Ok(String::new()),
        Ok(s) if !s.this_device.is_empty() => Ok(s.this_device),
        _ => Err(zbus::Error::Failure("GetState names no device".into())),
    }
}

/// The account's devices in a ListDevices reply; None when it doesn't say: an error, or a list this device isn't a
/// member in (an empty one).
fn devices(reply: zbus::Result<String>) -> Option<HashSet<String>> {
    #[derive(Deserialize)]
    struct Listed {
        device: String,
        state: String,
        #[serde(default)]
        this_device: bool,
    }
    let list: Vec<Listed> = serde_json::from_str(&reply.ok()?).ok()?;
    let members = || list.iter().filter(|d| d.state == "member");
    members().any(|d| d.this_device).then(|| members().map(|d| d.device.clone()).collect())
}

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
                name: if o.name.is_empty() { o.device.clone() } else { o.name },
                trust: Trust::Mine,
                contact: String::new(),
                kind: o.class,
                token_keys: vec![store::b64(&token)],
                source: "connect-sync".into(),
                device: o.device,
            })
        })
        .collect()
}

async fn proxy(conn: &zbus::Connection) -> zbus::Result<zbus::Proxy<'static>> {
    zbus::Proxy::new(conn, NAME, PATH, NAME).await
}

/// The sign-in and the account's devices, then (`offers`, or at another sign-in) this device's offer and the others'.
async fn refresh(core: &Core, conn: &zbus::Connection, offers: bool) -> zbus::Result<()> {
    let p = proxy(conn).await?;
    let sign_in = sign_in(p.call("GetState", &()).await)?;
    let same = core.state.lock().await.keys.mine_for.as_ref() == Some(&sign_in);
    if let Err(e) = core.set_sign_in(&sign_in).await {
        eprintln!("luma-nearbyd: keeping the change of sign-in: {e}");
    }
    if sign_in.is_empty() {
        return Ok(());
    }
    if let Some(members) = devices(p.call("ListDevices", &()).await) {
        core.keep_members(&members).await.map_err(|e| zbus::Error::Failure(e.to_string()))?;
    }
    if same && !offers {
        return Ok(());
    }
    let (public, token) = {
        let s = core.state.lock().await;
        (s.keys.public(), s.keys.mine_token)
    };
    let _status: String = p.call("PublishNearbyOffer", &(core.port() as u32, public.to_vec(), token.to_vec())).await?;
    let json: String = p.call("NearbyPeers", &()).await?;
    core.set_mine(parse_peers(&json)).await.map_err(|e| zbus::Error::Failure(e.to_string()))
}

async fn next<S: Stream + Unpin>(stream: &mut Option<S>) -> S::Item {
    match stream {
        Some(s) => match s.next().await {
            Some(item) => item,
            None => std::future::pending().await,
        },
        None => std::future::pending().await,
    }
}

/// Runs for the life of the service.
pub async fn run(core: Arc<Core>, conn: zbus::Connection) {
    let (mut changed, mut state, mut owner) = match proxy(&conn).await {
        Ok(p) => (p.receive_signal("NearbyPeersChanged").await.ok(), p.receive_signal("StateChanged").await.ok(), p.receive_owner_changed().await.ok()),
        Err(_) => (None, None, None),
    };
    let mut tick = tokio::time::interval(RENEW);
    loop {
        let offers = tokio::select! {
            _ = tick.tick() => true,
            _ = next(&mut changed) => true,
            _ = next(&mut state) => false,
            owner = next(&mut owner) => if owner.is_some() { true } else { continue },
        };
        // A call can wait a minute for the Hub; the end of a sign-in or a removal (StateChanged) can't wait for the call.
        let mut offers = offers;
        let done = loop {
            tokio::select! {
                biased;
                _ = next(&mut state) => offers = true,
                done = refresh(&core, &conn, offers) => break done,
            }
        };
        if let Err(e) = done {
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
    fn sign_in_from_get_state() {
        let ok = |json: &str| sign_in(Ok(json.into()));
        assert_eq!(ok(r#"{"state": "off", "this_device": "d1", "member": false, "attention": null}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "quota", "used": 1}}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "revoked"}}"#).unwrap(), "");
        assert!(ok(r#"{"this_device": ""}"#).is_err());
        assert!(ok("not json").is_err());
        assert!(sign_in(Err(zbus::Error::Failure("busy".into()))).is_err());
    }

    #[test]
    fn members_from_list_devices() {
        let list = |json: &str| devices(Ok(json.into()));
        let two = r#"[{"device":"me","state":"member","this_device":true},{"device":"tv","state":"member"},{"device":"new","state":"pending"}]"#;
        assert_eq!(list(two).unwrap(), ["me", "tv"].map(String::from).into());
        assert!(list("[]").is_none() && list("{}").is_none());
        assert!(list(r#"[{"device":"tv","state":"member"}]"#).is_none(), "a list without this device says nothing");
        assert!(devices(Err(zbus::Error::Failure("offline".into()))).is_none());
    }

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
