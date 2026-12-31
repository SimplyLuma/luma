<!-- SPDX-License-Identifier: CC-BY-4.0 -->

> **Provenance blocker:** direct decompilation-derived source material is withheld from the current tree pending maintainer/legal review. See [`PROVENANCE-BLOCKED.md`](../PROVENANCE-BLOCKED.md). These notes are not a license grant or a buildable-source claim.

# Modem Firmware Architecture — Realme 6 Pro (SM7125, reatoll)

> **CLASSIFICATION: Clean-room documentation derived from binary analysis.**
> This document describes the architecture of the Qualcomm MPSS (Modem Processor SubSystem)
> firmware as observed through binary analysis of `modem.mdt` / `modem-code.elf` and
> cross-referenced with open-source host-side protocol implementations.
> It is **NOT** original Qualcomm source code and **CANNOT** be compiled and loaded
> due to PAS (Peripheral Authentication Service) signing requirements.

---

## 1. Overview

| Property | Value |
|----------|-------|
| **SoC** | Qualcomm SM7125 (Snapdragon 720G) |
| **DSP Core** | Hexagon 692 (QDSP6 V66 ISA, HVX V66, HMX) |
| **RTOS** | QuRT (Qualcomm proprietary real-time OS) |
| **Modem** | Snapdragon X15 LTE (Cat 15 DL / Cat 13 UL) |
| **Image format** | MDT (split ELF32) — header + `.b00`–`.b27` segment files |
| **Entry point** | `0x86000000` (physical) / `0xc00e0000` (Hexagon virtual) |
| **Total size** | ~59.1 MiB across 28 segment files |
| **Load address** | Physical `0x86000000` – `0x8d57c000` (132 MB carveout) |
| **Authentication** | PAS via TrustZone (QSEE) — MBA/PBL path for modem |

---

## 2. Memory Map (from `modem.mdt` program headers)

The modem firmware is described by an ELF32 header (`modem.mdt`, 9,100 bytes) with
31 program headers. The first two `NULL` phdrs are the hash segment and the
signature/certificate chain of the MBN container.

### 2.1 ELF Header

```
Magic:      7f 45 4c 46 01 01 01 00 ...
Class:      ELF32
Data:       2's complement, little endian
Type:       EXEC (Executable file)
Machine:    QUALCOMM DSP6 (EM_HEXAGON, 0xa4)
Entry:      0x86000000 (physical load address)
Phdrs:      31, starting at offset 52
Flags:      0x4000000
```

### 2.2 Program Header Table (31 entries)

| # | Type | Offset | VirtAddr | PhysAddr | FileSiz | MemSiz | Flags | Segment file | Purpose (inferred) |
|---|------|--------|----------|----------|---------|--------|-------|-------------|-------------------|
| 0 | NULL | 0x000000 | 0x00000000 | 0x00000000 | 0x414 | 0 | — | (in .mdt) | **Hash segment** — SHA hash of all loadable segments |
| 1 | NULL | 0x001000 | 0x8e400000 | 0x8e400000 | 0x1f78 | 0x2000 | — | (in .mdt) | **Signature/cert chain** — X.509 certificates + signature |
| 2 | LOAD | 0x003000 | 0xc0000000 | 0x86000000 | 0x2078 | 0x3000 | R E | modem.b02 | Boot vector / reset handler (R E, aligned 1MB) |
| 3 | LOAD | 0x006000 | 0xa0303000 | 0x86003000 | 0x2120 | 0x2120 | R | modem.b03 | Read-only data (small) |
| 4 | LOAD | 0x009000 | 0xc0010000 | 0x86010000 | 0x3baa0 | 0x3c000 | RWE | modem.b04 | **Main code start** — QuRT kernel / startup |
| 5 | LOAD | 0x045000 | 0xc004c000 | 0x8604c000 | 0x3fe10 | 0x40000 | RW | modem.b05 | Read-write data |
| 6 | LOAD | 0x085000 | 0xc008c000 | 0x8608c000 | 0xd250 | 0xe000 | R | modem.b06 | Read-only data |
| 7 | LOAD | 0x093000 | 0xc009a000 | 0x8609a000 | 0x1f548 | 0x20000 | RWE | modem.b07 | Code (RWE) |
| 8 | LOAD | 0x0b3000 | 0xc00ba000 | 0x860ba000 | 0x1d054 | 0x1e000 | RWE | modem.b08 | Code (RWE) |
| 9 | LOAD | 0x0d1000 | 0xc00e0000 | 0x860e0000 | 0x27bbec | 0x27c000 | R E | modem.b09 | **Primary code segment** (~2.5 MB, entry point target) |
| 10 | LOAD | 0x34d000 | 0xc0360000 | 0x86360000 | 0x14d000 | 0x14d000 | R E | modem.b10 | Code (~1.3 MB) |
| 11 | LOAD | 0x49a000 | 0xc04ad000 | 0x864ad000 | 0x1f4430 | 0x1f5000 | R E | modem.b11 | Code (~2 MB) — **NV/QMI functions at 0xc059xxxx live here** |
| 12 | LOAD | 0x68f000 | 0xc06c0000 | 0x866c0000 | 0x4c000 | 0x4c000 | RW | modem.b12 | Read-write data |
| 13 | LOAD | 0x6db000 | 0xc070c000 | 0x8670c000 | 0x0 | 0x1000 | RW | modem.b13 | BSS (zero-fill) |
| 14 | LOAD | 0x6db000 | 0xc0740000 | 0x86740000 | 0x1040 | 0x2000 | RW | modem.b14 | Read-write data |
| 15 | LOAD | 0x6dd000 | 0xc0780000 | 0x86780000 | 0x31c8c0 | 0x31d000 | RW | modem.b15 | **Large RW data** (~3.2 MB — likely heap/static buffers) |
| 16 | LOAD | 0x9fa000 | 0xc0a9d000 | 0x86a9d000 | 0x7c15b1 | 0x1ac2000 | R | modem.b16 | **Largest segment** (~8 MB file, ~27 MB mem) — rodata + large BSS |
| 17 | LOAD | 0x11bc000 | 0xa0302000 | 0x8855f000 | 0x2d | 0x2d | R | modem.b17 | Tiny rodata (45 bytes) |
| 18 | LOAD | 0x11bd000 | 0xc2560000 | 0x88560000 | 0xb32d80 | 0xb33000 | RW | modem.b18 | **Large RW** (~11.7 MB — likely modem data buffers) |
| 19 | LOAD | 0x1cf0000 | 0xa0306000 | 0x89093000 | 0x6c | 0x6c | R | modem.b19 | Tiny rodata (108 bytes) |
| 20 | LOAD | 0x1cf1000 | 0xc3094000 | 0x89094000 | 0x0 | 0x2462000 | RW | modem.b20 | **Large BSS** (~36 MB zero-fill — runtime heap) |
| 21 | LOAD | 0x1cf1000 | 0xc54f6000 | 0x8b4f6000 | 0x12080 | 0x13000 | RW | modem.b21 | RW data |
| 22 | LOAD | 0x1d04000 | 0xc5600000 | 0x8b600000 | 0x1b4a040 | 0x1b4b000 | RW | modem.b22 | **Very large RW** (~28 MB — DSP working buffers) |
| 23 | LOAD | 0x384f000 | 0xc7180000 | 0x8d180000 | 0xa72ba | 0xa8000 | R | modem.b23 | Read-only data |
| 24 | LOAD | 0x38f7000 | 0xc7228000 | 0x8d228000 | 0x18000 | 0x18000 | RW | modem.b24 | RW data |
| 25 | LOAD | 0x390f000 | 0xc7241000 | 0x8d241000 | 0x180000 | 0x180000 | RWE | modem.b25 | **Code (RWE, 1.5 MB)** — secondary code region |
| 26 | LOAD | 0x3a8f000 | 0x1e400000 | 0x8d400000 | 0x11d84 | 0x12000 | R E | modem.b26 | Code (different VA window 0x1e4xxxxx) |
| 27 | LOAD | 0x3aa1000 | 0x1e412000 | 0x8d412000 | 0x1328 | 0x9000 | RW | modem.b27 | RW data |
| 28 | LOAD | 0x3aa3000 | 0x1e41b000 | 0x8d41b000 | 0x80 | 0x1000 | RW | modem.b28 | Small RW + BSS |
| 29 | LOAD | 0x3aa4000 | 0xa2000000 | 0x8d500000 | 0x7b7d0 | 0x7b7d0 | R | modem.b29 | Read-only data (VA window 0xa2xxxxxx) |
| 30 | LOAD | 0x3b20000 | 0xa207c000 | 0x8d57c000 | 0x0 | 0xe84000 | R | modem.b30 | **Large BSS** (~15 MB zero-fill, read-only) |

### 2.3 Memory Region Summary

```
Physical layout (DDR carveout at 0x86000000, 132 MB):

0x86000000 ┌──────────────────────────┐
           │ b02: Boot vector (R E)   │ 0x3000
0x86003000 ├──────────────────────────┤
           │ b03: Rodata              │ 0x2120
0x86010000 ├──────────────────────────┤
           │ b04: QuRT kernel (RWE)   │ 0x3c000
0x8604c000 ├──────────────────────────┤
           │ b05-b08: Code + data     │ ~0x80000
0x860e0000 ├──────────────────────────┤
           │ b09: Primary code (R E)  │ 0x27c000  ← Entry 0xc00e0000
0x86360000 ├──────────────────────────┤
           │ b10: Code (R E)          │ 0x14d000
0x864ad000 ├──────────────────────────┤
           │ b11: Code (R E)          │ 0x1f5000  ← NV/QMI @ 0xc059xxxx
0x866c0000 ├──────────────────────────┤
           │ b12-b15: RW data         │ ~0x320000
0x86a9d000 ├──────────────────────────┤
           │ b16: Rodata + BSS (R)    │ 0x1ac2000 ← Largest segment
0x8855f000 ├──────────────────────────┤
           │ b17-b19: Mixed           │ small
0x89094000 ├──────────────────────────┤
           │ b20: BSS (RW)            │ 0x2462000 ← 36 MB heap
0x8b4f6000 ├──────────────────────────┤
           │ b21-b22: RW data         │ 0x1b4b000 ← 28 MB buffers
0x8d180000 ├──────────────────────────┤
           │ b23-b25: Code + data     │ ~0x1b0000
0x8d400000 ├──────────────────────────┤
           │ b26-b28: Code (alt VA)   │ ~0x1b000
0x8d500000 ├──────────────────────────┤
           │ b29-b30: Rodata + BSS    │ 0xe84000
0x8e400000 └──────────────────────────┘ (end of carveout)
```

### 2.4 Hexagon Virtual Address Windows

The firmware uses multiple virtual address windows mapped to the same physical memory:

| VA Window | PhysAddr range | Usage |
|-----------|---------------|-------|
| `0xc0000000` – `0xc7241000` | `0x86000000` – `0x8d241000` | **Primary kernel/code window** — most code and data |
| `0xa0302000` – `0xa0306000` | `0x8855f000` – `0x89093000` | Secondary rodata window |
| `0x1e400000` – `0x1e41b000` | `0x8d400000` – `0x8d41b000` | Alternative code window (possibly TCM or tightly-coupled memory) |
| `0xa2000000` – `0xa207c000` | `0x8d500000` – `0x8d57c000` | Alternative rodata window |
| `0xc2560000` | `0x88560000` | Large RW data window |
| `0xc3094000` | `0x89094000` | Large BSS window |
| `0xc54f6000` – `0xc5600000` | `0x8b4f6000` – `0x8b600000` | Large RW buffers window |
| `0xc7180000` – `0xc7241000` | `0x8d180000` – `0x8d241000` | Secondary code/data window |

> **Note:** The decompiled functions (`FUN_c0590d9c`, `FUN_c0592474`, `FUN_c0595a0c`)
> live at Hexagon VAs `0xc059xxxx`, which maps to physical `0x8659xxxx` — inside
> segment **b11** (phys `0x864ad000`, size `0x1f5000`).

---

## 3. Segment File Layout (`.b00` – `.b30`)

The MDT (Meta Data Table) format splits the firmware into:
- **`modem.mdt`** — ELF32 header + program header table + hash segment + signature segment
- **`modem.bNN`** — Raw binary for each `PT_LOAD` program header (index N = phdr index)

The kernel's `qcom_mdt_load()` (in `drivers/soc/qcom/mdt_loader.c`) iterates the
program headers, and for each valid `PT_LOAD` phdr, requests the corresponding
`modem.bNN` file from the firmware search path and loads it at `p_paddr - mem_reloc`.

### 3.1 Segment file inventory (from <internal-host> reference)

| File | Size (bytes) | Phdr # | PhysAddr | Content |
|------|-------------|--------|----------|---------|
| modem.mdt | 9,100 | — | — | ELF header + phdrs + hash + signature |
| modem.b09 | 2,604,012 | 9 | 0x860e0000 | Primary code (entry point segment) |
| modem.b10 | 1,363,968 | 10 | 0x86360000 | Code |
| modem.b11 | 2,049,072 | 11 | 0x864ad000 | Code — **contains NV/QMI functions** |
| modem.b16 | 8,132,017 | 16 | 0x86a9d000 | Largest segment (rodata + BSS) |
| modem.b25 | 1,572,864 | 25 | 0x8d241000 | Secondary code (RWE) |

> Only 5 of the 28 segment files are present in the <internal-host> reference directory.
> The full set (b00–b30) exists on the device's modem partition.

---

## 4. Boot Flow

### 4.1 Host-side boot sequence (from kernel source)

```
┌─────────────────────────────────────────────────────────────┐
│ 1. Kernel: qcom_q6v5_pil.c — modem_load()                   │
│    - request_firmware("modem.mdt")                          │
│    - qcom_mdt_get_size() → compute total memory needed      │
│    - Allocate 132 MB carveout at phys 0x86000000            │
├─────────────────────────────────────────────────────────────┤
│ 2. qcom_mdt_load() — mdt_loader.c                           │
│    - qcom_scm_pas_init_image(pas_id, mdt_data, mdt_size)    │
│      → TrustZone receives MDT header (hash + signature)     │
│    - For each PT_LOAD phdr:                                 │
│      request_firmware_into_buf("modem.bNN", ...)            │
│      → Load segment to mem_region + (p_paddr - mem_reloc)   │
│      → Zero-fill BSS (p_memsz > p_filesz)                   │
├─────────────────────────────────────────────────────────────┤
│ 3. qcom_scm_pas_mem_setup(pas_id, mem_phys, mem_size)       │
│    → TrustZone configures XPU/MPU protection for carveout   │
├─────────────────────────────────────────────────────────────┤
│ 4. qcom_scm_pas_auth_and_reset(pas_id)                      │
│    → TrustZone (QSEE):                                      │
│      a. Verify hash segment against loaded segments         │
│      b. Verify X.509 certificate chain against fused        │
│         root key hash (in QFPROM eFuses)                    │
│      c. If valid: release modem core from reset             │
│      d. If invalid: auth fails, modem stays off             │
├─────────────────────────────────────────────────────────────┤
│ 5. Modem PBL (Primary Boot Loader) runs                     │
│    - Reads RMB_MBA_* registers for commands                 │
│    - MBA (Modem Boot Authenticator) validates meta-data     │
│    - Jumps to entry point 0x86000000 (phys)                 │
├─────────────────────────────────────────────────────────────┤
│ 6. Modem firmware initialization                            │
│    - QuRT RTOS kernel starts (segment b04)                  │
│    - Entry point 0xc00e0000 (VA) in segment b09             │
│    - Subsystem initialization: QMI, DIAG, NV, RMTFS, etc.   │
│    - SMEM/GLINK/QRTR edges come up                          │
│    - "modem is now up" → remoteproc state = running         │
└─────────────────────────────────────────────────────────────┘
```

### 4.2 Modem-side boot (PBL/MBA path — from `qcom_q6v5_pil.c`)

The modem uses a different boot path than ADSP/CDSP. Instead of standard PAS,
it uses the **MBA (Modem Boot Authenticator)** / **PBL (Primary Boot Loader)** path:

| Register | Offset | Purpose |
|----------|--------|---------|
| `RMB_MBA_IMAGE_REG` | 0x00 | MBA image address |
| `RMB_PBL_STATUS_REG` | 0x04 | PBL status (RMB_PBL_SUCCESS = 0x1) |
| `RMB_MBA_COMMAND_REG` | 0x08 | Command to MBA (META_DATA_READY=0x1, LOAD_READY=0x2) |
| `RMB_MBA_STATUS_REG` | 0x0C | MBA status (XPU_UNLOCKED=0x1, META_DATA_AUTH_SUCCESS=0x3, AUTH_COMPLETE=0x4) |
| `RMB_PMI_META_DATA_REG` | 0x10 | PMI meta data address |
| `RMB_PMI_CODE_START_REG` | 0x14 | PMI code start address |
| `RMB_PMI_CODE_LENGTH_REG` | 0x18 | PMI code length |

Boot sequence:
1. Kernel loads MBA image, writes `RMB_MBA_IMAGE_REG`
2. PBL runs, authenticates MBA, sets `RMB_PBL_STATUS_REG = RMB_PBL_SUCCESS`
3. Kernel writes meta-data address to `RMB_PMI_META_DATA_REG`, sets `RMB_MBA_COMMAND_REG = RMB_CMD_META_DATA_READY`
4. MBA authenticates meta-data (hash + signature), sets `RMB_MBA_STATUS_REG = RMB_MBA_META_DATA_AUTH_SUCCESS`
5. Kernel writes code start/length to `RMB_PMI_CODE_START_REG`/`RMB_PMI_CODE_LENGTH_REG`, sets `RMB_MBA_COMMAND_REG = RMB_CMD_LOAD_READY`
6. MBA completes authentication, sets `RMB_MBA_STATUS_REG = RMB_MBA_AUTH_COMPLETE`
7. Kernel releases QDSP6 from reset (`Q6SS_STOP_CORE` cleared in `QDSP6SS_RESET_REG`)
8. Modem starts executing at entry point `0x86000000`

---

## 5. Major Subsystems (inferred from binary analysis + host-side protocol code)

### 5.1 QMI (Qualcomm Messaging Interface)

The modem implements a QMI **server** — the AP side (ModemManager, libqmi) is the client.

| Service | ID | Description | AP-side client |
|---------|-----|-------------|---------------|
| **DMS** | 1 | Device Management — power, ID, operating mode | libqmi / ModemManager |
| **NAS** | 2 | Network Access Service — registration, serving system | libqmi / ModemManager |
| **WDS** | 3 | Wireless Data Service — data call, packet statistics | libqmi / ModemManager |
| **WMS** | 4 | Wireless Messaging Service — SMS send/receive | libqmi / ModemManager |
| **UIM** | 5 | USIM Interface Module — SIM card access | libqmi / ModemManager |
| **PDS** | 6 | Position Determination Service — GPS assistance | libqmi |
| **RMTFS** | 7 | Remote File System — modem EFS access | rmtfs daemon |
| **LOC** | 16 | Location service (runs on ADSP, not modem) | gnssmon / geoclue |
| **SAR** | 8 | Specific Absorption Rate control | libqmi |
| **AT** | 9 | AT command passthrough | libqmi |
| **VOICE** | 10 | Voice call control | libqmi |
| **CAT** | 11 | Card Application Toolkit | libqmi |

The QMI dispatch function (`FUN_c0595a0c`, see `qmi_dispatch.c`) is the internal
modem-side dispatcher that routes incoming QMI messages to the appropriate
service handler.

### 5.2 DIAG (Diagnostic protocol)

The modem implements a DIAG command processor. The host-side `diag-router`
(open source, Linux Foundation/Linaro) documents the protocol:

| Command code | Name | Description |
|-------------|------|-------------|
| 0x4B (75) | `DIAG_CMD_SUBSYS_DISPATCH` | Subsystem dispatch (v1) |
| 0x80 (128) | `DIAG_CMD_SUBSYS_DISPATCH_V2` | Subsystem dispatch (v2) |
| 0x73 (115) | `DIAG_CMD_LOGGING_CONFIGURATION` | Log mask configuration |
| 0x7D (125) | `DIAG_CMD_EXTENDED_MESSAGE_CONFIGURATION` | Message mask configuration |
| 0x81 (129) | `DIAG_CMD_GET_MASK` | Get event mask |
| 0x82 (130) | `DIAG_CMD_SET_MASK` | Set event mask |
| 0x60 (96) | `DIAG_CMD_EVENT_REPORT_CONTROL` | Toggle event reporting |

DIAG packets are HDLC-encoded (0x7E delimiter) when transported over
serial/USB, or raw over QRTR/SMD.

### 5.3 NV (Non-Volatile) item storage

The modem persists calibration and configuration data as **NV items** stored
in EFS (Embedded File System) on the `modemst1`/`modemst2` partitions, accessed
via the **RMTFS** protocol.

Key NV-related functions identified in the binary:
- `FUN_c0590d9c` — NV item **read** (reads item 0xc356, parses BCD digits)
- `FUN_c0592474` — NV item **write** (writes item, confirms with response codes)
- `FUN_c058e434` — NV item **size lookup** (returns size for a given NV item ID)
- `FUN_c0590694` — NV item **read from EFS** (low-level read)
- `FUN_c0591534` — NV item **write to EFS** (low-level write)

NV item `0xc356` appears to be a BCD-encoded identifier (likely IMEI or
similar device identifier) stored as 15 ASCII digits packed into BCD format.

### 5.4 RMTFS (Remote File System)

The modem accesses files on the AP's filesystem via QMI RMTFS service.
The host-side `rmtfs` daemon (open source, CAF) implements the server side.

| Message | ID | Direction | Description |
|---------|-----|-----------|-------------|
| `OPEN` | 1 | Modem→AP | Open a file, returns caller_id |
| `CLOSE` | 2 | Modem→AP | Close a file |
| `RW_IOVEC` | 3 | Modem→AP | Read/write sectors via iovec |
| `ALLOC_BUFF` | 4 | Modem→AP | Allocate shared memory buffer |
| `GET_DEV_ERROR` | 5 | Modem→AP | Get device error status |
| `FORCE_SYNC_IND` | 6 | AP→Modem | Force sync indication |

### 5.5 QRTR (Qualcomm Router)

The modem communicates with the AP via QRTR (Qualcomm Router) over
shared memory (SMEM/GLINK). QRTR provides:
- Service discovery (which services are available on which node)
- Message routing between processors
- Port-based addressing (node, port)

The modem exposes QMI services over QRTR. The AP-side `qrtr` kernel module
and `libqrtr` userspace library handle the transport.

### 5.6 SMEM (Shared Memory)

Low-level shared memory mechanism for inter-processor communication.
Used by QRTR, GLINK, SMD, and SMSM for transport.

### 5.7 EFS (Embedded File System)

The modem's persistent filesystem, stored on dedicated partitions:
- `modemst1` (2-4 MB) — Primary EFS
- `modemst2` (2-4 MB) — Secondary EFS (backup)
- `fsg` (2 MB) — File System Global (carrier config)
- `fsc` (128 KB) — File System Cache

Accessed via RMTFS protocol from the modem side.

---

## 6. Protocol Interfaces (host-side open-source reference)

### 6.1 Transport stack

```
┌──────────────────────────────────────────────────────────┐
│  AP Userspace                                            │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌─────────┐ │
│  │ModemManager│ │ diag-router│ │  rmtfs   │ │qcom-efsd│ │
│  │ (libqmi)  │  │  (DIAG)   │  │ (RMTFS)  │ │  (NV)   │ │
│  └────┬─────┘  └────┬─────┘  └────┬─────┘  └────┬────┘ │
├───────┼─────────────┼─────────────┼─────────────┼───────┤
│  AP Kernel   │     │             │             │       │
│  ┌────┴─────┐│┌────┴─────┐┌──────┴──────┐┌─────┴─────┐│
│  │  QRTR    │││  QRTR    ││   QRTR      ││   QRTR    ││
│  │  (SMD)   │││  (GLINK) ││   (GLINK)   ││   (SMD)   ││
│  └────┬─────┘│└────┬─────┘└──────┬──────┘└─────┬─────┘│
├───────┼──────┴─────┼─────────────┼─────────────┼───────┤
│       │  SMEM / GLINK shared memory transport  │       │
├───────┼────────────┼─────────────┼─────────────┼───────┤
│  Modem (Hexagon QDSP6)                         │       │
│  ┌────┴─────┐┌─────┴─────┐┌──────┴──────┐┌─────┴─────┐ │
│  │  QMI     ││   DIAG    ││   RMTFS     ││    NV     │ │
│  │ server   ││  handler  ││   client    ││  handler  │ │
│  └──────────┘└───────────┘└─────────────┘└───────────┘ │
└──────────────────────────────────────────────────────────┘
```

### 6.2 QMI message format

QMI messages use TLV (Type-Length-Value) encoding:

```
┌─────────────────────────────────────────┐
│ QMI Header                              │
│  ┌───────────────────────────────────┐  │
│  │ IFType (1 byte)  — 0x01 = QMI     │  │
│  │ CtlFlags (1 byte) — 0x00=req      │  │
│  │         0x02=rsp  0x04=ind        │  │
│  │ Transaction ID (1 byte)           │  │
│  │ Message ID (2 bytes, LE)          │  │
│  │ Length (2 bytes, LE)              │  │
│  ├───────────────────────────────────┤  │
│  │ TLV structures:                   │  │
│  │  Type (1 byte)                    │  │
│  │  Length (2 bytes, LE)             │  │
│  │  Value (Length bytes)             │  │
│  │  ... (repeated)                   │  │
│  └───────────────────────────────────┘  │
└─────────────────────────────────────────┘
```

### 6.3 DIAG packet format

```
HDLC-encoded (over UART/USB):
┌─────────────────────────────────────────┐
│ 0x7E (start delimiter)                  │
│ HDLC-encoded payload (with CRC-16)      │
│ 0x7E (end delimiter)                    │
└─────────────────────────────────────────┘

Raw (over QRTR/SMD):
┌─────────────────────────────────────────┐
│ cmd_code (1 byte)                       │
│ payload (variable)                      │
└─────────────────────────────────────────┘

Subsystem dispatch (cmd 75/128):
┌─────────────────────────────────────────┐
│ cmd_code (1 byte) = 75 or 128           │
│ subsys_id (1 byte)                      │
│ subsys_cmd_code (2 bytes, LE)           │
│ payload (variable)                      │
└─────────────────────────────────────────┘
```

---

## 7. PAS Authentication Chain (detailed)

### 7.1 SCM command interface

The kernel communicates with TrustZone via SCM (Secure Channel Manager)
using ARM SMCCC (Secure Monitor Call Convention):

| SCM Service | ID | Command | ID | Description |
|-------------|-----|---------|-----|-------------|
| `QCOM_SCM_SVC_PIL` | 0x2 | `PAS_INIT_IMAGE` | 0x1 | Pass MDT metadata to TZ |
| | | `PAS_MEM_SETUP` | 0x2 | Configure memory protection |
| | | `PAS_AUTH_AND_RESET` | 0x5 | Authenticate and release core |
| | | `PAS_SHUTDOWN` | 0x6 | Shut down peripheral |
| | | `PAS_IS_SUPPORTED` | 0x7 | Check if PAS is available |
| | | `PAS_MSS_RESET` | 0xa | Reset modem subsystem |

### 7.2 PAS IDs

| Subsystem | PAS ID | Kernel driver | Firmware |
|-----------|--------|--------------|----------|
| Modem (MPSs) | MBA/PBL path | `qcom_q6v5_pil.c` | `modem.mdt` + `modem.b00`–`b30` |
| ADSP (LPASS) | 1 | `qcom_adsp_pil.c` | `adsp.mdt` + `adsp.b00`–`b32` |
| SLPI (sensor) | 12 | `qcom_adsp_pil.c` | `slpi.mdt` + `slpi.bXX` |
| CDSP | (TBD) | `qcom_q6v5_pas.c` | `cdsp.mdt` + `cdsp.b00`–`b08` |
| WCNSS (WLAN/BT) | 6 | `qcom_wcnss.c` | `wcnss.mdt` + `wcnss.bXX` |

### 7.3 Why custom firmware cannot be loaded

1. **Qualcomm's private signing key** signs the firmware image
2. **The root key hash is fused** into QFPROM eFuses at manufacturing
3. **TrustZone (QSEE)** verifies the X.509 certificate chain against the fused hash
4. **The hash segment** in the MDT must match the actual segment contents
5. **No kernel modification can bypass this** — the check runs in the secure world

---

## 8. References

### Binary reference material (<internal-host>)
- `modem.mdt` — MDT header (9,100 bytes, 31 phdrs)
- `modem-code.elf` — Reconstructed ELF (15.7 MB, entry 0xc00e0000, 5 LOAD segments)
- `modem.b09`, `modem.b10`, `modem.b11`, `modem.b16`, `modem.b25` — Segment files
- `decomp_c0590d9c.c` — Decompiled NV read function
- `decomp_c0592474.c` — Decompiled NV write function
- `decomp_c0595a0c.c` — Decompiled QMI dispatch function

### Open-source host-side reference
- `diag-router-src/` — DIAG protocol (Linux Foundation/Linaro, BSD)
- `rmtfs-src/rmtfs-1.3/` — QMI RMTFS protocol (CAF, BSD)
- `qrtr-master/` — QRTR transport (BSD)
- `pd-mapper/` — Protection domain mapper (BSD)

### Kernel source (local)
- `drivers/remoteproc/qcom_q6v5_pil.c` — Modem PIL loader
- `drivers/remoteproc/qcom_adsp_pil.c` — ADSP/SLPI PIL loader
- `drivers/soc/qcom/mdt_loader.c` — MDT/ELF segment loader
- `drivers/firmware/qcom_scm-64.c` — SCM PAS implementation
- `drivers/firmware/qcom_scm.h` — SCM command IDs

---

*Document generated 2026-12-24. All findings derived from binary analysis of
PAS-locked firmware and cross-referenced with open-source host-side implementations.
This is clean-room documentation, not original Qualcomm source code.*
