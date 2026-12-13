// SPDX-License-Identifier: Apache-2.0
//! Whose device this is and which others are in the same account, as org.projectluma.ConnectSync1 says. An answer
//! that doesn't say (the service restarting, offline, a busy or odd Hub) changes nothing anywhere it is used.
use std::collections::HashSet;

const SYNC: &str = "org.projectluma.ConnectSync1";
const PATH: &str = "/org/projectluma/ConnectSync1";

/// ConnectSync1's answer to a method without arguments that returns a string.
pub async fn ask(bus: &zbus::Connection, method: &str) -> zbus::Result<String> {
    bus.call_method(Some(SYNC), PATH, Some(SYNC), method, &()).await?.body().deserialize()
}

/// The sign-in in a GetState reply: this device's id in the account, "" when signed out or removed from the account
/// ("revoked"; the service may still run for it). An error when the reply doesn't say.
pub fn sign_in(reply: zbus::Result<String>) -> zbus::Result<String> {
    #[derive(serde::Deserialize)]
    struct State { this_device: String, attention: Option<Attention> }
    #[derive(serde::Deserialize)]
    struct Attention { reason: String }
    let json = match reply {
        Err(zbus::Error::MethodError(name, _, _)) if name.as_str() == "org.projectluma.ConnectSync1.Error.SignedOut" => return Ok(String::new()),
        reply => reply?,
    };
    match serde_json::from_str::<State>(&json) {
        Ok(s) if s.attention.as_ref().is_some_and(|a| a.reason == "revoked") => Ok(String::new()),
        Ok(s) if !s.this_device.is_empty() => Ok(s.this_device),
        _ => Err(zbus::Error::Failure("GetState names no device".into())),
    }
}

/// The account's devices in a ListDevices reply; None when it doesn't say: an error, or a list this device isn't a
/// member in (an empty one).
pub fn devices(reply: zbus::Result<String>) -> Option<HashSet<String>> {
    #[derive(serde::Deserialize)]
    struct D { device: String, state: String, #[serde(default)] this_device: bool }
    let list: Vec<D> = serde_json::from_str(&reply.ok()?).ok()?;
    let members = || list.iter().filter(|d| d.state == "member");
    members().any(|d| d.this_device).then(|| members().map(|d| d.device.clone()).collect())
}

/// The devices this one has seen in its account. One of them missing from the list was removed; a missing offer says
/// nothing (offers expire). A device that was never in the account (peers.json) is never called removed.
#[derive(Default)]
pub struct Seen(HashSet<String>);

impl Seen {
    /// Every device seen before that isn't in the account now.
    pub fn gone(&mut self, now: &HashSet<String>) -> HashSet<String> {
        self.0.extend(now.iter().cloned());
        self.0.difference(now).cloned().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sign_in_from_get_state() {
        let ok = |json: &str| sign_in(Ok(json.into()));
        assert_eq!(ok(r#"{"state": "off", "this_device": "d1", "attention": null}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "quota", "used": 1}}"#).unwrap(), "d1");
        assert_eq!(ok(r#"{"this_device": "d1", "attention": {"reason": "revoked"}}"#).unwrap(), "");
        assert!(ok(r#"{"this_device": ""}"#).is_err());
        assert!(ok("not json").is_err());
        assert!(sign_in(Err(zbus::Error::Failure("busy".into()))).is_err());
    }

    #[test]
    fn removed_only_when_the_account_says_so() {
        let set = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<HashSet<_>>();
        let list = |json: &str| devices(Ok(json.into()));
        let both = list(r#"[{"device":"me","state":"member","this_device":true},{"device":"tv","state":"member"},{"device":"new","state":"pending"}]"#).unwrap();
        assert_eq!(both, set(&["me", "tv"]));
        assert!(list("[]").is_none() && list("{}").is_none());
        assert!(list(r#"[{"device":"tv","state":"member"}]"#).is_none(), "a list without this device says nothing");
        assert!(devices(Err(zbus::Error::Failure("offline".into()))).is_none());
        let mut seen = Seen::default();
        assert!(seen.gone(&both).is_empty());
        assert_eq!(seen.gone(&set(&["me"])), set(&["tv"]));
        assert!(seen.gone(&both).is_empty(), "it joined again");
    }
}
