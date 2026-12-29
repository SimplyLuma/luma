// SPDX-License-Identifier: Apache-2.0
//! Wrong room codes, counted per device across its tries: a code has four digits, so after five wrong ones the
//! device waits, and twice as long after each further one.

use std::collections::HashMap;
use std::time::{Duration, Instant};

const FREE: u32 = 5;
const FIRST_WAIT: Duration = Duration::from_secs(30);
const LONGEST_WAIT: Duration = Duration::from_secs(3600);
/// Without another wrong code, a device starts anew this long after its wait.
const FORGET: Duration = Duration::from_secs(24 * 3600);

#[derive(Debug, PartialEq, Eq)]
pub enum Verdict {
    Right,
    Missing,
    Wrong,
    /// Too many wrong ones: whatever it sends isn't looked at.
    Wait,
}

#[derive(Default)]
pub struct Codes {
    wrong: HashMap<String, (u32, Instant)>,
}

impl Codes {
    pub fn check(&mut self, device: &str, given: &str, code: &str, now: Instant) -> Verdict {
        self.wrong.retain(|_, (_, until)| now < *until + FORGET);
        if self.wrong.get(device).is_some_and(|(n, until)| *n >= FREE && now < *until) {
            return Verdict::Wait;
        }
        if given.is_empty() {
            return Verdict::Missing;
        }
        if given == code {
            self.wrong.remove(device);
            return Verdict::Right;
        }
        let e = self.wrong.entry(device.into()).or_insert((0, now));
        e.0 = e.0.saturating_add(1);
        if e.0 < FREE {
            e.1 = now;
            return Verdict::Wrong;
        }
        e.1 = now + FIRST_WAIT.saturating_mul(1 << (e.0 - FREE).min(12)).min(LONGEST_WAIT);
        Verdict::Wait
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn five_wrong_codes_wait_and_the_wait_grows() {
        let (mut c, t) = (Codes::default(), Instant::now());
        let s = Duration::from_secs;
        assert_eq!(c.check("a", "", "1234", t), Verdict::Missing);
        for _ in 0..4 {
            assert_eq!(c.check("a", "0000", "1234", t), Verdict::Wrong);
        }
        assert_eq!(c.check("a", "0000", "1234", t), Verdict::Wait);
        assert_eq!(c.check("a", "1234", "1234", t + s(29)), Verdict::Wait);
        assert_eq!(c.check("a", "", "1234", t + s(29)), Verdict::Wait);
        assert_eq!(c.check("b", "1234", "1234", t), Verdict::Right);
        // the sixth: a minute; the right one ends it
        assert_eq!(c.check("a", "", "1234", t + s(30)), Verdict::Missing);
        assert_eq!(c.check("a", "0000", "1234", t + s(30)), Verdict::Wait);
        assert_eq!(c.check("a", "1234", "1234", t + s(89)), Verdict::Wait);
        assert_eq!(c.check("a", "1234", "1234", t + s(90)), Verdict::Right);
        assert_eq!(c.check("a", "0000", "1234", t + s(90)), Verdict::Wrong);
    }

    #[test]
    fn the_wait_ends_at_an_hour_and_is_forgotten_after_a_day() {
        let (mut c, mut t) = (Codes::default(), Instant::now());
        for _ in 0..60 {
            c.check("a", "0000", "1234", t);
            t += LONGEST_WAIT;
        }
        assert_eq!(c.check("a", "0000", "1234", t), Verdict::Wait);
        assert_eq!(c.check("a", "1234", "1234", t + LONGEST_WAIT - Duration::from_secs(1)), Verdict::Wait);
        t += LONGEST_WAIT + FORGET;
        assert_eq!(c.check("a", "0000", "1234", t), Verdict::Wrong);
        c.check("b", "", "1234", t + FORGET);
        assert!(c.wrong.is_empty());
    }
}
