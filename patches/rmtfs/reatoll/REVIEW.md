<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# reatoll rmtfs identity path — maintainer review cover letter

**Status: NEEDS MAINTAINER DECISION. No maintainer hand review, own-commit
adoption, production acceptance, or SIM-present persistence proof has occurred.**

This document is the smallest repo-side review separation available without
committing or changing phone state. It does not remove required modem
functionality and is not a substitute for the hand review required by
`docs/devices.md` step 5.

## Existing review artifacts

1. `0001-reatoll-oem-nv-shadow.patch` maps the Oppo/Realme NV partitions and
   adds RAM-shadow handling. It also contains the `/oppo/oem_partion` mapping
   and helper needed by the second patch; reviewers must include those hunks
   in the identity review rather than treating the whole file as unrelated
   transport code.
2. `0002-reatoll-oem-partion-synthesis.patch` contains the synthesized response,
   SoC-serial/`dev4` handling, and factory-signed NV 550 boot-restore dependency.
   This is the identity-restoration review unit.
3. `src/rmtfs-reatoll/rmtfs.service.d/10-oppostanvbk.conf` ships exactly
   `rmtfs-reatoll -r -P -s -v`. The spec and build recipe now assert that
   command and reject writable mode. Fedora 44 places the payload at
   `%{_sbindir}` (`/usr/bin`); the validated `/usr/sbin` ExecStart path
   requires the target usr-merge `/usr/sbin -> bin` alias, which remains a
   staging-deployment check.

The two format-patch artifacts are separate files, but the pull request that
contains them is not evidence of separate adopted commits. During adoption,
the maintainer must create and review the identity change as its own commit
with this cover letter, preserving genuine authorship and required sign-offs.
The editor has not created commits, added sign-offs, or retargeted a PR.

## What the identity path reads

- The first four raw bytes of `/sys/devices/soc0/serial_number` for `dev4`, or
  the explicit `RMTFS_OEM_DEV4` test override.
- The `oppodycnvbk` and `oppostanvbk` partition slices at offset `0x200`, with
  lengths 78,336 and 80,896 bytes, using `O_RDONLY`/`pread`.
- Explicit `RMTFS_OEM_DYC`/`RMTFS_OEM_STA` local test inputs or the documented
  fallback files when partitions are unavailable.
- Other partition contents through read-only descriptors and in-memory shadows
  under the shipped `-r` mode.

Round 2 removed the numeric serial example and derived-value/local-path log
disclosures. The restore data path itself is unchanged.

## What it writes

- The synthesized response is written to the modem-allocated DMA buffer through
  the normal `rmtfs_mem_write` shared-memory path.
- Modem file writes under `-r` go only to RAM shadows; partition backing is
  read-only and sync does not write block devices.
- The synthesis does not write the source partitions, fallback inputs, or disk.

Runtime NV/calibration writes therefore do not persist across reboots. This is
a behavioral trade-off, not proof that identity restoration is unnecessary.

## Why stock `rmtfs -r` is claimed to be insufficient

The stock modem firmware requests `/oppo/oem_partion` and expects the
synthesized container/trailer response. The patch comments and earlier
bring-up identify the trailer's `dev4` field as gating the factory-signed NV
550 restore path. Stock `rmtfs -r` does not provide that Oppo/Realme mapping
and response. This justification is **evidence for review, not maintainer
acceptance or proof of production necessity**.

Earlier no-SIM bring-up observed the container reads, accepted iovec, and an
IMEI readable, with modem state `failed/sim-missing`. It did not test
registration, data attach, or SIM-present persistence across reboots.

## Required maintainer actions

1. Hand-review every identity-related hunk in both patches, including the
   mapping/helper in patch 1, and record the decision in the adopting PR.
2. Adopt the identity restoration as its own commit with an accurate
   read/write/justification description; do not attribute a review or sign-off
   to anyone who did not perform it.
3. Decide explicitly whether to accept this path, replace it with a bounded
   recovery design, or remove it with a demonstrated functional alternative.
   The editor has not chosen among those external decisions.
4. Test with a SIM inserted across repeated reboots while `-r` remains active;
   verify identity persistence, registration/data attach, and runtime NV
   behavior before production images.
5. Keep serial values, derived `dev4`, IMEI/ICCID, calibration, and local input
   paths out of source, logs, and public reports.
