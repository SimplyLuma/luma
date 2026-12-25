// SPDX-License-Identifier: Apache-2.0
//! luma-hop-net: peer-to-peer QUIC between a person's own Luma devices across networks (Hop stream H2).
//!
//! Routes, in order: same LAN, IPv6 direct, hole-punched IPv4 (with router port mapping where the router
//! allows), then an end-to-end encrypted relay where one is configured (Luma runs none: Hop is peer to
//! peer, and two networks that can't hole-punch get `Unreachable::NoDirectRoute`). Every connection is
//! QUIC with TLS 1.3 raw public keys (RFC 7250) between ADR-054 device transport keys. Candidates travel
//! in signals sealed to the peer's key and signed by the sender, over any channel; Luma's reflector
//! (`DEFAULT_REFLECTOR`) only tells each device its public address.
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
pub use node::{unreachable, Config, Conn, LocalInfo, Node, RouteInfo, Unreachable, DEFAULT_REFLECTOR};
/// The version whose types `Conn` and `Config` show.
pub use quinn;
pub use tls::Trust;
