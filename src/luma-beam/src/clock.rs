//! Clock offset between two devices from NTP-style exchanges
//! (clock-sync-request/response, protocol.md "Clock sync").

use std::collections::VecDeque;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Sample {
    /// Remote clock minus local clock, microseconds.
    pub offset_us: i64,
    pub rtt_us: u64,
}

/// Keeps the last `window` samples and trusts the one with the lowest RTT:
/// its offset error is bounded by half that RTT.
pub struct ClockSync {
    samples: VecDeque<Sample>,
    window: usize,
}

impl Default for ClockSync {
    fn default() -> Self {
        Self::new(16)
    }
}

impl ClockSync {
    pub fn new(window: usize) -> Self {
        Self { samples: VecDeque::new(), window }
    }

    /// t0: local send, t1: remote receive, t2: remote send, t3: local receive.
    pub fn add(&mut self, t0: u64, t1: u64, t2: u64, t3: u64) -> Sample {
        let (t0, t1, t2, t3) = (t0 as i64, t1 as i64, t2 as i64, t3 as i64);
        let rtt = ((t3 - t0) - (t2 - t1)).max(0) as u64;
        let offset = ((t1 - t0) + (t2 - t3)) / 2;
        let s = Sample { offset_us: offset, rtt_us: rtt };
        self.samples.push_back(s);
        while self.samples.len() > self.window {
            self.samples.pop_front();
        }
        s
    }

    pub fn best(&self) -> Option<Sample> {
        self.samples.iter().min_by_key(|s| s.rtt_us).copied()
    }

    pub fn ready(&self) -> bool {
        !self.samples.is_empty()
    }

    /// A remote timestamp expressed in the local clock.
    pub fn to_local(&self, remote_us: u64) -> u64 {
        let off = self.best().map(|s| s.offset_us).unwrap_or(0);
        (remote_us as i64 - off).max(0) as u64
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn symmetric_path_gives_exact_offset() {
        let mut c = ClockSync::default();
        // Remote clock is 1_000_000 us ahead; 2 ms each way; 100 us processing.
        let s = c.add(10_000, 1_012_000, 1_012_100, 14_100);
        assert_eq!(s.offset_us, 1_000_000);
        assert_eq!(s.rtt_us, 4_000);
        assert_eq!(c.to_local(1_050_000), 50_000);
    }

    #[test]
    fn lowest_rtt_sample_wins() {
        let mut c = ClockSync::new(4);
        c.add(0, 1_000_000 + 30_000, 1_000_000 + 30_000, 32_000); // asymmetric, slow
        c.add(100_000, 1_100_500, 1_100_500, 101_000); // fast
        assert_eq!(c.best().unwrap().rtt_us, 1_000);
        assert_eq!(c.best().unwrap().offset_us, 1_000_000);
    }
}
