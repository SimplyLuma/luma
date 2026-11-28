// SPDX-License-Identifier: Apache-2.0
//! Latency samples (microseconds) and their percentiles.
use std::collections::HashMap;

#[derive(Default)]
pub struct Stats {
    /// Mutter's input time -> the datagram leaves this device.
    pub capture_us: Vec<u64>,
    /// Datagram sent -> received by the target (clock offset from ping/pong, min-RTT sample).
    pub oneway_us: Vec<u64>,
    /// Received by the target -> handed to Mutter on the target (EIS frame flushed).
    pub target_us: Vec<u64>,
    /// Input time here -> injected there.
    pub e2e_us: Vec<u64>,
    /// Ping round trips.
    pub rtt: Vec<u64>,
    /// Motion sent -> its acknowledgement back.
    pub ack_rtt: Vec<u64>,
    /// While the pointer is away: silences from the target longer than 50 ms (Wi-Fi power save, retries).
    pub gap_us: Vec<u64>,
    pub sent: HashMap<u32, (u64, u64)>,
}

fn pct(v: &[u64]) -> String {
    if v.is_empty() { return "n=0".into(); }
    let mut s = v.to_vec();
    s.sort_unstable();
    let p = |q: f64| s[((s.len() - 1) as f64 * q).round() as usize] as f64 / 1000.0;
    format!("n={} p50={:.2} p95={:.2} p99={:.2} max={:.2} ms", s.len(), p(0.5), p(0.95), p(0.99), p(1.0))
}

impl Stats {
    pub fn report(&self) -> String {
        format!("capture->send   {}\none-way network {}\ntarget inject   {}\nend-to-end      {}\nping rtt        {}\nmotion ack rtt  {}\ngaps >50ms away {}\n",
            pct(&self.capture_us), pct(&self.oneway_us), pct(&self.target_us), pct(&self.e2e_us), pct(&self.rtt), pct(&self.ack_rtt),
            pct(&self.gap_us))
    }
}
