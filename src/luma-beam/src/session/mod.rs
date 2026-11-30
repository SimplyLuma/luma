//! Beam sessions over any `Connection`: framing, control stream, dispatch.

pub mod media;
pub mod receiver;
pub mod sender;
pub mod stats;

use beam_proto::{Message, StreamDecoder};
use beam_transport::{Connection, RecvStream, SendStream};
use bytes::Bytes;
use tokio::sync::mpsc;

/// Largest single message Beam accepts (a 4K keyframe fits easily).
pub const MAX_MESSAGE: usize = 32 << 20;

/// Application error codes for QUIC CONNECTION_CLOSE and stream resets.
pub mod code {
    pub const DONE: u64 = 0;
    pub const PROTOCOL: u64 = 1;
    pub const STALE_FRAME: u64 = 0x10;
}

pub struct Incoming {
    pub msg: Message,
    /// Local CLOCK_MONOTONIC microseconds when the message was complete.
    pub at_us: u64,
    pub via_datagram: bool,
    pub bytes: usize,
}

/// Messages from the peer: every unidirectional stream it opens (each carries
/// one message or an ordered sequence) and every datagram.
pub fn spawn_incoming<C: Connection>(conn: C) -> mpsc::UnboundedReceiver<Incoming> {
    let (tx, rx) = mpsc::unbounded_channel();
    let c = conn.clone();
    let t = tx.clone();
    tokio::spawn(async move {
        while let Ok(stream) = c.accept_uni().await {
            let t = t.clone();
            tokio::spawn(read_stream(stream, t));
        }
    });
    tokio::spawn(async move {
        while let Ok(d) = conn.read_datagram().await {
            match beam_proto::decode(&d) {
                Ok(msg) => {
                    let _ = tx.send(Incoming { msg, at_us: beam_media::now_us(), via_datagram: true, bytes: d.len() });
                }
                Err(e) => log::warn!("bad datagram: {e}"),
            }
        }
    });
    rx
}

async fn read_stream<R: RecvStream>(mut s: R, tx: mpsc::UnboundedSender<Incoming>) {
    let mut dec = StreamDecoder::new();
    let mut since_last = 0usize;
    loop {
        match s.read_chunk().await {
            Ok(Some(chunk)) => {
                since_last += chunk.len();
                dec.push(&chunk);
                if dec.buffered() > MAX_MESSAGE {
                    s.stop(code::PROTOCOL);
                    return;
                }
                loop {
                    match dec.next() {
                        Ok(Some(msg)) => {
                            let bytes = std::mem::take(&mut since_last);
                            if tx.send(Incoming { msg, at_us: beam_media::now_us(), via_datagram: false, bytes }).is_err() {
                                return;
                            }
                        }
                        Ok(None) => break,
                        Err(e) => {
                            log::warn!("bad message: {e}");
                            s.stop(code::PROTOCOL);
                            return;
                        }
                    }
                }
            }
            Ok(None) => return,
            // A reset frame stream is a dropped frame; the reorder logic sees
            // the gap.
            Err(_) => return,
        }
    }
}

/// The ordered control stream this side opens (OSP: messages that must stay
/// in order share one stream).
pub struct Control<S: SendStream> {
    stream: S,
    next_request: u64,
}

impl<S: SendStream> Control<S> {
    pub async fn open<C: Connection<Send = S>>(conn: &C) -> beam_transport::Result<Self> {
        let mut stream = conn.open_uni().await?;
        stream.set_priority(i32::MAX);
        Ok(Self { stream, next_request: 1 })
    }

    pub fn request_id(&mut self) -> u64 {
        let id = self.next_request;
        self.next_request += 1;
        id
    }

    pub async fn send(&mut self, msg: &Message) -> beam_transport::Result<()> {
        self.stream.write_all(&beam_proto::encode(msg)).await
    }
}

/// Send a datagram-eligible message as a datagram when the path allows it,
/// else on its own stream.
pub async fn send_unordered<C: Connection>(conn: &C, msg: &Message, priority: i32) -> beam_transport::Result<()> {
    let wire = beam_proto::encode(msg);
    if msg.datagram_ok() && conn.max_datagram_size().is_some_and(|m| wire.len() <= m) {
        return conn.send_datagram(Bytes::from(wire));
    }
    let mut s = conn.open_uni().await?;
    s.set_priority(priority);
    s.write_all(&wire).await?;
    s.finish()
}

/// Live hooks for an embedding session runner (luma-beam-engine): stop and
/// pause from outside, figures once a second, media playback states.
#[derive(Clone, Default)]
pub struct Hooks {
    pub stop: Option<tokio::sync::watch::Receiver<bool>>,
    pub paused: Option<tokio::sync::watch::Receiver<bool>>,
    pub stats: Option<mpsc::UnboundedSender<Vec<(&'static str, f64)>>>,
    pub media: Option<mpsc::UnboundedSender<beam_proto::PlaybackState>>,
}

impl Hooks {
    pub fn paused(&self) -> bool {
        self.paused.as_ref().is_some_and(|p| *p.borrow())
    }

    pub fn stats(&self, figures: Vec<(&'static str, f64)>) {
        if let Some(s) = &self.stats {
            let _ = s.send(figures);
        }
    }

    pub fn media(&self, state: &beam_proto::PlaybackState) {
        if let Some(s) = &self.media {
            let _ = s.send(state.clone());
        }
    }

    /// Resolves once stop is asked; never when there is no stop hook.
    pub async fn stopped(stop: Option<tokio::sync::watch::Receiver<bool>>) {
        match stop {
            Some(mut s) => {
                if s.wait_for(|v| *v).await.is_err() {
                    std::future::pending::<()>().await
                }
            }
            None => std::future::pending().await,
        }
    }
}
