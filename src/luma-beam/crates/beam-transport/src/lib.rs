//! Beam transport.
//!
//! Beam needs four things from a session: unidirectional streams (one per
//! control flow, one per video frame), unreliable datagrams, the path RTT and
//! loss counters for rate control, and close with a reason. `Connection`
//! names exactly that. `quic` implements it over quinn for loopback and LAN
//! tests and for the CLI; luma-nearbyd sessions (ADR-059 section 4: QUIC with
//! RFC 7250 raw keys) implement the same trait once its session API is on main,
//! so the media code does not change when the trust layer moves underneath it.

use std::future::Future;
use std::time::Duration;

use bytes::Bytes;

pub mod quic;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("connection closed: {0}")]
    Closed(String),
    #[error("stream reset by peer (code {0})")]
    Reset(u64),
    #[error("datagrams unsupported or too large")]
    Datagram,
    #[error("transport: {0}")]
    Other(String),
}

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Copy, Debug, Default)]
pub struct PathStats {
    pub rtt: Duration,
    pub cwnd: u64,
    pub lost_packets: u64,
    pub sent_packets: u64,
    pub congestion_events: u64,
}

pub trait SendStream: Send + 'static {
    fn write_all(&mut self, data: &[u8]) -> impl Future<Output = Result<()>> + Send;
    /// Gracefully end the stream after buffered data is delivered.
    fn finish(&mut self) -> Result<()>;
    /// Abandon the stream; unsent and unacknowledged data is discarded.
    fn reset(&mut self, code: u64);
    /// Higher values are sent first.
    fn set_priority(&mut self, priority: i32);
}

pub trait RecvStream: Send + 'static {
    /// Next chunk of the stream in order, `None` at the end.
    fn read_chunk(&mut self) -> impl Future<Output = Result<Option<Bytes>>> + Send;
    /// Read the whole stream, failing if it exceeds `limit` bytes.
    fn read_to_end(&mut self, limit: usize) -> impl Future<Output = Result<Vec<u8>>> + Send;
    fn stop(&mut self, code: u64);
}

pub trait Connection: Clone + Send + Sync + 'static {
    type Send: SendStream;
    type Recv: RecvStream;

    fn open_uni(&self) -> impl Future<Output = Result<Self::Send>> + Send;
    fn accept_uni(&self) -> impl Future<Output = Result<Self::Recv>> + Send;
    fn send_datagram(&self, data: Bytes) -> Result<()>;
    fn read_datagram(&self) -> impl Future<Output = Result<Bytes>> + Send;
    fn max_datagram_size(&self) -> Option<usize>;
    fn stats(&self) -> PathStats;
    fn close(&self, code: u64, reason: &str);
    fn closed(&self) -> impl Future<Output = String> + Send;
}
