<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# System Architecture

## Overview

The Goodix GF3626 fingerprint stack for the Realme 6 Pro consists of five
layers, from hardware to desktop integration:

```
┌─────────────────────────────────────────────────────────────┐
│  Desktop Environment (GNOME / KDE Plasma Mobile)            │
│    ↓ D-Bus (net.reactivated.Fprint)                         │
│  fprintd                                                     │
│    ↓ libfprint API                                          │
│  libfprint driver (goodixqsee)                              │
├─────────────────────────────────────────────────────────────┤
│  OR: biometryd-compatible daemon (D-Bus com.ubports.biometryd)│
│    ├── Device abstraction                                    │
│    ├── TemplateStore (enroll/list/remove/clear)             │
│    ├── Identifier (identify_user)                            │
│    └── Operation state machine                               │
├─────────────────────────────────────────────────────────────┤
│  Transport layer                                             │
│    ├── TEE client (/dev/tee0) — session, invoke, shm        │
│    ├── TEE privileged (/dev/teepriv0) — TA load, supplicant  │
│    └── Sensor (/dev/goodix_fp) — power, reset, IRQ          │
├─────────────────────────────────────────────────────────────┤
│  Kernel                                                      │
│    ├── goodix_fp_tee.c — misc device, regulator, GPIO, IRQ  │
│    └── qcom_qseecom (TEE) — mainline TEE subsystem          │
├─────────────────────────────────────────────────────────────┤
│  TrustZone (secure world)                                    │
│    └── goodixfp TA — Milan protocol, imaging, matching,     │
│        template sealing (GPFS)                               │
├─────────────────────────────────────────────────────────────┤
│  Hardware                                                    │
│    └── Goodix GF3626 sensor (SPI, secure world only)        │
└─────────────────────────────────────────────────────────────┘
```

## Layer Details

### 1. Kernel Driver (`goodix_fp_tee.c`)

A misc device (`/dev/goodix_fp`) that handles:
- **Power**: L18 regulator enable/disable
- **Reset**: GPIO toggle (tlmm92)
- **IRQ**: GPIO interrupt forwarding (tlmm90), poll()-able
- **SPI clock**: Enable/disable (no-op in TEE mode, kept for ABI compatibility)

The kernel never sees image data — SPI belongs to the secure world.

**UAPI**: 4 functional ioctls + read/poll for IRQ counting.

### 2. TEE Transport

Two device nodes from the mainline TEE subsystem with qcom_qseecom:
- `/dev/tee0` — client context: session management, command invocation, shared memory
- `/dev/teepriv0` — privileged context: TA loading (via `request_firmware`), supplicant

**Key ioctls**: `TEE_IOC_VERSION`, `TEE_IOC_SHM_ALLOC`, `TEE_IOC_OPEN_SESSION`,
`TEE_IOC_INVOKE`, `TEE_IOC_CLOSE_SESSION`, `TEE_IOC_SUPPL_RECV`, `TEE_IOC_SUPPL_SEND`

### 3. Milan Protocol

The wire protocol between userspace and the goodixfp TA. Two header layers:

- **Transport header** (64 bytes): physical address, length, sequence, entry type,
  command ID, result
- **Payload header** (16 bytes): reset flag, target domain, sub-command, result mirror

Commands are grouped by entry type:
- Entry 1 (invoke): biometric operations (1000-1104)
- Entry 2 (user): HMAC key relay (109), get_id_list (103)
- Entry 3 (test): factory test commands
- Entry 4 (dump): template/data dump commands

### 4. Supplicant

The TA has no filesystem access. It issues listener requests that a userspace
supplicant serves:

- **Listener 0x0a**: QSEE file service (libdrmfs grammar, POSIX-like operations)
- **Listener 0x7000**: GPFS sealed-object store (template persistence)

The supplicant maps TA paths to host paths under `/var/lib/goodixfp/`.

### 5. Userspace Daemon

Two options:

**a) biometryd-compatible daemon** — D-Bus service exposing
`com.ubports.biometryd.*` interfaces. Architecture modeled after UBports
biometryd: Device → TemplateStore/Identifier/Verifier → Operation state machine.

**b) libfprint driver** — Native `FpDevice` subclass for direct integration
with fprintd. Uses FpiSsm (state machine) for async operations.

### 6. TrustZone TA (goodixfp)

The secure application running in QSEE. Responsible for:
- Sensor initialization and configuration
- Image capture and preprocessing
- Feature extraction and matching
- Template sealing and storage (via GPFS listener)
- HMAC key management (via keymaster TA)

The TA is a signed binary (`.mdt` + `.bNN` segments) loaded by the kernel
via `request_firmware`.

## Data Flow: Enrollment

```
User touches sensor
  → Sensor IRQ (gpio90)
    → Kernel IRQ handler
      → /dev/goodix_fp poll() wakes
        → Daemon sends GF_CMD_IRQ (1016) to TA
          → TA captures image, extracts features
            → TA updates enroll state machine
              → On completion (op=52, mode=2):
                → fid written to shared buffer @ +0x4fcc4
                  → Daemon reads fid
                    → Daemon sends GF_CMD_SAVE (1012)
                      → TA seals template
                        → TA issues GPFS write (listener 0x7000)
                          → Supplicant writes finger_<gid>_<slot>.so
                            → Daemon sends GF_CMD_POST_ENROLL (1008)
```

## Data Flow: Authentication

```
User touches sensor
  → Sensor IRQ
    → Daemon sends GF_CMD_IRQ (1016)
      → TA captures image, matches against enrolled templates
        → On match (op=52):
          → matched fid written @ +0x4fcc4
            → Daemon reads fid, compares to candidates
              → Reports match/no-match to caller
        → On no-match (result=1064):
          → TA stays armed, daemon keeps polling
```

## Threading Model

### Daemon
- Main thread: D-Bus message loop (GLib main context)
- Worker thread: Operation execution (enroll/identify state machines)
- Supplicant thread: Blocking TEE_IOC_SUPPL_RECV loop

### libfprint driver
- libfprint serializes device actions — no extra locking needed
- Supplicant runs on a private thread (owned by the driver)
- IRQ polling via FpiSsm timeouts (non-blocking)

## Security Model

- Templates are sealed inside the TEE (device-bound, encrypted)
- Template bytes never cross to userspace — only numeric fids
- HMAC key obtained from keymaster TA (hardware-backed)
- HAT (Hardware Auth Token) proves enrollment authorization
- Client-side lockout: 5 fails → 30s, 10 fails → permanent
