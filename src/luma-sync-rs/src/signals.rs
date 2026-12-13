// SPDX-License-Identifier: Apache-2.0
//! [`Signals`]: events for the subscribed zones, with a queue that never grows past one nudge per thing.

use std::any::Any;
use std::collections::VecDeque;
use std::sync::mpsc::RecvTimeoutError;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::types::{Event, StatusInfo};

#[derive(Default)]
struct Queue {
    events: VecDeque<Event>,
    ended: bool,
}

/// Where the portal leaves events and [`Signals`] takes them.
#[derive(Default)]
pub(crate) struct Mailbox {
    queue: Mutex<Queue>,
    ready: Condvar,
    /// The newest status there is, also from an answer that came after the event waiting here.
    status: Option<fn() -> Option<StatusInfo>>,
}

impl Mailbox {
    pub(crate) fn with_status(newest: fn() -> Option<StatusInfo>) -> Mailbox {
        Mailbox { status: Some(newest), ..Mailbox::default() }
    }

    fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Adds an event, folded into a waiting one about the same thing. False once nobody listens.
    pub(crate) fn push(&self, event: Event) -> bool {
        let mut queue = self.lock();
        if queue.ended {
            return false;
        }
        if !queue.events.iter_mut().any(|waiting| fold(waiting, &event)) {
            queue.events.push_back(event);
        }
        self.ready.notify_all();
        true
    }

    /// No more events will come; those waiting are still delivered.
    pub(crate) fn end(&self) {
        self.lock().ended = true;
        self.ready.notify_all();
    }

    fn stop(&self) {
        let mut queue = self.lock();
        queue.ended = true;
        queue.events.clear();
        self.ready.notify_all();
    }

    fn take(&self, deadline: Option<Instant>) -> Result<Event, RecvTimeoutError> {
        let mut queue = self.lock();
        loop {
            if let Some(event) = queue.events.pop_front() {
                return Ok(match (event, self.status.and_then(|newest| newest())) {
                    (Event::StatusChanged(_), Some(newest)) => Event::StatusChanged(newest),
                    (event, _) => event,
                });
            }
            if queue.ended {
                return Err(RecvTimeoutError::Disconnected);
            }
            queue = match deadline {
                None => self.ready.wait(queue).unwrap_or_else(|e| e.into_inner()),
                Some(deadline) => {
                    let left = deadline.saturating_duration_since(Instant::now());
                    if left.is_zero() {
                        return Err(RecvTimeoutError::Timeout);
                    }
                    self.ready.wait_timeout(queue, left).unwrap_or_else(|e| e.into_inner()).0
                }
            };
        }
    }
}

/// Folds `new` into `waiting` when both are about the same zone, asset or status.
fn fold(waiting: &mut Event, new: &Event) -> bool {
    fn add(to: &mut Vec<String>, from: &[String]) {
        for name in from {
            if !to.contains(name) {
                to.push(name.clone());
            }
        }
    }
    match (waiting, new) {
        (
            Event::Changed { zone, siblings, leases, reset, missed },
            Event::Changed { zone: z, siblings: s, leases: l, reset: r, missed: m },
        ) if zone == z => {
            add(siblings, s);
            add(leases, l);
            *reset |= r;
            *missed |= m;
            true
        }
        (
            Event::AssetChanged { zone, record, name, place, done, total },
            Event::AssetChanged { zone: z, record: r, name: n, place: p, done: d, total: t },
        ) if zone == z && record == r && name == n => {
            (*place, *done, *total) = (*p, *d, *t);
            true
        }
        (Event::StatusChanged(status), Event::StatusChanged(new)) => {
            status.clone_from(new);
            true
        }
        _ => false,
    }
}

/// Events for the subscribed zones, from [`crate::Client::subscribe`].
///
/// It is an iterator that blocks: run it on its own thread and hand events to your UI. A [`Stopper`] ends it
/// from another thread; dropping it ends it too. Events waiting to be read are folded together, so a slow
/// reader gets one [`Event::Changed`] per zone, not a backlog.
///
/// It follows the portal: when the portal restarts it subscribes again and sends [`Event::Changed`] with
/// `missed` for every zone (and the status), so an app that fetches on `Changed` needs nothing more. It ends
/// by itself only when the session bus goes away.
pub struct Signals {
    mailbox: Arc<Mailbox>,
    _pump: Option<Box<dyn Any + Send>>,
}

impl Signals {
    pub(crate) fn new(mailbox: Arc<Mailbox>, pump: Option<Box<dyn Any + Send>>) -> Signals {
        Signals { mailbox, _pump: pump }
    }

    /// The next event, waiting at most `timeout`. `Disconnected` means it was stopped or the bus went away.
    pub fn recv_timeout(&mut self, timeout: Duration) -> Result<Event, RecvTimeoutError> {
        self.mailbox.take(Instant::now().checked_add(timeout))
    }

    /// A handle that ends these signals from any thread.
    pub fn stopper(&self) -> Stopper {
        Stopper(self.mailbox.clone())
    }
}

impl Iterator for Signals {
    type Item = Event;

    fn next(&mut self) -> Option<Event> {
        self.mailbox.take(None).ok()
    }
}

impl Drop for Signals {
    fn drop(&mut self) {
        self.mailbox.stop();
    }
}

impl std::fmt::Debug for Signals {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Signals").finish_non_exhaustive()
    }
}

/// Ends a [`Signals`] from another thread.
#[derive(Clone)]
pub struct Stopper(Arc<Mailbox>);

impl Stopper {
    /// Ends the signals now: a blocked [`Signals::next`](Iterator::next) returns `None`.
    pub fn stop(&self) {
        self.0.stop();
    }
}

impl std::fmt::Debug for Stopper {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Stopper").finish_non_exhaustive()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn changed(zone: &str, sibling: &str, missed: bool) -> Event {
        Event::Changed { zone: zone.into(), siblings: vec![sibling.into()], leases: vec![], reset: false, missed }
    }

    #[test]
    fn a_status_read_late_is_the_newest_one() {
        fn named(account: &str) -> StatusInfo {
            StatusInfo { account: Some(account.into()), ..StatusInfo::unavailable() }
        }
        let mailbox = Arc::new(Mailbox::with_status(|| Some(named("answered"))));
        let mut signals = Signals::new(mailbox.clone(), None);
        mailbox.push(Event::StatusChanged(named("signalled before")));
        assert_eq!(signals.recv_timeout(Duration::ZERO), Ok(Event::StatusChanged(named("answered"))));
    }

    fn signals() -> (Arc<Mailbox>, Signals) {
        let mailbox = Arc::new(Mailbox::default());
        (mailbox.clone(), Signals::new(mailbox, None))
    }

    #[test]
    fn waiting_events_about_one_thing_fold() {
        let (mailbox, mut signals) = signals();
        for event in [
            changed("saves", "a", false),
            changed("library", "x", false),
            changed("saves", "b", true),
            changed("saves", "a", false),
        ] {
            assert!(mailbox.push(event));
        }
        mailbox.end();
        let siblings = vec!["a".into(), "b".into()];
        assert_eq!(
            signals.next(),
            Some(Event::Changed { zone: "saves".into(), siblings, leases: vec![], reset: false, missed: true })
        );
        assert_eq!(signals.next(), Some(changed("library", "x", false)));
        assert_eq!(signals.next(), None);
    }

    #[test]
    fn receive_times_out_then_delivers() {
        let (mailbox, mut signals) = signals();
        assert_eq!(signals.recv_timeout(Duration::from_millis(10)), Err(RecvTimeoutError::Timeout));
        mailbox.push(changed("saves", "a", false));
        assert_eq!(signals.recv_timeout(Duration::MAX), Ok(changed("saves", "a", false)));
    }

    #[test]
    fn stop_ends_a_blocked_reader_and_drops_what_waits() {
        let (mailbox, mut signals) = signals();
        let stopper = signals.stopper();
        let reader = std::thread::spawn(move || signals.next());
        std::thread::sleep(Duration::from_millis(20));
        stopper.stop();
        assert_eq!(reader.join().unwrap(), None);
        assert!(!mailbox.push(changed("saves", "a", false)));
    }
}
