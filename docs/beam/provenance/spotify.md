# Provenance review: Spotify Connect bridge (librespot)

ADR-060 requires a written provenance review before a reverse-engineered
implementation ships: origin, licence, absence of vendor-confidential material,
and every embedded key or identifier. This covers `librespot` as packaged by
`packaging/rpm/librespot.spec` and run by `luma-beam-in-spotify`.

**Result: passes, with the Spotify terms caveat below.** No vendor device keys,
certificates or hardware identities are shipped or replayed. The receiver
announces itself as librespot.

## Origin

| | |
|---|---|
| Upstream | https://github.com/librespot-org/librespot |
| Release | `v0.8.0`, commit `d36f9f1907e8cc9d68a93f8ebc6b627b1bf7267d` (10 Nov 2025), the latest tag on 29 Nov 2026 |
| Archive | `librespot-0.8.0.tar.gz`, SHA-256 `0e4922997e1c67d27b3f50dcc388ecb8a3c08eba23b764879071f6e9e8c07ec7` (pinned in `scripts/packages/build-librespot.sh`) |
| Crates | 483 entries in `Cargo.lock`, all from crates.io; no git or path dependencies outside the workspace. Vendored per release for the x86_64 and aarch64 Linux targets with the packaged features only. |
| Features | `native-tls` (OpenSSL), `pulseaudio-backend` (PipeWire's pulse server), `with-avahi` (system avahi-daemon over the system bus), `with-libmdns` (built-in responder, used only when avahi-daemon is not running) |

librespot is an independent open source Spotify client and Connect receiver,
written from observation of the Spotify protocol (its `docs/` describe the
protocol as observed), started in 2015 by Paul Lietar and maintained since by
the librespot-org organisation. Its README carries the disclaimer that using it
with Spotify's service is "probably forbidden by them" and lists the receivers
built on it (raspotify, Spotifyd).

## Licence

librespot is MIT (`LICENSE`, "Copyright (c) 2015 Paul Lietar"). Every crate
statically linked into the binary with the packaged features, from
`%cargo_license_summary` on both CPUs:

| Licence expression (from `cargo2rpm license-summary`) | Notes |
|---|---|
| MIT; MIT OR Apache-2.0; Apache-2.0; Unlicense OR MIT; 0BSD OR MIT OR Apache-2.0; MIT OR BSD-3-Clause; BSD-2-Clause OR Apache-2.0 OR MIT; Apache-2.0 OR BSL-1.0; Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | permissive |
| BSD-3-Clause; (Apache-2.0 OR MIT) AND BSD-3-Clause | permissive |
| Unicode-3.0; (MIT OR Apache-2.0) AND Unicode-3.0 | permissive (ICU data) |
| Zlib; MIT OR Zlib OR Apache-2.0; Zlib OR Apache-2.0 OR MIT | permissive |
| MPL-2.0 | `symphonia` 0.5.5 and its Vorbis, Ogg, FLAC, MP3 and metadata crates (the audio decoder) |
| LGPL-3.0-or-later OR MPL-2.0 | `priority-queue` 2.7.0, taken under MPL-2.0 |
| MIT OR Apache-2.0 OR LGPL-2.1-or-later | `r-efi` 5.3.0, taken under MIT |

The same set on x86_64 and aarch64. All are permissive except MPL-2.0, a
file-level copyleft that is compatible with an MIT binary: the unmodified
symphonia and priority-queue sources ship in the SRPM's vendor archive. No GPL
crate is linked; the LGPL options are not taken. The full per-crate list ships as `LICENSE.dependencies` and
`cargo-vendor.txt` in the RPM, and every crate is a `bundled(crate(...))`
Provides.

## Vendor-confidential material

None found. The tree was searched for "Spotify AB", "confidential",
"proprietary" and "all rights reserved": no hits.

- **Protocol schemas.** `protocol/proto/` holds 399 protobuf definitions,
  marked "Extracted from: Spotify 1.2.52.442 (windows)". They are message
  layouts recovered from the descriptors that Spotify's publicly distributed
  client carries; they contain field names and numbers, no Spotify code and no
  keys. This is interface information needed for interoperability, not leaked
  material, but it is the part of librespot most clearly derived from
  Spotify's binaries.
- **Audio.** Tracks are AES-128-CTR encrypted. librespot asks Spotify's access
  point for each file's key over the authenticated session (`core/src/audio_key.rs`),
  as the official clients do; no content keys are embedded, extracted or
  shipped. Playback needs a Premium account.
- **No Spotify partner SDK material.** Hardware Spotify Connect devices use
  Spotify's embedded SDK and per-product keys under a partner agreement.
  librespot uses none of that: no eSDK, no product keys, no certificates.

## Embedded keys and identifiers

| Where | What | Assessment |
|---|---|---|
| `core/src/connection/handshake.rs` `SERVER_KEY` | 2048-bit RSA public key of Spotify's access points; verifies the server's signature over its Diffie-Hellman value | Public key, verification only. Not a secret. |
| `core/src/diffie_hellman.rs` `DH_PRIME`, `DH_GENERATOR` | 768-bit MODP prime and generator 2: the Oakley Group 1 prime of RFC 2409 section 6.1 | Published standard constant. Used for the access-point handshake and for the zeroconf credential blob exchange. |
| `audio/src/decrypt.rs` `AUDIO_AESIV` | Fixed 16-byte AES-CTR initial counter used with every per-file key | A nonce, not a key; useless without the per-file key from the server. |
| `core/src/config.rs` `KEYMASTER_CLIENT_ID` `65b708073fc0480ea92a077233ca87bd` | OAuth client ID of Spotify's desktop client; librespot's default on Linux, used for the session, client-token and the `--enable-oauth` sign-in | Public identifier (it appears in every OAuth URL). Not a device key or hardware identity. It is Spotify's own application ID, used without Spotify's authorisation: see terms. |
| `core/src/config.rs` `ANDROID_CLIENT_ID`, `IOS_CLIENT_ID` | OAuth client IDs of Spotify's Android and iOS apps | Compiled in but selected only when built for Android or iOS; never used by the Linux build. |
| `core/src/version.rs` `SPOTIFY_VERSION` 124200290, `SPOTIFY_SEMANTIC_VERSION` 1.2.52.442, `SPOTIFY_PROPERTY_SET_ID`, `SPOTIFY_MOBILE_*`, `SPOTIFY_SPIRC_VERSION` 3.2.6 | Version numbers and property-set hashes of the official client that librespot reports for protocol compatibility | Version strings, not keys. The user agent is `Spotify/124200290 Linux/0 (librespot)` and the build string is `librespot-<sha>`. |
| `core/src/login5.rs`, `core/src/util.rs` hashcash | Proof-of-work answer to the login5 challenge | Algorithm only, no constants beyond the challenge the server sends. |
| `core/src/authentication.rs` | PBKDF2-HMAC-SHA1 (256 rounds, salt = username) over the device ID, for credential blobs from zeroconf senders | Key derivation, no embedded secret. |
| `discovery/src/server.rs` getInfo | Answers `brandDisplayName` and `modelDisplayName` "librespot", the configured name, a random device ID per install, and an ephemeral DH public key | Honest identity: claims to be librespot, not a vendor device. |

ADR-060 forbids vendor device keys or identities and forged hardware identity;
ADR-059 section 6 says a bridge never claims to be a device it is not. The
receiver identifies itself as librespot under the name the person chose. The
one borrowed identity is Spotify's desktop application client ID towards
Spotify's servers, an application identifier that the service requires of
every client and that Spotify publishes in its own OAuth URLs. That is not a
device key, a certificate or hardware identity, so the review passes; it is
recorded here so the call can be revisited.

## Spotify's terms

Spotify does not authorise third-party clients of its streaming protocol.
Its user terms forbid reverse-engineering the service and using unofficial
means to access it, and librespot's own README says use is "probably
forbidden". Spotify has changed its login paths before (librespot 0.8 rejects
password login: "Password authentication no longer supported, use OAuth").
Practical position:

- the bridge needs the person's own Premium account, plays only what that
  account can play, and adds no access the account does not already have;
- Spotify can break or block third-party clients at any time; the bridge is
  then off, nothing else in Beam depends on it;
- account action against users of librespot-based receivers is possible under
  the terms; we know of none, and the risk sits with the account holder, so
  the bridge stays off until the person turns Beam receiving on (reach
  Nobody is the default) and is listed separately in Settings so it can be
  switched off alone;
- the revisit trigger is an official Spotify Connect partner agreement (eSDK),
  or a notice from Spotify.

## How Luma runs it

`luma-beam-in@spotify.service` runs librespot as a sandboxed user service
without the session bus, keyrings or home (`src/luma-beam-in/`). In room mode
without a room code it advertises `_spotify-connect._tcp` and never stores the
credentials a sender hands over; otherwise discovery is off and it runs only
with credentials the person's own account cached through `spotify-sign-in`
(Spotify's OAuth page in the person's browser). librespot itself never gets the
session bus, also during sign-in.
