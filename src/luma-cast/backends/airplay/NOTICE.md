<!-- SPDX-License-Identifier: MPL-2.0 -->
# luma-cast-airplay — licensing and provenance

**License:** MPL-2.0. luma-cast and its protocol backends are Luma operating
system product services, which the owner's licensing decision (2026-09-15)
places under MPL-2.0; only the developer kit API `luma_appkit.cast` is
Apache-2.0. These files were first written as Apache-2.0 on an unpublished
branch and were relicensed by their author's project before publication. The
canonical MPL-2.0 text is shipped with the package.

## Provenance of the interoperability logic

All source in this backend is **Luma-original, clean-room** work. No third-party
source is copied or vendored. Media and audio sessions call **pyatv** as an
unmodified runtime library (below); the hand-written protocol modules remain for
the gated screen path and `tools/airplay_probe.py`. The AirPlay protocol behaviour was implemented
from public documentation and **cross-checked** (not copied) against these
projects, recorded here for counsel:

- **pyatv** (MIT, postlund/pyatv, v0.18.0) — reference for the pairing message
  flow (transient/HAP/legacy), the `shk` audio key, and the `/play` request
  shape for the hand-written modules. No pyatv code is copied into this
  backend; `atv.py` imports pyatv at run time.
- **pair_ap** (MIT, ejurgensen/pair_ap) — reference for HAP/transient pairing
  and ChaCha20 framing.
- **OwnTone** (GPL-2.0) and **akustikrausch/airplay2-sender-cpp** (Apache-2.0)
  — reference for AirPlay 2 audio; no code copied.
- **UxPlay** (GPL-3.0, FDH2/UxPlay) — used only as a **separate receiver
  process** for testing. Not linked, not vendored. Reading its receiver code
  informed what a sender must send (e.g. the mirror stream key derivation in
  `mirror.py`, which matches the receiver's own derivation).

## What is deliberately NOT here

- **No FairPlay / playfair / SAP material.** The `playfair` decryptor
  (GPL-3.0, Apple-derived, receiver-side) is **not** vendored. No FairPlay
  sender white-box tables or Apple ARM64 code snapshots (as found in
  doubletake/airfry/objevovat) are present. `mirror.py` implements only the
  open stream framing/cipher and **refuses to run** because it would need a
  FairPlay `ekey` we will not produce — see `docs/research/airplay-sender.md`.
- **No Apple keys or code extracted from Apple binaries.**

## pyatv (runtime dependency, MIT)

`atv.py` uses python3-pyatv 0.18.0 (MIT, postlund/pyatv; packaged by Luma from
the PyPI sdist, see packaging/rpm/python-pyatv.spec) for HAP PIN pairing,
transient and HAP pair-verify, AirPlay `/play` and AirPlay 2 / RAOP audio.
pyatv contains no FairPlay material and no Apple keys; it implements the open
HAP pairing and the unencrypted-payload `/play` and audio paths only.

pyatv 0.18.0 fills the AirPlay 2 SETUP and `/play` bodies with an iPhone model,
iPhone OS name and version and a fixed sender address. Luma does not present
another vendor's hardware identity (ADR-060): `atv.install_identity()` rewrites
those keys (`model`, `name`, `osName`, `osVersion`, `osBuildVersion`, `deviceID`,
`macAddress`, `SenderMACAddress`, `clientBundleID`, `clientProcName`) to Luma's
own values before anything is sent, and pyatv's pairing/info settings are set to
the same values. The sender address is a locally administered value derived
from /etc/machine-id. Protocol version strings (`User-Agent: AirPlay/…`,
`sourceVersion`) are left as pyatv sends them: they select protocol behaviour
and name no device. `tests/test_atv.py` runs pyatv's own SETUP and `/play`
builders and fails if an iPhone identity reaches the wire.

## Runtime dependencies (all standard, upstream-licensed)

python3-pyatv (MIT) and its dependencies, python3-cryptography (Apache-2.0/BSD), python3-zeroconf (LGPL-2.1), GStreamer
(LGPL-2.1), python3-gobject (LGPL-2.1), python3-secretstorage (BSD). None is
modified; each keeps its upstream license.
