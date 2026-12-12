// SPDX-License-Identifier: Apache-2.0
//! Versions and what a write, a delete and a resolve make of them: the service's `apps_api/model.py`.

use std::collections::{BTreeMap, BTreeSet};

use crate::types::MAX_VERSIONS;

pub(super) type Ids = BTreeSet<String>;
pub(super) type Assets = BTreeMap<String, Asset>;

#[derive(Clone)]
pub(super) struct Asset {
    pub id: String,
    pub size: u64,
    /// The device that holds the bytes of an on-demand asset; `None`: an inline one.
    pub holder: Option<usize>,
}

/// One version. The fake has one clock that never stands still, so the time orders versions, and the id two that
/// resolved the same one.
#[derive(Clone)]
pub(super) struct Version {
    pub id: String,
    pub value: Vec<u8>,
    pub writer: usize,
    pub time: i64,
    pub assets: Assets,
    /// The versions this one replaces.
    pub replaces: Ids,
    pub resolver: Option<usize>,
}

#[derive(Clone)]
pub(super) enum Op {
    Put(Vec<Version>),
    /// `replaces`: every version besides `base` that the delete was made over.
    Delete {
        base: String,
        replaces: Ids,
    },
}

/// A record's write that hasn't left.
pub(super) struct Pending {
    pub op: Op,
    /// Written while the app was suspended or revoked: it doesn't leave.
    pub local: bool,
    /// Some write in it was answered `Queued`: the app hears when it leaves.
    pub queued: bool,
}

impl Pending {
    pub fn versions(&self) -> &[Version] {
        match &self.op {
            Op::Put(versions) => versions,
            Op::Delete { .. } => &[],
        }
    }
}

/// A record on one device: what the service has, and what hasn't left.
#[derive(Default)]
pub(super) struct Row {
    pub hub: Vec<Version>,
    pub pending: Option<Pending>,
    pub flags: u32,
    pub seq: u64,
}

impl Row {
    /// The versions the app sees.
    pub fn view(&self) -> Vec<Version> {
        match &self.pending {
            None => self.hub.clone(),
            Some(Pending { op: Op::Put(new), .. }) => merge(&self.hub, new),
            Some(_) => vec![],
        }
    }

    pub fn unsent(&self) -> &[Version] {
        self.pending.as_ref().map_or(&[], Pending::versions)
    }

    /// What a write over `base` replaces besides it, when `base` never left or is a delete that hasn't.
    pub fn inherited(&self, base: &str) -> Ids {
        match self.pending.as_ref().map(|p| &p.op) {
            Some(Op::Put(versions)) => {
                versions.iter().find(|v| v.id == base).map(|v| v.replaces.clone()).unwrap_or_default()
            }
            Some(Op::Delete { base, replaces }) => {
                replaces.iter().chain([base]).filter(|id| !id.is_empty()).cloned().collect()
            }
            None => Ids::new(),
        }
    }

    /// Every asset some version here names.
    pub fn asset_ids(&self) -> Ids {
        self.hub.iter().chain(self.unsent()).flat_map(|v| v.assets.values()).map(|a| a.id.clone()).collect()
    }
}

/// Both sets of versions, without any that some version replaces.
pub(super) fn merge(hub: &[Version], new: &[Version]) -> Vec<Version> {
    let by_id: BTreeMap<&str, &Version> = hub.iter().chain(new).map(|v| (v.id.as_str(), v)).collect();
    let gone: BTreeSet<&String> = by_id.values().flat_map(|v| &v.replaces).collect();
    by_id.values().filter(|v| !gone.contains(&v.id)).map(|v| (*v).clone()).collect()
}

pub(super) fn current(versions: &[Version]) -> Option<&Version> {
    versions.iter().max_by(|a, b| (a.time, &a.id).cmp(&(b.time, &b.id)))
}

/// The other versions, newest first.
pub(super) fn siblings(versions: &[Version]) -> Vec<&Version> {
    let mut all: Vec<&Version> = versions.iter().collect();
    all.sort_by(|a, b| (b.time, &b.id).cmp(&(a.time, &a.id)));
    all.into_iter().skip(1).collect()
}

pub(super) fn ids(versions: &[Version]) -> BTreeSet<&str> {
    versions.iter().map(|v| v.id.as_str()).collect()
}

pub(super) fn sibling_ids(versions: &[Version]) -> BTreeSet<&str> {
    siblings(versions).into_iter().map(|v| v.id.as_str()).collect()
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Decision {
    Saved,
    KeptBoth,
    Conflict,
    TooMany,
}

/// A write of `new` over `base`, against the versions this device sees.
pub(super) fn decide_put(view: &[Version], base: &str, new: &mut Version, fail: bool) -> Decision {
    let over_current = current(view).map_or("", |v| &v.id) == base;
    if !over_current && fail {
        return Decision::Conflict;
    }
    if view.iter().any(|v| v.id == base) {
        new.replaces.insert(base.to_owned());
    }
    match merge(view, std::slice::from_ref(new)).len() {
        n if n > MAX_VERSIONS => Decision::TooMany,
        _ if over_current => Decision::Saved,
        _ => Decision::KeptBoth,
    }
}
