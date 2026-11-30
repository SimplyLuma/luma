// SPDX-License-Identifier: Apache-2.0
//! STUN framing (RFC 8489) for every control packet on the shared UDP socket, so it demultiplexes from
//! QUIC by the first byte and the magic cookie (RFC 7983). Binding requests are plain STUN and work against
//! any reflector; the Hop methods (0x0A0x) carry rendezvous, relay and peer-check messages.
use hmac::{Hmac, Mac};
use sha2::Sha256;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};

pub const COOKIE: u32 = 0x2112_A442;

pub const BINDING: u16 = 0x0001;
/// Device -> rendezvous: keep my mailbox and NAT mapping; signed.
pub const REGISTER: u16 = 0x0A01;
/// Device -> rendezvous -> device: an opaque sealed signal.
pub const SIGNAL: u16 = 0x0A02;
/// Device -> relay port: bind this address to a relay session; signed.
pub const RELAY_BIND: u16 = 0x0A03;
/// Device -> rendezvous: open (or join) a relay session for a ticket; signed.
pub const RELAY_OPEN: u16 = 0x0A04;
/// Device <-> device: connectivity check on a candidate pair, keyed by the session.
pub const CHECK: u16 = 0x0A05;

pub const CLASS_REQUEST: u16 = 0x0000;
pub const CLASS_INDICATION: u16 = 0x0010;
pub const CLASS_SUCCESS: u16 = 0x0100;
pub const CLASS_ERROR: u16 = 0x0110;

pub const ATTR_XOR_MAPPED: u16 = 0x0020;
pub const ATTR_ERROR: u16 = 0x0009;
// Comprehension-optional range for Hop attributes.
pub const ATTR_KEY: u16 = 0xC001;
pub const ATTR_ACCOUNT: u16 = 0xC002;
pub const ATTR_TIME: u16 = 0xC003;
pub const ATTR_SIG: u16 = 0xC004;
pub const ATTR_PAYLOAD: u16 = 0xC005;
pub const ATTR_TO: u16 = 0xC006;
pub const ATTR_TICKET: u16 = 0xC007;
pub const ATTR_PORT: u16 = 0xC008;
pub const ATTR_SESSION: u16 = 0xC009;
pub const ATTR_MAC: u16 = 0xC00A;
/// RFC 5780 PADDING: makes a Binding request as long as the largest answer (IPv6 XOR-MAPPED-ADDRESS),
/// so a reflector that never answers a shorter request can't amplify.
pub const ATTR_PADDING: u16 = 0x0026;
/// The longest Binding success a reflector sends: header + XOR-MAPPED-ADDRESS for IPv6.
pub const MAX_BINDING_ANSWER: usize = 20 + 4 + 20;

/// A Binding request padded to `MAX_BINDING_ANSWER` bytes.
pub fn binding_request(txid: [u8; 12]) -> Vec<u8> {
    Msg::new(BINDING, CLASS_REQUEST, txid).with(ATTR_PADDING, vec![0u8; MAX_BINDING_ANSWER - 24]).encode()
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Msg {
    pub method: u16,
    pub class: u16,
    pub txid: [u8; 12],
    pub attrs: Vec<(u16, Vec<u8>)>,
}

/// STUN clears the top two bits and carries the cookie; QUIC sets the fixed bit 0x40 (greasing is off).
pub fn is_stun(b: &[u8]) -> bool {
    b.len() >= 20 && b[0] & 0xC0 == 0 && u32::from_be_bytes([b[4], b[5], b[6], b[7]]) == COOKIE
}

impl Msg {
    pub fn new(method: u16, class: u16, txid: [u8; 12]) -> Self {
        Msg { method, class, txid, attrs: Vec::new() }
    }
    pub fn with(mut self, t: u16, v: impl Into<Vec<u8>>) -> Self {
        self.attrs.push((t, v.into()));
        self
    }
    pub fn get(&self, t: u16) -> Option<&[u8]> {
        self.attrs.iter().find(|(k, _)| *k == t).map(|(_, v)| v.as_slice())
    }
    pub fn get32(&self, t: u16) -> Option<[u8; 32]> {
        self.get(t)?.try_into().ok()
    }
    pub fn msg_type(&self) -> u16 {
        // RFC 8489 §5: method bits interleaved with the class bits C0 (0x10) and C1 (0x100).
        let m = self.method;
        (m & 0x000F) | ((m & 0x0070) << 1) | ((m & 0x0F80) << 2) | self.class
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut body = Vec::new();
        for (t, v) in &self.attrs {
            body.extend_from_slice(&t.to_be_bytes());
            body.extend_from_slice(&(v.len() as u16).to_be_bytes());
            body.extend_from_slice(v);
            while body.len() % 4 != 0 {
                body.push(0);
            }
        }
        let mut out = Vec::with_capacity(20 + body.len());
        out.extend_from_slice(&self.msg_type().to_be_bytes());
        out.extend_from_slice(&(body.len() as u16).to_be_bytes());
        out.extend_from_slice(&COOKIE.to_be_bytes());
        out.extend_from_slice(&self.txid);
        out.extend_from_slice(&body);
        out
    }

    pub fn decode(b: &[u8]) -> Option<Msg> {
        if !is_stun(b) {
            return None;
        }
        let ty = u16::from_be_bytes([b[0], b[1]]);
        let len = u16::from_be_bytes([b[2], b[3]]) as usize;
        if b.len() < 20 + len || len % 4 != 0 {
            return None;
        }
        let class = ty & 0x0110;
        let method = (ty & 0x000F) | ((ty & 0x00E0) >> 1) | ((ty & 0x3E00) >> 2);
        let txid: [u8; 12] = b[8..20].try_into().ok()?;
        let mut attrs = Vec::new();
        let mut i = 20;
        while i + 4 <= 20 + len {
            let t = u16::from_be_bytes([b[i], b[i + 1]]);
            let l = u16::from_be_bytes([b[i + 2], b[i + 3]]) as usize;
            let s = i + 4;
            if s + l > 20 + len {
                return None;
            }
            attrs.push((t, b[s..s + l].to_vec()));
            i = s + (l + 3) / 4 * 4;
        }
        Some(Msg { method, class, txid, attrs })
    }

    /// The bytes a signature or MAC covers: the message encoded without its SIG and MAC attributes.
    pub fn signed_bytes(&self) -> Vec<u8> {
        let mut m = self.clone();
        m.attrs.retain(|(t, _)| *t != ATTR_SIG && *t != ATTR_MAC);
        m.encode()
    }

    pub fn add_mac(mut self, key: &[u8]) -> Self {
        let tag = mac(key, &self.signed_bytes());
        self.attrs.push((ATTR_MAC, tag.to_vec()));
        self
    }
    pub fn check_mac(&self, key: &[u8]) -> bool {
        let Some(tag) = self.get(ATTR_MAC) else { return false };
        let mut h = <Hmac<Sha256> as Mac>::new_from_slice(key).expect("hmac");
        h.update(&self.signed_bytes());
        h.verify_slice(tag).is_ok()
    }
}

fn mac(key: &[u8], data: &[u8]) -> [u8; 32] {
    let mut h = <Hmac<Sha256> as Mac>::new_from_slice(key).expect("hmac");
    h.update(data);
    h.finalize().into_bytes().into()
}

pub fn xor_addr(addr: SocketAddr, txid: &[u8; 12]) -> Vec<u8> {
    let port = addr.port() ^ (COOKIE >> 16) as u16;
    let mut v = vec![0u8];
    match addr.ip() {
        IpAddr::V4(ip) => {
            v.push(1);
            v.extend_from_slice(&port.to_be_bytes());
            let x = u32::from(ip) ^ COOKIE;
            v.extend_from_slice(&x.to_be_bytes());
        }
        IpAddr::V6(ip) => {
            v.push(2);
            v.extend_from_slice(&port.to_be_bytes());
            let mut mask = COOKIE.to_be_bytes().to_vec();
            mask.extend_from_slice(txid);
            for (o, m) in ip.octets().iter().zip(mask) {
                v.push(o ^ m);
            }
        }
    }
    v
}

pub fn parse_xor_addr(v: &[u8], txid: &[u8; 12]) -> Option<SocketAddr> {
    if v.len() < 8 {
        return None;
    }
    let port = u16::from_be_bytes([v[2], v[3]]) ^ (COOKIE >> 16) as u16;
    match v[1] {
        1 => {
            let x = u32::from_be_bytes(v[4..8].try_into().ok()?) ^ COOKIE;
            Some(SocketAddr::new(Ipv4Addr::from(x).into(), port))
        }
        2 if v.len() >= 20 => {
            let mut mask = COOKIE.to_be_bytes().to_vec();
            mask.extend_from_slice(txid);
            let mut o = [0u8; 16];
            for i in 0..16 {
                o[i] = v[4 + i] ^ mask[i];
            }
            Some(SocketAddr::new(Ipv6Addr::from(o).into(), port))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_and_demux() {
        let tx = [7u8; 12];
        let a: SocketAddr = "198.51.100.7:40000".parse().unwrap();
        let b: SocketAddr = "[2001:db8::5]:443".parse().unwrap();
        for method in [BINDING, REGISTER, SIGNAL, RELAY_BIND, RELAY_OPEN, CHECK] {
            for class in [CLASS_REQUEST, CLASS_INDICATION, CLASS_SUCCESS, CLASS_ERROR] {
                let m = Msg::new(method, class, tx).with(ATTR_XOR_MAPPED, xor_addr(a, &tx)).with(ATTR_PAYLOAD, vec![1, 2, 3]);
                let e = m.encode();
                assert!(is_stun(&e));
                assert_eq!(Msg::decode(&e).unwrap(), m);
            }
        }
        assert_eq!(parse_xor_addr(&xor_addr(a, &tx), &tx), Some(a));
        assert_eq!(parse_xor_addr(&xor_addr(b, &tx), &tx), Some(b));
        // RFC 8489 Binding request type is 0x0001, success 0x0101.
        assert_eq!(Msg::new(BINDING, CLASS_SUCCESS, tx).msg_type(), 0x0101);
        // A QUIC long or short header never looks like STUN.
        let mut q = vec![0xc3u8; 40];
        q[4..8].copy_from_slice(&COOKIE.to_be_bytes());
        assert!(!is_stun(&q));
        q[0] = 0x43;
        assert!(!is_stun(&q));
    }

    #[test]
    fn mac_detects_tamper() {
        let m = Msg::new(CHECK, CLASS_REQUEST, [1; 12]).with(ATTR_SESSION, vec![9; 16]).add_mac(b"k");
        let d = Msg::decode(&m.encode()).unwrap();
        assert!(d.check_mac(b"k"));
        assert!(!d.check_mac(b"other"));
        let mut e = m.encode();
        e[25] ^= 1;
        assert!(!Msg::decode(&e).unwrap().check_mac(b"k"));
    }
}
