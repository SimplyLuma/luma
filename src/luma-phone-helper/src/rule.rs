// SPDX-License-Identifier: Apache-2.0
//! Does Luma work with an Android nobody has written down yet?
//!
//! Two questions, two answers. That it is the maker's own and unchanged says
//! its signature ([`crate::avb`]). That Luma's drivers get along with it can
//! only be guessed, from how little differs from a version that is known:
//! `rule.json` says which files may differ at all and what must stay the same
//! inside them. Everything else is refused, before anything is erased.

use crate::android::{Copy, Version, Wifi};
use crate::{is_sha256, sha256};
use ext4_view::Ext4;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::Path;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rule {
    /// SHA-256 of the maker's key for this phone, as AVB stores it.
    pub key: String,
    /// How the fingerprint starts: the released product, not a beta.
    pub product: String,
    /// How the build number starts. Monthly releases keep it, a larger one
    /// (every three months) gets another.
    pub branch: String,
    /// The date in the build number, `261205`: from here on...
    pub from: u32,
    /// ...and before this one.
    pub until: u32,
    /// The fingerprint of the known version it is compared with.
    pub like: String,
    /// Builds known not to work.
    #[serde(default)]
    pub bad: Vec<String>,
    /// The files that may differ, and how far.
    pub may_change: BTreeMap<String, Change>,
    pub modem: Modem,
}

#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct Change {
    pub same_size: bool,
    /// Parts of the file that stay as they are.
    pub same: Vec<Part>,
    /// Words that must be in it: names Luma's drivers look for, the chip, the
    /// branch of the firmware.
    pub contains: Vec<String>,
    /// SHA-256 of the file with every run of digits replaced by `0`: a table in
    /// which only numbers change.
    pub shape: Option<String>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Part {
    pub at: usize,
    pub length: usize,
    pub sha256: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Modem {
    /// `g5400c-`; the number at the end of the name lies between these two.
    pub name: String,
    pub from: u64,
    pub until: u64,
    pub hardware_config: String,
    pub sections: Vec<Section>,
}

/// A section of `modem.bin`: name, offset, load address, size.
type Section = (String, u32, u32, u32);

/// The number behind the last `-` or the start of a name.
fn last_number(name: &str) -> Option<u64> {
    name.rsplit('-').next()?.parse().ok()
}

impl Rule {
    pub fn load(config: &Path) -> Result<Option<Rule>, String> {
        let path = config.join("rule.json");
        if !path.exists() {
            return Ok(None);
        }
        let rule: Rule = serde_json::from_slice(&std::fs::read(&path).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
        let digests = rule.may_change.values().flat_map(|c| c.same.iter().map(|p| &p.sha256).chain(&c.shape));
        let limited = |c: &Change| !c.same.is_empty() || !c.contains.is_empty() || c.shape.is_some();
        if !digests.chain([&rule.key, &rule.modem.hardware_config]).all(|d| is_sha256(d))
            || !rule.may_change.values().all(limited)
            || rule.product.is_empty()
            || rule.branch.is_empty()
            || rule.from >= rule.until
            || rule.modem.sections.is_empty()
        {
            return Err("rule.json".into());
        }
        Ok(Some(rule))
    }

    /// Is a build with this fingerprint one the rule is about?
    pub fn covers(&self, fingerprint: &str) -> bool {
        // google/tokay/tokay:17/CP4A.261205.008.B2/16937301:user/release-keys
        let Some(rest) = fingerprint.strip_prefix(&self.product) else { return false };
        let mut parts = rest.split('/');
        let (Some(id), Some(number), Some("release-keys"), None) = (parts.next(), parts.next(), parts.next(), parts.next())
        else {
            return false;
        };
        let Some(date) = id.strip_prefix(&self.branch).and_then(|r| r.split('.').next()) else { return false };
        let date = Some(date).filter(|d| d.len() == 6 && d.bytes().all(|b| b.is_ascii_digit())).and_then(|d| d.parse().ok());
        number.ends_with(":user")
            && date.is_some_and(|d: u32| (self.from..self.until).contains(&d))
            && !self.bad.iter().any(|b| b == fingerprint || b == id)
    }

    fn same(&self, known: &Copy, data: &[u8]) -> Result<(), String> {
        if sha256(data) == known.sha256 {
            return Ok(());
        }
        let Some(may) = self.may_change.get(&known.from) else { return Err("it isn't the known one".into()) };
        let near = known.size / 10;
        if data.len() as u64 != known.size && (may.same_size || (data.len() as u64).abs_diff(known.size) > near) {
            return Err(format!("{} bytes instead of {}", data.len(), known.size));
        }
        for part in &may.same {
            let own = part.at.checked_add(part.length).and_then(|end| data.get(part.at..end));
            if own.is_none_or(|own| sha256(own) != part.sha256) {
                return Err(format!("the part at {:#x} changed", part.at));
            }
        }
        for word in &may.contains {
            if !contains(data, word.as_bytes()) {
                return Err(format!("no {word:?} in it"));
            }
        }
        match &may.shape {
            Some(shape) if sha256(&shape_of(data)) != *shape => Err("more than its numbers changed".into()),
            _ => Ok(()),
        }
    }

    /// Compare the files of this Android with the known version's. Returns the
    /// list for this one.
    pub fn compare(&self, fingerprint: &str, known: &Version, vendor: &Ext4) -> Result<Version, String> {
        let one = |f: &Copy| -> Result<Copy, String> {
            let path = format!("/{}", f.from);
            let size = vendor.metadata(path.as_str()).map_err(|e| format!("{}: {e}", f.from))?.len();
            if size > 2 * f.size {
                return Err(format!("{}: {size} bytes instead of {}", f.from, f.size));
            }
            let data = vendor.read(path.as_str()).map_err(|e| format!("{}: {e}", f.from))?;
            self.same(f, &data).map_err(|e| format!("{}: {e}", f.from))?;
            Ok(Copy { from: f.from.clone(), to: f.to.clone(), size, sha256: sha256(&data) })
        };
        Ok(Version {
            fingerprint: fingerprint.into(),
            bootloader: String::new(),
            modem: String::new(),
            files: known.files.iter().map(one).collect::<Result<_, _>>()?,
            wifi: known
                .wifi
                .iter()
                .map(|w| Ok(Wifi { driver: w.driver.clone(), files: w.files.iter().map(one).collect::<Result<_, String>>()? }))
                .collect::<Result<_, String>>()?,
        })
    }

    /// The modem software, which stays where it is: its name, the table of its
    /// sections and the description of this phone's radio parts.
    pub fn modem(&self, name: &str, hardware_config: &[u8], head: &[u8]) -> Result<(), String> {
        let m = &self.modem;
        if !name.starts_with(&m.name) || last_number(name).is_none_or(|n| !(m.from..m.until).contains(&n)) {
            return Err(format!("{name} is another line"));
        }
        if sha256(hardware_config) != m.hardware_config {
            return Err("its hardware_config.json isn't the known one".into());
        }
        if sections(head) != m.sections {
            return Err(format!("its sections differ: {:x?}", sections(head)));
        }
        Ok(())
    }
}

/// The table at the start of `modem.bin`: 32 bytes for each section.
fn sections(head: &[u8]) -> Vec<Section> {
    let word = |e: &[u8], at: usize| u32::from_le_bytes([e[at], e[at + 1], e[at + 2], e[at + 3]]);
    head.as_chunks::<32>()
        .0
        .iter()
        .map_while(|e| {
            let name: String = e[..12].iter().take_while(|b| **b != 0).map(|b| *b as char).collect();
            (!name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'))
                .then(|| (name, word(e, 12), word(e, 16), word(e, 20)))
        })
        .collect()
}

fn contains(data: &[u8], word: &[u8]) -> bool {
    !word.is_empty() && data.len() >= word.len() && {
        let (first, rest) = (word[0], &data[..data.len() - word.len() + 1]);
        let mut at = 0;
        while let Some(n) = rest[at..].iter().position(|b| *b == first) {
            if data[at + n..].starts_with(word) {
                return true;
            }
            at += n + 1;
        }
        false
    }
}

fn shape_of(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    let mut digits = false;
    for b in data {
        if !b.is_ascii_digit() {
            out.push(*b);
        } else if !digits {
            out.push(b'0');
        }
        digits = b.is_ascii_digit();
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rule() -> Rule {
        Rule::load(Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/phones/tokay"))).unwrap().unwrap()
    }

    #[test]
    fn only_later_monthly_releases_of_the_same_line() {
        let r = rule();
        let build = |id: &str| format!("google/tokay/tokay:17/{id}/17000000:user/release-keys");
        for good in ["CP4A.261205.008.B2", "CP4A.261205.010", "CP4A.270105.003.A1", "CP4A.270205.001"] {
            assert!(r.covers(&build(good)), "{good}");
        }
        for bad in [
            "CP4A.261204.001",
            "CP4A.270305.001",
            "CP5A.270105.001",
            "CP41.270105.001",
            "CP4A.2701.001",
            "CP4A.+70105.1",
            "CP4A.",
            "",
        ] {
            assert!(!r.covers(&build(bad)), "{bad}");
        }
        for bad in [
            "google/tokay_beta/tokay:17/CP4A.270105.003/1:user/release-keys",
            "google/caiman/caiman:17/CP4A.270105.003/1:user/release-keys",
            "google/tokay/tokay:18/CP4A.270105.003/1:user/release-keys",
            "google/tokay/tokay:17/CP4A.270105.003/1:userdebug/release-keys",
            "google/tokay/tokay:17/CP4A.270105.003/1:user/test-keys",
            "google/tokay/tokay:17/CP4A.270105.003",
        ] {
            assert!(!r.covers(bad), "{bad}");
        }
        let mut r = r;
        r.bad.push("CP4A.270105.003.A1".into());
        assert!(!r.covers(&build("CP4A.270105.003.A1")) && r.covers(&build("CP4A.270105.004")));
    }

    #[test]
    fn a_file_may_differ_only_where_the_rule_says_so() {
        let data = b"HEAD version=27.10.1121.57.26 name_a\0 name_b\0 tail, tail, tail, tail".to_vec();
        let known = Copy { from: "x".into(), to: "x".into(), size: data.len() as u64, sha256: sha256(&data) };
        let mut r = rule();
        let change = |f: &dyn Fn(&mut Vec<u8>)| {
            let mut d = data.clone();
            f(&mut d);
            d
        };
        let newer = change(&|d| d[28] = b'9');
        assert!(r.same(&known, &data).is_ok());
        assert!(r.same(&known, &newer).is_err(), "not on the list");
        r.may_change.insert(
            "x".into(),
            Change {
                same_size: false,
                same: vec![Part { at: 0, length: 5, sha256: sha256(b"HEAD ") }],
                contains: vec!["version=27.10.1121.".into(), "name_b".into()],
                shape: None,
            },
        );
        assert!(r.same(&known, &newer).is_ok());
        assert!(r.same(&known, &change(&|d| d.push(1))).is_ok());
        for worse in [
            change(&|d| d[0] = b'h'),
            change(&|d| d[16] = b'2'),
            change(&|d| d[43] = b'c'),
            change(&|d| d.truncate(20)),
            change(&|d| d.extend([0; 40])),
            Vec::new(),
        ] {
            assert!(r.same(&known, &worse).is_err(), "{}", String::from_utf8_lossy(&worse));
        }
        r.may_change.insert("x".into(), Change { shape: Some(sha256(&shape_of(&data))), ..Change::default() });
        assert!(r.same(&known, &newer).is_ok());
        assert!(r.same(&known, &change(&|d| d[0] = b'h')).is_err());
    }

    #[test]
    fn the_modem_is_compared_by_its_table() {
        let r = rule();
        let table = |change: &dyn Fn(&mut Vec<Section>)| {
            let mut s = r.modem.sections.clone();
            change(&mut s);
            let mut out = Vec::new();
            for (name, offset, load, size) in s {
                let mut e = [0u8; 32];
                e[..name.len()].copy_from_slice(name.as_bytes());
                for (i, v) in [offset, load, size, 0x1234_5678].into_iter().enumerate() {
                    e[12 + 4 * i..16 + 4 * i].copy_from_slice(&v.to_le_bytes());
                }
                out.extend(e);
            }
            out.resize(1024, 0);
            out
        };
        assert_eq!(sections(&table(&|_| ())), r.modem.sections);
        assert_ne!(sections(&table(&|s| s[2].2 += 4096)), r.modem.sections);
        assert_ne!(sections(&table(&|s| drop(s.pop()))), r.modem.sections);
        assert!(sections(&[]).is_empty() && sections(&[0xff; 64]).is_empty());
        assert!(r.modem("g5400c-270101-270102-B-99999999", &[], &[]).unwrap_err().contains("another line"));
        assert!(r.modem("g5300c-260818-261007-B-16536938", &[], &[]).is_err());
    }
}
