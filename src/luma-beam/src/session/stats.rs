//! Receiver measurements: frame counts, latency percentiles, mark checks.

#[derive(Clone, Debug, Default)]
pub struct Latencies(Vec<u32>);

impl Latencies {
    pub fn push(&mut self, us: u64) {
        self.0.push(us.min(u32::MAX as u64) as u32);
    }
    pub fn len(&self) -> usize {
        self.0.len()
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
    /// Percentile in milliseconds.
    pub fn pct(&self, p: f64) -> Option<f64> {
        if self.0.is_empty() {
            return None;
        }
        let mut v = self.0.clone();
        v.sort_unstable();
        let i = ((v.len() - 1) as f64 * p / 100.0).round() as usize;
        Some(v[i] as f64 / 1000.0)
    }
    pub fn clear(&mut self) {
        self.0.clear();
    }
}

/// Frame-mark bookkeeping: every decoded picture's mark must be valid and
/// frame numbers must rise; skipped numbers are frames lost anywhere between
/// the sender's source and the receiver's decoder.
#[derive(Clone, Debug, Default)]
pub struct MarkCheck {
    pub valid: u64,
    pub invalid: u64,
    pub skipped: u64,
    pub repeated: u64,
    last: Option<u32>,
}

impl MarkCheck {
    pub fn add(&mut self, m: Option<beam_media::marks::Mark>) {
        let Some(m) = m else {
            self.invalid += 1;
            return;
        };
        self.valid += 1;
        if let Some(last) = self.last {
            if m.frame <= last {
                self.repeated += 1;
                return;
            }
            self.skipped += (m.frame - last - 1) as u64;
        }
        self.last = Some(m.frame);
    }
}

#[derive(Clone, Debug, Default)]
pub struct ReceiverReport {
    pub codec: String,
    pub decoder: String,
    pub decoder_hw: bool,
    pub sink: String,
    pub encoder: String,
    pub seconds: f64,
    pub frames_received: u64,
    pub frames_decoded: u64,
    pub frames_lost: u64,
    pub frames_late: u64,
    pub keyframe_requests: u64,
    pub bytes: u64,
    pub latency: Latencies,
    pub mark_latency: Latencies,
    /// Capture to arrival (encode, send, network), receiver clock.
    pub network: Latencies,
    /// Arrival to decoded (reorder, parse, decode).
    pub decode: Latencies,
    pub marks: MarkCheck,
    pub clock_rtt_us: Option<u64>,
    pub width: u64,
    pub height: u64,
    /// The EndEvent reason that ended the session, when one did.
    pub end_reason: Option<u64>,
}

impl ReceiverReport {
    pub fn fps(&self) -> f64 {
        if self.seconds > 0.0 { self.frames_decoded as f64 / self.seconds } else { 0.0 }
    }

    /// Glass-to-glass estimate: measured capture-to-decoded plus display
    /// stages that cannot be measured without a camera: the receiver's
    /// scanout (one refresh on kmssink, 1.5 with a compositor) and, for screen
    /// capture, the sender's (one refresh).
    pub fn glass_to_glass_ms(&self, sender_refresh_ms: f64, receiver_refresh_ms: f64) -> Option<f64> {
        let measured = self.mark_latency.pct(50.0).or_else(|| self.latency.pct(50.0))?;
        let rx = match self.sink.as_str() {
            "fakesink" => 0.0,
            "kmssink" => receiver_refresh_ms,
            _ => receiver_refresh_ms * 1.5,
        };
        Some(measured + sender_refresh_ms + rx)
    }

    pub fn summary(&self, label: &str, sender_refresh_ms: f64) -> String {
        let f = |v: Option<f64>| v.map(|x| format!("{x:.1}")).unwrap_or_else(|| "-".into());
        format!(
            "RESULT pair={label} codec={} encoder={} decoder={}{} sink={} size={}x{} seconds={:.1} fps={:.1} received={} decoded={} lost={} late={} kf_req={} mbps={:.2} lat_p50_ms={} lat_p95_ms={} lat_max_ms={} arrive_p50_ms={} decode_p50_ms={} marks_ok={} marks_bad={} marks_skipped={} marks_repeated={} clock_rtt_ms={} g2g_est_ms={}",
            self.codec,
            self.encoder,
            self.decoder,
            if self.decoder_hw { "(hw)" } else { "(sw)" },
            self.sink,
            self.width,
            self.height,
            self.seconds,
            self.fps(),
            self.frames_received,
            self.frames_decoded,
            self.frames_lost,
            self.frames_late,
            self.keyframe_requests,
            self.bytes as f64 * 8.0 / 1e6 / self.seconds.max(0.001),
            f(self.mark_latency.pct(50.0).or_else(|| self.latency.pct(50.0))),
            f(self.mark_latency.pct(95.0).or_else(|| self.latency.pct(95.0))),
            f(self.mark_latency.pct(100.0).or_else(|| self.latency.pct(100.0))),
            f(self.network.pct(50.0)),
            f(self.decode.pct(50.0)),
            self.marks.valid,
            self.marks.invalid,
            self.marks.skipped,
            self.marks.repeated,
            f(self.clock_rtt_us.map(|r| r as f64 / 1000.0)),
            f(self.glass_to_glass_ms(sender_refresh_ms, 1000.0 / 60.0)),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use beam_media::marks::Mark;

    #[test]
    fn percentiles() {
        let mut l = Latencies::default();
        for us in [1000, 2000, 3000, 4000, 100_000] {
            l.push(us);
        }
        assert_eq!(l.pct(50.0), Some(3.0));
        assert_eq!(l.pct(100.0), Some(100.0));
    }

    #[test]
    fn mark_gaps_and_repeats() {
        let mut m = MarkCheck::default();
        for f in [0, 1, 2, 5, 5, 6] {
            m.add(Some(Mark { capture_us: 0, frame: f }));
        }
        m.add(None);
        assert_eq!((m.valid, m.skipped, m.repeated, m.invalid), (6, 2, 1, 1));
    }
}
