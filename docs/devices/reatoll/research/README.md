<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# reatoll firmware research

Binary-analysis research documentation for the Realme 6 Pro (SM7125,
reatoll) firmware components. Third-party notices remain controlling.
Direct decompilation-derived source and raw donor payloads are withheld
under [PROVENANCE-BLOCKED.md](PROVENANCE-BLOCKED.md); documentation labels
do not grant redistribution rights.

## Contents

| Directory | Component | Current evidence and limits |
|-----------|-----------|-----------------------------|
| `novatek/` | NT36672C touchscreen | Solver/semantic notes and tests; reported approximately 35.4% coverage, not a complete reconstruction |
| `goodix-ta/` | Goodix fingerprint TrustZone TA | Command/template protocol notes; core matching/crypto unreconstructed and derived sources withheld |
| `adsp-cdsp/` | Audio/Compute DSP | Extraction and interface notes plus headers with their controlling notices; not complete firmware source |
| `wcn3990/` | WiFi/BT combo chip | Architecture notes and structural generators; byte identity requires complete local inputs and references |
| `modem/` | Cellular baseband | Memory-map and QMI/DIAG/NV notes; derived C sources withheld and SIM-present identity persistence unproven |
| `fingerprint/` | Goodix fingerprint stack | Driver/daemon/protocol notes and static security regressions; on-device lockout and legitimate-unlock tests remain open |
| `camera/` | Camera userspace | Actual libcamera patch and pipeline skeleton; limited/default-camera evidence only, not a current six-camera pass |

## PAS-Locked Components

Several components are PAS-locked (Peripheral Authentication Service).
TrustZone verifies Qualcomm signatures against fused eFuses — custom
builds cannot be loaded on production devices. For these, this directory
contains partial research notes, not loadable replacements. Original signed
binaries are used for device operation. See `../BLOB_AUDIT.md` for the
component-by-component evidence status.

## Labeling

Labels describe observed derivation, not redistribution permission. Material
with direct decompilation derivation or raw donor payloads is withheld pending
maintainer/legal review; see [PROVENANCE-BLOCKED.md](PROVENANCE-BLOCKED.md).
No unsupported Apache-2.0 or new `LicenseRef` grant is applied to it.

## Limitations

- Coverage is partial for every proprietary component; no aggregate
  documentation-complete or source-complete percentage is claimed.
- Structural generators default to non-deployable placeholders. A skipped
  local comparison is not a byte-identity proof, and every attempted mismatch
  fails nonzero.
- Static source/tests do not establish current phone behavior. Fingerprint
  security, camera capture, modem/SIM persistence, Bluetooth pairing, and the
  full hardware gate require separate on-device evidence.
- Current-tree removal does not rewrite history. Historical binary/private
  material remains an external C4 blocker.
- External initramfs sources, kits, pull requests, and phone state have their
  own owners and are not verified or modified by these notes.
