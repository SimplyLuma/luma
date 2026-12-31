// SPDX-License-Identifier: Apache-2.0
//! An app with its own copy of the data, one for each Luma account: what one account's copy holds never reaches another.

use std::collections::{BTreeMap, HashMap};

use luma_sync::{OnConflict, Outcome, Put, Result, Store};

// [guide]
/// What the app keeps of one account. A real app has a file for each.
#[derive(Default)]
pub struct Copy {
    account: String,
    token: String,
    pub records: BTreeMap<String, (Vec<u8>, String)>, // name: value and version
    unsent: BTreeMap<String, Vec<u8>>,
}

pub struct App {
    saves: Store,
    pub copy: Copy,
    aside: HashMap<String, Copy>, // the other accounts'
}

impl App {
    /// Takes the copy of the account signed in now; another account's is put aside.
    fn open(&mut self) -> Result<()> {
        let Some(now) = self.saves.status()?.account else { return Ok(()) }; // no portal, or an older Luma
        if self.copy.account.is_empty() {
            self.copy.account = now; // made before anybody had signed in: theirs
        } else if self.copy.account != now {
            let next = self.aside.remove(&now).unwrap_or(Copy { account: now, ..Copy::default() });
            let last = std::mem::replace(&mut self.copy, next);
            self.aside.insert(last.account.clone(), last);
        }
        Ok(())
    }

    /// On start, on every `Changed` and `StatusChanged`, and after `AccountChanged`.
    pub fn fetch(&mut self) -> Result<()> {
        self.open()?;
        loop {
            let changes = self.saves.fetch_changes(&self.copy.token, 0)?;
            if changes.reset() {
                self.open()?;
                self.copy.token.clear();
                continue;
            }
            for r in changes.records {
                match r.version.is_empty() {
                    true => self.copy.records.remove(&r.name),
                    false => self.copy.records.insert(r.name, (r.value, r.version)),
                };
            }
            self.copy.token = changes.next_token; // and save the copy
            if !changes.more {
                return self.send();
            }
        }
    }

    /// The person changed something. It stays with this account's copy until Sync has it.
    pub fn save(&mut self, name: &str, value: &[u8]) -> Result<()> {
        self.copy.unsent.insert(name.to_owned(), value.to_vec());
        self.send()
    }

    fn send(&mut self) -> Result<()> {
        for (name, value) in self.copy.unsent.clone() {
            let base = self.copy.records.get(&name).map(|(_, version)| version.clone()).unwrap_or_default();
            let result =
                self.saves.put(&[Put { name: &name, value: &value, base: &base }], OnConflict::KeepBoth)?.remove(0);
            if result.outcome != Outcome::TooManySiblings {
                self.copy.unsent.remove(&name);
                self.copy.records.insert(name, (result.record.value, result.record.version));
            }
        }
        Ok(())
    }
}
// [/guide]

impl App {
    pub fn new(saves: Store) -> App {
        App { saves, copy: Copy::default(), aside: HashMap::new() }
    }
}

#[allow(dead_code)]
fn main() -> Result<()> {
    let mut app = App::new(Store::open("saves")?);
    app.fetch()?;
    app.save("slot1", b"level 3")?;
    println!("{} records", app.copy.records.len());
    Ok(())
}
