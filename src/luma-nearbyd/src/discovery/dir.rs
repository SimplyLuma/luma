// SPDX-License-Identifier: Apache-2.0
//! Record files in a shared directory, standing in for DNS-SD when two daemons run on one host.

use std::collections::{BTreeMap, HashSet};
use std::path::PathBuf;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tokio::sync::mpsc;

use super::{Advert, Event, Record};

#[derive(Serialize, Deserialize)]
struct File {
    instance: String,
    port: u16,
    txt: BTreeMap<String, String>,
    /// Bring-up across machines: a record copied from another host names that host (default 127.0.0.1).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    host: Option<std::net::IpAddr>,
}

pub struct Dir {
    path: PathBuf,
    events: mpsc::UnboundedSender<Event>,
    mine: Option<String>,
    browser: Option<tokio::task::JoinHandle<()>>,
}

impl Dir {
    pub fn new(path: PathBuf, events: mpsc::UnboundedSender<Event>) -> Dir {
        let _ = std::fs::create_dir_all(&path);
        Dir { path, events, mine: None, browser: None }
    }

    pub fn publish(&mut self, advert: Option<&Advert>) -> std::io::Result<()> {
        if let Some(old) = self.mine.take() {
            let _ = std::fs::remove_file(self.path.join(format!("{old}.json")));
        }
        if let Some(a) = advert {
            let file = File { instance: a.instance.clone(), port: a.port, txt: a.txt.clone(), host: None };
            let tmp = self.path.join(format!(".{}.tmp", a.instance));
            std::fs::write(&tmp, serde_json::to_vec(&file)?)?;
            std::fs::rename(tmp, self.path.join(format!("{}.json", a.instance)))?;
            self.mine = Some(a.instance.clone());
        }
        Ok(())
    }

    pub fn browse(&mut self, on: bool) {
        if !on {
            if let Some(b) = self.browser.take() {
                b.abort();
            }
            return;
        }
        if self.browser.is_some() {
            return;
        }
        let path = self.path.clone();
        let events = self.events.clone();
        self.browser = Some(tokio::spawn(async move {
            let mut seen: HashSet<String> = HashSet::new();
            loop {
                let mut now = HashSet::new();
                if let Ok(entries) = std::fs::read_dir(&path) {
                    for e in entries.flatten() {
                        let name = e.file_name().to_string_lossy().to_string();
                        if !name.ends_with(".json") || name.starts_with('.') {
                            continue;
                        }
                        let Ok(bytes) = std::fs::read(e.path()) else { continue };
                        let Ok(f) = serde_json::from_slice::<File>(&bytes) else { continue };
                        now.insert(f.instance.clone());
                        if !seen.contains(&f.instance) {
                            let addrs = vec![std::net::SocketAddr::new(f.host.unwrap_or(std::net::Ipv4Addr::LOCALHOST.into()), f.port)];
                            let _ = events.send(Event::Found(Record { instance: f.instance, addrs, txt: f.txt }));
                        }
                    }
                }
                for gone in seen.difference(&now) {
                    let _ = events.send(Event::Lost(gone.clone()));
                }
                seen = now;
                tokio::time::sleep(Duration::from_millis(300)).await;
            }
        }));
    }
}

impl Drop for Dir {
    fn drop(&mut self) {
        let _ = self.publish(None);
    }
}
