// SPDX-License-Identifier: Apache-2.0
//! A reliable, ordered byte stream to a device, for a protocol that brings its own authentication (Hop
//! runs TLS 1.3 with raw public keys end to end over it, H1's Dialer/Acceptor). One QUIC bi-stream per
//! link on the node's connection to that device; the route is read live from the node.
use crate::node::{Conn, Node, RouteInfo};
use crate::{PeerKey, RouteKind};
use std::io;

/// First byte of a link stream, so one connection can carry other stream kinds later.
pub const LINK_STREAM: u8 = b'l';

pub struct Link {
    pub stream: tokio::io::Join<quinn::RecvStream, quinn::SendStream>,
    pub peer: PeerKey,
    conn: Conn,
}

impl Link {
    /// The route right now (it can change under a live link), for "Local / Direct / Relayed" and RTT.
    pub fn route(&self) -> Option<RouteInfo> {
        self.conn.route()
    }
    pub fn route_kind(&self) -> RouteKind {
        self.route().map(|r| r.route).unwrap_or(RouteKind::Lan)
    }
    /// The stream and the connection under it (for the live route and RTT once the stream has moved on).
    pub fn into_parts(self) -> (tokio::io::Join<quinn::RecvStream, quinn::SendStream>, Conn) {
        (self.stream, self.conn)
    }
}

/// Opens a link to `peer` over the best route.
pub async fn dial(node: &Node, peer: PeerKey) -> io::Result<Link> {
    let conn = node.connect(peer).await?;
    let (mut send, recv) = conn.conn.open_bi().await.map_err(io::Error::other)?;
    send.write_all(&[LINK_STREAM]).await.map_err(io::Error::other)?;
    Ok(Link { stream: tokio::io::join(recv, send), peer, conn })
}

/// Waits for the next link from one of the account's devices.
pub async fn accept(node: &Node) -> io::Result<Link> {
    loop {
        let conn = node.accept().await.ok_or_else(|| io::Error::new(io::ErrorKind::BrokenPipe, "endpoint closed"))?;
        // Each connection may open several links; the first comes back here, later ones through
        // `accept_on`.
        match accept_on(&conn).await {
            Ok(l) => return Ok(l),
            Err(_) => continue,
        }
    }
}

/// The next link a connected device opens on `conn`.
pub async fn accept_on(conn: &Conn) -> io::Result<Link> {
    loop {
        let (send, mut recv) = conn.conn.accept_bi().await.map_err(io::Error::other)?;
        let mut kind = [0u8; 1];
        recv.read_exact(&mut kind).await.map_err(io::Error::other)?;
        if kind[0] == LINK_STREAM {
            return Ok(Link { stream: tokio::io::join(recv, send), peer: conn.peer, conn: conn.clone() });
        }
    }
}
