// SPDX-License-Identifier: Apache-2.0
//! Which devices left the account, from org.projectluma.ConnectSync1's ListDevices (the same rule as luma-hop's
//! account.rs). An answer that doesn't say (the service restarting, offline, a busy or odd Hub) removes nothing.
use std::collections::HashSet;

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
/// nothing (offers expire).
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
