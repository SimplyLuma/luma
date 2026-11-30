//! Sender bitrate control (protocol.md "Rate control"): multiplicative
//! decrease on congestion signals, slow increase after a quiet second.

#[derive(Clone, Copy, Debug, Default)]
pub struct Signals {
    /// Queuing delay the receiver measured (mean minus minimum one-way delay).
    pub transit_delta_us: i64,
    pub frames_lost: u64,
    /// Frames the sender dropped or reset because the path was full.
    pub local_drops: u64,
}

pub struct RateController {
    pub min: u32,
    pub max: u32,
    target: u32,
    quiet_ms: u64,
    hold_ms: u64,
}

const QUEUE_LIMIT_US: i64 = 25_000;

impl RateController {
    pub fn new(start: u32, min: u32, max: u32) -> Self {
        Self { min, max, target: start.clamp(min, max), quiet_ms: 0, hold_ms: 0 }
    }

    pub fn target(&self) -> u32 {
        self.target
    }

    /// Feed one interval of `elapsed_ms`; returns the new target if it moved.
    pub fn update(&mut self, s: Signals, elapsed_ms: u64) -> Option<u32> {
        let before = self.target;
        self.hold_ms = self.hold_ms.saturating_sub(elapsed_ms);
        let congested = s.transit_delta_us > QUEUE_LIMIT_US || s.frames_lost > 0 || s.local_drops > 0;
        if congested {
            self.quiet_ms = 0;
            if self.hold_ms == 0 {
                self.target = ((self.target as u64 * 7 / 10) as u32).max(self.min);
                // One cut per RTT-ish window: let the cut take effect first.
                self.hold_ms = 500;
            }
        } else {
            self.quiet_ms += elapsed_ms;
            if self.quiet_ms >= 1000 {
                self.quiet_ms = 0;
                self.target = ((self.target as u64 * 11 / 10) as u32).min(self.max);
            }
        }
        (self.target != before).then_some(self.target)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cuts_on_loss_and_recovers_slowly() {
        let mut r = RateController::new(10_000_000, 1_000_000, 20_000_000);
        assert_eq!(r.update(Signals { frames_lost: 1, ..Default::default() }, 250), Some(7_000_000));
        // Held: a second signal within 500 ms does not cut again.
        assert_eq!(r.update(Signals { local_drops: 2, ..Default::default() }, 250), None);
        assert_eq!(r.update(Signals { local_drops: 2, ..Default::default() }, 250), Some(4_900_000));
        for _ in 0..3 {
            assert_eq!(r.update(Signals::default(), 250), None);
        }
        assert_eq!(r.update(Signals::default(), 250), Some(5_390_000));
    }

    #[test]
    fn queue_growth_counts_as_congestion_and_bounds_hold() {
        let mut r = RateController::new(2_000_000, 1_500_000, 3_000_000);
        let q = Signals { transit_delta_us: 40_000, ..Default::default() };
        assert_eq!(r.update(q, 250), Some(1_500_000));
        for _ in 0..40 {
            r.update(Signals::default(), 250);
        }
        assert_eq!(r.target(), 3_000_000);
    }
}
