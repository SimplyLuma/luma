// SPDX-License-Identifier: Apache-2.0
//! The recipe for one phone: `phones[].install` in Imager's signed catalogue.
//!
//! [`Recipe::admit`] checks it against the fixed list in [`crate::family`] and
//! turns it into a [`Plan`]. Only a plan can be carried out.

use crate::chunks::is_sha256;
use crate::family::{BATTERY_FLOOR, Family, FirstStart, HelperStart, Slot, Target, Unlock, Writable};
use crate::signed::Signed;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const VERSION: u64 = 1;

#[derive(Clone, Debug, Deserialize)]
pub struct Catalogue {
    pub schema: u32,
    /// `YYYY-MM-DDTHH:MM:SSZ`, so it sorts as text.
    pub generated_utc: String,
    pub phones: Vec<Phone>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Phone {
    pub id: String,
    pub name: String,
    pub status: String,
    #[serde(default)]
    pub never_write: Vec<String>,
    /// Kept as it is: a newer version must be recognised, not misread.
    #[serde(default)]
    pub install: Option<serde_json::Value>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum State {
    /// Written down, not tried. The installer refuses it.
    Draft,
    /// Complete, but no real phone has been installed with it yet. Refused
    /// unless a developer asks for it, in the native program only.
    Testing,
    Ready,
}

/// Which recipes run.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Allow {
    /// Only finished ones, on phones the catalogue calls available.
    #[default]
    Ready,
    #[cfg(feature = "developer")]
    Testing,
    #[cfg(feature = "testing")]
    Drafts,
}

impl Allow {
    fn runs(self, state: State, status: &str) -> bool {
        match self {
            Allow::Ready => state == State::Ready && status == "available",
            #[cfg(feature = "developer")]
            Allow::Testing => state != State::Draft,
            #[cfg(feature = "testing")]
            Allow::Drafts => true,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Recipe {
    pub version: u64,
    pub state: State,
    pub family: String,
    /// The bootloader's answer to `getvar product`.
    pub product: String,
    pub needs: Needs,
    pub unlock: Vec<Unlock>,
    pub helper: Helper,
    pub target: Target,
    /// Luma itself, the same for every phone.
    pub image: Image,
    /// This phone's own packages.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kit: Option<Image>,
    /// Luma's boot image in pieces, for phones where Luma writes it itself. The
    /// same image as `first_start_file`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub boot: Option<Image>,
    /// Partitions the helper holds in memory before the erase and puts back.
    #[serde(default)]
    pub save: Vec<String>,
    /// What the computer writes once the helper is done, in this order.
    #[serde(default)]
    pub write: Vec<Write>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub activate: Option<Slot>,
    pub first_start: FirstStart,
    /// The file for `first_start = "memory"`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_start_file: Option<String>,
    pub files: BTreeMap<String, File>,
    pub words: Words,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Needs {
    /// The Android versions the helper knows.
    pub releases: Vec<Release>,
    /// Later stable ones, which the helper takes when the maker's signature
    /// vouches for them and they differ little enough from a known one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub later: Option<Later>,
    /// Releases found not to work, whatever else is said about them.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub bad: Vec<Release>,
    pub battery: u8,
}

/// One of the maker's releases. Each brings its own bootloader and radio, and
/// those two can be asked before the unlock erases anything.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Release {
    /// As the helper says it: version and build, `17 CP41.260814.003.B1`.
    pub android: String,
    /// `version-bootloader` and `version-baseband`. Only a draft may lack them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bootloader: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub radio: Option<String>,
}

/// The versions after the newest listed one, as far as they can be recognised:
/// by the date in Android's build number, and before the unlock by the numbers
/// at the end of the bootloader's and the radio's. The helper has the same rule
/// (`rule.json`) and looks at the files themselves.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Later {
    /// `17 CP4A.`: the line of monthly releases; the date follows.
    pub android: Range,
    /// `ripcurrentpro-17.0-`
    pub bootloader: Range,
    /// `g5400c-`
    pub radio: Range,
}

/// Names that start the same way and carry a number from `from` up to, not
/// including, `until`.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Range {
    pub starts: String,
    pub from: u64,
    pub until: u64,
}

impl Range {
    fn has(&self, number: Option<&str>) -> bool {
        number
            .filter(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|n| n.parse().ok())
            .is_some_and(|n: u64| (self.from..self.until).contains(&n))
    }

    fn sound(&self) -> bool {
        self.starts.trim().len() > 3 && self.from < self.until
    }
}

impl Later {
    fn android(&self, has: &str) -> bool {
        self.android.has(has.strip_prefix(&self.android.starts).and_then(|r| r.split('.').next()))
    }

    fn pair(&self, bootloader: &str, radio: &str) -> bool {
        let last = |r: &Range, name: &str| r.has(name.strip_prefix(&r.starts).and_then(|n| n.rsplit('-').next()));
        last(&self.bootloader, bootloader) && last(&self.radio, radio)
    }
}

impl Needs {
    pub fn knows_android(&self, has: &str) -> bool {
        if self.bad.iter().any(|r| r.android == has) {
            return false;
        }
        if self.later.as_ref().is_some_and(|l| l.android(has)) {
            return true;
        }
        // A draft without the pair names only how the version starts.
        self.releases.iter().any(|r| r.android == has || (r.bootloader.is_none() && has.starts_with(&r.android)))
    }

    /// The bootloader and the radio of one and the same release, or of a later one.
    pub fn knows_pair(&self, bootloader: &str, radio: &str) -> bool {
        self.lists_pair(bootloader, radio) || self.later.as_ref().is_some_and(|l| l.pair(bootloader, radio)) && !self.is_bad(bootloader, radio)
    }

    fn is_bad(&self, bootloader: &str, radio: &str) -> bool {
        self.bad.iter().any(|r| r.bootloader.as_deref() == Some(bootloader) && r.radio.as_deref() == Some(radio))
    }

    /// Of a release that is listed by name.
    pub fn lists_pair(&self, bootloader: &str, radio: &str) -> bool {
        self.releases.iter().any(|r| {
            r.bootloader.as_ref().is_none_or(|b| b == bootloader) && r.radio.as_ref().is_none_or(|b| b == radio)
        })
    }

    /// Nothing to compare: a draft.
    pub fn no_pairs(&self) -> bool {
        self.releases.iter().any(|r| r.bootloader.is_none() || r.radio.is_none())
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Helper {
    pub start: HelperStart,
    pub file: String,
    /// Only for `start = "partition"`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub partition: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Image {
    pub id: String,
    /// The signed chunk list; its signature is at the same address + `.minisig`.
    pub list: String,
    /// Older builds are refused.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub min_build: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Write {
    pub partition: String,
    pub file: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct File {
    pub url: String,
    pub sha256: String,
    pub bytes: u64,
}

/// What only this phone's owner manual knows.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Words {
    /// How to get to the Fastboot screen.
    pub fastboot: String,
    /// How to switch on "OEM unlocking" in Android.
    pub allow_unlock: String,
    /// What to press when the phone asks about unlocking.
    pub confirm_unlock: String,
    /// The maker's own way back to Android.
    pub back_to_android: String,
}

/// A recipe that passed: every name is on the fixed list.
#[derive(Debug)]
pub struct Plan {
    pub phone_id: String,
    pub name: String,
    pub recipe: Recipe,
    pub family: &'static Family,
    pub writes: Vec<(Writable, File)>,
    pub helper_file: File,
    pub helper_partition: Option<Writable>,
    pub first_start_file: Option<File>,
    pub battery: u8,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum NoPlan {
    /// The bootloader's name isn't in the catalogue or in the fixed list.
    Unknown,
    /// Known, but switched off.
    NotYet(String),
    /// Made for a newer installer.
    TooNew(String),
    /// Asks for something the fixed list doesn't allow.
    Unsafe(String),
}

impl Catalogue {
    pub fn read(doc: &Signed) -> Result<Catalogue, String> {
        let c: Catalogue = serde_json::from_slice(doc.bytes()).map_err(|e| format!("catalogue: {e}"))?;
        if c.schema != 1 {
            return Err(format!("catalogue schema {}", c.schema));
        }
        Ok(c)
    }

    /// The plan for a phone whose bootloader calls itself `product`.
    pub fn plan(&self, product: &str, allow: Allow) -> Result<Plan, NoPlan> {
        let family = Family::of(product).ok_or(NoPlan::Unknown)?;
        let named = |v: &serde_json::Value| v.get("product").and_then(|p| p.as_str()) == Some(product);
        let mut found = self.phones.iter().filter(|p| p.install.as_ref().is_some_and(named));
        let phone = found.next().ok_or(NoPlan::Unknown)?;
        if found.next().is_some() {
            return Err(NoPlan::Unsafe(format!("two recipes for {product}")));
        }
        let raw = phone.install.clone().expect("filtered");
        if raw.get("version").and_then(|v| v.as_u64()) != Some(VERSION) {
            return Err(NoPlan::TooNew(phone.name.clone()));
        }
        let recipe: Recipe = serde_json::from_value(raw).map_err(|e| NoPlan::Unsafe(format!("recipe: {e}")))?;
        if !allow.runs(recipe.state, &phone.status) {
            return Err(NoPlan::NotYet(phone.name.clone()));
        }
        recipe.admit(family, phone).map_err(NoPlan::Unsafe)
    }
}

impl Recipe {
    fn admit(self, family: &'static Family, phone: &Phone) -> Result<Plan, String> {
        let r = &self;
        let no = |m: String| Err(format!("recipe for {}: {m}", phone.id));
        if r.family != family.id {
            return no(format!("{} is not a {}", r.product, r.family));
        }
        if !family.targets.contains(&r.target) {
            return no(format!("Luma may not go to {}", r.target.name()));
        }
        if !family.helper_start.contains(&r.helper.start) {
            return no("the helper may not be started that way".into());
        }
        if r.first_start != family.first_start {
            return no("Luma may not be started that way the first time".into());
        }
        if let Some(u) = r.unlock.iter().find(|u| !family.unlock.contains(u)) {
            return no(format!("unlock {u:?}"));
        }
        if r.unlock.first() != Some(&Unlock::Flashing) {
            return no("no unlock step".into());
        }
        if let Some(s) = r.activate.filter(|s| !family.set_active.contains(s)) {
            return no(format!("slot {} may not be made active", s.letter()));
        }
        if let Some(p) = family.must_save.iter().find(|p| !r.save.iter().any(|s| s == *p)) {
            return no(format!("{p} must be saved first"));
        }
        let writable = |name: &str| -> Result<Writable, String> {
            if phone.never_write.iter().any(|n| n == name) {
                return Err(format!("recipe for {}: {name} is on this phone's own never list", phone.id));
            }
            family.writable(name).ok_or_else(|| format!("recipe for {}: {name} may not be written", phone.id))
        };
        let file = |name: &str| -> Result<File, String> {
            let f = r.files.get(name).ok_or_else(|| format!("recipe for {}: no file {name}", phone.id))?;
            if !is_sha256(&f.sha256) || f.bytes == 0 || f.bytes > 256 << 20 || !is_url(&f.url) {
                return Err(format!("recipe for {}: file {name} has no digest, size or address", phone.id));
            }
            Ok(f.clone())
        };
        let mut writes = Vec::new();
        for w in &r.write {
            writes.push((writable(&w.partition)?, file(&w.file)?));
        }
        let helper_partition = match (r.helper.start, &r.helper.partition) {
            (HelperStart::Memory, None) => None,
            (HelperStart::Partition, Some(p)) => {
                let p = writable(p)?;
                if r.activate.is_none() || !writes.iter().any(|(w, _)| *w == p) {
                    return no("the helper would stay in the boot partition".into());
                }
                Some(p)
            }
            _ => return no("helper partition".into()),
        };
        let first_start_file = match (r.first_start, &r.first_start_file) {
            (FirstStart::Restart, None) => None,
            (FirstStart::Memory, Some(f)) => Some(file(f)?),
            _ => return no("first start file".into()),
        };
        if r.boot.is_some() != family.first_start_reports {
            return no("boot image in pieces".into());
        }
        for i in [Some(&r.image), r.kit.as_ref(), r.boot.as_ref()].into_iter().flatten() {
            if !is_url(&i.list) || i.id.is_empty() {
                return no("image list address".into());
            }
        }
        let empty = |r: &Release| [Some(&r.android), r.bootloader.as_ref(), r.radio.as_ref()].into_iter().flatten().any(|v| v.trim().is_empty());
        if r.needs.releases.is_empty() || r.needs.releases.iter().any(empty) {
            return no("no Android version".into());
        }
        if r.state != State::Draft && r.needs.no_pairs() {
            return no("an Android version without its bootloader and radio".into());
        }
        if r.needs.later.as_ref().is_some_and(|l| ![&l.android, &l.bootloader, &l.radio].into_iter().all(Range::sound)) {
            return no("the range of later Android versions".into());
        }
        let w = &r.words;
        if [&w.fastboot, &w.allow_unlock, &w.confirm_unlock].iter().any(|t| t.trim().is_empty()) || !is_url(&w.back_to_android) {
            return no("words are missing".into());
        }
        Ok(Plan {
            phone_id: phone.id.clone(),
            name: phone.name.clone(),
            family,
            writes,
            helper_file: file(&r.helper.file)?,
            helper_partition,
            first_start_file,
            battery: r.needs.battery.clamp(BATTERY_FLOOR, 100),
            recipe: self,
        })
    }
}

fn is_url(u: &str) -> bool {
    let local = cfg!(feature = "testing") && (u.starts_with("http://localhost:") || u.starts_with("http://127.0.0.1:"));
    (u.starts_with("https://") || local) && !u.contains(|c: char| c.is_whitespace() || c.is_control())
}
