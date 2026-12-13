// SPDX-License-Identifier: Apache-2.0
//! This device's keys in the Secret Service (oo7), migrated from keys.json.
//!
//! The session's default collection holds one item with the keys JSON. On first start with a
//! Secret Service the keys move there from keys.json (written, read back, then the file is
//! removed). Without a reachable, unlocked collection the daemon keeps using keys.json and
//! tries again next start; it never prompts.

use std::collections::HashMap;
use std::path::Path;
use std::time::Duration;

use crate::keys::{Keys, KEYS_FILE};

const LABEL: &str = "Nearby device keys";
const TIMEOUT: Duration = Duration::from_secs(5);

/// One item per state directory, so test daemons with their own XDG_STATE_HOME keep their own keys.
fn attributes(dir: &str) -> HashMap<&str, &str> {
    HashMap::from([("application", "luma-nearbyd"), ("kind", "device-keys"), ("version", "1"), ("dir", dir)])
}

/// Where the keys JSON can live besides keys.json.
pub trait SecretBackend {
    async fn find(&self) -> Result<Option<Vec<u8>>, String>;
    async fn store(&self, secret: &[u8]) -> Result<(), String>;
}

pub struct SecretService(oo7::dbus::Collection, String);

impl SecretService {
    /// The default collection, if the Secret Service answers and the collection is unlocked.
    pub async fn connect(dir: &Path) -> Result<SecretService, String> {
        let open = async {
            let service = oo7::dbus::Service::new().await.map_err(|e| e.to_string())?;
            // with_alias, not default_collection: that one creates the collection when there is none, and
            // creating it asks the person for a new keyring password (a dialog at every automatic sign-in).
            let collection = service
                .with_alias(oo7::dbus::Service::DEFAULT_COLLECTION)
                .await
                .map_err(|e| e.to_string())?
                .ok_or_else(|| "no default collection".to_string())?;
            if collection.is_locked().await.map_err(|e| e.to_string())? {
                return Err("default collection is locked".to_string());
            }
            Ok(SecretService(collection, dir.display().to_string()))
        };
        tokio::time::timeout(TIMEOUT, open).await.map_err(|_| "Secret Service timed out".to_string())?
    }
}

impl SecretBackend for SecretService {
    async fn find(&self) -> Result<Option<Vec<u8>>, String> {
        let find = async {
            let items = self.0.search_items(&attributes(&self.1)).await.map_err(|e| e.to_string())?;
            match items.first() {
                Some(item) => Ok(Some(item.secret().await.map_err(|e| e.to_string())?.as_bytes().to_vec())),
                None => Ok(None),
            }
        };
        tokio::time::timeout(TIMEOUT, find).await.map_err(|_| "Secret Service timed out".to_string())?
    }

    async fn store(&self, secret: &[u8]) -> Result<(), String> {
        let attrs = attributes(&self.1);
        let store = self.0.create_item(LABEL, &attrs, oo7::Secret::blob(secret), true, None);
        tokio::time::timeout(TIMEOUT, store)
            .await
            .map_err(|_| "Secret Service timed out".to_string())?
            .map(|_| ())
            .map_err(|e| e.to_string())
    }
}

/// Where the keys came from, for the log.
#[derive(Debug, PartialEq, Eq)]
pub enum Source {
    SecretService,
    Migrated,
    Created,
    File(String),
}

/// Keep changed keys where `load` found them: the Secret Service (`secret`), else keys.json.
pub async fn save(keys: &Keys, dir: &Path, secret: bool) -> Result<(), String> {
    if secret {
        SecretService::connect(dir).await?.store(&keys.to_json()).await
    } else {
        keys.save(dir).map_err(|e| e.to_string())
    }
}

/// The keys from `backend`, moving or creating them there; keys.json when the backend fails.
pub async fn load<B: SecretBackend>(backend: Option<&B>, dir: &Path) -> std::io::Result<(Keys, Source)> {
    let Some(backend) = backend else {
        return Keys::load_or_create(dir).map(|k| (k, Source::File("no Secret Service".into())));
    };
    let file = dir.join(KEYS_FILE);
    match backend.find().await {
        Ok(Some(bytes)) => {
            let keys = Keys::from_json(&bytes)?;
            // A keys.json left by an interrupted migration holds the same keys; drop it.
            if let Ok(Some(old)) = Keys::from_file(dir) {
                if old.to_json() == keys.to_json() {
                    let _ = std::fs::remove_file(&file);
                }
            }
            Ok((keys, Source::SecretService))
        }
        Ok(None) => {
            let (keys, migrated) = match Keys::from_file(dir)? {
                Some(keys) => (keys, true),
                None => (Keys::generate(), false),
            };
            let json = keys.to_json();
            let stored = async {
                backend.store(&json).await?;
                match backend.find().await? {
                    Some(back) if back == json => Ok(()),
                    _ => Err("read-back differs".to_string()),
                }
            };
            match stored.await {
                Ok(()) => {
                    if migrated {
                        std::fs::remove_file(&file)?;
                        Ok((keys, Source::Migrated))
                    } else {
                        Ok((keys, Source::Created))
                    }
                }
                Err(e) => {
                    if !migrated {
                        keys.save(dir)?;
                    }
                    Ok((keys, Source::File(e)))
                }
            }
        }
        Err(e) => Keys::load_or_create(dir).map(|k| (k, Source::File(e))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    #[derive(Default)]
    struct Fake {
        item: Mutex<Option<Vec<u8>>>,
        broken: bool,
    }

    impl SecretBackend for Fake {
        async fn find(&self) -> Result<Option<Vec<u8>>, String> {
            if self.broken {
                return Err("unavailable".into());
            }
            Ok(self.item.lock().unwrap().clone())
        }
        async fn store(&self, secret: &[u8]) -> Result<(), String> {
            *self.item.lock().unwrap() = Some(secret.to_vec());
            Ok(())
        }
    }

    fn tmp(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("nearby-secret-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[tokio::test]
    async fn migrates_keys_json_then_reads_the_secret() {
        let dir = tmp("migrate");
        let original = Keys::load_or_create(&dir).unwrap();
        let fake = Fake::default();
        let (keys, source) = load(Some(&fake), &dir).await.unwrap();
        assert_eq!(source, Source::Migrated);
        assert_eq!(keys.public(), original.public());
        assert!(!dir.join(KEYS_FILE).exists());
        let (again, source) = load(Some(&fake), &dir).await.unwrap();
        assert_eq!(source, Source::SecretService);
        assert_eq!(again.public(), original.public());
        assert_eq!(again.contacts_token, original.contacts_token);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn creates_in_the_secret_service_without_a_file() {
        let dir = tmp("create");
        let fake = Fake::default();
        let (keys, source) = load(Some(&fake), &dir).await.unwrap();
        assert_eq!(source, Source::Created);
        assert!(!dir.join(KEYS_FILE).exists());
        assert_eq!(Keys::from_json(&fake.item.lock().unwrap().clone().unwrap()).unwrap().public(), keys.public());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn keeps_the_file_when_the_service_fails() {
        let dir = tmp("broken");
        let original = Keys::load_or_create(&dir).unwrap();
        let fake = Fake { broken: true, ..Default::default() };
        let (keys, source) = load(Some(&fake), &dir).await.unwrap();
        assert!(matches!(source, Source::File(_)));
        assert_eq!(keys.public(), original.public());
        assert!(dir.join(KEYS_FILE).exists());
        let none: Option<&Fake> = None;
        let (keys, _) = load(none, &dir).await.unwrap();
        assert_eq!(keys.public(), original.public());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn drops_a_leftover_file_with_the_same_keys() {
        let dir = tmp("leftover");
        let original = Keys::load_or_create(&dir).unwrap();
        let fake = Fake { item: Mutex::new(Some(original.to_json())), broken: false };
        let (_, source) = load(Some(&fake), &dir).await.unwrap();
        assert_eq!(source, Source::SecretService);
        assert!(!dir.join(KEYS_FILE).exists());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
