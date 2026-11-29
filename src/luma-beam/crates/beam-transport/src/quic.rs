//! `Connection` over quinn. Peers authenticate by pinning the SHA-256 of the
//! receiver's certificate (the CLI prints it). Inside luma-nearbyd the peer
//! key comes from trust and discovery instead (ADR-059 section 4).

use std::net::SocketAddr;
use std::sync::{Arc, Once};
use std::time::Duration;

use bytes::Bytes;
use quinn::crypto::rustls::{QuicClientConfig, QuicServerConfig};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::pki_types::{CertificateDer, PrivatePkcs8KeyDer, ServerName, UnixTime};
use rustls::{DigitallySignedStruct, SignatureScheme};

use crate::{Error, PathStats, Result};

fn provider() -> Arc<rustls::crypto::CryptoProvider> {
    static INIT: Once = Once::new();
    INIT.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
    Arc::new(rustls::crypto::ring::default_provider())
}

pub fn fingerprint(cert: &[u8]) -> [u8; 32] {
    let d = ring::digest::digest(&ring::digest::SHA256, cert);
    d.as_ref().try_into().expect("SHA-256 is 32 bytes")
}

pub fn fingerprint_hex(fp: &[u8; 32]) -> String {
    fp.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn parse_fingerprint(s: &str) -> Option<[u8; 32]> {
    let s: String = s.chars().filter(|c| c.is_ascii_hexdigit()).collect();
    if s.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    for (i, b) in out.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).ok()?;
    }
    Some(out)
}

fn transport_config() -> Arc<quinn::TransportConfig> {
    let mut t = quinn::TransportConfig::default();
    // One unidirectional stream per video frame: allow plenty in flight.
    t.max_concurrent_uni_streams(4096u32.into());
    t.max_concurrent_bidi_streams(16u32.into());
    t.stream_receive_window((16u32 << 20).into());
    t.receive_window((64u32 << 20).into());
    t.send_window(32 << 20);
    t.initial_rtt(Duration::from_millis(10));
    t.keep_alive_interval(Some(Duration::from_secs(1)));
    t.max_idle_timeout(Some(Duration::from_secs(10).try_into().expect("idle timeout")));
    t.datagram_receive_buffer_size(Some(1 << 20));
    t.datagram_send_buffer_size(1 << 20);
    Arc::new(t)
}

pub struct Server {
    endpoint: quinn::Endpoint,
    fingerprint: [u8; 32],
}

impl Server {
    /// Listen on `addr` with a fresh self-signed certificate.
    pub fn bind(addr: SocketAddr, alpn: &[u8]) -> Result<Self> {
        let ck = rcgen::generate_simple_self_signed(vec!["beam.invalid".into()])
            .map_err(|e| Error::Other(e.to_string()))?;
        let cert: CertificateDer<'static> = ck.cert.der().clone();
        let fp = fingerprint(&cert);
        let key = PrivatePkcs8KeyDer::from(ck.key_pair.serialize_der());
        let mut tls = rustls::ServerConfig::builder_with_provider(provider())
            .with_protocol_versions(&[&rustls::version::TLS13])
            .map_err(|e| Error::Other(e.to_string()))?
            .with_no_client_auth()
            .with_single_cert(vec![cert], key.into())
            .map_err(|e| Error::Other(e.to_string()))?;
        tls.alpn_protocols = vec![alpn.to_vec()];
        tls.max_early_data_size = 0;
        let crypto = QuicServerConfig::try_from(tls).map_err(|e| Error::Other(e.to_string()))?;
        let mut cfg = quinn::ServerConfig::with_crypto(Arc::new(crypto));
        cfg.transport_config(transport_config());
        let endpoint = quinn::Endpoint::server(cfg, addr).map_err(|e| Error::Other(e.to_string()))?;
        Ok(Self { endpoint, fingerprint: fp })
    }

    pub fn fingerprint(&self) -> [u8; 32] {
        self.fingerprint
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.endpoint.local_addr().expect("bound endpoint has an address")
    }

    pub async fn accept(&self) -> Result<QuicConnection> {
        let incoming = self.endpoint.accept().await.ok_or_else(|| Error::Closed("endpoint closed".into()))?;
        let conn = incoming.await.map_err(|e| Error::Closed(e.to_string()))?;
        Ok(QuicConnection(conn))
    }
}

#[derive(Debug)]
struct Pinned {
    fp: Option<[u8; 32]>,
    provider: Arc<rustls::crypto::CryptoProvider>,
}

impl ServerCertVerifier for Pinned {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp: &[u8],
        _now: UnixTime,
    ) -> std::result::Result<ServerCertVerified, rustls::Error> {
        match self.fp {
            None => Ok(ServerCertVerified::assertion()),
            Some(fp) if fingerprint(end_entity) == fp => Ok(ServerCertVerified::assertion()),
            Some(_) => Err(rustls::Error::General("receiver certificate does not match the pinned fingerprint".into())),
        }
    }
    fn verify_tls12_signature(
        &self,
        _m: &[u8],
        _c: &CertificateDer<'_>,
        _d: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        Err(rustls::Error::General("TLS 1.2 is not used".into()))
    }
    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(message, cert, dss, &self.provider.signature_verification_algorithms)
    }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.provider.signature_verification_algorithms.supported_schemes()
    }
}

/// Connect to a receiver. `pin` is the receiver's certificate fingerprint;
/// None accepts any certificate (tests on a trusted link only).
pub async fn connect(addr: SocketAddr, alpn: &[u8], pin: Option<[u8; 32]>) -> Result<QuicConnection> {
    let provider = provider();
    let mut tls = rustls::ClientConfig::builder_with_provider(provider.clone())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .map_err(|e| Error::Other(e.to_string()))?
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(Pinned { fp: pin, provider }))
        .with_no_client_auth();
    tls.alpn_protocols = vec![alpn.to_vec()];
    let crypto = QuicClientConfig::try_from(tls).map_err(|e| Error::Other(e.to_string()))?;
    let mut cfg = quinn::ClientConfig::new(Arc::new(crypto));
    cfg.transport_config(transport_config());
    let bind: SocketAddr = if addr.is_ipv4() { "0.0.0.0:0" } else { "[::]:0" }.parse().expect("bind addr");
    let mut endpoint = quinn::Endpoint::client(bind).map_err(|e| Error::Other(e.to_string()))?;
    endpoint.set_default_client_config(cfg);
    let conn = endpoint
        .connect(addr, "beam.invalid")
        .map_err(|e| Error::Other(e.to_string()))?
        .await
        .map_err(|e| Error::Closed(e.to_string()))?;
    Ok(QuicConnection(conn))
}

#[derive(Clone)]
pub struct QuicConnection(pub quinn::Connection);

pub struct QuicSend(quinn::SendStream);
pub struct QuicRecv(quinn::RecvStream);

fn werr(e: quinn::WriteError) -> Error {
    match e {
        quinn::WriteError::Stopped(code) => Error::Reset(code.into_inner()),
        other => Error::Closed(other.to_string()),
    }
}

impl crate::SendStream for QuicSend {
    async fn write_all(&mut self, data: &[u8]) -> Result<()> {
        self.0.write_all(data).await.map_err(werr)
    }
    fn finish(&mut self) -> Result<()> {
        self.0.finish().map_err(|e| Error::Closed(e.to_string()))
    }
    fn reset(&mut self, code: u64) {
        let _ = self.0.reset(quinn::VarInt::from_u64(code).unwrap_or(quinn::VarInt::MAX));
    }
    fn set_priority(&mut self, priority: i32) {
        let _ = self.0.set_priority(priority);
    }
}

impl crate::RecvStream for QuicRecv {
    async fn read_chunk(&mut self) -> Result<Option<Bytes>> {
        match self.0.read_chunk(usize::MAX, true).await {
            Ok(c) => Ok(c.map(|c| c.bytes)),
            Err(quinn::ReadError::Reset(code)) => Err(Error::Reset(code.into_inner())),
            Err(e) => Err(Error::Closed(e.to_string())),
        }
    }
    async fn read_to_end(&mut self, limit: usize) -> Result<Vec<u8>> {
        match self.0.read_to_end(limit).await {
            Ok(v) => Ok(v),
            Err(quinn::ReadToEndError::Read(quinn::ReadError::Reset(code))) => Err(Error::Reset(code.into_inner())),
            Err(e) => Err(Error::Closed(e.to_string())),
        }
    }
    fn stop(&mut self, code: u64) {
        let _ = self.0.stop(quinn::VarInt::from_u64(code).unwrap_or(quinn::VarInt::MAX));
    }
}

impl crate::Connection for QuicConnection {
    type Send = QuicSend;
    type Recv = QuicRecv;

    async fn open_uni(&self) -> Result<QuicSend> {
        self.0.open_uni().await.map(QuicSend).map_err(|e| Error::Closed(e.to_string()))
    }
    async fn accept_uni(&self) -> Result<QuicRecv> {
        self.0.accept_uni().await.map(QuicRecv).map_err(|e| Error::Closed(e.to_string()))
    }
    fn send_datagram(&self, data: Bytes) -> Result<()> {
        self.0.send_datagram(data).map_err(|_| Error::Datagram)
    }
    async fn read_datagram(&self) -> Result<Bytes> {
        self.0.read_datagram().await.map_err(|e| Error::Closed(e.to_string()))
    }
    fn max_datagram_size(&self) -> Option<usize> {
        self.0.max_datagram_size()
    }
    fn stats(&self) -> PathStats {
        let s = self.0.stats();
        PathStats {
            rtt: s.path.rtt,
            cwnd: s.path.cwnd,
            lost_packets: s.path.lost_packets,
            sent_packets: s.path.sent_packets,
            congestion_events: s.path.congestion_events,
        }
    }
    fn close(&self, code: u64, reason: &str) {
        self.0.close(quinn::VarInt::from_u64(code).unwrap_or(quinn::VarInt::MAX), reason.as_bytes());
    }
    async fn closed(&self) -> String {
        self.0.closed().await.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Connection, RecvStream, SendStream};

    #[tokio::test]
    async fn loopback_streams_and_datagrams() {
        let server = Server::bind("127.0.0.1:0".parse().unwrap(), b"t/1").unwrap();
        let addr = server.local_addr();
        let fp = server.fingerprint();
        let accept = tokio::spawn(async move { server.accept().await.map(|c| (c, server)) });
        let client = connect(addr, b"t/1", Some(fp)).await.unwrap();
        let (srv, _server) = accept.await.unwrap().unwrap();

        let mut s = client.open_uni().await.unwrap();
        s.write_all(b"hello beam").await.unwrap();
        s.finish().unwrap();
        let mut r = srv.accept_uni().await.unwrap();
        assert_eq!(r.read_to_end(1 << 20).await.unwrap(), b"hello beam");

        assert!(client.max_datagram_size().unwrap() > 1000);
        client.send_datagram(Bytes::from_static(b"dg")).unwrap();
        assert_eq!(&srv.read_datagram().await.unwrap()[..], b"dg");
        assert!(client.stats().rtt < Duration::from_secs(1));
    }

    #[tokio::test]
    async fn wrong_pin_is_refused() {
        let server = Server::bind("127.0.0.1:0".parse().unwrap(), b"t/1").unwrap();
        let addr = server.local_addr();
        let _keep = tokio::spawn(async move {
            let _ = server.accept().await;
        });
        assert!(connect(addr, b"t/1", Some([7u8; 32])).await.is_err());
    }

    #[test]
    fn fingerprint_text_round_trip() {
        let fp = fingerprint(b"x");
        assert_eq!(parse_fingerprint(&fingerprint_hex(&fp)), Some(fp));
        assert_eq!(parse_fingerprint("zz"), None);
    }
}
