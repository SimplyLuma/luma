<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Fingerprint from Source — Goodix GF3626 (Realme 6 Pro / SM7125)

Clean, reviewable source code implementation of the Goodix GF3626 fingerprint
stack for mainline Linux, derived from the original Android implementations.

## Overview

This directory contains a from-source reconstruction of the fingerprint stack
for the Realme 6 Pro (RMX2061, SM7125 "Nura/reatoll"). The sensor is a Goodix
GF3626 connected via SPI, operated through a Qualcomm QSEE TrustZone application
(`goodixfp`). The original Android stack consists of:

```
Android Framework
  → fingerprint HAL (libgf_hal_G3.so)
    → QSEECom client library
      → /dev/goodix_fp (kernel: power/reset/IRQ)
      → /dev/qseecom (kernel: TEE transport)
        → goodixfp TA (TrustZone secure app)
          → Sensor (SPI, secure world only)
```

This project recreates each layer as clean, reviewable source code suitable
for mainline Linux review.

## Directory Structure

```
fingerprint-from-source/
├── README.md                  # This file
├── analysis/                  # Analysis of original sources
│   ├── biometryd-architecture.md    # UBports biometryd daemon analysis
│   ├── goodix-protocol.md           # TA protocol & implementation analysis
│   └── spi-driver-analysis.md       # SPI driver & firmware analysis
├── reference/                 # Original source materials (read-only)
│   ├── goodix-fp-spi-linux-master/  # Goodix SPI driver (GitHub)
│   ├── fp-inv-pack/                 # Fingerprint investment pack
│   ├── fp_decomp.c                  # Decompiled Android HAL
│   └── ta_decomp.c                  # Decompiled TrustZone app
├── docs/                      # Design documentation
│   ├── architecture.md        # System architecture
│   ├── protocol.md            # Milan TA protocol specification
│   ├── kernel-interface.md    # Kernel UAPI specification
│   └── flows.md               # Enrollment & authentication flows
├── kernel/                    # Kernel driver (cleaned up)
│   ├── goodix_fp_tee.c        # Sensor power/reset/IRQ driver
│   ├── goodix_fp_tee.h        # UAPI header
│   └── README.md
├── daemon/                    # Userspace daemon (based on biometryd)
│   ├── src/
│   │   ├── main.c             # Entry point
│   │   ├── daemon.c/.h        # Daemon core
│   │   ├── transport.c/.h     # TEE/qseecom transport
│   │   ├── protocol.c/.h      # Milan protocol implementation
│   │   ├── supplicant.c/.h    # File service listener
│   │   ├── device.c/.h        # Device abstraction
│   │   ├── operation.c/.h     # Operation state machine
│   │   ├── enroll.c/.h        # Enrollment flow
│   │   ├── identify.c/.h      # Identify/verify flow
│   │   ├── template_store.c/.h # Template management
│   │   ├── dbus.c/.h          # D-Bus IPC (biometryd-compatible)
│   │   └── config.c/.h        # Configuration
│   ├── meson.build
│   └── README.md
├── libfprint/                 # libfprint driver (based on r4-libfprint)
│   ├── goodixqsee/
│   │   ├── goodixqsee.c       # FpDevice implementation
│   │   ├── goodixqsee.h
│   │   ├── goodixqsee_transport.c/.h
│   │   ├── goodixqsee_supplicant.c/.h
│   │   └── meson.build
│   └── README.md
└── tools/                     # CLI utilities
    ├── goodixfpctl.c          # Command-line tool
    └── README.md
```

## Source Authority

Not all original sources are equally accurate. The analysis identified which
sources are live-proven on device vs. early guesses:

| Priority | Source | Status |
|----------|--------|--------|
| 1 | `route2-stack/` Python (in realme-6-pro-nura) | LIVE-PROVEN wire formats |
| 2 | `r4-libfprint/goodixqsee/` C driver | LIVE-PROVEN C port |
| 3 | Kernel drivers + UAPI headers | Authoritative for kernel ABIs |
| 4 | FINGERPRINT-R2/R3/R4 docs | Live-run evidence |
| 5 | `src/goodixfpd/` (gf_ta_proto.h) | EARLY GUESSES — many layouts WRONG |

This implementation uses priorities 1-4 as authoritative and corrects the
errors found in priority 5 (see `analysis/goodix-protocol.md` section 10).

## Key Design Decisions

1. **TEE mode (not REE/SPI)**: The GF3626 on this device operates in TEE mode —
   the TrustZone TA does all imaging and matching. The kernel driver only
   handles power, reset, and IRQ forwarding. Raw SPI access is secure-world
   only.

2. **Gen2 TEE transport**: Uses mainline `/dev/tee0` + `/dev/teepriv0` with
   the qcom_qseecom TEE driver (impl_id=5), not the vendor `/dev/qseecom`.

3. **D-Bus IPC (biometryd-compatible)**: The daemon exposes the same D-Bus
   interfaces as UBports biometryd (`com.ubports.biometryd.*`), enabling
   reuse of existing client libraries and QML bindings.

4. **libfprint integration**: A native libfprint driver enables fprintd,
   PAM, GNOME, and KDE Plasma Mobile integration.

5. **Match-on-chip**: Templates never leave the TEE. The host only stores
   numeric finger IDs (fids) and metadata.

## Building

See the README in each subdirectory for build instructions.

## License

The cleaned-up source code is derived from:
- biometryd: LGPL-3.0 (Canonical/UBports)
- goodix-fp-spi-linux-master: GPL-2.0
- libfprint: LGPL-2.1
- Original research: realme-6-pro-nura project

Each file carries its own license header.

## Limitations

The fingerprint stack documentation is partial. The Goodix TA core
algorithm is unreconstructed (see `../goodix-ta/README.md` Limitations).
Kernel driver and userspace daemon documentation covers the interfaces,
not a full implementation.
