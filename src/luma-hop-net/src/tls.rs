// SPDX-License-Identifier: Apache-2.0
//! QUIC TLS 1.3 with raw public keys (RFC 7250, ADR-059 §4): each side presents its Ed25519 transport key
//! and nothing else. The client accepts only the key it dialled; the server accepts only keys its trust
//! check admits (the account's member devices).
use crate::keys::{Identity, PeerKey};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::{verify_tls13_signature_with_raw_key, CryptoProvider, WebPkiSupportedAlgorithms};
use rustls::pki_types::{CertificateDer, PrivatePkcs8KeyDer, ServerName, SubjectPublicKeyInfoDer, UnixTime};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::{DigitallySignedStruct, DistinguishedName, Error, SignatureScheme};
use std::sync::Arc;

/// Hop's protocol. Another service with a node of its own sets `Config::alpn`; two that differ never connect.
pub const ALPN: &[u8] = b"luma-hop/1";

/// Decides whether a peer's transport key belongs to this account.
pub type Trust = Arc<dyn Fn(&PeerKey) -> bool + Send + Sync>;

fn provider() -> Arc<CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

fn certified(id: &Identity) -> Arc<rustls::sign::CertifiedKey> {
    let der = id.pkcs8();
    let key = rustls::crypto::ring::sign::any_eddsa_type(&PrivatePkcs8KeyDer::from(der)).expect("ed25519 key");
    Arc::new(rustls::sign::CertifiedKey::new(vec![CertificateDer::from(id.public().spki())], key))
}

fn algs() -> WebPkiSupportedAlgorithms {
    provider().signature_verification_algorithms
}

fn check_sig(msg: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
    if dss.scheme != SignatureScheme::ED25519 {
        return Err(Error::General("only Ed25519 transport keys".into()));
    }
    verify_tls13_signature_with_raw_key(msg, &SubjectPublicKeyInfoDer::from(cert.as_ref()), dss, &algs())
}

#[derive(Debug)]
struct ExpectKey(PeerKey);

impl ServerCertVerifier for ExpectKey {
    fn verify_server_cert(&self, end: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: &ServerName<'_>, _: &[u8], _: UnixTime) -> Result<ServerCertVerified, Error> {
        match PeerKey::from_spki(end.as_ref()) {
            Some(k) if k == self.0 => Ok(ServerCertVerified::assertion()),
            _ => Err(Error::General("peer presented a different transport key".into())),
        }
    }
    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        Err(Error::General("TLS 1.2 is not used".into()))
    }
    fn verify_tls13_signature(&self, msg: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        check_sig(msg, cert, dss)
    }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
    fn requires_raw_public_keys(&self) -> bool {
        true
    }
}

struct TrustedClients(Trust);

impl std::fmt::Debug for TrustedClients {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("TrustedClients")
    }
}

impl ClientCertVerifier for TrustedClients {
    fn root_hint_subjects(&self) -> &[DistinguishedName] {
        &[]
    }
    fn verify_client_cert(&self, end: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: UnixTime) -> Result<ClientCertVerified, Error> {
        match PeerKey::from_spki(end.as_ref()) {
            Some(k) if (self.0)(&k) => Ok(ClientCertVerified::assertion()),
            _ => Err(Error::General("transport key is not one of this account's devices".into())),
        }
    }
    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        Err(Error::General("TLS 1.2 is not used".into()))
    }
    fn verify_tls13_signature(&self, msg: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        check_sig(msg, cert, dss)
    }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![SignatureScheme::ED25519]
    }
    fn requires_raw_public_keys(&self) -> bool {
        true
    }
}

fn transport(tune: fn(&mut quinn::TransportConfig)) -> quinn::TransportConfig {
    let mut t = quinn::TransportConfig::default();
    // Keepalives hold NAT mappings open (most UDP mappings last 30 s or more) and feed the RTT readout.
    t.keep_alive_interval(Some(std::time::Duration::from_secs(5)));
    t.max_idle_timeout(Some(std::time::Duration::from_secs(30).try_into().unwrap()));
    t.max_concurrent_bidi_streams(256u32.into());
    t.max_concurrent_uni_streams(64u32.into());
    tune(&mut t);
    t
}

pub fn client(id: &Identity, peer: PeerKey, cfg: &crate::Config) -> quinn::ClientConfig {
    let mut c = rustls::ClientConfig::builder_with_provider(provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .expect("tls13")
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(ExpectKey(peer)))
        .with_client_cert_resolver(Arc::new(rustls::client::AlwaysResolvesClientRawPublicKeys::new(certified(id))));
    c.alpn_protocols = vec![cfg.alpn.clone()];
    let q = quinn::crypto::rustls::QuicClientConfig::try_from(c).expect("quic client config");
    let mut out = quinn::ClientConfig::new(Arc::new(q));
    out.transport_config(Arc::new(transport(cfg.transport)));
    out
}

pub fn server(id: &Identity, trust: Trust, cfg: &crate::Config) -> quinn::ServerConfig {
    let mut s = rustls::ServerConfig::builder_with_provider(provider())
        .with_protocol_versions(&[&rustls::version::TLS13])
        .expect("tls13")
        .with_client_cert_verifier(Arc::new(TrustedClients(trust)))
        .with_cert_resolver(Arc::new(rustls::server::AlwaysResolvesServerRawPublicKeys::new(certified(id))));
    s.alpn_protocols = vec![cfg.alpn.clone()];
    s.max_early_data_size = 0;
    let q = quinn::crypto::rustls::QuicServerConfig::try_from(s).expect("quic server config");
    let mut out = quinn::ServerConfig::with_crypto(Arc::new(q));
    out.transport_config(Arc::new(transport(cfg.transport)));
    // Address validation is the candidate check that came before; a retry round trip would only add delay.
    out.migration(true);
    out
}

/// The transport key the peer presented on an established connection.
pub fn peer_key(conn: &quinn::Connection) -> Option<PeerKey> {
    let any = conn.peer_identity()?;
    let certs = any.downcast::<Vec<CertificateDer<'static>>>().ok()?;
    PeerKey::from_spki(certs.first()?.as_ref())
}
