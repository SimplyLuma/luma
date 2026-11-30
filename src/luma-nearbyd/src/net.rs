// SPDX-License-Identifier: Apache-2.0
//! QUIC sessions with TLS 1.3 raw public keys (RFC 7250), Ed25519 only (protocol-outline §3).
//!
//! The TLS verifiers accept any well-formed Ed25519 key and check the handshake signature with it;
//! which keys are welcome is decided right after the handshake against the trust store, before any
//! stream is read or written.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::{verify_tls13_signature_with_raw_key, WebPkiSupportedAlgorithms};
use rustls::pki_types::{CertificateDer, ServerName, SubjectPublicKeyInfoDer, UnixTime};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::{DigitallySignedStruct, DistinguishedName, Error as TlsError, SignatureScheme};

use crate::keys::{self, Keys};

pub const ALPN: &[u8] = b"luma-nearby/1";

#[derive(Debug)]
struct RawKeyVerifier {
    algorithms: WebPkiSupportedAlgorithms,
}

impl RawKeyVerifier {
    fn new() -> Arc<RawKeyVerifier> {
        Arc::new(RawKeyVerifier {
            algorithms: rustls::crypto::ring::default_provider().signature_verification_algorithms,
        })
    }

    fn check(&self, cert: &CertificateDer<'_>) -> Result<(), TlsError> {
        keys::public_from_spki(cert.as_ref())
            .map(|_| ())
            .ok_or(TlsError::InvalidCertificate(rustls::CertificateError::BadEncoding))
    }

    fn verify13(&self, message: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, TlsError> {
        if dss.scheme != SignatureScheme::ED25519 {
            return Err(TlsError::PeerIncompatible(rustls::PeerIncompatible::NoSignatureSchemesInCommon));
        }
        verify_tls13_signature_with_raw_key(message, &SubjectPublicKeyInfoDer::from(cert.as_ref()), dss, &self.algorithms)
    }
}

impl ServerCertVerifier for RawKeyVerifier {
    fn verify_server_cert(&self, end_entity: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: &ServerName<'_>, _: &[u8], _: UnixTime) -> Result<ServerCertVerified, TlsError> {
        self.check(end_entity).map(|_| ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, TlsError> {
        Err(TlsError::PeerIncompatible(rustls::PeerIncompatible::Tls12NotOffered))
    }

    fn verify_tls13_signature(&self, message: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, TlsError> {
        self.verify13(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }

    fn requires_raw_public_keys(&self) -> bool {
        true
    }
}

impl ClientCertVerifier for RawKeyVerifier {
    fn root_hint_subjects(&self) -> &[DistinguishedName] {
        &[]
    }

    fn verify_client_cert(&self, end_entity: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: UnixTime) -> Result<ClientCertVerified, TlsError> {
        self.check(end_entity).map(|_| ClientCertVerified::assertion())
    }

    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, TlsError> {
        Err(TlsError::PeerIncompatible(rustls::PeerIncompatible::Tls12NotOffered))
    }

    fn verify_tls13_signature(&self, message: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, TlsError> {
        self.verify13(message, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }

    fn requires_raw_public_keys(&self) -> bool {
        true
    }
}

fn transport() -> Arc<quinn::TransportConfig> {
    let mut t = quinn::TransportConfig::default();
    t.keep_alive_interval(Some(Duration::from_secs(5)));
    t.max_idle_timeout(Some(Duration::from_secs(30).try_into().expect("idle timeout")));
    t.datagram_receive_buffer_size(Some(4 << 20));
    Arc::new(t)
}

fn provider() -> Arc<rustls::crypto::CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

pub fn server_config(keys: &Keys) -> quinn::ServerConfig {
    let mut tls = rustls::ServerConfig::builder_with_provider(provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .expect("TLS 1.3")
        .with_client_cert_verifier(RawKeyVerifier::new())
        .with_cert_resolver(Arc::new(rustls::server::AlwaysResolvesServerRawPublicKeys::new(keys.certified())));
    tls.alpn_protocols = vec![ALPN.to_vec()];
    let crypto = quinn::crypto::rustls::QuicServerConfig::try_from(tls).expect("QUIC TLS server");
    let mut config = quinn::ServerConfig::with_crypto(Arc::new(crypto));
    config.transport_config(transport());
    config
}

pub fn client_config(keys: &Keys) -> quinn::ClientConfig {
    let mut tls = rustls::ClientConfig::builder_with_provider(provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .expect("TLS 1.3")
        .dangerous()
        .with_custom_certificate_verifier(RawKeyVerifier::new())
        .with_client_cert_resolver(Arc::new(rustls::client::AlwaysResolvesClientRawPublicKeys::new(keys.certified())));
    tls.alpn_protocols = vec![ALPN.to_vec()];
    let crypto = quinn::crypto::rustls::QuicClientConfig::try_from(tls).expect("QUIC TLS client");
    let mut config = quinn::ClientConfig::new(Arc::new(crypto));
    config.transport_config(transport());
    config
}

/// One UDP socket, dual-stack, serving and dialling.
/// UDP port for Hand/1 over QUIC (docs/nearby/bridges.md, Ports and firewall).
pub const PORT: u16 = 53532;

pub fn endpoint(keys: &Keys, port: u16) -> std::io::Result<quinn::Endpoint> {
    let addr: SocketAddr = format!("[::]:{port}").parse().expect("address");
    let mut ep = quinn::Endpoint::server(server_config(keys), addr)
        .or_else(|_| quinn::Endpoint::server(server_config(keys), format!("0.0.0.0:{port}").parse().expect("address")))?;
    ep.set_default_client_config(client_config(keys));
    Ok(ep)
}

/// The peer's Ed25519 key from an established connection.
pub fn peer_key(conn: &quinn::Connection) -> Option<[u8; 32]> {
    let identity = conn.peer_identity()?;
    let certs = identity.downcast::<Vec<CertificateDer<'static>>>().ok()?;
    keys::public_from_spki(certs.first()?.as_ref())
}

/// Application close codes.
pub mod close {
    pub const BYE: u32 = 0;
    pub const REACH_DENIED: u32 = 0x10;
    pub const BLOCKED: u32 = 0x11;
    pub const WRONG_KEY: u32 = 0x12;
    pub const PROTOCOL: u32 = 0x13;
}

/// Dial `addr`; when `expect` is set the peer must hold that key.
pub async fn connect(ep: &quinn::Endpoint, addr: SocketAddr, expect: Option<[u8; 32]>) -> Result<(quinn::Connection, [u8; 32]), String> {
    let connecting = ep.connect(addr, "luma-nearby").map_err(|e| e.to_string())?;
    let conn = tokio::time::timeout(Duration::from_secs(8), connecting)
        .await
        .map_err(|_| "connection timed out".to_string())?
        .map_err(|e| e.to_string())?;
    let key = peer_key(&conn).ok_or("peer sent no Ed25519 key")?;
    if let Some(want) = expect {
        if want != key {
            conn.close(close::WRONG_KEY.into(), b"unexpected key");
            return Err("peer key is not the expected one".into());
        }
    }
    Ok((conn, key))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn raw_public_keys_authenticate_both_sides() {
        let dir = std::env::temp_dir().join(format!("nearby-net-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let a = Keys::load_or_create(&dir.join("a")).unwrap();
        let b = Keys::load_or_create(&dir.join("b")).unwrap();
        let ea = endpoint(&a, 0).unwrap();
        let eb = endpoint(&b, 0).unwrap();
        let port = eb.local_addr().unwrap().port();
        let b_pub = b.public();
        let server = tokio::spawn(async move {
            let conn = eb.accept().await.unwrap().await.unwrap();
            peer_key(&conn).unwrap()
        });
        let target: SocketAddr = format!("127.0.0.1:{port}").parse().unwrap();
        let (_conn, key) = connect(&ea, target, Some(b_pub)).await.unwrap();
        assert_eq!(key, b_pub);
        assert_eq!(server.await.unwrap(), a.public());
        // The wrong expected key is refused.
        let eb2_keys = Keys::load_or_create(&dir.join("c")).unwrap();
        let eb2 = endpoint(&eb2_keys, 0).unwrap();
        let port2 = eb2.local_addr().unwrap().port();
        tokio::spawn(async move { while let Some(i) = eb2.accept().await { let _ = i.await; } });
        let err = connect(&ea, format!("127.0.0.1:{port2}").parse().unwrap(), Some(b_pub)).await.unwrap_err();
        assert!(err.contains("expected"), "{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
