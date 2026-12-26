// SPDX-License-Identifier: Apache-2.0
//! What both ends of a connection share: the control lane, the input lane, how the line is.
use std::collections::VecDeque;
use std::time::{Duration, Instant};

use luma_borrow_proto as wire;
use luma_borrow_proto::{Control as Message, Datagram, InputEvent, Problem, Text};
use luma_hop_net::{quinn, Conn};

pub const CONTROL: i32 = 4;
pub const PIXELS: i32 = 0;
/// Nothing at all heard for this long (both sides send something every second): the line is lost.
const SILENT: Duration = Duration::from_secs(10);
const RESEND: Duration = Duration::from_millis(8);

/// QUIC for this service: datagrams for a moment's worth of input, a small send queue, a connection that outlives
/// a short gap.
pub fn transport(t: &mut quinn::TransportConfig) {
    t.keep_alive_interval(Some(Duration::from_secs(1)));
    t.max_idle_timeout(Some(Duration::from_secs(40).try_into().unwrap()));
    t.max_concurrent_bidi_streams(4u32.into());
    t.max_concurrent_uni_streams((wire::MAX_STREAMS as u32).into());
    t.datagram_send_buffer_size(64 * 1024);
    t.datagram_receive_buffer_size(Some(256 * 1024));
    // A lost packet on a radio is not a full queue: loss-based control would crawl at 2 % loss.
    t.congestion_controller_factory(std::sync::Arc::new(quinn::congestion::BbrConfig::default()));
}

pub fn hello(device: &str, name: &str) -> wire::Hello {
    wire::Hello { min_version: 1, max_version: wire::VERSION, features: wire::FEATURE_TEXT_INPUT, device: Text::new(device), name: Text::new(name) }
}

pub struct Control {
    pub tx: quinn::SendStream,
    rx: quinn::RecvStream,
    decoder: wire::Decoder,
    ready: VecDeque<Message>,
}

impl Control {
    pub async fn open(c: &Conn) -> Result<Control, Problem> {
        let (mut tx, rx) = c.open_bi(CONTROL).await.map_err(|_| Problem::HostFailed)?;
        tx.write_all(&[wire::STREAM_CONTROL]).await.map_err(|_| Problem::HostFailed)?;
        Ok(Control { tx, rx, decoder: Default::default(), ready: VecDeque::new() })
    }

    pub async fn accept(c: &Conn) -> Result<Control, Problem> {
        let (tx, mut rx) = c.conn.accept_bi().await.map_err(|_| Problem::HostFailed)?;
        let _ = tx.set_priority(CONTROL);
        let mut kind = [0];
        rx.read_exact(&mut kind).await.map_err(|_| Problem::Protocol)?;
        if kind[0] != wire::STREAM_CONTROL { return Err(Problem::Protocol); }
        Ok(Control { tx, rx, decoder: Default::default(), ready: VecDeque::new() })
    }

    /// The next message, checked. Dropping the future loses nothing. `viewer`: the other side is the viewer.
    pub async fn next(&mut self, viewer: bool) -> Result<Message, Problem> {
        loop {
            if let Some(m) = self.ready.pop_front() {
                if !m.allowed_from(viewer) || wire::check(&m).is_err() { return Err(Problem::Protocol); }
                return Ok(m);
            }
            let Some(chunk) = self.rx.read_chunk(16 * 1024, true).await.map_err(|_| Problem::HostFailed)? else { return Err(Problem::HostFailed) };
            self.ready.extend(self.decoder.push(&chunk.bytes).map_err(|_| Problem::Protocol)?);
        }
    }

    pub async fn say(&mut self, m: &Message) -> Result<(), Problem> { self.tx.write_all(&wire::encode(m)).await.map_err(|_| Problem::HostFailed) }

    pub async fn fail(&mut self, request: u32, problem: Problem) -> Result<(), Problem> {
        self.say(&Message::Failed(wire::Failed { request, problem, detail: Text::default() })).await
    }
}

/// Is anybody there? QUIC's own answers count.
pub struct Line { conn: quinn::Connection, heard: u64, at: Instant }

impl Line {
    pub fn new(c: &Conn) -> Line { Line { conn: c.conn.clone(), heard: 0, at: Instant::now() } }
    pub fn lost(&mut self) -> bool {
        let n = self.conn.stats().udp_rx.datagrams;
        if n != self.heard { (self.heard, self.at) = (n, Instant::now()); }
        self.at.elapsed() > SILENT
    }
    /// Not a word for a moment. Alone it means nothing; with a new address from the other side, its program is another.
    pub fn quiet(&self) -> bool { self.at.elapsed() > Duration::from_secs(3) }
    /// Late enough to say so.
    pub fn slow(&self) -> bool { self.conn.rtt() > Duration::from_millis(250) || self.at.elapsed() > Duration::from_secs(3) }
}

/// The viewer's hands on their way out: every event is repeated until it is acknowledged.
#[derive(Default)]
pub struct InputTx {
    sequence: u32,
    number: u32,
    unacked: VecDeque<wire::Event>,
    at: Option<wire::Motion>,
    /// `at` since the last event that carried a place.
    moved: bool,
    /// How often `at` still goes out unasked.
    again: u8,
    sent: Option<Instant>,
    resent: bool,
    start: Option<Instant>,
}

impl InputTx {
    pub fn motion(&mut self, m: wire::Motion) { (self.at, self.moved, self.again) = (Some(m), true, 3); }

    pub fn event(&mut self, e: InputEvent) {
        if let (true, Some(m), InputEvent::Button { .. } | InputEvent::Axis { .. }) = (self.moved, &self.at, &e) {
            let m = InputEvent::Move { window: m.window, x: m.x, y: m.y };
            self.push(m);
        }
        if e == InputEvent::Leave { self.at = None; }
        self.push(e);
        self.resent = false;
    }

    fn push(&mut self, what: InputEvent) {
        self.moved = false;
        self.sequence += 1;
        let time_ms = self.start.get_or_insert_with(Instant::now).elapsed().as_millis() as u32;
        self.unacked.push_back(wire::Event { sequence: self.sequence, time_ms, what });
    }

    pub fn ack(&mut self, sequence: u32) {
        if sequence <= self.sequence { while self.unacked.front().is_some_and(|e| e.sequence <= sequence) { self.unacked.pop_front(); } }
    }

    /// The viewer stopped listening for good: thousands of events nobody took.
    pub fn stuck(&self) -> bool { self.unacked.len() > 4096 }

    /// When `packet` is worth calling without anything new.
    pub fn due(&self, rtt: Duration) -> Option<Instant> {
        if self.unacked.is_empty() && self.again == 0 { return None; }
        let wait = if self.resent { rtt.max(RESEND) } else { RESEND };
        Some(self.sent.map_or_else(Instant::now, |s| s + wait))
    }

    pub fn packet(&mut self, repeat: bool) -> Vec<u8> {
        if repeat { self.resent = true; }
        self.sent = Some(Instant::now());
        self.number += 1;
        self.again = self.again.saturating_sub(1);
        let mut events: Vec<wire::Event> = Vec::new();
        let mut size = 40;
        for e in self.unacked.iter().take(32) {
            let mut b = Vec::new();
            wire::Wire::put(e, &mut b);
            size += b.len();
            if size > wire::MAX_DATAGRAM && !events.is_empty() { break; }
            events.push(e.clone());
        }
        // A place only with the events before it: `after` must have been sent, here or earlier.
        let all = events.len() == self.unacked.len();
        let motion = self.at.clone().filter(|_| all).into_iter().collect();
        Datagram::Input(wire::InputPacket { after: self.sequence, motion: wire::List::new(motion).unwrap(), events: wire::List::new(events).unwrap(), number: self.number }).encode()
    }
}

/// The same on the host: each event once and in order, a place only when nothing newer is known.
#[derive(Default)]
pub struct InputRx { last: u32, number: u32 }

#[derive(Debug, PartialEq)]
pub enum Todo { Event(InputEvent), Motion(wire::Motion) }

impl InputRx {
    pub fn last(&self) -> u32 { self.last }
    /// What to do now, and what to acknowledge.
    pub fn take(&mut self, p: wire::InputPacket) -> (Vec<Todo>, u32) {
        let mut out = Vec::new();
        for e in p.events.as_slice() {
            if self.last.checked_add(1) == Some(e.sequence) { self.last = e.sequence; out.push(Todo::Event(e.what.clone())); }
        }
        if p.number > self.number {
            self.number = p.number;
            if p.after == self.last { out.extend(p.motion.as_slice().iter().cloned().map(Todo::Motion)); }
        }
        (out, self.last)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn key(n: u32) -> InputEvent { InputEvent::Key { key: n, down: true } }
    fn parse(b: &[u8]) -> wire::InputPacket { let Datagram::Input(p) = Datagram::parse(b).unwrap() else { panic!() }; p }

    /// A third of the packets lost, some twice, some late: every event arrives once, in order, each click where
    /// the pointer was.
    #[test]
    fn a_bad_line() {
        let (mut tx, mut rx) = (InputTx::default(), InputRx::default());
        let mut s = 12345u32;
        let mut rnd = move || { s = s.wrapping_mul(1103515245).wrapping_add(12345); (s >> 16) % 100 };
        let (mut sent, mut got, mut late) = (Vec::new(), Vec::new(), Vec::new());
        let mut place = 0;
        for i in 0..3000u32 {
            let e = if i % 3 == 0 { tx.motion(wire::Motion { window: 1, x: i as i32, y: 0 }); InputEvent::Button { button: 0x110, down: i % 2 == 0 } } else { key(i) };
            if i < 2800 { if i % 3 == 0 { sent.push((InputEvent::Button { button: 0x110, down: i % 2 == 0 }, i as i32)); } else { sent.push((key(i), -1)); } tx.event(e); }
            let b = tx.packet(false);
            late.push(b.clone());
            let mut now = vec![];
            if rnd() > 33 { now.push(b); }
            if rnd() < 20 { let n = late.len(); now.push(late[n.saturating_sub(1 + rnd() as usize % 9)].clone()); }
            for b in now {
                let (todo, ack) = rx.take(parse(&b));
                for t in todo { match t {
                    Todo::Event(InputEvent::Move { x, .. }) => place = x,
                    Todo::Motion(m) => { assert!(m.x >= place, "an old place"); place = m.x; }
                    Todo::Event(e @ InputEvent::Button { .. }) => got.push((e, place)),
                    Todo::Event(e) => got.push((e, -1)),
                } }
                if rnd() > 33 { tx.ack(ack); }
            }
        }
        assert_eq!(got, sent);
        assert!(!tx.stuck());
    }

    #[test]
    fn hostile_numbers() {
        let mut rx = InputRx::default();
        let ev = |n| wire::Event { sequence: n, time_ms: 0, what: key(1) };
        let p = |v: Vec<wire::Event>, number| wire::InputPacket { after: 0, motion: Default::default(), events: wire::List::new(v).unwrap(), number };
        assert_eq!(rx.take(p(vec![ev(5), ev(u32::MAX), ev(0)], u32::MAX)).0, vec![]);
        assert_eq!(rx.take(p(vec![ev(1), ev(1)], 1)).0.len(), 1);
        let mut tx = InputTx::default();
        tx.event(key(1));
        tx.ack(u32::MAX);
        assert_eq!(parse(&tx.packet(false)).events.as_slice().len(), 1, "an ack of what was never sent");
    }

    #[test]
    fn largest_events_fit() {
        let mut tx = InputTx::default();
        for _ in 0..5 { tx.event(InputEvent::Commit { text: Text::new(&"x".repeat(1000)) }); }
        assert!(tx.packet(false).len() <= wire::MAX_DATAGRAM);
    }
}
