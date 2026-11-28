// SPDX-License-Identifier: Apache-2.0
//! Glide wire format (ADR-063 §4): one UDP socket, Noise IK, explicit nonces.
//!
//! Datagrams:
//!   HS1  = 0x01 | sid_i u32 | noise message 1 (payload: hello JSON)
//!   HS2  = 0x02 | sid_i u32 | sid_r u32 | noise message 2 (payload: hello JSON)
//!   DATA = 0x03 | sid of the receiver u32 | nonce u64 | ChaCha20-Poly1305(frame)
//! A frame is a run of messages (tag u8 + fixed body). Motion and scroll are cumulative fixed-point
//! totals (1/256 px), so a lost datagram's motion rides in the next one. Keys, buttons, enter/leave
//! and control are the reliable channel: numbered, acked cumulatively, resent until acked.
use std::collections::{BTreeMap, VecDeque};
use std::time::Duration;

pub const NOISE: &str = "Noise_IK_25519_ChaChaPoly_BLAKE2s";
pub const HS1: u8 = 1;
pub const HS2: u8 = 2;
pub const DATA: u8 = 3;
pub const MAX_DATAGRAM: usize = 1400;
pub const FIXED: f64 = 256.0;

pub const T_MOTION: u8 = 1;
pub const T_SCROLL: u8 = 2;
pub const T_REL: u8 = 3;
pub const T_ACK: u8 = 4;
pub const T_PING: u8 = 5;
pub const T_PONG: u8 = 6;
pub const T_MACK: u8 = 7;

#[derive(Clone, Debug, PartialEq)]
pub enum Rel {
    Key { code: u32, down: bool },
    Button { code: u32, down: bool, cdx: i64, cdy: i64 },
    /// The pointer crossed `edge` (0 left, 1 right, 2 top, 3 bottom: the source's edge) at `pos` 0..1.
    Enter { edge: u8, pos: f32, clip_ms: u64, cdx: i64, cdy: i64 },
    /// The pointer left the target through `edge` (the target's edge) at `pos`.
    Leave { edge: u8, pos: f32 },
    ReleaseAll,
    Bye,
    ScrollStop { x: bool, y: bool },
}

#[derive(Clone, Debug, PartialEq)]
pub enum Msg {
    Motion { seq: u32, cdx: i64, cdy: i64, t_us: u64 },
    Scroll { cx: i64, cy: i64, cdx120: i64, cdy120: i64 },
    Rel { rseq: u32, rel: Rel },
    Ack { rseq: u32 },
    Ping { id: u32, t1: u64 },
    Pong { id: u32, t1: u64, t2: u64 },
    MotionAck { seq: u32, t_recv: u64, t_inj: u64 },
}

struct W<'a>(&'a mut Vec<u8>);
impl W<'_> {
    fn u8(&mut self, v: u8) { self.0.push(v) }
    fn u16(&mut self, v: u16) { self.0.extend_from_slice(&v.to_le_bytes()) }
    fn u32(&mut self, v: u32) { self.0.extend_from_slice(&v.to_le_bytes()) }
    fn u64(&mut self, v: u64) { self.0.extend_from_slice(&v.to_le_bytes()) }
    fn i64(&mut self, v: i64) { self.0.extend_from_slice(&v.to_le_bytes()) }
    fn f32(&mut self, v: f32) { self.0.extend_from_slice(&v.to_le_bytes()) }
}

pub struct R<'a> { b: &'a [u8], p: usize }
impl<'a> R<'a> {
    pub fn new(b: &'a [u8]) -> Self { R { b, p: 0 } }
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let s = self.b.get(self.p..self.p + n)?;
        self.p += n;
        Some(s)
    }
    pub fn u8(&mut self) -> Option<u8> { Some(self.take(1)?[0]) }
    fn u16(&mut self) -> Option<u16> { Some(u16::from_le_bytes(self.take(2)?.try_into().ok()?)) }
    pub fn u32(&mut self) -> Option<u32> { Some(u32::from_le_bytes(self.take(4)?.try_into().ok()?)) }
    pub fn u64(&mut self) -> Option<u64> { Some(u64::from_le_bytes(self.take(8)?.try_into().ok()?)) }
    fn i64(&mut self) -> Option<i64> { Some(i64::from_le_bytes(self.take(8)?.try_into().ok()?)) }
    fn f32(&mut self) -> Option<f32> { Some(f32::from_le_bytes(self.take(4)?.try_into().ok()?)) }
    pub fn rest(&mut self) -> &'a [u8] { let s = &self.b[self.p..]; self.p = self.b.len(); s }
    fn done(&self) -> bool { self.p >= self.b.len() }
}

fn encode_rel(rel: &Rel, out: &mut Vec<u8>) {
    let mut w = W(out);
    match rel {
        Rel::Key { code, down } => { w.u8(1); w.u32(*code); w.u8(*down as u8) }
        Rel::Button { code, down, cdx, cdy } => { w.u8(2); w.u32(*code); w.u8(*down as u8); w.i64(*cdx); w.i64(*cdy) }
        Rel::Enter { edge, pos, clip_ms, cdx, cdy } => { w.u8(3); w.u8(*edge); w.f32(*pos); w.u64(*clip_ms); w.i64(*cdx); w.i64(*cdy) }
        Rel::Leave { edge, pos } => { w.u8(4); w.u8(*edge); w.f32(*pos) }
        Rel::ReleaseAll => w.u8(5),
        Rel::Bye => w.u8(6),
        Rel::ScrollStop { x, y } => { w.u8(7); w.u8(*x as u8); w.u8(*y as u8) }
    }
}

fn decode_rel(r: &mut R) -> Option<Rel> {
    Some(match r.u8()? {
        1 => Rel::Key { code: r.u32()?, down: r.u8()? != 0 },
        2 => Rel::Button { code: r.u32()?, down: r.u8()? != 0, cdx: r.i64()?, cdy: r.i64()? },
        3 => Rel::Enter { edge: r.u8()?, pos: r.f32()?, clip_ms: r.u64()?, cdx: r.i64()?, cdy: r.i64()? },
        4 => Rel::Leave { edge: r.u8()?, pos: r.f32()? },
        5 => Rel::ReleaseAll,
        6 => Rel::Bye,
        7 => Rel::ScrollStop { x: r.u8()? != 0, y: r.u8()? != 0 },
        _ => return None,
    })
}

pub fn encode(msgs: &[Msg], out: &mut Vec<u8>) {
    for m in msgs {
        let mut w = W(out);
        match m {
            Msg::Motion { seq, cdx, cdy, t_us } => { w.u8(T_MOTION); w.u32(*seq); w.i64(*cdx); w.i64(*cdy); w.u64(*t_us) }
            Msg::Scroll { cx, cy, cdx120, cdy120 } => { w.u8(T_SCROLL); w.i64(*cx); w.i64(*cy); w.i64(*cdx120); w.i64(*cdy120) }
            Msg::Rel { rseq, rel } => {
                w.u8(T_REL); w.u32(*rseq);
                let mut body = Vec::with_capacity(32);
                encode_rel(rel, &mut body);
                W(out).u16(body.len() as u16);
                out.extend_from_slice(&body);
            }
            Msg::Ack { rseq } => { w.u8(T_ACK); w.u32(*rseq) }
            Msg::Ping { id, t1 } => { w.u8(T_PING); w.u32(*id); w.u64(*t1) }
            Msg::Pong { id, t1, t2 } => { w.u8(T_PONG); w.u32(*id); w.u64(*t1); w.u64(*t2) }
            Msg::MotionAck { seq, t_recv, t_inj } => { w.u8(T_MACK); w.u32(*seq); w.u64(*t_recv); w.u64(*t_inj) }
        }
    }
}

pub fn decode(frame: &[u8]) -> Option<Vec<Msg>> {
    let mut r = R::new(frame);
    let mut v = Vec::new();
    while !r.done() {
        v.push(match r.u8()? {
            T_MOTION => Msg::Motion { seq: r.u32()?, cdx: r.i64()?, cdy: r.i64()?, t_us: r.u64()? },
            T_SCROLL => Msg::Scroll { cx: r.i64()?, cy: r.i64()?, cdx120: r.i64()?, cdy120: r.i64()? },
            T_REL => {
                let rseq = r.u32()?;
                let n = r.u16()? as usize;
                let body = r.take(n)?;
                Msg::Rel { rseq, rel: decode_rel(&mut R::new(body))? }
            }
            T_ACK => Msg::Ack { rseq: r.u32()? },
            T_PING => Msg::Ping { id: r.u32()?, t1: r.u64()? },
            T_PONG => Msg::Pong { id: r.u32()?, t1: r.u64()?, t2: r.u64()? },
            T_MACK => Msg::MotionAck { seq: r.u32()?, t_recv: r.u64()?, t_inj: r.u64()? },
            _ => return None,
        });
    }
    Some(v)
}

/// 64-entry sliding window over explicit nonces (Noise §11.4: reject repeats).
#[derive(Default)]
pub struct Replay { top: u64, bits: u64, any: bool }
impl Replay {
    pub fn check_and_set(&mut self, n: u64) -> bool {
        if !self.any { self.any = true; self.top = n; self.bits = 1; return true; }
        if n > self.top {
            let shift = n - self.top;
            self.bits = if shift >= 64 { 1 } else { (self.bits << shift) | 1 };
            self.top = n;
            true
        } else {
            let back = self.top - n;
            if back >= 64 || self.bits & (1 << back) != 0 { return false; }
            self.bits |= 1 << back;
            true
        }
    }
}

/// The reliable, ordered half of a link.
#[derive(Default)]
pub struct Reliable {
    next_out: u32,
    unacked: VecDeque<(u32, Rel, u64)>, // rseq, message, last sent (us)
    next_in: u32,
    held: BTreeMap<u32, Rel>,
    pub ack_due: bool,
}
impl Reliable {
    pub fn push(&mut self, rel: Rel, now: u64) -> Msg {
        let rseq = self.next_out;
        self.next_out = self.next_out.wrapping_add(1);
        self.unacked.push_back((rseq, rel.clone(), now));
        Msg::Rel { rseq, rel }
    }
    pub fn acked(&mut self, upto: u32) {
        // upto = count of messages the peer has in order (next it expects)
        while let Some((s, _, _)) = self.unacked.front() {
            if upto.wrapping_sub(*s) as i32 > 0 { self.unacked.pop_front(); } else { break; }
        }
    }
    /// Messages to resend now (older than `rto`).
    pub fn due(&mut self, now: u64, rto: Duration) -> Vec<Msg> {
        let rto = rto.as_micros() as u64;
        let mut v = Vec::new();
        for (s, rel, t) in self.unacked.iter_mut() {
            if now.saturating_sub(*t) >= rto { *t = now; v.push(Msg::Rel { rseq: *s, rel: rel.clone() }); }
        }
        v
    }
    pub fn pending(&self) -> usize { self.unacked.len() }
    /// Accept an incoming message; returns those now deliverable in order.
    pub fn accept(&mut self, rseq: u32, rel: Rel) -> Vec<Rel> {
        self.ack_due = true;
        let ahead = rseq.wrapping_sub(self.next_in) as i32;
        if ahead < 0 { return vec![]; }
        self.held.insert(rseq, rel);
        let mut out = Vec::new();
        while let Some(r) = self.held.remove(&self.next_in) {
            out.push(r);
            self.next_in = self.next_in.wrapping_add(1);
        }
        out
    }
    pub fn ack(&mut self) -> Msg { self.ack_due = false; Msg::Ack { rseq: self.next_in } }
}

pub fn edge_name(e: u8) -> &'static str {
    ["left", "right", "top", "bottom"].get(e as usize).copied().unwrap_or("right")
}
pub fn edge_from(s: &str) -> Option<u8> {
    match s { "left" => Some(0), "right" => Some(1), "top" => Some(2), "bottom" => Some(3), _ => None }
}
pub fn opposite(e: u8) -> u8 { [1, 0, 3, 2][(e & 3) as usize] }

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn roundtrip() {
        let msgs = vec![
            Msg::Motion { seq: 7, cdx: -300, cdy: 9_000_000_000, t_us: 5 },
            Msg::Rel { rseq: 3, rel: Rel::Button { code: 0x110, down: true, cdx: 1, cdy: -1 } },
            Msg::Rel { rseq: 4, rel: Rel::Enter { edge: 1, pos: 0.25, clip_ms: 9, cdx: 4, cdy: 5 } },
            Msg::Ack { rseq: 2 }, Msg::Pong { id: 1, t1: 2, t2: 3 },
        ];
        let mut b = Vec::new();
        encode(&msgs, &mut b);
        assert_eq!(decode(&b).unwrap(), msgs);
        assert!(decode(&b[..b.len() - 1]).is_none());
    }
    #[test]
    fn replay_window() {
        let mut r = Replay::default();
        assert!(r.check_and_set(10));
        assert!(!r.check_and_set(10));
        assert!(r.check_and_set(8));
        assert!(r.check_and_set(100));
        assert!(!r.check_and_set(30));
        assert!(r.check_and_set(99));
    }
    #[test]
    fn reliable_order_and_ack() {
        let mut a = Reliable::default();
        let mut b = Reliable::default();
        let m0 = a.push(Rel::Key { code: 30, down: true }, 0);
        let m1 = a.push(Rel::Key { code: 30, down: false }, 0);
        let (Msg::Rel { rseq: s0, rel: r0 }, Msg::Rel { rseq: s1, rel: r1 }) = (m0, m1) else { panic!() };
        assert!(b.accept(s1, r1.clone()).is_empty());
        assert_eq!(b.accept(s0, r0.clone()), vec![r0, r1]);
        let Msg::Ack { rseq } = b.ack() else { panic!() };
        a.acked(rseq);
        assert_eq!(a.pending(), 0);
    }
}
