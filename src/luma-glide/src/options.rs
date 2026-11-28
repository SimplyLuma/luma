// SPDX-License-Identifier: Apache-2.0
//! The person's two switches (Settings › Luma account › Sync › Keyboard and mouse), both on by default.
use std::sync::Mutex;

#[derive(Clone, Copy, serde::Serialize, serde::Deserialize)]
pub struct Options {
    /// "Use keyboard and mouse on your other devices"
    #[serde(default = "yes")]
    pub use_others: bool,
    /// "Let your other devices control this one"
    #[serde(default = "yes")]
    pub allow_control: bool,
}
fn yes() -> bool { true }
impl Default for Options { fn default() -> Self { Options { use_others: true, allow_control: true } } }

static CURRENT: Mutex<Option<Options>> = Mutex::new(None);

fn path() -> std::path::PathBuf { crate::peers::config_dir().join("options.json") }

pub fn get() -> Options {
    let mut cur = CURRENT.lock().unwrap();
    *cur.get_or_insert_with(|| std::fs::read_to_string(path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_default())
}

pub fn set(o: Options) {
    *CURRENT.lock().unwrap() = Some(o);
    let _ = std::fs::create_dir_all(crate::peers::config_dir());
    let _ = std::fs::write(path(), serde_json::to_string(&o).unwrap_or_default());
}
