// SPDX-License-Identifier: Apache-2.0
//! Places where the test can stop the world. Only in builds with `--features faults`; nothing otherwise.
//! `LUMA_FAULT=N:DIR`: the Nth place reached makes `DIR/here` and waits until the test has taken it away; every place
//! is counted in `DIR/count`.
#[cfg(not(feature = "faults"))]
#[inline(always)]
pub fn point(_: &str) {}

#[cfg(feature = "faults")]
pub fn point(what: &str) {
    use std::sync::{atomic::{AtomicU64, Ordering}, OnceLock};
    static SET: OnceLock<Option<(u64, std::path::PathBuf)>> = OnceLock::new();
    static N: AtomicU64 = AtomicU64::new(0);
    let Some((at, dir)) = SET.get_or_init(|| { let v = std::env::var("LUMA_FAULT").ok()?; let (n, d) = v.split_once(':')?; Some((n.parse().ok()?, d.into())) }) else { return };
    let n = N.fetch_add(1, Ordering::SeqCst) + 1;
    if *at == 0 { let _ = std::fs::write(dir.join("count"), n.to_string()); }
    if n == *at {
        let here = dir.join("here");
        let _ = std::fs::write(dir.join("new"), what).and_then(|_| std::fs::rename(dir.join("new"), &here));
        while here.exists() { std::thread::sleep(std::time::Duration::from_millis(2)); }
    }
}
