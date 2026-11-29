// SPDX-License-Identifier: Apache-2.0
//! luma-hop-net: peer-to-peer QUIC between a person's own Luma devices across networks (Hop stream H2).
//!
//! Routes, in order: same LAN, IPv6 direct, hole-punched IPv4 (with router port mapping where the router
//! allows), then an end-to-end encrypted relay. Every connection is QUIC with TLS 1.3 raw public keys
//! (RFC 7250) between ADR-054 device transport keys. Candidates travel in signals sealed to the peer's
//! key and signed by the sender, through a rendezvous that can read neither.
pub mod gather;
pub mod keys;
pub mod link;
pub mod node;
pub mod rendezvous;
pub mod sock;
pub mod stun;
pub mod tls;

pub use gather::{CandKind, Candidate, RouteKind};
pub use keys::{Identity, PeerKey};
pub use node::{Config, Conn, LocalInfo, Node, RouteInfo};
pub use tls::Trust;
