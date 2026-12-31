<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Blob Audit — reatoll (Realme 6 Pro, SM7125)

Last updated: 2026-12-26 (camera status update appended; round-3 docs-honesty compliance audit dated 2026-12-25)

## Summary

No universal “from source”, “byte-identical”, or documentation-coverage
percentage is claimed. The deployed phone contains a mixture of historical
built payloads, stock signed firmware, generated data structures, and partial
research notes. Each row below states the evidence actually available in the
current repository; a build or hardware test was not rerun merely because a
document mentions it.

| Category | Current status |
|----------|----------------|
| Reviewable source/build inputs | Partial and component-specific; see the table below |
| Stock/PAS-locked proprietary firmware | Still required where hardware signature enforcement prevents replacement |
| Research documentation | Partial; direct decompilation-derived source and raw donor payloads are withheld under [PROVENANCE-BLOCKED.md](research/PROVENANCE-BLOCKED.md) |
| Fresh reproducibility and hardware qualification | Not established; external build, maintainer, and on-device gates remain open |

## Source and Payload Evidence

| Component | Current source/evidence | What is **not** claimed |
|-----------|-------------------------|--------------------------|
| Kernel and 806 modules | Current module-recipe pin `5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c` (manifest 1.22, `FULL_KERNEL_RECOMPILE=false`); superseded earlier recipe pin `925382a3f081ebb04c33f85c766df577346c8b6f`; deployed 1.20 head `7312d6fb603e6e0b9e4fde83a72f9923182cf26f`; live PR head observed 2026-12-24 `de8a43a0f14dd841f3d0190df5801f67817e1e0a` | That these heads are identical, that the intended upstream tag exists, or that a fresh build reproduces the deployed payload |
| DTB | PR #12 source and a recovered-lineage exception request | That the recovered/decompiled lineage is published, accepted upstream, or a qualified substitute |
| Initramfs | Repository overlay/build scripts plus separately owned external ramdisk sources | That every external source is in this repo or that current phone/initramfs state matches the repo; owner verification is required |
| GPU GMU/SQE (`a630_gmu.bin`, `a630_sqe.fw`) | Deployed firmware entries and package recipe | Previously cited generator scripts are absent from the current tree; no current byte-exact generator claim |
| regulatory.db | Deployed regulatory data | A fresh wireless-regdb build was not rerun in round 2 |
| WCN3990 `firmware-5.bin` | `research/wcn3990/generators/gen_firmware_5.py` and optional ignored local reference | Unconditional byte identity; `make verify` skips an unavailable reference and fails an attempted mismatch |
| WCN3990 `crnv21.bin` | Zeroed 44-tag/section-2 structural template and validated complete local JSON input | Deployability, tracked donor calibration, or byte identity from only a BD_ADDR override |
| WCN3990 `board-2.bin` | `gen_board2.py` with local extracted JSON and local reference | Tracked inputs or universal reproducibility |
| Camera stack | Actual libcamera patch, pipeline skeleton, and notes under `research/camera/` | That all six cameras capture, that the pipeline skeleton is complete, or that missing IPA/WirePlumber files are in this tree |
| Fingerprint userspace | Reviewable driver/daemon notes and the regenerated libfprint patch with static C1 regressions | Wrong-finger lockout persistence, legitimate-unlock recovery, or other on-device security proof |

See [BUILD.md](BUILD.md) for the four distinct kernel heads and the blocked
upstream tag. See `research/wcn3990/generators/README.md` for the complete
local-input format and verification semantics.

## Mandatory Vendor Blobs (Impossible to Replace Without Vendor Signing Keys)

The following blobs are locked by hardware signature enforcement — TrustZone
(QSEE) PAS authentication, peripheral mask ROM, ABL verification, or a
signed-regulatory-database check. No clean-room or source-built replacement
can be loaded without the vendor's private signing keys. This is a hardware
constraint, not a claim that the firmware is documented or redistributable.

| Blob | Lock mechanism | Why replacement is impossible without vendor keys | Current documentation/status |
|------|---------------|---------------------------------------------------|------------------------------|
| `modem.mbn` | PAS ID 4 via Modem PBL/MBA | Modem PBL (Primary Boot Loader) and MBA (Modem Boot Authenticator) verify the modem image signature chain rooted in Qualcomm fused keys | Partial notes in `research/modem/`; derived C sources withheld; no SIM-present identity/persistence proof |
| `adsp.mbn` | TrustZone PAS ID 1 | QSEE authenticates the ADSP image against the PAS 1 certificate before allowing the remoteproc to boot | Partial notes in `research/adsp-cdsp/` |
| `cdsp.mbn` | TrustZone PAS ID 18 | QSEE authenticates the CDSP image against the PAS 18 certificate before allowing the remoteproc to boot | Partial notes in `research/adsp-cdsp/` |
| `slpi.mdt` | TrustZone PAS ID 12 | QSEE authenticates the SLPI (Sensor Low Power Island) image against the PAS 12 certificate | Listed in firmware.manifest; no reconstruction notes |
| `npu.mdt` | TrustZone PAS ID 23 | QSEE authenticates the NPU image against the PAS 23 certificate | Listed in firmware.manifest; no reconstruction notes |
| `venus.mbn` + `venus.b00`-`b04` | TrustZone PAS ID 9 | QSEE authenticates the Venus video decoder/encoder firmware against the PAS 9 certificate; split image segments each verified | Listed in firmware.manifest; no reconstruction notes |
| `a615_zap.mbn` | GPU secure-mode verification | The Adreno GPU secure-mode zap shader is authenticated by the GPU's own secure processor; unsigned zap images are rejected at GPU init | No dedicated zap reconstruction tree exists; understanding is minimal |
| `wlanmdsp.mbn` | TrustZone PAS ID 6 (WCNSS) | QSEE authenticates the WCNSS (WLAN/BT combined subsystem) image against the PAS 6 certificate | Partial notes in `research/wcn3990/` |
| `crbtfw21.tlv` | WCN3990 mask ROM signature check | The WCN3990 Bluetooth controller mask ROM verifies the patch TLV signature before applying it; unsigned patches are ignored | Partial BT patch notes in `research/wcn3990/bt-patch/` |
| `goodixfp.b00`-`b07` + `goodixfp.mdt` | QSEE Trusted Application loader | The Goodix fingerprint TA is loaded by QSEE's TA loader, which verifies the TA signature against Qualcomm's trusted-app certificate chain | Partial notes in `research/goodix-ta/`; derived sources withheld; core matching/template/crypto unreconstructed |
| `keymaster64.*` | QSEE Trusted Application loader | The Keymaster TA is loaded by QSEE's TA loader with the same signature enforcement as other trusted applications | Listed in firmware.manifest; no reconstruction notes |
| stock `dtbo` | ABL (Android Boot Loader) verification + device safety law | The ABL verifies the DTBO image against the vendor's AVB chain; the project's safe-flash law also mandates the stock DTBO stay untouched (md5 `2f329d4db1202b78162f5e6de70fa3a1`) | Stock DTBO preserved per device.toml `preserve` list and INSTALL.md |
| `regulatory.db.p7s` | `wireless-regdb` signature | The kernel's regulatory daemon verifies the regulatory database PKCS#7 signature against the wireless-regdb public key; unsigned or mis-signed databases are rejected | Deployed regulatory data; a fresh wireless-regdb build was not rerun |

“Documentation exists” means only that notes exist. It does not mean full
coverage, independent clean-room provenance, or permission to redistribute.

## Stock-Identical Copies Mislabeled as "Source-Built" vs Actual Source-Built Replacements

Two categories of firmware files must not be conflated:

### Stock-identical copies mislabeled as "source-built"

The following files in the external kits `kit-source-built-r3` and
`source-built-kit-r2` are **byte-identical copies of stock vendor-extracted
blobs**, not source-built replacements. The "source-built" label on the kit
name is inaccurate for these files:

| File | Actual provenance |
|------|-------------------|
| `a630_gmu.bin` | Stock vendor-extracted Adreno GMU microcode; byte-identical to the phone firmware store copy |
| `a630_sqe.fw` | Stock vendor-extracted Adreno SQE microcode; byte-identical to the phone firmware store copy |
| `novatek_nt36672c_jdi_fw.bin` | Stock vendor-extracted Novatek touch firmware; byte-identical to the phone firmware store copy |
| `goodixfp.mdt` | Stock vendor-extracted Goodix TA metadata; byte-identical to the phone firmware store copy |

These files are properly handled as external inputs (origin, license review,
SHA-256 verification at build time). They are **not** evidence of a
source-built firmware capability.

### Actual (untested) source-built functional replacements

The following files are genuine source-built artifacts intended as functional
replacements. They are **untested on hardware** and carry no deployment claim:

| File | Intended replacement for | Status |
|------|--------------------------|--------|
| `a630_gmu_functional.bin` | `a630_gmu.bin` (Adreno GMU) | Source-built functional replacement; not hardware-tested; not deployed |
| `goodixfp-functional.so` | Goodix fingerprint TA functionality | Source-built functional replacement; not hardware-tested; not deployed |

### Donor pmOS initramfs dependency

The boot image initramfs still starts from the pinned **binary** postmarketOS
donor ramdisk plus a reviewable Luma overlay. This is not a from-source
initramfs. The donor and its cleaned derivative are external inputs whose
provenance is recorded separately; see BUILD.md for the pinned SHA-256 values.

### Beta 2 camera still-capture blocker (2026-12-25) — RESOLVED 2026-12-26

On the first Beta 2 boot, all six registered libcamera IDs reached `PLAYING`
and streamed real frames in bounded five-second tests. However, the post-reboot
libcamera recheck was **blocked**: the existing WirePlumber video-capture
process and `prairie-camera` app held `/dev/media0` and `/dev/video0`, and
libcamera reported busy links / no available cameras. Those consumers were
left untouched. This is **unresolved, not a confirmed camera regression**.
First-boot six-camera frame counts remain first-boot evidence only. Visual
camera approval and still-capture verification remain open hardware gates.

**Resolved 2026-12-26:** live verification inside the real
`org.projectluma.Camera` Flatpak sandbox confirms all **6/6 cameras are working
and correctly oriented**: all viewfinders render upright portrait `720x1280`,
saved stills are upright, and the authoritative DT rotations are
`s5kgw1=270`, `s5k3m5=90`, `hi846=270`, `gc2375h=90`, `imx471=270`,
`gc8054=90`. The `strip_image_orientation_tag()` fix in `camera_backend.py`
removes the `pipewiresrc` orientation tag that `gtk4paintablesink` was applying
in addition to the app's `videoflip`. Evidence:
`build/orch-20261226/r3/reports/r3-cam-capture-audit.md`,
`r3-fix-camera-tagstrip.md`, `r3-final-deploy-verify.md`,
`build/orch-20261226/r4/reports/r4-final-deploy-verify.md`.

## Limitations

- **Goodix fingerprint TA:** the core matching algorithm, complete template
  format, and crypto key derivation remain unreconstructed. Direct
  decompilation-derived source is withheld pending maintainer/legal review.
- **Modem:** only a fraction of the approximately 59 MB firmware is analyzed.
  The identity path needs maintainer hand review and SIM-present testing.
- **ADSP/CDSP and WCN3990:** interface notes and structural generators are
  incomplete and are not loadable firmware replacements.
- **GPU:** no current GMU/SQE generator or dedicated a615 zap reconstruction
  is present; earlier byte-exact statements are not revalidated here.
- **Camera:** earlier evidence in this audit supported only limited/default
  camera bring-up; that limitation was superseded by live 6/6 camera
  verification on 2026-12-26 (see the resolved blocker above). The dedicated
  pipeline files are a skeleton and several files mentioned by older notes are
  absent; this source-tree limitation is separate from the live capture and
  orientation pass.
- **Fingerprint security:** static patch checks do not replace repeated
  wrong-finger, restart, transport-close, TA-reload, and legitimate-unlock
  tests on the phone.
- **Provenance and history:** current-tree removal does not rewrite Git
  history. Binary/private historical material remains a separate external C4
  blocker; no history rewrite was performed.
- **External state:** no phone, external kit, initramfs source, pull request,
  or Git ref was changed during this documentation review.

## PAS ID Reference (SM7125)

| Subsystem | PAS ID | Firmware |
|-----------|--------|----------|
| Modem | 4 (MBA/PBL path) | `modem.mbn` |
| ADSP | 1 | `adsp.mbn` |
| CDSP | 18 | `cdsp.mbn` |
| SLPI | 12 | `slpi.mdt` |
| WCNSS (WLAN/BT) | 6 | `wlanmdsp.mbn` |
| NPU | 23 | `npu.mdt` |
| Venus | 9 | `venus.mdt` |
