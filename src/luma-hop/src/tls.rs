// SPDX-License-Identifier: Apache-2.0
//! TLS 1.3 with raw public keys (RFC 7250) on both sides: no certificates, no CA. The server accepts a client only
//! when its key is one of the account's devices that offer Hop; the client accepts only the key of the device it
//! dialled. Ed25519 only.
use crate::keys::{raw_from_spki, spki, DeviceKey};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::{ring as provider, verify_tls13_signature_with_raw_key, WebPkiSupportedAlgorithms};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer, ServerName, SubjectPublicKeyInfoDer, UnixTime};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::sign::CertifiedKey;
use rustls::{DigitallySignedStruct, DistinguishedName, Error, SignatureScheme};
use std::sync::Arc;

pub type Allow = Arc<dyn Fn(&[u8; 32]) -> bool + Send + Sync>;

fn algorithms() -> WebPkiSupportedAlgorithms { provider::default_provider().signature_verification_algorithms }

fn certified(key: &DeviceKey) -> Arc<CertifiedKey> {
    let der = PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(key.pkcs8.clone()));
    let signer = provider::default_provider().key_provider.load_private_key(der).expect("Ed25519 signing key");
    Arc::new(CertifiedKey::new(vec![CertificateDer::from(spki(&key.public))], signer))
}

fn check_sig(msg: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
    if dss.scheme != SignatureScheme::ED25519 { return Err(Error::PeerIncompatible(rustls::PeerIncompatible::NoSignatureSchemesInCommon)); }
    verify_tls13_signature_with_raw_key(msg, &SubjectPublicKeyInfoDer::from(cert.as_ref()), dss, &algorithms())
}

#[derive(Debug)]
struct Pinned([u8; 32]);
impl ServerCertVerifier for Pinned {
    fn verify_server_cert(&self, end: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: &ServerName<'_>, _: &[u8], _: UnixTime)
        -> Result<ServerCertVerified, Error> {
        match raw_from_spki(end) {
            Some(k) if k == self.0 => Ok(ServerCertVerified::assertion()),
            _ => Err(Error::InvalidCertificate(rustls::CertificateError::ApplicationVerificationFailure)),
        }
    }
    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        Err(Error::PeerIncompatible(rustls::PeerIncompatible::Tls12NotOffered))
    }
    fn verify_tls13_signature(&self, m: &[u8], c: &CertificateDer<'_>, d: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> { check_sig(m, c, d) }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> { vec![SignatureScheme::ED25519] }
    fn requires_raw_public_keys(&self) -> bool { true }
}

struct Members(Allow);
impl std::fmt::Debug for Members { fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { f.write_str("Members") } }
impl ClientCertVerifier for Members {
    fn root_hint_subjects(&self) -> &[DistinguishedName] { &[] }
    fn verify_client_cert(&self, end: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: UnixTime) -> Result<ClientCertVerified, Error> {
        match raw_from_spki(end) {
            Some(k) if (self.0)(&k) => Ok(ClientCertVerified::assertion()),
            _ => Err(Error::InvalidCertificate(rustls::CertificateError::ApplicationVerificationFailure)),
        }
    }
    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> {
        Err(Error::PeerIncompatible(rustls::PeerIncompatible::Tls12NotOffered))
    }
    fn verify_tls13_signature(&self, m: &[u8], c: &CertificateDer<'_>, d: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, Error> { check_sig(m, c, d) }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> { vec![SignatureScheme::ED25519] }
    fn requires_raw_public_keys(&self) -> bool { true }
}

pub fn server(key: &DeviceKey, allow: Allow) -> Arc<rustls::ServerConfig> {
    let mut c = rustls::ServerConfig::builder_with_provider(Arc::new(provider::default_provider()))
        .with_protocol_versions(&[&rustls::version::TLS13]).expect("TLS 1.3")
        .with_client_cert_verifier(Arc::new(Members(allow)))
        .with_cert_resolver(Arc::new(rustls::server::AlwaysResolvesServerRawPublicKeys::new(certified(key))));
    c.alpn_protocols = vec![b"luma-hop/1".to_vec()];
    c.session_storage = Arc::new(rustls::server::NoServerSessionStorage {});
    Arc::new(c)
}

pub fn client(key: &DeviceKey, peer: [u8; 32]) -> Arc<rustls::ClientConfig> {
    let mut c = rustls::ClientConfig::builder_with_provider(Arc::new(provider::default_provider()))
        .with_protocol_versions(&[&rustls::version::TLS13]).expect("TLS 1.3")
        .dangerous().with_custom_certificate_verifier(Arc::new(Pinned(peer)))
        .with_client_cert_resolver(Arc::new(rustls::client::AlwaysResolvesClientRawPublicKeys::new(certified(key))));
    c.alpn_protocols = vec![b"luma-hop/1".to_vec()];
    c.resumption = rustls::client::Resumption::disabled();
    Arc::new(c)
}

/// The peer's raw key after a handshake.
pub fn peer_key(certs: Option<&[CertificateDer<'_>]>) -> Option<[u8; 32]> { raw_from_spki(certs?.first()?) }

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    async fn handshake(server_allows_client: bool, client_pins_right: bool) -> Result<[u8; 32], String> {
        let (s, c) = (DeviceKey::generate(), DeviceKey::generate());
        let cpub = c.public;
        let allow: Allow = Arc::new(move |k| server_allows_client && *k == cpub);
        let pin = if client_pins_right { s.public } else { DeviceKey::generate().public };
        let (a, b) = tokio::io::duplex(1 << 16);
        let acc = tokio_rustls::TlsAcceptor::from(server(&s, allow));
        let con = tokio_rustls::TlsConnector::from(client(&c, pin));
        let srv = tokio::spawn(async move {
            let mut t = acc.accept(a).await.map_err(|e| e.to_string())?;
            let k = peer_key(t.get_ref().1.peer_certificates()).ok_or("no key")?;
            let mut buf = [0u8; 4];
            t.read_exact(&mut buf).await.map_err(|e| e.to_string())?;
            Ok::<_, String>(k)
        });
        let cli = async move {
            let mut t = con.connect(ServerName::try_from("hop.invalid").unwrap(), b).await.map_err(|e| e.to_string())?;
            t.write_all(b"ping").await.map_err(|e| e.to_string())?;
            t.flush().await.map_err(|e| e.to_string())?;
            Ok::<_, String>(())
        };
        let (r1, r2) = tokio::join!(srv, cli);
        r2?;
        r1.unwrap()
    }

    #[tokio::test]
    async fn mutual_raw_keys() {
        assert!(handshake(true, true).await.is_ok());
        assert!(handshake(false, true).await.is_err(), "a key that is not a member is refused");
        assert!(handshake(true, false).await.is_err(), "the client refuses a server that is not the dialled device");
    }
}
