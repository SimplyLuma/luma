// SPDX-License-Identifier: Apache-2.0
//! Lab tool: prove that a key generated in the device's TEE through
//! luma-keymint-broker carries a Google-rooted attestation.
//!
//! It does what Android's keystore2 and rkpd do, against the broker socket:
//! 1. send honest HAL info (this is a Linux host, so os_version 0);
//! 2. RKP: generate an attestation key pair, fetch a challenge from Google's
//!    provisioning server, build the CSR in the TEE, have the server sign it;
//! 3. generate an attested EC key signed by that RKP key;
//! 4. write the certificate chain (leaf first) as DER files.
//! No device ID attestation is requested. HTTPS goes through curl.
//!
//!   luma-keymint-attest SOCKET OUTDIR

use kmr_wire::keymint::{
    Algorithm, AttestationKey, DateTime, Digest, EcCurve, KeyParam, KeyPurpose,
};
use kmr_wire::rpc::MacedPublicKey;
use kmr_wire::*;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::Command;

const RKP: &str = "https://remoteprovisioning.googleapis.com/v1";

fn call(sock: &mut UnixStream, req: PerformOpReq) -> PerformOpRsp {
    let data = req.into_vec().expect("encode request");
    sock.write_all(&(data.len() as u32).to_be_bytes()).unwrap();
    sock.write_all(&data).unwrap();
    let mut len = [0u8; 4];
    sock.read_exact(&mut len).unwrap();
    let mut rsp = vec![0u8; u32::from_be_bytes(len) as usize];
    sock.read_exact(&mut rsp).unwrap();
    let rsp = PerformOpResponse::from_slice(&rsp).expect("decode response");
    match rsp.rsp {
        Some(r) if rsp.error_code == 0 => r,
        _ => panic!("operation failed: error {}", rsp.error_code),
    }
}

fn curl(url: &str, body: &[u8], tmp: &Path) -> Vec<u8> {
    let req = tmp.join("req.cbor");
    let out = tmp.join("rsp.cbor");
    std::fs::write(&req, body).unwrap();
    let st = Command::new("curl")
        .args(["-sS", "--fail-with-body", "-m", "30", "-X", "POST", "-H", "Content-Type: application/cbor",
               "--data-binary"]).arg(format!("@{}", req.display()))
        .arg("-o").arg(&out).arg(url).status().expect("curl");
    let data = std::fs::read(&out).unwrap_or_default();
    if !st.success() {
        panic!("{url}: HTTP failure: {}", String::from_utf8_lossy(&data));
    }
    data
}

fn cbor(v: &ciborium::value::Value) -> Vec<u8> {
    let mut out = Vec::new();
    ciborium::ser::into_writer(v, &mut out).unwrap();
    out
}

fn b64url(data: &[u8]) -> String {
    const T: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut s = String::new();
    for chunk in data.chunks(3) {
        let n = chunk.iter().fold(0u32, |a, b| (a << 8) | *b as u32) << (8 * (3 - chunk.len()));
        for i in 0..=chunk.len() {
            s.push(T[((n >> (18 - 6 * i)) & 63) as usize] as char);
        }
    }
    while s.len() % 4 != 0 {
        s.push('=');
    }
    s
}

/// DER TLV at `pos`: (tag, header length, value length).
fn tlv(d: &[u8], pos: usize) -> (u8, usize, usize) {
    let tag = d[pos];
    let b = d[pos + 1] as usize;
    if b < 0x80 {
        return (tag, 2, b);
    }
    let n = b & 0x7f;
    let len = d[pos + 2..pos + 2 + n].iter().fold(0usize, |a, x| (a << 8) | *x as usize);
    (tag, 2 + n, len)
}

/// Split a concatenation of DER certificates.
fn split_chain(d: &[u8]) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    let mut pos = 0;
    while pos < d.len() {
        let (_, h, l) = tlv(d, pos);
        out.push(d[pos..pos + h + l].to_vec());
        pos += h + l;
    }
    out
}

/// Raw DER of a certificate's subject Name.
fn subject(cert: &[u8]) -> Vec<u8> {
    let (_, h, _) = tlv(cert, 0); // Certificate
    let mut pos = h;
    let (_, h, _) = tlv(cert, pos); // tbsCertificate
    pos += h;
    let mut field = 0;
    loop {
        let (tag, h, l) = tlv(cert, pos);
        if field == 0 && tag == 0xa0 {
            pos += h + l; // version
            continue;
        }
        // serial, signature, issuer, validity, subject
        if field == 4 {
            return cert[pos..pos + h + l].to_vec();
        }
        field += 1;
        pos += h + l;
    }
}

fn now_ms() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as i64
}

fn random(n: usize) -> Vec<u8> {
    let mut v = vec![0u8; n];
    std::fs::File::open("/dev/urandom").unwrap().read_exact(&mut v).unwrap();
    v
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let (socket, outdir) = (&args[1], Path::new(&args[2]));
    std::fs::create_dir_all(outdir).unwrap();
    let mut s = UnixStream::connect(socket).expect("broker socket");

    // 1. Honest start-of-day info: not Android, so os_version 0.
    let patch = std::env::var("LUMA_PATCHLEVEL").unwrap_or_else(|_| "202611".into()).parse().unwrap();
    call(&mut s, PerformOpReq::SetHalInfo(SetHalInfoRequest {
        os_version: 0, os_patchlevel: patch, vendor_patchlevel: patch * 100 + 1 }));
    let _ = call(&mut s, PerformOpReq::SetHalVersion(SetHalVersionRequest { aidl_version: 400 }));
    eprintln!("HAL info sent");

    // 2. RKP.
    let PerformOpRsp::RpcGenerateEcdsaP256KeyPair(kp) =
        call(&mut s, PerformOpReq::RpcGenerateEcdsaP256KeyPair(GenerateEcdsaP256KeyPairRequest { test_mode: false }))
        else { panic!("unexpected response") };
    let maced: MacedPublicKey = kp.maced_public_key;
    let attest_blob = kp.ret;
    eprintln!("RKP key pair generated");

    use ciborium::value::Value;
    let info = Value::Map(vec![
        (Value::Text("fingerprint".into()), Value::Text(std::env::var("LUMA_FINGERPRINT")
            .unwrap_or_else(|_| "luma/tokay/tokay:16/LUMA/arm2:user/release-keys".into()))),
        (Value::Text("id".into()), Value::Integer((u32::from_be_bytes(random(4).try_into().unwrap()) >> 1).into())),
        (Value::Text("version".into()), Value::Integer(1.into())),
    ]);
    let tmp = outdir.join("tmp");
    std::fs::create_dir_all(&tmp).unwrap();
    let geek: Value = ciborium::de::from_reader(&curl(&format!("{RKP}:fetchEekChain"), &cbor(&info), &tmp)[..]).unwrap();
    // [[curve, EEK chain]..., challenge, config?] (rkpd's CborUtils.parseGeekResponse)
    let challenge = match &geek {
        Value::Array(items) => match &items[1] { Value::Bytes(c) => c.clone(), _ => panic!("challenge") },
        _ => panic!("geek"),
    };
    eprintln!("RKP challenge: {} bytes", challenge.len());

    let PerformOpRsp::RpcGenerateCertificateV2Request(csr) = call(&mut s,
        PerformOpReq::RpcGenerateCertificateV2Request(GenerateCertificateRequestV2Request {
            keys_to_sign: vec![maced], challenge: challenge.clone() }))
        else { panic!("unexpected response") };
    std::fs::write(outdir.join("csr.cbor"), &csr.ret).unwrap();
    let url = format!("{RKP}:signCertificates?challenge={}&request_id={}", b64url(&challenge), b64url(&random(16)));
    let signed: Value = ciborium::de::from_reader(&curl(&url, &csr.ret, &tmp)[..]).unwrap();
    // [shared certificates, [unique certificate...]] (rkpd's CborUtils.parseSignedCertificates)
    let rkp_chain = match &signed {
        Value::Array(items) => {
            let shared = match &items[0] { Value::Bytes(b) => b.clone(), _ => panic!("shared") };
            let unique = match &items[1] { Value::Array(u) => match &u[0] { Value::Bytes(b) => b.clone(), _ => panic!("u") }, _ => panic!("unique") };
            [unique, shared].concat()
        }
        _ => panic!("signed"),
    };
    let rkp_certs = split_chain(&rkp_chain);
    eprintln!("RKP signed: chain of {} certificates", rkp_certs.len());

    // 3. Attested key, signed by the RKP attestation key.
    let app_id = {
        // AttestationApplicationId: SEQUENCE { SET { SEQUENCE { OCTET STRING name, INTEGER 1 } }, SET { OCTET STRING digest } }
        let name = b"org.projectluma.keymintattest";
        let pkg = [&[0x30, (name.len() + 5) as u8, 0x04, name.len() as u8][..], name, &[0x02, 0x01, 0x01]].concat();
        let set1 = [&[0x31, pkg.len() as u8][..], &pkg].concat();
        let dig = [&[0x04, 0x20][..], &[0u8; 32]].concat();
        let set2 = [&[0x31, dig.len() as u8][..], &dig].concat();
        let body = [set1, set2].concat();
        [&[0x30, body.len() as u8][..], &body].concat()
    };
    let challenge = random(32);
    std::fs::write(outdir.join("challenge.bin"), &challenge).unwrap();
    let now = now_ms();
    let params = vec![
        KeyParam::Purpose(KeyPurpose::Sign),
        KeyParam::Algorithm(Algorithm::Ec),
        KeyParam::EcCurve(EcCurve::P256),
        KeyParam::Digest(Digest::Sha256),
        KeyParam::NoAuthRequired,
        KeyParam::AttestationChallenge(challenge),
        KeyParam::AttestationApplicationId(app_id),
        KeyParam::CreationDatetime(DateTime { ms_since_epoch: now }),
        KeyParam::CertificateNotBefore(DateTime { ms_since_epoch: now - 86_400_000 }),
        KeyParam::CertificateNotAfter(DateTime { ms_since_epoch: now + 30 * 86_400_000 }),
    ];
    let PerformOpRsp::DeviceGenerateKey(key) = call(&mut s, PerformOpReq::DeviceGenerateKey(GenerateKeyRequest {
        key_params: params,
        attestation_key: Some(AttestationKey {
            key_blob: attest_blob, attest_key_params: vec![], issuer_subject_name: subject(&rkp_certs[0]) }),
    })) else { panic!("unexpected response") };

    // 4. Chain, leaf first.
    let mut chain: Vec<Vec<u8>> = key.ret.certificate_chain.into_iter().map(|c| c.encoded_certificate).collect();
    chain.extend(rkp_certs);
    for (i, c) in chain.iter().enumerate() {
        std::fs::write(outdir.join(format!("cert{i}.der")), c).unwrap();
    }
    println!("attested key generated; chain of {} certificates in {}", chain.len(), outdir.display());
}
