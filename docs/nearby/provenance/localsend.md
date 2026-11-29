# Provenance: LocalSend bridge

Bridge: `luma-nearby-bridge-localsend` (`src/luma-nearby-bridges/localsend/`), package
`luma-nearby-bridge-localsend`. Host contract: [bridges.md](../bridges.md) (bridge/1).

## Origin

A clean implementation, written for Luma, of the public LocalSend protocol v2 as documented in
[github.com/localsend/protocol](https://github.com/localsend/protocol) (README, protocol v2.x):

- discovery: UDP multicast announce on 224.0.0.167:53317 (`announce: true`), answered with
  `POST /api/localsend/v2/register` or a multicast reply (`announce: false`);
- transfer: HTTPS on port 53317 with a self-signed certificate; `prepare-upload`, `upload`, `cancel`,
  `register` and `info` under `/api/localsend/v2/`;
- the HTTPS fingerprint is the SHA-256 of the certificate.

Two behaviours the protocol README does not state were established by observing the official
LocalSend CLI 1.19.0 (official release `LocalSend-CLI-1.19.0-linux-x86-64.tar.gz` from
github.com/localsend/localsend, run as a black box on luma-build):

- its HTTPS server requests a TLS client certificate and closes connections that present none, so the
  bridge presents its own self-signed certificate when it connects;
- its fingerprint is the SHA-256 of the DER certificate in uppercase hex; the bridge announces the same
  form and pins a peer's certificate to the fingerprint it announced (compared case-insensitively).

## Licence

The bridge is Apache-2.0, like the rest of this repository. The protocol documentation is a
specification; no text or code from it is copied beyond protocol field names, paths and constants.

## What was not used

- No source code from the LocalSend app (Apache-2.0) or any LocalSend library or fork was copied,
  translated or consulted; the official app and CLI were used only as unmodified binaries to test
  interoperability.
- No vendor-confidential material: no private documentation, keys, certificates or reverse-engineered
  firmware. LocalSend has no vendor keys; every device uses its own self-signed certificate.

## Identity

The bridge makes a new self-signed certificate (RSA 2048, `openssl req -x509`) in a private temporary
directory each time it starts, so its LocalSend fingerprint does not outlive the bridge process. It
announces the host's device name, `deviceModel: "Luma"` and a LocalSend `deviceType` derived from the
host's device kind; it never claims to be another device.
