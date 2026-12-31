// SPDX-License-Identifier: Apache-2.0
//! When this computer's address goes to Connect Sync: before it runs out, when it is another one, and soon again when
//! it did not go out. A computer that starts before its network is there must not be out of reach for minutes.
use std::time::{Duration, Instant};

use crate::account::Went;

const RENEW: Duration = Duration::from_secs(290);
/// After a try that failed; each further one waits twice as long, up to half a minute.
const FIRST: Duration = Duration::from_secs(3);
const LAST: Duration = Duration::from_secs(30);
/// A failed try can make Connect Sync say something, which is no reason for the next one.
const LEAST: Duration = Duration::from_secs(2);

pub struct Offering<A> { last: Option<(Instant, Went, A)>, pause: Duration, early: bool }

impl<A> Default for Offering<A> { fn default() -> Self { Offering { last: None, pause: FIRST, early: false } } }

impl<A: PartialEq> Offering<A> {
    /// Asked after each of Connect Sync's signals, which also come when it reaches the Hub again.
    pub fn due(&mut self, at: &A) -> bool { self.due_at(at, Instant::now()) }

    fn due_at(&mut self, at: &A, now: Instant) -> bool {
        let Some((t, went, a)) = &self.last else { return true };
        let due = a != at || now.duration_since(*t) > if *went == Went::Out { RENEW } else { LEAST };
        // The word may have been the one that counts: soon, then.
        self.early = !due;
        due
    }

    pub fn went(&mut self, went: Went, at: A) {
        self.early = false;
        // Another network: from the start again.
        let same = self.last.as_ref().is_some_and(|(_, w, a)| *w == Went::Failed && *a == at);
        self.pause = if same { (self.pause * 2).min(LAST) } else { FIRST };
        self.last = Some((Instant::now(), went, at));
    }

    pub fn failed(&self) -> bool { self.last.as_ref().is_some_and(|l| l.1 == Went::Failed) }

    /// How long nothing has to happen, if nobody says anything. Nobody to tell: a signal says when there is.
    pub fn wait(&self) -> Duration { if !self.failed() { RENEW } else if self.early { FIRST } else { self.pause } }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn later(o: &mut Offering<u8>, s: u64, at: u8) -> bool { o.due_at(&at, Instant::now() + Duration::from_secs(s)) }

    #[test]
    fn out_it_is_renewed_in_time() {
        let mut o = Offering::default();
        assert!(o.due(&1));
        o.went(Went::Out, 1);
        assert!(!later(&mut o, 280, 1) && later(&mut o, 295, 1) && later(&mut o, 0, 2) && !o.failed());
        assert_eq!(o.wait(), RENEW);
    }
    #[test]
    fn without_a_network_it_tries_again_soon() {
        let mut o = Offering::default();
        let mut waits = vec![];
        for _ in 0..7 { o.went(Went::Failed, 1); waits.push(o.wait().as_secs()); }
        assert_eq!(waits, [3, 6, 12, 24, 30, 30, 30]);
        assert!(o.failed() && later(&mut o, 3, 1), "Connect Sync says something: it may reach the Hub now");
        assert!(!later(&mut o, 1, 1), "its answer to this very try");
        assert_eq!(o.wait(), FIRST, "or the word that counts");
        assert!(later(&mut o, 0, 2), "a network is there");
        o.went(Went::Failed, 2);
        assert_eq!(o.wait(), FIRST);
        o.went(Went::Out, 2);
        assert!(!later(&mut o, 60, 2));
    }
    #[test]
    fn with_nobody_in_the_account_it_waits_for_a_word() {
        let mut o = Offering::default();
        o.went(Went::NobodyToTell, 1);
        assert_eq!(o.wait(), RENEW);
        assert!(later(&mut o, 3, 1) && !o.failed());
    }
}
