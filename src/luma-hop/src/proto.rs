// SPDX-License-Identifier: Apache-2.0
//! The control exchange inside the tunnel, before it turns into the RDP byte stream. One JSON object per line,
//! at most 4 KiB a line.
//!
//!   viewer: {"t":"hello","v":1,"name":"<viewer display name>"}
//!   host:   {"t":"auth","method":"password"|"approval","user":"<account>"}
//!   viewer: {"t":"password","password":"..."}                      (method password)
//!   host:   {"t":"retry","left":N} | {"t":"approved"} | {"t":"end","reason":"..."}
//!   host:   {"t":"ready","rdp_user":"...","rdp_password":"...","cert_sha256":"<hex>"}
//! After "ready" both directions carry RDP. The RDP credentials are fresh for every session and stop working
//! when it ends.
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt};

#[derive(Serialize, Deserialize, Debug, PartialEq)]
#[serde(tag = "t", rename_all = "kebab-case")]
pub enum Msg {
    Hello { v: u32, name: String },
    Auth { method: String, user: String, #[serde(default)] target: String },
    Password { password: String },
    Retry { left: u32 },
    Approved,
    Ready { rdp_user: String, rdp_password: String, cert_sha256: String },
    End { reason: String },
}

pub const MAX_LINE: usize = 4096;

pub async fn send<W: tokio::io::AsyncWrite + Unpin>(w: &mut W, m: &Msg) -> std::io::Result<()> {
    let mut line = serde_json::to_vec(m).map_err(std::io::Error::other)?;
    line.push(b'\n');
    w.write_all(&line).await?;
    w.flush().await
}

pub async fn recv<R: tokio::io::AsyncBufRead + Unpin>(r: &mut R) -> std::io::Result<Msg> {
    let mut line = Vec::new();
    let n = (&mut *r).take(MAX_LINE as u64 + 1).read_until(b'\n', &mut line).await?;
    if n == 0 { return Err(std::io::ErrorKind::UnexpectedEof.into()); }
    if n > MAX_LINE || line.last() != Some(&b'\n') { return Err(std::io::Error::other("control line too long")); }
    serde_json::from_slice(&line).map_err(std::io::Error::other)
}

use tokio::io::AsyncReadExt;

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn lines() {
        let (a, b) = tokio::io::duplex(8192);
        let mut a = a;
        send(&mut a, &Msg::Retry { left: 3 }).await.unwrap();
        a.write_all(&vec![b'x'; 5000]).await.unwrap();
        let mut r = tokio::io::BufReader::new(b);
        assert_eq!(recv(&mut r).await.unwrap(), Msg::Retry { left: 3 });
        assert!(recv(&mut r).await.is_err(), "an over-long line is refused");
    }
}
