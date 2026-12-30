// SPDX-License-Identifier: Apache-2.0
//! Turns `recipes/*.toml` into the `install` object of a catalogue phone.
//!
//! A recipe names its files; digests, sizes and addresses come from the files
//! of a release, so they can't be typed wrong.

use crate::sha256;
use luma_phone_install::recipe::{File, Recipe};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub phone: PhoneEntry,
    pub install: toml::Table,
    /// Name in the recipe -> file name in the release.
    pub files: BTreeMap<String, String>,
}

/// Enough of the catalogue's phone entry for a test catalogue. The published
/// one takes these from `device.toml` (tools/build-imager-catalog.py).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PhoneEntry {
    pub id: String,
    pub name: String,
    pub never_write: Vec<String>,
}

impl Source {
    pub fn read(text: &str) -> Result<Source, String> {
        toml::from_str(text).map_err(|e| e.to_string())
    }

    /// `base` is where the files will be, with a slash at its end. `{base}` in
    /// a list address stands for it. A list that is among the files is the
    /// oldest one installers may take: an old one is signed just as well.
    pub fn install(&self, base: &str, file: impl Fn(&str) -> Result<Vec<u8>, String>) -> Result<Recipe, String> {
        let mut files = BTreeMap::new();
        for (role, name) in &self.files {
            let data = file(name)?;
            files.insert(role.clone(), File { url: format!("{base}{name}"), sha256: sha256(&data), bytes: data.len() as u64 });
        }
        let mut v: Value = serde_json::to_value(&self.install).map_err(|e| e.to_string())?;
        v["files"] = serde_json::to_value(files).map_err(|e| e.to_string())?;
        for part in ["image", "kit", "boot"] {
            let Some(p) = v.get_mut(part) else { continue };
            let Some(name) = p["list"].as_str().map(|l| l.replace("{base}", "")) else { continue };
            let build = file(&name).ok().and_then(|d| serde_json::from_slice::<Value>(&d).ok()).map(|l| l["build"].clone());
            if let Some(build) = build.filter(|_| p.get("min_build").is_none()) {
                p["min_build"] = build;
            }
            p["list"] = p["list"].as_str().map(|l| l.replace("{base}", base)).into();
        }
        serde_json::from_value(v).map_err(|e| format!("{}: {e}", self.phone.id))
    }

    pub fn entry(&self, recipe: &Recipe, status: &str) -> Value {
        json!({
            "id": self.phone.id, "name": self.phone.name, "status": status,
            "never_write": self.phone.never_write, "install": recipe,
        })
    }
}

/// A catalogue with nothing but phones, for tests.
pub fn catalogue(generated_utc: &str, phones: Vec<Value>) -> Vec<u8> {
    let c = json!({ "schema": 1, "generated_utc": generated_utc, "phones": phones });
    serde_json::to_vec_pretty(&c).expect("json")
}
