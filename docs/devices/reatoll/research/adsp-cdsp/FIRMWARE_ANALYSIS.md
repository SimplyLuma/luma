<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Firmware Analysis — ADSP/CDSP ELF/MDT Headers

> **Source:** Binary analysis of `adsp.mdt` and `cdsp.mdt` extracted from the
> Realme 6 Pro (SM7125) modem partition on 2026-12-24.
> **Tool:** `readelf -h` / `readelf -l`
> **Classification:** Clean-room — derived from binary analysis.

---

## 1. ADSP (adsp.mdt)

### 1.1 ELF Header

```
Magic:                  7f 45 4c 46 01 01 01 00 ...
Class:                  ELF32
Data:                   2's complement, little endian
Version:                1 (current)
OS/ABI:                 UNIX - System V
Type:                   EXEC (Executable file)
Machine:                QUALCOMM DSP6 Processor (EM_HEXAGON, 0xa4)
Entry point:            0x90b00000
Program header offset:  52 (bytes into file)
Section header offset:  0 (none)
Flags:                  0x66
ELF header size:        52 bytes
Program header size:    32 bytes
Number of phdrs:        34
Section header size:    40 bytes
Number of shdrs:        0
```

### 1.2 Program Headers (34 total)

| Idx | Type | Offset | Virt Addr | Phys Addr | File Size | Mem Size | Flags | Align | File |
|-----|------|--------|-----------|-----------|-----------|----------|-------|-------|------|
| 0 | NULL | 0x000000 | 0x00000000 | 0x00000000 | 0x474 | 0x000 | — | 0 | adsp.b00 (hash) |
| 1 | NULL | 0x001000 | 0x93300000 | 0x93300000 | 0x2008 | 0x3000 | — | 0x1000 | adsp.b01 (sig) |
| 2 | LOAD | 0x004000 | 0xf0100000 | 0x90b00000 | 0x1477c | 0x15000 | R E | 0x100000 | adsp.b02 |
| 3 | LOAD | 0x019000 | 0xf0115000 | 0x90b15000 | 0x1b694 | 0x1c000 | RW | 0x1000 | adsp.b03 |
| 4 | LOAD | 0x035000 | 0xf0131000 | 0x90b31000 | 0x1c837c | 0x1c9000 | R E | 0x1000 | adsp.b04 |
| 5 | LOAD | 0x1fe000 | 0xf02fa000 | 0x90cfa000 | 0x223cf4 | 0x628000 | RW | 0x1000 | adsp.b05 |
| 6 | LOAD | 0x422000 | 0xf0922000 | 0x91322000 | 0x0b50 | 0x1000 | RW | 0x1000 | adsp.b06 |
| 7 | LOAD | 0x423000 | 0xf0923000 | 0x91323000 | 0x1838 | 0x2000 | R | 0x1000 | adsp.b07 |
| 8 | LOAD | 0x425000 | 0xf0000000 | 0x91325000 | 0x6c74 | 0x6c80 | R E | 0x1000 | adsp.b08 |
| 9 | LOAD | 0x42bc80 | 0xf0006c80 | 0x9132bc80 | 0x20180 | 0x20180 | RW | 0x1000 | adsp.b09 |
| 10 | LOAD | 0x44be00 | 0xf0026e00 | 0x9134be00 | 0x4a80 | 0x5200 | R | 0x1000 | adsp.b10 |
| 11 | LOAD | 0x451000 | 0xf002c000 | 0x91351000 | 0x0094 | 0x0094 | RW | 0x1000 | adsp.b11 |
| 12 | LOAD | 0x451094 | 0xf002c094 | 0x91351094 | 0x149b4 | 0x14f6c | R E | 0x1000 | adsp.b12 |
| 13 | LOAD | 0x466000 | 0xe0966000 | 0x91366000 | 0x9a000 | 0x9a000 | R | 0x1000 | adsp.b13 |
| 14 | LOAD | 0x500000 | 0xb2100000 | 0x91400000 | 0x173404 | 0x174000 | R E | 0x1000 | adsp.b14 |
| 15 | LOAD | 0x674000 | 0xb2274000 | 0x91574000 | 0x6008 | 0x5f1000 | RW | 0x1000 | adsp.b15 |
| 16 | LOAD | 0x67b000 | 0xb2865000 | 0x91b65000 | 0x3596 | 0x4000 | R | 0x1000 | adsp.b16 |
| 17 | LOAD | 0x67f000 | 0xb2000000 | 0x91b69000 | 0x32a8 | 0x32a8 | RW | 0x1000 | adsp.b17 |
| 18 | LOAD | 0x6822a8 | 0xb20032a8 | 0x91b6c2a8 | 0x063c | 0x0d58 | R | 0x1000 | adsp.b18 |
| 19 | LOAD | 0x683000 | 0xb2004000 | 0x91b6d000 | 0x5c13 | 0x279b0 | RW | 0x1000 | adsp.b19 |
| 20 | LOAD | 0x6899b0 | 0xb202b9b0 | 0x91b949b0 | 0xbbb4 | 0xbbb8 | RW | 0x1000 | adsp.b20 |
| 21 | LOAD | 0x695568 | 0xb2037568 | 0x91ba0568 | 0x44ee0 | 0x45a98 | R E | 0x1000 | adsp.b21 |
| 22 | LOAD | 0x6db000 | 0xe0946000 | 0x91be6000 | 0x1a000 | 0x1a000 | R | 0x1000 | adsp.b22 |
| 23 | LOAD | 0x6f5000 | 0xb0100000 | 0x91c00000 | 0x7fd148 | 0x7fe000 | R E | 0x1000 | adsp.b23 |
| 24 | LOAD | 0xef3000 | 0xb08fe000 | 0x923fe000 | 0x47ee0 | 0x48e000 | RW | 0x1000 | adsp.b24 |
| 25 | LOAD | 0xf3b000 | 0xb0d8c000 | 0x9288c000 | 0x09e8 | 0x1000 | RW | 0x1000 | adsp.b25 |
| 26 | LOAD | 0xf3c000 | 0xb0d8d000 | 0x9288d000 | 0x217f8 | 0x22000 | R | 0x1000 | adsp.b26 |
| 27 | LOAD | 0xf5e000 | 0xb0000000 | 0x928af000 | 0x714d4 | 0x714d4 | RW | 0x1000 | adsp.b27 |
| 28 | LOAD | 0xfcf4d4 | 0xb00714d4 | 0x929204d4 | 0x04af | 0x0b2c | R | 0x1000 | adsp.b28 |
| 29 | LOAD | 0xfd0000 | 0xb0072000 | 0x92921000 | 0x4a88 | 0x4c00 | RW | 0x1000 | adsp.b29 |
| 30 | LOAD | 0xfd4c00 | 0xb0076c00 | 0x92925c00 | 0x3a3bc | 0x3a400 | R E | 0x1000 | adsp.b30 |
| 31 | LOAD | 0x100f000 | 0xe3bd0000 | 0x92960000 | 0x22ee8 | 0x22ee8 | R | 0x1000 | adsp.b31 |
| 32 | LOAD | 0x1032000 | 0xe0940000 | 0x92983000 | 0x009c | 0x009c | R | 0x1000 | adsp.b32 |
| 33 | LOAD | 0x1033000 | 0xe0941000 | 0x92984000 | 0x00000 | 0x97c000 | R | 0x1000 | (BSS only) |

### 1.3 ADSP Memory Map Summary

```
Physical address range: 0x90b00000 — 0x93300000 (~40 MiB span)
Load base (entry):      0x90b00000

Hexagon virtual address windows observed:
  0xf0000000 — QuRT kernel space (segments 2-12)
  0xb0000000 — User space / audio services (segments 23-30)
  0xb2000000 — Shared memory / IPC (segments 14-21)
  0xe0000000 — Read-only data / resources (segments 13, 22, 31-33)
  0xe3000000 — Additional read-only data (segment 31)

Largest segments by file size:
  adsp.b23  8,376,648 bytes  (0x7fd148) — R E  @ 0xb0100000 / 0x91c00000
  adsp.b05  2,243,828 bytes  (0x223cf4) — RW   @ 0xf02fa000 / 0x90cfa000
  adsp.b04  1,868,668 bytes  (0x1c837c) — R E  @ 0xf0131000 / 0x90b31000
  adsp.b14  1,520,644 bytes  (0x173404) — R E  @ 0xb2100000 / 0x91400000
  adsp.b13    630,784 bytes  (0x9a000)  — R    @ 0xe0966000 / 0x91366000
```

### 1.4 ADSP Segment Content Identification (from strings)

| Segment | Size | Identified Content |
|---------|------|--------------------|
| b00 | 1,140 | Hash segment (SHA-256 hashes of all loadable segments) |
| b01 | 8,200 | Signature segment (X.509 certificate chain + PKCS#7 signature) |
| b02 | 83,836 | QuRT kernel entry point, reset vector |
| b04 | 1,868,668 | QuRT kernel code (R E) |
| b05 | 2,243,828 | QuRT kernel data, heap (RW, large memsz = BSS) |
| b13 | 630,784 | Read-only resources, possibly ACDB/default calibration data |
| b14 | 1,520,644 | Audio service code (R E) — AFE/ADM/ASM strings found |
| b23 | 8,376,648 | **Largest segment** — main audio DSP code (R E). Contains: AFE AANC handler, ADSPPM, AMDB (Audio Module Database), adspmsgd, audio DAM driver, CAPIv2 codecs (AMRWB, EVRC, EVS, etc.) |
| b24 | 294,624 | Audio service data (RW) |
| b27 | 464,084 | Read-write data (RW) @ 0xb0000000 |
| b30 | 238,524 | Code (R E) @ 0xb0076c00 |

---

## 2. CDSP (cdsp.mdt)

### 2.1 ELF Header

```
Magic:                  7f 45 4c 46 01 01 01 00 ...
Class:                  ELF32
Data:                   2's complement, little endian
Version:                1 (current)
OS/ABI:                 UNIX - System V
Type:                   EXEC (Executable file)
Machine:                QUALCOMM DSP6 Processor (EM_HEXAGON, 0xa4)
Entry point:            0x8ed00000
Program header offset:  52 (bytes into file)
Section header offset:  0 (none)
Flags:                  0x66
ELF header size:        52 bytes
Program header size:    32 bytes
Number of phdrs:        12
Section header size:    40 bytes
Number of shdrs:        0
```

### 2.2 Program Headers (12 total)

| Idx | Type | Offset | Virt Addr | Phys Addr | File Size | Mem Size | Flags | Align | File |
|-----|------|--------|-----------|-----------|-----------|----------|-------|-------|------|
| 0 | NULL | 0x000000 | 0x00000000 | 0x00000000 | 0x1b4 | 0x000 | — | 0 | cdsp.b00 (hash) |
| 1 | NULL | 0x001000 | 0x90b00000 | 0x90b00000 | 0x1be8 | 0x2000 | — | 0x1000 | cdsp.b01 (sig) |
| 2 | LOAD | 0x003000 | 0xfe000000 | 0x8ed00000 | 0x37fd4 | 0xad000 | R E | 0x100000 | cdsp.b02 |
| 3 | LOAD | 0x03b000 | 0xfe0ad000 | 0x8edad000 | 0x19d9c | 0x1a000 | R E | 0x1000 | cdsp.b03 |
| 4 | LOAD | 0x055000 | 0xc00c7000 | 0x8edc7000 | 0x002f0 | 0x01000 | R E | 0x1000 | cdsp.b04 |
| 5 | LOAD | 0x056000 | 0xc00c8000 | 0x8edc8000 | 0x2846a4 | 0x497000 | RWE | 0x1000 | cdsp.b05 |
| 6 | LOAD | 0x2db000 | 0xc055f000 | 0x8f25f000 | 0x03ecc | 0x04000 | RW | 0x1000 | cdsp.b06 |
| 7 | LOAD | 0x2df000 | 0xc0572000 | 0x8f263000 | 0x00000 | 0x9d000 | R | 0x1000 | (BSS only) |
| 8 | LOAD | 0x2df000 | 0x01000000 | 0x8f300000 | 0x53128 | 0xa6e000 | RWE | 0x1000 | cdsp.b08 |
| 9 | LOAD | 0x333000 | 0xc060f000 | 0x8fd6e000 | 0x00000 | 0x92000 | R | 0x1000 | (BSS only) |
| 10 | LOAD | 0x333000 | 0x74000000 | 0x8fe00000 | 0x0d614 | 0x42000 | RWE | 0x1000 | cdsp.b10 |
| 11 | LOAD | 0x341000 | 0x74042000 | 0x8fe42000 | 0x00000 | 0xcbe000 | RWE | 0x1000 | (BSS only) |

### 2.3 CDSP Memory Map Summary

```
Physical address range: 0x8ed00000 — 0x8ff00000 (~18 MiB span)
Load base (entry):      0x8ed00000

Hexagon virtual address windows observed:
  0xfe000000 — QuRT kernel space (segments 2-3)
  0xc0000000 — Shared memory / IPC (segments 4-7, 9)
  0x01000000 — User PD / fastRPC compute (segment 8)
  0x74000000 — HVX/vector unit memory (segments 10-11)

Largest segments by file size:
  cdsp.b05  2,639,524 bytes  (0x2846a4) — RWE  @ 0xc00c8000 / 0x8edc8000
  cdsp.b08    340,264 bytes  (0x53128)  — RWE  @ 0x01000000 / 0x8f300000
  cdsp.b02    229,332 bytes  (0x37fd4)  — R E  @ 0xfe000000 / 0x8ed00000
  cdsp.b03    105,884 bytes  (0x19d9c)  — R E  @ 0xfe0ad000 / 0x8edad000
  cdsp.b10     54,804 bytes  (0x0d614)  — RWE  @ 0x74000000 / 0x8fe00000
```

### 2.4 CDSP Segment Content Identification (from strings)

| Segment | Size | Identified Content |
|---------|------|--------------------|
| b00 | 436 | Hash segment (SHA-256 hashes) |
| b01 | 7,144 | Signature segment (X.509 chain + PKCS#7) |
| b02 | 229,332 | QuRT kernel entry, reset vector (R E) |
| b03 | 105,884 | QuRT kernel code (R E) |
| b04 | 752 | Small code segment (R E) @ 0xc00c7000 — IPC/shared memory init |
| b05 | 2,639,524 | **Largest segment** — main CDSP code+data (RWE). Contains: adsprpc (fastRPC), ADSPPM power management, clock manager (AdspClkMgr_*), bus manager (BusMgr_*), BW monitoring tables, QuRT services, DAL (Device Abstraction Layer), diag comm, sensor sysmon paths |
| b06 | 16,076 | Read-write data (RW) |
| b08 | 340,264 | User PD / fastRPC compute code+data (RWE) @ 0x01000000 |
| b10 | 54,804 | HVX/vector unit code+data (RWE) @ 0x74000000 |

### 2.5 Missing Segment Files

Segments with `p_filesz = 0` (BSS-only, zero-initialized at load time):
- **Index 7** (would be `cdsp.b07`): memsz=0x9d000 @ 0xc0572000/0x8f263000
- **Index 9** (would be `cdsp.b09`): memsz=0x92000 @ 0xc060f000/0x8fd6e000
- **Index 11** (would be `cdsp.b11`): memsz=0xcbe000 @ 0x74042000/0x8fe42000

These segments are allocated and zeroed by `qcom_mdt_load()` but have no
corresponding file on the modem partition.

---

## 3. MDT Container Format

Both ADSP and CDSP use the Qualcomm MDT (Meta Data Table) split-image format:

```
┌─────────────────────────────────────────────────────────────┐
│ xxx.mdt (ELF32 header file)                                 │
│                                                             │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ ELF32 Header (52 bytes)                                 │ │
│ │   Magic: 7f 45 4c 46 01 01 01 ...                       │ │
│ │   Machine: EM_HEXAGON (0xa4) — QUALCOMM DSP6            │ │
│ │   Type: EXEC                                            │ │
│ │   Entry: 0x90b00000 (adsp) / 0x8ed00000 (cdsp)         │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Program Header Table (N × 32 bytes)                     │ │
│ │   [0] NULL — Hash segment (SHA-256 of each segment)     │ │
│ │   [1] NULL — Signature/certificate chain (X.509)        │ │
│ │   [2..N] PT_LOAD — Code/data segments                   │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Hash Segment (phdr[0], at file offset 0x000000)         │ │
│ │   SHA-256 hashes of each loadable segment               │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Signature Segment (phdr[1], at file offset 0x001000)    │ │
│ │   X.509 certificate chain:                              │ │
│ │     Root CA → Attestation CA → Leaf (image signing)     │ │
│ │   PKCS#7/CMS signature over the hash segment            │ │
│ └─────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│ xxx.b00 ... xxx.bNN (segment files)                         │
│                                                             │
│ Each .bNN file contains the raw binary data for the         │
│ corresponding PT_LOAD program header (index NN).            │
│                                                             │
│ The kernel's qcom_mdt_load() reads each .bNN file and       │
│ places it at (p_paddr - mem_reloc) in the carveout.         │
│ Segments with p_filesz=0 are zero-initialized (BSS).        │
└─────────────────────────────────────────────────────────────┘
```

### 3.1 Segment File Naming

The kernel constructs segment filenames by replacing the last 3 characters
of the firmware name. For `adsp.mdt`:
- `adsp.mdt` → `adsp.b00`, `adsp.b01`, ..., `adsp.b32`

For `cdsp.mdt`:
- `cdsp.mdt` → `cdsp.b00`, `cdsp.b01`, ..., `cdsp.b10`

This is done in `mdt_loader.c`:
```c
sprintf(fw_name + fw_name_len - 3, "b%02d", i);
```

---

## 4. Hexagon ISA

Both ADSP and CDSP firmware are **Hexagon QDSP6 V66** binaries:
- **ISA**: QDSP6 V66 (Hexagon 692)
- **Vector extensions**: HVX V66 (1024-bit vector unit)
- **Tensor accelerator**: HMX (Hexagon Matrix eXtensions)
- **Endianness**: Little-endian
- **Word size**: 32-bit
- **ELF Machine**: EM_HEXAGON (0xa4) — "QUALCOMM DSP6 Processor"
- **ELF Flags**: 0x66 (V66)

---

*Analysis generated 2026-12-24 from binaries extracted from the device owner's
own Realme 6 Pro. Part of the Luma phone project.*
