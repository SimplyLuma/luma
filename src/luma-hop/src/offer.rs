// SPDX-License-Identifier: Apache-2.0
//! Keep this device's Hop offer current in Connect Sync's hop zone while it listens. An offer expires OFFER_TTL after
//! it was written, and the other devices then drop this one from Hop: it is offered again every RENEW, and SETTLE
//! after this device's addresses change so they dial where it is now (Connect Sync writes it only when it says
//! something new or is past half its life). Same rhythm as luma-glide's connect_task.
use std::future::Future;
use std::time::Duration;

use tokio::sync::mpsc;
use tokio::time::{Instant, MissedTickBehavior};

/// Connect Sync's offer lifetime (luma_connect_sync.glide.OFFER_TTL, which the hop zone uses too).
pub const OFFER_TTL: Duration = Duration::from_secs(600);
pub const RENEW: Duration = Duration::from_secs(300);
/// After an address change, wait this long for the burst to settle (DHCP, IPv6 DAD and temporary addresses).
pub const SETTLE: Duration = Duration::from_secs(2);

/// Offer now, then every RENEW and SETTLE after each burst on `changes`; runs until the task is dropped.
pub async fn keep<P, F>(mut publish: P, mut changes: mpsc::UnboundedReceiver<()>)
where P: FnMut() -> F, F: Future<Output = ()> {
    let mut renew = tokio::time::interval(RENEW);
    renew.set_missed_tick_behavior(MissedTickBehavior::Delay);
    let mut settle: Option<Instant> = None;
    loop {
        tokio::select! {
            _ = renew.tick() => {}
            Some(()) = changes.recv() => { settle = Some(Instant::now() + SETTLE); continue; }
            _ = async { match settle { Some(t) => tokio::time::sleep_until(t).await, None => std::future::pending().await } } => {
                settle = None;
                renew.reset();
            }
        }
        publish().await;
    }
}

/// Address changes from rtnetlink, one message per burst; the channel closes if the watch fails.
pub fn address_changes() -> mpsc::UnboundedReceiver<()> {
    let (tx, rx) = mpsc::unbounded_channel();
    match crate::netwatch::AddrWatch::new() {
        Ok(w) => { tokio::spawn(async move { while w.changed().await.is_ok() { if tx.send(()).is_err() { return; } } eprintln!("luma-hop: address watch failed: offering every five minutes only"); }); }
        Err(e) => eprintln!("luma-hop: cannot watch addresses ({e}): offering every five minutes only"),
    }
    rx
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};

    fn recorder() -> (Arc<Mutex<Vec<Instant>>>, impl FnMut() -> std::future::Ready<()>) {
        let log = Arc::new(Mutex::new(Vec::new()));
        let l = log.clone();
        (log, move || { l.lock().unwrap().push(Instant::now()); std::future::ready(()) })
    }

    #[tokio::test(start_paused = true)]
    async fn renewed_before_it_expires() {
        let (log, publish) = recorder();
        let (_tx, rx) = mpsc::unbounded_channel();
        let start = Instant::now();
        let task = tokio::spawn(keep(publish, rx));
        tokio::time::sleep(OFFER_TTL * 3).await;
        task.abort();
        let at: Vec<Duration> = log.lock().unwrap().iter().map(|t| *t - start).collect();
        assert_eq!(at.first(), Some(&Duration::ZERO), "offered as soon as it listens");
        assert!(at.len() >= 6, "offered {} times in three lifetimes", at.len());
        for w in at.windows(2) { assert!(w[1] - w[0] < OFFER_TTL, "a gap of {:?} lets the offer expire", w[1] - w[0]); }
    }

    #[tokio::test(start_paused = true)]
    async fn offered_again_after_addresses_settle() {
        let (log, publish) = recorder();
        let (tx, rx) = mpsc::unbounded_channel();
        let start = Instant::now();
        let task = tokio::spawn(keep(publish, rx));
        tokio::time::sleep(Duration::from_secs(100)).await;
        for _ in 0..3 { tx.send(()).unwrap(); tokio::time::sleep(Duration::from_millis(500)).await; }
        tokio::time::sleep(SETTLE * 2).await;
        assert_eq!(log.lock().unwrap().len(), 2, "one offer for the whole burst");
        let second = log.lock().unwrap()[1] - start;
        assert!(second >= Duration::from_secs(101) + SETTLE && second < Duration::from_secs(105), "{second:?}");
        drop(tx);   // a failed watch leaves the timer running
        tokio::time::sleep(RENEW).await;
        task.abort();
        let at: Vec<Duration> = log.lock().unwrap().iter().map(|t| *t - start).collect();
        assert_eq!(at.len(), 3, "{at:?}");
        assert!(at[2] - at[1] >= RENEW - Duration::from_millis(1), "the renewal clock restarts after a change: {at:?}");
    }
}
