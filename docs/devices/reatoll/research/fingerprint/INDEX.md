<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Fingerprint from Source — Index

Quick reference for the Goodix GF3626 fingerprint stack implementation.

## What This Is

Clean, reviewable source code for the Goodix GF3626 fingerprint sensor
(Realme 6 Pro / SM7125), reconstructed from the original Android
implementations. The code is organized for mainline Linux review.

## Quick Start

| I want to... | Go to |
|---|---|
| Understand the system architecture | [`docs/architecture.md`](docs/architecture.md) |
| Look up the TA protocol | [`docs/protocol.md`](docs/protocol.md) |
| See enrollment/auth flows | [`docs/flows.md`](docs/flows.md) |
| Understand the kernel interface | [`docs/kernel-interface.md`](docs/kernel-interface.md) |
| Review the kernel driver | [`kernel/goodix_fp_tee.c`](kernel/goodix_fp_tee.c) |
| Review the userspace daemon | [`daemon/src/`](daemon/src/) |
| Review the libfprint driver | [`libfprint/goodixqsee/goodixqsee.c`](libfprint/goodixqsee/goodixqsee.c) |
| Understand the original sources | [`analysis/`](analysis/) |

## Component Summary

### Kernel Driver (`kernel/`)

- **`goodix_fp_tee.c`** — Platform driver for `/dev/goodix_fp`
  - Power management (regulator)
  - Hardware reset (GPIO pulse)
  - IRQ forwarding (poll/read)
  - 4 functional ioctls (down from 15-20 vendor ioctls)
  - Mainline-style: miscdevice, gpiod, usleep_range, pm_wakeup_event

### Userspace Daemon (`daemon/`)

- **`src/protocol.h`** — Milan protocol definitions (LIVE-PROVEN layouts)
- **`src/transport.c`** — TEE transport (/dev/tee0 + /dev/teepriv0)
  - Session management, shared memory, command invocation
  - Boot cascade: HMAC relay → DETECT → INIT → 1104 → INIT_FINISHED → SCREEN_ON → irq_capture ×2 → SET_ACTIVE_GROUP
  - All high-level operations (enroll, authenticate, save, enumerate, etc.)
- **`src/supplicant.c`** — File service listener
  - Listener 0x0a: QSEE file service (libdrmfs grammar)
  - Listener 0x7000: GPFS sealed-object store
  - Single-namespace path mapping (critical for correctness)
- **`src/device.c`** — Device abstraction (biometryd-style)
  - Enrollment state machine (pre_enroll → HAT → enroll → IRQ pump → save)
  - Identify/verify state machine (authenticate → IRQ pump → match)
- **`src/dbus.c`** — D-Bus service (com.ubports.biometryd.* compatible)
- **`src/main.c`** — Daemon entry point
- **`src/goodixfpctl.c`** — CLI tool

### libfprint Driver (`libfprint/goodixqsee/`)

- **`goodixqsee.c`** — FpDevice subclass
  - Match-on-chip: TA does all matching, host only handles transport
  - FpiSsm state machines for async verify/identify/enroll
  - Fid encoding in FpPrint user-id (FP1- format)
  - Reuses transport/supplicant/protocol from daemon/

## Source Authority

The analysis identified which original sources are authoritative:

| Priority | Source | Status |
|----------|--------|--------|
| 1 | `route2-stack/` Python | LIVE-PROVEN wire formats |
| 2 | `r4-libfprint/goodixqsee/` C | LIVE-PROVEN C port |
| 3 | Kernel drivers + UAPI | Authoritative for kernel ABIs |
| 4 | FINGERPRINT-R2/R3/R4 docs | Live-run evidence |
| 5 | `src/goodixfpd/gf_ta_proto.h` | **EARLY GUESSES — WRONG** |

Section 10 of [`analysis/goodix-protocol.md`](analysis/goodix-protocol.md)
contains a 14-row correction table for the errors in priority 5.

## Key Protocol Facts

### Transport Header (64 bytes)
```
+0x00  payload_phys   (kernel-patched on Gen2)
+0x04  payload_len    (0xffffffff = TA refused/dead)
+0x08  seq
+0x0c  entry_type     (1=invoke, 2=user, 3=test, 4=dump)
+0x1c  result         (RSP: TA status)
+0x20  cmd            (command ID)
```

### Critical Framing Rules
- Payloads ≥ 0x60 bytes (except IRQ family)
- IRQ/WAKEUP frames: **EXACTLY 0x40 bytes** (0x60 crashes TA)
- irq_capture: 0x50000 bytes, persistent buffer, never cleared between polls

### Enrollment Completion
- Flip condition: **op == 52 && mode == 2**
- Finger ID: **u32 @ flip_payload + 0x4fcc4**
- SAVE wire: **gid @ +0x60, fid @ +0x64** (size 0x6c)

### Authentication
- **1064 = per-capture retry** — keep polling, do NOT cancel/re-arm
- **1009 = preprocess failed** — bounded cancel+re-arm (max 5)
- Match: **op == 52**, matched fid @ +0x4fcc4

### Boot Cascade (exact order)
```
109 (HMAC relay) → 1000 (DETECT) → 1001 (INIT) → 1104 (OTP)
→ 1005 (INIT_FINISHED) → 1017 (SCREEN_ON) → 1016 ×2 (irq_capture)
→ 1014 (SET_ACTIVE_GROUP)
```

## Building

### Kernel driver
```bash
# Add to kernel tree at drivers/misc/goodix_fp_tee.c
# Enable CONFIG_GOODIX_FP_TEE
make -C /lib/modules/$(uname -r)/build M=$PWD modules
```

### Daemon
```bash
cd daemon
meson setup build
ninja -C build
sudo ninja -C build install
```

### libfprint driver
```bash
# Copy goodixqsee/ into libfprint/libfprint/drivers/
# Add subdir('goodixqsee') to drivers/meson.build
meson setup build -Ddrivers=goodixqsee
ninja -C build
```

## File Counts

| Component | Files | Lines (approx) |
|-----------|-------|----------------|
| Kernel driver | 3 | ~500 |
| Daemon | 14 | ~3,500 |
| libfprint driver | 4 | ~800 |
| Documentation | 8 | ~2,000 |
| Analysis | 3 | ~1,500 |
| **Total** | **32** | **~8,300** |

## License

- Kernel driver: GPL-2.0
- Daemon: LGPL-3.0-or-later (derived from biometryd)
- libfprint driver: LGPL-2.1-or-later (derived from libfprint)
- Analysis/docs: CC-BY-4.0
